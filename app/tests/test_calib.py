"""Calibrate engine (recovers a known transform) and screen (builds, accepts, collects live frames, reads a segment)."""
import json
import time
from pathlib import Path

import numpy as np
import pytest
import rigpy
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from lynx_studio.calib import engine, screen as S
from lynx_studio.main_window import MainWindow
from lynx_studio.replay.player import Index
from lynx_studio.settings import Settings


def wait_until(cond, timeout=60.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, 'timed out'
        QApplication.processEvents()
        time.sleep(0.01)


SOAK30 = Path('~/LidarRecordings/2026-11-25_10-49-44_soak30').expanduser()


def room(n=60_000, seed=0):
    """An asymmetric room (4 walls, a box and a low table, with tops) around the origin. The fixture's synthetic Hesai
    frame is a rotationally symmetric ring-and-wall scene, in which yaw cannot be observed at all."""
    r = np.random.default_rng(seed)
    # (axis-aligned rectangle) = (x0, x1, y0, y1, z0, z1), one of its extents zero
    rects = [(6, 6, -3, 5, -1, 2), (-4, -4, -3, 5, -1, 2), (-4, 6, 5, 5, -1, 2), (-4, 6, -3, -3, -1, 2),
             (1.5, 2.3, 1.0, 1.4, 0.2, 0.2), (1.5, 1.5, 1.0, 1.4, -1, 0.2), (1.5, 2.3, 1.0, 1.0, -1, 0.2),
             (2.0, 2.6, -2.0, -1.1, 0.6, 0.6), (2.0, 2.0, -2.0, -1.1, -1, 0.6), (2.0, 2.6, -1.1, -1.1, -1, 0.6)]
    pick = [rects[i] for i in r.integers(0, len(rects), n)]
    lo, hi = np.array([[a[0], a[2], a[4]] for a in pick]), np.array([[a[1], a[3], a[5]] for a in pick])
    return lo + (hi - lo) * r.random((n, 3))


@pytest.fixture(params=['room', 'soak30'])
def scene(request):
    if request.param == 'room':
        return room()
    if not SOAK30.exists():
        pytest.skip('soak30 not on this machine')
    return rigpy.Session(str(SOAK30)).read_frame('hesai', 100)['xyz'].astype(np.float64)


def test_engine_recovers_known_transform(scene):
    """The scene is the Hesai side; the Livox side is another noisy subset of it, seen from a frame rotated 30 deg in
    yaw and 10 cm in z."""
    rng = np.random.default_rng(1)
    truth = dict(x=0.0, y=0.0, z=0.1, roll=0.0, pitch=0.0, yaw=np.radians(30))
    inv = np.linalg.inv(engine.to_T(truth))
    sub = scene[rng.random(len(scene)) < 0.6]
    liv = engine.apply(inv, sub) + rng.normal(0, 0.01, sub.shape)
    hes = scene + rng.normal(0, 0.01, scene.shape)
    seen = []
    r = engine.register(hes, liv, None, lambda f, m: seen.append(f))
    assert abs(np.degrees(r['yaw']) - 30) < 0.5 and abs(r['z'] - 0.1) < 0.02
    assert abs(r['x']) < 0.02 and abs(r['y']) < 0.02
    assert r['fitness'] > 0.5 and r['agree'] >= 1 and r['starts'] >= 1 and seen == sorted(seen) and seen[-1] < 1


@pytest.fixture
def hesai_frame():
    return room()


def test_job_runs_in_another_process_and_reports_errors(hesai_frame):
    j = engine.Job(np.zeros((10, 3)), np.zeros((10, 3)))
    ev = []
    wait_until(lambda: ev.extend(j.poll()) or j.finished, 60)
    assert ev[-1][0] == 'error' and 'Too few lidar points between 0.5 and 30 m' in ev[-1][1]
    noisy = hesai_frame + np.random.default_rng(2).normal(0, 0.01, hesai_frame.shape)
    j = engine.Job(noisy, noisy)  # identical clouds: the identity is a perfect answer
    ev = []
    wait_until(lambda: ev.extend(j.poll()) or j.finished, 120)
    assert ev[-1][0] == 'done' and ev[-1][1]['fitness'] > 0.9 and any(e[0] == 'progress' for e in ev)
    j = engine.Job(noisy, noisy)
    j.cancel()
    assert j.finished and not j.p.is_alive()


@pytest.fixture(autouse=True)
def open3d_there(monkeypatch):
    """The screen tests are about the screen: the lidar run is offered as on a computer that has open3d."""
    monkeypatch.setattr(S, 'open3d_missing', lambda: False, raising=False)


def sensors(monkeypatch, win, state='running'):
    """rigd as the Record screen would report it while the live view runs."""
    view = {'state': state, 'mode': 'preview' if state == 'running' else None, 'raw': {}, 'message': '', 'detail': '',
            'pid': None, 'session_dir': None}
    monkeypatch.setattr(win.rigd, 'view', lambda: view)


def build(qapp, xdg):
    win = MainWindow(Settings())
    win.go(2)
    return win, win.findChildren(S.CalibScreen)[0]


def test_screen_builds_in_both_modes_and_keeps_state(qapp, xdg):
    win, scr = build(qapp, xdg)
    assert scr.run_btn.text().strip() == 'Start calibration' and not scr.accept_b.isEnabled()
    assert scr.status.text() == '' and scr.hist.count() == 1  # "no calibration yet"
    for mode in ('Black', 'White'):
        win.build(mode)
        assert win.grab().width() > 0
    assert win.findChildren(S.CalibScreen)[0].st is scr.st
    win.close()


def test_viewports_stay_flat_whatever_the_shared_display_mode(qapp, xdg):
    from dataclasses import replace
    from lynx_studio.pointstyle import PointStyle
    from lynx_studio.viewport import PointViewport
    st = Settings()
    st.point_style = replace(PointStyle(), transformer='height').to_dict()  # the Live / Replay choice
    win, scr = build(qapp, xdg)
    z = lambda v: np.column_stack([np.zeros(2), np.zeros(2), [v, v + 3]]).astype(np.float32)
    for v in (scr.cur_view, scr.cand_view):
        v.show()
        v.set_layers([('hes', z(0), None, None), ('liv', z(1), None, None)])
        assert v.style.transformer == 'flat' and not v.gear.isVisible()
        c = v.data['c'][:, :3].tolist()
        assert c[0] == c[1] == list(v.colors['hes']) and c[2] == c[3] == list(v.colors['liv']) and c[0] != c[2]
        v.set_style(replace(v.style, transformer='intensity'))  # nothing can switch it away
        assert v.style.transformer == 'flat'
    assert Settings().point_style['transformer'] == 'height'  # and the shared mode is left alone
    other = PointViewport(settings=Settings())
    assert other.style.transformer == 'height'  # Live and Replay viewports still follow it
    other.deleteLater()
    win.close()


def fake_run(cand):
    pts = np.random.default_rng(0).random((200, 3)) * 5
    from scipy.spatial import cKDTree
    return {'hesai': pts, 'livox': pts, 'agree': 5, 'starts': 5, 'seconds': 3.0, 'from_init': 'yaw0', 'current_fitness': 0.1,
            **cand}, cKDTree(pts)


def test_accept_writes_calibration_and_history(qapp, xdg):
    win, scr = build(qapp, xdg)
    cand = dict(x=0.0, y=0.0, z=0.0, roll=0.0, pitch=0.0, yaw=0.0)
    cand['x'] = 0.123456789  # full precision survives a fine-tune of another value
    scr.st.run, scr.st.tree = fake_run(cand)
    scr.st.cand = dict(cand)
    scr.st.source, scr.st.name = S.REPLAY, 'demo'
    scr.refresh()
    assert scr.accept_b.isEnabled() and scr.big.text().endswith('%')
    scr.spins['z'].setValue(0.13)  # fine-tune: the candidate follows (degrees to radians for angles), and is what gets saved
    scr.spins['yaw'].setValue(10.0)
    assert abs(scr.st.cand['z'] - 0.13) < 1e-9 and abs(scr.st.cand['yaw'] - np.radians(10)) < 1e-9 and scr.st.tuned
    before = scr.big.text()
    scr.spins['y'].setValue(0.3)
    assert scr.big.text() != before  # the overlay follows
    scr.spins['y'].setValue(0.0)
    assert scr.st.cand['x'] == 0.123456789
    scr.accept_b.click()
    saved = json.loads((xdg / 'lynx-studio' / 'calibration.json').read_text())
    assert saved['z'] == 0.13 and abs(saved['yaw'] - np.radians(10)) < 1e-9 and saved['metrics']['source'] == 'replay demo'
    assert 'fine-tuned' in saved['note'] and saved['metrics']['starts_agree'] == 5
    assert saved['metrics']['from_init'] == 'fine-tune' and saved['x'] == 0.123456789
    hist = list((xdg / 'lynx-studio' / 'calibrations').glob('*.json'))
    assert len(hist) == 1 and json.loads(hist[0].read_text()) == saved
    assert not list((xdg / 'lynx-studio').rglob('*.tmp'))
    assert win.tap.extrinsic['z'] == 0.13 and scr.st.run is None and not scr.accept_b.isEnabled()
    assert scr.hist.count() == 1
    assert scr.st.msg[1] == 'ok'
    scr.st.run, scr.st.tree = fake_run(cand)
    scr.st.cand = dict(cand)
    scr.refresh()
    scr.reject_b.click()
    assert scr.st.run is None and json.loads((xdg / 'lynx-studio' / 'calibration.json').read_text()) == saved
    win.close()


def test_live_frames_are_collected_with_the_extrinsic_undone(qapp, xdg, hesai_frame, monkeypatch):
    win, scr = build(qapp, xdg)
    started = []
    monkeypatch.setattr(scr, 'start', lambda h, l: started.append((h, l)))
    win.tap.extrinsic = dict(x=0.0, y=0.0, z=0.1, roll=0.0, pitch=0.0, yaw=np.radians(30))
    sensors(monkeypatch, win)
    scr.set_source(S.LIVE)
    scr.run_btn.click()
    assert scr.st.collect is not None
    raw = hesai_frame[:500]
    fused = engine.apply(engine.to_T(win.tap.extrinsic), raw)
    for i in range(S.N_LIVOX):
        hes = hesai_frame[i:i + 500]
        scr.on_frame({'layers': [('hes', hes, None, None), ('liv', fused + i, None, None)]})
        scr.on_frame({'layers': [('hes', hes, None, None), ('liv', fused + i, None, None)]})  # same objects again: not counted twice
    assert scr.st.collect is None and len(started) == 1
    hes, liv = started[0]
    assert len(hes) == S.N_HESAI * 500 and len(liv) == S.N_LIVOX * 500
    assert np.allclose(liv[:500], raw, atol=1e-6)  # the fused points were mapped back to the raw Livox frame
    win.tap.source = 1  # Hesai only: refuses, with a reason
    scr.run_btn.click()
    assert scr.st.collect is None and 'Both lidars' in scr.status.text()
    win.close()


def test_segment_read_and_run_on_a_session(qapp, xdg, mini_session):
    ix = Index(mini_session)
    hes, liv = S.read_segment(ix, ix.t0)
    assert hes.shape[1] == liv.shape[1] == 3 and len(hes) > 1000 and len(liv) > 1000
    with pytest.raises(ValueError, match='frames in this segment'):
        S.read_segment(ix, ix.t1 + 10**10)
    win, scr = build(qapp, xdg)
    win.replay_player.open(str(mini_session))
    wait_until(lambda: scr.ix is not None)
    assert scr.st.seg == scr.ix.t0 and scr.timeline.span == (scr.ix.t0, scr.ix.t0 + S.SEG_NS)
    scr.pick(scr.ix.t1 + 10**12)  # clipped into the recording
    assert scr.ix.t0 <= scr.st.seg <= scr.ix.t1
    scr.pick(scr.ix.t0)
    scr.run_btn.click()
    assert scr.run_btn.text().strip() == 'Cancel'
    scr.run_btn.click()  # cancel
    assert not scr.busy() and scr.status.text() == 'Cancelled'
    win.close()


def test_history_marks_the_active_entry_and_imports_say_so(qapp, xdg, tmp_path, monkeypatch):
    from lynx_studio import calibration
    src = tmp_path / 'extrinsic.json'
    src.write_text(json.dumps(dict(x=0, y=0, z=0.1, roll=0, pitch=0, yaw=1.0, fitness_10cm=0.48)))
    monkeypatch.setattr(calibration, 'HESAI_LIVOX', src)
    imported = calibration.load_latest()
    assert imported['metrics']['source'] == 'imported'
    time.sleep(0.01)
    newer = calibration.save_new(dict(x=0, y=0, z=0.2, roll=0, pitch=0, yaw=1.1), {'source': 'live', 'fitness_10cm': 0.6})
    (xdg / 'lynx-studio' / 'calibration.json').write_text(json.dumps(imported))  # the imported one is the active content again
    win, scr = build(qapp, xdg)
    rows = [scr.hist.itemAt(i).widget().value.text() for i in range(scr.hist.count())]
    assert sorted(rows) == ['60% match', 'Imported, in use']
    said = ' '.join(l.text() for l in scr.findChildren(QLabel))
    assert 'imported from hesai' in said
    win.close()


def test_save_failure_is_shown_and_active_file_is_written_first(qapp, xdg, monkeypatch):
    from lynx_studio import calibration
    win, scr = build(qapp, xdg)
    cand = dict(x=0.0, y=0.0, z=0.0, roll=0.0, pitch=0.0, yaw=0.0)
    scr.st.run, scr.st.tree = fake_run(cand)
    scr.st.cand = dict(cand)
    scr.refresh()
    real = calibration._write
    def fail_history(path, obj):
        if path.parent.name == 'calibrations':
            raise OSError('disk full')
        real(path, obj)
    monkeypatch.setattr(calibration, '_write', fail_history)
    scr.accept_b.click()
    assert 'disk full' in scr.status.text() and scr.st.run is not None  # retryable
    assert json.loads((xdg / 'lynx-studio' / 'calibration.json').read_text())['z'] == 0.0  # written before the history
    win.close()


def test_close_cancels_the_worker_and_rebuild_clears_reading(qapp, xdg, hesai_frame):
    win, scr = build(qapp, xdg)
    scr.st.reading = True
    win.build('White')
    assert win.findChildren(S.CalibScreen)[0].st.reading is False
    scr = win.findChildren(S.CalibScreen)[0]
    scr.start(hesai_frame, hesai_frame)
    job = scr.st.job
    win.close()
    assert job.finished and not job.p.is_alive()


# ---------------------------------------------------------------- the LIDARS page: what it says, and when it saves
CAND = dict(x=0.0, y=0.0, z=0.0, roll=0.0, pitch=0.0, yaw=0.0)


def result(scr, fit, was, agree=5, starts=5):
    """A stored run in which exactly `fit` of the Livox points match (the rest are 100 m away) and the calibration in
    use matched `was` (None: there was none)."""
    from scipy.spatial import cKDTree
    hes = np.random.default_rng(0).random((1000, 3)) * 20
    liv = hes.copy()
    liv[round(fit * len(liv)):] += 100.0
    scr.st.run = {'hesai': hes, 'livox': liv, 'agree': agree, 'starts': starts, 'seconds': 3.0, 'from_init': 'yaw0',
                  'current_fitness': was, **CAND}
    scr.st.tree, scr.st.cand, scr.st.tuned = cKDTree(hes), dict(CAND), False
    scr.st.cur = None if was is None else dict(CAND)
    scr.refresh(new_values=True)


def saved_file(xdg):
    p = xdg / 'lynx-studio' / 'calibration.json'
    return p.read_text() if p.exists() else None


def test_the_headline_cut_offs():
    assert S.SAME_BAND == 0.02
    assert S.verdict(None, 0.05) == 'first'
    assert S.verdict(0.16, 0.61) == 'better' and S.verdict(0.59, 0.61) == 'better'
    assert S.verdict(0.60, 0.614) == 'same' and S.verdict(0.60, 0.586) == 'same' and S.verdict(0.6, 0.6) == 'same'
    assert S.verdict(0.60, 0.619) == 'better' and S.verdict(0.60, 0.581) == 'worse'  # shown as 62% and 58%
    assert S.verdict(0.596, 0.614) == 'same' and S.verdict(0.6, 0.619, 1) == 'same'  # 60 to 61; 60.0 to 61.9
    assert S.verdict(0.60, 0.58) == 'worse' and S.verdict(0.61, 0.16) == 'worse'


@pytest.mark.parametrize('was, fit, title, state, match, row', [
    (0.16, 0.61, 'The lidars line up better', 'none', '16% to 61%', 'ok'),
    (0.60, 0.61, 'About the same as before', 'none', '60% to 61%', 'info'),
    (0.61, 0.16, 'This one lines up worse', 'warn', '61% to 16%', 'warn'),
    (None, 0.61, 'First alignment', 'none', '61%', 'info'),
])
def test_the_result_is_told_as_the_numbers_say(qapp, xdg, was, fit, title, state, match, row):
    win, scr = build(qapp, xdg)
    result(scr, fit, was)
    assert scr.head.title_l.text() == title and scr.head.state == state
    assert scr.rows['match'].value_l.text() == match and scr.rows['match'].state == row
    assert scr.rows['gap'].value_l.text() == '0.0\u00a0cm' and scr.rows['gap'].state == 'info'  # no pass limit exists
    assert scr.rows['agree'].value_l.text() == '5 of 5' and scr.rows['agree'].state == 'ok'
    assert scr.accept_b.isEnabled() and scr.reject_b.isEnabled()  # wording, never a gate
    assert scr.accept_b.text() == 'Use the new one'
    assert scr.reject_b.text() == ('Discard it' if was is None else 'Keep the old one')
    # the filled button is the old one when the new one is worse
    assert filled(scr.accept_b, scr.reject_b) == ['Keep the old one' if state == 'warn' else 'Use the new one']
    assert scr.run_btn.text() == 'Run again' and scr.run_btn.objectName() == 'quiet'
    assert scr.actions.title.full == 'Use the new alignment?' and scr.actions.sub.full == 'Nothing changes until you accept.'
    assert saved_file(xdg) is None  # nothing saved without the click
    scr.reject_b.click()
    assert saved_file(xdg) is None and scr.st.run is None and not scr.accept_b.isEnabled()
    assert not scr.reject_b.isEnabled()
    win.close()


def test_attempts_that_disagree_are_said(qapp, xdg):
    win, scr = build(qapp, xdg)
    result(scr, 0.61, 0.16, agree=2)
    assert scr.head.state == 'warn' and 'Only 2 of 5 repeat attempts agree' in scr.head.sub_l.text()
    assert scr.rows['agree'].state == 'warn' and scr.rows['agree'].value_l.text() == '2 of 5'
    result(scr, 0.61, 0.16, agree=1, starts=1)  # one attempt proves no agreement
    assert scr.rows['agree'].state == 'info'
    win.close()


def test_a_new_result_replaces_what_a_focused_box_shows(qapp, xdg):
    win, scr = build(qapp, xdg)
    win.show()
    result(scr, 0.61, 0.16)
    scr.tune_b.setChecked(True)
    assert scr.exact.button.isChecked()
    scr.spins['x'].setFocus()
    scr.spins['x'].setValue(1.5)
    assert scr.st.cand['x'] == 1.5 and 'adjusted by hand' in scr.head.sub_l.text().lower()
    result(scr, 0.61, 0.16)
    assert scr.spins['x'].value() == 0.0  # not the old adjustment over a new candidate
    win.close()


def test_without_open3d_the_run_is_off_with_its_reason(qapp, xdg, mini_session, monkeypatch):
    monkeypatch.setattr(S, 'open3d_missing', lambda: True)
    win, scr = build(qapp, xdg)
    win.replay_player.open(str(mini_session))
    wait_until(lambda: scr.ix is not None)
    reason = "The calibration part (open3d) isn't installed on this computer."
    assert not scr.run_btn.isEnabled() and scr.actions.sub.full == reason and scr.missing.text_l.text() == reason
    scr.run()  # the screenshot run of __main__ calls it directly
    assert not scr.busy() and scr.status.text() == reason
    assert scr.timeline.span and scr.way.button.isHidden()  # the rest of the page works; nothing to go and fix
    scr.set_mode(1)
    assert scr.pages.currentIndex() == 1
    win.close()


def test_what_a_run_needs_is_said_before_start_with_the_way_there(qapp, xdg, monkeypatch):
    win, scr = build(qapp, xdg)
    assert not scr.run_btn.isEnabled() and scr.actions.sub.full == 'No recording is open. Open one in Review.'
    assert scr.way.button.text() == 'Go to Review' and not scr.way.button.isHidden()
    scr.way.button.click()
    assert win.stack.currentIndex() == 1
    win.go(2)
    scr.set_source(S.LIVE)
    assert not scr.run_btn.isEnabled() and "sensors aren't running" in scr.actions.sub.full
    assert scr.way.button.text() == 'Go to Record'
    sensors(monkeypatch, win)
    scr.poll()  # noticed without a click
    assert scr.run_btn.isEnabled() and scr.way.button.isHidden() and scr.missing.isHidden()
    assert scr.actions.sub.full == 'Hold the rig still for about 5 seconds, then start.'
    win.tap.source = 1
    scr.poll()
    assert not scr.run_btn.isEnabled() and 'Both lidars' in scr.actions.sub.full
    win.close()


def test_a_run_and_its_adjustments_survive_leaving_and_a_theme_change(qapp, xdg):
    win, scr = build(qapp, xdg)
    result(scr, 0.61, 0.16)
    scr.tune_b.setChecked(True)
    scr.spins['z'].setValue(0.25)
    cand = dict(scr.st.cand)
    win.go(0)
    win.go(2)
    win.build('White')
    scr = win.stack.widget(2)
    assert scr.st.cand == cand and scr.st.tuned and scr.accept_b.isEnabled()
    assert scr.spins['z'].value() == 0.25 and scr.exact.button.isChecked() and saved_file(xdg) is None
    win.close()


def test_the_step_tile_says_a_result_is_waiting(qapp, xdg):
    from lynx_studio import progress
    assert progress.calibrate(None, 0, True) == ('todo', 'New result to check')
    assert progress.calibrate({'x': 0}, 0, True) == ('todo', 'New result to check')
    win, scr = build(qapp, xdg)
    result(scr, 0.61, 0.16)
    win.refresh_steps()
    assert win.steps.tiles[2].sub == 'New result to check'
    scr.reject_b.click()
    assert win.steps.tiles[2].sub == 'Not done'
    result(scr, 0.61, None)
    scr.accept_b.click()
    assert win.steps.tiles[2].sub == 'Done today' and win.steps.tiles[2].state == 'done'
    win.close()


def test_a_result_cannot_be_used_while_a_new_run_replaces_it(qapp, xdg):
    win, scr = build(qapp, xdg)
    result(scr, 0.61, 0.16)
    scr.st.collect = {'hes': [], 'liv': [], 't': time.monotonic()}  # "Run again" from the live view
    scr.refresh()
    assert not scr.accept_b.isEnabled() and not scr.reject_b.isEnabled() and scr.run_btn.text() == 'Cancel'
    scr.accept_b.click()
    assert saved_file(xdg) is None
    scr.run_btn.click()
    assert scr.accept_b.isEnabled() and scr.reject_b.isEnabled()
    win.close()


def test_a_failed_save_keeps_the_result_and_says_so_in_the_bar(qapp, xdg, monkeypatch):
    from lynx_studio import calibration
    win, scr = build(qapp, xdg)
    result(scr, 0.61, None)

    def fail(*a):
        raise OSError('disk full')
    monkeypatch.setattr(calibration, '_write', fail)
    scr.accept_b.click()
    assert scr.st.run is not None and scr.accept_b.isEnabled() and saved_file(xdg) is None
    assert 'disk full' in scr.actions.sub.full
    win.close()


# ---------------------------------------------------------------- fix round 1
def filled(*buttons):
    return [b.text() for b in buttons if b.objectName() == 'primary' and not b.isHidden()]


@pytest.mark.parametrize('was, fit, agree, main', [
    (0.16, 0.61, 5, 'Use the new one'), (0.60, 0.61, 5, 'Use the new one'), (None, 0.61, 5, 'Use the new one'),
    (0.61, 0.16, 5, 'Keep the old one'), (0.16, 0.61, 2, 'Keep the old one'), (0.60, 0.60, 4, 'Keep the old one')])
def test_the_filled_button_follows_the_result(qapp, xdg, was, fit, agree, main):
    win, scr = build(qapp, xdg)
    result(scr, fit, was, agree=agree)
    assert filled(scr.run_btn, scr.reject_b, scr.accept_b) == [main]
    assert scr.accept_b.isEnabled() and scr.reject_b.isEnabled()
    for w in (win, scr.accept_b):
        QTest.keyClick(w, Qt.Key_Return)
    assert saved_file(xdg) is None
    win.close()


def test_reading_the_exact_figures_does_not_start_adjusting(qapp, xdg):
    win, scr = build(qapp, xdg)
    win.show()
    result(scr, 0.61, 0.16)
    scr.exact.button.click()
    qapp.processEvents()
    x = scr.spins['x']
    assert not scr.tune_b.isChecked() and not x.isVisible() and qapp.focusWidget() is not x
    scr.tune_b.click()
    qapp.processEvents()
    assert x.isVisible() and qapp.focusWidget() is x
    scr.tune_b.setFocus()
    ev = QWheelEvent(QPointF(5, 5), QPointF(x.mapToGlobal(QPoint(5, 5))), QPoint(), QPoint(0, 120), Qt.NoButton,
                     Qt.NoModifier, Qt.NoScrollPhase, False)
    qapp.sendEvent(x, ev)
    assert x.value() == 0.0 and not scr.st.tuned
    scr.tune_b.click()
    assert not x.isVisible() and scr.exact.button.isChecked()  # the figures stay to be read
    win.close()


def test_a_save_that_reached_the_file_but_not_the_list_is_told_truly(qapp, xdg, monkeypatch):
    from lynx_studio import calibration
    win, scr = build(qapp, xdg)
    result(scr, 0.61, 0.16)
    real = calibration._write

    def no_history(path, obj):
        if path.parent.name == 'calibrations':
            raise OSError('disk full')
        real(path, obj)
    monkeypatch.setattr(calibration, '_write', no_history)
    scr.accept_b.click()
    assert saved_file(xdg) and win.tap.extrinsic == calibration.load_latest()
    assert scr.actions.title.full == 'In use now' and "couldn't be added to Earlier calibrations" in scr.actions.sub.full
    assert 'disk full' in scr.status.text() and scr.reject_b.text() == 'Done' and scr.accept_b.text() == 'Try again'
    assert scr.now.title.text() == 'Before' and win.calib_state.run is not None
    monkeypatch.setattr(calibration, '_write', real)
    scr.accept_b.click()
    assert scr.st.run is None and len(calibration.history()) == 1 and scr.now.title.text() == 'Now'
    win.close()


def test_a_change_by_hand_after_a_half_saved_accept_is_not_called_in_use(qapp, xdg, monkeypatch):
    from lynx_studio import calibration
    win, scr = build(qapp, xdg)
    result(scr, 0.61, 0.16)
    real = calibration._write

    def no_history(path, obj):
        if path.parent.name == 'calibrations':
            raise OSError('disk full')
        real(path, obj)
    monkeypatch.setattr(calibration, '_write', no_history)
    scr.accept_b.click()
    scr.spins['yaw'].setValue(scr.spins['yaw'].value() + 1)
    for said in (scr.status.text(), scr.actions.sub.full):
        assert 'Nothing of this change is in use yet' in said and 'Earlier calibrations' not in said
    assert scr.actions.title.full == 'Use the new alignment?' and not scr.status.isHidden()
    first = saved_file(xdg)
    scr.reject_b.click()  # keep the old one: that is the first save, which is in use
    said = scr.status.text()
    assert 'Nothing was saved' not in said and 'unchanged' not in said
    assert 'change by hand was dropped' in said and 'saved before it is in use' in said
    assert 'not listed in Earlier calibrations' in said
    assert saved_file(xdg) == first and scr.st.run is None and win.tap.extrinsic == calibration.load_latest()
    result(scr, 0.61, 0.16)  # a later result, discarded, is again just that
    scr.st.half = False  # what the run that brings one does
    scr.reject_b.click()
    assert scr.status.text() == 'Nothing was saved. The calibration in use is unchanged.'
    win.close()


def test_the_saved_source_is_the_run_s_not_the_moment_of_accepting(qapp, xdg, monkeypatch):
    from lynx_studio import calibration
    win, scr = build(qapp, xdg)

    class Job:
        def __init__(self, *a, **k):
            self.finished = False

        def poll(self):
            self.finished = True
            hes = np.random.default_rng(0).random((100, 3))
            return [('done', {'hesai': hes, 'livox': hes, 'agree': 5, 'starts': 5, 'seconds': 1.0, 'from_init': 'yaw0',
                              'current_fitness': None, **CAND})]

        def cancel(self):
            pass
    monkeypatch.setattr(S.engine, 'Job', Job)
    sensors(monkeypatch, win)
    scr.set_source(S.LIVE)
    scr.run_btn.click()
    scr.st.collect = None
    scr.start(np.zeros((3, 3)), np.zeros((3, 3)))
    scr.poll()
    scr.set_source(S.REPLAY)
    scr.accept_b.click()
    assert calibration.load_latest()['metrics']['source'] == 'live'
    win.close()


def test_a_theme_change_during_a_segment_read_keeps_the_run(qapp, xdg, mini_session, monkeypatch):
    import threading
    gate, real = threading.Event(), S.read_segment

    def slow(ix, t0):
        gate.wait(20)
        return real(ix, t0)
    monkeypatch.setattr(S, 'read_segment', slow)
    started = []
    monkeypatch.setattr(S.CalibScreen, 'start', lambda self, h, l: started.append(self))
    win, scr = build(qapp, xdg)
    win.replay_player.open(str(mini_session))
    wait_until(lambda: scr.ix is not None)
    scr.run_btn.click()
    assert scr.st.reading
    threading.Timer(0.5, gate.set).start()
    win.build('White')
    new = win.findChildren(S.CalibScreen)[-1]
    wait_until(lambda: started)
    assert started == [new] and not new.st.reading
    win.close()


def test_a_double_click_on_use_the_new_one_starts_no_run(qapp, xdg, monkeypatch, double_click):
    win, scr = build(qapp, xdg)
    win.resize(1280, 800)
    win.show()
    sensors(monkeypatch, win)
    scr.set_source(S.LIVE)
    result(scr, 0.61, 0.16)
    under = double_click(win, scr.accept_b)
    assert saved_file(xdg) and under is scr.run_btn and scr.run_btn.text() == 'Start calibration'
    assert not scr.busy()
    QTest.mouseClick(scr.run_btn, Qt.LeftButton)  # a click of its own does what it says
    assert scr.busy()
    win.close()
