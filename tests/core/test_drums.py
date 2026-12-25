from __future__ import annotations

import random
from collections.abc import Callable
from typing import Any

import pytest

from pyrung.core import (
    PLC,
    Bool,
    CompiledPLC,
    Dint,
    Int,
    Program,
    Timer,
    branch,
    event_drum,
    latch,
    on_delay,
    out,
    reset,
    rung,
    scan_trace,
    time_drum,
    time_event_drum,
)
from tests.core.scan_loop_counts import NEVER
from tests.patching import patch_names


def test_event_drum_requires_reset_builder() -> None:
    enable = Bool("Enable")
    step = Int("Step")
    done = Bool("Done")
    y1 = Bool("Y1")
    e1 = Bool("E1")

    with pytest.raises(RuntimeError, match="event_drum"):
        with Program():
            with rung(enable):
                event_drum(
                    outputs=[y1],
                    events=[e1],
                    pattern=[[1]],
                    current_step=step,
                    completion_flag=done,
                )


def test_time_drum_requires_reset_builder() -> None:
    enable = Bool("Enable")
    step = Int("Step")
    acc = Int("Acc")
    done = Bool("Done")
    y1 = Bool("Y1")

    with pytest.raises(RuntimeError, match="time_drum"):
        with Program():
            with rung(enable):
                time_drum(
                    outputs=[y1],
                    presets=[100],
                    pattern=[[1]],
                    current_step=step,
                    accumulator=acc,
                    completion_flag=done,
                )


def test_drum_is_terminal_in_flow() -> None:
    enable = Bool("Enable")
    reset = Bool("Reset")
    step = Int("Step")
    done = Bool("Done")
    y1 = Bool("Y1")
    e1 = Bool("E1")
    light = Bool("Light")

    with pytest.raises(RuntimeError, match="has pins, so it ends its rung"):
        with Program():
            with rung(enable):
                event_drum(
                    outputs=[y1],
                    events=[e1],
                    pattern=[[1]],
                    current_step=step,
                    completion_flag=done,
                ).reset(reset)
                out(light)


def test_event_drum_paused_takes_jump_jog_and_reset_without_writing_outputs(
    runner_factory,
) -> None:
    enable = Bool("Enable")
    reset = Bool("Reset")
    jump = Bool("Jump")
    jog = Bool("Jog")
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
                pattern=[
                    [1, 0],
                    [0, 1],
                ],
                current_step=step,
                completion_flag=done,
            ).reset(reset).jump(jump, step=1).jog(jog)

    runner = runner_factory(logic)
    runner.patch(
        {"Enable": True, "Reset": False, "Jump": False, "Jog": False, "E1": False, "E2": False}
    )
    runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Y1"] is True
    assert runner.current_state.tags["Y2"] is False

    runner.patch({"E1": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2
    assert runner.current_state.tags["Y1"] is False
    assert runner.current_state.tags["Y2"] is True

    # While paused, the jump and jog still act on their edges, and the jump acts last (to step 1).
    # The paused drum leaves its outputs as they are.
    runner.patch({"Enable": False, "Jump": True, "Jog": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Y1"] is False
    assert runner.current_state.tags["Y2"] is True

    # Reset is a level and wins, paused or not. It turns every output off.
    runner.patch({"Reset": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Done"] is False
    assert runner.current_state.tags["Y1"] is False
    assert runner.current_state.tags["Y2"] is False

    # Step 1's output comes on when the reset ends and the rung is true.
    runner.patch({"Reset": False, "Enable": True})
    runner.step()
    assert runner.current_state.tags["Y1"] is True
    assert runner.current_state.tags["Y2"] is False


def test_event_drum_event_must_see_new_rising_edge_after_step_entry(runner_factory) -> None:
    enable = Bool("Enable")
    reset = Bool("Reset")
    step = Int("Step")
    done = Bool("Done")
    y1 = Bool("Y1")
    y2 = Bool("Y2")
    y3 = Bool("Y3")
    e1 = Bool("E1")
    e2 = Bool("E2")
    e3 = Bool("E3")

    with Program() as logic:
        with rung(enable):
            event_drum(
                outputs=[y1, y2, y3],
                events=[e1, e2, e3],
                pattern=[
                    [1, 0, 0],
                    [0, 1, 0],
                    [0, 0, 1],
                ],
                current_step=step,
                completion_flag=done,
            ).reset(reset)

    runner = runner_factory(logic)
    runner.patch({"Enable": True, "Reset": False, "E1": False, "E2": True, "E3": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"E1": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2

    runner.patch({"E1": False, "E2": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2

    runner.patch({"E2": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 2

    runner.patch({"E2": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 3


def test_event_drum_events_read_at_box_entry(runner_factory) -> None:
    """An event latched on the wire above the drum steps the drum on the same scan."""
    enable = Bool("Enable")
    reset = Bool("Reset")
    go = Bool("Go")
    event = Bool("Event")
    step = Int("Step")
    done = Bool("Done")
    y1 = Bool("Y1")
    y2 = Bool("Y2")

    with Program() as logic:
        with rung(enable):
            with branch(go):
                latch(event)
        with rung(enable).continued():
            event_drum(
                outputs=[y1, y2],
                events=[event, event],
                pattern=[[1, 0], [0, 1]],
                current_step=step,
                completion_flag=done,
            ).reset(reset)

    runner = runner_factory(logic)
    runner.patch({"Enable": True, "Reset": False, "Go": False, "Event": False})

    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"Go": True})
    runner.step()
    assert runner.current_state.tags["Event"] is True
    assert runner.current_state.tags["Step"] == 2


def test_time_drum_reset_wins_then_jump_beats_jog(runner_factory) -> None:
    enable = Bool("Enable")
    reset = Bool("Reset")
    jump = Bool("Jump")
    jog = Bool("Jog")
    step = Int("Step")
    acc = Int("Acc")
    done = Bool("Done")
    y1 = Bool("Y1")
    y2 = Bool("Y2")
    y3 = Bool("Y3")
    y4 = Bool("Y4")

    with Program() as logic:
        with rung(enable):
            time_drum(
                outputs=[y1, y2, y3, y4],
                presets=[1, 1, 1, 1],
                pattern=[
                    [1, 0, 0, 0],
                    [0, 1, 0, 0],
                    [0, 0, 1, 0],
                    [0, 0, 0, 1],
                ],
                current_step=step,
                accumulator=acc,
                completion_flag=done,
            ).reset(reset).jump(jump, step=3).jog(jog)

    runner = runner_factory(logic)
    runner.patch({"Enable": False, "Reset": False, "Jump": False, "Jog": False})
    runner.step()

    # Reset wins and drops the scan's jump and jog. The drum is on step 1 with every output off.
    runner.patch({"Enable": True, "Reset": True, "Jump": True, "Jog": True})
    runner.step()

    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Acc"] == 0
    assert not any(runner.current_state.tags[f"Y{i}"] for i in range(1, 5))

    # The dropped edges are spent, so holding them through the end of the reset does nothing.
    # The scan where the reset ends is a return scan. It writes step 1's row and does not move.
    runner.patch({"Reset": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Y1"] is True

    # Step 1's 1 ms preset runs out on the next scan.
    runner.patch({"Jump": False, "Jog": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 2
    assert runner.current_state.tags["Y2"] is True

    # When the jump and jog come on one scan, the jump (to step 3) wins.
    runner.patch({"Jump": True, "Jog": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 3
    assert runner.current_state.tags["Acc"] == 0
    assert runner.current_state.tags["Y3"] is True


def test_time_drum_completion_outputs_stay_off_through_a_jump_until_a_jog(
    runner_factory,
) -> None:
    with Program() as logic:
        with rung(Bool("Enable")):
            time_drum(
                outputs=[Bool("Y1"), Bool("Y2")],
                presets=[20, 20],
                pattern=[[1, 0], [0, 1]],
                current_step=Int("Step"),
                accumulator=Int("Acc"),
                completion_flag=Bool("Done"),
            ).reset(Bool("Reset")).jump(Bool("Jump"), step=1).jog(Bool("Jog"))

    runner = runner_factory(logic, dt=0.010)
    runner.patch({"Enable": True})
    for _ in range(3):  # the first scan has dt 0
        runner.step()
    assert runner.current_state.tags["Step"] == 2
    assert runner.current_state.tags["Y2"] is True
    runner.step()
    assert runner.current_state.tags["Y2"] is True
    runner.step()
    assert runner.current_state.tags["Done"] is True
    assert runner.current_state.tags["Y1"] is False
    assert runner.current_state.tags["Y2"] is False
    runner.step()
    assert runner.current_state.tags["Y2"] is False

    # A jump moves the step and clears its time. The outputs stay off.
    runner.patch({"Jump": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Acc"] == 0
    assert runner.current_state.tags["Done"] is True
    assert runner.current_state.tags["Y1"] is False

    # A jog turns the outputs back on. Step 2's output is on and the flag is still on.
    runner.patch({"Jump": False, "Jog": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2
    assert runner.current_state.tags["Acc"] == 0
    assert runner.current_state.tags["Done"] is True
    assert runner.current_state.tags["Y2"] is True


def test_event_drum_own_end_does_nothing_under_the_flag(runner_factory) -> None:
    """A jump leaves a completed drum's flag on, and the flag stops the drum's own logic.

    The step's event does nothing (``drum_settle/event_drum_after_completion``)."""
    with Program() as logic:
        with rung(Bool("Enable")):
            event_drum(
                outputs=[Bool("Y1"), Bool("Y2")],
                events=[Bool("E1"), Bool("E2")],
                pattern=[[1, 0], [0, 1]],
                current_step=Int("Step"),
                completion_flag=Bool("Done"),
            ).reset(Bool("Reset")).jump(Bool("Jump"), step=1)

    runner = runner_factory(logic)
    runner.patch({"Enable": True})
    runner.step()
    runner.patch({"E1": True})
    runner.step()
    runner.patch({"E1": False, "E2": True})
    runner.step()
    assert runner.current_state.tags["Done"] is True
    assert runner.current_state.tags["Y2"] is False

    runner.patch({"E2": False, "Jump": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Y1"] is False

    runner.patch({"Jump": False, "E1": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Done"] is True
    assert runner.current_state.tags["Y1"] is False
    assert runner.current_state.tags["Y2"] is False


def test_time_drum_jump_reads_at_box_entry(runner_factory) -> None:
    """A jump latched on the wire above the drum moves the drum on the same scan."""
    enable = Bool("Enable")
    reset = Bool("Reset")
    jump = Bool("Jump")
    step = Int("Step")
    acc = Int("Acc")
    done = Bool("Done")
    y1 = Bool("Y1")
    y2 = Bool("Y2")

    with Program() as logic:
        with rung(enable):
            latch(jump)
        with rung(enable).continued():
            time_drum(
                outputs=[y1, y2],
                presets=[1000, 1000],
                pattern=[[1, 0], [0, 1]],
                current_step=step,
                accumulator=acc,
                completion_flag=done,
            ).reset(reset).jump(jump, step=2)

    runner = runner_factory(logic, dt=0.010)
    runner.patch({"Enable": True, "Reset": False, "Jump": False})

    runner.step()
    assert runner.current_state.tags["Jump"] is True
    assert runner.current_state.tags["Step"] == 2


def test_time_drum_ignores_jump_target_out_of_range(runner_factory) -> None:
    enable = Bool("Enable")
    reset = Bool("Reset")
    jump = Bool("Jump")
    step = Int("Step")
    acc = Int("Acc")
    done = Bool("Done")
    y1 = Bool("Y1")

    with Program() as logic:
        with rung(enable):
            time_drum(
                outputs=[y1],
                presets=[1000],
                pattern=[[1]],
                current_step=step,
                accumulator=acc,
                completion_flag=done,
            ).reset(reset).jump(jump, step=99)

    runner = runner_factory(logic)
    runner.patch({"Enable": True, "Reset": False, "Jump": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"Jump": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 1


def test_event_drum_completion_sticky_until_reset(runner_factory) -> None:
    enable = Bool("Enable")
    reset = Bool("Reset")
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
            ).reset(reset)

    runner = runner_factory(logic)
    runner.patch({"Enable": True, "Reset": False, "E1": False, "E2": False})
    runner.step()
    runner.patch({"E1": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2

    runner.patch({"E1": False, "E2": True})
    runner.step()
    assert runner.current_state.tags["Done"] is True

    # Completion turns every output off, and the outputs stay off.
    assert runner.current_state.tags["Y1"] is False
    assert runner.current_state.tags["Y2"] is False

    runner.patch({"E2": False})
    runner.step()
    assert runner.current_state.tags["Done"] is True
    assert runner.current_state.tags["Y2"] is False

    runner.patch({"Reset": True})
    runner.step()
    assert runner.current_state.tags["Done"] is False
    assert runner.current_state.tags["Y1"] is False

    runner.patch({"Reset": False})
    runner.step()
    assert runner.current_state.tags["Y1"] is True


def test_time_drum_accumulates_and_resets_accumulator_on_step_transition(runner_factory) -> None:
    enable = Bool("Enable")
    reset = Bool("Reset")
    step = Int("Step")
    acc = Int("Acc")
    done = Bool("Done")
    y1 = Bool("Y1")
    y2 = Bool("Y2")

    with Program() as logic:
        with rung(enable):
            time_drum(
                outputs=[y1, y2],
                presets=[50, 100],
                pattern=[[1, 0], [0, 1]],
                current_step=step,
                accumulator=acc,
                completion_flag=done,
            ).reset(reset)

    runner = runner_factory(logic, dt=0.010)
    runner.patch({"Enable": True, "Reset": False})

    for _ in range(4):
        runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Acc"] == 30

    runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Acc"] == 40

    runner.step()
    assert runner.current_state.tags["Step"] == 2
    assert runner.current_state.tags["Acc"] == 0
    assert runner.current_state.tags["Y2"] is True

    runner.step()
    runner.step()
    runner.step()
    assert runner.current_state.tags["Acc"] == 30


def _time_event_drum_program(
    presets: list[int | Int | None], events: list[Bool | None], *, latch_event: Bool | None = None
) -> Program:
    pattern = [[step == row for step in range(len(presets))] for row in range(len(presets))]
    with Program(strict=False) as logic:
        if latch_event is not None:
            with rung(Bool("Enable")):
                with branch(Bool("Go")):
                    latch(latch_event)
        drum_rung = rung(Bool("Enable"))
        if latch_event is not None:
            drum_rung.continued()
        with drum_rung:
            time_event_drum(
                outputs=[Bool(f"Y{i + 1}") for i in range(len(presets))],
                presets=presets,
                events=events,
                pattern=pattern,
                current_step=Int("Step"),
                accumulator=Int("Acc"),
                completion_flag=Bool("Done"),
            ).reset(Bool("Reset"))
    return logic


def test_time_event_drum_requires_reset_builder() -> None:
    with pytest.raises(RuntimeError, match="time_event_drum"):
        with Program():
            with rung(Bool("Enable")):
                time_event_drum(
                    outputs=[Bool("Y1")],
                    presets=[100],
                    events=[None],
                    pattern=[[1]],
                    current_step=Int("Step"),
                    accumulator=Int("Acc"),
                    completion_flag=Bool("Done"),
                )


@pytest.mark.parametrize(
    ("presets", "events", "match"),
    [
        ([100, None], [None, None], "step 2 needs a preset, an event, or both"),
        ([100, 200], [None], "has 2 steps but 1 events"),
        ([100, 200, 300], [None, None], "has 2 steps but 3 presets"),
    ],
)
def test_time_event_drum_rejects_bad_steps(
    presets: list[int | None], events: list[Bool | None], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        with Program():
            with rung(Bool("Enable")):
                time_event_drum(
                    outputs=[Bool("Y1"), Bool("Y2")],
                    presets=presets,
                    events=events,
                    pattern=[[1, 0], [0, 1]],
                    current_step=Int("Step"),
                    accumulator=Int("Acc"),
                    completion_flag=Bool("Done"),
                ).reset(Bool("Reset"))


def test_time_event_drum_timed_step_waits_for_its_event_while_acc_counts(runner_factory) -> None:
    runner = runner_factory(_time_event_drum_program([50, 100], [Bool("E1"), None]), dt=0.010)
    runner.patch({"Enable": True})

    for _ in range(8):
        runner.step()
    # The step's time runs out at 50 ms. The step waits for E1 while Acc keeps counting.
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Acc"] == 70

    runner.patch({"E1": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2
    assert runner.current_state.tags["Acc"] == 0
    assert runner.current_state.tags["Y2"] is True


def test_time_event_drum_level_event_already_on_ends_step_when_time_is_up(runner_factory) -> None:
    runner = runner_factory(_time_event_drum_program([30, 100], [Bool("E1"), None]), dt=0.010)
    runner.patch({"Enable": True, "E1": True})

    for _ in range(3):
        runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Acc"] == 20

    runner.step()
    assert runner.current_state.tags["Step"] == 2


def test_time_event_drum_event_only_steps_follow_the_level(runner_factory) -> None:
    runner = runner_factory(
        _time_event_drum_program([None, None, 40], [Bool("E1"), Bool("E1"), None]), dt=0.010
    )
    runner.patch({"Enable": True})
    runner.step()
    runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Acc"] == 0  # a step with no preset does not run a timer

    # A level held across two event-only steps ends one step per scan.
    runner.patch({"E1": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2
    runner.step()
    assert runner.current_state.tags["Step"] == 3
    assert runner.current_state.tags["Acc"] == 0

    for _ in range(4):
        runner.step()
    assert runner.current_state.tags["Done"] is True
    assert runner.current_state.tags["Step"] == 3
    assert not any(runner.current_state.tags[f"Y{i}"] for i in range(1, 4))

    runner.patch({"Reset": True})
    runner.step()
    assert runner.current_state.tags["Done"] is False
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Acc"] == 0


def test_time_event_drum_outputs_stay_off_after_completion_until_a_jog(
    runner_factory,
) -> None:
    with Program() as logic:
        with rung(Bool("Enable")):
            time_event_drum(
                outputs=[Bool("Y1"), Bool("Y2")],
                presets=[None, None],
                events=[Bool("E1"), Bool("E2")],
                pattern=[[1, 0], [0, 1]],
                current_step=Int("Step"),
                accumulator=Int("Acc"),
                completion_flag=Bool("Done"),
            ).reset(Bool("Reset")).jump(Bool("Jump"), step=1).jog(Bool("Jog"))

    runner = runner_factory(logic, dt=0.010)
    runner.patch({"Enable": True, "E1": True})
    runner.step()  # the first scan is a return scan: it writes step 1's row and does not move
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Y1"] is True
    runner.step()
    assert runner.current_state.tags["Step"] == 2
    assert runner.current_state.tags["Y2"] is True

    runner.patch({"E2": True})
    runner.step()
    assert runner.current_state.tags["Done"] is True
    assert runner.current_state.tags["Y2"] is False

    # The last event is a level. When it goes off, the outputs do not come back.
    runner.patch({"E2": False})
    runner.step()
    assert runner.current_state.tags["Y2"] is False

    # While paused, a jump still acts. Only an enabled drum writes its outputs.
    runner.patch({"Enable": False, "E1": False, "Jump": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Y1"] is False

    # When enabled again, the drum is still complete. The jump left its outputs off.
    runner.patch({"Enable": True, "Jump": False})
    runner.step()
    assert runner.current_state.tags["Step"] == 1
    assert runner.current_state.tags["Done"] is True
    assert runner.current_state.tags["Y1"] is False

    # A jog turns them back on.
    runner.patch({"Jog": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 2
    assert runner.current_state.tags["Done"] is True
    assert runner.current_state.tags["Y2"] is True


def test_time_event_drum_events_read_at_box_entry(runner_factory) -> None:
    """An event latched on the wire above the drum steps the drum on the same scan."""
    event = Bool("E1")
    runner = runner_factory(
        _time_event_drum_program([None, 100], [event, None], latch_event=event), dt=0.010
    )
    runner.patch({"Enable": True})

    runner.step()
    assert runner.current_state.tags["Step"] == 1

    runner.patch({"Go": True})
    runner.step()
    assert runner.current_state.tags["E1"] is True
    assert runner.current_state.tags["Step"] == 2


def test_time_event_drum_tag_presets_jump_and_jog(runner_factory) -> None:
    with Program() as logic:
        with rung(Bool("Enable")):
            time_event_drum(
                outputs=[Bool("Y1"), Bool("Y2"), Bool("Y3")],
                presets=[Int("P1"), None, 20],
                events=[None, Bool("E2"), Bool("E3")],
                pattern=[[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                current_step=Int("Step"),
                accumulator=Int("Acc"),
                completion_flag=Bool("Done"),
            ).reset(Bool("Reset")).jump(Bool("Jump"), step=3).jog(Bool("Jog"))

    runner = runner_factory(logic, dt=0.010)
    runner.patch({"Enable": True, "P1": 20})
    for _ in range(3):
        runner.step()
    assert runner.current_state.tags["Step"] == 2

    runner.patch({"Jog": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 3
    assert runner.current_state.tags["Acc"] == 0

    runner.patch({"Jog": False, "Reset": True})
    runner.step()
    runner.patch({"Reset": False, "Jump": True})
    runner.step()
    assert runner.current_state.tags["Step"] == 3
    assert runner.current_state.tags["Y3"] is True


def _long_run_time_program(kind: str) -> Program:
    with Program(strict=False) as logic:
        with rung(Bool("Enable")):
            if kind == "time":
                time_drum(
                    outputs=[Bool("Y1"), Bool("Y2"), Bool("Y3")],
                    presets=[500, 300, 700],
                    unit="ms",
                    pattern=[[1, 0, 0], [0, 1, 0], [0, 1, 1]],
                    current_step=Int("Step"),
                    accumulator=Int("Acc"),
                    completion_flag=Bool("Done"),
                ).reset(Bool("Reset")).jump(Bool("Jump"), step=2).jog(Bool("Jog"))
            else:
                time_event_drum(
                    outputs=[Bool("Y1"), Bool("Y2"), Bool("Y3")],
                    presets=[500, None, 700],
                    events=[None, Bool("E2"), Bool("E3")],
                    unit="ms",
                    pattern=[[1, 0, 0], [0, 1, 0], [0, 1, 1]],
                    current_step=Int("Step"),
                    accumulator=Int("Acc"),
                    completion_flag=Bool("Done"),
                ).reset(Bool("Reset")).jump(Bool("Jump"), step=2).jog(Bool("Jog"))
        with rung(Bool("Y3")):
            out(Bool("Lamp"))
        with rung(Bool("Done")):
            out(Bool("DoneLamp"))
    return logic


def _long_run_event_program() -> Program:
    with Program(strict=False) as logic:
        with rung(Bool("Enable")):
            event_drum(
                outputs=[Bool("Y1"), Bool("Y2")],
                events=[Bool("E1"), Bool("E2")],
                pattern=[[1, 0], [0, 1]],
                current_step=Int("Step"),
                completion_flag=Bool("Done"),
            ).reset(Bool("Reset")).jump(Bool("Jump"), step=1).jog(Bool("Jog"))
        with rung(Bool("Y2")):
            out(Bool("Lamp"))
    return logic


@pytest.mark.parametrize("kind", ["time", "time_event"])
def test_time_drums_complete_pause_and_reset_over_long_runs(kind: str) -> None:
    """Long ``run_for`` windows, in the loop: ``make test-fold`` checks them scan by scan."""
    plc = PLC(_long_run_time_program(kind), dt=0.01)
    patch_names(plc, {"Enable": True, "E3": True})
    plc.run_for(0.4)
    patch_names(plc, {"E2": True})
    plc.run_for(3.0)  # The drum completes, outputs off, timing clamped.
    assert plc.current_state.tags["Done"] is True
    assert plc.current_state.tags["Y3"] is False
    # While paused, jog and jump still act.
    patch_names(plc, {"Enable": False, "Jump": True})
    plc.run_for(0.5)
    assert plc.current_state.tags["Step"] == 2
    patch_names(plc, {"Enable": True, "Jump": False})
    plc.run_for(2.0)
    patch_names(plc, {"Jog": True})
    plc.run_for(1.0)
    patch_names(plc, {"Reset": True, "Jog": False})
    plc.run_for(0.5)
    assert plc.current_state.tags["Y1"] is False
    patch_names(plc, {"Reset": False})
    plc.run_for(5.0)


def test_event_drum_completes_pauses_and_resets_over_long_runs() -> None:
    plc = PLC(_long_run_event_program(), dt=0.01)
    plc.patch({"Enable": True})
    plc.run_for(0.5)
    plc.patch({"E1": True})
    plc.run_for(0.5)
    plc.patch({"E2": True})
    plc.run_for(0.5)
    assert plc.current_state.tags["Y2"] is False
    plc.patch({"Enable": False, "Jump": True})
    plc.run_for(0.5)
    plc.patch({"Enable": True, "Jump": False})
    plc.run_for(0.5)
    assert plc.current_state.tags["Step"] == 1
    assert plc.current_state.tags["Y1"] is False  # a jump leaves a completed drum's outputs off
    plc.patch({"Jog": True})
    plc.run_for(0.5)
    assert plc.current_state.tags["Step"] == 2
    assert plc.current_state.tags["Y2"] is True
    plc.patch({"Reset": True, "Jog": False})
    plc.run_for(0.5)
    plc.patch({"Reset": False})
    plc.run_for(0.5)


@pytest.mark.parametrize("kind", ["event", "time", "time_event"])
def test_drum_reads_its_pins_before_it_corrects_an_invalid_step(kind: str) -> None:
    """Check that a box reads its pins before it writes anything (the live row solve's order).

    A jump pin keyed on the uncorrected step must see that step.
    """
    step = Int("Step")
    builder_args = {
        "outputs": [Bool("Y1"), Bool("Y2"), Bool("Y3")],
        "pattern": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
        "current_step": step,
        "completion_flag": Bool("Done"),
    }
    with Program(strict=False) as logic:
        with rung(Bool("Enable")):
            if kind == "event":
                drum = event_drum(events=[Bool("E1"), Bool("E2"), Bool("E3")], **builder_args)
            elif kind == "time":
                drum = time_drum(presets=[1000] * 3, accumulator=Int("Acc"), **builder_args)
            else:
                drum = time_event_drum(
                    presets=[1000] * 3,
                    events=[None] * 3,
                    accumulator=Int("Acc"),
                    **builder_args,
                )
            drum.reset(Bool("Reset")).jump(Bool("Go"), step == 7, step=3)

    plc = PLC(logic)
    plc.patch({"Step": 7})
    plc.step()
    assert plc.current_state.tags["Step"] == 7  # paused with no jump: nothing is corrected
    plc.patch({"Enable": True, "Go": True})
    plc.step()
    assert plc.current_state.tags["Step"] == 3


@pytest.mark.parametrize("backend", [PLC, CompiledPLC], ids=["interpreted", "compiled"])
@pytest.mark.parametrize("kind", ["event", "time", "time_event"])
def test_drum_reads_its_jump_step_before_it_moves(kind: str, backend) -> None:
    """Check that the jump step's value is read with the pins, before the drum writes.

    Here the jump step is the drum's own step register. The step advances, and the jump
    on the same scan takes the drum to the step it read on entry.
    """
    step = Int("Step")
    builder_args = {
        "outputs": [Bool("Y1"), Bool("Y2"), Bool("Y3")],
        "pattern": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
        "current_step": step,
        "completion_flag": Bool("Done"),
    }
    with Program(strict=False) as logic:
        with rung(Bool("Enable")):
            if kind == "event":
                drum = event_drum(events=[Bool("E1"), Bool("E2"), Bool("E3")], **builder_args)
            elif kind == "time":
                drum = time_drum(presets=[1000] * 3, accumulator=Int("Acc"), **builder_args)
            else:
                drum = time_event_drum(
                    presets=[1000] * 3,
                    events=[None] * 3,
                    accumulator=Int("Acc"),
                    **builder_args,
                )
            drum.reset(Bool("Reset")).jump(Bool("Go"), step=step)

    plc = backend(logic)
    patch_names(plc, {"Enable": True})
    plc.step()
    assert plc.current_state.tags["Step"] == 1
    patch_names(plc, {"E1": True, "Acc": 1000, "Go": True})
    plc.step()
    assert plc.current_state.tags["Step"] == 1


# -- when a drum writes: on a move, on completing, or as its rung comes back ----

DRUM_KINDS = ["event", "time", "time_event"]
BACKENDS = [PLC, CompiledPLC]


def _two_step_drum(kind: str, jump_step: Any = 1) -> Program:
    """Build a 2-step drum (A on step 1, B on step 2) under ``Enable``.

    A rung above the drum can reset its outputs. Its steps end only by a jog here, or by a
    jump or E1/E2."""
    args = {
        "outputs": [Bool("A"), Bool("B")],
        "pattern": [[1, 0], [0, 1]],
        "current_step": Int("Step"),
        "completion_flag": Bool("Done"),
    }
    with Program(strict=False) as logic:
        with rung(Bool("ClearA")):
            reset(Bool("A"))
        with rung(Bool("ClearB")):
            reset(Bool("B"))
        with rung(Bool("Enable")):
            if kind == "event":
                drum = event_drum(events=[Bool("E1"), Bool("E2")], **args)
            elif kind == "time":
                drum = time_drum(presets=[30_000, 30_000], accumulator=Int("Acc"), **args)
            else:
                drum = time_event_drum(
                    presets=[30_000, 30_000],
                    events=[None, None],
                    accumulator=Int("Acc"),
                    **args,
                )
            drum.reset(Bool("Reset")).jump(Bool("Go"), step=jump_step).jog(Bool("Jog"))
    return logic


def _on_step_two(kind: str, backend: type, jump_step: Any = 1) -> PLC | CompiledPLC:
    plc = backend(_two_step_drum(kind, jump_step), dt=0.01)
    plc.patch({"Enable": True})
    plc.step()
    assert _snapshot(plc)[:3] == (1, True, False)
    plc.patch({"Jog": True})
    plc.step()
    plc.patch({"Jog": False})
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)
    return plc


def _snapshot(plc: PLC | CompiledPLC) -> tuple[int, bool, bool, bool]:
    tags = plc.current_state.tags
    return tags["Step"], tags["A"], tags["B"], tags["Done"]


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_running_drum_does_not_rewrite_its_row(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend)
    plc.patch({"ClearB": True})
    plc.step()
    plc.patch({"ClearB": False})
    for _ in range(3):
        plc.step()
        assert _snapshot(plc) == (2, False, False, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_rung_coming_back_writes_the_row(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend)
    plc.patch({"Enable": False, "ClearB": True})
    plc.step()
    plc.patch({"ClearB": False})
    plc.step()
    assert _snapshot(plc) == (2, False, False, False)
    plc.patch({"Enable": True})
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_reset_ending_under_a_true_rung_writes_step_one(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend)
    plc.patch({"Reset": True})
    plc.step()
    assert _snapshot(plc) == (1, False, False, False)
    plc.patch({"Reset": False})
    plc.step()
    assert _snapshot(plc) == (1, True, False, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_step_written_while_running_is_no_move(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend)
    plc.patch({"Step": 1})
    plc.step()
    assert _snapshot(plc) == (1, False, True, False)
    plc.step()
    assert _snapshot(plc) == (1, False, True, False)
    # The next move starts from the step that the register holds.
    plc.patch({"Jog": True})
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_bad_step_corrects_with_no_output_write(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend)
    plc.patch({"Step": 5})
    plc.step()
    assert _snapshot(plc) == (1, False, True, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_jog_on_a_bad_step_leaves_that_scan_alone(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend)
    plc.patch({"Step": 5, "Jog": True})
    acc_before = plc.current_state.tags.get("Acc", 0)
    plc.step()
    assert _snapshot(plc) == (5, False, True, False)
    assert plc.current_state.tags.get("Acc", 0) == acc_before
    plc.step()
    assert _snapshot(plc) == (1, False, True, False)
    # The correction keeps Acc and keeps timing. The frozen scan did not.
    if kind != "event":
        assert plc.current_state.tags["Acc"] == acc_before + 10
    plc.step()
    assert _snapshot(plc) == (1, False, True, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_jog_on_a_bad_step_of_a_paused_drum_does_nothing(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend)
    plc.patch({"Enable": False, "Step": 5, "Jog": True})
    plc.step()
    assert _snapshot(plc) == (5, False, True, False)
    plc.step()
    assert _snapshot(plc) == (5, False, True, False)
    # When the rung comes back, the drum corrects the step and writes step 1's row.
    plc.patch({"Enable": True})
    plc.step()
    assert _snapshot(plc) == (1, True, False, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_jump_acts_on_a_bad_step_under_a_jog(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend)
    plc.patch({"Step": 5, "Jog": True, "Go": True})
    plc.step()
    assert _snapshot(plc) == (1, True, False, False)


# -- a jump to a step the drum does not have takes the scan ----------------------
#
# Read on a CLICK (``bad_jump/bad_target_takes_the_scan``, 2026-11-06, and
# ``drum_branch/jump_to_bad_step`` Result3): that scan has no jog, no correction and no
# time or event of the drum's own. The next scan runs as if nothing happened.


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
@pytest.mark.parametrize("target", [0, 9])
def test_a_jump_to_a_bad_step_drops_the_scans_jog(kind: str, backend: type, target: int) -> None:
    plc = _on_step_two(kind, backend, jump_step=target)
    plc.patch({"Jog": True, "Go": True})
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)
    # The jog's edge has been used up.
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", ["time", "time_event"])
def test_a_jump_to_a_bad_step_drops_the_scans_time(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend, jump_step=9)
    plc.patch({"Acc": 30_000, "Go": True})
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)
    assert plc.current_state.tags["Acc"] == 30_000
    # On the next scan the time is up and the last step completes.
    plc.step()
    assert _snapshot(plc) == (2, False, False, True)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_a_jump_to_a_bad_step_on_a_bad_step_waits_to_correct(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend, jump_step=9)
    plc.patch({"Step": 5, "Go": True})
    plc.step()
    assert _snapshot(plc) == (5, False, True, False)
    plc.step()
    assert _snapshot(plc) == (1, False, True, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_jog_on_the_last_step_completes(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend)
    acc_before = plc.current_state.tags.get("Acc", 0)
    plc.patch({"Jog": True})
    plc.step()
    assert _snapshot(plc) == (2, False, False, True)
    # The drum stays on the step. A timed step keeps its time and stops counting.
    if kind != "event":
        assert plc.current_state.tags["Acc"] == acc_before
    plc.patch({"Jog": False})
    plc.step()
    assert _snapshot(plc) == (2, False, False, True)
    # A further jog does nothing. A value that another writer left stays.
    plc.patch({"B": True, "Jog": True})
    plc.step()
    assert _snapshot(plc) == (2, False, True, True)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_jog_on_the_last_step_of_a_paused_drum_completes(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend)
    plc.patch({"Enable": False, "Jog": True})
    plc.step()
    assert _snapshot(plc) == (2, False, False, True)
    plc.patch({"Enable": True, "Jog": False})
    plc.step()
    assert _snapshot(plc) == (2, False, False, True)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_jump_beats_a_jog_on_the_last_step(kind: str, backend: type) -> None:
    plc = _on_step_two(kind, backend)
    plc.patch({"Jog": True, "Go": True})
    plc.step()
    assert _snapshot(plc) == (1, True, False, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", ["time", "time_event"])
def test_timed_completion_writes_all_off_once(kind: str, backend: type) -> None:
    """The time on a completed last step stays up scan after scan.

    Only the scan that completes the drum turns its outputs off."""
    plc = _on_step_two(kind, backend)
    plc.patch({"Acc": 30_000})
    plc.step()
    assert _snapshot(plc) == (2, False, False, True)
    plc.patch({"B": True})
    plc.step()
    assert _snapshot(plc) == (2, False, True, True)


# -- a step's preset: read on every scan the step times --------------------------
#
# Read on a CLICK (``drum_limits/preset_from_ds``, ``drum_ds/ds_preset_ends``,
# 2026-11-12): lowering a DS preset below Acc mid-step ends the step, and a preset of 0
# or below ends it at once.


def _preset_drum(kind: str, presets: list[Any]) -> Program:
    """Build a 2-step timed drum under ``Enable`` with *presets*. ``Go`` jumps to step 1."""
    args = {
        "outputs": [Bool("A"), Bool("B")],
        "pattern": [[1, 0], [0, 1]],
        "current_step": Int("Step"),
        "completion_flag": Bool("Done"),
    }
    with Program(strict=False) as logic:
        with rung(Bool("Enable")):
            if kind == "time":
                drum = time_drum(presets=presets, accumulator=Int("Acc"), **args)
            else:
                drum = time_event_drum(
                    presets=presets, events=[None, None], accumulator=Int("Acc"), **args
                )
            drum.reset(Bool("Reset")).jump(Bool("Go"), step=1)
    return logic


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", ["time", "time_event"])
def test_a_tag_preset_lowered_under_acc_ends_the_step_that_scan(kind: str, backend: type) -> None:
    plc = backend(_preset_drum(kind, [Int("P"), 30_000]), dt=0.01)
    plc.patch({"Enable": True, "P": 1000})
    for _ in range(4):
        plc.step()
    assert plc.current_state.tags["Acc"] == 30
    plc.patch({"P": 20})
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)
    assert plc.current_state.tags["Acc"] == 0


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", ["time", "time_event"])
def test_a_tag_preset_raised_mid_step_extends_the_step(kind: str, backend: type) -> None:
    plc = backend(_preset_drum(kind, [Int("P"), 30_000]), dt=0.01)
    plc.patch({"Enable": True, "P": 50})
    for _ in range(4):
        plc.step()
    assert plc.current_state.tags["Acc"] == 30
    plc.patch({"P": 100})
    for _ in range(6):
        plc.step()
    assert _snapshot(plc) == (1, True, False, False)
    assert plc.current_state.tags["Acc"] == 90
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", ["time", "time_event"])
@pytest.mark.parametrize("preset", [0, -5])
def test_a_tag_preset_of_zero_or_below_ends_step_one_at_once(
    kind: str, backend: type, preset: int
) -> None:
    plc = backend(_preset_drum(kind, [Int("P"), 30_000]), dt=0.01)
    plc.patch({"Enable": True, "P": preset})
    plc.step()
    assert _snapshot(plc) == (1, True, False, False)
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)
    # After a reset, step 1 ends again on its first timing scan.
    plc.patch({"Reset": True})
    plc.step()
    assert _snapshot(plc) == (1, False, False, False)
    plc.patch({"Reset": False})
    plc.step()
    assert _snapshot(plc) == (1, True, False, False)
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", ["time", "time_event"])
@pytest.mark.parametrize("preset", [0, -5])
def test_a_tag_preset_of_zero_or_below_ends_a_step_entered_by_a_move(
    kind: str, backend: type, preset: int
) -> None:
    plc = backend(_preset_drum(kind, [10, Int("P")]), dt=0.01)
    plc.patch({"Enable": True, "P": preset})
    plc.step()
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)
    # Step 2 is the last step. It ends on its first timing scan, and the drum completes.
    plc.step()
    assert _snapshot(plc) == (2, False, False, True)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", ["time", "time_event"])
def test_a_step_written_to_the_register_ends_on_its_own_preset(kind: str, backend: type) -> None:
    """A write to the step register is not a move, so Acc carries over to the step written."""
    plc = backend(_preset_drum(kind, [Int("P"), Int("Q")]), dt=0.01)
    plc.patch({"Enable": True, "P": 1000, "Q": 20})
    for _ in range(4):
        plc.step()
    plc.patch({"Step": 2})
    plc.step()
    tags = plc.current_state.tags
    assert (tags["Step"], tags["Acc"], tags["Done"]) == (2, 40, True)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", ["time", "time_event"])
@pytest.mark.parametrize("beside_a_tag", [False, True], ids=["literal", "beside_a_tag"])
@pytest.mark.parametrize("preset", [0, -5])
def test_a_constant_preset_of_zero_or_below_ends_its_step_at_once(
    kind: str, backend: type, beside_a_tag: bool, preset: int
) -> None:
    """``drum_preset/literal_zero``: the first scan on which the step times ends it.

    A CLICK ended the step at once for the constant 0. pyrung also ends it at once for -5.
    That choice was not read on a CLICK.
    """
    second = Int("P") if beside_a_tag else 30_000
    plc = backend(_preset_drum(kind, [preset, second]), dt=0.01)
    patch_names(plc, {"Enable": True, "P": 30_000})
    plc.step()
    assert _snapshot(plc) == (1, True, False, False)
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)
    assert plc.current_state.tags["Acc"] == 0


# -- a pin and the step's own end on one scan ------------------------------------
#
# Measured on a CLICK (``drum_pins``, 2026-11-05): a pin's move takes the scan.
# If the drum's own logic ran before the pins, it would read step 3 and a completed flag.


def _three_step_drum_with_events(kind: str) -> Program:
    """Build a 3-step drum whose steps end by E1, E2 and E3. A jump goes to step 1."""
    args = {
        "outputs": [Bool("A"), Bool("B")],
        "pattern": [[1, 0], [0, 1], [1, 1]],
        "current_step": Int("Step"),
        "completion_flag": Bool("Done"),
    }
    events = [Bool("E1"), Bool("E2"), Bool("E3")]
    with Program(strict=False) as logic:
        with rung(Bool("Enable")):
            if kind == "event":
                drum = event_drum(events=events, **args)
            else:
                drum = time_event_drum(
                    presets=[None, None, None],
                    events=events,
                    accumulator=Int("Acc"),
                    **args,
                )
            drum.reset(Bool("Reset")).jump(Bool("Go"), step=1).jog(Bool("Jog"))
    return logic


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", ["event", "time_event"])
def test_an_event_and_a_jog_on_one_scan_move_one_step(kind: str, backend: type) -> None:
    plc = backend(_three_step_drum_with_events(kind), dt=0.01)
    plc.patch({"Enable": True})
    plc.step()
    assert _snapshot(plc) == (1, True, False, False)
    plc.patch({"E1": True, "Jog": True})
    plc.step()
    assert _snapshot(plc) == (2, False, True, False)


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("kind", ["event", "time_event"])
def test_a_jump_and_a_last_step_event_on_one_scan_do_not_complete(kind: str, backend: type) -> None:
    plc = backend(_three_step_drum_with_events(kind), dt=0.01)
    plc.patch({"Enable": True})
    plc.step()
    for _ in range(2):
        plc.patch({"Jog": True})
        plc.step()
        plc.patch({"Jog": False})
        plc.step()
    assert _snapshot(plc) == (3, True, True, False)
    plc.patch({"E3": True, "Go": True})
    plc.step()
    assert _snapshot(plc) == (1, True, False, False)


# -- the same routine on both backends and in the guarded loop -------------------


def _busy_drum(kind: str, zero: bool = False) -> Program:
    """Build a 3-step drum with every pin and short times, so its own ends come often.

    With *zero*, step 2 of a timed drum has the constant preset 0, which ends it at once.
    """
    args = {
        "outputs": [Bool("A"), Bool("B")],
        "pattern": [[1, 0], [0, 1], [1, 1]],
        "current_step": Int("Step"),
        "completion_flag": Bool("Done"),
    }
    with Program(strict=False) as logic:
        with rung(Bool("ClearA")):
            reset(Bool("A"))
        with rung(Bool("Enable")):
            if kind == "event":
                drum = event_drum(events=[Bool("E1"), Bool("E2"), Bool("E3")], **args)
            elif kind == "time":
                drum = time_drum(
                    presets=[30, 0 if zero else 50, Int("Preset", default=40)],
                    accumulator=Int("Acc"),
                    **args,
                )
            else:
                drum = time_event_drum(
                    presets=[30, 0 if zero else None, Int("Preset", default=40)],
                    events=[None, Bool("E2"), Bool("E3")],
                    accumulator=Int("Acc"),
                    **args,
                )
            drum.reset(Bool("Reset")).jump(Bool("Go"), step=Int("Target")).jog(Bool("Jog"))
    return logic


def _random_patch(rng: random.Random) -> dict[str, bool | int]:
    """Return what one scan finds changed: pins, events, and writes to what the drum owns."""
    patch: dict[str, bool | int] = {}
    for name, odds in (
        ("Enable", 0.9),
        ("Reset", 0.05),
        ("Go", 0.1),
        ("Jog", 0.15),
        ("E1", 0.3),
        ("E2", 0.3),
        ("E3", 0.3),
        ("ClearA", 0.1),
    ):
        patch[name] = rng.random() < odds
    patch["Target"] = rng.randrange(0, 5)
    if rng.random() < 0.08:
        patch["Step"] = rng.choice([0, 1, 2, 3, 5])
    if rng.random() < 0.05:
        patch["Done"] = rng.random() < 0.5
    if rng.random() < 0.05:
        patch["Acc"] = rng.choice([0, 25, 1000])
    if rng.random() < 0.05:
        patch["B"] = rng.random() < 0.5
    if rng.random() < 0.1:
        patch["Preset"] = rng.choice([-5, 0, 20, 40, 60])
    return patch


def _drum_view(plc: PLC | CompiledPLC) -> dict[str, object]:
    """Return the drum's tags and memory. An absent entry reads as its default."""
    state = plc.current_state
    view: dict[str, object] = {
        name: state.tags.get(name, default)
        for name, default in (
            ("Step", 0),
            ("Acc", 0),
            ("Done", False),
            ("A", False),
            ("B", False),
        )
    }
    view.update(
        (key, value)
        for key, value in state.memory.items()
        if key.startswith(("_drum_", "_frac:")) and value
    )
    return view


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("kind", [*DRUM_KINDS, "time zero", "time_event zero"])
def test_backends_agree_scan_by_scan(kind: str, seed: int) -> None:
    """Whatever a scan finds, both backends end the scan the same, down to the drum's memory."""
    rng = random.Random(f"{kind}{seed}")
    base, _, zero = kind.partition(" ")
    interpreted = PLC(_busy_drum(base, bool(zero)), dt=0.01)
    compiled = CompiledPLC(_busy_drum(base, bool(zero)), dt=0.01)
    for scan in range(300):
        patch = _random_patch(rng)
        patch_names(interpreted, patch)
        patch_names(compiled, patch)
        interpreted.step()
        compiled.step()
        assert _drum_view(compiled) == _drum_view(interpreted), (scan, patch)


def _waiting_drum(kind: str, rung_above: Callable[[], None], enable: Bool) -> Program:
    """Build a 2-step drum with a rung above it. Its steps take 50 s, so a long run holds it."""
    args = {
        "outputs": [Bool("A"), Bool("B")],
        "pattern": [[1, 0], [0, 1]],
        "current_step": Int("Step"),
        "completion_flag": Bool("Done"),
    }
    with Program(strict=False) as logic:
        rung_above()
        with rung(enable):
            if kind == "event":
                drum = event_drum(events=[Bool("E1"), Bool("E2")], **args)
            elif kind == "time":
                drum = time_drum(presets=[50_000, 50_000], accumulator=Dint("Acc"), **args)
            else:
                drum = time_event_drum(
                    presets=[50_000, None],
                    events=[Bool("E1"), Bool("E2")],
                    accumulator=Dint("Acc"),
                    **args,
                )
            drum.reset(Bool("Reset")).jog(Bool("Jog"))
    return logic


def _equal_stepping(
    build: Callable[[], Program], segments: list[tuple[dict[str, bool | int], int]]
) -> PLC:
    """Apply each segment's patch and then its scans, in the loop and stepped. The ends match."""
    looped = PLC(build(), dt=0.01)
    stepped = PLC(build(), dt=0.01)
    before = scan_trace.TOTALS["loop scans"]
    for patch, scans in segments:
        patch_names(looped, patch)
        patch_names(stepped, patch)
        looped.run_until(NEVER, max_cycles=scans, jit=True)
        stepped.run_until(NEVER, max_cycles=scans, jit=False)
        assert looped.state.scan_id == stepped.state.scan_id
        assert dict(looped.state.tags) == dict(stepped.state.tags)
        assert dict(looped.state.memory) == dict(stepped.state.memory)
    assert scan_trace.TOTALS["loop scans"] > before
    return looped


@pytest.mark.usefixtures("loop_from_first_scan")
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_long_runs_through_what_a_drum_answers_to_equal_stepping(kind: str) -> None:
    """A return, a flag set and cleared from outside, a pause, a jog and a reset, each
    followed by a long hold."""
    plc = _equal_stepping(
        lambda: _waiting_drum(kind, lambda: None, Bool("Enable")),
        [
            ({"Enable": True}, 300),
            ({"Done": True}, 300),
            ({"E1": True, "Acc": 60_000}, 300),
            ({"Done": False}, 300),
            ({"Enable": False, "E1": False}, 300),
            ({"Enable": True, "E2": True}, 300),
            ({"Jog": True}, 300),
            ({"Jog": False, "Reset": True}, 300),
            ({"Reset": False}, 300),
            ({"Step": 7}, 300),
        ],
    )
    assert plc.state.tags["Step"] in {1, 2}


@pytest.mark.usefixtures("loop_from_first_scan")
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_a_rung_returning_inside_a_long_run_writes_the_row_on_that_scan(kind: str) -> None:
    """The timer's Done brings the rung back inside the run, so the loop must leave its hold."""
    late = Timer("Late")

    def above() -> None:
        with rung(Bool("Start")):
            on_delay(late, 2_000)

    plc = _equal_stepping(
        lambda: _waiting_drum(kind, above, late.Done),
        [({"Start": True, "E1": True}, 500)],
    )
    assert plc.state.tags["A"] or plc.state.tags["B"]


@pytest.mark.usefixtures("loop_from_first_scan")
@pytest.mark.parametrize("kind", DRUM_KINDS)
def test_a_flag_cleared_inside_a_long_run_frees_the_drum_on_that_scan(kind: str) -> None:
    """A completed drum holds with nothing moving until a rung clears its flag mid-run."""
    late = Timer("Late")

    def above() -> None:
        with rung(Bool("Start")):
            on_delay(late, 2_000)
        with rung(late.Done):
            reset(Bool("Done"))

    plc = _equal_stepping(
        lambda: _waiting_drum(kind, above, Bool("Enable")),
        [
            ({"Enable": True}, 3),
            ({"Jog": True}, 1),
            ({"Jog": False}, 1),
            ({"Jog": True}, 1),
            ({"Jog": False, "Start": True}, 500),
        ],
    )
    assert plc.state.tags["Step"] == 2
    assert plc.state.tags["Done"] is False


@pytest.mark.usefixtures("loop_from_first_scan")
@pytest.mark.parametrize("kind", ["time", "time_event"])
def test_a_tag_preset_lowered_inside_a_long_run_holds_until_the_step_changes(kind: str) -> None:
    """The step keeps the preset it read. A jump mid-run reads the new one."""
    plc = _equal_stepping(
        lambda: _preset_drum(kind, [Int("P"), Int("P")]),
        [
            ({"Enable": True, "P": 30_000}, 300),
            ({"P": 1000}, 300),
            ({"Go": True}, 50),
            ({"Go": False}, 300),
        ],
    )
    assert plc.state.tags["Done"] is True
