"""The 'Update firmware' window: one button reboots the analyser, flashes it and reconnects."""
from __future__ import annotations

import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout,
)

from . import firmware as F
from . import protocol as P
from .sources import SerialSource, list_ports

DRIVE_TIMEOUT = 20.0
PORT_TIMEOUT = 25.0


class FirmwareDialog(QDialog):
    def __init__(self, mw, parent=None):
        super().__init__(parent or mw)
        self.mw = mw
        self.setWindowTitle("Update analyser firmware")
        self.setMinimumWidth(520)
        self.uf2 = None
        self.state = "idle"
        self.t0 = 0.0
        self.port = None
        lay = QVBoxLayout(self)
        self.info = QLabel("")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        lay.addWidget(self.progress)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        row = QHBoxLayout()
        self.btn_update = QPushButton("Update")
        self.btn_update.setDefault(True)
        self.btn_update.clicked.connect(lambda: self.start(None))
        self.btn_file = QPushButton("Flash from file…")
        self.btn_file.clicked.connect(self.from_file)
        self.btn_close = QPushButton("Close")
        self.btn_close.clicked.connect(self.close)
        row.addWidget(self.btn_update)
        row.addWidget(self.btn_file)
        row.addStretch(1)
        row.addWidget(self.btn_close)
        lay.addLayout(row)
        self.timer = QTimer(self, interval=300)
        self.timer.timeout.connect(self._step)
        self._describe()

    # ------------------------------------------------------------ text
    def _describe(self):
        b = F.bundled()
        h = self.mw.an.hello
        dev = F.fmt(tuple(h.fw_version)) if h else None
        drives = F.bootsel_drives()
        lines = []
        if b:
            lines.append(f"Firmware in this app: <b>{F.fmt(b[1])}</b>")
        else:
            lines.append("This copy of the app has no firmware packed in (a development run). "
                         "Use <b>Flash from file…</b> with a DMXAnalyser.uf2 from GitHub.")
        if h and self.mw.source is not None and not getattr(self.mw.source, "sim", None):
            lines.append(f"Analyser connected: firmware <b>{dev}</b>")
            if b and b[1] and tuple(h.fw_version) == b[1]:
                lines.append("It is already up to date. You can still flash it again.")
        elif drives:
            lines.append(f"An analyser in update mode was found at <b>{drives[0]}</b>. "
                         "Press Update to flash it.")
        else:
            lines.append("No analyser connected. Connect it first, or hold the BOOT button "
                         "while plugging it in so it shows up as a USB drive.")
        self.info.setText("<br><br>".join(lines))
        self.btn_update.setEnabled(bool(b) and self.state == "idle")

    # ------------------------------------------------------------ flow
    def from_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Firmware file", "", "UF2 firmware (*.uf2)")
        if path:
            self.start(path)

    def start(self, path):
        path = path or (F.bundled() or (None,))[0]
        if not path:
            return
        why = F.check_uf2(path)
        if why:
            self.status.setText(f"Can't use that file: {why}.")
            return
        self.uf2 = path
        self.btn_update.setEnabled(False)
        self.btn_file.setEnabled(False)
        self.progress.setValue(0)
        src = self.mw.source
        self.port = getattr(src, "port", None) if isinstance(src, SerialSource) else None
        if src is not None and not getattr(src, "sim", None) and F.bootsel_drives() == []:
            self.status.setText("Restarting the analyser into update mode…")
            self.mw._send(P.cmd_reboot_bootsel())
            QTimer.singleShot(300, lambda: self.mw.disconnect_source())
        else:
            if src is not None:
                self.mw.disconnect_source()
            self.status.setText("Looking for the analyser's update drive…")
        self.state = "wait_drive"
        self.t0 = time.monotonic()
        self.timer.start()

    def _step(self):
        now = time.monotonic()
        if self.state == "wait_drive":
            drives = F.bootsel_drives()
            if drives:
                self.state = "copying"
                self.status.setText(f"Writing firmware to {drives[0]}…")
                try:
                    F.copy_uf2(self.uf2, drives[0], lambda f: self.progress.setValue(int(f * 100)))
                except OSError as e:
                    self._fail(f"Copy failed: {e}")
                    return
                self.progress.setValue(100)
                self.status.setText("Written. Waiting for the analyser to restart…")
                self.state = "wait_port"
                self.t0 = now
            elif now - self.t0 > DRIVE_TIMEOUT:
                self._fail("The update drive did not appear. Unplug the analyser, hold its BOOT "
                           "button while plugging it back in, then press Update again.")
        elif self.state == "wait_port":
            ports = [d for d, _desc, pico in list_ports() if pico]
            if self.port in ports or (ports and now - self.t0 > 3):
                port = self.port if self.port in ports else ports[0]
                if now - self.t0 < 1.5:
                    return          # let Windows finish enumerating it
                try:
                    self.mw._start_source(SerialSource(port))
                    self.mw.port_box.setCurrentIndex(max(0, self.mw.port_box.findData(port)))
                except Exception as e:  # noqa: BLE001
                    self._fail(f"Flashed, but could not reconnect to {port}: {e}")
                    return
                self.state = "verify"
                self.t0 = now
                self.status.setText(f"Reconnected on {port}. Checking the version…")
            elif now - self.t0 > PORT_TIMEOUT:
                self._fail("Flashed, but the analyser did not come back as a serial port. "
                           "Unplug it and plug it back in.")
        elif self.state == "verify":
            h = self.mw.an.hello
            if h:
                b = F.bundled()
                want = b[1] if b and self.uf2 == b[0] else None
                got = tuple(h.fw_version)
                if want and got != want:
                    self._fail(f"The analyser reports {F.fmt(got)}, expected {F.fmt(want)}.")
                    return
                self._done(f"Done. The analyser is running firmware {F.fmt(got)}.")
            elif now - self.t0 > 5:
                self._done("Flashed and reconnected (the analyser has not reported its version "
                           "yet).")

    def _fail(self, text):
        self.timer.stop()
        self.state = "idle"
        self.status.setText(text)
        self.btn_file.setEnabled(True)
        self._describe()
        self.mw.log(f"Firmware update: {text}")

    def _done(self, text):
        self.timer.stop()
        self.state = "idle"
        self.status.setText(text)
        self.btn_file.setEnabled(True)
        self._describe()
        self.mw.log(f"Firmware update: {text}")

    def closeEvent(self, e):
        if self.state == "copying":
            e.ignore()
            return
        self.timer.stop()
        self.state = "idle"
        super().closeEvent(e)
