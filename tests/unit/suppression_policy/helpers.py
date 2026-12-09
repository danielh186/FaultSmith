# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Shared helpers for the suppression policy tests."""

import subprocess
from pathlib import Path

from scripts.suppression_policy.core import Suppression

#: Python source with one justified suppression on line 2.
SOURCE = "x = 1\ny = 2  # noqa: W505 - unbreakable URL\n"


def make_suppression(
    rules: tuple[str, ...] = ("W505",),
    path: str = "src/a.py",
    line: int = 3,
    reason: str = "unbreakable URL",
) -> Suppression:
    """Build a suppression for tests.

    Args:
        rules: Rule codes targeted by the suppression. Defaults to ``("W505",)``.
        path: Repository-relative file path. Defaults to ``"src/a.py"``.
        line: One-based line number. Defaults to 3.
        reason: Inline reason text. Defaults to ``"unbreakable URL"``.

    Returns:
        The constructed suppression.
    """
    return Suppression(path, line, "noqa", rules, reason)


def git(repo: Path, *args: str) -> str:
    """Run git inside a test repository.

    Args:
        repo: Repository directory.
        *args: Git arguments.

    Returns:
        Captured standard output.
    """
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def write_and_stage(repo: Path, name: str, text: str) -> None:
    """Write a file in the repository and stage it.

    Args:
        repo: Repository directory.
        name: Repository-relative file name.
        text: File content.
    """
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    git(repo, "add", name)


def commit(repo: Path, message: str) -> str:
    """Create a commit from the staged changes.

    Args:
        repo: Repository directory.
        message: Full commit message.

    Returns:
        The new commit hash.
    """
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()
