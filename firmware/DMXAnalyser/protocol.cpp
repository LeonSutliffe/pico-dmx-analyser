#include <Arduino.h>
#include <stdarg.h>
#include "protocol.h"

uint32_t proto_rx_crc_errors = 0;
uint32_t proto_dropped_usb = 0;

static uint16_t crc16(const uint8_t *d, size_t n, uint16_t crc = 0xFFFF) {
  while (n--) {
    crc ^= (uint16_t)(*d++) << 8;
    for (int i = 0; i < 8; i++) crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
  }
  return crc;
}

static uint8_t body[PROTO_MAX_BODY + 3];
static uint8_t frame[PROTO_MAX_BODY + 3 + PROTO_MAX_BODY / 254 + 4];

// COBS encode src into dst, append 0x00. Returns encoded length.
static size_t cobs_encode(const uint8_t *src, size_t n, uint8_t *dst) {
  size_t out = 1, code_pos = 0;
  uint8_t code = 1;
  for (size_t i = 0; i < n; i++) {
    if (src[i] == 0) {
      dst[code_pos] = code;
      code_pos = out++;
      code = 1;
    } else {
      dst[out++] = src[i];
      if (++code == 0xFF) {
        dst[code_pos] = code;
        code_pos = out++;
        code = 1;
      }
    }
  }
  dst[code_pos] = code;
  dst[out++] = 0;
  return out;
}

bool proto_send(uint8_t type, const void *a, size_t alen, const void *b, size_t blen) {
  if (!Serial) return false;                  // no terminal/app has the port open
  if (1 + alen + blen > PROTO_MAX_BODY) return false;
  body[0] = type;
  if (alen) memcpy(body + 1, a, alen);
  if (blen) memcpy(body + 1 + alen, b, blen);
  size_t n = 1 + alen + blen;
  uint16_t crc = crc16(body, n);
  body[n++] = crc & 0xFF;
  body[n++] = crc >> 8;
  size_t len = cobs_encode(body, n, frame);
  size_t sent = Serial.write(frame, len);
  if (sent != len) { proto_dropped_usb++; return false; }
  return true;
}

void proto_log(const char *fmt, ...) {
  char buf[200];
  va_list ap;
  va_start(ap, fmt);
  int n = vsnprintf(buf, sizeof(buf), fmt, ap);
  va_end(ap);
  if (n < 0) return;
  if (n > (int)sizeof(buf) - 1) n = sizeof(buf) - 1;
  proto_send(MSG_LOG, buf, n);
}

static uint8_t rxbuf[1300];   // GEN_LEVELS with 512 values fits
static size_t rxlen = 0;
static bool rx_overflow = false;

static void rx_frame(CommandHandler handler) {
  if (rx_overflow || rxlen == 0) return;
  // COBS decode in place
  static uint8_t out[1300];
  size_t o = 0, i = 0;
  while (i < rxlen) {
    uint8_t code = rxbuf[i++];
    if (code == 0) return;
    for (uint8_t k = 1; k < code; k++) {
      if (i >= rxlen) return;
      out[o++] = rxbuf[i++];
    }
    if (code != 0xFF && i < rxlen) out[o++] = 0;
  }
  if (o < 3) { proto_rx_crc_errors++; return; }
  uint16_t crc = crc16(out, o - 2);
  uint16_t got = out[o - 2] | (out[o - 1] << 8);
  if (crc != got) { proto_rx_crc_errors++; return; }
  handler(out[0], out + 1, o - 3);
}

void proto_rx_poll(CommandHandler handler) {
  while (Serial.available() > 0) {
    int c = Serial.read();
    if (c < 0) break;
    if (c == 0) {
      rx_frame(handler);
      rxlen = 0;
      rx_overflow = false;
    } else if (rxlen < sizeof(rxbuf)) {
      rxbuf[rxlen++] = (uint8_t)c;
    } else {
      rx_overflow = true;
    }
  }
}
