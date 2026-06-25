# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Abstract base class for pulse generator hardware drivers."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Union

from .trigger_modes import (
    TriggerMode,
)


@dataclass
class PulseGeneratorCapabilities:
    """Capabilities of a specific pulse generator hardware."""

    # Pulse width capabilities
    min_pulse_width: float = 0.0
    max_pulse_width: float = 0.0
    pulse_width_resolution: float = 0.0
    supports_individual_pulse_widths: bool = False

    # Pulse count and distance capabilities
    max_num_pulses: int = 1
    min_pulse_distance: float = 0
    max_pulse_distance: float = 0
    supports_individual_pulse_distances: bool = False

    # Trigger delay capabilities
    min_trigger_delay: float = 0.0
    max_trigger_delay: float = 0.0
    trigger_delay_resolution: float = 0.0

    # Trigger Mode capabilities
    # supported_trigger_modes: list[Union[type[TriggerMode], TriggerMode]] = [] # TODO: why not like this?
    supported_trigger_modes: list[Union[type[TriggerMode], TriggerMode]] = field(
        default_factory=list
    )


class PulseGenerator(ABC):
    """Abstract base class for pulse generator hardware drivers.

    Concrete implementations should provide a hardware-specific interface
    and populate the capabilities attribute relevant to their implementation.
    """

    @property
    def pulse_width(self) -> float | list[float]:
        """Pulse width(s) in nanoseconds.

        Returns:
            float | list[float]: The pulse width. If the device supports
            individual pulse widths, optionally a list of widths for each pulse.
        """
        return self._get_pulse_width()

    @pulse_width.setter
    def pulse_width(self, value: float | list[float]) -> None:
        def _check_pulse_width_bounds(value: float) -> None:
            if (
                value < self._capabilities.min_pulse_width
                or value > self._capabilities.max_pulse_width
            ):
                raise ValueError(
                    f"Pulse width {value} is out of bounds [{self._capabilities.min_pulse_width}, {self._capabilities.max_pulse_width}]."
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

    @property
    def num_pulses(self) -> int:
        """Number of pulses per trigger event.

        Returns:
            int: The number of pulses.
        """
        return self._get_num_pulses()

    @num_pulses.setter
    def num_pulses(self, value: int) -> None:
        if value < 1 or value > self._capabilities.max_num_pulses:
            raise ValueError(
                f"Number of pulses {value} is out of bounds [1, {self._capabilities.max_num_pulses}]."
            )
        self._set_num_pulses(value)

    @property
    def pulse_distance(self) -> float | list[float]:
        """Distance(s) between pulses (for ``num_pulses`` > 1).

        Returns:
            float | list[float]: The pulse distance. If the device supports
            individual pulse distances, a list of distances for each pulse.
        """
        return self._get_pulse_distance()

    @pulse_distance.setter
    def pulse_distance(self, value: float | list[float]) -> None:
        def _check_pulse_distance_bounds(value: float) -> None:
            if (
                value < self._capabilities.min_pulse_distance
                or value > self._capabilities.max_pulse_distance
            ):
                raise ValueError(
                    f"Pulse distance {value} is out of bounds [{self._capabilities.min_pulse_distance}, {self._capabilities.max_pulse_distance}]."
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

    @property
    def trigger_delay(self) -> float:
        """Trigger delay in nanoseconds.

        Returns:
            float: Delay in between the trigger signal and pulse's rising edge.
        """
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

    @property
    def trigger_mode(self) -> TriggerMode:
        """Trigger mode (out of _capabilities.supported_trigger_modes).

        Returns:
            TriggerMode: The active trigger mode.
        """
        tm = self._get_trigger_mode()

        # Attach callback so updates to the trigger mode object are reflected in the hardware
        if tm:
            tm._on_change = lambda updated_tm: self._set_trigger_mode(updated_tm)
        return tm

    @trigger_mode.setter
    def trigger_mode(self, value: TriggerMode) -> None:
        if isinstance(value, type):
            raise TypeError(
                f"PulseGenerator.trigger_mode requires a TriggerMode INSTANCE (e.g., {value.__name__}(...)), "
                "not the class itself."
            )

        # Validation: check if the kind of trigger (its type) is supported
        supported_types = self._capabilities.supported_trigger_modes
        if type(value) not in supported_types:
            supported_names = [
                m.__name__ if isinstance(m, type) else type(m).__name__
                for m in supported_types
            ]
            raise ValueError(
                f"Trigger mode {type(value).__name__} is not supported by this hardware. "
                f"Supported types: {supported_names}"
            )

        # Attach callback to allow live updates (e.g., pulsegen.trigger_mode.frequency = 200)
        value._on_change = lambda updated_tm: self._set_trigger_mode(updated_tm)

        self._set_trigger_mode(value)

    # ---------------------------------------------------------------------------- #
    #                   Hardware specific implementation methods                   #
    # ---------------------------------------------------------------------------- #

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

    # Pulse width
    @abstractmethod
    def _get_pulse_width(self) -> float | list[float]:
        pass

    def _set_pulse_width(self, value: float | list[float]) -> None:
        raise NotImplementedError(
            "This device does not support setting the pulse width."
        )

    # Trigger
    @abstractmethod
    def _get_trigger_mode(self) -> TriggerMode:
        pass

    def _set_trigger_mode(self, value: TriggerMode) -> None:
        raise NotImplementedError(
            "This device does not support setting the trigger mode."
        )

    @abstractmethod
    def _get_trigger_delay(self) -> float:
        pass

    def _set_trigger_delay(self, value: float) -> None:
        raise NotImplementedError(
            "This device does not support setting the trigger delay."
        )

    # Multiple pulse generation
    def _get_num_pulses(self) -> int:
        if self._capabilities.max_num_pulses == 1:
            return 1
        raise NotImplementedError(
            "This device does not support getting the number of pulses."
        )

    def _set_num_pulses(self, value: int) -> None:
        raise NotImplementedError(
            "This device does not support setting the number of pulses."
        )

    def _get_pulse_distance(self) -> float | list[float]:
        if self._capabilities.max_num_pulses == 1:
            return 0.0
        raise NotImplementedError(
            "This device does not support getting the pulse distance."
        )

    def _set_pulse_distance(self, value: float | list[float]) -> None:
        raise NotImplementedError(
            "This device does not support setting the pulse distance."
        )
