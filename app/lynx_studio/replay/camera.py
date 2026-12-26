"""The Replay tab's camera: a recorded ZED (.svo2) in step with the lidar frame, the lidar drawn onto its image, and its
depth as a coloured cloud in the 3D view, both through the camera-lidar calibration the recording carries.

The .svo2 is read by zed/playback.py on the system python3 the ZED SDK installs into (the app's own environment has no
pyzed), as lynx-zed is live; it publishes the frame asked for in shared memory. The lidar frame's time picks the ZED frame:
the session's `zed_<serial>_frame` stream holds each frame's SVO index and image time (the host clock, which the lidars'
PTP time follows; without PTP the lidar frame's host receive time is used).
"""
import os
import struct
import subprocess
from html import escape
from pathlib import Path

import numpy as np
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QCheckBox, QComboBox, QSizePolicy, QVBoxLayout, QWidget

from ..calib.camlidar_flow import K_of, apply_T, overlay
from ..calib.engine import to_T
from ..settings import app_dir, runtime_dir, zed_python
from ..theme import T
from ..widgets import H, L
from ..zed import depth as zdepth
from ..zed import playback, shm

FRAME = struct.Struct('<QQIHH')  # zed_frame payload (zed/capture.py): frame_number, image_ts_ns, exposure_us, gain, flags
PREVIEW_W = 960
CLOUD_STEP = 3  # every 3rd depth pixel in the 3D view (a 960 px depth map: ~55k points)
BEAT_S = 1.0
FAR_MS = 100  # a ZED frame further than this from the lidar frame is called out (the camera dropped frames there)
# ULTRA (classic stereo): measured against the lidar on a recording of this rig it was within 1 % (median), the neural
# modes 4-16 % too near; replay is not real time, so the slower, truer mode
DEPTH = zdepth.capture_params({'mode': 'ULTRA'})


def cameras(path, meta):
    """{serial: {'svo': path, 'pos': SVO indices, 'ts': image times ns}} of the session's recorded ZEDs (with frames)."""
    import rigpy
    out = {}
    for s in meta.get('sensors', []):
        sid = str(s.get('id', ''))
        if not sid.startswith('zed_'):
            continue
        serial = sid[4:]
        svo, fr = Path(path) / f'{sid}.svo2', Path(path) / f'{sid}_frame.rpk'
        if not (svo.exists() and fr.exists()):
            continue
        rows = [FRAME.unpack(r[4]) for r in rigpy.read_records(str(fr)) if len(r[4]) == FRAME.size]
        if rows:
            a = np.array([(r[0], r[1]) for r in rows], np.int64)
            o = np.argsort(a[:, 1])
            out[serial] = {'svo': str(svo), 'pos': a[o, 0], 'ts': a[o, 1]}
    return out


def _kill(live):
    """Stop a playback process and withdraw its request (no Qt: also runs when the panel is being deleted)."""
    p, key = live.get('proc'), live.get('key')
    if p is not None and p.poll() is None:
        p.terminate()
    if key:
        shm._flag(playback.req_path(key), None)
    live.update(proc=None, key=None)


def nearest(ts, t):
    """Index of the time in sorted `ts` nearest to `t`."""
    i = int(np.searchsorted(ts, t))
    if i <= 0:
        return 0
    if i >= len(ts):
        return len(ts) - 1
    return i if ts[i] - t < t - ts[i - 1] else i - 1


class Picture(QWidget):
    """The camera image (with the overlay already drawn in), scaled to fit; its caption is a label under it."""

    def __init__(self):
        super().__init__()
        self.img = None
        self.setMinimumSize(300, 100)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_image(self, a):
        self.img = None
        if a is not None:
            h, w = a.shape[:2]
            self.img = QImage(np.ascontiguousarray(a).data, w, h, w * 3, QImage.Format_BGR888).copy()
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(T['void']))
        if self.img is not None:
            k = min(self.width() / self.img.width(), self.height() / self.img.height())
            w, h = self.img.width() * k, self.img.height() * k
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h), self.img)
        p.end()


class ReplayCamera(QWidget):
    """The camera panel. `set_session(ix, calibration)`, then `show_frame(f, extrinsic)` for every lidar frame; emits
    `cloud(xyz, rgb)` (the 3D view's frame) when "Camera in 3D" is on, `cloud(None, None)` when it goes off."""
    cloud = Signal(object, object)

    def __init__(self):
        super().__init__()
        self.cams, self.serial, self.proc, self.cal = {}, None, None, {}
        self.req, self.seq, self.frame, self.extrinsic, self.note = None, None, None, None, ''
        self.img = self.T = self.intr = self.key = self.lag_ms = None
        self.live = {'proc': None, 'key': None}  # for the clean-up below, which must not touch Qt
        self.destroyed.connect(lambda *_, live=self.live: _kill(live))  # a theme rebuild deletes this panel
        self.pick = QComboBox()
        self.pick.setAccessibleName('Camera')
        self.pick.currentIndexChanged.connect(lambda _: self.use(self.pick.currentData()))
        self.lidar_b = QCheckBox('Lidar on the image')
        self.lidar_b.setChecked(True)
        self.lidar_b.toggled.connect(lambda _: self.redraw())
        self.cloud_b = QCheckBox('Camera in 3D')
        self.cloud_b.setToolTip('The camera\'s depth (recomputed from the recording on the GPU) as a coloured cloud in the '
                                '3D view, placed by the camera-lidar calibration')
        self.cloud_b.toggled.connect(self.toggle_cloud)
        self.image = Picture()
        self.caption = L('', 'meta', wrap=True)
        self.caption.setTextInteractionFlags(Qt.TextSelectableByMouse)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 8, 8, 0)
        v.setSpacing(6)
        v.addLayout(H(L('Camera', 'h'), self.pick, None, spacing=10))
        v.addLayout(H(self.lidar_b, self.cloud_b, None, spacing=16))
        v.addWidget(self.image, 1)
        v.addWidget(self.caption)
        self.timer = QTimer(self, interval=60, timeout=self.poll)
        self.beat = QTimer(self, interval=int(BEAT_S * 1000), timeout=self.heartbeat)

    # ---------------------------------------------------------------- session
    def set_session(self, ix):
        """A newly opened session (or None): its cameras, and the calibration it was recorded with."""
        self.stop()
        self.cams, self.frame = {}, None
        if ix is not None and not isinstance(ix, Exception):
            try:
                self.cams = cameras(ix.path, ix.meta)
            except Exception as e:  # a damaged frame stream: no camera, not a failed open
                self.note = f'camera frames unreadable: {e}'
            self.cal = (ix.session.calibration or {}).get('cameras') or {}
        self.pick.blockSignals(True)
        self.pick.clear()
        for s in self.cams:
            self.pick.addItem(f'ZED {s}', s)
        self.pick.blockSignals(False)
        self.setVisible(bool(self.cams))
        if self.cams:
            self.use(next(iter(self.cams)))

    def use(self, serial):
        if serial is None or serial == self.serial and self.proc is not None:
            return
        self.stop()
        self.serial, self.seq = serial, None
        self.use_cal()
        self.key = f'replay-{serial}'
        self.request()  # before the process starts: it exits at once without a request
        log = open(runtime_dir() / f'zed-playback-{serial}.log', 'ab')
        env = {**os.environ, 'PYTHONPATH': app_dir() + (os.pathsep + os.environ['PYTHONPATH'] if os.environ.get('PYTHONPATH') else '')}
        self.proc = subprocess.Popen([zed_python(), '-m', 'lynx_studio.zed.playback', '--svo', self.cams[serial]['svo'],
                                      '--key', self.key], stdout=log, stderr=log, stdin=subprocess.DEVNULL, env=env,
                                     start_new_session=True)
        self.live.update(proc=self.proc, key=self.key)
        self.timer.start()
        self.beat.start()
        self.redraw()

    def use_cal(self):
        """The camera's calibration: from the calibration the lidar frame is drawn with (CALIBRATION: AS RECORDED or
        LATEST), else the one the recording carries (a Livox-only rig may have a camera calibration and no lidar pair)."""
        c = ((self.extrinsic or {}).get('cameras') or self.cal).get(str(self.serial))
        self.T = np.asarray(c['T_cam_lidar'], float) if c and c.get('T_cam_lidar') else None
        self.intr = c.get('intrinsics') if c else None

    def stop(self):
        self.timer.stop()
        self.beat.stop()
        _kill(self.live)
        self.proc, self.serial, self.req, self.img = None, None, None, None

    # ---------------------------------------------------------------- frames
    def show_frame(self, f, extrinsic):
        """The Replay player's frame `f`: ask for the ZED frame at its time, and keep its lidar for the overlay."""
        self.frame, self.extrinsic = f, extrinsic
        if self.serial is None:
            return
        self.use_cal()
        self.request()
        self.redraw()

    def request(self):
        c = self.cams.get(self.serial)
        if c is None:
            return
        f = self.frame
        t = None if f is None else (f['t_ns'] if f.get('ptp') else f['t_host'])
        i = 0 if t is None else nearest(c['ts'], t)
        self.lag_ms = None if t is None else (int(c['ts'][i]) - t) / 1e6
        depth = DEPTH if self.cloud_b.isChecked() else None
        self.req = (int(c['pos'][i]), PREVIEW_W, depth)
        playback.write_req(self.key, *self.req)

    def heartbeat(self):
        if self.req is not None:
            playback.write_req(self.key, *self.req)
        if self.proc is not None and self.proc.poll() is not None:  # it stopped: say why (no SDK, a damaged SVO)
            self.timer.stop()
            self.beat.stop()
            st = self.status()
            self.note = (st.get('error') or 'the playback process ended') if st else 'the ZED SDK is not installed for ' + zed_python()
            self.proc = None
            self.redraw()

    def status(self):
        import json
        try:
            return json.loads(Path(shm.status_path(self.key)).read_text())
        except (OSError, ValueError):
            return None

    def toggle_cloud(self, on):
        self.request()
        if not on:
            self.cloud.emit(None, None)

    def poll(self):
        """A new image (or image + depth) from the playback process: draw it, and send the cloud on."""
        r = shm.read(shm.depth_path(self.key), depth=True) if self.cloud_b.isChecked() else None
        r = r or shm.read(shm.shm_path(self.key))
        if r is None or r[-1] == self.seq:
            return
        self.seq = r[-1]
        img, dep = (r[0], r[1]) if len(r) == 4 else (r[0], None)
        self.img = img
        self.redraw()
        if dep is not None and self.cloud_b.isChecked():
            self.cloud.emit(*self.camera_cloud(img, dep))

    # ---------------------------------------------------------------- drawing
    def view_T(self):
        """The 3D view's frame from the Livox frame: the extrinsic when the frame is fused (Hesai frame), else identity."""
        return to_T(self.extrinsic) if self.extrinsic else np.eye(4)

    def K(self, img):
        return K_of(self.intr, (img.shape[1], img.shape[0])) if self.intr else None

    def camera_cloud(self, img, dep):
        K = self.K(img)
        if K is None or self.T is None:
            return None, None
        xyz, rgb = zdepth.cloud(dep, img, K, CLOUD_STEP)
        return apply_T(self.view_T() @ np.linalg.inv(self.T), xyz).astype(np.float32), rgb

    def lidar_livox(self):
        """The frame's lidar points in the Livox frame (the calibration's)."""
        if self.frame is None:
            return np.empty((0, 3))
        Vi = np.linalg.inv(self.view_T())
        pts = [np.asarray(xyz, float) for name, xyz, _, _ in self.frame['layers']
               if len(xyz) and (name == 'liv' or (name == 'hes' and self.extrinsic))]  # an unfused Hesai has no Livox pose
        return apply_T(Vi, np.concatenate(pts)) if pts else np.empty((0, 3))

    def say(self, text):
        """The caption under the image, in a sentence; it wraps, so nothing is cut."""
        self.caption.setText(escape(text[:1].upper() + text[1:], quote=False))

    def redraw(self):
        img = getattr(self, 'img', None)
        if self.serial is None:
            self.image.set_image(None)
            return self.say(self.note or 'No camera')
        if img is None:
            self.image.set_image(None)
            return self.say(self.note or 'Opening the camera recording…')
        text = f'ZED {self.serial}'
        if self.lag_ms is not None and abs(self.lag_ms) > FAR_MS:
            text += f', no camera frame here: the nearest is {self.lag_ms / 1000:+.1f}\u00a0s away'
        elif self.lag_ms is not None:
            text += f', {round(self.lag_ms):+d}\u00a0ms from the lidar frame'
        if self.lidar_b.isChecked():
            K = self.K(img)
            if self.T is None or K is None:
                text += '. Not calibrated, so no lidar on the image'
            else:
                img = overlay(img, self.lidar_livox(), self.T, K)
        st = self.status() or {}
        if self.cloud_b.isChecked() and st.get('error'):
            text += f". Depth: {st['error'][:200]}"
        self.image.set_image(img)
        self.say(text)
