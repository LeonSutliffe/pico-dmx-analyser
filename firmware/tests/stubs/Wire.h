#pragma once
#include <Arduino.h>
struct TwoWire { void setSDA(int); void setSCL(int); void setClock(int); void begin(); void beginTransmission(uint8_t); size_t write(uint8_t); uint8_t endTransmission(bool s=true); size_t requestFrom(uint8_t, size_t); size_t requestFrom(uint8_t, size_t, bool); int read(); };
extern TwoWire Wire;
