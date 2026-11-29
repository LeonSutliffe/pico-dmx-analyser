// Builds transmit waveforms as a list of level runs for the TX PIO program.
// No Pico dependencies, so it is tested on a PC by feeding the result back
// through the analyser's own decoder (see ../tests/).
//
// TX word format: bit 0 = line level, bits 1-31 = run length in clocks - 3.
#pragma once
#include <stdint.h>
#include <stddef.h>

#define TX_MIN_TICKS 4

struct TxRunBuf {
  uint32_t *buf = nullptr;
  uint32_t max = 0;
  uint32_t n = 0;
  bool overflow = false;

  void begin(uint32_t *b, uint32_t max_words, uint32_t tick_hz);
  void add_ps(bool high, uint64_t ps);       // append time at a level
  void add_ns(bool high, uint64_t ns) { add_ps(high, ns * 1000ull); }
  void finish();                             // write the last pending run
  uint64_t elapsed_ps() const { return t_ps_; }

  // Decode one TX word (for tests and loopback)
  static bool word_level(uint32_t w) { return w & 1; }
  static uint32_t word_ticks(uint32_t w) { return (w >> 1) + 3; }

private:
  void emit(bool high, uint64_t ticks);
  uint32_t hz_ = 150000000;
  uint32_t hz_10k_ = 15000;
  uint64_t t_ps_ = 0;        // time requested so far
  uint64_t ticks_done_ = 0;  // ticks handed to pending/emitted runs
  bool pend_high_ = true;
  uint64_t pend_ticks_ = 0;
};

// One packet (break, MAB, slots) with optional faults on single slots.
struct TxPacketSpec {
  bool no_break = false;
  uint32_t break_ns = 176000;
  uint32_t mab_ns = 12000;
  uint32_t bit_ps = 4000000;
  uint32_t interslot_ns = 0;
  uint8_t stop_bits = 2;
  uint8_t data_bits = 8;            // 5..8
  uint8_t parity = 0;               // 0 none, 1 even, 2 odd
  const uint8_t *slots = nullptr;   // slots[0] = start code
  uint16_t n = 0;
  // faults (0xFFFF = none)
  uint16_t fe_slot = 0xFFFF;        // stop bits low on this slot
  uint16_t gap_slot = 0xFFFF;       // this mark after the slot instead of interslot_ns
  uint32_t gap_ns = 0;
  uint16_t glitch_slot = 0xFFFF;    // low glitch in the mark after this slot; 0xFFFE = inside MAB
  uint32_t glitch_ns = 0;
  uint16_t cut_after = 0xFFFF;      // stop after this slot, mid-way into the next one
};

// Appends the packet. Ends on the last slot's mark (high), or low when cut.
void tx_build_packet(TxRunBuf &tx, const TxPacketSpec &p);
