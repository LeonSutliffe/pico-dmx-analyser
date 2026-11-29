// u16 run format used by EDGES16 (device -> PC) and PLAY_RUNS (PC -> device):
//   bit15 = line level (1 = mark), bits 0-14 = length in ticks (1..32767).
//   bits 0-14 = 0 is an escape: the next two u16 (low, high) hold a 32-bit
//   tick count for that level.
// Header-only and portable (tested on a PC).
#pragma once
#include <stdint.h>

// Encode one run. Writes 1 or 3 entries, returns how many.
static inline int run16_encode(bool high, uint32_t ticks, uint16_t *out) {
  uint16_t lvl = high ? 0x8000 : 0;
  if (ticks == 0) ticks = 1;
  if (ticks <= 0x7FFF) { out[0] = lvl | (uint16_t)ticks; return 1; }
  out[0] = lvl;
  out[1] = (uint16_t)(ticks & 0xFFFF);
  out[2] = (uint16_t)(ticks >> 16);
  return 3;
}

// Decode one run from entries e[0..avail). Returns entries used, or 0 if an
// escape is incomplete. A decoded length of 0 means "skip".
static inline int run16_decode(const uint16_t *e, uint32_t avail, bool &high, uint32_t &ticks) {
  if (!avail) return 0;
  high = e[0] & 0x8000;
  ticks = e[0] & 0x7FFF;
  if (ticks) return 1;
  if (avail < 3) return 0;
  ticks = (uint32_t)e[1] | ((uint32_t)e[2] << 16);
  return 3;
}
