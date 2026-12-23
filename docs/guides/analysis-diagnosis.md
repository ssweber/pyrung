# Diagnosis

My machine is down. What's wrong? And once I know, how do I get it running again?

These tools need the program and a snapshot, which is a tag dump from the faulted machine. They need no scan history, no test suite and no workflow change. `why()` tells you what's blocking. `how()` tells you the steps to reach your target state.

See also: [Program Structure](analysis-structure.md) (static analysis), [Cause & Effect](analysis-causal.md) (richer results with scan history), [Test Coverage](analysis-coverage.md) (test suite surveys).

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

`why()` says why a tag has the value that it has now. It reads one scan, and shows what each rung that writes the tag did in it. Then it goes on from the tags that those rungs read, back to the inputs.

```python
from pyrung import Bool, And, PLC, Program, SystemState, rung, out, latch, reset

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

tags = {"StartBtn": True, "Auto": True, "StopBtn": True,
        "EstopOK": True, "Running": True, "ConveyorMotor": True}

plc = PLC(logic, initial_state=SystemState().with_tags(tags))
plc.why(ConveyorMotor)
```

```
ConveyorMotor = True  [why]
  roots: StartBtn, Auto, EstopOK, StopBtn blocks reset
  r4: out(ConveyorMotor) -- Running, EstopOK
  r1: latch(Running) -- StartBtn, Auto
 *r2: reset(Running) -- blocked StopBtn
 *r3: reset(Running) -- blocked EstopOK
```

The `roots` line names the inputs to check. The rung that stored the tag comes next, and the rungs that explain its contacts follow. Each step shows `rN: instruction(tag) -- contacts`. A True Bool shows as just the tag name. A False Bool shows as `TagName(False)`. Tags with choices show the label (`State(IDLE)`). Other non-Bool tags show the raw value (`SizeReading(185)`).

A step marked `*` did not store the value. `blocked` names the contacts that keep its rung off. If they changed, the rung would store something else.

Some steps have a word after the instruction:

- `waiting`: the rung is on, but has not changed the tag yet. A drum waits for its last step, a debounce for its time and a shift for its clock.
- `overwritten`: a later rung replaced the value in the same scan.
- `not reached`: the scan ended, or the subroutine returned, before this rung.
- `stores elsewhere`: the pointer of the rung picks another tag now.

This timer drum is on its first step. `DrumDone` turns on after the last one:

```
CycleLamp = False  [why]
  roots: Go, Reset(False) blocks reset
  r2: out(CycleLamp) -- DrumDone(False)
  r1: time_drum(DrumDone), waiting -- Go, reads DrumStep(1), Reset(False), DrumTime(10)
```

### Which scan it reads

`why()` runs the last scan of the PLC again, on a throwaway copy. Every line says what happened in that scan. A PLC that starts from a tag dump has run no scan, so `why()` runs one on a copy that starts from the dump. The PLC itself does not change, and a PLC in STOP stays in STOP. `why()` can also run the functions that your program calls with `run_function()`, and from a tag dump it can run them several times. If a function returns another result than it did in the real scan, the lines show the new result.

One scan does not show how a value came about earlier. [`cause()`](analysis-causal.md#recorded-cause-what-caused-this) does. It reads the scan history and explains the last change of a tag.

If a function of your program raises an error, `why()` cannot run the scan. The first line then says that `why()` reads the rungs with the present values.

### Copied and calculated values

`why()` also follows a value back to the tags that the rung read to store it:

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
plc.patch({A: 5, Go: True})
plc.step()
plc.why(C)
```

```
C = 6  [why]
  roots: Go, A(5)
  r2: math(C) -- Go, reads B(5)
  r1: copy(B) -- reads A(5)
```

`reads` comes after the contacts. It lists the tags that the instruction read, such as the source of a copy or the preset of a timer. `reads N before the write` marks a rung that reads the tag it writes, as `math(N + 1, N)` does. `no condition` marks a rung with nothing on its rail.

### Values that no rung stores now

Turn `Go` off and set `A` to 7. `C` keeps its 6:

```
C = 6  [why]
  roots: Go(False)
  could have set it: Go (r2), A (r1)
  no rung is storing it now, so it keeps its value
 *r2: math(C) -- blocked Go(False)
```

The `could have` line names the inputs that can have set the value, each with the rung that reads it. An input on this line may have done nothing.

Rungs that hold each other on get the same line. This motor has an auxiliary relay:

```python
with Program() as logic:
    with rung(Or(Start, Aux), ~Stop):
        out(Motor)
    with rung(Motor):
        out(Aux)
```

```
Motor = True  [why]
  roots: Stop(False)
  could have turned it on: Start (r1)
  r1: out(Motor) -- Aux, Stop(False)
  r2: out(Aux) -- Motor
```

When there are too many inputs for one line, `can be set by` names up to four rungs instead, with what each one needs. It also names rungs when the program does not say which inputs matter, as with a value read through a pointer. This is the first part of an answer about a state machine:

```
StateCurrent = ABORTED  [why]
  roots: CmdChgRequest(False), CmdReset(False), CmdStart(False), CmdStop(False), CmdHold(False), CmdUnhold(False), CmdSuspend(False), CmdUnsuspend(False), and 3 more
  no rung is storing it now, so it keeps its value
  can be set by:
    sm_copy_or_jump_state r10: copy(StateRequested, StateCurrent) -- needs StateEnableYes == 1, StateRequested == ABORTED
```

A rung in this list may not be the one that did it.

Other lines say what one scan cannot show:

- `earlier counts are not shown: Box_Acc(3)`: earlier scans made a part of the count or the total.
- `a rung read what an earlier scan stored: C(8)`: a rung read the tag before another rung changed it.

### Rungs that are only counted

A rung that is off and cannot matter now gets no step. The answer counts it and prints its number:

- `2 more rungs wait for another value of Step: r2, r3`: these rungs need another step of the sequence.
- `1 more rung would store the same value in Fault: r1`.

An answer has at most about 15 lines. The tag that you asked about comes first. The last line then counts the rungs that did not fit, as in `and 57 more rungs about StateRequested, CtrlCmd`. The object that `why()` returns has every rung in `steps`.

### Clocks and tag dumps

A tag dump from pyrung does not hold the clocks, the scan counter or the date. The answer does not guess them:

```
Beacon = False  [why]
  r1: out(Beacon) -- sys.clock_1s (not in the dump)
```

A rung that such a contact may turn on or skip shows `may be on`. A tag that the rung may have changed shows `X(5) (may have been different)`. To get a certain answer, put `sys.clock_1s` or `rtc.hour` in the dump, or call `set_rtc()` before you ask. `load_snapshot()` leaves out a clock that is off, unless you pass `skip_default=False`.

An input can change just before the dump. The first line then says what the rungs do with it, as in `these values do not last: one scan from them stores Lamp = False`.

### Multiple tags

Pass multiple tags to get one unified explanation:

```python
plc.why(FaultAlarm, MotorStall, CoolingPumpOff)
```

When tags share upstream structure (common in fault cascades), the walk merges at shared internal tags and returns one explanation.

### Confidence

The object that `why()` returns has a `confidence`. It is 1.0 when every path in the answer ends at an input or a constant. Otherwise it is 1 divided by the number of inputs that could have set the value, and at most 0.5. `ambiguous_roots` holds those inputs. `held` holds each value that no rung stores now, with the rungs that can have set it.

`why()` doesn't tell the contact that changed from the ones that were already on. If you have scan history, [`cause()`](analysis-causal.md#recorded-cause-what-caused-this) shows which contact changed.

## Force and re-query

`why()` reads the current state each time you call it. Change the state and you get a new answer. Use `force()` to test hypotheses:

```python
plc.why(ConveyorMotor)    # "blocked EstopOK" — is that the only problem?
plc.force(EstopOK, True)
plc.step()
plc.why(ConveyorMotor)    # updated explanation with EstopOK forced True
```

The core interactive workflow is a loop: load the dump, call `why()`, force a tag, call `why()` again. Each force simulates a field change. Each `why()` shows what remains.

`why()` names the forces in its answer. A forced input reads `roots: EstopOK forced`. A forced tag with rungs gets its own line. The rungs below it show what the logic is doing:

```
Y001 = False  [why]
  Y001 is forced False: the scan discards every rung write to it
  roots: Y001(False) forced
  r1: out(Y001) -- X001
```

## `how()` — how do I reach a target state?

!!! note "Experimental"

    `how()` is experimental. When it finds a path, the path is a real recording you can replay. On real programs it sometimes stops without one, and it can take a minute. `Stopped` is not a proof that no path exists. See the headline meanings below.

    `how()` returns a path it has checked, not necessarily the shortest. That is what lets it wait through timer dwells and navigate multi-step machines.

`how()` drives the PLC to a target state the way an engineer would. It reads the program backward to find what needs to change, tests each command on a fork, verifies what moved, and adapts when the program pushes back. It waits through timer dwells, navigates multi-step state machines, and returns to the last good state after a regression. Use it after `why()` to turn a diagnosis into action, or on its own to answer "how do I even start this machine?"

Given a state machine with IDLE, RUNNING, and FAULTED states:

```python
plc.how(State == RUNNING)
```

```
Reached State=running in 2 scans (~20ms).

Steps:

1. Set CmdStart=True.
   Observed: State idle -> running.
```

From a faulted state, the path is longer:

```
Reached State=running in 4 scans (~40ms).

Steps:

1. Set CmdReset=True, Fault=False.
   Observed: State faulted -> idle.

2. Set CmdStart=True.
   Observed: State idle -> running.
```

The headline is deliberately specific:

- `Reached` means the returned recording ends at the target.
- `Cannot reach` means `how()` proved a conflict or physical constraint.
- `Stopped` means it could not identify another safe action. It does not call an unknown path impossible.

For a program with `send()` or `receive()`, see [how() and Modbus](../instructions/communication.md#how).

### Condition syntax

`how()` accepts one or more targets. Each is a Tag (Bool shorthand for `== True`) or a comparison. Several targets, or an `And(...)` of them, are an AND goal. `how()` reaches one state where they all hold at once.

```python
plc.how(State == RUNNING)                        # comparison
plc.how(Running)                                  # Bool shorthand — target is True
plc.how(Running, State == RUNNING)               # AND — a state where both hold
```

If the targets can't coexist, the result says `Cannot reach` and names the conflict. Examples are the same register at two values, or two states whose only writers clobber each other:

```python
plc.how(State == IDLE, State == RUNNING)         # Cannot reach: one register, two values
```

### `avoid`

`avoid X` means do not take a path that depends on X. It excludes routes, operator actions, and observed scan states that satisfy the predicate. It uses the same condition syntax:

```python
plc.how(State == RUNNING, avoid=State == FAULTED)
```

`how()` treats a momentary command as an action, not just a settled state. `avoid=C_Complete` will not *press* `C_Complete`, even though the command settles back to rest a scan later. It also excludes a path that enters an avoided state for only a moment.

`how()` does not check a Python callable on the repeated scans of a long wait. Use a condition when every scan must be constrained.

`avoid=` rejects `rise()` and `fall()`, because they are transition predicates and not states.

Pass more than one condition, as a tuple or list, for a **union of exclusions**. Each is avoided independently.

```python
plc.how(Burner, avoid=(ProdMode, MaintFault))   # avoid ProdMode OR MaintFault
```

To express a composite prohibition, write `avoid=And(A, B)`. It avoids only the combined state, not A or B on their own.

When every path is excluded the returned `Plan` stops with a reason that names the violated avoid condition(s).

If an `avoid=` callable raises, `how()` returns no plan and raises `AvoidCheckError` (from `pyrung`), with the callable's exception as its cause. A state may not have every tag yet, so read tags with `snapshot.get(name, default)`.

### The route taken

A target can have more than one route, such as two writers or an `OR` over internal coils. `how()` never asks you to choose between them. It takes a deterministic default route and tells you where it went on `Plan.route`:

```python
plan = plc.how(Burner)
print(plan)
# Reached Burner=True in 3 scans (~30ms).
# Route: ProdMode
#   For another route, pass avoid=ProdMode to how().
#
# Steps:
#
# 1. Set ProdCmd=True.
```

You already know your machine, so exclude the reported route with `avoid=` and `how()` will consider the routes that remain in the current state:

```python
plc.how(Burner, avoid=ProdMode)    # exclude production; maintenance remains
```

Any target that asks for one exact value reports its route, such as `Running == False` with two stop rungs:

```python
plc.how(Running == False, avoid=StopA)   # clear the latch via the other stop
```

## In a debug session

`why` takes space-separated tag names. `how` takes one or more conditions separated by commas, then optionally `avoid` and more conditions.

```
> why Alarm_Horn
> why FaultAlarm MotorStall
> how StateCurrent == 6
> how Running
```

## Next steps

- [Program Structure](analysis-structure.md) — DataView and simplified forms
- [Ladder Lints](ladder-lints.md) — static checks for ladder logic
- [Cause & Effect](analysis-causal.md) — `cause()` and `effect()` over scan history
- [Test Coverage](analysis-coverage.md) — cold rungs, stranded bits, pytest plugin
- [Testing Guide](testing.md) — forces as fixtures, forking, monitors, breakpoints
