# DMX analyser firmware (RP2350-Zero, rev K board)

Version 0.1.0. Passive analyser: it listens to the DMX line and never
transmits (the RS-485 driver stays disabled, EN low).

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

The USB protocol is in `../protocol/USB_PROTOCOL.md` (COBS frames with CRC over
USB serial). The PC app uses it; `host/dmx_monitor.py` is a small bench check.

## Files

| file | job |
|---|---|
| `DMXAnalyser/DMXAnalyser.ino` | setup, USB commands and streaming (core 0), starts capture on core 1 |
| `DMXAnalyser/config.h` | pins and settings. Swap `PIN_DMX_TX`/`PIN_DMX_RX` here if no data ever decodes |
| `DMXAnalyser/capture.cpp` | PIO program, DMA ring, feeds the decoder |
| `DMXAnalyser/decoder.cpp` | DMX/RDM decoding and timing, no Pico code (tested on a PC) |
| `DMXAnalyser/linemon.cpp` | ADS1015 line monitor |
| `DMXAnalyser/protocol.cpp` | COBS + CRC framing |
| `tests/test_decoder.cpp` | PC test of the decoder with simulated DMX, RDM, errors |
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

## Not done yet / limits

- Not compiled against the real Arduino core yet (the cloud session could not
  install it); the decoder is tested, the Pico-specific parts were only
  syntax-checked. Expect possibly a small compile fix on first build.
- No RDM transmit (SEND_RDM) yet: the analyser is listen-only.
- A level held for more than about 28 s produces one tiny spurious run when
  the PIO counter wraps (counted as a glitch).
- Overrun detection is a heuristic (ring more than 3/4 full); the decoder
  core only falls behind if something stalls it for ~20 ms.
