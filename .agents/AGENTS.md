# FaultSmith Project Rules

All development in `faultsmith` must comply with the following workspace rules:

## Code Style, Typing & Documentation (Python)

- Formatting, linting, static typing, docstrings, and spelling are strictly
  enforced via `pre-commit` (`ruff`, `ty`, `pydoclint`, `codespell`, `typos`).
- Follow the canonical Python style guide in [CODING_STANDARDS.rst](../CODING_STANDARDS.rst)
  and repository workflow in [CONTRIBUTING.rst](../CONTRIBUTING.rst).

## Mandatory Verification Before Completing Work

Prior to completing any coding or documentation task:

1. Run `pre-commit` on all modified files:
   `uv run pre-commit run --files <files>`
2. Run project checks (`make lint`, `make test`, and `make docs && make doctests`
   when docstrings or docs changed).
