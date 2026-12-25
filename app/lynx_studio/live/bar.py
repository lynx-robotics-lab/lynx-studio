"""The Record screen's action bar: while recording it leads with a red dot and the elapsed time, and its lines hold the
size, the time left and the unsynced warning."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from ..elements import ActionBar
from ..icons import icon
from ..theme import T
from ..widgets import L, tabular


def _line(*widgets):
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    h.setSpacing(6)
    for x in widgets:
        h.addWidget(x)
    h.addStretch(1)
    w.hide()
    return w


def _warn_icon():
    lab = QLabel()
    lab.setPixmap(icon('alert', T['warn'], 15).pixmap(15, 15))
    return lab


class RecordBar(ActionBar):
    def __init__(self, unsynced_text):
        super().__init__()
        self.size, self.eta = tabular(L('', 'muted')), tabular(L('', 'muted'))
        self.low = _warn_icon()
        self.disk_line = _line(self.size, self.low, self.eta)
        self.sync_warn = L(unsynced_text, 'note', color=T['warn'])
        self.sync_warn.setWordWrap(True)
        self.sync_line = QWidget()
        h = QHBoxLayout(self.sync_line)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        h.addWidget(_warn_icon(), 0, Qt.AlignTop)
        h.addWidget(self.sync_warn, 1)
        texts = self.layout().itemAt(0).layout()  # ActionBar's (stretch, title, sub, stretch)
        for w in (self.disk_line, self.sync_line):
            texts.insertWidget(texts.count() - 1, w)
        self.dot = QLabel()
        self.dot.setPixmap(icon('circle-dot', T['rec'], 20, fill=T['rec']).pixmap(20, 20))
        self.elapsed = tabular(L('00:00', 'numL'))
        for i, w in enumerate((self.dot, self.elapsed)):
            self.layout().insertWidget(i, w)
        self.layout().setSpacing(16)
        self.set_disk('', '', False)
        self.set_recording(False)

    def set_recording(self, on):
        self.dot.setVisible(on)
        self.elapsed.setVisible(on)
        self.disk_line.setVisible(on)

    def set_disk(self, size, eta, low):
        self.size.setText(size)
        self.eta.setText(eta)
        self.eta.setStyleSheet(f"color: {T['warn']};" if low else '')
        self.low.setVisible(low)
