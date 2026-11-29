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
| caps | u16 | bit0 edges, bit1 ADC line monitor, bit2 RDM transmit (not yet), bit3 relays, bit4 invert |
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
- bit15 TX_OWN: reserved, sent by the analyser itself (when SEND_RDM exists)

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
| 0x83 | SEND_RDM | flags:u8 (bit0 expect response), data:u8[n]. Not in firmware 0.1: replies with LOG "not supported" |
| 0x84 | SET_TIME | reserved |
| 0x85 | REBOOT_BOOTSEL | magic:u32 = 0xB007B007, reboots to UF2 bootloader for firmware update |
| 0x86 | SET_INVERT | on:u8. Decode the line inverted (for reversed A/B) |
| 0x87 | RESET_STATS | none. Zeroes STATUS counters and packet seq |

## Notes
- Device never transmits on the line unless SEND_RDM is received.
- If the PC is slow, firmware drops whole frames (never partial) and counts them in STATUS.dropped.
