// Turns the run-timer PIO words of one logic probe channel into exact runs.
// Header-only and portable (tested on a PC, see tests/test_logic.cpp).
//
// The PIO program is the same one capture.cpp uses for the DMX line:
//   low run:  word = n  (bit 31 clear), length 2n+4 clocks
//   high run: word = ~n (bit 31 set),   length 2n+5 clocks
// It always starts by timing a low run. If the pin is already high when the
// state machine starts, that first low run is a 4-clock artefact (n = 0);
// its ticks are added to the following high run so the time base stays exact.
#pragma once
#include <stdint.h>

struct LogicRunState {
  bool first = true;        // next word is the first since the channel started
  uint32_t carry = 0;       // ticks to add to the next run
  uint64_t ticks = 0;       // total ticks of all runs returned so far
};

static inline void logic_runs_reset(LogicRunState &s) { s.first = true; s.carry = 0; s.ticks = 0; }

// Decode one PIO word. Returns false if the word produced no run (the start
// artefact), true with high/ticks set otherwise.
static inline bool logic_runs_feed(LogicRunState &s, uint32_t word, bool &high, uint32_t &ticks) {
  high = word >> 31;
  uint32_t n = high ? ~word : word;
  uint64_t t = 2ull * n + (high ? 5u : 4u) + s.carry;
  bool first = s.first;
  s.first = false;
  s.carry = 0;
  if (first && !high && n == 0) {
    s.carry = (uint32_t)t;
    return false;
  }
  ticks = t > 0x7FFFFFFFull ? 0x7FFFFFFFu : (uint32_t)t;
  s.ticks += t;
  return true;
}
