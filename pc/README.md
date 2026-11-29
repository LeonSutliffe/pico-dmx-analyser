# DMX Analyser – PC app

Portable Windows app for the RP2350 DMX/RDM analyser. No installer: it is a single
`DMXAnalyser.exe` you can keep on a USB stick.

## Download
GitHub builds the exe on every push to `main`:
**Actions → Build Windows app → latest run → Artifacts → DMXAnalyser-windows**.
Unzip and run `DMXAnalyser.exe`. Windows SmartScreen may warn the first time because the
exe is not code-signed: click *More info → Run anyway*.

Tag a commit `v0.1.0` (etc.) to get the exe attached to a GitHub Release.

## Using it
- Plug in the analyser, pick its COM port (marked "DMX analyser (Pico)") and press **Connect**.
- **Demo** runs a simulated analyser with example faults, useful without hardware.
- Toolbar switches: 120 Ω termination, RDM bias, invert A/B, raw edge capture.
- **Record / log…** streams everything to a folder of `.dmxlog` files: from a short capture to
  days of long-term logging. It's flushed every second and synced every 5 s (a crash or power
  cut loses at most a few seconds), splits into parts (every N minutes or MB), can store only
  changes and faults for multi-day runs, writes `_events.csv` (problems as they happen) and
  `_stats.csv` (one line a minute), reconnects after a USB drop and stops below 1 GB free disk.
- **Open log…** loads one or more parts back for analysis. **Export…** writes problems,
  packets or the RDM log to CSV.

The window has two areas. **Analysis** (listening): Overview (health, timing vs spec, problem list), Channels (512-channel grid, flicker,
channel history), Timing (refresh, break, MAB, jitter), RDM (device list, address overlaps,
traffic with NACKs/timeouts/late replies), Packets (raw bytes), Logic (raw line edges),
Line (A/B voltages, differential, common mode), Log. **Emulation** (sending): Generator and
Playback, with a line check panel showing A/B levels while the analyser drives the line, and
warnings for a short, a short to ground, a heavy or missing load, or another driver fighting.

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
change, channel corruption, bit rate), choose channel levels or a moving pattern, and run a
fake RDM device that can reply late, with a bad checksum, NACK everything, not reply, etc.
The analyser refuses to transmit on a line that already has a controller unless
"Allow on a busy line" is ticked. Electrical faults (dead line, ground offset, noise) can't
be generated.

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
- `dmxanalyser/simulator.py` – fake analyser for demo mode and tests
- `dmxanalyser/sources.py` – serial port, simulator, log files
- `dmxanalyser/app.py`, `widgets.py` – the Qt user interface
