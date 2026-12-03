"""Analysis > Logic: a two-channel logic analyser (probe inputs GP2 and GP15) plus the
DMX receiver's raw edges, on one time axis."""
from __future__ import annotations

import pyqtgraph as pg
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from . import protocol as P
from .logic import LogicStore, fmt_freq, fmt_time

LANES = [  # key, name, y offset, colour
    (0, f"CH1 ({P.LOGIC_PINS[0]})", 4.0, (250, 200, 60)),
    (1, f"CH2 ({P.LOGIC_PINS[1]})", 2.0, (90, 180, 250)),
    ("rx", "DMX receiver", 0.0, (80, 220, 120)),
]
WINDOWS = [("100 µs", 1e5), ("1 ms", 1e6), ("10 ms", 1e7), ("100 ms", 1e8), ("1 s", 1e9),
           ("10 s", 1e10)]
PULLS = [("Pull-up", P.PULL_UP), ("Pull-down", P.PULL_DOWN), ("No pull", P.PULL_NONE)]
WIRING = ("Fly leads from the Pico: CH1 to GP2, CH2 to GP15, and a ground lead. 3.3 V logic: "
          "470 Ω in series. 5 V logic: 10 kΩ in series and 20 kΩ to ground at the pin. "
          "Not isolated: the target's ground joins the PC's. See hardware/LOGIC_PROBE.md.")


class LogicTab(QWidget):
    def __init__(self, send, log, tick_hz, paused):
        super().__init__()
        self.send = send
        self.log = log
        self.tick_hz = tick_hz
        self.paused = paused
        self.store = LogicStore()
        self.supported = False
        self.connected = False
        self.status: P.Status | None = None
        self.dirty = True

        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("Logic probe:"))
        self.chk = [QCheckBox(LANES[0][1]), QCheckBox(LANES[1][1])]
        for c in self.chk:
            c.setToolTip("Time every high and low on this pin (13 ns resolution)")
            c.toggled.connect(self._send_logic)
            top.addWidget(c)
        self.pull = QComboBox()
        for name, v in PULLS:
            self.pull.addItem(name, v)
        self.pull.setToolTip("Internal pull resistor on both probe pins (about 50 kΩ). Pull-up "
                             "keeps an unconnected pin quiet and suits open-drain buses.")
        self.pull.currentIndexChanged.connect(self._send_logic)
        top.addWidget(self.pull)
        top.addSpacing(20)
        top.addWidget(QLabel("Window:"))
        self.win = QComboBox()
        for name, ns in WINDOWS:
            self.win.addItem(name, ns)
        self.win.setCurrentIndex(2)
        self.win.currentIndexChanged.connect(lambda _i: self.refresh(True))
        top.addWidget(self.win)
        btn = QPushButton("Clear")
        btn.clicked.connect(self.clear)
        top.addWidget(btn)
        top.addStretch(1)
        lay.addLayout(top)

        self.note = QLabel(WIRING)
        self.note.setWordWrap(True)
        lay.addWidget(self.note)

        self.plot = pg.PlotWidget()
        self.plot.setLabel("bottom", "Time before now", "s")
        self.plot.setYRange(-0.4, 5.6)
        self.plot.setMouseEnabled(x=True, y=False)
        self.plot.getAxis("left").setTicks([[(off + 0.5, name) for _k, name, off, _c in LANES]])
        self.plot.showGrid(x=True, y=False, alpha=0.3)
        self.curves = {}
        for key, _name, _off, col in LANES:
            c = self.plot.plot(pen=pg.mkPen(col, width=2), stepMode="center")
            c.setDownsampling(auto=True, method="peak")
            c.setClipToView(True)
            self.curves[key] = c
        lay.addWidget(self.plot, 1)

        grid = QGridLayout()
        heads = ["", "Level", "Edges", "Frequency", "Duty (high)", "Shortest high",
                 "Shortest low", "Bit rate guess"]
        for i, h in enumerate(heads):
            grid.addWidget(QLabel(f"<b>{h}</b>"), 0, i)
        self.cells = {}
        for r, (key, name, _off, _col) in enumerate(LANES, start=1):
            grid.addWidget(QLabel(name), r, 0)
            self.cells[key] = [QLabel("–") for _ in heads[1:]]
            for i, lab in enumerate(self.cells[key], start=1):
                grid.addWidget(lab, r, i)
        lay.addLayout(grid)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self._update_enabled()

    # ------------------------------------------------------------ device
    def mask(self) -> int:
        return sum(1 << i for i, c in enumerate(self.chk) if c.isChecked())

    def _send_logic(self, *_):
        if self.connected and self.supported:
            self.send(P.cmd_set_logic(self.mask(), self.pull.currentData()))

    def _update_enabled(self):
        on = self.connected and self.supported
        for c in self.chk:
            c.setEnabled(on)
        self.pull.setEnabled(on)

    def set_connected(self, on: bool):
        self.connected = on
        if not on:
            self.supported = False
        self._update_enabled()

    def set_caps(self, caps: int):
        self.supported = bool(caps & P.CAP_LOGIC)
        self._update_enabled()
        if self.connected:
            if self.supported:
                self._send_logic()   # the device keeps no probe settings over a reconnect
            elif self.mask():
                self.log("Logic probe needs firmware 0.5 or newer (Update firmware…)")

    def show_status(self, st: P.Status):
        self.status = st

    def feed(self, msg):
        if self.store.feed(msg, self.tick_hz()):
            self.dirty = True

    def clear(self):
        self.store.clear()
        self.dirty = True
        self.refresh(True)

    # ------------------------------------------------------------ drawing
    def refresh(self, force=False):
        if not (self.dirty or force):
            return
        self.dirty = False
        end = self.store.latest_ns()
        span = self.win.currentData()
        if end is None:
            for c in self.curves.values():
                c.setData([], [])
            self.info.setText(self._hint())
            return
        a = end - span
        for key, _name, off, _col in LANES:
            tr = self.store.traces[key]
            w = tr.window(a, end, end if key != "rx" else None)   # EDGES has no keep-alive
            if w is None:
                self.curves[key].setData([], [])
            else:
                x, y = w
                self.curves[key].setData((x - end) * 1e-9, y * 0.9 + off, stepMode="center")
            s = tr.stats(a, end)
            cells = self.cells[key]
            cells[0].setText("–" if s["level"] is None else ("high" if s["level"] else "low"))
            cells[1].setText(str(s["edges"]))
            cells[2].setText(fmt_freq(s["freq"]))
            cells[3].setText("–" if s["duty"] is None else f"{s['duty'] * 100:.1f} %")
            cells[4].setText(fmt_time(s["min_high"]))
            cells[5].setText(fmt_time(s["min_low"]))
            cells[6].setText("–" if s["baud"] is None else f"{s['baud']} bit/s")
        if not self.paused():
            self.plot.setXRange(-span * 1e-9, 0, padding=0)
        self.info.setText(self._hint())

    def _hint(self) -> str:
        parts = []
        if self.connected and not self.supported:
            parts.append("This analyser's firmware has no logic probe (needs 0.5 or newer).")
        st = self.status
        if st and st.logic_dropped:
            parts.append(f"⚠ {st.logic_dropped} probe runs dropped: the signal has more edges "
                         "than USB can carry (about 200,000 a second in total).")
        dropped = sum(self.store.traces[k].dropped for k in (0, 1))
        if dropped:
            parts.append(f"{dropped} runs missing from the probe trace.")
        if not self.paused():
            parts.append("Pause to freeze the trace, then drag and scroll to zoom.")
        return " ".join(parts)
