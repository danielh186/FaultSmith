# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Testbench for usb_utils driver."""

from faultsmith.drivers.misc import usb_utils

# Test configuration based on test CP2102 (from dmesg logs)
TEST_CONFIG = {
    "vid": "10c4",
    "pid": "ea60",
    "bus": 3,
    "device": 112,  # Device number from logs
    "tty": "/dev/ttyUSB1",
    "serial_id": "0001",
    "expected_hub": "3-1",  # The upstream hub path
    "expected_port": "4",  # The specific port on that hub
    "sysfs_node": "3-1.4",  # The full topological name
}


def run_usb_utils_testbench() -> None:
    """Testbench."""
    print("--- Starting faultsmith.usb_utils Testbench (11 Functions) ---")
    print(
        f"Target: {TEST_CONFIG['sysfs_node']} (Logical {TEST_CONFIG['bus']}:{TEST_CONFIG['device']})\n"
    )

    # Local aliases for cleaner assertions
    e_hub = TEST_CONFIG["expected_hub"]
    e_port = TEST_CONFIG["expected_port"]
    e_tty = TEST_CONFIG["tty"]
    e_bus = TEST_CONFIG["bus"]
    e_dev = TEST_CONFIG["device"]

    try:
        # 1. PHYSICAL TOPOLOGY & INFORMATION
        print("[Category: Physical Topology]")

        # Test 1: get_sysfs_dir_by_usb_port
        s_dir = usb_utils.get_sysfs_path_by_usb_port(e_hub, e_port)
        print(f"  01. get_sysfs_dir_by_usb_port -> {s_dir}")
        assert TEST_CONFIG["sysfs_node"] in s_dir

        # Test 2: get_device_info_by_usb_port
        info = usb_utils.get_device_info_by_usb_port(e_hub, e_port)
        print(
            f"  02. get_device_info_by_usb_port -> Mfr: {info.manufacturer}, Serial: {info.serial}"
        )
        assert info.serial == TEST_CONFIG["serial_id"]
        assert info.idVendor == TEST_CONFIG["vid"]

        # 2. LOGICAL RESOLUTION (Finding where the OS put the device)
        print("\n[Category: Logical Resolution]")

        # Test 3: find_busdev_by_usb_port
        bus, dev = usb_utils.find_busdev_by_usb_port(e_hub, e_port)
        print(f"  03. find_busdev_by_usb_port -> Bus {bus} Dev {dev}")
        assert (bus, dev) == (e_bus, e_dev)

        # Test 4: find_tty_by_usb_port
        tty = usb_utils.find_tty_by_usb_port(e_hub, e_port)
        print(f"  04. find_tty_by_usb_port -> {tty}")
        assert tty == e_tty

        # Test 5: get_devfs_path_by_busdev
        dev_path = usb_utils.get_devfs_path_by_busdev(e_bus, e_dev)
        print(f"  05. get_devfs_path_by_busdev -> {dev_path}")
        assert f"{e_bus:03d}" in dev_path and f"{e_dev:03d}" in dev_path

        # 3. REVERSE LOOKUPS (Mapping logical nodes back to physical ports)
        print("\n[Category: Reverse Lookups]")

        # Test 6: find_usb_port_by_busdev
        hub_port = usb_utils.find_usb_port_by_busdev(e_bus, e_dev)
        if hub_port is not None:
            hp, pn = hub_port
            print(f"  06. find_usb_port_by_busdev -> Hub {hp}, Port {pn}")
        assert hub_port == (e_hub, e_port)

        # Test 7: find_usb_port_by_devfs_path
        hp, pn = usb_utils.find_usb_port_by_devfs_path(e_tty)
        print(f"  07. find_usb_port_by_devfs_path -> Hub {hp}, Port {pn}")
        assert (hp, pn) == (e_hub, e_port)

        # Test 8: find_usb_port_by_tty
        hp, pn = usb_utils.find_usb_port_by_tty(e_tty)
        print(f"  08. find_usb_port_by_tty -> Hub {hp}, Port {pn}")
        assert (hp, pn) == (e_hub, e_port)

        # 4. IDENTITY & SEARCH ENGINE
        print("\n[Category: Identity & Search]")

        # Test 9: find_usb_port_by_device_info (Search by Serial)
        query = usb_utils.USBDeviceInfo(serial=TEST_CONFIG["serial_id"])
        hub_port = usb_utils.find_usb_port_by_device_info(query)
        if hub_port is not None:
            hp, pn = hub_port
            print(f"  09. find_usb_port_by_device_info -> Hub {hp}, Port {pn}")
        assert hub_port == (e_hub, e_port)

        # Test 10: find_tty_by_id
        tty_id = usb_utils.find_tty_by_id(TEST_CONFIG["serial_id"])
        print(f"  10. find_tty_by_id -> {tty_id}")
        assert tty_id == e_tty

        # 5. INTERNAL LOGIC
        print("\n[Category: Internal Helpers]")

        # Test 11: _parse_hub_and_port
        hp_p, pn_p = usb_utils._parse_hub_and_port(TEST_CONFIG["sysfs_node"])
        print(
            f"  11. _parse_hub_and_port -> Parsed '{TEST_CONFIG['sysfs_node']}' as Hub {hp_p} Port {pn_p}"
        )
        assert (hp_p, pn_p) == (e_hub, e_port)

        print("\n--- TEST SUMMARY: 11/11 FUNCTIONS PASSED ---")

    except AssertionError:
        print(
            "\n[!] FAILURE: Data mismatch. Please check if the device number has changed in dmesg."
        )
    except Exception as e:
        print(f"\n[!] ERROR: {type(e).__name__}: {e}")


if __name__ == "__main__":
    run_usb_utils_testbench()
