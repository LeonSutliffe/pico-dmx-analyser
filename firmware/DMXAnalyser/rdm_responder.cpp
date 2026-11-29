#include "rdm_responder.h"
#include <string.h>

// E1.20 values used here
enum : uint8_t { CC_DISC = 0x10, CC_GET = 0x20, CC_SET = 0x30 };
enum : uint8_t { RT_ACK = 0x00, RT_NACK = 0x02 };
enum : uint16_t {
  PID_DISC_UNIQUE_BRANCH = 0x0001, PID_DISC_MUTE = 0x0002, PID_DISC_UN_MUTE = 0x0003,
  PID_SUPPORTED_PARAMETERS = 0x0050, PID_DEVICE_INFO = 0x0060, PID_DEVICE_LABEL = 0x0082,
  PID_SOFTWARE_VERSION_LABEL = 0x00C0, PID_DMX_START_ADDRESS = 0x00F0, PID_IDENTIFY_DEVICE = 0x1000,
};
enum : uint16_t {
  NR_UNKNOWN_PID = 0x0000, NR_FORMAT_ERROR = 0x0001, NR_UNSUPPORTED_COMMAND_CLASS = 0x0005,
  NR_DATA_OUT_OF_RANGE = 0x0006, NR_SUB_DEVICE_OUT_OF_RANGE = 0x0009,
};

void RdmResponder::configure(const RdmResponderConfig &c) {
  bool new_uid = memcmp(c.uid, cfg_.uid, 6) != 0 || !cfg_.enable;
  cfg_ = c;
  if (new_uid) { muted = false; identify = false; }
}

bool RdmResponder::uid_in(const uint8_t *lo, const uint8_t *hi) const {
  return memcmp(cfg_.uid, lo, 6) >= 0 && memcmp(cfg_.uid, hi, 6) <= 0;
}

static void put16(uint8_t *p, uint16_t v) { p[0] = v >> 8; p[1] = v & 0xFF; }

void RdmResponder::reply_ack(const uint8_t *req, uint8_t type, const uint8_t *pd, uint8_t pdl, RdmReply &out) {
  uint8_t *d = out.data;
  uint8_t len = 24 + pdl;
  d[0] = 0xCC; d[1] = 0x01; d[2] = len;
  memcpy(d + 3, req + 9, 6);            // to the controller
  memcpy(d + 9, cfg_.uid, 6);           // from us
  d[15] = req[15];                      // transaction number
  d[16] = type;                         // response type
  d[17] = 0;                            // message count
  d[18] = req[18]; d[19] = req[19];     // sub-device
  d[20] = req[20] + 1;                  // command class response
  d[21] = req[21]; d[22] = req[22];     // PID
  d[23] = pdl;
  if (pdl) memcpy(d + 24, pd, pdl);

  if (cfg_.mode == RM_WRONG_TN) d[15]++;
  if (cfg_.mode == RM_BAD_LENGTH) d[2] = len + 1;   // header claims one byte more than sent
  uint16_t sum = 0;
  for (int i = 0; i < len; i++) sum += d[i];
  if (cfg_.mode == RM_BAD_CHECKSUM) sum += 1;
  put16(d + len, sum);
  out.n = len + 2;
  out.send = cfg_.mode != RM_NO_REPLY;
  out.no_break = false;
}

void RdmResponder::reply_nack(const uint8_t *req, uint16_t reason, RdmReply &out) {
  uint8_t pd[2];
  put16(pd, reason);
  reply_ack(req, RT_NACK, pd, 2, out);
}

void RdmResponder::handle(const uint8_t *req, uint16_t n, RdmReply &out) {
  out.send = false;
  if (!cfg_.enable || n < 26 || req[0] != 0xCC || req[1] != 0x01) return;
  uint8_t len = req[2];
  if (len < 24 || n < len + 2u) return;
  uint16_t sum = 0;
  for (int i = 0; i < len; i++) sum += req[i];
  if (sum != (uint16_t)(req[len] << 8 | req[len + 1])) return;
  uint8_t cc = req[20];
  if (cc != CC_DISC && cc != CC_GET && cc != CC_SET) return;   // a response, not a request
  requests++;

  const uint8_t *dest = req + 3;
  static const uint8_t all[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};
  bool to_us = memcmp(dest, cfg_.uid, 6) == 0;
  bool bcast = memcmp(dest, all, 6) == 0 ||
               (dest[0] == cfg_.uid[0] && dest[1] == cfg_.uid[1] && memcmp(dest + 2, all, 4) == 0);
  if (!to_us && !bcast) return;

  uint16_t pid = (uint16_t)(req[21] << 8 | req[22]);
  uint8_t pdl = req[23];
  const uint8_t *pd = req + 24;
  if (pdl > len - 24) return;
  out.delay_us = cfg_.delay_us ? cfg_.delay_us : 200;

  if (cc == CC_DISC) {
    if (pid == PID_DISC_UNIQUE_BRANCH) {
      if (pdl != 12) return;
      if (muted && cfg_.mode != RM_IGNORE_MUTE) return;
      if (!uid_in(pd, pd + 6)) return;
      // 7 x 0xFE, 0xAA, UID bytes each sent as (b|0xAA, b|0x55), then checksum the same way
      uint8_t *d = out.data;
      int k = 0;
      for (int i = 0; i < 7; i++) d[k++] = 0xFE;
      d[k++] = 0xAA;
      uint16_t cs = 0;
      for (int i = 0; i < 6; i++) {
        uint8_t a = cfg_.uid[i] | 0xAA, b = cfg_.uid[i] | 0x55;
        d[k++] = a; d[k++] = b;
        cs += a + b;
      }
      if (cfg_.mode == RM_BAD_CHECKSUM) cs += 1;
      d[k++] = (cs >> 8) | 0xAA; d[k++] = (cs >> 8) | 0x55;
      d[k++] = (cs & 0xFF) | 0xAA; d[k++] = (cs & 0xFF) | 0x55;
      out.n = k;
      out.no_break = true;
      out.send = cfg_.mode != RM_NO_REPLY;
      if (out.send) replies++;
      return;
    }
    if (pid == PID_DISC_MUTE || pid == PID_DISC_UN_MUTE) {
      muted = (pid == PID_DISC_MUTE);
      if (!to_us) return;               // broadcast: no reply
      uint8_t ctl[2] = {0, 0};
      reply_ack(req, RT_ACK, ctl, 2, out);
      if (out.send) replies++;
      return;
    }
    return;
  }

  // GET / SET
  bool is_set = cc == CC_SET;
  if (req[18] || req[19]) { if (to_us) reply_nack(req, NR_SUB_DEVICE_OUT_OF_RANGE, out); }
  else if (cfg_.mode == RM_NACK_ALL) { if (to_us) reply_nack(req, NR_UNKNOWN_PID, out); }
  else {
    uint8_t r[40];
    switch (pid) {
      case PID_DEVICE_INFO:
        if (is_set) { reply_nack(req, NR_UNSUPPORTED_COMMAND_CLASS, out); break; }
        put16(r + 0, 0x0100);                    // RDM protocol 1.0
        put16(r + 2, 0x0001);                    // model
        put16(r + 4, 0x0100);                    // category: fixture
        r[6] = 0; r[7] = 0; r[8] = 0; r[9] = 1;  // software version
        put16(r + 10, cfg_.footprint);
        r[12] = cfg_.personality ? cfg_.personality : 1;
        r[13] = r[12];
        put16(r + 14, cfg_.footprint ? cfg_.start_address : 0xFFFF);
        put16(r + 16, 0);                        // sub-devices
        r[18] = 0;                               // sensors
        reply_ack(req, RT_ACK, r, 19, out);
        break;
      case PID_SUPPORTED_PARAMETERS:
        if (is_set) { reply_nack(req, NR_UNSUPPORTED_COMMAND_CLASS, out); break; }
        put16(r, PID_DEVICE_LABEL);
        reply_ack(req, RT_ACK, r, 2, out);
        break;
      case PID_SOFTWARE_VERSION_LABEL: {
        if (is_set) { reply_nack(req, NR_UNSUPPORTED_COMMAND_CLASS, out); break; }
        static const char sw[] = "DMX analyser fake responder";
        reply_ack(req, RT_ACK, (const uint8_t *)sw, sizeof(sw) - 1, out);
        break;
      }
      case PID_DEVICE_LABEL:
        if (is_set) {
          if (pdl > 32) { reply_nack(req, NR_FORMAT_ERROR, out); break; }
          memset(cfg_.label, 0, sizeof(cfg_.label));
          memcpy(cfg_.label, pd, pdl);
          reply_ack(req, RT_ACK, nullptr, 0, out);
        } else {
          uint8_t l = (uint8_t)strnlen(cfg_.label, sizeof(cfg_.label));
          reply_ack(req, RT_ACK, (const uint8_t *)cfg_.label, l, out);
        }
        break;
      case PID_DMX_START_ADDRESS:
        if (is_set) {
          uint16_t a = pdl == 2 ? (uint16_t)(pd[0] << 8 | pd[1]) : 0;
          if (pdl != 2) { reply_nack(req, NR_FORMAT_ERROR, out); break; }
          if (a < 1 || a > 512) { reply_nack(req, NR_DATA_OUT_OF_RANGE, out); break; }
          cfg_.start_address = a;
          reply_ack(req, RT_ACK, nullptr, 0, out);
        } else {
          put16(r, cfg_.start_address);
          reply_ack(req, RT_ACK, r, 2, out);
        }
        break;
      case PID_IDENTIFY_DEVICE:
        if (is_set) {
          if (pdl != 1 || pd[0] > 1) { reply_nack(req, NR_FORMAT_ERROR, out); break; }
          identify = pd[0];
          reply_ack(req, RT_ACK, nullptr, 0, out);
        } else {
          r[0] = identify;
          reply_ack(req, RT_ACK, r, 1, out);
        }
        break;
      default:
        reply_nack(req, NR_UNKNOWN_PID, out);
        break;
    }
    if (!to_us) out.send = false;   // broadcast SET: applied, no reply
  }
  if (out.send) replies++;
}
