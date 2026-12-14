# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for the pure OpenOCD Tcl RPC helpers."""

import pytest

from faultsmith.drivers.debugging import Breakpoint, DebugError
from faultsmith.drivers.debugging import openocd_protocol as protocol


def test_wrap_command_embeds_command_and_terminates() -> None:
    """The command sits inside ``catch`` and the request ends with ``0x1a``."""
    request = protocol.wrap_command("halt")

    assert b"catch {halt} _r" in request
    assert request.endswith(b"\x1a")


@pytest.mark.parametrize("command", ["a\x1ab", "a\x1fb"])
def test_wrap_command_rejects_control_characters(command: str) -> None:
    """Framing characters inside a command are refused."""
    with pytest.raises(ValueError, match="must not contain"):
        protocol.wrap_command(command)


def test_parse_reply_splits_status_result_and_log() -> None:
    """Multi-line result and log fields survive parsing."""
    reply = protocol.parse_reply(b"1\x1ffailed\nto read\x1f[cpu] no access\n")

    assert reply == protocol.Reply(1, "failed\nto read", "[cpu] no access\n")


@pytest.mark.parametrize("payload", [b"", b"shutdown command invoked", b"x\x1fa\x1fb"])
def test_parse_reply_rejects_other_formats(payload: bytes) -> None:
    """Replies that are not wrapped raise."""
    with pytest.raises(DebugError, match="Unexpected reply"):
        protocol.parse_reply(payload)


def test_quote_path() -> None:
    """Spaces are protected and unprotectable characters refused."""
    assert protocol.quote_path("/a b/$x.elf") == "{/a b/$x.elf}"
    with pytest.raises(ValueError, match="unsupported characters"):
        protocol.quote_path("/a}; shutdown;{")


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("pc (/32): 0x4200001c", "pc"),
        ("(32) pc (/32): 0x4200001C (dirty)", "pc"),
        ("(32) pc (/32): 0x4200001c", "32"),
    ],
)
def test_parse_register(text: str, name: str) -> None:
    """Both listing styles of ``reg`` are understood."""
    assert protocol.parse_register(text, name) == 0x4200001C


@pytest.mark.parametrize("text", ["", "sp (/32): 0x1", "pc (/32)"])
def test_parse_register_without_value_raises(text: str) -> None:
    """A missing or different register is an error, not a wrong value."""
    with pytest.raises(DebugError, match="No value"):
        protocol.parse_register(text, "pc")


def test_parse_breakpoints() -> None:
    """Hardware and software entries are listed, context entries skipped."""
    text = (
        "Hardware breakpoint(IVA): addr=0x42000010, len=0x2, num=0\n"
        "Software breakpoint(IVA): addr=0x40800000, len=0x4, orig_instr=0x0001\n"
        "Context breakpoint: asid=0x00000001, len=0x4, num=1\n"
    )

    assert protocol.parse_breakpoints(text) == [
        Breakpoint(0x42000010, 2, hardware=True),
        Breakpoint(0x40800000, 4, hardware=False),
    ]


@pytest.mark.parametrize(
    "banner",
    [
        "Open On-Chip Debugger 0.12.0",
        "Open On-Chip Debugger v0.12.0-esp32-20260304 (2026-03-04-20:07)",
    ],
)
def test_parse_version(banner: str) -> None:
    """Upstream and vendor banners parse alike."""
    assert protocol.parse_version(banner) == (0, 12)


def test_parse_version_without_number_raises() -> None:
    """An unreadable banner is an error."""
    with pytest.raises(DebugError, match="version"):
        protocol.parse_version("hello")


def test_parse_flash_banks() -> None:
    """Base and size are read, and membership follows them."""
    text = (
        "#0 : chip.flash (stm32f4x) at 0x08000000, size 0x00100000, buswidth 0\n"
        "#1 : chip.otp (stm32f4x) at 0x1fff7800, size 0x00000000, buswidth 0\n"
    )

    first, second = protocol.parse_flash_banks(text)

    assert first == protocol.FlashBank(0, 0x08000000, 0x100000)
    assert 0x08000000 in first
    assert 0x08100000 not in first
    assert second.base not in second
