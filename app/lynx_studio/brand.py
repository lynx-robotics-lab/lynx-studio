"""The app's splash screen and the watermark in its 3D views (the same in Lynx Forge: keep the two in step).

Splash: the mark, the app's name, the lab and the version on the dark background, shown while the app starts and closed
as soon as the window is up. Watermark: a faint mark and name in a corner of every 3D view, so screenshots and exported
pictures carry it; `ENABLED` turns it off (a setting)."""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap
from PySide6.QtWidgets import QSplashScreen

from .fonts import SANS
from .icons import brand_pixmap
from .theme import MODES

APP = 'Lynx Studio'
ENABLED = True
DARK = MODES['Black']  # the splash is always dark, before any theme is applied


def splash(version):
    """A QSplashScreen, already shown; call .finish(window) once the window is up."""
    W, H = 560, 320
    pm = QPixmap(W * 2, H * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(QColor(DARK['void']))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.drawPixmap(int(W / 2 - 56), 54, brand_pixmap(112))
    p.setPen(QColor(DARK['fg']))
    f = QFont(SANS, 26)
    f.setWeight(QFont.DemiBold)
    p.setFont(f)
    p.drawText(QRectF(0, 180, W, 44), Qt.AlignHCenter | Qt.AlignVCenter, APP)
    p.setPen(QColor(DARK['fg3']))
    p.setFont(QFont(SANS, 10))
    p.drawText(QRectF(0, 228, W, 20), Qt.AlignHCenter | Qt.AlignVCenter, f'Lynx Robotics Lab, version {version}')
    p.end()
    s = QSplashScreen(pm, Qt.WindowStaysOnTopHint)
    s.show()
    s.raise_()
    # the window system maps and exposes it a few event rounds later: until then nothing is on screen, and the app's own
    # start-up (which does not return to the event loop) would keep it blank until it closes. Wait for it (0.5 s at most).
    import time
    from PySide6.QtWidgets import QApplication
    t0 = time.monotonic()
    while time.monotonic() - t0 < 0.5:
        QApplication.processEvents()
        w = s.windowHandle()
        if w is not None and w.isExposed():
            s.repaint()
            QApplication.processEvents()
            break
        time.sleep(0.005)
    s.shown_at = time.monotonic()
    return s


def finish(s, win, at_least=1.2):
    """Close the splash once `win` is up, but not before it has been seen for `at_least` seconds (a fast start
    would otherwise only flash it)."""
    import time
    from PySide6.QtCore import QTimer
    left = at_least - (time.monotonic() - getattr(s, 'shown_at', 0.0))
    if left <= 0:
        s.finish(win)
    else:
        QTimer.singleShot(int(left * 1000), lambda: s.finish(win))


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
