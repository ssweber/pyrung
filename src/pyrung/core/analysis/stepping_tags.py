"""The tags that step through values as the program runs, such as a step number."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, assert_never

from pyrung.core.analysis.affine import extract_forward_affine as _extract_forward_affine
from pyrung.core.analysis.affine import extract_forward_offset as _extract_forward_offset
from pyrung.core.analysis.operand_values import value_tag_name
from pyrung.core.analysis.produced_domains import (
    _declared_domain,
    _literal_write_values,
    written_names,
)
from pyrung.core.instruction.operands import ConstArg, ExprArg, PointerArg, TagArg, Value
from pyrung.core.memory_block import IndirectRef

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph
    from pyrung.core.program import Program


def _expr_reads_tag(expr: Any, tag_name: str) -> bool:
    """Return True when *expr* references *tag_name* anywhere in the tree.

    Uses the PDG's own read walker, so every expression shape (range sums and
    aggregates, math and shift functions, indirect refs) counts exactly as the
    PDG counts it.
    """
    from pyrung.core.analysis.pdg import _extract_tag_names

    return tag_name in _extract_tag_names(expr, {})


def _hop_affine_index(
    idx_tag: str,
    writer_instrs: dict[str, list[Any]],
) -> tuple[str, int, int | float]:
    """Follow a single-writer bijective ``copy`` / ``math(src ± k)`` pointer back
    to its root register, tracking the address-as-a-function-of-root transform.

    A scratch pointer is often computed from the real driver
    (``math(StateRequested + 150, JumpIdx)``); the scratch itself never steps, so
    the coupling must reach the root.  Only bijective affine hops (scale ∈ {1, -1})
    are followed — they preserve "cycles through values", so the root steps iff
    the pointer does.  Returns ``(root, scale, offset)`` where the addressed slot
    is ``scale * root_value + offset`` (an ``IndirectRef`` addresses the block by
    its pointer's value).  Bounded to three hops.
    """
    tag = idx_tag
    scale_acc: int = 1
    offset_acc: int | float = 0
    for _ in range(3):
        writers = writer_instrs.get(tag)
        if writers is None or len(writers) != 1:
            break
        fwd = _extract_forward_affine(writers[0])
        if fwd is None:
            break
        source, scale, offset = fwd
        if source == tag or abs(scale) != 1:
            break
        # address = scale_acc * tag + offset_acc; tag = scale * source + offset
        offset_acc = scale_acc * offset + offset_acc
        scale_acc = scale_acc * scale
        tag = source
    return tag, scale_acc, offset_acc


def _indirect_constant_table_index(
    source: Value,
    graph: ProgramGraph,
    writer_instrs: dict[str, list[Any]],
    literal_values: dict[str, set[Any]],
) -> str | None:
    """Return the index register that a ``copy(block[index], dest)`` couples its dest to.

    Returns the (root) index tag when *source* is an ``IndirectRef`` whose read
    slots are never written **over the index's reachable address region**, else
    ``None`` (punt).  When those slots are constant, ``dest = table[index]`` is a
    pure function of the index, so ``dest`` steps iff the index steps.

    The region is bounded by the *index's* derivable value domain — declared
    ``choices=`` / ``min``/``max`` (a sound over-approximation) or, failing that,
    the index's own literal write values — NOT the whole block: real jump tables
    live inside a shared ``ds`` bank where unrelated slots are written, so a
    whole-block never-written test would always punt on real machines (see
    :func:`_domain_from_indirect_source`, which bounds the same way).  When the
    index has no derivable finite domain there is no sound region, so we punt.
    (``IndirectExprRef`` sources punt, matching the scope of
    :func:`_domain_from_indirect_source`.)
    """
    match source:
        case PointerArg(ref=IndirectRef() as ref):
            pass
        case PointerArg() | TagArg() | ConstArg() | ExprArg():
            return None
        case _:
            assert_never(source)
    idx_tag = ref.pointer.name

    root, scale, offset = _hop_affine_index(idx_tag, writer_instrs)

    root_tag = graph.tags.get(root)
    domain = _declared_domain(root_tag) if root_tag is not None else None
    if not domain:
        lits = literal_values.get(root)
        domain = tuple(sorted(lits)) if lits else None
    if not domain:
        return None

    block = ref.block
    writers = graph.writers_of
    for value in domain:
        if isinstance(value, bool) or not isinstance(value, int):
            continue
        addr = scale * value + offset
        if addr < block.start or addr > block.end:
            continue
        slot = block._effective_slot_name(addr)  # ty: ignore[invalid-argument-type]
        if (
            slot in writers
            or graph.unlisted_writers_at(block, int(addr))
            or graph.unlisted_writers_of(slot)
        ):
            return None
    return root


def stepping_tags(
    program: Program,
    graph: ProgramGraph,
) -> frozenset[str]:
    """Tags with write-site structure that actively cycles through values.

    A tag is *stepping* if it has an arithmetic self-write (``math(tag ± N, tag)``),
    a self-referential Math (``math(f(tag), tag)``), or >=2 distinct literal write
    values.  Copy-coupled tags inherit stepping from their source — including a
    ``copy(block[index], tag)`` indirect copy over a *constant* table, which
    couples the destination to the table index (see
    :func:`_indirect_constant_table_index`).
    """
    from pyrung.core.instruction.calc import CalcInstruction
    from pyrung.core.instruction.data_transfer import CopyInstruction
    from pyrung.core.validation._common import walk_instructions

    arithmetic: set[str] = set()
    literal_values: dict[str, set[Any]] = {}
    copy_targets: dict[str, str] = {}
    writer_instrs: dict[str, list[Any]] = {}
    indirect_pending: list[tuple[str, Value]] = []

    for instr in walk_instructions(program):
        targets = written_names(instr)
        if not targets:
            continue

        for target_name in targets:
            writer_instrs.setdefault(target_name, []).append(instr)

            fwd = _extract_forward_offset(instr)
            if fwd is not None:
                source, offset = fwd
                if source == target_name and offset != 0:
                    arithmetic.add(target_name)

            if isinstance(instr, CalcInstruction):
                if instr.dest.tag.name == target_name and _expr_reads_tag(
                    instr.expression, target_name
                ):
                    arithmetic.add(target_name)

            if isinstance(instr, CopyInstruction) and instr.convert is None:
                source_name = value_tag_name(instr.source)
                if source_name is not None and source_name != target_name:
                    copy_targets[target_name] = source_name
                elif source_name is None:
                    indirect_pending.append((target_name, instr.source))

        lit = _literal_write_values(instr, graph.tags)
        if lit is not None:
            for name, val in lit.items():
                literal_values.setdefault(name, set()).add(val)

    # An indirect copy over a *constant* table couples the destination to the
    # table INDEX (dest = table[index] is a pure function of the index).  Named
    # copies keep priority; a writable table punts (no coupling).
    for target_name, source in indirect_pending:
        index_tag = _indirect_constant_table_index(source, graph, writer_instrs, literal_values)
        if index_tag is not None and index_tag != target_name:
            copy_targets.setdefault(target_name, index_tag)

    stepping = set(arithmetic)
    for tag, vals in literal_values.items():
        if len(vals) >= 2:
            stepping.add(tag)

    for target, source in copy_targets.items():
        if source in stepping:
            stepping.add(target)

    return frozenset(stepping)
