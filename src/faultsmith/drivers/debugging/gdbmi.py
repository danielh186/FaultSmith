# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Driver for controlling targets via GDB/MI interface.

This module provides the :class:`GdbMi` class which allows automated
connection and communication with a GDB server (such as OpenOCD) using
the GDB Machine Interface (MI).
"""

__doc_title__ = "GdbMi"

import logging
import shlex
import time
from functools import wraps
from typing import Any, Callable, TypeVar, cast

from pygdbmi.gdbcontroller import GdbController

from ..communication.utils import BytesCompatible, convert_to_bytes

logger = logging.getLogger(__name__)

T = TypeVar("T")


def requires_connection(method: Callable[..., T]) -> Callable[..., T]:
    """Enforce that the driver is connected before calling the decorated method.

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
            raise RuntimeError("GdbMi is not connected. Call connect() first.")
        return method(self, *args, **kwargs)

    return cast(Callable[..., T], wrapper)


class GdbMi:
    """Driver for managing and interacting with GDB via MI."""

    #: The hostname or IP address of the GDB server (e.g., OpenOCD).
    host: str

    #: The port of the GDB server.
    port: int

    #: Command used to start GDB.
    gdb_cmd: list[str]

    #: The underlying GDB controller instance.
    _gdb: GdbController | None

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 3333,
        gdb_cmd: str | list[str] | None = None,
    ) -> None:
        """Initialize the GdbMi driver.

        Args:
            host: The hostname or IP address of the GDB server. Defaults to
                "127.0.0.1".
            port: The GDB port of the target server. Defaults to 3333.
            gdb_cmd: A command string or list of arguments to start GDB.
                Defaults to None (uses "gdb").
        """
        self.host = host
        self.port = port
        
        cmd_list: list[str] = []
        if gdb_cmd is None:
            cmd_list = ["gdb"]
        elif isinstance(gdb_cmd, str):
            cmd_list = shlex.split(gdb_cmd)
        else:
            cmd_list = list(gdb_cmd)
            
        if "--nx" not in cmd_list:
            cmd_list.append("--nx")
        if "--quiet" not in cmd_list:
            cmd_list.append("--quiet")
        if "--interpreter=mi3" not in cmd_list:
            cmd_list.append("--interpreter=mi3")
            
        self.gdb_cmd = cmd_list
        self._gdb = None

    def connect(self) -> None:
        """Connect to the GDB server.

        Raises:
            ConnectionError: If the connection fails.
        """
        logger.info(f"Starting GDB: {' '.join(self.gdb_cmd)}")
        try:
            self._gdb = GdbController(command=self.gdb_cmd)
        except Exception as e:
            raise ConnectionError(f"Failed to start GDB: {e}") from e

        logger.info(f"Connecting to GDB server at {self.host}:{self.port}")
        response = self.send_command(f"-target-select extended-remote {self.host}:{self.port}")
        self._check_error(response, "Failed to connect to target")

    def disconnect(self) -> None:
        """Disconnect from the GDB server and terminate the subprocess."""
        if self._gdb is not None:
            try:
                self._gdb.exit()
            except Exception:
                pass
            self._gdb = None

    @property
    def is_connected(self) -> bool:
        """The connection state of the GDB server.

        Returns:
            True if connected, False otherwise.
        """
        return self._gdb is not None

    @requires_connection
    def send_command(self, cmd: str) -> list[dict[str, Any]]:
        """Send a raw MI command to GDB and return the parsed response.

        Args:
            cmd: The MI command string to send.

        Returns:
            A list of response dictionaries from pygdbmi.

        Raises:
            ConnectionError: If GDB is not connected.
        """
        if self._gdb is None:
            raise ConnectionError("GDB is not connected.")
        return cast(list[dict[str, Any]], self._gdb.write(cmd, timeout_sec=5.0))

    def _check_error(self, response: list[dict[str, Any]], msg: str) -> None:
        """Check the MI response for an error and raise if found.
        
        Args:
            response: The MI response list.
            msg: The exception message prefix.
            
        Raises:
            RuntimeError: If an error record is found.
        """
        for record in response:
            if record.get("type") == "result" and record.get("message") == "error":
                payload = record.get("payload", {})
                err_msg = payload.get("msg", "Unknown error")
                raise RuntimeError(f"{msg}: {err_msg}")

    @requires_connection
    def reset(self, mode: str = "run") -> None:
        """Reset the target microcontroller.

        Args:
            mode: The reset mode. Defaults to 'run'.
        """
        resp = self.send_command(f"monitor reset {mode}")
        self._check_error(resp, "Failed to reset target")

    @requires_connection
    def halt(self) -> None:
        """Halt the target execution immediately."""
        resp = self.send_command("-exec-interrupt")
        self._check_error(resp, "Failed to halt target")

    @requires_connection
    def wait_for_halt(self, timeout_ms: int = 5000) -> None:
        """Wait until the target has entered the halted state.

        Args:
            timeout_ms: The maximum time to wait in milliseconds. Defaults to 5000.

        Raises:
            RuntimeError: If the target does not halt within the timeout.
        """
        if self._gdb is None:
            return
            
        start_time = time.time()
        timeout_s = timeout_ms / 1000.0
        while (time.time() - start_time) < timeout_s:
            resp = self._gdb.get_gdb_response(timeout_sec=0.1)
            for record in resp:
                if record.get("type") == "notify" and record.get("message") == "stopped":
                    return
        raise RuntimeError(f"Target did not halt within {timeout_ms}ms.")

    @requires_connection
    def resume(self) -> None:
        """Resume execution of the target."""
        resp = self.send_command("-exec-continue")
        self._check_error(resp, "Failed to resume target")

    @requires_connection
    def step(self) -> None:
        """Step the target by a single instruction."""
        resp = self.send_command("-exec-step-instruction")
        self._check_error(resp, "Failed to step target")

    @requires_connection
    def read_register(self, reg_name: str) -> int:
        """Read the value of a specific CPU register.

        Args:
            reg_name: The name of the register to read (e.g., 'pc', 'r0').

        Returns:
            The integer value of the register.

        Raises:
            RuntimeError: If the register value cannot be read.
        """
        resp = self.send_command(f"-data-evaluate-expression ${reg_name}")
        self._check_error(resp, f"Failed to read register {reg_name}")
        
        for record in resp:
            if record.get("type") == "result" and record.get("message") == "done":
                val_str = record.get("payload", {}).get("value", "")
                if " " in val_str:
                    val_str = val_str.split(" ")[0]
                try:
                    return int(val_str, 0)
                except ValueError:
                    raise RuntimeError(f"Could not parse register value: {val_str}")
        raise RuntimeError(f"Register {reg_name} not found in response")

    @requires_connection
    def write_register(self, reg_name: str, value: int) -> None:
        """Write a value to a specific CPU register.

        Args:
            reg_name: The name of the register to write.
            value: The integer value to write.
        """
        resp = self.send_command(f"-gdb-set ${reg_name}={value}")
        self._check_error(resp, f"Failed to write register {reg_name}")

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
            RuntimeError: If memory read fails.
        """
        bytes_to_read = count * (width // 8)
        resp = self.send_command(f"-data-read-memory-bytes {hex(address)} {bytes_to_read}")
        self._check_error(resp, "Failed to read memory")
        
        for record in resp:
            if record.get("type") == "result" and record.get("message") == "done":
                mem_blocks = record.get("payload", {}).get("memory", [])
                if mem_blocks:
                    hex_data = mem_blocks[0].get("contents", "")
                    return bytes.fromhex(hex_data)
        
        raise RuntimeError("Memory contents not found in response")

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
            ValueError: If an unsupported bit width is provided.
        """
        data_bytes = convert_to_bytes(data)
        bytes_per_element = width // 8
        
        if width == 8:
            ctype = "char"
        elif width == 16:
            ctype = "short"
        elif width == 32:
            ctype = "int"
        elif width == 64:
            ctype = "long long"
        else:
            raise ValueError(f"Unsupported memory write width: {width}")
            
        for i in range(0, len(data_bytes), bytes_per_element):
            chunk = data_bytes[i : i + bytes_per_element]
            val = int.from_bytes(chunk, byteorder="little")
            curr_addr = address + i
            resp = self.send_command(f"-gdb-set *({ctype}*){hex(curr_addr)}={val}")
            self._check_error(resp, f"Failed to write memory at {hex(curr_addr)}")

    @requires_connection
    def set_breakpoint(self, address: int, hardware: bool = True) -> None:
        """Set a breakpoint at the given address.

        Args:
            address: The memory address for the breakpoint.
            hardware: Whether to use a hardware breakpoint. Defaults to True.
        """
        cmd = "-break-insert "
        if hardware:
            cmd += "-h "
        cmd += f"*{hex(address)}"
        resp = self.send_command(cmd)
        self._check_error(resp, "Failed to set breakpoint")

    @requires_connection
    def remove_breakpoint(self, address: int) -> None:
        """Remove a breakpoint at the given address.

        Args:
            address: The memory address of the breakpoint to remove.
        """
        resp = self.send_command(f"clear *{hex(address)}")
        self._check_error(resp, "Failed to remove breakpoint")

    @requires_connection
    def program_flash(self, filename: str, address: int | None = None) -> None:
        """Write a firmware image to the target's flash memory.

        Args:
            filename: The path to the image file (.bin, .hex, .elf).
            address: The starting address to write to (required for .bin files).
                Defaults to None.
        """
        cmd = f"monitor program {filename}"
        if address is not None:
            cmd += f" {hex(address)}"
            
        resp = self.send_command(cmd)
        self._check_error(resp, "Failed to program flash")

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
        names_resp = self.send_command("-data-list-register-names")
        self._check_error(names_resp, "Failed to get register names")
        
        reg_names: list[str] = []
        for record in names_resp:
            if record.get("type") == "result" and record.get("message") == "done":
                reg_names = record.get("payload", {}).get("register-names", [])
                break
                
        vals_resp = self.send_command("-data-list-register-values x")
        self._check_error(vals_resp, "Failed to get register values")
        
        reg_vals: list[dict[str, Any]] = []
        for record in vals_resp:
            if record.get("type") == "result" and record.get("message") == "done":
                reg_vals = record.get("payload", {}).get("register-values", [])
                break

        regs = {}
        for val_entry in reg_vals:
            idx = int(val_entry.get("number", -1))
            if 0 <= idx < len(reg_names):
                name = reg_names[idx]
                if not name:
                    continue
                val_hex = val_entry.get("value", "")
                
                value = None
                if val_hex and val_hex != "unavailable":
                    if val_hex.startswith("0x"):
                        val_hex = val_hex[2:]
                    if len(val_hex) % 2 != 0:
                        val_hex = "0" + val_hex
                    try:
                        value = bytes.fromhex(val_hex)
                    except ValueError:
                        pass
                        
                size = len(value) * 8 if value else 32
                
                regs[name] = {
                    "name": name,
                    "size": size,
                    "value": value,
                    "comment": None,
                }
                
        return regs
