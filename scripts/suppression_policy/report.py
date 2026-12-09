# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Print a Markdown report of the suppressions a pull request adds.

Usage, from the repository root::

    python -m scripts.suppression_policy.report --base BASE --head HEAD

``--repo-url`` and ``--sha`` turn the locations into links to that commit.

The report is a table of rule, ``file:line`` and inline reason. It starts with a
hidden marker so the pull request workflow can find and update its comment. The
output is empty when the pull request adds no suppressions.
"""

import argparse
import subprocess
import sys
from collections.abc import Iterable, Sequence

from scripts.suppression_policy.core import Suppression, range_suppressions

#: Hidden marker that identifies the sticky pull request comment.
REPORT_MARKER = "<!-- suppression-report -->"


def build_report(
    added: Iterable[Suppression], repo_url: str | None, sha: str | None
) -> str:
    """Build the Markdown report for a pull request comment.

    Args:
        added: Suppressions added by the pull request.
        repo_url: Repository URL used to link locations, or None for plain text.
        sha: Commit hash used in the links, or None for plain text.

    Returns:
        The Markdown comment, or an empty string when nothing was suppressed.
    """
    items = sorted(added, key=lambda s: (s.path, s.line))
    if not items:
        return ""
    rows = []
    for item in items:
        location = f"`{item.path}:{item.line}`"
        if repo_url and sha:
            url = f"{repo_url.rstrip('/')}/blob/{sha}/{item.path}#L{item.line}"
            location = f"[{location}]({url})"
        rules = ", ".join(f"`{rule}`" for rule in item.rules) or "(none)"
        reason = item.reason.replace("|", "\\|") or "(missing)"
        rows.append(f"| {rules} | {location} | {reason} |")
    lines = [
        REPORT_MARKER,
        f"### Suppressed checks in this pull request ({len(items)})",
        "",
        "This pull request adds linter or type-checker suppressions. Each one is "
        "justified inline and in a commit message.",
        "",
        "| Rule | Location | Reason |",
        "| --- | --- | --- |",
        *rows,
    ]
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    """Build the command line parser.

    Returns:
        The parser for the report.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument("--repo-url", default=None)
    parser.add_argument("--sha", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Print the report.

    Args:
        argv: Command line arguments. Defaults to ``sys.argv[1:]``.

    Returns:
        The process exit code: 0 on success, 2 on git errors.
    """
    args = _build_parser().parse_args(argv)
    try:
        added = range_suppressions(args.base, args.head)
    except subprocess.CalledProcessError as error:
        print(f"git failed: {error.stderr.strip()}", file=sys.stderr)
        return 2
    sys.stdout.write(build_report(added, args.repo_url, args.sha))
    return 0


if __name__ == "__main__":
    sys.exit(main())
