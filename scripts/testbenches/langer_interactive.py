# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Interactive terminal testbench for Langer BPS 204 EMFI injector.

Run directly from the repository root::

    uv run python scripts/testbenches/langer_interactive.py
"""

import sys
import time

from faultsmith.devices.langer_bps_204 import LangerBPS204
from faultsmith.drivers.signal_generation import trigger_modes

VOLTAGE_STEP = 50
DISTANCE_STEP = 10.0  # nanoseconds


def get_key() -> str:
    """Read a single keypress without requiring the Enter key.

    Returns:
        The pressed key as a lowercase single character.
    """
    if sys.platform == "win32":
        import msvcrt

        return msvcrt.getch().decode("utf-8").lower()  # type: ignore[attr-defined]

    import termios
    import tty

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        ch = sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    return ch.lower()


def run_interactive_bps204() -> None:
    """Connect to a Langer BPS 204 and start an interactive control loop."""
    bps204 = LangerBPS204()
    bps204.connect()
    try:
        bps204.disarm()
        bps204.pulsegen.trigger_mode = trigger_modes.Continuous(frequency=10.0)

        print("\n--- Interactive Langer BPS 204 Control ---")
        print("[+] / [-] : Adjust Voltage")
        print("[a] / [d] : Arm / Disarm")
        print("[1] / [2] : Single / Double Pulse Mode")
        print("[,] / [.] : Decrease / Increase Pulse Distance")
        print("[q]       : Exit")
        print("------------------------------------------\n")

        while True:
            current_mode = bps204.pulsegen.trigger_mode
            current_dist = getattr(bps204.pulsegen, "pulse_distance", 0.0)
            if isinstance(current_dist, list):
                current_dist = current_dist[0]

            print(
                f"\rV: {bps204.voltage}V | Armed: {bps204.is_armed} | "
                f"Mode: {type(current_mode).__name__} | Dist: {current_dist:.1f}ns    ",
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
            elif key == "a":
                bps204.arm()
            elif key == "d":
                bps204.disarm()
            elif key == "1":
                bps204.pulsegen.num_pulses = 1
            elif key == "2":
                bps204.pulsegen.num_pulses = 2
            elif key == ".":
                new_dist = current_dist + DISTANCE_STEP
                if (
                    bps204.pulsegen._capabilities.max_pulse_distance is not None
                    and new_dist <= bps204.pulsegen._capabilities.max_pulse_distance
                ):
                    bps204.pulsegen.pulse_distance = new_dist
            elif key == ",":
                new_dist = current_dist - DISTANCE_STEP
                if (
                    bps204.pulsegen._capabilities.min_pulse_distance is not None
                    and new_dist >= bps204.pulsegen._capabilities.min_pulse_distance
                ):
                    bps204.pulsegen.pulse_distance = new_dist
            elif key == "q":
                print("\nExiting...")
                break

            time.sleep(0.05)
    finally:
        try:
            bps204.disarm()
        finally:
            bps204.disconnect()


if __name__ == "__main__":
    run_interactive_bps204()
