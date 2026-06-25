# ___________________________________________
# Company       :       Langer EMV-Technik GmbH
# File Name     :       bps202.py
# Description   :       Python script to control BPS202
# __________________________________________

##-------------- Imports

import ctypes
import os
import sys
import time
from subprocess import run
from sys import exit, platform

so_path = "-"

##-------------- Globals
return_value = ctypes.c_int64()
dll = None

##-------------- Parameters
timout_counter = 50  # timeout counter value
lib_bps202 = os.getcwd()


def load_bps_dll():
    try:
        if platform == "win32":
            dll_path = os.path.dirname(__file__) + "\\bps202.dll"
        elif platform == "linux":
            try:
                response = run(["rmmod", "ftdi_sio"], capture_output=True)
                response = run(["rmmod", "usbserial"], capture_output=True)
            except:
                print("VCP drivers could not be removed")
            dll_path = os.path.dirname(__file__) + "/libbps202.so"
        else:
            print("Platform not supported")
            exit()
    except:
        print(
            "Can't find necessary library files or its dependencies",
            os.path.dirname(__file__),
        )
        exit()

    if so_path != "-":
        dll_path = so_path
    global dll

    try:
        dll = ctypes.cdll.LoadLibrary(dll_path)

        ##--- Define returntypes for functions
        dll.bps_init.restype = ctypes.c_int64
        dll.bps_close.restype = ctypes.c_int64
        dll.bps_control.restype = ctypes.c_int64
        dll.bps_get_status.restype = ctypes.c_int64
        dll.bps_get_error_msg.restype = ctypes.c_char_p
        dll.bps_get_bpstype.restype = ctypes.c_char_p
        dll.bps_get_bpsserial.restype = ctypes.c_char_p
        dll.bps_get_bpsfirmwareversion.restype = ctypes.c_char_p
        dll.bps_get_bpshardwareversion.restype = ctypes.c_char_p
        dll.bps_get_bpsmanufacturer.restype = ctypes.c_char_p

        dll.bps_get_probetype.restype = ctypes.c_char_p
        dll.bps_get_probename.restype = ctypes.c_char_p
        dll.bps_get_probemanufacturer.restype = ctypes.c_char_p
        dll.bps_get_probeid.restype = ctypes.c_int64
        dll.bps_get_probeserial.restype = ctypes.c_char_p
        dll.bps_get_probefirmwareversion.restype = ctypes.c_char_p
        dll.bps_get_probehardwareversion.restype = ctypes.c_char_p
        dll.bps_get_probetablesignature.restype = ctypes.c_char_p
        dll.bps_get_probefeatures.restype = ctypes.c_int64

        dll.bps_get_pulse_period_max_10ns.restype = ctypes.c_int64
        dll.bps_get_pulse_period_min_10ns.restyp = ctypes.c_int64
        dll.bps_get_pulse_burst_mode.restype = ctypes.c_int64
        dll.bps_get_pulse_level_count.restype = ctypes.c_int64
        dll.bps_get_level_unit.restype = ctypes.c_char_p
        dll.bps_get_pulse_polarity.restype = ctypes.c_int64
        dll.bps_get_pulse_period_10ns.restype = ctypes.c_int64
        dll.bps_set_pulse_burst_mode.restype = ctypes.c_int64
        dll.bps_get_burst_period_max_ms.restype = ctypes.c_int64
        dll.bps_get_burst_period_min_ms.restype = ctypes.c_int64
        dll.bps_get_burst_period_ms.restype = ctypes.c_int64
        dll.bps_set_burst_period_ms.restype = ctypes.c_int64
        dll.bps_get_pulses_per_burst.restype = ctypes.c_int64
        dll.bps_set_pulses_per_burst.restype = ctypes.c_int64
        dll.bps_get_alternating.restype = ctypes.c_int64
        dll.bps_set_alternating.restype = ctypes.c_int64
        dll.bps_get_counter_mode.restype = ctypes.c_int64
        dll.bps_set_counter_mode.restype = ctypes.c_int64
        dll.bps_get_pulse_counter_init.restype = ctypes.c_int64
        dll.bps_get_pulse_counter.restype = ctypes.c_int64
        dll.bps_set_pulse_counter_init.restype = ctypes.c_int64
        dll.bps_reinit_remaining_counters.restype = ctypes.c_int64
        dll.bps_get_burst_counter_init.restype = ctypes.c_int64
        dll.bps_get_burst_counter.restype = ctypes.c_int64
        dll.bps_set_burst_counter_init.restpye = ctypes.c_int64
        dll.bps_get_timer_init_ms.restpye = ctypes.c_int64
        dll.bps_set_timer_init_ms.restype = ctypes.c_int64
        dll.bps_reinit_remaining_timer.restype = ctypes.c_int64
        dll.bps_get_timer_ms.restpye = ctypes.c_int64
        dll.bps_get_pulse_range_count.restype = ctypes.c_int64
        dll.bps_set_pulse_range_index.restype = ctypes.c_int64
        return 0
    except:
        print("DLL not Found. Check DLL Path: \n", dll_path)
        return -1


##-------------- Helper functions                         ##timeout mit timer????
def wait_status(status):
    counter = 0
    current_status = dll.bps_get_status()
    while current_status != status and counter < timout_counter:
        time.sleep(0.1)
        counter = counter + 1
        current_status = dll.bps_get_status()
        if counter == timout_counter:
            return_value = dll.bps_close()
            print(
                "Waited for status: "
                + str(status)
                + " Closed status: "
                + str(current_status)
            )
            print("Hard Close: ", return_value)
            sys.exit(0)
            return 1
    return 0


def check_return(return_value, val):
    if return_value != val:
        return_value = dll.bps_close()
        print("Return ERROR: \t\t", return_value)
    else:
        print("Return PASS: \t\t", return_value)


def init():
    ##--- load dll
    print("------- Connecting to BPS202 and Initialize --------\n")
    counter = 0
    return_value = load_bps_dll()

    if return_value:
        return -1

    ##---BPS202 Init
    dll.bps_init()

    print("BPS202 try to connect...")
    # check if status is correct
    while dll.bps_get_status() != 0 and counter < timout_counter:
        time.sleep(0.1)
        counter = counter + 1

        if counter == timout_counter:
            dll.bps_close()
            print("BPS202 not found")
            return -1

    print("BPS202 Initialized\n")
    return 0


def silent_init():
    ##--- load dll
    counter = 0
    load_bps_dll()

    ##---BPS202 Init
    dll.bps_init()

    # check if status is correct
    while dll.bps_get_status() != 0 and counter < timout_counter:
        time.sleep(0.1)
        counter = counter + 1

        if counter == timout_counter:
            dll.bps_close()

            return -1

    return 0


def close():
    return dll.bps_close()


def probe_check(flag_debug):
    if flag_debug == 1:
        probetype = dll.bps_get_probetype()
        if (
            ctypes.c_char_p(probetype).value.decode("utf-8") == "---"
        ):  ###check OK???????????
            print("No Probe found")
            return_value = dll.bps_close()
            print("CLOSE: ", return_value)
            sys.exit(0)
        else:
            print("Probe Type: \t\t", ctypes.c_char_p(probetype).value.decode("utf-8"))
            print(" ")

    return


def get_bps_serial():
    return int(dll.bps_get_bpsserial())


def get_probe_serial():
    return int(dll.bps_get_probeserial())


def get_probe_type():
    return str(dll.bps_get_probetype().decode("utf-8"))


def get_num_pulse_levels():
    return int(dll.bps_get_pulse_level_count())


## Print functions (for information)


def print_dll_info():
    ##--------------- GET DLL Information
    print("-------- DLL Information --------")
    ##--- GET DLL Version
    major = ctypes.c_int()
    minor = ctypes.c_int()
    patch = ctypes.c_int()

    return_value = dll.bps_library_version(
        ctypes.byref(major), ctypes.byref(minor), ctypes.byref(patch)
    )

    print("BPS 202 DLL Return: \t\t", return_value)

    print("BPS DLL Major Ver:\t\t", major.value)
    print("BPS DLL Minor Ver:\t\t", minor.value)
    print("BPS DLL Patch Ver:\t\t", patch.value)


def print_bps_info():
    ##--------------- GET BPS202 Hardware Information
    print("-------- BPS202 Hardware Information --------")

    ##---Type (bpstype is an integer containing memory address)
    bpstype = dll.bps_get_bpstype()
    print("Type: \t\t\t", bpstype.decode("utf-8"))

    ##---Serial (bpsserial is an integer containing memory address)
    bpsserial = dll.bps_get_bpsserial()
    print("Serial: \t\t", bpsserial.decode("utf-8"))

    ##---FW Version
    bpsfwversion = dll.bps_get_bpsfirmwareversion()
    print("FW: \t\t\t", bpsfwversion.decode("utf-8"))

    ##---HW Version
    bpshwversion = dll.bps_get_bpshardwareversion()
    print("HW: \t\t\t", bpshwversion.decode("utf-8"))

    ##---Manufacturer
    bpsmanufacturer = dll.bps_get_bpsmanufacturer()
    print("Manufacturer: \t\t", bpsmanufacturer.decode("utf-8"))


def print_probe_info():
    ##--------------- GET Probe Hardware Information
    print("-------- Probe Hardware Information --------")
    ##---Probe Type
    probetype = dll.bps_get_probetype()
    print("Probe Type: \t\t", probetype.decode("utf-8"))

    ##---Probe Name
    probename = dll.bps_get_probename()
    print("Probe Name: \t\t", probename.decode("utf-8"))

    ##---Probe Manufacturer
    probemanurfacturer = dll.bps_get_probemanufacturer()
    print("Probe Manufacturer:\t", probemanurfacturer.decode("utf-8"))

    ##---Probe ID
    probeid = dll.bps_get_probeid()
    print("Probe ID: \t\t", hex(probeid))

    ##---Serial (probeserial is an integer containing memory address)
    probeserial = dll.bps_get_probeserial()
    print("Serial: \t\t", probeserial.decode("utf-8"))

    ##---FW Version
    probefwversion = dll.bps_get_probefirmwareversion()
    print("FW: \t\t\t", probefwversion.decode("utf-8"))

    ##---HW Version
    probehwversion = dll.bps_get_probehardwareversion()
    print("HW: \t\t\t", probehwversion.decode("utf-8"))

    ##---Probe Table Signature
    probetablesignature = dll.bps_get_probetablesignature()
    print("Probetablesignature: \t", probetablesignature.decode("utf-8"))

    ##---Probe Features
    probefeatures = dll.bps_get_probefeatures()
    print("Probe Features: \t", hex(probefeatures))


def print_bps_error_msg():
    ##--------------- GET BPS202 status information
    print("-------- BPS202 Status Information --------")
    ##---Get BPS Error
    bpserror = dll.bps_get_error_msg()
    print("ERROR: \t", bpserror.decode("utf-8"))


def print_bps_pulse_burst_info():
    ##--------------- GET Pulse / Burst Information (Probe dependant)
    print("-------- Pulse / Burst Information --------")
    ##---Maximum Pulse Period in 10ns
    pulseperiodmax10ns = dll.bps_get_pulse_period_max_10ns()
    print("Pulse Period Max 10ns: \t\t", pulseperiodmax10ns)

    ##---Minimum Pulse Period in 10ns
    pulseperiodmin10ns = dll.bps_get_pulse_period_min_10ns()
    print("Pulse Period Min 10ns: \t\t", pulseperiodmin10ns)

    ##---get number of allowed pulse levels
    num_pulse_levels = dll.bps_get_pulse_level_count()
    print("Number Pulse Levels:\t\t", num_pulse_levels)

    ##---get pulse level unit
    pulselevelunit = dll.bps_get_level_unit()
    print("Pulse Level Unit:\t\t", pulselevelunit.decode("utf-8"))

    ##---get maximum Burst Period in ms
    burstperiodmax = dll.bps_get_burst_period_max_ms()
    print("Burst Period Max ms:\t\t", burstperiodmax)

    ##---get minimum Burst Period in ms
    burstperiodmin = dll.bps_get_burst_period_min_ms()
    print("Burst Period Min ms:\t\t", burstperiodmin)


def print_current_settings():
    print("-------- Current Settings --------")
    ##---get current polarity setting
    pulsepolarity = dll.bps_get_pulse_polarity()
    print("Current Pulse Polarity:\t\t", pulsepolarity)
    ##---get current level index
    pulselevelindex = dll.bps_get_pulse_level_index()
    print("Current Pulse Level Index:\t", pulselevelindex)
    ##---get current level index
    pulseperiod = dll.bps_get_pulse_period_10ns()
    print("Current Pulse Period:\t\t", pulseperiod)
    ##---Get current BPS Mode (Pulse / Burst)
    pulsburstmode = dll.bps_get_pulse_burst_mode()
    print("Current BPS Pulse Burst Mode: \t", pulsburstmode)
    ##---Get current Burst Period in ms
    burstperiodms = dll.bps_get_burst_period_ms()
    print("Current Burst Period in ms: \t", burstperiodms)
    ##---Get current Pulses per Burst
    pulsesperburst = dll.bps_get_pulses_per_burst()
    print("Current Pulses per Burst: \t", pulsesperburst)
    ##---Get current Alternating Status
    alternating = dll.bps_get_alternating()
    print("Current Alternating Status: \t", alternating)
    ##---Get current Counter Mode Status
    countermode = dll.bps_get_counter_mode()
    print("Current Counter Mode Status: \t", countermode)
    ##---Get current Counter Init Value
    counterinitvalue = dll.bps_get_pulse_counter_init()
    print("Current Counter Init Value: \t", counterinitvalue)
    ##---Get current Counter Value
    countervalue = dll.bps_get_pulse_counter()
    print("Current Counter Value: \t\t", countervalue)
    ##---Get current Burst counter init value
    burstcounterinitvalue = dll.bps_get_burst_counter_init()
    print("Current Burst Counter Init Value:", burstcounterinitvalue)
    ##---Get current Burst counter Value
    burstcountervalue = dll.bps_get_burst_counter()
    print("Current Burst Counter Value: \t", burstcountervalue)
    ##---Get timer init value
    timerinitvalue = dll.bps_get_timer_init_ms()
    print("Current Timer Init Value: \t", timerinitvalue)
    ##---Get timer value
    timervalue = dll.bps_get_timer_ms()
    print("Current Timer Value: \t\t", timervalue)


if __name__ == "__main__":
    if sys.argv.count(sys.argv) > 0:
        so_path = sys.argv[1]
    print(so_path)

    load_bps_dll()
    init()
    print_dll_info()
    print_bps_info()
    print_probe_info()
    print_bps_pulse_burst_info()
    print_current_settings()
    close()
