"""Sync screen: the overall result in words with its one fix, the Hesai offset trace, the master clock, and every check
(lidar clocks, frame skew from the live tap, system checks) as rows that open to their reason, command and Fix.

Numbers come from rigd's status (Hesai offset, sync states, `rcvbuf_actual`) or from frames the live tap already
delivers (frame skew); there is no second tap. The checks run in a worker with short timeouts (the lidars may be off).
An answer older than `progress.STALE_PROBE_S` is not shown as current, except that a shared clock known to be stopped
stays so while a recording runs, until a newer answer. Nothing here may disturb a recording: the fixes are off while one
runs.
"""
import threading
import time
from collections import deque
from datetime import datetime, timezone

import numpy as np
from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from .. import progress, system_checks
from ..devices.screen import recording
from ..elements import STATES, ActionBar, CheckRow, ClickRow, HeadLine, SidePane, btn, set_icon
from ..icons import icon
from ..live.screen import all_synced, hesai_sync, livox_sync, missing_lidars, ready, restyle
from ..replay.player import submit
from ..system import helper
from ..theme import T
from ..widgets import H, L, V, page, polyline, tabular, toggles

TRACE_S = 300  # the offset trace shows the last 5 minutes
SKEW_WINDOW_NS = 10_000_000_000
SKEW_MAX_NS = 50_000_000  # half a frame: a farther Livox frame is not the match (an unsynced Livox stamps boot time)
CHECK_EVERY_MS = 5000
REPROBE_S = 10  # hidden: look this often anyway, for the header and tiles (only for ptp4l when locked or recording)
GAP_S = 2.5  # the trace is not joined across a longer pause (it samples once a second)
SPIN = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'
# a check's text starts with -> the row's name (system_checks words the text)
NAMES = (('Rig address', 'Network to the lidars'), ('PTP', 'Shared clock (PTP)'), ('Receive buffer', 'Receive buffer'),
         ('Tap send buffer', 'Preview buffer'), ('Hesai', 'Hesai reachable'), ('Livox', 'Livox reachable'),
         ('Serial latency', 'SBG cable delay'))
OFF_WHILE_RECORDING = 'Fixes are off while recording.'
# a failing check: (the headline, what its fix button says, what it means)
PROBLEMS = {
    'Network to the lidars': ("This computer isn't on the lidar network", 'Fix the network address',
                              "The lidars can't send data here until this computer has their network address."),
    'Shared clock (PTP)': ("The shared clock (PTP) isn't running", 'Start the shared clock', ''),
    'Receive buffer': ('The receive buffer is too small', 'Raise the receive buffer', 'A recording can lose data until it is larger.'),
    'Preview buffer': ('The preview buffer is too small', 'Raise the preview buffer', 'The live view can drop data.'),
    'SBG cable delay': ("The SBG's cable adds delay", 'Shorten the SBG cable delay', 'Its data arrives late until this is changed.'),
    'Hesai reachable': ("The Hesai doesn't answer", '', 'Check its power, cable and address.'),
    'Livox reachable': ("The Livox doesn't answer", '', 'Check its power, cable and address.'),
}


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


def problem(c):
    """(headline, fix button, meaning) of a failing check."""
    name = name_of(c)
    if 'unreadable' in c.text:
        return f"The {name.lower()} limit can't be read", '', ''
    return PROBLEMS.get(name, (c.text, 'Fix it', ''))


def verdict(raw, ptp, failing, target=None, missing=(), error=''):
    """(state, headline, what it means for a recording, the row the headline is about: a check's name, a lidar's, or '').
    `raw`: rigd's status while it runs, else None; `ptp`: the last
    probe's, None when there is no current answer; `failing`: the current failing checks; `target`: the one the big button
    is about, which the headline names unless the clocks are in sync; `missing`: selected lidars not heard from; `error`:
    why the last probe failed."""
    down = ptp is not None and not ptp['running']
    heard = raw is not None and bool(raw.get('hesai') or raw.get('livox'))
    locked = raw is not None and all_synced(raw) and not missing
    drift = 'The lidars are still locked, but their clocks will drift apart until it runs again.'
    apart = "The lidars can still record, but their timestamps won't match each other."
    clock = 'Shared clock (PTP)'
    if locked and not down:
        if ptp is None:  # not a tick: the rest is not known (yet)
            return (('warn', 'The lidar clocks are locked', f'The other checks could not run: {error}', '') if error else
                    ('none', 'The lidar clocks are locked', 'The rest is still being checked.', ''))
        if not failing:
            return 'ok', 'Clocks are in sync', 'The lidars share one clock, so their timestamps line up in a recording.', ''
        c = target or failing[0]
        first = problem(c)[0]
        more = '' if len(failing) == 1 else f' {len(failing)} checks need attention.'
        return ('warn', 'Clocks are in sync', f"A recording's timestamps line up. {first[0].upper()}{first[1:]}.{more}",
                name_of(c))
    if target and name_of(target) != clock:
        title, _, text = problem(target)
        if down:
            text += " The shared clock (PTP) isn't running either."
        elif missing:
            text += f' Nothing heard from the {missing[0]} yet.'
        elif heard and not locked:
            text += " The sensors' clocks aren't in sync."
        return 'warn', title, text.strip(), name_of(target)
    if down:
        return 'warn', PROBLEMS[clock][0], drift if locked else apart, clock
    if missing and heard:
        return ('warn', f'Nothing heard from the {missing[0]} yet', "The clocks can't be compared until both lidars send data.",
                missing[0])
    if heard:
        which = 'Hesai' if raw.get('hesai') and not hesai_sync(raw['hesai'])[2] else 'Livox'
        return ('warn', "The sensors' clocks aren't in sync", f'{apart[:-1]}, and the recording is marked unsynced.', which)
    if ptp is None:
        return ('warn', "The checks couldn't run", error, '') if error else ('none', 'Checking the clocks…', '', '')
    return ('warn' if failing else 'off'), 'No lidar clocks to check yet', (
        'Start the sensors on Connect to see whether their clocks are in sync.'), ''


def local_ptp():
    """Is ptp4l running on this computer? No contact with the sensors."""
    return bool(system_checks.parse_pgrep(system_checks.sh(['pgrep', '-a', 'ptp4l'])))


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
        self.local = None  # (monotonic s, ptp4l running) of the last local check
        self.error = ''  # why the last probe failed
        self.fixing = set()  # Fix actions (helper args) running now
        self.fix_err = {}  # helper args -> why the last try failed
        self.later = None  # (rigd pid, words): a fix that waits for the sensors' next start
        self.pid = None  # the rigd run the frame times belong to
        self.beside = lambda: False  # a recording runs (the screen says how to tell)

    def ptp_down(self):
        """The newest answer about ptp4l, from a probe or the local check, says it is not running, and it is current or a
        recording runs: beside one, a fault that was seen is not forgotten for want of a newer look."""
        seen = [self.local] if self.local else []
        if self.res and self.res['ptp']:
            seen.append((self.res_at, self.res['ptp']['running']))
        if not seen:
            return False
        at, running = max(seen)
        return not running and (time.monotonic() - at <= progress.STALE_PROBE_S or self.beside())


class OffsetTrace(QWidget):
    """The Hesai's offset to the master over the last 5 minutes, in microseconds; words while there is none."""
    EMPTY = 'No measurement yet. The Hesai reports its offset while the sensors run.'

    def __init__(self, trace):
        super().__init__()
        self.setMinimumHeight(180)
        self.setAccessibleName('Hesai clock offset over the last 5 minutes')
        self.trace = trace
        self.down = False  # the shared clock is not running

    def points(self):
        now = time.monotonic()
        return [(now - t, v) for t, v in self.trace if now - t <= TRACE_S]

    def segments(self):
        """The points as runs of (age, µs) with no pause longer than GAP_S inside: nothing is drawn where nothing was measured."""
        runs = []
        for age, v in self.points():
            if not runs or runs[-1][-1][0] - age > GAP_S:
                runs.append([])
            runs[-1].append((age, v))
        return runs

    def stopped_at(self):
        """The age of the last measurement, when they ended and the clock is down; else None."""
        pts = self.points()
        return pts[-1][0] if self.down and pts and pts[-1][0] > GAP_S else None

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T['chrome']))
        p.drawRoundedRect(QRectF(self.rect()), 10, 10)
        font = self.font()
        font.setPixelSize(12)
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
        x_of = lambda ages: left + (right - left) * (1 - ages / TRACE_S)
        p.setPen(QPen(QColor(T['data']), 1.75))
        p.setBrush(QColor(T['data']))
        for run in self.segments():
            ages, values = np.array(run).T
            if len(run) > 1:
                polyline(p, x_of(ages), y_of(values))
            else:
                p.drawEllipse(QPointF(float(x_of(ages[0])), float(y_of(values[0]))), 1.5, 1.5)
        if (age := self.stopped_at()) is not None:
            x = int(x_of(age)) + 3
            p.setPen(QPen(QColor(T['warn']), 1.5, Qt.DashLine))
            p.drawLine(x, 8, x, Hh - 6)
            before = x + 112 > right  # no room after the line: the words go before it
            p.drawText(QRectF(x - 118 if before else x + 8, 4, 110, 18),
                       (Qt.AlignRight if before else Qt.AlignLeft) | Qt.AlignVCenter, 'Clock stopped')
        p.end()


class Head(ClickRow):
    """A check row that opens and closes what is under it."""

    def __init__(self, state, label, value):
        super().__init__(state, label, value)
        self.chevron = QLabel()
        self.chevron.setFixedSize(16, 16)
        self.layout().addWidget(self.chevron)

    def show_open(self, on):
        self.chevron.setPixmap(icon('chevron-up' if on else 'chevron-down', T['fg3'], 16).pixmap(16, 16))
        said = ', '.join((self.label, self.value_l.text(), STATES[self.state][2]))
        self.setAccessibleName(f"{said}. Opens details, now {'open' if on else 'closed'}")


class SyncScreen(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.rigd, self.tap, self.settings = win, win.rigd, win.tap, win.settings
        if not hasattr(win, 'sync_hist'):
            win.sync_hist = History()
        self.hist = win.sync_hist
        self.hist.beside = lambda rigd=self.rigd: recording(rigd)  # not the screen: History must not keep it alive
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
        # the master clock: this computer (GPS time is for a later version) and its time now
        self.sub, self.sub_detail = L('', 'strong', wrap=True), L('', 'muted', wrap=True)
        self.clock = tabular(L('', 'muted'))
        self.ptp_facts = QWidget(self)  # shown inside the Shared clock row's details
        self.ptp_facts.setLayout(V(self.sub, self.sub_detail, spacing=2, margins=(0, 0, 0, 0)))
        self.ptp_facts.hide()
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
        self.side.setFixedWidth(380)

        self.actions = ActionBar()
        self.record_btn = btn('Record without sync', 'quiet', large=True,
                              tip='Go to the Record screen. Nothing is started.')
        self.record_btn.clicked.connect(lambda: self.win.go(0))
        self.next_btn = btn('Continue to Calibrate', 'primary', large=True)
        self.next_btn.clicked.connect(lambda: self.win.go(2))
        self.actions.add(self.record_btn, self.next_btn)
        self.dock = SidePane(self.side, 'the checks', win.settings, 'sync')
        body = H(left, self.dock, spacing=20, margins=(0, 8, 0, 0))
        body.setStretch(0, 1)
        self.setLayout(V(page(body, 1600), self.actions, spacing=0, margins=(0, 0, 0, 0)))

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
        self.side.setFixedWidth(320 if self.width() < 1400 else 380)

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
        if self.hist.ptp_down():  # locked, but not for long: no tick
            for row in (self.hes_row, self.liv_row):
                if row.state == 'ok':
                    row.set('warn', row.value_l.text(), 'Locked, but the shared clock has stopped')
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
        self.on_view(self.v)  # an answer grows old
        if self.isVisible():
            self.trace.update()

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
    def refresh(self, force=False):
        """Run the checks off the GUI thread (they may wait on a lidar that is off); one at a time. Hidden: every
        REPROBE_S, all of them while the clocks are not locked, only whether ptp4l still runs while they are. Hidden beside
        a recording, always only the latter (the full probe asks the Hesai over HTTP)."""
        if self.isVisible():
            self.win.ptp.refresh_role(self.show_role)  # the role comes from the root helper (pmc needs root)
        v, h, now = self.rigd.view(), self.hist, time.monotonic()
        hidden = not (force or self.isVisible())
        if self.busy:
            return
        beside = not self.isVisible() and recording(self.rigd, v)
        locked = v['state'] == 'running' and all_synced(v['raw'])
        if hidden or beside:
            if now - max(h.res_at, h.local[0] if h.local else 0.0) < REPROBE_S:
                return
            if locked or beside:
                self.busy = True
                submit(Threads, h.relay.done, self.token, local_ptp)
                return
        self.busy = True
        submit(Threads, h.relay.done, self.token, system_checks.probe, self.settings, v['raw'])

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh()

    def on_probed(self, msg):
        if msg[0] is not self.token or self.token is not self.hist.token:  # for, or in, a screen that is gone
            return
        self.busy = False
        if isinstance(msg[1], bool):  # the local check
            self.hist.local = (time.monotonic(), msg[1])
            self.on_view(self.v)
        elif isinstance(msg[1], Exception):
            self.hist.error = f'{type(msg[1]).__name__}: {msg[1]}'
            self.on_view(self.v)
        else:
            self.hist.res_at, self.hist.error, self.hist.res = time.monotonic(), '', msg[1]
            self.on_view(self.v)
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
        self.sub.setVisible(head != 'PTP not running')  # the row's reason says it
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
        """The last probe's answer while it is current (and no later one failed), else None."""
        h = self.hist
        return h.res if not h.error and time.monotonic() - h.res_at <= progress.STALE_PROBE_S else None

    def toggle_command(self):
        self.show_cmd = not self.show_cmd
        self.render()

    def render(self):
        """The headline, its buttons, the check rows and the bar, from rigd's status and the current probe answer."""
        r, v, h = self.current(), self.v, self.hist
        raw = v['raw'] if v['state'] == 'running' else None
        rec, down = recording(self.rigd, v), h.ptp_down()
        self.set_sub(self.subtitle_text(r))
        ptp = self.ptp_info(r)
        if down:
            ptp = {**(ptp or {}), 'running': False}
        checks = r['checks'] if r else []
        failing = [c for c in checks if not c.ok]
        fixable = next((c for c in failing if c.fix and helper.installed()), None)
        c = self.target = fixable or next((c for c in failing if c.cmd), None)
        missing = missing_lidars(raw, self.settings.streams) if raw is not None else []
        locked = raw is not None and all_synced(raw) and ready(raw, self.settings.streams, False)
        state, title, text, subject = verdict(raw, ptp, failing, c, missing, h.error)
        self.head.set(state, title, text)
        what = [f'{c.text}.'] if c and name_of(c) != 'Shared clock (PTP)' else []
        if c and rec and fixable:
            what.append(OFF_WHILE_RECORDING)
        elif c and c.fix and not fixable:
            what.append(f'{helper.NOT_INSTALLED}.')
        if self.sub.text() == helper.NO_AUTH:
            what.append(helper.NO_AUTH)
        if h.later and h.later[0] == v['pid']:
            what.append(h.later[1])
        self.what.setText(' '.join(what))
        self.what.setVisible(bool(what))
        fixing = bool(fixable and fixable.fix in h.fixing)
        self.fix_btn.setVisible(bool(fixable))
        self.fix_btn.setEnabled(not rec and not fixing)
        if fixable and not fixing:
            self.fix_btn.setText(problem(fixable)[1] or 'Fix it')
        kind = 'outline' if locked and not down else 'primary'  # in sync, Continue is the main button
        for b in (self.fix_btn, self.show_btn):
            if b.objectName() != kind:
                restyle(b, kind)
                if b is self.fix_btn:
                    set_icon(b, 'wrench', T['on_acc' if kind == 'primary' else 'fg'], 19)
        self.show_btn.setVisible(bool(c) and not fixable)
        self.cmd_btn.setVisible(bool(fixable))
        self.copy_btn.setVisible(bool(c) and (self.show_cmd or not fixable))
        self.cmd_box.setVisible(bool(c) and self.show_cmd)
        self.cmd_l.setText(c.cmd if c else '')
        for b in (self.show_btn, self.cmd_btn):
            b.setText('Hide the command' if self.show_cmd else 'Show the command')
        err = h.fix_err.get(fixable.fix) if fixable else None
        self.fail.setVisible(bool(err))
        self.fail.setText(f'Fix failed: {err}' if err else '')
        self.trace.down = down
        self.show_checks(r, rec, down, subject)
        self.show_bar(raw, rec, locked, down, failing, r, missing)

    def show_bar(self, raw, rec, locked, down, failing, r, missing):
        synced, n = locked and not down, len(failing) or int(down)
        heard = bool(raw and (raw.get('hesai') or raw.get('livox')))
        if n:
            title = 'One thing to fix' if n == 1 else f'{n} things to fix'
        elif synced:
            title = 'Clocks are in sync' if r else 'Checking…'
        elif heard:
            title = "Clocks aren't in sync"
        else:
            title = 'Checking…' if r is None else 'Waiting for the sensors'
        silent = missing[0] if missing and raw and not n else ''  # not heard from: nothing to compare, not "out of sync"
        if silent:
            title = f'Waiting for the {silent}'
        if self.hist.error and not n and (synced or r is None and not heard):
            title = "The checks couldn't run"
        sub = ('Calibrate is next.' if synced else 'Continue opens once the shared clock runs again.' if down and locked
               else 'Continue opens once the running lidars are in sync.')
        if silent:
            sub = 'Continue opens once both lidars are heard from.'
        if rec:
            sub = f'Recording. {OFF_WHILE_RECORDING}' if synced else f'Recording, not in sync. {OFF_WHILE_RECORDING}'
        self.actions.set_text(title, sub)
        self.record_btn.setVisible(not synced)
        self.next_btn.setEnabled(synced)
        kind = 'outline' if self.target and not synced else 'primary'  # the fix above is then the one main button
        if self.next_btn.objectName() != kind:
            restyle(self.next_btn, kind)

    def show_checks(self, r, rec, down, subject):
        """Every check as a row: the one the headline is about, then the other failing ones, then the rest; rebuilt only when what they say changed (a rebuild would drop the
        keyboard focus)."""
        h = self.hist
        clocks = (self.hes_row, self.liv_row, self.skew_row)
        shown = (None if r is None else tuple(r['checks']), h.error, helper.installed(), frozenset(h.fixing),
                 tuple(h.fix_err.items()), rec, down, subject, tuple(w.state == 'warn' for w in clocks))
        if shown == self.shown:
            return
        self.shown = shown
        self.ptp_facts.setParent(self)
        self.ptp_facts.hide()
        while self.checks.count():
            w = self.checks.takeAt(0).widget()
            if w not in (*clocks, self.gps_row):
                w.setParent(None)
                w.deleteLater()
        clock = 'Shared clock (PTP)'
        if r is None:
            state, words = ('warn', 'Failed') if h.error else ('none', 'Checking…')
            rows = [('', state, CheckRow(state, 'This computer and the network', words, h.error))]
            if down:  # known from the local check alone
                rows.append((clock, 'warn', CheckRow('warn', clock, 'Not running')))
            at = len(rows)
        else:
            checks = [system_checks.Check(False, 'PTP not running', c.cmd, c.fix) if down and c.ok and name_of(c) == clock else c
                      for c in r['checks']]  # the local check is newer than the probe's answer
            rows = [(name_of(c), 'ok' if c.ok else 'warn', self.row(c, rec)) for c in checks]
            at = next((i + 1 for i, c in enumerate(checks) if name_of(c) == clock), 0)
        rows[at:at] = [(name, w.state, w) for name, w in zip(('Hesai', 'Livox', ''), clocks)]
        rows.append(('', 'off', self.gps_row))
        for *_, w in sorted(rows, key=lambda x: (not (subject and x[0] == subject), x[1] != 'warn')):  # stable
            self.checks.addWidget(w)
            w.show()

    def row(self, c, rec):
        """A check: name and value; opened, its reason, command, Copy and Fix."""
        name, body = name_of(c), QWidget()
        head = Head('ok' if c.ok else 'warn', name, value_of(c))
        head.clicked.connect(lambda: self.toggle_row(name, head, body))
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
        if name == 'Shared clock (PTP)':
            v.addWidget(self.ptp_facts)
            self.ptp_facts.show()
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
        if recording(self.rigd) or c.fix in h.fixing:  # a fix may move the clock or the network under it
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
            elif c.fix[:2] == ('sysctl', 'wmem'):  # the tap socket asks for its buffer at start
                if recording(self.rigd):  # Record was pressed while the fix ran: a restart would cancel it
                    h.later = (self.rigd.view()['pid'], 'The larger preview buffer applies the next time the sensors start.')
                else:
                    self.rigd.restart_preview()
            try:
                self.show_result(h.res)
                if self.busy:
                    self.again = True
                else:
                    self.refresh(force=True)
            except RuntimeError:  # the screen was rebuilt (theme change) meanwhile
                pass
        helper.run(c.fix, done)
