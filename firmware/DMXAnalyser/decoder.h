// DMX / RDM decoder working on measured line levels ("runs").
//
// The PIO capture measures how long the receive line stays low or high, with
// one tick per system clock (6.67 ns at 150 MHz). This decoder turns that
// sequence of runs into DMX/RDM packets and timing measurements. It has no
// Pico dependencies, so it can be tested on a PC (see ../tests/).
#pragma once
#include <stdint.h>
#include <string.h>

#define DMX_MAX_SLOTS 513   // start code + 512 data slots

// PacketHeader.flags
enum : uint16_t {
  PF_NO_BREAK        = 1u << 0,  // bytes arrived without a break (RDM discovery reply, noise)
  PF_SHORT_BREAK     = 1u << 1,  // break shorter than 88 us
  PF_SHORT_MAB       = 1u << 2,  // mark after break shorter than 8 us
  PF_TRUNCATED       = 1u << 3,  // more than 513 slots; extra slots counted but not stored
  PF_FRAMING_ERROR   = 1u << 4,  // at least one slot had a low stop bit
  PF_GLITCH          = 1u << 5,  // at least one pulse shorter than 1 us
  PF_STOP2_SHORT     = 1u << 6,  // a start bit began inside the 2nd stop bit
  PF_RDM_CS_OK       = 1u << 7,  // RDM packet (0xCC) with a correct checksum
  PF_RDM_CS_BAD      = 1u << 8,  // RDM packet with a wrong checksum
  PF_END_IDLE        = 1u << 9,  // ended because the line went idle, not by a break
  PF_END_RDM_LEN     = 1u << 10, // ended at the length given in the RDM header
  PF_CAPTURE_OVERRUN = 1u << 11, // capture buffer fell behind; timings may be wrong
  PF_BREAK_IN_SLOT   = 1u << 12, // a break started in the middle of a slot
  PF_NO_MAB          = 1u << 13, // break followed by another break, or no slots
  PF_PARITY_ERROR    = 1u << 14, // a slot failed its parity check (only with parity set)
  PF_TX_OWN          = 1u << 15, // sent by the analyser itself (echo of its own transmission)
};

#define DMX_NONE32 0xFFFFFFFFu
#define DMX_NONE16 0xFFFFu

// Sent to the PC exactly as laid out here (little-endian, packed).
struct __attribute__((packed)) PacketHeader {
  uint32_t seq;              // packet counter
  uint64_t t_start_ns;       // time of the break's falling edge (or the first start bit)
  uint32_t break_ns;         // break length (0 if no break)
  uint32_t mab_ns;           // mark after break (0 if no break)
  uint32_t mbb_ns;           // mark before break: previous slot end to this break (0xFFFFFFFF unknown)
  uint32_t length_ns;        // from t_start to the end of the last slot's 2nd stop bit
  uint32_t gap_min_ns;       // shortest mark between slots (after 2 stop bits)
  uint32_t gap_max_ns;       // longest mark between slots
  uint32_t bit_ps;           // measured average bit time, picoseconds (4 000 000 nominal)
  uint16_t slot_count;       // slots received, including the start code
  uint16_t stored_slots;     // slots included in this record (<= 513)
  uint16_t framing_errors;   // slots with a low stop bit
  uint16_t first_error_slot; // index of the first slot with a framing error
  uint16_t glitches;         // pulses shorter than 1 us inside this packet
  uint16_t flags;            // PF_* above
};

struct Packet {
  PacketHeader h;
  uint8_t slots[DMX_MAX_SLOTS];
};

struct DecoderStats {
  uint32_t runs;            // level changes seen
  uint32_t packets;         // packets emitted
  uint32_t breaks;
  uint32_t nobreak_packets;
  uint32_t framing_errors;
  uint32_t glitches;
  uint32_t short_breaks;
  uint32_t short_mabs;
  uint32_t rdm_packets;
  uint32_t rdm_checksum_errors;
  uint32_t dropped_packets; // filled in by the caller when its queue is full
  uint32_t overruns;        // filled in by the capture code
};

typedef void (*PacketSink)(const Packet &pkt, void *ctx);

// Serial format. The default is DMX: 250 kbit/s, 8 data bits, no parity, 2 stop bits.
struct __attribute__((packed)) DecoderFormat {
  uint32_t bit_ps;      // bit time in picoseconds (4000000 = 250 kbit/s); 0 = DMX default
  uint8_t data_bits;    // 5..8
  uint8_t parity;       // 0 none, 1 even, 2 odd
  uint8_t stop_bits;    // 1 or 2 (expected; only the first is checked)
  uint32_t split_us;    // close a packet when the line idles this long between slots (0 = off, DMX)
  uint8_t flags;        // reserved, 0
};

class DmxDecoder {
public:
  void begin(uint32_t tick_hz, PacketSink sink, void *ctx);
  // Change the serial format (also resets the decoder state). Returns false if invalid.
  bool set_format(const DecoderFormat &f);
  const DecoderFormat &format() const { return fmt_; }
  bool packet_open() const { return pkt_open_; }
  void reset();  // clears state and counters, keeps the timeline

  // One complete run: the line was `high` for `ticks` system clock ticks.
  void feed(bool high, uint64_t ticks);

  // Call when no run has arrived for a while (the line is sitting at
  // `line_high`). Finishes the slot and packet in progress.
  void flush(bool line_high);

  // Mark the packet in progress as possibly damaged.
  void mark_overrun() { if (pkt_open_) pkt_.h.flags |= PF_CAPTURE_OVERRUN; }

  uint64_t now_ticks() const { return now_; }
  // Start code of the packet being received, or -1
  int open_start_code() const { return (pkt_open_ && pkt_.h.slot_count) ? pkt_.slots[0] : -1; }
  // True when the packet being received is an RDM message whose last byte
  // (per the message length in its header) has started. Only then may a
  // short mark be taken as the end of the request: a mark inside a packet
  // can last a whole byte time (a 0xFF slot, 10 bits high) plus any
  // inter-slot gap the controller leaves.
  bool rdm_last_byte_started() const;
  void set_now_ticks(uint64_t t) { now_ = t; }  // align the timeline with uptime
  uint64_t ticks_to_ns(uint64_t t) const;
  DecoderStats stats;

private:
  enum MarkKind : uint8_t { MARK_NONE, MARK_MAB, MARK_SLOT };

  void on_break(uint64_t t0, uint64_t len);
  void start_slot(uint64_t t0);
  void slot_run(bool high, uint64_t t0, uint64_t len);
  void finish_slot(bool stop_ok);
  void open_packet(uint64_t t0, bool with_break);
  void close_packet(uint16_t end_flag);
  uint32_t ns32(uint64_t ticks) const;

  PacketSink sink_ = nullptr;
  void *ctx_ = nullptr;
  uint32_t hz_ = 150000000;
  void apply_format();
  DecoderFormat fmt_{};
  bool dmx_ = true;               // DMX timing rules (short break / MAB flags) apply
  uint8_t nsamp_ = 10;            // samples per slot: start, data, parity, first stop
  uint8_t data_mask_ = 0xFF;
  uint64_t split_ = 0;            // ticks
  uint32_t bit_ = 600;            // ticks per bit
  uint32_t sample_[12];           // sample point offsets
  uint32_t byte_len_ = 6600;      // whole slot incl. stop bits
  uint64_t break_min_ = 0;        // a low run this long is a break (44 us)
  uint64_t break_spec_ = 0;       // 88 us
  uint64_t mab_spec_ = 0;         // 8 us
  uint64_t glitch_ = 0;           // 1 us
  uint64_t stop2_tol_ = 0;        // how early a start bit may come before it counts as cutting stop 2

  uint64_t now_ = 0;
  uint32_t seq_ = 0;

  bool pkt_open_ = false;
  Packet pkt_;
  uint64_t pkt_t0_ = 0;
  uint64_t last_slot_end_ = 0;
  uint64_t gap_min_ = 0, gap_max_ = 0;
  bool have_gap_ = false;
  uint64_t bit_sum_ = 0;
  uint32_t bit_count_ = 0;

  MarkKind mark_kind_ = MARK_NONE;
  bool mark_valid_ = false;
  uint64_t mark_start_ = 0;

  bool synced_ = false;           // a break has been seen since reset / format change
  bool discard_ = false;          // packet in progress is the tail of one we joined midway

  bool in_slot_ = false;
  uint64_t slot_start_ = 0;
  uint8_t sample_idx_ = 0;
  uint16_t bits_ = 0;
  uint16_t parity_errors_ = 0;
};
