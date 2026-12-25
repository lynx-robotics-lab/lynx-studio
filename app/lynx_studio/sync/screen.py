"""Sync screen: the overall result in words with its one fix, the Hesai offset trace, the master clock, and every check
(lidar clocks, frame skew from the live tap, system checks) as rows that open to their reason, command and Fix.

Numbers come from rigd's status (Hesai offset, sync states, `rcvbuf_actual`) or from frames the live tap already
delivers (frame skew); there is no second tap. The checks run in a worker with short timeouts (the lidars may be off).
An answer older than `progress.STALE_PROBE_S` is not shown as current. Nothing here may disturb a recording: the fixes
are off while one runs.
"""
import threading
import time
from collections import deque
from datetime import datetime, timezone

import numpy as np
from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from .. import progress, system_checks
from ..elements import ActionBar, CheckRow, HeadLine, btn
from ..icons import icon
from ..live.screen import all_synced, hesai_sync, livox_sync
from ..replay.player import submit
from ..system import helper
from ..theme import T
from ..widgets import H, L, V, page, polyline, tabular, toggles

TRACE_S = 300  # the offset trace shows the last 5 minutes
SKEW_WINDOW_NS = 10_000_000_000
SKEW_MAX_NS = 50_000_000  # half a frame: a farther Livox frame is not the match (an unsynced Livox stamps boot time)
CHECK_EVERY_MS = 5000
REPROBE_S = 10  # hidden and not synced: probe this often anyway, for the Sync step tile
SPIN = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'
# a check's text starts with -> the row's name (system_checks words the text)
NAMES = (('Rig address', 'Network to the lidars'), ('PTP', 'Shared clock (PTP)'), ('Receive buffer', 'Receive buffer'),
         ('Tap send buffer', 'Preview buffer'), ('Hesai', 'Hesai reachable'), ('Livox', 'Livox reachable'),
         ('Serial latency', 'SBG cable delay'))
OFF_WHILE_RECORDING = 'Fixes are off while recording.'


def frame_skew_ns(hes, liv, window_ns=SKEW_WINDOW_NS, max_ns=SKEW_MAX_NS):
    """Median |Hesai frame start - nearest Livox frame start| over the Hesai frames of the last `window_ns`
    (sensor times in ns), ignoring pairs farther apart than `max_ns`. None when nothing matches."""
    if not len(hes) or not len(liv):
        return None
    h, l = np.asarray(hes, np.int64), np.sort(np.asarray(liv, np.int64))
    h = h[h >= h.max() - window_ns]
    i = np.clip(np.searchsorted(l, h), 1, len(l) - 1) if len(l) > 1 else np.zeros(len(h), int)
    near = np.minimum(np.abs(h - l[np.maximum(i - 1, 0)]), np.abs(h - l[i]))
    near = near[near <= max_ns]
    return float(np.median(near)) if len(near) else None


def timecode(now=None):
    return (now or datetime.now(timezone.utc)).strftime('%H:%M:%S.%f')[:-3]


def subtitle(ptp):
    """The master clock's state and, on a second line, its details; `ptp` is probe()['ptp'] or None before an answer."""
    if ptp is None:
        return 'Checking PTP…'
    if not ptp['running']:
        return 'PTP not running'
    if ptp.get('role') != 'master':  # never claim a role pmc did not report
        return f"ptp4l running (role unknown)\nptp4l on {ptp['nic']}"
    return (f"PTP grandmaster\nThis computer is the master, in UTC, ptp4l on {ptp['nic']}"
            + (', software timestamps' if ptp['software'] else ''))


def name_of(c):
    return next((name for start, name in NAMES if c.text.startswith(start)), c.text)


def value_of(c):
    """The short value at the right of a check's row, read from its text."""
    name, words = name_of(c), c.text.split()
    if name == 'Network to the lidars':
        return 'Connected' if c.ok else 'No address'
    if name == 'Shared clock (PTP)':
        return 'Running' if c.ok else 'Not running'
    if name in ('Receive buffer', 'Preview buffer'):
        return ' '.join(words[-2:]) if c.ok else 'Unknown' if 'unreadable' in words else 'Too small'
    if name.endswith('reachable'):
        return words[1] if c.ok else 'Not reachable'
    if name == 'SBG cable delay':
        return f'{words[2]}\u00a0ms'
    return 'Passed' if c.ok else 'Failed'


def verdict(raw, ptp, failing):
    """(state, headline, what it means for a recording). `raw`: rigd's status while it runs, else None; `ptp`: the last
    probe's, None when there is no current answer; `failing`: the current failing checks."""
    synced = raw is not None and all_synced(raw)
    if ptp is not None and not ptp['running']:
        return 'warn', "The shared clock (PTP) isn't running", (
            'The lidars are still locked, but their clocks will drift apart until it runs again.' if synced else
            "The lidars can still record, but their timestamps won't match each other.")
    if synced:
        if not failing:
            return 'ok', 'Clocks are in sync', 'The lidars share one clock, so their timestamps line up in a recording.'
        more = 'One other check needs' if len(failing) == 1 else f'{len(failing)} other checks need'
        return 'warn', 'Clocks are in sync', f"A recording's timestamps line up. {more} attention."
    if raw is not None and (raw.get('hesai') or raw.get('livox')):
        return 'warn', "The sensors' clocks aren't in sync", (
            "The lidars can still record, but their timestamps won't match each other, and the recording is marked unsynced.")
    if ptp is None:
        return 'none', 'Checking the clocks…', ''
    return ('warn' if failing else 'off'), 'No lidar clocks to check yet', (
        'Start the sensors on Connect to see whether their clocks are in sync.')


class Relay(QObject):
    """Carries probe answers to the GUI thread; kept in History, so it outlives any screen."""
    done = Signal(object)  # (the asking screen's token, probe result or exception)


class Threads:
    """`submit`'s pool: daemon threads, so closing or rebuilding the window never waits for a probe in flight."""

    @staticmethod
    def start(job):
        threading.Thread(target=job, daemon=True).start()


class History:
    """Kept on the window, so a theme rebuild keeps the trace and the skew window."""

    def __init__(self):
        self.relay = Relay()
        self.trace = deque()  # (monotonic s, Hesai offset in µs)
        self.hes, self.liv = deque(maxlen=200), deque(maxlen=200)  # frame start times, sensor ns (~20 s)
        self.res = None  # the last probe() result
        self.res_at = 0.0  # when it answered (monotonic s)
        self.fixing = set()  # Fix actions (helper args) running now
        self.fix_err = {}  # helper args -> why the last try failed
        self.pid = None  # the rigd run the frame times belong to


class OffsetTrace(QWidget):
    """The Hesai's offset to the master over the last 5 minutes, in microseconds; words while there is none."""
    EMPTY = 'No measurement yet. The Hesai reports its offset while the sensors run.'

    def __init__(self, trace):
        super().__init__()
        self.setMinimumHeight(180)
        self.setAccessibleName('Hesai clock offset over the last 5 minutes')
        self.trace = trace

    def points(self):
        now = time.monotonic()
        return [(now - t, v) for t, v in self.trace if now - t <= TRACE_S]

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T['chrome']))
        p.drawRoundedRect(QRectF(self.rect()), 14, 14)
        font = self.font()
        font.setPixelSize(13)
        p.setFont(font)
        W, Hh, left, right = self.width(), self.height() - 22, 64, self.width() - 16
        pts = self.points()
        if not pts:
            p.setPen(QColor(T['fg3']))
            p.drawText(QRectF(self.rect()).adjusted(16, 8, -16, -8), Qt.AlignCenter | Qt.TextWordWrap, self.EMPTY)
            p.end()
            return
        top = max(2, int(np.ceil(max(abs(v) for _, v in pts))))  # grid at -top, 0, +top (µs)
        y_of = lambda v: Hh / 2 - v * (Hh - 30) / (2.2 * top)
        for v in (top, 0, -top):
            y = y_of(v)
            p.setPen(QPen(QColor(T['line']), 1))
            p.drawLine(left, int(y), right, int(y))
            p.setPen(QColor(T['fg3']))
            p.drawText(QRectF(8, y - 9, left - 16, 18), Qt.AlignRight | Qt.AlignVCenter, f'{v:+d}\u00a0µs' if v else '0')
        times = QRectF(left, self.height() - 24, right - left, 18)
        p.drawText(times, Qt.AlignLeft | Qt.AlignVCenter, '5 minutes ago')
        p.drawText(times, Qt.AlignRight | Qt.AlignVCenter, 'now')
        xs = left + (right - left) * (1 - np.array([age for age, _ in pts]) / TRACE_S)
        ys = y_of(np.array([v for _, v in pts]))
        p.setPen(QPen(QColor(T['data']), 1.75))
        if len(pts) > 1:
            polyline(p, xs, ys)
        else:
            p.drawPoint(int(xs[0]), int(ys[0]))
        p.end()


class Head(CheckRow):
    """A check row that opens and closes what is under it: click, or Enter / Space when focused."""

    def __init__(self, state, label, value, toggle):
        super().__init__(state, label, value)
        self.toggle = toggle
        self.chevron = QLabel()
        self.chevron.setFixedSize(16, 16)
        self.layout().addWidget(self.chevron)
        self.setFocusPolicy(Qt.TabFocus)
        self.setCursor(Qt.PointingHandCursor)

    def show_open(self, on):
        self.chevron.setPixmap(icon('chevron-up' if on else 'chevron-down', T['fg3'], 16).pixmap(16, 16))

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.toggle()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.toggle()
        else:
            super().keyPressEvent(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.hasFocus():
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(T['acc_line']), 2))
            p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)
            p.end()


class SyncScreen(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.rigd, self.tap, self.settings = win, win.rigd, win.tap, win.settings
        if not hasattr(win, 'sync_hist'):
            win.sync_hist = History()
        self.hist = win.sync_hist
        self.busy, self.again, self.token = False, False, object()
        self.hist.token = self.token  # the newest screen's: an older one, not yet deleted, takes no more answers
        self.hist.relay.done.connect(self.on_probed)  # Qt drops the connection with the screen

        self.open, self.shown, self.target, self.show_cmd, self.v = set(), None, None, False, self.rigd.view()
        self.role_answered = False  # the root helper has answered this screen: it may be asked

        self.head = HeadLine()
        self.what = L('', 'muted', wrap=True)  # the check the big button is about
        self.fix_btn = btn('Fix it', 'primary', 'wrench', large=True)
        self.fix_btn.clicked.connect(lambda: self.fix(self.target))
        self.show_btn = btn('Show the command', 'primary', large=True)  # the main button when the app cannot fix it
        self.cmd_btn = btn('Show the command', 'quiet', large=True)
        for b in (self.show_btn, self.cmd_btn):
            b.clicked.connect(self.toggle_command)
        self.copy_btn = btn('Copy command', large=True)
        self.copy_btn.clicked.connect(lambda: QApplication.clipboard().setText(self.target.cmd))
        self.cmd_box = QFrame()
        self.cmd_box.setObjectName('notebox')
        self.cmd_l = L('', 'cmd', wrap=True)
        self.cmd_l.setTextFormat(Qt.PlainText)
        self.cmd_l.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        QVBoxLayout(self.cmd_box).addWidget(self.cmd_l)
        self.fail = L('', wrap=True, color=T['warn'])

        self.trace = OffsetTrace(self.hist.trace)
        # the master clock: this computer (GPS time is for a later version), its PTP state and its time now
        self.sub, self.sub_detail = L('', 'strong', wrap=True), L('', 'muted', wrap=True)
        self.clock = tabular(L('', 'muted'))
        master = toggles(['This computer', 'GPS with PPS'], 0, disabled=(1,))
        master.group.button(1).setToolTip('Not available in this version')

        left = V(self.head, self.what, H(self.fix_btn, self.show_btn, self.cmd_btn, self.copy_btn, None, spacing=12),
                 self.cmd_box, self.fail, spacing=12, margins=(0, 0, 0, 0))
        left.addSpacing(16)
        for w in (L("How far the Hesai's clock is from this computer's", 'h'),
                  L('Offset in microseconds (µs), last 5 minutes', 'muted', wrap=True), self.trace):
            left.addWidget(w)
        left.addSpacing(16)
        left.addWidget(L('Master clock', 'h'))
        left.addWidget(master)
        left.addWidget(L('GPS with PPS is not available in this version.', 'meta', wrap=True))
        left.addWidget(self.sub)
        left.addWidget(self.sub_detail)
        left.addLayout(H(L('Time now (UTC)', 'muted'), self.clock, None))
        left.addStretch(1)

        self.hes_row, self.liv_row = CheckRow('none', 'Hesai clock'), CheckRow('none', 'Livox clock')
        self.skew_row, self.gps_row = CheckRow('none', 'Frame timing difference'), CheckRow('off', 'GPS time', 'Not installed')
        self.h_val, self.h_cap = self.hes_row.value_l, self.hes_row.sub_l
        self.l_val, self.l_cap = self.liv_row.value_l, self.liv_row.sub_l
        self.s_val, self.s_cap = self.skew_row.value_l, self.skew_row.sub_l
        self.checks = V(spacing=0, margins=(0, 0, 0, 0))
        self.side = QWidget()
        self.side.setLayout(V(L('Checks', 'h'), self.checks, None, margins=(0, 0, 0, 0)))
        self.side.setFixedWidth(460)

        self.actions = ActionBar()
        self.record_btn = btn('Record without sync', 'quiet', large=True,
                              tip='Go to the Record screen. Nothing is started.')
        self.record_btn.clicked.connect(lambda: self.win.go(0))
        self.next_btn = btn('Continue to Calibrate', 'primary', large=True)
        self.next_btn.clicked.connect(lambda: self.win.go(2))
        self.actions.add(self.record_btn, self.next_btn)
        body = H(left, self.side, spacing=48, margins=(0, 12, 0, 0))
        body.setStretch(0, 1)
        self.setLayout(V(page(body, 1400), self.actions, spacing=0, margins=(0, 0, 0, 0)))

        self.rigd.changed.connect(self.on_view)
        self.tap.frame.connect(self.on_frame)
        self.sec = QTimer(self, interval=1000, timeout=self.sample)
        self.sec.start()
        self.fast = QTimer(self, interval=100, timeout=self.tick)
        self.fast.start()
        self.slow = QTimer(self, interval=CHECK_EVERY_MS, timeout=self.refresh)
        self.slow.start()
        self.show_result(self.hist.res)
        self.on_view(self.v)
        self.tick()
        self.refresh()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.side.setFixedWidth(380 if self.width() < 1400 else 460)

    # ---------------------------------------------------------------- live data
    def on_view(self, v):
        self.v = v
        raw = v['raw'] if v['state'] == 'running' else {}
        if v['pid'] != self.hist.pid:  # another rigd run: its frame times are not comparable with the old ones
            self.hist.pid = v['pid']
            self.hist.hes.clear()
            self.hist.liv.clear()
        for row, key, stream in ((self.hes_row, 'hesai', ('hesai',)), (self.liv_row, 'livox', ('livox_points', 'livox_imu'))):
            st = raw.get(key)
            if not st:
                wanted = v['state'] == 'running' and set(stream) & set(self.settings.streams)
                row.set('warn' if wanted else 'off', 'Unknown', 'Sensor not running' if not wanted else 'Not heard from')
            elif key == 'hesai':
                text, off, locked = hesai_sync(st)
                offset = None if off is None else f'{off:+.2f}\u00a0µs'
                if locked:
                    row.set('ok', offset or 'In sync', 'Locked to the shared clock')
                else:  # an unlocked offset is no reassurance: the words lead, the number follows
                    words = 'Not synced' if text == 'UNSYNCED' else 'Unknown'
                    row.set('warn', words, f'Offset {offset}' if offset else 'Not locked to the shared clock')
            else:
                text, synced = livox_sync(st)
                row.set('ok' if synced else 'warn', {'SYNCED': 'Synced', 'UNSYNCED': 'Not synced'}.get(text, 'Unknown'),
                        'Locked to the shared clock' if synced else 'Not locked to the shared clock')
        self.update_skew()
        self.render()

    def on_frame(self, f):
        self.hist.hes.extend(f['starts']['hes'])
        self.hist.liv.extend(f['starts']['liv'])
        self.update_skew()

    def update_skew(self):
        v = self.v
        raw = v['raw']
        # an unsynced Livox stamps its own clock: a match modulo 100 ms would be an accident, so no number then
        synced = v['state'] == 'running' and hesai_sync(raw.get('hesai') or {})[2] and livox_sync(raw.get('livox') or {})[1]
        s = frame_skew_ns(self.hist.hes, self.hist.liv) if synced else None
        self.skew_row.set('off' if s is None else 'ok', 'Unknown' if s is None else f'{s / 1e6:.1f}\u00a0ms',
                          'Median of 10 s, Hesai to Livox' if s is not None else 'Needs sync' if not synced else 'No matching frames')

    def sample(self):
        """1 Hz: a point on the Hesai offset trace (nothing when rigd gives no offset)."""
        hs = self.rigd.view()['raw'].get('hesai')
        off = hesai_sync(hs)[1] if hs else None
        now = time.monotonic()
        if off is not None:
            self.hist.trace.append((now, off))
        while self.hist.trace and now - self.hist.trace[0][0] > TRACE_S:
            self.hist.trace.popleft()
        if self.isVisible():
            self.trace.update()
        self.render()  # an answer grows old

    def tick(self):
        self.spin = getattr(self, 'spin', 0) + 1
        text = f'{SPIN[self.spin % len(SPIN)]} Fixing…'
        for b in self.findChildren(QPushButton, 'fixing'):
            b.setText(text)
        if self.target and self.target.fix in self.hist.fixing:
            self.fix_btn.setText(text)
        if self.isVisible() or not self.clock.text():
            self.clock.setText(timecode())

    # ---------------------------------------------------------------- system checks (worker)
    def recording(self, v):
        """A recording is starting, running or stopping."""
        return v['mode'] == 'record' or (self.rigd.pending or ('',))[0] == 'record'

    def refresh(self, force=False):
        """Run the checks off the GUI thread (they may wait on a lidar that is off); one at a time. Hidden, only while
        the clocks are not synced and the last answer is REPROBE_S old, and never beside a recording (the probe asks the
        Hesai over HTTP)."""
        if self.isVisible():
            self.win.ptp.refresh_role(self.show_role)  # the role comes from the root helper (pmc needs root)
        v = self.rigd.view()
        if not self.isVisible() and self.recording(v):
            return
        due = (not (v['state'] == 'running' and all_synced(v['raw']))
               and time.monotonic() - self.hist.res_at >= REPROBE_S)
        if self.busy or not (force or self.isVisible() or self.hist.res is None or due):
            return
        self.busy = True
        submit(Threads, self.hist.relay.done, self.token, system_checks.probe, self.settings, v['raw'])

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()

    def on_probed(self, msg):
        if msg[0] is not self.token or self.token is not self.hist.token:  # for, or in, a screen that is gone
            return
        self.busy = False
        if not isinstance(msg[1], Exception):
            self.hist.res_at = time.monotonic()
            self.show_result(msg[1])
        if self.again:  # a Fix finished while this probe ran: its answer may predate the fix
            self.again = False
            self.refresh(force=True)

    @property
    def res(self):
        return self.hist.res

    def show_role(self):
        self.role_answered = True
        try:
            self.render()
        except RuntimeError:  # the screen was rebuilt (theme change) while the helper answered
            pass

    def set_sub(self, text):
        head, _, rest = text.partition('\n')
        self.sub.setText(head)
        self.sub_detail.setText(rest)
        self.sub_detail.setVisible(bool(rest))

    def subtitle_text(self, r):
        if helper.denied or (helper.installed() and not helper.in_group() and not self.role_answered):
            return helper.NO_AUTH
        return subtitle(self.ptp_info(r))

    def ptp_info(self, r):
        """probe()['ptp'] with the helper's role (when it reported MASTER or SLAVE) in place of pmc's."""
        ptp = r and r['ptp']
        role = helper.ROLES.get(self.win.ptp.role)
        return {**ptp, 'role': role} if ptp and role else ptp

    def show_result(self, r):
        self.hist.res = r
        self.render()

    def current(self):
        """The last probe's answer while it is current, else None."""
        return self.hist.res if time.monotonic() - self.hist.res_at <= progress.STALE_PROBE_S else None

    def toggle_command(self):
        self.show_cmd = not self.show_cmd
        self.render()

    def render(self):
        """The headline, its buttons, the check rows and the bar, from rigd's status and the current probe answer."""
        r, v = self.current(), self.v
        raw = v['raw'] if v['state'] == 'running' else None
        rec = self.recording(v)
        self.set_sub(self.subtitle_text(r))
        checks = r['checks'] if r else []
        failing = [c for c in checks if not c.ok]
        state, title, text = verdict(raw, self.ptp_info(r), failing)
        fixable = next((c for c in failing if c.fix and helper.installed()), None)
        self.target = fixable or next((c for c in failing if c.cmd), None)
        c, fixing = self.target, bool(fixable and fixable.fix in self.hist.fixing)
        clock = bool(c) and name_of(c) == 'Shared clock (PTP)'
        if clock and fixable and not rec:
            text += ' Press Fix it to start the clock on this computer.'
        self.head.set(state, title, text)
        what = [] if not c or clock and 'shared clock' in title else [f'First to fix: {c.text}.']  # the headline said it
        if c and rec and fixable:
            what.append(OFF_WHILE_RECORDING)
        elif c and c.fix and not fixable:
            what.append(f'{helper.NOT_INSTALLED}.')
        self.what.setText(' '.join(what))
        self.what.setVisible(bool(what))
        self.fix_btn.setVisible(bool(fixable))
        self.fix_btn.setEnabled(not rec and not fixing)
        if not fixing:
            self.fix_btn.setText('Fix it')
        self.show_btn.setVisible(bool(c) and not fixable)
        self.cmd_btn.setVisible(bool(fixable))
        self.copy_btn.setVisible(bool(c) and (self.show_cmd or not fixable))
        self.cmd_box.setVisible(bool(c) and self.show_cmd)
        self.cmd_l.setText(c.cmd if c else '')
        for b in (self.show_btn, self.cmd_btn):
            b.setText('Hide the command' if self.show_cmd else 'Show the command')
        err = self.hist.fix_err.get(fixable.fix) if fixable else None
        self.fail.setVisible(bool(err))
        self.fail.setText(f'Fix failed: {err}' if err else '')
        self.show_checks(r, rec)
        self.show_bar(raw, rec, failing, r)

    def show_bar(self, raw, rec, failing, r):
        synced = raw is not None and all_synced(raw)
        n = len(failing)
        if n:
            title = 'One thing to fix' if n == 1 else f'{n} things to fix'
        elif synced:
            title = 'Clocks are in sync'
        elif raw is not None and (raw.get('hesai') or raw.get('livox')):
            title = "Clocks aren't in sync"
        else:
            title = 'Checking…' if r is None else 'Waiting for the sensors'
        sub = 'Calibrate is next.' if synced else 'Continue opens once the running lidars are in sync.'
        if rec:
            sub = f'Recording. {OFF_WHILE_RECORDING}' if synced else f'Recording, not in sync. {OFF_WHILE_RECORDING}'
        self.actions.set_text(title, sub)
        self.record_btn.setVisible(not synced)
        self.next_btn.setEnabled(synced)

    def show_checks(self, r, rec):
        """The rows, rebuilt only when what they say changed (a rebuild would drop the keyboard focus)."""
        h = self.hist
        shown = (None if r is None else tuple(r['checks']), helper.installed(), frozenset(h.fixing), tuple(h.fix_err.items()), rec)
        if shown == self.shown:
            return
        self.shown = shown
        clocks = (self.hes_row, self.liv_row, self.skew_row)
        while self.checks.count():
            w = self.checks.takeAt(0).widget()
            if w not in (*clocks, self.gps_row):
                w.setParent(None)
                w.deleteLater()
        rows = [self.row(c, rec) for c in (r or {}).get('checks', ())]
        at = next((i + 1 for i, c in enumerate((r or {}).get('checks', ())) if name_of(c) == 'Shared clock (PTP)'), 0)
        if r is None:
            rows = [CheckRow('none', 'This computer and the network', 'Checking…')]
            at = 1
        rows[at:at] = clocks
        for w in (*rows, self.gps_row):
            self.checks.addWidget(w)
            w.show()

    def row(self, c, rec):
        """A check: name and value; opened, its reason, command, Copy and Fix."""
        name, body = name_of(c), QWidget()
        head = Head('ok' if c.ok else 'warn', name, value_of(c), lambda: self.toggle_row(name, head, body))
        why = L(c.text, 'muted', wrap=True)
        why.setTextFormat(Qt.PlainText)
        v = V(why, spacing=8, margins=(30, 8, 0, 10))
        if c.cmd:
            cmd = L(c.cmd, 'cmd', wrap=True)
            cmd.setTextFormat(Qt.PlainText)
            cmd.setTextInteractionFlags(Qt.TextSelectableByMouse)
            copy = btn('Copy')
            copy.setAccessibleName(f'Copy the command for {name}')
            copy.clicked.connect(lambda _=False, t=c.cmd: QApplication.clipboard().setText(t))
            buttons = [copy]
            if c.fix and helper.installed():
                fixing = c.fix in self.hist.fixing
                f = btn('Fixing…' if fixing else 'Fix', tip=OFF_WHILE_RECORDING if rec else '')
                f.setAccessibleName(f'Fix {name}')
                f.setEnabled(not fixing and not rec)
                if fixing:
                    f.setObjectName('fixing')
                else:
                    f.clicked.connect(lambda _=False, c=c: self.fix(c))
                buttons.insert(0, f)
            v.addWidget(cmd)
            v.addLayout(H(*buttons, None))
            if c.fix and not helper.installed():
                v.addWidget(L(helper.NOT_INSTALLED, 'meta', wrap=True))
            if self.hist.fix_err.get(c.fix):
                failed = L(f'Fix failed: {self.hist.fix_err[c.fix]}', 'meta', wrap=True, color=T['warn'])
                v.addWidget(failed)
        body.setLayout(v)
        on = name in self.open or bool(c.fix and (c.fix in self.hist.fixing or c.fix in self.hist.fix_err))
        head.show_open(on)
        body.setVisible(on)
        row = QWidget()
        row.setLayout(V(head, body, spacing=0, margins=(0, 0, 0, 0)))
        return row

    def toggle_row(self, name, head, body):
        on = body.isHidden()
        (self.open.add if on else self.open.discard)(name)
        head.show_open(on)
        body.setVisible(on)

    def fix(self, c):
        """Run the check's helper action; show a spinner meanwhile and re-run the checks when it is done."""
        h, win = self.hist, self.win
        if self.recording(self.rigd.view()) or c.fix in h.fixing:  # a fix may move the clock or the network under it
            return
        h.fixing.add(c.fix)
        h.fix_err.pop(c.fix, None)
        self.show_result(h.res)

        def done(r):
            h.fixing.discard(c.fix)
            if not r.get('ok'):
                h.fix_err[c.fix] = str(r.get('detail'))
            elif c.fix[:2] == ('ptp', 'start'):
                win.ptp.started = True  # we started it, so closing stops it
            elif c.fix[:2] == ('sysctl', 'wmem'):
                self.rigd.restart_preview()  # the tap socket asks for its buffer at start; a recording is left alone
            try:
                self.show_result(h.res)
                if self.busy:
                    self.again = True
                else:
                    self.refresh(force=True)
            except RuntimeError:  # the screen was rebuilt (theme change) meanwhile
                pass
        helper.run(c.fix, done)
