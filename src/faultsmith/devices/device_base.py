"""Abstract base class representing a generic hardware device.

This class defines the core interface that all devices must implement.
Subclasses should implement device-specific behavior for these abstract
methods.
"""

from abc import ABC, abstractmethod
from functools import wraps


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

    def __init__(self, device, original_exception: Exception):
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


def handle_device_errors(func):
    """Decorator to catch exceptions and wrap them in a DeviceError.

    This ensures that all exceptions raised from device methods carry
    metadata about the device for easier handling, debugging and logging.
    """

    @wraps(func)
    def wrapper(self, *args, **kwargs):
        try:
            return func(self, *args, **kwargs)
        except Exception as e:
            raise DeviceError(self, e) from e

    return wrapper


def requires_connection(method):
    """Decorator to enforce that a device is connected before calling a method.

    If the device is not connected, raise DeviceError with a descriptive message.
    """

    @wraps(method)
    def wrapper(self, *args, **kwargs):
        print(self.is_connected)
        if not getattr(self, "is_connected", False):
            unconnected_exception = RuntimeError(
                f"{self._name} is not connected. Call connect() first."
            )
            raise DeviceError(self, unconnected_exception) from unconnected_exception
        return method(self, *args, **kwargs)

    return wrapper


class Device(ABC):
    """Abstract base class representing a generic hardware device.

    This class defines the core interface that all devices must implement.
    Subclasses should implement device-specific behavior for these abstract
    methods.
    """

    def __init__(self, name: str | None = None, id: str | int = ""):
        """Initialize the base Device.

        Args:
            name (str | None): Optional human-readable name of the device.
                Defaults to the class name if not provided.
            id (str | int): Optional identifier for the device, e.g., serial number,
                USB address, or network address.

        Notes:
            Subclasses can extend this constructor to initialize device-specific
            attributes but must call `super().__init__()` to ensure correct
            initialization.
        """
        super().__init__()
        # Set name and identifier for device (used in logs and error handling)
        if not name:
            name = self.__class__.__name__
        self._name = name
        self._id = id

    @property
    def name(self) -> str:
        """Return the device's human-readable name."""
        return self._name

    @property
    def id(self) -> str | int:
        """Return the device's identifier (string or integer)."""
        return self._id

    @abstractmethod
    def connect(self):
        """Connect to the device.

        Establish a connection to the hardware, preparing it for operation.
        This may involve opening a serial port, USB interface, or network socket.
        """
        pass

    @abstractmethod
    def disconnect(self):
        """Disconnect from the device.

        Cleanly close any open connections or interfaces.
        After calling this, `is_connected` should return False.
        """
        pass

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        """Return True if the device is currently connected."""
        pass

    @abstractmethod
    def reset(self):
        """Reset the device to a known default state."""
        pass

    @handle_device_errors
    def power_on(self):
        """Power the device on.

        Raises:
            NotImplementedError: If not implemented by device.
        """

    @handle_device_errors
    def power_off(self):
        """Power the device off.

        Raises:
            NotImplementedError: If not implemented by device.
        """
        raise NotImplementedError("Power off function is not implemented!")

    @handle_device_errors
    def power_cycle(self):
        """Power cycle the device.

        Raises:
            NotImplementedError: If not implemented by device.
        """
        raise NotImplementedError("Power cycle function is not implemented!")
