#include "generator.h"
#include <string.h>

uint8_t gen_check_config(const GenConfig &c) {
  uint8_t run = c.run & 0x7F;
  if (run > 2) return 2;
  if (c.n_slots > GEN_MAX_SLOTS - 1) return 2;
  if (c.bit_ps < 1000000 || c.bit_ps > 100000000) return 2;   // 1..100 us per bit
  if (c.stop_bits > 2) return 2;
  if (c.fault >= GF_COUNT) return 2;
  if (c.fault == GF_BIT_RATE && (c.fault_param < 1000000 || c.fault_param > 100000000)) return 2;
  return 0;
}

void DmxGenerator::begin(uint32_t tick_hz) {
  hz_ = tick_hz;
  memset(&cfg_, 0, sizeof(cfg_));
  cfg_.break_ns = 176000;
  cfg_.mab_ns = 12000;
  cfg_.bit_ps = 4000000;
  cfg_.n_slots = 512;
  cfg_.period_ns = 25000000;
  cfg_.stop_bits = 2;
}

void DmxGenerator::set_config(const GenConfig &c) {
  bool restart = (c.run & 0x7F) != (cfg_.run & 0x7F) || c.count != cfg_.count;
  cfg_ = c;
  if (restart) { sent_ = 0; seq_ = 0; }
}

void DmxGenerator::set_levels(uint16_t offset, const uint8_t *v, uint16_t n) {
  for (uint16_t i = 0; i < n; i++) {
    uint32_t idx = (uint32_t)offset + i;
    if (idx == 0) continue;               // start code comes from the config
    if (idx >= GEN_MAX_SLOTS) break;
    levels[idx] = v[i];
  }
}

uint32_t DmxGenerator::rnd() {
  rng_ ^= rng_ << 13;
  rng_ ^= rng_ >> 17;
  rng_ ^= rng_ << 5;
  return rng_;
}

bool DmxGenerator::build_next(TxRunBuf &tx) {
  if (!running()) return false;
  seq_++;
  sent_++;
  bool fault = cfg_.fault != GF_NONE && cfg_.fault_every && (seq_ % cfg_.fault_every) == 0;

  TxPacketSpec p;
  p.break_ns = cfg_.break_ns;
  p.mab_ns = cfg_.mab_ns;
  p.bit_ps = cfg_.bit_ps;
  p.interslot_ns = cfg_.interslot_ns;
  p.stop_bits = cfg_.stop_bits;
  uint16_t n = cfg_.n_slots + 1;
  if (fault && cfg_.fault == GF_SLOT_COUNT) {
    uint32_t want = cfg_.fault_param;
    n = (uint16_t)((want > GEN_MAX_SLOTS - 1 ? GEN_MAX_SLOTS - 1 : want) + 1);
  }
  memcpy(slots_, levels, n);
  slots_[0] = cfg_.start_code;
  p.slots = slots_;
  p.n = n;

  bool drop = false;
  if (fault) {
    switch (cfg_.fault) {
      case GF_FRAMING:       p.fe_slot = cfg_.fault_slot; break;
      case GF_GLITCH:
        p.glitch_slot = cfg_.fault_slot == 0xFFFF ? 0xFFFE : cfg_.fault_slot;
        p.glitch_ns = cfg_.fault_param;
        break;
      case GF_DROP:          drop = true; break;
      case GF_BREAK:         p.break_ns = cfg_.fault_param; break;
      case GF_MAB:           p.mab_ns = cfg_.fault_param; break;
      case GF_SLOT_GAP:      p.gap_slot = cfg_.fault_slot; p.gap_ns = cfg_.fault_param; break;
      case GF_BREAK_IN_DATA: p.cut_after = cfg_.fault_slot; break;
      case GF_START_CODE:    slots_[0] = (uint8_t)cfg_.fault_param; break;
      case GF_CORRUPT:
        if (cfg_.fault_slot < n) slots_[cfg_.fault_slot] ^= (uint8_t)cfg_.fault_param;
        break;
      case GF_BIT_RATE:      p.bit_ps = cfg_.fault_param; break;
      default: break;
    }
    faults_sent++;
  }

  // Packet length, measured without sending when the packet is dropped
  uint64_t len_ps;
  TxRunBuf scratch;
  TxRunBuf &out = drop ? scratch : tx;
  if (drop) scratch.begin(nullptr, 0, hz_);
  uint64_t start_ps = out.elapsed_ps();
  tx_build_packet(out, p);
  len_ps = out.elapsed_ps() - start_ps;

  bool cut = fault && cfg_.fault == GF_BREAK_IN_DATA && cfg_.fault_slot + 1u < n;
  uint64_t period_ps = (uint64_t)cfg_.period_ns * 1000ull;
  if (cfg_.jitter_ns) period_ps += (uint64_t)(rnd() % (cfg_.jitter_ns + 1)) * 1000ull;
  uint64_t tail_ps = (!cut && period_ps > len_ps) ? period_ps - len_ps : 0;

  if (drop) {
    tx.add_ps(true, len_ps + tail_ps);   // line stays at mark for the missing packet
    last_mark_from_ps = 0;
  } else {
    packets_sent++;
    tx.add_ps(true, tail_ps);
    last_mark_from_ps = len_ps;
  }
  last_total_ps = len_ps + tail_ps;
  return true;
}
