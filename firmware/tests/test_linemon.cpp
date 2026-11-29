// Host simulation of the line monitor while transmitting: fake clock + fake ADS1015.
// Build: g++ -std=gnu++17 -O1 -Istubs -I../DMXAnalyser test_linemon.cpp ../DMXAnalyser/linemon.cpp
#include <Arduino.h>
#include <Wire.h>
#include "linemon.h"
#include "shared.h"
#include <cstdio>
#include <cmath>
static uint64_t now_us = 1000000;
uint32_t millis() { return now_us / 1000; }
uint32_t micros() { return (uint32_t)now_us; }
uint64_t time_us_64() { return now_us; }
void delay(uint32_t) {}
TxShared g_tx; Shared g_shared;
SpscQueue<Packet,16> g_packets; SpscQueue<EdgeBlock,24> g_edges;
TwoWire Wire;
// line model
static double mark_a = 2.6, mark_b = 0.6, data_a = 1.6, data_b = 1.6, v33 = 3.3;
static bool fight = false;
static const uint64_t PERIOD = 25000, PKT = 22760;
static bool in_mark(uint64_t t) { return (t % PERIOD) >= PKT; }
static uint8_t reg; static uint16_t cfg; static uint64_t conv_at; static int wbytes; static uint8_t wb[3];
static int rd_i; static int16_t rd_v;
void TwoWire::setSDA(int){} void TwoWire::setSCL(int){} void TwoWire::setClock(int){} void TwoWire::begin(){}
void TwoWire::beginTransmission(uint8_t){ wbytes = 0; }
size_t TwoWire::write(uint8_t b){ if (wbytes < 3) wb[wbytes] = b; wbytes++; return 1; }
uint8_t TwoWire::endTransmission(bool){ now_us += 90; reg = wb[0]; if (wbytes == 3 && reg == 1) { cfg = wb[1] << 8 | wb[2]; conv_at = now_us; } return 0; }
size_t TwoWire::requestFrom(uint8_t, size_t){ 
  // value at conversion time (average over 300 us approximated by the midpoint)
  uint64_t t = conv_at + 150; bool m = in_mark(conv_at) && in_mark(conv_at + 300);
  double a = m ? mark_a : data_a, b = m ? mark_b : data_b;
  if (fight && m && (t / 1000) % 2) { a = 1.0; b = 2.2; }
  int mux = (cfg >> 12) & 7; double v;
  if (mux == 0) v = (a - b) / 11; else if (mux == 4) v = a / 11 + v33 * 5 / 11; else if (mux == 5) v = b / 11 + v33 * 5 / 11; else v = v33;
  int pga = (cfg >> 9) & 7; double lsb = pga == 2 ? 0.001 : 0.002;
  rd_v = (int16_t)(lround(v / lsb) << 4); rd_i = 0; return 2; }
size_t TwoWire::requestFrom(uint8_t a, size_t n, bool){ return requestFrom(a, n); }
int TwoWire::read(){ return rd_i++ == 0 ? (uint8_t)(rd_v >> 8) : (uint8_t)(rd_v & 0xFF); }

static void set_windows() {
  uint64_t base = now_us - now_us % PERIOD;
  for (int i = 0; i < 2; i++) { g_tx.win_from_us[i] = base + i * PERIOD + PKT; g_tx.win_until_us[i] = base + (i + 1) * PERIOD; }
}
static TxLineReport run(int reports) {
  TxLineReport r{}; int got = 0; LineReport lr;
  while (got < reports) { set_windows(); linemon_poll(lr); if (linemon_tx_report(r)) got++; now_us += 7; }
  return r;
}
int main() {
  linemon_begin(); g_tx.running = 1;
  int fails = 0;
  auto show = [](const char *n, const TxLineReport &r) { printf("%-12s n_mark %2u A %5d B %5d d %5d/%5d/%5d any %u flags %02x\n", n, r.n_mark, r.a_mark, r.b_mark, r.d_mark_min, r.d_mark_avg, r.d_mark_max, r.n_any, r.flags); };
  TxLineReport r = run(3); show("normal", r);
  fails += !(r.n_mark >= 6 && r.flags == 0 && std::abs(r.d_mark_avg - 2000) < 60);
  mark_a = mark_b = 1.65; r = run(3); show("A-B short", r); fails += !(r.flags & TXL_AB_SHORT);
  mark_a = 2.3; mark_b = 1.3; r = run(3); show("heavy load", r); fails += !(r.flags & TXL_HEAVY_LOAD);
  mark_a = 0.2; mark_b = 0.0; r = run(3); show("A to GND", r); fails += !(r.flags & TXL_A_LOW);
  mark_a = 2.6; mark_b = 0.6; fight = true; r = run(3); show("contention", r); fails += !(r.flags & TXL_CONTENTION);
  fight = false; mark_a = 6.0; mark_b = 4.0; r = run(3); show("ground offset", r); fails += !(r.flags & TXL_CM_RANGE);
  printf(fails ? "FAILED %d\n" : "PASSED\n", fails); return fails;
}
