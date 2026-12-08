# FaultSmith Project Rules

All development in the `faultsmith` project must comply with the following workspace rules:

## Code Style & Formatting (Python)

- Code formatting, typing, docstrings, and spelling are strictly enforced by `pre-commit` hooks (`ruff`, `ty`, `pydoclint`, `codespell`, `typos`).
- Follow the canonical Python style guide in [STYLE_GUIDE.rst](file://STYLE_GUIDE.rst).

- Prior to completing any coding task, do the following for all and only the files you operated on:
  - Verify and fix formatting with pre-commit checks: `uv run pre-commit run --files <files>`
