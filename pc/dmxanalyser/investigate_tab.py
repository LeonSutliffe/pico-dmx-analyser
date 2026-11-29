"""Analysis > Investigate: dissect unknown / proprietary traffic."""
from __future__ import annotations

import html
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox,
    QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

from . import investigate as I
from . import protocol as P

MONO = QFont("Consolas", 10)


def table(headers):
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.horizontalHeader().setStretchLastSection(True)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    t.verticalHeader().setDefaultSectionSize(21)
    return t


def item(v, color=None, mono=False):
    it = QTableWidgetItem(str(v))
    if color:
        it.setForeground(QColor(color))
    if mono:
        it.setFont(MONO)
    return it


def parse_hex(text: str) -> bytes:
    t = text.replace(",", " ").replace("0x", " ").replace("0X", " ")
    t = "".join(c for c in t if c in "0123456789abcdefABCDEF ")
    parts = t.split()
    if len(parts) == 1 and len(parts[0]) > 2:
        return bytes.fromhex(parts[0])
    return bytes(int(p, 16) for p in parts)


class InvestigateTab(QWidget):
    def __init__(self, send, log, get_an, parent=None):
        super().__init__(parent)
        self.send = send
        self.log = log
        self.get_an = get_an
        self.inv = I.Investigator()
        self.notes = I.Notes()
        self.sel_key = None
        self.shown_count = -1
        self.probe_sent_at = None
        self.probe_replies = []
        self.caps = 0
        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)
        self.tabs.addTab(self._groups_page(), "Packet groups")
        self.tabs.addTab(self._decoder_page(), "Other formats / baud rates")
        self.tabs.addTab(self._probe_page(), "Probe")
        self.repeat = QTimer(self)
        self.repeat.timeout.connect(self._send_probe)

    # ================================================================ groups page
    def _groups_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        top = QHBoxLayout()
        top.addWidget(QLabel("Every packet shape on the line (start code, break or not, length). "
                             "Unknown ones are likely proprietary."))
        self.only_unusual = QCheckBox("Only unusual (not plain DMX/RDM)")
        top.addWidget(self.only_unusual)
        b = QPushButton("Clear")
        b.clicked.connect(self.clear)
        top.addWidget(b)
        top.addStretch(1)
        v.addLayout(top)
        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.gtable = table(["Start code", "Break", "Bytes", "Count", "Rate Hz", "Follows",
                             "Framing", "Your name"])
        self.gtable.itemSelectionChanged.connect(self._select_group)
        for c, wdt in enumerate((130, 45, 50, 60, 60, 190, 60)):
            self.gtable.setColumnWidth(c, wdt)
        lv.addWidget(self.gtable)
        nr = QHBoxLayout()
        self.gname = QLineEdit()
        self.gname.setPlaceholderText("Name this group, e.g. 'fixture status reply'")
        bn = QPushButton("Set name")
        bn.clicked.connect(self._name_group)
        nr.addWidget(self.gname, 1)
        nr.addWidget(bn)
        lv.addLayout(nr)
        split.addWidget(left)

        right = QSplitter(Qt.Vertical)
        self.ptable = table(["Time s", "Gap µs", "Bytes"])
        self.ptable.itemSelectionChanged.connect(self._show_hex)
        right.addWidget(self.ptable)
        mid = QWidget()
        mv = QHBoxLayout(mid)
        mv.setContentsMargins(0, 0, 0, 0)
        sv = QVBoxLayout()
        self.checksum = QLabel("")
        self.checksum.setWordWrap(True)
        sv.addWidget(self.checksum)
        self.stable = table(["Byte", "Looks like", "Min", "Max", "Distinct", "Last", "Field"])
        sv.addWidget(self.stable)
        mv.addLayout(sv, 3)
        fg = QGroupBox("Field notes for this group")
        ff = QFormLayout(fg)
        self.f_off = QSpinBox(maximum=600)
        self.f_len = QSpinBox(minimum=1, maximum=64, value=1)
        self.f_type = QComboBox()
        self.f_type.addItems(I.FIELD_TYPES)
        self.f_name = QLineEdit()
        self.f_name.setPlaceholderText("e.g. lamp hours")
        ff.addRow("Offset", self.f_off)
        ff.addRow("Length", self.f_len)
        ff.addRow("Type", self.f_type)
        ff.addRow("Name", self.f_name)
        ba = QPushButton("Add field")
        ba.clicked.connect(self._add_field)
        br = QPushButton("Remove field at offset")
        br.clicked.connect(self._remove_field)
        ff.addRow(ba)
        ff.addRow(br)
        note = QLabel(f"Saved to {self.notes.path}")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray")
        ff.addRow(note)
        mv.addWidget(fg, 2)
        right.addWidget(mid)
        self.hexv = QTextEdit()
        self.hexv.setReadOnly(True)
        self.hexv.setFont(MONO)
        self.hexv.setPlaceholderText("Select one packet to compare it with the one before it, or "
                                     "two packets (Ctrl+click) to compare them. Changed bytes "
                                     "are highlighted.")
        right.addWidget(self.hexv)
        right.setSizes([260, 260, 200])
        split.addWidget(right)
        split.setSizes([600, 800])
        v.addWidget(split, 1)
        return w

    def clear(self):
        self.inv.clear()
        self.sel_key = None
        self.shown_count = -1
        self.refresh(force=True)

    def feed(self, p: P.Packet):
        self.inv.feed(p)
        if self.probe_sent_at is not None and not p.flags & P.F_TX_OWN:
            if time.time() - self.probe_sent_at < max(1.0, self.listen.value() / 1000 + 0.5):
                self.probe_replies.append(p)

    def refresh(self, force=False):
        groups = list(self.inv.unusual() if self.only_unusual.isChecked()
                      else self.inv.groups.values())
        groups.sort(key=lambda g: (-g.count))
        self._groups = groups
        t = self.gtable
        t.blockSignals(True)
        t.setRowCount(len(groups))
        sel_row = -1
        for r, g in enumerate(groups):
            sc, nb, n = g.key
            col = None if sc in (0, 0xCC, 0xFE, 0xAA) and not (sc == 0 and nb) else "#c07000"
            if g.own == g.count:
                col = "#6a8fd0"
            name = I.KNOWN_SC.get(sc, "?")
            vals = [f"0x{sc:02X} {name}", "no" if nb else "yes", n, f"{g.count:,}",
                    f"{g.rate_hz:.1f}", self.inv.follows(g), g.framing or "",
                    self.notes.titles.get(self.notes.gid(g.key), "") +
                    (" (sent by analyser)" if g.own == g.count else "")]
            for c, v in enumerate(vals):
                t.setItem(r, c, item(v, col))
            if g.key == self.sel_key:
                sel_row = r
        if sel_row >= 0:
            t.selectRow(sel_row)
        t.blockSignals(False)
        g = self.inv.groups.get(self.sel_key)
        if g and (force or g.count != self.shown_count):
            self._fill_group(g)
        self._refresh_probe()

    def _select_group(self):
        r = self.gtable.currentRow()
        if 0 <= r < len(self._groups):
            self.sel_key = self._groups[r].key
            self.gname.setText(self.notes.titles.get(self.notes.gid(self.sel_key), ""))
            self._fill_group(self._groups[r])

    def _name_group(self):
        if self.sel_key is not None:
            self.notes.titles[self.notes.gid(self.sel_key)] = self.gname.text()
            self.notes.save()
            self.refresh(force=True)

    def _fill_group(self, g: I.Group):
        self.shown_count = g.count
        fields = self.notes.fields(g.key)
        pk = list(g.packets)
        datas = [d for _t, d, _p in pk]
        # packets (newest first)
        t = self.ptable
        heads = ["Time s", "Gap µs", "Bytes"] + [f.name for f in fields]
        t.setColumnCount(len(heads))
        t.setHorizontalHeaderLabels(heads)
        rows = pk[::-1][:300]
        self._rows = rows
        t.blockSignals(True)
        t.setRowCount(len(rows))
        lat = list(g.latency_us)[::-1]
        for r, (ts, d, p) in enumerate(rows):
            t.setItem(r, 0, item(f"{ts:.4f}"))
            t.setItem(r, 1, item(f"{lat[r]:,.0f}" if r < len(lat) else ""))
            hx = d[:48].hex(" ") + (" …" if len(d) > 48 else "")
            t.setItem(r, 2, item(hx, "#d04040" if p.flags & (P.F_FRAMING_ERROR | P.F_PARITY_ERROR)
                                 else None, mono=True))
            for c, f in enumerate(fields):
                t.setItem(r, 3 + c, item(f.decode(d)))
        t.blockSignals(False)
        t.setColumnWidth(2, 420)
        # byte stats
        fmap = {}
        for f in fields:
            for k in range(f.offset, f.offset + f.length):
                fmap[k] = f.name
        st = I.byte_stats(datas)
        s = self.stable
        s.setRowCount(len(st))
        for r, b in enumerate(st):
            col = "#2a8" if b["kind"].startswith("counter") else (
                "#888" if b["kind"] == "constant" else None)
            vals = [b["offset"], b["kind"], f"{b['min']:02X}", f"{b['max']:02X}", b["distinct"],
                    f"{b['last']:02X}", fmap.get(b["offset"], "")]
            for c, v in enumerate(vals):
                s.setItem(r, c, item(v, col))
        cs = I.guess_checksum(datas)
        self.checksum.setText(("Checksum looks like: " + "; ".join(cs)) if cs else
                              "No common checksum found in the last bytes.")

    def _show_hex(self):
        rows = sorted({i.row() for i in self.ptable.selectedIndexes()})
        if not rows or not getattr(self, "_rows", None):
            return
        a = self._rows[rows[0]][1]
        if len(rows) >= 2:
            b = self._rows[rows[1]][1]
            title = f"Packet at {self._rows[rows[0]][0]:.4f} s vs {self._rows[rows[1]][0]:.4f} s"
        elif rows[0] + 1 < len(self._rows):
            b = self._rows[rows[0] + 1][1]
            title = "Selected packet vs the one before it"
        else:
            b = a
            title = "Selected packet"
        diff = set(I.diff_bytes(a, b))
        out = [f"<b>{html.escape(title)}</b> — {len(diff)} byte(s) differ<br><pre>"]
        for off in range(0, len(a), 16):
            cells = []
            for i in range(off, min(off + 16, len(a))):
                h = f"{a[i]:02X}"
                if i in diff:
                    old = f"{b[i]:02X}" if i < len(b) else "--"
                    h = (f"<span style='background:#f6c343;color:black' "
                         f"title='was {old}'>{h}</span>")
                cells.append(h)
            asc = "".join(chr(c) if 32 <= c < 127 else "." for c in a[off:off + 16])
            out.append(f"{off:4d}  " + " ".join(cells) + "   " + html.escape(asc))
        out.append("</pre>")
        self.hexv.setHtml("\n".join(out))

    def _add_field(self):
        if self.sel_key is None or not self.f_name.text().strip():
            return
        self.notes.add(self.sel_key, I.FieldNote(self.f_off.value(), self.f_len.value(),
                                                 self.f_name.text().strip(),
                                                 self.f_type.currentText()))
        self.f_name.clear()
        self.refresh(force=True)

    def _remove_field(self):
        if self.sel_key is None:
            return
        for i, f in enumerate(self.notes.fields(self.sel_key)):
            if f.offset == self.f_off.value():
                self.notes.remove(self.sel_key, i)
                break
        self.refresh(force=True)

    # ================================================================ decoder page
    def _decoder_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("Equipment talking back in its own format? Set the analyser's receiver "
                           "to it (decoded on the device, packets then show up in Packet groups), "
                           "or decode captured raw edges here on the PC at any baud rate."))
        g = QGroupBox("Analyser receiver format")
        f = QFormLayout(g)
        self.d_mode = QComboBox()
        self.d_mode.addItems(["DMX / RDM (250k 8N2)", "Custom"])
        f.addRow("Mode", self.d_mode)
        self.d_baud = QSpinBox(minimum=300, maximum=10_000_000, value=250000, suffix=" baud")
        self.d_bits = QSpinBox(minimum=5, maximum=8, value=8)
        self.d_par = QComboBox()
        self.d_par.addItems(["none", "even", "odd"])
        self.d_stop = QSpinBox(minimum=1, maximum=2, value=1)
        self.d_split = QSpinBox(minimum=0, maximum=1_000_000, value=1000, suffix=" µs")
        self.d_split.setToolTip("An idle gap longer than this ends a packet (0 = only breaks)")
        for lab, wd in (("Baud", self.d_baud), ("Data bits", self.d_bits), ("Parity", self.d_par),
                        ("Stop bits", self.d_stop), ("Packet gap", self.d_split)):
            f.addRow(lab, wd)
        b = QPushButton("Apply to analyser")
        b.clicked.connect(self._apply_decoder)
        f.addRow(b)
        self.d_info = QLabel("")
        f.addRow(self.d_info)
        v.addWidget(g)
        g2 = QGroupBox("Decode captured raw edges on the PC (tick 'Raw edges' first)")
        f2 = QHBoxLayout(g2)
        self.s_baud = QComboBox()
        self.s_baud.setEditable(True)
        self.s_baud.addItems(["Auto"] + [str(b) for b in I.COMMON_BAUDS])
        self.s_par = QComboBox()
        self.s_par.addItems(["none", "even", "odd"])
        self.s_stop = QSpinBox(minimum=1, maximum=2, value=1)
        self.s_inv = QCheckBox("Inverted")
        bd = QPushButton("Decode")
        bd.clicked.connect(self._soft_decode)
        for lab, wd in (("Baud", self.s_baud), ("Parity", self.s_par), ("Stop", self.s_stop)):
            f2.addWidget(QLabel(lab))
            f2.addWidget(wd)
        f2.addWidget(self.s_inv)
        f2.addWidget(bd)
        f2.addStretch(1)
        v.addWidget(g2)
        self.s_out = QPlainTextEdit()
        self.s_out.setReadOnly(True)
        self.s_out.setFont(MONO)
        v.addWidget(self.s_out, 1)
        return w

    def _apply_decoder(self):
        if self.d_mode.currentIndex() == 0:
            self.send(P.cmd_set_decoder(0))
            self.d_info.setText("Receiver back to DMX/RDM")
            return
        if not self.caps & P.CAP_SET_DECODER:
            self.d_info.setText("This firmware can't change its receiver format. Update the "
                                "firmware, or use PC decoding below.")
        bit_ps = int(1e12 / self.d_baud.value())
        self.send(P.cmd_set_decoder(bit_ps, self.d_bits.value(), self.d_par.currentIndex(),
                                    self.d_stop.value(), self.d_split.value()))
        self.d_info.setText(f"Receiver set to {self.d_baud.value()} baud {self.d_bits.value()}"
                            f"{'NEO'[self.d_par.currentIndex()]}{self.d_stop.value()}. "
                            "Normal DMX analysis is off until you switch back.")
        self.log(self.d_info.text())

    def _soft_decode(self):
        an = self.get_an()
        edges = list(an.edges)
        hz = an.hello.tick_hz if an.hello and an.hello.tick_hz else 150_000_000
        segs = I.edges_to_segments(edges, hz)
        if not segs:
            self.s_out.setPlainText("No raw edges captured yet. Tick 'Raw edges' in the toolbar "
                                    "and let some traffic through.")
            return
        txt = self.s_baud.currentText().strip()
        baud = I.guess_baud(segs) if txt.lower().startswith("auto") else int(txt)
        if not baud:
            self.s_out.setPlainText("Couldn't guess the baud rate; pick one.")
            return
        data = I.soft_uart(segs, baud, 8, self.s_par.currentText(), self.s_stop.value(),
                           self.s_inv.isChecked())
        msgs = I.split_messages(data, baud)
        t0 = segs[0][0]
        lines = [f"{baud} baud{' (auto)' if txt.lower().startswith('auto') else ''}, "
                 f"{len(data)} bytes in {len(msgs)} message(s); ! = framing error, ? = parity error",
                 ""]
        for m in msgs[-400:]:
            hx = " ".join(f"{b.value:02X}{'!' if b.framing else ''}{'?' if b.parity_err else ''}"
                          for b in m)
            asc = "".join(chr(b.value) if 32 <= b.value < 127 else "." for b in m)
            lines.append(f"{(m[0].t_ns - t0) / 1e6:10.3f} ms  {hx}   |{asc}|")
        self.s_out.setPlainText("\n".join(lines))

    # ================================================================ probe page
    def _probe_page(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("Send any frame and see what comes back. Bytes are sent exactly as "
                           "typed, start code included (e.g. 'CC 01 18 …' or '91 12 34 00'). "
                           "Replies within the listen time are shown below and in Packet groups."))
        g = QGroupBox("Frame")
        f = QFormLayout(g)
        self.p_hex = QLineEdit("17 48 45 4C 4C 4F")
        self.p_hex.setFont(MONO)
        f.addRow("Bytes (hex)", self.p_hex)
        row = QHBoxLayout()
        self.p_break = QCheckBox("Send a break first")
        self.p_break.setChecked(True)
        self.p_brk = QDoubleSpinBox(decimals=1, maximum=1e6, value=176, suffix=" µs")
        self.p_mab = QDoubleSpinBox(decimals=1, maximum=1e6, value=12, suffix=" µs")
        row.addWidget(self.p_break)
        row.addWidget(QLabel("break"))
        row.addWidget(self.p_brk)
        row.addWidget(QLabel("MAB"))
        row.addWidget(self.p_mab)
        row.addStretch(1)
        f.addRow(row)
        row2 = QHBoxLayout()
        self.p_baud = QSpinBox(minimum=300, maximum=10_000_000, value=250000, suffix=" baud")
        self.p_par = QComboBox()
        self.p_par.addItems(["no parity", "even", "odd"])
        self.p_stop1 = QCheckBox("1 stop bit")
        self.p_7bit = QCheckBox("7 data bits")
        self.p_inv = QCheckBox("Inverted")
        self.p_gap = QSpinBox(maximum=60000, suffix=" µs gap")
        for wd in (self.p_baud, self.p_par, self.p_stop1, self.p_7bit, self.p_inv, self.p_gap):
            row2.addWidget(wd)
        row2.addStretch(1)
        f.addRow(row2)
        row3 = QHBoxLayout()
        self.listen = QSpinBox(minimum=1, maximum=60000, value=100, suffix=" ms listen")
        self.p_rep = QCheckBox("Repeat every")
        self.p_rep_ms = QSpinBox(minimum=20, maximum=60000, value=500, suffix=" ms")
        self.p_rep.toggled.connect(lambda on: (self.repeat.start(self.p_rep_ms.value()) if on
                                               else self.repeat.stop()))
        bs = QPushButton("Send")
        bs.clicked.connect(self._send_probe)
        for wd in (self.listen, self.p_rep, self.p_rep_ms, bs):
            row3.addWidget(wd)
        row3.addStretch(1)
        f.addRow(row3)
        self.p_info = QLabel("")
        f.addRow(self.p_info)
        v.addWidget(g)
        self.p_out = QPlainTextEdit()
        self.p_out.setReadOnly(True)
        self.p_out.setFont(MONO)
        v.addWidget(self.p_out, 1)
        return w

    def _send_probe(self):
        try:
            data = parse_hex(self.p_hex.text())
        except ValueError:
            self.p_info.setText("Couldn't read the hex bytes")
            return
        if not 1 <= len(data) <= 600:
            self.p_info.setText("Send 1 to 600 bytes")
            return
        if not self.caps & P.CAP_SEND_FRAME:
            self.p_info.setText("This firmware can't send custom frames yet. Update the firmware.")
            return
        flags = 0
        if not self.p_break.isChecked():
            flags |= P.SF_NO_BREAK
        if self.p_inv.isChecked():
            flags |= P.SF_INVERT
        flags |= [0, P.SF_PARITY_EVEN, P.SF_PARITY_ODD][self.p_par.currentIndex()]
        if self.p_stop1.isChecked():
            flags |= P.SF_ONE_STOP
        if self.p_7bit.isChecked():
            flags |= P.SF_7BIT
        self.send(P.cmd_send_frame(data, flags, int(self.p_brk.value() * 1000),
                                   int(self.p_mab.value() * 1000), int(1e12 / self.p_baud.value()),
                                   self.p_gap.value(), self.listen.value()))
        self.probe_sent_at = time.time()
        self.probe_replies = []
        self.p_info.setText(f"Sent {len(data)} bytes at {time.strftime('%H:%M:%S')}")

    def _refresh_probe(self):
        if self.probe_sent_at is None:
            return
        lines = [f"Replies to the last frame ({len(self.probe_replies)}):"]
        for p in self.probe_replies[-50:]:
            lines.append(f"  0x{p.start_code:02X}  {len(p.data):3d} bytes  "
                         f"{P.flag_text(p.flags) or 'ok':<20}  {p.data[:40].hex(' ')}")
        if not self.probe_replies:
            lines.append("  (nothing yet)")
        self.p_out.setPlainText("\n".join(lines))
