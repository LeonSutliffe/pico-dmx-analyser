// Host test for the DMX decoder: builds DMX/RDM waveforms as level runs and
// checks what the decoder reports.  Build: g++ -O2 -I../DMXAnalyser test_decoder.cpp ../DMXAnalyser/decoder.cpp
#include "decoder.h"
#include <cstdio>
#include <cstdlib>
#include <vector>
#include <cmath>

static const uint32_t HZ = 150000000;
static std::vector<Packet> got;
static void sink(const Packet &p, void *) { got.push_back(p); }

struct Wave {
  std::vector<std::pair<bool, double>> seg;  // level, microseconds
  double bit_us = 4.0;
  void add(bool lvl, double us) {
    if (us <= 0) return;
    if (!seg.empty() && seg.back().first == lvl) seg.back().second += us;
    else seg.push_back({lvl, us});
  }
  void brk(double brk_us, double mab_us) { add(false, brk_us); add(true, mab_us); }
  void byte(uint8_t b, double gap_us = 0, bool bad_stop = false, int stops = 2) {
    add(false, bit_us);
    for (int i = 0; i < 8; i++) add((b >> i) & 1, bit_us);
    add(!bad_stop, bit_us);
    if (stops > 1) add(true, bit_us * (stops - 1));
    add(true, gap_us);
  }
  void feed(DmxDecoder &d) {
    double carry = 0;
    for (auto &s : seg) {
      double t = s.second * (HZ / 1e6) + carry;
      uint64_t ticks = (uint64_t)t;
      carry = t - ticks;
      d.feed(s.first, ticks);
    }
    seg.clear();
  }
};

static int fails = 0;
#define CHECK(c, ...) do { if (!(c)) { fails++; printf("FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)
static bool near(double a, double b, double tol) { return std::fabs(a - b) <= tol; }

int main() {
  DmxDecoder d;
  d.begin(HZ, sink, nullptr);
  srand(1);

  // 1) Three full DMX packets, 513 slots, break 176 us, MAB 12 us, 10 us gaps.
  Wave w;
  w.add(true, 1000);
  std::vector<uint8_t> data(513);
  for (int f = 0; f < 3; f++) {
    w.brk(176, 12);
    data[0] = 0;
    for (int i = 1; i < 513; i++) data[i] = rand() & 0xFF;
    for (int i = 0; i < 513; i++) w.byte(data[i], i == 512 ? 0 : 10);
    w.add(true, 500);
  }
  w.brk(100, 20);  // next break closes packet 3
  w.feed(d);
  CHECK(got.size() == 3, "got %zu packets", got.size());
  for (auto &p : got) {
    CHECK(p.h.slot_count == 513 && p.h.stored_slots == 513, "slots %u", p.h.slot_count);
    CHECK(near(p.h.break_ns, 176000, 20), "break %u", p.h.break_ns);
    CHECK(near(p.h.mab_ns, 12000, 20), "mab %u", p.h.mab_ns);
    CHECK(near(p.h.gap_min_ns, 10000, 30) && near(p.h.gap_max_ns, 10000, 30), "gaps %u %u", p.h.gap_min_ns, p.h.gap_max_ns);
    CHECK(near(p.h.bit_ps, 4000000, 2000), "bit %u", p.h.bit_ps);
    CHECK(p.h.flags == 0, "flags %04x", p.h.flags);
    CHECK(p.h.framing_errors == 0, "fe %u", p.h.framing_errors);
  }
  CHECK(memcmp(got[2].slots, data.data(), 513) == 0, "data mismatch");
  CHECK(got[0].h.mbb_ns == DMX_NONE32, "mbb first %u", got[0].h.mbb_ns);
  CHECK(near(got[1].h.mbb_ns, 500000, 50), "mbb %u", got[1].h.mbb_ns);
  double len_expect = 176 + 12 + 513 * 44 + 512 * 10;
  CHECK(near(got[1].h.length_ns, len_expect * 1000, 100), "length %u vs %.0f", got[1].h.length_ns, len_expect * 1000);
  double period = (got[2].h.t_start_ns - got[1].h.t_start_ns) / 1000.0;
  CHECK(near(period, len_expect + 500, 0.1), "period %.3f", period);
  got.clear();

  // 2) Short break, short MAB, framing error at slot 3, glitch, 1 stop bit.
  w.brk(60, 4);
  w.byte(0x00, 0); w.byte(0x55, 0); w.byte(0xAA, 0, false, 1); w.byte(0x12, 0, true); w.byte(0x34, 2);
  w.add(false, 0.3); w.add(true, 20);  // glitch
  w.byte(0x56, 0);
  w.add(true, 300);
  w.brk(120, 12);
  w.feed(d);
  // got[0] is the empty packet left open by test 1's last break (no slots, flagged NO_MAB).
  CHECK(got.size() == 2 && (got[0].h.flags & PF_NO_MAB), "got %zu", got.size());
  if (got.size() == 2) {
    auto &p = got[1];
    CHECK(p.h.flags & PF_SHORT_BREAK, "short break flag");
    CHECK(p.h.flags & PF_SHORT_MAB, "short mab flag");
    CHECK(p.h.flags & PF_FRAMING_ERROR, "fe flag");
    CHECK(p.h.flags & PF_STOP2_SHORT, "stop2 flag");
    CHECK(p.h.flags & PF_GLITCH, "glitch flag");
    CHECK(p.h.first_error_slot == 3, "first err %u", p.h.first_error_slot);
    CHECK(p.h.slot_count == 6, "slots %u", p.h.slot_count);
    uint8_t exp[] = {0x00, 0x55, 0xAA, 0x12, 0x34, 0x56};
    CHECK(memcmp(p.slots, exp, 6) == 0, "data %02x %02x %02x %02x %02x %02x", p.slots[0], p.slots[1], p.slots[2], p.slots[3], p.slots[4], p.slots[5]);
  }
  got.clear();

  // 3) RDM request (closed at message length), then a discovery reply with no break.
  std::vector<uint8_t> rdm = {0xCC, 0x01, 24, 0xFF,0xFF,0xFF,0xFF,0xFF,0xFF, 0x12,0x34,0x56,0x78,0x9A,0xBC,
                              0x00, 0x01, 0x00, 0x00,0x00, 0x10, 0x00,0x01, 0x00};
  uint16_t sum = 0; for (auto b : rdm) sum += b;
  rdm.push_back(sum >> 8); rdm.push_back(sum & 0xFF);
  w.add(true, 200);
  for (size_t i = 0; i < rdm.size(); i++) w.byte(rdm[i], i + 1 < rdm.size() ? 2 : 0);
  w.add(true, 180);  // turnaround
  uint8_t dub[] = {0xFE,0xFE,0xFE,0xAA, 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16};
  for (auto b : dub) w.byte(b, 0);
  w.add(true, 3000);
  w.feed(d);
  d.flush(true);  // line idle
  // The RDM bytes follow test 2's last break, so they belong to that packet (long MAB).
  CHECK(got.size() == 2, "got %zu (expected RDM, DUB)", got.size());
  if (got.size() == 2) {
    auto &r = got[0];
    CHECK(r.h.slot_count == 26, "rdm slots %u", r.h.slot_count);
    CHECK(r.h.flags & PF_RDM_CS_OK, "rdm cs ok flags %04x", r.h.flags);
    CHECK(r.h.flags & PF_END_RDM_LEN, "rdm len end");
    auto &u = got[1];
    CHECK(u.h.flags & PF_NO_BREAK, "dub no break flags %04x", u.h.flags);
    CHECK(u.h.flags & PF_END_IDLE, "dub idle end");
    CHECK(u.h.slot_count == sizeof(dub), "dub slots %u", u.h.slot_count);
    CHECK(memcmp(u.slots, dub, sizeof(dub)) == 0, "dub data");
    double turnaround = (u.h.t_start_ns - r.h.t_start_ns) / 1000.0 - r.h.length_ns / 1000.0;
    CHECK(near(turnaround, 180, 0.5), "turnaround %.2f", turnaround);
  }
  got.clear();

  // 4) Fast bit rate (+2 %) still decodes, bit time measured.
  w.bit_us = 3.92;
  w.brk(100, 10);
  for (int i = 0; i < 100; i++) w.byte(i * 7, 0);
  w.add(true, 50);
  w.bit_us = 4.0;
  w.brk(100, 10);
  w.feed(d);
  CHECK(got.size() == 1, "got %zu", got.size());
  if (got.size()) {
    CHECK(got[0].h.framing_errors == 0, "fe %u", got[0].h.framing_errors);
    bool ok = true; for (int i = 0; i < 100; i++) ok &= got[0].slots[i] == (uint8_t)(i * 7);
    CHECK(ok, "data at +2%%");
    CHECK(near(got[0].h.bit_ps, 3920000, 3000), "bit %u", got[0].h.bit_ps);
  }

  // 5) Real-world timing: bit time 3.999 us, no inter-slot gap. The next start
  //    bit lands ~11 ns before the nominal end of the 2nd stop bit; that is
  //    not a cut-short stop bit.
  got.clear();
  w.bit_us = 3.999;
  w.brk(184, 49);
  for (int i = 0; i < 513; i++) w.byte(i ? (uint8_t)i : 0, 0);
  w.add(true, 40);
  w.bit_us = 4.0;
  w.brk(184, 49);
  w.feed(d);
  // got[0] is the empty packet left open by test 4's last break.
  CHECK(got.size() == 2 && got[1].h.slot_count == 513, "got %zu", got.size());
  if (got.size() == 2) {
    CHECK(!(got[1].h.flags & PF_STOP2_SHORT), "false stop2 at 3.999 us, flags %04x", got[1].h.flags);
    CHECK(got[1].h.framing_errors == 0, "fe %u", got[1].h.framing_errors);
    CHECK(got[1].h.gap_min_ns == 0 && got[1].h.gap_max_ns < 100, "gaps %u %u", got[1].h.gap_min_ns, got[1].h.gap_max_ns);
  }
  got.clear();

  // 6) Joining mid-packet (connect / Clear): the tail before the first break
  //    is dropped, the next full packet comes through; later no-break data is kept.
  {
    DmxDecoder d2;
    d2.begin(HZ, sink, nullptr);
    Wave v;
    v.add(true, 20);
    for (int i = 0; i < 10; i++) v.byte(0, 0);     // tail of a packet, no break seen yet
    v.add(true, 60);
    v.brk(184, 49);
    for (int i = 0; i < 20; i++) v.byte(0, 0);
    v.add(true, 60);
    v.brk(184, 49);
    v.feed(d2);
    CHECK(got.size() == 1, "join: got %zu", got.size());
    if (got.size()) CHECK(!(got[0].h.flags & PF_NO_BREAK) && got[0].h.slot_count == 20, "join: flags %04x n %u", got[0].h.flags, got[0].h.slot_count);
    got.clear();
    // A source that never sends breaks still shows up after the first packet.
    DmxDecoder d3;
    d3.begin(HZ, sink, nullptr);
    Wave u;
    u.add(true, 20);
    for (int k = 0; k < 3; k++) { for (int i = 0; i < 5; i++) u.byte(0, 0); u.add(true, 200); u.add(false, 60); u.add(true, 20); }
    u.feed(d3);
    d3.flush(true);
    CHECK(got.size() >= 2, "no-break source: got %zu", got.size());
    got.clear();
  }

  printf("%s (%d failures), decoder stats: runs %u packets %u breaks %u fe %u glitches %u rdm %u\n",
         fails ? "FAILED" : "PASSED", fails, d.stats.runs, d.stats.packets, d.stats.breaks,
         d.stats.framing_errors, d.stats.glitches, d.stats.rdm_packets);
  return fails ? 1 : 0;
}
