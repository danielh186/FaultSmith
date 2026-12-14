// Copyright (c) 2026 Daniel Hahn, All Rights Reserved

/**
 * @file fsmith_packetserial.c
 * @brief Implementation of the FaultSmith PacketSerial protocol.
 *
 * The public functions are documented in fsmith_packetserial.h.
 *
 * Payloads are encoded with Consistent Overhead Byte Stuffing (COBS), which
 * removes all zeros. The data is split into blocks, each starting with a code
 * byte: it is followed by `code - 1` non-zero bytes and, unless the code is
 * 0xFF or the data ends there, stands for one zero after them. Both directions
 * work byte by byte, so no intermediate buffer is needed.
 */

#include "fsmith_packetserial.h"

/** @brief Byte terminating every frame. */
#define FSMITH_DELIMITER 0x00u
/** @brief CRC-8 polynomial x^8 + x^6 + x^3 + x^2 + 1. */
#define FSMITH_CRC8_POLY 0x4Du
/** @brief Most data bytes one COBS block can hold (code byte 0xFF). */
#define FSMITH_COBS_MAX_RUN 254u

/** @brief Marker announcing a reset, RESET_SEQUENCE in the host library. */
static const uint8_t FSMITH_RESET_SEQUENCE[] = {0, 0, 0, 'r', 0, 0, 0};

uint8_t fsmith_crc8(uint8_t crc, const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; i++) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; bit++) {
            if (crc & 0x80u) {
                crc = (uint8_t)((crc << 1) ^ FSMITH_CRC8_POLY);
            } else {
                crc = (uint8_t)(crc << 1);
            }
        }
    }
    return crc;
}

void fsmith_send_reset(void)
{
    for (size_t i = 0; i < sizeof(FSMITH_RESET_SEQUENCE); i++) {
        fsmith_putch(FSMITH_RESET_SEQUENCE[i]);
    }
}

void fsmith_send_simple_ack(void)
{
    fsmith_putch(FSMITH_DELIMITER);
}

fsmith_status_t fsmith_send_signal(uint8_t cmd)
{
    if (cmd == 0) {
        return FSMITH_ERR_ARG;
    }
    fsmith_putch(cmd);
    fsmith_putch(FSMITH_DELIMITER);
    return FSMITH_OK;
}

fsmith_status_t fsmith_send_packet(uint8_t cmd, const uint8_t *data, size_t len)
{
    if (cmd == 0 || (data == NULL && len > 0)) {
        return FSMITH_ERR_ARG;
    }

    const uint8_t crc = fsmith_crc8(0, data, len);
    const size_t total = len + 1;  // Payload followed by its CRC
    size_t pos = 0;

    fsmith_putch(cmd);

    // COBS encode on the fly: look ahead to the next zero, then emit the block.
    for (;;) {
        size_t run = 0;
        while (run < FSMITH_COBS_MAX_RUN && pos + run < total &&
               (pos + run < len ? data[pos + run] : crc) != 0) {
            run++;
        }

        fsmith_putch((uint8_t)(run + 1));
        for (size_t i = 0; i < run; i++, pos++) {
            fsmith_putch(pos < len ? data[pos] : crc);
        }

        if (pos == total) {
            break;
        }
        if (run < FSMITH_COBS_MAX_RUN) {
            pos++;  // The block ended at a zero, which the code byte encodes
        }
    }

    fsmith_putch(FSMITH_DELIMITER);
    return FSMITH_OK;
}

/**
 * @brief Destination of the decoded bytes.
 *
 * The last decoded byte of a frame is its CRC, but which byte is the last one
 * is only known once the delimiter arrives. The newest byte is therefore held
 * back and stored when the next one follows, so the CRC never takes up room in
 * the payload buffer.
 */
typedef struct {
    uint8_t *buf;     /**< Payload buffer of the caller. */
    size_t capacity;  /**< Size of buf. */
    size_t len;       /**< Payload bytes stored so far. */
    uint8_t held;     /**< Newest decoded byte, not stored yet. */
    int has_held;     /**< Whether held is valid, as 0 is a valid value. */
    int overflow;     /**< Set if the payload did not fit. */
} fsmith_sink_t;

/**
 * @brief Add one decoded byte and store the previously held one.
 *
 * If the buffer is full, only the overflow flag is set, so that the caller can
 * go on consuming the frame.
 *
 * @param sink Decoder destination.
 * @param byte Newly decoded byte.
 */
static void fsmith_sink_push(fsmith_sink_t *sink, uint8_t byte)
{
    if (sink->has_held) {
        if (sink->len < sink->capacity) {
            sink->buf[sink->len++] = sink->held;
        } else {
            sink->overflow = 1;
        }
    }
    sink->held = byte;
    sink->has_held = 1;
}

fsmith_status_t fsmith_read_packet(uint8_t *cmd, uint8_t *buf, size_t capacity,
                                   size_t *len)
{
    if (cmd == NULL || len == NULL || (buf == NULL && capacity > 0)) {
        return FSMITH_ERR_ARG;
    }

    *len = 0;
    *cmd = fsmith_getch();
    if (*cmd == FSMITH_DELIMITER) {
        return FSMITH_OK;  // Bare generic ACK
    }

    uint8_t byte = fsmith_getch();
    if (byte == FSMITH_DELIMITER) {
        return FSMITH_OK;  // Signal packet
    }

    fsmith_sink_t sink = {buf, capacity, 0, 0, 0, 0};
    uint8_t code = 0xFF;  // No implicit zero before the first block
    uint8_t left = 0;     // Data bytes left in the current block

    for (; byte != FSMITH_DELIMITER; byte = fsmith_getch()) {
        if (left > 0) {
            fsmith_sink_push(&sink, byte);
            left--;
            continue;
        }
        if (code != 0xFF) {
            fsmith_sink_push(&sink, 0);
        }
        code = byte;
        left = (uint8_t)(byte - 1);
    }

    if (left > 0 || !sink.has_held) {
        return FSMITH_ERR_FRAME;
    }
    if (sink.overflow) {
        return FSMITH_ERR_OVERFLOW;
    }
    if (fsmith_crc8(0, buf, sink.len) != sink.held) {
        return FSMITH_ERR_CRC;
    }

    *len = sink.len;
    return FSMITH_OK;
}

fsmith_status_t fsmith_wait_ack(uint8_t cmd)
{
    uint8_t received;
    size_t len;
    const fsmith_status_t status = fsmith_read_packet(&received, NULL, 0, &len);

    if (status != FSMITH_OK || received != cmd) {
        return FSMITH_ERR_UNEXPECTED;
    }
    return FSMITH_OK;
}
