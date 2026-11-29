// DMX / RDM analyser firmware for the Waveshare RP2350-Zero (rev K board).
//
// Core 1: PIO + DMA capture of the RS-485 receive line, DMX/RDM decoding.
// Core 0: USB link to the PC app, ADS1015 line monitor, relays.
//
// Build with the "Raspberry Pi Pico/RP2040/RP2350" core by Earle Philhower,
// board "Waveshare RP2350 Zero". See ../README.md.
#include <Arduino.h>
#include <hardware/gpio.h>
#include "config.h"
#include "shared.h"
#include "capture.h"
#include "protocol.h"
#include "linemon.h"

SpscQueue<Packet, 16> g_packets;
SpscQueue<EdgeBlock, 24> g_edges;
Shared g_shared;

static uint8_t stream_mask = STREAM_DEFAULT;
static bool term_on = false, bias_on = false;
static bool was_connected = false;
static uint32_t last_status_ms = 0;
static uint16_t caps = 0x0001 | 0x0002 | 0x0008 | 0x0010;  // edges, ADC, relays, invert

static void set_relay(uint pin, bool on) {
  gpio_put(pin, on ? 0 : 1);  // LED chain is pulled low to switch on
}

static void pins_begin() {
  // Relays off before the pins become outputs
  const uint relays[2] = {PIN_BIAS_EN, PIN_TERM_EN};
  for (uint p : relays) {
    gpio_init(p);
    gpio_put(p, 1);
    gpio_set_dir(p, true);
    gpio_set_drive_strength(p, GPIO_DRIVE_STRENGTH_12MA);
  }
  // Receive only: driver disabled, TX idles at mark
  gpio_init(PIN_DMX_EN);
  gpio_put(PIN_DMX_EN, 0);
  gpio_set_dir(PIN_DMX_EN, true);
  gpio_init(PIN_DMX_TX);
  gpio_put(PIN_DMX_TX, 1);
  gpio_set_dir(PIN_DMX_TX, true);
}

static void read_stats(DecoderStats &s) {
  uint32_t a, b;
  do {
    a = g_shared.stats_seq;
    __dmb();
    memcpy(&s, (const void *)&g_shared.stats, sizeof(s));
    __dmb();
    b = g_shared.stats_seq;
  } while (a != b || (a & 1));
}

static void send_hello() {
  struct __attribute__((packed)) {
    uint8_t proto;
    uint8_t fw[3];
    uint32_t tick_hz;
    uint16_t caps;
    char board[16];
  } h;
  memset(&h, 0, sizeof(h));
  h.proto = PROTO_VERSION;
  h.fw[0] = FW_VERSION_MAJOR; h.fw[1] = FW_VERSION_MINOR; h.fw[2] = FW_VERSION_PATCH;
  h.tick_hz = g_shared.tick_hz;
  h.caps = caps;
  strncpy(h.board, BOARD_NAME, sizeof(h.board));
  proto_send(MSG_HELLO, &h, sizeof(h));
}

static void send_status() {
  DecoderStats s;
  read_stats(s);
  struct __attribute__((packed)) {
    uint64_t uptime_us;
    uint8_t term, bias, stream, invert, rx_level;
    uint32_t idle_ms;
    uint32_t c[15];
  } m;
  m.uptime_us = time_us_64();
  m.term = term_on; m.bias = bias_on; m.stream = stream_mask;
  m.invert = g_shared.invert; m.rx_level = g_shared.rx_level;
  uint32_t since = millis() - g_shared.last_edge_ms;
  m.idle_ms = since > 20 ? since : 0;
  m.c[0] = s.runs;            m.c[1] = s.packets;          m.c[2] = s.breaks;
  m.c[3] = s.nobreak_packets; m.c[4] = s.framing_errors;   m.c[5] = s.glitches;
  m.c[6] = s.short_breaks;    m.c[7] = s.short_mabs;       m.c[8] = s.rdm_packets;
  m.c[9] = s.rdm_checksum_errors; m.c[10] = s.dropped_packets; m.c[11] = proto_dropped_usb;
  m.c[12] = s.overruns;       m.c[13] = g_shared.edges_dropped; m.c[14] = proto_rx_crc_errors;
  proto_send(MSG_STATUS, &m, sizeof(m));
  last_status_ms = millis();
}

static void on_command(uint8_t type, const uint8_t *p, size_t n) {
  switch (type) {
    case CMD_GET_INFO:
      send_hello();
      send_status();
      break;
    case CMD_SET_RELAYS:
      if (n >= 2) {
        term_on = p[0] != 0;
        bias_on = p[1] != 0;
        set_relay(PIN_TERM_EN, term_on);
        set_relay(PIN_BIAS_EN, bias_on);
      }
      send_status();
      break;
    case CMD_SET_STREAM:
      if (n >= 1) {
        stream_mask = p[0] & (STREAM_PACKET | STREAM_EDGES | STREAM_LINE);
        g_shared.edges_enabled = (stream_mask & STREAM_EDGES) != 0;
      }
      send_status();
      break;
    case CMD_SET_INVERT:
      if (n >= 1) g_shared.req_invert = p[0] != 0;
      delay(2);  // let core 1 apply it so STATUS shows the new setting
      send_status();
      break;
    case CMD_RESET_STATS:
      g_shared.req_reset_stats = true;
      proto_rx_crc_errors = 0;
      proto_dropped_usb = 0;
      delay(2);
      send_status();
      break;
    case CMD_REBOOT_BOOTSEL:
      if (n >= 4 && (p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24) == 0xB007B007u) {
        proto_log("rebooting to UF2 bootloader");
        Serial.flush();
        delay(50);
        rp2040.rebootToBootloader();
      }
      break;
    case CMD_SEND_RDM:
      proto_log("SEND_RDM is not supported by firmware %d.%d.%d", FW_VERSION_MAJOR, FW_VERSION_MINOR, FW_VERSION_PATCH);
      break;
    default:
      proto_log("unknown command 0x%02x", type);
      break;
  }
}

void setup() {
  pins_begin();
  Serial.begin(115200);  // USB CDC, baud rate ignored
  linemon_begin();
  g_shared.edges_enabled = (stream_mask & STREAM_EDGES) != 0;
}

void loop() {
  proto_rx_poll(on_command);

  bool connected = (bool)Serial;
  if (connected && !was_connected) {
    send_hello();
    send_status();
    if (!g_shared.capture_ok) proto_log("capture failed to start (no free PIO state machine or DMA channel)");
  }
  was_connected = connected;

  // Packets: always drain the queue, send only if enabled
  for (int i = 0; i < 4; i++) {
    Packet *p = g_packets.read_slot();
    if (!p) break;
    if (connected && (stream_mask & STREAM_PACKET))
      proto_send(MSG_PACKET, &p->h, sizeof(p->h), p->slots, p->h.stored_slots);
    g_packets.release();
  }

  for (int i = 0; i < 2; i++) {
    EdgeBlock *e = g_edges.read_slot();
    if (!e) break;
    if (connected && (stream_mask & STREAM_EDGES)) {
      struct __attribute__((packed)) { uint64_t t_ns; uint32_t dropped; uint16_t count; } h =
          {e->t_ns, e->dropped, e->count};
      proto_send(MSG_EDGES, &h, sizeof(h), e->runs, e->count * sizeof(uint32_t));
    }
    g_edges.release();
  }

  LineReport lr;
  if (linemon_poll(lr) && connected && (stream_mask & STREAM_LINE))
    proto_send(MSG_LINE, &lr, sizeof(lr));

  if (connected && millis() - last_status_ms >= STATUS_PERIOD_MS) send_status();
}

// ---- core 1 ----
void setup1() {
  if (!capture_begin()) g_shared.capture_ok = false;
}

void loop1() {
  capture_poll();
}
