# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for the pull request report."""

from pathlib import Path

import pytest

from scripts.suppression_policy.report import REPORT_MARKER, build_report, main
from tests.unit.suppression_policy.helpers import (
    SOURCE,
    commit,
    make_suppression,
    write_and_stage,
)


def test_build_report_is_empty_without_suppressions() -> None:
    """Verify no report text is produced when nothing was suppressed."""
    assert build_report([], "https://github.com/o/r", "abc") == ""


def test_build_report_lists_rule_location_and_reason() -> None:
    """Verify the report is a marked table with a link to the head commit."""
    report = build_report(
        [make_suppression(reason="a | b")], "https://github.com/o/r", "abc123"
    )

    assert report.startswith(REPORT_MARKER)
    assert "| `W505` |" in report
    assert "https://github.com/o/r/blob/abc123/src/a.py#L3" in report
    assert "a \\| b" in report


def test_build_report_without_repository_has_plain_locations() -> None:
    """Verify locations are not linked when no repository URL is given."""
    report = build_report([make_suppression()], None, None)

    assert "`src/a.py:3`" in report
    assert "](" not in report


def test_main_prints_table_for_added_suppressions(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify the CLI lists suppressions added between two refs.

    Args:
        repo: Temporary git repository.
        monkeypatch: Pytest monkeypatch fixture.
        capsys: Pytest capture fixture for the printed report.
    """
    monkeypatch.chdir(repo)
    write_and_stage(repo, "README", "base\n")
    base = commit(repo, "chore: Base")

    assert main(["--base", base, "--head", "HEAD"]) == 0
    assert capsys.readouterr().out == ""

    write_and_stage(repo, "src/a.py", SOURCE)
    head = commit(repo, "feat: Add")
    code = main(
        [
            "--base",
            base,
            "--head",
            head,
            "--repo-url",
            "https://github.com/o/r",
            "--sha",
            head,
        ]
    )

    out = capsys.readouterr().out
    assert code == 0
    assert "| `W505` |" in out
    assert f"https://github.com/o/r/blob/{head}/src/a.py#L2" in out
    assert "unbreakable URL" in out
