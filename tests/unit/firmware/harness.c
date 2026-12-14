// Copyright (c) 2026 Daniel Hahn, All Rights Reserved

// Backs the UART functions with memory buffers so that the tests can drive the
// firmware sources through ctypes.

#include <string.h>

#include "fsmith_packetserial.h"

static uint8_t rx[2048];
static uint8_t tx[2048];
static size_t rx_len;
static size_t rx_pos;
static size_t tx_len;

void harness_load(const uint8_t *data, size_t len)
{
    memcpy(rx, data, len);
    rx_len = len;
    rx_pos = 0;
    tx_len = 0;
}

size_t harness_take(uint8_t *out)
{
    const size_t len = tx_len;
    memcpy(out, tx, len);
    tx_len = 0;
    return len;
}

size_t harness_unread(void)
{
    return rx_len - rx_pos;
}

void fsmith_putch(uint8_t byte)
{
    if (tx_len < sizeof(tx)) {
        tx[tx_len++] = byte;
    }
}

uint8_t fsmith_getch(void)
{
    return rx_pos < rx_len ? rx[rx_pos++] : 0;
}
