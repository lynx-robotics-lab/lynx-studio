"""The status card floating over the Record screen's view: what is arriving, in words, and a row per sensor."""
import time

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..elements import STATES
from ..icons import icon
from ..theme import T
from ..widgets import ElidedLabel, L, ibtn, polyline, tabular
from .quality import WINDOW_S


def mark(label, state):
    """Put `state`'s icon (check, triangle, cross, dot; none: nothing) on `label`."""
    name, tok, _ = STATES[state]
    label.setPixmap(icon(name, T[tok], 16).pixmap(16, 16) if name else icon('dot', T['chrome'], 16).pixmap(16, 16))


class Trace(QWidget):
    """The last minute of a rate the data quality panel already keeps: `pts` is its deque of (time, value)."""

    def __init__(self):
        super().__init__()
        self.pts = ()
        self.setFixedSize(76, 18)

    def paintEvent(self, _e):
        if len(self.pts) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        now, hi = time.monotonic(), max(1.0, max(v for _, v in self.pts) * 1.25)
        p.setPen(QPen(QColor(T['data']), 1.3))
        span = min(WINDOW_S, max(10.0, now - self.pts[0][0]))  # a run younger than a minute still fills the width
        polyline(p, [max(0.0, 1 - (now - t) / span) * (self.width() - 2) + 1 for t, _ in self.pts],
                 [self.height() - 2 - v / hi * (self.height() - 4) for _, v in self.pts])
        p.end()


class Row(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName('checkrow')
        self.setFixedHeight(34)
        self.state = None
        self.icon, self.name, self.trace = QLabel(), ElidedLabel(mode=Qt.ElideRight), Trace()
        self.value = tabular(L('', 'muted'))
        self.value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.value.setMinimumWidth(64)  # '200 Hz': a new figure does not move the trace
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(10)
        for w, stretch in ((self.icon, 0), (self.name, 1), (self.trace, 0), (self.value, 0)):
            h.addWidget(w, stretch)

    def set(self, state, name, value, pts):
        if state != self.state:
            self.state = state
            mark(self.icon, state)
        self.name.set_full(name)
        self.value.setText(value)
        ok = state == 'ok' and pts is not None  # a row that warns shows its words, never an old healthy line
        self.trace.pts = pts if ok else ()
        self.trace.setVisible(ok)
        self.trace.update()
        self.setAccessibleName(', '.join(x for x in (name, value, STATES[state][2]) if x))


class StatusCard(QFrame):
    """A headline with its icon; under it the rows, notes and a footer. The chevron folds it to the headline; `compact`
    (no room, or a viewer that has no room for it) does the same without forgetting what the user chose."""
    resized = Signal()
    WIDTH = 320

    def __init__(self):
        super().__init__()
        self.setObjectName('float')
        self.setFixedWidth(self.WIDTH)
        self.open, self.compact, self.state, self.rows, self.filled = True, False, None, {}, False
        self.icon, self.title = QLabel(), ElidedLabel('strong', Qt.ElideRight)
        self.fold = ibtn('chevron-up', 'Hide the details', 16, T['fg3'])
        self.fold.setAccessibleName('Show or hide the status details')
        self.fold.setIconSize(QSize(16, 16))
        self.fold.clicked.connect(lambda: self.set_open(not self.open))
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(self.icon)
        head.addWidget(self.title, 1)
        head.addWidget(self.fold)
        self.body = QWidget()
        self.rows_v = QVBoxLayout()
        self.rows_v.setSpacing(0)
        self.notes, self.foot = L('', 'note', wrap=True), tabular(L('', 'meta', wrap=True))
        b = QVBoxLayout(self.body)
        b.setContentsMargins(0, 0, 0, 0)
        b.setSpacing(6)
        b.addLayout(self.rows_v)
        b.addWidget(self.notes)
        b.addWidget(self.foot)
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 10, 12, 12)
        v.setSpacing(4)
        v.addLayout(head)
        v.addWidget(self.body)

    def set(self, state, title, rows=(), notes=(), foot=''):
        """rows: (key, state, name, value, trace points or None), in the order shown."""
        if state != self.state:
            self.state = state
            mark(self.icon, state)
        self.title.set_full(title)
        self.setAccessibleName(f'{title}, {STATES[state][2]}')
        keys = [r[0] for r in rows]
        if keys != [k for k, w in self.rows.items() if not w.isHidden()]:
            for w in self.rows.values():
                self.rows_v.removeWidget(w)
                w.hide()
            for k in keys:
                w = self.rows.setdefault(k, Row())
                self.rows_v.addWidget(w)
                w.show()
        for key, st, name, value, pts in rows:
            self.rows[key].set(st, name, value, pts)
        for lab, text in ((self.notes, '<br>'.join(notes)), (self.foot, foot)):
            lab.setText(text)
            lab.setVisible(bool(text))
        self.filled = bool(rows or notes or foot)
        self.fit()

    def set_open(self, on):
        self.open = on
        self.fold.setIcon(icon('chevron-up' if on else 'chevron-down', T['fg3'], 16))
        self.fold.setToolTip('Hide the details' if on else 'Show the details')
        self.fit()
        self.resized.emit()

    def set_compact(self, on):
        if on != self.compact:
            self.compact = on
            self.fit()

    def fit(self):
        self.fold.setVisible(not self.compact)
        self.body.setVisible(self.open and not self.compact and self.filled)
        before = self.height()
        lay = self.layout()
        lay.activate()
        self.resize(self.WIDTH, lay.totalHeightForWidth(self.WIDTH) if lay.hasHeightForWidth() else lay.totalSizeHint().height())
        if self.height() != before:
            self.resized.emit()

    def full_height(self):
        """What it needs unfolded."""
        return 58 + (self.body.layout().totalSizeHint().height() if self.filled else 0)
