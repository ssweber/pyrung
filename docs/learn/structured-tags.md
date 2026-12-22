# Lesson 9: Structured Tags and Blocks

## The Python instinct

```python
@dataclass
class Bin:
    sensor: bool = False
    count: int = 0
    full: bool = False

bins = [Bin(), Bin()]
size_log = [0] * 5
```

Python has dataclasses for structured records and lists for arrays. Ladder logic has both too, but they map to fixed regions of PLC memory.

## UDTs

Up to now, each bin had its own separate tags: `BinASensor`, `BinAAcc`, `BinBSensor`, `BinBAcc`. That's fine for two bins, but it doesn't scale, and it doesn't match how real plants are organized. Identical equipment should use identical structures.

pyrung builds a flat tag name from the structure. `Bin[1].Sensor` is how Python reaches the tag, and the tag's real name is `Bin1_Sensor`. On CLICK that name is a flat nickname. On Rockwell it's a real UDT member. Your Python stays the same either way.

```python
from pyrung import UDT, Bool, Counter, Program, rung, PLC, out, count_up

class BinType(UDT):
    Sensor: Bool
    Full: Bool
Bin = BinType(count=2)

BinACounter = Counter("BinACounter")
BinBCounter = Counter("BinBCounter")
CountReset  = Bool()

with Program() as logic:
    with rung(Bin[1].Sensor):
        count_up(BinACounter, preset=10) \
            .reset(CountReset)
    with rung(Bin[2].Sensor):
        count_up(BinBCounter, preset=10) \
            .reset(CountReset)

    with rung(BinACounter.Done):
        out(Bin[1].Full)
    with rung(BinBCounter.Done):
        out(Bin[2].Full)
```

`BinType(count=2)` creates two instances, accessed by index. `Bin[1].Sensor` and `Bin[2].Sensor` are distinct tags, but they share the same structure. Counters are separate. `Counter` is a built-in UDT, so you don't embed its fields in yours. This maps directly to how real plants are organized: identical equipment, replicated logic, consistent naming.

Yes, the `Bin[1]` and `Bin[2]` rungs look nearly identical. Your Python instinct says "loop." Resist it. Each rung is independently editable, grep-able, and visible in the ladder editor. When Bin 2 needs a different preset or an extra condition, you edit one rung and don't fight a loop. Duplication in ladder logic is a feature, not a smell.

That said, Python `for` loops work fine at build time. For example, `for i in (1, 2): with rung(Bin[i].Sensor): ...` emits two distinct rungs into the program. pyrung doesn't forbid it. It's just normal Python running during program construction. But explicit rungs are usually more readable, especially once the bins diverge.

A singleton UDT (`count` omitted or `count=1`) generates compact names with no instance number: `Motor_Running`, `Motor_Speed`. With `count > 1` you get numbered names: `Pump1_Running`, `Pump2_Running`. If your naming convention wants `Motor1_Running` even for a singleton (so future expansion doesn't rename everything), pass `always_number=True`.

```
  Bin (UDT, count=2)          Counter (built-in)        SortLog (Block, Int, 1-5)
  +-- .Sensor : Bool          +-- .Done : Bool          +-- [1] : Int
  +-- .Full   : Bool          +-- .Acc  : Dint          +-- [2] : Int
                                                        +-- [3] : Int
                                                        +-- [4] : Int
                                                        +-- [5] : Int
```

!!! warning "PLC arrays start at 1"

    `Bin[1]`, not `Bin[0]`. Every PLC vendor in the world is 1-indexed and pyrung honors that because the tag table you generate has to match the PLC's. Your Python instinct will betray you here exactly once. If you specifically need 0-based addressing (matching a 0-based hardware range or porting code), Blocks accept a 0-based start, but the default is 1.

When all fields share the same type (like a group of Int fields for one sensor), pyrung also offers `NamedArray`, which maps to contiguous memory and supports bulk operations. See the [Tag Structures guide](../guides/tag-structures.md) for details.

## Read-only structures

The state constants from [Lesson 7](state-machines.md), four `Int` tags initialized once and never written, are really a read-only named array:

```python
class SortStateType(NamedArray, base_type=Int, stride=4):
    IDLE = 0
    DETECTING = 1
    SORTING = 2
    RESETTING = 3
SortState = SortStateType(readonly=True)

State = Int(choices=SortState)
```

`SortState.IDLE` is a tag, and you can use it anywhere, such as `State == SortState.IDLE` or `copy(SortState.DETECTING, State)`. `readonly=True` in the call applies to every field. Constants show a read-only badge (**RO**) in the debugger and are locked from editing by default.

`choices=SortState` tells the Data View to show a labeled dropdown instead of a raw number (`SORTING (2)` instead of `2`). Selecting a choice writes the value immediately.

Tags can also be marked `public=True` to indicate they're part of the operator-facing API. The Data View shows a **P** badge next to public tags and provides a filter checkbox to hide everything else. See [Tag Structures — Tag flags](../guides/tag-structures.md#tag-flags) for all available flags.

## Blocks

When you need an array of same-typed tags rather than a structured record, a `Block` gives you a contiguous range you can index into and operate on in bulk. Here's a sort log that records the last 5 box sizes:

```python
from pyrung import IntBlock, copy, blockcopy

SortLog  = IntBlock(1, 5)    # SortLog1..SortLog5
BoxSize  = Int()
NewBox   = Bool()

with Program() as logic:
    # (bin counting rungs from above...)

    # Log box sizes: shift register pattern
    with rung(rise(NewBox)):
        blockcopy(SortLog.select(1, 4), SortLog.select(2, 5))  # Shift down
        copy(BoxSize, SortLog[1])                                # Insert at front
```

`SortLog.select(1, 4)` gives you SortLog1 through SortLog4 as a range, and `blockcopy` moves the whole thing in one instruction. The oldest value in SortLog5 falls off the end. This is a **shift register**, the canonical FIFO pattern in ladder logic, with dedicated instructions on every platform (`BSL`/`BSR` on Rockwell, `SHIFT` on CLICK and Do-More). pyrung uses `blockcopy` over `select` for the same effect, with no loops and no index arithmetic.

Why `.select(1, 4)` instead of `[1:4]`? Python's `list[1:4]` is `[1, 2, 3]`, with an exclusive end. PLC ranges like `DS1..DS4` are inclusive on both ends, giving `[1, 2, 3, 4]`. Reusing slice syntax would silently do the wrong thing exactly half the time. `.select(start, end)` is visibly different because the semantics are different. Both bounds are inclusive, every time.

## Try it

```python
with PLC(logic) as plc:
    # 3 boxes into Bin 1
    for _ in range(3):
        Bin[1].Sensor.value = True
        plc.step()
        Bin[1].Sensor.value = False
        plc.step()

    assert BinACounter.Acc.value == 3
    assert BinBCounter.Acc.value == 0    # Bin 2 untouched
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
```

## Going deeper

The [Tag Structures guide](../guides/tag-structures.md) covers the full API. Two features worth knowing early:

- **`Field()`** — set a field's default with `Speed: Int = Field(default=100)`, or its retentive policy with `Jammed: Bool = Field(retentive=True)`
- **`NamedArray`** — like `UDT` but all fields share one type. Use `UDT` for mixed types and `NamedArray` for same-typed records

The guide also covers making several structures from one class, stride, hardware mapping, and per-instance sequences.

## Exercise

Add a singleton `Conveyor` UDT with fields for `Running` (Bool), `Speed` (Int), and `MotorFault` (Bool). Write logic where the conveyor stops when `MotorFault` is true, regardless of the running state. Use `fill` to add a "clear log" function: when a `ClearLog` button is pressed, fill the SortLog with zeros. (Hint: see the [Data Movement reference](../instructions/copy.md) for `fill`.)

---

The logic is complete. Now prove it works. Write a test suite that covers the normal cycle, the fault path, the mode switch, and the edge cases.

!!! info "Also known as..."

    Structured tags are UDTs or `STRUCT`s. Flat-namespace PLCs fake it with underscore prefixes, which is exactly how pyrung names the flat tags it generates. Block-copy, shift-register, and fill all have dedicated instructions on every platform.
