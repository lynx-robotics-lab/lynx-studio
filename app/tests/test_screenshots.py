"""tools/screenshots.py keeps its promises: the recording it is given is only read, one without a calibration is no
error, and its replaying rigd never outlives it."""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'tools' / 'screenshots.py'
pytestmark = pytest.mark.skipif(not os.environ.get('DISPLAY'), reason='the script draws the window: run under xvfb')


@pytest.fixture
def tmpdir_of_the_script():
    path = Path(tempfile.mkdtemp(prefix='shots-test-'))  # short: rigd's socket path lives under it
    yield path
    for pid in rigds(path):
        os.kill(pid, signal.SIGKILL)
    shutil.rmtree(path, ignore_errors=True)


def rigds(tmp):
    """The pids of the rigd processes a script whose TMPDIR is `tmp` started (their arguments name files in it)."""
    found = []
    for proc in Path('/proc').glob('[0-9]*'):
        try:
            args = (proc / 'cmdline').read_bytes().split(b'\0')
        except OSError:
            continue
        if b'--replay-pcap' in args and any(str(tmp).encode() in a for a in args):
            found.append(int(proc.name))
    return found


def start(tmp, out, recording, *args):
    env = {**os.environ, 'TMPDIR': str(tmp), 'QT_QPA_PLATFORM': 'xcb'}
    env.pop('LYNX_RIGD', None)
    return subprocess.Popen([sys.executable, str(SCRIPT), str(out), str(recording), '--theme', 'Black', '--size',
                             '1280x800', *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def listing(folder):
    return sorted((str(p.relative_to(folder)), p.lstat().st_size, p.lstat().st_mtime_ns) for p in folder.rglob('*'))


def made_up_recording(mini_session, tmp_path):
    """A session with nothing but what was recorded: no .idx files and no calibration."""
    rec = tmp_path / mini_session.name
    shutil.copytree(mini_session, rec)
    for p in [*rec.glob('*.idx'), *rec.glob('calibration.json')]:
        p.unlink()
    return rec


def test_the_recording_is_only_read_and_needs_no_calibration(mini_session, tmp_path, tmpdir_of_the_script):
    rec = made_up_recording(mini_session, tmp_path)
    before = listing(rec)
    run = start(tmpdir_of_the_script, tmp_path / 'out', rec, '--steps', 'calibrate,review')
    said = run.communicate(timeout=300)[0]
    assert run.returncode == 0, said
    assert listing(rec) == before
    assert 'no usable calibration.json' in said and 'Traceback' not in said
    assert len(list((tmp_path / 'out').glob('*.png'))) == 2
    assert not rigds(tmpdir_of_the_script) and not list(tmpdir_of_the_script.glob('lynx-shots-*'))


@pytest.mark.parametrize('sig', [signal.SIGTERM, signal.SIGKILL])
def test_a_killed_script_leaves_no_rigd_behind(mini_session, tmp_path, tmpdir_of_the_script, sig):
    run = start(tmpdir_of_the_script, tmp_path / 'out', made_up_recording(mini_session, tmp_path))
    try:
        end = time.monotonic() + 300
        while not rigds(tmpdir_of_the_script) and run.poll() is None and time.monotonic() < end:
            time.sleep(0.05)
        assert rigds(tmpdir_of_the_script), 'rigd never started'
        run.send_signal(sig)
        run.communicate(timeout=60)
    finally:
        run.kill()
    end = time.monotonic() + 15
    while rigds(tmpdir_of_the_script) and time.monotonic() < end:
        time.sleep(0.1)
    assert not rigds(tmpdir_of_the_script)
    if sig == signal.SIGTERM:  # it got to tidy up
        assert not list(tmpdir_of_the_script.glob('lynx-shots-*'))


def drive(tmp, code, *args):
    """Run `code` in a process of its own with the script loaded as the module `shots` (its TMPDIR is `tmp`)."""
    head = ('import importlib.util, os, signal, subprocess, sys\n'
            f'spec = importlib.util.spec_from_file_location("shots", {str(SCRIPT)!r})\n'
            'shots = importlib.util.module_from_spec(spec)\n'
            'spec.loader.exec_module(shots)\n')
    env = {**os.environ, 'TMPDIR': str(tmp), 'QT_QPA_PLATFORM': 'xcb'}
    env.pop('LYNX_RIGD', None)
    return subprocess.run([sys.executable, '-c', head + code, *args], env=env, capture_output=True, text=True, timeout=300)


def left(tmp):
    return list(tmp.glob('lynx-shots-*'))


def test_a_run_that_only_prints_its_help_leaves_no_folder(tmpdir_of_the_script, tmp_path):
    run = start(tmpdir_of_the_script, tmp_path / 'out', tmp_path, '--help')
    assert 'usage:' in run.communicate(timeout=120)[0] and not left(tmpdir_of_the_script)


def test_a_kill_that_qt_swallows_still_ends_the_script(tmpdir_of_the_script):
    """A signal that lands inside a callback raises there, and Qt prints the exception and carries on."""
    run = drive(tmpdir_of_the_script, """
from PySide6.QtCore import QTimer
app = shots.QApplication([])
QTimer.singleShot(200, lambda: os.kill(os.getpid(), signal.SIGTERM))
try:
    shots.wait(app, lambda: False, 30)
except KeyboardInterrupt:
    print('ended')
""")
    assert run.stdout.strip() == 'ended', run.stderr
    assert not left(tmpdir_of_the_script)


def test_the_launcher_of_rigd_takes_spaces_in_paths(tmpdir_of_the_script, tmp_path):
    spaced = tmp_path / 'a b'
    spaced.mkdir()
    (spaced / 'python').symlink_to(os.path.realpath(sys.executable))
    (spaced / 'rigd').write_text('#!/bin/sh\necho "$@"\n')  # stands in for rigd
    (spaced / 'rigd').chmod(0o700)
    run = drive(tmpdir_of_the_script, """
os.environ['LYNX_RIGD'] = sys.argv[2]
sys.executable = sys.argv[1]
shots.tie_rigd()
print(subprocess.run([os.environ['LYNX_RIGD'], 'two words'], capture_output=True, text=True, check=True).stdout.strip())
""", str(spaced / 'python'), str(spaced / 'rigd'))
    assert run.stdout.strip() == 'two words', run.stderr


def test_the_folder_goes_when_the_window_fails_to_close(mini_session, tmp_path, tmpdir_of_the_script):
    run = drive(tmpdir_of_the_script, """
def close(win):
    raise RuntimeError('will not close')
shots.MainWindow.close = close
sys.argv = ['screenshots', sys.argv[1], sys.argv[2], '--theme', 'Black', '--size', '1280x800', '--steps', 'review']
try:
    shots.main()
except RuntimeError:
    print('folder there:', shots.TMP.exists())
""", str(tmp_path / 'out'), str(made_up_recording(mini_session, tmp_path)))
    assert 'folder there: False' in run.stdout, run.stdout + run.stderr
