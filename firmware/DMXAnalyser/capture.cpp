// PIO + DMA capture of the DMX receive line.
//
// A small PIO program times how long RX stays low, then how long it stays
// high, and so on, counting 2 system clocks per loop (13.3 ns at 150 MHz).
// Each finished run is pushed to the RX FIFO as one 32-bit word:
//   low run:  word = n          (bit 31 clear)
//   high run: word = ~n         (bit 31 set)
// where n is the loop count. Exact run length in clocks is 2n+4 for a low
// run and 2n+5 for a high run, so consecutive runs add up to real time with
// no gaps. DMA copies the words into a 32 KB ring buffer with no CPU work,
// and core 1 decodes them.
#include <Arduino.h>
#include <hardware/pio.h>
#include <hardware/pio_instructions.h>
#include <hardware/dma.h>
#include <hardware/clocks.h>
#include <hardware/gpio.h>
#include "config.h"
#include "capture.h"
#include "shared.h"
#include "txengine.h"

#define RING_BITS  15                         // 32 KB
#define RING_WORDS (1u << (RING_BITS - 2))    // 8192 runs, ~30 ms at the worst-case rate
static uint32_t ring[RING_WORDS] __attribute__((aligned(1 << RING_BITS)));

static uint16_t prog_instr[RUN_TIMER_LEN];
static pio_program_t prog;
static PIO pio;
static int sm = -1;
static int dma_ch = -1;
static uint32_t rd = 0;

static DmxDecoder decoder;
static uint32_t dropped_packets = 0;
static uint32_t overruns = 0;
static bool last_level_high = true;   // level of the last completed run
static bool flushed = true;
static uint32_t last_stats_ms = 0;
static uint64_t last_word_us = 0;
static bool in_fast_flush = false;
static uint64_t listen_flush_us = 132;  // 3 slot times
static uint64_t split_us = 0;

static EdgeBlock *edge_cur = nullptr;
static uint32_t edge_pending_drop = 0;
static uint32_t edge_block_ms = 0;

void run_timer_program(uint16_t *instr, pio_program_t &p) {
  // 0: mov x, ~null        ; low run: x = 0xFFFFFFFF
  // 1: jmp pin, 3          ; line went high -> low run over
  // 2: jmp x--, 1
  // 3: mov isr, ~x         ; push n (bit 31 clear)
  // 4: push block
  // 5: mov x, ~null        ; high run
  // 6: jmp pin, 8
  // 7: jmp 9               ; line went low -> high run over
  // 8: jmp x--, 6
  // 9: mov isr, x          ; push ~n (bit 31 set)
  // 10: push block         ; (wrap to 0)
  instr[0] = pio_encode_mov_not(pio_x, pio_null);
  instr[1] = pio_encode_jmp_pin(3);
  instr[2] = pio_encode_jmp_x_dec(1);
  instr[3] = pio_encode_mov_not(pio_isr, pio_x);
  instr[4] = pio_encode_push(false, true);
  instr[5] = pio_encode_mov_not(pio_x, pio_null);
  instr[6] = pio_encode_jmp_pin(8);
  instr[7] = pio_encode_jmp(9);
  instr[8] = pio_encode_jmp_x_dec(6);
  instr[9] = pio_encode_mov(pio_isr, pio_x);
  instr[10] = pio_encode_push(false, true);
  memset(&p, 0, sizeof(p));
  p.instructions = instr;
  p.length = RUN_TIMER_LEN;
  p.origin = -1;
}

static void build_program() { run_timer_program(prog_instr, prog); }

static void on_packet(const Packet &p, void *) {
  Packet *q = g_packets.write_slot();
  if (q) {
    memcpy(&q->h, &p.h, sizeof(p.h));
    memcpy(q->slots, p.slots, p.h.stored_slots);
    g_packets.commit();
  } else {
    dropped_packets++;
  }
  // Hand RDM requests to the fake responder. Normally the request is closed
  // by the fast flush below, but any edge after its last byte (the
  // controller switching its driver off, noise) completes the last slot
  // first, and the decoder then closes the packet on its RDM length.
  bool rdm = !(p.h.flags & (PF_NO_BREAK | PF_TX_OWN)) && p.h.stored_slots && p.slots[0] == 0xCC;
  if (rdm && txe_responder_listening()) {
    g_tx.rdm_seen = g_tx.rdm_seen + 1;
    if (!in_fast_flush && !(p.h.flags & PF_END_RDM_LEN)) g_tx.rdm_missed = g_tx.rdm_missed + 1;
  }
  if (in_fast_flush || (p.h.flags & PF_END_RDM_LEN)) txe_on_request(p, last_word_us);
}

// While the analyser drives the line the module's receiver is off and its
// RO pin floats. GP0's pull-up (inverted when BOARD_AB_SWAPPED) would then
// read as a ~1 ms break around every reply we send, so the capture input
// is held at mark for that time.
void capture_hold_mark(bool on) {
  if (on) {
    gpio_set_inover(PIN_DMX_RX, GPIO_OVERRIDE_HIGH);
  } else {
    bool inv = g_shared.invert;
    gpio_set_inover(PIN_DMX_RX, (inv != (BOARD_AB_SWAPPED != 0)) ? GPIO_OVERRIDE_INVERT : GPIO_OVERRIDE_NORMAL);
  }
}

static void edge_commit() {
  if (edge_cur) { g_edges.commit(); edge_cur = nullptr; }
}

static void edge_add(bool high, uint64_t t0, uint64_t ticks) {
  if (!edge_cur) {
    edge_cur = g_edges.write_slot();
    if (!edge_cur) { edge_pending_drop++; g_shared.edges_dropped = g_shared.edges_dropped + 1; return; }
    edge_cur->t_ns = decoder.ticks_to_ns(t0);
    edge_cur->dropped = edge_pending_drop;
    edge_cur->count = 0;
    edge_pending_drop = 0;
    edge_block_ms = millis();
  }
  uint32_t len = ticks > 0x7FFFFFFFull ? 0x7FFFFFFFu : (uint32_t)ticks;
  edge_cur->runs[edge_cur->count++] = (high ? 0x80000000u : 0) | len;
  if (edge_cur->count >= EDGE_BLOCK_RUNS) edge_commit();
}

static void publish_stats() {
  decoder.stats.dropped_packets = dropped_packets;
  decoder.stats.overruns = overruns;
  g_shared.stats_seq = g_shared.stats_seq + 1;   // odd: writing
  __dmb();
  memcpy((void *)&g_shared.stats, &decoder.stats, sizeof(DecoderStats));
  __dmb();
  g_shared.stats_seq = g_shared.stats_seq + 1;
}

bool capture_begin() {
  uint32_t hz = clock_get_hz(clk_sys);
  g_shared.tick_hz = hz;
  decoder.begin(hz, on_packet, nullptr);
  decoder.set_now_ticks((uint64_t)time_us_64() * hz / 1000000u);

  gpio_init(PIN_DMX_RX);
  gpio_set_dir(PIN_DMX_RX, false);
  gpio_pull_up(PIN_DMX_RX);     // idle as mark if the module is missing
  gpio_set_inover(PIN_DMX_RX, BOARD_AB_SWAPPED ? GPIO_OVERRIDE_INVERT : GPIO_OVERRIDE_NORMAL);

  build_program();
  PIO pios[2] = {pio0, pio1};
  uint offset = 0;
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
  sm_config_set_wrap(&c, offset, offset + RUN_TIMER_LEN - 1);
  sm_config_set_jmp_pin(&c, PIN_DMX_RX);
  sm_config_set_in_pins(&c, PIN_DMX_RX);
  sm_config_set_in_shift(&c, false, false, 32);
  sm_config_set_fifo_join(&c, PIO_FIFO_JOIN_RX);
  sm_config_set_clkdiv(&c, 1.0f);
  pio_sm_set_consecutive_pindirs(pio, sm, PIN_DMX_RX, 1, false);
  pio_sm_init(pio, sm, offset, &c);

  dma_ch = dma_claim_unused_channel(false);
  if (dma_ch < 0) return false;
  dma_channel_config dc = dma_channel_get_default_config(dma_ch);
  channel_config_set_transfer_data_size(&dc, DMA_SIZE_32);
  channel_config_set_read_increment(&dc, false);
  channel_config_set_write_increment(&dc, true);
  channel_config_set_ring(&dc, true, RING_BITS);
  channel_config_set_dreq(&dc, pio_get_dreq(pio, sm, false));
  dma_channel_configure(dma_ch, &dc, ring, &pio->rxf[sm], 1, false);
#if PICO_RP2350
  dma_hw->ch[dma_ch].transfer_count = (0xFu << 28) | 1u;   // MODE = ENDLESS
#else
  dma_hw->ch[dma_ch].transfer_count = 0xFFFFFFFFu;          // RP2040: ~4 billion runs
#endif
  dma_channel_start(dma_ch);
  rd = 0;

  pio->fdebug = 1u << (PIO_FDEBUG_RXSTALL_LSB + sm);
  pio_sm_set_enabled(pio, sm, true);
  g_shared.last_edge_ms = millis();
  g_shared.capture_ok = true;
  return true;
}

void capture_poll() {
  if (sm < 0) return;

  // Requests from core 0
  if (g_shared.req_invert != g_shared.invert) {
    bool inv = g_shared.req_invert;
    gpio_set_inover(PIN_DMX_RX, (inv != (BOARD_AB_SWAPPED != 0)) ? GPIO_OVERRIDE_INVERT : GPIO_OVERRIDE_NORMAL);
    g_shared.invert = inv;
    g_shared.req_reset_stats = true;  // old counters describe the other polarity
  }
  if (g_tx.fmt_pending) {
    DecoderFormat f;
    memcpy(&f, (const void *)&g_tx.fmt, sizeof(f));
    g_tx.fmt_ok = decoder.set_format(f);
    const DecoderFormat &a = decoder.format();
    uint64_t slot_us = (uint64_t)a.bit_ps * (1 + a.data_bits + (a.parity ? 1 : 0) + a.stop_bits) / 1000000;
    listen_flush_us = slot_us * 3 > 40 ? slot_us * 3 : 40;
    split_us = a.split_us;
    flushed = true;
    g_tx.fmt_pending = false;
  }
  if (g_shared.req_reset_stats) {
    g_shared.req_reset_stats = false;
    decoder.reset();
    dropped_packets = 0;
    overruns = 0;
    g_shared.edges_dropped = 0;
    flushed = true;
  }

  uint32_t w = ((dma_hw->ch[dma_ch].write_addr - (uint32_t)(uintptr_t)ring) >> 2) & (RING_WORDS - 1);
  uint32_t fill = (w - rd) & (RING_WORDS - 1);
  if (fill > RING_WORDS * 3 / 4) {
    overruns++;
    decoder.mark_overrun();
  }
  if (pio->fdebug & (1u << (PIO_FDEBUG_RXSTALL_LSB + sm))) {
    pio->fdebug = 1u << (PIO_FDEBUG_RXSTALL_LSB + sm);
    overruns++;
    decoder.mark_overrun();
  }

  bool edges = g_shared.edges_enabled;
  if (!edges && edge_cur) edge_commit();
  bool any = false;
  while (rd != w) {
    uint32_t word = ring[rd];
    rd = (rd + 1) & (RING_WORDS - 1);
    bool high = word >> 31;
    uint32_t n = high ? ~word : word;
    uint64_t ticks = 2ull * n + (high ? 5u : 4u);
    if (edges) edge_add(high, decoder.now_ticks(), ticks);
    decoder.feed(high, ticks);
    last_level_high = high;
    any = true;
  }

  g_shared.rx_level = !last_level_high;
  uint32_t now = millis();
  if (any) {
    last_word_us = time_us_64();
    g_shared.edge_seen = true;
    g_shared.last_edge_ms = now;
    flushed = false;
  } else if (!flushed && !last_level_high && decoder.packet_open() &&
             ((txe_responder_listening() && decoder.rdm_last_byte_started() &&
               time_us_64() - last_word_us > 40) ||
              (time_us_64() < txe_listen_until_us() && time_us_64() - last_word_us > listen_flush_us) ||
              (split_us && time_us_64() - last_word_us > split_us))) {
    // Finish the packet as soon as the line has been at mark for a short
    // while: the fake responder must answer an RDM request within 2 ms, and
    // replies to SEND_FRAME (or packets split on gaps) should show up promptly.
    in_fast_flush = true;
    decoder.flush(true);
    in_fast_flush = false;
    flushed = true;
  } else if (!flushed && now - g_shared.last_edge_ms > IDLE_FLUSH_MS) {
    // The line has sat at the opposite level of the last finished run.
    decoder.flush(!last_level_high);
    flushed = true;
  }
  if (edge_cur && now - edge_block_ms > 20) edge_commit();
  if (now - last_stats_ms >= 5) {
    last_stats_ms = now;
    publish_stats();
  }
}
