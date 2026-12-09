# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Check that every suppression names a rule and carries an inline reason.

Usage, from the repository root::

    python -m scripts.suppression_policy.inline [--all] [FILES...]

A suppression must look like ``# noqa: W505 - unbreakable URL``. Blanket
directives (``# noqa``, ``# type: ignore``) and directives without `` - <reason>``
are rejected. Without ``--all`` only the given files are checked, which is how the
pre-commit hook calls it.
"""

import argparse
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

from scripts.suppression_policy.core import (
    Suppression,
    find_suppressions,
    print_problems,
    run_git,
)


def inline_violations(suppressions: Iterable[Suppression]) -> list[str]:
    """Check suppressions for a specific rule and an inline reason.

    Args:
        suppressions: Suppressions to check.

    Returns:
        One message per violation; empty when all suppressions are justified.
    """
    problems: list[str] = []
    for item in suppressions:
        where = f"{item.path}:{item.line}"
        if not item.rules:
            problems.append(f"{where}: '# {item.kind}' must name a specific rule")
        if not item.reason:
            problems.append(
                f"{where}: '# {item.kind}' needs an inline reason: "
                "'<directive> - <reason>'"
            )
    return problems


def _build_parser() -> argparse.ArgumentParser:
    """Build the command line parser.

    Returns:
        The parser for the inline check.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("files", nargs="*", type=Path)
    parser.add_argument("--all", action="store_true", help="check all tracked files")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the inline check.

    Args:
        argv: Command line arguments. Defaults to ``sys.argv[1:]``.

    Returns:
        The process exit code: 0 on success, 1 on violations, 2 on git errors.
    """
    args = _build_parser().parse_args(argv)
    try:
        files: Sequence[Path] = args.files
        if args.all:
            names = run_git(["ls-files", "--", "*.py"]).splitlines()
            files = [Path(name) for name in names]
        found: list[Suppression] = []
        for file in files:
            if file.suffix == ".py" and file.is_file():
                source = file.read_text(encoding="utf-8")
                found.extend(find_suppressions(source, file.as_posix()))
        return print_problems(inline_violations(found))
    except subprocess.CalledProcessError as error:
        print(f"git failed: {error.stderr.strip()}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
