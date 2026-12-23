"""One scan's exact record, as ``why()`` reads it.

The journal of a scan (:class:`ScanRungWriteProjection`) lists what each rung read and wrote,
in order.  A :class:`ScanRecord` answers from it whether a rung was on, which contacts decided
that, and what an instruction read.  The scan is the last one that the PLC ran, or a trial
scan that starts from a tag dump.  When neither can run, the record holds only the tags.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from pyrung.core.analysis.sp_tree import attribute, evaluate_sp
from pyrung.core.analysis.write_sites import instruction_write_targets, instruction_written_tags
from pyrung.core.condition import FallingEdgeCondition, RisingEdgeCondition
from pyrung.core.instruction.advanced import ShiftInstruction
from pyrung.core.instruction.coils import OutInstruction
from pyrung.core.instruction.control import (
    BreakInstruction,
    CallInstruction,
    ContinueInstruction,
    ReturnInstruction,
)
from pyrung.core.instruction.data_transfer import BlockCopyInstruction
from pyrung.core.instruction.out_variants import ToggleInstruction
from pyrung.core.memory_block import IndirectBlockRange, IndirectExprRef, IndirectRef
from pyrung.core.state import value_changed

from .recorded import _row_run
from .support import _collect_sp_leaves

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import RungNode
    from pyrung.core.context import RungId
    from pyrung.core.executor import RungRun
    from pyrung.core.rung import Rung

    from ._rung_writes import RungRead, RungWrite, ScanRungWriteProjection


@dataclass(frozen=True)
class Read:
    """A tag that a rung read, with the value at that point of the scan."""

    tag_name: str
    value: Any
    #: The ordinal of the write that the rung read, or None for the value from before the scan.
    written_at: int | None = None
    #: True when the PLC worked the value out for this read, as it does a system tag.
    resolved: bool = False
    #: For an edge contact, "rise" or "fall", or "no rise" or "no fall" when it is off.
    edge: str | None = None
    #: False when the value depends on a clock that the dump lacks.
    known: bool = True


class ScanRecord:
    """What the rungs did in one scan, and the tags after it.

    A *trial* scan starts from the tags of a dump.  *missing* holds each clock, scan counter
    and date that the dump lacks.  The trial scan invents those values, so a rung that reads
    one may behave differently on the PLC.  ``unknown`` holds them and every tag that such a
    rung may write.  The answer does not rely on what the scan did with any of them.
    """

    def __init__(
        self,
        journal: ScanRungWriteProjection,
        tags: Mapping[str, Any],
        *,
        missing: frozenset[str] = frozenset(),
        written_by: Callable[..., Iterable[str]] = lambda *_place: (),
        ran: bool = True,
    ) -> None:
        self.journal = journal
        self.tags = tags
        #: False when no scan can run.  The journal is then empty.
        self.ran = ran
        self.missing = missing
        self._written_by = written_by
        self._last = {write.transition.tag_name: write for write in journal.writes}
        self.unknown: set[str] = set(missing)
        # Each early end that depends on an unknown tag, with the first and the last rung that
        # it may skip.
        self._early: dict[int, tuple[RungRun, int, float]] = {}
        if any(read.occurrence.name in missing for read in journal.reads):
            size = 0
            while size != len(self.unknown):
                size = len(self.unknown)
                for run in journal.runs:
                    if self.depends(run):
                        self.unknown |= self._may_write(run)

    def depends(self, run: RungRun) -> bool:
        """Return whether a tag in ``unknown`` can change what the run does."""
        if any(self.is_unsure(write) for write in self.journal.writes_for_run(run)):
            return True
        return self.state(run) is None or any(
            read.instruction is not None and read.occurrence.name in self.unknown
            for read in self.journal.reads_for_run(run)
        )

    def _may_write(self, run: RungRun) -> set[str]:
        written = {write.transition.tag_name for write in self.journal.writes_for_run(run)}
        for instr in run.rung._instructions:
            written |= {tag.name for tag in instruction_written_tags(instr)}
            for dest in instruction_write_targets(instr):
                written.update(aimed_at(dest, run.view))
            if isinstance(instr, CallInstruction):
                written.update(self._written_by(instr.subroutine_name))
            if isinstance(instr, _EARLY_ENDS) and self.state(run) is None:
                # The rungs in the body of a loop have the number of the rung that holds it.
                index = run.rung_id.rung_index
                first = index if run.kind == "loop_body" else index + 1
                last = math.inf if isinstance(instr, ReturnInstruction) else index
                self._early[id(run)] = run, first, last
                if run.enabled:
                    # The trial scan skipped these rungs, and the PLC may have run them.
                    written.update(self._written_by(run.rung_id.subroutine, first, last))
        return written

    def last_write(self, name: str) -> RungWrite | None:
        """Return the last write to the tag, or None if no rung stored it in this scan."""
        return self._last.get(name)

    def writes(self, run: RungRun, name: str) -> list[RungWrite]:
        """Return the writes to the tag by one run of a rung."""
        return [w for w in self.journal.writes_for_run(run) if w.transition.tag_name == name]

    def rows_of(self, run: RungRun) -> Iterator[RungRun]:
        """Yield *run*, and then each rung whose ``call()`` led to it.

        A branch hangs from its rung.  Its own run also shows the contacts of that rung.
        """
        yield run
        child, parent = run, self.journal.parent_run(run)
        while parent is not None:
            if child.kind not in ("branch", "loop_body"):
                yield parent
            child, parent = parent, self.journal.parent_run(parent)

    def state(self, run: RungRun) -> bool | None:
        """Return whether a rung was on, or None when that depends on an unknown tag."""
        if not self.unknown:
            return run.enabled
        rows = list(self.rows_of(run))
        return self._state(rows, rows)

    def is_unsure(self, write: RungWrite) -> bool:
        """Return whether an unknown tag decides if the rung stored anything at all.

        An ``out()`` stores a value also when its rung is off, unless a call skips the rung.
        """
        if not self.unknown:
            return False
        rows = list(self.rows_of(write.run))
        always = isinstance(instruction_of(write), OutInstruction)
        return self._state(rows[1:] if always else rows, rows) is None

    def _state(self, rows: Iterable[RungRun], reached: Iterable[RungRun]) -> bool | None:
        states = [_is_on(row.sp_tree(), self._contacts_of(row)) for row in rows]
        if any(self._skipping(row.rung_id) for row in reached):
            states.append(None)
        return False if False in states else None if None in states else True

    def _skipping(self, place: RungId | RungNode) -> list[RungRun]:
        """Return each early end that may have skipped the rung.  A dump does not show it."""
        return [
            run
            for run, first, last in self._early.values()
            if run.rung_id.subroutine == place.subroutine and first <= place.rung_index <= last
        ]

    def early_contacts(self, places: Iterable[RungId | RungNode]) -> list[Read]:
        """Return the contacts of each early end that may skip one of the rungs."""
        ends = [run for place in places for run in self._skipping(place)]
        return list(dict.fromkeys(read for run in ends for read in self.contacts(run, True)))

    def contacts(self, run: RungRun, on: bool | None = None) -> list[Read]:
        """Return the contacts that decided whether *run* was on, as it read them.

        *on* says what the run must have been, for a contact that a dump does not show.
        """
        found = self._contacts_of(run)

        def read(contact: _Contact, name: str) -> Read:
            row = _row_run(self.journal, run, contact.view) or run
            return self._contact_read(row, name, contact)

        return self._decisive(run.sp_tree(), found, run.enabled if on is None else on, read)

    def contacts_now(self, rung: Rung) -> tuple[bool | None, list[Read]]:
        """Return whether the present tags turn a rung on, and the contacts that decide it."""
        # A run knows the system tags, which the PLC works out as a rung reads them.
        system = self.journal.runs[-1].view if self.journal.runs else None
        tree, view = rung.sp_tree(), _Values(self.tags, system)
        found = self._look(tree, lambda _condition: view)
        on = _is_on(tree, found)

        def read(contact: _Contact, name: str) -> Read:
            write = self._last.get(name)
            at = None if write is None else write.ordinal
            return Read(name, contact.names[name], at, _is_system(name), contact.edge)

        return on, self._decisive(tree, found, on is not False, read)

    def _contacts_of(self, run: RungRun) -> dict[int, _Contact]:
        return self._look(run.sp_tree(), run.condition_view)

    def _look(self, tree: Any, view_of: Callable[[Any], Any]) -> dict[int, _Contact]:
        """Evaluate each contact of a rung again, on the view that it was read on."""
        found: dict[int, _Contact] = {}
        for leaf in [] if tree is None else _collect_sp_leaves(tree):
            condition = leaf.condition
            view = view_of(condition)
            reader = Reader(view)
            on: bool | None = bool(condition.evaluate(reader))
            edge = None
            if isinstance(condition, EDGES):
                edge = "rise" if isinstance(condition, RisingEdgeCondition) else "fall"
                edge = edge if on else f"no {edge}"
            if any(name in self.unknown for name in reader.names):
                on = None
            found[id(condition)] = _Contact(view, reader.names, on, edge)
        return found

    def _decisive(
        self,
        tree: Any,
        found: dict[int, _Contact],
        assumed: bool,
        read: Callable[[_Contact, str], Read],
    ) -> list[Read]:
        if tree is None:
            return []
        state = _is_on(tree, found)
        # An unknown contact counts only when the others leave the matter open.
        missing = assumed if state is None else not state
        reads: dict[tuple[str, str], Read] = {}
        for leaf in attribute(tree, lambda each: _or(found[id(each)].on, missing)):
            contact = found[id(leaf.condition)]
            for name in contact.names:
                each = self._seen(read(contact, name))
                reads.setdefault((name, repr(each.value)), each)
        return list(reads.values())

    def _contact_read(self, run: RungRun, name: str, contact: _Contact) -> Read:
        """Return a contact with the write that it read, also when the scan skipped it.

        A rung skips the contacts after the one that decides it.  All of them read the values
        that the rung started from.
        """
        starts_at = min((read.ordinal for read in self.journal.reads_for_run(run)), default=None)
        order = next(i for i, each in enumerate(self.journal.runs) if each is run)
        value = contact.names[name]
        written: RungWrite | None = None
        for write in self.journal.writes:
            before = write.run_order < order if starts_at is None else write.ordinal < starts_at
            if before and write.transition.tag_name == name:
                written = write
        if written is not None and value_changed(written.transition.to_value, value):
            written = None
        at = None if written is None else written.ordinal
        return Read(name, value, at, _is_system(name), contact.edge)

    def operands(self, write: RungWrite) -> list[Read]:
        """Return what the instruction read to work out the value that it stored in the tag."""
        reads: dict[str, Read] = {}
        for read in self.journal.reads_observed_by_write(write):
            # The timers of the bench are not in the program.
            if not (write.rung_id.subroutine == "plant" and read.occurrence.name.startswith("__")):
                reads.setdefault(read.occurrence.name, _read_of(read))
        instr = instruction_of(write)
        values = {name: read.value for name, read in reads.items()}
        for name in _other_elements(instr, write.transition.tag_name, values):
            reads.pop(name, None)
        return [self._seen(read) for read in reads.values()]

    def instruction_reads(self, run: RungRun, instr: Any) -> list[Read]:
        """Return what *instr* read in a run, whether or not it stored anything."""
        reads = {
            read.occurrence.name: self._seen(_read_of(read))
            for read in self.journal.reads_for_run(run)
            if read.instruction is not None and read.instruction.instruction is instr
        }
        return list(reads.values())

    def _seen(self, read: Read) -> Read:
        """Return *read* with the value that the reader sees for it.

        A timer or a counter moves its count on in the scan.  The reader sees the count in
        the tags.
        """
        name = read.tag_name
        if name in self.missing:
            return replace(read, value=None, known=False)
        write, unknown = self._last.get(name), name in self.unknown
        if unknown or (write is not None and name in own_state(instruction_of(write))):
            read = replace(read, value=self.tags.get(name, read.value))
        return replace(read, known=not unknown)


@dataclass(frozen=True)
class _Contact:
    view: Any
    #: Each tag that the contact reads, with its value.
    names: Mapping[str, Any]
    #: None when a dump does not show it.
    on: bool | None
    edge: str | None


class Reader:
    """The view of one contact, which notes each tag that the contact reads.

    The contact itself decides what it reads.  With a pointer, that is an element too.
    """

    def __init__(self, view: Any) -> None:
        self._view = view
        self.names: dict[str, Any] = {}

    def get_tag(self, name: str, default: Any = None) -> Any:
        self.names[name] = self._view.get_tag(name, default)
        return self.names[name]

    def __getattr__(self, name: str) -> Any:
        return getattr(self._view, name)


class _Values:
    """A view of tag values.  *others* is the view that knows any other tag."""

    def __init__(self, values: Mapping[str, Any], others: Any = None) -> None:
        self._values = values
        self._others = others

    def get_tag(self, name: str, default: Any = None) -> Any:
        if name in self._values or self._others is None:
            return self._values.get(name, default)
        return self._others.get_tag(name, default)

    def get_memory(self, _key: str, default: Any = None) -> Any:
        return default


EDGES = (RisingEdgeCondition, FallingEdgeCondition)
_EARLY_ENDS = (ReturnInstruction, BreakInstruction, ContinueInstruction)


def _is_system(name: str) -> bool:
    return name.startswith(("sys.", "rtc."))


def _or(on: bool | None, missing: bool) -> bool:
    return missing if on is None else on


def _is_on(tree: Any, found: dict[int, _Contact]) -> bool | None:
    """Return whether the contacts turn a rung on, or None when the dump cannot say."""
    if tree is None:
        return True
    high, low = (
        evaluate_sp(tree, lambda each, missing=missing: _or(found[id(each)].on, missing))
        for missing in (True, False)
    )
    return high if high == low else None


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


def instruction_of(write: RungWrite) -> Any:
    """Return the instruction that made the write, or None if the journal does not say."""
    return None if write.instruction is None else write.instruction.instruction


def reset_is_on(instr: Any, reads: Iterable[Read]) -> bool:
    """Return whether the reset of a timer or a counter was on, given what it read."""
    reset = getattr(instr, "reset_condition", None)
    values = _Values({read.tag_name: read.value for read in reads})
    return reset is not None and bool(reset.evaluate(values))


def _read_of(read: RungRead) -> Read:
    source = read.occurrence.source
    return Read(
        read.occurrence.name,
        read.occurrence.value,
        None if isinstance(source, str) else source.ordinal,
        source == "resolved",
    )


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
    """Return the tags in which a timer, a counter or a drum keeps its own state.

    A ``toggle()`` is none of these.  It acts on an edge, and does nothing in between.
    """
    from pyrung.core.analysis.pdg import _extract_tag_names

    if isinstance(instr, ToggleInstruction):
        return set()
    fields = getattr(type(instr), "_exclusive_fields", ())
    return set().union(*(_extract_tag_names(getattr(instr, each, None), {}) for each in fields))


def own_memory(instr: Any) -> set[str]:
    """Return every tag that a timer, a counter or a drum writes, or an empty set for others."""
    state = own_state(instr)
    return state | {tag.name for tag in instruction_written_tags(instr)} if state else state
