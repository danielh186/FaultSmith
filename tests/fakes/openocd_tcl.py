# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Fake OpenOCD Tcl RPC server speaking over a real local socket."""

import contextlib
import re
import socket
import threading
from dataclasses import dataclass, field

_COMMAND_RE = re.compile(
    r'^set _l \[capture \{set _c \[catch \{(.*)\} _r\]; set _e ""\}\]; ', re.DOTALL
)


@dataclass
class Answer:
    """Scripted outcome of one command."""

    #: Command result.
    result: str = ""

    #: Captured log output.
    log: str = ""

    #: Tcl status code.
    status: int = 0


@dataclass
class FakeOpenOCD:
    """Serve one client at a time and answer commands from a script.

    ``answers`` maps a command to a single :class:`Answer` or to a list that is
    consumed one by one, its last entry repeating. Unknown commands succeed
    with empty output. ``None`` as an answer sends nothing, ``"close"`` drops
    the connection, and ``bytes`` are sent unchanged.
    """

    #: Scripted answers by command.
    answers: dict = field(default_factory=dict)

    #: Commands received, in order.
    commands: list[str] = field(default_factory=list)

    #: Listening port, set by :meth:`__enter__`.
    port: int = 0

    #: Listening socket.
    _listener: socket.socket | None = None

    #: Accepted connections.
    _connections: list[socket.socket] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Add the answers every successful connect needs."""
        defaults = {
            "version": Answer("Open On-Chip Debugger v0.12.0-fake"),
            "target current": Answer("chip.cpu"),
            "chip.cpu cget -type": Answer("esp32c6"),
            "chip.cpu curstate": Answer("halted"),
            "riscv dmi_read 0x11": Answer("0x400c82"),
        }
        self.answers = {**defaults, **self.answers}

    def __enter__(self) -> "FakeOpenOCD":
        """Start listening on a free port.

        Returns:
            This instance.
        """
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        """Close every socket."""
        for sock in [self._listener, *self._connections]:
            if sock is None:
                continue
            # close() alone does not wake a thread blocked in accept() or recv().
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            sock.close()

    def _accept(self) -> None:
        """Accept clients until the listener closes."""
        assert self._listener is not None
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            self._connections.append(connection)
            threading.Thread(
                target=self._serve, args=(connection,), daemon=True
            ).start()

    def _serve(self, connection: socket.socket) -> None:
        """Answer requests on one connection.

        Args:
            connection: Accepted client socket.
        """
        buffer = b""
        while True:
            try:
                chunk = connection.recv(4096)
                if not chunk:
                    return
                buffer += chunk
                while b"\x1a" in buffer:
                    request, buffer = buffer.split(b"\x1a", 1)
                    if not self._reply(connection, request.decode()):
                        return
            except OSError:
                return

    def _reply(self, connection: socket.socket, request: str) -> bool:
        """Send the scripted answer for one request.

        Args:
            connection: Client socket.
            request: Wrapped Tcl script.

        Returns:
            ``False`` once the connection was dropped.
        """
        match = _COMMAND_RE.match(request)
        assert match is not None, request
        command = match[1]
        self.commands.append(command)
        answer = self.answers.get(command, Answer())
        if isinstance(answer, list):
            answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if answer == "close":
            connection.close()
            return False
        if isinstance(answer, bytes):
            connection.sendall(answer)
        elif answer is not None:
            text = f"{answer.status}\x1f{answer.result}\x1f{answer.log}"
            connection.sendall(text.encode() + b"\x1a")
        return True
