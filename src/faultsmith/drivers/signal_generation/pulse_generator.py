# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base class and mixins for pulse generator hardware drivers.

This module provides a unified, capability-based interface for controlling various
pulse generating hardware. Since different devices support different levels of hardware
adjustability, the driver interface uses a capability-based discovery system combined
with mixin classes.

Capabilities Discovery
----------------------
Every pulse generator driver exposes its capabilities through a read-only property
:attr:`_capabilities`, returning a :class:`PulseGeneratorCapabilities` instance. This
object details parameter limits (e.g., maximum pulse counts, widths, delays).

Interface Architecture & Mixins
-------------------------------
To standardise access across different hardware features, the driver uses a split
property/mixin model:

1. **Getter Properties**: The base :class:`PulseGenerator` class defines abstract
        read-only getter properties for all attributes (:attr:`pulse_width`,
        :attr:`num_pulses`, :attr:`pulse_distance`, :attr:`trigger_delay`,
        :attr:`trigger_mode`). This ensures that any hardware driver can always be
        queried for its current state, even if the value is fixed by the hardware.
2. **Setter Mixins**: For attributes that are runtime-mutable, drivers must inherit from
        the corresponding mixin class:
   * :class:`MutablePulseWidthMixin` - Adds support for setting the :attr:`pulse_width`.
   * :class:`MultiplePulsesMixin` - Adds support for setting :attr:`num_pulses` and
        :attr:`pulse_distance`.
   * :class:`TriggerDelayMixin` - Adds support for setting :attr:`trigger_delay`.
   * :class:`TriggerModeMixin` - Adds support for setting :attr:`trigger_mode`.

   These mixins implement the property setters, perform safety/boundary checks against
   the device's capabilities, and delegate actual hardware access to private abstract
   methods (e.g., :meth:`_set_pulse_width`).

Implementing a Custom Pulse Generator Driver
---------------------------------------------
1. Inherit from :class:`PulseGenerator` and the relevant mixin classes.
    **Note:** The mixin classes must be specified *before* :class:`PulseGenerator` in
    the inheritance list (e.g., ``class MyDevice(TriggerDelayMixin, PulseGenerator)``)
    so that the mixins' setter properties correctly override the base class's read-only
    properties in Python's Method Resolution Order (MRO).
2. Override the abstract properties and methods:
   * Implement :meth:`arm`, :meth:`disarm`, and :meth:`is_armed`.
   * Implement the :attr:`_capabilities` property.
   * Implement the getter properties for fixed parameters
        (e.g., :attr:`pulse_width` returning a constant).
   * Implement the private hardware getters and setters required by the inherited mixins
        (e.g., :meth:`_get_trigger_delay` and :meth:`_set_trigger_delay`).

Example Implementation:

.. code-block:: python

    from faultsmith.drivers.signal_generation.pulse_generator import (
        PulseGenerator,
        PulseGeneratorCapabilities,
        TriggerDelayMixin,
        TriggerModeMixin,
    )
    from faultsmith.drivers.signal_generation.trigger_modes import (
        Continuous,
        EdgeTrigger,
        TriggerMode,
    )

    class CustomPulseGenerator(TriggerDelayMixin, TriggerModeMixin, PulseGenerator):
        \"\"\"Custom pulse generator with mutable trigger delay and trigger mode.\"\"\"

        def __init__(self) -> None:
            super().__init__()
            self._current_delay = 0.0
            self._current_mode: TriggerMode = EdgeTrigger(slope="rising")

        def arm(self) -> None:
            # Send hardware commands to arm
            pass

        def disarm(self) -> None:
            # Send hardware commands to disarm
            pass

        @property
        def is_armed(self) -> bool:
            return False

        @property
        def _capabilities(self) -> PulseGeneratorCapabilities:
            return PulseGeneratorCapabilities(
                min_pulse_width=10.0,
                max_pulse_width=10.0,
                min_trigger_delay=0.0,
                max_trigger_delay=1000.0,
                trigger_delay_resolution=1.0,
                supported_trigger_modes=[
                    # Validate only type
                    RisingEdgeTrigger,
                    # Validate instance (type and field values)
                    EdgeTrigger(slope="rising"),
                    # Validate field value with callable lambda
                    Continuous(frequency=lambda f: 0.1 <= f <= 500.0)
                ],
            )

        @property
        def pulse_width(self) -> float:
            # Fixed pulse width
            return 10.0

        @property
        def num_pulses(self) -> int:
            return 1

        @property
        def pulse_distance(self) -> float:
            return 0.0

        def _get_trigger_delay(self) -> float:
            return self._current_delay

        def _set_trigger_delay(self, value: float) -> None:
            self._current_delay = value

        def _get_trigger_mode(self) -> TriggerMode:
            return self._current_mode

        def _set_trigger_mode(self, value: TriggerMode) -> None:
            # TriggerModeMixin automatically checks capability constraints.
            self._current_mode = value

"""
# TODO: in example implementations also link to BPS204 and CWHusky

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import override

from .trigger_modes import (
    TriggerMode,
)


@dataclass
class PulseGeneratorCapabilities:
    """Represent the hardware capabilities and physical limits of a pulse generator."""

    #: Minimum supported pulse width in nanoseconds.
    min_pulse_width: float = 0.0

    #: Maximum supported pulse width in nanoseconds.
    max_pulse_width: float = 0.0

    #: Resolution step size of the pulse width in nanoseconds.
    pulse_width_resolution: float = 0.0

    #: True if the device allows setting different widths for individual pulses.
    supports_individual_pulse_widths: bool = False

    #: Maximum number of pulses that can be generated per trigger event.
    max_num_pulses: int = 1

    #: Minimum supported distance between pulses in nanoseconds.
    min_pulse_distance: float = 0.0

    #: Maximum supported distance between pulses in nanoseconds.
    max_pulse_distance: float = 0.0

    #: True if the device allows setting different distances between individual pulses.
    supports_individual_pulse_distances: bool = False

    #: Minimum supported trigger delay in nanoseconds.
    min_trigger_delay: float = 0.0

    #: Maximum supported trigger delay in nanoseconds.
    max_trigger_delay: float = 0.0

    #: Resolution step size of the trigger delay in nanoseconds.
    trigger_delay_resolution: float = 0.0

    #: List of supported trigger modes or classes.
    supported_trigger_modes: list[type[TriggerMode] | TriggerMode] = field(
        default_factory=list
    )


class PulseGenerator(ABC):
    """Abstract base class representing a generic pulse generator hardware driver.

    This class defines the unified interface that all pulse generator drivers must
    implement. Concrete drivers should subclass :class:`PulseGenerator`, define their
    hardware limits and features by implementing the :attr:`_capabilities` property, and
    optionally inherit from specific mixin classes to support setting parameter values
    dynamically at runtime.
    """

    @abstractmethod
    def arm(self) -> None:
        """Prepare the generator to fire on the next trigger event."""
        pass

    @abstractmethod
    def disarm(self) -> None:
        """Disable the generation and put the hardware in a safe state."""
        pass

    @property
    @abstractmethod
    def is_armed(self) -> bool:
        """True if trigger is armed."""
        pass

    @property
    @abstractmethod
    def _capabilities(self) -> PulseGeneratorCapabilities:
        """Subclasses must return their specific hardware capabilities."""
        pass

    # ---------------------------------------------------------------------------- #
    #                 Default abstract read-only getter properties                 #
    # ---------------------------------------------------------------------------- #
    @property
    @abstractmethod
    def pulse_width(self) -> float | list[float]:
        """Width(s) of the generated pulse(s) in nanoseconds.

        Returns:
            float | list[float]: The pulse width. If the device supports
            individual pulse widths, a list of widths for each pulse.
        """
        pass

    @property
    @abstractmethod
    def num_pulses(self) -> int:
        """Number of pulses per trigger event.

        Returns:
            int: The number of pulses.
        """
        pass

    @property
    @abstractmethod
    def pulse_distance(self) -> float | list[float]:
        """Distance(s) between pulses when multiple pulses are generated.

        Returns:
            float | list[float]: The pulse distance. If the device supports
            individual pulse distances, a list of distances for each pulse.
        """
        pass

    @property
    @abstractmethod
    def trigger_delay(self) -> float:
        """Trigger delay in nanoseconds.

        Returns:
            float: Delay between trigger input and the first pulse.
        """
        pass

    @property
    @abstractmethod
    def trigger_mode(self) -> TriggerMode:
        """Trigger mode (out of :_capabilities.supported_trigger_modes).

        Returns:
            TriggerMode: The active trigger mode.
        """
        pass


class MutablePulseWidthMixin(PulseGenerator):
    """Mixin for pulse generators that support configuring the pulse width.

    Inherit from this mixin (before :class:`PulseGenerator` in the inheritance list)
    if the hardware allows setting the pulse width at runtime. Subclasses must implement
    the private abstract methods :meth:`_get_pulse_width` and :meth:`_set_pulse_width`
    to perform the actual hardware configuration.
    """

    @property
    @override
    def pulse_width(self) -> float | list[float]:
        return self._get_pulse_width()

    @pulse_width.setter
    def pulse_width(self, value: float | list[float]) -> None:
        def _check_pulse_width_bounds(val: float) -> None:
            if (
                val < self._capabilities.min_pulse_width
                or val > self._capabilities.max_pulse_width
            ):
                raise ValueError(
                    f"Pulse width {val} is out of bounds [{self._capabilities.min_pulse_width}, {self._capabilities.max_pulse_width}]."
                )

        if isinstance(value, list):
            if not self._capabilities.supports_individual_pulse_widths:
                raise ValueError(
                    "Device does not support setting individual pulse widths."
                )

        if isinstance(value, list):
            for v in value:
                _check_pulse_width_bounds(v)
        else:
            _check_pulse_width_bounds(value)

        self._set_pulse_width(value)

    @abstractmethod
    def _get_pulse_width(self) -> float | list[float]:
        pass

    @abstractmethod
    def _set_pulse_width(self, value: float | list[float]) -> None:
        pass


class MultiplePulsesMixin(PulseGenerator):
    """Mixin for pulse generators that support multiple pulses per trigger event.

    Inherit from this mixin (before :class:`PulseGenerator` in the inheritance list)
    if the hardware allows generating a sequence of multiple pulses and configuring
    the delay between them. Subclasses must implement the private abstract methods
    :meth:`_get_num_pulses`, :meth:`_set_num_pulses`, :meth:`_get_pulse_distance`,
    and :meth:`_set_pulse_distance` to interface with the hardware.
    """

    @property
    @override
    def num_pulses(self) -> int:
        return self._get_num_pulses()

    @num_pulses.setter
    def num_pulses(self, value: int) -> None:
        if value < 1 or value > self._capabilities.max_num_pulses:
            raise ValueError(
                f"Number of pulses {value} is out of bounds [1, {self._capabilities.max_num_pulses}]."
            )
        self._set_num_pulses(value)

    @property
    @override
    def pulse_distance(self) -> float | list[float]:
        return self._get_pulse_distance()

    @pulse_distance.setter
    def pulse_distance(self, value: float | list[float]) -> None:
        def _check_pulse_distance_bounds(val: float) -> None:
            if (
                val < self._capabilities.min_pulse_distance
                or val > self._capabilities.max_pulse_distance
            ):
                raise ValueError(
                    f"Pulse distance {val} is out of bounds [{self._capabilities.min_pulse_distance}, {self._capabilities.max_pulse_distance}]."
                )

        if isinstance(value, list):
            if not self._capabilities.supports_individual_pulse_distances:
                raise ValueError(
                    "Device does not support setting individual pulse distances."
                )
            for v in value:
                _check_pulse_distance_bounds(v)
        else:
            _check_pulse_distance_bounds(value)

        self._set_pulse_distance(value)

    @abstractmethod
    def _get_num_pulses(self) -> int:
        pass

    @abstractmethod
    def _set_num_pulses(self, value: int) -> None:
        pass

    @abstractmethod
    def _get_pulse_distance(self) -> float | list[float]:
        pass

    @abstractmethod
    def _set_pulse_distance(self, value: float | list[float]) -> None:
        pass


class TriggerDelayMixin(PulseGenerator):
    """Mixin for pulse generators that support trigger delays.

    Inherit from this mixin (before :class:`PulseGenerator` in the inheritance list)
    if the hardware allows configuring a delay between the trigger input and the
    rising edge of the first generated pulse. Subclasses must implement the private
    abstract methods :meth:`_get_trigger_delay` and :meth:`_set_trigger_delay` to
    interface with the hardware.
    """

    @property
    @override
    def trigger_delay(self) -> float:
        return self._get_trigger_delay()

    @trigger_delay.setter
    def trigger_delay(self, value: float) -> None:
        if (
            value < self._capabilities.min_trigger_delay
            or value > self._capabilities.max_trigger_delay
        ):
            raise ValueError(
                f"Trigger delay {value} is out of bounds [{self._capabilities.min_trigger_delay}, {self._capabilities.max_trigger_delay}]."
            )

        self._set_trigger_delay(value)

    @abstractmethod
    def _get_trigger_delay(self) -> float:
        pass

    @abstractmethod
    def _set_trigger_delay(self, value: float) -> None:
        pass


class TriggerModeMixin(PulseGenerator):
    """Mixin for pulse generators that support different trigger modes.

    Inherit from this mixin (before :class:`PulseGenerator` in the inheritance list)
    if the hardware supports different trigger configurations (e.g., continuous,
    external edge trigger, double trigger modes). Subclasses must implement the
    private abstract methods :meth:`_get_trigger_mode` and :meth:`_set_trigger_mode` to
    interface with the hardware.
    """

    @property
    @override
    def trigger_mode(self) -> TriggerMode:
        tm = self._get_trigger_mode()

        # Attach callback so updates to the trigger mode object are reflected
        if tm:
            tm._on_change = self._trigger_mode_changed
        return tm

    @trigger_mode.setter
    def trigger_mode(self, value: TriggerMode) -> None:
        # Allow passing the class itself and auto-instantiate if possible using defaults
        if isinstance(value, type):
            try:
                value = value()
            except TypeError as err:
                raise TypeError(
                    "PulseGenerator.trigger_mode requires a TriggerMode INSTANCE",
                    f"(e.g., {value.__name__}(...)), not the class itself.",
                ) from err

        self._validate_trigger_mode(value)

        # Attach callback to allow live updates (pulsegen.trigger_mode.frequency = 200)
        value._on_change = self._trigger_mode_changed

        self._set_trigger_mode(value)

    def _trigger_mode_changed(self, updated_tm: TriggerMode) -> None:
        """Handle dynamic changes to the trigger mode's fields.

        Args:
            updated_tm: The updated trigger mode instance.
        """
        self._validate_trigger_mode(updated_tm)
        self._set_trigger_mode(updated_tm)

    def _validate_trigger_mode(self, value: TriggerMode) -> None:
        """Validate if the trigger mode and its parameters are supported.

        The validation compares the given trigger mode against the templates listed
        in the device's :attr:`_capabilities.supported_trigger_modes`.

        Templates support:

        1. **Class-level matching**: If a class type is provided (e.g. ``Continuous``),
           any instance of that class is allowed.
        2. **Exact value matching**: If a template instance is provided (e.g.
           ``EdgeTrigger(slope="rising")``), any instance must have the exact same
           field values.
        3. **Callable validator matching**: If a field in the template instance is
           a callable (e.g. a function or lambda), it is executed with the corresponding
           value from the input instance
           (e.g. ``Continuous(frequency=lambda f: f <= 500.0)``).
           The value is valid if the callable returns ``True``.

        .. note::
           Private attributes (starting with an underscore, such as ``_on_change``)
           are completely ignored during matching and validation.

        Examples:
            .. code-block:: python

                # Allow any Continuous mode instance
                supported_trigger_modes = [Continuous]

                # Allow only rising slope EdgeTriggers
                supported_trigger_modes = [EdgeTrigger(slope="rising")]

                # Allow Continuous mode with frequency under 500 Hz
                supported_trigger_modes = [Continuous(frequency=lambda f: f <= 500.0)]

        Args:
            value: The trigger mode instance to validate.

        Raises:
            ValueError: If the trigger mode or its parameters are not supported.
        """
        supported_types = self._capabilities.supported_trigger_modes
        is_supported = False
        for mode in supported_types:
            # Case 1: Capability lists the class itself (all params allowed)
            if isinstance(mode, type):
                if isinstance(value, mode):
                    is_supported = True
                    break
            # Case 2: Capability lists a template instance (validate field-by-field)
            elif isinstance(mode, TriggerMode):
                if type(value) is type(mode):
                    from dataclasses import fields

                    is_match = True
                    for f in fields(mode):
                        # Skip private fields (e.g. callback handlers)
                        if f.name.startswith("_"):
                            continue
                        val = getattr(value, f.name)
                        template_val = getattr(mode, f.name)
                        # Execute validator function if the template field is callable
                        if callable(template_val):
                            try:
                                if not template_val(val):
                                    is_match = False
                                    break
                            except Exception:
                                is_match = False
                                break
                        # Otherwise perform exact value equality check
                        elif val != template_val:
                            is_match = False
                            break
                    if is_match:
                        is_supported = True
                        break

        # If trigger mode is invalid, build a detailed error message
        if not is_supported:
            supported_names = []
            for m in supported_types:
                if isinstance(m, type):
                    supported_names.append(m.__name__)
                else:
                    from dataclasses import fields

                    non_defaults = []
                    for f in fields(m):
                        if f.name.startswith("_"):
                            continue
                        val = getattr(m, f.name)
                        # Mask lambda functions with "<validator>" for clean printing
                        if callable(val):
                            val_str = "<validator>"
                        else:
                            val_str = repr(val)
                        non_defaults.append(f"{f.name}={val_str}")
                    supported_names.append(
                        f"{type(m).__name__}({', '.join(non_defaults)})"
                    )

            raise ValueError(
                f"Trigger mode {value} is not supported by this hardware. "
                f"Supported modes: {supported_names}"
            )

    @abstractmethod
    def _get_trigger_mode(self) -> TriggerMode:
        pass

    @abstractmethod
    def _set_trigger_mode(self, value: TriggerMode) -> None:
        pass
