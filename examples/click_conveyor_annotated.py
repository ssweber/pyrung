"""Conveyor sorting station with Physical annotations and autoharness.

Same conveyor logic as click_conveyor.py, but tags carry physical metadata:
  - Physical feedback declarations (sensor timing, analog profiles)
  - min/max/uom operating ranges
  - Tag flags (readonly, external, final, public)
  - The autoharness synthesizes feedback patches automatically

Run under DAP to see autoharness feedback, tag flag badges, and
runtime bounds checking in action.

Uses X001-X008 (8 inputs, built in or in Slot 0) and X101-X103 (an input
module at expansion module 1).
"""

import os
from typing import Any, cast

from pyrung import (
    PLC,
    UDT,
    And,
    Bool,
    Counter,
    Field,
    Harness,
    Int,
    NamedArray,
    Or,
    Physical,
    Timer,
    branch,
    comment,
    copy,
    count_up,
    latch,
    on_delay,
    out,
    program,
    reset,
    rise,
    rung,
)
from pyrung.click import ClickBlocks, TagMap

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

# ---------------------------------------------------------------------------
# Structured types — UDTs with physical annotations
# ---------------------------------------------------------------------------


class ConveyorIOType(UDT):
    Motor: Bool = Field(public=True)
    MotorFb: Bool = Field(
        external=True,
        physical=Physical("MotorFb", on_delay="500ms", off_delay="200ms"),
        link="Motor",
    )
    StatusLight: Bool = Field(public=True)
    Diverter: Bool = Field(public=True)
    DiverterFb: Bool = Field(
        external=True,
        physical=Physical("DiverterFb", on_delay="100ms", off_delay="100ms"),
        link="Diverter",
    )


ConveyorIO = ConveyorIOType()


ConveyorIO = cast(Any, ConveyorIO)
conv = ConveyorIOType("Conv")


class SizeAnalogType(UDT):
    Reading: Int = Field(min=0, max=4095, uom="counts")
    Threshold: Int = Field(default=100, public=True, min=0, max=4095, uom="counts")


SizeAnalog = SizeAnalogType()


SizeAnalog = cast(Any, SizeAnalog)
Size = SizeAnalogType()


# ---------------------------------------------------------------------------
# Tags — inputs
# ---------------------------------------------------------------------------
StartBtn = Bool(public=True)
StopCircuitOK = Bool(public=True)
EstopOK = Bool(public=True, external=True)
Auto = Bool(public=True)
Manual = Bool(public=True)
EntrySensor = Bool()
DiverterBtn = Bool(public=True)
BinASensor = Bool()
BinBSensor = Bool()

# ---------------------------------------------------------------------------
# Tags — internal
# ---------------------------------------------------------------------------
Running = Bool(public=True)
IsLarge = Bool()
CountReset = Bool(public=True)


class SortStateType(NamedArray, base_type=Int, stride=4):
    IDLE = 0
    DETECTING = 1
    SORTING = 2
    RESETTING = 3


SortState = SortStateType(readonly=True)


SortState = cast(Any, SortState)

State = Int(choices=SortState, public=True)

# Timers
DetTimer = Timer.clone("DetTimer")
HoldTimer = Timer.clone("HoldTimer")

# Counters
BinACounter = Counter.clone("BinACounter", public=True)
BinBCounter = Counter.clone("BinBCounter", public=True)

# ---------------------------------------------------------------------------
# Click hardware mapping
# ---------------------------------------------------------------------------
mapping = TagMap(
    [
        # Inputs
        StartBtn.map_to(x[1]),
        StopCircuitOK.map_to(x[2]),
        EstopOK.map_to(x[3]),
        Auto.map_to(x[4]),
        Manual.map_to(x[5]),
        EntrySensor.map_to(x[6]),
        DiverterBtn.map_to(x[7]),
        BinASensor.map_to(x[8]),
        BinBSensor.map_to(x[101]),
        # Outputs
        conv.Motor.map_to(y[1]),
        conv.Diverter.map_to(y[2]),
        conv.StatusLight.map_to(y[3]),
        # Internal relays
        Running.map_to(c[1]),
        IsLarge.map_to(c[2]),
        CountReset.map_to(c[3]),
        # Feedback (mapped to available input points)
        conv.MotorFb.map_to(x[102]),
        conv.DiverterFb.map_to(x[103]),
        # State constants
        *SortState.map_to(ds.select(1, 4)),
        # Data
        State.map_to(ds[5]),
        Size.Reading.map_to(ds[6]),
        Size.Threshold.map_to(ds[7]),
        # Timers
        DetTimer.Done.map_to(t[1]),
        DetTimer.Acc.map_to(td[1]),
        HoldTimer.Done.map_to(t[2]),
        HoldTimer.Acc.map_to(td[2]),
        # Counters
        BinACounter.Done.map_to(ct[1]),
        BinACounter.Acc.map_to(ctd[1]),
        BinBCounter.Done.map_to(ct[2]),
        BinBCounter.Acc.map_to(ctd[2]),
    ],
    include_system=False,
)

# ---------------------------------------------------------------------------
# Logic
# ---------------------------------------------------------------------------


@program
def logic():
    comment("Start/stop - NC stop button resets when pressed or wire broken")
    with rung(StartBtn, Or(Auto, Manual)):
        latch(Running)
    with rung(~StopCircuitOK):
        reset(Running)
    with rung(~EstopOK):
        reset(Running)

    comment("Motor output - EstopOK gates all outputs")
    with rung(EstopOK):
        with branch(Running):
            out(conv.Motor)
        with branch(Running):
            out(conv.StatusLight)

    comment("Sort state machine - IDLE to DETECTING: box arrives")
    with rung(State == SortState.IDLE, rise(EntrySensor)):
        copy(SortState.DETECTING, State)

    comment("DETECTING: read size for 0.5 seconds")
    with rung(State == SortState.DETECTING):
        on_delay(DetTimer, 500)
    with rung(State == SortState.DETECTING, Size.Reading > Size.Threshold):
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
        out(conv.Diverter)

    comment("Bin counters")
    with rung(BinASensor):
        count_up(BinACounter, preset=9999).reset(CountReset)
    with rung(BinBSensor):
        count_up(BinBCounter, preset=9999).reset(CountReset)


# ---------------------------------------------------------------------------
# Simulation — autoharness synthesizes feedback
# ---------------------------------------------------------------------------
runner = PLC(logic, dt=0.010)

if os.getenv("PYRUNG_DAP_ACTIVE") != "1":
    harness = Harness(runner)
    harness.install()

    with runner:
        # NC inputs: True simulates healthy wiring
        StopCircuitOK.value = True
        EstopOK.value = True
        Auto.value = True
        Size.Threshold.value = 100

        # Momentary start press
        StartBtn.value = True
        runner.step()
        StartBtn.value = False

    # Let autoharness deliver motor feedback
    runner.run(cycles=60)

    # Simulate a large box arriving
    runner.force(EntrySensor, True)
    runner.force(Size.Reading, 150)
    runner.run(cycles=300)
    runner.unforce(EntrySensor)
    runner.unforce(Size.Reading)
    runner.run(cycles=10)

    with runner:
        print(f"Motor     : {'ON' if conv.Motor.value else 'OFF'}")
        print(f"Motor Fb  : {'ON' if conv.MotorFb.value else 'OFF'}")
        print(f"State     : {State.value!r}")
        print(f"Diverter  : {'EXTENDED' if conv.Diverter.value else 'retracted'}")
        print(f"Diverter Fb: {'ON' if conv.DiverterFb.value else 'OFF'}")
        print(f"IsLarge   : {IsLarge.value}")
        print(f"Bin A     : {BinACounter.Acc.value} boxes")
        print(f"Bin B     : {BinBCounter.Acc.value} boxes")

    violations = runner.bounds_violations
    if violations:
        print(f"\nBounds violations: {violations}")
