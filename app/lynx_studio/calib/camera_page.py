"""CAMERA ↔ LIDAR mode of the Calibrate screen (logic in `camlidar_flow`): a ZED's full-resolution rectified left image
(its full-res flag is set while the page shows), ChArUco detection and the 1 s lidar accumulation run in a worker; a
still board is captured automatically (or by hand), then solve, check, accept into calibration.json `cameras`. Its state
lives on `win.camlidar_state`."""
import time

import cv2
import numpy as np
from PySide6.QtCore import Qt, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QPushButton, QWidget

from ..live.screen import tint
from ..replay.player import submit
from ..theme import T
from ..zed import shm
from ..widgets import H, L, V, div, panel, scrolled, steps, toggles
from . import board, camlidar_flow as CF
from .board_dialog import BoardDialog
from .engine import apply, plain_error, to_T
from .parts import CamImage, CoverageView


def fmt(v, d=3):
    return f'{v:+.{d}f}'.replace('-', '−')


class CamState:
    def __init__(self):
        self.serial = self.flow = self.liv = self.hes = None  # newest Livox / Hesai frame (both in the Livox frame), for the overlay
        self.hesai, self.overlay, self.auto = False, True, True
        self.drop, self.next_try, self.msg = [], 0.0, ('', None)


def mark(img, d):
    """`img` (BGR) with the detected corners and the board outline drawn in."""
    out = img.copy()
    if d and d['corners'] is not None:
        col = (120, 220, 120) if d['ok'] else (40, 170, 255)
        for x, y in d['corners'].astype(int):
            cv2.circle(out, (int(x), int(y)), max(3, img.shape[1] // 400), col, -1, cv2.LINE_AA)
    return out


class CamLidarPage(QWidget):
    _done = Signal(object)

    def __init__(self, win):
        super().__init__()
        self.win, self.tap, self.settings = win, win.tap, win.settings
        st = self.st = win.camlidar_state = getattr(win, 'camlidar_state', None) or CamState()
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.busy, self.seq, self.img_t = False, None, 0.0
        self.image, self.cov = CamImage(), CoverageView()
        serials = [c['serial'] for c in self.settings.cameras]
        if st.serial not in serials:
            st.serial, st.flow = (serials[0] if serials else None), None
        self.cam = (toggles([f'ZED {s}' for s in serials], serials.index(st.serial), lambda i: self.set_camera(serials[i])) if serials
                    else L('NO CAMERA: ADD ONE ON DEVICES', 'meta', color=T['warn']))
        self.board_b, self.capture_b, self.clear_b, self.solve_b = (QPushButton(t) for t in ('Board', 'Capture', 'Clear poses', 'Solve'))
        self.accept_b, self.drop_b, self.reject_b = QPushButton('Accept'), QPushButton('Drop outliers'), QPushButton('Reject')
        for b in (self.board_b, self.capture_b, self.clear_b, self.drop_b, self.reject_b):
            b.setObjectName('outline')
        for b in (self.solve_b, self.accept_b):
            b.setObjectName('primary')
        self.auto_c, self.hes_c, self.ov_c = (QCheckBox(t) for t in ('Auto-capture a still board (1 s)', 'Add Hesai points (0.2 m origin offset)',
                                                                      'Lidar overlay on the image'))
        for c, v in ((self.auto_c, st.auto), (self.hes_c, st.hesai), (self.ov_c, st.overlay)):
            c.setChecked(v)
        self.auto_c.toggled.connect(lambda v: setattr(st, 'auto', v))
        self.hes_c.toggled.connect(self.set_hesai)
        self.ov_c.toggled.connect(lambda v: setattr(st, 'overlay', v))
        self.status = L('', 'note', wrap=True)
        self.r_corners, self.r_fit, self.r_dist, self.r_still = (L('—', 'num') for _ in range(4))
        self.poses_l = L('', 'metaw')
        self.poses_l.setTextFormat(Qt.PlainText)
        self.advice = L('', 'note', wrap=True)
        self.res_l = L('', 'metaw', wrap=True)
        self.res_l.setTextFormat(Qt.PlainText)
        left = V(self.image, self.cov, spacing=14, margins=(18, 18, 18, 14))
        left.setStretch(0, 1)
        col = V(
            V(L('Camera ↔ lidar', 'h'),
              steps('Trim the print to the pattern edge and mount it flat on a backing of that size: the lidar finds it by its size.',
                    'Hold the board still for a second at 1–3 m; auto-capture takes the pose.',
                    'Cover the whole image, tilted left/right and up/down. The maps under the image fill in.',
                    'Solve with 6 or more poses, check the overlay, then accept.'),
              H(self.cam, None, self.board_b), self.hes_c, self.status, spacing=10),
            div(),
            H(V(self.r_corners, L('CORNERS', 'meta'), spacing=2), None, V(self.r_fit, L('FIT PX', 'meta'), spacing=2), None,
              V(self.r_dist, L('METRES', 'meta'), spacing=2), None, V(self.r_still, L('STILL S', 'meta'), spacing=2)),
            H(self.capture_b, self.clear_b, None), self.auto_c,
            V(L('Poses', 'h'), self.poses_l, self.advice, spacing=6),
            div(),
            H(self.solve_b, None, self.ov_c), self.res_l, H(self.accept_b, self.drop_b, None, self.reject_b),
            None, spacing=16)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        h.addLayout(left, 1)
        h.addWidget(div(True))
        h.addWidget(panel(scrolled(col), 380, (20, 18, 6, 18)))
        self.board_b.clicked.connect(self.edit_board)
        self.capture_b.clicked.connect(lambda: self.run('cap', self.capture))
        self.clear_b.clicked.connect(self.clear)
        self.solve_b.clicked.connect(lambda: self.solve(st.drop))
        self.drop_b.clicked.connect(lambda: self.solve(sorted(set(st.drop) | set(st.flow.result['outliers']))))
        self.accept_b.clicked.connect(self.accept)
        self.reject_b.clicked.connect(self.reject)
        self._done.connect(self.on_done)
        self.tap.frame.connect(self.on_frame)
        self.timer = QTimer(self, interval=100, timeout=self.poll)
        self.refresh()

    # ---------------------------------------------------------------- camera, flow
    def showEvent(self, e):
        if self.st.serial is not None:
            CF.full_res(self.st.serial, True)  # lynx-zed switches within ~0.5 s
        self.timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        if self.st.serial is not None:
            CF.full_res(self.st.serial, False)
        super().hideEvent(e)

    def set_camera(self, serial):
        if serial == self.st.serial:
            return
        if self.st.serial is not None:
            CF.full_res(self.st.serial, False)
        self.st.serial, self.st.flow = serial, None
        if self.isVisible():
            CF.full_res(serial, True)
        self.refresh()

    def spec(self):
        return board.from_dict(self.settings.board)

    def T_lh(self):
        """Hesai -> Livox (the inverse of the stored Livox -> Hesai extrinsic), when Hesai points are wanted."""
        ext = self.tap.extrinsic
        return np.linalg.inv(to_T(ext)) if self.st.hesai and ext is not None else None

    def ensure_flow(self, intr, size):
        f = self.st.flow
        K = CF.K_of(intr)
        if f is None or f.size != size or not np.allclose(f.K, K) or f.spec != self.spec():
            self.st.flow = f = CF.Flow(self.spec(), K, size, CF.saved_T(self.st.serial), self.T_lh())
            self.st.drop = []
        return f

    def set_hesai(self, v):
        self.st.hesai = v
        if self.st.flow:
            self.st.flow.T_lh = self.T_lh()

    def edit_board(self):
        if BoardDialog(self, self.settings).exec() == QDialog.Accepted:
            self.st.flow = None  # a new board starts a new set of poses
            self.refresh()

    def clear(self):
        if self.st.flow:
            f = self.st.flow
            self.st.flow = CF.Flow(f.spec, f.K, f.size, CF.saved_T(self.st.serial), f.T_lh)
        self.st.drop = []
        self.say('Poses cleared.')
        self.refresh()

    # ---------------------------------------------------------------- inputs
    def on_frame(self, f):
        """Tap frames: Livox points back in the Livox frame (the tap fused them into the Hesai frame), Hesai into it too.
        A frame is new when the tap says one completed (`starts`): it re-sends, re-transformed, a frame still fresh."""
        if f['layers'] is None:
            return
        by = {name: xyz for name, xyz, _, _ in f['layers']}
        starts = f.get('starts') or {}
        ext = self.tap.extrinsic
        Ti = np.linalg.inv(to_T(ext)) if ext is not None else None
        pts = h = None
        if by.get('liv') is not None and starts.get('liv') and len(by['liv']):
            pts = apply(Ti, by['liv']) if Ti is not None else np.asarray(by['liv'], float)
            self.st.liv = pts
        if self.st.hesai and Ti is not None and by.get('hes') is not None and starts.get('hes') and len(by['hes']):
            h = self.st.hes = apply(Ti, by['hes'])
        elif not self.st.hesai:
            self.st.hes = None
        if self.st.flow and (pts is not None or h is not None):
            self.st.flow.lidar(time.monotonic(), np.empty((0, 3)) if pts is None else pts, h)

    def poll(self):
        st = self.st
        if self.busy or st.serial is None:
            return
        CF.full_res(st.serial, True)  # (re)asserted: cheap, and survives a lynx-zed restart clearing /dev/shm
        r = shm.latest(st.serial)
        if r is None:  # also now and then while an 8 MB frame is being written: only a lasting gap is reported
            if time.monotonic() - self.img_t > 2:
                self.image.set_image(None, f'ZED {st.serial}: NO IMAGE  ·  START THE PREVIEW ON THE LIVE TAB WITH THIS CAMERA')
            return
        self.img_t = time.monotonic()
        img, _, seq = r
        if seq == self.seq:
            return
        self.seq = seq
        intr = CF.zed_intrinsics(st.serial)
        size = (img.shape[1], img.shape[0])
        if not intr:
            return self.image.set_image(img, 'NO INTRINSICS FROM LYNX-ZED YET')
        if size != (intr['width'], intr['height']):
            return self.image.set_image(img, f"{size[0]}×{size[1]}  ·  WAITING FOR FULL RESOLUTION {intr['width']}×{intr['height']}")
        self.ensure_flow(intr, size)
        self.run('det', self.detect, img, time.monotonic())

    def run(self, tag, fn, *args):
        if self.busy or not self.st.flow:
            return
        self.busy = True
        self.refresh()
        submit(self.pool, self._done, tag, fn, *args)

    # ---------------------------------------------------------------- worker side (one job at a time)
    def detect(self, img, t):
        st, f = self.st, self.st.flow
        d = f.image(t, img)
        cap = None
        w = f.ready() if st.auto else None
        if w and t >= st.next_try:
            cap = f.capture(w)
            if cap[0] is None:
                st.next_try = t + 1.0  # a failed segmentation is retried once a second, not on every frame
        out = mark(img, d)
        pts = [p for p in (st.liv, st.hes) if p is not None]
        if st.overlay and f.T is not None and pts:  # this solve, else the saved calibration or the provisional one
            out = CF.overlay(out, np.concatenate(pts), f.T, f.K, radius=3)
        return out, d, cap

    def capture(self):
        return None, None, self.st.flow.capture()

    # ---------------------------------------------------------------- results
    def on_done(self, msg):
        tag, r = msg
        self.busy = False
        if isinstance(r, Exception):
            self.say(plain_error(r) if tag != 'solve' else str(r), 'warn')
            return self.refresh()
        if tag == 'solve':
            self.say('Solved. Check the result, then accept.', 'ok')
            return self.refresh()
        img, d, cap = r
        if d is not None:
            self.show_detection(img, d)
        if cap:
            p, why = cap
            if p is None:
                self.say(f'Not captured: {why}', 'warn')
            else:
                self.say(f"Captured pose {len(self.st.flow.poses)}: {p['n_points']} lidar points on the board.", 'ok')
        self.refresh()

    def show_detection(self, img, d):
        f = self.st.flow
        span = f.still.span()
        still = span[1] - span[0] if span and d['ok'] else 0.0
        self.r_corners.setText(f"{d['n']}/{d['n_total']}")
        self.r_fit.setText('—' if d['rms_px'] is None else f"{d['rms_px']:.2f}")
        self.r_dist.setText(f"{np.linalg.norm(CF.board_center(d['R'], d['t'], f.spec)):.2f}" if d['R'] is not None else '—')
        self.r_still.setText(f'{min(still, 9.9):.1f}' if d['ok'] else '—')
        for lab in (self.r_corners, self.r_fit, self.r_dist, self.r_still):
            tint(lab, 'ok' if d['ok'] else 'fg4')
        later = '  ·  LIDAR OVERLAY AFTER 3 TILTED POSES' if self.st.overlay and f.T is None else ''
        self.image.set_image(img, 'BOARD  ·  ' + ('OK' if d['ok'] else d['reason'].upper()) + later)

    def solve(self, drop):
        self.st.drop = list(drop)
        self.say('Solving…')
        self.run('solve', self.st.flow.solve, self.st.drop)

    def accept(self):
        st = self.st
        cam = self.settings.camera(st.serial) or {}
        try:
            CF.save(st.serial, st.flow.entry(st.serial, cam.get('resolution')))
        except OSError as e:
            return self.say(f'Could not save: {e}', 'warn')
        self.say(f'Saved to calibration.json (cameras → {st.serial}).', 'ok')
        st.flow.result = None
        self.refresh()

    def reject(self):
        self.st.flow.result = None
        self.st.drop = []
        self.say('Rejected. Nothing was saved.')
        self.refresh()

    def say(self, text, token=None):
        self.st.msg = (text, token)
        self.status.setText(text)
        tint(self.status, token)

    def refresh(self):
        st, f = self.st, self.st.flow
        self.status.setText(st.msg[0])
        tint(self.status, st.msg[1])
        poses = f.poses if f else []
        lines = []
        for i, p in enumerate(poses):
            tx, ty = CF.tilts(p['R'])
            ring = '' if p['rings'] is None else f"  {p['rings']:>2} RINGS"
            gone = '  DROPPED' if i in st.drop else ''
            lines.append(f"{i + 1:>2}  {p['n_points']:>5} PTS{ring}  {np.linalg.norm(CF.board_center(p['R'], p['t'], f.spec)):.1f} M"
                         f"  {round(tx) + 0:+d}°/{round(ty) + 0:+d}°{gone}")
        self.poses_l.setText('\n'.join(lines[-12:]) if lines else 'NO POSES YET')
        cov = f.coverage() if f else None
        self.cov.set_coverage(cov)
        self.advice.setText(cov['advice'] if cov else 'Waiting for the camera…')
        tint(self.advice, 'ok' if cov and cov['can_solve'] else None)
        res = f.result if f else None
        self.capture_b.setEnabled(bool(f) and not self.busy)
        self.clear_b.setEnabled(bool(poses))
        self.solve_b.setEnabled(bool(cov and cov['can_solve']) and not self.busy)
        self.accept_b.setEnabled(res is not None)
        self.reject_b.setEnabled(res is not None)
        self.drop_b.setEnabled(bool(res and res['outliers']))
        if res is None:
            self.res_l.setText('Solve needs 6 poses tilted both ways; 15–30 spread over the maps is better.')
            return
        from scipy.spatial.transform import Rotation
        ypr = Rotation.from_matrix(res['R']).as_euler('zyx', degrees=True)
        out = ', '.join(str(i + 1) for i in res['outliers']) or 'none'
        self.res_l.setText(
            f"LIVOX → CAMERA  ({len(res['used'])} POSES)\n"
            f"XYZ   {'   '.join(fmt(v) for v in res['t'])} m\n"
            f"YPR   {'   '.join(fmt(v, 2) + '°' for v in ypr)}\n"
            f"PLANE RMS     {np.median(res['rms_mm']):.1f} mm, worst {max(res['rms_mm']):.1f}\n"
            f"ON BOARD      {100 * min(res['inside']):.0f} % at worst pose\n"
            f"OFF BOARD     {np.median(res['reproj_px']):.1f} px in image, worst {max(res['reproj_px']):.1f}\n"
            f"OUTLIERS      {out}")
