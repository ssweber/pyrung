"""Step small programs whose output depends on a value that passes through other tags.

Each test steps the program on the PLC and checks what it stores.  One also compares the
compiled kernel.
"""

from __future__ import annotations

from pyrung.core import (
    PLC,
    Bool,
    Int,
    Program,
    Timer,
    copy,
    latch,
    math,
    on_delay,
    out,
    rise,
    rung,
)


def test_shadow_copy():
    run = Bool("Run", external=True)
    t1 = Timer("ShadowTmrV")
    shadow = Int("Shadow")
    midpoint = Bool("MidpointFlag")

    with Program(strict=False) as logic:
        with rung(run):
            on_delay(t1, preset=100)
        with rung():
            copy(t1.Acc, shadow)
        with rung(shadow >= 50):
            out(midpoint)

    plc = PLC(logic, dt=1.0)
    plc.force("Run", True)
    for _ in range(110):
        plc.step()
    assert plc.current_state.tags["MidpointFlag"] is True


def test_squared():
    sensor = Int("Sensor", external=True, min=0, max=20)
    squared = Int("Squared")
    alarm = Bool("Alarm")

    with Program(strict=False) as logic:
        with rung():
            math(sensor * sensor, squared)
        with rung(squared >= 100):
            out(alarm)

    plc = PLC(logic, dt=0.010)
    plc.patch({"Sensor": 10})
    plc.step()
    assert plc.current_state.tags["Alarm"] is True


def test_two_hop():
    level = Int("Level", external=True, min=0, max=100)
    stored = Int("Stored")
    shifted = Int("Shifted")
    high = Bool("High")

    with Program(strict=False) as logic:
        with rung():
            copy(level, stored)
        with rung():
            math(stored + 10, shifted)
        with rung(shifted >= 85):
            out(high)

    plc = PLC(logic, dt=0.010)
    plc.patch({"Level": 75})
    plc.step()
    assert plc.current_state.tags["High"] is True


def test_conditional_write():
    mode = Int("Mode", external=True, min=0, max=20)
    value = Int("Value")
    result_tag = Bool("Result")

    with Program(strict=False) as logic:
        with rung(mode >= 5):
            copy(mode, value)
        with rung(value >= 10):
            out(result_tag)

    plc = PLC(logic, dt=0.010)
    plc.patch({"Mode": 10})
    plc.step()
    assert plc.current_state.tags["Result"] is True


def test_bitwise_and():
    from pyrung.core import Word

    mask = Word("Mask", external=True, min=0, max=255)
    masked = Word("Masked")
    flag = Bool("Flag")

    with Program(strict=False) as logic:
        with rung():
            math(mask & 0x00FF, masked)
        with rung(masked >= 16):
            out(flag)

    plc = PLC(logic, dt=0.010)
    plc.patch({"Mask": 32})
    plc.step()
    assert plc.current_state.tags["Flag"] is True


def test_equality():
    selector = Int("Selector", external=True, min=0, max=100)
    match = Bool("Match")

    with Program(strict=False) as logic:
        with rung(selector == 42):
            out(match)

    plc = PLC(logic, dt=0.010)
    plc.patch({"Selector": 42})
    plc.step()
    assert plc.current_state.tags["Match"] is True
    plc.patch({"Selector": 41})
    plc.step()
    assert plc.current_state.tags["Match"] is False


def test_chained_timer():
    run = Bool("Run", external=True)
    t1 = Timer("Chain1V")
    t2 = Timer("Chain2V")
    both = Bool("Both")

    with Program(strict=False) as logic:
        with rung(run):
            on_delay(t1, preset=100)
        with rung(t1.Done):
            on_delay(t2, preset=100)
        with rung(t1.Done, t2.Done):
            out(both)

    plc = PLC(logic, dt=1.0)
    plc.force("Run", True)
    for _ in range(250):
        plc.step()
    assert plc.current_state.tags["Both"] is True


def test_oneshot_single_scan_pulse():
    condition = Bool("Condition", external=True)
    x = Bool("X")
    result_tag = Bool("Result")

    with Program(strict=False) as logic:
        with rung(condition):
            out(x, oneshot=True)
        with rung(x):
            out(result_tag)

    plc = PLC(logic, dt=0.010)
    plc.patch({"Condition": True})
    plc.step()
    assert plc.current_state.tags["X"] is True
    assert plc.current_state.tags["Result"] is True
    plc.patch({"Condition": True})
    plc.step()
    assert plc.current_state.tags["X"] is False


def test_int_overflow_interpreted_vs_compiled():
    from pyrung.circuitpy.codegen import compile_kernel
    from tests.core.kernel_step import step_compiled_kernel

    c = Int("C", default=32760)

    with Program(strict=False) as logic:
        with rung():
            math(c + 10, c)

    plc = PLC(logic, dt=0.010)
    plc.step()
    interpreted_c = plc.current_state.tags["C"]

    compiled = compile_kernel(logic, blockless=True)
    kernel = compiled.create_kernel()
    kernel.tags["C"] = 32760
    step_compiled_kernel(compiled, kernel, dt=0.010)
    compiled_c = kernel.tags["C"]

    assert interpreted_c == compiled_c, (
        f"Overflow parity mismatch: interpreted={interpreted_c}, compiled={compiled_c}"
    )


def test_cross_scan_exclusive():
    a = Bool("A", external=True)
    Bool("B", external=True)
    c = Bool("C", external=True)
    latched = Bool("Latched")
    bad = Bool("Bad")

    with Program(strict=False) as logic:
        with rung(rise(a)):
            latch(latched)
        with rung(latched, c):
            out(bad)

    plc = PLC(logic, dt=0.010)
    plc.patch({"A": True})
    plc.step()
    assert plc.current_state.tags["Latched"] is True
    plc.patch({"A": False, "C": True})
    plc.step()
    assert plc.current_state.tags["Bad"] is True


def test_ote_in_dynamic_forloop():
    """Concrete PLC confirms: count 0 runs no iteration, a false rung skips the body."""
    from pyrung.core import ForLoop

    enable = Bool("Enable", external=True)
    count_tag = Int("Count", external=True, min=0, max=2)
    light = Bool("Light")

    with Program(strict=False) as logic:
        with rung(enable):
            with ForLoop(count_tag):
                out(light)

    plc = PLC(logic, dt=0.010)
    plc.patch({"Enable": True, "Count": 0})
    plc.step()
    assert plc.current_state.tags["Light"] is False

    plc.patch({"Count": 1})
    plc.step()
    assert plc.current_state.tags["Light"] is True

    plc.patch({"Enable": False})
    plc.step()
    assert plc.current_state.tags["Light"] is True
