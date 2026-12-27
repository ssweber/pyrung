"""Shared internal execution walker for ladder traversal."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any, Literal, TypeAlias, cast

from pyrung.core.context import (
    ConditionView,
    OccurrenceDomain,
    ReadOccurrenceOrigin,
    RungId,
)
from pyrung.core.instruction import (
    CallInstruction,
    ForLoopInstruction,
    Instruction,
    LoopBreakSignal,
    LoopContinueSignal,
    SubroutineReturnSignal,
)
from pyrung.core.instruction.base import (
    _EXECUTOR_BRANCH,
    _EXECUTOR_CALL,
    _EXECUTOR_FOR_LOOP,
)
from pyrung.core.rung import Rung

if TYPE_CHECKING:
    from pyrung.core.context import ScanContext
    from pyrung.core.program import Program


# ``loop_body`` is a ``with rung(...)`` inside a forloop body, or a branch inside one.
# It runs once per iteration, with a fresh condition view each time and local contacts
# only.
ExecutionKind = Literal["rung", "branch", "subroutine", "synthetic", "loop_body"]


@dataclass(frozen=True)
class WriteOccurrence:
    """One immediate observed context write in scan execution order."""

    ordinal: int
    domain: OccurrenceDomain
    name: str
    before: object
    after: object


@dataclass(frozen=True)
class ReadOccurrence:
    """One read and the exact definition observed in scan execution order.

    ``source`` is the actual :class:`WriteOccurrence` object when the read saw
    a pending same-scan definition. Otherwise it records why no dynamic write
    owns the value: scan ``entry``, a dynamic ``resolved`` value, ``default``,
    or an unjournaled ``pending`` definition.
    """

    ordinal: int
    domain: OccurrenceDomain
    name: str
    value: object
    source: WriteOccurrence | ReadOccurrenceOrigin


def _direct_occurrences(
    body: tuple[ExecutionBodyItem, ...],
    occurrence_type: type[ReadOccurrence] | type[WriteOccurrence],
) -> tuple[Any, ...]:
    return tuple(item for item in body if isinstance(item, occurrence_type))


def _recursive_occurrences(
    body: tuple[ExecutionBodyItem, ...],
    occurrence_type: type[ReadOccurrence] | type[WriteOccurrence],
) -> tuple[Any, ...]:
    result: list[ReadOccurrence | WriteOccurrence] = []

    def _walk(items: tuple[ExecutionBodyItem, ...]) -> None:
        for item in items:
            if isinstance(item, occurrence_type):
                result.append(item)
            elif isinstance(item, (InstructionRun, LoopIterationRun, RungRun)):
                _walk(item.body)

    _walk(body)
    return tuple(result)


@dataclass(frozen=True)
class InstructionRun:
    """One instruction execution and its recursively ordered body."""

    instruction: Instruction
    body: tuple[ExecutionBodyItem, ...]

    @property
    def direct_read_occurrences(self) -> tuple[ReadOccurrence, ...]:
        return _direct_occurrences(self.body, ReadOccurrence)

    @property
    def direct_write_occurrences(self) -> tuple[WriteOccurrence, ...]:
        return _direct_occurrences(self.body, WriteOccurrence)

    @property
    def write_occurrences(self) -> tuple[WriteOccurrence, ...]:
        return _recursive_occurrences(self.body, WriteOccurrence)


@dataclass(frozen=True)
class LoopIterationRun:
    """One enabled loop iteration, including its index write and children."""

    body: tuple[ExecutionBodyItem, ...]

    @property
    def direct_write_occurrences(self) -> tuple[WriteOccurrence, ...]:
        return _direct_occurrences(self.body, WriteOccurrence)


@dataclass(frozen=True)
class RungRun:
    """One rung execution with its authoritative recursive body journal."""

    rung_id: RungId
    rung: Rung
    kind: ExecutionKind
    depth: int
    view: ConditionView
    enabled: bool
    body: tuple[ExecutionBodyItem, ...]
    #: The rows a branch (or For-body rung) hangs from, outermost first:
    #: ``(start, view)``, where ``rung._conditions[start:]`` up to the next
    #: row's start were read on that row, with that row's view.  *view* is the
    #: run's own row, for its local contacts.  Empty for a rung's trunk.
    inherited_views: tuple[tuple[int, ConditionView], ...] = field(
        default=(), compare=False, repr=False
    )

    def condition_view(self, condition: object) -> ConditionView:
        """Return the view of the row that read *condition*, a leaf of :meth:`sp_tree`.

        A branch's conditions start with the contacts it inherits.  Those were
        read on their own rows as the solve started them (the trunk power is
        held from the split).  They were not read on the branch row, which comes
        after any writes above it.  Re-reading them on *view* misexplains the branch.
        """
        if not self.inherited_views:
            return self.view
        return self._row_conditions[1].get(id(condition), self.view)

    def sp_tree(self) -> Any:
        """Return the rung's SP tree, with one leaf object per position.

        ``rung.sp_tree()`` shares a condition object wherever the program used
        it twice (``shared = Or(A, Z)`` on the trunk and again on a branch).  So
        an object cannot name the row that read it.  Here every inherited
        position that shares an object with another row gets a structural copy
        of its own, so :meth:`condition_view` routes each leaf to its row.
        The tree is built once per run.
        """
        return self._sp_tree

    @cached_property
    def _sp_tree(self) -> Any:
        if not self.inherited_views:
            return self.rung.sp_tree()
        from pyrung.core.analysis.sp_tree import conditions_to_sp

        return conditions_to_sp(list(self._row_conditions[0]))

    @cached_property
    def _row_conditions(self) -> tuple[tuple[Any, ...], dict[int, ConditionView]]:
        conditions = list(self.rung._conditions)
        local_start = self.rung._branch_condition_start
        starts = [start for start, _view in self.inherited_views] + [local_start]
        rows = [
            (starts[index], starts[index + 1], view)
            for index, (_start, view) in enumerate(self.inherited_views)
        ]
        rows.append((local_start, len(conditions), self.view))
        row_of: dict[int, int] = {}
        shared: set[int] = set()
        for row, (start, end, _view) in enumerate(rows):
            for condition in conditions[start:end]:
                for leaf in _condition_nodes(condition):
                    if row_of.setdefault(id(leaf), row) != row:
                        shared.add(id(leaf))
        routed: dict[int, ConditionView] = {}
        for start, end, view in rows:
            for position in range(start, end):
                condition = conditions[position]
                if view is not self.view and any(
                    id(leaf) in shared for leaf in _condition_nodes(condition)
                ):
                    condition = conditions[position] = _distinct_condition(condition)
                for leaf in _condition_nodes(condition):
                    routed.setdefault(id(leaf), view)
        return tuple(conditions), routed

    @property
    def direct_read_occurrences(self) -> tuple[ReadOccurrence, ...]:
        """Reads owned by this rung, excluding nested branch/call rungs."""
        return _rung_direct_occurrences(self.body, ReadOccurrence)

    @property
    def direct_write_occurrences(self) -> tuple[WriteOccurrence, ...]:
        """Writes owned by this rung, excluding nested branch/call rungs."""
        return _rung_direct_occurrences(self.body, WriteOccurrence)

    @property
    def write_occurrences(self) -> tuple[WriteOccurrence, ...]:
        """All writes in this rung subtree, in scan order."""
        return _recursive_occurrences(self.body, WriteOccurrence)

    @property
    def writes(self) -> tuple[tuple[str, object], ...]:
        """Compatibility final-per-tag summary including descendants."""
        return _summarize_tag_writes(self.write_occurrences)


ExecutionBodyItem: TypeAlias = (
    ReadOccurrence | WriteOccurrence | InstructionRun | LoopIterationRun | RungRun
)


def _rung_direct_occurrences(
    body: tuple[ExecutionBodyItem, ...],
    occurrence_type: type[ReadOccurrence] | type[WriteOccurrence],
) -> tuple[Any, ...]:
    """Walk structural instruction/loop nodes but stop at nested rungs."""
    result: list[ReadOccurrence | WriteOccurrence] = []

    def _walk(items: tuple[ExecutionBodyItem, ...]) -> None:
        for item in items:
            if isinstance(item, occurrence_type):
                result.append(item)
            elif isinstance(item, RungRun):
                continue
            elif isinstance(item, (InstructionRun, LoopIterationRun)):
                _walk(item.body)

    _walk(body)
    return tuple(result)


def _summarize_tag_writes(
    occurrences: tuple[WriteOccurrence, ...],
) -> tuple[tuple[str, object], ...]:
    summary: dict[str, object] = {}
    for occurrence in occurrences:
        if occurrence.domain == "tag":
            summary[occurrence.name] = occurrence.after
    return tuple(summary.items())


def _condition_nodes(condition: object) -> list[object]:
    """Return *condition* and every nested ``all_of``/``any_of`` member.

    The SP-tree leaves are the members.
    """
    from pyrung.core.condition import AllCondition, AnyCondition

    nodes = [condition]
    if isinstance(condition, (AllCondition, AnyCondition)):
        for member in condition.conditions:
            nodes.extend(_condition_nodes(member))
    return nodes


def _distinct_condition(condition: Any) -> Any:
    """Return a structural copy of *condition* in which every node is a new object.

    Leaves are shallow copies: they read the same tags (and an edge contact
    the same memory key) as the original.
    """
    import copy

    from pyrung.core.condition import AllCondition, AnyCondition

    if isinstance(condition, (AllCondition, AnyCondition)):
        clone = copy.copy(condition)
        clone.conditions = type(condition.conditions)(
            _distinct_condition(member) for member in condition.conditions
        )
        return clone
    return copy.copy(condition)


@dataclass
class _RungRunBuilder:
    slot: int
    rung_id: RungId
    rung: Rung
    kind: ExecutionKind
    depth: int
    body: list[object | None]
    parent_body: list[object | None]
    parent_slot: int
    view: ConditionView | None = None
    inherited_views: tuple[tuple[int, ConditionView], ...] = ()


@dataclass
class _InstructionRunBuilder:
    instruction: Instruction
    body: list[object | None]
    parent_body: list[object | None]
    parent_slot: int


@dataclass
class _LoopIterationRunBuilder:
    instruction: ForLoopInstruction
    body: list[object | None]
    parent_body: list[object | None]
    parent_slot: int


class ConditionViewCapture:
    """Selected-replay observer for a faithful recursive execution journal.

    Used by an on-demand replay (``PLC._replay_capture_at``) to reconstruct the exact
    interpreted execution selected by a historical query. ``body`` is authoritative: reads,
    writes, instructions, branch/call rungs, and loop iterations retain their recursive
    execution order. Event ordinals are global within this captured scan.

    ``runs`` is a flat entry-order view over the recursive rung nodes. No ordered
    structures are allocated on ordinary scans; context callbacks are installed
    only while this observer drives the selected interpreted replay.
    """

    __slots__ = (
        "_body",
        "_body_stack",
        "_runs",
        "_active_runs",
        "_active_instructions",
        "_active_iterations",
        "_ordinal",
        "_causal_projection",
        "entry_tags",
        "exit_tags",
    )

    def __init__(
        self,
    ) -> None:
        self._body: list[object | None] = []
        self._body_stack: list[list[object | None]] = []
        self._runs: list[RungRun | None] = []
        self._active_runs: list[_RungRunBuilder] = []
        self._active_instructions: list[_InstructionRunBuilder] = []
        self._active_iterations: list[_LoopIterationRunBuilder] = []
        self._ordinal = 0
        # Lazily populated by the historical causal reader.  The projection is
        # another immutable view of this exact selected-scan journal, so it has
        # the same epoch/scan lifetime as the capture itself.
        self._causal_projection: Any = None
        self.entry_tags: Mapping[str, Any] | None = None
        self.exit_tags: Mapping[str, Any] | None = None

    @property
    def body(self) -> tuple[ExecutionBodyItem, ...]:
        """Root scan journal, including events outside rung scopes."""
        return _freeze_body(self._body)

    @property
    def runs(self) -> tuple[RungRun, ...]:
        """Rung occurrences in scan-entry order."""
        return tuple(run for run in self._runs if run is not None)

    def attach(self, ctx: ScanContext) -> None:
        """Attach this selected-scan journal before any observable scan phase."""
        if self.entry_tags is None:
            self.entry_tags = ctx._state.tags
        ctx._read_sink = self._record_read
        ctx._write_sink = self._record_write
        if ctx._tag_write_sources is None:
            ctx._tag_write_sources = {}
        if ctx._memory_write_sources is None:
            ctx._memory_write_sources = {}

    def _install_sinks(self, ctx: ScanContext) -> None:
        self.attach(ctx)

    def _event_body(self) -> list[object | None]:
        return self._body_stack[-1] if self._body_stack else self._body

    def _record_read(
        self,
        domain: OccurrenceDomain,
        name: str,
        value: object,
        origin: ReadOccurrenceOrigin,
        source: object | None,
    ) -> None:
        if source is not None and not isinstance(source, WriteOccurrence):
            raise RuntimeError("observed read received an unknown definition token")
        occurrence = ReadOccurrence(
            self._ordinal,
            domain,
            name,
            value,
            source if source is not None else origin,
        )
        self._ordinal += 1
        self._event_body().append(occurrence)

    def _record_write(
        self,
        domain: OccurrenceDomain,
        name: str,
        before: object,
        after: object,
    ) -> WriteOccurrence:
        occurrence = WriteOccurrence(self._ordinal, domain, name, before, after)
        self._event_body().append(occurrence)
        self._ordinal += 1
        return occurrence

    def begin_rung(
        self,
        ctx: ScanContext,
        rung_index: int,
        rung: Rung,
        kind: ExecutionKind,
        depth: int,
    ) -> None:
        self._install_sinks(ctx)
        rung_id = ctx._current_node_id or RungId(None, rung_index)
        flat_slot = len(self._runs)
        self._runs.append(None)
        parent_body = self._event_body()
        parent_slot = len(parent_body)
        parent_body.append(None)
        body: list[object | None] = []
        inherited_views: tuple[tuple[int, ConditionView], ...] = ()
        if (kind == "branch" or kind == "loop_body") and self._active_runs:
            # The rows this one hangs from: its inherited contacts were read there.
            parent = self._active_runs[-1]
            if parent.view is not None:
                inherited_views = (
                    *parent.inherited_views,
                    (parent.rung._branch_condition_start, parent.view),
                )
        self._active_runs.append(
            _RungRunBuilder(
                slot=flat_slot,
                rung_id=rung_id,
                rung=rung,
                kind=kind,
                depth=depth,
                body=body,
                parent_body=parent_body,
                parent_slot=parent_slot,
                inherited_views=inherited_views,
            )
        )
        self._body_stack.append(body)

    def end_rung(self, rung: Rung, enabled: bool) -> None:
        body = self._body_stack.pop()
        active = self._active_runs.pop()
        if active.rung is not rung or body is not active.body:
            raise RuntimeError("observed rung scopes closed out of order")
        if active.view is None:
            raise RuntimeError("observed rung finished without a condition view")
        active.view._read_sink = None
        run = RungRun(
            rung_id=active.rung_id,
            rung=active.rung,
            kind=active.kind,
            depth=active.depth,
            view=active.view,
            enabled=enabled,
            body=_freeze_body(active.body),
            inherited_views=active.inherited_views,
        )
        self._runs[active.slot] = run
        active.parent_body[active.parent_slot] = run

    def begin_condition(self, view: ConditionView) -> None:
        self._active_runs[-1].view = view
        view._read_sink = self._record_read

    def begin_instruction(self, ctx: ScanContext, instruction: Instruction) -> None:
        parent_body = self._event_body()
        parent_slot = len(parent_body)
        parent_body.append(None)
        body: list[object | None] = []
        self._active_instructions.append(
            _InstructionRunBuilder(
                instruction=instruction,
                body=body,
                parent_body=parent_body,
                parent_slot=parent_slot,
            )
        )
        self._body_stack.append(body)
        self._install_sinks(ctx)

    def end_instruction(self, ctx: ScanContext, instruction: Instruction) -> None:
        body = self._body_stack.pop()
        active = self._active_instructions.pop()
        if active.instruction is not instruction or body is not active.body:
            raise RuntimeError("observed instruction scopes closed out of order")
        run = InstructionRun(instruction=instruction, body=_freeze_body(active.body))
        active.parent_body[active.parent_slot] = run
        self._install_sinks(ctx)

    def begin_loop_iteration(self, ctx: ScanContext, instruction: ForLoopInstruction) -> None:
        parent_body = self._event_body()
        parent_slot = len(parent_body)
        parent_body.append(None)
        body: list[object | None] = []
        self._active_iterations.append(
            _LoopIterationRunBuilder(
                instruction=instruction,
                body=body,
                parent_body=parent_body,
                parent_slot=parent_slot,
            )
        )
        self._body_stack.append(body)
        self._install_sinks(ctx)

    def end_loop_iteration(self, ctx: ScanContext, instruction: ForLoopInstruction) -> None:
        body = self._body_stack.pop()
        active = self._active_iterations.pop()
        if active.instruction is not instruction or body is not active.body:
            raise RuntimeError("observed loop scopes closed out of order")
        run = LoopIterationRun(body=_freeze_body(active.body))
        active.parent_body[active.parent_slot] = run
        self._install_sinks(ctx)


def _freeze_body(body: list[object | None]) -> tuple[ExecutionBodyItem, ...]:
    if any(item is None for item in body):
        raise RuntimeError("observed execution body contains an unclosed scope")
    return cast(tuple[ExecutionBodyItem, ...], tuple(body))


def execute_program(
    program: Program,
    ctx: ScanContext,
    *,
    observer: ConditionViewCapture | None = None,
) -> None:
    """Execute top-level program rungs with shared traversal semantics.

    An ``end_early()`` that fires ends the loop. The rungs after it keep their state.
    """
    try:
        for rung_index, rung in enumerate(program.rungs):
            journal = ctx._begin_capture()
            try:
                if observer is None:
                    _execute_rung_natural(ctx, rung)
                else:
                    _execute_rung(
                        ctx,
                        rung_index,
                        rung,
                        observer=observer,
                        kind="rung",
                        depth=0,
                        parent_enabled=True,
                    )
            finally:
                ctx._finish_rung_capture(rung_index, journal)
    except SubroutineReturnSignal:
        pass


def execute_observed_rung(
    ctx: ScanContext,
    rung_index: int,
    rung: Rung,
    *,
    observer: ConditionViewCapture,
) -> None:
    """Execute one synthetic node through the observer-aware rung path.

    Synthesis brackets are runtime overlays rather than members of
    ``program.rungs``.  Historical at-fire replay still needs their exact
    condition view and instruction-read footprint, so the runner supplies the
    overlay rung directly.
    """
    _execute_rung(
        ctx,
        rung_index,
        rung,
        observer=observer,
        kind="synthetic",
        depth=0,
        parent_enabled=True,
    )


def evaluate_main_rung(rung: Rung, ctx: ScanContext) -> bool:
    """Evaluate one main-program rung, and return True if an ``end_early()`` in it fired.

    A loop over main rungs that does not go through :func:`execute_program` calls this,
    and stops when it returns True.
    """
    try:
        rung.evaluate(ctx)
    except SubroutineReturnSignal:
        return True
    return False


def _execute_rung_natural(
    ctx: ScanContext,
    rung: Rung,
    *,
    parent_enabled: bool = True,
    row: bool = False,
) -> None:
    """Run *rung*'s instructions in list order, each solving its own path.

    The rung's trunk -- or, for a *row* (a branch or a For-body rung), its own
    contacts -- reads live as the solve reaches it, so it sees the writes of
    every row above it.
    """
    if row:
        condition_view = rung._new_row_view(ctx, live=True)
        enabled = parent_enabled and rung._evaluate_local_conditions(condition_view)
    else:
        condition_view = rung._new_row_view(ctx, live=True)
        enabled = rung._evaluate_conditions(condition_view)

    for item_kind, item in rung._execution_plan:
        if item_kind == _EXECUTOR_BRANCH:
            _execute_rung_natural(
                ctx,
                item,  # ty: ignore[invalid-argument-type]
                parent_enabled=enabled,
                row=True,
            )
        else:
            _execute_instruction_natural(
                ctx,
                item,  # ty: ignore[invalid-argument-type]
                enabled,
                item_kind=item_kind,
            )


def _execute_instruction_natural(
    ctx: ScanContext,
    instruction: Instruction,
    enabled: bool,
    *,
    item_kind: int,
) -> None:
    if item_kind == _EXECUTOR_CALL:
        _execute_call_natural(
            ctx,
            instruction,  # ty: ignore[invalid-argument-type]
            enabled,
        )
        return
    if item_kind == _EXECUTOR_FOR_LOOP:
        _execute_for_loop_natural(
            ctx,
            instruction,  # ty: ignore[invalid-argument-type]
            enabled,
        )
        return
    instruction.execute(ctx, enabled)


def _execute_call_natural(
    ctx: ScanContext,
    instruction: CallInstruction,
    enabled: bool,
) -> None:
    if not enabled:
        return

    subroutine_plan = _resolve_subroutine_plan(instruction)

    try:
        for rung_id, sub_rung in subroutine_plan:
            journal, previous_node_id = ctx._begin_node_capture(rung_id)
            try:
                _execute_rung_natural(ctx, sub_rung)
            finally:
                ctx._finish_node_capture(rung_id, journal, previous_node_id)
    except SubroutineReturnSignal:
        pass


def _execute_for_loop_natural(
    ctx: ScanContext,
    instruction: ForLoopInstruction,
    enabled: bool,
) -> None:
    if not enabled:
        # A false For rung skips its body (CLICK): only the For's one-shot re-arms.
        instruction._reset_oneshot_state(ctx)
        return

    if not instruction._should_execute(ctx):
        return

    iterations = instruction.iterations(ctx)
    for i in range(iterations):
        ctx.set_tag(instruction.idx_tag.name, i)
        try:
            for child in instruction.body:
                if isinstance(child, Instruction):
                    # A bare body box is a row of its own: it reads its pins
                    # as it starts (instruction_condition_view).
                    _execute_instruction_natural(
                        ctx,
                        child,
                        True,
                        item_kind=child._executor_kind,
                    )
                else:
                    # A body rung is solved as a rung of its own each pass.
                    _execute_rung_natural(ctx, child, row=True)
        except LoopContinueSignal:
            continue
        except LoopBreakSignal:
            break


def _resolve_subroutine_plan(
    instruction: CallInstruction,
) -> tuple[tuple[RungId, Rung], ...]:
    """Bind immutable subroutine traversal metadata once per call site."""
    plan = instruction._executor_subroutine_plan
    if plan is not None:
        return plan
    program = instruction._program
    rungs = program.subroutines.get(instruction.subroutine_name)
    if rungs is None:
        raise KeyError(f"Subroutine '{instruction.subroutine_name}' not defined")
    plan = tuple(
        (RungId(instruction.subroutine_name, sub_idx), sub_rung)
        for sub_idx, sub_rung in enumerate(rungs)
    )
    instruction._executor_subroutine_plan = plan
    return plan


def _execute_rung(
    ctx: ScanContext,
    rung_index: int,
    rung: Rung,
    *,
    observer: ConditionViewCapture,
    kind: ExecutionKind,
    depth: int,
    parent_enabled: bool,
) -> None:
    observer.begin_rung(ctx, rung_index, rung, kind, depth)
    # Each row gets its own view as the solve reaches it, after the rows above it have
    # written.  The view is frozen so an observer can re-read the row after the scan.
    condition_view = rung._new_row_view(ctx)
    observer.begin_condition(condition_view)

    if kind == "branch" or kind == "loop_body":
        enabled = parent_enabled and rung._evaluate_local_conditions(condition_view)
    else:
        enabled = rung._evaluate_conditions(condition_view)

    try:
        _execute_rung_body(
            ctx,
            rung_index,
            rung,
            enabled,
            observer=observer,
            depth=depth,
            branch_kind="loop_body" if kind == "loop_body" else "branch",
        )
    finally:
        observer.end_rung(rung, enabled)


def _execute_rung_body(
    ctx: ScanContext,
    rung_index: int,
    rung: Rung,
    enabled: bool,
    *,
    observer: ConditionViewCapture,
    depth: int,
    branch_kind: ExecutionKind,
) -> None:
    # A branch of a forloop body rung runs as a ``loop_body`` row.  Causal analysis then
    # gives it the address of the rung that holds the loop, as it does its body rung.
    for item_kind, item in rung._execution_plan:
        if item_kind == _EXECUTOR_BRANCH:
            _execute_rung(
                ctx,
                rung_index,
                item,  # ty: ignore[invalid-argument-type]
                observer=observer,
                kind=branch_kind,
                depth=depth + 1,
                parent_enabled=enabled,
            )
        else:
            _execute_instruction(
                ctx,
                rung_index,
                item,  # ty: ignore[invalid-argument-type]
                enabled,
                observer=observer,
                depth=depth,
                item_kind=item_kind,
            )


def _execute_instruction(
    ctx: ScanContext,
    rung_index: int,
    instruction: Instruction,
    enabled: bool,
    *,
    observer: ConditionViewCapture,
    depth: int,
    item_kind: int,
) -> None:
    observer.begin_instruction(ctx, instruction)
    try:
        if item_kind == _EXECUTOR_CALL:
            _execute_call_instruction(
                ctx,
                rung_index,
                instruction,  # ty: ignore[invalid-argument-type]
                enabled,
                observer=observer,
                depth=depth,
            )
            return

        if item_kind == _EXECUTOR_FOR_LOOP:
            _execute_for_loop_instruction(
                ctx,
                rung_index,
                instruction,  # ty: ignore[invalid-argument-type]
                enabled,
                observer=observer,
                depth=depth,
            )
            return

        instruction.execute(ctx, enabled)
    finally:
        observer.end_instruction(ctx, instruction)


def _execute_call_instruction(
    ctx: ScanContext,
    rung_index: int,
    instruction: CallInstruction,
    enabled: bool,
    *,
    observer: ConditionViewCapture,
    depth: int,
) -> None:
    if not enabled:
        return

    subroutine_plan = _resolve_subroutine_plan(instruction)

    try:
        for rung_id, sub_rung in subroutine_plan:
            # Capture each subroutine rung's own write slice under its
            # ``RungId`` so the node-level firing log can see subroutine
            # rungs (the enclosing main-rung ``capturing_rung`` scope still
            # rolls up the whole subtree for the unchanged main-rung log).
            # ``capturing_node`` also publishes ``ctx._current_node_id`` so
            # observers (e.g. ConditionViewCapture) key subroutine rungs by
            # the same ``RungId(sub, sub_idx)`` as the firing timeline.
            journal, previous_node_id = ctx._begin_node_capture(rung_id)
            try:
                _execute_rung(
                    ctx,
                    rung_index,
                    sub_rung,
                    observer=observer,
                    kind="subroutine",
                    depth=depth + 1,
                    parent_enabled=True,
                )
            finally:
                ctx._finish_node_capture(rung_id, journal, previous_node_id)
    except SubroutineReturnSignal:
        pass


def _execute_for_loop_instruction(
    ctx: ScanContext,
    rung_index: int,
    instruction: ForLoopInstruction,
    enabled: bool,
    *,
    observer: ConditionViewCapture,
    depth: int,
) -> None:
    def _run_body_rung(body_rung: Rung) -> None:
        _execute_rung(
            ctx,
            rung_index,
            body_rung,
            observer=observer,
            kind="loop_body",
            depth=depth + 1,
            parent_enabled=True,
        )

    if not enabled:
        # A false For rung skips its body (CLICK): only the For's one-shot re-arms.
        instruction._reset_oneshot_state(ctx)
        return

    if not instruction._should_execute(ctx):
        return

    iterations = instruction.iterations(ctx)

    for i in range(iterations):
        observer.begin_loop_iteration(ctx, instruction)
        try:
            ctx.set_tag(instruction.idx_tag.name, i)
            for child in instruction.body:
                if isinstance(child, Instruction):
                    _execute_instruction(
                        ctx,
                        rung_index,
                        child,
                        True,
                        observer=observer,
                        depth=depth + 1,
                        item_kind=child._executor_kind,
                    )
                else:
                    _run_body_rung(child)
        except LoopContinueSignal:
            continue
        except LoopBreakSignal:
            break
        finally:
            observer.end_loop_iteration(ctx, instruction)
