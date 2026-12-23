"""A patch that waits when the PLC leaves STOP reaches the first scan in RUN.

The restart first puts the non-retentive tags back to their defaults.  The first scan then
applies the patches, for any kind of tag.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from pyrung.core import PLC, Bool, Int, Program, latch, math, out, rung, system
from pyrung.core.compiled_plc import CompiledPLC
from pyrung.core.physical import Physical

Start = Bool("Start", external=True)
Recipe = Int("Recipe", retentive=True)
Motor = Bool("Motor")
Scans = Int("Scans", retentive=False)

PATCHED = {"Start": True, "Recipe": 7, "Motor": True}


def _program() -> Program:
    with Program(strict=False) as logic:
        with rung(Start, Recipe == 7):
            out(Motor)
        with rung():
            math(Scans + 1, Scans)
    return logic


def _patched_in_stop(kind: type = PLC) -> Any:
    plc = kind(_program(), dt=0.01)
    plc.step()
    plc.stop()
    plc.patch({"Start": True, "Recipe": 7})
    return plc


def _values(tags: Any) -> dict[str, Any]:
    return {name: tags[name] for name in PATCHED}


def _start_and_step(plc: Any) -> None:
    plc.start()
    assert dict(plc.pending_patches) == {"Start": True, "Recipe": 7}
    assert _values(plc.current_state.tags) == {"Start": False, "Recipe": 0, "Motor": False}
    plc.step()


ROUTES: dict[str, Callable[[Any], Any]] = {
    "step": lambda plc: plc.step(),
    "run": lambda plc: plc.run(3),
    "run_for": lambda plc: plc.run_for(0.03),
    "run_until": lambda plc: plc.run_until(Motor, max_cycles=3),
    "start": _start_and_step,
}


@pytest.mark.parametrize(
    ("kind", "route"),
    # A CompiledPLC has no run_until().
    [(PLC, route) for route in ROUTES]
    + [(CompiledPLC, route) for route in ROUTES if route != "run_until"],
)
def test_the_first_scan_applies_the_patches(kind: type, route: str) -> None:
    plc = _patched_in_stop(kind)
    ROUTES[route](plc)
    assert _values(plc.current_state.tags) == PATCHED
    assert dict(plc.pending_patches) == {}
    if route == "run_until":
        assert plc.current_state.scan_id == 1


@pytest.mark.parametrize("route", ["run", "run_for", "run_until"])
def test_a_long_run_gives_the_same_scans_as_stepping(route: str) -> None:
    stepped, ran = _patched_in_stop(), _patched_in_stop()
    for _ in range(400):
        stepped.step()
    if route == "run":
        ran.run(400)
    elif route == "run_for":
        ran.run_for(4.0)
    else:
        ran.run_until(Scans == 400, max_cycles=1000)
    assert _values(ran.state.tags) == PATCHED
    assert ran.state == stepped.state
    assert ran.history.at(1).tags == stepped.history.at(1).tags


@pytest.mark.parametrize("scans", ["scan_steps", "scan_steps_debug"])
def test_the_debugger_scans_apply_the_patches(scans: str) -> None:
    plc = _patched_in_stop()
    list(getattr(plc.debug, scans)())
    assert _values(plc.state.tags) == PATCHED


@pytest.mark.parametrize("kind", [PLC, CompiledPLC])
def test_the_last_patch_of_a_tag_counts(kind: type) -> None:
    plc = kind(_program(), dt=0.01)
    plc.step()
    plc.patch({"Recipe": 3})  # waits from before the STOP
    plc.stop()
    plc.patch({"Recipe": 5})
    plc.patch({"Start": True})
    plc.patch({"Recipe": 7})
    plc.step()
    assert _values(plc.current_state.tags) == PATCHED


@pytest.mark.parametrize("kind", [PLC, CompiledPLC])
@pytest.mark.parametrize("route", ["step", "run"])
@pytest.mark.parametrize("when", ["before the STOP", "in STOP"])
def test_a_waiting_stop_command_puts_the_plc_back_in_stop(kind: type, route: str, when: str):
    # The first scan applies the patch, and the PLC reads the command in the scan after it.
    # The same happens after a rung turns the command on.
    stop_command = {system.sys.cmd_mode_stop.name: True}
    plc = kind(_program(), dt=0.01)
    plc.step()
    if when == "before the STOP":
        plc.patch(stop_command)
        plc.stop()
    else:
        plc.stop()
        plc.patch(stop_command)
    if route == "step":
        plc.step()
        assert plc.mode == "run"
        plc.step()
    else:
        plc.run(400)
    assert (plc.mode, plc.current_state.scan_id) == ("stop", 2)
    plc.run(400)
    assert (plc.mode, plc.current_state.scan_id) == ("run", 400)


def test_the_patches_apply_once() -> None:
    plc = _patched_in_stop()
    plc.step()
    plc.stop()
    plc.step()
    assert _values(plc.state.tags) == {"Start": False, "Recipe": 7, "Motor": False}


@pytest.mark.parametrize("kind", [PLC, CompiledPLC])
def test_a_reboot_drops_the_patches(kind: type) -> None:
    plc = _patched_in_stop(kind)
    plc.reboot()
    assert dict(plc.pending_patches) == {}
    plc.step()
    assert _values(plc.current_state.tags) == {"Start": False, "Recipe": 0, "Motor": False}


def test_history_a_replay_and_a_fork_show_the_same_first_scan() -> None:
    plc = _patched_in_stop()
    plc.run(5)
    first = plc.history.at(1)
    assert _values(first.tags) == PATCHED
    assert plc.replay_to(1).state.tags == first.tags
    assert plc.fork(scan_id=1).state.tags == first.tags
    assert plc.fork(scan_id=0).state.tags["Recipe"] == 0


def test_why_and_cause_see_the_patches_in_the_first_scan() -> None:
    plc = _patched_in_stop()
    plc.step()
    assert "Start(True), Recipe(7) == 7" in str(plc.why(Motor))
    chain = plc.cause(Motor)
    assert chain is not None
    assert chain.scan_id == 1
    assert "Start(True), Recipe(7) == 7" in str(chain)


def test_a_feedback_that_was_due_does_not_come_with_the_patches() -> None:
    motor, extra = Bool("Cmd"), Bool("Extra", external=True)
    aux = Bool("Aux", physical=Physical("Aux", on_delay="20ms", off_delay="10ms"), link="Cmd")
    seen, reached = Bool("Seen"), Bool("Reached")
    with Program(strict=False) as logic:
        with rung():
            out(motor)
        with rung(aux):
            latch(seen)
        with rung(extra):
            latch(reached)

    from pyrung.core.harness import Harness

    def feedback_after_a_restart(scans_before: int) -> list[bool]:
        plc = PLC(logic, dt=0.01)
        Harness(plc).install()
        plc.run(scans_before)
        plc.stop()
        plc.patch({"Extra": True})
        states = []
        for _ in range(5):
            plc.step()
            states.append(plc.state.tags["Aux"])
        first = plc.history.at(1).tags
        assert (first["Reached"], first["Seen"]) == (True, False)
        assert plc.state.tags["Seen"] is True
        return states

    fresh = feedback_after_a_restart(0)
    assert fresh[0] is False and fresh[-1] is True
    # The feedback starts over, whether the STOP came before it was due, as it was due or after.
    for scans_before in range(1, 6):
        assert feedback_after_a_restart(scans_before) == fresh
