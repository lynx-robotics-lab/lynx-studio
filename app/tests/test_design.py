"""The Design workspace: its design file and its page (the page itself is checked in a browser, see
lynx_studio/design/web; Qt WebEngine is not started here: it needs a GPU or SwiftShader and a display)."""
import json
import zipfile
from pathlib import Path

from lynx_studio.design import window

WEB = Path(window.__file__).parent / 'web'


def test_lynxrig_round_trip(tmp_path):
    rig = {'format': 'lynxrig', 'version': 1, 'layout': 'stacked',
           'sensors': {'pandar': {'model': 'pandar40p', 'T': [1, 0, 0, 0.975, 0, 1, 0, 0, 0, 0, 1, 2.36, 0, 0, 0, 1]}}}
    p = tmp_path / 'a.lynxrig'
    window.write_rig(p, rig)
    assert zipfile.is_zipfile(p) and zipfile.ZipFile(p).namelist() == ['rig.json']
    assert window.read_rig(p) == rig
    j = tmp_path / 'b.json'  # a plain JSON design (the page's download when it runs outside the app) opens too
    j.write_text(json.dumps(rig))
    assert window.read_rig(j) == rig


def test_page_is_built_and_wired():
    html = (WEB / 'index.html').read_text()
    for f in ('design.js', 'rigdata.js', 'qwebchannel.js'):
        assert f in html
    js = (WEB / 'design.js').read_text()
    assert 'lynxrig' in js and 'rigOpened' in js and 'exportFile' in js  # the bundle has the bridge and file code
    src = WEB / 'src' / 'main.js'
    assert (WEB / 'design.js').stat().st_mtime >= src.stat().st_mtime - 1, 'design.js is older than src/main.js: npm run build'
    assert (WEB / 'rigdata.js').read_text().startswith('window.RIGDATA=')


def test_design_flag_opens_only_the_design_window(monkeypatch):
    from lynx_studio import __main__ as m
    seen = {}
    monkeypatch.setattr(window, 'run', lambda argv, software=False: seen.update(argv=argv, software=software) or 0)
    assert m.main(['--design', '--software', 'x.lynxrig']) == 0
    assert seen == {'argv': ['x.lynxrig'], 'software': True}
