// Two-channel logic probe. See logic.h.
//
// Both channels run the run-timer program from capture.cpp on two state
// machines of the same PIO, started in the same clock cycle, so their runs
// line up to the tick (13.3 ns at 150 MHz). Each state machine has its own
// DMA channel writing into a 16 KB ring (4096 runs), and core 1 turns the
// words into runs here. The probe works alongside the DMX capture.
#include <Arduino.h>
#include <hardware/pio.h>
#include <hardware/pio_instructions.h>
#include <hardware/dma.h>
#include <hardware/clocks.h>
#include <hardware/gpio.h>
#include "config.h"
#include "capture.h"
#include "shared.h"
#include "logic.h"
#include "logic_runs.h"

#define LRING_BITS  14                          // 16 KB per channel
#define LRING_WORDS (1u << (LRING_BITS - 2))
static uint32_t ring0[LRING_WORDS] __attribute__((aligned(1 << LRING_BITS)));
static uint32_t ring1[LRING_WORDS] __attribute__((aligned(1 << LRING_BITS)));

static const uint8_t pins[2] = {PIN_LOGIC_CH1, PIN_LOGIC_CH2};

struct Chan {
  uint32_t *ring;
  int sm = -1;
  int dma = -1;
  uint32_t rd = 0;
  LogicRunState st;
  LogicBlock *blk = nullptr;
  uint32_t blk_ms = 0;
  uint32_t last_sent_ms = 0;
  uint32_t pending_drop = 0;
  bool last_high = false;       // level of the last finished run
  bool any = false;             // any run since the channel started
};
static Chan ch[2];

static uint16_t prog_instr[RUN_TIMER_LEN];
static pio_program_t prog;
static PIO pio = nullptr;
static uint offset = 0;
static uint32_t hz = 150000000;
static uint64_t t0_ticks = 0;     // uptime in ticks when the channels started
static uint8_t running = 0;

static uint64_t ticks_to_ns(uint64_t t) {
  return t / hz * 1000000000ull + (t % hz) * 1000000000ull / hz;
}

static uint64_t now_ticks() { return time_us_64() * hz / 1000000u; }

static uint32_t dma_index(const Chan &c) {
  return ((dma_hw->ch[c.dma].write_addr - (uint32_t)(uintptr_t)c.ring) >> 2) & (LRING_WORDS - 1);
}

static void note_drop(uint32_t n) { g_logicsh.dropped = g_logicsh.dropped + n; }

static void commit(Chan &c, int i) {
  if (!c.blk) return;
  c.blk->ch = i;
  c.blk->level = c.any ? !c.last_high : gpio_get(pins[i]);
  g_logic.commit();
  c.blk = nullptr;
  c.last_sent_ms = millis();
}

static void add_run(Chan &c, int i, bool high, uint32_t ticks, uint64_t start_ticks) {
  if (!c.blk) {
    c.blk = g_logic.write_slot();
    if (!c.blk) { c.pending_drop++; note_drop(1); return; }
    c.blk->t_ns = ticks_to_ns(t0_ticks + start_ticks);
    c.blk->dropped = c.pending_drop;
    c.blk->count = 0;
    c.pending_drop = 0;
    c.blk_ms = millis();
  }
  c.blk->runs[c.blk->count++] = (high ? 0x80000000u : 0) | ticks;
  if (c.blk->count >= LOGIC_BLOCK_RUNS) commit(c, i);
}

static void set_pulls(uint8_t pull) {
  for (uint8_t p : pins) gpio_set_pulls(p, pull == 2, pull == 1);
}

static void apply(uint8_t mask, uint8_t pull) {
  uint32_t sm_mask = 0;
  for (int i = 0; i < 2; i++) {
    pio_sm_set_enabled(pio, ch[i].sm, false);
    commit(ch[i], i);
  }
  set_pulls(pull);
  g_logicsh.pull = pull;
  delayMicroseconds(20);   // let the pins settle on the new pulls
  for (int i = 0; i < 2; i++) {
    Chan &c = ch[i];
    pio_sm_clear_fifos(pio, c.sm);
    pio_sm_restart(pio, c.sm);
    pio_sm_exec(pio, c.sm, pio_encode_jmp(offset));
    c.rd = dma_index(c);
    logic_runs_reset(c.st);
    c.pending_drop = 0;
    c.any = false;
    c.last_sent_ms = millis();
    if (mask & (1u << i)) sm_mask |= 1u << c.sm;
  }
  pio->fdebug = sm_mask << PIO_FDEBUG_RXSTALL_LSB;
  t0_ticks = now_ticks();
  if (sm_mask) pio_enable_sm_mask_in_sync(pio, sm_mask);
  running = mask;
  g_logicsh.mask = mask;
  if (mask) g_logicsh.dropped = 0;
}

bool logic_begin() {
  hz = clock_get_hz(clk_sys);
  g_logicsh.mask = 0;
  g_logicsh.pull = LOGIC_PULL_DEFAULT;
  for (int i = 0; i < 2; i++) {
    gpio_init(pins[i]);
    gpio_set_dir(pins[i], false);
  }
  set_pulls(LOGIC_PULL_DEFAULT);
  ch[0].ring = ring0;
  ch[1].ring = ring1;

  run_timer_program(prog_instr, prog);
  // Both state machines must be in one PIO so they can start together.
#if NUM_PIOS > 2
  PIO pios[3] = {pio2, pio1, pio0};
  const int npio = 3;
#else
  PIO pios[2] = {pio1, pio0};
  const int npio = 2;
#endif
  for (int k = 0; k < npio && !pio; k++) {
    if (!pio_can_add_program(pios[k], &prog)) continue;
    int a = pio_claim_unused_sm(pios[k], false);
    if (a < 0) continue;
    int b = pio_claim_unused_sm(pios[k], false);
    if (b < 0) { pio_sm_unclaim(pios[k], a); continue; }
    pio = pios[k];
    ch[0].sm = a;
    ch[1].sm = b;
    offset = pio_add_program(pio, &prog);
  }
  if (!pio) return false;

  for (int i = 0; i < 2; i++) {
    Chan &c = ch[i];
    pio_sm_config cfg = pio_get_default_sm_config();
    sm_config_set_wrap(&cfg, offset, offset + RUN_TIMER_LEN - 1);
    sm_config_set_jmp_pin(&cfg, pins[i]);
    sm_config_set_in_pins(&cfg, pins[i]);
    sm_config_set_in_shift(&cfg, false, false, 32);
    sm_config_set_fifo_join(&cfg, PIO_FIFO_JOIN_RX);
    sm_config_set_clkdiv(&cfg, 1.0f);
    pio_sm_set_consecutive_pindirs(pio, c.sm, pins[i], 1, false);
    pio_sm_init(pio, c.sm, offset, &cfg);   // stays disabled until SET_LOGIC

    c.dma = dma_claim_unused_channel(false);
    if (c.dma < 0) return false;
    dma_channel_config dc = dma_channel_get_default_config(c.dma);
    channel_config_set_transfer_data_size(&dc, DMA_SIZE_32);
    channel_config_set_read_increment(&dc, false);
    channel_config_set_write_increment(&dc, true);
    channel_config_set_ring(&dc, true, LRING_BITS);
    channel_config_set_dreq(&dc, pio_get_dreq(pio, c.sm, false));
    dma_channel_configure(c.dma, &dc, c.ring, &pio->rxf[c.sm], 1, false);
#if PICO_RP2350
    dma_hw->ch[c.dma].transfer_count = (0xFu << 28) | 1u;   // MODE = ENDLESS
#else
    dma_hw->ch[c.dma].transfer_count = 0xFFFFFFFFu;
#endif
    dma_channel_start(c.dma);
    c.rd = 0;
  }
  g_logicsh.ok = true;
  return true;
}

void logic_poll() {
  if (g_logicsh.req_pending) {
    if (pio) apply(g_logicsh.req_mask & 3, g_logicsh.req_pull <= 2 ? g_logicsh.req_pull : LOGIC_PULL_DEFAULT);
    g_logicsh.req_pending = false;
  }
  if (!running) return;

  uint32_t now = millis();
  for (int i = 0; i < 2; i++) {
    if (!(running & (1u << i))) continue;
    Chan &c = ch[i];
    uint32_t w = dma_index(c);
    uint32_t fill = (w - c.rd) & (LRING_WORDS - 1);
    if (fill > LRING_WORDS * 3 / 4) note_drop(1);
    uint32_t stall = 1u << (PIO_FDEBUG_RXSTALL_LSB + c.sm);
    if (pio->fdebug & stall) { pio->fdebug = stall; note_drop(1); }
    // At most a quarter ring per pass, so the DMX capture keeps its turn
    for (uint32_t k = 0; c.rd != w && k < LRING_WORDS / 4; k++) {
      uint32_t word = c.ring[c.rd];
      c.rd = (c.rd + 1) & (LRING_WORDS - 1);
      bool high;
      uint32_t ticks;
      uint64_t start = c.st.ticks;
      if (!logic_runs_feed(c.st, word, high, ticks)) continue;
      add_run(c, i, high, ticks, start);
      c.last_high = high;
      c.any = true;
    }
    if (c.blk && now - c.blk_ms > 20) commit(c, i);
    // Quiet channel: tell the PC every 100 ms how long it has held its level
    if (!c.blk && now - c.last_sent_ms >= 100) {
      LogicBlock *b = g_logic.write_slot();
      if (b) {
        b->t_ns = ticks_to_ns(now_ticks());
        b->dropped = c.pending_drop;
        b->count = 0;
        b->ch = i;
        b->level = gpio_get(pins[i]);
        c.pending_drop = 0;
        g_logic.commit();
      }
      c.last_sent_ms = now;
    }
  }
}
