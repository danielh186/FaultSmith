# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Start and stop a local OpenOCD server process."""

from __future__ import annotations

__doc_title__ = "OpenOCD Server"

import os
import socket
import subprocess
import threading
import time
import weakref
from collections import deque
from collections.abc import Mapping, Sequence
from types import TracebackType
from typing import IO, Self

from faultsmith.core import tag_errors, validate_int, validate_positive_finite
from faultsmith.log import SourceLogger, get_logger

from .common import DebugError

#: Number of trailing output lines quoted when the server fails to start.
_OUTPUT_TAIL_LINES: int = 20

#: Seconds to wait for a terminated process before killing it.
_STOP_TIMEOUT: float = 2.0


def _port_command(service: str, port: int | None) -> str:
    """Build the Tcl command that sets one of OpenOCD's server ports.

    OpenOCD 0.12.0 knows ``<service>_port``, newer builds deprecate it for
    ``<service> port``.

    Args:
        service: ``"tcl"``, ``"gdb"`` or ``"telnet"``.
        port: TCP port, or ``None`` to disable the service.

    Returns:
        A command accepted by either kind of build.
    """
    value = "disabled" if port is None else port
    return f"if {{[catch {{{service} port {value}}}]}} {{{service}_port {value}}}"


def _terminate(process: subprocess.Popen[str]) -> None:
    """Terminate ``process``, killing it if it does not exit in time.

    Args:
        process: Process to end.
    """
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=_STOP_TIMEOUT)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


class OpenOCDServer:
    """A local OpenOCD process serving the Tcl RPC port.

    The GDB and telnet servers of OpenOCD are disabled unless a port is given.

    The command is executed directly, without a shell. Pass ``env`` or an
    absolute ``executable`` for installations that need an activated
    environment.

    Examples:
        .. code-block:: python

            from faultsmith.drivers.debugging import OpenOCD, OpenOCDServer

            server = OpenOCDServer(["-f", "board/esp32c3-builtin.cfg"])
            with OpenOCD(server=server) as target:
                target.halt()
    """

    #: Path or name of the OpenOCD executable.
    _executable: str

    #: Command-line arguments given by the caller.
    _args: tuple[str, ...]

    #: TCP port of the Tcl RPC interface.
    _tcl_port: int

    #: TCP port for GDB, or ``None`` if disabled.
    _gdb_port: int | None

    #: TCP port for telnet, or ``None`` if disabled.
    _telnet_port: int | None

    #: Extra environment variables for the process.
    _env: dict[str, str]

    #: Seconds to wait for the Tcl port to accept connections.
    _startup_timeout: float

    #: Running process, or ``None``.
    _process: subprocess.Popen[str] | None

    #: Ends the process if the interpreter exits without :meth:`stop`.
    _finalizer: weakref.finalize | None

    #: Thread forwarding process output to the logger.
    _reader: threading.Thread | None

    #: Last lines written by the process.
    _output: deque[str]

    #: Structured component logger.
    _logger: SourceLogger

    def __init__(
        self,
        args: Sequence[str] = (),
        *,
        executable: str = "openocd",
        tcl_port: int = 6666,
        gdb_port: int | None = None,
        telnet_port: int | None = None,
        env: Mapping[str, str] | None = None,
        startup_timeout: float = 10.0,
        label: str | None = None,
    ) -> None:
        """Initialize the server without starting it.

        Args:
            args: OpenOCD arguments, for example ``["-f", "board/x.cfg"]``.
                Defaults to ``()``.
            executable: OpenOCD binary. Defaults to ``"openocd"``.
            tcl_port: Port for the Tcl RPC interface. Defaults to ``6666``.
            gdb_port: Port for GDB, usually ``3333``. With several targets,
                OpenOCD counts up from it. Defaults to ``None`` (disabled).
            telnet_port: Port for the telnet console, usually ``4444``.
                Defaults to ``None`` (disabled).
            env: Variables added to the current environment. Defaults to
                ``None``.
            startup_timeout: Seconds to wait for the server to listen.
                Defaults to ``10.0``.
            label: Optional custom log source label. Defaults to ``None``.

        Raises:
            TypeError: If ``args`` is a single string or a port is not an
                integer.
            ValueError: If a port or ``startup_timeout`` is out of range.
        """
        if isinstance(args, str):
            raise TypeError("args must be a sequence of arguments, not a string.")
        self._tcl_port = validate_int(
            tcl_port, "tcl_port", min_value=1, max_value=65535
        )
        if gdb_port is not None:
            gdb_port = validate_int(gdb_port, "gdb_port", min_value=1, max_value=65535)
        if telnet_port is not None:
            telnet_port = validate_int(
                telnet_port, "telnet_port", min_value=1, max_value=65535
            )
        self._gdb_port = gdb_port
        self._telnet_port = telnet_port
        self._startup_timeout = validate_positive_finite(
            startup_timeout, "startup_timeout"
        )
        self._executable = executable
        self._args = tuple(args)
        self._env = dict(env or {})
        self._process = None
        self._finalizer = None
        self._reader = None
        self._output = deque(maxlen=_OUTPUT_TAIL_LINES)
        self._logger = get_logger(
            self, instance_id=str(tcl_port), label=(label or "").strip() or None
        )

    @property
    def tcl_port(self) -> int:
        """TCP port of the Tcl RPC interface."""
        return self._tcl_port

    def wait_exit(self, timeout: float) -> int | None:
        """Wait briefly for the process to exit on its own.

        Args:
            timeout: Seconds to wait.

        Returns:
            The exit code (negative for a signal), or ``None`` if the process is
            still running or was never started.
        """
        if self._process is None:
            return None
        try:
            return self._process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    @property
    def is_running(self) -> bool:
        """Whether the process was started and has not exited."""
        return self._process is not None and self._process.poll() is None

    @tag_errors
    def start(self) -> None:
        """Start OpenOCD and wait until the Tcl port accepts connections.

        Does nothing if the process is already running.

        Raises:
            DebugError: If the port is already in use, the executable cannot be
                run, the process exits, or it does not listen in time.
        """
        if self.is_running:
            return
        self.stop()
        if self._is_listening():
            raise DebugError(
                f"Port {self._tcl_port} is already in use, possibly by another "
                "OpenOCD. Connect without a server or choose another tcl_port."
            )
        command = [self._executable]
        for service, port in (
            ("tcl", self._tcl_port),
            ("gdb", self._gdb_port),
            ("telnet", self._telnet_port),
        ):
            command += ["-c", _port_command(service, port)]
        command += self._args
        self._logger.info("Starting %s", " ".join(command))
        self._output.clear()
        try:
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                env={**os.environ, **self._env},
            )
        except OSError as err:
            raise DebugError(f"Cannot run {self._executable!r}: {err}") from err
        self._finalizer = weakref.finalize(self, _terminate, self._process)
        self._reader = threading.Thread(
            target=self._forward_output,
            args=(self._process.stdout,),
            name="openocd-output",
            daemon=True,
        )
        self._reader.start()
        try:
            self._wait_until_listening()
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        """Terminate the process if it was started by this instance.

        A process still running when the interpreter exits is terminated too.
        """
        process, self._process = self._process, None
        if process is None:
            return
        if process.poll() is None:
            self._logger.info("Stopping OpenOCD")
        if self._finalizer is not None:
            self._finalizer()
            self._finalizer = None
        if self._reader is not None:
            self._reader.join(timeout=_STOP_TIMEOUT)
            self._reader = None

    def __enter__(self) -> Self:
        """Start the server.

        Returns:
            This instance.
        """
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Stop the server.

        Args:
            exc_type: Exception type if the block raised.
            exc_val: Exception instance if the block raised.
            exc_tb: Traceback if the block raised.
        """
        self.stop()

    def _is_listening(self) -> bool:
        """Return whether something accepts connections on the Tcl port.

        Returns:
            ``True`` if a connection succeeds.
        """
        try:
            with socket.create_connection(("127.0.0.1", self._tcl_port), 0.2):
                return True
        except OSError:
            return False

    def _wait_until_listening(self) -> None:
        """Block until the Tcl port is open.

        Raises:
            DebugError: If the process exits or the startup timeout passes.
        """
        deadline = time.monotonic() + self._startup_timeout
        while True:
            process = self._process
            if process is None or process.poll() is not None:
                if self._reader is not None:
                    self._reader.join(timeout=_STOP_TIMEOUT)
                raise DebugError(f"OpenOCD exited during startup.{self._tail()}")
            if self._is_listening():
                return
            if time.monotonic() >= deadline:
                raise DebugError(
                    f"OpenOCD did not listen on port {self._tcl_port} within "
                    f"{self._startup_timeout}s.{self._tail()}"
                )
            time.sleep(0.05)

    def _tail(self) -> str:
        """Format the last output lines for an error message.

        Returns:
            The lines preceded by a newline, or ``""`` without output.
        """
        return "".join(f"\n  {line}" for line in self._output)

    def _forward_output(self, stream: IO[str]) -> None:
        """Log every output line of the process until it closes the stream.

        Args:
            stream: Combined stdout and stderr of the process.
        """
        with stream:
            for raw in stream:
                line = raw.rstrip()
                self._output.append(line)
                if line.startswith("Error"):
                    self._logger.warning("%s", line)
                else:
                    self._logger.debug("%s", line)
