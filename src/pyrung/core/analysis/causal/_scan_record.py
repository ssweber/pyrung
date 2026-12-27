"""One scan's exact record, as ``why()`` reads it.

The journal of a scan (:class:`ScanRungWriteProjection`) lists what each rung read and wrote,
in order.  The scan is the last one that the PLC ran, or a trial scan that starts from a tag
dump.  When neither can run, the journal is empty.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any

from pyrung.core.analysis.sp_tree import SPLeaf, SPNode, evaluate_sp
from pyrung.core.analysis.write_sites import instruction_write_targets, instruction_written_tags
from pyrung.core.instruction.coils import OutInstruction
from pyrung.core.instruction.control import (
    BreakInstruction,
    CallInstruction,
    ContinueInstruction,
    ReturnInstruction,
)
from pyrung.core.memory_block import IndirectBlockRange, IndirectExprRef, IndirectRef

if TYPE_CHECKING:
    from pyrung.core.context import RungId
    from pyrung.core.executor import RungRun

    from ._rung_writes import RungRead, RungWrite, ScanRungWriteProjection


def _leaves(node: SPNode) -> Iterator[SPLeaf]:
    """Yield each contact of the tree, whether it has power or not."""
    if isinstance(node, SPLeaf):
        yield node
        return
    for child in node.children:
        yield from _leaves(child)


class ScanRecord:
    """What the rungs did in one scan, and the tags after it.

    A *trial* scan starts from the tags of a dump.  *missing* holds each clock, scan counter
    and date that the dump lacks.  The trial scan invents those values, so a rung that reads
    one may behave differently on the PLC.  ``unknown`` holds them and every tag that such a
    rung may write.  The answer does not rely on what the scan did with any of them.

    *system* is a view that knows the system tags, for a rung that the scan did not run.
    """

    def __init__(
        self,
        journal: ScanRungWriteProjection,
        tags: Mapping[str, Any],
        *,
        trial: bool = False,
        missing: frozenset[str] = frozenset(),
        written_by: Callable[..., Iterable[str]] = lambda *_place: (),
        ran: bool = True,
        system: Any = None,
    ) -> None:
        self.journal = journal
        self.tags = tags
        self.trial = trial
        #: False when no scan can run.  The journal is then empty.
        self.ran = ran
        self.system = journal.runs[-1].view if journal.runs else system
        self.missing = missing
        self._written_by = written_by
        self.last_writes = {write.transition.tag_name: write for write in journal.writes}
        self.unknown: set[str] = set(missing)
        # Each early end that depends on an unknown tag, with the first and the last rung that
        # it may skip.
        self._early: dict[int, tuple[RungRun, int, float]] = {}
        if any(read.occurrence.name in missing for read in journal.reads):
            size = 0
            while size != len(self.unknown):
                size = len(self.unknown)
                for run in journal.runs:
                    if self._depends(run):
                        self.unknown |= self._may_write(run)

    def _depends(self, run: RungRun) -> bool:
        """Return whether a tag in ``unknown`` can change what the run does."""
        if any(self._is_unsure(write) for write in self.journal.writes_for_run(run)):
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

    def _rows_of(self, run: RungRun) -> Iterator[RungRun]:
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
        rows = list(self._rows_of(run))
        return self._state(rows, rows)

    def _is_unsure(self, write: RungWrite) -> bool:
        """Return whether an unknown tag decides if the rung stored anything at all.

        An ``out()`` stores a value also when its rung is off, unless a call skips the rung.
        """
        rows = list(self._rows_of(write.run))
        always = isinstance(instruction_of(write), OutInstruction)
        return self._state(rows[1:] if always else rows, rows) is None

    def _state(self, rows: Iterable[RungRun], reached: Iterable[RungRun]) -> bool | None:
        states = [self._power(row) for row in rows]
        if any(self._may_be_skipped(row.rung_id) for row in reached):
            states.append(None)
        return False if False in states else None if None in states else True

    def _may_be_skipped(self, place: RungId) -> bool:
        return any(
            run.rung_id.subroutine == place.subroutine and first <= place.rung_index <= last
            for run, first, last in self._early.values()
        )

    def _power(self, run: RungRun) -> bool | None:
        """Return whether the contacts turn a rung on, or None when the dump cannot say."""
        tree = run.sp_tree()
        if tree is None:
            return True
        found = {
            id(leaf.condition): self.read(leaf.condition, run.condition_view(leaf.condition))[0]
            for leaf in _leaves(tree)
        }
        high = evaluate_sp(tree, lambda each: found[id(each)] is not False)
        low = evaluate_sp(tree, lambda each: found[id(each)] is True)
        return high if high == low else None

    def read(self, condition: Any, view: Any) -> tuple[bool | None, dict[str, Any]]:
        """Return whether a contact passes power on *view*, and each tag that it reads.

        The state is None when it depends on an unknown tag.
        """
        reader = Reader(view)
        on = bool(condition.evaluate(reader))
        return on if self.unknown.isdisjoint(reader.names) else None, reader.names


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


_EARLY_ENDS = (ReturnInstruction, BreakInstruction, ContinueInstruction)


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


def instruction_of(event: RungWrite | RungRead) -> Any:
    """Return the instruction that read or wrote, or None if the journal does not say."""
    return None if event.instruction is None else event.instruction.instruction
