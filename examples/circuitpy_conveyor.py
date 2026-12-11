"""Conveyor sorting station — CircuitPython port of click_conveyor for P1AM-200.

Same logic as click_conveyor.py, targeting P1AM hardware instead of Click PLC:
  1. Start/stop motor control with NC stop button convention
  2. E-stop safety gating via EstopOK permission input
  3. State-machine sort sequence (idle -> detecting -> sorting -> resetting)
  4. Auto/manual mode with branch-based diverter control
  5. Edge-triggered bin counters
  6. Code generation with force_runtime for starter bundle

Hardware:
  Slot 1: P1-16ND3  (16-ch discrete input, 24V sink)
  Slot 2: P1-08TRS  (8-ch relay output)
"""

import os

from pyrung import (
    And,
    Bool,
    Counter,
    Int,
    NamedArray,
    Or,
    Program,
    Timer,
    branch,
    comment,
    copy,
    count_up,
    latch,
    on_delay,
    out,
    reset,
    rise,
    rung,
)
from pyrung.circuitpy import P1AM, RunStopConfig, generate_circuitpy

# ---------------------------------------------------------------------------
# Hardware
# ---------------------------------------------------------------------------
hw = P1AM()
inputs = hw.slot(1, "P1-16ND3")  # 16-ch discrete input (24V sink)
outputs = hw.slot(2, "P1-08TRS")  # 8-ch relay output

# Inputs (channels 1-9)
StartBtn = inputs[1]  # NO momentary start button
StopBtn = inputs[2]  # NC stop button (healthy at rest)
EstopOK = inputs[3]  # NC safety relay permission contact
Auto = inputs[4]  # auto mode selector
Manual = inputs[5]  # manual mode selector
EntrySensor = inputs[6]  # photo-eye at conveyor entry
DiverterBtn = inputs[7]  # manual diverter button
BinASensor = inputs[8]  # small-box bin exit sensor
BinBSensor = inputs[9]  # large-box bin exit sensor

# Outputs (channels 1-3)
ConveyorMotor = outputs[1]  # motor contactor
DiverterCmd = outputs[2]  # diverter solenoid
StatusLight = outputs[3]  # running indicator

# ---------------------------------------------------------------------------
# Tags — internal
# ---------------------------------------------------------------------------
Running = Bool()  # motor run latch
IsLarge = Bool()  # size classification result
CountReset = Bool()  # counter reset


# State constants — read-only named array, never written
class SortStateType(NamedArray, base_type=Int, stride=4):
    IDLE = 0
    DETECTING = 1
    SORTING = 2
    RESETTING = 3


SortState = SortStateType(readonly=True)

State = Int(choices=SortState)  # sort sequence state

SizeReading = Int()  # analog size sensor value
SizeThreshold = Int()  # small/large cutoff

# Timers — detection and diverter hold
DetTimer = Timer("DetTimer")
HoldTimer = Timer("HoldTimer")

# Counters — per bin
BinACounter = Counter("BinACounter")
BinBCounter = Counter("BinBCounter")

# ---------------------------------------------------------------------------
# Logic
# ---------------------------------------------------------------------------
with Program() as logic:
    comment("Start/stop - NC stop button resets when pressed or wire broken")
    with rung(StartBtn, Or(Auto, Manual)):
        latch(Running)
    with rung(~StopBtn):
        reset(Running)
    with rung(~EstopOK):
        reset(Running)
    with rung(~Auto, ~Manual):
        reset(Running)

    comment("Motor output - EstopOK gates all outputs")
    with rung(EstopOK):
        with branch(Running):
            out(ConveyorMotor)
        with branch(Running):
            out(StatusLight)

    comment("Sort state machine - IDLE to DETECTING: box arrives")
    with rung(State == SortState.IDLE, rise(EntrySensor)):
        copy(SortState.DETECTING, State)

    comment("DETECTING: read size for 0.5 seconds")
    with rung(State == SortState.DETECTING):
        on_delay(DetTimer, 500)
    with rung(State == SortState.DETECTING, SizeReading > SizeThreshold):
        latch(IsLarge)
    with rung(DetTimer.Done):
        copy(SortState.SORTING, State)

    comment("SORTING: hold diverter for 2 seconds")
    with rung(State == SortState.SORTING):
        on_delay(HoldTimer, 2000)
    with rung(HoldTimer.Done):
        copy(SortState.RESETTING, State)

    comment("RESETTING: clean up and return to idle")
    with rung(State == SortState.RESETTING):
        reset(IsLarge)
        copy(SortState.IDLE, State)

    comment("Diverter output - auto sort OR manual button, gated by EstopOK")
    with rung(
        EstopOK,
        Or(
            And(State == SortState.SORTING, IsLarge, Auto),
            And(Manual, DiverterBtn),
        ),
    ):
        out(DiverterCmd)

    comment("Bin counters")
    with rung(rise(BinASensor)):
        count_up(BinACounter, preset=9999).reset(CountReset)
    with rung(rise(BinBSensor)):
        count_up(BinBCounter, preset=9999).reset(CountReset)

# ---------------------------------------------------------------------------
# Generate
# ---------------------------------------------------------------------------
if os.getenv("PYRUNG_DAP_ACTIVE") != "1":
    result = generate_circuitpy(
        logic,
        hw,
        target_scan_ms=10.0,
        watchdog_ms=5000,
        runstop=RunStopConfig(),
        force_runtime=True,
    )
    print(result.code)
