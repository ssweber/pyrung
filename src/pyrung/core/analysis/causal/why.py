"""Show the rungs that write a tag, whole, with live values: ``why()`` mode.

``cause()`` explains the last change of a tag.  ``why()`` says what is there now, as a CLICK
screen does.  It reads the exact record of one scan and claims nothing about earlier scans.

The walk shows every rung that writes an asked tag, and then the same for each tag that such a
rung leads back to.  A rung leads back to each tag that it names, except a contact on a path
that passes no power while the rung has power.  It also leads back to what decides whether the
scan reaches it, which is each call of its subroutine and each early return above it.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from pyrung.core._messages import internal_error
from pyrung.core.analysis.pdg import (
    _extract_instruction_writes,
    _extract_tag_names,
    resolve_rung,
)
from pyrung.core.analysis.sp_tree import SPLeaf, SPParallel, conditions_to_sp
from pyrung.core.analysis.write_sites import instruction_write_targets
from pyrung.core.condition import FallingEdgeCondition, RisingEdgeCondition
from pyrung.core.instruction.control import (
    BreakInstruction,
    CallInstruction,
    ContinueInstruction,
    ForLoopInstruction,
    ReturnInstruction,
)
from pyrung.core.instruction.operands import operand_object
from pyrung.core.instruction.resolvers import resolve_block_range_ctx, resolve_tag_or_value_ctx
from pyrung.core.memory_block import BlockRange, IndirectBlockRange
from pyrung.core.rung import Rung, dsl_call
from pyrung.core.site_memory import _is_power_field
from pyrung.core.state import value_changed
from pyrung.core.tag import ImmediateRef
from pyrung.core.validation.render import operand_name, render_condition, render_instruction

from ._scan_record import Reader, aimed_at, instruction_of
from .live_rungs import LiveContact, LiveGroup, LiveInstruction, LiveRung, LiveRungs, LiveValue

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph
    from pyrung.core.executor import RungRun
    from pyrung.core.program import Program
    from pyrung.core.state import SystemState

    from ._scan_record import ScanRecord


def why_rungs(
    scan: ScanRecord,
    state: SystemState,
    tags: Sequence[str],
    pdg: ProgramGraph,
    program: Program,
    forces: Mapping[str, Any],
) -> LiveRungs:
    """Return the rungs that write *tags* and those that lead to them.

    *scan* is the record of the scan that ended in *state*, or of a trial scan that starts
    from it.
    """
    walk = _Walk(program, pdg, scan)
    walk.run(tags)
    answer = LiveRungs(state.scan_id, [walk.present(name) for name in tags], walk.rungs)
    answer.ran = scan.ran
    answer.changing = walk.changing()
    for name in answer.tags():
        if name in forces:
            in_effect = not value_changed(walk.present(name).value, forces[name])
            (answer.forced if in_effect else answer.force_pending)[name] = forces[name]
        if choices := getattr(pdg.tags.get(name), "choices", None):
            answer.choice_labels[name] = dict(choices.items())
    return answer


#: What to look for: the writers of a tag, or the calls of a subroutine, or the early returns from
#: one.  None is the main program.  The number is the rung that the returns come before.
_Goal = tuple[str, str | None, int]


class _Walk:
    def __init__(self, program: Program, pdg: ProgramGraph, scan: ScanRecord) -> None:
        self._program, self._pdg, self._scan = program, pdg, scan
        self._runs: dict[int, list[RungRun]] = {}
        for run in scan.journal.runs:
            self._runs.setdefault(id(run.rung), []).append(run)
        self._returns = [
            index
            for index in range(len(pdg.rung_nodes))
            if any(_returns(instr) for _row, instr in _outputs(self._rung(index)))
        ]
        self._seen: set[_Goal] = set()
        self.rungs: list[LiveRung] = []

    def run(self, tags: Sequence[str]) -> None:
        """Collect the rungs, those of the asked tags first and the nearest ones next.

        For one tag, the rungs that the scan did not run come last.  Before them, a rung with
        power comes first, and then the ones that need the fewest contacts to change.
        """
        shown: set[int] = set()
        todo: deque[_Goal] = deque(("tag", name, 0) for name in tags)
        while todo:
            goal = todo.popleft()
            if goal in self._seen:
                continue
            self._seen.add(goal)
            found: list[LiveRung] = []
            for index in self._leading_to(*goal):
                if index not in shown:
                    shown.add(index)
                    found += self._entries(index, *goal[:2])
            found.sort(key=lambda r: (not r.ran, r.powered is not True, r.conditions.missing()))
            self.rungs += found
            todo += [back for rung in found for back in self._leads_back(rung)]

    def _leading_to(self, kind: str, name: str | None, before: int) -> list[int]:
        """Return the rungs that reach a goal."""
        pdg, scan = self._pdg, self._scan
        if kind == "call":
            return [site.node_index for site in pdg.call_sites() if site.callee == name]
        if kind == "return":
            nodes = ((index, pdg.rung_nodes[index]) for index in self._returns)
            return [i for i, node in nodes if node.subroutine == name and node.rung_index < before]
        assert name is not None
        # A patch or a force can aim a pointer where the program does not.
        aimed = {
            index
            for index in pdg.pointer_writers_of(name)
            for run in self._runs_of(self._rung(index))
            if any(w.transition.tag_name == name for w in scan.journal.writes_for_run(run))
        }
        return sorted(pdg.all_writers_of(name) | aimed)

    def _leads_back(self, rung: LiveRung) -> Iterator[_Goal]:
        if rung.subroutine is not None:
            yield "call", rung.subroutine, 0
        yield "return", rung.subroutine, rung.rung_index
        contacts = [*rung.conditions.contacts(passing=rung.powered is True)]
        contacts += [each for pin in rung.pins.values() for each in pin.contacts()]
        for value in (*(v for contact in contacts for v in contact.values), *rung.reads):
            yield "tag", value.tag_name, 0

    def _rung(self, index: int) -> Rung:
        node = self._pdg.rung_nodes[index]
        rung = resolve_rung(self._program, node)
        if rung is None:
            where = node.subroutine or "main"
            raise LookupError(
                internal_error(f"why() found no rung at index {node.rung_index} of {where}")
            )
        return rung

    def _runs_of(self, rung: Rung) -> list[RungRun]:
        return self._runs.get(id(rung), [])

    # -- One rung ------------------------------------------------------------------------

    def _entries(self, index: int, kind: str, name: str | None) -> list[LiveRung]:
        """Return how each run solved a rung.  A subroutine can run more than once."""
        rung = self._rung(index)
        outputs = list(_outputs(rung))
        found = [each for each in outputs if self._leads(each[1], index, kind, name)] or outputs
        entries: list[LiveRung] = []
        # The body of a loop can hold rungs of its own.
        for row in {id(row): row for row, _instr in found}.values():
            instrs = [instr for each, instr in found if each is row]
            others = sum(each is row for each, _instr in outputs) - len(instrs)
            runs = self._runs_of(row)
            if any(run.kind == "loop_body" for run in runs):
                runs = runs[-1:]
            for run in runs or [None]:
                entry = self._entry(index, kind, name, row, instrs, others, run)
                entries += [] if entry in entries else [entry]
        return entries

    def _leads(self, instr: Any, index: int, kind: str, name: str | None) -> bool:
        if kind != "tag":
            called = isinstance(instr, CallInstruction) and instr.subroutine_name == name
            return called if kind == "call" else _returns(instr)
        assert name is not None
        if isinstance(instr, _LEAVES_A_PASS):
            # It can skip the rung in the loop that writes the tag.
            return True
        if isinstance(instr, ForLoopInstruction):
            # The loop goes with what its body writes.
            return any(self._leads(each, index, kind, name) for each in instr.instructions)
        written, _reads, faults = _extract_instruction_writes(instr, {})
        return name in written | faults or any(
            index in self._pdg.pointer_writers_of(name, (dest.block,))
            for dest in instruction_write_targets(instr)
            if hasattr(dest, "block")
        )

    def _entry(
        self,
        index: int,
        kind: str,
        name: str | None,
        row: Rung,
        instrs: list[Any],
        others: int,
        run: RungRun | None,
    ) -> LiveRung:
        node, scan = self._pdg.rung_nodes[index], self._scan
        # A run knows the system tags, which the PLC works out as a rung reads them.
        system = scan.journal.runs[-1].view if scan.journal.runs else None
        view: Any = _View(scan.tags, system) if run is None else run.view
        pins: dict[str, LiveGroup] = {}
        boxes = []
        # The graph does not list where a pointer into a large block stores.
        writes = {*node.writes, *([name] if kind == "tag" and name else [])}
        for instr in instrs:
            tags, memory = self._read_by(run, instr)
            box = _View(tags, view, memory)
            own, on_pins = _own_state(instr), set()
            for pin, condition in _pins(instr):
                pins[pin] = self._group(conditions_to_sp([condition]), lambda _, v=box: v)
                on_pins |= {v.tag_name for each in pins[pin].contacts() for v in each.values}
            reads = [
                self._value(tag, scan.tags.get(tag, value) if tag in own else value)
                for tag, value in (tags or _operands(instr, view)).items()
                if tag not in on_pins
            ]
            text = self._text(instr, name if kind == "tag" else None, box)
            boxes.append(LiveInstruction(text, tuple(reads)))
            for dest in instruction_write_targets(instr):
                writes.update(aimed_at(dest, box))
        tree = row.sp_tree() if run is None else run.sp_tree()
        view_of = (lambda _: view) if run is None else run.condition_view
        conditions = self._group(tree, view_of)
        return LiveRung(
            subroutine=node.subroutine,
            rung_index=node.rung_index,
            branch_path=node.branch_path,
            source_file=node.source_file,
            source_line=node.source_line,
            powered=conditions.on if run is None else scan.state(run),
            ran=run is not None or not scan.ran,
            leads_to=name if kind == "tag" and name else "a call" if kind == "call" else "a return",
            writes=tuple(sorted(writes)),
            instructions=tuple(boxes),
            others=others,
            conditions=conditions,
            pins=pins,
        )

    def _read_by(self, run: RungRun | None, instr: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return the tags and the memory that an instruction read the last time that it ran."""
        reads = () if run is None else self._scan.journal.reads_for_run(run)
        boxes = [
            r.instruction for r in reads if r.instruction and r.instruction.instruction is instr
        ]
        found: dict[str, dict[str, Any]] = {"tag": {}, "memory": {}}
        for each in boxes[-1].direct_read_occurrences if boxes else ():
            found[each.domain].setdefault(each.name, each.value)
        return found["tag"], found["memory"]

    def _text(self, instr: Any, name: str | None, view: Any) -> str:
        """Return an instruction as its author wrote it, without its pins."""
        if name is None or isinstance(instr, _LEAVES_A_PASS):
            call = isinstance(instr, CallInstruction)
            return f'call("{instr.subroutine_name}")' if call else dsl_call(instr)
        text = render_instruction(instr, self._name(name))[0]
        for pin, _field in type(instr)._call_chained:
            text = re.sub(rf"\.{pin}\(.*$", "", text)
        aims = [tag for dest in instruction_write_targets(instr) for tag in aimed_at(dest, view)]
        return text + (f" to {', '.join(aims[:4])}" if aims else "")

    # -- Contacts and values -------------------------------------------------------------

    def _group(self, tree: Any, view_of: Callable[[Any], Any]) -> LiveGroup:
        """Return the contacts of a rung or a pin.  *view_of* returns what a contact read."""
        if tree is None:
            return LiveGroup(())
        if isinstance(tree, SPLeaf):
            return LiveGroup((self._contact(tree.condition, view_of(tree.condition)),))
        parts = [self._group(each, view_of) for each in tree.children]
        group = LiveGroup(
            tuple(p.parts[0] if len(p.parts) == 1 else p for p in parts),
            any_of=isinstance(tree, SPParallel),
        )
        return LiveGroup((group,)) if group.any_of else group

    def _contact(self, condition: Any, view: Any) -> LiveContact:
        on, names = self._scan.read(condition, view)
        edge = _EDGES.get(type(condition))
        if edge and on and isinstance(view, _View) and view.is_present:
            # No scan looked at this contact, so nothing says that the bit just changed.
            on = None
        text = render_condition(condition)
        immediate = isinstance(getattr(condition, "tag", None), ImmediateRef)
        if immediate:
            head, name, tail = text.rpartition(operand_name(condition.tag))
            text = f"{head}immediate({name}){tail}"
        sides = _COMPARISON.fullmatch(text)
        return LiveContact(
            kind=edge or ("compare" if sides else "nc" if text.startswith("~") else "no"),
            text=text,
            operands=(sides[1], sides[3]) if sides else tuple(self._name(name) for name in names),
            operator=sides[2] if sides else None,
            immediate=immediate,
            values=tuple(self._value(name, value) for name, value in names.items()),
            on=on,
        )

    def _name(self, name: str) -> str:
        tag = self._pdg.tags.get(name)
        return name if tag is None else operand_name(tag)

    def _value(self, name: str, value: Any) -> LiveValue:
        scan = self._scan
        if name in scan.missing:
            return LiveValue(name, self._name(name), None, known=False)
        write, unknown = scan.last_writes.get(name), name in scan.unknown
        if unknown or (scan.trial and write and name in _own_state(instruction_of(write))):
            # The trial scan moves a timer on.  The dump holds what is true now.
            value = scan.tags.get(name, value)
        return LiveValue(name, self._name(name), value, known=not unknown)

    def present(self, name: str) -> LiveValue:
        """Return a tag with its value after the scan."""
        tag = self._pdg.tags.get(name)
        default = None if tag is None else tag.default
        return self._value(name, self._scan.tags.get(name, default))

    def changing(self) -> list[LiveValue]:
        """Return what the trial scan of a dump stored in the tags, where it is another value."""
        scan = self._scan
        return [
            LiveValue(name, self._name(name), write.transition.to_value)
            for name, write in scan.last_writes.items()
            if scan.trial
            and ("tag", name, 0) in self._seen
            and name not in scan.unknown | _own_state(instruction_of(write))
            and value_changed(write.transition.to_value, self.present(name).value)
        ]


class _View:
    """A view of *tags* and *memory*.  *under* is the view that knows the others."""

    def __init__(
        self, tags: Mapping[str, Any], under: Any, memory: Mapping[str, Any] | None = None
    ) -> None:
        self._tags, self._under, self._memory = tags, under, memory or {}
        #: True for the tags after the scan, which no rung read.
        self.is_present = memory is None or getattr(under, "is_present", False)

    def get_tag(self, name: str, default: Any = None) -> Any:
        if name in self._tags or self._under is None:
            return self._tags.get(name, default)
        return self._under.get_tag(name, default)

    def get_memory(self, key: str, default: Any = None) -> Any:
        if key in self._memory or self.is_present:
            return self._memory.get(key, default)
        return self._under.get_memory(key, default)


_EDGES: dict[type, str] = {RisingEdgeCondition: "rise", FallingEdgeCondition: "fall"}
_LEAVES_A_PASS = (BreakInstruction, ContinueInstruction)
_COMPARISON = re.compile(r"(.+?) (==|!=|<=|>=|<|>) (.+)")


def _returns(instr: Any) -> bool:
    return isinstance(instr, ReturnInstruction)


def _outputs(row: Rung, body: Sequence[Any] | None = None) -> Iterator[tuple[Rung, Any]]:
    """Yield each instruction with its rung, and those in the body of a loop."""
    for item in row._instructions if body is None else body:
        if isinstance(item, Rung):
            yield from _outputs(item, item._execution_items)
            continue
        yield row, item
        if isinstance(item, ForLoopInstruction):
            yield from _outputs(row, item.body)


def _pins(instr: Any) -> Iterator[tuple[str, Any]]:
    """Yield the name and the condition of each pin of a box, except the one on its rung."""
    for field in type(instr)._conditions:
        value = getattr(instr, field, None)
        if value is None or _is_power_field(instr, field):
            continue
        if isinstance(value, (list, tuple)):
            events = enumerate(value, start=1)
            yield from ((f"event {step}", each) for step, each in events if each is not None)
        else:
            yield field.removesuffix("_condition"), value


def _own_state(instr: Any) -> set[str]:
    """Return the tags in which a timer, a counter or a drum keeps its own state."""
    fields = getattr(type(instr), "_exclusive_fields", ())
    return set().union(*(_extract_tag_names(getattr(instr, each, None), {}) for each in fields))


def _operands(instr: Any, view: Any) -> dict[str, Any]:
    """Return the tags that say on *view* what an instruction would store and where."""
    reader = Reader(view)
    for dest in instruction_write_targets(instr):
        aimed_at(dest, reader)
    todo = [getattr(instr, each) for each in (*type(instr)._reads, *type(instr)._exclusive_fields)]
    while todo:
        value = operand_object(todo.pop(0))
        if isinstance(value, dict):
            todo = [*value.values(), *todo]
        elif isinstance(value, (list, tuple)):
            todo = [*value, *todo]
        else:
            try:
                if isinstance(value, (BlockRange, IndirectBlockRange)):
                    block = resolve_block_range_ctx(value, reader)  # ty: ignore[invalid-argument-type]
                    for tag in block.tags():
                        reader.get_tag(tag.name, tag.default)
                else:
                    resolve_tag_or_value_ctx(value, reader)  # ty: ignore[invalid-argument-type]
            except Exception:
                # The operand has no value here, as with a pointer outside its block.
                pass
    return reader.names
