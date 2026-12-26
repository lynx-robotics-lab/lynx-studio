"""The UI rules of docs/ui-guide.md that a machine can check: contrast of the theme tokens, no colour outside the theme
tables, only the sizes and corners in use, named icon buttons and fields, no ALL-CAPS words, no dashes or dots as
punctuation, one filled main button, and the guide's colour table. Each failure says what to do."""
import ast
import re
from pathlib import Path

import pytest
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractButton, QAbstractSpinBox, QComboBox, QLabel, QLineEdit, QListWidget,
                               QPushButton, QSlider, QTreeWidget, QWidget)

from lynx_studio import theme
from lynx_studio.calib.board_dialog import BoardDialog
from lynx_studio.devices.screen import IpDialog, ZedDialog
from lynx_studio.main_window import MainWindow
from lynx_studio.replay import library
from lynx_studio.replay import screen as review
from lynx_studio.settings import Settings
from test_calib import result
from test_live import live_view

APP = Path(__file__).resolve().parents[1]
PACKAGE = APP / 'lynx_studio'
SOURCES = sorted(PACKAGE.rglob('*.py'))
COLOUR_TABLES = {'theme.py', 'brand.py', 'pointstyle.py'}  # where hex colours belong
PRINTED = PACKAGE / 'calib' / 'board.py'  # the ChArUco board and its caption, on paper: black, and measured in mm
CAPS_ALLOWED = {'HESAI', 'LIVOX', 'DGNSS', 'AHRS', 'JSON'}  # sensor brands and abbreviations
ZED_MODES = {'PERFORMANCE', 'QUALITY', 'ULTRA', 'NEURAL_LIGHT', 'NEURAL', 'NEURAL_PLUS', 'NEURAL LIGHT', 'NEURAL PLUS'}
SYNC_CODES = {'PTP LOCKED', 'SYNC UNKNOWN', 'UNSYNCED', 'SYNCED', 'UNKNOWN'}
CODES = {  # strings the app reads, compares or turns into words, never shown as written
    'devices/screen.py': {'SINGLE', 'PSRDIFF', 'MODEL.'}, 'live/screen.py': SYNC_CODES, 'sync/screen.py': SYNC_CODES,
    'replay/camera.py': {'ULTRA', '<QQIHH', 'PYTHONPATH'}, 'zed/capture.py': {'<QQIHH'}, 'zed/depth.py': ZED_MODES,
    'replay/library.py': set(library.WORDS), 'replay/screen.py': set(review.CLOCKS) | {'UNFINISHED'},
    'replay/player.py': set(review.CLOCKS), 'system/helper.py': {'MASTER', 'SLAVE'},
    'system_checks.py': {'MASTER', 'SLAVE', 'LOOPBACK'}, 'design/window.py': {'DESIGN'},  # its screenshot hook's print
    'live/quality.py': {'GOOD'},
}
CAPS = re.compile(r'(?<![A-Za-z0-9_])[A-Z]{4,}(?![A-Za-z0-9_])')
HEX = re.compile(r'#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?![0-9A-Za-z_])')
DASH = re.compile('[\u2014\u00b7]| (\u2013|--?) ')  # em dash, middle dot, a spaced dash (1\u20133 m is a range)
RADII = {0, 2, 3, 4, 5, 6, 8, 9, 10, 12, 13, 14, 16}  # docs/ui-guide.md, "Type and shape"
PIXELS = {12, 13, 14, 15, 16, 17, 20, 22, 24, 26, 30, 44, 76}
# painted text in point sizes, file by file: what is there today. Add none: give a label a theme role instead.
POINTS = {'viewport.py': [8, 8, 8, 8, 9, 22, 28, 28], 'orient.py': [8], 'live/camera.py': [9, 9, 10],
          'live/cameras.py': [9], 'live/imu.py': [9], 'replay/imu_strip.py': [9]}


def name_of(path):
    return str(path.relative_to(PACKAGE))


def strings(tree):
    """Every string constant of a parsed source; docstrings are prose, not screen text."""
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and n.body and isinstance(n.body[0], ast.Expr)}
    return [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


def ratio(a, b):
    """WCAG contrast of two '#rrggbb' colours."""
    def light(c):
        v = [int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in v)
        return .2126 * r + .7152 * g + .0722 * b
    hi, lo = sorted((light(a), light(b)), reverse=True)
    return (hi + .05) / (lo + .05)


def caps_words(source, keys=()):
    """(line, word) of every ALL-CAPS word in the strings of `source`, but a string that is one of `keys`."""
    return [(n.lineno, word) for n in strings(ast.parse(source)) if n.value not in keys
            for word in CAPS.findall(n.value) if word not in CAPS_ALLOWED]


def dashes(source, keys=()):
    """(line, text) of every string of `source` with a dash or a middle dot as punctuation."""
    return [(n.lineno, n.value) for n in strings(ast.parse(source)) if n.value not in keys and DASH.search(n.value)]


CSS_COLOUR = re.compile(r'\brgba?\(\s*\d')  # spelled out; one put together from theme values has no digit there
NAMED = set(QColor.colorNames())
QT_COLOURS = {'white', 'black', 'red', 'darkRed', 'green', 'darkGreen', 'blue', 'darkBlue', 'cyan', 'darkCyan', 'magenta',
              'darkMagenta', 'yellow', 'darkYellow', 'gray', 'darkGray', 'lightGray'}


def fixed_colours(source):
    """(line, what) of every colour a source spells out: hex, QColor(r, g, b), a colour's name, Qt.red."""
    tree = ast.parse(source)
    out = [(n.lineno, m) for n in strings(tree) for m in HEX.findall(n.value) + CSS_COLOUR.findall(n.value)]
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and ast.unparse(n.func.value) == 'QColor'
                and n.func.attr.startswith('from') and any(isinstance(a, ast.Constant) for a in n.args)):
            out.append((n.lineno, ast.unparse(n)))  # fromRgb, fromString, fromHsv, ...
        elif isinstance(n, ast.Call) and getattr(n.func, 'id', getattr(n.func, 'attr', '')) == 'QColor' and n.args:
            a = n.args[0]
            if isinstance(a, ast.Constant) and (isinstance(a.value, int) or str(a.value).lower() in NAMED - {'transparent'}):
                out.append((n.lineno, ast.unparse(n)))
        elif isinstance(n, ast.Attribute) and n.attr in QT_COLOURS and ast.unparse(n.value) in ('Qt', 'Qt.GlobalColor'):
            out.append((n.lineno, ast.unparse(n)))
    return out


def number(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) else None


TEXT_SIZE = re.compile(r'(?:font-size|font):[^;{}\'"]*?(?<![\d.])([\d.]+)(px|pt)')
CORNER = re.compile(r'border(?:-[a-z]+)*-radius:([^;{}\'"]*)')


def css_shapes(css):
    """(text sizes as (n, unit), corner radii) spelled out in a stylesheet."""
    return ([(float(n), unit) for n, unit in TEXT_SIZE.findall(css)],
            [float(n) for value in CORNER.findall(css) for n in re.findall(r'([\d.]+)p[xt]', value)])


def shapes(source):
    """What `source` spells out of type and shape: (pixel sizes, corner radii, point sizes), each [(line, n)]."""
    tree, pixels, radii, points = ast.parse(source), [], [], []
    for n in strings(tree):
        sizes, corners = css_shapes(n.value)
        pixels += [(n.lineno, x if unit == 'px' else f'{x:g}pt') for x, unit in sizes]  # a size in pt is never one of them
        radii += [(n.lineno, x) for x in corners]
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f, args = getattr(n.func, 'id', getattr(n.func, 'attr', '')), [number(a) for a in n.args]
        if f in ('_font', 'setPixelSize') and args and args[0] is not None:
            pixels.append((n.lineno, args[0]))
        elif f == 'mono' and args and args[0] is not None:
            points.append((n.lineno, args[0]))
        elif f == 'QFont' and len(args) > 1 and args[1] is not None:
            points.append((n.lineno, args[1]))
        elif f in ('drawRoundedRect', 'addRoundedRect') and len(args) > 1 and args[-1] is not None:
            radii.append((n.lineno, args[-1]))
    return pixels, radii, points


# ---------------------------------------------------------------- the sources
def test_the_rules_catch_what_they_say_they_do():
    assert [w for _, w in caps_words("b = btn('CLEAR')\nx = 'NO SYNC'\n", {'NO SYNC'})] == ['CLEAR']
    assert len(dashes("a = 'x \\u2014 y'\nb = 'x - y'\nc = 'x \\u00b7 y'\nd = 'sign-in -1'\n")) == 3
    found = fixed_colours("QColor(1, 2, 3)\nQColor('red')\nQt.white\nQColor(T['fg'])\nQColor(*rgb)\ns = 'color: #fff'\n")
    assert sorted(line for line, _ in found) == [1, 2, 3, 6]
    found = fixed_colours("a = 'x: rgb(1, 2, 3)'\nb = 'x: rgba(0, 0, 0, 150)'\nQColor.fromRgb(1, 2, 3)\n"
                          "QColor.fromString('red')\nQColor.fromRgb(*rgb)\nc = f'rgba({shade},215)'\n")
    assert sorted(line for line, _ in found) == [1, 2, 3, 4]
    pixels, radii, points = shapes("s = 'font-size: 19px; border-radius: 7px'\nQFont(SANS, 11)\np.drawRoundedRect(r, 7, 7)\n")
    assert [n for _, n in pixels] == [19] and [n for _, n in radii] == [7, 7] and [n for _, n in points] == [11]
    pixels, radii, _ = shapes("s = 'font-size: 11pt; border-radius: 8px 7px 0 0; border-top-left-radius: 18px'\n")
    assert [n for _, n in pixels] == ['11pt'] and [n for _, n in radii] == [8, 7, 18]
    assert not one_too_many(['Start sensors', 'Record'], True)
    for texts, stopped in ((['Start sensors', 'Record'], False), (['Export', 'Record'], True),
                           (['Start sensors', 'Continue to Sync'], True), (['Start sensors', 'Record', 'Done'], True)):
        assert one_too_many(texts, stopped), texts


def test_no_colours_outside_the_theme_tables():
    found = [f'{name_of(p)}:{line}: {what}' for p in SOURCES if p.name not in COLOUR_TABLES and p != PRINTED
             for line, what in fixed_colours(p.read_text())]
    assert not found, 'Take the colour from theme.T by its job:\n' + '\n'.join(found)


def test_only_the_sizes_and_corners_in_use():
    bad, points = [], {}
    for p in SOURCES:
        if p.name == 'brand.py' or p == PRINTED:  # the splash, and the printed board
            continue
        pixels, radii, pts = shapes(p.read_text())
        bad += [f'{name_of(p)}:{line}: {n} text' for line, n in pixels if n not in PIXELS]
        bad += [f'{name_of(p)}:{line}: {n:g} px corner' for line, n in radii if n not in RADII]
        if pts:
            points[name_of(p)] = sorted(n for _, n in pts)
    assert not bad, 'Use a size or corner of docs/ui-guide.md, "Type and shape":\n' + '\n'.join(bad)
    assert points == POINTS, f'Painted text in point sizes changed; use a theme role for new text: {points}'
    sizes, corners = css_shapes(theme.qss(theme.MODES['Black']))
    assert sizes and {n for n, _ in sizes} <= PIXELS and {unit for _, unit in sizes} == {'px'}
    assert corners and set(corners) <= RADII


@pytest.mark.parametrize('mode', list(theme.MODES))
def test_record_button_states_keep_their_words_readable(mode):
    css = theme.qss(theme.MODES[mode])
    for state in ('hover', 'pressed'):
        fill = re.search(r'QPushButton#rec:%s \{ background: (#\w{6}); \}' % state, css)[1]
        assert ratio(theme.MODES[mode]['on_rec'], fill) >= 4.5, f'{mode}, {state}: {fill}'


@pytest.mark.parametrize('mode', list(theme.MODES))
def test_theme_contrast(mode):
    t = theme.MODES[mode]
    grounds = ('void', 'chrome', 'raised')
    pairs = [(ink, ground, 4.5, 'text') for ink in ('fg', 'fg2', 'fg3', 'ok', 'warn', 'bad') for ground in grounds]
    pairs += [(line, ground, 3.0, 'a control border or focus ring') for line in ('edge', 'acc_line')
              for ground in ('void', 'chrome')]
    pairs += [('on_acc', 'acc_fill', 4.5, 'the main button'), ('on_rec', 'rec_fill', 4.5, 'the record button')]
    low = [f"{mode}: '{a}' on '{b}' is {ratio(t[a], t[b]):.2f}:1, {use} needs {need}:1"
           for a, b, need, use in pairs if ratio(t[a], t[b]) < need]
    assert not low, 'Change the token in theme.py MODES (and in the other app):\n' + '\n'.join(low)


def test_no_all_caps_words_in_the_sources():
    found = [f'{name_of(p)}:{line}: {word}' for p in SOURCES
             for line, word in caps_words(p.read_text(), CODES.get(name_of(p), ()))]
    assert not found, 'Write it in sentence case (brand names go in CAPS_ALLOWED):\n' + '\n'.join(found)


def test_no_dashes_or_dots_as_punctuation_in_the_sources():
    found = [f'{name_of(p)}:{line}: {text!r}' for p in SOURCES if p.name != 'theme.py' and p != PRINTED  # qss comments
             for line, text in dashes(p.read_text(), CODES.get(name_of(p), ()))]
    assert not found, 'Write two sentences, a comma or a colon:\n' + '\n'.join(found)


def test_the_guide_s_colour_table_is_the_theme():
    guide = (APP.parent / 'docs' / 'ui-guide.md').read_text()
    rows = re.findall(r'^\| `(\w+)`(?: \+ `(\w+)`)?(?:, `(\w+)`)? \| (#\w{6})(?: \+ (#\w{6}))? \| (#\w{6})(?: \+ (#\w{6}))? \|',
                      guide, re.M)
    seen = {}
    for a, plus, also, black, black2, white, white2 in rows:
        for key, b, w in ((a, black, white), (plus, black2, white2), (also, black, white)):
            if key:
                seen[key] = b, w
    want = {k: (theme.MODES['Black'][k], theme.MODES['White'][k]) for k, v in theme.MODES['Black'].items()
            if isinstance(v, str)}
    assert seen == want, 'Make the table under "Colour" say what theme.MODES says'


# ---------------------------------------------------------------- the real screens
CAMERA = {'serial': 32957407, 'resolution': 'HD2K', 'fps': 15, 'enabled': True}


@pytest.fixture(params=list(theme.MODES))
def screens(qapp, xdg, mini_session, monkeypatch, request):
    """(window, states): `states()` walks the five steps and their states, yielding (name, widgets to check) with each
    one on show."""
    s = Settings()
    s.recordings_root = str(mini_session.parent)
    s.cameras = [CAMERA]
    s.streams = ['hesai', 'livox_points', 'livox_imu']
    w = MainWindow(s)
    w.build(request.param)
    w.resize(1600, 1000)
    w.show()

    def pump():
        for _ in range(3):
            qapp.processEvents()

    def rig(view):
        monkeypatch.setattr(w.rigd, 'view', lambda: view)
        w.rigd.changed.emit(view)

    def states():
        for name, i in (('connect', 4), ('sync', 3), ('calibrate', 2), ('record', 0), ('review', 1)):
            w.go(i)
            pump()
            yield f'{name}, no sensors', [w]
        monkeypatch.setattr(w, 'ptp_down', lambda: False)
        for name, view in (('running', live_view()), ('not in sync', live_view(synced=False)),
                           ('recording', live_view('record')), ('failed', live_view(state='failed', message='No data'))):
            rig(view)
            for i in (0, 4, 3):
                w.go(i)
                pump()
                yield f'{name}, step {i}', [w]
        record = w.stack.widget(0)
        rig(live_view())
        w.go(0)
        record.options_btn.click()
        record.view.show_panel()
        pump()
        yield 'record options', [w]
        w.go(1)
        w.replay_player.open(mini_session)
        end = 500
        while (w.replay_player.busy or w.replay_player.shown is None) and end:
            w.replay_player.pool.waitForDone(20)
            qapp.processEvents()
            end -= 1
        yield 'review, a recording open', [w]
        calib = w.stack.widget(2)
        w.go(2)
        for name, fit, was, agree in (('better', .9, .5, 5), ('worse', .5, .9, 5), ('first', .9, None, 5),
                                      ('attempts disagree', .9, .5, 2)):
            result(calib, fit, was, agree=agree)
            pump()
            yield f'calibrate, {name}', [w]
        calib.st.unlisted = 'the disk is full'  # accepted and in use, but its history entry could not be written
        calib.refresh()
        pump()
        yield 'calibrate, in use but not in the history', [w]
        calib.st.unlisted = None
        for mode in (1, 2):
            calib.set_mode(mode)
            pump()
            yield f'calibrate, camera {mode}', [w]
        for dialog in (IpDialog(w, w.settings, True), ZedDialog(w, CAMERA['serial'], CAMERA), BoardDialog(w, w.settings)):
            dialog.show()
            pump()
            yield type(dialog).__name__, [dialog]
            dialog.close()

    yield w, states
    w.replay_player.play(False)
    w.replay_player.pool.waitForDone()
    w.close()


def where(widget):
    """A widget by the classes and names around it, to find it in the code."""
    path = []
    while widget is not None and len(path) < 4:
        name = widget.objectName()
        path.append(type(widget).__name__ + (f'#{name}' if name else ''))
        widget = widget.parentWidget()
    return ' in '.join(path)


def found_in(roots, kind):
    return [x for root in roots for x in root.findChildren(kind)]


def test_icon_only_buttons_and_fields_have_names(screens):
    _, states = screens
    bare, icons, fields = set(), set(), set()
    for state, roots in states():
        for b in found_in(roots, QAbstractButton):
            labelled = any(label.text() for label in b.findChildren(QLabel))  # a disclosure row draws its words in a label
            if b.text().strip() or labelled or type(b).__name__ == 'QAbstractButton':  # Qt's own table corner
                continue
            if type(b) is QPushButton and b.icon().isNull() and not b.isVisible():
                continue  # hidden and empty: it gets its words when there is something to do
            missing = [what for what, has in (('tooltip', b.toolTip()), ('accessible name', b.accessibleName())) if not has]
            icons.add(b.accessibleName())
            if missing:
                bare.add(f"{state}: {where(b)}: no {' and no '.join(missing)}")
        for kind in (QLineEdit, QComboBox, QAbstractSpinBox, QSlider):
            for x in found_in(roots, kind):
                if isinstance(x.parentWidget(), (QComboBox, QAbstractSpinBox)):
                    continue  # the text field inside a combo or number box goes by its owner's name
                fields.add(x.accessibleName())
                if not x.accessibleName():
                    bare.add(f'{where(x)}: no accessible name')
    assert not bare, 'Give each icon-only button words for hover and screen readers (btn(..., tip=) or ibtn), and each ' \
        'field, combo, number box and slider a name (setAccessibleName):\n' + '\n'.join(sorted(bare))
    assert len(icons) >= 6 and 'Settings' in icons, f'the screens are not all there to be checked: {icons}'
    assert len(fields) >= 12 and {'Recording name', 'Search recordings', 'Point size'} <= fields, fields


def shown_texts(roots):
    """(widget, text) of everything that can be read: labels, buttons, lists, and what hover and screen readers say."""
    for root in roots:
        for x in [root, *root.findChildren(QWidget)]:
            texts = [x.toolTip(), x.accessibleName()]
            if isinstance(x, (QLabel, QAbstractButton)):
                texts.append(x.text())
            if isinstance(x, QLineEdit):
                texts.append(x.placeholderText())
            if isinstance(x, QComboBox):
                texts += [x.itemText(i) for i in range(x.count())]
            if isinstance(x, QListWidget):
                texts += [x.item(i).text() for i in range(x.count())]
            if isinstance(x, QTreeWidget):
                texts += [x.headerItem().text(i) for i in range(x.columnCount())]
            for t in texts:
                if t:
                    yield x, re.sub('<[^>]+>', ' ', t) if '<' in t else t


def test_no_all_caps_words_dashes_or_dots_on_screen(screens):
    """What the sources cannot show: text put together while the app runs."""
    _, states = screens
    bad, seen = set(), set()
    for state, roots in states():
        for x, text in shown_texts(roots):
            seen.add(text)
            if isinstance(x, QLineEdit) and text == x.text():
                continue  # what the operator typed
            if DASH.search(text) or set(CAPS.findall(text)) - CAPS_ALLOWED:
                bad.add(f'{state}: {where(x)}: {text!r}')
    assert not bad, 'Sentence case, and no dash or dot as punctuation:\n' + '\n'.join(sorted(bad))
    assert len(seen) >= 150 and {'Connect', 'Start sensors', 'Use the new one'} <= seen, \
        f'the screens are not all there to be checked: {len(seen)}'


def one_too_many(filled, sensors_stopped_on_record):
    """Whether these filled buttons are more than a screen may show at once. The one pair allowed: Record's "Start
    sensors" beside its red "Record", while the sensors are stopped."""
    return len(filled) > 1 and not (sensors_stopped_on_record and sorted(filled) == ['Record', 'Start sensors'])


def test_at_most_one_filled_main_button_on_a_screen(screens):
    """Primary and red count together. Review's Play is the transport's own filled button, beside the bar's (as
    approved)."""
    w, states = screens
    bad, mains, count = [], set(), 0
    for state, roots in states():
        play = w.stack.widget(1).transport.play
        filled = [b.text().strip() for b in found_in(roots, QPushButton)
                  if b.isVisible() and b is not play and b.objectName() in ('primary', 'rec')]
        mains.update(filled)
        stopped = w.stack.currentIndex() == 0 and w.rigd.view()['state'] not in ('running', 'starting', 'stopping')
        if one_too_many(filled, stopped):
            bad.append(f'{state}: {filled}')
        count += 1
    assert not bad, 'One main action: make the others outlined, quiet or a menu item:\n' + '\n'.join(bad)
    assert count >= 22 and {'Start sensors', 'Record', 'Use the new one', 'Continue to Sync', 'Record another'} <= mains, \
        (count, mains)
