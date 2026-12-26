"""Camera–lidar workflow (calib/camlidar_flow.py): ChArUco pose from a rendered image, stillness, coverage, the whole
capture -> solve -> save path on synthetic data, and calibration.json keeping the lidar extrinsic."""
import json
import time

import cv2
import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from lynx_studio import calibration
from lynx_studio.calib import board, camlidar_flow as F

SPEC = board.default_spec('A3')  # 7x5, 51 mm squares
SIZE = (2208, 1242)  # HD2K
K = np.array([[1060.0, 0, 1104], [0, 1060, 621], [0, 0, 1]])
PPM = 8  # board image px per mm
BOARD_IMG = board.render_png(SPEC, PPM)


def pose(yaw_deg, pitch_deg, roll_deg, centre):
    """Board pose in the camera with its centre at `centre` (m); 0/0/0 faces the camera."""
    R = Rotation.from_euler('yxz', [yaw_deg, pitch_deg, roll_deg], degrees=True).as_matrix()
    t = np.asarray(centre, float) - R @ [board.width_m(SPEC) / 2, board.height_m(SPEC) / 2, 0]
    return R, t


def render(R, t, noise=2.0, seed=0, ss=3):
    """The board seen by a pinhole camera at pose (R, t): the board PNG warped by K [r1 r2 t] at `ss`x supersampling,
    then area-averaged down (a plain warp aliases the 12x minification and biases the corners)."""
    s = 1 / (PPM * 1000)
    S = np.array([[s, 0, s / 2], [0, s, s / 2], [0, 0, 1]])  # board px centre -> board metres
    up = np.diag([ss, ss, 1.0]) @ np.array([[1, 0, 0.5], [0, 1, 0.5], [0, 0, 1]]) @ K @ np.column_stack([R[:, 0], R[:, 1], t]) @ S
    up[:2] -= 0.5 * up[2]  # image px centre convention at the supersampled scale
    big = cv2.warpPerspective(BOARD_IMG, up, (SIZE[0] * ss, SIZE[1] * ss), flags=cv2.INTER_LINEAR, borderValue=200)
    img = cv2.resize(big, SIZE, interpolation=cv2.INTER_AREA)
    img = cv2.GaussianBlur(img, (3, 3), 0.7).astype(float) + np.random.default_rng(seed).normal(0, noise, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


def err(R, t, R0, t0):
    return F.angle_deg(R, R0), float(np.linalg.norm(np.ravel(t) - t0))


@pytest.mark.parametrize('angles,centre', [((25, 20, 0), (0.1, -0.1, 1.0)), ((30, -20, 10), (0.3, -0.2, 2.0)), ((-35, 25, -5), (-0.3, 0.2, 2.3))])
def test_detect_recovers_board_pose(angles, centre):
    R0, t0 = pose(*angles, centre)
    d = F.detect(render(R0, t0), SPEC, K)
    assert d['ok'], d['reason']
    a, m = err(d['R'], d['t'], R0, t0)
    assert a < 0.3 and m < 0.003, (a, m)
    assert d['rms_px'] < 1.0 and d['n'] >= 0.5 * d['n_total']


def test_detect_no_board_and_partial_board():
    d = F.detect(np.full((SIZE[1], SIZE[0], 3), 90, np.uint8), SPEC, K)
    assert not d['ok'] and d['reason'] == 'no board' and d['R'] is None
    R0, t0 = pose(20, 0, 0, (1.07, 0, 1.0))  # mostly off the right edge
    d = F.detect(render(R0, t0), SPEC, K)
    assert not d['ok'] and 'corners' in d['reason']
    R0, t0 = pose(0, 0, 0, (0, 0, 1.6))  # square on to the camera: IPPE's two solutions fit equally well
    d = F.detect(render(R0, t0), SPEC, K)
    assert not d['ok'] and 'ambiguous' in d['reason']


def test_stillness_and_reset():
    s = F.Stillness()
    R = np.eye(3)
    rng = np.random.default_rng(1)
    for i in range(11):  # 1.0 s at 10 Hz with 0.5 mm jitter
        s.add(i * 0.1, R, [0, 0, 2] + rng.normal(0, 0.0003, 3))
    assert s.window() is not None and s.window()[1] - s.window()[0] >= 1.0
    Rm, tm = s.mean(0, 1.0)
    assert np.allclose(Rm, R) and abs(tm[2] - 2) < 0.0003
    s.add(1.1, Rotation.from_euler('x', 3, degrees=True).as_matrix(), [0, 0, 2])  # turned 3°: the still span restarts
    assert s.window() is None
    s.add(1.2, R, [0, 0, 2.02])
    assert s.window() is None
    s = F.Stillness()
    for i in range(12):  # 1° and 2 mm jitter (an A4 board at 1-2 m) and one missed frame: still
        if i != 5:
            s.add(i * 0.1, Rotation.from_euler('x', (-1) ** i * 0.5, degrees=True).as_matrix(), [0, 0, 2 + (-1) ** i * 0.001])
    assert s.window() is not None
    s.add(2.0, R, [0, 0, 2])  # after a 0.9 s gap the span restarts
    assert s.window() is None


def test_coverage_bins_and_spread():
    poses = [dict(zip('Rt', pose(y, p, 0, (0, 0, d)))) for y, p, d in ((0, 0, 1.5), (30, 0, 2.5), (-30, 0, 4.0))]
    c = F.coverage(poses, K, SIZE, SPEC)
    assert c['tilt'][1].tolist() == [1, 1, 1] and c['tilt'].sum() == 3  # all in the middle up/down row
    assert c['dist'].tolist() == [1, 1, 1] and c['image'][1, 1] == 3
    assert not c['can_solve']
    poses += [dict(zip('Rt', pose(y, p, 0, (x, yy, 2.5)))) for y, p, x, yy in ((0, 30, -1.0, -0.55), (0, -30, 1.0, 0.55), (20, 20, 0, 0))]
    c = F.coverage(poses, K, SIZE, SPEC)
    assert c['can_solve'] and c['spread'] >= F.SPREAD and c['image'][0, 0] == 1 and c['image'][2, 2] == 1
    flat = [dict(zip('Rt', pose(y, 0, 0, (0, 0, 2)))) for y in (-30, -20, -10, 10, 20, 30)]  # only left/right
    assert not F.coverage(flat, K, SIZE, SPEC)['can_solve']


# lidar: x forward, y left, z up; camera: x right, y down, z forward. Lidar -> camera, slightly off the ideal mount.
T_TRUE = np.eye(4)
T_TRUE[:3, :3] = Rotation.from_euler('xyz', [1.5, -2.0, 0.8], degrees=True).as_matrix() @ np.array([[0, -1, 0], [0, 0, -1], [1, 0, 0]])
T_TRUE[:3, 3] = [0.06, -0.11, 0.03]


def lidar_cloud(R, t, rng, n_board=600):
    """Board points (plus a white paper margin) and a floor and wall, in the lidar frame, with 1 cm range noise."""
    W, H = board.width_m(SPEC), board.height_m(SPEC)
    b = np.column_stack([rng.uniform(-0.01, W + 0.01, n_board), rng.uniform(-0.01, H + 0.01, n_board), np.zeros(n_board)])
    cam = b @ R.T + t
    floor = np.column_stack([rng.uniform(0.5, 6, 3000), rng.uniform(-3, 3, 3000), np.full(3000, -1.2)])
    wall = np.column_stack([np.full(2000, 7.0), rng.uniform(-3, 3, 2000), rng.uniform(-1.2, 2, 2000)])
    Ti = np.linalg.inv(T_TRUE)
    pts = np.vstack([F.apply_T(Ti, cam), floor, wall])
    r = np.linalg.norm(pts, axis=1, keepdims=True)
    return pts + pts / r * rng.normal(0, 0.01, (len(pts), 1))


def test_flow_end_to_end_capture_solve_save(xdg, tmp_path):
    rng = np.random.default_rng(3)
    flow = F.Flow(SPEC, K, SIZE)
    views = [(25, 20, 0, (0, 0, 1.6)), (30, 0, 0, (0.4, 0, 2.2)), (-30, 0, 5, (-0.4, 0.1, 2.0)), (0, 30, 0, (0, 0.3, 2.3)),
             (0, -30, 0, (0, -0.3, 2.2)), (25, 25, -5, (0.5, -0.2, 2.4)), (-25, -25, 0, (-0.5, 0.25, 1.8)), (20, -25, 10, (0.2, 0.3, 1.2))]
    t = 0.0
    for k, (yaw, pitch, roll, c) in enumerate(views):
        R0, t0 = pose(yaw, pitch, roll, c)
        img = render(R0, t0, seed=k)
        for i in range(13):  # 1.2 s: still board at 10 Hz, one lidar frame per camera frame
            flow.lidar(t, lidar_cloud(R0, t0, rng, 60))
            d = flow.image(t, img)
            t += 0.1
        assert d['ok'], d['reason']
        w = flow.ready()
        assert w is not None
        p, why = flow.capture(w)
        assert p is not None, why
        assert flow.ready() is None  # the same pose is not captured twice
        assert p['n_points'] >= F.MIN_POINTS and p['rings'] is None
        t += 2.0  # the board moves on
    cov = flow.coverage()
    assert cov['can_solve'], cov['advice']
    res = flow.solve()
    rot = F.angle_deg(res['T'][:3, :3], T_TRUE[:3, :3])
    trans = np.linalg.norm(res['T'][:3, 3] - T_TRUE[:3, 3])
    print(f'synthetic camera-lidar: rotation error {rot:.3f}°, translation error {trans * 1000:.1f} mm, '
          f"plane rms {np.median(res['rms_mm']):.1f} mm, outside board {max(res['reproj_px']):.1f} px")
    assert rot < 0.3 and trans < 0.01
    assert max(res['reproj_px']) < 10 and not res['outliers']  # the 1 cm paper margin and range noise
    bad = np.eye(4)
    bad[:3, :3] = Rotation.from_euler('y', 3, degrees=True).as_matrix()
    assert F.reproj_px(bad @ res['T'], K, flow.poses[0], SPEC) > 20  # a 3° error pushes points off the board
    # save next to an existing lidar extrinsic, and a later lidar calibration keeps the camera
    lid = calibration.save_new({'x': 0.1, 'y': 0.2, 'z': 0.3, 'roll': 0.0, 'pitch': 0.01, 'yaw': 1.0}, {'fitness_10cm': 0.9})
    F.save(32957407, flow.entry(32957407, 'HD2K'))
    raw = json.loads((xdg / 'lynx-studio' / 'calibration.json').read_text())
    assert {k: raw[k] for k in calibration.KEYS} == {k: lid[k] for k in calibration.KEYS} and raw['metrics'] == lid['metrics']
    cam = raw['cameras']['32957407']
    assert cam['frame'].startswith('zed_left_rectified') and cam['lidar_frame'] == 'livox' and cam['n_poses'] == len(views)
    assert cam['intrinsics']['fx'] == 1060 and cam['board']['squares_x'] == 7 and cam['resolution'] == 'HD2K'
    assert np.allclose(F.saved_T(32957407), res['T'], atol=1e-6)
    assert calibration.load_latest()['yaw'] == 1.0
    calibration.save_new({**lid, 'yaw': 2.0}, {})
    assert F.saved_T('32957407') is not None and calibration.load_latest()['yaw'] == 2.0


def test_outlier_pose_dropped_and_resolved(xdg):
    rng = np.random.default_rng(5)
    flow = F.Flow(SPEC, K, SIZE)
    for k, (yaw, pitch, c) in enumerate(((0, 0, 1.6), (30, 0, 2.2), (-30, 0, 2.0), (0, 30, 2.5), (0, -30, 2.4), (25, 25, 3.0), (-25, -25, 1.8))):
        R0, t0 = pose(yaw, pitch, 0, (0.2 * (k % 3 - 1), 0.1 * (k % 2), c))
        pts = lidar_cloud(R0, t0, rng, 600)[:600]
        if k == 3:
            pts = pts * 1.05  # a pose whose lidar points are ~12 cm farther (the board moved)
        flow.poses.append({'R': R0, 't': t0, 'points': pts, 'n_points': 600, 'rings': None})
    res = flow.solve()
    assert res['outliers'] == [3]
    res = flow.solve(drop=res['outliers'])
    assert res['used'] == [0, 1, 2, 4, 5, 6] and F.angle_deg(res['T'][:3, :3], T_TRUE[:3, :3]) < 0.3


def test_hesai_rings_and_overlay():
    T_lh = np.eye(4)
    T_lh[:3, 3] = [0, 0, 0.2]  # Hesai 0.2 m below the Livox: Hesai -> Livox
    el = np.radians([-1.0, 0.0, 1.0, 2.0])
    hes = np.array([[3 * np.cos(e), y, 3 * np.sin(e)] for e in el for y in np.linspace(-0.2, 0.2, 10)])
    assert F.rings(F.apply_T(T_lh, hes), T_lh) == 4
    img = np.zeros((100, 200, 3), np.uint8)
    T = np.eye(4)
    T[:3, :3] = np.array([[0, -1, 0], [0, 0, -1], [1, 0, 0]])
    Kp = np.array([[100.0, 0, 100], [0, 100, 50], [0, 0, 1]])
    out = F.overlay(img, np.array([[2.0, 0, 0], [8.0, 0.5, 0], [-2.0, 0, 0]]), T, Kp)
    assert out[50, 100].any() and out[50, 93].any() and not img.any()  # near and far drawn, behind skipped, input untouched
    assert not np.array_equal(out[50, 100], out[50, 93])  # coloured by range
    assert np.allclose(F.K_of({'fx': 1000, 'fy': 1000, 'cx': 960, 'cy': 540, 'width': 1920, 'height': 1080}, (960, 540))[:2], [[500, 0, 480], [0, 500, 270]])


def _wait(qapp, page, secs=10):
    import time
    end = time.monotonic() + secs
    while (page.busy or page.pool.activeThreadCount()) and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    qapp.processEvents()


def calib_page(qapp, xdg, monkeypatch, img):
    from lynx_studio.calib import screen as S
    from lynx_studio.main_window import MainWindow
    from lynx_studio.settings import Settings

    s = Settings()
    s.cameras = [{'serial': 32957407, 'resolution': 'HD2K', 'fps': 15, 'enabled': True}]
    s.board = board.asdict(SPEC)
    intr = {'fx': K[0, 0], 'fy': K[1, 1], 'cx': K[0, 2], 'cy': K[1, 2], 'width': SIZE[0], 'height': SIZE[1], 'baseline_m': 0.12}
    seq = iter(range(2, 10**6, 2))
    monkeypatch.setattr(S.shm, 'latest', lambda serial: (img, 0, next(seq)))
    monkeypatch.setattr(F, 'zed_intrinsics', lambda serial: intr)
    flags = []
    monkeypatch.setattr(F, 'full_res', lambda serial, on: flags.append((serial, on)))
    win = MainWindow(s)
    scr = win.findChildren(S.CalibScreen)[0]
    return win, scr, scr.cam_page, flags


def test_calibrate_screen_camera_mode(qapp, xdg, monkeypatch):
    from lynx_studio.calib.engine import apply, to_T

    R0, t0 = pose(25, 20, 0, (0.1, -0.1, 1.5))
    win, scr, page, flags = calib_page(qapp, xdg, monkeypatch, cv2.cvtColor(render(R0, t0), cv2.COLOR_GRAY2BGR))
    assert scr.pages.currentIndex() == 0 and scr.run_btn.text().strip() == 'Start calibration'  # lidar-lidar stays the default
    win.show()
    win.go(2)
    scr.mode.group.button(1).click()
    assert scr.pages.currentIndex() == 1 and win.calib_mode == 1 and (32957407, True) in flags
    page.poll()
    _wait(qapp, page)
    assert page.r_corners.text() == '24 of 24' and page.st.flow is not None and 'Board found' in page.image.text
    assert not page.solve_b.isEnabled() and page.poses_l.text() == 'No poses yet'
    # tap frames: the Livox layer arrives fused into the Hesai frame; the page takes it back to the Livox frame
    ext = {'x': 0.1, 'y': -0.05, 'z': 0.2, 'roll': 0.01, 'pitch': -0.02, 'yaw': 0.5}
    win.tap.extrinsic = ext
    liv = np.random.default_rng(0).uniform(-3, 3, (50, 3))
    fused = lambda: apply(to_T(ext), liv).astype(np.float32)  # a fresh array each time, as the tap re-sends a fresh frame
    page.on_frame({'layers': [('liv', fused(), None, None)], 'starts': {'hes': [], 'liv': [7]}})
    assert np.allclose(page.st.liv, liv, atol=1e-5) and len(page.st.flow.acc.frames) == 1
    page.on_frame({'layers': [('liv', fused(), None, None), ('hes', fused(), None, None)], 'starts': {'hes': [8], 'liv': []}})
    page.on_frame({'layers': None, 'starts': {'hes': [], 'liv': []}})
    assert len(page.st.flow.acc.frames) == 1  # the re-sent Livox frame and a Hesai frame (Hesai off) add nothing
    page.hes_c.setChecked(True)
    page.on_frame({'layers': [('liv', fused(), None, None), ('hes', fused(), None, None)], 'starts': {'hes': [9], 'liv': []}})
    f = page.st.flow.acc.frames[-1]
    assert len(page.st.flow.acc.frames) == 2 and len(f[1]) == 0 and np.allclose(f[2], liv, atol=1e-5)  # Hesai alone, into the Livox frame
    assert np.allclose(page.st.hes, liv, atol=1e-5)  # kept for the overlay too
    page.hes_c.setChecked(False)
    page.on_frame({'layers': [('liv', fused(), None, None)], 'starts': {'hes': [], 'liv': []}})
    assert page.st.hes is None
    # poses, a solve and the overlay
    rng = np.random.default_rng(2)
    for yaw, pitch, c in ((25, 20, 1.6), (30, 0, 2.2), (-30, 0, 2.0), (0, 30, 2.3), (0, -30, 2.2), (25, 25, 2.4), (-25, -25, 1.8)):
        R1, t1 = pose(yaw, pitch, 0, (0.1, 0, c))
        page.st.flow.poses.append({'R': R1, 't': t1, 'points': lidar_cloud(R1, t1, rng, 400)[:400], 'n_points': 400, 'rings': None})
    page.refresh()
    assert page.solve_b.isEnabled() and len(page.poses_l.text().splitlines()) == 7
    page.solve_b.click()
    _wait(qapp, page)
    assert page.accept_b.isEnabled() and 'Livox to camera' in page.res_l.text(), page.status.text()
    page.accept_b.click()
    assert F.saved_T(32957407) is not None and 'Saved' in page.status.text() and not page.accept_b.isEnabled()
    win.build('White')  # a theme rebuild keeps the mode and poses
    scr2 = win.stack.widget(2)
    assert scr2.pages.currentIndex() == 1 and len(scr2.cam_page.st.flow.poses) == 7
    scr2.mode.group.button(0).click()
    assert (32957407, False) in flags
    win.close()


def test_lidar_history_still_marks_active_after_a_camera_save(qapp, xdg):
    from PySide6.QtWidgets import QLabel

    from lynx_studio.main_window import MainWindow
    from lynx_studio.settings import Settings

    calibration.save_new({'x': 0.1, 'y': 0.2, 'z': 0.3, 'roll': 0.0, 'pitch': 0.0, 'yaw': 1.0}, {'fitness_10cm': 0.9})
    calibration.save_camera(1, {'T_cam_lidar': np.eye(4).tolist()})
    win = MainWindow(Settings())
    scr = win.stack.widget(2)
    assert any('in use' in l.text() for l in scr.findChildren(QLabel))
    win.close()


def test_stale_estimate_falls_back_to_the_range_shell():
    stale = T_TRUE.copy()
    stale[:3, 3] += [1.5, 0, 0]  # the saved calibration from before a remount: its hint misses the board
    flow = F.Flow(SPEC, K, SIZE, T_estimate=stale)
    R0, t0 = pose(30, 0, 0, (0.4, 0, 2.2))
    img, rng = render(R0, t0), np.random.default_rng(4)
    for i in range(12):
        flow.lidar(i * 0.1, lidar_cloud(R0, t0, rng, 60))
        flow.image(i * 0.1, img)
    p, why = flow.capture()
    assert p is not None, why


def test_camera_page_says_the_step_it_is_at(qapp, xdg, monkeypatch):
    """One main action at a time, the headline and the bar name the step, nothing is saved before "Use it"."""
    R0, t0 = pose(25, 20, 0, (0.1, -0.1, 1.5))
    win, scr, page, _ = calib_page(qapp, xdg, monkeypatch, cv2.cvtColor(render(R0, t0), cv2.COLOR_GRAY2BGR))
    win.go(2)
    scr.set_mode(1)
    assert scr.mode.group.checkedId() == 1  # the switch names the page shown, however it was chosen
    main = lambda: [b.text() for b in (page.way.button, page.capture_b, page.solve_b, page.drop_b, page.reject_b,
                                       page.accept_b) if b.objectName() == 'primary' and not b.isHidden()]
    assert page.head.title_l.text() == 'Waiting for the camera' and not page.capture_b.isEnabled()
    assert page.way.button.text() == 'Go to Record' and not page.way.button.isHidden()
    page.poll()
    _wait(qapp, page)
    assert page.head.title_l.text() == 'Collect poses' and main() == ['Capture'] and page.capture_b.isEnabled()
    assert page.way.button.isHidden() and page.accept_b.isHidden() and page.results.isHidden()
    rng = np.random.default_rng(2)
    for yaw, pitch, c in ((25, 20, 1.6), (30, 0, 2.2), (-30, 0, 2.0), (0, 30, 2.3), (0, -30, 2.2), (25, 25, 2.4),
                          (-25, -25, 1.8)):
        R1, t1 = pose(yaw, pitch, 0, (0.1, 0, c))
        page.st.flow.poses.append({'R': R1, 't': t1, 'points': lidar_cloud(R1, t1, rng, 400)[:400], 'n_points': 400,
                                   'rings': None})
    page.refresh()
    assert page.head.title_l.text() == 'Ready to solve' and main() == ['Solve']
    page.busy = True  # a detection is running when Solve is clicked: the click is not lost
    page.solve_b.click()
    assert page.queued and page.head.title_l.text() == 'Solving…' and not page.solve_b.isEnabled()
    page.on_done(('det', (None, None, None)))
    _wait(qapp, page)
    assert page.st.flow.result and page.head.title_l.text() == 'Solved from 7 poses' and main() == ['Use it']
    page.busy = True
    page.solve_b.click()  # kept for later: the result it will replace cannot be used meanwhile, nor its poses cleared
    assert not page.accept_b.isEnabled() and not page.clear_b.isEnabled()
    page.set_camera(32957407 + 1)
    page.busy = False
    page.set_camera(32957407)  # the kept solve is dropped with its poses
    assert not page.solving and page.head.title_l.text() != 'Solving…' and not page.queued
    page.st.flow = flow = None
    page.poll()
    _wait(qapp, page)
    for yaw, pitch, c in ((25, 20, 1.6), (30, 0, 2.2), (-30, 0, 2.0), (0, 30, 2.3), (0, -30, 2.2), (25, 25, 2.4),
                          (-25, -25, 1.8)):
        R1, t1 = pose(yaw, pitch, 0, (0.1, 0, c))
        page.st.flow.poses.append({'R': R1, 't': t1, 'points': lidar_cloud(R1, t1, rng, 400)[:400], 'n_points': 400,
                                   'rings': None})
    page.refresh()
    page.solve_b.click()
    _wait(qapp, page)
    assert page.gap.value_l.text().endswith('mm') and page.odd.value_l.text() == 'None'
    assert not (xdg / 'lynx-studio' / 'calibration.json').exists()

    def fail(*a):
        raise OSError('disk full')
    monkeypatch.setattr(calibration, '_write', fail)
    page.accept_b.click()
    assert page.st.flow.result and page.accept_b.isEnabled() and 'disk full' in page.bar.sub.full
    page.st.flow.result['outliers'] = [3]
    page.refresh()
    assert page.head.title_l.text() == 'Some poses do not fit' and page.head.state == 'warn'
    assert page.odd.value_l.text() == 'Pose 4' and page.odd.state == 'warn' and not page.drop_b.isHidden()
    page.reject_b.click()
    assert page.st.flow.result is None and not (xdg / 'lynx-studio' / 'calibration.json').exists()
    win.close()


def test_camera_page_without_a_camera_leads_to_connect(qapp, xdg):
    from lynx_studio.main_window import MainWindow
    from lynx_studio.settings import Settings

    win = MainWindow(Settings())
    scr = win.stack.widget(2)
    page = scr.cam_page
    assert page.head.title_l.text() == 'No camera' and page.way.button.text() == 'Go to Connect'
    assert not page.capture_b.isEnabled() and page.bar.sub.full == 'Add one on the Connect screen.'
    page.way.button.click()
    assert win.stack.currentIndex() == 4
    win.close()


# ---------------------------------------------------------------- fix round 1
def seven(page, bad=None):
    """Seven good poses in the flow (`bad`: one whose lidar points are off by 5 %)."""
    rng = np.random.default_rng(2)
    for k, (yaw, pitch, c) in enumerate(((25, 20, 1.6), (30, 0, 2.2), (-30, 0, 2.0), (0, 30, 2.3), (0, -30, 2.2),
                                         (25, 25, 2.4), (-25, -25, 1.8))):
        R1, t1 = pose(yaw, pitch, 0, (0.1, 0, c))
        pts = lidar_cloud(R1, t1, rng, 400)[:400]
        page.st.flow.poses.append({'R': R1, 't': t1, 'points': pts * 1.05 if k == bad else pts, 'n_points': 400,
                                   'rings': None})
    page.refresh()


def board_page(qapp, xdg, monkeypatch):
    R0, t0 = pose(25, 20, 0, (0.1, -0.1, 1.5))
    win, scr, page, _ = calib_page(qapp, xdg, monkeypatch, cv2.cvtColor(render(R0, t0), cv2.COLOR_GRAY2BGR))
    page.st.auto = False
    page.auto_c.setChecked(False)
    win.show()
    win.go(2)
    scr.set_mode(1)
    page.timer.stop()  # the test drives it
    page.poll()
    _wait(qapp, page)
    assert page.st.flow is not None
    return win, scr, page


def bar_buttons(page):
    return [b for b in (page.way.button, page.capture_b, page.solve_b, page.drop_b, page.reject_b, page.accept_b)
            if not b.isHidden()]


def test_a_board_result_with_outliers_leads_to_dropping_them(qapp, xdg, monkeypatch):
    win, scr, page = board_page(qapp, xdg, monkeypatch)
    seven(page, bad=3)
    page.solve_b.click()
    _wait(qapp, page)
    assert page.st.flow.result['outliers']
    shown = bar_buttons(page)
    assert [b.text() for b in shown if b.objectName() == 'primary'] == ['Drop outliers'] and len(shown) <= 4
    assert page.accept_b.isEnabled() and page.accept_b in shown
    assert not page.more_b.isHidden() and page.more_b.text() == 'Capture' and page.capture_b.isHidden()
    # the detection figures stay readable while capturing goes on
    page.live_disc.button.click()
    page.poll()
    _wait(qapp, page)
    assert page.r_corners.isVisibleTo(page.pane) and page.r_corners.text() == '24 of 24'
    n = len(page.st.flow.poses)
    page.more_b.click()
    _wait(qapp, page)
    assert page.status.text().startswith(('Captured pose', 'Not captured')) and n <= len(page.st.flow.poses)
    assert page.bar.sub.full == 'Nothing changes until you accept.'  # only a failed save takes this line
    page.busy = True
    page.drop_b.click()
    assert not page.drop_b.isEnabled()
    page.busy = False
    win.close()


def test_solve_after_a_waiting_capture_runs_both_in_order(qapp, xdg, monkeypatch):
    win, scr, page = board_page(qapp, xdg, monkeypatch)
    seven(page)
    done = []
    flow = page.st.flow
    monkeypatch.setattr(flow, 'capture', lambda window=None: done.append('capture') or (None, 'no lidar'))
    solve = flow.solve
    monkeypatch.setattr(flow, 'solve', lambda drop=(): done.append('solve') or solve(drop))
    page.busy = True  # a detection is running
    page.capture_b.click()
    page.solve_b.click()
    assert not page.solve_b.isEnabled()
    page.on_done(('det', (None, None, None)))
    _wait(qapp, page)
    assert done == ['capture', 'solve'] and flow.result
    win.close()


@pytest.mark.parametrize('failure', ('refused', 'broke'))
def test_a_solve_behind_a_failed_capture_says_it_went_without_it(qapp, xdg, monkeypatch, failure):
    win, scr, page = board_page(qapp, xdg, monkeypatch)
    seven(page)

    def capture(window=None):
        if failure == 'broke':
            raise ValueError('no lidar')
        return None, 'no lidar'
    monkeypatch.setattr(page.st.flow, 'capture', capture)
    page.busy = True  # a detection is running
    page.capture_b.click()
    page.solve_b.click()
    page.on_done(('det', (None, None, None)))
    _wait(qapp, page)
    assert page.status.text().startswith('Solved without the last capture: ') and 'no lidar' in page.status.text().lower()
    assert page.st.flow.result
    page.solve_b.click()  # the next solve has no capture to miss
    _wait(qapp, page)
    assert page.status.text() == 'Solved. Check the result, then use it.'
    win.close()


def test_a_camera_switched_during_a_detection(qapp, xdg, monkeypatch):
    win, scr, page = board_page(qapp, xdg, monkeypatch)
    f = page.st.flow
    img = cv2.cvtColor(render(*pose(25, 20, 0, (0.1, -0.1, 1.5))), cv2.COLOR_GRAY2BGR)
    d = F.detect(img, f.spec, f.K)
    import threading
    gate = threading.Event()
    monkeypatch.setattr(page, 'detect', lambda im, t: gate.wait(10) and (im, d, None))
    page.poll()
    assert page.busy
    errors = []
    monkeypatch.setattr('sys.excepthook', lambda *a: errors.append(a[1]))
    page.set_camera(32957408)
    gate.set()
    _wait(qapp, page)
    assert not errors and not page.busy and page.r_corners.text() == 'Not yet'
    win.close()


def test_a_theme_change_does_not_lose_a_waiting_solve(qapp, xdg, monkeypatch):
    win, scr, page = board_page(qapp, xdg, monkeypatch)
    seven(page)
    page.busy = True
    page.solve_b.click()
    win.build('White')
    new = win.stack.widget(2).cam_page
    _wait(qapp, new)
    assert new is not page and new.head.title_l.text() != 'Solving…' and new.st.flow.result
    assert new.accept_b.isEnabled()
    win.close()


def test_a_camera_or_board_change_during_a_solve_says_it_was_dropped(qapp, xdg, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from lynx_studio.calib import camera_page as C
    win, scr, page = board_page(qapp, xdg, monkeypatch)
    monkeypatch.setattr(C.BoardDialog, 'exec', lambda self: QDialog.Accepted)
    for change in (page.edit_board, lambda: page.set_camera(32957408)):
        page.busy = False
        page.st.flow = F.Flow(page.spec(), np.eye(3), (640, 480), None, None)
        seven(page)
        page.busy = True  # a detection is running
        page.solve_b.click()
        assert page.status.text() == 'Solving…'
        change()
        assert 'Solving' not in page.status.text() and 'solve was dropped' in page.status.text()
        assert not page.status.isHidden()
    page.busy = False
    win.close()


@pytest.mark.parametrize('running', (False, True))
def test_a_theme_change_during_a_capture_does_not_solve_without_it(qapp, xdg, monkeypatch, running):
    import threading
    win, scr, page = board_page(qapp, xdg, monkeypatch)
    seven(page)
    flow, gate, solved = page.st.flow, threading.Event(), []
    monkeypatch.setattr(flow, 'capture', lambda window=None: gate.wait(10) and (None, 'no lidar'))
    monkeypatch.setattr(flow, 'solve', lambda drop=(): solved.append(1))
    page.busy = not running  # else the capture itself is in the worker at the change
    page.capture_b.click()
    page.solve([0])  # Drop outliers, say: a solve without pose 1
    assert ', dropped' in page.poses_l.text()
    win.build('White')
    new = win.stack.widget(2).cam_page
    assert ', dropped' not in new.poses_l.text()  # that solve was stopped: nothing is dropped
    gate.set()
    _wait(qapp, new)
    _wait(qapp, page)
    assert new is not page and not solved and not new.solving
    assert 'nothing was solved' in new.status.text() and 'capture' in new.status.text() and new.solve_b.isEnabled()
    win.close()


def test_a_finished_capture_does_not_drop_a_waiting_solve_at_a_theme_change(qapp, xdg, monkeypatch):
    win, scr, page = board_page(qapp, xdg, monkeypatch)
    seven(page)
    monkeypatch.setattr(page.st.flow, 'capture', lambda window=None: (None, 'no lidar'))
    page.capture_b.click()
    _wait(qapp, page)
    page.busy = True
    page.solve_b.click()
    win.build('White')
    new = win.stack.widget(2).cam_page
    _wait(qapp, new)
    assert new.st.flow.result
    win.close()


def test_a_second_capture_still_counts_after_the_first_is_done(qapp, xdg, monkeypatch):
    import threading
    win, scr, page = board_page(qapp, xdg, monkeypatch)
    seven(page)
    turn, began, solved = threading.Semaphore(0), [], []
    monkeypatch.setattr(page.st.flow, 'capture',
                        lambda window=None: began.append(1) or turn.acquire(timeout=10) and (None, 'no lidar'))
    monkeypatch.setattr(page.st.flow, 'solve', lambda drop=(): solved.append(1))
    page.capture_b.click()
    page.capture_b.click()  # waits its turn behind the first
    page.solve_b.click()
    turn.release()
    t0 = time.monotonic()
    while len(began) < 2 and time.monotonic() - t0 < 10:
        qapp.processEvents()
    win.build('White')
    new = win.stack.widget(2).cam_page
    turn.release()
    _wait(qapp, new)
    assert len(began) == 2 and not solved and 'nothing was solved' in new.status.text()
    win.close()


def test_a_running_preview_without_intrinsics_is_not_told_to_start(qapp, xdg, monkeypatch):
    R0, t0 = pose(25, 20, 0, (0.1, -0.1, 1.5))
    win, scr, page, _ = calib_page(qapp, xdg, monkeypatch, cv2.cvtColor(render(R0, t0), cv2.COLOR_GRAY2BGR))
    monkeypatch.setattr(F, 'zed_intrinsics', lambda serial: None)
    win.go(2)
    scr.set_mode(1)
    page.poll()
    assert page.head.title_l.text() == 'Getting the camera ready' and page.way.button.isHidden()
    assert 'Start the preview' not in page.head.sub_l.text() + page.bar.sub.full
    win.close()


def test_a_double_click_on_use_it_solves_nothing(qapp, xdg, monkeypatch, double_click):
    win, scr, page = board_page(qapp, xdg, monkeypatch)
    win.resize(1280, 800)
    seven(page)
    page.solve_b.click()
    _wait(qapp, page)
    flow, solved = page.st.flow, []
    solve = flow.solve
    monkeypatch.setattr(flow, 'solve', lambda drop=(): solved.append(1) or solve(drop))
    under = double_click(win, page.accept_b)
    _wait(qapp, page)
    assert under is page.solve_b and not solved and '32957407' in calibration.cameras()
    win.close()
