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
#include "capture.h"
#include "txbuild.h"
#include "generator.h"
#include "rdm_responder.h"
#include "runcodec.h"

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

enum State : uint8_t { ST_IDLE, ST_GEN, ST_GEN_STOPPING, ST_PLAY };
static State state = ST_IDLE;
static int sending = 0;            // buffer DMA is playing
static bool next_ready = false;    // the other buffer holds the next packet
static uint32_t next_len = 0;
static uint64_t next_start_ps = 0;
static uint64_t p_mark_win_ticks;  // playback: a mark this long is a line-monitor window // uptime (ps) when the next built packet will start playing

static void en(bool transmit) { gpio_put(PIN_DMX_EN, transmit ? 1 : 0); }

// Output polarity: the board's own A/B swap, flipped again for a deliberate
// "A/B reversed" transmission.
static void tx_polarity(bool reversed) {
  bool inv = reversed != (BOARD_AB_SWAPPED != 0);
  gpio_set_outover(PIN_DMX_TX, inv ? GPIO_OVERRIDE_INVERT : GPIO_OVERRIDE_NORMAL);
}

// True once everything queued has left the pin: DMA idle, FIFO empty and the
// state machine stalled on the autopull of `out pins` (PC at offset, and the
// TXSTALL debug flag sets again after being cleared). EXECCTRL.EXEC_STALLED
// can't be used for this: it only covers instructions forced through SMx_INSTR,
// so it never reads as stalled here (that bug left EN high after a stop).
static bool tx_done() {
  if (dma_channel_is_busy(dma_ch)) return false;
  if (!pio_sm_is_tx_fifo_empty(pio, sm)) return false;
  if (pio_sm_get_pc(pio, sm) != offset) return false;
  const uint32_t stall = 1u << (PIO_FDEBUG_TXSTALL_LSB + sm);
  pio->fdebug = stall;                       // write 1 to clear
  busy_wait_us_32(2);                        // hundreds of SM clocks
  return (pio->fdebug & stall) && pio_sm_get_pc(pio, sm) == offset &&
         pio_sm_is_tx_fifo_empty(pio, sm);
}

// Longest time we wait for the last runs to drain after the DMA has finished
// before forcing the line back to receive anyway.
static const uint32_t DRAIN_TIMEOUT_MS = 1500;
static uint32_t drain_since_ms = 0;
static bool draining = false;

static bool drained() {
  if (tx_done()) { draining = false; return true; }
  if (dma_channel_is_busy(dma_ch)) { draining = false; return false; }
  if (!draining) { draining = true; drain_since_ms = millis(); return false; }
  if (millis() - drain_since_ms < DRAIN_TIMEOUT_MS) return false;
  // Something is wrong: reset the state machine to mark and give up.
  draining = false;
  pio_sm_set_enabled(pio, sm, false);
  pio_sm_clear_fifos(pio, sm);
  pio_sm_restart(pio, sm);
  pio_sm_exec(pio, sm, pio_encode_jmp(offset));
  pio_sm_set_pins_with_mask(pio, sm, 1u << PIN_DMX_TX, 1u << PIN_DMX_TX);
  pio_sm_set_enabled(pio, sm, true);
  return true;
}

static void dma_play(const uint32_t *words, uint32_t n) {
  dma_channel_set_read_addr(dma_ch, words, false);
  dma_channel_set_trans_count(dma_ch, n, true);
}

// Build a run list with the generator. Returns false when it has nothing to send.
static void set_window(int idx, uint64_t from_us, uint64_t until_us) {
  g_tx.win_seq = g_tx.win_seq + 1;
  __dmb();
  g_tx.win_from_us[idx] = from_us;
  g_tx.win_until_us[idx] = until_us;
  __dmb();
  g_tx.win_seq = g_tx.win_seq + 1;
}

static bool gen_build(int idx, uint32_t &len) {
  TxRunBuf tx;
  tx.begin(txbuf[idx], TXBUF_WORDS, hz);
  if (!gen.build_next(tx)) return false;
  tx.finish();
  len = tx.n;
  // The PIO plays packets back to back from one clock, so each packet's
  // start time is the previous start plus its length.
  set_window(idx, (next_start_ps + gen.last_mark_from_ps) / 1000000ull,
             (next_start_ps + gen.last_total_ps) / 1000000ull);
  next_start_ps += gen.last_total_ps;
  return len > 0;
}

static void publish() {
  g_tx.running = (state == ST_GEN || state == ST_GEN_STOPPING);
  g_tx.playing = (state == ST_PLAY);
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
// Send one packet, blocking until it has left the pin. EN is raised and
// dropped around it. `invert` swaps the output polarity (A/B reversed).
static void send_spec(const TxPacketSpec &p, bool invert, uint64_t start_at_us) {
  TxRunBuf tx;
  tx.begin(txbuf[0], TXBUF_WORDS, hz);
  tx.add_ns(true, 4000);        // 4 us of mark once the driver is on
  tx_build_packet(tx, p);
  tx.add_ns(true, 4000);        // and after the last stop bit
  tx.finish();
  uint64_t len_ps = tx.elapsed_ps();

  while (time_us_64() + 4 < start_at_us) tight_loop_contents();
  pio_sm_set_enabled(pio, sm, false);
  if (invert) tx_polarity(true);
  capture_hold_mark(true);
  en(true);
  dma_play(txbuf[0], tx.n);
  uint64_t t0 = time_us_64();
  pio_sm_set_enabled(pio, sm, true);
  uint64_t timeout = t0 + len_ps / 1000000 + 2000;
  while (!tx_done() && time_us_64() < timeout) tight_loop_contents();
  en(false);
  if (invert) tx_polarity(false);
  busy_wait_us_32(2);               // receiver enable time
  capture_hold_mark(false);
  echo(p.slots, p.n, p.no_break, p.break_ns, p.mab_ns, t0 + 4, len_ps);
}

static void send_once(const uint8_t *slots, uint16_t n, bool no_break, uint64_t start_at_us) {
  TxPacketSpec p;
  p.no_break = no_break;
  p.break_ns = 176000;
  p.mab_ns = 12000;
  p.slots = slots;
  p.n = n;
  send_spec(p, false, start_at_us);
}

static uint64_t listen_until_us = 0;
uint64_t txe_listen_until_us() { return listen_until_us; }

bool txe_begin() {
  hz = g_shared.tick_hz;
  gen.begin(hz);
  p_mark_win_ticks = (uint64_t)hz * 700 / 1000000;   // 0.7 ms of mark fits one ADC conversion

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
  tx_polarity(false);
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

// ---- playback of recorded runs ----
//
// Run format from the PC: bit15 = level (1 = mark), bits 0-14 = ticks. A value
// with bits 0-14 = 0 is an escape: the next two entries (low, high) hold a
// 32-bit tick count for that level.
enum PlayState : uint8_t { PS_IDLE = 0, PS_BUFFERING, PS_PLAYING, PS_PAUSED, PS_REFUSED };
static uint8_t pstate = PS_IDLE;
static bool p_finishing = false;   // play what's buffered, then stop
static bool p_underrun = false;    // ran dry; holding mark
static int p_sending = 0;
static bool p_next_ready = false;
static uint32_t p_next_len = 0;
static uint64_t p_base_us = 0;     // uptime when the run at p_ticks = 0 started playing
static uint64_t p_ticks = 0;       // ticks converted since p_base_us
static uint64_t p_streak_from = 0; // start (ticks) of the current run of marks
static bool p_streak = false;
static int p_win = 0;
static uint64_t p_chunk_ticks[2];  // length of each converted buffer

static uint32_t mark_word(uint32_t ticks) { return 1u | ((ticks - 3) << 1); }

static void play_reset_pio_mark() {
  // Abort whatever is queued and put the line at mark.
  dma_channel_abort(dma_ch);
  pio_sm_set_enabled(pio, sm, false);
  pio_sm_clear_fifos(pio, sm);
  pio_sm_restart(pio, sm);
  pio_sm_exec(pio, sm, pio_encode_mov_not(pio_pins, pio_null));
  pio_sm_exec(pio, sm, pio_encode_jmp(offset));
  pio_sm_set_enabled(pio, sm, true);
}

static void play_window_end(uint64_t end_ticks) {
  // A mark lasted from p_streak_from to end_ticks: tell the line monitor.
  if (end_ticks - p_streak_from < p_mark_win_ticks) return;
  uint64_t from = p_base_us + p_streak_from * 1000000ull / hz + 30;
  uint64_t until = p_base_us + end_ticks * 1000000ull / hz;
  set_window(2 + p_win, from, until);
  p_win = (p_win + 1) % (TX_WIN_N - 2);
}

static uint32_t play_convert_raw(uint32_t *out, uint32_t max_words);

// Convert runs from the FIFO into TX words (one buffer). Returns words.
static uint32_t play_convert(uint32_t *out, uint32_t max_words) {
  uint64_t ticks0 = p_ticks;
  uint32_t n = play_convert_raw(out, max_words);
  p_chunk_ticks[out == txbuf[0] ? 0 : 1] = p_ticks - ticks0;
  return n;
}

static uint32_t play_convert_raw(uint32_t *out, uint32_t max_words) {
  uint32_t rd = g_play.rd, wr = g_play.wr;
  __dmb();
  uint32_t n = 0, runs = 0;
  uint32_t ticks_taken = 0;
  while (rd != wr && n < max_words && runs < 2048) {
    uint16_t e[3];
    uint32_t avail = wr - rd;
    for (uint32_t k = 0; k < 3 && k < avail; k++) e[k] = g_play.fifo[(rd + k) & (PLAY_FIFO_N - 1)];
    bool high;
    uint32_t t32;
    int used = run16_decode(e, avail, high, t32);
    if (!used) break;                       // rest of an escape hasn't arrived yet
    if (t32 == 0) { rd += used; continue; }
    uint64_t t = t32;
    if (t < TX_MIN_TICKS) t = TX_MIN_TICKS;
    // marks are tracked as streaks (the PC splits long ones)
    if (high && !p_streak) { p_streak = true; p_streak_from = p_ticks; }
    if (!high && p_streak) { p_streak = false; play_window_end(p_ticks); }
    while (t && n < max_words) {
      uint64_t part = t > 0x7FFFFFFFull ? 0x7FFFFFFFull : t;
      if (t - part != 0 && t - part < TX_MIN_TICKS) part -= TX_MIN_TICKS;
      out[n++] = (high ? 1u : 0u) | ((uint32_t)(part - 3) << 1);
      p_ticks += part;
      ticks_taken += (uint32_t)(part > 0x40000000ull ? 0x40000000ull : part);
      t -= part;
    }
    rd += used;
    runs++;
  }
  g_play.runs_played = g_play.runs_played + runs;
  g_play.out_ticks_lo = g_play.out_ticks_lo + ticks_taken;
  __dmb();
  g_play.rd = rd;
  return n;
}

static uint32_t play_buffered_ms() {
  uint32_t t = g_play.in_ticks_lo - g_play.out_ticks_lo;
  return (uint32_t)((uint64_t)t * 1000 / hz);
}

static void play_stop(uint8_t final_state) {
  play_reset_pio_mark();
  g_play.rd = g_play.wr;           // flush
  g_play.out_ticks_lo = g_play.in_ticks_lo;
  for (int i = 2; i < TX_WIN_N; i++) set_window(i, 0, 0);
  en(false);
  pstate = final_state;
  g_play.state = pstate;
  state = ST_IDLE;
  publish();
}

static void play_begin_output() {
  // First chunk: the SM sits at mark, so output starts as soon as DMA runs.
  p_base_us = time_us_64();
  p_ticks = 0;
  p_streak = true;          // the line has been at mark until now
  p_streak_from = 0;
  uint32_t n = play_convert(txbuf[0], TXBUF_WORDS);
  if (!n) { p_underrun = true; return; }
  dma_play(txbuf[0], n);
  p_sending = 0;
  p_next_len = play_convert(txbuf[1], TXBUF_WORDS);
  p_next_ready = p_next_len > 0;
  p_underrun = false;
}

static void play_resume() {
  // After a pause: play the buffer that was converted but not sent, with the
  // clock restarted so line-monitor windows stay right.
  for (int i = 2; i < TX_WIN_N; i++) set_window(i, 0, 0);
  if (!p_next_ready) { play_begin_output(); return; }
  int nxt = 1 - p_sending;
  p_base_us = time_us_64();
  p_ticks = p_chunk_ticks[nxt];
  p_streak = false;
  dma_play(txbuf[nxt], p_next_len);
  p_sending = nxt;
  p_next_ready = false;
  p_underrun = false;
}

static void play_poll() {
  if (g_play.cmd_pending) {
    uint8_t cmd = g_play.cmd;
    bool force = g_play.flags & 0x80;
    switch (cmd) {
      case 0:   // stop and flush
        if (state == ST_PLAY) play_stop(PS_IDLE);
        else { g_play.rd = g_play.wr; g_play.out_ticks_lo = g_play.in_ticks_lo; pstate = PS_IDLE; if (state == ST_IDLE) en(false); }
        break;
      case 1:   // start (or resume from pause)
        if (state == ST_PLAY && pstate == PS_PAUSED) {
          pstate = PS_PLAYING;
          play_resume();
        } else if (state == ST_IDLE) {
          if (resp.enabled()) {
            pstate = PS_REFUSED;   // the fake RDM device is on (core 0 logs why)
          } else if (!force && g_shared.edge_seen && millis() - g_shared.last_edge_ms < 1500) {
            pstate = PS_REFUSED;
          } else {
            state = ST_PLAY;
            pstate = PS_BUFFERING;
            p_finishing = false;
            play_reset_pio_mark();
            en(true);
          }
        }
        break;
      case 2:   // pause, holding mark
        if (state == ST_PLAY && pstate == PS_PLAYING) pstate = PS_PAUSED;
        break;
      case 3:   // finish: play what is buffered, then stop
        if (state == ST_PLAY) p_finishing = true;
        break;
    }
    g_play.state = pstate;
    publish();
    g_play.cmd_pending = false;
  }
  if (state != ST_PLAY) return;

  if (pstate == PS_BUFFERING) {
    uint32_t used = g_play.wr - g_play.rd;
    if (play_buffered_ms() >= g_play.prefill_ms || used > PLAY_FIFO_N * 7 / 8 || p_finishing) {
      pstate = PS_PLAYING;
      g_play.state = pstate;
      play_begin_output();
    }
    return;
  }
  if (dma_channel_is_busy(dma_ch)) return;
  if (pstate == PS_PAUSED) {
    if (!p_underrun && pio_sm_is_tx_fifo_empty(pio, sm)) {
      pio_sm_put(pio, sm, mark_word(600));   // end on mark
      p_underrun = true;                     // (not counted: a pause is wanted)
    }
    return;
  }
  // PS_PLAYING
  if (p_next_ready) {
    int nxt = 1 - p_sending;
    dma_play(txbuf[nxt], p_next_len);
    p_sending = nxt;
    p_next_len = play_convert(txbuf[1 - p_sending], TXBUF_WORDS);
    p_next_ready = p_next_len > 0;
    return;
  }
  if (g_play.wr != g_play.rd) {
    if (p_underrun) {   // data again after running dry: restart the clock
      p_underrun = false;
      p_base_us = time_us_64();
      p_ticks = 0;
      p_streak = false;
    }
    p_next_len = play_convert(txbuf[1 - p_sending], TXBUF_WORDS);
    p_next_ready = p_next_len > 0;
    if (p_next_ready) return;
  }
  if (p_finishing) {
    if (drained()) play_stop(PS_IDLE);
    return;
  }
  if (!p_underrun && pio_sm_is_tx_fifo_empty(pio, sm)) {
    pio_sm_put(pio, sm, mark_word(600));     // hold mark until more data comes
    p_underrun = true;
    g_play.underruns = g_play.underruns + 1;
  }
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
  // Too late to keep the reply delay (core 1 was held up): stay quiet
  // rather than talk over the controller's next packet.
  if (now > end_us + reply.delay_us + 500) return;
  // The 4 us lead-in mark counts towards the turnaround
  uint64_t start_at = end_us + reply.delay_us - 4;
  send_once(reply.data, reply.n, reply.no_break, start_at);
  publish();
}

static void start_generator() {
  uint32_t len;
  pio_sm_set_enabled(pio, sm, false);
  next_start_ps = (time_us_64() + 1000) * 1000000ull;  // start 1 ms from now (time to build)
  if (!gen_build(0, len)) { state = ST_IDLE; return; }
  en(true);
  dma_play(txbuf[0], len);
  uint64_t t_first = (next_start_ps - gen.last_total_ps) / 1000000ull;
  while (time_us_64() < t_first) tight_loop_contents();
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
    if (!why && run && state == ST_PLAY) why = 3;   // playback is using the line
    if (!why && run && state == ST_IDLE && resp.enabled()) why = 4;   // the fake RDM device needs the line to listen
    if (!why && run && state == ST_IDLE && !force && g_shared.edge_seen &&
        millis() - g_shared.last_edge_ms < 1500)
      why = 1;   // someone else is sending on this line
    g_tx.refused = why;
    if (!why) {
      gen.set_config(c);
      if (run && state == ST_IDLE) start_generator();
      else if (!run && state == ST_GEN) state = ST_GEN_STOPPING;
    }
    if (!run && state == ST_IDLE) en(false);   // a stop always leaves us listening
    publish();
    g_tx.cfg_pending = false;
  }
  if (g_tx.resp_pending) {
    RdmResponderConfig rc;
    memcpy(&rc, (const void *)&g_tx.resp, sizeof(rc));
    // One transceiver: the fake device can only listen and answer while
    // nothing else is transmitting.
    g_tx.resp_refused = rc.enable && state != ST_IDLE;
    if (g_tx.resp_refused) rc.enable = 0;
    resp.configure(rc);
    publish();
    g_tx.resp_pending = false;
  }
  if (g_tx.send_pending) {
    uint16_t n = g_tx.send_len;
    if (state != ST_IDLE) g_tx.send_result = 1;
    else if (n == 0 || n > sizeof(g_tx.send_buf)) g_tx.send_result = 2;
    else {
      static uint8_t buf[sizeof(g_tx.send_buf)];
      memcpy(buf, (const void *)g_tx.send_buf, n);
      if (!g_tx.send_raw) {
        send_once(buf, n, false, 0);
      } else {
        // SEND_FRAME: any serial format, for probing other protocols
        const SendFrameHdr &f = g_tx.frame;
        TxPacketSpec p;
        p.no_break = f.flags & SF_NO_BREAK;
        p.break_ns = f.break_ns;
        p.mab_ns = f.mab_ns;
        p.bit_ps = f.bit_ps ? f.bit_ps : 4000000;
        p.interslot_ns = (uint32_t)f.interslot_us * 1000u;
        p.stop_bits = (f.flags & SF_ONE_STOP) ? 1 : 2;
        p.data_bits = (f.flags & SF_SEVEN_BITS) ? 7 : 8;
        p.parity = (f.flags & SF_PARITY_EVEN) ? 1 : (f.flags & SF_PARITY_ODD) ? 2 : 0;
        p.slots = buf;
        p.n = n;
        send_spec(p, f.flags & SF_INVERT, 0);
        listen_until_us = time_us_64() + (uint64_t)f.listen_ms * 1000u;
      }
      g_tx.send_result = 0;
    }
    g_tx.send_pending = false;
  }

  play_poll();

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
  if (state == ST_GEN_STOPPING && drained()) {
    state = ST_IDLE;
    next_ready = false;
    for (int i = 0; i < TX_WIN_N; i++) set_window(i, 0, 0);
    if (gen.running()) start_generator();   // restarted while stopping
    else en(false);
    publish();
  }
  // Nothing is transmitting, so the driver must be off.
  if (state == ST_IDLE && gpio_get_out_level(PIN_DMX_EN)) en(false);
}
