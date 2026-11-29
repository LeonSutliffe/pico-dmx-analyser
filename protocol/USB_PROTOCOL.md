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
| caps | u16 | bit0 edges, bit1 ADC line monitor, bit2 RDM transmit, bit3 relays, bit4 invert, bit5 generator + fake responder |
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

### 0x7F LOG
`text: char[]` UTF-8, no terminator. Debug messages shown in the app's log.

## PC -> Device

| type | name | payload |
|---|---|---|
| 0x80 | GET_INFO | none, reply HELLO + STATUS |
| 0x81 | SET_RELAYS | term:u8 (0/1), bias:u8 (0/1) |
| 0x82 | SET_STREAM | mask:u8 bit0 PACKET, bit1 EDGES, bit2 LINE. Default after boot 0x05 |
| 0x83 | SEND_RDM | flags:u8 (unused yet), data:u8[n] whole packet from the start code, checksum included (sent as given, so bad packets are possible). Sent once with break 176 us and MAB 12 us, then the device listens; the reply comes as a normal PACKET. Echoed as PACKET with TX_OWN. Firmware 0.2+ |
| 0x84 | SET_TIME | reserved |
| 0x85 | REBOOT_BOOTSEL | magic:u32 = 0xB007B007, reboots to UF2 bootloader for firmware update |
| 0x86 | SET_INVERT | on:u8. Decode the line inverted (for reversed A/B) |
| 0x87 | RESET_STATS | none. Zeroes STATUS counters and packet seq |

## Generator (fault injection) – draft v1, PC thread proposal

Turns the analyser into a DMX source with controllable faults, to test other testers
and fixtures. The RS-485 module has a single EN pin for driver and receiver, so
the analyser **cannot hear the line while it transmits**. A DMX source has to hold
the line at mark between packets, so while the generator runs EN stays high and no
PACKET messages arrive from the line. Progress is in GEN_STATUS. The fake RDM
responder and SEND_RDM raise EN only for their own packet and listen the rest of
the time; each packet they send is echoed as a PACKET with flags bit15 TX_OWN
(seq = 0xFFFFFFFF, timing fields are the nominal values sent).

The generator and the fake responder don't run at the same time: the responder
only answers while the generator is stopped. SEND_RDM is refused (LOG) while the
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

### 0x31 GEN_STATUS (device -> PC, 1 Hz while the generator or responder is on, and after each GEN command)
`<BBIIIIBBB`, 22 bytes:
| field | type | notes |
|---|---|---|
| running | u8 | generator transmitting |
| refused | u8 | result of the last GEN_CONFIG: 0 ok, 1 line busy, 2 bad config |
| packets_sent | u32 | generator packets sent (dropped ones not counted) |
| faults_sent | u32 | packets with the fault applied (DROP included) |
| rdm_replies | u32 | sent by the fake responder |
| rdm_requests | u32 | valid RDM requests the fake responder saw |
| responder_on | u8 | |
| muted | u8 | fake responder is discovery-muted |
| identify | u8 | IDENTIFY_DEVICE state set by the controller |

The fake responder answers 200 us after the request if delay_us = 0. In mode
BAD_LENGTH the message length byte is one more than the bytes sent. SUPPORTED_PARAMETERS
lists DEVICE_LABEL; SOFTWARE_VERSION_LABEL is also answered.

## Notes
- Device never transmits on the line unless SEND_RDM or the generator / fake RDM responder is enabled.
- If the PC is slow, firmware drops whole frames (never partial) and counts them in STATUS.dropped.
