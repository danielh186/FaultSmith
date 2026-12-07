# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Driver for controlling targets via OpenOCD using the TCL RPC interface.

This module provides the :class:`OpenOCD` class which allows automated
connection and communication with an OpenOCD server. It supports starting and
managing an OpenOCD subprocess, as well as sending commands to control the
target (e.g., halt, resume, step, memory read/write).
"""

__doc_title__ = "OpenOCD"

import logging
import re
import socket
import struct
import subprocess
import time
from functools import wraps
from typing import Any, Callable, TypeVar, cast

from ..communication.utils import BytesCompatible, convert_to_bytes

logger = logging.getLogger(__name__)

T = TypeVar("T")


def requires_connection(method: Callable[..., T]) -> Callable[..., T]:
    """Enforsce that the driver is connected before calling the decorated method.

    :meta private:

    Args:
        method: The method to decorate.

    Returns:
        The wrapped method.

    Raises:
        RuntimeError: If the driver is not connected.
    """

    @wraps(method)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> T:
        if not getattr(self, "is_connected", False):
            raise RuntimeError("OpenOCD is not connected. Call connect() first.")
        return method(self, *args, **kwargs)

    return cast(Callable[..., T], wrapper)


class OpenOCD:
    """Driver for managing and interacting with an OpenOCD instance."""

    #: The hostname or IP address of the OpenOCD server.
    host: str

    #: The port of the OpenOCD TCL RPC interface.
    port: int

    #: Command used to start OpenOCD, if managed by this driver.
    openocd_cmd: str | list[str] | None

    #: The underlying socket connection to the server.
    _socket: socket.socket | None

    #: The OpenOCD subprocess, if managed.
    _process: subprocess.Popen[bytes] | None

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 6666,
        openocd_cmd: str | list[str] | None = None,
    ) -> None:
        """Initialize the OpenOCD driver.

        Args:
            host: The hostname or IP address of the OpenOCD server. Defaults to
                "127.0.0.1".
            port: The TCL RPC port of the OpenOCD server. Defaults to 6666.
            openocd_cmd: A command string or list of arguments to start OpenOCD
                in the background. If a string is provided, it is executed in a
                bash shell. If None, connects to a running server. Defaults to None.
        """
        self.host = host
        self.port = port
        self.openocd_cmd = openocd_cmd
        self._socket = None
        self._process = None

    def connect(self) -> None:
        """Connect to the OpenOCD server, optionally starting it first.

        Examples:
            Start OpenOCD using a standard list of arguments (normal execution):

            .. code-block:: python

                driver = OpenOCD(openocd_cmd=["openocd", "-f", "board/stm32f4.cfg"])
                driver.connect()

            Start OpenOCD using a shell command string (e.g., for ESP-IDF):

            .. code-block:: python

                cmd = (
                    "source ~/.espressif/tools/activate_idf_v6.0.1.sh && "
                    "exec openocd -c 'adapter usb location 1-6.4.4' "
                    "-f board/esp32c6-builtin.cfg"
                )
                driver = OpenOCD(openocd_cmd=cmd)
                driver.connect()

        Raises:
            ConnectionError: If the socket connection fails.
        """
        if self.openocd_cmd is not None and self._process is None:
            if isinstance(self.openocd_cmd, str):
                logger.info(f"Starting OpenOCD via shell: {self.openocd_cmd}")
                self._process = subprocess.Popen(
                    self.openocd_cmd,
                    shell=True,
                    executable="/bin/bash",
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                logger.info(f"Starting OpenOCD: {' '.join(self.openocd_cmd)}")
                self._process = subprocess.Popen(
                    self.openocd_cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            time.sleep(1.0)  # Give OpenOCD time to start up

        logger.info(f"Connecting to OpenOCD TCL RPC at {self.host}:{self.port}")
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.settimeout(5.0)
        try:
            self._socket.connect((self.host, self.port))
        except OSError as e:
            raise ConnectionError(
                f"Failed to connect to OpenOCD at {self.host}:{self.port}."
            ) from e

    def disconnect(self) -> None:
        """Disconnect from the OpenOCD server and terminate any subprocess."""
        if self._socket is not None:
            self._socket.close()
            self._socket = None

        if self._process is not None:
            logger.info("Terminating OpenOCD subprocess.")
            self._process.terminate()
            try:
                self._process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self._process.kill()
            self._process = None

    @property
    def is_connected(self) -> bool:
        """The connection state of the OpenOCD server.

        Returns:
            True if the socket is connected, False otherwise.
        """
        return self._socket is not None

    @requires_connection
    def send_command(self, cmd: str) -> str:
        """Send a raw command to OpenOCD and return the response.

        Args:
            cmd: The command string to send.

        Returns:
            The response string from OpenOCD.

        Raises:
            ConnectionError: If the socket is not connected or fails.
        """
        if self._socket is None:
            raise ConnectionError("Socket is not connected.")

        command_bytes = (cmd + "\x1a").encode("utf-8")
        try:
            self._socket.sendall(command_bytes)
        except OSError as e:
            raise ConnectionError("Failed to send command to OpenOCD.") from e

        response = b""
        while True:
            try:
                chunk = self._socket.recv(4096)
            except OSError as e:
                raise ConnectionError("Failed to receive data from OpenOCD.") from e

            if not chunk:
                break
            response += chunk
            if b"\x1a" in response:
                break

        return response.decode("utf-8").strip("\x1a").strip()

    @requires_connection
    def reset(self, mode: str = "run") -> None:
        """Reset the target microcontroller.

        Args:
            mode: The reset mode. Valid options typically include 'run',
                'halt', or 'init'. Defaults to 'run'.
        """
        self.send_command(f"reset {mode}")

    @requires_connection
    def halt(self) -> None:
        """Halt the target execution immediately."""
        self.send_command("halt")

    @requires_connection
    def wait_for_halt(self, timeout_ms: int = 5000) -> None:
        """Wait until the target has entered the halted state.

        Args:
            timeout_ms: The maximum time to wait in milliseconds. Defaults to 5000.

        Raises:
            RuntimeError: If the target does not halt within the timeout.
        """
        response = self.send_command(f"wait_halt {timeout_ms}")
        if "timeout" in response.lower():
            raise RuntimeError(f"Target did not halt within {timeout_ms}ms.")

    @requires_connection
    def resume(self) -> None:
        """Resume execution of the target."""
        self.send_command("resume")

    @requires_connection
    def step(self) -> None:
        """Step the target by a single instruction."""
        self.send_command("step")

    @requires_connection
    def read_register(self, reg_name: str) -> int:
        """Read the value of a specific CPU register.

        Args:
            reg_name: The name of the register to read (e.g., 'pc', 'r0').

        Returns:
            The integer value of the register.

        Raises:
            RuntimeError: If the register value cannot be parsed.
        """
        response = self.send_command(f"reg {reg_name}")
        parts = response.split(":")
        if len(parts) >= 2:
            val_str = parts[-1].strip()
            if val_str.lower().startswith("0x"):
                return int(val_str, 16)
            try:
                return int(val_str)
            except ValueError:
                pass

        for token in response.split():
            if token.lower().startswith("0x"):
                return int(token, 16)

        raise RuntimeError(f"Could not parse register value from response: {response}")

    @requires_connection
    def write_register(self, reg_name: str, value: int) -> None:
        """Write a value to a specific CPU register.

        Args:
            reg_name: The name of the register to write.
            value: The integer value to write.
        """
        self.send_command(f"reg {reg_name} {hex(value)}")

    @requires_connection
    def read_memory(self, address: int, count: int, width: int = 32) -> bytes:
        """Read a block of memory from the target.

        Args:
            address: The starting memory address.
            count: The number of elements to read.
            width: The bit width of each element (8, 16, 32, or 64). Defaults to 32.

        Returns:
            The binary data read from memory as bytes.

        Raises:
            ValueError: If an unsupported bit width is provided.
        """
        if width == 8:
            cmd = f"mdb {hex(address)} {count}"
            fmt = "<B"
        elif width == 16:
            cmd = f"mdh {hex(address)} {count}"
            fmt = "<H"
        elif width == 32:
            cmd = f"mdw {hex(address)} {count}"
            fmt = "<I"
        elif width == 64:
            cmd = f"mdd {hex(address)} {count}"
            fmt = "<Q"
        else:
            raise ValueError(f"Unsupported memory read width: {width}")

        response = self.send_command(cmd)

        byte_data = bytearray()
        for line in response.splitlines():
            parts = line.split(":")
            if len(parts) == 2:
                data_tokens = parts[1].strip().split()
                for token in data_tokens:
                    val = int(token, 16)
                    byte_data.extend(struct.pack(fmt, val))

        return bytes(byte_data)

    @requires_connection
    def write_memory(
        self, address: int, data: BytesCompatible, width: int = 32
    ) -> None:
        """Write a block of memory to the target.

        Args:
            address: The starting memory address.
            data: The data to write, compatible with byte conversion.
            width: The bit width of each element (8, 16, 32, or 64). Defaults to 32.

        Raises:
            ValueError: If an unsupported bit width is provided,
                or data length is invalid.
            TypeError: If data is of an unsupported type.
        """
        data_bytes = convert_to_bytes(data)
        bytes_per_element = width // 8
        if width not in (8, 16, 32, 64):
            raise ValueError(f"Unsupported memory write width: {width}")

        if len(data_bytes) % bytes_per_element != 0:
            raise ValueError(
                f"Data length ({len(data_bytes)}) is not a multiple of the "
                f"element width in bytes ({bytes_per_element})."
            )

        if width == 8:
            cmd_prefix = "mwb"
            fmt = "<B"
        elif width == 16:
            cmd_prefix = "mwh"
            fmt = "<H"
        elif width == 32:
            cmd_prefix = "mww"
            fmt = "<I"
        elif width == 64:
            cmd_prefix = "mwd"
            fmt = "<Q"
        else:
            raise ValueError(f"Unsupported memory write width: {width}")

        for i in range(0, len(data_bytes), bytes_per_element):
            chunk = data_bytes[i : i + bytes_per_element]
            val = struct.unpack(fmt, chunk)[0]
            curr_addr = address + i
            self.send_command(f"{cmd_prefix} {hex(curr_addr)} {hex(val)}")

    @requires_connection
    def set_breakpoint(self, address: int, hardware: bool = True) -> None:
        """Set a breakpoint at the given address.

        Args:
            address: The memory address for the breakpoint.
            hardware: Whether to use a hardware breakpoint. Defaults to True.
        """
        hw_flag = "hw" if hardware else "sw"
        self.send_command(f"bp {hex(address)} 2 {hw_flag}")

    @requires_connection
    def remove_breakpoint(self, address: int) -> None:
        """Remove a breakpoint at the given address.

        Args:
            address: The memory address of the breakpoint to remove.
        """
        self.send_command(f"rbp {hex(address)}")

    @requires_connection
    def program_flash(self, filename: str, address: int | None = None) -> None:
        """Write a firmware image to the target's flash memory.

        Args:
            filename: The path to the image file (.bin, .hex, .elf).
            address: The starting address to write to (required for .bin files).
                Defaults to None.
        """
        cmd = f"program {filename}"
        if address is not None:
            cmd += f" {hex(address)}"

        self.send_command(cmd)

    @requires_connection
    def get_all_registers(self) -> dict[str, dict[str, Any]]:
        """Retrieve all CPU registers and parse their contents.

        Returns:
            A dictionary mapping register names to their details. Each register
            dictionary contains:
                - 'name' (str): The register name.
                - 'size' (int): The register size in bits.
                - 'value' (bytes | None): The register value, or None if unavailable.
                - 'comment' (str | None): Additional comments, or None if unavailable.
        """
        response = self.send_command("reg")
        pattern = re.compile(
            r"^\(\d+\)\s+([a-zA-Z0-9_]+)\s*\(\/(\d+)\)"
            r"(?:\s*\:\s*(?:0x)?([0-9a-fA-F]+))?(?:\s*\(([^)]+)\))?"
        )

        regs = {}
        for line in response.splitlines():
            line = line.strip()
            match = pattern.search(line)
            if match:
                name = match.group(1)
                size = int(match.group(2))
                val_hex = match.group(3)
                comment = match.group(4)

                if val_hex is None:
                    # OpenOCD sometimes omits values if they are not cached.
                    # Force read the specific register to get its value.
                    try:
                        force_resp = self.send_command(f"reg {name} force")
                        force_match = re.search(
                            r"(?:\:\s*(?:0x)?([0-9a-fA-F]+))", force_resp
                        )
                        if force_match:
                            val_hex = force_match.group(1)
                    except Exception as e:
                        logger.warning(f"Failed to force read register {name}: {e}")

                if val_hex is not None:
                    if len(val_hex) % 2 != 0:
                        val_hex = "0" + val_hex
                    value = bytes.fromhex(val_hex)
                else:
                    value = None

                regs[name] = {
                    "name": name,
                    "size": size,
                    "value": value,
                    "comment": comment,
                }
        return regs
