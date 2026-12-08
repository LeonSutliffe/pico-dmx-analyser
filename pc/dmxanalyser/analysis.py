"""Protocol-independent analysis engine: timing vs spec, errors, RDM, line health.

Pure Python, no Qt, so it can be tested and reused for log replay.
"""
from __future__ import annotations

import math
import statistics
from collections import deque
from dataclasses import dataclass, field

from . import protocol as P
from . import rdm as R

# ----------------------------------------------------------------- spec limits
# Values in microseconds. "rx" limits come from what a receiver must accept
# (violations are errors); "tx" limits are what a transmitter must produce
# (violations are warnings, most receivers still cope).
DMX_BREAK_RX_MIN = 88.0
DMX_BREAK_TX_MIN = 92.0
DMX_MAB_RX_MIN = 8.0
DMX_MAB_TX_MIN = 12.0
DMX_MARK_MAX = 1_000_000.0          # MAB, MBB, inter-slot all < 1 s
DMX_B2B_MIN = 1204.0                # break-to-break minimum (receiver)
DMX_B2B_MAX = 1_250_000.0           # longer = loss of data
DMX_BIT_MIN_NS = 3920
DMX_BIT_MAX_NS = 4080

RDM_BREAK_MIN = 176.0
RDM_BREAK_MAX = 352.0
RDM_MAB_MIN = 11.88
RDM_MAB_MAX = 88.0
RDM_INTERSLOT_MAX = 2100.0
RDM_RESPONSE_MAX = 2000.0           # responder turnaround
RDM_CONTROLLER_TIMEOUT = 2800.0     # controller gives up after this

LINE_CM_MIN, LINE_CM_MAX = -7.0, 12.0     # RS-485 common-mode range, volts
LINE_CM_WARN_MIN, LINE_CM_WARN_MAX = -1.0, 6.0
LINE_DIFF_RX_MIN = 0.2
LINE_DIFF_TX_MIN = 1.5
UNDECODED_GRACE_S = 1.0   # line switching this long with no packet = not decoding

ERROR, WARNING, INFO = "error", "warning", "info"


# ----------------------------------------------------------------- own-driver line checks
TX_D_SHORT = 0.2        # A-B below this while we drive mark = short
TX_D_HEAVY = 1.5        # RS-485 driver must give >= 1.5 V into 54 ohm
TX_D_LIGHT = 2.6        # above this the line is probably unterminated
TX_CM_NOMINAL = 1.65    # 3.3 V driver


def judge_tx_line(tl, v33_default=3.3):
    """Return (state, load_text, [(severity, key, title, detail)]) for a TxLine report."""
    out = []
    v33 = tl.v33 / 1000 if tl.v33 > 2000 else v33_default
    a, b = tl.a_mark / 1000, tl.b_mark / 1000
    d, dmin, dmax = tl.d_mark_avg / 1000, tl.d_mark_min / 1000, tl.d_mark_max / 1000
    load = ""
    if tl.n_mark == 0:
        return "unknown", "no idle-time readings yet", out
    cm = (a + b) / 2
    if d < TX_D_SHORT and dmax < 2 * TX_D_SHORT:
        if a < 0.4 and b < 0.4:
            out.append((ERROR, "tx_gnd", "Line shorted to ground",
                        f"A {a:.2f} V and B {b:.2f} V while driving (should be about 3 V and 0 V)"))
        else:
            out.append((ERROR, "tx_short", "A and B shorted together",
                        f"Only {d:.2f} V between A and B while driving mark (expect 1.5-3 V)"))
        load = "short circuit"
    else:
        if dmin < -TX_D_SHORT or (dmin < TX_D_SHORT and dmax > 1.0):
            out.append((ERROR, "tx_contention", "Another driver is fighting the line",
                        f"A-B dropped to {dmin:.2f} V while the analyser held mark. Another "
                        "controller or a faulty device is driving the line too"))
        if a < 0.4 and d < 1.0:
            out.append((ERROR, "tx_a_low", "A pulled to ground",
                        f"A only {a:.2f} V while driving high: A shorted to GND/shield"))
        if b > v33 - 0.4 and d < 1.0:
            out.append((ERROR, "tx_b_high", "B pulled high",
                        f"B {b:.2f} V while driving low: B shorted to a supply"))
        fighting = any(k == "tx_contention" for _s, k, _t, _d in out)
        if fighting:
            load = "unknown (another driver active)"
        elif d < TX_D_HEAVY:
            out.append((WARNING, "tx_heavy", "Line heavily loaded",
                        f"{d:.2f} V differential (spec min 1.5 V). Too many terminators, "
                        "too many devices, or a partial short"))
            load = "heavy"
        elif d > TX_D_LIGHT:
            load = "light (probably no terminator)"
        else:
            load = "normal (terminated)"
        if abs(cm - TX_CM_NOMINAL) > 1.0:
            out.append((WARNING, "tx_cm", "Line pulled away from its normal level",
                        f"Common mode {cm:.2f} V, expected about {TX_CM_NOMINAL} V. "
                        "Ground difference or a leaking device"))
    from . import protocol as _P  # local to avoid cycles in tooling
    names = {_P.TXL_AB_SHORT: ("tx_short", ERROR, "A and B shorted together"),
             _P.TXL_A_LOW: ("tx_a_low", ERROR, "A pulled to ground"),
             _P.TXL_B_HIGH: ("tx_b_high", ERROR, "B pulled high"),
             _P.TXL_CONTENTION: ("tx_contention", ERROR, "Another driver is fighting the line"),
             _P.TXL_HEAVY_LOAD: ("tx_heavy", WARNING, "Line heavily loaded"),
             _P.TXL_CM_RANGE: ("tx_cm", WARNING, "Line pulled away from its normal level")}
    have = {k for _s, k, _t, _d in out}
    for bit, (key, sev, title) in names.items():
        if tl.flags & bit and key not in have:
            out.append((sev, key, title, "Reported by the analyser"))
    if any(s == ERROR for s, *_ in out):
        state = ERROR
    elif out:
        state = WARNING
    else:
        state = "ok"
    return state, load, out
SEV_ORDER = {ERROR: 0, WARNING: 1, INFO: 2}

START_CODES = {
    0x00: "DMX (null start code)", 0xCC: "RDM", 0x17: "Text packet", 0x55: "Test packet",
    0x91: "Manufacturer ID", 0xCF: "System information", 0xFE: "RDM discovery response",
    0xAA: "RDM discovery response (no preamble)",
}


def sc_name(sc: int) -> str:
    return START_CODES.get(sc, f"Alternate start code 0x{sc:02X}")


@dataclass
class Issue:
    key: str
    severity: str
    title: str
    detail: str = ""
    count: int = 0
    first: float = 0.0
    last: float = 0.0


class Stat:
    """Running min/avg/max plus a recent history for plotting."""

    def __init__(self, history: int = 4000):
        self.reset()
        self.hist_t: deque = deque(maxlen=history)
        self.hist_v: deque = deque(maxlen=history)

    def reset(self):
        self.n = 0
        self.min = math.inf
        self.max = -math.inf
        self.sum = 0.0
        self.sumsq = 0.0
        self.last = None

    def add(self, t: float, v: float):
        self.n += 1
        self.min = min(self.min, v)
        self.max = max(self.max, v)
        self.sum += v
        self.sumsq += v * v
        self.last = v
        self.hist_t.append(t)
        self.hist_v.append(v)

    @property
    def avg(self):
        return self.sum / self.n if self.n else None

    @property
    def std(self):
        if self.n < 2:
            return None
        var = self.sumsq / self.n - (self.sum / self.n) ** 2
        return math.sqrt(max(var, 0.0))

    def clear(self):
        self.reset()
        self.hist_t.clear()
        self.hist_v.clear()


@dataclass
class RdmEvent:
    t: float                    # device seconds
    kind: str                   # "request", "response", "dub", "dub-collision"
    src: int | None
    dest: int | None
    summary: str
    ok: bool = True
    note: str = ""
    msg: R.RdmMessage | None = None


@dataclass
class Device:
    uid: int
    manufacturer: str = ""
    model: str = ""
    label: str = ""
    model_id: int | None = None
    start_address: int | None = None
    footprint: int | None = None
    personality: str = ""
    sw_version: int | None = None
    responses: int = 0
    nacks: int = 0
    no_response: int = 0
    last_seen: float = 0.0
    found_by: str = ""


@dataclass
class PendingRequest:
    msg: R.RdmMessage
    end_us: float
    t: float


class Analyzer:
    def __init__(self):
        self.packets: deque = deque(maxlen=5000)
        self.rdm_log: deque = deque(maxlen=5000)
        self.line_hist: deque = deque(maxlen=3000)
        self.edges: deque = deque(maxlen=200)
        self.log_lines: deque = deque(maxlen=2000)
        self.hello: P.Hello | None = None
        self.status: P.Status | None = None
        self.gen_status: P.GenStatus | None = None
        self.play_status: P.PlayStatus | None = None
        self.clear()

    # ------------------------------------------------------------ state
    def clear(self):
        self.packets.clear()
        self.rdm_log.clear()
        self.line_hist.clear()
        self.edges.clear()
        self.frame_hist: deque = deque(maxlen=4000)
        self.tx_hist: deque = deque(maxlen=3000)
        self.tx_state = None
        self.issues: dict[str, Issue] = {}
        self.devices: dict[int, Device] = {}
        self.dmx = bytearray(513)
        self.dmx_slots = 0
        self.sc_counts: dict[int, int] = {}
        self.total_packets = 0
        self.total_flags = 0
        self.stats = {k: Stat() for k in (
            "break", "mab", "mbb", "period", "rate", "gap_max", "gap_min", "bit", "slots",
            "rdm_break", "rdm_mab", "rdm_response", "cm", "diff", "rdm_ctl_break", "rdm_ctl_mab",
            "rdm_rsp_break", "rdm_rsp_mab", "rdm_interslot")}
        self.last_dmx_t: float | None = None
        self.last_any_end_us: float | None = None
        self.last_rx_pc: float | None = None
        self.periods: deque = deque(maxlen=200)
        self.rate_window: deque = deque()
        self.pending: PendingRequest | None = None
        self.prev_frames: deque = deque(maxlen=3)
        self.blips = [0] * 513
        self.changes = [0] * 513
        self.alt_events: deque = deque(maxlen=100)
        self.slot_hist: deque = deque(maxlen=8)
        self.cm_recent: deque = deque(maxlen=50)
        self.dub_collisions = 0
        self.dub_ok = 0
        self.signal = False
        self.lost_reported = False
        self.t0_us: float | None = None
        self.last_seq: int | None = None
        self.undecoded_since: float | None = None

    def resume(self):
        """Forget continuity after a pause or reconnect, so the time we weren't
        looking at the data isn't reported as a refresh gap, dropout or lost packets."""
        self.last_dmx_t = None
        self.last_any_end_us = None
        self.last_rx_pc = None
        self.rate_window.clear()
        self.pending = None
        self.prev_frames.clear()
        self.slot_hist.clear()
        self.last_seq = None
        self.lost_reported = False
        self.undecoded_since = None

    def _t(self, t_us: int) -> float:
        """Device time in seconds since first message."""
        if self.t0_us is None:
            self.t0_us = t_us
        return (t_us - self.t0_us) / 1e6

    def issue(self, key: str, severity: str, title: str, detail: str, t: float):
        it = self.issues.get(key)
        if it is None:
            it = self.issues[key] = Issue(key, severity, title, detail, 0, t, t)
        it.count += 1
        it.last = t
        it.detail = detail

    def sorted_issues(self):
        return sorted(self.issues.values(), key=lambda i: (SEV_ORDER[i.severity], -i.last))

    # ------------------------------------------------------------ input
    def feed(self, msg, pc_time: float = 0.0):
        if isinstance(msg, P.Packet):
            msg.pc_time = pc_time
            self.last_rx_pc = pc_time
            self._packet(msg)
        elif isinstance(msg, P.Line):
            self._line(msg)
        elif isinstance(msg, P.Status):
            self.status = msg
            if msg.dropped:
                self.issue("dropped", WARNING, "Analyser dropped data",
                           f"{msg.dropped} frames dropped (USB too slow?)", self._t(msg.uptime_us))
        elif isinstance(msg, P.TxLine):
            self._tx_line(msg)
        elif isinstance(msg, P.PlayStatus):
            self.play_status = msg
        elif isinstance(msg, P.GenStatus):
            self.gen_status = msg
        elif isinstance(msg, P.Hello):
            self.hello = msg
        elif isinstance(msg, P.Edges):
            self.edges.append(msg)
        elif isinstance(msg, P.Log):
            self.log_lines.append((pc_time, msg.text))

    @property
    def transmitting(self) -> bool:
        g, p = self.gen_status, self.play_status
        return bool((g and g.running) or (p and p.state in (1, 2, 3)))

    def tick(self, pc_time: float):
        """Call periodically from the UI to detect loss of signal."""
        if self.last_rx_pc is None:
            return
        gap = pc_time - self.last_rx_pc
        if self.transmitting:
            self.signal = False
            self.last_rx_pc = pc_time
            return
        if gap > 1.25:
            if self.signal:
                self.signal = False
            if not self.lost_reported:
                self.lost_reported = True
                t = (self.packets[-1].t_us - (self.t0_us or 0)) / 1e6 if self.packets else 0
                self.issue("los", ERROR, "Loss of signal", "No packets for more than 1.25 s", t)
        if self.pending and gap > 0.5:
            self._no_response(self.pending)
            self.pending = None

    # ------------------------------------------------------------ packets
    def _packet(self, p: P.Packet):
        t = self._t(p.t_us)
        self.packets.append(p)
        self.total_packets += 1
        self.signal = True
        self.lost_reported = False
        own = bool(p.flags & P.F_TX_OWN) or p.seq == P.SEQ_TX_OWN
        if own:
            pass
        elif self.last_seq is not None and p.seq != (self.last_seq + 1) & 0xFFFFFFFF:
            lost = (p.seq - self.last_seq - 1) & 0xFFFFFFFF
            if lost < 1_000_000:
                self.issue("seq_gap", WARNING, "Analyser skipped packets",
                           f"{lost} packet(s) not delivered over USB", t)
        if not own:
            self.last_seq = p.seq
        if self.pending is not None and not p.flags & P.F_NO_BREAK:
            is_resp = p.start_code == R.SC_RDM and len(p.data) > 20 and p.data[20] & 1
            if not is_resp or p.t_us - self.pending.end_us > RDM_CONTROLLER_TIMEOUT * 4:
                self._no_response(self.pending)
                self.pending = None
        sc = p.start_code
        self.sc_counts[sc] = self.sc_counts.get(sc, 0) + 1
        brk = p.break_ns / 1000
        mab = p.mab_ns / 1000

        is_dub_reply = bool(p.flags & P.F_NO_BREAK) and self.pending is not None and \
            self.pending.msg.pid == R.PID_DISC_UNIQUE_BRANCH
        if p.flags & P.F_FRAMING_ERROR and not is_dub_reply:
            self.total_flags += 1
            self.issue("framing", ERROR, "Framing errors",
                       f"{p.framing_errors} bad stop bit(s), first at slot {p.err_slot} "
                       f"({sc_name(sc)})", t)
        if p.flags & P.F_GLITCH or p.glitches:
            self.issue("glitch", ERROR, "Digital glitches",
                       f"{p.glitches} pulse(s) under 1 µs inside a packet (noise or reflections)", t)
        if p.flags & P.F_STOP2_SHORT:
            self.issue("stop2", WARNING, "Second stop bit cut short",
                       "Next start bit began inside the 2nd stop bit", t)
        if p.flags & P.F_NO_MAB:
            self.issue("no_mab", ERROR, "Break with no data after it", "", t)
        if p.flags & P.F_BREAK_IN_SLOT:
            self.issue("break_in_data", WARNING, "Packet cut short by a break",
                       f"After {p.n_slots} slots", t)
        if p.flags & P.F_TRUNCATED:
            self.issue("truncated", ERROR, "Packet longer than 513 slots",
                       f"{p.slot_count} slots", t)
        if p.flags & P.F_OVERRUN:
            self.issue("overrun", WARNING, "Analyser buffer overrun", "Some data was lost", t)

        bit_ns = p.bit_ps / 1000
        if p.bit_ps and p.n_slots > 4:
            self.stats["bit"].add(t, bit_ns)
            if not DMX_BIT_MIN_NS <= bit_ns <= DMX_BIT_MAX_NS:
                self.issue("bitrate", ERROR, "Bit rate out of spec",
                           f"Bit time {bit_ns:.0f} ns (spec 3920-4080 ns, i.e. 250 kbaud ±2%)", t)

        # break-to-break, independent of start code
        if not p.flags & P.F_NO_BREAK and self.packets and len(self.packets) > 1:
            prev = self._prev_break_packet()
            if prev is not None:
                b2b = (p.t_us - prev.t_us)
                if 0 < b2b < DMX_B2B_MIN:
                    self.issue("b2b_short", ERROR, "Packets too close together",
                               f"Break-to-break {b2b:.0f} µs (min {DMX_B2B_MIN:.0f} µs)", t)

        if sc == 0x00:
            self._dmx(p, t, brk, mab)
        elif sc == R.SC_RDM:
            self._rdm(p, t, brk, mab)
        elif sc in (0xFE, 0xAA) and p.flags & P.F_NO_BREAK:
            self._dub_response(p, t)
        elif p.flags & P.F_NO_BREAK and self.pending is not None:
            self._dub_response(p, t)
        else:
            if sc != 0x00:
                self.issue(f"asc_{sc:02X}", INFO, f"Start code 0x{sc:02X} seen", sc_name(sc), t)

        self.last_any_end_us = p.end_ns / 1000

    def _prev_break_packet(self):
        for q in list(self.packets)[-2::-1][:4]:
            if not q.flags & P.F_NO_BREAK:
                return q
        return None

    def _dmx(self, p: P.Packet, t: float, brk: float, mab: float):
        S = self.stats
        S["break"].add(t, brk)
        S["mab"].add(t, mab)
        S["slots"].add(t, p.n_slots - 1)
        if p.mbb_ns not in (0, P.UNKNOWN):
            S["mbb"].add(t, p.mbb_ns / 1000)
        if p.n_slots > 2 and p.gap_max_ns != P.UNKNOWN:
            S["gap_max"].add(t, p.gap_max_ns / 1000)
            S["gap_min"].add(t, p.gap_min_ns / 1000)

        if brk < DMX_BREAK_RX_MIN:
            self.issue("break_short", ERROR, "Break too short",
                       f"{brk:.1f} µs (receivers need ≥ {DMX_BREAK_RX_MIN:.0f} µs)", t)
        elif brk < DMX_BREAK_TX_MIN:
            self.issue("break_marginal", WARNING, "Break marginal",
                       f"{brk:.1f} µs (transmitters should send ≥ {DMX_BREAK_TX_MIN:.0f} µs)", t)
        if mab < DMX_MAB_RX_MIN:
            self.issue("mab_short", ERROR, "Mark after break too short",
                       f"{mab:.1f} µs (receivers need ≥ {DMX_MAB_RX_MIN:.0f} µs)", t)
        elif mab < DMX_MAB_TX_MIN:
            self.issue("mab_marginal", WARNING, "Mark after break marginal",
                       f"{mab:.1f} µs (transmitters should send ≥ {DMX_MAB_TX_MIN:.0f} µs)", t)
        if mab >= DMX_MARK_MAX or (p.gap_max_ns != P.UNKNOWN and
                                    p.gap_max_ns / 1000 >= DMX_MARK_MAX):
            self.issue("mark_long", ERROR, "Mark time ≥ 1 s", "MAB or inter-slot time too long", t)
        if p.n_slots <= 1:
            self.issue("empty", WARNING, "DMX packet with no channels", "Only a start code", t)

        # refresh rate / jitter / dropouts
        if self.last_dmx_t is not None:
            period = (t - self.last_dmx_t) * 1e3   # ms
            if period > 0:
                med = statistics.median(self.periods) if len(self.periods) >= 10 else None
                S["period"].add(t, period)
                if period * 1e3 > DMX_B2B_MAX:
                    self.issue("refresh_slow", ERROR, "Refresh gap over 1.25 s",
                               f"{period / 1000:.2f} s between DMX packets (receivers may time out)", t)
                elif med and period > 1.8 * med and period > 5 and (
                        self.last_any_end_us is None or
                        (p.t_us - self.last_any_end_us) / 1000 > 0.8 * med):
                    self.issue("dropout", WARNING, "Missing packets / dropout",
                               f"{period:.1f} ms gap, normal period {med:.1f} ms", t)
                self.periods.append(period)
        self.last_dmx_t = t
        self.rate_window.append(t)
        while self.rate_window and t - self.rate_window[0] > 1.0:
            self.rate_window.popleft()
        if len(self.rate_window) > 1:
            span = self.rate_window[-1] - self.rate_window[0]
            if span > 0:
                S["rate"].add(t, (len(self.rate_window) - 1) / span)

        # slot count changes (often a sign of two sources)
        self.slot_hist.append(p.n_slots)
        if len(self.slot_hist) >= 6:
            h = list(self.slot_hist)[-6:]
            if len(set(h)) == 2 and all(h[i] != h[i + 1] for i in range(5)):
                self.issue("conflict_slots", ERROR, "Possible two DMX sources",
                           f"Slot count alternates between {h[0] - 1} and {h[1] - 1}", t)

        # channel values, flicker and source conflicts
        data = p.data
        n = min(len(data), 513)
        frames = self.prev_frames
        if p.flags & P.F_FRAMING_ERROR:
            n = min(n, p.err_slot) if p.err_slot != 0xFFFF else n
        if len(frames) >= 2:
            f1, f2 = frames[-1], frames[-2]
            blip_ch = 0
            m = min(n, len(f1), len(f2))
            for ch in range(1, m):
                v, a, b = data[ch], f1[ch], f2[ch]
                if v != a:
                    self.changes[ch] += 1
                if abs(v - b) <= 4 and abs(a - v) >= 16 and abs(a - b) >= 16:
                    self.blips[ch] += 1
                    blip_ch += 1
            if blip_ch:
                self.issue("flicker", WARNING, "Channel flicker",
                           f"{blip_ch} channel(s) jumped for one frame and back", t)
            if blip_ch >= 4:
                self.alt_events.append(t)
                recent = [x for x in self.alt_events if t - x < 10]
                if len(recent) >= 5:
                    self.issue("conflict_data", ERROR, "Possible two DMX sources",
                               "Many channels flip between two sets of values on alternate packets", t)
        frames.append(bytes(data[:n]))
        self.frame_hist.append((t, frames[-1]))
        self.dmx[:n] = data[:n]
        self.dmx_slots = n - 1

    # ------------------------------------------------------------ RDM
    def _rdm(self, p: P.Packet, t: float, brk: float, mab: float):
        m = R.parse_rdm(p.data)
        if m is None:
            self.issue("rdm_bad", ERROR, "Malformed RDM packet", f"{p.n_slots} bytes", t)
            self.rdm_log.append(RdmEvent(t, "bad", None, None, "Malformed RDM packet", False,
                                         p.data[:32].hex(" ")))
            return
        notes = []
        ok = True
        if not m.checksum_ok:
            ok = False
            notes.append("bad checksum")
            self.issue("rdm_checksum", ERROR, "RDM checksum errors", R.fmt_uid(m.src), t)
        if not m.length_ok:
            ok = False
            notes.append("bad length")
            self.issue("rdm_length", ERROR, "RDM message length wrong", m.summary(), t)
        who = "Responder" if m.is_response else "Controller"
        self.stats["rdm_break"].add(t, brk)
        self.stats["rdm_mab"].add(t, mab)
        side = "rsp" if m.is_response else "ctl"
        self.stats[f"rdm_{side}_break"].add(t, brk)
        self.stats[f"rdm_{side}_mab"].add(t, mab)
        if p.gap_max_ns != P.UNKNOWN and p.n_slots > 1:
            self.stats["rdm_interslot"].add(t, p.gap_max_ns / 1000)
        if not RDM_BREAK_MIN <= brk <= RDM_BREAK_MAX:
            notes.append(f"break {brk:.0f} µs")
            self.issue(f"rdm_break_{who}", WARNING, f"RDM {who.lower()} break out of spec",
                       f"{brk:.1f} µs (spec 176-352 µs)", t)
        if not RDM_MAB_MIN <= mab <= RDM_MAB_MAX:
            notes.append(f"MAB {mab:.0f} µs")
            self.issue(f"rdm_mab_{who}", WARNING, f"RDM {who.lower()} MAB out of spec",
                       f"{mab:.1f} µs (spec 12-88 µs)", t)
        if p.gap_max_ns != P.UNKNOWN and p.gap_max_ns / 1000 > RDM_INTERSLOT_MAX:
            notes.append("inter-slot too long")
            self.issue("rdm_interslot", ERROR, "RDM inter-slot time too long",
                       f"{p.gap_max_ns / 1000:.0f} µs (max 2.1 ms)", t)

        if m.is_response:
            self._rdm_response(p, m, t, notes, ok)
        else:
            if self.pending is not None:
                self._no_response(self.pending)
            end_us = p.end_ns / 1000
            if not R.is_broadcast(m.dest):
                self.pending = PendingRequest(m, end_us, t)
            elif m.pid == R.PID_DISC_UNIQUE_BRANCH:
                self.pending = PendingRequest(m, end_us, t)
            else:
                self.pending = None
            self.rdm_log.append(RdmEvent(t, "request", m.src, m.dest, m.summary(), ok,
                                         ", ".join(notes), m))

    def _rdm_response(self, p, m: R.RdmMessage, t, notes, ok):
        req = self.pending
        if req is not None and req.msg.dest in (m.src,) and req.msg.tn == m.tn:
            dt = p.t_us - req.end_us
            self.stats["rdm_response"].add(t, dt)
            if dt > RDM_RESPONSE_MAX:
                notes.append(f"late: {dt:.0f} µs")
                self.issue("rdm_late", ERROR, "RDM response too late",
                           f"{R.fmt_uid(m.src)} answered after {dt:.0f} µs (max 2000 µs)", t)
            elif dt < 176:
                notes.append(f"early: {dt:.0f} µs")
                self.issue("rdm_early", WARNING, "RDM response too soon",
                           f"{R.fmt_uid(m.src)} answered after {dt:.0f} µs (min 176 µs)", t)
            else:
                notes.append(f"{dt:.0f} µs")
            self.pending = None
        elif req is not None and req.msg.dest == m.src:
            notes.append("transaction number mismatch")
            self.issue("rdm_tn", WARNING, "RDM transaction number mismatch", R.fmt_uid(m.src), t)
            self.pending = None
        dev = self._device(m.src, t, "response")
        dev.responses += 1
        if m.port_or_resp == 0x02:
            dev.nacks += 1
            ok = False
            self.issue(f"nack_{m.pid}", WARNING, f"RDM NACK: {m.pid_name}",
                       f"{R.fmt_uid(m.src)}: {m.nack_reason}", t)
        if m.port_or_resp == 0x00 and m.cc in (0x21, 0x31):
            self._learn(dev, m)
        self.rdm_log.append(RdmEvent(t, "response", m.src, m.dest, m.summary(), ok,
                                     ", ".join(notes), m))

    def _no_response(self, req: PendingRequest):
        m = req.msg
        if m.pid == R.PID_DISC_UNIQUE_BRANCH:
            return  # silence is normal in discovery
        dev = self.devices.get(m.dest)
        if dev:
            dev.no_response += 1
        self.issue("rdm_noresp", WARNING, "RDM request with no response",
                   f"{m.cc_name} {m.pid_name} to {R.fmt_uid(m.dest)}", req.t)
        self.rdm_log.append(RdmEvent(req.t, "timeout", m.dest, m.src, "No response", False,
                                     f"to {m.pid_name}", None))

    def _dub_response(self, p: P.Packet, t: float):
        d = R.parse_dub_response(p.data, bool(p.flags & P.F_FRAMING_ERROR))
        req = self.pending
        dt = None
        if req is not None:
            dt = p.t_us - req.end_us
            self.pending = None
        if d.uid is not None:
            self.dub_ok += 1
            dev = self._device(d.uid, t, "discovery")
            note = f"{dt:.0f} µs" if dt is not None else ""
            if dt is not None and dt > RDM_RESPONSE_MAX:
                self.issue("rdm_late", ERROR, "RDM response too late",
                           f"Discovery reply after {dt:.0f} µs (max 2000 µs)", t)
            self.rdm_log.append(RdmEvent(t, "dub", d.uid, None,
                                         f"Discovery reply from {R.fmt_uid(d.uid)}", True, note))
        else:
            self.dub_collisions += 1
            self.issue("rdm_collision", INFO, "RDM discovery collisions",
                       f"{self.dub_collisions} collided replies (normal with several devices "
                       "in one branch, but a constant stream means discovery is stuck)", t)
            self.rdm_log.append(RdmEvent(t, "dub-collision", None, None,
                                         "Discovery collision (overlapping replies)", False,
                                         p.data[:24].hex(" ")))

    def _device(self, uid: int, t: float, how: str) -> Device:
        dev = self.devices.get(uid)
        if dev is None:
            dev = self.devices[uid] = Device(uid, found_by=how)
        dev.last_seen = t
        return dev

    def _learn(self, dev: Device, m: R.RdmMessage):
        pd = m.pd
        if m.pid == R.PID_DEVICE_INFO:
            di = R.parse_device_info(pd)
            if di:
                dev.model_id = di.model_id
                dev.footprint = di.footprint
                dev.start_address = di.start_address
                dev.personality = f"{di.personality}/{di.personality_count}"
                dev.sw_version = di.sw_version
        elif m.pid == R.PID_DMX_START_ADDRESS and len(pd) >= 2:
            dev.start_address = int.from_bytes(pd[:2], "big")
        elif m.pid == R.PID_DEVICE_LABEL:
            dev.label = pd.decode("ascii", "replace").rstrip("\0")
        elif m.pid == R.PID_MANUFACTURER_LABEL:
            dev.manufacturer = pd.decode("ascii", "replace").rstrip("\0")
        elif m.pid == R.PID_DEVICE_MODEL_DESCRIPTION:
            dev.model = pd.decode("ascii", "replace").rstrip("\0")
        self._check_overlaps(dev.last_seen)

    def address_overlaps(self):
        devs = [d for d in self.devices.values()
                if d.start_address and d.footprint and d.start_address != 0xFFFF]
        out = []
        for i, a in enumerate(devs):
            for b in devs[i + 1:]:
                a0, a1 = a.start_address, a.start_address + a.footprint - 1
                b0, b1 = b.start_address, b.start_address + b.footprint - 1
                if a0 <= b1 and b0 <= a1:
                    out.append((a, b, max(a0, b0), min(a1, b1)))
        return out

    def _check_overlaps(self, t):
        for a, b, lo, hi in self.address_overlaps():
            key = f"overlap_{min(a.uid, b.uid)}_{max(a.uid, b.uid)}"
            if key not in self.issues:
                self.issue(key, WARNING, "DMX address overlap",
                           f"{a.label or R.fmt_uid(a.uid)} and {b.label or R.fmt_uid(b.uid)} "
                           f"share channels {lo}-{hi}", t or 0)

    # ------------------------------------------------------------ line monitor
    def _line(self, ln: P.Line):
        t = self._t(ln.t_us)
        if not ln.adc_ok:
            self.issue("adc_missing", INFO, "Line monitor not available",
                       "ADS1015 not detected, voltage checks are off", t)
            return
        self.line_hist.append((t, ln))
        a_sw = (ln.a_max - ln.a_min) / 1000
        b_sw = (ln.b_max - ln.b_min) / 1000
        cm = (ln.a_avg + ln.b_avg) / 2000
        d_hi, d_lo = ln.d_max / 1000, ln.d_min / 1000
        diff = max(abs(d_hi), abs(d_lo))
        self.stats["cm"].add(t, cm)
        self.stats["diff"].add(t, diff)
        self.cm_recent.append(cm)
        active = a_sw > 0.3 or b_sw > 0.3
        idle = self.status is not None and self.status.idle_ms > 200
        if idle and d_hi < -LINE_DIFF_RX_MIN:
            self.issue("reversed_idle", ERROR, "A and B reversed",
                       f"Idle line sits at {d_hi:.2f} V (A-B should be positive). "
                       "Swap pins 2 and 3, or use Invert", t)
        if idle and abs(ln.d_avg) / 1000 < LINE_DIFF_RX_MIN:
            self.issue("idle_undriven", WARNING, "Line idle and undriven",
                       f"A-B is {ln.d_avg / 1000:.2f} V with no data (no driver, or bias off)", t)
        if active:
            if a_sw < 0.15 and b_sw > 1.0:
                self.issue("line_a_dead", ERROR, "Line A not switching",
                           f"Only B is driving ({b_sw:.2f} V swing). Check pin 3 / A wire", t)
            elif b_sw < 0.15 and a_sw > 1.0:
                self.issue("line_b_dead", ERROR, "Line B not switching",
                           f"Only A is driving ({a_sw:.2f} V swing). Check pin 2 / B wire", t)
            if diff < LINE_DIFF_RX_MIN:
                self.issue("diff_low", ERROR, "Signal too weak",
                           f"About {diff:.2f} V differential (receivers need 0.2 V)", t)
            elif diff < LINE_DIFF_TX_MIN:
                self.issue("diff_marginal", WARNING, "Signal level low",
                           f"About {diff:.2f} V differential (transmitter should give ≥ 1.5 V)", t)
            if d_hi < LINE_DIFF_RX_MIN and d_lo < -1.0:
                self.issue("reversed", WARNING, "A and B may be reversed",
                           "Line is mostly negative (A below B). Swap pins 2 and 3, or use Invert", t)
            elif self._no_packets_for(t) or (self.total_packets > 20 and
                                             self.total_flags / self.total_packets > 0.5):
                self.issue("undecodable", WARNING, "Signal present but not decoding",
                           "The line is switching but packets are bad or missing. "
                           "A and B may be swapped (pins 2 and 3)", t)
        else:
            self.undecoded_since = None
        if not LINE_CM_MIN <= cm <= LINE_CM_MAX:
            self.issue("cm_range", ERROR, "Common-mode voltage out of range",
                       f"{cm:.2f} V vs analyser ground (RS-485 allows -7 to +12 V)", t)
        elif not LINE_CM_WARN_MIN <= cm <= LINE_CM_WARN_MAX:
            self.issue("cm_offset", WARNING, "Ground offset",
                       f"Common-mode {cm:.2f} V vs analyser ground", t)
        if len(self.cm_recent) >= 20:
            pp = max(self.cm_recent) - min(self.cm_recent)
            if pp > 0.5:
                self.issue("hum", WARNING, "Noise or hum on the line",
                           f"Common-mode moving by {pp:.2f} V", t)

    def _no_packets_for(self, t: float) -> bool:
        """True once the line has been switching for UNDECODED_GRACE_S with no packet.
        Right after Clear (or connect/resume) the analyser drops the partial packet and
        waits for the next break, so a line sample can arrive before the first packet."""
        if self.total_packets:
            self.undecoded_since = None
            return False
        if self.undecoded_since is None:
            self.undecoded_since = t
        return t - self.undecoded_since >= UNDECODED_GRACE_S

    def _tx_line(self, tl):
        t = self._t(tl.t_us)
        state, load, found = judge_tx_line(tl)
        self.tx_hist.append((t, tl))
        self.tx_state = (state, load, found)
        for sev, key, title, detail in found:
            self.issue(key, sev, title, detail, t)

    # ------------------------------------------------------------ helpers
    def latest_line(self):
        return self.line_hist[-1][1] if self.line_hist else None

    def flicker_channels(self, top: int = 20):
        lst = [(self.blips[ch], ch) for ch in range(1, 513) if self.blips[ch]]
        lst.sort(reverse=True)
        return [(ch, n) for n, ch in lst[:top]]
