"""A run ends at the scan in which the PLC enters STOP, however its scans execute.

A rung turns on the STOP command in one scan.  The PLC reads the command in the next scan
and is in STOP at the end of it.  Each test compares the run with a twin that calls
``step()`` until its mode is ``stop``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import pytest

from pyrung.core import (
    PLC,
    Bool,
    Int,
    Program,
    Timer,
    compiled_run,
    math,
    on_delay,
    out,
    randint,
    rung,
    scan_trace,
    system,
)
from pyrung.core.compiled_plc import CompiledPLC
from tests import fold_check

Tmr = Timer("StopTmr")
Count = Int("StopCount")
Die = Int("StopDie")
Never = Bool("StopNever")

DT = 0.01
START = datetime(2026, 3, 5, 6, 59, 50)
CHECKPOINT = PLC(logic=[])._checkpoint_interval
# More scans than any call below runs.
LONG = 20_000


def _program(stop_scan: int, *, random: bool = False) -> Program:
    """Build a program that puts the PLC in STOP in scan *stop_scan*.

    With *random*, a ``randint()`` keeps every scan out of the guarded loop.
    """
    with Program(strict=False) as logic:
        with rung():
            on_delay(Tmr, preset=30_000)
        with rung():
            math(Count + 1, Count)
        if random:
            with rung():
                math(randint(1, 6), Die)
        with rung(Count == stop_scan - 1):
            out(system.sys.cmd_mode_stop)
        with rung(Never):
            math(Count + 1, Count)
    return logic


def _plc(program: Program) -> PLC:
    plc = PLC(program, dt=DT)
    # Two runners read the wall clock at different times, so give both the same clock.
    plc._set_rtc_internal(START, 0.0)
    return plc


def _stepped(program: Program) -> tuple[PLC, dict[int, object]]:
    """Step a twin until it is in STOP.  Return it and some of the states on the way."""
    twin = _plc(program)
    truth: dict[int, object] = {}
    while twin.mode == "run":
        assert twin.state.scan_id < LONG, "the program never stopped"
        twin.step()
        if twin.state.scan_id % 97 == 0 or twin.mode == "stop":
            truth[twin.state.scan_id] = twin.state
    return twin, truth


def _assert_ends_as_stepping_does(plc: PLC, program: Program, stop_scan: int) -> None:
    twin, truth = _stepped(program)
    assert (plc.mode, plc.state.scan_id) == ("stop", stop_scan)
    assert twin.state.scan_id == stop_scan
    fold_check._compare("compiled", stop_scan, plc.state, twin.state)
    fold_check.compare_runners("compiled", plc, twin, 0)
    fold_check.compare_history("compiled", plc, twin, 0, truth)


CALLS: dict[str, Callable[[PLC], object]] = {
    "run": lambda plc: plc.run(LONG),
    "run_for": lambda plc: plc.run_for(LONG * DT),
    "run_for, no jit": lambda plc: plc.run_for(LONG * DT, jit=False),
    "run_until": lambda plc: plc.run_until(Never, max_cycles=LONG),
    "run_until, no jit": lambda plc: plc.run_until(Never, max_cycles=LONG, jit=False),
    "run_until, callable": lambda plc: plc.run_until(lambda _state: False, max_cycles=LONG),
}


@pytest.mark.parametrize(
    "stop_scan",
    # A run is interpreted for its first 1,000 scans, so 1001 is the first kernel scan.
    [51, 1000, 1001, 5001, 25 * CHECKPOINT],
    ids=["early", "last interpreted scan", "first kernel scan", "late", "on a checkpoint"],
)
@pytest.mark.parametrize("call", sorted(CALLS))
def test_the_call_ends_where_stepping_enters_stop(call: str, stop_scan: int) -> None:
    program = _program(stop_scan)
    plc = _plc(program)
    CALLS[call](plc)
    _assert_ends_as_stepping_does(plc, program, stop_scan)


@pytest.mark.parametrize("call", ["run_for", "run_until"])
def test_a_late_stop_ends_a_run_in_the_guarded_loop(call: str) -> None:
    program = _program(5001)
    plc = _plc(program)
    before = scan_trace.TOTALS["loop scans"]
    CALLS[call](plc)
    assert scan_trace.TOTALS["loop scans"] - before > 3000
    _assert_ends_as_stepping_does(plc, program, 5001)


@pytest.mark.parametrize("call", ["run_for", "run_until"])
def test_a_late_stop_ends_a_run_of_kernel_scans(call: str) -> None:
    program = _program(3001, random=True)
    plc = _plc(program)
    before = scan_trace.TOTALS["real scans"]
    CALLS[call](plc)
    assert scan_trace.TOTALS["real scans"] - before == 3001 - compiled_run.INTERPRETED_PREFIX
    _assert_ends_as_stepping_does(plc, program, 3001)


@pytest.mark.parametrize("jit", [True, False])
@pytest.mark.parametrize("stop_scan", [51, 5001])
@pytest.mark.parametrize(
    ("offset", "ends", "mode"),
    [(-1, -1, "run"), (0, 0, "stop"), (1, 0, "stop")],
    ids=["a scan before the stop", "in the same scan", "a scan after the stop"],
)
def test_run_until_with_a_condition_near_the_stop(
    jit: bool, stop_scan: int, offset: int, ends: int, mode: str
) -> None:
    plc = _plc(_program(stop_scan))
    state = plc.run_until(Count >= stop_scan + offset, max_cycles=LONG, jit=jit)
    assert state is plc.state
    assert (plc.mode, state.scan_id) == (mode, stop_scan + ends)
    assert state.tags[Count.name] == stop_scan + ends


@pytest.mark.parametrize("call", sorted(CALLS))
def test_the_next_call_restarts_the_plc(call: str) -> None:
    plc = _plc(_program(51))
    CALLS[call](plc)
    assert plc.mode == "stop"
    plc.run(10)
    assert (plc.mode, plc.state.scan_id) == ("run", 10)


@pytest.mark.parametrize("call", sorted(CALLS))
def test_a_stop_from_a_callback_ends_the_call(call: str) -> None:
    plc = _plc(_program(5001))
    plc.when(Count == 20).do(lambda _state: plc.stop())
    CALLS[call](plc)
    assert (plc.mode, plc.state.scan_id) == ("stop", 20)


@pytest.mark.parametrize(
    "call", [lambda plc: plc.run(200), lambda plc: plc.run_for(2.0)], ids=["run", "run_for"]
)
def test_a_compiled_plc_ends_its_call_at_the_stop(call: Callable[[CompiledPLC], object]) -> None:
    plc = CompiledPLC(_program(51), dt=DT)
    call(plc)
    assert (plc.mode, plc.current_state.scan_id) == ("stop", 51)
