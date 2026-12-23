"""Show the rungs that write a tag, whole, and follow them back: the walk of ``why()``.

A rung leads to the tags of its contacts, of its pins and of its operands.  When the rung has
power, a contact that passes none is left out.  A rung in a subroutine also leads to the calls.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any

from pyrung.core.analysis.sp_tree import SPLeaf, SPParallel, conditions_to_sp
from pyrung.core.instruction.control import CallInstruction, ForLoopInstruction, ReturnInstruction
from pyrung.core.site_memory import _is_power_field
from pyrung.core.validation.render import operand_name, render_condition, render_instruction

from ._scan_record import (
    EDGES,
    Reader,
    aimed_at,
    own_state,
)
from .live import LiveContact, LiveGroup, LiveRung, LiveValue, WhyAnswer
from .why import _RungResolver

if TYPE_CHECKING:
    from pyrung.core.executor import RungRun

_KINDS = {
    "BitCondition": "no",
    "NormallyClosedCondition": "nc",
    "RisingEdgeCondition": "rise",
    "FallingEdgeCondition": "fall",
}


class _View:
    """The tags and the memory that a rung or a box read, over the view of its row."""

    def __init__(self, tags: Mapping[str, Any], memory: Mapping[str, Any], under: Any) -> None:
        self._tags, self._memory, self._under = tags, memory, under

    def get_tag(self, name: str, default: Any = None) -> Any:
        if name in self._tags or self._under is None:
            return self._tags.get(name, default)
        return self._under.get_tag(name, default)

    def get_memory(self, key: str, default: Any = None) -> Any:
        if key in self._memory or self._under is None:
            return self._memory.get(key, default)
        return self._under.get_memory(key, default)


def explain(scan, logic, state, tags, pdg, *, program=None, forces=None) -> WhyAnswer:
    resolver = _RungResolver(program, logic if program is None else program.rungs)
    walk = _Walk(resolver, scan, pdg)
    walk.run(tags)
    choices = {
        name: dict(tag.choices.items())
        for name, tag in pdg.tags.items()
        if getattr(tag, "choices", None)
    }
    notes = [
        f"{name} is forced {value!r}"
        for name, value in (forces or {}).items()
        if name in walk.seen
    ]
    return WhyAnswer([walk.value(t, walk.present(t)) for t in tags], walk.rungs, choices, notes)


class _Walk:
    def __init__(self, resolver: _RungResolver, scan: Any, pdg: Any) -> None:
        self._resolver, self._scan, self._pdg = resolver, scan, pdg
        self._tags = scan.tags
        self._runs: dict[int, list[RungRun]] = {}
        for run in scan.journal.runs:
            self._runs.setdefault(id(run.rung), []).append(run)
        self.seen: set[str] = set()
        self._shown: set[int] = set()
        self.rungs: list[LiveRung] = []

    def run(self, tags: Iterable[str]) -> None:
        todo = deque(tags)
        while todo:
            name = todo.popleft()
            if name in self.seen:
                continue
            self.seen.add(name)
            found: list[LiveRung] = []
            for index in self._leading_to(name):
                if index not in self._shown:
                    self._shown.add(index)
                    found += self._entries(index, name)
            found.sort(key=lambda each: (each.powered is not True, each.conditions.missing()))
            self.rungs += found
            for each in found:
                todo += self._next(each)

    def _leading_to(self, name: str) -> list[int]:
        if name.startswith("call "):
            sites = self._pdg.call_sites()
            return [each.node_index for each in sites if f"call {each.callee}" == name]
        if name.startswith("return "):
            scope = name.removeprefix("return ") or None
            return [
                index
                for index, node in enumerate(self._pdg.rung_nodes)
                if node.subroutine == scope
                and any(
                    isinstance(instr, ReturnInstruction) and run.enabled
                    for instr in self._rung(index)._instructions
                    for run in self._runs.get(id(self._rung(index)), ())
                )
            ]
        pdg = self._pdg
        wrote = {
            index
            for index in pdg.pointer_writers_of(name)
            for run in self._runs.get(id(self._rung(index)), ())
            if self._scan.writes(run, name)
        }
        return sorted(pdg.all_writers_of(name) | wrote)

    def _next(self, rung: LiveRung) -> Iterator[str]:
        for group in (rung.conditions, *rung.pins.values()):
            for contact in group.contacts(passing=rung.powered is True and group is rung.conditions):
                yield from (each.tag_name for each in contact.values)
        yield from (each.tag_name for each in rung.reads)
        if not rung.ran:
            yield f"return {rung.subroutine or ''}"
        if rung.subroutine is not None:
            yield f"call {rung.subroutine}"

    # -- One rung ---------------------------------------------------------------------

    def _rung(self, index: int) -> Any:
        return self._resolver.resolve(self._pdg.rung_nodes[index])

    def _entries(self, index: int, name: str) -> list[LiveRung]:
        rung = self._rung(index)
        found = [
            (row, instr) for row, instr in _instructions(rung) if self._leads(instr, name, index)
        ]
        # A loop's body can be rungs of its own.
        rows = list(dict.fromkeys(id(row) for row, _ in found)) or [id(rung)]
        entries = []
        for each in rows:
            row = next((r for r, _ in found if id(r) == each), rung)
            instrs = [instr for r, instr in found if r is row]
            runs = self._runs.get(id(row), [])
            if any(run.kind == "loop_body" for run in runs):
                runs = runs[-1:]
            for run in runs or [None]:
                entry = self._entry(index, name, row, instrs, run)
                if entry not in entries:
                    entries.append(entry)
        return entries

    def _leads(self, instr: Any, name: str, index: int) -> bool:
        from pyrung.core.analysis.pdg import _extract_instruction_writes

        if isinstance(instr, CallInstruction):
            return name == f"call {instr.subroutine_name}"
        if isinstance(instr, ReturnInstruction):
            return name.startswith("return ")
        written, _reads, faults = _extract_instruction_writes(instr, {})
        # A pointer without bounds can store in any element.
        unlisted = index not in self._pdg.writers_of.get(name, ()) and any(
            hasattr(dest, "block") for dest in _dests(instr)
        )
        return name in written or name in faults or unlisted

    def _entry(self, index: int, name: str, row: Any, instrs: list[Any], run: Any) -> LiveRung:
        node, scan = self._pdg.rung_nodes[index], self._scan
        under = scan.journal.runs[-1].view if scan.journal.runs else None
        view = _View(self._tags, {}, under) if run is None else run.view
        pins: dict[str, LiveGroup] = {}
        reads: dict[str, LiveValue] = {}
        for instr in instrs:
            box = view if run is None else self._box_view(run, instr)
            mine: dict[str, None] = {}
            for field, tree in _pins(instr):
                pins[field] = self._group(tree, lambda _c, v=box: v, run is not None)
                for contact in pins[field].contacts():
                    mine.update(dict.fromkeys(each.tag_name for each in contact.values))
            for tag, value in self._reads(instr, run, box):
                if tag in own_state(instr):
                    value = self._tags.get(tag, value)
                if tag not in mine:
                    reads.setdefault(tag, self.value(tag, value))
        tree = row.sp_tree() if run is None else run.sp_tree()
        view_of = (lambda _c: view) if run is None else run.condition_view
        conditions = self._group(tree, view_of, run is not None)
        return LiveRung(
            subroutine=node.subroutine,
            rung_index=node.rung_index,
            branch_path=node.branch_path,
            source_file=node.source_file,
            source_line=node.source_line,
            powered=conditions.on if run is None else scan.state(run),
            ran=run is not None or not scan.ran,
            leads_to=name,
            writes=tuple(sorted(node.writes)),
            instructions=tuple(self._text(instr, name, box) for instr in instrs),
            others=len(row._instructions) - len(instrs),
            conditions=conditions,
            pins=pins,
            reads=tuple(reads.values()),
        )

    def _text(self, instr: Any, name: str, view: Any) -> str:
        if isinstance(instr, CallInstruction):
            return f'call("{instr.subroutine_name}")'
        if isinstance(instr, ReturnInstruction):
            return "return_early()"
        text = render_instruction(instr, name)[0]
        for field, _attr in type(instr)._call_chained:
            text = text.split(f").{field}(")[0] + ")" if f").{field}(" in text else text
        aims = [tag for dest in _dests(instr) for tag in aimed_at(dest, view)]
        return text + (f" [stores in {', '.join(aims[:4])}]" if aims else "")

    def _box_view(self, run: Any, instr: Any) -> Any:
        """Return what the box read as it ran, over the view of its rung."""
        tags: dict[str, Any] = {}
        memory: dict[str, Any] = {}
        mine = [
            read.instruction
            for read in self._scan.journal.reads_for_run(run)
            if read.instruction is not None and read.instruction.instruction is instr
        ]
        for each in mine[-1].direct_read_occurrences if mine else ():
            (tags if each.domain == "tag" else memory).setdefault(each.name, each.value)
        return _View(tags, memory, run.view)

    def _reads(self, instr: Any, run: Any, view: Any) -> list[tuple[str, Any]]:
        """Return the tags that the instruction reads for its value, as in ``copy(A, B)``."""
        from pyrung.core.analysis.pdg import _extract_tag_names
        from pyrung.core.instruction.operands import operand_object
        from pyrung.core.instruction.resolvers import (
            resolve_block_range_ctx,
            resolve_tag_or_value_ctx,
        )
        from pyrung.core.memory_block import BlockRange, IndirectBlockRange

        if isinstance(view, _View) and view._tags is not self._tags and view._tags:
            return list(view._tags.items())
        reader = Reader(view)
        for field in (*type(instr)._reads, *getattr(type(instr), "_exclusive_fields", ())):
            value = operand_object(getattr(instr, field, None))
            for each in value if isinstance(value, (list, tuple)) else [value]:
                each = operand_object(each)
                try:
                    if isinstance(each, (BlockRange, IndirectBlockRange)):
                        for tag in resolve_block_range_ctx(each, reader).tags():
                            reader.get_tag(tag.name, tag.default)
                    else:
                        resolve_tag_or_value_ctx(each, reader)
                except Exception:
                    for tag in _extract_tag_names(each, {}):
                        reader.get_tag(tag)
        for dest in _dests(instr):
            aimed_at(dest, reader)
        return list(reader.names.items())

    # -- Contacts -----------------------------------------------------------------------

    def _group(self, tree: Any, view_of: Any, ran: bool) -> LiveGroup:
        found = [] if tree is None else [self._node(tree, view_of, ran)]
        if len(found) == 1 and isinstance(found[0], LiveGroup) and found[0].kind == "and":
            return found[0]
        return LiveGroup("and", tuple(found))

    def _node(self, tree: Any, view_of: Any, ran: bool) -> LiveContact | LiveGroup:
        if not isinstance(tree, SPLeaf):
            kind = "or" if isinstance(tree, SPParallel) else "and"
            return LiveGroup(kind, tuple(self._node(each, view_of, ran) for each in tree.children))
        condition = tree.condition
        reader = Reader(view_of(condition))
        on: bool | None = bool(condition.evaluate(reader))
        if any(name in self._scan.unknown for name in reader.names):
            on = None
        elif on and not ran and isinstance(condition, EDGES):
            # The scan did not look at this edge.
            on = None
        kind = _KINDS.get(type(condition).__name__, "compare")
        text = render_condition(condition)
        values = tuple(self.value(name, value) for name, value in reader.names.items())
        return LiveContact(kind, text, tuple(each.text for each in values), values, on)

    def present(self, name: str) -> Any:
        tag = self._pdg.tags.get(name)
        value = self._tags.get(name)
        return tag.default if value is None and tag is not None else value

    def value(self, name: str, value: Any) -> LiveValue:
        tag = self._pdg.tags.get(name)
        text = name if tag is None else operand_name(tag)
        if name in self._scan.missing:
            return LiveValue(name, text, None, False)
        if name in self._scan.unknown:
            return LiveValue(name, text, self._tags.get(name, value), False)
        return LiveValue(name, text, value)


def _pins(instr: Any) -> Iterator[tuple[str, Any]]:
    """Yield each pin of a box with its contacts.  The rung itself is not a pin."""
    for field in type(instr)._conditions:
        value = getattr(instr, field, None)
        if value is None or _is_power_field(instr, field):
            continue
        many = isinstance(value, (list, tuple))
        for at, each in enumerate(value if many else [value]):
            if each is not None:
                name = field.removesuffix("_condition")
                yield (f"event {at + 1}" if many else name), conditions_to_sp([each])


def _dests(instr: Any) -> list[Any]:
    from pyrung.core.analysis.write_sites import instruction_write_targets

    return list(instruction_write_targets(instr))


def _instructions(rung: Any) -> Iterator[tuple[Any, Any]]:
    """Yield each instruction with its rung, also those of the rungs in a loop's body."""
    todo = [(rung, instr) for instr in rung._instructions]
    while todo:
        row, instr = todo.pop(0)
        yield row, instr
        if isinstance(instr, ForLoopInstruction):
            for item in instr.body:
                todo += (
                    [(item, each) for each in _all(item)] if hasattr(item, "_conditions") and
                    hasattr(item, "_execution_items") else [(row, item)]
                )


def _all(rung: Any) -> list[Any]:
    return list(rung._instructions) + [i for b in rung._branches for i in _all(b)]
