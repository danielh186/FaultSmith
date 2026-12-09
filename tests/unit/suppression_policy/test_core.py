# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for the shared suppression parsing in ``core``."""

from pathlib import Path

import pytest

from scripts.suppression_policy.core import (
    Suppression,
    added_lines,
    amended_suppressions,
    find_suppressions,
    staged_suppressions,
)
from tests.unit.suppression_policy.helpers import commit, git, write_and_stage

_PADDING = "".join(f"value_{index} = {index}\n" for index in range(30))


def test_find_noqa_with_reason() -> None:
    """Verify a ``noqa`` comment yields its code and inline reason."""
    found = find_suppressions("x = 1  # noqa: W505 - unbreakable URL\n", "a.py")

    assert found == [Suppression("a.py", 1, "noqa", ("W505",), "unbreakable URL")]


def test_find_multiple_codes_and_ty_ignore() -> None:
    """Verify comma-separated codes and ``ty: ignore`` rules are parsed."""
    source = "a = 1  # noqa: E501, W505 - long\nb = 2  # ty: ignore[no-stubs] - x\n"

    found = find_suppressions(source, "a.py")

    assert [(s.kind, s.rules) for s in found] == [
        ("noqa", ("E501", "W505")),
        ("ty: ignore", ("no-stubs",)),
    ]


def test_find_bare_directives_have_no_rules() -> None:
    """Verify blanket suppressions are reported with an empty rule tuple."""
    source = "a = 1  # noqa\nb = 2  # type: ignore\nc = 3  # ty: ignore\n"

    found = find_suppressions(source, "a.py")

    assert [s.rules for s in found] == [(), (), ()]


def test_find_pragma_no_cover_uses_fixed_rule_name() -> None:
    """Verify ``pragma: no cover`` maps to the ``no-cover`` rule name."""
    found = find_suppressions("x = 1  # pragma: no cover - why\n", "a.py")

    assert found[0].rules == ("no-cover",)
    assert found[0].reason == "why"


def test_find_ignores_directives_inside_strings() -> None:
    """Verify directive text in strings and docstrings is not a suppression."""
    source = '"""Docstring with # noqa: W505."""\nx = "# noqa: F401"\n'

    assert find_suppressions(source, "a.py") == []


def test_find_reason_may_contain_hash_and_second_directive() -> None:
    """Verify a ``#`` inside a reason and a second directive are handled."""
    source = "x = 1  # noqa: F401 - see #12  # ty: ignore[rule] - other\n"

    found = find_suppressions(source, "a.py")

    assert [(s.kind, s.reason) for s in found] == [
        ("noqa", "see #12"),
        ("ty: ignore", "other"),
    ]


def test_find_without_dash_has_empty_reason() -> None:
    """Verify trailing text without the `` - `` separator is not a reason."""
    found = find_suppressions("x = 1  # noqa: F401 because\n", "a.py")

    assert found[0].reason == ""


def test_find_tolerates_untokenizable_source() -> None:
    """Verify broken source does not raise."""
    assert isinstance(find_suppressions("x = (\n", "a.py"), list)


def test_added_lines_parses_hunks_and_skips_deletions() -> None:
    """Verify added line ranges are extracted and pure deletions ignored."""
    diff = (
        "diff --git a/src/a.py b/src/a.py\n"
        "--- a/src/a.py\n"
        "+++ b/src/a.py\n"
        "@@ -1,0 +2,2 @@\n"
        "+x\n"
        "+y\n"
        "@@ -9 +11 @@\n"
        "-old\n"
        "+new\n"
        "@@ -20,2 +21,0 @@\n"
        "-gone\n"
        "-gone\n"
    )

    assert added_lines(diff) == {"src/a.py": {2, 3, 11}}


def test_added_lines_ignores_content_that_looks_like_a_header() -> None:
    """Verify an added line starting with ``++ `` is not read as a file header."""
    diff = (
        "diff --git a/a.py b/a.py\n"
        "--- a/a.py\n"
        "+++ b/a.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+++ not a header\n"
        "+ok\n"
    )

    assert added_lines(diff) == {"a.py": {1, 2}}


def test_added_lines_skips_deleted_files() -> None:
    """Verify a file deleted by the diff contributes no added lines."""
    diff = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"

    assert added_lines(diff) == {}


@pytest.mark.parametrize(
    ("source", "kind", "rules"),
    [
        ("x = 1  # NOQA\n", "noqa", ()),
        ("x = 1  # NoQA: e501 - why\n", "noqa", ("E501",)),
        ("x = 1  # RUFF: NOQA: F401 - why\n", "noqa", ("F401",)),
        ("x = 1  # TY: IGNORE[Rule] - why\n", "ty: ignore", ("Rule",)),
        ("x = 1  # Type: Ignore\n", "type: ignore", ()),
        ("x = 1  # PRAGMA: NO COVER\n", "pragma: no cover", ("no-cover",)),
    ],
)
def test_find_matches_directives_in_any_letter_case(
    source: str, kind: str, rules: tuple[str, ...]
) -> None:
    """Verify directives are recognised regardless of letter case.

    Args:
        source: Python source with one directive.
        kind: Expected directive kind.
        rules: Expected rule names; ``noqa`` codes are normalised to upper case.
    """
    found = find_suppressions(source, "a.py")

    assert [(s.kind, s.rules) for s in found] == [(kind, rules)]


def test_staged_suppressions_sees_a_renamed_and_edited_file(repo: Path) -> None:
    """Verify a suppression added while renaming a file is reported.

    Args:
        repo: Temporary git repository.
    """
    write_and_stage(repo, "a.py", _PADDING)
    commit(repo, "chore: Base")
    git(repo, "mv", "a.py", "b.py")
    write_and_stage(repo, "b.py", _PADDING + "x = 1  # noqa: F401 - why\n")
    assert "rename" in git(repo, "diff", "--cached", "--summary")

    found = staged_suppressions(repo)

    assert [(s.path, s.line, s.rules) for s in found] == [("b.py", 31, ("F401",))]


def test_staged_suppressions_ignores_a_pure_rename(repo: Path) -> None:
    """Verify moving a file does not report the suppressions it already had.

    Args:
        repo: Temporary git repository.
    """
    write_and_stage(repo, "a.py", "x = 1  # noqa: F401 - why\n" + _PADDING)
    commit(repo, "chore: Base")
    git(repo, "mv", "a.py", "b.py")
    assert "rename" in git(repo, "diff", "--cached", "--summary")

    assert staged_suppressions(repo) == []


@pytest.mark.parametrize("option", ["diff.mnemonicPrefix", "diff.noprefix"])
def test_staged_suppressions_ignores_user_diff_prefix_config(
    repo: Path, option: str
) -> None:
    """Verify the path parsing survives the user's diff prefix configuration.

    Args:
        repo: Temporary git repository.
        option: Boolean git config option that changes the diff path prefixes.
    """
    git(repo, "config", option, "true")
    write_and_stage(repo, "a.py", "x = 1\n")
    commit(repo, "chore: Base")
    write_and_stage(repo, "a.py", "x = 1\ny = 2  # noqa: F401 - why\n")

    found = staged_suppressions(repo)

    assert [(s.path, s.line) for s in found] == [("a.py", 2)]


def test_amended_suppressions_is_empty_without_a_commit(repo: Path) -> None:
    """Verify an unborn branch yields no amended suppressions.

    Args:
        repo: Temporary git repository.
    """
    write_and_stage(repo, "a.py", "x = 1  # noqa: F401 - why\n")

    assert amended_suppressions(repo) == []


def test_amended_suppressions_covers_a_root_commit(repo: Path) -> None:
    """Verify the empty tree is the base when HEAD has no parent.

    Args:
        repo: Temporary git repository.
    """
    write_and_stage(repo, "a.py", "x = 1  # noqa: F401 - why\n")
    commit(repo, "feat: Root")

    found = amended_suppressions(repo)

    assert [(s.path, s.line) for s in found] == [("a.py", 1)]


def test_amended_suppressions_include_head_and_staged_changes(repo: Path) -> None:
    """Verify the result spans the commit being amended plus staged additions.

    Args:
        repo: Temporary git repository.
    """
    write_and_stage(repo, "base.py", "x = 1\n")
    commit(repo, "chore: Base")
    write_and_stage(repo, "a.py", "x = 1  # noqa: F401 - why\n")
    commit(repo, "feat: Add a")
    write_and_stage(repo, "b.py", "y = 2  # noqa: E501 - why\n")

    found = amended_suppressions(repo)

    assert [(s.path, s.rules) for s in found] == [
        ("a.py", ("F401",)),
        ("b.py", ("E501",)),
    ]
    assert [s.path for s in staged_suppressions(repo)] == ["b.py"]
