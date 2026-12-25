"""Where the work stands, for the step tiles: {stack index: (state, line)}. Every value comes from what the screens already
read (rigd's status, the Sync tab's last PTP probe, the calibration in use, the recording library)."""
from datetime import datetime
from pathlib import Path

from .live.rigd_client import run_cameras, sbg_detected
from .live.screen import all_synced, elapsed, health, hesai_sync, missing_lidars, ready
from .replay.library import friendly_name

WAITING = {'starting': 'Starting…', 'stopping': 'Stopping…'}
GRACE_S = 10  # a sensor may take this long after rigd starts to send its first data
STALE_PROBE_S = 25  # the Sync screen probes every 10 s while not synced
LIDAR_FIELDS = {'hesai': (('hesai', 'last_rx_ns'),),  # per lidar: (stream, the status field saying it has been heard)
                'livox': (('livox_points', 'points_last_rx_ns'), ('livox_imu', 'imu_last_rx_ns'))}


def sbg_seen(win, v):
    """True once rigd has read the SBG in the run `v` belongs to (kept on the window, so a theme rebuild keeps it)."""
    if v['state'] == 'running' and (v['raw'].get('sbg') or {}).get('connected'):
        win.sbg_run = v.get('pid')
    return hasattr(win, 'sbg_run') and win.sbg_run == v.get('pid')


def connect(v, grew, settings, now, seen_sbg=False):
    """Sensors delivering data, of those selected for this rig (the lidar and SBG streams, the cameras that run). A lidar
    that has sent nothing warns once the run is older than GRACE_S. The SBG (selected by default) counts only with a serial
    port it could be on, or once read in this run (`seen_sbg`): it warns when silent after the grace, or lost."""
    raw = v['raw']
    if v['state'] != 'running':
        return ('warn', 'Sensors failed') if v['state'] == 'failed' else ('todo', WAITING.get(v['state'], 'Sensors stopped'))
    hl, zed, late = health(raw, grew, now), raw.get('zed') or {}, elapsed(raw, now) > GRACE_S
    live, total, silent = 0, 0, False
    for k, fields in LIDAR_FIELDS.items():
        chosen = [f for stream, f in fields if stream in settings.streams]
        if not chosen:
            continue
        heard = all((raw.get(k) or {}).get(f) for f in chosen)
        dropped = hl[k][0] == 'red'
        total, live = total + 1, live + (heard and not dropped)
        silent |= dropped or (late and not heard)
    if 'sbg' in settings.streams and (seen_sbg or sbg_detected(raw)):
        up = bool((raw.get('sbg') or {}).get('connected'))
        total, live, silent = total + 1, live + up, silent or (not up and (late or seen_sbg))
    for c in run_cameras(settings.streams, settings.cameras):
        state = (zed.get(str(c['serial'])) or {}).get('state')
        total, live = total + 1, live + (state == 'running')
        silent |= state in ('stale', 'failed', 'stopped')
    if not total:
        return 'todo', 'No sensors selected'
    state = 'warn' if silent else 'done' if live == total else 'todo'
    return state, f"{live} of {total} sensor{'' if total == 1 else 's'} live"


def sync(v, probe, age=0.0, streams=(), down=None):
    """The clocks: locked (with the Hesai's offset when it was measured), PTP not running, or not synced. `age`: seconds
    since `probe` answered; an old answer is not shown as current. `down`: the Sync screen knows ptp4l is not running
    now (None: go by `probe`); that wins over locked lidars."""
    raw = v['raw'] if v['state'] == 'running' else {}
    stopped = probe and probe['ptp'] and not probe['ptp']['running']
    if down is None:
        down = bool(stopped) and age <= STALE_PROBE_S
    if down:
        return 'warn', 'Shared clock not running'
    if all_synced(raw) and ready(raw, streams, False):
        off = hesai_sync(raw['hesai'])[1] if raw.get('hesai') else None
        if off is None:
            return 'done', 'Clocks synced'
        return 'done', f'Hesai offset {abs(off):.{0 if abs(off) >= 10 else 1}f}\u00a0µs'
    return ('warn', 'Not synced') if stopped or raw.get('hesai') or raw.get('livox') else ('todo', 'Waiting')


def calibrate(cal, now, pending=False):
    """The age of the calibration in use (an imported one: of the file it came from); `pending`: a lidar result waits to
    be used or kept."""
    if pending:
        return 'todo', 'New result to check'
    if not cal:
        return 'todo', 'Not done'
    try:
        when = (cal.get('metrics') or {}).get('file_mtime') or cal['utc']
        days = (datetime.fromtimestamp(now).date() - datetime.fromisoformat(when.replace('Z', '+00:00')).astimezone().date()).days
    except (KeyError, ValueError, TypeError, AttributeError):
        return 'done', 'Done'
    return 'done', 'Done today' if days <= 0 else 'Done yesterday' if days == 1 else f'Done {days}\u00a0days ago'


def record(v, streams, down=False):
    """Recording, or whether a recording made now would be synced (the Live screen's own rule)."""
    if v['mode'] == 'record':
        return 'live', 'Stopping…' if v['state'] == 'stopping' else 'Recording'
    if v['state'] != 'running':
        return 'todo', WAITING.get(v['state'], 'Needs sensors')
    if not ready(v['raw'], streams, down):
        absent = missing_lidars(v['raw'], streams)
        return 'warn', f'{absent[0]} not running' if absent and all_synced(v['raw']) and not down else 'Needs sync'
    return 'todo', 'Ready'


def review(library, player):
    """The open recording's name, else how many the list holds."""
    ix = player.ix
    if ix is not None and not isinstance(ix, Exception):
        path = str(ix.path)
        return 'todo', next((r['name'] for r in library.rows if r['path'] == path), friendly_name(Path(path).name))
    if not library.ready:
        return 'todo', 'Looking…'
    n = len(library.rows)
    return 'todo', 'No recordings' if not n else '1 recording' if n == 1 else f'{n:,} recordings'
