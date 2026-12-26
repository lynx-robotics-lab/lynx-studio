"""Widgets the three calibration modes share: the side pane, the framed views and what floats on them, the camera image
and the coverage maps."""
import numpy as np
from PySide6.QtCore import QEvent, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QPainter
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ..elements import btn, set_icon
from ..fonts import SANS
from ..theme import T, to_rgb
from ..widgets import L, V, scrolled

SIDE_WIDE, SIDE_NARROW = 320, 300  # the pane, the second under a 1400 px window


def pane():
    """(widget, layout) of a mode's side pane: it scrolls when short of height."""
    col = V(spacing=12, margins=(0, 4, 0, 8))
    return scrolled(col, 10), col


def set_role(b, kind, icon_name=None):
    """Give button `b` another role, and `icon_name` in that role's ink (None: no icon)."""
    look = f'{kind} {icon_name} {b.isEnabled()}'
    if b.property('look') == look:
        return
    b.setProperty('look', look)
    b.setObjectName(kind)
    b.style().unpolish(b)
    b.style().polish(b)
    if not icon_name:
        return b.setIcon(QIcon())
    ink = T['on_acc'] if kind == 'primary' else T['fg4'] if not b.isEnabled() else T['fg3'] if kind == 'quiet' else T['fg']
    set_icon(b, icon_name, ink, 19)


class WayButton:
    """The bar's button that leads to what is missing: `lead(label, screen)`, hidden for `lead(None)`."""

    def __init__(self, win):
        self.to = None
        self.button = btn('', large=True)
        self.button.clicked.connect(lambda: self.to is not None and win.go(self.to))
        self.button.hide()

    def lead(self, label, to=None):
        self.to = to
        if label:
            self.button.setText(label)
        self.button.setVisible(bool(label))


class ViewFrame(QFrame):
    """A 3D view in a rounded frame, its title top left, a message in its middle while it has nothing to show and an
    optional legend bottom left."""

    def __init__(self, view, title, legend=False):
        super().__init__()
        self.view = view
        self.setObjectName('viewframe')
        self.setStyleSheet(f"QFrame#viewframe {{ border: 1px solid {T['line']}; border-radius: 10px; }}")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.addWidget(view)
        view.setMinimumSize(240, 160)
        view.hud = False
        chip = f"background: rgba({','.join(map(str, to_rgb(T['void'])))},215); border-radius: 8px; padding: 2px 6px;"
        self.title, self.sub, self.message = QLabel(title, view), QLabel(view), L('', 'muted', wrap=True)
        self.message.setParent(view)
        self.message.setAlignment(Qt.AlignCenter)
        self.title.setStyleSheet(f'font-size: 15px; font-weight: 600; {chip}')
        self.sub.setStyleSheet(f"font-size: 12px; color: {T['fg3']}; {chip}")
        self.legend = None
        if legend:
            dot = lambda key, name: f"<span style='color:rgb{tuple(view.colors[key])}'>●</span>&nbsp;{name}"
            self.legend = QLabel(f"{dot('hes', 'Hesai')}&nbsp;&nbsp;&nbsp;{dot('liv', 'Livox')}", view)
            self.legend.setStyleSheet(f"background: {T['chrome']}; border: 1px solid {T['line']}; border-radius: 10px; "
                                      'font-size: 12px; padding: 5px 10px;')
        view.installEventFilter(self)
        self.set('', '')

    def set(self, sub, message):
        self.sub.setText(sub)
        self.sub.setVisible(bool(sub))
        self.message.setText(message)
        self.message.setVisible(bool(message))
        self.place()

    def place(self):
        w, h = self.view.width(), self.view.height()
        self.title.adjustSize()
        self.title.move(6, 6)
        self.sub.adjustSize()
        self.sub.move(6, self.title.geometry().bottom() + 3)
        mw = max(120, min(300, w - 32))
        mh = self.message.heightForWidth(mw)
        self.message.setGeometry((w - mw) // 2, (h - mh) // 2, mw, max(0, mh))
        if self.legend:
            self.legend.adjustSize()
            self.legend.move(8, h - self.legend.height() - 8)

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.Resize, QEvent.Show):
            self.place()
        return False


def _font(px, weight=QFont.Normal):
    f = QFont(SANS)
    f.setPixelSize(px)
    f.setWeight(weight)
    f.setFeature(QFont.Tag('tnum'), 1)
    return f


class CamImage(QWidget):
    """The camera image (with marks and the overlay already drawn in), scaled to fit, in a rounded frame, with a
    caption; without an image the words stand in the middle."""

    def __init__(self):
        super().__init__()
        self.img, self.text = None, 'No image'
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_image(self, a, text):
        self.text = text
        if a is None:
            self.img = None
        else:
            h, w = a.shape[:2]
            self.img = QImage(np.ascontiguousarray(a).data, w, h, w * 3, QImage.Format_BGR888).copy()
        self.setAccessibleName(text)
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        W, H = self.width(), self.height()
        p.setPen(QColor(T['line']))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 10, 10)
        p.setFont(_font(12))
        if self.img is None:
            p.setPen(QColor(T['fg3']))
            p.drawText(QRectF(24, 8, W - 48, H - 16), Qt.AlignCenter | Qt.TextWordWrap, self.text)
            p.end()
            return
        k = min((W - 16) / self.img.width(), (H - 16) / self.img.height())
        w, h = self.img.width() * k, self.img.height() * k
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawImage(QRectF((W - w) / 2, (H - h) / 2, w, h), self.img)
        flags = Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWordWrap
        r = p.fontMetrics().boundingRect(0, 0, W - 48, 200, flags, self.text)
        box = QRectF(14, H - 14 - r.height() - 10, r.width() + 20, r.height() + 10)
        p.setPen(Qt.NoPen)
        chip = QColor(T['void'])  # the same chip as the names on the two lidar views
        chip.setAlpha(215)
        p.setBrush(chip)
        p.drawRoundedRect(box, 8, 8)
        p.setPen(QColor(T['fg']))
        p.drawText(box.adjusted(10, 5, -8, -5), flags, self.text)
        p.end()


class CoverageView(QWidget):
    """Three small maps: board tilt (3x3: left/right x up/down), distance (1-2, 2-3, 3-5 m), image region (3x3)."""
    CELL = 22
    TITLES = ('Tilt: left/right, up/down', 'Distance: 1–2, 2–3, 3–5 m', 'Place in the image')

    def __init__(self):
        super().__init__()
        self.cov = None
        self.setFixedHeight(3 * self.CELL + 30)

    def set_coverage(self, cov):
        self.cov = cov
        empty = np.zeros((3, 3), int)
        tilt, dist, image = (empty, np.zeros(3, int), empty) if cov is None else (cov['tilt'], cov['dist'], cov['image'])
        self.setAccessibleName(f'Poses by tilt: {int((tilt > 0).sum())} of 9 covered; by distance: '
                               f"{int((dist > 0).sum())} of 3; by place in the image: {int((image > 0).sum())} of 9")
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        c = self.CELL
        empty = np.zeros((3, 3), int)
        maps = (empty if self.cov is None else self.cov['tilt'],
                np.zeros((1, 3), int) if self.cov is None else self.cov['dist'][None],
                empty if self.cov is None else self.cov['image'])
        x = 0
        p.setFont(_font(12))
        for title, m in zip(self.TITLES, maps):
            p.setPen(QColor(T['fg3']))
            p.drawText(QRectF(x, 0, 260, 18), Qt.AlignLeft | Qt.AlignVCenter, title)
            for (i, j), n in np.ndenumerate(m):
                r = QRectF(x + j * (c + 3), 24 + i * (c + 2), c, c)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(T['acc_fill'] if n else T['raised']))
                p.drawRoundedRect(r, 5, 5)
                if n:
                    p.setPen(QColor(T['on_acc']))
                    p.drawText(r, Qt.AlignCenter, str(n))
            x += max(3 * (c + 3), p.fontMetrics().horizontalAdvance(title)) + 28
        p.end()
