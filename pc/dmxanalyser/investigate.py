"""Tools for reverse-engineering unknown / proprietary traffic on the line.

- group packets by "shape" (start code, break or not, length) and keep per-group stats
- per-byte-position statistics: constant, counter, ASCII, varying, value range
- guess trailing checksums (sum8, xor8, 2's complement, sum16, CRC-8, CRC-16 variants)
- note how quickly a group follows another one (reply / back-channel detection)
- byte diffs between packets
- user field notes (offset, length, type, name) decoded per packet
- a software UART over raw edges, with auto baud, for frames that aren't 250k 8N2
"""
from __future__ import annotations

import json
import os
import statistics
import struct
from collections import Counter, deque
from dataclasses import dataclass, field

from . import protocol as P

KNOWN_SC = {0x00: "DMX", 0xCC: "RDM", 0xFE: "RDM discovery reply", 0xAA: "RDM disc. reply",
            0x17: "Text (ASCII)", 0x55: "Test packet", 0x91: "Manufacturer ID (E1.11)",
            0xCF: "System information", 0xF0: "UTF-8 text", 0xCE: "RDM (alt)"}
COMMON_BAUDS = [1200, 2400, 4800, 9600, 14400, 19200, 31250, 38400, 57600, 62500, 76800, 100000,
                115200, 125000, 230400, 250000, 460800, 500000, 921600, 1000000, 2000000]


def group_key(p: P.Packet) -> tuple:
    return (p.start_code, bool(p.flags & P.F_NO_BREAK), len(p.data))


def key_text(k: tuple) -> str:
    sc, nb, n = k
    name = KNOWN_SC.get(sc, "unknown")
    return f"0x{sc:02X} {name}, {'no break' if nb else 'break'}, {n} bytes"


# --------------------------------------------------------------------- checksums
def _crc8(data, poly=0x07, init=0x00):
    c = init
    for b in data:
        c ^= b
        for _ in range(8):
            c = ((c << 1) ^ poly) & 0xFF if c & 0x80 else (c << 1) & 0xFF
    return c


def _crc16(data, poly, init, refin):
    c = init
    for b in data:
        if refin:
            c ^= b
            for _ in range(8):
                c = (c >> 1) ^ poly if c & 1 else c >> 1
        else:
            c ^= b << 8
            for _ in range(8):
                c = ((c << 1) ^ poly) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c & 0xFFFF


CHECKSUMS_1 = {
    "sum8": lambda d: sum(d) & 0xFF,
    "xor8": lambda d: _xor(d),
    "two's complement sum8": lambda d: (-sum(d)) & 0xFF,
    "inverted sum8": lambda d: (~sum(d)) & 0xFF,
    "CRC-8": lambda d: _crc8(d),
    "CRC-8/MAXIM": lambda d: _crc8_maxim(d),
}
CHECKSUMS_2 = {
    "sum16 (RDM style)": lambda d: sum(d) & 0xFFFF,
    "CRC-16/CCITT-FALSE": lambda d: _crc16(d, 0x1021, 0xFFFF, False),
    "CRC-16/XMODEM": lambda d: _crc16(d, 0x1021, 0x0000, False),
    "CRC-16/MODBUS": lambda d: _crc16(d, 0xA001, 0xFFFF, True),
    "CRC-16/KERMIT": lambda d: _crc16(d, 0x8408, 0x0000, True),
}


def _xor(d):
    x = 0
    for b in d:
        x ^= b
    return x


def _crc8_maxim(d):
    c = 0
    for b in d:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0x8C if c & 1 else c >> 1
    return c


def guess_checksum(packets, min_hits=0.95):
    """Try checksums over bytes [skip:-k] of each packet; return list of matching names."""
    pk = [bytes(p) for p in packets if len(p) >= 4][-200:]
    if len(pk) < 3:
        return []
    found = []
    for skip in (0, 1):
        for name, fn in CHECKSUMS_1.items():
            ok = sum(1 for d in pk if fn(d[skip:-1]) == d[-1])
            if ok >= min_hits * len(pk):
                found.append(f"{name} in last byte (from byte {skip})")
        for name, fn in CHECKSUMS_2.items():
            ok_be = sum(1 for d in pk if fn(d[skip:-2]) == (d[-2] << 8 | d[-1]))
            ok_le = sum(1 for d in pk if fn(d[skip:-2]) == (d[-1] << 8 | d[-2]))
            if ok_be >= min_hits * len(pk):
                found.append(f"{name} big-endian in last 2 bytes (from byte {skip})")
            if ok_le >= min_hits * len(pk):
                found.append(f"{name} little-endian in last 2 bytes (from byte {skip})")
    # a checksum that's always equal to a constant is not informative
    if len({d[-1] for d in pk}) == 1:
        found = [f for f in found if "last 2" in f]
    return found


# --------------------------------------------------------------------- byte stats
def byte_stats(packets):
    """Per offset: dict(min, max, distinct, last, kind)."""
    pk = [bytes(p) for p in packets][-500:]
    if not pk:
        return []
    n = max(len(d) for d in pk)
    out = []
    for i in range(n):
        col = [d[i] for d in pk if len(d) > i]
        dist = len(set(col))
        kind = "constant" if dist == 1 else "varies"
        if dist > 2 and len(col) > 3:
            steps = [(col[k + 1] - col[k]) & 0xFF for k in range(len(col) - 1)]
            c = Counter(steps).most_common(1)[0]
            if c[0] in (1, 255) and c[1] >= 0.8 * len(steps):
                kind = "counter (+1)" if c[0] == 1 else "counter (−1)"
        if dist > 1 and all(32 <= v < 127 for v in col):
            kind += ", ASCII"
        if dist > 1 and len(set(v & 0xF0 for v in col)) == 1:
            kind += ", low nibble only"
        out.append({"offset": i, "min": min(col), "max": max(col), "distinct": dist,
                    "last": col[-1], "kind": kind})
    return out


def diff_bytes(a: bytes, b: bytes):
    n = max(len(a), len(b))
    return [i for i in range(n) if (a[i] if i < len(a) else None) != (b[i] if i < len(b) else None)]


# --------------------------------------------------------------------- field notes
FIELD_TYPES = ["u8", "u16 BE", "u16 LE", "u32 BE", "u32 LE", "ASCII", "bits", "hex"]


@dataclass
class FieldNote:
    offset: int
    length: int
    name: str
    ftype: str = "u8"

    def decode(self, data: bytes) -> str:
        d = data[self.offset:self.offset + self.length]
        if len(d) < self.length:
            return ""
        t = self.ftype
        try:
            if t == "u8":
                return " ".join(str(b) for b in d)
            if t in ("u16 BE", "u16 LE"):
                return str(int.from_bytes(d[:2], "big" if "BE" in t else "little"))
            if t in ("u32 BE", "u32 LE"):
                return str(int.from_bytes(d[:4], "big" if "BE" in t else "little"))
            if t == "ASCII":
                return d.decode("ascii", "replace")
            if t == "bits":
                return " ".join(f"{b:08b}" for b in d)
        except (ValueError, IndexError):
            return ""
        return d.hex(" ")


class Notes:
    """Field notes per group, saved as JSON so they survive restarts."""

    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(os.path.expanduser("~"), "DMX logs",
                                         "protocol_notes.json")
        self.groups: dict[str, list[FieldNote]] = {}
        self.titles: dict[str, str] = {}
        self.load()

    @staticmethod
    def gid(k: tuple) -> str:
        sc, nb, n = k
        return f"{sc:02X}-{'nb' if nb else 'b'}-{n}"

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return
        self.titles = d.get("titles", {})
        self.groups = {g: [FieldNote(**x) for x in v] for g, v in d.get("fields", {}).items()}

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"titles": self.titles,
                       "fields": {g: [vars(x) for x in v] for g, v in self.groups.items()}},
                      f, indent=1)

    def fields(self, k) -> list[FieldNote]:
        return self.groups.get(self.gid(k), [])

    def add(self, k, note: FieldNote):
        self.groups.setdefault(self.gid(k), []).append(note)
        self.groups[self.gid(k)].sort(key=lambda x: x.offset)
        self.save()

    def remove(self, k, idx):
        lst = self.groups.get(self.gid(k), [])
        if 0 <= idx < len(lst):
            lst.pop(idx)
            self.save()


# --------------------------------------------------------------------- grouping
@dataclass
class Group:
    key: tuple
    count: int = 0
    first_t: float = 0.0
    last_t: float = 0.0
    packets: deque = field(default_factory=lambda: deque(maxlen=500))   # (t, data, Packet)
    after: Counter = field(default_factory=Counter)        # previous group key -> count
    latency_us: deque = field(default_factory=lambda: deque(maxlen=200))
    framing: int = 0
    own: int = 0

    @property
    def rate_hz(self) -> float:
        span = self.last_t - self.first_t
        return (self.count - 1) / span if span > 0 and self.count > 1 else 0.0


class Investigator:
    def __init__(self):
        self.groups: dict[tuple, Group] = {}
        self.prev: P.Packet | None = None
        self.prev_key = None
        self.t0 = None
        self.total = 0

    def clear(self):
        self.__init__()

    def feed(self, p: P.Packet):
        if self.t0 is None:
            self.t0 = p.t_ns
        t = (p.t_ns - self.t0) / 1e9
        k = group_key(p)
        g = self.groups.get(k)
        if g is None:
            g = self.groups[k] = Group(k, first_t=t)
        g.count += 1
        g.last_t = t
        g.packets.append((t, bytes(p.data), p))
        self.total += 1
        if p.flags & P.F_FRAMING_ERROR:
            g.framing += 1
        if p.flags & P.F_TX_OWN:
            g.own += 1
        if self.prev is not None:
            g.after[self.prev_key] += 1
            g.latency_us.append((p.t_ns - self.prev.end_ns) / 1000)
        self.prev, self.prev_key = p, k

    def follows(self, g: Group):
        """Most common preceding group and the median gap, as text."""
        if not g.after:
            return ""
        k, n = g.after.most_common(1)[0]
        lat = statistics.median(g.latency_us) if g.latency_us else 0
        share = n / sum(g.after.values())
        if k == g.key:
            return f"repeats, gap ≈ {lat:,.0f} µs"
        return f"after 0x{k[0]:02X}/{k[2]}B ({share:.0%}), gap ≈ {lat:,.0f} µs"

    def unusual(self):
        """Groups that aren't plain DMX or RDM: likely proprietary."""
        return [g for g in self.groups.values()
                if g.key[0] not in (0x00, 0xCC, 0xFE, 0xAA) or (g.key[0] == 0 and g.key[1])]


# --------------------------------------------------------------------- soft UART
def edges_to_segments(edges_msgs, tick_hz):
    """[(t_ns, level, dur_ns)] from EDGES messages."""
    tick_ns = 1e9 / tick_hz
    out = []
    for e in edges_msgs:
        t = e.t_ns
        for r in e.runs:
            ns = (r & 0x7FFFFFFF) * tick_ns
            out.append((t, (r >> 31) & 1, ns))
            t += ns
    return out


def guess_baud(segments):
    """Estimate the bit rate from the shortest common pulse widths."""
    widths = sorted(d for _t, _l, d in segments if d > 50)
    if len(widths) < 10:
        return None
    lo = widths[: max(5, len(widths) // 10)]
    unit = statistics.median(lo)
    # refine: widths should be near multiples of the unit
    multiples = [w / round(w / unit) for w in widths[: len(widths) // 2] if round(w / unit) >= 1]
    unit = statistics.median(multiples) if multiples else unit
    raw = 1e9 / unit
    best = min(COMMON_BAUDS, key=lambda b: abs(b - raw) / b)
    return best if abs(best - raw) / best < 0.05 else int(round(raw))


@dataclass
class UartByte:
    t_ns: float
    value: int
    framing: bool
    parity_err: bool


def soft_uart(segments, baud, data_bits=8, parity="none", stop_bits=1, invert=False):
    """Decode bytes from line segments at any baud. Returns [UartByte]."""
    if not segments:
        return []
    bit = 1e9 / baud
    starts = [s[0] for s in segments]
    import bisect

    def level(t):
        i = bisect.bisect_right(starts, t) - 1
        if i < 0:
            return 1
        t0, lv, d = segments[i]
        if t > t0 + d:
            return 1
        return (1 - lv) if invert else lv

    out = []
    t_end = segments[-1][0] + segments[-1][2]
    i = 0
    n_seg = len(segments)
    t = segments[0][0]
    frame_bits = 1 + data_bits + (0 if parity == "none" else 1) + stop_bits
    while i < n_seg:
        t0, lv, d = segments[i]
        lv = (1 - lv) if invert else lv
        if lv == 0 and t0 >= t:
            start = t0
            if level(start + bit / 2) != 0:       # too short to be a start bit
                i += 1
                continue
            v = 0
            ones = 0
            for k in range(data_bits):
                b = level(start + bit * (1.5 + k))
                v |= b << k
                ones += b
            pe = False
            pos = 1 + data_bits
            if parity != "none":
                pb = level(start + bit * (pos + 0.5))
                ones += pb
                pe = (ones % 2 == 1) if parity == "even" else (ones % 2 == 0)
                pos += 1
            fe = not all(level(start + bit * (pos + s + 0.5)) for s in range(stop_bits))
            out.append(UartByte(start, v, fe, pe))
            t = start + bit * (frame_bits - stop_bits + 0.5)
            while i < n_seg and segments[i][0] < t:
                i += 1
            continue
        i += 1
    return out


def split_messages(bytes_list, baud, gap_chars=3.5):
    """Group decoded bytes into messages separated by idle gaps (Modbus-style 3.5 chars)."""
    if not bytes_list:
        return []
    char_ns = 11 * 1e9 / baud
    msgs = [[bytes_list[0]]]
    for a, b in zip(bytes_list, bytes_list[1:]):
        if b.t_ns - a.t_ns > (1 + gap_chars) * char_ns:
            msgs.append([])
        msgs[-1].append(b)
    return msgs
