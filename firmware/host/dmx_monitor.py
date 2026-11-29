#!/usr/bin/env python3
"""Bench check for the DMX analyser firmware (not the PC app).

    pip install pyserial
    python dmx_monitor.py COM5            # Windows
    python dmx_monitor.py /dev/ttyACM0    # Linux
    options: --term on|off  --bias on|off  --invert on|off  --edges  --packets  --bootsel

Prints a summary once a second: packet rate, start codes, break/MAB, errors,
line voltages. --packets prints every packet, --edges dumps raw runs.
"""
import argparse, struct, sys, time, collections
import serial

def crc16(data, crc=0xFFFF):
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc

def cobs_encode(data):
    out, block = bytearray(), bytearray()
    for b in data:
        if b == 0:
            out += bytes([len(block) + 1]) + block; block = bytearray()
        else:
            block.append(b)
            if len(block) == 254:
                out += b'\xff' + block; block = bytearray()
    out += bytes([len(block) + 1]) + block
    return bytes(out) + b'\x00'

def cobs_decode(data):
    out, i = bytearray(), 0
    while i < len(data):
        code = data[i]; i += 1
        if code == 0 or i + code - 1 > len(data):
            return None
        out += data[i:i + code - 1]; i += code - 1
        if code != 0xFF and i < len(data):
            out.append(0)
    return bytes(out)

def send(ser, mtype, payload=b''):
    body = bytes([mtype]) + payload
    ser.write(cobs_encode(body + struct.pack('<H', crc16(body))))

FLAGS = ['NO_BREAK', 'SHORT_BREAK', 'SHORT_MAB', 'TRUNCATED', 'FRAMING', 'GLITCH', 'STOP2_SHORT',
         'RDM_OK', 'RDM_BAD', 'END_IDLE', 'END_RDM_LEN', 'OVERRUN', 'BREAK_IN_SLOT', 'NO_MAB', '', 'TX_OWN']
HDR = struct.Struct('<IQ7I6H')
COUNTERS = ['runs', 'packets', 'breaks', 'nobreak', 'framing', 'glitches', 'short_brk', 'short_mab',
            'rdm', 'rdm_cs_err', 'drop_pkt', 'drop_usb', 'overruns', 'edges_drop', 'rx_crc']

def flag_names(f):
    return ','.join(n for i, n in enumerate(FLAGS) if f >> i & 1 and n) or '-'

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('port')
    ap.add_argument('--term', choices=['on', 'off'])
    ap.add_argument('--bias', choices=['on', 'off'])
    ap.add_argument('--invert', choices=['on', 'off'])
    ap.add_argument('--edges', action='store_true')
    ap.add_argument('--packets', action='store_true')
    ap.add_argument('--bootsel', action='store_true')
    a = ap.parse_args()

    ser = serial.Serial(a.port, 115200, timeout=0.05)
    ser.dtr = True                       # firmware only talks when DTR is set
    if a.bootsel:
        send(ser, 0x85, struct.pack('<I', 0xB007B007)); print('rebooting to bootloader'); return
    send(ser, 0x80)
    if a.term or a.bias:
        send(ser, 0x81, bytes([a.term == 'on', a.bias == 'on']))
    if a.invert:
        send(ser, 0x86, bytes([a.invert == 'on']))
    send(ser, 0x82, bytes([0x01 | 0x04 | (0x02 if a.edges else 0)]))

    tick_hz = 150_000_000
    buf = bytearray()
    win = collections.Counter(); brk = []; mab = []; last_t = None; periods = []
    line = None; last_print = time.time()
    while True:
        buf += ser.read(4096)
        while b'\x00' in buf:
            raw, _, buf = buf.partition(b'\x00')
            body = cobs_decode(bytes(raw))
            if not body or len(body) < 3 or crc16(body[:-2]) != struct.unpack('<H', body[-2:])[0]:
                print('bad frame'); continue
            t, p = body[0], body[1:-2]
            if t == 0x01:
                proto, ma, mi, pa, tick_hz, caps = struct.unpack_from('<B3BIH', p)
                print(f'HELLO proto {proto} fw {ma}.{mi}.{pa} tick {tick_hz} Hz caps {caps:#x} '
                      f'board {p[10:26].rstrip(bytes(1)).decode()}')
            elif t == 0x10:
                h = HDR.unpack_from(p); data = p[HDR.size:]
                seq, t_ns, b_ns, m_ns, mbb, length, gmin, gmax, bit_ps, slots, n, fe, fes, gl, fl = h
                sc = data[0] if data else None
                win['pkts'] += 1; win[f'sc{sc:02X}' if sc is not None else 'empty'] += 1
                win['fe'] += fe; win['gl'] += gl
                if b_ns: brk.append(b_ns); mab.append(m_ns)
                if sc == 0 and b_ns:
                    if last_t: periods.append(t_ns - last_t)
                    last_t = t_ns
                if a.packets:
                    print(f'#{seq} t={t_ns/1e6:.3f}ms brk={b_ns/1e3:.1f} mab={m_ns/1e3:.1f} us slots={slots} '
                          f'sc={sc} bit={bit_ps/1e6:.3f}us gaps={gmin/1e3 if gmin!=0xFFFFFFFF else 0:.1f}-'
                          f'{gmax/1e3 if gmax!=0xFFFFFFFF else 0:.1f}us flags={flag_names(fl)} '
                          f'data={data[:16].hex(" ")}')
            elif t == 0x11:
                t_ns, dropped, count = struct.unpack_from('<QIH', p)
                runs = struct.unpack_from(f'<{count}I', p, 14)
                print(f'EDGES t={t_ns/1e6:.3f}ms dropped={dropped} ' +
                      ' '.join(f'{"H" if r >> 31 else "L"}{(r & 0x7FFFFFFF) * 1e6 / tick_hz:.2f}' for r in runs[:24]))
            elif t == 0x20:
                line = struct.unpack_from('<QHB10h', p)
            elif t == 0x30:
                st = struct.unpack_from('<QBBBBBI15I', p)
                win['status'] = st
            elif t == 0x7F:
                print('LOG', p.decode(errors='replace'))
        if time.time() - last_print >= 1.0:
            last_print = time.time()
            rate = 1e9 / (sum(periods) / len(periods)) if periods else 0
            msg = f'{win["pkts"]} pkt/s, DMX {rate:.1f} Hz'
            if brk: msg += f', break {min(brk)/1e3:.0f}-{max(brk)/1e3:.0f} us, MAB {min(mab)/1e3:.1f}-{max(mab)/1e3:.1f} us'
            msg += f', start codes ' + ' '.join(f'{k[2:]}x{v}' for k, v in win.items() if k.startswith('sc'))
            msg += f', framing {win["fe"]}, glitches {win["gl"]}'
            if line:
                _, n, ok, amin, aavg, amax, bmin, bavg, bmax, dmin, davg, dmax, v33 = line
                msg += (f' | A {aavg/1e3:.2f} V ({amin/1e3:.2f}..{amax/1e3:.2f}) B {bavg/1e3:.2f} V '
                        f'A-B {davg/1e3:.2f} V 3V3 {v33/1e3:.2f}' if ok else ' | ADC not found')
            st = win.get('status')
            if st:
                msg += f' | term {st[1]} bias {st[2]} inv {st[4]} rx {st[5]} idle {st[6]} ms'
            print(msg)
            win = collections.Counter(status=st) if st else collections.Counter()
            brk.clear(); mab.clear(); periods.clear()

if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
