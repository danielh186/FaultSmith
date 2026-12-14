// Copyright (c) 2026 Daniel Hahn, All Rights Reserved

/**
 * @file fsmith_packetserial.h
 * @brief Target side of the FaultSmith PacketSerial protocol (C99, no heap).
 *
 * Counterpart of faultsmith.drivers.communication.serial.PacketSerial on the
 * device under test. To use it, add this header and fsmith_packetserial.c to
 * your firmware and implement fsmith_putch() and fsmith_getch() for your UART.
 *
 * Every frame ends with the delimiter 0x00, which occurs nowhere else inside a
 * packet: command bytes are never 0x00 and payloads are COBS encoded.
 *
 * | Frame         | Wire format                                 |
 * |---------------|---------------------------------------------|
 * | Signal packet | `[cmd] [0x00]`                              |
 * | Data packet   | `[cmd] [COBS(payload + crc8)] [0x00]`       |
 * | Generic ACK   | `[0x00]`                                    |
 * | Command ACK   | `[cmd] [0x00]`                              |
 * | Reset marker  | `[0x00 0x00 0x00 'r' 0x00 0x00 0x00]`       |
 *
 * ACKs are never sent automatically.
 *
 * Typical command loop (see example_main.c for a complete program):
 * @code
 * fsmith_send_reset();
 * for (;;) {
 *     uint8_t cmd, payload[16];
 *     size_t len;
 *     if (fsmith_read_packet(&cmd, payload, sizeof(payload), &len) == FSMITH_OK) {
 *         fsmith_send_signal(cmd);
 *     }
 * }
 * @endcode
 *
 * @note All receiving functions block without a timeout; the host is
 *       responsible for timeouts.
 * @note The functions are not thread safe. Call them from one task only.
 */

#ifndef FSMITH_PACKETSERIAL_H
#define FSMITH_PACKETSERIAL_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/** @brief Result of the protocol functions. */
typedef enum {
    FSMITH_OK = 0,         /**< Success. */
    FSMITH_ERR_ARG,        /**< Command 0x00, or a NULL pointer where not allowed. */
    FSMITH_ERR_FRAME,      /**< Malformed COBS data. */
    FSMITH_ERR_CRC,        /**< Checksum mismatch. */
    FSMITH_ERR_OVERFLOW,   /**< Payload does not fit into the receive buffer. */
    FSMITH_ERR_UNEXPECTED  /**< Received something else than the awaited ACK. */
} fsmith_status_t;

/* ---- Implement these two for your target --------------------------------- */

/**
 * @brief Send one byte over the UART. Implemented by your firmware.
 *
 * Block until the UART accepted the byte. Do not translate line endings or
 * other values, as the protocol is binary.
 *
 * @param byte Byte to send.
 */
void fsmith_putch(uint8_t byte);

/**
 * @brief Receive one byte from the UART. Implemented by your firmware.
 *
 * Block until a byte is available. Do not return a placeholder on errors: a
 * returned 0x00 is taken as the end of a frame.
 *
 * @return The received byte.
 */
uint8_t fsmith_getch(void);

/* ---- Protocol ------------------------------------------------------------ */

/**
 * @brief Compute the CRC-8 of a buffer (polynomial 0x4D, MSB first).
 *
 * @param crc  Start value: 0 for a new checksum, or a previous result to
 *             continue it over further data.
 * @param data Bytes to checksum. May be NULL if @p len is 0.
 * @param len  Number of bytes.
 * @return The checksum.
 */
uint8_t fsmith_crc8(uint8_t crc, const uint8_t *data, size_t len);

/**
 * @brief Send the reset marker to announce a boot or reset.
 *
 * Call it once after the UART is initialized. The host detects it with
 * read_until_reset(), or as command 0 returned by read_packet().
 */
void fsmith_send_reset(void);

/**
 * @brief Send the generic ACK `[0x00]`.
 *
 * The host awaits it with wait_ack().
 */
void fsmith_send_simple_ack(void);

/**
 * @brief Send `[cmd] [0x00]`, used as signal packet and as command ACK.
 *
 * @param cmd Command byte, 1..255.
 * @retval FSMITH_OK      The frame was sent.
 * @retval FSMITH_ERR_ARG @p cmd is 0; nothing was sent.
 */
fsmith_status_t fsmith_send_signal(uint8_t cmd);

/**
 * @brief Send a data packet with its CRC.
 *
 * The payload is COBS encoded while it is sent, so no additional buffer is
 * needed. An empty payload still produces a data packet, for which the host
 * receives `b""`. Use fsmith_send_signal() if the host expects no data.
 *
 * @param cmd  Command byte, 1..255.
 * @param data Payload. May be NULL if @p len is 0. Must not change during the
 *             call.
 * @param len  Payload length in bytes.
 * @retval FSMITH_OK      The frame was sent.
 * @retval FSMITH_ERR_ARG @p cmd is 0, or @p data is NULL although @p len is
 *                        not 0; nothing was sent.
 */
fsmith_status_t fsmith_send_packet(uint8_t cmd, const uint8_t *data, size_t len);

/**
 * @brief Block until one complete frame is received and decode it.
 *
 * A frame is always consumed up to its delimiter, so the next call starts at a
 * frame boundary even after an error.
 *
 * @param[out] cmd      Command byte, or 0 for a bare `[0x00]`.
 * @param[out] buf      Receives the payload. May be NULL if @p capacity is 0.
 * @param      capacity Size of @p buf, which is the largest accepted payload.
 *                      The CRC needs no room.
 * @param[out] len      Payload length, 0 for a signal packet.
 * @retval FSMITH_OK           @p cmd, @p buf and @p len are valid.
 * @retval FSMITH_ERR_ARG      Invalid pointers; nothing was read.
 * @retval FSMITH_ERR_FRAME    Malformed COBS data.
 * @retval FSMITH_ERR_CRC      Checksum mismatch.
 * @retval FSMITH_ERR_OVERFLOW Payload longer than @p capacity.
 *
 * @warning On an error, @p buf may hold partial data. Do not use it.
 */
fsmith_status_t fsmith_read_packet(uint8_t *cmd, uint8_t *buf, size_t capacity,
                                   size_t *len);

/**
 * @brief Block until one frame is received and check that it is the ACK.
 *
 * The frame is consumed even if it is not the awaited one.
 *
 * @param cmd Command to be acknowledged, or 0 for the generic ACK `[0x00]`.
 * @retval FSMITH_OK             The ACK arrived.
 * @retval FSMITH_ERR_UNEXPECTED Another command, a packet with payload or a
 *                               broken frame arrived.
 */
fsmith_status_t fsmith_wait_ack(uint8_t cmd);

#ifdef __cplusplus
}
#endif

#endif  // FSMITH_PACKETSERIAL_H
