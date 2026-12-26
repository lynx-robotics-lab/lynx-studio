"""The Record screen (live): the viewers fill the page, a status card and the view controls float over the lidar view, the
action bar under it names the recording and starts and stops it, and the Options pane holds what else there is to set or
read. All numbers come from rigd's status or from frames the tap actually delivered.

Viewers (design.md section 13, Live viewers): lidar and cameras (the point viewport and a camera strip in a splitter, the
IMU strip under them), cameras (`cameras.py`) and IMU (`imu.py`); the View menu switches them.

ZED points in 3D (View menu) adds each calibrated camera's newest depth preview (`shm.latest_depth`, <= 640 px)
to the lidar view as a 'zed' layer in the image's colours: camera -> Livox through its T_cam_lidar, then -> Hesai through
the lidar extrinsic, as the tap fuses the Livox. Ticking it turns DEPTH on for those cameras; depth older than
ZED_STALE_S (lynx-zed pauses it while recording) is left out."""
import re
import time
from dataclasses import replace
from html import escape as esc
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer, QUrl
from PySide6.QtWidgets import (QCheckBox, QLabel, QLineEdit, QPushButton, QSplitter, QStackedWidget,
                               QVBoxLayout, QWidget)

from .. import calibration
from ..calib.camlidar_flow import K_of, saved_T, zed_intrinsics
from ..calib.engine import apply, to_T
from ..elements import btn, set_icon
from ..icons import icon
from ..replay.imu_strip import ImuStrip
from ..replay.library import session_saved
from ..replay.player import HESAI
from ..replay.screen import timecode
from ..theme import T
from ..viewbox import BoxedView, add_view_buttons
from ..viewport import VERTEX, pack
from ..zed import depth as D, shm
from ..widgets import H, L, V, div, popup_menu, scrolled, segments
from ..settings import zed_streams
from . import options
from .bar import RecordBar
from .camera import TILE_BTN, CameraStrip
from .cameras import CamerasWorkspace
from .imu import ImuWorkspace
from .quality import QualityPanel
from .rigd_client import run_cameras, safe_name, sbg_detected
from .status import StatusCard
from .tap import IMU_WINDOW_NS

DROPOUT_S = 1.0  # no data for longer than this is a dropout (rigd's own event threshold is 250 ms)
STALE_STATUS_S = 3.0  # a status older than this is not "now": the gap is measured to the wall clock instead
# the Record bar's line about the clocks: (before a recording, during one)
UNSYNCED = ("The clocks aren't in sync. This recording's timestamps will be marked unsynced.",
            "Not in sync: this recording's timestamps are marked unsynced.")
CLOCK_STOPPED = ("The shared clock has stopped: the lidars' clocks will drift apart.",
                 "The shared clock has stopped: the lidars' clocks are drifting apart.")
SYNC_WORDS = {'PTP LOCKED': 'PTP locked', 'SYNC UNKNOWN': 'Unknown', 'UNSYNCED': 'Not synced', 'SYNCED': 'Synced',
              'UNKNOWN': 'Unknown'}
VIEWERS = ('Lidar and cameras', 'Cameras', 'IMU')
SOURCES = ('Both lidars', 'Hesai only', 'Livox only')  # the tap's sources 0, 1, 2
COLOURS = (('flat', 'Sensor'), ('intensity', 'Intensity'), ('height', 'Height'))
LOW_DISK_S = 1800  # under this much recording time left the bar warns (rigd's DISK_WARN_S)
# the big button and Ctrl+R do nothing this long after a recording starts (a double click must not stop it) or ends
# (a click meant to stop it, as it ends by itself, must not start the next)
STOP_GUARD_S = 1.0
LOSING_S = 3.0  # "losing data" stays this long after the lost count last grew
REMEMBERED = ('Dropped frames', 'Link errors')  # row words for what was noted once and stays for the run
STRIP = {'right': 360, 'bottom': 240}  # default strip size (px) beside / under the lidar view
MAX_PROJECTED = 80_000
POINT_NAMES = {'hes': 'Hesai', 'liv': 'Livox', 'zed': 'ZED'}  # the point layers, on the status card
ZED_MAX_M = 10.0  # ZED points shown up to this depth (stereo error grows with z^2)
ZED_STEP = 2  # every 2nd pixel of the <= 640 px depth preview: ~50 k points a camera
ZED_STALE_S = 1.0


def zed_points(T_cam_lidar, ext, depth, bgr, intr):
    """(xyz float32 in the lidar view's frame, rgb uint8) of a depth map: camera -> Livox (inv T_cam_lidar) -> Hesai
    (the extrinsic, None = the Livox frame, as the tap leaves it uncalibrated); depth beyond ZED_MAX_M left out."""
    xyz, rgb = D.cloud(depth, bgr, K_of(intr, (depth.shape[1], depth.shape[0])), ZED_STEP)
    keep = xyz[:, 2] < ZED_MAX_M
    M = (to_T(ext) if ext is not None else np.eye(4)) @ np.linalg.inv(T_cam_lidar)
    return apply(M, xyz[keep]).astype(np.float32), rgb[keep]


def lidar_in_livox(layers, ext):
    """The tap's points in the Livox frame (what T_cam_lidar maps from): with an extrinsic every layer is in the Hesai frame,
    so it is undone; without one only the Livox layer (raw) is."""
    if ext is None:
        return next((np.asarray(xyz) for n, xyz, _, _ in layers if n == 'liv'), np.empty((0, 3), np.float32))
    pts = np.concatenate([xyz for _, xyz, _, _ in layers]) if layers else np.empty((0, 3), np.float32)
    T = np.linalg.inv(to_T(ext))
    return pts @ T[:3, :3].T + T[:3, 3]


# ---------------------------------------------------------------- pure helpers (tested directly)
def growth(raw, prev):
    """What grew between two consecutive status samples: `tap_dropped`, each sensor's `stalled_ns`, packets per second."""
    out = {'tap': False, 'stalled': {}, 'pps': {}}
    if not prev or not raw or raw.get('pid') != prev.get('pid'):
        return out
    out['tap'] = (raw.get('tap_dropped') or 0) > (prev.get('tap_dropped') or 0)
    dt = (raw.get('t') or 0) - (prev.get('t') or 0)
    for k in ('hesai', 'livox'):
        a, b = raw.get(k), prev.get(k)
        if a and b:
            out['stalled'][k] = a.get('stalled_ns', 0) > b.get('stalled_ns', 0)
            if dt > 0:
                out['pps'][k] = max(0, a.get('packets', 0) - b.get('packets', 0)) / dt
    return out


def ref_time(raw, now):
    """The time a gap in the data is measured to: the status sample's own, the wall clock when the sample is itself stale
    (rigd stopped updating)."""
    t = raw.get('t') or 0
    return t if 0 <= now - t < STALE_STATUS_S else now


# (stream, its sensor, the status field saying when it was last heard, what its sensor's line calls it)
LIDAR_STREAMS = (('hesai', 'hesai', 'last_rx_ns', ''), ('livox_points', 'livox', 'points_last_rx_ns', 'Points'),
                 ('livox_imu', 'livox', 'imu_last_rx_ns', 'IMU'))
STALLED = 'Stalled: writing is blocked'


def stream_health(raw, grew, now):
    """{stream: (level, words, seconds without data)} of the lidar streams; level 'off' (not running), 'ok', 'wait' or
    'red'. A dropout is no data for more than DROPOUT_S, measured to `ref_time`."""
    ref, out = ref_time(raw, now), {}
    for stream, sensor, field, _ in LIDAR_STREAMS:
        s = raw.get(sensor)
        gap = ref - s[field] / 1e9 if s and s.get(field) else None
        if not s:
            out[stream] = ('off', 'Not running', None)
        elif gap is not None and gap > DROPOUT_S:
            out[stream] = ('red', f'No data for {gap:.0f} s', gap)
        elif grew['stalled'].get(sensor):
            out[stream] = ('red', STALLED, None)
        else:
            out[stream] = ('wait', 'Waiting for data', None) if gap is None else ('ok', 'Live', gap)
    return out


def health(raw, grew, now):
    """{'hesai'|'livox': (level, words)}: each lidar's worst stream (`stream_health`), so Livox points and IMU are checked
    separately; a silent one of the two is named."""
    streams, out = stream_health(raw, grew, now), {}
    for sensor in ('hesai', 'livox'):
        mine = [(*streams[name], who) for name, k, _, who in LIDAR_STREAMS if k == sensor]
        silent = [x for x in mine if x[0] == 'red' and x[2] is not None]
        if silent:
            _, text, _, who = max(silent, key=lambda x: x[2])
            out[sensor] = ('red', f'{who}: {text[0].lower()}{text[1:]}' if who else text)
            continue
        worst = min(mine, key=lambda x: ('off', 'red', 'wait', 'ok').index(x[0]))
        out[sensor] = worst[:2]
    return out


def hesai_sync(s):
    """(text, offset in µs or None, locked) from the Hesai status: the CGI offset rigd reports, nothing computed here."""
    st = (s.get('sync') or {}).get('state')
    off = (s.get('sync') or {}).get('offset_ns')
    if off is None and s.get('last_ptp'):
        off = s['last_ptp'][1]
    text = {'ptp_locked': 'PTP LOCKED', 'unsynced': 'UNSYNCED'}.get(st, 'SYNC UNKNOWN')
    return text, None if off is None else off / 1000, st == 'ptp_locked'


def livox_sync(s):
    """(text, synced): the Livox's sync *state* only; it has no offset we can measure."""
    st = (s.get('sync') or {}).get('state')
    return {'ptp_synced': 'SYNCED', 'ptp_locked': 'SYNCED', 'unsynced': 'UNSYNCED'}.get(st, 'UNKNOWN'), st in ('ptp_synced', 'ptp_locked')


def can_record(v):
    """Whether the window's `rec_btn` and Ctrl+R record (or stop). The big button also records with the sensors stopped."""
    return v['state'] == 'running' and v['mode'] in ('preview', 'record')


def lost_total(raw):
    return sum((raw.get(k) or {}).get('lost', 0) for k in ('hesai', 'livox'))


def clock(seconds):
    """'03:12', '1:02:05' from an hour on."""
    text = hms(seconds)
    return text[3:] if text.startswith('00:') else text.lstrip('0')


def recording_name(session_dir, typed):
    """The name of the recording running in `session_dir` (its folder without the time stamp)."""
    if not session_dir:
        return safe_name(typed)
    return re.sub(r'^\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d_', '', Path(session_dir).name)


def all_synced(raw):
    """Every running lidar is locked / synced (false with none running)."""
    h, l = raw.get('hesai'), raw.get('livox')
    return bool(h or l) and (not h or hesai_sync(h)[2]) and (not l or livox_sync(l)[1])


def missing_lidars(raw, streams):
    """The selected lidars rigd's status says nothing about."""
    selected = [sensor for stream, sensor, *_ in LIDAR_STREAMS if stream in streams]
    return [sensor.capitalize() for sensor in dict.fromkeys(selected) if not raw.get(sensor)]


def lidar_selected(streams):
    return any(stream in streams for stream, *_ in LIDAR_STREAMS)


def ready(raw, streams, down):
    """The one rule for "ready" (header, step tiles, Sync, Record bar): every selected lidar is heard from and locked, and
    the shared clock runs (`down`: it does not). With no lidar selected, the shared clock alone decides."""
    if not lidar_selected(streams):
        return not down
    return not down and not missing_lidars(raw, streams) and all_synced(raw)


def sync_warning(raw, streams, down, recording):
    """What is wrong with the clocks of the running lidars, in a sentence ('' when nothing is). `down`: the shared clock
    (ptp4l) has stopped, which the lidars themselves do not report while they are still locked."""
    if ready(raw, streams, down):
        return ''
    if not lidar_selected(streams):
        return 'The shared clock has stopped.'
    if not all_synced(raw):
        return UNSYNCED[recording]
    return CLOCK_STOPPED[recording] if down else ''  # else a lidar is missing: the bar names it itself


def hms(seconds):
    s = max(0, int(seconds))
    return f'{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}'


def elapsed(raw, now=None):
    try:
        t0 = datetime.fromisoformat(raw['started_utc'].replace('Z', '+00:00')).timestamp()
    except (KeyError, ValueError, AttributeError):
        return 0
    return (now or time.time()) - t0


def human_bytes(n):
    return f'{n / 1e9:.1f} GB' if n >= 1e9 else f'{n / 1e6:.0f} MB'


def eta_text(s):
    """The recording time left, rounded down."""
    if s is None:
        return ''
    if s < 60:
        return 'room for less than a minute'
    n, unit = (int(s // 3600), 'hour') if s >= 3600 else (int(s // 60), 'minute')
    return f'room for about {n} {unit}{"" if n == 1 else "s"}'


def tilde(p):
    p = str(p)
    home = str(Path.home())
    return '~' + p[len(home):] if p == home or p.startswith(home + '/') else p


def tint(lab, token):
    lab.setStyleSheet(f"color: {T[token]};" if token else '')


def below(menu, button):
    """Run `menu` under `button`, their right edges aligned: the controls sit at the window's right."""
    menu.exec(button.mapToGlobal(button.rect().bottomRight()) + QPoint(-menu.sizeHint().width(), 4))
    menu.deleteLater()


def restyle(button, role):
    """Give `button` another stylesheet role."""
    if button.objectName() != role:
        button.setObjectName(role)
        button.style().unpolish(button)
        button.style().polish(button)


# rigd's messages, said for the person at the rig: (short, what to do). The full detail goes under it.
TROUBLE = {'port busy': ('Sensor ports in use by another program', 'Close it (an old ROS driver?) and start the preview again.'),
           'disk full': ('Recordings disk full', 'Free some space, or pick another recordings folder in Settings.'),
           'sensor not found': ('Sensor not found', 'Check its power and cable, then the Sync tab.'),
           'rigd not responding': ('Recorder not responding', 'Wait a few seconds; if it stays, stop and start the preview.'),
           'rigd stopped unexpectedly': ('Recorder stopped unexpectedly', 'Start the preview again; the log says why it stopped.')}


def trouble(msg):
    """(short, next step) for rigd's `msg`."""
    base = msg.split(':')[0]
    if base in TROUBLE:
        return TROUBLE[base]
    if base.startswith(('rigd failed', 'cannot start rigd')):
        return 'Recorder failed to start', 'The Sync step checks the network and sensors; the log has the details.'
    if base.startswith('rigd is slow to stop'):
        return 'Recorder is slow to stop', 'It is still writing; wait before unplugging anything.'
    return msg[:1].upper() + msg[1:], ''


def trouble_of(win, message):
    """`trouble` with what `win` has seen: sensors or a recording that were running did not fail to start."""
    short, step = trouble(message)
    if short == 'Recorder failed to start':
        if (getattr(win, 'rec_died', None) or {}).get('ran'):
            return 'Recorder stopped with an error', 'Press Record to start a new recording; the log has the details.'
        if getattr(win, 'sensors_ran', False):
            return 'Recorder stopped with an error', 'Start the sensors again; the log has the details.'
    return short, step


class LiveScreen(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.rigd, self.tap, self.settings = win, win.rigd, win.tap, win.settings
        self.v, self.prev, self.grew, self.last = self.rigd.view(), None, growth({}, None), None
        self.layers_uncal = False
        self.started_at, self.lost_at, self.drops = -STOP_GUARD_S, -LOSING_S, set()
        self.view = BoxedView(legend=True, counts=False, controls=False, source=self.tap.source, settings=self.settings, decay=True)
        self.view.hud = False  # its tag and time go on the status card
        self.view.gear.hide()  # Display options open from the colour and View menus
        self.view.colorChanged.connect(win.set_sensor_color)
        self.view.sourceChanged.connect(lambda i: setattr(self.tap, 'source', i))
        self.imu = ImuStrip(back_ns=IMU_WINDOW_NS, fwd_ns=0)
        self.tap.colors, self.tap.style = dict(self.view.colors), self.view.style
        self.view.styleChanged.connect(self.style_changed)
        self.tap.extrinsic = calibration.load_latest()

        self.zed_boxes, self.zed_shown = {}, None
        self.strip = CameraStrip()  # one live image per enabled ZED, beside (or under) the point cloud
        self.strip.projectionChanged.connect(self.project)
        split = self.settings.live_split
        self.orient = split.get('orient') if split.get('orient') in STRIP else 'right'
        self.zed3d = QCheckBox('ZED points in 3D', self)  # not shown: the View menu holds it
        self.zed3d.hide()
        self.zed3d.setChecked(self.settings.live_zed_cloud)
        self.zed3d.toggled.connect(self.set_zed3d)
        self.zed_cache = {}  # serial -> (seq, monotonic time it last changed, xyz, rgb)
        self.strip_box = QWidget()
        self.strip_box.setLayout(V(self.strip, margins=(8, 8, 8, 8)))
        self.split = QSplitter(Qt.Horizontal if self.orient == 'right' else Qt.Vertical)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(5)
        self.split.addWidget(self.view)
        self.split.addWidget(self.strip_box)
        self.split.setStretchFactor(0, 1)
        self.strip.set_orient(self.orient)
        self.split.splitterMoved.connect(self.save_split)
        lidar = QWidget()
        lidar.setLayout(V(self.split, self.imu, spacing=1, margins=(0, 0, 0, 0)))
        self.cams_ws = CamerasWorkspace(self.settings, self.set_zed_mode)
        self.imu_ws = ImuWorkspace(self.settings)
        self.pages = QStackedWidget()
        for w in (lidar, self.cams_ws, scrolled(self.imu_ws, 0)):  # the IMU plots scroll under the bar on a low screen
            self.pages.addWidget(w)

        # floating over the lidar view; in a row above the other viewers
        self.card = StatusCard()
        self.card.set_open(getattr(win, 'live_card_open', True))
        self.card.toggled.connect(lambda on: setattr(win, 'live_card_open', on))
        self.card.resized.connect(self.place_floating)
        self.box = segments([])
        self.colour_b, self.presets = add_view_buttons(self.box, self.view, self.colour_menu)
        self.camera_parts = [self.box.row.itemAt(i).widget() for i in range(self.box.row.count())
                             if self.box.row.itemAt(i).widget()]  # colour and presets: the lidar view's only
        self.view_b = QPushButton('View')
        self.view_b.setObjectName('mt')
        self.view_b.setLayoutDirection(Qt.RightToLeft)
        set_icon(self.view_b, 'chevron-down', T['fg3'], 15)
        self.view_b.setToolTip('What the screen shows: viewers, lidars, cameras and display options')
        self.view_b.clicked.connect(self.view_menu)
        rule = div(True)
        self.camera_parts.append(rule)
        self.box.row.addSpacing(6)
        self.box.row.addWidget(rule)
        self.box.row.addWidget(self.view_b)
        self.label_colour()
        self.top_row = QWidget()
        self.top = H(None, spacing=12, margins=(16, 12, 16, 0))
        self.top_row.setLayout(self.top)

        self.quality = QualityPanel()
        self.side = options.build(self)
        self.side.hide()
        self.alert = L('', 'note', wrap=True)
        self.alert.setOpenExternalLinks(True)
        bad = QLabel()
        bad.setPixmap(icon('x', T['bad'], 16).pixmap(16, 16))
        self.alert_box = QWidget()
        self.alert_box.setLayout(H(bad, self.alert, spacing=10, margins=(24, 8, 24, 0)))
        self.alert_box.layout().setStretch(1, 1)
        self.alert_box.hide()
        self.build_bar()
        self.options_btn.setChecked(getattr(win, 'live_options', False))

        middle = H(V(self.top_row, self.pages, spacing=0, margins=(0, 0, 0, 0)), self.side, spacing=0, margins=(0, 0, 0, 0))
        middle.setStretch(0, 1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addLayout(middle, 1)
        outer.addWidget(self.alert_box)
        outer.addWidget(self.bar)
        self.split_sized = False
        self.split.installEventFilter(self)

        # while recording the lidar view and the camera images are off (the recording gets the CPU); each comes back on a click
        self.recording, self.lidar_paused = False, False
        self.show_lidar = QPushButton('Show lidar view', self.view)
        self.show_lidar.setObjectName('outline')
        self.show_lidar.setToolTip('The lidar view is off while recording; this turns it back on')
        self.show_lidar.clicked.connect(lambda: self.pause_lidar(False))
        self.show_lidar.hide()
        self.hide_lidar = QPushButton('Hide view', self.view)
        self.hide_lidar.setObjectName('mt')
        self.hide_lidar.setToolTip('Turn the lidar view off again (the recording is not affected)')
        self.hide_lidar.setStyleSheet(TILE_BTN)
        self.hide_lidar.clicked.connect(lambda: self.pause_lidar(True))
        self.hide_lidar.hide()
        self.view.installEventFilter(self)
        self.set_viewer(self.settings.live_viewer)

        self.rigd.changed.connect(self.on_view)
        self.tap.frame.connect(self.on_frame)
        self.sync_cameras()
        self.on_view(self.v)

    def showEvent(self, e):
        self.sync_cameras()  # cameras are configured on the Devices screen
        super().showEvent(e)
        self.place_floating()

    def resizeEvent(self, e):
        self.side.setFixedWidth(340 if self.width() < 1400 else 380)  # the screen is as wide as the window
        super().resizeEvent(e)

    def eventFilter(self, obj, e):
        """The saved divider goes on once the splitter is shown with its real size (on a hidden page Qt would rescale it)."""
        if obj is self.view and e.type() == QEvent.Resize:
            self.place_floating()
        if obj is self.split and e.type() in (QEvent.Resize, QEvent.Show) and not self.split_sized and self.split.isVisible():
            self.split_sized = True
            sizes = self.settings.live_split.get('sizes')
            ok = isinstance(sizes, list) and len(sizes) == 2 and all(isinstance(x, int) and x > 0 for x in sizes)
            self.default_split(sizes[1] if ok else None)
        return False

    # ---------------------------------------------------------------- views off while recording
    def set_recording_views(self, rec):
        """A recording starting turns the lidar view and every camera image off; it ending turns them back on."""
        if rec == self.recording:
            return
        self.recording = rec
        self.pause_lidar(rec)
        for v in self.strip.tiles.values():
            v.set_recording(rec)

    def pause_lidar(self, on):
        self.lidar_paused = on
        if on:
            self.view.set_layers([], np.empty(0, VERTEX))
        self.show_lidar.setVisible(on)
        self.hide_lidar.setVisible(self.recording and not on)
        self.place_floating()

    def place_floating(self):
        """The card top left of the lidar view and the controls top right; a narrow view puts the card under them. A view
        too low for the whole card folds it; opened there it scrolls."""
        if self.pages.currentIndex():
            return
        view, card, box = self.view, self.card, self.box
        box.layout().activate()
        box.adjustSize()
        box.move(max(16, view.width() - box.width() - 16), 16)
        y = 16 if 16 + card.width() + 8 <= box.x() else box.geometry().bottom() + 9
        card.set_compact(y + card.full_height() + 8 > view.height())
        card.set_room(view.height() - y - 8)
        card.move(16, y)
        for b in (self.show_lidar, self.hide_lidar):
            b.adjustSize()
        self.show_lidar.move((view.width() - self.show_lidar.width()) // 2, (view.height() - self.show_lidar.height()) // 2)
        self.hide_lidar.move(view.width() - self.hide_lidar.width() - 16, box.geometry().bottom() + 9)

    # ---------------------------------------------------------------- viewers
    def set_viewer(self, i):
        """Show viewer `i`; the card and controls float over the lidar view and sit in a row above the others."""
        lidar = i == 0
        self.pages.setCurrentIndex(i)
        self.settings.live_viewer = i
        for w in self.camera_parts:
            w.setVisible(lidar)
        if lidar:
            self.card.setParent(self.view)
            self.box.setParent(self.view)
        else:
            self.top.insertWidget(0, self.card, 0, Qt.AlignTop)
            self.top.addWidget(self.box, 0, Qt.AlignTop)
            self.card.set_compact(True)
            self.card.set_room(None)  # in the row, it takes what it needs
        self.top_row.setVisible(not lidar)
        for w in (self.card, self.box):
            w.show()
        self.place_floating()

    def view_menu(self):
        m = popup_menu(self)
        page = self.pages.currentIndex()

        def choice(text, on, cb, enabled=True):
            a = m.addAction(text)
            a.setCheckable(True)
            a.setChecked(on)
            a.setEnabled(enabled)
            a.triggered.connect(lambda _=False: cb())
        for i, name in enumerate(VIEWERS):
            choice(name, page == i, lambda i=i: self.set_viewer(i))
        if page == 0:
            m.addSeparator()
            for i, name in enumerate(SOURCES):
                choice(name, self.tap.source == i, lambda i=i: self.view.sourceChanged.emit(i))
            m.addSeparator()
            cal = self.zed3d.isEnabled()
            choice('ZED points in 3D' if cal else 'ZED points in 3D (calibrate a camera first)', self.zed3d.isChecked(),
                   self.zed3d.toggle, cal)
            if self.strip.tiles:
                choice('Camera views beside the lidar', self.orient == 'right', lambda: self.set_orient('right'))
                choice('Camera views below the lidar', self.orient == 'bottom', lambda: self.set_orient('bottom'))
            m.addSeparator()
            m.addAction('Display options…').triggered.connect(lambda _=False: self.view.show_panel())
        below(m, self.view_b)

    def colour_menu(self):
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
        how = self.view.style.transformer
        name = f"{'XYZ'[self.view.style.axis]} axis" if how == 'axis' else dict(COLOURS)[how]
        self.colour_b.setText(f'Colour: {name.lower() if how != "axis" else name}')

    def style_changed(self, st):
        self.tap.style = st  # the tap's worker packs the next frames with it
        if hasattr(self, 'colour_b'):
            self.label_colour()
            self.place_floating()

    def default_split(self, strip=None):
        """The strip `strip` px wide (high), default STRIP; the lidar view takes the rest, and later any resize."""
        total = sum(self.split.sizes()) or (self.split.width() if self.orient == 'right' else self.split.height())
        strip = strip or STRIP[self.orient]
        self.split.setSizes([max(1, total - strip), strip])

    def set_orient(self, orient):
        """Camera strip to the right of the lidar view or under it; the divider goes back to its default."""
        self.orient = orient
        self.split.setOrientation(Qt.Horizontal if orient == 'right' else Qt.Vertical)
        self.strip.set_orient(orient)
        self.default_split()
        self.save_split()

    def save_split(self, *_):
        self.settings.live_split = {'orient': self.orient, 'sizes': self.split.sizes()}

    def set_zed3d(self, on):
        self.settings.live_zed_cloud = on
        if on:
            for s, T in self.strip.T.items():
                cell = self.cams_ws.cells.get(s)
                if T is not None and cell is not None and not cell.depth_on:
                    cell.set_depth(True)

    def zed_layers(self):
        """('zed', xyz, None, rgb) per calibrated camera with fresh depth (cached per depth frame)."""
        out, now = [], time.monotonic()
        for s, T in self.strip.T.items():
            r = shm.latest_depth(s) if T is not None else None
            if r is None:
                continue
            bgr, depth, _, seq = r
            c = self.zed_cache.get(s)
            if c is None or c[0] != seq:
                intr = zed_intrinsics(s)
                if not intr:
                    continue
                c = self.zed_cache[s] = (seq, now, *zed_points(T, self.tap.extrinsic, depth, bgr, intr))
            if now - c[1] <= ZED_STALE_S:
                out.append(('zed', c[2], None, c[3]))
        return out

    def project(self):
        """PROJECT LIDAR toggled: the newest points go on at the next frame; tiles toggled off stop now."""
        on = set(self.strip.projected())
        for s, v in self.strip.tiles.items():
            if s not in on:
                v.set_projection(None, None)

    def set_zed_mode(self, serial, resolution, fps):
        """The Cameras viewer's resolution / fps pickers: stored as the Devices tile does; the preview restarts."""
        from ..devices.screen import store_zed  # here: the Connect screen reads this module's health rules
        cam = self.settings.camera(serial)
        store_zed(self.settings, self.rigd, serial, resolution, fps, cam['enabled'] if cam else True)
        self.sync_cameras()

    def sync_cameras(self):
        """Stream boxes and image views for the enabled cameras in the settings (rebuilt only when that set changes)."""
        cams = [c for c in self.settings.cameras if c['enabled']]
        self.strip.T = {c['serial']: saved_T(c['serial']) for c in cams}  # re-read on every show: a new calibration applies
        self.zed_cache = {}
        self.zed3d.setEnabled(any(T is not None for T in self.strip.T.values()))
        shown = tuple((c['serial'], c['resolution'], c['fps'], self.strip.T[c['serial']] is not None) for c in cams)
        if shown == self.zed_shown:
            return
        self.zed_shown = shown
        lay = self.zed_rows
        while lay.count():
            it = lay.takeAt(0)
            sub = it.layout()
            for w in [it.widget()] + ([sub.itemAt(i).widget() for i in range(sub.count())] if sub else []):
                if w:
                    w.setParent(None)
                    w.deleteLater()
        self.zed_boxes = {}
        selected = set(self.settings.streams)
        for c in cams:
            box = self.zed_boxes[c['serial']] = QCheckBox(f"ZED 2i {c['serial']}")
            box.setChecked(bool(set(zed_streams(c['serial'])) & selected))
            box.toggled.connect(self.streams_changed)
            self.zed_rows.addLayout(H(box, None, L(f"{c['resolution']} at {c['fps']} fps", 'meta')))
        if not cams:
            box = QCheckBox('ZED 2i')
            box.setEnabled(False)
            self.zed_rows.addLayout(H(box, None, L('Turn one on in Connect', 'meta')))
        self.strip.set_cameras([c['serial'] for c in cams])
        for v in self.strip.tiles.values():
            v.set_recording(getattr(self, 'recording', False))
        self.strip_box.setVisible(bool(cams))
        self.cams_ws.sync(cams)
        self.imu_ws.sync(cams)

    # ---------------------------------------------------------------- layout
    def build_bar(self):
        self.bar = bar = RecordBar()
        self.elapsed, self.size, self.eta, self.sync_warn = bar.elapsed, bar.size, bar.eta, bar.sync_warn
        self.sensors_btn = btn('Start sensors', 'primary', large=True)
        self.sensors_btn.clicked.connect(self.toggle_preview)
        self.options_btn = btn('Options', icon_name='sliders-horizontal', tip='What to record, sensor figures and data quality',
                               large=True)
        self.options_btn.setCheckable(True)
        self.options_btn.toggled.connect(self.side.setVisible)
        self.options_btn.toggled.connect(lambda on: setattr(self.win, 'live_options', on))
        self.name = QLineEdit(getattr(self.win, 'live_name', 'session'))
        self.name.setPlaceholderText('Name this recording')
        self.name.setAccessibleName('Recording name')
        self.name.setFixedSize(240, 52)
        self.name.textChanged.connect(self.name_changed)
        self.name.setToolTip("Recording name: the recording's folder is named after it")
        self.rec = btn('  Record', 'rec', large=True)
        self.rec.setIconSize(QSize(16, 16))
        self.rec.setFixedWidth(210)  # Record and Stop and save fill the same place
        self.rec.clicked.connect(lambda: self.toggle_record())
        bar.add(self.sensors_btn, self.options_btn, self.name, self.rec)

    # ---------------------------------------------------------------- actions
    def name_changed(self, text):
        self.win.live_name = text
        self.refresh_path()

    def refresh_path(self):
        if self.v['mode'] == 'record' and self.v['session_dir']:
            self.path.set_full(f"Saving to {tilde(self.v['session_dir'])}")
        else:
            stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d_%H-%M-%S')
            self.path.set_full(f"Saved to {tilde(Path(self.settings.recordings_root) / f'{stamp}_{safe_name(self.name.text())}')}")

    def streams_changed(self):
        names = [n for n, b in self.stream_boxes.items() if b.isChecked()]
        names += [n for serial, b in self.zed_boxes.items() if b.isChecked() for n in zed_streams(serial)]
        if not names:  # rigd needs a stream: the last one can't be unticked
            self.sender().setChecked(True)
            return
        self.settings.streams = names
        self.rigd.restart_preview()  # a running preview picks the selection up (a recording is never touched)

    def toggle_preview(self):
        if self.v['mode'] == 'preview':
            self.rigd.stop(False)
        else:
            self.rigd.start('preview')

    def toggle_record(self):
        if self.v['mode'] == 'record':
            self.rigd.stop()
        else:
            self.rigd.start('record', self.name.text())

    # ---------------------------------------------------------------- state
    def on_view(self, v):
        """rigd's status (every 500 ms and on every action)."""
        was_recording_run = self.v['mode'] == 'record' and self.v['state'] == 'running'
        self.v, raw = v, v['raw']
        if raw.get('t') and (not self.prev or raw['t'] != self.prev.get('t')):  # a new 1 Hz sample
            self.watch_drops(raw, self.prev)
            self.grew, self.prev = growth(raw, self.prev), raw
            self.quality.on_status(raw, self.last['hz'] if self.last else None)
        elif not raw:
            self.prev, self.grew, self.drops, self.lost_at = None, growth({}, None), set(), -LOSING_S
            self.quality.on_status({})
        self.hl = health(raw, self.grew, time.time())
        state, mode = v['state'], v['mode']
        rec = mode == 'record'
        if rec and state == 'running' and not was_recording_run:
            self.lock_rec()
        self.follow_sensors(v)
        self.follow_recording(v)
        self.cams_ws.set_recording(rec)
        self.set_recording_views(rec and state == 'running')
        busy = state in ('starting', 'stopping')
        run = state == 'running'
        self.show_sensors(raw, run)
        self.show_recorded(raw, rec)

        # options: what is locked while recording
        self.locked.setVisible(rec)
        self.name.setEnabled(not rec and not busy)
        for b in list(self.stream_boxes.values()) + list(self.zed_boxes.values()):
            b.setEnabled(not rec and not busy)
            b.setToolTip('Locked while recording' if rec else '')
        zed = raw.get('zed') or {} if run else {}
        for serial, view in self.strip.tiles.items():
            view.set_status(zed.get(str(serial)))
        self.cams_ws.on_status(zed)
        self.imu_ws.on_status(raw if run else {})
        sbg = sbg_detected(raw)
        self.stream_boxes['sbg'].setEnabled(not rec and not busy and sbg)
        self.sbg_note.setText('' if sbg else 'No USB serial port')
        self.refresh_path()

        msg = v['message'] or self.tap.error or ''
        self.alert_box.setVisible(bool(msg))
        if v['message']:
            short, step = self.trouble_of(v)
            detail = v.get('detail') or ''
            log = getattr(self.rigd, 'log', None)
            self.alert.setText(f"<b>{esc(short)}.</b> {esc(step)}" + (f"<br><span style='color:{T['fg3']}'>{esc(detail[:300])}</span>" if detail else '')
                               + (f"<br><a href='{QUrl.fromLocalFile(str(log)).toString()}' style='color:{T['fg']}'>Open the log</a>" if log else ''))
        else:
            self.alert.setText(esc(msg[:1].upper() + msg[1:]))
        tint(self.alert, 'rec')

        self.header(v)
        self.refresh_view()
        self.refresh_bar(*self.refresh_card())

    def follow_sensors(self, v):
        """Remember on the window that the sensors of this run were running, until the next start: if they die, they
        stopped, they did not fail to start."""
        state = v['state']
        if state == 'running':
            self.win.sensors_ran = True
        elif (state == 'idle' or state == 'starting' and v['raw'].get('state') != 'failed'  # not the last word of a dying run
              or v['message'].startswith('cannot start rigd')):
            self.win.sensors_ran = False

    def follow_recording(self, v):
        """Remember that the run is a recording, so that one which ends by itself is not called a failed sensor start."""
        win, run = self.win, getattr(self.win, 'rec_run', None)
        if v['mode'] == 'record':
            cam = bool((run or {}).get('cam') or v['raw'].get('zed')
                       or run_cameras(self.settings.streams, self.settings.cameras))
            win.rec_run = {'dir': v['session_dir'] or (run or {}).get('dir'), 'cam': cam,
                           'ran': (run or {}).get('ran') or v['state'] == 'running'}
            win.rec_died = win.rec_ended = None
            return
        if run:
            self.lock_rec()
        if v['state'] == 'failed':
            win.rec_ended = None
            if run:
                win.rec_run, win.rec_died = None, {**run, 'saved': session_saved(run['dir']), 'message': v['message']}
            elif (getattr(win, 'rec_died', None) or {}).get('message') != v['message']:
                win.rec_died = None  # a new start that failed at once: these words are about it, not the old recording
        elif v['state'] == 'idle':
            # a stop from this window goes back to the preview: a recording that leaves no sensors running was ended
            # by something else
            if run and run['ran']:
                win.rec_ended = {'saved': session_saved(run['dir'])}
            win.rec_run = win.rec_died = None
        else:
            win.rec_run = win.rec_died = win.rec_ended = None

    def trouble_of(self, v):
        """(short, next step) for rigd's message."""
        return trouble_of(self.win, v['message'])

    def show_recorded(self, raw, rec):
        """The stream boxes: what is selected; while recording, what of it rigd's status says is being recorded (an SBG with
        no port is left out)."""
        selected = set(self.settings.streams)
        live = rec and any(raw.get(k) for k in ('hesai', 'livox', 'sbg', 'zed'))
        boxes = [(box, name in selected, raw.get(name.split('_')[0])) for name, box in self.stream_boxes.items()]
        boxes += [(box, bool(set(zed_streams(serial)) & selected), (raw.get('zed') or {}).get(str(serial)))
                  for serial, box in self.zed_boxes.items()]
        for box, chosen, sensor in boxes:
            box.blockSignals(True)  # not the user's choice: the settings stay as they are
            box.setChecked(chosen and (not live or sensor is not None))
            box.blockSignals(False)

    def watch_drops(self, raw, prev):
        """What lost data between two 1 Hz samples: the lidars' counts, the cameras', the SBG's link errors. Cameras and
        the SBG that did stay noted for the rest of the run (on the window, so a rebuild keeps them)."""
        run, self.drops = getattr(self.win, 'drops_run', (None, set()))
        if run != raw.get('pid'):
            self.drops = set()
            self.win.drops_run = raw.get('pid'), self.drops
        if not prev or raw.get('pid') != prev.get('pid'):
            self.lost_at = -LOSING_S
            return
        if lost_total(raw) > lost_total(prev):
            self.lost_at = time.monotonic()
        for serial, z in (raw.get('zed') or {}).items():
            before = (prev.get('zed') or {}).get(serial) or {}
            if before.get('dropped') is not None and (z.get('dropped') or 0) > before['dropped']:
                self.drops.add(serial)
        a, b = raw.get('sbg') or {}, prev.get('sbg') or {}
        if b and any((a.get(k) or 0) > (b.get(k) or 0) for k in ('crc_errors', 'bad_etx')):
            self.drops.add('sbg')

    def show_sensors(self, raw, run):
        """The Options pane's figures for the two lidars."""
        self.h_addr.setText(f'{self.settings.hesai_ip}, UDP 2368')
        self.l_addr.setText(f'{self.settings.livox_ip}, points and IMU')
        for k, tag in (('hesai', self.h_tag), ('livox', self.l_tag)):
            lvl, text = self.hl[k]
            tag.setText(text if run else 'Not running')
            tint(tag, {'red': 'rec', 'ok': 'ok', 'wait': 'warn'}.get(lvl) if run else None)
        pps = self.grew['pps']
        self.h_pps.setText(f"{pps['hesai']:.0f}" if run and 'hesai' in pps else 'Unknown')
        hs, ls = raw.get('hesai'), raw.get('livox')
        lost = lambda s: f"{s['lost']:,} ({'exact' if s.get('loss_exact') else 'estimated'})" if s else 'Unknown'
        self.h_lost.setText(lost(hs))
        self.l_lost.setText(lost(ls))
        text, off, locked = hesai_sync(hs) if hs else ('UNKNOWN', None, False)
        self.h_state.setText(SYNC_WORDS[text])
        tint(self.h_state, ('ok' if locked else 'warn') if hs else None)
        self.h_off.setText('Unknown' if off is None else f'{off:+.2f}\u00a0µs')
        text, synced = livox_sync(ls) if ls else ('UNKNOWN', False)
        self.l_sync.setText(SYNC_WORDS[text])
        tint(self.l_sync, ('ok' if synced else 'warn') if ls else None)

    # ---------------------------------------------------------------- the status card
    def status_rows(self, raw):
        """(rows of the status card, {row key: the words its headline uses}, the selected sensors that are not there and so
        are not recorded)."""
        from ..progress import sbg_seen  # here: progress reads this module's health rules
        now, rows, names, missing = time.time(), [], {}, []
        hz = self.last['hz'] if self.last else {}
        rate = lambda v: 'Unknown' if v is None else f'{v:.0f}\u00a0Hz'
        pts = lambda key: self.quality.rows[key, 'rate'][1].pts
        streams, health_of = self.settings.streams, stream_health(raw, self.grew, now)
        for key, name, who, hz_key in (('hesai', 'Hesai', 'the Hesai', 'hes'), ('livox_points', 'Livox', 'the Livox', 'liv'),
                                       ('livox_imu', 'Motion', 'the Livox motion sensor', 'imu')):
            if key not in streams:
                continue
            level, text, _ = health_of[key]
            state = {'ok': 'ok', 'red': 'bad'}.get(level, 'warn')
            rows.append((key, state, name, rate(hz.get(hz_key)) if level == 'ok' else text, pts(key)))
            names[key] = who
            sensor = 'Hesai' if key == 'hesai' else 'Livox'
            if level == 'off' and sensor not in missing:
                missing.append(sensor)
        if 'sbg' in streams:
            sbg, names['sbg'] = raw.get('sbg') or {}, 'the GPS'
            seen = sbg_seen(self.win, self.v)
            if not sbg.get('connected'):
                there = seen or sbg_detected(raw)  # a port it could be on, or lost in this run: something is wrong
                rows.append(('sbg', 'warn' if there else 'off', 'GPS', 'Not connected', None))
                if not there:
                    missing.append('GPS')
            elif 'sbg' in self.drops:
                rows.append(('sbg', 'warn', 'GPS', 'Link errors', None))
            else:
                rows.append(('sbg', 'ok', 'GPS', rate((sbg.get('rates') or {}).get('IMU_SHORT')), pts('sbg')))
        cams = sorted(run_cameras(streams, self.settings.cameras), key=lambda c: c['serial'])
        for i, c in enumerate(cams):
            serial, key = str(c['serial']), f"cam{c['serial']}"
            name = f'Camera {i + 1}' if len(cams) > 1 else 'Camera'
            names[key] = 'camera ' + serial
            z = (raw.get('zed') or {}).get(serial) or {}
            st = z.get('state')
            slot = next((k for k, v in self.quality.zed_serials.items() if str(v) == serial), None)
            if st != 'running':
                rows.append((key, 'bad' if st in ('stale', 'failed', 'stopped') else 'warn', name,
                             (st or 'not running').capitalize(), None))
                if st in (None, 'failed', 'stopped'):
                    missing.append(f'Camera {serial}')
            elif serial in self.drops:
                rows.append((key, 'warn', name, 'Dropped frames', None))
            else:
                fps = z.get('fps')
                rows.append((key, 'ok', name, 'Unknown' if fps is None else f'{fps:.0f}\u00a0fps', slot and pts(slot)))
        lidars = [s for s in (raw.get('hesai'), raw.get('livox')) if s]
        if lidars:
            lost = lost_total(raw)
            about = 'about ' if any(not s.get('loss_exact') for s in lidars) else ''
            if lost:
                growing = time.monotonic() - self.lost_at < LOSING_S
                rows.append(('lost', 'bad' if growing else 'warn', 'Lost data', f'{about}{lost:,} packets', None))
            elif any(r[1] == 'bad' for r in rows):
                rows.append(('lost', 'off', 'Lost data', 'Unknown', None))  # silence is not counted as loss
            else:
                rows.append(('lost', 'ok', 'Lost data', 'None', None))
        return rows, names, missing

    def headline(self, rows, names):
        """(state, words): what is wrong, worst first, else what arrives."""
        v = self.v
        state, rec = v['state'], v['mode'] == 'record'
        died = getattr(self.win, 'rec_died', None)
        if died:
            return 'bad', 'The recording stopped' if died['ran'] else 'The recording failed to start'
        if v['message']:
            return 'bad', self.trouble_of(v)[0]
        if self.record_pending():
            return 'off', 'Starting the recording…'
        if state == 'idle':
            return 'off', 'Sensors are stopped'
        if state == 'starting':
            return 'off', 'Starting sensors…'
        if state != 'running':
            return 'off', 'Saving the recording…' if rec else 'Stopping sensors…'
        lidar = [k for k, *_ in LIDAR_STREAMS]
        silent = [k for k, st, _, text, _ in rows if st == 'bad' and k != 'lost' and text != STALLED]
        if silent:
            if {'hesai', 'livox_points'} <= set(silent):
                return 'bad', 'No data from the lidars'
            return 'bad', f'No data from {names[silent[0]]}'
        if any(st == 'bad' for _, st, *_ in rows):
            return 'bad', 'Losing data'
        warns = [(k, text) for k, st, _, text, _ in rows if st == 'warn']
        absent = {k for k, text in warns if k in lidar and text == 'Not running'}
        if 'hesai' in absent and len(absent) > 1:
            return 'warn', 'The lidars are not running'
        # the lidars first, then data lost earlier in this run (it stays lost), then the rest: what is wrong now before
        # what was only noted earlier in the run
        for key, text in sorted(warns, key=lambda w: 0 if w[0] in lidar else 1 if w[0] == 'lost' else
                                3 if w[1] in REMEMBERED else 2):
            if key == 'lost':
                return 'warn', 'Some data was lost'
            if text == 'Dropped frames':
                return 'warn', 'A camera dropped frames'
            if text == 'Link errors':
                return 'warn', 'Errors on the GPS link'
            who = names[key]
            if text == 'Not running':
                return 'warn', f'{who[0].upper()}{who[1:]} is not running'
            return 'warn', f"{'Waiting for' if key in lidar else 'No data from'} {who}"
        if all(st == 'off' or k == 'lost' for k, st, *_ in rows):
            return 'warn', 'No running sensor is selected'
        if any(st == 'off' and k != 'lost' for k, st, *_ in rows):  # something selected is not there: not "everything"
            here = [n for k, n in (('hesai', 'Hesai'), ('livox_points', 'Livox')) if k in names]
            if here:
                return 'ok', 'Both lidars are arriving' if len(here) == 2 else f'The {here[0]} is arriving'
            return 'ok', 'Not everything is connected'
        return 'ok', 'Everything is arriving'

    def refresh_card(self):
        """Fill the status card; (state, headline, sensors not being recorded) for the bar."""
        raw, run = self.v['raw'], self.v['state'] == 'running'
        rows, names, missing = self.status_rows(raw) if run else ([], {}, [])
        state, title = self.headline(rows, names)
        card = state, title
        if run and state == 'ok' and sync_warning(raw, self.settings.streams, self.win.ptp_down(), self.v['mode'] == 'record'):
            what = "clocks aren't in sync" if lidar_selected(self.settings.streams) else 'shared clock has stopped'
            card = 'warn', f'Arriving, but the {what}'  # the bar has its own words for it
        notes, foot = [], ''
        if run:
            if self.view.tag and self.view.tag[2] != 'rec':
                notes.append(esc(self.view.tag[1]))
            big, caption, _ = self.view.readout or ('', '', '')
            count = len(self.view.data)
            each = ', '.join(f"{POINT_NAMES.get(name, name)} {len(xyz):,}" for name, xyz, *_ in self.view.layers)
            foot = '<br>'.join(x for x in (f'Last frame {big} {caption}' if big else '',
                                           f'{count:,} points in view' if count else '', each if count else '') if x)
        self.card.set(*card, rows, notes, foot)
        self.place_floating()
        return state, title, missing

    # ---------------------------------------------------------------- the bar
    def record_pending(self):
        """Record was pressed and the preview is still going away."""
        return (self.rigd.pending or ('',))[0] == 'record'

    def lock_rec(self):
        """A recording has just started or ended: the big button and Ctrl+R wait STOP_GUARD_S."""
        self.started_at = time.monotonic()
        QTimer.singleShot(int(STOP_GUARD_S * 1000) + 20, self, self.unlock_rec)  # idle sends no more statuses

    def unlock_rec(self):
        """Qt may fire a timer early (by up to 5 %): while the lock still runs, ask again, or the button stays off."""
        if self.rec_locked():
            QTimer.singleShot(50, self, self.unlock_rec)
        else:
            self.refresh_rec()

    def rec_locked(self):
        return time.monotonic() - self.started_at < STOP_GUARD_S

    def refresh_rec(self):
        """The big button: Record whenever rigd is not busy (it starts the sensors too), Stop and save while recording,
        disabled for the first moment of a recording and after one."""
        v = self.v
        rec = v['mode'] == 'record'
        on = v['state'] not in ('starting', 'stopping') and not self.rec_locked()
        self.rec.setEnabled(on)
        self.rec.setText('  Stop and save' if rec else '  Record')
        ink = T['on_acc' if rec else 'on_rec'] if on else T['fg4']
        self.rec.setIcon(icon('stop' if rec else 'circle-dot', ink, 16, fill=ink))
        restyle(self.rec, 'primary' if rec else 'rec')
        self.rec.setToolTip(('Stop the recording and save it' if rec else 'Start recording') + '  (Ctrl+R)')

    def refresh_bar(self, health_state, title, missing):
        """The bar's words and buttons for the state rigd is in; `health_state`, `title`: the status card's headline."""
        v, raw = self.v, self.v['raw']
        state, mode = v['state'], v['mode']
        rec, run, busy = mode == 'record', state == 'running', state in ('starting', 'stopping')
        sync = sync_warning(raw, self.settings.streams, self.win.ptp_down(), rec) if run else ''
        died = getattr(self.win, 'rec_died', None)
        away = ''
        if run and missing:
            many = len(missing) > 1
            what = ', '.join(missing[:-1]) + ' and ' + missing[-1] if many else missing[0]
            verb = "aren't" if many else "isn't"
            here = 'connected' if missing == ['GPS'] else 'running'
            then = f"{verb} being recorded" if rec else "won't be recorded"
            away = f'{what} {verb} {here} and {then}.'

        sub = ''
        if rec:
            title = recording_name(v['session_dir'], self.name.text())
            sub = {'starting': 'Starting the recording…', 'stopping': 'Saving the recording…'}.get(state, away)
        elif died:
            sub = f'{self.trouble_of(v)[0]}.'
            if died['ran']:
                if not died['saved']:
                    sub += ' Check in Review what was saved.'
                elif died['cam']:  # session.json does not prove the camera files: rigd only logs a failed one
                    lidars = 'Lidar data is saved. ' if lidar_selected(self.settings.streams) else ''
                    sub += f' {lidars}Check the camera files in Review.'
                else:
                    sub += ' What was recorded until then is saved.'
        elif self.record_pending():
            title, sub = 'Starting the recording…', ''
        elif state == 'idle':
            title, sub = 'Sensors are stopped', 'Record starts the sensors too.'
            if ended := getattr(self.win, 'rec_ended', None):
                sub = ('The recording ended. It is in Review.' if ended['saved'] else
                       'The recording ended. Check in Review what was saved.')
        elif state == 'failed':
            title = 'The sensors stopped' if getattr(self.win, 'sensors_ran', False) else 'The sensors failed to start'
            sub = 'See the message above, then start them again.'
        elif state == 'starting':
            title, sub = 'Starting sensors…', 'Record works once they are running.'
        elif state == 'stopping':
            title, sub = 'Stopping sensors…', ''
        elif health_state == 'ok':
            title = 'Ready to record, without sync' if sync else 'Ready to record'
            sub = away or ('' if sync else 'Name it, press Record, then walk your route.')
        else:
            sub = away or 'You can record, but check this first.'
        self.bar.set_recording(rec)
        self.bar.set_text(title, sub)
        self.bar.title.setToolTip(str(v['session_dir'] or '') if rec else '')
        self.bar.sync_warn.setText(sync)
        self.bar.sync_line.setVisible(bool(sync))
        self.bar.sub.setVisible(bool(sub))

        if rec and run:
            self.elapsed.setText(clock(elapsed(raw)))
            eta = raw.get('eta_full_s')
            left = eta_text(eta)
            self.bar.set_disk(f"{human_bytes(raw.get('bytes') or 0)} so far{',' if left else ''}", left,
                              eta is not None and eta < LOW_DISK_S)
        elif rec and state == 'starting':
            self.elapsed.setText('00:00')
            self.bar.set_disk('', '', False)
        # while saving, the last figures stay

        self.name.setVisible(not rec)
        self.sensors_btn.setVisible(not rec)
        self.sensors_btn.setEnabled(not busy)
        on = mode == 'preview'
        self.sensors_btn.setText('Stop sensors' if on else 'Start sensors')
        restyle(self.sensors_btn, 'quiet' if on else 'primary')
        self.refresh_rec()

    def header(self, v):
        """Window header status and frame rates."""
        w, state, raw = self.win, v['state'], v['raw']
        red = [t for lvl, t in self.hl.values() if lvl == 'red']
        died = getattr(w, 'rec_died', None)
        if state == 'failed' or (v['message'] and state == 'running'):
            text, col = ('The recording stopped' if died and died['ran'] else self.trouble_of(v)[0]), 'bad'
        elif self.record_pending():
            text, col = 'Starting the recording…', 'off'
        elif state == 'idle':
            text, col = 'No sensors running', 'off'
        elif state != 'running':
            text, col = 'Starting sensors…' if state == 'starting' else 'Stopping…', 'off'
        elif v['mode'] == 'record':
            down = self.win.ptp_down()
            clocks = ('' if not sync_warning(raw, self.settings.streams, down, True) else
                      ', shared clock not running' if down and (all_synced(raw) or not lidar_selected(self.settings.streams))
                      else ', unsynced')
            text, col = (f'Recording {hms(elapsed(raw))}' + (', data dropout' if red else '')
                         + ''.join(f', {name} not running' for name in missing_lidars(raw, self.settings.streams))
                         + clocks, 'rec')
        else:
            n = (sum(1 for lvl, _ in self.hl.values() if lvl != 'off') + bool((raw.get('sbg') or {}).get('connected'))
                 + sum(1 for z in (raw.get('zed') or {}).values() if z.get('state') == 'running'))
            down = self.win.ptp_down()  # locked lidars drift apart without it: that wins
            ok, absent = ready(raw, self.settings.streams, down), missing_lidars(raw, self.settings.streams)
            live = f"{n} sensor{'' if n == 1 else 's'} live"
            text = 'Preview, data dropout' if red else f'{live}, ' + (
                'shared clock not running' if down else f'{absent[0]} not running' if absent else 'not synced' if not ok else
                'clocks in sync, ready to record' if all_synced(raw) else 'ready to record')
            col = 'bad' if red else 'ok' if ok else 'warn'
        hz = self.last['hz'] if self.last and state == 'running' else {}
        if hz:
            lost = sum((raw.get(k) or {}).get('lost', 0) for k in ('hesai', 'livox'))
            est = ' (estimated)' if any(s and not s.get('loss_exact') for s in (raw.get('hesai'), raw.get('livox'))) else ''
            f = lambda k: f"{hz[k]:.1f} Hz" if k in hz else 'rate unknown'
            rates = f"Hesai {f('hes')}, Livox {f('liv')}, IMU {hz.get('imu', 0):.0f} Hz, {lost:,} packets lost{est}"
        else:
            rates = ''
        if getattr(w, 'rates', None):
            w.rates.setText(rates)
        if getattr(w, 'status', None):
            w.status.set(col, text, rates)

    def refresh_view(self):
        """The viewport's tag and readout, from rigd's state and the newest frame."""
        v, raw, view = self.v, self.v['raw'], self.view
        if v['state'] != 'running':
            view.readout, view.tag = None, None
            if self.last is not None:
                self.last = None
                view.set_layers([], np.empty(0, VERTEX))
                self.imu.set_data(None, 0)
            return
        skip = self.grew['tap']  # rigd's tap_dropped grew: real packet loss into the preview
        reds = [(k, t) for k, (lvl, t) in self.hl.items() if lvl == 'red']
        no_corr = raw.get('hesai') and self.last and self.last['no_correction'] and self.tap.source != 2
        if reds:
            view.set_tag(', '.join(k.capitalize() for k, _ in reds), reds[0][1], 'rec')
        elif no_corr:
            view.set_tag('Hesai', 'No correction file for the Hesai', 'warn')
        elif self.layers_uncal and self.tap.source != HESAI:
            view.set_tag('Fusion', 'The lidars are not calibrated to each other', 'warn')
        elif skip:
            view.set_tag('Live view', 'The live view is skipping frames', 'fg3')
        else:
            view.tag = None
        if self.last and self.last['t_ns']:
            view.set_readout(timecode(self.last['t_ns']), 'UTC, no new data' if reds else 'UTC', 'fg3')
        else:
            view.readout = None

    def on_frame(self, f):
        """A fused frame from the tap (at most 10 Hz)."""
        self.last = f
        if f['layers'] is not None and not self.lidar_paused:
            layers, packed = f['layers'], f['packed']
            zl = self.zed_layers() if self.zed3d.isChecked() and self.zed3d.isEnabled() else []
            if zl:
                layers = layers + zl
                packed = None if packed is None else np.concatenate([packed, pack(zl, self.view.colors)])
            self.view.set_layers(layers, packed, time.monotonic())
            self.layers_uncal = f['uncalibrated']
        self.imu.set_data(f['imu'], f['imu_t'])
        self.quality.on_imu(f['imu'])
        self.imu_ws.on_frame(f)
        if f['layers'] is not None and self.cams_ws.wants_lidar():
            self.cams_ws.on_lidar(lidar_in_livox(f['layers'], self.tap.extrinsic))
        on = [s for s in self.strip.projected() if not self.strip.tiles[s].paused]
        if on and f['layers'] is not None:
            pts = lidar_in_livox(f['layers'], self.tap.extrinsic)
            if len(pts) > MAX_PROJECTED:
                pts = pts[:: len(pts) // MAX_PROJECTED + 1]
            for s in on:
                self.strip.tiles[s].set_projection(pts, self.strip.T[s])
        hz = f['hz']
        if self.v['state'] == 'running':
            self.h_hz.setText(f"{hz['hes']:.1f}")
            self.l_hz.setText(f"{hz['liv']:.1f}")
            self.l_imu.setText(f"{hz['imu']:.0f}")
        else:
            for lab in (self.h_hz, self.l_hz, self.l_imu):
                lab.setText('Unknown')
        self.refresh_view()
        self.header(self.v)
