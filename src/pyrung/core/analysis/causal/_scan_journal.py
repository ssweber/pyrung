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

from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from pyrung.core.analysis.sp_tree import attribute, evaluate_sp
from pyrung.core.analysis.write_sites import (
    instruction_write_targets,
    instruction_writes_tag,
    instruction_written_tags,
)
from pyrung.core.condition import FallingEdgeCondition, RisingEdgeCondition
from pyrung.core.crossing import Literal
from pyrung.core.instruction.advanced import ShiftInstruction
from pyrung.core.instruction.coils import OutInstruction
from pyrung.core.instruction.control import CallInstruction
from pyrung.core.instruction.data_transfer import BlockCopyInstruction
from pyrung.core.memory_block import IndirectBlockRange, IndirectExprRef, IndirectRef
from pyrung.core.state import value_changed
from pyrung.core.system_points import NOT_IN_A_DUMP

from .recorded import _row_run
from .support import _collect_sp_leaves

if TYPE_CHECKING:
    from pyrung.core.context import RungId
    from pyrung.core.executor import RungRun

    from ._rung_writes import RungRead, RungWrite, ScanRungWriteProjection
    from .models import EndKind, Transition

#: why() steps at most this many recorded scans again for one answer.
MAX_SCANS = 64

#: A rung that calls a subroutine also counts as a writer of what the subroutine writes.
#: ``RecordedScans.seed`` looks at this many scans for a write by the rung itself.
_SEED_TRIES = 8


class _TooFar(LookupError):
    """The scan is gone, or the answer has stepped too many scans already."""


@dataclass(frozen=True)
class Stored:
    """Where a tag got a value.

    *write* is the write of a rung.  Without one, *end* says why the trail stops.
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
    #: False when a tag dump does not hold the value, as for a clock.
    known: bool = True
    #: True when a rung that depends on such a value may have written the tag before the read.
    unsure: bool = False


class RecordedScans:
    """The recorded scans up to *scan_id*, the one whose end ``why()`` explains."""

    from_tags = False

    def __init__(
        self,
        scan_id: int,
        *,
        journal_of: Callable[[int], ScanRungWriteProjection | None],
        last_change: Callable[[str, int], Transition | None],
        last_write: Callable[..., int | None],
        last_firing: Callable[..., int | None],
        records: Callable[[str], bool],
        last_outside_write: Callable[[str, int], int | None],
        is_power_on_value: Callable[[str], bool],
    ) -> None:
        self.scan_id = scan_id
        self._journal_of = journal_of
        self._last_change = last_change
        self._last_write = last_write
        self._last_firing = last_firing
        self._records = records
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

    def present(self, name: str, value: Any) -> Stored:
        """Return the last write to the tag, whether or not it changed the value."""
        write = self.journal(self.scan_id).final_write(name, value)
        if write is None:
            return self._before(name, value, self.scan_id + 1)
        return self._when_counted(Stored(name, value, self.scan_id, write))

    def _when_counted(self, stored: Stored) -> Stored:
        """Return the write that changed a count, when *stored* only keeps the count."""
        if stored.write is None or not keeps_its_value(stored.write):
            return stored
        changed = self.changed_before(stored.tag_name, stored.scan_id + 1)
        return stored if changed is None else self.final(stored, changed)

    def final(self, stored: Stored, scan_id: int) -> Stored:
        """Return the last write that a scan made to the tag."""
        try:
            write = self.journal(scan_id).final_write(stored.tag_name, stored.value)
        except _TooFar:
            return replace(stored, scan_id=scan_id, write=None, end="limit")
        # A restart also sets a tag.
        end: EndKind | None = "before_history" if write is None else None
        return replace(stored, scan_id=scan_id, write=write, end=end)

    def _before(self, name: str, value: Any, scan_id: int, *, began: bool = False) -> Stored:
        """Return where the tag got the value that it had as the scan started.

        With *began*, that is where the rungs that store it began to.
        """
        stored = Stored(name, value, scan_id)
        end: EndKind | None = None
        if self._records(name):
            written = self._last_write(name, scan_id - 1, began=began)
        else:
            written, end = self._last_write_unread(name, scan_id - 1)
        outside = self._last_outside_write(name, scan_id)
        if written is not None and (outside is None or written >= outside):
            found = self.final(stored, written)
            if found.write is not None or written != outside:
                return replace(found, end=found.end or end)
        if outside is not None:
            changed = self.changed_before(name, scan_id + 1) if written is None else None
            return replace(stored, scan_id=changed or outside, end="outside")
        end = end or ("power_on" if self._is_power_on_value(name) else "before_history")
        return replace(stored, end=end)

    def behind(self, read: Read) -> Stored:
        """Return where the value that a run read came from."""
        stored = Stored(read.tag_name, read.value, read.scan_id)
        if read.written_at is not None:
            write = self.journal(read.scan_id).write_at_ordinal(read.written_at)
            # Without a rung, a patch at the start of the scan stored it.
            stored = replace(stored, write=write, end="outside" if write is None else None)
        elif read.resolved:
            return replace(stored, end="outside")
        else:
            stored = self._before(read.tag_name, read.value, read.scan_id)
        return self._when_counted(stored)

    def _last_write_unread(self, name: str, scan_id: int) -> tuple[int | None, EndKind | None]:
        """Return the last scan that wrote a tag that no rung reads.

        The history records when a rung that writes such a tag ran, and not whether it wrote
        the tag.  This looks at a few of those scans.  If none of them wrote the tag, it
        returns the last change, with "limit" since a later scan can have stored it again.
        """
        changed = self.changed_before(name, scan_id + 1)
        for _ in range(_SEED_TRIES):
            fired = self._last_firing(name, scan_id)
            if fired is None or fired <= (changed or 0):
                return changed, None
            try:
                writes = self.journal(fired).writes
            except _TooFar:
                break
            if any(write.transition.tag_name == name for write in writes):
                return fired, None
            scan_id = fired - 1
        return changed, "limit"

    def began(self, read: Read) -> Stored:
        """Return where a value that some rungs hold for each other came from."""
        scan_id = read.scan_id + (read.written_at is not None)
        found = self._before(read.tag_name, read.value, scan_id, began=True)
        nothing = found.write is None and found.end != "outside"
        # The scan can have stored the tag once more after the read.
        later = (
            found.write is not None
            and read.written_at is not None
            and (found.scan_id, found.write.ordinal) > (read.scan_id, read.written_at)
        )
        return self.behind(read) if nothing or later else found

    def changed_before(self, name: str, scan_id: int) -> int | None:
        """Return the last scan before *scan_id* that left the tag at another value."""
        change = self._last_change(name, scan_id)
        return None if change is None else change.scan_id

    def counted(self, start: Stored, read: Read, write: RungWrite) -> bool:
        """Return whether earlier runs of the same rung are part of the value that it read.

        *start* is the value that the count started from.
        """
        instr = instruction_of(write)
        if read.tag_name in own_state(instr):
            tag_free = getattr(instr, "reset_condition", None) is None
            if not read.value or tag_free:
                return False
        changed = self.changed_before(read.tag_name, read.scan_id)
        if start.end in ("power_on", "before_history"):
            return changed is not None
        return changed is not None and (
            changed > start.scan_id or value_changed(start.value, read.value)
        )

    def unchanged_since(self, name: str, scan_id: int) -> bool:
        return (self.changed_before(name, self.scan_id + 1) or 0) <= scan_id

    def seed(self, name: str, value: Any, before: RungWrite, others: frozenset[RungId]) -> Stored:
        """Return the write that a rung which counts started from.

        Such a rung reads back what it wrote, and repeats itself on every scan.  The value
        that it started from came from one of the rungs *others*, or from outside.
        """
        outside = self._last_outside_write(name, before.scan_id) or 0
        scan_id: int | None = before.scan_id
        last = self._last_write if self._records(name) else self._last_firing
        for _ in range(_SEED_TRIES):
            scan_id = last(name, scan_id, others) if others else None
            if scan_id is None or scan_id < outside:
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
        if outside:
            try:
                value = self.journal(outside).runs[0].view.get_tag(name, value)
            except _TooFar:
                return Stored(name, value, outside, end="limit")
            return Stored(name, value, outside, end="outside")
        return self._before(name, value, 1)


class TrialScan:
    """The scan after a state, stepped on a throwaway copy of the PLC.

    A dump holds no clock, scan counter or date.  The scan made those up, so a rung that
    depends on one can do something else on the PLC.  What such a rung may write is unsure
    from there on.  For those tags, the dump's own value counts and not the scan's.  A tag that
    a later rung may write again had another value at that point, and nothing shows which.
    """

    from_tags = True

    def __init__(
        self,
        scan_id: int,
        journal: ScanRungWriteProjection,
        tags: Mapping[str, Any],
        *,
        has_clocks: bool,
        calls: Callable[[str], Iterable[str]],
        is_power_on_value: Callable[[str], bool],
    ) -> None:
        self.scan_id = scan_id
        self._journal = journal
        self._tags = tags
        self._is_power_on_value = is_power_on_value
        self._missing = frozenset() if has_clocks else NOT_IN_A_DUMP
        self._calls = calls
        #: The runs that depend on what the dump lacks.
        self._depends: set[int] = set()
        #: For each run, the tags that are unsure there.
        self._unsure_at: dict[int, frozenset[str]] = {}
        #: The tags that are unsure at the end of the scan.
        self._unsure: frozenset[str] = frozenset()
        #: The place of each run, and of the last run that may write each tag.
        self._place: dict[int, int] = {}
        self._last_place: dict[str, int] = {}
        if any(read.occurrence.name in self._missing for read in journal.reads):
            for place, run in enumerate(journal.runs):
                self._place[id(run)] = place
                self._last_place.update(dict.fromkeys(self._may_write(run), place))
                self._follow_unsure(run)

    def _follow_unsure(self, run: RungRun) -> None:
        parent = self._journal.parent_run(run)
        names = {read.occurrence.name for read in self._journal.reads_for_run(run)}
        self._unsure_at[id(run)] = self._unsure
        if names & (self._missing | self._unsure) or id(parent) in self._depends:
            self._depends.add(id(run))
            self._unsure |= self._may_write(run)
        else:
            self._unsure -= {w.transition.tag_name for w in self._journal.writes_for_run(run)}

    def _may_write(self, run: RungRun) -> set[str]:
        written = {write.transition.tag_name for write in self._journal.writes_for_run(run)}
        for instr in run.rung._instructions:
            written |= {tag.name for tag in instruction_written_tags(instr)}
            for dest in instruction_write_targets(instr):
                written.update(aimed_at(dest, run.view))
            if isinstance(instr, CallInstruction):
                written.update(self._calls(instr.subroutine_name))
        return written

    def journal(self, _scan_id: int) -> ScanRungWriteProjection:
        return self._journal

    def last_journal(self) -> ScanRungWriteProjection:
        return self._journal

    def get_tag(self, run: RungRun, view: Any, name: str, default: Any = None) -> Any:
        """Return what a contact read, or the dump's value if the scan may have it wrong."""
        if self.is_unsure(run, name):
            return self._tags.get(name, default)
        return view.get_tag(name, default)

    def seen(self, run: RungRun, read: Read) -> Read:
        """Return *read* with what the dump says of it.

        The scan moves a count on, and the reader sees the count in the dump.
        """
        name = read.tag_name
        unsure = self.is_unsure(run, name)
        write = self._journal.final_write(name)
        instr = None if write is None else instruction_of(write)
        value = (
            self._tags.get(name, read.value) if unsure or name in own_state(instr) else read.value
        )
        return replace(read, value=value, known=not self.is_missing(run, name), unsure=unsure)

    def is_missing(self, run: RungRun, name: str) -> bool:
        """Return whether nothing shows the value that a run read."""
        return name in self._missing or (
            self.is_unsure(run, name) and self._last_place.get(name, -1) >= self._place[id(run)]
        )

    def is_unsure(self, run: RungRun, name: str) -> bool:
        return name in self._unsure_at.get(id(run), ())

    def state(self, run: RungRun, *, callers: bool = False) -> bool | None:
        """Return whether a rung is on, or None when that depends on what the dump lacks.

        With *callers*, only the rungs that call its subroutine count.
        """
        rows = list(rows_of(self._journal, run))[callers:]
        states = [_is_on(self, row) for row in rows]
        return False if False in states else None if None in states else True

    def present(self, name: str, value: Any) -> Stored:
        """Return the write that leaves the tag at its value.

        A tag that no rung writes keeps its value.
        """
        stored = Stored(name, value, self.scan_id)
        if name in self._unsure:
            return self._present_if_unsure(stored)
        write = self._journal.final_write(name)
        if write is None:
            return replace(stored, end="power_on" if self._is_power_on_value(name) else "kept")
        if value_changed(write.transition.to_value, value):
            return replace(stored, value=write.transition.to_value, write=write, end="changing")
        return replace(stored, write=write)

    def _present_if_unsure(self, stored: Stored) -> Stored:
        for run in reversed(self._journal.runs):
            if stored.tag_name not in self._may_write(run):
                continue
            state = self.state(run) if id(run) in self._depends else run.enabled
            writes = [
                write
                for write in self._journal.writes_for_run(run)
                if write.transition.tag_name == stored.tag_name
            ]
            reads = operands(self._journal, writes[-1]) if writes else []
            if writes and was_reset(writes[-1], reads):
                state = True
            is_out = bool(writes) and isinstance(instruction_of(writes[-1]), OutInstruction)
            if state is False and not is_out and (run.enabled or not writes):
                continue
            # An out() stores the state of its rung, but only when its subroutine is called.
            called = self.state(run, callers=True) if is_out else True
            if called is False:
                continue
            made = state if is_out else writes[-1].transition.to_value if writes else None
            if not writes:
                made = self._constant(run, stored.tag_name)
            differs = made is not None and value_changed(made, stored.value)
            if differs and state is None:
                # The dump shows that the rung did not store its value.
                continue
            if differs or not writes or called is None or (state is None and not is_out):
                break
            sure = state is not None and not any(
                self.is_missing(run, read.tag_name) or self.is_unsure(run, read.tag_name)
                for read in reads
            )
            return replace(stored, write=writes[-1], end=None if sure else "not_in_dump")
        else:
            return replace(stored, end="kept")
        return replace(stored, end="unsure")

    @staticmethod
    def _constant(run: RungRun, name: str) -> Any:
        """Return the one value that the rung can store in the tag, or None."""
        made = [
            value_from(instr, name)
            for instr in run.rung._instructions
            if instruction_writes_tag(instr, name)
        ]
        return made[0].value if len(made) == 1 and isinstance(made[0], Literal) else None

    def behind(self, read: Read) -> Stored:
        stored = Stored(read.tag_name, read.value, self.scan_id)
        if not read.known:
            return replace(stored, end="not_in_dump")
        if read.written_at is not None and not read.unsure:
            return replace(stored, write=self._journal.write_at_ordinal(read.written_at))
        if read.resolved:
            return replace(stored, end="outside")
        return self.present(read.tag_name, read.value)

    def unchanged_since(self, _name: str, _scan_id: int) -> bool:
        return True

    def seed(self, name: str, value: Any, _before: RungWrite, _others: frozenset[RungId]) -> Stored:
        return Stored(name, value, self.scan_id, end="own_count")


Scans = RecordedScans | TrialScan


def aimed_at(dest: Any, view: Any) -> list[str]:
    """Return the tags that a write through a pointer stores in, with the pointers in *view*."""
    try:
        if isinstance(dest, IndirectBlockRange):
            return [tag.name for tag in dest.resolve_ctx(view).tags()]
        if not isinstance(dest, (IndirectRef, IndirectExprRef)):
            return []
        element = dest.block._element_or_none(dest.address_ctx(view))
    except (ArithmeticError, IndexError, TypeError, ValueError):
        # The pointer aims outside the block, so the write stores nothing.
        return []
    return [] if element is None else [element.name]


def value_from(instr: Any, name: str) -> Any:
    """Return what *instr* stores in the tag, as far as the program alone shows."""
    from pyrung.core.analysis.crossings import forward
    from pyrung.core.crossing import UNKNOWN, CrossingContext

    # A write through a pointer may store something else in this tag.
    listed = instruction_writes_tag(instr, name)
    return forward(instr, name, CrossingContext()) if listed else UNKNOWN


def instruction_of(write: RungWrite) -> Any:
    """Return the instruction that made the write, or None if the journal does not say."""
    return None if write.instruction is None else write.instruction.instruction


def keeps_its_value(write: RungWrite) -> bool:
    """Return whether the rung is off, and an instruction with a reset stored its value again."""
    instr = instruction_of(write)
    return not write.run.enabled and getattr(instr, "reset_condition", None) is not None


def was_reset(write: RungWrite, reads: Iterable[Read]) -> bool:
    """Return whether the reset of a timer or a counter was on, given what it read."""
    reset = getattr(instruction_of(write), "reset_condition", None)
    return reset is not None and bool(
        reset.evaluate(_Values({read.tag_name: read.value for read in reads}))
    )


def runs_from_zero(write: RungWrite, name: str, writers: Collection[RungId]) -> bool:
    """Return whether *name* is a count that this rung alone starts, from 0 each time.

    That is the count of a timer without a reset.
    """
    instr = instruction_of(write)
    return (
        name in own_state(instr)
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


class _Reader:
    """The view of one contact, which notes each tag that the contact reads.

    The contact itself decides what it reads.  With a pointer, that is an element too.
    """

    def __init__(self, scans: Scans, run: RungRun, view: Any) -> None:
        self._scans = scans
        self._run = run
        self._view = view
        self.names: dict[str, Any] = {}

    def get_tag(self, name: str, default: Any = None) -> Any:
        if isinstance(self._scans, TrialScan):
            value = self._scans.get_tag(self._run, self._view, name, default)
        else:
            value = self._view.get_tag(name, default)
        self.names[name] = value
        return value

    def __getattr__(self, name: str) -> Any:
        return getattr(self._view, name)


_EDGES = (RisingEdgeCondition, FallingEdgeCondition)


@dataclass(frozen=True)
class _Contact:
    view: Any
    names: dict[str, Any]
    #: None when the answer depends on something that a dump does not hold.
    on: bool | None


def _contacts_of(scans: Scans, run: RungRun) -> dict[int, _Contact]:
    tree = run.sp_tree()
    found: dict[int, _Contact] = {}
    for leaf in [] if tree is None else _collect_sp_leaves(tree):
        view = run.condition_view(leaf.condition)
        reader = _Reader(scans, run, view)
        on: bool | None = bool(leaf.condition.evaluate(reader))
        if isinstance(scans, TrialScan):
            if any(scans.is_missing(run, name) for name in reader.names):
                on = None
            elif isinstance(leaf.condition, _EDGES) and any(
                scans.is_unsure(run, name) for name in reader.names
            ):
                # A dump shows a settled PLC, so nothing in it has just turned on or off.
                on = False
        found[id(leaf.condition)] = _Contact(view, reader.names, on)
    return found


def _is_on(scans: Scans, run: RungRun) -> bool | None:
    """Return whether the contacts turn the run on, or None when the dump cannot say."""
    tree = run.sp_tree()
    if tree is None:
        return True
    found = _contacts_of(scans, run)

    def state(missing: bool) -> bool:
        return evaluate_sp(
            tree, lambda each: missing if found[id(each)].on is None else bool(found[id(each)].on)
        )

    return state(True) if state(True) == state(False) else None


def contacts(scans: Scans, scan_id: int, run: RungRun, on: bool | None = None) -> list[Read]:
    """Return the contacts that decided whether *run* was on, as it read them.

    *on* says what the run must have been, for a contact that the dump does not hold.
    """
    tree = run.sp_tree()
    if tree is None:
        return []
    journal = scans.journal(scan_id)
    found = _contacts_of(scans, run)
    state = _is_on(scans, run)
    # A contact that the dump lacks counts only when the others leave the matter open.
    missing = (run.enabled if on is None else on) if state is None else not state
    reads: dict[tuple[str, Any], Read] = {}
    for leaf in attribute(
        tree, lambda each: missing if found[id(each)].on is None else bool(found[id(each)].on)
    ):
        contact = found[id(leaf.condition)]
        row = _row_run(journal, run, contact.view) or run
        edge = None
        if isinstance(leaf.condition, _EDGES):
            edge = "rise" if isinstance(leaf.condition, RisingEdgeCondition) else "fall"
            edge = edge if contact.on else f"no {edge}"
        recorded: dict[str, RungRead] = {}
        for each in journal.reads_for_run(row):
            if each.instruction is None:
                recorded.setdefault(each.occurrence.name, each)
        for name in contact.names:
            if name in recorded:
                read = _read_of(recorded[name], edge)
            else:
                read = _skipped(journal, row, name, contact.view, edge)
            if isinstance(scans, TrialScan):
                read = scans.seen(run, read)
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
