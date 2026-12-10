# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Reusable precondition guards and error-tagging decorators for components.

Both decorators preserve the wrapped callable's signature, hide their wrapper
frame from ``pytest`` tracebacks, and annotate escaping exceptions via
:func:`~faultsmith.core.errors.tag_error` without changing their type.

Choosing a Decorator
--------------------
* :func:`requires_connection`: Use on methods and property accessors that
  perform hardware I/O and require an active connection (``self.is_connected``).
  Raises :class:`~faultsmith.core.errors.NotConnectedError` when disconnected
  and tags any exception raised during execution.
* :func:`tag_errors`: Use on hardware-facing lifecycle methods (such as
  ``connect()`` or ``disconnect()``) that do not require an active connection
  but should still attribute escaping failures to ``self``.
* **No decorator**: Pure in-memory properties and helpers (such as ``id``,
  ``label``, ``source``, ``is_connected``, or static capabilities) do not need
  either decorator.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from .errors import NotConnectedError, tag_error


def tag_errors[**P, T](method: Callable[P, T]) -> Callable[P, T]:
    """Decorate a method to tag escaping exceptions with ``self`` as origin.

    Any :class:`Exception` raised by ``method`` is annotated via
    :func:`~faultsmith.core.errors.tag_error` with ``self`` and re-raised
    unchanged. Use this on hardware-facing or lifecycle methods (such as
    ``connect()`` or ``disconnect()``) that do not require an active
    connection.

    Args:
        method: Device or driver method or property accessor to decorate.

    Returns:
        A wrapper callable preserving ``method``'s signature and metadata.

    Examples:
        .. code-block:: python

            class MyDevice:
                @tag_errors
                def connect(self) -> None: ...
    """

    @wraps(method)
    def _tag_errors_wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        __tracebackhide__ = True
        try:
            return method(*args, **kwargs)
        except Exception as err:
            if args:
                tag_error(err, args[0])
            raise

    return _tag_errors_wrapper


def requires_connection[**P, T](method: Callable[P, T]) -> Callable[P, T]:
    """Decorate a method to require an active connection.

    Checks ``self.is_connected`` before calling ``method`` and raises
    :class:`~faultsmith.core.errors.NotConnectedError` when ``False``. Any
    exception raised by ``method`` is annotated via
    :func:`~faultsmith.core.errors.tag_error` and re-raised unchanged.

    Args:
        method: Device or driver method or property accessor to decorate.

    Returns:
        A wrapper callable preserving ``method``'s signature and metadata.

    Examples:
        .. code-block:: python

            class MyDevice:
                is_connected: bool = False

                @requires_connection
                def send_message(self) -> None: ...
    """

    @wraps(method)
    def _requires_connection_wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        __tracebackhide__ = True
        self: Any = args[0]
        if not self.is_connected:
            raise NotConnectedError(self)
        try:
            return method(*args, **kwargs)
        except Exception as err:
            tag_error(err, self)
            raise

    return _requires_connection_wrapper


__all__ = [
    "requires_connection",
    "tag_errors",
]
