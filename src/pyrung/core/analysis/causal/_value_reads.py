"""The tags that a rung read to store a value.

``why()`` uses this module in two ways.  For a run that a scan journal holds, it picks the
one source element that a Block Copy or a shift stored in the tag.  With no such run, it
reads the operands from the snapshot, with the same functions that the instruction calls.
The snapshot shows each source as it is at the end of the scan.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pyrung.core.condition import FallingEdgeCondition, RisingEdgeCondition
from pyrung.core.instruction.advanced import ShiftInstruction
from pyrung.core.instruction.control import ForLoopInstruction
from pyrung.core.instruction.data_transfer import BlockCopyInstruction
from pyrung.core.instruction.resolvers import resolve_block_range_ctx, resolve_tag_or_value_ctx
from pyrung.core.memory_block import (
    BlockRange,
    IndirectBlockRange,
    IndirectExprRef,
    IndirectRef,
)

from .support import _collect_sp_leaves

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph
    from pyrung.core.program import Program
    from pyrung.core.rung import Rung

_POINTED = (IndirectRef, IndirectExprRef, IndirectBlockRange)


@dataclass(frozen=True)
class _Writer:
    """An instruction of a rung that may write a tag."""

    instr: Any
    #: The item of the rung that holds *instr*: itself, or the outermost loop around it.
    item: Any


def _flat(item: Any) -> Iterator[Any]:
    """Yield *item*, and every instruction in its body when it is a loop."""
    yield item
    if isinstance(item, ForLoopInstruction):
        for child in item.instructions:
            yield from _flat(child)


def flat_instructions(rung: Rung) -> Iterator[Any]:
    """Yield every instruction of *rung*, with those inside its loops."""
    for item in rung._instructions:
        yield from _flat(item)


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
    for item in rung._instructions:
        for instr in _flat(item):
            if not writes(instr):
                continue
            writer = _Writer(instr, item)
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


class _ReadRecorder:
    """A view of some tag values that notes each tag an operand reads."""

    def __init__(self, values: Mapping[str, Any]) -> None:
        self._values = values
        self.reads: dict[str, Any] = {}

    def get_tag(self, name: str, default: Any = None) -> Any:
        value = self._values.get(name)
        if value is None and name.startswith(("sys.", "rtc.")):
            # The PLC works out a system tag when a rung reads it.  The snapshot lacks it.
            self.reads.setdefault(name, None)
            return default
        value = default if value is None else value
        self.reads[name] = value
        return value

    def get_memory(self, _key: str, default: Any = None) -> Any:
        return default

    def read(self, operand: Any) -> None:
        """Read *operand* as the instruction that holds it does."""
        try:
            if isinstance(operand, (BlockRange, IndirectBlockRange)):
                for tag in self.range_tags(operand):
                    self.get_tag(tag.name, tag.default)
            else:
                resolve_tag_or_value_ctx(operand, self)  # ty: ignore[invalid-argument-type]
        except (ArithmeticError, IndexError, TypeError, ValueError):
            pass  # The pointer picks no element, so the instruction reads none.

    def range_tags(self, span: Any) -> list[Any]:
        """Return the tags of a range, reading only the pointers that set its ends."""
        return resolve_block_range_ctx(span, self).tags()  # ty: ignore[invalid-argument-type]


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


def other_elements(instr: Any, tag_name: str, values: Mapping[str, Any]) -> set[str]:
    """Return the elements that a Block Copy or a shift read for its other destinations.

    *values* holds what the instruction read.  The set is empty for another instruction.
    """
    from pyrung.core.instruction.operands import operand_object

    view = _ReadRecorder(values)
    if not _aligned_reads(instr, tag_name, view):
        return set()
    source = instr.source if isinstance(instr, BlockCopyInstruction) else instr.bit_range
    elements = {tag.name for tag in view.range_tags(operand_object(source))}
    return elements - set(view.reads)


def kept_state(instr: Any) -> set[str]:
    """Return the tags in which a timer, a counter or a drum keeps its own state."""
    from pyrung.core.analysis.pdg import _extract_tag_names

    fields = getattr(type(instr), "_exclusive_fields", ())
    return set().union(*(_extract_tag_names(getattr(instr, each, None), {}) for each in fields))


def snapshot_reads(
    rung: Rung,
    tag_name: str,
    values: Mapping[str, Any],
    reaches: Callable[[Any], bool] | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Return the instruction of *rung* that writes the tag, and what it would read now."""
    from pyrung.core.analysis.pdg import _extract_tag_names, _rung_condition_reads
    from pyrung.core.analysis.write_sites import _iter_target_leaves, instruction_write_targets

    writers = writing_instructions(rung, tag_name, reaches)
    view = _ReadRecorder(values)

    def note(owner: Any, field_names: Iterable[str], skip: Iterable[str]) -> None:
        refs: dict[str, Any] = {}
        names: set[str] = set()
        for field_name in field_names:
            names |= _extract_tag_names(getattr(owner, field_name, None), refs)
        for name in sorted(names.difference(skip, view.reads)):
            view.get_tag(name, refs[name].default)

    for writer in writers:
        instr = writer.instr
        if not _aligned_reads(instr, tag_name, view):
            for field_name in type(instr)._reads:
                for operand in _iter_target_leaves(getattr(instr, field_name, None)):
                    view.read(operand)
        for dest in instruction_write_targets(instr):
            if isinstance(dest, IndirectRef):
                view.read(dest.pointer)
            elif isinstance(dest, IndirectExprRef):
                view.read(dest.expr)
            elif isinstance(dest, IndirectBlockRange):
                view.read(dest.start_expr)
                view.read(dest.end_expr)
        if writer.item is not instr:
            view.read(next(_iter_target_leaves(writer.item.count), None))
        # A timer or counter compares its accumulator with the preset.  A counter, a drum
        # and a shift also read contacts of their own, such as a reset.
        note(instr, type(instr)._exclusive_fields, (tag_name,))
        note(instr, type(instr)._conditions, _rung_condition_reads(rung, {}))
    return (writers[-1].instr if writers else None), view.reads


class SnapshotProof:
    """Says whether a snapshot alone proves what a rung read.

    The proof needs a rung that ran in the last scan, and tags that nothing wrote after the
    rung read them.  Anything else is unknown.
    """

    def __init__(self, pdg: ProgramGraph, program: Program | None) -> None:
        from pyrung.core.analysis.return_guards import _return_guard_exprs_in_rung

        self._pdg = pdg
        # An early end can skip any rung below it.
        self._may_end = program is not None and any(
            _return_guard_exprs_in_rung(rung) for rung in program.rungs
        )

    def ran(self, node_idx: int, rung: Rung) -> bool:
        """Return whether the scan solved the rung, with contacts that still read the same."""
        node = self._pdg.rung_nodes[node_idx]
        sp_tree = rung.sp_tree()
        leaves = [] if sp_tree is None else _collect_sp_leaves(sp_tree)
        return (
            node.subroutine is None
            and not self._may_end
            and not any(
                isinstance(leaf.condition, (RisingEdgeCondition, FallingEdgeCondition))
                for leaf in leaves
            )
            and all(self.settled(name, node_idx) for name in node.condition_reads)
        )

    def is_last_writer(self, node_idx: int, rung: Rung, tag_name: str) -> bool:
        """Return whether the rung settles the tag whenever it is on."""
        writers = writing_instructions(rung, tag_name)
        return (
            len(writers) == 1
            and _always_stores(writers[0], tag_name)
            and self.settled(tag_name, node_idx, own_write=True)
        )

    def settled(self, name: str, node_idx: int, *, own_write: bool = False) -> bool:
        """Return whether no rung can have written the tag after the rung at *node_idx* read it."""
        if name.startswith(("sys.", "rtc.")):
            return False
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
        node = self._pdg.rung_nodes[node_idx]
        for index in self._pdg.unlisted_writers_of(name):
            writer = self._pdg.rung_nodes[index]
            if writer.subroutine is not None or writer.rung_index >= node.rung_index:
                writers.add(index)
        writers.discard(None)
        if own_write:
            writers.discard(node_idx)
        elif node_idx in self._pdg.writers_of.get(name, frozenset()):
            return False
        return not writers
