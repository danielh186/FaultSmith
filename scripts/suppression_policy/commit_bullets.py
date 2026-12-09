# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Check that commit messages explain the suppressions their commits add.

Usage, from the repository root::

    python -m scripts.suppression_policy.commit_bullets commit-msg MESSAGE_FILE
    python -m scripts.suppression_policy.commit_bullets range BASE..HEAD

Every suppression added by a commit needs one body bullet in that commit's
message::

    - [suppression] W505 in src/faultsmith/api.py:42: unbreakable URL

The ``[suppression]`` tag is what marks a bullet as a policy bullet, so ordinary
bullets such as "- Suppress noisy logs" are left alone.

``commit-msg`` checks a message against the staged diff and is used by the
pre-commit hook. ``range`` checks every commit of a range against its own message
and is used in CI to catch commits made with ``--no-verify``.
"""

import argparse
import re
import subprocess
import sys
import textwrap
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from scripts.suppression_policy.core import (
    Suppression,
    amended_suppressions,
    commit_suppressions,
    print_problems,
    run_git,
    split_codes,
    staged_suppressions,
)

#: Repository-relative path of this module. Commits whose parent does not contain
#: it predate the enforcement and are exempt from the range check.
ENFORCEMENT_MARKER_PATH = "scripts/suppression_policy/commit_bullets.py"

#: Commit message prefixes that are not checked.
#:
#: ``Merge`` is a plain prefix match on purpose, so an ordinary commit whose title
#: starts with "Merge" (for example "Merge duplicate handlers") is exempt as well.
#: This edge case is accepted: such a commit can add a suppression without a
#: bullet. Real merge commits are already skipped by ``rev-list --no-merges``.
_EXEMPT_PREFIXES = ("Merge", "fixup!", "squash!")

#: Line width at which suggested bullets are wrapped.
_WRAP_WIDTH = 72

#: Tag that marks a body bullet as a suppression policy bullet.
_TAG = "[suppression]"

#: Start of any bullet that looks like an attempt to use the tag, including wrong
#: letter case or ``[suppress]``. Such a bullet must match the exact format, so a
#: typo is reported instead of silently skipping the check.
_TAG_ATTEMPT = re.compile(r"- \[suppress", re.IGNORECASE)

_BULLET = re.compile(
    rf"- {re.escape(_TAG)} (?P<rules>[^:]+?) in (?P<path>\S+?):(?P<line>\d+): "
    r"(?P<reason>\S.*)"
)


@dataclass(frozen=True)
class Bullet:
    """A ``[suppression]`` bullet parsed from a commit message body."""

    #: Rule codes or names named by the bullet.
    rules: tuple[str, ...]

    #: Repository-relative path named by the bullet.
    path: str

    #: One-based line number named by the bullet.
    line: int

    #: Justification text of the bullet.
    reason: str


def parse_bullets(message: str) -> tuple[list[Bullet], list[str]]:
    """Parse the ``[suppression]`` bullets of a commit message.

    Indented continuation lines are joined to their bullet, and lines starting
    with ``#`` (git's editor comments) are ignored.

    Args:
        message: Full commit message.

    Returns:
        The well-formed bullets and the text of malformed ``[suppression]`` bullets.
    """
    logical: list[str] = []
    current: str | None = None
    for line in message.splitlines():
        if line.startswith("#"):
            continue
        if line.startswith("- "):
            if current is not None:
                logical.append(current)
            current = line.rstrip()
        elif current is not None and line[:1] in (" ", "\t") and line.strip():
            current += " " + line.strip()
        else:
            if current is not None:
                logical.append(current)
            current = None
    if current is not None:
        logical.append(current)

    bullets: list[Bullet] = []
    malformed: list[str] = []
    for text in logical:
        if _TAG_ATTEMPT.match(text) is None:
            continue
        match = _BULLET.fullmatch(text)
        if match is None:
            malformed.append(text)
            continue
        bullets.append(
            Bullet(
                split_codes(match.group("rules")),
                match.group("path"),
                int(match.group("line")),
                match.group("reason").strip(),
            )
        )
    return bullets, malformed


def suggest_bullet(item: Suppression, rules: Sequence[str]) -> str:
    """Build the commit message bullet for a suppression.

    Args:
        item: The suppression to describe.
        rules: The rules to name in the bullet.

    Returns:
        The bullet, wrapped to the commit message width.
    """
    text = (
        f"- {_TAG} {', '.join(rules)} in {item.path}:{item.line}: "
        f"{item.reason or '<reason>'}"
    )
    return textwrap.fill(
        text,
        width=_WRAP_WIDTH,
        subsequent_indent="  ",
        break_long_words=False,
        break_on_hyphens=False,
    )


def is_exempt_message(message: str) -> bool:
    """Tell whether a commit message is exempt from the bullet check.

    Args:
        message: Full commit message.

    Returns:
        True for merge, fixup and squash commits.
    """
    stripped = message.lstrip()
    return stripped.startswith(_EXEMPT_PREFIXES)


def check_commit(
    message: str,
    added: Iterable[Suppression],
    retained: Iterable[Suppression] = (),
) -> list[str]:
    """Check a commit message against the suppressions its diff adds.

    Args:
        message: Full commit message.
        added: Suppressions added by the commit. Each needs a bullet.
        retained: Further suppressions the commit may legitimately describe, such
            as those of the commit being amended. Bullets for them are not
            reported as stale, but they need no bullet.

    Returns:
        One message per violation; empty when message and diff agree.
    """
    bullets, malformed = parse_bullets(message)
    problems = [f"malformed '{_TAG}' bullet: {text}" for text in malformed]

    documented = {
        (rule, bullet.path, bullet.line) for bullet in bullets for rule in bullet.rules
    }
    expected: set[tuple[str, str, int]] = {
        (rule, item.path, item.line) for item in retained for rule in item.rules
    }
    for item in added:
        expected.update((rule, item.path, item.line) for rule in item.rules)
        missing = [r for r in item.rules if (r, item.path, item.line) not in documented]
        if missing:
            bullet = textwrap.indent(suggest_bullet(item, missing), "    ")
            problems.append(
                f"{item.path}:{item.line}: commit message lacks a bullet for "
                f"{', '.join(missing)}. Add:\n{bullet}"
            )
    for rule, path, line in sorted(documented - expected):
        problems.append(
            f"commit message bullet for {rule} in {path}:{line} has no matching "
            "suppression in the diff"
        )
    return problems


def _enforcement_started(sha: str, repo: Path | None) -> bool:
    """Tell whether the parent of a commit already contains this module.

    Args:
        sha: Commit to inspect.
        repo: Repository directory.

    Returns:
        True if the commit was made while the checker existed.
    """
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^:{ENFORCEMENT_MARKER_PATH}"],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def check_range(spec: str, repo: Path | None = None) -> list[str]:
    """Check every non-merge commit of a range against its own message.

    Args:
        spec: Revision range such as ``origin/main..HEAD``.
        repo: Repository directory. Defaults to the current directory.

    Returns:
        One message per violation, prefixed with the short commit hash.
    """
    problems: list[str] = []
    for sha in run_git(["rev-list", "--no-merges", "--reverse", spec], repo).split():
        if not _enforcement_started(sha, repo):
            continue
        message = run_git(["log", "-1", "--format=%B", sha], repo)
        if is_exempt_message(message):
            continue
        problems.extend(
            f"{sha[:12]}: {problem}"
            for problem in check_commit(message, commit_suppressions(sha, repo))
        )
    return problems


def _build_parser() -> argparse.ArgumentParser:
    """Build the command line parser.

    Returns:
        The parser with one sub-command per mode.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    modes = parser.add_subparsers(dest="mode", required=True)

    commit_msg = modes.add_parser("commit-msg", help="check a commit message")
    commit_msg.add_argument("message_file", type=Path)

    commit_range = modes.add_parser("range", help="check a range of commits")
    commit_range.add_argument("spec", help="revision range, e.g. origin/main..HEAD")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the commit message check.

    Args:
        argv: Command line arguments. Defaults to ``sys.argv[1:]``.

    Returns:
        The process exit code: 0 on success, 1 on violations, 2 on git errors.
    """
    args = _build_parser().parse_args(argv)
    try:
        if args.mode == "commit-msg":
            message = args.message_file.read_text(encoding="utf-8")
            if is_exempt_message(message):
                return 0
            # On amend and reword the index equals HEAD or differs from it only
            # partly, while the message describes the whole commit. Git does not
            # tell the commit-msg hook about that, so bullets for suppressions
            # that HEAD already adds are never reported as stale.
            problems = check_commit(
                message, staged_suppressions(), amended_suppressions()
            )
            return print_problems(problems)
        return print_problems(check_range(args.spec))
    except subprocess.CalledProcessError as error:
        print(f"git failed: {error.stderr.strip()}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
