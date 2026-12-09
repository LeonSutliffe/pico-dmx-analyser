# Advanced DMX Analyser – PC app

Portable Windows app for the RP2350 DMX/RDM analyser. No installer: it is a single
`DMXAnalyser.exe` you can keep on a USB stick.

## Download
GitHub builds the exe on every push to `main`:
**Actions → Build Windows app → latest run → Artifacts → DMXAnalyser-windows**.
Unzip and run `DMXAnalyser.exe`. Windows SmartScreen may warn the first time because the
exe is not code-signed: click *More info → Run anyway*.

The same run compiles the firmware and packs it into the exe, so *Update firmware…* always
offers the firmware that matches the app. Tag a commit `v0.1.0` (etc.) to get the exe and
`DMXAnalyser.uf2` attached to a GitHub Release.

## Using it
- Plug in the analyser and the app connects to it by itself (also when it was started
  first, or the USB cable is pulled and put back). The status bar only says **Connected**
  while data is really arriving. **Disconnect** stops auto-connecting until you press
  **Connect** again. With more than one analyser plugged in, pick the COM port and press Connect.
- **Pause** freezes the display; the paused time is not counted as a refresh gap.
- **Demo** runs a simulated analyser with example faults, useful without hardware.
- Toolbar switches: 120 Ω termination, RDM bias, invert A/B, raw edge capture.
- **Record / log…** streams everything to a folder of `.dmxlog` files: from a short capture to
  days of long-term logging. It's flushed every second and synced every 5 s (a crash or power
  cut loses at most a few seconds), splits into parts (every N minutes or MB), can store only
  changes and faults for multi-day runs, writes `_events.csv` (problems as they happen) and
  `_stats.csv` (one line a minute), reconnects after a USB drop and stops below 1 GB free disk.
- **Update firmware…** flashes the firmware that was built into this copy of the app: it
  restarts the analyser into its USB bootloader, copies the file and reconnects, no BOOT button
  needed. The app tells you in the Log when the analyser has older firmware than it carries.
  *Flash from file…* takes any `DMXAnalyser.uf2`, and an analyser already in bootloader mode
  (held BOOT while plugging in) is found too.
- **Open log…** loads one or more parts back for analysis. **Export…** writes problems,
  packets or the RDM log to CSV.

The window has two areas. **Analysis** (listening): Overview (health, timing vs spec, problem list), Channels (512-channel grid, flicker,
channel history), Timing (refresh, break, MAB, jitter), RDM (device list, address overlaps,
traffic with NACKs/timeouts/late replies), Packets (raw bytes), Logic (two-channel logic probe on GP2/GP15 plus the DMX receiver's raw edges, with frequency, duty, pulse widths and a bit rate guess),
Line (A/B voltages, differential, common mode), Standards, Investigate, Log. **Emulation**
(sending): Console, Generator and Playback, with a line check panel showing A/B levels while the analyser drives the line, and
warnings for a short, a short to ground, a heavy or missing load, or another driver fighting.

### Standards
Analysis > Standards is a test report on the page: every check against DMX512-A (ANSI E1.11),
RDM (ANSI E1.20) and RS-485 (TIA-485-A) with the limit, the measured min/avg/max and
PASS / MARGINAL / FAIL / not seen, plus an overall verdict. *Copy as text* puts it on the
clipboard. It covers everything since the last Clear.

### Investigate
For proprietary or odd traffic. *Packet groups* sorts everything on the line by start code,
break or no break, and length, shows how often each appears and which packet it follows
(so a reply without a break shows up as following its request), and for a group lists the
packets, what each byte does (constant, counter, flag, ASCII…), a checksum guess (sum, XOR,
CRC-8/16), and a diff with changed bytes highlighted. Name groups and byte fields; notes are
kept in `DMX logs/protocol_notes.json`. *Other formats / baud rates* switches the analyser's
decoder to other baud rates, parity and stop bits (needs firmware 0.4) or decodes captured raw
edges on the PC with an automatic baud guess. *Probe* sends any hex frame with your own break,
MAB, baud and gap, and lists what comes back.

### Console
Emulation > Console is a simple live desk: faders in pages of 24, master, flash buttons,
blackout, a command line (`1-10 @ 50%`, `5 @ full`, `1,3 @ +10`, `all @ 0`), 8 scenes with
fade time (Shift+click to store) and save/load of a show file.

### Playback
Emulation > Playback sends a recording back out onto the line. **Exact** uses raw edges
(record with *Raw edges* ticked) so every glitch and timing quirk is reproduced; **Rebuilt**
redraws each packet from its measured timing and data, keeping its faults or cleaning them up.
Options: include RDM traffic, other start codes, time range, loop.

### Generator (fault injection)
The Generator tab turns the analyser into a DMX source for testing other testers and
fixtures: set refresh rate, slots, break, MAB, bit time, inter-slot gap, stop bits, jitter and
start code (with presets), inject one fault type every N packets (framing error, glitch,
dropped packet, bad break/MAB, slot gap, break in data, alternate start code, slot count
change, channel corruption, bit rate) and choose channel levels or a moving pattern.
The analyser refuses to transmit on a line that already has a controller unless
"Allow on a busy line" is ticked. Electrical faults (dead line, ground offset, noise) can't
be generated.

### RDM device
Emulation > RDM device makes the analyser pretend to be an RDM fixture for a controller on
the line: discovery, mute, DEVICE_INFO, labels, DMX address and identify, with faults (late
reply, bad checksum, NACK everything, no reply, wrong transaction number, bad length, ignore
mute). Start/Stop takes effect at once and setting changes apply while it runs. The
analyser has one RS-485 chip, so the fake device and the Generator / Console / Playback
can't run together: each refuses to start while the other is on (firmware 0.5.2 enforces it
too) and says why.

**Spreads** (Channel levels > Pattern > Spreads): add rows of start address, end address,
start value and end value. Each spread sets its channels in a straight line from the start
value to the end value (e.g. 1-11, 0 to 250 gives 0, 25, 50 … 250); the end address may be
below the start to run backwards. Any number of spreads can be active at once, but they must
not overlap: overlapping rows turn red, are named under the table, and the output stays as it
was until they are fixed. Channels outside every spread are 0. Spreads are turned into
ordinary GEN_LEVELS by the app, so no firmware change is needed.

## Run from source
```
cd pc
python -m venv .venv && .venv\Scripts\activate
pip install -r requirements.txt
python run.py            # add --demo to start the simulator
python -m pytest tests   # needs pytest
```

## Layout
- `dmxanalyser/protocol.py` – USB framing and messages (see `../protocol/USB_PROTOCOL.md`)
- `dmxanalyser/analysis.py` – timing checks against DMX512-A / E1.20 limits, problem detection
- `dmxanalyser/rdm.py` – RDM decoding
- `dmxanalyser/compliance.py` – the Standards report
- `dmxanalyser/investigate.py` – grouping, byte statistics, checksum guess, soft UART
- `dmxanalyser/firmware.py` – finding the bootloader drive and copying the UF2
- `dmxanalyser/spreads.py` – generator spreads (linear runs of channel values, overlap check)
- `dmxanalyser/simulator.py` – fake analyser for demo mode and tests
- `dmxanalyser/sources.py` – serial port, simulator, log files
- `dmxanalyser/app.py`, `widgets.py` – the Qt user interface
