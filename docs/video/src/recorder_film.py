"""Lynx Recorder README film: problem -> fix -> proof, on the real app's screens (docs/ui-spec/screens-final, 1600x960).
Coordinates are pixels in those screenshots. Render: python3 film.py recorder_film.py <out dir>"""
from pathlib import Path

D = Path(__file__).resolve().parents[2] / 'ui-spec' / 'screens-final'
WIDE = (800, 480, 1.0)


def push(sid, start, dur, src, focus, marks, why):
    """Wide, push in on `focus`, hold with a slow drift (read), pull back; then a cut to the next step."""
    end = dur - 0.6
    drift = (focus[0], focus[1], focus[2] * 1.04)
    return {'id': sid, 'from': start, 'to': start + dur, 'src': str(D / src), 'marks': marks,
            'cam': [(0.0, *WIDE), (0.4, *WIDE), (1.2, *focus), (end - 0.4, *drift), (end, *WIDE)],
            'beats': {'in': start + 1.2}, 'transitionOut': {'type': 'cut', 'dur': 0.0, 'why': why, 'bridge': 'shell'}}


SHOTS = [
    {'id': 'hook', 'from': 0.0, 'to': 4.5, 'src': str(D / 'black_1_live.png'), 'gradient': 0.95,
     'cam': [(0.0, 380, 430, 1.55), (4.5, 380, 430, 1.62)], 'beats': {'hook': 0.0},
     'transitionOut': {'type': 'cut', 'why': 'from the promise to the live view it starts in', 'bridge': 'shell'}},
    # the fused cloud itself while its caption runs (both lidars in their own colours), then the sensor card
    {'id': 'live', 'from': 4.5, 'to': 11.5, 'src': str(D / 'black_1_live.png'),
     'cam': [(0.0, 720, 480, 1.9), (3.6, 760, 500, 2.0), (4.4, 1420, 300, 2.1), (7.0, 1420, 300, 2.16)],
     'marks': [{'from': 4.6, 'to': 6.9, 'box': [1258, 162, 322, 120]}], 'beats': {'cloud': 4.5, 'card': 8.9},
     'transitionOut': {'type': 'cut', 'why': 'next step: are the clocks synced?', 'bridge': 'shell'}},
    # the Sync tab names the fix: the PTP row and its Fix button only (no half-cropped UNKNOWN, no other row)
    {'id': 'sync', 'from': 11.5, 'to': 16.5, 'src': str(D / 'black_4_sync.png'),
     'cam': [(0.0, 1000, 495, 3.6), (5.0, 1000, 495, 3.7)],
     'marks': [{'from': 0.5, 'to': 4.9, 'box': [1066, 541, 48, 32]}], 'beats': {'fix': 12.0},
     'transitionOut': {'type': 'cut', 'why': 'cause -> effect: a synced recording', 'bridge': 'shell'}},
    # the proof: a lateral track along the 30-minute recording's Hesai PTP lane, green end to end
    {'id': 'replay', 'from': 16.5, 'to': 24.0, 'src': str(D / 'black_2_replay.png'), 'beats': {'hero': 20.0},
     'cam': [(0.0, *WIDE), (0.4, *WIDE), (1.2, 560, 712, 2.6), (5.4, 1440, 712, 2.6), (7.1, *WIDE)],
     'marks': [], 'transitionOut': {'type': 'cut', 'why': 'next step: fuse the two lidars right', 'bridge': 'shell'}},
    # straight to the result
    {'id': 'calibrate', 'from': 24.0, 'to': 30.0, 'src': str(D / 'black_3_calibrate.png'),
     'cam': [(0.0, 1400, 360, 2.2), (6.0, 1400, 360, 2.28)],
     'marks': [{'from': 0.4, 'to': 5.8, 'box': [1240, 318, 340, 70]}], 'beats': {'in': 24.0},
     'transitionOut': {'type': 'cut', 'why': 'the end card'}},
    {'id': 'end', 'from': 30.0, 'to': 35.0, 'src': str(D / 'black_1_live.png'), 'gradient': 0.95,
     'cam': [(0.0, 380, 430, 1.55)], 'beats': {'cta': 30.4}, 'transitionOut': {}},
]
CAPTIONS = [
    {'id': 'c_live', 'from': 4.6, 'to': 8.6, 'text': 'Both lidars live, as one fused point cloud.', 'role': 'term'},
    {'id': 'c_card', 'from': 8.8, 'to': 11.4, 'text': 'Rates and sync, per sensor.'},
    {'id': 'c_sync', 'from': 11.6, 'to': 16.3, 'text': 'The Sync tab checks every clock, and names the fix: start PTP.',
     'role': 'term'},
    {'id': 'c_replay', 'from': 17.8, 'to': 22.8, 'text': 'A 30-minute recording, PTP-synced from start to end.'},
    {'id': 'c_calibrate', 'from': 24.1, 'to': 29.7, 'text': 'Self-calibration: Livox points within 10 cm of Hesai, 16.3 % → 50.5 %.'},
]
OVERLAYS = [
    {'id': 'hook', 'from': 0.0, 'to': 4.4, 'fade_out': 0.25, 'x': 110, 'y': 300,
     'lines': [('Lynx Recorder', 'Geist-SemiBold.ttf', 108), ('Record a Hesai + Livox', 'Geist-SemiBold.ttf', 86),
               ('lidar rig, time-synced.', 'Geist-SemiBold.ttf', 86), ('sudo apt install lynx-recorder', 'GeistMono-Medium.ttf', 56)],
     'roles': ['hook', 'hook', 'hook', 'cta']},
    {'id': 'end', 'from': 30.4, 'to': 35.0, 'x': 110, 'y': 380,
     'lines': [('Lynx Recorder', 'Geist-SemiBold.ttf', 108), ('sudo apt install lynx-recorder', 'GeistMono-Medium.ttf', 56),
               ('Ubuntu 22.04 and 24.04', 'Geist-Regular.ttf', 44)],
     'roles': ['hook', 'cta', None], 'muted_after': True},
]
SPEC = {'name': 'lynx-recorder', 'dur': 35.0, 'shots': SHOTS, 'captions': CAPTIONS, 'overlays': OVERLAYS,
        'hero': {'t': 20.0, 'what': "the camera tracks the 30-minute recording's Hesai PTP lane, green end to end"},
        'terms': ['fused point cloud', 'PTP'],
        'objects': [{'id': 'shell', 'role': 'constant', 'what': "the app's window: header, tabs, footer"}]}
