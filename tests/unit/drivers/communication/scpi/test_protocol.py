# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.communication.scpi.protocol` and errors."""

from __future__ import annotations

import pytest

from faultsmith.drivers.communication.scpi import (
    SCPICommandError,
    SCPIError,
    SCPIErrorEntry,
    SCPIIdentity,
    encode_binary_block,
    extract_binary_block,
    parse_binary_block_header,
    parse_error_entry,
    parse_idn,
    parse_scpi_bool,
    parse_scpi_float,
    parse_scpi_float_list,
    parse_scpi_int,
)


class TestSCPIErrors:
    """Tests for :class:`SCPIErrorEntry` and :class:`SCPICommandError`."""

    def test_error_entry_properties_and_str(self) -> None:
        """Verify ``is_error`` and string formatting for zero and non-zero codes."""
        ok = SCPIErrorEntry(0, "No error")
        err = SCPIErrorEntry(-113, "Undefined header")
        assert ok.is_error is False
        assert err.is_error is True
        assert str(err) == "-113: Undefined header"

    def test_command_error_formatting_and_validation(self) -> None:
        """Verify :class:`SCPICommandError` joins entries and rejects empty lists."""
        e1 = SCPIErrorEntry(-113, "Undefined header")
        e2 = SCPIErrorEntry(-200, "Execution error")
        exc = SCPICommandError([e1, e2])
        assert exc.errors == (e1, e2)
        assert "-113: Undefined header; -200: Execution error" in str(exc)

        custom = SCPICommandError([e1], message="custom summary")
        assert str(custom) == "custom summary"

        with pytest.raises(ValueError, match="at least one"):
            SCPICommandError([])


class TestParseIdn:
    """Tests for :func:`parse_idn`."""

    def test_standard_four_field_idn(self) -> None:
        """Verify standard 4-field IEEE 488.2 ``*IDN?`` parsing."""
        idn = parse_idn("RIGOL TECHNOLOGIES,DHO924,DHO9A256548559,00.01.02\n")
        assert idn == SCPIIdentity(
            manufacturer="RIGOL TECHNOLOGIES",
            model="DHO924",
            serial="DHO9A256548559",
            firmware="00.01.02",
            raw="RIGOL TECHNOLOGIES,DHO924,DHO9A256548559,00.01.02",
        )

    def test_short_and_extra_comma_idn(self) -> None:
        """Verify missing fields pad to ``""`` and extra commas stay in firmware."""
        short = parse_idn("ACME,PSU-1")
        assert short.manufacturer == "ACME"
        assert short.model == "PSU-1"
        assert short.serial == ""
        assert short.firmware == ""

        extra = parse_idn("ACME,SCOPE,SN1,1.0,build-42")
        assert extra.firmware == "1.0,build-42"

    def test_empty_idn_raises(self) -> None:
        """Verify blank ``*IDN?`` strings raise :class:`SCPIError`."""
        with pytest.raises(SCPIError, match="Empty"):
            parse_idn("   \r\n")


class TestParseErrorEntry:
    """Tests for :func:`parse_error_entry`."""

    @pytest.mark.parametrize(
        ("raw", "expected_code", "expected_msg"),
        [
            ('0,"No error"', 0, "No error"),
            ('+0,"No error"', 0, "No error"),
            ('-113,"Undefined header"', -113, "Undefined header"),
            ("-222,'Data out of range'", -222, "Data out of range"),
            ("0, No error ", 0, "No error"),
        ],
    )
    def test_valid_error_entries(
        self, raw: str, expected_code: int, expected_msg: str
    ) -> None:
        """Verify quoted, single-quoted, and unquoted error replies parse cleanly.

        Args:
            raw: Raw ``SYST:ERR?`` response string.
            expected_code: Expected integer error code.
            expected_msg: Expected stripped message.
        """
        entry = parse_error_entry(raw)
        assert entry == SCPIErrorEntry(code=expected_code, message=expected_msg)

    def test_malformed_error_entry_raises(self) -> None:
        """Verify unparsable error replies raise :class:`SCPIError`."""
        with pytest.raises(SCPIError, match="Malformed"):
            parse_error_entry("not-a-scpi-error")


class TestBinaryBlocks:
    """Tests for IEEE 488.2 binary block encoding and decoding."""

    @pytest.mark.parametrize("payload", [b"", b"\x00\n\r\xff", bytes(range(256))])
    def test_encode_and_extract_roundtrip(self, payload: bytes) -> None:
        """Verify ``encode_binary_block`` and ``extract_binary_block`` roundtrip.

        Args:
            payload: Raw binary payload bytes.
        """
        encoded = encode_binary_block(payload)
        header_len, payload_len = parse_binary_block_header(encoded)
        assert payload_len == len(payload)
        assert encoded[header_len:] == payload
        assert extract_binary_block(encoded) == payload
        assert extract_binary_block(encoded + b"\r\n") == payload

    @pytest.mark.parametrize(
        "bad_header",
        [b"", b"#", b"X15hello", b"#A5hello", b"#0hello", b"#312", b"#2ab"],
    )
    def test_parse_binary_block_header_rejects_invalid(self, bad_header: bytes) -> None:
        """Verify malformed headers raise :class:`SCPIError`.

        Args:
            bad_header: Malformed binary block header bytes.
        """
        with pytest.raises(SCPIError):
            parse_binary_block_header(bad_header)

    def test_extract_binary_block_rejects_truncated_and_trailing(self) -> None:
        """Verify truncated payloads and non-terminator trailing bytes fail."""
        with pytest.raises(SCPIError, match="Truncated"):
            extract_binary_block(b"#15abc")
        with pytest.raises(SCPIError, match="Unexpected trailing"):
            extract_binary_block(b"#13abcEXTRA")

    def test_encode_binary_block_rejects_oversized_payload(self) -> None:
        """Verify payloads exceeding 9-digit length raise :class:`ValueError`."""

        class _HugeBytes(bytes):
            def __len__(self) -> int:
                return 1_000_000_000

        with pytest.raises(ValueError, match="exceeds"):
            encode_binary_block(_HugeBytes())


class TestScalarAndListParsers:
    """Tests for boolean, float, int, and float-list SCPI parsers."""

    @pytest.mark.parametrize("raw", ["1", "ON", "on", "TRUE", " true \n"])
    def test_parse_bool_true(self, raw: str) -> None:
        """Verify truthy SCPI tokens parse as ``True``.

        Args:
            raw: Raw truthy response string.
        """
        assert parse_scpi_bool(raw) is True

    @pytest.mark.parametrize("raw", ["0", "OFF", "off", "FALSE", " false \n"])
    def test_parse_bool_false(self, raw: str) -> None:
        """Verify falsy SCPI tokens parse as ``False``.

        Args:
            raw: Raw falsy response string.
        """
        assert parse_scpi_bool(raw) is False

    def test_parse_bool_invalid(self) -> None:
        """Verify unknown boolean tokens raise :class:`ValueError`."""
        with pytest.raises(ValueError):
            parse_scpi_bool("MAYBE")

    def test_parse_float(self) -> None:
        """Verify float parsing handles scientific notation and rejects blanks."""
        assert parse_scpi_float(" 1.250E-03\n") == pytest.approx(0.00125)
        with pytest.raises(ValueError):
            parse_scpi_float("   ")

    def test_parse_int(self) -> None:
        """Verify int parsing handles plain ints and exact scientific notation."""
        assert parse_scpi_int(" 42 ") == 42
        assert parse_scpi_int("1.000E+02") == 100
        with pytest.raises(ValueError):
            parse_scpi_int("3.14")
        with pytest.raises(ValueError):
            parse_scpi_int("nan")
        with pytest.raises(ValueError):
            parse_scpi_int("")

    def test_parse_float_list(self) -> None:
        """Verify comma-separated float lists, empty replies, and invalid sep."""
        assert parse_scpi_float_list("1.0, 2.5, 3.0E-1") == pytest.approx(
            [1.0, 2.5, 0.3]
        )
        assert parse_scpi_float_list("  ") == []
        with pytest.raises(ValueError):
            parse_scpi_float_list("1.0,2.0", sep="")
