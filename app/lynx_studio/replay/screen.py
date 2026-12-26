"""Review screen: the 3D view (and the recording's camera) over the timeline, the Motion strip and the transport row; the
recordings on the right; a bar that names the open recording and what comes next."""
import json
from datetime import datetime, timezone
from html import escape
from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QHBoxLayout, QPushButton, QSplitter, QVBoxLayout,
                               QWidget)

from ..elements import ActionBar, HeadLine, SidePane, btn, note, set_icon
from ..theme import T
from ..viewbox import BoxedView, add_view_buttons
from ..viewport import VERTEX, pack
from ..widgets import H, L, V, div, popup_menu, segments
from .camera import ReplayCamera
from .imu_strip import ImuStrip
from .library import STOPPED_EARLY, WRITE_FAILED, Library, clock, friendly_name, session_saved, sync_badge
from .player import HESAI, IMU_HALF_NS, LIVOX, Player
from .timeline import Timeline
from .transport import Transport

SOURCES = ('Both lidars', 'Hesai', 'Livox')  # the view's choices, in the player's order
CLOCKS = {'UTC · PTP': 'UTC, PTP', 'UTC · UNSYNCED': 'UTC, unsynced', 'SENSOR CLOCK': 'sensor clock'}


def timecode(t_ns):
    return datetime.fromtimestamp(t_ns / 1e9, timezone.utc).strftime('%H:%M:%S.%f')[:-3]


def breakable(text):
    """`text` for a wrapping rich-text label: a long path may break after '/' and '_'."""
    return escape(text, quote=False).replace('/', '/\u200b').replace('_', '_\u200b')


class ReplayScreen(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        pl = getattr(win, 'replay_player', None)
        if pl is None:
            pl = win.replay_player = Player(win)  # lives on the window, so a theme rebuild keeps the open session
        self.player = pl
        self.recording, self.record_mode = None, None  # the folder rigd is recording into now; whether it records
        self.last_frame, self.noted = None, None
        self.library = Library(pl.root or win.settings.recordings_root)  # a folder picked here survives a rebuild
        self.view = BoxedView(legend=True, counts=False, controls=False, source=pl.source, settings=win.settings,
                              decay=True)
        self.view.hud = False  # messages are widgets over the view, so they wrap; the frame and time are under it
        self.view.gear.hide()  # Display options open from the colour menu
        self.view.styleChanged.connect(pl.set_style)
        self.view.styleChanged.connect(lambda _: self.label_colour())
        self.view.colorChanged.connect(win.set_sensor_color)
        self.build_floating()
        self.timeline, self.imu = Timeline(), ImuStrip(h=56)
        self.transport = tr = Transport(pl.step_mode, pl.speed_i, pl.cal_mode)

        self.camera, self.zed_cloud = ReplayCamera(), None  # the recording's ZED, beside the 3D view
        self.camera.cloud.connect(self.on_cloud)
        split = QSplitter(Qt.Horizontal)
        split.addWidget(self.view)
        split.addWidget(self.camera)
        split.setChildrenCollapsible(False)
        split.setSizes([700, 500])
        self.build_motion()
        left = V(split, self.timeline, H(self.motion_b, None, margins=(8, 0, 0, 0)), self.imu, tr, spacing=2,
                 margins=(10, 0, 0, 0))
        left.setStretch(0, 1)
        self.build_bar()
        self.dock = SidePane(self.library, 'the recordings', win.settings, 'review')
        if pl.ix is None:
            self.dock.set_open(True)  # nothing open yet: the list is where to start
        body = H(left, self.dock, spacing=6, margins=(0, 0, 16, 8))
        body.setStretch(0, 1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addLayout(body, 1)
        outer.addWidget(self.actions)

        self.library.openRequested.connect(pl.open)
        self.library.rootChanged.connect(lambda d: setattr(pl, 'root', d))
        self.library._scanned.connect(self.refresh_message)  # "nothing here yet" or "pick one"
        self.library._scanned.connect(self.refresh_bar)  # how the open recording ended, as it stands now
        self.view.sourceChanged.connect(pl.set_source)
        self.timeline.seekRequested.connect(pl.seek_host)
        tr.first.clicked.connect(pl.first)
        tr.last.clicked.connect(pl.last_frame)
        tr.prev.clicked.connect(lambda: pl.step(-1))
        tr.next.clicked.connect(lambda: pl.step(+1))
        tr.play.clicked.connect(lambda: pl.play(not pl.playing))
        tr.step.group.idClicked.connect(lambda i: setattr(pl, 'step_mode', i))
        tr.speed.group.idClicked.connect(pl.set_speed)
        tr.cal.group.idClicked.connect(pl.set_calibration)
        pl.busyChanged.connect(self.set_busy)
        pl.opened.connect(self.on_opened)
        pl.opened.connect(self.after_open)
        pl.frameShown.connect(self.on_frame)
        pl.playingChanged.connect(tr.set_playing)
        pl.playingChanged.connect(self.keep_play)
        win.rigd.changed.connect(self.on_rigd)
        # shown only while Review is the visible tab; a focused search box keeps its own keys
        for key, fn in (('Space', lambda: pl.play(not pl.playing)), ('Left', lambda: pl.step(-1)),
                        ('Right', lambda: pl.step(+1)), ('Home', pl.first), ('End', pl.last_frame),
                        ('Return', self.press_focused), ('Enter', self.press_focused)):
            QShortcut(QKeySequence(key), self, fn)

        tr.set_playing(pl.playing)
        self.on_rigd(win.rigd.view())
        self.on_opened(pl.ix)  # None: the last open error, if any, else "no recording"
        if pl.ix and pl.last:
            self.on_frame(pl.last)  # stale colours for a moment; set_colors below re-decodes
        self.set_busy(pl.busy)
        pl.style = self.view.style
        pl.set_colors(self.view.colors)

    # ---------------------------------------------------------------- the lanes
    def build_motion(self):
        """The line that folds the Motion strip away."""
        self.motion_b = QPushButton(f'Motion, {IMU_HALF_NS / 1e9:.0f} s before and after this moment')
        self.motion_b.setCheckable(True)
        self.motion_b.setLayoutDirection(Qt.RightToLeft)  # the chevron after the words
        self.motion_b.setFocusPolicy(Qt.TabFocus)
        self.motion_b.setCursor(Qt.PointingHandCursor)
        self.motion_b.setObjectName('quiet')  # a line, not a button-sized one
        self.motion_b.setStyleSheet('QPushButton { background: transparent; padding: 0 4px; min-height: 0; font-size: 12px; }')
        self.motion_b.clicked.connect(self.choose_motion)

    def choose_motion(self, on):
        self.win.review_motion = on  # for the rest of the run, across a theme switch
        self.show_lanes()

    def show_lanes(self):
        """The timeline and Motion only with frames to show: empty lanes say nothing. Motion is folded on a low window,
        unless the operator has chosen."""
        ix = self.player.ix
        has = ix is not None and ix.n > 0
        chosen = getattr(self.win, 'review_motion', None)
        opened = self.window().height() >= 900 if chosen is None else chosen
        self.motion_b.setChecked(opened)
        set_icon(self.motion_b, 'chevron-up' if opened else 'chevron-down', T['fg3'], 14)
        self.timeline.setVisible(has)
        self.motion_b.setVisible(has)
        self.imu.setVisible(has and opened)

    def showEvent(self, e):
        self.show_lanes()
        super().showEvent(e)

    # ---------------------------------------------------------------- over the view
    def build_floating(self):
        """The controls (colour, 3D / Top / Side, View) top left, a note under them, and the message in the middle."""
        self.box = segments([])
        self.colour_b, self.presets = add_view_buttons(self.box, self.view, self.colour_menu)
        self.view_b = QPushButton('View')
        self.view_b.setObjectName('mt')
        self.view_b.setLayoutDirection(Qt.RightToLeft)
        set_icon(self.view_b, 'chevron-down', T['fg3'], 15)
        self.view_b.setToolTip('Which lidars the view shows')
        self.view_b.clicked.connect(self.view_menu)
        self.box.row.addSpacing(6)
        self.box.row.addWidget(div(True))
        self.box.row.addSpacing(6)
        self.box.row.addWidget(self.view_b)
        self.box.move(14, 8)
        self.label_colour()
        self.note = note('warn', '', '')
        self.note.setParent(self.view)
        self.note.hide()
        self.message = QFrame(self.view)
        self.message.setObjectName('notebox')
        self.message_head = HeadLine()
        QVBoxLayout(self.message).addWidget(self.message_head)
        self.message.layout().setContentsMargins(24, 20, 24, 20)
        self.view.installEventFilter(self)

    def eventFilter(self, obj, e):
        if obj is self.view and e.type() == QEvent.Resize:
            self.place_floating()
        return False

    def place_floating(self):
        view = self.view
        self.box.adjustSize()
        for w, width in ((self.note, min(440, view.width() - 28)), (self.message, min(520, view.width() - 28))):
            w.setFixedWidth(max(200, width))
            for lay in (*(x.layout() for x in w.findChildren(QWidget) if x.layout()), w.layout()):
                lay.invalidate()  # a line just shown or hidden: the height is measured on what is there now
                lay.activate()
            h = w.layout().totalHeightForWidth(w.width())
            w.setFixedHeight(h if h > 0 else w.sizeHint().height())
        self.note.move(16, self.box.geometry().bottom() + 9)
        self.message.move((view.width() - self.message.width()) // 2, (view.height() - self.message.height()) // 2)

    def colour_menu(self):
        from ..live.screen import COLOURS, below  # here: live.screen imports this module
        from dataclasses import replace
        m = popup_menu(self)
        for key, name in COLOURS:
            a = m.addAction(name)
            a.setCheckable(True)
            a.setChecked(self.view.style.transformer == key)
            a.triggered.connect(lambda _=False, k=key: self.view.set_style(replace(self.view.style, transformer=k)))
        m.addSeparator()
        m.addAction('Display options…').triggered.connect(lambda _=False: self.view.show_panel())
        below(m, self.colour_b)

    def label_colour(self):
        from ..live.screen import COLOURS
        how = self.view.style.transformer
        name = f"{'XYZ'[self.view.style.axis]} axis" if how == 'axis' else dict(COLOURS)[how].lower()
        self.colour_b.setText(f'Colour: {name}')
        self.box.adjustSize()
        self.view.setMinimumWidth(self.box.sizeHint().width() + 28)  # the splitter never cuts the controls

    def build_view_menu(self):
        m = popup_menu(self)
        for i, name in enumerate(SOURCES):
            a = m.addAction(name)
            a.setCheckable(True)
            a.setChecked(self.player.source == i)
            a.triggered.connect(lambda _=False, i=i: self.view.sourceChanged.emit(i))
        return m

    def view_menu(self):
        from ..live.screen import below
        below(self.build_view_menu(), self.view_b)

    def refresh_message(self, *_):
        """The big message in the middle of the view: why there is nothing to see (hidden once a frame is shown)."""
        pl, ix, tip = self.player, self.player.ix, ''
        if pl.busy:
            what = 'none', 'Opening the recording…', ''
        elif ix is None and pl.error:
            tip = f'{pl.error[0]}: {pl.error[1]}'
            why = pl.error[1] if len(pl.error[1]) <= 200 else pl.error[1][:200] + '…'
            what = 'warn', "Couldn't open this recording", f'{breakable(pl.error[0])}<br>{breakable(why)}'
        elif ix is None:
            none = self.library.ready and not self.library.rows
            what = ('none', 'No recording open', 'Record one, or choose a folder that has some.' if none else
                    'Pick one from the list on the right.')
        elif not ix.n and ix.no_correction:
            what = ('warn', "The Hesai frames can't be decoded", 'The correction file, hesai_correction.dat, is missing or '
                    'unreadable, and there is no Livox data to show.')
        elif not ix.n:
            what = 'warn', 'No frames in this recording', 'There is nothing to play.'
        elif self.last_frame is None:
            what = 'none', 'Loading the first frame…', ''
        else:
            what = None
        self.message.setVisible(what is not None)
        if what:
            self.message_head.set(*what)
            self.message.setToolTip(tip)
            self.place_floating()

    def show_note(self):
        """The view's tag (what is wrong or missing in this frame) as a note under the controls."""
        tag = self.view.tag if not self.message.isVisibleTo(self) else None
        if tag == self.noted:  # once per change, not per frame
            return
        self.noted = tag
        self.note.setVisible(tag is not None)
        if tag is None:
            return
        label, value, tone = tag
        if label == 'Decode error':
            title, text = "This frame couldn't be decoded", breakable(value[:300])
        else:
            title, text = f'{label}: {value[0].lower()}{value[1:]}', ''
        self.note.set('warn' if tone == 'warn' else 'info', title, text)
        self.note.text_l.setVisible(bool(text))
        self.note.setToolTip(value if label == 'Decode error' else '')
        self.place_floating()

    # ---------------------------------------------------------------- the bar
    def build_bar(self):
        self.actions = ActionBar()
        self.folder_b = btn('Open folder', icon_name='folder-open', large=True,
                            tip="Show the open recording's folder in the file manager")
        self.folder_b.clicked.connect(self.open_folder)
        self.record_b = btn('Record another', 'primary', large=True)
        self.record_b.clicked.connect(lambda: self.win.go(0))  # goes to the Record screen; starts nothing
        self.actions.add(self.folder_b, self.record_b)

    def open_folder(self):
        ix = self.player.ix
        if ix is not None and ix.path.is_dir():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(ix.path)))
        else:
            self.refresh_bar()  # says the folder is gone

    def on_rigd(self, v):
        path = str(Path(v['session_dir'])) if v['mode'] == 'record' and v['session_dir'] else None
        if (path, v['mode'] == 'record') != (self.recording, self.record_mode):
            ended, self.recording, self.record_mode = self.recording, path, v['mode'] == 'record'
            self.library.set_recording(path)
            self.refresh_bar()
            if ended and ended != path:
                self.read_again(ended)

    def read_again(self, path):
        """The recording into `path` has ended: if that folder is the open one, its index stops where it was opened, so
        open it again, at the same moment, playing or paused as it was."""
        pl, ix = self.player, self.player.ix
        if pl.busy:  # what is being opened may be that folder, read half written: `after_open` sees to it
            self.win.review_ended = path
        elif ix is not None and str(ix.path) == path:
            at = int(ix.master_host[pl.wanted[0]]) if pl.wanted and len(ix.master_host) else None
            self.win.review_resume = path, at, pl.playing  # on the window: a theme rebuild may come in between
            pl.open(ix.path)

    def keep_play(self, on):
        """Play or pause pressed while a finished recording is read again: the newest wins over what it was doing."""
        resume = getattr(self.win, 'review_resume', None)
        if resume and self.player.busy:
            self.win.review_resume = *resume[:2], on

    def keep_place(self):
        """Just before the index that was read again replaces the old one: a seek or step made meanwhile wins."""
        resume, pl = getattr(self.win, 'review_resume', None), self.player
        if resume and pl.ix and pl.wanted and str(pl.ix.path) == resume[0] and len(pl.ix.master_host):
            self.win.review_resume = resume[0], int(pl.ix.master_host[pl.wanted[0]]), resume[2]

    def after_open(self, ix):
        ended, self.win.review_ended = getattr(self.win, 'review_ended', None), None
        resume, self.win.review_resume = getattr(self.win, 'review_resume', None), None
        if self.player.ix is None:
            return
        path = str(self.player.ix.path)
        # after the player has gone to the first frame, which it does once this signal has been handled
        if ended == path:
            QTimer.singleShot(0, self, lambda: self.read_again(path))
        elif resume and resume[0] == path:
            QTimer.singleShot(0, self, lambda: self.resume(ix, *resume[1:]))

    def resume(self, ix, at, playing):
        pl = self.player
        if pl.ix is not ix:
            return
        if at is not None:
            pl.seek_host(at)
        if playing and self.win.stack.currentIndex() == 1:  # left meanwhile: playback stays paused
            pl.play(True)

    def refresh_bar(self, *_):
        pl, ix = self.player, self.player.ix
        there = ix is not None and ix.path.is_dir()
        self.folder_b.setEnabled(there and not pl.busy)
        self.record_b.setText('Back to recording' if self.record_mode else
                              'Record another' if ix is not None else 'Go to Record')
        if pl.busy:
            title, sub = 'Opening…', ''
        elif ix is not None:
            try:  # as it stands now: it may have finished since it was opened
                meta = json.loads((ix.path / 'session.json').read_text())
            except (OSError, ValueError):
                meta = ix.meta
            title = friendly_name(str(meta.get('name') or ix.path.name))
            if not there:
                sub = 'Its folder is no longer there.'
            elif str(ix.path) == self.recording:
                sub = 'It is still being recorded.'
            elif str(meta.get('notes')).startswith(WRITE_FAILED):
                sub = 'Writing this recording failed. Check it before you use it.'
            elif sync_badge(meta)[0] == 'UNFINISHED':
                sub = "This recording didn't finish. Check it before you use it."
            elif not session_saved(ix.path, also=('import',)):  # stopped by an error, say
                sub = "This recording didn't end cleanly. Check it before you use it."
            elif not ix.n and ix.no_correction:
                sub = "Nothing to play: hesai_correction.dat is missing or unreadable."
            elif not ix.n:
                sub = 'It has no frames to play.'
            else:
                sub = 'Next, open it in Lynx Forge to make a map.'
                if why := STOPPED_EARLY.get(meta.get('stop_reason')):
                    sub = f'It stopped early: {why}. {sub}'
        elif pl.error:
            title, sub = friendly_name(pl.error[0]), "This recording couldn't be opened."
        else:
            title, sub = 'No recording open', 'Pick one from the list.'
        self.actions.set_text(title, sub)

    def press_focused(self):
        """Enter presses what has the keyboard focus (Space plays here): a button, or the list's row."""
        w = QApplication.focusWidget()
        if w is self.library.list:
            self.library.activate_current()
        elif isinstance(w, QAbstractButton):
            w.click()

    def resizeEvent(self, e):
        self.library.setFixedWidth(290 if self.width() < 1400 else 320)  # the screen is as wide as the window
        super().resizeEvent(e)
        self.show_lanes()  # the window's height decides whether Motion starts open

    # ---------------------------------------------------------------- the player
    def set_busy(self, busy):
        if not busy:
            self.keep_place()  # the player still holds the old index here
        self.library.set_busy(busy)
        self.refresh_message()
        self.show_note()
        self.refresh_bar()

    def on_opened(self, ix):
        """A new session (Index), a failed open (exception; `player.error` names it) or nothing (None)."""
        pl = self.player
        ok = ix is not None and not isinstance(ix, Exception)
        self.last_frame = None
        self.view.tag, self.view.readout = None, None
        self.view.set_layers([], np.empty(0, VERTEX))
        self.imu.set_data(None, 0)
        self.timeline.set_index(ix if ok else None)
        self.zed_cloud = None
        self.camera.set_session(ix if ok else None)
        self.library.select(str(ix.path) if ok else None)  # after a failure nothing is loaded, so nothing is marked
        self.transport.set_active(ok and ix.n > 0)
        self.show_lanes()
        self.transport.set_position('', '')
        self.transport.set_info('')
        if not ok and pl.error:
            self.view.tag = ('Could not open', pl.error[0], 'warn')
            self.view.readout = ('', pl.error[1], 'warn')
        self.refresh_message()
        self.show_note()
        self.refresh_bar()

    def on_frame(self, f):
        liv = self.player.source != HESAI
        ix = self.player.ix
        self.last_frame = f
        self.camera.show_frame(f, self.player.extrinsic)
        self.draw_layers()
        if f.get('error'):
            self.view.set_tag('Decode error', f['error'], 'warn')
        elif ix and ix.no_correction:
            self.view.set_tag('Hesai', 'No correction file', 'warn')
        elif self.player.source == LIVOX and not f['layers']:  # before the clock tag, which would read as the cause
            recorded = not ix or 'livox_points' in ix.streams
            self.view.set_tag('Livox', 'No data in this frame' if recorded else 'Not recorded', 'fg3')
        elif liv and ix and not ix.aligned:  # also says uncalibrated: one tag slot
            self.view.set_tag('Livox, paired by receive time', 'Clocks not aligned' +
                              (', uncalibrated' if f['uncalibrated'] else ''), 'warn')
        elif f['uncalibrated']:
            self.view.set_tag('Fusion', 'Uncalibrated', 'warn')
        else:
            self.view.tag = None
        frame = f"Frame {f['h'] + 1:,} of {f['n']:,}, {timecode(f['t_ns'])} {CLOCKS.get(f['clock'], f['clock'])}"
        self.view.set_readout(f"{f['h'] + 1}", frame, 'fg3')
        if ix:
            total = (ix.t1 - ix.t0) / 1e9
            self.transport.set_position(clock(min(max((f['t_host'] - ix.t0) / 1e9, 0), total)), clock(total))
        self.transport.set_info(frame)
        self.refresh_message()  # hidden now, unless another recording is being opened
        self.show_note()
        self.timeline.set_playhead(f['t_host'])
        self.imu.set_data(f['imu'], f['imu_t'])

    def on_cloud(self, xyz, rgb):
        """The camera's depth as a coloured cloud (the 3D view's frame), or None when "Camera in 3D" went off."""
        self.zed_cloud = None if xyz is None else (xyz, rgb)
        self.draw_layers()

    def draw_layers(self):
        f = self.last_frame
        if f is None:
            return
        if self.zed_cloud is None:
            self.view.set_layers(f['layers'], f['packed'], f['t_ns'] / 1e9)
        else:  # the frame's packed lidar plus the camera cloud: packed again here
            zed = [('zed', self.zed_cloud[0], None, self.zed_cloud[1])]  # its own colours: the lidar's packing stays
            self.view.set_layers(f['layers'] + zed, np.concatenate([f['packed'], pack(zed, {})]), f['t_ns'] / 1e9)
