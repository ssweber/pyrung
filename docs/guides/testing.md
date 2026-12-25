# Testing

The whole point of pyrung is to test logic before it touches hardware. Every scan is deterministic, every state is a snapshot, and pytest works out of the box.

## Your first test

```python
from pyrung import Bool, PLC, Program, rung, latch, reset

Start = Bool()
Stop  = Bool()
Motor = Bool()

with Program() as logic:
    with rung(Start):
        latch(Motor)
    with rung(Stop):
        reset(Motor)

def test_start_latches_motor():
    with PLC(logic, dt=0.1) as plc:
        Start.value = True
        plc.step()
        assert Motor.value is True

        # Release start — motor stays latched
        Start.value = False
        plc.step()
        assert Motor.value is True

def test_stop_resets_motor():
    with PLC(logic, dt=0.1) as plc:
        Start.value = True
        plc.step()

        Start.value = False
        Stop.value = True
        plc.step()
        assert Motor.value is False
```

Tags are defined at module level (just like PLC addresses), and each test gets a fresh PLC. Inside the `with PLC(...) as plc:` block, `.value` reads and writes go through the runner's current state. The pattern is to set a value, step, and assert.

## Testing timers

Timers accumulate time across scans. With a fixed `dt`, the math is exact:

```python
from pyrung import Bool, Timer, PLC, Program, rung, on_delay

Enable   = Bool()
MyTimer  = Timer("MyTimer")

with Program() as logic:
    with rung(Enable):
        on_delay(MyTimer, preset=100)

def test_timer_fires_at_preset():
    with PLC(logic, dt=0.001) as plc:
        Enable.value = True

        # 99 scans = 99 ms — not yet
        plc.run(cycles=99)
        assert MyTimer.Done.value is False
        assert MyTimer.Acc.value == 99

        # One more scan — 100 ms, timer fires
        plc.step()
        assert MyTimer.Done.value is True
```

A 100 ms preset with 1 ms scans takes exactly 100 steps. There is no timing jitter and no flaky test.

## Testing time-of-day logic

Logic that depends on the real-time clock (shift changes, scheduled events, lighting) can be tested with `set_rtc`. With a fixed `dt`, the RTC advances with simulation time, so there is no wall-clock dependency:

```python
from datetime import datetime

def test_shift_changeover():
    with PLC(logic, dt=0.1) as plc:
        plc.set_rtc(datetime(2026, 3, 5, 6, 59, 50))  # 10 seconds before 7 AM

        plc.run(cycles=100)  # 10 seconds at 0.1s/scan

        assert ShiftActive.value is True  # Logic triggered at 7:00:00
```

## Testing edge detection

`rise()` fires for exactly one scan on a false → true transition:

```python
from pyrung import Bool, PLC, Program, rung, out, rise

Sensor = Bool()
Pulse  = Bool()

with Program() as logic:
    with rung(rise(Sensor)):
        out(Pulse)

def test_rise_fires_once():
    with PLC(logic, dt=0.1) as plc:
        Sensor.value = True
        plc.step()
        assert Pulse.value is True   # Rising edge — fires

        plc.step()
        assert Pulse.value is False  # Still true, but no edge — doesn't fire
```

## Forces

Forces override tag values independently of logic. They are the simulation equivalent of PLC "override" mode. Use them for edge-case testing, known-state setup, and debugging.

### Force vs patch

| | `patch()` | `force()` |
|---|---|---|
| Duration | Sets the value once. The value stays until a rung or another patch changes it | Until explicitly removed |
| Applied | Before the first rung, once | Before the first rung, and held for the whole scan |
| Rung writes to the tag | Land as usual | Discarded |
| Use case | Momentary inputs, test steps | Persistent overrides, test fixtures |

### Force only a tag that no rung writes

```python
# No rung writes StartButton, so a force on it is safe.
plc.force(StartButton, True)
plc.run(cycles=10)
assert Running.value is True     # the rung that writes Running set it from StartButton

# A rung writes Running.  Patch it, and the rung can change it back.
plc.patch({Running: False})
```

If you force a tag that a rung writes, that rung cannot change it. Force a tag that no rung writes, such as an input. To set a tag that a rung writes, patch it, or drive it from the inputs that set it.

### Forces as test fixtures

When you need an input held across many scans, forces are cleaner than setting `.value` before every step:

```python
def test_motor_runs_for_duration():
    with PLC(logic, dt=0.1) as plc:
        plc.force(Enable, True)
        plc.run(cycles=50)
        assert Motor.value is True
        plc.unforce(Enable)
```

The `forced()` context manager scopes forces to a block and cleans up automatically:

```python
def test_fault_during_operation():
    with PLC(logic, dt=0.1) as plc:
        with plc.forced({Enable: True}):
            plc.run(cycles=10)

            with plc.forced({Fault: True}):
                plc.step()
                assert Motor.value is False   # Fault killed the motor
            # Fault released, Enable still forced

        # All forces released
```

They are safe to nest. Inner blocks add to (and restore from) the outer block's forces:

```python
with plc.forced({AutoMode: True}):
    plc.run(cycles=3)
    with plc.forced({Fault: True}):   # adds Fault while AutoMode stays forced
        plc.run(cycles=2)
    # Fault removed; AutoMode still True
# AutoMode removed
```

### Adding and removing forces

```python
plc.force(Button, True)
plc.force(Temperature, 75.5)

plc.unforce(Button)
plc.clear_forces()           # remove all
```

### Inspecting active forces

```python
plc.forces   # read-only Mapping[str, value]
```

### Supported tag types

Any tag (`BOOL`, `INT`, `DINT`, `REAL`, `WORD`, `CHAR`) except a system tag can be forced. A force on a system tag raises `ValueError`. Patch a writable system tag, such as `system.rtc.apply_date`, instead.

> Forces and patches also accept string keys (`plc.force("Enable", True)`) for cases where you're working with tag names directly.

## Running until a condition

For tests where you care about *what* happens, not *when*, `run_until` accepts the same condition expressions you use inside `rung()`:

```python
def test_motor_eventually_stops():
    with PLC(logic, dt=0.1) as plc:
        Start.value = True
        plc.step()
        Stop.value = True

        plc.run_until(~Motor, max_cycles=100)
        assert Motor.value is False
```

Conditions compose the same way they do in rungs:

```python
runner.run_until(Motor, ~Fault)                   # Motor on, no fault
runner.run_until(Temp > 150.0)                    # Temperature exceeded
runner.run_until(Or(AlarmA, AlarmB, AlarmC))  # Any alarm triggered
```

`run_until` stops when the condition is met or `max_cycles` is reached, whichever comes first. It also ends when the PLC enters STOP. See [A rung that stops the PLC](runner.md#a-rung-that-stops-the-plc).

## Forking: test alternate outcomes

Get your process to a decision point once, then fork and test both paths independently:

```python
def test_fault_vs_normal():
    with PLC(logic, dt=0.01) as plc:
        Start.value = True
        plc.run(cycles=200)

        # What happens if a fault occurs?
        fault_path = plc.fork()
        with fault_path:
            Fault.value = True
            fault_path.run(cycles=50)
            assert Motor.value is False

        # What happens under normal operation?
        normal_path = plc.fork()
        with normal_path:
            normal_path.run(cycles=50)
            assert Motor.value is True
```

Each fork is an independent runner starting from the same snapshot. You don't need to repeat a long warmup sequence in every test.

## Monitoring changes

`monitor` watches a tag and fires a callback whenever its value changes:

```python
def test_motor_transitions():
    transitions = []

    with PLC(logic, dt=0.1) as plc:
        plc.monitor(Motor, lambda curr, prev: transitions.append((prev, curr)))

        Start.value = True
        plc.step()
        Stop.value = True
        plc.step()

    assert transitions == [(False, True), (True, False)]
```

## Predicate breakpoints and snapshots

`when` uses the same condition expressions to pause execution or label a scan in history:

```python
def test_capture_fault_state():
    with PLC(logic, dt=0.1) as plc:
        plc.when(Fault).snapshot("fault_triggered")

        Start.value = True
        plc.run(cycles=500)

        snap = plc.history.find_labeled("fault_triggered")
        if snap is not None:
            assert snap.scan_id > 0
```

`when(condition).pause()` halts `run()` / `run_for()` / `run_until()` after committing the triggering scan. This is useful for debugging a long simulation without stepping through every scan.

## Comparing states

For debugging tests, `diff` shows exactly what changed between two scans:

```python
def test_inspect_changes():
    with PLC(logic, dt=0.1) as plc:
        Start.value = True
        plc.step()   # scan 1

        Stop.value = True
        plc.step()   # scan 2

        changes = plc.diff(scan_a=1, scan_b=2)
        # {"Motor": (True, False), "Stop": (False, True), ...}
```

## Checking bounds

Tags with `min`/`max` or `choices` get runtime bounds checking at the end of every scan. Values are never clamped. The write goes through, a warning fires, and the violation lands in `plc.bounds_violations`:

```python
from pyrung import Bool, Int, Real, PLC, Program, rung, math, copy

Pressure = Real(min=0, max=100)
Mode     = Int(choices={0: "Off", 1: "On", 2: "Auto"})

Enable = Bool()
Src    = Int()

with Program() as logic:
    with rung(Enable):
        math(Pressure + 60, Pressure)
        copy(Src, Mode)

def test_pressure_stays_in_range():
    with PLC(logic, dt=0.1) as plc:
        plc.patch({Enable: True, Pressure: 50.0, Src: 1})
        plc.step()

        # 50 + 60 = 110, exceeds max=100
        assert "Pressure" in plc.bounds_violations
        assert plc.bounds_violations["Pressure"].kind == "range"
        # Value goes through unclamped — the program sees its real output
        assert Pressure.value == 110.0

def test_mode_rejects_unknown_choice():
    with PLC(logic, dt=0.1) as plc:
        plc.patch({Enable: True, Src: 5})
        plc.step()

        assert "Mode" in plc.bounds_violations
        assert plc.bounds_violations["Mode"].kind == "choices"

def test_clean_scan_clears_violations():
    with PLC(logic, dt=0.1) as plc:
        plc.patch({Enable: True, Pressure: 50.0, Src: 1})
        plc.step()
        assert plc.bounds_violations  # violation from Pressure

        plc.patch({Enable: False})
        plc.step()
        assert plc.bounds_violations == {}
```

Violations also emit `warnings.warn()`, so `pytest -W error::UserWarning` will fail any test that triggers one. This is useful as a catch-all without explicit assertions.

The check runs after all instructions, forces, and system runtime writes. It sees the final committed values. Tags without `min`/`max`/`choices` are never checked (zero overhead). `copy()` still clamps to type limits (INT -32768..32767, etc.) before the bounds check runs, so a `copy(40000, IntTag)` where `IntTag` has `max=500` will show a violation for 32767 (type-clamped), not 40000.

## Pytest fixtures

For a shared program across multiple tests:

```python
import pytest
from pyrung import Bool, PLC, Program, rung, latch, reset

Start = Bool()
Stop  = Bool()
Motor = Bool()

with Program() as logic:
    with rung(Start):
        latch(Motor)
    with rung(Stop):
        reset(Motor)

@pytest.fixture
def plc():
    return PLC(logic, dt=0.1)

def test_latch(plc):
    with plc:
        Start.value = True
        plc.step()
        assert Motor.value is True

def test_stop_after_start(plc):
    with plc:
        Start.value = True
        plc.step()
        Stop.value = True
        plc.step()
        assert Motor.value is False
```

## Recordings as tests

```python
# tests/conftest.py
pytest_plugins = ["pyrung.pytest_plugin"]
```

```text
tests/
  conftest.py
  start_machine.rec
```

With the plugin on, each `.rec` file that pytest collects is a test. The test loads the program that the recording's `# program:` line names. It replays the recording with no debugger attached, and fails at the first command that fails:

```text
FAILED tests/start_machine.rec::start_machine - start_machine.rec:9: assert failed: Running = False, expected True
```

Make a recording in the [Console](console.md#session-capture) with `record` and `record save`, or write one by hand. Use `assert` on the values you care about, and `run until ... within` to wait for each step of the sequence.

The test starts from a fresh load of the program, before its first scan. The recording's first lines set the mode, the tag values, the forces and the bench links that the session had when you typed `record`. `record save` names any state that the replay can't restore. See [Where a replay starts](console.md#where-a-replay-starts).

## Running tests

```bash
make test       # recommended
pytest tests/   # or directly
```

## Autoharness: automatic feedback for device-heavy programs

When your UDTs declare `physical=` and `link=` on feedback fields, the autoharness can drive all feedback patches automatically, with no manual toggling. See [Physical Annotations and Autoharness](physical-harness.md).

## Next steps

- [Physical Annotations and Autoharness](physical-harness.md) — annotate devices, eliminate feedback boilerplate
- [Analysis](analysis.md) — program structure, diagnosis, cause/effect, test coverage
- [Runner Guide](runner.md) — time modes, execution methods, numeric behavior
- [Quickstart](../getting-started/quickstart.md) — the traffic light example
