#!/usr/bin/env python3
"""Take the five steps of Lynx Studio, in both themes, to look at after a UI change.

    xvfb-run -a -s "-screen 0 1700x1100x24" env QT_QPA_PLATFORM=xcb LIBGL_ALWAYS_SOFTWARE=1 \\
        app/.venv/bin/python tools/screenshots.py OUT_DIR RECORDING [--size 1280x800] [--theme White] [--steps record]

Nothing here talks to a sensor or to this computer's network: Connect, Sync and Record show simulated sensors (rigd
replaying a generated test capture, "synced" set by this script), in a throwaway settings folder. RECORDING, a session
folder, is only read; Review and Calibrate show it. Opening a recording rebuilds missing or stale <stream>.idx files
beside the streams, so it is opened in a temporary folder with a link to each of its files, never in place. The Calibrate
result is made up for the picture (the recording's own calibration against a shifted copy of it, matched on its points):
it is not a solver run. A recording without a calibration.json has none to show.
Pictures are OUT_DIR/<prefix><n>_<step>_<dark|light>_<width>.png."""
import argparse
import atexit
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STOPPED = []  # the signals received


def stop(signum, frame):
    """A kill ends like Ctrl+C: the finally in `main` runs. Qt prints and drops an exception raised inside one of its
    callbacks, so the signal is remembered too (see `wait`)."""
    STOPPED.append(signum)
    raise KeyboardInterrupt


# the handlers and the cleanup first, so that no signal and no early exit (--help, a failed import) leaves the folder
TMP = None
signal.signal(signal.SIGINT, stop)
signal.signal(signal.SIGTERM, stop)
atexit.register(lambda: TMP and shutil.rmtree(TMP, ignore_errors=True))
TMP = Path(tempfile.mkdtemp(prefix='lynx-shots-'))
# before anything of the app or Qt is loaded: never the user's settings, runtime dir, helper (pkexec) or rigd
os.environ.update(XDG_CONFIG_HOME=str(TMP / 'config'), XDG_RUNTIME_DIR=str(TMP / 'run'), LYNX_TESTING='1',
                  LYNX_RIGD_EXTRA_ARGS='--no-hesai --no-livox --no-sbg')  # replaced by the replay below
os.environ.pop('LYNX_HELPER', None)
(TMP / 'run').mkdir(mode=0o700)
sys.path.insert(0, str(ROOT / 'app'))

from PySide6.QtWidgets import QApplication  # noqa: E402

from lynx_studio import calibration, fonts, system_checks  # noqa: E402
from lynx_studio.__main__ import grab, pump  # noqa: E402
from lynx_studio.calib import screen as calib_screen  # noqa: E402
from lynx_studio.calib.engine import KEYS, fitness, to_T  # noqa: E402
from lynx_studio.devices import screen as devices_screen  # noqa: E402
from lynx_studio.main_window import MainWindow  # noqa: E402
from lynx_studio.settings import APP, ORG, Settings  # noqa: E402

STEPS = (('1_connect', 4), ('2_sync', 3), ('3_calibrate', 2), ('4_record', 0), ('5_review', 1))
IP_JSON = json.dumps([{'ifname': 'rig0', 'operstate': 'UP', 'flags': ['UP'],
                       'addr_info': [{'family': 'inet', 'local': '192.168.1.100', 'prefixlen': 24}]}])


def offline():
    """Every look at this computer's network, clock and USB answers with a healthy, simulated rig."""
    def sh(cmd, timeout=2.0):
        return {'ip': IP_JSON, 'pgrep': '1000 ptp4l -i rig0 -m -S\n', 'systemctl': 'active\n',
                'pmc': 'portState MASTER\n'}.get(cmd[0], '')
    system_checks.sh = sh
    system_checks.ping = lambda ip, *a, **k: True
    system_checks.http_reachable = lambda ip, *a, **k: True
    system_checks.read_rmem_max = lambda *a: 32 << 20
    system_checks.read_wmem_max = lambda *a: 32 << 20
    system_checks.usb_scan = lambda: system_checks.usb.Scan([], [])
    system_checks.RIG_NIC_FILE = '/nonexistent/rig-nic'
    devices_screen.scan_cameras = lambda list_sdk=True: {'sdk': True, 'cameras': [], 'usb': system_checks.usb.Scan([], []),
                                                         'error': None}
    calibration.HESAI_LIVOX = TMP / 'none.json'
    calib_screen.open3d_missing = lambda: False  # nothing is solved here

    def guard(real, address):
        def wrapped(self, *a, **k):
            to = address(a)
            if isinstance(to, tuple) and str(to[0]).startswith('192.168.1.'):
                raise OSError(f'screenshots never reach the sensors: {to}')
            return real(self, *a, **k)
        return wrapped
    for name, address in (('connect', lambda a: a[0]), ('connect_ex', lambda a: a[0]), ('sendto', lambda a: a[-1])):
        setattr(socket.socket, name, guard(getattr(socket.socket, name), address))


def wait(app, done, seconds):
    """`pump`, ending the script when a signal came, even one that a Qt callback swallowed."""
    ok = pump(app, lambda: bool(STOPPED) or done(), seconds)
    if STOPPED:
        raise KeyboardInterrupt
    return ok


def replay_args():
    """rigd's replay of the tests' generated session: no lidar is opened."""
    r = subprocess.run(['cargo', 'run', '-q', '--release', '-p', 'rig-tools', '--example', 'mini_session', '--',
                        str(TMP / 'mini')], cwd=ROOT / 'core', check=True, capture_output=True, text=True)
    pcap, session = r.stdout.split()
    return ['--replay-pcap', pcap, '--replay-correction', str(Path(session) / 'hesai_correction.dat'),
            '--rate', '600', '--loop']  # packets a second: about the sensors' own frame rates


def simulate_sync(win):
    """rigd replaying a capture says nothing about clocks: the status the screens read says both lidars are locked."""
    real = win.rigd.view

    def view():
        v = real()
        if v['state'] != 'running':
            return v
        raw = {**v['raw'], 'tap_sndbuf': 8 << 20}
        for key, sync in (('hesai', {'state': 'ptp_locked', 'offset_ns': 19_000}), ('livox', {'state': 'ptp_synced'})):
            raw[key] = {**(raw.get(key) or {}), 'sync': sync, 'rcvbuf_actual': 32 << 20}
        return {**v, 'raw': raw}
    win.rigd.view = view


def mirror(recording, into):
    """`into`, a folder of its own with a link to each file of `recording`. What opening a recording writes (rebuilt
    .idx files: a new file renamed over the old name) lands here, over a link, and the source stays as it was."""
    for folder, _, files in os.walk(recording, followlinks=True):
        to = into / Path(folder).relative_to(recording)
        to.mkdir(parents=True)
        for name in files:
            (to / name).symlink_to(Path(folder) / name)


def tie_rigd():
    """rigd runs in a session of its own and replays in a loop, so make it end with this script however that ends (a
    kill or a crash too): it is started through a launcher that asks the kernel to signal it when its parent dies."""
    rigd = os.environ.get('LYNX_RIGD') or str(ROOT / 'core/target/release/rigd')
    tie = TMP / 'tie.py'
    tie.write_text('import ctypes, os, sys\n'
                   'ctypes.CDLL(None).prctl(1, 15)  # PR_SET_PDEATHSIG, SIGTERM\n'
                   f'os.execv({rigd!r}, [{rigd!r}, *sys.argv[1:]])\n')
    launcher = TMP / 'rigd'  # through sh: a `#!` line takes no path with a space in it
    launcher.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(tie))} "$@"\n')
    launcher.chmod(0o700)
    os.environ['LYNX_RIGD'] = str(launcher)


def open_recording(app, win, path):
    player = win.replay_player
    player.open(str(path))
    if not wait(app, lambda: player.ix is not None, 180):
        sys.exit(f'{path} did not open')
    player.go(player.ix.key(player.ix.n // 3))  # a frame from the middle, not the partial first one
    wait(app, lambda: player.shown is not None and player.shown == player.wanted, 120)


def show_result(app, win):
    """A result on Calibrate: the recording's calibration as the new one, and 4 degrees off it as the one in use."""
    calib = win.stack.widget(2)
    try:
        cal = calibration.valid(json.loads((calib.ix.path / 'calibration.json').read_text()))
    except (OSError, ValueError):
        cal = None
    if cal is None:
        print('The recording has no usable calibration.json: Calibrate is shown without a result.', flush=True)
        return
    hes, liv = calib_screen.read_segment(calib.ix, calib.st.seg)
    tree = calib_screen.cKDTree(hes)
    new = {k: cal[k] for k in KEYS}
    old = {**new, 'yaw': new['yaw'] + 0.07, 'x': new['x'] + 0.05}
    calib.st.run = {**new, 'hesai': hes, 'livox': liv, 'agree': 5, 'starts': 5, 'seconds': 14.0, 'from_init': 'yaw0',
                    'current_fitness': fitness(liv, tree, to_T(old))[0], 'source': f'replay {calib.st.name}'}
    calib.st.tree, calib.st.cand, calib.st.cur, calib.st.tuned = tree, new, old, False
    calib.refresh(new_values=True)
    win.refresh_steps()


def main():
    a = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    a.add_argument('out', type=Path)
    a.add_argument('recording', type=Path)
    a.add_argument('--size', default='1600x1000')
    a.add_argument('--theme', choices=('Black', 'White', 'both'), default='both')
    a.add_argument('--steps', default='connect,sync,calibrate,record,review')
    a.add_argument('--prefix', default='')
    args = a.parse_args()
    width, height = (int(v) for v in args.size.split('x'))
    recording = args.recording.resolve()
    if not (recording / 'session.json').is_file():
        a.error(f'{recording} is not a recording: it has no session.json')
    args.out.mkdir(parents=True, exist_ok=True)
    win = None
    try:
        offline()
        tie_rigd()
        os.environ['LYNX_RIGD_EXTRA_ARGS'] = shlex.join(replay_args())
        app = QApplication([])
        app.setOrganizationName(ORG)
        app.setApplicationName(APP)
        fonts.load()
        copy = TMP / 'recordings' / recording.name  # a list of this one recording only
        mirror(recording, copy)
        settings = Settings()
        settings.recordings_root = str(copy.parent)
        settings.streams = ['hesai', 'livox_points', 'livox_imu']
        win = MainWindow(settings)
        simulate_sync(win)
        win.resize(width, height)
        win.show()
        open_recording(app, win, copy)
        win.rigd.start('preview')
        if not wait(app, lambda: win.rigd.view()['state'] == 'running', 30):
            sys.exit(f"rigd did not start: {win.rigd.view()['message']}")
        steps = [(name, i) for name, i in STEPS if name.split('_')[1] in args.steps.split(',')]
        for theme in ('Black', 'White') if args.theme == 'both' else (args.theme,):
            win.build(theme)  # build() does not save the theme
            win.resize(width, height)
            win.go(2)
            wait(app, lambda: win.stack.widget(2).ix is not None, 30)
            show_result(app, win)
            for name, i in steps:
                win.go(i)
                wait(app, lambda: False, 6 if i != 3 else 14)  # Sync draws its offset trace from a few seconds of status
                if i == 0:  # the rebuild makes rigd's tap drop frames for a moment
                    wait(app, lambda: win.stack.widget(0).view.tag is None, 10)
                file = args.out / f"{args.prefix}{name}_{'dark' if theme == 'Black' else 'light'}_{width}.png"
                grab(win).save(str(file))
                print(file, flush=True)
        wait(app, lambda: True, 0)  # a signal swallowed in the last grab
    finally:
        try:
            if win:
                win.rigd.stop_sync(10)
                win.close()
        finally:
            shutil.rmtree(TMP, ignore_errors=True)


if __name__ == '__main__':
    main()
