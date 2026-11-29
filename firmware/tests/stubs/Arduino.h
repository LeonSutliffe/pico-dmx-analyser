#pragma once
#include <stdint.h>
#include <string.h>
#include <stddef.h>
#include <stdio.h>
#include <limits.h>
typedef unsigned int uint;
uint32_t millis(); uint32_t micros(); uint64_t time_us_64(); void delay(uint32_t);
struct SerialC { explicit operator bool(); size_t write(const uint8_t*, size_t); int available(); int read(); void flush(); void begin(int); };
extern SerialC Serial;
struct RP { void rebootToBootloader(); }; extern RP rp2040;
#define PICO_RP2350 1
