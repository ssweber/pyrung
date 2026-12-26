"""Show the rungs that write a tag, whole, with live values: ``why()`` mode.

``cause()`` explains the last change of a tag.  ``why()`` says what is there now, as a CLICK
screen does.  It reads the exact record of one scan, and names the scan that set each value.

The walk shows every rung that writes an asked tag, and then the same for each tag that such a
rung leads back to.  A rung leads back to each tag that it names, except a contact on a path
that passes no power while the rung has power.  It also leads back to what decides whether the
scan reaches it, which is each call of its subroutine and each early return above it.
"""

from __future__ import annotations

import math
import re
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from pyrung.core._messages import internal_error
from pyrung.core.analysis.pdg import (
    _extract_instruction_writes,
    resolve_rung,
)
from pyrung.core.analysis.sp_tree import SPLeaf, SPParallel, conditions_to_sp
from pyrung.core.analysis.write_sites import (
    instruction_fault_writes,
    instruction_write_targets,
    instruction_written_tags,
)
from pyrung.core.condition import FallingEdgeCondition, RisingEdgeCondition
from pyrung.core.executor import InstructionRun, LoopIterationRun
from pyrung.core.instruction.control import (
    BreakInstruction,
    CallInstruction,
    ContinueInstruction,
    ForLoopInstruction,
    ReturnInstruction,
)
from pyrung.core.instruction.operands import operand_object
from pyrung.core.instruction.resolvers import resolve_block_range_ctx, resolve_tag_or_value_ctx
from pyrung.core.memory_block import (
    BlockRange,
    IndirectBlockRange,
    IndirectExprRef,
    IndirectRef,
)
from pyrung.core.rung import Rung, dsl_call
from pyrung.core.site_memory import _is_power_field
from pyrung.core.state import value_changed
from pyrung.core.tag import ImmediateRef
from pyrung.core.validation.render import operand_name, render_condition, render_instruction

from ._scan_record import Reader, aimed_at, instruction_of
from .crumbs import Crumbs, own_state, reads_of
from .live_rungs import (
    LiveContact,
    LiveGroup,
    LiveInstruction,
    LiveReason,
    LiveRung,
    LiveRungs,
    LiveValue,
    RungCrumbs,
)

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
    crumbs: Crumbs,
) -> LiveRungs:
    """Return the rungs that write *tags* and those that lead to them.

    *scan* is the record of the scan that ended in *state*, or of a trial scan that starts
    from it.
    """
    walk = _Walk(program, pdg, scan)
    walk.run(tags)
    answer = LiveRungs(state.scan_id, [walk.present(name) for name in tags], walk.rungs)
    answer.crumbs = [walk.crumbs(rung, crumbs) for rung in walk.rungs]
    answer.reasons = walk.reasons(tags)
    for value in answer.asked:
        answer.asked_crumbs.add(value, crumbs.after(scan, value, state.scan_id))
    answer.computed = [name for name in tags if crumbs.derived(scan, name)]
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


@dataclass(eq=False)
class _Row:
    """A rung as CLICK draws it, with what the walk found in it.

    A loop has several.  They are the For, each instruction directly in its body and each rung
    in its body.
    """

    index: int
    rung: Rung
    #: The loops that hold the row, the outermost one first.  A For is in its own loop.
    loops: tuple[ForLoopInstruction, ...] = ()
    #: The For or the instruction directly in a loop, which has no rung of its own in the program.
    alone: Any = None
    instructions: list[Any] = field(default_factory=list)
    #: The instructions that lead to a goal, by place, with those goals.
    chosen: dict[int, list[str]] = field(default_factory=dict)
    #: The goals of the rung, the first one that led here first.
    leads_to: list[str] = field(default_factory=list)

    @property
    def loop(self) -> ForLoopInstruction | None:
        """The outermost loop that the row belongs to."""
        return self.loops[0] if self.loops else None


class _Walk:
    def __init__(self, program: Program, pdg: ProgramGraph, scan: ScanRecord) -> None:
        self._program, self._pdg, self._scan = program, pdg, scan
        self._runs: dict[int, list[RungRun]] = {}
        #: The number of the call of its subroutine that each run belongs to, from 1.
        self._call_of: dict[int, int] = {}
        calls: dict[str | None, dict[int | None, int]] = {}
        for run in scan.journal.runs:
            self._runs.setdefault(id(run.rung), []).append(run)
            numbers = calls.setdefault(run.rung_id.subroutine, {})
            call = scan.journal._call_invocation_by_run.get(id(run))
            self._call_of[id(run)] = numbers.setdefault(call, len(numbers) + 1)
        self._rows = [_rows_of(at, self._rung(at)) for at in range(len(pdg.rung_nodes))]
        self._returns = [
            index
            for index, rows in enumerate(self._rows)
            if any(_returns(instr) for row in rows for instr in row.instructions)
        ]
        self._seen: set[_Goal] = set()
        #: The rows that each goal led to.  True marks a row that is only part of a loop which
        #: holds the instruction that reaches the goal.
        self._led_to: dict[_Goal, dict[_Row, bool]] = {}
        self._written: dict[int, tuple[set[str], set[str], list[Any]]] = {}
        #: The tags in which each instruction stored in the scan.
        self._stored: dict[int, set[str]] = {}
        for write in scan.journal.writes:
            stored = self._stored.setdefault(id(instruction_of(write)), set())
            stored.add(write.transition.tag_name)
        self._executed: dict[int, set[int]] = {}
        #: The timers of a dump that a contact read after the trial scan had moved them on.
        self._moved: set[str] = set()
        self.rungs: list[LiveRung] = []
        #: The row of each of these rungs, by the id of the rung.
        self._row_of: dict[int, _Row] = {}

    def run(self, tags: Sequence[str]) -> None:
        """Collect the rungs, those of the asked tags first and the nearest ones next.

        For one tag, the rungs that the scan did not run come last.  Before them, a rung with
        power comes first, and then the ones that need the fewest contacts to change.

        One rung can hold instructions for several goals.  It has one place in the answer, the
        first, and shows them all.  So does a loop, and its rungs stay in their order.
        """
        groups: list[list[_Row]] = []
        todo: deque[_Goal] = deque(("tag", name, 0) for name in tags)
        while todo:
            goal = todo.popleft()
            if goal in self._seen:
                continue
            self._seen.add(goal)
            group: list[_Row] = []
            found: list[LiveRung] = []
            for index in self._leading_to(*goal):
                for row, places in self._choose(index, goal):
                    if len(places) == len(row.chosen):
                        group.append(row)
                    found += self._entries(row, places)
            groups.append(group)
            todo += [back for rung in _nearest(found) for back, _use in self._leads_back(rung)]
        loops: set[int] = set()
        for group in groups:
            blocks: list[list[LiveRung]] = []
            for row in group:
                rows = [row]
                if row.loop is not None:
                    if id(row.loop) in loops:
                        continue
                    loops.add(id(row.loop))
                    rows = [each for each in self._rows[row.index] if each.loop is row.loop]
                drawn = [(r, each) for each in rows if each.chosen for r in self._entries(each)]
                self._row_of |= {id(rung): each for rung, each in drawn}
                shown = [rung for rung, _row in drawn]
                blocks += [shown] if row.loop is not None else [[rung] for rung in shown]
            blocks.sort(key=lambda block: min(map(_distance, block)))
            self.rungs += [rung for block in blocks for rung in block]

    def reasons(self, tags: Sequence[str]) -> list[list[LiveReason]]:
        """Return why each rung of the answer is in it, in the order of the rungs."""
        places: dict[_Row, list[int]] = {}
        #: How the rungs use each goal, with the places of the rungs that use it so.
        uses: dict[_Goal, dict[LiveReason, list[int]]] = {
            ("tag", name, 0): {LiveReason("asked", tag=name): []} for name in tags
        }
        for at, rung in enumerate(self.rungs):
            places.setdefault(self._row_of[id(rung)], []).append(at)
            for goal, use in self._leads_back(rung):
                # A dict, because two contacts of a rung can say the same.
                by = uses.setdefault(goal, {}).setdefault(use, [])
                if at not in by[-1:]:
                    by.append(at)
        found: list[dict[LiveReason, list[int]]] = [{} for _rung in self.rungs]
        for goal, by_use in uses.items():
            # No rung writes an input, so that goal has no rows.
            led_to = self._led_to.get(goal, {})
            for row, loop in led_to.items():
                # The rungs in the loop that write the tag speak for its For and its break.
                inside = [
                    at
                    for each in (led_to if loop else ())
                    if not led_to[each] and any(row.loops[-1] is one for one in each.loops)
                    for at in places[each]
                ]
                for at in places[row]:
                    writers = [self.rungs[each] for each in inside or [at]]
                    elsewhere = goal[0] == "tag" and all(
                        self._aims_elsewhere(each, goal[1]) for each in writers
                    )
                    for use, by in by_use.items():
                        reason = replace(use, loop=loop, aims_elsewhere=elsewhere)
                        found[at].setdefault(reason, []).extend(by)
        return [
            [replace(each, rungs=tuple(sorted(by))) for each, by in reasons.items()]
            for reasons in found
        ]

    def _aims_elsewhere(self, rung: LiveRung, name: str | None) -> bool:
        """Return whether only pointers of a rung can write a tag, and none aims at it."""
        row = self._row_of[id(rung)]
        for box, at in zip(rung.instructions, sorted(row.chosen), strict=True):
            instr = row.instructions[at]
            if name not in row.chosen[at] or isinstance(instr, _LEAVES_A_PASS):
                continue
            fixed = {tag.name for tag in instruction_written_tags(instr)}
            fixed.update(instruction_fault_writes(instr))
            if not _pointers(instr) or name in fixed.union(box.aims):
                return False
            # In a loop, the pointer can have aimed at the tag in an earlier pass.
            runs = [r for r in self._runs_of(row.rung) if self._call_of[id(r)] == rung.run]
            writes = [w for run in runs for w in self._scan.journal.writes_for_run(run)]
            if any(w.transition.tag_name == name and instruction_of(w) is instr for w in writes):
                return False
        return True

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

    def _leads_back(self, rung: LiveRung) -> Iterator[tuple[_Goal, LiveReason]]:
        """Yield what a rung leads back to, and how the rung uses it."""
        subroutine = rung.subroutine
        if subroutine is not None:
            yield ("call", subroutine, 0), LiveReason("call", subroutine=subroutine)
        returns = LiveReason("return", subroutine=subroutine)
        yield ("return", subroutine, rung.rung_index), returns
        contacts = rung.conditions.contacts(passing=rung.powered is True)
        used = [(LiveReason("contact", on=each.on), each.values) for each in contacts]
        for name, pin in rung.pins.items():
            used += [(LiveReason("pin", pin=name, on=c.on), c.values) for c in pin.contacts()]
        for use, values in (*used, (LiveReason("read"), rung.reads)):
            for value in values:
                yield ("tag", value.tag_name, 0), replace(use, tag=value.tag_name)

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

    def _choose(self, index: int, goal: _Goal) -> list[tuple[_Row, list[int]]]:
        """Note the instructions of a rung that lead to a goal.

        Return the rows in which there are some that no earlier goal led to, with their places.
        """
        kind, name, _before = goal
        every = [(row, at) for row in self._rows[index] for at in range(len(row.instructions))]
        found = [
            (row, at)
            for row, at in every
            if self._leads(row.instructions[at], index, kind, name, row.loops[-1:])
        ]
        label = name if kind == "tag" and name else "a call" if kind == "call" else "a return"
        fresh: dict[_Row, list[int]] = {}
        led_to = self._led_to.setdefault(goal, {})
        for row, at in found or every:
            instr = row.instructions[at]
            loop = isinstance(instr, (ForLoopInstruction, *_LEAVES_A_PASS))
            loop = loop and not self._reaches(instr, index, kind, name)
            led_to[row] = loop and led_to.get(row, True)
            if at not in row.chosen:
                fresh.setdefault(row, []).append(at)
            row.chosen.setdefault(at, []).append(label)
            if label not in row.leads_to:
                row.leads_to.append(label)
        return list(fresh.items())

    def _entries(self, row: _Row, places: list[int] | None = None) -> list[LiveRung]:
        """Return how each call of the subroutine solved a rung, or the only solve of a main rung.

        An entry has the instructions at *places*, or all that the walk chose.  In a loop, it
        shows the last pass that reached the rung.  A later pass can miss it, for example when
        the loop is in another loop and its count is then 0.
        """
        places = sorted(row.chosen) if places is None else places
        entries: list[LiveRung] = []
        for call, run in (self._last_runs(row) or {1: None}).items():
            entry = replace(self._entry(row, places, run), run=call)
            entries += [] if entry in entries else [entry]
        return entries

    def _last_runs(self, row: _Row) -> dict[int, RungRun]:
        """Return the last run of a rung in each call of its subroutine, by the number of the call."""
        runs = self._runs_of(row.rung)
        reached = [r for r in runs if row.alone is None or id(row.alone) in self._ran_in(r)]
        return {self._call_of[id(run)]: run for run in reached}

    def crumbs(self, rung: LiveRung, crumbs: Crumbs) -> RungCrumbs:
        """Return the crumb of each value in a rung of the answer."""
        row, scan, found = self._row_of[id(rung)], self._scan, RungCrumbs()
        run = self._last_runs(row).get(rung.run)
        for values, by, _on in reads_of(rung, [row.instructions[at] for at in sorted(row.chosen)]):
            for value in values:
                name = value.tag_name
                # A rung that the scan did not run shows the values after the scan.
                late = run is None or name not in scan.last_writes
                end = math.inf if late else crumbs.end(scan, run, by, name)
                found.add(value, crumbs.in_scan(scan, value, end))
        return found

    def _ran_in(self, run: RungRun) -> set[int]:
        """Return the id of each instruction that a run of a rung reached, those in a loop too."""
        if id(run) not in self._executed:
            todo: list[Any] = [*run.body]
            for item in todo:
                if isinstance(item, (InstructionRun, LoopIterationRun)):
                    todo += item.body
            ran = {id(item.instruction) for item in todo if isinstance(item, InstructionRun)}
            self._executed[id(run)] = ran
        return self._executed[id(run)]

    def _writes_of(self, instr: Any) -> tuple[set[str], set[str], list[Any]]:
        """Return the tags that an instruction names or stored in, and its fault flags.

        The program does not name the tags that a pointer into a large block can reach.  The
        last item lists the pointers of an instruction that stored nothing.
        """
        if id(instr) not in self._written:
            written, _reads, faults = _extract_instruction_writes(instr, {})
            stored = self._stored.get(id(instr), set())
            pointers = [] if stored - faults else _pointers(instr)
            self._written[id(instr)] = written | (stored - faults), faults, pointers
        return self._written[id(instr)]

    def _leads(
        self, instr: Any, index: int, kind: str, name: str | None, loops: Sequence[Any] = ()
    ) -> bool:
        """Return whether an instruction leads to a goal.  *loops* holds the loop around it."""
        if isinstance(instr, _LEAVES_A_PASS):
            # It can skip only what is in its own loop.
            return any(self._leads(loop, index, kind, name) for loop in loops)
        if isinstance(instr, ForLoopInstruction) and any(
            self._leads(each, index, kind, name) for each in instr.instructions
        ):
            return True
        return self._reaches(instr, index, kind, name)

    def _reaches(self, instr: Any, index: int, kind: str, name: str | None) -> bool:
        """Return whether an instruction itself writes the tag, makes the call or returns early."""
        if kind != "tag":
            called = isinstance(instr, CallInstruction) and instr.subroutine_name == name
            return called if kind == "call" else _returns(instr)
        assert name is not None
        written, faults, _aims = self._writes_of(instr)
        # A pointer counts for its whole block.  It can have stored the value in an earlier scan
        # and moved on since, or a patch aimed it where the program does not.
        return name in written | faults or any(
            index in self._pdg.pointer_writers_of(name, (dest.block,)) for dest in _pointers(instr)
        )

    def _entry(self, row: _Row, places: list[int], run: RungRun | None) -> LiveRung:
        node, scan = self._pdg.rung_nodes[row.index], self._scan
        view: Any = _View(scan.tags, scan.system) if run is None else run.view
        pins: dict[str, LiveGroup] = {}
        boxes = []
        writes: set[str] = set()
        for instr in row.instructions:
            written, _faults, pointers = self._writes_of(instr)
            writes |= written.union(*(aimed_at(dest, view) for dest in pointers))
        for at in places:
            instr, names = row.instructions[at], [n for n in row.chosen[at] if n not in _NO_TAG]
            # These are listed only when they lead to the answer: a fault flag, and a tag that a
            # pointer can have written before this scan.
            _written, faults, pointers = self._writes_of(instr)
            writes.update(names if pointers else faults.intersection(names))
            tags, memory = self._read_by(run, instr)
            box = _View(tags, view, memory)
            own, on_pins = own_state(instr), set()
            for pin, condition in _pins(instr):
                pins[pin] = self._group(conditions_to_sp([condition]), lambda _, v=box: v)
                on_pins |= {v.tag_name for each in pins[pin].contacts() for v in each.values}
            reads = [
                self._value(tag, scan.tags.get(tag, value) if tag in own else value)
                for tag, value in (tags or _operands(instr, view)).items()
                if tag not in on_pins
            ]
            aims = [t for dest in instruction_write_targets(instr) for t in aimed_at(dest, box)]
            writes.update(aims)
            stored = aims or [tag.name for tag in instruction_written_tags(instr)]
            if len(stored) == len(reads):
                # A block copy reads one element for each that it stores.  Show those first
                # that lead to a goal.
                pairs = zip(reads, stored, strict=True)
                reads = [read for read, _name in sorted(pairs, key=lambda p: p[1] not in names)]
            text = self._text(instr, names, aims)
            boxes.append(LiveInstruction(text, tuple(reads), tuple(row.chosen[at]), tuple(aims)))
        tree = row.rung.sp_tree() if run is None else run.sp_tree()
        view_of = (lambda _: view) if run is None else run.condition_view
        conditions = self._group(tree, view_of)
        source = row.alone or row.rung
        return LiveRung(
            subroutine=node.subroutine,
            rung_index=node.rung_index,
            branch_path=node.branch_path,
            # The graph gives a rung in a loop the line of the rung around the loop.
            source_file=source.source_file or node.source_file,
            source_line=source.source_line or node.source_line,
            powered=conditions.on if run is None else scan.state(run),
            ran=run is not None or not scan.ran,
            leads_to=tuple(row.leads_to),
            writes=tuple(sorted(writes)),
            instructions=tuple(boxes),
            others=len(row.instructions) - len(places),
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

    def _text(self, instr: Any, names: list[str], aims: list[str]) -> str:
        """Return an instruction as its author wrote it, without its pins."""
        if isinstance(instr, CallInstruction):
            return f'call("{instr.subroutine_name}")'
        if _returns(instr) or isinstance(instr, _LEAVES_A_PASS):
            return dsl_call(instr)
        # The renderer writes the names only for an instruction that it cannot write in full.
        text = render_instruction(instr, ", ".join(self._name(name) for name in names))[0]
        for pin, _field in type(instr)._call_chained:
            text = re.sub(rf"\.{pin}\(.*$", "", text)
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
        values = [self._value(name, value) for name, value in names.items()]
        now = {each.tag_name: each.value for each in values}
        if self._scan.trial and on is not None and not edge:
            if bool(condition.evaluate(_View(now, view))) != on:
                # The scan moved a timer on, and that decided the contact.
                self._moved |= {n for n, v in names.items() if value_changed(now[n], v)}
                values = [LiveValue(n, self._name(n), v) for n, v in names.items()]
        return LiveContact(
            kind=edge or ("compare" if sides else "nc" if text.startswith("~") else "no"),
            text=text,
            operands=(sides[1], sides[3]) if sides else tuple(self._name(name) for name in names),
            operator=sides[2] if sides else None,
            immediate=immediate,
            values=tuple(values),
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
        if unknown or (scan.trial and write and name in own_state(instruction_of(write))):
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
            and name not in scan.unknown
            and (name in self._moved or name not in own_state(instruction_of(write)))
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
#: The goals of a rung that are not tags.
_NO_TAG = ("a call", "a return")
_COMPARISON = re.compile(r"(.+?) (==|!=|<=|>=|<|>) (.+)")


def _distance(rung: LiveRung) -> tuple[bool, bool, int]:
    """Return the sort key that puts the rungs that ran, had power or lack little first."""
    return not rung.ran, rung.powered is not True, rung.conditions.missing()


def _nearest(rungs: Iterable[LiveRung]) -> list[LiveRung]:
    return sorted(rungs, key=_distance)


def _returns(instr: Any) -> bool:
    return isinstance(instr, ReturnInstruction)


def _pointers(instr: Any) -> list[Any]:
    """Return the destinations that a pointer picks."""
    pointed = (IndirectRef, IndirectExprRef, IndirectBlockRange)
    return [dest for dest in instruction_write_targets(instr) if isinstance(dest, pointed)]


def _rows_of(index: int, rung: Rung) -> list[_Row]:
    """Return the rungs that CLICK draws for a rung of the program, in their order."""
    rows: list[_Row] = []

    def add(holder: Rung, items: Iterable[Any], loops: tuple[Any, ...], directly: bool) -> None:
        own = _Row(index, holder, loops)
        for item in items:
            if isinstance(item, Rung):
                add(item, item._execution_items, loops, False)
            elif isinstance(item, ForLoopInstruction):
                rows.append(_Row(index, holder, (*loops, item), item, [item]))
                add(holder, item.body, (*loops, item), True)
            elif directly:
                rows.append(_Row(index, holder, loops, item, [item]))
            else:
                if not own.instructions:
                    rows.append(own)
                own.instructions.append(item)

    add(rung, rung._instructions, (), False)
    return rows


def _pins(instr: Any) -> Iterator[tuple[str, Any]]:
    """Yield the name and the condition of each pin of a box, except the one on its rung."""
    for name in type(instr)._conditions:
        value = getattr(instr, name, None)
        if value is None or _is_power_field(instr, name):
            continue
        if isinstance(value, (list, tuple)):
            events = enumerate(value, start=1)
            yield from ((f"event {step}", each) for step, each in events if each is not None)
        else:
            yield name.removesuffix("_condition"), value


def _operands(instr: Any, view: Any) -> dict[str, Any]:
    """Return the tags that say on *view* what an instruction would store and where."""
    reader = Reader(view)
    for dest in instruction_write_targets(instr):
        aimed_at(dest, reader)
    todo = [getattr(instr, each) for each in (*type(instr)._reads, *type(instr)._exclusive_fields)]
    while todo:
        value = operand_object(todo.pop(0))
        if isinstance(value, (list, tuple)):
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
