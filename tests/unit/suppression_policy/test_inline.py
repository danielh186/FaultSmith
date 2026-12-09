# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for the inline reason check."""

from pathlib import Path

import pytest

from scripts.suppression_policy.inline import inline_violations, main
from tests.unit.suppression_policy.helpers import (
    SOURCE,
    make_suppression,
    write_and_stage,
)


def test_inline_accepts_specific_rule_with_reason() -> None:
    """Verify a fully justified suppression is accepted."""
    assert inline_violations([make_suppression()]) == []


def test_inline_rejects_missing_reason() -> None:
    """Verify a suppression without a reason is rejected."""
    problems = inline_violations([make_suppression(reason="")])

    assert len(problems) == 1
    assert "src/a.py:3" in problems[0]
    assert "reason" in problems[0]


def test_inline_rejects_blanket_suppression() -> None:
    """Verify a suppression without a rule is rejected."""
    problems = inline_violations([make_suppression(rules=())])

    assert any("specific rule" in p for p in problems)


def test_main_rejects_missing_reason_in_given_files(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify the CLI checks exactly the files it is given.

    Args:
        repo: Temporary git repository.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.chdir(repo)
    (repo / "good.py").write_text(SOURCE, encoding="utf-8")
    (repo / "bad.py").write_text("x = 1  # noqa: W505\n", encoding="utf-8")

    assert main(["good.py"]) == 0
    assert main(["good.py", "bad.py"]) == 1


def test_main_all_scans_tracked_python_files(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ``--all`` checks every tracked Python file.

    Args:
        repo: Temporary git repository.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.chdir(repo)
    write_and_stage(repo, "pkg/bad.py", "x = 1  # noqa\n")

    assert main(["--all"]) == 1
