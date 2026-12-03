// Board wiring and settings for the DMX analyser, rev K
// (Waveshare RP2350-Zero + MAX3485 module + ADS1015 board).
#pragma once

#include "version.h"
#define PROTO_VERSION    1
#define ANALYSER_BOARD_NAME "RP2350-Zero revK"   // (the core defines its own BOARD_NAME)

// RS-485 module "RS485 V2.05". Its TXD/RXD pins are named from the module's
// side (confirmed on the bench 2026-12-01): module TXD is the receiver output
// (RO) and module RXD is the driver input (DI). With the rev K wiring
// (GP0 to module TXD, GP1 to module RXD) that gives:
#define PIN_DMX_TX   1   // GP1 -> module RXD pin (DI)
#define PIN_DMX_RX   0   // GP0 <- module TXD pin (RO), captured by PIO
// The module's A/B terminals are the other way round from the XLR on this
// board (bench, 2026-12-01: the line measures the right way up at the XLR,
// but the module's RO came out inverted until "Invert A/B" was ticked).
// 1 = flip both receive and transmit in firmware so the app's Invert A/B box
// is only needed for a genuinely reversed cable. If you swap the two wires
// at the module's A/B terminals instead, set this to 0.
#define BOARD_AB_SWAPPED 1

#define PIN_DMX_EN   3   // module EN: high = transmit, low = receive (10k pull-down)

// ADS1015 on I2C0
#define PIN_I2C_SDA  4
#define PIN_I2C_SCL  5
#define ADS1015_ADDR 0x48 // ADDR pin tied to GND

// AQW212 relay LED chains, active LOW
#define PIN_BIAS_EN  6   // low = RDM bias resistors on
#define PIN_TERM_EN  7   // low = 120 ohm termination on

// Two-channel logic probe (firmware 0.5). Fly leads from the Pico's header
// pins, not on the stripboard: see hardware/LOGIC_PROBE.md. Both are
// 5 V tolerant pins (on the RP2350 only the ADC pins GP26-29 are not), and on
// the rev K stripboard their strips carry nothing else.
#define PIN_LOGIC_CH1 2   // GP2, right header, 3rd pin from the USB end
#define PIN_LOGIC_CH2 15  // GP15, left header, 8th pin from the USB end
#define LOGIC_PULL_DEFAULT 2   // 0 none, 1 down, 2 up (pull-downs are unreliable on early RP2350, erratum E9)

// Line monitor dividers: V_adc = V_line/11 + V_3V3*5/11
// (100k from the line, 20k to GND, 20k to 3V3)
#define DIV_LINE_GAIN 11
#define DIV_REF_GAIN  5

// Timing
#define IDLE_FLUSH_MS   100   // close a packet after this long with no edges
#define STATUS_PERIOD_MS 1000
#define LINE_PERIOD_MS   100

// Default stream mask after boot: PACKET + LINE
#define STREAM_PACKET 0x01
#define STREAM_EDGES  0x02
#define STREAM_LINE   0x04
#define STREAM_EDGES16 0x08
#define STREAM_DEFAULT (STREAM_PACKET | STREAM_LINE)
