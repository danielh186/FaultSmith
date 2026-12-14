# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Serial port discovery for the connection bar."""

from __future__ import annotations

import glob
import os
from collections.abc import Sequence

#: Directory holding stable, human-readable serial device links.
BY_ID_DIR: str = "/dev/serial/by-id"

#: Glob patterns for serial devices without a ``by-id`` link.
TTY_PATTERNS: tuple[str, ...] = ("/dev/ttyACM*", "/dev/ttyUSB*")


def list_serial_ports(
    by_id_dir: str = BY_ID_DIR, patterns: Sequence[str] = TTY_PATTERNS
) -> list[str]:
    """List serial ports, preferring stable ``by-id`` links.

    Args:
        by_id_dir: Directory of persistent device links.
        patterns: Glob patterns for further device nodes.

    Returns:
        Port paths, each physical device listed once.
    """
    try:
        ports = sorted(os.path.join(by_id_dir, name) for name in os.listdir(by_id_dir))
    except FileNotFoundError:
        ports = []

    seen = {os.path.realpath(port) for port in ports}
    for pattern in patterns:
        for path in sorted(glob.glob(pattern)):
            if os.path.realpath(path) not in seen:
                seen.add(os.path.realpath(path))
                ports.append(path)
    return ports
