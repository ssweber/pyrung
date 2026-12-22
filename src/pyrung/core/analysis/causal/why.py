"""Backward reachability from a snapshot — ``why()`` mode.

Given a frozen PLC state (no history), walk the program graph backward
from target tag(s) using SP-tree attribution to reconstruct how the
state was reached.  Terminates at external inputs (no rung writes them).

Each writer rung is explained by its contacts and by the values that it read:

- **Stateless (OTE):** rung condition IS the explanation.  ``attribute()``
  gives minimal load-bearing contacts regardless of TRUE/FALSE evaluation.
- **Stateful (latch), trigger cleared:** rung is FALSE but tag holds its
  value.  Enumerate all SP-tree leaves as candidate triggers (ambiguous).
- **Stateful (latch), still active:** rung is TRUE.  ``attribute()`` is
  definitive, same as stateless.
- **The values:** the source of a copy, the operands of a calculation, the
  preset of a timer.  ``_value_reads.py`` finds them.  The walk goes on from each
  one.  Under a source that may have changed since the write, every root is
  uncertain.

Reset path: for latched tags currently TRUE, also check reset rungs to
explain why the latch hasn't cleared.

A rung that writes through a pointer listing no targets is a writer of the tag
in three cases.  ``_PointerWriters`` says which applies.  The scan history decides
when it can.  Otherwise a trial run of the next scan decides.  When neither can say,
the walk keeps the rung where the program's own values can aim the pointer
(``ProgramGraph.unlisted_writers_of``), and marks its step ``uncertain``.  The roots
under such a step go to ``ambiguous_roots``, unless a certain path also reaches them.
``CausalChain.confidence`` says how the ambiguous roots count.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from pyrung.core._messages import internal_error
from pyrung.core.analysis.pdg import resolve_rung
from pyrung.core.analysis.sp_tree import attribute, evaluate_sp
from pyrung.core.analysis.sp_values import _written_value_for_tag
from pyrung.core.crossing import Literal
from pyrung.core.instruction.operands import TagArg
from pyrung.core.state import value_changed

from ._value_reads import ValueReads
from .models import CausalChain, ChainStep, StepKind, Transition, ValueRead
from .support import _collect_sp_leaves, _condition_tag_name, _HistoricalView

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph, RungNode
    from pyrung.core.condition import Condition
    from pyrung.core.executor import RungRun
    from pyrung.core.program import Program
    from pyrung.core.rung import Rung
    from pyrung.core.state import SystemState


def _snapshot_value(state: SystemState, tag_name: str, inferred: dict[str, Any] | None) -> Any:
    """Return snapshot value, falling back to back-propagated inference."""
    val = state.tags.get(tag_name)
    if val is not None:
        return val
    if inferred:
        return inferred.get(tag_name)
    return None


def why_cause(
    logic: list[Rung],
    state: SystemState,
    tags: list[str],
    pdg: ProgramGraph,
    *,
    program: Program | None = None,
    frontier: Callable[[str], bool] | None = None,
    forces: Mapping[str, Any] | None = None,
    pointer_write: Callable[[int, str, Any], bool | None] | None = None,
    trial_scan: Callable[[], tuple[RungRun, ...] | None] | None = None,
) -> CausalChain:
    """Build a diagnostic causal chain from a snapshot.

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
        forces: The session's active forces, tag name to value.  The walk
            still shows a forced tag's rungs, since they are what the logic
            does; the chain names the forces it touches.
        pointer_write: Reads the scan history, if there is one.  It takes a node
            that writes through a pointer listing no targets, a tag and the tag's
            value.  It returns True when the node stored that value at the tag's last
            change, False when something else did, and None when the history cannot
            say.
        trial_scan: Runs the next scan from *state* on a throwaway copy of the PLC,
            with the pending forces and patches, and returns its rung runs in order.
            It returns None when no scan can run.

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

    view = _HistoricalView(state)

    def snapshot_eval(cond: Condition) -> bool:
        return cond.evaluate(view)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]

    def resolve(node_idx: int) -> Rung:
        return resolver.resolve(pdg.rung_nodes[node_idx])

    def conducts(node_idx: int) -> bool:
        sp_tree = resolve(node_idx).sp_tree()
        return sp_tree is None or evaluate_sp(sp_tree, snapshot_eval)

    trial = _Trial(pdg, program, resolver, trial_scan)
    pointer_writers = _PointerWriters(pdg, pointer_write, conducts, trial)

    walk = _Walk(
        resolver=resolver,
        state=state,
        pdg=pdg,
        snapshot_eval=snapshot_eval,
        pointer_writers=pointer_writers,
        value_reads=ValueReads(
            state=state,
            pdg=pdg,
            program=program,
            inferred=inferred,
            forces=forces,
            resolve=resolve,
            conducts=conducts,
        ),
        inferred=inferred,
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

    chain = CausalChain(
        effect=explained[0],
        mode="why",
        steps=_distinct_steps(walk.steps),
        conjunctive_roots=walk.conjunctive_roots,
        ambiguous_roots=_uncertain_roots(
            walk.conjunctive_roots, walk.ambiguous_roots, walk.maybe_roots
        ),
        effects=explained if len(tags) > 1 else [],
        choice_labels=choice_labels,
    )
    for name in chain.tags():
        if name not in forces:
            continue
        current = state.tags.get(name)
        if current is None and name in pdg.tags:
            current = pdg.tags[name].default
        held = chain.force_pending if value_changed(current, forces[name]) else chain.forced
        held[name] = forces[name]
    return chain


class _PointerWriters:
    """Finds the writes through a pointer listing no targets that write a tag.

    Each write comes back as ``(node, uncertain)``.

    The scan history decides when it can, and otherwise a trial run of the next scan
    does.  A rung counts as a certain writer of the tag in three cases:

    - The rung does not conduct, and in the trial its pointer aims at the tag where the
      write sits.  It is then a writer that is blocked or holds, as a listed one is.
    - The scan history shows that it stored the value at or after the tag's last change.
    - The history cannot say, and the rung stores the tag's value in the trial.

    A rung stays uncertain when the trial cannot tell where its write would aim.  So does
    a rung that the history and the trial cannot speak for, where the program's own values
    can aim its pointer.
    """

    def __init__(
        self,
        pdg: ProgramGraph,
        pointer_write: Callable[[int, str, Any], bool | None] | None,
        conducts: Callable[[int], bool],
        trial: _Trial,
    ) -> None:
        self._pdg = pdg
        self._pointer_write = pointer_write
        self._conducts = conducts
        self._trial = trial
        self._found: dict[tuple[str, Any], list[tuple[int, bool]]] = {}

    def __call__(self, tag_name: str, value: Any) -> list[tuple[int, bool]]:
        key = (tag_name, repr(value))
        found = self._found.get(key)
        if found is not None:
            return found
        pdg = self._pdg
        listed = pdg.writers_of.get(tag_name, frozenset())
        aimed = pdg.unlisted_writers_of(tag_name)
        found = []
        for node_idx in sorted(pdg.pointer_writers_of(tag_name) - listed):
            conducts = self._conducts(node_idx)
            maybe = False
            if not conducts:
                hit, unsure = self._trial.aims_at(node_idx, tag_name)
                if hit and not unsure:
                    found.append((node_idx, False))
                    continue
                # The rung may still have stored the value when it last conducted.
                maybe = unsure and (hit or node_idx in aimed)
            stored = None
            if self._pointer_write is not None:
                stored = self._pointer_write(node_idx, tag_name, value)
            if stored is None and conducts and self._trial.stores(node_idx, tag_name, value):
                stored = True
            if stored:
                found.append((node_idx, False))
            elif maybe or (stored is None and node_idx in aimed):
                found.append((node_idx, True))
        self._found[key] = found
        return found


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


class _Trial:
    """Answers questions about the writes through a pointer, using a trial run of the next scan.

    The trial runs at most once per ``why()``, and only when a question needs it.
    """

    def __init__(
        self,
        pdg: ProgramGraph,
        program: Program | None,
        resolver: _RungResolver,
        trial_scan: Callable[[], tuple[RungRun, ...] | None] | None,
    ) -> None:
        self._pdg = pdg
        self._program = program
        self._resolver = resolver
        self._trial_scan = trial_scan
        self._ran: tuple[RungRun, ...] | None = None
        self._aims: dict[int, list[_Aims]] | None = None

    def _runs(self) -> tuple[RungRun, ...]:
        if self._ran is None:
            ran = None if self._trial_scan is None else self._trial_scan()
            self._ran = () if ran is None else ran
        return self._ran

    def stores(self, node_idx: int, tag_name: str, value: Any) -> bool:
        """Return whether *node_idx* stores *value* into *tag_name* in the trial."""
        from pyrung.core.analysis.observed import writer_runs_for_node

        runs = self._runs()
        if not runs or self._program is None:
            return False
        return bool(writer_runs_for_node(self._pdg, self._program, node_idx, tag_name, value, runs))

    def aims_at(self, node_idx: int, tag_name: str) -> tuple[bool, bool]:
        """Return whether a run of *node_idx* aims at *tag_name*, and whether a run is unsure.

        Each write's pointer is read as its rung starts in the trial.  A rung the trial
        did not reach is unsure.  That is a subroutine no rung called, or every rung when
        no trial ran.
        """
        if self._aims is None:
            self._aims = self._read_aims()
        runs = self._aims.get(node_idx)
        if not runs:
            return False, True
        return (
            any(tag_name in run.hits for run in runs),
            any(run.unsure for run in runs),
        )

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
        for run in self._runs():
            entry = rungs.get(id(run.rung))
            if entry is None:
                continue
            # A rung's run reads its contacts in the state as the rung starts.
            for node_idx, found in _rung_aims(entry[0], entry[1], run.view).items():
                aims.setdefault(node_idx, []).append(found)
        return aims


def _distinct_steps(steps: list[ChainStep]) -> list[ChainStep]:
    """Return *steps* without the repeats that a second walk of a tag adds."""
    seen: set[tuple[Any, ...]] = set()
    kept: list[ChainStep] = []
    for step in steps:
        key = (
            step.transition.tag_name,
            step.rung_index,
            step.subroutine,
            step.kind,
            step.instruction,
            step.uncertain,
        )
        if key not in seen:
            seen.add(key)
            kept.append(step)
    return kept


def _uncertain_roots(
    certain: list[Transition], alternatives: list[Transition], maybes: list[Transition]
) -> list[Transition]:
    """Return the chain's ``ambiguous_roots``, which ``CausalChain.confidence`` counts.

    *alternatives* stay as listed, repeats and all.  Each tag of *maybes* is added once,
    unless another path also reached it as a root.
    """
    reached = {t.tag_name for t in (*certain, *alternatives)}
    roots = list(alternatives)
    for t in maybes:
        if t.tag_name not in reached:
            reached.add(t.tag_name)
            roots.append(t)
    return roots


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


#: A tag to walk next, and whether only certain writers and sources lead to it.
_WalkFrame = Generator[tuple[str, bool], None, None]


class _Walk:
    """Walks backward from the tags to explain, and collects the steps and the roots."""

    def __init__(
        self,
        *,
        resolver: _RungResolver,
        state: SystemState,
        pdg: ProgramGraph,
        snapshot_eval: Callable[[Condition], bool],
        pointer_writers: _PointerWriters,
        value_reads: ValueReads,
        inferred: dict[str, Any],
        frontier: Callable[[str], bool] | None,
    ) -> None:
        self._resolver = resolver
        self._state = state
        self._pdg = pdg
        self._eval = snapshot_eval
        self._pointer_writers = pointer_writers
        self._value_reads = value_reads
        self._inferred = inferred
        self._frontier = frontier
        # Each walked tag, and whether a path of certain writers reached it.
        self._visited: dict[str, bool] = {}
        self.steps: list[ChainStep] = []
        self.conjunctive_roots: list[Transition] = []
        # The triggers of a rung that set the tag and no longer conducts.  One of them set it.
        self.ambiguous_roots: list[Transition] = []
        # The roots reached only under a write through a pointer that may have stored
        # elsewhere, or only through a source that may have changed since the write.
        self.maybe_roots: list[Transition] = []
        # The value of each source that a step read.  The state lacks a tag at its default.
        self._read_values: dict[str, Any] = {}

    def run(self, tag_name: str) -> None:
        """Walk backward depth-first from *tag_name*, on an explicit stack.

        A frame yields each tag to walk next.  The loop finishes that tag's frame before it
        resumes the parent, so the steps land in the order that plain recursion would give.
        A long chain then cannot reach Python's recursion limit.
        """
        stack = [self._walk_tag(tag_name, True)]
        while stack:
            child = next(stack[-1], None)
            if child is None:
                stack.pop()
            else:
                stack.append(self._walk_tag(*child))

    def transition(self, tag_name: str) -> Transition:
        value = _snapshot_value(self._state, tag_name, self._inferred)
        if value is None:
            value = self._read_values.get(tag_name)
        if value is None and not tag_name.startswith(("sys.", "rtc.")):
            # The state lacks a tag that no scan has written, and the tag holds its default.
            tag = self._pdg.tags.get(tag_name)
            value = None if tag is None else tag.default
        return Transition(tag_name=tag_name, scan_id=0, from_value=None, to_value=value)

    def _walk_tag(self, tag_name: str, certain: bool) -> _WalkFrame:
        pdg = self._pdg
        writer_indices = pdg.writers_of.get(tag_name, frozenset())
        reached = self.transition(tag_name)
        tag_value = reached.to_value
        by_pointer = self._pointer_writers(tag_name, tag_value)

        if not (writer_indices or by_pointer) or (
            self._frontier is not None and self._frontier(tag_name)
        ):
            roots = self.conjunctive_roots if certain else self.maybe_roots
            if reached not in roots:
                roots.append(reached)
            return

        # A tag first reached under an uncertain writer is walked again on a certain path,
        # so that its roots become conjunctive.
        if tag_name in self._visited and (self._visited[tag_name] or not certain):
            return
        self._visited[tag_name] = certain

        if not writer_indices and all(uncertain for _node, uncertain in by_pointer):
            # Every writer may have stored elsewhere, so the tag may hold a value no rung stored.
            self.maybe_roots.append(reached)

        rungs = {i: self._resolver.resolve(pdg.rung_nodes[i]) for i in writer_indices}
        present = self._value_reads.present_writers(tag_name, tag_value, rungs)
        set_writers: list[int] = []
        reset_writers: list[int] = []
        for node_idx, overwritten in present.items():
            if _is_reset_for_tag(rungs[node_idx], tag_name):
                reset_writers.append(node_idx)
            elif overwritten:
                self._show_overwritten(reached, node_idx)
            else:
                set_writers.append(node_idx)

        for node_idx in set_writers:
            yield from self._walk_set(reached, node_idx, certain)
        for node_idx, uncertain in by_pointer:
            yield from self._walk_set(
                reached, node_idx, certain, uncertain=uncertain, through_pointer=True
            )
        for node_idx in reset_writers:
            yield from self._walk_reset(reached, node_idx, certain)

    def _conducts(self, rung: Rung) -> bool:
        sp_tree = rung.sp_tree()
        return sp_tree is None or evaluate_sp(sp_tree, self._eval)

    def _show_overwritten(self, reached: Transition, node_idx: int) -> None:
        """Add the step of a rung whose value a later rung replaced.  The walk ends there."""
        node = self._pdg.rung_nodes[node_idx]
        rung = self._resolver.resolve(node)
        stored = self._value_reads.stored(
            node_idx, rung, reached.tag_name, reached.to_value, overwritten=True
        )
        self._add_step(
            reached,
            node,
            self._contacts(rung),
            "overwritten",
            _instruction_label(stored.instr),
            reads=stored.reads,
            unconditional=rung.sp_tree() is None,
        )

    def _contacts(self, rung: Rung) -> tuple[Transition, ...]:
        sp_tree = rung.sp_tree()
        leaves = [] if sp_tree is None else _collect_sp_leaves(sp_tree)
        names = (_condition_tag_name(leaf.condition) for leaf in leaves)
        return tuple(self.transition(name) for name in names if name is not None)

    def _walk_contacts(
        self, conditions: Iterable[Condition], certain: bool, roots: list[Transition]
    ) -> Generator[tuple[str, bool], None, tuple[Transition, ...]]:
        """Return the tag of each contact in *conditions*, and walk back from each one.

        A contact whose tag no rung writes joins *roots*.
        """
        contacts: list[Transition] = []
        for condition in conditions:
            tag_name = _condition_tag_name(condition)
            if tag_name is None:
                continue
            contact = self.transition(tag_name)
            contacts.append(contact)
            if self._pdg.writers_of.get(tag_name) or self._pointer_writers(
                tag_name, contact.to_value
            ):
                yield tag_name, certain
            else:
                roots.append(contact)
        return tuple(contacts)

    def _walk_set(
        self,
        reached: Transition,
        node_idx: int,
        certain: bool,
        *,
        uncertain: bool = False,
        through_pointer: bool = False,
    ) -> _WalkFrame:
        """Explain a rung that writes the tag with any instruction but ``reset()``."""
        tag_name, tag_value = reached.tag_name, reached.to_value
        pdg = self._pdg
        node = pdg.rung_nodes[node_idx]
        rung = self._resolver.resolve(node)
        sp_tree = rung.sp_tree()
        reaches = None
        if through_pointer:

            def reaches(block: Any) -> bool:
                return node_idx in pdg.pointer_writers_of(tag_name, (block,))

        stored = self._value_reads.stored(
            node_idx, rung, tag_name, tag_value, reaches, uncertain=uncertain
        )
        # Every root under a writer that may have stored elsewhere is uncertain.
        certain = certain and not uncertain
        is_ote = tag_name in node.ote_writes
        rung_fires = self._conducts(rung)
        kind: StepKind
        triggers: tuple[Transition, ...] = ()
        if sp_tree is not None and not is_ote and not rung_fires and tag_value:
            # The trigger has cleared, so any contact of the rung may be the one that set it.
            kind = "trigger_cleared"
            triggers = yield from self._walk_contacts(
                (leaf.condition for leaf in _collect_sp_leaves(sp_tree)),
                certain,
                self.ambiguous_roots if certain else self.maybe_roots,
            )
        else:
            if is_ote:
                is_transient = tag_value is not None and bool(tag_value) != rung_fires
            else:
                # A rung that stores what it reads may have read another value.  One that
                # stores another constant did not store this value, and neither did a pointer
                # that picks another tag.
                constant = isinstance(_written_value_for_tag(rung, tag_name), Literal)
                is_transient = (
                    rung_fires
                    and tag_value is not None
                    and (
                        (not stored.aimed and not tag_value)
                        or (
                            constant and self._value_reads.stores_another(rung, tag_name, tag_value)
                        )
                    )
                )
            if not is_ote and not rung_fires:
                kind = "latch_blocked"
            else:
                kind = "transient" if is_transient else "attributed"
            if sp_tree is not None:
                triggers = yield from self._walk_contacts(
                    (attr.condition for attr in attribute(sp_tree, self._eval)),
                    certain,
                    self.conjunctive_roots if certain else self.maybe_roots,
                )
        for read in stored.followed:
            self._read_values[read.tag_name] = read.value
            yield read.tag_name, certain and not read.uncertain
        self._add_step(
            reached,
            node,
            triggers,
            kind,
            _instruction_label(stored.instr),
            uncertain=uncertain,
            reads=stored.reads,
            unconditional=sp_tree is None,
        )

    def _walk_reset(self, reached: Transition, node_idx: int, certain: bool) -> _WalkFrame:
        """Explain a rung that resets the tag.

        With the tag on, the step says why the rung has not cleared it.  With the tag off,
        a rung that is off may have cleared it earlier.  The step shows that rung, and the
        walk goes on from the rungs that keep the tag from turning on.
        """
        node = self._pdg.rung_nodes[node_idx]
        rung = self._resolver.resolve(node)
        sp_tree = rung.sp_tree()
        rung_fires = self._conducts(rung)
        load_bearing = () if sp_tree is None else attribute(sp_tree, self._eval)
        kind: StepKind
        triggers: tuple[Transition, ...] = ()
        if reached.to_value:
            kind = "reset_inconsistent" if rung_fires else "reset_blocked"
            if not rung_fires:
                names = (_condition_tag_name(attr.condition) for attr in load_bearing)
                triggers = tuple(self.transition(name) for name in names if name is not None)
        elif rung_fires:
            kind = "reset_active"
            reached = replace(reached, to_value=False)
            triggers = yield from self._walk_contacts(
                (attr.condition for attr in load_bearing),
                certain,
                self.conjunctive_roots if certain else self.maybe_roots,
            )
        else:
            kind = "trigger_cleared"
            triggers = self._contacts(rung)
        self._add_step(reached, node, triggers, kind, "reset", unconditional=sp_tree is None)

    def _add_step(
        self,
        reached: Transition,
        node: RungNode,
        triggers: tuple[Transition, ...],
        kind: StepKind,
        instruction: str,
        *,
        uncertain: bool = False,
        reads: tuple[ValueRead, ...] = (),
        unconditional: bool = False,
    ) -> None:
        self.steps.append(
            ChainStep(
                transition=reached,
                rung_index=node.rung_index,
                triggers=triggers,
                enablers=(),
                fidelity="structural",
                kind=kind,
                instruction=instruction,
                subroutine=node.subroutine,
                uncertain=uncertain,
                reads=reads,
                unconditional=unconditional,
            )
        )
