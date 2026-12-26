"""Calibrate screen: the three modes side by side with their pane and action bar, and the LIDARS mode: the two lidars as
they line up now and with the new result, the self-calibration run, the verdict, use / keep, hand adjustment and the
earlier calibrations.

The registration runs in a spawned process (`engine.Job`); a 100 ms timer polls it, so the GUI never blocks. Input is
either a segment of the session open on Review (pick it on the timeline) or ~3 s of frames from the live tap. Run state
lives on the window (`win.calib_state`), so a theme rebuild keeps a run, its result and the fine-tune.

CAMERA, BOARD (`camera_page.CamLidarPage`) and CAMERA, DEPTH (`scene_page.ScenePage`) are the camera-to-lidar modes. A
page is the widget left of the pane; its `pane` and `bar` are put in place here.
"""
import functools
import importlib.util
import json
import time
from datetime import datetime

import numpy as np
from scipy.spatial import cKDTree
from PySide6.QtCore import QEvent, Qt, QThreadPool, QTimer
from PySide6.QtWidgets import (QDoubleSpinBox, QGridLayout, QHBoxLayout, QProgressBar, QStackedWidget, QVBoxLayout,
                               QWidget)

from .. import calibration, progress
from ..elements import ActionBar, HeadLine, SidePane, btn, check_row, disclosure, note
from ..live.screen import tint
from ..replay.library import clock, friendly_name
from ..replay.player import FUSED, submit
from ..replay.timeline import Timeline
from ..theme import T
from ..viewport import VERTEX, PointViewport
from ..widgets import H, L, V, segments, tabular
from ..zed import shm  # noqa: F401  (tests reach the camera page's reader through this module)
from . import engine
from .board_dialog import BoardDialog  # noqa: F401  (tests open it from here)
from .camera_page import CamLidarPage
from .engine import N_HESAI, N_LIVOX, apply, fitness, from_T, to_T
from .parts import SIDE_NARROW, SIDE_WIDE, ViewFrame, WayButton, pane, set_role
from .scene_page import ScenePage

DEG = 180 / np.pi
LIVE, REPLAY = range(2)
SEG_NS = 3_000_000_000  # the Livox needs ~3 s; the Hesai part is the first second of it
LIVE_TIMEOUT_S = 30
SPINS = (('X', 'x', 1.0, 0.005), ('Y', 'y', 1.0, 0.005), ('Z', 'z', 1.0, 0.005),
         ('Roll', 'roll', DEG, 0.1), ('Pitch', 'pitch', DEG, 0.1), ('Yaw', 'yaw', DEG, 0.1))  # (label, key, display scale, step)
MODES = ('Lidars', 'Camera, board', 'Camera, depth')

# The one place for the headline's cut-off. It is wording only: "Use the new one" is offered whatever it says.
SAME_BAND = 0.02  # a match that moved by less than 2 points of the Livox points reads as "about the same"
HEADLINES = {'first': ('none', 'First alignment',
                       'There is no earlier one to compare with. Check that the two colours sit on top of each other.'),
             'better': ('none', 'The lidars line up better', 'The two colours should sit on top of each other.'),
             'same': ('none', 'About the same as before', 'The share of matching points moved by less than 2 points.'),
             'worse': ('warn', 'This one lines up worse',
                       'Fewer points match than with the one in use. Keep the old one unless the views say otherwise.')}


def shown(f, decimals=0):
    """The percentage a match of `f` reads as, so what is said about two of them agrees with what is read."""
    return float(f'{f * 100:.{decimals}f}')


def verdict(was, fit, decimals=0):
    """'first', 'better', 'same' or 'worse' for a match of `fit` against `was` (None: nothing was in use), decided on the
    figures as the rows show them."""
    if was is None:
        return 'first'
    d, band = round(shown(fit, decimals) - shown(was, decimals), 6), SAME_BAND * 100
    return 'better' if d >= band else 'worse' if d <= -band else 'same'


class Box(list):
    """Where a worker leaves a segment it read (`submit` calls `emit`): it is in the screen's state, so whichever screen
    is there then takes it."""
    emit = list.append


def pct(f, decimals=0):
    return f'{f * 100:.{decimals}f}%'


@functools.cache
def open3d_missing():
    """The lidar run needs open3d, which only its worker process imports: look for it without importing it."""
    return importlib.util.find_spec('open3d') is None


NO_OPEN3D = "The calibration part (open3d) isn't installed on this computer."


class State:
    def __init__(self):
        self.source, self.seg = REPLAY, None
        self.job = self.collect = None
        self.reading, self.read = False, None  # a segment is being read, into this `Box`
        self.source_of_run = None  # 'live' or 'replay <name>', as the run was started
        self.unlisted = None  # why the result now in use is missing from the earlier calibrations
        self.half = False  # that result is being changed by hand: the change can be dropped, the save cannot
        self.tuning = False  # "Adjust by hand" is on
        self.progress, self.msg = (0.0, ''), ('', None)  # (fraction, text); (text, colour token) when idle
        self.run = self.cand = self.cur = self.tree = None  # result dict, candidate extrinsic, extrinsic it was run against
        self.tuned, self.name = False, ''
        self.exact_open = self.history_open = False


def read_segment(ix, t0):
    """(Hesai xyz, Livox xyz): the raw frames from host time `t0` on (1 s of Hesai, 3 s of Livox). Runs in a worker."""
    if not ix.hesai or 'livox_points' not in ix.host:
        raise ValueError('this recording needs both a decodable Hesai stream and Livox points')
    out = []
    for lane, span, n in (('hesai', 1_000_000_000, N_HESAI), ('livox_points', SEG_NS, N_LIVOX)):
        h = ix.host[lane]
        a = int(np.searchsorted(h, t0))
        b = min(int(np.searchsorted(h, t0 + span)), a + n)
        if b - a < n // 2:
            raise ValueError(f'only {b - a} {lane} frames in this segment (need about {n})')
        out.append(np.concatenate([ix.session.read_frame(lane, i)['xyz'] for i in range(a, b)]))
    return out[0], out[1]


def _lidar(e):
    """A calibration entry without its camera extrinsics (they change without a new lidar entry)."""
    return {k: v for k, v in (e or {}).items() if k != 'cameras'} or None


def fmt(v, d=3):
    return f'{v:+.{d}f}'.replace('-', '−')


def metrics(run, fit, rmse, source, tuned):
    return {'fitness_10cm': fit, 'rmse': rmse, 'starts_agree': run['agree'], 'starts': run['starts'],
            'seconds': run['seconds'], 'from_init': 'fine-tune' if tuned else run['from_init'], 'source': source}


class CalibScreen(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.tap, self.pool = win, win.tap, QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        st = self.st = win.calib_state = getattr(win, 'calib_state', None) or State()
        if st.reading and st.read is None:  # nothing to come: say so rather than wait
            st.reading, st.msg = False, ('Reading the segment was stopped by the theme change. Start again.', None)
        self.player = getattr(win, 'replay_player', None)
        self.ix, self.gate, self._setting = None, None, False
        st.cur = st.cur if st.run else calibration.load_latest()

        lidar_view = self.build_views()
        self.lidar_pane = self.build_pane()
        self.actions = self.build_bar()
        self.cam_page, self.scene_page = CamLidarPage(win), ScenePage(win)

        self.pages, self.sides, self.bars = QStackedWidget(), QStackedWidget(), QStackedWidget()
        for view, side, bar in ((lidar_view, self.lidar_pane, self.actions),
                                *((p, p.pane, p.bar) for p in (self.cam_page, self.scene_page))):
            self.pages.addWidget(view)
            self.sides.addWidget(side)
            self.bars.addWidget(bar)
        self.bars.setFixedHeight(56)
        mode = getattr(win, 'calib_mode', 0)
        self.mode = segments(list(MODES), mode, self.set_mode)
        self.column = QWidget()
        self.column.setFixedWidth(SIDE_WIDE)
        self.column.setLayout(V(self.mode, self.sides, spacing=10, margins=(0, 0, 0, 0)))
        self.dock = SidePane(self.column, 'the results', win.settings, 'calibrate')
        body = H(self.pages, self.dock, spacing=6, margins=(16, 0, 16, 8))
        body.setStretch(0, 1)
        self.setLayout(V(body, self.bars, spacing=0, margins=(0, 0, 0, 0)))
        self.set_mode(mode)

        self.timeline.seekRequested.connect(self.pick)
        self.tap.frame.connect(self.on_frame)
        if self.player:
            self.player.opened.connect(self.on_opened)
        self.timer = QTimer(self, interval=100, timeout=self.poll)
        self.timer.start()
        self.on_opened(self.player.ix if self.player else None)
        self.history()
        self.refresh()

    # ---------------------------------------------------------------- building
    def build_views(self):
        """The two views ("Now" and "New"), the line that says what they show, the timeline and the segment's words."""
        self.cur_view, self.cand_view = (PointViewport(preset='Top', legend=False, counts=False, controls=False,
                                                       settings=self.win.settings, flat_only=True) for _ in range(2))
        for v in (self.cur_view, self.cand_view):
            v.dist = 14.0  # the clouds within a room, not the 25 m rings
        self.now, self.new = ViewFrame(self.cur_view, 'Now', legend=True), ViewFrame(self.cand_view, 'New')
        self.note = L('Seen from above, points 0.5 to 30 m from the lidar. A point matches when a Livox point is within '
                      '10 cm of a Hesai surface.', 'meta', wrap=True)
        self.timeline = Timeline()
        self.seg_label = tabular(L('', 'meta', wrap=True))
        views = H(self.now, self.new, spacing=8, margins=(0, 0, 0, 0))
        w = QWidget()
        lay = V(views, self.note, self.timeline, self.seg_label, spacing=6, margins=(0, 0, 0, 0))
        lay.setStretch(0, 1)
        w.setLayout(lay)
        return w

    def build_pane(self):
        side, col = pane()
        self.head = HeadLine()
        self.status = L('', 'note', wrap=True)
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setAccessibleName('Progress')
        self.missing = note('warn', '', '')

        self.source = segments(['Live', 'From a recording'], self.st.source, self.set_source)
        self.source_box = QWidget()
        self.source_box.setLayout(V(L('Points from', 'meta'), self.source, spacing=4, margins=(0, 0, 0, 0)))

        self.rows = {'match': check_row('info', 'Points that match'), 'gap': check_row('info', 'Average gap'),
                     'agree': check_row('info', 'Repeat attempts agree')}
        self.rows['match'].setToolTip('The share of Livox points within 10 cm of a Hesai surface: with the calibration in '
                                      'use, then with the new one.')
        self.rows['gap'].setToolTip('The root mean square distance of the matching points only: points farther than 10 cm '
                                    'from a Hesai surface are not counted.')
        self.rows['agree'].setToolTip('How many of the best attempts, started from different guesses, landed within 2° '
                                      'and 5 cm of the best one.')
        self.big = self.rows['match'].value_l  # the figure the old screen showed large
        self.results = QWidget()
        self.results.setLayout(V(*self.rows.values(), spacing=0, margins=(0, 0, 0, 0)))

        self.numbers = tabular(L('', 'note', wrap=True))
        self.numbers.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.spin_box = QWidget()
        grid = QGridLayout(self.spin_box)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        self.spins = {}
        for i, (lab, key, k, step) in enumerate(SPINS):
            sp = QDoubleSpinBox()
            sp.setDecimals(3 if k == 1.0 else 2)
            sp.setRange(*((-5, 5) if k == 1.0 else (-360, 360)))
            sp.setSingleStep(step)
            sp.setSuffix(' m' if k == 1.0 else '°')
            sp.setAccessibleName(lab)
            sp.setFocusPolicy(Qt.StrongFocus)  # not by the wheel: it scrolls the pane
            sp.installEventFilter(self)
            sp.valueChanged.connect(lambda v, key=key, k=k: self.spin_changed(key, v / k))
            self.spins[key] = sp
            grid.addWidget(L(lab, 'meta'), (i % 3) * 2, i // 3)
            grid.addWidget(sp, (i % 3) * 2 + 1, i // 3)
        body = QWidget()
        body.setLayout(V(self.numbers, self.spin_box, spacing=10, margins=(0, 0, 0, 4)))
        self.exact = disclosure('Exact position and angles', body)

        hist = QWidget()
        self.hist = V(spacing=8, margins=(0, 0, 0, 4))
        hist.setLayout(self.hist)
        self.earlier = disclosure('Earlier calibrations', hist)
        self.tune_b = btn('Adjust by hand', 'quiet', 'sliders-horizontal')
        self.tune_b.setCheckable(True)

        for w in (self.head, self.status, self.progress_bar, self.missing, self.source_box, self.results, self.exact,
                  self.earlier):
            col.addWidget(w)
        col.addLayout(H(self.tune_b, None))
        col.addStretch(1)
        self.col = col
        self.exact.set_open(self.st.exact_open)
        self.earlier.set_open(self.st.history_open)
        self.tune_b.setChecked(self.st.tuning)
        self.spin_box.setVisible(self.st.tuning)
        self.tune_b.toggled.connect(self.adjust)
        self.exact.button.toggled.connect(self.exact_toggled)
        self.earlier.button.toggled.connect(lambda on: setattr(self.st, 'history_open', on))
        return side

    def build_bar(self):
        bar = ActionBar()
        self.way = WayButton(self.win)
        self.run_btn = btn('Start calibration', 'primary', large=True)
        self.reject_b = btn('Keep the old one', large=True)
        self.accept_b = btn('Use the new one', 'primary', 'check', large=True)
        bar.add(self.way.button, self.run_btn, self.reject_b, self.accept_b)
        self.run_btn.clicked.connect(self.run)
        self.accept_b.clicked.connect(self.accept)
        self.reject_b.clicked.connect(self.reject)
        return bar

    def set_mode(self, i):
        self.win.calib_mode = i
        self.mode.group.button(i).setChecked(True)
        for stack in (self.pages, self.sides, self.bars):
            stack.setCurrentIndex(i)

    def resizeEvent(self, e):
        self.column.setFixedWidth(SIDE_NARROW if self.window().width() < 1400 else SIDE_WIDE)
        super().resizeEvent(e)

    def adjust(self, on):
        """"Adjust by hand": the boxes under the exact figures, the first one ready for typing."""
        self.st.tuning = on
        if on:
            self.dock.set_open(True)
        self.spin_box.setVisible(on)
        if on:
            self.exact.set_open(True)
            self.spins['x'].setFocus()

    def exact_toggled(self, on):
        self.st.exact_open = on
        if not on:
            self.tune_b.setChecked(False)

    def eventFilter(self, box, e):
        if e.type() == QEvent.Wheel and not box.hasFocus():
            e.ignore()  # on to the pane
            return True
        return False

    # ---------------------------------------------------------------- source
    def on_opened(self, ix):
        ok = ix is not None and not isinstance(ix, Exception)
        self.ix = ix if ok else None
        self.timeline.set_index(self.ix)
        if self.ix and not (self.st.seg and self.ix.t0 <= self.st.seg < self.ix.t1):
            self.st.seg = self.ix.t0
        self.st.name = self.ix.path.name if self.ix else ''
        if self.ix:
            self.pick(self.st.seg)
        self.refresh()

    def set_source(self, i):
        self.st.source = i
        self.source.group.button(i).setChecked(True)
        self.refresh()

    def pick(self, t_host):
        """The segment starts at `t_host` (host ns) and runs 3 s, clipped to the recording."""
        if self.ix:
            self.st.seg = int(min(max(t_host, self.ix.t0), max(self.ix.t0, self.ix.t1 - SEG_NS)))
            self.timeline.span = (self.st.seg, self.st.seg + SEG_NS)
            self.timeline.set_playhead(self.st.seg)
            self.refresh()

    def blocked(self):
        """What a run needs and the app can see is missing: (why, the way there or None, its screen), else None."""
        if open3d_missing():
            return NO_OPEN3D, None, None
        if self.st.source == LIVE:
            streams = self.win.settings.streams
            if not {'hesai', 'livox_points'} <= set(streams):
                return 'Both lidars must be selected on the Record screen.', 'Go to Record', 0
            if self.win.rigd.view()['state'] != 'running':
                return "The sensors aren't running. Start them on the Record screen.", 'Go to Record', 0
            if self.tap.source != FUSED:
                return 'The view shows only one lidar. Set the Record view to Both lidars.', 'Go to Record', 0
        elif self.ix is None:
            return 'No recording is open. Open one in Review.', 'Go to Review', 1
        elif not self.ix.hesai or 'livox_points' not in self.ix.host:
            return 'This recording has no Hesai and Livox points together. Open another one.', 'Go to Review', 1
        return None

    # ---------------------------------------------------------------- run
    def busy(self):
        return self.st.job is not None or self.st.collect is not None or self.st.reading

    def say(self, text, token=None):
        self.st.msg = (text, token)
        self.status.setText(text)
        self.status.setVisible(bool(text))
        tint(self.status, token)

    def run(self):
        st = self.st
        if self.busy():  # the button reads Cancel
            self.cancel()
            return
        if missing := self.blocked():
            self.say(missing[0], 'warn')
            return self.refresh()
        st.cur = calibration.load_latest()
        st.source_of_run = 'live' if st.source == LIVE else f'replay {st.name}'
        if st.unlisted:  # it is in use: the new run is against it
            st.run = st.cand = st.tree = st.unlisted = None
        st.progress = (0.0, '')
        if st.source == LIVE:
            st.collect = {'hes': [], 'liv': [], 't': time.monotonic()}
            self.say(f'Hesai 0 of {N_HESAI} frames, Livox 0 of {N_LIVOX}')
        else:
            self.say('Reading the segment…')
            st.reading, st.read = True, Box()
            submit(self.pool, st.read, 'seg', read_segment, self.ix, st.seg)
        self.refresh()

    def cancel(self):
        if self.st.job:
            self.st.job.cancel()
        self.st.job = self.st.collect = None
        self.st.reading, self.st.read = False, None
        self.say('Cancelled')
        self.refresh()

    def on_read(self, msg):
        _, res = msg
        self.st.reading, self.st.read = False, None
        if isinstance(res, Exception):
            self.say(engine.plain_error(res), 'warn')
        else:
            self.start(*res)
        self.refresh()

    def on_frame(self, f):
        """Live source: gather frames from the tap. Its Livox layer is already fused with the extrinsic it applies, so undo it."""
        c = self.st.collect
        if c is None or f['layers'] is None:
            return
        by = {name: xyz for name, xyz, _, _ in f['layers']}
        for key, cap in (('hes', N_HESAI), ('liv', N_LIVOX)):
            xyz = by.get(key)
            if xyz is not None and len(xyz) and len(c[key]) < cap and not (c[key] and c[key][-1] is xyz):  # `is`: the tap re-sends a frame still fresh
                c[key].append(xyz)
        if len(c['hes']) == N_HESAI and len(c['liv']) == N_LIVOX:
            self.st.collect = None
            ext = self.tap.extrinsic
            liv = np.concatenate(c['liv'])
            if ext is not None:
                liv = apply(np.linalg.inv(to_T(ext)), liv)
            self.start(np.concatenate(c['hes']), liv)
        else:
            self.st.progress = ((len(c['hes']) + len(c['liv'])) / (N_HESAI + N_LIVOX), '')
            self.say(f"Hesai {len(c['hes'])} of {N_HESAI} frames, Livox {len(c['liv'])} of {N_LIVOX}")
            self.progress_bar.setValue(int(self.st.progress[0] * 100))

    def start(self, hes, liv):
        self.st.job = engine.Job(hes, liv, self.st.cur)
        self.st.progress = (0.0, 'Starting')
        self.say('Starting…')
        self.refresh()

    def poll(self):
        st = self.st
        # only the screen on show takes a read: one replaced by a theme change still ticks until it is deleted
        if st.reading and st.read and self.win.stack.widget(2) is self:
            self.on_read(st.read.pop())
        if st.collect is not None and time.monotonic() - st.collect['t'] > LIVE_TIMEOUT_S:
            st.collect = None
            self.say('No frames from the live view. Start the sensors on the Record screen.', 'warn')
            self.refresh()
        if st.job is None:
            if not self.busy() and self.blocked() != self.gate:  # something came or went meanwhile
                self.refresh()
            return
        for ev in st.job.poll():
            if ev[0] == 'progress':
                st.progress = (ev[1], ev[2])
                self.say(f'{ev[2]}, {ev[1] * 100:.0f}%')
                self.progress_bar.setValue(int(ev[1] * 100))
            elif ev[0] == 'done':
                st.job = None
                st.run, st.cand, st.tuned = ev[1], {k: ev[1][k] for k in engine.KEYS}, False
                st.run['source'], st.unlisted, st.half = st.source_of_run, None, False
                st.tree = cKDTree(ev[1]['hesai'])
                self.say('Done. Nothing changes until you accept.', 'ok')
                self.refresh(new_values=True)
                self.win.refresh_steps()
            else:
                st.job = None
                self.say(ev[1], 'warn')
                self.refresh()

    # ---------------------------------------------------------------- result
    def spin_changed(self, key, value):
        """A spin box moved (by hand, not by refresh): only that value changes, the others keep full precision."""
        if self.st.cand is None or self._setting:
            return
        if self.st.unlisted:  # a change to what is in use is a new candidate, compared with it
            self.st.cur, self.st.unlisted, self.st.half = calibration.load_latest(), None, True
            self.st.run['current_fitness'] = fitness(self.st.run['livox'], self.st.tree, to_T(self.st.cur))[0]
            self.say('Changed by hand. Nothing of this change is in use yet.', 'warn')
        self.st.cand[key] = value
        self.st.tuned = True
        self.refresh()

    def accept(self):
        st = self.st
        if st.run is None:
            return
        fit, rmse = fitness(st.run['livox'], st.tree, to_T(st.cand))
        src = st.run.get('source') or ('live' if st.source == LIVE else f'replay {st.name}')
        note = f"self-calibration, {src}" + (', fine-tuned' if st.tuned else '')
        said = metrics(st.run, fit, rmse, src, st.tuned)
        try:
            saved = calibration.save_new(st.cand, said, note)
        except OSError as e:  # the result stays on screen, so it can be tried again
            now = calibration.load_latest()
            if now and now.get('note') == note and json.dumps(now.get('metrics'), sort_keys=True) == json.dumps(
                    said, sort_keys=True) and all(now.get(k) == float(st.cand[k]) for k in engine.KEYS):
                st.unlisted = str(e)  # calibration.json was written; only the list of earlier ones was not
                self.say(f"In use now, but it couldn't be added to Earlier calibrations: {e}", 'warn')
                return self.use(now)
            self.say(f'Could not save the calibration: {e}', 'warn')
            return self.refresh()
        st.run = st.cand = st.tree = st.unlisted = None
        st.cur, st.tuned, st.half = saved, False, False
        self.say('Saved. The Record view and Review (latest) now use it.', 'ok')
        self.use(saved)

    def use(self, saved):
        """Hand a calibration that calibration.json now holds to the views that draw with it."""
        self.tap.extrinsic = saved  # the Live view and the Replay "latest" choice use it from the next frame
        if self.player and self.player.ix:
            self.player.set_calibration(self.player.cal_mode)
        self.history()
        self.refresh()
        self.win.refresh_steps()

    def reject(self):
        kept, half = self.st.unlisted, self.st.half
        self.st.run = self.st.cand = self.st.tree = self.st.unlisted = None
        self.st.half = False
        if half and not kept:
            self.st.cur = calibration.load_latest()
            self.say('The change by hand was dropped. The result you saved before it is in use. It is not listed in '
                     'Earlier calibrations.', 'warn')
        elif kept:
            self.st.cur = calibration.load_latest()
            self.say('In use. It is not listed in Earlier calibrations.', 'warn')
        else:
            self.say('Nothing was saved. The calibration in use is unchanged.')
        self.refresh()
        self.win.refresh_steps()

    # ---------------------------------------------------------------- display
    def scores(self):
        """(match, average gap in m) of the shown candidate, adjustments included."""
        return fitness(self.st.run['livox'], self.st.tree, to_T(self.st.cand))

    def draw(self, frame, ext, run, sub, idle):
        if run is None:
            frame.view.set_layers([], np.empty(0, VERTEX))
            return frame.set('', idle)
        liv = apply(to_T(ext), run['livox']) if ext else run['livox']
        frame.view.set_layers([('hes', run['hesai'].astype(np.float32), None, None), ('liv', liv.astype(np.float32), None, None)])
        frame.set(sub, '')

    def refresh(self, new_values=False):
        """Everything the state shows; `new_values`: a new result, so the boxes take it even where one has the focus."""
        st, run = self.st, self.st.run
        busy, missing = self.busy(), None if self.busy() else self.blocked()
        self.gate = missing
        ok = run is not None
        fit = rmse = was = None
        if ok:
            fit, rmse = self.scores()
            was = run['current_fitness']
        working = 'Working…' if busy else ''
        d = 1 if st.tuned else 0  # by hand: a tenth of a point shows which way a value should go
        self.now.title.setText('Before' if st.unlisted else 'Now')
        self.draw(self.now, st.cur, run, ok and (f'{pct(was, d)} match' if st.cur else 'Not calibrated: the raw Livox points'),
                  working or ('The two lidars as they line up now show here after a run.' if st.cur else
                              'No calibration yet.'))
        self.draw(self.new, st.cand, run, ok and f"{pct(fit, d)} match{', adjusted by hand' if st.tuned else ''}",
                  working or 'The new alignment shows here after a run.')
        self.refresh_head(busy, fit, was)
        self.refresh_figures(fit, rmse, was, new_values)
        self.status.setText(st.msg[0])
        self.status.setVisible(bool(st.msg[0]))
        tint(self.status, st.msg[1])
        self.progress_bar.setVisible(busy)
        self.progress_bar.setValue(int(st.progress[0] * 100) if busy else 0)
        self.missing.setVisible(bool(missing))
        if missing:
            self.missing.set('warn', 'Not ready to start', missing[0])
        replay = st.source == REPLAY
        self.timeline.setVisible(replay and self.ix is not None)
        self.seg_label.setVisible(replay and self.ix is not None)
        if replay and self.ix:
            self.seg_label.setText(f'The 3 s used start at {clock((st.seg - self.ix.t0) / 1e9)} of '
                                   f'{friendly_name(st.name)}. Click the timeline to move them.')
        for w in (self.results, self.exact, self.tune_b):
            w.setVisible(ok)
        # where the points come from: up front before a run, out of the result's way after it
        self.col.removeWidget(self.source_box)
        self.col.insertWidget(self.col.indexOf(self.earlier) + 2 if ok else self.col.indexOf(self.results), self.source_box)
        self.refresh_bar(busy, missing, fit, was)

    def refresh_head(self, busy, fit, was):
        st, run = self.st, self.st.run
        if busy:
            what = 'Collecting live frames' if st.collect is not None else 'Reading the segment' if st.reading else \
                'Lining up the lidars'
            return self.head.set('none', what, 'Keep the rig and the scene still.' if st.collect is not None else
                                 'This takes a moment. You can cancel.')
        if run is None:
            return self.head.set('none', 'Line up the two lidars', self.in_use())
        state, title, sub = HEADLINES[verdict(was, fit, 1 if st.tuned else 0)]
        if run['agree'] < run['starts']:
            state = 'warn'
            sub += f" Only {run['agree']} of {run['starts']} repeat attempts agree."
        if st.tuned:
            sub = f'Adjusted by hand. {sub}'
        self.head.set(state, title, sub)

    def in_use(self):
        """What the calibration in use is, as far as its entry says."""
        cur = self.st.cur
        if not cur:
            return 'This rig has no calibration yet.'
        state, when = progress.calibrate(cur, time.time())
        fit = (cur.get('metrics') or {}).get('fitness_10cm')
        match = f', with a {pct(fit)} match' if isinstance(fit, (int, float)) else ''
        return f'The one in use: {when.lower()}{match}.'

    def refresh_figures(self, fit, rmse, was, new_values):
        st, run = self.st, self.st.run
        if run is None:
            self.numbers.setText('')
            return
        rows = self.rows
        d = 1 if st.tuned else 0
        up = was is not None and verdict(was, fit, d) == 'better'
        down = was is not None and shown(fit, d) < shown(was, d)
        rows['match'].set('ok' if up else 'warn' if down else 'info',
                          pct(fit, d) if was is None else f'{pct(was, d)} to {pct(fit, d)}')
        gap = f'{rmse * 100:.1f}\u00a0cm' if np.isfinite(rmse) else 'No matching points'
        rows['gap'].set('info' if np.isfinite(rmse) else 'warn', gap)
        agree, starts = run['agree'], run['starts']
        rows['agree'].set('warn' if agree < starts else 'ok' if starts > 1 else 'info', f'{agree} of {starts}',
                          'Of the run, not of your adjustment' if st.tuned else '')
        c, old = st.cand, st.cur
        if old:
            dyaw = (np.degrees(c['yaw'] - old['yaw']) + 180) % 360 - 180
            change = f"Change from the one in use: yaw {fmt(dyaw, 1)}°, z {fmt((c['z'] - old['z']) * 100, 0)} cm"
        else:
            change = 'First estimate: nothing to compare with'
        before = '' if was is None else f' ({was * 100:.1f}% with the one in use)'
        self.numbers.setText('<br>'.join((
            'Livox to Hesai',
            f"Position: x {fmt(c['x'])}, y {fmt(c['y'])}, z {fmt(c['z'])} m",
            'Angles: ' + ', '.join(f'{k} {fmt(np.degrees(c[k]), 2)}°' for k in ('roll', 'pitch', 'yaw')),
            change, f'Match: {fit * 100:.1f}%{before}', f'Average gap: {gap}', f"The run took {run['seconds']:.0f} s")))
        self._setting = True
        for _, key, k, _ in SPINS:
            if new_values or not self.spins[key].hasFocus():
                self.spins[key].setValue(c[key] * k)
        self._setting = False

    def refresh_bar(self, busy, missing, fit, was):
        st, run = self.st, self.st.run
        ok = run is not None
        for b in (self.accept_b, self.reject_b):
            b.setEnabled(ok and not busy)  # not while a new run is about to replace the result
            b.setVisible(ok)
        self.reject_b.setText('Done' if st.unlisted else 'Discard it' if ok and was is None else 'Keep the old one')
        self.accept_b.setText('Try again' if st.unlisted else 'Use the new one')
        # the filled button is the safer choice: the old one, when the new is worse or the attempts disagree
        old = bool(ok and not st.unlisted and was is not None and (
            run['agree'] < run['starts'] or verdict(was, fit, 1 if st.tuned else 0) == 'worse'))
        set_role(self.accept_b, 'outline' if old else 'primary', 'check')
        set_role(self.reject_b, 'primary' if old else 'outline')
        self.run_btn.setEnabled(busy or not missing)
        self.run_btn.setToolTip(missing[0] if missing else '')
        self.way.lead(*(missing[1:] if missing and not ok else (None,)))
        if busy:
            self.run_btn.setText('Cancel')
            set_role(self.run_btn, 'quiet' if ok else 'outline', 'x')
            title = 'Running again…' if ok else 'Calibrating…'
            sub = 'The result shown is from the last run.' if ok else 'Nothing changes until you accept.'
        elif ok:
            self.run_btn.setText('Run again')
            set_role(self.run_btn, 'quiet')
            title = 'In use now' if st.unlisted else 'Use the new alignment?'
            sub = (f"It couldn't be added to Earlier calibrations: {st.unlisted}" if st.unlisted else
                   st.msg[0] if st.msg[1] == 'warn' else 'Nothing changes until you accept.')
        else:
            self.run_btn.setText('Start calibration')
            set_role(self.run_btn, 'primary', 'scan-line')
            title = 'Line up the two lidars'
            sub = missing[0] if missing else 'Hold the rig still for about 5 seconds, then start.'
        self.actions.set_text(title, sub)

    def history(self):
        """The newest six calibrations; rebuilt only when one is added (Accept)."""
        while self.hist.count():
            w = self.hist.takeAt(0).widget()
            w.hide()
            w.setParent(None)
            w.deleteLater()
        active = calibration.load_latest()
        marked = False
        for e in calibration.history()[:6]:
            m = e.get('metrics') or {}
            when = datetime.fromisoformat(e['utc'].replace('Z', '+00:00')).astimezone()
            fit = m.get('fitness_10cm')
            on = not marked and _lidar(e) == _lidar(active)  # the entry whose content is calibration.json (camera entries aside), not just the newest
            marked = marked or on
            imported = m.get('source') in (None, 'imported')
            what = 'Imported' if imported else f'{pct(fit)} match' if isinstance(fit, (int, float)) else 'No match figure'
            row = QWidget()
            row.value = tabular(L(what + (', in use' if on else ''), 'metaw'))
            if on:
                tint(row.value, 'ok')
            said = str(e.get('note') or ('from hesai_livox' if imported else ''))
            noted = L(said.replace('&', '&amp;').replace('<', '&lt;').replace('_', '_\u200b'), 'meta', wrap=True)
            row.setLayout(V(H(tabular(L(f'{when.day} {when:%b}, {when:%H:%M}', 'metaw')), None, row.value), noted,
                            spacing=1, margins=(0, 0, 0, 0)))
            self.hist.addWidget(row)
        if not self.hist.count():
            self.hist.addWidget(L('No calibration yet', 'meta'))
