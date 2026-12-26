"""CAMERA ↔ LIDAR mode of the Calibrate screen (logic in `camlidar_flow`): a ZED's full-resolution rectified left image
(its full-res flag is set while the page shows), ChArUco detection and the 1 s lidar accumulation run in a worker; a
still board is captured automatically (or by hand), then solve, check, accept into calibration.json `cameras`. Its state
lives on `win.camlidar_state`."""
import time

import cv2
import numpy as np
from PySide6.QtCore import Qt, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import QCheckBox, QDialog, QWidget

from ..elements import ActionBar, HeadLine, btn, check_row, disclosure
from ..live.screen import tint
from ..replay.player import submit
from ..widgets import H, L, V, segments, steps, tabular
from ..zed import shm
from . import board, camlidar_flow as CF
from .board_dialog import BoardDialog
from .engine import apply, plain_error, to_T
from .parts import CamImage, CoverageView, WayButton, pane, set_role


def fmt(v, d=3):
    return f'{v:+.{d}f}'.replace('-', '−')


class CamState:
    def __init__(self):
        self.serial = self.flow = self.liv = self.hes = None  # newest Livox / Hesai frame (both in the Livox frame), for the overlay
        self.hesai, self.overlay, self.auto = False, True, True
        self.drop, self.next_try, self.msg = [], 0.0, ('', None)
        self.how_open = self.numbers_open = self.live_open = False
        self.wanted, self.drop_before = False, []  # a solve asked for and not finished; what was dropped before it
        self.capturing = False  # a capture asked for and not finished
        self.missed = None  # why the capture a waiting solve was behind gave no pose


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
        self.queued, self.running, self.job_flow = [], None, None  # clicks waiting; the job's tag and flow
        self.no_image = True
        self.image, self.cov = CamImage(), CoverageView()
        lay = V(self.image, self.cov, spacing=10, margins=(0, 0, 0, 0))
        lay.setStretch(0, 1)
        self.setLayout(lay)
        serials = [c['serial'] for c in self.settings.cameras]
        if st.serial not in serials:
            st.serial, st.flow = (serials[0] if serials else None), None
        self.pane = self.build_pane(serials)
        self.bar = self.build_bar()
        self._done.connect(self.on_done)
        self.tap.frame.connect(self.on_frame)
        self.timer = QTimer(self, interval=100, timeout=self.poll)
        if st.capturing and st.wanted:
            st.drop = st.drop_before  # that solve is stopped below: the list must not call its poses dropped
        self.refresh()
        if st.capturing:  # asked on the screen this one replaced: whether its pose will be there can't be known
            if st.wanted:
                st.wanted = False
                self.say('The theme changed during a capture, so nothing was solved. Check the poses, capture again if '
                         'one is missing, then solve.', 'warn')
            else:
                self.say('The theme changed during a capture. Check the poses, and capture again if one is missing.',
                         'warn')
            st.capturing = False
        elif st.wanted and st.flow:  # a theme change replaced the screen that was asked: solve here
            self.solve(st.drop)

    @property
    def solving(self):
        return self.running == 'solve' or any(tag == 'solve' for tag, _, _ in self.queued)

    def build_pane(self, serials):
        st = self.st
        side, col = pane()
        self.head = HeadLine()
        self.cam = (segments([f'ZED {s}' for s in serials], serials.index(st.serial), lambda i: self.set_camera(serials[i]))
                    if serials else QWidget())
        self.board_l = L('', 'meta', wrap=True)
        self.board_b = btn('Board…', tip='The printed board: its size, markers and paper, and a PDF to print')
        self.hes_c, self.auto_c, self.ov_c = (QCheckBox(t) for t in (
            'Add Hesai points (0.2 m origin offset)', 'Auto-capture a still board (1 s)', 'Lidar overlay on the image'))
        for c, v in ((self.auto_c, st.auto), (self.hes_c, st.hesai), (self.ov_c, st.overlay)):
            c.setChecked(v)
        self.auto_c.toggled.connect(lambda v: setattr(st, 'auto', v))
        self.hes_c.toggled.connect(self.set_hesai)
        self.ov_c.toggled.connect(lambda v: setattr(st, 'overlay', v))
        self.status = L('', 'note', wrap=True)

        self.seen = {'corners': check_row('off', 'Board corners'), 'fit': check_row('off', 'Corner fit'),
                     'dist': check_row('off', 'Distance'), 'still': check_row('off', 'Held still')}
        self.seen['fit'].setToolTip(f'How far the found corners are from a flat board, in pixels (at most {CF.MAX_RMS_PX:g})')
        self.r_corners, self.r_fit, self.r_dist, self.r_still = (r.value_l for r in self.seen.values())
        for row in self.seen.values():
            row.set('off', 'Not yet')
        live = QWidget()
        live.setLayout(V(*self.seen.values(), spacing=0, margins=(0, 0, 0, 0)))

        self.gap, self.on_b = check_row('info', 'Gap to the board'), check_row('info', 'Points on the board')
        self.off_b, self.odd = check_row('info', 'Outside the board in the image'), check_row('info', 'Poses that do not fit')
        self.gap.setToolTip('The median over the poses of how far the lidar points are from the board plane')
        self.on_b.setToolTip('The share of lidar points that fall on the board, in the pose where it is lowest')
        self.off_b.setToolTip('How far the projected points reach outside the board the camera sees (95th percentile)')
        self.results = QWidget()
        self.results.setLayout(V(self.gap, self.on_b, self.off_b, self.odd, spacing=0, margins=(0, 0, 0, 0)))
        self.res_l = tabular(L('', 'note', wrap=True))
        self.res_l.setTextFormat(Qt.PlainText)
        self.res_l.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.numbers = disclosure('All numbers', self.res_l)

        self.poses_l = tabular(L('', 'note', wrap=True))
        self.poses_l.setTextFormat(Qt.PlainText)
        self.advice = L('', 'meta', wrap=True)
        self.clear_b = btn('Clear poses', 'quiet', 'trash')
        self.more_b = btn('Capture', tip='Take another pose')  # the bar's Capture, once a result has the bar
        poses = QWidget()
        poses.setLayout(V(L('Poses', 'h'), self.advice, self.poses_l, H(self.more_b, self.clear_b, None), spacing=6,
                          margins=(0, 0, 0, 0)))
        how = steps('Trim the print to the pattern edge and mount it flat on a backing of that size: the lidar finds it '
                    'by its size.',
                    'Hold the board still for a second at 1–3 m; auto-capture takes the pose.',
                    'Cover the whole image, tilted left/right and up/down. The maps under the image fill in.',
                    'Solve with 6 or more poses, check the overlay, then use it.')
        self.how = disclosure('How to take good poses', how)

        cam = V(self.cam, H(self.board_l, self.board_b), spacing=8, margins=(0, 0, 0, 0))
        cam.setStretch(1, 0)
        cam.itemAt(1).layout().setStretch(0, 1)
        col.addWidget(self.head)
        col.addLayout(cam)
        # the figures of the board in view: in the column while collecting, folded under the result once there is one
        self.live, self.live_slot, live_body = live, QWidget(), QWidget()
        self.live_slot.setLayout(V(live, spacing=0, margins=(0, 0, 0, 0)))
        live_body.setLayout(V(spacing=0, margins=(0, 0, 0, 0)))
        self.live_disc = disclosure('Board in view now', live_body)
        for w in (self.status, self.results, self.numbers, self.live_disc, self.live_slot, poses, self.auto_c,
                  self.hes_c, self.ov_c, self.how):
            col.addWidget(w)
        col.addStretch(1)
        self.live_disc.set_open(st.live_open)
        self.live_disc.button.toggled.connect(lambda on: setattr(st, 'live_open', on))
        self.how.set_open(st.how_open)
        self.numbers.set_open(st.numbers_open)
        self.how.button.toggled.connect(lambda on: setattr(st, 'how_open', on))
        self.numbers.button.toggled.connect(lambda on: setattr(st, 'numbers_open', on))
        self.board_b.clicked.connect(self.edit_board)
        self.clear_b.clicked.connect(self.clear)
        return side

    def build_bar(self):
        bar = ActionBar()
        self.way = WayButton(self.win)
        self.capture_b = btn('Capture', large=True)
        self.solve_b = btn('Solve', large=True)
        self.drop_b = btn('Drop outliers', large=True, tip='Solve again without the poses that do not fit')
        self.reject_b = btn('Discard it', large=True)
        self.accept_b = btn('Use it', 'primary', 'check', large=True, tip='Save this camera alignment to calibration.json')
        bar.add(self.way.button, self.capture_b, self.solve_b, self.drop_b, self.reject_b, self.accept_b)
        st = self.st
        for b in (self.capture_b, self.more_b):
            b.clicked.connect(lambda: self.run('cap', self.capture))
        self.solve_b.clicked.connect(lambda: self.solve(st.drop))
        self.drop_b.clicked.connect(lambda: self.solve(sorted(set(st.drop) | set(st.flow.result['outliers']))))
        self.accept_b.clicked.connect(self.accept)
        self.reject_b.clicked.connect(self.reject)
        return bar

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
        self.drop_queued()
        self.no_image = True
        self.image.set_image(None, f'ZED {serial}: waiting for its image')
        for row in self.seen.values():
            row.set('off', 'Not yet')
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
            self.drop_queued()
            self.refresh()

    def clear(self):
        if self.st.flow:
            f = self.st.flow
            self.st.flow = CF.Flow(f.spec, f.K, f.size, CF.saved_T(self.st.serial), f.T_lh)
        self.st.drop = []
        self.drop_queued()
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
                self.image.set_image(None, f'ZED {st.serial}: no image. Start the preview on the Record screen with this '
                                           'camera.')
                if not self.no_image:
                    self.no_image = True
                    self.refresh()
            return
        self.img_t = time.monotonic()
        if self.no_image:
            self.no_image = False
            self.refresh()
        img, _, seq = r
        if seq == self.seq:
            return
        self.seq = seq
        intr = CF.zed_intrinsics(st.serial)
        size = (img.shape[1], img.shape[0])
        if not intr:
            return self.image.set_image(img, 'No intrinsics from lynx-zed yet')
        if size != (intr['width'], intr['height']):
            return self.image.set_image(img, f"{size[0]}×{size[1]}: waiting for full resolution {intr['width']}×{intr['height']}")
        self.ensure_flow(intr, size)
        self.run('det', self.detect, img, time.monotonic())

    def run(self, tag, fn, *args):
        """One job at a time. A detection runs all the while: a click that meets one waits its turn, in click order."""
        if not self.st.flow:
            return
        if tag == 'cap':
            self.st.capturing = True
        if self.busy:
            if tag != 'det' and all(t != tag for t, _, _ in self.queued):
                self.queued.append((tag, fn, args))
                self.refresh()
            return
        self.busy, self.running, self.job_flow = True, tag, self.st.flow
        if tag != 'det':
            self.refresh()
        submit(self.pool, self._done, tag, fn, *args)

    def drop_queued(self):
        """The poses these clicks were for are gone."""
        if self.st.wanted:
            self.say('The solve was dropped. Nothing was saved.', 'warn')
        self.queued, self.running, self.st.wanted, self.st.capturing = [], None, False, False
        self.st.missed = None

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
        if self.win.stack.widget(2).cam_page is not self:  # replaced by a theme change: the new page carries on
            return
        tag, r = msg
        self.busy, self.running = False, None
        if tag == 'cap' and all(t != 'cap' for t, _, _ in self.queued):
            self.st.capturing = False
        if self.job_flow is not None and self.job_flow is not self.st.flow:
            pass  # for a camera, board or set of poses that has gone meanwhile
        elif tag == 'solve':
            self.st.wanted, missed, self.st.missed = False, self.st.missed, None
            if isinstance(r, Exception):
                self.st.drop = self.st.drop_before  # the result shown is still the one solved with these
                self.say(str(r), 'warn')
            elif missed:
                self.say(f'Solved without the last capture: {missed}', 'warn')
            else:
                self.say('Solved. Check the result, then use it.', 'ok')
        elif isinstance(r, Exception):
            self.say(plain_error(r), 'warn')
            if tag == 'cap':
                self.missed_capture(plain_error(r))
        else:
            img, d, cap = r
            if d is not None:
                self.show_detection(img, d)
            if cap:
                p, why = cap
                if p is None:
                    self.say(f'Not captured: {why}', 'warn')
                    if tag == 'cap':
                        self.missed_capture(why)
                else:
                    self.say(f"Captured pose {len(self.st.flow.poses)}: {p['n_points']} lidar points on the board.", 'ok')
        if self.queued:
            tag, fn, args = self.queued.pop(0)
            self.run(tag, fn, *args)
        self.refresh()

    def missed_capture(self, why):
        """A Capture gave no pose: a solve waiting behind it says so with its result."""
        if any(tag == 'solve' for tag, _, _ in self.queued):
            self.st.missed = why

    def show_detection(self, img, d):
        f = self.st.flow
        span = f.still.span()
        still = span[1] - span[0] if span and d['ok'] else 0.0
        state = 'ok' if d['ok'] else 'warn' if d['n'] else 'off'
        dist = f"{np.linalg.norm(CF.board_center(d['R'], d['t'], f.spec)):.2f}\u00a0m" if d['R'] is not None else 'Not yet'
        self.seen['corners'].set(state, f"{d['n']} of {d['n_total']}")
        self.seen['fit'].set(state if d['rms_px'] is not None else 'off',
                             'Not yet' if d['rms_px'] is None else f"{d['rms_px']:.2f}\u00a0px")
        self.seen['dist'].set('info' if d['R'] is not None else 'off', dist)
        self.seen['still'].set('ok' if still >= CF.STILL_S else 'info' if d['ok'] else 'off',
                               f'{min(still, 9.9):.1f}\u00a0s' if d['ok'] else 'Not yet')
        later = '. Lidar overlay after 3 tilted poses' if self.st.overlay and f.T is None else ''
        self.image.set_image(img, ('Board found' if d['ok'] else f"Board: {d['reason']}") + later)

    def solve(self, drop):
        if not self.st.wanted:
            self.st.drop_before = self.st.drop
        self.st.drop = list(drop)
        self.say('Solving…')
        if self.st.flow:
            self.st.wanted = True
            self.run('solve', self.st.flow.solve, self.st.drop)

    def accept(self):
        st = self.st
        if not (st.flow and st.flow.result):
            return
        cam = self.settings.camera(st.serial) or {}
        try:
            CF.save(st.serial, st.flow.entry(st.serial, cam.get('resolution')))
        except OSError as e:
            self.say(f'Could not save: {e}', 'warn')
            return self.refresh()
        self.say(f'Saved to calibration.json (cameras → {st.serial}).', 'ok')
        st.flow.result = None
        self.refresh()

    def reject(self):
        if self.st.flow:
            self.st.flow.result = None
        self.st.drop = []
        self.say('Discarded. Nothing was saved.')
        self.refresh()

    def say(self, text, token=None):
        self.st.msg = (text, token)
        self.status.setText(text)
        self.status.setVisible(bool(text))
        tint(self.status, token)

    def refresh(self):
        st, f = self.st, self.st.flow
        self.status.setText(st.msg[0])
        self.status.setVisible(bool(st.msg[0]))
        tint(self.status, st.msg[1])
        poses = f.poses if f else []
        lines = []
        for i, p in enumerate(poses):
            tx, ty = CF.tilts(p['R'])
            ring = '' if p['rings'] is None else f", {p['rings']} rings"
            gone = ', dropped' if i in st.drop else ''
            lines.append(f"{i + 1}.  {p['n_points']:,} points{ring}, {np.linalg.norm(CF.board_center(p['R'], p['t'], f.spec)):.1f} m, "
                         f"tilt {round(tx) + 0:+d}° and {round(ty) + 0:+d}°{gone}")
        self.poses_l.setText('\n'.join(lines) if lines else 'No poses yet')
        cov = f.coverage() if f else None
        self.cov.set_coverage(cov)
        advice = cov['advice'] if cov else 'Waiting for the camera…' if self.no_image else 'Getting the camera ready…'
        self.advice.setText(advice[:1].upper() + advice[1:])
        tint(self.advice, 'ok' if cov and cov['can_solve'] else None)
        sp = self.spec()
        self.board_l.setText(f'{sp.squares_x} × {sp.squares_y} squares of {sp.square_mm:g}\u00a0mm, {self.settings.board_paper}')
        res = f.result if f else None
        ready = bool(cov and cov['can_solve'])
        for b in (self.capture_b, self.more_b):
            b.setEnabled(bool(f) and not self.solving)
        self.clear_b.setEnabled(bool(poses) and not self.solving)
        self.solve_b.setEnabled(ready and not self.solving)
        self.accept_b.setEnabled(res is not None and not self.solving)
        self.reject_b.setEnabled(res is not None and not self.solving)
        self.drop_b.setEnabled(bool(res and res['outliers']) and not self.solving)
        self.refresh_figures(res)
        self.refresh_step(poses, ready, res)

    def refresh_figures(self, res):
        self.results.setVisible(res is not None)
        self.numbers.setVisible(res is not None)
        home = self.live_disc.widget if res is not None else self.live_slot
        if self.live.parentWidget() is not home:
            home.layout().addWidget(self.live)
        self.live_slot.setVisible(res is None)
        self.live_disc.setVisible(res is not None)
        if res is None:
            self.res_l.setText('Solve needs 6 poses tilted both ways; 15–30 spread over the maps is better.')
            return
        from scipy.spatial.transform import Rotation
        ypr = Rotation.from_matrix(res['R']).as_euler('zyx', degrees=True)
        out = ', '.join(str(i + 1) for i in res['outliers'])
        rms, inside, off = np.median(res['rms_mm']), 100 * min(res['inside']), np.median(res['reproj_px'])
        self.gap.set('info', f'{rms:.1f}\u00a0mm', f"Worst pose {max(res['rms_mm']):.1f}\u00a0mm")
        self.on_b.set('info', f'{inside:.0f}%', 'In the worst pose')
        self.off_b.set('info', f'{off:.1f}\u00a0px', f"Worst pose {max(res['reproj_px']):.1f}\u00a0px")
        self.odd.set('warn' if out else 'ok', f'Pose {out}' if out else 'None')
        self.res_l.setText(
            f"Livox to camera ({len(res['used'])} poses)\n"
            f"XYZ {', '.join(fmt(v) for v in res['t'])} m\n"
            f"Yaw, pitch, roll {', '.join(fmt(v, 2) + '°' for v in ypr)}\n"
            f"Plane RMS {rms:.1f} mm, worst {max(res['rms_mm']):.1f}\n"
            f"On the board {inside:.0f}% in the worst pose\n"
            f"Off the board {off:.1f} px in the image, worst {max(res['reproj_px']):.1f}\n"
            f"Outliers {out or 'none'}")

    def refresh_step(self, poses, ready, res):
        """The headline, the bar and which of its buttons is the main one: the step the calibration is at."""
        st, n = self.st, len(poses)
        readying = st.flow is None and not self.no_image  # the preview runs; intrinsics or full size are not here
        waiting = st.flow is None or (self.no_image and res is None and not ready)
        way = None
        if st.serial is None:
            head = 'warn', 'No camera', 'Add one on the Connect screen.'
            bar, way = ('No camera to calibrate', 'Add one on the Connect screen.'), ('Go to Connect', 4)
        elif self.solving:
            head = 'none', 'Solving…', f'From {n - len(st.drop)} poses.'
            bar = 'Solving…', 'Nothing is saved yet.'
        elif res is not None:
            new = n - len(res['used']) - len(st.drop)
            if res['outliers']:
                head = 'warn', 'Some poses do not fit', 'Drop the outliers to solve without them.'
            else:
                head = 'none', f"Solved from {len(res['used'])} poses", (
                    'Check that the lidar overlay sits on the image, then use it.' if st.overlay else
                    'Turn on the lidar overlay to check it before you use it.')
            if new > 0:
                head = head[0], head[1], f"{new} pose{'s were' if new > 1 else ' was'} taken after this solve: solve again to include {'them' if new > 1 else 'it'}."
            bar = 'Use this camera alignment?', 'Nothing changes until you accept.'
        elif readying:
            head = 'none', 'Getting the camera ready', 'Waiting for its calibration data and full resolution.'
            bar = 'Getting the camera ready', 'Capture works once it is.'
        elif waiting:
            head = 'none', 'Waiting for the camera', 'Start the preview on the Record screen with this camera.'
            bar, way = ('Waiting for the camera', 'Capture works once its image is here.'), ('Go to Record', 0)
        elif ready:
            head = 'none', 'Ready to solve', f'{n} poses. 15 to 30, spread over the maps, is better.' if n < CF.RECOMMEND[0] else f'{n} poses.'
            bar = 'Solve the alignment?', 'Nothing is saved until you use the result.'
        else:
            head = 'none', 'Collect poses', (f'{n} of at least {CF.MIN_POSES}, tilted both ways.' if n < CF.MIN_POSES else
                                             'Tilt the board more, left/right and up/down.')
            bar = 'Capture the board', ('Hold it still for a second: auto-capture takes the pose.' if st.auto else
                                        'Hold it still, then press Capture.')
        self.head.set(*head)
        if res is not None and st.msg[0].startswith('Could not save'):
            bar = bar[0], st.msg[0]  # a failed save, said where the button is
        self.bar.set_text(*bar)
        self.way.lead(*(way or (None,)))
        set_role(self.capture_b, 'primary' if not ready else 'outline')
        self.capture_b.setVisible(res is None)  # with a result the bar is full: the pane's button takes over
        self.more_b.setVisible(res is not None)
        odd = bool(res and res['outliers'])  # the filled button is the safer choice
        set_role(self.drop_b, 'primary' if odd else 'outline')
        set_role(self.accept_b, 'outline' if odd else 'primary', 'check')
        set_role(self.solve_b, 'primary' if ready and res is None else 'quiet')
        self.solve_b.setText('Solve again' if res is not None else 'Solve')
        self.solve_b.setVisible(ready or res is not None)
        for b in (self.reject_b, self.accept_b):
            b.setVisible(res is not None)
        self.drop_b.setVisible(bool(res and res['outliers']))
