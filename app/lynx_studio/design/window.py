"""The Design workspace's window: the page in web/ (three.js) in a Qt WebEngine view, in a process of its own.

It runs apart from the recording UI (`lynx-studio --design`, started from the main window): Chromium's GPU start-up
can fail on some drivers and take its process down, and a recording window must never go with it. When the GPU path
fails, the main window starts it again with software rendering (`--software`).

The page talks to Python through QWebChannel (`Bridge`): designs are saved as .lynxrig files (a zip holding rig.json),
exports go through native file dialogs, and the theme and the watermark setting come from the app.
"""
import base64
import json
import os
import sys
import zipfile
from pathlib import Path

WEB = Path(__file__).parent / 'web'
GPU_FLAGS = '--use-angle=vulkan --enable-features=Vulkan --ignore-gpu-blocklist'  # the default EGL path crashes on NVIDIA here
SOFT_FLAGS = '--disable-gpu --use-gl=angle --use-angle=swiftshader --enable-unsafe-swiftshader'  # slower, works anywhere
SUFFIX = '.lynxrig'


def read_rig(path):
    """rig.json from a .lynxrig (zip) file, or a plain JSON design."""
    p = Path(path)
    if zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as z:
            return json.loads(z.read('rig.json'))
    return json.loads(p.read_text())


def write_rig(path, rig):
    """A .lynxrig file: a zip with rig.json (uploaded meshes will sit beside it)."""
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('rig.json', json.dumps(rig, indent=1))


def run(argv, software=False):
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = (os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') + ' '
                                                + (SOFT_FLAGS if software else GPU_FLAGS)).strip()
    from PySide6.QtCore import QCoreApplication, QObject, Qt, QUrl, Signal, Slot
    QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)  # WebEngine needs it set before the application exists
    from PySide6.QtWebChannel import QWebChannel
    from PySide6.QtWebEngineCore import QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow

    from .. import __version__, brand, fonts, theme
    from ..icons import app_icon
    from ..settings import ORG, Settings

    app = QApplication([sys.argv[0], *argv])
    app.setOrganizationName(ORG)
    app.setApplicationName('Lynx Studio')
    app.setDesktopFileName('lynx-studio')
    app.setWindowIcon(app_icon())
    fonts.load()
    splash = brand.splash(__version__)
    settings = Settings()
    theme.use(settings.theme if hasattr(settings, 'theme') else 'Black', settings)

    class Bridge(QObject):
        rigOpened = Signal(str)
        themeChanged = Signal(str)
        watermarkChanged = Signal(bool)
        message = Signal(str)

        def __init__(self, win):
            super().__init__()
            self.win, self.path = win, None

        @Slot()
        def ready(self):
            """The page is up: give it the theme and the watermark, close the splash."""
            self.themeChanged.emit(json.dumps({**{k: v for k, v in theme.T.items() if isinstance(v, str)}}))
            self.watermarkChanged.emit(settings.watermark)
            brand.finish(splash, self.win)
            if argv_file:
                self._open(argv_file)
            shot = os.environ.get('LYNX_DESIGN_SHOT')  # checks and README pictures: grab the window once it has drawn, then quit
            if shot:
                from PySide6.QtCore import QTimer

                def grab():
                    self.win.grab().save(shot)
                    js = "JSON.stringify({bridge: !!window.__bridge, hud: document.getElementById('hud').innerText.split('\\n').slice(0, 4)})"
                    view.page().runJavaScript(js, 0, lambda r: (print('DESIGN', r, flush=True), app.quit()))
                QTimer.singleShot(int(os.environ.get('LYNX_DESIGN_SHOT_MS', '6000')), grab)

        @Slot(str)
        def save(self, rig_json):
            start = str(self.path or Path.home() / f'design{SUFFIX}')
            path, _ = QFileDialog.getSaveFileName(self.win, 'Save the design', start, f'Lynx Studio design (*{SUFFIX})')
            if not path:
                return
            if not path.endswith(SUFFIX):
                path += SUFFIX
            write_rig(path, json.loads(rig_json))
            self.path = Path(path)
            self.win.setWindowTitle(f'{self.path.name} · Design · Lynx Studio')
            self.message.emit(f'Saved {self.path.name}')

        @Slot()
        def open(self):
            path, _ = QFileDialog.getOpenFileName(self.win, 'Open a design', str(self.path.parent if self.path else Path.home()),
                                                  f'Lynx Studio design (*{SUFFIX} *.json)')
            if path:
                self._open(path)

        def _open(self, path):
            try:
                rig = read_rig(path)
            except (OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
                self.message.emit(f'Could not open {Path(path).name}: {e}')
                return
            self.path = Path(path)
            self.win.setWindowTitle(f'{self.path.name} · Design · Lynx Studio')
            self.rigOpened.emit(json.dumps(rig))

        @Slot(str, str)
        def exportFile(self, kind, payload):
            if kind == 'poses':
                path, _ = QFileDialog.getSaveFileName(self.win, 'Export the sensor poses', str(Path.home() / 'rig_poses.json'),
                                                      'JSON (*.json)')
                if path:
                    Path(path).write_text(payload)
                    self.message.emit(f'Exported {Path(path).name}')
            elif kind == 'picture':
                path, _ = QFileDialog.getSaveFileName(self.win, 'Save a picture of the views', str(Path.home() / 'design.png'),
                                                      'PNG (*.png)')
                if path:
                    Path(path).write_bytes(base64.b64decode(payload.split(',', 1)[1]))
                    self.message.emit(f'Saved {Path(path).name}')

    argv_file = next((a for a in argv if a.endswith((SUFFIX, '.json'))), None)
    win = QMainWindow()
    win.setWindowTitle('Design · Lynx Studio')
    view = QWebEngineView()
    s = view.settings()
    s.setAttribute(QWebEngineSettings.LocalContentCanAccessFileUrls, True)
    s.setAttribute(QWebEngineSettings.WebGLEnabled, True)
    bridge = Bridge(win)
    channel = QWebChannel(view.page())
    channel.registerObject('bridge', bridge)
    view.page().setWebChannel(channel)
    view.load(QUrl.fromLocalFile(str(WEB / 'index.html')))
    win.setCentralWidget(view)
    avail = win.screen().availableGeometry()
    win.resize(min(1600, avail.width() - 40), min(960, avail.height() - 60))
    win.show()
    win._keep = (bridge, channel, view)  # Qt does not own the Python objects
    return app.exec()
