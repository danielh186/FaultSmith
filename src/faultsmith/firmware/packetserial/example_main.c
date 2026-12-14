// Copyright (c) 2026 Daniel Hahn, All Rights Reserved

/**
 * @file example_main.c
 * @brief Minimal target firmware using the FaultSmith PacketSerial protocol.
 *
 * Copy it, fill in the two UART functions and add your own commands. It sends
 * the reset marker once and then answers these commands:
 *
 * | Command         | Answer                                           |
 * |-----------------|--------------------------------------------------|
 * | 'k' + payload   | Stores the key, answers with the command ACK 'k' |
 * | 'r'             | Data packet: uint32 counter, uint8 status        |
 *
 * After the 'r' data packet it waits for the ACK of the host. The status byte
 * is the first byte of the stored key.
 */

#include "fsmith_packetserial.h"

// Send one byte; see fsmith_packetserial.h for the requirements.
void fsmith_putch(uint8_t byte)
{
    // TODO: write the byte to your UART.
    (void)byte;
}

// Receive one byte; see fsmith_packetserial.h for the requirements.
uint8_t fsmith_getch(void)
{
    // TODO: block until your UART received a byte, then return it.
    return 0;
}

/**
 * @brief Initialize the target and handle commands forever.
 *
 * @return Never returns.
 */
int main(void)
{
    static uint8_t key[16];
    uint32_t counter = 0;

    // TODO: initialize clocks and UART here.

    fsmith_send_reset();

    for (;;) {
        uint8_t cmd;
        uint8_t payload[sizeof(key)];
        size_t len;

        if (fsmith_read_packet(&cmd, payload, sizeof(payload), &len) != FSMITH_OK) {
            continue;  // Drop broken frames; the host runs into its timeout
        }

        switch (cmd) {
        case 'k':
            for (size_t i = 0; i < len; i++) {
                key[i] = payload[i];
            }
            fsmith_send_signal('k');
            break;

        case 'r': {
            counter++;
            // Little-endian and without padding, as the host unpacks it.
            const uint8_t reply[5] = {
                (uint8_t)counter,
                (uint8_t)(counter >> 8),
                (uint8_t)(counter >> 16),
                (uint8_t)(counter >> 24),
                key[0],
            };
            fsmith_send_packet('r', reply, sizeof(reply));
            fsmith_wait_ack('r');
            break;
        }

        default:
            break;
        }
    }
}
