import time

from faultsmith.devices.pico_glitcher import PicoGlitcher, PicoGlitcherCrowbar
from faultsmith.drivers.signal_generation import trigger_modes

glitcher = PicoGlitcher()
glitcher.connect()


print(glitcher.vtarget_power_switch.is_on)  # None because does not support querying
glitcher.vtarget_power_switch.power_on()
time.sleep(0.2)
glitcher.vtarget_power_switch.power_off()


glitcher.resetter.release_reset()
time.sleep(0.1)
glitcher.resetter.hold_reset()

time.sleep(1)

glitcher.resetter.reset(hold_time=0.1)


pg_crow = PicoGlitcherCrowbar(glitcher)
# pg_crow.output = "gpio17"
# pg_crow.output = "hpglitch" # default is lpglitch

pg_crow.pulse_width = 100
pg_crow.num_pulses = 1
pg_crow.trigger_delay = 100
pg_crow.trigger_mode = trigger_modes.EdgeTrigger(
    source="default",
    slope="rising",
    count=1,
)

for i in range(3):
    print("single pulse: ", i)
    pg_crow.arm()
    time.sleep(0.2)
    glitcher.resetter.reset(hold_time=0.02)
    time.sleep(0.5)


pg_crow.arm()


pg_crow.num_pulses = 2  # changing num_pulses from single to multi after first arm does not work (fucks up statemachine -> no pulses at all emitted)

pg_crow.pulse_width = 100
pg_crow.pulse_distance = 100
pg_crow.trigger_delay = 100
pg_crow.trigger_mode = trigger_modes.EdgeTrigger(
    source="default",
    slope="rising",
    count=1,
)

for i in range(3):
    print("double pulse: ", i)
    pg_crow.arm()
    time.sleep(0.2)
    glitcher.resetter.reset(hold_time=0.02)
    time.sleep(1)
