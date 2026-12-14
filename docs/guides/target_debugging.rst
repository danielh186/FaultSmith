.. _target-debugging:

================
Target Debugging
================

:mod:`faultsmith.drivers.debugging` controls a target microcontroller through
`OpenOCD <https://openocd.org>`_ 0.12 or newer: halt, resume and reset it,
access registers, memory and breakpoints, program flash and detect resets.

Connecting
==========

:class:`~faultsmith.drivers.debugging.openocd_server.OpenOCDServer` runs the
OpenOCD process, :class:`~faultsmith.drivers.debugging.openocd.OpenOCD` talks
to it. Give the client a server to have both started and stopped together:

.. code-block:: python

    from faultsmith.drivers.debugging import OpenOCD, OpenOCDServer

    server = OpenOCDServer(["-f", "board/esp32c6-builtin.cfg"])
    with OpenOCD(server=server) as target:
        target.halt()
        pc = target.read_register("pc")
        target.resume()

Without a server, ``OpenOCD()`` connects to one that is already running on
port 6666.

A server started by :class:`~faultsmith.drivers.debugging.openocd_server.OpenOCDServer`
serves only the Tcl port. Pass ``gdb_port`` or ``telnet_port`` to also attach GDB
or a telnet console, for example ``OpenOCDServer(args, gdb_port=3333)``. For a
second board at the same time, give its server another ``tcl_port`` and select
each debug adapter in ``args``, for example with ``adapter serial``.

OpenOCD needs access to the USB debug probe. On Linux, a
``LIBUSB_ERROR_ACCESS`` in the startup error means the udev rules shipped with
OpenOCD are not installed:

.. code-block:: console

    $ sudo cp <prefix>/share/openocd/contrib/60-openocd.rules /etc/udev/rules.d/
    $ sudo udevadm control --reload-rules
    $ sudo udevadm trigger

The command is run without a shell. For installations that need an activated
environment, such as ESP-IDF, pass the binary and its script directory:

.. code-block:: python

    from pathlib import Path

    from faultsmith.drivers.debugging import OpenOCDServer

    prefix = Path.home() / ".espressif/tools/openocd-esp32/<version>/openocd-esp32"
    server = OpenOCDServer(
        ["-f", "board/esp32c6-builtin.cfg"],
        executable=str(prefix / "bin/openocd"),
        env={"OPENOCD_SCRIPTS": str(prefix / "share/openocd/scripts")},
    )

Detecting resets
================

A fault often resets the target. Clear the record, inject, then check:

.. code-block:: python

    target.clear_reset()
    inject_fault()
    if target.check_reset(timeout=2.0):
        ...

:meth:`~faultsmith.drivers.debugging.openocd.OpenOCD.check_reset` raises
:class:`~faultsmith.drivers.debugging.common.DebugError` when the target cannot
be queried, so a lost debug link never looks like "no reset". Resets caused by
``reset()``, flashing or any other ``reset`` command given to OpenOCD are not
reported.

Detection uses the messages OpenOCD logs and, for RISC-V and Cortex-M targets,
the reset status register. Other architectures rely on the messages alone.

A crash is not always a reset. ESP-IDF, for example, stops at a breakpoint
instead of rebooting when a debugger is attached, so a campaign should also
check the state:

.. code-block:: python

    if target.check_reset(timeout=2.0):
        outcome = "reset"
    elif target.is_halted:
        outcome = "crashed"

.. note::

   Reset detection has been verified on an ESP32-C3 (software restart, deep
   sleep wake-up, external reset line and software reset register). The
   Cortex-M path is only tested against a simulated OpenOCD.

While connected, OpenOCD's background polling is off, so that it does not
consume the reset flags. It is restored on disconnect.

Flashing
========

.. code-block:: python

    target.program_flash("bootloader.bin", address=0x0)
    target.program_flash("app.bin", address=0x10000)
    target.reset()

:meth:`~faultsmith.drivers.debugging.openocd.OpenOCD.program_flash` uses
OpenOCD's ``program`` command and verifies by default: raw binaries with
``flash verify_bank``
(:meth:`~faultsmith.drivers.debugging.openocd.OpenOCD.verify_flash`), other
images with ``program``'s ``verify`` option. Raw binaries need an ``address``.
ELF, HEX and S-record files carry their load addresses and are rejected with one.

On chips that map flash into the address space at run time, such as the ESP32
family, pass raw binaries with their flash offsets. An ELF file is reported as
programmed there but written incorrectly. In Espressif's OpenOCD build
``0.12.0-esp32-20260304``, ``program``'s ``verify`` option also crashes the
server on an ESP32-C3; raw binaries are not affected.

Target behaviour to expect
==========================

Observed on an ESP32-C3:

* Use hardware breakpoints for code in flash. A software breakpoint there is
  accepted and then crashes the firmware.
* Reading or writing an unmapped address can succeed and return zeros.
* Registers can only be accessed while the target is halted.
* 64-bit memory access is not supported.

Errors
======

Every failed command raises ``DebugError``, a subclass of :class:`OSError`.
A missing reply raises :class:`TimeoutError` and closes the connection, because
a late reply would be taken for the next one; call ``connect()`` again.
