"""Lesson 11: From Simulation to Hardware — docs/learn/hardware.md"""

from pyrung import (
    UDT,
    And,
    Bool,
    Counter,
    Int,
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

# -- Tags (full conveyor from lessons 3-9) --

StartBtn = Bool()
StopCircuitOK = Bool()
EstopOK = Bool()
Auto = Bool()
Manual = Bool()
EntrySensor = Bool()
DiverterBtn = Bool()
ConveyorMotor = Bool()
DiverterCmd = Bool()
StatusLight = Bool()
Running = Bool()
IsLarge = Bool()

IDLE = Int(default=0)
DETECTING = Int(default=1)
SORTING = Int(default=2)
RESETTING = Int(default=3)
State = Int()
SizeReading = Int()
SizeThreshold = Int()

DetTimer = Timer("DetTimer")
HoldTimer = Timer("HoldTimer")


class BinType(UDT):
    Sensor: Bool
    Full: Bool


Bin = BinType(count=2)


BinACounter = Counter("BinACounter")
BinBCounter = Counter("BinBCounter")
CountReset = Bool()

# -- Program --

with Program() as logic:
    comment("Start/stop")
    with rung(StartBtn, Or(Auto, Manual)):
        latch(Running)
    with rung(~StopCircuitOK):
        reset(Running)
    with rung(~EstopOK):
        reset(Running)
    with rung(~Auto, ~Manual):
        reset(Running)

    comment("State machine")
    with rung(State == IDLE, rise(EntrySensor)):
        copy(DETECTING, State)
    with rung(State == DETECTING):
        on_delay(DetTimer, 500)
    with rung(State == DETECTING, SizeReading > SizeThreshold):
        latch(IsLarge)
    with rung(DetTimer.Done):
        copy(SORTING, State)
    with rung(State == SORTING):
        on_delay(HoldTimer, 2000)
    with rung(HoldTimer.Done):
        copy(RESETTING, State)
    with rung(State == RESETTING):
        reset(IsLarge)
        copy(IDLE, State)

    comment("Outputs")
    with rung(EstopOK):
        with branch(Running):
            out(ConveyorMotor)
        with branch(Running):
            out(StatusLight)
    with rung(
        EstopOK,
        Or(
            And(State == SORTING, IsLarge, Auto),
            And(Manual, DiverterBtn),
        ),
    ):
        out(DiverterCmd)

    comment("Bin counters")
    with rung(Bin[1].Sensor):
        count_up(BinACounter, preset=10).reset(CountReset)
    with rung(Bin[2].Sensor):
        count_up(BinBCounter, preset=10).reset(CountReset)

# --- Option B: Map to a Click PLC ---

from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

# Uses X001-X008 (8 inputs, built in or in Slot 0) and X101 (an input module
# at expansion module 1).
mapping = TagMap(
    {
        StartBtn: x[1],  # Physical input terminal 1
        StopCircuitOK: x[2],  # NC stop circuit
        EstopOK: x[3],  # NC safety relay permission
        Auto: x[4],
        Manual: x[5],
        EntrySensor: x[6],
        DiverterBtn: x[7],
        Bin[1].Sensor: x[8],
        Bin[2].Sensor: x[101],
        ConveyorMotor: y[1],  # Physical output terminal 1
        DiverterCmd: y[2],
        StatusLight: y[3],
        # Internal relays
        Running: c[1],
        IsLarge: c[2],
        CountReset: c[3],
        Bin[1].Full: c[4],
        Bin[2].Full: c[5],
        # Data registers
        IDLE: ds[1],
        DETECTING: ds[2],
        SORTING: ds[3],
        RESETTING: ds[4],
        State: ds[5],
        SizeReading: ds[6],
        SizeThreshold: ds[7],
        # Timers
        DetTimer.Done: t[1],
        DetTimer.Acc: td[1],
        HoldTimer.Done: t[2],
        HoldTimer.Acc: td[2],
        # Counters
        BinACounter.Done: ct[1],
        BinACounter.Acc: ctd[1],
        BinBCounter.Done: ct[2],
        BinBCounter.Acc: ctd[2],
    }
)

mapping.validate(logic)  # Check against Click constraints
bundle = pyrung_to_ladder(logic, mapping)  # Export ladder CSV
print(f"Click export: {len(bundle.main_rows)} ladder rows")

# --- Option C: Generate CircuitPython for a P1AM-200 ---

from pyrung.circuitpy import P1AM, generate_circuitpy

hw = P1AM()
inputs = hw.slot(1, "P1-08SIM")  # 8-ch discrete input
outputs = hw.slot(2, "P1-08TRS")  # 8-ch discrete output

source = generate_circuitpy(logic, hw, target_scan_ms=10.0)
print(f"CircuitPython codegen: {len(source.code.splitlines())} lines")
