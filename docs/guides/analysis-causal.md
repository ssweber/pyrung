# Cause & Effect

What happened, why, and what would happen if? These tools need the program and scan history (or projected mode).

See also: [Program Structure](analysis-structure.md) (static analysis), [Diagnosis](analysis-diagnosis.md) (snapshot-only debugging with `why()` and `how()`), [Test Coverage](analysis-coverage.md) (test suite surveys).

## Recorded cause — what changed?

```python
with Program() as logic:
    with rung(Or(StartBtn, Running), ~StopBtn):
        out(Running)
    with rung(Running, Ready):
        out(Fan)

plc = PLC(logic)
plc.step()
plc.patch({StartBtn: True})
plc.step()
plc.patch({StartBtn: False})
plc.step()
plc.patch({Ready: True})
plc.step()
print(plc.cause(Fan))
```

```
Fan False->True at scan 4  [cause]
  from outside the program: Ready False->True
  on  r2: out(Fan) -- Running(True), Ready(False->True)    [was off]
        same in scan 3: Running (since scan 2)
```

`cause()` takes the last scan that changed the tag and compares it with the scan before. It shows each rung that leads to the tag and differs between the two scans. A value that differs shows as `old->new`. The brackets say what the power of the rung was in the scan before.

`cause()` does not pick one of the differences as the cause. You know the machine, so you decide.

### Go further back

`Running` did not change in scan 4, but `Fan` needs it. The line below the rung says that it has been on since scan 2. Ask about that scan next:

```python
print(plc.cause(Running, scan=2))
```

```
Running False->True at scan 2  [cause]
  from outside the program: StartBtn False->True
  (* = passes no power)
  on  r1: out(Running) -- Or(StartBtn(False->True), *Running(False)), ~StopBtn(False)    [was off]
        same in scan 1: StopBtn (since the start)
```

If a rung is off, the line below it also names each contact that keeps it off and did not change.

Sometimes `cause()` cannot name a scan. The rungs may also have stored other values in the tag, or the history does not record that tag.

Some changes reach a rung one scan late, because a rung further down made them. The answer then says `changed in scan 5, after this rung read it: Next`. Ask about `Next` at scan 5.

A line such as `changed by a rung after this rung read it: Hmi` names no scan. In the scan before, `Hmi` got another value and a rung then put the old value back. `Hmi` ended that scan as it began, so `cause()` has no answer for it there.

A value can also come from the [physical harness](physical-harness.md). The answer then says `the physical harness stored Opened, driven by Valve (since scan 2)`. Ask about `Valve` at scan 2. The line does not name a setpoint that the feedback approaches (`approach_to=`).

`cause()` returns `None` if the tag did not change. It also returns `None` for a clock such as `sys.clock_1s`, because the PLC sets it and the history does not record it. Use [`why()`](analysis-diagnosis.md) to see why a rung is off now.

### What it does not show

- **What a change prevented.** `Go` and `Block` turn on in the same scan. `Block` keeps a second rung off, and that rung would have stored another value. The answer shows the rung that `Go` turned on, but not `Block`.
- **An input that matters, if the same value came about another way.** A rung stores the same value as in the scan before. Without the change of an input, it would have stored another one. The answer can leave out that input.
- **Which write of one rung changed.** `copy(1, M)` and a one-shot `copy(5, M)` are on the same rung. In the scan after the one-shot, `M` goes from 5 to 1. The answer shows the rung with no difference.
- **Every pass of a loop.** A rung in a `forloop()` shows its last pass, and the answer says so.
- **A scan with nothing before it.** For the first scan, `cause()` says that it cannot compare, and shows the rungs that had power.
- **A `PLC` made from a list of rungs.** `cause()` can repeat a scan only for a `PLC` made from a `Program`, so it cannot compare here either.

### Read the answer as data

`cause()` returns a `StepCause`. Its `to_dict()` has the same keys as a `why()` answer, and `mode` is `"cause"`. The text above comes from `heading` and the `lines` of each rung.

```python
rung = plc.cause(Fan).to_dict()["rungs"][0]
rung["crumbs"]
# {'Running': {'scan': 2, 'kind': 'same'}, 'Ready': {'scan': 4, 'kind': 'changed'}}
```

`crumbs` names the scan to ask about next for each tag that the rung read:

| `kind` | What happened |
|---|---|
| `changed` | The tag changed in this scan. |
| `late` | The tag changed in the scan before, after the rung had read it there. |
| `same` | The tag did not change for the rung. `scan` is the scan that set its value. |

`scan` is `0` if the tag got its value before the oldest scan in the history. It is `None` if no scan can be named. A rung can store a value in a tag and then read it again. That second read has a crumb of its own, in the `crumbs` of the contact or the `crumb` of the entry in `reads`.

[`why()`](analysis-diagnosis.md#how-the-value-came-about) has `crumbs` too. It shows one scan, so its kinds are only `changed` and `same`.

`before` holds the same rung in the scan before. If that scan did not run the rung, `ran` is `False` there, and the values are those that the scan ended with. If this scan did not run the rung, the rung itself shows the values of the scan before. `before` is `None` and `crumbs` is empty when nothing can be compared, and `not_compared` then says why.

`place` tells two calls of one subroutine apart, as in `called by r2`. `outside` lists each value that came from outside the program, with the value before it. `force_ended` lists the forces that ended between the two scans. `harness` lists each tag that the physical harness stored. For each tag that drives it, it has the scan to ask about. `0` and `None` mean the same there as in `crumbs`.

## Recorded effect — what did this cause?

```python
chain = plc.effect(StartBtn, scan=2)
```

`effect()` returns a `CausalChain`. Each of its `steps` names a rung, the change that it made, its `triggers` and its `enablers`. A **trigger** is a contact that changed and flipped the rung. An **enabler** is a contact that already had the right state.

`effect()` walks forward from `StartBtn`'s transition at scan 2. Exact replay journals follow the reads and writes in literal execution order. When that journal is unavailable, the engine checks whether the transition mattered to each downstream rung. If the rung would have evaluated the same way without it, the transition is filtered out. Only load-bearing causes propagate forward.

!!! note "Counterfactual evaluation"
    The forward walk uses counterfactual SP evaluation. It flips the cause leaf in the rung's SP tree, re-evaluates, and compares to the original result. If the outcome doesn't change, the cause was incidental, not a trigger.

## Projected cause — what *would* cause this?

Add `to=` to switch from "what happened" to "what would need to happen":

```python
with PLC(logic) as plc:
    StartBtn.value = True
    plc.step()

    # Running is now latched TRUE. How could it clear?
    chain = plc.cause(Running, to=False)

    chain.mode   # 'projected' — a reachable path exists
    # StopBtn would need to transition 0→1
```

Projected cause finds rungs that could produce the requested value, checks what conditions would need to hold, and verifies whether the required input transitions have actually been observed in recorded history. When no reachable path exists:

!!! note "Reachability rules"
    Tags that no rung writes to (inputs in the dependency graph sense — buttons, sensors, HMI commands) are always considered reachable, since their value comes from outside the ladder. Tags that the ladder *does* write to are reachable only if they've taken the needed value in recorded history. This catches the common bug ("we wrote a clear rung but never fed it the conditions to fire") without false alarms about hypothetical input sequences.

```python
chain.mode     # 'unreachable'
chain.blockers # [BlockingCondition(rung=1, blocked_contact=StopBtn,
               #   reason=BlockerReason.NO_OBSERVED_TRANSITION)]
```

The blockers explain exactly which inputs the test suite has never demonstrated. Each is either a coverage gap (write the test) or a deliberate omission (operator-only input, not testable from software).

## Projected effect — what *would* happen if...?

```python
chain = plc.effect(StartBtn, from_=False)
# What would happen if StartBtn went TRUE right now?
```

What-if analysis without mutating state.

## `assume={}` — scenario pinning

All three projected methods accept `assume=` to pin tags to specific values during analysis:

```python
plc.cause(Running, to=False, assume={"ResetReady": True})
plc.effect(StartBtn, from_=False, assume={"Guard": True})
plc.recovers(Fault, assume={"ResetBtn": True})
```

The assumed values override the state snapshot before the walker runs, and assumed tags are treated as reachable regardless of history. Three uses:

**Exploration.** REPL sweeps to discover which tests are worth writing:

```python
for tag in fault_tags:
    if not plc.recovers(tag, assume={"ResetBtn": True}):
        print(f"Reset doesn't clear {tag}")
```

**Causal assertions in tests.** Assert the ladder actually connects inputs to outputs:

```python
chain = plc.cause("Motor_Running", to=True,
                  assume={"StartBtn": True, "EStop": False})
assert not chain.steps[0].triggers  # No contact has to change.

chain = plc.cause("Motor_Running", to=True,
                  assume={"StartBtn": True, "EStop": True})
assert [each.tag_name for each in chain.steps[0].triggers] == ["EStop"]
```

**External tag reasoning.** Tags marked `external=True` normally return `True` from `recovers()` by declaration. With `assume=`, the shortcut is skipped and the analysis runs, so you can verify the recovery path works with specific inputs:

```python
assert plc.recovers("Alarm_Ack", assume={"Alarm_Ack": False})
```

`assume=` on a `readonly` tag raises `ValueError`. The tag is declared constant, so pinning it to a different value contradicts the declaration. `external` and `final` tags are fine to assume.

`assume=` requires projected mode. Using it without `to=` on `cause()` or without `from_=` on `effect()` raises `ValueError`.

## `recovers()` — can this bit clear?

```python
assert plc.recovers(Running)   # True if a clear path exists
```

Convenience predicate over `cause()`. For the diagnostic on failure, use `cause()` directly:

```python
chain = plc.cause(Running, to=False)
assert chain.mode != "unreachable", chain
```

## Next steps

- [Program Structure](analysis-structure.md) — DataView and simplified forms
- [Ladder Lints](ladder-lints.md) — static checks for ladder logic
- [Diagnosis](analysis-diagnosis.md) — snapshot-only debugging with `why()` and `how()`
- [Test Coverage](analysis-coverage.md) — cold rungs, stranded bits, pytest plugin
- [Runner Guide](runner.md) — execution methods, history, time travel
