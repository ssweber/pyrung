"""Explain why tags hold their present values: ``why()`` mode.

``cause()`` explains the last change of a tag.  ``why()`` explains the present state.  It
starts from the write that gave the tag its present value, takes the contacts and the
values that this rung read, and goes on from each of them.  It ends at the inputs.

The walk uses the best evidence that there is:

- **History.**  ``RecordedScans`` steps the last scan again and finds the exact run that
  stored the value.  The answer is certain.
- **No history, as with a tag dump.**  ``TrialScan`` steps the next scan on a copy of the
  PLC.  A rung that stores the present value again there, from tags that do not change,
  explains the value.
- **Neither.**  Each rung that can have stored the value gets a step.  A step, a contact or
  a source is certain only when the snapshot proves it (``SnapshotProof``).

A second part shows what blocks a change now.  For a bit that is off, those are the rungs
that would turn it on.  For a bit that is on, those are the rungs that would reset it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from pyrsistent import PSet, pset

from pyrung.core._messages import internal_error
from pyrung.core.analysis.pdg import resolve_rung
from pyrung.core.analysis.sp_tree import attribute, evaluate_sp
from pyrung.core.analysis.sp_values import (
    _NEEDED_UNKNOWN,
    _leaf_needed,
    _written_value_for_tag,
)
from pyrung.core.analysis.write_sites import reads_through_pointer
from pyrung.core.condition import (
    FallingEdgeCondition,
    IntTruthyCondition,
    RisingEdgeCondition,
)
from pyrung.core.context import RungId
from pyrung.core.crossing import Affine, Literal
from pyrung.core.instruction.control import ForLoopInstruction
from pyrung.core.instruction.operands import TagArg
from pyrung.core.state import value_changed

from ._scan_journal import (
    NotKnown,
    Read,
    RecordedScans,
    Stored,
    TrialScan,
    contacts,
    needs_last_scan,
    operands,
    rows_of,
)
from ._value_reads import (
    SnapshotProof,
    flat_instructions,
    kept_state,
    other_elements,
    snapshot_reads,
)
from .models import CausalChain, ChainStep, StepKind, Transition, ValueRead
from .support import _collect_sp_leaves, _condition_tag_name, _HistoricalView

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph, RungNode
    from pyrung.core.executor import RungRun
    from pyrung.core.program import Program
    from pyrung.core.rung import Rung
    from pyrung.core.state import SystemState


def why_cause(
    logic: list[Rung],
    state: SystemState,
    tags: list[str],
    pdg: ProgramGraph,
    *,
    program: Program | None = None,
    frontier: Callable[[str], bool] | None = None,
    forces: Mapping[str, Any] | None = None,
    scans: RecordedScans | TrialScan | None = None,
) -> CausalChain:
    """Build a diagnostic causal chain for the present state.

    Args:
        logic: The program's main rung list (kept for API compat;
            ignored when *program* is provided).
        state: Frozen PLC state (snapshot).
        tags: Tag names to explain (at least one).
        pdg: Static program dependency graph.
        program: Program for full subroutine resolution and
            back-propagation of the snapshot's values.
        frontier: Optional termination predicate.  When provided and
            ``frontier(tag_name)`` is True, the backward walk terminates
            at that tag — classified as a conjunctive root, exactly like
            the no-writers (external input) case — even though the tag
            has writers.  ``None`` preserves the default behavior
            (terminate only at external inputs).
        forces: The session's active forces, tag name to value.  A force in
            effect is the root of its tag.  The walk still shows the tag's
            rungs, since they are what the logic does.
        scans: The recorded scans up to *state*, or a trial of the scan after it.
            Without either, only the snapshot can prove a step.

    Returns:
        A ``CausalChain`` with ``mode='why'``.
    """
    forces = forces or {}
    inferred: dict[str, Any] = {}

    if program is not None:
        resolver = _RungResolver(program, program.rungs)

        cone: set[str] = set()
        for t in tags:
            cone |= pdg.upstream_slice(t)
            cone.add(t)

        from pyrung.core.analysis.reverse_edges import (
            back_propagate_value,
            build_reverse_edge_map,
        )

        edge_map = build_reverse_edge_map(program)
        for t in tags:
            val = state.tags.get(t)
            # A forced value says nothing about what the logic copied in.
            if val is not None and t not in forces:
                for src, src_val in back_propagate_value(edge_map, t, val).items():
                    if src in cone:
                        inferred.setdefault(src, src_val)
    else:
        resolver = _RungResolver(None, list(logic))

    walk = _Walk(
        resolver=resolver,
        state=state,
        pdg=pdg,
        program=program,
        scans=scans,
        inferred=inferred,
        forces=forces,
        frontier=frontier,
    )
    for tag_name in tags:
        walk.run(tag_name)

    explained = [walk.transition(t) for t in tags]
    choice_labels: dict[str, dict[Any, str]] = {}
    for name, tag_obj in pdg.tags.items():
        choices = getattr(tag_obj, "choices", None)
        if choices:
            choice_labels[name] = dict(choices.items())

    certain, uncertain = walk.roots()
    chain = CausalChain(
        effect=explained[0],
        mode="why",
        steps=_distinct_steps(walk.steps, state.scan_id),
        conjunctive_roots=certain,
        ambiguous_roots=uncertain,
        effects=explained if len(tags) > 1 else [],
        choice_labels=choice_labels,
    )
    for name in chain.tags():
        if name not in forces:
            continue
        held = chain.forced if walk.is_forced(name) else chain.force_pending
        held[name] = forces[name]
    return chain


@dataclass
class _Aims:
    """Where one run of a rung's writes through a pointer aims."""

    #: Each tag a write aims at, with the tags its pointer reads.
    hits: dict[str, frozenset[str]] = field(default_factory=dict)
    #: True when a write's pointer may move before the write runs, or the write sits in a loop.
    unsure: bool = False


def _rung_aims(rung: Rung, nodes: Mapping[tuple[int, ...], int], view: Any) -> dict[int, _Aims]:
    """Return where each write through a pointer aims, for each part of *rung* in *nodes*.

    *nodes* maps a branch path in *rung* to the node of that part.  The walk reads each
    pointer in *view*, the state as the rung starts.  An earlier write in the rung can move
    a pointer before its write runs.  So can a call or a loop.  Then that write is unsure.
    A loop moves its own pointer, so a write in a loop's body is unsure too.
    """
    from pyrung.core.analysis.pdg import _extract_tag_names
    from pyrung.core.analysis.write_sites import instruction_write_targets
    from pyrung.core.instruction import CallInstruction, ForLoopInstruction
    from pyrung.core.memory_block import IndirectBlockRange, IndirectExprRef, IndirectRef
    from pyrung.core.rung import Rung as RungClass
    from pyrung.core.tag import Tag

    found = {node: _Aims() for node in nodes.values()}
    written: set[str] = set()
    # An earlier write went where this walk cannot tell.
    lost = False

    def pointer_reads(dest: Any) -> frozenset[str]:
        if isinstance(dest, IndirectRef):
            return frozenset(_extract_tag_names(dest.pointer, {}))
        if isinstance(dest, IndirectExprRef):
            return frozenset(_extract_tag_names(dest.expr, {}))
        return frozenset(
            _extract_tag_names(dest.start_expr, {}) | _extract_tag_names(dest.end_expr, {})
        )

    def targets(dest: Any) -> list[str] | None:
        """Return the tags that *dest* writes, or None if its pointer may have moved."""
        if isinstance(dest, (IndirectRef, IndirectExprRef, IndirectBlockRange)):
            if lost or pointer_reads(dest) & written:
                return None
            try:
                if isinstance(dest, IndirectBlockRange):
                    return [tag.name for tag in dest.resolve_ctx(view).tags()]
                element = dest.block._element_or_none(dest.address_ctx(view))
            except (ArithmeticError, IndexError, TypeError, ValueError):
                # The pointer aims outside the block, so the write stores nothing.
                return []
            return [] if element is None else [element.name]
        if isinstance(dest, Tag):
            return [dest.name]
        tags = getattr(dest, "tags", None)
        if callable(tags):
            return [tag.name for tag in tags()]
        return sorted(_extract_tag_names(dest, {}))

    def walk(part: Rung, path: tuple[int, ...]) -> None:
        nonlocal lost
        node = nodes.get(path)
        ordinal = 0
        for item in part._execution_items:
            if isinstance(item, RungClass):
                walk(item, (*path, ordinal))
                ordinal += 1
                continue
            if isinstance(item, (CallInstruction, ForLoopInstruction)):
                if node is not None and isinstance(item, ForLoopInstruction):
                    found[node].unsure = True
                lost = True
                continue
            # An instruction reads its pointers as it starts, before any write of its own.
            stores: list[str] = []
            for dest in instruction_write_targets(item):
                names = targets(dest)
                if names is None:
                    lost = True
                    if node is not None:
                        found[node].unsure = True
                    continue
                stores.extend(names)
                if node is None or not isinstance(
                    dest, (IndirectRef, IndirectExprRef, IndirectBlockRange)
                ):
                    continue
                hits = found[node].hits
                for name in names:
                    hits[name] = hits.get(name, frozenset()) | pointer_reads(dest)
            written.update(stores)

    walk(rung, ())
    return found


class _PointerAims:
    """Finds the rungs whose write through a pointer aims at a tag.

    It covers the pointers that list no targets, so the program graph names no writer.  Each
    write's pointer is read as its rung starts in the scan that the journal holds.
    """

    def __init__(
        self,
        pdg: ProgramGraph,
        program: Program | None,
        resolver: _RungResolver,
        runs: tuple[RungRun, ...],
    ) -> None:
        self._pdg = pdg
        self._resolver = resolver
        self._runs = runs
        self._aims: dict[int, list[_Aims]] | None = None

    def writers_of(self, tag_name: str) -> dict[int, bool]:
        """Return the rungs that may aim at the tag, each with whether that is unsure.

        A rung that the scan did not reach is unsure.  It counts only where the program's own
        values can aim its pointer.
        """
        pdg = self._pdg
        if not pdg.unlisted_writes:
            return {}
        if self._aims is None:
            self._aims = self._read_aims()
        aimed = pdg.unlisted_writers_of(tag_name)
        found: dict[int, bool] = {}
        for node_idx in sorted(
            pdg.pointer_writers_of(tag_name) - pdg.writers_of.get(tag_name, frozenset())
        ):
            runs = self._aims.get(node_idx, ())
            unsure = not runs or any(run.unsure for run in runs)
            hit = any(tag_name in run.hits for run in runs)
            if hit or (unsure and node_idx in aimed):
                found[node_idx] = unsure
        return found

    def _read_aims(self) -> dict[int, list[_Aims]]:
        pdg = self._pdg
        # Each rung that holds a write through an unlisted pointer, by identity, with the
        # branch path of each of its parts that does.
        rungs: dict[int, tuple[Rung, dict[tuple[int, ...], int]]] = {}
        for writes in pdg.unlisted_writes.values():
            for node_idx, _reach in writes:
                node = pdg.rung_nodes[node_idx]
                try:
                    top = self._resolver.resolve(replace(node, branch_path=()))
                except LookupError:
                    continue
                rungs.setdefault(id(top), (top, {}))[1][node.branch_path] = node_idx
        aims: dict[int, list[_Aims]] = {}
        for run in self._runs:
            entry = rungs.get(id(run.rung))
            if entry is None:
                continue
            # A rung's run reads its contacts in the state as the rung starts.
            for node_idx, found in _rung_aims(entry[0], entry[1], run.view).items():
                aims.setdefault(node_idx, []).append(found)
        return aims


def _distinct_steps(steps: list[ChainStep], scan_id: int) -> list[ChainStep]:
    """Return *steps* without the repeats, and with the uncertain ones last.

    A rung that stored the same value from the same contacts and sources in an earlier
    scan and in the last one gets one step, for the last scan.
    """

    def key(step: ChainStep) -> tuple[Any, ...]:
        return (
            step.transition.tag_name,
            repr(step.transition.to_value),
            step.rung_index,
            step.subroutine,
            step.branch_path,
            step.kind in ("latch_blocked", "reset_blocked"),
            step.instruction,
            tuple(sorted((t.tag_name, repr(t.to_value)) for t in step.triggers)),
            tuple((r.tag_name, repr(r.value)) for r in step.reads),
        )

    kept: dict[tuple[Any, ...], ChainStep] = {}
    for step in steps:
        known = kept.get(key(step))
        if known is None or (known.uncertain, known.transition.scan_id != scan_id) > (
            step.uncertain,
            step.transition.scan_id != scan_id,
        ):
            kept[key(step)] = step
    return sorted(kept.values(), key=lambda step: step.uncertain)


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


def _instruction_label(instr: Any) -> str:
    """Return the DSL name of the instruction, or "write" for a rung whose writer is unknown."""
    if instr is None:
        return "write"
    cls_name = type(instr).__name__
    base = cls_name.replace("Oneshot", "")
    return _INSTRUCTION_LABELS.get(cls_name, _INSTRUCTION_LABELS.get(base, cls_name))


def _is_reset_for_tag(rung: Rung, tag_name: str) -> bool:
    """True if *rung* contains a ``ResetInstruction`` targeting *tag_name*."""
    from pyrung.core.instruction.coils import ResetInstruction

    for instr in rung._instructions:
        if not isinstance(instr, ResetInstruction):
            continue
        match instr.target:
            case TagArg(tag=target) if target.name == tag_name:
                return True
    return False


_ANY: Any = object()

#: A contact can lead back to a rung that is on the path, as the state of a sequencer does.
#: The walk takes at most this many writes by one rung, and then goes to the first value.
_MAX_VISITS = 3


def _needed_value(condition: Any) -> Any:
    """Return the value that makes the contact conduct, or ``_ANY`` when several do."""
    if isinstance(condition, RisingEdgeCondition):
        return True
    if isinstance(condition, FallingEdgeCondition):
        return False
    needed = _leaf_needed(condition)
    return (
        _ANY if needed is _NEEDED_UNKNOWN or isinstance(condition, IntTruthyCondition) else needed
    )


@dataclass(frozen=True)
class _Next:
    """A tag to explain next.

    *stored* says which write to explain.  Without it, the walk explains the present value.
    *path* holds the writes on the way here, so that a loop of rungs ends.

    *past* marks a value that a rung read at an unknown time.  The present value then rules
    out no rung.  *value* is what the rung must have read, or ``_ANY``.
    """

    tag_name: str
    certain: bool
    path: PSet
    stored: Stored | None = None
    past: bool = False
    value: Any = None
    #: True for a source of a value.  False for a contact.
    source: bool = False
    #: The rung whose contact this is, when any of its contacts may be the one that set the tag.
    trigger_of: int | None = None


class _Walk:
    """Walks backward from the tags to explain, and collects the steps and the roots."""

    def __init__(
        self,
        *,
        resolver: _RungResolver,
        state: SystemState,
        pdg: ProgramGraph,
        program: Program | None,
        scans: RecordedScans | TrialScan | None,
        inferred: dict[str, Any],
        forces: Mapping[str, Any],
        frontier: Callable[[str], bool] | None,
    ) -> None:
        self._resolver = resolver
        self._state = state
        self._pdg = pdg
        self._inferred = inferred
        self._forces = forces
        self._frontier = frontier
        try:
            self._last_scan = None if scans is None else scans.journal(state.scan_id)
        except NotKnown:
            self._last_scan = None
        self._scans = None if self._last_scan is None else scans
        self._runs = () if self._last_scan is None else self._last_scan.runs
        self._aims = _PointerAims(pdg, program, resolver, self._runs)
        self._proof = SnapshotProof(pdg, program)
        self._nodes: dict[int, int] = {}
        if program is not None:
            for index, node in enumerate(pdg.rung_nodes):
                self._nodes.setdefault(id(resolver.resolve(node)), index)
        # What the walk explained, and whether a certain path reached it.
        self._visited: dict[Any, bool] = {}
        self._blocked_nodes: set[tuple[str, int]] = set()
        self._next: list[_Next] = []
        self.steps: list[ChainStep] = []
        # Each root, by tag, value and scan, with whether a certain path reached it.
        self._roots: dict[tuple[str, str, int | None], tuple[Transition, bool]] = {}

    def run(self, tag_name: str) -> None:
        """Walk backward depth-first from *tag_name*.

        The steps land in reading order.  The rung that stored the value comes first, and
        what explains its first contact comes next.
        """
        self._next.append(_Next(tag_name, True, pset()))
        while self._next:
            item = self._next.pop()
            before = len(self._next)
            if item.stored is None:
                self._explain_present(item)
            else:
                self._explain_write(item, item.stored)
            # The last one pushed is walked first.
            self._next[before:] = reversed(self._next[before:])

    def transition(self, tag_name: str) -> Transition:
        return Transition(tag_name, self._state.scan_id, None, self._value(tag_name))

    def _value(self, tag_name: str) -> Any:
        value = self._state.tags.get(tag_name)
        if value is None:
            value = self._inferred.get(tag_name)
        if value is None and not tag_name.startswith(("sys.", "rtc.")):
            # The state lacks a tag that no scan has written, and the tag holds its default.
            value = self._default(tag_name)
        return value

    def _default(self, tag_name: str) -> Any:
        tag = self._pdg.tags.get(tag_name)
        return None if tag is None else tag.default

    def is_forced(self, tag_name: str) -> bool:
        """Return whether a force set the tag's present value."""
        return tag_name in self._forces and not value_changed(
            self._state.tags.get(tag_name, self._default(tag_name)), self._forces[tag_name]
        )

    # -- Roots ---------------------------------------------------------------

    def _add_root(self, root: Transition, certain: bool, trigger_of: int | None = None) -> None:
        key = (root.tag_name, repr(root.to_value), trigger_of)
        known = self._roots.get(key)
        if known is None or (certain and not known[1]):
            self._roots[key] = (root, certain)
        elif known[1] == certain and root.scan_id > known[0].scan_id:
            self._roots[key] = (root, certain)

    def roots(self) -> tuple[list[Transition], list[Transition]]:
        """Return the certain roots and the uncertain ones.

        A root whose value is still there belongs to the present scan.  A contact that may
        have set the tag on two rungs counts for each of them.
        """
        certain: list[Transition] = []
        uncertain: list[tuple[Transition, int | None]] = []
        listed: set[str] = set()
        in_order = sorted(self._roots.items(), key=lambda item: item[0][2] is None)
        for (name, _value, trigger_of), (root, sure) in in_order:
            if not sure and trigger_of is None and name in listed:
                continue
            listed.add(name)
            if not value_changed(self._value(root.tag_name), root.to_value):
                root = replace(root, scan_id=self._state.scan_id)
            if sure:
                certain.append(root)
            else:
                uncertain.append((root, trigger_of))
        names = {root.tag_name for root in certain}
        return certain, [
            root
            for root, trigger_of in uncertain
            if trigger_of is not None or root.tag_name not in names
        ]

    # -- The write that stored a value ----------------------------------------

    def _seen(self, key: Any, certain: bool) -> bool:
        """Note a visit.  Return whether an earlier one was at least as certain."""
        if key in self._visited and (self._visited[key] or not certain):
            return True
        self._visited[key] = certain
        return False

    def _explain_present(self, item: _Next) -> None:
        """Explain the tag's present value, and what keeps a bit from changing now."""
        name, certain = item.tag_name, item.certain
        present = self.transition(name)
        writers = self._pdg.writers_of.get(name, frozenset())
        if (self._frontier is not None and self._frontier(name)) or not (
            writers or self._pdg.pointer_writers_of(name)
        ):
            self._add_root(present, certain, item.trigger_of)
            return
        if item.past:
            if not self._seen((name, "past", repr(item.value)), certain):
                self._guess(item, present)
            return
        if self._seen(name, certain):
            return
        if self.is_forced(name):
            # The scan discards every write to a forced tag, so the rungs explain nothing.
            self._add_root(present, certain)
            self._show_rungs(item, present, self._writers(name), uncertain=True)
            return
        stored: Stored | None = None
        known = self._scans is not None
        if self._scans is not None:
            try:
                stored = self._scans.present(name)
            except NotKnown:
                known = False
        if known and stored is not None:
            self._explain_write(item, stored)
        at_first_value = not value_changed(present.to_value, self._default(name))
        never_stored = known and stored is None and at_first_value
        stored_now = stored is not None and stored.scan_id == self._state.scan_id
        if isinstance(present.to_value, bool) or never_stored:
            self._show_blocked(item, present, never_stored)
        elif known and not present.to_value and not stored_now:
            self._show_blocked(item, present, False)
        if not known or (stored is None and not (at_first_value and self._is_exact())):
            self._guess(item, present)

    def _is_exact(self) -> bool:
        return self._scans is not None and self._scans.exact

    def _explain_write(self, item: _Next, stored: Stored) -> None:
        """Add the step of one write, and go on from what its rung read."""
        name = stored.tag_name
        write = stored.write
        if write is None:
            self._add_root(Transition(name, stored.scan_id, None, stored.value), item.certain)
            return
        scans = self._scans
        assert scans is not None
        key = (name, id(write.run.rung), stored.scan_id)
        visits = sum(each[:2] == key[:2] for each in item.path)
        if key in item.path or visits >= (1 if item.source else _MAX_VISITS):
            self._leave_loop(item, stored)
            return
        if self._seen((name, stored.scan_id, write.ordinal), item.certain):
            return
        path = item.path.add(key)
        journal = scans.journal(stored.scan_id)
        node = self._node_of(write.run)
        triggers: list[Read] = []
        caller: int | None = None
        for row in rows_of(journal, write.run):
            triggers += contacts(journal, row)
            if row is not write.run and caller is None:
                caller = row.rung_id.rung_index
        reads = operands(journal, write)
        instr = None if write.instruction is None else write.instruction.instruction
        others = other_elements(instr, name, {read.tag_name: read.value for read in reads})
        reads = [
            read
            for read in reads
            if read.tag_name not in others and not self._is_named_constant(read.tag_name)
        ]
        self._add_step(
            Transition(name, stored.scan_id, None, stored.value),
            write.run.rung_id,
            write.branch_path if node is None else self._pdg.rung_nodes[node].branch_path,
            triggers,
            self._kind_now(stored, write.run),
            _instruction_label(instr),
            reads=tuple(
                ValueRead(
                    read.tag_name,
                    None if read.tag_name == name else read.value,
                    uncertain=read.tag_name != name and scans.changes(read.tag_name),
                )
                for read in reads
            ),
            unconditional=write.run.sp_tree() is None,
            caller=caller,
            uncertain=not item.certain,
        )
        counts = any(read.tag_name == name for read in reads)
        for read in triggers:
            self._follow(read, item.certain, path, source=counts and read.tag_name == name)
        # The rung's own loop moves its index, so the index has no source to show.
        loops = {
            loop.idx_tag.name
            for loop in flat_instructions(write.run.rung)
            if isinstance(loop, ForLoopInstruction)
        }
        kept = kept_state(instr)
        for read in reads:
            if read.tag_name in loops:
                continue
            if read.tag_name in kept and self._at_first_value(read):
                continue
            if read.tag_name == name and read.written_at is None:
                self._leave_loop(replace(item, path=path, source=True), stored)
            else:
                self._follow(read, item.certain, path, source=True)

    def _kind_now(self, stored: Stored, run: RungRun) -> StepKind:
        """Return ``trigger_cleared`` for a rung that stored the value and is off now."""
        instr_resets = _is_reset_for_tag(run.rung, stored.tag_name)
        if stored.scan_id != self._state.scan_id and not any(
            each.enabled for each in self._runs if each.rung is run.rung
        ):
            return "trigger_cleared"
        return "reset_active" if instr_resets else "attributed"

    def _follow(self, read: Read, certain: bool, path: PSet, *, source: bool = False) -> None:
        """Go on from the write whose value a run read."""
        name = read.tag_name
        scans = self._scans
        assert scans is not None
        same = not value_changed(self._value(name), read.value)
        if self._frontier is not None and self._frontier(name):
            self._add_root(Transition(name, read.scan_id, None, read.value), certain)
            return
        try:
            stored = scans.behind(read)
        except NotKnown:
            if read.resolved or not same:
                self._add_root(Transition(name, read.scan_id, None, read.value), False)
            if not read.resolved:
                self._next.append(_Next(name, certain and same, path))
            return
        if self.is_forced(name) and same:
            self._next.append(_Next(name, certain, path))
        elif stored is not None and stored.write is not None:
            # A tag that the walk explained already may be on the path.  Then the write ends the
            # loop.
            again = self._visited.get(name) or not same or not self._is_present(stored)
            self._next.append(_Next(name, certain, path, stored if again else None, source=source))
        elif stored is not None or not same:
            self._add_root(Transition(name, read.scan_id, None, read.value), certain)
        else:
            self._next.append(_Next(name, certain, path))

    def _at_first_value(self, read: Read) -> bool:
        """Return whether no rung had written the tag before the run read it."""
        assert self._scans is not None
        try:
            return self._scans.behind(read) is None
        except NotKnown:
            return False

    def _is_present(self, stored: Stored) -> bool:
        """Return whether the write gave the tag the value that it has now."""
        assert self._scans is not None
        try:
            present = self._scans.present(stored.tag_name)
        except NotKnown:
            return False
        return present is not None and present.write is stored.write

    def _leave_loop(self, item: _Next, stored: Stored) -> None:
        """Go on from where a loop of rungs that feed each other got its first value.

        A rung that seals itself in stored the value when it last changed.  A rung that
        counts got its first value from another rung.
        """
        scans = self._scans
        assert scans is not None
        name = stored.tag_name
        looping = {rung for tag, rung, _scan in item.path if tag == name}
        others = frozenset(
            RungId(node.subroutine, node.rung_index)
            for index in self._pdg.writers_in_any_run_of(name)
            for node in (self._pdg.rung_nodes[index],)
            if id(self._resolver.resolve(node)) not in looping
        )
        try:
            found = scans.before(name, stored.scan_id + 1)
            if (
                found is None
                or found.scan_id == stored.scan_id
                or value_changed(found.value, stored.value)
                or (
                    found.write is not None
                    and (name, id(found.write.run.rung), found.scan_id) in item.path
                )
            ):
                found = scans.seed(stored, others)
        except NotKnown:
            self._guess(replace(item, certain=False), self.transition(name))
            return
        if found is not None:
            self._next.append(_Next(name, item.certain, item.path, found))

    # -- What blocks a change now ----------------------------------------------

    def _writers(self, name: str) -> dict[int, bool]:
        """Return the rungs that write the tag, each with whether that is unsure."""
        listed = dict.fromkeys(sorted(self._pdg.writers_of.get(name, ())), False)
        return listed | self._aims.writers_of(name)

    def _show_blocked(self, item: _Next, present: Transition, never_stored: bool) -> None:
        """Show the rungs that are off now and would change the bit.

        *never_stored* is True for a tag that still holds its first value.  Each rung that
        writes it is then a rung that has not run.
        """
        name, value = present.tag_name, present.to_value
        resets = {
            index: unsure
            for index, unsure in self._writers(name).items()
            if _is_reset_for_tag(self._rung(index), name)
        }
        if value is True:
            for index in resets:
                self._show_blocked_reset(present, index)
            return
        sets = {
            index: unsure for index, unsure in self._writers(name).items() if index not in resets
        }
        shown = self._show_rungs(item, present, sets, only_off=True)
        if never_stored and not shown and self._is_exact():
            self._add_root(present, item.certain)

    def _show_blocked_reset(self, present: Transition, index: int) -> None:
        rung = self._rung(index)
        if self._runs_of(index):
            on, triggers, _sure = self._now(index)
        else:
            on, triggers, _sure = False, [], True
        self._add_step(
            present,
            self._pdg.rung_nodes[index],
            self._pdg.rung_nodes[index].branch_path,
            triggers,
            "reset_inconsistent" if on else "reset_blocked",
            "reset",
            unconditional=rung.sp_tree() is None,
        )

    def _show_rungs(
        self,
        item: _Next,
        present: Transition,
        writers: Mapping[int, bool],
        *,
        only_off: bool = False,
        uncertain: bool = False,
    ) -> bool:
        """Show what each rung does with the tag now, and go on from its contacts."""
        shown = False
        name = present.tag_name
        for index, unsure in writers.items():
            on, triggers, sure = self._now(index)
            if only_off and on:
                continue
            shown = True
            node = self._pdg.rung_nodes[index]
            rung = self._rung(index)
            if any(
                step.transition.tag_name == name
                and (step.rung_index, step.subroutine, step.branch_path)
                == (node.rung_index, node.subroutine, node.branch_path)
                and step.transition.scan_id == self._state.scan_id
                for step in self.steps
            ):
                continue
            instr, operand_values = snapshot_reads(
                rung, name, self._state.tags, self._reaches(index, name)
            )
            reads: tuple[ValueRead, ...] = ()
            if (
                only_off
                and not self._is_exact()
                and not isinstance(present.to_value, bool)
                and self._can_store(index, name, present.to_value)
            ):
                # The rung may have stored this value earlier.
                reads = self._uncertain_reads(name, operand_values)
                self._follow_past_contacts(item, index, name, present.to_value)
                self._follow_operands(item, rung, name, present.to_value, reads)
            self._add_step(
                present,
                node,
                node.branch_path,
                triggers,
                "attributed" if on or name in node.ote_writes else "latch_blocked",
                _instruction_label(instr),
                uncertain=unsure or uncertain,
                reads=reads,
                unconditional=rung.sp_tree() is None,
            )
            self._blocked_nodes.add((name, index))
            certain = item.certain and not (unsure or uncertain) and sure
            for read in triggers:
                if self._scans is None or not self._runs_of(index):
                    self._next.append(_Next(read.tag_name, certain, item.path))
                else:
                    self._follow(read, certain, item.path)
        return shown

    def _uncertain_reads(self, name: str, values: Mapping[str, Any]) -> tuple[ValueRead, ...]:
        return tuple(
            ValueRead(source, None if source == name else value, uncertain=source != name)
            for source, value in values.items()
            if not self._is_named_constant(source)
        )

    def _runs_of(self, index: int) -> list[RungRun]:
        rung = self._rung(index)
        return [run for run in self._runs if run.rung is rung]

    def _now(self, index: int) -> tuple[bool, list[Read], bool]:
        """Return whether the rung is on now, the contacts that decide it, and if both are sure.

        A rung in a subroutine that no rung called is off because of the calls.
        """
        journal = self._last_scan
        if journal is None:
            return self._now_in_snapshot(index)
        runs = self._runs_of(index)
        on = [run for run in runs if run.enabled]
        triggers: list[Read] = []
        sure = True
        pending = (on or runs)[-1:]
        if not runs:
            pending = self._calls_to(self._pdg.rung_nodes[index].subroutine)
        for run in pending:
            triggers += contacts(journal, run)
            sure = sure and (self._is_exact() or not needs_last_scan(journal, run))
        return bool(on), triggers, sure

    def _callers(self, subroutine: str | None) -> list[int]:
        """Return the rungs that call *subroutine*, and those that call their subroutines."""
        found: list[int] = []
        seen: set[str] = set()
        wanted = [subroutine]
        while wanted:
            callee = wanted.pop()
            if callee is None or callee in seen:
                continue
            seen.add(callee)
            for site in self._pdg.call_sites():
                if site.callee == callee:
                    found.append(site.node_index)
                    wanted.append(site.caller)
        return found

    def _calls_to(self, subroutine: str | None) -> list[RungRun]:
        """Return the runs that are off and would lead to *subroutine* when they turn on."""
        runs = [run for index in self._callers(subroutine) for run in self._runs_of(index)]
        return [run for run in runs if not run.enabled]

    def _call_leaves(self, subroutine: str | None) -> list[Any]:
        """Return the contacts of the rungs that lead to *subroutine*."""
        trees = (self._rung(index).sp_tree() for index in self._callers(subroutine))
        return [leaf for tree in trees if tree is not None for leaf in _collect_sp_leaves(tree)]

    def _now_in_snapshot(self, index: int) -> tuple[bool, list[Read], bool]:
        rung = self._rung(index)
        tree = rung.sp_tree()
        sure = self._proof.ran(index, rung)
        if tree is None:
            return True, [], sure
        view: Any = _HistoricalView(self._state)

        def evaluate(condition: Any) -> bool:
            return bool(condition.evaluate(view))

        leaves = attribute(tree, evaluate)
        return evaluate_sp(tree, evaluate), self._present_reads(leaves), sure

    def _present_reads(self, leaves: Iterable[Any]) -> list[Read]:
        names = (_condition_tag_name(leaf.condition) for leaf in leaves)
        return [
            Read(name, self._value(name), self._state.scan_id, None)
            for name in dict.fromkeys(names)
            if name is not None
        ]

    # -- A value whose write no scan shows --------------------------------------

    def _can_store(self, index: int, name: str, value: Any) -> bool:
        """Return whether a rung can store the value.  *value* may be ``_ANY``."""
        if value is _ANY:
            return True
        node = self._pdg.rung_nodes[index]
        rung = self._rung(index)
        if name in node.ote_writes:
            return True
        if _is_reset_for_tag(rung, name):
            return not value
        constant = _written_value_for_tag(rung, name)
        return not (isinstance(constant, Literal) and value_changed(constant.value, value))

    def _guess(self, item: _Next, present: Transition) -> None:
        """Show each rung that can have stored the value, and mark what nothing proves."""
        name = present.tag_name
        value = item.value if item.past else present.to_value
        found = False
        # A pointer may have moved since its rung stored the value.
        moved = dict.fromkeys(sorted(self._pdg.unlisted_writers_of(name)), True)
        for index, unsure in sorted((moved | self._writers(name)).items()):
            if not self._can_store(index, name, value):
                if isinstance(value, bool) and not item.past:
                    self._show_contradiction(item, present, index)
                continue
            found = True
            if not item.past and (name, index) in self._blocked_nodes:
                continue
            self._guess_rung(item, present, index, value, unsure)
        if item.past or not value_changed(value, self._default(name)):
            return
        if not found:
            # No rung can have stored the value.
            self._add_root(present, item.certain)
        elif not self._pdg.writers_of.get(name):
            # Each writer may have stored elsewhere.
            self._add_root(present, False)

    def _show_contradiction(self, item: _Next, present: Transition, index: int) -> None:
        """Show a rung that is on in the snapshot, though the bit does not have its value."""
        on, triggers, _sure = self._now_in_snapshot(index)
        node = self._pdg.rung_nodes[index]
        rung = self._rung(index)
        if not on or _is_reset_for_tag(rung, present.tag_name):
            return
        instr, _reads = snapshot_reads(
            rung, present.tag_name, self._state.tags, self._reaches(index, present.tag_name)
        )
        self._add_step(
            present,
            node,
            node.branch_path,
            triggers,
            "transient",
            _instruction_label(instr),
            unconditional=rung.sp_tree() is None,
        )
        for trigger in triggers:
            self._next.append(_Next(trigger.tag_name, False, item.path))

    def _guess_rung(
        self, item: _Next, present: Transition, index: int, value: Any, unsure: bool
    ) -> None:
        name = present.tag_name
        rung = self._rung(index)
        node = self._pdg.rung_nodes[index]
        on, triggers, sure = self._now_in_snapshot(index)
        proved = (
            not self._is_exact()
            and sure
            and not (item.past or unsure)
            and (bool(value) == on if name in node.ote_writes else on)
            and self._proof.is_last_writer(index, rung, name)
            and not self._stores_another(index, name, value)
        )
        certain = item.certain and proved
        tree = rung.sp_tree()
        if not proved:
            triggers = self._present_reads(self._leaves(index))
        instr, operand_values = snapshot_reads(
            rung,
            name,
            {**self._inferred, **self._state.tags},
            self._reaches(index, name),
        )
        moved = {source for source in operand_values if not self._proof.settled(source, index)}
        if reads_through_pointer(instr) and moved:
            # A pointer that moved picked another element.
            moved = set(operand_values)
        reads = tuple(
            ValueRead(
                source,
                None if source == name else read,
                uncertain=source != name and (not proved or source in moved),
            )
            for source, read in operand_values.items()
            if not self._is_named_constant(source)
        )
        self._add_step(
            present,
            node,
            node.branch_path,
            triggers,
            "attributed" if on or name in node.ote_writes else "trigger_cleared",
            _instruction_label(instr),
            uncertain=not certain,
            reads=reads,
            unconditional=tree is None,
        )
        if proved:
            for trigger in triggers:
                self._next.append(_Next(trigger.tag_name, certain, item.path))
        else:
            alone = item.certain and not (on or unsure)
            self._follow_past_contacts(item, index, name, value, index if alone else None)
        self._follow_operands(item, rung, name, value, reads)

    def _leaves(self, index: int) -> list[Any]:
        """Return the contacts of the rung, and of the rungs that call its subroutine."""
        tree = self._rung(index).sp_tree()
        leaves = [] if tree is None else _collect_sp_leaves(tree)
        return leaves + self._call_leaves(self._pdg.rung_nodes[index].subroutine)

    def _follow_past_contacts(
        self, item: _Next, index: int, name: str, value: Any, trigger_of: int | None = None
    ) -> None:
        """Go on from each contact that may have turned the rung on when it stored *value*."""
        # An out() that is off says that a contact was off, but not which one.
        was_on = name not in self._pdg.rung_nodes[index].ote_writes or (
            value is not _ANY and bool(value)
        )
        for leaf in self._leaves(index):
            contact = _condition_tag_name(leaf.condition)
            if contact is not None:
                needed = _needed_value(leaf.condition) if was_on else _ANY
                self._next.append(
                    _Next(contact, False, item.path, None, True, needed, trigger_of=trigger_of)
                )

    def _stores_another(self, index: int, name: str, value: Any) -> bool:
        """Return whether the trial shows the rung store another value from the present ones.

        A source has then changed since the write.
        """
        journal = self._last_scan
        if journal is None:
            return False
        for run in self._runs_of(index):
            for write in journal.writes_for_run(run):
                if (
                    write.transition.tag_name == name
                    and value_changed(write.transition.to_value, value)
                    and all(
                        not value_changed(self._value(read.tag_name), read.value)
                        for read in (*operands(journal, write), *contacts(journal, run))
                    )
                ):
                    return True
        return False

    def _follow_operands(
        self, item: _Next, rung: Rung, name: str, value: Any, reads: tuple[ValueRead, ...]
    ) -> None:
        written = _written_value_for_tag(rung, name)
        for read in reads:
            if read.tag_name == name:
                # Any rung can have stored the value that this one replaced.
                self._next.append(_Next(name, False, item.path, past=True, value=_ANY))
                continue
            copied = (
                isinstance(written, Affine)
                and written.source == read.tag_name
                and (written.scale, written.offset) == (1, 0)
                and self._pdg.tags[name].type == self._pdg.tags[read.tag_name].type
            )
            self._next.append(
                _Next(
                    read.tag_name,
                    item.certain and not read.uncertain,
                    item.path,
                    past=read.uncertain,
                    value=value if copied else _ANY,
                )
            )

    # -- Small helpers -----------------------------------------------------------

    def _rung(self, index: int) -> Rung:
        return self._resolver.resolve(self._pdg.rung_nodes[index])

    def _node_of(self, run: RungRun) -> int | None:
        return self._nodes.get(id(run.rung))

    def _reaches(self, index: int, name: str) -> Callable[[Any], bool] | None:
        """Return a test for a pointer write that lists no targets, for a rung with only those."""
        if index in self._pdg.writers_of.get(name, frozenset()):
            return None
        return lambda block: index in self._pdg.pointer_writers_of(name, (block,))

    def _is_named_constant(self, name: str) -> bool:
        """Return whether the tag is a constant with a name, which explains no more than 5 does."""
        tag = self._pdg.tags.get(name)
        return tag is not None and tag.readonly and not name.startswith(("sys.", "rtc."))

    def _add_step(
        self,
        reached: Transition,
        rung: Any,
        branch_path: tuple[int, ...],
        triggers: Iterable[Read],
        kind: StepKind,
        instruction: str,
        *,
        uncertain: bool = False,
        reads: tuple[ValueRead, ...] = (),
        unconditional: bool = False,
        caller: int | None = None,
    ) -> None:
        self.steps.append(
            ChainStep(
                transition=reached,
                rung_index=rung.rung_index,
                triggers=tuple(
                    Transition(read.tag_name, read.scan_id, None, read.value) for read in triggers
                ),
                enablers=(),
                fidelity="structural",
                kind=kind,
                instruction=instruction,
                subroutine=rung.subroutine,
                caller_rung_index=caller,
                uncertain=uncertain,
                reads=reads,
                unconditional=unconditional,
                branch_path=branch_path,
            )
        )
