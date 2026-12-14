.. _grblhal-stage-gui:

=================
grblHAL Stage GUI
=================

A desktop control panel for a grblHAL XYZ stage: position readout, jogging,
homing, work coordinate offsets and a G-code console. It controls the stage
only and has no fault-injection functions.

Starting
========

.. code-block:: shell

   uv run faultsmith-grblhal-gui
   # or
   uv run python -m faultsmith.gui.grblhal_stage

It needs a graphical session and a Python installation that includes
``tkinter``. Select a serial port (or type a device path or USB serial ID) and
press **Connect**.

Behaviour to know about
=======================

* **Connecting changes nothing.** The stage is not reset, unlocked or re-zeroed.
  The controller must report machine positions (``$10``).
* **Moving needs a homed stage.** Jog and move controls are enabled only while
  the controller reports ``Idle``.
* **Soft Reset** (``0x18``) stops immediately and discards queued requests. Work
  coordinate offsets are kept. Unlock the alarm and home again afterwards.
* **Closing the window or disconnecting does not stop the stage.** Motion that
  was already sent to the controller runs to its end. Use **Soft Reset** first
  if it has to stop.
* **No safety zones are configured**, and the G-code console bypasses all of the
  driver's checks.

The window is not an emergency stop. Keep the hardware stop within reach.
