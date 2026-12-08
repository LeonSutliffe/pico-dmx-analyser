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
SIM_CAPS = 0b11111011 | P.CAP_LOGIC


def logic_demo_pattern(ch: int):
    """One period of the demo signal on a logic probe channel, as [(level, ns)].
    CH1: 9600 bit/s 8N1 text every 100 ms (idle high). CH2: 1 kHz, 25 % duty."""
    if ch == 1:
        return [(1, 250_000), (0, 750_000)]
    bit = 1e9 / 9600
    bits = []
    for b in b"Hello DMX\r\n":
        bits += [0] + [(b >> i) & 1 for i in range(8)] + [1]
    runs, cur, n = [], bits[0], 0
    for v in bits:
        if v == cur:
            n += 1
        else:
            runs.append((cur, n * bit))
            cur, n = v, 1
    runs.append((cur, n * bit))
    used = sum(r[1] for r in runs)
    runs[-1] = (1, runs[-1][1] + 100_000_000 - used)   # idle high for the rest
    return runs


class Simulator:
    def __init__(self, faults: bool = True, seed: int = 1, loopback: bool = False):
        # loopback=True: pretend a second receiver watches the generator output (tests only;
        # the real analyser can't listen while it transmits)
        self.loopback = loopback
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
        self.next_mfr = 1_500_000_000
        self.mfr_count = 0
        self.rdm_step = 0
        self.tn = 0
        self.frame = 0
        self.packets = 0
        self.framing = 0
        self.out = bytearray()
        self.out += P.encode_message(P.Hello(1, (0, 1, 0), TICK_HZ, SIM_CAPS, "Simulator"))
        self.decoder = P.FrameDecoder()
        self.gen = P.GenConfig()
        self.gen_levels = bytearray(513)
        self.gen_rdm = P.RdmResponderConfig()
        self.gen_sent = 0
        self.gen_faults = 0
        self.gen_left = 0
        self.rdm_replies = 0
        self.demo_quiet_until = 0
        self.play_fifo = []
        self.play_cap = 32768
        self.play_state = 0
        self.play_played = 0
        self.play_under = 0
        self.play_seq = 0
        self.play_prefill_ticks = 0
        self.play_finish = False
        self.play_log = []        # tests: every run actually played
        self.line_fault = "ok"   # demo: ok, short, gnd, contention, heavy, open
        self.logic_mask = 0
        self.logic_pull = P.PULL_UP
        self.logic_t = [0, 0]        # ns up to which each probe channel has been sent
        self.logic_pos = [0, 0]      # index into its demo pattern
        self.logic_sent = [0, 0]     # last time a message went out (keep-alive)

    # -------------------------------------------------------------- commands
    def write(self, data: bytes):
        for typ, pl in self.decoder.feed(data):
            if typ == P.CMD_GET_INFO:
                self.out += P.encode_message(P.Hello(1, (0, 1, 0), TICK_HZ, SIM_CAPS, "Simulator"))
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
            elif typ == P.CMD_GEN_CONFIG and len(pl) >= 44:
                g = P.GenConfig.decode(pl)
                if g.run & 0x7F and self.gen_rdm.enable:   # firmware 0.5.2: one transceiver
                    self._gen_status(refused=4)
                else:
                    self.gen = g
                    self.gen_left = self.gen.count
                    self._gen_status()
            elif typ == P.CMD_GEN_LEVELS and len(pl) >= 2:
                off = struct.unpack_from("<H", pl)[0]
                vals = pl[2:]
                self.gen_levels[off:off + len(vals)] = vals
                del self.gen_levels[513:]
            elif typ == P.CMD_GEN_RDM and len(pl) >= 48:
                self.gen_rdm = P.RdmResponderConfig.decode(pl)
                if self.gen_rdm.enable and (self.gen.run & 0x7F or self.play_state in (1, 2, 3)):
                    self.gen_rdm.enable = 0                  # refused while sending
                    self.out += P.encode_message(P.Log("fake RDM device refused: stop the generator, "
                                                       "console or playback first"))
                self.rdm_step = 0
                self._gen_status()
            elif typ == P.CMD_PLAY_RUNS and len(pl) >= 2:
                self.play_seq = struct.unpack_from("<H", pl)[0]
                n = (len(pl) - 2) // 2
                runs = struct.unpack_from(f"<{n}H", pl, 2)
                room = self.play_cap - len(self.play_fifo)
                self.play_fifo.extend(runs[:room])
            elif typ == P.CMD_PLAY_CTRL and len(pl) >= 4:
                cmd, prefill, _fl = struct.unpack_from("<BHB", pl)
                if cmd == P.PLAY_STOP:
                    self.play_state = 0
                    self.play_fifo.clear()
                elif cmd == P.PLAY_START:
                    self.play_state = 1 if self.play_state != 3 else 2
                    self.play_finish = False
                    self.play_prefill_ticks = prefill * TICK_HZ // 1000
                elif cmd == P.PLAY_PAUSE:
                    self.play_state = 3
                elif cmd == P.PLAY_FINISH:
                    self.play_finish = True
                self._play_status()
            elif typ == P.CMD_SET_LOGIC and pl:
                self.logic_mask = pl[0] & 3
                self.logic_pull = pl[1] if len(pl) > 1 else P.PULL_UP
                self.logic_t = [self.t_ns, self.t_ns]
                self.logic_pos = [0, 0]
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
            if self.play_state:
                self._play(end)
                self.demo_quiet_until = self.t_ns + 2_000_000_000
            elif self.gen.run & 0x7F:
                self._gen_packet()
                self.demo_quiet_until = self.t_ns + 2_000_000_000
            elif self.t_ns < self.demo_quiet_until:
                self.t_ns = min(end, self.demo_quiet_until)
            else:
                if self.t_ns >= self.next_rdm:
                    self._rdm_transaction()
                    self.next_rdm = self.t_ns + 400_000_000
                if self.faults and self.t_ns >= self.next_mfr:
                    self._mfr_packet()
                    self.next_mfr = self.t_ns + 700_000_000
                self._dmx_packet()
            while self.next_line <= self.t_ns:
                if self.gen.run & 0x7F or self.play_state in (1, 2, 3):
                    self._tx_line(self.next_line)
                if self.play_state:
                    self._play_status()
                self._line(self.next_line)
                self.next_line += 100_000_000
            self._logic()
            while self.next_status <= self.t_ns:
                self._status()
                if self.gen.run & 0x7F:
                    self._gen_status()
                self.next_status += 1_000_000_000

    # -------------------------------------------------------------- builders
    def _emit_packet(self, data: bytes, brk=176_000, mab=16_000, mbb=None, flags=0,
                     gap=0, framing_errors=0, err_slot=0xFFFF, glitches=0, bit_ns=BIT_NS):
        n = len(data)
        length = int(brk + mab + n * (11 * bit_ns) + max(0, n - 1) * gap)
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
        if self.stream & (P.STREAM_EDGES | P.STREAM_EDGES16) and n < 40:
            self._edges(pkt)
        self.t_ns += length
        return pkt

    def _mfr_packet(self):
        """A made-up proprietary exchange for the Investigate tab: a 0x91 manufacturer packet
        (ESTA ID 0x7FF0, prototype range) and a reply sent without a break."""
        self.mfr_count += 1
        c = self.mfr_count
        body = bytes([0x91, 0x7F, 0xF0, 0x01, (c >> 8) & 0xFF, c & 0xFF, 40 + (c // 3) % 5,
                      0x00 if c % 7 else 0x04, 0x00, 0x00])
        self._emit_packet(body + bytes([sum(body) & 0xFF]))
        self.t_ns += 300_000
        hours = 1234 + c // 10
        rep = bytes([0xF0, 0x7F, 0xF0, 0x81, hours >> 8, hours & 0xFF, 0x55])
        x = 0
        for b in rep:
            x ^= b
        self._emit_packet(rep + bytes([x]), brk=0, mab=0, flags=P.F_NO_BREAK)
        self.t_ns += 200_000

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
        start = self.t_ns
        self._emit_packet(bytes(data), brk, mab, flags=flags, gap=gap, framing_errors=fe,
                          err_slot=es, glitches=gl, bit_ns=bit)
        # ~40 Hz refresh from this packet's start, with a little jitter
        idle = start + 25_000_000 - self.t_ns + self.rng.randint(-200_000, 200_000)
        if self.faults and f % 400 == 390:
            idle += 150_000_000                                # dropout
        self.t_ns += max(idle, 100_000)

    def _rdm_req(self, dest, cc, pid, pd=b""):
        self.tn = (self.tn + 1) & 0xFF
        return R.build_rdm(dest, CONTROLLER_UID, self.tn, cc, pid, pd)

    def _resp(self, req: bytes, pd=b"", resp_type=0, delay_ns=400_000):
        m = R.parse_rdm(req)
        tn = m.tn
        fake = self.gen_rdm.enable and m.dest == self.gen_rdm.uid
        bad_cs = bad_len = False
        if fake:
            mode = self.gen_rdm.mode
            delay_ns = self.gen_rdm.delay_us * 1000
            if mode == 3:
                self.t_ns += 3_000_000
                return
            if mode == 4:
                pd, resp_type = struct.pack(">H", 0), 2
            tn = (tn + 1) & 0xFF if mode == 5 else tn
            bad_cs, bad_len = mode == 2, mode == 6
            self.rdm_replies += 1
        self.t_ns += delay_ns
        data = bytearray(R.build_rdm(m.src, m.dest, tn, m.cc + 1, m.pid, pd,
                                     port_or_resp=resp_type))
        if bad_cs:
            data[-1] ^= 0x5A
        if bad_len:
            data[2] += 3
        self._emit_packet(bytes(data), flags=P.F_RDM_CS_BAD if bad_cs else P.F_RDM_CS_OK,
                          mbb=delay_ns)

    def _devices(self):
        d = list(DEVICES)
        g = self.gen_rdm
        if g.enable:
            d.append((g.uid, g.label, "DMX Analyser", "Fake RDM responder", g.start_address,
                      g.footprint))
        return d

    def _rdm_transaction(self):
        step = self.rdm_step
        self.rdm_step += 1
        devs = self._devices()
        n_dev = len(devs)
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
            if self.gen_rdm.enable and self.gen_rdm.mode == 7:
                self.rdm_replies += 1
            a = R.encode_dub_response(devs[0][0])
            b = R.encode_dub_response(devs[1][0])
            garbled = bytes(x & y for x, y in zip(a, b))
            self._emit_packet(garbled, flags=P.F_NO_BREAK | P.F_FRAMING_ERROR | P.F_END_RDM_LEN,
                              framing_errors=4, err_slot=9)
        elif 2 <= step < 2 + n_dev:
            uid = devs[step - 2][0]
            req = self._rdm_req(R.BROADCAST, 0x10, R.PID_DISC_UNIQUE_BRANCH,
                                uid.to_bytes(6, "big") + uid.to_bytes(6, "big"))
            self._emit_packet(req, flags=P.F_RDM_CS_OK)
            self.t_ns += 300_000
            self._emit_packet(R.encode_dub_response(uid), flags=P.F_NO_BREAK | P.F_END_RDM_LEN)
        else:
            i = (step - 2 - n_dev)
            dev = devs[(i // 5) % n_dev]
            uid, label, manu, model, addr, fp = dev
            which = i % 5
            if which == 0:
                req = self._rdm_req(uid, 0x20, R.PID_DEVICE_INFO)
                self._emit_packet(req, flags=P.F_RDM_CS_OK)
                pd = struct.pack(">HHHIHBBHHB", 0x0100, 0x1234, 0x0101, 0x00010203, fp, 1, 3,
                                 addr, 0, 1)
                late = 2_600_000 if self.faults and uid == devs[2][0] else 400_000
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
                if self.faults and uid == devs[1][0]:
                    self.t_ns += 3_000_000                 # no response
                else:
                    self._resp(req, struct.pack(">H", 0x0000), resp_type=2)
        self.t_ns = max(self.t_ns, t0) + 500_000

    def _play_status(self):
        self.out += P.encode_message(P.PlayStatus(
            self.play_state, self.play_cap - len(self.play_fifo), len(self.play_fifo),
            self.play_played, self.play_under, self.play_seq))

    def _play(self, end):
        step_end = min(end, self.t_ns + 20_000_000)
        if self.play_state == 1:
            have = sum(r & P.RUN_MAX for r in self.play_fifo)
            if have >= self.play_prefill_ticks or len(self.play_fifo) >= self.play_cap - 600:
                self.play_state = 2
            else:
                self.t_ns = step_end
                return
        if self.play_state == 3:
            self.t_ns = step_end
            return
        budget = (step_end - self.t_ns) * TICK_HZ / 1e9
        i = 0
        while i < len(self.play_fifo) and budget > 0:
            r = self.play_fifo[i]
            budget -= r & P.RUN_MAX
            i += 1
        if i:
            self.play_log.extend(self.play_fifo[:i])
            self.play_played += i
            del self.play_fifo[:i]
        if budget > 0 and not self.play_fifo:
            if self.play_finish:
                self.play_state = 0
                self.play_finish = False
                self._play_status()
            else:
                self.play_under += 1
        self.t_ns = step_end

    def _gen_status(self, refused=0):
        g = self.gen
        self.out += P.encode_message(P.GenStatus(1 if g.run & 0x7F else 0, refused, self.gen_sent,
                                                 self.gen_faults, self.rdm_replies,
                                                 self.rdm_replies, self.gen_rdm.enable, 0, 0))

    def _gen_packet(self):
        """What the analyser's own receiver would measure from its generator output."""
        g = self.gen
        self.gen_sent += 1
        fault = g.fault if g.fault_every and self.gen_sent % g.fault_every == 0 else 0
        if fault:
            self.gen_faults += 1
        n = min(g.n_slots, 600)
        data = bytearray([g.start_code]) + bytearray(self.gen_levels[1:1 + n])
        data += bytes(n + 1 - len(data))
        brk, mab, bit_ps = g.break_ns, g.mab_ns, g.bit_ps
        gap, flags, fe, es, gl = g.interslot_ns, 0, 0, 0xFFFF, 0
        slot = min(max(g.fault_slot, 0), len(data) - 1)
        prm = g.fault_param
        if fault == 3:
            pass
        elif fault == 4:
            brk = prm
        elif fault == 5:
            mab = prm
        elif fault == 1:
            fe, es, flags = 1, slot, flags | P.F_FRAMING_ERROR
        elif fault == 2:
            gl, flags = 1, flags | P.F_GLITCH
        elif fault == 6:
            gap = max(gap, prm)
        elif fault == 7:
            data = data[:slot + 1]
        elif fault == 8:
            data[0] = prm & 0xFF
        elif fault == 9:
            data = data[:1] + bytearray(self.gen_levels[1:1 + prm]) + bytes(max(0, prm - 512))
        elif fault == 10 and slot:
            data[slot] ^= prm & 0xFF
        elif fault == 11:
            bit_ps = prm
        if g.stop_bits == 1:
            flags |= P.F_STOP2_SHORT
        elif g.stop_bits == 0:
            fe, es, flags = len(data), 0, flags | P.F_FRAMING_ERROR
        if brk < 88_000:
            flags |= P.F_SHORT_BREAK
        if mab < 8_000:
            flags |= P.F_SHORT_MAB
        if len(data) > 513:
            flags |= P.F_TRUNCATED
        start = self.t_ns
        if fault != 3 and self.loopback:
            self._emit_packet(bytes(data[:513]), brk, mab, flags=flags, gap=gap,
                              framing_errors=fe, err_slot=es, glitches=gl,
                              bit_ns=bit_ps / 1000)
        period = g.period_ns + (self.rng.randint(0, g.jitter_ns) if g.jitter_ns else 0)
        self.t_ns = max(self.t_ns + 50_000, start + period)
        if g.run & 0x7F == P.GEN_BURST:
            self.gen_left -= 1
            if self.gen_left <= 0:
                g.run = 0
                self._gen_status()

    def _tx_line(self, t_ns):
        f = self.line_fault
        rng = self.rng.uniform
        a, b, dmin_extra = 2.75, 0.55, 0.0      # terminated line, 3.3 V driver
        if f == "open":
            a, b = 3.15, 0.15
        elif f == "heavy":
            a, b = 2.15, 1.15
        elif f == "short":
            a, b = 1.62, 1.58
        elif f == "gnd":
            a, b = 0.05, 0.02
        elif f == "contention":
            dmin_extra = -3.0
        d = a - b
        mv = lambda v: int(v * 1000)  # noqa: E731
        tl = P.TxLine(t_ns // 1000, 120, mv(a + rng(-.01, .01)), mv(b + rng(-.01, .01)),
                      mv(d - 0.02 + dmin_extra), mv(d + (dmin_extra / 4)), mv(d + 0.02), 330,
                      mv(-d), mv(d), 3301, 0)
        self.out += P.encode_message(tl)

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
        e = P.Edges(pkt.t_ns, 0, runs[:240])
        if self.stream & P.STREAM_EDGES16:
            self.out += P.encode_edges16(e)
        else:
            self.out += P.encode_message(e)

    def _logic(self):
        tick = 1e9 / TICK_HZ
        for ch in (0, 1):
            if not self.logic_mask & (1 << ch):
                continue
            pat = logic_demo_pattern(ch)
            runs, t0 = [], self.logic_t[ch]
            while True:
                lvl, ns = pat[self.logic_pos[ch]]
                if self.logic_t[ch] + ns > self.t_ns:
                    break
                runs.append((lvl << 31) | int(round(ns / tick)))
                self.logic_t[ch] += ns
                self.logic_pos[ch] = (self.logic_pos[ch] + 1) % len(pat)
                if len(runs) == 240:
                    self._logic_msg(ch, t0, runs)
                    runs, t0 = [], self.logic_t[ch]
            if runs:
                self._logic_msg(ch, t0, runs)
            elif self.t_ns - self.logic_sent[ch] >= 100_000_000:
                self._logic_msg(ch, self.t_ns, [], pat[self.logic_pos[ch]][0])

    def _logic_msg(self, ch, t_ns, runs, level=None):
        if level is None:
            level = 1 - (runs[-1] >> 31)
        self.out += P.encode_message(P.LogicRuns(ch, int(t_ns), 0, level, runs))
        self.logic_sent[ch] = self.t_ns

    def _status(self):
        c = {k: 0 for k in P.STATUS_COUNTERS}
        c["packets"] = self.packets
        c["framing_errors"] = self.framing
        st = P.Status(self.t_ns // 1000, int(self.term), int(self.bias), self.stream,
                      int(self.invert), 1, 0, c, self.logic_mask, self.logic_pull)
        self.out += P.encode_message(st)
