# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Testbench for Langer BPS 202 Device."""

import sys

from faultsmith.devices.langer_bps_202 import (
    LangerBPS202,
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


bps202 = LangerBPS202()
# Connect
assert not bps202.is_connected
bps202.connect()
assert bps202.is_connected


print("firmware vesion: ", bps202._get_firmware_id())
print("hardware vesion: ", bps202._get_hardware_id())
print("serial number: ", bps202._get_device_id())
print("class _id: ", bps202._id)
print("class _bps_serial: ", bps202._bps_serial)

print("bps_type: ", bps202._get_bps_type())

print("probe firmware version: ", bps202._get_probe_firmware_version())
print("probe hadware version: ", bps202._get_probe_hardware_version())
print("probe id: ", bps202._get_probe_id())
print("probe serial: ", bps202._get_probe_serial())
print("probe name: ", bps202._get_probe_name())
print("probe table signature: ", bps202._get_probe_table_signature())
print("probe type: ", bps202._get_probe_type())


print("status: ", bps202._get_status())


# print("#################### DEVICE INFO ####################")
# print("device_id: ", bps202._get_device_id())
# print("firmware_id: ", bps202._get_firmware_id())
# print("hardware_id: ", bps202._get_hardware_id())
# print("hv_state: ", bps202._get_hv_state())
# print("probe_state: ", bps202._get_probe_state())
# print("probe_device_id: ", bps202._get_probe_device_id())
# print("probe_firmware_id: ", bps202._get_probe_firmware_id())
# print("probe_serial: ", bps202._get_probe_serial())
# print("###################################################")


# print("#################### EMFI INJECTOR BASE METHODS #####################")
# bps202.disarm()
# print("Voltage Range: ", bps202.voltage_range)
# print("Voltage: ", end="")
# bps202.voltage = 100
# assert bps202.voltage == 100
# bps202.voltage = 200
# assert bps202.voltage == 200
# print("OK")

# print("Arming: ", end="")
# bps202.disarm()
# assert not bps202.is_armed
# bps202.arm()
# assert bps202.is_armed
# print("OK")

# print("Pulse Polarity: ", end="")
# bps202.pulse_polarity = 0
# assert bps202.pulse_polarity == 0
# bps202.pulse_polarity = 1
# assert bps202.pulse_polarity == 1
# print("OK")

# print("#################### TRIGGER MODES ####################")
# print("Single trigger mode")
# bps202.pulsegen.trigger_mode = BPS202TriggerMode.BPS_SINGLE_TRIGGER
# assert bps202.pulsegen.trigger_mode == BPS202TriggerMode.BPS_SINGLE_TRIGGER
# print("No pulses should be emitted and Sync light should be yellow.")
# print("Press any key to continue")
# input()

# print("Continuous trigger mode")
# bps202.pulsegen.trigger_mode = BPS202TriggerMode.CONTINUOUS
# assert bps202.pulsegen.trigger_mode == BPS202TriggerMode.CONTINUOUS
# print("Pulses should be emitted and Sync light should be off.")
# print("Press any key to continue")
# input()

# # Constants for adjustments
# VOLTAGE_STEP = 50
# DISTANCE_STEP = 10.0  # nanoseconds

# print("\n--- Interactive Control Mode ---")
# print("[+] / [-] : Adjust Voltage")
# print("[1] / [2] : Single / Double Pulse Mode")
# print("[[] / []] : Decrease / Increase Pulse Distance")
# print("[q]       : Exit")
# print("--------------------------------\n")

# while True:
#     # Retrieve current state for display
#     current_mode = bps202.pulsegen.trigger_mode
#     current_dist = getattr(bps202.pulsegen, "pulse_distance", 0.0)

#     print(
#         f"\rV: {bps202.voltage}V | Mode: {current_mode.name} | Dist: {current_dist}ns    ",
#         end="",
#         flush=True,
#     )

#     key = get_key()
#     if key == "+":
#         new_voltage = bps202.voltage + VOLTAGE_STEP
#         if new_voltage <= bps202.voltage_range[1]:
#             bps202.voltage = new_voltage
#     elif key == "-":
#         new_voltage = bps202.voltage - VOLTAGE_STEP
#         if new_voltage >= bps202.voltage_range[0]:
#             bps202.voltage = new_voltage
#     elif key == "1":
#         bps202.pulsegen.num_pulses = 1
#     elif key == "2":
#         bps202.pulsegen.num_pulses = 2
#     elif key == ".":
#         # Increment pulse distance if the property exists
#         new_dist = current_dist + DISTANCE_STEP
#         if new_dist <= bps202.pulsegen._capabilities.max_pulse_distance:
#             bps202.pulsegen.pulse_distance = new_dist
#     elif key == ",":
#         # Decrement pulse distance
#         new_dist = current_dist - DISTANCE_STEP
#         if new_dist >= bps202.pulsegen._capabilities.min_pulse_distance:
#             bps202.pulsegen.pulse_distance = new_dist
#     elif key == "q":
#         print("\nExiting...")
#         break

#     # Small debounce to prevent accidental double-taps
#     time.sleep(0.05)


# bps202.disconnect()
