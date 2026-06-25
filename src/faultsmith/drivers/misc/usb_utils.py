import os
import subprocess
from dataclasses import dataclass, field, fields
from typing import Optional


@dataclass
class USBDeviceInfo:
    """Container for USB hardware metadata and topology."""

    sysfs_path: Optional[str] = None
    idVendor: Optional[str] = None
    idProduct: Optional[str] = None
    serial: Optional[str] = None
    manufacturer: Optional[str] = None
    product: Optional[str] = None
    speed: Optional[str] = None
    busnum: Optional[str] = None
    devnum: Optional[str] = None
    version: Optional[str] = None
    bMaxPower: Optional[str] = None
    bNumInterfaces: Optional[str] = None
    interfaces: list[str] = field(default_factory=list)


def get_device_info_by_usb_port(hub_path: str, port_num: str) -> USBDeviceInfo:
    """Extract key hardware and descriptive metadata for a USB device.

    Args:
        hub_path (str): The hub identifier (e.g., '5').
        port_num (str): The port number (e.g., '2').

    Returns:
        dict: A dictionary containing IDs, descriptors, and interface list.
    """
    device_dir = get_sysfs_path_by_usb_port(hub_path, port_num)

    info = USBDeviceInfo(sysfs_path=device_dir)

    # Populate dataclass with device info from sysfs
    for f in fields(info):
        # Skip the path (already set) and interfaces (calculated below)
        if f.name in ["sysfs_path", "interfaces"]:
            continue

        attr_path = os.path.join(device_dir, f.name)
        if os.path.exists(attr_path):
            try:
                with open(attr_path) as file_handle:
                    setattr(info, f.name, file_handle.read().strip())
            except OSError:
                continue

    # Identify logical interfaces (e.g., '5-2:1.0')
    device_name = os.path.basename(device_dir)
    info.interfaces = sorted(
        [
            item
            for item in os.listdir(device_dir)
            if ":" in item and item.startswith(device_name)
        ]
    )

    return info


# ---------------------------------------------------------------------------- #
#               Find USB port Tuple[hub_path: str, port_num: str]              #
# ---------------------------------------------------------------------------- #
def find_usb_port_by_device_info(
    search_criteria: USBDeviceInfo,
) -> tuple[str, str] | None:
    """Search for a USB device where all non-None attributes match the search_criteria.

    Args:
        search_criteria (USBDeviceInfo): An object with some fields populated.

    Returns:
        tuple[str, str] | None: (hub_path, port_num) of the first match, or None.
    """
    usb_devices_path = "/sys/bus/usb/devices/"
    if not os.path.exists(usb_devices_path):
        raise FileNotFoundError(
            "USB devices directory '/sys/bus/usb/devices/' does not exist."
        )

    for dev_name in os.listdir(usb_devices_path):
        # Skip interface endpoints (e.g., '1-1:1.0') to focus on devices
        if ":" in dev_name:
            continue

        # Parse the dev_name (e.g., '5-2') to get info for comparison
        # We reuse your existing parsing logic to keep things consistent
        try:
            hub_path, port_num = _parse_hub_and_port(dev_name)
            current_info = get_device_info_by_usb_port(hub_path, port_num)
        except (ValueError, FileNotFoundError):
            continue

        if not current_info:
            continue

        # Check all criteria directly against the current device
        match_found = True
        for f in fields(search_criteria):
            target_val = getattr(search_criteria, f.name)

            # Skip if we don't care about this field or it is the sysfs path
            if target_val is None or f.name == "sysfs_path":
                continue

            # Skip empty interface lists (don't treat them as a filter)
            if f.name == "interfaces" and not target_val:
                continue

            # If any populated field doesn't match, this isn't our device
            if target_val != getattr(current_info, f.name):
                match_found = False
                break

        if match_found:
            return hub_path, port_num

    return None


def find_usb_port_by_busdev(bus_num: int, dev_num: int) -> tuple[str, str]:
    """Locate USB hub path and port number using logical bus and device IDs.

    Converts logical IDs (from `lsusb`) into a physical device node path
    and resolves its location within the USB topology.
    This is more efficient than using find_usb_port_by_device_info because it does not
    have to iterate over USB devices in the sysfs.

    Args:
        bus_num (int): The USB bus number assigned by the kernel. This corresponds
            to the 'Bus' field in `lsusb` output.
        dev_num (int): The USB device number assigned during enumeration. This
            corresponds to the 'Device' field in `lsusb` output.

    Returns:
        tuple[str, str]: A tuple of (hub_path, hub_port_num).

    Raises:
        ValueError: If the device node does not exist in `/dev/bus/usb/`.
    """
    dev_path = get_devfs_path_by_busdev(bus_num, dev_num)

    if not os.path.exists(dev_path):
        raise ValueError(f"USB device {bus_num}:{dev_num} not found")

    return find_usb_port_by_devfs_path(dev_path)


def find_usb_port_by_devfs_path(dev_path: str) -> tuple[str, str]:
    """Find USB hub path and port number by devfs path.

    The hub_path and hub_port_num can be used with uhubctl for power switching
    (if the USB hub supports it).

    Args:
        dev_path (str): Devfs path of the USB device

    Raises:
        ValueError: If the device path or format is invalid.
        RuntimeError: If udevadm fails to retrieve the sysfs path.

    Returns:
        tuple[str, str]: (hub_path, hub_port_num)
    """
    # Get sysfs path using udevadm
    try:
        usb_rel_path = subprocess.check_output(
            ["udevadm", "info", "-q", "path", "-n", dev_path], text=True
        ).strip()
    except subprocess.CalledProcessError:
        raise RuntimeError(f"Could not get sysfs path for {dev_path}\n") from None

    # Walk up until we find a directory with idVendor
    device_dir = "/sys" + usb_rel_path
    while not os.path.exists(os.path.join(device_dir, "idVendor")):
        new_dir = os.path.dirname(device_dir)
        if new_dir == device_dir:
            raise ValueError(f"Could not find idVendor for {dev_path}")
        device_dir = new_dir

    return _parse_hub_and_port(os.path.basename(device_dir))


def find_usb_port_by_tty(tty: str) -> tuple[str, str]:
    """Find USB hub path and port number by tty.

    Find the USB hub_path and hub_port_num of a USB device by it's tty path.
    Allows passing full path (`/dev/tty3`) or just the tty (`tty3`).
    The hub_path and hub_port_num can be used with uhubctl for power switching
    (if the USB hub supports it).

    Args:
        tty (str): Path of the tty device

    Returns:
        tuple[str, str]: (hub_path, hub_port_num)
    """
    if not tty.startswith("/dev/tty"):
        tty = f"/dev/{tty}"

    return find_usb_port_by_devfs_path(tty)


# ---------------------------------------------------------------------------- #
#                         Find TTY path ("/dev/ttyXXX")                        #
# ---------------------------------------------------------------------------- #
def find_tty_by_usb_port(hub_path: str, port_num: str) -> str | None:
    """Find the TTY device path (e.g., /dev/ttyUSB0) by physical USB port.

    Returns:
        str | None: Path to the TTY device or None if no TTY interface exists.
    """
    sysfs_dir = get_sysfs_path_by_usb_port(hub_path, port_num)

    # We walk the device directory to find subdirectories starting with 'tty'
    # This accounts for ttyUSB, ttyACM, and other serial class drivers
    for _root, dirs, _ in os.walk(sysfs_dir):
        for d in dirs:
            if d.startswith("tty") and d != "tty":
                # Check for the actual device in /dev
                tty_path = os.path.join("/dev", d)
                if os.path.exists(tty_path):
                    return tty_path
    return None


def find_tty_by_id(serial_id: str) -> str:
    """Find the devfs path of a device by it's serial_id.

    Substring matching is used (check if one of the files in `/dev/serial/by-id`
    CONTAINS serial_id parameter)

    Args:
        serial_id (str): _description_

    Raises:
        ValueError: Multiple devices match the passed `serial_id` substring
        FileNotFoundError: Could not find a connected device that matches the
        passed `serial_id` substring.

    Returns:
        str: Path to tty device (/dev/tty...)
    """
    by_id_path = "/dev/serial/by-id"
    if not os.path.exists(by_id_path):
        raise FileNotFoundError(
            "Serial ID directory '/dev/serial/by-id/' does not exist."
        )

    # Manual pattern matching
    matches = []
    for name in os.listdir(by_id_path):
        if serial_id in name:  # substring match
            full_path = os.path.join(by_id_path, name)
            matches.append(os.path.realpath(full_path))

    if not matches:
        raise FileNotFoundError(
            f"No device found with serial ID containing '{serial_id}'."
        )
    elif len(matches) > 1:
        raise ValueError(
            f"Multiple devices match serial ID '{serial_id}' ({', '.join(matches)})."
            " Please pass the tty device or exact serial id!"
        )

    return matches[0]


def find_busdev_by_usb_port(hub_path: str, port_num: str) -> tuple[int, int]:
    """Find logical bus and device numbers by physical USB port.

    Args:
        hub_path (str): The hub identifier (e.g., '1' or '1-1.2').
        port_num (str): The port number on that hub.

    Returns:
        tuple[int, int]: (bus_num, dev_num)
    """
    sysfs_dir = get_sysfs_path_by_usb_port(hub_path, port_num)

    with open(os.path.join(sysfs_dir, "busnum")) as f:
        bus_num = int(f.read().strip())
    with open(os.path.join(sysfs_dir, "devnum")) as f:
        dev_num = int(f.read().strip())

    return bus_num, dev_num


def get_devfs_path_by_busdev(bus_num: int, dev_num: int) -> str:
    """Find the character device path (/dev/bus/usb/...) by physical port.

    Maps physical hardware topology to a logical character device node. This
    path allows direct interaction with the USB device through the kernel
    device interface.

    Args:
        bus_num (int): The logical bus number
        dev_num (int): The logical device number

    Returns:
        str: The absolute path to the device node (e.g., '/dev/bus/usb/001/005').
    """
    return f"/dev/bus/usb/{bus_num:03d}/{dev_num:03d}"


def get_sysfs_path_by_usb_port(hub_path: str, port_num: str) -> str:
    """Construct the sysfs directory path for a USB device using physical topology.

    This internal helper translates hub paths and port numbers into the unique
    directory names used by the Linux kernel. It handles the specific naming
    convention where root hub connections use a dash separator while downstream
    nested ports utilize a dot instead.

    Args:
        hub_path (str): The parent hub identifier (e.g., '1' for a root hub
            or '1-1' for an external hub).
        port_num (str): The physical port number where the device is connected.

    Returns:
        str: The absolute path to the device's sysfs directory.

    Raises:
        FileNotFoundError: If the device cannot be found at the calculated
            location, indicating it may have been disconnected or the
            path is invalid.
    """
    usb_devices_path = "/sys/bus/usb/devices/"
    if not os.path.exists(usb_devices_path):
        raise FileNotFoundError(
            "USB devices directory '/sys/bus/usb/devices/' does not exist."
        )

    # Root hubs use '-', nested hubs use '.'
    # Example: hub '1', port '1' -> '1-1'
    # Example: hub '1-1', port '2' -> '1-1.2'
    sep = "." if ("-" in hub_path or "." in hub_path) else "-"
    dev_name = f"{hub_path}{sep}{port_num}"
    sysfs_path = os.path.join(usb_devices_path, dev_name)

    if not os.path.exists(sysfs_path):
        raise FileNotFoundError(
            f"No USB device found at hub {hub_path} port {port_num}"
        )
    return sysfs_path


def _parse_hub_and_port(device_name: str) -> tuple[str, str]:
    """Extract usb hub path and port number from a sysfs device name.

    In the Linux kernel, USB devices are named based on their physical topology.
    This function decodes those names into a format that distinguishes the
    upstream controller/hub from the final port connection.

    The parsing logic handles two primary naming conventions:
    1. **Nested Hubs**: Format like `1-1.2.4` where the final digit (`4`) is
        the port and the preceding string (`1-1.2`) is the hub path.
    2. **Root Hubs**: Format like `1-1` where the last digit (`1`) is the
        port and the first digit (`1`) is the bus/hub.

    Args:
        device_name (str): The basename of the sysfs device directory under
            ``/sys/bus/usb/devices/``. Examples include "1-1", "2-1.3", or "1-1.2.4".

    Returns:
        tuple[str, str]: A tuple of (hub_path, hub_port_num).
            - hub_path: The string identifying the hub or bus.
            - hub_port_num: The specific port number on that hub.

    Raises:
        ValueError: If the `device_name` does not follow the expected
            `<hub>-<port>` or `<hub>-<sub>.<port>` format.

    Example:
        >>> _parse_hub_and_port("1-1.2.4")
        ('1-1.2', '4')
        >>> _parse_hub_and_port("1-1")
        ('1', '1')
    """
    parts = device_name.split(".")

    if len(parts) > 1:
        # Normal case (format: <hub>-<sub>.<port>)
        hub_port_num = parts[-1]
        hub_path = ".".join(parts[:-1])
    elif "-" in device_name:
        # Shortest case (format: <hub>-<port>)
        hub_path, hub_port_num = device_name.rsplit("-", 1)
    else:
        raise ValueError(
            f"Unexpected device name format `{device_name}` "
            "(expected <hub>-<port> or <hub>-<sub>.<port>)"
        )
    return hub_path, hub_port_num
