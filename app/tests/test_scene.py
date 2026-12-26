"""Scene (depth) calibration on a ray-cast room: floor, walls, a lander-sized box and a crate, seen by a ZED depth map
and a 360° lidar at a known T. No layout is assumed: the solver must find T for a level rig, a Livox pitched 35° forward
with the camera underneath, and an upside-down Livox (with the IMUs' down, and without it), and refuse a floor-only
scene and IMUs that disagree."""
import numpy as np
import pytest
from scipy.spatial.transform import Rotation

from lynx_studio.calib import scene as S
from lynx_studio.calib.camlidar_flow import apply_T

W, H = 640, 360
K = np.array([[320., 0, 320], [0, 320, 180], [0, 0, 1]])
FLOOR = 0.5  # camera frame: y down, so the floor is the plane y = 0.5


def cast(o, d, boxes, walls=True):
    """Distance along unit rays `d` from `o` to the nearest surface (inf if none). Camera frame."""
    t = np.full(len(d), np.inf)
    with np.errstate(divide='ignore', invalid='ignore'):
        planes = [(1, FLOOR)] + ([(0, -4.0), (0, 4.0), (2, 4.0), (2, -3.0)] if walls else [])
        for ax, c in planes:
            s = (c - o[ax]) / d[:, ax]
            t = np.where((s > 0) & (s < t), s, t)
        for lo, hi in boxes:
            a, b = (np.asarray(lo) - o) / d, (np.asarray(hi) - o) / d
            t0, t1 = np.minimum(a, b).max(1), np.maximum(a, b).min(1)
            hit = (t1 >= t0) & (t0 > 0)
            t = np.where(hit & (t0 < t), t0, t)
    return t


BOXES = [((-0.4, -0.1, 2.2), (0.4, FLOOR, 2.9)),  # the lander, 2.4 m ahead
         ((0.9, 0.1, 1.6), (1.3, FLOOR, 2.0)),  # a crate to the right
         ((-1.8, -0.5, 3.0), (-1.2, FLOOR, 3.4))]  # a cabinet to the left


def render_depth(boxes, walls=True):
    v, u = np.mgrid[0:H, 0:W]
    d = np.column_stack([(u.ravel() - K[0, 2]) / K[0, 0], (v.ravel() - K[1, 2]) / K[1, 1], np.ones(u.size)])
    n = np.linalg.norm(d, axis=1)
    t = cast(np.zeros(3), d / n[:, None], boxes, walls)
    return (t / n).reshape(H, W).astype(np.float32)  # z = range / |ray| for a z=1 ray


def lidar_scan(T, boxes, walls=True, rng=None):
    """Points of a 360° scan from the lidar at T (lidar -> camera), in the lidar frame, with 1 cm noise."""
    az, el = np.meshgrid(np.radians(np.arange(0, 360, 0.2)), np.radians(np.arange(-16, 30, 0.33)))
    dl = np.column_stack([np.cos(el.ravel()) * np.cos(az.ravel()), np.cos(el.ravel()) * np.sin(az.ravel()), np.sin(el.ravel())])
    dc = dl @ T[:3, :3].T
    t = cast(T[:3, 3], dc, boxes, walls)
    ok = np.isfinite(t) & (t < 8)
    p = dl[ok] * t[ok, None]
    return p + (rng or np.random.default_rng(0)).normal(0, 0.01, p.shape)


LEVEL = np.array([[0., -1, 0], [0, 0, -1], [1, 0, 0]])  # a level Livox (z up) seen from a level camera (y down)


def true_T(mount=None, offset=(0.08, -0.2, -0.12)):
    """Lidar -> camera: a level rig, the Livox's x turned 52° to the camera's left, a little off level; `mount`
    (euler xyz, degrees, of the Livox in its level frame) tilts or flips the Livox; `offset` is where it sits (camera
    frame, m)."""
    T = np.eye(4)
    T[:3, :3] = LEVEL @ Rotation.from_euler('z', 52, degrees=True).as_matrix() @ Rotation.from_euler('xy', [2.0, -1.5], degrees=True).as_matrix()
    if mount is not None:
        T[:3, :3] = T[:3, :3] @ Rotation.from_euler('xyz', mount, degrees=True).as_matrix()
    T[:3, 3] = offset
    return T


def downs(T, rng=None):
    """Down in the camera frame (y) and in the lidar frame, as the IMUs would give it (about 0.5° of error)."""
    dc = np.array([0., 1, 0])
    dl = T[:3, :3].T @ dc + (rng or np.random.default_rng(3)).normal(0, 0.008, 3)
    return dc, dl / np.linalg.norm(dl)


def err(res, T):
    return (np.degrees(np.linalg.norm(Rotation.from_matrix(res['T'][:3, :3] @ T[:3, :3].T).as_rotvec())),
            np.linalg.norm(res['T'][:3, 3] - T[:3, 3]))


def test_recovers_T_from_a_room_scene():
    T = true_T()
    img = np.zeros((H, W, 3), np.uint8)
    v = S.make_view([render_depth(BOXES)], img, K, lidar_scan(T, BOXES))
    res = S.solve([v], T_lh=np.eye(4))
    err_deg = np.degrees(np.linalg.norm(Rotation.from_matrix(res['T'][:3, :3] @ T[:3, :3].T).as_rotvec()))
    assert err_deg < 0.3 and np.linalg.norm(res['T'][:3, 3] - T[:3, 3]) < 0.01, (err_deg, res['T'][:3, 3] - T[:3, 3])
    assert res['good'] >= S.MIN_GOOD and res['agree'] >= 2 and res['gravity_deg'] is None
    assert abs(res['livox_x_deg'] - (-52)) < 1  # lidar x was turned 52° to the camera's left
    assert abs(res['hesai_0_deg'] - (-52 - 90)) < 1 and res['boards'] == [None]  # T_lh = I: the Hesai's 0° (its y) is 90° left of x


@pytest.mark.parametrize('mount, offset', [
    (None, (0.08, -0.2, -0.12)),  # the level rig
    ((0, 35, 0), (0.0, -0.15, 0.03)),  # the Livox pitched 35° forward, the camera 15 cm underneath it
    ((180, 0, 0), (0.1, 0.12, -0.05)),  # the Livox upside down, below the camera
])
def test_any_layout_with_the_imus(mount, offset):
    T = true_T(mount, offset)
    dc, dl = downs(T)
    v = S.make_view([render_depth(BOXES)], np.zeros((H, W, 3), np.uint8), K, lidar_scan(T, BOXES), down_cam=dc, down_lidar=dl)
    res = S.solve([v])
    e_deg, e_m = err(res, T)
    assert e_deg < 0.5 and e_m < 0.015, (mount, e_deg, e_m)
    assert res['gravity_deg'] < 2 and res['rival'] < S.AMBIG


def test_imus_that_disagree_are_refused():
    """Down from the camera's IMU 40° off what the lidar's implies (a wrong IMU, a moving rig): no pose is kept."""
    T = true_T()
    dc, dl = downs(T)
    dc = Rotation.from_euler('z', 40, degrees=True).apply(dc)
    v = S.make_view([render_depth(BOXES)], np.zeros((H, W, 3), np.uint8), K, lidar_scan(T, BOXES), down_cam=dc, down_lidar=dl)
    with pytest.raises(ValueError):
        res = S.solve([v])
        assert err(res, T)[0] < 0.5  # not reached unless a pose was kept: then it must at least be right


def test_down_from_the_zed_quaternion():
    """The ZED's fused orientation (camera -> gravity-aligned world, image frame): down = R^T (0, 1, 0); checked against
    its accelerometer on the 2026-12-05 recordings (0.1° apart; R (0, 1, 0) was 4–6° off)."""
    q = Rotation.from_euler('x', 10, degrees=True)  # pitched 10° about the camera's x
    d = S.down_from_quat(q.as_quat())
    assert np.allclose(d, q.as_matrix().T @ [0, 1, 0]) and abs(np.degrees(np.arccos(d[1])) - 10) < 1e-6


def test_camera_at_floor_level_with_only_the_lander(monkeypatch):
    """The rig on the floor: the ZED (2 cm up) hardly sees the floor, so the lander's front face is the biggest plane in
    its depth; it must still count (only the lidar's level floor is left out of the score)."""
    monkeypatch.setattr(__import__(__name__), 'FLOOR', 0.02)
    f = 0.02
    lander = [((-0.5, f - 0.9, 2.2), (0.5, f - 0.25, 2.8))] + [((x, f - 0.25, z), (x + 0.1, f, z + 0.1))
                                                               for x in (-0.45, 0.35) for z in (2.1, 2.6)]
    T = true_T()
    d = render_depth(lander, walls=False) + np.random.default_rng(1).normal(0, 0.01, (H, W)).astype(np.float32)
    dc, dl = downs(T)  # this scene is too weak without the IMUs' down (7.7° off): views carry it now
    res = S.solve([S.make_view([d], np.zeros((H, W, 3), np.uint8), K, lidar_scan(T, lander, walls=False), down_cam=dc, down_lidar=dl)])
    err_deg = np.degrees(np.linalg.norm(Rotation.from_matrix(res['T'][:3, :3] @ T[:3, :3].T).as_rotvec()))
    assert err_deg < 1.0 and np.linalg.norm(res['T'][:3, 3] - T[:3, 3]) < 0.025 and res['rival'] < S.AMBIG, (err_deg, res['T'][:3, 3] - T[:3, 3])


def test_floor_only_scene_is_refused():
    T = true_T()
    v = S.make_view([render_depth([], walls=False)], np.zeros((H, W, 3), np.uint8), K, lidar_scan(T, [], walls=False))
    with pytest.raises(ValueError, match='off the dominant plane'):
        S.solve([v])


def test_clean_depth_drops_edges_and_range():
    d = np.full((20, 20), 2.0, np.float32)
    d[:, 10:] = 3.0  # a step: both sides of it go, 2 px wide each way
    d[0, 0] = 9.0
    c = S.clean_depth([d, d + 0.001, d - 0.001])
    assert np.isnan(c[5, 7:13]).all() and np.isfinite(c[5, :6]).all() and np.isfinite(c[5, 14:]).all()
    assert np.isnan(c[0, 0]) and abs(c[5, 2] - 2.0) < 1e-6


def test_scene_page_capture_solve_accept(qapp, xdg, monkeypatch, tmp_path):
    import time

    from lynx_studio import calibration
    from lynx_studio.calib import camlidar_flow as F, scene_page as P
    from lynx_studio.calib import screen as SC
    from lynx_studio.main_window import MainWindow
    from lynx_studio.settings import Settings

    s = Settings()
    s.cameras = [{'serial': 32957407, 'resolution': 'HD720', 'fps': 15, 'enabled': True}]
    T = true_T()
    depth, img = render_depth(BOXES), np.zeros((H, W, 3), np.uint8)
    intr = {'fx': K[0, 0], 'fy': K[1, 1], 'cx': K[0, 2], 'cy': K[1, 2], 'width': W, 'height': H}
    seq = iter(range(2, 10**6, 2))
    monkeypatch.setattr(P, 'zed_status', lambda serial: {'depth': 'on', 'depth_mode': 'NEURAL_PLUS'})
    monkeypatch.setattr(F, 'zed_intrinsics', lambda serial: intr)
    monkeypatch.setattr(F, 'full_res', lambda serial, on: None)  # never the real /dev/shm flags
    monkeypatch.setattr(P.shm, 'latest', lambda serial: (img, 0, next(seq)))
    asked = []
    monkeypatch.setattr(P.shm, 'want_snapshot', asked.append)
    monkeypatch.setattr(P.shm, 'snap_flag', lambda serial: '/nonexistent/flag')  # lynx-zed answered at once
    monkeypatch.setattr(P.shm, 'read', lambda path, depth=False, dm=depth: (img, depth_noise(dm), 0, next(seq)))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path))
    win = MainWindow(s)
    scr = win.findChildren(SC.CalibScreen)[0]
    page = scr.scene_page
    win.show()
    win.go(2)
    scr.mode.group.button(2).click()
    assert scr.pages.currentIndex() == 2 and not page.solve_b.isEnabled()
    page.st.acc.add(time.monotonic(), lidar_scan(T, BOXES))
    page.capture()
    end = time.monotonic() + 60
    while (page.st.snap or page.busy or page.st.job) and time.monotonic() < end:
        page.poll()
        qapp.processEvents()
        time.sleep(0.02)
        if not (page.st.snap or page.busy) and page.st.views and page.st.job is None and page.st.result is None:
            page.solve()
    assert len(asked) == P.SNAPS and len(page.st.views) == 1, page.st.msg
    saved = list((tmp_path / 'lynx-studio' / 'scene').glob('32957407-*.npz'))
    assert len(saved) == 1 and np.load(saved[0])['lidar'].dtype == np.float32
    assert page.st.result is not None, page.st.msg
    assert np.linalg.norm(page.st.result['T'][:3, 3] - T[:3, 3]) < 0.01 and 'Livox to camera' in page.res_l.text()
    page.accept()
    e = calibration.cameras()['32957407']
    assert e['method'] == 'scene_depth' and e['lidar_frame'] == 'livox' and np.allclose(e['T_cam_lidar'], page.T(), atol=1e-6)
    win.close()


def depth_noise(d, rng=np.random.default_rng(3)):
    return d + rng.normal(0, 0.005, d.shape).astype(np.float32)


def test_scene_page_says_the_step_it_is_at(qapp, xdg, monkeypatch):
    """Depth off is said before a capture, with the way there; a result is used only by the click."""
    from lynx_studio import calibration
    from lynx_studio.calib import camlidar_flow as F, scene_page as P
    from lynx_studio.main_window import MainWindow
    from lynx_studio.settings import Settings

    s = Settings()
    s.cameras = [{'serial': 32957407, 'resolution': 'HD720', 'fps': 15, 'enabled': True}]
    status = {'depth': 'off'}
    monkeypatch.setattr(P, 'zed_status', lambda serial: status)
    monkeypatch.setattr(F, 'full_res', lambda serial, on: None)
    monkeypatch.setattr(P.shm, 'latest', lambda serial: None)
    win = MainWindow(s)
    win.go(2)
    scr = win.stack.widget(2)
    scr.set_mode(2)
    page = scr.scene_page
    main = lambda: [b.text() for b in (page.way.button, page.cancel_b, page.capture_b, page.solve_b, page.reject_b,
                                       page.accept_b) if b.objectName() == 'primary' and not b.isHidden()]
    assert page.head.title_l.text() == 'Depth is off' and not page.capture_b.isEnabled()
    assert page.way.button.text() == 'Go to Record' and page.rows['depth'].state == 'warn'
    status.update(depth='on', depth_mode='NEURAL_PLUS')
    page.poll()  # noticed without a click
    assert page.head.title_l.text() == 'Capture a view' and main() == ['Capture view'] and page.capture_b.isEnabled()
    assert page.rows['depth'].state == 'ok' and page.way.button.isHidden() and page.rows['pts'].state == 'warn'
    view = {'depth': np.ones((4, 4), np.float32), 'lidar': np.zeros((10, 3)), 'board': None, 'img': None,
            'K': K, 'spec': None}
    page.st.views = [view]
    page.refresh()
    assert page.head.title_l.text() == 'Ready to solve' and main() == ['Solve']
    page.st.result = {'T': np.eye(4), 'per_view': [1], 'good': 900, 'seen': 1000, 'rms_mm': 12.0, 'agree': 2, 'starts': 8,
                      'rival': 0.3, 'offset_cm': 0.0, 'gravity_deg': None, 'livox_x_deg': 10.0, 'hesai_0_deg': None,
                      'boards': [None]}
    page.refresh()
    assert page.head.title_l.text() == 'Check this one carefully' and page.head.state == 'warn'
    assert main() == ['Discard it'] and page.accept_b.isEnabled()
    assert page.fit['match'].value_l.text() == '90%' and page.fit['agree'].state == 'warn'
    assert 'Livox to camera' in page.res_l.text() and page.accept_b.isEnabled()

    def fail(*a):
        raise OSError('disk full')
    monkeypatch.setattr(calibration, '_write', fail)
    page.accept_b.click()
    assert page.st.result and page.accept_b.isEnabled() and 'disk full' in page.bar.sub.full
    page.reject_b.click()
    assert page.st.result is None and not (xdg / 'lynx-studio' / 'calibration.json').exists()
    win.close()


# ---------------------------------------------------------------- fix round 1
def scene_screen(qapp, monkeypatch, status):
    from lynx_studio.calib import camlidar_flow as F, scene_page as P
    from lynx_studio.main_window import MainWindow
    from lynx_studio.settings import Settings

    s = Settings()
    s.cameras = [{'serial': 32957407, 'resolution': 'HD720', 'fps': 15, 'enabled': True}]
    monkeypatch.setattr(P, 'zed_status', lambda serial: status)
    monkeypatch.setattr(F, 'full_res', lambda serial, on: None)
    monkeypatch.setattr(P.shm, 'latest', lambda serial: None)
    win = MainWindow(s)
    win.go(2)
    scr = win.stack.widget(2)
    scr.set_mode(2)
    return win, scr.scene_page


VIEW = {'depth': np.ones((4, 4), np.float32), 'lidar': np.zeros((10, 3)), 'board': None, 'img': None, 'K': K, 'spec': None}
GOOD = {'T': np.eye(4), 'per_view': [1], 'good': 900, 'seen': 1000, 'rms_mm': 12.0, 'agree': 8, 'starts': 8, 'rival': 0.1,
        'offset_cm': 0.0, 'gravity_deg': None, 'livox_x_deg': 10.0, 'hesai_0_deg': None, 'boards': [None]}


def shown(page):
    return [b for b in (page.way.button, page.cancel_b, page.capture_b, page.solve_b, page.reject_b, page.accept_b)
            if not b.isHidden()]


def test_a_solve_that_is_cancelled_or_fails_keeps_the_earlier_result(qapp, xdg, monkeypatch):
    from lynx_studio.calib import scene_page as P

    events = []

    class Job:
        def __init__(self, *a, **k):
            self.finished = False

        def poll(self):
            self.finished = bool(events)
            return [events.pop()] if events else []

        def cancel(self):
            self.finished = True
    monkeypatch.setattr(P.engine, 'Job', Job)
    win, page = scene_screen(qapp, monkeypatch, {'depth': 'on', 'depth_mode': 'NEURAL_PLUS'})
    page.st.views, page.st.result = [VIEW], dict(GOOD)
    page.refresh()
    assert [b.text() for b in shown(page)] == ['Solve again', 'Discard it', 'Use it']
    assert page.more_b.text() == 'Capture view' and not page.more_b.isHidden()
    page.solve_b.click()
    assert page.st.result is None and page.accept_b.isHidden()  # unusable while it is being solved again
    page.cancel_b.click()
    assert page.st.result and page.accept_b.isEnabled() and 'earlier result' in page.status.text()
    page.solve_b.click()
    events.append(('error', 'too few points'))
    page.poll()
    assert page.st.result and page.accept_b.isEnabled() and 'too few points' in page.status.text()
    page.solve_b.click()
    events.append(('done', dict(GOOD, good=500)))
    page.poll()
    assert page.st.result['good'] == 500
    win.close()


def test_views_with_depth_now_off_can_still_be_solved(qapp, xdg, monkeypatch):
    win, page = scene_screen(qapp, monkeypatch, {'depth': 'off'})
    page.st.views = [VIEW]
    page.refresh()
    assert page.head.title_l.text() == 'Ready to solve' and 'Depth is off' in page.head.sub_l.text()
    assert [b.text() for b in shown(page) if b.objectName() == 'primary'] == ['Solve'] and not page.capture_b.isEnabled()
    win.close()


def test_no_camera_status_is_not_called_depth_off(qapp, xdg, monkeypatch):
    status = {}
    win, page = scene_screen(qapp, monkeypatch, status)
    assert page.head.title_l.text() == "The camera isn't running" and page.way.button.text() == 'Go to Record'
    assert not page.capture_b.isEnabled() and page.rows['depth'].value_l.text() == 'Unknown'
    page.capture()
    assert "isn't running" in page.status.text()
    status.update(depth='off')
    page.poll()
    assert page.head.title_l.text() == 'Depth is off'
    win.close()


def test_views_with_no_camera_status_are_not_called_depth_off(qapp, xdg, monkeypatch):
    win, page = scene_screen(qapp, monkeypatch, {})
    page.st.views = [VIEW]
    page.refresh()
    assert page.head.title_l.text() == 'Ready to solve'
    assert "The camera isn't running" in page.head.sub_l.text() and 'Depth is off' not in page.head.sub_l.text()
    assert [b.text() for b in shown(page) if b.objectName() == 'primary'] == ['Solve'] and page.solve_b.isEnabled()
    assert page.way.button.text() == 'Go to Record' and not page.capture_b.isEnabled()
    win.close()


def test_a_double_click_neither_solves_after_use_it_nor_cancels_the_solve(qapp, xdg, monkeypatch, double_click):
    from lynx_studio.calib import scene_page as P

    started, cancelled = [], []

    class Job:
        def __init__(self, *a, **k):
            self.finished = False
            started.append(1)

        def poll(self):
            return []

        def cancel(self):
            cancelled.append(1)
    monkeypatch.setattr(P.engine, 'Job', Job)
    win, page = scene_screen(qapp, monkeypatch, {'depth': 'on', 'depth_mode': 'NEURAL_PLUS'})
    win.resize(1280, 800)
    win.show()
    page.timer.stop()
    view = dict(VIEW, depth=np.ones((360, 640), np.float32))
    page.st.views, page.st.result = [view], dict(GOOD)
    page.refresh()
    under = double_click(win, page.accept_b)
    assert under is page.solve_b and not started and page.st.result is None
    page.st.views = [view]
    page.refresh()
    under = double_click(win, page.solve_b, gap=100)
    assert started == [1] and not cancelled and under is page.cancel_b
    win.close()
