"""Find the scan in which a tag got the value that a rung read, for ``cause()`` and ``why()``.

That scan is the crumb of the value.  The reader asks ``cause()`` about it next.  A crumb names a
scan only if the tag had the value from then until the rung read it.  ``cause()`` then has an
answer about the tag at that scan, unless it must step too many scans again to find it.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any

from pyrung.core.analysis.pdg import _extract_tag_names
from pyrung.core.state import value_changed
from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME

from ._scan_record import instruction_of
from .live_rungs import LiveRung, LiveValue

if TYPE_CHECKING:
    from pyrung.core.executor import RungRun

    from ._scan_record import ScanRecord
    from .models import Transition

#: The rungs that the physical harness and how() add to a scan.  They are not in the program.
ADDED_RUNGS = ("plant", "PILOT")


class Crumbs:
    """Reads the history of a PLC for the crumbs of one answer."""

    def __init__(self, history: Any, timelines: Any, start_of: Callable[[str], Any]) -> None:
        self.history, self._timelines = history, timelines
        #: Returns the value that a tag starts with.
        self.start_of = start_of
        #: The crumbs that :meth:`in_scan` found, because many rungs read the same tag.
        self._found: dict[tuple[str, str, bool], dict[str, Any]] = {}
        #: The moments that :meth:`end` found, because a rung can have many contacts.
        self._ends: dict[tuple[int, ...], float] = {}

    def derived(self, scan: ScanRecord, name: str) -> bool:
        """Return whether the system computes a tag, such as a clock, instead of storing it."""
        return name in SYSTEM_TAGS_BY_NAME and name not in scan.journal.entry_tags

    def entry(self, scan: ScanRecord, name: str) -> Any:
        """Return the value of a tag before the scan."""
        entry = scan.journal.entry_tags
        return entry[name] if name in entry else self.start_of(name)

    def end(
        self, scan: ScanRecord, run: RungRun | None, by: Sequence[Any], name: str = ""
    ) -> float:
        """Return the moment of the last read of the instructions *by*, or else of the contacts.

        A branch whose shared contacts pass no power reads none of its own.  Return infinity if
        *name* is the own state of a timer.  The answer shows it as it is after the timer ran.
        """
        if any(name in own_state(instr) for instr in by):
            return math.inf
        key = id(scan), id(run), *map(id, by)
        if key not in self._ends:
            self._ends[key] = self._last_read(scan, run, by)
        return self._ends[key]

    def _last_read(self, scan: ScanRecord, run: RungRun | None, by: Sequence[Any]) -> float:
        journal = scan.journal
        reads = [] if run is None else journal.reads_for_run(run)
        moments = [r.ordinal for r in reads if any(instruction_of(r) is each for each in by)]
        while run is not None and not moments:
            reads = journal.reads_for_run(run)
            moments = [read.ordinal for read in reads if read.instruction is None]
            run = journal.parent_run(run) if run.kind in ("branch", "loop_body") else None
        return max(moments, default=-1)

    def writes(self, scan: ScanRecord, name: str, end: float) -> list[Transition]:
        """Return what the rungs of the program stored in a tag before the moment *end*."""
        return [
            write.transition
            for write in scan.journal._writes_by_tag.get(name, ())
            if write.ordinal < end and write.rung_id.subroutine not in ADDED_RUNGS
        ]

    def since(self, name: str, value: Any, scan: int, *, committed: bool = False) -> int | None:
        """Return the scan since which a tag has had a value, without reading the scans between.

        Return 0 for a scan that is not in the history, and None if a rung stored another value since.
        With *committed*, the value is the one at the end of a scan.  Only a scan without a record
        can then hide a change.
        """
        history, oldest = self.history, self.history.oldest_scan_id
        change = history._last_committed_transition_before(name, scan)
        since = change.scan_id if change is not None and change.scan_id > oldest else 0
        if change is not None and change.from_value is None:
            # The first write of a slot is no change if it stores the value that the slot had.
            since = since if value_changed(self.start_of(name), value) else 0
        first = max(since, oldest) + 1
        if committed:
            return since if self._timelines.recorded(first, scan - 1) else None
        return since if self._timelines.only_wrote(name, value, first, scan - 1) else None

    def after(self, scan: ScanRecord, value: LiveValue, number: int) -> dict[str, Any]:
        """Return the crumb of the value that a tag has at the end of scan *number*."""
        name, found = value.tag_name, None
        if not self.derived(scan, name):
            found = self.since(name, value.value, number + 1, committed=True)
        return {"scan": found, "kind": "changed" if found and found == number else "same"}

    def in_scan(self, scan: ScanRecord, value: LiveValue, end: float) -> dict[str, Any]:
        """Return the crumb of a value that a rung read before the moment *end* of a scan.

        The kind is ``changed`` if the tag got the value in that scan, and otherwise ``same``.
        """
        name, read, number = value.tag_name, value.value, scan.journal.scan_id
        if self.derived(scan, name):
            return {"scan": None, "kind": "same"}
        # Without a scan that the PLC ran, the answer shows the tags as they are after it.
        after = scan.trial or not scan.ran
        if after:
            arrived = value_changed(scan.tags.get(name, self.start_of(name)), read)
        else:
            stored = [write.to_value for write in self.writes(scan, name, end)]
            arrived = any(value_changed(v, read) for v in [self.entry(scan, name), *stored])
        key = name, repr(read), arrived
        if key in self._found:
            return self._found[key]
        found = self.since(name, read, number + (arrived or after))
        if found:
            change = self.history._committed_transition_at(name, found)
            found = None if value_changed(change.to_value, read) else found
        here = bool(found) and found == number
        found = None if arrived and not here else found
        self._found[key] = {"scan": found, "kind": "changed" if arrived or here else "same"}
        return self._found[key]


def own_state(instr: Any) -> set[str]:
    """Return the tags in which a timer, a counter or a drum keeps its own state."""
    fields = getattr(type(instr), "_exclusive_fields", ())
    return set().union(*(_extract_tag_names(getattr(instr, each, None), {}) for each in fields))


def reads_of(
    rung: LiveRung, instructions: Sequence[Any]
) -> Iterator[tuple[Sequence[LiveValue], Sequence[Any], bool | None]]:
    """Yield the values of each contact and of each instruction of a rung.

    Then come the instructions that can have read them, none for a contact of the rung, and
    whether the contact passes power.
    """
    own = len([*rung.conditions.contacts()])
    for at, contact in enumerate(rung.contacts()):
        yield contact.values, () if at < own else instructions, contact.on
    for box, instr in zip(rung.instructions, instructions, strict=True):
        yield box.reads, (instr,), True
