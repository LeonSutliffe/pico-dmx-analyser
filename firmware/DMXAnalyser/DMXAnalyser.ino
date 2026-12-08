// DMX / RDM analyser firmware for the Waveshare RP2350-Zero (rev K board).
//
// Core 1: PIO + DMA capture of the RS-485 receive line, DMX/RDM decoding,
//         the transmit side (fault generator, fake RDM responder, SEND_RDM)
//         and the two-channel logic probe.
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
#include "txengine.h"
#include "runcodec.h"
#include "logic.h"

SpscQueue<Packet, 16> g_packets;
SpscQueue<EdgeBlock, 24> g_edges;
SpscQueue<LogicBlock, 16> g_logic;
Shared g_shared;
LogicShared g_logicsh;
TxShared g_tx;
PlayShared g_play;

static uint8_t stream_mask = STREAM_DEFAULT;
static bool term_on = false, bias_on = false;
static bool was_connected = false;
static uint32_t last_status_ms = 0;
static uint16_t caps = 0x0001 | 0x0002 | 0x0004 | 0x0008 | 0x0010 | 0x0020 | 0x0040 | 0x0080 | 0x0100 | 0x0200 | 0x0400;  // edges, ADC, RDM tx, relays, invert, generator, playback, EDGES16, SEND_FRAME, SET_DECODER, LOGIC
static uint32_t last_gen_status_ms = 0;
static uint32_t last_play_status_ms = 0;
static uint8_t play_esc = 0;          // PLAY_RUNS escape entries still to come
static uint32_t play_esc_ticks = 0;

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
  // EN (GP3) and TX (GP0) are set up by the transmit engine on core 1.
  // EN has a 10k pull-down, so the driver stays off until then.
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
  strncpy(h.board, ANALYSER_BOARD_NAME, sizeof(h.board));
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
    uint8_t logic_mask, logic_pull;
    uint32_t logic_dropped;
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
  m.logic_mask = g_logicsh.mask; m.logic_pull = g_logicsh.pull; m.logic_dropped = g_logicsh.dropped;
  proto_send(MSG_STATUS, &m, sizeof(m));
  last_status_ms = millis();
}

static void send_gen_status() {
  struct __attribute__((packed)) {
    uint8_t running, refused;
    uint32_t packets_sent, faults_sent, rdm_replies, rdm_requests;
    uint8_t responder_on, muted, identify;
    uint32_t rdm_seen, rdm_missed;
  } m;
  m.running = g_tx.running; m.refused = g_tx.refused;
  m.packets_sent = g_tx.packets_sent; m.faults_sent = g_tx.faults_sent;
  m.rdm_replies = g_tx.rdm_replies; m.rdm_requests = g_tx.rdm_requests;
  m.responder_on = g_tx.responder_on; m.muted = g_tx.muted; m.identify = g_tx.identify;
  m.rdm_seen = g_tx.rdm_seen; m.rdm_missed = g_tx.rdm_missed;
  proto_send(MSG_GEN_STATUS, &m, sizeof(m));
  last_gen_status_ms = millis();
}

static void send_play_status() {
  struct __attribute__((packed)) {
    uint8_t state;
    uint32_t fifo_free, fifo_used, runs_played, underruns;
    uint16_t last_seq;
  } m;
  uint32_t used = g_play.wr - g_play.rd;
  m.state = g_play.state;
  m.fifo_free = PLAY_FIFO_N - used;
  m.fifo_used = used;
  m.runs_played = g_play.runs_played;
  m.underruns = g_play.underruns;
  m.last_seq = g_play.last_seq;
  proto_send(MSG_PLAY_STATUS, &m, sizeof(m));
  last_play_status_ms = millis();
}

static void play_append(const uint8_t *p, size_t n) {
  uint16_t seq = p[0] | p[1] << 8;
  size_t runs = (n - 2) / 2;
  uint32_t wr = g_play.wr;
  uint32_t free_ = PLAY_FIFO_N - (wr - g_play.rd);
  size_t take = runs < free_ ? runs : free_;
  uint32_t ticks = 0;
  for (size_t i = 0; i < take; i++) {
    uint16_t v = p[2 + 2 * i] | p[3 + 2 * i] << 8;
    g_play.fifo[(wr + i) & (PLAY_FIFO_N - 1)] = v;
    // Keep a running total of buffered time (for prefill)
    if (play_esc) {
      play_esc_ticks |= (play_esc == 2 ? v : (uint32_t)v << 16);
      if (--play_esc == 0) ticks += play_esc_ticks > 0x40000000u ? 0x40000000u : play_esc_ticks;
    } else if ((v & 0x7FFF) == 0) {
      play_esc = 2;
      play_esc_ticks = 0;
    } else {
      ticks += v & 0x7FFF;
    }
  }
  g_play.in_ticks_lo = g_play.in_ticks_lo + ticks;
  __dmb();
  g_play.wr = wr + take;
  g_play.last_seq = seq;
  if (take < runs) g_play.overflows = g_play.overflows + (runs - take);
}

// Runs as u16 (see runcodec.h), split into messages of at most 512 entries.
// EDGES16 header: t_ns, dropped, count. LOGIC adds ch and the level after the
// last run of each message.
static void send_runs16(uint8_t type, const uint32_t *runs, uint16_t count, uint64_t t_ns,
                        uint32_t dropped, int ch = -1, uint8_t end_level = 0) {
  static uint16_t out[520];
  uint32_t hz = g_shared.tick_hz;
  uint64_t chunk_ticks = 0;
  uint16_t n = 0;
  bool last_high = !end_level;
  auto flush = [&](bool force) {
    if (!n && !force) return;
    struct __attribute__((packed)) { uint64_t t_ns; uint32_t dropped; uint16_t count; uint8_t ch, level; } h =
        {t_ns, dropped, n, (uint8_t)(ch < 0 ? 0 : ch), (uint8_t)!last_high};
    proto_send(type, &h, ch < 0 ? 14 : sizeof(h), out, n * sizeof(uint16_t));
    t_ns += chunk_ticks * 1000000000ull / hz;
    chunk_ticks = 0;
    n = 0;
    dropped = 0;
  };
  for (uint16_t i = 0; i < count; i++) {
    uint32_t r = runs[i];
    uint32_t ticks = r & 0x7FFFFFFF;
    if (n + 3 > 512) flush(false);
    n += run16_encode(r >> 31, ticks, out + n);
    last_high = r >> 31;
    chunk_ticks += ticks ? ticks : 1;
  }
  flush(count == 0);
}

static void send_edges16(const EdgeBlock *e) {
  send_runs16(MSG_EDGES16, e->runs, e->count, e->t_ns, e->dropped);
}

// Wait (briefly) for core 1 to take a request
static void wait_core1(volatile bool &pending) {
  uint32_t t = millis();
  while (pending && millis() - t < 50) delay(1);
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
        stream_mask = p[0] & (STREAM_PACKET | STREAM_EDGES | STREAM_LINE | STREAM_EDGES16);
        g_shared.edges_enabled = (stream_mask & (STREAM_EDGES | STREAM_EDGES16)) != 0;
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
      if (n < 2 || n - 1 > sizeof(g_tx.send_buf)) { proto_log("SEND_RDM: bad length"); break; }
      if (g_tx.send_pending) { proto_log("SEND_RDM: still sending the previous packet"); break; }
      memcpy(g_tx.send_buf, p + 1, n - 1);   // p[0] = flags (reply is captured as a normal PACKET)
      g_tx.send_len = n - 1;
      g_tx.send_raw = false;
      g_tx.send_pending = true;
      wait_core1(g_tx.send_pending);
      if (g_tx.send_pending) proto_log("SEND_RDM: timed out");
      else if (g_tx.send_result == 1) proto_log("SEND_RDM refused: generator is running");
      else if (g_tx.send_result == 2) proto_log("SEND_RDM: bad length");
      break;
    case CMD_SEND_FRAME: {
      if (n < sizeof(SendFrameHdr)) { proto_log("SEND_FRAME: need a %u-byte header", (unsigned)sizeof(SendFrameHdr)); break; }
      if (g_tx.send_pending) { proto_log("SEND_FRAME: still sending the previous frame"); break; }
      SendFrameHdr h;
      memcpy(&h, p, sizeof(h));
      size_t dn = n - sizeof(h);
      if (h.n < dn) dn = h.n;
      if (dn == 0 || dn > sizeof(g_tx.send_buf)) { proto_log("SEND_FRAME: 1..%u data bytes", (unsigned)sizeof(g_tx.send_buf)); break; }
      memcpy(&g_tx.frame, &h, sizeof(h));
      memcpy(g_tx.send_buf, p + sizeof(h), dn);
      g_tx.send_len = dn;
      g_tx.send_raw = true;
      g_tx.send_pending = true;
      wait_core1(g_tx.send_pending);
      if (g_tx.send_pending) proto_log("SEND_FRAME: timed out");
      else if (g_tx.send_result == 1) proto_log("SEND_FRAME refused: generator or playback is running");
      break;
    }
    case CMD_SET_DECODER:
      if (n < sizeof(DecoderFormat)) { proto_log("SET_DECODER: need %u bytes", (unsigned)sizeof(DecoderFormat)); break; }
      memcpy(&g_tx.fmt, p, sizeof(DecoderFormat));
      g_tx.fmt_pending = true;
      wait_core1(g_tx.fmt_pending);
      if (!g_tx.fmt_ok) proto_log("SET_DECODER: format not supported (5-8 data bits, parity 0-2, 1-2 stop bits, 1 kbit/s to 1 Mbit/s)");
      send_status();
      break;
    case CMD_SET_LOGIC:
      if (n < 1) break;
      g_logicsh.req_mask = p[0] & 3;
      g_logicsh.req_pull = n >= 2 ? p[1] : LOGIC_PULL_DEFAULT;
      g_logicsh.req_pending = true;
      wait_core1(g_logicsh.req_pending);
      if (p[0] & 3) {
        if (!g_logicsh.ok) proto_log("logic probe unavailable: no free PIO state machines or DMA channels");
        else if (g_logicsh.req_pending) proto_log("SET_LOGIC: timed out");
      }
      send_status();
      break;
    case CMD_GEN_CONFIG:
      if (n < sizeof(GenConfig)) { proto_log("GEN_CONFIG: need %u bytes", (unsigned)sizeof(GenConfig)); break; }
      memcpy(&g_tx.cfg, p, sizeof(GenConfig));
      g_tx.cfg_pending = true;
      wait_core1(g_tx.cfg_pending);
      if (g_tx.refused == 1) proto_log("generator refused: line busy (other traffic in the last 1.5 s, set FORCE to override)");
      else if (g_tx.refused == 2) proto_log("generator refused: bad config");
      else if (g_tx.refused == 4) proto_log("generator refused: the fake RDM device is on");
      send_gen_status();
      break;
    case CMD_GEN_LEVELS:
      if (n >= 2) txe_set_levels((uint16_t)(p[0] | p[1] << 8), p + 2, (uint16_t)(n - 2));
      break;
    case CMD_PLAY_RUNS:
      if (n >= 4) play_append(p, n);
      break;
    case CMD_PLAY_CTRL:
      if (n < 1) break;
      g_play.cmd = p[0];
      g_play.prefill_ms = n >= 3 ? (uint16_t)(p[1] | p[2] << 8) : 200;
      g_play.flags = n >= 4 ? p[3] : 0;
      if (p[0] == 0) { play_esc = 0; }
      g_play.cmd_pending = true;
      wait_core1(g_play.cmd_pending);
      if (g_play.state == 4 && g_tx.responder_on) proto_log("playback refused: the fake RDM device is on");
      else if (g_play.state == 4) proto_log("playback refused: line busy (other traffic in the last 1.5 s, set FORCE to override)");
      send_play_status();
      break;
    case CMD_GEN_RDM:
      if (n < sizeof(RdmResponderConfig)) { proto_log("GEN_RDM: need %u bytes", (unsigned)sizeof(RdmResponderConfig)); break; }
      memcpy(&g_tx.resp, p, sizeof(RdmResponderConfig));
      g_tx.resp_pending = true;
      wait_core1(g_tx.resp_pending);
      if (g_tx.resp_refused) proto_log("fake RDM device refused: stop the generator, console or playback first");
      send_gen_status();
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
    if (connected && (stream_mask & STREAM_EDGES16)) send_edges16(e);
    g_edges.release();
  }

  for (int i = 0; i < 4; i++) {
    LogicBlock *b = g_logic.read_slot();
    if (!b) break;
    if (connected)
      send_runs16(MSG_LOGIC, b->runs, b->count, b->t_ns, b->dropped, b->ch, b->level);
    g_logic.release();
  }

  LineReport lr;
  if (linemon_poll(lr) && connected && (stream_mask & STREAM_LINE))
    proto_send(MSG_LINE, &lr, sizeof(lr));
  TxLineReport tl;
  if (linemon_tx_report(tl) && connected)
    proto_send(MSG_TX_LINE, &tl, sizeof(tl));

  if (connected && millis() - last_status_ms >= STATUS_PERIOD_MS) send_status();
  if (connected && (g_tx.running || g_tx.responder_on) && millis() - last_gen_status_ms >= 1000) send_gen_status();
  if (connected && (g_tx.playing || g_play.wr != g_play.rd) && millis() - last_play_status_ms >= 50) send_play_status();
}

// ---- core 1 ----
void setup1() {
  if (!capture_begin()) g_shared.capture_ok = false;
  if (!txe_begin()) g_shared.capture_ok = false;
  logic_begin();   // g_logicsh.ok says whether it worked
}

void loop1() {
  capture_poll();
  txe_poll();
  logic_poll();
}
