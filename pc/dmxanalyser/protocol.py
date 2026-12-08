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
MSG_EDGES16 = 0x12
MSG_LOGIC = 0x13
MSG_LINE = 0x20
MSG_TX_LINE = 0x21
MSG_STATUS = 0x30
MSG_GEN_STATUS = 0x31
MSG_PLAY_STATUS = 0x32
MSG_LOG = 0x7F
# PC -> Device
CMD_GET_INFO = 0x80
CMD_SET_RELAYS = 0x81
CMD_SET_STREAM = 0x82
CMD_SEND_RDM = 0x83
CMD_REBOOT_BOOTSEL = 0x85
CMD_SET_INVERT = 0x86
CMD_RESET_STATS = 0x87
CMD_GEN_CONFIG = 0x90
CMD_GEN_LEVELS = 0x91
CMD_GEN_RDM = 0x92
CMD_PLAY_RUNS = 0x94
CMD_PLAY_CTRL = 0x95
CMD_SEND_FRAME = 0x96
CMD_SET_DECODER = 0x97
CMD_SET_LOGIC = 0x98
PLAY_STOP, PLAY_START, PLAY_PAUSE, PLAY_FINISH = 0, 1, 2, 3
PLAY_FORCE = 0x80
RUN_MAX = 0x7FFF

GEN_STOP, GEN_RUN, GEN_BURST = 0, 1, 2
GEN_FORCE = 0x80
FAULTS = [  # code, name, param meaning, param unit
    (0, "None", "", ""),
    (1, "Framing error (stop bit low)", "", ""),
    (2, "Glitch (short low pulse)", "Pulse width", "ns"),
    (3, "Drop packet", "", ""),
    (4, "Break length", "Break", "µs"),
    (5, "MAB length", "MAB", "µs"),
    (6, "Slot gap (long mark)", "Gap", "µs"),
    (7, "Break in data (cut short)", "", ""),
    (8, "Alternate start code", "Start code", "hex"),
    (9, "Slot count change", "Slots", ""),
    (10, "Corrupt channel (flicker)", "XOR mask", "hex"),
    (11, "Bit rate", "Bit time", "ns"),
]
RDM_MODES = ["Normal", "Late reply", "Bad checksum", "No reply", "NACK everything",
             "Wrong transaction number", "Bad message length", "Ignore mute (collisions)"]

STREAM_PACKET = 0x01
STREAM_EDGES = 0x02
STREAM_LINE = 0x04
STREAM_EDGES16 = 0x08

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
F_PARITY_ERROR = 1 << 14
F_TX_OWN = 1 << 15

FLAG_NAMES = {
    F_NO_BREAK: "no break", F_SHORT_BREAK: "short break", F_SHORT_MAB: "short MAB",
    F_TRUNCATED: "truncated", F_FRAMING_ERROR: "framing error", F_GLITCH: "glitch",
    F_STOP2_SHORT: "2nd stop bit short", F_RDM_CS_OK: "RDM checksum ok",
    F_RDM_CS_BAD: "RDM checksum bad", F_END_IDLE: "ended by idle",
    F_END_RDM_LEN: "ended at RDM length", F_OVERRUN: "overrun",
    F_BREAK_IN_SLOT: "break in slot", F_NO_MAB: "no MAB", F_PARITY_ERROR: "parity error", F_TX_OWN: "sent by analyser",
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


def decode_runs16(words) -> list:
    """u16 runs (bit15 level, bits0-14 ticks; 0 = escape, next two u16 = 32-bit ticks)
    -> u32 runs (bit31 level, bits0-30 ticks)."""
    out = []
    i, n = 0, len(words)
    while i < n:
        w = words[i]
        lvl = (w >> 15) & 1
        ticks = w & 0x7FFF
        i += 1
        if ticks == 0:
            if i + 1 >= n:
                break
            ticks = words[i] | (words[i + 1] << 16)
            i += 2
        out.append((lvl << 31) | min(ticks, 0x7FFFFFFF))
    return out


def encode_runs16(runs32) -> list:
    words = []
    for r in runs32:
        lvl, ticks = (r >> 31) & 1, r & 0x7FFFFFFF
        if 0 < ticks <= 0x7FFF:
            words.append((lvl << 15) | ticks)
        else:
            words += [lvl << 15, ticks & 0xFFFF, ticks >> 16]
    return words


def encode_edges16(e: "Edges") -> bytes:
    words = encode_runs16(e.runs)
    return encode_frame(MSG_EDGES16, struct.pack("<QIH", e.t_ns, e.dropped, len(e.runs)) +
                        struct.pack(f"<{len(words)}H", *words))


def decode_edges16(p: bytes) -> "Edges":
    t, dropped, n = struct.unpack_from("<QIH", p)
    words = struct.unpack_from(f"<{(len(p) - 14) // 2}H", p, 14)
    return Edges(t, dropped, decode_runs16(words))


@dataclass
class LogicRuns:
    """LOGIC (0x13): runs from one logic probe channel (0 = CH1 on GP2, 1 = CH2 on GP15).
    count 0 = keep-alive: the channel has held `level` since its last run, up to t_ns."""
    ch: int
    t_ns: int
    dropped: int
    level: int          # pin level after the last run
    runs: list          # u32: bit31 level, bits0-30 ticks

    HDR = "<QIHBB"

    @classmethod
    def decode(cls, p: bytes) -> "LogicRuns":
        t, dropped, n, ch, level = struct.unpack_from(cls.HDR, p)
        words = struct.unpack_from(f"<{(len(p) - 16) // 2}H", p, 16)
        return cls(ch, t, dropped, level, decode_runs16(words))

    def encode(self) -> bytes:
        words = encode_runs16(self.runs)
        return struct.pack(self.HDR, self.t_ns, self.dropped, len(words), self.ch,
                           self.level) + struct.pack(f"<{len(words)}H", *words)


LOGIC_PINS = ("GP2", "GP15")
PULL_NONE, PULL_DOWN, PULL_UP = 0, 1, 2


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
    logic_mask: int = 0       # firmware 0.5+: logic probe channels running
    logic_pull: int = PULL_UP
    logic_dropped: int = 0

    FMT = "<QBBBBBI15I"
    FMT_LOGIC = "<BBI"

    @classmethod
    def decode(cls, p: bytes) -> "Status":
        v = struct.unpack_from(cls.FMT, p)
        st = cls(*v[:7], dict(zip(STATUS_COUNTERS, v[7:])))
        n = struct.calcsize(cls.FMT)
        if len(p) >= n + struct.calcsize(cls.FMT_LOGIC):
            st.logic_mask, st.logic_pull, st.logic_dropped = struct.unpack_from(cls.FMT_LOGIC, p, n)
        return st

    def encode(self) -> bytes:
        return struct.pack(self.FMT, self.uptime_us, self.term_on, self.bias_on,
                           self.stream_flags, self.invert, self.rx_level, self.idle_ms,
                           *[self.counters.get(k, 0) for k in STATUS_COUNTERS]) + \
            struct.pack(self.FMT_LOGIC, self.logic_mask, self.logic_pull, self.logic_dropped)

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


@dataclass
class GenConfig:
    run: int = 0
    start_code: int = 0
    n_slots: int = 512
    break_ns: int = 176_000
    mab_ns: int = 16_000
    bit_ps: int = 4_000_000
    interslot_ns: int = 0
    period_ns: int = 25_000_000
    stop_bits: int = 2
    jitter_ns: int = 0
    fault: int = 0
    fault_every: int = 0
    fault_slot: int = 1
    fault_param: int = 0
    count: int = 0

    FMT = "<BBHIIIIIBBIBBHHII"

    def encode(self) -> bytes:
        return struct.pack(self.FMT, self.run, self.start_code, self.n_slots, self.break_ns,
                           self.mab_ns, self.bit_ps, self.interslot_ns, self.period_ns,
                           self.stop_bits, 0, self.jitter_ns, self.fault, 0, self.fault_every,
                           self.fault_slot, self.fault_param, self.count)

    @classmethod
    def decode(cls, p: bytes) -> "GenConfig":
        v = struct.unpack_from(cls.FMT, p)
        return cls(v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[10], v[11], v[13],
                   v[14], v[15], v[16])


@dataclass
class RdmResponderConfig:
    enable: int = 0
    uid: int = 0x7A70_00000099
    start_address: int = 1
    footprint: int = 8
    mode: int = 0
    delay_us: int = 300
    personality: int = 1
    label: str = "Analyser test device"

    FMT = "<B6sHHBBHB32s"

    def encode(self) -> bytes:
        return struct.pack(self.FMT, self.enable, self.uid.to_bytes(6, "big"),
                           self.start_address, self.footprint, self.mode, 0, self.delay_us,
                           self.personality, self.label.encode("ascii", "replace")[:32])

    @classmethod
    def decode(cls, p: bytes) -> "RdmResponderConfig":
        e, uid, sa, fp, mode, _r, d, pers, lab = struct.unpack_from(cls.FMT, p)
        return cls(e, int.from_bytes(uid, "big"), sa, fp, mode, d, pers,
                   lab.split(b"\0")[0].decode("ascii", "replace"))


@dataclass
class GenStatus:
    running: int
    refused: int
    packets_sent: int
    faults_sent: int
    rdm_replies: int
    rdm_requests: int = 0
    responder_on: int = 0
    muted: int = 0
    identify: int = 0
    rdm_seen: int = -1        # -1: firmware before 0.5.2 doesn't report it
    rdm_missed: int = -1

    FMT = "<BBIIIIBBBII"
    FMT_V1 = "<BBIIIIBBB"

    @classmethod
    def decode(cls, p: bytes) -> "GenStatus":
        if len(p) >= struct.calcsize(cls.FMT):
            return cls(*struct.unpack_from(cls.FMT, p))
        if len(p) >= struct.calcsize(cls.FMT_V1):
            return cls(*struct.unpack_from(cls.FMT_V1, p))
        return cls(*struct.unpack_from("<BBIII", p))   # early draft layout

    def encode(self) -> bytes:
        return struct.pack(self.FMT, self.running, self.refused, self.packets_sent,
                           self.faults_sent, self.rdm_replies, self.rdm_requests,
                           self.responder_on, self.muted, self.identify,
                           max(self.rdm_seen, 0), max(self.rdm_missed, 0))


TXL_AB_SHORT = 1 << 0
TXL_A_LOW = 1 << 1
TXL_B_HIGH = 1 << 2
TXL_CONTENTION = 1 << 3
TXL_HEAVY_LOAD = 1 << 4
TXL_NO_LOAD = 1 << 5
TXL_CM_RANGE = 1 << 6


@dataclass
class TxLine:
    """Line levels while the analyser itself drives the line (generator / responder)."""
    t_us: int
    n_mark: int
    a_mark: int
    b_mark: int
    d_mark_min: int
    d_mark_avg: int
    d_mark_max: int
    n_any: int
    d_any_min: int
    d_any_max: int
    v33: int
    flags: int

    FMT = "<QHhhhhhHhhhB"

    @classmethod
    def decode(cls, p: bytes) -> "TxLine":
        return cls(*struct.unpack_from(cls.FMT, p))

    def encode(self) -> bytes:
        return struct.pack(self.FMT, self.t_us, self.n_mark, self.a_mark, self.b_mark,
                           self.d_mark_min, self.d_mark_avg, self.d_mark_max, self.n_any,
                           self.d_any_min, self.d_any_max, self.v33, self.flags)


@dataclass
class PlayStatus:
    state: int          # 0 idle, 1 buffering, 2 playing, 3 paused, 4 refused (line busy)
    fifo_free: int
    fifo_used: int
    runs_played: int
    underruns: int
    last_seq: int

    FMT = "<BIIIIH"
    STATES = ["Idle", "Buffering", "Playing", "Paused", "Refused: line busy"]

    @classmethod
    def decode(cls, p: bytes) -> "PlayStatus":
        return cls(*struct.unpack_from(cls.FMT, p))

    def encode(self) -> bytes:
        return struct.pack(self.FMT, self.state, self.fifo_free, self.fifo_used,
                           self.runs_played, self.underruns, self.last_seq)


CAP_GENERATOR = 1 << 5
CAP_PLAYBACK = 1 << 6
CAP_EDGES16 = 1 << 7
CAP_SEND_FRAME = 1 << 8
CAP_SET_DECODER = 1 << 9
CAP_LOGIC = 1 << 10
SEQ_TX_OWN = 0xFFFFFFFF


DECODERS = {
    MSG_HELLO: Hello.decode,
    MSG_PACKET: Packet.decode,
    MSG_EDGES: Edges.decode,
    MSG_EDGES16: decode_edges16,
    MSG_LOGIC: LogicRuns.decode,
    MSG_LINE: Line.decode,
    MSG_STATUS: Status.decode,
    MSG_GEN_STATUS: GenStatus.decode,
    MSG_TX_LINE: TxLine.decode,
    MSG_PLAY_STATUS: PlayStatus.decode,
    MSG_LOG: Log.decode,
}

TYPE_OF = {Hello: MSG_HELLO, Packet: MSG_PACKET, Edges: MSG_EDGES, Line: MSG_LINE,
           Status: MSG_STATUS, Log: MSG_LOG,
           GenStatus: MSG_GEN_STATUS, TxLine: MSG_TX_LINE,
           PlayStatus: MSG_PLAY_STATUS, LogicRuns: MSG_LOGIC}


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


def cmd_gen_config(cfg: GenConfig) -> bytes:
    return encode_frame(CMD_GEN_CONFIG, cfg.encode())


def cmd_gen_levels(offset: int, values: bytes) -> bytes:
    return encode_frame(CMD_GEN_LEVELS, struct.pack("<H", offset) + bytes(values))


def cmd_gen_rdm(cfg: RdmResponderConfig) -> bytes:
    return encode_frame(CMD_GEN_RDM, cfg.encode())


def cmd_play_runs(seq: int, runs) -> bytes:
    return encode_frame(CMD_PLAY_RUNS, struct.pack(f"<H{len(runs)}H", seq & 0xFFFF, *runs))


def cmd_play_ctrl(cmd: int, prefill_ms: int = 200, force: bool = False) -> bytes:
    return encode_frame(CMD_PLAY_CTRL, struct.pack("<BHB", cmd, prefill_ms,
                                                   PLAY_FORCE if force else 0))


SF_NO_BREAK, SF_INVERT, SF_PARITY_EVEN, SF_PARITY_ODD, SF_ONE_STOP, SF_7BIT = 1, 2, 4, 8, 16, 32


def cmd_send_frame(data: bytes, flags: int = 0, break_ns: int = 176_000, mab_ns: int = 12_000,
                   bit_ps: int = 4_000_000, interslot_us: int = 0, listen_ms: int = 50) -> bytes:
    return encode_frame(CMD_SEND_FRAME, struct.pack("<BIIIHHH", flags, break_ns, mab_ns, bit_ps,
                                                    interslot_us, listen_ms, len(data)) + data)


def cmd_set_decoder(bit_ps: int = 0, data_bits: int = 8, parity: int = 0, stop_bits: int = 2,
                    split_us: int = 0) -> bytes:
    """bit_ps 0 = normal DMX. parity 0 none, 1 even, 2 odd."""
    return encode_frame(CMD_SET_DECODER, struct.pack("<IBBBIB", bit_ps, data_bits, parity,
                                                     stop_bits, split_us, 0))


def cmd_set_logic(mask: int, pull: int = PULL_UP) -> bytes:
    """Logic probe: mask bit0 = CH1 (GP2), bit1 = CH2 (GP15); pull 0 none, 1 down, 2 up."""
    return encode_frame(CMD_SET_LOGIC, bytes([mask & 3, pull & 3]))
