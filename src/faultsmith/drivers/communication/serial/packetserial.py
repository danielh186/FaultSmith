"""TODO: docstring."""

import ctypes

from ..utils import BytesCompatible, convert_to_bytes
from .serial_base import SerialInterface

ValidDataTypes = BytesCompatible
VaildCommandTypes = int | str


class PacketDataStruct(ctypes.Structure):
    """Ctypes structure with integrated as_dict() method.

    Used to parse induvidual values from structs sent as PacketData.

    Example Usage::

        class PacketData(PacketDataStruct):
        _fields_ = [
            ("target_buffer", ctypes.c_uint8 * 68), # 68 bytes memcpy target buffer
            # ("variable_1", ctypes.c_uint32),       # 4 bytes (unsigned int)
            # ("variable_3", ctypes.c_uint8 * 34),  # 34 bytes (byte buffer)
            # ("variable_4", ctypes.c_char * 34),   # 34 bytes (char strings)
        ]

        data = bytes([...])
        packetData = PacketData()
        struct_size = ctypes.sizeof(packetData)
        # Ensure received data is long enough
        if len(data) < struct_size:
            raise ValueError(
                f"Data too short (expected {struct_size} bytes, got {len(data)})"
            )
        # Populate structure from buffer
        parsed = packetData.from_buffer_copy(data)
    """

    _pack_ = 1  # no padding between fields

    def as_dict(self) -> dict:
        """Convert PacketData ctype structure to python dict.

        - Byte arrays (`c_uint8 * N | c_byte * N`) are converted to bytes()
        - Char arrays (`c_char * N`) are converted to strings.
        - Others are returned as-is.


        Returns:
            dict: PacketData as dict.
        """
        result = {}
        # Iterate over all fields of the ctypes struct
        for field_info in self._fields_:
            field_name = field_info[0]
            field_type = field_info[1]

            value = getattr(self, field_name)
            if issubclass(field_type, ctypes.Array):
                # Check element type
                elem_type = field_type._type_
                if elem_type in (ctypes.c_uint8, ctypes.c_byte):
                    # Byte array:
                    result[field_name] = bytes(value)
                elif elem_type == ctypes.c_char:
                    # String
                    result[field_name] = bytes(value)
                else:
                    # Fallback: convert array elements to list
                    result[field_name] = list(value)
            else:
                # Primitive types (int, uint, etc)
                result[field_name] = value

        return result


class PacketSerial:
    # TODO: update docstring
    """Simplify serial communication with target via different devices.

    Functionality:
        - send(), read():       Direct sending and reading of data.
        - peek():               Read data without removing from input buffer, so it can later be read again with `read()`.
        - read_until():         Read until a specific sequence is received. (used by `read_until_reset()`)
        - wait_for_seaquence(): Block until a specific sequence is received. (used by `wait_ack()`)
        - read_packet():        Read a packet (with or without data)
        - send_packet():        Send a packet (with or without data)

    Packets are composed of a command, optional data (including crc) and a terminator frame_byte (0x00).
    The command can be any single byte value except 0x00 since that is the frame_byte.

    Simple packets (sometimes also referred to as "signals") include only the command and terminator: [cmd, 0x00]
    Packets with data have include singe byte CRC appended to the data (poly=0x4D): [cmd, COBS([data, crc]) 0x00]
        The data and CRC are COBS encoded with `_cobs_stuff_data()` to escape any occurences of the frame_byte.

    A packet can be acknowledged with it's command: [cmd, 0x00]
    An acknowledged not bound to a specific command is defined as: [0x00]

    Acknowleging a packet is not required and not done automatically.
    """

    _frame_byte = bytes([0])
    _reset_sequence = bytes([0, 0, 0, 114, 0, 0, 0])
    _simple_ack = bytes([0])
    # _command_ack = bytes[<command_byte>, 0x00]

    def __init__(
        self,
        interface: SerialInterface,
        flush_on_err: bool = True,
    ) -> None:
        """Initialize the serial connection wrapper.

        This constructor sets up a serial communication interface using the
        specified driver. Some serial drivers require passing an interface
        for example `cw.scope` for `SimpleSerial_ChipWhispererLite` driver.

        Args:
            interface (SerialInterface): The serial interface to use.
            flush_on_err (bool, optional): If True, flush the serial buffers on error.
                Defaults to True.

        Raises:
            ValueError: If `driver` requires the interface parameter but it is not provided.
        """
        # TODO: Allow passing additional arguments to driver.__init__() like: baud, stopbits, parity

        self.ser = interface
        self.flush_on_err = flush_on_err

    def _flush_on_error(self) -> None:
        # TODO test and improve docstring
        """Function called when an error occured (e.g. timeout in wait_for_sequence) and flush_on_err is set to true.

        Removes all data from the serial buffer.
        """
        if self.flush_on_err:
            self.ser.flush_input()
            self.ser.flush_output()

    @staticmethod
    def _calc_crc(buf: bytes) -> int:
        """Calculate CRC for buf.

        Returns:
            int: Single byte CRC of buf.

        Raises:
            RuntimeError: If CRC calculation failed.
        """
        crc = 0x00
        try:
            for b in buf:
                crc ^= b
                for _ in range(8):
                    if crc & 0x80:
                        crc = (crc << 1) ^ 0x4D
                        crc &= 0xFF
                    else:
                        crc <<= 1
                        crc &= 0xFF
        except Exception as e:
            raise RuntimeError(f"CRC calculation failed for buffer {buf}") from e

        return crc

    @staticmethod
    def _cobs_stuff_data(buf: bytes, frame_byte: int = 0x00) -> bytes:
        r"""Encode a byte buffer using COBS (Consistent Overhead Byte Stuffing).

        This function transforms the input buffer `buf` into a COBS-encoded
        byte sequence suitable for framing in serial protocols. It handles
        blocks larger than 254 bytes by automatically starting new blocks.

        Encoding rules:
            - When `frame_byte` is detected in the input, a new block is created
            - Each block begins with a code byte indicating the block length + 1
            - No `frame_byte` is stored in the output as it is only used to split blocks
            - A new block is created automatically if the block length reaches 0xFF
            - The output is returned as an immutable `bytes` object

        Args:
            buf (bytes): The input byte buffer to encode.
            frame_byte (int): The byte value to treat as a frame separator.
                Defaults to 0x00.

        Returns:
            bytes: The COBS-encoded byte sequence.

        Example:
            >>> data = b'\x11\x00\x22'
            >>> TargetSerial._cobs_stuff_data(data)
                >>> b'\x02\x11\x02\x22'
        """
        if not buf:
            return b""

        out = bytearray([0])  # placeholder for first code byte
        code = 1  # code byte (length of block +1)
        code_index = 0  # index of last code byte

        for b in buf:
            # frame_byte is detected or block length reached 0xFF
            if b == frame_byte or code == 0xFF:
                # close current block
                out[code_index] = code
                code_index = len(out)
                out.append(0)  # append new placeholder for next code
                code = 1
            if b != frame_byte:
                out.append(b)
                code += 1

        out[code_index] = code  # finalize last block
        return bytes(out)  # return immutable bytes obect

    @staticmethod
    def _cobs_unstuff_data(buf: bytes, frame_byte: int = 0x00) -> bytes:
        r"""Decode a COBS-encoded byte buffer.

        Reverses the transformation applied by `_cobs_stuff_data`. Handles
        blocks up to 254 bytes and properly restores inserted frame bytes
        when decoding.

        Decoding rules:
            - Each block begins with a code byte, indicating how many bytes to read.
            - If `code < 0xFF`, a `frame_byte` is appended after the block (unless at the end).
            - Blocks are copied sequentially to reconstruct the original data.

        Args:
            buf (bytes): The COBS-encoded input buffer.
            frame_byte (int, optional): The byte used as frame separator in the original encoding.
                Defaults to 0x00.

        Raises:
            ValueError: If a code byte is 0, or if a block extends beyond the end of the buffer.

        Returns:
            bytes: The decoded original byte sequence.

        Example:
            >>> encoded = b'\x02\x11\x02\x22'
            >>> TargetSerial._cobs_unstuff_data(encoded)
                >>> b'\x11\x00\x22'
        """
        if not buf:
            return b""

        out = bytearray()
        index = 0
        length = len(buf)

        while index < length:
            code = buf[index]
            if code == 0:
                raise ValueError("Invalid COBS: code byte cannot be 0")
            index += 1  # move to the data part

            # Calculate how many bytes to copy
            end = index + code - 1
            if end > length:
                raise ValueError("Invalid COBS: block extends past end of buffer")

            # Copy the block bytes
            out.extend(buf[index:end])
            index = end

            # Add a zero only if code < 0xFF and we’re not at the end
            if code < 0xFF and index < length:
                out.append(frame_byte)

        return bytes(out)  # return immutable bytes obect

    @staticmethod
    def _verify_crc(buf: bytes) -> bool:
        """Verify CRC for a buffer.

        Args:
            buf (bytes): Buffer for CRC calculation

        Returns:
            bool: True if CRC matches, False otherwise.
        """
        if len(buf) < 2:
            # Not enough data to have CRC
            return False

        data = buf[:-1]  # All bytes except the last one (CRC)
        received_crc = buf[-1]

        calculated_crc = PacketSerial._calc_crc(data)
        return calculated_crc == received_crc

    @staticmethod
    def _type_convert_cmd(cmd: VaildCommandTypes) -> int:
        """Convert some different types to a command (single byte integer (0-255)).

        Args:
            cmd (int | str): The command to convert.
            If a string, only the first character is used.

        Raises:
            TypeError: If cmd is not int or str.
            ValueError: If cmd is out of the valid byte range (0-255).

        Returns:
            int: Command as a single byte integer.
        """
        # Convert str to int (use first character)
        if isinstance(cmd, str):
            if len(cmd) == 0:
                raise ValueError("Command string cannot be empty")
            cmd = ord(cmd[0])

        # Verify type
        if not isinstance(cmd, int):
            raise TypeError(f"Unsupported command type: {type(cmd)}")

        # Verify value range
        if not (0 <= cmd <= 255):
            raise ValueError(f"Command `{cmd}` out of byte range (0-255)")

        return cmd

    @staticmethod
    def _type_convert_data(
        data: ValidDataTypes,
    ) -> bytes:
        """Convert various input types to simpleserial data (bytes).

        Uses utils.convert_to_bytes() function

        Returns:
            bytes: Data as bytes object.
        """
        return convert_to_bytes(data)

    @staticmethod
    def parse_packet_data_struct(data: bytes | None, struct_fields: list) -> dict:
        """Parse packet data using a ctypes filed list.

        A PacketDataStruct object is created with `struct_fields`.
        The data bytes are parsed and then converted to dict.

        Args:
            data (bytes): Data to be parsed.
            struct_fields (list): Ctypes field list used for parsing

        Raises:
            ValueError: If data is too short for struct defined by `struct_fields`

        Returns:
            dict: Data parsed as dict (using PacketDataStruct.as_dict()).

        Example Usage:
            ```
            fields = [
                ("target_buffer", ctypes.c_uint8 * 68), # 68 bytes memcpy target buffer
                ("variable_1", ctypes.c_uint32),        # 4 bytes (unsigned int)
                ("variable_3", ctypes.c_uint8 * 34),    # 34 bytes (byte buffer)
                ("variable_4", ctypes.c_char * 34),     # 34 bytes (char strings)
            ]
            parsed_data = TargetSerial.parse_packet_data_struct(data, fields)
            ```
        """

        class PacketData(PacketDataStruct):
            _fields_ = struct_fields

        struct_size = ctypes.sizeof(PacketData)

        # Handle missing data
        if data is None:
            raise ValueError(f"Data is None (expected {struct_size} bytes)")

        # Ensure received data is long enough
        if len(data) < struct_size:
            raise ValueError(
                f"Data too short (expected {struct_size} bytes, got {len(data)})"
            )

        # Populate structure from buffer
        parsed = PacketData.from_buffer_copy(data)
        return parsed.as_dict()

    def send_packet(
        self,
        cmd: VaildCommandTypes,
        data: ValidDataTypes | None = None,
        timeout: float = 0,
    ) -> None:
        """Send a SimpleSerial packet to the target device.

        Converts the command and optional data to the appropriate types,
        builds a packet (with optional COBS encoding, CRC, and terminator),
        and writes it to the target.

        Args:
            cmd (int or str): Command to send. Can be an integer (0-255) or a single-character string.
            data (bytes, bytearray, str, list, tuple, optional): Optional payload data to send.
                Supported types include bytes, bytearray, str (ASCII), list/tuple of integers.
                Defaults to None.
            timeout (float, optional): Timeout in milliseconds for the write operation. Defaults to 0.

        Raises:
            TypeError: If `cmd` or `data` is of an unsupported type.
            ValueError: If `cmd` is out of the byte range (0-255) or if data conversion fails.
        """
        cmd = self._type_convert_cmd(cmd)

        # Packet without data (just send command and terminator)
        if not data:
            buf = bytearray([cmd, 0])
            self.ser.write(buf, timeout)
            return

        # Packet with data (send encoded packet)
        else:
            data = self._type_convert_data(data)
            # Compute CRC over data only
            crc = self._calc_crc(data)

            # Build block = data + crc
            block = data + bytes([crc])

            # COBS encode
            encoded = self._cobs_stuff_data(block)

            # Final packet: cmd + encoded + terminator
            pkt = bytearray([cmd])
            pkt.extend(encoded)
            pkt.append(0x00)

            # Send
            self.ser.write(pkt, timeout)

    def send_ack(self, cmd: VaildCommandTypes, timeout: float = 0) -> None:
        """Send simple acknowledge packet to the target device."""
        self.send_packet(cmd, None, timeout)

    def read_until_reset(self, timeout: float = 250) -> None:
        """Read data from the device until the reset sequence is encountered.

        This method continuously reads from the device using `read_until()`
        until the predefined reset sequence (`self._reset_sequence`) is detected
        at the end of the received data. It is typically used to detect device
        resets or initialization sequences.

        If the reset sequence is not received within the timeout, the method
        calls `flush_on_error()`.

        Args:
            timeout (float, optional): Maximum time in milliseconds to wait
                for the reset sequence before giving up. Defaults to 250.

        Raises:
            TimeoutError: If the reset sequence was not received within
                the specified timeout. The exception message includes the
                data that was received up to that point.
        """
        received_data = self.ser.read_until(self._reset_sequence, timeout)
        if not received_data.endswith(self._reset_sequence):
            self._flush_on_error()
            raise TimeoutError(
                f"read_until_reset timed out. Received data: {received_data}"
            )

    def read_packet(self, timeout: float = 250) -> tuple[int, bytes | None]:
        """Receive and decode a SimpleSerial packet.

        This method reads data from the serial interface, decodes it according
        to the SimpleSerial protocol, and verifies its CRC. Returns the command
        byte and payload as a tuple.

        Args:
            timeout (float, optional): Timeout in milliseconds to wait for a complete
                packet. Defaults to 250.

        Returns:
            tuple: `(cmd, data)` where:
                - `cmd`  (int): Command byte
                - `data` (bytes): Payload of the packet

        Raises:
            TimeoutError: If no complete packet is received before the timeout.
            ValueError: If decoding fails or the CRC check fails.

        Example:
            >>> cmd, data = obj.read_packet(timeout=500)
            >>> print(cmd, data)
        """
        buf = bytearray()
        buf = self.ser.read_until(self._frame_byte, timeout)

        # TODO: incorrect timeout handling!!!
        if len(buf) == 1:
            if (
                self.ser.peek_bytes(len(self._reset_sequence) - 1, timeout)
                == self._reset_sequence[1:]
            ):
                self.ser.read_bytes(len(self._reset_sequence) - 1, timeout)
                # TODO: return cmd=0x00 to indicate that reset sequence was received
                # TODO: document this!!!
                return (0, None)
                raise RuntimeError("Received Reset Sequence")
            else:
                raise RuntimeError("Received Empty packet (just frame byte)")

        if not buf.endswith(self._frame_byte):
            raise TimeoutError("receive_packet: Timeout waiting for packet terminator")

        # Strip terminator
        buf = buf[:-1]

        # Packet without data
        if len(buf) == 1:
            cmd = buf[0]
            data = None
            return (cmd, data)

        # Packet with data
        else:
            cmd = buf[0]

            # Extract COBS-encoded block
            encoded = buf[1:]
            decoded = self._cobs_unstuff_data(encoded)
            if len(decoded) < 1:
                raise ValueError("read_packet: decode failed")

            # Split data + CRC
            data, crc = decoded[:-1], decoded[-1]

            # Verify CRC
            if self._calc_crc(data) != crc:
                raise ValueError("read_packet: CRC mismatch")

            return (cmd, data)

    def wait_ack(
        self, command: VaildCommandTypes | None = None, timeout: float = 250
    ) -> None:
        """Wait for an ACK packet from the target device.

        This method waits until the expected ACK sequence is received from the
        target. If a command is provided, the ACK must correspond to that command.
        Otherwise, a generic ACK is expected.

        Internally, this method calls `wait_for_sequence()`. If the ACK is not
        received within the specified timeout, the input buffer may be flushed
        (depending on configuration) and a TimeoutError is raised.

        Args:
            command (VaildCommandTypes | None, optional): Command that the ACK
                should correspond to. If None, waits for a generic ACK.
                Defaults to None.
            timeout (float, optional): Maximum time in milliseconds to wait for
                the ACK. If 0, blocks until the ACK is received. Defaults to 250.

        Raises:
            TimeoutError: If the expected ACK sequence is not received within the
                specified timeout.

        Returns:
            None: Returned when the expected ACK sequence is successfully received.
        """
        if command:
            command = self._type_convert_cmd(command)
            ack_sequence = bytes([command, 0])
        else:
            ack_sequence = bytes([0])

        # read_until will raise TimeoutError automatically if not found
        received_data = self.ser.read_until(ack_sequence, timeout=timeout)

        # Make sure there was no unexpected data before the expected sequence
        if len(received_data) != len(ack_sequence):
            raise ValueError(
                f"Protocol Violation: Received unexpected data before ACK. "
                f"Expected {ack_sequence!r}, but got {received_data!r}"
            )

    # def write(
    #     self,
    #     data: ValidDataTypes,
    #     timeout: float = 0,
    # ) -> None:
    #     """Writes data to the target over serial.

    #     Args:
    #         data (str): Data to write over serial.
    #         timeout (float or None): Wait <timeout> seconds for write buffer to clear.
    #             If None, block for a long time. If 0, return immediately. Defaults to 0.

    #     Raises:
    #         Warning: Target not connected
    #     """
    #     data = self._type_convert_data(data)

    #     self.ser.write(data, timeout)

    # # Serial buffer status
    # def in_waiting(self) -> int:
    #     """Returns the number of characters available from the serial buffer.

    #     Returns:
    #         The number of characters available via a target.read() call.
    #     """
    #     return self.ser.inWaiting()

    # def flush(self) -> None:
    #     """Removes all data from the serial buffer."""
    #     self.ser.flush()

    # def in_waiting_tx(self) -> int:
    #     """Returns the number of characters waiting to be sent by the ChipWhisperer.

    #     Requires firmware version >= 0.2 for the CWLite/Nano and firmware version and
    #     firmware version >= 1.2 for the CWPro.

    #     Returns:
    #         The number of characters waiting to be sent to the target
    #     """
    #     return self.ser.inWaitingTX()
