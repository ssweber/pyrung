"""Columnar, range-compressed rung firing evidence.

Three independent facts are retained:

* ``rung -> fired scan ranges``
* ``(rung, tag) -> final attempted value ranges``
* ``(rung, tag) -> scans with more than one attempted value``

The last fact is sparse: false is implicit.  This module does not keep the exact
instruction order, the reads or the individual writes, on purpose.  A consumer that
needs that evidence replays only the kernel scans it selected.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Generic, TypeVar

from pyrsistent import PMap, pmap

from pyrung.core.state import value_changed

K = TypeVar("K")

# The most scans that one question may step again to get records for scans that have none.
# Past this the question raises an error, so the caller does not wait for a long replay that
# nobody asked for.
SETTLE_SCAN_LIMIT = 250_000

# Record runs a runner holds. Past this, a stepped run without history= leaves its scans
# unrecorded. A question that reaches those scans settles them. A rung that fires every
# other scan costs one run each time, about 140 bytes.
MAX_RECORD_RUNS = 1_000_000


class UnrecordedScansError(ValueError):
    """Raised when a question reaches more scans without records than it may step again."""

    def __init__(self, first: int, last: int, scans: int) -> None:
        super().__init__(
            f"scans {first}..{last} include some that have no records yet. A compiled run "
            "records none. A stepped run without history= stops recording once its records "
            f"are full. Getting their records means stepping {scans} scans again from the nearest "
            f"checkpoint. A question may step at most {SETTLE_SCAN_LIMIT} scans. "
            "A question keeps the records of the scans it steps. So ask first about a scan nearer "
            "the start of that range for cause, or nearer its end for effect. Then ask again. "
            "A run with jit=False and history= records every scan in its history= window."
        )
        self.first = first
        self.last = last
        self.scans = scans


# A column records at most this many changes.  After that it records later values as Unknown.
_ENTRY_LIMIT = 1_000
_UNKNOWN_VALUE = object()
_MISSING_WRITE = object()
_ABSENT = object()  # the column holds nothing on the scan
_HIDDEN = object()  # the scan ran with no records, so the record cannot see its value


@dataclass(frozen=True, slots=True)
class ScanRange:
    start_scan_id: int
    end_scan_id: int


@dataclass(frozen=True, slots=True)
class Constant:
    value: Any


@dataclass(frozen=True, slots=True)
class Alternating:
    value_on_even: Any
    value_on_odd: Any


@dataclass(frozen=True, slots=True)
class Arithmetic:
    base: int
    delta: int


@dataclass(frozen=True, slots=True)
class Unknown:
    pass


ValuePayload = Constant | Alternating | Arithmetic | Unknown


@dataclass(frozen=True, slots=True)
class ValueRange:
    start_scan_id: int
    end_scan_id: int
    payload: ValuePayload


class RungFiringTimelines(Generic[K]):
    """Append-only columnar firing index, generic over rung identity.

    A column turns Unknown on the scan of its 1,000th change (``_ENTRY_LIMIT``).  A scan
    changes its column unless it holds the value of the scan before it, or flips or counts
    the way the scan before it did.  Whether a scan changes its column depends only on that
    scan and the three before it.  So every way of recording the scans counts the same
    changes, in any order.  Until the column turns Unknown, it holds at most two ranges per
    change.  After that it still keeps one range for each run of scans that wrote and one
    for each run that did not.  A rung's fired ranges have no limit.  So without a history
    window, a rung that fires every few scans gains a range with each firing.  A runner
    without a window stops adding to its records once they hold ``MAX_RECORD_RUNS`` runs.
    A question then steps the later scans again.

    A record trimmed to a history window has no limit, because the window bounds its memory.
    After a trim, each column holds the kept scans from its first write on.  So what a record
    holds never depends on scans that a trim removed, which a long run may never have
    recorded.
    """

    __slots__ = (
        "_fired_ranges",
        "_value_timelines",
        "_varied_ranges",
        "_tags_by_rung",
        "_writers_by_tag",
        "_limit",
        "_counts",
        "_unknown_keys",
        "_gaps",
    )

    # A test sets this to check a record after each change.  Each method that changes one
    # calls it last.
    _check: ClassVar[Callable[[RungFiringTimelines[Any]], None] | None] = None

    def __init__(self, *, capped: bool = True) -> None:
        self._fired_ranges: dict[K, list[ScanRange]] = {}
        self._value_timelines: dict[tuple[K, str], list[ValueRange]] = {}
        self._varied_ranges: dict[tuple[K, str], list[ScanRange]] = {}
        self._tags_by_rung: dict[K, set[str]] = {}
        self._writers_by_tag: dict[str, set[K]] = {}
        self._limit: int | None = _ENTRY_LIMIT if capped else None
        # The changes each column has had, until it turns Unknown.
        self._counts: dict[tuple[K, str], int] = {}
        # Each column that turned Unknown, and the scan of the change that reached the limit.
        self._unknown_keys: dict[tuple[K, str], int] = {}
        # The scans that ran with no records, in order, until a settle fills them in.
        self._gaps: list[tuple[int, int]] = []

    def append(
        self,
        rung_index: K,
        scan_id: int,
        writes: Mapping[str, Any],
        varied: frozenset[str] | set[str] = frozenset(),
    ) -> None:
        """Record one firing and its final attempted values."""
        _append_scan_range(self._fired_ranges.setdefault(rung_index, []), scan_id)
        tags = self._tags_by_rung.setdefault(rung_index, set())
        for tag_name in tags:
            if tag_name not in writes:
                key = (rung_index, tag_name)
                self._push(key, self._value_timelines[key], scan_id, _MISSING_WRITE)
        for tag_name, value in writes.items():
            key = (rung_index, tag_name)
            if tag_name not in tags:
                tags.add(tag_name)
            self._writers_by_tag.setdefault(tag_name, set()).add(rung_index)
            self._push(key, self._value_timelines.setdefault(key, []), scan_id, value)
            if tag_name in varied:
                _append_scan_range(self._varied_ranges.setdefault(key, []), scan_id)
        self._done()

    def note_gap(self, first: int, last: int) -> None:
        """Record that scans *first*..*last* ran and left no records.  A settle fills them in."""
        gaps = self._gaps
        if gaps and gaps[-1][1] == first - 1:
            gaps[-1] = (gaps[-1][0], last)
        else:
            gaps.append((first, last))
        self._done()

    def _done(self) -> None:
        if RungFiringTimelines._check is not None:
            RungFiringTimelines._check(self)

    def _push(self, key: tuple[K, str], timeline: list[Any], scan_id: int, value: Any) -> None:
        """Append one scan's value to a column.  The column turns Unknown on its last change."""
        unknown = self._unknown_keys
        if key in unknown:
            _append_value(timeline, scan_id, value if value is _MISSING_WRITE else _UNKNOWN_VALUE)
            return
        # A scan that only lengthens a range goes on as the scans before it did.
        if not _append_value(timeline, scan_id, value) or self._limit is None:
            return
        if _continues(value, *(self._seen(key, timeline, scan_id - k) for k in (1, 2, 3))):
            return
        count = self._counts.get(key, 0) + 1
        if count >= self._limit:
            unknown[key] = scan_id
            self._counts.pop(key, None)
        else:
            self._counts[key] = count

    def _hold(self, key: tuple[K, str], count: int) -> None:
        if count:
            self._counts[key] = count
        else:
            self._counts.pop(key, None)

    def _seen(
        self,
        key: tuple[K, str],
        ranges: Sequence[Any],
        scan_id: int,
        gaps: list[tuple[int, int]] | None = None,
    ) -> Any:
        """Return the column's value on *scan_id*, from *ranges* or else from the record."""
        range_ = _find_range(ranges, scan_id)
        if range_ is not None:
            return _value_at(range_, scan_id)
        gaps = self._gaps if gaps is None else gaps
        index = bisect_right(gaps, scan_id, key=_first_of)
        if index and gaps[index - 1][1] >= scan_id:
            return _HIDDEN
        # Before its first range the column may have begun in a gap.  Then the record lacks
        # the firings with no write.
        first = not ranges or scan_id < ranges[0].start_scan_id
        return _HIDDEN if index and first else _ABSENT

    def _changes(
        self,
        key: tuple[K, str],
        ranges: Sequence[Any],
        first: int,
        last: int | None,
        gaps: list[tuple[int, int]] | None = None,
    ) -> list[int]:
        """Return the scans in *first*..*last* that change the column, in order."""
        found: list[int] = []
        for range_ in _within(ranges, first, last):
            # Only a range's first three scans can change the column.
            low = max(first, range_.start_scan_id)
            high = min(
                range_.start_scan_id + 2, range_.end_scan_id, _NO_LIMIT if last is None else last
            )
            for scan_id in range(low, high + 1):
                value = _value_at(range_, scan_id)
                lookback = (self._seen(key, ranges, scan_id - k, gaps) for k in (1, 2, 3))
                if not _continues(value, *lookback):
                    found.append(scan_id)
        return found

    def run_count(self) -> int:
        """Return the number of ranges held.  That number is what these timelines cost."""
        return sum(map(len, self._fired_ranges.values())) + sum(
            map(len, self._value_timelines.values())
        )

    def replace_range(self, settled: RungFiringTimelines[K], first: int, last: int) -> None:
        """Replace scans *first*..*last* with those from *settled*, an index made later.

        Each column then turns Unknown on the scan where stepping would have turned it.  If
        the column had already turned Unknown on an earlier scan, it keeps that scan.
        """
        _replace_ranges(self._fired_ranges, settled._fired_ranges, _trim_scan_ranges, first, last)
        _replace_ranges(self._varied_ranges, settled._varied_ranges, _trim_scan_ranges, first, last)
        gaps = [
            piece
            for low, high in self._gaps
            for piece in ((low, min(high, first - 1)), (max(low, last + 1), high))
            if piece[0] <= piece[1]
        ]
        for key in settled._value_timelines.keys() | self._value_timelines.keys():
            middle = _trim_value_ranges(settled._value_timelines.get(key, []), first, last)
            mine = self._value_timelines.get(key, [])
            prefix = _trim_value_ranges(mine, None, first - 1)
            later = _trim_value_ranges(mine, last + 1, None)
            touched = next(_within(mine, first, last), None) is not None
            fired = self._fired_ranges.get(key[0], [])
            begun = bool(prefix)
            if (
                not middle
                and not touched
                and not (begun and next(_within(fired, first, last), None))
            ):
                # Nothing to add, but a count may still look back into the window.  The three
                # scans after the window do, and so does a column that starts after it.
                after = next(_within(mine, last + 1, last + 3), None) is not None
                if after or mine and mine[0].start_scan_id > last:
                    self._recount(key, mine, mine, first, gaps)
                continue
            # The replay may have begun the column before the window, or before the floor.
            column_from = first - 1 if begun else _first_write([*middle, *later], first)
            if column_from is None:
                self._value_timelines.pop(key, None)
                for table in (self._unknown_keys, self._counts):
                    table.pop(key, None)
                continue
            if not begun:
                middle = _trim_value_ranges(middle, column_from, None)
            # Readers that rank candidate scans see where each range starts.  So the ranges
            # at each join go in again as stepping appends them.
            timeline = _as_of(prefix, mine, first - 1)
            missing = _missing_writes(
                fired,
                max(first, column_from + 1),
                middle[0].start_scan_id - 1 if middle else last,
            )
            self._rejoined(timeline, [*missing, *middle], len(missing))
            missing = _missing_writes(
                fired,
                max(last + 1, column_from + 1),
                later[0].start_scan_id - 1 if later else None,
            )
            self._rejoined(timeline, [*missing, *later], len(missing))
            self._recount(key, mine, timeline, first, gaps)
            self._value_timelines[key] = timeline
        self._gaps = gaps
        self._rebuild_indexes()
        self._done()

    def _recount(
        self,
        key: tuple[K, str],
        old: list[Any],
        timeline: list[Any],
        first: int,
        gaps: list[tuple[int, int]],
    ) -> None:
        """Count the changes that a settle added from *first* on, and turn Unknown at the limit.

        The column turns Unknown on the scan where stepping would have turned it.  *old* is
        the column before the settle.  *gaps* are the gaps after it.  The count is the same
        up to *first*.  A scan in a gap counts no change, and neither does a scan whose change
        depends on one.  So a settle only adds changes, and the column turns Unknown no later
        than it did before.
        """
        if self._limit is None:
            return
        gone = self._unknown_keys.get(key)
        start = first  # A column Unknown before the window reads Unknown in it too.
        if gone is None or gone >= first:
            held = self._limit if gone is not None else self._counts.get(key, 0)
            before = held - len(self._changes(key, old, first, gone))
            changes = self._changes(key, timeline, first, None, gaps)
            if before + len(changes) < self._limit:
                self._unknown_keys.pop(key, None)
                self._hold(key, before + len(changes))
                return
            found = changes[self._limit - before - 1]
            self._unknown_keys[key] = found
            self._counts.pop(key, None)
            start = found + 1
        rest = [_as_unknown(element) for element in _trim_value_ranges(timeline, start, None)]
        timeline[:] = _as_of(_trim_value_ranges(timeline, None, start - 1), timeline, start - 1)
        # Two ranges that held different values can both read Unknown now, so each goes in.
        self._rejoined(timeline, rest, len(rest))

    def _rejoined(self, timeline: list[Any], ranges: list[Any], appended_from: int = 0) -> None:
        """Join the settled ranges to the ranges on either side of the gap.

        The column then has the same ranges it would have had if those scans had been stepped.
        Appending a scan reads the last two ranges at most.  The ranges from *appended_from* on
        came from appending, and the first of them may be cut short.  So once three of them
        are in, and the last two ranges of the timeline match the two before the next one,
        the rest go on unchanged.  Nothing is counted.
        """
        for index, item in enumerate(ranges):
            if (
                index >= appended_from + 3
                and len(timeline) >= 2
                and _same_range(timeline[-1], ranges[index - 1])
                and _same_range(timeline[-2], ranges[index - 2])
            ):
                timeline.extend(ranges[index:])
                return
            _append_range(timeline, item)

    def fired_throughout(self, first_scan_id: int, last_scan_id: int) -> set[K]:
        """Return the rungs that fired on every scan of the range."""
        fired: set[K] = set()
        for rung_index, ranges in self._fired_ranges.items():
            range_ = _find_scan_range(ranges, first_scan_id)
            if range_ is not None and range_.end_scan_id >= last_scan_id:
                fired.add(rung_index)
        return fired

    def at(self, scan_id: int) -> PMap:
        """Reconstruct ``rung -> {tag: final_attempt}`` for one scan."""
        out: dict[K, PMap] = {}
        for rung_index in self.fired_on(scan_id):
            writes = self.rung_writes_at(rung_index, scan_id)
            if writes is not None:
                out[rung_index] = writes
        return pmap(out)

    def fired_on(self, scan_id: int) -> set[K]:
        return {
            rung_index
            for rung_index, ranges in self._fired_ranges.items()
            if _find_scan_range(ranges, scan_id) is not None
        }

    def latest_firing_scan_at_or_before(
        self, rung_indices: frozenset[K], scan_id: int
    ) -> int | None:
        best: int | None = None
        for rung_index in rung_indices:
            candidate = _latest_scan(self._fired_ranges.get(rung_index, []), scan_id)
            if candidate is not None and (best is None or candidate > best):
                best = candidate
        return best

    def latest_value_transition_scan_at_or_before(
        self,
        rung_indices: frozenset[K],
        tag_name: str,
        value: Any,
        scan_id: int,
        *,
        missing_is_unknown: bool = True,
    ) -> int | None:
        best: int | None = None
        for rung_index in rung_indices:
            timeline = self._value_timelines.get((rung_index, tag_name), [])
            candidate = _latest_value_transition(timeline, value, scan_id)
            if candidate is None and missing_is_unknown and not timeline:
                candidate = _latest_range_start(self._fired_ranges.get(rung_index, []), scan_id)
            if candidate is not None and (best is None or candidate > best):
                best = candidate
        return best

    def ever_fired(self) -> set[K]:
        return {rung for rung, ranges in self._fired_ranges.items() if ranges}

    def rung_writes_at(self, rung_index: K, scan_id: int) -> PMap | None:
        if _find_scan_range(self._fired_ranges.get(rung_index, []), scan_id) is None:
            return None
        writes: dict[str, Any] = {}
        for tag_name in self._tags_by_rung.get(rung_index, ()):
            range_ = _find_value_range(
                self._value_timelines.get((rung_index, tag_name), []), scan_id
            )
            if range_ is not None:
                value = _value_at(range_, scan_id)
                if value is not _MISSING_WRITE:
                    writes[tag_name] = value
        return pmap(writes)

    def only_wrote(self, tag_name: str, value: Any, first: int, last: int) -> bool:
        """Return whether every rung write to a tag in *first*..*last* stored *value*.

        A value that the column gave up on counts as another value.
        """
        for rung in self._writers_by_tag.get(tag_name, ()):
            key = (rung, tag_name)
            if next(_within(self._varied_ranges.get(key, ()), first, last), None) is not None:
                return False
            for range_ in _within(self._value_timelines.get(key, ()), first, last):
                low, high = max(first, range_.start_scan_id), min(last, range_.end_scan_id)
                # Two scans in a row show every value of a range, or that it counts.
                seen = {_value_at(range_, scan) for scan in range(low, min(low + 1, high) + 1)}
                if any(v is not _MISSING_WRITE and value_changed(v, value) for v in seen):
                    return False
        return True

    def observed_writers_of(self, tag_name: str) -> frozenset[K]:
        return frozenset(self._writers_by_tag.get(tag_name, ()))

    def observed_writers_of_between(
        self, tag_name: str, first_scan: int, last_scan: int
    ) -> frozenset[K]:
        writers = self._writers_by_tag.get(tag_name, ())
        return frozenset(
            rung
            for rung in writers
            if _ranges_have_write(
                self._value_timelines.get((rung, tag_name), ()), first_scan, last_scan
            )
        )

    def last_tag_write_before(
        self, writer_indices: frozenset[K], tag_name: str, before_scan_id: int
    ) -> tuple[int, Any] | None:
        best: tuple[int, Any] | None = None
        for rung_index in writer_indices:
            result = _last_value_before(
                self._value_timelines.get((rung_index, tag_name), []), before_scan_id
            )
            if result is not None and (best is None or result[0] > best[0]):
                best = result
        return best

    def tag_transition_candidate_scans_before(
        self, writer_indices: frozenset[K], tag_name: str, before_scan_id: int
    ) -> tuple[int, ...]:
        candidates: set[int] = set()
        for rung_index in writer_indices:
            timeline = self._value_timelines.get((rung_index, tag_name), ())
            for range_ in _within(timeline, None, before_scan_id - 1):
                end = min(range_.end_scan_id, before_scan_id - 1)
                payload = range_.payload
                if isinstance(payload, Constant):
                    if payload.value is not _MISSING_WRITE:
                        candidates.add(range_.start_scan_id)
                elif isinstance(payload, Alternating):
                    candidate = _latest_write_in_range(range_, end)
                    if candidate is not None:
                        candidates.add(candidate)
                elif isinstance(payload, (Arithmetic, Unknown)):
                    candidates.add(end)
        return tuple(sorted(candidates, reverse=True))

    def reset(self) -> None:
        self._fired_ranges.clear()
        self._value_timelines.clear()
        self._varied_ranges.clear()
        self._tags_by_rung.clear()
        self._writers_by_tag.clear()
        self._counts.clear()
        self._unknown_keys.clear()
        self._gaps.clear()
        self._done()

    def trim_before(self, min_scan_id: int) -> None:
        assert self._limit is None, "a record with a limit keeps every scan"
        self._trim(min_scan_id=min_scan_id)

    def trim_after(self, max_scan_id: int) -> None:
        self._trim(max_scan_id=max_scan_id)

    def _trim(self, *, min_scan_id: int | None = None, max_scan_id: int | None = None) -> None:
        assert min_scan_id is None or max_scan_id is None, "trim one end at a time"
        for rung, ranges in list(self._fired_ranges.items()):
            kept = _trim_scan_ranges(ranges, min_scan_id, max_scan_id)
            if kept:
                self._fired_ranges[rung] = kept
            else:
                self._fired_ranges.pop(rung)
        for key, ranges in list(self._value_timelines.items()):
            if min_scan_id is not None:
                if ranges and min_scan_id <= ranges[0].start_scan_id:
                    continue  # A column starts on a write.
                # Both engines append the kept scans again from the first write.  A range cut
                # short would read as more scans than appending them makes.
                start = _first_write(ranges, min_scan_id)
                kept: list[Any] = []
                if start is not None:
                    self._rejoined(kept, _trim_value_ranges(ranges, start, None))
            else:
                assert max_scan_id is not None
                kept = _as_of(_trim_value_ranges(ranges, None, max_scan_id), ranges, max_scan_id)
                gone = self._unknown_keys.get(key)
                if self._limit is not None and (gone is None or gone > max_scan_id):
                    # Remove the changes after the cut.  The column reached the limit after the
                    # cut, if at all.
                    held = self._limit if gone is not None else self._counts.get(key, 0)
                    held -= len(self._changes(key, ranges, max_scan_id + 1, gone))
                    self._unknown_keys.pop(key, None)
                    self._hold(key, held)
            if kept:
                self._value_timelines[key] = kept
            else:
                self._value_timelines.pop(key)
        for key, ranges in list(self._varied_ranges.items()):
            kept = _trim_scan_ranges(ranges, min_scan_id, max_scan_id)
            if kept:
                self._varied_ranges[key] = kept
            else:
                self._varied_ranges.pop(key)
        low, high = min_scan_id or 0, _NO_LIMIT if max_scan_id is None else max_scan_id
        self._gaps = [
            (max(first, low), min(last, high))
            for first, last in self._gaps
            if first <= high and last >= low
        ]
        self._rebuild_indexes()
        self._done()

    def snapshot(self, *, up_to: int | None = None) -> RungFiringTimelines[K]:
        frozen: RungFiringTimelines[K] = RungFiringTimelines()
        frozen._fired_ranges = {rung: list(ranges) for rung, ranges in self._fired_ranges.items()}
        frozen._value_timelines = {k: list(ranges) for k, ranges in self._value_timelines.items()}
        frozen._varied_ranges = {k: list(ranges) for k, ranges in self._varied_ranges.items()}
        frozen._limit = self._limit
        frozen._counts = dict(self._counts)
        frozen._unknown_keys = dict(self._unknown_keys)
        frozen._gaps = list(self._gaps)
        if up_to is None:
            frozen._rebuild_indexes()
        else:
            frozen._trim(max_scan_id=up_to)
        frozen._done()
        return frozen

    def _rebuild_indexes(self) -> None:
        self._tags_by_rung = {}
        self._writers_by_tag = {}
        for rung, tag in self._value_timelines:
            self._tags_by_rung.setdefault(rung, set()).add(tag)
            ranges = self._value_timelines[(rung, tag)]
            if ranges and _ranges_have_write(
                ranges, ranges[0].start_scan_id, ranges[-1].end_scan_id
            ):
                self._writers_by_tag.setdefault(tag, set()).add(rung)


def _equal(left: Any, right: Any) -> bool:
    try:
        return bool(left == right)
    except Exception:
        return left is right


def _append_scan_range(ranges: list[ScanRange], scan_id: int) -> None:
    if ranges and ranges[-1].end_scan_id == scan_id - 1:
        last = ranges[-1]
        ranges[-1] = ScanRange(last.start_scan_id, scan_id)
    else:
        ranges.append(ScanRange(scan_id, scan_id))


def _coalesced(ranges: list[ScanRange]) -> list[ScanRange]:
    """Join ranges that touch, as appending their scans would have."""
    out: list[ScanRange] = []
    for range_ in ranges:
        if out and out[-1].end_scan_id == range_.start_scan_id - 1:
            out[-1] = ScanRange(out[-1].start_scan_id, range_.end_scan_id)
        else:
            out.append(range_)
    return out


def _append_value(timeline: list[ValueRange], scan_id: int, value: Any) -> int:
    """Append a scalar value.  Return the change in the number of ranges, from -1 to 1."""
    if timeline:
        last = timeline[-1]
        adjacent = last.end_scan_id == scan_id - 1
        if adjacent and _equal(_value_at(last, scan_id), value):
            timeline[-1] = ValueRange(last.start_scan_id, scan_id, last.payload)
            return 0
    if len(timeline) >= 2:
        first, second = timeline[-2:]
        if (
            first.start_scan_id == first.end_scan_id == scan_id - 2
            and second.start_scan_id == second.end_scan_id == scan_id - 1
        ):
            v0, v1 = _value_at(first, first.start_scan_id), _value_at(second, second.start_scan_id)
            if not _equal(v0, v1) and _equal(v0, value):
                timeline[-2:] = [ValueRange(scan_id - 2, scan_id, Alternating(v0, v1))]
                return -1
            if (
                _is_arithmetic_value(v0)
                and _is_arithmetic_value(v1)
                and _is_arithmetic_value(value)
            ):
                delta = v1 - v0
                if delta != 0 and value - v1 == delta:
                    timeline[-2:] = [ValueRange(scan_id - 2, scan_id, Arithmetic(v0, delta))]
                    return -1
    payload: ValuePayload = Unknown() if value is _UNKNOWN_VALUE else Constant(value)
    timeline.append(ValueRange(scan_id, scan_id, payload))
    return 1


def _is_arithmetic_value(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _value_at(range_: ValueRange, scan_id: int) -> Any:
    payload = range_.payload
    if isinstance(payload, Constant):
        return payload.value
    if isinstance(payload, Alternating):
        return (
            payload.value_on_even
            if (scan_id - range_.start_scan_id) % 2 == 0
            else payload.value_on_odd
        )
    if isinstance(payload, Arithmetic):
        return payload.base + payload.delta * (scan_id - range_.start_scan_id)
    return _UNKNOWN_VALUE


def _find_range(ranges: Sequence[Any], scan_id: int) -> Any:
    """Return the range that holds *scan_id*, or None."""
    lo, hi = 0, len(ranges)
    while lo < hi:
        mid = (lo + hi) // 2
        range_ = ranges[mid]
        if scan_id < range_.start_scan_id:
            hi = mid
        elif scan_id > range_.end_scan_id:
            lo = mid + 1
        else:
            return range_
    return None


def _find_scan_range(ranges: Sequence[ScanRange], scan_id: int) -> ScanRange | None:
    return _find_range(ranges, scan_id)


def _find_value_range(ranges: Sequence[ValueRange], scan_id: int) -> ValueRange | None:
    return _find_range(ranges, scan_id)


def _latest_scan(ranges: list[ScanRange], scan_id: int) -> int | None:
    for range_ in _backward_from(ranges, scan_id):
        return min(scan_id, range_.end_scan_id)
    return None


def _latest_range_start(ranges: list[ScanRange], scan_id: int) -> int | None:
    for range_ in _backward_from(ranges, scan_id):
        return range_.start_scan_id
    return None


def _latest_value_transition(timeline: list[ValueRange], value: Any, scan_id: int) -> int | None:
    for range_ in _backward_from(timeline, scan_id):
        end = min(scan_id, range_.end_scan_id)
        payload = range_.payload
        if isinstance(payload, Constant):
            if payload.value is not _MISSING_WRITE and _equal(payload.value, value):
                return range_.start_scan_id
        elif isinstance(payload, Alternating):
            for candidate in (end, end - 1):
                if candidate < range_.start_scan_id:
                    continue
                candidate_value = _value_at(range_, candidate)
                if candidate_value is _UNKNOWN_VALUE or (
                    candidate_value is not _MISSING_WRITE and _equal(candidate_value, value)
                ):
                    return candidate
        elif isinstance(payload, Arithmetic):
            try:
                offset = (value - payload.base) // payload.delta
            except (TypeError, ValueError, ZeroDivisionError):
                continue
            candidate = range_.start_scan_id + offset
            if range_.start_scan_id <= candidate <= end and _equal(
                _value_at(range_, candidate), value
            ):
                return candidate
        else:
            return range_.start_scan_id
    return None


def _last_value_before(timeline: list[ValueRange], before_scan_id: int) -> tuple[int, Any] | None:
    for range_ in _backward_from(timeline, before_scan_id - 1):
        if range_.start_scan_id < before_scan_id:
            scan_id = min(range_.end_scan_id, before_scan_id - 1)
            candidate = _latest_write_in_range(range_, scan_id)
            if candidate is not None:
                return candidate, _value_at(range_, candidate)
    return None


def _latest_write_in_range(
    range_: ValueRange, end_scan_id: int, first_scan_id: int | None = None
) -> int | None:
    lower = range_.start_scan_id if first_scan_id is None else first_scan_id
    for scan_id in (end_scan_id, end_scan_id - 1):
        if scan_id >= lower and _value_at(range_, scan_id) is not _MISSING_WRITE:
            return scan_id
    return None


def _ranges_have_write(ranges: Sequence[ValueRange], first_scan: int, last_scan: int) -> bool:
    for range_ in _within(ranges, first_scan, last_scan):
        overlap_start = max(range_.start_scan_id, first_scan)
        overlap_end = min(range_.end_scan_id, last_scan)
        if (
            overlap_start <= overlap_end
            and _latest_write_in_range(range_, overlap_end, overlap_start) is not None
        ):
            return True
    return False


def _replace_ranges(mine: Any, theirs: Any, trim: Any, first: int, last: int) -> None:
    """Replace scans *first*..*last* in one table with the scans from *theirs*."""
    for key in set(mine) | set(theirs):
        ranges = mine.get(key, [])
        middle = trim(theirs.get(key, []), first, last)
        merged = [*trim(ranges, None, first - 1), *middle, *trim(ranges, last + 1, None)]
        if merged:
            mine[key] = _coalesced(merged)
        else:
            mine.pop(key, None)


def _trim_scan_ranges(
    ranges: list[ScanRange], min_scan: int | None, max_scan: int | None
) -> list[ScanRange]:
    kept: list[ScanRange] = []
    for range_ in ranges:
        start = (
            max(range_.start_scan_id, min_scan) if min_scan is not None else range_.start_scan_id
        )
        end = min(range_.end_scan_id, max_scan) if max_scan is not None else range_.end_scan_id
        if start <= end:
            kept.append(ScanRange(start, end))
    return kept


def _trim_value_ranges(
    ranges: list[ValueRange], min_scan: int | None, max_scan: int | None
) -> list[ValueRange]:
    # A settle trims each column it touches several times.  Only the elements at each end
    # can change.  The ones between go over as they are.
    low = 0 if min_scan is None else bisect_left(ranges, min_scan, key=_end_of)
    high = len(ranges) if max_scan is None else bisect_right(ranges, max_scan, key=_start_of)
    if high - low <= 2:
        return _trim_each(ranges[low:high], min_scan, max_scan)
    return [
        *_trim_each(ranges[low : low + 1], min_scan, max_scan),
        *ranges[low + 1 : high - 1],
        *_trim_each(ranges[high - 1 : high], min_scan, max_scan),
    ]


def _trim_each(
    ranges: Sequence[ValueRange], min_scan: int | None, max_scan: int | None
) -> list[ValueRange]:
    kept: list[ValueRange] = []
    for range_ in ranges:
        start = (
            max(range_.start_scan_id, min_scan) if min_scan is not None else range_.start_scan_id
        )
        end = min(range_.end_scan_id, max_scan) if max_scan is not None else range_.end_scan_id
        if start > end:
            continue
        payload = range_.payload
        if start != range_.start_scan_id:
            offset = start - range_.start_scan_id
            if isinstance(payload, Alternating) and offset % 2:
                payload = Alternating(payload.value_on_odd, payload.value_on_even)
            elif isinstance(payload, Arithmetic):
                payload = Arithmetic(payload.base + payload.delta * offset, payload.delta)
        kept.append(ValueRange(start, end, payload))
    return kept


def _within(ranges: Sequence[Any], first: int | None, last: int | None) -> Iterator[Any]:
    """Yield the ranges that have a scan in *first*..*last*, in order."""
    start = 0 if first is None else bisect_left(ranges, first, key=_end_of)
    for position in range(start, len(ranges)):
        range_ = ranges[position]
        if last is not None and range_.start_scan_id > last:
            return
        yield range_


def _backward_from(ranges: Sequence[Any], last: int) -> Iterator[Any]:
    """Yield the ranges that start at or before *last*, latest first."""
    for position in range(bisect_right(ranges, last, key=_start_of) - 1, -1, -1):
        yield ranges[position]


def _first_write(ranges: Sequence[Any], first: int) -> int | None:
    """Return the first scan from *first* on that writes the column, or None."""
    for range_ in _within(ranges, first, None):
        # A range that holds no write on its first scan alternates with one.
        low = max(first, range_.start_scan_id)
        for scan_id in range(low, min(low + 1, range_.end_scan_id) + 1):
            if _value_at(range_, scan_id) is not _MISSING_WRITE:
                return scan_id
    return None


def _first_of(gap: tuple[int, int]) -> int:
    return gap[0]


def _end_of(element: Any) -> int:
    return element.end_scan_id


def _start_of(element: Any) -> int:
    return element.start_scan_id


def _same_value(left: Any, right: Any) -> bool:
    return type(left) is type(right) and _equal(left, right)


def _same_payload(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, Constant):
        return _same_value(left.value, right.value)
    if isinstance(left, Alternating):
        return _same_value(left.value_on_even, right.value_on_even) and _same_value(
            left.value_on_odd, right.value_on_odd
        )
    if isinstance(left, Arithmetic):
        return left.base == right.base and left.delta == right.delta
    return True


def _is_missing(range_: Any) -> bool:
    payload = range_.payload
    return isinstance(payload, Constant) and payload.value is _MISSING_WRITE


_NO_LIMIT = 1 << 62


def _same_range(left: Any, right: Any) -> bool:
    return (
        type(left) is ValueRange
        and type(right) is ValueRange
        and left.start_scan_id == right.start_scan_id
        and left.end_scan_id == right.end_scan_id
        and _same_payload(left.payload, right.payload)
    )


def _append_range(timeline: list[Any], range_: ValueRange) -> None:
    """Append each scan of *range_* as stepping does, without counting entries."""
    high = range_.end_scan_id
    for scan_id in range(range_.start_scan_id, high + 1):
        _append_value(timeline, scan_id, _value_at(range_, scan_id))
        if scan_id < high and _carries(timeline[-1], range_):
            tail = timeline[-1]
            timeline[-1] = ValueRange(tail.start_scan_id, high, tail.payload)
            return


def _carries(tail: Any, range_: ValueRange) -> bool:
    """Return whether appending the rest of *range_* would only lengthen *tail*.

    That is true only if *tail* is the same kind of range and agrees with *range_* on its last
    two scans.  Two flip-flops or two counts can agree on one scan and part on the next.
    """
    high = range_.end_scan_id
    return (
        type(tail) is ValueRange
        and type(tail.payload) is type(range_.payload)
        and _equal(_value_at(tail, high), _value_at(range_, high))
        and _equal(_value_at(tail, high - 1), _value_at(range_, high - 1))
    )


def _continues(value: Any, one: Any, two: Any, three: Any) -> bool:
    """Return whether *value* goes on from *one*, *two* and *three*, the values before it.

    It goes on if it equals *one*, or if it flips or counts the way *one* did.  A scan the
    record cannot see counts as going on.  So a gap that is still open keeps the count low.
    """
    kind = _kind(value, one, two)
    if kind is None or kind is _HIDDEN or kind == "held":
        return kind is not None
    return _kind(one, two, three) in (kind, _HIDDEN)


def _kind(value: Any, one: Any, two: Any) -> Any:
    """Return the way *value* goes on from *one* and *two*, or None if it does not go on."""
    if one is _HIDDEN or one is _ABSENT:
        return None if one is _ABSENT else _HIDDEN
    if _equal(value, one):
        return "held"
    if two is _HIDDEN or two is _ABSENT:
        return None if two is _ABSENT else _HIDDEN
    if _equal(value, two):
        return "flip"
    if all(map(_is_arithmetic_value, (value, one, two))) and value - one == one - two:
        return "count"
    return None


def _as_unknown(element: Any) -> Any:
    """Return *element* as stepping keeps it in a column that turned Unknown.

    Each value that was written reads Unknown.  Each scan with no write stays a scan with
    no write.
    """
    payload = element.payload
    if isinstance(payload, Alternating):
        even, odd = (
            value if value is _MISSING_WRITE else _UNKNOWN_VALUE
            for value in (payload.value_on_even, payload.value_on_odd)
        )
        if even is not odd:
            return ValueRange(element.start_scan_id, element.end_scan_id, Alternating(even, odd))
    elif _is_missing(element) or isinstance(payload, Unknown):
        return element
    return ValueRange(element.start_scan_id, element.end_scan_id, Unknown())


def _as_of(prefix: list[Any], ranges: list[Any], scan_id: int) -> list[Any]:
    """Return *prefix*, the ranges up to *scan_id*, as appending them had left them by then.

    Appending makes an alternating or arithmetic range only on its third scan.  So a range
    cut short of three scans was single scans then.
    """
    if not prefix:
        return []
    cut = prefix[-1]
    whole = next(_within(ranges, scan_id, scan_id), None)
    if (
        whole is None
        or whole.end_scan_id == cut.end_scan_id
        or not isinstance(cut.payload, (Alternating, Arithmetic))
        or cut.end_scan_id - cut.start_scan_id >= 2
    ):
        return list(prefix)
    singles: list[Any] = []
    for scan in range(cut.start_scan_id, cut.end_scan_id + 1):
        _append_value(singles, scan, _value_at(cut, scan))
    return [*prefix[:-1], *singles]


def _missing_writes(fired: list[Any], first: int, last: int | None) -> list[Any]:
    """Return a no-write range for each firing in *first*..*last*.

    Stepping appends one to each column of a rung that fires without writing its tag.  A
    record made from a later scan has no column for a tag until its rung writes it.
    """
    if last is not None and first > last:
        return []
    return [
        ValueRange(range_.start_scan_id, range_.end_scan_id, Constant(_MISSING_WRITE))
        for range_ in _trim_scan_ranges(fired, first, last)
    ]
