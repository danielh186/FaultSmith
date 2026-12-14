# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.core.validation`."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from faultsmith.core import (
    resolve_existing_file_path,
    validate_finite_real,
    validate_int,
    validate_non_negative_finite,
    validate_positive_finite,
    validate_positive_int,
    validate_real_in_bounds,
)


class TestValidateFiniteReal:
    """Unit tests for real-number validation helpers."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [(0, 0.0), (0.0, 0.0), (1, 1.0), (2.5, 2.5)],
    )
    def test_valid_non_negative_and_positive(
        self, value: int | float, expected: float
    ) -> None:
        """Verify valid real numbers normalize to ``float``.

        Args:
            value: Valid numeric input.
            expected: Expected ``float`` return value.
        """
        assert validate_non_negative_finite(value, "delay") == expected
        if expected > 0:
            assert validate_positive_finite(value, "timeout") == expected

    @pytest.mark.parametrize("bad_type", [True, False, None, "1.0", b"1"])
    def test_rejects_booleans_and_non_numbers_with_type_error(
        self, bad_type: Any
    ) -> None:
        """Verify booleans and non-real values raise ``TypeError``.

        Args:
            bad_type: Invalid type value.
        """
        with pytest.raises(TypeError, match="real number"):
            validate_finite_real(bad_type, "param")

    @pytest.mark.parametrize("bad_val", [math.nan, math.inf, -math.inf])
    def test_rejects_non_finite_values(self, bad_val: float) -> None:
        """Verify ``NaN`` and infinities raise ``ValueError``.

        Args:
            bad_val: Non-finite float value.
        """
        with pytest.raises(ValueError, match="finite"):
            validate_finite_real(bad_val, "param", allow_negative=True)

    def test_sign_and_bounds_checks(self) -> None:
        """Verify zero, negative, one-sided, and two-sided bound enforcement."""
        with pytest.raises(ValueError, match="positive"):
            validate_positive_finite(0.0, "timeout")
        with pytest.raises(ValueError, match="non-negative"):
            validate_non_negative_finite(-0.1, "delay")

        assert validate_finite_real(-5, "offset", allow_negative=True) == -5.0
        assert validate_finite_real(2.0, "x", min_value=1.0) == 2.0
        assert validate_finite_real(2.0, "x", max_value=3.0) == 2.0

        with pytest.raises(ValueError, match=">= 1.0"):
            validate_finite_real(0.5, "x", min_value=1.0)
        with pytest.raises(ValueError, match="<= 3.0"):
            validate_finite_real(3.5, "x", max_value=3.0)

        assert validate_real_in_bounds(5, "v", min_value=-10.0, max_value=10.0) == 5.0
        with pytest.raises(ValueError, match="out of bounds"):
            validate_real_in_bounds(11.0, "v", min_value=-10.0, max_value=10.0)


class TestValidateInt:
    """Unit tests for integer validation helpers."""

    def test_valid_integers(self) -> None:
        """Verify valid integers pass and respect bounds."""
        assert validate_positive_int(1, "count") == 1
        assert validate_int(0, "num", min_value=0, max_value=10) == 0
        assert validate_int(10, "num", min_value=0, max_value=10) == 10

    @pytest.mark.parametrize("bad_type", [True, False, 1.0, "1", None])
    def test_rejects_non_integers_and_booleans(self, bad_type: Any) -> None:
        """Verify booleans and non-``int`` values raise ``TypeError``.

        Args:
            bad_type: Invalid type value.
        """
        with pytest.raises(TypeError, match="an int"):
            validate_int(bad_type, "count")

    def test_rejects_out_of_bounds(self) -> None:
        """Verify integer lower and upper bound checks."""
        with pytest.raises(ValueError, match=">= 1"):
            validate_positive_int(0, "count")
        with pytest.raises(ValueError, match="<= 5"):
            validate_int(6, "count", max_value=5)


class TestResolveExistingFilePath:
    """Unit tests for resolving paths of existing files."""

    @pytest.mark.parametrize("given", ["fw.bin", "./sub/../fw.bin", "~/fw.bin"])
    def test_returns_absolute_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, given: str
    ) -> None:
        """Relative and ``~`` paths resolve to the same absolute file.

        Args:
            tmp_path: Temporary directory acting as cwd and home.
            monkeypatch: Pytest monkeypatch fixture.
            given: Path spelling under test.
        """
        (tmp_path / "sub").mkdir()
        (tmp_path / "fw.bin").write_bytes(b"")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path))

        result = resolve_existing_file_path(given, "path")

        assert result == (tmp_path / "fw.bin").resolve()

    def test_accepts_path_objects_and_follows_links(self, tmp_path: Path) -> None:
        """A symbolic link resolves to its target.

        Args:
            tmp_path: Temporary directory.
        """
        target = tmp_path / "real.bin"
        target.write_bytes(b"")
        link = tmp_path / "link.bin"
        link.symlink_to(target)

        assert resolve_existing_file_path(link, "path") == target.resolve()

    @pytest.mark.parametrize("name", ["missing.bin", "."])
    def test_rejects_anything_but_a_file(self, tmp_path: Path, name: str) -> None:
        """Missing paths and directories are refused, naming the parameter.

        Args:
            tmp_path: Temporary directory.
            name: Entry below ``tmp_path``.
        """
        with pytest.raises(FileNotFoundError, match="image is not an existing file"):
            resolve_existing_file_path(tmp_path / name, "image")
