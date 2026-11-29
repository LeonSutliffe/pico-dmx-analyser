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

void linemon_begin();
// Runs the ADC state machine. Returns true and fills `out` when a report window ends.
bool linemon_poll(LineReport &out);
