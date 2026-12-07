"""The app's splash screen and the watermark in its 3D views (the same in Lynx Forge: keep the two in step).

Splash: the mark, the app's name, the lab and the version on the dark background, shown while the app starts and closed
as soon as the window is up. Watermark: a faint mark and name in a corner of every 3D view, so screenshots and exported
pictures carry it; `ENABLED` turns it off (a setting)."""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
from PySide6.QtWidgets import QSplashScreen

from .fonts import MONO, SANS
from .icons import brand_pixmap

APP = 'Lynx Studio'
ENABLED = True
BG = QColor('#0c0b10')  # the Black theme's void: the splash is always dark, before any theme is applied


def splash(version):
    """A QSplashScreen, already shown; call .finish(window) once the window is up."""
    W, H = 560, 320
    pm = QPixmap(W * 2, H * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(BG)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawPixmap(int(W / 2 - 56), 54, brand_pixmap(112))
    p.setPen(QColor(240, 240, 245))
    f = QFont(SANS, 26)
    f.setWeight(QFont.DemiBold)
    p.setFont(f)
    p.drawText(QRectF(0, 180, W, 44), Qt.AlignHCenter | Qt.AlignVCenter, APP)
    p.setPen(QColor(150, 148, 165))
    p.setFont(QFont(MONO, 9))
    p.drawText(QRectF(0, 228, W, 20), Qt.AlignHCenter | Qt.AlignVCenter, f'LYNX ROBOTICS LAB  ·  {version}')
    p.end()
    s = QSplashScreen(pm, Qt.WindowStaysOnTopHint)
    s.show()
    s.raise_()
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    return s


def watermark(p, w, h, corner='br', margin=14, lift=0):
    """Draw the faint mark + name in a corner of a `w` x `h` view with the painter `p` (after the scene, before or
    after the HUD). corner: 'br' bottom-right, 'tr' top-right; `lift` raises a bottom one above a HUD's own text."""
    if not ENABLED:
        return
    size, gap = 22, 6
    p.save()
    f = QFont(SANS, 10)
    f.setWeight(QFont.DemiBold)
    p.setFont(f)
    tw = p.fontMetrics().horizontalAdvance(APP)
    x = w - margin - size - gap - tw
    y = h - margin - lift - size if corner == 'br' else margin
    p.setOpacity(0.42)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawPixmap(int(x), int(y), brand_pixmap(size))
    from .theme import T
    p.setPen(QColor(T['fg']))  # the theme's text colour: readable on Black and on White
    p.drawText(QRectF(x + size + gap, y, tw + 8, size), Qt.AlignLeft | Qt.AlignVCenter, APP)
    p.restore()
