"""Test what other code may do to a PLC beside one of its scans.

A commit callback runs after the commit. A paused ``scan_steps`` generator sits between prepare
and commit. In both places the PLC may step, stop, reboot and set its battery.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from pyrung import Int, Program, copy, math, rung
from pyrung.core.compiled_plc import CompiledPLC
from pyrung.core.runner import PLC

Cnt, X, Seen = Int("Cnt"), Int("X"), Int("Seen")

BACKENDS: dict[str, Callable[..., Any]] = {
    "interpreted": lambda program: PLC(program, dt=0.01),
    "compiled": lambda program: CompiledPLC(program, dt=0.01),
}


@pytest.fixture(params=sorted(BACKENDS))
def make(request: pytest.FixtureRequest) -> Callable[..., Any]:
    return BACKENDS[request.param]


def _built(make: Callable[..., Any] = BACKENDS["interpreted"]) -> Any:
    with Program(strict=False) as program:
        with rung(Cnt == 3):
            copy(5, X)
        with rung():
            copy(Cnt, Seen)
        with rung():
            math(Cnt + 1, Cnt)
    return make(program)


def _tags(plc: Any) -> dict[str, Any]:
    return dict(plc.current_state.tags)


LIFECYCLE: dict[str, Callable[[Any], Any]] = {
    "stop": lambda plc: plc.stop(),
    "reboot": lambda plc: plc.reboot(),
}
lifecycle = pytest.mark.parametrize("act", LIFECYCLE.values(), ids=LIFECYCLE.keys())
paused = pytest.mark.parametrize("debug", [False, True], ids=["scan_steps", "scan_steps_debug"])


# -- between scans --


@lifecycle
def test_stop_and_reboot_between_scans(make, act):
    plc = _built(make)
    plc.run(3)
    act(plc)
    if act is LIFECYCLE["stop"]:
        assert plc.mode == "stop"
        assert plc.current_state.scan_id == 3
    else:
        assert plc.mode == "run"
        assert plc.current_state.scan_id == 0


def test_the_battery_keeps_its_setting_over_a_scan(make):
    plc = _built(make)
    plc.run(3)
    for present in (False, True):
        plc.battery_present = present
        assert plc.battery_present is present
        plc.step()
        assert plc.battery_present is present


@pytest.mark.parametrize(
    "act", [lambda plc: plc.run(0), lambda plc: plc.run_for(0)], ids=["run", "run_for"]
)
def test_a_run_of_no_scans_is_a_no_op(make, act):
    plc = _built(make)
    plc.run(3)
    before = plc.current_state
    assert act(plc) is before
    assert plc.current_state is before
    assert plc.mode == "run"


# -- from a commit callback --


def test_a_commit_callback_may_stop_the_plc():
    """The scan stands and the mode is STOP."""
    plc = _built()
    fired: list[int] = []

    def stops(state: Any) -> None:
        if not fired:
            fired.append(state.scan_id)
            plc.stop()

    plc.when(Cnt == 2).do(stops)
    plc.run(2)
    assert fired == [2]
    assert plc.mode == "stop"
    assert plc.current_state.scan_id == 2
    assert plc.current_state.tags["Cnt"] == 2
    assert plc.step().scan_id == 1  # The next step restarts.


def test_a_commit_callback_may_reboot_the_plc():
    """A battery keeps the tags, and the scan id restarts."""
    plc = _built()
    fired: list[int] = []

    def reboots(state: Any) -> None:
        if not fired:
            fired.append(state.scan_id)
            plc.reboot()

    plc.when(Cnt == 2).do(reboots)
    plc.run(2)
    assert fired == [2]
    assert plc.mode == "run"
    assert plc.current_state.scan_id == 0
    assert plc.current_state.tags["Cnt"] == 2
    assert plc.step().scan_id == 1


def test_a_commit_callback_may_step_the_plc():
    plc, plain = _built(), _built()
    stepped = []

    def steps_once(_state: Any) -> None:
        if not stepped:
            stepped.append(plc.step().scan_id)

    plc.when(Cnt == 2).do(steps_once)
    plc.run(2)
    plain.run(3)
    assert stepped == [3]
    assert plc.current_state.scan_id == 3
    assert _tags(plc) == _tags(plain)


# -- beside a paused scan --


def _paused_in_a_scan(plc: PLC, *, debug: bool) -> Any:
    """Return a generator that is paused with some of the scan's rungs still to run."""
    gen = plc.debug.scan_steps_debug() if debug else plc.debug.scan_steps()
    if debug:
        while next(gen).rung_index < 2:
            pass
    else:
        for _ in range(2):
            next(gen)
    return gen


@paused
def test_stepping_beside_a_paused_scan(debug):
    plc, plain = _built(), _built()
    plc.run(2)
    plain.run(2)

    gen = _paused_in_a_scan(plc, debug=debug)
    assert plc.step().scan_id == 3
    plain.step()
    assert _tags(plc) == _tags(plain)

    # The paused scan began before that step.  It still finishes on the scan it began from.
    for _ in gen:
        pass
    assert plc.current_state.scan_id == 3
    assert _tags(plc) == _tags(plain)


@paused
def test_abandoning_a_paused_scan_leaves_the_plc_free(debug):
    plc, plain = _built(), _built()

    gen = _paused_in_a_scan(plc, debug=debug)
    gen.close()
    for runner in (plc, plain):
        runner.step()
        assert runner.run(2).scan_id == 3
    assert _tags(plc) == _tags(plain)


@lifecycle
@paused
def test_stop_and_reboot_beside_a_paused_or_abandoned_scan(act, debug):
    beside = _built()
    beside.run(2)
    gen = _paused_in_a_scan(beside, debug=debug)
    act(beside)
    assert beside.mode == ("stop" if act is LIFECYCLE["stop"] else "run")
    gen.close()

    abandoned = _built()
    abandoned.run(2)
    gen = _paused_in_a_scan(abandoned, debug=debug)
    gen.close()
    act(abandoned)
    assert abandoned.mode == beside.mode
    assert abandoned.current_state.scan_id == beside.current_state.scan_id
    assert _tags(abandoned) == _tags(beside)


@paused
def test_setting_the_battery_beside_a_paused_scan(debug):
    plc = _built()
    plc.run(2)
    gen = _paused_in_a_scan(plc, debug=debug)
    plc.battery_present = False
    assert plc.battery_present is False
    gen.close()
