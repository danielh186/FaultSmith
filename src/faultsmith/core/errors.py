# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Shared exceptions and non-wrapping exception attribution for hardware components.

This module sits in :mod:`faultsmith.core` so both devices
(:mod:`faultsmith.devices`) and low-level drivers (:mod:`faultsmith.drivers`)
share exceptions and attribution helpers without coupling drivers to the device
layer.

Exceptions
----------
* :class:`DeviceError`: Raised explicitly by device code when hardware
  misbehaves (e.g., unexpected response, readback mismatch, or chained
  ``from err`` around a low-level failure).
* :class:`SDKError`: Subclass of :class:`DeviceError` raised when a third-party
  vendor SDK raises an unexpected exception, automatically making it
  recoverable and distinguishable from FaultSmith-originated errors.
* :class:`NotConnectedError`: Raised when an operation requiring an active
  connection is called before ``connect()``. Derives from
  :class:`RuntimeError`, not :class:`OSError`.

Exception Attribution
---------------------
Rather than wrapping arbitrary exceptions, :func:`tag_error` annotates escaping
exceptions in place with a ``Source: <source> (<ClassName>)`` traceback note
and a reference to the originating component (queried via
:func:`error_origin`). Original exception types (such as :class:`TimeoutError`
or :class:`ValueError`) propagate unchanged, and nested calls preserve the
innermost origin.
"""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from faultsmith.devices.abstract import device_base

#: Attribute storing the originating component instance on tagged exceptions.
_ORIGIN_ATTR: str = "__faultsmith_origin__"


def _source_of(obj: object) -> str:
    """Return the structured log source of ``obj``, falling back to its class name.

    Args:
        obj: Device, driver, or arbitrary component instance.

    Returns:
        ``obj._logger.source`` when available, otherwise ``type(obj).__name__``.
    """
    logger = getattr(obj, "_logger", None)
    source = getattr(logger, "source", None)
    if isinstance(source, str) and source:
        return source
    return type(obj).__name__


class DeviceError(Exception):
    """Raised explicitly by device code when hardware misbehaves.

    Preserves a reference to the
    :class:`~faultsmith.devices.abstract.device_base.Device` instance that
    raised it and prefixes the formatted message with the device's source
    label.
    """

    #: The device instance on which the error occurred.
    device: device_base.Device

    #: Detail message without the ``[source]`` prefix.
    message: str

    def __init__(self, device: device_base.Device, message: str) -> None:
        """Initialize a :class:`DeviceError`.

        The message starts with the device's source label (or its class name if
        raised before ``Device.__init__`` ran), matching its log records.

        Args:
            device: The device instance that encountered the hardware error.
            message: Human-readable description of what went wrong.
        """
        self.device = device
        self.message = message
        super().__init__(f"[{_source_of(device)}] {message}")


class SDKError(DeviceError):
    """Raised when a third-party vendor SDK raises an unexpected exception.

    Subclasses :class:`DeviceError` so vendor SDK failures are automatically
    covered by :attr:`~faultsmith.devices.abstract.Recoverable.recoverable_errors`
    while remaining clearly distinguishable in logs and tracebacks from
    FaultSmith-originated hardware errors. Always chain the original vendor
    exception via ``raise SDKError(...) from err``.
    """


class NotConnectedError(RuntimeError):
    """Raised when an operation requiring an active connection is called disconnected.

    Derives from :class:`RuntimeError` (not :class:`ConnectionError`, which is
    an :class:`OSError`) because calling a method before ``connect()`` is a
    caller precondition error rather than an I/O fault.
    """

    #: Disconnected device or driver instance on which the call was attempted.
    component: object

    #: Detail message without the ``[source]`` prefix.
    message: str

    def __init__(self, component: object, message: str | None = None) -> None:
        """Initialize a :class:`NotConnectedError`.

        Args:
            component: Disconnected device or driver instance.
            message: Optional detail message. Defaults to
                ``"not connected; call connect() first"``.
        """
        self.component = component
        self.message = message or "not connected; call connect() first"
        super().__init__(f"[{_source_of(component)}] {self.message}")


def tag_error(err: BaseException, component: object) -> None:
    """Attach the originating component and a traceback note to ``err`` once.

    If ``err`` already carries an origin (from an inner component, a
    :class:`NotConnectedError`, or a :class:`DeviceError`), its existing
    attribution is preserved unchanged.

    Args:
        err: Exception instance to annotate in place.
        component: Device or driver instance where the error surfaced.
    """
    if hasattr(err, _ORIGIN_ATTR) or isinstance(err, (NotConnectedError, DeviceError)):
        return
    with suppress(AttributeError, TypeError):
        setattr(err, _ORIGIN_ATTR, component)
    with suppress(AttributeError, TypeError):
        err.add_note(f"Source: {_source_of(component)} ({type(component).__name__})")


def error_origin(err: BaseException) -> object | None:
    """Return the device or driver instance associated with ``err``, if known.

    Args:
        err: Exception instance to inspect.

    Returns:
        The originating component instance, or ``None`` if unattributed.
    """
    if isinstance(err, DeviceError):
        return err.device
    if isinstance(err, NotConnectedError):
        return err.component
    return getattr(err, _ORIGIN_ATTR, None)


__all__ = [
    "DeviceError",
    "NotConnectedError",
    "SDKError",
    "error_origin",
    "tag_error",
]
