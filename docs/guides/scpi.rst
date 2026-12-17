.. _scpi-guide:

===========================
SCPI Instruments & Drivers
===========================

:mod:`faultsmith.drivers.communication.scpi` provides a layered, transport-agnostic
SCPI / IEEE 488.2 stack for controlling standard laboratory instruments such as
oscilloscopes, power supplies, power switches, function generators, and
multimeters.

Architecture
============

FaultSmith separates SCPI support into three layers:

1. **Transports** (:class:`~faultsmith.drivers.communication.scpi.transport.SCPITransport`):
   Own only physical byte/message I/O, framing, timeouts, and buffer clearing.
2. **Protocol client** (:class:`~faultsmith.drivers.communication.scpi.client.SCPIClient`):
   Wraps any transport with thread-safe command/query locking, terminators,
   typed parsers, IEEE 488.2 binary blocks, common commands (``*IDN?``,
   ``*RST``, ``*OPC?``, ``*CLS``), and ``SYST:ERR?`` queue draining.
3. **Device base** (:class:`~faultsmith.devices.abstract.scpi_device.SCPIDevice`):
   Bridges :class:`~faultsmith.devices.abstract.device_base.Device` and
   :class:`~faultsmith.drivers.communication.scpi.client.SCPIClient` with
   ``*IDN?`` verification on ``connect()``, structured logger ownership chains,
   and transport factory mixins for concrete lab instruments.

Choosing a Transport
====================

.. list-table::
   :header-rows: 1
   :widths: 24 22 18 36

   * - Transport
     - Protocol / Link
     - Extra Needed
     - When to Use
   * - :class:`~faultsmith.drivers.communication.scpi.socket_transport.SCPISocketTransport`
     - Raw TCP / LXI socket
     - None (stdlib)
     - Default for LAN instruments exposing a raw SCPI port (typically ``5025``,
       or ``5555`` on Rigol oscilloscopes).
   * - :class:`~faultsmith.drivers.communication.scpi.usbtmc_transport.SCPIUSBTMCTransport`
     - Linux ``/dev/usbtmc*``
     - None (kernel)
     - Default for USBTMC instruments on Linux; integrates with
       :class:`~faultsmith.drivers.misc.usb_utils.USBPort` so it survives USB
       power cycles.
   * - :class:`~faultsmith.drivers.communication.scpi.serial_transport.SCPISerialTransport`
     - Serial / USB-serial
     - None (``pyserial``)
     - Benchtop PSUs, DMMs, or switches exposing SCPI over ``/dev/ttyACM*`` or
       ``/dev/ttyUSB*`` via :class:`~faultsmith.drivers.communication.serial.linux_tty.LinuxTTY`.
   * - :class:`~faultsmith.drivers.communication.scpi.visa_transport.SCPIVISATransport`
     - VXI-11, HiSLIP, GPIB, VISA
     - ``faultsmith[visa]``
     - Instruments requiring VXI-11 (``TCPIP::...::INSTR``), HiSLIP, GPIB,
       vendor VISA libraries, or existing VISA resource strings.

Quick Start with ``SCPIClient``
===============================

Raw TCP / LXI
-------------

.. code-block:: python

    from faultsmith.drivers.communication.scpi import (
        SCPIClient,
        SCPISocketTransport,
    )

    # Port defaults to 5025 (LXI standard); Rigol oscilloscopes use 5555.
    transport = SCPISocketTransport("192.168.2.157", port=5555, timeout=3.0)
    with SCPIClient(transport) as scpi:
        idn = scpi.identify()
        print(idn.manufacturer, idn.model, idn.serial, idn.firmware)

        # IEEE 488.2 definite-length binary block (preserves embedded newlines):
        png_bytes = scpi.query_binary_block(":DISP:DATA? PNG", timeout=5.0)
        scpi.check_errors()

Linux USBTMC
------------

Pass a :class:`~faultsmith.drivers.misc.usb_utils.USBPort` (recommended) so the
active ``/dev/usbtmc*`` device node is re-resolved on every ``connect()`` even
after a power cycle:

.. code-block:: python

    from faultsmith.drivers.communication.scpi import (
        SCPIClient,
        SCPIUSBTMCTransport,
    )
    from faultsmith.drivers.misc.usb_utils import USBPort

    port = USBPort.find(vendor_id="1ab1", product_id="044c")
    with SCPIClient(SCPIUSBTMCTransport(port, timeout=3.0)) as scpi:
        idn = scpi.identify()
        scpi.check_errors()

Linux USBTMC Permissions (``udev``)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

By default on Linux, ``/dev/usbtmc*`` nodes are owned by ``root:root`` with mode
``0600``, which raises :class:`PermissionError` for non-root users. Add a
``udev`` rule to grant access to your user group (for example ``plugdev``):

.. code-block:: console

    $ echo 'SUBSYSTEM=="usbmisc", KERNEL=="usbtmc*", MODE="0660", GROUP="plugdev"' \
        | sudo tee /etc/udev/rules.d/99-usbtmc.rules
    $ sudo udevadm control --reload-rules
    $ sudo udevadm trigger

Unplug and replug the instrument (or re-trigger udev) and confirm your user is
in the ``plugdev`` group.

Serial / USB-Serial
-------------------

Wrap a configured :class:`~faultsmith.drivers.communication.serial.linux_tty.LinuxTTY`
(or any :class:`~faultsmith.drivers.communication.serial.serial_base.SerialInterface`):

.. code-block:: python

    from faultsmith.drivers.communication.scpi import (
        SCPIClient,
        SCPISerialTransport,
    )
    from faultsmith.drivers.communication.serial import LinuxTTY

    tty = LinuxTTY("/dev/ttyUSB0", baudrate=9600, read_timeout=2.0)
    with SCPIClient(SCPISerialTransport(tty), write_terminator=b"\r\n") as scpi:
        idn = scpi.identify()

Optional PyVISA Support (VXI-11 / HiSLIP / GPIB / USB)
======================================================

Install the optional ``visa`` extra (``pyvisa``, pure-Python ``pyvisa-py``, and
``pyusb``) when you need **VXI-11**, **HiSLIP**, **GPIB**, or VISA resource
strings:

.. code-block:: console

    $ uv sync --extra visa
    # or: pip install "faultsmith[visa]"

``pyvisa`` is imported lazily on ``connect()``, so FaultSmith works without it
whenever you use the native TCP, USBTMC, or serial transports.

.. code-block:: python

    from faultsmith.drivers.communication.scpi import (
        SCPIClient,
        SCPIVISATransport,
        list_visa_resources,
    )

    # Discover VISA resources with the pure-Python pyvisa-py backend:
    print(list_visa_resources(backend="@py"))

    # Connect over VXI-11 (LXI) using pyvisa-py (default backend="@py"):
    transport = SCPIVISATransport("TCPIP0::192.168.2.157::inst0::INSTR", timeout=3.0)
    with SCPIClient(transport) as scpi:
        idn = scpi.identify()
        scpi.check_errors()

    # Connect over raw TCP socket via VISA (stream framing handled automatically):
    sock_transport = SCPIVISATransport("TCPIP0::192.168.2.157::5555::SOCKET")

    # Use backend="" to select a system NI-VISA / Keysight / R&S VISA library:
    ni_transport = SCPIVISATransport("GPIB0::12::INSTR", backend="")

Linux Permissions for PyVISA over USB (``USB0::...::INSTR``)
------------------------------------------------------------

On Linux, ``pyvisa-py`` implements USBTMC through ``libusb`` (``pyusb``), which
requires read/write access to the raw ``/dev/bus/usb/*`` device node. Grant
access to your instrument's USB vendor ID (for example ``1ab1`` for Rigol) via
``udev``:

.. code-block:: console

    $ echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="1ab1", MODE="0660", GROUP="plugdev"' \
        | sudo tee /etc/udev/rules.d/99-usbtmc-libusb.rules
    $ sudo udevadm control --reload-rules
    $ sudo udevadm trigger

.. warning::

   On dedicated, single-user lab machines, PyVISA guides sometimes suggest a
   blanket rule without ``ATTR{idVendor}`` so every new USB instrument works
   automatically without editing rules:

   .. code-block:: text

       SUBSYSTEM=="usb", MODE="0660", GROUP="plugdev"

   **Security implication:** this grants raw USB read/write access (including
   detaching kernel drivers) to **every** USB device attached to the host—not
   just lab instruments, but also keyboards, storage drives, webcams, and
   hardware security keys. Do not use a blanket rule on multi-user or
   general-purpose workstations; prefer per-vendor rules or the single
   ``usbmisc`` / ``usbtmc*`` rule with native
   :class:`~faultsmith.drivers.communication.scpi.usbtmc_transport.SCPIUSBTMCTransport`
   above.

.. note::

   When ``pyvisa-py`` opens a ``USB::...::INSTR`` resource on Linux, ``libusb``
   detaches the kernel ``usbtmc`` driver from the interface.
   :meth:`~faultsmith.drivers.communication.scpi.visa_transport.SCPIVISATransport.disconnect`
   automatically reattaches the kernel driver on ``pyvisa-py`` USB sessions,
   restoring ``/dev/usbtmc*`` without replugging (allow a brief moment for
   ``udevd`` to recreate the node). This only happens when the transport is
   properly closed (for example via a ``with`` block or explicit
   ``disconnect()``)—if a process terminates abnormally without disconnecting,
   ``/dev/usbtmc*`` will remain missing until the USB cable is replugged or the
   driver is rebound.
   Native
   :class:`~faultsmith.drivers.communication.scpi.usbtmc_transport.SCPIUSBTMCTransport`
   remains the simplest default for USBTMC on Linux.

Implementing Concrete SCPI Devices
==================================

Subclass :class:`~faultsmith.devices.abstract.scpi_device.SCPIDevice` together
with only the transport factory mixin(s) that the physical instrument supports:

* :class:`~faultsmith.devices.abstract.scpi_device.TCPConnectable` — adds
  ``from_tcp()`` and permits ``"tcp"`` transports.
* :class:`~faultsmith.devices.abstract.scpi_device.USBTMCConnectable` — adds
  ``from_usbtmc()`` (with ``USBPort.find`` auto-discovery) and permits
  ``"usbtmc"`` transports.
* :class:`~faultsmith.devices.abstract.scpi_device.SerialConnectable` — adds
  ``from_serial()`` and permits ``"serial"`` transports.

Every :class:`~faultsmith.devices.abstract.scpi_device.SCPIDevice` also inherits
:meth:`~faultsmith.devices.abstract.scpi_device.SCPIDevice.from_visa` so any
device can be opened via a VISA resource string when ``faultsmith[visa]`` is
installed. Passing an unsupported native transport directly to ``__init__``
raises :class:`TypeError`:

.. testcode::

    from typing import ClassVar, override

    from faultsmith.core import DeviceError
    from faultsmith.devices.abstract import (
        SCPIDevice,
        TCPConnectable,
        USBTMCConnectable,
    )
    from faultsmith.drivers.communication.scpi import (
        SCPIIdentity,
        SCPISocketTransport,
        SCPIUSBTMCTransport,
    )


    class ExampleDualScope(SCPIDevice, TCPConnectable, USBTMCConnectable):
        DEFAULT_PORT: ClassVar[int] = 5555
        VENDOR_ID: ClassVar[str | None] = "1ab1"
        PRODUCT_ID: ClassVar[str | None] = "044c"

        @override
        def _validate_identity(self, identity: SCPIIdentity) -> None:
            if "RIGOL" not in identity.manufacturer.upper():
                raise DeviceError(self, f"Unexpected instrument: {identity.raw!r}")


    class ExampleUsbOnlyPSU(SCPIDevice, USBTMCConnectable):
        VENDOR_ID: ClassVar[str | None] = "f4ec"
        PRODUCT_ID: ClassVar[str | None] = "1430"


    print(sorted(ExampleDualScope.SUPPORTED_TRANSPORTS))
    print(sorted(ExampleUsbOnlyPSU.SUPPORTED_TRANSPORTS))
    try:
        ExampleUsbOnlyPSU(SCPISocketTransport("192.168.2.157"))
    except TypeError as err:
        print(err)

.. testoutput::

    ['tcp', 'usbtmc']
    ['usbtmc']
    ExampleUsbOnlyPSU does not support 'tcp' transport (supported: usbtmc).

Protocol Parsing & Unit Testing
===============================

Pure parsers live in :mod:`faultsmith.drivers.communication.scpi.protocol` and
work without any hardware or sockets:

>>> from faultsmith.drivers.communication.scpi import (
...     encode_binary_block,
...     extract_binary_block,
...     parse_idn,
... )
>>> idn = parse_idn("RIGOL TECHNOLOGIES,DHO924,DHO9A256548559,00.01.04")
>>> (idn.manufacturer, idn.model)
('RIGOL TECHNOLOGIES', 'DHO924')
>>> extract_binary_block(encode_binary_block(b"\x00\n\xff"))
b'\x00\n\xff'

Hardware-in-the-Loop (HIL) Tests
================================

Configure ``[scpi]`` in ``.hil.toml`` (see ``.hil.toml.example``) or pass
environment variables to run live checks against a connected instrument:

.. code-block:: console

    $ FAULTSMITH_HIL_SCPI_HOST=192.168.2.157 \
      FAULTSMITH_HIL_SCPI_PORT=5555 \
      uv run pytest tests/hil/test_scpi_hil.py --run-hil -v
