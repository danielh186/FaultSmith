# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for the commit message bullet check."""

from pathlib import Path

import pytest

from scripts.suppression_policy.commit_bullets import (
    ENFORCEMENT_MARKER_PATH,
    check_commit,
    is_exempt_message,
    main,
    parse_bullets,
)
from tests.unit.suppression_policy.helpers import (
    SOURCE,
    commit,
    git,
    make_suppression,
    write_and_stage,
)

_MARKER_SOURCE = Path(__file__).resolve().parents[3] / ENFORCEMENT_MARKER_PATH
_GOOD = "feat: X\n\n- [suppression] W505 in src/a.py:3: unbreakable URL\n"


def test_parse_bullets_reads_single_bullet() -> None:
    """Verify the canonical bullet format is parsed."""
    message = "feat: X\n\n- [suppression] W505 in src/a.py:3: unbreakable URL\n"

    bullets, malformed = parse_bullets(message)

    assert malformed == []
    assert [(b.rules, b.path, b.line, b.reason) for b in bullets] == [
        (("W505",), "src/a.py", 3, "unbreakable URL")
    ]


def test_parse_bullets_joins_wrapped_lines_and_rule_lists() -> None:
    """Verify wrapped continuation lines and comma-separated rules are handled."""
    message = (
        "feat: X\n\n"
        "- [suppression] E501, W505 in src/a.py:3: the URL is unbreakable and\n"
        "  exceeds the line limit\n"
        "- Unrelated bullet\n"
    )

    bullets, malformed = parse_bullets(message)

    assert malformed == []
    assert bullets[0].rules == ("E501", "W505")
    assert bullets[0].reason == "the URL is unbreakable and exceeds the line limit"


def test_parse_bullets_flags_malformed_and_ignores_git_comments() -> None:
    """Verify malformed bullets are reported and ``#`` comment lines skipped."""
    message = (
        "feat: X\n\n"
        "- [suppression] W505 in src/a.py: no line number\n"
        "- [suppression] W505 in src/a.py:3:\n"
        "# - [suppression] W505 in src/b.py:1: from the editor template\n"
    )

    bullets, malformed = parse_bullets(message)

    assert bullets == []
    assert len(malformed) == 2


@pytest.mark.parametrize(
    "bullet",
    [
        "- Suppress noisy logs in the CLI",
        "- Suppressed stack traces",
        "- Suppress W505 in src/a.py:3: unbreakable URL",
    ],
)
def test_parse_bullets_leaves_untagged_bullets_alone(bullet: str) -> None:
    """Verify bullets without the tag are plain prose, not policy bullets.

    Args:
        bullet: Body bullet that does not carry the ``[suppression]`` tag.
    """
    bullets, malformed = parse_bullets(f"feat: X\n\n{bullet}\n")

    assert bullets == []
    assert malformed == []
    assert check_commit(f"feat: X\n\n{bullet}\n", []) == []


@pytest.mark.parametrize(
    "bullet",
    [
        "- [Suppression] W505 in src/a.py:3: unbreakable URL",
        "- [suppress] W505 in src/a.py:3: unbreakable URL",
        "- [suppression] W505 in src/a.py: no line number",
    ],
)
def test_parse_bullets_reports_mistyped_tags_as_malformed(bullet: str) -> None:
    """Verify an attempt to use the tag that misses the format is reported.

    Args:
        bullet: Body bullet that tries to use the tag but is not valid.
    """
    bullets, malformed = parse_bullets(f"feat: X\n\n{bullet}\n")

    assert bullets == []
    assert malformed == [bullet]


def test_check_commit_suggests_the_tagged_bullet_for_an_untagged_one() -> None:
    """Verify an old-style bullet does not count and the tagged form is suggested."""
    message = "feat: X\n\n- Suppress W505 in src/a.py:3: unbreakable URL\n"

    problems = check_commit(message, [make_suppression()])

    assert len(problems) == 1
    assert "- [suppression] W505 in src/a.py:3: unbreakable URL" in problems[0]


def test_check_commit_accepts_matching_bullet() -> None:
    """Verify a matching bullet satisfies the check."""
    assert check_commit(_GOOD, [make_suppression()]) == []


def test_check_commit_accepts_one_bullet_for_several_rules() -> None:
    """Verify one comma-separated bullet covers several rules at one location."""
    message = "feat: X\n\n- [suppression] E501, W505 in src/a.py:3: unbreakable URL\n"

    assert check_commit(message, [make_suppression(rules=("E501", "W505"))]) == []


def test_check_commit_reports_missing_bullet_with_paste_ready_text() -> None:
    """Verify a missing bullet is reported together with the bullet to add."""
    problems = check_commit("feat: X\n", [make_suppression()])

    assert len(problems) == 1
    assert "- [suppression] W505 in src/a.py:3: unbreakable URL" in problems[0]


@pytest.mark.parametrize(
    "bullet",
    [
        "- [suppression] E501 in src/a.py:3: unbreakable URL",
        "- [suppression] W505 in src/other.py:3: unbreakable URL",
        "- [suppression] W505 in src/a.py:4: unbreakable URL",
    ],
    ids=["wrong-rule", "wrong-path", "wrong-line"],
)
def test_check_commit_rejects_mismatched_bullet(bullet: str) -> None:
    """Verify a bullet with the wrong rule, path, or line does not match.

    Args:
        bullet: A bullet that differs from the suppression in one field.
    """
    problems = check_commit(f"feat: X\n\n{bullet}\n", [make_suppression()])

    assert any("lacks a bullet" in p for p in problems)
    assert any("no matching suppression" in p for p in problems)


def test_check_commit_rejects_stale_bullet() -> None:
    """Verify a bullet without a suppression in the diff is reported."""
    problems = check_commit(_GOOD, [])

    assert len(problems) == 1
    assert "no matching suppression" in problems[0]


def test_check_commit_rejects_empty_reason() -> None:
    """Verify a bullet with an empty reason is treated as malformed."""
    message = "feat: X\n\n- [suppression] W505 in src/a.py:3:\n"

    problems = check_commit(message, [make_suppression()])

    assert any("malformed" in p for p in problems)


@pytest.mark.parametrize(
    ("message", "exempt"),
    [
        ("Merge branch 'x'\n", True),
        ("fixup! feat: X\n", True),
        ("squash! feat: X\n", True),
        ("feat: X\n", False),
        ("", False),
    ],
)
def test_is_exempt_message(message: str, exempt: bool) -> None:
    """Verify merge, fixup, and squash messages are exempt.

    Args:
        message: Commit message to classify.
        exempt: Whether the message should be skipped.
    """
    assert is_exempt_message(message) is exempt


def test_main_commit_msg_accepts_correct_bullet(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify the commit-msg mode accepts a message with the right bullet.

    Args:
        repo: Temporary git repository.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.chdir(repo)
    write_and_stage(repo, "src/a.py", SOURCE)
    message = repo / "MSG"
    message.write_text(
        "feat: X\n\n- [suppression] W505 in src/a.py:2: unbreakable URL\n",
        encoding="utf-8",
    )

    assert main(["commit-msg", str(message)]) == 0


def test_main_commit_msg_rejects_missing_bullet_and_wrong_line(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify the commit-msg mode rejects absent and wrong-line bullets.

    Args:
        repo: Temporary git repository.
        monkeypatch: Pytest monkeypatch fixture.
        capsys: Pytest capture fixture for the error output.
    """
    monkeypatch.chdir(repo)
    write_and_stage(repo, "src/a.py", SOURCE)
    message = repo / "MSG"

    message.write_text("feat: X\n", encoding="utf-8")
    assert main(["commit-msg", str(message)]) == 1
    assert (
        "- [suppression] W505 in src/a.py:2: unbreakable URL" in capsys.readouterr().err
    )

    message.write_text(
        "feat: X\n\n- [suppression] W505 in src/a.py:1: unbreakable URL\n",
        encoding="utf-8",
    )
    assert main(["commit-msg", str(message)]) == 1


def test_main_commit_msg_ignores_preexisting_suppressions(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify only suppressions added by the staged diff need a bullet.

    Args:
        repo: Temporary git repository.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.chdir(repo)
    write_and_stage(repo, "src/a.py", SOURCE)
    git(repo, "commit", "-q", "-m", "init")
    write_and_stage(repo, "src/a.py", SOURCE + "z = 3\n")
    message = repo / "MSG"
    message.write_text("feat: X\n", encoding="utf-8")

    assert main(["commit-msg", str(message)]) == 0


def test_check_commit_does_not_report_retained_bullets_as_stale() -> None:
    """Verify retained suppressions allow a bullet without requiring one."""
    retained = [make_suppression()]

    assert check_commit(_GOOD, [], retained) == []
    assert check_commit("feat: X\n", [], retained) == []


def test_main_commit_msg_accepts_a_message_only_amend(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify rewording a commit keeps its bullets valid with an empty staged diff.

    Args:
        repo: Temporary git repository.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.chdir(repo)
    write_and_stage(repo, "base.txt", "base\n")
    commit(repo, "chore: Base")
    write_and_stage(repo, "src/a.py", SOURCE)
    commit(repo, "feat: X\n\n- [suppression] W505 in src/a.py:2: unbreakable URL")
    message = repo / "MSG"
    message.write_text(
        "feat: Reworded\n\n- [suppression] W505 in src/a.py:2: unbreakable URL\n",
        encoding="utf-8",
    )

    assert git(repo, "diff", "--cached", "--name-only") == ""
    assert main(["commit-msg", str(message)]) == 0


def test_main_commit_msg_accepts_an_amend_that_stages_more_changes(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify bullets of the amended commit survive an unrelated staged change.

    Args:
        repo: Temporary git repository.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.chdir(repo)
    write_and_stage(repo, "src/a.py", SOURCE)
    commit(repo, "feat: X\n\n- [suppression] W505 in src/a.py:2: unbreakable URL")
    write_and_stage(repo, "src/b.py", "z = 3\n")
    message = repo / "MSG"
    message.write_text(_GOOD.replace("a.py:3", "a.py:2"), encoding="utf-8")

    assert main(["commit-msg", str(message)]) == 0


def test_main_commit_msg_still_rejects_a_bullet_for_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify a bullet matching neither the staged nor the previous commit fails.

    Args:
        repo: Temporary git repository.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.chdir(repo)
    write_and_stage(repo, "src/a.py", SOURCE)
    commit(repo, "feat: X\n\n- [suppression] W505 in src/a.py:2: unbreakable URL")
    write_and_stage(repo, "src/b.py", "z = 3\n")
    message = repo / "MSG"
    message.write_text(_GOOD.replace("a.py:3", "a.py:9"), encoding="utf-8")

    assert main(["commit-msg", str(message)]) == 1


def test_main_commit_msg_skips_merge_messages(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify merge commit messages are not checked.

    Args:
        repo: Temporary git repository.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.chdir(repo)
    write_and_stage(repo, "src/a.py", SOURCE)
    message = repo / "MSG"
    message.write_text("Merge branch 'x'\n", encoding="utf-8")

    assert main(["commit-msg", str(message)]) == 0


def test_main_range_checks_commits_after_enforcement_started(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify range mode exempts older commits and checks newer ones.

    Args:
        repo: Temporary git repository.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.chdir(repo)
    write_and_stage(repo, "README", "base\n")
    base = commit(repo, "chore: Base")
    write_and_stage(repo, "old.py", "x = 1  # noqa: W505 - old\n")
    commit(repo, "feat: Old commit without bullet")
    assert main(["range", f"{base}..HEAD"]) == 0

    write_and_stage(
        repo, ENFORCEMENT_MARKER_PATH, _MARKER_SOURCE.read_text(encoding="utf-8")
    )
    commit(repo, "build: Add the checker")
    assert main(["range", f"{base}..HEAD"]) == 0

    write_and_stage(repo, "new.py", SOURCE)
    commit(repo, "feat: New commit without bullet")
    assert main(["range", f"{base}..HEAD"]) == 1
