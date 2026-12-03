// USB framing: COBS + 0x00 delimiter, CRC-16/CCITT-FALSE, little-endian.
// Message layouts: ../../protocol/USB_PROTOCOL.md
#pragma once
#include <stdint.h>
#include <stddef.h>

enum : uint8_t {
  MSG_HELLO  = 0x01,
  MSG_PACKET = 0x10,
  MSG_EDGES  = 0x11,
  MSG_EDGES16 = 0x12,
  MSG_LOGIC  = 0x13,
  MSG_LINE   = 0x20,
  MSG_TX_LINE = 0x21,
  MSG_STATUS = 0x30,
  MSG_GEN_STATUS = 0x31,
  MSG_PLAY_STATUS = 0x32,
  MSG_LOG    = 0x7F,

  CMD_GET_INFO       = 0x80,
  CMD_SET_RELAYS     = 0x81,
  CMD_SET_STREAM     = 0x82,
  CMD_SEND_RDM       = 0x83,
  CMD_SET_TIME       = 0x84,
  CMD_REBOOT_BOOTSEL = 0x85,
  CMD_SET_INVERT     = 0x86,
  CMD_RESET_STATS    = 0x87,
  CMD_GEN_CONFIG     = 0x90,
  CMD_GEN_LEVELS     = 0x91,
  CMD_GEN_RDM        = 0x92,
  CMD_PLAY_RUNS      = 0x94,
  CMD_PLAY_CTRL      = 0x95,
  CMD_SEND_FRAME     = 0x96,
  CMD_SET_DECODER    = 0x97,
  CMD_SET_LOGIC      = 0x98,
};

#define PROTO_MAX_BODY 1100

// Builds one message from up to two pieces (header + data) and writes it.
// Returns false if the PC isn't connected (nothing sent).
bool proto_send(uint8_t type, const void *a, size_t alen, const void *b = nullptr, size_t blen = 0);
void proto_log(const char *fmt, ...);

// Feed received bytes; calls the handler for each good frame.
typedef void (*CommandHandler)(uint8_t type, const uint8_t *payload, size_t len);
void proto_rx_poll(CommandHandler handler);
extern uint32_t proto_rx_crc_errors;
extern uint32_t proto_dropped_usb;
