# FaultSmith Project Rules

All development in the `faultsmith` project must comply with the following workspace rules:

## Code Style & Formatting (Python)
- Code formatting and linting are strictly enforced by `pre-commit` hooks using `ruff` and `pydoclint`.
- Follow the detailed Python style guide in [.agents/rules/code-style-guide.md](file://.agents/rules/code-style-guide.md).

- Prior to completing any coding task, do the following for all and only the files you operated on:
  - Verify and fix formatting with pre-commit checks: `pre-commit run --files <files>`
