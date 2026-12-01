"""Main window of the DMX analyser PC app."""
from __future__ import annotations

import csv
import datetime as dt
import os
import sys
import time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QGridLayout, QLineEdit, QSpinBox,
    QHBoxLayout, QHeaderView, QLabel, QMainWindow, QMessageBox, QPlainTextEdit, QPushButton,
    QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QToolBar, QVBoxLayout, QWidget,
)

from . import __version__
from . import analysis as A
from . import protocol as P
from . import rdm as R
from .logger import LongLogger
from .playback_tab import PlaybackTab
from .sources import SerialSource, SimSource, list_ports, read_log
from .console_tab import ConsoleTab
from .investigate_tab import InvestigateTab
from . import firmware as FW
from .firmware_dialog import FirmwareDialog
from .standards_tab import StandardsTab
from .gen_tab import GeneratorTab, LinePanel
from .widgets import ChannelGrid

SEV_COLOR = {A.ERROR: QColor(220, 60, 60), A.WARNING: QColor(230, 160, 30),
             A.INFO: QColor(90, 150, 230)}
OK_COLOR = QColor(60, 170, 90)
LINK_TIMEOUT_S = 4.0   # no frame for this long = connection lost (STATUS comes every 1 s)


def fmt_num(v, digits=1, unit=""):
    if v is None or v in (float("inf"), float("-inf")):
        return "–"
    return f"{v:,.{digits}f}{unit}"


def ro_item(text, color=None, align=None):
    it = QTableWidgetItem(str(text))
    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
    if color is not None:
        it.setForeground(color)
    if align is not None:
        it.setTextAlignment(align)
    return it


def make_table(headers, stretch_last=True):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setAlternatingRowColors(True)
    t.horizontalHeader().setStretchLastSection(stretch_last)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    t.verticalHeader().setDefaultSectionSize(22)
    return t


# (label, stat key, unit, digits, spec text, (err_lo, warn_lo, warn_hi, err_hi))
TIMING_ROWS = [
    ("Refresh rate", "rate", "Hz", 1, "0.8 – 830 Hz", None),
    ("Packet period", "period", "ms", 2, "1.204 ms – 1.25 s", (1.204, None, None, 1250)),
    ("Break", "break", "µs", 1, "≥ 92 µs (rx ≥ 88)", (88, 92, None, None)),
    ("Mark after break", "mab", "µs", 1, "≥ 12 µs (rx ≥ 8)", (8, 12, None, 1e6)),
    ("Mark before break", "mbb", "µs", 1, "< 1 s", (None, None, None, 1e6)),
    ("Inter-slot time (max)", "gap_max", "µs", 1, "< 1 s", (None, None, None, 1e6)),
    ("Bit time", "bit", "ns", 0, "3920 – 4080 ns", (3920, None, None, 4080)),
    ("Slots", "slots", "", 0, "1 – 512", None),
    ("RDM break", "rdm_break", "µs", 1, "176 – 352 µs", (None, 176, 352, None)),
    ("RDM MAB", "rdm_mab", "µs", 1, "12 – 88 µs", (None, 11.88, 88, None)),
    ("RDM response time", "rdm_response", "µs", 0, "176 – 2000 µs", (None, 176, None, 2000)),
    ("Line differential", "diff", "V", 2, "≥ 1.5 V (rx ≥ 0.2)", (0.2, 1.5, None, None)),
    ("Common mode", "cm", "V", 2, "-7 – +12 V", (-7, -1, 6, 12)),
]


def judge(v, lim):
    if v is None or lim is None:
        return None
    elo, wlo, whi, ehi = lim
    if (elo is not None and v < elo) or (ehi is not None and v > ehi):
        return A.ERROR
    if (wlo is not None and v < wlo) or (whi is not None and v > whi):
        return A.WARNING
    return "ok"


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"DMX Analyser {__version__}")
        self.resize(1400, 860)
        self.an = A.Analyzer()
        self.source = None
        self.recorder: LongLogger | None = None
        self.reconnect_port = None      # port we lost and should get back
        self.auto_connect = True        # connect by itself when an analyser appears
        self.connected_shown = False    # "Connected" only once frames really arrive
        self.last_port_check = 0.0
        self.last_reconnect_try = 0.0
        self.last_log_periodic = 0.0
        self.paused = False
        self.last_status_t = 0
        self.sel_channel = 1
        pg.setConfigOptions(antialias=True)
        self._build_toolbar()
        self._build_tabs()
        self._build_status()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(50)
        self.ui_timer = QTimer(self)
        self.ui_timer.timeout.connect(self._refresh)
        self.ui_timer.start(250)
        self.port_timer = QTimer(self)
        self.port_timer.timeout.connect(self._auto_ports)
        self.port_timer.start(2000)
        self._refresh_ports()
        self.log("Ready. Plug in the analyser (it connects by itself), or press Demo to try the app.")

    # ------------------------------------------------------------ toolbar
    def _build_toolbar(self):
        tb = QToolBar("Main")
        tb.setMovable(False)
        self.addToolBar(tb)
        tb.addWidget(QLabel(" Port: "))
        self.port_box = QComboBox()
        self.port_box.setMinimumWidth(230)
        tb.addWidget(self.port_box)
        self.btn_connect = QPushButton("Connect")
        self.btn_connect.clicked.connect(self.toggle_connect)
        tb.addWidget(self.btn_connect)
        self.btn_demo = QPushButton("Demo")
        self.btn_demo.setToolTip("Run a simulated analyser with example faults")
        self.btn_demo.clicked.connect(self.start_demo)
        tb.addWidget(self.btn_demo)
        tb.addSeparator()
        self.chk_term = QCheckBox("Termination 120Ω")
        self.chk_term.setToolTip("Switch the analyser's 120 Ω terminator across A/B. "
                                 "Use only when the analyser is the last device on the line.")
        self.chk_bias = QCheckBox("RDM bias")
        self.chk_bias.setToolTip("Switch on line bias (needed for RDM when no controller biases the line)")
        self.chk_invert = QCheckBox("Invert A/B")
        self.chk_invert.setToolTip("Decode the signal inverted, for cables with A and B swapped")
        self.chk_edges = QCheckBox("Raw edges")
        self.chk_edges.setToolTip("Stream raw line edges for the Logic tab (more USB traffic)")
        for c in (self.chk_term, self.chk_bias, self.chk_invert, self.chk_edges):
            c.setEnabled(False)
            tb.addWidget(c)
        self.chk_term.toggled.connect(self._send_relays)
        self.chk_bias.toggled.connect(self._send_relays)
        self.chk_invert.toggled.connect(lambda on: self._send(P.cmd_set_invert(on)))
        self.chk_edges.toggled.connect(self._send_stream)
        tb.addSeparator()
        self.act_pause = QAction("Pause", self, checkable=True)
        self.act_pause.setShortcut(QKeySequence("Space"))
        self.act_pause.toggled.connect(self._set_pause)
        tb.addAction(self.act_pause)
        act_clear = QAction("Clear", self)
        act_clear.setShortcut(QKeySequence("Ctrl+L"))
        act_clear.triggered.connect(self.clear)
        tb.addAction(act_clear)
        tb.addSeparator()
        self.act_rec = QAction("Record / log…", self, checkable=True)
        self.act_rec.setToolTip("Record everything to disk, from a short capture to days of "
                                "long-term logging. Recordings can be played back in Emulation.")
        self.act_rec.toggled.connect(self.toggle_record)
        tb.addAction(self.act_rec)
        act_open = QAction("Open log…", self)
        act_open.setShortcut(QKeySequence.Open)
        act_open.triggered.connect(self.open_log)
        tb.addAction(act_open)
        act_export = QAction("Export…", self)
        act_export.setToolTip("Export problems, packets or RDM log to CSV")
        act_export.triggered.connect(self.export_csv)
        tb.addAction(act_export)
        tb.addSeparator()
        self.act_fw = QAction("Update firmware…", self)
        self.act_fw.setToolTip("Flash the firmware that comes with this app onto the analyser")
        self.act_fw.triggered.connect(self.update_firmware)
        tb.addAction(self.act_fw)

    def _build_status(self):
        sb = self.statusBar()
        self.st_conn = QLabel("Not connected")
        self.st_dev = QLabel("")
        self.st_counts = QLabel("")
        self.st_rec = QLabel("")
        sb.addWidget(self.st_conn)
        sb.addWidget(self.st_dev)
        sb.addPermanentWidget(self.st_rec)
        sb.addPermanentWidget(self.st_counts)

    # ------------------------------------------------------------ tabs
    def _build_tabs(self):
        # Two top-level areas: Analysis (listening) and Emulation (sending)
        self.main_tabs = QTabWidget()
        self.main_tabs.setDocumentMode(True)
        f = self.main_tabs.font()
        f.setPointSize(f.pointSize() + 2)
        f.setBold(True)
        self.main_tabs.tabBar().setFont(f)
        self.setCentralWidget(self.main_tabs)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._tab_overview(), "Overview")
        self.tabs.addTab(self._tab_channels(), "Channels")
        self.tabs.addTab(self._tab_timing(), "Timing")
        self.tabs.addTab(self._tab_rdm(), "RDM")
        self.tabs.addTab(self._tab_packets(), "Packets")
        self.tabs.addTab(self._tab_logic(), "Logic")
        self.tabs.addTab(self._tab_line(), "Line")
        self.standards_tab = StandardsTab(lambda: self.an)
        self.tabs.addTab(self.standards_tab, "Standards")
        self.investigate_tab = InvestigateTab(self._send, self.log, lambda: self.an)
        self.tabs.addTab(self.investigate_tab, "Investigate")
        self.tabs.addTab(self._tab_log(), "Log")
        self.gen_tab = GeneratorTab(self._send, self.log)
        self.play_tab = PlaybackTab(self._send, self.log, self._tick_hz)
        self.line_panel = LinePanel()
        self.emu = QSplitter(Qt.Horizontal)
        self.emu_tabs = QTabWidget()
        self.console_tab = ConsoleTab(self._send, self.log)
        self.emu_tabs.addTab(self.console_tab, "Console")
        self.emu_tabs.addTab(self.gen_tab, "Generator")
        self.emu_tabs.addTab(self.play_tab, "Playback")
        self.emu.addWidget(self.emu_tabs)
        self.emu.addWidget(self.line_panel)
        self.emu.setSizes([1050, 350])
        self.main_tabs.addTab(self.tabs, "Analysis")
        self.main_tabs.addTab(self.emu, "Emulation")
        self.main_tabs.currentChanged.connect(lambda _i: self._refresh(force=True))
        self.tabs.currentChanged.connect(lambda _i: self._refresh(force=True))

    def _tab_overview(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        self.big = QLabel("No signal")
        f = QFont()
        f.setPointSize(15)
        f.setBold(True)
        self.big.setFont(f)
        self.big.setFrameShape(QFrame.StyledPanel)
        self.big.setMinimumWidth(340)
        self.big.setAlignment(Qt.AlignCenter)
        self.big.setMinimumHeight(70)
        top.addWidget(self.big)
        grid = QGridLayout()
        self.kv = {}
        keys = [("Refresh", "rate"), ("Channels", "slots"), ("Packets", "packets"),
                ("Start codes", "sc"), ("RDM devices", "devices"), ("Problems", "problems")]
        for i, (lab, k) in enumerate(keys):
            l1 = QLabel(lab)
            l1.setStyleSheet("color: gray")
            l2 = QLabel("–")
            f2 = QFont()
            f2.setPointSize(13)
            l2.setFont(f2)
            grid.addWidget(l1, 0, i)
            grid.addWidget(l2, 1, i)
            self.kv[k] = l2
        top.addLayout(grid, 1)
        lay.addLayout(top)
        split = QSplitter(Qt.Horizontal)
        self.timing_table = make_table(["Measurement", "Last", "Min", "Avg", "Max", "Spec"])
        self.timing_table.setRowCount(len(TIMING_ROWS))
        for r, row in enumerate(TIMING_ROWS):
            self.timing_table.setItem(r, 0, ro_item(row[0]))
            self.timing_table.setItem(r, 5, ro_item(row[4]))
        self.timing_table.setColumnWidth(0, 150)
        for c in range(1, 5):
            self.timing_table.setColumnWidth(c, 85)
        split.addWidget(self.timing_table)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel("Problems found (most serious first). Click one for details."))
        self.issue_table = make_table(["", "Problem", "Details", "Count", "Last seen"])
        self.issue_table.setColumnWidth(0, 70)
        self.issue_table.setColumnWidth(1, 220)
        self.issue_table.setColumnWidth(2, 380)
        self.issue_table.setColumnWidth(3, 60)
        rl.addWidget(self.issue_table)
        split.addWidget(right)
        split.setSizes([560, 840])
        lay.addWidget(split, 1)
        return w

    def _tab_channels(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Show values as"))
        self.ch_mode = QComboBox()
        self.ch_mode.addItems(["Decimal (0-255)", "Percent", "Hex"])
        self.ch_mode.currentIndexChanged.connect(
            lambda i: setattr(self.grid, "mode", ["dec", "pct", "hex"][i]))
        bar.addWidget(self.ch_mode)
        self.chk_rdm_hl = QCheckBox("Shade RDM device addresses")
        self.chk_rdm_hl.setChecked(True)
        bar.addWidget(self.chk_rdm_hl)
        self.flicker_label = QLabel("")
        bar.addWidget(self.flicker_label, 1)
        lay.addLayout(bar)
        split = QSplitter(Qt.Vertical)
        self.grid = ChannelGrid()
        self.grid.channelClicked.connect(self._select_channel)
        split.addWidget(self.grid)
        self.ch_plot = pg.PlotWidget()
        self.ch_plot.setLabel("left", "Value")
        self.ch_plot.setLabel("bottom", "Time", "s")
        self.ch_plot.setYRange(0, 255)
        self.ch_plot.showGrid(x=True, y=True, alpha=0.3)
        self.ch_curve = self.ch_plot.plot(pen=pg.mkPen((255, 170, 0), width=2), stepMode="right")
        self.ch_plot.setTitle("Channel 1 (click a channel above)")
        split.addWidget(self.ch_plot)
        split.setSizes([560, 220])
        lay.addWidget(split, 1)
        return w

    def _plot(self, title, unit, color):
        p = pg.PlotWidget(title=title)
        p.setLabel("left", unit)
        p.setLabel("bottom", "Time", "s")
        p.showGrid(x=True, y=True, alpha=0.3)
        c = p.plot(pen=pg.mkPen(color, width=1.5))
        return p, c

    def _tab_timing(self):
        w = QWidget()
        lay = QGridLayout(w)
        self.t_plots = {}
        specs = [("rate", "Refresh rate", "Hz", (80, 160, 255), 0, 0),
                 ("period", "Packet period", "ms", (120, 200, 120), 0, 1),
                 ("break", "Break", "µs", (255, 140, 60), 1, 0),
                 ("mab", "Mark after break", "µs", (220, 90, 220), 1, 1),
                 ("gap_max", "Longest inter-slot time", "µs", (90, 200, 200), 2, 0)]
        for key, title, unit, col, r, c in specs:
            p, curve = self._plot(title, unit, col)
            self.t_plots[key] = curve
            lay.addWidget(p, r, c)
        self.hist_plot = pg.PlotWidget(title="Packet period histogram (jitter)")
        self.hist_plot.setLabel("bottom", "Period", "ms")
        self.hist_plot.setLabel("left", "Packets")
        self.hist_bars = pg.BarGraphItem(x=[0], height=[0], width=0.1, brush=(120, 200, 120))
        self.hist_plot.addItem(self.hist_bars)
        lay.addWidget(self.hist_plot, 2, 1)
        return w

    def _tab_rdm(self):
        split = QSplitter(Qt.Vertical)
        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(QLabel("RDM devices seen on the line (from discovery and replies). "
                            "Red rows have overlapping DMX addresses."))
        self.dev_table = make_table(["UID", "Label", "Manufacturer", "Model", "Address",
                                     "Footprint", "Channels", "Personality", "Replies", "NACKs",
                                     "No reply", "Found by"])
        tl.addWidget(self.dev_table)
        split.addWidget(top)
        bot = QWidget()
        bl = QVBoxLayout(bot)
        bl.setContentsMargins(0, 0, 0, 0)
        hl = QHBoxLayout()
        hl.addWidget(QLabel("RDM traffic"))
        self.rdm_filter = QComboBox()
        self.rdm_filter.addItems(["All", "Problems only", "Hide discovery"])
        hl.addWidget(self.rdm_filter)
        self.rdm_stats = QLabel("")
        hl.addWidget(self.rdm_stats, 1)
        bl.addLayout(hl)
        self.rdm_table = make_table(["Time (s)", "Type", "From", "To", "Message", "Notes"])
        self.rdm_table.setColumnWidth(4, 520)
        bl.addWidget(self.rdm_table)
        split.addWidget(bot)
        split.setSizes([260, 520])
        return split

    def _tab_packets(self):
        split = QSplitter(Qt.Vertical)
        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        hl = QHBoxLayout()
        hl.addWidget(QLabel("Latest packets (newest first)"))
        self.pkt_filter = QComboBox()
        self.pkt_filter.addItems(["All", "With problems", "DMX only", "RDM only",
                                  "Other start codes"])
        hl.addWidget(self.pkt_filter)
        hl.addStretch(1)
        tl.addLayout(hl)
        self.pkt_table = make_table(["Seq", "Time (s)", "Start code", "Slots", "Break µs",
                                     "MAB µs", "MBB µs", "Length ms", "Gap max µs", "Flags"])
        self.pkt_table.itemSelectionChanged.connect(self._show_packet)
        tl.addWidget(self.pkt_table)
        split.addWidget(top)
        self.hex_view = QPlainTextEdit()
        self.hex_view.setReadOnly(True)
        self.hex_view.setFont(QFont("Consolas", 10))
        self.hex_view.setPlaceholderText("Select a packet to see its raw bytes")
        split.addWidget(self.hex_view)
        split.setSizes([480, 300])
        self.pkt_rows = []
        return split

    def _tab_logic(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(QLabel("Raw line level from the analyser's receiver (tick 'Raw edges' in the "
                             "toolbar). Shows the most recent capture; pause to freeze it."))
        self.logic_plot = pg.PlotWidget()
        self.logic_plot.setLabel("bottom", "Time", "s")
        self.logic_plot.setYRange(-0.2, 1.2)
        self.logic_plot.getAxis("left").setTicks([[(0, "space"), (1, "mark")]])
        self.logic_plot.showGrid(x=True, y=False, alpha=0.3)
        self.logic_curve = self.logic_plot.plot(pen=pg.mkPen((80, 220, 120), width=2),
                                                stepMode="right")
        lay.addWidget(self.logic_plot, 1)
        self.logic_info = QLabel("")
        lay.addWidget(self.logic_info)
        self.last_edges = None
        return w

    def _tab_line(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.line_label = QLabel("Line voltages measured against the analyser's ground "
                                 "(10 readings a second, averaged).")
        self.line_label.setWordWrap(True)
        lay.addWidget(self.line_label)
        self.line_now = QLabel("")
        f = QFont()
        f.setPointSize(12)
        self.line_now.setFont(f)
        lay.addWidget(self.line_now)
        self.lp_ab = pg.PlotWidget(title="A and B (min / max of each window)")
        self.lp_ab.setLabel("left", "V")
        self.lp_ab.addLegend()
        self.lp_ab.showGrid(x=True, y=True, alpha=0.3)
        self.c_amax = self.lp_ab.plot(pen=pg.mkPen((240, 90, 90)), name="A max")
        self.c_amin = self.lp_ab.plot(pen=pg.mkPen((240, 90, 90), style=Qt.DashLine), name="A min")
        self.c_bmax = self.lp_ab.plot(pen=pg.mkPen((90, 140, 240)), name="B max")
        self.c_bmin = self.lp_ab.plot(pen=pg.mkPen((90, 140, 240), style=Qt.DashLine), name="B min")
        lay.addWidget(self.lp_ab, 1)
        self.lp_d = pg.PlotWidget(title="Differential A−B and common mode")
        self.lp_d.setLabel("left", "V")
        self.lp_d.setLabel("bottom", "Time", "s")
        self.lp_d.addLegend()
        self.lp_d.showGrid(x=True, y=True, alpha=0.3)
        self.c_dmax = self.lp_d.plot(pen=pg.mkPen((90, 200, 120)), name="A−B max")
        self.c_dmin = self.lp_d.plot(pen=pg.mkPen((90, 200, 120), style=Qt.DashLine), name="A−B min")
        self.c_cm = self.lp_d.plot(pen=pg.mkPen((230, 170, 40), width=2), name="Common mode")
        lay.addWidget(self.lp_d, 1)
        return w

    def _tab_log(self):
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setFont(QFont("Consolas", 10))
        return self.log_view

    # ------------------------------------------------------------ actions
    def log(self, text):
        ts = dt.datetime.now().strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"{ts}  {text}")

    def _refresh_ports(self):
        cur = self.port_box.currentData()
        self.port_box.clear()
        ports = list_ports()
        for dev, desc, is_pico in ports:
            label = f"{dev} – {'DMX analyser (Pico)' if is_pico else desc}"
            self.port_box.addItem(label, dev)
        if not ports:
            self.port_box.addItem("No serial ports found", None)
        if cur:
            i = self.port_box.findData(cur)
            if i >= 0:
                self.port_box.setCurrentIndex(i)
        self._ports_seen = [p[0] for p in ports]

    def _auto_ports(self):
        """Every 2 s: keep the port list current and (re)connect to an analyser
        that has been plugged in, unless the user pressed Disconnect."""
        if self.source is not None:
            return
        ports = list_ports()
        if [p[0] for p in ports] != getattr(self, "_ports_seen", None):
            self._refresh_ports()
        if not self.auto_connect or self._fw_busy():
            return
        picos = [d for d, _desc, pico in ports if pico]
        if self.reconnect_port in picos:
            port = self.reconnect_port
        elif len(picos) == 1:
            port = picos[0]           # Windows may give it a new COM number
        else:
            return
        now = time.time()
        if now - self.last_reconnect_try < 2.5:
            return
        self.last_reconnect_try = now
        try:
            src = SerialSource(port)
        except Exception:  # noqa: BLE001 - still enumerating, or in use; try again later
            return
        again = self.reconnect_port is not None
        self.log(f"{'Reconnecting' if again else 'Found the analyser'} on {port}")
        self.reconnect_port = None
        i = self.port_box.findData(port)
        if i >= 0:
            self.port_box.setCurrentIndex(i)
        self._start_source(src, keep=again)

    def _fw_busy(self) -> bool:
        # The firmware update dialog reconnects by itself
        return bool(getattr(self, "fw_dialog_open", False))

    def toggle_connect(self):
        if self.source is not None:
            self.disconnect_source()
            return
        if self.reconnect_port and self.port_box.currentData() is None:
            self.log("Waiting for the analyser to come back…")
            return
        port = self.port_box.currentData()
        if not port:
            QMessageBox.information(self, "No port", "No serial port selected. Is the analyser "
                                    "plugged in? You can also press Demo to try the app.")
            return
        try:
            src = SerialSource(port)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Could not open port", f"{port}: {e}")
            return
        self._start_source(src)

    def start_demo(self):
        if self.source is not None:
            self.disconnect_source()
        self._start_source(SimSource(faults=True))

    def _tick_hz(self):
        h = self.an.hello
        return h.tick_hz if h and h.tick_hz else 150_000_000

    def _start_source(self, src, keep=False):
        if not keep:
            self.clear()
        self.source = src
        src.recorder = self.recorder
        self.connected_shown = False
        self.last_port_check = time.time()
        if isinstance(src, SerialSource):
            self.auto_connect = True
            self.reconnect_port = None
        src.start()
        self.an.resume()
        self.btn_connect.setText("Disconnect")
        self.btn_demo.setEnabled(False)
        self.port_box.setEnabled(False)
        for c in (self.chk_term, self.chk_bias, self.chk_invert, self.chk_edges):
            c.blockSignals(True)
            c.setChecked(False)
            c.blockSignals(False)
            c.setEnabled(True)
        self.gen_tab.set_connected(True)
        self.play_tab.set_connected(True)
        self.console_tab.set_connected(True)
        self.line_panel.set_demo(getattr(src, "sim", None))
        self.st_conn.setText(f"Connecting to {src.name}… waiting for the analyser to answer")
        self._send(P.cmd_set_stream(P.STREAM_PACKET | P.STREAM_LINE))
        self._send(P.cmd_get_info())

    def disconnect_source(self, reason=None):
        src = self.source
        self.source = None
        if src is not None:
            try:
                src.stop()
            except Exception:  # noqa: BLE001
                pass
        self.connected_shown = False
        if reason is None:
            self.auto_connect = False     # the user pressed Disconnect: stay off
            self.reconnect_port = None
        self.gen_tab.set_connected(False)
        self.play_tab.set_connected(False)
        self.console_tab.set_connected(False)
        self.btn_connect.setText("Connect")
        self.btn_demo.setEnabled(True)
        self.port_box.setEnabled(True)
        for c in (self.chk_term, self.chk_bias, self.chk_invert, self.chk_edges):
            c.setEnabled(False)
        self.st_conn.setText("Not connected" + (f" ({reason})" if reason else ""))
        if reason and isinstance(src, SerialSource):
            self.reconnect_port = src.port       # get it back (and keep logs going) when it returns
            self.st_conn.setText(f"Lost the analyser on {src.port} ({reason}). "
                                 f"Reconnecting when it comes back…")
        self.log("Disconnected" + (f": {reason}" if reason else ""))
        self._refresh_ports()

    def _send(self, data: bytes):
        if self.source is None:
            return
        try:
            self.source.write(data)
        except Exception as e:  # noqa: BLE001
            self.log(f"Write failed: {e}")

    def _send_relays(self):
        self._send(P.cmd_set_relays(self.chk_term.isChecked(), self.chk_bias.isChecked()))

    def _send_stream(self):
        h = self.an.hello
        raw = P.STREAM_EDGES16 if (h and h.caps & P.CAP_EDGES16) else P.STREAM_EDGES
        mask = P.STREAM_PACKET | P.STREAM_LINE | (raw if self.chk_edges.isChecked() else 0)
        self._send(P.cmd_set_stream(mask))

    def _set_pause(self, on):
        self.paused = on
        self.act_pause.setText("Resume" if on else "Pause")
        if not on:
            self.an.resume()   # paused time is not a refresh gap

    def clear(self):
        self.an.clear()
        self.pkt_rows = []
        self.last_edges = None
        self.hex_view.clear()
        self.investigate_tab.clear()
        self._send(P.cmd_reset_stats())
        self._refresh(force=True)

    def toggle_record(self, on):
        if on:
            dlg = LogDialog(self)
            if not dlg.exec():
                self.act_rec.blockSignals(True)
                self.act_rec.setChecked(False)
                self.act_rec.blockSignals(False)
                return
            try:
                self.recorder = LongLogger(dlg.folder.text(), dlg.split_min.value(),
                                           dlg.split_mb.value(), dlg.changes.isChecked())
            except OSError as e:
                QMessageBox.warning(self, "Can't record", str(e))
                self.act_rec.setChecked(False)
                return
            if dlg.edges.isChecked() and self.source is not None:
                self.chk_edges.setChecked(True)
            if self.source:
                self.source.recorder = self.recorder
            self.act_rec.setText("Stop recording")
            self.log(f"Recording to {self.recorder.folder} ({self.recorder.base}_part001.dmxlog, "
                     f"plus events and stats CSV)")
        else:
            if self.source:
                self.source.recorder = None
            if self.recorder:
                self.recorder.periodic(self.an)
                self.log(f"Recording stopped: {self.recorder.frames:,} records, "
                         f"{self.recorder.total_bytes / 1e6:.1f} MB in {self.recorder.part} file(s)")
                self.recorder.close()
            self.recorder = None
            self.act_rec.setText("Record / log…")
            self.st_rec.setText("")

    def open_log(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Open recording (select all parts of a long log)", os.path.expanduser("~"),
            "DMX analyser log (*.dmxlog);;All files (*)")
        if not paths:
            return
        paths = sorted(paths)
        path = paths[0] if len(paths) == 1 else f"{len(paths)} files"
        if self.source is not None:
            self.disconnect_source()
        self.an.clear()
        n = 0
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            last = 0.0
            for t, msg in (m for p in paths for m in read_log(p)):
                self.an.feed(msg, t)
                self.an.tick(t)
                last = t
                n += 1
            self.an.tick(last)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "Could not read log", str(e))
        finally:
            QApplication.restoreOverrideCursor()
        self.log(f"Loaded {n} messages from {path}")
        self.st_conn.setText(f"Viewing log: {os.path.basename(path)}")
        self._refresh(force=True)

    def export_csv(self):
        path, filt = QFileDialog.getSaveFileName(
            self, "Export", os.path.expanduser("~/dmx_export.csv"),
            "Problems (*.csv);;Packets (*.csv);;RDM log (*.csv)")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if filt.startswith("Packets"):
                w.writerow(["seq", "t_s", "start_code", "slots", "break_us", "mab_us", "mbb_us",
                            "length_us", "gap_min_us", "gap_max_us", "bit_ns", "flags", "data_hex"])
                for p in self.an.packets:
                    w.writerow([p.seq, f"{self.an._t(p.t_us):.6f}", p.start_code, p.slot_count,
                                p.break_ns / 1000, p.mab_ns / 1000,
                                "" if p.mbb_ns == P.UNKNOWN else p.mbb_ns / 1000,
                                p.length_ns / 1000,
                                "" if p.gap_min_ns == P.UNKNOWN else p.gap_min_ns / 1000,
                                "" if p.gap_max_ns == P.UNKNOWN else p.gap_max_ns / 1000,
                                p.bit_ps / 1000, P.flag_text(p.flags), p.data.hex()])
            elif filt.startswith("RDM"):
                w.writerow(["t_s", "type", "from", "to", "message", "notes", "ok"])
                for e in self.an.rdm_log:
                    w.writerow([f"{e.t:.6f}", e.kind, R.fmt_uid(e.src) if e.src else "",
                                R.fmt_uid(e.dest) if e.dest else "", e.summary, e.note, e.ok])
            else:
                w.writerow(["severity", "problem", "details", "count", "first_s", "last_s"])
                for i in self.an.sorted_issues():
                    w.writerow([i.severity, i.title, i.detail, i.count, f"{i.first:.3f}",
                                f"{i.last:.3f}"])
        self.log(f"Exported to {path}")

    # ------------------------------------------------------------ data pump
    def _poll(self):
        src = self.source
        if src is None:
            return
        n = 0
        q = src.q
        while n < 20000:
            try:
                t, msg = q.get_nowait()
            except Exception:  # noqa: BLE001
                break
            n += 1
            if self.paused and not isinstance(msg, (P.Status, P.Hello, P.Log)):
                continue
            if isinstance(msg, P.Hello):
                self.log(f"Analyser: {msg.board}, firmware {'.'.join(map(str, msg.fw_version))}, "
                         f"protocol v{msg.proto_version}")
                self.gen_tab.set_supported(bool(msg.caps & P.CAP_GENERATOR))
                self.play_tab.set_supported(bool(msg.caps & P.CAP_PLAYBACK))
                self.investigate_tab.caps = msg.caps
                self._check_fw(msg)
                if msg.proto_version != P.PROTO_VERSION:
                    self.log(f"WARNING: app speaks protocol v{P.PROTO_VERSION}, "
                             f"device v{msg.proto_version}")
            elif isinstance(msg, P.Log):
                self.log(f"Device: {msg.text}")
            elif isinstance(msg, P.Status):
                self._sync_checks(msg)
            elif isinstance(msg, P.Packet):
                self.investigate_tab.feed(msg)
            elif isinstance(msg, P.Edges):
                self.last_edges = msg
            elif isinstance(msg, P.GenStatus):
                self.gen_tab.show_status(msg)
                self.console_tab.show_status(msg)
            elif isinstance(msg, P.PlayStatus):
                self.play_tab.show_status(msg)
            self.an.feed(msg, t)
        if not self.paused:
            self.an.tick(time.time())
        if not src.alive and src.error:
            self.disconnect_source(src.error)
            return
        self._watch_link(src)

    def _watch_link(self, src):
        """Show Connected only while frames arrive; treat silence or a vanished
        port as a lost connection (the device sends STATUS every second)."""
        now = time.time()
        if src.last_rx is not None and not self.connected_shown:
            self.connected_shown = True
            self.st_conn.setText(f"Connected: {src.name}")
            self.log(f"Connected to {src.name}")
        if not isinstance(src, SerialSource):
            return
        if not src.alive:
            self.disconnect_source(src.error or "port closed")
            return
        if src.last_rx is None:
            if now - src.started > 2.0 and not getattr(src, "nudged", False):
                src.nudged = True
                try:
                    src.write(P.cmd_get_info())
                except Exception:  # noqa: BLE001
                    pass
            if now - src.started > LINK_TIMEOUT_S:
                self.disconnect_source("the analyser is not answering")
            return
        if now - src.last_rx > LINK_TIMEOUT_S:
            self.disconnect_source(f"no data for {LINK_TIMEOUT_S:.0f} s")
            return
        if now - self.last_port_check > 2.0:
            self.last_port_check = now
            if src.port not in [p[0] for p in list_ports()]:
                self.disconnect_source("unplugged")

    def _check_fw(self, h: P.Hello):
        b = FW.bundled()
        if not b or not b[1] or getattr(self.source, "sim", None):
            return
        if tuple(h.fw_version) < b[1]:
            self.act_fw.setText(f"Update firmware ({FW.fmt(b[1])})…")
            self.log(f"Firmware {FW.fmt(b[1])} is available for this analyser "
                     f"(it has {FW.fmt(tuple(h.fw_version))}). Press Update firmware.")
        else:
            self.act_fw.setText("Update firmware…")

    def update_firmware(self):
        if self.recorder:
            QMessageBox.information(self, "Recording", "Stop recording before updating firmware.")
            return
        self.fw_dialog_open = True
        try:
            FirmwareDialog(self).exec()
        finally:
            self.fw_dialog_open = False

    def _sync_checks(self, st: P.Status):
        for chk, val in ((self.chk_term, st.term_on), (self.chk_bias, st.bias_on),
                         (self.chk_invert, st.invert),
                         (self.chk_edges, st.stream_flags & (P.STREAM_EDGES | P.STREAM_EDGES16))):
            if chk.isChecked() != bool(val):
                chk.blockSignals(True)
                chk.setChecked(bool(val))
                chk.blockSignals(False)

    # ------------------------------------------------------------ UI refresh
    def _refresh(self, force=False):
        an = self.an
        self._refresh_status()
        if self.main_tabs.currentWidget() is self.emu:
            self.line_panel.update_line(self.an)
            return
        tab = self.tabs.currentIndex()
        if self.paused and not force:
            return
        [self._r_overview, self._r_channels, self._r_timing, self._r_rdm, self._r_packets,
         self._r_logic, self._r_line, lambda: self.standards_tab.refresh(force),
         lambda: self.investigate_tab.refresh(force), lambda: None][tab]()

    def _refresh_status(self):
        an = self.an
        if an.hello:
            h = an.hello
            self.st_dev.setText(f"{h.board} fw {'.'.join(map(str, h.fw_version))}")
        st = an.status
        dropped = st.dropped if st else 0
        self.st_counts.setText(f"Packets {an.total_packets:,}   Dropped {dropped:,}")
        rec = self.recorder
        if rec:
            now = time.time()
            if now - self.last_log_periodic >= 1.0:
                self.last_log_periodic = now
                rec.periodic(an, now)
            if rec.stopped_reason:
                self.log(f"Recording: {rec.stopped_reason}")
                QMessageBox.warning(self, "Recording stopped", rec.stopped_reason)
                rec.stopped_reason = None
                self.act_rec.setChecked(False)
                return
            self.st_rec.setText(rec.summary())

    def _r_overview(self):
        an = self.an
        S = an.stats
        errors = sum(1 for i in an.issues.values() if i.severity == A.ERROR)
        warns = sum(1 for i in an.issues.values() if i.severity == A.WARNING)
        if self.source is None and not an.total_packets:
            txt, col = "Not connected", QColor(130, 130, 130)
        elif an.transmitting:
            txt, col = "Sending (not listening)", QColor(90, 150, 230)
        elif not an.signal:
            txt, col = "No DMX signal", SEV_COLOR[A.ERROR]
        elif errors:
            txt, col = f"Signal with {errors} error type(s)", SEV_COLOR[A.ERROR]
        elif warns:
            txt, col = "Signal OK, with warnings", SEV_COLOR[A.WARNING]
        else:
            txt, col = "Signal OK", OK_COLOR
        self.big.setText(txt)
        self.big.setStyleSheet(f"color: white; background: {col.name()}; border-radius: 6px;")
        self.kv["rate"].setText(fmt_num(S["rate"].last, 1, " Hz"))
        self.kv["slots"].setText(str(an.dmx_slots) if an.dmx_slots else "–")
        self.kv["packets"].setText(f"{an.total_packets:,}")
        self.kv["sc"].setText(", ".join(f"0x{k:02X}" for k in sorted(an.sc_counts)) or "–")
        self.kv["devices"].setText(str(len(an.devices)))
        self.kv["problems"].setText(f"{errors} errors, {warns} warnings")
        for r, (_lab, key, unit, dig, _spec, lim) in enumerate(TIMING_ROWS):
            s = S[key]
            vals = [s.last, s.min if s.n else None, s.avg, s.max if s.n else None]
            for c, v in enumerate(vals):
                it = ro_item(fmt_num(v, dig, f" {unit}" if unit else ""), align=Qt.AlignRight | Qt.AlignVCenter)
                j = judge(v, lim)
                if j in SEV_COLOR:
                    it.setForeground(SEV_COLOR[j])
                self.timing_table.setItem(r, c + 1, it)
        issues = an.sorted_issues()
        tbl = self.issue_table
        tbl.setRowCount(len(issues))
        for r, i in enumerate(issues):
            tbl.setItem(r, 0, ro_item(i.severity.upper(), SEV_COLOR[i.severity]))
            tbl.setItem(r, 1, ro_item(i.title))
            it = ro_item(i.detail)
            it.setToolTip(i.detail)
            tbl.setItem(r, 2, it)
            tbl.setItem(r, 3, ro_item(f"{i.count:,}", align=Qt.AlignRight | Qt.AlignVCenter))
            tbl.setItem(r, 4, ro_item(f"{i.last:.1f} s"))

    def _select_channel(self, ch):
        self.sel_channel = ch
        self._r_channels()

    def _r_channels(self):
        an = self.an
        self.grid.set_data(an.dmx, an.dmx_slots, {ch: n for ch, n in an.flicker_channels(512)})
        hl = {}
        if self.chk_rdm_hl.isChecked():
            overl = {(a.uid, b.uid) for a, b, *_ in an.address_overlaps()}
            bad = {u for pair in overl for u in pair}
            for k, d in enumerate(sorted(an.devices.values(), key=lambda d: d.start_address or 0)):
                if d.start_address and d.footprint:
                    col = QColor(220, 60, 60, 60) if d.uid in bad else \
                        QColor(*([(60, 180, 90), (150, 90, 220)][k % 2]), 40)
                    for ch in range(d.start_address, min(513, d.start_address + d.footprint)):
                        hl[ch] = col
        self.grid.highlight = hl
        fl = an.flicker_channels(8)
        self.flicker_label.setText(("Flickering: " + ", ".join(f"ch {c} ({n}×)" for c, n in fl))
                                   if fl else "No channel flicker seen")
        ch = self.sel_channel
        self.ch_plot.setTitle(f"Channel {ch}")
        if an.frame_hist:
            t = np.fromiter((f[0] for f in an.frame_hist), float)
            v = np.fromiter((f[1][ch] if len(f[1]) > ch else 0 for f in an.frame_hist), float)
            self.ch_curve.setData(t, v)
        else:
            self.ch_curve.setData([], [])

    def _r_timing(self):
        S = self.an.stats
        for key, curve in self.t_plots.items():
            s = S[key]
            curve.setData(np.fromiter(s.hist_t, float), np.fromiter(s.hist_v, float))
        per = np.fromiter(list(S["period"].hist_v)[-2000:], float)
        if len(per) > 2:
            lo, hi = np.percentile(per, 1), np.percentile(per, 99)
            if hi - lo < 0.2:
                lo, hi = lo - 0.1, hi + 0.1
            counts, edges = np.histogram(per, bins=60, range=(lo, hi))
            self.hist_bars.setOpts(x=(edges[:-1] + edges[1:]) / 2, height=counts,
                                   width=(edges[1] - edges[0]) * 0.9)
            std = S["period"].std
            self.hist_plot.setTitle(f"Packet period histogram (jitter σ = "
                                    f"{np.std(per):.3f} ms)" if std is not None else "")

    def _r_rdm(self):
        an = self.an
        overl = {(a.uid, b.uid) for a, b, *_ in an.address_overlaps()}
        bad = {u for pair in overl for u in pair}
        devs = sorted(an.devices.values(), key=lambda d: (d.start_address or 9999, d.uid))
        t = self.dev_table
        t.setRowCount(len(devs))
        for r, d in enumerate(devs):
            col = SEV_COLOR[A.ERROR] if d.uid in bad else None
            end = (d.start_address + d.footprint - 1) if d.start_address and d.footprint else None
            vals = [R.fmt_uid(d.uid), d.label, d.manufacturer, d.model,
                    d.start_address if d.start_address is not None else "",
                    d.footprint if d.footprint is not None else "",
                    f"{d.start_address}–{end}" if end else "", d.personality, d.responses,
                    d.nacks, d.no_response, d.found_by]
            for c, v in enumerate(vals):
                t.setItem(r, c, ro_item(v, col))
        f = self.rdm_filter.currentIndex()
        events = list(an.rdm_log)[-1500:]
        if f == 1:
            events = [e for e in events if not e.ok]
        elif f == 2:
            events = [e for e in events if e.kind not in ("dub", "dub-collision") and
                      not (e.msg and e.msg.cc in (0x10, 0x11))]
        events.reverse()
        events = events[:800]
        t = self.rdm_table
        t.setRowCount(len(events))
        for r, e in enumerate(events):
            col = None if e.ok else SEV_COLOR[A.WARNING]
            t.setItem(r, 0, ro_item(f"{e.t:.4f}"))
            t.setItem(r, 1, ro_item(e.kind, col))
            t.setItem(r, 2, ro_item(R.fmt_uid(e.src) if e.src is not None else ""))
            t.setItem(r, 3, ro_item(R.fmt_uid(e.dest) if e.dest is not None else ""))
            t.setItem(r, 4, ro_item(e.summary, col))
            t.setItem(r, 5, ro_item(e.note))
        self.rdm_stats.setText(f"   Discovery replies: {an.dub_ok}   Collisions: {an.dub_collisions}")

    def _r_packets(self):
        an = self.an
        f = self.pkt_filter.currentIndex()
        bad_mask = ~(P.F_RDM_CS_OK | P.F_END_RDM_LEN | P.F_END_IDLE | P.F_NO_BREAK) & 0xFFFF
        rows = []
        for p in reversed(an.packets):
            sc = p.start_code
            if f == 1 and not (p.flags & bad_mask):
                continue
            if f == 2 and sc != 0:
                continue
            if f == 3 and sc not in (0xCC, 0xFE, 0xAA):
                continue
            if f == 4 and sc in (0, 0xCC, 0xFE, 0xAA):
                continue
            rows.append(p)
            if len(rows) >= 500:
                break
        sel = self.pkt_table.currentRow()
        sel_seq = self.pkt_rows[sel].seq if 0 <= sel < len(self.pkt_rows) else None
        self.pkt_rows = rows
        t = self.pkt_table
        t.blockSignals(True)
        t.setRowCount(len(rows))
        unk = lambda v: "–" if v == P.UNKNOWN else f"{v / 1000:.1f}"  # noqa: E731
        for r, p in enumerate(rows):
            col = SEV_COLOR[A.ERROR] if p.flags & bad_mask else None
            vals = [p.seq, f"{an._t(p.t_us):.4f}", f"0x{p.start_code:02X}", p.slot_count,
                    f"{p.break_ns / 1000:.1f}", f"{p.mab_ns / 1000:.1f}", unk(p.mbb_ns),
                    f"{p.length_ns / 1e6:.3f}", unk(p.gap_max_ns), P.flag_text(p.flags)]
            for c, v in enumerate(vals):
                t.setItem(r, c, ro_item(v, col))
            if p.seq == sel_seq:
                t.selectRow(r)
        t.blockSignals(False)

    def _show_packet(self):
        r = self.pkt_table.currentRow()
        if not 0 <= r < len(self.pkt_rows):
            return
        p = self.pkt_rows[r]
        lines = [f"Packet {p.seq}: start code 0x{p.start_code:02X} ({A.sc_name(p.start_code)}), "
                 f"{p.slot_count} slots, flags: {P.flag_text(p.flags) or 'none'}"]
        if p.framing_errors:
            lines.append(f"Framing errors: {p.framing_errors}, first at slot {p.err_slot}")
        if p.start_code == R.SC_RDM:
            m = R.parse_rdm(p.data)
            if m:
                lines.append(f"RDM {R.fmt_uid(m.src)} → {R.fmt_uid(m.dest)}  TN {m.tn}  "
                             f"{m.summary()}  checksum {'ok' if m.checksum_ok else 'BAD'}")
        elif p.start_code in (0xFE, 0xAA):
            d = R.parse_dub_response(p.data, bool(p.flags & P.F_FRAMING_ERROR))
            lines.append(f"Discovery reply: " + (R.fmt_uid(d.uid) if d.uid else "collision / corrupt"))
        lines.append("")
        lines.append("Slot  " + " ".join(f"{i:3X}" for i in range(16)))
        d = p.data
        for off in range(0, len(d), 16):
            chunk = d[off:off + 16]
            lines.append(f"{off:4d}  " + " ".join(f" {b:02X}" for b in chunk) +
                         "   " + "".join(chr(b) if 32 <= b < 127 else "." for b in chunk))
        self.hex_view.setPlainText("\n".join(lines))

    def _r_logic(self):
        e = self.last_edges
        if e is None:
            self.logic_info.setText("No raw capture yet." + ("" if self.chk_edges.isChecked()
                                                             else " Tick 'Raw edges' first."))
            return
        hz = self.an.hello.tick_hz if self.an.hello and self.an.hello.tick_hz else 150e6
        sec = 1.0 / hz
        t = [0.0]
        y = []
        for r in e.runs:
            y.append((r >> 31) & 1)
            t.append(t[-1] + (r & 0x7FFFFFFF) * sec)
        if not y:
            return
        self.logic_curve.setData(np.array(t), np.array(y, float), stepMode="center")
        txt = f"{len(y)} runs, {t[-1] * 1e6:.1f} µs"
        if e.dropped:
            txt += f", {e.dropped} runs dropped before this capture"
        self.logic_info.setText(txt)

    def _r_line(self):
        hist = list(self.an.line_hist)
        if not hist:
            self.line_now.setText("No line readings yet (needs the ADS1015 line monitor).")
            return
        t = np.array([h[0] for h in hist])
        g = lambda attr: np.array([getattr(h[1], attr) for h in hist], float) / 1000  # noqa: E731
        self.c_amax.setData(t, g("a_max"))
        self.c_amin.setData(t, g("a_min"))
        self.c_bmax.setData(t, g("b_max"))
        self.c_bmin.setData(t, g("b_min"))
        self.c_dmax.setData(t, g("d_max"))
        self.c_dmin.setData(t, g("d_min"))
        self.c_cm.setData(t, (g("a_avg") + g("b_avg")) / 2)
        ln = hist[-1][1]
        self.line_now.setText(
            f"A {ln.a_min / 1000:.2f} … {ln.a_max / 1000:.2f} V     "
            f"B {ln.b_min / 1000:.2f} … {ln.b_max / 1000:.2f} V     "
            f"A−B {ln.d_min / 1000:.2f} … {ln.d_max / 1000:.2f} V     "
            f"Common mode {(ln.a_avg + ln.b_avg) / 2000:.2f} V     3V3 rail {ln.v33 / 1000:.2f} V")

    def closeEvent(self, ev):
        if self.source:
            self.source.stop()
        if self.recorder:
            self.recorder.close()
        super().closeEvent(ev)


class LogDialog(QDialog):
    """Settings for a recording / long-term log."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Record / long-term log")
        f = QFormLayout(self)
        row = QHBoxLayout()
        self.folder = QLineEdit(os.path.join(os.path.expanduser("~"), "DMX logs"))
        b = QPushButton("Browse…")
        b.clicked.connect(self._browse)
        row.addWidget(self.folder, 1)
        row.addWidget(b)
        f.addRow("Folder", row)
        self.split_min = QSpinBox()
        self.split_min.setRange(1, 24 * 60)
        self.split_min.setValue(60)
        self.split_min.setSuffix(" min")
        self.split_mb = QSpinBox()
        self.split_mb.setRange(10, 4000)
        self.split_mb.setValue(500)
        self.split_mb.setSuffix(" MB")
        sp = QHBoxLayout()
        sp.addWidget(self.split_min)
        sp.addWidget(QLabel("or"))
        sp.addWidget(self.split_mb)
        f.addRow("New file every", sp)
        self.changes = QCheckBox("Only store changes and faults (much smaller, for multi-day "
                                 "logging; playback then can't reproduce the exact refresh)")
        f.addRow(self.changes)
        self.edges = QCheckBox("Also capture raw edges (needed for exact playback; lots of data)")
        f.addRow(self.edges)
        note = QLabel("Data is written to disk continuously and synced every few seconds, so a "
                      "crash or power cut loses at most a few seconds. Problems are also listed "
                      "live in an _events.csv file, with one line a minute in _stats.csv. "
                      "If the USB connection drops, the app reconnects and carries on. "
                      "Recording stops by itself if the disk gets below 1 GB free. "
                      "Full-rate DMX is about 90 MB an hour.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray")
        f.addRow(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Start recording")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        f.addRow(bb)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Log folder", self.folder.text())
        if d:
            self.folder.setText(d)


def main():
    if hasattr(Qt, "HighDpiScaleFactorRoundingPolicy"):
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("DMX Analyser")
    app.setStyle("Fusion")
    icon_path = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(__file__)), "icon.ico")
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))
    w = MainWindow()
    w.show()
    if "--demo" in sys.argv:
        w.start_demo()
    if "--selftest" in sys.argv:
        # Used by CI: run the demo briefly, check data flowed through every tab.
        def finish():
            ok = w.an.total_packets > 50 and len(w.an.devices) > 0
            for i in range(w.tabs.count()):
                w.tabs.setCurrentIndex(i)
                w._refresh(force=True)
            w.main_tabs.setCurrentIndex(1)
            w.emu_tabs.setCurrentIndex(1)
            w._refresh(force=True)
            w.close()
            app.exit(0 if ok else 1)
        QTimer.singleShot(6000, finish)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
