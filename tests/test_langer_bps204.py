# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Testbench for Langer BPS 204 Device."""

import sys
import time

from faultsmith.devices.langer_bps_204 import (
    BPS204TriggerMode,
    LangerBPS204,
)


def get_key() -> str:
    """Reads a single keypress without requiring the Enter key.

    Returns:
        str: The pressed ey as single char
    """
    # Windows implementation
    if sys.platform == "win32":
        import msvcrt

        return msvcrt.getch().decode("utf-8").lower()

    # Linux and macOS implementation
    else:
        import termios
        import tty

        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        try:
            tty.setraw(sys.stdin.fileno())
            ch = sys.stdin.read(1)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
        return ch.lower()


bps204 = LangerBPS204()
# Connect
assert not bps204.is_connected
bps204.connect()
assert bps204.is_connected


print("#################### DEVICE INFO ####################")
print("device_id: ", bps204._get_device_id())
print("firmware_id: ", bps204._get_firmware_id())
print("hardware_id: ", bps204._get_hardware_id())
print("hv_state: ", bps204._get_hv_state())
print("probe_state: ", bps204._get_probe_state())
print("probe_device_id: ", bps204._get_probe_device_id())
print("probe_firmware_id: ", bps204._get_probe_firmware_id())
print("probe_serial: ", bps204._get_probe_serial())
print("###################################################")


print("#################### EMFI INJECTOR BASE METHODS #####################")
bps204.disarm()
print("Voltage Range: ", bps204.voltage_range)
print("Voltage: ", end="")
bps204.voltage = 100
assert bps204.voltage == 100
bps204.voltage = 200
assert bps204.voltage == 200
print("OK")

print("Arming: ", end="")
bps204.disarm()
assert not bps204.is_armed
bps204.arm()
assert bps204.is_armed
print("OK")

print("Pulse Polarity: ", end="")
bps204.pulse_polarity = 0
assert bps204.pulse_polarity == 0
bps204.pulse_polarity = 1
assert bps204.pulse_polarity == 1
print("OK")

print("#################### TRIGGER MODES ####################")
print("Single trigger mode")
bps204.pulsegen.trigger_mode = BPS204TriggerMode.BPS_SINGLE_TRIGGER
assert bps204.pulsegen.trigger_mode == BPS204TriggerMode.BPS_SINGLE_TRIGGER
print("No pulses should be emitted and Sync light should be yellow.")
print("Press any key to continue")
input()

print("Continuous trigger mode")
bps204.pulsegen.trigger_mode = BPS204TriggerMode.CONTINUOUS
assert bps204.pulsegen.trigger_mode == BPS204TriggerMode.CONTINUOUS
print("Pulses should be emitted and Sync light should be off.")
print("Press any key to continue")
input()

# Constants for adjustments
VOLTAGE_STEP = 50
DISTANCE_STEP = 10.0  # nanoseconds

print("\n--- Interactive Control Mode ---")
print("[+] / [-] : Adjust Voltage")
print("[1] / [2] : Single / Double Pulse Mode")
print("[[] / []] : Decrease / Increase Pulse Distance")
print("[q]       : Exit")
print("--------------------------------\n")

while True:
    # Retrieve current state for display
    current_mode = bps204.pulsegen.trigger_mode
    current_dist = getattr(bps204.pulsegen, "pulse_distance", 0.0)

    print(
        f"\rV: {bps204.voltage}V | Mode: {current_mode.name} | Dist: {current_dist}ns    ",
        end="",
        flush=True,
    )

    key = get_key()
    if key == "+":
        new_voltage = bps204.voltage + VOLTAGE_STEP
        if new_voltage <= bps204.voltage_range[1]:
            bps204.voltage = new_voltage
    elif key == "-":
        new_voltage = bps204.voltage - VOLTAGE_STEP
        if new_voltage >= bps204.voltage_range[0]:
            bps204.voltage = new_voltage
    elif key == "1":
        bps204.pulsegen.num_pulses = 1
    elif key == "2":
        bps204.pulsegen.num_pulses = 2
    elif key == ".":
        # Increment pulse distance if the property exists
        new_dist = current_dist + DISTANCE_STEP
        if new_dist <= bps204.pulsegen._capabilities.max_pulse_distance:
            bps204.pulsegen.pulse_distance = new_dist
    elif key == ",":
        # Decrement pulse distance
        new_dist = current_dist - DISTANCE_STEP
        if new_dist >= bps204.pulsegen._capabilities.min_pulse_distance:
            bps204.pulsegen.pulse_distance = new_dist
    elif key == "q":
        print("\nExiting...")
        break

    # Small debounce to prevent accidental double-taps
    time.sleep(0.05)


bps204.disconnect()
