# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base class representing a generic hardware device."""

from __future__ import annotations

__doc_title__ = "Device Base"

from abc import ABC, abstractmethod
from functools import wraps
from typing import Any, Callable, TypeVar, cast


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
        """Intializes a DeviceError.

        Args:
            device (Device): The device instance that caused the error.
            original_exception (Exception): The original exception that was caught.

        Notes:
            - This allows you to distinguish which device caused an error
                when managing multiple devices.
            - The original exception is preserved as `original_exception` and
                also accessible via standard Exception mechanisms.
        """
        self.device = device
        self.original_exception = original_exception


T = TypeVar("T")  # return type of the decorated function


def handle_device_errors(
    func: Callable[..., T], func_name: str | None = None
) -> Callable[..., T]:
    """Decorator to catch exceptions from device methods and wrap them in a DeviceError.

    Args:
        func (Callable[..., T]): The method of a device class to wrap.
        func_name (str | None): The name of the function that threw the error.
            Defaults to None.

    Returns:
        Callable[..., T]: A wrapper function that behaves like the original, but raises
        `DeviceError(self, original_exception)` if any exception occurs.
    """

    @wraps(func)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> T:
        try:
            return func(self, *args, **kwargs)
        except Exception as e:
            if hasattr(self, "_handle_error"):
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


def requires_connection(method: Callable[..., T]) -> Callable[..., T]:
    """Enforce that a device is connected before calling the decorated method.

    Checks the `is_connected` attribute of `self`. If the device is not connected,
    raises a `DeviceError` with a descriptive message.

    Args:
        method (Callable[..., T]): The method of a device class to decorate.

    Returns:
        Callable[..., T]: A wrapper function that calls the original method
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


class GuardedProperty(property):
    """A property subclass that allows custom attributes like _is_guarded."""

    _is_guarded = False


class Device(ABC):
    """Abstract base class representing a generic hardware device.

    This class defines the core interface that all devices must implement.
    Subclasses should implement device-specific behavior for these abstract
    methods.
    """

    def __init__(self, name: str | None = None, id: str | int = "") -> None:
        """Initialize the base Device.

        Args:
            name (str | None): Optional human-readable name of the device.
                Defaults to the class name if not provided.
            id (str | int): Optional identifier for the device, e.g., serial number,
                USB address, or network address.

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
        """Wraps subclass methods and properties with error handling.

        This method intercepts class creation to ensure that any public-facing
        hardware interaction is guarded by the `handle_device_errors` decorator.
        It skips dunder methods (except __init__) and internal error handlers
        to maintain stability and prevent infinite recursion.
        """
        super().__init_subclass__(**kwargs)

        # We look at every attribute the class has available
        for name in dir(cls):
            # 1. Skip most dunders, but EXPLICITLY include __init__
            if name.startswith("__") and name != "__init__":
                continue

            # 2. Skip our own internal error handler to avoid infinite loops
            if name == "_handle_error":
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
        """Handler function for errors raised by a device's methods.

        This method is the heart of the automated error-handling system. It is
        automatically invoked by the `@handle_device_errors` decorator whenever
        a wrapped method or property raises an exception. It allows subclasses
        to define specific recovery logic, silence non-critical errors, or
        translate raw hardware errors into meaningful context.

        The methods and property setters/getters of all classes that inherit
        from the ``Device`` base class are automatically wrapped by the
        ``handle_device_errors`` decorator.

        This decorator will then call the device's ``handle_error`` method
        (this method), if existant. The decorator interprets the outcome of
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
            error (Exception): The original exception caught by the decorator.
            func_name (str | None): The name of the method or property that
                the error was caught from. Defaults to None.
            func_args (tuple[Any, ...]): The arguments passed to the method.
                Defaults to an empty tuple.
            func_kwargs (dict[str, Any] | None): The keyword arguments passed to
                the method. Defaults to None.

        Returns:
            Any: A fallback value provided to the original caller if the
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
        """Helper to safely execute a recovery routine and recall the original method.

        This manages the `_is_recovering` circuit breaker to prevent infinite nested
        loops and handles up to `max_attempts` retries.

        Args:
            recovery_func: A callable that executes the recovery steps. Receives the attempt index (0-based).
            func_name: The original function name to recall after recovery.
            func_args: The positional args for the original function.
            func_kwargs: The keyword args for the original function.
            max_attempts: Maximum number of times to try the recovery loop.

        Returns:
            The result of recalling the original function.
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
                    print(f"recovery_loop_err: {loop_err}") # TODO: remove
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
        """True if device connected to device."""
        pass


# ---------------------------------------------------------------------------- #
#                               Capability Mixins                              #
# ---------------------------------------------------------------------------- #
class Resettable(ABC):
    """Mixin for devices that support a hardware or software reset."""

    @abstractmethod
    def reset(self) -> None:
        """Reset the device to a known default state."""
        pass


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

# Also see:
#   - devices/abstract/tty_device.py   (Auto resolves tty on __init__)
#   - drivers/power/usb_power.py       (Device Mixin that adds usb power switching)
