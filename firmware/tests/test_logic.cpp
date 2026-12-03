// PC test of the logic probe's run decoding (logic_runs.h) and the u16 run
// format it is sent in (runcodec.h).
// Build: g++ -std=gnu++17 -O2 -Wall -Wextra -I../DMXAnalyser test_logic.cpp
#include <cstdio>
#include <cstdlib>
#include <vector>
#include <random>
#include "logic_runs.h"
#include "runcodec.h"

static int fails = 0;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c); fails++; } } while (0)

// Model of the PIO run timer: given a pin waveform as (level, clocks) runs
// starting when the state machine starts, return the words it pushes.
// Low run of n loops = 2n+4 clocks, high run = 2n+5 clocks, so a real run of
// L clocks gives n = (L-4)/2 or (L-5)/2 with the remainder carried over to the
// next run (the program samples every 2 clocks).
static std::vector<uint32_t> pio_words(const std::vector<std::pair<bool, uint64_t>> &wave) {
  std::vector<uint32_t> out;
  // Time the pin edges exactly, then walk the PIO loop
  std::vector<uint64_t> edges;   // times at which the level changes
  uint64_t t = 0;
  bool start_high = wave[0].first;
  for (auto &r : wave) { t += r.second; edges.push_back(t); }
  auto level_at = [&](uint64_t clk) {
    bool l = start_high;
    for (uint64_t e : edges) { if (clk >= e) l = !l; else break; }
    return l;
  };
  uint64_t clk = 0, run_start = 0;
  bool phase_high = false;   // program starts in the low-run loop
  uint64_t end = t;
  while (true) {
    // instruction "jmp pin" executes at clk+1 (after mov x) in each run
    uint64_t c = clk + 1;
    uint32_t n = 0;
    while (true) {
      if (c >= end) return out;
      bool l = level_at(c);
      if (l != phase_high) break;
      c += 2; n++;
    }
    uint64_t len = 2ull * n + (phase_high ? 5 : 4);
    out.push_back(phase_high ? ~n : n);
    run_start += len;
    clk = run_start;
    phase_high = !phase_high;
  }
}

static void check_wave(const std::vector<std::pair<bool, uint64_t>> &wave) {
  auto words = pio_words(wave);
  LogicRunState st;
  std::vector<std::pair<bool, uint32_t>> runs;
  for (uint32_t w : words) {
    bool h; uint32_t t;
    if (logic_runs_feed(st, w, h, t)) runs.push_back({h, t});
  }
  // Levels alternate and start with the waveform's first level
  CHECK(!runs.empty());
  if (runs.empty()) return;
  CHECK(runs[0].first == wave[0].first);
  for (size_t i = 1; i < runs.size(); i++) CHECK(runs[i].first != runs[i - 1].first);
  // Every edge is seen a few clocks late (the loop's detection delay), by the
  // same amount give or take the 2-clock sampling step: no drift, however
  // many runs.
  uint64_t real = 0, got = 0;
  for (size_t i = 0; i < runs.size(); i++) {
    real += wave[i].second;
    got += runs[i].second;
    long long d = (long long)got - (long long)real;
    if (d < 0 || d > 6) { printf("run %zu: real end %llu, decoded %llu\n", i, (unsigned long long)real, (unsigned long long)got); fails++; break; }
  }
  uint64_t total = 0;
  for (auto &r : runs) total += r.second;
  CHECK(st.ticks == total);
  // Round trip through the u16 format
  std::vector<uint16_t> e;
  for (auto &r : runs) { uint16_t o[3]; int k = run16_encode(r.first, r.second, o); e.insert(e.end(), o, o + k); }
  size_t i = 0, j = 0;
  while (i < e.size()) {
    bool h; uint32_t t;
    int k = run16_decode(&e[i], e.size() - i, h, t);
    CHECK(k > 0); if (!k) break;
    CHECK(h == runs[j].first && t == runs[j].second);
    i += k; j++;
  }
  CHECK(j == runs.size());
}

int main() {
  // Starts high: the PIO's first 4-clock low run is merged away
  check_wave({{true, 1000}, {false, 300}, {true, 77}, {false, 40000}, {true, 10}});
  // Starts low
  check_wave({{false, 1000}, {true, 300}, {false, 9}, {true, 12}, {false, 100}, {true, 10}});
  // UART-ish 9600 baud at 150 MHz with long idle, and a 2^20-clock run (escape in u16)
  check_wave({{true, 5000000}, {false, 15625}, {true, 15625 * 3}, {false, 15625}, {true, 1u << 20}, {false, 50}, {true, 10}});
  // Random fast square waves
  std::mt19937 rng(1);
  for (int k = 0; k < 50; k++) {
    std::vector<std::pair<bool, uint64_t>> w;
    bool l = rng() & 1;
    for (int i = 0; i < 200; i++) { w.push_back({l, 8 + rng() % 5000}); l = !l; }
    check_wave(w);
  }
  // First word is a genuine short low run when the pin starts low
  {
    LogicRunState st; bool h; uint32_t t;
    CHECK(!logic_runs_feed(st, 0, h, t));           // artefact: n=0 low first
    CHECK(logic_runs_feed(st, ~3u, h, t) && h && t == 2 * 3 + 5 + 4);
    CHECK(logic_runs_feed(st, 0, h, t) && !h && t == 4);   // later n=0 low runs are real
  }
  if (fails) { printf("%d failures\n", fails); return 1; }
  printf("logic probe tests passed\n");
  return 0;
}
