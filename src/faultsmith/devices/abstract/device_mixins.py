# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Capability mixins for FaultSmith hardware devices.

Mixins in this module define optional hardware capabilities (such as
:class:`Resettable` and :class:`Recoverable`) that concrete
:class:`~faultsmith.devices.abstract.device_base.Device` subclasses can inherit
alongside their primary base class.
"""

from __future__ import annotations

__doc_title__ = "Device Mixins"

from abc import ABC, abstractmethod
from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import wraps
from typing import Any

from faultsmith.core import DeviceError, error_origin, tag_error
from faultsmith.log import SourceLogger

from .device_base import Device


class Resettable(ABC):
    """Mixin for devices that support a hardware or software reset."""

    @abstractmethod
    def reset(self) -> None:
        """Reset the device to a known default state."""


class Recoverable(ABC):
    """Mixin for devices that support transparent recovery on transient faults.

    Inherit from :class:`Recoverable` alongside
    :class:`~faultsmith.devices.abstract.device_base.Device`, implement
    :meth:`_recover`, and decorate repeatable I/O operations with
    :func:`recoverable` (placed **outside**
    :func:`~faultsmith.core.guards.requires_connection`).

    Recovery re-entrancy is tracked per device instance, not per thread, so a
    :class:`Recoverable` device instance must not be used from several threads
    at once.
    """

    #: Exception types that :func:`recoverable` attempts to recover from.
    recoverable_errors: tuple[type[Exception], ...] = (OSError, DeviceError)

    #: Maximum number of ``_recover()`` + retry cycles per :func:`recoverable` call.
    max_recovery_attempts: int = 3

    #: Re-entrancy counter preventing nested or recursive recovery loops.
    _recovery_depth: int = 0

    #: Structured component logger provided by the concrete device or driver.
    _logger: SourceLogger

    def _begin_recovery(self, error: Exception) -> None:
        """Prepare a recovery sequence before its first :meth:`_recover` attempt.

        Called exactly once per failed :func:`recoverable` call, before the
        first of up to :attr:`max_recovery_attempts` :meth:`_recover`
        attempts. Override it to snapshot the pre-fault state: a failed
        :meth:`_recover` attempt may already have changed the tracked state
        (for example by disarming or resetting), so a snapshot taken inside
        :meth:`_recover` would restore that half-recovered state on the next
        attempt instead of the state before the fault. The default does
        nothing.

        Args:
            error: Recoverable exception that started the recovery sequence.
        """
        return None

    @contextmanager
    def _suspend_recovery(self) -> Generator[None]:
        """Turn off automatic recovery for this device inside a ``with`` block.

        Inside the block, errors go straight to the caller instead of starting
        :meth:`_recover` and a retry. Use it where retrying would be pointless
        or harmful.

        Examples:
            .. code-block:: python

                with self._suspend_recovery():
                    self.disconnect()  # a failing disarm() is not retried

        Yields:
            None: Control passes to the ``with`` block.
        """
        self._recovery_depth += 1
        try:
            yield
        finally:
            self._recovery_depth -= 1

    @abstractmethod
    def _recover(self, error: Exception, attempt: int) -> None:
        """Restore the device to its exact pre-fault state after a hardware error.

        Because :func:`recoverable` retries transparently and returns normally
        to the caller, ``_recover`` **must** restore the exact hardware state
        the device was in before the failure (such as voltage, pulse
        parameters, trigger mode, and armed state). Operations whose pre-fault
        state cannot be restored faithfully must not be decorated with
        :func:`recoverable`. Restore the snapshot taken in
        :meth:`_begin_recovery`, not the current tracked state, because an
        earlier failed attempt may have changed it.

        Use ``attempt`` to escalate later attempts, for example to power-cycle
        the device only when an earlier attempt failed.

        Args:
            error: Recoverable exception that triggered recovery.
            attempt: Number of this recovery attempt, counted from 1 up to
                :attr:`max_recovery_attempts`.
        """


def _is_recoverable(target: Recoverable, err: Exception) -> bool:
    """Return whether ``err`` should trigger recovery on ``target``.

    Args:
        target: :class:`Recoverable` instance on which ``err`` occurred.
        err: Exception raised during the operation or recovery attempt.

    Returns:
        ``True`` if ``err`` matches ``target.recoverable_errors`` and does not
        originate from a different :class:`~faultsmith.devices.abstract.Device`.
    """
    if not isinstance(err, target.recoverable_errors):
        return False
    origin = error_origin(err)
    return not (isinstance(origin, Device) and origin is not target)


def _run_with_recovery[T](
    target: Recoverable,
    method: Callable[..., T],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> T:
    """Run ``method`` and retry after ``target._recover()`` on recoverable errors.

    Args:
        target: :class:`Recoverable` instance.
        method: Decorated method or property accessor.
        args: Positional arguments (starting with ``target``).
        kwargs: Keyword arguments for ``method``.

    Returns:
        Return value of ``method`` on the initial call or a successful retry.

    Raises:
        Exception: Re-raises non-recoverable errors immediately (when raised
            during recovery, with the original fault chained as context and
            named in a note), or re-raises the last recoverable error with an
            attached note once all attempts are exhausted.
    """
    try:
        return method(*args, **kwargs)
    except Exception as err:
        if not _is_recoverable(target, err):
            raise
        last_err = err

    method_name = getattr(method, "__name__", repr(method))
    max_attempts = max(0, target.max_recovery_attempts)
    if max_attempts > 0:
        target._begin_recovery(last_err)
    for attempt in range(1, max_attempts + 1):
        target._logger.warning(
            "%s() failed (%s: %s), recovering (attempt %d/%d)",
            method_name,
            type(last_err).__name__,
            last_err,
            attempt,
            max_attempts,
        )
        try:
            target._recover(last_err, attempt)
            result = method(*args, **kwargs)
        except Exception as err:
            if not _is_recoverable(target, err):
                if err.__context__ is None:
                    err.__context__ = last_err
                err.add_note(
                    f"[{target._logger.source}] raised during recovery attempt "
                    f"{attempt}/{max_attempts} in {method_name}() after "
                    f"{type(last_err).__name__}: {last_err}"
                )
                raise
            last_err = err
            target._logger.warning(
                "recovery attempt %d/%d failed (%s: %s)",
                attempt,
                max_attempts,
                type(err).__name__,
                err,
            )
        else:
            target._logger.info(
                "%s() succeeded after %d recovery attempt%s",
                method_name,
                attempt,
                "" if attempt == 1 else "s",
            )
            return result

    tag_error(last_err, target)
    last_err.add_note(
        f"[{target._logger.source}] gave up after "
        f"{max_attempts} recovery attempt{'' if max_attempts == 1 else 's'} "
        f"in {method_name}()"
    )
    raise last_err


def recoverable[**P, T](method: Callable[P, T]) -> Callable[P, T]:
    """Decorate a :class:`Recoverable` method or setter to retry after ``_recover()``.

    The owning class **must** inherit from :class:`Recoverable`; calling a
    ``@recoverable`` method on a class that does not inherit from
    :class:`Recoverable` raises :class:`TypeError`.

    Place ``@recoverable`` **outside**
    :func:`~faultsmith.core.guards.requires_connection` so
    :class:`~faultsmith.core.errors.NotConnectedError` is never treated as a
    recoverable hardware fault. Only exceptions matching
    :attr:`Recoverable.recoverable_errors` (and not originating from another
    :class:`~faultsmith.devices.abstract.device_base.Device`) trigger recovery;
    bugs and ``ValueError`` propagate unchanged.

    Nested ``@recoverable`` calls—and ``@recoverable`` methods called from
    inside :meth:`Recoverable._recover`—execute directly without starting an
    inner retry loop.

    Args:
        method: Method or property accessor on a :class:`Recoverable` class.

    Returns:
        A wrapper preserving ``method``'s signature and metadata.

    Examples:
        .. code-block:: python

            from typing import override

            from faultsmith.devices.abstract import (
                Device,
                Recoverable,
                recoverable,
                requires_connection,
            )


            class MyInjector(Device, Recoverable):
                @recoverable
                @requires_connection
                def arm(self) -> None: ...

                @override
                def _recover(self, error: Exception, attempt: int) -> None:
                    self.connect()
    """

    @wraps(method)
    def _recoverable_wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
        __tracebackhide__ = True
        target: Any = args[0]
        if not isinstance(target, Recoverable):
            raise TypeError(
                f"@recoverable requires {type(target).__name__} to inherit from "
                "Recoverable."
            )
        if target._recovery_depth > 0:
            return method(*args, **kwargs)
        target._recovery_depth += 1
        try:
            return _run_with_recovery(target, method, args, kwargs)
        finally:
            target._recovery_depth -= 1

    return _recoverable_wrapper


__all__ = [
    "Recoverable",
    "Resettable",
    "recoverable",
]
