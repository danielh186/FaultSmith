# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Control a target through OpenOCD's Tcl RPC interface.

While connected, OpenOCD's background polling is switched off, because polling
reads and acknowledges the sticky reset flags of the target before the caller
can see them. Target state is polled explicitly instead.

Reset detection combines two sources: messages OpenOCD logs while any command
runs, and the reset status register of the core (``DHCSR.S_RESET_ST`` on
Cortex-M, ``dmstatus.anyhavereset`` on RISC-V). Resets performed by OpenOCD
itself are not detected.

Examples:
    ESP32-C6 through its built-in USB-JTAG port with the OpenOCD of ESP-IDF:
    flash, stop at a function and classify the effect of a fault.

    .. code-block:: python

        from pathlib import Path

        from faultsmith.drivers.debugging import OpenOCD, OpenOCDServer

        idf = Path.home() / ".espressif/tools/openocd-esp32/<version>/openocd-esp32"
        server = OpenOCDServer(
            ["-f", "board/esp32c6-builtin.cfg"],
            executable=str(idf / "bin/openocd"),
            env={"OPENOCD_SCRIPTS": str(idf / "share/openocd/scripts")},
        )
        APP_MAIN = 0x42000120  # from: riscv32-esp-elf-nm build/app.elf

        with OpenOCD(server=server) as target:
            # ESP32 needs raw binaries with their flash offsets, not the ELF.
            target.program_flash("build/bootloader/bootloader.bin", address=0x0)
            target.program_flash(
                "build/partition_table/partition-table.bin", address=0x8000
            )
            target.program_flash("build/app.bin", address=0x10000)

            target.reset("halt")
            target.set_breakpoint(APP_MAIN)  # hardware, as the code is in flash
            target.resume()
            target.wait_for_halt(timeout=5.0)
            print(hex(target.read_register("pc")), hex(target.read_register("sp")))
            target.remove_breakpoint(APP_MAIN)

            target.reset()
            target.clear_reset()
            inject_fault()  # your glitch
            if target.check_reset(timeout=2.0):
                outcome = "reset"
            elif target.is_halted:  # ESP-IDF halts on a panic while debugged
                outcome = "crashed"
            else:
                outcome = "running"

    STM32F4 through a SEGGER J-Link over SWD: inspect and manipulate a running
    firmware. Needs ``openocd`` on ``PATH``, or pass ``executable``.

    .. code-block:: python

        from faultsmith.drivers.debugging import OpenOCD, OpenOCDServer

        server = OpenOCDServer(
            [
                "-f", "interface/jlink.cfg",
                "-c", "transport select swd",
                "-f", "target/stm32f4x.cfg",
            ]
        )
        CHECK = 0x08000400  # instruction address, from: arm-none-eabi-nm
        RESULT = 0x20000000  # address of a firmware variable

        with OpenOCD(server=server) as target:
            target.program_flash("build/app.elf")  # programmed and verified

            target.reset("halt")
            target.set_breakpoint(CHECK)
            print(target.get_breakpoints())
            target.resume()
            target.wait_for_halt(timeout=2.0)

            target.write_register("r0", 0)  # as if a fault had changed it
            target.step()
            print(target.get_state(), hex(target.read_register("pc")))

            target.write_word(RESULT, target.read_word(RESULT) ^ 1)
            dump = target.read_memory(0x20000000, 64, width=8)
            target.write_memory(0x20001000, dump, width=8)

            target.remove_all_breakpoints()
            target.resume()
            target.halt()
            print(target.send_command("flash banks"))  # any OpenOCD command
"""

from __future__ import annotations

__doc_title__ = "OpenOCD"

import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from os import PathLike
from pathlib import Path
from types import TracebackType
from typing import Literal, Self

from faultsmith.core import (
    requires_connection,
    resolve_existing_file_path,
    tag_errors,
    validate_int,
    validate_positive_finite,
)
from faultsmith.log import SourceLogger, fmt, get_logger

from . import openocd_protocol as protocol
from .common import Breakpoint, DebugError, TargetState
from .openocd_server import OpenOCDServer

#: Target architecture, deciding how hardware resets are detected.
type Architecture = Literal["auto", "cortex_m", "riscv", "generic"]

#: Oldest supported OpenOCD release (first with ``read_memory``).
_MIN_VERSION: tuple[int, int] = (0, 12)

#: Log messages OpenOCD prints when a target reset on its own or was reset.
_RESET_MARKERS: tuple[str, ...] = (
    "unexpectedly reset",
    "external reset detected",
)

#: Log messages showing that a ``poll`` did not reach the target, although the
#: command itself reports success.
_POLL_FAILURE_MARKERS: tuple[str, ...] = (
    "polling failed",
    "Polling target",
    "scan failed",
    "LIBUSB_ERROR",
)

#: Substrings of ``target cget -type`` identifying RISC-V targets, including
#: vendor types named after the chip.
_RISCV_TYPES: tuple[str, ...] = ("riscv", "esp32c", "esp32h", "esp32p")

#: Substrings of ``target cget -type`` identifying Cortex-M targets.
_CORTEX_M_TYPES: tuple[str, ...] = ("cortex_m", "hla_target")

#: Address of the Cortex-M Debug Halting Control and Status Register.
_DHCSR: int = 0xE000EDF0

#: ``DHCSR.S_RESET_ST``: set by a reset, cleared by reading.
_DHCSR_S_RESET_ST: int = 1 << 25

#: RISC-V Debug Module register addresses.
_DMCONTROL: int = 0x10
_DMSTATUS: int = 0x11

#: ``dmstatus.anyhavereset`` and ``allhavereset``.
_DMSTATUS_HAVERESET: int = 0b11 << 18

#: ``dmcontrol`` hart selection bits to preserve while acknowledging.
_DMCONTROL_HARTSEL: int = 0x03FFFFC0

#: ``dmcontrol.ackhavereset`` together with ``dmactive``.
_DMCONTROL_ACK: int = (1 << 28) | 1

#: Polls before a target is taken to be running. With background polling off,
#: OpenOCD can need several polls to notice that a core has halted.
_STATE_POLLS: int = 5

#: Seconds to wait for a dying server before reporting a lost connection.
_EXIT_GRACE: float = 0.5

#: File suffixes of images that carry their own load addresses.
_ADDRESSED_SUFFIXES: tuple[str, ...] = (".elf", ".hex", ".ihex", ".s19", ".srec")

#: Memory elements transferred per command.
_CHUNK: int = 1024

#: Access widths in bits supported by ``read_memory`` and ``write_memory``.
_WIDTHS: tuple[int, ...] = (8, 16, 32, 64)


class OpenOCD:
    """Client for a running OpenOCD server.

    Each command is sent and answered atomically, so single calls are safe
    from several threads. Sequences of calls are not atomic.

    Examples:
        Connect to a server that is already running:

        .. code-block:: python

            from faultsmith.drivers.debugging import OpenOCD

            with OpenOCD() as target:
                target.halt()
                pc = target.read_register("pc")
                target.resume()

        Detect a reset caused by a fault:

        .. code-block:: python

            with OpenOCD() as target:
                target.clear_reset()
                inject_fault()
                if target.check_reset():
                    print("target reset")
    """

    #: Host of the Tcl RPC interface.
    _host: str

    #: Port of the Tcl RPC interface.
    _port: int

    #: Server started and stopped along with the connection, or ``None``.
    _server: OpenOCDServer | None

    #: Whether :meth:`connect` started the server.
    _owns_server: bool

    #: Target name requested by the caller, or ``None`` for the current one.
    _requested_target: str | None

    #: Architecture requested by the caller.
    _requested_architecture: Architecture

    #: Name of the connected target.
    _target: str

    #: Architecture of the connected target.
    _architecture: Architecture

    #: Seconds allowed for one command.
    _timeout: float

    #: Connected socket, or ``None``.
    _socket: socket.socket | None

    #: Serializes request and reply pairs.
    _lock: threading.RLock

    #: Whether a reset was seen since the last :meth:`clear_reset`.
    _reset_seen: bool

    #: Whether background polling still has to be switched on again.
    _restore_polling: bool

    #: Structured component logger.
    _logger: SourceLogger

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int | None = None,
        *,
        server: OpenOCDServer | None = None,
        target: str | None = None,
        architecture: Architecture = "auto",
        timeout: float = 5.0,
        label: str | None = None,
    ) -> None:
        """Initialize the client without connecting.

        Args:
            host: Host of the Tcl RPC interface. Defaults to ``"127.0.0.1"``.
            port: Tcl RPC port. Defaults to the port of ``server``, else
                ``6666``.
            server: Server to start in :meth:`connect` and stop in
                :meth:`disconnect`. Defaults to ``None``.
            target: OpenOCD target name to select. Defaults to the current
                target.
            architecture: Overrides detection from the target type. Defaults
                to ``"auto"``.
            timeout: Seconds allowed for one command. Defaults to ``5.0``.
            label: Optional custom log source label. Defaults to ``None``.

        Raises:
            ValueError: If ``port`` differs from the port of ``server``, or
                ``architecture`` or another argument is invalid.
        """
        if architecture not in ("auto", "cortex_m", "riscv", "generic"):
            raise ValueError(f"Unknown architecture: {architecture!r}")
        if port is None:
            port = 6666 if server is None else server.tcl_port
        self._port = validate_int(port, "port", min_value=1, max_value=65535)
        if server is not None and self._port != server.tcl_port:
            raise ValueError(
                f"port {self._port} differs from the tcl_port {server.tcl_port} "
                "of the server."
            )
        self._host = host
        self._timeout = validate_positive_finite(timeout, "timeout")
        self._server = server
        self._owns_server = False
        self._requested_target = target
        self._requested_architecture = architecture
        self._target = ""
        self._architecture = architecture
        self._socket = None
        self._lock = threading.RLock()
        self._reset_seen = False
        self._restore_polling = False
        self._logger = get_logger(
            self,
            instance_id=f"{host}:{self._port}",
            label=(label or "").strip() or None,
        )

    # ------------------------------------------------------------------------ #
    #                                 Connection                               #
    # ------------------------------------------------------------------------ #

    @property
    def host(self) -> str:
        """Host of the Tcl RPC interface."""
        return self._host

    @property
    def port(self) -> int:
        """Port of the Tcl RPC interface."""
        return self._port

    @property
    def is_connected(self) -> bool:
        """Whether the connection to the server is open."""
        return self._socket is not None

    @property
    def target(self) -> str:
        """Name of the connected target, or ``""`` before :meth:`connect`."""
        return self._target

    @property
    def architecture(self) -> Architecture:
        """Architecture of the target, ``"auto"`` until detected."""
        return self._architecture

    @tag_errors
    def connect(self) -> None:
        """Start the server if one was given, connect and select the target.

        Does nothing if already connected. A failure leaves neither a
        connection nor a server started by this call behind.

        Raises:
            DebugError: If the server cannot be reached, is older than 0.12, or
                has no usable target.
        """
        if self.is_connected:
            return
        try:
            if self._server is not None and not self._server.is_running:
                self._server.start()
                self._owns_server = True
            try:
                sock = socket.create_connection((self._host, self._port), self._timeout)
            except OSError as err:
                raise DebugError(
                    f"Cannot connect to OpenOCD at {self._host}:{self._port}: {err}"
                ) from err
            self._socket = sock
            self._initialize_session()
        except BaseException:
            self._close()
            raise
        self._logger.info(
            "Connected to target %s (%s)", self._target, self._architecture
        )

    def disconnect(self) -> None:
        """Restore background polling, close the connection and stop the server.

        Polling is restored over a new connection if a timeout or lost link
        closed the old one. Safe to call when not connected.
        """
        if self._restore_polling:
            self._resume_polling()
        self._close()

    def __enter__(self) -> Self:
        """Connect.

        Returns:
            This instance.
        """
        self.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Disconnect.

        Args:
            exc_type: Exception type if the block raised.
            exc_val: Exception instance if the block raised.
            exc_tb: Traceback if the block raised.
        """
        self.disconnect()

    @requires_connection
    def send_command(self, command: str, *, timeout: float | None = None) -> str:
        """Run a Tcl command on the server.

        Args:
            command: Command with balanced braces.
            timeout: Seconds to wait for the reply. Defaults to the client
                timeout.

        Returns:
            The command result, or its log output if the result is empty.

        Raises:
            DebugError: If the command fails or the connection is lost.
            TimeoutError: If no reply arrives in time. The connection is closed,
                because a late reply would be mistaken for the next one.
        """
        reply = self._exchange(command, timeout)
        if reply.status != 0:
            detail = "\n".join(
                part.strip() for part in (reply.result, reply.log) if part.strip()
            )
            raise DebugError(
                f"OpenOCD command {command!r} failed: {detail or reply.status}"
            )
        return reply.result or reply.log.rstrip("\n")

    # ------------------------------------------------------------------------ #
    #                                Execution                                 #
    # ------------------------------------------------------------------------ #

    @requires_connection
    def get_state(self) -> TargetState:
        """Poll the target and return its execution state.

        Polling is retried for up to the client timeout while the target is
        unreachable.

        Returns:
            The current state.

        Raises:
            DebugError: If the target cannot be polled.
        """
        state: str = TargetState.UNKNOWN
        for _ in range(_STATE_POLLS):
            self._poll(self._timeout)
            state = self.send_command(f"{self._target} curstate").strip()
            if state != TargetState.RUNNING:
                break
        try:
            return TargetState(state)
        except ValueError as err:
            raise DebugError(f"Unknown target state: {state!r}") from err

    @property
    def is_halted(self) -> bool:
        """Whether the target is halted. Polls the target."""
        return self.get_state() is TargetState.HALTED

    @requires_connection
    def halt(self) -> None:
        """Halt the target and wait until it has stopped."""
        self.send_command("halt")

    @requires_connection
    def wait_for_halt(self, timeout: float = 5.0) -> None:
        """Wait until the target halts, for example at a breakpoint.

        Args:
            timeout: Seconds to wait. Defaults to ``5.0``.

        Raises:
            TimeoutError: If the target is still not halted after ``timeout``.
            DebugError: If waiting fails for another reason.

        Raises:
            DebugError: If the command fails.
        """
        timeout = validate_positive_finite(timeout, "timeout")
        milliseconds = max(1, round(timeout * 1000))
        try:
            self.send_command(
                f"wait_halt {milliseconds}", timeout=timeout + self._timeout
            )
        except DebugError as err:
            if self.is_connected and self.get_state() is not TargetState.HALTED:
                raise TimeoutError(f"Target did not halt within {timeout}s.") from err
            raise

    @requires_connection
    def resume(self, address: int | None = None) -> None:
        """Resume execution.

        Args:
            address: Address to resume at. Defaults to the current one.

        Raises:
            ValueError: If ``address`` is negative.
            DebugError: If the command fails.
        """
        self.send_command(self._with_address("resume", address))

    @requires_connection
    def step(self, address: int | None = None) -> None:
        """Execute a single instruction.

        Args:
            address: Address to step from. Defaults to the current one.

        Raises:
            ValueError: If ``address`` is negative.
            DebugError: If the command fails.
        """
        self.send_command(self._with_address("step", address))

    @requires_connection
    def reset(self, mode: Literal["run", "halt", "init"] = "run") -> None:
        """Reset the target.

        This reset is not reported by :meth:`check_reset`. If it raises, call
        :meth:`clear_reset` before relying on :meth:`check_reset` again.

        Args:
            mode: ``"run"``, ``"halt"`` or ``"init"``. Defaults to ``"run"``.

        Raises:
            ValueError: If ``mode`` is unknown.
        """
        if mode not in ("run", "halt", "init"):
            raise ValueError(f"Unknown reset mode: {mode!r}")
        with self._own_reset():
            self.send_command(f"reset {mode}")

    # ------------------------------------------------------------------------ #
    #                             Reset Detection                              #
    # ------------------------------------------------------------------------ #

    @requires_connection
    def clear_reset(self, *, timeout: float = 1.0) -> None:
        """Forget earlier resets and acknowledge pending reset flags.

        Args:
            timeout: Seconds to keep retrying while the target is unreachable.
                Defaults to ``1.0``.

        Raises:
            DebugError: If the target stays unreachable.
        """
        self._poll_reset_flags(timeout)
        self._reset_seen = False

    @requires_connection
    def check_reset(self, *, timeout: float = 1.0) -> bool:
        """Return whether the target has reset since :meth:`clear_reset`.

        The answer stays ``True`` until the next :meth:`clear_reset`. A target
        that cannot be queried raises instead of counting as not reset.

        Resets requested from OpenOCD itself (:meth:`reset`, flashing, or a
        ``reset`` command sent by any client) are not reported. A crash does not
        necessarily reset the chip: many systems halt instead while a debugger
        is attached, so check :meth:`get_state` as well.

        Args:
            timeout: Seconds to keep retrying while the target is unreachable,
                for example while a USB debug port re-enumerates. Defaults to
                ``1.0``.

        Returns:
            ``True`` if a reset was seen.

        Raises:
            DebugError: If the target stays unreachable.
        """
        self._poll_reset_flags(timeout)
        return self._reset_seen

    # ------------------------------------------------------------------------ #
    #                           Registers and Memory                           #
    # ------------------------------------------------------------------------ #

    @requires_connection
    def read_register(self, name: str) -> int:
        """Read a CPU register of the halted target.

        Args:
            name: Register name or number, such as ``"pc"``.

        Returns:
            The register value.

        Raises:
            ValueError: If ``name`` is not a register name or number.
            DebugError: If the register cannot be read.
        """
        self._check_register_name(name)
        return protocol.parse_register(self.send_command(f"reg {name}"), name)

    @requires_connection
    def write_register(self, name: str, value: int) -> None:
        """Write a CPU register of the halted target.

        Args:
            name: Register name or number.
            value: Non-negative value.

        Raises:
            ValueError: If ``name`` or ``value`` is invalid.
            DebugError: If the command fails.
        """
        self._check_register_name(name)
        value = validate_int(value, "value", min_value=0)
        self.send_command(f"reg {name} {value:#x}")

    @requires_connection
    def read_memory(self, address: int, count: int, *, width: int = 32) -> bytes:
        """Read ``count`` elements from target memory.

        Args:
            address: Start address.
            count: Number of elements.
            width: Access width in bits: 8, 16, 32 or 64, as far as the target
                supports it. Defaults to ``32``.

        Returns:
            The data in little-endian order, ``count * width // 8`` bytes. Some
            targets answer reads of unmapped addresses with zeros instead of an
            error.

        Raises:
            ValueError: If ``address``, ``count`` or ``width`` is invalid.
            DebugError: If the memory cannot be read completely.
        """
        size = self._element_size(width)
        address = validate_int(address, "address", min_value=0)
        count = validate_int(count, "count", min_value=0)
        data = bytearray()
        for start in range(0, count, _CHUNK):
            length = min(_CHUNK, count - start)
            reply = self.send_command(
                f"read_memory {address + start * size:#x} {width} {length}"
            )
            try:
                values = [int(token, 16) for token in reply.split()]
                chunk = b"".join(v.to_bytes(size, "little") for v in values)
            except (ValueError, OverflowError) as err:
                raise DebugError(f"Unexpected memory data: {reply!r}") from err
            if len(values) != length:
                raise DebugError(f"Expected {length} elements, got {len(values)}.")
            data += chunk
        return bytes(data)

    @requires_connection
    def read_word(self, address: int, *, width: int = 32) -> int:
        """Read one element from target memory.

        Args:
            address: Address to read.
            width: Access width in bits. Defaults to ``32``.

        Returns:
            The value.

        Raises:
            ValueError: If ``address`` or ``width`` is invalid.
            DebugError: If the memory cannot be read.
        """
        return int.from_bytes(self.read_memory(address, 1, width=width), "little")

    @requires_connection
    def write_memory(
        self,
        address: int,
        data: bytes | bytearray | memoryview,
        *,
        width: int = 32,
    ) -> None:
        """Write bytes to target memory.

        Args:
            address: Start address.
            data: Little-endian data, a multiple of the element size.
            width: Access width in bits: 8, 16, 32 or 64. Defaults to ``32``.

        Raises:
            TypeError: If ``data`` is not bytes-like.
            ValueError: If the length does not fit the width.
        """
        size = self._element_size(width)
        address = validate_int(address, "address", min_value=0)
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError(f"data must be bytes-like, got {type(data).__name__}.")
        raw = bytes(data)
        if len(raw) % size:
            raise ValueError(f"Data length {len(raw)} is not a multiple of {size}.")
        step = _CHUNK * size
        for start in range(0, len(raw), step):
            chunk = raw[start : start + step]
            values = " ".join(
                hex(int.from_bytes(chunk[i : i + size], "little"))
                for i in range(0, len(chunk), size)
            )
            self.send_command(f"write_memory {address + start:#x} {width} {{{values}}}")

    @requires_connection
    def write_word(self, address: int, value: int, *, width: int = 32) -> None:
        """Write one element to target memory.

        Args:
            address: Address to write.
            value: Unsigned value fitting ``width``.
            width: Access width in bits. Defaults to ``32``.

        Raises:
            ValueError: If ``address``, ``value`` or ``width`` is invalid.
            DebugError: If the command fails.
        """
        size = self._element_size(width)
        value = validate_int(value, "value", min_value=0, max_value=(1 << width) - 1)
        self.write_memory(address, value.to_bytes(size, "little"), width=width)

    @requires_connection
    def program_flash(
        self,
        path: str | PathLike[str],
        *,
        address: int | None = None,
        verify: bool = True,
        timeout: float = 120.0,
    ) -> None:
        """Erase and program flash with OpenOCD's ``program`` command.

        OpenOCD resets the target first and leaves it halted. This reset is not
        reported by :meth:`check_reset`.

        A raw binary is verified with :meth:`verify_flash`, other images with
        the ``verify`` option of ``program``. ELF and HEX
        files are only written correctly if their load addresses are the flash
        addresses OpenOCD knows. That is not the case on chips which map flash
        into the address space at run time, such as the ESP32 family: pass a
        raw binary and its flash offset there.

        Args:
            path: Image file on this machine. The server must be able to read
                it.
            address: Flash address of a raw binary. Required for raw binaries
                and rejected for ELF, HEX and S-record files, which carry
                their own load addresses. Defaults to ``None``.
            verify: Whether to check the written data. Defaults to ``True``.
            timeout: Seconds allowed for programming, and again for verifying.
                Defaults to ``120.0``.

        Raises:
            FileNotFoundError: If ``path`` is not a file.
            ValueError: If ``address`` is missing for a raw binary or given for
                another image.
            DebugError: If programming or verification fails.
        """
        image = resolve_existing_file_path(path, "path")
        parts = ["program", protocol.quote_path(str(image))]
        raw = self._is_raw_binary(image)
        if raw and address is None:
            raise ValueError(f"A raw binary needs an address: {image.name}")
        if not raw and address is not None:
            raise ValueError(
                f"{image.name} carries its own load addresses, pass no address."
            )
        if address is not None:
            address = validate_int(address, "address", min_value=0)
            parts.append(hex(address))
        elif verify:
            parts.append("verify")
        with self._own_reset():
            self.send_command(" ".join(parts), timeout=timeout)
        if verify and address is not None:
            self.verify_flash(image, address=address, timeout=timeout)

    @requires_connection
    def verify_flash(
        self,
        path: str | PathLike[str],
        *,
        address: int,
        timeout: float = 120.0,
    ) -> None:
        """Compare flash contents with a raw binary (``flash verify_bank``).

        The target is reset and left halted. This reset is not reported by
        :meth:`check_reset`.

        Args:
            path: Raw binary on this machine. The server must be able to read
                it.
            address: Address the image was programmed to.
            timeout: Seconds allowed for reading back. Defaults to ``120.0``.

        Raises:
            FileNotFoundError: If ``path`` is not a file.
            ValueError: If the file is not a raw binary.
            DebugError: If the contents differ or no flash bank contains
                ``address``.
        """
        image = resolve_existing_file_path(path, "path")
        address = validate_int(address, "address", min_value=0)
        if not self._is_raw_binary(image):
            raise ValueError(f"Only raw binaries can be compared, not {image.name}.")
        with self._own_reset():
            self.send_command("reset init")
        bank = self._find_flash_bank(address)
        self.send_command(
            f"flash verify_bank {bank.number} "
            f"{protocol.quote_path(str(image))} {address - bank.base:#x}",
            timeout=timeout,
        )

    # ------------------------------------------------------------------------ #
    #                               Breakpoints                                #
    # ------------------------------------------------------------------------ #

    @requires_connection
    def get_breakpoints(self) -> list[Breakpoint]:
        """List the breakpoints of the target.

        Returns:
            The breakpoints.

        Raises:
            DebugError: If the command fails.
        """
        return protocol.parse_breakpoints(self.send_command("bp"))

    @requires_connection
    def set_breakpoint(
        self, address: int, *, hardware: bool = True, length: int = 2
    ) -> None:
        """Set a breakpoint.

        A software breakpoint patches an instruction in memory. Use hardware
        breakpoints for code in flash: on an ESP32 devices, software breakpoints
        in flash are accepted but crash the firmware when execution resumes.

        Args:
            address: Instruction address.
            hardware: Use a hardware comparator. Defaults to ``True``.
            length: Instruction length in bytes. Defaults to ``2``.

        Raises:
            ValueError: If ``address`` or ``length`` is invalid.
            DebugError: If the command fails.
        """
        address = validate_int(address, "address", min_value=0)
        length = validate_int(length, "length", min_value=1)
        suffix = " hw" if hardware else ""
        self.send_command(f"bp {address:#x} {length}{suffix}")

    @requires_connection
    def remove_breakpoint(self, address: int) -> None:
        """Remove the breakpoint at ``address``.

        Args:
            address: Instruction address.

        Raises:
            ValueError: If ``address`` is negative.
            DebugError: If the command fails.
        """
        address = validate_int(address, "address", min_value=0)
        self.send_command(f"rbp {address:#x}")

    @requires_connection
    def remove_all_breakpoints(self) -> None:
        """Remove every breakpoint."""
        self.send_command("rbp all")

    # ------------------------------------------------------------------------ #
    #                              Private Helpers                             #
    # ------------------------------------------------------------------------ #

    def _initialize_session(self) -> None:
        """Check the version, select the target and switch off polling.

        Raises:
            DebugError: If the version or target is unusable.

        Raises:
            DebugError: If the command fails.
        """
        startup = self._server is not None and self._owns_server
        first_timeout = self._timeout * 3 if startup else None
        banner = self.send_command("version", timeout=first_timeout)
        version = protocol.parse_version(banner)
        if version < _MIN_VERSION:
            raise DebugError(
                f"OpenOCD {version[0]}.{version[1]} is too old, 0.12 is required."
            )
        if self._requested_target is not None:
            self.send_command(f"targets {self._requested_target}")
        self._target = self.send_command("target current").strip()
        if not self._target:
            raise DebugError("OpenOCD has no current target.")
        if self._requested_architecture == "auto":
            self._architecture = self._detect_architecture()
        polling = self.send_command("poll")
        # Still set if an earlier connection was lost with polling off.
        if "background polling: on" in polling:
            self._restore_polling = True
        self.send_command("poll off")
        self._reset_seen = False

    def _detect_architecture(self) -> Architecture:
        """Determine the architecture of the current target.

        Known target types are matched by name, which does not depend on the
        target answering. Vendor builds often name types after the chip, so an
        unknown one is checked for a RISC-V Debug Module.

        Returns:
            The architecture, ``"generic"`` if unknown.
        """
        kind = self.send_command(f"{self._target} cget -type").strip().lower()
        if any(name in kind for name in _CORTEX_M_TYPES):
            return "cortex_m"
        if any(name in kind for name in _RISCV_TYPES):
            return "riscv"
        probe = self._exchange(f"riscv dmi_read {_DMSTATUS:#x}", None)
        return "riscv" if probe.status == 0 else "generic"

    def _close(self) -> None:
        """Close the socket and stop a server started by :meth:`connect`."""
        with self._lock:
            if self._socket is not None:
                self._socket.close()
                self._socket = None
        if self._owns_server and self._server is not None:
            self._server.stop()
            self._owns_server = False
            # A stopped server has no polling state to restore.
            self._restore_polling = False
        self._target = ""
        self._architecture = self._requested_architecture

    def _resume_polling(self) -> None:
        """Switch background polling on again, reconnecting if necessary.

        A failure is logged, and the next :meth:`disconnect` tries again.
        """
        try:
            if self._socket is None:
                self._socket = socket.create_connection(
                    (self._host, self._port), self._timeout
                )
            self.send_command("poll on")
        except OSError as err:
            self._logger.warning("Could not restore polling: %s", err)
        else:
            self._restore_polling = False

    def _exchange(self, command: str, timeout: float | None) -> protocol.Reply:
        """Send one command and read its reply.

        Args:
            command: Tcl command.
            timeout: Seconds to wait, or ``None`` for the client timeout.

        Returns:
            The parsed reply, successful or not.

        Raises:
            DebugError: If the connection fails.
            TimeoutError: If no complete reply arrives in time.
        """
        seconds = (
            self._timeout
            if timeout is None
            else validate_positive_finite(timeout, "timeout")
        )
        request = protocol.wrap_command(command)
        with self._lock:
            sock = self._socket
            if sock is None:
                raise DebugError("The connection to OpenOCD was closed.")
            deadline = time.monotonic() + seconds
            buffer = bytearray()
            self._logger.debug(fmt.Tx(command.encode()))
            try:
                sock.settimeout(seconds)
                sock.sendall(request)
                while not buffer.endswith(protocol.TERMINATOR):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    sock.settimeout(remaining)
                    chunk = sock.recv(65536)
                    if not chunk:
                        raise ConnectionError("connection closed by OpenOCD")
                    buffer += chunk
            except TimeoutError as err:
                self._close()
                raise TimeoutError(
                    f"No reply to {command!r} within {seconds}s; disconnected."
                ) from err
            except OSError as err:
                crashed = self._server_exit_note()
                self._close()
                raise DebugError(
                    f"Lost connection during {command!r}: {err}{crashed}"
                ) from err
            except BaseException:
                # An interrupted exchange leaves the reply in the stream.
                self._close()
                raise
        payload = bytes(buffer[:-1])
        self._logger.debug(fmt.Rx(payload))
        reply = protocol.parse_reply(payload)
        if any(marker in reply.log for marker in _RESET_MARKERS):
            self._reset_seen = True
        return reply

    def _server_exit_note(self) -> str:
        """Describe an exit of the server started by :meth:`connect`.

        Returns:
            A sentence naming the exit code, or ``""`` if the server still runs
            or is not owned by this client.
        """
        if not self._owns_server or self._server is None:
            return ""
        code = self._server.wait_exit(_EXIT_GRACE)
        return "" if code is None else f". OpenOCD exited with code {code}."

    def _poll(self, timeout: float) -> None:
        """Poll the target until a poll actually reaches it.

        Args:
            timeout: Seconds to keep retrying.

        Raises:
            DebugError: If the last attempt still fails.
        """
        deadline = time.monotonic() + validate_positive_finite(timeout, "timeout")
        while True:
            reply = self._exchange("poll", None)
            failed = reply.status != 0 or any(
                marker in reply.log for marker in _POLL_FAILURE_MARKERS
            )
            if not failed:
                return
            if time.monotonic() >= deadline:
                detail = " ".join(f"{reply.result} {reply.log}".split())
                raise DebugError(f"Cannot poll the target: {detail}")
            time.sleep(0.05)

    def _poll_reset_flags(self, timeout: float) -> None:
        """Poll the target and record a reset reported by log or register.

        Args:
            timeout: Seconds to keep retrying while the target is unreachable.

        Raises:
            DebugError: If the last attempt still fails.
        """
        deadline = time.monotonic() + validate_positive_finite(timeout, "timeout")
        while True:
            try:
                self._poll(max(deadline - time.monotonic(), 0.001))
                self._read_reset_register()
                return
            except DebugError:
                if not self.is_connected or time.monotonic() >= deadline:
                    raise
            time.sleep(0.05)

    def _read_reset_register(self) -> None:
        """Read and acknowledge the reset flag of the core, if it has one."""
        if self._architecture == "cortex_m":
            if self.read_word(_DHCSR) & _DHCSR_S_RESET_ST:
                self._reset_seen = True
        elif self._architecture == "riscv":
            if self._read_dmi(_DMSTATUS) & _DMSTATUS_HAVERESET:
                self._reset_seen = True
                hart = self._read_dmi(_DMCONTROL) & _DMCONTROL_HARTSEL
                self.send_command(
                    f"riscv dmi_write {_DMCONTROL:#x} {hart | _DMCONTROL_ACK:#x}"
                )

    def _read_dmi(self, register: int) -> int:
        """Read a RISC-V Debug Module register.

        Args:
            register: Debug Module register address.

        Returns:
            The value.

        Raises:
            DebugError: If the reply is not a number.
        """
        reply = self.send_command(f"riscv dmi_read {register:#x}")
        try:
            return int(reply.strip(), 0)
        except ValueError as err:
            raise DebugError(f"Unexpected DMI value: {reply!r}") from err

    @contextmanager
    def _own_reset(self) -> Generator[None]:
        """Keep a reset caused inside the block out of the reset latch.

        The latch is restored even if the block or the following poll fails. A
        flag of the core that could not be read then stays pending until
        :meth:`clear_reset`.

        Yields:
            None: While the caller runs the reset.
        """
        seen = self._reset_seen
        try:
            yield
            self._poll_reset_flags(self._timeout)
        finally:
            self._reset_seen = seen

    def _find_flash_bank(self, address: int) -> protocol.FlashBank:
        """Return the flash bank containing ``address``.

        Banks of unknown size are probed first.

        Args:
            address: Flash address.

        Returns:
            The bank.

        Raises:
            DebugError: If no bank contains the address.
        """
        banks = protocol.parse_flash_banks(self.send_command("flash banks"))
        if not any(address in bank for bank in banks):
            for bank in banks:
                self._exchange(f"flash probe {bank.number}", None)
            banks = protocol.parse_flash_banks(self.send_command("flash banks"))
        for bank in banks:
            if address in bank:
                return bank
        raise DebugError(f"No flash bank contains address {address:#x}.")

    @staticmethod
    def _is_raw_binary(image: Path) -> bool:
        """Return whether an image carries no load addresses.

        Args:
            image: Image file.

        Returns:
            ``False`` for ELF, Intel HEX and S-record files.
        """
        with image.open("rb") as file:
            is_elf = file.read(4) == b"\x7fELF"
        return not is_elf and image.suffix.lower() not in _ADDRESSED_SUFFIXES

    @staticmethod
    def _element_size(width: int) -> int:
        """Validate an access width and return its size in bytes.

        Args:
            width: Width in bits.

        Returns:
            Bytes per element.

        Raises:
            ValueError: If the width is unsupported.
        """
        if width not in _WIDTHS:
            raise ValueError(f"Unsupported access width {width}, use one of {_WIDTHS}.")
        return width // 8

    @staticmethod
    def _check_register_name(name: str) -> None:
        """Reject names that would change the meaning of the ``reg`` command.

        Args:
            name: Register name or number.

        Raises:
            ValueError: If the name contains other than letters, digits or ``_``.
        """
        if not name.replace("_", "").isalnum():
            raise ValueError(f"Invalid register name: {name!r}")

    @staticmethod
    def _with_address(command: str, address: int | None) -> str:
        """Append an optional address to a command.

        Args:
            command: Command name.
            address: Address, or ``None``.

        Returns:
            The command line.
        """
        if address is None:
            return command
        return f"{command} {validate_int(address, 'address', min_value=0):#x}"
