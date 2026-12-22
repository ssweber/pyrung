"""Finds the run that stored a value, from the journal of a scan.

``why()`` asks which write gave a tag its present value, and which write a rung read, even
in the middle of a scan.  A journal (:class:`ScanRungWriteProjection`) holds both answers.
It comes from one of two places:

- :class:`RecordedScans` steps recorded scans again.  Its answers are exact.
- :class:`TrialScan` steps the scan after a snapshot that has no history.  It explains why
  a value is there now, if that scan stores the value again.

``cause()`` reads the same journals.  It starts from a change, and it leaves out what did
not change.  ``why()`` also explains a value that a rung stores again on every scan.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pyrung.core.analysis.sp_tree import attribute
from pyrung.core.executor import ReadOccurrence
from pyrung.core.instruction.timers import OffDelayInstruction, OnDelayInstruction
from pyrung.core.state import value_changed

from ._value_reads import kept_state
from .recorded import _row_evaluator, _row_run
from .support import _condition_tag_name

if TYPE_CHECKING:
    from pyrung.core.context import RungId
    from pyrung.core.executor import RungRun
    from pyrung.core.tag import Tag

    from ._rung_writes import RungRead, RungWrite, ScanRungWriteProjection
    from .models import Transition

#: why() steps at most this many recorded scans again for one answer.
MAX_SCANS = 64

#: A rung can run without writing the tag, as with a pointer.  ``seed`` looks at this many runs.
_SEED_TRIES = 8


class NotKnown(LookupError):
    """The journal cannot say which write stored the value."""


@dataclass(frozen=True)
class Stored:
    """Where a tag got a value.

    *write* is None when no rung stored the value, as for an input or a patch.
    """

    tag_name: str
    value: Any
    scan_id: int
    write: RungWrite | None


@dataclass(frozen=True)
class Read:
    """A tag that a run read, with the value at that point of the scan."""

    tag_name: str
    value: Any
    scan_id: int
    #: The ordinal of the write that the run read, or None for a value from before the scan.
    written_at: int | None
    #: True when the PLC worked the value out for this read, as it does a system tag.
    resolved: bool = False


def _default(tags: Mapping[str, Tag], name: str) -> Any:
    tag = tags.get(name)
    return None if tag is None else tag.default


class RecordedScans:
    """The recorded scans up to *scan_id*, the one whose end ``why()`` explains."""

    exact = True

    def __init__(
        self,
        scan_id: int,
        tags: Mapping[str, Tag],
        journal_of: Callable[[int], ScanRungWriteProjection | None],
        last_change: Callable[[str, int], Transition | None],
        last_run_of: Callable[[frozenset[RungId], int], int | None],
    ) -> None:
        self.scan_id = scan_id
        self._tags = tags
        self._journal_of = journal_of
        self._last_change = last_change
        self._last_run_of = last_run_of
        self._journals: dict[int, ScanRungWriteProjection] = {}

    def journal(self, scan_id: int) -> ScanRungWriteProjection:
        """Return the journal of one scan, or raise ``NotKnown``."""
        found = self._journals.get(scan_id)
        if found is None:
            if len(self._journals) >= MAX_SCANS:
                raise NotKnown(scan_id)
            try:
                found = self._journal_of(scan_id)
            except Exception as error:
                # The scan is gone, or a function that the program calls raises.
                raise NotKnown(scan_id) from error
            if found is None:
                raise NotKnown(scan_id)
            self._journals[scan_id] = found
        return found

    def reaches(self, scan_id: int) -> bool:
        """Return whether the scan can be stepped again."""
        try:
            self.journal(scan_id)
        except NotKnown:
            return False
        return True

    def present(self, tag_name: str) -> Stored | None:
        """Return the write that gave the tag its present value.

        It is the last write of the last scan, or else the write that last changed the tag.
        Return None when the history starts with the value.
        """
        last = self.journal(self.scan_id)
        value = last.exit_tags.get(tag_name, _default(self._tags, tag_name))
        write = last.final_write(tag_name, value)
        if write is not None:
            return Stored(tag_name, value, self.scan_id, write)
        return self.before(tag_name, self.scan_id + 1)

    def before(self, tag_name: str, scan_id: int) -> Stored | None:
        """Return the write that last changed the tag in a scan before *scan_id*."""
        change = self._last_change(tag_name, scan_id)
        if change is None:
            return None
        write = self.journal(change.scan_id).final_write(tag_name, change.to_value)
        return Stored(tag_name, change.to_value, change.scan_id, write)

    def behind(self, read: Read) -> Stored | None:
        """Return the write whose value the run read.  Return None as ``present`` does.

        A value from before the last scan that is still there comes from ``present``, so that
        two paths to the tag give one explanation.
        """
        journal = self.journal(read.scan_id)
        if read.written_at is not None:
            write = journal.write_at_ordinal(read.written_at)
            return Stored(read.tag_name, read.value, read.scan_id, write)
        default = _default(self._tags, read.tag_name)
        if read.resolved or value_changed(
            journal.entry_tags.get(read.tag_name, default), read.value
        ):
            # The PLC worked the value out, or a patch or a force set it as the scan started.
            return Stored(read.tag_name, read.value, read.scan_id, None)
        if read.scan_id == self.scan_id and not value_changed(
            journal.exit_tags.get(read.tag_name, default), read.value
        ):
            return self.present(read.tag_name)
        return self.before(read.tag_name, read.scan_id)

    def changes(self, _tag_name: str) -> bool:
        return False

    def seed(self, stored: Stored, others: frozenset[RungId]) -> Stored | None:
        """Return the last write by one of the rungs *others* in a scan before *stored*.

        A rung that reads back what it wrote, as a counter does, repeats itself on every
        scan.  The value that it started from came from another rung.
        """
        scan_id: int | None = stored.scan_id
        for _ in range(_SEED_TRIES if others else 0):
            scan_id = self._last_run_of(others, scan_id - 1)
            if scan_id is None:
                return None
            for write in reversed(self.journal(scan_id).writes):
                if write.transition.tag_name == stored.tag_name and write.rung_id in others:
                    return Stored(stored.tag_name, write.transition.to_value, scan_id, write)
        return None


class TrialScan:
    """The scan after a snapshot, stepped on a throwaway copy of the PLC."""

    exact = False

    def __init__(self, tags: Mapping[str, Tag], journal: ScanRungWriteProjection) -> None:
        self.scan_id = journal.scan_id
        self._tags = tags
        self._journal = journal

    def journal(self, _scan_id: int) -> ScanRungWriteProjection:
        return self._journal

    def present(self, tag_name: str) -> Stored | None:
        """Return the write that stores the tag's present value again.

        Return None when no rung writes the tag in the scan.
        """
        writes = [w for w in self._journal.writes if w.transition.tag_name == tag_name]
        if self.changes(tag_name):
            raise NotKnown(tag_name)
        return self._again(tag_name, writes[-1]) if writes else None

    def before(self, tag_name: str, _scan_id: int) -> Stored | None:
        raise NotKnown(tag_name)

    def behind(self, read: Read) -> Stored | None:
        """Return the write whose value the run read, or None as ``present`` does."""
        if read.resolved:
            # The copy has no last scan, so it can give first_scan and others another value.
            raise NotKnown(read.tag_name)
        if self.changes(read.tag_name):
            raise NotKnown(read.tag_name)
        if read.written_at is None:
            return self.present(read.tag_name)
        write = self._journal.write_at_ordinal(read.written_at)
        if write is None:
            raise NotKnown(read.tag_name)
        return self._again(read.tag_name, write)

    def seed(self, stored: Stored, _others: frozenset[RungId]) -> Stored | None:
        raise NotKnown(stored.tag_name)

    def changes(self, tag_name: str) -> bool:
        """Return whether the scan leaves the tag with another value."""
        default = _default(self._tags, tag_name)
        return value_changed(
            self._journal.entry_tags.get(tag_name, default),
            self._journal.exit_tags.get(tag_name, default),
        )

    def _again(self, tag_name: str, write: RungWrite) -> Stored:
        """Return the write, if the rung read nothing that the scan changes.

        Another rung may otherwise have stored the same value in the last scan.  A timer
        moves its own accumulator on every scan, so that does not count.
        """
        journal = self._journal
        instruction = None if write.instruction is None else write.instruction.instruction
        reads = {
            read.tag_name for run in rows_of(journal, write.run) for read in contacts(journal, run)
        }
        reads |= {read.tag_name for read in operands(journal, write)} - kept_state(instruction)
        if needs_last_scan(journal, write.run, write) or any(map(self.changes, reads)):
            raise NotKnown(tag_name)
        return Stored(tag_name, write.transition.to_value, self.scan_id, write)


def rows_of(journal: ScanRungWriteProjection, run: RungRun) -> Iterator[RungRun]:
    """Yield *run*, and then each rung whose ``call()`` led to it.

    A branch hangs from its rung.  Its own run also shows the contacts of that rung.
    """
    yield run
    child, parent = run, journal.parent_run(run)
    while parent is not None:
        if child.kind not in ("branch", "loop_body"):
            yield parent
        child, parent = parent, journal.parent_run(parent)


def contacts(journal: ScanRungWriteProjection, run: RungRun) -> list[Read]:
    """Return the contacts that decided whether *run* was on, as it read them."""
    tree = run.sp_tree()
    if tree is None:
        return []
    reads: dict[tuple[str, Any], Read] = {}
    for leaf in attribute(tree, _row_evaluator(run, run.view)):
        name = _condition_tag_name(leaf.condition)
        if name is None:
            continue
        view = run.condition_view(leaf.condition)
        row = _row_run(journal, run, view) or run
        found = next(
            (
                read
                for read in journal.reads_for_run(row)
                if read.occurrence.name == name and read.instruction is None
            ),
            None,
        )
        read = _read_of(found) if found else _unread_contact(journal, row, name, view)
        reads.setdefault((name, repr(read.value)), read)
    return list(reads.values())


def _unread_contact(journal: ScanRungWriteProjection, run: RungRun, name: str, view: Any) -> Read:
    """Return a contact that the scan skipped, because one before it was already off."""
    starts_at = min((read.ordinal for read in journal.reads_for_run(run)), default=None)
    order = next(i for i, each in enumerate(journal.runs) if each is run)
    before = [
        write
        for write in journal.writes
        if write.transition.tag_name == name
        and (write.run_order < order if starts_at is None else write.ordinal < starts_at)
    ]
    value = view.get_tag(name)
    written = before[-1] if before else None
    if written is not None and value_changed(written.transition.to_value, value):
        written = None
    return Read(
        name,
        value,
        journal.scan_id,
        None if written is None else written.ordinal,
        resolved=name.startswith(("sys.", "rtc.")),
    )


def _read_of(read: RungRead) -> Read:
    source = read.occurrence.source
    return Read(
        read.occurrence.name,
        read.occurrence.value,
        read.scan_id,
        None if isinstance(source, str) else source.ordinal,
        resolved=source == "resolved",
    )


def operands(journal: ScanRungWriteProjection, write: RungWrite) -> list[Read]:
    """Return what the instruction read before it stored the value."""
    reads: dict[str, Read] = {}
    for read in journal.reads_observed_by_write(write):
        reads.setdefault(read.occurrence.name, _read_of(read))
    return list(reads.values())


def needs_last_scan(
    journal: ScanRungWriteProjection, run: RungRun, write: RungWrite | None = None
) -> bool:
    """Return whether the run depends on an edge, a one-shot, a count or a system tag.

    All but the system tags read the PLC's memory, which a dump of the tags lacks.  A timer
    keeps only a part of a millisecond there.
    """
    rows: list[RungRun] = []
    row: RungRun | None = run
    while row is not None:
        rows.append(row)
        row = journal.parent_run(row)
    reads = [item for row in rows for item in row.body if isinstance(item, ReadOccurrence)]
    if write is not None and write.instruction is not None:
        timer = isinstance(write.instruction.instruction, (OnDelayInstruction, OffDelayInstruction))
        reads += [
            read
            for read in write.instruction.direct_read_occurrences
            if not (timer and read.domain == "memory")
        ]
    return any(read.domain == "memory" or read.source == "resolved" for read in reads)
