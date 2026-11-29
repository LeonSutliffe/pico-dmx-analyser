// Transmit side (core 1): TX PIO + DMA, DMX generator, fake RDM responder, SEND_RDM.
#pragma once
#include <stdint.h>
#include "decoder.h"

bool txe_begin();                 // after capture_begin(), on core 1
void txe_poll();                  // in loop1()
bool txe_responder_listening();   // fake responder on and the line is ours to answer on
void txe_on_request(const Packet &p, uint64_t last_word_us);  // RDM packet just received
void txe_set_levels(uint16_t offset, const uint8_t *v, uint16_t n);  // from core 0
uint64_t txe_listen_until_us();   // after SEND_FRAME: replies are closed quickly until then
