"""The "Steps" design's shared elements: buttons, the step bar, the action bar, check rows, notes, disclosure rows and
headlines. Lynx Studio uses the same file: import only theme, icons, fonts and widgets here.

States are 'ok', 'warn', 'bad', 'off' (not used), 'same' (unchanged), 'info' (just so) and 'none' (no icon); a status is always an icon plus words."""
from PySide6.QtCore import QEvent, QObject, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAccessible, QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAccessibleWidget, QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton,
                               QRadioButton, QSizePolicy, QToolTip, QVBoxLayout, QWidget)

from .fonts import SANS
from .icons import icon
from .theme import T
from .widgets import ElidedLabel, H, L, V, segments, tabular

__all__ = ['btn', 'guard', 'choice', 'StepBar', 'ActionBar', 'check_row', 'segments', 'note', 'disclosure', 'HeadLine',
           'SidePane', 'fold_side']

STATES = {'ok': ('check', 'ok', 'passed'), 'warn': ('alert', 'warn', 'needs attention'), 'bad': ('x', 'bad', 'failed'),
          'off': ('circle-dot', 'fg3', 'not used'), 'none': (None, 'fg3', ''),
          'info': ('circle-dot', 'fg3', ''), 'same': ('circle-dot', 'fg3', 'unchanged')}
STEP_WORDS = {'todo': 'not done', 'done': 'done', 'warn': 'needs attention', 'live': 'live'}


ICON_GAP = 5  # added to the style's own 4 px between a button's icon and its words


_KEYS = frozenset((QEvent.KeyPress, QEvent.KeyRelease))
_PRESSES = frozenset((QEvent.MouseButtonPress, QEvent.MouseButtonDblClick))


class _Guard(QObject):
    last, at, where = None, None, None  # the last click let through: its button, time and place
    swallowed = False  # the last press: then its release is too (a list takes a release alone for a click)

    def eventFilter(self, w, e):
        t = e.type()
        if t in _KEYS:
            return e.isAutoRepeat() and e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space)
        if t == QEvent.MouseMove:  # nor may a swallowed click drag: a list would pick the rows passed over
            return self.swallowed and bool(e.buttons() & Qt.LeftButton)
        if t not in _PRESSES and t != QEvent.MouseButtonRelease or e.button() != Qt.LeftButton:
            return False
        here = e.globalPosition().toPoint()
        if t == QEvent.MouseButtonRelease:
            if not self.swallowed and w.rect().contains(e.position().toPoint()):
                self.last, self.at, self.where = w, e.timestamp(), here
            return self.swallowed
        self.swallowed = (bool(e.timestamp()) and self.at is not None  # no time (0): nothing to tell by
                          and 0 <= e.timestamp() - self.at < QApplication.doubleClickInterval()
                          and (here - self.where).manhattanLength() <= QApplication.styleHints().startDragDistance()
                          and not (w.property('repeats') and w == self.last))
        if self.swallowed and w != self.last:  # a third click of the same gesture, over something new
            self.at = e.timestamp()
        return self.swallowed


_GUARD = _Guard()


def guard(button):
    """Keeps one gesture from acting twice: a second click in the same place within the double-click time is swallowed,
    whatever has appeared or moved there meanwhile (the next step's button, "Cancel" where "Start" was), and a held
    Enter or Space doesn't repeat. Use it on anything that is clicked to do something; `btn`, the action bar, the step
    tiles and the rows here already do. A button meant to be clicked quickly (previous, next, plus, minus) sets the
    property 'repeats': its own repeats then pass. Returns `button`."""
    button.installEventFilter(_GUARD)
    return button


def set_icon(b, name, ink, size, words=True):
    """Icon `name` on button `b`; with `words` beside it, the pixmap carries clear space on the side facing them (after
    the icon, or before it on a right-to-left button)."""
    gap = ICON_GAP if words else 0
    pm = QPixmap((size + gap) * 2, size * 2)
    pm.fill(Qt.transparent)
    src = icon(name, ink, size).pixmap(size * 2, size * 2)
    p = QPainter(pm)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawPixmap(QRect((gap if b.layoutDirection() == Qt.RightToLeft else 0) * 2, 0, size * 2, size * 2), src)
    p.end()
    pm.setDevicePixelRatio(2)
    b.setIcon(QIcon(pm))
    b.setIconSize(QSize(size + gap, size))


def btn(text, kind='', icon_name=None, tip='', large=False):
    """A button. kind: '' outline, 'primary', 'rec', 'quiet', 'danger'; `large` for the action bar. An icon-only one
    (text '') takes `tip` as its accessible name."""
    b = QPushButton(text)
    b.setObjectName(kind or 'outline')
    b.setProperty('large', large)
    if icon_name:
        ink = {'primary': T['on_acc'], 'rec': T['on_rec'], 'quiet': T['fg3'], 'danger': T['bad']}.get(kind, T['fg'])
        set_icon(b, icon_name, ink, 16 if large else 15, bool(text))
    b.setToolTip(tip)
    if not text:
        b.setAccessibleName(tip)
    b.setFocusPolicy(Qt.TabFocus)  # the ring is for the keyboard: a click leaves none
    b.setCursor(Qt.PointingHandCursor)
    return guard(b)


def choice(name, sub):
    """One of 2 or 3 choices that each need a line saying what they are for: a tile with the name over that line and a
    radio dot. Put them side by side in a QButtonGroup; names alone want `segments`."""
    b = QRadioButton(f'{name}\n{sub}')
    b.setObjectName('choice')
    b.setCursor(Qt.PointingHandCursor)
    return b


def _icon_label(size):
    lab = QLabel()
    lab.setFixedSize(size, size)
    return lab


def _show_state(lab, state):
    name, tok, _ = STATES[state]
    lab.setVisible(name is not None)
    if name:
        lab.setPixmap(icon(name, T[tok], lab.width()).pixmap(lab.width(), lab.width()))


def _font(px, weight=QFont.Normal):
    f = QFont(SANS)
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setFeature(QFont.Tag('tnum'), 1)  # percentages and times change in place
    return f


class StepTile(QPushButton):
    """One step: a numbered circle (tick when done, triangle when it needs attention), the name, a muted line."""

    def __init__(self, number, name):
        super().__init__(name)
        self.number, self.name, self.state, self.sub = number, name, 'todo', ''
        self.setObjectName('step')
        self.setCheckable(True)
        self.setFocusPolicy(Qt.TabFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)  # equal tiles: the text never widens the window
        self.setFixedHeight(50)
        self.setMinimumWidth(96)
        self._describe()
        guard(self)

    def set(self, state, sub):
        if (state, sub) != (self.state, self.sub):
            self.state, self.sub = state, sub
            self._describe()
            self.update()

    def _describe(self):
        self.setAccessibleName(f'{self.name}, {self.sub}, {STEP_WORDS[self.state]}')

    def sizeHint(self):
        return QSize(200, 50)

    def _places(self):
        """(left margin, gap after the circle, width left for the texts)."""
        pad, gap = (12, 10) if self.width() >= 200 else (10, 8)
        return pad, gap, max(0, self.width() - pad - 22 - gap - 8)

    def tip(self):
        """The tooltip: the whole text of a line that was cut, then the tile's own."""
        w = self._places()[2]
        cut = [t for t, f in ((self.name, _font(14, QFont.DemiBold)), (self.sub, _font(12)))
               if QFontMetrics(f).horizontalAdvance(t) > w]
        return '\n'.join(cut + [self.toolTip()] if self.toolTip() else cut)

    def event(self, e):
        if e.type() == QEvent.ToolTip:
            QToolTip.showText(e.globalPos(), self.tip(), self)
            return True
        return super().event(e)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on, off = self.isChecked(), not self.isEnabled()
        live = on and self.state == 'live'
        over, down = self.underMouse() and not off, self.isDown()
        fill = QColor(T['rec_fill' if live else 'acc_fill' if on else 'raised' if over or down else 'chrome'])
        if down or (on and over):  # pressed, or hovering the current step: a shade, nothing moves
            fill = QColor.fromRgbF(*(a * .85 + b * .15 for a, b in zip(fill.getRgbF()[:3], QColor(T['fg3']).getRgbF()[:3])))
        ink = QColor(T['on_rec' if live else 'on_acc' if on else 'fg4' if off else 'fg'])
        p.setPen(Qt.NoPen)
        p.setBrush(fill)
        p.drawRoundedRect(QRectF(self.rect()), 10, 10)
        pad, gap, w = self._places()
        circle = QRectF(pad, self.height() / 2 - 11, 22, 22)
        mark = None if on or off else {'done': 'ok', 'warn': 'warn'}.get(self.state)
        if on:
            p.setBrush(ink)
            p.drawEllipse(circle)
        else:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(T[mark or ('line' if off else 'edge')]), 1.5))
            p.drawEllipse(circle.adjusted(.75, .75, -.75, -.75))
        if mark:
            pm = icon(STATES[mark][0], T[mark], 14).pixmap(14, 14)
            p.drawPixmap(int(circle.center().x() - 7), int(circle.center().y() - 7), pm)
        else:
            p.setPen(fill if on else QColor(T['fg4' if off else 'fg3']))
            p.setFont(_font(12, QFont.DemiBold))
            p.drawText(circle, Qt.AlignCenter, str(self.number))
        x = circle.right() + gap
        muted = QColor(ink)
        if on:
            muted.setAlphaF(.75)
        elif not off:
            muted = QColor(T['warn' if self.state == 'warn' else 'fg3'])
        name_top = 7 if self.sub else 16  # alone, the name sits in the middle
        for text, font, color, top in ((self.name, _font(14, QFont.DemiBold), ink, name_top),
                                       (self.sub, _font(12), muted, 25)):
            p.setFont(font)
            p.setPen(color)
            p.drawText(QRectF(x, top, w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                       QFontMetrics(font).elidedText(text, Qt.ElideRight, w))
        if self.hasFocus():
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(T['acc_line']), 2))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 9, 9)
        p.end()


class StepBar(QWidget):
    """A row of equal step tiles. `group` (exclusive) uses `ids`; connect `group.idClicked`. `tiles[id]` is a tile."""

    def __init__(self, names, ids):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        self.group, self.tiles = QButtonGroup(self), {}
        for n, (name, i) in enumerate(zip(names, ids), 1):
            self.tiles[i] = StepTile(n, name)
            self.group.addButton(self.tiles[i], i)
            h.addWidget(self.tiles[i], 1)
        self.group.idToggled.connect(self._keep_tab_order)

    def _keep_tab_order(self, *_):
        for t in self.tiles.values():  # Qt leaves only the checked button of a group on Tab: every step is reachable
            t.setFocusPolicy(Qt.TabFocus)

    def set_step(self, step_id, state, sub):
        """state: 'todo', 'done', 'warn' or 'live'."""
        self.tiles[step_id].set(state, sub)


class ActionBar(QFrame):
    """The bar at the bottom of a screen: a title and a line under it, the actions on the right (main one last). While the
    main button is disabled, the line says why."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(56)
        self.title = ElidedLabel('bartitle', Qt.ElideRight)
        self.sub = tabular(ElidedLabel('muted', Qt.ElideRight))
        h = QHBoxLayout(self)
        h.setContentsMargins(16, 0, 16, 0)
        h.setSpacing(16)
        h.addLayout(V(None, self.title, self.sub, None, spacing=0), 1)
        self.buttons = H(spacing=8)
        h.addLayout(self.buttons)

    def set_text(self, title, sub=''):
        self.title.set_full(title)
        self.sub.set_full(sub)

    def add(self, *buttons):
        for b in buttons:
            self.buttons.addWidget(guard(b))


class CheckRow(QFrame):
    """An icon, a label (with an optional small line under it) and a muted value at the right; hairline under it."""

    def __init__(self, state, label, value='', sub=''):
        super().__init__()
        self.setObjectName('checkrow')
        self.setMinimumHeight(34)
        self.label = label
        self.icon = _icon_label(16)
        self.sub_l = L('', 'meta', wrap=True)
        self.value_l = tabular(L('', 'muted', wrap=True))
        self.value_l.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 4, 0, 4)
        h.setSpacing(10)
        h.addWidget(self.icon)
        self.name_l = L(label, wrap=True)
        h.addLayout(V(self.name_l, self.sub_l, spacing=1), 3)
        h.addWidget(self.value_l, 2)
        self.set(state, value, sub)

    def set(self, state, value, sub=None):
        self.state = state
        _show_state(self.icon, state)
        self.value_l.setText(value)
        if sub is not None:
            self.sub_l.setText(sub)
            self.sub_l.setVisible(bool(sub))
        self.setAccessibleName(', '.join(x for x in (self.label, value, STATES[state][2]) if x))


def check_row(state, label, value='', sub=''):
    return CheckRow(state, label, value, sub)


class ClickRow(CheckRow):
    """A check row that can be clicked, or Enter / Space when focused. `chevron`: it leads somewhere; its label stays
    on one line and a long value wraps. `set_clickable(False)` makes it a plain row."""
    clicked = Signal()

    def __init__(self, state, label, value='', sub='', chevron=False):
        super().__init__(state, label, value, sub)
        self.down = False
        if chevron:
            mark = _icon_label(16)
            mark.setPixmap(icon('chevron-right', T['fg3'], 16).pixmap(16, 16))
            self.name_l.setWordWrap(False)
            self.layout().setStretch(1, 0)  # the label's column: the value takes the room
            self.layout().addWidget(mark)
        self.setAttribute(Qt.WA_Hover)
        self.set_clickable(True)
        guard(self)

    def set_clickable(self, on):
        self.clickable = on
        self.setFocusPolicy(Qt.TabFocus if on else Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor if on else Qt.ArrowCursor)
        self.update()

    def click(self):
        if self.clickable and self.isEnabled():
            self.clicked.emit()

    def mousePressEvent(self, e):
        self.down = e.button() == Qt.LeftButton
        self.update()

    def mouseReleaseEvent(self, e):
        down, self.down = self.down, False
        self.update()
        if down and self.rect().contains(e.position().toPoint()):
            self.click()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.click()
        else:
            super().keyPressEvent(e)

    def paintEvent(self, e):
        if self.clickable and (self.down or self.underMouse()):
            p = QPainter(self)
            p.fillRect(self.rect(), QColor(T['raised' if self.down else 'chrome']))
            p.end()
        super().paintEvent(e)
        if self.hasFocus():
            p = QPainter(self)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(T['acc_line']), 2))
            p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)
            p.end()


class _RowAccess(QAccessibleWidget):
    """A ClickRow is a button to a screen reader (while it can be clicked), with its own words as the name."""

    def role(self):
        return QAccessible.Button if self.object().clickable else QAccessible.Grouping

    def actionNames(self):
        return ['Press', 'SetFocus'] if self.object().clickable else []

    def doAction(self, name):
        if name == 'Press':
            self.object().click()
        else:
            super().doAction(name)


def _accessible(_key, obj):
    return _RowAccess(obj, QAccessible.Button) if isinstance(obj, ClickRow) else None


QAccessible.installFactory(_accessible)


class Note(QFrame):
    """The message panel: an icon, a title and what to do about it."""

    def __init__(self, state, title, text):
        super().__init__()
        self.setObjectName('notebox')
        self.icon = _icon_label(16)
        self.title_l, self.text_l = L('', 'strong', wrap=True), L('', 'muted', wrap=True)
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 10, 12, 10)
        h.setSpacing(10)
        h.addWidget(self.icon, 0, Qt.AlignTop)
        h.addLayout(V(self.title_l, self.text_l, spacing=3), 1)
        self.set(state, title, text)

    def set(self, state, title, text):
        self.state = state
        _show_state(self.icon, state)
        self.title_l.setText(title)
        self.text_l.setText(text)


def note(state, title, text):
    return Note(state, title, text)


class Disclosure(QWidget):
    """A row with a chevron (`button`) that shows or hides `widget`."""

    def __init__(self, title, widget):
        super().__init__()
        self.widget = widget
        self.button = QPushButton()
        self.button.setObjectName('disc')
        self.button.setCheckable(True)
        self.button.setAccessibleName(title)
        self.button.setFocusPolicy(Qt.TabFocus)
        self.button.setCursor(Qt.PointingHandCursor)
        guard(self.button)
        self.chevron = _icon_label(16)
        h = QHBoxLayout(self.button)
        h.setContentsMargins(0, 0, 0, 0)
        self.label = label = QLabel(title)
        for w in (label, self.chevron):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
        h.addWidget(label)
        h.addStretch(1)
        h.addWidget(self.chevron)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        v.addWidget(self.button)
        v.addWidget(widget)
        self.button.toggled.connect(self._show)
        self._show(False)

    def set_open(self, on):
        self.button.setChecked(on)

    def set_title(self, title):
        self.label.setText(title)
        self.button.setAccessibleName(title)

    def _show(self, on):
        self.widget.setVisible(on)
        self.chevron.setPixmap(icon('chevron-up' if on else 'chevron-down', T['fg3'], 16).pixmap(16, 16))


def disclosure(title, widget):
    return Disclosure(title, widget)


class SidePane(QWidget):
    """A pane at the right of a screen, with a strip on its left edge that folds it away and brings it back; F9 does the
    same (the window's shortcut). `key` names it in the settings, which keep what the user chose; `words` is what the
    strip calls it ('the recordings'). Code that needs the pane seen calls `set_open(True)`, which is not kept."""

    def __init__(self, pane, words, settings, key):
        super().__init__()
        self.pane, self.words, self.q, self.key = pane, words, settings.q, f'panes/{key}'
        self.strip = _Strip(self)
        self.strip.clicked.connect(self.toggle)
        guard(self.strip)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(6)
        h.addWidget(self.strip)
        h.addWidget(pane)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self.set_open(str(self.q.value(self.key, 'open')) != 'folded')

    def is_open(self):
        return self.opened

    def set_open(self, on):
        self.opened = on
        self.pane.setVisible(on)
        self.strip.setToolTip(f"{'Hide' if on else 'Show'} {self.words} (F9)")
        self.strip.setAccessibleName(f"{'Hide' if on else 'Show'} {self.words}")
        self.strip.update()

    def toggle(self):
        self.set_open(not self.opened)
        self.q.setValue(self.key, 'open' if self.opened else 'folded')


class _Strip(QPushButton):
    """The edge of a `SidePane`: a hairline with a chevron in the middle, lit under the pointer."""

    def __init__(self, side):
        super().__init__()
        self.side = side
        self.setObjectName('fold')
        self.setFixedWidth(16)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self.setFocusPolicy(Qt.TabFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        lit, mid = self.underMouse() or self.hasFocus(), self.height() / 2
        p.fillRect(QRectF(7.5, 0, 1, self.height()), QColor(T['edge' if lit else 'line']))
        p.setPen(QPen(QColor(T['acc_line' if self.hasFocus() else 'edge']), 2 if self.hasFocus() else 1))
        p.setBrush(QColor(T['raised' if lit else 'chrome']))
        p.drawRoundedRect(QRectF(1, mid - 22, 14, 44), 6, 6)
        name = 'chevron-right' if self.side.opened else 'chevron-left'
        p.drawPixmap(1, int(mid) - 7, icon(name, T['fg' if lit else 'fg2'], 14).pixmap(14, 14))
        p.end()


def fold_side(screen):
    """F9: fold or bring back the side pane on show in `screen`."""
    for s in screen.findChildren(SidePane):
        if s.isVisible():
            s.toggle()


class HeadLine(QWidget):
    """An icon plus a 22 px headline and a muted line under it."""

    def __init__(self, state='none', title='', sub=''):
        super().__init__()
        self.icon = _icon_label(22)
        self.title_l, self.sub_l = tabular(L('', 'headline', wrap=True)), tabular(L('', 'muted', wrap=True))
        f = self.title_l.font()
        f.setLetterSpacing(QFont.AbsoluteSpacing, -.3)  # QSS cannot
        self.title_l.setFont(f)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        v.addLayout(H(self.icon, self.title_l, spacing=10))
        v.addWidget(self.sub_l)
        v.itemAt(0).layout().setStretch(1, 1)
        self.set(state, title, sub)

    def set(self, state, title, sub=''):
        self.state = state
        _show_state(self.icon, state)
        self.title_l.setText(title)
        self.sub_l.setText(sub)
        self.sub_l.setVisible(bool(sub))
