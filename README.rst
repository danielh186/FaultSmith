==========
faultsmith
==========

**faultsmith** is a Python 3.12+ toolkit designed to simplify fault-injection
research across hardware and software systems on Linux.

Quick Start
===========

Prerequisites: `uv`_ and GNU ``make`` (optional).

Clone the repository and synchronize the development environment::

    git clone git@github.com:danielh186/FaultSmith.git
    cd FaultSmith
    uv sync --all-groups
    uv run pre-commit install

Common Tasks
============

Use ``make help`` to inspect all shortcuts, or invoke them directly::

    make lint       # ruff check, ruff format --check, ty check, pydoclint
    make test       # unit tests (HIL hardware tests skipped by default)
    make test-cov   # unit tests with branch coverage report
    make test-hil   # hardware-in-the-loop tests for connected devices
    make docs       # build Sphinx HTML docs (warnings treated as errors)
    make doctests   # run Sphinx doctests

Documentation & Contributing
============================

* Contribution workflow and tooling setup: ``CONTRIBUTING.rst``
* Python style, typing, and docstring conventions: ``CODING_STANDARDS.rst``

.. _uv: https://docs.astral.sh/uv/
