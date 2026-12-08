# DMX analyser firmware (RP2350-Zero, rev K board)

Version 0.5.1. Analyser, plus a DMX fault generator / live console, a fake RDM
responder, playback of recordings and tools for investigating other protocols. It only transmits when the PC app
asks it to.

## What it does

- **Exact timing capture.** A PIO state machine times every low and high
  period on the RS-485 receive line to 2 system clocks (13 ns at 150 MHz). DMA
  copies the results to a 32 KB ring with no CPU involvement, so nothing is
  missed even during USB traffic.
- **DMX/RDM decoding** on core 1 from those timings, like a UART sampling at
  bit centres, but also measuring per packet: break, MAB, mark before break,
  packet length, shortest/longest gap between slots, actual bit time, framing
  errors (and which slot), glitches under 1 us, a missing 2nd stop bit.
- **RDM:** packets with start code 0xCC are closed at their message length and
  their checksum is checked, so a discovery reply with no break shows up as
  its own packet (NO_BREAK flag) with an exact turnaround time.
- **Raw logic view** (optional EDGES stream): every run with its level and
  length, for glitch hunting.
- **Line monitor:** ADS1015 reads line A, line B, A-B and the 3V3 rail about
  2500 times a second and reports min/avg/max every 100 ms, in real line volts.
- **Relays:** termination (GP7) and RDM bias (GP6), active low, 12 mA drive.
- **Reversed A/B:** a SET_INVERT command decodes the line inverted.

### Fault generator (firmware 0.2)

- Sends DMX with exact, drift-free timing from a second PIO program (one clock,
  6.7 ns, resolution). Packet N+1 is built while packet N plays, so packets follow
  each other without gaps.
- Settings: start code, slot count (0 to 600), break, MAB, bit time, mark between
  slots, refresh period plus random jitter, 2/1/0 stop bits, a packet count.
- One fault at a time, in 1 of every N packets: framing error at a slot, glitch
  (in a slot gap or the MAB), dropped packet, odd break or MAB, long slot gap,
  break in the middle of a slot, odd start code, odd slot count, corrupted
  channel, off-spec bit rate.
- It refuses to start if another source was seen on the line in the last
  1.5 s, unless the PC sets FORCE.
- **Fake RDM responder:** answers discovery, mute/un-mute, DEVICE_INFO, labels,
  start address and identify, with fault modes: late reply, bad checksum, no
  reply, NACK everything, wrong transaction number, wrong length, ignore mute.
  It only answers while the generator and playback are stopped. A request is
  handed over 40 us after its last byte (per the RDM length) has started, or
  as soon as an edge completes that byte. While a reply goes out the capture
  input is held at mark, so the floating receiver doesn't show up as a break.
- **SEND_RDM:** the PC can send any RDM packet (including broken ones) and see
  the reply.
- The RS-485 module has one EN pin, so the analyser can't listen while it is
  transmitting. In generator mode it drives the line the whole time.

### Line check while transmitting (firmware 0.3)

The ADC is too slow to follow the data, so while the generator or playback runs
the firmware times its readings into the idle mark between packets, where it
knows the line should be A high, B low. It reports A, B and A-B at mark every
100 ms (TX_LINE) and flags an A-B short, A pulled to ground, B pulled up, heavy
or missing termination, a ground offset, and another driver fighting the line.
It needs about 0.55 ms of mark per reading, so back-to-back packets can't be checked.

### Record and playback (firmware 0.3)

- **Record:** the PC records the raw line timing with EDGES16 (half the size of
  EDGES, so it keeps up with a busy universe).
- **Play back:** the PC streams the runs back (PLAY_RUNS) into a 65,536-run
  buffer and the TX PIO replays them to the clock (6.7 ns), so every fault in the
  recording comes out exactly as it was. Prefill, pause, finish and stop are
  supported; if the PC can't keep up the line is held at mark and an underrun is
  counted.

The USB protocol is in `../protocol/USB_PROTOCOL.md` (COBS frames with CRC over
USB serial). The PC app uses it; `host/dmx_monitor.py` is a small bench check.

### Protocol investigation (firmware 0.4)

- The decoder's serial format can be changed (bit rate from 1 kbit/s to
  1 Mbit/s, 5-8 data bits, parity, stop bits), and packets can be split on idle
  gaps for protocols without breaks. Parity errors are flagged.
- SEND_FRAME sends any bytes in any format (break or none, inverted output,
  gaps between slots) and then listens; each reply shows up as its own packet.
- Raw EDGES16 can run alongside decoded packets for a bit-exact view.

### Logic probe (firmware 0.5)

- Two extra inputs, CH1 on GP2 and CH2 on GP15, for signals the RS-485 receiver
  can't read (TTL UARTs, PWM, 3.3 V / 5 V logic). Fly leads from the Pico, the
  stripboard is unchanged: wiring and input protection in `../hardware/LOGIC_PROBE.md`.
- Each channel runs the same PIO run timer as the DMX input on its own state
  machine and DMA ring; both start in the same clock cycle and share the DMX
  time base, so all three line up to 13 ns. Streamed as LOGIC messages
  (SET_LOGIC switches channels and the pull-up/down), alongside everything else.

### Live console and firmware updates

- The live console in the PC app drives the generator and updates levels as the
  faders move.
- GitHub builds `DMXAnalyser.uf2` on every change (workflow `Build firmware`,
  artifact `firmware-uf2`); the PC app bundles it and updates the board in one click.

## Files

| file | job |
|---|---|
| `DMXAnalyser/DMXAnalyser.ino` | setup, USB commands and streaming (core 0), starts capture on core 1 |
| `DMXAnalyser/version.h` | firmware version (read by the app build too) |
| `DMXAnalyser/config.h` | pins and settings. Swap `PIN_DMX_TX`/`PIN_DMX_RX` here if no data ever decodes |
| `DMXAnalyser/capture.cpp` | PIO program, DMA ring, feeds the decoder |
| `DMXAnalyser/logic.cpp` | logic probe: two PIO state machines + DMA rings on GP2/GP15, runs to core 0 |
| `DMXAnalyser/logic_runs.h` | turns the probe's PIO words into exact runs (no Pico code) |
| `DMXAnalyser/decoder.cpp` | DMX/RDM decoding and timing, no Pico code (tested on a PC) |
| `DMXAnalyser/linemon.cpp` | ADS1015 line monitor |
| `DMXAnalyser/txengine.cpp` | TX PIO program and DMA, runs the generator, responder and SEND_RDM on core 1 |
| `DMXAnalyser/txbuild.cpp` | turns packets into exact level runs for the TX PIO (no Pico code) |
| `DMXAnalyser/generator.cpp` | generator settings and faults (no Pico code) |
| `DMXAnalyser/rdm_responder.cpp` | fake RDM responder (no Pico code) |
| `DMXAnalyser/runcodec.h` | u16 run format for EDGES16 and playback |
| `DMXAnalyser/protocol.cpp` | COBS + CRC framing |
| `tests/test_decoder.cpp` | PC test of the decoder with simulated DMX, RDM, errors |
| `tests/test_generator.cpp` | PC loopback test: every generator fault, the responder, and record/playback through the u16 run format, decoded by the analyser's own decoder |
| `tests/test_logic.cpp` | logic probe run decoding against a model of the PIO program, and the u16 run format |
| `tests/test_linemon.cpp` | line monitor timing and fault flags against a simulated ADS1015 (uses `tests/stubs/`) |
| `host/dmx_monitor.py` | command-line monitor for bench testing |

## Build and flash with Arduino IDE 2

1. **File > Preferences > Additional boards manager URLs**, add
   `https://github.com/earlephilhower/arduino-pico/releases/download/global/package_rp2040_index.json`
2. **Tools > Board > Boards Manager**, search "pico", install
   **Raspberry Pi Pico/RP2040/RP2350** by Earle F. Philhower, III (version 4.x or newer).
3. Open `firmware/DMXAnalyser/DMXAnalyser.ino` (the folder name must stay
   `DMXAnalyser`). The other `.cpp`/`.h` files open as tabs.
4. **Tools** menu:
   - Board: **Waveshare RP2350 Zero** (if your core version doesn't list it, use **Generic RP2350**, flash size 4 MB)
   - CPU Speed: 150 MHz (default; other speeds also work, timing follows the clock)
   - USB Stack: **Pico SDK** (default)
   - Optimize: "Optimize Even More (-O3)" is fine but not needed
5. First upload: hold **BOOT** on the RP2350-Zero, plug in USB, release. It
   appears as a drive called RP2350. Press **Upload**; the IDE finds the drive
   and copies the firmware.
6. After that, just press Upload with the board's COM port selected; the IDE
   resets it into the bootloader itself. The PC app can also do this
   (REBOOT_BOOTSEL), or run `python host/dmx_monitor.py COM5 --bootsel`.

No extra libraries are needed (Wire comes with the core).

The Arduino Serial Monitor shows binary junk, because the link is binary. Use
the PC app or `host/dmx_monitor.py` instead.

## Bench check

```
pip install pyserial
python host/dmx_monitor.py COM5                  # summary each second
python host/dmx_monitor.py COM5 --packets        # every packet
python host/dmx_monitor.py COM5 --term on        # switch termination in
python host/dmx_monitor.py COM5 --edges          # raw runs
```

With nothing connected you should see `HELLO ... fw 0.1.0` and line A/B near
the divider idle voltages. With a DMX console connected: about 44 pkt/s for a
full 512-channel universe, break and MAB in range, framing 0.

If the line has data but nothing decodes and A-B reads negative at idle, A and
B are swapped: try `--invert on`.

## Decoder test (on a PC)

```
cd tests
g++ -std=gnu++17 -O2 -I../DMXAnalyser test_decoder.cpp ../DMXAnalyser/decoder.cpp -o test_decoder
./test_decoder
```

It builds waveforms (full universes, short break/MAB, framing errors, glitch,
1 stop bit, RDM request plus a discovery reply without a break, +2 % bit rate)
and checks every field. It passes.

```
g++ -std=gnu++17 -O2 -I../DMXAnalyser test_generator.cpp ../DMXAnalyser/decoder.cpp ../DMXAnalyser/txbuild.cpp ../DMXAnalyser/generator.cpp ../DMXAnalyser/rdm_responder.cpp -o test_generator
./test_generator
```

This one plays every generator fault through the analyser's own decoder and
checks the decoder sees exactly that fault, and checks the fake responder's
replies (checksum, discovery encoding, mute, fault modes), and a recording
with a fault played back through the u16 run format. It passes.

```
g++ -std=gnu++17 -O1 -Istubs -I../DMXAnalyser test_linemon.cpp ../DMXAnalyser/linemon.cpp -o test_linemon
./test_linemon
```

Simulates the ADS1015 and a generator: normal line, A-B short, heavy load,
A to ground, a second driver, ground offset. Each gives the right flag. It passes.

## Not done yet / limits

- It compiles cleanly on GitHub for the Waveshare RP2350 Zero (about 76 KB of
  flash, 272 KB of 512 KB RAM), but hasn't run on real hardware yet.
- The analyser can't hear its own transmissions (single EN pin), so generator
  output isn't shown as PACKETs. SEND_RDM and responder replies are echoed
  from what was sent, not measured.
- A level held for more than about 28 s produces one tiny spurious run when
  the PIO counter wraps (counted as a glitch).
- Overrun detection is a heuristic (ring more than 3/4 full); the decoder
  core only falls behind if something stalls it for ~20 ms.
