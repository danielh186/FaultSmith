# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Driver for controlling targets via OpenOCD using the TCL RPC interface.

This module provides the :class:`OpenOCD` class which allows automated
connection and communication with an OpenOCD server. It supports starting and
managing an OpenOCD subprocess, as well as sending commands to control the
target (e.g., halt, resume, step, memory read/write).

TOdO:
        When enabled, OpenOCD background auto-polling is disabled via
        ``poll off`` because OpenOCD's background status queries automatically
        clear or acknowledge the target's sticky hardware reset flags (such as
        the clear-on-read ``S_RESET_ST`` bit in ARM ``DHCSR`` or acknowledged
        bits in RISC-V ``DMSTATUS``) before the driver can explicitly read them.
        Explicit architecture-specific hardware reset monitoring is then
        performed during polling:

"""

__doc_title__ = "OpenOCD"

import logging
import re
import socket
import struct
import subprocess
import threading
import time
from dataclasses import dataclass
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


@dataclass
class Breakpoint:
    """Representation of a target breakpoint."""

    #: Memory address of the breakpoint.
    address: int

    #: Whether the breakpoint is a hardware breakpoint (True) or software (False).
    hardware: bool = True

    def __repr__(self) -> str:
        """Return string representation with hex address and breakpoint type."""
        bp_type = "hw" if self.hardware else "sw"
        return f"Breakpoint(address={hex(self.address)}, type='{bp_type}')"


class OpenOCD:
    """Driver for managing and interacting with an OpenOCD instance."""

    #: The hostname or IP address of the OpenOCD server.
    host: str

    #: The port of the OpenOCD TCL RPC interface.
    port: int

    #: Command used to start OpenOCD, if managed by this driver.
    openocd_cmd: str | list[str] | None

    #: The target architecture ('riscv', ... TODO: add supported archs).
    architecture: str

    #: The underlying socket connection to the server.
    _socket: socket.socket | None

    #: The OpenOCD subprocess, if managed.
    _process: subprocess.Popen[bytes] | None

    #: Whether a target hardware reset has been detected and latched.
    _reset_latched: bool

    #: Whether OpenOCD TCL hooks for reset detection are enabled.
    _reset_detection_enabled: bool

    #: Whether the Python-side background auto-polling thread is active.
    _auto_polling_enabled: bool

    #: The background auto-polling thread.
    _auto_poll_thread: threading.Thread | None

    #: The stop event for the background auto-polling thread.
    _auto_poll_stop_event: threading.Event | None

    #: Lock for synchronizing TCL RPC command sending.
    _lock: threading.Lock

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 6666,
        openocd_cmd: str | list[str] | None = None,
        architecture: str | None = "auto",
    ) -> None:
        """Initialize the OpenOCD driver.

        Args:
            host: The hostname or IP address of the OpenOCD server. Defaults to
                "127.0.0.1".
            port: The TCL RPC port of the OpenOCD server. Defaults to 6666.
            openocd_cmd: A command string or list of arguments to start OpenOCD
                in the background. If a string is provided, it is executed in a
                bash shell. If None, connects to a running server. Defaults to None.
            architecture: The explicit target architecture ('riscv', 'cortex_m',
                etc.). Defaults to "auto", which attempts to auto-detect upon connection.
        """
        self.host = host
        self.port = port
        self.openocd_cmd = openocd_cmd
        self.architecture = architecture.lower()
        self._socket = None
        self._process = None
        self._reset_latched = False
        self._reset_detection_enabled = False
        self._auto_polling_enabled = False
        self._auto_poll_thread = None
        self._auto_poll_stop_event = None
        self._lock = threading.Lock()

    def connect(self) -> None:
        """Connect to the OpenOCD server, optionally starting it first.

        # TODO: disables polling

        Examples:
            Start OpenOCD using a standard list of arguments (normal execution):

            .. code-block:: python

                openocd_driver = OpenOCD(openocd_cmd=["openocd", "-f", "board/stm32f4.cfg"])
                openocd_driver.connect()

            Start OpenOCD using a shell command string (e.g., for ESP-IDF):

            .. code-block:: python

                cmd = (
                    "source ~/.espressif/tools/activate_idf_v6.0.1.sh && "
                    "exec openocd -c 'adapter usb location 1-6.4.4' "
                    "-f board/esp32c6-builtin.cfg"
                )
                openocd_driver = OpenOCD(openocd_cmd=cmd)
                openocd_driver.connect()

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
        with self._lock:
            self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._socket.settimeout(5.0)
            try:
                self._socket.connect((self.host, self.port))
            except OSError as e:
                self._socket = None
                raise ConnectionError(
                    f"Failed to connect to OpenOCD at {self.host}:{self.port}."
                ) from e

        self.send_command("poll off")

        if self.architecture == "auto":
            try:
                self.architecture = self._detect_architecture()
                print(f"Auto detected architecture: {self.architecture}")
            except Exception:
                self.disconnect()
                raise

    def disconnect(self) -> None:
        """Disconnect from the OpenOCD server and terminate any subprocess."""
        self._stop_auto_polling()

        with self._lock:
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
    def send_command(self, cmd: str, timeout_ms: float | None = 5000.0) -> str:
        """Send a raw command to OpenOCD and return the response.

        TODO: add comment about polling

        Args:
            cmd: The command string to send.
            timeout_ms: Optional timeout in milliseconds to wait for the
                response. Defaults to 5000.0 (5 seconds).

        Returns:
            The response string from OpenOCD.

        Raises:
            ConnectionError: If the socket is not connected or fails.
            TimeoutError: If receiving the response times out.
        """
        if self._socket is None:
            raise ConnectionError("Socket is not connected.")

        with self._lock:
            # Flush any stale data (e.g., asynchronous events) from the receive buffer
            # before sending the new command to maintain request-response sync.
            self._socket.setblocking(False)
            try:
                while self._socket.recv(4096):
                    pass
            except (BlockingIOError, OSError):
                pass
            finally:
                if timeout_ms is not None:
                    self._socket.settimeout(timeout_ms / 1000.0)
                else:
                    self._socket.settimeout(None)
            
            rx_buffer = bytearray()

            # Send command
            command_bytes = (cmd + "\x1a").encode("utf-8")
            try:
                self._socket.sendall(command_bytes)
            except OSError as e:
                raise ConnectionError("Failed to send command to OpenOCD.") from e

            # Receive response in 4096 byte chunks until the \x1a
            # terminator is received.
            while b"\x1a" not in rx_buffer:
                try:
                    chunk = self._socket.recv(4096)
                except TimeoutError as e:
                    raise TimeoutError("Command to OpenOCD timed out.") from e
                except OSError as e:
                    raise ConnectionError("Failed to receive data from OpenOCD.") from e

                if not chunk:
                    break
                rx_buffer.extend(chunk)

            if b"\x1a" in rx_buffer:
                idx = rx_buffer.index(b"\x1a")
                response = rx_buffer[:idx]
            else:
                response = rx_buffer[:]

            return response.decode("utf-8").strip()

    @requires_connection
    def poll(self, timeout: float = 0.5) -> str:
        """Explicitly poll the target for its current state over TCL.

        When reset detection is enabled, also executes reset detection checks
        so any reset observed during polling is latched into the private ``_reset_latched``
        variable and can be read via the :attr:`reset_detected` property.

        Args:
            timeout: Maximum time in seconds to keep retrying if USB connection
                errors occur. Defaults to 0.5.

        Returns:
            The captured output of the OpenOCD poll command.
        """
        # if self._reset_detection_enabled:
        #     self._detect_reset()
        poll_out = self.send_command('capture "poll"')
        
        # If USB-JTAG disconnected due to target chip reset, wait briefly and retry poll
        start_time = time.time()
        while any(
            err in poll_out
            for err in (
                "LIBUSB_ERROR_NO_DEVICE",
                "polling failed",
                "error code = -104",
                "scan failed",
                "missing data from bitq interface",
            )
        ):
            if time.time() - start_time >= timeout:
                break
            time.sleep(0.2)
            poll_out += "\n" + self.send_command('capture "poll"')

        if self._reset_detection_enabled and any( # TODO: currently (esp32c6 risc-v) the reset is only detected by this hack and not by reading the registers. FIX!
            marker in poll_out
            for marker in (
                "unexpectedly reset",
                "Reset cause",
                "reset detected",
                "reset halted",
                # "LIBUSB_ERROR_NO_DEVICE",
                # "polling failed",
                # "error code = -104",
                # "scan failed",
                # "missing data from bitq interface",
            )
        ):
            self._reset_latched = True
        return poll_out


    # ---------------------------------------------------------------------------- #
    #                        Unexpected Reset Detection                            #
    # ---------------------------------------------------------------------------- #

    @property
    @requires_connection
    def reset_detection_enabled(self) -> bool:
        """The active state of hardware reset detection over TCL.

        * For RISC-V targets, it monitors Debug Module status register
          ``DMSTATUS`` (0x11) bits 18 and 19 and acknowledges via ``DMCONTROL``
          (0x10) when polling.
        * For ARM Cortex-M targets, it monitors the Debug Halting Control
          and Status Register (``DHCSR`` at 0xE000EDF0) bit 25
          (``S_RESET_ST``) when polling.
        * Custom reset detection mechanisms can be implemented by overriding
          the :meth:`_detect_reset` method.

        Setting this property to ``True`` clears any previously latched reset flag.
        Setting it to ``False`` deactivates checking during polling.

        Examples:
            .. code-block:: python

                openocd_driver.reset_detection_enabled = True
                if openocd_driver.reset_detection_enabled:
                    print("Reset monitoring is active")
        """
        return self._reset_detection_enabled

    @reset_detection_enabled.setter
    @requires_connection
    def reset_detection_enabled(self, value: bool) -> None:
        if value:
            if self.architecture not in ("riscv", "cortex_m", "generic"):
                raise ValueError(
                    "Reset detection is not implemented for architecture: "
                    f"{self.architecture}"
                )
            self.reset_detected = False
            self._reset_detection_enabled = True
        else:
            self._reset_detection_enabled = False

    @property
    @requires_connection
    def reset_detected(self) -> bool:
        """The latched state of unexpected target hardware resets.

        When read, triggers an explicit poll of the target and checks whether
        a reset occurred since the flag was last cleared.
        
        Setting this property to ``False`` explicitly polls the target to
        consume any pending hardware reset flags and clears the internal
        Python latch. Setting it to ``True`` manually latches a reset event.

        Examples:
            .. code-block:: python

                if openocd_driver.reset_detected:
                    print("Target reset!")
                    openocd_driver.reset_detected = False
        """
        try:
            self.poll(timeout=5.0)
            return self._reset_latched
        except Exception:
            return False

    @reset_detected.setter
    @requires_connection
    def reset_detected(self, value: bool) -> None:
        if not value:
            try:
                self.poll(timeout=1.0)
            except Exception:
                pass
        self._reset_latched = value


    # ---------------------------------------------------------------------------- #
    #                                 Flow Control                                 #
    # ---------------------------------------------------------------------------- #

    @requires_connection
    def get_state(self) -> str:
        """Get the current execution state of the target.

        Returns:
            The state string returned by OpenOCD (e.g., 'halted', 'running').
        """
        try:
            self.poll()
        except Exception:
            pass
        target = self._get_current_target()
        return self.send_command(f"{target} curstate")

    @requires_connection
    def halt(self) -> None:
        """Halt the target execution immediately."""
        self.send_command("halt")

    @requires_connection # TODO: legacy
    def is_halted(self) -> bool:
        """Check whether the target CPU is currently halted.

        Returns:
            True if the target state is 'halted', False otherwise.
        """
        state = self.get_state()
        return state == "halted"

    @requires_connection
    def wait_for_halt(self, timeout_ms: int = 5000) -> None:
        """Wait until the target has entered the halted state.

        Args:
            timeout_ms: The maximum time to wait in milliseconds. Defaults to 5000.

        Raises:
            RuntimeError: If the target does not halt within the timeout.
        """
        # Poll the target state until it halts or times out
        end_time = time.time() + timeout_ms / 1000.0
        while time.time() < end_time:
            if self.is_halted():
                return
            time.sleep(0.001)
        raise TimeoutError(f"Target did not halt within {timeout_ms}ms.")

    @requires_connection
    def resume(self) -> None:
        """Resume execution of the target."""
        self.send_command("resume")

    @requires_connection
    def step(self) -> None:
        """Step the target by a single instruction."""
        self.send_command("step")

    @requires_connection
    def reset(self, mode: str = "run") -> None:
        """Reset the target microcontroller.

        Args:
            mode: The reset mode. Valid options typically include 'run',
                'halt', or 'init'. Defaults to 'run'.
        """
        self.send_command(f"reset {mode}")

    # ---------------------------------------------------------------------------- #
    #                                   Registers                                  #
    # ---------------------------------------------------------------------------- #

    @requires_connection
    def read_register(self, reg_name: str) -> int:
        """Read the value of a specific CPU register.

        Args:
            reg_name: The name of the register to read (e.g., 'pc', 'r0').

        Returns:
            The integer value of the register.

        Raises:
            RuntimeError: If the register value cannot be parsed or if the
                response does not match the requested register.
        """
        response = self.send_command(f"reg {reg_name}")
        
        parts = response.split(":")
        if len(parts) >= 2:
            # Validate that the requested register name is actually in the response prefix
            # e.g. "s3 (/32): 0x00000000" -> prefix is "s3 (/32)"
            clean_prefix = re.sub(r"[^a-zA-Z0-9_-]", " ", parts[0])
            if reg_name not in clean_prefix.split():
                print(f"Reg name '{reg_name}' not in prefix '{clean_prefix}'")
                raise RuntimeError(
                    f"Register name mismatch. Expected '{reg_name}', "
                    f"but got response: '{response}'"
                )

            val_str = parts[-1].strip()
            if val_str.lower().startswith("0x"):
                return int(val_str, 16)
            try:
                return int(val_str)
            except ValueError:
                pass

        # If the format lacks a colon, still ensure the register name is present
        clean_resp = re.sub(r"[^a-zA-Z0-9_-]", " ", response)
        if reg_name not in clean_resp.split():
            raise RuntimeError(
                f"Register name mismatch. Expected '{reg_name}', "
                f"but got response: '{response}'"
            )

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


    # ---------------------------------------------------------------------------- #
    #                                    Memory                                    #
    # ---------------------------------------------------------------------------- #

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


    # ---------------------------------------------------------------------------- #
    #                                  Breakpoints                                 #
    # ---------------------------------------------------------------------------- #

    @requires_connection
    def get_breakpoints(self) -> list[Breakpoint]:
        """Get all breakpoints.

        Returns:
            A list of :class:`Breakpoint` instances currently set on the target.
        """
        response = self.send_command("bp")
        breakpoints: list[Breakpoint] = []
        for line in response.splitlines():
            line_lower = line.lower()
            if "breakpoint" in line_lower:
                match = re.search(r"addr(?:ess)?=(0x[0-9a-fA-F]+)", line, re.IGNORECASE)
                if not match:
                    match = re.search(r"\b(0x[0-9a-fA-F]{4,})\b", line, re.IGNORECASE)
                if match:
                    addr = int(match.group(1), 16)
                    is_hw = "hw" in line_lower or "hardware" in line_lower
                    breakpoints.append(Breakpoint(address=addr, hardware=is_hw))
        return breakpoints

    @requires_connection
    def set_breakpoint(self, address: int, hardware: bool = True) -> None:
        """Set a breakpoint at the given address.

        Args:
            address: The memory address for the breakpoint.
            hardware: Whether to use a hardware breakpoint. Defaults to True.

        Returns:
            The response from OpenOCD.
        """
        cmd = f"bp {hex(address)} 2 hw" if hardware else f"bp {hex(address)} 2"
        return self.send_command(cmd)

    @requires_connection
    def remove_breakpoint(self, address: int) -> None:
        """Remove a breakpoint at the given address.

        Args:
            address: The memory address of the breakpoint to remove.
        """
        self.send_command(f"rbp {hex(address)}")

    @requires_connection
    def remove_all_breakpoints(self) -> None:
        """Remove all breakpoints."""
        self.send_command("rbp all")


    # ---------------------------------------------------------------------------- #
    #                                 Auto Polling                                 #
    # ---------------------------------------------------------------------------- #

    @property
    def lock(self) -> threading.Lock:
        """The lock used to synchronize OpenOCD TCL socket access.

        This lock serializes all socket reads and writes. When Python-side background
        auto-polling is active, the background thread periodically acquires this
        lock. If you need to perform multiple consecutive, atomic commands without
        interleaving background poll commands, you can acquire this lock manually.

        Examples:
            .. code-block:: python

                # Safely execute multiple commands atomically:
                with openocd_driver.lock:
                    openocd_driver.send_command("halt")
                    openocd_driver.send_command("resume")
        """
        return self._lock

    @property
    @requires_connection
    def auto_polling_enabled(self) -> bool:
        """The active state of Python-side background auto-polling.

        When enabled, a background thread is spawned to periodically call
        :meth:`poll` to update the target state and check for unexpected resets.

        Examples:
            .. code-block:: python

                openocd_driver.auto_polling_enabled = True
                if openocd_driver.auto_polling_enabled:
                    print("Background auto-polling is active")
        """
        return self._auto_polling_enabled

    @auto_polling_enabled.setter
    @requires_connection
    def auto_polling_enabled(self, value: bool) -> None:
        if value:
            if not self._auto_polling_enabled:
                self._start_auto_polling()
        else:
            if self._auto_polling_enabled:
                self._stop_auto_polling()


    def _start_auto_polling(self) -> None:
        """Start the background auto-polling thread.

        :meta private:
        """
        self._auto_poll_stop_event = threading.Event()
        self._auto_poll_thread = threading.Thread(
            target=self._auto_poll_loop,
            daemon=True,
            name="OpenOCDAutoPoll",
        )
        self._auto_polling_enabled = True
        self._auto_poll_thread.start()

    def _stop_auto_polling(self) -> None:
        """Stop the background auto-polling thread.

        :meta private:
        """
        if self._auto_poll_stop_event is not None:
            self._auto_poll_stop_event.set()
        if self._auto_poll_thread is not None:
            self._auto_poll_thread.join(timeout=2.0)
        self._auto_poll_thread = None
        self._auto_poll_stop_event = None
        self._auto_polling_enabled = False

    def _auto_poll_loop(self) -> None:
        """Run the background auto-polling loop.

        :meta private:
        """
        while (
            self._auto_poll_stop_event is not None
            and not self._auto_poll_stop_event.is_set()
        ):
            try:
                if self.is_connected:
                    self.poll()
            except Exception as e:
                logger.warning(f"Background auto-polling failed: {e}")

            if self._auto_poll_stop_event is not None:
                self._auto_poll_stop_event.wait(timeout=0.1)

    # ---------------------------------------------------------------------------- #
    #                                Private helpers                               #
    # ---------------------------------------------------------------------------- #

    @requires_connection
    def _get_current_target(self) -> str:
        """Get the name of the currently selected OpenOCD target.

        Returns:
            The string identifier of the current target.
        """
        try:
            return self.send_command("target current")
        except Exception:
            return "esp32c6"

    @requires_connection
    def _detect_architecture(self) -> str:
        """Detect the architecture of the current OpenOCD target.

        :meta private:

        Returns:
            The detected architecture string ('riscv', 'cortex_m', or 'generic').
        """
        try:
            target_name = self._get_current_target()
            try:
                t_type = self.send_command(f"{target_name} cget -type").strip().lower()
            except Exception:
                t_type = ""
            combined = f"{target_name.lower()} {t_type}"
            riscv_identifiers = (
                "riscv",
                "rv32",
                "rv64",
                "esp32c",
                "esp32h",
                "esp32p",
                "eclic",
                "fe310",
                "gd32v",
                "k210",
                "ch32v",
            )
            cortex_m_identifiers = (
                "cortex_m",
                "cortex-m",
                "cortexm",
                "stm32",
                "nrf5",
                "rp2040",
                "samd",
            )
            if any(ident in combined for ident in riscv_identifiers):
                return "riscv"
            if any(ident in combined for ident in cortex_m_identifiers):
                return "cortex_m"
            # try:
            #     res = self.send_command("riscv dmi_read 0x11")
            #     if "invalid" not in res.lower() and "error" not in res.lower():
            #         return "riscv"
            # except Exception:
            #     pass
        except Exception:
            pass
        return "generic"

    # @requires_connection
    # def _detect_reset(self) -> bool:
    #     """Check target status registers directly to detect hardware resets.

    #     Returns:
    #         True if a reset was detected in the architecture status register,
    #         False otherwise.
    #     """
    #     try:
    #         if self.architecture == "riscv":
    #             status_str = self.send_command('capture "riscv dmi_read 0x11"')
    #             val_str = [w for w in status_str.split() if "0x" in w.lower()]
    #             if not val_str:
    #                 return False
    #             status = int(val_str[-1], 0)
    #             if (status & 0x60000) != 0:
    #                 dmcontrol = 0x10000001
    #                 try:
    #                     target = self._get_current_target()
    #                     state_str = self.send_command(f"{target} curstate")
    #                     if "halted" in state_str.lower():
    #                         dmcontrol |= 0x80000000
    #                 except Exception:
    #                     pass
    #                 self.send_command(
    #                     f'capture "riscv dmi_write 0x10 0x{dmcontrol:08x}"'
    #                 )
    #                 self._reset_latched = True
    #                 return True

    #     except Exception as e:
    #         print(f"Testing riscv registers failed: {e}")
    #         pass
    #     return False
