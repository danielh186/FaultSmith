from typing import override

from findus import PicoGlitcher as PG

from faultsmith.drivers.power.power_switch import PowerSwitch
from faultsmith.drivers.signal_generation import trigger_modes
from faultsmith.drivers.signal_generation.digital_out import TargetResetter
from faultsmith.drivers.signal_generation.pulse_generator import (
    PulseGenerator,
    PulseGeneratorCapabilities,
)

from .abstract.device_base import Resettable, requires_connection
from .abstract.tty_device import TTYDevice

__doc_title__ = "Pico Glitcher"


class PicoGlitcher(TTYDevice, Resettable):
    """Pico Glitcher device driver.

    The Pico Glitcher is a versatile fault-injection tool based on the Raspberry Pi Pico.
    It supports various glitching techniques including voltage crowbar and UART triggering.
    """

    _is_connected: bool = False
    _pg: PG
    # crowbar: Optional[PicoGlitcherCrowbar] = None
    # multiplexing: Optional[PicoGlitcherMultiplexing] = None
    #: Power Switcher to enable/disable the target voltage
    # vtarget_power_switch: PicoGlitcherVTargetPower
    #: Resetter to reset the target device
    # resetter: PicoGlitcherResetter

    def __init__(self, tty_or_id: str = "usb-MicroPython_Board") -> None:
        TTYDevice.__init__(self, tty_or_id)
        self._pg = PG()

    # ---------------------------------------------------------------------------- #
    #                              Device Base Methods                             #
    # ---------------------------------------------------------------------------- #
    def connect(self) -> None:
        """Connect to the Pico Glitcher."""
        try:
            print("TTY: ", self._tty)
            self._pg.init(port=self._tty, enable_vtarget=False)
            self._is_connected = True
        except Exception as e:
            raise RuntimeError(
                f"Failed to connect to Pico Glitcher on {self._tty}."
            ) from e

        self.reset()

        self.vtarget_power_switch = PicoGlitcherVTargetPower(self)
        self.resetter = PicoGlitcherResetter(self)

    def disconnect(self) -> None:
        """Disconnect from the Pico Glitcher."""
        if self._is_connected:
            # findus PicoGlitcher.__del__ calls hard_reset()
            # TODO do we want that?
            self._is_connected = False

    @property
    def is_connected(self) -> bool:
        """True if PicoGlitcher is currently conected."""
        pass

        return self._is_connected

    @requires_connection
    def reset(self) -> None:
        """Perform hardware reset of the Pico Glitcher."""
        self._pg.clean_init()

        # Restore defaults
        self._pg.set_cpu_frequency(200000000)


# ---------------------------------------------------------------------------- #
#                               Pulse Generator                                #
# ---------------------------------------------------------------------------- #
class PicoGlitcherCrowbar(PulseGenerator):
    _is_armed: bool = False

    # TODO pulse timings as int (not float, warn when out of bounds)
    def __init__(self, pg: PicoGlitcher) -> None:
        PulseGenerator.__init__(self)
        if not pg.is_connected:
            raise RuntimeError(
                "Cannot attach PicoGlitcherCrowbar to a disconnected Pico Glitcher."
            )

        self._pg = pg

        self.disarm()
        self.pulse_width = 100
        self.num_pulses = 1
        self.pulse_distance = 100
        self.trigger_delay = 100
        self.trigger_mode = trigger_modes.EdgeTrigger(
            source="default",
            slope="rising",
            count=1,
            # TODO: deadtime etc.
        )
        self.output = "lpglitch"

    @property
    def _capabilities(self) -> PulseGeneratorCapabilities:
        return PulseGeneratorCapabilities(
            min_pulse_width=5.0,  # TODO
            max_pulse_width=100000,  # TODO
            pulse_width_resolution=5,  # Assuming 200MHz clock -> 5ns resolution
            supports_individual_pulse_widths=False,  # yes, but only for multiplexing...
            max_num_pulses=10,  # TODO
            min_pulse_distance=10,  # TODO
            max_pulse_distance=100000,  # TODO
            supports_individual_pulse_distances=False,
            min_trigger_delay=5,  # TODO
            max_trigger_delay=100000,  # TODO
            trigger_delay_resolution=5,  # Assuming 200MHz clock -> 5ns resolution
            supported_trigger_modes=[
                trigger_modes.EdgeTrigger,
                trigger_modes.UARTTrigger,
            ],
        )

    def arm(self) -> None:
        # self._pg._pg.cleanup_pio() # clean state machine to prevent ENOMEM errors.
        self._pg._pg.arm(
            delay=int(self._trigger_delay),
            length=int(self._pulse_width),
            number_of_pulses=self._num_pulses,
            delay_between=int(self._pulse_distance),
        )
        self._is_armed = True

    def disarm(self) -> None:
        # TODO: how to disarm properly ??
        self._is_armed = False

    def rearm(self) -> None:
        """Rearm the crowbar injector (Only if currently armed)."""
        if self.is_armed:
            self.arm()

    @property
    def is_armed(self) -> bool:
        """True if crowbar injector is armed."""
        return self._is_armed

    @PulseGenerator.trigger_mode.getter
    def trigger_mode(self) -> trigger_modes.TriggerMode:
        """Trigger mode for the Pico Glitcher.

        Supported configurations:

        * :class:`~.EdgeTrigger`: Trigger on external signal. Supports:
            * :attr:`~.EdgeTrigger.source`: ``"default"``, ``"ext1"``, or ``"ext2"``.
            * :attr:`~.EdgeTrigger.slope`: ``"rising"`` or ``"falling"`` slopes.
            * :attr:`~.EdgeTrigger.count`: # TODO x - y edges
            # TODO: deadtime

        * :class:`~.UARTTrigger`: Trigger on UART data. Supports: # TODO: implement

        Returns:
            TriggerMode: The current trigger mode.
        """
        return super().trigger_mode

    # Hardware specific implementation methods

    def _get_pulse_width(self) -> float:
        return self._pulse_width

    def _set_pulse_width(self, value: float) -> None:
        self._pulse_width = value
        self.rearm()

    def _get_num_pulses(self) -> int:
        return self._num_pulses

    def _set_num_pulses(self, value: int) -> None:
        self._num_pulses = value
        self.rearm()

    def _get_pulse_distance(self) -> float:
        return self._pulse_distance

    def _set_pulse_distance(self, value: float) -> None:
        self._pulse_distance = value
        self.rearm()

    def _get_trigger_delay(self) -> float:
        return self._trigger_delay

    def _set_trigger_delay(self, value: float) -> None:
        self._trigger_delay = value
        self.rearm()

    def _get_trigger_mode(self) -> trigger_modes.TriggerMode:
        return self.value

    def _set_trigger_mode(self, value: trigger_modes.TriggerMode) -> None:
        if isinstance(value, trigger_modes.EdgeTrigger):
            if value.count == 1:
                if value.slope == "rising":
                    self._pg._pg.rising_edge_trigger(
                        pin_trigger=value.source,
                        dead_time=0,  # TODO implement
                        pin_condition="reset",  # TODO
                        condition="falling",  # TODO
                    )
                else:
                    self._pg._pg.falling_edge_trigger(
                        pin_trigger=value.source,
                        dead_time=0,  # TODO
                        pin_condition="reset",  # TODO
                        condition="falling",  # TODO
                    )
            else:
                self._pg._pg.edge_count_trigger(
                    pin_trigger=value.source,
                    number_of_edges=value.count,
                    slope=value.slope,
                    count=value.count,
                )
        #     # TODO: imlement uart trigger
        # elif type(self._trigger_mode) is trigger_modes.UARTTrigger:
        #     self._pg._pg.uart_trigger(
        #         pattern=self._trigger_mode.pattern,
        #         pin_trigger=self._trigger_mode.source,
        #         baudrate=self._trigger_mode.baudrate,
        #         pin_condition="reset",  # TODO
        #         condition="falling",  # TODO
        #     )

        self.value = value
        self.rearm()

    @property
    def output(self) -> str:
        """The pin where the crowbar pulse is outputted.

        Can either be ``"lpglitch"`` (=``"gpio12"``),  ``"hpglitch"`` (=``"gpio13"``)
        for the on-board mosfets, or an unused unbufferd gpio output:
        or ``"gpio16"``, ``"gpio17"``, ``"gpio18"``

        Returns:
            str: The current output pin.
        """
        return self._output

    @output.setter
    def output(self, value: str) -> None:
        if value not in [
            "lpglitch",
            "hpglitch",
            "gpio12",
            "gpio13",
            "gpio16",
            "gpio17",
            "gpio18",
        ]:
            raise ValueError(
                f"Invalid output port for Pico Glitcher Crowbar: {value}\n"
                "   Supported values: 'lpglitch', 'hpglitch'"
            )

        if value == "lpglitch":
            self._pg._pg.set_lpglitch()
        elif value == "hpglitch":
            self._pg._pg.set_hpglitch()
        else:
            self._pg._pg.set_ext_mosfet(int(value.split("gpio")[1]))

        self._output = value
        self.rearm()


# class PicoGlitcherGPIO(DigitalOutput):
#     def __init__(self, pg: PG) -> None:
#         self._pg = pg

#     def write(self, value: bool) -> None:
#         self._pg._pg.set_pin(self.pin, value)


class PicoGlitcherVTargetPower(PowerSwitch):
    def __init__(self, pg: PicoGlitcher) -> None:
        self._pg = pg

    @property
    @override
    def is_on(self) -> bool | None:
        return None

    @is_on.setter
    def is_on(self, value: bool) -> None:
        if value:
            self._pg._pg.enable_vtarget()
        else:
            self._pg._pg.disable_vtarget()


class PicoGlitcherResetter(TargetResetter):
    def __init__(self, pg: PicoGlitcher) -> None:
        self._pg = pg

    def hold_reset(self) -> None:
        self._pg._pg.initiate_reset()

    def release_reset(self) -> None:
        self._pg._pg.release_reset()

    def reset(self, hold_time: float = 0.2) -> None:
        """Reset the target device by holding the reset line for a specified duration.

        Args:
            hold_time (float): Duration in seconds to hold the reset line.
        """
        self._pg._pg.reset_target(hold_time)
