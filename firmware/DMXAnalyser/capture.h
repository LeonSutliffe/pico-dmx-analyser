// PIO + DMA capture of DMX line run lengths (runs on core 1).
#pragma once
#include <stdint.h>

bool capture_begin();     // set up PIO and DMA, returns false if no PIO/DMA free
void capture_poll();      // read new runs, decode, handle requests; call in loop1()
