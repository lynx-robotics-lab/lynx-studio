"""Where the work stands, for the step tiles: {stack index: (state, line)}. Every value comes from what the screens already
read (rigd's status, the Sync tab's last PTP probe, the calibration in use, the recording library)."""
from datetime import datetime
from pathlib import Path

from .live.rigd_client import run_cameras
from .live.screen import all_synced, health, hesai_sync

WAITING = {'starting': 'Starting…', 'stopping': 'Stopping…'}


def connect(v, grew, settings, serials, now):
    """Sensors delivering data, of those this rig has (two lidars, the SBG, each camera the Connect screen shows)."""
    raw = v['raw']
    if v['state'] != 'running':
        return ('warn', 'Sensors failed') if v['state'] == 'failed' else ('todo', WAITING.get(v['state'], 'Sensors stopped'))
    hl, zed = health(raw, grew, now), raw.get('zed') or {}
    live = (sum(hl[k][0] == 'ok' for k in ('hesai', 'livox')) + bool((raw.get('sbg') or {}).get('connected'))
            + sum(z.get('state') == 'running' for z in zed.values()))
    silent = (any(level == 'red' for level, _ in hl.values())
              or any((zed.get(str(c['serial'])) or {}).get('state') in ('stale', 'failed', 'stopped')
                     for c in run_cameras(settings.streams, settings.cameras)))
    state = 'warn' if silent else 'done' if all(hl[k][0] == 'ok' for k in ('hesai', 'livox')) else 'todo'
    return state, f'{live} of {3 + len(serials)} sensors live'


def sync(v, probe):
    """The clocks: locked (with the Hesai's offset when it was measured), PTP not running, or not synced."""
    raw = v['raw'] if v['state'] == 'running' else {}
    if all_synced(raw):
        off = hesai_sync(raw['hesai'])[1] if raw.get('hesai') else None
        if off is None:
            return 'done', 'Clocks synced'
        return 'done', f'Hesai offset {abs(off):.{0 if abs(off) >= 10 else 1}f}\u00a0µs'
    if probe and probe['ptp'] and not probe['ptp']['running']:
        return 'warn', 'PTP not running'
    return ('warn', 'Not synced') if raw.get('hesai') or raw.get('livox') else ('todo', 'Waiting')


def calibrate(cal, now):
    """The age of the calibration in use (an imported one: of the file it came from)."""
    if not cal:
        return 'todo', 'Not done'
    try:
        when = (cal.get('metrics') or {}).get('file_mtime') or cal['utc']
        days = (datetime.fromtimestamp(now).date() - datetime.fromisoformat(when.replace('Z', '+00:00')).astimezone().date()).days
    except (KeyError, ValueError, TypeError, AttributeError):
        return 'done', 'Done'
    return 'done', 'Done today' if days <= 0 else 'Done yesterday' if days == 1 else f'Done {days}\u00a0days ago'


def record(v, streams):
    """Recording, or whether a recording made now would be synced (the Live screen's own rule)."""
    if v['mode'] == 'record':
        return 'live', 'Stopping…' if v['state'] == 'stopping' else 'Recording'
    if v['state'] != 'running':
        return 'todo', WAITING.get(v['state'], 'Needs sensors')
    if {'hesai', 'livox_points', 'livox_imu'} & set(streams) and not all_synced(v['raw']):
        return 'warn', 'Needs sync'
    return 'todo', 'Ready'


def review(library, player):
    """The open recording's name, else how many the list holds."""
    ix = player.ix
    if ix is not None and not isinstance(ix, Exception):
        path = str(ix.path)
        return 'todo', next((r['name'] for r in library.rows if r['path'] == path), Path(path).name)
    if not library.ready:
        return 'todo', 'Looking…'
    n = len(library.rows)
    return 'todo', 'No recordings' if not n else '1 recording' if n == 1 else f'{n:,} recordings'
