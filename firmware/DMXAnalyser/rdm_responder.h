// Fake RDM responder with selectable faults. Portable (tested on a PC).
#pragma once
#include <stdint.h>

// Layout shared with the PC (GEN_RDM, 48 bytes, "<B6sHHBBHB32s")
struct __attribute__((packed)) RdmResponderConfig {
  uint8_t enable;
  uint8_t uid[6];          // big-endian
  uint16_t start_address;
  uint16_t footprint;
  uint8_t mode;            // RdmFaultMode
  uint8_t reserved;
  uint16_t delay_us;       // reply delay (normal, or the late delay in mode LATE)
  uint8_t personality;
  char label[32];
};

enum RdmFaultMode : uint8_t {
  RM_NORMAL = 0, RM_LATE, RM_BAD_CHECKSUM, RM_NO_REPLY, RM_NACK_ALL,
  RM_WRONG_TN, RM_BAD_LENGTH, RM_IGNORE_MUTE, RM_COUNT
};

struct RdmReply {
  bool send = false;
  bool no_break = false;   // discovery reply: no break, no MAB
  uint32_t delay_us = 0;   // from the end of the request to the start of the reply
  uint16_t n = 0;
  uint8_t data[260];
};

class RdmResponder {
public:
  void configure(const RdmResponderConfig &c);
  bool enabled() const { return cfg_.enable != 0; }
  const RdmResponderConfig &config() const { return cfg_; }
  // Looks at a received packet (start code included). Fills `out` if a reply is due.
  void handle(const uint8_t *req, uint16_t n, RdmReply &out);

  uint32_t requests = 0;   // valid requests seen
  uint32_t replies = 0;    // replies built
  bool muted = false;
  bool identify = false;

private:
  void reply_ack(const uint8_t *req, uint8_t type, const uint8_t *pd, uint8_t pdl, RdmReply &out);
  void reply_nack(const uint8_t *req, uint16_t reason, RdmReply &out);
  bool uid_in(const uint8_t *lo, const uint8_t *hi) const;
  RdmResponderConfig cfg_{};
};
