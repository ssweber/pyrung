"""Slice elision: sound-by-construction state-key elision.

Answers a single structural question per candidate stateful tag ``X``:

    "Is X always written before it is read, in every structurally distinct
    single-scan scenario?"

If yes, ``X``'s scan-entry value never reaches any computation, so ``X`` is
scan-local and can be dropped from PILOT's world key.

This is a single-scan hypothetical over *all* entry states.  Because the
reachable entry states are a subset of all entry states, an answer that holds
for every entry state holds for the reachable ones too — which decouples
elision from reachability entirely.

Pipeline per candidate:

0. Fast path — def-use chains: if ``X``'s entry version has no readers and the
   first write is unconditional, ``X`` is trivially write-before-read.  The
   chains count a write that its instruction can skip as a read of the entry
   version.
1. Slice — the rungs that touch ``X`` (writers + readers, incl. subroutines).
2. Closure — the transitive set of entry-state tags that can affect the
   conditions gating those rungs (``_upstream_closure``).
3. Free variables — the closure tags that classify already tracks
   (``stateful_dims`` ∪ ``nondeterministic_dims``); every other closure tag is
   provably scan-local already, so it is fixed at its default.  Plus oneshot
   and rising/falling-edge memory keys.  An input that is a pointer also gets
   its power-on value, which can be outside its declared values.
4. Enumerate — the cross product of the free variables' domains (capped).
5. Check — for each combination, run one natural-mode scan of the full program
   and detect whether any read of ``X`` saw its scan-entry value.
6. Decide — all combinations write-before-read ⇒ elidable.

When every rung that touches ``X`` is in one subroutine, and nothing outside
the program reads ``X``, a cheaper check runs first (``_local_slice_check``):
one call of that subroutine's body, from every entry state of the tags its own
rungs decide ``X``'s accesses by.  If each call writes ``X`` before reading it,
no read anywhere sees a value from before the call, so ``X`` need not be
written every scan.  The historian idiom needs it: a slot per id, written and
read back in the same call, behind call sites whose conditions reach the whole
program.

Soundness notes:

* Free variables are restricted to ``stateful_dims`` ∪ ``nondeterministic_dims``.
  classify has already proven every other written tag scan-local, so fixing it
  at its default in the hypothetical scan is sound.
* Timer/counter accumulators enter the closure via ``exclusive_reads`` and are
  enumerated across their threshold-partitioned domains.  Their sub-tick
  fractional memory is *not* modelled — it is unnecessary, because within one
  scan the integer accumulator advances by at most one unit, and a threshold
  partition that contains a representative ``p`` also covers ``p+1``'s
  condition behaviour.
* Drum and shift instructions carry cross-scan memory that is not modelled; a
  candidate whose slice depends on one bails conservatively (kept stateful).
* Some instructions read a field only on some of the scans they run, as their
  own memory, their own step or the values they read decide
  (``_state_decided_read_fields``).  A time drum reads the preset of the step
  it times, and only once its rung was on the scan before.  The scans here
  start every instruction's memory at its default, so they may never see that
  read.  So each such instruction the check's scans run counts as reading
  every tag those fields name (``_EntryRead``).  A tag the scan wrote before
  the instruction ran is no entry read.
* An instruction can skip a write because of the text that it reads.  The
  scans here do not try every text, so they may never see that skip.  So the
  instruction counts as reading each tag that it can leave alone this way
  (``instruction_text_decided_targets``).
* A continuous search reads its own result to resume after it.  That result
  goes to the full check, as a timer's accumulator does.
* An unclassified tag (no inferrable domain) in the closure also bails.

Anything that cannot be partitioned, or whose cross product exceeds the cap,
bails conservatively — the candidate is kept stateful.  Bailing is always
sound; it only costs aggressiveness.
"""

from __future__ import annotations

import itertools
import threading
from collections import defaultdict
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from pyrung.core.analysis.pdg import (
    ProgramGraph,
    _extract_tag_names,
    _extract_write_targets,
    continuous_search_results,
)
from pyrung.core.analysis.write_sites import (
    instruction_text_decided_targets,
    instruction_write_targets,
)
from pyrung.core.condition import (
    AllCondition,
    AnyCondition,
    Condition,
    FallingEdgeCondition,
    RisingEdgeCondition,
)
from pyrung.core.context import ConditionView, ScanContext
from pyrung.core.executor import execute_program
from pyrung.core.instruction.advanced import SearchInstruction, ShiftInstruction
from pyrung.core.instruction.calc import CalcInstruction
from pyrung.core.instruction.coils import LatchInstruction, OutInstruction, ResetInstruction
from pyrung.core.instruction.control import (
    FOR_COUNT_MASK_16,
    BreakInstruction,
    CallInstruction,
    ContinueInstruction,
    EnabledFunctionCallInstruction,
    ForLoopInstruction,
    FunctionCallInstruction,
    ReturnInstruction,
    for_count_mask,
    iter_body_rows,
)
from pyrung.core.instruction.counters import CountDownInstruction, CountUpInstruction
from pyrung.core.instruction.data_transfer import (
    BlockCopyInstruction,
    CopyInstruction,
    FillInstruction,
)
from pyrung.core.instruction.drums import (
    EventDrumInstruction,
    TimeDrumInstruction,
    TimeEventDrumInstruction,
)
from pyrung.core.instruction.operands import ConstArg
from pyrung.core.instruction.out_variants import (
    DebounceInstruction,
    FlasherInstruction,
    TimedInstruction,
    ToggleInstruction,
)
from pyrung.core.instruction.packing import (
    PackBitsInstruction,
    PackTextInstruction,
    PackWordsInstruction,
    UnpackToBitsInstruction,
    UnpackToWordsInstruction,
)
from pyrung.core.instruction.send_receive import ModbusReceiveInstruction, ModbusSendInstruction
from pyrung.core.instruction.timers import OffDelayInstruction, OnDelayInstruction
from pyrung.core.rung import Rung
from pyrung.core.site_memory import EDGE_MEMORY, site_table_of
from pyrung.core.state import SystemState
from pyrung.core.tag import ImmediateRef

from ..classify import FAULT_FLAGS
from ..results import PENDING

if TYPE_CHECKING:
    from pyrung.core.program import Program
    from pyrung.core.tag import Tag


# Maximum size of a candidate's free-variable cross product.  Larger ⇒ bail.
_SLICE_COMBO_CAP = 1024

# Fixed scan timestep, mirroring the traced elision scans.
_SLICE_DT = 0.010

# The fields that an instruction reads only on some of the scans it runs.  Its own memory,
# its own step or the values it reads decide whether it reads them.  The scans here start
# that state at its default, so they may never see the read.  A class listed with no fields
# reads its fields according to its rung and its index tags.  The check's scans try each
# value of those.  A class that is not listed counts all of its fields.
_STATE_DECIDED_READS: dict[type, tuple[str, ...]] = {
    # A drum reads its current step's preset and event, and its jump step on a jump edge.
    TimeDrumInstruction: ("presets", "jump_step"),
    TimeEventDrumInstruction: ("presets", "jump_step", "events"),
    EventDrumInstruction: ("jump_step", "events"),
    # An off-delay reads its preset only once it has been on.
    OffDelayInstruction: ("preset",),
    # A debounce reads each preset in only one state of its rung and target.
    DebounceInstruction: ("on_preset", "off_preset"),
    # A search stops at its first match, and a continuous one starts after its last result.
    SearchInstruction: ("value", "search_range"),
    ShiftInstruction: ("bit_range",),
    # A send reads its source and device ID, and a receive its device ID, only as a request
    # starts, in live I/O.
    ModbusSendInstruction: ("source", "device_id"),
    ModbusReceiveInstruction: ("device_id",),
    **dict.fromkeys(
        (
            OnDelayInstruction,
            CountUpInstruction,
            CountDownInstruction,
            FlasherInstruction,
            TimedInstruction,
            ToggleInstruction,
            CopyInstruction,
            BlockCopyInstruction,
            FillInstruction,
            CalcInstruction,
            PackBitsInstruction,
            PackWordsInstruction,
            PackTextInstruction,
            UnpackToBitsInstruction,
            UnpackToWordsInstruction,
            FunctionCallInstruction,
            EnabledFunctionCallInstruction,
            ForLoopInstruction,
            OutInstruction,
            LatchInstruction,
            ResetInstruction,
            CallInstruction,
            ReturnInstruction,
            BreakInstruction,
            ContinueInstruction,
        ),
        (),
    ),
}


# ---------------------------------------------------------------------------
# Write-before-read instrumentation
# ---------------------------------------------------------------------------


class _WriteBeforeReadContext(ScanContext):
    """ScanContext that flags whether one watched tag is read from entry.

    ``entry_read_seen`` becomes True the first time the watched tag is read
    before any write to it occurred during the scan — i.e. a read that
    observed the tag's scan-entry value.
    """

    __slots__ = ("_watched", "entry_read_seen")

    def __init__(self, state: SystemState, watched: str) -> None:
        super().__init__(state)
        self._watched = watched
        self.entry_read_seen = False

    def _new_condition_view(self, *, live: bool = False) -> _WBRConditionView:
        return _WBRConditionView(self, live=live)

    def get_tag(self, name: str, default: Any = None) -> Any:
        if name == self._watched and name not in self._tags_pending:
            self.entry_read_seen = True
        return super().get_tag(name, default)


class _EntryRead:
    """Stands in for one instruction's ``execute`` while the check's scans run.

    Before the instruction runs, this counts it as reading each tag that its state-decided
    fields name.  So the check sees a read that the instruction's own memory would cause on
    another scan.  In any other context, it runs the instruction as it is.
    """

    __slots__ = ("_instr", "_names")

    def __init__(self, instr: Any, names: frozenset[str]) -> None:
        self._instr = instr
        self._names = names

    def __call__(self, ctx: ScanContext, enabled: bool) -> None:
        instr = self._instr
        if (
            isinstance(ctx, _WriteBeforeReadContext)
            and ctx._watched in self._names
            and ctx._watched not in ctx._tags_pending
            and (enabled or not instr.is_inert_when_disabled())
        ):
            ctx.entry_read_seen = True
        type(instr).execute(instr, ctx, enabled)


# Two checks of one program must not swap the same instruction's ``execute`` at once.
# The lock is one for the whole process, so it serialises the checks of every program.
_ENTRY_READS_LOCK = threading.RLock()


@contextmanager
def _entry_reads(instrs: tuple[Any, ...], names: Mapping[int, frozenset[str]]) -> Iterator[bool]:
    """Install :class:`_EntryRead` on each of *instrs* for the scans of one check.

    Yield False when an instruction already has an ``execute`` of its own, or cannot take
    one.  The check then keeps the tag.
    """
    if not instrs:
        yield True
        return
    with _ENTRY_READS_LOCK:
        installed: list[Any] = []
        try:
            for instr in instrs:
                if "execute" in getattr(instr, "__dict__", {}):
                    yield False
                    return
                try:
                    instr.execute = _EntryRead(instr, names[id(instr)])
                except AttributeError:
                    yield False
                    return
                installed.append(instr)
            yield True
        finally:
            for instr in installed:
                del instr.execute


class _WBRConditionView(ConditionView):
    """Condition view that reports watched-tag entry reads.

    A row's view is taken as the solve reaches it, so a read is an entry read
    when no write to the tag came before the view (a live view's pending map
    is the context's own, so it sees every write up to the read).
    """

    __slots__ = ("_wbr_ctx",)

    def __init__(self, ctx: _WriteBeforeReadContext, *, live: bool = False) -> None:
        super().__init__(ctx, live=live)
        self._wbr_ctx = ctx

    def get_tag(self, name: str, default: Any = None) -> Any:
        if name == self._wbr_ctx._watched and name not in self._tags_snapshot:
            self._wbr_ctx.entry_read_seen = True
        return super().get_tag(name, default)


# ---------------------------------------------------------------------------
# Static helpers
# ---------------------------------------------------------------------------


def _upstream_closure(graph: ProgramGraph, seed_tags: frozenset[str]) -> frozenset[str]:
    """All tags transitively upstream of *seed_tags* through the PDG.

    Multi-seeded variant of :meth:`ProgramGraph.upstream_slice`.
    The seed tags are included in the result.
    """
    result: set[str] = set(seed_tags)
    for tag in seed_tags:
        result |= graph.upstream_slice(tag)
    return frozenset(result)


def _iter_loop_instructions(loop: ForLoopInstruction) -> Any:
    """Yield every instruction in a forloop's body, nested loops included."""
    for child in loop.instructions:
        yield child
        if isinstance(child, ForLoopInstruction):
            yield from _iter_loop_instructions(child)


def _iter_program_instructions(program: Program) -> Any:
    """Yield every instruction in the program (main + subroutines + loops)."""

    def walk_rung(rung: Rung) -> Any:
        for item in rung._execution_items:
            if isinstance(item, Rung):
                yield from walk_rung(item)
            else:
                yield item
                if isinstance(item, ForLoopInstruction):
                    yield from _iter_loop_instructions(item)

    for rung in program.rungs:
        yield from walk_rung(rung)
    for rungs in program.subroutines.values():
        for rung in rungs:
            yield from walk_rung(rung)


def _instruction_write_targets(instr: Any, tag_refs: dict[str, Tag]) -> set[str]:
    """Return the set of tag names written by *instr*, as ``write_sites`` lists them."""
    targets: set[str] = set()
    for target in instruction_write_targets(instr):
        writes, _ = _extract_write_targets(target, tag_refs)
        targets.update(writes)
    return targets


def _collect_hidden_memory_info(
    program: Program,
    tag_refs: dict[str, Tag],
) -> tuple[frozenset[str], tuple[tuple[str, frozenset[str]], ...]]:
    """Survey instructions for unmodelled cross-scan memory and oneshot keys.

    Return ``(drum_shift_writes, oneshot_key_writes)``.  *drum_shift_writes* is the set of
    tags written by drum, shift and Out coil variant instructions.  Slice elision does not
    model their hidden memory.  *oneshot_key_writes* pairs each oneshot instruction's
    ``_oneshot`` memory key with the tags it writes.  A oneshot forloop runs its whole body
    only on its rung's rising edge.  So its key pairs with every tag written in the body,
    not just the loop index.
    """
    drum_shift_writes: set[str] = set()
    oneshot_key_writes: list[tuple[str, frozenset[str]]] = []

    for instr in _iter_program_instructions(program):
        targets = _instruction_write_targets(instr, tag_refs)
        if isinstance(instr, ForLoopInstruction) and instr._oneshot:
            for child in _iter_loop_instructions(instr):
                targets |= _instruction_write_targets(child, tag_refs)
        if isinstance(
            instr,
            (
                EventDrumInstruction,
                TimeDrumInstruction,
                TimeEventDrumInstruction,
                ShiftInstruction,
                ToggleInstruction,
                DebounceInstruction,
                FlasherInstruction,
                TimedInstruction,
            ),
        ):
            drum_shift_writes.update(targets)
        if getattr(instr, "_oneshot", False):
            oneshot_key_writes.append((instr.memory_key("_oneshot"), frozenset(targets)))

    return frozenset(drum_shift_writes), tuple(oneshot_key_writes)


def _state_decided_read_fields(instr: Any) -> tuple[str, ...]:
    """Return the fields of *instr* that :data:`_STATE_DECIDED_READS` lists for its class."""
    cls = type(instr)
    fields = _STATE_DECIDED_READS.get(cls)
    if fields is None:
        return (*getattr(cls, "_reads", ()), *getattr(cls, "_conditions", ()))
    return fields


def _collect_state_decided_reads(
    program: Program,
) -> tuple[dict[str, tuple[Any, ...]], dict[int, frozenset[str]]]:
    """Return the tags each instruction may read on a scan that the slice checks never show.

    The result is ``(readers, names)``.  *readers* maps a tag to the instructions that may
    read it that way.  *names* maps ``id(instr)`` to the tags that the instruction may read
    that way.
    """
    readers: dict[str, list[Any]] = defaultdict(list)
    names: dict[int, frozenset[str]] = {}
    for instr in _iter_program_instructions(program):
        found: set[str] = set()
        for field_name in _state_decided_read_fields(instr):
            value = getattr(instr, field_name, None)
            found |= _extract_tag_names(value, {})
        # The text decides whether the instruction writes these.  When it skips the write, the
        # old value stays.  So the check counts the instruction as a reader of that value.
        for target in instruction_text_decided_targets(instr):
            found |= _extract_write_targets(target, {})[0]
        if found and id(instr) not in names:
            names[id(instr)] = frozenset(found)
            for name in found:
                readers[name].append(instr)
    return {name: tuple(instrs) for name, instrs in readers.items()}, names


def _collect_edge_tags(program: Program) -> frozenset[str]:
    """Collect tags referenced by explicit rise()/fall() conditions anywhere.

    Walks rung conditions, branch conditions, and instruction condition fields
    so that an edge condition nested inside an instruction guard is not missed.
    """
    result: set[str] = set()

    def walk_condition(cond: Any) -> None:
        if isinstance(cond, (RisingEdgeCondition, FallingEdgeCondition)):
            tag = cond.tag
            wrapped = tag.value if isinstance(tag, ImmediateRef) else tag
            name = getattr(wrapped, "name", None)
            if isinstance(name, str):
                result.add(name)
            return
        if isinstance(cond, (AllCondition, AnyCondition)):
            for child in cond.conditions:
                walk_condition(child)

    def walk_instruction(instr: Any) -> None:
        for field_name in getattr(type(instr), "_conditions", ()):
            value = getattr(instr, field_name, None)
            if isinstance(value, Condition):
                walk_condition(value)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    if isinstance(item, Condition):
                        walk_condition(item)
        if isinstance(instr, ForLoopInstruction):
            for row in iter_body_rows(instr):
                for cond in row._conditions:
                    walk_condition(cond)
            for child in instr.instructions:
                walk_instruction(child)

    def walk_rung(rung: Rung) -> None:
        for cond in rung._conditions:
            walk_condition(cond)
        for branch in rung._branches:
            walk_rung(branch)
        for item in rung._execution_items:
            if not isinstance(item, Rung):
                walk_instruction(item)

    for rung in program.rungs:
        walk_rung(rung)
    for rungs in program.subroutines.values():
        for rung in rungs:
            walk_rung(rung)

    return frozenset(result)


def _collect_caller_condition_reads(graph: ProgramGraph) -> dict[str, frozenset[str]]:
    """Map each subroutine name to the union of its call-site condition reads."""
    caller: dict[str, set[str]] = defaultdict(set)
    for node in graph.rung_nodes:
        for sub_name in node.calls:
            caller[sub_name].update(node.condition_reads)
    return {name: frozenset(reads) for name, reads in caller.items()}


# ---------------------------------------------------------------------------
# Per-candidate elision analysis
# ---------------------------------------------------------------------------


class _SliceElision:
    """Per-program slice-elision analyzer.

    Holds the program-wide precomputed indices and exposes
    :meth:`candidate_elidable` for one candidate stateful tag at a time.
    """

    def __init__(
        self,
        program: Program,
        graph: ProgramGraph,
        stateful_dims: Mapping[str, tuple[Any, ...]],
        nondeterministic_dims: Mapping[str, tuple[Any, ...]],
        observed: frozenset[str] = frozenset(),
    ) -> None:
        self.program = program
        self.graph = graph
        self.stateful_dims = stateful_dims
        self.nondeterministic_dims = nondeterministic_dims
        # Tags read from outside the program.
        self.observed = observed

        tag_refs = dict(graph.tags)
        self.drum_shift_writes, self.oneshot_key_writes = _collect_hidden_memory_info(
            program, tag_refs
        )
        # Tags written by a oneshot instruction.  A oneshot write does not fire every scan.
        # Def-use chains record it as a write that always happens, so the fast path cannot
        # trust them for these tags.
        self.oneshot_written_tags: frozenset[str] = frozenset(
            tag for _key, targets in self.oneshot_key_writes for tag in targets
        )
        # Tags an instruction reads back before writing (a timer's or
        # counter's accumulator, a drum's step).  Def-use chains leave these
        # exclusive reads out, so the fast path would take a timer's
        # accumulator, which its own tick reads every scan, for scan-local.
        # A continuous search reads its result back the same way, to resume after it.
        self.self_read_tags: frozenset[str] = frozenset().union(
            *(node.exclusive_reads for node in graph.rung_nodes)
        ) | continuous_search_results(program)
        # The instructions that may read a tag on a scan their own memory decides.
        self.state_decided_readers, self.state_decided_names = _collect_state_decided_reads(program)
        self.edge_tags = _collect_edge_tags(program)
        self.caller_condition_reads = _collect_caller_condition_reads(graph)
        # The checks run scans on the interpreter, which has no iteration cap.  A 32-bit For
        # count can run up to 2147483647 times (a positive Dint), so a program with one gets
        # no enumerated check.  A constant count is read whole too, but a constant of 65535
        # or less runs no more iterations than a 16-bit count.
        self.runs_a_wide_for = any(
            isinstance(instr, ForLoopInstruction)
            and for_count_mask(instr.count) > FOR_COUNT_MASK_16
            and not (
                isinstance(instr.count, ConstArg)
                and isinstance(instr.count.value, int)
                and instr.count.value <= FOR_COUNT_MASK_16
            )
            for instr in _iter_program_instructions(program)
        )

        # Memoized scan-locality results, plus a recursion guard.  Determining
        # whether one tag is scan-local can require recursively checking
        # unclassified closure tags; a cycle means cross-scan dependence.
        self._scan_local_memo: dict[str, bool] = {}
        self._in_progress: set[str] = set()
        # Memoized upstream closures keyed by seed set.  Candidates that
        # touch the same rungs produce identical seeds, so the same
        # closure BFS repeats heavily across _slice_check calls.
        self._closure_memo: dict[frozenset[str], frozenset[str]] = {}

    # -- fast path ---------------------------------------------------------

    def _fast_path_elidable(self, candidate: str) -> bool:
        """Return True when def-use chains prove an unconditional write before any read.

        This calls ``ProgramGraph.unconditional_write_before_read`` and adds two guards.  A
        tag written by a oneshot instruction is never eligible.  The oneshot write fires only
        on first activation, but def-use chains record it as a normal write.  So a later read
        could observe the entry value on later scans.  A tag that an instruction reads back
        before writing it (``self_read_tags``) is not eligible either, because def-use chains
        do not record that as a read.  Such tags fall through to the full slice check.
        """
        if candidate in self.oneshot_written_tags or candidate in self.self_read_tags:
            return False
        return self.graph.unconditional_write_before_read(candidate)

    # -- scan-locality determination --------------------------------------

    def _is_scan_local(self, name: str) -> bool:
        """Return whether *name* is always written before it is read.  The result is memoized.

        A scan-local tag's entry value is never observed, so it can be dropped
        from the world key.  Used both for top-level candidates and,
        recursively, for unclassified tags found inside a candidate's closure.
        A dependency cycle means the tag's value depends on its own scan-entry
        value — cross-scan state — so it is conservatively not scan-local.
        """
        cached = self._scan_local_memo.get(name)
        if cached is not None:
            return cached
        if name in self._in_progress:
            return False

        tag = self.graph.tags.get(name)
        if tag is None or name in FAULT_FLAGS:
            # A fault flag carries from scan to scan.  The one-shot survey
            # here reads only the declared write targets, not
            # ``_fault_writes``, so a flag is never taken for scan-local.
            self._scan_local_memo[name] = False
            return False

        if not self.graph.all_readers_of.get(name):
            # A tag with no readers is only scan-local when unconditionally
            # written — its exit value is always fresh.  A conditionally-written
            # tag's entry value persists as the exit value on the no-write path,
            # which is cross-scan state even if nothing reads it.
            if self._fast_path_elidable(name):
                self._scan_local_memo[name] = True
                return True

        if self._fast_path_elidable(name):
            self._scan_local_memo[name] = True
            return True

        self._in_progress.add(name)
        try:
            result = self._slice_check(name, tag)
        finally:
            self._in_progress.discard(name)
        self._scan_local_memo[name] = result
        return result

    def candidate_elidable(self, candidate: str) -> tuple[bool, str]:
        """Return ``(elidable, reason)`` for one candidate stateful tag."""
        if self.graph.tags.get(candidate) is None:
            return False, ""
        if not self._is_scan_local(candidate):
            return False, ""
        if not self.graph.all_readers_of.get(candidate):
            return True, "no_readers"
        if self._fast_path_elidable(candidate):
            return True, "fast_path"
        return True, "enumerated"

    # -- full slice check --------------------------------------------------

    def _slice_check(self, candidate: str, tag: Tag) -> bool:
        """Run the full enumerate-and-scan write-before-read check."""
        if self.runs_a_wide_for:
            return False
        graph = self.graph
        writer_rungs = graph.writers_of.get(candidate, frozenset())
        reader_rungs = graph.all_readers_of.get(candidate, frozenset())
        x_touching = writer_rungs | reader_rungs
        if self._local_slice_check(candidate, x_touching):
            return True

        # Step 2: condition seed + transitive closure.  An index decides which
        # element a touching rung reaches (``copy(DS[P], N)`` reads X only at
        # one P), so the tags it reads seed the closure like conditions do.
        seed: set[str] = set()
        for rung_idx in x_touching:
            node = graph.rung_nodes[rung_idx]
            seed.update(node.condition_reads)
            seed.update(node.data_reads & graph.index_tags)
            if node.subroutine is not None:
                seed.update(self.caller_condition_reads.get(node.subroutine, frozenset()))
        seed.discard(candidate)
        seed_key = frozenset(seed)
        memoized = self._closure_memo.get(seed_key)
        if memoized is None:
            memoized = _upstream_closure(graph, seed_key)
            self._closure_memo[seed_key] = memoized
        closure = set(memoized)
        closure.discard(candidate)

        relevant_tags = closure | {candidate}

        # Bail: drum/shift hidden memory feeds the slice.
        if relevant_tags & self.drum_shift_writes:
            return False

        # Step 3: free variables and their domains.
        var_kinds: list[str] = []  # "tag" | "mem"
        var_names: list[str] = []
        domains: list[tuple[Any, ...]] = []

        for name in sorted(closure):
            if name in self.stateful_dims:
                # A stateful closure tag that is itself scan-local has an
                # irrelevant entry value — fix it at its default and let the
                # scan recompute it, shrinking the cross product.
                if self._is_scan_local(name):
                    continue
                domain = self.stateful_dims[name]
                # An absorbed timer's Done has a third value, PENDING, that no
                # scan stores.
                if PENDING in domain:
                    return False
            elif name in self.nondeterministic_dims:
                domain = self._input_values(name)
            else:
                # Not a tracked dimension.  A readonly tag is a constant — its
                # default is its value, so fixing it there is exact.  Any other
                # tag (combinational, comparison-only absorbed, unclassified)
                # may only be fixed at its default when it is itself
                # scan-local; otherwise its entry value matters but has no
                # enumerable domain, and the candidate must bail.
                closure_tag = self.graph.tags.get(name)
                if closure_tag is not None and closure_tag.readonly:
                    continue
                if self._is_scan_local(name):
                    continue
                return False
            if not domain:
                return False
            var_kinds.append("tag")
            var_names.append(name)
            domains.append(tuple(domain))

        # Oneshot memory keys whose instruction writes a relevant tag.
        for key, targets in self.oneshot_key_writes:
            if targets & relevant_tags:
                var_kinds.append("mem")
                var_names.append(key)
                domains.append((False, True))

        # The memory of every edge contact reading a relevant tag: a contact's
        # result, and so which rungs it powers, turns on the bit it last saw.
        edge_keys = self._edge_memory_keys(relevant_tags)
        if edge_keys is None:
            return False
        for key in edge_keys:
            var_kinds.append("mem")
            var_names.append(key)
            domains.append((False, True))

        # Step 4: cap the cross product.
        total = 1
        for domain in domains:
            total *= len(domain)
            if total > _SLICE_COMBO_CAP:
                return False

        # Step 5: one natural scan per combination.
        with self._entry_reads(candidate) as installed:
            return installed and self._each_scan_writes_first(
                candidate, tag, var_kinds, var_names, domains
            )

    def _input_values(self, name: str) -> tuple[Any, ...]:
        """Return the values that the checks try for the input *name*.

        A pointer also gets its power-on value.  Its ``choices`` can leave that value out,
        and with it the pointer can sit outside its block and skip a write.
        """
        domain = tuple(self.nondeterministic_dims[name])
        if domain and name in self.graph.index_tags:
            default = self.graph.tags[name].default
            if default not in domain:
                return (*domain, default)
        return domain

    def _entry_reads(self, candidate: str) -> Any:
        """Return :func:`_entry_reads` for the readers of *candidate*.

        The readers are the instructions that may read *candidate* on another scan.
        """
        return _entry_reads(self.state_decided_readers.get(candidate, ()), self.state_decided_names)

    def _each_scan_writes_first(
        self,
        candidate: str,
        tag: Tag,
        var_kinds: list[str],
        var_names: list[str],
        domains: list[tuple[Any, ...]],
    ) -> bool:
        """Return whether one natural scan from each combination writes *candidate* first."""
        x_default = tag.default
        for combo in itertools.product(*domains):
            tag_values: dict[str, Any] = {}
            memory_values: dict[str, Any] = {}
            if x_default is not None:
                tag_values[candidate] = x_default
            for kind, name, value in zip(var_kinds, var_names, combo, strict=True):
                if kind == "tag":
                    tag_values[name] = value
                else:
                    memory_values[name] = value

            state = SystemState().with_tags(tag_values) if tag_values else SystemState()
            if memory_values:
                state = state.with_memory(memory_values)
            ctx = _WriteBeforeReadContext(state, candidate)
            ctx.set_memory("_dt", _SLICE_DT)
            execute_program(self.program, ctx, mode="natural")
            if ctx.entry_read_seen:
                return False
            if candidate not in ctx._tags_pending:
                return False

        return True

    def _local_slice_check(self, candidate: str, x_touching: frozenset[int]) -> bool:
        """Check write-before-read within each call of the one subroutine that touches X.

        The free variables are the tags that the subroutine's own rungs use to decide X's
        accesses.  These are the conditions and indexes of the touching rungs, closed over
        the subroutine's writers only.  Each takes any value of its domain at the call.  A
        tag that the subroutine writes unconditionally, above every rung of it that reads
        the tag (``HistIdIdx`` from ``HistorianId``), holds a value from that write wherever
        it matters.  So it stays at its default.  A call that never reaches X leaves X
        alone.  A later call writes before it reads too, so no read sees what X held before.
        The check bails on a projected or property-read X (its exit value would show), on a
        subroutine that calls another, and on anything the global check bails on.
        """
        graph = self.graph
        nodes = [graph.rung_nodes[i] for i in x_touching]
        sub = nodes[0].subroutine if nodes else None
        if sub is None or any(node.subroutine != sub for node in nodes):
            return False
        if candidate in self.observed or candidate in self.edge_tags:
            return False
        sub_nodes = [node for node in graph.rung_nodes if node.subroutine == sub]
        if any(node.calls for node in sub_nodes):
            return False

        def writes_first(name: str) -> bool:
            """Return whether an unconditional rung of *sub* writes the tag before its readers."""
            if name in self.oneshot_written_tags:
                return False
            reads = [
                node.rung_index
                for node in sub_nodes
                if name in node.condition_reads | node.data_reads | node.exclusive_reads
            ]
            writes = [
                node.rung_index
                for node in sub_nodes
                if name in node.sure_writes
                and not node.branch_path
                and not node.own_condition_reads
            ]
            return bool(writes) and (not reads or min(writes) < min(reads))

        closure: set[str] = set()
        pending: list[str] = []
        for node in nodes:
            pending.extend(node.condition_reads | (node.data_reads & graph.index_tags))
        while pending:
            name = pending.pop()
            if name == candidate or name in closure:
                continue
            closure.add(name)
            for node in sub_nodes:
                if name in node.all_writes:
                    pending.extend(node.condition_reads | node.data_reads | node.exclusive_reads)

        relevant = closure | {candidate}
        if relevant & (self.drum_shift_writes | self.edge_tags):
            return False
        if any(targets & relevant for _key, targets in self.oneshot_key_writes):
            return False

        names: list[str] = []
        domains: list[tuple[Any, ...]] = []
        total = 1
        for name in sorted(closure):
            if writes_first(name):
                continue
            if name in self.stateful_dims:
                domain = self.stateful_dims[name]
                if PENDING in domain:
                    return False
            elif name in self.nondeterministic_dims:
                domain = self._input_values(name)
            else:
                closure_tag = graph.tags.get(name)
                if closure_tag is not None and closure_tag.readonly:
                    continue
                return False
            if not domain:
                return False
            total *= len(domain)
            if total > _SLICE_COMBO_CAP:
                return False
            names.append(name)
            domains.append(tuple(domain))

        x_default = graph.tags[candidate].default
        with self._entry_reads(candidate) as installed:
            if not installed:
                return False
            for combo in itertools.product(*domains):
                tag_values = dict(zip(names, combo, strict=True))
                if x_default is not None:
                    tag_values[candidate] = x_default
                state = SystemState().with_tags(tag_values) if tag_values else SystemState()
                ctx = _WriteBeforeReadContext(state, candidate)
                ctx.set_memory("_dt", _SLICE_DT)
                self.program._call_subroutine_ctx(sub, ctx)
                if ctx.entry_read_seen:
                    return False
        return True

    def _edge_memory_keys(self, tags: set[str]) -> tuple[str, ...] | None:
        """Return ``_edge:e{N}`` for every edge contact that reads one of *tags*, or None to bail.

        Each contact keeps its own bit (``site_memory``).  So a tag read by two contacts gives
        two free variables.  If a program has edge contacts on *tags* but no site table
        (assembled by hand), this returns None.
        """
        if not tags & self.edge_tags:
            return ()
        table = site_table_of(self.program)
        if table is None:
            return None
        return tuple(f"{EDGE_MEMORY}:{site.key}" for site in table.edge_sites if site.tag in tags)


# ---------------------------------------------------------------------------
# Pipeline-compatible entry point
# ---------------------------------------------------------------------------


def _elide_sliced(
    program: Program,
    graph: ProgramGraph,
    stateful_dims: Mapping[str, tuple[Any, ...]],
    nondeterministic_dims: Mapping[str, tuple[Any, ...]],
    *,
    observed: frozenset[str] = frozenset(),
) -> tuple[dict[str, tuple[Any, ...]], dict[str, str]]:
    """Return the stateful dims that stay, and each elided tag with its method.

    *observed* names the tags read from outside the program.  The
    subroutine-local check leaves them alone.
    """
    if not stateful_dims:
        return {}, {}

    analyzer = _SliceElision(
        program, graph, stateful_dims, nondeterministic_dims, observed=observed
    )
    candidates = sorted(name for name, domain in stateful_dims.items() if PENDING not in domain)
    elidable = {name for name in candidates if analyzer.candidate_elidable(name)[0]}
    reduced = {name: domain for name, domain in stateful_dims.items() if name not in elidable}
    elided = {name: "slice" for name in stateful_dims if name in elidable}
    return reduced, elided
