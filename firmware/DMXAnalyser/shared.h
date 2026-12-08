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

// Logic probe runs, one channel per block (firmware 0.5)
#define LOGIC_BLOCK_RUNS 240
struct LogicBlock {
  uint64_t t_ns;       // start of the first run (uptime ns); count 0: time now
  uint32_t dropped;    // runs lost before this block (queue full)
  uint16_t count;
  uint8_t ch;          // 0 = CH1, 1 = CH2
  uint8_t level;       // pin level at the end of the block
  uint32_t runs[LOGIC_BLOCK_RUNS];   // bit31 level, bits0-30 ticks
};

extern SpscQueue<Packet, 16> g_packets;
extern SpscQueue<EdgeBlock, 24> g_edges;
extern SpscQueue<LogicBlock, 16> g_logic;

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

// Logic probe settings, core 0 -> core 1 (SET_LOGIC)
struct LogicShared {
  volatile bool req_pending;
  uint8_t req_mask, req_pull;
  volatile uint8_t mask;           // channels running (bit0 CH1, bit1 CH2)
  volatile uint8_t pull;           // 0 none, 1 down, 2 up
  volatile bool ok;                // PIO and DMA were available
  volatile uint32_t dropped;       // runs dropped since enabled (queue full or ring overrun)
};
extern LogicShared g_logicsh;

#define TX_WIN_N 8

// SEND_FRAME (0x96) header, "<BIIIHHH"
struct __attribute__((packed)) SendFrameHdr {
  uint8_t flags;
  uint32_t break_ns, mab_ns, bit_ps;
  uint16_t interslot_us, listen_ms, n;
};
enum : uint8_t {
  SF_NO_BREAK = 1 << 0, SF_INVERT = 1 << 1, SF_PARITY_EVEN = 1 << 2, SF_PARITY_ODD = 1 << 3,
  SF_ONE_STOP = 1 << 4, SF_SEVEN_BITS = 1 << 5,
};

// Generator / fake responder / playback requests from core 0, applied by core 1
struct TxShared {
  volatile bool cfg_pending;
  GenConfig cfg;
  volatile bool resp_pending;
  volatile bool resp_refused;     // last GEN_RDM enable refused: generator or playback running
  RdmResponderConfig resp;
  volatile bool send_pending;      // SEND_RDM or SEND_FRAME
  bool send_raw;                   // SEND_FRAME: use `frame`
  SendFrameHdr frame;
  uint8_t send_buf[600];
  volatile uint16_t send_len;
  volatile uint8_t send_result;    // 0 sent, 1 busy (generator running), 2 bad length
  // state reported back
  volatile uint8_t running;
  volatile uint8_t refused;        // 0 ok, 1 line busy, 2 bad config
  volatile uint32_t packets_sent, faults_sent, rdm_replies, rdm_requests;
  volatile uint8_t responder_on, muted, identify;
  // RDM packets (0xCC, with a break) the capture closed while the responder
  // was listening, and how many of those were closed too late to answer
  // (by the 100 ms idle flush or a following break). Written by core 1.
  volatile uint32_t rdm_seen, rdm_missed;
  // Times (uptime us) when the transmitter holds the line at mark, for the
  // line monitor. Generator: slots 0/1 (packet playing now and the next one).
  // Playback: slots 2..7 in rotation (long marks found in the replayed runs).
  volatile bool fmt_pending;       // SET_DECODER
  DecoderFormat fmt;
  volatile bool fmt_ok;
  volatile uint8_t playing;        // playback active (buffering, playing or paused)
  volatile uint32_t win_seq;       // odd while core 1 is writing
  uint64_t win_from_us[TX_WIN_N], win_until_us[TX_WIN_N];
};
extern TxShared g_tx;

// Playback of recorded line runs (PLAY_RUNS / PLAY_CTRL). Core 0 appends the
// PC's u16 runs, core 1 turns them into TX words and plays them.
#define PLAY_FIFO_N 65536            // runs (128 KB)
struct PlayShared {
  uint16_t fifo[PLAY_FIFO_N];
  volatile uint32_t wr, rd;          // run counters (core 0 owns wr, core 1 owns rd)
  volatile uint32_t in_ticks_lo;     // ticks appended (core 0), low 32 bits are enough for a difference
  volatile uint32_t out_ticks_lo;    // ticks taken by core 1
  volatile bool cmd_pending;
  uint8_t cmd, flags;
  uint16_t prefill_ms;
  volatile uint8_t state;            // 0 idle, 1 buffering, 2 playing, 3 paused, 4 refused busy
  volatile uint32_t runs_played, underruns, overflows;
  volatile uint16_t last_seq;
};
extern PlayShared g_play;
