"""CLK_PTR_PAST_BANK: a pointer whose known values can run past the end of its bank."""

from __future__ import annotations

from collections import ChainMap
from collections.abc import MutableMapping
from typing import TYPE_CHECKING, Any

from pyclickplc.banks import BANKS

from pyrung.core.analysis.value_sets import (
    _INDIRECT,
    _Bound,
    _scan,
    _ValueSets,
    for_index_values,
    loop_index_bounds,
)
from pyrung.core.analysis.write_sites import instruction_write_targets
from pyrung.core.expression import format_expr
from pyrung.core.instruction.control import iter_loop_body_rungs
from pyrung.core.memory_block import IndirectBlockRange, IndirectExprRef, IndirectRef
from pyrung.core.validation.walker import ProgramLocation, _instruction_fields, body_row_paths

from .findings import CLK_PTR_PAST_BANK, ClickFinding, ValidationMode
from .resolve import _format_location, _instruction_location, _ResolutionCache

if TYPE_CHECKING:
    from pyrung.click.tag_map import TagMap
    from pyrung.core.program import Program

#: The values each tag can hold, by name.  None means that they are not bounded.
_Values = MutableMapping[str, frozenset[Any] | None]


class _PointerBounds:
    """The addresses each pointer use can reach, from value_sets and the declared values.

    A pointer the value sets leave unbounded keeps its declared ``choices`` or
    ``min``/``max``.  One with neither has no known bound and is never reported.
    The value sets are built on the first pointer asked about, so a program with no
    pointer pays nothing.

    Loops at the same depth share one index tag.  So a use of an index inside a loop gets
    the range of that loop (``loop_index_bounds``).  A use outside the loop gets a range only
    if a single loop is all that writes the tag.  A pointer that the program works out from
    an index (``math(loop.idx + 1, Ptr)``) has no known bound, because loops that share the
    pointer would mix their ranges.
    """

    def __init__(self, program: Program) -> None:
        self._program = program
        self._sets: _ValueSets | None = None
        self._lookup: _Values = {}
        self._index_bounds: dict[int, dict[str, _Bound]] = {}

    def _build(self) -> _ValueSets:
        from pyrung.core.analysis.pdg import build_program_graph
        from pyrung.core.instruction import ForLoopInstruction
        from pyrung.core.validation._common import walk_instructions

        graph = build_program_graph(self._program)
        unwritten = frozenset(
            name
            for name, tag in graph.tags.items()
            if name not in graph.writers_of and not tag.readonly
        )
        instructions = list(walk_instructions(self._program))
        indexes = {i.idx_tag.name for i in instructions if isinstance(i, ForLoopInstruction)}
        self._index_bounds = loop_index_bounds(self._program, pointer_writes=False)
        sets = _ValueSets(
            instructions,
            graph.tags,
            unwritten | indexes,
            None,
            follow_indirect_reads=True,
            declared_inputs=True,
            written_first=frozenset(
                name for name in graph.writers_of if graph.unconditional_write_before_read(name)
            ),
            # The loop's range bounds the elements that DS[loop.idx + 1] writes.
            guards={
                id(instruction): self._index_bounds[id(instruction)]
                for instruction in instructions
                if id(instruction) in self._index_bounds
                and any(isinstance(t, _INDIRECT) for t in instruction_write_targets(instruction))
            },
        )
        for name, tag in graph.tags.items():
            known = sets.values(name)
            if known is None:
                known = sets.declared(tag)
            if known is None and type(tag.max) is int and tag.choices is None:
                # Only the past-the-end side is reported, so a lone max is a bound.
                known = frozenset({tag.max, tag.default})
            self._lookup[name] = known
        for name in indexes:
            writers = sets.named_writers(name)
            self._lookup[name] = for_index_values(writers[0]) if len(writers) == 1 else None
        return sets

    def reach(self, ref: Any, place: Any) -> frozenset[int] | None:
        """Return the addresses *ref* can use at *place*, or None when they are not bounded.

        *place* is the instruction, rung or branch that uses *ref*.  If a loop runs too many
        times to try every value of its index, the result holds only the addresses that the
        first and the last value give.
        """
        if self._sets is None:
            self._sets = self._build()
        sets = self._sets
        own_loops: _Values = {
            name: frozenset(range(last + 1))
            for name, (_first, last) in self._index_bounds.get(id(place), {}).items()
            if last is not None
        }
        values: _Values = ChainMap(own_loops, self._lookup)
        if isinstance(ref, IndirectBlockRange):
            window = sets.window(ref, values)
            if window is None:
                # A span over the cap has no window, but its highest end still shows.
                ends = sets.integers(ref.end_expr, values)
                if ends is None and own_loops:
                    ends = self._at_ends(ref.end_expr, values)
                return frozenset({max(ends)}) if ends else None
            return window
        found = sets.addresses(ref, values)
        if found is None and own_loops and isinstance(ref, IndirectExprRef):
            found = self._at_ends(ref.expr, values)
        return found or None

    def _at_ends(self, expr: Any, values: _Values) -> frozenset[int] | None:
        """Return what *expr* gives at the lowest and highest value of each tag it reads."""
        assert self._sets is not None
        names, indirect = _scan(expr)
        ends: _Values = {}
        for name in names:
            known = values.get(name)
            if not known or any(type(value) is not int for value in known):
                return None
            ends[name] = frozenset({min(known), max(known)})
        return None if indirect else self._sets.integers(expr, ends)


def _uses(instruction: Any) -> list[tuple[str, Any]]:
    """Return each pointer that an instruction's operands hold, with the field it is in."""
    found: list[tuple[str, Any]] = []
    seen: set[int] = set()
    for field in _instruction_fields(instruction) or ():
        _names, refs = _scan(getattr(instruction, field, None))
        for ref in refs:
            if id(ref) not in seen:
                seen.add(id(ref))
                found.append((field, ref))
    return found


def _is_write(instruction: Any, ref: Any) -> bool:
    return any(target is ref for target in instruction_write_targets(instruction))


def _check_use(
    ref: Any,
    place: Any,
    write: bool,
    copy_write: bool,
    location_text: str,
    tag_map: TagMap,
    bounds: _PointerBounds,
    mode: ValidationMode,
    resolver: _ResolutionCache,
) -> ClickFinding | None:
    block = ref.block
    memory_type = resolver.resolve_block_memory_type(block.name)
    bank = BANKS.get(memory_type) if memory_type else None
    if bank is None:
        return None
    entry = tag_map._block_entry_by_name(block.name)
    try:
        offset = 0 if entry is None else tag_map._offset_for(entry.logical)
    except (KeyError, ValueError):
        return None
    if offset and isinstance(ref, IndirectRef):
        # CLK_PTR_BLOCK_OFFSET already refuses this pointer.
        return None
    reached = bounds.reach(ref, place)
    if reached is None:
        return None
    past = sorted(addr for addr in reached if addr + offset > bank.max_addr)
    if not past:
        return None

    if isinstance(ref, IndirectBlockRange):
        used = f"The indirect range on {block.name}"
        reaches = f"ends at {memory_type}{past[-1] + offset}"
    else:
        index = ref.pointer.name if isinstance(ref, IndirectRef) else format_expr(ref.expr)
        used = f"{block.name}[{index}]"
        reaches = f"can reach {memory_type}{past[0] + offset}"
    outcome = "pyrung drops the write." if write else "pyrung reads 0 there."
    if copy_write and memory_type == "DD":
        outcome = "A CLICK Copy writes there and raises no flag. pyrung drops the write."
    return ClickFinding(
        code=CLK_PTR_PAST_BANK,
        severity="error" if mode == "strict" else "warning",
        message=(
            f"{used} at {location_text} {reaches}. "
            f"{memory_type} ends at {memory_type}{bank.max_addr}. {outcome}"
        ),
        location=location_text,
        suggestion=(
            f"Keep the pointer inside {memory_type}, with min and max or choices on the tag, "
            "or clamp it before the instruction."
        ),
    )


def _evaluate_pointer_past_bank(
    instruction: Any,
    base_location: ProgramLocation,
    tag_map: TagMap,
    bounds: _PointerBounds,
    mode: ValidationMode,
    resolver: _ResolutionCache,
) -> list[ClickFinding]:
    """CLK_PTR_PAST_BANK: a pointer, index or indirect range in an instruction whose
    known values can address memory past the end of its block's bank.

    Below the first address both engines set the address error flag, so that is
    not reported.
    """
    findings: list[ClickFinding] = []
    for field, ref in _uses(instruction):
        write = _is_write(instruction, ref)
        copy_write = write and type(instruction).__name__ == "CopyInstruction"
        location_text = _format_location(
            _instruction_location(base_location, f"instruction.{field}")
        )
        finding = _check_use(
            ref, instruction, write, copy_write, location_text, tag_map, bounds, mode, resolver
        )
        if finding is not None:
            findings.append(finding)
    return findings


def _evaluate_condition_pointer_past_bank(
    program: Program,
    tag_map: TagMap,
    bounds: _PointerBounds,
    mode: ValidationMode,
    resolver: _ResolutionCache,
) -> list[ClickFinding]:
    """CLK_PTR_PAST_BANK for a pointer read in a rung's contact conditions."""
    findings: list[ClickFinding] = []

    def check(
        row: Any,
        conditions: Any,
        scope: Any,
        subroutine: str | None,
        index: int,
        path: tuple[int, ...],
        arg_path: str,
    ) -> None:
        seen: set[int] = set()
        for cond in conditions:
            for ref in _scan(cond)[1]:
                if id(ref) in seen:
                    continue
                seen.add(id(ref))
                where = _format_location(
                    ProgramLocation(scope, subroutine, index, path, None, None, arg_path)
                )
                finding = _check_use(ref, row, False, False, where, tag_map, bounds, mode, resolver)
                if finding is not None:
                    findings.append(finding)

    def walk(rung: Any, scope: Any, subroutine: str | None, index: int, path: tuple[int, ...]):
        check(rung, rung._conditions, scope, subroutine, index, path, "condition")
        for branch_index, branch in enumerate(rung._branches):
            walk(branch, scope, subroutine, index, (*path, branch_index))
        # A body rung and its branches are named as the validation walker names them.
        for number, body_rung in enumerate(iter_loop_body_rungs(rung._instructions)):
            for row_path, row, local in body_row_paths(body_rung, f"body_rung[{number}]"):
                check(row, local, scope, subroutine, index, path, f"{row_path}.condition")

    for rung_index, rung in enumerate(program.rungs):
        walk(rung, "main", None, rung_index, ())
    for name in sorted(program.subroutines):
        for rung_index, rung in enumerate(program.subroutines[name]):
            walk(rung, "subroutine", name, rung_index, ())
    return findings
