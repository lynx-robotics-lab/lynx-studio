"""Replay's camera panel: the ZED frame index of a recording, frame lookup by time, the playback request heartbeat."""
import os
import time

import numpy as np
import rigpy

from lynx_studio.replay import camera
from lynx_studio.zed import playback
from lynx_studio.zed.capture import KIND_ZED_FRAME, pack_frame


def test_nearest():
    ts = np.array([100, 200, 300], np.int64)
    assert [camera.nearest(ts, t) for t in (0, 149, 151, 260, 999)] == [0, 0, 1, 2, 2]


def test_cameras_read_the_frame_index(tmp_path):
    w = rigpy.StreamWriter(str(tmp_path / 'zed_123_frame.rpk'), KIND_ZED_FRAME)
    for n, ts in ((0, 1000), (1, 1033), (3, 1100)):  # frame 2 dropped: its SVO index is skipped
        w.append(ts, ts, 0, pack_frame(n, ts, 5000, 40, 0))
    w.close()
    (tmp_path / 'zed_123.svo2').write_bytes(b'')
    meta = {'sensors': [{'id': 'hesai'}, {'id': 'zed_123'}, {'id': 'zed_456'}]}  # 456: no files, not listed
    cams = camera.cameras(tmp_path, meta)
    assert list(cams) == ['123']
    assert cams['123']['pos'].tolist() == [0, 1, 3] and cams['123']['ts'].tolist() == [1000, 1033, 1100]
    assert cams['123']['pos'][camera.nearest(cams['123']['ts'], 1090)] == 3


def test_a_stale_request_stops_the_playback(tmp_path, monkeypatch):
    monkeypatch.setattr(playback, 'req_path', lambda key: str(tmp_path / f'{key}.req'))
    playback.write_req('k', 7, 960, None)
    assert playback.read_req('k') == {'pos': 7, 'width': 960, 'depth': None}
    assert playback.read_req('k', now=time.time() + playback.REQ_FRESH_S + 1) is None
    os.unlink(playback.req_path('k'))
    assert playback.read_req('k') is None


def test_no_camera_no_panel(qapp):
    c = camera.ReplayCamera()
    c.set_session(None)
    assert c.isHidden() and c.proc is None
