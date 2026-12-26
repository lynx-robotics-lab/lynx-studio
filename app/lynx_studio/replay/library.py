"""Recording library: scans the recordings root in a worker, reading only each folder's `session.json`. The list on the
Review screen's right: name, date, length, size and the clock state in words."""
import json
import re
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QFileDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QToolButton, QWidget

from ..elements import STATES, btn
from ..icons import icon
from ..theme import T
from ..widgets import ElidedLabel, H, L, V, tabular
from .player import ptp_band, submit

STREAM_LABELS = {'hesai': 'Hesai', 'livox_points': 'Livox', 'livox_imu': 'IMU'}
SYNCED = ('ptp_synced', 'ptp_locked')
CLEAN_STOPS = ('user', 'duration', 'disk_full')  # rigd's own stops; disk_full is its free-space guard
STOPPED_EARLY = {'disk_full': 'the disk was full'}  # clean stops the user did not ask for: complete up to there, and said
WRITE_FAILED = ('write failed', 'setup failed')  # how rigd's notes begin when it could not write the recording
NB = '\u00a0'
# per `sync_badge` code: (state, what the code proves, in words). The sync states are each sensor's last, so nothing
# here claims more than how the recording ended; a sensor that reported nothing is not said to be out of sync.
WORDS = {'PTP': ('ok', 'Clocks matched at the end'), 'PTP (GAPS)': ('warn', 'Clocks matched part of the time'),
         'PARTIAL SYNC': ('warn', 'Only some sensors reported being in sync'),
         'NO SYNC': ('warn', 'No sensor reported being in sync'), 'UNFINISHED': ('warn', "Recording didn't finish"),
         'DAMAGED': ('warn', "Can't be read"), 'IMPORTED': ('info', 'Imported'), 'RECORDING': ('info', 'Recording now')}


def _utc(s):
    return datetime.fromisoformat(s.replace('Z', '+00:00')) if s else None


def friendly_name(name):
    """A recording's name for people, as Lynx Forge writes it: no leading time stamp, underscores as spaces."""
    return re.sub(r'^\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d_?', '', name).replace('_', ' ').strip() or name


def clock(seconds):
    """'0:07', '11:57', '1:05:00': a place in a recording."""
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m}:{s:02d}'


def length(seconds):
    """'11 min 57 s', '30 min', '20 s', '1 h 5 min', with no line break between a number and its unit."""
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    if h:
        return f'{h}{NB}h {m}{NB}min'
    return (f'{m}{NB}min {s}{NB}s' if s else f'{m}{NB}min') if m else f'{s}{NB}s'


def sync_badge(meta):
    """(text, colour token) from each sensor's final sync state. Never claims PTP it did not end with."""
    if meta.get('stop_reason') == 'import':
        return 'IMPORTED', 'fg3'
    if not meta.get('ended_utc'):
        return 'UNFINISHED', 'warn'
    # a sensor that recorded nothing (an SBG that was never plugged in) has no timestamps to be unsynced: it does not count
    finals = [(s.get('settings') or {}).get('final_status') or {} for s in meta.get('sensors') or []]
    states = [f.get('sync') or {} for f in finals if f.get('packets') != 0]
    ok = [isinstance(st, dict) and st.get('state') in SYNCED for st in states]
    if ok and all(ok):
        return 'PTP', 'ok'
    return ('PARTIAL SYNC' if any(ok) else 'NO SYNC'), 'warn'


def describe(folder, now=None):
    """Row data for a session folder. A missing, unreadable or malformed `session.json` gives a DAMAGED row named
    after the folder, so the operator sees the recording exists (opening it says why it fails)."""
    try:
        meta = json.loads((Path(folder) / 'session.json').read_text())
        return _describe(folder, meta, now)
    except (OSError, ValueError, TypeError, AttributeError):
        name = Path(folder).name
        return {'path': str(folder), 'name': friendly_name(name), 'date': 'Unknown', 'duration': 'Unknown',
                'size': 'Unknown', 'badge': ('DAMAGED', 'warn'), 'streams': [], 'sort': name}


def _describe(folder, meta, now):
    # UTC, like the folder names and the time on the Review screen: one clock for one recording
    start, end = _utc(meta.get('created_utc')), _utc(meta.get('ended_utc'))
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if start:
        start = start.astimezone(timezone.utc)
        day = {now.date(): 'Today', (now - timedelta(days=1)).date(): 'Yesterday'}.get(
            start.date(), f'{start.day} {start:%b %Y}')
        date = f"{day} {start:%H:%M} UTC"
    else:
        date = 'Unknown'
    streams = meta.get('streams') or {}
    size = sum(int(s.get('bytes') or 0) for s in streams.values() if isinstance(s, dict))
    size_s = f'{size / 1e9:.1f}{NB}GB' if size >= 1e9 else f'{size / 1e6:.0f}{NB}MB'
    badge = sync_badge(meta)
    if badge[0] == 'PTP' and lock_lost(folder):
        badge = ('PTP (GAPS)', 'warn')
    return {'path': str(folder), 'name': friendly_name(str(meta.get('name') or Path(folder).name)), 'date': date,
            'duration': length((end - start).total_seconds()) if start and end else 'Unknown', 'size': size_s,
            'badge': badge, 'streams': [v for k, v in STREAM_LABELS.items() if k in streams],
            'sort': meta.get('created_utc') or ''}


def lock_lost(folder):
    """Did the Hesai lock band (the timeline's, from `events.jsonl`) drop after it first held?"""
    ev = []
    try:
        with open(Path(folder) / 'events.jsonl') as f:
            for line in f:
                if '"ptp_status"' in line or '"sync_change"' in line:
                    try:
                        ev.append(json.loads(line))
                    except ValueError:  # a line cut short by a crash
                        pass
    except OSError:
        return False
    oks = [ok for _, _, ok in ptp_band([e for e in ev if isinstance(e, dict)], 1 << 63)[0]]
    return True in oks and False in oks[oks.index(True):]


def session_saved(session_dir, also=()):
    """session.json in `session_dir` proves the recording was written out: an end time, a clean stop reason (or one in
    `also`) and no failed write. rigd writes the end time also when the last flush failed (rig-rec's `finish`), so that
    alone says nothing."""
    try:
        meta = json.loads((Path(session_dir) / 'session.json').read_text())
        return bool(meta.get('ended_utc') and meta.get('stop_reason') in (*CLEAN_STOPS, *also)
                    and not str(meta.get('notes')).startswith(WRITE_FAILED))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def scan(root):
    """Rows for every session folder directly under `root`, newest first. Runs in a worker."""
    rows = [describe(d) for d in Path(root).iterdir() if (d / 'session.json').is_file()] if Path(root).is_dir() else []
    return sorted(rows, key=lambda r: r['sort'], reverse=True)


class Row(QWidget):
    """One recording in the list. `code`: its `sync_badge` code, or 'RECORDING'."""

    def __init__(self, r, code):
        super().__init__()
        self.key = r, code  # what it shows: an unchanged row is kept
        self.ring = False  # the list's keyboard cursor is here
        state, self.words = WORDS[code]
        self.name, self.meta = ElidedLabel('strong', Qt.ElideRight), tabular(ElidedLabel('meta', Qt.ElideRight))
        self.name.set_full(r['name'])
        facts = [x for x in (r['date'], r['duration'], r['size']) if x != 'Unknown']
        self.meta.set_full(', '.join(facts) or 'Date and length unknown')
        name, tok, _ = STATES[state]
        mark = QLabel()
        mark.setPixmap(icon(name, T[tok], 14).pixmap(14, 14))
        self.status = ElidedLabel('meta', Qt.ElideRight)
        self.status.setStyleSheet(f'color: {T[tok]};')
        self.status.set_full(self.words)
        line = H(mark, self.status, spacing=6)
        line.setStretch(1, 1)
        self.setLayout(V(self.name, self.meta, line, spacing=2, margins=(14, 10, 14, 10)))
        tip = [f"Folder: {Path(r['path']).name}", f"Recorded: {', '.join(r['streams']) or 'no lidar or IMU data'}"]
        self.setToolTip('\n'.join(tip))
        self.setAccessibleName(', '.join([r['name'], *facts, self.words]))

    def paintEvent(self, e):
        if self.ring:
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(T['acc_line']), 2))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 12, 12)
            p.end()


class Library(QWidget):
    """A search box, "Choose folder" and the recording list. Emits `openRequested(path)`."""
    openRequested = Signal(str)
    rootChanged = Signal(str)
    _scanned = Signal(object)

    def __init__(self, root):
        super().__init__()
        self.root, self.rows, self.current = root, [], None
        self.recording = None  # the folder rigd is recording into now
        self.ready = False  # the first scan has answered
        self.listed = None  # the folder whose recordings the list holds
        self.busy_lbl = L('', 'meta')
        self.busy_lbl.hide()
        self.choose = btn('Choose folder', 'quiet')
        self.choose.clicked.connect(self.pick_folder)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Search recordings')
        self.search.setAccessibleName('Search recordings')
        self.search.addAction(icon('search', T['fg3'], 16), QLineEdit.LeadingPosition)
        for b in self.search.findChildren(QToolButton):  # Qt's own icon button in the field
            b.setToolTip('Search')
            b.setAccessibleName('Search')
        self.search.textChanged.connect(self.filter)
        self.list = QListWidget()
        self.list.setFocusPolicy(Qt.TabFocus)
        self.list.setAccessibleName('Recordings')
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        # the highlight marks the open recording only: clicks and arrow keys don't move it (select() sets it)
        self.list.setSelectionMode(QListWidget.NoSelection)
        self.list.itemClicked.connect(self._clicked)
        self.list.currentItemChanged.connect(lambda *_: self._ring())
        self.list.installEventFilter(self)
        self.empty = L('', 'muted', wrap=True)
        self.empty.setAlignment(Qt.AlignTop)
        self.empty.hide()
        top = H(self.search, self.choose, spacing=4)
        top.setStretch(0, 1)
        lay = V(top, self.busy_lbl, self.list, self.empty, spacing=8, margins=(0, 0, 0, 0))
        lay.setStretch(2, 1)
        lay.addStretch(0)
        self.setLayout(lay)
        self._show_root()
        self._scanned.connect(self._on_scanned)
        self.rescan()

    def _show_root(self):
        self.choose.setToolTip(f'Listing {self.root}\nChoose another folder of recordings, or open one recording folder')

    def _clicked(self, it):
        if it.data(256) != self.current:  # the open recording: keep the operator's place
            self.openRequested.emit(it.data(256))

    def activate_current(self):
        """Enter on the focused list: open the row the keyboard cursor is on."""
        it = self.list.currentItem()
        if it is not None and not it.isHidden() and self.list.isEnabled():
            self._clicked(it)

    def eventFilter(self, obj, e):
        if obj is self.list and e.type() in (QEvent.FocusIn, QEvent.FocusOut):
            self._ring(e.type() == QEvent.FocusIn)
        return False

    def _ring(self, focus=None):
        focus = self.list.hasFocus() if focus is None else focus
        it = self.list.currentItem()
        if focus and (it is None or it.isHidden()):  # never on a row the search has taken away
            shown = [i for i in range(self.list.count()) if not self.list.item(i).isHidden()]
            if shown:
                self.list.setCurrentRow(self.marked() if self.marked() in shown else shown[0])
        for i in range(self.list.count()):
            w = self.list.itemWidget(self.list.item(i))
            if w is not None:
                w.ring = focus and i == self.list.currentRow()
                w.update()

    def rescan(self, root=None):
        if root and root != self.root:
            self.root = root
            self._show_root()
            self.rootChanged.emit(root)
        submit(QThreadPool.globalInstance(), self._scanned, self.root, scan, self.root)

    def _on_scanned(self, msg):
        root, rows = msg
        if root != self.root:
            return
        self.rows, self.ready = [] if isinstance(rows, Exception) else rows, True
        fresh, self.listed = root != self.listed, root
        self._fill(fresh)

    def set_recording(self, path):
        """The folder being recorded into (None: none): it is not an unfinished recording."""
        if path != self.recording:
            self.recording = path
            self._fill()

    def _fill(self, fresh=False):
        """Bring the list up to `rows`, building only the rows that are new or changed; the cursor stays on its
        recording. `fresh`: another folder's list, so the open recording is scrolled into view."""
        ls = self.list
        cursor = ls.currentItem() and ls.currentItem().data(256)  # 256: Qt.UserRole
        paths = {r['path'] for r in self.rows}
        for i in reversed(range(ls.count())):
            if ls.item(i).data(256) not in paths:
                ls.takeItem(i)
        for i, r in enumerate(self.rows):
            key = r, 'RECORDING' if r['path'] == self.recording else r['badge'][0]
            it = ls.item(i)
            if it is None or it.data(256) != r['path']:
                for j in range(i + 1, ls.count()):
                    if ls.item(j).data(256) == r['path']:  # it moved up
                        ls.takeItem(j)
                        break
                it = QListWidgetItem()
                it.setData(256, r['path'])
                ls.insertItem(i, it)
            w = ls.itemWidget(it)
            if w is None or w.key != key:
                w = Row(*key)
                it.setSizeHint(QSize(0, w.sizeHint().height()))
                ls.setItemWidget(it, w)
        for i, r in enumerate(self.rows):
            if r['path'] == cursor:
                ls.setCurrentRow(i)
        self.filter(self.search.text())
        self.select(self.current, scroll=fresh)
        self._ring()

    def filter(self, text):
        plain = lambda words: words.lower().replace('_', ' ')  # the list shows an underscore as a space
        query = plain(text.strip())
        for i, r in enumerate(self.rows):
            self.list.item(i).setHidden(bool(query) and not any(query in plain(x) for x in (r['name'], Path(r['path']).name)))
        none = all(self.list.item(i).isHidden() for i in range(self.list.count()))
        self.empty.setText('' if not none else 'Looking for recordings…' if not self.ready else
                           f'No recording matches \u201c{escape(text.strip(), quote=False)}\u201d.' if self.rows else
                           'No recordings found in this folder. Record one, or choose a folder that has some.')
        self.empty.setVisible(none)
        self.list.setVisible(not none)

    def select(self, path, scroll=True):
        """Mark `path` as the open recording (no signal)."""
        self.current = path
        self.list.clearSelection()  # an outside folder: nothing highlighted
        for i, r in enumerate(self.rows):
            if r['path'] == path:
                sm = self.list.selectionModel()  # item.setSelected() is a no-op under NoSelection
                sm.select(self.list.model().index(i, 0), sm.SelectionFlag.Select)
                if scroll:
                    self.list.scrollToItem(self.list.item(i))

    def marked(self):
        """Row index of the open recording, or -1."""
        return next((i for i in range(self.list.count()) if self.list.item(i).isSelected()), -1)

    def set_busy(self, busy):
        self.busy_lbl.setText('Opening…' if busy else '')
        self.busy_lbl.setVisible(busy)
        self.list.setEnabled(not busy)

    def pick_folder(self):
        """A session folder opens it; any other folder becomes the list's root for this run."""
        d = QFileDialog.getExistingDirectory(self, 'Open recording or folder', self.root)
        if d and (Path(d) / 'session.json').is_file():
            self.openRequested.emit(d)
        elif d:
            self.rescan(d)
