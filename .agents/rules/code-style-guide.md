---
trigger: glob
globs: *.py
---



# FaultSmith Python Style Guide (Manual Rules Reference)

This guide documents the code quality, docstring, and typing rules that **cannot be automatically fixed** by `pre-commit` or `ruff`. You must write your code to conform to these rules directly, as violations will fail linting checks and block commits.


## 1. Type Annotations
All functions and methods must have complete type signatures:

* **Mandatory Type Hints**: Every function parameter and return type must be annotated.
* **Allowed Exemption**: You may use `Any` only when a more specific type is not possible
* **Return Types for `__init__`**: Method `__init__` should be annotated with `-> None`.
* **Type annotation notation**: Do not use `Optional` and `Union` types, instead use | operator
* **Use builtin types**: Do not use `typing.List`, `typing.Dict`, etc. Instead use `list`, `dict`, etc.
* Avoid overwriting linter errors with `# type: ignore`, `# noqa` etc. Only use them if strictly necessary (there are rare occasions where this is the case)

## 2. Docstring Requirements (Enforced by Pydocstyle & Pydoclint / D & DOC)
### Structural Rules
* **Module Docstrings**: Every Python file must start with a module-level docstring summarizing its purpose.
* **Scope**: All public and private classes, methods, properties, and functions must have docstrings. All formatting, grammar, and signature alignment rules apply to them equally.
* **Grammar/Punctuation**: The first line of a docstring must end with a period and should be written in the imperative mood (e.g. *"Create a new instance"* rather than *"Creates a new instance"*).
* **Complexity**: For complex functions, it is recommended to include an ``Examples:`` section, showing the typical usage of the function.
* **RST formatting**: Use reStructuredText (RST) formatting for docstrings, not Markdown. (e.g. double backticks for inline code and `.. code-block:: bash` for multiline codeblocks)
* **References**: Reference other methods, classes, or functions using RST syntax, such as ``:meth:`other_method` ``.
* **Links**: Link to internal pages or external resources using ``:ref:`page_name` `` or ``:link:`URL` ``.

### Signature Alignment (DOC Rules)
* **Match Parameter List**: Every parameter in the function signature must be documented under `Args:`.
* **No Duplicated Types**: Do NOT put types in the docstring `Args:` or `Returns:` sections. Put them only in the Python signature.
* **Match Default Values**: If the function has default values for parameters, they must be documented in the docstring arguments section.
* **Match Return Type**: If the function returns a value (other than `None`), the docstring must have a `Returns:` section detailing the return value.
* **Raises**: If the function raises an exception, the docstring must have a `Raises:` section detailing the exception.

### Class docstrings & Attribute Documentation:
* **Attributes**: Do not list class/instance attributes in the class docstring's ``Attributes:`` section. Instead, declare them as type-annotated variables in the class body (using string literals for forward references if needed) and document them using `#:` doc comments immediately before the variable.
  Example:
  ```python
  class LangerBPS204(Device, EMFI_Injector):
      """Device controller for the Langer BPS 204 high-voltage pulse source."""

      #: The ctypes shared library interface for ``bps204.so``.
      bps204_lib: ctypes.CDLL

      #: The pulse generator interface for this device.
      pulsegen: "BPS204_PulseGenerator"

      def __init__(self) -> None:
         ...

  ```
* **Self**: Class methods should not include `self` in ``Args:`` section.
* **Properties (Grammar)**: Property docstrings should be written as noun phrases describing the state/attribute rather than imperative verbs (e.g., *"The current armed state..."* instead of *"Get the current armed state..."*).
* **Setter Only Properties**: Properties with only a setter should be documented in the class docstring.
* **Readwrite Properties**: Properties with both a getter and setter should only be documented in their getter method (not in the class docstring or in the setter method).
* **Inherited Docstrings**: If an overriding method does not require a specialized docstring and can inherit the parent method's documentation, omit the docstring and decorate the method with `@override` so the docstring gets inherited.


## 3. General Code Style Rules
* **Documentation Synchronization**: When changing code, always make sure to update associated comments and docstrings accordingly.
* **Line Length**: The maximum line length is 88 characters.

## 4. Verification Command

Run pre-commit checks locally on only the files you have operated on before completing your task:
```bash
pre-commit run --files <path/to/modified_file.py>
```
