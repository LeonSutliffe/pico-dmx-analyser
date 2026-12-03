"""Logic traces: the DMX receiver's raw edges and the two logic probe channels.

Pure data (numpy, no Qt) so it can be tested. Times are device uptime in ns,
the same time base as PACKET and EDGES.
"""
from __future__ import annotations

import numpy as np

from . import protocol as P

STD_BAUDS = (300, 600, 1200, 2400, 4800, 9600, 14400, 19200, 31250, 38400, 57600, 76800,
             115200, 230400, 250000, 460800, 500000, 921600, 1000000)


class Trace:
    """One channel: run start times and levels, oldest dropped past max_edges."""

    def __init__(self, max_edges: int = 2_000_000):
        self.max_edges = max_edges
        self.clear()

    def clear(self):
        self._t: list[np.ndarray] = []
        self._lv: list[np.ndarray] = []
        self._cache = None
        self.n = 0
        self.end_ns = None      # the last known level holds until here
        self.level = None       # level now (after the last run)
        self.dropped = 0

    def add(self, t_ns: int, runs, tick_hz: float, level_after=None, dropped: int = 0):
        self.dropped += dropped
        if runs:
            r = np.asarray(runs, dtype=np.uint32)
            lv = (r >> 31).astype(np.int8)
            ticks = (r & 0x7FFFFFFF).astype(np.float64)
            ends = np.cumsum(ticks) * (1e9 / tick_hz)
            starts = t_ns + np.concatenate(([0.0], ends[:-1]))
            self._t.append(starts)
            self._lv.append(lv)
            self.n += len(r)
            self._cache = None
            self.end_ns = t_ns + float(ends[-1])
            self.level = int(1 - lv[-1]) if level_after is None else int(level_after)
            if self.n > self.max_edges:
                self._trim()
        else:
            if level_after is not None:
                if self.level is not None and int(level_after) != self.level:
                    # missed an edge (dropped data): start a new run at this time
                    self._t.append(np.array([float(t_ns)]))
                    self._lv.append(np.array([int(level_after)], np.int8))
                    self.n += 1
                    self._cache = None
                self.level = int(level_after)
            if self.end_ns is None or t_ns > self.end_ns:
                self.end_ns = float(t_ns)

    def _trim(self):
        t, lv = self.arrays()
        keep = self.max_edges // 2
        self._t, self._lv = [t[-keep:].copy()], [lv[-keep:].copy()]
        self.n = keep
        self._cache = None

    def arrays(self):
        if self._cache is None:
            if self._t:
                t = np.concatenate(self._t)
                lv = np.concatenate(self._lv)
                self._t, self._lv = [t], [lv]   # keep it compact
            else:
                t, lv = np.zeros(0), np.zeros(0, np.int8)
            self._cache = (t, lv)
        return self._cache

    def window(self, a_ns: float, b_ns: float, now_ns: float | None = None):
        """Step-plot points (x in ns, y level) covering [a, b], or None if empty.
        now_ns: the latest time seen on any channel; the current level is drawn up to
        it (a quiet channel only reports every 100 ms)."""
        t, lv = self.arrays()
        if not len(t):
            return None
        end = self.end_ns if self.end_ns is not None else t[-1]
        if now_ns is not None and self.level is not None and now_ns > end:
            t = np.append(t, end)
            lv = np.append(lv, np.int8(self.level))
            end = now_ns
        b = min(b_ns, end)
        if b <= t[0] or a_ns >= end:
            return None
        i0 = max(int(np.searchsorted(t, a_ns, "right")) - 1, 0)
        i1 = int(np.searchsorted(t, b, "right"))
        x = t[i0:i1].copy()
        y = lv[i0:i1].astype(float)
        x[0] = max(x[0], a_ns)
        x = np.append(x, b)
        return x, y   # len(x) == len(y) + 1 (pyqtgraph stepMode="center")

    def stats(self, a_ns: float, b_ns: float) -> dict:
        """Edges, frequency, duty and pulse widths inside [a, b]."""
        t, lv = self.arrays()
        out = {"edges": 0, "freq": None, "duty": None, "min_high": None, "min_low": None,
               "baud": None, "level": self.level}
        if not len(t):
            return out
        end = self.end_ns if self.end_ns is not None else t[-1]
        b = min(b_ns, end)
        i0 = int(np.searchsorted(t, a_ns, "left"))
        i1 = int(np.searchsorted(t, b, "right"))
        edges_t, edges_lv = t[i0:i1], lv[i0:i1]
        out["edges"] = len(edges_t)
        # Duty over the window (time spent high)
        w = self.window(a_ns, b)
        if w is not None:
            x, y = w
            dur = np.diff(x)
            if dur.sum() > 0:
                out["duty"] = float((dur * y).sum() / dur.sum())
        # Whole pulses: between two edges inside the window
        if len(edges_t) >= 2:
            widths = np.diff(edges_t)
            lvls = edges_lv[:-1]
            hi, lo = widths[lvls == 1], widths[lvls == 0]
            if len(hi):
                out["min_high"] = float(hi.min())
            if len(lo):
                out["min_low"] = float(lo.min())
            rising = edges_t[edges_lv == 1]
            if len(rising) >= 2:
                out["freq"] = (len(rising) - 1) / ((rising[-1] - rising[0]) * 1e-9)
            shortest = min(v for v in (out["min_high"], out["min_low"]) if v is not None)
            out["baud"] = guess_baud(shortest)
        return out


def guess_baud(shortest_ns: float):
    """Nearest standard bit rate if the shortest pulse is within 4 % of one bit."""
    if not shortest_ns or shortest_ns <= 0:
        return None
    rate = 1e9 / shortest_ns
    best = min(STD_BAUDS, key=lambda b: abs(b - rate) / b)
    return best if abs(best - rate) / best < 0.04 else None


class LogicStore:
    """The three traces the Logic tab shows: probe CH1, CH2, and the DMX receiver."""
    CHANNELS = (0, 1, "rx")

    def __init__(self):
        self.traces = {k: Trace() for k in self.CHANNELS}

    def clear(self):
        for tr in self.traces.values():
            tr.clear()

    def feed(self, msg, tick_hz: float) -> bool:
        if isinstance(msg, P.LogicRuns):
            if msg.ch in (0, 1):
                self.traces[msg.ch].add(msg.t_ns, msg.runs, tick_hz, msg.level, msg.dropped)
                return True
        elif isinstance(msg, P.Edges):
            self.traces["rx"].add(msg.t_ns, msg.runs, tick_hz, None, msg.dropped)
            return True
        return False

    def latest_ns(self):
        ends = [tr.end_ns for tr in self.traces.values() if tr.end_ns is not None]
        return max(ends) if ends else None


def fmt_time(ns) -> str:
    if ns is None:
        return "–"
    if ns < 1e3:
        return f"{ns:.0f} ns"
    if ns < 1e6:
        return f"{ns / 1e3:.2f} µs"
    if ns < 1e9:
        return f"{ns / 1e6:.2f} ms"
    return f"{ns / 1e9:.3f} s"


def fmt_freq(hz) -> str:
    if hz is None:
        return "–"
    if hz >= 1e6:
        return f"{hz / 1e6:.3f} MHz"
    if hz >= 1e3:
        return f"{hz / 1e3:.3f} kHz"
    return f"{hz:.2f} Hz"
