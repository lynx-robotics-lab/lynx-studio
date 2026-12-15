"""Camera–lidar extrinsics from a still scene, no board needed: the ZED's dense depth against the lidar cloud.

Any rig layout: nothing about where the camera sits or how either sensor is turned is assumed, except that the camera is
within REACH_M of the Livox (true of any rig). Target: the depth map as a cloud in the camera frame (ZED left rectified:
x right, y down, z forward), with normals. Source: lidar points in the Livox frame (Hesai points added through the
Hesai↔Livox extrinsic). Starts: every orientation (about every ROT_STEP_DEG over all of 3D rotation), each with the
translation within REACH_M that overlaps the depth best (one FFT cross-correlation of voxel grids per orientation);
the best few, and the saved calibration, are refined by point-to-plane ICP with a robust weight over one or more views
(each its own scene, the rig fixed). Scoring is projective: lidar points whose depth matches the ZED's at the same pixel,
the dominant plane (the floor, or a big wall: any orientation) left out, since a plane fits at many poses. A scene that
fits a clearly different pose nearly as well is refused instead of guessed: a room seen upright and upside down (180°
about the view axis) explains the depth almost equally. Gravity settles that, and is measured, not assumed: each view
carries "down" from both IMUs (the ZED's orientation, the Livox's accelerometer), and only poses that map the Livox's
down onto the camera's are searched and kept. Views without it (older captures) rely on the refusal alone. A ChArUco board in a view is only a check:
lidar distance from its plane, and ZED depth scale on it.
No Qt and no open3d: `solve` runs in engine.Job's spawned process.
"""
from datetime import datetime, timezone

import cv2
import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree
from scipy.spatial.transform import Rotation

from . import board, camlidar_flow as CF

REACH_M = 1.0  # the one thing assumed about a rig: the camera is within this distance of the Livox
CELL_M = 0.10  # voxel of the coarse search
ROT_STEP_DEG = 15.0  # orientations tried: about this far apart over all of 3D rotation (~4400); ICP closes the rest
SHORTLIST, KEEP = 400, 24  # coarse starts re-ranked by the depth score (the voxel overlap alone is too flat), then refined
AMBIG = 0.8  # a clearly different pose (RIVAL_*) with this share of the best's matches: the scene does not pin it down
DIFF_DEG, DIFF_M = 5.0, 0.10  # starts closer than this are the same start
RIVAL_DEG, RIVAL_M = 15.0, 0.30  # a pose this far from the best is a different answer, not the same one half-converged
GRAV_DEG, HEADING_STEP_DEG = 5.0, 2.5  # with both IMUs: results kept within this of agreeing on down; headings tried
NEAR, FAR = 0.7, 3.5  # ZED depth used: stereo error grows with z^2; on the rig a wall at 4.7 m (NEURAL PLUS) pulled the fit 15 cm
VOXEL = 0.03
EDGE = 0.02  # neighbouring depths further apart than this fraction of z: a depth edge, where stereo smears
GOOD_M = 0.05  # a lidar point "matches" when the ZED depth at its pixel is this close
FLOOR_M = 0.08  # lidar points this close to the dominant plane are left out of the score
STAGES = (0.4, 0.2, 0.1, 0.05)  # ICP correspondence distances, coarse to fine
MIN_GOOD = 300  # matching off-floor lidar points needed (all views)
AGREE_DEG, AGREE_M, TOP = 1.0, 0.03, 5


def heading(R, axis):
    """Degrees right of the camera's view direction that `axis` (a lidar-frame direction) points, level."""
    d = R @ axis
    return float(np.degrees(np.arctan2(d[0], d[2])))


# ---------------------------------------------------------------- depth
def clean_depth(depths):
    """Per-pixel median of the depth maps, NaN where any had none, at depth edges (dilated 2 px) and outside NEAR..FAR."""
    d = np.median(np.stack(depths), 0) if len(depths) > 1 else np.array(depths[0], np.float32)
    d = np.where(np.isfinite(d) & (d > 0), d, np.nan).astype(np.float32)
    with np.errstate(invalid='ignore'):
        edge = np.zeros(d.shape, bool)
        jv = np.abs(d[1:] - d[:-1]) > EDGE * np.fmin(d[1:], d[:-1])
        jh = np.abs(d[:, 1:] - d[:, :-1]) > EDGE * np.fmin(d[:, 1:], d[:, :-1])
        edge[1:] |= jv
        edge[:-1] |= jv
        edge[:, 1:] |= jh
        edge[:, :-1] |= jh
        bad = ndimage.binary_dilation(edge, iterations=2) | ~((d > NEAR) & (d < FAR))
    d[bad] = np.nan
    return d


def voxel(p, v=VOXEL):
    """Mean of the points in each `v` cube."""
    p = np.asarray(p, np.float64)
    if not len(p):
        return p.reshape(0, 3)
    _, inv, n = np.unique(np.floor(p / v).astype(np.int64), axis=0, return_inverse=True, return_counts=True)
    inv = inv.ravel()
    return np.column_stack([np.bincount(inv, p[:, i]) for i in range(3)]) / n[:, None]


def normals(p, k=16):
    """Unit normals by PCA of the k nearest points, facing the origin (the camera)."""
    nb = p[cKDTree(p).query(p, k, workers=-1)[1]]
    nb = nb - nb.mean(1, keepdims=True)
    n = np.linalg.eigh(np.einsum('nki,nkj->nij', nb, nb))[1][:, :, 0]
    return n * -np.sign(np.einsum('ij,ij->i', n, p) + 1e-12)[:, None]


def depth_cloud(depth, K, step=2):
    h, w = depth.shape
    v, u = np.mgrid[0:h:step, 0:w:step]
    z = depth[v, u]
    ok = np.isfinite(z)
    z, u, v = z[ok], u[ok], v[ok]
    return np.column_stack([(u - K[0, 2]) * z / K[0, 0], (v - K[1, 2]) * z / K[1, 1], z])


def plane_mask(lid, rng, iters=800, tol=0.03):
    """Mask of the lidar points more than FLOOR_M from the dominant plane (the plane with the most points, any
    orientation: the floor on a level rig, still the floor or a big wall on a tilted one; all True without one)."""
    if len(lid) < 100:
        return np.ones(len(lid), bool)
    s = lid[rng.choice(len(lid), min(len(lid), 20000), replace=False)]
    best, plane = 0, None
    for _ in range(iters):
        a, b, c = s[rng.choice(len(s), 3, replace=False)]
        n = np.cross(b - a, c - a)
        if np.linalg.norm(n) < 1e-9:
            continue
        n /= np.linalg.norm(n)
        k = int((np.abs((s - a) @ n) < tol).sum())
        if k > best:
            best, plane = k, (n, float(n @ a))
    if plane is None or best < len(s) / 20:  # a floor holds ~10 % of the points within 5 m: 5 % is a plane worth leaving out
        return np.ones(len(lid), bool)
    return np.abs(lid @ plane[0] - plane[1]) > FLOOR_M


# ---------------------------------------------------------------- views
def unit(v):
    v = None if v is None else np.asarray(v, float)
    return None if v is None or not np.isfinite(v).all() or np.linalg.norm(v) < 1e-6 else v / np.linalg.norm(v)


def down_from_quat(q_xyzw):
    """Down in the camera frame from the ZED's fused IMU orientation (camera -> gravity-aligned world, both in the image
    frame: x right, y down, z forward)."""
    return None if q_xyzw is None else Rotation.from_quat(q_xyzw).as_matrix().T @ np.array([0., 1, 0])


def make_view(depths, img, K, lidar, spec=None, down_cam=None, down_lidar=None):
    """One still scene: ZED depth maps (median-combined), the image, K (for the depth's size), the lidar points (Livox
    frame), and the board, if `spec` is given and the image shows it, as a check. `down_cam` / `down_lidar`: gravity's
    direction in each frame (from the IMUs), when known."""
    d = clean_depth(depths)
    lid = np.asarray(lidar, np.float64)[:, :3]
    r = np.linalg.norm(lid, axis=1)
    det = CF.detect(img, spec, K) if spec is not None else None
    return {'depth': d, 'img': img, 'K': np.asarray(K, float), 'lidar': lid[(r > 0.3) & (r < FAR + 1.5)],
            'board': det if det and det['ok'] else None, 'spec': spec, 'down_cam': unit(down_cam), 'down_lidar': unit(down_lidar)}


def _prep(view, rng):
    cam = voxel(depth_cloud(view['depth'], view['K']))
    if len(cam) < 1000:
        raise ValueError(f'too little ZED depth between {NEAR} and {FAR} m ({len(cam)} cells): is depth on, the scene lit?')
    up = plane_mask(view['lidar'], rng)
    return {**view, 'cam': cam, 'nrm': normals(cam), 'tree': cKDTree(cam), 'src': voxel(view['lidar']), 'up': up}


def _visible(v, q):
    """Mask of camera-frame points `q` in front of the camera, inside the image and within NEAR..FAR + 0.5 m."""
    h, w = v['depth'].shape
    K = v['K']
    z = q[:, 2]
    with np.errstate(divide='ignore', invalid='ignore'):
        u, vv = K[0, 0] * q[:, 0] / z + K[0, 2], K[1, 1] * q[:, 1] / z + K[1, 2]
    return (z > NEAR - 0.2) & (z < FAR + 0.5) & (u >= 0) & (u < w) & (vv >= 0) & (vv < h)


def icp(views, T, stages=STAGES, iters=15):
    """Point-to-plane ICP of every view's lidar points onto its depth cloud, one T for all views (Tukey weights)."""
    T = T.copy()
    for thr in stages:
        for _ in range(iters):
            A, b, W = [], [], []
            for v in views:
                q = CF.apply_T(T, v['src'])
                q = q[_visible(v, q)]
                dist, i = v['tree'].query(q, distance_upper_bound=thr, workers=-1)
                ok = np.isfinite(dist)
                if not ok.any():
                    continue
                p, n = q[ok], v['nrm'][i[ok]]
                r = np.einsum('ij,ij->i', p - v['cam'][i[ok]], n)
                A.append(np.hstack([np.cross(p, n), n]))
                b.append(-r)
                W.append(np.clip(1 - (r / thr) ** 2, 0, 1) ** 2)
            if not A or sum(len(a) for a in A) < 6:
                return None
            A, b, W = np.vstack(A), np.concatenate(b), np.concatenate(W)
            Hm, g = A.T @ (A * W[:, None]) + 1e-6 * np.eye(6), A.T @ (W * b)
            x = np.linalg.solve(Hm, g)
            dT = np.eye(4)
            dT[:3, :3] = Rotation.from_rotvec(x[:3]).as_matrix()
            dT[:3, 3] = x[3:]
            T = dT @ T
            if np.linalg.norm(x) < 1e-5:
                break
    return T if np.isfinite(T).all() else None


def score(v, T, tol=GOOD_M):
    """(lidar points off the dominant plane whose depth matches the ZED's within GOOD_M, such points with ZED depth at
    their pixel, RMS of the matches in m)."""
    q = CF.apply_T(T, v['lidar'][v['up']])
    q = q[_visible(v, q)]
    if not len(q):
        return 0, 0, float('nan')
    K, depth = v['K'], v['depth']
    u = (K[0, 0] * q[:, 0] / q[:, 2] + K[0, 2]).astype(int)
    vv = (K[1, 1] * q[:, 1] / q[:, 2] + K[1, 2]).astype(int)
    zd = depth[vv, u]
    has = np.isfinite(zd)
    r = zd[has] - q[has, 2]
    good = np.abs(r) < tol
    return int(good.sum()), int(has.sum()), float(np.sqrt(np.mean(r[good] ** 2))) if good.any() else float('nan')


def board_check(v, T):
    """Lidar points on the view's board (as the camera sees it): their distance from its plane (median |d|, mean d,
    count), and the ZED depth over the board divided by the board plane's depth there (the stereo scale). None without
    a board."""
    det = v['board']
    if det is None:
        return None
    R, t, spec, K = det['R'], det['t'], v['spec'], v['K']
    W, H = board.width_m(spec), board.height_m(spec)
    pb = (CF.apply_T(T, v['lidar']) - t) @ R  # board frame
    on = (pb[:, 0] > 0.01) & (pb[:, 0] < W - 0.01) & (pb[:, 1] > 0.01) & (pb[:, 1] < H - 0.01) & (np.abs(pb[:, 2]) < 0.1)
    corners = np.array([[0, 0, 0], [W, 0, 0], [W, H, 0], [0, H, 0]]) @ R.T + t
    poly = (corners[:, :2] / corners[:, 2:3]) @ K[:2, :2].T + K[:2, 2]
    mask = np.zeros(v['depth'].shape, np.uint8)
    cv2.fillPoly(mask, [poly.astype(np.int32)], 1)
    vv, u = np.nonzero(mask)
    nb = R[:, 2]
    ray = np.column_stack([(u - K[0, 2]) / K[0, 0], (vv - K[1, 2]) / K[1, 1], np.ones(len(u))])
    z_plane = (nb @ t) / (ray @ nb)
    zd = v['depth'][vv, u]
    ok = np.isfinite(zd) & (z_plane > 0)
    zb = pb[on, 2]
    return {'n': int(on.sum()), 'median_mm': float(np.median(np.abs(zb)) * 1000) if len(zb) else None,
            'bias_mm': float(np.mean(zb) * 1000) if len(zb) else None,
            'scale': float(np.median(zd[ok] / z_plane[ok])) if ok.sum() > 100 else None,
            'distance_m': float(np.linalg.norm(CF.board_center(R, t, spec)))}


def rotations(step_deg=ROT_STEP_DEG):
    """Rotations about every `step_deg` over all of 3D rotation (uniform; the same set every run)."""
    n = int(8 * np.pi ** 2 / np.radians(step_deg) ** 3)
    return Rotation.random(n, random_state=0).as_matrix()


def level_rotations(down_lidar, down_cam, step=None):
    """The rotations taking `down_lidar` onto `down_cam`, every `step` degrees about it (the one freedom gravity leaves)."""
    step = step or HEADING_STEP_DEG
    R0 = Rotation.align_vectors([down_cam], [down_lidar])[0].as_matrix()
    return np.array([Rotation.from_rotvec(np.radians(a) * down_cam).as_matrix() @ R0 for a in np.arange(0, 360, step)])


def coarse(vs, progress=lambda f, m: None, keep=SHORTLIST, down=None):
    """[(overlap, T)] the best starts: for every orientation, the translation within REACH_M at which the lidar points
    overlap the depth clouds most (on CELL_M grids, by FFT cross-correlation); the best `keep`, at least DIFF_DEG apart.
    `down`: (down in the lidar frame, down in the camera frame): only the orientations mapping one onto the other are
    tried (every HEADING_STEP_DEG about it)."""
    from scipy import fft
    cam = np.vstack([v['cam'] for v in vs])
    lo = cam.min(0) - REACH_M - CELL_M
    shape = tuple(np.ceil((cam.max(0) + REACH_M + CELL_M - lo) / CELL_M).astype(int) + 1)
    C = np.zeros(shape, np.float32)
    ij = np.floor((cam - lo) / CELL_M).astype(int)
    C[ij[:, 0], ij[:, 1], ij[:, 2]] = 1
    FC = fft.rfftn(ndimage.binary_dilation(C).astype(np.float32), workers=-1)  # dilated: stereo noise, sampling
    lid = np.vstack([v['src'] for v in vs])
    lid = lid[np.linalg.norm(lid, axis=1) < np.linalg.norm(cam, axis=1).max() + REACH_M]
    if len(lid) > 40000:
        lid = lid[np.random.default_rng(0).choice(len(lid), 40000, replace=False)]
    r = int(np.ceil(REACH_M / CELL_M))
    idx = np.r_[0:r + 1, -r:0]  # shifts of +-r cells (FFT wrap-around order)
    shifts = np.stack(np.meshgrid(idx, idx, idx, indexing='ij'), -1) * CELL_M
    inside = np.linalg.norm(shifts, axis=-1) <= REACH_M
    Rs = rotations() if down is None else level_rotations(*down)
    found = []
    for k, R in enumerate(Rs):
        if k % 200 == 0:
            progress(k / len(Rs), f'Trying orientations {k + 1:,} / {len(Rs):,}')
        q = lid @ R.T
        ij = np.floor((q - lo) / CELL_M).astype(int)
        ok = ((ij >= 0) & (ij < shape)).all(1)
        L = np.zeros(shape, np.float32)
        L[ij[ok, 0], ij[ok, 1], ij[ok, 2]] = 1
        corr = fft.irfftn(FC * np.conj(fft.rfftn(L, workers=-1)), s=shape, workers=-1)  # corr[s] = sum C[x + s] L[x]
        sub = np.where(inside, corr[np.ix_(idx % shape[0], idx % shape[1], idx % shape[2])], -1)
        m = np.unravel_index(np.argmax(sub), sub.shape)
        T = np.eye(4)
        T[:3, :3], T[:3, 3] = R, shifts[m]
        found.append((float(sub[m]), T))
    found.sort(key=lambda f: -f[0])
    out = []
    for ov, T in found:  # the best, at least DIFF_DEG apart (neighbouring orientations find the same pose)
        if all(CF.angle_deg(T[:3, :3], o[1][:3, :3]) > DIFF_DEG or np.linalg.norm(T[:3, 3] - o[1][:3, 3]) > DIFF_M for o in out):
            out.append((ov, T))
        if len(out) == keep:
            break
    return out


def different(Ta, Tb, deg=RIVAL_DEG, m=RIVAL_M):
    return CF.angle_deg(Ta[:3, :3], Tb[:3, :3]) > deg or np.linalg.norm(Ta[:3, 3] - Tb[:3, 3]) > m


def shortlist(vs, cands, keep=KEEP, tol=0.15):
    """The `keep` coarse starts whose depth score (loose: a 15 cm match, 30k lidar points a view) is best."""
    rng = np.random.default_rng(1)
    sub = []
    for v in vs:
        i = rng.choice(len(v['lidar']), min(len(v['lidar']), 30000), replace=False)
        sub.append({**v, 'lidar': v['lidar'][i], 'up': v['up'][i]})
    ranked = sorted(cands, key=lambda c: -sum(score(v, c[1], tol)[0] for v in sub))
    return ranked[:keep]


def solve(views, saved=None, T_lh=None, progress=None):
    """T_cam_lidar (Livox frame) from `views` (make_view), with no layout assumed. `saved`: a previous T_cam_lidar tried
    as one more start; `T_lh`: Hesai -> Livox, for the Hesai's heading. Raises ValueError when too little off-plane
    structure matches, or when a clearly different pose fits nearly as well (the scene does not pin the pose down)."""
    say = progress or (lambda f, m: None)
    rng = np.random.default_rng(0)
    say(0.0, 'Preparing clouds')
    vs = [_prep(v, rng) for v in views]
    down = None
    if all(v.get('down_cam') is not None and v.get('down_lidar') is not None for v in vs):
        down = (unit(np.mean([v['down_lidar'] for v in vs], 0)), unit(np.mean([v['down_cam'] for v in vs], 0)))
    grav = (lambda T: float(np.degrees(np.arccos(np.clip((T[:3, :3] @ down[0]) @ down[1], -1, 1))))) if down else (lambda T: None)
    cands = coarse(vs, lambda f, m: say(0.02 + 0.5 * f, m), down=down)
    say(0.53, 'Ranking the best orientations')
    starts = {f'search{k}': T for k, (_, T) in enumerate(shortlist(vs, cands))}
    if saved is not None:
        starts['saved'] = np.asarray(saved, float)
    out = []
    for k, (name, T0) in enumerate(starts.items()):
        say(0.62 + 0.36 * k / len(starts), f'Refining start {k + 1} / {len(starts)}')
        T = icp(vs, T0)
        if T is None or np.linalg.norm(T[:3, 3]) > REACH_M + 0.2:  # ICP walked off: no rig is that far apart
            continue
        if down is not None and grav(T) > GRAV_DEG:  # the IMUs disagree about down: not this rig
            continue
        s = [score(v, T) for v in vs]
        out.append((sum(g for g, _, _ in s), name, T, s))
    if not out:
        raise ValueError('no start converged' + (' with the two IMUs agreeing on down' if down else '')
                         + ': is the lidar running, and does the camera see what the lidar sees?')
    out.sort(key=lambda r: r[0], reverse=True)
    good, name, T, s = out[0]
    if good < MIN_GOOD:
        raise ValueError(f'only {good} lidar points off the dominant plane match the ZED depth (need {MIN_GOOD}): '
                         'put more upright structure (the lander, boxes, a corner) 1–4 m in front of the camera')
    rival = next((o for o in out[1:] if different(T, o[2])), None)
    ratio = rival[0] / good if rival else 0.0
    if ratio >= AMBIG:
        raise ValueError(f'two clearly different poses fit nearly as well ({rival[0]:,} vs {good:,} matched points): '
                         'the scene does not pin the pose down. Add structure at other depths and directions (boxes, a '
                         'corner, the lander turned), or add a view with the scene changed')
    agree = sum(not different(T, o[2], AGREE_DEG, AGREE_M) for o in out[:TOP])
    R = T[:3, :3]
    rms = [r for _, _, r in s if np.isfinite(r)]
    say(1.0, 'Done')
    return {'T': T, 'good': good, 'seen': sum(n for _, n, _ in s), 'rms_mm': float(np.mean(rms) * 1000) if rms else None,
            'per_view': [{'good': g, 'seen': n} for g, n, _ in s], 'from_start': name, 'agree': int(agree),
            'starts': min(TOP, len(out)), 'rival': ratio, 'offset_cm': float(np.linalg.norm(T[:3, 3]) * 100),
            'gravity_deg': grav(T),
            'livox_x_deg': heading(R, [1, 0, 0]),
            'hesai_0_deg': heading(R @ np.asarray(T_lh)[:3, :3], [0, 1, 0]) if T_lh is not None else None,
            'boards': [board_check(v, T) for v in vs]}


def entry(res, K, size, resolution, n_views):
    """The `cameras[serial]` entry of calibration.json (the board method's keys where they apply, `method` = scene_depth)."""
    b = [x for x in res['boards'] if x and x['median_mm'] is not None]
    return {'T_cam_lidar': np.round(res['T'], 7).tolist(), 'frame': CF.FRAME, 'lidar_frame': 'livox', 'resolution': resolution,
            'intrinsics': {'fx': K[0, 0], 'fy': K[1, 1], 'cx': K[0, 2], 'cy': K[1, 2], 'width': size[0], 'height': size[1]},
            'method': 'scene_depth', 'n_views': n_views, 'matched_points': res['good'], 'rms_mm': res['rms_mm'],
            'board_mm': float(np.median([x['median_mm'] for x in b])) if b else None,
            'date': datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')}
