# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for locating and exporting the firmware sources."""

from pathlib import Path

import pytest

from faultsmith import firmware


def test_export_copies_all_sources(tmp_path: Path) -> None:
    """Verify that every shipped source is copied unchanged."""
    files = firmware.export(tmp_path / "new")

    shipped = sorted(path.name for path in firmware.get_include().iterdir())
    assert sorted(path.name for path in files) == shipped
    for path in files:
        assert path.read_bytes() == (firmware.get_include() / path.name).read_bytes()


def test_export_keeps_existing_files_unless_overwrite(tmp_path: Path) -> None:
    """Verify that adapted files are only replaced on request."""
    adapted = tmp_path / "example_main.c"
    adapted.write_text("adapted")

    with pytest.raises(FileExistsError):
        firmware.export(tmp_path)
    assert adapted.read_text() == "adapted"
    assert list(tmp_path.iterdir()) == [adapted]

    firmware.export(tmp_path, overwrite=True)
    assert adapted.read_text() != "adapted"
