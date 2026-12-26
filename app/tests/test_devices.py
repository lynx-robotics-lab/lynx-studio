"""Connect screen: IP validation, settings round-trip, sensor rows with and without rigd, the dialogs, Stop / Start."""

import time

import pytest
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton

from lynx_studio.devices import screen as D
from lynx_studio.main_window import MainWindow
from lynx_studio.settings import Settings

REAL_SCAN = D.scan_cameras  # conftest stubs it for every test


def test_ip_validation():
    assert D.valid_ip(' 192.168.1.201 ') == '192.168.1.201'
    for bad in ('', '1.2.3', '1.2.3.4.5', '256.1.1.1', 'a.b.c.d', '::1', '1.2.3.4/24', '01.2.3.4'):
        assert D.valid_ip(bad) is None, bad
    assert D.check_ips('192.168.1.201', '192.168.1.3', '192.168.1.100') == (('192.168.1.201', '192.168.1.3', '192.168.1.100'), None)
    assert 'Livox' in D.check_ips('192.168.1.201', 'x', '192.168.1.100')[1]
    assert 'differ' in D.check_ips('192.168.1.3', '192.168.1.3', '192.168.1.100')[1]


def view(state='idle', mode=None, raw=None, session_dir=None, pid=None):
    return {'state': state, 'mode': mode, 'raw': raw or {}, 'message': '', 'detail': '', 'pid': pid, 'session_dir': session_dir}


def texts(tile):
    return [l.text() for l in tile.findChildren(QLabel)]


def build(qapp, xdg):
    win = MainWindow(Settings())
    return win, win.stack.widget(4)


def test_idle_shows_configured_ips_and_not_connected(qapp, xdg):
    win, scr = build(qapp, xdg)
    s = Settings()
    s.hesai_ip, s.livox_ip, s.host_ip = '10.0.0.2', '10.0.0.3', '10.0.0.1'
    win.settings = scr.settings = s
    scr.on_view(view())
    h, l = (texts(scr.tiles[k]) for k in ('hesai', 'livox'))
    assert 'Not connected' in h and '10.0.0.2' in h and 'UDP 2368' in h and 'PTC 9347' in h
    assert 'Not connected' in l and '10.0.0.3' in l and '10.0.0.1' in l and 'UDP 56301' in l and 'UDP 56401' in l
    assert h.count('Unknown') == 3 and l.count('Unknown') == 2 and '—' not in ''.join(h + l)  # spin, firmware, clock / serial, fw type: nothing known, nothing invented
    assert not any('later builds' in t for t in texts(scr))  # no promise, and no dead "Add a sensor" button
    for mode in ('Black', 'White'):
        win.build(mode)
        assert win.grab().width() > 0
    win.close()


def test_tiles_show_rigd_sensor_meta_in_preview_and_record(qapp, xdg):
    win, scr = build(qapp, xdg)
    raw = {'hesai': {'connected': True}, 'livox': {'connected': False},
           'sensors': {'hesai': {'firmware': '4.51', 'spin_code': '2', 'spin_rpm': 600, 'clock_source': '1', 'return_mode': None},
                       'livox': {'serial': '47MDN6D0030771', 'fw_type': 1}}}
    for mode in ('preview', 'record'):
        scr.on_view(view('running', mode, raw, None, 7))
        h, l = (texts(scr.tiles[k]) for k in ('hesai', 'livox'))
        assert 'Connected' in h and '4.51' in h and '600 RPM' in h and 'PTP' in h and 'Return mode' not in h
        assert 'No data' in l and '47MDN6D0030771' in l and '1' in l
    raw['sensors']['hesai'].update(spin_rpm=None, spin_code='3', return_mode='Last')
    scr.on_view(view('running', 'preview', raw, None, 7))
    assert 'Code 3' in texts(scr.tiles['hesai']) and 'Last' in texts(scr.tiles['hesai'])
    scr.on_view(view())  # nothing running: no value is kept from before
    assert 'Not connected' in texts(scr.tiles['hesai']) and '4.51' not in texts(scr.tiles['hesai'])
    win.close()


def test_tile_rebuilds_rows_only_when_they_change(qapp, xdg):
    win, scr = build(qapp, xdg)
    t = scr.tiles['hesai']
    t.set_rows('NO DATA', False, (('A', '1'),))
    first = t.findChildren(QLabel)
    t.set_rows('Connected', True, [('A', '1')])
    assert t.findChildren(QLabel) == first and t.status.text() == 'Connected'
    t.set_rows('Connected', True, [('A', '2')])
    assert t.findChildren(QLabel) != first
    win.close()


def test_save_round_trips_and_restarts_only_a_preview(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg)
    calls = []
    monkeypatch.setattr(scr.rigd, 'restart_preview', lambda: calls.append(1))
    ips = ('10.1.1.2', '10.1.1.3', '10.1.1.1')
    monkeypatch.setattr(scr.rigd, 'view', lambda: view('running', 'record', pid=5))
    scr.save(ips, restart=True)
    assert not calls  # a recording is never restarted
    assert (Settings().hesai_ip, Settings().livox_ip, Settings().host_ip) == ips  # a fresh Settings reads it back from disk
    assert win.ips_pending_pid == 5 and 'restart' in scr.pending.text()
    monkeypatch.setattr(scr.rigd, 'view', lambda: view('running', 'preview', pid=6))
    scr.save(ips, restart=True)
    assert calls == [1]
    monkeypatch.setattr(scr.rigd, 'view', lambda: view())
    scr.on_view(view())
    assert scr.pending.text() == ''
    assert 'ip' in str(texts(scr.tiles['hesai'])).lower() and '10.1.1.2' in texts(scr.tiles['hesai'])
    win.close()


def test_dialog(qapp, xdg):
    s = Settings()
    d = D.IpDialog(None, s, can_restart=False)
    assert not hasattr(d, 'now') and d.edits['hesai'].text() == '192.168.1.201'
    assert d.save.isEnabled() and d.values()[0] == ('192.168.1.201', '192.168.1.3', '192.168.1.100')
    d.edits['livox'].setText('999.1.1.1')
    assert not d.save.isEnabled() and 'Livox' in d.err.text()
    d.edits['livox'].setText('192.168.1.4')
    assert d.save.isEnabled() and d.err.text() == ''
    assert any(D.NOTE in l.text() for l in d.findChildren(QLabel)) and any(D.APPLY in l.text() for l in d.findChildren(QLabel))
    d = D.IpDialog(None, s, can_restart=True)
    assert d.now.text() == 'Restart preview now' and d.now.isEnabled()
    d.edits['host'].setText('nope')
    assert not d.now.isEnabled()
    d.edits['host'].setText('192.168.1.100')
    d.now.click()
    assert d.restart and d.result() == QDialog.Accepted


@pytest.mark.parametrize('sid', ['hesai', 'livox'])
def test_configure_button_opens_dialog_on_its_sensor(qapp, xdg, monkeypatch, sid):
    """Regression: QPushButton.clicked(bool) used to land in the lambda's `sid=sid` default and crash the dialog."""
    import sys

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    errors, seen = [], []
    monkeypatch.setattr(sys, 'excepthook', lambda *a: errors.append(a))
    win, scr = build(qapp, xdg)

    def close_dialog():
        d = QApplication.activeModalWidget()
        seen.append((type(d), d.focusWidget() is d.edits[sid]))
        d.reject()
    QTimer.singleShot(0, close_dialog)
    next(b for b in scr.tiles[sid].findChildren(QPushButton) if b.text() == 'Settings').click()
    assert errors == [] and seen == [(D.IpDialog, True)]
    win.close()


def test_sbg_tile_from_rigd_status(qapp, xdg):
    win, scr = build(qapp, xdg)
    scr.on_view(view())
    t = texts(scr.tiles['sbg'])
    assert 'Not connected' in t and 'Automatic' in t and not scr.tiles['sbg'].notes.isVisibleTo(scr.tiles['sbg'])
    sbg = {'connected': True, 'port': '/dev/ttyUSB0', 'baud': 921600, 'crc_errors': 0, 'bad_etx': 0, 'latency_timer_ms': 16,
           'rates': {'IMU_SHORT': 10.0},
           'gnss': {'fix': 'NO_SOLUTION', 'sv_used': 0, 'sv_tracked': 8, 'secondary_used': 6, 'secondary_tracked': 14,
                    'heading_status': 'INSUFFICIENT_OBS', 'heading_valid': False, 'cn0_mean': None},
           'health': ['No GNSS fix: 0 satellites used', 'Serial latency 16 ms']}
    scr.on_view(view('running', 'preview', {'sbg': sbg}, None, 7))
    t = texts(scr.tiles['sbg'])
    for want in ('Live', '/dev/ttyUSB0', '921600', 'No fix', '0 / 8', '6 / 14', 'Not solved', 'Unknown', '0 errors, 16 ms latency', '10 Hz'):
        assert want in t, want
    assert scr.tiles['sbg'].notes.text() == f'No GNSS fix: 0 satellites used\nSerial latency 16 ms\n{D.NOT_PINNED}'
    sbg['gnss'].update(heading_valid=True, heading_deg=91.25, heading_acc_deg=0.4, baseline_m=1.02)
    scr.on_view(view('running', 'preview', {'sbg': sbg}, None, 8))
    assert '91.2° ±0.4, antennas 1.02 m apart' in texts(scr.tiles['sbg'])
    win.close()


def zed_usb(serial='32957407', speed=5000, ctrl='0000:00:14.0'):
    """This rig's ZED 2i: video on the USB 3 bus, HID (the serial) behind the internal hub, one physical port; plus a webcam."""
    from lynx_studio.system import usb
    port = ('/sys/p/usb1-port1',)
    dev = lambda name, pid, ser, sp, path, ports, vendor='2b03', cls='00', pname='': usb.UsbDevice(
        name, vendor, pid, '', pname, ser, sp, 1, '', cls, 'usb1', ctrl, path, ports)
    return usb.Scan([dev('2-1', 'f880', 'OV0001', speed, '/sys/x/usb2/2-1', port),
                     dev('1-1', '2512', '', 480, '/sys/x/usb1/1-1', port, vendor='0424', cls='09'),
                     dev('1-1.2', 'f881', serial, 12, '/sys/x/usb1/1-1/1-1.2', ('/sys/p/1-1-port2',) + port),
                     dev('1-7', '0c45', '', 480, '/sys/x/usb1/1-7', ('/sys/p/usb1-port7',), vendor='0c45', cls='ef', pname='USB Webcam')], [])


def test_zed_tile_from_usb_settings_and_rigd(qapp, xdg):
    s = Settings()
    s.cameras = [{'serial': 32957407, 'resolution': 'HD720', 'fps': 30, 'enabled': True}]
    scan = {'sdk': True, 'cameras': [], 'usb': zed_usb(), 'error': None}
    assert D.zed_serials(scan, view(), s) == [32957407]
    status, live, rows, notes = D.zed_tile_info(32957407, scan, view(), s)
    r = dict(rows)
    assert status == 'Connected' and not live and notes == []
    assert r['USB link'] == 'USB 3, 5 Gb/s' and r['USB controller and load'] == '0000:00:14.0, 111 of about 350 MB/s'
    assert r['Shares it with'] == 'USB Webcam'
    assert r['Mode'] == 'HD720 at 30 fps' and r['Model and firmware'] == 'Unknown / Unknown'
    st = {'state': 'running', 'model': 'ZED 2i', 'fw': 1523, 'fps': 29.97, 'dropped': 2, 'imu_hz': 400.2,
          'temperature_c': {'imu': 36.4}, 'exposure_us': 8000, 'gain': 74, 'error': None, 'last_exit': None}
    status, live, rows, _ = D.zed_tile_info(32957407, scan, view('running', 'preview', {'zed': {'32957407': st}}, pid=7), s)
    r = dict(rows)
    assert status == 'Live' and live and r['Model and firmware'] == 'ZED 2i / 1523'
    assert r['Frames a second, dropped'] == '30.0, 2 dropped' and r['IMU rate, temperature'] == '400 Hz, 36.4 °C'
    assert r['Exposure, gain'] == '8.0 ms, gain 74'
    # a USB 2 link is a warning on the row
    status, _, rows, notes = D.zed_tile_info(32957407, dict(scan, usb=zed_usb(speed=480)), view(), s)
    assert dict(rows)['USB link'] == 'USB 2, 480 Mb/s' and any('USB 2 link' in n for n in notes)
    # no SDK: said on the tile, the rest still works
    status, _, _, notes = D.zed_tile_info(32957407, {'sdk': False, 'cameras': [], 'usb': zed_usb(), 'error': None}, view(), s)
    assert notes[0] == D.NO_SDK and status == 'Connected'
    st = {'state': 'failed', 'error': 'camera S/N 32957407 not found', 'last_exit': None}
    status, live, _, notes = D.zed_tile_info(32957407, scan, view('running', 'preview', {'zed': {'32957407': st}}, pid=7), s)
    assert (status, live, notes) == ('Failed', False, ['camera S/N 32957407 not found'])


def test_zed_tiles_on_screen_and_configure(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg)
    assert list(scr.zed_tiles) == [None]  # nothing found yet: one placeholder tile
    scr.on_scan({'sdk': False, 'cameras': [], 'usb': D.usb.Scan([], []), 'error': None})
    assert D.NO_SDK in ' '.join(texts(scr.zed_tiles[None]))
    scr.on_scan({'sdk': True, 'cameras': [{'serial': 32957407, 'model': 'MODEL.ZED2i', 'state': 'AVAILABLE', 'path': '/dev/video0'},
                                          {'serial': 0, 'model': 'ZED 2i', 'state': 'NOT AVAILABLE', 'path': '/dev/video1'}],  # open: S/N 0
                 'usb': zed_usb(), 'error': None})
    assert list(scr.zed_tiles) == [32957407] and 'ZED 2i' in texts(scr.zed_tiles[32957407])
    assert scr.grid.getItemPosition(scr.grid.indexOf(scr.zed_tiles[32957407]))[:2] == (2, 0)  # one row per sensor now
    restarted = []
    monkeypatch.setattr(scr.rigd, 'restart_preview', lambda: restarted.append(1))
    scr.save_zed(32957407, 'HD1080', 15, True)
    assert win.settings.cameras == [{'serial': 32957407, 'resolution': 'HD1080', 'fps': 15, 'enabled': True}]
    assert win.settings.streams[-2:] == ['zed_32957407_frame', 'zed_32957407_imu'] and restarted == []  # no preview running
    assert 'HD1080 at 15 fps' in texts(scr.zed_tiles[32957407])
    scr.save_zed(32957407, 'HD1080', 15, False)
    assert not [n for n in win.settings.streams if n.startswith('zed_')]
    d = D.ZedDialog(scr, 32957407, win.settings.camera(32957407))
    d.res.setCurrentText('HD2K')
    assert [d.fps.itemText(i) for i in range(d.fps.count())] == ['15'] and d.values() == ('HD2K', 15, False)
    d.res.setCurrentText('VGA')
    assert [d.fps.itemText(i) for i in range(d.fps.count())] == ['15', '30', '60', '100'] and d.values()[1] == 15
    # two cameras: a row each, the SBG under them
    scr.on_scan({'sdk': True, 'cameras': [{'serial': 1, 'model': 'MODEL.ZED2i', 'state': 'AVAILABLE', 'path': ''}], 'usb': zed_usb(), 'error': None})
    assert list(scr.zed_tiles) == [32957407, 1] and scr.grid.getItemPosition(scr.grid.indexOf(scr.zed_tiles[1]))[:2] == (3, 0)
    assert scr.grid.getItemPosition(scr.grid.indexOf(scr.tiles['sbg']))[:2] == (4, 0)
    win.close()


def test_sbg_apply_and_save_stops_and_restarts_preview(qapp, xdg, monkeypatch):
    import sys
    import time

    win, scr = build(qapp, xdg)
    rigd = scr.rigd
    calls, state = [], {'v': view('running', 'preview', {'sbg': {'connected': True, 'port': '/dev/ttyUSB3', 'baud': 460800}}, pid=9)}
    monkeypatch.setattr(rigd, 'view', lambda: state['v'])
    monkeypatch.setattr(rigd, 'stop', lambda back=True: calls.append(('stop', back, rigd.hold)))
    monkeypatch.setattr(rigd, 'start', lambda mode, name=None: calls.append(('start', mode, rigd.hold)))
    ran = []
    fake = 'import json, sys, time; time.sleep(0.5); print("noise"); print(json.dumps({"ok": True, "detail": "saved: " + " ".join(sys.argv[1:])}))'
    monkeypatch.setattr(D, 'sbg_apply_command', lambda port, baud: ran.append((port, baud)) or (sys.executable, ['-c', fake, port, str(baud)]))
    rigd.changed.emit(state['v'])
    assert scr.sbg_btn.text() == 'Apply && save to device' and scr.sbg_btn.isEnabled()
    monkeypatch.setattr(scr, 'confirm_sbg', lambda: False)
    scr.apply_sbg()
    assert not calls and scr.sbg.job is None  # declined: nothing happens
    monkeypatch.setattr(scr, 'confirm_sbg', lambda: True)
    scr.apply_sbg()
    assert calls == [('stop', False, rigd.hold)] and rigd.hold and not ran  # rigd is held off before it lets go of the port
    assert scr.sbg_btn.text() == 'Saving…' and not scr.sbg_btn.isEnabled()
    state['v'] = view()  # rigd gone: the save runs on the port rigd last reported
    rigd.changed.emit(state['v'])
    assert ran == [('/dev/ttyUSB3', 460800)]
    win.build('White')  # a theme rebuild mid-save: the save carries on, the new screen shows it
    scr = win.stack.widget(4)
    assert scr.sbg_btn.text() == 'Saving…'
    end = time.monotonic() + 10
    while scr.sbg.job and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    assert rigd.hold == '' and calls[-1] == ('start', 'preview', '')  # rigd may start again, and the preview does
    assert 'Saved: /dev/ttyUSB3 460800' in scr.tiles['sbg'].notes.text() and scr.sbg_btn.isEnabled()
    state['v'] = view('running', 'record', pid=10)
    rigd.changed.emit(state['v'])
    assert not scr.sbg_btn.isEnabled()  # never while recording
    state['v'] = view()  # closing with a "recording" would ask what to do with it
    win.close()


def test_sbg_result_parsing():
    assert D.sbg_result('x\n{"ok": false, "detail": "save failed"}\n') == 'Save failed: save failed'
    assert D.sbg_result('Traceback\nOSError: busy\n') == 'Save failed: OSError: busy'
    assert D.sbg_result('') == 'Save failed: no output'


FAKE_HELPER = """#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
open(os.environ['FAKE_LOG'], 'a').write(' '.join(a) + '\\n')
ok = not os.environ.get('FAKE_FAIL')
print(json.dumps({'ok': ok, 'action': ' '.join(a[:2]), 'detail': 'AU04YIPF -> /dev/lynx-sbg' if ok else 'no usable USB serial number'}))
sys.exit(0 if ok else 1)
"""


def fake_helper(tmp_path, monkeypatch, fail=False):
    exe, log = tmp_path / 'fake-helper', tmp_path / 'calls.log'
    exe.write_text(FAKE_HELPER)
    exe.chmod(0o755)
    log.write_text('')
    monkeypatch.setenv('LYNX_HELPER', str(exe))
    monkeypatch.setenv('FAKE_LOG', str(log))
    if fail:
        monkeypatch.setenv('FAKE_FAIL', '1')
    return log


def wait_for(cond, timeout=15.0):
    import time
    from PySide6.QtWidgets import QApplication
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, 'timed out'
        QApplication.processEvents()
        time.sleep(0.005)


SBG_USB = {'connected': True, 'port': '/dev/ttyUSB0', 'baud': 921600, 'crc_errors': 0, 'bad_etx': 0,
           'adapter': {'vendor': '0403', 'product': '6001', 'serial': 'AU04YIPF'}}


def test_sbg_pin_target_and_rows():
    assert D.sbg_pin_target(SBG_USB) == ('ttyUSB0', 'AU04YIPF')
    assert D.sbg_pin_target({**SBG_USB, 'port': '/dev/ttyACM3'}) == ('ttyACM3', 'AU04YIPF')
    for bad in (None, {}, {**SBG_USB, 'connected': False}, {**SBG_USB, 'pinned': True}, {**SBG_USB, 'adapter': {'serial': None}},
                {**SBG_USB, 'port': '/dev/lynx-sbg'}, {**SBG_USB, 'port': '/dev/ttyUSB0; rm'}, {**SBG_USB, 'port': None}):
        assert D.sbg_pin_target(bad) is None, bad
    pinned = {**SBG_USB, 'port': '/dev/lynx-sbg', 'pinned': True}
    rows, health = D.sbg_rows(pinned)
    assert ('Port', '/dev/lynx-sbg (pinned to AU04YIPF)') in rows and D.NOT_PINNED not in health
    assert D.NOT_PINNED in D.sbg_rows(SBG_USB)[1]
    assert D.NOT_PINNED not in D.sbg_rows({**SBG_USB, 'connected': False})[1] and D.sbg_rows(None)[1] == []


def test_sbg_pin_button_calls_the_helper(qapp, xdg, tmp_path, monkeypatch):
    log = fake_helper(tmp_path, monkeypatch)
    win, scr = build(qapp, xdg)
    scr.on_view(view())
    assert not scr.pin_btn.isVisibleTo(scr)  # not connected
    scr.on_view(view('running', 'preview', {'sbg': SBG_USB}, None, 7))
    assert scr.pin_btn.isVisibleTo(scr) and scr.pin_btn.text() == 'Pin this device'
    assert D.NOT_PINNED in scr.tiles['sbg'].notes.text()
    monkeypatch.setattr(scr.rigd, 'view', lambda: view('running', 'preview', {'sbg': SBG_USB}, None, 7))
    scr.pin_btn.click()
    assert not scr.pin_btn.isEnabled()
    wait_for(lambda: not scr.pinning)
    assert [c for c in log.read_text().splitlines() if c.startswith('serial')] == ['serial pin sbg ttyUSB0']
    assert not scr.pin_btn.isVisibleTo(scr) and 'Pinned: AU04YIPF is /dev/lynx-sbg' in scr.tiles['sbg'].notes.text()
    assert D.NOT_PINNED not in scr.tiles['sbg'].notes.text()
    win.close()


def test_sbg_pin_failure_is_shown(qapp, xdg, tmp_path, monkeypatch):
    log = fake_helper(tmp_path, monkeypatch, fail=True)
    win, scr = build(qapp, xdg)
    v = view('running', 'preview', {'sbg': SBG_USB}, None, 7)
    monkeypatch.setattr(scr.rigd, 'view', lambda: v)
    scr.on_view(v)
    scr.pin_btn.click()
    wait_for(lambda: not scr.pinning)
    assert 'Pin failed: no usable USB serial number' in scr.tiles['sbg'].notes.text()
    assert scr.pin_btn.isVisibleTo(scr) and scr.pin_btn.isEnabled()  # can retry
    win.close()


def test_sbg_pin_shows_pinned_port_and_no_button(qapp, xdg):
    win, scr = build(qapp, xdg)
    scr.on_view(view('running', 'preview', {'sbg': {**SBG_USB, 'port': '/dev/lynx-sbg', 'pinned': True}}, None, 7))
    assert '/dev/lynx-sbg (pinned to AU04YIPF)' in texts(scr.tiles['sbg'])
    assert not scr.pin_btn.isVisibleTo(scr) and D.NOT_PINNED not in scr.tiles['sbg'].notes.text()
    win.close()


def test_helper_serial_pin_validates_before_running(monkeypatch):
    from lynx_studio.system import helper
    ran, got = [], []
    monkeypatch.setattr(helper, 'run', lambda args, done=None: ran.append(args))
    for role, tty in (('nobody', 'ttyUSB0'), ('sbg', 'ttyUSB0;id'), ('sbg', '../ttyUSB0'), ('sbg"', 'ttyUSB0'), ('sbg', 'ttyS0')):
        helper.serial_pin(role, tty, got.append)
    assert ran == [] and len(got) == 5 and not any(r['ok'] for r in got)
    helper.serial_pin('sbg', 'ttyACM1')
    assert ran == [['serial', 'pin', 'sbg', 'ttyACM1']]


def wait_until(cond, timeout=10.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end
        QApplication.processEvents()
        time.sleep(0.02)


def test_the_startup_scan_leaves_the_sdk_list_alone_when_a_camera_is_about_to_open(qapp, xdg, monkeypatch):
    listed, scans = [], []
    monkeypatch.setattr(D, 'scan_cameras', REAL_SCAN)  # with every way to the hardware stubbed below
    monkeypatch.setattr(D.probe, 'find_python', lambda: 'py')
    monkeypatch.setattr(D.probe, 'list_cameras', lambda py: listed.append(py) or [])
    monkeypatch.setattr(D.usb, 'scan', lambda: D.usb.Scan([], []))
    monkeypatch.setattr(D, 'zed_video_in_use', lambda: False)
    cam = {'serial': 7, 'resolution': 'HD720', 'fps': 30, 'enabled': True}

    def first_show(autostart, cameras, state='idle'):
        listed.clear()
        s = Settings()
        s.autostart_preview, s.cameras = autostart, cameras
        win = MainWindow(s)
        scr = win.findChildren(D.DevicesScreen)[0]
        monkeypatch.setattr(win.rigd, 'view', lambda: {'state': state, 'mode': None, 'raw': {}, 'message': '', 'pid': None})
        scr.showEvent(QShowEvent())
        wait_until(lambda: scr.scan is not None)
        scans.append(bool(listed))
        return win, scr

    win, scr = first_show(True, [cam])  # the preview is about to open it
    assert not listed and scr.zed_tiles.keys() == {7}  # the settings still fill the tile
    listed.clear()
    scr.refresh.click()  # the user's own scan is a full one
    wait_until(lambda: not scr.scanning)
    assert listed == ['py']
    win.close()
    for args in ((False, [cam]), (True, []), (True, [{**cam, 'enabled': False}]), (False, [], 'running'), (False, [], 'starting')):
        first_show(*args)[0].close()
    assert scans == [False, True, True, True, False, False]



def test_a_skipped_camera_list_is_read_on_a_later_visit_once_the_cameras_are_free(qapp, xdg, monkeypatch):
    scans, state = [], {'state': 'running', 'mode': 'preview', 'raw': {}, 'message': '', 'pid': None}
    monkeypatch.setattr(D, 'scan_cameras', lambda list_sdk=True: scans.append(list_sdk) or {
        'sdk': True, 'cameras': [], 'usb': D.usb.Scan([], []), 'error': None, 'skipped': not list_sdk})
    s = Settings()
    s.cameras = [{'serial': 7, 'resolution': 'HD720', 'fps': 30, 'enabled': True}]
    s.streams = ['hesai', *D.zed_streams(7)]
    win = MainWindow(s)
    scr = win.stack.widget(4)
    monkeypatch.setattr(win.rigd, 'view', lambda: state)
    for _ in range(2):  # first show, and a visit while the preview still has the camera
        scr.showEvent(QShowEvent())
        wait_until(lambda: not scr.scanning and scr.scan is not None)
    assert scans == [False]
    state['state'] = 'idle'
    for _ in range(2):
        scr.showEvent(QShowEvent())
        wait_until(lambda: not scr.scanning)
    assert scans == [False, True]
    win.close()


def live_raw(**kw):
    t = int(time.time() * 1e9)
    return {'t': time.time(), 'hesai': {'connected': True, 'last_rx_ns': t},
            'livox': {'connected': True, 'points_last_rx_ns': t, 'imu_last_rx_ns': t}, **kw}


def test_rows_say_what_is_going_on_and_the_bar_sums_it_up(qapp, xdg, monkeypatch, tmp_path):
    from lynx_studio.live import rigd_client
    monkeypatch.setattr(rigd_client, 'USB_SERIAL', str(tmp_path))  # no SBG port
    win, scr = build(qapp, xdg)
    live = win.stack.widget(0)
    scr.on_view(view())
    assert scr.actions.title.full == 'The sensors are stopped' and scr.sensors_btn.text() == 'Start sensors'
    live.last = {'hz': {'hes': 10.02, 'liv': 9.6, 'imu': 200}}
    scr.on_view(view('running', 'preview', live_raw(), pid=3))
    assert [scr.tiles[k].status.text() for k in ('hesai', 'livox', 'sbg')] == ['Live', 'Live', 'Not connected']
    assert scr.tiles['hesai'].line.text() == '10\u00a0frames a second' and scr.tiles['livox'].line.text() == '9.6\u00a0frames a second'
    assert scr.tiles['sbg'].state == 'off' and scr.actions.title.full == 'Both lidars are live'  # no SBG is no warning
    assert scr.sensors_btn.text() == 'Stop sensors' and scr.sensors_btn.isEnabled()
    started = {'started_utc': '2000-01-01T00:00:00Z'}
    silent = live_raw(**started)
    silent['livox'] = {'connected': False}
    scr.on_view(view('running', 'preview', silent, pid=3))
    row = scr.tiles['livox']
    assert (row.status.text(), row.state, row.line.text()) == ('No data', 'warn', '')  # no old rate beside a warning
    assert scr.actions.title.full == 'No data from the Livox'
    win.close()


def test_stop_sensors_is_the_live_toggle_and_never_stops_a_recording(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg)
    live, calls = win.stack.widget(0), []
    monkeypatch.setattr(live, 'toggle_preview', lambda: calls.append(1))
    scr.sensors_btn.click()
    assert calls == [1]
    rec = view('running', 'record', live_raw(), pid=4)
    monkeypatch.setattr(scr.rigd, 'view', lambda: rec)
    scr.on_view(rec)
    assert not scr.sensors_btn.isEnabled() and 'recording' in scr.actions.sub.full
    scr.toggle_sensors()  # even if something presses it
    assert calls == [1]
    scr.on_view(view('starting', 'preview', pid=5))
    assert not scr.sensors_btn.isEnabled()  # the Live screen's guard
    monkeypatch.undo()
    win.close()


def test_an_off_camera_turns_on_and_a_missing_one_looks_again(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg)
    win.settings.cameras = [{'serial': 7, 'resolution': 'HD2K', 'fps': 15, 'enabled': False}]
    scr.on_scan({'sdk': True, 'cameras': [], 'usb': D.usb.Scan([], []), 'error': None})
    row = scr.zed_tiles[7]
    assert (row.status.text(), row.action.text()) == ('Off', 'Turn on') and not row.settings_b.isHidden()
    row.action.click()
    assert win.settings.cameras == [{'serial': 7, 'resolution': 'HD2K', 'fps': 15, 'enabled': True}]
    assert (row.status.text(), row.action.text(), row.state) == ('Not connected', 'Look again', 'off')
    assert scr.refresh.isHidden()  # the row offers it
    scr.on_scan({'sdk': True, 'cameras': [], 'usb': D.usb.Scan([], []), 'error': None, 'skipped': True})
    assert scr.limited.isHidden()  # the automatic scan says nothing
    monkeypatch.setattr(D, 'scan_cameras', lambda list_sdk=True: {
        'sdk': True, 'cameras': [], 'usb': D.usb.Scan([], []), 'error': None, 'skipped': True})
    row.action.click()
    wait_until(lambda: not scr.scanning)
    assert not scr.limited.isHidden() and scr.limited.text() == D.LIMITED
    win.close()


def test_nothing_restarts_the_sensors_while_a_recording_waits_to_start(qapp, xdg, monkeypatch):
    """Record pressed in a preview: rigd still says 'preview' until the old process is gone (`pending`)."""
    win, scr = build(qapp, xdg)
    win.settings.cameras = [{'serial': 7, 'resolution': 'HD2K', 'fps': 15, 'enabled': False}]
    scr.on_scan({'sdk': True, 'cameras': [], 'usb': D.usb.Scan([], []), 'error': None})
    v = view('running', 'preview', live_raw(), pid=3)
    calls = []
    monkeypatch.setattr(scr.rigd, 'view', lambda: v)
    monkeypatch.setattr(scr.rigd, 'restart_preview', lambda: calls.append('restart'))
    monkeypatch.setattr(scr.sbg, 'start', lambda: calls.append('sbg'))
    monkeypatch.setattr(scr, 'confirm_sbg', lambda: True)
    monkeypatch.setattr(win.stack.widget(0), 'toggle_preview', lambda: calls.append('toggle'))
    scr.rigd.pending = ('record', 'walk')
    scr.on_view(v)
    row = scr.zed_tiles[7]
    assert not row.action.isEnabled() and not scr.sbg_btn.isEnabled() and not scr.sensors_btn.isEnabled()
    scr.turn_on(7)
    scr.apply_sbg()
    scr.toggle_sensors()
    scr.save(('10.0.0.2', '10.0.0.3', '10.0.0.1'), restart=True)
    D.store_zed(win.settings, scr.rigd, 7, 'HD720', 30)
    assert calls == []
    scr.rigd.pending = None
    monkeypatch.undo()
    win.close()


def test_a_silent_motion_sensor_is_named_in_plain_words(qapp):
    st = D.lidar_status('livox', view('running', 'preview', {'livox': {'connected': True}}), Settings(),
                        {'livox': ('red', 'IMU: no data for 3 s')}, False)
    assert st[2] == 'No motion data for 3\u00a0s'
