# DMX analyser USB protocol, v1 (draft)

Shared by the firmware (RP2350-Zero, Arduino-pico) and the PC app. Either side
may propose changes; bump `PROTO_VERSION` when a message layout changes.

## Transport

- USB CDC serial (Arduino `Serial`). Baud setting is ignored. Windows 10+ needs
  no driver. PC finds the device by USB VID:PID `2E8A:*` plus a successful HELLO.
- Every message is one frame: `COBS(body)` followed by a single `0x00` byte.
- `body = type:u8, payload..., crc:u16` where crc is CRC-16/CCITT-FALSE
  (poly 0x1021, init 0xFFFF, no reflect, no xorout) over `type + payload`.
  Frames failing CRC are dropped and counted.
- All integers little-endian. Max body 1100 bytes.
- Durations are in **nanoseconds** as `u32` unless noted (max ~4.29 s; clamp to
  0xFFFFFFFE, 0xFFFFFFFF means unknown).

## Device -> PC

Clock: `t_ns` in PACKET and EDGES comes from the PIO capture, one tick per
system clock (`tick_hz` in HELLO, 150 MHz = 6.67 ns). It is aligned to
uptime when capture starts, so it compares directly with `uptime_us * 1000`.

### 0x01 HELLO (sent on connect and in reply to GET_INFO)
| field | type | notes |
|---|---|---|
| proto_version | u8 | = 1 |
| fw_version | u8[3] | major, minor, patch |
| tick_hz | u32 | capture tick rate, e.g. 150000000 |
| caps | u16 | bit0 edges, bit1 ADC line monitor, bit2 RDM transmit, bit3 relays, bit4 invert, bit5 generator + fake responder, bit6 playback, bit7 EDGES16, bit8 SEND_FRAME, bit9 SET_DECODER, bit10 logic probe (LOGIC / SET_LOGIC) |
| board | char[16] | NUL-padded, "RP2350-Zero revK" |

### 0x10 PACKET (one per received DMX/RDM packet)
52-byte header (same as `PacketHeader` in firmware/DMXAnalyser/decoder.h),
then the data.

| field | type | notes |
|---|---|---|
| seq | u32 | packet counter (gaps = packets dropped before USB) |
| t_ns | u64 | break falling edge, or first start bit if no break |
| break_ns | u32 | 0 if no break |
| mab_ns | u32 | 0 if no break |
| mbb_ns | u32 | mark before break: end of previous packet's last stop bit to this break. 0xFFFFFFFF unknown |
| length_ns | u32 | t_ns to end of the last slot's 2nd stop bit (so packet end = t_ns + length_ns) |
| gap_min_ns | u32 | shortest mark between slots (after 2 stop bits to next start bit). 0xFFFFFFFF if under 2 slots |
| gap_max_ns | u32 | longest mark between slots |
| bit_ps | u32 | measured average bit time in picoseconds (4000000 nominal), 0 unknown |
| slot_count | u16 | slots received incl. start code (can exceed 513) |
| n_slots | u16 | bytes of data that follow (= min(slot_count, 513)) |
| framing_errors | u16 | slots with a low stop bit |
| err_slot | u16 | index of first slot with a framing error, 0xFFFF none |
| glitches | u16 | pulses under 1 us inside the packet |
| flags | u16 | see below |
| data | u8[n_slots] | data[0] = start code (0x00 DMX, 0xCC RDM, 0xFE disc. resp ...) |

flags:
- bit0 NO_BREAK: started without a break (RDM discovery reply, or data after an idle)
- bit1 SHORT_BREAK: break under 88 us (a low over 44 us counts as a break)
- bit2 SHORT_MAB: MAB under 8 us
- bit3 TRUNCATED: more than 513 slots, extra counted but not stored
- bit4 FRAMING_ERROR
- bit5 GLITCH: pulse under 1 us inside the packet
- bit6 STOP2_SHORT: a start bit began inside the 2nd stop bit
- bit7 RDM_CS_OK, bit8 RDM_CS_BAD (only for start code 0xCC)
- bit9 END_IDLE: closed because the line went idle (100 ms) rather than by a break
- bit10 END_RDM_LEN: closed at the RDM message length (so a reply without a break is a separate packet)
- bit11 OVERRUN: capture fell behind, timings in this packet may be wrong
- bit12 BREAK_IN_SLOT: a break interrupted a slot
- bit13 NO_MAB: break with no slots after it (break followed by another break)
- bit14 PARITY_ERROR: a slot failed its parity check (only when SET_DECODER sets parity)
- bit15 TX_OWN: sent by the analyser itself (SEND_RDM or fake responder reply)

RDM turnaround = next packet `t_ns` minus (`t_ns` + `length_ns`) of the request.

### 0x11 EDGES (raw logic view, only when enabled)
| field | type | notes |
|---|---|---|
| t_ns | u64 | start of the first run |
| dropped | u32 | runs lost since the previous EDGES message (0 = continuous) |
| count | u16 | number of runs, up to 240 |
| runs | u32[count] | bit31 = line level during the run (1 = mark/high), bits 0-30 = length in ticks (saturates at 0x7FFFFFFF) |

Runs alternate low/high. The run in progress is only sent once it ends.

### 0x12 EDGES16 (compact raw logic view, SET_STREAM bit3)
Same data as EDGES at about half the size, for recording at full DMX rate.
| field | type | notes |
|---|---|---|
| t_ns | u64 | start of the first run in this message |
| dropped | u32 | runs lost before this message (0 = continuous) |
| count | u16 | number of u16 entries (up to 512) |
| runs | u16[count] | u16 run format, below |

**u16 run format** (EDGES16 and PLAY_RUNS): bit15 = level (1 = mark), bits 0-14 =
length in ticks (`tick_hz`), 1..32767. A value with bits 0-14 = 0 is an escape: the
next two u16 entries (low word, high word) are a 32-bit tick count for that level.
Runs at the same level in a row just add up, so a sender may also split long
runs instead of using the escape. EDGES16 uses the escape for runs over 32767
ticks (218 us); one run is never split across messages.

### 0x13 LOGIC (logic probe runs, firmware 0.5+, while SET_LOGIC has channels on)
Runs from one of the two logic probe inputs (CH1 = GP2, CH2 = GP15), timed by the
same PIO run timer as the DMX input. Both channels start in the same clock cycle
and `t_ns` uses the same time base as PACKET and EDGES, so the probe lines up with
the DMX data to the tick.
| field | type | notes |
|---|---|---|
| t_ns | u64 | start of the first run in this message; with no runs, the time now |
| dropped | u32 | runs lost before this message (0 = continuous) |
| count | u16 | number of u16 entries (up to 512) |
| ch | u8 | 0 = CH1 (GP2), 1 = CH2 (GP15) |
| level | u8 | pin level after the last run (1 = high) |
| runs | u16[count] | u16 run format (below); bit15 = 1 means high |

Only finished runs are sent. A channel that has had no edge for 100 ms sends a
message with no runs, giving the time now and its level, so the PC can draw a
quiet line up to the present. Runs are 2 clocks apart (13.3 ns at 150 MHz); the
first run after SET_LOGIC starts when capture starts. The ceiling is USB: about
200,000 runs a second over both channels (plus anything else being streamed).
Beyond that whole messages are dropped and counted in `dropped` and in STATUS
`logic_dropped`.

### 0x20 LINE (ADC line monitor, ~10 Hz)
| field | type | notes |
|---|---|---|
| t_us | u64 | uptime at end of window |
| n | u16 | conversions in this window (all channels) |
| adc_ok | u8 | 0 = ADS1015 not found, the rest is zero |
| a_mv_min, a_mv_avg, a_mv_max | i16 x3 | line A vs analyser GND, divider maths done |
| b_mv_min, b_mv_avg, b_mv_max | i16 x3 | line B |
| d_mv_min, d_mv_avg, d_mv_max | i16 x3 | A minus B, from the ADC's differential input (finer steps) |
| v33_mv | i16 | measured 3V3 rail (A2) |

Each ADC conversion averages over about 0.3 ms, so with data on the line the
values are averages of bits, not bit levels.

### 0x30 STATUS (1 Hz, and after any SET command)
| field | type | notes |
|---|---|---|
| uptime_us | u64 | |
| term_on | u8 | |
| bias_on | u8 | |
| stream_flags | u8 | current mask, see SET_STREAM |
| invert | u8 | RX decoded inverted (A/B swapped) |
| rx_level | u8 | RX pin level now (1 = mark) |
| idle_ms | u32 | time since the last edge (0 while data is flowing) |
| counters | u32 x 15 | runs, packets, breaks, nobreak_packets, framing_errors, glitches, short_breaks, short_mabs, rdm_packets, rdm_checksum_errors, dropped_packets (decoder queue full), dropped_usb, overruns, edges_dropped, rx_crc_errors |
| logic_mask | u8 | firmware 0.5+: logic probe channels running (bit0 CH1, bit1 CH2) |
| logic_pull | u8 | firmware 0.5+: 0 none, 1 pull-down, 2 pull-up |
| logic_dropped | u32 | firmware 0.5+: probe runs dropped since the channels were last switched on |

Older firmware ends STATUS after `counters`; read the logic fields only if present.

### 0x7F LOG
`text: char[]` UTF-8, no terminator. Debug messages shown in the app's log.

## PC -> Device

| type | name | payload |
|---|---|---|
| 0x80 | GET_INFO | none, reply HELLO + STATUS |
| 0x81 | SET_RELAYS | term:u8 (0/1), bias:u8 (0/1) |
| 0x82 | SET_STREAM | mask:u8 bit0 PACKET, bit1 EDGES, bit2 LINE, bit3 EDGES16. Default after boot 0x05 |
| 0x83 | SEND_RDM | flags:u8 (unused yet), data:u8[n] whole packet from the start code, checksum included (sent as given, so bad packets are possible). Sent once with break 176 us and MAB 12 us, then the device listens; the reply comes as a normal PACKET. Echoed as PACKET with TX_OWN. Firmware 0.2+ |
| 0x84 | SET_TIME | reserved |
| 0x85 | REBOOT_BOOTSEL | magic:u32 = 0xB007B007. Reboots into the RP2350 ROM USB bootloader (arduino-pico `rp2040.rebootToBootloader()`, which calls the ROM's reset_usb_boot), so the drive RP2350 appears with INFO_UF2.TXT. Copy DMXAnalyser.uf2 onto it and the board restarts with the new firmware |
| 0x86 | SET_INVERT | on:u8. Decode the line inverted (for reversed A/B) |
| 0x87 | RESET_STATS | none. Zeroes STATUS counters and packet seq |
| 0x98 | SET_LOGIC | mask:u8 (bit0 CH1 on GP2, bit1 CH2 on GP15, 0 = off), pull:u8 (0 none, 1 down, 2 up; default 2). Restarts both channels together, replies STATUS. Firmware 0.5+ (HELLO caps bit10). Off after boot; the app sends it again after reconnecting. See `hardware/LOGIC_PROBE.md` for wiring |

## Generator (fault injection) – draft v1, PC thread proposal

Turns the analyser into a DMX source with controllable faults, to test other testers
and fixtures. The RS-485 module has a single EN pin for driver and receiver, so
the analyser **cannot hear the line while it transmits**. A DMX source has to hold
the line at mark between packets, so while the generator runs EN stays high and no
PACKET messages arrive from the line. Progress is in GEN_STATUS. The fake RDM
responder and SEND_RDM raise EN only for their own packet and listen the rest of
the time; each packet they send is echoed as a PACKET with flags bit15 TX_OWN
(seq = 0xFFFFFFFF, timing fields are the nominal values sent).

The generator and the fake responder don't run at the same time (one
transceiver). From 0.5.2 the firmware enforces it both ways: GEN_RDM with enable
while the generator or playback runs is stored with enable = 0 (LOG, and GEN_STATUS
shows responder_on = 0), and GEN_CONFIG run / PLAY_CTRL start while the responder
is on are refused (refused = 4, play state 4). SEND_RDM is refused (LOG) while the
generator runs.

Safety: if the line has had traffic in the last 1.5 s that was not ours, GEN_CONFIG
with run != 0 is refused (LOG "line busy") unless `run` bit7 FORCE is set.
FORCE is how you deliberately emulate two sources on one line.

| type | name | payload |
|---|---|---|
| 0x90 | GEN_CONFIG | GenConfig (44 bytes, below). Applies at the next packet boundary |
| 0x91 | GEN_LEVELS | offset:u16 (0 = start code slot, ignored; 1 = channel 1), values:u8[n]. Up to 600 slots; a whole universe fits in one message (command frames up to 1300 bytes) |
| 0x92 | GEN_RDM | RdmResponder (below). Fake RDM device on the line |

GenConfig `<BBHIIIIIBBIBBHHII`:
| field | type | notes |
|---|---|---|
| run | u8 | 0 stop, 1 continuous, 2 send `count` packets then stop. bit7 FORCE |
| start_code | u8 | 0x00 normally |
| n_slots | u16 | data slots after the start code, 0..600 (over 512 = overlong packet test) |
| break_ns | u32 | e.g. 176000 |
| mab_ns | u32 | e.g. 12000 |
| bit_ps | u32 | 4000000 nominal (250 kbaud). Allowed 1000000..100000000 |
| interslot_ns | u32 | extra mark between slots, 0 normal |
| period_ns | u32 | break-to-break; if shorter than the packet, send back-to-back with mbb 0 |
| stop_bits | u8 | 2 normal, 1 or 0 (missing) |
| reserved | u8 | 0 |
| jitter_ns | u32 | random 0..jitter added to each period |
| fault | u8 | see below |
| reserved2 | u8 | 0 |
| fault_every | u16 | inject in 1 of every N packets (1 = every packet, 0 = off) |
| fault_slot | u16 | slot index for slot faults |
| fault_param | u32 | meaning depends on fault |
| count | u32 | packets for run = 2 |

fault codes:
- 0 NONE
- 1 FRAMING: stop bit(s) low at fault_slot
- 2 GLITCH: low pulse of fault_param ns inside the mark after fault_slot (or inside MAB if fault_slot = 0xFFFF)
- 3 DROP: skip the whole packet (gap in refresh)
- 4 BREAK: this packet uses break fault_param ns instead of break_ns
- 5 MAB: this packet uses MAB fault_param ns
- 6 SLOT_GAP: mark of fault_param ns after fault_slot
- 7 BREAK_IN_DATA: start a new break after fault_slot (packet cut short)
- 8 START_CODE: this packet uses start code fault_param & 0xFF
- 9 SLOT_COUNT: this packet has fault_param slots (alternating gives "two sources" pattern)
- 10 CORRUPT: XOR channel fault_slot with fault_param & 0xFF for this one packet (flicker)
- 11 BIT_RATE: this packet uses bit time fault_param ps (1000000..100000000)

Timing resolution is one system clock (6.7 ns at 150 MHz) and does not drift: bit
edges are placed from picosecond totals. Packet N+1 is built while N plays, so a
new GEN_CONFIG takes effect one or two packets later. GLITCH with a mark shorter
than glitch + 2 us stretches that mark. BREAK_IN_DATA sends the start bit and three
bits of the next slot, then the next packet's break.

RdmResponder `<B6sHHBBHB32s`:
| field | type | notes |
|---|---|---|
| enable | u8 | 0 off, 1 on |
| uid | u8[6] | big-endian, e.g. 7A70:00000099 |
| start_address | u16 | |
| footprint | u16 | |
| mode | u8 | 0 normal, 1 LATE (reply after delay_us), 2 BAD_CHECKSUM, 3 NO_REPLY, 4 NACK_ALL (UNKNOWN_PID), 5 WRONG_TN, 6 BAD_LENGTH, 7 IGNORE_MUTE (keeps answering discovery, causes collisions) |
| reserved | u8 | |
| delay_us | u16 | normal reply delay (e.g. 300) or the late delay in mode 1 |
| personality | u8 | |
| label | char[32] | NUL-padded DEVICE_LABEL |

Supported PIDs when normal: DISC_UNIQUE_BRANCH, DISC_MUTE, DISC_UN_MUTE, DEVICE_INFO,
DEVICE_LABEL, DMX_START_ADDRESS (GET/SET), IDENTIFY_DEVICE, SUPPORTED_PARAMETERS;
everything else NACK UNKNOWN_PID.

### 0x21 TX_LINE (device -> PC, every 100 ms while the generator or playback runs)
`<QHhhhhhHhhhB`, 29 bytes. LINE (0x20) keeps streaming too, but while transmitting
its values average data bits, so use this one.

The ADS1015 can't follow the data (about 3,300 conversions a second), so the
firmware times its conversions into the generator's idle mark between packets
(from the end of the last slot to the next break), where the driven level is known:
A high, B low. Each conversion needs about 0.55 ms of mark, so with a 512-slot
packet at a 25 ms period (about 2.2 ms of mark) there are about 3 per packet.
With back-to-back packets there is no mark window and `n_mark` stays 0.
During playback the firmware finds marks of 0.7 ms or more in the replayed runs and
uses those the same way.

| field | type | notes |
|---|---|---|
| t_us | u64 | uptime at the end of the window |
| n_mark | u16 | conversions taken inside mark windows (A, B and A-B together) |
| a_mark_mv | i16 | line A at mark, average |
| b_mark_mv | i16 | line B at mark, average |
| d_mark_min, d_mark_avg, d_mark_max | i16 x3 | A minus B at mark |
| n_any | u16 | A-B conversions outside mark windows (average over data bits) |
| d_any_min, d_any_max | i16 x2 | |
| v33_mv | i16 | |
| flags | u8 | firmware's verdict (the PC can apply its own thresholds to the numbers) |

flags (only judged from values that have samples):
- bit0 AB_SHORT: abs(d_mark_avg) < 200 mV
- bit1 A_LOW: a_mark < 800 mV (A shorted to GND, or pulled down)
- bit2 B_HIGH: b_mark > 2500 mV (B shorted to A or a supply, or pulled up)
- bit3 CONTENTION: d_mark_min < 0, or d_mark_max - d_mark_min > 600 mV (another driver)
- bit4 HEAVY_LOAD: 200 <= d_mark_avg < 1500 mV (too many terminations, low-impedance load)
- bit5 NO_LOAD: d_mark_avg > 2800 mV (no termination at all)
- bit6 CM_RANGE: (a_mark + b_mark)/2 outside 700..2600 mV (ground offset, driver on another supply)

### 0x31 GEN_STATUS (device -> PC, 1 Hz while the generator or responder is on, and after each GEN command)
`<BBIIIIBBBII`, 29 bytes (firmware before 0.5.2 sends the first 21):
| field | type | notes |
|---|---|---|
| running | u8 | generator transmitting |
| refused | u8 | result of the last GEN_CONFIG: 0 ok, 1 line busy, 2 bad config, 3 playback is running, 4 fake RDM device is on (0.5.2) |
| packets_sent | u32 | generator packets sent (dropped ones not counted) |
| faults_sent | u32 | packets with the fault applied (DROP included) |
| rdm_replies | u32 | sent by the fake responder |
| rdm_requests | u32 | valid RDM requests the fake responder saw |
| responder_on | u8 | |
| muted | u8 | fake responder is discovery-muted |
| identify | u8 | IDENTIFY_DEVICE state set by the controller |
| rdm_seen | u32 | RDM packets (0xCC with a break) the capture closed while the responder was listening (0.5.2) |
| rdm_missed | u32 | of those, closed too late to hand to the responder (idle flush or next break) (0.5.2) |

The fake responder answers 200 us after the request if delay_us = 0. In mode
BAD_LENGTH the message length byte is one more than the bytes sent. SUPPORTED_PARAMETERS
lists DEVICE_LABEL; SOFTWARE_VERSION_LABEL is also answered.

## Playback (record and replay)

The PC records with EDGES or EDGES16 (exact) or builds runs from PACKET timing,
and sends them as u16 runs. The device plays them with one-clock (6.7 ns) timing,
so faults in the recording come out again exactly. EN stays high for the whole
playback, so the analyser can't receive meanwhile; TX_LINE line checks run.
Playback, the generator and the fake responder don't run at the same time.

| type | name | payload |
|---|---|---|
| 0x94 | PLAY_RUNS | seq:u16, runs:u16[n] (u16 run format, up to 600 per message). Appended to a 65,536-run FIFO; runs that don't fit are dropped and counted, so use fifo_free for flow control |
| 0x95 | PLAY_CTRL | cmd:u8, prefill_ms:u16, flags:u8. cmd 0 stop now and flush, 1 start (begins output once prefill_ms of runs are buffered or the FIFO is 7/8 full; also resumes from pause), 2 pause holding mark, 3 finish (play what is buffered, then stop; send after the last PLAY_RUNS). flags bit7 FORCE (same line-busy rule as the generator) |

### 0x32 PLAY_STATUS (device -> PC, every 50 ms while playing or data is buffered, and after PLAY_CTRL)
`<BIIIIH`, 19 bytes:
| field | type | notes |
|---|---|---|
| state | u8 | 0 idle, 1 buffering, 2 playing, 3 paused, 4 refused (line busy, or the fake RDM device is on: see the LOG) |
| fifo_free_runs | u32 | entries free in the FIFO |
| fifo_used_runs | u32 | |
| runs_played | u32 | |
| underruns | u32 | times the FIFO ran dry while playing: the line is held at mark (a 4 us mark, then it stays there) until more runs arrive |
| last_seq | u16 | seq of the last PLAY_RUNS received |

The run being played when the FIFO runs dry finishes at its own level first, so
a recording that runs dry in the middle of a break makes a longer break. Keep
prefill at 200 ms or more. At 44 Hz with full universes, busy data is up to about
225,000 runs/s (450 KB/s as u16), typical DMX far less; USB full speed carries about
1 MB/s.

## Protocol investigation

For equipment that talks something other than DMX/RDM (proprietary start codes,
replies without a break, other baud rates or framing).

- Any start code, and any bytes that arrive without a break, already come through
  as PACKET (NO_BREAK flag). EDGES/EDGES16 can run at the same time as PACKET for
  a bit-exact view (SET_STREAM 0x0B = PACKET + EDGES16, or 0x0F with LINE).
- **SET_DECODER** changes the serial format the device decodes, and can split
  packets on idle gaps (for protocols without breaks).
- **SEND_FRAME** sends any frame in any format, then listens; the reply comes back
  as PACKET (and EDGES16 if on).

| type | name | payload |
|---|---|---|
| 0x96 | SEND_FRAME | header `<BIIIHHH` (19 bytes) + data:u8[n]. flags:u8 (bit0 no break, bit1 invert output, bit2 parity even, bit3 parity odd, bit4 1 stop bit (else 2), bit5 7 data bits (else 8)), break_ns:u32, mab_ns:u32, bit_ps:u32 (0 = 4000000), interslot_us:u16 (mark between slots, us), listen_ms:u16, n:u16, then n data bytes (1..600, sent as given: no start code is added). Refused (LOG) while the generator or playback runs. Echoed as PACKET with TX_OWN. For listen_ms afterwards, received packets are closed 3 slot times after the line goes idle, so each reply arrives at once as its own PACKET |
| 0x97 | SET_DECODER | `<IBBBIB` (12 bytes): bit_ps:u32 (0 = DMX default, else 1000000..1000000000), data_bits:u8 (5..8), parity:u8 (0 none, 1 even, 2 odd), stop_bits:u8 (1..2, only the first is checked), split_us:u32 (0 off; otherwise a mark between slots longer than this ends the packet and the next byte starts a new NO_BREAK packet), flags:u8 (0). Resets the decoder state; replies STATUS. A low longer than data+parity+3 bits counts as a break. Short break/MAB flags only apply in DMX format |

## Live console

Uses the generator: GEN_CONFIG with run = 1 and fault = 0, then GEN_LEVELS whenever
faders move (no rate limit; a whole universe fits in one message). New levels go
out within one to two packets (packet N+1 is built while N plays).

## Firmware update

`.github/workflows/build-firmware.yml` builds `firmware/DMXAnalyser` with arduino-cli
for the Waveshare RP2350 Zero and uploads the artifact **firmware-uf2** containing
`DMXAnalyser.uf2` and `firmware-version.txt` (e.g. `0.4.0`, from
`firmware/DMXAnalyser/version.h`, the same version HELLO reports). Tagged builds (v*)
attach both to the release. The app sends REBOOT_BOOTSEL, waits for the RP2350 drive,
copies the UF2, and reconnects.

## Notes
- Device never transmits on the line unless SEND_RDM or the generator / fake RDM responder is enabled.
- If the PC is slow, firmware drops whole frames (never partial) and counts them in STATUS.dropped.
