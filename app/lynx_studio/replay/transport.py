"""The row under the timeline: first / previous / Play / next / last, the time, then step mode, speed and calibration.

On a narrow window (a 1366 px laptop) the frame and UTC line, then the drop-downs, go to a second row instead of
widening the window."""
from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QButtonGroup, QPushButton, QWidget

from ..elements import btn, set_icon
from ..icons import icon
from ..theme import T
from ..widgets import H, L, V, popup_menu, tabular
from .player import SPEEDS


def _speed(s):
    return f'{s:g}×'


def _dim(b, name, size, fill=None):
    """Give `b` an fg4 icon when disabled (Qt's own disabled tint lightens it on Black)."""
    ic = b.icon()
    ic.addPixmap(icon(name, T['fg4'], size, fill=fill and T['fg4']).pixmap(QSize(size, size), 2.0), QIcon.Disabled)
    b.setIcon(ic)


class Choice(QPushButton):
    """A drop-down button: one of `names`, shown as `text(name)`. `group` holds a (hidden) button per name, so it reads
    and is driven like the segmented controls."""

    def __init__(self, names, checked, text, tip):
        super().__init__()
        self.names, self.text_of = names, text
        self.group = QButtonGroup(self)
        for i, n in enumerate(names):
            b = QPushButton(n, self)
            b.setObjectName('mt')
            b.hide()
            b.setCheckable(True)
            b.setChecked(i == checked)
            self.group.addButton(b, i)
        self.group.idToggled.connect(lambda i, on: on and self._label())
        self.setObjectName('outline')
        self.setToolTip(tip)
        self.setFocusPolicy(Qt.TabFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setLayoutDirection(Qt.RightToLeft)  # the chevron after the words
        set_icon(self, 'chevron-down', T['fg3'], 15)
        self.setStyleSheet('QPushButton { padding: 0 10px; } QPushButton:focus { padding: 0 9px; }')
        self.clicked.connect(self.menu_)
        self._label()

    def _label(self):
        self.setText(self.text_of(self.names[self.group.checkedId()]))
        self.setAccessibleName(f'{self.toolTip()}: {self.names[self.group.checkedId()]}')

    def build_menu(self):
        m = popup_menu(self)
        for i, n in enumerate(self.names):
            a = m.addAction(n)
            a.setCheckable(True)
            a.setChecked(i == self.group.checkedId())
            a.triggered.connect(lambda _=False, i=i: self.group.button(i).click())
        return m

    def menu_(self):
        m = self.build_menu()
        m.exec(self.mapToGlobal(self.rect().topLeft()) - QPoint(0, m.sizeHint().height() + 4))  # the row is low: upwards
        m.deleteLater()


class Transport(QWidget):
    def __init__(self, step=0, speed=3, cal=0):
        super().__init__()
        self.first, self.prev = btn('', icon_name='skip-back', tip='First frame (Home)'), btn('', icon_name='step-back', tip='Previous frame (Left)')
        self.next, self.last = btn('', icon_name='step-forward', tip='Next frame (Right)'), btn('', icon_name='skip-forward', tip='Last frame (End)')
        for b, name in ((self.first, 'skip-back'), (self.prev, 'step-back'), (self.next, 'step-forward'),
                        (self.last, 'skip-forward')):
            _dim(b, name, 17)
            b.setFixedWidth(40)
            b.setStyleSheet('QPushButton { padding: 0; }')
        for b in (self.prev, self.next):
            b.setProperty('repeats', True)  # stepping by quick clicks is meant (`elements.guard`)
        self.play = btn('Play', 'primary')
        self.play.setMinimumWidth(104)
        self.set_playing(False)
        self.time = tabular(L(''))
        self.time.setMinimumWidth(self.time.fontMetrics().horizontalAdvance('00:00 of 00:00') + 8)
        self.info = tabular(L('', 'meta'))
        self.step = Choice(['Both lidars', 'Hesai', 'Livox'], step, lambda n: f'Step: {n}', 'What one step moves by')
        self.speed = Choice([_speed(s) for s in SPEEDS], speed, lambda n: f'Speed: {n}', 'Playback speed')
        self.cal = Choice(['As recorded', 'Latest'], cal, str,
                          'Calibration that places the Livox on the Hesai')
        for c, widest in ((self.step, 'Step: Both lidars'), (self.speed, 'Speed: 0.25×'), (self.cal, 'As recorded')):
            c.setMinimumWidth(c.fontMetrics().horizontalAdvance(widest) + 46)  # never moves when the choice does
        self.choices = QWidget()
        self.choices.setLayout(H(self.step, self.speed, self.cal, spacing=8, margins=(0, 0, 0, 0)))
        buttons = QWidget()
        buttons.setLayout(H(self.first, self.prev, self.play, self.next, self.last, spacing=8, margins=(0, 0, 0, 0)))
        self.row1 = H(buttons, self.time, self.info, None, self.choices, spacing=16)
        self.row2 = H(None, spacing=16, margins=(0, 0, 0, 0))  # what does not fit beside the buttons
        self.setLayout(V(self.row1, self.row2, spacing=4, margins=(14, 8, 20, 8)))
        self._lead = buttons.sizeHint().width() + 16 + self.time.minimumWidth() + 34  # what always stays in row 1
        self.setMinimumWidth(max(self._lead, self.choices.sizeHint().width() + 34))

    def set_position(self, at, total):
        """'6:49 of 11:57' ('' with nothing open)."""
        self.time.setText(at and f"<b>{at}</b> <span style='color:{T['fg3']}'>of {total}</span>")

    def set_info(self, text):
        """The frame number and UTC time."""
        self.info.setText(text)
        self.place_info()

    def place_info(self):
        """Beside the time when there is room, else in a second row: the frame line first, then the drop-downs."""
        choices, info = 16 + self.choices.sizeHint().width(), 16 + self.info.sizeHint().width()
        down = self.width() < self._lead + choices
        low = self.width() < self._lead + info + (0 if down else choices)
        self._put(self.info, self.row2 if low else self.row1, 0 if low else 2)
        self._put(self.choices, self.row2 if down else self.row1, -1)

    def _put(self, w, row, at):
        other = self.row1 if row is self.row2 else self.row2
        if row.indexOf(w) < 0:
            other.removeWidget(w)
            row.insertWidget(row.count() if at < 0 else at, w)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.place_info()

    def set_playing(self, on):
        name = 'pause' if on else 'play'
        set_icon(self.play, name, T['on_acc'], 16)
        ic = self.play.icon()
        ic.addPixmap(ic.pixmap(self.play.iconSize(), 2.0), QIcon.Disabled)  # the disabled button is filled: same ink
        self.play.setIcon(ic)
        self.play.setText('Pause' if on else 'Play')
        self.play.setToolTip(f"{'Pause' if on else 'Play'} (Space)")

    def set_active(self, on):
        """Frame buttons work only with a recording open."""
        for b in (self.first, self.prev, self.play, self.next, self.last):
            b.setEnabled(on)
