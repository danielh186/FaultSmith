# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

r"""Target-side C sources to compile into the firmware of a device under test.

The sources implement the counterpart of
:class:`~faultsmith.drivers.communication.serial.PacketSerial`. Copy them into a
project with :func:`export`, or reference them in place with :func:`get_include`.

**Option 1: Copy the sources once** by typing this in a terminal, in your firmware dir.
Afterwards they are ordinary files of your project, which you can adapt:

.. code-block:: bash

    python -c "from faultsmith import firmware; firmware.export('fsmith')"

**Option 2: Compile the installed sources**, so that upgrading ``faultsmith`` also
updates them. In a build script such as ``build.sh``:

.. code-block:: bash

    FSMITH=$(python -c "from faultsmith import firmware as f; print(f.get_include())")
    "${CC:-cc}" -I"$FSMITH" main.c "$FSMITH/fsmith_packetserial.c" -o firmware

In a ``Makefile``, add these lines to your existing variables:

.. code-block:: make

    FSMITH := $(shell python -c \
        "from faultsmith import firmware as f; print(f.get_include())")
    CFLAGS += -I$(FSMITH)
    SRCS += $(FSMITH)/fsmith_packetserial.c

See :ref:`target-firmware` for the functions the sources provide.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

#: Source files shipped for the PacketSerial protocol.
_SOURCES: tuple[str, ...] = (
    "fsmith_packetserial.h",
    "fsmith_packetserial.c",
    "example_main.c",
)


def get_include() -> Path:
    """Return the directory holding the PacketSerial C sources.

    Use it to add the installed sources to a build, so that upgrading
    ``faultsmith`` also updates the firmware side of the protocol.

    Returns:
        Directory containing ``fsmith_packetserial.h`` and
        ``fsmith_packetserial.c``.

    Examples:
        >>> from faultsmith import firmware
        >>> (firmware.get_include() / "fsmith_packetserial.h").is_file()
        True
    """
    return Path(__file__).resolve().parent / "packetserial"


def export(
    destination: str | os.PathLike[str], *, overwrite: bool = False
) -> list[Path]:
    """Copy the PacketSerial C sources and the example into ``destination``.

    Args:
        destination: Target directory, created if it does not exist.
        overwrite: Whether to replace files that already exist. Defaults to
            ``False``.

    Returns:
        Paths of the written files.

    Raises:
        FileExistsError: If a file already exists and ``overwrite`` is ``False``.
            Nothing is copied in this case.
    """
    target_dir = Path(destination)
    targets = [target_dir / name for name in _SOURCES]

    existing = [str(path) for path in targets if path.exists()]
    if existing and not overwrite:
        raise FileExistsError(f"Refusing to overwrite: {', '.join(existing)}")

    target_dir.mkdir(parents=True, exist_ok=True)
    source_dir = get_include()
    for target in targets:
        shutil.copyfile(source_dir / target.name, target)
    return targets


__all__ = ["export", "get_include"]
