# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Serial communication abstraction layer for hardware-independent data transfer.

This module provides a unified interface for interacting with diverse serial hardware.
It offers handles background data harvesting through a dedicated RX thread and manages
internal software queues to prevent data loss during high-speed transfers.

The architecture separates high-level API logic from low-level driver
implementation. To support new hardware, developers should subclass
SerialInterface and implement the required abstract hardware methods.
"""

import collections
import logging
import threading
import time
from abc import ABC, abstractmethod
from typing import Any, Callable, Optional

from ....devices.abstract.device_base import requires_connection
from ..utils import BytesCompatible, convert_to_bytes


class SerialInterface(ABC):
    """Abstract base class for high-level serial communication.

    This class provides a unified interface for interacting with various serial
    hardware, such as PySerial ports, ChipWhisperer interfaces, or Logic
    Analyzers. It manages a background receive thread and a software queue
    to prevent hardware buffer overruns.

    Subclasses must implement the low-level '_hardware' methods to bridge
    the gap between this controller and the specific physical driver.
    """

    def __init__(
        self,
        port: Any,  # can be string for pyserial, or ChipWhisperer object or Logic Analyzer object
        baudrate: int = 115200,
        parity: str = "N",
        stopbits: int = 1,
        bytesize: int = 8,
        read_timeout: float = 1.0,
        write_timeout: float = 1.0,
        use_rx_thread: bool = True,
        rx_queue_size: int = 384,
    ) -> None:
        """Initialize Serial Interface.

        Args:
            port (Any): Port to connect to. Defaults to None.
            baudrate (int): Baudrate to use. Defaults to 115200.
            parity (str): Parity to use (N, E, O, M, S). Defaults to "N" for None.
            stopbits (int): Stopbits to use (1, 1.5, 2). Defaults to 1.
            bytesize (int): Bytesize to use (5, 6, 7, 8). Defaults to 8.
            read_timeout (float): Timeout to use. Defaults to 1.0.
            write_timeout (float): Write timeout to use. Defaults to 1.0.
            use_rx_thread (bool): Whether to use the RX thread. Defaults to True.
            rx_queue_size (int): Size of the receive queue. Defaults to 384.
        """
        self.port = port
        self.baudrate = baudrate
        self.parity = parity
        self.stopbits = stopbits
        self.bytesize = bytesize
        self.read_timeout = read_timeout
        self.write_timeout = write_timeout
        self.use_rx_thread = use_rx_thread

        self._is_connected = False

        # Buffer and Threading Setup
        self._rx_queue = collections.deque(maxlen=rx_queue_size)
        self._rx_queue_size = rx_queue_size

        self._rx_thread: Optional[threading.Thread] = None
        self._rx_lock = threading.Lock()
        self._rx_thread_join_timeout = 5.0

        self._rx_queue_overflow_strategy = "block"

    # ---------------------------------------------------------------------------- #
    #                               CONNECTION STATUS                              #
    # ---------------------------------------------------------------------------- #
    @property
    def is_connected(self) -> bool:
        """Check if the interface is currently connected and active.

        This property verifies both the software state flag and the physical
        hardware status to ensure the connection is fully operational.

        Returns:
            bool: True if interface is connected and ready for read and writes.
        """
        # We check the hardware status first as the primary source of truth
        # If the hardware is gone, the software state is irrelevant
        if (
            hasattr(self, "_hardware_is_connected")
            and not self._hardware_is_connected()
        ):
            return False
        return self._is_connected

    @property
    def rx_queue_overflow_strategy(self) -> str:
        """The strategy used when the internal software RX queue is full.

        Options:
            'block': Wait until space is available in the queue.
            'wrap': Discard the oldest data to make room for new bytes.
            'error': Raise an OverflowError and stop the RX thread.
        """
        return self._rx_queue_overflow_strategy

    @rx_queue_overflow_strategy.setter
    def rx_queue_overflow_strategy(self, value: str) -> None:
        valid_strategies = ["block", "wrap", "error"]
        if value not in valid_strategies:
            raise ValueError(f"Strategy must be one of {valid_strategies}")
        self._rx_queue_overflow_strategy = value

    def connect(
        self,
        baudrate: Optional[int] = None,
        parity: Optional[str] = None,
        stopbits: Optional[int] = None,
        bytesize: Optional[int] = None,
    ) -> None:
        """Establish a connection to the serial interface.

        This method configures the connection parameters, opens the physical
        hardware port, and optionally launches the background receiver thread.
        If the interface is already connected, the call returns immediately
        without making changes.

        Arguments passed as None will use defaults set in `__init__()`.

        Args:
            baudrate (Optional[int]): Communication speed in bits per second.
                Defaults to None.
            parity (Optional[str]): Parity bit setting
                Valid: {"N"=None, "E"=Even, "O"=Odd, "M="Mark, "S"=Space}.
                Defaults to None.
            stopbits (Optional[int]): Number of stop bits.
                Valid: {1, 1.5, 2}. Defaults to None.
            bytesize (Optional[int]): Number of data bits
                Valid: {5, 6, 7, 8}. Defaults to None.

        Raises:
            ValueError: If invalid option is passed.
        """
        if self.is_connected:
            return

        # Update params if overrides are provided
        if baudrate is not None:
            self.baudrate = baudrate
        if parity is not None:
            self.parity = parity
        if stopbits is not None:
            self.stopbits = stopbits
        if bytesize is not None:
            self.bytesize = bytesize

        valid_parity_settings = {"N", "E", "O", "M", "S"}
        if self.parity not in valid_parity_settings:
            raise ValueError(
                f"Parity must be one of {valid_parity_settings} but got {self.parity}"
            )

        valid_stopbits_settings = {1, 1.5, 2}
        if self.stopbits not in valid_stopbits_settings:
            raise ValueError(
                f"Stopbits must be one of {valid_stopbits_settings} but got {self.stopbits}"
            )

        valid_bytesize_settings = {5, 6, 7, 8}
        if self.bytesize not in valid_bytesize_settings:
            raise ValueError(
                f"Bytesize must be one of {valid_bytesize_settings} but got {self.bytesize}"
            )

        self._hardware_connect()

        self._is_connected = True

        if self.use_rx_thread:
            self._start_rx_thread()

    def disconnect(self) -> None:
        """Close the connection and clean up resources.

        This method stops the background receiver thread and releases the
        physical hardware port. It safely updates the connection status
        regardless of whether the hardware was already disconnected.
        """
        self._stop_rx_thread()
        self._hardware_disconnect()
        self._is_connected = False

    # ---------------------------------------------------------------------------- #
    #                               THREAD MANAGEMENT                              #
    # ---------------------------------------------------------------------------- #
    def _start_rx_thread(self) -> None:
        """Initializes and starts a new rx thread."""
        if self._rx_thread and self._rx_thread.is_alive():
            return

        self._rx_thread = threading.Thread(target=self._read_loop, daemon=True)
        self._rx_thread.start()

    def _stop_rx_thread(self) -> None:
        """Signals the rx thread to stop and waits for it to finish."""
        if self._rx_thread and self._rx_thread.is_alive():
            self._rx_thread.join(timeout=self._rx_thread_join_timeout)

    def _read_loop(self) -> None:
        """Background thread loop for harvesting hardware data into the software queue.

        This loop runs continuously while the interface is connected. It polls the
        hardware and transfers data to the internal queue using the default
        overflow strategy (self._rx_queue_overflow_warned = False).
        """
        while self.is_connected:
            # _read_to_queue handles hardware polling, locking, and capacity checks
            bytes_read = self._read_to_queue()

            # If the buffer was empty, back off briefly to prevent 100% CPU usage
            if bytes_read == 0:
                time.sleep(0.01)

            # try:
            # except BufferError as e:
            #     # Handle the 'error' strategy case so the thread doesn't crash
            #     logging.error(f"RX Loop Error: {e}")
            #     time.sleep(0.1)  # Longer back-off after an error
            # except Exception as e:
            #     logging.error(f"Unexpected error in RX loop: {e}")
            #     break

    # ---------------------------------------------------------------------------- #
    #                              BUFFER INFORMATION                              #
    # ---------------------------------------------------------------------------- #
    @property
    @requires_connection
    def rx_queue_waiting(self) -> int:
        """Number of bytes currently in the software receive queue.

        Returns:
            int: Number of bytes in the software queue.
        """
        return len(self._rx_queue)

    @property
    @requires_connection
    def in_waiting(self) -> int:
        """Total number of bytes waiting to be read (hardware buffer + software queue).

        Returns:
            int: Total number of bytes available to read.
        """
        return self.rx_queue_waiting + self._hardware_in_waiting()

    @property
    @requires_connection
    def out_waiting(self) -> int:
        """Number of bytes waiting to be transmitted from the hardware buffer.

        Returns:
            int: Number of bytes pending transmission.
        """
        return self._hardware_out_waiting()

    # ---------------------------------------------------------------------------- #
    #                                  IO METHODS                                  #
    # ---------------------------------------------------------------------------- #
    @requires_connection
    def flush_input(self) -> None:
        """Clear all data from the input buffers.

        This method performs a dual-stage cleanup by purging the physical
        hardware receive buffer and clearing all pending data from the
        internal software queue.
        """
        with self._rx_lock:
            self._hardware_flush_input()
            self._rx_queue.clear()

    def flush_output(self) -> None:
        """Clear all data from the output buffers.

        This method instructs the hardware to discard any data currently
        waiting in the transmit buffer that has not yet been sent over the
        wire.
        """
        self._hardware_flush_output()

    @requires_connection
    def write(
        self,
        data: bytes | bytearray | str,  # TODO: change to BytesCompatible type
        wait: bool = True,
        timeout: Optional[float] = None,
    ) -> int:
        """Send data over the serial interface and optionally wait for completion.

        This method converts the input data into a byte format and transmits it
        via the hardware layer. If the wait parameter is set, the method blocks
        execution until the hardware transmit buffer is empty or the specified
        timeout period expires.

        Args:
            data (bytes | bytearray | str): The data to be written to the device.
                Strings are automatically encoded using ASCII.
            wait (bool): If True, the function blocks until the hardware reports
                that all data has been sent. Defaults to True.
            timeout (Optional[float]): Total time allowed for the
                entire operation in milliseconds. If None, it uses
                self.write_timeout. If 0, the method waits indefinitely.
                Defaults to None.

        Returns:
            int: Total number of bytes that have been written. If wait is True,
                the number of bytes that actually cleared the hardware tx buffer.
        """
        start_time = time.perf_counter()

        if timeout is None:
            timeout = self.write_timeout
        is_infinite = timeout == 0

        payload = convert_to_bytes(data)
        num_written = self._hardware_write(payload, timeout)

        if not wait:
            return num_written

        while self._hardware_out_waiting() > 0:
            if not is_infinite:
                # Convert seconds to milliseconds for accurate comparison
                elapsed_ms = (time.perf_counter() - start_time) * 1000
                if elapsed_ms >= timeout:
                    logging.warning("Write operation timed out before buffer cleared.")
                    break

            time.sleep(0.001)

        num_cleared = num_written - self._hardware_out_waiting()
        return max(0, num_cleared)

    @requires_connection
    def read(self, num: Optional[int] = None, timeout: Optional[float] = None) -> str:
        """Read data from the interface and return it as a decoded string.

        Starts reading from software queue and hardware rx buffer and waits for
        additional data from the wire until num bytes are received or timeout is
        reached.

        Args:
            num (Optional[int]): Number of bytes to read.
                If None, read as many as possible until timeout. Defaults to None.
            timeout (Optional[float]): The maximum time to wait
                for the requested number of bytes in milliseconds. If None,
                the default self.timeout is used. If 0, read indefinetely until `num`
                bytes are received. Defaults to None.

        Returns:
            str: Received data (possibly shorter than `num` if timeout is reached)
        """
        return self.read_bytes(num, timeout).decode("latin-1")

    @requires_connection
    def _read_to_queue(
        self,
        num: Optional[int] = None,
        timeout: Optional[float] = None,
        overflow_handling: Optional[str] = None,
    ) -> int:
        """Transfer available data from the hardware buffer to the software queue.

        This method performs an opportunistic read of the data currently held by the
        hardware. It does not wait for new bytes to arrive from the physical wire.
        The total bytes read will never exceed the amount currently waiting in the
        hardware receive buffer. If the software queue lacks the capacity to store
        the incoming data, the method applies the specified overflow strategy to
        either wrap the data, issue a warning, or raise an error.

        Args:
            num (Optional[int]): Number of bytes to pull. None tries to pull
                all bytes waiting in the hardware rx buffer. Defaults to None.
            timeout (Optional[float]): Hardware poll timeout in
                milliseconds. If None, the default self.timeout is used.
                If 0, read indefinetely until `num` bytes are received.
                Defaults to None.
            overflow_handling (Optional[str]): Overflow behavior for
                this specific call (block, wrap, or error). Falls back to
                self.overflow_strategy if None. Defaults to None.

        Returns:
            int: The number of bytes actually moved from hardware into the
                software queue.

        Raises:
            ValueError: The provided overflow_handling string is not a valid
                strategy.
            BufferError: The 'error' strategy is active and the hardware data
                exceeds the available software queue space.
        """
        overflow_strategy = overflow_handling or self._rx_queue_overflow_strategy
        if overflow_strategy not in ["block", "error", "wrap"]:
            raise ValueError(f"Invalid overflow_handling: {overflow_handling}")

        if timeout is None:
            timeout = self.read_timeout

        # 1. Limit requested amount to available amount in hardware buffer
        hardware_pending = self._hardware_in_waiting()
        requested_amount = num if num is not None else hardware_pending

        with self._rx_lock:
            space_available = self._rx_queue_size - len(self._rx_queue)

            # 2. Limit requested amount if we are not allowed to overwrite old data
            if overflow_strategy == "wrap":
                read_size = requested_amount
            else:
                read_size = min(requested_amount, space_available)

            # 3. Perform the actual hardware read
            data = self._hardware_read(read_size, timeout=timeout)
            actual_read_len = len(data)

            # 4. Strategy-specific Overflow Logic
            if overflow_strategy == "wrap" and actual_read_len > space_available:
                logging.warning(
                    f"Software queue overflow: {actual_read_len - space_available} oldest bytes overwritten."
                )
            elif (
                actual_read_len >= space_available
                and hardware_pending > space_available
            ):
                lost_bytes = hardware_pending - space_available
                msg = f"Software queue full; {lost_bytes} bytes pending in hardware buffer."

                if overflow_strategy == "error":
                    raise BufferError(msg)

                # Default "block" behavior
                #   (leave bytes in hardware buffer until queue has space)
                logging.debug(msg)

            # 5. Commit to queue and return
            self._rx_queue.extend(data)
            return actual_read_len

    @requires_connection
    def read_bytes(
        self, num: Optional[int] = None, timeout: Optional[float] = None
    ) -> bytes:
        """Read bytes from the serial device.

        This method will read from the RX buffer and if needed wait for additional
        bytes directly from the hardware.

        Args:
            num (Optional[int]): Number of bytes to read.
                If None, read as many as possible until timeout. Defaults to None.
            timeout (Optional[float]): Hardware poll timeout in
                milliseconds. If None, the default self.timeout is used.
                If 0, read indefinetely until `num` bytes are received.
                Defaults to None.

        Returns:
            bytes: Bytes read from the interface (possibly less than `num` if timeout).
        """
        # Quick exit if no data is requested
        if num is not None and num <= 0:
            return b""

        if timeout is None:
            timeout = self.read_timeout
        is_infinite = timeout == 0
        deadline = time.perf_counter() + (timeout / 1000.0)

        result = bytearray()

        while num is None or len(result) < num:
            # 1. Check if timeout has been reached
            if not is_infinite and time.perf_counter() >= deadline:
                break

            # Pull from queue. If rx_thread is running, the queue will auto refill.
            # TODO: Performance test RX lock contention:
            #   If data is received at a high rate, the rx_thread and main thread will
            #   fight for the lock, potentially introducing large scheduling overhead.
            with self._rx_lock:
                while self._rx_queue and (num is None or len(result) < num):
                    result.append(self._rx_queue.popleft())

            # If rx_thread is not running, we need to manually read from hardware
            if not self.use_rx_thread and (num is None or len(result) < num):
                # Calculate remaining time budget for the hardware read
                time_left_ms = max(0.1, (deadline - time.perf_counter()) * 1000.0)
                num_left = (num - len(result)) if num is not None else None

                chunk = self._hardware_read(
                    num=num_left, timeout=0 if is_infinite else time_left_ms
                )
                if chunk:
                    result.extend(chunk)

            # 3. Exit when requested number of bytes is reached (skips sleep)
            if num is not None and len(result) >= num:
                break

            time.sleep(0.001)

        return bytes(result)

    @requires_connection
    def peek(self, num: int = 0, timeout: Optional[float] = None) -> str:
        """Peek at data that would be returned by read() without consuming it.

        Reads from hardware if needed and appends to target_queue. Does not read more
        than space is available in the target_queue to prevent overflow.

        Args:
            num (int): The number of bytes to peek at. If 0, peek at all data in queue.
            timeout (Optional[float]): Hardware poll timeout in milliseconds.
                If None, the default self.timeout is used.
                If 0, read indefinetely until `num` bytes are received.
                Defaults to None.

        Returns:
            str: Peeked data (possibly shorter than `num` if timeout is reached)
        """
        return self.peek_bytes(num, timeout).decode("latin-1")

    @requires_connection
    def peek_bytes(
        self, num: Optional[int] = None, timeout: Optional[float] = None
    ) -> bytes:
        """Peek at data that would be returned by read_bytes() without consuming it.

        Args:
            num (Optional[int]): Number of bytes to read.
                If None, read as many as possible until timeout. Defaults to None.
            timeout (Optional[float]): Hardware poll timeout in milliseconds.
                If None, the default self.timeout is used.
                If 0, read indefinetely until `num` bytes are received.
                Defaults to None.

        Returns:
            bytes: Peeked bytes (possibly less than `num` if timeout is reached)
        """
        if num is not None and num <= 0:
            return b""

        is_infinite = timeout == 0
        if timeout is None:
            timeout = self.read_timeout
        deadline = time.perf_counter() + (timeout / 1000.0)

        while True:
            # 1. Check if the software queue has enough bytes
            with self._rx_lock:
                q_len = len(self._rx_queue)
                if num is not None and q_len >= num:
                    return bytes(list(self._rx_queue)[:num])

            # 2. Timeout Check
            if not is_infinite and time.perf_counter() >= deadline:
                with self._rx_lock:
                    snapshot = list(self._rx_queue)
                    end = num if num is not None else len(snapshot)
                    return bytes(snapshot[:end])

            # 3. Fill the queue if no background thread is managing it
            if not self.use_rx_thread:
                time_left_ms = max(0.1, (deadline - time.perf_counter()) * 1000.0)
                num_left = (num - q_len) if num is not None else None

                # Manually ingress data into the queue so it can be peeked
                self._read_to_queue(
                    num=num_left, timeout=0 if is_infinite else time_left_ms
                )

            time.sleep(0.001)

    # ---------------------------------------------------------------------------- #
    #                                HELPER METHODS                                #
    # ---------------------------------------------------------------------------- #
    def read_until(
        self,
        sequence: (
            BytesCompatible
            | Callable[[bytes], bool]
            | list[BytesCompatible | Callable[[bytes], bool]]
        ),
        timeout: Optional[float] = None,
    ) -> bytes:
        """Read data until a specific sequence is encountered, or a predicate is met.

        Args:
            sequence (BytesCompatible | Callable[[bytes], bool] | list[BytesCompatible | Callable[[bytes], bool]]):
                The byte sequence to read until, a callable predicate that
                takes `bytes` and returns a boolean.
            timeout (Optional[float]): Hardware poll timeout in
                milliseconds. If None, the default self.timeout is used.
                If 0, read indefinetely until `num` bytes are received.
                Defaults to None.

        Returns:
            bytes: All data read up to and including the sequence.

        Raises:
            TimeoutError: If no sequence is found within the specified timeout.
        """  # noqa: W505 (doc-line-too-long)
        if not isinstance(sequence, (list, tuple)):
            sequence = [sequence]

        predicates = [seq for seq in sequence if callable(seq)]
        byte_targets = [convert_to_bytes(seq) for seq in sequence if not callable(seq)]

        is_infinite = timeout == 0
        if timeout is None:
            timeout = self.read_timeout

        deadline = time.perf_counter() + (timeout / 1000.0)

        result = bytearray()

        while is_infinite or time.perf_counter() < deadline:
            time_left_ms = max(0.0, (deadline - time.perf_counter()) * 1000.0)
            byte_read = self.read_bytes(1, timeout=0 if is_infinite else time_left_ms)

            if byte_read:
                result.extend(byte_read)
                if any(pred(result) for pred in predicates):
                    return bytes(result)

                if any(result.endswith(seq) for seq in byte_targets):
                    return bytes(result)

        raise TimeoutError(
            f"read_until timed out before sequence was found. "
            f"Read {len(result)} bytes: {bytes(result)!r}"
        )

    def read_line(self, timeout: Optional[float] = None) -> bytes:
        r"""Read a line from the device.

        Args:
            timeout (Optional[float]): Hardware poll timeout in
                milliseconds. If None, the default self.timeout is used.
                If 0, read indefinetely until a `\n` is received.
                Defaults to None.

        Returns:
            bytes: The line read from the device (including `\r` and/or `\n`).
        """
        return self.read_until(b"\n", timeout)

    def write_line(self, line: str, newline: str = "\n") -> None:
        """Send a string with newline character at the end."""
        self.write(line + newline)

    # ---------------------------------------------------------------------------- #
    #                              HARDWARE INTERFACE                              #
    # ---------------------------------------------------------------------------- #
    @abstractmethod
    def _hardware_connect(self) -> None:
        """Open the physical hardware port and initialize the low-level driver."""
        pass

    @abstractmethod
    def _hardware_disconnect(self) -> None:
        """Close the hardware port and release driver resources."""
        pass

    def _hardware_is_connected(self) -> bool:
        """Check the low-level connection status.

        Subclasses should override this to query the driver or physical link
        state. This base version simply returns the software state flag.

        Returns:
            bool: True if the hardware link is active.
        """
        return self._is_connected

    @abstractmethod
    def _hardware_read(self, num: Optional[int] = None, timeout: float = 0) -> bytes:
        """Retrieve bytes currently available in the hardware RX buffer.

        This method must not block for bytes that have not yet arrived on
        the wire. It should return immediately once the current hardware
        buffer is exhausted or the specified limit (num) is reached.

        Notes:
            It is recommended to monitor `_hardware_in_waiting` and issue a buffer
            overrun warning if `_hardware_in_waiting == hardware_rx_buffer_size`
            if hardware or system driver do not offer RX buffer overrun detection.

        Args:
            num (Optional[int]): Number of bytes to read.
                If None, read as many as possible until timeout. Defaults to None.
            timeout (float): Time limit for driver communication
                in milliseconds. Use 0 for no limit. Defaults to 0.

        Returns:
            bytes: The raw data retrieved from the hardware.
        """
        pass

    @abstractmethod
    def _hardware_write(self, data: bytes, timeout: float = 0) -> int:
        """Transmit raw bytes to the hardware driver.

        Args:
            data (bytes): The binary payload to send.
            timeout (float): Time limit for the driver-level
                write operation in milliseconds. Use 0 for no limit. Defaults to 0.

        Returns:
            int: The number of bytes successfully accepted by the driver.
        """
        pass

    @abstractmethod
    def _hardware_in_waiting(self) -> int:
        """Return the count of bytes pending in the hardware RX buffer."""
        pass

    @abstractmethod
    def _hardware_out_waiting(self) -> int:
        """Return the count of bytes pending in the hardware TX buffer."""
        pass

    @property
    def hardware_rx_buffer_size(self) -> int:
        """The total capacity of the physical hardware RX buffer in bytes."""
        raise NotImplementedError

    @abstractmethod
    def _hardware_flush_input(self) -> None:
        """Purge all data from the hardware RX buffer."""
        pass

    @abstractmethod
    def _hardware_flush_output(self) -> None:
        """Purge all data from the hardware TX buffer."""
        pass
