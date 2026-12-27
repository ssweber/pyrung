"""Test that ``run_until`` lands on the first scan its condition flips.

Every program here runs twice, in the guarded loop and stepped.  Both runs must land on the
same scan with the same tags.  The programs include a tag that only the condition reads,
a system clock that no rung reads and a signal that changes every scan.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from pyrung import (
    Block,
    Bool,
    Counter,
    Int,
    Program,
    TagType,
    Timer,
    copy,
    count_up,
    latch,
    math,
    on_delay,
    out,
    rung,
)
from pyrung.core import And, Or, rise, system
from pyrung.core.runner import PLC
from tests.core.scan_loop_counts import ScansOutsideLoop

pytestmark = pytest.mark.usefixtures("loop_from_first_scan")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolved(plc: PLC, name: str) -> object:
    """Read a resolved-on-read system point (clocks, scan_counter) that is not
    stored in ``state.tags``."""
    _found, value = plc._system_runtime.resolve(name, plc.state)
    return value


def _assert_landing_parity(folded: PLC, stepped: PLC) -> None:
    """Assert that the loop and stepping landed on the same scan with identical tag values."""
    assert folded.state.scan_id == stepped.state.scan_id
    assert dict(folded.state.tags) == dict(stepped.state.tags)
    assert folded.state.timestamp == stepped.state.timestamp


def _fold_nofold(
    prog: Program,
    condition: object,
    *,
    patch: dict[str, object] | None = None,
    presteps: int = 1,
    max_cycles: int = 40_000,
) -> tuple[PLC, PLC]:
    """Run the SAME run_until from two identical forks: one in the loop, one stepped."""
    base = PLC(prog, dt=0.010)
    if patch:
        base.patch(patch)
    for _ in range(presteps):
        base.step()

    folded = base.fork()
    stepped = base.fork()
    folded.run_until(condition, max_cycles=max_cycles, jit=True)
    stepped.run_until(condition, max_cycles=max_cycles, jit=False)
    return folded, stepped


# ---------------------------------------------------------------------------
# 1. First-bump parity
# ---------------------------------------------------------------------------


def _bool_flip_program(preset_ms: int = 200) -> tuple[Program, Bool]:
    """An ordinary written Bool that flips true when a timer completes."""
    Enable = Bool("Enable", external=True)
    Tmr = Timer("Tmr")
    Done = Bool("Done")
    with Program() as prog:
        with rung(Enable):
            on_delay(Tmr, preset_ms, "ms")
        with rung(Tmr.Done):
            out(Done)
    return prog, Done


def _clock_counter_program(preset: int = 100) -> tuple[Program, Counter]:
    """A counter counting the rises of ``sys.clock_100ms`` while Enable is on.

    A counter counts rising edges, so under a held Enable it is the clock that
    advances it: one count per 100 ms.
    """
    Enable = Bool("Enable", external=True)
    Ctr = Counter("Ctr")
    Reset = Bool("Reset", external=True)
    with Program(strict=False) as prog:
        with rung(Enable, system.sys.clock_100ms):
            count_up(Ctr, preset).reset(Reset)
    return prog, Ctr


class TestFirstBumpParity:
    """Folded and unfolded run_until land on the same first scan the armed
    condition changes, with identical tag values."""

    def test_ordinary_bool_after_timer(self) -> None:
        # (a) a written Bool flips after a timer completes.
        prog, done = _bool_flip_program(200)
        folded, stepped = _fold_nofold(prog, done, patch={"Enable": True})
        assert folded.state.tags["Done"] is True
        _assert_landing_parity(folded, stepped)

    def test_counter_accumulator_ge_threshold(self) -> None:
        # (b) a counter counting clock edges, with `Acc >= N`.
        prog, ctr = _clock_counter_program(100)
        folded, stepped = _fold_nofold(prog, ctr.Acc >= 30, patch={"Enable": True})
        assert folded.state.tags["Ctr_Acc"] == 30
        _assert_landing_parity(folded, stepped)

    def test_counter_accumulator_eq_exact_landing(self) -> None:
        # (c) `Acc == N` on a counter counting clock edges — exact landing.
        prog, ctr = _clock_counter_program(100)
        folded, stepped = _fold_nofold(prog, ctr.Acc == 50, patch={"Enable": True})
        assert folded.state.tags["Ctr_Acc"] == 50
        _assert_landing_parity(folded, stepped)

    def test_rise_edge_on_written_tag(self) -> None:
        # (d) rise() edge on an ordinary written tag (Done flips at timer done).
        prog, done = _bool_flip_program(200)
        folded, stepped = _fold_nofold(prog, rise(done), patch={"Enable": True})
        assert folded.state.tags["Done"] is True
        _assert_landing_parity(folded, stepped)


# ---------------------------------------------------------------------------
# 2. Protected churn-excluded read — the headline case
# ---------------------------------------------------------------------------


def _churn_plus_timer_program(preset_ms: int = 100_000) -> Program:
    """A self-incrementing churn tag X (only reader is its own writer rung, the
    rung writes nothing else, affine self-referential Math) PLUS an unrelated
    timer so the fold has a plateau to fold.

    Unprotected, X moves by a constant the scan loop checks: one unconditional
    ``math(X + 1, X)`` into an INT."""
    Enable = Bool("Enable", external=True)
    Tmr = Timer("Tmr")
    X = Int("X")
    with Program() as prog:
        with rung():
            math(X + 1, X)  # X := X + 1, unconditional, self-referential
        with rung(Enable):
            on_delay(Tmr, preset_ms, "ms")
    return prog


class TestChurnedTagInTheCondition:
    """A tag that changes every scan, and that the run_until condition reads.

    The run must stop on the first scan the tag crosses, not at the timer preset.
    """

    def test_run_until_lands_on_exact_first_crossing(self) -> None:
        prog = _churn_plus_timer_program()
        X = Int("X")
        folded, stepped = _fold_nofold(prog, X >= 30, patch={"Enable": True})
        assert folded.state.tags["X"] == 30
        _assert_landing_parity(folded, stepped)


# ---------------------------------------------------------------------------
# 3. An output nothing reads
# ---------------------------------------------------------------------------


class TestUnreadOutputs:
    def test_unread_unconditionally_redefined_output_matches_stepping(self) -> None:
        Terminal = Int("Terminal")
        Gate = Bool("Gate", external=True)
        with Program() as program:
            with rung():
                math(1, Terminal)
            with rung(Gate):
                math(2, Terminal)

        folded, stepped = _fold_nofold(program, Bool("Never"), max_cycles=50)
        _assert_landing_parity(folded, stepped)

    def test_unread_conditional_latch_matches_stepping(self) -> None:
        Terminal = Int("Terminal")
        Gate = Bool("Gate", external=True)
        with Program() as program:
            with rung(Gate):
                math(2, Terminal)

        folded, stepped = _fold_nofold(program, Bool("Never"), patch={"Gate": True}, max_cycles=50)
        assert folded.state.tags["Terminal"] == 2
        _assert_landing_parity(folded, stepped)

    def test_output_the_condition_reads_lands_with_it(self) -> None:
        Terminal = Int("Terminal")
        with Program() as program:
            with rung():
                math(1, Terminal)

        folded, stepped = _fold_nofold(program, Terminal == 1)
        assert folded.state.tags["Terminal"] == 1
        _assert_landing_parity(folded, stepped)


# ---------------------------------------------------------------------------
# 4. Condition-read system clock (no rung reads it)
# ---------------------------------------------------------------------------


def _timer_no_clock_program(preset_ms: int = 5_000) -> Program:
    """A foldable timer.  No rung reads any system clock — the clock bound must
    come purely from the run_until condition."""
    Enable = Bool("Enable", external=True)
    Tmr = Timer("Tmr")
    with Program() as prog:
        with rung(Enable):
            on_delay(Tmr, preset_ms, "ms")
    return prog


class TestConditionReadSystemClock:
    """A system clock that only the run_until condition reads.

    The run stops on the clock's edge, though the program's rungs never read it.
    """

    def test_condition_clock_lands_same_scan_as_nofold(self) -> None:
        prog = _timer_no_clock_program()
        folded, stepped = _fold_nofold(prog, system.sys.clock_1s, patch={"Enable": True})
        # clock_1s first reads high at its half-period edge (0.5 s).
        assert _resolved(folded, system.sys.clock_1s.name) is True
        _assert_landing_parity(folded, stepped)


# ---------------------------------------------------------------------------
# 5. A signal in the condition that changes every scan
# ---------------------------------------------------------------------------


class TestScanDerivedInCondition:
    def test_scan_counter_condition_lands_exactly(self) -> None:
        prog = _timer_no_clock_program(preset_ms=100_000)
        folded, stepped = _fold_nofold(prog, system.sys.scan_counter == 40, patch={"Enable": True})
        assert _resolved(folded, system.sys.scan_counter.name) == 40
        _assert_landing_parity(folded, stepped)


# ---------------------------------------------------------------------------
# 6. Timed accumulator `==` hazard (documented)
# ---------------------------------------------------------------------------


def _timed_timer_program(preset_ms: int = 100_000) -> tuple[Program, Timer]:
    Enable = Bool("Enable", external=True)
    Tmr = Timer("Tmr")
    with Program() as prog:
        with rung(Enable):
            on_delay(Tmr, preset_ms, "ms")
    return prog, Tmr


class TestTimedAccumulatorEqualityHazard:
    """A timed (ms-based) accumulator advances by one dt per scan.  `>=` lands on the first
    scan Acc crosses the target; `==` lands only on a whole multiple of the increment."""

    def test_ge_on_timed_accumulator_lands_exactly(self) -> None:
        prog, tmr = _timed_timer_program()
        # dt=0.010 s → +10 ms/scan; `>= 250` first holds at Acc == 250.
        folded, stepped = _fold_nofold(prog, tmr.Acc >= 250, patch={"Enable": True})
        assert folded.state.tags["Tmr_Acc"] == 250
        _assert_landing_parity(folded, stepped)

    def test_eq_on_reachable_whole_multiple_lands(self) -> None:
        # 500 is a whole multiple of the 10 ms per-scan increment, so no dt steps over it.
        prog, tmr = _timed_timer_program()
        folded, stepped = _fold_nofold(prog, tmr.Acc == 500, patch={"Enable": True})
        assert folded.state.tags["Tmr_Acc"] == 500
        _assert_landing_parity(folded, stepped)


# ---------------------------------------------------------------------------
# Every shape of condition stops where stepping would stop
# ---------------------------------------------------------------------------

_LoopT = Timer("LoopT")
_Mirror = Int("CondMirror")
_Bank = Block("CondBank", TagType.INT, 1, 4)
_Idx = Int("CondIdx", default=2)
_Clock = system.sys.clock_1s


def _loop_plc() -> PLC:
    """Nothing here stops the loop before scan 69 but the condition's own reads."""
    with Program(strict=False) as program:
        with rung():
            on_delay(_LoopT, preset=7350)
        with rung():
            copy(_LoopT.Acc, _Mirror)
        with rung(_LoopT.Acc >= 700):
            latch(Bool("CondLate"))
        with rung():
            copy(_LoopT.Acc, _Bank[2])
    plc = PLC(program, dt=0.010)
    plc.set_rtc(datetime(2026, 1, 1))
    plc.step()
    return plc


@pytest.mark.parametrize(
    "condition",
    [
        _Clock,
        ~_Clock,
        _Mirror,
        _Mirror >= 300,
        _Bank[_Idx] >= 300,
        _Mirror >= _Bank[_Idx],
        _Mirror + 1 >= 300,
        Or(_Bank[_Idx] >= 300, _Mirror >= 400),
        And(_Clock, _Mirror >= 1),
    ],
    ids=[
        "bare-clock",
        "negated-clock",
        "bare-int",
        "compare",
        "indirect-compare",
        "indirect-operand",
        "expression-compare",
        "or-with-indirect",
        "and-with-clock",
    ],
)
def test_a_condition_stops_where_stepping_does(condition: object) -> None:
    probe = _loop_plc()
    predicate = probe._compile_condition_predicate(condition, method="run_until")

    stepped = _loop_plc()
    for _ in range(1_500):
        stepped.step()
        if predicate(stepped.state):
            break
    assert predicate(stepped.state), "the condition never comes true"

    looped = _loop_plc()
    looped.run_until(condition, max_cycles=1_500)

    _assert_landing_parity(looped, stepped)


_Held = Int("CondHeld")
_Limit = Int("CondLimit", default=1)
_Other = Bool("CondOther")
_Late = Bool("CondLate")


def _quiet_until_late_plc() -> PLC:
    """A long timer runs; what the conditions below read holds still until scan 70."""
    with Program(strict=False) as program:
        with rung():
            on_delay(_LoopT, preset=7350)
        with rung(_LoopT.Acc >= 700):
            latch(_Late)
            copy(1, _Held)
        with rung(_Other, _Held == _Limit, _Limit == 9):
            out(Bool("CondSeen"))
    plc = PLC(program, dt=0.010)
    plc.step()
    return plc


@pytest.mark.parametrize(
    "condition",
    [
        _Late,
        _Held,
        _Held >= 1,
        _Held >= _Limit,
        And(_Late, ~_Other),
        Or(_Late, _Other),
    ],
    ids=["bare-bool", "bare-int", "compare", "tag-operand", "and", "or"],
)
def test_a_condition_on_held_tags_stays_in_the_loop(condition: object) -> None:
    stepped, looped = _quiet_until_late_plc(), _quiet_until_late_plc()
    stepped.run_until(condition, max_cycles=1_500, jit=False)
    counter = ScansOutsideLoop(looped)
    looped.run_until(condition, max_cycles=1_500)

    assert stepped.state.scan_id == 70
    assert counter["n"] < 70
    _assert_landing_parity(looped, stepped)
