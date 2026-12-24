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

`why()` shows every rung that writes a tag, whole, with the value that each contact read. Then it shows the rungs that lead to those, back to the inputs. This conveyor is down:

```python
from pyrung import (
    And, Bool, Counter, Int, PLC, Program, SystemState,
    copy, count_up, forloop, latch, math, out, reset, rung, system,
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
  off r4: out(ConveyorMotor) -- *Running(False), *EstopOK(False)
  on  r3: reset(Running) -- ~EstopOK(False)
  off r1: latch(Running) -- *StartBtn(False), Auto(True)
  off r2: reset(Running) -- *~StopBtn(True)
```

`EstopOK` is off. It opens rung 4, and it turns on the reset in rung 3.

Each line starts with the state of the rung:

- `on` and `off` say whether the rung had power.
- `not run` marks a rung that the scan did not reach, such as one in a subroutine that no rung called. The line shows the values after the scan.
- `?` marks a rung whose state a tag dump cannot show. See [Clocks and tag dumps](#clocks-and-tag-dumps).

The instructions that write the tag come next, and the contacts follow the `--`. The value in brackets is the tag's value. `*` marks a contact that passes no power, so `*~StopBtn(True)` is a normally closed contact that is open. A tag with choices shows its label, as in `State(IDLE)`. `and 5 more` after an instruction counts the other instructions of the rung.

`why()` does not judge which rung matters. Read the rungs as you would read them on the CLICK screen.

### Counters, timers and other boxes

A box shows each of its pins with the pin's own contacts. `reads` lists the values that the text of the box does not show, such as the count:

```python
Part  = Bool(external=True)
Clear = Bool(external=True)
Full  = Bool()
Box   = Counter()

with Program() as logic:
    with rung(Part):
        count_up(Box, preset=3).reset(Clear)
    with rung(Box.Done):
        out(Full)

plc = PLC(logic)
for part in (True, False, True, False):
    plc.patch({Part: part})
    plc.step()
print(plc.why(Full))
```

```
Full = False  [why]
  (* = passes no power)
  off r2: out(Full) -- *Box.Done(False)
  off r1: count_up(Box, preset=3) -- *Part(False); reset: *Clear(False); reads Box.Acc(2)
  to trace back: Part (since scan 4)
```

### Copied and calculated values

`why()` also goes on to the tags that a copy or a calculation read:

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
print(plc.why(C))
```

```
C = 6  [why]
  on  r2: math((B(5) + 1), C) -- Go(True)
  on  r1: copy(A(5), B) -- no condition
  to trace back: C (since scan 1), Go (since scan 1), B (since scan 1), A (since scan 1)
```

### How the value came about

`why()` shows one scan. Its last line names the earlier scans to look at next. Turn `Go` off and change `A`, and `C` keeps its 6:

```python
plc.patch({A: 7, Go: False})
plc.step()
print(plc.why(C))
```

```
C = 6  [why]
  (* = passes no power)
  off r2: math((B(7) + 1), C) -- *Go(False)
  on  r1: copy(A(7), B) -- no condition
  to trace back: C (since scan 1), Go (since scan 2), A (since scan 2)
```

`C` has had its 6 since scan 1, so `plc.cause(C, scan=1)` shows what stored it. The line starts with the tag that you asked about. The others follow, the last change first:

- each contact that gives a rung its power, and each contact that keeps a rung off
- every contact of a pin, such as a reset
- each value that an instruction with power read, such as `A` in `copy(A, B)`

After eight tags, the line counts the rest. It leaves out a tag that has not changed since the oldest scan in the history. After a long run, it also leaves out the other tags whose scan is unknown. A PLC that starts from a tag dump has no earlier scans, so the line is missing until you run a scan.

After a long run the line can read `C (cause(C))`. pyrung [did not record](runner.md#history) every scan of that run, so `why()` cannot name the scan. `plc.cause(C)` steps those scans again and shows the last change. It returns `None` if `C` never changed, and raises `UnrecordedScansError` if it would have to step more than 250,000 scans.

[`cause()`](analysis-causal.md#recorded-cause-what-changed) reads the scan history. It shows what differed in the scan that changed `C`. Turn `Go` on again, and ask:

```python
plc.patch({Go: True})
plc.step()
print(plc.cause(C))
```

```
C 6->8 at scan 3  [cause]
  from outside the program: Go False->True
  on  r2: math((B(7) + 1), C) -- Go(False->True)    [was off]
        same in scan 2: B (since scan 2)
```

`plc.cause(B, scan=2)` then shows how `B` became 7.

The data of a `why()` answer names the scan for every tag that a rung read:

```python
for entry in plc.why(C).to_dict()["rungs"]:
    print(entry["label"], entry["crumbs"])
```

```
r2 {'Go': {'scan': 3, 'kind': 'changed'}, 'B': {'scan': 2, 'kind': 'same'}}
r1 {'A': {'scan': 2, 'kind': 'same'}}
```

`crumbs` has an entry for each tag that the rung read. `scan` is the scan that set the value. `kind` is `changed` if that is the scan that the answer shows, and otherwise `same`. Each entry in `effects` has the `crumb` of a tag that you asked about.

The number of the scan can also be `0` or `None`:

- `0` means that the tag got its value before the oldest scan in the history. In a PLC that starts from a tag dump, that is so for every value of the dump.
- `None` means that `why()` cannot name a scan. These are the usual reasons:
    - The tag is a clock.
    - A rung replaced the value before the scan ended, or stored another value for a moment in a scan since then.
    - No rung names the tag as an input. The count of a timer or a counter is the usual case. The history does not record each write to such a tag, so its crumb on a rung becomes `None` soon after the tag last changed. Ask about the tag itself: `plc.why(Box.Acc)` names the scan in `effects`, and `plc.cause(Box.Acc)` shows it.
    - After a long run, scans without a record lie in between. Call `cause()` once about any tag, without `scan`. Then ask `why()` again.

A rung can store a value in a tag and then read it again. That second read can have [a crumb of its own](analysis-causal.md#read-the-answer-as-data).

### Which scan it reads

`why()` steps the last scan of the PLC again, on a throwaway copy. A PLC that starts from a tag dump has run no scan. `why()` then steps one on a copy that starts from the dump. Your PLC does not change.

`why()` cannot repeat a scan of a PLC that you built from a list of rungs, or of a new PLC that starts from another PLC's state. The answer then says so, and shows the rungs with the present values.

### An earlier scan

Name a scan to see the rungs as they ran then. This goes on with `C`, `Go` and `A` from the example above. `Go` was still on in scan 1:

```python
print(plc.why(C, scan=1))
```

```
C = 6 at scan 1  [why]
  on  r2: math((B(5) + 1), C) -- Go(True)
  on  r1: copy(A(5), B) -- no condition
  to trace back: C (since scan 1), Go (since scan 1), B (since scan 1), A (since scan 1)
```

The answer is the one that `why(C)` gave right after scan 1. The values, the forces and the clock are those of that scan.

`why()` runs a scan again from the values before it, so it needs those in the history. A new PLC keeps them for every scan from scan 1 on. A PLC with a `history` limit drops its oldest scans. If you ask for a scan that `why()` cannot show, it raises a `ValueError` that names the scans you can ask for. After a restart from STOP, the history starts again at scan 1.

### Loops

`why()` shows a loop as CLICK draws it. The `forloop()` has a line of its own, and so does each instruction directly in its body:

```python
Sum  = Int()
Last = Int()

with Program() as logic:
    with rung(), forloop(3):
        math(Sum + 1, Sum)
        copy(Sum, Last)

plc = PLC(logic)
plc.step()
print(plc.why(Last))
```

```
Last = 3  [why]
  on  r1: forloop(3) -- no condition
  on  r1: math((Sum(2) + 1), Sum) -- no condition
  on  r1: copy(Sum(3), Last) -- no condition
  to trace back: Last (since scan 1), Sum (since scan 1)
```

All lines of a loop have the number of the rung that holds it. Each line shows the last pass that reached it.

### Clocks and tag dumps

A tag dump from pyrung does not hold the clocks, the scan counter or the date. `why()` marks what depends on them:

```python
Beacon = Bool()

with Program() as logic:
    with rung(Go, system.sys.clock_1s):
        out(Beacon)

plc = PLC(logic, initial_state=SystemState().with_tags({"Go": True}))
print(plc.why(Beacon))
```

```
Beacon = False, depends on a value not in the dump  [why]
  (? = cannot tell)
  ?   r1: out(Beacon) -- Go(True), ?sys.clock_1s(not in the dump)
```

To get a certain answer, put `sys.clock_1s` or `rtc.hour` in the dump, or call `set_rtc()` for the date and time. `load_snapshot()` leaves out a clock that is off, unless you pass `skip_default=False`.

The PLC runs the clock bits and the scan counter itself from its first scan. If the dump holds a whole date and time, `rtc.*` starts at that time and runs on.

An input can change just before the dump, so that the rungs have not used it yet. The answer then has a line such as `these values do not last: one scan from them stores Lamp = False`.

### Multiple tags

Pass several tags to get one answer. A rung that leads to more than one of them shows once:

```python
plc.why(FaultAlarm, MotorStall, CoolingPumpOff)
```

### Long answers

The text shows at most 15 rungs, with those that write your tag first. The last line counts the others and names what they lead to. The text also shortens a long row of contacts, and puts the contacts that decide it first.

The object that `why()` returns holds everything. `rungs` lists every rung with its source line, power, contacts and pins, and `to_dict()` returns the same as JSON data:

```python
answer = plc.why(ConveyorMotor)
for rung in answer.rungs:
    print(rung.label, rung.powered, [contact.text for contact in rung.contacts()])
```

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
  off r4: out(ConveyorMotor) -- *Running(False), EstopOK(True)
  off r1: latch(Running) -- *StartBtn(False), Auto(True)
  off r2: reset(Running) -- *~StopBtn(True)
  off r3: reset(Running) -- *~EstopOK(True)
  to trace back: EstopOK (since scan 1)
```

The E-stop no longer holds the conveyor, and `StartBtn` is what remains. Work in this loop: load the dump, call `why()`, force a tag, step, and call `why()` again.

When you force a tag that a rung writes, the answer also says that the scan discards those writes:

```
Y001 = False  [why]
  Y001 is forced False: the scan discards every rung write to it
  on  r1: out(Y001) -- X001(True)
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

`why` takes space-separated tag names. Add `@12` behind a tag to see scan 12. `how` takes one or more conditions separated by commas, then optionally `avoid` and more conditions.

```
> why Alarm_Horn
> why FaultAlarm MotorStall
> why FaultAlarm@12
> how StateCurrent == 6
> how Running
```

## Next steps

- [Program Structure](analysis-structure.md) — DataView and simplified forms
- [Ladder Lints](ladder-lints.md) — static checks for ladder logic
- [Cause & Effect](analysis-causal.md) — `cause()` and `effect()` over scan history
- [Test Coverage](analysis-coverage.md) — cold rungs, stranded bits, pytest plugin
- [Testing Guide](testing.md) — forces as fixtures, forking, monitors, breakpoints
