"""Analysis > Standards: pass/fail of what was captured against DMX512-A, RDM and RS-485."""
from __future__ import annotations

import time

from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from . import compliance as C

COLOURS = {C.PASS: "#2e7d32", C.FAIL: "#c62828", C.MARGINAL: "#ef6c00", C.NA: "#888888"}
BANNER = {"ok": "#2e7d32", "marg": "#ef6c00", "fail": "#c62828", "none": "#666666"}


class StandardsTab(QWidget):
    def __init__(self, get_an, parent=None):
        super().__init__(parent)
        self.get_an = get_an
        self.rows: list[C.Row] = []
        self._last = 0.0
        lay = QVBoxLayout(self)
        self.banner = QLabel("No data yet")
        f = self.banner.font()
        f.setPointSize(f.pointSize() + 4)
        f.setBold(True)
        self.banner.setFont(f)
        self.banner.setMargin(8)
        lay.addWidget(self.banner)
        top = QHBoxLayout()
        self.sub = QLabel("")
        self.sub.setWordWrap(True)
        top.addWidget(self.sub, 1)
        self.btn_copy = QPushButton("Copy as text")
        self.btn_copy.clicked.connect(self.copy)
        top.addWidget(self.btn_copy)
        lay.addLayout(top)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Standard", "Check", "Limit", "Measured", "Result",
                                              "Note"])
        h = self.table.horizontalHeader()
        for c in range(5):
            h.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        h.setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setWordWrap(True)
        lay.addWidget(self.table, 1)
        note = QLabel("Judged on everything captured since the last Clear. Receiver limits are "
                      "used for timing (what a fixture must accept); transmitter limits are shown "
                      "as MARGINAL. 'not seen' means nothing was captured to judge it by.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray")
        lay.addWidget(note)

    def refresh(self, force=False):
        now = time.monotonic()
        if not force and now - self._last < 1.0:
            return
        self._last = now
        an = self.get_an()
        self.rows = C.build_report(an)
        text, fails, marg, tested = C.overall(self.rows)
        kind = "none" if not tested else "fail" if fails else "marg" if marg else "ok"
        self.banner.setText(text)
        self.banner.setStyleSheet(f"color: white; background: {BANNER[kind]}; border-radius: 4px")
        self.sub.setText(f"{tested} of {len(self.rows)} checks had data: {fails} failed, "
                         f"{marg} marginal. Based on {an.total_packets:,} packets.")
        t = self.table
        t.setRowCount(len(self.rows))
        bold = QFont()
        bold.setBold(True)
        for i, r in enumerate(self.rows):
            for c, v in enumerate((r.section, r.item, r.limit, r.measured, r.verdict, r.note)):
                it = t.item(i, c)
                if it is None:
                    it = QTableWidgetItem()
                    t.setItem(i, c, it)
                if it.text() != v:
                    it.setText(v)
                if c == 4:
                    it.setForeground(QColor(COLOURS.get(r.verdict, "#000")))
                    it.setFont(bold)
        t.resizeRowsToContents()

    def as_text(self) -> str:
        text, fails, marg, tested = C.overall(self.rows)
        out = [f"Standards check: {text} ({fails} failed, {marg} marginal, {tested} tested)", ""]
        sec = None
        for r in self.rows:
            if r.section != sec:
                sec = r.section
                out.append(f"== {sec} ==")
            out.append(f"[{r.verdict:>8}] {r.item}: {r.measured}  (limit {r.limit})"
                       + (f"  {r.note}" if r.note else ""))
        return "\n".join(out)

    def copy(self):
        QApplication.clipboard().setText(self.as_text())
