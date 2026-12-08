// PIO + DMA capture of DMX line run lengths (runs on core 1).
#pragma once
#include <stdint.h>
#include <hardware/pio.h>

// The run-timer PIO program (also used by the logic probe channels):
// fills instr[RUN_TIMER_LEN] and points p at it. The pin it times is the
// state machine's JMP pin.
#define RUN_TIMER_LEN 11
void run_timer_program(uint16_t *instr, pio_program_t &p);

bool capture_begin();     // set up PIO and DMA, returns false if no PIO/DMA free
void capture_poll();      // read new runs, decode, handle requests; call in loop1()
void capture_hold_mark(bool on);  // read the RX pin as mark while we transmit
