# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Enforce the policy that linter and type-checker suppressions are justified.

The package has one shared module and three independent entry points. Each entry
point can be removed together with its hook, CI step, and tests without affecting
the others:

``core``
    Shared parsing of suppression comments, diffs, and git access.
``inline``
    Every suppression names a rule and carries an inline reason.
``commit_bullets``
    Every suppression added by a commit is explained in its commit message.
``report``
    Markdown summary of the suppressions added by a pull request.

Run an entry point from the repository root, for example
``python -m scripts.suppression_policy.inline --all``. All modules use only the
standard library so hooks and CI do not need to install the project.
"""
