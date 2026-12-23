# Runner

`PLC` is the execution engine. It takes a program, holds the current state, and exposes methods to drive execution scan by scan.

## Creating a runner

```python
from pyrung import PLC

runner = PLC(logic)
```

The constructor accepts:

- A `Program` (the common case)
- A list of rungs (`[rung1, rung2]`)
- `None` for an empty program (useful in tests)

Optional keyword arguments:

- `initial_state` — a `SystemState` to start from instead of the default
- `history` — retention window for the scan log and checkpoints. Duration string (`"1h"`, `"30m"`), scan count (int), or `None` (unlimited, default). Prevents unbounded memory growth on long runs.
- `cache` — instant-lookup window for full `SystemState` snapshots. Same formats as `history`. `None` (default) uses byte-budget-only eviction.
- `history_budget` — byte ceiling for the recent-state cache (default 100 MB, minimum 1 MB). Acts as a safety net when duration-based policies aren't enough.

## Time modes

```python
runner = PLC(logic, dt=0.010)        # fixed-step, 10 ms per scan (default)
runner = PLC(logic, realtime=True)   # wall-clock
```

| Mode | Behavior | Use case |
|------|----------|----------|
| `dt=0.010` | `timestamp += dt` each scan | Tests, offline simulation |
| `realtime=True` | `timestamp` = actual elapsed time | Live hardware, integration tests |

`dt=` is the default. Timer and counter instructions use `timestamp`, so fixed steps give perfectly reproducible results. `realtime=True` is intentionally non-deterministic. Scan `dt` follows host elapsed time.

## Real-time clock

Logic that depends on time of day (shift changes, scheduled events) uses the RTC system points (`system.rtc.year4`, `system.rtc.month`, `system.rtc.hour`, etc.). By default, these track wall-clock time. See [System points](../getting-started/concepts.md#system-points) for the full namespace overview.

`set_rtc` pins the RTC to a specific datetime:

```python
from datetime import datetime

runner.set_rtc(datetime(2026, 3, 5, 6, 59, 50))
```

The RTC then advances with simulation time: `rtc = base_datetime + (current_sim_time - sim_time_at_set)`. With a fixed `dt`, this makes time-of-day logic fully deterministic. With `realtime=True`, it effectively offsets the wall clock.

## Execution methods

### `step()` — one scan

```python
state = runner.step()
```

Executes one complete scan cycle (all phases) and returns the committed `SystemState`.

### `run(cycles)` — N scans

```python
state = runner.run(cycles=300)
```

Runs N scans and returns the final state. The run ends early at the scan in which a [pause breakpoint](testing.md#predicate-breakpoints-and-snapshots) fires or the [PLC enters STOP](#a-rung-that-stops-the-plc).

### `run_for(seconds)` — advance by time

```python
state = runner.run_for(1.0)  # advance simulation clock by at least 1 second
```

Keeps stepping until the simulation clock has advanced by the given amount. It ends early at a pause breakpoint or when the PLC enters STOP, as `run()` does.

### `run_until(*conditions)` — stop on condition

```python
state = runner.run_until(~MotorRunning, max_cycles=10000)
```

Accepts the same condition expressions used inside `rung()`. Multiple conditions are AND-ed:

```python
runner.run_until(Motor, ~Fault)
runner.run_until(Temp > 150.0)
runner.run_until(Or(AlarmA, AlarmB, AlarmC))
```

Stops when the condition is true or `max_cycles` is reached, whichever comes first. It ends early at a pause breakpoint or when the PLC enters STOP, as `run()` does.

### `run_until(predicate)` — callable predicate

For conditions that aren't expressible as tag/condition expressions:

```python
state = runner.run_until(
    lambda s: s.scan_id >= 100,
    max_cycles=10000,
)
```

The predicate receives the committed `SystemState` each scan.

### `jit=`

```python
runner.run_for(3600)            # an hour of a plain timer at 10 ms takes about half a second
runner.run_for(10, jit=False)   # every scan interpreted, recording as it goes
```

`run_for()` and `run_until()` compile your program with a tracing JIT. After the first
1,000 scans of a run, every scan executes in the compiled kernel. Scans that repeat the one
before them run in a guarded loop. No scan is skipped. The run ends on the same state and
scan count as stepping.

A callable predicate, a monitor, a breakpoint or a `when()` watches every scan. If you use
any of them, the run stays interpreted, as it does for a program with no kernel. A stop
written as a tag or a condition stays in the kernel. Prefer `run_until(Tmr.Done)` over
`run_until(lambda s: s.tags["Tmr_Done"])` for a long wait.

## Injecting inputs

### `patch()` — one-shot

```python
runner.patch({Button: True, Step: 5})
```

The next scan applies the values at its start. Each value stays pending until that scan commits. If that scan raises, or you drop it while it is paused in the debugger, the value stays pending and the next scan applies it. After the commit, the tag holds whatever the program left in it. Multiple patches before a step merge. The last write per tag wins.

### `.value` via context manager

Inside `with PLC(...) as plc:` (or `with runner:`), tag `.value` reads and writes go through the runner's current state:

```python
with PLC(logic) as plc:
    Button.value = True       # queues a patch
    print(Step.value)         # reads current value
    plc.step()                # executes with the queued patch
    assert Motor.value is True
```

A `.value` read returns the tag's force if it has one. Otherwise it returns a pending patch, and otherwise the committed value. `plc.live_value(Step)` reads the same value without the `with` block.

### Forces

```python
runner.force(Flag, True)
runner.step()      # every read of Flag in this scan sees True
runner.unforce(Flag)
runner.step()      # Flag stays True until a rung or a patch writes it
```

A force holds its tag for the whole scan, as a CLICK override does. Every contact, comparison, pointer and instruction input reads the forced value, above and below any rung that writes the tag. Every write to the tag is discarded. That includes `out()`, `reset()`, a timer counting its `Acc` and a drum moving to its next step. Forces persist across scans until you remove them.

When you remove a force, the tag keeps the forced value until something writes it. Say an `out()` writes the tag False in the first scan after the release. A `fall()` contact on the tag below that `out()` fires in the same scan. A `fall()` contact above it fires one scan later.

If a tag is both patched and forced in the same scan, the force overwrites the patched value. The patch is consumed but has no effect.

For force usage patterns in tests, see [Testing — Forces](testing.md#forces).

## Mode control

### `stop()` — enter STOP mode

```python
runner.stop()
```

Sets PLC mode to STOP. Does not clear tags. Idempotent. `runner.mode` reads `"run"` or `"stop"`.

### A rung that stops the PLC

```python
with Program() as logic:
    with rung(Jam):
        out(system.sys.cmd_mode_stop)   # SC50

runner = PLC(logic)
runner.patch({Jam: True})
runner.run_for(10)
assert runner.mode == "stop"            # the run ended after two scans
```

When a rung turns SC50 on, the PLC runs one more scan and is in STOP at the end of it. `run()`, `run_for()` and `run_until()` end at that scan, because a PLC in STOP does not run its rungs. The next call restarts the PLC.

### Auto-restart from STOP

Any execution method (`step`, `run`, `run_for`, `run_until`) performs a STOP→RUN transition before executing:

- Non-retentive tags reset to defaults
- Retentive tags preserve values
- Runtime scope resets (`scan_id=0`, `timestamp=0.0`, history and forces cleared)
- Pending patches stay queued, and the first scan applies them

```python
runner.stop()
runner.patch({Start: True, Recipe: 7})
runner.step()   # the first scan reads Start on and Recipe at 7
```

The first scan applies a patch after the reset, so a patch to a non-retentive tag reaches the rungs too. A CLICK differs here. It resets a non-retentive value that you type in while it is in STOP.

### `start()` — enter RUN without scanning

```python
runner.start()
runner.force(AutoMode, True)   # applies from the first scan
runner.step()
```

Performs the STOP→RUN transition now instead of at the next `step()`. The transition clears the forces, so call `start()` before you force a tag for the first scan. A patch needs no `start()`, because it stays queued. Does nothing in RUN mode.

### Keeping forces across STOP→RUN

```python
runner = PLC(logic, keep_forces_on_run=True)
# or later: runner.keep_forces_on_run = True
```

Off by default. When on, the STOP→RUN transition keeps active forces. Non-retentive tags still reset, and pending patches stay queued either way. `reboot()` clears forces either way. Forks inherit the setting.

### `reboot()` — power-cycle

```python
runner.reboot()
```

Simulates a power cycle. What it keeps depends on `battery_present`:

- `True` (default): retentive tags keep their values. The rest reset to defaults, as on STOP→RUN.
- `False`: every tag resets to its default. A retentive tag resets to its type's zero.

Runtime scope resets the same as STOP→RUN. A reboot also drops pending patches. Runner returns in RUN mode.

```python
runner.battery_present = False
runner.reboot()  # all tags reset
```

`battery_present` stands for the project's Battery Backup Setup box. `sys.battery_present` (SC203) reads it. Neither one detects a battery. Test a reboot with `battery_present = False` too.

## Inspecting state

```python
runner.state            # SystemState snapshot at latest committed scan
runner.simulation_time  # shorthand for state.timestamp
runner.dt               # configured scan period in seconds
runner.time_mode        # current TimeMode
runner.forces           # read-only view of active force overrides
runner.pending_patches  # read-only view of patches not yet committed
runner.live_value(Step) # the value Step.value reads now
runner.mode             # "run" or "stop"
```

`SystemState` fields:

```python
state.scan_id    # int — monotonic scan counter (starts at 0)
state.timestamp  # float — simulation clock in seconds
state.tags       # PMap[str, value] — all tag values
state.memory     # PMap[str, value] — internal engine state
```

Both `scan_id` and `timestamp` reset to 0 on STOP→RUN transition or `reboot()`.

## History

Enable history retention to keep immutable state snapshots:

```python
runner = PLC(logic)  # 100 MB default cache, all scans addressable

runner.history.at(5)          # state at scan 5
runner.history.range(3, 7)    # [scan 3, 4, 5, 6]

transition = runner.history.previous_transition(
    Step,
    to=101,
    at_or_before=runner.playhead,
)
runner.history.latest(10)     # up to 10 most recent (oldest → newest)
```

Every scan from 0 to the current tip is addressable.  Recent scans are served
from an in-memory state cache (byte-bounded, default 100 MB).  Older scans are
reconstructed on demand from the scan log and checkpoints.

A long `run_until()` or `run_for()` runs compiled and records no rung firings.
Without `history`, a stepped run also stops recording once its records hold about 140 MB.
History still serves each of those scans by replaying them on demand.
The first `cause()`, `effect()`, `cold_rungs()` or `hot_rungs()` call that reaches those
scans steps them again to get their records. The answer is therefore the one that stepping
gives.

A question that would step more than 250,000 scans raises `UnrecordedScansError` and names
the range. Scans that a question has stepped keep their records. To get an answer, ask
first about a scan nearer the start of that range for `cause`, or nearer its end for
`effect`. Then ask again, from Python or the debugger. From Python, `cause()` also takes
`since=`.

A run with `jit=False` and `history` records every scan in the window.

`previous_transition()` returns the latest matching recorded transition, or
`None`.

To bound memory on long runs, set a retention window:

```python
runner = PLC(logic, history="1h")                   # keep 1 hour of replayable history
runner = PLC(logic, history="1h", cache="5m")       # last 5 minutes instant, rest via replay
runner = PLC(logic, history_budget=20 * 1024 * 1024)  # 20 MB byte ceiling
```

`history_budget` must be at least 1 MB (raises `ValueError` below that).

`history` keeps whole checkpoint intervals (200 scans unless you set `checkpoint_interval`). A runner keeps between `history` minus one interval and `history` plus one interval, and at least two intervals.

With `history`, the runner keeps every value its rungs wrote in the window. A value that changes on every scan takes about 250 bytes a scan, so `history="1h"` at 10 ms holds about 90 MB for each such tag. `history_budget` does not count that memory. Shorten `history` for a program with many such tags.

When the checkpoints in the window pass `history_budget`, the runner keeps one interval less than `history` asks for. Each checkpoint counts as one state snapshot.

## Time-travel playhead

The playhead is a read-only cursor into history. It doesn't affect execution. `step()` always appends at the history tip.

```python
runner.playhead              # current inspection scan_id
runner.seek(scan_id=5)       # jump to a historical scan
runner.rewind(seconds=1.0)   # move backward by simulation time

snapshot = runner.history.at(runner.playhead)
```

`rewind(seconds)` finds the nearest state where `timestamp <= target`.

## Diff

Compare two retained scans to see what changed:

```python
changes = runner.diff(scan_a=5, scan_b=10)
# {"Motor": (True, False), "Step": (3, 7)}
```

Returns string-keyed dicts that hold only the tags whose values differ. Missing tags appear as `None`.

## Fork

Create an independent runner from a snapshot:

```python
alt = runner.fork()              # from current state (common case)
alt = runner.fork(scan_id=10)    # from a retained historical scan
alt = runner.fork_from(scan_id=10)  # alias
```

The fork starts with the snapshot's state and the same time mode. It has clean runtime state, so no forces, patches, breakpoints, or monitors carry over. A fork of a stopped PLC is stopped too, so its first scan restarts it. Only the fork snapshot is in its initial history.

See [Testing — Forking](testing.md#forking-test-alternate-outcomes) for the alternate-outcomes pattern.

## Breakpoints and monitors

`when()` creates condition breakpoints evaluated after each committed scan. `monitor()` watches a tag for value changes. Both return handles with `.remove()`, `.enable()`, `.disable()`.

```python
runner.when(Fault).pause()                   # halt run()/run_for()/run_until()
runner.when(Fault).snapshot("fault_seen")    # label scan in history
runner.when(~Sensor).do(lambda state: runner.patch({Sensor: True}))  # run a callback, keep going
runner.monitor(Motor, lambda curr, prev: print(f"{prev} → {curr}"))
```

`.do()` runs a callback every scan its condition holds and lets the run continue. It is the hook for reactive inputs. Paired with `patch`, it re-asserts an input whenever the program drifts it. `when(~Sensor).do(...)` patches `Sensor` back True each time it falls. Use `patch`, not `force`. A force would *pin* the tag, so the program could never drift it and the reaction would be moot.

See [Testing — Monitoring changes](testing.md#monitoring-changes) and [Testing — Predicate breakpoints](testing.md#predicate-breakpoints-and-snapshots) for usage patterns.
