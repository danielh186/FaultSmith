.. _style-guide:

=====================
Code Style Guidelines
=====================

This guide defines the Python code style, formatting, typing, and documentation
conventions for ``faultsmith``. It serves as the **single source of truth** for
both human contributors and AI coding agents so that new code passes all linters
and documentation builds on the first pass.

For repository setup, git workflow, and general tooling usage, see
:doc:`contributing` (``CONTRIBUTING.rst``). All automated checks referenced
below are configured in ``pyproject.toml`` and ``.pre-commit-config.yaml``.


Quick Checklist
===============

Before finishing any edit to Python files, verify these points:

* **File header**: Every ``.py`` file starts with the copyright header, a blank
  line, and a module docstring.
* **Python 3.12+ syntax**: Use ``X | Y`` / ``X | None``, built-in generics
  (``list[...]``, ``dict[...]``), and ``from typing import override``.
* **Complete type hints**: Annotate every parameter and return value (including
  ``-> None`` on ``__init__``).
* **Google-style RST docstrings**: Document every module, class, method,
  property, and function (public and private). Never repeat types inside
  ``Args:`` or ``Returns:``.
* **Attribute documentation**: Declare attributes as type-annotated class
  variables with ``#:`` doc comments—not in an ``Attributes:`` section.
* **Line length**: Keep **both code and docstrings** within **88 characters**.
* **No typos or debug leftovers**: ``codespell``, ``typos``, and
  ``debug-statements`` run on every commit.
* **Verify locally**: Run ``uv run pre-commit run --files <modified files>``
  before completing your work.


File Structure & Boilerplate
============================

Copyright Header (``CPY``)
--------------------------

Every Python file must begin with a copyright notice on line 1 (enforced by
Ruff's ``CPY`` rule)::

    # Copyright (c) 2026 Daniel Hahn, All Rights Reserved

Module Docstring (``D100``)
---------------------------

Place a module-level docstring immediately after the copyright header (separated
by one blank line) summarizing the module's purpose.

Sphinx Page Title (``__doc_title__``)
-------------------------------------

Device and driver modules under ``src/faultsmith/devices/`` and
``src/faultsmith/drivers/`` should define ``__doc_title__`` right after the
module docstring. ``docs/conf.py`` reads this constant to generate clean page
headings in the Sphinx documentation::

    __doc_title__ = "ChipSHOUTER"

Import Ordering (``I``)
-----------------------

Imports are sorted by Ruff's ``isort`` rules into three groups separated by
blank lines:

#. Python standard library imports
#. Third-party library imports
#. Local / relative ``faultsmith`` imports

Keep imports sorted alphabetically within each group and remove unused imports
(``F401``).

General File Hygiene
--------------------

``pre-commit`` enforces clean file formatting across the repository:

* UTF-8 encoding with consistent line endings (no mixed CRLF/LF).
* No trailing whitespace and exactly one trailing newline at end of file.
* Valid Python AST, YAML, JSON, and XML files.
* No leftover debug statements (``breakpoint()``, ``pdb.set_trace()``).
* No large binary files added accidentally.


Formatting & Modern Python 3.12+ Syntax
=======================================

Code Formatting (``ruff format``)
---------------------------------

``ruff format`` is the authoritative formatter (configured in
``[tool.ruff.format]``):

* **Line length**: 88 characters maximum (applies to code **and** docstrings).
* **Indentation**: 4 spaces (never tabs).
* **Quotes**: Double quotes (``"``) for strings.
* **Trailing commas**: Magic trailing commas are respected (adding a trailing
  comma forces multi-line expansion).

Modern Syntax (``UP``)
----------------------

``faultsmith`` targets **Python 3.12+**. Ruff's ``pyupgrade`` (``UP``) rules
enforce modern idioms:

* Use union syntax ``int | str`` and ``str | None`` instead of
  ``typing.Union`` and ``typing.Optional``.
* Use built-in collection types (``list[int]``, ``dict[str, Any]``,
  ``tuple[float, float]``, ``set[str]``) instead of ``typing.List``,
  ``typing.Dict``, ``typing.Tuple``, ``typing.Set``.
* Use ``from typing import override`` (PEP 698) on methods that override a
  base-class method.

Common Pitfalls (``B``, ``F``, ``E``, ``W``)
--------------------------------------------

Ruff enables ``E4``, ``E7``, ``E9``, ``W``, ``F``, and ``B`` (flake8-bugbear):

* **No mutable defaults (``B006``)**: Never use ``[]`` or ``{}`` as default
  argument values; default to ``None`` and initialize inside the function.
* **Exception chaining (``B904``)**: Inside an ``except`` block, raise new
  exceptions using ``raise NewError(...) from err`` or ``from None``.
* **No bare ``except:`` (``E722``)**: Always catch a specific exception type
  (at minimum ``Exception``).
* **Unused variables (``F841``)**: Prefix intentionally unused variables with a
  leading underscore (e.g., ``_unused``).


Type Annotations (``ANN`` & ``ty``)
===================================

Type completeness is checked by Ruff (``ANN``) and static type correctness is
checked by ``ty`` across both ``src/`` and ``tests/``.

* **Annotate every signature**: Every function and method parameter (except
  ``self`` and ``cls``) and every return type must have a type annotation.
* **``__init__`` return type**: Always annotate ``__init__`` with ``-> None``.
* **Use of ``Any``**: ``ANN401`` is disabled, so ``Any`` is allowed when a
  narrower type is genuinely impossible (for example, heterogeneous hardware
  state dictionaries or untyped third-party wrappers). Prefer concrete types,
  ``Protocol``, or ``TypedDict`` whenever practical.
* **Forward references**: Quote forward-referenced class names (e.g.,
  ``pulsegen: "BPS204_PulseGenerator"``) when the type is defined later in the
  module.
* **Avoid blind ignores**: Do not silence type errors with ``# type: ignore``
  unless strictly necessary. For untyped third-party libraries where ``ty``
  reports a diagnostic, use a targeted ``# ty: ignore[<rule>]`` comment (see
  :ref:`suppressing-diagnostics`).


Docstrings (``D``, ``DOC``, ``pydoclint``, & Sphinx)
====================================================

Docstrings follow the **Google style** with **reStructuredText (RST)** markup.
They are validated by three tools working together:

* ``ruff`` (``D`` pydocstyle, ``DOC`` pydoclint rules, and ``W505`` doc line
  length),
* ``pydoclint`` (signature/docstring alignment), and
* Sphinx ``napoleon`` + ``autodoc`` (configured with
  ``napoleon_google_docstring = True``, ``autoclass_content = "both"``, and
  ``autodoc_typehints = "signature"``).

Coverage & Scope
----------------

* **Public and private symbols**: All modules, classes, methods, properties,
  and functions—both public and private—must have docstrings.
* **Exception for overrides**: If an overriding method does not require
  specialized documentation, omit its docstring and decorate it with
  ``@override`` so the parent method's docstring is inherited.

Line Length (``W505``)
----------------------

Every line in a docstring must be **at most 88 characters**
(``max-doc-length = 88``). Note that ``ruff format`` does **not** wrap
docstrings automatically, so wrap prose, parameter descriptions, and RST links
manually to stay within 88 characters.

Grammar & Structure (``D``)
---------------------------

* **Summary line**: Start with a concise single-line summary ending with a
  period (``.``). If additional details follow, leave a blank line after the
  summary.
* **Functions and methods**: Write the summary in the **imperative mood**
  (e.g., *"Connect to the device."* rather than *"Connects to the device."*).
* **Properties**: Write the summary as a **noun phrase** describing the
  represented state or value (e.g., *"The current armed state of the device."*
  rather than *"Get the current armed state."*).
* **Examples**: For non-trivial functions or classes, include an ``Examples:``
  section demonstrating typical usage.

reStructuredText (RST) Markup
-----------------------------

Use **RST syntax**, never Markdown, inside docstrings so Sphinx renders them
correctly:

* **Inline code**: Use double backticks (not single backticks).
* **Code blocks**: Use ``.. code-block:: python`` (or ``bash``), not triple
  backticks.
* **Cross-references**: Reference other Python symbols and docs pages with
  Sphinx roles:

  .. code-block:: rst

      Inline code: ``/dev/ttyUSB0``
      Method:      :meth:`reset`
      Class:       :class:`ChipShouter`
      Function:    :func:`find_serial_port`
      Attribute:   :attr:`voltage`
      Module:      :mod:`faultsmith.devices.pico_pulsegen`
      Doc label:   :ref:`style-guide`

Signature Alignment (``DOC`` & ``pydoclint``)
---------------------------------------------

``pydoclint`` and Ruff's ``DOC`` rules strictly check that docstrings match the
Python signature:

* **``Args:`` completeness & order**: Document every parameter in the exact
  same order as the function signature (``check-arg-order = true``). Never
  include ``self`` or ``cls``.
* **No duplicated types**: Put type annotations **only** in the Python
  signature, never in ``Args:`` or ``Returns:``
  (``arg-type-hints-in-docstring = false``).

  * Good: ``voltage: Target pulse voltage in volts.``
  * Bad: ``voltage (int): Target pulse voltage in volts.``

* **Default values**: Whenever a parameter has a default value in the
  signature, state it in the parameter description (e.g.,
  ``Defaults to 160.``).
* **``Returns:``**: Required whenever the return annotation is not ``None``.
  Omit ``Returns:`` for functions returning ``None``. Do not repeat the return
  type inside the section.
* **``Yields:``**: Use ``Yields:`` instead of ``Returns:`` for generator
  functions.
* **``Raises:``**: Document meaningful exceptions raised by the function or
  property (including exceptions raised by a property's setter, documented on
  the getter).

Classes, Attributes, & Properties
---------------------------------

* **Class & ``__init__`` docstrings**: Document what the class represents in
  the class docstring and document constructor parameters in ``__init__``
  (``allow-init-docstring = true`` and ``autoclass_content = "both"``).
* **Attributes via ``#:`` comments**: Do **not** list attributes in an
  ``Attributes:`` section in the class docstring. Instead, declare them as
  type-annotated variables in the class body and document each with a ``#:``
  doc comment immediately above it (including private attributes that are
  declared on the class body).
* **Read/write properties**: Document the property **only** on the
  ``@property`` getter (never on the ``@<name>.setter`` or in the class
  docstring). Place any setter ``Raises:`` entries in the getter's docstring.
* **Setter-only properties**: Document setter-only properties in the class
  docstring.

Complete Example
----------------

The following example illustrates all major conventions together:

.. code-block:: python

    # Copyright (c) 2026 Daniel Hahn, All Rights Reserved

    """Example device controller demonstrating FaultSmith code style."""

    __doc_title__ = "Example Device"

    import logging
    from typing import override

    from .abstract.device_base import Device


    class ExampleDevice(Device):
        """Controller for an example fault-injection hardware device."""

        #: Serial port path for the connected device.
        _port: str

        #: Current target voltage in volts.
        _voltage: int = 160

        def __init__(self, port: str = "/dev/ttyUSB0") -> None:
            """Initialize the device controller.

            Args:
                port: Device path under ``/dev``. Defaults to ``"/dev/ttyUSB0"``.
            """
            super().__init__()
            self._port = port

        @override
        def connect(self) -> None:
            logging.debug("Connecting to %s", self._port)

        @property
        def voltage(self) -> int:
            """Target pulse voltage in volts.

            Raises:
                ValueError: If the requested voltage is outside ``150..500`` V.
            """
            return self._voltage

        @voltage.setter
        def voltage(self, value: int) -> None:
            if not 150 <= value <= 500:
                raise ValueError(f"Voltage {value} out of supported range.")
            self._voltage = value

        def trigger(self, count: int = 1) -> int:
            """Trigger one or more fault-injection pulses.

            Args:
                count: Number of pulses to emit. Defaults to 1.

            Returns:
                The total number of pulses successfully emitted.

            Raises:
                RuntimeError: If the device is not connected.
            """
            if not self.is_connected:
                raise RuntimeError("Device must be connected before triggering.")
            return count


Spelling & Prose (``codespell`` & ``typos``)
============================================

Both ``codespell`` and ``typos`` run as ``pre-commit`` hooks across code,
comments, docstrings, and documentation. Double-check spelling in identifiers,
docstrings, and comments—especially hardware acronyms and technical terms.


.. _suppressing-diagnostics:

Suppressing Diagnostics
=======================

Avoid ``# noqa``, ``# type: ignore``, and ``# ty: ignore`` comments whenever
possible. Use them only when a rule genuinely cannot be satisfied (for example,
an unbreakable URL exceeding 88 characters in a docstring or an untyped
third-party package):

* Always target a **specific** rule code and add a brief reason:

  .. code-block:: python

      """See https://example.com/very/long/hardware/manual/reference."""  # noqa: W505
      raw_handle = vendor_lib.open()  # ty: ignore[unresolved-attribute]

* Never disable linters globally for a whole file unless there is no local
  alternative.


Documentation Synchronization & Verification
============================================

* **Keep docs in sync**: Whenever you change code behavior, public signatures,
  or exceptions, update the corresponding docstrings, inline comments, and
  ``docs/`` pages in the same change.
* **Verify modified files**: Before committing or finishing a task, run
  ``pre-commit`` on the files you modified::

      uv run pre-commit run --files <path/to/file1.py> <path/to/file2.py>

* **Full project checks**: You can also run the full linting, formatting, and
  documentation checks via ``make``::

      make format   # auto-format and apply safe ruff fixes
      make lint     # run ruff check, ty check, and pydoclint
      make docs     # build Sphinx HTML docs to verify RST & cross-references
