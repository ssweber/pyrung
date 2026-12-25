from __future__ import annotations

from pyrung.core import (
    PLC,
    Block,
    Bool,
    Counter,
    Int,
    Program,
    TagType,
    Timer,
    count_down,
    count_up,
    event_drum,
    on_delay,
    rung,
    shift,
    time_drum,
)
from tests.patching import patch_names

Tmr = Timer("Timer")
Ctr = Counter("Counter")

Counter2 = Counter("Counter2")
Counter3 = Counter("Counter3")


def test_count_up_down_and_reset_accept_variadic_grouped_conditions(runner_factory) -> None:
    enable = Bool("Enable")
    down_a = Bool("DownA")
    down_b = Bool("DownB")
    reset_a = Bool("ResetA")
    reset_b = Bool("ResetB")

    with Program() as logic:
        with rung(enable):
            count_up(Ctr, preset=10).down(down_a, down_b).reset(reset_a, reset_b)

    runner = runner_factory(logic)
    runner.patch(
        {
            "Enable": True,
            "DownA": True,
            "DownB": False,
            "ResetA": False,
            "ResetB": False,
        }
    )
    runner.step()
    assert runner.current_state.tags["Counter_Acc"] == 1

    # DownA and DownB together: the down input rises once.
    runner.patch({"DownB": True})
    runner.step()
    assert runner.current_state.tags["Counter_Acc"] == 0

    runner.patch({"Enable": False})
    runner.step()
    runner.patch({"Enable": True})
    runner.step()
    assert runner.current_state.tags["Counter_Acc"] == 1

    runner.patch({"ResetA": True, "ResetB": False})
    runner.step()
    assert runner.current_state.tags["Counter_Acc"] == 1

    runner.patch({"ResetB": True})
    runner.step()
    assert runner.current_state.tags["Counter_Acc"] == 0
    assert runner.current_state.tags["Counter_Done"] is False


def test_shift_clock_and_reset_accept_variadic_grouped_conditions(runner_factory) -> None:
    data = Bool("Data")
    clock_a = Bool("ClockA")
    clock_b = Bool("ClockB")
    reset_a = Bool("ResetA")
    reset_b = Bool("ResetB")
    bits = Block("C", TagType.BOOL, 1, 8)

    with Program() as logic:
        with rung(data):
            shift(bits.select(1, 3)).clock(clock_a, clock_b).reset(reset_a, reset_b)

    runner = runner_factory(logic)
    runner.patch(
        {
            "Data": True,
            "ClockA": False,
            "ClockB": True,
            "ResetA": False,
            "ResetB": False,
            "C1": True,
            "C2": False,
            "C3": False,
        }
    )
    runner.step()
    assert runner.current_state.tags["C2"] is False

    runner.patch({"ClockA": True})
    runner.step()
    assert runner.current_state.tags["C2"] is True

    runner.patch({"ResetA": True, "ResetB": False})
    runner.step()
    assert runner.current_state.tags["C1"] is True

    runner.patch({"ResetB": True})
    runner.step()
    assert runner.current_state.tags["C1"] is False
    assert runner.current_state.tags["C2"] is False
    assert runner.current_state.tags["C3"] is False


def test_on_delay_reset_accepts_variadic_conditions(runner_factory) -> None:
    enable = Bool("Enable")
    reset_a = Bool("ResetA")
    reset_b = Bool("ResetB")

    with Program() as logic:
        with rung(enable):
            on_delay(Tmr, preset=100).reset(reset_a, reset_b)

    runner = runner_factory(logic, dt=0.1)
    runner.patch({"Enable": True, "ResetA": False, "ResetB": False})
    runner.step()
    assert runner.current_state.tags["Timer_Acc"] == 100

    runner.patch({"ResetA": True, "ResetB": False})
    runner.step()
    assert runner.current_state.tags["Timer_Acc"] == 200

    runner.patch({"ResetB": True})
    runner.step()
    assert runner.current_state.tags["Timer_Acc"] == 0
    assert runner.current_state.tags["Timer_Done"] is False


def test_count_down_reset_accepts_variadic_grouped_conditions(runner_factory) -> None:
    enable = Bool("Enable")
    reset_a = Bool("ResetA")
    reset_b = Bool("ResetB")

    with Program() as logic:
        with rung(enable):
            count_down(Counter2, preset=5).reset(reset_a, reset_b)

    runner = runner_factory(logic)
    runner.patch({"Enable": True, "ResetA": False, "ResetB": False})
    runner.step()
    assert runner.current_state.tags["Counter2_Acc"] == -1

    runner.patch({"Enable": False, "ResetA": True, "ResetB": False})
    runner.step()
    runner.patch({"Enable": True})
    runner.step()
    assert runner.current_state.tags["Counter2_Acc"] == -2

    runner.patch({"ResetB": True})
    runner.step()
    assert runner.current_state.tags["Counter2_Acc"] == 0
    assert runner.current_state.tags["Counter2_Done"] is False


def test_event_drum_reset_and_jog_accept_variadic_conditions(runner_factory) -> None:
    enable = Bool("Enable")
    reset_a = Bool("ResetA")
    reset_b = Bool("ResetB")
    jog_a = Bool("JogA")
    jog_b = Bool("JogB")
    step = Int("Step")
    done = Bool("Done")
    y1 = Bool("Y1")
    y2 = Bool("Y2")
    e1 = Bool("E1")
    e2 = Bool("E2")

    with Program() as logic:
        with rung(enable):
            event_drum(
                outputs=[y1, y2],
                events=[e1, e2],
                pattern=[[1, 0], [0, 1]],
                current_step=step,
                completion_flag=done,
            ).reset(reset_a, reset_b).jog(jog_a, jog_b)

    runner = runner_factory(logic)
    runner.patch(
        {
            "Enable": True,
            "ResetA": False,
            "ResetB": False,
            "JogA": False,
            "JogB": False,
            "E1": False,
            "E2": False,
        }
    )
    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"JogA": True, "JogB": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"JogB": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2

    runner.patch({"ResetA": True, "ResetB": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 2

    runner.patch({"ResetB": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 1


def test_time_drum_reset_and_jog_accept_variadic_conditions(runner_factory) -> None:
    enable = Bool("Enable")
    reset_a = Bool("ResetA")
    reset_b = Bool("ResetB")
    jog_a = Bool("JogA")
    jog_b = Bool("JogB")
    step = Int("Step")
    acc = Int("Acc")
    done = Bool("Done")
    y1 = Bool("Y1")
    y2 = Bool("Y2")

    with Program() as logic:
        with rung(enable):
            time_drum(
                outputs=[y1, y2],
                presets=[1000, 1000],
                pattern=[[1, 0], [0, 1]],
                current_step=step,
                accumulator=acc,
                completion_flag=done,
            ).reset(reset_a, reset_b).jog(jog_a, jog_b)

    runner = runner_factory(logic)
    runner.patch(
        {
            "Enable": True,
            "ResetA": False,
            "ResetB": False,
            "JogA": False,
            "JogB": False,
        }
    )
    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"JogA": True, "JogB": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"JogB": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2

    runner.patch({"ResetA": True, "ResetB": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 2

    runner.patch({"ResetB": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 1


def test_event_drum_jump_accepts_variadic_grouped_conditions(runner_factory) -> None:
    enable = Bool("Enable")
    reset = Bool("Reset")
    jump_a = Bool("JumpA")
    jump_b = Bool("JumpB")
    step = Int("Step")
    done = Bool("Done")
    y1 = Bool("Y1")
    y2 = Bool("Y2")
    e1 = Bool("E1")
    e2 = Bool("E2")

    with Program() as logic:
        with rung(enable):
            event_drum(
                outputs=[y1, y2],
                events=[e1, e2],
                pattern=[[1, 0], [0, 1]],
                current_step=step,
                completion_flag=done,
            ).reset(reset).jump(jump_a, jump_b, step=2)

    runner = runner_factory(logic)
    runner.patch(
        {
            "Enable": True,
            "Reset": False,
            "JumpA": False,
            "JumpB": False,
            "E1": False,
            "E2": False,
        }
    )
    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"JumpA": True, "JumpB": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"JumpB": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2


def test_time_drum_jump_accepts_variadic_grouped_conditions(runner_factory) -> None:
    enable = Bool("Enable")
    reset = Bool("Reset")
    jump_a = Bool("JumpA")
    jump_b = Bool("JumpB")
    step = Int("Step")
    acc = Int("Acc")
    done = Bool("Done")
    y1 = Bool("Y1")
    y2 = Bool("Y2")

    with Program() as logic:
        with rung(enable):
            time_drum(
                outputs=[y1, y2],
                presets=[1000, 1000],
                pattern=[[1, 0], [0, 1]],
                current_step=step,
                accumulator=acc,
                completion_flag=done,
            ).reset(reset).jump(jump_a, jump_b, step=2)

    runner = runner_factory(logic)
    runner.patch(
        {
            "Enable": True,
            "Reset": False,
            "JumpA": False,
            "JumpB": False,
        }
    )
    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"JumpA": True, "JumpB": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"JumpB": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2


def test_runner_when_and_run_until_accept_variadic_grouped_conditions() -> None:
    a = Bool("A")
    b = Bool("B")
    c = Bool("C")

    runner = PLC(logic=[])
    runner.when((a, b), c).pause()
    patch_names(runner, {"A": True, "B": True, "C": False})
    runner.run(cycles=3)
    assert runner.current_state.scan_id == 3

    patch_names(runner, {"C": True})
    runner.run(cycles=5)
    assert runner.current_state.scan_id == 4

    runner2 = PLC(logic=[])
    patch_names(runner2, {"A": True, "B": False, "C": True})
    result = runner2.run_until((a, b), c, max_cycles=3)
    assert result.scan_id == 3

    patch_names(runner2, {"B": True})
    result = runner2.run_until((a, b), c, max_cycles=5)
    assert result.scan_id == 4


def test_single_condition_forms_remain_supported_for_program_backed_instructions(
    runner_factory,
) -> None:
    enable = Bool("Enable")
    reset = Bool("Reset")
    with Program() as logic:
        with rung(enable):
            count_down(Counter3, preset=5).reset(reset)

    runner = runner_factory(logic)
    runner.patch({"Enable": True, "Reset": False})
    runner.step()
    assert runner.current_state.tags["Counter3_Acc"] == -1


def test_single_condition_forms_remain_supported_for_runner_controls() -> None:
    fault = Bool("Fault")

    runner2 = PLC(logic=[])
    runner2.when(fault).pause()
    patch_names(runner2, {"Fault": True})
    runner2.run(cycles=3)
    assert runner2.current_state.scan_id == 1

    runner3 = PLC(logic=[])
    result = runner3.run_until(~fault, max_cycles=1)
    assert result.scan_id == 1
