# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base class representing a generic hardware device.

This module provides the foundation for integrating hardware devices into the
FaultSmith framework. It defines a uniform connection lifecycle, context
manager support, structured logging integration, and explicit hardware error
reporting.

Key Functionality
-----------------
1. **Uniform Lifecycle**: :class:`Device` enforces :meth:`~Device.connect`,
   :meth:`~Device.disconnect`, and :attr:`~Device.is_connected`, and provides
   context manager support (``with device:``).
2. **Explicit Hardware Errors**: Raise :class:`DeviceError` directly when the
   hardware misbehaves (e.g., unexpected response or readback mismatch). Bugs
   and invalid arguments propagate with their original exception types.
3. **Connection Guard**: :func:`~faultsmith.core.guards.requires_connection`
   checks :attr:`~Device.is_connected`, raises
   :class:`~faultsmith.core.errors.NotConnectedError` before attempting I/O on
   a disconnected device, and attributes escaping exceptions to the originating
   component.

Example: Implementing a Custom Device
-------------------------------------
.. code-block:: python

    from typing import override

    from faultsmith.devices.abstract.device_base import (
        Device,
        DeviceError,
        requires_connection,
    )


    class MyCustomDevice(Device):
        \"\"\"Implementation for a custom serial device.\"\"\"

        def __init__(self, port: str) -> None:
            super().__init__(id=port)
            self._port = port
            self._is_open = False

        @override
        def connect(self) -> None:
            self._is_open = True

        @override
        def disconnect(self) -> None:
            self._is_open = False

        @property
        @override
        def is_connected(self) -> bool:
            return self._is_open

        @requires_connection
        def send_command(self, cmd: bytes) -> bytes:
            if not cmd:
                raise ValueError("cmd must not be empty")
            try:
                reply = b"response"  # replace with actual I/O call
            except TimeoutError as err:
                raise DeviceError(self, "no reply from device") from err
            if not reply:
                raise DeviceError(self, "empty reply from device")
            return reply
"""

from __future__ import annotations

__doc_title__ = "Device Base"

from abc import ABC, abstractmethod
from types import TracebackType
from typing import Self

from faultsmith.core import DeviceError, NotConnectedError, requires_connection
from faultsmith.log import SourceLogger, get_logger


class Device(ABC):
    """Abstract base class representing a generic hardware device.

    Subclasses must implement :meth:`connect`, :meth:`disconnect`, and
    :attr:`is_connected`.
    """

    #: Identifier of the device (e.g., serial number or port path), or ``""``.
    _id: str = ""

    #: Custom source label replacing ``ClassName(<id>)``, or ``None``.
    _custom_label: str | None = None

    #: Structured component logger for this device instance.
    _logger: SourceLogger

    def __init__(self, id: str = "", *, label: str | None = None) -> None:
        """Initialize the base :class:`Device` and its structured logger.

        The device's own source label is ``ClassName(<id>)``, or just the class
        name without an ``id`` (``__log_name__`` replaces the class name). A
        custom ``label`` replaces it entirely. Both can be changed later
        through the :attr:`id` and :attr:`label` properties.

        Args:
            id: Optional unique identifier for the device (e.g., serial number,
                USB address, or TTY path). Surrounding whitespace is stripped;
                a blank value means no identifier. Defaults to ``""``.
            label: Optional custom source label, e.g. ``"ChipShouter(left)"``.
                A blank value means not set. Defaults to ``None``.

        Raises:
            ValueError: If ``label`` contains the chain separator ``" > "``.
        """
        self._logger = get_logger(self)
        self._apply_identity(id, label)

    def _apply_identity(self, id: str, label: str | None) -> None:
        """Normalize ``id`` and ``label``, update the logger label, store them.

        The logger label is updated before anything is stored, so a failing
        update (e.g., a ``label`` containing ``" > "``) leaves the device
        unchanged.

        Args:
            id: Device identifier, or blank for no identifier (``""``).
            label: Custom source label, or ``None`` / blank for the default.
        """
        id = id.strip()
        label = (label or "").strip() or None
        self._logger.set_label(instance_id=id, label=label)
        self._id = id
        self._custom_label = label

    @property
    def id(self) -> str:
        """Technical identifier of the device (serial number, port path, or ``""``).

        Used to distinguish instances of the same class in default log labels
        (``ClassName(<id>)``), :class:`DeviceError` messages, and tagged
        exception notes.

        Changing ``id`` updates :attr:`_logger` in place (unless a custom
        :attr:`label` is set), so future log records immediately reflect the new
        value. Surrounding whitespace is stripped; a blank value clears it to ``""``.
        """
        return self._id

    @id.setter
    def id(self, value: str) -> None:
        self._apply_identity(value, self._custom_label)

    @property
    def label(self) -> str:
        """This device's own segment in the logging ownership chain.

        Defaults to ``ClassName(<id>)`` (or ``ClassName`` without an :attr:`id`).
        Used to build :attr:`source` for log records,
        :class:`~faultsmith.log.SourceFilter`, and error attribution.

        Setting a custom label updates the :attr:`_logger` in place
        and child components automatically pick up the new source string prefix.
        ``None`` or a blank value restores the default ``ClassName(<id>)``.

        Raises:
            ValueError: If the assigned label contains the chain separator ``" > "``.
        """
        return self._logger.owner_link.label

    @label.setter
    def label(self, value: str | None) -> None:
        self._apply_identity(self._id, value)

    @property
    def source(self) -> str:
        """Full logging source string of the device (``owner > ... > label``).

        Read directly from :attr:`_logger` (e.g., ``Rig > ChipShouter(left)``).
        This string is emitted by all log formatters, matched by
        :class:`~faultsmith.log.SourceFilter` and used to prefix
        :class:`DeviceError`, :class:`NotConnectedError`, and tagged exception
        notes. Changes to :attr:`id`, :attr:`label`, or any owner's label are
        reflected immediately.
        """
        return self._logger.source

    def __enter__(self) -> Self:
        """Enter a ``with`` context, connecting automatically if disconnected.

        Enables ``with device as dev:`` usage for automatic resource cleanup.
        If the device is already connected, :meth:`connect` is not called
        again.

        Returns:
            The connected device instance.
        """
        if not self.is_connected:
            self.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """Exit a ``with`` context and disconnect cleanly if still connected.

        Runs whether the block completes normally or exits via an exception,
        ensuring hardware is safely disarmed and released. Exceptions raised
        inside the block are never suppressed.

        Args:
            exc_type: Exception type if an exception occurred in the block.
            exc_val: Exception instance if an exception occurred in the block.
            exc_tb: Traceback if an exception occurred in the block.
        """
        if self.is_connected:
            self.disconnect()

    @abstractmethod
    def connect(self) -> None:
        """Connect to the hardware device.

        All connection targets and configuration must be passed to ``__init__``
        so that ``connect()`` stays parameter-free and behaves identically
        whether called directly or via ``with device:``.
        """

    @abstractmethod
    def disconnect(self) -> None:
        """Disconnect cleanly from the hardware device.

        After calling this method, :attr:`is_connected` should be False.
        """

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        """Whether the device currently has an active connection."""


__all__ = [
    "Device",
    "DeviceError",
    "NotConnectedError",
    "requires_connection",
]
