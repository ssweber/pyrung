"""Tests for PLC.scan_steps rung-level stepping."""

from __future__ import annotations

import pytest

from pyrung.core import (
    PLC,
    Block,
    Bool,
    Counter,
    Int,
    Program,
    TagType,
    Timer,
    branch,
    call,
    copy,
    count_down,
    count_up,
    event_drum,
    latch,
    on_delay,
    out,
    return_early,
    rung,
    shift,
    subroutine,
    time_drum,
)

Tmr = Timer("Timer")
Ctr = Counter("Counter")

Counter2 = Counter("Counter2")


def test_scan_steps_yields_each_rung_and_commits_at_exhaustion():
    start = Bool("Start")
    light1 = Bool("Light1")
    light2 = Bool("Light2")

    with Program(strict=False) as logic:
        with rung(start):
            out(light1)
        with rung(light1):
            out(light2)

    runner = PLC(logic)
    runner.patch({"Start": True})

    scan_gen = runner.debug.scan_steps()

    idx0, rung0, ctx0 = next(scan_gen)
    assert idx0 == 0
    assert rung0 is logic.rungs[0]
    assert ctx0.get_tag("Light1") is True
    assert runner.current_state.scan_id == 0
    assert runner.current_state.tags["Light1"] is False
    assert [state.scan_id for state in runner.history.latest(10)] == [0]

    idx1, rung1, ctx1 = next(scan_gen)
    assert idx1 == 1
    assert rung1 is logic.rungs[1]
    assert ctx1.get_tag("Light2") is True
    assert runner.current_state.scan_id == 0
    assert [state.scan_id for state in runner.history.latest(10)] == [0]

    with pytest.raises(StopIteration):
        next(scan_gen)

    assert runner.current_state.scan_id == 1
    assert runner.current_state.tags["Light1"] is True
    assert runner.current_state.tags["Light2"] is True
    assert [state.scan_id for state in runner.history.latest(10)] == [0, 1]


def test_scan_steps_partial_consumption_does_not_commit_state():
    enable = Bool("Enable")
    output = Bool("Output")

    with Program(strict=False) as logic:
        with rung(enable):
            out(output)

    runner = PLC(logic)
    runner.patch({"Enable": True})

    scan_gen = runner.debug.scan_steps()
    _, _, ctx = next(scan_gen)

    assert runner.current_state.scan_id == 0
    assert runner.current_state.tags["Output"] is False
    assert ctx.get_tag("Output") is True
    assert [state.scan_id for state in runner.history.latest(10)] == [0]

    # Commit only happens once the generator is exhausted.
    for _ in scan_gen:
        pass

    assert runner.current_state.scan_id == 1
    assert runner.current_state.tags["Output"] is True
    assert [state.scan_id for state in runner.history.latest(10)] == [0, 1]


def test_scan_steps_debug_partial_consumption_does_not_commit_state():
    enable = Bool("Enable")
    output = Bool("Output")

    with Program(strict=False) as logic:
        with rung(enable):
            out(output)

    runner = PLC(logic)
    runner.patch({"Enable": True})

    scan_gen = runner.debug.scan_steps_debug()
    first_step = next(scan_gen)

    assert first_step.kind == "rung"
    assert runner.current_state.scan_id == 0
    assert runner.current_state.tags["Output"] is False
    assert [state.scan_id for state in runner.history.latest(10)] == [0]

    second_step = next(scan_gen)
    assert second_step.kind == "instruction"
    assert runner.current_state.scan_id == 0
    assert runner.current_state.tags["Output"] is False
    assert [state.scan_id for state in runner.history.latest(10)] == [0]

    # Commit only happens once the generator is exhausted.
    # The instruction executes when the generator advances past the instruction step.
    for _ in scan_gen:
        pass

    assert second_step.ctx.get_tag("Output") is True
    assert runner.current_state.scan_id == 1
    assert runner.current_state.tags["Output"] is True
    assert [state.scan_id for state in runner.history.latest(10)] == [0, 1]


def test_step_and_scan_steps_have_equivalent_results():
    enable = Bool("Enable")
    light = Bool("Light")

    with Program(strict=False) as logic:
        with rung(enable):
            out(light)

    via_step = PLC(logic)
    via_scan_steps = PLC(logic)

    via_step.patch({"Enable": True})
    via_scan_steps.patch({"Enable": True})

    via_step.step()
    for _ in via_scan_steps.debug.scan_steps():
        pass

    assert via_step.current_state == via_scan_steps.current_state


def test_scan_steps_debug_yields_subroutine_branch_and_top_rung():
    sub_light = Bool("SubLight")
    branch_light = Bool("BranchLight")
    top_light = Bool("TopLight")

    with Program(strict=False) as logic:
        with subroutine("init_sub"):
            with rung():
                out(sub_light)

        with rung():
            call("init_sub")
            with branch():
                out(branch_light)
            out(top_light)

    runner = PLC(logic)
    steps = list(runner.debug.scan_steps_debug())

    boundary_steps = [step for step in steps if step.kind != "instruction"]
    assert [step.kind for step in boundary_steps] == ["rung", "subroutine", "branch"]
    assert [step.depth for step in boundary_steps] == [0, 1, 1]
    assert [step.rung_index for step in boundary_steps] == [0, 0, 0]
    assert boundary_steps[0].call_stack == ()
    assert boundary_steps[1].subroutine_name == "init_sub"
    assert boundary_steps[1].call_stack == ("init_sub",)
    assert boundary_steps[2].call_stack == ()
    assert runner.current_state.tags["SubLight"] is True
    assert runner.current_state.tags["BranchLight"] is True
    assert runner.current_state.tags["TopLight"] is True


def test_scan_steps_debug_handles_return_early_and_skips_later_subroutine_rungs():
    first = Bool("First")
    skipped = Bool("Skipped")
    done = Bool("Done")

    with Program(strict=False) as logic:
        with subroutine("work"):
            with rung():
                out(first)
            with rung():
                return_early()
            with rung():
                out(skipped)

        with rung():
            call("work")
            out(done)

    runner = PLC(logic)
    steps = list(runner.debug.scan_steps_debug())

    sub_steps = [step for step in steps if step.kind == "subroutine"]
    assert len(sub_steps) == 2
    assert all(step.subroutine_name == "work" for step in sub_steps)
    assert runner.current_state.tags["First"] is True
    assert runner.current_state.tags["Skipped"] is False
    assert runner.current_state.tags["Done"] is True


def test_scan_steps_debug_does_not_yield_unpowered_branch():
    enable = Bool("Enable")
    branch_out = Bool("BranchOut")
    top_out = Bool("TopOut")

    with Program(strict=False) as logic:
        with rung(enable):
            with branch():
                out(branch_out)
            out(top_out)

    runner = PLC(logic)
    runner.patch({"Enable": False})
    steps = list(runner.debug.scan_steps_debug())

    kinds = [step.kind for step in steps]
    assert [kind for kind in kinds if kind != "instruction"] == ["rung"]
    assert runner.current_state.tags["BranchOut"] is False


def test_scan_steps_debug_emits_branch_then_subroutine_then_rung():
    step = Int("Step")
    auto = Bool("Auto")
    branch_done = Bool("BranchDone")
    sub_light = Bool("SubLight")

    with Program(strict=False) as logic:
        with subroutine("sub"):
            with rung(step == 1):
                out(sub_light)

        with rung(step == 0):
            with branch(auto):
                out(branch_done)
                copy(1, step, oneshot=True)
            call("sub")

    runner = PLC(logic)
    runner.patch({"Step": 0, "Auto": True, "BranchDone": False, "SubLight": False})
    steps = list(runner.debug.scan_steps_debug())

    kinds = [entry.kind for entry in steps]
    assert [kind for kind in kinds if kind != "instruction"] == ["rung", "branch", "subroutine"]
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["BranchDone"] is True
    assert runner.current_state.tags["SubLight"] is True


def test_scan_steps_debug_solves_a_branch_when_it_reaches_it():
    enable = Bool("Enable")
    mode = Bool("Mode")
    branch_out = Bool("BranchOut")

    with Program(strict=False) as logic:
        with rung(enable):
            latch(mode)
            with branch(mode):
                out(branch_out)

    runner = PLC(logic)
    runner.patch({"Enable": True, "Mode": False, "BranchOut": False})
    steps = list(runner.debug.scan_steps_debug())

    # The branch reads Mode after the latch above it, so it is powered this scan.
    kinds = [step.kind for step in steps]
    assert [kind for kind in kinds if kind != "instruction"] == ["rung", "branch"]
    assert runner.current_state.tags["Mode"] is True
    assert runner.current_state.tags["BranchOut"] is True


def test_scan_steps_debug_emits_chained_builder_substeps_with_substep_only_trace():
    enable = Bool("Enable")
    down = Bool("Down")
    reset = Bool("Reset")
    clock = Bool("Clock")
    drum_step = Int("DrumStep")
    drum_acc = Int("DrumAcc")
    drum_done = Bool("DrumDone")
    drum_out1 = Bool("DrumOut1")
    drum_out2 = Bool("DrumOut2")
    drum_event1 = Bool("DrumEvent1")
    drum_event2 = Bool("DrumEvent2")
    jump = Bool("Jump")
    jog = Bool("Jog")
    bits = Block("C", TagType.BOOL, 1, 8)

    with Program(strict=False) as logic:
        with rung(enable):
            count_up(Ctr, preset=5).down(down).reset(reset)

        with rung(enable):
            count_down(Counter2, preset=5).reset(reset)

        with rung(enable):
            on_delay(Tmr, preset=50).reset(reset)

        with rung(enable):
            shift(bits.select(1, 4)).clock(clock).reset(reset)

        with rung(enable):
            event_drum(
                outputs=[drum_out1, drum_out2],
                events=[drum_event1, drum_event2],
                pattern=[[1, 0], [0, 1]],
                current_step=drum_step,
                completion_flag=drum_done,
            ).reset(reset).jump(jump, step=drum_step).jog(jog)

        with rung(enable):
            time_drum(
                outputs=[drum_out1, drum_out2],
                presets=[50, 50],
                pattern=[[1, 0], [0, 1]],
                current_step=drum_step,
                accumulator=drum_acc,
                completion_flag=drum_done,
            ).reset(reset).jump(jump, step=drum_step).jog(jog)

    runner = PLC(logic)
    runner.patch(
        {
            "Enable": True,
            "Down": True,
            "Reset": False,
            "Clock": True,
            "DrumEvent1": False,
            "DrumEvent2": False,
            "Jump": False,
            "Jog": False,
        }
    )
    instruction_steps = [
        step for step in runner.debug.scan_steps_debug() if step.kind == "instruction"
    ]

    assert [step.instruction_kind for step in instruction_steps] == [
        "Count Up",
        "Count Down",
        "Reset",
        "Count Down",
        "Reset",
        "Enable",
        "Reset",
        "Data",
        "Clock",
        "Reset",
        "Auto",
        "Reset",
        "Jump",
        "Jog",
        "Auto",
        "Reset",
        "Jump",
        "Jog",
    ]

    for step in instruction_steps:
        assert step.trace is not None
        regions = step.trace.regions
        assert len(regions) == 1
        region = regions[0]
        assert region.kind == "instruction"
        assert region.source.source_line == step.source_line
        assert region.source.end_line == step.source_line
        conditions = region.conditions
        assert len(conditions) == 1
        condition = conditions[0]
        assert condition.source_line == step.source_line
        assert isinstance(condition.expression, str) and condition.expression


def test_scan_steps_debug_instruction_helper_trace_reads_at_box_entry():
    enable = Bool("Enable")
    reset = Bool("Reset")

    with Program(strict=False) as logic:
        with rung(enable):
            latch(reset)
        with rung(enable).continued():
            on_delay(Tmr, preset=50).reset(reset)

    runner = PLC(logic, dt=0.010)
    runner.patch({"Enable": True, "Reset": False})

    steps = list(runner.debug.scan_steps_debug())
    reset_steps = [
        step for step in steps if step.kind == "instruction" and step.instruction_kind == "Reset"
    ]

    assert len(reset_steps) == 1
    reset_step = reset_steps[0]
    assert reset_step.trace is not None
    # The reset pin reads at box entry, after the latch on the wire above.
    condition = reset_step.trace.regions[0].conditions[0]
    assert condition.status == "true"
    assert condition.value is True
    assert runner.current_state.tags["Reset"] is True
    assert runner.current_state.tags["Timer_Acc"] == 0
