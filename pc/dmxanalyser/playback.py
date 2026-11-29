"""Turn a recording into line-level runs the analyser can play back (PLAY_RUNS).

Two ways:
- exact: from recorded EDGES (raw line runs), so every glitch and timing quirk is
  reproduced to the capture's resolution;
- rebuilt: from PACKET records (break, MAB, bit time, gaps, data, framing errors,
  glitches), drawn as runs by the PC. Faults can be kept or cleaned up.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import protocol as P
from .sources import read_log

DEFAULT_TICK_HZ = 150_000_000
GLITCH_NS = 500


@dataclass
class Recording:
    path: str
    packets: list = field(default_factory=list)    # P.Packet, in order
    edges: list = field(default_factory=list)      # P.Edges, in order
    tick_hz: int = DEFAULT_TICK_HZ
    edges_dropped: int = 0

    @property
    def duration_s(self) -> float:
        t = [p.t_ns for p in self.packets] + [e.t_ns for e in self.edges]
        return (max(t) - min(t)) / 1e9 if len(t) > 1 else 0.0

    @property
    def t0_ns(self) -> int:
        t = [p.t_ns for p in self.packets] + [e.t_ns for e in self.edges]
        return min(t) if t else 0

    def edge_coverage(self) -> float:
        """Fraction of the recording covered by raw edges (0..1)."""
        if not self.edges or self.duration_s <= 0:
            return 0.0
        hz = self.tick_hz
        covered = sum(sum(r & 0x7FFFFFFF for r in e.runs) for e in self.edges) / hz
        return min(1.0, covered / self.duration_s)


def load_recording(path: str) -> Recording:
    return load_recordings([path])


def load_recordings(paths) -> Recording:
    """Load one recording, or several parts of a long-term log, in order."""
    rec = Recording(";".join(paths))
    for _t, msg in (m for p in paths for m in read_log(p)):
        if isinstance(msg, P.Hello) and msg.tick_hz:
            rec.tick_hz = msg.tick_hz
        elif isinstance(msg, P.Packet):
            if not (msg.flags & P.F_TX_OWN):
                rec.packets.append(msg)
        elif isinstance(msg, P.Edges):
            rec.edges.append(msg)
            rec.edges_dropped += msg.dropped
    return rec


# --------------------------------------------------------------------- run building
class RunWriter:
    """Accumulates (level, ns) segments and emits u16 runs at the device tick rate.

    Keeps fractional ticks so long recordings don't drift."""

    def __init__(self, tick_hz: int):
        self.tick_ns = 1e9 / tick_hz
        self.level = 1
        self.acc_ns = 0.0
        self.carry = 0.0
        self.out: list[int] = []

    def seg(self, level: int, ns: float):
        if ns <= 0:
            return
        if level != self.level:
            self._flush()
            self.level = level
        self.acc_ns += ns

    def _flush(self):
        exact = self.acc_ns / self.tick_ns + self.carry
        ticks = int(round(exact))
        self.carry = exact - ticks
        self.acc_ns = 0.0
        lvl = 0x8000 if self.level else 0
        while ticks > 0:
            n = min(ticks, P.RUN_MAX)
            self.out.append(lvl | n)
            ticks -= n

    def take(self) -> list[int]:
        out, self.out = self.out, []
        return out

    def finish(self) -> list[int]:
        self._flush()
        return self.take()


@dataclass
class RebuildOptions:
    include_rdm: bool = True        # RDM requests, replies and discovery replies
    include_other_sc: bool = True   # text, test, manufacturer start codes...
    keep_faults: bool = True        # framing errors, glitches, short break/MAB, bit rate
    start_s: float = 0.0
    end_s: float | None = None
    max_idle_s: float = 2.0         # cap very long silences


def _wanted(p: P.Packet, o: RebuildOptions) -> bool:
    sc = p.start_code
    if sc == 0x00 and not p.flags & P.F_NO_BREAK:
        return True
    if sc == 0xCC or p.flags & P.F_NO_BREAK:
        return o.include_rdm
    return o.include_other_sc


def _draw_packet(w: RunWriter, p: P.Packet, keep_faults: bool):
    bit = p.bit_ps / 1000 if (p.bit_ps and keep_faults) else 4000.0
    if not keep_faults:
        bit = 4000.0
    n = len(p.data)
    brk, mab = p.break_ns, p.mab_ns
    if not keep_faults and not p.flags & P.F_NO_BREAK:
        brk, mab = max(brk, 92_000), max(mab, 12_000)
    # distribute the inter-slot mark time the packet really had
    gaps_total = p.length_ns - brk - mab - n * 11 * bit
    gap = max(0.0, gaps_total / (n - 1)) if n > 1 else 0.0
    if p.gap_min_ns != P.UNKNOWN and n > 1:
        gap = max(gap, 0.0)
    err_slot = p.err_slot if (keep_faults and p.flags & P.F_FRAMING_ERROR) else -1
    glitch_slot = n // 2 if (keep_faults and (p.glitches or p.flags & P.F_GLITCH)) else -1
    stop2_short = keep_faults and p.flags & P.F_STOP2_SHORT
    if brk:
        w.seg(0, brk)
        w.seg(1, mab)
    for i, b in enumerate(p.data):
        w.seg(0, bit)                                   # start bit
        for k in range(8):
            w.seg((b >> k) & 1, bit)
        if i == err_slot:
            w.seg(0, bit)                               # stop bit low = framing error
            w.seg(1, bit)
        elif i == glitch_slot:
            w.seg(1, bit * 1.5 - GLITCH_NS / 2)
            w.seg(0, GLITCH_NS)
            w.seg(1, bit * 0.5 - GLITCH_NS / 2)
        else:
            w.seg(1, bit * (1.5 if stop2_short and i == 1 else 2))
        if i < n - 1:
            w.seg(1, gap)


def runs_from_packets(rec: Recording, opts: RebuildOptions, tick_hz: int, chunk: int = 600):
    """Yield lists of u16 runs (about `chunk` long), drawn from the packet records."""
    w = RunWriter(tick_hz)
    t0 = rec.t0_ns
    prev_end = None
    for p in rec.packets:
        rel = (p.t_ns - t0) / 1e9
        if rel < opts.start_s:
            continue
        if opts.end_s is not None and rel > opts.end_s:
            break
        if not _wanted(p, opts):
            continue
        idle = 1_000_000 if prev_end is None else p.t_ns - prev_end
        idle = min(max(idle, 0), opts.max_idle_s * 1e9)
        if not opts.keep_faults:
            idle = max(idle, 8_000)
        w.seg(1, max(idle, 1000))
        _draw_packet(w, p, opts.keep_faults)
        prev_end = p.t_ns + p.length_ns
        if len(w.out) >= chunk:
            yield w.take()
    w.seg(1, 1_000_000)
    tail = w.finish()
    if tail:
        yield tail


def runs_from_edges(rec: Recording, tick_hz: int, start_s: float = 0.0,
                    end_s: float | None = None, chunk: int = 600, max_idle_s: float = 2.0):
    """Yield u16 runs from raw EDGES captures (exact playback)."""
    w = RunWriter(tick_hz)
    src_ns = 1e9 / rec.tick_hz
    t0 = rec.t0_ns
    prev_end = None
    for e in rec.edges:
        rel = (e.t_ns - t0) / 1e9
        if rel < start_s:
            continue
        if end_s is not None and rel > end_s:
            break
        if prev_end is not None and e.t_ns > prev_end:
            w.seg(1, min(e.t_ns - prev_end, max_idle_s * 1e9))   # gap between captures: mark
        t = e.t_ns
        for r in e.runs:
            ns = (r & 0x7FFFFFFF) * src_ns
            w.seg((r >> 31) & 1, ns)
            t += ns
        prev_end = t
        if len(w.out) >= chunk:
            yield w.take()
    w.seg(1, 1_000_000)
    tail = w.finish()
    if tail:
        yield tail


def runs_duration_s(runs, tick_hz: int) -> float:
    return sum(r & P.RUN_MAX for r in runs) / tick_hz


# --------------------------------------------------------------------- test helper
def decode_runs(runs, tick_hz: int):
    """Minimal DMX receiver over u16 runs, used by tests to check playback output.

    Returns a list of dicts: break_us, mab_us, data (bytes), framing (list of slots)."""
    tick_ns = 1e9 / tick_hz
    segs = []
    for r in runs:
        lvl, ns = (r >> 15) & 1, (r & P.RUN_MAX) * tick_ns
        if segs and segs[-1][0] == lvl:
            segs[-1][1] += ns
        else:
            segs.append([lvl, ns])
    # sample-based decode at 100 ns
    level_at = []
    t = 0.0
    bounds = []
    for lvl, ns in segs:
        bounds.append((t, t + ns, lvl))
        t += ns
    total = t

    def seg_at(time):
        lo, hi = 0, len(bounds) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            a, b, lv = bounds[mid]
            if time < a:
                hi = mid - 1
            elif time >= b:
                lo = mid + 1
            else:
                return bounds[mid]
        return (time, time, 1)

    def level(time):
        return seg_at(time)[2]

    packets = []
    i = 0
    while i < len(bounds):
        a, b, lv = bounds[i]
        if lv == 0 and b - a >= 88_000:
            brk = b - a
            mab = bounds[i + 1][1] - bounds[i + 1][0] if i + 1 < len(bounds) else 0
            t = bounds[i + 1][1] if i + 1 < len(bounds) else total
            data, framing = bytearray(), []
            bit = 4000.0
            while t < total:
                # find next start bit (falling edge)
                while t < total and level(t) == 1:
                    t = max(seg_at(t)[1], t + 1)
                if t >= total:
                    break
                # a break (long low) ends the packet
                sa, sb, _lv = seg_at(t)
                if sb - t >= 80_000:
                    break
                start = t
                v = 0
                for k in range(8):
                    if level(start + bit * (1.5 + k)):
                        v |= 1 << k
                if not level(start + bit * 9.5):
                    framing.append(len(data))
                data.append(v)
                t = start + bit * 10
                if len(data) > 600:
                    break
            packets.append({"break_us": brk / 1000, "mab_us": mab / 1000, "data": bytes(data),
                            "framing": framing})
            # skip to the segment containing t
            while i < len(bounds) and bounds[i][1] <= t:
                i += 1
            continue
        i += 1
    return packets
