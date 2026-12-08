"""Generator tab: make the analyser transmit DMX with chosen faults, and act as a
misbehaving RDM device, to test other testers and fixtures."""
from __future__ import annotations

import math

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGridLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QSlider, QSpinBox, QTableWidget,
    QVBoxLayout, QWidget,
)

import pyqtgraph as pg
import numpy as np

from . import protocol as P
from . import spreads as S

# name: (refresh Hz, slots, break µs, MAB µs, bit ns, interslot µs, stop bits)
PRESETS = {
    "Typical console (44 Hz, 512 ch)": (44.0, 512, 176, 16, 4000, 0, 2),
    "Fastest legal (full universe)": (44.1, 512, 92, 12, 4000, 0, 2),
    "Short universe, fast refresh": (830.0, 24, 92, 12, 4000, 0, 2),
    "Minimum receiver timing (88/8 µs)": (40.0, 512, 88, 8, 4000, 0, 2),
    "Slow refresh (1 Hz)": (1.0, 512, 176, 16, 4000, 0, 2),
    "Old/slow controller (gaps)": (25.0, 512, 200, 50, 4000, 20, 2),
    "Out of spec: short break (60 µs)": (40.0, 512, 60, 12, 4000, 0, 2),
    "Out of spec: short MAB (4 µs)": (40.0, 512, 176, 4, 4000, 0, 2),
    "Out of spec: bit rate +5%": (40.0, 512, 176, 16, 3800, 0, 2),
    "Out of spec: 1 stop bit": (40.0, 512, 176, 16, 4000, 0, 1),
}

PATTERNS = ["Fixed level", "Ramp (all channels)", "Chase", "Channel = its number",
            "Alternating 0 / 255", "Spreads"]
SPREADS = PATTERNS.index("Spreads")
SPREAD_COLS = ("Start address", "End address", "Start value", "End value")


def spin(lo, hi, val, step=1, suffix="", dec=None):
    if dec is None:
        w = QSpinBox()
    else:
        w = QDoubleSpinBox()
        w.setDecimals(dec)
    w.setRange(lo, hi)
    w.setSingleStep(step)
    w.setValue(val)
    if suffix:
        w.setSuffix(" " + suffix)
    w.setKeyboardTracking(False)
    return w


class GeneratorTab(QWidget):
    def __init__(self, send, log, parent=None):
        super().__init__(parent)
        self.send = send
        self.log = log
        self.running = False
        self.phase = 0.0
        self._spread_out = bytes(512)       # last valid spread levels (kept while table is bad)
        self._build()
        self.debounce = QTimer(self, singleShot=True, interval=150)
        self.debounce.timeout.connect(self._apply)
        self.level_timer = QTimer(self, interval=50)
        self.level_timer.timeout.connect(self._animate)
        self.set_connected(False)

    # ------------------------------------------------------------ layout
    def _build(self):
        root = QVBoxLayout(self)
        warn = QLabel("The analyser becomes a DMX source. Only connect it to the device under test, "
                      "never to a line that already has a controller (unless you are deliberately "
                      "testing two sources, which needs 'Allow on a busy line'). While sending, the "
                      "analyser can't listen to the line (one RS-485 chip does both), so the other "
                      "tabs go quiet; progress shows here. The fake RDM device only works while the "
                      "generator is stopped.")
        warn.setWordWrap(True)
        warn.setStyleSheet("color: #b36b00")
        root.addWidget(warn)

        run = QHBoxLayout()
        self.btn_run = QPushButton("Start sending")
        self.btn_run.setCheckable(True)
        self.btn_run.setMinimumWidth(140)
        self.btn_run.toggled.connect(self._toggle_run)
        run.addWidget(self.btn_run)
        self.mode = QComboBox()
        self.mode.addItems(["Continuous", "Burst of N packets"])
        self.mode.currentIndexChanged.connect(self._changed)
        run.addWidget(self.mode)
        self.burst = spin(1, 1_000_000, 10, suffix="packets")
        self.burst.valueChanged.connect(self._changed)
        run.addWidget(self.burst)
        self.force = QCheckBox("Allow on a busy line")
        self.force.setToolTip("Send even if another controller is active (to test two-source "
                              "detection). Normally the analyser refuses.")
        self.force.toggled.connect(self._changed)
        run.addWidget(self.force)
        run.addStretch(1)
        self.status = QLabel("Stopped")
        run.addWidget(self.status)
        root.addLayout(run)

        grid = QGridLayout()
        root.addLayout(grid, 1)

        # timing
        g = QGroupBox("Packet timing")
        f = QFormLayout(g)
        self.preset = QComboBox()
        self.preset.addItem("Choose a preset…")
        self.preset.addItems(list(PRESETS))
        self.preset.activated.connect(self._preset)
        f.addRow("Preset", self.preset)
        self.rate = spin(0.1, 1000, 44, 1, "Hz", 1)
        self.rate.setToolTip("Break-to-break rate. If the packet is longer, packets go back-to-back.")
        self.slots = spin(0, 600, 512, 1, "slots")
        self.slots.setToolTip("Data slots after the start code. Over 512 is out of spec.")
        self.brk = spin(1, 1_000_000, 176, 1, "µs", 1)
        self.mab = spin(0, 1_000_000, 16, 1, "µs", 1)
        self.bit = spin(3000, 5000, 4000, 10, "ns", 0)
        self.bit.setToolTip("4000 ns = 250 kbaud. Spec allows 3920-4080 ns.")
        self.gap = spin(0, 1_000_000, 0, 1, "µs", 1)
        self.gap.setToolTip("Extra idle time between slots (inter-slot time)")
        self.stop = QComboBox()
        self.stop.addItems(["2 (correct)", "1", "0 (missing)"])
        self.jitter = spin(0, 100_000, 0, 10, "µs", 0)
        self.jitter.setToolTip("Random extra delay added to each packet period")
        self.sc = spin(0, 255, 0)
        self.sc.setDisplayIntegerBase(16)
        self.sc.setPrefix("0x")
        for lab, w in (("Refresh rate", self.rate), ("Slots", self.slots), ("Break", self.brk),
                       ("Mark after break", self.mab), ("Bit time", self.bit),
                       ("Inter-slot gap", self.gap), ("Stop bits", self.stop),
                       ("Period jitter", self.jitter), ("Start code", self.sc)):
            f.addRow(lab, w)
        self.timing_info = QLabel("")
        self.timing_info.setWordWrap(True)
        f.addRow(self.timing_info)
        grid.addWidget(g, 0, 0, 2, 1)

        # fault
        g = QGroupBox("Fault injection")
        f = QFormLayout(g)
        self.fault = QComboBox()
        for code, name, _p, _u in P.FAULTS:
            self.fault.addItem(name, code)
        self.fault.currentIndexChanged.connect(self._fault_changed)
        f.addRow("Fault", self.fault)
        self.every = spin(1, 100_000, 50, 1)
        self.every.setPrefix("1 in ")
        self.every.setSuffix(" packets")
        f.addRow("How often", self.every)
        self.fslot = spin(0, 600, 1)
        f.addRow("At slot", self.fslot)
        self.fparam = spin(0, 10_000_000, 0, 1, "", 1)
        self.fparam_label = QLabel("Value")
        f.addRow(self.fparam_label, self.fparam)
        self.fault_help = QLabel("")
        self.fault_help.setWordWrap(True)
        self.fault_help.setStyleSheet("color: gray")
        f.addRow(self.fault_help)
        grid.addWidget(g, 0, 1)

        # levels
        g = QGroupBox("Channel levels")
        f = QFormLayout(g)
        self.pattern = QComboBox()
        self.pattern.addItems(PATTERNS)
        self.pattern.currentIndexChanged.connect(self._levels_changed)
        f.addRow("Pattern", self.pattern)
        lv = QHBoxLayout()
        self.level = QSlider(Qt.Horizontal)
        self.level.setRange(0, 255)
        self.level.setValue(128)
        self.level_val = QLabel("128")
        self.level.valueChanged.connect(lambda v: (self.level_val.setText(str(v)),
                                                   self._levels_changed()))
        lv.addWidget(self.level, 1)
        lv.addWidget(self.level_val)
        f.addRow("Level", lv)
        self.speed = spin(0.1, 10, 1, 0.1, "Hz", 1)
        f.addRow("Pattern speed", self.speed)
        self.spread_box = QWidget()
        sb = QVBoxLayout(self.spread_box)
        sb.setContentsMargins(0, 0, 0, 0)
        help_ = QLabel("Each spread sets channels from its start to its end address, going in a "
                       "straight line from the start value to the end value. Spreads must not "
                       "overlap. Channels outside every spread are 0.")
        help_.setWordWrap(True)
        help_.setStyleSheet("color: gray")
        sb.addWidget(help_)
        self.spread_table = QTableWidget(0, len(SPREAD_COLS))
        self.spread_table.setHorizontalHeaderLabels(SPREAD_COLS)
        self.spread_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.spread_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.spread_table.setMinimumHeight(140)
        sb.addWidget(self.spread_table, 1)
        btns = QHBoxLayout()
        b = QPushButton("Add spread")
        b.clicked.connect(lambda: self.add_spread())
        btns.addWidget(b)
        b = QPushButton("Remove selected")
        b.clicked.connect(self._remove_spreads)
        btns.addWidget(b)
        b = QPushButton("Clear")
        b.clicked.connect(self._clear_spreads)
        btns.addWidget(b)
        btns.addStretch(1)
        sb.addLayout(btns)
        self.spread_msg = QLabel("")
        self.spread_msg.setWordWrap(True)
        sb.addWidget(self.spread_msg)
        f.addRow(self.spread_box)
        self.pattern.currentIndexChanged.connect(self._pattern_changed)
        self.add_spread(1, 16, 0, 255)
        self._pattern_changed()
        grid.addWidget(g, 1, 1)

        # fake RDM device
        g = QGroupBox("Fake RDM device (responds to an RDM controller on the line)")
        f = QFormLayout(g)
        self.rdm_on = QCheckBox("Enabled")
        f.addRow(self.rdm_on)
        self.rdm_uid = QLineEdit("7A70:00000099")
        self.rdm_uid.setInputMask("HHHH:HHHHHHHH")
        f.addRow("UID", self.rdm_uid)
        self.rdm_label = QLineEdit("Analyser test device")
        self.rdm_label.setMaxLength(32)
        f.addRow("Label", self.rdm_label)
        self.rdm_addr = spin(1, 512, 1)
        f.addRow("DMX address", self.rdm_addr)
        self.rdm_fp = spin(1, 512, 8)
        f.addRow("Footprint", self.rdm_fp)
        self.rdm_mode = QComboBox()
        self.rdm_mode.addItems(P.RDM_MODES)
        f.addRow("Behaviour", self.rdm_mode)
        self.rdm_delay = spin(0, 10_000, 300, 50, "µs")
        self.rdm_delay.setToolTip("Reply delay. Spec: 176-2000 µs. Use 'Late reply' with >2000.")
        f.addRow("Reply delay", self.rdm_delay)
        self.btn_rdm = QPushButton("Apply changes")
        self.btn_rdm.clicked.connect(self._apply_rdm)
        # Ticking 'Enabled' takes effect at once (it used to need Apply too,
        # so the fake device could look on while the analyser had it off).
        self.rdm_on.toggled.connect(self._apply_rdm)
        f.addRow(self.btn_rdm)
        grid.addWidget(g, 0, 2, 2, 1)

        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(2, 1)

        for w in (self.rate, self.slots, self.brk, self.mab, self.bit, self.gap, self.jitter,
                  self.sc, self.every, self.fslot, self.fparam):
            w.valueChanged.connect(self._changed)
        self.stop.currentIndexChanged.connect(self._changed)
        self._fault_changed()
        self._update_info()

    # ------------------------------------------------------------ helpers
    def set_supported(self, ok: bool):
        if not ok:
            self.set_connected(False)
            self.status.setText("This analyser's firmware has no generator. Update the firmware.")

    def set_connected(self, on: bool):
        self.setEnabled(on)
        if on and self.rdm_on.isChecked():
            self._apply_rdm()   # the analyser starts with the fake device off
        if not on:
            self.btn_run.blockSignals(True)
            self.btn_run.setChecked(False)
            self.btn_run.setText("Start sending")
            self.btn_run.blockSignals(False)
            self.running = False
            self.level_timer.stop()
            self.status.setText("Connect the analyser (or Demo) to use the generator")

    def config(self) -> P.GenConfig:
        run = 0
        if self.running:
            run = P.GEN_RUN if self.mode.currentIndex() == 0 else P.GEN_BURST
            if self.force.isChecked():
                run |= P.GEN_FORCE
        code = self.fault.currentData()
        prm = self.fparam.value()
        unit = P.FAULTS[code][3]
        if unit == "µs":
            prm = int(prm * 1000)
        elif unit == "ns":
            prm = int(prm * (1000 if code == 11 else 1))   # bit time sent in ps
        else:
            prm = int(prm)
        return P.GenConfig(
            run=run, start_code=self.sc.value(), n_slots=self.slots.value(),
            break_ns=int(self.brk.value() * 1000), mab_ns=int(self.mab.value() * 1000),
            bit_ps=int(self.bit.value() * 1000), interslot_ns=int(self.gap.value() * 1000),
            period_ns=int(1e9 / self.rate.value()), stop_bits=[2, 1, 0][self.stop.currentIndex()],
            jitter_ns=int(self.jitter.value() * 1000), fault=code,
            fault_every=self.every.value() if code else 0, fault_slot=self.fslot.value(),
            fault_param=prm, count=self.burst.value())

    def _preset(self, i):
        if i <= 0:
            return
        hz, slots, brk, mab, bit, gap, stop = PRESETS[self.preset.itemText(i)]
        for w, v in ((self.rate, hz), (self.slots, slots), (self.brk, brk), (self.mab, mab),
                     (self.bit, bit), (self.gap, gap)):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self.stop.setCurrentIndex({2: 0, 1: 1, 0: 2}[stop])
        self._changed()

    def _fault_changed(self):
        code = self.fault.currentData()
        _c, _n, pname, unit = P.FAULTS[code]
        self.fparam.setEnabled(bool(pname))
        self.fparam_label.setText(pname or "Value")
        self.fparam.setSuffix(f" {unit}" if unit and unit != "hex" else "")
        defaults = {2: 500, 4: 60, 5: 4, 6: 2000, 8: 0x17, 9: 256, 10: 0x80, 11: 4200}
        self.fparam.blockSignals(True)
        self.fparam.setDecimals(0 if unit in ("", "hex", "ns") else 1)
        self.fparam.setValue(defaults.get(code, 0))
        self.fparam.blockSignals(False)
        self.every.setEnabled(code != 0)
        self.fslot.setEnabled(code in (1, 2, 6, 7, 10))
        helps = {
            0: "No fault: clean DMX with the timing on the left.",
            1: "The stop bits of one slot are sent low, so receivers see a framing error.",
            2: "A short low pulse in the idle time after the slot. Tests glitch detection.",
            3: "The packet is not sent at all, so there is a gap in the refresh.",
            4: "This packet uses a different break length (e.g. 60 µs is too short).",
            5: "This packet uses a different MAB (e.g. 4 µs is too short).",
            6: "A long mark after the slot (inter-slot time).",
            7: "A new break starts right after the slot, cutting the packet short.",
            8: "This packet uses another start code (0x17 text, 0xCC RDM, 0x91 manufacturer…).",
            9: "This packet has a different slot count. 1 in 2 looks like two sources fighting.",
            10: "One channel is XORed for one packet, so it flickers.",
            11: "This packet is sent at a different bit time.",
        }
        self.fault_help.setText(helps.get(code, ""))
        self._changed()

    def _update_info(self):
        c = self.config()
        pkt_us = (c.break_ns + c.mab_ns) / 1000 + (c.n_slots + 1) * (11 * c.bit_ps / 1e6) + \
            c.n_slots * c.interslot_ns / 1000
        per_us = c.period_ns / 1000
        msgs = [f"Packet length {pkt_us / 1000:.2f} ms."]
        if pkt_us > per_us:
            msgs.append(f"Longer than the period, so the real rate is about {1e6 / pkt_us:.1f} Hz.")
        bad = []
        if c.break_ns < 88_000:
            bad.append("break < 88 µs")
        if c.mab_ns < 8_000:
            bad.append("MAB < 8 µs")
        if not 3920_000 <= c.bit_ps <= 4080_000:
            bad.append("bit time outside 3920-4080 ns")
        if c.stop_bits < 2:
            bad.append("missing stop bit")
        if c.n_slots > 512:
            bad.append("over 512 slots")
        if max(pkt_us, per_us) > 1_250_000:
            bad.append("refresh slower than 0.8 Hz")
        if bad:
            msgs.append("Out of spec: " + ", ".join(bad) + ".")
        self.timing_info.setText(" ".join(msgs))

    # ------------------------------------------------------------ sending
    def _changed(self, *_):
        self._update_info()
        if self.running:
            self.debounce.start()

    def _toggle_run(self, on):
        self.running = on
        self.btn_run.setText("Stop sending" if on else "Start sending")
        self._send_levels()
        self._apply()
        if on and self.pattern.currentIndex() in (1, 2):
            self.level_timer.start()
        else:
            self.level_timer.stop()
        self.log("Generator " + ("started" if on else "stopped"))

    def _apply(self):
        self.send(P.cmd_gen_config(self.config()))

    def _apply_rdm(self):
        try:
            uid = int(self.rdm_uid.text().replace(":", ""), 16)
        except ValueError:
            uid = 0x7A70_00000099
        cfg = P.RdmResponderConfig(
            enable=int(self.rdm_on.isChecked()), uid=uid, start_address=self.rdm_addr.value(),
            footprint=self.rdm_fp.value(), mode=self.rdm_mode.currentIndex(),
            delay_us=self.rdm_delay.value(), label=self.rdm_label.text())
        self.send(P.cmd_gen_rdm(cfg))
        self.log(f"Fake RDM device {'on' if cfg.enable else 'off'}: {self.rdm_uid.text()}, "
                 f"{P.RDM_MODES[cfg.mode]}")

    def _levels(self) -> bytes:
        p = self.pattern.currentIndex()
        lvl = self.level.value()
        if p == 0:
            return bytes([lvl]) * 512
        if p == 1:
            v = int(127.5 + 127.5 * math.sin(self.phase * 2 * math.pi))
            return bytes([v]) * 512
        if p == 2:
            pos = int(self.phase * 16) % 16
            return bytes(lvl if (ch % 16) == pos else 0 for ch in range(512))
        if p == 3:
            return bytes((ch + 1) & 0xFF for ch in range(512))
        if p == SPREADS:
            return self._spread_out
        return bytes(0 if ch % 2 else 255 for ch in range(512))

    # ------------------------------------------------------------ spreads
    def _pattern_changed(self, *_):
        sp = self.pattern.currentIndex() == SPREADS
        self.spread_box.setVisible(sp)
        self.level.setEnabled(self.pattern.currentIndex() in (0, 2))
        self.speed.setEnabled(self.pattern.currentIndex() in (1, 2))

    def add_spread(self, start=None, end=None, v0=0, v1=255):
        """Add a row. With no addresses, it starts just after the highest spread so far."""
        if start is None:
            used = [s.hi for s in self.spreads()]
            start = min(512, max(used, default=0) + 1)
            end = min(512, start + 15)
        r = self.spread_table.rowCount()
        self.spread_table.insertRow(r)
        for c, (lo, hi, val) in enumerate(((1, 512, start), (1, 512, end), (0, 255, v0),
                                           (0, 255, v1))):
            w = spin(lo, hi, val)
            w.valueChanged.connect(self._spreads_changed)
            self.spread_table.setCellWidget(r, c, w)
        self._spreads_changed()

    def _remove_spreads(self):
        rows = sorted({i.row() for i in self.spread_table.selectedIndexes()}, reverse=True)
        if not rows and self.spread_table.rowCount():
            rows = [self.spread_table.rowCount() - 1]
        for r in rows:
            self.spread_table.removeRow(r)
        self._spreads_changed()

    def _clear_spreads(self):
        self.spread_table.setRowCount(0)
        self._spreads_changed()

    def spreads(self) -> list[S.Spread]:
        t = self.spread_table
        return [S.Spread(*(t.cellWidget(r, c).value() for c in range(len(SPREAD_COLS))))
                for r in range(t.rowCount())]

    def set_spreads(self, spreads):
        self.spread_table.setRowCount(0)
        for s in spreads:
            self.add_spread(s.start_addr, s.end_addr, s.start_value, s.end_value)
        self._spreads_changed()

    def _spreads_changed(self, *_):
        sp = self.spreads()
        bad = S.problems(sp)
        for r in range(self.spread_table.rowCount()):
            style = "background: #f4c7c3" if r in bad else ""
            for c in range(len(SPREAD_COLS)):
                self.spread_table.cellWidget(r, c).setStyleSheet(style)
        if bad:
            self.spread_msg.setStyleSheet("color: #c33")
            self.spread_msg.setText("Not sent, output unchanged. " + "; ".join(
                f"Spread {i + 1} {why}" for i, why in sorted(bad.items())) + ".")
            return
        self._spread_out = S.render(sp)
        n = sum(s.hi - s.lo + 1 for s in sp)
        self.spread_msg.setStyleSheet("color: gray")
        self.spread_msg.setText(f"{len(sp)} spread(s), {n} channel(s) set." if sp
                                else "No spreads: all channels 0.")
        if self.pattern.currentIndex() == SPREADS:
            self._levels_changed()

    # ------------------------------------------------------------ levels
    def _send_levels(self):
        data = self._levels()
        for off in range(0, 512, 256):
            self.send(P.cmd_gen_levels(1 + off, data[off:off + 256]))

    def _levels_changed(self):
        if self.running:
            self._send_levels()
            if self.pattern.currentIndex() in (1, 2):
                self.level_timer.start()
            else:
                self.level_timer.stop()

    def _animate(self):
        self.phase += self.speed.value() * self.level_timer.interval() / 1000
        self._send_levels()

    def show_status(self, gs: P.GenStatus):
        if gs.refused == 1:
            txt = "Refused: another controller is on the line (tick 'Allow on a busy line')"
            if self.running:
                self.btn_run.setChecked(False)
        elif gs.refused == 3:
            txt = "Refused: playback is running (stop it in Playback first)"
            if self.running:
                self.btn_run.setChecked(False)
        elif gs.refused == 2:
            txt = "Refused: the analyser rejected these settings"
        else:
            txt = (f"{'Sending' if gs.running else 'Stopped'}   packets {gs.packets_sent:,}   "
                   f"faults {gs.faults_sent:,}")
            if gs.responder_on:
                txt += (f"   |   fake RDM device: {gs.rdm_requests:,} requests, "
                        f"{gs.rdm_replies:,} replies" + (", muted" if gs.muted else "") +
                        (", IDENTIFY on" if gs.identify else ""))
                if gs.rdm_seen >= 0:
                    # RDM heard on the line vs handed to the fake device: tells a
                    # decode problem apart from a hand-over problem on the bench
                    txt += f"   (RDM heard {gs.rdm_seen:,}"
                    if gs.rdm_missed:
                        txt += f", {gs.rdm_missed:,} closed too late"
                    txt += ")"
            if self.running and not gs.running and self.mode.currentIndex() == 1:
                self.btn_run.setChecked(False)
        self.status.setText(txt)


class LinePanel(QWidget):
    """Line health while the analyser drives the line (generator or playback)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(330)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(QLabel("<b>Line check while sending</b> (A/B voltages)"))
        self.line_light = QLabel("Not sending")
        self.line_light.setAlignment(Qt.AlignCenter)
        self.line_light.setMinimumHeight(30)
        self.line_light.setStyleSheet("background: #888; color: white; border-radius: 5px; "
                                      "font-weight: bold;")
        v.addWidget(self.line_light)
        self.line_vals = QLabel("")
        self.line_vals.setWordWrap(True)
        v.addWidget(self.line_vals)
        self.line_msgs = QLabel("")
        self.line_msgs.setWordWrap(True)
        v.addWidget(self.line_msgs)
        self.line_plot = pg.PlotWidget()
        self.line_plot.setMinimumHeight(110)
        self.line_plot.setLabel("left", "A−B", "V")
        self.line_plot.showGrid(x=True, y=True, alpha=0.3)
        self.line_plot.addLine(y=1.5, pen=pg.mkPen((230, 160, 30), style=Qt.DashLine))
        self.line_plot.addLine(y=0.2, pen=pg.mkPen((220, 60, 60), style=Qt.DashLine))
        self.c_davg = self.line_plot.plot(pen=pg.mkPen((90, 200, 120), width=2))
        self.c_dmin = self.line_plot.plot(pen=pg.mkPen((220, 60, 60)))
        v.addWidget(self.line_plot, 1)
        demo = QHBoxLayout()
        self.demo_label = QLabel("Demo: simulate")
        self.demo_fault = QComboBox()
        self.demo_fault.addItems(["Healthy line", "No terminator", "Heavy load", "A-B short",
                                  "Short to ground", "Another driver"])
        demo.addWidget(self.demo_label)
        demo.addWidget(self.demo_fault, 1)
        v.addLayout(demo)
        self.demo_sim = None
        self.demo_fault.currentIndexChanged.connect(self._demo_fault)
        self.set_demo(None)

    def set_demo(self, sim):
        self.demo_sim = sim
        self.demo_label.setVisible(sim is not None)
        self.demo_fault.setVisible(sim is not None)
        if sim is not None:
            self._demo_fault(self.demo_fault.currentIndex())

    def _demo_fault(self, i):
        if self.demo_sim is not None:
            self.demo_sim.line_fault = ["ok", "open", "heavy", "short", "gnd", "contention"][i]

    def update_line(self, an):
        colors = {"ok": "#3caa5a", "warning": "#e6a01e", "error": "#dc3c3c"}
        sending = an.transmitting
        if not an.tx_hist or an.tx_state is None:
            self.line_light.setText("Line check starts when sending" if not sending
                                    else "Waiting for line readings…")
            self.line_light.setStyleSheet("background: #888; color: white; border-radius: 5px; "
                                          "font-weight: bold;")
            return
        state, load, found = an.tx_state
        t, tl = an.tx_hist[-1]
        stale = not sending
        text = {"ok": "Line OK", "warning": "Line warning", "error": "LINE FAULT",
                "unknown": "No idle readings"}.get(state, state)
        if stale:
            text += " (last reading, not sending now)"
        col = "#888" if stale else colors.get(state, "#888")
        self.line_light.setText(text)
        self.line_light.setStyleSheet(f"background: {col}; color: white; border-radius: 5px; "
                                      "font-weight: bold;")
        self.line_vals.setText(
            f"While holding mark: A {tl.a_mark / 1000:.2f} V, B {tl.b_mark / 1000:.2f} V, "
            f"A−B {tl.d_mark_avg / 1000:.2f} V (min {tl.d_mark_min / 1000:.2f}, max "
            f"{tl.d_mark_max / 1000:.2f}). Load: {load or '–'}.")
        self.line_msgs.setText("<br>".join(
            f"<b style='color:{colors[s]}'>{title}</b>: {detail}" for s, _k, title, detail in found)
            or "No problems: levels match what the analyser is driving.")
        hist = list(an.tx_hist)[-600:]
        ts = np.array([h[0] for h in hist])
        self.c_davg.setData(ts, np.array([h[1].d_mark_avg for h in hist], float) / 1000)
        self.c_dmin.setData(ts, np.array([h[1].d_mark_min for h in hist], float) / 1000)
