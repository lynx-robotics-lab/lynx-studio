"""The shared "Steps" elements (the same code as Lynx Forge's): step bar, action bar, check rows, segments, note,
disclosure, headline, both modes; the step tiles' lines from what the screens read; the point gradient."""
from datetime import datetime
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QFont, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QListWidget, QVBoxLayout, QWidget

from lynx_studio import elements as E, pointstyle, progress, theme, widgets


@pytest.fixture(autouse=True)
def black(qapp):
    theme.use('Black')
    qapp.setStyleSheet(theme.qss())


def bar():
    b = E.StepBar(['Connect', 'Sync', 'Calibrate', 'Record', 'Review'], [4, 3, 2, 0, 1])
    b.set_step(4, 'done', '2 of 5 sensors live')
    b.set_step(3, 'warn', 'A very long line ' * 20)
    b.set_step(0, 'live', 'Recording')
    return b


def test_step_bar_ids_states_click_and_elision(qapp):
    b = bar()
    b.resize(1248, 50)  # a 1280 window less its margins
    b.show()
    qapp.processEvents()
    assert sorted(b.tiles) == [0, 1, 2, 3, 4] and b.group.exclusive() and b.group.button(4) is b.tiles[4]
    assert b.tiles[4].accessibleName() == 'Connect, 2 of 5 sensors live, done'
    assert b.tiles[3].accessibleName().endswith('needs attention') and b.tiles[2].accessibleName() == 'Calibrate, , not done'
    widths = {t.width() for t in b.tiles.values()}
    assert max(widths) - min(widths) <= 1 and b.minimumSizeHint().width() <= 1232  # equal; a long line widens nothing
    got = []
    b.group.idClicked.connect(got.append)
    QTest.mouseClick(b.tiles[2], Qt.LeftButton)
    QTest.mouseClick(b.tiles[1], Qt.LeftButton)
    assert got == [2, 1] and b.group.checkedId() == 1 and not b.tiles[2].isChecked()
    assert [(t.focusPolicy(), t.height()) for t in b.tiles.values()] == [(Qt.TabFocus, 50)] * 5
    painted = []
    b.tiles[4].update = lambda *a: painted.append(1)
    b.set_step(4, 'done', '2 of 5 sensors live')
    assert not painted  # nothing changed: nothing repainted
    b.set_step(4, 'done', '5 of 5 sensors live')
    assert painted == [1]
    b.close()


def test_action_bar_check_row_segments_note_disclosure_headline(qapp):
    a = E.ActionBar()
    quiet, main = E.btn('Open folder', 'quiet', large=True), E.btn('Continue', 'primary', large=True)
    a.add(quiet, main)
    a.set_text('6th floor s1 ' * 30, 'Selected. Your original files are never changed.')
    a.resize(1280, 56)
    a.show()
    qapp.processEvents()
    assert a.height() == 56 and main.height() == 36 and quiet.x() < main.x() and main.geometry().right() <= 1280 - 15
    assert a.title.text() != a.title.full and a.title.toolTip() == a.title.full  # cut, the whole text in the tooltip
    assert E.btn('Small').sizeHint().height() == 30
    worded, large = E.btn('Add', icon_name='plus'), E.btn('Add', icon_name='plus', large=True)
    assert (worded.iconSize().width(), large.iconSize().width()) == (15 + E.ICON_GAP, 16 + E.ICON_GAP)  # room before words
    only_icon = E.btn('', icon_name='trash', tip='Delete')
    assert only_icon.iconSize().width() == only_icon.iconSize().height()
    assert only_icon.accessibleName() == 'Delete' and not only_icon.icon().isNull()

    r = E.check_row('ok', 'Lost data', 'None')
    r.show()
    assert r.minimumHeight() == 34 and r.accessibleName() == 'Lost data, None, passed' and r.icon.isVisible()
    r.set('warn', '3 gaps', '84 ms at the start')
    assert r.value_l.text() == '3 gaps' and r.sub_l.text() == '84 ms at the start' and 'needs attention' in r.accessibleName()
    r.set('none', '')
    assert not r.icon.isVisible() and r.sub_l.text() == '84 ms at the start'

    got = []
    s = E.segments(['3D', 'Top', 'Side'], 1, got.append, disabled=(2,))
    assert s.group.checkedId() == 1 and not s.group.button(2).isEnabled()
    s.group.button(0).click()
    assert got == [0] and s.group.checkedId() == 0 and s.row.count() == 3

    n = E.note('warn', 'The left camera stopped', 'Check its cable.')
    n.set('bad', 'Failed', 'Try again.')
    assert n.title_l.text() == 'Failed' and n.state == 'bad'

    inner = QLabel('everything')
    d = E.disclosure('All checks', inner)
    d.show()
    assert not inner.isVisible()
    d.button.click()
    assert inner.isVisible()
    d.set_open(False)
    assert not inner.isVisible()

    h = E.HeadLine('ok', 'Good recording', 'All 11 checks passed.')
    h.set('none', '514 m walked')
    assert h.title_l.text() == '514 m walked' and h.sub_l.isHidden() and h.icon.isHidden()
    for w in (a, r, d):
        w.close()


def test_states_move_nothing_and_cut_text_has_a_tooltip(qapp):
    w = QWidget()
    v = QVBoxLayout(w)
    buttons = [E.btn('Compare', kind, large=large) for kind in ('', 'primary', 'rec', 'quiet', 'danger') for large in (False, True)]
    row = E.disclosure('All checks', QLabel('x'))
    seg = E.segments(['3D', 'Top'])
    switch = widgets.ThemeSwitch('Black', lambda m: None)
    for x in (*buttons, row, seg, switch):
        v.addWidget(x)
    w.show()
    w.activateWindow()
    qapp.processEvents()
    all_ = [*buttons, row.button, seg.group.button(1), switch]
    rest = [(b.sizeHint(), b.geometry()) for b in all_]
    for b, at in zip(all_, rest):
        for down in (False, True):
            b.setFocus(Qt.TabFocusReason)
            b.setDown(down)
            qapp.processEvents()
            assert (b.sizeHint(), b.geometry()) == at, (b.text(), down)
        b.setDown(False)
    assert switch.focusPolicy() == Qt.TabFocus
    s = bar()
    s.resize(1248, 50)
    s.show()
    qapp.processEvents()
    s.tiles[3].setToolTip('Ctrl+2')
    assert s.tiles[3].tip() == f'{s.tiles[3].sub}\nCtrl+2' and s.tiles[4].tip() == ''
    assert s.tiles[4].grab().toImage() != (s.tiles[4].setDown(True), s.tiles[4].grab().toImage())[1]  # pressed shows
    tag = QFont.Tag('tnum')
    r, h = E.check_row('ok', 'Frames', '7,178'), E.HeadLine('ok', '62%')
    a = E.ActionBar()
    for lab in (r.value_l, h.title_l, a.sub):
        lab.ensurePolished()
        assert lab.font().featureValue(tag) == 1
    w.close()
    s.close()


@pytest.mark.parametrize('mode', ['Black', 'White'])
def test_both_modes_render(qapp, mode):
    theme.use(mode)
    qapp.setStyleSheet(theme.qss())
    w = QWidget()
    v = QVBoxLayout(w)
    b = bar()
    b.group.button(4).setChecked(True)
    for x in (b, E.check_row('bad', 'Clocks', 'Off'), E.segments(['A', 'B']), E.note('ok', 't', 'x'), E.HeadLine('warn', 'h')):
        v.addWidget(x)
    w.resize(1000, 500)
    img = w.grab().toImage()
    tile = b.group.button(4)
    at = tile.mapTo(w, tile.rect().topLeft())
    r = img.devicePixelRatio()
    assert img.pixelColor(int((at.x() + tile.width() - 20) * r), int((at.y() + 10) * r)).name() == theme.T['acc_fill']


# ---------------------------------------------------------------- the step tiles' lines
NOW = 1_800_000_000.0


def view(state='running', mode='preview', **raw):
    return {'state': state, 'mode': mode, 'raw': {'t': NOW, **raw} if raw else {}}


def lidar(age=0.0, sync='ptp_locked', offset_ns=19_000):
    t = int((NOW - age) * 1e9)
    return {'last_rx_ns': t, 'points_last_rx_ns': t, 'imu_last_rx_ns': t, 'sync': {'state': sync, 'offset_ns': offset_ns}}


CAM = {'serial': 7, 'resolution': 'HD720', 'fps': 30, 'enabled': True}
SETTINGS = SimpleNamespace(streams=['hesai', 'livox_points', 'zed_7_frame'], cameras=[CAM])
GREW = {'stalled': {}}


def test_connect_line():
    c = lambda v, st=SETTINGS: progress.connect(v, GREW, st, NOW)
    assert c(view('idle', None)) == ('todo', 'Sensors stopped') and c(view('failed', None)) == ('warn', 'Sensors failed')
    cam = {'7': {'state': 'running'}}
    both = view(hesai=lidar(), livox=lidar())
    assert c(both) == ('todo', '2 of 3 sensors live')  # the camera is not up yet: no tick while one is missing
    assert c(view(hesai=lidar(), livox=lidar(), zed=cam)) == ('done', '3 of 3 sensors live')
    assert c(view(hesai=lidar(5), livox=lidar(), zed=cam)) == ('warn', '2 of 3 sensors live')  # a silent lidar
    assert c(view(hesai=lidar(), livox=lidar(), zed={'7': {'state': 'failed'}}))[0] == 'warn'  # a camera that was asked for
    assert c(view(hesai=lidar())) == ('todo', '1 of 3 sensors live')
    # only what this rig selects is counted: no SBG, no camera, a Livox recorded without its IMU
    bare = SimpleNamespace(streams=['livox_points'], cameras=[{**CAM, 'enabled': False}])
    points_only = {'points_last_rx_ns': int(NOW * 1e9)}
    assert c(view(livox=points_only, hesai=lidar()), bare) == ('done', '1 of 1 sensor live')


def started(seconds):
    return datetime.fromtimestamp(NOW - seconds).astimezone().isoformat()


def test_connect_warns_about_a_lidar_never_heard_after_the_grace():
    st = SimpleNamespace(streams=['hesai', 'livox_points', 'livox_imu'], cameras=[])
    c = lambda age, **raw: progress.connect(view(started_utc=started(age), **raw), GREW, st, NOW)
    mute = {'last_rx_ns': None, 'sync': {}}
    assert c(2, hesai=mute, livox=lidar()) == ('todo', '1 of 2 sensors live')
    assert c(30, hesai=mute, livox=lidar()) == ('warn', '1 of 2 sensors live')
    assert c(30, livox=lidar())[0] == 'warn'  # rigd does not even report it
    assert c(30, hesai=lidar(), livox={**lidar(), 'imu_last_rx_ns': None})[0] == 'warn'  # its IMU never came
    assert c(30, hesai=lidar(), livox=lidar()) == ('done', '2 of 2 sensors live')


def test_connect_warns_about_a_selected_sbg_that_is_not_connected(monkeypatch):
    monkeypatch.setattr(progress, 'sbg_detected', lambda raw: True)  # its serial port is there
    st = SimpleNamespace(streams=['hesai', 'sbg'], cameras=[])
    c = lambda age, **raw: progress.connect(view(started_utc=started(age), hesai=lidar(), **raw), GREW, st, NOW)
    assert c(2) == ('todo', '1 of 2 sensors live')
    assert c(30) == c(30, sbg={'connected': False}) == ('warn', '1 of 2 sensors live')
    assert c(30, sbg={'connected': True}) == ('done', '2 of 2 sensors live')


def test_connect_leaves_out_an_sbg_this_rig_does_not_have(monkeypatch, tmp_path):
    from lynx_studio.live import rigd_client
    monkeypatch.setattr(rigd_client, 'USB_SERIAL', str(tmp_path))  # no serial port
    st = SimpleNamespace(streams=['hesai', 'sbg'], cameras=[])
    run = view(started_utc=started(30), hesai=lidar(), sbg={'connected': False})
    assert progress.connect(run, GREW, st, NOW) == ('done', '1 of 1 sensor live')  # no port: no warning, not counted
    (tmp_path / 'ttyUSB0').touch()
    assert progress.connect(run, GREW, st, NOW) == ('warn', '1 of 2 sensors live')
    (tmp_path / 'ttyUSB0').unlink()
    # read once in this run, then gone with its port: it warns until rigd starts again
    win = SimpleNamespace()
    up = {**view(started_utc=started(3), hesai=lidar(), sbg={'connected': True}), 'pid': 5}
    lost = {**view(started_utc=started(3), hesai=lidar(), sbg={'connected': False}), 'pid': 5}
    assert progress.sbg_seen(win, up) and progress.sbg_seen(win, lost)
    assert progress.connect(lost, GREW, st, NOW, True) == ('warn', '1 of 2 sensors live')
    assert not progress.sbg_seen(win, {**lost, 'pid': 6})
    # nothing to count: no "0 of 0" with a tick
    bare = SimpleNamespace(streams=['sbg'], cameras=[])
    assert progress.connect(run, GREW, bare, NOW) == ('todo', 'No sensors selected')


def test_sync_line():
    off = {'ptp': {'running': False}}
    locked = view(hesai=lidar(), livox=lidar(sync='ptp_synced'))
    assert progress.sync(locked, None) == ('done', 'Hesai offset 19\u00a0µs')
    assert progress.sync(locked, off) == ('warn', 'Shared clock not running')  # a stopped shared clock wins over locked lidars
    assert progress.sync(view(livox=lidar(sync='ptp_synced')), None) == ('done', 'Clocks synced')  # no offset to show
    assert progress.sync(view(hesai=lidar(sync='unsynced')), None) == ('warn', 'Not synced')
    assert progress.sync(view('idle', None), None) == ('todo', 'Waiting')
    assert progress.sync(view('idle', None), off) == ('warn', 'Shared clock not running')
    old = progress.STALE_PROBE_S + 1
    assert progress.sync(view('idle', None), off, old) == ('warn', 'Not synced')  # an old answer is not the present


def test_calibrate_line():
    at = lambda days: {'utc': datetime.fromtimestamp(NOW - days * 86400).astimezone().isoformat()}
    assert progress.calibrate(None, NOW) == ('todo', 'Not done')
    assert [progress.calibrate(at(d), NOW)[1] for d in (0, 1, 2)] == ['Done today', 'Done yesterday', 'Done 2\u00a0days ago']
    imported = {**at(0), 'metrics': {'file_mtime': at(3)['utc']}}
    assert progress.calibrate(imported, NOW) == ('done', 'Done 3\u00a0days ago')
    assert progress.calibrate({'x': 0}, NOW) == ('done', 'Done')  # no date: none made up


def test_record_line():
    streams = ['hesai', 'livox_points']
    assert progress.record(view(mode='record'), streams) == ('live', 'Recording')
    assert progress.record(view('idle', None), streams) == ('todo', 'Needs sensors')
    assert progress.record(view(hesai=lidar(sync='unsynced')), streams) == ('warn', 'Needs sync')
    assert progress.record(view(hesai=lidar(), livox=lidar(sync='ptp_synced')), streams) == ('todo', 'Ready')
    assert progress.record(view(hesai=lidar()), streams) == ('warn', 'Livox not running')  # selected, and not there
    assert progress.record(view(hesai=lidar(sync='unsynced')), ['sbg']) == ('todo', 'Ready')  # no lidar stream chosen


def test_review_line():
    lib = SimpleNamespace(ready=False, rows=[])
    nothing = SimpleNamespace(ix=None)
    assert progress.review(lib, nothing) == ('todo', 'Looking…')
    lib.ready = True
    assert progress.review(lib, nothing) == ('todo', 'No recordings')
    lib.rows = [{'path': '/r/a', 'name': 'yard'}]
    assert progress.review(lib, nothing) == ('todo', '1 recording')
    assert progress.review(lib, SimpleNamespace(ix=SimpleNamespace(path='/r/a'))) == ('todo', 'yard')
    assert progress.review(lib, SimpleNamespace(ix=SimpleNamespace(path='/else/b'))) == ('todo', 'b')
    assert progress.review(lib, SimpleNamespace(ix=ValueError())) == ('todo', '1 recording')  # a failed open


def test_height_ramp_is_the_default_and_saved_styles_win():
    s = pointstyle.PointStyle.from_dict({})
    assert (s.transformer, s.gradient) == ('height', 'lynx')
    rgb = pointstyle.gradient_rgb(np.array([0.0, 0.5, 1.0]), s)
    assert [theme.to_hex(c) for c in rgb] == ['#2b7a78', '#6cc9b8', '#f6e7b8']
    theme.use('White')
    assert theme.to_hex(pointstyle.gradient_rgb(np.array([1.0]), s)[0]) == '#8a5600'
    theme.use('Black')
    old = pointstyle.PointStyle(transformer='flat', gradient='rainbow')
    assert pointstyle.PointStyle.from_dict(old.to_dict()) == old


def test_axis_range_ignores_stray_points():
    z = np.linspace(0, 3, 2_000_000, dtype=np.float32)
    z[np.random.default_rng(1).choice(len(z), 2000, replace=False)] = 500.0  # a few stray returns
    z[1] = np.nan
    s = pointstyle.PointStyle()
    lo, hi = pointstyle.bounds(s, [z[:1_200_000], z[1_200_000:]])
    assert -0.01 < lo < 0.1 and 2.9 < hi < 3.05
    rgb = pointstyle.colorize(s, np.array([-50.0, lo, hi, 500.0], np.float32), (lo, hi))
    assert (rgb[0] == rgb[1]).all() and (rgb[3] == rgb[2]).all()  # outside clamps to the end colours
    exact = pointstyle.PointStyle(transformer='intensity')
    assert pointstyle.bounds(exact, [np.array([0.0, 7.0, 255.0], np.float32)]) == (0.0, 255.0)
    assert pointstyle.bounds(pointstyle.PointStyle(auto=False), [z]) == (-2.0, 4.0)
    assert pointstyle.bounds(s, [np.empty(0, np.float32)]) == (0.0, 1.0)


def test_a_double_click_acts_once_but_the_frame_steps_take_each(qapp, xdg, double_click):
    from lynx_studio.replay.transport import Transport
    t = Transport()
    t.resize(900, 80)
    t.show()
    did = []
    for name in ('prev', 'next', 'play'):
        getattr(t, name).clicked.connect(lambda _=False, n=name: did.append(n))
    for b in (t.prev, t.next, t.play):
        double_click(b, b)
    assert did == ['prev', 'prev', 'next', 'next', 'play']
    t.close()


def test_a_clickable_row_is_a_button_to_screen_readers(qapp):
    from PySide6.QtGui import QAccessible
    from lynx_studio.elements import ClickRow
    row, pressed = ClickRow('ok', 'Shared clock'), []
    row.clicked.connect(lambda: pressed.append(1))
    face = QAccessible.queryAccessibleInterface(row)
    assert face.role() == QAccessible.Button and 'Press' in face.actionInterface().actionNames()
    face.actionInterface().doAction('Press')
    assert pressed == [1]


def test_a_swallowed_press_takes_its_release_with_it(qapp, double_click):
    """A list takes a release alone for a click (Lynx Forge found it; the guard is shared)."""
    class Counts(QWidget):
        releases = 0

        def mouseReleaseEvent(self, e):
            self.releases += 1
    w = E.guard(Counts())
    w.resize(200, 100)
    w.show()
    double_click(w, w)
    assert w.releases == 1
    w.close()


# ---------------------------------------------------------------- which clicks the guard swallows (Lynx Forge's test_guard)
def _mouse(qapp, widget, kind, at, pos, where, held=Qt.LeftButton):
    button = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    e = QMouseEvent(kind, pos, where, button, Qt.NoButton if kind == QEvent.MouseButtonRelease else held, Qt.NoModifier)
    e.setTimestamp(at)
    qapp.sendEvent(widget, e)


def _click(qapp, widget, at, where=QPointF(700, 700), pos=QPointF(50, 20)):
    _mouse(qapp, widget, QEvent.MouseButtonPress, at, pos, where)
    _mouse(qapp, widget, QEvent.MouseButtonRelease, at and at + 10, pos, where)


def _counted(qapp, *texts):
    buttons, acted = [E.btn(t) for t in texts], []
    for b in buttons:
        b.clicked.connect(lambda: acted.append(1))
        b.resize(100, 40)
        b.show()
    qapp.processEvents()
    return buttons, acted


def test_a_swallowed_click_does_not_restart_the_time_and_no_time_is_never_swallowed(qapp):
    (b,), acted = _counted(qapp, 'Go')
    gap = qapp.doubleClickInterval() * 3 // 4  # 300 ms of the usual 400
    for n in range(5):
        _click(qapp, b, 5_000_000 + n * gap)
    assert len(acted) == 3  # every other one, not only the first
    for _ in range(3):
        _click(qapp, b, 0)
    assert len(acted) == 6
    b.close()


def test_a_triple_click_over_something_new_acts_once(qapp):
    (first, second), acted = _counted(qapp, 'Go', 'Cancel')
    for w, at in ((first, 3_000_000), (second, 3_000_220), (second, 3_000_440)):  # each within the time of the last
        _click(qapp, w, at)
    assert len(acted) == 1
    first.close()
    second.close()


def test_moving_while_a_swallowed_click_is_held_drags_nothing(qapp):
    rows, b = QListWidget(), E.btn('Go')
    rows.setSelectionMode(QListWidget.ExtendedSelection)
    rows.addItems(['one', 'two', 'three'])
    for w in (rows, b):
        w.resize(200, 100)
        w.show()
    qapp.processEvents()
    E.guard(rows.viewport())
    at_row = [QPointF(rows.visualItemRect(rows.item(k)).center()) for k in range(3)]
    here = QPointF(500, 500)
    _click(qapp, rows.viewport(), 1_000_000, QPointF(1, 1), at_row[0])
    _click(qapp, b, 2_000_000, here, at_row[0])
    _mouse(qapp, rows.viewport(), QEvent.MouseButtonPress, 2_000_100, at_row[1], here)  # swallowed
    _mouse(qapp, rows.viewport(), QEvent.MouseMove, 2_000_110, at_row[2], here + QPointF(8, 8))
    _mouse(qapp, rows.viewport(), QEvent.MouseButtonRelease, 2_000_120, at_row[2], here + QPointF(8, 8))
    assert [i.text() for i in rows.selectedItems()] == ['one']
    rows.close()
    b.close()


class _Kept:
    """Stands in for the settings: `q` keeps what is set."""
    def __init__(self):
        self.q, self.d = self, {}

    def value(self, k, default=None):
        return self.d.get(k, default)

    def setValue(self, k, v):
        self.d[k] = v


def test_a_side_pane_folds_away_and_stays_as_the_user_left_it(qapp):
    from PySide6.QtWidgets import QLabel, QWidget
    kept, screen = _Kept(), QWidget()
    side = E.SidePane(QLabel('Results'), 'the results', kept, 'x')
    side.setParent(screen)
    screen.resize(500, 300)
    side.resize(300, 300)
    screen.show()
    wide = side.sizeHint().width()
    assert side.is_open() and side.pane.isVisible() and side.strip.accessibleName() == 'Hide the results' and not kept.d
    side.strip.click()
    assert not side.pane.isVisible() and side.strip.isVisible() and side.sizeHint().width() == 16 < wide
    assert side.strip.accessibleName() == 'Show the results' and 'F9' in side.strip.toolTip()
    assert not E.SidePane(QLabel('Results'), 'the results', kept, 'x').is_open()  # after a restart or a theme switch
    side.set_open(True)  # the app needs it seen: the user's choice is not overwritten
    assert side.pane.isVisible() and not E.SidePane(QLabel(''), 'the results', kept, 'x').is_open()
    E.fold_side(screen)  # F9
    assert not side.is_open()
    screen.close()
