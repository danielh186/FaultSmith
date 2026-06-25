# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Linux TTY Serial implementation bridging pySerial with the SerialInterface API."""

import time
from typing import Any, Optional

import serial

from ....devices.abstract.device_base import requires_connection
from .serial_base import SerialInterface


class LinuxTTY(SerialInterface):
    """Linux TTY SerialInterface implementation."""

    def __init__(
        self,
        port: Any,
        baudrate: int = 115200,
        **settings: Any,
    ) -> None:
        """Initialize the Linux TTY interface."""
        super().__init__(port=port, baudrate=baudrate, **settings)

        self.serial: Optional[serial.Serial] = None

    # ---------------------------------------------------------------------------- #
    #                      Serial_Base Hardware Implementation                     #
    # ---------------------------------------------------------------------------- #
    def _hardware_connect(self) -> None:
        """Open the physical hardware port and initialize the low-level driver."""
        self.serial = serial.Serial(
            port=self.port,
            baudrate=self.baudrate,
            bytesize=self.bytesize,
            parity=self.parity,
            stopbits=self.stopbits,
            timeout=self.read_timeout,
            write_timeout=self.write_timeout,
        )

    def _hardware_disconnect(self) -> None:
        """Close the hardware port and release driver resources."""
        if self.serial and self.serial.is_open:
            self.serial.close()

    def _hardware_is_connected(self) -> bool:
        """Check the low-level connection status.

        Subclasses should override this to query the driver or physical link
        state. This base version simply returns the software state flag.

        Returns:
            bool: True if the hardware link is active.
        """
        return self.serial is not None and self.serial.is_open

    @requires_connection
    def _hardware_read(self, num: Optional[int] = None, timeout: float = 0) -> bytes:
        """Retrieve bytes currently available in the hardware RX buffer.

        This method does not block for bytes that have not yet arrived on
        the wire. It returns immediately once the current hardware
        buffer is exhausted or the specified limit (num) is reached.

        Notes:
            This method is NOT internally thread-safe!
            1. If 'use_rx_thread' is True: This method should NOT be called
                manually. The background RX thread handles all hardware
                harvesting to prevent race conditions.
            2. If 'use_rx_thread' is False: This method may be called
                manually from the main thread to poll the hardware.

        Args:
            num (Optional[int]): Maximum bytes to read. If None, reads
                all bytes from the hardware RX buffer. Defaults to None.
            timeout (float): Time limit for driver communication
                in milliseconds. Use 0 for no limit. Defaults to 0.

        Returns:
            bytes: The raw data retrieved from the hardware.
        """
        assert self.serial is not None  # also enforced by @requires_connection

        waiting = self._hardware_in_waiting()
        if waiting == 0:
            return b""

        read_len = waiting if num is None else min(num, waiting)

        data = self.serial.read(read_len)
        # print("READING: ", data)
        return data

    @requires_connection
    def _hardware_write(self, data: bytes, timeout: float = 0) -> int:
        """Transmit raw bytes to the hardware driver.

        Args:
            data (bytes): The binary payload to send.
            timeout (float): Time limit for the driver-level
                write operation in milliseconds. Use 0 for no limit. Defaults to 0.

        Returns:
            int: The number of bytes successfully accepted by the driver.
        """
        assert self.serial is not None  # also enforced by @requires_connection

        written = self.serial.write(data)
        return written if written is not None else 0

    @requires_connection
    def _hardware_in_waiting(self) -> int:
        """Return the count of bytes pending in the hardware RX buffer."""
        assert self.serial is not None  # also enforced by @requires_connection
        return self.serial.in_waiting

    @requires_connection
    def _hardware_out_waiting(self) -> int:
        """Return the count of bytes pending in the hardware TX buffer."""
        assert self.serial is not None  # also enforced by @requires_connection
        return self.serial.out_waiting

    @requires_connection
    def _hardware_flush_input(self) -> None:
        """Purge all data from the hardware RX buffer."""
        assert self.serial is not None  # also enforced by @requires_connection
        self.serial.reset_input_buffer()

    @requires_connection
    def _hardware_flush_output(self) -> None:
        """Purge all data from the hardware TX buffer."""
        assert self.serial is not None  # also enforced by @requires_connection
        self.serial.reset_output_buffer()

    # ---------------------------------------------------------------------------- #
    #                            Driver Specific Methods                           #
    # ---------------------------------------------------------------------------- #
    @requires_connection
    def reset_dtr(self, flush_input: bool = True) -> None:
        """Reset via the DTR line.

        This method toggles the DTR line which can be used on some devices to perform
        a hardware reset.

        Args:
            flush_input (bool): Whether to flush the input buffer after the reset.
                Defaults to True.
        """
        assert self.serial is not None  # also enforced by @requires_connection

        self.serial.dtr = True
        time.sleep(0.1)
        self.serial.dtr = False

        if flush_input:
            with self._rx_lock:
                self.flush_input()
