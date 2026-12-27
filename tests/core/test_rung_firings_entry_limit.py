"""A column turns Unknown on the same scan however its scans went in.

Without a history window, stepping turns a column Unknown on its ``_ENTRY_LIMIT``-th change.  A
settle must turn it Unknown on that scan too.  So a question gets the same candidate scans
whether the jit ran or not.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from typing import Any

import pytest

from pyrung.core import (
    PLC,
    Bool,
    Int,
    Program,
    SystemState,
    copy,
    math,
    out,
    rung,
    rung_firings,
)
from pyrung.core.rung_firings import _ENTRY_LIMIT, _UNKNOWN_VALUE, RungFiringTimelines
from tests.core.rung_records import value_at

KEY = (0, "a")
ONE = frozenset((0,))


def _flasher(scan_id: int) -> bool:
    """Return True for three scans, then False for three, and repeat."""
    return (scan_id - 1) // 3 % 2 == 0


def _held(scan_id: int) -> int:
    """Return a count that stays on each value for three scans."""
    return (scan_id - 1) // 3


# Each shape changes the column once every three scans.  So the column turns Unknown on the
# first scan of its thousandth value.
SHAPES = [pytest.param(_flasher, 6, id="flasher"), pytest.param(_held, 3, id="held count")]
CROSSING = 3 * (_ENTRY_LIMIT - 1) + 1
LAST = CROSSING + 300


def _stepped(writes: Callable[[int], Any], last: int = LAST) -> RungFiringTimelines:
    stepped: RungFiringTimelines = RungFiringTimelines()
    for scan_id in range(1, last + 1):
        stepped.append(0, scan_id, {"a": writes(scan_id)})
    return stepped


def _assert_same(ours: RungFiringTimelines, stepped: RungFiringTimelines, last: int) -> None:
    for scan_id in range(last + 2):
        mine, theirs = value_at(ours, 0, "a", scan_id), value_at(stepped, 0, "a", scan_id)
        assert mine is theirs or (_UNKNOWN_VALUE not in (mine, theirs) and mine == theirs), scan_id
    assert ours._unknown_keys == stepped._unknown_keys
    assert ours._counts == stepped._counts
    for before in (last // 2, CROSSING, CROSSING + 1, CROSSING + 7, last + 1):
        assert ours.tag_transition_candidate_scans_before(
            ONE, "a", before
        ) == stepped.tag_transition_candidate_scans_before(ONE, "a", before), before


@pytest.mark.parametrize(("writes", "period"), SHAPES)
def test_stepping_turns_a_column_unknown_after_its_last_entry(writes, period) -> None:
    stepped = _stepped(writes)
    assert stepped._unknown_keys == {KEY: CROSSING}
    assert value_at(stepped, 0, "a", CROSSING) == writes(CROSSING)
    assert value_at(stepped, 0, "a", CROSSING + 1) is _UNKNOWN_VALUE
    assert len(stepped._value_timelines[KEY]) < _ENTRY_LIMIT + 2 * (LAST - CROSSING) // period


@pytest.mark.parametrize(("writes", "period"), SHAPES)
def test_a_settle_turns_the_column_unknown_on_steppings_scan(writes, period) -> None:
    # The jit left scans near the crossing unrecorded.  A replay steps them again from a
    # checkpoint at or before the gap, with records of its own.
    stepped = _stepped(writes)
    for first in range(CROSSING - 10, CROSSING + 4):
        for last in range(first, first + 8):
            for anchor in (first - 1, first - 2, first - 5, 0):
                ours: RungFiringTimelines = RungFiringTimelines()
                for scan_id in range(1, first):
                    ours.append(0, scan_id, {"a": writes(scan_id)})
                replay = RungFiringTimelines(capped=False)
                for scan_id in range(anchor + 1, last + 1):
                    replay.append(0, scan_id, {"a": writes(scan_id)})
                ours.replace_range(replay, first, last)
                for scan_id in range(last + 1, LAST + 1):
                    ours.append(0, scan_id, {"a": writes(scan_id)})
                _assert_same(ours, stepped, LAST)


# Shapes the last review found wrong.  Each gives the writes up to the settle, the gap, the
# checkpoint the replay starts from, and the writes after the settle.
_Shape = tuple[list[Any], int, int, int, list[Any]]


def _wrong() -> _Shape:
    """A flip-flop window after a held value.  A settle once stored a value never written."""
    return [5] * 10 + [5 if k % 2 == 0 else 7 for k in range(11)] + [9] * 9, 11, 21, 10, []


def _held_pairs(base: int, count: int) -> list[Any]:
    return [base + k for k in range(count) for _ in (0, 1)]


def _limit_before_the_gap() -> _Shape:
    """The last entry lands on the scan before the gap, and the gap holds that value on."""
    head = [*_held_pairs(1000, 99), 5000]
    return [*head, *[5000] * 20, 6000, 6001], len(head) + 1, len(head) + 10, len(head) - 10, []


def _short_prefix(anchor_at_gap: bool) -> _Shape:
    """A merge leaves fewer ranges than scans.  Then the gap brings ninety-five new values."""
    head = [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 100, 101, 102, 103, 104]
    window = _held_pairs(2000, 95)
    first = len(head) + 1
    last = first + len(window) - 1
    return [*head, *window, 7, 7], first, last, first - 1 if anchor_at_gap else 0, []


def _ramp_across_the_gaps_end() -> _Shape:
    """A count runs across the end of the gap, and later values decide the limit."""
    return [*_held_pairs(1000, 20), *range(200)], 90, 139, 85, _held_pairs(3000, 90)


def _replay_reaches_it_first(goes_on: bool) -> _Shape:
    """The replay starts on a count's last two scans, which stepping merged into one range."""
    if goes_on:
        writes = [*range(200), *_held_pairs(1000, 99)]
        return writes, 350, len(writes), 198, _held_pairs(1099, 11)
    writes = [*range(200), *_held_pairs(1000, 110)]
    return writes, 350, len(writes), 198, []


@pytest.mark.parametrize(
    "shape",
    [
        _wrong,
        _limit_before_the_gap,
        lambda: _short_prefix(False),
        lambda: _short_prefix(True),
        _ramp_across_the_gaps_end,
        lambda: _replay_reaches_it_first(False),
        lambda: _replay_reaches_it_first(True),
    ],
    ids=["wrong", "P2", "P3", "P3 late anchor", "P5", "P6", "P6 goes on"],
)
def test_the_shapes_the_last_review_found_settle_as_stepping_does(
    shape: Callable[[], _Shape], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rung_firings, "_ENTRY_LIMIT", 100)
    writes, first, last, anchor, extra = shape()
    writes = [*writes, *extra]

    def put(timelines: RungFiringTimelines, scan_id: int) -> None:
        timelines.append(0, scan_id, {"a": writes[scan_id - 1]})

    stepped: RungFiringTimelines = RungFiringTimelines()
    ours: RungFiringTimelines = RungFiringTimelines()
    for scan_id in range(1, anchor + 1):
        put(ours, scan_id)
    replay = RungFiringTimelines(capped=False)
    count = len(writes)
    for scan_id in range(1, count + 1):
        put(stepped, scan_id)
        if scan_id > anchor and not first <= scan_id <= last:
            put(ours, scan_id)
        if anchor < scan_id <= last:
            put(replay, scan_id)
        if scan_id == count - len(extra):
            ours.replace_range(replay, first, last)
    for scan_id in range(count + 2):
        mine, theirs = value_at(ours, 0, "a", scan_id), value_at(stepped, 0, "a", scan_id)
        assert mine is theirs or mine == theirs, scan_id
    assert ours._unknown_keys == stepped._unknown_keys
    assert ours._counts == stepped._counts
    for before in range(1, count + 2, 7):
        assert ours.tag_transition_candidate_scans_before(
            ONE, "a", before
        ) == stepped.tag_transition_candidate_scans_before(ONE, "a", before), before


def test_a_back_cut_takes_the_changes_after_it() -> None:
    stepped = _stepped(_held)
    cut = stepped.snapshot(up_to=CROSSING - 5)
    assert cut._unknown_keys == {} and cut._counts == {KEY: _ENTRY_LIMIT - 2}


def test_a_column_begun_in_a_trimmed_gap_holds_what_stepping_holds() -> None:
    # Rung 0 writes a on scan 7 only, inside the gap.  After the trim each record begins the
    # column on its first write from the floor on, so neither depends on the gap.
    stepped: RungFiringTimelines = RungFiringTimelines(capped=False)
    ours: RungFiringTimelines = RungFiringTimelines(capped=False)
    for scan_id in range(1, 31):
        writes = {"a": scan_id} if scan_id in (7, 25) else {}
        stepped.append(0, scan_id, writes)
        if scan_id == 5:
            ours.note_gap(5, 10)
        if not 5 <= scan_id <= 10:
            ours.append(0, scan_id, writes)
    for record in (stepped, ours):
        record.trim_before(15)
    assert ours._gaps == []
    assert ours._value_timelines == stepped._value_timelines
    assert stepped._value_timelines[KEY][0].start_scan_id == 25


# Each seed writes random scans and leaves gaps as the jit does.  It settles the gaps in any
# order.
POOL = (0, 1, 2, 7)


def _random_scans(rng: random.Random, count: int) -> list[dict[int, dict[str, Any]]]:
    kind = rng.choice(("pool", "many", "ramp"))
    scans = []
    for scan_id in range(1, count + 1):
        scan = {}
        for rung_index in (0, 1, 2):
            if rng.random() < 0.6:
                writes: dict[str, Any] = {}
                if rng.random() < 0.7:
                    writes["a"] = (
                        rng.randrange(150)
                        if kind == "many"
                        else scan_id // rng.choice((1, 1, 3))
                        if kind == "ramp"
                        else rng.choice(POOL)
                    )
                if rng.random() < 0.7:
                    writes["b"] = rng.choice((True, False))
                scan[rung_index] = writes
        scans.append(scan)
    return scans


def _gap_fuzz(seed: int) -> tuple[RungFiringTimelines, RungFiringTimelines, int]:
    """Ours with its gaps settled, stepping, and the last scan."""
    rng = random.Random(seed)
    count = rng.randrange(20, 400)
    scans = _random_scans(rng, count)
    gaps: list[tuple[int, int]] = []
    for _ in range(rng.randrange(1, 4)):
        first = rng.randrange(1, count + 1)
        last = min(count, first + rng.randrange(0, 60))
        if all(last < start - 1 or first > end + 1 for start, end in gaps):
            gaps.append((first, last))
    stepped: RungFiringTimelines = RungFiringTimelines()
    ours: RungFiringTimelines = RungFiringTimelines()
    for scan_id, scan in enumerate(scans, start=1):
        for first, last in gaps:
            if scan_id == first:
                ours.note_gap(first, last)
        for rung_index, writes in scan.items():
            varied = _varied(rung_index, scan_id, writes)
            stepped.append(rung_index, scan_id, writes, varied)
            if not any(start <= scan_id <= end for start, end in gaps):
                ours.append(rung_index, scan_id, writes, varied)
    rng.shuffle(gaps)
    for first, last in gaps:
        anchor = rng.randrange(0, first)
        replay = RungFiringTimelines(capped=False)
        for scan_id in range(anchor + 1, last + 1):
            for rung_index, writes in scans[scan_id - 1].items():
                replay.append(rung_index, scan_id, writes, _varied(rung_index, scan_id, writes))
        ours.replace_range(replay, first, last)
    return ours, stepped, count


def _varied(rung_index: int, scan_id: int, writes: dict[str, Any]) -> set[str]:
    """Return the tags that the rung wrote more than one value to on this scan."""
    return set(writes) if (7 * scan_id + rung_index) % 5 == 0 else set()


def _assert_alike(seed: int) -> None:
    ours, stepped, count = _gap_fuzz(seed)
    for rung_index in (0, 1, 2):
        one = frozenset((rung_index,))
        for tag in ("a", "b"):
            for scan_id in range(count + 2):
                mine, theirs = (
                    value_at(ours, rung_index, tag, scan_id),
                    value_at(stepped, rung_index, tag, scan_id),
                )
                where = (rung_index, tag, scan_id)
                assert mine is theirs or (
                    _UNKNOWN_VALUE not in (mine, theirs) and mine == theirs
                ), where
            for before in (count // 3, count // 2, count + 1):
                assert ours.tag_transition_candidate_scans_before(
                    one, tag, before
                ) == stepped.tag_transition_candidate_scans_before(one, tag, before)
    assert ours._fired_ranges == stepped._fired_ranges
    assert ours._varied_ranges == stepped._varied_ranges
    assert ours._unknown_keys == stepped._unknown_keys
    assert ours._counts == stepped._counts


@pytest.mark.parametrize("seed", range(400))
def test_gaps_settled_in_any_order_leave_the_records_stepping_leaves(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rung_firings, "_ENTRY_LIMIT", 40)
    _assert_alike(seed)


def _review_scans(rng: random.Random, count: int) -> list[tuple[str, Any]]:
    """Held values, counts, flip-flops, slow flashers, noise and scans with no write.

    Each event is a write ("w"), a firing with no write ("m"), or no firing ("n").
    """
    events: list[tuple[str, Any]] = []
    pool = rng.choice([3, 10, 40, 300])
    while len(events) < count:
        kind = rng.choice("cccaalltrrnmup")
        length = rng.randint(1, 30)
        if kind == "c":
            part = [("w", rng.randrange(pool))] * length
        elif kind == "a":
            value, step = rng.randrange(pool), rng.choice([1, -1, 2, 3])
            part = [("w", value + step * k) for k in range(length)]
        elif kind == "l":
            on, off = rng.randrange(pool), rng.randrange(pool)
            part = [("w", on if k % 2 == 0 else off) for k in range(length)]
        elif kind == "r":
            part = [("w", rng.randrange(pool)) for _ in range(length)]
        elif kind == "t":
            part = [("w", rng.randrange(pool)), ("m", None)] * (length // 2 + 1)
        elif kind == "p":
            period, base = rng.randint(2, 5), rng.randrange(pool)
            part = [
                ("w", base if k < period // 2 + 1 else base + 100)
                for _ in range(rng.randint(3, 40))
                for k in range(period)
            ]
        elif kind in "nm":
            part = [(kind, None)] * min(length, 4)
        else:
            part = [("w", _UNKNOWN_VALUE)] * min(length, 2) if rng.random() < 0.3 else []
        events.extend(part)
    events = events[:count]
    events[0] = ("w", 0)
    return events


def _review_put(records: RungFiringTimelines, scan_id: int, event: tuple[str, Any]) -> None:
    kind, value = event
    if kind != "n":
        records.append(0, scan_id, {} if kind == "m" else {"a": value})


def _review_trial(seed: int, mode: str, trims: str, spares: tuple[int, int]) -> tuple[Any, ...]:
    """Return ours with its gaps settled, stepping, the last scan and the trim's floor.

    *spares* counts the random draws to throw away before the trim is picked and before the
    gaps are settled. With them, a seed draws the trial that found its fault.
    """
    rng = random.Random(seed)
    count = rng.randint(80, 900)
    events = _review_scans(rng, count)
    gaps: list[tuple[int, int]] = []
    if mode == "tail":
        first = rng.randint(count // 4, count // 2)
        gaps.append((first, min(count, first + rng.randint(20, count // 2))))
    else:
        for _ in range(rng.randrange(1, 4)):
            first = rng.randint(2, count)
            last = min(count, first + rng.randrange(0, 80))
            if all(last < start - 1 or first > end + 1 for start, end in gaps):
                gaps.append((first, last))
    for _ in range(spares[0]):
        rng.random()
    if trims == "r":
        trim_at = rng.choice([None, rng.randint(10, count)])
    else:
        trim_at = rng.randint(10, count) if trims == "1" else None
    floor = trim_at // 2 if trim_at is not None else 0
    gaps = [(max(first, floor + 1), last) for first, last in gaps if max(first, floor + 1) <= last]
    # A record with a history window has no limit.
    stepped: RungFiringTimelines = RungFiringTimelines(capped=trim_at is None)
    ours: RungFiringTimelines = RungFiringTimelines(capped=trim_at is None)
    for scan_id in range(1, count + 1):
        _review_put(stepped, scan_id, events[scan_id - 1])
        if scan_id == trim_at:
            stepped.trim_before(floor)
    scan_id, trimmed = 1, trim_at is None
    while scan_id <= count:
        if any(first <= scan_id <= last for first, last in gaps):
            for first, last in gaps:
                if scan_id == first:
                    ours.note_gap(first, last)
            scan_id += 1
            continue
        _review_put(ours, scan_id, events[scan_id - 1])
        if trim_at is not None and not trimmed and scan_id >= trim_at:
            ours.trim_before(floor)
            trimmed = True
        scan_id += 1
    if not trimmed:
        ours.trim_before(floor)  # The run ended in a gap, and the trim comes after it.
    for _ in range(spares[1]):
        rng.random()
    order = list(gaps)
    rng.shuffle(order)
    for first, last in order:
        anchor = rng.randrange(floor, first)
        replay = RungFiringTimelines(capped=False)
        for scan_id in range(anchor + 1, last + 1):
            _review_put(replay, scan_id, events[scan_id - 1])
        ours.replace_range(replay, first, last)
    return ours, stepped, count, floor


@pytest.mark.parametrize(
    ("seed", "limit", "mode", "trims", "spares"),
    [
        pytest.param(44, 1000, "tail", "1", (0, 0), id="44 the trim's floor meets the gap"),
        pytest.param(231, 1000, "tail", "1", (0, 0), id="231 the trim's floor meets the gap"),
        pytest.param(952, 40, "random", "1", (0, 0), id="952 the trim's floor meets the gap"),
        pytest.param(45, 40, "random", "1", (0, 166), id="45 a settle reads the trim's count"),
        pytest.param(202, 40, "random", "r", (1, 0), id="202 a settle reads the trim's count"),
    ],
)
def test_a_trimmed_column_settles_as_stepping_left_it(
    seed: int,
    limit: int,
    mode: str,
    trims: str,
    spares: tuple[int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A settle once joined the cut range at the trim's floor to the scans of the gap.
    monkeypatch.setattr(rung_firings, "_ENTRY_LIMIT", limit)
    ours, stepped, count, floor = _review_trial(seed, mode, trims, spares)
    if floor:
        for key, ranges in stepped._value_timelines.items():
            assert ours._value_timelines.get(key, []) == ranges, key
    for scan_id in range(floor + 1, count + 2):
        mine, theirs = value_at(ours, 0, "a", scan_id), value_at(stepped, 0, "a", scan_id)
        assert mine is theirs or (_UNKNOWN_VALUE not in (mine, theirs) and mine == theirs), scan_id
    assert ours._unknown_keys == stepped._unknown_keys
    assert ours._counts == stepped._counts
    for before in sorted({count + 1, count // 2, count // 3, count - 5}):
        if before > floor + 1:
            assert ours.tag_transition_candidate_scans_before(
                ONE, "a", before
            ) == stepped.tag_transition_candidate_scans_before(ONE, "a", before), before


def test_settles_in_a_row_leave_the_records_stepping_leaves() -> None:
    # A flip-flop with a gap of seven scans before each stepped scan.  A scan after a gap
    # counts no change, so the column stays known until the gaps settle, as stepping's does.
    count, gaps = 9000, [(first, first + 6) for first in range(2, 8995, 8)]
    ours: RungFiringTimelines = RungFiringTimelines()
    stepped: RungFiringTimelines = RungFiringTimelines()
    for scan_id in range(1, count + 1):
        stepped.append(0, scan_id, {"a": scan_id % 2 == 0})
        if gaps[0][0] <= scan_id <= gaps[-1][1] and (scan_id - 2) % 8 == 0:
            ours.note_gap(scan_id, scan_id + 6)
        if (scan_id - 2) % 8 == 7 or scan_id == 1:
            ours.append(0, scan_id, {"a": scan_id % 2 == 0})
    assert not ours._unknown_keys
    for first, last in gaps:
        anchor = (first - 1) // 100 * 100
        replay = RungFiringTimelines(capped=False)
        for scan_id in range(anchor + 1, last + 1):
            replay.append(0, scan_id, {"a": scan_id % 2 == 0})
        ours.replace_range(replay, first, last)
    assert ours._unknown_keys == stepped._unknown_keys == {}
    assert ours._counts == stepped._counts
    assert ours._value_timelines == stepped._value_timelines


Phase = Int("EntryPhase")
Light = Bool("EntryLight")
Count = Int("EntryCount")
Shown = Int("EntryShown")


def _flasher_program() -> Program:
    with Program(strict=False) as program:
        with rung():
            math((Phase + 1) % 6, Phase)
        with rung(Phase < 3):
            out(Light)
    return program


def _held_count_program() -> Program:
    with Program(strict=False) as program:
        with rung():
            math((Phase + 1) % 3, Phase)
        with rung(Phase == 0):
            math(Count + 1, Count)
        with rung():
            copy(Count, Shown)
    return program


@pytest.mark.parametrize("build", [_flasher_program, _held_count_program])
def test_a_long_run_turns_a_column_unknown_on_steppings_scan(build) -> None:
    plc = PLC(build(), dt=0.01)
    twin = PLC(build(), dt=0.01)
    plc.run_for(40)
    while twin.current_state.scan_id < plc.current_state.scan_id:
        twin.step()
    plc._settle_compiled_ranges(None, None, at_any_cost=True)
    ours, stepped = plc._rung_firing_timelines, twin._rung_firing_timelines
    assert stepped._unknown_keys
    assert ours._unknown_keys == stepped._unknown_keys
    assert rung_firings.MAX_RECORD_RUNS > ours.run_count()
    assert ours._value_timelines == stepped._value_timelines
    assert ours._fired_ranges == stepped._fired_ranges


Enable = Bool("EntryEnable")
Lamp = Bool("EntryLamp")


def test_runs_with_gaps_settle_to_the_records_stepping_keeps() -> None:
    # The first run keeps Enable off, so Shown holds 0 across the gap after it.  Stepping
    # keeps that as one range.  The later runs count, and each reaches past the limit.
    with Program(strict=False) as program:
        with rung():
            math((Phase + 1) % 3, Phase)
        with rung(Phase == 0, Enable):
            math(Count + 1, Count)
        with rung():
            copy(Count, Shown)
        with rung(Shown > 5):
            out(Lamp)
    plc = PLC(program, dt=0.01)
    twin = PLC(program, dt=0.01)
    for run in range(5):
        plc.patch({Enable.name: run != 0})
        twin.patch({Enable.name: run != 0})
        plc.run_for(30)
        while twin.current_state.scan_id < plc.current_state.scan_id:
            twin.step()
    plc._settle_compiled_ranges(None, None, at_any_cost=True)
    last = plc.current_state.scan_id
    for name in ("_rung_firing_timelines", "_committed_tag_timelines"):
        ours, stepped = getattr(plc, name), getattr(twin, name)
        assert ours._unknown_keys == stepped._unknown_keys, name
        for rung_id, tag in ours._value_timelines.keys() | stepped._value_timelines.keys():
            for scan_id in range(1, last + 1):
                mine, theirs = (
                    value_at(ours, rung_id, tag, scan_id),
                    value_at(stepped, rung_id, tag, scan_id),
                )
                where = (name, rung_id, tag, scan_id)
                assert mine is theirs or (
                    _UNKNOWN_VALUE not in (mine, theirs) and mine == theirs
                ), where


def _sequencer() -> Program:
    with Program(strict=False) as program:
        with rung():
            math((Phase + 1) % 4, Phase)
    return program


@pytest.mark.parametrize(("history", "scans"), [(300, 5001), (2000, 8001)])
def test_a_column_with_a_window_stays_known_to_the_oldest_kept_scan(
    history: int, scans: int
) -> None:
    plc = PLC(_sequencer(), dt=0.01, history=history)
    for _ in range(scans):
        plc.step()
    assert not plc._rung_firing_timelines._unknown_keys
    oldest = plc.history.oldest_scan_id
    for scan_id in (oldest, oldest + 1):
        assert {rung: dict(tags) for rung, tags in plc.rung_firings(scan_id).items()} == {
            0: {Phase.name: scan_id % 4}
        }


def test_a_long_run_with_a_window_settles_to_steppings_records() -> None:
    # The trims take gaps the run never settled.  The kept scans still settle to stepping's.
    plc = PLC(_sequencer(), dt=0.01, history=2000)
    plc.run_for(100)
    twin = PLC(_sequencer(), dt=0.01, history=2000)
    while twin.current_state.scan_id < plc.current_state.scan_id:
        twin.step()
    plc._settle_compiled_ranges(None, None, at_any_cost=True)
    for name in ("_rung_firing_timelines", "_committed_tag_timelines"):
        ours, stepped = getattr(plc, name), getattr(twin, name)
        assert ours._unknown_keys == stepped._unknown_keys == {}
        assert ours._value_timelines == stepped._value_timelines, name


def _toggle() -> Program:
    with Program(strict=False) as program:
        with rung():
            math((Phase + 1) % 2, Phase)
    return program


def test_a_run_notes_its_unrecorded_scans_before_it_trims_history() -> None:
    plc = PLC(_toggle(), dt=0.01, history=2000)
    plc.run_for(50)
    oldest = plc.history.oldest_scan_id
    assert oldest > 1
    assert plc._unrecorded_scans and plc._unrecorded_scans[0][0] >= oldest
    assert plc._rung_firing_timelines._gaps == plc._unrecorded_scans


def test_a_trim_during_a_run_leaves_the_oldest_kept_scan_answering() -> None:
    plc = PLC(_toggle(), dt=0.01, history=2000)
    plc.run_for(50)
    twin = PLC(_toggle(), dt=0.01, history=2000)
    while twin.current_state.scan_id < plc.current_state.scan_id:
        twin.step()
    oldest = plc.history.oldest_scan_id
    assert oldest == twin.history.oldest_scan_id
    for scan_id in (oldest, oldest + 1, oldest + 2):
        assert plc.rung_firings(scan_id) == twin.rung_firings(scan_id), scan_id


@pytest.mark.parametrize(("history", "scans"), [(300, 4000), (2000, 12345)])
def test_a_long_run_trims_history_to_steppings_floor(history: int, scans: int) -> None:
    plc = PLC(_sequencer(), dt=0.01, history=history)
    plc.step()
    plc.run_for(scans * 0.01)
    twin = PLC(_sequencer(), dt=0.01, history=history)
    while twin.current_state.scan_id < plc.current_state.scan_id:
        twin.step()
    assert plc.history.oldest_scan_id == twin.history.oldest_scan_id


def _forty_counts() -> Program:
    with Program(strict=False) as program:
        for k in range(40):
            with rung():
                math(Int(f"Count{k}") + 1, Int(f"Count{k}"))
    return program


def _padded(tags: int) -> SystemState:
    """Return a state with *tags* extra tags that no rung uses, to make each checkpoint bigger."""
    return SystemState().with_tags({f"Pad{k}": 0 for k in range(tags)})


@pytest.mark.parametrize(
    ("pad", "history", "oldest"), [(0, 3000, 7000), (1000, 3000, 7200), (1000, 6000, 4200)]
)
def test_a_long_run_over_the_memory_budget_trims_to_steppings_floor(
    pad: int, history: int, oldest: int
) -> None:
    # 1,000 more tags make the window's checkpoints pass 1 MB, so the floor moves one interval.
    plc = PLC(
        _forty_counts(),
        dt=0.01,
        history=history,
        history_budget=1_048_576,
        initial_state=_padded(pad),
    )
    plc.run_for(100)
    twin = PLC(
        _forty_counts(),
        dt=0.01,
        history=history,
        history_budget=1_048_576,
        initial_state=_padded(pad),
    )
    while twin.current_state.scan_id < plc.current_state.scan_id:
        twin.step()
    assert plc.history.oldest_scan_id == twin.history.oldest_scan_id == oldest
    assert len(plc.rung_firings(oldest)) == len(twin.rung_firings(oldest)) == 40


def test_a_settles_replay_over_the_memory_budget_keeps_every_scan_it_steps() -> None:
    # A settle hands its replay's records to the runner.  So the replay trims nothing.  Its own
    # budget would remove the oldest interval that the runner kept.
    plc = PLC(
        _forty_counts(),
        dt=0.01,
        history=3000,
        history_budget=1_048_576,
        initial_state=_padded(1000),
    )
    for _ in range(10_000):
        plc.step()
    oldest = plc.history.oldest_scan_id
    replay = plc._stepped_again(oldest, 10_000)
    anchor = plc._nearest_checkpoint_at_or_before(oldest - 1)
    assert anchor is not None and replay.history.oldest_scan_id == anchor < oldest
    assert len(replay.rung_firings(oldest)) == 40


def test_a_replay_handed_to_the_user_trims_as_its_runner_does() -> None:
    plc = PLC(_noise(), dt=0.01, history=400)
    for _ in range(1000):
        plc.step()
    fork = plc.replay_to(900)
    for _ in range(8000):
        fork.step()
    assert fork.history.oldest_scan_id >= 8900 - 400 - 200


Noise = Int("EntryNoise")


def _noise() -> Program:
    with Program(strict=False) as program:
        with rung():
            math((Noise * 31 + 7) % 1009, Noise)
    return program


def test_the_records_do_not_count_toward_the_memory_budget() -> None:
    # A value that changes every scan keeps a range a scan.  A compiled run records those
    # ranges only when a question asks.  So the budget leaves them out, and history= sets the floor.
    plc = PLC(_noise(), dt=0.01, history=8000, cache=100, history_budget=1_048_576)
    for _ in range(10_000):
        plc.step()
    assert plc.history.oldest_scan_id == 10_000 - 8000
