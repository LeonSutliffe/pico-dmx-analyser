// ADS1015 line monitor: voltages on A and B, A-B, and the 3V3 rail.
#pragma once
#include <stdint.h>

struct __attribute__((packed)) LineReport {
  uint64_t t_us;
  uint16_t n;
  uint8_t adc_ok;
  int16_t a_min, a_avg, a_max;
  int16_t b_min, b_avg, b_max;
  int16_t d_min, d_avg, d_max;
  int16_t v33;
};

// TX_LINE (0x21): line check while the analyser is transmitting.
// "mark" values come only from conversions made while the generator holds
// the line at mark (idle time between packets), so the driven level is known.
struct __attribute__((packed)) TxLineReport {
  uint64_t t_us;
  uint16_t n_mark;
  int16_t a_mark, b_mark;
  int16_t d_mark_min, d_mark_avg, d_mark_max;
  uint16_t n_any;
  int16_t d_any_min, d_any_max;
  int16_t v33;
  uint8_t flags;
};

enum : uint8_t {
  TXL_AB_SHORT   = 1 << 0,  // |A-B| at mark under 0.2 V
  TXL_A_LOW      = 1 << 1,  // A under 0.8 V at mark (A shorted to GND, or pulled down)
  TXL_B_HIGH     = 1 << 2,  // B over 2.5 V at mark (B shorted to A/supply, or pulled up)
  TXL_CONTENTION = 1 << 3,  // A-B at mark went negative or varied by over 0.6 V: another driver
  TXL_HEAVY_LOAD = 1 << 4,  // A-B at mark 0.2..1.5 V: too many terminations or a low-impedance load
  TXL_NO_LOAD    = 1 << 5,  // A-B at mark over 2.8 V: no termination at all
  TXL_CM_RANGE   = 1 << 6,  // (A+B)/2 at mark outside 0.7..2.6 V: ground offset or a driver on another supply
};

void linemon_begin();
// Fills `out` when a report window ends while the generator was running.
bool linemon_tx_report(TxLineReport &out);
// Runs the ADC state machine. Returns true and fills `out` when a report window ends.
bool linemon_poll(LineReport &out);
