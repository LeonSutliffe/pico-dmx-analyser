"""ANSI E1.20 RDM decoding (packets are big-endian)."""
from __future__ import annotations

import struct
from dataclasses import dataclass

SC_RDM = 0xCC
SUB_START = 0x01
SC_DUB_PREAMBLE = 0xFE

CC_NAMES = {
    0x10: "DISCOVERY", 0x11: "DISCOVERY_RESP",
    0x20: "GET", 0x21: "GET_RESP",
    0x30: "SET", 0x31: "SET_RESP",
}
RESPONSE_TYPES = {0x00: "ACK", 0x01: "ACK_TIMER", 0x02: "NACK", 0x03: "ACK_OVERFLOW"}
NACK_REASONS = {
    0x0000: "UNKNOWN_PID", 0x0001: "FORMAT_ERROR", 0x0002: "HARDWARE_FAULT",
    0x0003: "PROXY_REJECT", 0x0004: "WRITE_PROTECT", 0x0005: "UNSUPPORTED_COMMAND_CLASS",
    0x0006: "DATA_OUT_OF_RANGE", 0x0007: "BUFFER_FULL", 0x0008: "PACKET_SIZE_UNSUPPORTED",
    0x0009: "SUB_DEVICE_OUT_OF_RANGE", 0x000A: "PROXY_BUFFER_FULL",
}
PIDS = {
    0x0001: "DISC_UNIQUE_BRANCH", 0x0002: "DISC_MUTE", 0x0003: "DISC_UN_MUTE",
    0x0010: "PROXIED_DEVICES", 0x0011: "PROXIED_DEVICE_COUNT", 0x0015: "COMMS_STATUS",
    0x0020: "QUEUED_MESSAGE", 0x0030: "STATUS_MESSAGES", 0x0031: "STATUS_ID_DESCRIPTION",
    0x0032: "CLEAR_STATUS_ID", 0x0033: "SUB_DEVICE_STATUS_REPORT_THRESHOLD",
    0x0050: "SUPPORTED_PARAMETERS", 0x0051: "PARAMETER_DESCRIPTION", 0x0060: "DEVICE_INFO",
    0x0070: "PRODUCT_DETAIL_ID_LIST", 0x0080: "DEVICE_MODEL_DESCRIPTION",
    0x0081: "MANUFACTURER_LABEL", 0x0082: "DEVICE_LABEL", 0x0090: "FACTORY_DEFAULTS",
    0x00A0: "LANGUAGE_CAPABILITIES", 0x00B0: "LANGUAGE", 0x00C0: "SOFTWARE_VERSION_LABEL",
    0x00C1: "BOOT_SOFTWARE_VERSION_ID", 0x00C2: "BOOT_SOFTWARE_VERSION_LABEL",
    0x00E0: "DMX_PERSONALITY", 0x00E1: "DMX_PERSONALITY_DESCRIPTION",
    0x00F0: "DMX_START_ADDRESS", 0x0120: "SLOT_INFO", 0x0121: "SLOT_DESCRIPTION",
    0x0122: "DEFAULT_SLOT_VALUE", 0x0200: "SENSOR_DEFINITION", 0x0201: "SENSOR_VALUE",
    0x0202: "RECORD_SENSORS", 0x0400: "DEVICE_HOURS", 0x0401: "LAMP_HOURS",
    0x0402: "LAMP_STRIKES", 0x0403: "LAMP_STATE", 0x0404: "LAMP_ON_MODE",
    0x0405: "DEVICE_POWER_CYCLES", 0x0500: "DISPLAY_INVERT", 0x0501: "DISPLAY_LEVEL",
    0x0600: "PAN_INVERT", 0x0601: "TILT_INVERT", 0x0602: "PAN_TILT_SWAP",
    0x0603: "REAL_TIME_CLOCK", 0x1000: "IDENTIFY_DEVICE", 0x1001: "RESET_DEVICE",
    0x1010: "POWER_STATE", 0x1020: "PERFORM_SELFTEST", 0x1021: "SELF_TEST_DESCRIPTION",
    0x1030: "CAPTURE_PRESET", 0x1031: "PRESET_PLAYBACK",
}
PID_DISC_UNIQUE_BRANCH = 0x0001
PID_DISC_MUTE = 0x0002
PID_DEVICE_INFO = 0x0060
PID_DEVICE_MODEL_DESCRIPTION = 0x0080
PID_MANUFACTURER_LABEL = 0x0081
PID_DEVICE_LABEL = 0x0082
PID_DMX_START_ADDRESS = 0x00F0
PID_IDENTIFY_DEVICE = 0x1000

BROADCAST = 0xFFFFFFFFFFFF


def fmt_uid(uid: int) -> str:
    return f"{uid >> 32:04X}:{uid & 0xFFFFFFFF:08X}"


def is_broadcast(uid: int) -> bool:
    return (uid & 0xFFFFFFFF) == 0xFFFFFFFF


@dataclass
class RdmMessage:
    dest: int
    src: int
    tn: int
    port_or_resp: int
    msg_count: int
    sub_device: int
    cc: int
    pid: int
    pd: bytes
    checksum_ok: bool
    length_ok: bool

    @property
    def is_response(self) -> bool:
        return bool(self.cc & 0x01)

    @property
    def cc_name(self) -> str:
        return CC_NAMES.get(self.cc, f"CC 0x{self.cc:02X}")

    @property
    def pid_name(self) -> str:
        return PIDS.get(self.pid, f"PID 0x{self.pid:04X}")

    @property
    def response_name(self) -> str:
        return RESPONSE_TYPES.get(self.port_or_resp, f"0x{self.port_or_resp:02X}")

    @property
    def nack_reason(self):
        if self.is_response and self.port_or_resp == 0x02 and len(self.pd) >= 2:
            code = struct.unpack(">H", self.pd[:2])[0]
            return NACK_REASONS.get(code, f"reason 0x{code:04X}")
        return None

    def summary(self) -> str:
        s = f"{self.cc_name} {self.pid_name}"
        if self.is_response:
            s += f" {self.response_name}"
            if self.nack_reason:
                s += f" ({self.nack_reason})"
        detail = describe_pd(self)
        if detail:
            s += f": {detail}"
        return s


def checksum(data: bytes) -> int:
    return sum(data) & 0xFFFF


def parse_rdm(data: bytes) -> RdmMessage | None:
    """data starts with the 0xCC start code."""
    if len(data) < 26 or data[0] != SC_RDM or data[1] != SUB_START:
        return None
    mlen = data[2]
    length_ok = 24 <= mlen <= len(data) - 2
    if not length_ok:
        mlen = min(len(data) - 2, max(24, mlen))
    dest = int.from_bytes(data[3:9], "big")
    src = int.from_bytes(data[9:15], "big")
    tn, por, mc = data[15], data[16], data[17]
    sub = struct.unpack(">H", data[18:20])[0]
    cc = data[20]
    pid = struct.unpack(">H", data[21:23])[0]
    pdl = data[23]
    pd = bytes(data[24:24 + pdl])
    if 24 + pdl != mlen:
        length_ok = False
    cs_rx = struct.unpack(">H", data[mlen:mlen + 2])[0] if len(data) >= mlen + 2 else -1
    return RdmMessage(dest, src, tn, por, mc, sub, cc, pid, pd,
                      checksum(data[:mlen]) == cs_rx, length_ok)


def build_rdm(dest: int, src: int, tn: int, cc: int, pid: int, pd: bytes = b"",
              port_or_resp: int = 1, msg_count: int = 0, sub_device: int = 0) -> bytes:
    body = bytes([SC_RDM, SUB_START, 24 + len(pd)]) + dest.to_bytes(6, "big") + \
        src.to_bytes(6, "big") + bytes([tn & 0xFF, port_or_resp, msg_count]) + \
        struct.pack(">HBHB", sub_device, cc, pid, len(pd)) + pd
    return body + struct.pack(">H", checksum(body))


# ---------------------------------------------------------------- DUB response
@dataclass
class DubResponse:
    uid: int | None
    checksum_ok: bool
    preamble_len: int
    collision: bool


def encode_dub_response(uid: int, preamble: int = 7) -> bytes:
    u = uid.to_bytes(6, "big")
    enc = bytearray()
    for b in u:
        enc += bytes([b | 0xAA, b | 0x55])
    cs = sum(enc) & 0xFFFF
    hi, lo = cs >> 8, cs & 0xFF
    return bytes([0xFE] * preamble + [0xAA]) + bytes(enc) + bytes(
        [hi | 0xAA, hi | 0x55, lo | 0xAA, lo | 0x55])


def parse_dub_response(data: bytes, framing_error: bool = False) -> DubResponse:
    i = 0
    while i < len(data) and data[i] == 0xFE:
        i += 1
    pre = i
    if i >= len(data) or data[i] != 0xAA or pre > 7 or len(data) - i - 1 < 16:
        return DubResponse(None, False, pre, True)
    e = data[i + 1:i + 17]
    uid_b = bytes(e[2 * k] & e[2 * k + 1] for k in range(6))
    cs = sum(e[:12]) & 0xFFFF
    cs_rx = ((e[12] & e[13]) << 8) | (e[14] & e[15])
    ok = cs == cs_rx and not framing_error
    return DubResponse(int.from_bytes(uid_b, "big") if ok else None, ok, pre, not ok)


# ---------------------------------------------------------------- PD decoding
@dataclass
class DeviceInfo:
    rdm_version: int
    model_id: int
    category: int
    sw_version: int
    footprint: int
    personality: int
    personality_count: int
    start_address: int
    sub_device_count: int
    sensor_count: int


def parse_device_info(pd: bytes) -> DeviceInfo | None:
    if len(pd) < 19:
        return None
    return DeviceInfo(*struct.unpack(">HHHIHBBHHB", pd[:19]))


def describe_pd(m: RdmMessage) -> str:
    pd = m.pd
    try:
        if m.pid == PID_DISC_UNIQUE_BRANCH and m.cc == 0x10 and len(pd) >= 12:
            lo = int.from_bytes(pd[0:6], "big")
            hi = int.from_bytes(pd[6:12], "big")
            return f"{fmt_uid(lo)} .. {fmt_uid(hi)}"
        if not m.is_response or m.port_or_resp != 0:
            if m.cc == 0x30 and m.pid == PID_DMX_START_ADDRESS and len(pd) >= 2:
                return f"set address {struct.unpack('>H', pd[:2])[0]}"
            if m.cc == 0x30 and m.pid == PID_IDENTIFY_DEVICE and pd:
                return "on" if pd[0] else "off"
            return ""
        if m.pid == PID_DEVICE_INFO:
            di = parse_device_info(pd)
            if di:
                return (f"model 0x{di.model_id:04X}, address {di.start_address}, "
                        f"footprint {di.footprint}, personality {di.personality}/"
                        f"{di.personality_count}")
        if m.pid in (PID_DEVICE_LABEL, PID_MANUFACTURER_LABEL, PID_DEVICE_MODEL_DESCRIPTION, 0x00C0):
            return '"' + pd.decode("ascii", errors="replace").rstrip("\0") + '"'
        if m.pid == PID_DMX_START_ADDRESS and len(pd) >= 2:
            return f"address {struct.unpack('>H', pd[:2])[0]}"
    except (struct.error, ValueError):
        pass
    return ""
