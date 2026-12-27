# Diagnosis

My machine is down. What's wrong?

`why()` tells you what's blocking. It needs the program and a snapshot, which is a tag dump from the faulted machine. It needs no scan history, no test suite and no workflow change.

See also: [Program Structure](analysis-structure.md) (static analysis), [Causes and recovery](analysis-causal.md) (richer results with scan history), [Test Coverage](analysis-coverage.md) (test suite surveys).

## Loading a snapshot

The starting point is a tag dump. For CLICK PLCs, export via **PLC > Read Data from PLC > All > Save** in CLICK Programming Software, then load with `TagMap.load_snapshot()`:

```python
state = mapping.load_snapshot("data.csv")
plc = PLC(logic, initial_state=state)
```

In a project generated from CLICK, pass `blocks=blocks` (exported beside `mapping`) so plain nicknamed addresses are seeded as well. See [Loading PLC state](../dialects/click.md#loading-plc-state) for the full CLICK workflow and for the TXT addresses that `load_snapshot()` may skip. For other targets, build the state directly:

```python
from pyrung import SystemState

plc = PLC(logic, initial_state=SystemState().with_tags(tags))
```

## `why()` — what's blocking this?

`why()` shows every rung that writes a tag, whole, with the value that each contact read. Then it shows the rungs that lead to those, back to the inputs. This conveyor is down:

```python
from pyrung import (
    And, Bool, Int, PLC, Program, SystemState,
    copy, latch, math, out, reset, rung,
)

StartBtn    = Bool(external=True)
Auto        = Bool(external=True)
StopBtn     = Bool(external=True)
EstopOK     = Bool(external=True)
Running     = Bool()
ConveyorMotor = Bool()

with Program() as logic:
    with rung(And(StartBtn, Auto)):
        latch(Running)
    with rung(~StopBtn):
        reset(Running)
    with rung(~EstopOK):
        reset(Running)
    with rung(And(Running, EstopOK)):
        out(ConveyorMotor)

tags = {"StartBtn": False, "Auto": True, "StopBtn": True,
        "EstopOK": False, "Running": False, "ConveyorMotor": False}

plc = PLC(logic, initial_state=SystemState().with_tags(tags))
print(plc.why(ConveyorMotor))
```

```
ConveyorMotor = False  [why]
  (* = passes no power)
  off r4: out(ConveyorMotor) -- *Running(False), *EstopOK(False)    [writes ConveyorMotor]
  on  r3: reset(Running) -- ~EstopOK(False)    [for *Running in r4]
  off r1: latch(Running) -- *StartBtn(False), Auto(True)    [for *Running in r4]
  off r2: reset(Running) -- *~StopBtn(True)    [for *Running in r4]
```

`EstopOK` is off. It opens rung 4, and it turns on the reset in rung 3.

Each line starts with the state of the rung. `on` and `off` say whether it had power, and `not run` marks a rung that the scan did not reach. The instructions come next, then the contacts with their values. `*` marks a contact that passes no power, so `*~StopBtn(True)` is a normally closed contact that is open.

The brackets at the end say why the rung is in the answer. `for *Running in r4` means that rung 4 has a contact on `Running` that passes no power. To find what holds rung 4 off, read the rungs with that `*` first.

`why()` does not judge which rung matters. Read the rungs as you would read them on the CLICK screen.

`why()` follows copied and calculated values back too, and it shows the pins of a counter or a timer. Pass several tags to get one answer about all of them:

```python
plc.why(FaultAlarm, MotorStall, CoolingPumpOff)
```

A long answer prints the first 15 rungs. `rungs` holds all of them, and `to_dict()` returns the answer as JSON data.

### How the value came about

`why()` shows one scan. Its last line names the earlier scans to look at next:

```python
A    = Int(external=True)
B    = Int()
C    = Int()
Go   = Bool(external=True)

with Program() as logic:
    with rung():
        copy(A, B)
    with rung(Go):
        math(B + 1, C)

plc = PLC(logic)
plc.step()
plc.patch({A: 5, Go: True})
plc.step()
plc.patch({A: 7, Go: False})
plc.step()
print(plc.why(C))
```

```
C = 6  [why]
  (* = passes no power)
  off r2: math((B(7) + 1), C) -- *Go(False)    [writes C]
  on  r1: copy(A(7), B) -- no condition    [for B in r2]
  to trace back: C (since scan 2), Go (since scan 3), A (since scan 3)
```

`C` has had its 6 since scan 2, so ask [`cause()`](analysis-causal.md#recorded-cause-what-changed) what happened there:

```python
print(plc.cause(C, scan=2))
```

```
C 0->6 at scan 2  [cause]
  from outside the program: Go False->True, A 0->5
  on  r2: math((B(0->5) + 1), C) -- Go(False->True)    [was off]
  on  r1: copy(A(0->5), B) -- no condition
```

A PLC that starts from a tag dump has no earlier scans, so there is nothing to trace back until you run one.

### An earlier scan

`why(C, scan=2)` shows the rungs as they ran in scan 2. It works for the scans that the [history](runner.md#history) holds.

### Clocks and tag dumps

A `?` marks a rung that `why()` cannot judge, because it reads a clock or a date that the dump does not hold:

```
Beacon = False, depends on a value not in the dump  [why]
  (? = cannot tell)
  ?   r1: out(Beacon) -- Go(True), ?sys.clock_1s(not in the dump)    [writes Beacon]
```

To get an answer, add `sys.clock_1s` to the dump, or call `set_rtc()` for the date and time. Load a CLICK dump with `load_snapshot(..., skip_default=False)`, because it leaves out a clock that is off otherwise.

## Force and re-query

`why()` reads the current state each time you call it. Use `force()` to try a field change. On the conveyor from the first example:

```python
plc.force(EstopOK, True)
plc.step()
print(plc.why(ConveyorMotor))
```

```
ConveyorMotor = False  [why]
  EstopOK is forced True
  (* = passes no power)
  off r4: out(ConveyorMotor) -- *Running(False), EstopOK(True)    [writes ConveyorMotor]
  off r1: latch(Running) -- *StartBtn(False), Auto(True)    [for *Running in r4]
  off r2: reset(Running) -- *~StopBtn(True)    [for *Running in r4]
  off r3: reset(Running) -- *~EstopOK(True)    [for *Running in r4]
  to trace back: EstopOK (since scan 1)
```

The E-stop no longer holds the conveyor, and `StartBtn` is what remains. Work in this loop: load the dump, call `why()`, force a tag, step, and call `why()` again.

## In a debug session

`why` takes space-separated tag names. Add `@12` behind a tag to see scan 12.

```
> why Alarm_Horn
> why FaultAlarm MotorStall
> why FaultAlarm@12
```

## Next steps

- [Program Structure](analysis-structure.md) — DataView and simplified forms
- [Ladder Lints](ladder-lints.md) — static checks for ladder logic
- [Causes and recovery](analysis-causal.md) — `cause()` and `recovers()` over scan history
- [Test Coverage](analysis-coverage.md) — cold rungs, stranded bits, pytest plugin
- [Testing Guide](testing.md) — forces as fixtures, forking, monitors, breakpoints
