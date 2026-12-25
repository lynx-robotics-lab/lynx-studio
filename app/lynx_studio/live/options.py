"""The Record screen's Options pane (opened from its bar): what to record and where, the sensors' figures and the data
quality plots."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QGridLayout, QVBoxLayout, QWidget

from ..elements import disclosure
from ..widgets import ElidedLabel, H, L, V, ibtn, panel, scrolled, tabular

STREAM_ROWS = (('hesai', 'Hesai points'), ('livox_points', 'Livox points'), ('livox_imu', 'Livox IMU'), ('sbg', 'SBG Ellipse-D'))


def figures(names):
    """(grid, [value labels]): a muted name and a right-aligned value per line."""
    g, values = QGridLayout(), []
    g.setContentsMargins(0, 0, 0, 0)
    g.setVerticalSpacing(3)
    for i, name in enumerate(names):
        val = tabular(L('Unknown', wrap=True))
        val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        g.addWidget(L(name, 'muted'), i, 0)
        g.addWidget(val, i, 1)
        values.append(val)
    g.setColumnStretch(1, 1)
    return g, values


def build(scr):
    """The pane; its widgets become attributes of the Live screen `scr`, which fills and reads them."""
    close = ibtn('x', 'Close the options', 16)
    close.setAccessibleName('Close the options')
    close.clicked.connect(lambda: scr.options_btn.setChecked(False))
    scr.locked = L('Recording is running, so what to record is locked until you stop.', 'note', wrap=True)

    scr.path = ElidedLabel('meta')
    streams = V(spacing=8)
    scr.stream_boxes = {}
    for name, label in STREAM_ROWS:
        box = scr.stream_boxes[name] = QCheckBox(label)
        box.setChecked(name in scr.settings.streams)
        box.toggled.connect(scr.streams_changed)
        if name == 'sbg':
            scr.sbg_note = L('', 'meta')
            streams.addLayout(H(box, None, scr.sbg_note))
        else:
            streams.addWidget(box)
    scr.zed_rows = QVBoxLayout()  # one box per enabled ZED (sync_cameras)
    scr.zed_rows.setContentsMargins(0, 0, 0, 0)
    scr.zed_rows.setSpacing(8)
    streams.addLayout(scr.zed_rows)

    scr.h_tag, scr.l_tag = L('', 'meta'), L('', 'meta')
    scr.h_addr, scr.l_addr = L('', 'meta'), L('', 'meta')  # set in on_view: the addresses change in Connect
    hg, (scr.h_hz, scr.h_pps, scr.h_off, scr.h_state, scr.h_lost) = figures(
        ('Frames a second', 'Packets a second', 'PTP offset', 'Clock', 'Lost packets'))
    lg, (scr.l_hz, scr.l_imu, scr.l_sync, scr.l_lost) = figures(('Frames a second', 'IMU, Hz', 'Clock', 'Lost packets'))
    sensors = [V(H(L(name, 'strong'), None, tag), addr, grid, spacing=4)
               for name, tag, addr, grid in (('Hesai Pandar40P', scr.h_tag, scr.h_addr, hg),
                                             ('Livox Mid-360', scr.l_tag, scr.l_addr, lg))]
    quality = QWidget()
    quality.setLayout(V(scr.quality, margins=(0, 0, 0, 0)))

    body = V(scr.locked, L('What to record', 'h'), streams, scr.path, L('Sensors', 'h'), *sensors,
             disclosure('Data quality', quality), None, spacing=14, margins=(0, 0, 0, 0))
    head = H(L('Options', 'h'), None, close)
    side = panel(V(head, scrolled(body), spacing=10, margins=(0, 0, 0, 0)), 380, (20, 12, 6, 0))
    return side
