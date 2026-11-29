// Data passed between core 1 (capture + decode) and core 0 (USB + ADC).
#pragma once
#include <Arduino.h>
#include <hardware/sync.h>
#include "decoder.h"
#include "generator.h"
#include "rdm_responder.h"

// Single-producer single-consumer queue. Core 1 writes, core 0 reads.
template <typename T, uint32_t N>
struct SpscQueue {
  T items[N];
  volatile uint32_t head = 0;  // written by producer
  volatile uint32_t tail = 0;  // written by consumer

  T *write_slot() { return (head - tail >= N) ? nullptr : &items[head % N]; }
  void commit() { __dmb(); head = head + 1; }
  T *read_slot() {
    if (tail == head) return nullptr;
    __dmb();
    return &items[tail % N];
  }
  void release() { __dmb(); tail = tail + 1; }
  void clear() { tail = head; }
};

#define EDGE_BLOCK_RUNS 240
struct EdgeBlock {
  uint64_t t_ns;
  uint32_t dropped;
  uint16_t count;
  uint32_t runs[EDGE_BLOCK_RUNS];
};

extern SpscQueue<Packet, 16> g_packets;
extern SpscQueue<EdgeBlock, 24> g_edges;

// Requests from core 0 to core 1 (applied by core 1 between runs)
struct Shared {
  volatile bool edges_enabled;
  volatile bool req_reset_stats;
  volatile bool req_invert;     // wanted invert setting
  volatile bool invert;         // setting core 1 has applied
  volatile uint32_t last_edge_ms;
  volatile bool edge_seen;      // any edge since boot (for the generator's line-busy check)
  volatile uint32_t tick_hz;
  volatile bool capture_ok;
  volatile bool rx_level;       // decoded line level now (true = mark)
  volatile uint32_t edges_dropped;
  DecoderStats stats;           // copy refreshed by core 1 every few ms
  volatile uint32_t stats_seq;  // odd while core 1 is writing
};
extern Shared g_shared;

// Generator / fake responder requests from core 0, applied by core 1
struct TxShared {
  volatile bool cfg_pending;
  GenConfig cfg;
  volatile bool resp_pending;
  RdmResponderConfig resp;
  volatile bool send_pending;      // SEND_RDM
  uint8_t send_buf[260];
  volatile uint16_t send_len;
  volatile uint8_t send_result;    // 0 sent, 1 busy (generator running), 2 bad length
  // state reported back
  volatile uint8_t running;
  volatile uint8_t refused;        // 0 ok, 1 line busy, 2 bad config
  volatile uint32_t packets_sent, faults_sent, rdm_replies, rdm_requests;
  volatile uint8_t responder_on, muted, identify;
};
extern TxShared g_tx;
