"""What a runner answers about scans whose records it did not keep.

A runner limits the memory of its records in two ways. It stops recording once its records
hold ``MAX_RECORD_RUNS`` runs. It also gives up on the values of one column after
``_ENTRY_LIMIT`` changes. A question about such a scan steps the scan again.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from pyrung.core import (
    PLC,
    Bool,
    Int,
    Program,
    Timer,
    copy,
    math,
    on_delay,
    out,
    rung,
    rung_firings,
    runner,
)
from pyrung.core.rung_firings import _UNKNOWN_VALUE, UnrecordedScansError
from tests.fold_check import compare_records, seed_records

T = Timer("LimitT")
X = Int("LimitX")
Toggle, Hit = Bool("LimitToggle"), Bool("LimitHit")


def _plc(build: Callable[[], None], **options: object) -> PLC:
    with Program(strict=False) as program:
        build()
    return PLC(program, dt=0.01, **options)


def _step(plc: PLC, scans: int) -> None:
    for _ in range(scans):
        plc.step()


def _fires_every_other_scan() -> None:
    with rung(~Toggle):
        out(Toggle)
    with rung(Toggle):
        math(X + 1, X)
    with rung():
        on_delay(T, 30000)


class TestTheCapOnAllRecords:
    @pytest.fixture
    def small_cap(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(rung_firings, "MAX_RECORD_RUNS", 200)

    def test_stepping_stops_growing_and_settles_to_every_record(self, small_cap) -> None:
        capped = _plc(_fires_every_other_scan)
        every = _plc(_fires_every_other_scan)
        seed_records(every, every)
        every._records_bounded = False
        _step(capped, 4000)
        _step(every, 4000)
        # The runner checks at each checkpoint, so one interval's runs may pass the cap.
        assert capped._rung_firing_timelines.run_count() < 400
        assert every._rung_firing_timelines.run_count() > 2000
        assert capped._unrecorded_scans[-1][1] == capped.state.scan_id
        assert str(capped.cause(X, 3999)) == str(every.cause(X, 3999))
        assert capped.rung_firings(2001) == every.rung_firings(2001)
        compare_records("stepping past the cap", capped, every, 0)

    def test_a_question_that_steps_again_records_its_scan_past_the_cap(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The record gives up on X, so rung_firings() steps again from the start. Its replay
        # passes the cap long before the scan it was asked about.
        plc = _plc(_fires_every_other_scan)
        _step(plc, 3000)
        assert plc._recorded_rung_firings(2501)[1]["LimitX"] is _UNKNOWN_VALUE
        truth = plc.rung_firings(2501)
        assert truth[1]["LimitX"] == 1251
        plc._checkpoints.clear()
        monkeypatch.setattr(rung_firings, "MAX_RECORD_RUNS", 200)
        assert plc.rung_firings(2501) == truth

    def test_a_reboot_records_again(self, small_cap) -> None:
        plc = _plc(_fires_every_other_scan)
        _step(plc, 1000)
        assert plc._records_full
        plc.reboot()
        _step(plc, 10)
        assert not plc._unrecorded_scans
        assert plc._rung_firing_timelines.at(plc.state.scan_id)

    def test_with_history_stepping_records_every_scan(self, small_cap) -> None:
        plc = _plc(_fires_every_other_scan, history=3000)
        _step(plc, 2000)
        assert not plc._unrecorded_scans
        assert plc._rung_firing_timelines.run_count() > 1000

    def test_a_fork_from_replay_to_bounds_its_memory_as_its_source_does(self) -> None:
        plc = _plc(_fires_every_other_scan, history=1000)
        _step(plc, 3000)
        fork = plc.replay_to(2900)
        assert fork._records_bounded
        _step(fork, 1600)
        assert fork._initial_scan_id == 3400


def _writes_two_values_a_scan() -> None:
    with rung():
        on_delay(T, 30000)
    with rung():
        copy(T.Acc, X)
        math(T.Acc + 1, X)
    with rung(X > 2):
        out(Hit)


def _writes_too_many_values() -> None:
    with rung():
        on_delay(T, 30000)
    with rung():
        math(T.Acc * T.Acc % 1009, X)
    with rung(X > 2):
        out(Hit)


def _stepped(build: Callable[[], None], scans: int = 1000) -> PLC:
    plc = _plc(build)
    _step(plc, scans)
    return plc


def _run(build: Callable[[], None], scans: int = 1000) -> PLC:
    plc = _plc(build)
    plc.run_for(scans * 0.01)
    assert plc._unrecorded_scans  # the compiled loop ran them
    return plc


class TestTheLimitOnOneColumn:
    @pytest.fixture(autouse=True)
    def _small_limit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(rung_firings, "_ENTRY_LIMIT", 100)

    @pytest.mark.parametrize("build", [_writes_two_values_a_scan, _writes_too_many_values])
    @pytest.mark.parametrize("run", [_stepped, _run])
    def test_each_says_what_the_scan_wrote(self, build, run, loop_from_first_scan) -> None:
        plc = run(build)
        for scan in (2, 150, 500, 777, 1000):
            firings = plc.rung_firings(scan)
            assert firings[1]["LimitX"] == plc.history.at(scan).tags["LimitX"], scan

    def test_the_record_did_give_up_on_the_value(self) -> None:
        # Or the test above asks nothing of the replay.
        plc = _stepped(_writes_too_many_values)
        assert plc._recorded_rung_firings(777)[1]["LimitX"] is _UNKNOWN_VALUE

    def test_too_far_to_step_again_is_a_named_error(self, monkeypatch) -> None:
        plc = _stepped(_writes_too_many_values)
        monkeypatch.setattr(runner, "SETTLE_SCAN_LIMIT", 10)
        anchor = plc._nearest_checkpoint_at_or_before(776)
        assert anchor is not None and 777 - anchor > 10
        with pytest.raises(UnrecordedScansError, match=r"scans 777\.\.777 include"):
            plc.rung_firings(777)
