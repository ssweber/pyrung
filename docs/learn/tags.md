# Lesson 2: Tags

## The Python instinct

```python
conveyor_speed: int = 0
```

Python's type hint tells you it's an integer. It doesn't tell you it's 16-bit signed, non-retentive, or mapped to a specific region of physical memory.

## The ladder logic way

```python
from pyrung import Bool, Int, Real

ConveyorSpeed = Int()     # 16-bit signed integer, in mm/s
SpeedLimit    = Int()     # Alarm threshold
Temperature   = Real()   # 32-bit float
```

Tags are typed and sized. You can't put a float in a Bool or store a negative number in an unsigned Word. This reflects real PLC hardware where each tag maps to a specific region of memory with a fixed width.

!!! note "A note on naming"

    Tag names in this guide use `TitleCase` (e.g. `ConveyorRunning`), not Python's `snake_case`. Two reasons:

    1. **It matches PLC convention** — what you'll see in every vendor's projects.
    2. **Characters are a budget.** Most PLCs cap tag names at 16–40 characters. `EStopPressed` fits everywhere. `e_stop_pressed` might not.

    On flat-namespace PLCs like CLICK, underscores group related tags into a pseudo-namespace (`Bin1_Count`, `Bin1_Full`) that becomes a real UDT member (`Bin1.Count`) on platforms with structures. More on that in [Structured Tags and Blocks](structured-tags.md).

```
  Tag Types
  +-- Bool  -- 1-bit on/off
  +-- Int   -- 16-bit signed
  +-- Dint  -- 32-bit signed
  +-- Real  -- 32-bit float
  +-- Word  -- 16-bit unsigned
  +-- Char  -- text string
```

### How tags get their name

Tags get their name three ways:

1. **Inferred from the assignment target** — `Button = Bool()` creates a tag named `Button`.
2. **From `UDT` class annotations** — field names in a `UDT` subclass become part of the tag names automatically (covered in [Lesson 9](structured-tags.md)).
3. **From an explicit string** — `Bool("Y001")` creates a tag named `Y001`, useful when the PLC address doesn't match your Python variable name.

If both an inferred and explicit name exist and differ, the explicit name wins and a warning is emitted.

PLC tags use PascalCase by convention, matching ladder logic naming.

## Retentive vs non-retentive

When a PLC goes through a STOP→RUN cycle (like a reboot), **retentive** tags keep their values and **non-retentive** tags reset to defaults. There's no Python analog. Every Python variable is "retentive" until the process exits.

Bool tags are non-retentive by default, so your outputs start in a known safe state. Int, Real, and others are retentive, so your production counter doesn't reset to zero every time someone power-cycles the machine. A tag with a default, such as `Int(default=70)`, is not retentive. It goes back to 70 on each STOP→RUN. This matters because a control engineer's first question about any tag is "what happens on power-up?"

## Setting values from outside the program

The program (your rungs) reads and writes tags through instructions. But you also need to set values from *outside* the program, the way an operator would type a setpoint into an HMI. In pyrung, that's `with PLC(logic) as plc:`. Inside it, you read and write tag values and call `plc.step()` or `plc.run()` to execute scans.

```python
from pyrung import Bool, Int, Program, rung, PLC, out

ConveyorSpeed = Int()
SpeedLimit    = Int()
OverSpeed     = Bool()

with Program() as logic:
    with rung(ConveyorSpeed > SpeedLimit):
        out(OverSpeed)

with PLC(logic) as plc:
    SpeedLimit.value = 500             # Like typing into a dataview
    ConveyorSpeed.value = 300
    plc.step()
    assert OverSpeed.value is False

    ConveyorSpeed.value = 600          # Speed exceeds limit
    plc.step()
    assert OverSpeed.value is True     # Program reacts on the next scan
```

`ConveyorSpeed.value = 600` happens outside the program, before the scan. The program sees the new value when it runs and reacts accordingly. An operator has the same relationship with a real PLC. They set inputs and parameters, and the logic does the rest.

## Exercise

Add a `BoxWeight` (Real) tag and a `WeightLimit` (Real). Write a rung that energizes a `HeavyBox` alarm when weight exceeds the limit. Test with values below and above the threshold. Then test the boundary: what happens when `BoxWeight` exactly equals `WeightLimit`? Does your rung use `>` or `>=`? Make sure it does what you intend. In a real plant, that boundary is the difference between a nuisance alarm and a missed overweight.

---

The motor turns on and off with the button, but in a real factory you press Start and walk away. The motor needs to stay running after you release the button. That's latch and reset.

!!! info "Also known as..."

    `Bool` tags are called control relays, `C` bits, or `X`/`Y` for I/O. `Int` is a 16-bit signed type almost everywhere. `Real` is a 32-bit float. "Retentive" is universal. It's a tag's ability to survive a power cycle or STOP→RUN transition.
