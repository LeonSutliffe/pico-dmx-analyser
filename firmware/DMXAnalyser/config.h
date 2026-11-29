// Board wiring and settings for the DMX analyser, rev K
// (Waveshare RP2350-Zero + MAX3485 module + ADS1015 board).
#pragma once

#define FW_VERSION_MAJOR 0
#define FW_VERSION_MINOR 3
#define FW_VERSION_PATCH 0
#define PROTO_VERSION    1
#define BOARD_NAME       "RP2350-Zero revK"

// RS-485 module. If no data ever decodes, TXD/RXD on the module may be named
// from the other side: swap these two numbers instead of rewiring.
#define PIN_DMX_TX   0   // module TXD (DI)
#define PIN_DMX_RX   1   // module RXD (RO), captured by PIO
#define PIN_DMX_EN   3   // module EN: high = transmit, low = receive (10k pull-down)

// ADS1015 on I2C0
#define PIN_I2C_SDA  4
#define PIN_I2C_SCL  5
#define ADS1015_ADDR 0x48 // ADDR pin tied to GND

// AQW212 relay LED chains, active LOW
#define PIN_BIAS_EN  6   // low = RDM bias resistors on
#define PIN_TERM_EN  7   // low = 120 ohm termination on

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
