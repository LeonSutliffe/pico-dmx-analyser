// DMX generator with fault injection. Portable: builds each packet as TX runs.
#pragma once
#include <stdint.h>
#include "txbuild.h"

#define GEN_MAX_SLOTS 601   // start code + up to 600 slots

// Layout shared with the PC (GEN_CONFIG, 44 bytes, "<BBHIIIIIBBIBBHHII")
struct __attribute__((packed)) GenConfig {
  uint8_t run;            // 0 stop, 1 continuous, 2 send `count` packets. bit7 FORCE
  uint8_t start_code;
  uint16_t n_slots;       // data slots after the start code, 0..600
  uint32_t break_ns;
  uint32_t mab_ns;
  uint32_t bit_ps;
  uint32_t interslot_ns;
  uint32_t period_ns;     // break to break; shorter than the packet = back to back
  uint8_t stop_bits;      // 2 normal, 1, or 0
  uint8_t reserved;
  uint32_t jitter_ns;     // random 0..jitter added to each period
  uint8_t fault;
  uint8_t reserved2;
  uint16_t fault_every;   // 1 = every packet, N = 1 in N, 0 = off
  uint16_t fault_slot;
  uint32_t fault_param;
  uint32_t count;         // packets for run = 2
};

enum GenFault : uint8_t {
  GF_NONE = 0, GF_FRAMING, GF_GLITCH, GF_DROP, GF_BREAK, GF_MAB, GF_SLOT_GAP,
  GF_BREAK_IN_DATA, GF_START_CODE, GF_SLOT_COUNT, GF_CORRUPT, GF_BIT_RATE,
  GF_COUNT
};

// Returns 0 if usable, else a reason (2 = bad config)
uint8_t gen_check_config(const GenConfig &c);

class DmxGenerator {
public:
  void begin(uint32_t tick_hz);
  void set_config(const GenConfig &c);   // takes effect from the next packet
  const GenConfig &config() const { return cfg_; }
  void set_levels(uint16_t offset, const uint8_t *v, uint16_t n);

  // Builds the next packet (plus its trailing mark) into tx, which must be
  // begun by the caller. Returns false when nothing is left to send.
  bool build_next(TxRunBuf &tx);
  bool running() const { return (cfg_.run & 0x7F) == 1 || ((cfg_.run & 0x7F) == 2 && sent_ < cfg_.count); }

  // Timing of the packet just built: mark (idle) window is [last_mark_from_ps, last_total_ps)
  // from the packet's start. Equal values = no idle mark (back-to-back or cut).
  uint64_t last_mark_from_ps = 0;
  uint64_t last_total_ps = 0;

  uint32_t packets_sent = 0;
  uint32_t faults_sent = 0;
  uint8_t levels[GEN_MAX_SLOTS] = {0};   // index = slot number (0 unused, start code comes from config)

private:
  uint32_t rnd();
  GenConfig cfg_{};
  uint32_t hz_ = 150000000;
  uint32_t seq_ = 0;
  uint32_t sent_ = 0;
  uint32_t rng_ = 0x12345678;
  uint8_t slots_[GEN_MAX_SLOTS];
};
