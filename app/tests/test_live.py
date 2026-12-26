"""Live & Record: rigd process control, reattach, the tap and the screen, driven by rigd's hidden --replay-pcap (no lidars)."""
import os
import shlex
import socket
import signal
import json
import time

import numpy as np
import pytest
import rigpy
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest

from lynx_studio import progress
from lynx_studio.live import screen as S
from lynx_studio.live.rigd_client import RigdClient, alive, safe_name
from lynx_studio.main_window import MainWindow
from lynx_studio.replay import library
from lynx_studio.settings import Settings


def wait_until(qapp, cond, timeout=15.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, 'timed out'
        qapp.processEvents()
        time.sleep(0.005)


def rigd_pids(marker):
    """Pids of rigd processes whose command line mentions `marker` (this test's runtime dir)."""
    out = []
    for d in os.listdir('/proc'):
        if d.isdigit():
            try:
                if marker.encode() in open(f'/proc/{d}/cmdline', 'rb').read() and alive(int(d)):
                    out.append(int(d))
            except OSError:
                pass
    return out


@pytest.fixture
def replay(xdg, mini_session_files, monkeypatch):
    """Every rigd this test starts replays the mini pcap (looping, about real time); all are killed afterwards."""
    def use(*extra, loop=True, rate=600):
        args = ['--replay-pcap', mini_session_files['pcap'], '--replay-correction',
                mini_session_files['session'] / 'hesai_correction.dat', '--rate', rate, *(['--loop'] if loop else []), *extra]
        monkeypatch.setenv('LYNX_RIGD_EXTRA_ARGS', shlex.join(str(a) for a in args))
    use()
    use.rt = xdg.parent / 'run'
    yield use
    for pid in rigd_pids(str(use.rt)):
        os.kill(pid, signal.SIGKILL)
    time.sleep(0.1)


@pytest.fixture
def win(qapp, xdg, replay):
    w = MainWindow(Settings())
    yield w
    w.rigd.stop_sync(5)
    w.close()


def live(w):
    return w.findChildren(S.LiveScreen)[0]


def test_safe_name():
    assert safe_name(' parking lot/run#1 ') == 'parking_lot_run_1' and safe_name('  ') == 'session' and safe_name('a-b_c') == 'a-b_c'


def test_preview_shows_frames(qapp, win):
    win.rigd.start('preview')
    scr = live(win)
    wait_until(qapp, lambda: win.rigd.view()['state'] == 'running')
    names = lambda: {n for n, *_ in scr.view.layers}
    wait_until(qapp, lambda: names() == {'hes', 'liv'} and scr.last['imu'] is not None)
    assert len(scr.view.data) > 1000 and scr.last['hz']['imu'] > 50
    assert 'live' in win.status.text() or 'sensors' in win.status.text()
    wait_until(qapp, lambda: scr.h_tag.text() == 'Live')  # status is 1 Hz
    assert scr.rec.isEnabled() and scr.sync_warn.isVisibleTo(scr)  # replay is never PTP: the warning shows, Record still works
    assert scr.sync_warn.text() == S.UNSYNCED[0]
    win.rigd.stop(False)
    wait_until(qapp, lambda: win.rigd.view()['state'] == 'idle')
    wait_until(qapp, lambda: not scr.view.layers)  # a stopped preview must not leave stale points on screen


def test_record_creates_session_then_returns_to_preview(qapp, win):
    ended = []
    win.rigd.ended.connect(ended.append)
    scr = live(win)
    scr.name.setText('my run')
    assert scr.sensors_btn.text() == 'Start sensors' and scr.rec.isEnabled()
    win.rigd.start('preview')
    wait_until(qapp, lambda: win.rigd.view()['state'] == 'running')
    scr.rec.click()
    wait_until(qapp, lambda: win.rigd.view()['mode'] == 'record' and win.rigd.view()['state'] == 'running')
    wait_until(qapp, lambda: (win.rigd.view()['raw'].get('bytes') or 0) > 0)
    assert scr.rec.text().strip() == 'Stop and save' and 'my_run' in scr.path.text() and scr.bar.title.full == 'my_run'
    assert win.status.text().startswith('Recording') and win.status.state == 'rec'
    # the lidar view is off while recording (no points drawn); Show and Hide switch it either way while it runs
    assert scr.lidar_paused and scr.show_lidar.isVisibleTo(scr) and not scr.hide_lidar.isVisibleTo(scr) and scr.view.n == 0
    scr.show_lidar.click()
    assert not scr.lidar_paused and not scr.show_lidar.isVisibleTo(scr) and scr.hide_lidar.isVisibleTo(scr)
    scr.hide_lidar.click()
    assert scr.lidar_paused and scr.show_lidar.isVisibleTo(scr) and not scr.hide_lidar.isVisibleTo(scr)
    wait_until(qapp, lambda: scr.rec.isEnabled())
    scr.rec.click()  # stop: finalises, then back to preview
    wait_until(qapp, lambda: ended and win.rigd.view()['mode'] == 'preview' and win.rigd.view()['state'] == 'running')
    assert not scr.lidar_paused and not scr.show_lidar.isVisibleTo(scr) and not scr.hide_lidar.isVisibleTo(scr)  # back on
    s = rigpy.Session(ended[0])
    assert 'hesai' in s.streams and s.frame_count('hesai') > 0 and ended[0].endswith('_my_run')
    rows = library.scan(win.settings.recordings_root)  # and it is in the Replay library
    assert [r['path'] for r in rows] == [ended[0]] and rows[0]['badge'][0] != 'DAMAGED'


def test_reattach_after_ui_crash(qapp, xdg, replay):
    a = RigdClient(Settings(), interval=100)
    a.start('record', 'crash')
    wait_until(qapp, lambda: a.view()['state'] == 'running' and (a.view()['raw'].get('bytes') or 0) > 0)
    pid, session = a.pid, a.view()['session_dir']
    a.close()
    del a  # the UI dies; rigd, detached, keeps recording
    assert alive(pid)
    b = RigdClient(Settings(), interval=100)
    assert b.pid == pid and b.mode == 'record'
    v = b.view()
    assert v['state'] == 'running' and v['session_dir'] == session
    t0 = v['raw']['bytes']
    wait_until(qapp, lambda: b.view()['raw']['bytes'] > t0)  # live status again, not a snapshot
    ended = []
    b.ended.connect(ended.append)
    b.stop(False)
    wait_until(qapp, lambda: b.view()['state'] == 'idle')
    assert ended == [session] and not alive(pid)
    assert rigpy.Session(session).frame_count('hesai') > 0
    b.close()


def test_reattach_through_window_shows_elapsed(qapp, xdg, replay):
    a = RigdClient(Settings(), interval=100)
    a.start('record', 'again')
    wait_until(qapp, lambda: a.view()['state'] == 'running')
    a.close()
    w = MainWindow(Settings())
    try:
        assert w.rigd.view()['mode'] == 'record'
        scr = live(w)
        assert scr.rec.text().strip() == 'Stop and save' and not scr.name.isEnabled()
        wait_until(qapp, lambda: scr.elapsed.text() != '00:00' or time.sleep(0.1))
    finally:
        w.rigd.stop_sync(5)
        w.close()


def test_live_dropout_shown(qapp, win, replay):
    replay(loop=False, rate=1500)  # the replay ends after about 1 s and then goes silent, like a lidar that was unplugged
    win.rigd.start('preview')
    scr = live(win)
    wait_until(qapp, lambda: win.rigd.view()['state'] == 'running')
    wait_until(qapp, lambda: scr.hl['hesai'][0] == 'red', 20)
    assert 'No data for' in scr.hl['hesai'][1] and scr.h_tag.text().startswith('No data for')
    assert scr.view.tag[2] == 'rec' and 'dropout' in win.status.text()
    qapp.processEvents()
    assert scr.grab().width() > 0  # and the UI still paints


def test_exit_codes_map_to_messages(qapp, xdg, tmp_path, monkeypatch):
    fake = tmp_path / 'fake_rigd'
    for code, want in ((2, 'port busy: udp 2368 held by pid 7'), (3, 'disk full'), (4, 'sensor not found')):
        fake.write_text(f'#!/bin/sh\necho "udp 2368 held by pid 7" >&2\nexit {code}\n')
        fake.chmod(0o755)
        monkeypatch.setenv('LYNX_RIGD', str(fake))
        monkeypatch.setenv('LYNX_RIGD_EXTRA_ARGS', '')
        c = RigdClient(Settings(), interval=50)
        c.start('preview')
        wait_until(qapp, lambda: c.view()['state'] == 'failed')
        assert c.view()['message'] == want
        c.close()


def test_failed_status_file_gives_the_error(qapp, xdg, replay, monkeypatch):
    replay('--replay-start-delay', '0')
    monkeypatch.setenv('LYNX_RIGD_EXTRA_ARGS', '--replay-pcap /nonexistent.pcap')  # the replay sensor cannot open it: exit 4
    c = RigdClient(Settings(), interval=50)
    c.start('preview')
    wait_until(qapp, lambda: c.view()['state'] == 'failed')
    assert c.view()['message'] == 'sensor not found' and 'nonexistent' in c.view()['detail']
    c.close()


def test_start_record_stops_preview_first(qapp, win):
    win.rigd.start('preview')
    wait_until(qapp, lambda: win.rigd.view()['state'] == 'running')
    first = win.rigd.pid
    win.rigd.start('record', 'x')
    assert win.rigd.view()['state'] == 'stopping'  # async: the GUI is not blocked on the old rigd
    wait_until(qapp, lambda: win.rigd.view()['mode'] == 'record' and win.rigd.view()['state'] == 'running')
    assert win.rigd.pid != first and not alive(first)


@pytest.mark.parametrize('choice', ['keep', 'stop', 'cancel'])
def test_quit_while_recording_asks(qapp, xdg, replay, monkeypatch, choice):
    w = MainWindow(Settings())
    w.rigd.start('record', 'quit')
    wait_until(qapp, lambda: w.rigd.view()['state'] == 'running')
    pid = w.rigd.pid
    monkeypatch.setattr(w, 'ask_quit', lambda: choice)
    assert w.close() == (choice != 'cancel')
    time.sleep(0.2)
    assert alive(pid) == (choice != 'stop')  # keep: still recording in the background; stop: finalised
    if choice == 'cancel':
        w.rigd.stop_sync(5)
        w.close()
    elif alive(pid):
        os.kill(pid, signal.SIGINT)


def test_tap_replaces_stale_socket_but_not_a_live_one(qapp, xdg):
    from lynx_studio.live.tap import Tap

    stale = Tap()
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    dead.bind(str(stale.path))  # a crashed UI leaves its socket file behind
    dead.close()
    assert stale.path.exists()
    fresh = Tap()
    fresh.start()
    assert fresh.error is None and fresh.path.exists()
    other = Tap()
    other.start()  # `fresh` is alive and bound: do not steal its socket
    assert 'in use' in other.error
    fresh.stop()
    assert not fresh.path.exists()  # closing unbinds
    assert other.reader is None
    other.stop()
    stale.stop()


def test_health_and_growth():
    t = 1000.0
    s = lambda **k: {'connected': True, 'last_rx_ns': int(t * 1e9), 'points_last_rx_ns': int(t * 1e9), 'imu_last_rx_ns': int(t * 1e9),
                     'packets': 100, 'stalled_ns': 0, 'lost': 0, 'loss_exact': False, **k}
    raw = {'t': t, 'pid': 1, 'hesai': s(), 'livox': s(), 'tap_dropped': 0}
    none = S.growth(raw, None)
    assert S.health(raw, none, t + 0.5) == {'hesai': ('ok', 'Live'), 'livox': ('ok', 'Live')}
    old = dict(raw['hesai'], last_rx_ns=int((t - 3) * 1e9))
    h = S.health({**raw, 'hesai': old}, none, t)
    assert h['hesai'] == ('red', 'No data for 3 s') and h['livox'][0] == 'ok'
    imu = S.health({**raw, 'livox': s(imu_last_rx_ns=int((t - 3) * 1e9))}, none, t)['livox']
    assert imu[0] == 'red' and imu[1] == 'IMU: no data for 3 s'  # an IMU-only outage names the stream
    # a status that has itself stopped updating is measured against the wall clock
    assert S.health(raw, none, t + 10)['hesai'][0] == 'red'
    assert S.health({**raw, 'livox': s(last_rx_ns=0, points_last_rx_ns=0, imu_last_rx_ns=0)}, none, t)['livox'][0] == 'wait'
    assert S.health({'t': t, 'hesai': None, 'livox': s()}, none, t)['hesai'] == ('off', 'Not running')
    nxt = {**raw, 't': t + 1, 'hesai': s(packets=3700, stalled_ns=5), 'tap_dropped': 4}
    g = S.growth(nxt, raw)
    assert g['tap'] and g['stalled']['hesai'] and not g['stalled']['livox'] and g['pps']['hesai'] == 3600
    assert S.health(nxt, g, t + 1)['hesai'][1] == S.STALLED
    assert not S.growth({**nxt, 'pid': 2}, raw)['tap']  # a new rigd run is not "growth"


def test_adopts_starting_rigd_despite_stale_pid_file(qapp, xdg, replay):
    import subprocess

    rt = replay.rt / 'lynx-studio'
    replay('--replay-start-delay', '3')  # rigd writes `starting`, then waits before its pid file
    c = RigdClient(Settings())
    cmd = c.command('preview')
    c.close()
    (rt / 'rigd.pid').write_text('999999\n')  # a dead pid left by a crash
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        wait_until(qapp, lambda: (rt / 'status.json').exists())
        b = RigdClient(Settings())
        assert b.pid == p.pid and b.view()['state'] == 'starting'
        b.close()
    finally:
        p.send_signal(signal.SIGINT)
        p.wait(10)


def test_second_record_is_ignored_and_log_appends(qapp, win):
    win.rigd.start('record', 'one')
    wait_until(qapp, lambda: win.rigd.view()['state'] == 'running')
    pid = win.rigd.pid
    win.rigd.start('record', 'two')
    assert win.rigd.pid == pid and win.rigd.pending is None and win.rigd.view()['state'] == 'running'
    win.rigd.stop(False)
    wait_until(qapp, lambda: win.rigd.view()['state'] == 'idle')
    win.rigd.start('preview')
    wait_until(qapp, lambda: win.rigd.view()['state'] == 'running')
    assert win.rigd.log.read_text().count('=== rigd launch') == 2  # appended, one separator per launch


def test_extra_args_only_under_testing_flag(xdg, monkeypatch):
    monkeypatch.setenv('LYNX_RIGD_EXTRA_ARGS', '--replay-pcap /x.pcap')
    c = RigdClient(Settings())
    assert '--replay-pcap' in c.command('preview')
    monkeypatch.delenv('LYNX_TESTING')
    assert '--replay-pcap' not in c.command('preview')
    c.close()


def test_stuck_rigd_reads_not_responding(qapp, win, monkeypatch):
    from lynx_studio.live import rigd_client

    monkeypatch.setattr(rigd_client, 'RESPONSE_S', 1.5)
    win.rigd.start('preview')
    wait_until(qapp, lambda: win.rigd.view()['state'] == 'running')
    pid = win.rigd.pid
    os.kill(pid, signal.SIGSTOP)  # alive, but its status file stops being rewritten
    try:
        wait_until(qapp, lambda: win.rigd.view()['message'] == 'rigd not responding', 10)
        assert 'NOT RESPONDING' in live(win).alert.text().upper() and 'not responding' in win.status.text()
    finally:
        os.kill(pid, signal.SIGCONT)
    wait_until(qapp, lambda: win.rigd.view()['message'] == '')


def test_autostart_setting_and_menu(qapp, xdg):
    s = Settings()
    assert s.autostart_preview is True
    s.autostart_preview = False
    assert Settings().autostart_preview is False


def test_instance_lock(qapp, xdg):
    from lynx_studio.__main__ import instance_lock

    first = instance_lock()
    assert first is not None and instance_lock() is None  # a second app finds the lock held
    first.unlock()
    assert instance_lock() is not None


def test_tap_error_reaches_the_alert(qapp, xdg, replay):
    w = MainWindow(Settings())
    try:
        w.tap.error = 'live view unavailable: x'
        w.rigd.changed.emit(w.rigd.view())
        assert 'LIVE VIEW UNAVAILABLE' in live(w).alert.text().upper()
    finally:
        w.close()


def test_our_own_stop_killed_by_sigint_is_clean_and_keeps_the_pending_launch(qapp, xdg, tmp_path, monkeypatch):
    fake = tmp_path / 'fake_rigd'
    fake.write_text('#!/bin/sh\nexec sleep 30\n')  # no handler: SIGINT kills it, as when it arrives before rigd's handler is up
    fake.chmod(0o755)
    monkeypatch.setenv('LYNX_RIGD', str(fake))
    monkeypatch.setenv('LYNX_RIGD_EXTRA_ARGS', '')
    c = RigdClient(Settings(), interval=50)
    try:
        c.start('preview')
        c.start('record', 'x')  # preview is stopped, then record starts
        wait_until(qapp, lambda: c.mode == 'record' and c.pid is not None and c.stop_t is None)
        assert c.view()['message'] == '' and c.view()['state'] != 'failed'
        c.stop(False)
        wait_until(qapp, lambda: c.view()['state'] == 'idle')
        assert c.view()['message'] == ''
    finally:
        c.close()
        if c.proc:
            c.proc.kill()


def test_footer_says_estimated_loss_and_live_card_follows_the_ips(qapp, win):
    scr = live(win)
    scr.last = {'hz': {'hes': 10.0, 'liv': 10.0, 'imu': 200.0}}
    hs = {'lost': 3, 'loss_exact': False}
    raw = {'hesai': hs, 'livox': {'lost': 0, 'loss_exact': True}}
    v = {'state': 'running', 'mode': 'preview', 'raw': raw, 'message': '', 'detail': '', 'pid': 1, 'session_dir': None}
    scr.header(v)
    assert win.rates.text().endswith('3 packets lost (estimated)')
    hs['loss_exact'] = True
    scr.header(v)
    assert win.rates.text().endswith('3 packets lost')
    win.settings.hesai_ip, win.settings.livox_ip = '10.9.9.2', '10.9.9.3'
    scr.on_view(win.rigd.view())
    assert '10.9.9.2' in scr.h_addr.text() and '10.9.9.3' in scr.l_addr.text()


def test_long_save_path_is_elided_in_the_middle_with_a_tooltip(qapp, win):
    scr = live(win)
    scr.path.set_full('Saved to ~/' + 'very_long_folder/' * 12 + '2026-11-26_session')
    scr.path.resize(240, 20)
    assert '…' in scr.path.text() and scr.path.text().startswith('Saved to') and scr.path.text().endswith('session')
    assert scr.path.toolTip() == scr.path.full
    scr.path.set_full('Saved to ~/x')
    assert scr.path.text() == 'Saved to ~/x' and scr.path.toolTip() == ''


def test_skipping_tag_follows_rigd_tap_dropped_only(qapp, win):
    scr = live(win)
    raw = {'pid': 1, 'hesai': None, 'livox': None, 'tap_dropped': 5}
    v = {'state': 'running', 'mode': 'preview', 'raw': raw, 'message': '', 'detail': '', 'pid': 1, 'session_dir': None}
    scr.v = v
    scr.hl = {'hesai': ('ok', ''), 'livox': ('ok', '')}
    scr.grew = S.growth(raw, None)
    scr.refresh_view()
    assert scr.view.tag is None
    scr.grew = S.growth({**raw, 'tap_dropped': 9}, raw)  # rigd dropped packets into the preview
    scr.refresh_view()
    assert scr.view.tag and scr.view.tag[1] == 'The live view is skipping frames'
    scr.grew = S.growth(raw, raw)
    scr.refresh_view()
    assert scr.view.tag is None
    assert not hasattr(win.tap, 'lost')  # frames the UI skips on its own are not shown as loss


def test_streams_args():
    from lynx_studio.live.rigd_client import streams_args

    assert streams_args(['livox_imu', 'hesai']) == ['--streams', 'hesai,livox_imu']  # rigd's order
    assert streams_args(['livox_points', 'sbg', 'zed']) == ['--streams', 'livox_points,sbg']  # unknown names dropped
    assert streams_args(['hesai', 'livox_points', 'livox_imu']) == ['--streams', 'hesai,livox_points,livox_imu']
    cams = [{'serial': 7, 'resolution': 'HD720', 'fps': 30, 'enabled': True}, {'serial': 8, 'resolution': 'VGA', 'fps': 60, 'enabled': False}]
    a = streams_args(['zed_7_frame', 'hesai', 'zed_7_imu', 'zed_8_imu', 'zed_9_imu'], cams)
    assert a[:4] == ['--streams', 'hesai,zed_7_frame,zed_7_imu', '--zed', '7:HD720:30']  # disabled / unconfigured cameras dropped
    assert a[4] == '--zed-python' and a[6] == '--zed-app-dir' and os.path.isfile(os.path.join(a[7], 'lynx_studio/zed/capture.py'))
    assert streams_args(['hesai'], cams) == ['--streams', 'hesai']  # a camera with no stream selected does not run
    assert streams_args(['zed_8_imu'], cams) == ['--streams', 'hesai,livox_points,livox_imu,sbg']  # never an empty --streams


def test_streams_panel_persists_and_reaches_rigd(qapp, win):
    lv = live(win)
    assert win.settings.streams == ['hesai', 'livox_points', 'livox_imu', 'sbg']  # default: all
    lv.stream_boxes['livox_imu'].setChecked(False)
    lv.stream_boxes['sbg'].setChecked(False)
    assert win.settings.streams == ['hesai', 'livox_points']
    cmd = win.rigd.command('record', 'x')
    assert cmd[cmd.index('--streams') + 1] == 'hesai,livox_points'
    for n in ('hesai', 'livox_points'):  # the last stream can't be unticked
        lv.stream_boxes[n].setChecked(False)
    assert win.settings.streams == ['livox_points'] and lv.stream_boxes['livox_points'].isChecked()
    win.rigd.start('record', 'streams')
    wait_until(qapp, lambda: win.rigd.view()['state'] == 'running')
    assert not any(b.isEnabled() for b in lv.stream_boxes.values())  # locked while recording
    assert win.settings.streams == ['livox_points']
    win.rigd.stop(False)
    wait_until(qapp, lambda: win.rigd.view()['state'] == 'idle')
    assert all(b.isEnabled() for n, b in lv.stream_boxes.items() if n != 'sbg')
    assert lv.stream_boxes['sbg'].isEnabled() == S.sbg_detected({})  # only with a USB serial port to look on


def test_zed_camera_on_the_record_screen(qapp, win):
    """An enabled camera gets a stream box (its two streams, and --zed for rigd) and an image view fed from shared memory."""
    import numpy as np

    from lynx_studio.live.camera import CameraView, overlay
    from lynx_studio.zed import shm

    serial = 99000077
    win.settings.cameras = [{'serial': serial, 'resolution': 'VGA', 'fps': 60, 'enabled': True}]
    lv = live(win)
    lv.sync_cameras()
    box = lv.zed_boxes[serial]
    assert not box.isChecked() and list(lv.strip.tiles) == [serial] and list(lv.cams_ws.cells) == [serial]
    box.setChecked(True)
    assert f'zed_{serial}_imu' in win.settings.streams
    cmd = win.rigd.command('preview')
    assert cmd[cmd.index('--zed') + 1] == f'{serial}:VGA:60' and f'zed_{serial}_frame' in cmd[cmd.index('--streams') + 1]
    for n in ('hesai', 'livox_points', 'livox_imu', 'sbg'):  # the camera alone is a valid selection
        lv.stream_boxes[n].setChecked(False)
    assert win.settings.streams == [f'zed_{serial}_frame', f'zed_{serial}_imu']
    box.setChecked(False)
    assert box.isChecked(), 'the last stream cannot be unticked'

    view = CameraView(serial)
    w = shm.ShmWriter(shm.shm_path(serial), 64 * 36 * 3)
    try:
        img = np.zeros((36, 64, 3), np.uint8)
        img[..., 2] = 255  # BGR: red
        w.publish(img, 1)
        view.poll()
        assert view.img is None  # not running: no image, never a stale one
        view.set_status({'state': 'running', 'fps': 59.9, 'dropped': 1})
        view.poll()
        assert view.img.width() == 64 and view.img.pixelColor(3, 3).red() == 255 and view.img.pixelColor(3, 3).blue() == 0
        view.resize(320, 180)
        assert view.grab().width() == 320
        view.set_status({'state': 'failed', 'error': 'camera not found'})
        assert view.img is None
    finally:
        w.close()
    assert overlay(serial, {'state': 'running', 'fps': 59.94, 'dropped': 3}) == (f'ZED 2i {serial}', '59.9 fps, 3 dropped', True)
    assert overlay(serial, {'state': 'running', 'fps': 15, 'dropped': 0, 'latency_ms': {'min': 61.2, 'mean': 63.4, 'max': 66.3}})[1] == \
        '15.0 fps, 63 ms latency, 0 dropped'
    assert overlay(serial, None)[1:] == ('Not running', False)
    assert overlay(serial, {'state': 'stale', 'error': None, 'last_exit': 'exited unexpectedly'})[1] == 'Stale: exited unexpectedly'


def test_record_after_a_locked_preview_carries_the_hesai_lock(qapp, xdg, monkeypatch):
    """Record restarts rigd; a Hesai the preview reported locked is handed over (--hesai-was-locked), else not."""
    for state, want in (('ptp_locked', True), ('unsynced', False)):
        c = RigdClient(Settings())
        c.pid, c.mode = 4242, 'preview'
        monkeypatch.setattr(c, '_signal_stop', lambda: None)
        monkeypatch.setattr(c, 'view', lambda st=state: {'raw': {'hesai': {'sync': {'state': st}}}})
        c.start('record', 'run')
        assert c.pending == ('record', 'run') and ('--hesai-was-locked' in c.command('record', 'run')) == want
        assert '--hesai-was-locked' not in c.command('preview')
        c.pid = None
        c.close()


def test_camera_view_off_while_recording_with_show_and_hide(qapp):
    from lynx_studio.live.camera import CameraView
    v = CameraView(32957407)
    v.resize(320, 180)
    v.show()
    assert not v.show_b.isVisible() and not v.hide_b.isVisible()  # no buttons outside a recording
    v.set_recording(True)
    assert v.paused and v.img is None and v.show_b.isVisible() and not v.hide_b.isVisible()
    v.poll()  # reads nothing while off
    v.grab()  # paints "off while recording" without an image
    v.show_b.click()
    assert not v.paused and not v.show_b.isVisible() and v.hide_b.isVisible()
    v.hide_b.click()
    assert v.paused and v.show_b.isVisible() and not v.hide_b.isVisible()
    v.set_recording(False)
    assert not v.paused and not v.show_b.isVisible() and not v.hide_b.isVisible()
    v.close()


def test_record_leaves_out_an_sbg_that_is_not_plugged_in(qapp, xdg, monkeypatch):
    """What the Streams boxes show is what is recorded: a selected SBG with no port to be on is not opened (no empty
    sbg stream and no unsynced sensor in the session); one that is plugged in is."""
    from lynx_studio.live import rigd_client as R
    s = Settings()
    s.streams = ['hesai', 'livox_points', 'livox_imu', 'sbg']
    for raw, ports, want in (({}, [], False), ({}, ['ttyUSB0'], True), ({'sbg': {'connected': True}}, [], True)):
        monkeypatch.setattr(R.glob, 'glob', lambda pat, ports=ports: ports)
        c = RigdClient(s)
        c.pid, c.mode = 4242, 'preview'
        monkeypatch.setattr(c, '_signal_stop', lambda: None)
        monkeypatch.setattr(c, 'view', lambda raw=raw: {'raw': raw})
        c.start('record', 'run')
        streams = c.command('record', 'run')
        streams = streams[streams.index('--streams') + 1].split(',')
        assert ('sbg' in streams) == want and 'hesai' in streams, (raw, ports, streams)
        assert 'sbg' in c.command('preview')[c.command('preview').index('--streams') + 1]  # the preview still looks for it
        c.pid = None
        c.close()


def live_view(mode='preview', state='running', message='', t=None, livox_silent=0, lost=0, synced=True, eta=36000):
    """A rigd view as the Record screen gets it: both lidars, `livox_silent` s without Livox data."""
    t = time.time() if t is None else t
    ns = lambda ago=0: int((t - ago) * 1e9)
    sync = lambda s: {'state': s if synced else 'unsynced'}
    raw = {'t': t, 'pid': 1, 'bytes': 1_400_000_000, 'eta_full_s': eta, 'started_utc': '2026-12-25T10:00:00Z',
           'hesai': {'last_rx_ns': ns(), 'lost': lost, 'loss_exact': True, 'sync': sync('ptp_locked'), 'packets': 1},
           'livox': {'points_last_rx_ns': ns(livox_silent), 'imu_last_rx_ns': ns(livox_silent), 'lost': 0, 'loss_exact': True,
                     'sync': sync('ptp_synced')}}
    return {'state': state, 'mode': None if state == 'idle' else mode, 'raw': raw if state != 'idle' else {}, 'message': message,
            'detail': '', 'pid': 1, 'session_dir': '/x/2026-12-25_10-00-00_hall' if mode == 'record' else None}


def test_status_card_words_and_no_reassuring_value_on_a_bad_row(qapp, win, monkeypatch):
    monkeypatch.setattr(win, 'ptp_down', lambda: False)
    win.settings.streams = ['hesai', 'livox_points', 'livox_imu']
    scr = live(win)
    scr.last = {'hz': {'hes': 10.0, 'liv': 10.0, 'imu': 200.0}, 't_ns': 0, 'no_correction': False}
    scr.on_view(live_view())
    row = lambda k: scr.card.rows[k]
    assert scr.card.title.full == 'Everything is arriving' and scr.bar.title.full == 'Ready to record'
    assert row('hesai').value.text() == '10\u00a0Hz' and row('lost').value.text() == 'None'
    scr.card.set_open(False)
    scr.on_view(live_view(livox_silent=5))
    assert not scr.card.expanded() and scr.card.scroll.isHidden()  # a new problem does not pop it open
    assert scr.card.title.full == 'No data from the Livox' and scr.card.state == 'bad' and scr.bar.title.full == scr.card.title.full
    for k in ('livox_points', 'livox_imu'):
        assert row(k).state == 'bad' and row(k).value.text() == 'No data for 5 s' and row(k).trace.isHidden()
    assert row('lost').value.text() == 'Unknown'
    t = time.time()
    scr.on_view(live_view(t=t))
    scr.on_view(live_view(t=t + 1, lost=12))
    assert scr.card.title.full == 'Losing data' and row('lost').state == 'bad' and row('lost').value.text() == '12 packets'
    scr.lost_at -= S.LOSING_S  # it stopped growing: still lost, for the rest of the run
    scr.on_view(live_view(t=t + 2, lost=12))
    assert scr.card.title.full == 'Some data was lost' and scr.card.state == 'warn' and row('lost').state == 'warn'
    assert scr.bar.title.full == 'Some data was lost'


def test_a_selected_sensor_that_is_not_there_is_said(qapp, win, monkeypatch):
    monkeypatch.setattr(win, 'ptp_down', lambda: False)
    scr = live(win)
    monkeypatch.setattr(S, 'sbg_detected', lambda raw: False)
    win.settings.streams = ['hesai', 'livox_points', 'livox_imu', 'sbg']
    v = live_view()
    del v['raw']['hesai']
    scr.on_view(v)
    assert scr.card.title.full == 'The Hesai is not running' and scr.card.state == 'warn' and scr.bar.title.full == scr.card.title.full
    assert "Hesai and GPS aren't running and won't be recorded." == scr.bar.sub.full
    scr.on_view(live_view())  # no port for the GPS: said, not a warning
    assert scr.card.title.full == 'Both lidars are arriving' and scr.card.rows['sbg'].state == 'off'
    assert scr.card.rows['sbg'].value.text() == 'Not connected' and scr.bar.title.full == 'Ready to record'
    assert scr.bar.sub.full == "GPS isn't connected and won't be recorded."
    monkeypatch.setattr(S, 'sbg_detected', lambda raw: True)  # a port, and nothing on it
    scr.on_view(live_view())
    assert scr.card.rows['sbg'].state == 'warn' and scr.card.title.full == 'No data from the GPS'
    monkeypatch.setattr(S, 'sbg_detected', lambda raw: False)
    v = live_view()
    v['raw']['sbg'] = {'connected': True}
    scr.on_view(v)
    scr.on_view(live_view())  # read earlier in this run, gone now
    assert scr.card.rows['sbg'].state == 'warn' and scr.card.state == 'warn'
    win.settings.streams = ['hesai', 'livox_points', 'livox_imu', 'zed_77_frame']
    win.settings.cameras = [{'serial': 77, 'resolution': 'HD720', 'fps': 30, 'enabled': True}]
    scr.on_view(live_view())
    assert scr.bar.sub.full == "Camera 77 isn't running and won't be recorded."


def test_record_with_the_sensors_stopped(qapp, win, monkeypatch):
    scr, calls = live(win), []
    monkeypatch.setattr(win.rigd, 'start', lambda *a: calls.append(a))
    scr.name.setText('hall')
    scr.on_view(live_view(state='idle'))
    assert scr.bar.title.full == 'Sensors are stopped' and scr.bar.sub.full == 'Record starts the sensors too.'
    assert scr.sensors_btn.text() == 'Start sensors' and scr.sensors_btn.objectName() == 'primary'
    assert not scr.rec.isHidden() and scr.rec.isEnabled() and scr.rec.objectName() == 'rec' and scr.name.isEnabled()
    assert not win.rec_btn.isEnabled()  # Ctrl+R keeps its own rule
    scr.rec.click()
    assert calls == [('record', 'hall')]


def test_bar_follows_the_state(qapp, win, monkeypatch):
    monkeypatch.setattr(win, 'ptp_down', lambda: False)
    win.settings.streams = ['hesai', 'livox_points', 'livox_imu']
    scr = live(win)
    order = lambda: [scr.bar.buttons.itemAt(i).widget() for i in range(scr.bar.buttons.count())]
    wanted = [scr.sensors_btn, scr.options_btn, scr.name, scr.rec]
    scr.on_view(live_view(state='idle'))
    assert order() == wanted and scr.name.toolTip() and scr.name.accessibleName() == 'Recording name'
    scr.on_view(live_view(state='starting'))
    assert not scr.rec.isEnabled() and scr.bar.sub.full == 'Record works once they are running.'
    scr.on_view(live_view())
    assert scr.rec.isEnabled() and scr.sensors_btn.objectName() == 'quiet' and not scr.sync_warn.isVisibleTo(scr) and order() == wanted
    scr.on_view(live_view(synced=False))
    assert scr.bar.title.full == 'Ready to record, without sync' and scr.sync_warn.isVisibleTo(scr)
    assert scr.sync_warn.text() == "The clocks aren't in sync. This recording's timestamps will be marked unsynced."
    scr.on_view(live_view('record', synced=False))
    assert scr.sync_warn.text() == "Not in sync: this recording's timestamps are marked unsynced."
    assert scr.name.isHidden() and scr.sensors_btn.isHidden()
    assert scr.bar.title.full == 'hall' and scr.size.text() == '1.4 GB so far,' and scr.eta.text() == 'room for about 10 hours'
    assert not scr.bar.low.isVisibleTo(scr) and not scr.elapsed.isHidden() and scr.locked.isVisibleTo(scr.side)
    scr.on_view(live_view('record', eta=S.LOW_DISK_S - 60))
    assert scr.bar.low.isVisibleTo(scr) and scr.eta.text() == 'room for about 29 minutes' and not scr.sync_warn.isVisibleTo(scr)
    scr.on_view(live_view('record', state='stopping'))
    assert scr.bar.sub.full == 'Saving the recording…' and not scr.rec.isEnabled()
    assert scr.eta.text() == 'room for about 29 minutes'  # the last figures stay while saving


def test_a_stopped_shared_clock_is_said_while_the_lidars_are_still_locked(qapp, win, monkeypatch):
    scr = live(win)
    monkeypatch.setattr(win, 'ptp_down', lambda: True)
    scr.on_view(live_view())
    assert scr.bar.title.full == 'Ready to record, without sync' and scr.sync_warn.text() == S.CLOCK_STOPPED[0]
    assert 'PTP locked' not in win.status.text()
    scr.on_view(live_view('record'))
    assert scr.sync_warn.text() == S.CLOCK_STOPPED[1] and 'unsynced' not in scr.sync_warn.text()


def test_header_says_clocks_in_sync(qapp, win, monkeypatch):
    monkeypatch.setattr(win, 'ptp_down', lambda: False)
    scr = live(win)
    scr.on_view(live_view())
    assert win.status.text().endswith('clocks in sync, ready to record')


def test_record_pending_reads_as_starting_the_recording(qapp, win, monkeypatch):
    scr = live(win)
    monkeypatch.setattr(win.rigd, 'pending', ('record', 'x'))
    scr.on_view(live_view(state='stopping'))
    assert scr.bar.title.full == scr.card.title.full == 'Starting the recording…' and not scr.rec.isEnabled()
    assert win.status.text() == 'Starting the recording…'


def session(stop_reason='user', notes='', ended_utc='2026-12-26T10:00:00Z'):
    return {'ended_utc': ended_utc, 'stop_reason': stop_reason, 'notes': notes}


def dead(message):
    return {'state': 'failed', 'mode': None, 'raw': {}, 'message': message, 'detail': '', 'pid': None, 'session_dir': None}


def test_a_recording_that_dies_is_not_a_failed_sensor_start(qapp, win, tmp_path, monkeypatch):
    scr = live(win)
    v = live_view('record')
    v['session_dir'] = str(tmp_path)
    (tmp_path / 'session.json').write_text(json.dumps(session()))
    scr.on_view(v)
    scr.on_view(dead('disk full'))
    assert scr.bar.title.full == scr.card.title.full == 'The recording stopped' and scr.card.state == 'bad'
    assert scr.bar.sub.full == 'Recordings disk full. What was recorded until then is saved.'
    assert 'Free some space' in scr.alert.text() and win.status.text() == 'The recording stopped'
    scr.on_view(dead('disk full'))
    monkeypatch.setattr(win.rigd, 'view', lambda: dead('disk full'))
    win.build(win.mode)  # a theme change keeps it
    scr = live(win)
    scr.on_view(dead('disk full'))
    assert scr.bar.title.full == 'The recording stopped'
    scr.on_view(live_view(state='starting'))  # the user acts
    scr.on_view(dead('sensor not found'))
    assert scr.bar.title.full == 'The sensors failed to start'
    (tmp_path / 'session.json').write_text('{}')
    scr.on_view(v)
    scr.on_view(dead('rigd failed (exit 1)'))
    assert scr.bar.sub.full == 'Recorder stopped with an error. Check in Review what was saved.'
    assert 'failed to start' not in scr.alert.text()
    v = live_view('record', state='starting')
    scr.on_view(live_view())
    scr.on_view(v)
    scr.on_view(dead('port busy'))
    assert scr.bar.title.full == 'The recording failed to start'


def test_stream_boxes_show_what_is_being_recorded(qapp, win):
    scr = live(win)
    win.settings.streams = ['hesai', 'livox_points', 'livox_imu', 'sbg']
    for b in scr.stream_boxes.values():
        b.blockSignals(True)
        b.setChecked(True)
        b.blockSignals(False)
    scr.on_view(live_view('record'))  # rigd left the SBG out: there is no port for it
    checked = {n: b.isChecked() for n, b in scr.stream_boxes.items()}
    assert checked == {'hesai': True, 'livox_points': True, 'livox_imu': True, 'sbg': False}
    assert not any(b.isEnabled() for b in scr.stream_boxes.values()) and scr.stream_boxes['hesai'].toolTip() == 'Locked while recording'
    scr.on_view(live_view())
    assert scr.stream_boxes['sbg'].isChecked() and win.settings.streams[-1] == 'sbg'


def test_options_and_a_folded_card_survive_a_rebuild(qapp, win):
    scr = live(win)
    win.show()
    scr.options_btn.setChecked(True)
    scr.card.set_open(False)
    win.set_sensor_color('hesai', '#ff0000')
    scr = live(win)
    assert scr.options_btn.isChecked() and not scr.side.isHidden() and not scr.card.expanded()


def test_the_card_opens_where_there_is_no_room_for_it(qapp, xdg):
    s = Settings()
    s.cameras = [{'serial': 77, 'resolution': 'HD720', 'fps': 30, 'enabled': True}]
    s.live_split = {'orient': 'bottom'}
    w = MainWindow(s)
    w.resize(1280, 720)
    w.show()
    w.go(0)
    qapp.processEvents()
    scr = live(w)
    scr.on_view(live_view())
    qapp.processEvents()
    assert scr.card.compact and not scr.card.expanded() and scr.card.fold.isVisible()
    scr.card.fold.click()
    qapp.processEvents()
    assert scr.card.expanded() and scr.card.scroll.isVisible() and scr.card.rows['hesai'].isVisible()
    assert scr.card.geometry().bottom() < scr.view.height()
    scr.card.fold.click()
    assert not scr.card.expanded()
    w.close()


def test_card_counts_points_per_lidar(qapp, win):
    scr = live(win)
    hes, liv = np.zeros((1200, 3), np.float32), np.zeros((34, 3), np.float32)
    scr.on_view(live_view())
    scr.view.set_layers([('hes', hes, None, None), ('liv', liv, None, None)])
    scr.on_view(live_view())
    assert '1,234 points in view' in scr.card.foot.text() and 'Hesai 1,200, Livox 34' in scr.card.foot.text()


def test_big_button_is_disabled_for_the_first_second_of_a_recording(qapp, win, monkeypatch):
    """The second click of a double click on Record lands on Stop and save: disabled for a second, and so is Ctrl+R."""
    scr, calls = live(win), []
    monkeypatch.setattr(scr, 'toggle_record', lambda: calls.append(1))
    scr.on_view(live_view())
    scr.rec.click()
    scr.on_view(live_view('record'))
    assert not scr.rec.isEnabled()
    scr.rec.click()
    assert calls == [1]
    win.rec_btn.setEnabled(True)
    win.record_key()
    assert calls == [1]
    wait_until(qapp, scr.rec.isEnabled, 5)  # by itself, without another status
    scr.on_view(live_view('record'))  # still the same recording: the guard does not start again
    scr.rec.click()
    win.record_key()
    assert calls == [1, 1, 1]


def test_quick_clicks_on_stop_and_save_stop_it_soon_after_the_lock(qapp, win, monkeypatch):
    """Someone who clicks again and again, 300 ms apart (within the double-click time), is not locked out for good."""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    scr, stopped = live(win), []
    win.show()
    win.go(0)
    scr.on_view(live_view('record'))
    monkeypatch.setattr(scr, 'toggle_record', lambda: stopped.append(at))
    pos = scr.rec.rect().center()
    for k in range(10):
        at = 0.3 * k  # seconds into the recording
        scr.started_at = time.monotonic() - at
        scr.refresh_rec()
        for n, (kind, held) in enumerate(((QEvent.MouseButtonPress, Qt.LeftButton),
                                          (QEvent.MouseButtonRelease, Qt.NoButton))):
            e = QMouseEvent(kind, QPointF(pos), QPointF(scr.rec.mapToGlobal(pos)), Qt.LeftButton, held, Qt.NoModifier)
            e.setTimestamp(10 ** 7 + 300 * k + 10 * n)
            qapp.sendEvent(scr.rec, e)
        if stopped:
            break
    assert stopped and S.STOP_GUARD_S <= stopped[0] <= S.STOP_GUARD_S + 0.6


@pytest.fixture
def driven(qapp, win, monkeypatch):
    """The window with rigd's view in the test's hands: (screen, feed(view), Ctrl+R, the start / stop calls, the clock)."""
    real, moved, calls, now = time.monotonic, [0.0], [], [live_view(state='idle')]
    monkeypatch.setattr(time, 'monotonic', lambda: real() + moved[0])
    monkeypatch.setattr(win.rigd, 'view', lambda: now[0])
    monkeypatch.setattr(win.rigd, 'start', lambda *a: calls.append(a[0]))
    monkeypatch.setattr(win.rigd, 'stop', lambda *a: calls.append('stop'))
    win.show()
    win.activateWindow()
    assert QTest.qWaitForWindowActive(win)
    win.go(0)

    def feed(view):
        now[0] = view
        win.rigd.changed.emit(view)

    def ctrl_r():
        QTest.keyClick(win, Qt.Key_R, Qt.ControlModifier)
    yield live(win), feed, ctrl_r, calls, moved
    monkeypatch.undo()


def test_one_click_and_ctrl_r_start_and_stop_and_ctrl_r_waits_out_the_first_second(driven):
    scr, feed, ctrl_r, calls, moved = driven
    feed(live_view())
    scr.rec.click()
    ctrl_r()
    assert calls == ['record', 'record']
    for stop in (scr.rec.click, ctrl_r):
        calls.clear()
        feed(live_view('record'))
        stop()
        moved[0] += S.STOP_GUARD_S - 0.2
        stop()
        assert not calls and not scr.rec.isEnabled()
        moved[0] += 0.2  # one second after it began
        feed(live_view('record'))
        stop()
        assert calls == ['stop']
        feed(live_view('record', state='stopping'))
        feed(live_view(state='starting'))  # back to the preview, as after every stop from here
        moved[0] += S.STOP_GUARD_S
        feed(live_view())
    calls.clear()
    scr.rec.click()
    ctrl_r()
    assert calls == ['record', 'record']


@pytest.mark.parametrize('end', ('died', 'outside'))
def test_a_click_meant_for_stop_starts_nothing_when_the_recording_ended_by_itself(qapp, driven, end):
    scr, feed, ctrl_r, calls, moved = driven
    feed(live_view('record'))
    moved[0] += 60
    feed(live_view('record'))
    feed(dead('disk full') if end == 'died' else live_view(state='idle'))
    assert not scr.rec.isEnabled()
    scr.rec.click()
    ctrl_r()
    feed(live_view())  # even with the sensors already back
    scr.rec.click()
    ctrl_r()
    assert not calls
    moved[0] += S.STOP_GUARD_S
    wait_until(qapp, scr.rec.isEnabled, 5)
    scr.rec.click()
    ctrl_r()
    assert calls == ['record', 'record']


def test_the_lock_after_an_end_goes_by_itself_with_no_sensors_running(qapp, win):
    scr = live(win)
    scr.on_view(live_view('record'))
    scr.on_view(dead('disk full'))
    assert not scr.rec.isEnabled()
    wait_until(qapp, scr.rec.isEnabled, 5)  # rigd is gone: no more statuses


@pytest.mark.parametrize('end', ('died', 'outside', 'failed start'))
def test_the_lock_goes_although_its_timer_fires_early(qapp, win, monkeypatch, end):
    """Qt may fire a one-shot timer up to 5 % early, and with rigd gone nothing else asks the button again."""
    scr, timers = live(win), []
    win.rigd.blockSignals(True)  # rigd is gone: no status will refresh the button (nor any other of the window's)
    with monkeypatch.context() as m:
        m.setattr(S.QTimer, 'singleShot', lambda *a: timers.append(a))  # the start's timer must not cover for the end's
        scr.on_view(live_view('record', state='starting' if end == 'failed start' else 'running'))
        scr.started_at, before = -10.0, len(timers)
        scr.on_view(live_view(state='idle') if end == 'outside' else dead('disk full'))
    assert len(timers) == before + 1 and not scr.rec.isEnabled()
    scr.started_at = time.monotonic() - S.STOP_GUARD_S + 0.04  # it fires now, with 40 ms of the lock to run
    timers[-1][-1]()
    assert not scr.rec.isEnabled()
    wait_until(qapp, scr.rec.isEnabled, 3)


def test_a_rebuild_inside_the_locked_second_calls_no_deleted_screen(qapp, win, monkeypatch):
    errors = []
    monkeypatch.setattr('sys.excepthook', lambda *a: errors.append(a[1]))
    scr = live(win)
    scr.on_view(live_view('record'))
    scr.on_view(dead('disk full'))
    win.build('White')
    qapp.sendPostedEvents(None, QEvent.DeferredDelete)  # the old screen really goes
    new = win.stack.widget(0)
    end = time.monotonic() + S.STOP_GUARD_S + 0.4
    while time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    assert new is not scr and new.rec.isEnabled() and not errors


def test_sensors_that_were_running_did_not_fail_to_start(qapp, win, monkeypatch):
    scr, devices = live(win), win.stack.widget(4)
    now = [live_view(state='idle')]
    monkeypatch.setattr(win.rigd, 'view', lambda: now[0])

    def feed(view):
        now[0] = view
        win.rigd.changed.emit(view)

    def said():
        return devices.actions.title.full, scr.bar.title.full
    feed(live_view(state='starting'))
    feed(dead('rigd failed (exit 1)'))
    assert said() == ('The sensors failed to start',) * 2
    feed(live_view())
    feed(live_view(state='stopping'))
    feed(dead('rigd failed (exit 1)'))
    assert said() == ('The sensors stopped',) * 2
    for text in (devices.actions.sub.full, scr.alert.text(), scr.card.title.full, win.status.text()):
        assert 'failed to start' not in text
    assert devices.actions.sub.full.startswith('Recorder stopped with an error.')
    win.build(win.mode)  # a theme change keeps it
    scr, devices = live(win), win.stack.widget(4)
    feed(dead('rigd failed (exit 1)'))
    assert said() == ('The sensors stopped',) * 2
    feed(dead('cannot start rigd: a port is taken'))  # the next start: this one did fail to start
    assert said() == ('The sensors failed to start',) * 2
    feed(live_view())
    feed(live_view(state='idle'))
    feed(dead('port busy'))
    assert said() == ('The sensors failed to start',) * 2
    monkeypatch.undo()


def test_a_recording_ended_from_outside_is_said(qapp, win, tmp_path):
    scr, said = live(win), 'The recording ended. It is in Review.'
    (tmp_path / 'session.json').write_text(json.dumps(session()))
    rec = {**live_view('record'), 'session_dir': str(tmp_path)}
    scr.on_view(rec)
    scr.on_view(live_view(state='idle'))  # no stop from here, no error: something else ended it
    assert scr.bar.title.full == 'Sensors are stopped' and scr.bar.sub.full == said
    win.build(win.mode)  # a theme change keeps it
    scr = live(win)
    scr.on_view(live_view(state='idle'))
    assert scr.bar.sub.full == said
    scr.on_view(live_view(state='starting'))  # the user acts
    scr.on_view(live_view(state='idle'))
    assert scr.bar.sub.full == 'Record starts the sensors too.'
    (tmp_path / 'session.json').write_text('{}')
    scr.on_view(rec)
    scr.on_view(live_view(state='idle'))
    assert scr.bar.sub.full == 'The recording ended. Check in Review what was saved.'
    scr.on_view(rec)  # stopped from here: the sensors go back to the preview
    scr.on_view({**rec, 'state': 'stopping'})
    scr.on_view(live_view(state='starting'))
    scr.on_view(live_view(state='idle'))
    assert scr.bar.sub.full == 'Record starts the sensors too.'
    scr.on_view(live_view('record', state='starting'))  # interrupted before anything was recorded
    scr.on_view(live_view(state='idle'))
    assert scr.bar.sub.full == 'Record starts the sensors too.'


def test_no_lidar_selected_points_at_the_streams_where_they_are(qapp, win, monkeypatch):
    win.settings.streams = ['sbg']
    monkeypatch.setattr(win.rigd, 'view', lambda: live_view())
    win.rigd.changed.emit(live_view())
    assert win.stack.widget(4).actions.sub.full == 'Tick one under Options, What to record, on the Record screen.'
    monkeypatch.undo()


def test_time_left_is_rounded_down():
    assert S.eta_text(5400) == 'room for about 1 hour' and S.eta_text(119) == 'room for about 1 minute'
    assert S.eta_text(0) == 'room for less than a minute' and S.eta_text(None) == ''


def test_record_buttons_rules(qapp, win):
    """`rec_btn` and Ctrl+R need running sensors; the big button also records with them stopped."""
    scr = live(win)
    for mode in ('preview', 'record'):
        for state in ('idle', 'starting', 'running', 'stopping', 'failed'):
            v = live_view(mode, state)
            win.refresh_footer(v)
            scr.started_at = -10.0
            scr.on_view(v)
            scr.started_at = -10.0
            scr.refresh_rec()
            assert win.rec_btn.isEnabled() == S.can_record(v), (mode, state)
            assert scr.rec.isEnabled() == (state not in ('starting', 'stopping')), (mode, state)


def test_view_menu_switches_viewers_and_lidars(qapp, win):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    scr = live(win)
    win.go(0)

    def pick(text):
        def use():
            m = QApplication.activePopupWidget()
            next(a for a in m.actions() if a.text() == text).trigger()
            m.close()
        QTimer.singleShot(0, use)
        scr.view_menu()
    hesai = next(b for b in scr.box.group.buttons() if b.text() == 'Hesai')  # beside the menu, in plain sight
    hesai.click()
    assert win.tap.source == 1 and hesai.isVisibleTo(scr)
    pick('IMU')
    assert scr.pages.currentIndex() == 2 and scr.card.parent() is scr.top_row and scr.card.compact and scr.colour_b.isHidden()
    assert hesai.isHidden()  # the lidar view's only
    pick('Lidar and cameras')
    assert scr.pages.currentIndex() == 0 and scr.card.parent() is scr.view and not scr.colour_b.isHidden()


def test_a_stopped_shared_clock_is_not_ready_to_record(qapp, xdg):
    w = MainWindow(Settings())
    live, t = w.stack.widget(0), int(time.time() * 1e9)
    lidar = {'sync': {'state': 'ptp_locked'}, 'last_rx_ns': t, 'points_last_rx_ns': t, 'imu_last_rx_ns': t, 'lost': 0, 'connected': True}
    v = {**w.rigd.view(), 'state': 'running', 'mode': 'preview', 'pid': 1, 'raw': {'t': time.time(), 'hesai': lidar, 'livox': lidar}}
    w.sync_hist.local = (time.monotonic(), True)
    live.on_view(v)
    assert 'ready to record' in w.status.text() and live.bar.sync_line.isHidden()
    w.sync_hist.local = (time.monotonic(), False)
    live.on_view(v)
    assert 'ready to record' not in w.status.text() and 'shared clock not running' in w.status.text()
    assert not live.bar.sync_line.isHidden()
    w.close()


def test_a_selected_lidar_that_is_not_there_is_not_ready_anywhere(qapp, xdg):
    w = MainWindow(Settings())
    live, t = w.stack.widget(0), int(time.time() * 1e9)
    lidar = {'sync': {'state': 'ptp_locked'}, 'last_rx_ns': t, 'lost': 0, 'connected': True}
    v = {**w.rigd.view(), 'state': 'running', 'mode': 'preview', 'pid': 1, 'raw': {'t': time.time(), 'hesai': lidar}}
    live.on_view(v)
    assert w.status.text().endswith('Livox not running') and 'ready' not in w.status.text()
    assert progress.record(v, w.settings.streams) == ('warn', 'Livox not running')
    assert progress.sync(v, None, 0.0, w.settings.streams)[0] == 'warn'
    assert not S.ready(v['raw'], w.settings.streams, False) and S.ready(v['raw'], ['hesai'], False)
    assert 'Ready to record' not in live.bar.title.full
    live.on_view({**v, 'mode': 'record', 'session_dir': None})
    assert 'Livox not running' in w.status.text() and 'unsynced' not in w.status.text()
    w.close()


@pytest.mark.parametrize('meta, saved', [
    (session(), True),
    (session('duration'), True),
    (session('disk_full'), True),  # rigd's free-space guard, everything flushed
    (session('disk_full', 'write failed: No space left on device (os error 28)'), False),
    (session('error', 'write failed: Input/output error (os error 5)'), False),
    (session('user', 'setup failed: permission denied'), False),
    (session('error'), False),
    (session(None, ended_utc=None), False),
    ({'ended_utc': '2026-12-26T10:00:00Z'}, False),
    ([], False),
])
def test_saved_is_said_only_when_the_session_file_proves_it(tmp_path, meta, saved):
    (tmp_path / 'session.json').write_text(json.dumps(meta))
    assert S.session_saved(str(tmp_path)) is saved


def test_no_session_file_is_not_saved(tmp_path):
    assert S.session_saved(str(tmp_path)) is False and S.session_saved(None) is False
    (tmp_path / 'session.json').write_text('{"ended')
    assert S.session_saved(str(tmp_path)) is False


@pytest.mark.parametrize('mode', ['preview', 'record'])
def test_the_card_does_not_say_everything_is_arriving_without_sync(qapp, win, monkeypatch, mode):
    win.settings.streams = ['hesai', 'livox_points', 'livox_imu']
    scr = live(win)
    down = [False]
    monkeypatch.setattr(win, 'ptp_down', lambda: down[0])
    scr.on_view(live_view(mode, synced=False))
    assert scr.card.title.full == "Arriving, but the clocks aren't in sync" and scr.card.state == 'warn'
    assert scr.card.title.text() == scr.card.title.full and scr.card.title.wordWrap()  # on two lines, not cut
    scr.on_view(live_view(mode))
    assert scr.card.title.full == 'Everything is arriving' and scr.card.state == 'ok'
    down[0] = True  # the lidars are still locked
    scr.on_view(live_view(mode))
    assert scr.card.title.full == "Arriving, but the clocks aren't in sync" and scr.card.state == 'warn'
    assert scr.sync_warn.text() == S.CLOCK_STOPPED[mode == 'record'] and 'unsynced' not in win.status.text()
    assert scr.bar.title.full == ('hall' if mode == 'record' else 'Ready to record, without sync')


def test_dropped_frames_and_link_errors_stay_said_for_the_run(qapp, win, monkeypatch):
    monkeypatch.setattr(win, 'ptp_down', lambda: False)
    monkeypatch.setattr(S, 'sbg_detected', lambda raw: True)
    win.settings.streams = ['hesai', 'livox_points', 'livox_imu', 'sbg', 'zed_77_frame']
    win.settings.cameras = [{'serial': 77, 'resolution': 'HD720', 'fps': 30, 'enabled': True}]
    scr = live(win)

    def at(dt, dropped, errors, pid=1):
        v = live_view(t=time.time() + dt)  # a slow machine must not make the lidars look silent
        v['raw'].update(pid=pid, zed={'77': {'state': 'running', 'fps': 30.0, 'dropped': dropped}},
                        sbg={'connected': True, 'crc_errors': errors})
        live(win).on_view(v)
    at(0, 0, 0)
    at(1, 3, 0)
    at(2, 3, 0)  # nothing new since
    at(3, 3, 0)
    assert scr.card.title.full == 'A camera dropped frames' and scr.card.rows['cam77'].value.text() == 'Dropped frames'
    at(4, 3, 2)
    at(5, 3, 2)
    assert scr.card.rows['sbg'].value.text() == 'Link errors' and scr.card.state == 'warn'
    win.build(win.mode)  # a theme change keeps it
    scr = live(win)
    at(6, 3, 2)
    assert scr.card.rows['cam77'].value.text() == 'Dropped frames' and scr.card.rows['sbg'].value.text() == 'Link errors'
    at(7, 0, 0, pid=2)  # a new run
    assert scr.card.title.full == 'Everything is arriving'


def test_a_start_that_fails_at_once_is_not_the_old_recording(qapp, win, tmp_path):
    scr = live(win)
    scr.on_view({**live_view('record'), 'session_dir': str(tmp_path)})
    scr.on_view(dead('disk full'))
    assert scr.bar.title.full == 'The recording stopped'
    scr.on_view(dead('cannot start rigd: a port is taken'))  # rigd never got a process: no other view in between
    assert scr.bar.title.full == 'The sensors failed to start' and scr.card.title.full == 'Recorder failed to start'
    assert 'stopped' not in scr.alert.text() and win.status.text() == 'Recorder failed to start'


def test_a_stopped_shared_clock_warns_with_no_lidar_selected(qapp, win, monkeypatch):
    monkeypatch.setattr(win, 'ptp_down', lambda: True)
    win.settings.streams = ['sbg']
    scr = live(win)
    v = live_view()
    v['raw'] = {'t': time.time(), 'pid': 1, 'sbg': {'connected': True}}
    scr.on_view(v)
    assert win.status.state == 'warn' and 'shared clock not running' in win.status.text()
    assert progress.record(v, ['sbg'], True) == ('warn', 'Needs sync')
    assert scr.bar.title.full == 'Ready to record, without sync' and scr.sync_warn.text() == 'The shared clock has stopped.'
    assert "clocks aren't in sync" not in scr.card.title.full
    rec = {**v, 'mode': 'record', 'session_dir': '/x/2026-12-25_10-00-00_hall'}
    scr.on_view(rec)
    assert win.status.text().endswith(', shared clock not running') and 'unsynced' not in win.status.text()
    monkeypatch.setattr(win, 'ptp_down', lambda: False)
    scr.on_view(v)
    assert win.status.state == 'ok' and progress.record(v, ['sbg'], False) == ('todo', 'Ready')


def test_a_current_fault_outranks_a_remembered_one_in_the_headline(qapp, win, monkeypatch):
    monkeypatch.setattr(win, 'ptp_down', lambda: False)
    monkeypatch.setattr(S, 'sbg_detected', lambda raw: True)
    win.settings.streams = ['hesai', 'livox_points', 'livox_imu', 'sbg', 'zed_77_frame', 'zed_88_frame']
    win.settings.cameras = [{'serial': n, 'resolution': 'HD720', 'fps': 30, 'enabled': True} for n in (77, 88)]
    scr = live(win)

    def at(dt, dropped, errors, second='running'):
        v = live_view(t=time.time() + dt)
        cams = {'77': {'state': 'running', 'fps': 30.0, 'dropped': dropped}}
        if second:
            cams['88'] = {'state': second, 'fps': 30.0, 'dropped': 0}
        v['raw'].update(pid=1, zed=cams, sbg={'connected': True, 'crc_errors': errors})
        scr.on_view(v)
    at(0, 0, 0)
    at(1, 3, 0)  # camera 77 dropped frames: remembered for the run
    assert scr.card.title.full == 'A camera dropped frames'
    at(2, 3, 0, second=None)  # camera 88 is not running now: that is the headline
    assert scr.card.title.full == 'Camera 88 is not running'
    assert scr.card.rows['cam77'].value.text() == 'Dropped frames'  # still said on its row
    at(3, 3, 2, second=None)  # link errors on the GPS, noted too
    assert scr.card.title.full == 'Camera 88 is not running'


@pytest.mark.parametrize('cam', [True, False])
def test_saved_is_not_claimed_for_camera_files(qapp, win, tmp_path, cam):
    """session.json does not prove the camera files: rigd only logs a failed one."""
    (tmp_path / 'session.json').write_text(json.dumps(session()))
    win.settings.cameras = [{'serial': 77, 'resolution': 'HD720', 'fps': 30, 'enabled': True}]
    win.settings.streams = ['hesai', 'livox_points', 'livox_imu'] + (['zed_77_frame'] if cam else [])
    scr = live(win)
    v = {**live_view('record'), 'session_dir': str(tmp_path)}
    if cam:
        v['raw']['zed'] = {'77': {'state': 'running', 'fps': 30.0}}
    scr.on_view(v)
    scr.on_view(dead('disk full'))
    want = ('Lidar data is saved. Check the camera files in Review.' if cam else
            'What was recorded until then is saved.')
    assert scr.bar.sub.full == f'Recordings disk full. {want}'
