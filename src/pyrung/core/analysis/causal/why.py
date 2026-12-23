"""Explain why tags hold their present values: ``why()`` mode.

``cause()`` explains the last change of a tag.  ``why()`` says what is true now.  It reads the
exact record of one scan, and every line of the answer says what that scan did.

The walk starts at the value that a tag has at the end of the scan.  The rung that stored it
gets a step, and the walk goes on from the contacts and the values that this rung read.  Each
other rung that writes the tag gets a step too, because it would change the value or holds it
as well.  Two kinds of rung that is off are only counted (:meth:`_Walk._fold`).

A value is held when no rung stored it in this scan, or when only rungs that read it back did.
One scan does not show where such a value came from.  :meth:`_Walk._hold` names the inputs and
the rungs that can have set it.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from pyrung.core._messages import internal_error
from pyrung.core.analysis.pdg import resolve_rung
from pyrung.core.analysis.sp_tree import attribute, evaluate_sp
from pyrung.core.analysis.write_sites import instruction_writes_tag
from pyrung.core.condition import BitCondition, NormallyClosedCondition
from pyrung.core.crossing import UNKNOWN, Affine, CrossingContext, Literal
from pyrung.core.instruction.coils import OutInstruction, ResetInstruction
from pyrung.core.instruction.control import ForLoopInstruction
from pyrung.core.state import value_changed

from ._scan_record import (
    EDGES,
    Read,
    Reader,
    _Values,
    aimed_at,
    instruction_of,
    own_memory,
    own_state,
    reset_is_on,
)
from .models import (
    CausalChain,
    ChainStep,
    Folded,
    Held,
    Setter,
    StepKind,
    TrailEnd,
    Transition,
    ValueRead,
    rung_label,
)
from .support import _collect_sp_leaves

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph, RungNode
    from pyrung.core.executor import RungRun
    from pyrung.core.program import Program
    from pyrung.core.rung import Rung
    from pyrung.core.state import SystemState

    from ._rung_writes import RungWrite
    from ._scan_record import ScanRecord


def why_cause(
    scan: ScanRecord,
    logic: list[Rung],
    state: SystemState,
    tags: list[str],
    pdg: ProgramGraph,
    *,
    program: Program | None = None,
    frontier: Callable[[str], bool] | None = None,
    forces: Mapping[str, Any] | None = None,
) -> CausalChain:
    """Build a diagnostic causal chain for the present state.

    Args:
        scan: The record of the scan that ended in *state*, or of a trial scan
            that starts from it.
        logic: The program's main rung list (kept for API compat;
            ignored when *program* is provided).
        state: Frozen PLC state (snapshot).
        tags: Tag names to explain (at least one).
        pdg: Static program dependency graph.
        program: Program for full subroutine resolution.
        frontier: Optional termination predicate.  When provided and
            ``frontier(tag_name)`` is True, the backward walk terminates
            at that tag — classified as a conjunctive root, exactly like
            the no-writers (external input) case — even though the tag
            has writers.  ``None`` preserves the default behavior
            (terminate only at external inputs).
        forces: The session's active forces, tag name to value.  A force in
            effect is the root of its tag.  The walk still shows the tag's
            rungs, since they are what the logic does.

    Returns:
        A ``CausalChain`` with ``mode='why'``.
    """
    forces = forces or {}
    resolver = _RungResolver(program, list(logic) if program is None else program.rungs)
    walk = _Walk(resolver, state, pdg, scan, forces, frontier)
    for tag_name in tags:
        walk.run(tag_name)
    walk.hold_loops()

    explained = [Transition(t, state.scan_id, None, walk.value(t)) for t in tags]
    choice_labels: dict[str, dict[Any, str]] = {}
    for name, tag_obj in pdg.tags.items():
        choices = getattr(tag_obj, "choices", None)
        if choices:
            choice_labels[name] = dict(choices.items())

    # What can have set a held value names some of these rungs already.
    named = {held.tag_name: held.rungs() for held in walk.held}
    folded = []
    for each in walk.folded:
        rungs = each.rungs
        if each.kind == "same":
            rungs = tuple(rung for rung in rungs if rung not in named.get(each.tag_name, ()))
        if rungs:
            folded.append(replace(each, rungs=rungs))

    starters = dict.fromkeys(name for held in walk.held for name in held.inputs)
    chain = CausalChain(
        effect=explained[0],
        mode="why",
        steps=walk.steps,
        conjunctive_roots=list(walk.roots.values()),
        ambiguous_roots=[Transition(t, state.scan_id, None, walk.value(t)) for t in starters],
        effects=explained if len(tags) > 1 else [],
        choice_labels=choice_labels,
        resets=[each for name, each in walk.resets.items() if name not in walk.roots],
        held=walk.held,
        folded=folded,
        ends=list(walk.ends),
        complete=not walk.ends,
    )
    for name in chain.tags():
        if name in forces:
            in_effect = chain.forced if walk.is_forced(name) else chain.force_pending
            in_effect[name] = forces[name]
    return chain


class _RungResolver:
    """Resolve any PDG node to its ``Rung`` — main or subroutine.

    Delegates to :func:`~pyrung.core.analysis.pdg.resolve_rung` when a
    full *program* is available, with a fallback for the legacy
    ``program=None`` path (main rungs only).
    """

    __slots__ = ("_program", "_main")

    def __init__(self, program: Program | None, main_rungs: list[Rung]) -> None:
        self._program = program
        self._main = main_rungs

    def resolve(self, node: RungNode) -> Rung:
        if self._program is not None:
            result = resolve_rung(self._program, node)
            if result is not None:
                return result
            where = node.subroutine or "main"
            raise LookupError(
                internal_error(f"why() found no rung at index {node.rung_index} of {where}")
            )
        if node.subroutine is not None:
            raise LookupError(
                internal_error(
                    f"why() has no program to look up rung index {node.rung_index} of "
                    f"{node.subroutine}"
                )
            )
        rung = self._main[node.rung_index]
        for branch_idx in node.branch_path:
            rung = rung._branches[branch_idx]
        return rung


_INSTRUCTION_LABELS: dict[str, str] = {
    "OutInstruction": "out",
    "LatchInstruction": "latch",
    "ResetInstruction": "reset",
    "CopyInstruction": "copy",
    "CalcInstruction": "math",
    "OnDelayInstruction": "on_delay",
    "OffDelayInstruction": "off_delay",
    "CountUpInstruction": "count_up",
    "CountDownInstruction": "count_down",
    "EventDrumInstruction": "event_drum",
    "TimeDrumInstruction": "time_drum",
    "TimeEventDrumInstruction": "time_event_drum",
    "ToggleInstruction": "toggle",
    "DebounceInstruction": "debounce",
    "FlasherInstruction": "flasher",
    "TimedInstruction": "timed",
    "FillInstruction": "fill",
    "BlockCopyInstruction": "blockcopy",
    "PackBitsInstruction": "pack_bits",
    "PackTextInstruction": "pack_text",
    "UnpackToBitsInstruction": "unpack_to_bits",
    "PackWordsInstruction": "pack_words",
    "UnpackToWordsInstruction": "unpack_to_words",
    "SearchInstruction": "search",
    "ShiftInstruction": "shift",
    "FunctionCallInstruction": "run_function",
    "EnabledFunctionCallInstruction": "run_enabled_function",
    "ModbusSendInstruction": "send",
    "ModbusReceiveInstruction": "receive",
    "ForLoopInstruction": "forloop",
}

#: These store a value that no tag of the program holds.
_ANSWERS_FROM_OUTSIDE = {"run_function", "run_enabled_function", "receive", "send"}


def _instruction_label(instr: Any) -> str:
    """Return the DSL name of the instruction, or "write" for a rung whose writer is unknown."""
    if instr is None:
        return "write"
    cls_name = type(instr).__name__
    base = cls_name.replace("Oneshot", "")
    return _INSTRUCTION_LABELS.get(cls_name, _INSTRUCTION_LABELS.get(base, cls_name))


_SYSTEM = ("sys.", "rtc.")

#: Stands for any value of a tag.
_ANY: Any = object()


@dataclass
class _Node:
    """A value that the walk explains, with the values that its rung read.

    The value is the one that *write* stored, or without a write the one that a tag had
    before the scan or has after it.
    """

    name: str
    write: RungWrite | None = None
    causes: list[Any] = field(default_factory=list)


class _Walk:
    """Walks backward from the asked tags, and collects the steps and where each path ends."""

    def __init__(
        self,
        resolver: _RungResolver,
        state: SystemState,
        pdg: ProgramGraph,
        scan: ScanRecord,
        forces: Mapping[str, Any],
        frontier: Callable[[str], bool] | None,
    ) -> None:
        self._resolver = resolver
        self._tags = state.tags
        self._scan_id = state.scan_id
        self._pdg = pdg
        self._scan = scan
        self._forces = forces
        self._frontier = frontier
        self._runs: dict[int, list[RungRun]] = {}
        for run in scan.journal.runs:
            self._runs.setdefault(id(run.rung), []).append(run)
            # The graph knows a loop's body only as a part of the rung that holds the loop.
            holder: RungRun | None = run
            while holder is not None and holder.kind == "loop_body":
                holder = scan.journal.parent_run(holder)
            if holder is not None and holder is not run:
                self._runs[id(holder.rung)].append(run)
        self._branches = {id(resolver.resolve(n)): n.branch_path for n in pdg.rung_nodes}
        self._asked: set[str] = set()
        # An element behind a pointer can be missing from both the graph and the state.
        self._read_values: dict[str, Any] = {}
        self._nodes: dict[Any, _Node] = {}
        self._story: list[Any] = []
        self._others: list[tuple[str, int, bool]] = []
        self._step_keys: set[Any] = set()
        self.steps: list[ChainStep] = []
        self.roots: dict[str, Transition] = {}
        self.resets: dict[str, Transition] = {}
        self.ends: dict[TrailEnd, None] = {}
        self.held: list[Held] = []
        self.folded: list[Folded] = []

    def run(self, tag_name: str) -> None:
        """Walk backward from *tag_name*.

        The steps land in reading order.  The rungs that stored each value come first, along
        one path after the other.  The rungs that only would change a value come after them.
        """
        self._asked.add(tag_name)
        self._reach(None, ("tag", tag_name), _Node(tag_name))
        while self._story or self._others:
            if not self._story:
                others, self._others = self._others, []
                for each in others:
                    self._show_other(*each)
                self._story.reverse()
                continue
            key = self._story.pop()
            before = len(self._story)
            node = self._nodes[key]
            if key[0] == "tag":
                self._explain_present(node)
            else:
                assert node.write is not None
                self._show_run(node, node.write.run, instruction_of(node.write))
            # The last one pushed is walked first.
            self._story[before:] = reversed(self._story[before:])

    # -- Values --------------------------------------------------------------------

    def value(self, name: str) -> Any:
        value = self._tags.get(name)
        return self._default(name) if value is None else value

    def _default(self, name: str) -> Any:
        tag = self._pdg.tags.get(name)
        return self._read_values.get(name) if tag is None else tag.default

    def is_forced(self, name: str) -> bool:
        """Return whether a force set the tag's present value."""
        return name in self._forces and not value_changed(self.value(name), self._forces[name])

    def _is_input(self, name: str) -> bool:
        return not self._pdg.writers_in_any_run_of(name)

    def _is_named_constant(self, name: str) -> bool:
        """Return whether the tag is a constant with a name, which explains no more than 5 does."""
        tag = self._pdg.tags.get(name)
        return tag is not None and tag.readonly and not name.startswith(_SYSTEM)

    # -- The walk --------------------------------------------------------------------

    def _reach(self, parent: _Node | None, key: Any, node: _Node) -> None:
        if parent is not None:
            parent.causes.append(key)
        if key not in self._nodes:
            self._nodes[key] = node
            self._story.append(key)

    def _follow(self, node: _Node, read: Read) -> None:
        """Go on from the write whose value a rung read."""
        name = read.tag_name
        if self._is_named_constant(name):
            return
        if name in self._scan.missing:
            self._end(name, None, "not_in_dump")
            return
        self._read_values.setdefault(name, read.value)
        last = self._scan.last_write(name)
        if last is not None and isinstance(instruction_of(last), ForLoopInstruction):
            # A loop counts its own index.
            return
        if read.resolved and last is None:
            self.roots.setdefault(name, Transition(name, self._scan_id, None, read.value))
        elif self.is_forced(name) or not read.known or last is None:
            self._reach(node, ("tag", name), _Node(name))
        elif read.written_at not in (None, last.ordinal):
            write = self._scan.journal.write_at_ordinal(read.written_at)
            self._reach(node, ("write", read.written_at), _Node(name, write))
        elif read.written_at is None and value_changed(read.value, last.transition.to_value):
            self._end(name, read.value, "earlier_scan")
            if value_changed(read.value, self._default(name)):
                self._hold(name, read.value, {name})
        else:
            self._reach(node, ("tag", name), _Node(name))

    def _end(self, name: str, value: Any, kind: Any) -> None:
        self.ends[TrailEnd(name, value, kind)] = None

    def _transition(self, read: Read) -> Transition:
        return Transition(
            read.tag_name,
            self._scan_id,
            None,
            read.value,
            edge=read.edge,
            known=read.known,
            constant=self._is_named_constant(read.tag_name),
        )

    def _explain_present(self, node: _Node) -> None:
        """Explain the value that a tag has at the end of the scan."""
        name, value, scan = node.name, self.value(node.name), self._scan
        write = scan.last_write(name)
        writers = self._writers(name)
        stops_here = self._frontier is not None and self._frontier(name)
        may_write = write is not None or writers or self._pdg.all_writers_of(name)
        if self.is_forced(name) or stops_here or not may_write:
            self.roots.setdefault(name, Transition(name, self._scan_id, None, value))
            for index in writers if self.is_forced(name) else ():
                self._show_other(name, index, True)
            return
        if not scan.ran:
            self._end(name, value, "no_scan")
            self._hold(name, value, {name}, brief=name not in self._asked)
            self._show_writers(name, value, None, writers)
            return
        run = instr = None
        if write is not None:
            node.write, run, instr = write, write.run, instruction_of(write)
        else:
            run, instr = self._keeper(name, writers)
        if name in scan.unknown:
            self._end(name, value, "not_in_dump")
            if not any(id(self._rung(index)) in self._runs for index in writers):
                self._hold(name, value, {name})
        elif run is None:
            at_default = not value_changed(value, self._default(name))
            self._end(name, value, "default" if at_default else "kept")
            shown = name not in self._asked and writers.keys() >= self._pdg.all_writers_of(name)
            self._hold(name, value, {name}, brief=at_default and shown)
        elif (
            write is not None
            and value_changed(write.transition.to_value, value)
            and name not in own_state(instr)
        ):
            self._end(name, write.transition.to_value, "changing")
        if run is not None:
            self._show_run(node, run, instr)
        self._show_writers(name, value, run, writers)

    def _keeper(self, name: str, writers: Iterable[int]) -> tuple[RungRun | None, Any]:
        """Return the run of a timer, a counter or a drum that kept the tag as it was.

        Such an instruction decides the tag in each scan, whether or not it stores it again.
        """
        found: tuple[RungRun | None, Any] = None, None
        for index in writers:
            instr = self._writing_instruction(index, name)
            for run in self._runs.get(id(self._rung(index)), ()):
                if name in own_memory(instr) and (found[0] is None or run.enabled):
                    found = run, instr
        return found

    def _show_writers(
        self, name: str, value: Any, shown: RungRun | None, writers: dict[int, bool]
    ) -> None:
        """Put off the steps of the other rungs that write the tag, and count what is folded."""
        folded: dict[str, list[str]] = {}
        for index, unsure in writers.items():
            if any(run is shown for run in self._runs.get(id(self._rung(index)), ())):
                continue
            kind = self._fold(name, value, index)
            if kind is None:
                self._others.append((name, index, unsure))
            else:
                node = self._pdg.rung_nodes[index]
                folded.setdefault(kind, []).append(rung_label(node.rung_index, node.subroutine))
        for kind, rungs in folded.items():
            self.folded.append(Folded(name, kind, tuple(dict.fromkeys(rungs))))  # ty: ignore[invalid-argument-type]

    def _fold(self, name: str, value: Any, index: int) -> str | None:
        """Return why a rung that is off does not matter for the tag's value, or None.

        A rung that waits for another value of the tag itself cannot turn on now, whatever
        the other contacts do.  A rung that would store the value that is there changes nothing.
        """
        rung = self._rung(index)
        runs = self._runs.get(id(rung), [])
        if not self._scan.ran and self._scan.contacts_now(rung)[0] is not False:
            return None
        if any(self._scan.state(run) is not False or self._scan.writes(run, name) for run in runs):
            return None
        if not self._can_store(index, name, lambda made: value_changed(made, value)):
            return "same"
        view = runs[-1].condition_view if runs else lambda _condition: _Values(self._tags)

        def can_be_on(condition: Any) -> bool:
            reader = Reader(view(condition))
            return bool(condition.evaluate(reader)) or name not in reader.names

        tree = rung.sp_tree()
        return None if tree is None or evaluate_sp(tree, can_be_on) else "waits"

    def _show_run(self, node: _Node, run: RungRun, instr: Any) -> None:
        """Add the step of the run that decided a value, and go on from what it read."""
        scan, write, name = self._scan, node.write, node.name
        own = own_state(instr)
        value = self.value(name)
        # The trial scan of a dump moves a timer on.  The dump holds what is true now.
        if write is not None and (name not in own or scan.last_write(name) is not write):
            value = write.transition.to_value
        reads = scan.instruction_reads(run, instr) if write is None else scan.operands(write)
        reads = [read for read in reads if not self._is_named_constant(read.tag_name)]
        state = scan.state(run)
        kind: StepKind = "attributed"
        rows = list(scan.rows_of(run))
        if reset_is_on(instr, reads) and name not in _rung_bits(instr):
            # The reset alone decides the value.  What the rung would count does not matter.
            names = self._reset_names(instr)
            reads = [read for read in reads if read.tag_name in names]
            kind, rows = "reset_active", rows[1:]
        elif state is None if write is None else scan.is_unsure(write):
            kind = "maybe"
        elif isinstance(instr, ResetInstruction):
            kind = "reset_active"
        elif own and state is False and value is not True:
            keeps = value is False or hasattr(instr, "reset_condition") or not value
            kind = "latch_blocked" if keeps else "attributed"
        elif own and state and (value is False or (write is None and value is not True)):
            kind = "waiting"
        elif write is not None and scan.last_write(name) is write:
            # A rung that depends on a clock can have stored the value of the dump after it.
            if value_changed(value, self.value(name)):
                after = name in scan.unknown and not scan.depends(run)
                kind = "overwritten" if after else "transient"
        # An out() stores the state of its rung, so the dump shows that state.
        shown = self.value(name) if name in scan.unknown else value
        on = bool(shown) if isinstance(instr, OutInstruction) else None
        triggers = [r for row in rows for r in scan.contacts(row, on if row is run else True)]
        triggers += scan.early_contacts(row.rung_id for row in rows)
        if (id(run), id(instr)) in self._step_keys and name in own_memory(instr):
            # The step for another tag of this timer or counter says the same.
            return
        self._step_keys.add((id(run), id(instr)))
        self._add_step(name, value, run, triggers, reads, kind, instr)
        self._follow_all(node, triggers, reads, instr)

    def _follow_all(
        self, node: _Node, triggers: Iterable[Read], reads: Iterable[Read], instr: Any
    ) -> None:
        for read in triggers:
            self._follow(node, read)
        resets, own = self._reset_names(instr), own_memory(instr)
        on = reset_is_on(instr, reads)
        for read in reads:
            name, value = read.tag_name, self.value(read.tag_name)
            if name in own:
                others = self._pdg.all_writers_of(name)
                if _has_earlier_counts(instr, name, value) or (value and len(others) > 1):
                    self._end(name, value, "earlier_counts")
                # Another rung can set the count too.
                self._follow(_Node(name), Read(name, value, known=False))
            elif name in resets and not on and self._is_input(name):
                self.resets.setdefault(name, self._transition(read))
            elif (
                name == node.name
                and read.written_at is None
                and node.write is not None
                and value_changed(read.value, node.write.transition.to_value)
            ):
                self._end_of_total(name, read.value)
            else:
                self._follow(node, read)

    def _end_of_total(self, name: str, before: Any) -> None:
        """End the trail at a tag that its own rung reads, as in ``math(X + 1, X)``."""
        if isinstance(before, bool):
            self._end(name, before, "earlier_scan")
        elif value_changed(self.value(name), self._default(name)):
            self._end(name, self.value(name), "earlier_counts")

    def _reset_names(self, instr: Any) -> set[str]:
        from pyrung.core.analysis.pdg import _extract_tag_names

        return _extract_tag_names(getattr(instr, "reset_condition", None), {})

    def _show_other(self, name: str, index: int, unsure: bool) -> None:
        """Show what a rung did that did not store the value last, and go on from its contacts."""
        scan, value = self._scan, self.value(name)
        rung, instr = self._rung(index), self._writing_instruction(index, name)
        runs = self._runs.get(id(rung), [])
        place = self._pdg.rung_nodes[index]
        node = _Node(name)
        reads: list[Read] = []
        resets = isinstance(instr, ResetInstruction)
        blocked: StepKind = "reset_blocked" if resets and value else "latch_blocked"
        wrote = [run for run in runs if scan.writes(run, name)]
        # In a loop, the rung of the body that holds the instruction decides.
        runs = [run for run in runs if any(i is instr for i in run.rung._instructions)] or runs
        on = [run for run in runs if scan.state(run) is not False]
        if self.is_forced(name):
            blocked = "attributed"
        if not runs:
            calls = [
                run
                for caller in self._callers(place.subroutine)
                for run in self._runs.get(id(self._rung(caller)), [])
                if not scan.state(run)
            ]
            triggers = [read for run in calls for read in scan.contacts(run, False)]
            on_now, own = scan.contacts_now(rung)
            if on_now is False:
                triggers = [read for read in triggers if read.known] + own
            else:
                callers = [self._pdg.rung_nodes[each] for each in self._callers(place.subroutine)]
                triggers += own if on_now is None else []
                triggers += scan.early_contacts([place, *callers])
            kind = blocked if triggers else "not_reached"
            kind = kind if all(read.known for read in triggers) else "maybe"
            if not scan.ran:
                kind, triggers, reads = self._show_now(place, index, instr, blocked)
        elif wrote:
            run, write = wrote[-1], scan.writes(wrote[-1], name)[-1]
            instr = instruction_of(write)
            later = [w for w in scan.journal.writes if w.ordinal > write.ordinal]
            # A write that depends on a clock may not have overwritten this one.
            over = [w for w in later if w.transition.tag_name == name and not scan.is_unsure(w)]
            made = write.transition.to_value
            kind = "reset_active" if resets else "attributed"
            if not self.is_forced(name) and any(
                value_changed(each, value)
                for each in (made, *(w.transition.to_value for w in over))
            ):
                kind = "overwritten" if over or not scan.depends(run) else "transient"
            if scan.state(run) is None:
                kind = "maybe"
            stored_on = bool(made) if isinstance(instr, OutInstruction) else True
            rows = scan.rows_of(run)
            triggers = [r for row in rows for r in scan.contacts(row, stored_on or row is not run)]
            triggers += scan.early_contacts(row.rung_id for row in scan.rows_of(run))
            reads = scan.operands(write)
        else:
            run = (on or runs)[-1]
            state = scan.state(run)
            kind = blocked if state is False else "waiting" if state else "maybe"
            # A force hides what the rung did.
            kind = "attributed" if state and self.is_forced(name) else kind
            triggers = scan.contacts(run, bool(on))
            reads = scan.instruction_reads(run, instr)
            aims, moves = self._aim(index, name)
            if aims and name not in aims and not moves:
                kind = "elsewhere" if state else "off_elsewhere"
        reads = [read for read in reads if not self._is_named_constant(read.tag_name)]
        self._add_step(name, value, place, triggers, reads, kind, instr, uncertain=unsure)
        if self.is_forced(name):
            # The scan discards what the rung stores.
            return
        if kind == "reset_blocked":
            for read in list(triggers):
                if self._is_input(read.tag_name) and read.known:
                    self.resets.setdefault(read.tag_name, self._transition(read))
                    triggers.remove(read)
        self._follow_all(node, triggers, reads, instr)

    def _show_now(
        self, place: RungNode, index: int, instr: Any, blocked: StepKind
    ) -> tuple[StepKind, list[Read], list[Read]]:
        """Return the kind, contacts and reads of a rung from the present tags alone."""
        from pyrung.core.analysis.pdg import _extract_instruction_event

        scan = self._scan
        on, triggers = scan.contacts_now(self._rung(index))
        for caller in self._callers(place.subroutine):
            called, contacts = scan.contacts_now(self._rung(caller))
            triggers += [] if called else contacts
            on = on if called else called
        names = set() if instr is None else _extract_instruction_event(instr, index, {}).data_reads
        reads = [Read(each, self.value(each)) for each in sorted(names - own_memory(instr))]
        is_off = on is False and not isinstance(instr, OutInstruction)
        return blocked if is_off else "maybe" if on is None else "present", triggers, reads

    def _add_step(
        self,
        name: str,
        value: Any,
        rung: Any,
        triggers: Iterable[Read],
        reads: Iterable[Read],
        kind: StepKind,
        instr: Any,
        *,
        uncertain: bool = False,
    ) -> None:
        """Add the step of a rung.  *rung* is a run of it, or its place in the program."""
        caller = None
        branch_path = getattr(rung, "branch_path", ())
        unconditional = False
        if hasattr(rung, "rung_id"):
            rows = list(self._scan.rows_of(rung))
            caller = rows[1].rung_id.rung_index if len(rows) > 1 else None
            branch_path, unconditional = self._branches.get(id(rung.rung), ()), not rung.sp_tree()
            rung = rung.rung_id
        else:
            unconditional = self._resolver.resolve(rung).sp_tree() is None
        step = ChainStep(
            transition=Transition(name, self._scan_id, None, value),
            rung_index=rung.rung_index,
            triggers=tuple(self._transition(read) for read in triggers),
            enablers=(),
            fidelity="structural",
            kind=kind,
            instruction=_instruction_label(instr),
            subroutine=rung.subroutine,
            caller_rung_index=caller,
            uncertain=uncertain,
            reads=tuple(
                ValueRead(r.tag_name, None if r.tag_name == name else r.value, r.known)
                for r in reads
                # What a timer or a counter keeps is in its count.
                if r.tag_name not in own_memory(instr) - (own_state(instr) - {name})
            ),
            unconditional=unconditional,
            branch_path=branch_path,
        )
        if repr(step) not in self._step_keys:
            self._step_keys.add(repr(step))
            self.steps.append(step)

    # -- The rungs that write a tag ------------------------------------------------------

    def _rung(self, index: int) -> Rung:
        return self._resolver.resolve(self._pdg.rung_nodes[index])

    def _writers(self, name: str) -> dict[int, bool]:
        """Return the rungs that write the tag, each with whether that is unsure.

        A write through a pointer that lists no targets counts when it stored into the tag, or
        when its rung is off and the pointer aims at the tag.  It is unsure when the rung itself
        moves the pointer first, or when the scan did not reach the rung.
        """
        pdg, scan = self._pdg, self._scan
        found = dict.fromkeys(sorted(pdg.writers_of.get(name, ())), False)
        for index in sorted(pdg.pointer_writers_of(name) - found.keys()):
            runs = self._runs.get(id(self._rung(index)), [])
            if not scan.ran or any(scan.writes(run, name) for run in runs):
                found[index] = not scan.ran
            elif not any(run.enabled for run in runs):
                aims, moves = self._aim(index, name)
                unsure = not runs or bool(moves) or bool(pdg.rung_nodes[index].calls)
                if name in aims or (unsure and index in pdg.unlisted_writers_of(name)):
                    found[index] = unsure
        return found

    def _aim(self, index: int, name: str) -> tuple[set[str], set[str]]:
        """Return where a rung's pointer write stores, and the pointers that the rung moves.

        The first set holds the tags that the pointers of the write aim at as the rung starts.
        """
        from pyrung.core.analysis.pdg import _extract_instruction_writes

        node, rung = self._pdg.rung_nodes[index], self._rung(index)
        dests = self._instructions_for(index, name)
        if not dests:
            return set(), set()
        before = list(_instructions(rung))
        if not any(isinstance(instr, ForLoopInstruction) for instr in before):
            before = before[: before.index(dests[-1])]
        for at, each in enumerate(self._pdg.rung_nodes):
            # The rung's branches can run before the write.
            if at != index and each.rung_index == node.rung_index:
                if each.subroutine == node.subroutine:
                    before += _instructions(self._rung(at))
        moved = {tag for instr in before for tag in _extract_instruction_writes(instr, {})[0]}
        pointers = {tag for instr in dests for tag in _extract_instruction_writes(instr, {})[1]}
        runs = self._runs.get(id(rung), ())
        aims = {tag for run in runs for instr in dests for tag in _aims(instr, run.view)}
        return aims, moved & pointers

    def _callers(self, subroutine: str | None) -> list[int]:
        """Return the rungs that call *subroutine*, and those that call their subroutines."""
        found: list[int] = []
        wanted, seen = [subroutine], {None}
        while wanted:
            callee = wanted.pop()
            if callee in seen:
                continue
            seen.add(callee)
            for site in self._pdg.call_sites():
                if site.callee == callee:
                    found.append(site.node_index)
                    wanted.append(site.caller)
        return found

    def _instructions_for(self, index: int, name: str) -> list[Any]:
        """Return the instructions of the rung that may write the tag."""
        from pyrung.core.analysis.pdg import _extract_instruction_writes
        from pyrung.core.analysis.write_sites import instruction_write_targets

        found = []
        for instr in _instructions(self._rung(index)):
            written, _reads, faults = _extract_instruction_writes(instr, {})
            if name in written or name in faults:
                found.append(instr)
            elif index in self._pdg.pointer_writers_of(name) and any(
                hasattr(dest, "block")
                and index in self._pdg.pointer_writers_of(name, (dest.block,))
                for dest in instruction_write_targets(instr)
            ):
                found.append(instr)
        return found

    def _writing_instruction(self, index: int, name: str) -> Any:
        """Return the last instruction of the rung that may write the tag."""
        return (self._instructions_for(index, name) or [None])[-1]

    def _can_store(self, index: int, name: str, fits: Callable[[Any], bool]) -> bool:
        """Return whether a rung can store a value that *fits*.

        A rung can write the tag more than once.  It counts unless every value that it stores
        is known and none of them fits.
        """
        if name in self._pdg.rung_nodes[index].ote_writes:
            return True
        made = [_value_from(instr, name) for instr in self._instructions_for(index, name)]
        return not made or any(not isinstance(each, Literal) or fits(each.value) for each in made)

    def _copied_from(self, index: int, name: str) -> str | None:
        """Return the tag whose value a plain copy leaves as it is, or None."""
        instrs = self._instructions_for(index, name)
        made = _value_from(instrs[-1], name) if instrs else None
        if not isinstance(made, Affine) or (made.scale, made.offset) != (1, 0):
            return None
        source, tag = self._pdg.tags.get(made.source), self._pdg.tags.get(name)
        plain = source is not None and tag is not None and source.type == tag.type
        return made.source if plain and len(instrs) == 1 else None

    # -- Held values ---------------------------------------------------------------------

    def hold_loops(self) -> None:
        """Name what can have started each loop of rungs that hold each other."""
        reached: dict[Any, set[Any]] = {}
        for key in self._nodes:
            seen: set[Any] = set()
            todo = [key]
            while todo:
                causes = set(self._nodes[todo.pop()].causes) - seen
                seen |= causes
                todo += causes
            reached[key] = seen
        done: set[Any] = set()
        for key in self._nodes:
            if key not in reached[key] or key in done:
                continue
            loop = [each for each in reached[key] if key in reached[each]]
            done.update(loop)
            # A rung that stores its value without the loop holds its tag by itself.
            size = 0
            while size != len(loop):
                size = len(loop)
                names = {self._nodes[each].name for each in loop}
                loop = [each for each in loop if self._needs_loop(self._nodes[each], names)]
            if loop:
                name = next(self._nodes[each].name for each in self._nodes if each in loop)
                self._end(name, self.value(name), "loop")
                self._hold(name, self.value(name), {self._nodes[each].name for each in loop})

    def _needs_loop(self, node: _Node, loop: Collection[str]) -> bool:
        """Return whether a rung would store something else with the tags of *loop* flipped."""
        scan, write = self._scan, node.write
        if write is None:
            return False
        if any(read.tag_name in loop for read in scan.operands(write)):
            return True
        for row in scan.rows_of(write.run):

            def is_on(contact: Any, flipped: Collection[str], row: RungRun = row) -> bool:
                on, names = _flipped(contact, row.condition_view(contact), flipped)
                # A clock that the dump lacks proves nothing.
                return on if scan.missing.isdisjoint(names) else not row.enabled

            tree = row.sp_tree()
            if tree is not None and row.enabled == evaluate_sp(tree, lambda each: is_on(each, ())):
                if row.enabled != evaluate_sp(tree, lambda each: is_on(each, loop)):
                    return True
        return False

    def _hold(self, name: str, value: Any, loop: set[str], brief: bool = False) -> None:
        """Name the inputs and the rungs that can have stored a held value.

        *loop* holds the tags that hold the value.  Something else started them, when they had
        their other values.  A *brief* answer leaves out a list that does not fit on one line.
        The rungs then stay in the count of those that would store the same value.
        """
        if any((held.tag_name, repr(held.value)) == (name, repr(value)) for held in self.held):
            return
        found: dict[str, dict[str, None]] = {}
        known = True
        seen: set[tuple[str, str]] = set()
        todo = deque([(name, value)])
        while todo:
            goal, needed = todo.popleft()
            key = (goal, "any" if needed is _ANY else repr(needed))
            if key in seen or (goal, "any") in seen:
                continue
            seen.add(key)
            for index in self._setters_of(goal, needed):
                wants, certain = self._wants(index, goal, needed, loop)
                known = known and certain
                for each, wanted, reader in wants:
                    if each == name or self._is_named_constant(each):
                        continue
                    if not self._is_input(each):
                        todo.append((each, wanted))
                    elif wanted is _ANY or value_changed(wanted, self.value(each)):
                        node = self._pdg.rung_nodes[reader]
                        label = rung_label(node.rung_index, node.subroutine)
                        found.setdefault(each, {})[label] = None
                    elif each == self._copied_from(index, goal):
                        # The source has the value now.  The rung names it, and the inputs do not.
                        known = False
        inputs = {each: tuple(rungs) for each, rungs in found.items()}
        held = Held(name, value, inputs, known, self._setters(name, value))
        if held.is_short() or not brief:
            self.held.append(held)

    def _setters_of(self, name: str, value: Any) -> list[int]:
        """Return the rungs that can store *value* in the tag."""
        return [
            index
            for index in sorted(self._pdg.all_writers_of(name))
            if value is _ANY or self._can_store(index, name, lambda m: not value_changed(m, value))
        ]

    def _wants(
        self, index: int, name: str, value: Any, loop: Collection[str]
    ) -> tuple[list[tuple[str, Any, int]], bool]:
        """Return what has to change for a rung to store *value*.

        That is each tag with its value and the rung that reads it.  The second value is False
        when the program alone does not name them all.
        """
        from pyrung.core.analysis.pdg import _extract_instruction_event, _extract_tag_names
        from pyrung.core.analysis.write_sites import reads_through_pointer
        from pyrung.core.instruction.resolvers import reads_indexed_element

        found: list[tuple[str, Any, int]] = []
        node, instrs = self._pdg.rung_nodes[index], self._instructions_for(index, name)
        source = self._copied_from(index, name)
        is_out = name in node.ote_writes
        on: bool | None = True
        certain, replaced = True, False
        for instr in instrs:
            own, resets = own_state(instr), self._reset_names(instr)
            certain = certain and not (
                reads_through_pointer(instr) or _instruction_label(instr) in _ANSWERS_FROM_OUTSIDE
            )
            if value is _ANY:
                on = None if own or is_out else on
            elif is_out:
                on = bool(value)
            elif own and not value and resets:
                # Only the reset sets a count to 0 and turns a Done bit off.
                found += [(each, _ANY, index) for each in sorted(resets)]
                on = None
                continue
            elif own and not value:
                on = False
            event = _extract_instruction_event(instr, index, {})
            skip = own | event.writes | (resets if value is not _ANY and value else set())
            if own:
                skip |= _extract_tag_names(getattr(instr, "preset", None), {})
            for each in sorted((event.data_reads | event.condition_reads) - skip):
                found.append((each, value if each == source else _ANY, index))
            if name in event.data_reads - {source} and not isinstance(self.value(name), bool):
                if not replaced:
                    self._end_of_total(name, self.value(name))
            # The rung starts from this value each time, as in copy(0, X) before math(X + 1, X).
            literal = isinstance(_value_from(instr, name), Literal)
            replaced = replaced or (literal and not getattr(instr, "oneshot", False))
        only_reset = on is None and value is not _ANY
        # A one-shot stored its value when the rung turned on, and the rung can still be on.
        # Without a scan, a contact that is on now can have started it too.
        once = not self._scan.ran or any(getattr(instr, "oneshot", False) for instr in instrs)
        rungs = [] if only_reset else [(index, on)]
        rungs += [(caller, True) for caller in self._callers(node.subroutine)]
        for reader, wanted in rungs:
            tree = self._rung(reader).sp_tree()
            if tree is None:
                continue
            view = _Values(self._tags)
            states = {
                id(leaf.condition): _flipped(leaf.condition, view, loop, wanted)
                for leaf in _collect_sp_leaves(tree)
            }

            def state(each: Any, states: Any = states) -> bool:
                return states[id(each)][0]

            leaves = _collect_sp_leaves(tree)
            if wanted is not None:
                done = evaluate_sp(tree, state) == wanted and not once
                leaves = [] if done else attribute(tree, state)
            for leaf in leaves:
                contact = leaf.condition
                certain = certain and not reads_indexed_element(list(vars(contact).values()))
                needed = _ANY
                bit = isinstance(contact, (BitCondition, NormallyClosedCondition))
                if wanted is not None and bit and not once:
                    needed = isinstance(contact, BitCondition) == wanted
                # The source of a copy has to hold the value, whatever the contact needs.
                names = states[id(contact)][1]
                found += [(each, needed, reader) for each in names if each != source]
        return found, certain

    def _setters(self, name: str, value: Any) -> tuple[Setter, ...]:
        """Return the rungs that can store *value*, with what each of them needs."""
        from pyrung.core.analysis.pdg import _extract_tag_names
        from pyrung.core.validation.render import render_instruction, render_rung_args

        found: list[Setter] = []
        for index in self._setters_of(name, value):
            node = self._pdg.rung_nodes[index]
            instr = self._writing_instruction(index, name)
            callers = self._callers(node.subroutine)
            called: list[str] = []
            if len({self._pdg.rung_nodes[each].subroutine for each in callers}) < len(callers):
                # More than one rung calls the subroutine, and one of them is enough.
                callers, called = [], [f"a call to {node.subroutine}"]
            source = self._copied_from(index, name)
            needs = [
                contact
                for each in [index, *callers]
                for contact in self._rung(each)._conditions
                if _extract_tag_names(contact, {}) != {source}
            ]
            text = "write" if instr is None else render_instruction(instr, name)[0]
            needed = ", ".join([render_rung_args(needs)] * bool(needs) + called)
            found.append(Setter(node.rung_index, node.subroutine, text, needed, source))
        return tuple(found)


def _instructions(rung: Rung) -> Iterator[Any]:
    """Yield every instruction of *rung*, with those inside its loops."""
    todo = list(reversed(rung._instructions))
    while todo:
        item = todo.pop()
        yield item
        if isinstance(item, ForLoopInstruction):
            todo += reversed(item.instructions)


def _aims(instr: Any, view: Any) -> list[str]:
    from pyrung.core.analysis.write_sites import instruction_write_targets

    return [name for dest in instruction_write_targets(instr) for name in aimed_at(dest, view)]


def _value_from(instr: Any, name: str) -> Any:
    """Return what *instr* stores in the tag, as far as the program alone shows."""
    from pyrung.core.analysis.crossings import forward

    # A write through a pointer may store something else in this tag.
    listed = instruction_writes_tag(instr, name)
    return forward(instr, name, CrossingContext()) if listed else UNKNOWN


def _flipped(
    condition: Any, view: Any, loop: Collection[str], wanted: bool | None = None
) -> tuple[bool, list[str]]:
    """Return a contact's state with the bits of *loop* flipped, and the tags that it reads.

    An edge that a rung waited for is over, so it counts as not *wanted*.  So does a clock,
    which has had other values.
    """
    reader = Reader(view)
    on = bool(condition.evaluate(reader))
    moves = isinstance(condition, EDGES) or any(name.startswith(_SYSTEM) for name in reader.names)
    if moves and wanted is not None:
        on = not wanted
    elif any(name in loop for name in reader.names):
        bit = isinstance(condition, (BitCondition, NormallyClosedCondition))
        on = not on if bit or wanted is None else on
    return on, list(reader.names)


def _has_earlier_counts(instr: Any, name: str, value: Any) -> bool:
    """Return whether earlier scans may have counted for another reason than this one.

    A timer without a reset starts from 0 each time.  A drum starts at step 1.
    """
    from pyrung.core.analysis.pdg import _extract_tag_names

    if getattr(instr, "reset_condition", None) is None:
        return False
    step = _extract_tag_names(getattr(instr, "current_step", None), {})
    return value > 1 if name in step else not step and bool(value)


def _rung_bits(instr: Any) -> set[str]:
    """Return the CU and CD bits of a counter, which follow its rung."""
    args = (getattr(instr, field, None) for field in ("cu_bit", "cd_bit"))
    return {arg.tag.name for arg in args if arg is not None}
