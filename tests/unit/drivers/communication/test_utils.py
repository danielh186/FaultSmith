# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.drivers.communication.utils`."""

from __future__ import annotations

from typing import Any

import pytest

from faultsmith.drivers.communication.utils import convert_to_bytes, dict_to_str


class TestDictToStr:
    """Unit tests for :func:`dict_to_str`."""

    def test_empty_mapping_returns_empty_string(self) -> None:
        """Verify empty mappings produce an empty string."""
        assert dict_to_str({}) == ""

    def test_aligns_keys_and_indents_nested_mappings(self) -> None:
        """Verify flat and nested mappings align keys and indent four spaces."""
        rendered = dict_to_str(
            {
                "name": "Target",
                "metrics": {"temp": 42, "v": 3.3},
                "empty_nested": {},
            }
        )
        assert rendered == (
            "name         = Target\n"
            "metrics =\n"
            "    temp = 42\n"
            "    v    = 3.3\n"
            "empty_nested =\n"
        )


class TestConvertToBytes:
    """Unit tests for :func:`convert_to_bytes`."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (b"\x00\xff", b"\x00\xff"),
            (bytearray(b"abc"), b"abc"),
            (memoryview(b"xyz"), b"xyz"),
            ("", b""),
            ("OK\r\n", b"OK\r\n"),
            (0, b"\x00"),
            (255, b"\xff"),
            ([], b""),
            ((), b""),
            ([0, 65, 255], b"\x00A\xff"),
            ((1, 2, 3), b"\x01\x02\x03"),
            (range(3), b"\x00\x01\x02"),
            (["A", "T"], b"AT"),
        ],
    )
    def test_valid_inputs(self, value: Any, expected: bytes) -> None:
        """Verify valid byte-compatible inputs normalize to expected bytes.

        Args:
            value: Input value to convert.
            expected: Expected byte output.
        """
        result = convert_to_bytes(value)
        assert isinstance(result, bytes)
        assert result == expected

    @pytest.mark.parametrize("bad_value", [True, False, None, 1.5, {"a": 1}])
    def test_rejects_unsupported_types_including_bool(self, bad_value: Any) -> None:
        """Verify unsupported types and booleans raise ``TypeError``.

        Args:
            bad_value: Invalid type value.
        """
        with pytest.raises(TypeError):
            convert_to_bytes(bad_value)

    @pytest.mark.parametrize(
        "bad_value",
        [
            "héllo",
            -1,
            256,
            [-1],
            [256],
            [True],
            [65, "B"],
            ["ab"],
            ["ä"],
        ],
    )
    def test_rejects_out_of_range_or_invalid_sequences(self, bad_value: Any) -> None:
        """Verify non-ASCII strings, out-of-range ints, and bad sequences fail.

        Args:
            bad_value: Value triggering ``ValueError``.
        """
        with pytest.raises(ValueError):
            convert_to_bytes(bad_value)
