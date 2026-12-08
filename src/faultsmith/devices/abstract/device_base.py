# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base class representing a generic hardware device.

This module provides the foundation for integrating various hardware devices into
the FaultSmith framework. It defines a consistent interface, automated error
handling, and connection management decorators to ensure robustness when communicating
with hardware devices.

Key Functionality
-----------------
1. **Uniform Interface**: The :class:`Device` base class enforces standard methods like
    :meth:`~Device.connect`, :meth:`~Device.disconnect` and :attr:`~Device.is_connected`
    ensuring all hardware plugins share a common lifecycle.
2. **Automated Error Wrapping**: All methods and properties in subclasses (both public
   and private, excluding dunder methods other than ``__init__`` and the
   ``_handle_error`` method itself) are automatically wrapped to catch exceptions and
   wrap them in a :class:`DeviceError`. This guarantees that device-specific errors are
   annotated with the device's name and ID, aiding in multi-device orchestration.
3. **Custom Error Recovery**: Subclasses can implement a :meth:`~Device._handle_error`
   method to define automatic recovery procedures (e.g., reconnecting, power cycling)
   before an error is escalated to the user. These recoveries are entirely transparent
   to the user.
4. **Mixins**: Optional mixins like :class:`Resettable` and :class:`Powerable` allow
   devices to declare additional standardized capabilities.

Related Modules
---------------
* :class:`~faultsmith.devices.abstract.tty_device.TTY_Device`: An extended base class
    that automatically resolves and manages TTY serial ports upon initialization.
* :class:`~faultsmith.drivers.power.usb_power.USB_Power`: A mixin for devices that
    adds USB power switching capabilities.

Automated Error Handling
------------------------
When a class inherits from :class:`Device`, its ``__init_subclass__`` method intercepts
class creation and applies the :func:`handle_device_errors` decorator to all methods
and properties (both public and private, excluding dunder methods other than
``__init__`` and the ``_handle_error`` method itself).

To exempt a specific method from this automated error wrapping, you can decorate it
with :func:`skip_error_handling`. This allows native exceptions to bubble up to the
caller.

If a decorated method raises an exception, the decorator intercepts it:

1. It checks if the device has a custom ``_handle_error`` method.
2. If it does, the error is passed to it. The handler can attempt to recover.
   For complex recovery scenarios requiring retries, the handler can utilize
   the :meth:`~Device._execute_recovery` helper method. This method takes a custom
   recovery function (e.g., to power cycle the device), runs it and then optionally
   re-invokes the original failed method.
3. If recovery is successful (either natively in the handler or via the
   helper method), the execution continues seamlessly, returning the result to the
   original caller.
4. If recovery fails (or if no handler exists), the original exception is wrapped
   in a :class:`DeviceError` and re-raised.

Connection Management
---------------------
The :func:`requires_connection` decorator can be applied to any method or property
that must only be executed when the hardware is actively connected. It verifies the
device's :attr:`~Device.is_connected` property. If the device is disconnected, it
immediately raises a :class:`DeviceError` instead of attempting hardware communication.

Example: Implementing a Custom Device
-------------------------------------
Here is a minimal example demonstrating how to inherit from the :class:`Device` class
and use the provided decorators:

.. code-block:: python

    from typing import Any
    from faultsmith.devices.abstract.device_base import Device, requires_connection

    class MyCustomDevice(Device):
        \"\"\"Implementation for a custom serial device.\"\"\"

        def __init__(self, port: str) -> None:
            super().__init__(name="My Serial Device", id=port)
            self.port = port
            self._is_open = False

        def connect(self) -> None:
            # Code to open the hardware connection
            self._is_open = True

        def disconnect(self) -> None:
            # Code to close the hardware connection
            self._is_open = False

        @property
        def is_connected(self) -> bool:
            return self._is_open

        @requires_connection
        def send_command(self, cmd: bytes) -> bytes:
            # This method will raise a DeviceError if called while disconnected
            return b"response"

        def _handle_error(
            self,
            error: Exception,
            func_name: str | None = None,
            func_args: tuple[Any, ...] = (),
            func_kwargs: dict[str, Any] | None = None,
        ) -> Any:
            # Custom recovery: if we get a specific error, try to reconnect
            if isinstance(error, ConnectionError):
                def recover(attempt: int) -> None:
                    self.disconnect()
                    self.connect()

                return self._execute_recovery(
                    recover, func_name, func_args, func_kwargs
                )

            raise error
"""

from __future__ import annotations

__doc_title__ = "Device Base"

from abc import ABC, abstractmethod
from collections.abc import Callable
from functools import wraps
from typing import Any, TypeVar, cast


class DeviceError(Exception):
    """Exception wrapper for device-related errors.

    This exception is raised by device methods that fail, and it wraps
    the original exception while preserving metadata about the device
    that caused it.

    Example::

        try:
            # any method decorated with @handle_device_errors
            device.some_function()
        except DeviceError as e:
            # Extract device metadata
            device_name = e.device.name
            device_id = e.device.id

            # Extract original exception info
            original_type = type(e.original_exception).__name__
            original_msg = str(e.original_exception)
    """

    def __init__(self, device: Device, original_exception: Exception) -> None:
        """Initialize a DeviceError.

        Args:
            device: The device instance that caused the error.
            original_exception: The original exception that was caught.

        Notes:
            - This allows you to distinguish which device caused an error
                when managing multiple devices.
            - The original exception is preserved as `original_exception` and
                also accessible via standard Exception mechanisms.
        """
        self.device = device
        self.original_exception = original_exception


T = TypeVar("T")  # return type of the decorated function


def handle_device_errors[T](
    func: Callable[..., T], func_name: str | None = None
) -> Callable[..., T]:
    """Catch exceptions from device methods and wrap them in a DeviceError.

    Args:
        func: The method of a device class to wrap.
        func_name: The name of the function that threw the error.
            Defaults to None.

    Returns:
        A wrapper function that behaves like the original, but raises
        `DeviceError(self, original_exception)` if any exception occurs.
    """

    @wraps(func)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> T:
        try:
            return func(self, *args, **kwargs)
        except Exception as e:
            if hasattr(self, "_handle_error"):
                # Prevent infinite recursion if a wrapped method (e.g. connect)
                # fails during recovery
                if getattr(self, "_is_recovering", False):
                    raise DeviceError(self, e) from e

                # A device whose constructor failed is only half-built (no
                # connection, possibly no tty), so recovery cannot work and
                # would mask the real error. Surface the original exception.
                if func_name == "__init__":
                    raise DeviceError(self, e) from e

                try:
                    # If the devices _handle_error function finishes normally,
                    # the decorator considers the error fully resolved.
                    return self._handle_error(e, func_name, args, kwargs)
                except Exception as handler_error:
                    # Otherwise throw exception as DeviceError
                    raise DeviceError(self, handler_error) from handler_error
            else:
                # If device has no custom handler, wrap the error in DeviceError
                raise DeviceError(self, e) from e

    return cast(Callable[..., T], wrapper)


def requires_connection[T](method: Callable[..., T]) -> Callable[..., T]:
    """Enforce that a device is connected before calling the decorated method.

    Checks the `is_connected` attribute of `self`. If the device is not connected,
    raises a `DeviceError` with a descriptive message.

    Args:
        method: The method of a device class to decorate.

    Returns:
        A wrapper function that calls the original method
        if the device is connected, otherwise raises `DeviceError`.
    """

    @wraps(method)
    def wrapper(self: Device, *args: Any, **kwargs: Any) -> T:
        if not getattr(self, "is_connected", False):
            unconnected_exception = RuntimeError(
                f"{getattr(self, '_name', 'Device')} is not connected. Call connect() first."
            )
            raise DeviceError(self, unconnected_exception) from unconnected_exception
        return method(self, *args, **kwargs)

    return cast(Callable[..., T], wrapper)


def skip_error_handling[T](method: Callable[..., T]) -> Callable[..., T]:
    """Exempt a method from automated device error handling.

    This decorator sets an internal flag on the method so that the
    `Device` base class will not wrap it with `handle_device_errors`
    during subclass initialization.

    Args:
        method: The method of a device class to decorate.

    Returns:
        The original method, marked to prevent automated error wrapping.
    """
    method._is_guarded = True  # type: ignore
    return method


class GuardedProperty(property):
    """A property subclass that allows custom attributes like _is_guarded."""

    #: Indicates whether the property is wrapped by handle_device_errors.
    _is_guarded: bool = False


class Device(ABC):
    """Abstract base class representing a generic hardware device.

    This class defines the core interface that all devices must implement.
    Subclasses should implement device-specific behavior for these abstract
    methods.
    """

    #: Optional human-readable name of the device.
    _name: str

    #: Optional identifier for the device, e.g., serial number.
    _id: str | int

    def __init__(self, name: str | None = None, id: str | int = "") -> None:
        """Initialize the base Device.

        Args:
            name: Optional human-readable name of the device.
                Defaults to the class name if not provided.
            id: Optional identifier for the device, e.g., serial number,
                USB address, or network address. Defaults to "".

        Notes:
            Subclasses can extend this constructor to initialize device-specific
            attributes but must call this function (via super() or explicitly)
            to ensure correct initialization.
        """
        # Set name and identifier for device (used in logs and error handling)
        if not name:
            name = self.__class__.__name__
        self._name = name
        self._id = id

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Wrap subclass methods and properties with error handling.

        This method intercepts class creation to ensure that any public-facing
        hardware interaction is guarded by the `handle_device_errors` decorator.
        It skips dunder methods (except __init__) and internal error handlers
        to maintain stability and prevent infinite recursion.

        Args:
            **kwargs: Additional keyword arguments for subclass initialization.
        """
        super().__init_subclass__(**kwargs)

        # We look at every attribute the class has available
        for name in dir(cls):
            # 1. Skip most dunders, but EXPLICITLY include __init__
            if name.startswith("__") and name != "__init__":
                continue

            # 2. Skip internal error-handling/recovery methods to avoid infinite loops
            if name in {"_handle_error", "_execute_recovery"}:
                continue

            attr = getattr(cls, name)

            # Case A: Standard Methods and __init__
            if callable(attr):
                if not hasattr(attr, "_is_guarded"):
                    wrapped_method = handle_device_errors(attr, name)
                    # Monkey patch _is_guarded protocol onto function
                    wrapped_method._is_guarded = True  # type: ignore
                    setattr(cls, name, wrapped_method)

            # Case B: Properties
            elif isinstance(attr, property):
                if not hasattr(attr, "_is_guarded"):
                    new_prop = GuardedProperty(
                        fget=(
                            handle_device_errors(attr.fget, name) if attr.fget else None
                        ),
                        fset=(
                            handle_device_errors(attr.fset, name) if attr.fset else None
                        ),
                        fdel=(
                            handle_device_errors(attr.fdel, name) if attr.fdel else None
                        ),
                        doc=attr.__doc__,
                    )
                    new_prop._is_guarded = True
                    setattr(cls, name, new_prop)

    def _handle_error(
        self,
        error: Exception,
        func_name: str | None = None,
        func_args: tuple[Any, ...] = (),
        func_kwargs: dict[str, Any] | None = None,
    ) -> Any:
        """Handle errors raised by a device's methods.

        This method is the heart of the automated error-handling system. It is
        automatically invoked by the `@handle_device_errors` decorator whenever
        a wrapped method or property raises an exception. It allows subclasses
        to define specific recovery logic, silence non-critical errors, or
        translate raw hardware errors into meaningful context.

        The methods and property setters/getters of all classes that inherit
        from the ``Device`` base class are automatically wrapped by the
        ``handle_device_errors`` decorator.

        This decorator will then call the device's ``handle_error`` method
        (this method), if existent. The decorator interprets the outcome of
        this method to decide the fate of the original function call:

        1. **Suppression (Return Strategy):**
        If this method returns a value (including `None`), the error is
        considered 'Resolved'. The original function call is terminated
        early, and the caller receives whatever value this handler returns.

        2. **Escalation (Raise Strategy):**
        If this method raises an exception (via a bare `raise` or by
        raising a new error type), the decorator catches that exception
        and wraps it in a `DeviceError`. This preserves the traceback
        while adding device-specific metadata.


        Args:
            error: The original exception caught by the decorator.
            func_name: The name of the method or property that
                the error was caught from. Defaults to None.
            func_args: The arguments passed to the method.
                Defaults to ().
            func_kwargs: The keyword arguments passed to
                the method. Defaults to None.

        Returns:
            A fallback value provided to the original caller if the
                error is suppressed.

        Raises:
            Exception: The original error or a new translated error.
                Will be wrapped in a ``DeviceError`` by the decorator.

        Example::

            def _handle_error(self, error, func_name):
                msg = str(error).lower()

                # 1. Recover and return a fallback
                if "timeout" in msg and func_name == "is_connected":
                    return False

                # 2. Translate to a more descriptive error
                if "timeout" in msg:
                    # We use the captured func_name to provide high-level context
                    raise ConnectionError(
                        f"The {self.__class__.__name__} timed out during '{func_name}'."
                        f"Check physical connections and power."
                    ) from error

                # 3. Fallback: Re-raise to ensure the error is reported
                # as a DeviceError instead of being accidentally silenced.
                raise
        """
        # ruff: noqa: DOC502
        raise
        return None

    def _execute_recovery(
        self,
        recovery_func: Callable[[int], None],
        func_name: str | None = None,
        func_args: tuple[Any, ...] = (),
        func_kwargs: dict[str, Any] | None = None,
        max_attempts: int = 3,
    ) -> Any:
        """Execute a recovery routine safely and recall the original method.

        This helper method is designed to be called from within a device's custom
        :meth:`~Device._handle_error` implementation. It encapsulates the boilerplate
        logic for retrying a failed operation multiple times. For each attempt, it
        first executes the provided ``recovery_func`` to attempt to fix the underlying
        hardware issue (e.g., reconnecting or power cycling). If the recovery steps
        succeed, it dynamically re-invokes the original method that caused the error.

        If the original method succeeds on retry, its result is returned and the
        error is considered resolved. If the recovery steps or the retried method
        fail again, the loop continues until ``max_attempts`` is reached, at which
        point a ``RuntimeError`` is raised.

        This automatically sets an ``_is_recovering`` flag during the recovery loop.
        This flag is read by the :func:`handle_device_errors` decorator to act as a
        circuit breaker, preventing infinite recursion if a wrapped method (like
        ``connect()``) fails during the recovery process.

        Args:
            recovery_func: A callable that executes the recovery steps.
                Receives the attempt index (0-based).
            func_name: The original function name to recall after recovery.
                Defaults to None.
            func_args: The positional args for the original function. Defaults to ().
            func_kwargs: The keyword args for the original function. Defaults to None.
            max_attempts: Maximum number retr the recovery loop. Defaults to 3.

        Returns:
            The result of recalling the original function.

        Raises:
            RuntimeError: If all recovery attempts fail.

        Example::

            def _handle_error(
                self,
                error: Exception,
                func_name: str | None = None,
                func_args: tuple[Any, ...] = (),
                func_kwargs: dict[str, Any] | None = None,
            ) -> Any:
                if isinstance(error, ConnectionError):
                    # Define a recovery steps function
                    def recover(attempt: int) -> None:
                        self.disconnect()
                        self.connect()

                    # Run recovery and return the original function call result
                    return self._execute_recovery(
                        recover, func_name, func_args, func_kwargs
                    )

                raise error
        """
        self._is_recovering = True
        try:
            for attempt in range(max_attempts):
                try:
                    recovery_func(attempt)

                    if func_name:
                        attr = getattr(self.__class__, func_name, None)
                        if attr is not None:
                            if isinstance(attr, property):
                                if func_args:
                                    # It's a setter
                                    setattr(self, func_name, func_args[0])
                                    return None
                                else:
                                    # It's a getter
                                    return getattr(self, func_name)
                            elif callable(attr):
                                return getattr(self, func_name)(
                                    *func_args, **(func_kwargs or {})
                                )
                    return None
                except Exception as loop_err:
                    if attempt == max_attempts - 1:
                        raise RuntimeError(
                            f"Recovery with {recovery_func.__name__} failed after {max_attempts} attempts."
                        ) from loop_err
        finally:
            self._is_recovering = False

    @abstractmethod
    def connect(self, *args: Any, **kwargs: Any) -> None:
        """Connect to the device.

        Establish a connection to the hardware, preparing it for operation.
        This may involve opening a serial port, USB interface, or network socket.

        Args:
            *args: Additional positional arguments for connection.
            **kwargs: Additional keyword arguments for connection.
        """
        pass

    @abstractmethod
    def disconnect(self) -> None:
        """Disconnect from the device.

        Cleanly close any open connections or interfaces.
        After calling this, `is_connected` should return False.
        """
        pass

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        """The current connection status of the device.

        Returns:
            True if connected, False otherwise.
        """
        pass


# ---------------------------------------------------------------------------- #
#                               Capability Mixins                              #
# ---------------------------------------------------------------------------- #
# TODO: who actually uses this??
class Resettable(ABC):
    """Mixin for devices that support a hardware or software reset."""

    @abstractmethod
    def reset(self) -> None:
        """Reset the device to a known default state."""
        pass


# TODO: remove, update documentation, reference to USBPower etc.
class Powerable(ABC):
    """Mixin for devices with controllable power states."""

    @abstractmethod
    def power_on(self) -> None:
        """Power the device on."""
        pass

    @abstractmethod
    def power_off(self) -> None:
        """Power the device off."""
        pass

    def power_cycle(self) -> None:
        """Power cycle the device (off then on)."""
        self.power_off()
        self.power_on()
