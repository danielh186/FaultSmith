# Claude Code Project Rules

@../.agents/AGENTS.md

## Code Review Standards

- `/code-review` must read `CONTRIBUTING.rst` and `CODING_STANDARDS.rst` and
  flag changes that violate their rules.

## Code Review Archive

<!-- - When `/code-review` findings arrive in the conversation, archive them with the
  `code-review-archive` skill before acting on them. -->
- Keep the archive's `resolution.md` up to date in the same turn whenever an
  archived finding is fixed, ignored, deferred or found to need no change,
  including the reason for the decision.
<!-- - The reviewer itself (the `/code-review` run and its subagents) never writes
  review files. Archiving happens in the main session after the findings arrive. -->
