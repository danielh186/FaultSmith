# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Shared building blocks of the suppression policy checks.

Finds suppression comments (``noqa``, ``ty: ignore``, ``type: ignore`` and
``pragma: no cover``) in Python source, locates the ones a diff adds, and wraps
the git calls needed to do so.
"""

import io
import os
import re
import subprocess
import sys
import tokenize
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

#: Rule name used for ``pragma: no cover``, which has no rule code of its own.
_NO_COVER_RULE = "no-cover"

# Ruff accepts the noqa keyword in any letter case, so every directive is matched
# case-insensitively to keep the policy from being bypassed with upper case.
_NOQA = re.compile(
    r"#\s*(?:ruff:\s*)?noqa\b(?::\s*(?P<codes>[A-Z]+[0-9]+(?:[,\s]+[A-Z]+[0-9]+)*))?",
    re.IGNORECASE,
)
_TY_IGNORE = re.compile(r"#\s*ty:\s*ignore\b(?:\[(?P<codes>[^\]]*)\])?", re.IGNORECASE)
_TYPE_IGNORE = re.compile(
    r"#\s*type:\s*ignore\b(?:\[(?P<codes>[^\]]*)\])?", re.IGNORECASE
)
_PRAGMA = re.compile(r"#\s*pragma:\s*no\s*cover\b", re.IGNORECASE)
_REASON = re.compile(r"\s+-\s+(?P<reason>\S.*)")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")

#: Options shared by every diff and show call that feeds ``added_lines``.
#:
#: ``--find-renames`` is explicit so the result does not depend on the user's
#: ``diff.renames`` config, and ``R`` stays in the filter so a renamed and edited
#: file is not dropped. A pure rename has no added lines and reports nothing. The
#: prefixes are fixed because ``added_lines`` strips ``b/`` and user config such as
#: ``diff.mnemonicPrefix`` changes them.
_DIFF_OPTIONS = (
    "-U0",
    "--no-color",
    "--find-renames",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "--diff-filter=AMR",
)


@dataclass(frozen=True)
class Suppression:
    """A suppression comment found in a Python source file."""

    #: Repository-relative path of the file containing the comment.
    path: str

    #: One-based line number of the comment.
    line: int

    #: Directive kind, for example ``"noqa"`` or ``"ty: ignore"``.
    kind: str

    #: Rule codes or names the directive targets; empty for a blanket directive.
    rules: tuple[str, ...]

    #: Inline reason after the `` - `` separator, or an empty string.
    reason: str


def split_codes(raw: str | None) -> tuple[str, ...]:
    """Split a rule list into individual codes.

    Args:
        raw: Raw text of the rule list, or None when the directive has none.

    Returns:
        The non-empty rule codes in order of appearance.
    """
    if not raw:
        return ()
    return tuple(code for code in re.split(r"[,\s]+", raw.strip()) if code)


def _directives(comment: str) -> list[tuple[int, int, str, tuple[str, ...]]]:
    """Find all suppression directives in a comment.

    Args:
        comment: Text of one comment token, including the leading ``#``.

    Returns:
        Tuples of match start, match end, directive kind and rule codes, sorted by
        position.
    """
    found: list[tuple[int, int, str, tuple[str, ...]]] = []
    for kind, pattern in (
        ("noqa", _NOQA),
        ("ty: ignore", _TY_IGNORE),
        ("type: ignore", _TYPE_IGNORE),
    ):
        for match in pattern.finditer(comment):
            codes = split_codes(match.group("codes"))
            if kind == "noqa":
                codes = tuple(code.upper() for code in codes)
            found.append((match.start(), match.end(), kind, codes))
    for match in _PRAGMA.finditer(comment):
        found.append(
            (match.start(), match.end(), "pragma: no cover", (_NO_COVER_RULE,))
        )
    return sorted(found)


def find_suppressions(source: str, path: str) -> list[Suppression]:
    """Find suppression comments in Python source code.

    Only real comments are considered, so directive text inside strings or
    docstrings is ignored.

    Args:
        source: Python source code.
        path: Repository-relative path recorded on each result.

    Returns:
        The suppressions in order of appearance. Source that cannot be tokenized
        yields the suppressions found before the error.
    """
    found: list[Suppression] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type != tokenize.COMMENT:
                continue
            directives = _directives(token.string)
            for index, (_, end, kind, codes) in enumerate(directives):
                limit = (
                    directives[index + 1][0]
                    if index + 1 < len(directives)
                    else len(token.string)
                )
                match = _REASON.match(token.string[end:limit])
                reason = match.group("reason").strip() if match else ""
                found.append(Suppression(path, token.start[0], kind, codes, reason))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        pass
    return found


def added_lines(diff_text: str) -> dict[str, set[int]]:
    """Extract the added line numbers per file from a zero-context diff.

    Args:
        diff_text: Output of ``git diff -U0`` or ``git show -U0``.

    Returns:
        A mapping from repository-relative path to the set of added line numbers
        in the new version of the file. Deleted files are omitted.
    """
    result: dict[str, set[int]] = {}
    current: str | None = None
    in_header = False
    for raw in diff_text.splitlines():
        if raw.startswith("diff --git "):
            in_header = True
            current = None
        elif in_header and raw.startswith("+++ "):
            target = raw[4:].strip()
            current = None if target == "/dev/null" else target.removeprefix("b/")
        elif raw.startswith("@@"):
            in_header = False
            match = _HUNK.match(raw)
            if match is None or current is None:
                continue
            start = int(match.group("start"))
            count = int(match.group("count") or 1)
            if count:
                result.setdefault(current, set()).update(range(start, start + count))
    return result


def run_git(args: Sequence[str], repo: Path | None = None) -> str:
    """Run a git command and return its standard output.

    Args:
        args: Git arguments without the leading ``git``.
        repo: Directory to run in. Defaults to the current directory.

    Returns:
        The captured standard output.
    """
    result = subprocess.run(
        ["git", "-c", "core.quotepath=off", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout


def _rev_exists(rev: str, repo: Path | None) -> bool:
    """Tell whether a revision resolves to an object.

    Args:
        rev: Revision expression such as ``HEAD^``.
        repo: Repository directory.

    Returns:
        True if git can resolve the revision.
    """
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def _empty_tree(repo: Path | None) -> str:
    """Return the object name of the empty tree in the repository's hash format.

    Args:
        repo: Repository directory.

    Returns:
        The empty tree object name.
    """
    return run_git(["hash-object", "-t", "tree", os.devnull], repo).strip()


def _added_suppressions(diff: str, read: Callable[[str], str]) -> list[Suppression]:
    """Find the suppressions that a diff adds to Python files.

    Args:
        diff: A zero-context diff.
        read: Function returning the new content of a file by path.

    Returns:
        Suppression comments located on added lines, sorted by path and line.
    """
    found: list[Suppression] = []
    for path, lines in added_lines(diff).items():
        if not path.endswith(".py"):
            continue
        found.extend(s for s in find_suppressions(read(path), path) if s.line in lines)
    return sorted(found, key=lambda s: (s.path, s.line))


def staged_suppressions(repo: Path | None = None) -> list[Suppression]:
    """Find the suppressions added by the staged changes.

    Args:
        repo: Repository directory. Defaults to the current directory.

    Returns:
        The added suppressions.
    """
    diff = run_git(["diff", "--cached", *_DIFF_OPTIONS], repo)
    return _added_suppressions(diff, lambda path: run_git(["show", f":{path}"], repo))


def amended_suppressions(repo: Path | None = None) -> list[Suppression]:
    """Find the suppressions the index adds relative to the parent of HEAD.

    When a commit is amended or reworded, its message describes the whole commit,
    while the staged diff against HEAD only holds the part that is new. This
    result is the whole commit, so it also covers suppressions that HEAD already
    adds. It is empty when the repository has no commit yet.

    Args:
        repo: Repository directory. Defaults to the current directory.

    Returns:
        The suppressions added by the index compared to ``HEAD^``, or compared to
        the empty tree when HEAD is a root commit.
    """
    if not _rev_exists("HEAD", repo):
        return []
    base = "HEAD^" if _rev_exists("HEAD^", repo) else _empty_tree(repo)
    diff = run_git(["diff", "--cached", *_DIFF_OPTIONS, base], repo)
    return _added_suppressions(diff, lambda path: run_git(["show", f":{path}"], repo))


def commit_suppressions(sha: str, repo: Path | None = None) -> list[Suppression]:
    """Find the suppressions added by one commit.

    Args:
        sha: Commit to inspect.
        repo: Repository directory. Defaults to the current directory.

    Returns:
        The added suppressions.
    """
    diff = run_git(["show", "--format=", *_DIFF_OPTIONS, sha], repo)
    return _added_suppressions(
        diff, lambda path: run_git(["show", f"{sha}:{path}"], repo)
    )


def range_suppressions(
    base: str, head: str, repo: Path | None = None
) -> list[Suppression]:
    """Find the suppressions added between two refs.

    Args:
        base: Base ref; the merge base with ``head`` is used.
        head: Head ref.
        repo: Repository directory. Defaults to the current directory.

    Returns:
        The added suppressions as they exist at ``head``.
    """
    diff = run_git(["diff", *_DIFF_OPTIONS, f"{base}...{head}"], repo)
    return _added_suppressions(
        diff, lambda path: run_git(["show", f"{head}:{path}"], repo)
    )


def print_problems(problems: Sequence[str]) -> int:
    """Print violations to standard error.

    Args:
        problems: Violation messages.

    Returns:
        The process exit code: 1 if there are violations, otherwise 0.
    """
    if not problems:
        return 0
    print("Suppression check failed:", file=sys.stderr)
    for problem in problems:
        print(f"  {problem}", file=sys.stderr)
    return 1
