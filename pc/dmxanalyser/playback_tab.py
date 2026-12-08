"""Emulation > Playback: send a recording back out of the analyser, faults and all."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QProgressBar, QPushButton, QRadioButton, QVBoxLayout, QWidget,
)

from . import protocol as P
from .analysis import Analyzer
from .playback import RebuildOptions, load_recordings, runs_from_edges, runs_from_packets

CHUNK = 600              # runs per PLAY_RUNS frame
MAX_PER_TICK = 6000      # runs sent per 50 ms timer tick at most
ASSUMED_FIFO = 8000      # until the first PLAY_STATUS arrives


class PlaybackTab(QWidget):
    def __init__(self, send, log, get_tick_hz, parent=None):
        super().__init__(parent)
        self.send = send
        self.log = log
        self.get_tick_hz = get_tick_hz
        self.rec = None
        self.gen = None
        self.state = "idle"
        self.seq = 0
        self.sent_runs = 0
        self.sent_ticks = 0
        self.status: P.PlayStatus | None = None
        self.sent_at_status = 0
        self.loops = 0
        self._build()
        self.timer = QTimer(self, interval=50)
        self.timer.timeout.connect(self._pump)
        self.set_connected(False)

    # ------------------------------------------------------------ layout
    def _build(self):
        root = QVBoxLayout(self)
        info = QLabel("Play a recording (.dmxlog from Record or long-term logging) back out of the "
                      "analyser onto the line. <b>Exact</b> uses the raw edges captured with "
                      "'Raw edges' ticked, so every glitch and timing quirk comes back. "
                      "<b>Rebuilt</b> redraws each packet from its measured timing and data, with "
                      "its framing errors, glitches and odd breaks, or cleaned up if you prefer. "
                      "The analyser can't listen while it plays.")
        info.setWordWrap(True)
        root.addWidget(info)
        row = QHBoxLayout()
        self.btn_open = QPushButton("Open recording…")
        self.btn_open.clicked.connect(self.open)
        row.addWidget(self.btn_open)
        self.file_label = QLabel("No recording loaded")
        row.addWidget(self.file_label, 1)
        root.addLayout(row)
        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)

        g = QGroupBox("How to play it")
        f = QFormLayout(g)
        self.rb_exact = QRadioButton("Exact, from raw edges")
        self.rb_rebuilt = QRadioButton("Rebuilt from packets")
        self.rb_rebuilt.setChecked(True)
        m = QHBoxLayout()
        m.addWidget(self.rb_exact)
        m.addWidget(self.rb_rebuilt)
        m.addStretch(1)
        f.addRow("Source", m)
        self.keep_faults = QCheckBox("Keep faults (framing errors, glitches, short break/MAB, "
                                     "bit rate)")
        self.keep_faults.setChecked(True)
        f.addRow(self.keep_faults)
        self.include_rdm = QCheckBox("Include RDM traffic (requests and replies)")
        self.include_rdm.setChecked(False)
        self.include_rdm.setToolTip("Replaying replies onto a line with real RDM devices can "
                                    "confuse them. Off by default.")
        f.addRow(self.include_rdm)
        self.include_other = QCheckBox("Include other start codes")
        self.include_other.setChecked(True)
        f.addRow(self.include_other)
        rng = QHBoxLayout()
        self.start_s = QDoubleSpinBox(decimals=1, maximum=1e7, suffix=" s")
        self.end_s = QDoubleSpinBox(decimals=1, maximum=1e7, suffix=" s")
        rng.addWidget(QLabel("from"))
        rng.addWidget(self.start_s)
        rng.addWidget(QLabel("to"))
        rng.addWidget(self.end_s)
        rng.addStretch(1)
        f.addRow("Range", rng)
        self.loop = QCheckBox("Loop")
        self.force = QCheckBox("Allow on a busy line")
        lp = QHBoxLayout()
        lp.addWidget(self.loop)
        lp.addWidget(self.force)
        lp.addStretch(1)
        f.addRow(lp)
        root.addWidget(g)

        ctl = QHBoxLayout()
        self.btn_play = QPushButton("Play")
        self.btn_play.clicked.connect(self.play)
        self.btn_pause = QPushButton("Pause")
        self.btn_pause.setCheckable(True)
        self.btn_pause.toggled.connect(self.pause)
        self.btn_stop = QPushButton("Stop")
        self.btn_stop.clicked.connect(lambda: self.stop("Stopped"))
        for b in (self.btn_play, self.btn_pause, self.btn_stop):
            ctl.addWidget(b)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        ctl.addWidget(self.progress, 1)
        root.addLayout(ctl)
        self.play_label = QLabel("")
        root.addWidget(self.play_label)
        root.addStretch(1)
        self._buttons()

    def _buttons(self):
        loaded = self.rec is not None
        playing = self.state in ("playing", "paused", "draining")
        self.btn_play.setEnabled(loaded and not playing)
        self.btn_pause.setEnabled(playing)
        self.btn_stop.setEnabled(playing)
        self.btn_open.setEnabled(not playing)

    def set_supported(self, ok: bool):
        if not ok:
            self.set_connected(False)
            self.play_label.setText("This analyser's firmware has no playback. Update the firmware.")

    def set_connected(self, on: bool):
        if not on and self.state != "idle":
            self.stop("Disconnected", send=False)
        self.btn_play.setEnabled(on and self.rec is not None and self.state == "idle")
        self._connected = on

    # ------------------------------------------------------------ loading
    def open(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Open recording", os.path.expanduser("~"),
                                                "DMX analyser log (*.dmxlog)")
        if not paths:
            return
        self.load(sorted(paths))

    def load(self, paths):
        try:
            rec = load_recordings(paths)
        except Exception as e:  # noqa: BLE001
            self.summary.setText(f"Could not read: {e}")
            return
        self.rec = rec
        an = Analyzer()
        for p in rec.packets:
            an.feed(p, 0)
        errs = [i for i in an.sorted_issues() if i.severity in ("error", "warning")]
        cov = rec.edge_coverage()
        self.file_label.setText(", ".join(os.path.basename(p) for p in paths))
        dmx = an.sc_counts.get(0, 0)
        rdm = sum(v for k, v in an.sc_counts.items() if k in (0xCC, 0xFE, 0xAA))
        txt = (f"{rec.duration_s:,.1f} s, {len(rec.packets):,} packets ({dmx:,} DMX, {rdm:,} RDM). "
               f"Raw edges cover {cov * 100:.0f}% of it"
               + (f", {rec.edges_dropped:,} runs were dropped while recording" if rec.edges_dropped
                  else "") + ". ")
        txt += ("Faults in it: " + "; ".join(f"{i.title} ×{i.count}" for i in errs[:8])) if errs \
            else "No faults found in it."
        self.summary.setText(txt)
        self.rb_exact.setEnabled(cov > 0.05)
        self.rb_exact.setChecked(cov > 0.9)
        self.rb_rebuilt.setChecked(cov <= 0.9)
        self.end_s.setValue(rec.duration_s + 1)
        self.start_s.setValue(0)
        self.log(f"Loaded recording for playback: {len(rec.packets)} packets, "
                 f"{rec.duration_s:.1f} s")
        self._buttons()
        self.btn_play.setEnabled(getattr(self, "_connected", False))

    # ------------------------------------------------------------ playing
    def _new_gen(self):
        tick = self.get_tick_hz()
        if self.rb_exact.isChecked() and self.rb_exact.isEnabled():
            return runs_from_edges(self.rec, tick, self.start_s.value(), self.end_s.value(), CHUNK)
        o = RebuildOptions(include_rdm=self.include_rdm.isChecked(),
                           include_other_sc=self.include_other.isChecked(),
                           keep_faults=self.keep_faults.isChecked(),
                           start_s=self.start_s.value(), end_s=self.end_s.value())
        return runs_from_packets(self.rec, o, tick, CHUNK)

    def play(self):
        if self.rec is None:
            return
        self.gen = self._new_gen()
        self.state = "playing"
        self.seq = 0
        self.sent_runs = self.sent_ticks = 0
        self.sent_at_status = 0
        self.status = None
        self.loops = 0
        self.send(P.cmd_play_ctrl(P.PLAY_STOP))
        self._pump(prefill=True)
        self.send(P.cmd_play_ctrl(P.PLAY_START, prefill_ms=200, force=self.force.isChecked()))
        self.timer.start()
        self._buttons()
        self.log("Playback started")

    def pause(self, on):
        if self.state in ("playing", "paused"):
            self.state = "paused" if on else "playing"
            self.send(P.cmd_play_ctrl(P.PLAY_PAUSE if on else P.PLAY_START, prefill_ms=0,
                                      force=self.force.isChecked()))

    def stop(self, why="Stopped", send=True):
        if send:
            self.send(P.cmd_play_ctrl(P.PLAY_STOP))
        self.timer.stop()
        self.state = "idle"
        self.gen = None
        self.btn_pause.blockSignals(True)
        self.btn_pause.setChecked(False)
        self.btn_pause.blockSignals(False)
        self.play_label.setText(why)
        self._buttons()

    def _free(self) -> int:
        if self.status is None:
            return ASSUMED_FIFO - self.sent_runs
        return self.status.fifo_free - (self.sent_runs - self.sent_at_status)

    def _pump(self, prefill=False):
        if self.state not in ("playing", "paused") or self.gen is None:
            if self.state == "draining" and self.status and self.status.fifo_used == 0:
                self.stop("Finished")
            return
        budget = min(self._free(), MAX_PER_TICK)
        while budget >= CHUNK or (prefill and budget > 0):
            try:
                runs = next(self.gen)
            except StopIteration:
                if self.loop.isChecked():
                    self.loops += 1
                    self.gen = self._new_gen()
                    continue
                self.state = "draining"
                self.gen = None
                self.send(P.cmd_play_ctrl(P.PLAY_FINISH, prefill_ms=0))
                self._buttons()
                return
            self.seq = (self.seq + 1) & 0xFFFF
            for k in range(0, len(runs), CHUNK):
                part = runs[k:k + CHUNK]
                self.send(P.cmd_play_runs(self.seq, part))
                self.sent_runs += len(part)
                self.sent_ticks += sum(r & P.RUN_MAX for r in part)
            budget -= len(runs)
            if prefill and self.sent_runs >= ASSUMED_FIFO // 2:
                break

    def show_status(self, st: P.PlayStatus):
        self.status = st
        self.sent_at_status = self.sent_runs
        if st.state == 4:
            if getattr(self, "rdm_on", False):
                self.stop("Refused: the fake RDM device is on (stop it in the RDM device tab)",
                          send=False)
            else:
                self.stop("Refused: another controller is on the line (tick 'Allow on a busy line')",
                          send=False)
            return
        if self.state == "draining" and st.fifo_used == 0:
            self.stop("Finished")
            return
        tick = self.get_tick_hz()
        avg = self.sent_ticks / self.sent_runs if self.sent_runs else 0
        played_s = max(0.0, (self.sent_ticks - st.fifo_used * avg) / tick)
        span = max(0.1, min(self.end_s.value(), self.rec.duration_s if self.rec else 0) -
                   self.start_s.value())
        pos = played_s - self.loops * span
        self.progress.setValue(int(1000 * min(1.0, max(0.0, pos / span))))
        self.play_label.setText(
            f"{P.PlayStatus.STATES[st.state] if st.state < 5 else st.state}   "
            f"{pos:,.1f} / {span:,.1f} s" + (f"   loop {self.loops + 1}" if self.loop.isChecked()
                                             else "") +
            f"   buffer {st.fifo_used:,} runs" +
            (f"   underruns {st.underruns}" if st.underruns else ""))
