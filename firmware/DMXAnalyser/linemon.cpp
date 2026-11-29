// ADS1015 single-shot conversions at 3300 SPS, cycling through
//   A0-A1 differential (PGA +/-2.048 V, 1 mV steps = 11 mV of line)
//   A0 single-ended    (PGA +/-4.096 V, 2 mV steps = 22 mV of line)
//   A1 single-ended
// and A2 (the 3V3 rail) every 16th conversion. Never blocks for a conversion.
#include <Arduino.h>
#include <Wire.h>
#include "config.h"
#include "linemon.h"

enum Chan : uint8_t { CH_DIFF, CH_A, CH_B, CH_REF };

// Config register: OS=1, MUX, PGA, MODE=single, DR=3300 SPS, comparator off
static uint16_t cfg_for(Chan c) {
  uint16_t mux, pga;
  switch (c) {
    case CH_DIFF: mux = 0; pga = 2; break;  // AIN0-AIN1, +/-2.048 V
    case CH_A:    mux = 4; pga = 1; break;  // AIN0, +/-4.096 V
    case CH_B:    mux = 5; pga = 1; break;  // AIN1
    default:      mux = 6; pga = 1; break;  // AIN2 = 3V3
  }
  return (uint16_t)(0x8000 | (mux << 12) | (pga << 9) | 0x0100 | (7 << 5) | 0x0003);
}

static bool adc_ok = false;
static bool busy = false;
static Chan cur;
static uint32_t t_start_us;
static uint8_t step = 0;
static uint32_t last_probe_ms = 0;
static uint32_t window_start_ms = 0;
static int32_t v33_mv = 3300;

struct Acc {
  int32_t mn, mx;
  int64_t sum;
  uint32_t n;
  void reset() { mn = INT32_MAX; mx = INT32_MIN; sum = 0; n = 0; }
  void add(int32_t v) { if (v < mn) mn = v; if (v > mx) mx = v; sum += v; n++; }
  int16_t avg() const { return n ? (int16_t)(sum / (int64_t)n) : 0; }
  int16_t lo() const { return n ? (int16_t)mn : 0; }
  int16_t hi() const { return n ? (int16_t)mx : 0; }
};
static Acc acc_a, acc_b, acc_d;
static uint16_t conversions = 0;

static bool write_reg(uint8_t reg, uint16_t v) {
  Wire.beginTransmission(ADS1015_ADDR);
  Wire.write(reg);
  Wire.write(v >> 8);
  Wire.write(v & 0xFF);
  return Wire.endTransmission() == 0;
}

static bool read_reg(uint8_t reg, int16_t &v) {
  Wire.beginTransmission(ADS1015_ADDR);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom((uint8_t)ADS1015_ADDR, (size_t)2) != 2) return false;
  uint8_t hi = Wire.read(), lo = Wire.read();
  v = (int16_t)((hi << 8) | lo);
  return true;
}

static bool probe() {
  Wire.beginTransmission(ADS1015_ADDR);
  return Wire.endTransmission() == 0;
}

static void reset_window() {
  acc_a.reset(); acc_b.reset(); acc_d.reset();
  conversions = 0;
  window_start_ms = millis();
}

void linemon_begin() {
  Wire.setSDA(PIN_I2C_SDA);
  Wire.setSCL(PIN_I2C_SCL);
  Wire.setClock(400000);
  Wire.begin();
  adc_ok = probe();
  last_probe_ms = millis();
  reset_window();
}

static Chan next_chan() {
  step++;
  if ((step & 15) == 0) return CH_REF;
  switch (step % 3) { case 0: return CH_DIFF; case 1: return CH_A; default: return CH_B; }
}

static void handle_result(Chan c, int16_t raw) {
  int32_t code = raw >> 4;  // 12-bit signed result
  conversions++;
  switch (c) {
    case CH_DIFF: {
      int32_t adc_mv = code;                     // 1 mV per step at +/-2.048 V
      acc_d.add(adc_mv * DIV_LINE_GAIN);
      break;
    }
    case CH_A:
    case CH_B: {
      int32_t adc_mv = code * 2;                 // 2 mV per step at +/-4.096 V
      int32_t line = adc_mv * DIV_LINE_GAIN - v33_mv * DIV_REF_GAIN;
      (c == CH_A ? acc_a : acc_b).add(line);
      break;
    }
    case CH_REF:
      v33_mv = code * 2;
      break;
  }
}

bool linemon_poll(LineReport &out) {
  uint32_t now_ms = millis();
  if (!adc_ok) {
    if (now_ms - last_probe_ms > 2000) {
      last_probe_ms = now_ms;
      adc_ok = probe();
      if (adc_ok) { busy = false; reset_window(); }
    }
  } else if (!busy) {
    cur = next_chan();
    if (write_reg(0x01, cfg_for(cur))) {
      busy = true;
      t_start_us = micros();
    } else {
      adc_ok = false;
    }
  } else if (micros() - t_start_us >= 420) {   // 1/3300 s plus wake-up margin
    int16_t raw;
    if (read_reg(0x00, raw)) handle_result(cur, raw);
    else adc_ok = false;
    busy = false;
  }

  if (now_ms - window_start_ms < LINE_PERIOD_MS) return false;
  out.t_us = time_us_64();
  out.n = conversions;
  out.adc_ok = adc_ok ? 1 : 0;
  out.a_min = acc_a.lo(); out.a_avg = acc_a.avg(); out.a_max = acc_a.hi();
  out.b_min = acc_b.lo(); out.b_avg = acc_b.avg(); out.b_max = acc_b.hi();
  out.d_min = acc_d.lo(); out.d_avg = acc_d.avg(); out.d_max = acc_d.hi();
  out.v33 = (int16_t)v33_mv;
  if (!adc_ok) memset(&out.a_min, 0, sizeof(int16_t) * 10);
  reset_window();
  return true;
}
