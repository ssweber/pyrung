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

`cause()` returns `None` if the tag did not change. The answer leaves out what a change prevented, such as a contact that kept another rung off. Use [`why()`](analysis-diagnosis.md#an-earlier-scan) to see every rung of a scan.

## Recorded effect — what did this cause?

```python
chain = plc.effect(StartBtn, scan=2)
```

`effect()` returns a `CausalChain`. Each of its `steps` names a rung, the change that it made, its `triggers` and its `enablers`. A **trigger** is a contact that changed and flipped the rung. An **enabler** is a contact that already had the right state.

`effect()` walks forward from the change of `StartBtn` at scan 2. It leaves out a rung that would have done the same without that change.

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
