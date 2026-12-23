"""A coast lands where stepping lands, whatever the program does between its scans.

Each program moves something in a way a scan's trace might describe wrongly, and each
coast runs next to a stepped twin that must match it after every loop firing.
"""

from __future__ import annotations

import math as pymath
import random
import warnings
from types import SimpleNamespace
from typing import Any

import pytest

from pyrung.circuitpy import codegen
from pyrung.core import (
    PLC,
    Block,
    Bool,
    Int,
    Program,
    Real,
    TagType,
    Timer,
    coast_run,
    compiled_run,
    copy,
    latch,
    math,
    on_delay,
    out,
    reset,
    rise,
    rung,
    rung_firings,
    runner,
    scan_trace,
    system,
)
from pyrung.core.coast_run import _record_columns, _Recording, coast_until, memo_of
from pyrung.core.rung_firings import (
    _UNKNOWN_VALUE,
    Repeat,
    RungFiringTimelines,
    SearchQuestionRefused,
    UnrecordedScansError,
)
from pyrung.core.scan_trace import CoastMoves
from pyrung.core.tag import Dint
from tests.fold_check import compare_records, seed_records

CASES = {}


def case(f):
    CASES[f.__name__] = f
    return f


A = Bool("AdvA", external=True)
T = Timer("AdvT")
T2 = Timer("AdvT2")
X, Y, Z, Tmp, Idx = (Int(n) for n in "AdvX AdvY AdvZ AdvTmp AdvIdx".split())
BX, BY, Hit = (Bool(n) for n in "AdvBX AdvBY AdvHit".split())
R1 = Real("AdvR1")
D1 = Dint("AdvD1")
# A Math cuts a constant past 16 bits, so the wide step is staged in a tag.
BigStep = Dint("AdvBigStep", default=100000)
Bank = Block("AdvBank", TagType.INT, 1, 8)


@case
def moved_write_overwritten_later():
    # A rung attempts a moving value, and a later rung overwrites it. Committed never moves.
    with rung():
        on_delay(T, 30000)
    with rung():
        copy(T.Acc, X)
    with rung():
        copy(0, X)


@case
def consume_on_read_temp():
    with rung():
        on_delay(T, 30000)
    with rung():
        copy(T.Acc, Tmp)
    with rung():
        math(Tmp + 1, Y)
    with rung():
        copy(0, Tmp)


@case
def same_rung_two_values():
    with rung():
        on_delay(T, 30000)
    with rung():
        copy(T.Acc, X)
        copy(T.Acc + 1, X)


@case
def two_writers_same_moved_value():
    with rung():
        on_delay(T, 30000)
    with rung():
        copy(T.Acc, X)
    with rung():
        copy(T.Acc, X)


@case
def timer_saturates():
    with rung():
        on_delay(T, 32000)
    with rung(T.Done):
        latch(Hit)


@case
def staircase_mirror():
    with rung():
        on_delay(T, 30000)
    with rung():
        copy(T.Acc // 1000, X)
    with rung(X == 3):
        out(BX)


@case
def indirect_moving_pointer():
    with rung():
        on_delay(T, 30000)
    with rung():
        math((T.Acc // 500) % 8 + 1, Idx)
    with rung():
        copy(7, Bank[Idx])


@case
def bool_copy_of_clock_unguarded():
    with rung(system.sys.clock_100ms):
        out(BX)
    with rung(BX):
        math(X + 1, X)


@case
def edge_count_on_clock():
    with rung(rise(system.sys.clock_100ms)):
        math(X + 1, X)


@case
def oneshot_on_done():
    with rung():
        on_delay(T, 700)
    with rung(T.Done):
        copy(5, X, oneshot=True)
    with rung(T.Done):
        reset(Tmp)


@case
def self_calc_every_scan():
    with rung():
        math(X + 7, X)
    with rung(X > 100):
        copy(0, X)


@case
def real_ramp():
    with rung():
        math(R1 + 0.5, R1)
    with rung(R1 > 700.0):
        latch(Hit)


@case
def dint_big_delta():
    with rung():
        math(D1 + BigStep, D1)
    with rung(D1 > 100000000):
        latch(Hit)


@case
def rung_with_no_moving_input_but_later_writer_moves():
    with rung():
        copy(5, Y)
    with rung():
        on_delay(T, 2000)
    with rung(T.Acc > 1000):
        copy(9, Y)


@case
def rtc_second_mirror():
    with rung():
        copy(system.rtc.second, X)
    with rung(X == 7):
        out(BX)


@case
def same_value_rewrite_by_a_different_rung():
    # The value stays; who writes it changes when a timer crosses.
    with rung():
        on_delay(T, 900)
    with rung(T.Done):
        copy(3, Y)
    with rung(~T.Done):
        copy(3, Y)


@case
def attempted_differs_from_commit_by_later_constant():
    with rung():
        on_delay(T, 30000)
    with rung():
        out(BX)
    with rung(T.Acc > 500):
        out(BX, False) if False else copy(1, Y)


SCANS = 600


def _program(build):
    with Program(strict=False) as program:
        build()
    return program


def _runner(build, dt: float) -> PLC:
    plc = PLC(_program(build), dt=dt)
    plc.patch({A: False})
    plc.step()
    return plc


def _same_tags(ours: dict[str, Any], theirs: dict[str, Any]) -> None:
    for name in sorted(set(ours) | set(theirs)):
        assert name in ours and name in theirs and repr(ours[name]) == repr(theirs[name]), name


@pytest.fixture
def small_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A column turns Unknown after a hundred entries, so a short run reaches the limit."""
    monkeypatch.setattr(rung_firings, "_ENTRY_LIMIT", 100)


@pytest.fixture
def strict(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(scan_trace, "STRICT_SELF_CHECK", True)
    monkeypatch.setattr(compiled_run, "LOOP_OBSERVERS", [])


def _twin_checker(first: PLC):
    twin = first.fork()

    def observe(_plc: PLC, state: Any) -> None:
        while twin.current_state.scan_id < state.scan_id:
            twin.step()
        _same_tags(dict(state.tags), dict(twin.current_state.tags))
        assert state.memory == twin.current_state.memory
        assert state.timestamp == pytest.approx(twin.current_state.timestamp, abs=1e-9)

    return twin, observe


@pytest.mark.parametrize("name", sorted(CASES))
class TestAgainstStepping:
    @pytest.mark.parametrize("dt", [0.01, 0.3])
    def test_runs_out_its_budget_in_the_loop(self, strict, name: str, dt: float) -> None:
        plc = _runner(CASES[name], dt)
        twin, observe = _twin_checker(plc)
        compiled_run.LOOP_OBSERVERS.append(observe)
        stats: dict[str, int] = {}
        coast_until(plc, lambda _s: False, budget=SCANS, predicate_reads=frozenset(), stats=stats)
        assert plc.current_state.scan_id - 1 == SCANS
        observe(plc, plc.current_state)
        assert stats["logical_scans"] == SCANS
        assert stats["kernel_scans"] + stats["stretched_scans"] == SCANS

    def test_leaves_the_records_stepping_leaves(self, strict, name: str) -> None:
        plc = _runner(CASES[name], 0.3)
        twin = plc.fork()
        seed_records(twin, plc)
        whole = _runner(CASES[name], 0.3)  # the surveys read a runner's own epoch, not a fork's
        for _ in range(SCANS):
            twin.step()
            whole.step()
        start = plc.current_state.scan_id
        coast_until(plc, lambda _s: False, budget=SCANS, predicate_reads=frozenset())
        compare_records("coast", plc, twin, start)
        assert plc.query.cold_rungs() == whole.query.cold_rungs()
        assert plc.query.hot_rungs() == whole.query.hot_rungs()
        tip = plc.current_state.scan_id
        tags = sorted(n for n in plc.current_state.tags if not n.startswith("sys."))
        for tag in tags:
            for scan in (start + 1, start + SCANS // 2, tip):
                assert str(plc.cause(tag, scan)) == str(twin.cause(tag, scan)), (tag, scan)
                deep, stepped = plc._deep_cause(tag, scan), twin._deep_cause(tag, scan)
                assert str(deep) == str(stepped), (tag, scan)
            assert str(plc.effect(tag, start + 1, max_scans=50)) == str(
                twin.effect(tag, start + 1, max_scans=50)
            ), tag

    def test_watched_tag_stops_on_its_own_scan(self, strict, name: str) -> None:
        # Stop on the first change of everything the program writes, in turn.
        plc = _runner(CASES[name], 0.3)
        watched = sorted(n for n in plc.current_state.tags if not n.startswith("sys."))
        for tag in watched:
            held = plc.current_state.tags.get(tag)
            plain = plc.fork()
            coast_until(
                plain,
                lambda s, t=tag, h=held: repr(s.tags.get(t)) != repr(h),
                budget=SCANS,
                predicate_reads=frozenset((tag,)),
            )
            traced = plc.fork()
            coast_until(
                traced,
                lambda s, t=tag, h=held: repr(s.tags.get(t)) != repr(h),
                budget=SCANS,
            )
            twin = plc.fork()
            for _ in range(SCANS):
                if repr(twin.current_state.tags.get(tag)) != repr(held):
                    break
                twin.step()
            assert plain.current_state.scan_id == twin.current_state.scan_id, tag
            assert traced.current_state.scan_id == twin.current_state.scan_id, tag
            _same_tags(dict(plain.current_state.tags), dict(twin.current_state.tags))
            _same_tags(dict(traced.current_state.tags), dict(twin.current_state.tags))


def _ramp() -> None:
    with rung():
        on_delay(T, 30000)
    with rung():
        copy(T.Acc // 500, X)
    with rung(X == 3):
        out(BX)


def _count_while_forced() -> None:
    with rung(A):
        math(X + 1, X)


InsideT = Timer("InsideT")


def _set_and_reset_inside_a_wait() -> None:
    with rung():
        on_delay(InsideT, 32_000)
    with rung(InsideT.Acc == 10_000):
        latch(Hit)
    with rung(InsideT.Acc == 20_000):
        reset(Hit)


def _columns(timelines: RungFiringTimelines[str]) -> str:
    # By repr: a NaN in a column is equal to nothing, itself included.
    return repr(sorted(timelines._value_timelines.items()))


class _FakePath:
    def __init__(self, recordings: dict[str, _Recording]) -> None:
        self.capture = SimpleNamespace(recordings=(recordings,))


def _random_recording(rng: random.Random) -> _Recording:
    tags = rng.sample(["A", "B", "C", "D", "E"], rng.randint(0, 5))
    settled: dict[str, Any] = {}
    from_ends: list[tuple[str, int | None, bool]] = []
    varied = frozenset(tag for tag in tags if rng.random() < 0.2)
    for tag in tags:
        kind = rng.random()
        if kind < 0.3:
            from_ends.append((tag, rng.choice([1, -1, 2, 0, None]), tag in varied))
        elif kind < 0.4:
            settled[tag] = _UNKNOWN_VALUE
        else:
            settled[tag] = rng.choice([0, 1, 1.0, True, False, "x", pymath.nan])
    return _Recording(settled, tuple(from_ends), varied)


class TestRecordedRuns:
    """A stretch's records land as appending every scan one by one would."""

    @pytest.mark.parametrize("seed", range(60))
    def test_runs_equal_appending_each_scan(self, seed: int) -> None:
        rng = random.Random(seed)
        paths = [
            _FakePath(
                {
                    key: _random_recording(rng)
                    for key in ("rung0", "rung1", "rung2")
                    if rng.random() < 0.7
                }
            )
            for _ in range(rng.randint(1, 4))
        ]
        runs: RungFiringTimelines[str] = RungFiringTimelines()
        scans: RungFiringTimelines[str] = RungFiringTimelines()
        current = {"A": 5, "B": 7, "C": 100, "D": 0, "E": 2}
        scan = 1
        batch: list[SimpleNamespace] = []
        for _ in range(rng.randint(1, 80)):
            path = rng.choice(paths)
            count = rng.choice([1, 1, 1, 2, 3, 4, 7, 30])
            if rng.random() < 0.05:
                current[rng.choice("ABCDE")] += rng.randint(-3, 3)
            ends = {}
            for recording in path.capture.recordings[0].values():
                for tag, delta, _varied in recording.from_ends:
                    ends[tag] = current[tag] + (delta or 0) * (count - 1)
            # Deltas from two rungs on one tag disagree, as no path's would: each rung has its own.
            for key, recording in path.capture.recordings[0].items():
                for offset in range(count):
                    writes = dict(recording.settled)
                    for tag, delta, _varied in recording.from_ends:
                        writes[tag] = (
                            ends[tag] if delta is None else ends[tag] - delta * (count - 1 - offset)
                        )
                    scans.append(key, scan + offset, writes, recording.varied)
            batch.append(SimpleNamespace(path=path, first=scan, count=count, ends=ends))
            current.update(ends)
            scan += count
            if rng.random() < 0.1:
                scan += rng.randint(1, 3)
            if rng.random() < 0.1:
                _record_columns(runs, batch, 0, frozenset())
                batch = []
        _record_columns(runs, batch, 0, frozenset())

        assert runs._fired_ranges == scans._fired_ranges
        assert _columns(runs) == _columns(scans)
        assert runs._varied_ranges == scans._varied_ranges
        assert runs._tags_by_rung == scans._tags_by_rung
        assert runs._writers_by_tag == scans._writers_by_tag
        assert runs._unknown_keys == scans._unknown_keys
        assert runs._partly_unknown == scans._partly_unknown

    @pytest.mark.usefixtures("small_limit")
    def test_a_tag_of_many_values_goes_unknown_as_it_would(self) -> None:
        path = _FakePath({"rung": _Recording({}, (("A", None, False),), frozenset())})
        runs: RungFiringTimelines[str] = RungFiringTimelines()
        scans: RungFiringTimelines[str] = RungFiringTimelines()
        segments = []
        for scan in range(1, 400):
            value = scan * scan % 97
            scans.append("rung", scan, {"A": value})
            segments.append(SimpleNamespace(path=path, first=scan, count=1, ends={"A": value}))
        _record_columns(runs, segments, 0, frozenset())
        assert scans._unknown_keys
        assert runs._unknown_keys == scans._unknown_keys
        assert runs._value_timelines == scans._value_timelines

    @pytest.mark.usefixtures("small_limit")
    def test_a_column_that_goes_unknown_in_a_head_stays_unknown(self) -> None:
        repeated: RungFiringTimelines[str] = RungFiringTimelines()
        tag_run: RungFiringTimelines[str] = RungFiringTimelines()
        scans: RungFiringTimelines[str] = RungFiringTimelines()
        scan = 1
        for value in range(0, 1200, 2):
            for timelines in (repeated, tag_run, scans):
                timelines.append("rung", scan, {"A": value * value})
            scan += 1
            if scans._unknown_keys:
                break
        else:
            pytest.fail("no column went unknown")
        repeated.append_repeated("rung", scan, 9, {"A": 1})
        tag_run.append_fired_run("rung", scan, scan + 8)
        tag_run.append_tag_run("rung", "A", scan, scan + 8, 1)
        for offset in range(9):
            scans.append("rung", scan + offset, {"A": 1})
        assert repeated._value_timelines == scans._value_timelines
        assert tag_run._value_timelines == scans._value_timelines

    def test_a_cold_tag_costs_a_run_not_a_scan(self) -> None:
        # One rung, its one tag moving and its others still: a million scans in a few calls.
        recording = _Recording({"Still": 3}, (("Acc", 1, False),), frozenset())
        path = _FakePath({"rung": recording})
        calls = {"tag": 0}

        class Counting(RungFiringTimelines[str]):
            __slots__ = ()

            def append_tag_run(self, *args: Any, **kwargs: Any) -> None:
                calls["tag"] += 1
                super().append_tag_run(*args, **kwargs)

        runs = Counting()
        segments = [
            SimpleNamespace(path=path, first=scan, count=1, ends={"Acc": scan})
            for scan in range(1, 5001)
        ]
        _record_columns(runs, segments, 0, frozenset())
        assert calls["tag"] == 2
        assert dict(runs.rung_writes_at("rung", 5000)) == {"Still": 3, "Acc": 5000}

    @pytest.mark.parametrize("seed", range(60))
    def test_paths_that_take_turns_record_as_appending_each_scan(self, seed: int) -> None:
        # Recordings in a fixed order, mostly one scan each, so tags switch between values.
        # Equal values of other types (1, 1.0, True) must still record as stepping does.
        rng = random.Random(seed)
        paths = [
            _FakePath({key: _random_recording(rng) for key in ("rung0", "rung1")})
            for _ in range(rng.randint(2, 3))
        ]
        runs: RungFiringTimelines[str] = RungFiringTimelines()
        scans: RungFiringTimelines[str] = RungFiringTimelines()
        current = {"A": 5, "B": 7, "C": 100, "D": 0, "E": 2}
        scan = 1
        segments: list[SimpleNamespace] = []
        for index in range(rng.randint(1, 120)):
            path = paths[index % len(paths)] if rng.random() < 0.9 else rng.choice(paths)
            count = 1 if rng.random() < 0.9 else rng.choice([2, 3])
            ends = {}
            for recording in path.capture.recordings[0].values():
                for tag, delta, _varied in recording.from_ends:
                    if rng.random() < 0.1:
                        current[tag] += 1
                    ends[tag] = current[tag] + (delta or 0) * (count - 1)
            for key, recording in path.capture.recordings[0].items():
                for offset in range(count):
                    writes = dict(recording.settled)
                    for tag, delta, _varied in recording.from_ends:
                        writes[tag] = (
                            ends[tag] if delta is None else ends[tag] - delta * (count - 1 - offset)
                        )
                    scans.append(key, scan + offset, writes, recording.varied)
            segments.append(SimpleNamespace(path=path, first=scan, count=count, ends=ends))
            current.update(ends)
            scan += count
        _record_columns(runs, segments, 0, frozenset())

        assert runs._fired_ranges == scans._fired_ranges
        assert _columns(runs) == _columns(scans)
        assert runs._varied_ranges == scans._varied_ranges
        assert runs._tags_by_rung == scans._tags_by_rung
        assert runs._writers_by_tag == scans._writers_by_tag
        assert runs._partly_unknown == scans._partly_unknown

    @pytest.mark.parametrize("values", [(5, _UNKNOWN_VALUE), (_UNKNOWN_VALUE, 5)])
    def test_a_run_switching_to_unknown_marks_the_column(self, values: tuple[Any, Any]) -> None:
        runs: RungFiringTimelines[str] = RungFiringTimelines()
        scans: RungFiringTimelines[str] = RungFiringTimelines()
        runs.append_fired_run("rung", 1, 6)
        runs.append_tag_run("rung", "A", 1, 6, values[0], None, False, values[1])
        for scan in range(1, 7):
            scans.append("rung", scan, {"A": values[(scan - 1) % 2]})
        assert runs._partly_unknown == scans._partly_unknown == {("rung", "A")}
        assert _columns(runs) == _columns(scans)

    def test_a_tag_that_takes_turns_costs_a_run_not_a_scan(self) -> None:
        on = _FakePath({"rung": _Recording({"Out": 1, "Still": 3}, (), frozenset())})
        off = _FakePath({"rung": _Recording({"Out": 0, "Still": 3}, (), frozenset())})
        calls = {"tag": 0}

        class Counting(RungFiringTimelines[str]):
            __slots__ = ()

            def append_tag_run(self, *args: Any, **kwargs: Any) -> None:
                calls["tag"] += 1
                super().append_tag_run(*args, **kwargs)

        runs = Counting()
        # Two scans with one recording end the turns, and they start again after.
        order = [on, off] * 2000 + [off] + [on, off] * 500
        segments = [
            SimpleNamespace(path=path, first=scan, count=1, ends={})
            for scan, path in enumerate(order, start=1)
        ]
        _record_columns(runs, segments, 0, frozenset())
        assert calls["tag"] == 3
        for scan, out_value in ((3999, 1), (4000, 0), (4001, 0), (4002, 1), (4003, 0)):
            assert dict(runs.rung_writes_at("rung", scan)) == {"Out": out_value, "Still": 3}

    def test_flips_that_switch_every_scan_commit_as_one_run(self) -> None:
        calls = {"n": 0}

        class Counting(RungFiringTimelines[str]):
            __slots__ = ()

            def append(self, *args: Any, **kwargs: Any) -> None:
                calls["n"] += 1
                super().append(*args, **kwargs)

            def append_tag_run(self, *args: Any, **kwargs: Any) -> None:
                calls["n"] += 1
                super().append_tag_run(*args, **kwargs)

        runs = Counting()
        segments = [_flip(scan, scan % 2 == 1) for scan in range(1, 601)]
        coast_run._record_committed(runs, segments)
        assert calls["n"] == 1
        assert dict(runs.rung_writes_at("Q", 599)) == {"Q": True}
        assert dict(runs.rung_writes_at("Q", 600)) == {"Q": False}

    @pytest.mark.parametrize("seed", range(60))
    def test_flips_commit_as_appending_each_scan(self, seed: int) -> None:
        # Mostly two values by turns, with a third value, a gap, a count, and equal values of
        # other types (1, 1.0, True) now and then.
        rng = random.Random(seed)
        pair = rng.choice([(True, False), (1, 0), (1.0, 0.0), (5, 7)])
        others = [2, 1, 1.0, True, 0, False, -0.0, pymath.nan]
        runs: RungFiringTimelines[str] = RungFiringTimelines()
        scans: RungFiringTimelines[str] = RungFiringTimelines()
        segments = []
        scan = 1
        for index in range(rng.randint(1, 120)):
            kind = rng.random()
            if kind < 0.05:
                count = rng.randint(2, 4)
                path = SimpleNamespace(moves=CoastMoves((("Q", 1),), (), (), ()))
                segments.append(
                    SimpleNamespace(path=path, first=scan, count=count, ends={"Q": count})
                )
                for offset in range(count):
                    scans.append("Q", scan + offset, {"Q": 1 + offset})
                scan += count
                continue
            value = pair[index % 2] if kind < 0.8 else rng.choice(others)
            segments.append(_flip(scan, value))
            scans.append("Q", scan, {"Q": value})
            scan += 1 + (rng.random() < 0.05)
        coast_run._record_committed(runs, segments)
        assert runs._fired_ranges == scans._fired_ranges
        assert _columns(runs) == _columns(scans)
        assert runs._counts == scans._counts


def _flip(scan: int, after: Any) -> SimpleNamespace:
    path = SimpleNamespace(moves=CoastMoves((), (), (("Q", None, after),), ()))
    return SimpleNamespace(path=path, first=scan, count=1, ends={})


class TestARungThatFiresInsideARange:
    """Set and reset where no scan outside the range would see it."""

    def _stepped(self, scans: int) -> PLC:
        plc = _runner(_set_and_reset_inside_a_wait, 0.1)
        for _ in range(scans):
            plc.step()
        return plc

    def _check(self, plc: PLC, stepped: PLC) -> None:
        assert plc.current_state.scan_id == stepped.current_state.scan_id
        assert plc.query.cold_rungs() == stepped.query.cold_rungs()
        assert plc.query.hot_rungs() == stepped.query.hot_rungs()
        tip = plc.current_state.scan_id
        for scan in range(95, 105):
            assert plc.rung_firings(scan) == stepped.rung_firings(scan), scan
        for scan in (101, 150, 201, tip):
            assert str(plc.cause(Hit, scan)) == str(stepped.cause(Hit, scan)), scan
        assert str(plc.cause(Hit)) == str(stepped.cause(Hit))
        assert str(plc.effect(Hit, 101, max_scans=200)) == str(
            stepped.effect(Hit, 101, max_scans=200)
        )

    def test_in_a_coast(self, strict) -> None:
        plc = _runner(_set_and_reset_inside_a_wait, 0.1)
        stats: dict[str, int] = {}
        coast_until(plc, lambda _s: False, budget=600, predicate_reads=frozenset(), stats=stats)
        assert stats["stretched_scans"] > 500
        self._check(plc, self._stepped(600))

    def test_in_a_compiled_run(self, loop_from_first_scan) -> None:
        plc = _runner(_set_and_reset_inside_a_wait, 0.1)
        plc.run_for(0.1 * 600)
        assert plc._unrecorded_scans
        self._check(plc, self._stepped(600))


def _writes_two_values_a_scan() -> None:
    # A loop's record cannot say which attempt was the rung's last.
    with rung():
        on_delay(T, 30000)
    with rung():
        copy(T.Acc, X)
        math(T.Acc + 1, X)
    with rung(X > 2):
        out(Hit)


def _writes_too_many_values() -> None:
    # A stepped run's record gives up on a column this various.
    with rung():
        on_delay(T, 30000)
    with rung():
        math(T.Acc * T.Acc % 1009, X)
    with rung(X > 2):
        out(Hit)


@pytest.mark.usefixtures("small_limit")
class TestRungFiringsAlwaysHaveTheirValues:
    SCANS = 1000

    def _stepped(self, build) -> PLC:
        plc = _runner(build, 0.01)
        for _ in range(self.SCANS):
            plc.step()
        return plc

    def _coasted(self, build) -> PLC:
        plc = _runner(build, 0.01)
        coast_until(plc, lambda _state: False, budget=self.SCANS)
        return plc

    @pytest.mark.parametrize("build", [_writes_two_values_a_scan, _writes_too_many_values])
    @pytest.mark.parametrize("run", ["_stepped", "_coasted"])
    def test_each_says_what_the_scan_wrote(self, build, run: str) -> None:
        plc = getattr(self, run)(build)
        stepped = self._stepped(build)
        for scan in (1, 2, 150, 500, 777, self.SCANS):
            firings = plc.rung_firings(scan)
            assert firings == stepped.rung_firings(scan), scan
            assert firings[1]["AdvX"] == plc.history.at(scan).tags["AdvX"], scan

    def test_the_records_did_give_up_on_these(self) -> None:
        # Or the test above asks nothing of the replay.
        for plc in (
            self._coasted(_writes_two_values_a_scan),
            self._stepped(_writes_too_many_values),
        ):
            assert plc._recorded_rung_firings(777)[1]["AdvX"] is _UNKNOWN_VALUE

    def test_too_far_to_step_again_is_a_named_error(self, monkeypatch) -> None:
        plc = self._stepped(_writes_too_many_values)
        monkeypatch.setattr(runner, "SETTLE_SCAN_LIMIT", 10)
        anchor = plc._nearest_checkpoint_at_or_before(776)
        assert anchor is not None and 777 - anchor > 10
        with pytest.raises(UnrecordedScansError, match=r"scans 777\.\.777 include"):
            plc.rung_firings(777)

    def test_a_search_asking_about_its_parent_gets_its_own_refusal(self, monkeypatch) -> None:
        # The scans are the parent's, and the parent is no search.
        fork = self._stepped(_writes_too_many_values).fork()
        fork._search_refuses_restart = True
        monkeypatch.setattr(runner, "SETTLE_SCAN_LIMIT", 10)
        with pytest.raises(SearchQuestionRefused, match=r"scans 777\.\.777 include"):
            fork.rung_firings(777)


def test_a_long_wait_runs_in_the_loop() -> None:
    plc = _runner(_ramp, 0.01)
    stats: dict[str, int] = {}
    coast_until(plc, lambda _s: False, budget=SCANS, predicate_reads=frozenset(), stats=stats)
    assert stats["stretched_scans"] > SCANS / 2
    assert memo_of(plc).compiles == 1


def test_a_coast_that_ends_before_its_first_attempt_compiles_nothing() -> None:
    plc = _runner(_ramp, 0.01)
    coast_until(plc, lambda _s: False, budget=coast_run.ENTRY_WAIT - 1, predicate_reads=frozenset())
    assert memo_of(plc).compiles == 0
    assert plc._compiled_replay_kernel is None


def test_a_coast_too_short_to_pay_traces_nothing(monkeypatch) -> None:
    monkeypatch.setattr(coast_run, "TRACE_ROOM", 16)
    plc = _runner(_ramp, 0.01)
    coast_until(plc, lambda _s: False, budget=15, predicate_reads=frozenset())
    memo = memo_of(plc)
    # Its price needs to know whether the program has a kernel, so it compiles one.
    assert (memo.compiles, memo.traces) == (1, 0)
    # A kernel at hand still runs the paths it knows, and learns no new one.
    coast_until(plc, lambda _s: False, budget=SCANS, predicate_reads=frozenset())
    learned = (memo.compiles, memo.traces)
    stats: dict[str, int] = {}
    coast_until(plc, lambda _s: False, budget=15, predicate_reads=frozenset(), stats=stats)
    assert (memo.compiles, memo.traces) == learned
    assert stats["stretched_scans"] > 0


def test_the_price_is_settled_before_the_loop_first_tries() -> None:
    # A stretch run before its wait's price is known could not be priced.
    assert coast_run.ENTRY_WAIT >= coast_run.UNIT_SCANS_AT_START


def test_a_reboot_forgets_the_scans_priced_at_the_loops_price(monkeypatch) -> None:
    # A reboot numbers scans from 0 again, so an old priced id would price a new scan.  With no
    # trace the loop never runs, so the scans past the first are interpreted and priced.
    monkeypatch.setattr(coast_run, "TRACE_ROOM", 10**9)
    plc = _runner(_ramp, 0.01)
    coast_until(plc, lambda _s: False, budget=50, predicate_reads=frozenset())
    assert plc._loop_priced_scans
    plc.reboot()
    assert not plc._loop_priced_scans


def test_a_monitor_fires_on_the_scan_stepping_fires_it() -> None:
    plc = _runner(_ramp, 0.01)
    twin = plc.fork()
    seen: list[tuple[int, Any, Any]] = []
    expected: list[tuple[int, Any, Any]] = []
    plc.monitor(X, lambda now, before: seen.append((plc.current_state.scan_id, before, now)))
    twin.monitor(X, lambda now, before: expected.append((twin.current_state.scan_id, before, now)))
    coast_until(plc, lambda _s: False, budget=SCANS, predicate_reads=frozenset())
    twin.run(cycles=SCANS)
    assert seen == expected and len(seen) > 2


def test_a_tag_that_moves_without_a_write_keeps_the_coast_interpreted() -> None:
    clock = system.sys.clock_100ms
    plc = _runner(_ramp, 0.01)
    start = plc.current_state.scan_id
    stats: dict[str, int] = {}
    coast_until(
        plc,
        lambda _state: False,
        budget=SCANS,
        predicate_reads=frozenset((clock.name,)),
        stats=stats,
    )
    assert plc.current_state.scan_id == start + SCANS
    assert stats["logical_scans"] == SCANS
    assert stats["stretched_scans"] == 0


def test_a_saturated_timer_is_a_path_of_its_own() -> None:
    """The source is the same before and after the limit. What it moves is not."""

    def saturates() -> None:
        T = Timer("SatT")
        with rung():
            on_delay(T, 100)

    plc = _runner(saturates, 0.5)
    stats: dict[str, int] = {}
    coast_until(plc, lambda _s: False, budget=1000, predicate_reads=frozenset(), stats=stats)
    assert plc.current_state.tags["SatT_Acc"] == 32767
    # Saturation takes 66 scans, and the 900 after it stay in the loop as well.
    assert stats["kernel_scans"] < 100


def test_kernel_and_path_caps_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(coast_run, "MAX_PATHS", 2)
    plc = _runner(CASES["staircase_mirror"], 0.3)
    coast_until(plc, lambda _s: False, budget=SCANS, predicate_reads=frozenset())
    memo = memo_of(plc)
    assert all(len(held.paths) <= 2 for held in memo.paths.values())


def test_columns_kept_by_content_have_their_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    uncapped = _runner(CASES["staircase_mirror"], 0.3)
    coast_until(uncapped, lambda _s: False, budget=SCANS, predicate_reads=frozenset())
    assert max(len(held.interned) for held in memo_of(uncapped).paths.values()) > 2

    monkeypatch.setattr(coast_run, "MAX_INTERNED", 2)
    plc = _runner(CASES["staircase_mirror"], 0.3)
    coast_until(plc, lambda _s: False, budget=SCANS, predicate_reads=frozenset())
    assert all(len(held.interned) <= 2 for held in memo_of(plc).paths.values())
    # Past the cap two paths may no longer see they agree, and the answers are the same.
    twin = _runner(CASES["staircase_mirror"], 0.3)
    seed_records(twin, twin)
    for _ in range(plc.state.scan_id - twin.state.scan_id):
        twin.step()
    compare_records("capped columns", plc, twin, 0)


class TestAKernelThatWillNotCompile:
    """Not a gap: pyrung's own bug.  It is said, and the scans still answer."""

    @pytest.fixture(autouse=True)
    def _broken(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def broken(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("a codegen bug")

        monkeypatch.setattr(codegen, "compile_kernel", broken)

    def _stepped(self, scans: int = SCANS) -> PLC:
        plc = _runner(CASES["staircase_mirror"], 0.3)
        for _ in range(scans):
            plc.step()
        return plc

    def test_a_coast_runs_interpreted(self) -> None:
        plc = _runner(CASES["staircase_mirror"], 0.3)
        with pytest.warns(RuntimeWarning, match="a codegen bug"):
            coast_until(plc, lambda _s: False, budget=SCANS, predicate_reads=frozenset())
        assert plc._compiled_replay_kernel is False
        assert plc.state.tags == self._stepped().state.tags

    def test_a_run_runs_interpreted(self) -> None:
        plc = _runner(CASES["staircase_mirror"], 0.3)
        with pytest.warns(RuntimeWarning, match=r"could not compile these scans \(RuntimeError"):
            plc.run_for(900.0)  # the first thousand scans are interpreted anyway
        assert plc.state.tags == self._stepped(plc.state.scan_id - 1).state.tags

    def test_a_replay_seeks_interpreted(self) -> None:
        plc = self._stepped()
        with pytest.warns(RuntimeWarning, match="a codegen bug"):
            kernel = plc._compiled_replay_supported_kernel()
        assert kernel is None
        assert plc.replay_to(SCANS // 2).state.tags == plc.history.at(SCANS // 2).tags


def test_the_kernel_held_longest_unused_goes_first() -> None:
    memo = coast_run.CoastMemo()
    program = object()

    def runner_of(hold: object, *, stubbed: bool = False) -> Any:
        return SimpleNamespace(
            _compiled_replay_kernel=None,
            _synthesis=SimpleNamespace(plant=(), holds=(hold,)),
            _program=program,
            _compiled_replay_supported_kernel=object,
            _modbus_stubbed=stubbed,
        )

    first, second, third = object(), object(), object()
    kept = coast_run._kernel_for(runner_of(first), memo)
    coast_run._kernel_for(runner_of(second), memo)
    assert coast_run._kernel_for(runner_of(first), memo) is kept
    coast_run._kernel_for(runner_of(third), memo)
    assert coast_run._kernel_for(runner_of(first), memo) is kept
    assert memo.compiles == 3
    assert len(memo.kernels) == coast_run.MAX_KERNELS == 2
    # A how() fork may compile a kernel its session is refused, so the two don't share one.
    assert coast_run._kernel_for(runner_of(first, stubbed=True), memo) is not kept
    assert memo.compiles == 4


class TestCheckpointsInAStretch:
    SCANS = 12_000

    def _coasted(self, **kwargs: Any) -> PLC:
        plc = PLC(_program(_ramp), dt=0.01, **kwargs)
        plc.patch({A: False})
        plc.step()
        coast_until(plc, lambda _s: False, budget=self.SCANS, predicate_reads=frozenset())
        return plc

    def _stepped(self) -> PLC:
        plc = PLC(_program(_ramp), dt=0.01)
        plc.patch({A: False})
        for _ in range(self.SCANS + 1):
            plc.step()
        return plc

    def test_they_are_wider_than_stepping_leaves(self) -> None:
        plc = self._coasted()
        assert plc.state.scan_id > self.SCANS
        interval = plc._checkpoint_interval * coast_run.STRETCH_CHECKPOINT_INTERVALS
        assert len(plc._checkpoints) <= self.SCANS // interval + 3

    def test_a_thinned_history_reads_the_same(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(coast_run, "MAX_CHECKPOINTS", 3)
        plc = self._coasted()
        assert len(plc._checkpoints) <= 3
        stepped = self._stepped()
        for scan in (1, 150, 2500, 6001, 9999, self.SCANS):
            plc._recent_state_cache.clear()
            plc._replay_slabs.clear()
            _same_tags(dict(plc.history.at(scan).tags), dict(stepped.history.at(scan).tags))
        fork, twin = plc.fork_from(6001), stepped.fork_from(6001)
        for _ in range(5):
            fork.step()
            twin.step()
        _same_tags(dict(fork.state.tags), dict(twin.state.tags))

    def test_retention_holds_inside_a_stretch(self) -> None:
        plc = self._coasted(history=4000)
        assert plc.history.oldest_scan_id >= self.SCANS - 4000 - 2000
        assert len(plc._checkpoints) <= 4
        with pytest.raises(KeyError):
            plc.history.at(1)


class TestThinningCheckpoints:
    @staticmethod
    def _counting() -> Any:
        return _program(_count_while_forced)

    def test_a_force_changed_on_a_dropped_scan_is_still_known(self) -> None:
        plc, whole = (PLC(self._counting(), dt=0.1, checkpoint_interval=10) for _ in range(2))
        for each in (plc, whole):
            each.step()
            for scan in range(1, 80):
                # The change lands on checkpoint scans, the records a thinning weighs.
                if scan % 20 == 0:
                    each.force(A, scan % 40 == 0)
                each.step()
        forced_records = dict(plc._scan_log._force_changes_by_scan)
        assert len(plc._checkpoints) > 4
        plc._thin_checkpoints(4)
        assert len(plc._checkpoints) < len(whole._checkpoints)
        kept = plc._scan_log._force_changes_by_scan
        assert len(kept) < len(forced_records)
        for scan in range(1, plc.state.scan_id + 1):
            plc._recent_state_cache.clear()
            plc._replay_slabs.clear()
            whole._recent_state_cache.clear()
            whole._replay_slabs.clear()
            _same_tags(dict(plc.history.at(scan).tags), dict(whole.history.at(scan).tags))

    def test_a_record_that_only_changes_a_value_type_stays(self) -> None:
        plc = PLC(self._counting(), dt=0.1, checkpoint_interval=10)
        log = plc._scan_log
        log.record_force_changes(10, {"X": True})
        log.record_force_changes(20, {"X": 1})
        log.record_force_changes(30, {"X": 1})
        log.drop_force_records_unchanged_at({20, 30})
        assert sorted(log._force_changes_by_scan) == [10, 20]

    def test_a_plant_change_keeps_its_checkpoint(self) -> None:
        plc = PLC(self._counting(), dt=0.1, checkpoint_interval=10)
        for _ in range(81):
            plc.step()
        plc._plant_changes = [(20, [])]
        plc._thin_checkpoints(2)
        assert 20 in plc._checkpoints
        assert 40 not in plc._checkpoints or 60 not in plc._checkpoints


Toggle = Bool("AdvToggle")


def _fires_every_other_scan() -> None:
    with rung(~Toggle):
        out(Toggle)
    with rung(Toggle):
        math(X + 1, X)
    with rung():
        on_delay(T, 30000)


def test_a_count_with_values_before_the_loop_goes_unknown_on_the_scan_stepping_does(
    strict, small_limit
) -> None:
    # Forty scans first give the count twenty entries, so the loop counts on from them.
    plc = _runner(_fires_every_other_scan, 0.01)
    for _ in range(40):
        plc.step()
    twin = plc.fork()
    seed_records(twin, plc)
    start = plc.current_state.scan_id
    coast_until(plc, lambda _s: False, budget=SCANS, predicate_reads=frozenset())
    while twin.current_state.scan_id < plc.current_state.scan_id:
        twin.step()
    assert any(tag == X.name for _rung, tag in plc._rung_firing_timelines._unknown_keys)
    compare_records("count", plc, twin, start)


Counts = [Int(f"AdvCount{rung}") for rung in range(3)]


def _three_counts() -> None:
    with rung(~Toggle):
        out(Toggle)
    for count in Counts:
        with rung(Toggle):
            math(count + 1, count)


def test_counts_that_go_unknown_cycles_apart_keep_the_loop_planning(
    strict, monkeypatch: pytest.MonkeyPatch
) -> None:
    plc = _runner(_three_counts, 0.01)
    # Each count first takes squares, three more than the count before.  So the counts reach
    # the entry limit three cycles apart.
    for value in range(19):
        plc.patch(
            {
                c: 50_000 + 1000 * j + value * value
                for j, c in enumerate(Counts)
                if value < 10 + 3 * j
            }
        )
        plc.step()
        plc.step()
    twin = plc.fork()
    seed_records(twin, plc)
    start = plc.current_state.scan_id
    stepped: list[int] = []
    record = coast_run._record_scan_by_scan

    def counted(plc: PLC, segments: list[Any], kernel_paths: Any) -> None:
        stepped.append(sum(segment.count for segment in segments))
        record(plc, segments, kernel_paths)

    monkeypatch.setattr(coast_run, "_record_scan_by_scan", counted)
    coast_until(plc, lambda _s: False, budget=SCANS * 5, predicate_reads=frozenset())
    while twin.current_state.scan_id < plc.current_state.scan_id:
        twin.step()
    assert len(plc._rung_firing_timelines._unknown_keys) >= 3
    assert sum(stepped) < SCANS // 2
    compare_records("counts", plc, twin, start)


class TestRecordsPastTheirCap:
    SCANS = 12_000

    def _coasted(self, monkeypatch: pytest.MonkeyPatch, runs: int) -> PLC:
        monkeypatch.setattr(coast_run, "MAX_RECORD_RUNS", runs)
        plc = _runner(_fires_every_other_scan, 0.01)
        coast_until(plc, lambda _s: False, budget=self.SCANS, predicate_reads=frozenset())
        return plc

    def _stepped(self, plc: PLC) -> PLC:
        stepped = _runner(_fires_every_other_scan, 0.01)
        seed_records(stepped, stepped)
        while stepped.state.scan_id < plc.state.scan_id:
            stepped.step()
        return stepped

    def test_stepping_stops_growing_and_settles_to_every_record(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(coast_run, "MAX_RECORD_RUNS", 200)
        capped = _runner(_fires_every_other_scan, 0.01)
        every = _runner(_fires_every_other_scan, 0.01)
        seed_records(every, every)
        every._records_bounded = False
        for _ in range(4000):
            capped.step()
            every.step()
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
        # X's column turns Unknown, so rung_firings() steps again from the start.  Its replay
        # passes the cap long before the scan it was asked about.
        plc = _runner(_fires_every_other_scan, 0.01)
        for _ in range(3000):
            plc.step()
        truth = plc.rung_firings(2501)
        assert truth
        plc._checkpoints.clear()
        monkeypatch.setattr(coast_run, "MAX_RECORD_RUNS", 200)
        assert plc.rung_firings(2501) == truth

    def test_a_reboot_records_again(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(coast_run, "MAX_RECORD_RUNS", 200)
        plc = _runner(_fires_every_other_scan, 0.01)
        for _ in range(1000):
            plc.step()
        assert plc._records_full
        plc.reboot()
        for _ in range(10):
            plc.step()
        assert not plc._unrecorded_scans
        assert plc._rung_firing_timelines.at(plc.state.scan_id)

    def test_with_history_stepping_records_every_scan(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(coast_run, "MAX_RECORD_RUNS", 200)
        plc = PLC(_program(_fires_every_other_scan), dt=0.01, history=3000)
        for _ in range(2000):
            plc.step()
        assert not plc._unrecorded_scans
        assert plc._rung_firing_timelines.run_count() > 1000

    def test_a_fork_from_replay_to_bounds_its_memory_as_its_source_does(self) -> None:
        plc = PLC(_program(_fires_every_other_scan), dt=0.01, history=1000)
        for _ in range(3000):
            plc.step()
        fork = plc._replay_to_interpreted(2900)
        assert fork._records_bounded
        for _ in range(1600):
            fork.step()
        assert fork._initial_scan_id == 3400

    def test_they_stop_growing_and_read_the_same(self, monkeypatch: pytest.MonkeyPatch) -> None:
        plc = self._coasted(monkeypatch, 200)
        held = plc._rung_firing_timelines.run_count()
        assert held < self.SCANS / 3
        assert plc._unrecorded_scans
        stepped = self._stepped(plc)
        tip = plc.state.scan_id
        assert plc.query.cold_rungs() == stepped.query.cold_rungs()
        assert plc.query.hot_rungs() == stepped.query.hot_rungs()
        for scan in (tip - 7, tip - 1, tip):
            assert str(plc.cause(Toggle, scan)) == str(stepped.cause(Toggle, scan))
        assert not plc._unrecorded_scans
        compare_records("records past the cap", plc, stepped, 0)

    def test_one_scan_far_from_a_checkpoint_counts_the_run_up(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        plc = self._coasted(monkeypatch, 200)
        tip = plc.state.scan_id
        first, last = plc._unrecorded_scans[-1]
        plc._checkpoints.clear()
        monkeypatch.setattr(runner, "SETTLE_SCAN_LIMIT", last - plc._initial_scan_id - 1)
        with pytest.raises(UnrecordedScansError) as refused:
            plc.rung_firings(last)
        assert refused.value.scans == last - plc._initial_scan_id
        assert tip == plc.state.scan_id
        assert plc._unrecorded_scans[-1] == (first, last)

    def test_a_settle_polls_the_searchs_limits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        plc = self._coasted(monkeypatch, 200)
        first, last = plc._unrecorded_scans[-1]
        plc._checkpoints.clear()
        ran_out = RuntimeError("out of time")
        polls = {"n": 0}

        def check() -> None:
            polls["n"] += 1
            if polls["n"] == 5:
                raise ran_out

        memo_of(plc).check_limits = check
        with pytest.raises(RuntimeError, match="out of time"):
            plc.rung_firings(last)
        assert polls["n"] == 5
        # Nothing of it was kept, and a later question can still ask.
        assert plc._unrecorded_scans[-1] == (first, last)

    def test_too_far_to_settle_is_a_named_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        plc = self._coasted(monkeypatch, 200)
        monkeypatch.setattr(runner, "SETTLE_SCAN_LIMIT", 10)
        with pytest.raises(UnrecordedScansError):
            plc.query.cold_rungs()


def test_a_loop_asks_the_stop_predicate_only_after_a_scan_that_changes_its_reads() -> None:
    # X steps once in 50 scans.  In between, the loop writes X but holds it.
    plc = _runner(_ramp, 0.01)
    twin = plc.fork()
    asked_in_the_loop = 0

    def reached(state: Any) -> bool:
        nonlocal asked_in_the_loop
        if isinstance(state, coast_run._SeenState):
            asked_in_the_loop += 1
        return state.tags[X.name] >= 5

    stats: dict[str, int] = {}
    hit = coast_until(plc, reached, budget=SCANS, predicate_reads=frozenset((X.name,)), stats=stats)
    while twin.current_state.tags[X.name] < 5:
        twin.step()
    assert hit
    assert plc.current_state.scan_id == twin.current_state.scan_id
    assert stats["stretched_scans"] > 150
    assert asked_in_the_loop <= 5


SetY = Int("AdvSetY")


def _ramp_then_set() -> None:
    with rung():
        on_delay(T, 30000)
    with rung():
        copy(T.Acc // 500, X)
    with rung(X >= 1):
        copy(7, SetY)


def test_a_loop_that_stores_a_constant_in_a_read_tag_compiles_without_a_warning() -> None:
    # SetY moves once, so later traces store the literal 7 into a tag the predicate reads.
    plc = _runner(_ramp_then_set, 0.01)
    twin = plc.fork()

    def reached(state: Any) -> bool:
        return state.tags[X.name] >= 5 and state.tags[SetY.name] == 7

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        hit = coast_until(
            plc, reached, budget=SCANS, predicate_reads=frozenset((X.name, SetY.name))
        )
    while twin.current_state.tags[X.name] < 5:
        twin.step()
    assert hit
    assert plc.current_state.scan_id == twin.current_state.scan_id


FlipY = Int("AdvFlipY")


def _flips_between_two_values() -> None:
    with rung(~Toggle):
        out(Toggle)
    with rung(Toggle):
        copy(5, FlipY)
    with rung(~Toggle):
        copy(7, FlipY)


@pytest.mark.parametrize(
    "build, steps",
    [(_flips_between_two_values, False), (_fires_every_other_scan, True)],
    ids=["same values", "a count that steps"],
)
def test_a_repeating_stretch_goes_in_as_a_repeat_and_reads_back_as_stepping(
    strict, build, steps: bool
) -> None:
    plc = _runner(build, 0.01)
    stepped = _runner(build, 0.01)  # the surveys read a runner's own epoch
    seed_records(stepped, plc)
    start = plc.current_state.scan_id
    coast_until(plc, lambda _s: False, budget=SCANS * 5, predicate_reads=frozenset())
    while stepped.current_state.scan_id < plc.current_state.scan_id:
        stepped.step()
    timelines = plc._rung_firing_timelines
    tables = (timelines._fired_ranges, timelines._value_timelines)
    repeats = [e for t in tables for ranges in t.values() for e in ranges if type(e) is Repeat]
    assert repeats
    assert any(repeat.steps for repeat in repeats) == steps
    assert timelines.run_count() < 100 < stepped._rung_firing_timelines.run_count()
    compare_records("repeat", plc, stepped, start)
    assert plc.query.cold_rungs() == stepped.query.cold_rungs()
    assert plc.query.hot_rungs() == stepped.query.hot_rungs()
    tip = plc.current_state.scan_id
    middle = start + SCANS * 5 // 2
    for scan in (start + 1, start + 2, middle, middle + 1, tip - 1, tip):
        assert plc.rung_firings(scan) == stepped.rung_firings(scan), scan
        assert dict(plc.history.at(scan).tags) == dict(stepped.history.at(scan).tags), scan
        for tag in (Toggle, FlipY, X):
            assert str(plc.cause(tag, scan)) == str(stepped.cause(tag, scan)), (tag, scan)
            assert str(plc.effect(tag, scan, max_scans=50)) == str(
                stepped.effect(tag, scan, max_scans=50)
            ), (tag, scan)


TurnRamp = Real("AdvTurnRamp")


def _takes_turns_beside_a_ramp() -> None:
    with rung(~Toggle):
        out(Toggle)
    with rung(Toggle):
        copy(5, FlipY)
    with rung(~Toggle):
        copy(7, FlipY)
    with rung():
        math(TurnRamp + 0.1, TurnRamp)


def test_tags_that_take_turns_go_in_as_runs_and_read_back_as_stepping(
    strict, monkeypatch: pytest.MonkeyPatch
) -> None:
    plc = _runner(_takes_turns_beside_a_ramp, 0.01)
    stepped = _runner(_takes_turns_beside_a_ramp, 0.01)
    seed_records(stepped, plc)
    start = plc.current_state.scan_id
    turns = {"n": 0}
    append_tag_run = RungFiringTimelines.append_tag_run

    def counted(self: Any, *args: Any, **kwargs: Any) -> None:
        if len(args) == 8 and args[7] is not rung_firings._ABSENT:
            turns["n"] += 1
        append_tag_run(self, *args, **kwargs)

    monkeypatch.setattr(RungFiringTimelines, "append_tag_run", counted)
    stats: dict[str, int] = {}
    coast_until(plc, lambda _s: False, budget=SCANS * 5, predicate_reads=frozenset(), stats=stats)
    while stepped.current_state.scan_id < plc.current_state.scan_id:
        stepped.step()
    assert stats["stretched_scans"] > SCANS * 4
    assert turns["n"]
    compare_records("turns", plc, stepped, start)
    tip = plc.current_state.scan_id
    for scan in (start + 1, start + 2, tip - 1, tip):
        assert plc.rung_firings(scan) == stepped.rung_firings(scan), scan
        for tag in (Toggle, FlipY):
            assert str(plc.cause(tag, scan)) == str(stepped.cause(tag, scan)), (tag, scan)
            assert str(plc.effect(tag, scan, max_scans=50)) == str(
                stepped.effect(tag, scan, max_scans=50)
            ), (tag, scan)


def _cycles_in_walked_from_each_first(segments: list[Any]) -> list[tuple[int, int, int]]:
    """Reproduce ``_cycles_in`` as it was, walking the keys again from each first segment."""
    found: list[tuple[int, int, int]] = []
    count = len(segments)
    keys = [(id(segment.path), segment.count) for segment in segments]
    least = coast_run.WARM_CYCLES + 2
    first = 0
    while first + least <= count:
        cover, length = 0, 0
        top = first + min(coast_run.MAX_CYCLE_SEGMENTS, (count - first) // least)
        for at in range(first + 1, top + 1):
            if keys[at] != keys[first]:
                continue
            candidate = at - first
            end = coast_run._periodic_end(keys, first, candidate)
            reach = (end - first) // candidate * candidate
            if reach > cover:
                cover, length = reach, candidate
        if not length:
            first += 1
            continue
        if coast_run._worth_a_repeat(segments, first, length, cover // length):
            end = coast_run._stepping_end(segments, first, length, first + cover)
            cycles = (end - first) // length
            if coast_run._worth_a_repeat(segments, first, length, cycles):
                found.append((first, length, cycles))
                first += cycles * length
                continue
            cover = end - first
        first = max(first + 1, first + cover - length)
    return found


def _random_segments(rng: random.Random, count: int) -> list[Any]:
    paths = [object() for _ in range(3)]
    pattern = [rng.choice(paths) for _ in range(rng.randint(1, 4))]
    every = rng.choice([9, 40, 1000])  # segments between changes of a text value
    segments = []
    for position in range(count):
        if rng.random() < 0.01:
            pattern = [rng.choice(paths) for _ in range(rng.randint(1, 4))]
        path = pattern[position % len(pattern)]
        ends = {"step": position // len(pattern), "text": f"t{position // every}"}
        segments.append(coast_run._Segment(path, position * 60, 60, ends))
    return segments


def test_the_cycles_found_do_not_depend_on_walking_the_keys_again() -> None:
    for seed in range(30):
        segments = _random_segments(random.Random(seed), 600)
        assert coast_run._cycles_in(segments) == _cycles_in_walked_from_each_first(segments), seed


def test_a_long_repeating_stretch_is_walked_once(monkeypatch: pytest.MonkeyPatch) -> None:
    paths = (object(), object())
    # The paths take turns, and a text value that changes every seven cycles ends each run.
    segments = [
        coast_run._Segment(paths[position % 2], position * 40, 40, {"x": f"v{position // 14}"})
        for position in range(4000)
    ]
    walks: list[int] = []
    periodic_end = coast_run._periodic_end

    def counted(keys: Any, first: int, length: int) -> int:
        walks.append(first)
        return periodic_end(keys, first, length)

    monkeypatch.setattr(coast_run, "_periodic_end", counted)
    runs = coast_run._cycles_in(segments)
    assert len(runs) == 285
    assert len(walks) <= coast_run.MAX_CYCLE_SEGMENTS
