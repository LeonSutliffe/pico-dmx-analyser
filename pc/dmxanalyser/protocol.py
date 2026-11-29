"""USB protocol v1: COBS framing, CRC-16/CCITT-FALSE, message encode/decode.

See protocol/USB_PROTOCOL.md for the authoritative spec.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

PROTO_VERSION = 1

# Device -> PC
MSG_HELLO = 0x01
MSG_PACKET = 0x10
MSG_EDGES = 0x11
MSG_LINE = 0x20
MSG_STATUS = 0x30
MSG_LOG = 0x7F
# PC -> Device
CMD_GET_INFO = 0x80
CMD_SET_RELAYS = 0x81
CMD_SET_STREAM = 0x82
CMD_SEND_RDM = 0x83
CMD_REBOOT_BOOTSEL = 0x85
CMD_SET_INVERT = 0x86
CMD_RESET_STATS = 0x87

STREAM_PACKET = 0x01
STREAM_EDGES = 0x02
STREAM_LINE = 0x04

# PACKET flags
F_NO_BREAK = 1 << 0
F_SHORT_BREAK = 1 << 1
F_SHORT_MAB = 1 << 2
F_TRUNCATED = 1 << 3
F_FRAMING_ERROR = 1 << 4
F_GLITCH = 1 << 5
F_STOP2_SHORT = 1 << 6
F_RDM_CS_OK = 1 << 7
F_RDM_CS_BAD = 1 << 8
F_END_IDLE = 1 << 9
F_END_RDM_LEN = 1 << 10
F_OVERRUN = 1 << 11
F_BREAK_IN_SLOT = 1 << 12
F_NO_MAB = 1 << 13
F_TX_OWN = 1 << 15

FLAG_NAMES = {
    F_NO_BREAK: "no break", F_SHORT_BREAK: "short break", F_SHORT_MAB: "short MAB",
    F_TRUNCATED: "truncated", F_FRAMING_ERROR: "framing error", F_GLITCH: "glitch",
    F_STOP2_SHORT: "2nd stop bit short", F_RDM_CS_OK: "RDM checksum ok",
    F_RDM_CS_BAD: "RDM checksum bad", F_END_IDLE: "ended by idle",
    F_END_RDM_LEN: "ended at RDM length", F_OVERRUN: "overrun",
    F_BREAK_IN_SLOT: "break in slot", F_NO_MAB: "no MAB", F_TX_OWN: "sent by analyser",
}


def flag_text(flags: int) -> str:
    return ", ".join(n for b, n in FLAG_NAMES.items() if flags & b and b != F_RDM_CS_OK)


UNKNOWN = 0xFFFFFFFF
MAX_BODY = 1100


# ---------------------------------------------------------------- CRC / COBS
def crc16(data: bytes, crc: int = 0xFFFF) -> int:
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def cobs_encode(data: bytes) -> bytes:
    out = bytearray()
    idx = 0
    n = len(data)
    while True:
        chunk_end = idx
        while chunk_end < n and data[chunk_end] != 0 and chunk_end - idx < 254:
            chunk_end += 1
        out.append(chunk_end - idx + 1)
        out += data[idx:chunk_end]
        if chunk_end - idx == 254 and chunk_end < n:
            idx = chunk_end
            continue
        if chunk_end >= n:
            break
        idx = chunk_end + 1  # skip the zero
    return bytes(out)


def cobs_decode(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        code = data[i]
        if code == 0:
            raise ValueError("zero byte in COBS data")
        i += 1
        if i + code - 1 > n:
            raise ValueError("COBS block overruns frame")
        out += data[i:i + code - 1]
        i += code - 1
        if code != 0xFF and i < n:
            out.append(0)
    return bytes(out)


def encode_frame(msg_type: int, payload: bytes = b"") -> bytes:
    body = bytes([msg_type]) + payload
    body += struct.pack("<H", crc16(body))
    return cobs_encode(body) + b"\x00"


class FrameDecoder:
    """Feed raw serial bytes; yields (type, payload) for each good frame."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.crc_errors = 0
        self.cobs_errors = 0

    def feed(self, data: bytes):
        self.buf += data
        while True:
            z = self.buf.find(0)
            if z < 0:
                if len(self.buf) > 4 * MAX_BODY:  # garbage, resync
                    self.buf.clear()
                    self.cobs_errors += 1
                return
            raw = bytes(self.buf[:z])
            del self.buf[:z + 1]
            if not raw:
                continue
            try:
                body = cobs_decode(raw)
            except ValueError:
                self.cobs_errors += 1
                continue
            if len(body) < 3:
                self.cobs_errors += 1
                continue
            if crc16(body[:-2]) != struct.unpack_from("<H", body, len(body) - 2)[0]:
                self.crc_errors += 1
                continue
            yield body[0], body[1:-2]


# ---------------------------------------------------------------- messages
@dataclass
class Hello:
    proto_version: int
    fw_version: tuple
    tick_hz: int
    caps: int
    board: str

    FMT = "<B3BIH16s"

    @classmethod
    def decode(cls, p: bytes) -> "Hello":
        v, a, b, c, hz, caps, board = struct.unpack_from(cls.FMT, p)
        return cls(v, (a, b, c), hz, caps, board.split(b"\0")[0].decode(errors="replace"))

    def encode(self) -> bytes:
        return struct.pack(self.FMT, self.proto_version, *self.fw_version, self.tick_hz,
                           self.caps, self.board.encode()[:16])


@dataclass
class Packet:
    seq: int
    t_ns: int
    break_ns: int
    mab_ns: int
    mbb_ns: int
    length_ns: int
    gap_min_ns: int
    gap_max_ns: int
    bit_ps: int
    slot_count: int
    framing_errors: int
    err_slot: int
    glitches: int
    flags: int
    data: bytes
    pc_time: float = 0.0  # host time.time() at receipt, filled by reader

    HDR = "<IQ7I6H"
    HDR_LEN = struct.calcsize(HDR)  # 52

    @property
    def t_us(self) -> float:
        return self.t_ns / 1000

    @property
    def end_ns(self) -> int:
        return self.t_ns + self.length_ns

    @property
    def start_code(self) -> int:
        return self.data[0] if self.data else -1

    @property
    def n_slots(self) -> int:
        return len(self.data)

    @classmethod
    def decode(cls, p: bytes) -> "Packet":
        (seq, t, brk, mab, mbb, ln, gmin, gmax, bit, sc, n, fe, es, gl, flags) = \
            struct.unpack_from(cls.HDR, p)
        data = bytes(p[cls.HDR_LEN:cls.HDR_LEN + n])
        if len(data) != n:
            raise ValueError("PACKET shorter than n_slots")
        return cls(seq, t, brk, mab, mbb, ln, gmin, gmax, bit, sc, fe, es, gl, flags, data)

    def encode(self) -> bytes:
        return struct.pack(self.HDR, self.seq, self.t_ns, self.break_ns, self.mab_ns,
                           self.mbb_ns, self.length_ns, self.gap_min_ns, self.gap_max_ns,
                           self.bit_ps, self.slot_count, len(self.data), self.framing_errors,
                           self.err_slot, self.glitches, self.flags) + bytes(self.data)


@dataclass
class Edges:
    t_ns: int
    dropped: int
    runs: list  # u32: bit31 level, bits0-30 ticks

    @classmethod
    def decode(cls, p: bytes) -> "Edges":
        t, dropped, n = struct.unpack_from("<QIH", p)
        return cls(t, dropped, list(struct.unpack_from(f"<{n}I", p, 14)))

    def encode(self) -> bytes:
        return struct.pack("<QIH", self.t_ns, self.dropped, len(self.runs)) + struct.pack(
            f"<{len(self.runs)}I", *self.runs)


@dataclass
class Line:
    t_us: int
    n: int
    adc_ok: int
    a_min: int
    a_avg: int
    a_max: int
    b_min: int
    b_avg: int
    b_max: int
    d_min: int
    d_avg: int
    d_max: int
    v33: int

    FMT = "<QHB10h"

    @classmethod
    def decode(cls, p: bytes) -> "Line":
        return cls(*struct.unpack_from(cls.FMT, p))

    def encode(self) -> bytes:
        return struct.pack(self.FMT, self.t_us, self.n, self.adc_ok, self.a_min, self.a_avg,
                           self.a_max, self.b_min, self.b_avg, self.b_max, self.d_min,
                           self.d_avg, self.d_max, self.v33)


STATUS_COUNTERS = ("runs", "packets", "breaks", "nobreak_packets", "framing_errors",
                   "glitches", "short_breaks", "short_mabs", "rdm_packets",
                   "rdm_checksum_errors", "dropped_packets", "dropped_usb", "overruns",
                   "edges_dropped", "rx_crc_errors")


@dataclass
class Status:
    uptime_us: int
    term_on: int
    bias_on: int
    stream_flags: int
    invert: int
    rx_level: int
    idle_ms: int
    counters: dict

    FMT = "<QBBBBBI15I"

    @classmethod
    def decode(cls, p: bytes) -> "Status":
        v = struct.unpack_from(cls.FMT, p)
        return cls(*v[:7], dict(zip(STATUS_COUNTERS, v[7:])))

    def encode(self) -> bytes:
        return struct.pack(self.FMT, self.uptime_us, self.term_on, self.bias_on,
                           self.stream_flags, self.invert, self.rx_level, self.idle_ms,
                           *[self.counters.get(k, 0) for k in STATUS_COUNTERS])

    @property
    def dropped(self) -> int:
        c = self.counters
        return c.get("dropped_packets", 0) + c.get("dropped_usb", 0)


@dataclass
class Log:
    text: str

    @classmethod
    def decode(cls, p: bytes) -> "Log":
        return cls(p.decode("utf-8", errors="replace"))

    def encode(self) -> bytes:
        return self.text.encode()


DECODERS = {
    MSG_HELLO: Hello.decode,
    MSG_PACKET: Packet.decode,
    MSG_EDGES: Edges.decode,
    MSG_LINE: Line.decode,
    MSG_STATUS: Status.decode,
    MSG_LOG: Log.decode,
}

TYPE_OF = {Hello: MSG_HELLO, Packet: MSG_PACKET, Edges: MSG_EDGES, Line: MSG_LINE,
           Status: MSG_STATUS, Log: MSG_LOG}


def decode_message(msg_type: int, payload: bytes):
    fn = DECODERS.get(msg_type)
    if fn is None:
        return None
    return fn(payload)


def encode_message(msg) -> bytes:
    return encode_frame(TYPE_OF[type(msg)], msg.encode())


# PC -> device commands
def cmd_get_info() -> bytes:
    return encode_frame(CMD_GET_INFO)


def cmd_set_relays(term: bool, bias: bool) -> bytes:
    return encode_frame(CMD_SET_RELAYS, bytes([int(term), int(bias)]))


def cmd_set_stream(mask: int) -> bytes:
    return encode_frame(CMD_SET_STREAM, bytes([mask & 0xFF]))


def cmd_send_rdm(packet: bytes, expect_response: bool = True) -> bytes:
    return encode_frame(CMD_SEND_RDM, bytes([1 if expect_response else 0]) + packet)


def cmd_reboot_bootsel() -> bytes:
    return encode_frame(CMD_REBOOT_BOOTSEL, struct.pack("<I", 0xB007B007))


def cmd_set_invert(on: bool) -> bytes:
    return encode_frame(CMD_SET_INVERT, bytes([int(on)]))


def cmd_reset_stats() -> bytes:
    return encode_frame(CMD_RESET_STATS)
