// Two-channel logic probe (core 1): times every high and low run on
// PIN_LOGIC_CH1 / PIN_LOGIC_CH2 with the same PIO run timer as the DMX input,
// one state machine and one DMA ring per channel. Runs go to core 0 in
// LogicBlocks (g_logic) and on to the PC as LOGIC messages.
#pragma once
#include <stdint.h>

bool logic_begin();   // after capture_begin(), on core 1; false if no PIO/DMA free
void logic_poll();    // in loop1(): applies SET_LOGIC and moves runs to g_logic
