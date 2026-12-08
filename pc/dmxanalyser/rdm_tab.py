"""Emulation > RDM device: the analyser pretends to be an RDM fixture and answers an
RDM controller on the line (discovery, DEVICE_INFO, labels, address, identify), with
selectable faults. Independent of the generator: it listens, and only drives the
line for its own replies, so it can't run while the analyser is sending DMX."""
from __future__ import annotations

import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox,
    QVBoxLayout, QWidget,
)

from . import protocol as P

DEFAULT_UID = "7A70:00000099"
SETTLE_S = 0.4      # ignore device status this long after sending (it may predate the change)


def _spin(lo, hi, val, step=1, suffix=""):
    w = QSpinBox()
    w.setRange(lo, hi)
    w.setValue(val)
    w.setSingleStep(step)
    if suffix:
        w.setSuffix(" " + suffix)
    w.setKeyboardTracking(False)
    return w


class RdmDeviceTab(QWidget):
    def __init__(self, send, log, parent=None):
        super().__init__(parent)
        self.send = send
        self.log = log
        self.connected = False
        self.dev_on = False        # what the analyser last reported
        self.sent_at = 0.0
        self.gen_running = False   # generator / console sending
        self.playing = False       # playback sending
        self._build()
        self.debounce = QTimer(self, singleShot=True, interval=250)
        self.debounce.timeout.connect(self._apply)
        self.set_connected(False)

    # ------------------------------------------------------------ layout
    def _build(self):
        root = QVBoxLayout(self)
        info = QLabel(
            "The analyser pretends to be an RDM fixture, so an RDM controller on the line can "
            "discover it, read it and set it up. It listens all the time and only drives the line "
            "for its own replies. The analyser has one RS-485 chip, so this can't run while it "
            "is sending DMX: stop the Generator, Console and Playback first. Connect it to the "
            "controller's output, and leave the controller's own DMX running if you like.")
        info.setWordWrap(True)
        root.addWidget(info)

        run = QHBoxLayout()
        self.btn_on = QPushButton("Start fake device")
        self.btn_on.setCheckable(True)
        self.btn_on.setMinimumWidth(160)
        self.btn_on.toggled.connect(self._toggle)
        run.addWidget(self.btn_on)
        self.status = QLabel("Off")
        self.status.setWordWrap(True)
        run.addWidget(self.status, 1)
        root.addLayout(run)

        g = QGroupBox("Device (changes apply straight away)")
        g.setMaximumWidth(560)
        f = QFormLayout(g)
        self.uid = QLineEdit(DEFAULT_UID)
        self.uid.setInputMask("HHHH:HHHHHHHH")
        f.addRow("UID", self.uid)
        self.label = QLineEdit("Analyser test device")
        self.label.setMaxLength(32)
        f.addRow("Label", self.label)
        self.addr = _spin(1, 512, 1)
        f.addRow("DMX address", self.addr)
        self.fp = _spin(1, 512, 8)
        f.addRow("Footprint", self.fp)
        self.mode = QComboBox()
        self.mode.addItems(P.RDM_MODES)
        f.addRow("Behaviour", self.mode)
        self.delay = _spin(0, 10_000, 300, 50, "µs")
        self.delay.setToolTip("Reply delay. Spec: 176-2000 µs. Use 'Late reply' with >2000.")
        f.addRow("Reply delay", self.delay)
        root.addWidget(g)
        root.addStretch(1)

        for w in (self.uid, self.label):
            w.editingFinished.connect(self._changed)
        for w in (self.addr, self.fp, self.delay):
            w.valueChanged.connect(self._changed)
        self.mode.currentIndexChanged.connect(self._changed)

    # ------------------------------------------------------------ state
    def set_supported(self, ok: bool):
        if not ok:
            self.set_connected(False)
            self.status.setText("This analyser's firmware has no fake RDM device. Update the firmware.")

    def set_connected(self, on: bool):
        self.connected = on
        if on and self.btn_on.isChecked():
            self._apply()        # the analyser starts with the fake device off
        if not on:
            self.dev_on = False
        self._update()

    def busy(self) -> str:
        """Why the fake device can't start now ('' if it can)."""
        if self.gen_running:
            return "The analyser is sending DMX (Generator or Console). Stop it first."
        if self.playing:
            return "Playback is sending. Stop it first."
        return ""

    def _update(self):
        why = self.busy()
        on = self.btn_on.isChecked()
        self.btn_on.setText("Stop fake device" if on else "Start fake device")
        # It can always be stopped; it can only be started when the line is free.
        self.btn_on.setEnabled(self.connected and (on or not why))
        if not self.connected:
            self.status.setText("Connect the analyser to use the fake RDM device")
        elif not on and why:
            self.status.setText(why)
        elif not on:
            self.status.setText("Off")

    def _cfg(self) -> P.RdmResponderConfig:
        try:
            uid = int(self.uid.text().replace(":", ""), 16)
        except ValueError:
            uid = int(DEFAULT_UID.replace(":", ""), 16)
        return P.RdmResponderConfig(
            enable=int(self.btn_on.isChecked()), uid=uid, start_address=self.addr.value(),
            footprint=self.fp.value(), mode=self.mode.currentIndex(), delay_us=self.delay.value(),
            label=self.label.text())

    def _apply(self):
        if not self.connected:
            return
        self.send(P.cmd_gen_rdm(self._cfg()))
        self.sent_at = time.monotonic()

    def _changed(self, *_):
        if self.btn_on.isChecked():
            self.debounce.start()

    def _toggle(self, on: bool):
        self.debounce.stop()
        self._apply()
        self._update()
        if on:
            self.status.setText("Starting…")
        self.log(f"Fake RDM device {'on' if on else 'off'}: {self.uid.text()}, "
                 f"{P.RDM_MODES[self.mode.currentIndex()]}")

    def _set_button(self, on: bool):
        self.btn_on.blockSignals(True)
        self.btn_on.setChecked(on)
        self.btn_on.blockSignals(False)
        self._update()

    # ------------------------------------------------------------ from the analyser
    def show_status(self, gs: P.GenStatus):
        self.gen_running = bool(gs.running)
        self.dev_on = bool(gs.responder_on)
        if time.monotonic() - self.sent_at > SETTLE_S and self.btn_on.isChecked() != self.dev_on:
            # The analyser's word wins: it refuses to start while it is sending
            # (and older firmware doesn't say so), or it rebooted.
            self._set_button(self.dev_on)
            if not self.dev_on:
                self.status.setText("The analyser turned the fake device off. " + (self.busy() or ""))
                return
        if not self.dev_on:
            self._update()
            return
        txt = (f"On   requests {gs.rdm_requests:,}   replies {gs.rdm_replies:,}" +
               ("   muted" if gs.muted else "") + ("   IDENTIFY on" if gs.identify else ""))
        if gs.rdm_seen >= 0:
            # RDM heard on the line vs handed to the device: tells a decode
            # problem apart from a hand-over problem on the bench
            txt += f"   (RDM heard {gs.rdm_seen:,}"
            if gs.rdm_missed:
                txt += f", {gs.rdm_missed:,} closed too late"
            txt += ")"
        self.status.setText(txt)

    def show_play_status(self, st: P.PlayStatus):
        self.playing = st.state in (1, 2, 3)
        self._update()
