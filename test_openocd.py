#!/usr/bin/env python3
import logging
import time

from faultsmith.drivers.debugging.openocd import OpenOCD

logging.basicConfig(level=logging.INFO)

ESP_USB_LOCATION = "1-6.4.4"

# Set these to the addresses printed by the ESP-IDF test program (test_jtag.c)
KNOWN_DATA_ADDRESS = 0x00000000
WRITE_VAR_ADDRESS = 0x00000000


def main() -> None:
    # Example 1: Connecting to an existing OpenOCD server (make sure one is running!)
    # driver = OpenOCD(host="127.0.0.1", port=6666)

    # Example 2: Managing the OpenOCD background process
    # Replace with the appropriate board config for your ESP32 or other target
    openocd_cmd = (
        "source ~/.espressif/tools/activate_idf_v6.0.1.sh && "
        f"exec openocd -c 'adapter usb location {ESP_USB_LOCATION}' -f board/esp32c6-builtin.cfg"
    )

    driver = OpenOCD(host="127.0.0.1", port=6666, openocd_cmd=openocd_cmd)

    print("Connecting to OpenOCD...")
    driver.connect()

    try:
        print("Halting target...")
        driver.halt()
        driver.wait_for_halt(timeout_ms=2000)

        # Read the Program Counter (PC)
        pc = driver.read_register("pc")
        print(f"Target Halted. Program Counter (PC): {hex(pc)}")

        # Step execution
        print("Stepping one instruction...")
        driver.step()
        time.sleep(0.5)

        # Read PC again
        pc = driver.read_register("pc")
        print(f"New Program Counter (PC): {hex(pc)}")

        # Test Memory Read
        if KNOWN_DATA_ADDRESS != 0x00000000:
            print("\n--- Memory Read Test ---")
            print(f"Reading 4 words (16 bytes) from {hex(KNOWN_DATA_ADDRESS)}...")
            read_bytes = driver.read_memory(KNOWN_DATA_ADDRESS, 4, width=32)
            print(f"Raw bytes received: {read_bytes.hex()}")

            import struct

            words = struct.unpack("<4I", read_bytes)
            print("Decoded words:")
            for i, w in enumerate(words):
                print(f"  Word {i}: {hex(w)}")

        # Test Memory Write
        if WRITE_VAR_ADDRESS != 0x00000000:
            print("\n--- Memory Write Test ---")
            new_value = 0xAABBCCDD
            print(f"Writing {hex(new_value)} to {hex(WRITE_VAR_ADDRESS)}...")
            import struct

            write_data = struct.pack("<I", new_value)
            driver.write_memory(WRITE_VAR_ADDRESS, write_data, width=32)
            print(
                "Write successful. Check the ESP32 serial output to see the new value!"
            )

        # Resume execution
        print("Resuming target...")
        driver.resume()

    except Exception as e:
        print(f"Error occurred: {e}")
    finally:
        print("Disconnecting...")
        driver.disconnect()


if __name__ == "__main__":
    main()
