# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.log.fmt`."""

from __future__ import annotations

import logging

from faultsmith.log import ConsoleOpts, RecordMeta, SourceLink, TextFileOpts, fmt
from faultsmith.log.options import ANSI_RESET, SAFETY_HIGHLIGHT


def _meta(
    *,
    levelno: int = logging.INFO,
    levelname: str = "INFO",
    source: str = "ChipSHOUTER(left)",
    thread_name: str = "MainThread",
    exc_text: str | None = None,
    stack_text: str | None = None,
) -> RecordMeta:
    """Create a deterministic :class:`RecordMeta` fixture for formatting tests.

    Args:
        levelno: Numeric log level. Defaults to ``logging.INFO``.
        levelname: Textual log level. Defaults to ``"INFO"``.
        source: Component source label. Defaults to ``"ChipSHOUTER(left)"``.
        thread_name: Thread name. Defaults to ``"MainThread"``.
        exc_text: Optional formatted traceback. Defaults to ``None``.
        stack_text: Optional formatted call stack. Defaults to ``None``.

    Returns:
        Deterministic :class:`RecordMeta` instance.
    """
    return RecordMeta(
        created=1_700_000_000.250,
        elapsed_ms=12.5,
        levelno=levelno,
        levelname=levelname,
        logger_name="faultsmith.devices.chipshouter",
        source=source,
        thread_name=thread_name,
        exc_text=exc_text,
        stack_text=stack_text,
    )


def test_text_message_rendering_and_json() -> None:
    """Verify ``fmt.Text`` renders body, console, text file, and JSON."""
    msg = fmt.Text("hello world")
    assert str(msg) == "hello world"
    assert msg.to_json(_meta())["data"] == {"message": "hello world"}
    assert msg.to_json(_meta())["type"] == "Text"


def test_tx_rx_zero_copy_and_ascii_fallback() -> None:
    """Verify ``fmt.Tx`` and ``fmt.Rx`` avoid eager copies and support ASCII."""
    raw_buf = bytearray(b"arm\r\n")
    tx = fmt.Tx(raw_buf)
    assert tx.data is raw_buf
    assert str(tx) == "→ TX  b'arm\\r\\n'"
    assert tx.render_body(ascii_only=True) == "-> TX  b'arm\\r\\n'"
    assert tx.payload_fields() == {"direction": "tx", "bytes_hex": "61726d0d0a"}

    view = memoryview(b"OK\r\n")
    rx = fmt.Rx(view)
    assert rx.data is view
    assert str(rx) == "← RX  b'OK\\r\\n'"
    assert rx.render_body(ascii_only=True) == "<- RX  b'OK\\r\\n'"
    assert rx.payload_fields() == {"direction": "rx", "bytes_hex": "4f4b0d0a"}


def test_state_message_rendering_and_json() -> None:
    """Verify ``fmt.State`` renders transition arrows and structured JSON."""
    state = fmt.State("idle", "armed")
    assert str(state) == "state: idle → armed"
    assert state.render_body(ascii_only=True) == "state: idle -> armed"
    assert state.to_json(_meta())["data"] == {"from": "idle", "to": "armed"}


def test_safety_message_full_line_highlight_and_plain_fallback() -> None:
    """Verify ``fmt.Safety`` highlights whole lines in colour mode only."""
    safety = fmt.Safety("HV armed (480 V)")
    meta = _meta(levelno=logging.WARNING, levelname="WARNING")

    assert str(safety) == "SAFETY: HV armed (480 V)"
    assert safety.payload_fields() == {"event": "HV armed (480 V)"}

    coloured = safety.render_console(meta, ConsoleOpts(colour=True, width=88))
    assert coloured.startswith(SAFETY_HIGHLIGHT)
    assert coloured.endswith(ANSI_RESET)

    plain = safety.render_console(meta, ConsoleOpts(colour=False, width=88))
    assert "\033[" not in plain
    assert "SAFETY: HV armed (480 V)" in plain

    file_line = safety.render_text(meta, TextFileOpts())
    assert "\033[" not in file_line
    assert "[MainThread] [ChipSHOUTER(left)] SAFETY: HV armed (480 V)" in file_line


def test_safety_multiline_highlights_each_line() -> None:
    """Verify multi-line ``fmt.Safety`` with traceback highlights each line."""
    safety = fmt.Safety("Interlock tripped")
    meta = _meta(
        levelno=logging.ERROR,
        levelname="ERROR",
        exc_text="Traceback:\nRuntimeError: open lid",
    )
    rendered = safety.render_console(meta, ConsoleOpts(colour=True, width=88))
    lines = rendered.splitlines()
    assert len(lines) == 3
    assert all(
        line.startswith(SAFETY_HIGHLIGHT) and line.endswith(ANSI_RESET)
        for line in lines
    )


def test_divider_unframed_on_console_and_framed_in_file() -> None:
    """Verify ``fmt.Divider`` renders unframed rule on console, framed in file."""
    div = fmt.Divider("Sweep 1")
    meta = _meta()

    assert str(div) == "── Sweep 1 ──"
    assert div.render_body(ascii_only=True) == "-- Sweep 1 --"

    console_line = div.render_console(
        meta, ConsoleOpts(colour=False, width=40, ascii_only=True)
    )
    assert console_line.startswith("-- Sweep 1 ")
    assert len(console_line) == 40
    assert "INFO" not in console_line

    console_coloured = div.render_console(meta, ConsoleOpts(colour=True, width=40))
    assert console_coloured.startswith("\033[32m")
    assert console_coloured.endswith(ANSI_RESET)

    file_line = div.render_text(meta, TextFileOpts(ascii_only=True))
    assert "INFO" in file_line
    assert "[ChipSHOUTER(left)]" in file_line
    assert "-- Sweep 1 --" in file_line


def test_table_rendering_snapshot_empty_and_json() -> None:
    """Verify ``fmt.Table`` alignment, snapshot isolation, empty state, and JSON."""
    empty = fmt.Table([], title="Summary")
    assert str(empty) == "Summary (empty)"
    assert empty.payload_fields() == {"title": "Summary", "rows": []}

    rows: list[dict[str, object]] = [
        {"Device": "left", "V": 480},
        {"Device": "right", "V": 300, "Note": "ok"},
    ]
    table = fmt.Table(rows, title="Devices")
    # Mutating caller data after construction must not affect the snapshot.
    rows[0]["V"] = 999
    rows.append({"Device": "extra"})

    body = table.render_body(ascii_only=True)
    lines = body.splitlines()
    assert lines[0] == "Devices"
    assert "Device" in lines[1] and "Note" in lines[1]
    assert set(lines[2].replace(" ", "")) == {"-"}
    assert "480" in lines[3]
    assert "999" not in body
    assert len(table.rows) == 2
    assert table.to_json(_meta())["data"]["rows"][0]["V"] == 480


def test_continuation_indent_and_console_truncation_only() -> None:
    """Verify 4-space continuation indent and console-only ``max_len`` truncation."""
    long_text = "x" * 50
    msg = fmt.Text(long_text)
    meta = _meta(exc_text="Traceback (most recent call last):\nValueError: boom")

    console_out = msg.render_console(
        meta, ConsoleOpts(colour=False, width=88, ascii_only=True, max_len=20)
    )
    console_lines = console_out.splitlines()
    assert "..." in console_lines[0]
    assert long_text not in console_lines[0]
    assert console_lines[1].startswith("    Traceback")
    assert console_lines[2].startswith("    ValueError: boom")

    file_out = msg.render_text(meta, TextFileOpts())
    file_lines = file_out.splitlines()
    assert long_text in file_lines[0]
    assert file_lines[1].startswith("    Traceback")
    assert file_lines[2].startswith("    ValueError: boom")

    json_payload = msg.to_json(meta)
    assert json_payload["data"]["message"] == long_text
    assert json_payload["exc"] == meta.exc_text

    # Tiny max_len <= marker length slices cleanly without exceeding max_len.
    tiny = msg.render_console(
        meta, ConsoleOpts(colour=False, width=88, ascii_only=True, max_len=2)
    )
    assert tiny.splitlines()[0].endswith(" xx")

    # Uncapped source_max_width=0 preserves full source label without truncation.
    uncapped = msg.render_console(
        _meta(source="A" * 50),
        ConsoleOpts(colour=False, width=80, source_max_width=0),
    )
    assert ("A" * 50) in uncapped


def test_divider_console_preserves_exc_and_stack_text() -> None:
    """Verify ``fmt.Divider.render_console`` appends indented traceback and stack."""
    meta = _meta(
        levelno=logging.ERROR,
        levelname="ERROR",
        exc_text="Traceback (most recent call last):\nRuntimeError: boom",
        stack_text="Stack (most recent call last):\n  File x.py, line 1",
    )
    rendered = fmt.Divider("teardown").render_console(
        meta, ConsoleOpts(colour=True, width=40, ascii_only=True)
    )
    lines = rendered.splitlines()
    assert lines[0].startswith("\033[31m-- teardown ")
    assert lines[0].endswith("\033[0m")
    assert lines[1] == "    Traceback (most recent call last):"
    assert lines[2] == "    RuntimeError: boom"
    assert lines[3] == "    Stack (most recent call last):"
    assert lines[4] == "      File x.py, line 1"


def test_record_meta_from_record_fills_chain_and_source() -> None:
    """Verify ``RecordMeta.from_record`` reads chain and derived source label."""
    record = logging.LogRecord(
        name="faultsmith.devices.demo",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="hi",
        args=(),
        exc_info=None,
    )
    plain = RecordMeta.from_record(record)
    assert plain.owner_link is None
    assert plain.source == "faultsmith.devices.demo"

    owner = SourceLink("ChipSHOUTER(left)")
    link = SourceLink("TtyDriver(/dev/ttyUSB0)", parent=owner)
    record.logger_owner_link = link
    meta = RecordMeta.from_record(record)
    assert meta.owner_link is link
    assert meta.owner_link.link_chain == (owner, link)
    assert meta.source == "ChipSHOUTER(left) > TtyDriver(/dev/ttyUSB0)"
    assert _meta().owner_link is None
