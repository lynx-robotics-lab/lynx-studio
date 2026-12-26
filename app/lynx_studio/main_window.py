"""Main window: header, step bar, screen stack. Rebuilt from scratch on theme change."""
import os
import shutil
import sys
import time
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QSizePolicy,
                               QStackedWidget, QToolTip, QVBoxLayout, QWidget)

from . import __version__, brand, progress, theme
from .calib.screen import CalibScreen
from .devices.screen import DevicesScreen
from .elements import STATES, StepBar, btn, fold_side
from .live.rigd_client import RigdClient
from .live.screen import LiveScreen, can_record
from .live.tap import Tap
from .replay.library import Library
from .replay.screen import ReplayScreen
from .system.helper import Ptp
from .sync.screen import SyncScreen
from .settings import runtime_dir
from .theme import T
from .icons import brand_pixmap, icon
from .widgets import H, L, ThemeSwitch, V, ibtn, popup_menu, tabular

# (name, factory(main_window) -> QWidget), in stack order
TABS = [('Live', LiveScreen), ('Replay', ReplayScreen), ('Calibrate', CalibScreen), ('Sync', SyncScreen),
        ('Devices', DevicesScreen)]
# the step tiles, in the order of the work: (stack index, name); Ctrl+1..5 follow it
STEPS = ((4, 'Connect'), (3, 'Sync'), (2, 'Calibrate'), (0, 'Record'), (1, 'Review'))
STATUS_WIDTH = 520  # a longer status is cut (the whole text in its tooltip), so it never widens the window


class Status(QWidget):
    """The header's status: an icon plus words. state: None, 'off', 'ok', 'warn', 'bad' or 'rec' (recording)."""

    def __init__(self):
        super().__init__()
        self.full, self.state = '', None
        self.icon, self.label = QLabel(), tabular(QLabel())
        self.icon.setFixedSize(16, 16)
        self.label.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.setLayout(H(self.icon, self.label, spacing=8, margins=(0, 0, 0, 0)))

    def text(self):
        return self.full

    def set(self, state, text, tip=''):
        self.full, self.state = text, state
        name, tok = ('circle-dot', 'rec') if state == 'rec' else STATES[state or 'none'][:2]
        self.icon.setVisible(name is not None)
        if name:
            self.icon.setPixmap(icon(name, T[tok], 16, fill=T[tok] if state == 'rec' else None).pixmap(16, 16))
        self.label.setStyleSheet(f'color: {T[tok]};')
        self.label.ensurePolished()
        shown = self.label.fontMetrics().elidedText(text, Qt.ElideRight, STATUS_WIDTH)
        self.label.setText(shown)
        self.setToolTip('\n'.join(x for x in (text if shown != text else '', tip) if x))


def free_disk(path):
    """'412 GB free' for the recordings folder itself, or None if it is missing or not writable.

    Never falls back to a parent: an unmounted SSD would otherwise report the system disk.
    """
    p = Path(path)
    if not (p.is_dir() and os.access(p, os.W_OK)):
        return None
    return f'{shutil.disk_usage(p).free / 1e9:,.0f}\u00a0GB free'


class MainWindow(QMainWindow):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.setWindowTitle('Lynx Studio')
        avail = self.screen().availableGeometry()
        self.resize(min(1600, avail.width()), min(960, avail.height()))
        # rigd's client and the tap live on the window, so a theme rebuild keeps them (and a recording running in rigd)
        self.rigd, self.tap, self.live_name = RigdClient(settings), Tap(), 'session'
        self.rigd.changed.connect(self.tap.on_status)
        self.tap.start()
        self.ptp = Ptp(settings)  # starts ptp4l when nothing runs it; closeEvent stops it again (design.md section 9)
        self.ptp.open()
        # open on Connect, unless a recording is already running (it outlived the last window): then on Record
        self.cur = 0 if self.rigd.view()['mode'] == 'record' else 4
        self.build(settings.theme)
        self.rigd.changed.connect(self.refresh_footer)
        self.rigd.changed.connect(self.refresh_steps)
        self.rigd.ended.connect(self.rescan_libraries)  # the recording just made is counted on Review's tile
        self.replay_player.opened.connect(self.refresh_steps)
        QShortcut(QKeySequence('Ctrl+R'), self, self.record_key).setAutoRepeat(False)  # on the window: one of each after a theme rebuild
        for n, (i, _) in enumerate(STEPS, 1):
            QShortcut(QKeySequence(f'Ctrl+{n}'), self, lambda i=i: self.go(i))
        QShortcut(QKeySequence(f'Ctrl+{len(STEPS) + 1}'), self, lambda: self.open_design())
        QShortcut(QKeySequence('F9'), self, lambda: fold_side(self.stack.currentWidget())).setAutoRepeat(False)
        # ponytail: disk_usage runs on the GUI thread; a hung network mount would stall it. Move to a
        # worker if recordings ever live on NFS/SMB. U4 may also feed this from rigd status.
        self.disk_timer = QTimer(self, interval=5000, timeout=self.refresh_disk)
        self.disk_timer.start()
        QTimer(self, interval=1000, timeout=self.refresh_steps).start()  # rigd reports nothing while no sensors run

    def build(self, mode):
        """(Re)build every widget in `mode`, keeping the current tab. Does not save the theme."""
        theme.use(mode, self.settings)
        self.mode = mode
        QApplication.instance().setStyleSheet(theme.qss())
        root = QWidget()
        root.setObjectName('root')
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        hd = QWidget()
        hd.setObjectName('header')
        hd.setFixedHeight(42)
        mark = QLabel()
        mark.setPixmap(brand_pixmap(22))
        modes = self.theme_switch = ThemeSwitch(mode, self.set_theme)
        gear = self.gear = ibtn('settings', 'Settings', 18, T['fg3'])
        gear.setIconSize(QSize(18, 18))
        gear.setFixedSize(30, 30)
        gear.setAccessibleName('Settings')
        gear.setFocusPolicy(Qt.TabFocus)
        gear.clicked.connect(lambda: self.settings_menu(gear))
        self.status = Status()
        self.status.set('off', 'No sensors running')
        self.disk_icon = QLabel()
        self.disk_icon.setPixmap(icon('alert', T['warn'], 16).pixmap(16, 16))
        self.disk = tabular(L('', 'muted'))
        self.refresh_disk()
        hd.setLayout(H(mark, L('Lynx Studio', 'word'), None, self.status, QWidget(), H(self.disk_icon, self.disk, spacing=8),
                       modes, gear, spacing=12, margins=(16, 0, 16, 0)))
        outer.addWidget(hd)

        # not shown, but the one place their rules live: the menu and Ctrl+R act through them, screens fill in `rates`
        self.open_btn = btn('Open recordings folder', tip='Open the recordings folder in the file manager',
                            icon_name='folder-open')
        self.open_btn.clicked.connect(self.open_recordings)
        self.rec_btn = btn('Record')
        self.rec_btn.clicked.connect(lambda: self.stack.widget(0).toggle_record())  # the Live screen owns the name and rigd call
        self.design_b = btn('Design a sensor rig…',
                            tip='Plan a sensor rig on a vehicle: fields of view, coverage, blind spots (a window of its own, Ctrl+6)')
        self.design_b.clicked.connect(lambda: self.open_design())
        self.rates = L('')  # frame rates and lost packets, also the status's tooltip
        for w in (self.open_btn, self.rec_btn, self.design_b, self.rates):
            w.setParent(root)
            w.hide()

        self.steps = StepBar([n for _, n in STEPS], [i for i, _ in STEPS])
        self.group = self.steps.group
        for n, (i, _) in enumerate(STEPS, 1):
            self.group.button(i).setToolTip(f'Ctrl+{n}')
        outer.addLayout(V(self.steps, margins=(16, 0, 16, 8)))
        self.stack = QStackedWidget()
        for _, make in TABS:
            self.stack.addWidget(make(self))
        self.design = getattr(self, 'design', None)  # the process outlives a theme rebuild of this window
        outer.addWidget(self.stack, 1)
        self.group.idClicked.connect(self.go)
        self.library = self.stack.widget(1).library
        self.library._scanned.connect(self.refresh_steps)
        self.go(self.cur)
        self.refresh_footer(self.rigd.view())
        self.rigd.changed.emit(self.rigd.view())  # the header status and rates, which the Live screen owns
        self.refresh_steps()

    def refresh_steps(self, *_):
        v, live, settings = self.rigd.view(), self.stack.widget(0), self.settings
        hist, run = self.sync_hist, getattr(self, 'calib_state', None)
        for i, (state, line) in ((4, progress.connect(v, live.grew, settings, time.time(),
                                                 progress.sbg_seen(self, v))),
                                 (3, progress.sync(v, hist.res, time.monotonic() - hist.res_at, settings.streams,
                                                   self.ptp_down())),
                                 (2, progress.calibrate(self.tap.extrinsic, time.time(), run is not None and run.cand is not None and not run.unlisted)),
                                 (0, progress.record(v, settings.streams, self.ptp_down())),
                                 (1, progress.review(self.library, self.replay_player))):
            self.steps.set_step(i, state, line)

    def ptp_down(self):
        """The Sync screen's newest current answer says ptp4l is not running (False before it has one)."""
        hist = getattr(self, 'sync_hist', None)  # the Record screen is built before the Sync screen
        return bool(hist) and hist.ptp_down()

    def rescan_libraries(self, *_):
        for lib in self.findChildren(Library):
            lib.rescan()

    def open_recordings(self):
        """The recordings folder in the file manager (created if missing, so the click always shows something)."""
        root = Path(self.settings.recordings_root)
        root.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    def refresh_footer(self, v):
        """`rec_btn` follows rigd: usable while previewing or recording, 'Stop recording' while recording."""
        rec = v['mode'] == 'record'
        b = self.rec_btn
        b.setEnabled(can_record(v))
        b.setText('Stop recording' if rec else 'Record')
        b.setToolTip('Stop the recording  (Ctrl+R)' if rec else 'Start recording  (Ctrl+R)' if b.isEnabled() else
                     'Start the live preview first')
        b.setProperty('rec', rec)

    def record_key(self):
        """Ctrl+R: Record / Stop recording, from any screen, when `rec_btn` would work."""
        live = self.stack.widget(0)
        if self.rec_btn.isEnabled() and not live.rec_locked():
            live.toggle_record()

    def go(self, i):
        if i != 1 and getattr(self, 'replay_player', None):  # leaving Replay pauses it (a rebuild doesn't)
            self.replay_player.play(False)
        if i == 1 and self.stack.currentIndex() != 1:  # recordings made since the last look appear
            self.rescan_libraries()
        self.cur = i
        self.group.button(i).setChecked(True)
        self.stack.setCurrentIndex(i)

    def set_theme(self, mode):
        """Save `mode` as the user's theme and rebuild in it."""
        self.settings.theme = mode
        self.build(mode)

    def refresh_disk(self):
        free = free_disk(self.settings.recordings_root)
        self.disk.setText(free or 'Recordings folder missing')
        self.disk.setStyleSheet('' if free else f"color: {T['warn']};")
        self.disk.setToolTip(str(self.settings.recordings_root))
        self.disk_icon.setVisible(not free)

    def set_sensor_color(self, key, hexc):
        """Save sensor `key`'s point colour for the current mode (None = default) and restyle."""
        self.settings.set_point_color(self.mode, key, hexc)
        self.build(self.mode)

    def settings_menu(self, anchor):
        m = popup_menu(self)
        root = m.fontMetrics().elidedText(str(self.settings.recordings_root), Qt.ElideMiddle, 320)
        m.addAction(f'Recordings: {root}'.replace('&', '&&')).setEnabled(False)
        m.addAction('Open recordings folder').triggered.connect(self.open_btn.click)
        m.addAction('Change recordings folder…').triggered.connect(self.pick_root)
        m.addSeparator()
        auto = m.addAction('Start live preview when the app opens')
        auto.setCheckable(True)
        auto.setChecked(self.settings.autostart_preview)
        auto.toggled.connect(lambda on: setattr(self.settings, 'autostart_preview', on))
        keep = m.addAction('Keep PTP running after closing')
        keep.setCheckable(True)
        keep.setChecked(self.settings.keep_ptp)
        keep.toggled.connect(lambda on: setattr(self.settings, 'keep_ptp', on))
        wm = m.addAction('Show the Lynx Studio watermark in 3D views')
        wm.setCheckable(True)
        wm.setChecked(brand.ENABLED)
        wm.toggled.connect(self.set_watermark)
        m.addSeparator()
        m.addAction('Design a sensor rig…\tCtrl+6').triggered.connect(self.design_b.click)
        m.addSeparator()
        m.addAction(f'Lynx Studio version {__version__}').setEnabled(False)
        m.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))
        m.deleteLater()

    def open_design(self, software=False):
        """The Design workspace, in a process of its own: a GPU start-up failure there cannot take this window (or a
        recording) with it. If it dies within 25 s, it is started once more with software rendering."""
        if self.design is not None and self.design.poll() is None:
            self.status_note('Design is already open')
            return
        import subprocess
        log = open(runtime_dir() / 'design.log', 'ab')
        self.design = subprocess.Popen([sys.executable, '-m', 'lynx_studio', '--design', *(['--software'] if software else [])],
                                       stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
        t0 = time.monotonic()

        def watch():
            if self.design is None:
                return
            rc = self.design.poll()
            if rc is None:
                if time.monotonic() - t0 < 25:
                    QTimer.singleShot(1000, watch)
                return
            if rc != 0 and not software and time.monotonic() - t0 < 25:
                self.status_note('Design: the GPU start failed, opening it with software rendering')
                self.open_design(software=True)
        QTimer.singleShot(1000, watch)

    def status_note(self, text):
        QToolTip.showText(self.gear.mapToGlobal(self.gear.rect().bottomLeft()), text, self.gear)

    def set_watermark(self, on):
        brand.ENABLED = self.settings.watermark = on
        for w in QApplication.allWidgets():  # repaint every 3D view
            w.update()

    def pick_root(self):
        d = QFileDialog.getExistingDirectory(self, 'Recordings folder', self.settings.recordings_root)
        if d:
            self.settings.recordings_root = d
            self.refresh_disk()
            for lib in self.findChildren(Library):
                lib.rescan(d)

    def ask_quit(self):
        """'keep' | 'stop' | 'cancel': what to do with a recording in progress when the app closes."""
        b = QMessageBox(self)
        b.setWindowTitle('Lynx Studio')
        b.setText('Recording in progress')
        keep = b.addButton('Keep recording in background', QMessageBox.AcceptRole)
        stop = b.addButton('Stop recording', QMessageBox.DestructiveRole)
        b.addButton('Cancel', QMessageBox.RejectRole)
        b.exec()
        return {keep: 'keep', stop: 'stop'}.get(b.clickedButton(), 'cancel')

    def closeEvent(self, e):
        """A recording may outlive the app (rigd is detached); a preview is stopped to free the sensor ports."""
        v = self.rigd.view()
        keep_bg = False
        if v['mode'] == 'record':
            choice = self.ask_quit()
            if choice == 'cancel':
                e.ignore()
                return
            if choice == 'stop':
                self.rigd.stop_sync()
            keep_bg = choice == 'keep'
        elif v['mode'] == 'preview':
            self.rigd.stop_sync()
        st = getattr(self, 'calib_state', None)
        if st and st.job:  # a calibration worker must not outlive the app
            st.job.cancel()
        self.stack.widget(3).slow.stop()  # no more probes
        self.tap.stop()
        self.rigd.close()
        self.ptp.close(keep_running=keep_bg)  # a recording left running keeps its clock
        super().closeEvent(e)
