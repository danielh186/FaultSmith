# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Pure encoding and parsing helpers for the OpenOCD Tcl RPC interface.

OpenOCD's Tcl port returns only the text a command produced, with no status.
:func:`wrap_command` therefore runs each command inside ``catch`` and
``capture`` and returns the status code, the command result and the log output
as three separated fields, which :func:`parse_reply` takes apart again.
"""

from __future__ import annotations

__doc_title__ = "OpenOCD Protocol"

import re
from dataclasses import dataclass

from .common import Breakpoint, DebugError

#: Byte terminating every Tcl RPC request and reply.
TERMINATOR: bytes = b"\x1a"

#: Separator between the fields of a wrapped reply.
_SEPARATOR: str = "\x1f"

#: Matches a register line such as ``pc (/32): 0x4200001c``.
_REGISTER_RE: re.Pattern[str] = re.compile(
    r"^(?:\(\d+\)\s+)?(?P<name>\S+)\s+\(/\d+\):\s+0x(?P<value>[0-9a-fA-F]+)"
)

#: Matches a hardware or software line of the ``bp`` listing.
_BREAKPOINT_RE: re.Pattern[str] = re.compile(
    r"(?P<kind>Hardware|Software|Hybrid) breakpoint\(IVA\): "
    r"addr=0x(?P<address>[0-9a-fA-F]+), len=0x(?P<length>[0-9a-fA-F]+)"
)

#: Matches the version banner of upstream and vendor builds.
_VERSION_RE: re.Pattern[str] = re.compile(r"Debugger v?(\d+)\.(\d+)")


#: Matches a line of the ``flash banks`` listing.
_FLASH_BANK_RE: re.Pattern[str] = re.compile(
    r"#(?P<number>\d+)\s*:\s*.*? at 0x(?P<base>[0-9a-fA-F]+), "
    r"size 0x(?P<size>[0-9a-fA-F]+)"
)


@dataclass(frozen=True, slots=True)
class FlashBank:
    """A flash bank configured in OpenOCD."""

    #: Bank number used by the ``flash`` commands.
    number: int

    #: Start address.
    base: int

    #: Size in bytes, ``0`` if not yet probed.
    size: int

    def __contains__(self, address: int) -> bool:
        """Return whether ``address`` lies in this bank.

        Args:
            address: Address to test.

        Returns:
            ``True`` if inside.
        """
        return self.base <= address < self.base + self.size


@dataclass(frozen=True, slots=True)
class Reply:
    """Outcome of one wrapped OpenOCD command."""

    #: Tcl status code, ``0`` on success.
    status: int

    #: Result returned by the command.
    result: str

    #: Log output written while the command ran.
    log: str


def wrap_command(command: str) -> bytes:
    """Encode ``command`` so that its reply reports status, result and log.

    Args:
        command: Tcl command to run. It must have balanced braces.

    Returns:
        Terminated request bytes.

    Raises:
        ValueError: If ``command`` contains a protocol control character.
    """
    if TERMINATOR.decode() in command or _SEPARATOR in command:
        raise ValueError("OpenOCD commands must not contain \\x1a or \\x1f.")
    # The trailing `set _e ""` stops `capture` from appending a value to the log.
    script = (
        f'set _l [capture {{set _c [catch {{{command}}} _r]; set _e ""}}]; '
        'set _x "$_c\\x1f$_r\\x1f$_l"'
    )
    return script.encode() + TERMINATOR


def parse_reply(payload: bytes) -> Reply:
    """Parse the reply to a request built by :func:`wrap_command`.

    Args:
        payload: Reply bytes without the terminator.

    Returns:
        The parsed reply.

    Raises:
        DebugError: If the reply does not have the wrapped format, for example
            because the command had unbalanced braces.
    """
    text = payload.decode("utf-8", errors="replace")
    status, found, rest = text.partition(_SEPARATOR)
    result, found_log, log = rest.rpartition(_SEPARATOR)
    if not found or not found_log or not status.isdigit():
        raise DebugError(f"Unexpected reply from OpenOCD: {text!r}")
    return Reply(int(status), result, log)


def quote_path(path: str) -> str:
    """Quote a file path as a single Tcl word.

    Args:
        path: File path to quote.

    Returns:
        The path wrapped in braces.

    Raises:
        ValueError: If the path contains characters that braces cannot protect.
    """
    if any(char in path for char in "{}\\\n"):
        raise ValueError(f"Path contains unsupported characters: {path!r}")
    return f"{{{path}}}"


def parse_register(text: str, name: str) -> int:
    """Parse the value of register ``name`` from ``reg`` output.

    Args:
        text: Output of ``reg <name>``.
        name: Requested register name or number.

    Returns:
        The register value.

    Raises:
        DebugError: If ``text`` holds no value for that register.
    """
    for line in text.splitlines():
        match = _REGISTER_RE.match(line.strip())
        if match and (name.isdigit() or match["name"] == name):
            return int(match["value"], 16)
    raise DebugError(f"No value for register {name!r} in reply: {text!r}")


def parse_breakpoints(text: str) -> list[Breakpoint]:
    """Parse the listing printed by the ``bp`` command.

    Args:
        text: Output of ``bp``. Context breakpoints are ignored.

    Returns:
        Breakpoints in listing order.
    """
    return [
        Breakpoint(
            address=int(match["address"], 16),
            length=int(match["length"], 16),
            hardware=match["kind"] != "Software",
        )
        for match in _BREAKPOINT_RE.finditer(text)
    ]


def parse_flash_banks(text: str) -> list[FlashBank]:
    """Parse the listing printed by ``flash banks``.

    Args:
        text: Output of ``flash banks``.

    Returns:
        Banks in listing order.
    """
    return [
        FlashBank(int(m["number"]), int(m["base"], 16), int(m["size"], 16))
        for m in _FLASH_BANK_RE.finditer(text)
    ]


def parse_version(text: str) -> tuple[int, int]:
    """Parse major and minor version from the ``version`` banner.

    Args:
        text: Output of the ``version`` command.

    Returns:
        ``(major, minor)``.

    Raises:
        DebugError: If no version number is found.
    """
    match = _VERSION_RE.search(text)
    if match is None:
        raise DebugError(f"Cannot read the OpenOCD version from {text!r}")
    return int(match[1]), int(match[2])
