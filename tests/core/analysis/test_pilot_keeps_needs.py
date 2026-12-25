"""The backward trace keeps every unmet need of a timer or a counter.

An empty answer from the trace means that a need is already met. So each need must come out
as something to press or hold, or as a node that says why nothing can move it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

import pytest

from pyrung import (
    PLC,
    And,
    Bool,
    Counter,
    Int,
    Or,
    Program,
    Timer,
    call,
    copy,
    count_down,
    count_up,
    end_early,
    fall,
    forloop,
    latch,
    off_delay,
    on_delay,
    out,
    reset,
    return_early,
    rise,
    rung,
    subroutine,
)
from pyrung.core.analysis.graph import PlanStatus
from pyrung.core.analysis.pdg import build_program_graph
from pyrung.core.analysis.pilot.trace import trace_back, trace_relational
from pyrung.core.analysis.pilot.trace_tree import TraceNode
from pyrung.core.analysis.simplified import Atom

ONE_AND_TWO = pytest.mark.parametrize("count", [1, 2], ids=["one input", "two inputs"])


def _inputs(name: str, count: int) -> list[Bool]:
    return [Bool(f"{name}{i}", external=True) for i in range(count)]


def _plc(program: Callable[[], Any], start: Iterable[Bool] = (), scans: int = 2) -> tuple[PLC, Any]:
    """Return a PLC that ran *scans* scans with the inputs *start* on, and the program's goal."""
    with Program(strict=False) as logic:
        goal = program()
    plc = PLC(logic, dt=0.01)
    if start:
        plc.patch({tag.name: True for tag in start})
    for _ in range(scans):
        plc.step()
    return plc, goal


def _reached_by_the_trace(plc: PLC, goal: Any) -> dict[str, Any]:
    """Assert that a plan for *goal* needs no last resort and no restart. Return its last tags."""
    plan = plc.how(goal, max_scans=3000)
    assert plan.status is PlanStatus.REACHED, plan.reason
    assert plan.last_resort is None
    assert plan.restart is None
    return dict(plan.replay().state.tags)


# ---------------------------------------------------------------------------
# The enable
# ---------------------------------------------------------------------------


@ONE_AND_TWO
def test_a_threshold_on_acc_holds_the_enable(count: int) -> None:
    timer, hit = Timer("T"), Bool("Hit")

    def program() -> Any:
        with rung(*_inputs("Run", count)):
            on_delay(timer, 5000)
        with rung(timer.Acc >= 2000):
            latch(hit)
        return hit

    assert _reached_by_the_trace(*_plc(program))["Hit"] is True


@ONE_AND_TWO
def test_a_step_before_the_timer_is_taken_and_its_guard_is_held(count: int) -> None:
    timer, step, hit = Timer("T"), Int("Step"), Bool("Hit")

    def program() -> Any:
        with rung(Bool("Start", external=True), step == 0):
            copy(1, step)
        with rung(step == 1, *_inputs("Guard", count)):
            on_delay(timer, 5000)
        with rung(timer.Acc >= 2000):
            latch(hit)
        return hit

    assert _reached_by_the_trace(*_plc(program))["Hit"] is True


@ONE_AND_TWO
def test_a_call_that_starts_the_timer_is_made(count: int) -> None:
    timer = Timer("T")

    def program() -> Any:
        with rung(*_inputs("Call", count)):
            call("timing")
        with subroutine("timing"):
            with rung():
                on_delay(timer, 5000)
        return timer.Acc >= 2000

    assert _reached_by_the_trace(*_plc(program))["T_Acc"] >= 2000


@ONE_AND_TWO
@pytest.mark.parametrize("result", ["Acc", "Done"])
def test_a_return_above_the_timer_is_kept_from_firing(count: int, result: str) -> None:
    timer, skip = Timer("T"), _inputs("Skip", count)

    def program() -> Any:
        with rung(Bool("Call", external=True)):
            call("timing")
        with subroutine("timing"):
            with rung(*skip):
                return_early()
            with rung(Bool("Go", external=True)):
                on_delay(timer, 1000)
        return timer.Done if result == "Done" else timer.Acc >= 500

    assert _reached_by_the_trace(*_plc(program, skip))["T_Acc"] >= 500


@ONE_AND_TWO
@pytest.mark.parametrize("result", ["Acc", "Done"])
def test_a_guard_is_held_while_the_step_comes_by_itself(count: int, result: str) -> None:
    """The trace must show the guard before the step is on, or the plan waits without it."""
    before, timer, step = Timer("Before"), Timer("T"), Int("Step")

    def program() -> Any:
        with rung():
            on_delay(before, 1000)
        with rung(before.Done, step == 0):
            copy(1, step)
        with rung(step == 1, *_inputs("Guard", count)):
            on_delay(timer, 1000)
        return timer.Done if result == "Done" else timer.Acc >= 500

    plc, goal = _plc(program)

    assert _reached_by_the_trace(plc, goal)["T_Acc"] >= 500
    assert plc.how(goal, max_scans=3000).total_scans < 300


def test_a_call_inside_a_loop_needs_the_loop_to_run() -> None:
    timer, loops = Timer("T"), Int("Loops", external=True, min=0, max=3)

    def program() -> Any:
        with rung(Bool("Go", external=True)):
            with forloop(loops):
                call("timing")
        with subroutine("timing"):
            with rung(Bool("Run", external=True)):
                on_delay(timer, 1000)
        return timer.Acc >= 500

    assert _reached_by_the_trace(*_plc(program))["T_Acc"] >= 500


def test_an_end_above_the_timer_is_kept_from_firing() -> None:
    timer, halt = Timer("T"), Bool("Halt", external=True)

    def program() -> Any:
        with rung(halt):
            end_early()
        with rung(Bool("Go", external=True)):
            on_delay(timer, 1000)
        return timer.Acc >= 500

    assert _reached_by_the_trace(*_plc(program, [halt]))["T_Acc"] >= 500


@ONE_AND_TWO
def test_an_off_delay_that_was_never_enabled_is_enabled_once(count: int) -> None:
    timer = Timer("Tof")

    def program() -> Any:
        with rung(*_inputs("Go", count)):
            off_delay(timer, 3000)
        return timer.Acc >= 2000

    assert _reached_by_the_trace(*_plc(program))["Tof_Acc"] >= 2000


@ONE_AND_TWO
def test_an_off_delay_behind_a_second_rung_is_enabled_once(count: int) -> None:
    timer, hit = Timer("Tof"), Bool("Hit")

    def program() -> Any:
        with rung(*_inputs("Go", count)):
            off_delay(timer, 3000)
        with rung(timer.Acc >= 2000):
            latch(hit)
        return hit

    assert _reached_by_the_trace(*_plc(program))["Hit"] is True


# ---------------------------------------------------------------------------
# The reset
# ---------------------------------------------------------------------------


@ONE_AND_TWO
def test_a_latch_that_holds_a_counter_in_reset_is_cleared(count: int) -> None:
    counter, hold, arm = Counter("C"), Bool("Hold"), Bool("Arm", external=True)

    def program() -> Any:
        with rung(arm):
            latch(hold)
        with rung(*_inputs("Release", count)):
            reset(hold)
        with rung(Bool("Pulse", external=True)):
            count_up(counter, 2).reset(hold)
        return counter.Done

    assert _reached_by_the_trace(*_plc(program, [arm]))["C_Done"] is True


@ONE_AND_TWO
def test_a_counter_with_a_negative_preset_only_needs_its_reset_off(count: int) -> None:
    """Acc is 0, so it is already past -5. The plan should not ask for a count."""
    counter, resets = Counter("C"), _inputs("Rst", count)

    def program() -> Any:
        with rung(Bool("Pulse", external=True)):
            count_up(counter, -5).reset(And(*resets))
        return counter.Done

    plc, goal = _plc(program, resets)
    tags = _reached_by_the_trace(plc, goal)

    assert tags["C_Done"] is True
    assert tags["C_Acc"] == 0
    assert "Pulse" not in str(plc.how(goal, max_scans=3000))


@ONE_AND_TWO
def test_a_down_counter_with_a_negative_preset_counts_once_its_reset_is_off(count: int) -> None:
    counter, resets = Counter("C"), _inputs("Rst", count)

    def program() -> Any:
        with rung(Bool("Pulse", external=True)):
            count_down(counter, -5).reset(And(*resets))
        return counter.Done

    assert _reached_by_the_trace(*_plc(program, resets))["C_Acc"] == -5


@ONE_AND_TWO
@pytest.mark.parametrize("result", ["Acc", "Done"])
def test_a_retentive_timer_is_let_out_of_reset(count: int, result: str) -> None:
    timer, resets = Timer("T"), _inputs("Rst", count)

    def program() -> Any:
        with rung(Bool("Go", external=True)):
            on_delay(timer, 1000).reset(And(*resets))
        return timer.Done if result == "Done" else timer.Acc >= 500

    assert _reached_by_the_trace(*_plc(program, resets))["T_Acc"] >= 500


# ---------------------------------------------------------------------------
# Back below a value
# ---------------------------------------------------------------------------


@ONE_AND_TWO
@pytest.mark.parametrize("result", ["Acc", "Done"])
def test_a_timer_that_is_past_the_value_is_let_go_of(count: int, result: str) -> None:
    timer, run = Timer("T"), _inputs("Run", count)

    def program() -> Any:
        with rung(*run):
            on_delay(timer, 20)
        return ~timer.Done if result == "Done" else timer.Acc < 10

    assert _reached_by_the_trace(*_plc(program, run, 5))["T_Acc"] == 0


@ONE_AND_TWO
def test_a_timer_that_is_past_an_exact_value_starts_again(count: int) -> None:
    timer, run = Timer("T"), _inputs("Run", count)

    def program() -> Any:
        with rung(*run):
            on_delay(timer, 2000)
        return timer.Acc == 50

    assert _reached_by_the_trace(*_plc(program, run, 12))["T_Acc"] == 50


@ONE_AND_TWO
@pytest.mark.parametrize("result", ["Acc", "Done"])
def test_a_counter_that_is_at_the_value_is_reset(count: int, result: str) -> None:
    """``Acc < 1`` is unmet at Acc 1. Another count would only move Acc further away."""
    counter, pulse = Counter("C"), Bool("Pulse", external=True)

    def program() -> Any:
        with rung(pulse):
            count_up(counter, 1).reset(And(*_inputs("Rst", count)))
        return ~counter.Done if result == "Done" else counter.Acc < 1

    assert _reached_by_the_trace(*_plc(program, [pulse], 4))["C_Acc"] == 0


@pytest.mark.parametrize("edge", [rise, fall])
def test_an_edge_reset_adds_nothing_to_hold(edge: Any) -> None:
    timer = Timer("T")

    def program() -> Any:
        with rung(Bool("Go", external=True)):
            on_delay(timer, 1000).reset(edge(Bool("Rst", external=True)))
        return timer.Acc >= 500

    plc, goal = _plc(program)

    assert _reached_by_the_trace(plc, goal)["T_Acc"] >= 500
    assert "Rst" not in str(plc.how(goal, max_scans=3000))


# ---------------------------------------------------------------------------
# What nothing can move
# ---------------------------------------------------------------------------


def _trace(plc: PLC, goal: Atom, steerable: Iterable[str]) -> TraceNode:
    graph = build_program_graph(plc.program)
    return trace_relational(goal, dict(plc.state.tags), graph, plc.program, frozenset(steerable))


def _stuck_timer(load: bool) -> PLC:
    """Stuck seals only itself in, so nothing starts the timer. *load* adds a copy into its Acc."""
    timer, stuck = Timer("T"), Bool("Stuck")

    def program() -> None:
        with rung(stuck):
            out(stuck)
        with rung(stuck, Bool("Go", external=True)):
            on_delay(timer, 5000)
        if load:
            with rung(Bool("Load", external=True)):
                copy(3000, timer.Acc)

    return _plc(program)[0]


def test_an_enable_that_nothing_can_turn_on_stays_in_the_trace() -> None:
    tree = _trace(_stuck_timer(load=False), Atom("T_Acc", "ge", 2000), ["Go"])

    assert any(node.tag == "Stuck" and not node.satisfied for node in tree.iter_nodes())
    plan = _stuck_timer(load=False).how(Timer("T").Acc >= 2000, max_scans=500)
    assert plan.status is PlanStatus.STOPPED


def test_another_rung_that_writes_acc_is_used_when_the_timer_cannot_run() -> None:
    plc = _stuck_timer(load=True)

    assert _reached_by_the_trace(plc, Timer("T").Acc >= 2000)["T_Acc"] == 3000


def test_a_value_that_a_timer_cannot_reach_says_so() -> None:
    """An on delay starts at 0 and counts up, so its Acc never reaches -5."""
    timer = Timer("T")

    def program() -> None:
        with rung(Bool("Go", external=True)):
            on_delay(timer, 1000)

    tree = _trace(_plc(program)[0], Atom("T_Acc", "le", -5), ["Go"])

    assert not tree.satisfied
    assert "T_Acc" in tree.note


def test_an_enable_that_the_trace_cannot_follow_says_so() -> None:
    timer, level, low = Timer("T"), Int("Level", external=True), Int("Low", external=True)

    def program() -> None:
        with rung(Or(level + low > 10, level + low < -10)):
            on_delay(timer, 1000)

    plc = _plc(program)[0]
    graph = build_program_graph(plc.program)
    tree = trace_back(
        "T_Done", True, dict(plc.state.tags), graph, plc.program, frozenset(["Level", "Low"])
    )

    assert not tree.satisfied
    assert "cannot follow" in tree.note


def test_a_timer_that_needs_only_one_more_scan_leaves_that_wait_in_the_trace() -> None:
    """The preset drops to 0 while the enable is on, so nothing is left to press."""
    timer, preset = Timer("T"), Int("Preset", external=True)
    go = Bool("Go", external=True)

    def program() -> None:
        with rung(go):
            on_delay(timer, preset)

    plc = _plc(program)[0]
    plc.patch({"Preset": 5000})
    plc.step()
    plc.patch({"Go": True})
    plc.step()
    tags = {**plc.state.tags, "Preset": 0}
    tree = trace_back(
        "T_Done", True, tags, build_program_graph(plc.program), plc.program, frozenset(["Go"])
    )

    assert [leaf.tag for leaf in tree.leaves() if not leaf.satisfied] == ["T_Done"]
    assert any(leaf.advance is not None for leaf in tree.leaves())
