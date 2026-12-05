"""``run_for(seconds)`` runs whole scans until at least *seconds* have passed.

The clock adds dt as a float on each scan, so ten scans of 0.1 read 0.9999999999999999.
These tests check that the float sum never costs an extra scan.
"""

from __future__ import annotations

import pytest

from pyrung.core import PLC, Bool, Program, SystemState, out, rung
from pyrung.core.compiled_plc import CompiledPLC
from pyrung.core.time_mode import TimeMode

DTS = (0.1, 0.01, 0.003)
KS = range(1, 201)


def _program() -> Program:
    x = Bool("X")
    y = Bool("Y")
    with Program(strict=False) as logic:
        with rung(x):
            out(y)
    return logic


def _runner(kind: str, dt: float) -> PLC | CompiledPLC:
    if kind == "compiled":
        return CompiledPLC(_program(), dt=dt)
    return PLC(_program(), dt=dt)


def _run_for(runner: PLC | CompiledPLC, kind: str, seconds: float) -> None:
    if kind == "compiled":
        runner.run_for(seconds)
    else:
        assert isinstance(runner, PLC)
        runner.run_for(seconds, jit=kind == "jit")


@pytest.mark.parametrize("kind", ["jit", "interpreted", "compiled"])
@pytest.mark.parametrize("dt", DTS)
def test_run_for_k_scans_runs_k_scans(kind: str, dt: float) -> None:
    wrong = []
    for k in KS:
        runner = _runner(kind, dt)
        _run_for(runner, kind, k * dt)
        if runner.current_state.scan_id != k:
            wrong.append((k, runner.current_state.scan_id))
    assert wrong == []


@pytest.mark.parametrize("kind", ["jit", "interpreted", "compiled"])
@pytest.mark.parametrize("dt", DTS)
def test_back_to_back_run_for_one_scan_each(kind: str, dt: float) -> None:
    runner = _runner(kind, dt)
    for k in KS:
        _run_for(runner, kind, dt)
        assert runner.current_state.scan_id == k


@pytest.mark.parametrize("kind", ["jit", "interpreted", "compiled"])
def test_run_for_rounds_a_part_scan_up(kind: str) -> None:
    runner = _runner(kind, 0.1)

    _run_for(runner, kind, 0.25)

    assert runner.current_state.scan_id == 3


@pytest.mark.parametrize("kind", ["jit", "interpreted", "compiled"])
def test_run_for_five_seconds_at_100ms(kind: str) -> None:
    runner = _runner(kind, 0.1)

    _run_for(runner, kind, 5)

    assert runner.current_state.scan_id == 50
    assert runner.current_state.timestamp == pytest.approx(5.0)


def test_jit_run_for_through_the_kernel_counts_like_stepping() -> None:
    folded = PLC(_program(), dt=0.01)
    stepped = PLC(_program(), dt=0.01)

    folded.run_for(40.0, jit=True)
    stepped.run_for(40.0, jit=False)

    assert folded.current_state.scan_id == stepped.current_state.scan_id == 4000


@pytest.mark.parametrize(
    ("dt", "seconds", "scans"),
    [(0.001, 600.0, 600_000), (0.01, 20_000.0, 2_000_000), (0.1, 30_000.0, 300_000)],
)
def test_long_run_count_has_no_extra_scan(dt: float, seconds: float, scans: int) -> None:
    from pyrung.core.compiled_run import _stepped_scans_until

    # The float error grows with each addition, so a fixed slack ran one scan
    # extra on each of these.
    assert _stepped_scans_until(0.0, seconds, dt) == scans


@pytest.fixture(scope="module")
def long_run() -> PLC:
    runner = PLC(_program(), dt=0.001)
    runner.run_for(600.0)
    return runner


def test_long_jit_run_for_has_no_extra_scan(long_run: PLC) -> None:
    assert long_run.current_state.scan_id == 600_000


def test_history_finds_each_scan_by_its_own_time_after_a_long_run(long_run: PLC) -> None:
    tip = long_run.current_state.scan_id
    for k in range(tip - 200, tip + 1):
        stamp = long_run.history.at(k).timestamp
        assert long_run.history.at_or_before_timestamp(stamp).scan_id == k
        assert long_run.history.at_or_before_timestamp(k * 0.001).scan_id == k


@pytest.mark.parametrize(("seconds", "back"), [(0.5, 500), (1.0, 1000), (0.1, 100)])
def test_rewind_after_a_long_run(long_run: PLC, seconds: float, back: int) -> None:
    tip = long_run.current_state.scan_id
    long_run.seek(tip)

    state = long_run.rewind(seconds)

    assert state.scan_id == tip - back
    long_run.seek(tip)


def test_rewind_half_second_from_scan_50_lands_on_scan_45() -> None:
    runner = PLC(_program(), dt=0.1)
    runner.run(cycles=50)

    state = runner.rewind(0.5)

    assert state.scan_id == 45
    assert runner.playhead == 45


@pytest.mark.parametrize("dt", DTS)
def test_history_finds_each_scan_by_its_own_time(dt: float) -> None:
    runner = PLC(_program(), dt=dt)
    runner.run(cycles=200)

    for k in range(201):
        assert runner.history.at_or_before_timestamp(k * dt).scan_id == k
        stamp = runner.history.at(k).timestamp
        assert runner.history.at_or_before_timestamp(stamp).scan_id == k


def test_history_still_returns_the_scan_before_a_time_between_scans() -> None:
    runner = PLC(_program(), dt=0.1)
    runner.run(cycles=10)

    assert runner.history.at_or_before_timestamp(0.55).scan_id == 5
    assert runner.history.at_or_before_timestamp(0.0999).scan_id == 0


def _runner_from_clock(clock: float, dt: float, **kwargs: object) -> PLC:
    start = SystemState(timestamp=clock)
    return PLC(_program(), initial_state=start, dt=dt, **kwargs)  # type: ignore[arg-type]


def test_history_finds_each_scan_when_the_clock_starts_at_100() -> None:
    runner = _runner_from_clock(100.0, 0.1)
    runner.run(cycles=50)

    for k in range(51):
        stamp = runner.history.at(k).timestamp
        assert runner.history.at_or_before_timestamp(stamp).scan_id == k
    assert runner.history.at_or_before_timestamp(103.05).scan_id == 30
    assert runner.history.at_or_before_timestamp(99.0) is None


def test_rewind_lands_on_the_right_scan_when_the_clock_starts_at_100() -> None:
    runner = _runner_from_clock(100.0, 0.1)
    runner.run(cycles=50)

    state = runner.rewind(2.0)

    assert state.scan_id == 30
    assert runner.playhead == 30


def test_history_finds_each_kept_scan_after_old_scans_are_dropped() -> None:
    runner = _runner_from_clock(100.0, 0.01, history=100, checkpoint_interval=10)
    runner.run(cycles=500)
    oldest = runner.history.oldest_scan_id
    assert oldest > 0

    for k in range(oldest, 501):
        stamp = runner.history.at(k).timestamp
        assert runner.history.at_or_before_timestamp(stamp).scan_id == k
    assert runner.rewind(0.5).scan_id == 450


@pytest.mark.parametrize("dt", [0, 0.0, -0.01, float("nan"), float("inf")])
def test_a_scan_time_that_is_not_a_finite_positive_number_is_refused(dt: float) -> None:
    with pytest.raises(ValueError, match="dt must be more than 0"):
        PLC(_program(), dt=dt)
    with pytest.raises(ValueError, match="dt must be more than 0"):
        CompiledPLC(_program(), dt=dt)
    runner = PLC(_program())
    with pytest.raises(ValueError, match="dt must be more than 0"):
        runner._set_time_mode(TimeMode.FIXED_STEP, dt=dt)


def test_realtime_run_for_waits_the_full_time() -> None:
    runner = PLC(_program(), realtime=True)
    assert runner.time_mode == TimeMode.REALTIME

    runner.run_for(0.05)

    assert runner.current_state.scan_id >= 1
    assert runner.simulation_time >= 0.05 - 1e-6
