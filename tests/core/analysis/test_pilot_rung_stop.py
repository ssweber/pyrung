"""how() and a program that stops itself.

A rung that sets ``sys.cmd_mode_stop`` ends the recording. The next scan is a restart
with scan ids from 0. A plan covers the scans of one recording, so how() says the program
stopped. It does not step over the stop, and it does not plan a route that stepping would
never run.
"""

from __future__ import annotations

import pytest

from pyrung import PLC, Bool, Int, Program, Timer, latch, math, on_delay, out, rung
from pyrung.core import AvoidCheckError
from pyrung.core.analysis.graph import PlanStatus
from pyrung.core.analysis.pilot import pilot_events
from pyrung.core.system_points import system

StopTimer = Timer("StopTimer")
LampTimer = Timer("LampTimer")
Lamp = Bool("Lamp")
Start, Arm, Done, Tick, Count, Kill = (
    Bool("Start"),
    Bool("Arm"),
    Bool("Done"),
    Bool("Tick"),
    Int("Count"),
    Bool("Kill"),
)


@pytest.mark.parametrize(
    "stop_at, lamp_at",
    [(100, 300), (20_000, 30_000)],
    ids=["interpreted", "at the end of a stretch"],
)
def test_a_stop_before_the_target_is_the_answer(stop_at: int, lamp_at: int) -> None:
    with Program() as logic:
        with rung():
            on_delay(StopTimer, preset=stop_at)
        with rung(StopTimer.Done):
            out(system.sys.cmd_mode_stop)
        with rung():
            on_delay(LampTimer, preset=lamp_at)
        with rung(LampTimer.Done):
            out(Lamp)
    plc = PLC(logic, dt=0.001)

    # Stepped: the program stops one scan after the timer is done and starts again from
    # nothing, so the lamp never comes on.
    stepped = plc.fork()
    while stepped._running:
        stepped.step()
    assert stepped.state.scan_id == stop_at + 1
    for _ in range(lamp_at // 100):
        stepped.step()
    assert stepped.state.scan_id == lamp_at // 100

    plan = plc.how(Lamp, max_scans=4000)
    assert plan.status is PlanStatus.STOPPED
    assert plan.reason == (
        f"the program stopped itself at scan {stop_at + 1}. Its next scan would restart it, "
        "and how() does not plan across a restart."
    )


def test_the_returned_fork_is_not_a_search() -> None:
    # The stop comes after the target. The search never reaches it, but the caller does.
    with Program() as logic:
        with rung():
            on_delay(LampTimer, preset=50)
        with rung(LampTimer.Done):
            out(Lamp)
        with rung(Lamp):
            on_delay(StopTimer, preset=5)
        with rung(StopTimer.Done):
            out(system.sys.cmd_mode_stop)
    plc = PLC(logic, dt=0.001)
    plan = plc.how(Lamp, max_scans=4000)
    assert plan.status is PlanStatus.REACHED
    fork = plan.fork
    assert fork._coast_memo is None
    assert fork._search_refuses_restart is False
    assert fork.fork()._search_refuses_restart is False

    stepped = plc.fork()
    for _ in range(fork.state.scan_id):
        stepped.step()
    assert stepped.state.tags == fork.state.tags
    for _ in range(40):
        fork.step()
        stepped.step()
        assert stepped.state.scan_id == fork.state.scan_id
        assert stepped.state.tags == fork.state.tags
    assert fork.state.scan_id < 40, "the restart happened, as stepping restarts"


def _a_count_that_only_a_wait_reaches(stop_at: int) -> tuple[PLC, Bool]:
    """Build a program that how() reaches Hit in only by waiting, and that stops itself.

    A ring of five bits moves Tally once in ten scans, so Hit comes on in scan 313.  Scans and
    Tally keep their values through a restart.  The STOP command comes on when Scans is
    *stop_at*, so the PLC is in STOP one scan later.
    """
    ring = [Bool(f"R{i}") for i in range(5)]
    tally, hit, scans = Int("Tally"), Bool("Hit"), Int("Scans")
    with Program(strict=False) as logic:
        for i in range(4, 0, -1):
            with rung(ring[i - 1]):
                out(ring[i])
        with rung(~ring[-1]):
            out(ring[0])
        with rung(ring[0], ~ring[1]):
            math(tally + 1, tally)
        with rung(tally == 40):
            latch(hit)
        with rung():
            math(scans + 1, scans)
        with rung(scans == stop_at):
            out(system.sys.cmd_mode_stop)
    plc = PLC(logic, dt=0.01)
    plc.step()
    return plc, hit


@pytest.mark.parametrize(
    "stop_at", [150, 202, 300], ids=["in a wait", "at the end of a wait", "in a later wait"]
)
def test_a_wait_of_the_last_resort_ends_at_a_stop(stop_at: int) -> None:
    plc, hit = _a_count_that_only_a_wait_reaches(stop_at)

    plan = plc.how(hit, max_scans=3000)

    assert plan.status is PlanStatus.STOPPED
    assert plan.fork is None


def test_a_wait_of_the_last_resort_reaches_a_goal_in_the_scan_that_stops() -> None:
    plc, hit = _a_count_that_only_a_wait_reaches(312)
    stepped = plc.fork()
    while stepped.mode == "run":
        stepped.step()
    assert stepped.state.scan_id == 313
    assert stepped.state.tags["Hit"] is True

    plan = plc.how(hit, max_scans=3000)

    assert plan.status is PlanStatus.REACHED
    assert plan.fork.state.scan_id == 313
    assert plan.fork.state.tags == stepped.state.tags


def _stop_by_calling_stop(plc: PLC) -> None:
    plc.stop()


def _stop_from_the_program(plc: PLC) -> None:
    # The PLC reads the stop bit one scan after the program writes it.
    plc.patch({"Kill": True})
    plc.step()
    plc.step()


def _patch_the_count(plc: PLC) -> None:
    plc.patch({"Count": 3})


def _force_the_count(plc: PLC) -> None:
    plc.force("Count", 45)


def _keep_a_forced_input_on_run(plc: PLC) -> None:
    plc.keep_forces_on_run = True
    plc.force("Start", True)


def _wait_for_nothing(plc: PLC) -> None:
    pass


def _counting_program() -> Program:
    with Program(strict=False) as logic:
        with rung(~Tick):
            out(Tick)
        with rung(Tick):
            math(Count + 1, Count)
        with rung(Start, Arm, Count > 40):
            latch(Done)
        with rung(Kill):
            out(system.sys.cmd_mode_stop)
    return logic


@pytest.mark.parametrize(
    "stop, then",
    [
        (_stop_by_calling_stop, _wait_for_nothing),
        (_stop_by_calling_stop, _patch_the_count),
        (_stop_by_calling_stop, _force_the_count),
        (_stop_by_calling_stop, _keep_a_forced_input_on_run),
        (_stop_from_the_program, _patch_the_count),
        (_stop_from_the_program, _keep_a_forced_input_on_run),
    ],
    ids=[
        "stop",
        "stop, patch",
        "stop, force",
        "stop, forced input kept on run",
        "program stop, patch",
        "program stop, forced input kept on run",
    ],
)
def test_how_on_a_plc_in_stop_says_stopped(stop, then) -> None:
    plc = PLC(_counting_program(), dt=0.01)
    for _ in range(50):
        plc.step()
    stop(plc)
    then(plc)
    assert plc.mode == "stop"
    scan_id = plc.state.scan_id
    state = plc.state

    plan = plc.how(Done, max_scans=500)

    assert plan.status is PlanStatus.STOPPED
    assert plan.fork is None
    assert plan.anchor_scan == scan_id
    assert plan.reason == (
        f"the PLC is in STOP at scan {scan_id}. Its next scan would restart it, "
        "and how() does not plan across a restart."
    )
    assert str(plan).startswith("Stopped before reaching Done=True.")
    assert plc.state is state


@pytest.mark.parametrize("then", [_patch_the_count, _force_the_count], ids=["patch", "force"])
def test_how_says_stopped_when_the_waiting_scan_stops_the_plc(then) -> None:
    # The program writes the stop bit on scan 51. The scan that applies the patch or force
    # is therefore the scan that stops.
    plc = PLC(_counting_program(), dt=0.01)
    for _ in range(50):
        plc.step()
    plc.patch({"Kill": True})
    plc.step()
    then(plc)
    assert plc.mode == "run"

    plan = plc.how(Done, max_scans=500)

    assert plan.status is PlanStatus.STOPPED
    assert plan.last_resort is None
    assert plan.reason == (
        "the program stopped itself at scan 52. Its next scan would restart it, "
        "and how() does not plan across a restart."
    )


@pytest.mark.parametrize(
    "stop, then",
    [
        (_stop_by_calling_stop, _patch_the_count),
        (_stop_from_the_program, _keep_a_forced_input_on_run),
    ],
    ids=["stop, patch", "program stop, forced input kept on run"],
)
def test_pilot_events_on_a_plc_in_stop_stream_only_the_stop(stop, then) -> None:
    plc = PLC(_counting_program(), dt=0.01)
    for _ in range(50):
        plc.step()
    stop(plc)
    then(plc)
    scan_id = plc.state.scan_id
    state = plc.state
    reason = (
        f"the PLC is in STOP at scan {scan_id}. Its next scan would restart it, "
        "and how() does not plan across a restart."
    )

    events = list(pilot_events(plc, Done, max_scans=500))
    seen = []
    plc.how(Done, max_scans=500, on_event=seen.append)

    assert [event.kind for event in events] == ["stuck", "finished"]
    assert all(event.scan == scan_id for event in events)
    assert events[0].data["reason"] == reason
    assert events[1].data["reason"] == reason
    assert events[1].data["reached"] is False
    assert events[1].data["work"] is None
    assert seen == events
    assert plc.state is state


def test_a_goal_that_already_holds_is_reached_in_stop() -> None:
    plc = PLC(_counting_program(), dt=0.01)
    for _ in range(50):
        plc.step()
    _stop_by_calling_stop(plc)
    _patch_the_count(plc)
    assert plc.mode == "stop"
    assert plc.state.tags["Count"] > 10
    state = plc.state

    plan = plc.how(Count > 10, max_scans=500)
    events = list(pilot_events(plc, Count > 10, max_scans=500))

    assert plan.status is PlanStatus.REACHED
    assert plan.reachable
    assert plan.fork is not None
    assert plan.journey == ()
    assert [event.kind for event in events] == ["started", "finished"]
    assert events[1].data["reached"] is True
    assert events[1].data["reason"] == "target reached"
    assert events[1].data["work"] is not None
    assert plc.state is state


def test_reached_in_stop_applies_nothing_that_is_waiting() -> None:
    plc = PLC(_counting_program(), dt=0.01)
    for _ in range(50):
        plc.step()
    _stop_by_calling_stop(plc)
    _patch_the_count(plc)

    plan = plc.how(Count > 10, max_scans=500)

    assert str(plan) == "Reached Count > 10 in 0 scans."
    assert plan.session_inputs == {}
    assert plan.waiting_overrides == ()


@pytest.mark.parametrize("goal_is_not", [False, True], ids=["tag", "not tag"])
def test_a_tag_no_rung_uses_is_not_reached_in_stop(goal_is_not: bool) -> None:
    absent = Bool("StopAbsentGoal")
    plc = PLC(_counting_program(), dt=0.01)
    for _ in range(50):
        plc.step()
    _stop_by_calling_stop(plc)

    plan = plc.how(~absent if goal_is_not else absent, max_scans=100)

    assert plan.status is PlanStatus.STOPPED


def _raises_at_once(snapshot: dict) -> bool:
    raise ZeroDivisionError("boom")


@pytest.mark.parametrize("goal", [Count > 10, Done], ids=["holds", "does not hold"])
def test_a_raising_avoid_raises_in_stop_as_it_does_running(goal) -> None:
    plc = PLC(_counting_program(), dt=0.01)
    for _ in range(50):
        plc.step()
    _stop_by_calling_stop(plc)

    with pytest.raises(AvoidCheckError):
        plc.how(goal, avoid=_raises_at_once, max_scans=100)


def test_an_operand_a_waiting_force_names_is_known_in_stop() -> None:
    other = Int("StopForcedOperand")
    plc = PLC(_counting_program(), dt=0.01)
    for _ in range(50):
        plc.step()
    plc.keep_forces_on_run = True
    plc._input_overrides.add_force("StopForcedOperand", 5)
    _stop_by_calling_stop(plc)

    plan = plc.how(Count > other, max_scans=100)

    assert plan.status is PlanStatus.STOPPED


@pytest.mark.parametrize("stopped", [False, True], ids=["running", "stopped"])
def test_a_bad_operand_raises_in_stop_as_it_does_running(stopped: bool) -> None:
    unused = Int("StopUnusedOperand")
    plc = PLC(_counting_program(), dt=0.01)
    for _ in range(50):
        plc.step()
    if stopped:
        _stop_by_calling_stop(plc)
        assert plc.mode == "stop"

    with pytest.raises(ValueError, match="no rung uses that tag"):
        plc.how(Count > unused, max_scans=500)
