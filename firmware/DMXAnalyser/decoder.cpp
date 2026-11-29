#include "decoder.h"

void DmxDecoder::begin(uint32_t tick_hz, PacketSink sink, void *ctx) {
  hz_ = tick_hz;
  sink_ = sink;
  ctx_ = ctx;
  bit_ = (uint32_t)((tick_hz + 125000) / 250000);       // 4 us at 250 kbit/s
  for (int k = 0; k < 10; k++)                            // middle of each bit
    sample_[k] = (uint32_t)(((uint64_t)(2 * k + 1) * tick_hz) / 500000);
  byte_len_ = (uint32_t)(((uint64_t)11 * tick_hz) / 250000);
  break_min_ = (uint64_t)tick_hz * 44 / 1000000;          // longer than any byte's low time
  break_spec_ = (uint64_t)tick_hz * 88 / 1000000;
  mab_spec_ = (uint64_t)tick_hz * 8 / 1000000;
  glitch_ = (uint64_t)tick_hz / 1000000;                  // 1 us
  now_ = 0;
  reset();
}

void DmxDecoder::reset() {
  memset(&stats, 0, sizeof(stats));
  seq_ = 0;
  pkt_open_ = false;
  in_slot_ = false;
  mark_kind_ = MARK_NONE;
  mark_valid_ = false;
}

uint64_t DmxDecoder::ticks_to_ns(uint64_t t) const {
  return (t / hz_) * 1000000000ull + ((t % hz_) * 1000000000ull) / hz_;
}

uint32_t DmxDecoder::ns32(uint64_t ticks) const {
  uint64_t ns = ticks_to_ns(ticks);
  return ns > 0xFFFFFFFEull ? 0xFFFFFFFEu : (uint32_t)ns;
}

void DmxDecoder::feed(bool high, uint64_t len) {
  uint64_t t0 = now_;
  now_ += len;
  stats.runs++;

  if (len < glitch_) {
    stats.glitches++;
    if (pkt_open_) {
      if (pkt_.h.glitches != DMX_NONE16) pkt_.h.glitches++;
      pkt_.h.flags |= PF_GLITCH;
    }
  }

  if (!high) {
    if (len >= break_min_) {
      on_break(t0, len);
      return;
    }
    if (!in_slot_) {
      // A low pulse shorter than half a bit is not a start bit (a UART
      // ignores it too). It is already counted as a glitch.
      if (len < bit_ / 2) return;
      start_slot(t0);
    }
  }
  if (in_slot_) slot_run(high, t0, len);
  // A high run outside a slot is mark time. It is measured from mark_start_
  // when the next start bit or break arrives, so nothing to do here.
}

void DmxDecoder::on_break(uint64_t t0, uint64_t len) {
  if (in_slot_) {
    // The break began before the slot in progress had finished.
    in_slot_ = false;
    if (pkt_open_) {
      pkt_.h.flags |= PF_BREAK_IN_SLOT | PF_FRAMING_ERROR;
      if (pkt_.h.framing_errors != DMX_NONE16) pkt_.h.framing_errors++;
      if (pkt_.h.first_error_slot == DMX_NONE16) pkt_.h.first_error_slot = pkt_.h.slot_count;
      stats.framing_errors++;
    }
  }
  if (pkt_open_) {
    if (pkt_.h.slot_count == 0) pkt_.h.flags |= PF_NO_MAB;
    close_packet(0);
  }

  stats.breaks++;
  open_packet(t0, true);
  pkt_.h.break_ns = ns32(len);
  if (mark_valid_ && mark_kind_ == MARK_SLOT && t0 >= mark_start_)
    pkt_.h.mbb_ns = ns32(t0 - mark_start_);
  if (len < break_spec_) {
    pkt_.h.flags |= PF_SHORT_BREAK;
    stats.short_breaks++;
  }
  mark_kind_ = MARK_MAB;
  mark_valid_ = true;
  mark_start_ = t0 + len;
}

void DmxDecoder::open_packet(uint64_t t0, bool with_break) {
  memset(&pkt_.h, 0, sizeof(pkt_.h));
  pkt_.h.seq = seq_++;
  pkt_.h.t_start_ns = ticks_to_ns(t0);
  pkt_.h.mbb_ns = DMX_NONE32;
  pkt_.h.mab_ns = 0;
  pkt_.h.break_ns = 0;
  pkt_.h.gap_min_ns = DMX_NONE32;
  pkt_.h.gap_max_ns = DMX_NONE32;
  pkt_.h.first_error_slot = DMX_NONE16;
  if (!with_break) pkt_.h.flags |= PF_NO_BREAK;
  pkt_open_ = true;
  have_gap_ = false;
  bit_sum_ = 0;
  bit_count_ = 0;
  last_slot_end_ = t0;
  pkt_t0_ = t0;
}

void DmxDecoder::start_slot(uint64_t t0) {
  if (mark_kind_ == MARK_NONE || !pkt_open_) {
    // Bytes with no break in front: an RDM discovery reply, or data that
    // carries on after a packet was closed.
    open_packet(t0, false);
    stats.nobreak_packets++;
  } else if (mark_kind_ == MARK_MAB) {
    uint64_t mab = t0 - mark_start_;
    pkt_.h.mab_ns = ns32(mab);
    if (mab < mab_spec_) {
      pkt_.h.flags |= PF_SHORT_MAB;
      stats.short_mabs++;
    }
  } else {  // MARK_SLOT: time between the previous slot's 2nd stop bit and this start bit
    uint64_t gap = 0;
    if (t0 < mark_start_) pkt_.h.flags |= PF_STOP2_SHORT;
    else gap = t0 - mark_start_;
    if (!have_gap_) { gap_min_ = gap_max_ = gap; have_gap_ = true; }
    else {
      if (gap < gap_min_) gap_min_ = gap;
      if (gap > gap_max_) gap_max_ = gap;
    }
  }
  in_slot_ = true;
  slot_start_ = t0;
  sample_idx_ = 0;
  bits_ = 0;
}

void DmxDecoder::slot_run(bool high, uint64_t t0, uint64_t len) {
  uint64_t end_off = t0 + len - slot_start_;
  while (sample_idx_ < 10 && sample_[sample_idx_] < end_off) {
    if (high) bits_ |= (uint16_t)(1u << sample_idx_);
    sample_idx_++;
  }
  if (sample_idx_ < 10) {
    // The run ended inside the slot, so its length is a whole number of bits.
    uint32_t n = (uint32_t)((len + bit_ / 2) / bit_);
    if (n >= 1 && n <= 9) {
      bit_sum_ += len;
      bit_count_ += n;
    }
    return;
  }
  // All samples taken: start, 8 data bits, first stop bit.
  bool stop_ok = (bits_ >> 9) & 1;
  finish_slot(stop_ok);
  mark_kind_ = MARK_SLOT;
  mark_valid_ = true;
  // The slot ends after the 2nd stop bit. If the stop bit was low (framing
  // error) resynchronise at the end of this low run.
  mark_start_ = stop_ok ? slot_start_ + byte_len_ : t0 + len;
  last_slot_end_ = mark_start_;

  // An RDM packet is complete once its message length plus 2 checksum bytes
  // have arrived. Close it now so a reply without a break is kept separate.
  if (pkt_open_ && pkt_.h.slot_count >= 3 && pkt_.slots[0] == 0xCC && pkt_.slots[1] == 0x01) {
    uint16_t msg_len = pkt_.slots[2];
    if (msg_len >= 24 && pkt_.h.slot_count == msg_len + 2u) {
      close_packet(PF_END_RDM_LEN);
      mark_kind_ = MARK_NONE;
    }
  }
}

void DmxDecoder::finish_slot(bool stop_ok) {
  in_slot_ = false;
  if (!pkt_open_) return;
  uint8_t data = (uint8_t)((bits_ >> 1) & 0xFF);
  uint16_t idx = pkt_.h.slot_count;
  if (idx < DMX_MAX_SLOTS) pkt_.slots[idx] = data;
  else pkt_.h.flags |= PF_TRUNCATED;
  if (pkt_.h.slot_count != DMX_NONE16) pkt_.h.slot_count++;
  if (!stop_ok) {
    pkt_.h.flags |= PF_FRAMING_ERROR;
    if (pkt_.h.framing_errors != DMX_NONE16) pkt_.h.framing_errors++;
    if (pkt_.h.first_error_slot == DMX_NONE16) pkt_.h.first_error_slot = idx;
    stats.framing_errors++;
  }
}

void DmxDecoder::flush(bool line_high) {
  if (in_slot_) {
    // Fill the rest of the samples with the level the line is sitting at.
    while (sample_idx_ < 10) {
      if (line_high) bits_ |= (uint16_t)(1u << sample_idx_);
      sample_idx_++;
    }
    bool stop_ok = (bits_ >> 9) & 1;
    finish_slot(stop_ok);
    mark_start_ = slot_start_ + byte_len_;
    last_slot_end_ = mark_start_;
    mark_kind_ = MARK_SLOT;
    mark_valid_ = true;
  }
  if (pkt_open_ && line_high) {
    close_packet(PF_END_IDLE);
    // Any later bytes without a break start a new packet. mark_start_ stays
    // valid so the next break still gets its MBB.
    mark_kind_ = MARK_NONE;
  }
}

void DmxDecoder::close_packet(uint16_t end_flag) {
  if (!pkt_open_) return;
  pkt_open_ = false;
  PacketHeader &h = pkt_.h;
  h.flags |= end_flag;
  h.stored_slots = h.slot_count < DMX_MAX_SLOTS ? h.slot_count : DMX_MAX_SLOTS;
  if (h.slot_count) h.length_ns = ns32(last_slot_end_ - pkt_t0_);
  if (have_gap_) {
    h.gap_min_ns = ns32(gap_min_);
    h.gap_max_ns = ns32(gap_max_);
  }
  if (bit_count_) {
    // picoseconds per bit = (ticks / bits) * 1e12 / hz
    h.bit_ps = (uint32_t)((bit_sum_ * 1000000ull / bit_count_) * 1000000ull / hz_);
  }
  if (h.stored_slots >= 3 && pkt_.slots[0] == 0xCC && pkt_.slots[1] == 0x01) {
    uint16_t msg_len = pkt_.slots[2];
    stats.rdm_packets++;
    if (msg_len >= 24 && h.slot_count >= msg_len + 2u && msg_len + 2u <= DMX_MAX_SLOTS) {
      uint16_t sum = 0;
      for (uint16_t i = 0; i < msg_len; i++) sum += pkt_.slots[i];
      uint16_t cs = (uint16_t)(pkt_.slots[msg_len] << 8 | pkt_.slots[msg_len + 1]);
      if (sum == cs) h.flags |= PF_RDM_CS_OK;
      else { h.flags |= PF_RDM_CS_BAD; stats.rdm_checksum_errors++; }
    } else {
      h.flags |= PF_RDM_CS_BAD;
      stats.rdm_checksum_errors++;
    }
  }
  stats.packets++;
  if (sink_) sink_(pkt_, ctx_);
}
