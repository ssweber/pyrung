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

`why()` walks backward from a tag to the inputs and explains the value that the tag has now. It needs no scan history. From a tag dump, it shows [what holds the value now](#from-a-tag-dump). When the PLC has scan history, it shows [how the value got there](#with-scan-history).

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

The `roots` line names the inputs to check. The rung that stores the tag comes next, and the rungs that explain its contacts follow. Each step shows `rN: instruction(tag) -- contacts`. A True Bool shows as just the tag name. A False Bool shows as `TagName(False)`. Tags with choices show the label (`State(IDLE)`). Other non-Bool tags show the raw value (`SizeReading(185)`).

Steps marked `*` are where something NOT happening keeps the tag in its current state. `blocked` means a contact is preventing the rung from firing. If that contact changed, the result would change.

A step marked `*` can also be a rung that is on:

- `waiting` means that the rung has not changed the tag yet. A drum waits for its last step, a debounce for its time and a shift for its clock. A one-shot waits until its rung turns off and on again.
- `overwritten` means that a later rung replaced the value in the same scan.

This timer drum is on its first step. `DrumDone` turns on after the last one:

```
CycleLamp = False  [why]
  roots: Go, Reset(False)
  r2: out(CycleLamp) -- DrumDone(False)
 *r1: time_drum(DrumDone), waiting -- Go, reads DrumStep(1), Reset(False), DrumTime(10)
```

`why()` works in both directions with the same call and the same format. It answers "why is this ON?" and "why is this OFF?". When only blocked rungs explain the value, the per-rung detail collapses to a summary. This is a state machine that has waited in `IDLE` since power-on:

```
State = IDLE  [why]
  roots: CmdStart(False), Fault(False)
  no writer is firing now (3 blocked): r1, r3, r4
```

### Copied and calculated values

`why()` also follows a value back to the tags that the rung read to store it:

```python
A    = Int(external=True)
B    = Int()
C    = Int()
Go   = Bool(external=True)
Lamp = Bool()

with Program() as logic:
    with rung():
        copy(A, B)
    with rung(Go):
        math(B + 1, C)
    with rung(B > 3):
        out(Lamp)

plc = PLC(logic)
plc.patch({"A": 5, "Go": True})
plc.step()
plc.why(C)
```

```
C = 6  [why]
  roots: Go, A(5)
  r2: math(C) -- Go, reads B(5)
  r1: copy(B) -- reads A(5)
```

`reads` lists the tags that the rung read to work out the value. They come after the contacts. What a rung reads depends on its instruction:

- A copy or a calculation reads its operands.
- A copy through a pointer reads the pointer and the element that it picks.
- A block copy reads the element at the same position.
- A timer or counter reads its preset, its accumulator and its reset.

Two steps need other words:

- `no condition` marks a rung with nothing on its rail that stores a constant or turns on a coil.
- `reads N before the write` marks a rung that reads the tag it writes, as `math(N + 1, N)` does.

A list shows its first eight names and counts the rest. An answer of more than 12 steps prints only the rungs on the shortest way to each root, and counts the others. The object that `why()` returns has every step in `steps`. Each step has its sources in `reads`.

### With scan history

`why()` finds the last rung that stored each value, and shows what it read in that scan. That rung counts even when the tag already had the value. Turn `Go` off and set `A` to 7. `C` keeps its 6:

```
C = 6  [why]
  roots: Go at scan 1, A(5) at scan 1
  r2: math(C) at scan 1, off now -- Go, reads B(5)
  r1: copy(B) at scan 1 -- reads A(5)
```

`at scan 1` marks a value or a rung from an earlier scan. `off now` marks a rung that stored the value and has turned off since.

`cause()` and `why()` answer different questions. [`cause()`](analysis-causal.md#recorded-cause-what-caused-this) explains the last change of a tag. `why()` explains its present value, and also shows what blocks a change now.

A line under the roots says what the answer leaves out:

- `earlier counts are not shown: Box_Acc`: the counter had counted before. The answer shows only the last count, and other inputs can have made the ones before it. You see the same line for a total such as `math(Total + A, Total)`.
- `not followed further back: State`: a sequence went round more often than the answer shows.

A patch or a force can set a tag that rungs also write. The root then reads `Step(2) set by a patch or a force at scan 3`.

The trail can reach the start of the history. A PLC that started from a dump, or a tag that kept its value over a restart, has a past that no scan shows. The answer then says `unchanged since before the recorded scans: B(5)`.

A long run is recorded as a few saved states, and `why()` must step the scans between them again. When that takes too many scans, `why()` answers as it does from a tag dump. The last line then tells you that `cause()` looks back further.

`why()` runs the program's rungs again for the scans that it shows. A function that your program calls with `run_function()` runs again too.

### From a tag dump

A dump shows the last value of each tag, and not how the value got there. So `why()` answers a different question: what holds this value now? It steps a throwaway copy of the PLC from the dump. The rungs that store the value again on each scan hold it. The PLC itself does not change. A PLC in STOP gets the same kind of answer, and it stays in STOP.

Take a motor with an auxiliary relay:

```python
Start = Bool(external=True)
Stop  = Bool(external=True)
Motor = Bool()
Aux   = Bool()

with Program() as logic:
    with rung(Or(Start, Aux), ~Stop):
        out(Motor)
    with rung(Motor):
        out(Aux)

tags = {"Motor": True, "Aux": True}
plc = PLC(logic, initial_state=SystemState().with_tags(tags))
plc.why(Motor)
```

```
Motor = True  [why]
  roots: Stop(False)
  could have turned it on: Start
  r1: out(Motor) -- Aux, Stop(False)
  r2: out(Aux) -- Motor
```

The two rungs hold each other on, and `Stop` would break the loop. No input holds the motor on by itself. The `could have` line therefore names the inputs that can have started it. It lists the nearest input first. An input on this line may have done nothing. `Level (as it was then)` on this line means that another value of `Level` can have started it. The roots show its present value.

A latch whose set rung is off gets the same line. No rung is storing it, so it keeps its value:

```
Motor = True  [why]
  roots: Stop(False) blocks reset
  could have turned it on: Start
  no rung is storing it now, so it keeps its value
 *r2: reset(Motor) -- blocked Stop(False)
```

More than four inputs would not tell you where to look. The answer then names the rungs that can store the value, with what each of them needs. This is the state of a machine that can be aborted, stopped or reset by many commands:

```
StateCurrent = ABORTED  [why]
  no rung is storing it now, so it keeps its value
  can be set by:
    sm_copy_or_jump_state r10: copy(StateRequested, StateCurrent) -- needs StateEnableYes == 1, StateRequested == ABORTED
```

A rung under `can be set by` may not be the one that did it. For an `out()` that stored False, `off unless` lists what its rung needs to be on. The answer shows up to four such rungs and counts the rest. It also names rungs when the program does not say which inputs matter, as with a value read through a pointer or received from another PLC.

When the inputs hold the value by themselves, there is no `could have` line. Another input may still have stored the same value first.

An input can change just before the dump. The rungs have then not caught up, and the first line says what the next scan stores, as in `the next scan stores Lamp = False`.

The tags of a pyrung PLC do not hold the clocks, the scan counter or the date. A contact on one of them reads `sys.clock_1s (not in the dump)`, and the answer does not say whether it was on. A rung with such a contact may have changed another tag just before the dump. A rung that reads that tag shows `X(5) (may have been different)`.

`why()` uses these values when you give them. Put `sys.clock_1s` or `rtc.hour` in the dump, or call `set_rtc()` for the date and time before you ask. `load_snapshot()` leaves out a clock that is off, unless you pass `skip_default=False`.

`why()` steps the copy up to four times. A function that your program calls with `run_function()` runs each time.

### Multiple tags

Pass multiple tags to get one unified explanation:

```python
plc.why(FaultAlarm, MotorStall, CoolingPumpOff)
```

When tags share upstream structure (common in fault cascades), the walk merges at shared internal tags and returns one explanation.

### Confidence

The object that `why()` returns has a `confidence`. It is 1.0 when every path in the answer ends at an input, a constant or a value that the tag has had since power-on. Otherwise it is 1 divided by the number of inputs that could have set the value, and at most 0.5. `ambiguous_roots` holds those inputs, also when the answer names rungs instead. From a dump, 1.0 means that the roots hold the value now.

`why()` doesn't distinguish triggers from enablers. It reports every contributing contact equally. If you have scan history, [`cause()`](analysis-causal.md#recorded-cause-what-caused-this) shows which contact changed.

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
