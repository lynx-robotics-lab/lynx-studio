"""Widgets the three calibration modes share."""
import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..fonts import MONO
from ..theme import T


class CamImage(QWidget):
    """The camera image (with marks and the overlay already drawn in), scaled to fit, with a caption."""

    def __init__(self):
        super().__init__()
        self.img, self.text = None, 'NO IMAGE'
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_image(self, a, text):
        self.text = text
        if a is not None:
            h, w = a.shape[:2]
            self.img = QImage(np.ascontiguousarray(a).data, w, h, w * 3, QImage.Format_BGR888).copy()
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(T['void']))
        W, H = self.width(), self.height()
        if self.img is not None:
            k = min(W / self.img.width(), H / self.img.height())
            w, h = self.img.width() * k, self.img.height() * k
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(QRectF((W - w) / 2, (H - h) / 2, w, h), self.img)
        p.setFont(QFont(MONO, 9))
        r = p.fontMetrics().boundingRect(self.text)
        p.fillRect(QRectF(8, H - 26, r.width() + 14, 18), QColor(0, 0, 0, 160))
        p.setPen(QColor('#ffffff'))
        p.drawText(QRectF(15, H - 26, r.width() + 4, 18), Qt.AlignLeft | Qt.AlignVCenter, self.text)
        p.end()


class CoverageView(QWidget):
    """Three small maps: board tilt (3x3: left/right x up/down), distance (1-2, 2-3, 3-5 m), image region (3x3)."""
    CELL = 22

    def __init__(self):
        super().__init__()
        self.cov = None
        self.setFixedHeight(3 * self.CELL + 26)

    def set_coverage(self, cov):
        self.cov = cov
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        c = self.CELL
        maps = (('TILT  L/R × U/D', np.zeros((3, 3), int) if self.cov is None else self.cov['tilt']),
                ('DISTANCE  1–2 · 2–3 · 3–5 M', np.zeros((1, 3), int) if self.cov is None else self.cov['dist'][None]),
                ('IMAGE', np.zeros((3, 3), int) if self.cov is None else self.cov['image']))
        x = 0
        p.setFont(QFont(MONO, 8))
        for title, m in maps:
            p.setPen(QColor(T['fg3']))
            p.drawText(QRectF(x, 0, 220, 16), Qt.AlignLeft | Qt.AlignVCenter, title)
            for (i, j), n in np.ndenumerate(m):
                r = QRectF(x + j * (c + 2), 22 + i * (c + 2), c, c)
                p.fillRect(r, QColor(T['acc_fill'] if n else T['raised']))
                if n:
                    p.setPen(QColor(T['on_acc']))
                    p.drawText(r, Qt.AlignCenter, str(n))
            x += max(3 * (c + 2), p.fontMetrics().horizontalAdvance(title)) + 28
        p.end()
