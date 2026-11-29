#include "txbuild.h"

void TxRunBuf::begin(uint32_t *b, uint32_t max_words, uint32_t tick_hz) {
  buf = b;
  max = max_words;
  n = 0;
  overflow = false;
  hz_ = tick_hz;
  hz_10k_ = tick_hz / 10000;   // clocks are whole multiples of 10 kHz
  t_ps_ = 0;
  ticks_done_ = 0;
  pend_high_ = true;
  pend_ticks_ = 0;
}

void TxRunBuf::emit(bool high, uint64_t ticks) {
  if (ticks < TX_MIN_TICKS) ticks = TX_MIN_TICKS;
  while (ticks) {
    uint64_t t = ticks;
    if (t - 3 > 0x7FFFFFFFull) t = 0x7FFFFFFFull + 3;
    if (ticks - t != 0 && ticks - t < TX_MIN_TICKS) t -= TX_MIN_TICKS;  // keep the remainder legal
    if (n >= max) { overflow = true; return; }
    buf[n++] = (high ? 1u : 0u) | ((uint32_t)(t - 3) << 1);
    ticks -= t;
  }
}

void TxRunBuf::add_ps(bool high, uint64_t ps) {
  if (ps == 0) return;
  t_ps_ += ps;
  // target ticks = t_ps * hz / 1e12, without 128-bit maths
  uint64_t q = t_ps_ / 1000000000000ull, r = t_ps_ % 1000000000000ull;
  uint64_t target = q * hz_ + (r * hz_10k_) / 100000000ull;
  uint64_t ticks = target > ticks_done_ ? target - ticks_done_ : 0;
  ticks_done_ += ticks;
  if (ticks == 0) return;
  if (pend_ticks_ && pend_high_ != high) {
    emit(pend_high_, pend_ticks_);
    pend_ticks_ = 0;
  }
  pend_high_ = high;
  pend_ticks_ += ticks;
}

void TxRunBuf::finish() {
  if (pend_ticks_) emit(pend_high_, pend_ticks_);
  pend_ticks_ = 0;
}

static void mark_with_glitch(TxRunBuf &tx, uint64_t mark_ns, uint32_t glitch_ns) {
  // 1 us of mark, the low glitch, then the rest (mark stretched if too short)
  uint64_t need = (uint64_t)glitch_ns + 2000;
  if (mark_ns < need) mark_ns = need;
  tx.add_ns(true, 1000);
  tx.add_ns(false, glitch_ns);
  tx.add_ns(true, mark_ns - 1000 - glitch_ns);
}

void tx_build_packet(TxRunBuf &tx, const TxPacketSpec &p) {
  const uint64_t bit = p.bit_ps;
  if (!p.no_break) {
    tx.add_ns(false, p.break_ns);
    if (p.glitch_slot == 0xFFFE && p.glitch_ns) {
      uint64_t need = (uint64_t)p.glitch_ns + 2000;
      uint64_t mab = p.mab_ns < need ? need : p.mab_ns;
      uint64_t before = (mab - p.glitch_ns) / 2;
      tx.add_ns(true, before);
      tx.add_ns(false, p.glitch_ns);
      tx.add_ns(true, mab - before - p.glitch_ns);
    } else {
      tx.add_ns(true, p.mab_ns);
    }
  }
  for (uint16_t i = 0; i < p.n; i++) {
    uint8_t b = p.slots[i];
    tx.add_ps(false, bit);                                  // start bit
    for (int k = 0; k < p.data_bits; k++) tx.add_ps((b >> k) & 1, bit);
    if (p.parity) {
      uint8_t ones = (uint8_t)__builtin_popcount(b & ((1u << p.data_bits) - 1));
      bool par = p.parity == 1 ? (ones & 1) : !(ones & 1);   // makes the total even / odd
      tx.add_ps(par, bit);
    }
    bool stop_level = (i != p.fe_slot);
    for (int s = 0; s < p.stop_bits; s++) tx.add_ps(stop_level, bit);
    if (i == p.cut_after) {
      // Begin the next slot (start bit, 1, 0, 1) and stop there: the
      // following break then starts in the middle of a slot.
      tx.add_ns(true, p.interslot_ns);
      tx.add_ps(false, bit);
      tx.add_ps(true, bit);
      tx.add_ps(false, bit);
      tx.add_ps(true, bit);
      return;
    }
    bool last = (i + 1 == p.n);
    uint64_t mark = (i == p.gap_slot) ? p.gap_ns : (last ? 0 : p.interslot_ns);
    if (i == p.glitch_slot && p.glitch_ns) mark_with_glitch(tx, mark, p.glitch_ns);
    else tx.add_ns(true, mark);
  }
}
