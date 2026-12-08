// Loopback test: the generator's TX runs are fed into the analyser's decoder.
// Build: g++ -std=gnu++17 -O2 -I../DMXAnalyser test_generator.cpp ../DMXAnalyser/{decoder,txbuild,generator,rdm_responder}.cpp
#include "decoder.h"
#include "generator.h"
#include "rdm_responder.h"
#include "runcodec.h"
#include <cstdio>
#include <vector>
#include <cmath>

static const uint32_t HZ = 150000000;
static std::vector<Packet> got;
static void sink(const Packet &p, void *) { got.push_back(p); }
static int fails = 0;
#define CHECK(c, ...) do { if (!(c)) { fails++; printf("FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)
static bool near(double a, double b, double tol) { return std::fabs(a - b) <= tol; }

static uint32_t words[20000];

// Send `frames` packets from the generator through the decoder, then a clean break to close the last one.
static void run(DmxGenerator &g, int frames, DmxDecoder &d) {
  got.clear();
  for (int f = 0; f < frames; f++) {
    TxRunBuf tx;
    tx.begin(words, 20000, HZ);
    g.build_next(tx);
    tx.finish();
    CHECK(!tx.overflow, "overflow");
    for (uint32_t i = 0; i < tx.n; i++) d.feed(TxRunBuf::word_level(words[i]), TxRunBuf::word_ticks(words[i]));
  }
  d.feed(false, 176 * 150);  // closing break
  d.feed(true, 12 * 150);
  // Drop the empty packet left open by the previous run's closing break
  std::vector<Packet> keep;
  for (auto &p : got) if (!(p.h.flags & PF_NO_MAB)) keep.push_back(p);
  got.swap(keep);
}

static GenConfig base() {
  GenConfig c{};
  c.run = 1; c.start_code = 0; c.n_slots = 512; c.break_ns = 176000; c.mab_ns = 12000;
  c.bit_ps = 4000000; c.interslot_ns = 0; c.period_ns = 25000000; c.stop_bits = 2;
  return c;
}

int main() {
  DmxDecoder d; d.begin(HZ, sink, nullptr);
  DmxGenerator g; g.begin(HZ);
  for (int i = 1; i <= 600; i++) g.levels[i] = (uint8_t)(i * 3);
  d.feed(true, 150000);

  // Clean stream
  GenConfig c = base();
  g.set_config(c);
  run(g, 3, d);
  CHECK(got.size() == 3, "clean: %zu", got.size());
  for (size_t i = 0; i < got.size(); i++) {
    auto &p = got[i];
    CHECK(p.h.slot_count == 513 && p.h.flags == 0, "clean slots %u flags %04x", p.h.slot_count, p.h.flags);
    CHECK(near(p.h.break_ns, 176000, 10) && near(p.h.mab_ns, 12000, 10), "brk %u mab %u", p.h.break_ns, p.h.mab_ns);
    CHECK(p.slots[100] == 44, "data");
    if (i) CHECK(near((double)(p.h.t_start_ns - got[i - 1].h.t_start_ns), 25000000, 20), "period");
  }

  // Mark window reported for the line monitor: from the end of the last slot to the period end
  {
    GenConfig w = base(); g.set_config(GenConfig{}); g.set_config(w);
    TxRunBuf tx; tx.begin(words, 20000, HZ); g.build_next(tx);
    double pkt_us = 176 + 12 + 513 * 44;
    CHECK(near(g.last_mark_from_ps / 1e6, pkt_us, 0.01) && near(g.last_total_ps / 1e6, 25000, 0.01),
          "mark window %.3f..%.3f us", g.last_mark_from_ps / 1e6, g.last_total_ps / 1e6);
    w.period_ns = 1000000; g.set_config(w);  // shorter than the packet: back to back, no window
    tx.begin(words, 20000, HZ); g.build_next(tx);
    CHECK(g.last_mark_from_ps == g.last_total_ps, "back-to-back has no window");
  }

  struct Case { uint8_t fault; uint16_t slot; uint32_t param; const char *name; };
  Case cases[] = {
    {GF_FRAMING, 10, 0, "framing"}, {GF_GLITCH, 20, 300, "glitch"}, {GF_GLITCH, 0xFFFF, 300, "glitch in MAB"},
    {GF_DROP, 0, 0, "drop"}, {GF_BREAK, 0, 60000, "short break"}, {GF_MAB, 0, 4000, "short MAB"},
    {GF_SLOT_GAP, 5, 50000, "slot gap"}, {GF_BREAK_IN_DATA, 100, 0, "break in data"},
    {GF_START_CODE, 0, 0x17, "start code"}, {GF_SLOT_COUNT, 0, 24, "slot count"},
    {GF_CORRUPT, 7, 0xFF, "corrupt"}, {GF_BIT_RATE, 0, 4120000, "bit rate +3%"},
  };
  for (auto &k : cases) {
    c = base(); c.fault = k.fault; c.fault_every = 2; c.fault_slot = k.slot; c.fault_param = k.param;
    g.set_config(c);
    g.set_config(GenConfig{});  // restart sequence numbering
    g.set_config(c);
    run(g, 4, d);  // packets 2 and 4 carry the fault
    size_t expect = k.fault == GF_DROP ? 2 : 4;
    CHECK(got.size() == expect, "%s: %zu packets", k.name, got.size());
    if (got.size() != expect) continue;
    const Packet &ok = got[0];
    const Packet &bad = got[1];
    CHECK(ok.h.flags == 0 && ok.h.slot_count == 513, "%s: clean packet flags %04x", k.name, ok.h.flags);
    switch (k.fault) {
      case GF_FRAMING: CHECK((bad.h.flags & PF_FRAMING_ERROR) && bad.h.first_error_slot == 10, "%s %04x %u", k.name, bad.h.flags, bad.h.first_error_slot); break;
      case GF_GLITCH: CHECK((bad.h.flags & PF_GLITCH) && bad.h.slot_count == 513 && bad.h.framing_errors == 0, "%s %04x", k.name, bad.h.flags); break;
      case GF_DROP: CHECK(near((double)(got[1].h.t_start_ns - got[0].h.t_start_ns), 50000000, 50), "%s gap", k.name); break;
      case GF_BREAK: CHECK((bad.h.flags & PF_SHORT_BREAK) && near(bad.h.break_ns, 60000, 10), "%s %u", k.name, bad.h.break_ns); break;
      case GF_MAB: CHECK((bad.h.flags & PF_SHORT_MAB) && near(bad.h.mab_ns, 4000, 10), "%s %u", k.name, bad.h.mab_ns); break;
      case GF_SLOT_GAP: CHECK(near(bad.h.gap_max_ns, 50000, 20) && bad.h.gap_min_ns < 50, "%s %u %u", k.name, bad.h.gap_min_ns, bad.h.gap_max_ns); break;
      case GF_BREAK_IN_DATA: CHECK(bad.h.slot_count == 101 && (bad.h.flags & PF_BREAK_IN_SLOT), "%s %u %04x", k.name, bad.h.slot_count, bad.h.flags); break;
      case GF_START_CODE: CHECK(bad.slots[0] == 0x17, "%s", k.name); break;
      case GF_SLOT_COUNT: CHECK(bad.h.slot_count == 25, "%s %u", k.name, bad.h.slot_count); break;
      case GF_CORRUPT: CHECK(bad.slots[7] == (uint8_t)(21 ^ 0xFF) && got[2].slots[7] == 21, "%s", k.name); break;
      case GF_BIT_RATE: CHECK(near(bad.h.bit_ps, 4120000, 3000), "%s %u fe %u", k.name, bad.h.bit_ps, bad.h.framing_errors); break;
    }
  }

  // One stop bit everywhere, interslot gaps, overlong packet
  c = base(); c.stop_bits = 1; c.interslot_ns = 0; g.set_config(c); run(g, 1, d);
  CHECK(got.size() == 1 && (got[0].h.flags & PF_STOP2_SHORT), "1 stop bit flags %04x", got.size() ? got[0].h.flags : 0);
  c = base(); c.interslot_ns = 20000; c.n_slots = 600; g.set_config(c); run(g, 1, d);
  CHECK(got.size() == 1 && got[0].h.slot_count == 601 && (got[0].h.flags & PF_TRUNCATED) && near(got[0].h.gap_min_ns, 20000, 20), "overlong");
  c = base(); c.run = 2; c.count = 3; g.set_config(c);
  int built = 0; { TxRunBuf tx; while (true) { tx.begin(words, 20000, HZ); if (!g.build_next(tx)) break; built++; } }
  CHECK(built == 3, "count mode built %d", built);

  // RDM responder: GET DEVICE_INFO to our UID, then DUB
  RdmResponder r;
  RdmResponderConfig rc{}; rc.enable = 1; uint8_t uid[6] = {0x7A, 0x70, 0, 0, 0, 0x99}; memcpy(rc.uid, uid, 6);
  rc.start_address = 1; rc.footprint = 16; rc.delay_us = 300; strcpy(rc.label, "fake");
  r.configure(rc);
  auto mkreq = [&](const uint8_t *dest, uint8_t cc, uint16_t pid, std::vector<uint8_t> pd) {
    std::vector<uint8_t> q = {0xCC, 0x01, (uint8_t)(24 + pd.size())};
    q.insert(q.end(), dest, dest + 6);
    uint8_t src[6] = {0x12, 0x34, 0, 0, 0, 1}; q.insert(q.end(), src, src + 6);
    q.push_back(5); q.push_back(1); q.push_back(0); q.push_back(0); q.push_back(0);
    q.push_back(cc); q.push_back(pid >> 8); q.push_back(pid & 0xFF); q.push_back(pd.size());
    q.insert(q.end(), pd.begin(), pd.end());
    uint16_t s = 0; for (auto b : q) s += b; q.push_back(s >> 8); q.push_back(s & 0xFF);
    return q;
  };
  RdmReply out;
  auto q = mkreq(uid, 0x20, 0x0060, {});
  r.handle(q.data(), q.size(), out);
  CHECK(out.send && !out.no_break && out.n == 24 + 19 + 2 && out.data[20] == 0x21 && out.data[15] == 5, "device info reply n=%u", out.n);
  // Send the reply through TX + decoder and check the checksum flag
  {
    got.clear();
    TxRunBuf tx; tx.begin(words, 20000, HZ);
    TxPacketSpec p; p.slots = out.data; p.n = out.n; tx_build_packet(tx, p); tx.add_ns(true, 1000); tx.finish();
    for (uint32_t i = 0; i < tx.n; i++) d.feed(TxRunBuf::word_level(words[i]), TxRunBuf::word_ticks(words[i]));
    d.feed(false, 176 * 150);
    if (got.size() && (got[0].h.flags & PF_NO_MAB)) got.erase(got.begin());
    CHECK(got.size() == 1 && (got[0].h.flags & PF_RDM_CS_OK), "reply decodes with good checksum");
  }
  uint8_t all[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  q = mkreq(all, 0x10, 0x0001, {0, 0, 0, 0, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF});
  r.handle(q.data(), q.size(), out);
  CHECK(out.send && out.no_break && out.n == 24 && out.data[7] == 0xAA, "DUB reply");
  uint8_t dec[6]; for (int i = 0; i < 6; i++) dec[i] = out.data[8 + 2 * i] & out.data[9 + 2 * i];
  CHECK(memcmp(dec, uid, 6) == 0, "DUB UID decodes");
  q = mkreq(uid, 0x10, 0x0002, {}); r.handle(q.data(), q.size(), out);
  CHECK(out.send && r.muted, "mute");
  q = mkreq(all, 0x10, 0x0001, {0, 0, 0, 0, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF}); r.handle(q.data(), q.size(), out);
  CHECK(!out.send, "muted: no DUB reply");
  // Discovery through the decoder, the way capture.cpp feeds the responder.
  // A DUB request is full of 0xFF slots (broadcast destination, upper bound),
  // each one 10 bits at mark. With a 1 us inter-slot gap that is >40 us of
  // mark inside the request, which the old fast flush (any open 0xCC packet
  // after 40 us of mark) took as the end of the request: the request was cut
  // up and never answered.
  {
    r.configure(rc);   // fresh UID state
    RdmResponderConfig rc2 = rc; rc2.enable = 0; r.configure(rc2); r.configure(rc);   // unmute
    q = mkreq(all, 0x10, 0x0001, {0, 0, 0, 0, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF});
    for (int variant = 0; variant < 2; variant++) {
      got.clear();
      TxRunBuf tx; tx.begin(words, 20000, HZ);
      TxPacketSpec p; p.slots = q.data(); p.n = q.size(); p.break_ns = 184000; p.mab_ns = 49000;
      p.interslot_ns = variant == 0 ? 1000 : 0; p.bit_ps = variant == 0 ? 4000000 : 3999000;
      tx.add_ns(true, 1000000);
      tx_build_packet(tx, p);
      tx.add_ns(true, 1000000);   // the controller lets go: mark
      tx.finish();
      int old_cut = 0, new_cut = 0;
      for (uint32_t i = 0; i + 1 < tx.n; i++) {
        bool h = TxRunBuf::word_level(words[i]); uint32_t t = TxRunBuf::word_ticks(words[i]);
        if (h && t > 40u * 150u && d.packet_open()) {   // capture.cpp would see >40 us of mark here
          if (d.open_start_code() == 0xCC) old_cut++;
          if (d.rdm_last_byte_started()) new_cut++;
        }
        d.feed(h, t);
      }
      if (variant == 0) CHECK(old_cut > 0, "test should reproduce the early flush (%d)", old_cut);
      CHECK(new_cut == 0, "DUB request flushed early %d times (variant %d)", new_cut, variant);
      CHECK(d.rdm_last_byte_started(), "last byte of the DUB request has started (variant %d)", variant);
      d.flush(true);   // the fast flush, 40 us into the final mark
      CHECK(got.size() >= 1, "DUB request delivered");
      if (got.size()) {
        const Packet &pk = got.back();
        CHECK(pk.h.slot_count == q.size() && (pk.h.flags & PF_RDM_CS_OK), "DUB request whole: %u slots, flags %04x",
              pk.h.slot_count, pk.h.flags);
        r.handle(pk.slots, pk.h.stored_slots, out);
        CHECK(out.send && out.no_break && out.n == 24, "DUB answered (variant %d)", variant);
      }
    }
    // An edge right after the request (driver turn-off glitch) completes the
    // last slot before any flush: the decoder closes it on the RDM length,
    // and capture.cpp must still pass it on (PF_END_RDM_LEN).
    got.clear();
    TxRunBuf tx; tx.begin(words, 20000, HZ);
    TxPacketSpec p; p.slots = q.data(); p.n = q.size(); p.break_ns = 184000; p.mab_ns = 49000;
    tx.add_ns(true, 1000000);
    tx_build_packet(tx, p);
    tx.add_ns(true, 20000);
    tx.add_ns(false, 300);       // glitch
    tx.add_ns(true, 1000000);
    tx.finish();
    for (uint32_t i = 0; i + 1 < tx.n; i++) d.feed(TxRunBuf::word_level(words[i]), TxRunBuf::word_ticks(words[i]));
    d.flush(true);
    bool seen = false;
    for (auto &pk : got)
      if (pk.h.slot_count == q.size() && (pk.h.flags & PF_END_RDM_LEN) && (pk.h.flags & PF_RDM_CS_OK)) seen = true;
    CHECK(seen, "request closed on its RDM length after a trailing glitch");
  }
  rc.mode = RM_BAD_CHECKSUM; r.configure(rc);
  q = mkreq(uid, 0x20, 0x00F0, {}); r.handle(q.data(), q.size(), out);
  uint16_t s = 0; for (int i = 0; i < out.n - 2; i++) s += out.data[i];
  CHECK(out.send && s != (uint16_t)(out.data[out.n - 2] << 8 | out.data[out.n - 1]), "bad checksum mode");
  rc.mode = RM_NACK_ALL; r.configure(rc);
  q = mkreq(uid, 0x20, 0x00F0, {}); r.handle(q.data(), q.size(), out);
  CHECK(out.send && out.data[16] == 0x02, "nack all");

  // Record and play back: generator output with faults -> u16 runs (EDGES16 /
  // PLAY_RUNS format, long runs split by the PC) -> decoded -> TX words -> decoder.
  {
    GenConfig c2 = base(); c2.fault = GF_FRAMING; c2.fault_every = 2; c2.fault_slot = 33; c2.period_ns = 30000000;
    g.set_config(GenConfig{}); g.set_config(c2);
    std::vector<uint16_t> rec;
    for (int f = 0; f < 4; f++) {
      TxRunBuf tx; tx.begin(words, 20000, HZ); g.build_next(tx); tx.finish();
      for (uint32_t i = 0; i < tx.n; i++) {
        uint32_t t = TxRunBuf::word_ticks(words[i]); bool h = TxRunBuf::word_level(words[i]);
        uint16_t e[3];
        if (f == 1 && t > 100000) {  // the PC splitting a long mark, plus one escape
          while (t > 30000) { run16_encode(h, 30000, e); rec.push_back(e[0]); t -= 30000; }
        }
        int k = run16_encode(h, t, e); rec.insert(rec.end(), e, e + k);
      }
    }
    // device side: decode into TX words and play into the decoder
    got.clear();
    size_t i = 0; uint32_t tw[4];
    while (i < rec.size()) {
      bool h; uint32_t t; int u = run16_decode(&rec[i], rec.size() - i, h, t); if (!u) break; i += u;
      tw[0] = (h ? 1u : 0u) | ((t - 3) << 1);
      d.feed(TxRunBuf::word_level(tw[0]), TxRunBuf::word_ticks(tw[0]));
    }
    d.feed(false, 176 * 150); d.feed(true, 12 * 150);
    std::vector<Packet> keep; for (auto &p : got) if (!(p.h.flags & PF_NO_MAB)) keep.push_back(p); got.swap(keep);
    CHECK(got.size() == 4, "playback packets %zu", got.size());
    if (got.size() == 4) {
      CHECK(got[0].h.flags == 0 && (got[1].h.flags & PF_FRAMING_ERROR) && got[1].h.first_error_slot == 33, "playback keeps the fault");
      CHECK(near((double)(got[2].h.t_start_ns - got[1].h.t_start_ns), 30000000, 20), "playback keeps timing");
      CHECK(memcmp(got[2].slots + 1, g.levels + 1, 512) == 0, "data value %u vs %u", got[2].slots[200], g.levels[200]);
    }
  }

  // Protocol investigation: a 115200 8E1 frame (no break) with a parity error
  // on one byte, then a reply 500 us later; the decoder splits on the gap.
  {
    DecoderFormat f{}; f.bit_ps = 8680556; f.data_bits = 8; f.parity = 1; f.stop_bits = 1; f.split_us = 200;
    CHECK(d.set_format(f), "set 8E1");
    got.clear();
    uint8_t q[5] = {0x01, 0x03, 0x00, 0x10, 0xC5};
    uint8_t a[3] = {0x01, 0x83, 0x02};
    TxRunBuf tx; tx.begin(words, 20000, HZ);
    tx.add_ns(true, 100000);
    TxPacketSpec p; p.no_break = true; p.bit_ps = f.bit_ps; p.stop_bits = 1; p.parity = 1; p.slots = q; p.n = 5;
    tx_build_packet(tx, p);
    tx.add_ns(true, 500000);
    p.slots = a; p.n = 3; p.parity = 2;  // wrong parity in the reply
    tx_build_packet(tx, p);
    tx.add_ns(true, 1000);
    tx.finish();
    for (uint32_t i = 0; i < tx.n; i++) d.feed(TxRunBuf::word_level(words[i]), TxRunBuf::word_ticks(words[i]));
    d.flush(true);
    CHECK(got.size() == 2, "8E1: %zu packets", got.size());
    if (got.size() == 2) {
      CHECK(got[0].h.slot_count == 5 && memcmp(got[0].slots, q, 5) == 0 && !(got[0].h.flags & (PF_PARITY_ERROR | PF_FRAMING_ERROR)), "request %04x", got[0].h.flags);
      CHECK(got[1].h.slot_count == 3 && memcmp(got[1].slots, a, 3) == 0 && (got[1].h.flags & PF_PARITY_ERROR), "reply %04x", got[1].h.flags);
      CHECK(near(got[0].h.bit_ps, 8680556, 20000), "bit %u", got[0].h.bit_ps);
      double gap = (got[1].h.t_start_ns - got[0].h.t_start_ns - got[0].h.length_ns) / 1000.0;
      CHECK(near(gap, 500, 1), "reply gap %.2f", gap);
    }
    // 7 data bits, odd parity, 2 stop bits at 9600
    DecoderFormat f7{}; f7.bit_ps = 104166667; f7.data_bits = 7; f7.parity = 2; f7.stop_bits = 2;
    CHECK(d.set_format(f7), "set 7O2");
    got.clear();
    uint8_t m[4] = {'H', 'i', 0x7F, 0x00};
    tx.begin(words, 20000, HZ); tx.add_ns(true, 5000000);
    TxPacketSpec p7; p7.no_break = true; p7.bit_ps = f7.bit_ps; p7.data_bits = 7; p7.parity = 2; p7.slots = m; p7.n = 4;
    tx_build_packet(tx, p7); tx.add_ns(true, 5000000); tx.finish();
    for (uint32_t i = 0; i < tx.n; i++) d.feed(TxRunBuf::word_level(words[i]), TxRunBuf::word_ticks(words[i]));
    d.flush(true);
    CHECK(got.size() == 1 && got[0].h.slot_count == 4 && memcmp(got[0].slots, m, 4) == 0 && got[0].h.flags == (PF_NO_BREAK | PF_END_IDLE), "7O2 %zu", got.size());
    // back to DMX
    CHECK(d.set_format(DecoderFormat{}), "back to DMX");
  }

  printf("%s (%d failures)\n", fails ? "FAILED" : "PASSED", fails);
  return fails ? 1 : 0;
}
