"""TODO: docstring."""

#!/usr/bin/python
import logging

from chipwhisperer.capture.scopes import ScopeTypes as CWScopeTypes

from .serial_base import SerialInterface


class SimpleSerial_ChipWhispererLite(SerialInterface):
    """Serial interface for NewAE ChipWhisperer Lite / CW1200 devices.

    This class wraps the ChipWhisperer Lite USART interface and provides
    methods for reading, writing, and checking the serial buffer.
    """

    _name = "NewAE USB (CWLite/CW1200)"

    def __init__(
        self,
        baud: int = 38400,
        parity: str = "none",
        stopbits: int = 1,
        buf_size: int = 200,
    ) -> None:
        """Initialize the SimpleSerial interface with default parameters.

        Args:
            baud (int): Baud rate for communication. Defaults to 38400.
            parity (str): Parity setting ('none', 'even', 'odd'). Defaults to 'none'.
            stopbits (int): Number of stop bits. Defaults to 1.
            buf_size (int): Serial buffer size. Maximum 200. Defaults to 200.
        """
        SerialInterface.__init__(self)

        # Store defaults from init
        self._baud = baud
        self._parity = parity
        self._stopbits = stopbits
        self._buf_size = buf_size
        # self._cwlite_usart
        # self._scope

    def connect(
        self,
        scope: CWScopeTypes,
        baud: int | None = None,
        parity: str | None = None,
        stopbits: int | None = None,
        buf_size: int | None = None,
    ) -> None:
        """Connect to the ChipWhisperer Lite USART interface.

        Args:
            scope (CWScopeTypes): The ChipWhisperer scope object.
            baud (Optional[int]): Override baud rate if provided.
            parity (Optional[str]): Override parity if provided.
            stopbits (Optional[int]): Override stop bits if provided.
            buf_size (Optional[int]): Override buffer size if provided.

        Raises:
            ValueError: If buf_size exceeds device/firmware limitations.
        """
        # Override only if user provided values
        self._scope = scope
        if baud is not None:
            self._baud = baud
        if parity is not None:
            self._parity = parity
        if stopbits is not None:
            self._stopbits = stopbits
        if buf_size is not None:
            self._buf_size = buf_size

        self._cwlite_usart = scope._get_usart()
        self._cwlite_usart.init(
            baud=self._baud, stopbits=self._stopbits, parity=self._parity
        )
        if self._buf_size > 200:
            raise ValueError(
                f"Serial buf_size limited to 200 on ChipWhisperer! (specified: {self._buf_size})"
            )
        elif self._buf_size > 128 and not self._cwlite_usart._usb.check_feature(
            "SERIAL_200_BUFFER"
        ):
            raise ValueError(
                f"Your ChipWhisperer uses old firmware and therefore only supports max 128 bytes buf_size. Update firmware for up to 200 bytes! (specified: {self._buf_size})"
            )

    def close(self) -> None:
        """Close the serial connection.

        TODO: Implement proper close behavior.
        """
        pass

    def disconnect(self) -> None:
        """TODO: docstring."""
        self.close()

    @property
    def baud(self) -> int:
        """Serial baud rate."""
        return self._baud

    @property
    def parity(self) -> str:
        """Parity setting ('none', 'even', 'odd')."""
        return self._parity

    @property
    def stopbits(self) -> int:
        """Number of stip bits."""
        return self._stopbits

    def hardware_inWaiting(self) -> int:
        """Get the number of bytes waiting in the RX buffer.

        Returns:
            int: Number of bytes available for reading.

        Logs a warning if the buffer is at risk of overrun.
        """
        bwait = self._cwlite_usart.inWaiting()
        if bwait >= (self._buf_size - 1):
            logging.warning("SAM3U Serial buffers OVERRUN - data loss has occurred.")
        return bwait

    def hardware_inWaitingTX(self) -> int:
        """Get the number of bytes currently in the TX buffer.

        Returns:
            int: Number of bytes waiting to be transmitted.
        """
        bwait = self._cwlite_usart.in_waiting_tx()
        return bwait or 0

    def hardware_write(self, string: str | bytes) -> None:
        """Write data to the target USART.

        Args:
            string (str | bytes): Data to send.
        """
        self._cwlite_usart.write(string)

    def hardware_read(self, num: int, timeout: int = 250) -> bytearray:
        """Read a number of bytes from the target USART.

        Args:
            num (int): Number of bytes to read.
            timeout(int): Timeout in milliseconds. If 0, block until data received.

        Returns:
            bytes: Bytes read from the USART (possibly shorter than num characters).
        """
        return self._cwlite_usart.read(num, timeout)

    @property
    def xonxoff(self):
        """XON/XOFF software flow control."""
        # TODO: check version to make sure fw has this
        return self._cwlite_usart.xonxoff

    @xonxoff.setter
    def xonxoff(self, enable) -> None:
        """Enable or dsable XON/XOFF software flow control.

        Args:
            enable (bool): True to enable, False to disable.
        """
        self._cwlite_usart.xonxoff = enable

    @property
    def currently_xoff(self):
        """Indicates whether the transmitter is currently XOFF'ed.

        Returns:
            True if the device is in XOFF state, False otherwise.
        """
        return self._cwlite_usart.currently_xoff
