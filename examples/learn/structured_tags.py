"""Lesson 9: Structured Tags and Blocks — docs/learn/structured-tags.md"""

# --- UDTs ---

from pyrung import PLC, UDT, Bool, Counter, Int, Program, count_up, out, rise, rung


class BinType(UDT):
    Sensor: Bool
    Full: Bool


Bin = BinType(count=2)


BinACounter = Counter.clone("BinACounter")
BinBCounter = Counter.clone("BinBCounter")
CountReset = Bool()

# --- Read-only structures ---

from pyrung import NamedArray, copy


class SortStateType(NamedArray, base_type=Int, stride=4):
    IDLE = 0
    DETECTING = 1
    SORTING = 2
    RESETTING = 3


SortState = SortStateType(readonly=True)

State = Int(choices=SortState)

# --- Blocks ---

from pyrung import IntBlock, blockcopy

SortLog = IntBlock(1, 5)  # SortLog1..SortLog5
BoxSize = Int()
NewBox = Bool()

with Program() as logic:
    with rung(rise(Bin[1].Sensor)):
        count_up(BinACounter, preset=10).reset(CountReset)
    with rung(rise(Bin[2].Sensor)):
        count_up(BinBCounter, preset=10).reset(CountReset)

    with rung(BinACounter.Done):
        out(Bin[1].Full)
    with rung(BinBCounter.Done):
        out(Bin[2].Full)

    # Log box sizes: shift register pattern
    with rung(rise(NewBox)):
        blockcopy(SortLog.select(1, 4), SortLog.select(2, 5))  # Shift down
        copy(BoxSize, SortLog[1])  # Insert at front

# --- Try it ---

with PLC(logic) as plc:
    # 3 boxes into Bin 1
    for _ in range(3):
        Bin[1].Sensor.value = True
        plc.step()
        Bin[1].Sensor.value = False
        plc.step()

    assert BinACounter.Acc.value == 3
    assert BinBCounter.Acc.value == 0  # Bin 2 untouched
    assert Bin[1].Full.value is False

    # Log 3 box sizes
    for size in [150, 80, 200]:
        BoxSize.value = size
        NewBox.value = True
        plc.step()
        NewBox.value = False
        plc.step()

    # Newest first
    assert SortLog[1].value == 200
    assert SortLog[2].value == 80
    assert SortLog[3].value == 150
