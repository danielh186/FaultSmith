.. _target-firmware:

===============
Target Firmware
===============

``faultsmith`` ships C sources for the target side of the
:class:`~faultsmith.drivers.communication.serial.PacketSerial` protocol. They are
plain C99, use no heap, and only need two functions from you:

.. code-block:: c

    void fsmith_putch(uint8_t byte);  /* send one byte, blocking    */
    uint8_t fsmith_getch(void);       /* receive one byte, blocking */

Get the sources
===============

Copy the files into your firmware project, including ``example_main.c``:

.. code-block:: python

    from faultsmith import firmware

    firmware.export("my_firmware/faultsmith")

Or compile the installed files in place, so that upgrading ``faultsmith`` also
updates the firmware. Print their location for your build system with:

.. code-block:: bash

    python -c "from faultsmith import firmware; print(firmware.get_include())"

Use the protocol
================

Call ``fsmith_send_reset()`` once after initializing the UART, then handle one
frame at a time. ``example_main.c`` shows a complete command loop.

.. list-table::
   :header-rows: 1
   :widths: 45 55

   * - Function
     - Host counterpart
   * - ``fsmith_send_reset``
     - ``read_until_reset``, or ``read_packet`` returning command ``0``
   * - ``fsmith_read_packet``
     - ``send_packet``, ``send_ack``
   * - ``fsmith_send_packet``
     - ``read_packet``
   * - ``fsmith_send_signal``
     - ``read_packet``, ``wait_ack(cmd)``
   * - ``fsmith_send_simple_ack``
     - ``wait_ack()``
   * - ``fsmith_wait_ack``
     - ``send_ack``

``fsmith_read_packet`` and ``fsmith_wait_ack`` block until a frame is complete.
The host is responsible for timeouts.

Send multi-byte values little-endian and without padding, so that
:func:`~faultsmith.drivers.communication.serial.parse_packet_data` can unpack
them.
