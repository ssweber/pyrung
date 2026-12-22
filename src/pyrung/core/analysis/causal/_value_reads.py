"""The tags that a rung read to store a value, worked out from a snapshot.

``cause()`` and ``why()`` start from the same rule.  The reads that explain a value are the
operands that the writing instruction declares in ``_reads``, plus the pointer of its
destination.  A pointer adds the element it picks.  ``cause()`` sees which of them the
instruction read in a recorded scan.  ``why()`` has no recorded scan, so this module reads
the operands from the snapshot, with the same functions that the instruction calls.

The snapshot shows each source as it is now.  A source that may have changed since the
write is marked uncertain.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pyrung.core.condition import FallingEdgeCondition, RisingEdgeCondition
from pyrung.core.instruction.advanced import ShiftInstruction
from pyrung.core.instruction.calc import CalcInstruction
from pyrung.core.instruction.coils import LatchInstruction, OutInstruction
from pyrung.core.instruction.control import ForLoopInstruction
from pyrung.core.instruction.data_transfer import (
    BlockCopyInstruction,
    CopyInstruction,
    FillInstruction,
)
from pyrung.core.instruction.packing import (
    PackBitsInstruction,
    PackTextInstruction,
    PackWordsInstruction,
    UnpackToBitsInstruction,
    UnpackToWordsInstruction,
)
from pyrung.core.instruction.resolvers import resolve_block_range_ctx, resolve_tag_or_value_ctx
from pyrung.core.memory_block import (
    BlockRange,
    IndirectBlockRange,
    IndirectExprRef,
    IndirectRef,
)
from pyrung.core.state import value_changed

from .models import ValueRead
from .support import _collect_sp_leaves, _HistoricalView

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph
    from pyrung.core.program import Program
    from pyrung.core.rung import Rung
    from pyrung.core.state import SystemState

_POINTED = (IndirectRef, IndirectExprRef, IndirectBlockRange)

#: The instructions whose result depends only on the tags they read.
_REPEATABLE = (
    BlockCopyInstruction,
    CalcInstruction,
    CopyInstruction,
    FillInstruction,
    LatchInstruction,
    OutInstruction,
    PackBitsInstruction,
    PackTextInstruction,
    PackWordsInstruction,
    UnpackToBitsInstruction,
    UnpackToWordsInstruction,
)

_UNKNOWN: Any = object()


@dataclass(frozen=True)
class _Writer:
    """An instruction of a rung that may write a tag."""

    instr: Any
    #: The item of the rung that holds *instr*: itself, or the outermost loop around it.
    item: Any
    #: The instructions that run after *instr* in the same rung.  In a loop, that is the
    #: whole loop, because the body runs again.
    later: tuple[Any, ...]


def _flat(item: Any) -> Iterator[Any]:
    """Yield *item*, and every instruction in its body when it is a loop."""
    yield item
    if isinstance(item, ForLoopInstruction):
        for child in item.instructions:
            yield from _flat(child)


def _written_names(instr: Any) -> set[str]:
    from pyrung.core.analysis.pdg import _extract_instruction_writes

    return _extract_instruction_writes(instr, {})[0]


def writing_instructions(
    rung: Rung, tag_name: str, reaches: Callable[[Any], bool] | None = None
) -> list[_Writer]:
    """Return the instructions of *rung* that may have stored the value it left in the tag.

    An instruction that writes the tag every time the rung runs replaces the writes above
    it.  So the list starts at the last one of those.

    *reaches* takes a block and says whether the rung's write through a pointer into it
    may store into the tag.  The caller passes it for a rung that writes the tag only
    through such a pointer.
    """
    from pyrung.core.analysis.pdg import _extract_instruction_writes
    from pyrung.core.analysis.write_sites import instruction_write_targets

    def writes(instr: Any) -> bool:
        written, _reads, faults = _extract_instruction_writes(instr, {})
        if tag_name in written or tag_name in faults:
            return True
        return reaches is not None and any(
            isinstance(dest, _POINTED) and reaches(dest.block)
            for dest in instruction_write_targets(instr)
        )

    found: list[_Writer] = []
    items = list(rung._instructions)
    for position, item in enumerate(items):
        for instr in _flat(item):
            if not writes(instr):
                continue
            first_later = position if item is not instr else position + 1
            later = tuple(child for after in items[first_later:] for child in _flat(after))
            writer = _Writer(instr, item, later)
            if _always_stores(writer, tag_name):
                found.clear()
            found.append(writer)
    return found


def _always_stores(writer: _Writer, tag_name: str) -> bool:
    """Return whether *writer* stores into the tag whenever its rung is on.

    A one-shot, a loop that may run no iteration, a pointer and a text that is not a
    number can each skip the write.
    """
    from pyrung.core.analysis.pdg import _extract_write_targets
    from pyrung.core.analysis.prove.passes import _writes_run_when_powered
    from pyrung.core.analysis.write_sites import write_targets_by_certainty

    sure, _may = write_targets_by_certainty(writer.instr, reads_in_block=True)
    return any(
        tag_name in _extract_write_targets(target, {})[0] for target in sure
    ) and _writes_run_when_powered([writer.item], tag_name)


class _ReadRecorder(_HistoricalView):
    """A view of the snapshot that notes each tag an operand reads, with its value."""

    __slots__ = ("reads", "failed", "_inferred")

    def __init__(self, state: SystemState, inferred: Mapping[str, Any]) -> None:
        super().__init__(state)
        self.reads: dict[str, Any] = {}
        # True when an operand could not be read, such as an element outside its block.
        self.failed = False
        self._inferred = inferred

    def get_tag(self, name: str, default: Any = None) -> Any:
        value = super().get_tag(name, self._inferred.get(name))
        if value is None and name.startswith(("sys.", "rtc.")):
            # The PLC works out a system tag when a rung reads it.  The snapshot lacks it.
            self.reads.setdefault(name, None)
            return default
        value = default if value is None else value
        self.reads[name] = value
        return value

    def read(self, operand: Any) -> None:
        """Read *operand* as the instruction that holds it does."""
        try:
            if isinstance(operand, (BlockRange, IndirectBlockRange)):
                for tag in self.range_tags(operand):
                    self.get_tag(tag.name, tag.default)
            else:
                resolve_tag_or_value_ctx(operand, self)  # ty: ignore[invalid-argument-type]
        except (ArithmeticError, IndexError, TypeError, ValueError):
            self.failed = True

    def range_tags(self, span: Any) -> list[Any]:
        """Return the tags of a range, reading only the pointers that set its ends."""
        return resolve_block_range_ctx(span, self).tags()  # ty: ignore[invalid-argument-type]

    def aims_at(self, dest: Any) -> set[str]:
        """Return the tags that a destination with a pointer picks."""
        try:
            if isinstance(dest, IndirectBlockRange):
                return {tag.name for tag in self.range_tags(dest)}
            return {dest.resolve_ctx(self).name}
        except (ArithmeticError, IndexError, TypeError, ValueError):
            return set()


def _aligned_reads(instr: Any, tag_name: str, view: _ReadRecorder) -> bool:
    """Read only the source element that lands in the tag.  Return False if none is known.

    A Block Copy stores each source element in the destination element at the same
    position.  A shift moves each bit from the one before it.
    """
    from pyrung.core.instruction.operands import operand_object

    try:
        if isinstance(instr, BlockCopyInstruction):
            dest = view.range_tags(operand_object(instr.dest))
            source = view.range_tags(operand_object(instr.source))
            shift = 0
        elif isinstance(instr, ShiftInstruction):
            dest = source = view.range_tags(operand_object(instr.bit_range))
            shift = 1
        else:
            return False
    except (IndexError, TypeError, ValueError):
        return False
    names = [tag.name for tag in dest]
    if tag_name not in names or len(source) != len(dest):
        return False
    position = names.index(tag_name) - shift
    if position >= 0:
        view.get_tag(source[position].name, source[position].default)
    return True


@dataclass(frozen=True)
class Stored:
    """How one rung stored a tag."""

    instr: Any
    reads: tuple[ValueRead, ...] = ()
    #: The reads to walk back from.
    followed: tuple[ValueRead, ...] = ()
    #: False when the pointer of the rung's write picks another tag now.
    aimed: bool = True


class ValueReads:
    """Finds what each rung read to store a tag, on one snapshot."""

    def __init__(
        self,
        *,
        state: SystemState,
        pdg: ProgramGraph,
        program: Program | None,
        inferred: Mapping[str, Any],
        forces: Mapping[str, Any],
        resolve: Callable[[int], Rung],
        conducts: Callable[[int], bool],
    ) -> None:
        self._state = state
        self._forces = forces
        self._resolve = resolve
        self._pdg = pdg
        self._program = program
        self._inferred = inferred
        self._conducts = conducts
        self._view = _HistoricalView(state)
        self._runs: dict[int, bool] = {}
        self._entered: dict[str, bool] = {}
        self._ends: dict[str | None, float] = {}
        self._always_run: frozenset[str] | None = None

    def stored(
        self,
        node_idx: int,
        rung: Rung,
        tag_name: str,
        value: Any,
        reaches: Callable[[Any], bool] | None = None,
        *,
        uncertain: bool = False,
        overwritten: bool = False,
    ) -> Stored:
        """Return the reads behind the *value* that *rung* stored in the tag.

        Each read is uncertain when its source may have changed since the write:

        - The rung is off now, or a subroutine call or an ``end_early()`` skips it.
        - The instruction can run without writing, as a one-shot does.
        - The pointer of the write picks another tag now.
        - Another write to the source runs later in the scan.
        - With these sources the rung would store another value.

        *uncertain* marks a rung that may have stored elsewhere.  *overwritten* marks one
        that stored another value, which a later rung replaced.
        """
        from pyrung.core.analysis.write_sites import reads_through_pointer

        writers = writing_instructions(rung, tag_name, reaches)
        if not writers:
            return Stored(None)
        view = _ReadRecorder(self._state, self._inferred)
        stale = uncertain or len(writers) > 1 or not self.runs(node_idx)
        aimed = False
        pointed = False
        flag_only = True
        moved: set[str] = set()
        kept: set[str] = set()
        for writer in writers:
            known = set(view.reads)
            hit, dest_pointed = self._read_operands(writer, tag_name, rung, view)
            aimed = aimed or hit
            pointed = pointed or dest_pointed or reads_through_pointer(writer.instr)
            stale = stale or not (
                hit and not getattr(writer.instr, "_oneshot", False) and writer.item is writer.instr
                if dest_pointed
                else _always_stores(writer, tag_name)
            )
            names = set(view.reads) - known
            later = set().union(*(_written_names(instr) for instr in writer.later), ())
            moved |= {name for name in names if self._moved(name, node_idx, later)}
            own = _written_names(writer.instr)
            flag_only = flag_only and not (tag_name in own or reaches is not None)
            if writer.item is not writer.instr:
                own.add(writer.item.idx_tag.name)
            others = set().union(
                *(
                    _written_names(instr)
                    for item in rung._instructions
                    for instr in _flat(item)
                    if instr is not writer.instr and instr is not writer.item
                ),
                (),
            )
            # The instruction's own accumulator or step has no source but this rung.
            kept |= {
                name
                for name in own & names
                if name not in others and self._pdg.writers_of.get(name, frozenset()) <= {node_idx}
            }
        # A pointer that moved picked another element at the write.
        stale = stale or view.failed or (pointed and bool(moved - {tag_name}))
        discarded = overwritten or tag_name in self._forces
        if not (stale or moved or discarded or tag_name in view.reads):
            stale = self.stores_another(rung, tag_name, value)
        reads: list[ValueRead] = []
        for name, value in view.reads.items():
            if name == tag_name:
                # The write replaced the value it read.
                reads.append(ValueRead(name, None))
            elif not self._is_named_constant(name):
                reads.append(ValueRead(name, value, uncertain=stale or name in moved))
        # Many rungs can set a fault flag, and the snapshot cannot say which one did.  The walk
        # follows the operands only when the flag has one possible writer.
        followed = (
            ()
            if flag_only and len(self._pdg.writers_of.get(tag_name, ())) > 1
            else tuple(r for r in reads if r.tag_name != tag_name and r.tag_name not in kept)
        )
        return Stored(writers[-1].instr, tuple(reads), followed, aimed)

    def _read_operands(
        self, writer: _Writer, tag_name: str, rung: Rung, view: _ReadRecorder
    ) -> tuple[bool, bool]:
        """Read the operands of *writer* through *view*.

        Return whether the write picks the tag now, and whether a pointer picks its target.
        """
        from pyrung.core.analysis.pdg import (
            _extract_tag_names,
            _extract_write_targets,
            _rung_condition_reads,
        )
        from pyrung.core.analysis.write_sites import (
            _iter_target_leaves,
            instruction_write_targets,
        )

        instr = writer.instr
        cls = type(instr)
        if not _aligned_reads(instr, tag_name, view):
            for field_name in cls._reads:
                for operand in _iter_target_leaves(getattr(instr, field_name, None)):
                    view.read(operand)
        hit = False
        dest_pointed = False
        for dest in instruction_write_targets(instr):
            if isinstance(dest, _POINTED):
                dest_pointed = True
                hit = hit or tag_name in view.aims_at(dest)
            else:
                hit = hit or tag_name in _extract_write_targets(dest, {})[0]
        if writer.item is not instr:
            view.read(next(_iter_target_leaves(writer.item.count), None))

        def note(field_names: Iterable[str], skip: Iterable[str]) -> None:
            refs: dict[str, Any] = {}
            names: set[str] = set()
            for field_name in field_names:
                names |= _extract_tag_names(getattr(instr, field_name, None), refs)
            for name in sorted(names.difference(skip, view.reads)):
                view.get_tag(name, refs[name].default)

        # A timer or counter compares its accumulator with the preset.  A counter, a drum
        # and a shift also read contacts of their own, such as a reset.
        note(cls._exclusive_fields, (tag_name,))
        note(cls._conditions, _rung_condition_reads(rung, {}))
        return hit, dest_pointed

    def _is_named_constant(self, name: str) -> bool:
        """Return whether the tag is a constant with a name, which explains no more than 5 does."""
        tag = self._pdg.tags.get(name)
        return tag is not None and tag.readonly and not name.startswith(("sys.", "rtc."))

    def _moved(self, name: str, node_idx: int, later: set[str]) -> bool:
        """Return whether a write to the tag runs after the rung at *node_idx* read it.

        *later* holds the tags that the same rung writes after the read.
        """
        return name in later or any(
            self._writes_now(writer, name) for writer in self._writers_after(name, node_idx)
        )

    def _writers_after(self, name: str, node_idx: int) -> set[int]:
        """Return the other rungs that may write the tag after *node_idx* read it."""
        chain = self._pdg.def_use_chains.get(name, ())
        read_at = max(
            (
                position
                for position, version in enumerate(chain)
                if version.defined_at == node_idx or node_idx in version.read_by
            ),
            default=-1,
        )
        writers = {version.defined_at for version in chain[read_at + 1 :]}
        writers |= self._pdg.unlisted_writers_of(name)
        return {writer for writer in writers if writer not in (None, node_idx)}

    def _writes_now(self, node_idx: int, name: str) -> bool:
        """Return whether the rung writes the tag this scan.

        An ``out()`` and a timer write with their rung off too.
        """
        return self.runs(node_idx) or (
            self._reached(node_idx)
            and any(
                not writer.instr.INERT_WHEN_DISABLED
                for writer in writing_instructions(self._resolve(node_idx), name)
            )
        )

    def runs(self, node_idx: int) -> bool:
        """Return whether the rung runs with its contacts on, as the snapshot stands."""
        found = self._runs.get(node_idx)
        if found is None:
            found = self._conducts(node_idx) and self._reached(node_idx)
            self._runs[node_idx] = found
        return found

    def _reached(self, node_idx: int) -> bool:
        """Return whether no early end and no missing call keeps the scan from the rung."""
        if self._program is None:
            return True
        node = self._pdg.rung_nodes[node_idx]
        return node.rung_index <= self._last_reached(node.subroutine) and (
            node.subroutine is None or self._subroutine_runs(node.subroutine)
        )

    def _last_reached(self, subroutine: str | None) -> float:
        """Return the index of the rung where a return ends the main program or a subroutine."""
        from pyrung.core.analysis.return_guards import _return_guard_exprs_in_rung

        found = self._ends.get(subroutine)
        if found is None:
            assert self._program is not None
            rungs = (
                self._program.rungs
                if subroutine is None
                else self._program.subroutines.get(subroutine, [])
            )
            ends = (
                index
                for index, rung in enumerate(rungs)
                if not self._guards_hold(_return_guard_exprs_in_rung(rung))
            )
            found = self._ends[subroutine] = next(ends, float("inf"))
        return found

    def _guards_hold(self, guards: Iterable[Any]) -> bool:
        from pyrung.core.analysis.prove.expr import _eval_expr_from_state

        return all(_eval_expr_from_state(guard, self._state.tags) is True for guard in guards)

    def _subroutine_runs(self, name: str) -> bool:
        from pyrung.core.analysis.return_guards import scope_reach_chains

        if not self._entered:
            assert self._program is not None
            self._entered = {
                sub_name: any(
                    all(condition.evaluate(self._view) for condition in chain.conditions)  # ty: ignore[invalid-argument-type]
                    and self._guards_hold(chain.return_guards)
                    for chain in chains
                )
                for sub_name, chains in scope_reach_chains(self._program, self._pdg).items()
            }
        return self._entered.get(name, False)

    def present_writers(
        self, tag_name: str, value: Any, rungs: Mapping[int, Rung]
    ) -> dict[int, bool]:
        """Return the nodes of *rungs* that can explain the value, each with an overwritten flag.

        The last rung in the scan that always stores a fresh value settles the tag.  It
        counts only if it would store the present value again.

        - A rung above it that runs and would store another value is overwritten.
        - If it stores on every scan, a rung that was off in the last scan did not store
          this value, and the result leaves that rung out.
        """
        position = {
            version.defined_at: index
            for index, version in enumerate(self._pdg.def_use_chains.get(tag_name, ()))
        }
        in_order = sorted((i for i in rungs if i in position), key=lambda i: position[i])
        settled = next(
            (i for i in reversed(in_order) if self._settles(i, rungs[i], tag_name, value)), None
        )
        if settled is None:
            return dict.fromkeys(rungs, False)
        every_scan = self._runs_every_scan(settled, rungs[settled])
        above = in_order[: in_order.index(settled)]

        def left_out(node_idx: int) -> bool:
            return not self._conducts(node_idx) and (
                node_idx in above or self._was_off(node_idx, rungs[node_idx])
            )

        return {
            i: i in above and self.runs(i) and self.stores_another(rung, tag_name, value)
            for i, rung in rungs.items()
            if not (every_scan and left_out(i))
        }

    def _was_off(self, node_idx: int, rung: Rung) -> bool:
        """Return whether a rung that is off now was also off when the scan reached it.

        The snapshot cannot say when a later rung may have changed a contact, or when the
        rung waits for an edge.
        """
        node = self._pdg.rung_nodes[node_idx]
        sp_tree = rung.sp_tree()
        leaves = [] if sp_tree is None else _collect_sp_leaves(sp_tree)
        return not (
            node.own_condition_reads & node.all_writes
            or any(self._writers_after(name, node_idx) for name in node.own_condition_reads)
            or any(
                isinstance(leaf.condition, (RisingEdgeCondition, FallingEdgeCondition))
                for leaf in leaves
            )
        )

    def _settles(self, node_idx: int, rung: Rung, tag_name: str, value: Any) -> bool:
        """Return whether the rung runs, and stores *value* anew whenever it does.

        A rung that reads the tag back, as a counter does, carries an older value on.
        """
        node = self._pdg.rung_nodes[node_idx]
        if not self.runs(node_idx) or tag_name in node.data_reads | node.exclusive_reads:
            return False
        found = writing_instructions(rung, tag_name)
        if len(found) != 1 or not _always_stores(found[0], tag_name):
            return False
        stored = self._would_store(found[0].instr, tag_name)
        return stored is not _UNKNOWN and not value_changed(stored, value)

    def _runs_every_scan(self, node_idx: int, rung: Rung) -> bool:
        """Return whether no contact, call or early end can keep the rung from running."""
        from pyrung.core.analysis.pdg import _always_run_subroutines

        node = self._pdg.rung_nodes[node_idx]
        if node.condition_reads or rung.sp_tree() is not None:
            return False
        if node.subroutine is None:
            return True
        if self._always_run is None:
            self._always_run = _always_run_subroutines(self._pdg)
        return node.subroutine in self._always_run

    def stores_another(self, rung: Rung, tag_name: str, value: Any) -> bool:
        """Return whether the rung, run on the snapshot, would store another value."""
        stored = [
            self._would_store(writer.instr, tag_name)
            for writer in writing_instructions(rung, tag_name)
        ]
        return bool(stored) and all(
            each is not _UNKNOWN and value_changed(each, value) for each in stored
        )

    def _would_store(self, instr: Any, tag_name: str) -> Any:
        """Return what *instr* stores in the tag when it runs on the snapshot.

        Return ``_UNKNOWN`` for an instruction that keeps state, calls a function or sends
        a message, for one that reads a system tag that the snapshot lacks, and for one that
        writes nothing.  The PLC never sees this run.
        """
        from pyrung.core.context import ScanContext

        if not isinstance(instr, _REPEATABLE):
            return _UNKNOWN

        def missing(name: str, _ctx: Any) -> tuple[bool, Any]:
            if name.startswith(("sys.", "rtc.")):
                raise LookupError(name)
            return name in self._inferred, self._inferred.get(name)

        ctx = ScanContext(self._state, resolver=missing)
        try:
            instr.execute(ctx, True)
        except (ArithmeticError, LookupError, TypeError, ValueError):
            return _UNKNOWN
        return ctx._tags_pending.get(tag_name, _UNKNOWN)
