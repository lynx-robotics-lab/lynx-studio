"""Connect screen: one row per sensor (what it is doing, in words; configured IPs, ports and what rigd reports under
"Details"), the IP and camera dialogs, and Stop / Start sensors.

The IPs are the ones rigd gets at its next start (`RigdClient.command`), so the rows always show the *configured*
values; connection state and what each sensor reports (firmware, spin, clock, Livox serial and fw_type) come from rigd's
status line (`sensors`), in preview and recording alike; unknown values read "Unknown", never a guess.

ZED 2i rows: one per camera found on USB, listed by the SDK, configured, or run by rigd. Finding them runs the SDK's
device list through the system python (`zed.probe`, 1-2 s) on a worker thread, at the first show and on "Look again";
while a camera is open (rigd's preview) the SDK does not list it, so USB (`system.usb`), the settings and rigd's `zed`
status fill in. Live figures come from rigd's `zed` status.
"""
import ipaddress
import json
import sys
import threading
import time

from PySide6.QtCore import QObject, QProcess, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QWidget

from .. import progress
from ..elements import STATES, ActionBar, btn, set_icon
from ..icons import icon
from ..live.rigd_client import run_cameras, sbg_detected
from ..live.screen import elapsed, health, trouble, trouble_of
from ..settings import app_dir, zed_streams
from ..system import helper, usb
from ..theme import T
from ..widgets import H, L, V, page, tabular
from ..zed import probe
from ..zed.capture import zed_video_in_use

NOTE = 'Livox install attitude is reset to zero on connect; mounting offsets live in calibration.'
APPLY = 'Changed addresses apply the next time the sensors start.'
# ClockSource code -> label. Only the code seen on this rig is mapped; others show as codes, never guessed.
CLOCK = {'1': 'PTP'}
NO_SDK = 'ZED SDK not installed. Install the ZED SDK for Ubuntu 22.04/24.04 from stereolabs.com'
DEFAULT_MODE = ('HD720', 30)
ZED_STATE = {'running': 'Live', 'opening': 'Opening…', 'starting': 'Starting…', 'stale': 'No data', 'failed': 'Failed',
             'stopped': 'Stopped'}
# status words -> the row's state (icon and colour); any other word is calm
STATE_OF = {'Live': 'ok', 'No data': 'warn', 'Failed': 'warn', 'Stopped': 'warn'}
LIMITED = 'A camera is streaming, so this look used USB and your settings, not the ZED SDK.'
SBG_APPLY = ("This writes the SBG's flash: IMU output 200 Hz, quaternion 50 Hz. The SBG then reboots (about 10 s).\n\n"
             'A running preview is stopped during it and restarted after.')
SBG_DEFAULT = ('/dev/ttyUSB0', 921600)
FIX = {'NO_SOLUTION': 'No fix', 'SINGLE': '3D fix', 'PSRDIFF': 'DGNSS', 'RTK_FLOAT': 'RTK float', 'RTK_INT': 'RTK fixed'}
UNKNOWN = 'Unknown'


def valid_ip(s):
    """The IPv4 address in `s` (surrounding spaces ignored), or None."""
    try:
        return str(ipaddress.IPv4Address(s.strip()))
    except ValueError:
        return None


def check_ips(hesai, livox, host):
    """(normalised (hesai, livox, host), None) or (None, the first problem in words)."""
    out = []
    for name, s in (('Hesai', hesai), ('Livox', livox), ('Host', host)):
        ip = valid_ip(s)
        if ip is None:
            return None, f'{name} address is not a valid IPv4 address'
        out.append(ip)
    if len(set(out)) < 3:
        return None, 'Hesai, Livox and Host addresses must all differ'
    return tuple(out), None


def known(v, fmt='{}'):
    return UNKNOWN if v is None else fmt.format(v)


NOT_PINNED = 'Not pinned: pin it so other serial devices are never probed'


def sbg_pin_target(st):
    """(tty, USB serial) of the connected, not yet pinned SBG that can be pinned, else None."""
    st = st or {}
    tty = (st.get('port') or '').rpartition('/')[2]
    serial = (st.get('adapter') or {}).get('serial')
    if st.get('connected') and not st.get('pinned') and serial and helper.SERIAL_TTY.fullmatch(tty):
        return tty, serial
    return None


def sbg_rows(st):
    """Facts and health warnings of the SBG row from rigd's `sbg` status (None: not running)."""
    st = st or {}
    g = st.get('gnss') or {}
    fix = g.get('fix')
    heading = (f"{g['heading_deg']:.1f}° ±{g.get('heading_acc_deg') or 0:.1f}" if g.get('heading_valid') and g.get('heading_deg') is not None
               else 'Not solved' if g.get('heading_status') else UNKNOWN)
    if g.get('baseline_m') is not None:
        heading += f", antennas {g['baseline_m']:.2f} m apart"
    errs = None if 'crc_errors' not in st else (st.get('crc_errors') or 0) + (st.get('bad_etx') or 0)
    lat = st.get('latency_timer_ms')
    link = UNKNOWN if errs is None else f'{errs} errors' + ('' if lat is None else f', {lat} ms latency')
    imu = (st.get('rates') or {}).get('IMU_SHORT')
    port = st.get('port') or 'Automatic'
    if st.get('pinned'):
        port += f" (pinned to {(st.get('adapter') or {}).get('serial') or '?'})"
    sv = lambda a, b: UNKNOWN if g.get(a) is None and g.get(b) is None else f'{known(g.get(a))} / {known(g.get(b))}'
    rows = [('Port', port), ('Baud rate', known(st.get('baud'))),
            ('Fix', UNKNOWN if fix is None else FIX.get(fix, fix.replace('_', ' ').capitalize())),
            ('Satellites used / tracked', sv('sv_used', 'sv_tracked')),
            ('Second antenna, used / tracked', sv('secondary_used', 'secondary_tracked')),
            ('Heading', heading), ('Signal strength (mean C/N0)', known(g.get('cn0_mean'), '{:.0f} dB-Hz')),
            ('Serial link', link), ('IMU rate', known(imu, '{:.0f} Hz'))]
    return rows, list(st.get('health') or []) + ([NOT_PINNED] if st.get('connected') and not st.get('pinned') else [])


def tile_info(sid, view, settings):
    """(status words, is connected, [(label, value)]) for sensor `sid` ('hesai', 'livox' or 'sbg')."""
    raw = view['raw'] or {}
    st = raw.get(sid) if view['state'] == 'running' else None
    connected = bool(st and st.get('connected'))
    status = 'Connected' if connected else 'No data' if st else 'Not connected'
    m = (raw.get('sensors') or {}).get(sid) or {} if st else {}
    if sid == 'sbg':
        return status, connected, sbg_rows(st)[0]
    if sid == 'hesai':
        spin, clock = m.get('spin_code'), m.get('clock_source')
        rpm = m.get('spin_rpm')
        rows = [('IP address', settings.hesai_ip), ('Data', 'UDP 2368'), ('Control', 'PTC 9347'),
                ('Spin', f'{rpm} RPM' if rpm else UNKNOWN if spin is None else f'Code {spin}'), ('Firmware', m.get('firmware') or UNKNOWN),
                ('Clock source', UNKNOWN if clock is None else CLOCK.get(str(clock), f'Code {clock}'))]
        if m.get('return_mode') is not None:
            rows.append(('Return mode', str(m['return_mode'])))
    else:
        fw = m.get('fw_type')
        rows = [('IP address', settings.livox_ip), ('This computer', settings.host_ip), ('Points', 'UDP 56301'), ('IMU', 'UDP 56401'),
                ('Serial number', m.get('serial') or UNKNOWN), ('Firmware type', known(fw))]
    return status, connected, rows + [('Driver', 'Built in')]


def scan_cameras(list_sdk=True):
    """{'sdk': pyzed found, 'cameras': SDK device list, 'usb': usb.Scan, 'error': str or None}. Slow: off the UI thread.
    `list_sdk` False leaves the SDK's device list alone; 'skipped' says the list was left out."""
    out = {'sdk': False, 'cameras': [], 'usb': usb.Scan([], []), 'error': None, 'skipped': False}
    try:
        out['usb'] = usb.scan()
        py = probe.find_python()
        out['sdk'] = py is not None
        # The SDK's device list makes an open camera drop frames (2 per scan, measured): not while one streams.
        out['skipped'] = bool(py) and (not list_sdk or zed_video_in_use())
        out['cameras'] = (probe.list_cameras(py) or []) if py and not out['skipped'] else []
    except Exception as e:  # noqa: BLE001 - shown on the tile, the rest of the app keeps working
        out['error'] = f'{type(e).__name__}: {e}'
    return out


def zed_serials(scan, view, settings):
    """Every camera to show a tile for, as ints in a stable order: configured first, then found."""
    found = [c['serial'] for c in settings.cameras]
    found += [int(c['serial']) for c in (scan or {}).get('cameras') or [] if int(c['serial']) > 0]  # an open camera lists as S/N 0
    found += [int(usb.unit_serial(u)) for u in usb.zed_units(((scan or {}).get('usb') or usb.Scan([], [])).devices) if usb.unit_serial(u).isdigit()]
    found += [int(s) for s in ((view['raw'] or {}).get('zed') or {}) if str(s).isdigit()] if view['state'] == 'running' else []
    return list(dict.fromkeys(found))


def recording(rigd, v=None):
    """A recording is starting, running or stopping: nothing may restart or stop the sensors (rigd's `pending` holds one
    that is still waiting for the preview to go)."""
    return (v or rigd.view())['mode'] == 'record' or (rigd.pending or ('',))[0] == 'record'


def store_zed(s, rigd, serial, resolution, fps, enabled=True):
    """Store camera `serial` in settings `s`; enabling it selects its streams. A running preview restarts to apply it
    (never a recording). The Devices tile's dialog and the Cameras viewer's pickers both land here."""
    was = s.camera(serial)
    cams = [c for c in s.cameras if c['serial'] != serial] + [{'serial': serial, 'resolution': resolution, 'fps': fps, 'enabled': enabled}]
    s.cameras = sorted(cams, key=lambda c: c['serial'])
    names = [n for n in s.streams if n not in zed_streams(serial)]
    if enabled:
        names += zed_streams(serial)
    s.streams = names
    if was != s.camera(serial) and not recording(rigd) and rigd.view()['mode'] == 'preview':
        rigd.restart_preview()


def zed_tile_info(serial, scan, view, settings):
    """(status words, is live, [(label, value)], [warnings]) of the row of camera `serial`. `scan` None: not scanned yet."""
    scan = scan or {}
    st = ((view['raw'] or {}).get('zed') or {}).get(str(serial)) if view['state'] == 'running' else None
    cam = settings.camera(serial)
    mode = (cam['resolution'], cam['fps']) if cam else DEFAULT_MODE
    sdk = next((c for c in scan.get('cameras') or [] if int(c['serial']) == serial), None)
    devs = (scan.get('usb') or usb.Scan([], [])).devices
    unit = next((u for u in usb.zed_units(devs) if usb.unit_serial(u) == str(serial)), None)
    notes = []
    if st:
        status = ZED_STATE.get(st.get('state'), str(st.get('state')).capitalize())
        if st.get('error') or st.get('last_exit'):
            notes.append(str(st.get('error') or st.get('last_exit')))
    elif cam and not cam['enabled']:
        status = 'Off'
    elif unit or sdk:
        status = 'Connected' if cam else 'Not set up'
    else:
        status = 'Looking…' if not scan else 'Not connected'
    speed = max((d.speed or 0 for d in unit), default=0) if unit else st.get('link_mbps') if st else None
    link = UNKNOWN if not speed else f'USB 3, {speed / 1000:g} Gb/s' if speed >= usb.USB3_SPEED else f'USB 2, {speed:g} Mb/s'
    model = (st or {}).get('model') or (sdk or {}).get('model', '').replace('MODEL.', '').replace('ZED2i', 'ZED 2i') or UNKNOWN
    rows = [('Model and firmware', f"{model} / {known((st or {}).get('fw'))}"), ('USB link', link)]
    if unit:
        ctrl = unit[0].controller
        mine = {d.path for d in unit}
        shared = [d for d in usb.neighbours(devs, unit[0]) if d.path not in mine and d.dev_class != '09'
                  and not any(d.path.startswith(m + '/') or m.startswith(d.path + '/') for m in mine)]
        names = list(dict.fromkeys(d.product_name or f'{d.vendor}:{d.product}' for d in shared))
        names = ', '.join(names[:2]) + (f' and {len(names) - 2} more' if len(names) > 2 else '')
        modes = {str(c['serial']): (c['resolution'], c['fps']) for c in settings.cameras if c['enabled']}
        modes.setdefault(str(serial), mode)
        load = usb.controller_load(devs, modes).get(ctrl, 0.0)
        rows += [('USB controller and load', f'{ctrl or UNKNOWN}, {load:.0f} of about {usb.USB3_BUDGET_MBPS:.0f} MB/s'),
                 ('Shares it with', names or 'Nothing')]
        notes += [w for w in usb.warnings(scan['usb'], modes) if str(serial) in w]
    rows.append(('Mode', f'{mode[0]} at {mode[1]} fps' + ('' if cam and cam['enabled'] else ', turned off')))
    if st and st.get('state') == 'running':
        temp = (st.get('temperature_c') or {}).get('imu')
        exp = st.get('exposure_us')
        rows += [('Frames a second, dropped', f"{st.get('fps') or 0:.1f}, {st.get('dropped') or 0} dropped"),
                 ('IMU rate, temperature', f"{st.get('imu_hz') or 0:.0f} Hz, {known(temp, '{:.1f} °C')}"),
                 ('Exposure, gain', UNKNOWN if exp is None else f"{exp / 1000:.1f} ms, gain {known(st.get('gain'))}")]
    rows.append(('Driver', 'lynx-zed process'))
    if scan and not scan.get('sdk'):
        notes.insert(0, NO_SDK)
    if scan.get('error'):
        notes.append(f"Camera scan failed: {scan['error']}")
    return status, bool(st and st.get('state') == 'running'), rows, notes


def lidar_status(sid, view, settings, health, late):
    """(words, state, line) of a lidar's row: Live once data of every selected stream was heard."""
    if view['state'] != 'running':
        return 'Not connected', 'off', ''
    chosen = [field for stream, field in progress.LIDAR_FIELDS[sid] if stream in settings.streams]
    st = view['raw'].get(sid)
    if not st:
        if not chosen:
            return 'Off', 'off', ''
        return 'Not connected', 'warn' if late else 'off', ''
    level, text = health[sid]
    if level == 'red':
        return 'No data', 'warn', ('Stalled: the disk writer is blocked' if text.startswith('Stalled')
                                   else text.replace('IMU: no data', 'No motion data').replace(' s', '\u00a0s'))
    if chosen and all(st.get(f) for f in chosen):
        return 'Live', 'ok', ''
    if st.get('connected'):
        return 'Connected', 'warn' if late and chosen else 'info', 'Waiting for data' if chosen else ''
    return 'No data', 'warn' if late else 'off', ''


def frames_line(hz):
    """'10 frames a second' for a measured rate, '' when there is none."""
    if not hz or hz <= 0:
        return ''
    n = f'{hz:.0f}' if abs(hz - round(hz)) < .25 else f'{hz:.1f}'
    return f'{n}\u00a0frames a second'


def field(label, widget):
    """A dialog field: its label above it."""
    lab = L(label, 'muted')
    lab.setBuddy(widget)
    widget.setAccessibleName(label)
    return V(lab, widget, spacing=6)


class ZedDialog(QDialog):
    """Resolution and fps (only the ZED 2i's supported pairs) and whether the camera runs with rigd."""

    def __init__(self, parent, serial, cam):
        super().__init__(parent)
        self.setObjectName('root')
        self.setWindowTitle(f'ZED 2i {serial}')
        self.setMinimumWidth(440)
        cam = cam or {'resolution': DEFAULT_MODE[0], 'fps': DEFAULT_MODE[1], 'enabled': True}
        self.res, self.fps = QComboBox(), QComboBox()
        self.res.addItems(list(usb.ZED2I_MODES))
        self.res.currentTextChanged.connect(self.fill_fps)
        self.res.setCurrentText(cam['resolution'])
        self.fill_fps(cam['resolution'], cam['fps'])
        self.enabled = QCheckBox('Run this camera (preview and recording)')
        self.enabled.setChecked(cam['enabled'])
        self.budget = tabular(L('', 'meta', wrap=True))
        for w in (self.res, self.fps):
            w.currentTextChanged.connect(self.show_budget)
        save, cancel = btn('Save', 'primary'), btn('Cancel')
        save.setDefault(True)
        save.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        self.setLayout(V(L(f'ZED 2i, serial {serial}', 'h'), field('Resolution', self.res), field('Frames a second', self.fps),
                         self.budget, self.enabled,
                         L('A running preview restarts to apply it; a recording is never touched.', 'muted', wrap=True),
                         H(None, cancel, save), spacing=14, margins=(24, 22, 24, 20)))
        self.show_budget()

    def fill_fps(self, res, want=None):
        cur = want or (int(self.fps.currentText()) if self.fps.currentText() else None)
        allowed = usb.ZED2I_MODES[res][2]
        self.fps.blockSignals(True)
        self.fps.clear()
        self.fps.addItems([str(f) for f in allowed])
        self.fps.setCurrentText(str(cur if cur in allowed else 30 if 30 in allowed else allowed[-1]))
        self.fps.blockSignals(False)

    def show_budget(self, *_):
        r, f = self.values()[:2]
        w, h, _ = usb.ZED2I_MODES[r]
        self.budget.setText(f'Needs about {usb.zed_budget_mbps(w, h, f):.0f} MB/s. One USB 3 controller carries about '
                            f'{usb.USB3_BUDGET_MBPS:.0f} MB/s.')

    def values(self):
        return self.res.currentText(), int(self.fps.currentText()), self.enabled.isChecked()


class IpDialog(QDialog):
    """Edits the three rig addresses; Save is enabled only for a valid, distinct set, and the problem is said under its
    field. `restart` is set when the user chose to restart the preview (offered only while a preview runs, never during a
    recording)."""

    def __init__(self, parent, settings, can_restart, focus='hesai'):
        super().__init__(parent)
        self.setObjectName('root')
        self.setWindowTitle('Sensor settings')
        self.setMinimumWidth(480)
        self.restart = False
        self.edits = {k: QLineEdit(v) for k, v in (('hesai', settings.hesai_ip), ('livox', settings.livox_ip), ('host', settings.host_ip))}
        self.err = L('', 'meta', color=T['warn'], wrap=True)
        self.err_box = QWidget()
        mark = QLabel()
        mark.setPixmap(icon('alert', T['warn'], 16).pixmap(16, 16))
        h = QHBoxLayout(self.err_box)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(mark, 0, Qt.AlignTop)
        h.addWidget(self.err, 1)
        self.save = btn('Save', 'primary')
        self.save.clicked.connect(self.accept)
        cancel = btn('Cancel')
        cancel.clicked.connect(self.reject)
        btns = [None, cancel, self.save]
        if can_restart:
            self.now = btn('Restart preview now')
            self.now.clicked.connect(self.restart_now)
            btns.insert(2, self.now)
        self.fields = V(spacing=14, margins=(0, 0, 0, 0))
        self.slots = {}
        for k, label in (('hesai', 'Hesai Pandar40P address'), ('livox', 'Livox Mid-360 address'), ('host', "This computer's address")):
            self.slots[k] = field(label, self.edits[k])
            self.fields.addLayout(self.slots[k])
            self.edits[k].textChanged.connect(self.check)
        self.setLayout(V(L('Sensor addresses', 'h'), self.fields, L(NOTE, 'muted', wrap=True), L(APPLY, 'muted', wrap=True),
                         H(*btns), spacing=14, margins=(24, 22, 24, 20)))
        self.edits[focus].setFocus()
        self.check()

    def values(self):
        return check_ips(*(self.edits[k].text() for k in ('hesai', 'livox', 'host')))

    def check(self):
        ips, err = self.values()
        self.err.setText(err or '')
        bad = next((k for k, e in self.edits.items() if valid_ip(e.text()) is None), 'host')  # two alike: under the last
        self.slots[bad].addWidget(self.err_box)  # Qt moves a widget added again
        self.err_box.setVisible(err is not None)
        for b in (self.save, getattr(self, 'now', None)):
            if b:
                b.setEnabled(ips is not None)

    def restart_now(self):
        self.restart = True
        self.accept()


def sbg_apply_command(port, baud):
    """(program, args) of the one-time SBG save (`sbg_config`), run with this app's python."""
    return sys.executable, ['-m', 'lynx_studio.sbg_config', port, str(baud)]


def sbg_result(out):
    """The line to show from `sbg_config`'s output (its last JSON line), or what went wrong."""
    for line in reversed(out.strip().splitlines()):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict):
            detail = str(r.get('detail') or '')
            if not r.get('ok'):
                return f'Save failed: {detail}'
            detail = detail.removeprefix('saved: ')
            return f'Saved: {detail}'
    return 'Save failed: ' + (out.strip().splitlines() or ['no output'])[-1]


class SbgSave(QObject):
    """The one-time SBG save (sbg_config: IMU 200 Hz / quaternion 50 Hz to flash). rigd holds the port, so a preview is
    stopped first (and rigd held off) and restarted after; never during a recording. Owned by the window, child of the
    RigdClient, so rebuilding the Devices screen mid-save neither kills it nor leaves rigd held."""

    def __init__(self, rigd):
        super().__init__(rigd)
        self.rigd, self.port, self.job, self.resume, self.msg, self.proc = rigd, SBG_DEFAULT, None, False, '', None
        rigd.changed.connect(self.on_view)

    def on_view(self, v):
        sbg = v['raw'].get('sbg') if v['state'] == 'running' else None
        if sbg and sbg.get('port') and sbg.get('baud'):
            self.port = (sbg['port'], int(sbg['baud']))
        if self.job == 'waiting' and v['pid'] is None:  # rigd has let go of the port
            self.run()

    def start(self):
        v = self.rigd.view()
        self.resume = v['pid'] is not None and v['mode'] == 'preview'
        self.job, self.msg = 'waiting', 'Saving to the device…'
        self.rigd.hold = 'the SBG settings are being saved (about 20 s)'  # before the stop: nothing may grab the port meanwhile
        if v['pid'] is not None:
            self.rigd.stop(False)  # on_view runs the save once rigd is gone
        self.rigd.changed.emit(self.rigd.view())

    def run(self):
        self.job = 'running'
        self.proc = p = QProcess(self)
        p.setWorkingDirectory(app_dir())
        p.setProcessChannelMode(QProcess.MergedChannels)
        p.finished.connect(lambda *_: self.done(sbg_result(bytes(p.readAll()).decode(errors='replace'))))
        p.errorOccurred.connect(lambda e: e == QProcess.FailedToStart and self.done(f'Save failed: cannot start: {p.errorString()}'))
        p.start(*sbg_apply_command(*self.port))

    def done(self, msg):
        self.job, self.msg, self.proc = None, msg, None
        self.rigd.hold = ''
        if self.resume:
            self.resume = False
            self.rigd.start('preview')
        self.rigd.changed.emit(self.rigd.view())


class _Scanned(QObject):
    done = Signal(dict)  # emitted from the worker thread: delivered queued on the UI thread


class SensorRow(QFrame):
    """One sensor: icon, name and role; its status (icon and words) and a measured line; the actions at the right. Warnings
    and messages under it, everything else under "Details"."""

    def __init__(self, name, role, icon_name, settings_cb=None):
        super().__init__()
        self.setObjectName('checkrow')
        self.shown = self.state = None
        mark = QLabel()
        mark.setPixmap(icon(icon_name, T['fg3'], 26).pixmap(26, 26))
        mark.setFixedWidth(26)
        self.name_l, self.role_l = L(name, 'rowname'), L(role, 'muted', wrap=True)
        self.state_icon, self.status = QLabel(), L('', wrap=True)
        self.state_icon.setFixedSize(18, 18)
        self.line = tabular(L('', 'muted', wrap=True))
        self.action = btn('', 'quiet')  # what the row offers now (`set_action`)
        self.action.hide()
        self.on_action = None
        self.action.clicked.connect(lambda: self.on_action and self.on_action())
        self.buttons = H(self.action, spacing=8)
        self.details_b = btn('Details', 'quiet', 'chevron-down')
        self.details_b.setCheckable(True)
        self.details_b.setAccessibleName(f'Details of {name}')
        self.details_b.toggled.connect(self._open)
        who, what = QWidget(), QWidget()
        who.setLayout(V(self.name_l, self.role_l, spacing=2, margins=(0, 0, 0, 0)))
        who.setFixedWidth(300)
        what.setLayout(H(self.state_icon, self.status, spacing=9, margins=(0, 0, 0, 0)))
        what.setFixedWidth(190)
        top = H(mark, who, what, self.line, self.buttons, self.details_b, spacing=20, margins=(4, 0, 0, 0))
        top.setStretch(3, 1)

        self.note_box = QWidget()
        self.note_icon, self.notes = QLabel(), L('', 'note', wrap=True)
        self.note_icon.setFixedSize(16, 16)
        self.notes.setTextFormat(Qt.PlainText)
        h = QHBoxLayout(self.note_box)
        h.setContentsMargins(50, 0, 0, 0)
        h.setSpacing(9)
        h.addWidget(self.note_icon, 0, Qt.AlignTop)
        h.addWidget(self.notes, 1)
        self.note_box.hide()

        self.details = QWidget()
        self.facts = QGridLayout()
        self.facts.setHorizontalSpacing(16)
        self.facts.setVerticalSpacing(6)
        self.facts.setColumnMinimumWidth(2, 24)
        self.facts.setColumnStretch(1, 1)
        self.facts.setColumnStretch(4, 1)
        self.hint = L('', 'muted', wrap=True)
        self.hint.hide()
        self.settings_b = btn('Settings')  # a camera row whose own action is something else
        self.settings_b.hide()
        if settings_cb:
            self.settings_b.clicked.connect(lambda: settings_cb())
        self.more = H(self.settings_b, None)
        self.details.setLayout(V(self.facts, self.hint, self.more, spacing=10, margins=(50, 4, 0, 4)))
        self.details.hide()
        self.setLayout(V(top, self.note_box, self.details, spacing=8, margins=(0, 18, 0, 18)))

    def _open(self, on):
        self.details.setVisible(on)
        set_icon(self.details_b, 'chevron-up' if on else 'chevron-down', T['fg3'], 17)

    def set_action(self, text, on_action=None, kind='quiet', icon_name=None, enabled=True):
        b = self.action
        b.setVisible(bool(text))
        self.on_action = on_action
        if (b.text(), b.objectName()) != (text, kind):
            b.setText(text)
            b.setObjectName(kind)
            b.setAccessibleName(f'{text}, {self.name_l.text()}')
            b.setIcon(QIcon())
            if icon_name:
                set_icon(b, icon_name, T['fg'], 17)
            b.setStyle(b.style())  # re-polish: the role changed
        b.setEnabled(enabled)

    def set_line(self, text):
        self.line.setText(text)

    def set_notes(self, lines, warn=True):
        self.notes.setText('\n'.join(lines))
        self.note_box.setVisible(bool(lines))
        self.note_icon.setPixmap(icon('alert' if warn else 'circle-dot', T['warn' if warn else 'fg3'], 16).pixmap(16, 16))
        self.notes.setStyleSheet(f"color: {T['warn']};" if warn else '')

    def set_rows(self, status, live, kvs, state=None):
        """The status in words (its icon from `state`; else ok when `live`) and the facts under "Details"."""
        state = state or ('ok' if live else 'off')
        if (status, state) != (self.status.text(), self.state):
            self.state = state
            name, tok = STATES[state][:2]
            self.state_icon.setPixmap(icon(name, T[tok], 18).pixmap(18, 18))
            self.status.setText(status)
            self.status.setStyleSheet(f'color: {T[tok]};')
        kvs = tuple(kvs)
        if kvs == self.shown:  # status arrives every 500 ms: rebuild the facts only when they changed
            return
        self.shown = kvs
        while self.facts.count():
            w = self.facts.takeAt(0).widget()
            w.setParent(None)  # off the row now: deleteLater alone leaves it painted until the event loop runs
            w.deleteLater()
        half = (len(kvs) + 1) // 2  # two columns, read down then across
        for i, (k, val) in enumerate(kvs):
            row, col = i % half, 3 * (i // half)
            value = tabular(L(val, 'metaw', wrap=True))
            value.setTextFormat(Qt.PlainText)
            self.facts.addWidget(L(k, 'meta'), row, col, Qt.AlignTop)
            self.facts.addWidget(value, row, col + 1, Qt.AlignTop)


class DevicesScreen(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.rigd, self.settings = win, win.rigd, win.settings
        self.tiles, self.zed_tiles, self.scan, self.scanning, self.manual = {}, {}, None, False, False
        self.scanned = _Scanned(self)
        self.scanned.done.connect(self.on_scan)
        self.grid = grid = QGridLayout()  # one column: the lidars, the cameras, the SBG
        grid.setSpacing(0)
        grid.setContentsMargins(0, 0, 0, 0)
        for i, (sid, name, role, mark) in enumerate((('hesai', 'Hesai Pandar40P', 'Main lidar', 'radar'),
                                                     ('livox', 'Livox Mid-360', 'Second lidar, with motion sensor', 'scan-line'))):
            self.tiles[sid] = t = SensorRow(name, role, mark)
            t.set_action('Settings', lambda sid=sid: self.configure(sid))
            grid.addWidget(t, i, 0)
        self.tiles['sbg'] = t = SensorRow('SBG Ellipse-D', 'GPS and motion', 'satellite')
        self.sbg_btn = btn('Apply && save to device')  # nothing to configure (rigd finds the port and baud)
        self.sbg_btn.clicked.connect(self.apply_sbg)
        t.more.insertWidget(0, self.sbg_btn)
        self.pin_btn = btn('Pin this device', tip='Gives this adapter the stable name /dev/lynx-sbg (by its USB serial number), '
                                                  'so nothing else is ever probed')
        self.pin_btn.clicked.connect(self.pin_sbg)
        t.buttons.insertWidget(0, self.pin_btn)
        self.pin_msg, self.pinning, self.pinned_serial = '', False, None
        self.sbg = win.sbg_save = getattr(win, 'sbg_save', None) or SbgSave(win.rigd)  # outlives a theme rebuild of this screen
        grid.addWidget(t, 2, 0)

        self.pending = L('', wrap=True, color=T['warn'])
        self.limited = L(LIMITED, 'muted', wrap=True)
        self.limited.hide()
        self.refresh = btn('Look for cameras again', icon_name='refresh-cw')
        self.refresh.clicked.connect(lambda: self.start_scan(manual=True))  # clicked(bool) must not land in list_sdk
        column = V(self.pending, grid, self.limited, H(self.refresh, None), None, spacing=14, margins=(0, 0, 0, 0))

        self.actions = ActionBar()
        self.sensors_btn = btn('Stop sensors', large=True)
        self.sensors_btn.clicked.connect(self.toggle_sensors)
        self.next_btn = btn('Continue to Sync', 'primary', large=True)
        self.next_btn.clicked.connect(lambda: self.win.go(3))
        self.actions.add(self.sensors_btn, self.next_btn)
        self.setLayout(V(page(column, 1600), self.actions, spacing=0, margins=(0, 0, 0, 0)))
        self.rigd.changed.connect(self.on_view)
        self.on_view(self.rigd.view())

    def showEvent(self, e):
        if self.scan is None:
            self.start_scan(list_sdk=not self.cameras_about_to_open())
        elif self.scan.get('skipped') and not self.cameras_in_use():
            self.start_scan()  # the list left out earlier can be read now
        super().showEvent(e)

    def cameras_about_to_open(self):
        """rigd runs or starts, or the autostart preview is about to open a camera: the automatic scan must not list the
        SDK's devices beside it (an open camera drops frames). "Look again" still does, under `zed_video_in_use`'s guard."""
        return (self.rigd.view()['state'] in ('starting', 'running', 'stopping')
                or self.settings.autostart_preview and any(c['enabled'] for c in self.settings.cameras))

    def cameras_in_use(self):
        """A preview or recording that runs cameras is up (or coming up, or going)."""
        return (self.rigd.view()['state'] in ('starting', 'running', 'stopping')
                and bool(run_cameras(self.settings.streams, self.settings.cameras)))

    def start_scan(self, list_sdk=True, manual=False):
        """Look for cameras on a worker thread (the SDK's device list takes 1-2 s)."""
        if self.scanning:
            return
        self.scanning, self.manual = True, manual
        self.refresh.setEnabled(False)
        self.refresh.setText('Looking…')
        self.on_view(self.rigd.view())
        threading.Thread(target=lambda: self.scanned.done.emit(scan_cameras(list_sdk)), daemon=True).start()

    def on_scan(self, result):
        self.scan, self.scanning = result, False
        self.refresh.setEnabled(True)
        self.refresh.setText('Look for cameras again')
        self.limited.setVisible(bool(self.manual and result.get('skipped')))
        self.on_view(self.rigd.view())

    def zed_layout(self, serials):
        """One row per camera between the lidars and the SBG; a single placeholder row when there is none."""
        keys = serials or [None]
        if list(self.zed_tiles) == keys:
            return
        for t in [*self.zed_tiles.values(), self.tiles['sbg']]:
            self.grid.removeWidget(t)
        for t in self.zed_tiles.values():
            t.setParent(None)
            t.deleteLater()
        self.zed_tiles = {}
        for row, serial in enumerate(keys, 2):
            role = 'Stereo camera' if serial is None else f'Stereo camera, serial {serial}'
            cb = None if serial is None else lambda s=serial: self.configure_zed(s)
            self.zed_tiles[serial] = t = SensorRow('ZED 2i', role, 'camera', cb)
            self.grid.addWidget(t, row, 0)
        self.grid.addWidget(self.tiles['sbg'], 2 + len(keys), 0)
        last = self.tiles['livox']
        for t in [*self.zed_tiles.values(), self.tiles['sbg']]:  # Tab follows the rows down
            QWidget.setTabOrder(last.details_b, t.action)
            last = t

    def on_view(self, v):
        raw = v['raw'] or {}
        live = self.win.stack.widget(0)
        now = time.time()
        run = v['state'] == 'running'
        late = run and elapsed(raw, now) > progress.GRACE_S
        hl = health(raw, live.grew, now) if run else {}
        hz = (live.last or {}).get('hz') or {} if run else {}
        lidars = {}
        for sid, key in (('hesai', 'hes'), ('livox', 'liv')):
            words, state, line = lidar_status(sid, v, self.settings, hl, late)
            lidars[sid] = words, state
            self.tiles[sid].set_rows(words, state == 'ok', tile_info(sid, v, self.settings)[2], state)
            self.tiles[sid].set_line(line or (frames_line(hz.get(key)) if words == 'Live' else ''))
        self.show_cameras(v)
        self.show_sbg(v, late)
        stale = v['pid'] is not None and v['pid'] == getattr(self.win, 'ips_pending_pid', None)
        self.pending.setText('New addresses apply when the sensors restart.' if stale else '')
        self.pending.setVisible(stale)
        self.show_bar(v, lidars, late)

    def show_cameras(self, v):
        serials = zed_serials(self.scan, v, self.settings)
        self.zed_layout(serials)
        looking = not self.scanning
        offers = False  # a row offers "Look again" itself
        for serial, t in self.zed_tiles.items():
            if serial is None:
                no_sdk = self.scan is not None and not self.scan['sdk']
                t.set_rows('Looking…' if self.scan is None else 'Not connected', False,
                           (('Connect to', 'A USB 3 port, with the supplied cable'), ('Then', 'Press Look again')))
                t.hint.setText(NO_SDK if no_sdk else '')
                t.hint.setVisible(no_sdk)
                t.set_action('Look again', lambda: self.start_scan(manual=True), 'outline', 'refresh-cw', looking)
                offers = True
                continue
            status, live, rows, notes = zed_tile_info(serial, self.scan, v, self.settings)
            t.set_rows(status, live, rows, STATE_OF.get(status, 'off' if status in ('Off', 'Not connected') else 'info'))
            st = (v['raw'].get('zed') or {}).get(str(serial)) if v['state'] == 'running' else None
            t.set_line(frames_line((st or {}).get('fps')) if live else 'Not running' if status == 'Connected' else '')
            t.set_notes(notes)
            settings = lambda s=serial: self.configure_zed(s)
            if status == 'Off':
                t.set_action('Turn on', lambda s=serial: self.turn_on(s), 'outline', enabled=not recording(self.rigd, v))
            elif status == 'Not set up':
                t.set_action('Set up', settings, 'outline')
            elif status == 'Not connected':
                t.set_action('Look again', lambda: self.start_scan(manual=True), 'outline', 'refresh-cw', looking)
                offers = True
            else:
                t.set_action('Settings', settings)
            t.settings_b.setVisible(t.action.text() not in ('Settings', 'Set up'))
        self.refresh.setVisible(not offers)

    def show_sbg(self, v, late):
        t, sb = self.tiles['sbg'], self.sbg
        run = v['state'] == 'running'
        st = v['raw'].get('sbg') if run else None
        seen = progress.sbg_seen(self.win, v)
        connected = bool(st and st.get('connected'))
        line = ''
        if connected:
            words, state = ('Live', 'ok') if (st.get('rates') or {}).get('IMU_SHORT') else ('Connected', 'info')
        elif run and 'sbg' not in self.settings.streams:
            words, state = 'Off', 'off'
        else:  # optional: calm unless it was lost, or its port is there and it stays silent
            warn = run and (seen or late and sbg_detected(v['raw']))
            words, state = 'Not connected', 'warn' if warn else 'off'
            line = 'It was connected earlier in this run' if run and seen else ''
        t.set_rows(words, state == 'ok', tile_info('sbg', v, self.settings)[2], state)
        t.set_line(line)
        notes = sbg_rows(st)[1]
        if self.pinned_serial:  # pinned just now: rigd uses the stable name from its next start
            notes = [n for n in notes if n != NOT_PINNED]
        messages = [m for m in (sb.msg, self.pin_msg) if m]
        t.set_notes(notes + messages, warn=bool(notes) or any('failed' in m for m in messages))
        self.pin_btn.setVisible(sbg_pin_target(st) is not None and not self.pinned_serial)
        self.pin_btn.setEnabled(not self.pinning)
        rec = recording(self.rigd, v)
        self.sbg_btn.setEnabled(sb.job is None and not rec)
        self.sbg_btn.setText('Saving…' if sb.job else 'Apply && save to device')
        t.hint.setText('Saving to the device is off while recording: it restarts the SBG.' if rec else '')
        t.hint.setVisible(rec)

    def show_bar(self, v, lidars, late):
        """The bar's two lines and the Stop / Start sensors button (the Live screen's own preview toggle)."""
        state, rec = v['state'], recording(self.rigd, v)
        names = {'hesai': 'Hesai', 'livox': 'Livox'}
        chosen = [k for k in names if any(stream in self.settings.streams for stream, _ in progress.LIDAR_FIELDS[k])]
        down = [k for k in chosen if lidars[k][0] != 'Live']
        sub = ''
        if rec:
            title, sub = 'Recording', 'The sensors can\'t be stopped here while recording. Stop it on the Record screen.'
        elif state == 'idle':
            title, sub = 'The sensors are stopped', 'Start them to see what is connected.'
        elif state == 'failed':
            title = 'The sensors stopped' if getattr(self.win, 'sensors_ran', False) else 'The sensors failed to start'
            sub = ' '.join(x if x.endswith('.') else f'{x}.' for x in trouble_of(self.win, v['message']) if x)
        elif state != 'running':
            title = 'Starting sensors…' if state == 'starting' else 'Stopping sensors…'
        elif not chosen:
            title, sub = 'No lidar is selected', 'Tick one under Options, What to record, on the Record screen.'
        elif not down:
            title = 'Both lidars are live' if len(chosen) == 2 else f'The {names[chosen[0]]} is live'
            sub = 'Cameras and GPS are optional. You can record without them.'
        elif late or any(lidars[k][1] == 'warn' for k in down):
            title = f'No data from the {names[down[0]]}' if len(down) == 1 else 'No data from the lidars'
            sub = 'Check power and cable, and the address in its Settings.'
        else:
            title = 'Waiting for the lidars…'
        if state == 'running' and v.get('message'):
            sub = ' '.join(x for x in trouble(v['message']) if x)
        self.actions.set_text(title, sub)
        self.sensors_btn.setText('Stop sensors' if v['mode'] else 'Start sensors')
        self.sensors_btn.setEnabled(not rec and state not in ('starting', 'stopping'))
        self.sensors_btn.setToolTip('Off while recording' if rec else '')

    def toggle_sensors(self):
        if not recording(self.rigd):  # the Live screen hides its button then: nothing here may stop a recording
            self.win.stack.widget(0).toggle_preview()

    def turn_on(self, serial):
        if recording(self.rigd):
            return
        cam = self.settings.camera(serial)
        self.save_zed(serial, cam['resolution'], cam['fps'], True)

    def confirm_sbg(self):
        return QMessageBox.question(self, 'Apply & save to SBG', SBG_APPLY) == QMessageBox.Yes

    def pin_sbg(self):
        """Pin the connected SBG's adapter to /dev/lynx-sbg (root helper, by USB serial number)."""
        v = self.rigd.view()
        target = sbg_pin_target(v['raw'].get('sbg') if v['state'] == 'running' else None)
        if target is None or self.pinning:
            return
        tty, serial = target
        self.pinning, self.pin_msg = True, 'Pinning…'
        helper.serial_pin('sbg', tty, lambda r: self.pinned(r, serial))
        self.on_view(v)

    def pinned(self, r, serial):
        self.pinning = False
        if r.get('ok'):
            self.pinned_serial = serial
            self.pin_msg = f'Pinned: {serial} is /dev/lynx-sbg, used from the next start of the sensors'
        else:
            self.pin_msg = 'Pin failed: ' + str(r.get('detail') or 'helper failed')
        try:
            self.on_view(self.rigd.view())
        except RuntimeError:  # the screen was rebuilt (theme change) while the helper ran
            pass

    def apply_sbg(self):
        if self.sbg.job is None and not recording(self.rigd) and self.confirm_sbg() and not recording(self.rigd):
            self.sbg.start()

    def configure(self, sid='hesai'):
        v = self.rigd.view()
        d = IpDialog(self, self.settings, v['mode'] == 'preview' and v['state'] == 'running' and not recording(self.rigd), sid)
        if d.exec() == QDialog.Accepted:
            self.save(d.values()[0], d.restart)

    def configure_zed(self, serial):
        d = ZedDialog(self, serial, self.settings.camera(serial))
        if d.exec() == QDialog.Accepted:
            self.save_zed(serial, *d.values())

    def save_zed(self, serial, resolution, fps, enabled):
        store_zed(self.settings, self.rigd, serial, resolution, fps, enabled)
        self.on_view(self.rigd.view())

    def save(self, ips, restart=False):
        """Store the addresses; with `restart`, bounce a running preview so they apply now."""
        s, v = self.settings, self.rigd.view()
        if ips != (s.hesai_ip, s.livox_ip, s.host_ip):
            s.hesai_ip, s.livox_ip, s.host_ip = ips
            self.win.ips_pending_pid = v['pid']
        if restart and v['mode'] == 'preview' and v['state'] == 'running' and not recording(self.rigd):  # it may have started
            self.rigd.restart_preview()
        self.on_view(self.rigd.view())
