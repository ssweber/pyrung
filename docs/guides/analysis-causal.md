# Causes

What changed? `cause()` compares the scan that changed a tag with the scan before it. It needs the program and its scan history.

See also: [Program Structure](analysis-structure.md) (static analysis), [Diagnosis](analysis-diagnosis.md) (snapshot-only debugging with `why()`), [Test Coverage](analysis-coverage.md) (test suite surveys).

## What changed?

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

## Next steps

- [Program Structure](analysis-structure.md) — DataView and simplified forms
- [Ladder Lints](ladder-lints.md) — static checks for ladder logic
- [Diagnosis](analysis-diagnosis.md) — snapshot-only debugging with `why()`
- [Test Coverage](analysis-coverage.md) — cold and hot rungs, pytest plugin
- [Runner Guide](runner.md) — execution methods, history, time travel
