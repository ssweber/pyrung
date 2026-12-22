"""Finds the write that gave a tag its value, from the journal of a scan.

A journal (:class:`ScanRungWriteProjection`) lists what each rung read and wrote, in order.
``why()`` reads it from one of two places:

- :class:`RecordedScans` steps recorded scans again.  It tells the whole story of a value.
- :class:`TrialScan` steps one scan after a state that has no history.  It tells which rungs
  hold a value now, and nothing about how the value got there.

Both answer with a :class:`Stored`.  When neither a rung nor an input explains the value,
its ``end`` says why the trail stops.  ``cause()`` reads the same journals.  It starts from a
change, and leaves out what did not change.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pyrung.core.analysis.sp_tree import attribute
from pyrung.core.condition import FallingEdgeCondition, RisingEdgeCondition
from pyrung.core.instruction.advanced import ShiftInstruction
from pyrung.core.instruction.data_transfer import BlockCopyInstruction
from pyrung.core.state import value_changed

from .recorded import _row_evaluator, _row_run
from .support import _condition_tag_name

if TYPE_CHECKING:
    from pyrung.core.context import RungId
    from pyrung.core.executor import RungRun
    from pyrung.core.tag import Tag

    from ._rung_writes import RungRead, RungWrite, ScanRungWriteProjection
    from .models import EndKind, Transition

#: why() steps at most this many recorded scans again for one answer.
MAX_SCANS = 64

#: A rung can run without writing the tag.  ``RecordedScans.seed`` looks at this many runs.
_SEED_TRIES = 8


class _TooFar(LookupError):
    """The scan is gone, or the answer has stepped too many scans already."""


@dataclass(frozen=True)
class Stored:
    """Where a tag got a value.

    *write* is the write of a rung.  Without one, *end* says why the trail stops.  With
    neither, the value came from outside the program, as from an input or a patch.
    """

    tag_name: str
    value: Any
    scan_id: int
    write: RungWrite | None = None
    end: EndKind | None = None


@dataclass(frozen=True)
class Read:
    """A tag that a run read, with the value at that point of the scan."""

    tag_name: str
    value: Any
    scan_id: int
    #: The ordinal of the write that the run read, or None for a value from before the scan.
    written_at: int | None = None
    #: True when the PLC worked the value out for this read, as it does a system tag.
    resolved: bool = False
    #: For an edge contact, "rise" or "fall", or "no rise" or "no fall" when it is off.
    edge: str | None = None


class RecordedScans:
    """The recorded scans up to *scan_id*, the one whose end ``why()`` explains."""

    from_tags = False

    def __init__(
        self,
        scan_id: int,
        tags: Mapping[str, Tag],
        *,
        journal_of: Callable[[int], ScanRungWriteProjection | None],
        last_change: Callable[[str, int], Transition | None],
        last_run_of: Callable[[frozenset[RungId], int], int | None],
        last_outside_write: Callable[[str, int], int | None],
        is_power_on_value: Callable[[str], bool],
    ) -> None:
        self.scan_id = scan_id
        self._tags = tags
        self._journal_of = journal_of
        self._last_change = last_change
        self._last_run_of = last_run_of
        self._last_outside_write = last_outside_write
        self._is_power_on_value = is_power_on_value
        self._journals: dict[int, ScanRungWriteProjection] = {}

    def journal(self, scan_id: int) -> ScanRungWriteProjection:
        found = self._journals.get(scan_id)
        if found is None:
            if len(self._journals) >= MAX_SCANS:
                raise _TooFar(scan_id)
            try:
                found = self._journal_of(scan_id)
            except Exception as error:
                # A function that the program calls can raise when the scan runs again.
                raise _TooFar(scan_id) from error
            if found is None:
                raise _TooFar(scan_id)
            self._journals[scan_id] = found
        return found

    def last_journal(self) -> ScanRungWriteProjection | None:
        """Return the journal of the last scan, or None if it cannot be stepped again."""
        try:
            return self.journal(self.scan_id)
        except _TooFar:
            return None

    def _default(self, name: str) -> Any:
        tag = self._tags.get(name)
        return None if tag is None else tag.default

    def present(self, name: str, value: Any) -> Stored:
        """Return the last scan's last write to the tag, or else the write that changed it."""
        write = self.journal(self.scan_id).final_write(name, value)
        if write is None:
            return self._change_before(name, value, self.scan_id + 1)
        return self._when_counted(Stored(name, value, self.scan_id, write))

    def _when_counted(self, stored: Stored) -> Stored:
        """Return the write that changed a count, when *stored* only keeps the count."""
        if stored.write is None or not keeps_its_value(stored.write):
            return stored
        found = self._change_before(stored.tag_name, stored.value, stored.scan_id + 1)
        return stored if found.write is None else found

    def _change_before(self, name: str, value: Any, scan_id: int) -> Stored:
        change = self._last_change(name, scan_id)
        if change is None:
            return self._start(name, value)
        try:
            write = self.journal(change.scan_id).final_write(name, change.to_value)
        except _TooFar:
            return Stored(name, value, change.scan_id, end="limit")
        return Stored(name, value, change.scan_id, write)

    def _start(self, name: str, value: Any) -> Stored:
        """Return the end of a trail that reaches the start of the history."""
        end: EndKind = "power_on" if self._is_power_on_value(name) else "before_history"
        return Stored(name, value, self.scan_id, end=end)

    def behind(self, read: Read) -> Stored:
        """Return where the value that a run read came from."""
        name, value = read.tag_name, read.value
        journal = self.journal(read.scan_id)
        if read.written_at is not None:
            write = journal.write_at_ordinal(read.written_at)
            return self._when_counted(Stored(name, value, read.scan_id, write))
        if read.resolved or value_changed(journal.entry_tags.get(name, self._default(name)), value):
            # The PLC worked the value out, or a patch or a force set it as the scan started.
            return Stored(name, value, read.scan_id)
        found = self._change_before(name, value, read.scan_id)
        if found.end == "before_history":
            # A rung may still store the same value on every scan.
            try:
                write = self.journal(read.scan_id - 1).final_write(name, value)
            except _TooFar:
                write = None
            if write is not None:
                return Stored(name, value, read.scan_id - 1, write)
        return found

    def unchanged_since(self, name: str, scan_id: int) -> bool:
        change = self._last_change(name, self.scan_id + 1)
        return change is None or change.scan_id <= scan_id

    def seed(self, name: str, value: Any, before: RungWrite, others: frozenset[RungId]) -> Stored:
        """Return the write that a rung which counts started from.

        Such a rung reads back what it wrote, and repeats itself on every scan.  The value
        that it started from came from one of the rungs *others*, or from outside.
        """
        outside = self._last_outside_write(name, before.scan_id)
        scan_id: int | None = before.scan_id
        for _ in range(_SEED_TRIES):
            scan_id = self._last_run_of(others, scan_id) if others else None
            if scan_id is None or (outside is not None and scan_id < outside):
                break
            try:
                writes = self.journal(scan_id).writes
            except _TooFar:
                return Stored(name, value, scan_id, end="limit")
            for write in reversed(writes):
                if (
                    write.transition.tag_name == name
                    and write.rung_id in others
                    and (scan_id, write.ordinal) < (before.scan_id, before.ordinal)
                ):
                    return Stored(name, write.transition.to_value, scan_id, write)
            scan_id -= 1
        else:
            return Stored(name, value, before.scan_id, end="limit")
        if outside is None:
            return self._start(name, value)
        journal = self.last_journal() if outside == self.scan_id else None
        entry = value if journal is None else journal.entry_tags.get(name, value)
        return Stored(name, entry, outside)


class TrialScan:
    """The scan after a state, stepped on a throwaway copy of the PLC."""

    from_tags = True

    def __init__(
        self,
        scan_id: int,
        journal: ScanRungWriteProjection,
        is_power_on_value: Callable[[str], bool],
    ) -> None:
        self.scan_id = scan_id
        self._journal = journal
        self._is_power_on_value = is_power_on_value

    def journal(self, _scan_id: int) -> ScanRungWriteProjection:
        return self._journal

    def last_journal(self) -> ScanRungWriteProjection:
        return self._journal

    def present(self, name: str, value: Any) -> Stored:
        """Return the write that leaves the tag at its value.

        A tag that no rung writes keeps its value.
        """
        write = self._journal.final_write(name)
        if write is None:
            end: EndKind = "power_on" if self._is_power_on_value(name) else "kept"
            return Stored(name, value, self.scan_id, end=end)
        if value_changed(write.transition.to_value, value):
            return Stored(name, write.transition.to_value, self.scan_id, write, end="changing")
        return Stored(name, value, self.scan_id, write)

    def behind(self, read: Read) -> Stored:
        if read.written_at is not None:
            write = self._journal.write_at_ordinal(read.written_at)
            return Stored(read.tag_name, read.value, self.scan_id, write)
        if read.resolved:
            return Stored(read.tag_name, read.value, self.scan_id)
        return self.present(read.tag_name, read.value)

    def unchanged_since(self, _name: str, _scan_id: int) -> bool:
        return True

    def seed(self, name: str, value: Any, _before: RungWrite, _others: frozenset[RungId]) -> Stored:
        return Stored(name, value, self.scan_id, end="own_count")


def keeps_its_value(write: RungWrite) -> bool:
    """Return whether the rung is off, and an instruction with a reset stored its value again."""
    instr = None if write.instruction is None else write.instruction.instruction
    return not write.run.enabled and getattr(instr, "reset_condition", None) is not None


def runs_from_zero(write: RungWrite, name: str, writers: Collection[RungId]) -> bool:
    """Return whether *name* is a count that only starts at 0 when this rung turns on.

    That is the count of a timer without a reset, while its rung is on.
    """
    instr = None if write.instruction is None else write.instruction.instruction
    return (
        name in own_state(instr)
        and write.run.enabled
        and getattr(instr, "reset_condition", None) is None
        and writers == {write.rung_id}
    )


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
    from pyrung.core.analysis.pdg import _extract_tag_names

    tree = run.sp_tree()
    if tree is None:
        return []
    reads: dict[tuple[str, Any], Read] = {}
    evaluate = _row_evaluator(run, run.view)
    for leaf in attribute(tree, evaluate):
        view = run.condition_view(leaf.condition)
        row = _row_run(journal, run, view) or run
        edge = None
        if isinstance(leaf.condition, (RisingEdgeCondition, FallingEdgeCondition)):
            edge = "rise" if isinstance(leaf.condition, RisingEdgeCondition) else "fall"
            edge = edge if evaluate(leaf.condition) else f"no {edge}"
        # A comparison can read two tags, or an element that a pointer picks.
        names = _extract_tag_names(leaf.condition, {})
        found: dict[str, Read] = {}
        for each in journal.reads_for_run(row):
            if each.instruction is None and each.occurrence.name in names:
                found.setdefault(each.occurrence.name, _read_of(each, edge))
        name = _condition_tag_name(leaf.condition)
        if not found and name is not None:
            found[name] = _skipped(journal, row, name, view, edge)
        for read in found.values():
            reads.setdefault((read.tag_name, repr(read.value)), read)
    return list(reads.values())


def _skipped(
    journal: ScanRungWriteProjection, run: RungRun, name: str, view: Any, edge: str | None
) -> Read:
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
    ordinal = None if written is None else written.ordinal
    return Read(name, value, journal.scan_id, ordinal, name.startswith(("sys.", "rtc.")), edge)


def _read_of(read: RungRead, edge: str | None = None) -> Read:
    source = read.occurrence.source
    return Read(
        read.occurrence.name,
        read.occurrence.value,
        read.scan_id,
        None if isinstance(source, str) else source.ordinal,
        source == "resolved",
        edge,
    )


def operands(journal: ScanRungWriteProjection, write: RungWrite) -> list[Read]:
    """Return what the instruction read to work out the value that it stored in the tag."""
    reads: dict[str, Read] = {}
    for read in journal.reads_observed_by_write(write):
        # The timers of the bench are not in the program.
        if not (write.rung_id.subroutine == "plant" and read.occurrence.name.startswith("__")):
            reads.setdefault(read.occurrence.name, _read_of(read))
    if write.instruction is not None:
        values = {name: read.value for name, read in reads.items()}
        for name in _other_elements(
            write.instruction.instruction, write.transition.tag_name, values
        ):
            reads.pop(name, None)
    return list(reads.values())


def instruction_reads(journal: ScanRungWriteProjection, run: RungRun, instr: Any) -> list[Read]:
    """Return what *instr* read in a run, whether or not the scan kept what it stored."""
    return [
        _read_of(read)
        for read in journal.reads_for_run(run)
        if read.instruction is not None and read.instruction.instruction is instr
    ]


class _Values:
    """A view of what an instruction read, to work out the ends of a range again."""

    def __init__(self, values: Mapping[str, Any]) -> None:
        self._values = values

    def get_tag(self, name: str, default: Any = None) -> Any:
        return self._values.get(name, default)

    def get_memory(self, _key: str, default: Any = None) -> Any:
        return default


def _other_elements(instr: Any, tag_name: str, values: Mapping[str, Any]) -> set[str]:
    """Return the elements that a Block Copy or a shift read for its other destinations.

    A Block Copy stores each source element in the destination element at the same
    position.  A shift moves each bit from the one before it.
    """
    from pyrung.core.instruction.operands import operand_object
    from pyrung.core.instruction.resolvers import resolve_block_range_ctx

    def names(span: Any) -> list[str]:
        tags = resolve_block_range_ctx(operand_object(span), _Values(values)).tags()  # ty: ignore[invalid-argument-type]
        return [tag.name for tag in tags]

    try:
        if isinstance(instr, BlockCopyInstruction):
            source, dest, back = names(instr.source), names(instr.dest), 0
        elif isinstance(instr, ShiftInstruction):
            source = dest = names(instr.bit_range)
            back = 1
        else:
            return set()
    except (IndexError, TypeError, ValueError):
        return set()
    if tag_name not in dest or len(source) != len(dest):
        return set()
    position = dest.index(tag_name) - back
    return set(source) - ({source[position]} if position >= 0 else set())


def own_state(instr: Any) -> set[str]:
    """Return the tags in which a timer, a counter or a drum keeps its own state."""
    from pyrung.core.analysis.pdg import _extract_tag_names

    fields = getattr(type(instr), "_exclusive_fields", ())
    return set().union(*(_extract_tag_names(getattr(instr, each, None), {}) for each in fields))
