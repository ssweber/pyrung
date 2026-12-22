"""Explain why tags hold their present values: ``why()`` mode.

``cause()`` explains the last change of a tag.  ``why()`` explains the present state.  It
starts from the write that gave the tag its value, takes the contacts and the values that
this rung read, and goes on from each of them.

With scan history, the walk tells the whole story.  Without it, as with a tag dump, the walk
reads one scan stepped on a copy of the PLC.  That shows what holds the tag at its value now,
and nothing about how the value got there.  ``starters`` then names the inputs that could
have started it.

Each path ends at an input, a constant, a power-on value that the history proves, or a
``TrailEnd`` that says why the trail stops.  An answer is complete only when every path ends
in one of the first three ways.

The walk also shows what blocks a change now.  For a bit that is on, those are its resets.
For a bit that is off, those are the rungs that would turn it on.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from pyrsistent import PMap, pmap

from pyrung.core._messages import internal_error
from pyrung.core.analysis.pdg import resolve_rung
from pyrung.core.analysis.write_sites import instruction_written_tags
from pyrung.core.condition import BitCondition, NormallyClosedCondition
from pyrung.core.crossing import Affine, Literal
from pyrung.core.instruction.coils import LatchInstruction, OutInstruction, ResetInstruction
from pyrung.core.instruction.control import ForLoopInstruction
from pyrung.core.state import value_changed

from ._scan_journal import (
    Read,
    RecordedScans,
    Stored,
    TrialScan,
    aimed_at,
    contacts,
    idle_contacts,
    instruction_of,
    instruction_reads,
    keeps_its_value,
    operands,
    own_state,
    rows_of,
    runs_from_zero,
    value_from,
    was_reset,
)
from .models import CausalChain, ChainStep, Setter, StepKind, TrailEnd, Transition, ValueRead
from .support import _collect_sp_leaves

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph, RungNode
    from pyrung.core.executor import RungRun
    from pyrung.core.program import Program
    from pyrung.core.rung import Rung
    from pyrung.core.state import SystemState

    from ._rung_writes import RungWrite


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
    long_run: bool = False,
) -> CausalChain:
    """Build a diagnostic causal chain for the present state.

    Args:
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
        scans: The recorded scans up to *state*, or one scan stepped after it.
            Without either, the answer names only what could have started it.
        long_run: True when there is history, but too much of it to step again.

    Returns:
        A ``CausalChain`` with ``mode='why'``.
    """
    forces = forces or {}
    resolver = _RungResolver(program, list(logic) if program is None else program.rungs)
    walk = _Walk(
        resolver=resolver,
        state=state,
        pdg=pdg,
        program=program,
        scans=scans,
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

    ends = walk.ends()
    complete = walk.is_complete() and not long_run
    unexplained = [] if complete else walk.unexplained()
    starters, all_known = walk.starters(unexplained)
    if long_run:
        ends.append(TrailEnd(tags[0], explained[0].to_value, "long_run"))
    chain = CausalChain(
        effect=explained[0],
        mode="why",
        steps=walk.steps,
        conjunctive_roots=walk.roots(),
        ambiguous_roots=starters,
        unexplained=unexplained,
        setters=walk.setters(unexplained),
        starters_known=all_known,
        effects=explained if len(tags) > 1 else [],
        choice_labels=choice_labels,
        ends=ends,
        outline=walk.outline(),
        complete=complete,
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

    #: Each tag a write aims at.
    hits: set[str] = field(default_factory=set)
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
            return None if lost or pointer_reads(dest) & written else aimed_at(dest, view)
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
                found[node].hits.update(names)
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


_COUNTS_WHILE_ON = {"on_delay", "count_up", "count_down"}


def _instruction_label(instr: Any) -> str:
    """Return the DSL name of the instruction, or "write" for a rung whose writer is unknown."""
    if instr is None:
        return "write"
    cls_name = type(instr).__name__
    base = cls_name.replace("Oneshot", "")
    return _INSTRUCTION_LABELS.get(cls_name, _INSTRUCTION_LABELS.get(base, cls_name))


#: At these ends the walk did not find what started the value.
_NO_START = ("loop", "kept", "before_history", "own_count", "no_scan")

_ANY: Any = object()
#: Any count but 0.
_COUNT: Any = object()

#: A contact can lead back to a rung that is on the path, as the state of a sequencer does.
#: The walk follows at most this many writes by one rung on one path.
_MAX_VISITS = 3


@dataclass
class _Node:
    """One thing the walk explains, with what explains it.

    *stuck* means that the trail stops here without an input.  *blockers* are rungs that
    would change the value and are off.  They explain why it stays, and not where it came
    from, so they are not among its *causes*.
    """

    causes: list[Any] = field(default_factory=list)
    blockers: list[Any] = field(default_factory=list)
    stuck: bool = False
    counts: bool = False
    known: bool = False
    step: int | None = None


@dataclass(frozen=True)
class _Next:
    """A node to explain next.

    *path* counts the writes of each rung on the way here, and has the scan of the last one.
    *now* is True when the value matters in the last scan, and False when only an earlier
    scan read it.
    """

    key: Any
    stored: Stored
    path: PMap
    now: bool = True


class _Walk:
    """Walks backward from the asked tags, and collects the steps and where each path ends."""

    def __init__(
        self,
        *,
        resolver: _RungResolver,
        state: SystemState,
        pdg: ProgramGraph,
        program: Program | None,
        scans: RecordedScans | TrialScan | None,
        forces: Mapping[str, Any],
        frontier: Callable[[str], bool] | None,
    ) -> None:
        self._resolver = resolver
        self._state = state
        self._pdg = pdg
        self._scans = scans
        self._forces = forces
        self._frontier = frontier
        self._last_scan = None if scans is None else scans.last_journal()
        self._runs = () if self._last_scan is None else self._last_scan.runs
        self._aims = _PointerAims(pdg, program, resolver, self._runs)
        self._branches: dict[int, tuple[int, ...]] = {}
        if program is not None:
            for node in pdg.rung_nodes:
                self._branches.setdefault(id(resolver.resolve(node)), node.branch_path)
        self._asked: list[str] = []
        self._nodes: dict[Any, _Node] = {}
        self._next: list[_Next] = []
        self._present: dict[str, Stored] = {}
        self._stays: set[str] = set()
        self._step_keys: dict[Any, int] = {}
        self._roots: dict[tuple[str, str], tuple[Transition, Any]] = {}
        self._ends: dict[tuple[str, str], TrailEnd] = {}
        self.steps: list[ChainStep] = []

    def run(self, tag_name: str) -> None:
        """Walk backward depth-first from *tag_name*.

        The steps land in reading order.  The rung that stored the value comes first, and
        what explains its first contact comes next.
        """
        self._asked.append(tag_name)
        self._reach(None, self._present_of(tag_name), pmap())
        while self._next:
            item = self._next.pop()
            before = len(self._next)
            node = self._nodes[item.key]
            if item.key[0] == "tag":
                self._explain_present(item, node)
            else:
                self._explain_write(item, node)
            # The last one pushed is walked first.
            self._next[before:] = reversed(self._next[before:])

    def transition(self, name: str) -> Transition:
        return Transition(name, self._state.scan_id, None, self._value(name))

    def _value(self, name: str) -> Any:
        value = self._state.tags.get(name)
        return self._default(name) if value is None else value

    def _default(self, name: str) -> Any:
        tag = self._pdg.tags.get(name)
        return None if tag is None else tag.default

    def is_forced(self, name: str) -> bool:
        """Return whether a force set the tag's present value."""
        return name in self._forces and not value_changed(self._value(name), self._forces[name])

    def _is_input(self, name: str) -> bool:
        return not self._pdg.writers_in_any_run_of(name)

    # -- The nodes ---------------------------------------------------------------

    def _present_of(self, name: str) -> Stored:
        found = self._present.get(name)
        if found is None:
            value = self._value(name)
            if self._scans is None:
                found = Stored(name, value, self._state.scan_id, end="no_scan")
            else:
                found = self._scans.present(name, value)
            self._present[name] = found
        return found

    def _reach(self, parent: Any, stored: Stored, path: PMap, now: bool = True) -> None:
        """Make *stored* a cause of the node *parent*, and explain it if it is new."""
        name = stored.tag_name
        write = stored.write
        present = self._present_of(name)
        # The PLC works out a system tag for each read.  The state does not hold it.
        worked_out = stored.end == "outside" and name not in self._state.tags
        if (
            not worked_out
            and present.write is write
            and not value_changed(self._value(name), stored.value)
            and (self._scans is None or self._scans.unchanged_since(name, stored.scan_id))
        ) or stored is present:
            key: Any = ("tag", name)
        elif write is None:
            key = ("end", name, repr(stored.value), stored.scan_id)
            if key not in self._nodes:
                self._nodes[key] = _Node()
                self._finish(self._nodes[key], stored, key)
        else:
            key = ("write", stored.scan_id, write.ordinal)
            if key not in self._nodes and self._visits(path, stored) >= _MAX_VISITS:
                self._reach(parent, replace(stored, write=None, end="limit"), path)
                return
        if parent is not None:
            self._nodes[parent].causes.append(key)
        if key not in self._nodes or (now and key[0] == "tag" and name not in self._stays):
            self._next.append(_Next(key, stored, path, now))
        self._nodes.setdefault(key, _Node())

    @staticmethod
    def _rung_key(stored: Stored) -> tuple[str, int]:
        assert stored.write is not None
        return stored.tag_name, id(instruction_of(stored.write) or stored.write.run.rung)

    def _visits(self, path: PMap, stored: Stored) -> int:
        return path.get(self._rung_key(stored), (0, 0))[0]

    def _finish(self, node: _Node, stored: Stored, key: Any) -> None:
        """End a path at *node*: at an input, or where the trail stops."""
        name, end = stored.tag_name, stored.end
        if end == "outside" or (self._is_input(name) and end != "not_in_dump"):
            self._add_root(Transition(name, stored.scan_id, None, stored.value), key)
            if self._is_input(name):
                return
        assert end is not None
        node.stuck = end not in ("power_on", "outside")
        self._ends.setdefault((name, end), TrailEnd(name, stored.value, end))

    def _add_root(self, root: Transition, key: Any) -> None:
        known = self._roots.get((root.tag_name, repr(root.to_value)))
        if known is None or root.scan_id > known[0].scan_id:
            self._roots[root.tag_name, repr(root.to_value)] = (root, key)

    def _explain_present(self, item: _Next, node: _Node) -> None:
        """Explain the tag's present value, and what keeps it from changing now."""
        stored = item.stored
        name = stored.tag_name
        if not node.known:
            node.known = True
            self._explain_value(item, node)
        if item.now and name not in self._stays:
            self._stays.add(name)
            self._explain_blockers(item, node)

    def _explain_value(self, item: _Next, node: _Node) -> None:
        stored = item.stored
        name = stored.tag_name
        if self.is_forced(name) or (self._frontier is not None and self._frontier(name)):
            self._add_root(self.transition(name), item.key)
            if self.is_forced(name):
                self._show_forced(name)
            return
        if stored.write is not None:
            node.stuck = stored.end is not None
            self._explain_write(item, node)
            if stored.end is not None:
                # A count changes on every scan, so the report does not announce its next value.
                counts = node.counts and not isinstance(stored.value, bool)
                end = "own_count" if counts else stored.end
                self._ends[name, end] = TrailEnd(name, stored.value, end)
        else:
            if self._is_input(name):
                stored = replace(stored, scan_id=self._state.scan_id)
            self._finish(node, stored, item.key)

    def _explain_blockers(self, item: _Next, node: _Node) -> None:
        """Show the rungs that would change the tag, and what each of them waits for."""
        stored = item.stored
        name = stored.tag_name
        stops_here = self._frontier is not None and self._frontier(name)
        if self.is_forced(name) or stops_here or (stored.write is None and self._is_input(name)):
            return
        value = self._value(name)
        if isinstance(value, bool):
            self._show_holders(item, node, name, value)
        if value is True:
            self._show_resets(name)
        else:
            self._show_setters(item, node, name, value)

    def _explain_write(self, item: _Next, node: _Node) -> None:
        """Add the step of one write, and go on from what its rung read."""
        stored, scans = item.stored, self._scans
        name, write = stored.tag_name, stored.write
        assert scans is not None and write is not None
        rung_key = self._rung_key(stored)
        path = item.path.set(rung_key, (self._visits(item.path, stored) + 1, stored.scan_id))
        journal = scans.journal(stored.scan_id)
        instr = instruction_of(write)
        caller: int | None = None
        for row in rows_of(journal, write.run):
            if row is not write.run and caller is None:
                caller = row.rung_id.rung_index
        triggers, reads = self._because(stored)
        node.counts = any(read.tag_name == name for read in reads)
        # The rung's own loop moves its index, so the index has no source to show.
        loops = {
            loop.idx_tag.name
            for loop in _instructions(write.run.rung)
            if isinstance(loop, ForLoopInstruction)
        }
        node.step = self._add_step(
            name,
            stored.value,
            self._since(stored, triggers, reads),
            write.run.rung_id,
            self._branches.get(id(write.run.rung), write.branch_path),
            triggers,
            "transient" if self._is_changing(stored) and not node.counts else self._kind(stored),
            instr,
            reads=[self._after(read, own_state(instr) - {name}, write) for read in reads],
            unconditional=write.run.sp_tree() is None,
            caller=caller,
        )
        if write.run.sp_tree() is not None and not (triggers or reads):
            # The contacts name no tag that the walk could go on from.
            self._finish(node, replace(stored, end="limit"), item.key)
        own = own_state(instr) | {name}
        for read in triggers:
            self._follow(item.key, read, path, own if node.counts else set(), write)
        # A reset sets the count to 0, whatever it was.
        no_source = loops | (own_state(instr) if was_reset(instr, reads) else set())
        for read in reads:
            if read.tag_name not in no_source:
                self._follow(item.key, read, path, own, write)

    def _because(self, stored: Stored) -> tuple[list[Read], list[Read]]:
        """Return the contacts of a write's rung, and what its instruction read."""
        write, scans = stored.write, self._scans
        assert write is not None and scans is not None
        journal = scans.journal(stored.scan_id)
        reads = operands(journal, write)
        # The contacts of a counter do not matter while it keeps its count or its reset is on.
        # Its CU and CD bits still follow them.
        instr, change = instruction_of(write), write.transition
        idle = keeps_its_value(write) or was_reset(instr, reads)
        idle = idle and stored.tag_name not in _rung_bits(instr)
        # An out() stores the state of its rung.  A shift stores it in its first bit.
        follows = _is_out(write)
        if (
            _instruction_label(instr) == "shift"
            and change.from_value != change.to_value
            and not was_reset(instr, reads)
            and not {t.name for t in instruction_written_tags(instr)} & {r.tag_name for r in reads}
        ):
            follows, idle = True, False
        on = bool(stored.value) if follows else True
        triggers: list[Read] = []
        for row in rows_of(journal, write.run):
            if row is not write.run or not idle:
                triggers += contacts(scans, stored.scan_id, row, on if row is write.run else True)
        reads = [read for read in reads if not self._is_named_constant(read.tag_name)]
        return triggers, [scans.seen(read) for read in reads]

    def _since(self, stored: Stored, triggers: list[Read], reads: list[Read]) -> int:
        """Return the scan to show for a write.

        A rung can have stored the same value for the same reasons on every scan since an
        earlier one.  The reader wants to know that earlier scan.
        """
        scans, write = self._scans, stored.write
        present = self._present_of(stored.tag_name)
        if (
            not isinstance(scans, RecordedScans)
            or stored.scan_id == self._state.scan_id
            or write is None
            or present.write is None
            or present.scan_id != self._state.scan_id
            or not _same(present.write, write)
        ):
            return stored.scan_id
        began = scans.changed_before(stored.tag_name, stored.scan_id + 1)
        first = None if began is None else scans.final(stored, began)
        if first is None or first.write is None or not _same(first.write, write):
            return stored.scan_id

        behind = scans.behind

        def values(found: list[Read]) -> list[tuple[str, str]]:
            return [(read.tag_name, repr(read.value)) for read in found]

        def sources(found: list[Read]) -> list[Any]:
            writes = [behind(read).write for read in found]
            return [None if write is None else instruction_of(write) for write in writes]

        now, then = [*triggers, *reads], [read for part in self._because(first) for read in part]
        same = values(then) == values(now) and sources(then) == sources(now)
        return first.scan_id if same else stored.scan_id

    def _after(self, read: Read, own: Collection[str], write: RungWrite) -> Read:
        """Return *read*, with the count that the instruction stored if it read its own count.

        From a dump, the count that it read is the one the reader sees.
        """
        if read.tag_name not in own or self._scans is None or self._scans.from_tags:
            return read
        for other in self._scans.journal(read.scan_id).writes_for_run(write.run):
            if other.transition.tag_name == read.tag_name:
                read = replace(read, value=other.transition.to_value)
        return read

    def _follow(
        self, parent: Any, read: Read, path: PMap, own: Collection[str], write: RungWrite | None
    ) -> None:
        """Go on from the write whose value a run read.

        *own* holds the tags in which the instruction of *write* keeps its count.  Those lead
        to the value that the count started from.
        """
        scans = self._scans
        assert scans is not None
        name = read.tag_name
        if self._is_named_constant(name):
            return
        if self.is_forced(name) and not value_changed(self._value(name), read.value):
            self._reach(parent, self._present_of(name), path)
            return
        others = self._pdg.rungs_that_may_write(name)
        if scans.from_tags and write is not None and runs_from_zero(write, name, others):
            return
        source = scans.behind(read)
        if (
            write is not None
            and name in own
            and (source.end == "kept" or (source.write is not None and _same(source.write, write)))
        ):
            source = scans.seed(name, read.value, write, others - {write.rung_id})
            if isinstance(scans, RecordedScans) and scans.counted(source, read, write):
                self._nodes[parent].stuck = True
                self._ends[name, "earlier_counts"] = TrailEnd(name, read.value, "earlier_counts")
        elif isinstance(scans, RecordedScans) and source.write is not None:
            seen = path.get(self._rung_key(source))
            changed = seen and scans.changed_before(name, seen[1])
            if seen and (changed is None or changed <= source.scan_id):
                # Rungs that hold each other on lead from scan to scan without a change.
                source = scans.began(read)
        self._reach(parent, source, path, read.scan_id == self._state.scan_id)

    def _is_changing(self, stored: Stored) -> bool:
        """Return whether *stored* is what the next scan leaves in a tag that it changes."""
        present = self._present_of(stored.tag_name)
        return present.end == "changing" and present.write is stored.write

    def _kind(self, stored: Stored) -> StepKind:
        """Return ``trigger_cleared`` for a rung that stored the value and is off now."""
        assert stored.write is not None
        run = stored.write.run
        if stored.scan_id != self._state.scan_id and not any(
            each.enabled for each in self._runs if each.rung is run.rung
        ):
            return "trigger_cleared"
        reset = isinstance(instruction_of(stored.write), ResetInstruction)
        return "reset_active" if reset else "attributed"

    # -- What the rungs do now ----------------------------------------------------

    def _writers(self, name: str) -> dict[int, bool]:
        """Return the rungs that write the tag, each with whether that is unsure."""
        listed = dict.fromkeys(sorted(self._pdg.writers_of.get(name, ())), False)
        return listed | self._aims.writers_of(name)

    def _rung(self, index: int) -> Rung:
        return self._resolver.resolve(self._pdg.rung_nodes[index])

    def _runs_of(self, index: int) -> list[RungRun]:
        rung = self._rung(index)
        return [run for run in self._runs if run.rung is rung]

    def _now(self, index: int) -> tuple[bool | None, list[Read]]:
        """Return whether the last scan ran the rung on, and the contacts that decided it.

        It is None when a dump does not show that.  A rung in a subroutine that no rung
        called is off because of the calls, and its own contacts can keep it off too.
        """
        scans = self._scans
        if self._last_scan is None or scans is None:
            return False, []
        runs = self._runs_of(index)
        on = [run for run in runs if scans.state(run)]
        pending = (on or runs)[-1:]
        if not runs:
            callers = self._callers(self._pdg.rung_nodes[index].subroutine)
            calls = [run for caller in callers for run in self._runs_of(caller)]
            pending = [run for run in calls if not scans.state(run)]
        at = self._state.scan_id
        state = True if on else None if None in map(scans.state, pending) else False
        reads = [read for run in pending for read in contacts(scans, at, run, bool(on))]
        if not runs:
            tags = {name: self._value(name) for name in self._pdg.tags}
            reads += idle_contacts(scans, at, self._rung(index), tags)
        return state, reads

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

    def _show_rung(
        self,
        name: str,
        index: int,
        triggers: list[Read],
        kind: StepKind,
        *,
        uncertain: bool = False,
        reads: Iterable[Read] = (),
    ) -> int:
        node = self._pdg.rung_nodes[index]
        return self._add_step(
            name,
            self._value(name),
            self._state.scan_id,
            node,
            node.branch_path,
            triggers,
            kind,
            self._writing_instruction(index, name),
            reads=reads,
            uncertain=uncertain,
            unconditional=self._rung(index).sp_tree() is None,
        )

    def _show_forced(self, name: str) -> None:
        """Show what the rungs of a forced tag do.  The scan discards what they write."""
        for index in self._writers(name):
            _on, triggers = self._now(index)
            instr = self._writing_instruction(index, name)
            reads = self._reads_now(index, instr)
            self._show_rung(name, index, triggers, "attributed", uncertain=True, reads=reads)

    def _show_resets(self, name: str) -> None:
        """Show what keeps each reset from clearing the bit."""
        for index in self._writers(name):
            instr = self._writing_instruction(index, name)
            if isinstance(instr, ResetInstruction):
                on, triggers = self._now(index)
                if on is not None and (triggers or on):
                    kind: StepKind = "reset_inconsistent" if on else "reset_blocked"
                    self._show_rung(name, index, triggers, kind)

    def _show_holders(self, item: _Next, node: _Node, name: str, value: bool) -> None:
        """Show each other latch or reset that is on and would hold the value by itself."""
        kind: StepKind = "attributed" if value else "reset_active"
        places = {id(self._rung(index)): index for index in self._writers(name)}
        for run in reversed(self._runs):
            index = places.pop(id(run.rung), None)
            if index is None:
                continue
            on, triggers = self._now(index)
            instr = self._writing_instruction(index, name)
            if not isinstance(instr, LatchInstruction if value else ResetInstruction):
                if on is not False or self._stored_now(index, name):
                    # This rung can store the other value, so the rungs before it hold nothing.
                    return
            elif on and triggers and self._shown(name, index) is None:
                self._show_blocker(item, node, name, index, triggers, kind)

    def _show_setters(self, item: _Next, node: _Node, name: str, value: Any) -> None:
        """Show the rungs that would change the tag, and go on from their contacts.

        Such a rung is off, or it is on and waits, as a drum or a counter does.  It can also
        have stored a value that a later rung replaced in the same scan.
        """
        at_default = not value_changed(value, self._default(name))
        # A rung that stored a number in the last scan explains it.  For a bit that a reset holds
        # off, the latches matter too.
        fresh = item.stored.write is not None and item.stored.scan_id == self._state.scan_id
        fresh = fresh and not isinstance(value, bool)
        for index, unsure in self._writers(name).items():
            if not self._can_store(index, name, lambda made: value_changed(made, value)):
                continue
            instr = self._writing_instruction(index, name)
            on, triggers = self._now(index)
            if own_state(instr) and was_reset(instr, self._reads_now(index, instr)):
                # Only the end of the reset changes what the rung does.
                continue
            source = item.stored.write
            stored_it = source is not None and source.run.rung is self._rung(index)
            if stored_it:
                # Its step says why it stored this.  A counter or a drum can wait for more.
                shown = None if node.step is None else self.steps[node.step]
                has = () if shown is None else (*shown.triggers, *shown.reads)
                if not own_state(instr) or {read.tag_name for read in triggers} <= {
                    each.tag_name for each in has
                }:
                    continue
            elif not at_default or (fresh and not own_state(instr)):
                # The value has a source.  Only a rung for this very value matters, as the next
                # step of a sequence does.
                waits_for = self._pdg.rung_nodes[index].condition_reads
                if name not in waits_for or name in {read.tag_name for read in triggers}:
                    continue
            reads: list[Read] = []
            kind: StepKind = "latch_blocked"
            if on:
                stored = self._stored_now(index, name)
                if any(value_changed(made, value) for made in stored):
                    kind = "overwritten"
                elif own_state(instr) or not stored:
                    kind = "waiting"
                    reads = [
                        read for read in self._reads_now(index, instr) if read.tag_name != name
                    ]
                else:
                    continue
            elif on is None and self._setters_of(name, value):
                # The rung can be on, and one of those stores the value after it.
                continue
            if triggers or reads:
                self._show_blocker(item, node, name, index, triggers, kind, reads, unsure)

    def _show_blocker(
        self,
        item: _Next,
        node: _Node,
        name: str,
        index: int,
        triggers: list[Read],
        kind: StepKind,
        reads: Iterable[Read] = (),
        unsure: bool = False,
    ) -> None:
        """Show what a rung does to the tag now, and go on from its contacts."""
        at = self._shown(name, index)
        if at is None:
            at = self._show_rung(name, index, triggers, kind, uncertain=unsure, reads=reads)
        else:
            # The step shows a counter that keeps its count.  It lacks what the counter waits for.
            step = self.steps[at]
            has = {t.tag_name for t in step.triggers}
            triggers = [read for read in triggers if read.tag_name not in has]
            if not triggers:
                return
            contacts_now = (*step.triggers, *_transitions(triggers))
            self.steps[at] = replace(step, kind=kind, triggers=contacts_now)
        key = ("off", name, index)
        self._nodes[key] = _Node(stuck=unsure, step=at)
        node.blockers.append(key)
        for read in [*triggers, *(read for read in reads if self._is_input(read.tag_name))]:
            self._follow(key, read, item.path, (), None)

    def _stored_now(self, index: int, name: str) -> list[Any]:
        """Return what a rung stored in the tag in the last scan."""
        assert self._last_scan is not None
        return [
            write.transition.to_value
            for run in self._runs_of(index)
            for write in self._last_scan.writes_for_run(run)
            if write.transition.tag_name == name
        ]

    def _reads_now(self, index: int, instr: Any) -> list[Read]:
        """Return what an instruction read in the last scan."""
        if self._last_scan is None or self._scans is None:
            return []
        reads = {
            read.tag_name: self._scans.seen(read)
            for run in self._runs_of(index)
            for read in instruction_reads(self._last_scan, run, instr)
        }
        return list(reads.values())

    def _shown(self, name: str, index: int) -> int | None:
        """Return the step that shows what the rung did to the tag in the last scan."""
        node = self._pdg.rung_nodes[index]
        place = (node.rung_index, node.subroutine, node.branch_path)
        for at, step in enumerate(self.steps):
            if (
                step.transition.tag_name == name
                and step.transition.scan_id == self._state.scan_id
                and (step.rung_index, step.subroutine, step.branch_path) == place
            ):
                return at
        return None

    # -- What could have started it -------------------------------------------------

    def unexplained(self) -> list[Transition]:
        """Return the tags whose start the walk did not find, each with its value.

        Those are the tags where a path stops, and a tag that only a loop of rungs holds.
        The asked tags come first.  The reader does not ask who cleared another tag that is at
        its default, so that one counts only when the answer names nothing else.
        """
        found: dict[str, Any] = {}
        for end in self.ends():
            if end.kind == "changing" and end.tag_name in self._asked:
                found[end.tag_name] = self._value(end.tag_name)
            elif (
                end.kind in _NO_START
                or (end.kind == "limit" and not self._roots)
                or (end.kind == "not_in_dump" and not self._is_input(end.tag_name))
            ):
                found[end.tag_name] = end.value
        names = [*(name for name in self._asked if name in found), *found]
        matter = [
            name
            for name in names
            if name in self._asked or value_changed(found[name], self._default(name))
        ]
        names = matter if matter or self._roots else names
        return [
            Transition(name, self._state.scan_id, None, found[name])
            for name in dict.fromkeys(names)
        ]

    def starters(self, goals: list[Transition]) -> tuple[list[Transition], bool]:
        """Return the inputs behind each rung that can have stored one of *goals*.

        The nearest input comes first.  The second value is False when the program alone
        cannot name them all, as with a pointer or a value from another device.
        """
        from pyrung.core.analysis.pdg import _extract_tag_names
        from pyrung.core.analysis.write_sites import reads_through_pointer

        found: dict[str, None] = {}
        all_known = True
        seen: set[tuple[str, str]] = set()
        shown = {root.tag_name for root, _key in self._roots.values()}
        blocks_reset = {
            t.tag_name for step in self.steps if step.kind == "reset_blocked" for t in step.triggers
        }
        todo = deque((goal.tag_name, goal.to_value) for goal in goals)
        while todo:
            name, value = todo.popleft()
            key = (name, "any" if value is _ANY else repr(value))
            if key in seen or (name, "any") in seen or self._is_named_constant(name):
                continue
            seen.add(key)
            if self._is_input(name):
                # A bit that had to have the value that the reader sees started nothing.
                # A bit that had to be off, as a stop button does, did not either.
                same = value is not _ANY and not value_changed(value, self._value(name))
                if not (same and (name in shown or (name in blocks_reset and not value))):
                    found[name] = None
                continue
            for index in self._setters_of(name, value):
                node = self._pdg.rung_nodes[index]
                instr = self._writing_instruction(index, name)
                all_known = all_known and not any(
                    reads_through_pointer(each) or _instruction_label(each) in _ANSWERS_FROM_OUTSIDE
                    for each in self._instructions_for(index, name)
                )
                others = set(node.data_reads | node.own_condition_reads | node.exclusive_reads)
                label, own = _instruction_label(instr), own_state(instr)
                rungs = [index, *self._callers(node.subroutine)]
                if name in own:
                    others -= _extract_tag_names(getattr(instr, "preset", None), {})
                if value is not _ANY and value:
                    # A reset only stores 0.
                    others -= _extract_tag_names(getattr(instr, "reset_condition", None), {})
                # A rung has to be on to store a value.  An out() stores False when it is off.
                # So does the Done bit of a timer without a reset.
                was_on: bool | None = None if value is _ANY else True
                has_reset = getattr(instr, "reset_condition", None) is not None
                called = was_on  # A subroutine runs only while the rung that calls it is on.
                if value is not _ANY and (own or name in node.ote_writes):
                    was_on = bool(value)
                    if own and label not in _COUNTS_WHILE_ON:
                        was_on = True if value and label == "event_drum" else None
                    elif own and not value and has_reset:
                        was_on = None
                        if getattr(instr, "down_condition", None) is None:
                            # Only the reset turns the Done bit off or sets the count to 0.
                            others -= own | (node.own_condition_reads - node.data_reads)
                            rungs = rungs[1:]
                for each in rungs:
                    tree = self._rung(each).sp_tree()
                    state = was_on if each == index else called
                    for leaf in [] if tree is None else _collect_sp_leaves(tree):
                        contact = leaf.condition
                        names = _extract_tag_names(contact, {})
                        others -= names - node.data_reads
                        all_known = all_known and not _has_pointer(contact)
                        needed = _ANY
                        if state is not None and isinstance(
                            contact, (BitCondition, NormallyClosedCondition)
                        ):
                            needed = isinstance(contact, BitCondition) == state
                        todo.extend((each_name, needed) for each_name in sorted(names))
                wanted = dict.fromkeys(others, _ANY)
                if name in others and name in own:
                    wanted[name] = _COUNT
                if value is not _ANY and value:
                    # A reset sets the count or the bits to 0, so it did not do this.
                    moves = own if label in _COUNTS_WHILE_ON or _is_done(instr, name) else set()
                    if label == "shift":
                        moves = {tag.name for tag in instruction_written_tags(instr)}
                    wanted |= dict.fromkeys(moves & others, _COUNT)
                source = self._copied_from(index, name)
                if source is not None:
                    wanted[source] = value
                todo.extend((each_name, wanted[each_name]) for each_name in sorted(wanted))
        return [self.transition(name) for name in found], all_known

    def setters(self, goals: list[Transition]) -> list[Setter]:
        """Return the rungs that can store one of *goals*, with what each of them needs."""
        from pyrung.core.analysis.pdg import _extract_tag_names
        from pyrung.core.validation.render import render_instruction, render_rung_args

        found: list[Setter] = []
        for goal in goals:
            name = goal.tag_name
            for index in self._setters_of(name, goal.to_value):
                node = self._pdg.rung_nodes[index]
                instr = self._writing_instruction(index, name)
                callers = self._callers(node.subroutine)
                called: list[str] = []
                if len({self._pdg.rung_nodes[each].subroutine for each in callers}) < len(callers):
                    # More than one rung calls the subroutine, and one of them is enough.
                    callers = []
                    called = [f"a call to {node.subroutine}"]
                source = self._copied_from(index, name)
                needs = [
                    contact
                    for each in [index, *callers]
                    for contact in self._rung(each)._conditions
                    if _extract_tag_names(contact, {}) != {source}
                ]
                found.append(
                    Setter(
                        tag_name=name,
                        value=goal.to_value,
                        rung_index=node.rung_index,
                        subroutine=node.subroutine,
                        instruction="write"
                        if instr is None
                        else render_instruction(instr, name)[0],
                        needs=", ".join([render_rung_args(needs)] * bool(needs) + called),
                        source=source,
                    )
                )
        return found

    def _setters_of(self, name: str, value: Any) -> list[int]:
        """Return the rungs that can store *value* in the tag, or any value or any count."""

        def fits(made: Any) -> bool:
            return bool(made) if value is _COUNT else not value_changed(made, value)

        writers = self._pdg.writers_of.get(name, frozenset())
        return [
            index
            for index in sorted(writers | self._pdg.unlisted_writers_of(name))
            if value is _ANY or self._can_store(index, name, fits)
        ]

    def _can_store(self, index: int, name: str, fits: Callable[[Any], bool]) -> bool:
        """Return whether a rung can store a value that *fits*.

        A rung can write the tag more than once.  It counts unless every value that it stores
        is known and none of them fits.
        """
        if name in self._pdg.rung_nodes[index].ote_writes:
            return True
        made = [value_from(instr, name) for instr in self._instructions_for(index, name)]
        return not made or any(not isinstance(each, Literal) or fits(each.value) for each in made)

    def _copied_from(self, index: int, name: str) -> str | None:
        """Return the tag whose value a plain copy leaves as it is, or None."""
        instrs = self._instructions_for(index, name)
        made = value_from(instrs[-1], name) if instrs else None
        if not isinstance(made, Affine) or (made.scale, made.offset) != (1, 0):
            return None
        source = self._pdg.tags.get(made.source)
        tag = self._pdg.tags.get(name)
        plain = source is not None and tag is not None and source.type == tag.type
        return made.source if plain and len(instrs) == 1 else None

    # -- The answer -----------------------------------------------------------------

    def roots(self) -> list[Transition]:
        return [root for root, _key in self._roots.values()]

    def ends(self) -> list[TrailEnd]:
        """Return where each path stops, and one tag of each loop of rungs."""
        loops = [TrailEnd(name, self._value(name), "loop") for name in self._loops()]
        return [*loops, *self._ends.values()]

    def is_complete(self) -> bool:
        """Return whether every path ends at an input, a constant or a power-on value."""
        return not any(node.stuck for node in self._nodes.values()) and not self._loops()

    def _loops(self) -> list[str]:
        """Return one tag of each loop of rungs that hold each other, the nearest tag first."""
        waits_for = {key: len(node.causes) for key, node in self._nodes.items()}
        effects: dict[Any, list[Any]] = {}
        for key, node in self._nodes.items():
            for cause in node.causes:
                effects.setdefault(cause, []).append(key)

        def in_loop(key: Any) -> bool:
            seen: set[Any] = set()
            todo = [key]
            while todo:
                causes = set(self._nodes[todo.pop()].causes) - seen
                seen |= causes
                todo += causes
            return key in seen

        found: list[str] = []
        ready = [key for key, count in waits_for.items() if not count]
        for each in [None, *self._nodes]:
            if each is not None and waits_for[each] > 0 and each[0] == "tag" and in_loop(each):
                found.append(each[1])
                waits_for[each] = 0
                ready.append(each)
            while ready:
                for key in effects.get(ready.pop(), ()):
                    waits_for[key] -= 1
                    if waits_for[key] == 0:
                        ready.append(key)
        return found

    def outline(self) -> list[int]:
        """Return the steps on the shortest path from an asked tag to each root."""
        came_from: dict[Any, Any] = {("tag", name): None for name in self._asked}
        order = list(came_from)
        for key in order:
            for cause in self._nodes[key].causes + self._nodes[key].blockers:
                if cause not in came_from:
                    came_from[cause] = key
                    order.append(cause)
        kept: set[int] = set()
        for _root, end in self._roots.values():
            key = end if end in came_from else None
            while key is not None:
                step = self._nodes[key].step
                if step is not None:
                    kept.add(step)
                key = came_from[key]
        return sorted(kept)

    # -- Small helpers ----------------------------------------------------------------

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

    def _is_named_constant(self, name: str) -> bool:
        """Return whether the tag is a constant with a name, which explains no more than 5 does."""
        tag = self._pdg.tags.get(name)
        return tag is not None and tag.readonly and not name.startswith(("sys.", "rtc."))

    def _add_step(
        self,
        name: str,
        value: Any,
        scan_id: int,
        rung: Any,
        branch_path: tuple[int, ...],
        triggers: Iterable[Read],
        kind: StepKind,
        instr: Any,
        *,
        reads: Iterable[Read] = (),
        uncertain: bool = False,
        unconditional: bool = False,
        caller: int | None = None,
    ) -> int:
        """Add a step and return its place.

        A rung that stored the same value from the same contacts and sources in two scans gets
        one step, for the later scan.
        """
        step = ChainStep(
            transition=Transition(name, scan_id, None, value),
            rung_index=rung.rung_index,
            triggers=_transitions(triggers),
            enablers=(),
            fidelity="structural",
            kind=kind,
            instruction=_instruction_label(instr),
            subroutine=rung.subroutine,
            caller_rung_index=caller,
            uncertain=uncertain,
            reads=tuple(
                ValueRead(
                    read.tag_name,
                    None if read.tag_name == name else read.value,
                    read.known,
                )
                for read in reads
            ),
            unconditional=unconditional,
            branch_path=branch_path,
        )
        key = (
            (name, repr(value), step.rung_index, step.subroutine, branch_path, step.instruction),
            kind in ("latch_blocked", "reset_blocked"),
            tuple((t.tag_name, repr(t.to_value)) for t in step.triggers),
            tuple((r.tag_name, repr(r.value)) for r in step.reads),
        )
        at = self._step_keys.setdefault(key, len(self.steps))
        if at == len(self.steps):
            self.steps.append(step)
        elif scan_id > self.steps[at].transition.scan_id:
            self.steps[at] = step
        return at


def _instructions(rung: Rung) -> Iterator[Any]:
    """Yield every instruction of *rung*, with those inside its loops."""
    todo = list(reversed(rung._instructions))
    while todo:
        item = todo.pop()
        yield item
        if isinstance(item, ForLoopInstruction):
            todo += reversed(item.instructions)


def _transitions(reads: Iterable[Read]) -> tuple[Transition, ...]:
    return tuple(
        Transition(r.tag_name, r.scan_id, None, r.value, edge=r.edge, known=r.known) for r in reads
    )


def _is_done(instr: Any, name: str) -> bool:
    """Return whether *name* is the completion flag of a drum."""
    from pyrung.core.analysis.pdg import _extract_tag_names

    return name in _extract_tag_names(getattr(instr, "completion_flag", None), {})


def _rung_bits(instr: Any) -> set[str]:
    """Return the CU and CD bits of a counter, which follow its rung."""
    args = (getattr(instr, field, None) for field in ("cu_bit", "cd_bit"))
    return {arg.tag.name for arg in args if arg is not None}


def _same(one: RungWrite, other: RungWrite) -> bool:
    """Return whether the same instruction made both writes."""
    instr = instruction_of(one)
    return instr is not None and instr is instruction_of(other)


def _is_out(write: RungWrite) -> bool:
    return isinstance(instruction_of(write), OutInstruction)


def _has_pointer(contact: Any) -> bool:
    from pyrung.core.instruction.resolvers import reads_indexed_element

    return reads_indexed_element(list(vars(contact).values()))
