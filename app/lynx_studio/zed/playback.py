"""A recorded ZED (.svo2) for the Replay tab: the frame the UI asks for, with its depth when asked, in shared memory in
the live preview's format (shm.py). Runs on the system python3 the ZED SDK installs into, like lynx-zed:

    python3 -m lynx_studio.zed.playback --svo FILE --key KEY

KEY names the shared memory (`replay-<serial>`, never a live camera's): the image in shm.shm_path(KEY), image + depth (m)
in shm.depth_path(KEY), a status JSON at shm.status_path(KEY) (state, frames, pos, image_ts_ns, depth_mode, error).
The UI asks through req_path(KEY), a JSON heartbeat: {"pos": SVO frame, "width": preview px, "depth": zed.depth settings
or null}; the playback grabs that frame (depth is recomputed by the SDK, on the GPU) whenever the request changes, and
exits when the request is older than REQ_FRESH_S (the Replay tab closed or the app gone) or on SIGTERM.
Depth stabilisation is off: frames are visited in any order, so there is no sequence to stabilise over.
"""
import argparse
import json
import os
import signal
import sys
import time

from lynx_studio.zed import depth as zdepth
from lynx_studio.zed import shm

try:
    import pyzed.sl as sl
except ImportError:  # the UI imports this module (req_path, write_req) without the SDK
    sl = None

REQ_FRESH_S = 10.0  # the UI refreshes the request every second
POLL_S = 0.02
MAX_W = 1920


def req_path(key):
    return f'/dev/shm/lynx-zed-{key}.req'


def write_req(key, pos, width, depth):
    """The UI's side: ask for SVO frame `pos` at `width` px, with depth settings `depth` (zed.depth dict) or None."""
    shm._flag(req_path(key), {'pos': int(pos), 'width': int(width), 'depth': depth})


def read_req(key, now=None):
    p = req_path(key)
    try:
        if (time.time() if now is None else now) - os.stat(p).st_mtime > REQ_FRESH_S:
            return None
        with open(p) as f:
            r = json.load(f)
        return r if isinstance(r, dict) and isinstance(r.get('pos'), int) else None
    except (OSError, ValueError):
        return None


class Playback:
    def __init__(self, svo, key):
        self.svo, self.key, self.cam, self.dinit, self.stop = svo, key, None, None, False
        self.status = {'state': 'starting', 'svo': svo, 'frames': None, 'pos': None, 'image_ts_ns': None,
                       'depth_mode': None, 'error': None, 'pid': os.getpid()}
        self.img_w = self.dep_w = None
        self.writers = {}

    def publish(self, **kw):
        self.status.update(kw)
        tmp = f'{shm.status_path(self.key)}.{os.getpid()}.tmp'
        with open(tmp, 'w') as f:
            json.dump(self.status, f)
        os.replace(tmp, shm.status_path(self.key))

    def open(self, dinit):
        """Open the SVO with depth per `dinit` (zdepth.init_params) or none. None or the reason it failed."""
        if self.cam is not None:
            self.cam.close()
        ip = sl.InitParameters()
        ip.set_from_svo_file(self.svo)
        ip.svo_real_time_mode = False
        ip.depth_mode = sl.DEPTH_MODE.NONE
        if dinit:
            for k, v in dinit.items():
                setattr(ip, k, getattr(sl.DEPTH_MODE, v) if k == 'depth_mode' else v)
            ip.depth_stabilization = 0
        ip.sdk_verbose = 0
        self.cam = sl.Camera()
        e = self.cam.open(ip)
        if e != sl.ERROR_CODE.SUCCESS:
            self.cam = None
            return f'could not open {os.path.basename(self.svo)}{" with depth" if dinit else ""}: {e}'
        self.dinit = dinit
        res = self.cam.get_camera_information().camera_configuration.resolution
        self.full = (res.width, res.height)
        self.publish(frames=self.cam.get_svo_number_of_frames(), full=list(self.full),
                     depth_mode=self.cam.get_init_parameters().depth_mode.name if dinit else None)
        return None

    def writer(self, name, path, nbytes):
        w = self.writers.get(name)
        if w is None or len(w.mm) < shm.HEADER + nbytes:
            if w is not None:
                w.close()
            w = self.writers[name] = shm.ShmWriter(path, nbytes)
        return w

    def show(self, req):
        """Grab SVO frame req['pos'] and publish it (and its depth when asked)."""
        want = zdepth.init_params(req['depth']) if req.get('depth') is not None else None
        if (want is None) != (self.dinit is None) or (want and want != self.dinit):
            err = self.open(want)
            if err and want:  # depth would not open (a model not ready, a GPU too small): the image alone
                self.publish(error=err)
                err = self.open(None)
            if err:
                return err
        n = self.cam.get_svo_number_of_frames()
        pos = min(max(int(req['pos']), 0), max(n - 1, 0))
        self.cam.set_svo_position(pos)
        rt = sl.RuntimeParameters()
        if self.dinit and req.get('depth') is not None:
            for k, v in zdepth.runtime_params(req['depth']).items():
                setattr(rt, k, v)
        rt.enable_depth = self.dinit is not None
        e = self.cam.grab(rt)
        if e != sl.ERROR_CODE.SUCCESS:
            return f'frame {pos}: {e}'
        ts = self.cam.get_timestamp(sl.TIME_REFERENCE.IMAGE).get_nanoseconds()
        fw, fh = self.full
        pw = min(fw, max(320, int(req.get('width') or 960)), MAX_W)
        res = sl.Resolution(pw, round(fh * pw / fw / 2) * 2)
        mat = sl.Mat()
        if self.cam.retrieve_image(mat, sl.VIEW.LEFT, sl.MEM.CPU, res) != sl.ERROR_CODE.SUCCESS:
            return f'frame {pos}: no image'
        img = mat.get_data()[:, :, :3]
        self.writer('img', shm.shm_path(self.key), img.nbytes).publish(img, ts)
        if self.dinit:
            dm = sl.Mat()
            if self.cam.retrieve_measure(dm, sl.MEASURE.DEPTH, sl.MEM.CPU, res) == sl.ERROR_CODE.SUCCESS:
                self.writer('depth', shm.depth_path(self.key), img.nbytes + res.width * res.height * 4).publish(
                    img, ts, depth=dm.get_data() / 1000)  # the SDK's depth is in mm
        self.publish(state='running', pos=pos, image_ts_ns=ts, error=None)
        return None

    def run(self):
        last = None
        while not self.stop:
            req = read_req(self.key)
            if req is None:
                break  # nobody asks any more
            if req != last:
                err = self.show(req)
                if err:
                    self.publish(error=err)
                last = req
            time.sleep(POLL_S)
        self.publish(state='stopped')
        if self.cam is not None:
            self.cam.close()
        for w in self.writers.values():
            w.close()


def main(argv=None):
    ap = argparse.ArgumentParser(prog='lynx-zed-playback')
    ap.add_argument('--svo', required=True)
    ap.add_argument('--key', required=True)
    a = ap.parse_args(argv)
    if sl is None:
        print('lynx-zed-playback: pyzed (the ZED SDK) is not installed for this python', file=sys.stderr)
        return 1
    p = Playback(a.svo, a.key)
    signal.signal(signal.SIGTERM, lambda *_: setattr(p, 'stop', True))
    err = p.open(None)
    if err:
        p.publish(state='failed', error=err)
        print(f'lynx-zed-playback: {err}', file=sys.stderr)
        return 1
    p.run()
    return 0


if __name__ == '__main__':
    sys.exit(main())
