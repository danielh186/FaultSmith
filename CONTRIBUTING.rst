============
Contributing
============

Welcome to ``faultsmith`` contributor's guide.

This document focuses on getting any potential contributor familiarized
with the development processes, but `other kinds of contributions`_ are also
appreciated.

If you are new to using git_ or have never collaborated in a project previously,
please have a look at `contribution-guide.org`_. Other resources are also
listed in the excellent `guide created by FreeCodeCamp`_.

Please notice, all users and contributors are expected to be **open,
considerate, reasonable, and respectful**. When in doubt, `Python Software
Foundation's Code of Conduct`_ is a good reference in terms of behavior
guidelines.


Issue Reports
=============

If you experience bugs or general issues with ``faultsmith``, please have a look
on the `issue tracker`_. If you don't see anything useful there, please feel
free to fire an issue report.

.. tip::
   Please don't forget to include the closed issues in your search.
   Sometimes a solution was already reported, and the problem is considered
   **solved**.

New issue reports should include information about your programming environment
(e.g., operating system, Python version) and steps to reproduce the problem.
Please try also to simplify the reproduction steps to a very minimal example
that still illustrates the problem you are facing. By removing other factors,
you help us to identify the root cause of the issue.


Documentation Improvements
==========================

You can help improve ``faultsmith`` docs by making them more readable and coherent, or
by adding missing information and correcting mistakes.

``faultsmith`` documentation uses Sphinx_ as its main documentation compiler.
This means that the docs are kept in the same repository as the project code, and
that any documentation update is done in the same way as a code contribution.
The documentation is written in reStructuredText_, and the API reference is
generated from the Google-style docstrings in the source code.

When working on documentation changes on your local machine, you can
compile them using ``make`` (which invokes |uv|_ and Sphinx_)::

    make docs

and use Python's built-in web server for a preview in your web browser
(``http://localhost:8000``)::

    python3 -m http.server --directory 'docs/_build/html'


Code Contributions
==================

Submit an issue
---------------

Before you work on any non-trivial code contribution it's best to first create
a report in the `issue tracker`_ to start a discussion on the subject.
This often provides additional considerations and avoids unnecessary work.

Prerequisites
-------------

``faultsmith`` targets **Python 3.12+** on Linux and uses |uv|_ to manage the
virtual environment, dependencies, and lockfile (``uv.lock``).

Install |uv|_ if you do not already have it (see the official
`uv installation guide`_)::

    curl -LsSf https://astral.sh/uv/install.sh | sh

GNU ``make`` is also used for convenient task shortcuts in ``Makefile`` (all
commands can alternatively be run directly via ``uv run ...``).

Clone the repository and set up the environment
-----------------------------------------------

#. Create a user account on |the repository service| if you do not already have one.
#. Fork the project repository_: click on the *Fork* button near the top of the
   page. This creates a copy of the code under your account on |the repository service|.
#. Clone this copy to your local disk::

    git clone git@github.com:YourLogin/FaultSmith.git
    cd FaultSmith

#. Sync the virtual environment (``.venv``) with all runtime, development, and
   documentation dependencies::

    uv sync --all-groups

   (or simply ``make sync``). This creates ``.venv`` in the repository root,
   installs ``faultsmith`` in editable mode, and installs the locked versions
   of all runtime, ``dev`` (``pytest``, ``pytest-cov``, ``ruff``, ``ty``,
   ``pre-commit``, ``pydoclint``), and ``docs`` (``sphinx``,
   ``sphinx-rtd-theme``) dependencies defined in ``pyproject.toml`` and
   ``uv.lock``.

#. Install the |pre-commit|_ git hook::

    uv run pre-commit install

   ``faultsmith`` comes with hooks configured to automatically check the code
   being committed. Pull requests that do not pass ``pre-commit`` will be rejected!

Implement your changes
----------------------

#. Create a branch to hold your changes::

    git switch -c my-feature main

   and start making changes. Never work on the main branch!

#. Start your work on this branch. Follow the project's detailed formatting, typing,
   and docstring conventions in :ref:`coding-standards` (``CODING_STANDARDS.rst``).
   Don't forget to add docstrings_ to new functions, modules and classes,
   especially if they are part of public APIs. Docstrings use the
   **Google style** with reStructuredText markup, enforced by ``ruff`` and
   ``pydoclint``. Type annotations are checked by ``ty``.

#. Add yourself to the list of contributors in ``AUTHORS.rst``.

#. When you are done editing, do::

    git add <MODIFIED FILES>
    git commit

   Please make sure to see the validation messages from |pre-commit|_ and fix
   any eventual issues. The hooks are described in :ref:`dev-tools`.

   .. important:: Don't forget to add unit tests and documentation in case your
      contribution adds an additional feature or changes existing behavior.
      Please ensure that the documentation stays clear and accurately reflects
      your changes.

      Moreover, writing a `descriptive commit message`_ is highly recommended.
      In case of doubt, you can check the commit history with::

         git log --graph --decorate --pretty=oneline --abbrev-commit --all

      to look for recurring communication patterns.

#. Please check that your changes don't break any unit tests with::

    make test

.. _dev-tools:

Development tools
-----------------

The following tools make up the development workflow. All of them are
configured in ``pyproject.toml`` (except ``pre-commit`` and ``make``), so no
additional options are needed.

.. list-table::
   :header-rows: 1
   :widths: 18 32 50

   * - Tool
     - Purpose
     - Configuration
   * - ``uv``
     - Virtual environment, dependency & lockfile manager, package builder
     - ``pyproject.toml``, ``uv.lock``
   * - ``ruff check``
     - Linter (also sorts imports and checks docstrings/annotations)
     - ``[tool.ruff]`` in ``pyproject.toml``
   * - ``ruff format``
     - Code formatter
     - ``[tool.ruff.format]`` in ``pyproject.toml``
   * - ``ty``
     - Static type checker
     - ``[tool.ty]`` in ``pyproject.toml``
   * - ``pydoclint``
     - Checks that docstrings (Google style) match function signatures
     - ``[tool.pydoclint]`` in ``pyproject.toml``
   * - ``pytest``
     - Unit tests (pass ``--cov`` or run ``make test-cov`` for coverage)
     - ``[tool.pytest.ini_options]``, ``[tool.coverage.*]`` in ``pyproject.toml``
   * - ``pre-commit``
     - Runs the checks above (plus generic file checks) on each commit
     - ``.pre-commit-config.yaml``
   * - ``make``
     - Task runner shortcuts wrapping ``uv`` commands
     - ``Makefile``

Running the checks on every commit
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Once ``uv run pre-commit install`` has been executed, the hooks run
automatically on staged files on each ``git commit``. To run them manually::

    uv run pre-commit run --all-files       # every hook on every file
    uv run pre-commit run ty --all-files    # a single hook

The available hook ids are ``ruff-check``, ``ruff-format``, ``ty``,
``pydoclint``, ``codespell``, ``typos``, ``suppression-inline``,
``suppression-commit-msg``, and ``forbid-ai-co-author``, besides the generic
ones from ``pre-commit-hooks`` (trailing whitespace, end-of-file fixer,
YAML/JSON checks, ...).

The two ``suppression-*`` hooks require every ``# noqa``, ``# ty: ignore``,
``# type: ignore`` and ``# pragma: no cover`` to carry an inline reason and a
matching ``- [suppression] <rule> in <file>:<line>: <reason>`` bullet in the commit
message (see :ref:`suppressing-diagnostics`). Pull requests additionally get
an automatic comment that lists all added suppressions.

Running the tools individually
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Run these from the root of the repository (``uv run`` automatically uses
``.venv`` without requiring manual activation)::

    uv run ruff check                           # lint (add --fix to auto-fix)
    uv run ruff format                          # format the code
    uv run ruff format --check --diff           # preview formatting changes
    uv run ty check                             # type check src/ and tests/
    uv run pydoclint --config=pyproject.toml src tests
    uv run pytest                               # run unit tests (skips HIL tests)
    uv run pytest --run-hil tests/hil           # run HIL tests for connected hardware
    uv run pytest --cov=faultsmith --cov-report=term-missing
    uv run pytest tests/unit/<path> -k <NAME>
    uv run pytest --pdb                         # drop into pdb on failure

Unit vs. Hardware-in-the-Loop (HIL) tests
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The test suite is split into two layers under ``tests/``:

* ``tests/unit/``: Fast, hardware-free tests that run by default via
  ``uv run pytest`` / ``make test`` and in GitHub Actions CI.
* ``tests/hil/``: Automated tests that talk to physical hardware. Every test
  under ``tests/hil/`` is automatically marked with ``@pytest.mark.hil`` and
  **skipped by default**.

To run HIL tests locally, pass ``--run-hil`` (or run ``make test-hil``). Any
device that is not currently connected or configured is skipped automatically
by its fixture. Local lab settings can be configured via ``FAULTSMITH_HIL_*``
environment variables or by copying ``.hil.toml.example`` to ``.hil.toml``
(gitignored).

``ty`` is configured to look up third-party packages in ``.venv`` via
``[tool.ty.environment]`` in ``pyproject.toml``, and the ``pre-commit`` hook
invokes ``uv run ty check``. If you keep your environment somewhere else, run
``ty check --python <PATH TO VENV>``.

Running tasks through Make
~~~~~~~~~~~~~~~~~~~~~~~~~~

``Makefile`` provides short wrappers around common ``uv`` commands::

    make help           # list all available commands
    make sync           # sync .venv with all dependency groups (dev + docs)
    make test           # run unit tests (skips HIL tests)
    make test-hil       # run HIL tests for connected hardware
    make test-all       # run both unit and HIL tests
    make test-cov       # run unit tests with coverage report
    make test-matrix    # run pytest across Python 3.12, 3.13, 3.14 (isolated)
    make lint           # run ruff check, ruff format --check, ty, and pydoclint
    make format         # format and auto-fix with ruff
    make docs           # build the documentation (docs/_build/html, strict)
    make doctests       # run the doctests of the documentation
    make linkcheck      # check the documentation for broken links
    make build          # build the sdist and wheel into dist/
    make clean          # remove build artifacts

Extra arguments can be forwarded via ``ARGS``, for example::

    make test ARGS="-k <NAME> --pdb"

The default test output is compact (one line per test file plus a summary of
skipped and failed tests). Pass ``ARGS=-v`` to list every test by name::

    make test ARGS=-v

Managing dependencies
~~~~~~~~~~~~~~~~~~~~~

All dependencies are declared in ``pyproject.toml`` and locked in ``uv.lock``:

* Add a runtime dependency: ``uv add <package>``
* Add a dev tool: ``uv add --dev <package>``
* Add a docs dependency: ``uv add --group docs <package>``
* Upgrade locked versions: ``uv lock --upgrade``

Commit both ``pyproject.toml`` and ``uv.lock`` whenever dependencies change.

Submit your contribution
------------------------

#. If everything works fine, push your local branch to |the repository service| with::

    git push -u origin my-feature

#. Go to the web page of your fork and click |contribute button|
   to send your changes for review.

   Find more detailed information in `creating a PR`_. You might also want to open
   the PR as a draft first and mark it as ready for review after the feedback
   from the continuous integration (CI) system or any required fixes.


Troubleshooting
---------------

The following tips can be used when facing problems to build or test the
package:

#. Make sure to fetch all the tags from the upstream repository_.
   The command ``git describe --abbrev=0 --tags`` should return the version you
   are expecting (``setuptools-scm`` derives the package version from git tags).
   If you are trying to run CI scripts in a fork repository, make sure to push
   all the tags.
   You can also clear stale build metadata with ``make clean``.

#. If dependencies appear out of sync after pulling new changes or switching
   branches, re-sync your environment with::

    uv sync --all-groups

#. `Pytest can drop you`_ into an interactive debugger session when a test
   fails. Pass ``--pdb`` (for example ``uv run pytest -k <NAME> --pdb`` or
   ``make test ARGS="-k <NAME> --pdb"``). Because ``--cov`` is not enabled by
   default, IDE breakpoints also work out of the box.

#. ``ty`` reports unresolved imports or missing attributes for a third-party
   package? Make sure the package is installed in ``.venv`` (run
   ``uv sync --all-groups``). If the package ships no type information,
   suppress the individual diagnostic as outlined in
   :ref:`suppressing-diagnostics` (``CODING_STANDARDS.rst``).


Maintainer tasks
================

Releases
--------

If you are part of the group of maintainers and have correct user permissions
on PyPI_, the following steps can be used to release a new version for
``faultsmith``:

#. Make sure all unit tests and linters pass (``make lint && make test``).
#. Tag the current commit on the main branch with a release tag, e.g., ``v1.2.3``.
#. Clean up old artifacts with ``make clean`` to avoid confusion with previous
   builds and Sphinx docs.
#. Run ``make build`` (``uv build``) and check that the files in ``dist/`` have
   the correct version (no ``.dirty`` or git_ hash) according to the git_ tag.
   Also check the sizes of the distributions; if they are unexpectedly large
   (e.g., > 500KB), unwanted clutter may have been accidentally included.
   If something is wrong, delete the local tag (``git tag -d v1.2.3``), fix the
   problem, and start again from step 2.
#. Test uploading to TestPyPI with ``make publish``, then publish to PyPI_
   with::

    make publish PUBLISH_URL=https://upload.pypi.org/legacy/

   and verify the release on PyPI_. PyPI does not accept a second upload of the same
   version, so if the release turns out to be broken, a fix requires a new version.
#. Push the tag to the upstream repository_, e.g., ``git push upstream v1.2.3``.
   Only push once the release is verified, so that a failed release leaves no
   public tag behind.


.. |the repository service| replace:: GitHub
.. |contribute button| replace:: "Create pull request"

.. _repository: https://github.com/danielh186/FaultSmith
.. _issue tracker: https://github.com/danielh186/FaultSmith/issues

.. |pre-commit| replace:: ``pre-commit``
.. |uv| replace:: ``uv``

.. _contribution-guide.org: https://www.contribution-guide.org/
.. _creating a PR: https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/creating-a-pull-request
.. _descriptive commit message: https://chris.beams.io/posts/git-commit
.. _docstrings: https://www.sphinx-doc.org/en/master/usage/extensions/napoleon.html
.. _git: https://git-scm.com
.. _guide created by FreeCodeCamp: https://github.com/FreeCodeCamp/how-to-contribute-to-open-source
.. _other kinds of contributions: https://opensource.guide/how-to-contribute
.. _pre-commit: https://pre-commit.com/
.. _PyPI: https://pypi.org/
.. _Pytest can drop you: https://docs.pytest.org/en/stable/how-to/failures.html#using-python-library-pdb-with-pytest
.. _Python Software Foundation's Code of Conduct: https://www.python.org/psf/conduct/
.. _reStructuredText: https://www.sphinx-doc.org/en/master/
.. _Sphinx: https://www.sphinx-doc.org/
.. _uv: https://docs.astral.sh/uv/
.. _uv installation guide: https://docs.astral.sh/uv/getting-started/installation/
