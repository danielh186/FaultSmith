// Copyright (c) 2026 Daniel Hahn, All Rights Reserved

// Test firmware: the HIL tests break at faultsmith_tick() and watch the
// counter to prove that freshly programmed flash is executing.

#include <stdint.h>
#include <stdio.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

volatile uint32_t faultsmith_counter;

__attribute__((noinline)) void faultsmith_tick(void)
{
    faultsmith_counter++;
}

void app_main(void)
{
    puts("faultsmith HIL test firmware");
    for (;;) {
        faultsmith_tick();
        vTaskDelay(pdMS_TO_TICKS(10));
    }
}
