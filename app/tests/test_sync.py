"""Sync screen and system checks: pure functions on sample command output; the screen with no lidars and no rigd."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from lynx_studio import progress
from lynx_studio.system import helper
from lynx_studio import system_checks as sc
from lynx_studio.live.screen import CLOCK_STOPPED as S_CLOCK
from lynx_studio.main_window import MainWindow
from lynx_studio.settings import Settings
from lynx_studio.sync import screen as S
from lynx_studio.system import usb

IP_JSON = json.dumps([
    {'ifname': 'lo', 'flags': ['LOOPBACK', 'UP'], 'addr_info': [{'family': 'inet', 'local': '127.0.0.1', 'prefixlen': 8}]},
    {'ifname': 'enp5s0', 'flags': ['BROADCAST', 'UP'], 'addr_info': [
        {'family': 'inet', 'local': '172.19.23.5', 'prefixlen': 24}, {'family': 'inet', 'local': '192.168.1.100', 'prefixlen': 24},
        {'family': 'inet6', 'local': 'fe80::1', 'prefixlen': 64}]},
])
NO_ADDR = json.dumps([{'ifname': 'eth9', 'flags': ['BROADCAST', 'UP'], 'addr_info': []}])


def wait_until(cond, timeout=15.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, 'timed out'
        QApplication.processEvents()
        time.sleep(0.005)


def test_address_check():
    c = sc.check_address(IP_JSON, '192.168.1.100', 'enp5s0')
    assert c.ok and c.text == 'Rig address 192.168.1.100/24 on enp5s0' and c.cmd is None
    assert sc.addresses('not json') == [] and len(sc.addresses(IP_JSON)) == 3
    nic = sc.guess_nic(NO_ADDR, '192.168.1.100')
    c = sc.check_address(NO_ADDR, '192.168.1.100', nic)
    assert not c.ok and c.cmd == 'sudo ip addr add 192.168.1.100/24 dev eth9'
    assert sc.guess_nic(IP_JSON, '192.168.1.100') == 'enp5s0' and sc.guess_nic('', '1.2.3.4', 'ptpnic') == 'ptpnic'
    assert sc.guess_nic('', '1.2.3.4') == 'enp5s0'


def test_ptp_check():
    procs = sc.parse_pgrep('378043 ptp4l -i enp5s0 -m -S\n11 pgrep -a ptp4l\n')
    assert procs == [{'pid': 378043, 'nic': 'enp5s0', 'software': True}]
    assert sc.check_ptp(procs, True, 'enp5s0').text == 'PTP running (started by the app)'
    out = sc.check_ptp(procs, False, 'enp5s0')
    assert out.ok and out.text == 'PTP running (started outside the app)'
    c = sc.check_ptp(sc.parse_pgrep(''), False, 'enp5s0')
    assert not c.ok and c.text == 'PTP not running' and c.cmd == 'sudo ptp4l -i enp5s0 -m -S'
    assert sc.parse_pgrep('5 /usr/sbin/ptp4l -i eth0')[0]['software'] is False


def test_sndbuf_check():
    ok = sc.check_sndbuf(4 << 20, 8 << 20)
    assert ok == sc.Check(True, 'Tap send buffer 8 MB')  # wmem_max 4 MB: the kernel grants double
    low = sc.check_sndbuf(212992, None)
    assert not low.ok and low.cmd == 'sudo sysctl -w net.core.wmem_max=4194304' and low.fix == ('sysctl', 'wmem', '4194304')
    assert sc.check_sndbuf(134217728, None).text == 'Tap send buffer limit 128 MB'
    stale = sc.check_sndbuf(4 << 20, 425984)  # rigd started before wmem_max was raised
    assert not stale.ok and stale.fix == low.fix and 'wants 4 MB' in stale.text
    assert sc.check_sndbuf(4 << 20, 4 << 20).ok and not sc.check_sndbuf(4 << 20, (4 << 20) - 1).ok
    assert sc.check_sndbuf(2 << 20, None).ok and not sc.check_sndbuf((2 << 20) - 1, None).ok
    assert not sc.check_sndbuf(None, None).ok


def test_rcvbuf_check():
    assert sc.check_rcvbuf(134217728, 33554432) == sc.Check(True, 'Receive buffer 32 MB')  # the real value rigd got
    assert sc.check_rcvbuf(134217728, None).text == 'Receive buffer limit 128 MB'
    low = sc.check_rcvbuf(212992, None)
    assert not low.ok and low.cmd == 'sudo sysctl -w net.core.rmem_max=134217728'
    assert not sc.check_rcvbuf(134217728, 425984).ok  # rigd was clamped (started before rmem_max was raised)
    assert not sc.check_rcvbuf(None, None).ok
    assert sc.check_rcvbuf(8 << 20, None).ok and not sc.check_rcvbuf((8 << 20) - 1, None).ok  # Linux doubles the request: half is enough


def test_lidar_checks():
    assert sc.livox_reachable({'connected': True}, lambda: 1 / 0) is True  # rigd hears it: no ping
    assert sc.livox_reachable(None, lambda: False) is False and sc.livox_reachable({}, lambda: True) is True
    c = sc.check_lidar('Hesai', '192.168.1.201', False, 'curl -m 1 -I http://192.168.1.201/')
    assert not c.ok and c.text == 'Hesai 192.168.1.201 not reachable' and c.cmd.startswith('curl')
    assert sc.check_lidar('Livox', '192.168.1.3', True, 'x') == sc.Check(True, 'Livox 192.168.1.3 reachable', None)


def test_pmc_role_and_subtitle():
    assert sc.parse_pmc_role('sending: GET PORT_DATA_SET\n\tportState            MASTER\n') == 'master'
    assert sc.parse_pmc_role('\tportState SLAVE') == 'slave' and sc.parse_pmc_role('sending: GET PORT_DATA_SET\n') is None
    ptp = {'running': True, 'nic': 'enp5s0', 'software': True, 'role': None}
    assert 'grandmaster' not in S.subtitle(ptp) and 'role unknown' in S.subtitle(ptp)
    assert S.subtitle({**ptp, 'role': 'slave'}).count('grandmaster') == 0
    assert S.subtitle({**ptp, 'role': 'master'}).startswith('PTP grandmaster') and S.subtitle({**ptp, 'running': False}) == 'PTP not running'


def test_http_reachable_ignores_proxy_env(monkeypatch):
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = HTTPServer(('127.0.0.1', 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv('http_proxy', 'http://127.0.0.1:9')  # a dead proxy must not matter
    assert sc.http_reachable(f'127.0.0.1:{srv.server_port}')
    srv.shutdown()
    srv.server_close()


def test_http_reachable():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_error(404)

        def log_message(self, *a):
            pass
    srv = HTTPServer(('127.0.0.1', 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    assert sc.http_reachable(f'127.0.0.1:{srv.server_port}')  # an error status still means the sensor answers
    srv.shutdown()
    srv.server_close()
    t = time.monotonic()
    assert not sc.http_reachable(f'127.0.0.1:{srv.server_port}', 0.5) and time.monotonic() - t < 2  # refused, quickly


def test_probe_with_nothing_running(monkeypatch):
    monkeypatch.setattr(sc, 'sh', lambda cmd, timeout=2.0: IP_JSON if cmd[0] == 'ip' else '')
    monkeypatch.setattr(sc, 'http_reachable', lambda ip, timeout=1.0: False)
    monkeypatch.setattr(sc, 'ping', lambda ip: False)
    monkeypatch.setattr(sc, 'read_rmem_max', lambda path=None: 134217728)
    monkeypatch.setattr(sc, 'read_wmem_max', lambda path=None: 4 << 20)
    monkeypatch.setattr(sc, 'usb_scan', lambda: usb.Scan([], []))
    r = sc.probe(SimpleNamespace(nic='', host_ip='192.168.1.100', hesai_ip='192.168.1.201', livox_ip='192.168.1.3'), {})
    ok = [c.ok for c in r['checks']]
    assert ok == [True, False, True, True, False, False] and r['ptp']['running'] is False
    assert r['checks'][1].cmd == 'sudo ptp4l -i enp5s0 -m -S'


def test_frame_skew():
    ms = 1_000_000
    hes = [i * 100 * ms for i in range(120)]  # 12 s at 10 Hz
    liv = [t + 3 * ms for t in hes]
    assert S.frame_skew_ns(hes, liv) == 3 * ms
    liv_old = [t + 3 * ms for t in hes[:5]]  # Livox stopped: the last 10 s have no match within half a frame
    assert S.frame_skew_ns(hes, liv_old) is None
    assert S.frame_skew_ns(hes, [t + 10**12 for t in hes]) is None  # an unsynced Livox (boot time) never matches
    assert S.frame_skew_ns([], liv) is None and S.frame_skew_ns(hes, []) is None
    mixed = [t + (5 if i % 10 < 7 else 1) * ms for i, t in enumerate(hes)]
    assert S.frame_skew_ns(hes, mixed) == 5 * ms  # a median, not a mean
    assert S.frame_skew_ns(hes, [hes[0] - 400 * ms] + [hes[-1] + ms]) == ms  # nearest one, either side, only the last 10 s count


def build(qapp, xdg, monkeypatch, ip_json='[]'):
    monkeypatch.setattr(sc, 'sh', lambda cmd, timeout=2.0: ip_json if cmd[0] == 'ip' else '')
    monkeypatch.setattr(sc, 'http_reachable', lambda ip, timeout=1.0: False)
    monkeypatch.setattr(sc, 'ping', lambda ip: False)
    monkeypatch.setattr(sc, 'read_rmem_max', lambda path=None: 134217728)
    monkeypatch.setattr(sc, 'read_wmem_max', lambda path=None: 4 << 20)
    monkeypatch.setattr(sc, 'usb_scan', lambda: usb.Scan([], []))  # this PC's real serial ports must not add checks
    win = MainWindow(Settings())
    win.go(3)
    return win, win.findChildren(S.SyncScreen)[0]


def test_screen_builds_with_no_rigd_and_no_ptp(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg, monkeypatch)
    assert win.rigd.view()['state'] == 'idle'
    wait_until(lambda: scr.res is not None)
    assert scr.sub.text() == 'PTP not running'
    assert scr.h_val.text() == 'Unknown' and scr.l_val.text() == 'Unknown' and scr.s_val.text() == 'Unknown'
    assert 'not running' in scr.h_cap.text()
    texts = [w.text() for w in scr.checks.parentWidget().findChildren(S.QLabel)]
    assert 'PTP not running' in texts and 'sudo ptp4l -i enp5s0 -m -S' in texts
    copy = [b for b in scr.findChildren(S.QPushButton) if b.text() == 'Copy']
    assert len(copy) == 4  # address, ptp, hesai and livox fail; the buffers are fine
    for b in win.findChildren(S.QPushButton):
        if b.text() == 'Copy':
            b.click()
            break
    assert QApplication.clipboard().text()
    for mode in ('Black', 'White'):
        win.build(mode)
        assert win.grab().width() > 0
    win.close()


def test_screen_shows_ptp_when_running(qapp, xdg, monkeypatch):
    monkeypatch.setattr(sc, 'ptp_role', lambda: 'master')
    monkeypatch.setattr(sc, 'sh', lambda cmd, timeout=2.0: IP_JSON if cmd[0] == 'ip' else
                        '378043 ptp4l -i enp5s0 -m -S\n' if cmd[0] == 'pgrep' else '')
    monkeypatch.setattr(sc, 'http_reachable', lambda ip, timeout=1.0: True)
    monkeypatch.setattr(sc, 'ping', lambda ip: True)
    win = MainWindow(Settings())
    win.go(3)
    scr = win.findChildren(S.SyncScreen)[0]
    wait_until(lambda: scr.res is not None)
    assert scr.sub.text() == 'PTP grandmaster'
    assert scr.sub_detail.text() == 'This computer is the master, in UTC, ptp4l on enp5s0, software timestamps'
    assert 'started outside the app' in ' '.join(w.text() for w in scr.findChildren(S.QLabel))
    win.close()


def test_skew_and_status_from_the_live_pipeline(qapp, xdg, mini_session_files, monkeypatch):
    """rigd replaying the mini pcap: the screen's skew comes from the tap's frames, the offset trace from status."""
    import os
    import shlex
    import signal
    args = ['--replay-pcap', mini_session_files['pcap'], '--replay-correction', mini_session_files['session'] / 'hesai_correction.dat',
            '--rate', 600, '--loop']
    monkeypatch.setenv('LYNX_RIGD_EXTRA_ARGS', shlex.join(str(a) for a in args))
    win, scr = build(qapp, xdg, monkeypatch)
    try:
        win.rigd.start('preview')
        wait_until(lambda: S.frame_skew_ns(scr.hist.hes, scr.hist.liv) is not None)
        assert scr.s_val.text() == 'Unknown' and 'Needs sync' in scr.s_cap.text()  # the replay's Hesai/Livox sync is unknown: no skew
        v = win.rigd.view()
        locked = {'hesai': {'sync': {'state': 'ptp_locked', 'offset_ns': 100}}, 'livox': {'sync': {'state': 'ptp_synced'}}}
        scr.on_view({**v, 'raw': {**v['raw'], **locked}})  # both locked / synced
        assert 0 <= float(scr.s_val.text().split()[0]) < 50 and 'Median' in scr.s_cap.text()
        scr.on_view({**v, 'raw': {**v['raw'], **locked, 'livox': {'sync': {'state': 'unsynced'}}}})  # Livox on its own clock
        assert scr.s_val.text() == 'Unknown' and 'Needs sync' in scr.s_cap.text()
        scr.on_view({**v, 'pid': v['pid'] + 1})  # another rigd run: the old frame times are dropped
        assert not scr.hist.hes and not scr.hist.liv
        scr.sample()
        win.build('White')  # a rebuild keeps the history on the window
        assert win.findChildren(S.SyncScreen)[0].hist is scr.hist
    finally:
        pid = win.rigd.pid
        win.rigd.stop_sync(5)
        if pid:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        win.close()


def test_serial_latency_check_and_fix():
    port = lambda ms: usb.SerialPort('ttyUSB0', '1-2', 'ftdi_sio', ms)
    assert sc.check_serial_latency(usb.Scan([], [port(None)])) == []  # not FTDI-style: no check
    assert sc.check_serial_latency(usb.Scan([], [port(1)]))[0].ok
    c = sc.check_serial_latency(usb.Scan([], [port(16)]))[0]
    assert not c.ok and c.text.startswith('Serial latency 16 ms on ttyUSB0') and c.fix == ('usb', 'latency', 'ttyUSB0', '1')


def test_reprobes_while_hidden_and_not_synced_for_the_step_tile(qapp, xdg, monkeypatch):
    calls, ptp = [], {'running': False, 'nic': 'enp5s0', 'software': False, 'role': None, 'by_app': False}
    monkeypatch.setattr(sc, 'probe', lambda settings, raw: calls.append(1) or {'checks': [], 'ptp': dict(ptp)})
    win, scr = build(qapp, xdg, monkeypatch)
    win.go(0)  # the Sync screen is hidden
    wait_until(lambda: scr.res is not None and not scr.busy)
    n = len(calls)
    scr.refresh()
    assert len(calls) == n and not scr.busy  # the answer is fresh
    scr.hist.res_at -= S.REPROBE_S
    ptp['running'] = True
    scr.refresh()
    scr.refresh()  # never two at once
    wait_until(lambda: not scr.busy)
    assert len(calls) == n + 1 and scr.res['ptp']['running']
    win.refresh_steps()
    assert win.steps.tiles[3].sub != 'Shared clock not running'
    # synced: no full probe, only the local look at ptp4l (test_hidden_and_locked_only_ptp4l_is_looked_at)
    synced = {'hesai': {'sync': {'state': 'ptp_locked'}}}
    monkeypatch.setattr(win.rigd, 'view', lambda: {'state': 'running', 'mode': 'preview', 'raw': synced})
    scr.hist.res_at -= S.REPROBE_S
    scr.refresh()
    wait_until(lambda: not scr.busy)
    assert len(calls) == n + 1
    monkeypatch.undo()
    assert scr.slow.isActive()
    win.close()
    assert not scr.slow.isActive()  # no probe after the window is closed



def test_no_hidden_probe_beside_a_recording(qapp, xdg, monkeypatch):
    """The full probe asks the Hesai over HTTP: beside a hidden recording only this computer is looked at."""
    calls, local = [], []
    monkeypatch.setattr(S, 'local_ptp', lambda: local.append(1) or True)
    monkeypatch.setattr(sc, 'probe', lambda settings, raw: calls.append(1) or {'checks': [], 'ptp': None})
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    win.go(0)
    n = len(calls)
    scr.hist.res_at -= S.REPROBE_S
    for state in ('starting', 'running', 'stopping'):
        monkeypatch.setattr(win.rigd, 'view', lambda: {'state': state, 'mode': 'record', 'raw': {}, 'pid': 1})
        scr.refresh()
        wait_until(lambda: not scr.busy)
    monkeypatch.setattr(win.rigd, 'view', lambda: {'state': 'stopping', 'mode': 'preview', 'raw': {}, 'pid': 1})
    win.rigd.pending = ('record', 'x')  # the preview making way for a recording
    scr.refresh()
    wait_until(lambda: not scr.busy)
    assert len(calls) == n and len(local) == 1  # once: the other looks were within REPROBE_S of it
    win.rigd.pending = None
    scr.hist.local = None
    scr.refresh()
    wait_until(lambda: not scr.busy)
    assert len(calls) == n + 1
    monkeypatch.undo()
    win.close()


def test_a_probe_in_flight_blocks_neither_rebuild_nor_close(qapp, xdg, monkeypatch):
    import sys
    release, errors, calls = threading.Event(), [], []
    monkeypatch.setattr(sys, 'excepthook', lambda *a: errors.append(a))

    def probe(settings, raw):
        calls.append(1)
        if len(calls) > 1:
            return {'checks': [], 'ptp': None, 'n': len(calls)}
        release.wait(20)
        return {'checks': [], 'ptp': None, 'n': 'late'}
    monkeypatch.setattr(sc, 'probe', probe)
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: calls)
    t = time.monotonic()
    win.build('White')
    scr = win.stack.widget(3)
    wait_until(lambda: scr.res is not None)
    release.set()
    end = time.monotonic() + 0.3
    while time.monotonic() < end:
        QApplication.processEvents()
    assert scr.res['n'] != 'late' and not errors and time.monotonic() - t < 5
    release.clear()
    calls.clear()
    scr.hist.res = None
    scr.refresh(force=True)
    wait_until(lambda: calls)
    t = time.monotonic()
    win.close()
    assert time.monotonic() - t < 3
    release.set()


def locked(v, **kw):
    lidar = {'sync': {'state': 'ptp_locked', 'offset_ns': 100}}
    return {**v, 'state': 'running', 'mode': 'preview', 'pid': 1, 'raw': {'hesai': lidar, 'livox': lidar}, **kw}


def test_headline_is_the_overall_result():
    on, off = {'running': True}, {'running': False}
    lidar = {'sync': {'state': 'ptp_locked'}}
    good, bad = {'hesai': lidar}, {'hesai': {'sync': {'state': 'unsynced'}}}
    assert S.verdict(good, on, [])[:2] == ('ok', 'Clocks are in sync')
    low = sc.Check(False, 'Receive buffer limit 0.2 MB, sensors want 8 MB', 'sudo x', ('sysctl', 'rmem', '1'))
    state, title, text, _ = S.verdict(good, on, [low], low)
    assert (state, title) == ('warn', 'Clocks are in sync') and 'receive buffer is too small' in text  # never a tick beside it
    assert S.verdict(bad, on, [])[:2] == ('warn', "The sensors' clocks aren't in sync")
    assert S.verdict(good, off, [])[:2] == ('warn', "The shared clock (PTP) isn't running")
    assert S.verdict(None, off, [])[1] == "The shared clock (PTP) isn't running"
    assert S.verdict(None, None, [])[:2] == ('none', 'Checking the clocks…')
    assert S.verdict(None, on, [])[:2] == ('off', 'No lidar clocks to check yet')


def test_bar_main_button_and_an_old_answer(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    scr.slow.stop()
    # no .deb: the big button shows the command of the first failing check, with Copy beside it
    assert scr.fix_btn.isHidden() and not scr.show_btn.isHidden() and not scr.copy_btn.isHidden() and scr.cmd_box.isHidden()
    assert scr.actions.title.full == '4 things to fix' and not scr.next_btn.isEnabled() and scr.actions.sub.full
    scr.show_btn.click()
    assert not scr.cmd_box.isHidden() and scr.cmd_l.text().startswith('sudo ip addr add')
    scr.copy_btn.click()
    assert QApplication.clipboard().text() == scr.cmd_l.text()
    went = []
    monkeypatch.setattr(win, 'go', went.append)
    scr.record_btn.click()
    assert went == [0] and win.rigd.view()['state'] == 'idle'  # only goes there, starts nothing
    scr.hist.res = {'checks': [], 'ptp': {'running': True, 'nic': 'x', 'software': False, 'role': None}}
    scr.on_view(locked(win.rigd.view()))
    assert scr.head.title_l.text() == 'Clocks are in sync' and scr.head.state == 'ok'
    assert scr.next_btn.isEnabled() and scr.record_btn.isHidden()
    scr.next_btn.click()
    assert went == [0, 2]
    # an old answer is not the present: no tick, no command from it
    scr.hist.res_at -= progress.STALE_PROBE_S + 1
    scr.hist.res = {'checks': [sc.Check(True, 'Receive buffer 32 MB')], 'ptp': {'running': False, 'nic': 'x'}}
    scr.render()
    assert scr.sub.text() == 'Checking PTP…' and 'Receive buffer' not in [w.text() for w in scr.side.findChildren(S.QLabel)]
    assert scr.head.title_l.text() == 'The lidar clocks are locked' and scr.head.state == 'none'  # no tick on an old answer
    win.close()


def test_trace_says_so_while_there_is_no_measurement(qapp):
    from collections import deque
    trace = deque()
    w = S.OffsetTrace(trace)
    w.resize(600, 180)
    assert w.points() == [] and not w.grab().isNull()
    trace.append((time.monotonic(), 1.5))
    assert len(w.points()) == 1 and not w.grab().isNull()


def answer(checks, running=True):
    return {'checks': checks, 'ptp': {'running': running, 'nic': 'enp5s0', 'software': False, 'role': None, 'by_app': False}}


def shown(win, scr, monkeypatch, res, view=None, installed=True):
    """`scr` as it looks with the probe answer `res` and rigd's `view`; no more real probes."""
    scr.slow.stop()
    scr.sec.stop()
    monkeypatch.setattr(helper, 'installed', lambda: installed)
    monkeypatch.setattr(helper, 'in_group', lambda name=None: True)
    scr.hist.res, scr.hist.res_at, scr.hist.local, scr.hist.error = res, time.monotonic(), None, ''
    scr.on_view(view or win.rigd.view())


ADDRESS = sc.Check(False, 'Rig address 192.168.1.100 not on any interface', 'sudo ip addr add', ('net', 'ensure', 'x', 'y'))
NOPTP = sc.Check(False, 'PTP not running', 'sudo ptp4l -i enp5s0 -m -S', ('ptp', 'start', 'enp5s0'))
LOW = sc.Check(False, 'Receive buffer limit 0.2 MB, sensors want 8 MB', 'sudo sysctl', ('sysctl', 'rmem', '1'))


def checks_in_order(scr):
    return [r.accessibleName().split(',')[0] for w in (scr.checks.itemAt(i).widget() for i in range(scr.checks.count()))
            for r in [w if isinstance(w, S.CheckRow) else w.findChild(S.CheckRow)]]


def test_the_headline_names_the_check_the_button_fixes_and_failing_checks_come_first(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    good = sc.Check(True, 'PTP running (started by the app)')
    shown(win, scr, monkeypatch, answer([ADDRESS, NOPTP, LOW], running=False))
    assert scr.head.title_l.text() == "This computer isn't on the lidar network"
    assert scr.fix_btn.text() == 'Fix the network address' and "PTP) isn't running either" in scr.head.sub_l.text()
    shown(win, scr, monkeypatch, answer([NOPTP, LOW], running=False))
    assert (scr.head.title_l.text(), scr.fix_btn.text()) == ("The shared clock (PTP) isn't running", 'Start the shared clock')
    shown(win, scr, monkeypatch, answer([good, LOW]), locked(win.rigd.view()))
    assert scr.head.title_l.text() == 'Clocks are in sync' and scr.fix_btn.text() == 'Raise the receive buffer'
    assert scr.fix_btn.objectName() == 'outline' and scr.next_btn.objectName() == 'primary'  # one main button
    assert checks_in_order(scr)[:2] == ['Receive buffer', 'Shared clock (PTP)']
    shown(win, scr, monkeypatch, answer([good, LOW]))
    assert scr.fix_btn.objectName() == 'primary' and checks_in_order(scr)[0] == 'Receive buffer'
    row = next(r for r in scr.side.findChildren(S.Head) if r.accessibleName().startswith('Receive buffer'))
    assert 'Opens details, now closed' in row.accessibleName()
    row.click()
    assert 'now open' in row.accessibleName()
    ptp_row = next(r for r in scr.side.findChildren(S.Head) if r.accessibleName().startswith('Shared clock'))
    assert ptp_row.parentWidget().isAncestorOf(scr.ptp_facts)  # the PTP facts live in the Shared clock row
    win.close()


def test_the_trace_breaks_where_nothing_was_measured(qapp):
    from collections import deque
    now = time.monotonic()
    trace = deque([(now - 100, 1.0), (now - 99, 2.0), (now - 60, 1.0), (now - 30, 0.0), (now - 29, 1.0)])
    w = S.OffsetTrace(trace)
    w.resize(600, 180)
    assert [len(r) for r in w.segments()] == [2, 1, 2]
    assert w.stopped_at() is None
    w.down = True
    assert 28 < w.stopped_at() < 31 and not w.grab().isNull()
    trace.append((now, 1.0))  # still measuring: nothing ended
    assert w.stopped_at() is None


def test_a_stopped_shared_clock_wins_over_locked_lidars_everywhere(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    view = locked(win.rigd.view())
    shown(win, scr, monkeypatch, answer([NOPTP], running=False), view)
    assert scr.head.title_l.text() == "The shared clock (PTP) isn't running" and scr.head.state == 'warn'
    assert scr.actions.title.full == 'One thing to fix' and 'Calibrate is next' not in scr.actions.sub.full
    assert not scr.next_btn.isEnabled() and not scr.record_btn.isHidden() and scr.hes_row.state == 'warn'
    assert scr.hist.ptp_down()
    assert progress.sync(view, scr.res, 0.0, ('hesai',), scr.hist.ptp_down()) == ('warn', 'Shared clock not running')
    assert progress.record(view, ['hesai'], True) == ('warn', 'Needs sync')
    win.close()


def test_hidden_and_locked_only_ptp4l_is_looked_at(qapp, xdg, monkeypatch):
    calls = []
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    scr.slow.stop()
    monkeypatch.setattr(sc, 'probe', lambda *a: calls.append('probe') or answer([]))
    cmds = []
    monkeypatch.setattr(sc, 'sh', lambda cmd, timeout=2.0: cmds.append(cmd[0]) or '')
    view = locked(win.rigd.view())
    monkeypatch.setattr(win.rigd, 'view', lambda: view)
    scr.hist.res_at -= S.REPROBE_S + 1
    scr.refresh()
    wait_until(lambda: not scr.busy)
    assert cmds == ['pgrep'] and not calls and scr.hist.ptp_down()
    view.update(mode='record')
    scr.hist.res_at -= S.REPROBE_S
    scr.hist.local = None
    scr.refresh()
    wait_until(lambda: not scr.busy)
    assert cmds == ['pgrep', 'pgrep'] and not calls  # beside a recording too: that look never leaves this computer
    monkeypatch.undo()  # closing a window that records would ask
    win.close()


def test_no_tick_before_an_answer_and_a_failed_probe_is_said(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    shown(win, scr, monkeypatch, None, locked(win.rigd.view()))
    assert scr.head.state == 'none' and scr.head.title_l.text() == 'The lidar clocks are locked'
    scr.on_probed((scr.token, OSError('no route')))
    assert scr.head.state == 'warn' and 'no route' in scr.head.sub_l.text()
    assert any('Failed' in r.accessibleName() for r in scr.side.findChildren(S.CheckRow))
    win.close()


def test_a_selected_lidar_that_says_nothing_is_no_tick(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    view = locked(win.rigd.view())
    del view['raw']['livox']
    shown(win, scr, monkeypatch, answer([]), view)
    assert scr.head.state == 'warn' and scr.head.title_l.text() == 'Nothing heard from the Livox yet'
    assert not scr.next_btn.isEnabled() and scr.l_cap.text() == 'Not heard from'
    assert progress.sync(view, scr.res, 0.0, win.settings.streams)[0] == 'warn'
    win.close()


SND = sc.Check(False, 'Tap send buffer limit 0.2 MB, preview wants 8 MB', 'sudo sysctl w', ('sysctl', 'wmem', '1'))
HES = sc.Check(False, 'Hesai 192.168.1.201 not reachable', 'curl')
LIV = sc.Check(False, 'Livox 192.168.1.3 not reachable', 'ping')
SERIAL = sc.Check(False, 'Serial latency ttyUSB0 16 ms', 'echo 1', ('usb', 'latency', 'ttyUSB0', '1'))


def test_the_row_the_headline_is_about_comes_first_for_every_mix_of_failures(qapp, xdg, monkeypatch):
    from itertools import combinations
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    ok = locked(win.rigd.view())
    lidar, adrift = ok['raw']['hesai'], {'sync': {'state': 'unsynced'}}
    views = [ok, {**ok, 'raw': {'hesai': adrift, 'livox': adrift}}, {**ok, 'raw': {'hesai': lidar, 'livox': adrift}},
             {**ok, 'raw': {'hesai': lidar}}]
    named = {S.problem(c)[0]: S.name_of(c) for c in (ADDRESS, NOPTP, LOW, SND, HES, LIV, SERIAL)}
    named["The sensors' clocks aren't in sync"] = None  # whichever lidar is off
    named['Nothing heard from the Livox yet'] = 'Livox clock'
    every = (ADDRESS, NOPTP, LOW, SND, HES, LIV, SERIAL)
    for installed in (True, False):
        for n in range(len(every) + 1):
            for failing in combinations(every, n):
                for view in views:
                    passing = [sc.Check(True, 'PTP running (started by the app)')] if NOPTP not in failing else []
                    shown(win, scr, monkeypatch, answer([*passing, *failing], NOPTP not in failing), view, installed)
                    first, title = checks_in_order(scr)[0], scr.head.title_l.text()
                    where = (installed, [c.text for c in failing], view['raw'], title, first)
                    if title == 'Clocks are in sync':
                        if failing:
                            assert first == S.name_of(scr.target) and S.problem(scr.target)[0][1:] in scr.head.sub_l.text(), where
                    elif title in named:
                        if named[title] is None:
                            assert first in ('Hesai clock', 'Livox clock'), where
                        else:
                            assert first == named[title], where
                    else:
                        assert title in ('No lidar clocks to check yet',), where
    win.close()


def test_a_preview_buffer_fix_that_lands_while_record_waits_restarts_nothing(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    jobs, restarts = [], []
    monkeypatch.setattr(helper, 'run', lambda args, done: jobs.append(done))
    monkeypatch.setattr(scr.rigd, 'restart_preview', lambda: restarts.append(1))
    view = locked(win.rigd.view())
    monkeypatch.setattr(win.rigd, 'view', lambda: view)
    shown(win, scr, monkeypatch, answer([SND]), view)
    scr.fix(SND)
    win.rigd.pending = ('record', 'walk')  # Record pressed while the helper runs
    jobs.pop()({'ok': True})
    assert restarts == [] and 'next time the sensors start' in scr.what.text()
    win.rigd.pending = None
    scr.fix(SND)
    jobs.pop()({'ok': True})
    assert restarts == [1]
    wait_until(lambda: not scr.busy)
    monkeypatch.undo()
    win.close()


def test_hidden_locked_and_never_probed_looks_at_ptp4l_only(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    scr.slow.stop()
    calls, cmds = [], []
    monkeypatch.setattr(sc, 'probe', lambda *a: calls.append(1) or answer([]))
    monkeypatch.setattr(sc, 'sh', lambda cmd, timeout=2.0: cmds.append(cmd[0]) or '')
    view = locked(win.rigd.view())
    monkeypatch.setattr(win.rigd, 'view', lambda: view)
    scr.hist.res, scr.hist.res_at, scr.hist.local = None, 0.0, None
    scr.refresh()
    wait_until(lambda: not scr.busy)
    assert cmds == ['pgrep'] and not calls
    monkeypatch.undo()
    win.close()


def test_the_bar_says_the_checks_failed_and_a_missing_lidar_is_said_beside_another_failure(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    shown(win, scr, monkeypatch, None, locked(win.rigd.view()))
    scr.on_probed((scr.token, OSError('no route')))
    assert scr.actions.title.full == "The checks couldn't run"
    view = locked(win.rigd.view())
    del view['raw']['livox']
    shown(win, scr, monkeypatch, answer([LOW]), view)
    assert 'Nothing heard from the Livox yet' in scr.head.sub_l.text() and "aren't in sync" not in scr.head.sub_l.text()
    shown(win, scr, monkeypatch, answer([]), view)
    assert scr.actions.title.full == 'Waiting for the Livox' and 'heard from' in scr.actions.sub.full
    assert sc.check_rcvbuf(212992, None).text == 'Receive buffer limit 0.2 MB, sensors want 8 MB'
    win.close()


def test_a_failed_probe_leaves_the_bar_on_what_the_sensors_say(qapp, xdg, monkeypatch):
    """"The checks couldn't run" titles the bar only when the sensors say nothing else: synced, or none heard from."""
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    view = locked(win.rigd.view())
    view['raw'] = {k: {'sync': {'state': 'unsynced'}} for k in view['raw']}
    shown(win, scr, monkeypatch, None, view)
    scr.on_probed((scr.token, OSError('no route')))
    assert scr.actions.title.full == "Clocks aren't in sync"
    view = locked(win.rigd.view())
    del view['raw']['livox']
    shown(win, scr, monkeypatch, None, view)
    scr.on_probed((scr.token, OSError('no route')))
    assert scr.actions.title.full == 'Waiting for the Livox'
    shown(win, scr, monkeypatch, None)  # no sensor heard from
    scr.on_probed((scr.token, OSError('no route')))
    assert scr.actions.title.full == "The checks couldn't run"
    win.close()


def test_a_stopped_shared_clock_is_not_forgotten_during_a_recording(qapp, xdg, monkeypatch):
    """Past STALE_PROBE_S with the Sync screen hidden: a fault known before the recording, one that comes during it, the
    clock coming back, and the recording's end."""
    real, moved = time.monotonic, [0.0]
    monkeypatch.setattr(time, 'monotonic', lambda: real() + moved[0])
    up, probes = [False], []
    monkeypatch.setattr(S, 'local_ptp', lambda: up[0])
    monkeypatch.setattr(sc, 'probe', lambda *a: probes.append(1) or answer([], running=up[0]))
    win, scr = build(qapp, xdg, monkeypatch)
    wait_until(lambda: scr.res is not None and not scr.busy)
    win.settings.streams = ['hesai', 'livox_points', 'livox_imu']
    win.go(0)
    for t in (scr.slow, scr.sec, scr.fast):
        t.stop()
    ns = int(time.time() * 1e9)
    lidar = lambda state: {'last_rx_ns': ns, 'points_last_rx_ns': ns, 'imu_last_rx_ns': ns, 'lost': 0, 'loss_exact': True,
                           'sync': {'state': state}}
    now = {'state': 'running', 'mode': 'preview', 'message': '', 'detail': '', 'pid': 1, 'session_dir': None,
           'raw': {'t': time.time(), 'pid': 1, 'started_utc': '2026-12-26T10:00:00Z', 'hesai': lidar('ptp_locked'),
                   'livox': lidar('ptp_synced')}}
    monkeypatch.setattr(win.rigd, 'view', lambda: dict(now))
    live = win.stack.widget(0)

    def later(seconds, look=True):
        moved[0] += seconds
        if look:
            scr.refresh()  # what the slow timer does
            wait_until(lambda: not scr.busy)
        now['raw'].update(t=time.time())
        for k in ('hesai', 'livox'):
            now['raw'][k].update({f: int(time.time() * 1e9) for f in ('last_rx_ns', 'points_last_rx_ns', 'imu_last_rx_ns')})
        win.rigd.changed.emit(win.rigd.view())
        win.refresh_steps()

    def said(down):
        recording_now = now['mode'] == 'record'
        assert win.ptp_down() is down
        assert ('shared clock not running' in win.status.text()) is down, win.status.text()
        assert (win.steps.tiles[3].sub == 'Shared clock not running') is down, win.steps.tiles[3].sub
        assert live.sync_warn.text() == (S_CLOCK[recording_now] if down else '')
        assert ('clocks' in live.card.title.full) is down, live.card.title.full
        assert (scr.hes_row.state == 'warn') is down

    later(S.REPROBE_S)  # before the recording
    said(True)
    now.update(mode='record', session_dir='/x/2026-12-26_10-00-00_hall')
    n = len(probes)
    later(progress.STALE_PROBE_S + 5, look=False)  # no answer since: the last one stays
    said(True)
    up[0] = True
    later(S.REPROBE_S)  # a newer answer replaces it
    said(False)
    up[0] = False
    later(S.REPROBE_S)  # it dies during the recording
    said(True)
    later(progress.STALE_PROBE_S + 5, look=False)
    said(True)
    later(S.REPROBE_S)
    said(True)
    assert len(probes) == n  # nothing asked the Hesai beside the hidden recording
    now.update(mode='preview', session_dir=None)
    later(2, look=False)  # the recording has just stopped
    said(True)
    later(progress.STALE_PROBE_S + 5)  # the looks go on
    said(True)
    up[0] = True
    later(S.REPROBE_S)
    said(False)
    monkeypatch.undo()
    win.close()
