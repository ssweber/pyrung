"""Exact tag-access index over one observed interpreted scan.

The executor owns execution truth.  Its recursive :class:`RungRun` journal
retains every immediate read and write at the point it occurred, including
several writes to one tag inside one instruction and parent/child interleaving.
This module adds lookup indexes and causal ``Transition`` views without
reconstructing, grouping, or otherwise changing that execution order.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pyrung.core._messages import internal_error

from .transition import Transition

if TYPE_CHECKING:
    from pyrung.core.context import RungId
    from pyrung.core.executor import (
        InstructionRun,
        ReadOccurrence,
        RungRun,
        WriteOccurrence,
    )
    from pyrung.core.history import History


@dataclass(frozen=True)
class RungWrite:
    """One exact tag write owned by a dynamic rung/instruction run."""

    scan_id: int
    ordinal: int
    run_order: int
    rung_id: RungId
    run: RungRun = field(compare=False, repr=False)
    instruction: InstructionRun | None = field(compare=False, repr=False)
    transition: Transition


@dataclass(frozen=True)
class RungRead:
    """One exact tag read owned by a dynamic rung/instruction run."""

    scan_id: int
    ordinal: int
    run_order: int
    run: RungRun = field(compare=False, repr=False)
    instruction: InstructionRun | None = field(compare=False, repr=False)
    occurrence: ReadOccurrence = field(compare=False, repr=False)


@dataclass
class ScanRungWriteProjection:
    """Indexed exact accesses and scan boundaries for one replay."""

    scan_id: int
    entry_tags: Mapping[str, Any]
    exit_tags: Mapping[str, Any]
    runs: tuple[RungRun, ...]
    writes: tuple[RungWrite, ...]
    reads: tuple[RungRead, ...]
    _writes_by_run: dict[int, tuple[RungWrite, ...]] = field(init=False, repr=False)
    _writes_by_tag: dict[str, tuple[RungWrite, ...]] = field(init=False, repr=False)
    _reads_by_run: dict[int, tuple[RungRead, ...]] = field(init=False, repr=False)
    _call_invocation_by_run: dict[int, int | None] = field(init=False, repr=False)
    _run_order_by_identity: dict[int, int] = field(init=False, repr=False)
    _parent_order_by_run: dict[int, int | None] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        for kind, accesses in (("read", self.reads), ("write", self.writes)):
            for access in accesses:
                if access.scan_id != self.scan_id:
                    raise ValueError(
                        internal_error(f"{kind} belongs to a different projection scan")
                    )
                if not 0 <= access.run_order < len(self.runs):
                    raise ValueError(internal_error(f"{kind} has no projection-owned run order"))
                if self.runs[access.run_order] is not access.run:
                    raise ValueError(
                        internal_error(f"{kind} run identity does not match its projection order")
                    )

        by_run: dict[int, list[RungWrite]] = {}
        by_tag: dict[str, list[RungWrite]] = {}
        for occurrence in self.writes:
            by_run.setdefault(occurrence.run_order, []).append(occurrence)
            by_tag.setdefault(occurrence.transition.tag_name, []).append(occurrence)
        reads_by_run: dict[int, list[RungRead]] = {}
        for occurrence in self.reads:
            reads_by_run.setdefault(occurrence.run_order, []).append(occurrence)
        self._writes_by_run = {key: tuple(value) for key, value in by_run.items()}
        self._writes_by_tag = {key: tuple(value) for key, value in by_tag.items()}
        self._reads_by_run = {key: tuple(value) for key, value in reads_by_run.items()}
        self._call_invocation_by_run = _dynamic_call_invocations(self.runs)
        self._run_order_by_identity = {id(run): order for order, run in enumerate(self.runs)}
        parent_by_run: dict[int, int | None] = {}
        ancestry: list[int] = []
        for order, run in enumerate(self.runs):
            while ancestry and self.runs[ancestry[-1]].depth >= run.depth:
                ancestry.pop()
            parent_by_run[order] = ancestry[-1] if ancestry else None
            ancestry.append(order)
        self._parent_order_by_run = parent_by_run

    def writes_for_run(self, run: RungRun) -> tuple[RungWrite, ...]:
        """Exact direct writes attributed to this dynamic run."""
        order = self._run_order_by_identity.get(id(run))
        return self._writes_by_run.get(order, ()) if order is not None else ()

    def reads_for_run(self, run: RungRun) -> tuple[RungRead, ...]:
        """Exact direct reads attributed to this dynamic run."""
        order = self._run_order_by_identity.get(id(run))
        return self._reads_by_run.get(order, ()) if order is not None else ()

    def parent_run(self, run: RungRun) -> RungRun | None:
        """Nearest enclosing dynamic run, if this occurrence is nested."""
        run_order = self._run_order_by_identity.get(id(run))
        if run_order is None:
            return None
        parent_order = self._parent_order_by_run[run_order]
        return self.runs[parent_order] if parent_order is not None else None


def build_scan_rung_write_projection(
    history: History,
    scan_id: int,
    runs: tuple[RungRun, ...],
    *,
    entry_tags: Mapping[str, Any] | None = None,
    exit_tags: Mapping[str, Any] | None = None,
) -> ScanRungWriteProjection | None:
    """Index exact replay occurrences against committed scan boundaries."""
    from pyrung.core.executor import ReadOccurrence

    if entry_tags is None or exit_tags is None:
        ids = history.scan_ids()
        try:
            scan_index = ids.index(scan_id)
        except ValueError:
            return None
        if scan_index == 0:
            return None
        entry = history.at(ids[scan_index - 1]).tags
        exit_boundary = history.at(scan_id).tags
    else:
        # Captured boundaries are immutable persistent maps. Retain their
        # structurally shared values instead of copying a full program-sized
        # dictionary for every selected scan.
        entry = entry_tags
        exit_boundary = exit_tags
    writes: list[RungWrite] = []
    reads: list[RungRead] = []
    for run_order, run in enumerate(runs):
        for instruction, occurrence in _direct_accesses(run):
            if occurrence.domain != "tag":
                continue
            if isinstance(occurrence, ReadOccurrence):
                reads.append(
                    RungRead(
                        scan_id=scan_id,
                        ordinal=occurrence.ordinal,
                        run_order=run_order,
                        run=run,
                        instruction=instruction,
                        occurrence=occurrence,
                    )
                )
                continue
            transition = Transition(occurrence.name, scan_id, occurrence.before, occurrence.after)
            writes.append(
                RungWrite(
                    scan_id=scan_id,
                    ordinal=occurrence.ordinal,
                    run_order=run_order,
                    rung_id=run.rung_id,
                    run=run,
                    instruction=instruction,
                    transition=transition,
                )
            )

    writes.sort(key=lambda occurrence: occurrence.ordinal)
    reads.sort(key=lambda occurrence: occurrence.ordinal)

    return ScanRungWriteProjection(
        scan_id=scan_id,
        entry_tags=entry,
        exit_tags=exit_boundary,
        runs=runs,
        writes=tuple(writes),
        reads=tuple(reads),
    )


def _dynamic_call_invocations(runs: tuple[RungRun, ...]) -> dict[int, int | None]:
    """Map each dynamic rung run to its nearest exact CallInstruction run.

    ``caller_rung`` and ``call_stack`` identify a static call site and nested
    route, but one caller instruction body may call the same subroutine twice.
    The immutable recursive execution journal retains those as distinct
    ``InstructionRun`` objects; numbering them in execution order gives this
    projection an exact detached invocation identity.
    """

    from pyrung.core.executor import InstructionRun, LoopIterationRun, RungRun
    from pyrung.core.instruction.control import CallInstruction

    nested: set[int] = set()

    def _collect_nested(body: tuple[object, ...]) -> None:
        for item in body:
            if isinstance(item, RungRun):
                nested.add(id(item))
                _collect_nested(item.body)
            elif isinstance(item, (InstructionRun, LoopIterationRun)):
                _collect_nested(item.body)

    for run in runs:
        _collect_nested(run.body)

    result: dict[int, int | None] = {}
    invocation_ids: dict[int, int] = {}

    def _walk(body: tuple[object, ...], invocation: int | None) -> None:
        for item in body:
            if isinstance(item, RungRun):
                result[id(item)] = invocation
                _walk(item.body, invocation)
            elif isinstance(item, InstructionRun):
                child_invocation = invocation
                if isinstance(item.instruction, CallInstruction):
                    child_invocation = invocation_ids.setdefault(
                        id(item),
                        len(invocation_ids),
                    )
                _walk(item.body, child_invocation)
            elif isinstance(item, LoopIterationRun):
                _walk(item.body, invocation)

    for run in runs:
        if id(run) in nested:
            continue
        result[id(run)] = None
        _walk(run.body, None)
    return result


def _direct_accesses(
    run: RungRun,
) -> Iterator[tuple[InstructionRun | None, ReadOccurrence | WriteOccurrence]]:
    """Yield this rung's own accesses in execution order, stopping at child rungs."""
    from pyrung.core.executor import (
        InstructionRun,
        LoopIterationRun,
        ReadOccurrence,
        RungRun,
        WriteOccurrence,
    )

    def _walk(
        body: tuple[object, ...],
        instruction: InstructionRun | None,
    ) -> Iterator[tuple[InstructionRun | None, ReadOccurrence | WriteOccurrence]]:
        for item in body:
            if isinstance(item, (ReadOccurrence, WriteOccurrence)):
                yield instruction, item
            elif isinstance(item, RungRun):
                continue
            elif isinstance(item, InstructionRun):
                yield from _walk(item.body, item)
            elif isinstance(item, LoopIterationRun):
                yield from _walk(item.body, instruction)

    yield from _walk(run.body, None)
