"""Emulation > Console: a simple live DMX desk using the analyser as the output."""
from __future__ import annotations

import json
import os
import re
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from . import protocol as P

PAGE = 24
N_SCENES = 8


class Fader(QWidget):
    changed = Signal(int, int)       # channel, value
    flash = Signal(int, bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.ch = 1
        v = QVBoxLayout(self)
        v.setContentsMargins(1, 1, 1, 1)
        v.setSpacing(2)
        self.val = QLabel("0")
        self.val.setAlignment(Qt.AlignCenter)
        self.slider = QSlider(Qt.Vertical)
        self.slider.setRange(0, 255)
        self.slider.setMinimumHeight(160)
        self.slider.valueChanged.connect(self._moved)
        self.btn = QPushButton("F")
        self.btn.setToolTip("Flash: full while held")
        self.btn.setMaximumWidth(34)
        self.btn.pressed.connect(lambda: self.flash.emit(self.ch, True))
        self.btn.released.connect(lambda: self.flash.emit(self.ch, False))
        self.label = QLabel("1")
        self.label.setAlignment(Qt.AlignCenter)
        for w in (self.val, self.slider, self.btn, self.label):
            v.addWidget(w, 0, Qt.AlignHCenter)

    def set_channel(self, ch, value):
        self.ch = ch
        self.label.setText(str(ch))
        self.slider.blockSignals(True)
        self.slider.setValue(value)
        self.slider.blockSignals(False)
        self.val.setText(str(value))

    def _moved(self, v):
        self.val.setText(str(v))
        self.changed.emit(self.ch, v)


def parse_command(cmd: str, levels: bytearray) -> str:
    """Tiny command line: '1-10 @ 50%', '5 @ full', '1,3,5 @ 128', 'all @ 0', '12 @ +10'."""
    m = re.fullmatch(r"\s*(all|[\d,\s\-]+?)\s*@\s*(full|out|[+-]?\d+%?)\s*", cmd, re.I)
    if not m:
        return "Use e.g.  1-10 @ 50%   5 @ full   1,3,5 @ 128   all @ 0   12 @ +10"
    who, what = m.group(1).lower(), m.group(2).lower()
    if who == "all":
        chans = list(range(1, 513))
    else:
        chans = []
        for part in who.split(","):
            part = part.strip()
            if not part:
                continue
            if "-" in part:
                a, b = (int(x) for x in part.split("-", 1))
                chans += list(range(min(a, b), max(a, b) + 1))
            else:
                chans.append(int(part))
    chans = [c for c in chans if 1 <= c <= 512]
    rel = what[0] in "+-"
    for c in chans:
        if what == "full":
            v = 255
        elif what == "out":
            v = 0
        else:
            num = int(what.rstrip("%"))
            val = int(num * 255 / 100 + (0.5 if num >= 0 else -0.5)) if what.endswith("%") else num
            v = levels[c] + val if rel else val
        levels[c] = max(0, min(255, v))
    return f"Set {len(chans)} channel(s)"


class ConsoleTab(QWidget):
    def __init__(self, send, log, parent=None):
        super().__init__(parent)
        self.send = send
        self.log = log
        self.levels = bytearray(513)          # what the user set (index 1..512)
        self.flashing: set[int] = set()
        self.scenes: dict[int, bytes] = {}
        self.fade = None                      # (start levels, target, t0, duration)
        self.live = False
        self.last_sent = None
        self._build()
        self.timer = QTimer(self, interval=23)
        self.timer.timeout.connect(self._tick)
        self.set_connected(False)

    def _build(self):
        root = QVBoxLayout(self)
        top = QHBoxLayout()
        self.btn_live = QPushButton("Go live")
        self.btn_live.setCheckable(True)
        self.btn_live.setMinimumWidth(120)
        self.btn_live.toggled.connect(self._set_live)
        top.addWidget(self.btn_live)
        top.addWidget(QLabel("Channels"))
        self.slots = QSpinBox()
        self.slots.setRange(1, 512)
        self.slots.setValue(512)
        top.addWidget(self.slots)
        top.addWidget(QLabel("Refresh"))
        self.rate = QDoubleSpinBox(decimals=0, minimum=1, maximum=44, value=40, suffix=" Hz")
        top.addWidget(self.rate)
        self.force = QCheckBox("Allow on a busy line")
        top.addWidget(self.force)
        self.blackout = QPushButton("Blackout")
        self.blackout.setCheckable(True)
        self.blackout.setStyleSheet("QPushButton:checked { background: #c33; color: white; }")
        top.addWidget(self.blackout)
        top.addStretch(1)
        self.status = QLabel("")
        top.addWidget(self.status)
        root.addLayout(top)

        body = QHBoxLayout()
        # master
        mv = QVBoxLayout()
        mv.addWidget(QLabel("Master"), 0, Qt.AlignHCenter)
        self.master = QSlider(Qt.Vertical)
        self.master.setRange(0, 255)
        self.master.setValue(255)
        self.master.setMinimumHeight(160)
        self.master_val = QLabel("100%")
        self.master.valueChanged.connect(
            lambda v: self.master_val.setText(f"{round(v * 100 / 255)}%"))
        mv.addWidget(self.master_val, 0, Qt.AlignHCenter)
        mv.addWidget(self.master, 1, Qt.AlignHCenter)
        body.addLayout(mv)
        # faders
        fv = QVBoxLayout()
        page = QHBoxLayout()
        self.btn_prev = QPushButton("◀")
        self.btn_next = QPushButton("▶")
        self.page_label = QLabel("")
        self.btn_prev.clicked.connect(lambda: self._page(-1))
        self.btn_next.clicked.connect(lambda: self._page(1))
        page.addWidget(self.btn_prev)
        page.addWidget(self.page_label)
        page.addWidget(self.btn_next)
        page.addStretch(1)
        fv.addLayout(page)
        fl = QHBoxLayout()
        self.faders = []
        for _i in range(PAGE):
            f = Fader()
            f.changed.connect(self._fader)
            f.flash.connect(self._flash)
            fl.addWidget(f)
            self.faders.append(f)
        fv.addLayout(fl, 1)
        body.addLayout(fv, 1)
        root.addLayout(body, 1)
        self.first = 1
        self._page(0)

        cmd = QHBoxLayout()
        cmd.addWidget(QLabel("Command"))
        self.cmd = QLineEdit()
        self.cmd.setPlaceholderText("e.g.  1-10 @ 50%    5 @ full    1,3,5 @ 128    all @ 0    12 @ +10")
        self.cmd.returnPressed.connect(self._command)
        cmd.addWidget(self.cmd, 1)
        self.cmd_msg = QLabel("")
        cmd.addWidget(self.cmd_msg)
        root.addLayout(cmd)

        sc = QGridLayout()
        sc.addWidget(QLabel("Scenes (click to recall, Shift+click to store)"), 0, 0, 1, N_SCENES)
        self.scene_btns = []
        for i in range(N_SCENES):
            b = QPushButton(f"Scene {i + 1}\n(empty)")
            b.setMinimumHeight(44)
            b.clicked.connect(lambda _c=False, k=i: self._scene(k))
            sc.addWidget(b, 1, i)
            self.scene_btns.append(b)
        row = QHBoxLayout()
        row.addWidget(QLabel("Fade time"))
        self.fade_s = QDoubleSpinBox(decimals=1, minimum=0, maximum=60, value=1.0, suffix=" s")
        row.addWidget(self.fade_s)
        b_save = QPushButton("Save show…")
        b_save.clicked.connect(self._save)
        b_load = QPushButton("Load show…")
        b_load.clicked.connect(self._load)
        b_clear = QPushButton("Clear all")
        b_clear.clicked.connect(lambda: self._set_all(bytearray(513)))
        for w in (b_save, b_load, b_clear):
            row.addWidget(w)
        row.addStretch(1)
        sc.addLayout(row, 2, 0, 1, N_SCENES)
        root.addLayout(sc)

    # ------------------------------------------------------------ helpers
    def set_connected(self, on):
        if not on and self.btn_live.isChecked():
            self.btn_live.setChecked(False)
        self.btn_live.setEnabled(on)
        self.status.setText("" if on else "Connect the analyser (or Demo) to go live")

    def _page(self, d):
        self.first = max(1, min(512 - PAGE + 1, self.first + d * PAGE))
        for i, f in enumerate(self.faders):
            ch = self.first + i
            f.set_channel(ch, self.levels[ch])
        self.page_label.setText(f"Channels {self.first}–{self.first + PAGE - 1}")

    def _fader(self, ch, v):
        self.levels[ch] = v
        self.fade = None

    def _flash(self, ch, on):
        (self.flashing.add if on else self.flashing.discard)(ch)

    def _set_all(self, lv):
        self.levels[:] = lv
        self._page(0)

    def _command(self):
        self.cmd_msg.setText(parse_command(self.cmd.text(), self.levels))
        self.fade = None
        self._page(0)

    def _scene(self, k):
        from PySide6.QtWidgets import QApplication
        if QApplication.keyboardModifiers() & Qt.ShiftModifier or k not in self.scenes:
            self.scenes[k] = bytes(self.levels)
            n = sum(1 for v in self.levels[1:] if v)
            self.scene_btns[k].setText(f"Scene {k + 1}\n{n} ch")
            self.cmd_msg.setText(f"Stored scene {k + 1}")
            return
        dur = self.fade_s.value()
        if dur <= 0:
            self._set_all(bytearray(self.scenes[k]))
        else:
            self.fade = (bytes(self.levels), self.scenes[k], time.time(), dur)
        self.cmd_msg.setText(f"Scene {k + 1}")

    def _save(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save show", os.path.expanduser("~/show.json"),
                                              "Show (*.json)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"levels": list(self.levels[1:]),
                           "scenes": {str(k): list(v[1:]) for k, v in self.scenes.items()}}, f)

    def _load(self):
        path, _ = QFileDialog.getOpenFileName(self, "Load show", os.path.expanduser("~"),
                                              "Show (*.json)")
        if not path:
            return
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        self._set_all(bytearray([0] + d.get("levels", [])[:512] + [0] * 512)[:513])
        self.scenes = {int(k): bytes([0] + v[:512]) for k, v in d.get("scenes", {}).items()}
        for k, b in enumerate(self.scene_btns):
            b.setText(f"Scene {k + 1}\n" + (f"{sum(1 for v in self.scenes[k][1:] if v)} ch"
                                            if k in self.scenes else "(empty)"))

    def output(self) -> bytes:
        """Levels actually sent (master, flash, blackout applied), channels 1..512."""
        if self.blackout.isChecked():
            return bytes(512)
        m = self.master.value()
        out = bytearray(round(v * m / 255) for v in self.levels[1:])
        for ch in self.flashing:
            out[ch - 1] = 255
        return bytes(out)

    # ------------------------------------------------------------ live output
    def _set_live(self, on):
        self.live = on
        self.btn_live.setText("LIVE – stop" if on else "Go live")
        self.btn_live.setStyleSheet("background: #2a8; color: white;" if on else "")
        self.last_sent = None
        cfg = P.GenConfig(run=(P.GEN_RUN | (P.GEN_FORCE if self.force.isChecked() else 0))
                          if on else 0, n_slots=self.slots.value(), break_ns=176_000,
                          mab_ns=16_000, period_ns=int(1e9 / self.rate.value()))
        if on:
            self._send_levels(force=True)
        self.send(P.cmd_gen_config(cfg))
        (self.timer.start if on else self.timer.stop)()
        self.log("Console " + ("live" if on else "stopped"))

    def _send_levels(self, force=False):
        out = self.output()
        if force or out != self.last_sent:
            self.send(P.cmd_gen_levels(1, out))
            self.last_sent = out

    def _tick(self):
        if self.fade:
            a, b, t0, dur = self.fade
            k = min(1.0, (time.time() - t0) / dur)
            self.levels[:] = bytes(round(x + (y - x) * k) for x, y in zip(a, b))
            if k >= 1:
                self.fade = None
            self._page(0)
        if self.live:
            self._send_levels()

    def show_status(self, gs: P.GenStatus):
        if not self.live:
            return
        if gs.refused == 1:
            self.status.setText("Refused: another controller is on the line")
            self.btn_live.setChecked(False)
        elif gs.refused == 3:
            self.status.setText("Refused: playback is running")
            self.btn_live.setChecked(False)
        elif gs.refused == 4:
            self.status.setText("Refused: the fake RDM device is on (stop it in the RDM device tab)")
            self.btn_live.setChecked(False)
        else:
            self.status.setText(f"Sending, {gs.packets_sent:,} packets")
