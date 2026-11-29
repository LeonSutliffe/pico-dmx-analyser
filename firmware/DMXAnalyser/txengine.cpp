// Transmit engine. A 3-instruction PIO program plays a list of level runs
// (see txbuild.h) with one-clock resolution:
//   0: out pins, 1     ; level (autopull, so it waits here when the list ends)
//   1: out x, 31       ; run length - 3
//   2: jmp x--, 2
// DMA feeds the TX FIFO. The generator builds packet N+1 into one buffer
// while DMA plays packet N from the other, so packets follow seamlessly.
//
// The MAX3485 module has one EN pin for driver and receiver, so while EN is
// high the analyser can't hear the line. Generator mode keeps EN high the
// whole time (a DMX source must hold the line at mark between packets). The
// fake responder and SEND_RDM raise EN only for their own packet.
#include <Arduino.h>
#include <hardware/pio.h>
#include <hardware/pio_instructions.h>
#include <hardware/dma.h>
#include <hardware/gpio.h>
#include "config.h"
#include "shared.h"
#include "txengine.h"
#include "txbuild.h"
#include "generator.h"
#include "rdm_responder.h"

#define TXBUF_WORDS 6800            // 601 slots x 11 runs worst case, plus extras
static uint32_t txbuf[2][TXBUF_WORDS];

static uint16_t prog_instr[3];
static pio_program_t prog;
static PIO pio;
static int sm = -1;
static uint offset;
static int dma_ch = -1;
static uint32_t hz;

static DmxGenerator gen;
static RdmResponder resp;

enum State : uint8_t { ST_IDLE, ST_GEN, ST_GEN_STOPPING };
static State state = ST_IDLE;
static int sending = 0;            // buffer DMA is playing
static bool next_ready = false;    // the other buffer holds the next packet
static uint32_t next_len = 0;

static void en(bool transmit) { gpio_put(PIN_DMX_EN, transmit ? 1 : 0); }

static bool tx_done() {
  if (dma_channel_is_busy(dma_ch)) return false;
  if (!pio_sm_is_tx_fifo_empty(pio, sm)) return false;
  bool stalled = pio->sm[sm].execctrl & PIO_SM0_EXECCTRL_EXEC_STALLED_BITS;
  return stalled && pio_sm_get_pc(pio, sm) == offset;
}

static void dma_play(const uint32_t *words, uint32_t n) {
  dma_channel_set_read_addr(dma_ch, words, false);
  dma_channel_set_trans_count(dma_ch, n, true);
}

// Build a run list with the generator. Returns false when it has nothing to send.
static bool gen_build(int idx, uint32_t &len) {
  TxRunBuf tx;
  tx.begin(txbuf[idx], TXBUF_WORDS, hz);
  if (!gen.build_next(tx)) return false;
  tx.finish();
  len = tx.n;
  return len > 0;
}

static void publish() {
  g_tx.running = (state != ST_IDLE);
  g_tx.packets_sent = gen.packets_sent;
  g_tx.faults_sent = gen.faults_sent;
  g_tx.rdm_replies = resp.replies;
  g_tx.rdm_requests = resp.requests;
  g_tx.responder_on = resp.enabled();
  g_tx.muted = resp.muted;
  g_tx.identify = resp.identify;
}

// Put a copy of what we sent into the packet stream, flagged TX_OWN.
static void echo(const uint8_t *slots, uint16_t n, bool no_break, uint32_t brk_ns, uint32_t mab_ns, uint64_t t_us, uint64_t len_ps) {
  Packet *q = g_packets.write_slot();
  if (!q) return;
  memset(&q->h, 0, sizeof(q->h));
  q->h.seq = 0xFFFFFFFFu;
  q->h.t_start_ns = t_us * 1000ull;
  q->h.break_ns = no_break ? 0 : brk_ns;
  q->h.mab_ns = no_break ? 0 : mab_ns;
  q->h.mbb_ns = 0xFFFFFFFFu;
  q->h.length_ns = (uint32_t)(len_ps / 1000);
  q->h.gap_min_ns = n > 1 ? 0 : 0xFFFFFFFFu;
  q->h.gap_max_ns = n > 1 ? 0 : 0xFFFFFFFFu;
  q->h.bit_ps = 4000000;
  q->h.slot_count = n;
  q->h.stored_slots = n > DMX_MAX_SLOTS ? DMX_MAX_SLOTS : n;
  q->h.first_error_slot = 0xFFFF;
  q->h.flags = PF_TX_OWN | (no_break ? PF_NO_BREAK : 0);
  memcpy(q->slots, slots, q->h.stored_slots);
  g_packets.commit();
}

// Send one packet, blocking until it has left the pin. EN is raised and
// dropped around it unless the generator holds the line.
static void send_once(const uint8_t *slots, uint16_t n, bool no_break, uint64_t start_at_us) {
  const uint32_t brk = 176000, mab = 12000;
  TxRunBuf tx;
  tx.begin(txbuf[0], TXBUF_WORDS, hz);
  TxPacketSpec p;
  p.no_break = no_break;
  p.break_ns = brk;
  p.mab_ns = mab;
  p.slots = slots;
  p.n = n;
  tx.add_ns(true, 4000);        // 4 us of mark once the driver is on
  tx_build_packet(tx, p);
  tx.add_ns(true, 4000);        // and after the last stop bit
  tx.finish();
  uint64_t len_ps = tx.elapsed_ps();

  while (time_us_64() + 4 < start_at_us) tight_loop_contents();
  pio_sm_set_enabled(pio, sm, false);
  en(true);
  dma_play(txbuf[0], tx.n);
  uint64_t t0 = time_us_64();
  pio_sm_set_enabled(pio, sm, true);
  uint64_t timeout = t0 + len_ps / 1000000 + 2000;
  while (!tx_done() && time_us_64() < timeout) tight_loop_contents();
  en(false);
  echo(slots, n, no_break, brk, mab, t0 + 4, len_ps);
}

bool txe_begin() {
  hz = g_shared.tick_hz;
  gen.begin(hz);

  gpio_init(PIN_DMX_EN);
  gpio_put(PIN_DMX_EN, 0);          // receive
  gpio_set_dir(PIN_DMX_EN, true);

  prog_instr[0] = pio_encode_out(pio_pins, 1);
  prog_instr[1] = pio_encode_out(pio_x, 31);
  prog_instr[2] = pio_encode_jmp_x_dec(2);
  memset(&prog, 0, sizeof(prog));
  prog.instructions = prog_instr;
  prog.length = 3;
  prog.origin = -1;

  PIO pios[2] = {pio0, pio1};
  for (int i = 0; i < 2 && sm < 0; i++) {
    if (!pio_can_add_program(pios[i], &prog)) continue;
    int s = pio_claim_unused_sm(pios[i], false);
    if (s < 0) continue;
    pio = pios[i];
    sm = s;
    offset = pio_add_program(pio, &prog);
  }
  if (sm < 0) return false;

  pio_sm_config c = pio_get_default_sm_config();
  sm_config_set_wrap(&c, offset, offset + 2);
  sm_config_set_out_pins(&c, PIN_DMX_TX, 1);
  sm_config_set_out_shift(&c, true, true, 32);   // shift right, autopull 32 bits
  sm_config_set_fifo_join(&c, PIO_FIFO_JOIN_TX);
  sm_config_set_clkdiv(&c, 1.0f);
  pio_sm_set_pins_with_mask(pio, sm, 1u << PIN_DMX_TX, 1u << PIN_DMX_TX);     // idle at mark
  pio_sm_set_pindirs_with_mask(pio, sm, 1u << PIN_DMX_TX, 1u << PIN_DMX_TX);
  pio_gpio_init(pio, PIN_DMX_TX);
  pio_sm_init(pio, sm, offset, &c);

  dma_ch = dma_claim_unused_channel(false);
  if (dma_ch < 0) return false;
  dma_channel_config dc = dma_channel_get_default_config(dma_ch);
  channel_config_set_transfer_data_size(&dc, DMA_SIZE_32);
  channel_config_set_read_increment(&dc, true);
  channel_config_set_write_increment(&dc, false);
  channel_config_set_dreq(&dc, pio_get_dreq(pio, sm, true));
  dma_channel_configure(dma_ch, &dc, &pio->txf[sm], txbuf[0], 0, false);

  pio_sm_set_enabled(pio, sm, true);
  publish();
  return true;
}

void txe_set_levels(uint16_t offset_, const uint8_t *v, uint16_t n) {
  gen.set_levels(offset_, v, n);   // a packet being built may mix old and new values
}

bool txe_responder_listening() {
  return sm >= 0 && state == ST_IDLE && resp.enabled();
}

void txe_on_request(const Packet &p, uint64_t last_word_us) {
  if (!txe_responder_listening()) return;
  static RdmReply reply;
  resp.handle(p.slots, p.h.stored_slots, reply);
  publish();
  if (!reply.send) return;
  // End of the request on the uptime clock. The capture clock is aligned
  // to it; fall back to the last edge if that looks wrong.
  uint64_t now = time_us_64();
  uint64_t end_us = (p.h.t_start_ns + p.h.length_ns) / 1000ull;
  if (end_us > now || now - end_us > 3000) end_us = last_word_us + 8;
  // The 4 us lead-in mark counts towards the turnaround
  uint64_t start_at = end_us + reply.delay_us - 4;
  send_once(reply.data, reply.n, reply.no_break, start_at);
  publish();
}

static void start_generator() {
  uint32_t len;
  if (!gen_build(0, len)) { state = ST_IDLE; return; }
  pio_sm_set_enabled(pio, sm, false);
  en(true);
  dma_play(txbuf[0], len);
  pio_sm_set_enabled(pio, sm, true);
  sending = 0;
  state = ST_GEN;
  next_ready = gen_build(1, next_len);
}

void txe_poll() {
  if (sm < 0) return;

  if (g_tx.cfg_pending) {
    GenConfig c;
    memcpy(&c, (const void *)&g_tx.cfg, sizeof(c));
    uint8_t why = gen_check_config(c);
    uint8_t run = c.run & 0x7F;
    bool force = c.run & 0x80;
    if (!why && run && state == ST_IDLE && !force && g_shared.edge_seen &&
        millis() - g_shared.last_edge_ms < 1500)
      why = 1;   // someone else is sending on this line
    g_tx.refused = why;
    if (!why) {
      gen.set_config(c);
      if (run && state == ST_IDLE) start_generator();
      else if (!run && state == ST_GEN) state = ST_GEN_STOPPING;
    }
    publish();
    g_tx.cfg_pending = false;
  }
  if (g_tx.resp_pending) {
    RdmResponderConfig rc;
    memcpy(&rc, (const void *)&g_tx.resp, sizeof(rc));
    resp.configure(rc);
    publish();
    g_tx.resp_pending = false;
  }
  if (g_tx.send_pending) {
    uint16_t n = g_tx.send_len;
    if (state != ST_IDLE) g_tx.send_result = 1;
    else if (n == 0 || n > sizeof(g_tx.send_buf)) g_tx.send_result = 2;
    else {
      static uint8_t buf[260];
      memcpy(buf, (const void *)g_tx.send_buf, n);
      send_once(buf, n, false, 0);
      g_tx.send_result = 0;
    }
    g_tx.send_pending = false;
  }

  if (state == ST_GEN) {
    if (!dma_channel_is_busy(dma_ch)) {
      // The FIFO still holds the last few runs, so there is time to chain on.
      if (next_ready) {
        int nxt = 1 - sending;
        dma_play(txbuf[nxt], next_len);
        sending = nxt;
        next_ready = gen_build(1 - sending, next_len);   // false once the run is over
        publish();
      } else {
        state = ST_GEN_STOPPING;
      }
    }
  }
  if (state == ST_GEN_STOPPING && tx_done()) {
    state = ST_IDLE;
    next_ready = false;
    if (gen.running()) start_generator();   // restarted while stopping
    else en(false);
    publish();
  }
}
