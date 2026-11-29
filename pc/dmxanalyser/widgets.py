"""Custom Qt widgets."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

COLS = 32
ROWS = 16


class ChannelGrid(QWidget):
    """512-channel value grid. Cells show the value, with a level bar behind it."""
    channelClicked = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.values = bytes(513)
        self.slots = 0
        self.flicker: dict[int, int] = {}
        self.highlight: dict[int, QColor] = {}   # e.g. device address ranges
        self.selected = 0
        self.mode = "dec"
        self.setMouseTracking(True)
        self.setMinimumSize(640, 340)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_data(self, values, slots, flicker):
        self.values = bytes(values)
        self.slots = slots
        self.flicker = flicker
        self.update()

    def _cell(self, ch):
        i = ch - 1
        cw = self.width() / COLS
        rh = self.height() / ROWS
        return QRectF((i % COLS) * cw, (i // COLS) * rh, cw, rh)

    def _ch_at(self, pos):
        cw = self.width() / COLS
        rh = self.height() / ROWS
        c, r = int(pos.x() // cw), int(pos.y() // rh)
        if 0 <= c < COLS and 0 <= r < ROWS:
            return r * COLS + c + 1
        return 0

    def fmt(self, v):
        if self.mode == "pct":
            return f"{round(v * 100 / 255)}"
        if self.mode == "hex":
            return f"{v:02X}"
        return str(v)

    def paintEvent(self, ev):
        p = QPainter(self)
        pal = self.palette()
        bg = pal.base().color()
        fg = pal.text().color()
        dim = pal.mid().color()
        p.fillRect(self.rect(), bg)
        f = QFont(self.font())
        cw = self.width() / COLS
        f.setPixelSize(max(8, int(min(cw / 2.6, self.height() / ROWS / 2.4))))
        p.setFont(f)
        small = QFont(f)
        small.setPixelSize(max(6, int(f.pixelSize() * 0.6)))
        bar = QColor(70, 140, 230, 150)
        for ch in range(1, 513):
            r = self._cell(ch)
            inner = r.adjusted(1, 1, -1, -1)
            active = ch <= self.slots
            v = self.values[ch] if active else 0
            hl = self.highlight.get(ch)
            if hl is not None:
                p.fillRect(inner, hl)
            if active and v:
                h = inner.height() * v / 255
                p.fillRect(QRectF(inner.left(), inner.bottom() - h, inner.width(), h), bar)
            if ch in self.flicker:
                p.setPen(QPen(QColor(220, 50, 50), 2))
                p.drawRect(inner)
            elif ch == self.selected:
                p.setPen(QPen(QColor(255, 170, 0), 2))
                p.drawRect(inner)
            else:
                p.setPen(QPen(dim, 0.5))
                p.drawRect(inner)
            p.setFont(small)
            p.setPen(dim)
            p.drawText(inner.adjusted(2, 1, 0, 0), Qt.AlignLeft | Qt.AlignTop, str(ch))
            p.setFont(f)
            p.setPen(fg if active else dim)
            p.drawText(inner.adjusted(0, 4, 0, 0), Qt.AlignCenter, self.fmt(v) if active else "–")
        p.end()

    def mouseMoveEvent(self, ev):
        ch = self._ch_at(ev.position())
        if ch:
            v = self.values[ch] if ch <= self.slots else None
            txt = f"Channel {ch}: " + (f"{v} ({round(v * 100 / 255)}%, 0x{v:02X})" if v is not None
                                       else "not sent")
            if ch in self.flicker:
                txt += f"\nFlickered {self.flicker[ch]} times"
            QToolTip.showText(ev.globalPosition().toPoint(), txt, self)

    def mousePressEvent(self, ev):
        ch = self._ch_at(ev.position())
        if ch:
            self.selected = ch
            self.channelClicked.emit(ch)
            self.update()
