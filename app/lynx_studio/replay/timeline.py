"""Review timeline: a Clock lane (the Hesai's PTP lock state), a Data lane (one strip per stream: where it has data, and
the dropouts) and the playhead, over a time axis and a legend. The axis is host time, because events (dropouts,
`ptp_status`) are stamped with `host_rx_ns`. The clock comes from Hesai `ptp_status` (Tracking/Locked within 1 ms), or
from `sync_change` in sessions without it. Hover says what is at a moment; click or drag to seek, Page Up / Down when
focused."""
from datetime import datetime, timezone

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QToolTip, QWidget

from ..fonts import SANS
from ..theme import T
from .library import clock
from .player import FRAME_NS, GAP_NS, merge

LANES = (('hesai', 'Hesai', 'hes'), ('livox_points', 'Livox', 'liv'), ('livox_imu', 'IMU', None))
X0, RIGHT = 70, 20  # X0: where the Motion strip's traces start too
CLOCK_Y, CLOCK_H = 10, 10
DATA_Y, DATA_H, DATA_PITCH = 30, 6, 8
AXIS_Y, LEGEND_Y, HEIGHT = 58, 78, 98
STEPS_S = (1, 2, 5, 10, 15, 30, 60, 120, 180, 300, 600, 900, 1800, 3600, 7200)  # time axis marks


class Timeline(QWidget):
    seekRequested = Signal(object)  # host ns (int64: too big for Signal(int))

    def __init__(self):
        super().__init__()
        self.setFixedHeight(HEIGHT)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAccessibleName('Timeline: click to move in the recording')
        self.ix, self.playhead, self._bins = None, None, (None, None)
        self.span = None  # (start, end) host ns of a picked segment, drawn as a band (the Calibrate screen's)

    def set_index(self, ix):
        self.ix, self.playhead, self._bins = ix, None, (None, None)
        self.span = None
        self.update()

    def set_playhead(self, t_ns):
        self.playhead = t_ns
        self.update()

    def x(self, t):
        span = self.width() - RIGHT - X0
        return X0 + (t - self.ix.t0) / max(1, self.ix.t1 - self.ix.t0) * span

    def t_of(self, x):
        f = min(1.0, max(0.0, (x - X0) / max(1, self.width() - RIGHT - X0)))
        return int(self.ix.t0 + f * (self.ix.t1 - self.ix.t0))

    def lane_y(self, lane):
        """The middle of a lane: 'clock', or a stream's strip in the Data lane."""
        if lane == 'clock':
            return CLOCK_Y + CLOCK_H // 2
        return DATA_Y + [k for k, _, _ in LANES].index(lane) * DATA_PITCH + DATA_H // 2

    def occupied(self):
        """{lane: [(xa, xb)] where it has data}: a run per stretch of frames, split where the index has a gap."""
        key = (id(self.ix), self.width())
        if self._bins[0] != key:
            out = {}
            for lane, t in self.ix.host.items():
                if not len(t):
                    out[lane] = []
                    continue
                br = np.flatnonzero(np.diff(t) > GAP_NS)
                out[lane] = [(self.x(t[a]), self.x(t[b] + FRAME_NS)) for a, b in zip(np.r_[0, br + 1], np.r_[br, len(t) - 1])]
            self._bins = (key, out)
        return self._bins[1]

    def ticks(self):
        """[(seconds, text)] along the axis: the start, round steps, the end."""
        total = (self.ix.t1 - self.ix.t0) / 1e9
        step = next((s for s in STEPS_S if total / s <= 4.5), STEPS_S[-1])
        marks = [k * step for k in range(int(total / step) + 1) if total - k * step > step * .45 or k == 0]
        return [(s, clock(s)) for s in marks] + [(total, clock(total))]

    def gaps(self):
        """The stretches with a stream missing, streams that stopped together counted once."""
        return merge([s for spans in self.ix.dropouts.values() for s in spans])

    def legend(self):
        """[(colour, words)] for what the lanes show."""
        out = []
        spans = [(max(a, self.ix.t0), min(b, self.ix.t1), ok) for a, b, ok in self.ix.ptp if b > self.ix.t0 and a < self.ix.t1]
        if any(ok for _, _, ok in spans):
            out.append((QColor(T['ok']), 'Hesai clock matched'))
        if any(not ok for _, _, ok in spans):
            out.append((QColor(T['warn']), 'Hesai clock not matched'))
        if sum(b - a for a, b, _ in spans) < self.ix.t1 - self.ix.t0 - 2 * FRAME_NS:
            out.append((QColor(T['raised']), 'Clock unknown'))
        gaps = self.gaps()
        if gaps:  # before the streams: a narrow timeline leaves those out first
            longest = max(b - a for a, b in gaps) / 1e9
            what = f'{len(gaps)} gaps, longest' if len(gaps) > 1 else '1 gap,'
            out.append((QColor(T['bad']), f'No data ({what} {longest:.1f} s)'))
        out += [(QColor(*T[key]) if key else QColor(T['fg3']), name) for lane, name, key in LANES
                if len(self.ix.host.get(lane, ()))]
        return out

    # ---------------------------------------------------------------- paint
    def paintEvent(self, e):
        p = QPainter(self)
        W, x1 = self.width(), self.width() - RIGHT
        p.fillRect(self.rect(), QColor(T['void']))
        font = QFont(SANS)
        font.setPixelSize(13)
        font.setFeature(QFont.Tag('tnum'), 1)
        p.setFont(font)
        p.setPen(QColor(T['fg3']))
        data_h = DATA_PITCH * (len(LANES) - 1) + DATA_H
        for label, y, h in (('Clock', CLOCK_Y, CLOCK_H), ('Data', DATA_Y, data_h)):
            p.drawText(QRectF(14, y + h / 2 - 9, X0 - 16, 18), Qt.AlignLeft | Qt.AlignVCenter, label)
        track = QPainterPath()
        track.addRoundedRect(QRectF(X0, CLOCK_Y, x1 - X0, CLOCK_H), CLOCK_H / 2, CLOCK_H / 2)
        p.fillPath(track, QColor(T['raised']))
        for i in range(len(LANES)):
            p.fillRect(QRectF(X0, DATA_Y + i * DATA_PITCH, x1 - X0, DATA_H), QColor(T['raised']))
        if not self.ix or not any(len(t) for t in self.ix.host.values()):  # nothing to place a playhead or a time on
            p.end()
            return
        ph = self.x(self.playhead) if self.playhead is not None else X0
        if self.span:
            a = QColor(T['acc_fill'])
            a.setAlpha(70)
            xa, xb = self.x(self.span[0]), self.x(self.span[1])
            p.fillRect(QRectF(xa, 4, max(2.0, xb - xa), AXIS_Y - 6), a)
        p.setClipPath(track)
        for a, b, ok in self.ix.ptp:
            p.fillRect(QRectF(self.x(a), CLOCK_Y, max(1.0, self.x(b) - self.x(a)), CLOCK_H), QColor(T['ok' if ok else 'warn']))
        p.setClipping(False)
        for i, (lane, _, key) in enumerate(LANES):
            y = DATA_Y + i * DATA_PITCH
            done, todo = QColor(*T[key]) if key else QColor(T['fg3']), QColor(T['edge'])
            for a, b in self.occupied().get(lane, ()):  # the played part in the sensor's colour
                for lo, hi, col in ((a, min(b, ph), done), (max(a, ph), b, todo)):
                    if hi > lo:
                        p.fillRect(QRectF(lo, y, hi - lo, DATA_H), col)
            for a, b in self.ix.dropouts.get(lane, ()):
                xa, xb = self.x(a), max(self.x(a) + 3, self.x(b))
                p.fillRect(QRectF(xa, y, xb - xa, DATA_H), QColor(T['bad']))
        p.setPen(QColor(T['fg3']))
        ticks = self.ticks()
        total = ticks[-1][0] or 1
        for k, (s, text) in enumerate(ticks):
            x = X0 + s / total * (x1 - X0)
            al = Qt.AlignLeft if k == 0 else Qt.AlignRight if k == len(ticks) - 1 else Qt.AlignHCenter
            p.drawText(QRectF(x - (0 if k == 0 else 90 if k == len(ticks) - 1 else 45), AXIS_Y, 90, 18),
                       al | Qt.AlignVCenter, text)
        x, fm = X0, QFontMetrics(font)
        for color, words in self.legend():
            w = fm.horizontalAdvance(words)
            if x + 16 + w > W:
                break
            p.fillRect(QRectF(x, LEGEND_Y + 5, 10, 8), color)
            p.setPen(QColor(T['fg3']))
            p.drawText(QRectF(x + 16, LEGEND_Y, w + 2, 18), Qt.AlignLeft | Qt.AlignVCenter, words)
            x += 16 + w + 18
        p.setRenderHint(QPainter.Antialiasing)
        bottom = DATA_Y + data_h + 3
        p.fillRect(QRectF(ph - 1, 6, 2, bottom - 6), QColor(T['fg']))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(T['fg']))
        p.drawEllipse(QPointF(ph, 7), 6, 6)
        if self.hasFocus():
            p.setPen(QPen(QColor(T['acc_line']), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
        p.end()

    # ---------------------------------------------------------------- input
    def tip_at(self, x, y):
        """What the lane at (x, y) says about that moment; '' outside the lanes."""
        if not self.ix or not X0 <= x <= self.width() - RIGHT or y >= AXIS_Y:
            return ''
        t = self.t_of(x)
        utc = datetime.fromtimestamp(t / 1e9, timezone.utc).strftime('%H:%M:%S')
        lines = [f'{clock((t - self.ix.t0) / 1e9)} ({utc} UTC)']
        if y < DATA_Y - 4:
            ok = next((ok for a, b, ok in self.ix.ptp if a <= t < b), None)
            lines.append('Hesai clock state unknown' if ok is None else 'Hesai clock matched' if ok else
                         'Hesai clock not matched')
            return '\n'.join(lines)
        for lane, name, _ in LANES:
            gap = next(((a, b) for a, b in self.ix.dropouts.get(lane, ()) if self.x(a) - 2 <= x <= max(self.x(a) + 3, self.x(b)) + 2), None)
            if gap:
                lines.append(f'{name}: no data for {(gap[1] - gap[0]) / 1e9:.1f} s')
            elif not len(self.ix.host.get(lane, ())):
                lines.append(f'{name}: not recorded')
            else:
                lines.append(f"{name}: {'data' if any(a - 2 <= x <= b + 2 for a, b in self.occupied().get(lane, ())) else 'no data'}")
        return '\n'.join(lines)

    def mousePressEvent(self, e):
        if self.ix and e.buttons() & Qt.LeftButton:
            self.seekRequested.emit(self.t_of(e.position().x()))

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            return self.mousePressEvent(e)
        tip = self.tip_at(e.position().x(), e.position().y())
        if tip:
            QToolTip.showText(e.globalPosition().toPoint(), tip, self)
        else:
            QToolTip.hideText()

    def keyPressEvent(self, e):
        step = {Qt.Key_PageUp: -1, Qt.Key_PageDown: 1}.get(e.key())
        if step is None or not self.ix:
            return super().keyPressEvent(e)
        now = self.ix.t0 if self.playhead is None else self.playhead
        self.seekRequested.emit(int(min(max(now + step * (self.ix.t1 - self.ix.t0) // 10, self.ix.t0), self.ix.t1)))
