"""Fake analyser that speaks the real USB protocol, for demo mode and tests."""
from __future__ import annotations

import math
import random
import struct

from . import protocol as P
from . import rdm as R

CONTROLLER_UID = 0x7A70_00000001
DEVICES = [
    # uid, label, manufacturer, model, address, footprint
    (0x4D41_12345678, "Wash 1", "Acme Lighting", "LED Wash 7x10", 1, 8),
    (0x4D41_12345679, "Wash 2", "Acme Lighting", "LED Wash 7x10", 9, 8),
    (0x0001_00ABCDEF, "Spot 1", "Example Co", "Spot 300", 14, 16),   # overlaps Wash 2
]
TICK_HZ = 150_000_000
BIT_NS = 4000
SLOT_NS = 11 * BIT_NS


class Simulator:
    def __init__(self, faults: bool = True, seed: int = 1):
        self.rng = random.Random(seed)
        self.faults = faults
        self.t_ns = 1_000_000_000
        self.seq = 0
        self.term = False
        self.bias = False
        self.invert = False
        self.stream = P.STREAM_PACKET | P.STREAM_LINE
        self.next_line = 0
        self.next_status = 0
        self.next_rdm = 2_000_000_000
        self.rdm_step = 0
        self.tn = 0
        self.frame = 0
        self.packets = 0
        self.framing = 0
        self.out = bytearray()
        self.out += P.encode_message(P.Hello(1, (0, 1, 0), TICK_HZ, 0b11011, "Simulator"))
        self.decoder = P.FrameDecoder()

    # -------------------------------------------------------------- commands
    def write(self, data: bytes):
        for typ, pl in self.decoder.feed(data):
            if typ == P.CMD_GET_INFO:
                self.out += P.encode_message(P.Hello(1, (0, 1, 0), TICK_HZ, 0b11011, "Simulator"))
                self._status()
            elif typ == P.CMD_SET_RELAYS and len(pl) >= 2:
                self.term, self.bias = bool(pl[0]), bool(pl[1])
                self._status()
            elif typ == P.CMD_SET_STREAM and pl:
                self.stream = pl[0]
                self._status()
            elif typ == P.CMD_SET_INVERT and pl:
                self.invert = bool(pl[0])
                self._status()
            elif typ == P.CMD_RESET_STATS:
                self.packets = self.framing = 0
                self._status()
            elif typ == P.CMD_SEND_RDM:
                self.out += P.encode_message(P.Log("SEND_RDM not supported by simulator"))

    def read(self) -> bytes:
        b = bytes(self.out)
        self.out.clear()
        return b

    # -------------------------------------------------------------- time
    def advance(self, seconds: float):
        end = self.t_ns + int(seconds * 1e9)
        while self.t_ns < end:
            if self.t_ns >= self.next_rdm:
                self._rdm_transaction()
                self.next_rdm = self.t_ns + 400_000_000
            self._dmx_packet()
            while self.next_line <= self.t_ns:
                self._line(self.next_line)
                self.next_line += 100_000_000
            while self.next_status <= self.t_ns:
                self._status()
                self.next_status += 1_000_000_000

    # -------------------------------------------------------------- builders
    def _emit_packet(self, data: bytes, brk=176_000, mab=16_000, mbb=None, flags=0,
                     gap=0, framing_errors=0, err_slot=0xFFFF, glitches=0, bit_ns=BIT_NS):
        n = len(data)
        length = brk + mab + n * (11 * bit_ns) + max(0, n - 1) * gap
        if mbb is None:
            mbb = 1_000_000
        if flags & P.F_NO_BREAK:
            brk = mab = 0
            length = n * 11 * bit_ns
        if not brk and not flags & P.F_NO_BREAK:
            flags |= P.F_NO_BREAK
        pkt = P.Packet(self.seq, self.t_ns, brk, mab, mbb, length,
                       gap if n > 1 else P.UNKNOWN, gap if n > 1 else P.UNKNOWN,
                       int(bit_ns * 1000), n, framing_errors, err_slot, glitches, flags, data)
        self.seq += 1
        self.packets += 1
        if framing_errors:
            self.framing += 1
        if self.stream & P.STREAM_PACKET:
            self.out += P.encode_message(pkt)
        if self.stream & P.STREAM_EDGES and n < 40:
            self._edges(pkt)
        self.t_ns += length
        return pkt

    def _dmx_packet(self):
        f = self.frame
        self.frame += 1
        data = bytearray(513)
        for ch in range(1, 513):
            data[ch] = int(127.5 + 127.5 * math.sin((f / 40.0) + ch / 24.0)) if ch <= 48 else 0
        data[1:9] = bytes([255, 0, 128, 255, 0, 0, 0, 0])
        brk, mab, flags, fe, es, gl, gap, bit = 176_000, 16_000, 0, 0, 0xFFFF, 0, 0, BIT_NS
        if self.faults:
            k = f % 400
            if k == 100:
                brk = 80_000                                   # short break
                flags |= P.F_SHORT_BREAK
            elif k == 150:
                mab = 6_000
                flags |= P.F_SHORT_MAB
            elif k == 200:
                fe, es = 3, 37
                flags |= P.F_FRAMING_ERROR
            elif k == 250:
                data[20] ^= 0x80                               # one-frame flicker
            elif k == 300:
                gl = 2
                flags |= P.F_GLITCH
            elif k == 350:
                bit = 4150
        self._emit_packet(bytes(data), brk, mab, flags=flags, gap=gap, framing_errors=fe,
                          err_slot=es, glitches=gl, bit_ns=bit)
        # pad to ~40 Hz refresh, with a little jitter
        idle = 25_000_000 - (self.t_ns % 25_000_000) + self.rng.randint(-200_000, 200_000)
        if self.faults and f % 400 == 390:
            idle += 150_000_000                                # dropout
        self.t_ns += max(idle, 100_000)

    def _rdm_req(self, dest, cc, pid, pd=b""):
        self.tn = (self.tn + 1) & 0xFF
        return R.build_rdm(dest, CONTROLLER_UID, self.tn, cc, pid, pd)

    def _resp(self, req: bytes, pd=b"", resp_type=0, delay_ns=400_000):
        m = R.parse_rdm(req)
        self.t_ns += delay_ns
        data = R.build_rdm(m.src, m.dest, m.tn, m.cc + 1, m.pid, pd, port_or_resp=resp_type)
        self._emit_packet(data, flags=P.F_RDM_CS_OK, mbb=delay_ns)

    def _rdm_transaction(self):
        step = self.rdm_step
        self.rdm_step += 1
        n_dev = len(DEVICES)
        t0 = self.t_ns
        if step == 0:
            req = self._rdm_req(R.BROADCAST, 0x30, R.PID_DISC_MUTE)  # un-mute all (approx.)
            self._emit_packet(req, flags=P.F_RDM_CS_OK)
        elif step == 1:
            req = self._rdm_req(R.BROADCAST, 0x10, R.PID_DISC_UNIQUE_BRANCH,
                                (0).to_bytes(6, "big") + (0xFFFFFFFFFFFE).to_bytes(6, "big"))
            self._emit_packet(req, flags=P.F_RDM_CS_OK)
            self.t_ns += 300_000
            # collision: several replies overlap
            a = R.encode_dub_response(DEVICES[0][0])
            b = R.encode_dub_response(DEVICES[1][0])
            garbled = bytes(x & y for x, y in zip(a, b))
            self._emit_packet(garbled, flags=P.F_NO_BREAK | P.F_FRAMING_ERROR | P.F_END_RDM_LEN,
                              framing_errors=4, err_slot=9)
        elif 2 <= step < 2 + n_dev:
            uid = DEVICES[step - 2][0]
            req = self._rdm_req(R.BROADCAST, 0x10, R.PID_DISC_UNIQUE_BRANCH,
                                uid.to_bytes(6, "big") + uid.to_bytes(6, "big"))
            self._emit_packet(req, flags=P.F_RDM_CS_OK)
            self.t_ns += 300_000
            self._emit_packet(R.encode_dub_response(uid), flags=P.F_NO_BREAK | P.F_END_RDM_LEN)
        else:
            i = (step - 2 - n_dev)
            dev = DEVICES[(i // 5) % n_dev]
            uid, label, manu, model, addr, fp = dev
            which = i % 5
            if which == 0:
                req = self._rdm_req(uid, 0x20, R.PID_DEVICE_INFO)
                self._emit_packet(req, flags=P.F_RDM_CS_OK)
                pd = struct.pack(">HHHIHBBHHB", 0x0100, 0x1234, 0x0101, 0x00010203, fp, 1, 3,
                                 addr, 0, 1)
                late = 2_600_000 if self.faults and uid == DEVICES[2][0] else 400_000
                self._resp(req, pd, delay_ns=late)
            elif which == 1:
                req = self._rdm_req(uid, 0x20, R.PID_DEVICE_LABEL)
                self._emit_packet(req, flags=P.F_RDM_CS_OK)
                self._resp(req, label.encode())
            elif which == 2:
                req = self._rdm_req(uid, 0x20, R.PID_MANUFACTURER_LABEL)
                self._emit_packet(req, flags=P.F_RDM_CS_OK)
                self._resp(req, manu.encode())
            elif which == 3:
                req = self._rdm_req(uid, 0x20, R.PID_DEVICE_MODEL_DESCRIPTION)
                self._emit_packet(req, flags=P.F_RDM_CS_OK)
                self._resp(req, model.encode())
            else:
                req = self._rdm_req(uid, 0x20, 0x0603)  # REAL_TIME_CLOCK, usually unsupported
                self._emit_packet(req, flags=P.F_RDM_CS_OK)
                if self.faults and uid == DEVICES[1][0]:
                    self.t_ns += 3_000_000                 # no response
                else:
                    self._resp(req, struct.pack(">H", 0x0000), resp_type=2)
        self.t_ns = max(self.t_ns, t0) + 500_000

    def _line(self, t_ns):
        # A ~ 2.5 V +/- 1.2 V swinging, B mirror; term lowers amplitude slightly
        amp = 1.0 if self.term else 1.2
        cm = 2.3 + 0.05 * math.sin(t_ns / 7e8) + self.rng.uniform(-0.01, 0.01)
        a_hi, a_lo = cm + amp, cm - amp
        mv = lambda v: int(v * 1000)
        ln = P.Line(t_ns // 1000, 330, 1,
                    mv(a_lo), mv(cm + 0.1), mv(a_hi),
                    mv(a_lo), mv(cm - 0.1), mv(a_hi),
                    mv(-2 * amp * 0.9), mv(0.2), mv(2 * amp * 0.95), 3301)
        if self.stream & P.STREAM_LINE:
            self.out += P.encode_message(ln)

    def _edges(self, pkt: P.Packet):
        tick = 1e9 / TICK_HZ
        runs = []

        def run(level, ns):
            runs.append((level << 31) | min(int(ns / tick), 0x7FFFFFFF))

        if pkt.break_ns:
            run(0, pkt.break_ns)
            run(1, pkt.mab_ns)
        bits = []
        for b in pkt.data:
            bits += [0] + [(b >> i) & 1 for i in range(8)] + [1, 1]
        cur, n = bits[0], 0
        for bit in bits:
            if bit == cur:
                n += 1
            else:
                run(cur, n * BIT_NS)
                cur, n = bit, 1
        run(cur, n * BIT_NS)
        self.out += P.encode_message(P.Edges(pkt.t_ns, 0, runs[:240]))

    def _status(self):
        c = {k: 0 for k in P.STATUS_COUNTERS}
        c["packets"] = self.packets
        c["framing_errors"] = self.framing
        st = P.Status(self.t_ns // 1000, int(self.term), int(self.bias), self.stream,
                      int(self.invert), 1, 0, c)
        self.out += P.encode_message(st)
