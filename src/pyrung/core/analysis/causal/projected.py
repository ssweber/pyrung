from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, replace
from functools import cache
from itertools import islice, pairwise, product
from math import ceil, floor, inf, isfinite
from typing import TYPE_CHECKING, Any, cast

from pyrsistent import pmap

from pyrung.core.analysis.pdg import resolve_rung
from pyrung.core.analysis.reverse_semantics import normalize_reverse_result
from pyrung.core.analysis.sp_tree import (
    SPLeaf,
    SPNode,
    SPParallel,
    SPSeries,
    attribute,
    conditions_to_sp,
    evaluate_sp,
)
from pyrung.core.analysis.sp_values import (
    _chase_inequality_source,
    _expr_tag_names,
    _extract_inequality_prereqs,
    _SnapshotView,
    projected_writer_overlay,
)
from pyrung.core.analysis.write_sites import instruction_writes_tag
from pyrung.core.condition import FallingEdgeCondition, RisingEdgeCondition
from pyrung.core.context import ScanContext
from pyrung.core.crossing import CrossingContext, Eq, eq_target
from pyrung.core.executor import (
    ConditionViewCapture,
    execute_program,
)
from pyrung.core.instruction import Instruction
from pyrung.core.instruction.base import (
    LoopBreakSignal,
    LoopContinueSignal,
    SubroutineReturnSignal,
)
from pyrung.core.instruction.control import (
    CallInstruction,
    ForLoopInstruction,
    ReturnInstruction,
)
from pyrung.core.instruction.operands import TagArg
from pyrung.core.site_memory import edge_memory_seeding
from pyrung.core.state import nan_bits, value_changed
from pyrung.core.system_points import system

from ._scan_record import _EARLY_ENDS
from .history import _find_last_transition_scan
from .models import (
    BlockerReason,
    BlockingCondition,
    BlockingMove,
    BlockingRelation,
    CausalChain,
    ChainStep,
    EnablingCondition,
    Transition,
)
from .support import (
    _collect_sp_leaves,
    _condition_tag_name,
    _CounterfactualView,
    _HistoricalView,
)
from .why import _pins

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph, RungNode
    from pyrung.core.condition import Condition
    from pyrung.core.executor import RungRun
    from pyrung.core.history import History
    from pyrung.core.program import Program
    from pyrung.core.rung import Rung
    from pyrung.core.rung_firings import RungFiringTimelines
    from pyrung.core.state import SystemState
    from pyrung.core.tag import Tag


def _get_tag_name(tag: Tag | str) -> str:
    return tag if isinstance(tag, str) else tag.name


@dataclass(frozen=True)
class SimulatedScan:
    """Result of a hypothetical single-scan simulation."""

    state_after: SystemState
    rung_writes: Any  # PMap[int, PMap[str, Any]]


_UNSUPPORTED_NUMERIC_INVERSION = object()

_COMPARE_OPERATORS = {
    "CompareEq": "==",
    "CompareNe": "!=",
    "CompareLt": "<",
    "CompareLe": "<=",
    "CompareGt": ">",
    "CompareGe": ">=",
}

_COMPARE_FORMS = {
    "CompareEq": "eq",
    "CompareNe": "ne",
    "CompareLt": "lt",
    "CompareLe": "le",
    "CompareGt": "gt",
    "CompareGe": "ge",
}


def _operand_value(condition: Condition, state: SystemState) -> Any:
    """Return the value that a contact compares its tag with."""
    from pyrung.core.condition import _resolve_value

    value = getattr(condition, "value", _UNSUPPORTED_NUMERIC_INVERSION)
    if value is _UNSUPPORTED_NUMERIC_INVERSION:
        return value
    try:
        return _resolve_value(value, cast(Any, _HistoricalView(state)))
    except Exception:
        return _UNSUPPORTED_NUMERIC_INVERSION


def _condition_needed_value(condition: Condition, state: SystemState, current_value: Any) -> Any:
    """Concrete value that would make a false leaf condition true.

    Bool contacts invert the current value as before.  Numeric comparisons
    carry a resolved threshold from the current state snapshot, so
    ``Mode == 1`` yields ``1`` instead of ``False`` and ``Level >= Limit``
    yields the current ``Limit`` value instead of ``True``.
    """
    from pyrung.core.condition import (
        CompareEq,
        CompareGe,
        CompareGt,
        CompareLe,
        CompareLt,
        CompareNe,
        IntTruthyCondition,
    )

    def first_different(value: Any) -> Any:
        if isinstance(value, bool):
            return not value
        if isinstance(value, int) and not isinstance(value, bool):
            return value + 1
        if isinstance(value, float):
            return value + 1.0
        return _UNSUPPORTED_NUMERIC_INVERSION

    def satisfying_value(form: str, threshold: Any) -> Any:
        if isinstance(threshold, bool):
            return _UNSUPPORTED_NUMERIC_INVERSION
        if isinstance(threshold, int):
            if form == "gt":
                return threshold + 1
            if form == "ge":
                return threshold
            if form == "lt":
                return threshold - 1
            if form == "le":
                return threshold
        if isinstance(threshold, float):
            if form == "gt":
                return threshold + 1.0
            if form == "ge":
                return threshold
            if form == "lt":
                return threshold - 1.0
            if form == "le":
                return threshold
        return _UNSUPPORTED_NUMERIC_INVERSION

    if isinstance(condition, IntTruthyCondition):
        return 1

    if isinstance(condition, CompareEq):
        value = _operand_value(condition, state)
        if value is not _UNSUPPORTED_NUMERIC_INVERSION:
            return value

    if isinstance(condition, CompareNe):
        value = _operand_value(condition, state)
        if value is not _UNSUPPORTED_NUMERIC_INVERSION:
            different = first_different(value)
            if different is not _UNSUPPORTED_NUMERIC_INVERSION:
                return different

    forms = (
        (CompareGt, "gt"),
        (CompareGe, "ge"),
        (CompareLt, "lt"),
        (CompareLe, "le"),
    )
    for cls, form in forms:
        if isinstance(condition, cls):
            value = _operand_value(condition, state)
            if value is not _UNSUPPORTED_NUMERIC_INVERSION:
                needed = satisfying_value(form, value)
                if needed is not _UNSUPPORTED_NUMERIC_INVERSION:
                    return needed

    return not current_value if current_value is not None else True


def _condition_relation(
    condition: Condition,
    state: SystemState,
    *,
    nd_domains: dict[str, tuple[Any, ...]] | None,
    pdg: ProgramGraph,
    program: Program | None,
    func_deps: dict[str, tuple[str, int, Any]] | None,
) -> BlockingRelation | None:
    """Describe a false compare leaf as a relation plus candidate moves."""
    from pyrung.core.condition import _resolve_value
    from pyrung.core.expression import Expression
    from pyrung.core.tag import Tag

    cls_name = type(condition).__name__
    op = _COMPARE_OPERATORS.get(cls_name)
    form = _COMPARE_FORMS.get(cls_name)
    lhs = getattr(condition, "tag", None)
    rhs = getattr(condition, "value", None)
    lhs_tag = getattr(lhs, "name", None)
    if op is None or form is None or lhs_tag is None:
        return None

    try:
        rhs_value = _resolve_value(rhs, cast(Any, _HistoricalView(state)))
    except Exception:
        return None

    lhs_value = state.tags.get(lhs_tag)
    rhs_repr = _relation_rhs_repr(rhs)
    relation_tags = {lhs_tag}
    if isinstance(rhs, Tag):
        relation_tags.add(rhs.name)
    elif isinstance(rhs, Expression):
        names = _expr_tag_names(rhs)
        if names:
            relation_tags.update(names)

    moves: list[BlockingMove] = []
    seen_moves: set[tuple[str, Any]] = set()

    def add_move(tag: str, value: Any, source: str) -> None:
        # Two NaN objects hash apart even with the same bits, so a NaN's key is its bits.
        nan = isinstance(value, float) and value != value
        key = (tag, (_NAN_KEY, nan_bits(value)) if nan else value)
        if key in seen_moves or _values_equal(state.tags.get(tag), value):
            return
        seen_moves.add(key)
        moves.append(BlockingMove(tag=tag, value=value, source=source))

    if form in {"lt", "le", "gt", "ge"}:
        if nd_domains and program is not None:
            from pyrung.core.analysis.simplified import _condition_to_expr

            expr = _condition_to_expr(condition)
            for tag, value in _extract_inequality_prereqs(
                expr, dict(state.tags), nd_domains, pdg, program, func_deps
            ):
                add_move(tag, value, "condition")
        _add_rhs_only_moves(
            rhs,
            form,
            lhs_value,
            state,
            nd_domains,
            add_move,
        )
        if nd_domains:
            hit = _chase_inequality_source(lhs_tag, form, rhs_value, nd_domains, func_deps)
            if hit is not None:
                add_move(hit[0], hit[1], "functional_dep")

    return BlockingRelation(
        lhs_tag=lhs_tag,
        lhs_value=lhs_value,
        operator=op,
        rhs_repr=rhs_repr,
        rhs_value=rhs_value,
        candidate_moves=tuple(moves),
        tags=tuple(sorted(relation_tags)),
    )


def _relation_rhs_repr(rhs: Any) -> str:
    from pyrung.core.expression import Expression, format_expr
    from pyrung.core.tag import Tag

    if isinstance(rhs, Tag):
        return rhs.name
    if isinstance(rhs, Expression):
        return format_expr(rhs)
    return repr(rhs)


_NAN_KEY = object()


def _values_equal(left: Any, right: Any) -> bool:
    try:
        return not value_changed(left, right)
    except Exception:
        return False


def _compare_value(form: str, lhs: Any, rhs: Any) -> bool:
    try:
        if form == "lt":
            return lhs < rhs
        if form == "le":
            return lhs <= rhs
        if form == "gt":
            return lhs > rhs
        if form == "ge":
            return lhs >= rhs
    except TypeError:
        return False
    return False


def _add_rhs_only_moves(
    rhs: Any,
    form: str,
    lhs_value: Any,
    state: SystemState,
    nd_domains: dict[str, tuple[Any, ...]] | None,
    add_move: Any,
) -> None:
    """Add RHS-only moves that make the current LHS satisfy the relation."""
    if not nd_domains:
        return
    from pyrung.core.expression import Expression
    from pyrung.core.tag import Tag

    rhs_tags: tuple[str, ...]
    if isinstance(rhs, Tag):
        rhs_tags = (rhs.name,)
    elif isinstance(rhs, Expression):
        names = _expr_tag_names(rhs)
        if not names:
            return
        rhs_tags = tuple(sorted(names))
    else:
        return

    for tag in rhs_tags:
        domain = nd_domains.get(tag)
        if not domain:
            continue
        for candidate in domain:
            try:
                if isinstance(rhs, Tag):
                    rhs_value = candidate
                else:
                    rhs_value = rhs.evaluate(_SnapshotView(dict(state.tags), {tag: candidate}))
            except Exception:
                continue
            if _compare_value(form, lhs_value, rhs_value):
                add_move(tag, candidate, "rhs")
                break


def _simulate_scan(
    logic: list[Rung] | Program,
    state: SystemState,
) -> SimulatedScan:
    """Run one hypothetical scan and return per-rung tag writes.

    The caller is responsible for all state preparation:

    * Seeding edge memory (``_edge:e{N}``) for edge-sensitive triggers
      (:func:`~pyrung.core.site_memory.edge_memory_seeding`).
    * Setting ``_dt`` in memory if timer behaviour matters (default is
      whatever the state already carries; hypothetical scans typically
      inherit ``_dt=0.0``).
    * Applying tag overrides via ``state.with_tags(...)``.
    """
    from pyrung.core.program import Program as ProgramClass

    ctx = ScanContext(state)

    if isinstance(logic, ProgramClass):
        execute_program(logic, ctx, capture_rungs=True)
    else:
        from pyrung.core.executor import evaluate_main_rung

        for i, rung in enumerate(logic):
            with ctx.capturing_rung(i):
                ended = evaluate_main_rung(rung, ctx)
            if ended:
                break

    state_after = ctx.commit(dt=0.0)
    writes = pmap({rung: pmap(written) for rung, written in ctx._rung_firings.items()})
    return SimulatedScan(state_after=state_after, rung_writes=writes)


def _rung_produces_value(
    rung: Rung,
    rung_idx: int,
    tag_name: str,
    value: Any,
    state: SystemState,
    *,
    enabled: bool = True,
) -> bool:
    """Check if *rung* would write *value* to *tag_name* with power, or without it.

    Simulates execution with *enabled* against *state* and inspects the
    captured writes.
    """
    ctx = ScanContext(state)
    with ctx.capturing_rung(rung_idx):
        try:
            rung.execute(ctx, enabled=enabled)
        except (SubroutineReturnSignal, LoopBreakSignal, LoopContinueSignal):
            # return_early() in the rung: writes captured before the signal
            # are exactly the real in-scan semantics (the signal aborts the
            # rest of the subroutine, not this rung's earlier instructions).
            pass
    writes = ctx._rung_firings.get(rung_idx, {})
    if not value_changed(writes.get(tag_name), value):
        return True
    # Timer/counter done_bit is temporal: the single-scan simulation may
    # write False (accumulator below preset) but the rung WILL produce True
    # after enough enabled scans.  Accept the rung as a candidate so
    # projected_cause classifies its enabling conditions correctly.
    return enabled and value is True and tag_name in writes and _owns_done_bit(rung, tag_name)


def _owns_done_bit(rung: Rung, tag_name: str) -> bool:
    """Return whether the tag is the Done bit of a box in the rung."""
    return any(
        isinstance(done := getattr(i, "done_bit", None), TagArg) and done.tag.name == tag_name
        for i in rung._instructions
    )


# ---------------------------------------------------------------------------
# Projected backward walk
# ---------------------------------------------------------------------------


def _power_loss_steps(
    history: History,
    program: Program,
    state: SystemState,
    now: SystemState,
    effect: Transition,
    held: Collection[str],
    rows: tuple[_Row, ...] = (),
    pin: SPNode | None = None,
    sure: bool = False,
) -> list[ChainStep] | BlockingCondition | None:
    """Return the rungs that have to lose power for the tag to get its value.

    A scan on a copy says what each rung stores in the tag.  Each step names the contacts that
    give a rung power in that scan.  It does not say how those contacts can change.  A further
    ``cause()`` on one of them does.

    The first of *rows* has to store the value, and the others call its subroutine.  With *rows*,
    only two things can be in the way.  One is a rung after the first row.  The other is an early
    end, such as an ``end_early()``, that keeps the scan from the first row.  An empty list means
    that nothing is in the way.

    *pin* holds the contacts of the pin that makes the rung store the value.  The tags in *held*
    keep the values of *state*, and *now* is the state without any change.

    Return the first rung in the way that cannot lose power, or None if no rung stores the value.
    With *sure*, it also returns None if the scan does not get to the first of *rows*, or if a rung
    in the way has power only in this scan.
    """
    tag_name, value = effect.tag_name, effect.to_value
    # An off-delay timer turns off only after its time has passed.
    later = state.with_memory({"_dt": 1e6})
    forces: dict[str, Any] = {k: v for k, v in history._plc.forces.items() if k != tag_name}
    forces.update((name, state.tags.get(name)) for name in held)
    writer = rows[0].rung if rows else None
    for journal in ConditionViewCapture(), _PastEarlyEnds(rows):
        ctx = ScanContext(state.with_tags(forces), resolver=history._plc._system_runtime.resolve)
        ctx._pin_forces(forces)
        execute_program(program, ctx, observer=journal)
        runs = journal.runs
        reached = any(run.rung is writer for run in runs)
        if reached or not rows:
            break
    if rows and not reached:
        # The scan does not say what the rung would store.
        return None if pin or sure else []

    in_the_way: list[RungRun] = []

    def lose_power(run: RungRun | None = None) -> list[ChainStep] | BlockingCondition | None:
        """Return a step for each rung in the way.  *run* stores the value and keeps its power."""
        stays = {*held, tag_name, system.sys.always_on.name}
        # The rungs that lead to *run*, and *run* itself.
        above = [r for r in runs if run is not None and any(o is run for o in r.rung_occurrences)]
        trees = {id(r): pin if pin and r is run else r.sp_tree() for r in above}
        for each in above:
            # The box of a pin does not need the power of its rung.
            if each is run or each.rung_id != above[-1].rung_id or above[-1].kind == "loop_body":
                needed = _needed_contacts(trees[id(each)], each.condition_view)
                # The number of a call such as `Level > 5` can still change within its limits.
                stays |= needed if each is run else needed - _ranged(trees[id(each)])
        ending = [runs[at] for at in getattr(journal, "ending", ())]
        steps: list[ChainStep] = []
        for each in [*ending, *reversed(in_the_way)]:
            power, view_of, keeps = each.sp_tree(), each.condition_view, stays
            for r in above:
                if r.rung_id == each.rung_id and any(o is each for o in r.rung_occurrences):
                    # A branch or a rung in a loop has the contacts of the rung around it too,
                    # and those cannot help if *run* needs that rung.
                    keeps = stays | _contact_names(trees[id(r)])
            raw = _enablers(power, view_of, None, history, effect.scan_id) if power else ()
            contacts = _still(raw, now)
            stuck = power is None or evaluate_sp(
                power,
                lambda cond, view_of=view_of, keeps=keeps: (
                    _condition_tag_name(cond) in keeps and cond.evaluate(view_of(cond))
                ),
            )
            if power and each.enabled and not contacts:
                # Each contact that gives power has another value now.  If the present values give
                # the rung power too, show those.
                contacts = tuple(raw)
                if _has_power(power, now):
                    contacts = tuple(replace(e, value=now.tags.get(e.tag_name)) for e in raw)
                elif sure and not stuck:
                    return None
            if stuck:
                return BlockingCondition(
                    rung_index=each.rung_id.rung_index,
                    blocked_tag=tag_name,
                    needed_value=value,
                    reason=(
                        BlockerReason.ENDS_EARLY if each in ending else BlockerReason.OVERWRITTEN
                    ),
                    subroutine=each.rung_id.subroutine,
                )
            step = ChainStep(
                transition=effect,
                rung_index=each.rung_id.rung_index,
                triggers=(),
                enablers=contacts if each.enabled else (),
                kind="loses_power",
                subroutine=each.rung_id.subroutine,
            )
            if step not in steps:
                steps.append(step)
        return steps

    writes = sorted(
        (
            (write.ordinal, run, write.after)
            for run in runs
            for write in run.direct_write_occurrences
            if write.domain == "tag" and write.name == tag_name
        ),
        key=lambda each: each[0],
    )
    blocker: BlockingCondition | None = None
    for _ordinal, run, stored in reversed(writes):
        right = not value_changed(stored, value)
        settles = _rung_produces_value(run.rung, 0, tag_name, value, later, enabled=False)
        if run.rung is writer:
            counts = pin is None and value is True and _owns_done_bit(run.rung, tag_name)
            if pin is not None and settles and not right:
                in_the_way.append(run)
            elif not (right or (counts and run.kind != "loop_body")):
                return None
        if run.rung is writer or (right and not settles):
            # A reset, for example.  It helps if it can keep its power while the others lose it.
            answer = lose_power(run)
            if isinstance(answer, list):
                return answer
            blocker = blocker or answer
            continue
        if not run.enabled and not settles:
            return blocker  # This rung stores another value without power, as an out() does.
        if not right or (writer is None and not in_the_way):
            # A rung that stores the value now, as an out() behind a rise() does, is a step too.
            in_the_way.append(run)
        if settles:
            return lose_power()  # This rung overwrites what the rungs above it store.
    return blocker


class _PastEarlyEnds(ConditionViewCapture):
    """The journal of a trial scan that goes past the early ends above the first of *rows*."""

    def __init__(self, rows: tuple[_Row, ...]) -> None:
        super().__init__()
        self._rows = rows
        self._reached = False
        #: The places in ``runs`` of the rungs with those early ends.
        self.ending: list[int] = []

    def begin_instruction(
        self,
        ctx: ScanContext,
        rung_index: int,
        rung: Rung,
        instruction: Instruction,
        depth: int,
        enabled: bool,
        call_stack: tuple[str, ...],
    ) -> None:
        super().begin_instruction(ctx, rung_index, rung, instruction, depth, enabled, call_stack)
        self._reached = self._reached or rung is self._rows[0].rung
        at = self._active_runs[-1]
        here = [r.node.rung_index for r in self._rows if r.node.subroutine == at.rung_id.subroutine]
        # The end of a loop counts only for a rung in it.
        ends = _EARLY_ENDS if at.rung_id.rung_index in here else ReturnInstruction
        if here and enabled and not self._reached and isinstance(instruction, ends):
            self.idle_ends.append(instruction)
            self.ending.append(at.slot)


def _still(
    enablers: Iterable[EnablingCondition], now: SystemState
) -> tuple[EnablingCondition, ...]:
    """Return the enablers whose tag has the value now, and not only in the trial scan."""
    return tuple(
        e for e in enablers if not value_changed(now.tags.get(e.tag_name, e.value), e.value)
    )


def _contact_names(tree: SPNode | None) -> set[str | None]:
    leaves = _collect_sp_leaves(tree) if tree is not None else []
    return {_condition_tag_name(leaf.condition) for leaf in leaves}


def _ranged(tree: SPNode | None) -> set[str | None]:
    """Return the tags with a contact that has power at many values, such as ``Level > 5``."""
    leaves = _collect_sp_leaves(tree) if tree is not None else []
    ranged = {*_COMPARE_OPERATORS, "IntTruthyCondition"} - {"CompareEq"}
    return {
        _condition_tag_name(leaf.condition)
        for leaf in leaves
        if type(leaf.condition).__name__ in ranged
    }


def _needed_contacts(tree: SPNode | None, view_of: Callable[[Condition], Any]) -> set[str]:
    """Return the tags whose contacts all paths of a tree with power go through."""
    names = _contact_names(tree)
    if tree is None or not evaluate_sp(tree, lambda cond: cond.evaluate(view_of(cond))):
        return set()
    return {
        name
        for name in names
        if name is not None
        and not evaluate_sp(
            tree,
            lambda cond, name=name: (
                _condition_tag_name(cond) != name and cond.evaluate(view_of(cond))
            ),
        )
    }


def _has_observed_transition(
    history: History,
    tag_name: str,
    to_value: Any,
    *,
    timelines: RungFiringTimelines | None = None,
    pdg: ProgramGraph | None = None,
) -> bool:
    """Check whether *tag_name* has ever transitioned to *to_value* in history."""
    # ``History`` owns representation-independent transition lookup.  Its
    # compressed indexes propose scans, and committed boundary states validate
    # them; projected analysis must not reinterpret per-rung payload values.
    return history.previous_transition(tag_name, to=to_value) is not None


def _classify_sp_needs(
    node: Any,
    evaluate: Any,
    state: Any,
    history: Any,
    pdg: Any,
    rung_idx: int,
    latest_scan: int,
    seen_tags: set[str],
    *,
    assume: dict[str, Any] | None = None,
    timelines: Any = None,
    nd_domains: dict[str, tuple[Any, ...]] | None = None,
    program: Any = None,
    func_deps: dict[str, tuple[str, int, Any]] | None = None,
    structural: bool = False,
    pinned: frozenset[str] = frozenset(),
) -> tuple[list[Transition], list[EnablingCondition], list[BlockingCondition]]:
    """Walk an SP tree structurally to classify projected needs.

    For an SPSeries (AND), all children's needs are conjoined — any blocked
    child blocks the series.  For an SPParallel (OR), each child is an
    independent alternative — the best child (fewest blockers, then fewest
    proximate needs) wins.  A child with zero blockers makes the Or viable
    even when sibling branches are blocked.

    A FALSE leaf on a *pinned* tag is always a blocker (a state we are
    committed to and will not flip), regardless of ``structural``.
    """
    from pyrung.core.analysis.sp_tree import SPLeaf, SPParallel, SPSeries

    if isinstance(node, SPLeaf):
        return _classify_leaf(
            node,
            evaluate,
            state,
            history,
            pdg,
            rung_idx,
            latest_scan,
            seen_tags,
            assume=assume,
            timelines=timelines,
            nd_domains=nd_domains,
            program=program,
            func_deps=func_deps,
            structural=structural,
            pinned=pinned,
        )

    def _recurse(
        child: Any,
        child_seen: set[str],
    ) -> tuple[list[Transition], list[EnablingCondition], list[BlockingCondition]]:
        return _classify_sp_needs(
            child,
            evaluate,
            state,
            history,
            pdg,
            rung_idx,
            latest_scan,
            child_seen,
            assume=assume,
            timelines=timelines,
            nd_domains=nd_domains,
            program=program,
            func_deps=func_deps,
            structural=structural,
            pinned=pinned,
        )

    if isinstance(node, SPSeries):
        all_prox: list[Transition] = []
        all_enab: list[EnablingCondition] = []
        all_block: list[BlockingCondition] = []
        for child in node.children:
            p, e, b = _recurse(child, seen_tags)
            all_prox.extend(p)
            all_enab.extend(e)
            all_block.extend(b)
        return all_prox, all_enab, all_block

    if isinstance(node, SPParallel):
        branches: list[
            tuple[list[Transition], list[EnablingCondition], list[BlockingCondition], set[str]]
        ] = []
        for child in node.children:
            child_seen = set(seen_tags)
            p, e, b = _recurse(child, child_seen)
            branches.append((p, e, b, child_seen))

        unblocked = [(p, e, b, s) for p, e, b, s in branches if not b]
        if unblocked:
            merged_prox: list[Transition] = []
            merged_enab: list[EnablingCondition] = []
            merged_names: set[str] = set()
            for p, e, _b, _s in unblocked:
                for t in p:
                    if t.tag_name not in merged_names:
                        merged_names.add(t.tag_name)
                        merged_prox.append(t)
                for ec in e:
                    if ec.tag_name not in merged_names:
                        merged_names.add(ec.tag_name)
                        merged_enab.append(ec)
            seen_tags.update(merged_names)
            return merged_prox, merged_enab, []

        all_prox_b: list[Transition] = []
        all_enab_b: list[EnablingCondition] = []
        all_block_b: list[BlockingCondition] = []
        all_names_b: set[str] = set()
        for p, e, b, _s in branches:
            for t in p:
                if t.tag_name not in all_names_b:
                    all_names_b.add(t.tag_name)
                    all_prox_b.append(t)
            for ec in e:
                if ec.tag_name not in all_names_b:
                    all_names_b.add(ec.tag_name)
                    all_enab_b.append(ec)
            for bc in b:
                if bc.blocked_tag not in all_names_b:
                    all_names_b.add(bc.blocked_tag)
                    all_block_b.append(bc)
        seen_tags.update(all_names_b)
        return all_prox_b, all_enab_b, all_block_b

    return [], [], []


def _classify_leaf(
    leaf: Any,
    evaluate: Any,
    state: Any,
    history: Any,
    pdg: Any,
    rung_idx: int,
    latest_scan: int,
    seen_tags: set[str],
    *,
    assume: dict[str, Any] | None = None,
    timelines: Any = None,
    nd_domains: dict[str, tuple[Any, ...]] | None = None,
    program: Any = None,
    func_deps: dict[str, tuple[str, int, Any]] | None = None,
    structural: bool = False,
    pinned: frozenset[str] = frozenset(),
) -> tuple[list[Transition], list[EnablingCondition], list[BlockingCondition]]:
    """Classify a single SP leaf as enabling, proximate, or blocked."""
    cond_tag = _condition_tag_name(leaf.condition)
    if cond_tag is None or cond_tag in seen_tags:
        return [], [], []
    seen_tags.add(cond_tag)

    cond_value = state.tags.get(cond_tag)
    leaf_result = evaluate(leaf.condition)

    if leaf_result:
        held_since = None
        if not structural:
            held_since = _find_last_transition_scan(history, cond_tag, latest_scan + 1)
        return (
            [],
            [
                EnablingCondition(
                    tag_name=cond_tag,
                    value=cond_value,
                    held_since_scan=held_since,
                )
            ],
            [],
        )

    if isinstance(leaf.condition, _EDGES):
        # The contact has to change to this value, also when it already has it.
        needed_value = isinstance(leaf.condition, RisingEdgeCondition)
        cond_value = not needed_value
    else:
        needed_value = _condition_needed_value(leaf.condition, state, cond_value)

    # A FALSE leaf on a pinned tag is counterfactual — the writer is gated by a
    # state we are committed to (held one-hot peer, or a projected affine source
    # / its derived tags) and cannot fire from here.  Always a blocker.
    if cond_tag in pinned:
        return (
            [],
            [],
            [
                BlockingCondition(
                    rung_index=rung_idx,
                    blocked_tag=cond_tag,
                    needed_value=needed_value,
                    reason=BlockerReason.BLOCKED_UPSTREAM,
                    relation=_condition_relation(
                        leaf.condition,
                        state,
                        nd_domains=nd_domains,
                        pdg=pdg,
                        program=program,
                        func_deps=func_deps,
                    ),
                )
            ],
        )
    relation = _condition_relation(
        leaf.condition,
        state,
        nd_domains=nd_domains,
        pdg=pdg,
        program=program,
        func_deps=func_deps,
    )

    is_input = not pdg.writers_of.get(cond_tag, frozenset())
    if structural:
        reachable = True
    else:
        reachable = (assume and cond_tag in assume) or _has_observed_transition(
            history,
            cond_tag,
            needed_value,
            timelines=timelines,
            pdg=pdg,
        )

    if reachable or is_input:
        return (
            [
                Transition(
                    tag_name=cond_tag,
                    scan_id=latest_scan,
                    from_value=cond_value,
                    to_value=needed_value,
                )
            ],
            [],
            [],
        )

    reason = BlockerReason.NO_OBSERVED_TRANSITION if is_input else BlockerReason.BLOCKED_UPSTREAM
    return (
        [],
        [],
        [
            BlockingCondition(
                rung_index=rung_idx,
                blocked_tag=cond_tag,
                needed_value=needed_value,
                reason=reason,
                relation=relation,
            )
        ],
    )


#: How many ways through the ``Or`` contacts of a rung to try one at a time.
_MOST_WAYS = 16

#: How many changes of a tag to read from the history.
_MOST_CHANGES = 20_000

_EDGES = (RisingEdgeCondition, FallingEdgeCondition)


@dataclass(frozen=True)
class _Row:
    """A rung that has to have power: the one that stores the value, or one that has a call."""

    node: RungNode
    rung: Rung
    #: The contacts that have to give power, and the counts of its loops.
    tree: SPNode
    calls: str | None = None


@dataclass(frozen=True)
class _Candidate:
    """A rung, or a pin of a box in it, that could store the value."""

    #: The rung, and then the rungs with the calls that lead to it, the nearest one first.
    rows: tuple[_Row, ...]
    state: SystemState
    pinned: frozenset[str]
    is_pin: bool = False
    #: The tag that the rung copies, with the value that it needs.
    source: tuple[str, Any] | None = None
    exact: bool | None = None


#: The subroutine of a rung, and its number there.
_Place = tuple[str | None, int]

#: The steps, the number of changes, the tags after them, the tags that keep their values in the
#: scan, the rungs that need power, and the contacts of the pin.
_Path = tuple[list[ChainStep], int, "SystemState", set[str], tuple[_Row, ...], "SPNode | None"]
#: Takes the rungs that were in the way, and yields paths with other values.
_Others = Callable[[Iterable[_Place]], Iterator[_Path]]


def _solves(
    rung: Rung, counts: tuple[SPNode, ...] | None = None, items: Any = None
) -> Iterator[tuple[Rung, tuple[SPNode, ...] | None, list[Instruction]]]:
    """Yield each rung in the loops of a rung, and then the rung itself.

    Each comes with its instructions, and with a contact for the count of each loop around it.
    The instructions directly in a loop come with the rung that holds the loop.
    """
    items = rung._execution_items if items is None else items
    for item in items:
        if isinstance(item, ForLoopInstruction):
            count = item.count
            runs = (SPLeaf(count.tag != 0),) if isinstance(count, TagArg) else ()
            yield from _solves(rung, (*(counts or ()), *runs), item.body)
        elif counts is not None and not isinstance(item, Instruction):
            yield from _solves(item, counts)
    yield rung, counts, [item for item in items if isinstance(item, Instruction)]


def _all_of(*trees: SPNode | None) -> SPSeries:
    return SPSeries(tuple(tree for tree in trees if tree is not None))


def _has_power(tree: SPNode, on: SystemState) -> bool:
    view = cast(Any, _HistoricalView(on))
    return evaluate_sp(tree, lambda cond: bool(cond.evaluate(view)))


def _suits(name: str, trees: Iterable[SPNode], on: SystemState) -> bool:
    """Return whether the contacts of one tag give power, with the other contacts taken as on."""
    view = cast(Any, _HistoricalView(on))
    return all(
        evaluate_sp(tree, lambda c: _condition_tag_name(c) != name or bool(c.evaluate(view)))
        for tree in trees
    )


def _separate(steps: list[ChainStep]) -> int:
    """Return about how many contacts have to change so that all these rungs lose power.

    An on/off contact that several rungs share counts once.
    """
    shared: list[set[str]] = []
    for step in steps:
        names = {e.tag_name for e in step.enablers if isinstance(e.value, bool)}
        same = next((each for each in shared if each & names), None)
        if same is None:
            shared.append(names)
        else:
            same &= names
    return len(shared)


def _numbers(conds: list[Condition], state: SystemState, now: Any) -> list[Any]:
    """Return one number for each range between the limits of the contacts, and the limits.

    Each contact is on or off in a whole range, so one number for each range is enough.  The nearest
    comes first.  Numbers below 0 come last if the tag and the limits are not below 0.
    """
    limits = {_operand_value(cond, state) if hasattr(cond, "value") else 0 for cond in conds}
    ends = sorted(v for v in limits if isinstance(v, (int, float)) and isfinite(v))
    if not ends:
        return []
    values = [*ends, ends[0] - 1, ends[-1] + 1]
    for low, high in pairwise(ends):
        if isinstance(now, float):
            values.append(now if low < now < high else (low + high) / 2)
        elif floor(low) + 1 < high:
            values.append(min(max(now, floor(low) + 1), ceil(high) - 1))
    positive = min(now, ends[0]) >= 0
    return sorted(
        {type(now)(value) for value in values}, key=lambda v: (positive and v < 0, abs(v - now))
    )


def _calls_to(
    name: str | None,
    program: Program | None,
    pdg: ProgramGraph,
    inside: tuple[str, ...] = (),
) -> Iterator[tuple[_Row, ...]]:
    """Yield the calls that lead to a subroutine, the nearest one first, for each way to it."""
    if name is None or program is None:
        yield ()
        return
    for site in pdg.call_sites():
        node = pdg.rung_nodes[site.node_index]
        rung = resolve_rung(program, node)
        if site.callee != name or site.caller in (*inside, name) or rung is None:
            continue
        for each, counts, items in _solves(rung):
            if any(isinstance(i, CallInstruction) and i.subroutine_name == name for i in items):
                row = _Row(node, each, _all_of(each.sp_tree(), *(counts or ())), name)
                for further in _calls_to(site.caller, program, pdg, (*inside, name)):
                    yield row, *further


def _ways(node: SPNode) -> Iterator[SPNode]:
    """Yield the tree once for each way through its ``Or`` contacts."""
    if isinstance(node, SPParallel):
        for child in node.children:
            yield from _ways(child)
    elif isinstance(node, SPSeries):
        for children in product(*(islice(_ways(each), _MOST_WAYS) for each in node.children)):
            yield SPSeries(children)
    else:
        yield node


def projected_cause(
    logic: list[Rung],
    history: History,
    tag: Tag | str,
    to_value: Any,
    pdg: ProgramGraph,
    assume: dict[str, Any] | None = None,
    *,
    timelines: RungFiringTimelines | None = None,
    program: Program | None = None,
    nd_domains: dict[str, tuple[Any, ...]] | None = None,
    func_deps: dict[str, tuple[str, int, Any]] | None = None,
    structural: bool = False,
    pinned: frozenset[str] = frozenset(),
) -> CausalChain:
    """Build a projected causal chain: what would need to happen for *tag*
    to reach *to_value*?

    If a rung stores the value when it loses power, as an ``out()`` does, names
    the rungs that have to lose power (:func:`_power_loss_steps`).  Otherwise
    walks the static PDG to find rungs that could write the desired value, then
    evaluates their SP trees against the current state to identify which
    conditions are already met (enabling) vs which need to transition
    (projected proximate causes).  The contacts of a pin, such as the reset of a
    counter, count in the same way.  So do the contacts of each call that leads to
    the rung, and the counts of the loops around it.  An early end above the rung,
    or a later rung that would store another value, has to lose power too.

    Returns ``mode='projected'`` when a reachable path exists, or
    ``mode='unreachable'`` with populated ``blockers`` when not.

    Args:
        logic: The program's rung list.
        history: The runner's History instance.
        tag: The tag (or tag name) to analyze.
        to_value: The desired target value.
        pdg: The program's static dependency graph.
        pinned: Tags whose held value the walk is committed to (e.g. the
            one-hot state family).  A candidate writer whose guard has a FALSE
            leaf on a pinned tag is counterfactual and is rejected.  Empty by
            default — callers that know the held state (the pilot) supply it.

    Returns:
        A ``CausalChain``.  Never returns ``None``.
    """
    tag_name = _get_tag_name(tag)

    latest_scan = history.newest_scan_id
    state = history.at(latest_scan)

    # Apply assumption overrides to the state snapshot
    if assume:
        state = state.with_tags(assume)

    pinned_overlay = {t: state.tags.get(t) for t in pinned}

    current_value = state.tags.get(tag_name)
    step_fidelity = "structural" if structural else "full"

    # Hypothetical transition for the chain effect
    effect_transition = Transition(
        tag_name=tag_name,
        scan_id=latest_scan,
        from_value=current_value,
        to_value=to_value,
    )

    if not value_changed(current_value, to_value):
        # Already at desired value — projected with empty steps
        return CausalChain(effect=effect_transition, mode="projected")

    # Find rung indices that write to this tag (from PDG)
    writer_indices = pdg.writers_of.get(tag_name, frozenset())
    known = pdg.tags.get(tag_name)
    if not writer_indices:
        if known is not None and not known.readonly:
            # The value comes from outside the program, so it can change at any time.
            return CausalChain(effect=effect_transition, mode="projected")
        return CausalChain(
            effect=effect_transition,
            mode="unreachable",
            blockers=[
                BlockingCondition(
                    rung_index=-1,
                    blocked_tag=tag_name,
                    needed_value=to_value,
                    reason=BlockerReason.NO_OBSERVED_TRANSITION,
                )
            ],
        )

    fixed = {*(assume or ()), *pinned}
    if program is not None:
        steps = _power_loss_steps(history, program, state, state, effect_transition, fixed)
        if steps and not isinstance(steps, BlockingCondition):
            return CausalChain(effect=effect_transition, mode="projected", steps=steps)

    # Find candidate rungs: those whose instructions would produce to_value.
    # Writers may live in subroutines — resolve via resolve_rung (pdg.py).
    # A copy-from-tag writer produces whatever its source holds *now*; it is
    # still a candidate for any to_value, carrying the source requirement
    # (source must reach to_value) as an extra condition to classify.
    # Each candidate carries its projected state (the held/prerequisite overlay
    # the writer must fire in) and the pinned set used to reject counterfactual
    # guard leaves during classification.
    candidates: list[_Candidate] = []

    def add(node: RungNode, rung: Rung, tree: SPNode, start: SystemState, **more: Any) -> None:
        """Add a candidate for each way in which the program calls the rung's subroutine."""
        ways = islice(_calls_to(node.subroutine, program, pdg), _MOST_WAYS**3)
        # The ways with the fewest calls that lack power come first, so that the limit keeps them.
        near = sorted(ways, key=lambda way: sum(not _has_power(r.tree, state) for r in way))
        for calls in near[:_MOST_WAYS]:
            candidates.append(_Candidate((_Row(node, rung, tree), *calls), start, **more))

    snapshot = dict(state.tags)
    for node_idx in writer_indices:
        node = pdg.rung_nodes[node_idx]
        if program is not None:
            rung = resolve_rung(program, node)
        elif node.subroutine is None and node.rung_index < len(logic):
            rung = logic[node.rung_index]
        else:
            rung = None
        if rung is None:
            continue
        holder = rung
        for rung, counts, items in _solves(holder):
            built = projected_writer_overlay(
                rung, tag_name, to_value, snapshot, pdg, program, pinned_overlay
            )
            overlay = built[0] if built is not None else {}
            local_pinned = (built[1] if built is not None else set()) | set(pinned)
            cand_state = state.with_tags(overlay) if overlay else state
            instruction = next((i for i in items if instruction_writes_tag(i, tag_name)), None)
            pins = (
                [conditions_to_sp([pin]) for _name, pin in _pins(instruction)]
                if instruction
                else []
            )
            if (counts is not None or node.subroutine or node.guard_reads) and _rung_produces_value(
                rung, node.rung_index, tag_name, to_value, state, enabled=False
            ):
                # The rung only has to run, as an out() that is off does.
                pins.append(None)
            for pin in pins:
                # A rung in a loop also waits on the rung that holds the loop.
                tree = _all_of(pin) if counts is None else _all_of(pin, holder.sp_tree(), *counts)
                add(node, rung, tree, state, pinned=pinned, is_pin=True)
            reverse_result = None
            source_req: tuple[str, Any] | None = None
            crossing_exact: bool | None = None
            if instruction is not None:
                from pyrung.core.analysis import crossings

                reverse_result = crossings.reverse(
                    instruction,
                    rung,
                    eq_target(tag_name, to_value),
                    CrossingContext(snapshot=snapshot, tags_by_name=pdg.tags),
                )
                normalized = normalize_reverse_result(reverse_result)
                if normalized.contradiction:
                    continue
                if not normalized.fallthrough:
                    crossing_exact = normalized.exact
                if len(normalized.branches) == 1:
                    (branch,) = normalized.branches
                    if len(branch) == 1:
                        constraint = branch[0]
                        if (
                            isinstance(constraint, Eq)
                            and len(constraint.values) == 1
                            and (
                                constraint.tag != tag_name
                                or value_changed(next(iter(constraint.values)), to_value)
                            )
                        ):
                            source_req = (
                                constraint.tag,
                                next(iter(constraint.values)),
                            )
            if source_req is None and tag_name in overlay and tag_name not in pinned_overlay:
                # The rung computes the value from the tag itself, as Step * 2 does.
                source_req = (tag_name, overlay[tag_name])
            # Whether the loops around it run is a question for the trial scan.
            looping = {name: 1 for name in _contact_names(_all_of(*counts or ())) if name}
            running = cand_state.with_tags(looping)
            if source_req is not None or _rung_produces_value(
                rung, node.rung_index, tag_name, to_value, running
            ):
                add(
                    node,
                    rung,
                    _all_of(rung.sp_tree(), *(counts or ())),
                    cand_state,
                    pinned=frozenset(local_pinned),
                    source=source_req,
                    exact=crossing_exact,
                )

    all_blockers: list[BlockingCondition] = []

    def path(each: _Candidate, trees: tuple[SPNode, ...]) -> tuple[_Path, _Others] | None:
        """Return what has to change so that the contacts of *trees* give power, if it can.

        The function that comes with the path takes the rungs that were in its way, and yields paths
        with other values for the numbers that those rungs read.
        """
        changes: dict[str, Transition] = {}
        after = each.state

        def changed() -> SystemState:
            # A rise() contact that is on has to see its tag go off first.
            again = {
                name: t.from_value
                for name, t in changes.items()
                if value_changed(state.tags.get(name), t.from_value)
            }
            return each.state.with_tags(
                {name: t.to_value for name, t in changes.items()}
            ).with_memory(edge_memory_seeding(program or logic, again))

        found: list[tuple[_Row, SPNode, list[Transition], list[EnablingCondition]]] = []
        for row, tree in zip(each.rows, trees, strict=True):
            needed, enabling, blockers = needs_of(each, row, tree, after)
            if blockers:
                all_blockers.extend(replace(b, subroutine=row.node.subroutine) for b in blockers)
                return None
            if row.calls and _has_power(tree, after):
                needed = []  # The parts of an Or that are off do not matter then.
            for t in needed:
                before = changes.get(t.tag_name, t).from_value
                changes[t.tag_name] = replace(t, from_value=before)
            after = changed()
            found.append((row, tree, needed, enabling))

        if not all(_has_power(tree, after) for tree in trees):
            # Two contacts need different values of a tag.
            has_or = any(len([*islice(_ways(tree), 2)]) > 1 for tree in trees)
            if has_or or not one_value_each(each, trees, changes, changed):
                return None
            after = changed()

        def result() -> _Path:
            steps: list[ChainStep] = []
            shown = [each for each in found if not (each[0].calls and _has_power(each[1], state))]
            # A tag that another rung of the path changes is a trigger here too.
            named = [
                [*(t.tag_name for t in needed), *(e.tag_name for e in enabling)]
                for _row, _tree, needed, enabling in shown
            ]
            # The first step also names each change that no contact of a step names.
            named[0] += sorted(changes.keys() - {name for names in named for name in names})
            for (row, _tree, _needed, enabling), names in zip(shown, named, strict=True):
                steps.append(
                    ChainStep(
                        transition=effect_transition,
                        rung_index=row.node.rung_index,
                        triggers=tuple(
                            changes[name] for name in dict.fromkeys(names) if name in changes
                        ),
                        enablers=_still((e for e in enabling if e.tag_name not in changes), state),
                        fidelity=step_fidelity,
                        kind="calls" if row.calls else None,
                        subroutine=row.node.subroutine,
                        calls=row.calls,
                        crossing_exact=None if row.calls else each.exact,
                    )
                )
            held = {*fixed, *changes, *each.pinned} - {tag_name}
            pin = trees[0] if each.is_pin else None
            return steps, len(changes), changed(), held, each.rows, pin

        tried = {(name, change.to_value) for name, change in changes.items()}

        def others(rungs: Iterable[_Place]) -> Iterator[_Path]:
            holders = [resolve_rung(program, row.node) for row in each.rows] if program else []
            # Any count above 0 runs a loop, so no other count is tried.  -1 runs it 65535 times.
            loops = [_all_of(*c or ()) for rung in holders if rung for _r, c, _i in _solves(rung)]
            skip = kept(each).union(*map(_contact_names, loops))
            later = [t for place in rungs for t in decides(*place, each.rows[0].node.subroutine)]
            for name in sorted({*changes, *filter(None, _contact_names(trees[0]))} - skip):
                now, change = state.tags.get(name), changes.get(name)
                if isinstance(now, bool) or not isinstance(now, (int, float)):
                    continue
                if not contacts_of(name, later) or not had_power(name, trees[0]):
                    continue
                for value in _numbers(contacts_of(name, [*trees, *later]), state, now):
                    if (name, value) in tried:
                        continue
                    tried.add((name, value))
                    changes[name] = Transition(name, latest_scan, now, value)
                    fits = _suits(name, trees, changed())
                    if value == now:
                        # The other changes may be enough, as for one part of an Or.
                        del changes[name]
                        fits = bool(changes) and all(_has_power(t, changed()) for t in trees)
                    if fits and next(spare, 0):
                        yield result()
                changes.pop(name, None)
                if change is not None:
                    changes[name] = change

        return result(), others

    #: How many other values to try for all numbers together.
    spare = iter(range(8 * _MOST_WAYS, 0, -1))

    @cache
    def decides(name: str | None, rung_index: int, called: str | None) -> list[SPNode | None]:
        """Return the contacts and pins that decide what a rung does.

        They are its own, those of the calls that lead to it, and those of the rungs that write
        these contacts.  Calls to the subroutine *called* do not count, because the path needs them.
        """
        places: list[_Place] = [(name, rung_index)]
        for place in places:
            for node in pdg.rung_nodes:
                caller = node.subroutine, node.rung_index
                if place[0] != called and place[0] in node.calls and caller not in places:
                    places.append(caller)
        own = [n for n in pdg.rung_nodes if (n.subroutine, n.rung_index) in places]
        read = {tag for node in own for tag in node.condition_reads}
        writers = [n for n in pdg.rung_nodes if n not in own and read & n.all_writes]
        trees: list[SPNode | None] = []
        for node in [*own, *writers]:
            rung = resolve_rung(program, node) if program else None
            for each, _counts, items in _solves(rung) if rung else ():
                pins = [pin for item in items for _name, pin in _pins(item)]
                trees += [each.sp_tree(), *(conditions_to_sp([pin]) for pin in pins)]
        return trees

    def kept(each: _Candidate) -> set[str]:
        return {*fixed, *each.pinned, *([each.source[0]] if each.source else [])}

    def contacts_of(name: str, trees: Iterable[SPNode | None]) -> list[Condition]:
        conds = [leaf.condition for tree in trees if tree for leaf in _collect_sp_leaves(tree)]
        return [cond for cond in conds if _condition_tag_name(cond) == name]

    @cache
    def recorded(name: str) -> set[Any] | None:
        """Return each value that a tag had in the history, or None if it changed too often."""
        values = {history.at(history.oldest_scan_id).tags.get(name)}
        scan: int | None = None
        for _ in range(_MOST_CHANGES):
            change = history.previous_transition(name, at_or_before=scan)
            if change is None:
                return values
            values.add(change.to_value)
            scan = change.scan_id - 1
        return None

    def had_power(name: str, tree: SPNode) -> bool:
        """Return whether the answer may change a tag.

        An input can always change.  A tag that a rung writes needs a recorded value that gave its
        contacts in the storing rung power, unless they have power now.  A tag that changed too
        often to read counts as able to change.
        """
        if structural or not pdg.writers_of.get(name) or _suits(name, [tree], state):
            return True
        values = recorded(name)
        return values is None or any(
            _suits(name, [tree], state.with_tags({name: value})) for value in values
        )

    def values_for(name: str, trees: Iterable[SPNode]) -> list[Any]:
        """Return the values to try for a tag, first those that its contacts name."""
        now, mine = state.tags.get(name), contacts_of(name, trees)
        if isinstance(now, bool) or not isinstance(now, (int, float)):
            return [True, False] if isinstance(now, bool) else []
        needed = [_condition_needed_value(cond, state, now) for cond in mine]
        return sorted(_numbers(mine, state, now), key=lambda v: v not in needed)

    def one_value_each(
        each: _Candidate,
        trees: tuple[SPNode, ...],
        changes: dict[str, Transition],
        changed: Callable[[], SystemState],
    ) -> bool:
        """Change *changes* so that each tag gets one value that suits all its contacts.

        The values to try are the limits of the contacts, and one number in each range between and
        outside them.
        Return False if a tag has no such value.
        """

        def suits(*change: Any) -> bool:
            if change:
                changes[name] = Transition(name, latest_scan, *change)
            return _suits(name, trees, changed())

        conds = [leaf.condition for tree in trees for leaf in _collect_sp_leaves(tree)]
        for name in dict.fromkeys(filter(None, map(_condition_tag_name, conds))):
            if suits():
                continue
            if name in kept(each):
                return False
            mine = contacts_of(name, trees)
            edge = any(isinstance(cond, _EDGES) for cond in mine)
            named = changes.pop(name, None)
            now = state.tags.get(name)
            values = [
                value
                for value in values_for(name, trees)
                if suits(not value if edge else now, value)
            ]
            if values:
                new = structural or not pdg.writers_of.get(name)
                seen = values if new else recorded(name) or ()
                value = next((v for v in values if v in seen), None)
                if value is None and had_power(name, trees[0]):
                    value = values[0]  # The storing rung had power at another value.
                if value is None:
                    all_blockers.append(
                        BlockingCondition(
                            rung_index=each.rows[0].node.rung_index,
                            blocked_tag=name,
                            needed_value=values[0],
                            reason=BlockerReason.BLOCKED_UPSTREAM,
                            subroutine=each.rows[0].node.subroutine,
                        )
                    )
                    return False
                suits(not value if edge else now, value)
            else:
                if all(isinstance(getattr(cond, "value", 0), (int, float)) for cond in mine):
                    return False
                # A contact that compares with another tag can get power through that tag.
                changes.pop(name, None)
                if named is not None:
                    changes[name] = named
        return True

    def needs_of(
        each: _Candidate, row: _Row, tree: SPNode, cand_state: SystemState
    ) -> tuple[list[Transition], list[EnablingCondition], list[BlockingCondition]]:
        """Return what the contacts of one rung need, and what they have."""
        rung_idx = row.node.rung_index
        proximate: list[Transition] = []
        enabling: list[EnablingCondition] = []
        rung_blockers: list[BlockingCondition] = []
        seen_tags: set[str] = set()

        if each.source is not None and not row.calls:
            # Copy-from-tag writer: the source reaching to_value is a
            # precondition exactly like a contact — classify it the same
            # way (data-flow half of the regression).
            src_tag, src_needed = each.source
            seen_tags.add(src_tag)
            src_value = state.tags.get(src_tag)
            if not value_changed(src_value, src_needed):
                held_since = None
                if not structural:
                    held_since = _find_last_transition_scan(history, src_tag, latest_scan + 1)
                enabling.append(
                    EnablingCondition(
                        tag_name=src_tag,
                        value=src_value,
                        held_since_scan=held_since,
                    )
                )
            else:
                if (
                    structural
                    or (assume and src_tag in assume)
                    or src_tag == tag_name
                    or not pdg.writers_of.get(src_tag)
                    or _has_observed_transition(history, src_tag, src_needed)
                ):
                    proximate.append(
                        Transition(
                            tag_name=src_tag,
                            scan_id=latest_scan,
                            from_value=src_value,
                            to_value=src_needed,
                        )
                    )
                else:
                    rung_blockers.append(
                        BlockingCondition(
                            rung_index=rung_idx,
                            blocked_tag=src_tag,
                            needed_value=src_needed,
                            reason=BlockerReason.BLOCKED_UPSTREAM,
                        )
                    )

        # Walk the SP tree respecting Or/And structure.  For an SPParallel
        # (Or) that is currently false, satisfying ANY child suffices — so
        # we try each branch independently and pick the best (fewest needs,
        # fewest blockers).  The previous flat _collect_sp_leaves approach
        # treated every leaf as a conjunctive requirement, making a single
        # blocked Or-branch block the whole rung even when a sibling branch
        # was fully reachable.
        view = _HistoricalView(cand_state)

        def _eval(cond: Condition, _v: Any = view) -> bool:
            return cond.evaluate(_v)  # type: ignore[arg-type]

        sp_prox, sp_enab, sp_block = _classify_sp_needs(
            tree,
            _eval,
            cand_state,
            history,
            pdg,
            rung_idx,
            latest_scan,
            seen_tags,
            # Name each contact of a call, also one that never had the value in the history.
            assume=snapshot if row.calls else assume,
            timelines=timelines,
            nd_domains=nd_domains,
            program=program,
            func_deps=func_deps,
            structural=structural,
            pinned=each.pinned | fixed if row.calls else each.pinned,
        )
        proximate.extend(sp_prox)
        enabling.extend(sp_enab)
        rung_blockers.extend(sp_block)

        return proximate, enabling, rung_blockers

    def fewest_changes(
        paths: Iterable[tuple[_Path, _Others] | None],
    ) -> tuple[list[ChainStep], float, bool]:
        """Run a scan with the new values of each path.

        Return the steps of the best path, its cost, and whether it gave a number another value.
        The cost is infinite for a path that may not work, so that any other path is better.
        """
        best: list[ChainStep] = []
        fewest, other = inf, False
        for first, others in sorted(filter(None, paths), key=lambda each: each[0][1]):
            if first[1] >= fewest:
                break
            to_try, known = [first], set[_Place]()
            for path_ in to_try:
                steps, changes, after, held, rows, pin = path_
                scan = after, state, effect_transition, held, rows, pin
                below: list[ChainStep] | BlockingCondition | None = []
                if program is not None:
                    below = _power_loss_steps(history, program, *scan, sure=True)
                if isinstance(below, BlockingCondition):
                    in_the_way = {(below.subroutine, below.rung_index)}
                    if below not in all_blockers:
                        all_blockers.append(below)
                elif below is None:
                    in_the_way = {(row.node.subroutine, row.node.rung_index) for row in rows}
                else:
                    in_the_way = {(step.subroutine, step.rung_index) for step in below}
                    cost = changes + _separate(below)
                    if cost < fewest:
                        best, fewest, other = [*steps, *below], cost, path_ is not first
                    if not below:
                        break
                if program and not best and path_ is first and below is None:
                    below = _power_loss_steps(history, program, *scan)
                    if below is not None and not isinstance(below, BlockingCondition):
                        best = [*steps, *below]
                # Each new rung in the way can need another value of a number.
                if in_the_way - known:
                    known |= in_the_way
                    to_try += others(known)
        return best, fewest, other

    tries: dict[int, int] = {}

    def parts(each: _Candidate) -> Iterator[tuple[SPNode, ...]]:
        """Yield the trees of a candidate with one part of each ``Or``."""
        storing = id(each.rows[0].tree)
        tried = [tuple(row.tree for row in each.rows)]
        on = [row.calls is not None and _has_power(row.tree, state) for row in each.rows]
        # First leave each call that has power as it is, so that it does not use up the limit.
        for keeps in (on, [False] * len(on)):
            ways = (
                [row.tree] if keep else islice(_ways(row.tree), _MOST_WAYS)
                for row, keep in zip(each.rows, keeps, strict=True)
            )
            for way in islice(product(*ways), _MOST_WAYS):
                # The limit keeps a rung with many calls and many Or contacts from taking seconds.
                if way not in tried and tries.setdefault(storing, 0) < 4 * _MOST_WAYS:
                    tries[storing] += 1
                    tried.append(way)
                    yield way

    best, fewest, other = fewest_changes(
        path(each, tuple(row.tree for row in each.rows)) for each in candidates
    )
    if other or fewest == inf:
        # A path changes the contacts of every part of an Or.  One part alone may do.
        blockers = list(all_blockers)
        part, cost, _other = fewest_changes(
            path(each, way) for each in candidates for way in parts(each)
        )
        if part and (not best or cost < fewest or cost == fewest < inf):
            best = part
        all_blockers = blockers

    if best:
        return CausalChain(
            effect=effect_transition,
            mode="projected",
            steps=best,
            conjunctive_roots=list(dict.fromkeys(t for step in best for t in step.triggers)),
        )

    # No viable path — unreachable
    no_path = BlockingCondition(
        rung_index=-1,
        blocked_tag=tag_name,
        needed_value=to_value,
        reason=BlockerReason.NO_OBSERVED_TRANSITION,
    )
    return CausalChain(
        effect=effect_transition,
        mode="unreachable",
        blockers=all_blockers or [no_path],
    )


# ---------------------------------------------------------------------------
# Projected forward walk
# ---------------------------------------------------------------------------


_EFFECT_SENTINEL = object()


def projected_effect(
    logic: list[Rung],
    history: History,
    tag: Tag | str,
    from_value: Any,
    pdg: ProgramGraph,
    assume: dict[str, Any] | None = None,
    *,
    to_value: Any = _EFFECT_SENTINEL,
    program: Program | None = None,
) -> CausalChain:
    """Build a projected forward chain: what would happen if *tag*
    transitioned from *from_value*?

    Uses simulation (one hypothetical scan) to discover effects and their
    exact values, then SP-tree attribution for enabler extraction.

    For Bool tags the ``to_value`` is inferred as ``not from_value``.
    For non-Bool tags, pass ``to_value`` explicitly; without it the
    function returns ``mode='unreachable'``.

    Returns ``mode='projected'`` (possibly with empty steps for dead-end
    cases where nothing reads the tag), or ``mode='unreachable'`` if the
    trigger transition itself can't be reached.
    """
    tag_name = _get_tag_name(tag)

    if to_value is _EFFECT_SENTINEL:
        if isinstance(from_value, bool):
            to_value = not from_value
        else:
            return CausalChain(
                effect=Transition(tag_name, 0, from_value, from_value),
                mode="unreachable",
            )

    latest_scan = history.newest_scan_id
    base_state = history.at(latest_scan)

    if assume:
        base_state = base_state.with_tags(assume)

    cause_transition = Transition(
        tag_name=tag_name,
        scan_id=latest_scan,
        from_value=from_value,
        to_value=to_value,
    )

    use_logic: list[Rung] | Program = program if program is not None else logic

    # Check trigger reachability
    current_value = base_state.tags.get(tag_name)
    if value_changed(current_value, from_value):
        trigger_chain = projected_cause(
            logic, history, tag, from_value, pdg, assume=assume, program=program
        )
        if trigger_chain.mode == "unreachable":
            return CausalChain(
                effect=cause_transition,
                mode="unreachable",
                blockers=trigger_chain.blockers,
            )
        # Start from a scan in which the tag had *from_value*, so that its outputs follow it.
        base_state = _simulate_scan(
            use_logic, base_state.with_tags({tag_name: from_value})
        ).state_after

    # --- Two-pass: simulation then attribution ---

    # Counterfactual: one scan without the trigger (baseline)
    cf_sim = _simulate_scan(use_logic, base_state)

    steps: list[ChainStep] = []
    seen_effects: set[str] = {tag_name}
    frontier: dict[str, Transition] = {tag_name: cause_transition}

    # Build hypothetical state: inject the trigger, and seed the memory of every
    # edge contact on it with the value it moves from.
    hyp_state = base_state.with_tags({tag_name: to_value}).with_memory(
        edge_memory_seeding(use_logic, {tag_name: from_value})
    )

    changed = True
    iterations = 0
    max_iterations = 10

    while changed and iterations < max_iterations:
        changed = False
        iterations += 1

        # Hypothetical scan
        hyp_sim = _simulate_scan(use_logic, hyp_state)

        # Walk all rung indices that wrote in either simulation
        all_rung_indices = set(hyp_sim.rung_writes.keys()) | set(cf_sim.rung_writes.keys())

        for rung_idx in sorted(all_rung_indices):
            hyp_writes = dict(hyp_sim.rung_writes.get(rung_idx, {}))
            cf_writes = dict(cf_sim.rung_writes.get(rung_idx, {}))

            all_written_tags = set(hyp_writes.keys()) | set(cf_writes.keys())

            for written_tag in all_written_tags:
                if written_tag in seen_effects:
                    continue

                hyp_val = hyp_writes.get(written_tag)
                cf_val = cf_writes.get(written_tag)

                if not value_changed(hyp_val, cf_val):
                    continue

                original_value = base_state.tags.get(written_tag)
                written_value = hyp_val if hyp_val is not None else original_value

                if not value_changed(written_value, original_value):
                    continue

                seen_effects.add(written_tag)
                changed = True

                effect_trans = Transition(
                    tag_name=written_tag,
                    scan_id=latest_scan,
                    from_value=original_value,
                    to_value=written_value,
                )

                # Find which frontier tag caused this rung to fire differently
                matched_trigger = _match_frontier_trigger(
                    rung_idx,
                    logic,
                    frontier,
                    base_state,
                )

                # SP-tree attribution for enablers
                enabling: list[EnablingCondition] = []
                if rung_idx < len(logic):
                    trigger = matched_trigger.tag_name if matched_trigger else tag_name
                    view = _HistoricalView(hyp_state)
                    enabling = _enablers(
                        logic[rung_idx].sp_tree(),
                        lambda _, v=view: v,
                        trigger,
                        history,
                        latest_scan,
                    )

                steps.append(
                    ChainStep(
                        transition=effect_trans,
                        rung_index=rung_idx,
                        triggers=(matched_trigger,) if matched_trigger else (),
                        enablers=tuple(enabling),
                    )
                )

                frontier[written_tag] = effect_trans

        # Update hypothetical state with newly discovered effects
        new_tags: dict[str, Any] = {}
        from_values: dict[str, Any] = {}
        for ft_name, ft_trans in frontier.items():
            new_tags[ft_name] = ft_trans.to_value
            from_values[ft_name] = ft_trans.from_value
        hyp_state = base_state.with_tags(new_tags).with_memory(
            edge_memory_seeding(use_logic, from_values)
        )

    return CausalChain(
        effect=cause_transition,
        mode="projected",
        steps=steps,
    )


def _match_frontier_trigger(
    rung_idx: int,
    logic: list[Rung],
    frontier: dict[str, Transition],
    base_state: SystemState,
) -> Transition | None:
    """Find which frontier tag made *rung_idx* fire differently."""
    if rung_idx >= len(logic):
        return next(iter(frontier.values()), None)

    rung = logic[rung_idx]
    sp_tree = rung.sp_tree()
    if sp_tree is None:
        return next(iter(frontier.values()), None)

    for cause_tag, cause_trans in frontier.items():
        hyp_view = _CounterfactualView(base_state, cause_tag, cause_trans.to_value)
        cf_view = _CounterfactualView(base_state, cause_tag, cause_trans.from_value)

        def _eval_hyp(cond: Condition, _v: Any = hyp_view) -> bool:
            return cond.evaluate(_v)  # type: ignore[arg-type]

        def _eval_cf(cond: Condition, _v: Any = cf_view) -> bool:
            return cond.evaluate(_v)  # type: ignore[arg-type]

        if evaluate_sp(sp_tree, _eval_hyp) != evaluate_sp(sp_tree, _eval_cf):
            return cause_trans

    return next(iter(frontier.values()), None)


def _enablers(
    sp_tree: SPNode | None,
    view_of: Callable[[Condition], Any],
    cause_tag: str | None,
    history: History,
    latest_scan: int,
) -> list[EnablingCondition]:
    """Return the contacts that decide the rung's power, except *cause_tag*.

    *view_of* returns the view that a contact reads.
    """
    if sp_tree is None:
        return []

    attributions = attribute(sp_tree, lambda cond: cond.evaluate(view_of(cond)))
    enablers: list[EnablingCondition] = []
    seen = {None, cause_tag}
    for attr in attributions:
        attr_tag = _condition_tag_name(attr.condition)
        if attr_tag is None or attr_tag in seen:
            continue
        seen.add(attr_tag)
        held_since = _find_last_transition_scan(history, attr_tag, latest_scan + 1)
        enablers.append(
            EnablingCondition(
                tag_name=attr_tag,
                value=view_of(attr.condition).get_tag(attr_tag),
                held_since_scan=held_since,
            )
        )
    return enablers
