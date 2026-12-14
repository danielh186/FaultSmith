# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :class:`SCPIClient`."""

from __future__ import annotations

import threading
import time

import pytest

from faultsmith.core import NotConnectedError
from faultsmith.drivers.communication.scpi import (
    SCPIClient,
    SCPICommandError,
    SCPIError,
    SCPIErrorEntry,
    encode_binary_block,
)
from tests.fakes.scpi import FakeSCPITransport


class TestSCPIClientLifecycleAndValidation:
    """Tests for :class:`SCPIClient` constructor validation and lifecycle."""

    def test_invalid_constructor_args_raise(self) -> None:
        """Verify empty terminators, unknown encoding, and negative delay fail."""
        transport = FakeSCPITransport()
        with pytest.raises(ValueError, match="write_terminator"):
            SCPIClient(transport, write_terminator=b"")
        with pytest.raises(ValueError, match="read_terminator"):
            SCPIClient(transport, read_terminator=b"")
        with pytest.raises(ValueError, match="encoding"):
            SCPIClient(transport, encoding="not-a-real-encoding-xyz")
        with pytest.raises(ValueError, match="command_delay"):
            SCPIClient(transport, command_delay=-0.1)

    def test_disconnected_operations_raise_not_connected(self) -> None:
        """Verify I/O methods require an active connection."""
        client = SCPIClient(FakeSCPITransport())
        assert client.is_connected is False
        with pytest.raises(NotConnectedError):
            client.write("*CLS")
        with pytest.raises(NotConnectedError):
            client.query("*IDN?")
        with pytest.raises(NotConnectedError):
            client.clear()

    def test_context_manager_and_properties(self) -> None:
        """Verify ``with`` lifecycle and property accessors."""
        transport = FakeSCPITransport(timeout=2.0)
        client = SCPIClient(
            transport,
            write_terminator=b"\r\n",
            read_terminator=b"\r\n",
            encoding="utf-8",
            command_delay=0.0,
        )
        assert client.transport is transport
        assert client.write_terminator == b"\r\n"
        assert client.read_terminator == b"\r\n"
        assert client.encoding == "utf-8"
        assert client.command_delay == 0.0
        assert client.timeout == 2.0
        client.timeout = 3.5
        assert transport.timeout == 3.5

        with client as active:
            assert active is client
            assert active.is_connected is True
        assert client.is_connected is False


class TestSCPIClientQueriesAndCommands:
    """Tests for typed queries, binary blocks, IEEE 488.2 commands, and errors."""

    def test_typed_queries_and_writes(self) -> None:
        """Verify text, float, int, bool, float-list, and binary queries."""
        payload = b"\x00\x01\n\xffraw"
        transport = FakeSCPITransport(
            responses={
                ":MEAS:VOLT?": "3.301E+00",
                ":ACQ:MDEP?": "1.000E+03",
                ":OUTP?": "ON",
                ":TRAC:DATA?": "1.0, 2.5, 3.0E-1",
                ":WAV:DATA?": encode_binary_block(payload) + b"\n",
            }
        )
        with SCPIClient(transport) as scpi:
            scpi.write("  :OUTP ON  ")
            assert transport.sent[-1] == b":OUTP ON\n"

            assert scpi.query_float(":MEAS:VOLT?") == pytest.approx(3.301)
            assert scpi.query_int(":ACQ:MDEP?") == 1000
            assert scpi.query_bool(":OUTP?") is True
            assert scpi.query_float_list(":TRAC:DATA?") == pytest.approx(
                [1.0, 2.5, 0.3]
            )
            assert scpi.query_binary_block(":WAV:DATA?") == payload

            scpi.write_binary_block("  :SYST:SET ", b"\x10\x20")
            assert transport.sent[-1] == b":SYST:SET #12\x10\x20\n"

            scpi.write_binary_block(":DATA:DAC VOLATILE,", b"\x10\x20")
            assert transport.sent[-1] == b":DATA:DAC VOLATILE,#12\x10\x20\n"

            with pytest.raises(ValueError, match="empty"):
                scpi.write("   ")
            with pytest.raises(ValueError, match="empty"):
                scpi.write_binary_block("  ", b"\x00")

    def test_decode_failure_raises_scpi_error(self) -> None:
        """Verify non-ASCII reply on ASCII client raises :class:`SCPIError`."""
        transport = FakeSCPITransport(responses={"*IDN?": b"\xff\xfe\n"})
        with SCPIClient(transport, encoding="ascii") as scpi:
            with pytest.raises(SCPIError, match="Failed to decode"):
                scpi.query("*IDN?")

    def test_ieee_488_2_common_commands(self) -> None:
        """Verify ``*IDN?``, ``*RST``, ``*OPC?``, ``*CLS``, ``*TST?``, ``clear``."""
        transport = FakeSCPITransport(
            responses={
                "*IDN?": "RIGOL TECHNOLOGIES,DHO924,SN123,00.01.02",
                "*OPC?": "1",
                "*TST?": "0",
            }
        )
        with SCPIClient(transport) as scpi:
            idn = scpi.identify()
            assert idn.manufacturer == "RIGOL TECHNOLOGIES"
            assert idn.model == "DHO924"
            assert idn.serial == "SN123"
            assert idn.firmware == "00.01.02"

            scpi.reset(wait=True)
            assert b"*RST\n" in transport.sent
            assert b"*OPC?\n" in transport.sent

            scpi.clear_status()
            assert transport.sent[-1] == b"*CLS\n"

            assert scpi.self_test() == 0
            scpi.clear()
            assert transport.clear_count == 1

    def test_wait_complete_polls_zero_and_rejects_invalid(self) -> None:
        """Verify ``*OPC?`` polls through ``0`` to ``1``, times out, or errors."""
        polling = FakeSCPITransport(responses={"*OPC?": ["0", "0", "1"]})
        with SCPIClient(polling) as scpi:
            scpi.wait_complete(timeout=1.0, poll_interval=0.001)

        stuck = FakeSCPITransport(responses={"*OPC?": "0"})
        with SCPIClient(stuck) as scpi:
            with pytest.raises(TimeoutError, match=r"\*OPC\?"):
                scpi.wait_complete(timeout=0.03, poll_interval=0.005)

        bad_num = FakeSCPITransport(responses={"*OPC?": "2"})
        with SCPIClient(bad_num) as scpi:
            with pytest.raises(SCPIError, match=r"\*OPC\?"):
                scpi.wait_complete()

        bad_str = FakeSCPITransport(responses={"*OPC?": "INVALID"})
        with SCPIClient(bad_str) as scpi:
            with pytest.raises(SCPIError, match=r"\*OPC\?"):
                scpi.wait_complete()

    def test_error_queue_draining_and_check_errors(self) -> None:
        """Verify ``read_error``, ``read_all_errors``, and ``check_errors``."""
        transport = FakeSCPITransport(
            responses={
                "SYST:ERR?": [
                    '-113,"Undefined header"',
                    '-222,"Data out of range"',
                    '0,"No error"',
                ]
            }
        )
        with SCPIClient(transport) as scpi:
            with pytest.raises(SCPICommandError) as exc_info:
                scpi.check_errors()
            assert exc_info.value.errors == (
                SCPIErrorEntry(-113, "Undefined header"),
                SCPIErrorEntry(-222, "Data out of range"),
            )
            # Queue is now empty (next reply stays at 0,"No error")
            scpi.check_errors()
            assert scpi.read_error() is None

    def test_command_delay_paces_consecutive_writes(self) -> None:
        """Verify ``command_delay`` enforces spacing between consecutive writes."""
        transport = FakeSCPITransport()
        with SCPIClient(transport, command_delay=0.03) as scpi:
            t0 = time.monotonic()
            scpi.write(":CMD1")
            scpi.write(":CMD2")
            elapsed = time.monotonic() - t0
            assert elapsed >= 0.025

    def test_concurrent_queries_are_serialized(self) -> None:
        """Verify concurrent threads do not interleave SCPI query/reply pairs."""

        def _echo(raw: bytes) -> str:
            return f"REPLY:{raw.decode().strip()}"

        transport = FakeSCPITransport(responses={"Q1?": _echo, "Q2?": _echo})
        results: dict[str, list[str]] = {"Q1?": [], "Q2?": []}

        with SCPIClient(transport) as scpi:

            def _worker(cmd: str) -> None:
                for _ in range(20):
                    results[cmd].append(scpi.query(cmd))

            t1 = threading.Thread(target=_worker, args=("Q1?",))
            t2 = threading.Thread(target=_worker, args=("Q2?",))
            t1.start()
            t2.start()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

        assert results["Q1?"] == ["REPLY:Q1?"] * 20
        assert results["Q2?"] == ["REPLY:Q2?"] * 20
