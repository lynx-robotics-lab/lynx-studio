"""SCENE (DEPTH) mode of the Calibrate screen: camera–lidar extrinsics from a still scene (logic in `scene`).

Capture a view: the last 3 s of lidar (Livox + Hesai, Livox frame) and SNAPS full-resolution depth snapshots from lynx-zed
(`shm.want_snapshot`; depth must be on for the camera, from the Record screen, whose heartbeat owns the depth settings: this
page never writes them). Solve runs `scene.solve` in engine.Job's spawned process. The live image shows the lidar
projected with the result, else the saved calibration. State lives on `win.scene_state`.
"""
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QProgressBar, QWidget

from ..elements import ActionBar, HeadLine, btn, check_row, disclosure
from ..live.screen import tint
from ..replay.player import submit
from ..widgets import H, L, V, segments, steps, tabular
from ..zed import shm
from . import board, camlidar_flow as CF, engine, scene
from .engine import apply, plain_error, to_T
from .parts import CamImage, WayButton, pane, set_role

SNAPS = 3  # depth snapshots per view, median-combined
SNAP_TIMEOUT_S = 8.0
LIDAR_S = 3.0  # lidar accumulated per view (the Livox pattern fills in over ~3 s)
MIN_LIDAR = 5000
KEEP_VIEWS = 10  # captured views kept on disk (~/.cache/lynx-studio/scene) for a later look


def save_view(serial, v):
    """The view as a compressed npz in ~/.cache/lynx-studio/scene (the newest KEEP_VIEWS kept): depth, K, lidar
    (float32, Livox frame), image, the board pose if seen. Best effort: a full disk only loses the copy."""
    d = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'lynx-studio' / 'scene'
    try:
        d.mkdir(parents=True, exist_ok=True)
        b = v['board']
        utc = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        np.savez_compressed(d / f'{serial}-{utc}.npz', depth=v['depth'], K=v['K'], lidar=v['lidar'].astype(np.float32),
                            img=v['img'], board_R=b['R'] if b else np.zeros(0), board_t=b['t'] if b else np.zeros(0),
                            down_cam=v.get('down_cam') if v.get('down_cam') is not None else np.zeros(0),
                            down_lidar=v.get('down_lidar') if v.get('down_lidar') is not None else np.zeros(0),
                            board=json.dumps(board.asdict(v['spec'])) if v['spec'] is not None else '')
        for old in sorted(d.glob('*.npz'))[:-KEEP_VIEWS]:
            old.unlink()
    except OSError:
        pass


class SceneState:
    def __init__(self):
        self.serial, self.views, self.result, self.job = None, [], None, None
        self.snap = None  # capture in progress: {'depths', 'img', 'seq', 't0', 'lidar'}
        self.acc, self.liv, self.hes = CF.Accumulator(LIDAR_S), None, None
        self.overlay, self.msg, self.progress = True, ('', None), None
        self.how_open = self.numbers_open = False
        self.aside = None  # the result a running solve is to replace: not usable meanwhile, back if it fails


def weak(r):
    """Few starts agree, or another pose fits half as well: the scene only just pins the pose down."""
    return r['agree'] < 3 or r['rival'] > 0.5


def zed_status(serial):
    try:
        with open(shm.status_path(serial)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


class ScenePage(QWidget):
    _done = Signal(object)

    def __init__(self, win):
        super().__init__()
        self.win, self.tap, self.settings = win, win.tap, win.settings
        st = self.st = win.scene_state = getattr(win, 'scene_state', None) or SceneState()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.busy, self.drawing, self.seq = False, False, None
        self.depth = None  # the camera's depth as its status last said: (on, mode, problems)
        self.image = CamImage()
        self.setLayout(V(self.image, spacing=0, margins=(0, 0, 0, 0)))
        serials = [c['serial'] for c in self.settings.cameras]
        if st.serial not in serials:
            st.serial, st.views, st.result = (serials[0] if serials else None), [], None
        self.pane = self.build_pane(serials)
        self.bar = self.build_bar()
        self._done.connect(self.on_done)
        self.tap.frame.connect(self.on_frame)
        self.timer = QTimer(self, interval=100, timeout=self.poll)
        self.read_depth()
        self.refresh()

    def build_pane(self, serials):
        st = self.st
        side, col = pane()
        self.head = HeadLine()
        self.cam = (segments([f'ZED {s}' for s in serials], serials.index(st.serial), lambda i: self.set_camera(serials[i]))
                    if serials else QWidget())
        self.status = L('', 'note', wrap=True)
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setAccessibleName('Progress')

        self.rows = {'depth': check_row('off', 'Depth', 'Unknown'),
                     'pts': check_row('off', f'Lidar points, last {LIDAR_S:g} s', '0'),
                     'views': check_row('info', 'Views captured', '0')}
        self.depth_l, self.r_pts, self.r_views = (self.rows[k].value_l for k in ('depth', 'pts', 'views'))
        inputs = QWidget()
        inputs.setLayout(V(*self.rows.values(), spacing=0, margins=(0, 0, 0, 0)))

        self.fit = {'match': check_row('info', 'Points that match the depth'), 'gap': check_row('info', 'Depth gap'),
                    'agree': check_row('info', 'Starts that agree'), 'rival': check_row('info', 'Next best pose'),
                    'gravity': check_row('info', 'Down, from the IMUs')}
        self.fit['match'].setToolTip('Lidar points off the floor that agree with the depth, of those the camera sees')
        self.fit['agree'].setToolTip('How many of the solver\'s starting guesses landed on this pose')
        self.fit['rival'].setToolTip('The matches of the best clearly different pose, against this one')
        self.results = QWidget()
        self.results.setLayout(V(*self.fit.values(), spacing=0, margins=(0, 0, 0, 0)))
        self.res_l = tabular(L('', 'note', wrap=True))
        self.res_l.setTextFormat(Qt.PlainText)
        self.res_l.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.numbers = disclosure('All numbers', self.res_l)

        self.views_l = tabular(L('', 'note', wrap=True))
        self.views_l.setTextFormat(Qt.PlainText)
        self.clear_b = btn('Clear views', 'quiet', 'trash')
        self.more_b = btn('Capture view', tip='Add another view')  # the bar's, once a result has the bar
        views = QWidget()
        views.setLayout(V(L('Views', 'h'), self.views_l, H(self.more_b, self.clear_b, None), spacing=6, margins=(0, 0, 0, 0)))
        self.ov_c = QCheckBox('Lidar overlay on the image')
        self.ov_c.setChecked(st.overlay)
        self.ov_c.toggled.connect(lambda v: setattr(st, 'overlay', v))
        how = steps('Turn depth on for this camera on the Record screen (Neural plus, fill off).',
                    'Point it at upright things 1–3.5 m away: the lander, boxes, a wall. Floor alone is not enough, '
                    'and depth beyond 3.5 m is not used.',
                    'Keep the rig and scene still, then capture a view. A second view with the lander moved makes the fit stronger.',
                    'Solve, check the overlay, then use it. A ChArUco board in view is used as a check.')
        self.how = disclosure('How to take good views', how)
        for w in (self.head, self.cam, self.status, self.progress_bar, self.results, self.numbers, inputs, views,
                  self.ov_c, self.how):
            col.addWidget(w)
        col.addStretch(1)
        self.how.set_open(st.how_open)
        self.numbers.set_open(st.numbers_open)
        self.how.button.toggled.connect(lambda on: setattr(st, 'how_open', on))
        self.numbers.button.toggled.connect(lambda on: setattr(st, 'numbers_open', on))
        self.clear_b.clicked.connect(self.clear)
        return side

    def build_bar(self):
        bar = ActionBar()
        self.way = WayButton(self.win)
        self.cancel_b = btn('Cancel', large=True, tip='Stop solving')
        self.capture_b = btn('Capture view', large=True)
        self.solve_b = btn('Solve', large=True)
        self.reject_b = btn('Discard it', large=True)
        self.accept_b = btn('Use it', 'primary', 'check', large=True, tip='Save this camera alignment to calibration.json')
        bar.add(self.way.button, self.cancel_b, self.capture_b, self.solve_b, self.reject_b, self.accept_b)
        self.cancel_b.clicked.connect(self.cancel)
        for b in (self.capture_b, self.more_b):
            b.clicked.connect(self.capture)
        self.solve_b.clicked.connect(self.solve)
        self.accept_b.clicked.connect(self.accept)
        self.reject_b.clicked.connect(self.reject)
        return bar

    def showEvent(self, e):
        if self.st.serial is not None:
            CF.full_res(self.st.serial, True)  # the camera's own resolution, not the downscaled preview
        self.timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        if self.st.serial is not None:
            CF.full_res(self.st.serial, False)
        super().hideEvent(e)

    def set_camera(self, serial):
        if serial != self.st.serial:
            if self.st.serial is not None:
                CF.full_res(self.st.serial, False)
            if self.isVisible():
                CF.full_res(serial, True)
            if self.st.job is not None:
                self.st.job.cancel()
            self.st.serial, self.st.views, self.st.result, self.st.snap, self.st.job = serial, [], None, None, None
            self.st.aside = None
            self.read_depth()
            self.refresh()

    def T_lh(self):
        ext = self.tap.extrinsic
        return None if ext is None else np.linalg.inv(to_T(ext))

    def T(self):
        """The lidar -> camera transform to draw with: this result, else the saved calibration."""
        return self.st.result['T'] if self.st.result else CF.saved_T(self.st.serial)

    # ---------------------------------------------------------------- inputs
    def on_frame(self, f):
        """Tap frames, back in the Livox frame (as CamLidarPage.on_frame); Hesai points too when the extrinsic is known."""
        if f['layers'] is None or not self.isVisible():
            return
        by = {name: xyz for name, xyz, _, _ in f['layers']}
        starts = f.get('starts') or {}
        Ti = self.T_lh()
        liv = hes = None
        if by.get('liv') is not None and starts.get('liv') and len(by['liv']):
            liv = self.st.liv = apply(Ti, by['liv']) if Ti is not None else np.asarray(by['liv'], float)
        if Ti is not None and by.get('hes') is not None and starts.get('hes') and len(by['hes']):
            hes = self.st.hes = apply(Ti, by['hes'])
        if liv is not None or hes is not None:
            self.st.acc.add(time.monotonic(), np.empty((0, 3)) if liv is None else liv, hes)
        imu = f.get('imu')  # the Livox IMU's recent samples: at rest its accelerometer points up (Livox frame)
        if imu is not None and len(imu['acc']):
            self.st.lidar_down = -np.mean(imu['acc'][-200:], 0)

    def lidar(self):
        now = time.monotonic()
        liv, hes = self.st.acc.cloud(now - LIDAR_S, now)
        return liv if hes is None else np.concatenate([liv, hes])

    def read_depth(self):
        """What the camera's status says about depth; True when that changed."""
        if self.st.serial is None:
            return False
        stat = zed_status(self.st.serial)
        if not stat:  # no status at all: the camera's process isn't there to say anything about depth
            changed, self.depth = self.depth is not None, None
            return changed
        on = stat.get('depth') == 'on'
        warn = [] if not on else (['mode is not Neural plus'] if stat.get('depth_mode') != 'NEURAL_PLUS' else []) + (
            ['fill is on (filled depth is made up): turn it off']
            if self.settings.depth_settings(self.st.serial).get('fill') else [])
        now = on, str(stat.get('depth_mode') or 'unknown mode').replace('_', ' '), tuple(warn)
        changed, self.depth = now != self.depth, now
        return changed

    def show_inputs(self):
        """The depth and lidar rows: what a capture would get now."""
        row = self.rows['depth']
        if self.depth is None:
            row.set('off', 'Unknown', "The camera isn't running")
        else:
            on, mode, warn = self.depth
            row.set('warn' if warn or not on else 'ok', 'On' if on else 'Off',
                    '; '.join([mode, *warn]) if on else 'Turn it on for this camera on the Record screen')
        n = sum(len(f[1]) + (0 if f[2] is None else len(f[2])) for f in list(self.st.acc.frames))
        self.rows['pts'].set('ok' if n >= MIN_LIDAR else 'warn', f'{n:,}',
                             '' if n >= MIN_LIDAR else f'A view needs {MIN_LIDAR:,}: are the lidars running?')

    def poll(self):
        st = self.st
        if st.serial is None:
            return
        if st.job is not None:
            self.poll_job()
        if st.snap is not None:
            self.poll_snap()
        if self.read_depth():
            self.refresh()
        self.show_inputs()
        CF.full_res(st.serial, True)  # (re)asserted: cheap, and survives a lynx-zed restart clearing /dev/shm
        r = shm.latest(st.serial)
        if r is None or r[2] == self.seq or self.busy or self.drawing:
            return
        img, _, self.seq = r
        intr = CF.zed_intrinsics(st.serial)
        T = self.T()
        pts = [p for p in (st.liv, st.hes) if p is not None]
        text = f'ZED {st.serial}, {img.shape[1]}×{img.shape[0]}'
        if st.overlay and T is not None and pts and intr:
            text += '. Lidar drawn with ' + ('this result' if st.result else 'the saved calibration')
            self.drawing = True  # a 2K overlay takes tens of ms: off the GUI thread
            submit(self.pool, self._done, ('img', st.serial), lambda: (CF.overlay(
                img, np.concatenate(pts), T, CF.K_of(intr, (img.shape[1], img.shape[0])), radius=3), text))
            return
        if st.overlay and T is None:
            text += '. No calibration yet: capture, then solve'
        self.image.set_image(img, text)

    # ---------------------------------------------------------------- capture
    def capture(self):
        st = self.st
        stat = zed_status(st.serial)
        if not stat:
            return self.say("The camera isn't running: start the preview on the Record screen first.", 'warn')
        if stat.get('depth') != 'on':
            return self.say('Depth is off for this camera: turn it on for it on the Record screen first.', 'warn')
        lid = self.lidar()
        if len(lid) < MIN_LIDAR:
            return self.say(f'Only {len(lid):,} lidar points in the last {LIDAR_S:g} s: are the lidars running?', 'warn')
        old = shm.read(shm.snap_path(st.serial), depth=True)  # what is already there is not this capture's
        st.snap = {'depths': [], 'img': None, 'seq': old[3] if old else None, 't0': time.monotonic()}
        shm.want_snapshot(st.serial)
        self.say(f'Capturing depth 1 / {SNAPS}… keep everything still.')
        self.refresh()

    def poll_snap(self):
        st, s = self.st, self.st.snap
        if os.path.exists(shm.snap_flag(st.serial)):
            if time.monotonic() - s['t0'] > SNAP_TIMEOUT_S:
                st.snap = None
                try:
                    os.unlink(shm.snap_flag(st.serial))
                except FileNotFoundError:
                    pass
                self.say('No depth snapshot from the camera (is depth on?). Nothing captured.', 'warn')
                self.refresh()
            return
        r = shm.read(shm.snap_path(st.serial), depth=True)
        if r is None or r[3] == s['seq']:
            st.snap = None
            self.say('The camera sent no new depth snapshot. Nothing captured.', 'warn')
            return self.refresh()
        img, depth, _, s['seq'] = r
        s['depths'].append(depth)
        s['img'] = img if s['img'] is None else s['img']
        if len(s['depths']) < SNAPS:
            s['t0'] = time.monotonic()
            shm.want_snapshot(st.serial)
            return self.say(f"Capturing depth {len(s['depths']) + 1} / {SNAPS}… keep everything still.")
        st.snap = None
        intr = CF.zed_intrinsics(st.serial)
        if not intr:
            self.say('No intrinsics from lynx-zed yet.', 'warn')
            return self.refresh()
        K = CF.K_of(intr, (img.shape[1], img.shape[0]))
        self.busy = True
        self.say('Preparing the view…')
        # the lidar of the last LIDAR_S, which covers the snapshots (not the moment before the click)
        # down in both frames (measured, not a layout): settles a scene that fits upright and upside down
        down_cam = scene.down_from_quat(zed_status(st.serial).get('imu_quat_xyzw'))
        submit(self.pool, self._done, ('view', st.serial), scene.make_view, s['depths'], s['img'], K, self.lidar(),
               board.from_dict(self.settings.board), down_cam, getattr(st, 'lidar_down', None))
        self.refresh()

    def clear(self):
        self.st.views, self.st.result, self.st.aside = [], None, None
        self.say('Views cleared.')
        self.refresh()

    # ---------------------------------------------------------------- solve
    def solve(self):
        st = self.st
        views = [{k: v for k, v in x.items() if k != 'img'} for x in st.views]  # the solver needs no image
        st.job = engine.Job(fn=scene.solve, args=(views, CF.saved_T(st.serial), self.T_lh()))
        st.progress, st.aside, st.result = (0.0, 'Starting'), st.result, None
        self.say('Starting…')
        self.refresh()

    def cancel(self):
        if self.st.job is not None:
            self.st.job.cancel()
            self.st.job = None
            self.say('Cancelled' + ('. The earlier result is still here.' if self.restore() else ''))
            self.refresh()

    def restore(self):
        """Bring back the result a solve that gave none was to replace; True if there was one."""
        st = self.st
        st.result, st.aside = st.result or st.aside, None
        return st.result is not None

    def poll_job(self):
        st = self.st
        for ev in st.job.poll():
            if ev[0] == 'progress':
                st.progress = ev[1:]
                self.say(f'{ev[2]}, {ev[1] * 100:.0f}%')
                self.progress_bar.setValue(int(ev[1] * 100))
            elif ev[0] == 'done':
                st.result, st.aside = ev[1], None
                r = st.result
                unsure = weak(r)
                self.say('Solved, but the scene only just pins the pose down: check the overlay sits on the edges, or add '
                         'a view with the scene changed.' if unsure else
                         'Solved. Check the overlay and the numbers, then use it.', 'warn' if unsure else 'ok')
            else:
                kept = '. The earlier result is still here.' if self.restore() else ''
                self.say(f'Solve failed: {ev[1]}{kept}', 'warn')
        if st.job.finished:
            st.job = None
            self.refresh()

    def on_done(self, msg):
        (tag, serial), r = msg
        if tag == 'img':
            self.drawing = False
            if not isinstance(r, Exception) and serial == self.st.serial:
                self.image.set_image(*r)
            return
        self.busy = False
        if isinstance(r, Exception):
            self.say(plain_error(r), 'warn')
        elif serial == self.st.serial:
            self.st.views.append(r)
            self.st.result = self.st.aside = None  # it was solved without this view
            save_view(serial, r)
            b = r['board']
            self.say(f"View {len(self.st.views)} captured" + (' (board seen).' if b is not None else '.'), 'ok')
        self.refresh()

    def accept(self):
        st = self.st
        if st.result is None:
            return
        v = st.views[0]
        size = (v['depth'].shape[1], v['depth'].shape[0])
        cam = self.settings.camera(st.serial) or {}
        try:
            CF.save(st.serial, scene.entry(st.result, v['K'], size, cam.get('resolution'), len(st.result['per_view'])))
        except OSError as e:
            self.say(f'Could not save: {e}', 'warn')
            return self.refresh()
        self.say(f'Saved to calibration.json (cameras → {st.serial}).', 'ok')
        st.result = None
        self.refresh()

    def reject(self):
        self.st.result = None
        self.say('Discarded. Nothing was saved.')
        self.refresh()

    def say(self, text, token=None):
        self.st.msg = (text, token)
        self.status.setText(text)
        self.status.setVisible(bool(text))
        tint(self.status, token)

    def refresh(self):
        st = self.st
        self.status.setText(st.msg[0])
        self.status.setVisible(bool(st.msg[0]))
        tint(self.status, st.msg[1])
        busy = self.busy or st.job is not None or st.snap is not None
        self.rows['views'].set('info', str(len(st.views)))
        self.views_l.setText('\n'.join(
            f"{i + 1}.  {np.isfinite(v['depth']).mean() * 100:.0f}% depth, {len(v['lidar']):,} lidar points"
            + (', board seen' if v['board'] is not None else '') for i, v in enumerate(st.views)) or 'No views yet')
        self.cam.setEnabled(not busy)  # a running capture or solve belongs to this camera
        off = self.depth is None or not self.depth[0]  # no capture: depth is off, or no camera to say
        for b in (self.capture_b, self.more_b):
            b.setEnabled(st.serial is not None and not busy and not off)
        self.clear_b.setEnabled(bool(st.views) and not busy)
        self.solve_b.setEnabled(bool(st.views) and not busy)
        self.accept_b.setEnabled(st.result is not None and not busy)
        self.reject_b.setEnabled(st.result is not None and not busy)
        self.progress_bar.setVisible(st.job is not None)
        if st.job is None:
            self.progress_bar.setValue(0)
        self.show_inputs()
        self.refresh_result()
        self.refresh_step(off)

    def refresh_result(self):
        r = self.st.result
        self.results.setVisible(r is not None)
        self.numbers.setVisible(r is not None)
        if r is None:
            self.res_l.setText('Solve needs one captured view; two or three are better.')
            return
        share = r['good'] / max(1, r['seen'])
        self.fit['match'].set('info', f"{100 * share:.0f}%", f"{r['good']:,} of {r['seen']:,} off the floor")
        self.fit['gap'].set('info', 'Unknown' if r['rms_mm'] is None else f"{r['rms_mm']:.1f}\u00a0mm")
        self.fit['agree'].set('warn' if r['agree'] < 3 else 'info', f"{r['agree']} of {r['starts']}")
        self.fit['rival'].set('warn' if r['rival'] > 0.5 else 'info', f"{100 * r['rival']:.0f}%",
                              'Matches of a clearly different pose, against this one')
        g = r.get('gravity_deg')
        self.fit['gravity'].set('info' if g is not None else 'off', f'Within {g:.1f}°' if g is not None else 'Not used')
        self.res_l.setText(result_text(r))

    def refresh_step(self, off):
        """The headline, the bar and which of its buttons is the main one: the step the calibration is at."""
        st, r, n = self.st, self.st.result, len(self.st.views)
        way = None
        if st.serial is None:
            head = 'warn', 'No camera', 'Add one on the Connect screen.'
            bar, way = ('No camera to calibrate', 'Add one on the Connect screen.'), ('Go to Connect', 4)
        elif st.job is not None:
            head = 'none', 'Solving…', 'This takes a while. You can cancel.'
            bar = 'Solving…', 'Nothing is saved yet.'
        elif st.snap is not None or self.busy:
            head = 'none', 'Capturing the view…', 'Keep everything still.'
            bar = 'Capturing…', 'Keep the rig and the scene still.'
        elif r is not None:
            head = (('warn', 'Check this one carefully', 'The scene only just pins the pose down: check that the overlay '
                     'sits on the edges, or add a view with the scene changed.') if weak(r) else
                    ('none', f"Solved from {n} view{'s' if n > 1 else ''}",
                     'Check that the lidar overlay sits on the edges, then use it.'))
            bar = 'Use this camera alignment?', 'Nothing changes until you accept.'
            if st.msg[1] == 'warn' and st.msg[0].startswith('Could not save'):
                bar = bar[0], st.msg[0]
        elif n:
            why = "The camera isn't running" if self.depth is None else 'Depth is off'
            head = 'none', 'Ready to solve', (f'{why}, so no more views can be captured. Solve with what you have.'
                                              if off else 'One view works. A second, with the scene changed, is stronger.'
                                              if n < 2 else f'{n} views.')
            bar = 'Solve the alignment?', 'Nothing is saved until you use the result.'
            way = ('Go to Record', 0) if off else None
        elif off and self.depth is None:
            head = 'warn', "The camera isn't running", 'Start the preview on the Record screen with this camera.'
            bar, way = ('Start the camera first', 'On the Record screen.'), ('Go to Record', 0)
        elif off:
            head = 'warn', 'Depth is off', 'Turn depth on for this camera on the Record screen.'
            bar, way = ('Turn depth on first', 'On the Record screen, for this camera.'), ('Go to Record', 0)
        else:
            head = 'none', 'Capture a view', 'Point the camera at upright things 1 to 3.5 m away.'
            bar = 'Capture a view', 'Keep the rig and the scene still.'
        self.head.set(*head)
        self.bar.set_text(*bar)
        self.way.lead(*(way or (None,)))
        set_role(self.capture_b, 'primary' if not n else 'outline')
        set_role(self.solve_b, 'primary' if n and r is None else 'quiet')
        unsure = r is not None and weak(r)  # the filled button is the safer choice
        set_role(self.reject_b, 'primary' if unsure else 'outline')
        set_role(self.accept_b, 'outline' if unsure else 'primary', 'check')
        self.solve_b.setText('Solve again' if r is not None else 'Solve')
        self.solve_b.setVisible(bool(n) and st.job is None)
        self.cancel_b.setVisible(st.job is not None)
        self.capture_b.setVisible(st.job is None and r is None)
        self.more_b.setVisible(r is not None)
        for b in (self.reject_b, self.accept_b):
            b.setVisible(r is not None)


def result_text(r):
    from scipy.spatial.transform import Rotation
    T = r['T']
    ypr = Rotation.from_matrix(T[:3, :3]).as_euler('zyx', degrees=True)
    side = lambda a: f"{abs(a):.0f}° {'right' if a > 0 else 'left'}"
    lines = [f"Livox to camera ({len(r['per_view'])} view{'s' if len(r['per_view']) > 1 else ''})",
             f"XYZ {', '.join(f'{v:+.3f}' for v in T[:3, 3])} m",
             f"Yaw, pitch, roll {', '.join(f'{v:+.2f}°' for v in ypr)}",
             f"Matched {r['good']:,} of {r['seen']:,} lidar points off the floor ({100 * r['good'] / max(1, r['seen']):.0f}%)",
             f"Depth RMS {r['rms_mm']:.1f} mm" if r['rms_mm'] is not None else 'Depth RMS unknown',
             f"Starts that agree: {r['agree']} of {r['starts']}",
             f"Next best: {100 * r['rival']:.0f}% of the matches (a clearly different pose)",
             f"Apart: {r['offset_cm']:.1f} cm, the Livox from the camera",
             (f"Gravity: the IMUs agree on down within {r['gravity_deg']:.1f}°" if r.get('gravity_deg') is not None
              else "Gravity: not used (views without IMU data)"),
             "Offset: {:+.1f} right, {:+.1f} down, {:+.1f} forward, in cm".format(*(T[:3, 3] * 100)),
             f"Livox x: {side(r['livox_x_deg'])} of the camera's view"]
    if r['hesai_0_deg'] is not None:
        lines.append(f"Hesai 0°: {side(r['hesai_0_deg'])} of the camera's view")
    for i, b in enumerate(r['boards']):
        if b is None:
            continue
        if b['median_mm'] is None:
            lines.append(f"Board {i + 1}: seen at {b['distance_m']:.2f} m, no lidar points on it")
        else:
            lines.append(f"Board {i + 1}: {b['n']} lidar points, {b['median_mm']:.0f} mm from its plane (bias {b['bias_mm']:+.0f})")
        if b['scale'] is not None:
            lines.append(f"Board {i + 1}: ZED depth scale {b['scale']:.3f} at {b['distance_m']:.2f} m")
    return '\n'.join(lines)
