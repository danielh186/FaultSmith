# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Testbench for ChipShouter Device."""

from faultsmith.devices.chipshouter import ChipShouter

cs = ChipShouter()
cs.connect()

cs.arm()
print("Voltage Range: ", cs.voltage_range)
print("Voltage: ", end="")
cs.voltage = 200
assert cs.voltage == 200
cs.voltage = 400
assert cs.voltage == 400
print("OK")

print("Arming: ", end="")
cs.disarm()
assert not cs.is_armed
cs.arm()
assert cs.is_armed
print("OK")
