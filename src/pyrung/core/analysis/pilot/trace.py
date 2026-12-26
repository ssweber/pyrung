"""Backward static requirement analysis for PILOT.

``trace_back`` resolves a target through writers, guards, copies, calculations,
and accumulating instructions until it reaches steerable actions or an
unreadable requirement. The module also enumerates trace routes, determines
steerable and clear-only inputs, and ranks writers without suppressing a writer
that could produce the requested value.

Tracing reads program structure and a snapshot. It does not execute trials,
record transition knowledge, or choose the iteration's final candidate order.

Trace consumes execution evidence without taking ownership of it: orientation
may project an exact current-world singleton Pulse rejection back to its
identical trace leaf, but never a rejected joint act onto one member.  Exact
leaf rejections only order unlocked local OR, table-value, and nested-writer
alternatives.  A multi-leaf branch is a distinct, still-untested joint
artifact; a branch with a dead end cannot replace a rejected branch, and the
best rejected branch is retained when no untried alternative without a dead
end survives, so the frontier stays visible.  Only a retained writer attempt's
children and visited state are adopted into the caller's tree; trace-wide
caller locks and guard memoization remain shared evidence rather than
writer-local build state.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from itertools import product
from typing import TYPE_CHECKING, Any, Generic, TypeVar

import pyrung.core.analysis.pilot.availability as _availability
import pyrung.core.analysis.pilot.route_judgment as _route_judgment
import pyrung.core.analysis.pilot.trace_constraints as _trace_constraints
import pyrung.core.analysis.pilot.trace_read as _trace_read
from pyrung.core.analysis.pdg import TagRole, resolve_rung
from pyrung.core.analysis.pilot.advance import demand_holds
from pyrung.core.analysis.pilot.navigation_contracts import CrossingFidelity
from pyrung.core.analysis.pilot.static_expressions import (
    _atom_text,
)
from pyrung.core.analysis.pilot.trace_tree import (
    _FORM_TO_OP,
    CounterEdge,
    TraceAction,
    TraceCrossingBranch,
    TraceNode,
    _visit_key,
)
from pyrung.core.analysis.pilot.writer_selection import (
    _UNRESOLVED,
    _can_produce,
    _concrete_written_value,
    _producer_constraints,
    _producer_pins,
    _rank_writers,
    _reverse_writer,
    _sole_write_instr,
    _WriterRank,
)
from pyrung.core.analysis.prove.expr import _eval_expr_from_state
from pyrung.core.analysis.return_guards import return_early_guard_exprs
from pyrung.core.analysis.reverse_semantics import normalize_reverse_result
from pyrung.core.analysis.simplified import (
    And,
    Atom,
    Or,
    _condition_to_expr,
    _negate,
    _sp_to_expr,
)
from pyrung.core.analysis.sp_values import (
    _FLIP_FORM,
    _invert_affine,
    _required_from_atom,
    _values_match,
    _written_value_for_tag,
)
from pyrung.core.condition import FallingEdgeCondition, RisingEdgeCondition
from pyrung.core.crossing import (
    Affine,
    AffineCmp,
    Aggregate,
    Cmp,
    Constraint,
    CrossingContext,
    Eq,
    ReverseResult,
    eq_target,
)
from pyrung.core.expression import ExprCompare
from pyrung.core.instruction.advance import ConditionDemand, constraint_holds
from pyrung.core.instruction.conversions import copy_store_transform
from pyrung.core.relations import relations_for
from pyrung.core.tag import metadata_edits

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph

_TraceChoicePayload = TypeVar("_TraceChoicePayload")


@dataclass(frozen=True)
class _WriterRankReceipt:
    """Reusable state-dependent writer classification for one frozen trace."""

    ranked: tuple[int, ...]
    availability: tuple[tuple[int, _availability._WriterAvailability], ...]
    ranking: tuple[_WriterRank, ...]
    reverses: tuple[tuple[int, ReverseResult], ...]


_WriterRankMemo = dict[tuple[Any, ...], _WriterRankReceipt]


@dataclass(frozen=True)
class _TraceEnv:
    """Invariant context threaded through one backward trace.

    Everything here is constant for the whole trace — only ``tag``/``value`` (or
    ``expr``), ``provenance``, ``_visited``, ``_ancestry`` and ``_depth`` change
    between recursive calls. ``avoid_pred`` excludes alternatives that force
    the avoided condition (``None`` for an unconstrained trace).

    The world-describing subset — ``snapshot`` / ``pdg`` / ``program`` /
    ``steerable`` / ``opaque_loop`` / ``prior`` — is the **read-side seam**: this
    env structurally satisfies :class:`~pyrung.core.analysis.pilot.trace_read.WalkContext`,
    so a read-side capability consuming a ``WalkContext`` takes this ``env``
    directly without depending on the recursion controls.
    """

    snapshot: dict[str, Any]
    pdg: ProgramGraph
    program: Any
    steerable: frozenset[str]
    # Clear-only (ack-cleared momentary) command tags — off-path maintenance levers
    # that ``_rank_writers`` must not treat as a *preferred* init/reset writer gate.
    clear_only: frozenset[str] = frozenset()
    opaque_loop: frozenset[str] = frozenset()
    pipeline_internal_tags: frozenset[str] = frozenset()
    writer_locks: dict[tuple[str, Any], int] | None = None
    or_locks: dict[tuple[str, str], int] | None = None
    prior: _trace_read.DomainPrior | None = None
    avoid_pred: Any = None
    # Exact singleton actions rejected in this executable world. Joint acts are
    # intentionally absent: disproving ``A + B`` does not disprove either member
    # under another co-action context.
    rejected_actions: frozenset[tuple[str, Any]] = frozenset()
    max_depth: int = 15
    # Installed Harness, when tracing on a fork that has one.  Lets the coast
    # disposition attach a harness-linked sensor's *driver* (the input that makes
    # it ramp) as a steerable sibling of the coast leaf.  ``None`` off-fork.
    harness: Any = None
    # Exact executor memory at this read boundary. Trace consumes this receipt
    # only to rule out a currently-spent one-shot writer; it never mutates or
    # reconstructs instruction state.
    execution_memory: Mapping[str, Any] | None = None
    advance_index: Any = None
    # The steps whose needs are being traced right now, by owner and by what they hold. A
    # timer that seals itself in through its own Acc leads back to a step in this set.
    open_steps: frozenset[Any] = frozenset()
    # Per-trace memo for the writer-guard rejection arm (:func:`_writer_guard_verdict`).
    # Pure over the trace-invariant env (frozen snapshot + constant domains), so a
    # verdict is deterministic in ``(rung id, fire-pins, guard route key)`` and can
    # be cached for the whole recursion.  Fresh dict per :func:`_env_for` call.
    guard_memo: dict[Any, str] = field(default_factory=dict)
    # Writer ranking is likewise pure within this frozen read. Alternative
    # branches often revisit the same demand and ancestry after cloning the
    # visited set; retain the classified receipt instead of re-projecting every
    # writer against the same snapshot.
    writer_rank_memo: _WriterRankMemo = field(default_factory=dict)
    # One coherent call-site route per subroutine for this trace.  A subroutine
    # writer can be reached repeatedly through different ancestry/visited
    # contexts; choosing its caller independently at every occurrence unions
    # mutually alternative triggers into one action set (for example normal
    # ModeChangeRequest plus SimulateFirstScan).  The first ranked caller is the
    # route; subsequent occurrences reuse it, matching root writer/OR locks.
    caller_locks: dict[str, int] = field(default_factory=dict)
    # Joint terminal supports rank alternatives only; they never authorize an
    # assignment or reject the temporary detour needed by a retentive target.
    preferred_actions: tuple[tuple[str, Any], ...] = ()
    # The comparisons that the caller asked how() for, by ``Atom._key()``. Only these get
    # a ``!=`` lever from what the tag's writers write (``_written_value_satisfying``).
    goal_atom_keys: frozenset[Any] = frozenset()


def _env_for(
    snapshot: dict[str, Any],
    pdg: ProgramGraph,
    program: Any,
    steerable: frozenset[str],
    *,
    clear_only: frozenset[str] = frozenset(),
    opaque_loop: frozenset[str] = frozenset(),
    pipeline_internal_tags: frozenset[str] = frozenset(),
    route: _trace_read.TraceChoice | None = None,
    writer_locks: dict[tuple[str, Any], int] | None = None,
    or_locks: dict[tuple[str, str], int] | None = None,
    prior: _trace_read.DomainPrior | None = None,
    avoid_pred: Any = None,
    rejected_actions: frozenset[tuple[str, Any]] = frozenset(),
    max_depth: int = 15,
    harness: Any = None,
    execution_memory: Mapping[str, Any] | None = None,
    writer_rank_memo: _WriterRankMemo | None = None,
) -> _TraceEnv:
    """Build a trace env, resolving a ``TraceChoice`` route to its lock maps once."""
    from pyrung.core.analysis.pilot.advance import build_advance_index

    if route is not None:
        writer_locks = route.writer_lock_map()
        or_locks = route.or_lock_map()
    return _TraceEnv(
        snapshot=snapshot,
        pdg=pdg,
        program=program,
        steerable=steerable,
        clear_only=clear_only,
        opaque_loop=opaque_loop,
        pipeline_internal_tags=pipeline_internal_tags,
        writer_locks=writer_locks,
        or_locks=or_locks,
        prior=prior,
        avoid_pred=avoid_pred,
        rejected_actions=rejected_actions,
        max_depth=max_depth,
        harness=harness,
        execution_memory=execution_memory,
        advance_index=build_advance_index(program, harness),
        writer_rank_memo=writer_rank_memo if writer_rank_memo is not None else {},
    )


def _env_from_constraints(
    read: _trace_read.TraceReadConstraints,
    snapshot: dict[str, Any],
    pdg: ProgramGraph,
    program: Any,
    steerable: frozenset[str],
    *,
    writer_locks: dict[tuple[str, Any], int] | None = None,
    or_locks: dict[tuple[str, str], int] | None = None,
    max_depth: int = 15,
    writer_rank_memo: _WriterRankMemo | None = None,
) -> _TraceEnv:
    """Lower a caller-owned trace request to the recursion engine's environment."""

    return _env_for(
        snapshot,
        pdg,
        program,
        steerable,
        clear_only=read.clear_only,
        opaque_loop=read.opaque_loop,
        pipeline_internal_tags=read.pipeline_internal_tags,
        route=read.route,
        writer_locks=writer_locks,
        or_locks=or_locks,
        prior=read.prior,
        avoid_pred=read.avoid_pred,
        rejected_actions=read.rejected_actions,
        max_depth=max_depth,
        harness=read.harness,
        execution_memory=read.execution_memory,
        writer_rank_memo=writer_rank_memo,
    )


def _expr_route_key(expr: Any) -> str:
    return repr(expr)


# ---------------------------------------------------------------------------
# TraceNode — the backward-trace tree
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# trace_back — recursive backward trace
# ---------------------------------------------------------------------------

# Feedback-loop guard: how many *distinct* values of one opaque-loop register
# may be expanded along a single ancestor path before further occurrences are
# treated as a data-flow cycle.  Only tags in ``opaque_loop`` (jump-table
# state registers — see ``detect_opaque_loop``) are guarded; simple direct-copy
# state machines are never cut.  Budget 1 keeps the direct prerequisite chain
# (StateCurrent=6 <- StateRequested=6 <- command) but cuts the cross-state
# wandering (StateCurrent=6 -> ... -> StateCurrent=7 -> ...), emitting a leaf
# so Compass can learn the transition from action observations.
_SAME_TAG_VALUE_BUDGET = 1

# How deep a trace goes along a wire. A wire is a tag that the trace has not yet met on
# its path. At most one rung writes it, and that rung reads at most one tag. Past
# ``max_depth`` only wires continue. See ``_trace_back``.
_CHAIN_DEPTH = 60


def _is_wire(pdg: ProgramGraph, tag: str) -> bool:
    """Return True if *tag* passes one tag on, as a coil that a single contact drives does.

    A wire adds no branch to the trace. Following it far finds the one input at its end
    and no other leaf.
    """
    writers = pdg.writers_of.get(tag, frozenset())
    if len(writers) > 1:
        return False
    for index in writers:
        node = pdg.rung_nodes[index]
        if node.subroutine or len(node.condition_reads | node.data_reads) > 1:
            return False
    return True


def _loop_call_gates(program: Any) -> dict[tuple[str | None, int, tuple[int, ...], str], Any]:
    return _loop_call_gates_as_of(program, metadata_edits())


@functools.lru_cache(maxsize=16)
def _loop_call_gates_as_of(
    program: Any, _edits: int
) -> dict[tuple[str | None, int, tuple[int, ...], str], Any]:
    """Return what a call inside a forloop needs beyond its rung's contacts, per call site.

    The key is ``(caller subroutine, rung index, branch path, callee)``, which is how a
    rung node names its place. The values are the caller map's extra conditions. These
    are each enclosing loop's ``count != 0`` and the body-rung contacts that no iteration
    changes. They hold on every scan that runs the call, decided or not, so the trace
    may ask for them. A rung that also calls the callee outside a loop needs none of
    them.
    """
    from pyrung.core.analysis.simplified import _conditions_list_to_expr, simplify
    from pyrung.core.validation._common import _iter_program_calls

    sites: dict[tuple[str | None, int, tuple[int, ...], str], list[Any]] = {}
    for (
        _scope,
        caller,
        rung_index,
        branch_path,
        _rung,
        callee,
        extra,
        _exact,
    ) in _iter_program_calls(program):
        sites.setdefault((caller, rung_index, branch_path, callee), []).append(extra)
    gates: dict[tuple[str | None, int, tuple[int, ...], str], Any] = {}
    for key, extras in sites.items():
        if all(extras):
            terms = tuple(_conditions_list_to_expr(list(extra)) for extra in extras)
            gates[key] = simplify(terms[0] if len(terms) == 1 else Or(terms))
    return gates


def _expr_satisfied(expr: Any, snapshot: dict[str, Any]) -> bool:
    """Whether *expr* is definitely satisfied in *snapshot*.

    Delegates to the prover's ``_eval_expr_from_state`` which returns
    ``None`` for undecidable terms (rise/fall, missing tags).  Treat
    ``None`` as not-satisfied — conservative for backward tracing.
    """
    return _eval_expr_from_state(expr, snapshot) is True


def target_reached(
    snapshot: Mapping[str, Any],
    target_tag: str,
    target_value: Any,
    target_predicate: Any = None,
) -> bool:
    """Whether the (possibly relational) target holds in *snapshot*.

    A relational target (``A op B``) is judged by evaluating its live predicate
    — the goal is the relation, not a frozen value.  An equality / Bool target
    falls back to ``_values_match`` on ``(target_tag, target_value)``.
    """
    if target_predicate is not None:
        return _eval_expr_from_state(target_predicate, snapshot) is True
    return _values_match(snapshot.get(target_tag), target_value)


def _trace_crossing_branches(
    env: _TraceEnv,
    atom: Atom,
    provenance: tuple[str, ...],
    *,
    visited: set[tuple[str, Any]],
    ancestry: tuple[tuple[str, Any], ...],
    relational_goal: Any,
    depth: int,
) -> tuple[TraceCrossingBranch, ...]:
    """Resolve reverse/proposal branches without dissolving constraint DNF.

    Each crossing branch is a conjunction. A constraint may itself expose
    multiple reactive levers; their Cartesian choices split that conjunction
    into concrete atomic overlays, while sibling crossing branches remain
    independent alternatives. Unsupported or dead conjuncts invalidate only
    their own branch.
    """

    if atom.tag in env.steerable:
        return ()
    if atom.operand_is_tag and (atom.operand_scale != 1 or atom.operand_offset != 0):
        return ()
    op = _FORM_TO_OP.get(atom.form)
    if op is None:
        return ()
    instr = _sole_write_instr(atom.tag, env.pdg, env.program)
    if instr is None:
        return ()

    from pyrung.core.analysis import crossings

    target = Cmp(atom.tag, op, atom.operand, bound_is_tag=atom.operand_is_tag)
    context = CrossingContext(snapshot=env.snapshot)
    reverse = normalize_reverse_result(crossings.reverse(instr, None, target, context))
    proposed = reverse.fallthrough
    if proposed:
        proposal = crossings.propose(instr, None, target, context)
        if proposal.empty:
            return ()
        crossing_branches = proposal.branches
        reason = proposal.reason
        verify_required = proposal.verify_required
        exact: bool | None = None
    else:
        if reverse.contradiction or reverse.trivial:
            return ()
        crossing_branches = reverse.branches
        # Preserve legacy scalar reverse navigation; grouping is required when
        # reverse presents a real DNF or any conjunctive predecessor branch.
        if len(crossing_branches) == 1 and len(crossing_branches[0]) == 1:
            return ()
        reason = "sound reverse crossing"
        exact = reverse.exact
        verify_required = not reverse.exact

    receipts: list[TraceCrossingBranch] = []
    seen_overlays: set[tuple[tuple[str, Any], ...]] = set()
    marker = "; ".join(
        part
        for part in (
            (
                f"crossing proposal: {reason}"
                if proposed and reason
                else "crossing proposal"
                if proposed
                else "inexact reverse crossing"
                if not exact
                else ""
            ),
            "verification required" if verify_required else "",
        )
        if part
    )

    for crossing_branch in crossing_branches:
        choices_by_constraint: list[tuple[tuple[TraceNode, ...], ...]] = []
        supported = True
        for constraint in crossing_branch:
            if constraint_holds(constraint, env.snapshot) is True:
                continue
            req = _trace_constraints._constraint_atom(constraint)
            if req is None:
                supported = False
                break
            concrete = _trace_constraints._atom_target(req, env.snapshot)
            if concrete is not None:
                tag, value = concrete
                child = _trace_back(
                    env,
                    tag,
                    value,
                    _visited=set(visited),
                    _ancestry=ancestry,
                    _depth=depth + 1,
                )
                if not child.is_steerable or child.children or child.pulse:
                    supported = False
                    break
                if not child.provenance:
                    child.provenance = provenance
                choices_by_constraint.append(((child,),))
                continue
            if req.form not in ("lt", "le", "gt", "ge", "ne"):
                supported = False
                break
            levers = _trace_constraints._inequality_levers(
                req,
                env.snapshot,
                env.steerable,
                env.pdg,
                env.prior,
                env.program,
            )
            alternatives: list[tuple[TraceNode, ...]] = []
            for lever in levers:
                child = _trace_back(
                    env,
                    lever.tag,
                    lever.value,
                    _visited=set(visited),
                    _ancestry=ancestry,
                    _preserve_predicate=relational_goal,
                    _depth=depth + 1,
                )
                if not child.is_steerable or child.children or child.pulse:
                    continue
                if not child.provenance:
                    child.provenance = provenance
                child.lever = lever.label
                child.heuristic = lever.heuristic or verify_required
                child.note = "; ".join(part for part in (lever.note, marker) if part)
                alternatives.append((child,))
            if not alternatives:
                supported = False
                break
            choices_by_constraint.append(tuple(alternatives))
        if not supported:
            continue

        selections = product(*choices_by_constraint) if choices_by_constraint else ((),)
        for selection in selections:
            nodes = tuple(node for choice in selection for node in choice)
            if not nodes or not _route_judgment.route_has_no_dead_end(list(nodes)):
                continue
            details: list[TraceAction] = []
            by_tag: dict[str, Any] = {}
            conflict = False
            for node in nodes:
                for detail in node.ordered_action_details():
                    prior_value = by_tag.get(detail.tag, _UNRESOLVED)
                    if prior_value is not _UNRESOLVED and not _values_match(
                        prior_value, detail.value
                    ):
                        conflict = True
                        break
                    by_tag[detail.tag] = detail.value
                    if detail.pair not in {existing.pair for existing in details}:
                        details.append(
                            replace(
                                detail,
                                heuristic=detail.heuristic or verify_required,
                                note="; ".join(part for part in (detail.note, marker) if part),
                            )
                        )
                if conflict:
                    break
            details.sort(key=lambda detail: (detail.tag, repr(detail.value)))
            pairs = tuple(detail.pair for detail in details)
            if conflict or not pairs or pairs in seen_overlays:
                continue
            seen_overlays.add(pairs)
            receipts.append(
                TraceCrossingBranch(
                    actions=tuple(details),
                    fidelity=CrossingFidelity(
                        constraints=tuple(crossing_branch),
                        reason=reason,
                        verify_required=verify_required,
                        exact=exact,
                        proposed=proposed,
                    ),
                )
            )
    return tuple(receipts)


def _trace_frozen_crossing_branches(
    env: _TraceEnv,
    atom: Atom,
    provenance: tuple[str, ...],
    *,
    visited: set[tuple[str, Any]],
    ancestry: tuple[tuple[str, Any], ...],
    relational_goal: Any,
    depth: int,
) -> tuple[TraceCrossingBranch, ...]:
    """Try grouped crossings after freezing each side of a tag-bound compare."""

    if not atom.operand_is_tag or atom.form not in _FLIP_FORM or atom.operand_scale == 0:
        return ()
    variants: list[Atom] = []
    raw_right = env.snapshot.get(atom.operand)
    try:
        right_now = (
            atom.operand_scale * raw_right + atom.operand_offset if raw_right is not None else None
        )
    except TypeError:
        right_now = None
    if isinstance(right_now, (int, float)) and not isinstance(right_now, bool):
        variants.append(Atom(atom.tag, atom.form, right_now))
    left_now = env.snapshot.get(atom.tag)
    if isinstance(left_now, (int, float)) and not isinstance(left_now, bool):
        right_form = _FLIP_FORM[atom.form] if atom.operand_scale > 0 else atom.form
        variants.append(
            Atom(
                atom.operand,
                right_form,
                (left_now - atom.operand_offset) / atom.operand_scale,
            )
        )

    receipts: list[TraceCrossingBranch] = []
    original = _atom_text(atom)
    for variant in variants:
        for branch in _trace_crossing_branches(
            env,
            variant,
            provenance,
            visited=visited,
            ancestry=ancestry,
            relational_goal=relational_goal,
            depth=depth,
        ):
            actions = tuple(
                replace(
                    action,
                    note="; ".join(
                        part
                        for part in (
                            action.note,
                            f"reactive frozen-side candidate to satisfy {original}",
                        )
                        if part
                    ),
                )
                for action in branch.actions
            )
            receipt = replace(branch, actions=actions)
            if receipt.pairs not in {existing.pairs for existing in receipts}:
                receipts.append(receipt)
    return tuple(receipts)


def _mark_pulse(nodes: list[TraceNode]) -> None:
    for node in nodes:
        if node.is_steerable:
            node.pulse = True
        _mark_pulse(node.children)


def _has_steerable(node: TraceNode) -> bool:
    return node.is_steerable or any(_has_steerable(child) for child in node.children)


def _mark_pulse_last_conjunct(nodes: list[TraceNode]) -> None:
    """Pulse one conjunct of a counter's count demand, and hold the others.

    A counter counts the rising edges of its whole input. Its memory changes only on
    the scans that it runs, so pulsing every conjunct in phase can defeat it. For
    example, a ``forloop`` guard that is pulsed off skips the body, so the counter never
    sees its input fall. The last conjunct with a steerable leaf is the one nearest the
    instruction. That conjunct pulses, and the conjuncts before it hold their value.
    Other owners' pulse demands (drum events, shift clocks, edge-reset pins) pulse every
    steerable leaf, as they did before counters counted edges.

    Within the pulsed conjunct, the leaves must toggle in phase. Each pulsed leaf flips
    every scan from its current value. Leaves that are still away from their needed
    value and leaves that are already at it would never all agree on one scan. An
    example is a seal-in's ``Start`` pulsed against its already-off ``Stop``. So when
    the conjunct has leaves still to move, only those leaves pulse. A conjunct that is
    already fully on (every leaf satisfied, retained) pulses all its leaves.
    """
    for node in reversed(nodes):
        leaves = _pulsable_leaves(node)
        if leaves:
            unsatisfied = [leaf for leaf in leaves if not leaf.satisfied]
            for leaf in unsatisfied or leaves:
                leaf.pulse = True
            return


def _pulsable_leaves(node: TraceNode) -> list[TraceNode]:
    """Return the steerable leaves that drive *node* within the scan.

    A self-advancing frontier, such as a timer that feeds the counter's input, makes its
    own edges. The steerable leaves beneath it are that timer's holds, and pulsing them
    would only restart it.
    """
    if node.advance is not None or any(child.advance is not None for child in node.children):
        return []
    leaves = [node] if node.is_steerable else []
    for child in node.children:
        leaves.extend(_pulsable_leaves(child))
    return leaves


def _needs_prior_program_stage(node: TraceNode, env: _TraceEnv) -> bool:
    """Return True if this demand first needs persistent program state to move."""

    if node.writer_rung is not None:
        rung = env.pdg.rung_nodes[node.writer_rung]
        if (
            node.tag in rung.all_writes
            and node.tag not in rung.ote_writes
            and (rung.condition_reads or node.tag in rung.data_reads)
        ):
            return True
    return any(_needs_prior_program_stage(child, env) for child in node.children)


def _trace_demand(
    env: _TraceEnv,
    demand: Any,
    *,
    pulse: bool,
    provenance: tuple[str, ...],
    depth: int,
    retain_satisfied: bool,
    counts_edges: bool = False,
) -> list[TraceNode]:
    """Resolve one profile condition through the ordinary trace machinery.

    *counts_edges* is True when the demand is a counter's pulse demand, which is a count
    input or an edge on its reset pin. A counter counts the rising edges of its input,
    so an input that is already on is no count. Its steerable leaves stay actions, to be
    pulsed off and on again, and only the conjunct nearest the counter pulses
    (:func:`_mark_pulse_last_conjunct`). When program state carries the input instead (a
    coil, a latch), the caller moves it with :func:`_counter_input_cycle`.
    """

    if demand is None or demand.condition is None:
        return []
    expression = _condition_to_expr(demand.condition)
    if not demand.value:
        expression = _negate(expression)
    return _trace_demand_expression(
        env,
        expression,
        pulse=pulse,
        provenance=provenance,
        depth=depth,
        retain_satisfied=retain_satisfied,
        counts_edges=counts_edges,
    )


def _trace_demand_expression(
    env: _TraceEnv,
    expression: Any,
    *,
    pulse: bool,
    provenance: tuple[str, ...],
    depth: int,
    retain_satisfied: bool,
    counts_edges: bool = False,
) -> list[TraceNode]:
    """Do the work of :func:`_trace_demand` for a demand expression that is already lowered."""

    nodes = _trace_expression(
        env,
        expression,
        "",
        provenance=provenance,
        _visited=set(),
        _depth=depth,
    )

    def _retain_satisfied_steerables(node: TraceNode) -> None:
        # A profile hold is a requirement for the whole lifetime, not only a value check.
        # Keep an input that is already true in the action details, so that PILOT can
        # renew its scoped rung after the previous boundary expires.
        if node.satisfied and node.tag in env.steerable:
            node.is_steerable = True
        for child in node.children:
            _retain_satisfied_steerables(child)

    if retain_satisfied or counts_edges:
        for node in nodes:
            _retain_satisfied_steerables(node)
    for node in nodes:
        if (
            not node.satisfied
            and not node.is_steerable
            and (
                node.tag in env.opaque_loop
                or node.tag in env.pipeline_internal_tags
                or _needs_prior_program_stage(node, env)
            )
        ):
            # First move an owned state or pipeline register into the condition that
            # the instruction needs. The command that establishes that state is not
            # itself a level hold for the later timer or counter coast.
            node.data_flow = "enable"
    if pulse and counts_edges:
        _mark_pulse_last_conjunct(nodes)
    elif pulse:
        _mark_pulse(nodes)
    return nodes


def _edges_as_levels(expr: Any) -> Any:
    """Return *expr* with each ``rise(X)``/``fall(X)`` replaced by the level ``X``/``~X``.

    A counter counts the rising edges of its input, and ``rise(X)`` rises exactly when
    ``X`` does. So for counting, the edge contact is the same as its level.
    """

    if isinstance(expr, Atom) and expr.form in ("rise", "fall"):
        return Atom(expr.tag, "xic" if expr.form == "rise" else "xio")
    if isinstance(expr, And):
        return And(tuple(_edges_as_levels(term) for term in expr.terms))
    if isinstance(expr, Or):
        return Or(tuple(_edges_as_levels(term) for term in expr.terms))
    return expr


def _resets_off(owner: Any, step: Any, counts_edges: bool) -> tuple[ConditionDemand, ...]:
    """Return the level inputs that must stay off, or the step loses what it adds to Acc.

    A counter's generated code counts only under the ``else`` of its reset, and a retentive
    timer times only there. So while the owner advances, the reset is one more hold. An
    edge reset (``rise(R)``) is off on every scan except the one where it rises, so it adds
    no hold.
    """

    instruction = owner.instruction
    if counts_edges and step.pulse is not None:
        pulsed = next(
            (
                field
                for field in type(instruction)._conditions
                if getattr(instruction, field, None) is step.pulse.condition
            ),
            None,
        )
        relations = relations_for(instruction)
        levels = None if relations is None or pulsed is None else relations.count_holds(pulsed)
        controls = [ConditionDemand(getattr(instruction, f), value) for f, value in levels or ()]
    elif step.pulse is None:
        held = [demand.condition for demand in step.holds]
        controls = [
            control
            for control in owner.profile.completion_controls or ()
            if not control.value and not any(control.condition is own for own in held)
        ]
    else:
        controls = []
    return tuple(
        control
        for control in controls
        if not isinstance(control.condition, (RisingEdgeCondition, FallingEdgeCondition))
    )


def _counter_phase_support(env: _TraceEnv, nodes: list[TraceNode]) -> frozenset[str]:
    """Return the tags that one phase of a counter input's cycle sets or depends on.

    These are every tag that the phase traces. For a program-owned tag (a coil, a latch)
    they also include everything upstream of it, because a leaf there may be what holds
    the tag in place.
    """

    tags: set[str] = set()
    for root in nodes:
        for node in root.iter_nodes():
            tags.add(node.tag)
            if node.tag not in env.steerable:
                tags.update(env.pdg.upstream_slice(node.tag))
    return frozenset(tags)


def _counter_phase_blockers(
    env: _TraceEnv,
    owner: Any,
    holds: tuple[ConditionDemand, ...],
    phase: list[TraceNode],
    provenance: tuple[str, ...],
    depth: int,
) -> list[TraceNode] | None:
    """Return the unmet holds of a counter for one phase of its input.

    *phase* is the input's trace for that phase, either on or off. The holds are the
    level reset pin off and the subroutine's call gate on. This function reads them on
    the snapshot as it stands once *phase* lands. An act that itself turns the reset on
    is therefore seen to break the hold. One example is a button that latches the input
    and also drives the reset. A broken hold may only be met through leaves outside the
    phase's support. Return ``None`` when a hold cannot be met that way. In that phase
    the counter never counts, or its count is cleared.
    """

    support = _counter_phase_support(env, phase)

    def _at(snapshot: dict[str, Any]) -> _TraceEnv:
        return replace(
            env,
            snapshot=snapshot,
            steerable=env.steerable - support,
            guard_memo={},
            writer_rank_memo={},
            caller_locks=dict(env.caller_locks),
        )

    def _trace(phase_env: _TraceEnv, demand: ConditionDemand) -> list[TraceNode]:
        return _trace_demand(
            phase_env,
            demand,
            pulse=False,
            provenance=provenance,
            depth=depth + 1,
            retain_satisfied=False,
        )

    snapshot = _route_judgment._route_overlay(phase, env.snapshot)
    phase_env = _at(snapshot)
    for demand in holds:
        # The overlay sets only what the phase traces. If the phase energizes a coil that
        # carries the reset (``rung(Start, M): out(Rc)``), the reset still reads off on the
        # overlay. When everything that breaks the hold is already met, the hold
        # breaks as the phase lands.
        breaking = _trace(phase_env, ConditionDemand(demand.condition, not demand.value))
        if any(not node.satisfied for node in breaking) and all(
            leaf.satisfied for node in breaking for leaf in node.leaves()
        ):
            snapshot = _route_judgment._route_overlay(breaking, snapshot)
            phase_env = _at(snapshot)

    def _unmet(nodes: list[TraceNode]) -> list[TraceNode]:
        # A node whose every leaf is met settles on its own as the phase lands. An example
        # is a coil whose rung the phase already turns off.
        return [
            node
            for node in nodes
            if not node.satisfied and any(not leaf.satisfied for leaf in node.leaves())
        ]

    blockers = _unmet(_owner_call_gate_nodes(phase_env, owner, provenance, depth)[0])
    for demand in holds:
        blockers.extend(_unmet(_trace(phase_env, demand)))
    if not all(_has_steerable(node) for node in blockers) or not (
        _route_judgment.route_has_no_dead_end(blockers)
    ):
        return None
    return blockers


def _down_edge_cancels(
    env: _TraceEnv,
    owner: Any,
    on_phase: list[TraceNode],
    off_phase: list[TraceNode],
    needs_off: bool,
) -> bool:
    """Return True if an up counter's down input rises once per cycle of its up input.

    An up edge and a down edge cancel. A down input that follows the up input
    (``count_up(C, 3).down(Y)`` on input ``Y``) takes back every count. A down input that
    mirrors the up input (``down(~Y)``) takes back the count at each release.
    """

    relations = relations_for(owner.instruction)
    opposing = None if relations is None else relations.opposing_count_field
    if opposing is None:
        return False
    down = getattr(owner.instruction, opposing)
    level = _edges_as_levels(_condition_to_expr(down))
    on = _eval_expr_from_state(level, _route_judgment._route_overlay(on_phase, env.snapshot))
    off = _eval_expr_from_state(level, _route_judgment._route_overlay(off_phase, env.snapshot))
    return (on is True and off is False) or (needs_off and on is False and off is True)


@dataclass(frozen=True)
class _CounterCycle:
    """How the next count of a counter can come from this read.

    ``transition`` is a one-shot act on a program-owned input. ``holds`` replaces the
    reset-pin holds of an ordinary pulse frontier. ``futile`` says why no cycle of the
    input can count. If all three are empty, the ordinary pulse frontier is unchanged.
    """

    transition: TraceNode | None = None
    holds: tuple[TraceNode, ...] | None = None
    futile: str | None = None


def _counter_input_cycle(
    env: _TraceEnv,
    owner: Any,
    constraint: Eq | Cmp | AffineCmp,
    demand: Any,
    holds: tuple[ConditionDemand, ...],
    pulse_nodes: list[TraceNode],
    provenance: tuple[str, ...],
    depth: int,
) -> _CounterCycle:
    """Read how a counter's input is cycled for its next count.

    A counter counts the rising edges of its input, so holding the input never advances
    the counter. Each count is one off-to-on transition of the input. Program-owned
    state may carry the input, such as an internal coil or a latched or sealed-in bit.
    Then that transition is not a pulse of a steerable leaf. It is an ordinary one-shot
    demand on the input itself:

    - the input is already on and no steerable leaf of it can be pulsed: no
      count can come until it falls, so release it (trace its negation);
    - the input is off and first needs a persistent program stage (a latch)
      established: establish it once.  The count lands as it comes on.

    Neither transition owns a counter lifetime, so there is no hold until Done. After a
    transition lands, a fresh read traces the next transition. A latched driver is
    therefore cycled off and on once per count. Otherwise a steerable leaf of the input
    is pulsed, as before.

    Either way, the counter's holds must stay met through both phases of the cycle. The
    holds are the level reset pin off and the subroutine's call gate on. They must hold
    through the on phase, or the count is lost. They must hold through the off phase, or
    the reset clears the count already made. Each phase is checked on the snapshot where
    it lands (:func:`_counter_phase_blockers`). An unmet hold rides the transition act as
    a blocker, or is held while pulsing. A transition with blockers is marked as
    establishing program state, as a latch input already is. An establishing action is
    the sole bearing and defers the others, which would leave the blockers behind for
    good. If no leaf outside the phase can meet a hold, the cycle is futile. The read
    says so, instead of offering an act that would repeat forever. It says the same for
    an up counter whose down input rises once per cycle (:func:`_down_edge_cancels`).
    The off phase is not needed when the input is off and one count is all that remains.

    The check is static. It sees what the phase traces and the coils that the phase
    energizes. It does not see a reset that a timer or an edge sets later. The
    transition therefore carries its :class:`CounterEdge`, and verification rejects a
    step under it that raises the input without counting.
    """

    if demand is None or demand.condition is None:
        return _CounterCycle()
    level = _edges_as_levels(_condition_to_expr(demand.condition))
    if not demand.value:
        level = _negate(level)
    input_on = _expr_satisfied(level, env.snapshot)
    pulsable = any(_pulsable_leaves(node) for node in pulse_nodes)
    if input_on and not pulsable:
        mode = "release"
    elif not input_on and any(
        node.data_flow == "enable" and not node.satisfied for node in pulse_nodes
    ):
        mode = "establish"
    elif pulsable:
        mode = "pulse"
    else:
        return _CounterCycle()

    def _phase(expression: Any) -> list[TraceNode]:
        return _trace_demand_expression(
            env,
            expression,
            pulse=False,
            provenance=provenance,
            depth=depth + 1,
            retain_satisfied=False,
        )

    on_phase = _phase(level)
    off_phase = _phase(_negate(level))
    remaining = (
        owner.profile.linear.distance(constraint, env.snapshot)
        if owner.profile.linear is not None
        else None
    )
    needs_off = input_on or remaining is None or remaining > 1
    on_blockers = _counter_phase_blockers(env, owner, holds, on_phase, provenance, depth)
    off_blockers = (
        _counter_phase_blockers(env, owner, holds, off_phase, provenance, depth)
        if needs_off
        else []
    )
    if on_blockers is None or off_blockers is None:
        return _CounterCycle(
            futile="counter input cannot cycle with its holds met: no count can land"
        )
    if _down_edge_cancels(env, owner, on_phase, off_phase, needs_off):
        return _CounterCycle(
            futile="counter's down input cycles with its up input: the counts cancel"
        )
    if mode == "pulse":
        if not on_blockers and not off_blockers:
            return _CounterCycle()
        merged: dict[Any, TraceNode] = {}
        for node in (*on_blockers, *off_blockers):
            merged.setdefault(_visit_key(node.tag, node.value), node)
        return _CounterCycle(holds=tuple(merged.values()))
    if mode == "release":
        nodes, blockers = off_phase, off_blockers
        note = "counter input already on: release it before the next rising edge"
    else:
        nodes, blockers = on_phase, on_blockers
        note = "counter input needs program state: establish it for one rising edge"
    if not any(_has_steerable(node) for node in nodes):
        # No steerable leaf can move the input, so keep the ordinary frontier.
        return _CounterCycle()
    target_atom = _trace_constraints._constraint_atom(constraint)
    return _CounterCycle(
        transition=TraceNode(
            tag=constraint.tag,
            value=(target_atom.operand if target_atom is not None else constraint),
            provenance=provenance,
            relational=isinstance(constraint, (Cmp, AffineCmp)),
            predicate=target_atom,
            children=[*blockers, *nodes],
            data_flow="enable" if blockers else None,
            note=note,
            counter_edge=(
                CounterEdge(
                    owner.profile.accumulator.name,
                    owner.profile.linear.direction,
                    level,
                )
                if owner.profile.accumulator is not None and owner.profile.linear is not None
                else None
            ),
        )
    )


@dataclass(frozen=True)
class _CallGateTrace:
    """One main-program call site and the prerequisites that enable it."""

    caller_index: int
    nodes: tuple[TraceNode, ...]


def _with_main_end_guards(env: _TraceEnv, caller: Any, gate: Any) -> Any:
    """Return *gate* with the guards of the ``end_early()`` rungs above a main-program call.

    A call below an ``end_early()`` runs only on the scans that the end does not stop.
    """
    if caller.subroutine is not None:
        return gate
    guards = list(return_early_guard_exprs(env.program, caller))
    if not guards:
        return gate
    if gate is not None:
        guards.append(gate)
    return guards[0] if len(guards) == 1 else And(tuple(guards))


def _call_gate(env: _TraceEnv, caller: Any, subroutine: str) -> Any:
    """Return what *caller* needs on a scan before it calls *subroutine*, or None for nothing."""
    rung = resolve_rung(env.program, caller)
    sp = rung.sp_tree() if rung is not None else None
    gate = _sp_to_expr(sp) if sp is not None else None
    loop_gate = _loop_call_gates(env.program).get(
        (caller.subroutine, caller.rung_index, caller.branch_path, subroutine)
    )
    if loop_gate is not None:
        gate = loop_gate if gate is None else And((gate, loop_gate))
    return _with_main_end_guards(env, caller, gate)


def _select_call_gate(
    env: _TraceEnv,
    subroutine: str,
    call_gates: list[_CallGateTrace],
) -> _CallGateTrace | None:
    """Return one coherent call site for a subroutine that this trace uses."""

    if not call_gates:
        return None

    locked_caller = env.caller_locks.get(subroutine)
    if locked_caller is not None:
        return next(
            (call_gate for call_gate in call_gates if call_gate.caller_index == locked_caller),
            None,
        )

    alternatives: list[_TraceAlternative[_CallGateTrace]] = []
    for call_gate in call_gates:
        nodes = list(call_gate.nodes)
        has_no_dead_end = _route_judgment.route_has_no_dead_end(nodes)
        alternatives.append(
            _trace_alternative(
                choice=call_gate,
                nodes=nodes,
                rank=(
                    0 if has_no_dead_end else 1,
                    *_route_judgment.trace_score(nodes, env.pdg),
                ),
                env=env,
            )
        )

    selection = _select_trace_alternative(
        tuple(alternatives),
        replace_rejected_choice=False,
    )
    alternative = selection.chosen or selection.blocked_alternative
    if alternative is None:
        return None
    env.caller_locks.setdefault(subroutine, alternative.choice.caller_index)
    return alternative.choice


def _owner_rung(env: _TraceEnv, owner: Any) -> int | None:
    """Return the index of the rung that runs an advance owner's instruction."""

    if owner.instruction is None:
        return None
    for index, rung_node in enumerate(env.pdg.rung_nodes):
        rung = resolve_rung(env.program, rung_node)
        if rung is not None and any(
            instruction is owner.instruction for instruction in getattr(rung, "_instructions", ())
        ):
            return index
    return None


def _owner_call_gate_nodes(
    env: _TraceEnv,
    owner: Any,
    provenance: tuple[str, ...],
    depth: int,
) -> tuple[list[TraceNode], bool]:
    """Trace what an advance owner's rung needs before it runs at all.

    An early return or end above the rung must not fire. A rung in a subroutine also needs
    its call. The second value is False when one of these needs traces to nothing.
    """

    rung_index = _owner_rung(env, owner)
    if rung_index is None:
        return [], True
    rung_node = env.pdg.rung_nodes[rung_index]
    guard_nodes: list[TraceNode] = []
    all_read = True
    for guard in return_early_guard_exprs(env.program, rung_node):
        if not _expr_satisfied(guard, env.snapshot):
            nodes = _trace_expression(
                env, guard, "", provenance=provenance, _visited=set(), _depth=depth + 1
            )
            all_read = all_read and bool(nodes)
            guard_nodes.extend(nodes)
    subroutine = rung_node.subroutine
    if subroutine is None:
        return guard_nodes, all_read

    call_gates: list[_CallGateTrace] = []
    for caller_index, caller in enumerate(env.pdg.rung_nodes):
        if subroutine not in caller.calls:
            continue
        expression = _call_gate(env, caller, subroutine)
        if expression is None or _expr_satisfied(expression, env.snapshot):
            return guard_nodes, all_read
        call_gates.append(
            _CallGateTrace(
                caller_index=caller_index,
                nodes=tuple(
                    _trace_expression(
                        env,
                        expression,
                        "",
                        provenance=provenance,
                        _visited=set(),
                        _depth=depth + 1,
                    )
                ),
            )
        )
    selected = _select_call_gate(env, subroutine, call_gates)
    if selected is None:
        return guard_nodes, all_read
    return [*guard_nodes, *selected.nodes], all_read and bool(selected.nodes)


def _advance_frontier(
    env: _TraceEnv,
    constraint: Constraint,
    provenance: tuple[str, ...],
    *,
    depth: int,
) -> TraceNode | None:
    """Return the one generic frontier for an instruction-owned channel."""

    if not isinstance(constraint, (Eq, Cmp, AffineCmp)):
        return None
    owner = env.advance_index.resolve(constraint.tag)
    if owner is None:
        conflict = env.advance_index.conflict_message(constraint.tag)
        if conflict is None:
            return None
        return TraceNode(
            tag=constraint.tag,
            value=getattr(constraint, "bound", None),
            provenance=provenance,
            note=conflict,
        )

    step = owner.profile.plan(constraint, env.snapshot)
    if step is None:
        return None
    accumulator = owner.profile.accumulator
    linear = owner.profile.linear is not None
    stage_boundary = not linear
    relations = relations_for(owner.instruction)
    counts_edges = relations is not None and relations.counts_on_rise
    resets_off = _resets_off(owner, step, counts_edges)
    holds = (*step.holds, *resets_off)
    if counts_edges and step.at_once and step.pulse is not None and resets_off:
        # Acc is already at the preset. The counter sets Done on the next scan that its reset
        # is off, so no count is missing.
        step = replace(step, pulse=None)
    demands = (*holds, step.pulse)
    step_key = (id(owner), tuple((id(d.condition), d.value) for d in demands if d is not None))
    if step_key in env.open_steps:
        return TraceNode(
            tag=constraint.tag,
            value=getattr(constraint, "bound", True),
            provenance=provenance,
            unmeetable=True,
            note=f"{constraint.tag} needs itself",
        )
    env = replace(env, open_steps=env.open_steps | {step_key})
    atom = _trace_constraints._constraint_atom(step.until)
    boundary = TraceNode(
        tag=step.until.tag,
        value=(atom.operand if atom is not None else step.until),
        satisfied=constraint_holds(step.until, env.snapshot) is True,
        provenance=provenance,
        relational=isinstance(step.until, (Cmp, AffineCmp)) and stage_boundary,
        predicate=atom if stage_boundary else None,
        advance=step,
        owner_boundary=(
            (constraint.tag, constraint.bound)
            if isinstance(constraint, Cmp) and not constraint.bound_is_tag
            else (constraint.tag, next(iter(constraint.values)))
            if isinstance(constraint, Eq) and len(constraint.values) == 1
            else None
        ),
        owner_condition=constraint,
        stage_boundary=stage_boundary,
        linear_boundary=not stage_boundary,
    )
    gate_nodes, all_read = _owner_call_gate_nodes(env, owner, provenance, depth)
    running_linear = linear and step.progress is not None
    demand_nodes: list[TraceNode] = []
    enable_nodes: list[TraceNode] = []
    for demand in holds:
        if running_linear and demand_holds(demand, env.snapshot):
            continue
        nodes = _trace_demand(
            env,
            demand,
            pulse=False,
            provenance=provenance,
            depth=depth + 1,
            retain_satisfied=not linear,
        )
        if not nodes and not demand_holds(demand, env.snapshot):
            all_read = False
        demand_nodes.extend(nodes)
        if demand not in resets_off:
            enable_nodes.extend(nodes)
    if step.pulse is not None:
        pulse_nodes = _trace_demand(
            env,
            step.pulse,
            pulse=True,
            provenance=provenance,
            depth=depth + 1,
            retain_satisfied=not linear,
            counts_edges=counts_edges,
        )
        if counts_edges:
            cycle = _counter_input_cycle(
                env,
                owner,
                constraint,
                step.pulse,
                holds,
                pulse_nodes,
                provenance,
                depth,
            )
            if cycle.transition is not None:
                return cycle.transition
            if cycle.futile is not None:
                target_atom = _trace_constraints._constraint_atom(constraint)
                return TraceNode(
                    tag=constraint.tag,
                    value=(target_atom.operand if target_atom is not None else None),
                    provenance=provenance,
                    note=cycle.futile,
                )
            if cycle.holds is not None:
                # These are the holds as they must stand through the cycle. They are met
                # through leaves that the pulse does not move.
                demand_nodes = list(cycle.holds)
        all_read = all_read and bool(pulse_nodes)
        demand_nodes.extend(pulse_nodes)
    establish_nodes = [
        node
        for node in (*gate_nodes, *demand_nodes)
        if node.data_flow == "enable" and not node.satisfied
    ]
    needs = [*gate_nodes, *demand_nodes]
    writers = env.pdg.writers_of.get(constraint.tag, frozenset())
    no_dead_end = _route_judgment.route_has_no_dead_end(needs)
    asks_for_act = any(
        not leaf.satisfied
        and (leaf.tag in env.steerable or env.pdg.tag_roles.get(leaf.tag) == TagRole.INPUT)
        for node in needs
        for leaf in node.leaves()
    )
    if (
        linear
        and accumulator is not None
        and step.until.tag == accumulator.name
        and owner.instruction is not None
        and not (counts_edges and step.pulse is not None)
    ):
        acc_goal = constraint.tag == accumulator.name
        if no_dead_end and not asks_for_act and (acc_goal or establish_nodes):
            # Everything is met, or the program meets it by itself. Only the wait is left.
            return boundary
        if acc_goal and not no_dead_end:
            if step.at_once:
                # Acc has to go back to 0, and a wait does not bring it there.
                return None
            # The trace finds nothing that gives one of the needs, but the program may.
            boundary.unmeetable = True
            boundary.note = f"no input that the trace found starts {constraint.tag}"
            return boundary
    if (
        owner.profile.done is not None
        and constraint.tag == owner.profile.done.name
        and writers
        and any(node in establish_nodes for node in (*gate_nodes, *enable_nodes))
    ):
        # The rung waits for an earlier program stage. The ordinary writer trace of Done reads
        # the same conditions, and it knows what this trace has already visited. It does not
        # read the reset, so a reset that needs a stage stays here.
        return None
    if len(writers) > 1 and not no_dead_end:
        # Another rung may write the value that this instruction cannot get to.
        return None
    target_atom = _trace_constraints._constraint_atom(constraint)
    result = TraceNode(
        tag=constraint.tag,
        value=(target_atom.operand if target_atom is not None else constraint),
        provenance=provenance,
        relational=isinstance(constraint, (Cmp, AffineCmp)),
        predicate=target_atom,
        children=[boundary, *needs],
        note=(
            "" if all_read else f"{constraint.tag} needs a condition that the trace cannot follow"
        ),
    )
    # When the owner is moving and nothing else is needed, the next scans do the rest.
    moving = step.progress is not None and not needs and all_read
    # A channel that the program does not write is a plant timer that the harness
    # synthesized. It has no rung, so its wait stays beside its needs.
    if moving or not writers or not (establish_nodes or step.at_once):
        return result
    # The wait itself starts on a later read. Show only the nearer transition, as the trace of
    # any other rung does.
    if step.pulse is None:
        # The holds stay met together, so none of them is a stage before the others.
        for node in demand_nodes:
            if node.data_flow == "enable":
                node.data_flow = None
    nearer = result
    if step.at_once and step.until is not constraint:
        nearer = TraceNode(tag=boundary.tag, value=boundary.value, provenance=provenance)
        result.children = [nearer]
    nearer.children = [*demand_nodes, *gate_nodes]
    nearer.writer_rung = _owner_rung(env, owner)
    nearer.holds_own_conditions = bool(step.holds) and step.pulse is None
    return result


def _writer_holds_its_conditions(env: _TraceEnv, rung: Any, tag: str, value: Any) -> bool:
    """Return True if this writer is the owner that reaches ``tag == value`` by holding its rung.

    A timer's Done is an example. Its profile says to hold, and the conditions of its
    rung are what it holds. The writer trace reads such a rung when one of the conditions
    waits for an earlier program stage, or when more than one rung writes the tag. The act
    must then last until the Done, not until the first boundary nested under it.
    """
    owner = env.advance_index.resolve(tag)
    if owner is None or owner.instruction is None:
        return False
    if not any(instruction is owner.instruction for instruction in rung._instructions):
        return False
    step = owner.profile.plan(Eq(tag, frozenset((value,))), env.snapshot)
    return step is not None and bool(step.holds) and step.pulse is None


def trace_target(
    target: Any,
    snapshot: dict[str, Any],
    pdg: ProgramGraph,
    program: Any,
    steerable: frozenset[str],
    *,
    constraints: _trace_read.TraceReadConstraints | None = None,
) -> TraceNode:
    """Read an entire objective and retain all of its conjunctive terminal demands."""
    if target.members:
        from pyrung.core.analysis.pilot.multitarget import input_preferences

        read = constraints or _trace_read.TraceReadConstraints()
        env = _env_from_constraints(read, snapshot, pdg, program, steerable, max_depth=15)
        env = replace(
            env,
            preferred_actions=input_preferences(target.members, program, steerable),
            goal_atom_keys=frozenset(
                member.predicate._key()
                for member in target.members
                if isinstance(member.predicate, Atom)
            ),
        )
        children = _trace_expression(env, target.predicate, target.tag, _visited=set(), _depth=0)
        root = TraceNode(
            tag=target.tag,
            value=True,
            predicate=target.predicate,
            satisfied=target_reached(snapshot, target.tag, target.value, target.predicate),
            children=children,
            goal_group=True,
        )
        _reconcile_relational(root, snapshot)
        return root
    if target.predicate is not None:
        return trace_relational(
            target.predicate, snapshot, pdg, program, steerable, constraints=constraints
        )
    return trace_back(
        target.tag, target.value, snapshot, pdg, program, steerable, constraints=constraints
    )


def trace_relational(
    predicate: Atom,
    snapshot: dict[str, Any],
    pdg: ProgramGraph,
    program: Any,
    steerable: frozenset[str],
    *,
    clear_only: frozenset[str] = frozenset(),
    opaque_loop: frozenset[str] = frozenset(),
    pipeline_internal_tags: frozenset[str] = frozenset(),
    route: _trace_read.TraceChoice | None = None,
    prior: _trace_read.DomainPrior | None = None,
    avoid_pred: Any = None,
    rejected_actions: frozenset[tuple[str, Any]] = frozenset(),
    max_depth: int = 15,
    harness: Any = None,
    execution_memory: Mapping[str, Any] | None = None,
    constraints: _trace_read.TraceReadConstraints | None = None,
) -> TraceNode:
    """Backward trace for a relational *target* predicate (``A op B``).

    Routes the target through the same atom branch as a relational prerequisite,
    so a target inequality gets the live-predicate node, the up-to-two reactive
    levers, and the converging/coast disposition for free.  Returns the
    relational node (or a coast leaf / dead-end) as the tree root; a satisfied
    predicate yields a ``satisfied`` leaf (the drive loop's early-exit owns it).
    """
    read = constraints or _trace_read.TraceReadConstraints(
        clear_only=clear_only,
        opaque_loop=opaque_loop,
        pipeline_internal_tags=pipeline_internal_tags,
        route=route,
        prior=prior,
        avoid_pred=avoid_pred,
        rejected_actions=rejected_actions,
        harness=harness,
        execution_memory=execution_memory,
    )
    env = _env_from_constraints(read, snapshot, pdg, program, steerable, max_depth=max_depth)
    env = replace(env, goal_atom_keys=frozenset((predicate._key(),)))
    nodes = _trace_expression(env, predicate, predicate.tag, _visited=set(), _depth=0)
    if nodes:
        root = nodes[0]
        _reconcile_relational(root, snapshot)
        return root
    return TraceNode(
        tag=predicate.tag,
        value=getattr(predicate, "operand", None),
        satisfied=_expr_satisfied(predicate, snapshot),
    )


def _reconcile_relational(root: TraceNode, snapshot: dict[str, Any]) -> None:
    """Prune relational levers subsumed by a sibling concrete demand.

    A guard inequality (``ModeSel >= 1``) whose tag is *also* driven to a
    concrete value elsewhere in the tree (``ModeSel == 2``, from a copy-source)
    is already satisfied by that value — steering it to its own boundary (1)
    would conflict with the value the other goal needs.  Mark such a frontier
    ``satisfied`` and drop its lever so only the concrete demand survives as a
    candidate.  This is the conjunction/subsumption reconciliation: pure
    cleanup, re-run every iteration, never manufacturing a steer.

    Concrete demands are non-lever steerable leaves; lever leaves (a relational
    node's own boundary picks) are excluded so two levers never subsume each
    other.  The predicate is evaluated against the snapshot overlaid with the
    candidate value, so tag-operand thresholds (``PV >= Lower``) resolve too.
    """
    nodes = list(root.iter_nodes())
    concrete: dict[str, set[Any]] = {}
    for n in nodes:
        if n.is_steerable and n.lever is None:
            concrete.setdefault(n.tag, set()).add(n.value)
    for n in nodes:
        if not n.relational or n.predicate is None or n.satisfied:
            continue
        vals = concrete.get(n.tag)
        if not vals:
            continue
        if any(_eval_expr_from_state(n.predicate, {**snapshot, n.tag: v}) is True for v in vals):
            n.satisfied = True
            n.children = []


def _scope_ref(rung_index: int, rung_node: Any) -> str:
    scope = rung_node.subroutine or rung_node.scope or "Main"
    if str(scope).lower() == "main":
        scope = "Main"
    return f"{scope}:R{rung_index}"


def _route_actions_rejected(nodes: list[TraceNode], env: _TraceEnv) -> bool:
    """Whether this alternative is the exact disproved singleton artifact.

    Compass owns and world-scopes the evidence. Trace consumes only exact
    singleton actions admitted by Orientation, and uses them as an ordering
    hint among otherwise viable unlocked alternatives. A multi-leaf branch is
    a joint artifact and remains live until that exact joint act is tested.
    """

    action: tuple[str, Any] | None = None
    for root in nodes:
        for node in root.iter_nodes():
            if not node.is_steerable:
                continue
            pair = (node.tag, node.value)
            if action is None:
                action = pair
            elif pair != action:
                # Multiple leaves describe a different, still-untested joint
                # artifact. Independent singleton failures cannot be composed
                # into its rejection.
                return False
    return action is not None and action in env.rejected_actions


@dataclass(frozen=True)
class _TraceAlternative(Generic[_TraceChoicePayload]):
    """Literal facts about one already-read trace alternative."""

    choice: _TraceChoicePayload
    rank: tuple[Any, ...]
    violates_avoid: bool
    has_no_dead_end: bool
    exact_action_rejected: bool


@dataclass(frozen=True)
class _TraceSelection(Generic[_TraceChoicePayload]):
    """The selected alternative or the exact blocked branch kept for diagnosis."""

    chosen: _TraceAlternative[_TraceChoicePayload] | None
    blocked_alternative: _TraceAlternative[_TraceChoicePayload] | None

    @property
    def retained(self) -> _TraceAlternative[_TraceChoicePayload] | None:
        """The classified alternative whose complete read the caller adopts."""

        return self.chosen or self.blocked_alternative


@dataclass(frozen=True)
class _WriterAttempt:
    """One fully-read writer subtree plus the visited state it produced."""

    children: tuple[TraceNode, ...]
    writer_rung: int
    writer_availability: _availability._WriterAvailability
    live_guard: bool
    crossing_exact: bool | None
    visited_after: frozenset[tuple[str, Any]]
    holds_own_conditions: bool = False


@dataclass
class _WriterBuild:
    """Fresh mutable state used to read exactly one ranked writer."""

    node: TraceNode
    visited: set[tuple[str, Any]]

    @classmethod
    def fresh(
        cls,
        parent: TraceNode,
        visited: set[tuple[str, Any]],
    ) -> _WriterBuild:
        """Start one writer from the caller's untouched recursion state."""

        return cls(
            node=TraceNode(tag=parent.tag, value=parent.value),
            visited=set(visited),
        )

    def complete(self) -> _WriterAttempt:
        """Freeze this isolated build for classification and later adoption."""

        if self.node.writer_rung is None:
            raise ValueError("a writer attempt requires its selected rung")
        return _WriterAttempt(
            children=tuple(self.node.children),
            writer_rung=self.node.writer_rung,
            writer_availability=self.node.writer_availability,
            live_guard=self.node.live_guard,
            crossing_exact=self.node.crossing_exact,
            visited_after=frozenset(self.visited),
            holds_own_conditions=self.node.holds_own_conditions,
        )


def _apply_writer_attempt(
    node: TraceNode,
    visited: set[tuple[str, Any]],
    attempt: _WriterAttempt,
) -> None:
    """Apply the selected writer subtree to the shared trace node once."""

    node.children.extend(attempt.children)
    node.writer_rung = attempt.writer_rung
    node.writer_availability = attempt.writer_availability
    node.live_guard = attempt.live_guard
    node.crossing_exact = attempt.crossing_exact
    node.holds_own_conditions = attempt.holds_own_conditions
    visited.clear()
    visited.update(attempt.visited_after)


def _trace_alternative(
    *,
    choice: _TraceChoicePayload,
    nodes: list[TraceNode],
    rank: tuple[Any, ...],
    env: _TraceEnv,
) -> _TraceAlternative[_TraceChoicePayload]:
    """Read the common selection facts for one caller-ranked alternative."""

    if env.preferred_actions:
        conflicts = sum(
            1
            for node in nodes
            for tag, value in node.ordered_actions()
            if any(
                tag == preferred_tag and not _values_match(value, preferred_value)
                for preferred_tag, preferred_value in env.preferred_actions
            )
        )
        rank = (conflicts, *rank)
    return _TraceAlternative(
        choice=choice,
        rank=rank,
        violates_avoid=(
            env.avoid_pred is not None
            and bool(nodes)
            and _route_judgment.route_forces(nodes, env.snapshot, env.avoid_pred)
        ),
        has_no_dead_end=_route_judgment.route_has_no_dead_end(nodes),
        exact_action_rejected=_route_actions_rejected(nodes, env),
    )


def _select_trace_alternative(
    alternatives: tuple[_TraceAlternative[_TraceChoicePayload], ...],
    *,
    replace_rejected_choice: bool = True,
) -> _TraceSelection[_TraceChoicePayload]:
    """Apply the precedence shared by unlocked local trace alternatives.

    Avoided alternatives cannot be selected. A rejected baseline may be
    replaced only by an untried alternative with no dead end when the caller
    permits that replacement. If no allowed choice remains, the exact blocked
    baseline stays named for diagnosis.

    Subroutine call sites are distinct program contexts, not alternate
    recipes: a caller whose exact action was rejected is recorded but never
    redirects selection to a different caller — it remains the honest
    frontier for higher-level recovery.
    """

    if not alternatives:
        return _TraceSelection(chosen=None, blocked_alternative=None)

    allowed = tuple(alternative for alternative in alternatives if not alternative.violates_avoid)
    if not allowed:
        return _TraceSelection(
            chosen=None,
            blocked_alternative=min(alternatives, key=lambda alternative: alternative.rank),
        )

    baseline = min(allowed, key=lambda alternative: alternative.rank)
    if not baseline.exact_action_rejected or not replace_rejected_choice:
        return _TraceSelection(chosen=baseline, blocked_alternative=None)

    replacements = tuple(
        alternative
        for alternative in allowed
        if not alternative.exact_action_rejected and alternative.has_no_dead_end
    )
    if replacements:
        return _TraceSelection(
            chosen=min(replacements, key=lambda alternative: alternative.rank),
            blocked_alternative=None,
        )
    return _TraceSelection(
        chosen=None,
        blocked_alternative=baseline,
    )


def _trace_expression(
    env: _TraceEnv,
    expr: Any,
    self_tag: str,
    *,
    provenance: tuple[str, ...] = (),
    _visited: set[tuple[str, Any]],
    _ancestry: tuple[tuple[str, Any], ...] = (),
    _codemands: tuple[tuple[str, Any], ...] = (),
    _siblings: tuple[Any, ...] = (),
    _relational_goal: Any = None,
    _depth: int,
) -> list[TraceNode]:
    """Walk an expression tree, returning trace children.

    And: trace all terms (all must be satisfied).  The And's own concrete atom
        demands become *co-demands* for each term's writer selection — a writer
        that satisfies one atom must not clobber a sibling atom's register
        (state-consistent ranking, ``_writer_clobbers_codemand``).
    Or: if any branch is already satisfied, skip. Otherwise pick the
        best unsatisfied branch (fewest non-steerable unsatisfied nodes),
        skipping any arm whose assignment forces ``env.avoid_pred``.
    Atom: convert to (tag, value) and recurse via _trace_back.
    """
    if isinstance(expr, And):
        # Concurrent sibling demands: the equality/bit atoms of this And must all
        # hold at the same fire scan, so they constrain each other's writers.
        and_demands: list[tuple[str, Any]] = []
        for term in expr.terms:
            if isinstance(term, Atom):
                pairs = _required_from_atom(term)
                if pairs:
                    and_demands.extend(pairs)
        codemands = (*_codemands, *and_demands)
        for tag, value in and_demands:
            if tag in env.steerable and any(
                other == tag and not _values_match(wanted, value) for other, wanted in codemands
            ):
                return [
                    TraceNode(
                        tag=tag,
                        value=value,
                        provenance=provenance,
                        unmeetable=True,
                        note=f"{tag} would need two values at once",
                    )
                ]
        relational_goal = expr
        children: list[TraceNode] = []
        for term in expr.terms:
            children.extend(
                _trace_expression(
                    env,
                    term,
                    self_tag,
                    provenance=provenance,
                    _visited=_visited,
                    _ancestry=_ancestry,
                    _codemands=codemands,
                    _siblings=(*_siblings, *expr.terms),
                    _relational_goal=relational_goal,
                    _depth=_depth,
                )
            )
        return children

    if isinstance(expr, Or):
        # Any satisfied branch means the Or doesn't block — skip it.
        if _expr_satisfied(expr, env.snapshot):
            return []

        lock_key = (self_tag, _expr_route_key(expr))
        locked_index = env.or_locks.get(lock_key) if env.or_locks is not None else None
        if locked_index is not None and 0 <= locked_index < len(expr.terms):
            term = expr.terms[locked_index]
            if not (isinstance(term, Atom) and term.tag == self_tag):
                return _trace_expression(
                    env,
                    term,
                    self_tag,
                    provenance=provenance,
                    _visited=set(_visited),
                    _ancestry=_ancestry,
                    _codemands=_codemands,
                    _siblings=_siblings,
                    _relational_goal=term,
                    _depth=_depth,
                )

        # Pick the cheapest unsatisfied branch. Skip self-referencing
        # branches — Or(rise(Input), SealIn) where SealIn is the tag
        # we're already tracing (the engineer knows the seal-in path
        # is circular and looks at the trigger instead).
        alternatives: list[_TraceAlternative[tuple[TraceNode, ...]]] = []
        for term in expr.terms:
            if isinstance(term, Atom) and term.tag == self_tag:
                continue
            candidate = _trace_expression(
                env,
                term,
                self_tag,
                provenance=provenance,
                _visited=set(_visited),
                _ancestry=_ancestry,
                _codemands=_codemands,
                _siblings=_siblings,
                _relational_goal=term,
                _depth=_depth,
            )
            if not candidate:
                return []
            structural_score = sum(
                1
                for c in candidate
                if (not c.satisfied and not c.is_steerable and not c.pipeline_internal)
            )
            unmeetable = any(node.unmeetable for c in candidate for node in c.iter_nodes())
            # An input that breaks another term of the same And leads back to this Or.
            landed = {**env.snapshot, **{c.tag: c.value for c in candidate if c.is_steerable}}
            breaks_sibling = any(
                _expr_satisfied(sibling, env.snapshot) and not _expr_satisfied(sibling, landed)
                for sibling in _siblings
            )
            alternatives.append(
                _trace_alternative(
                    choice=tuple(candidate),
                    nodes=candidate,
                    rank=(unmeetable, breaks_sibling, structural_score),
                    env=env,
                )
            )

        selection = _select_trace_alternative(tuple(alternatives))
        if selection.chosen is not None:
            return list(selection.chosen.choice)
        if (
            selection.blocked_alternative is not None
            and selection.blocked_alternative.exact_action_rejected
            and not selection.blocked_alternative.violates_avoid
        ):
            # Keep the exact rejected frontier visible when there is no untried
            # branch without a dead end. Avoided arms remain excluded.
            return list(selection.blocked_alternative.choice)
        if selection.blocked_alternative is None:
            return []
        return []

    if isinstance(expr, Atom):
        # Arithmetic in a comparison is a gate that this trace has no lever for, like a
        # relation with none below it. Execution still reads it, so a plan through it is
        # still verified.
        if isinstance(expr.unsupported, ExprCompare):
            return []
        if expr.unsupported is not None:
            raise _trace_read.UnsupportedConstruct("condition", expr.unsupported, provenance)
        target = _trace_constraints._atom_target(expr, env.snapshot)
        if target is None:
            if expr.form in ("lt", "le", "gt", "ge", "ne"):
                op = {
                    "lt": "<",
                    "le": "<=",
                    "gt": ">",
                    "ge": ">=",
                    "ne": "!=",
                }[expr.form]
                constraint = (
                    AffineCmp(
                        expr.tag,
                        op,
                        expr.operand,
                        scale=expr.operand_scale,
                        offset=expr.operand_offset,
                    )
                    if expr.operand_is_tag and (expr.operand_scale != 1 or expr.operand_offset != 0)
                    else Cmp(
                        expr.tag,
                        op,
                        expr.operand,
                        bound_is_tag=expr.operand_is_tag,
                    )
                )
                advance = _advance_frontier(
                    env,
                    constraint,
                    provenance,
                    depth=_depth,
                )
                if advance is not None:
                    return [advance]
                # A threshold (Acc > N) on a self-advancing accumulator (timer
                # or counter) is a coast leaf: wait for it to cross on its own.
                if _expr_satisfied(expr, env.snapshot):
                    return []
                crossing_branches = _trace_crossing_branches(
                    env,
                    expr,
                    provenance,
                    visited=_visited,
                    ancestry=_ancestry,
                    relational_goal=(_relational_goal if _relational_goal is not None else expr),
                    depth=_depth,
                )
                if not crossing_branches:
                    crossing_branches = _trace_frozen_crossing_branches(
                        env,
                        expr,
                        provenance,
                        visited=_visited,
                        ancestry=_ancestry,
                        relational_goal=(
                            _relational_goal if _relational_goal is not None else expr
                        ),
                        depth=_depth,
                    )
                if crossing_branches:
                    return [
                        TraceNode(
                            tag=expr.tag,
                            value=expr.operand,
                            relational=True,
                            predicate=expr,
                            provenance=provenance,
                            crossing_branches=crossing_branches,
                        )
                    ]
                # Carry the predicate live as a relational frontier (Stage A)
                # and surface up-to-two reactive levers (Stage B): steer the LHS
                # toward B, or steer the RHS toward A.  Both ride as children so
                # both surface as candidates; the ranker + try-verify-learn loop
                # picks one and switches if it was a no-op.  Distance counts the
                # predicate once (the relational node stops recursion), so the
                # levers do not double-count as separate goals.
                levers = _trace_constraints._inequality_levers(
                    expr,
                    env.snapshot,
                    env.steerable,
                    env.pdg,
                    env.prior,
                    env.program,
                    goal=expr._key() in env.goal_atom_keys,
                )
                lever_children: list[TraceNode] = []
                for lever in levers:
                    child = _trace_back(
                        env,
                        lever.tag,
                        lever.value,
                        _visited=set(_visited),
                        _ancestry=_ancestry,
                        _preserve_predicate=(
                            _relational_goal if _relational_goal is not None else expr
                        ),
                        _depth=_depth + 1,
                    )
                    if child.is_steerable and not child.provenance:
                        child.provenance = provenance
                    child.lever = lever.label
                    child.heuristic = lever.heuristic
                    child.note = lever.note
                    lever_children.append(child)
                # Converging disposition (Stage B1): when the LHS advances on its
                # own and PILOT cannot steer it — a free input with no writers
                # (a harness-linked sensor that ramps under the held state) —
                # add a coast leaf so let-run can carry the frontier across the
                # boundary even when no lever is productive (e.g. Temp >= Limit
                # with Limit pinned: lowering the bar dead-ends, but Temp ramps
                # under the held Enable and crosses on its own).  Without this the
                # frontier looks like an opaque dead-end and the loop bails before
                # the coast.
                if lever_children:
                    return [
                        TraceNode(
                            tag=expr.tag,
                            value=expr.operand,
                            relational=True,
                            predicate=expr,
                            provenance=provenance,
                            children=lever_children,
                        )
                    ]
            return []
        tag, val = target
        # Rise/fall need a transition — if the tag is already at the
        # target value, the edge won't fire.  Mark it steerable so
        # PILOT knows to re-pulse it.
        if (
            expr.form in ("rise", "fall")
            and tag in env.steerable
            and _values_match(env.snapshot.get(tag), val)
        ):
            return [TraceNode(tag=tag, value=val, is_steerable=True, provenance=provenance)]
        child = _trace_back(
            env,
            tag,
            val,
            _visited=_visited,
            _ancestry=_ancestry,
            _codemands=_codemands,
            _depth=_depth + 1,
        )
        if child.is_steerable and not child.provenance:
            child.provenance = provenance
        return [child]

    raise _trace_read.UnsupportedConstruct("expression", expr, provenance)


def trace_back(
    tag: str,
    value: Any,
    snapshot: dict[str, Any],
    pdg: ProgramGraph,
    program: Any,
    steerable: frozenset[str],
    *,
    clear_only: frozenset[str] = frozenset(),
    opaque_loop: frozenset[str] = frozenset(),
    pipeline_internal_tags: frozenset[str] = frozenset(),
    route: _trace_read.TraceChoice | None = None,
    writer_locks: dict[tuple[str, Any], int] | None = None,
    or_locks: dict[tuple[str, str], int] | None = None,
    prior: _trace_read.DomainPrior | None = None,
    avoid_pred: Any = None,
    rejected_actions: frozenset[tuple[str, Any]] = frozenset(),
    max_depth: int = 15,
    harness: Any = None,
    execution_memory: Mapping[str, Any] | None = None,
    constraints: _trace_read.TraceReadConstraints | None = None,
    _visited: set[tuple[str, Any]] | None = None,
    _ancestry: tuple[tuple[str, Any], ...] = (),
    _depth: int = 0,
    _writer_rank_memo: _WriterRankMemo | None = None,
) -> TraceNode:
    """Recursive backward trace from ``(tag, value)``.

    Public entry point: bundles the invariant trace context (graph, steerable
    set, locks, domain prior, avoid predicate, ...) into a :class:`_TraceEnv`
    and delegates to :func:`_trace_back`, which threads that one value down the
    recursion instead of a dozen kwargs.  A ``TraceChoice`` resolves to its lock
    maps here, once.
    """
    read = constraints or _trace_read.TraceReadConstraints(
        clear_only=clear_only,
        opaque_loop=opaque_loop,
        pipeline_internal_tags=pipeline_internal_tags,
        route=route,
        prior=prior,
        avoid_pred=avoid_pred,
        rejected_actions=rejected_actions,
        harness=harness,
        execution_memory=execution_memory,
    )
    env = _env_from_constraints(
        read,
        snapshot,
        pdg,
        program,
        steerable,
        writer_locks=writer_locks,
        or_locks=or_locks,
        max_depth=max_depth,
        writer_rank_memo=_writer_rank_memo,
    )
    return _trace_back(env, tag, value, _visited=_visited, _ancestry=_ancestry, _depth=_depth)


def _trace_back(
    env: _TraceEnv,
    tag: str,
    value: Any,
    *,
    _visited: set[tuple[str, Any]] | None = None,
    _ancestry: tuple[tuple[str, Any], ...] = (),
    _codemands: tuple[tuple[str, Any], ...] = (),
    _preserve_predicate: Any = None,
    _depth: int = 0,
) -> TraceNode:
    """Backward-trace worker over a fixed :class:`_TraceEnv`.

    Returns a ``TraceNode`` tree.  Leaves are steerable inputs (actions),
    already-satisfied conditions, or cycle/depth terminations.  Uses
    ``(tag, value)`` visited keys so the same tag at different values
    (e.g. ``StateCurrent==1`` then ``StateCurrent==2``) can be traced
    independently.  ``_ancestry`` is the per-path chain of expanded
    ``(tag, value)`` nodes; it powers the feedback-loop guard below.
    """
    if _visited is None:
        _visited = set()

    vkey = _visit_key(tag, value)

    if _values_match(env.snapshot.get(tag), value):
        return TraceNode(tag=tag, value=value, satisfied=True)

    if vkey in _visited:
        return TraceNode(tag=tag, value=value)

    # ``max_depth`` stops value walks that keep producing fresh visit keys. A
    # self-affine stepper with no reachable base writer can otherwise invert forever
    # (107 <- 105 <- 103 <- ...), and the ordinary ``(tag, value)`` cycle guard never
    # fires. Returning an unresolved leaf keeps the frontier honest. Running out of
    # recursion is never a valid analysis result. A wire of distinct tags cannot loop
    # like that. The visited keys end it, and it adds no other leaf on the way. A wire
    # goes on to ``_CHAIN_DEPTH``, which only keeps the recursion inside Python's own
    # limit. Anything wider stops here, so deep leaves of a large tree do not crowd out
    # what comes next.
    if _depth >= env.max_depth and (
        _depth >= _CHAIN_DEPTH
        or any(seen == tag for seen, _ in _ancestry)
        or not _is_wire(env.pdg, tag)
    ):
        return TraceNode(tag=tag, value=value)

    # Feedback-loop guard: a jump-table state register (``opaque_loop``) that
    # already appears at another value along the ancestor path means we are
    # inverting the state-machine feedback cycle, not a finite prerequisite
    # chain. Stop and emit a dead-end leaf so Compass can learn the transition
    # from action observations.
    if tag in env.opaque_loop and tag not in env.steerable:
        # Key values via _visit_key so an unhashable expression value (a
        # relational sub-goal on a state register) is counted without crashing
        # the set membership; identical to raw values for the scalar case.
        prior_keys = {_visit_key(t, v) for (t, v) in _ancestry if t == tag}
        if _visit_key(tag, value) not in prior_keys and len(prior_keys) >= _SAME_TAG_VALUE_BUDGET:
            return TraceNode(tag=tag, value=value)

    _visited.add(vkey)

    if tag in env.steerable:
        return TraceNode(tag=tag, value=value, is_steerable=True)

    if tag in env.pipeline_internal_tags:
        return TraceNode(tag=tag, value=value, pipeline_internal=True)

    advance = _advance_frontier(
        env,
        Eq(tag, frozenset((value,))),
        (),
        depth=_depth,
    )
    if advance is not None:
        return advance

    _child_ancestry = (*_ancestry, (tag, value))

    if env.pdg.tag_roles.get(tag) == TagRole.INPUT:
        return TraceNode(tag=tag, value=value)

    writers = env.pdg.writers_of.get(tag, frozenset())
    if not writers:
        return TraceNode(tag=tag, value=value)

    node = TraceNode(tag=tag, value=value)

    rank_key = (
        vkey,
        tuple(_visit_key(item_tag, item_value) for item_tag, item_value in _ancestry),
        tuple(_visit_key(item_tag, item_value) for item_tag, item_value in _codemands),
    )
    rank_receipt = env.writer_rank_memo.get(rank_key)
    if rank_receipt is None:
        writer_availability: dict[int, _availability._WriterAvailability] = {}
        writer_ranking: list[_WriterRank] = []
        writer_reverses: dict[int, ReverseResult] = {}
        ranked_writers = _rank_writers(
            writers,
            env.pdg,
            env.program,
            tag,
            value,
            env.snapshot,
            env.opaque_loop,
            env.clear_only,
            steerable=env.steerable,
            ancestry=_ancestry,
            codemands=_codemands,
            availability_out=writer_availability,
            ranking_out=writer_ranking,
            reverse_out=writer_reverses,
        )
        rank_receipt = _WriterRankReceipt(
            ranked=tuple(ranked_writers),
            availability=tuple(writer_availability.items()),
            ranking=tuple(writer_ranking),
            reverses=tuple(writer_reverses.items()),
        )
        env.writer_rank_memo[rank_key] = rank_receipt
    ranked_writers = list(rank_receipt.ranked)
    writer_availability = dict(rank_receipt.availability)
    writer_ranking = list(rank_receipt.ranking)
    writer_reverses = dict(rank_receipt.reverses)
    # Recording only: the full ranking (winner + losers) that chose this frontier's
    # writer, and the writers the loop below actively skips before settling.
    node.writer_ranking = tuple(writer_ranking)
    writer_skips: list[tuple[int, str]] = []
    locked_writer = env.writer_locks.get(vkey) if env.writer_locks is not None else None
    if locked_writer is not None and locked_writer in ranked_writers:
        ranked_writers = [locked_writer]

    writer_alternatives: list[_TraceAlternative[_WriterAttempt]] = []
    writer_selection: _TraceSelection[_WriterAttempt] | None = None

    for writer_order, ri in enumerate(ranked_writers):
        rung_node = env.pdg.rung_nodes[ri]
        ro = resolve_rung(env.program, rung_node)
        if ro is None:
            writer_skips.append((ri, "unresolved_rung"))
            continue

        wv = _written_value_for_tag(ro, tag)
        if not _can_produce(wv, value):
            writer_skips.append((ri, "cant_produce"))
            continue

        reverse_result = writer_reverses.get(ri)
        if reverse_result is None:
            reverse_result = _reverse_writer(ro, tag, value, env.snapshot, env.pdg)
        if normalize_reverse_result(reverse_result).contradiction:
            writer_skips.append((ri, "reverse_contradiction"))
            continue
        producer_target = eq_target(tag, value)
        producer_constraints = _producer_constraints(reverse_result, producer_target)
        producer_pins = _producer_pins(reverse_result, producer_target)
        # A forward affine relationship can still offer one useful *proposal*
        # when the sound reverse contract must fall through (floating rounding
        # aliases, modular multiplication, clamp rails).  Keep that candidate
        # out of ReverseResult: it is not a complete preimage and the drive
        # layer must verify it in the interpreted fork.  A self-copy candidate
        # equal to the target is only a hold, so it contributes no progress.
        affine_candidate: tuple[str, Any] | None = None
        if (
            normalize_reverse_result(reverse_result).fallthrough
            and not producer_constraints
            and isinstance(wv, Affine)
        ):
            source = env.pdg.tags.get(wv.source)
            candidate = _invert_affine(
                wv, value, copy_store_transform(source.type) if source is not None else None
            )
            if candidate is not None and not (wv.source == tag and _values_match(candidate, value)):
                affine_candidate = (wv.source, candidate)

        sp = ro.sp_tree()
        guard_expr = _sp_to_expr(sp) if sp is not None else None
        # OTE deactivation: tracing tag=False through out(tag) means the rung
        # must NOT fire — negate the expression.
        if guard_expr is not None and _values_match(value, False) and tag in rung_node.ote_writes:
            guard_expr = _negate(guard_expr)

        # Reduce the guard by the copy-source pin: reject the writer if the pin
        # violates a source-only guard atom (it can never emit this value), else
        # drop the atoms the pin already satisfies so a redundant ``src`` guard
        # (``UnitModeCmd != 0`` beside source ``== 2``) does not surface as a second
        # frontier fighting the source pin.
        if reverse_result.exact and guard_expr is not None:
            for pin_tag, pin_value in producer_pins.items():
                guard_expr = _availability._reduce_guard_by_pin(
                    guard_expr, pin_tag, pin_value, env.snapshot
                )
                if guard_expr is _availability._GUARD_CONTRADICTION:
                    writer_skips.append((ri, "guard_pin_contradiction"))
                    break
            if guard_expr is _availability._GUARD_CONTRADICTION:
                continue

        if guard_expr is not None:
            guard_expr = _availability._reduce_guard_by_fire_pins(
                guard_expr, ro, tag, value, env.snapshot, env.pdg, env.program
            )
            if guard_expr is _availability._GUARD_CONTRADICTION:
                writer_skips.append((ri, "guard_fire_pin_contradiction"))
                continue

        # Rejection arm (tide_tables.guard_verdict): a writer whose guard is
        # *provably unsatisfiable* over complete finite free-tag domains — under
        # the fire-time pins the writer itself forces to produce ``value`` — can
        # never fire to produce it.  Skip it exactly as a False ``_can_produce``
        # would, so a provably-dead writer never burns drive-loop trials.
        # Punt-biased and sound: ONLY a definite ``GUARD_DEAD`` rejects; ``SAT``
        # and ``PUNT`` retain the writer.
        guard_punted = False
        if guard_expr is not None:
            from pyrung.core.analysis.pilot.tide_tables import GUARD_DEAD, GUARD_PUNT

            verdict = _writer_guard_verdict(env, ri, tag, value, reverse_result, guard_expr)
            if verdict == GUARD_DEAD:
                writer_skips.append((ri, "guard_dead"))
                continue
            guard_punted = verdict == GUARD_PUNT

        # Every viable ranked writer is read in a fresh shell from the same
        # caller-owned visited state. Only selection adopts one completed
        # attempt into ``node`` and ``_visited`` below.
        writer_build = _WriterBuild.fresh(node, _visited)
        attempt_node = writer_build.node
        attempt_visited = writer_build.visited
        attempt_node.writer_rung = ri
        attempt_node.holds_own_conditions = _writer_holds_its_conditions(env, ro, tag, value)
        attempt_node.writer_availability = writer_availability.get(
            ri, _availability._WriterAvailability.UNKNOWN
        )
        normalized_reverse = normalize_reverse_result(reverse_result)
        attempt_node.crossing_exact = (
            None if normalized_reverse.fallthrough else normalized_reverse.exact
        )

        if guard_expr is not None:
            attempt_node.children.extend(
                _trace_expression(
                    env,
                    guard_expr,
                    tag,
                    provenance=(_scope_ref(ri, rung_node),),
                    _visited=attempt_visited,
                    _ancestry=_child_ancestry,
                    _depth=_depth,
                )
            )

        # Reaching this writer at all requires no upstream return_early() to have
        # fired — its negated guard is a prerequisite of the rung executing.
        for guard_expr in return_early_guard_exprs(env.program, rung_node):
            attempt_node.children.extend(
                _trace_expression(
                    env,
                    guard_expr,
                    tag,
                    provenance=(_scope_ref(ri, rung_node),),
                    _visited=attempt_visited,
                    _ancestry=_child_ancestry,
                    _depth=_depth,
                )
            )

        if rung_node.subroutine:
            call_gates: list[_CallGateTrace] = []
            for ci, cn in enumerate(env.pdg.rung_nodes):
                if rung_node.subroutine in cn.calls:
                    if resolve_rung(env.program, cn) is None:
                        continue
                    gate = _call_gate(env, cn, rung_node.subroutine)
                    if gate is None:
                        call_gates.append(_CallGateTrace(caller_index=ci, nodes=()))
                        continue
                    children = _trace_expression(
                        env,
                        gate,
                        tag,
                        provenance=(_scope_ref(ci, cn),),
                        _visited=set(attempt_visited),
                        _ancestry=_child_ancestry,
                        _depth=_depth + 1,
                    )
                    call_gates.append(_CallGateTrace(caller_index=ci, nodes=tuple(children)))
            selected_call_gate = _select_call_gate(env, rung_node.subroutine, call_gates)
            if selected_call_gate is not None:
                attempt_node.children.extend(selected_call_gate.nodes)

        for constraint in producer_constraints:
            if isinstance(constraint, Eq):
                child = _trace_back(
                    env,
                    constraint.tag,
                    next(iter(constraint.values)),
                    _visited=attempt_visited,
                    _ancestry=_child_ancestry,
                    _depth=_depth + 1,
                )
                child.data_flow = "producer"
                attempt_node.children.append(child)
                continue
            atom = _trace_constraints._constraint_atom(constraint)
            if atom is None:
                continue
            children = _trace_expression(
                env,
                atom,
                tag,
                provenance=(_scope_ref(ri, rung_node),),
                _visited=attempt_visited,
                _ancestry=_child_ancestry,
                _depth=_depth + 1,
                _relational_goal=atom,
            )
            for child in children:
                child.data_flow = "producer"
            attempt_node.children.extend(children)

        if affine_candidate is not None:
            source_tag, source_value = affine_candidate
            child = _trace_back(
                env,
                source_tag,
                source_value,
                _visited=attempt_visited,
                _ancestry=_child_ancestry,
                _depth=_depth + 1,
            )
            child.data_flow = "producer"
            attempt_node.children.append(child)

        # Enablement gate decided by a constant-table predicate (PackML
        # state-enable / cmd-valid mask): the flag on this transition is a
        # dh[...] & dh[...] over the target state and a steerable index (mode),
        # whose snapshot value is stale w.r.t. the planned transition — so trace
        # would wrongly read the gate as satisfied.  Keys on the semantic shape
        # (fire-time pins derivable from the writer's data flow or its guard),
        # not the identity-copy silhouette: identity/converting copies, affine
        # Math transitions, and guard-pinned decodes all reach the tide tables,
        # which are asked which mode makes the gate hold under those pins.
        attempt_node.children.extend(
            _table_enablement_prereqs(
                env,
                ro,
                tag,
                value,
                reverse_result,
                _visited=attempt_visited,
                _ancestry=_child_ancestry,
                _depth=_depth,
            )
        )

        if isinstance(wv, Aggregate) and wv.operation == "sum" and not attempt_node.children:
            for child_node in _decompose_sum(
                env,
                wv,
                value,
                _visited=attempt_visited,
                _ancestry=_child_ancestry,
                _depth=_depth,
            ):
                attempt_node.children.append(child_node)

        # Indirect copy: block[pointer] → invert the lookup table.
        if not attempt_node.children:
            from pyrung.core.analysis.pilot.tide_tables import invert_indirect_copy

            inv = invert_indirect_copy(ro, tag, value, env.snapshot, env.pdg, env.program)
            if inv is not None:
                idx_tag, idx_vals = inv
                for iv in idx_vals:
                    child = _trace_back(
                        env,
                        idx_tag,
                        iv,
                        _visited=attempt_visited,
                        _ancestry=_child_ancestry,
                        _depth=_depth + 1,
                    )
                    child.data_flow = "lookup"
                    attempt_node.children.append(child)

        # Preserve: the writer above *establishes* the value; a retentive target
        # must also be kept from being clobbered by a competing writer.
        attempt_node.children.extend(
            _preserve_children(
                env,
                tag,
                value,
                ri,
                predicate=_preserve_predicate,
                _visited=attempt_visited,
                _ancestry=_child_ancestry,
                _depth=_depth,
            )
        )

        # Punt signal for skiff and option building: the tide tables could not
        # decide this writer's guard (a genuinely-live word / undecidable term)
        # and the backward walk ended at a dead end. Skiff may probe the marked
        # frontier; options keeps it open as unreadable work.
        attempt_node.live_guard = guard_punted and not _route_judgment.route_has_no_dead_end(
            [attempt_node]
        )

        attempt = writer_build.complete()
        alternative = _trace_alternative(
            choice=attempt,
            nodes=[attempt_node],
            rank=(writer_order,),
            env=env,
        )
        writer_alternatives.append(alternative)

        writer_selection = _select_trace_alternative(tuple(writer_alternatives))

        if alternative.violates_avoid:
            writer_skips.append((ri, "avoid_shadowed"))
            continue

        # Root/user locks remain binding. Orientation owns their exhaustion and
        # possible revocation rather than an inner writer redirect.
        if locked_writer is not None:
            break

        if alternative.exact_action_rejected:
            writer_skips.append((ri, "empirically_rejected"))
            continue

        if writer_selection.chosen is None:
            # A prior rejected branch remains the honest frontier until another
            # writer supplies an untried alternative with no dead end.
            writer_skips.append((ri, "alternative_has_dead_end"))
            continue

        break

    node.writer_skips = tuple(writer_skips)
    if writer_selection is None:
        writer_selection = _select_trace_alternative(tuple(writer_alternatives))
    selected_writer = writer_selection.retained
    if selected_writer is not None:
        _apply_writer_attempt(node, _visited, selected_writer.choice)

    if _depth == 0:
        # Reconcile relational guards against concrete demands once, on the full
        # tree (a relational guard satisfied by a sibling's needed value should
        # not steer to its own boundary and conflict).
        _reconcile_relational(node, env.snapshot)
    return node


def _preserve_children(
    env: _TraceEnv,
    tag: str,
    value: Any,
    establish_ri: int,
    *,
    predicate: Any = None,
    _visited: set[tuple[str, Any]],
    _ancestry: tuple[tuple[str, Any], ...],
    _depth: int,
) -> list[TraceNode]:
    """Preserve prerequisites: keep a retentive ``tag=value`` from being clobbered.

    The writer walk *establishes* the value (finds the writer that produces it).
    For a **retentive** target — a latch/SET coil or a copy/Math into a held
    register — the value also has to *persist*: any competing writer that
    provably drives the tag to a different value overwrites it on a later scan
    unless its guard is suppressed.  An engineer reading ``latch(Running)``
    immediately asks "where's the reset, and is it active?"; this surfaces that
    half of the latch's boolean semantics, which the establish walk omits.

    For each clobbering writer, emit the **negation** of its guard as ordinary
    prerequisite children (``reset gated ~StopBtn`` -> ``StopBtn=True``).  They
    ride the same candidate / widening / hold pipeline as the establish leaves,
    and ``_trace_back`` marks the already-healthy ones ``satisfied`` so they drop
    out.  De Morgan turns a compound reset guard into an ``Or`` of suppression
    options, which ``_trace_expression`` resolves like any route choice.

    For an exact target, a competing writer whose written value *could* be the
    target (``_can_produce`` True — affine / aggregate / unknown) is not
    suppressed. For a relational target, preservation is deliberately narrower:
    only a writer whose guard is active now and whose concrete output falsifies
    the predicate is an antagonist. The interpreted fork verifies the proposal
    and the next scan replans, so trace need not suppress every inactive state
    transition merely because it produces a different exact witness.
    """
    establish_node = env.pdg.rung_nodes[establish_ri]
    # Only retentive targets need preserving — an OTE coil is recomputed every
    # scan from its own condition, so there is no held value to clobber.
    if tag in establish_node.ote_writes:
        return []

    children: list[TraceNode] = []
    seen_guards: set[str] = set()
    establish_ro = resolve_rung(env.program, establish_node)
    if establish_ro is not None:
        establish_sp = establish_ro.sp_tree()
        if establish_sp is not None:
            # The establish walk already traced this guard. A competing writer
            # may have its exact negation (``Mode`` / ``~Mode``), making the
            # suppression prerequisite identical to the establish prerequisite.
            # Do not trace the same demand twice: the shared visited set would
            # turn the duplicate into a childless pseudo-frontier.
            seen_guards.add(_expr_route_key(_sp_to_expr(establish_sp)))
    for ri in sorted(env.pdg.writers_of.get(tag, frozenset())):
        if ri == establish_ri:
            continue
        rung_node = env.pdg.rung_nodes[ri]
        ro = resolve_rung(env.program, rung_node)
        if ro is None:
            continue
        sp = ro.sp_tree()
        if sp is None:
            continue
        guard = _sp_to_expr(sp)
        if _eval_expr_from_state(guard, env.snapshot) is True:
            from pyrung.core.analysis.activation import read_activation

            spent = read_activation(ro, tag, env.execution_memory).needs_rearm
        else:
            spent = False
        if spent:
            # Keeping the guard conductive keeps the instruction spent. If a
            # later bearing changes that condition, the committed scan updates
            # executor memory and the next ordinary trace read sees it rearmed.
            continue
        if predicate is None:
            # An exact clobber provably drives the tag away from the value.
            if _can_produce(_written_value_for_tag(ro, tag), value):
                continue
        else:
            # A range witness is only a means to the relational goal. Surface
            # the active writer that currently defeats that goal; do not turn
            # every other state-machine transition into an exact-value hold.
            if _eval_expr_from_state(guard, env.snapshot) is not True:
                continue
            produced = _concrete_written_value(_written_value_for_tag(ro, tag), env.snapshot)
            if produced is _UNRESOLVED:
                continue
            prospective = {**env.snapshot, tag: produced}
            if _eval_expr_from_state(predicate, prospective) is not False:
                continue
        suppress = _negate(guard)
        key = _expr_route_key(suppress)
        if key in seen_guards:
            continue
        seen_guards.add(key)
        children.extend(
            _trace_expression(
                env,
                suppress,
                tag,
                provenance=(_scope_ref(ri, rung_node),),
                _visited=_visited,
                _ancestry=_ancestry,
                _depth=_depth,
            )
        )
    return children


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _decompose_sum(
    env: _TraceEnv,
    wv: Aggregate,
    value: Any,
    *,
    _visited: Any,
    _ancestry: Any,
    _depth: int,
) -> list[TraceNode]:
    """Decompose a sum-aggregate writer into per-element children.

    For ``value != 0``: the sum is non-zero because at least one element
    is non-zero.  Find contributing elements, trace each one.
    For ``value == 0``: every element must be zero.  Trace each non-zero
    element as a prerequisite to clear.
    """
    if _values_match(value, 0):
        element_tags = [t for t in wv.tags if not _values_match(env.snapshot.get(t), 0)]
        target_value: Any = 0
    elif isinstance(value, (int, float)) and value != 0:
        element_tags = [t for t in wv.tags if not _values_match(env.snapshot.get(t), 0)]
        if not element_tags:
            return []
        target_value = None
    else:
        return []

    children: list[TraceNode] = []
    for elem_tag in element_tags:
        elem_value = env.snapshot.get(elem_tag, 0) if target_value is None else target_value
        child = _trace_back(
            env,
            elem_tag,
            elem_value,
            _visited=_visited,
            _ancestry=_ancestry,
            _depth=_depth + 1,
        )
        child.data_flow = "aggregate"
        children.append(child)
    return children


_FORM_TO_CMP_OP = {"eq": "==", "ne": "!=", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}


def _atom_comparison(atom: Any) -> tuple[str, str, Any] | None:
    """``(tag, op, literal_bound)`` for a comparison atom against a constant."""
    form = getattr(atom, "form", None)
    op = _FORM_TO_CMP_OP.get(form) if isinstance(form, str) else None
    if op is None:
        return None
    operand = getattr(atom, "operand", None)
    if not isinstance(operand, (int, float)) or isinstance(operand, bool):
        return None
    return (atom.tag, op, operand)


def _condition_required_values(expr: Any) -> list[tuple[str, Any]]:
    """``(tag, value)`` conjuncts a condition requires (``And`` of xic/xio/eq)."""
    from pyrung.core.analysis.simplified import And, Atom
    from pyrung.core.analysis.sp_values import _required_from_atom

    out: list[tuple[str, Any]] = []

    def visit(e: Any) -> None:
        if isinstance(e, Atom):
            pairs = _required_from_atom(e)
            if pairs:
                out.extend(pairs)
        elif isinstance(e, And):
            for t in e.terms:
                visit(t)

    visit(expr)
    return out


def _flag_gate_comparisons(
    env: _TraceEnv, flag_tag: str, flag_val: Any
) -> list[tuple[str, str, Any]]:
    """Comparison atoms gating a writer that sets *flag_tag* to *flag_val*."""
    from pyrung.core.analysis.simplified import And, Atom, Or

    out: list[tuple[str, str, Any]] = []
    for ri in sorted(env.pdg.writers_of.get(flag_tag, frozenset())):
        ro = resolve_rung(env.program, env.pdg.rung_nodes[ri])
        if ro is None:
            continue
        if not _can_produce(_written_value_for_tag(ro, flag_tag), flag_val):
            continue
        sp = ro.sp_tree()
        if sp is None:
            continue

        def visit(e: Any) -> None:
            if isinstance(e, Atom):
                cmp = _atom_comparison(e)
                if cmp is not None:
                    out.append(cmp)
            elif isinstance(e, (And, Or)):
                for t in e.terms:
                    visit(t)

        visit(_sp_to_expr(sp))
    return out


def _transition_fire_pins(
    env: _TraceEnv,
    tag: str,
    value: Any,
    reverse_result: ReverseResult,
) -> dict[str, Any]:
    """Data-flow pins a transition writer imposes the scan it produces *value*.

    The semantic key for the tide-tables trigger: an enablement gate recomputed
    each scan from constant-table lookups is indexed by the transition's own
    pins, so evaluating it needs the *fire-time* source values, not the
    snapshot's.  Soundly derivable in three writer shapes, none guessed:

    - a registered writer reverse — copy, aligned block-copy, or affine Math —
      returns singleton ``Eq`` constraints for the producer values forced on its
      firing scan;
    - a **non-affine Math** — ``math(A * B, tag)``, ``math(A & mask, tag)``,
      ``math((A << 2) | B, tag)`` — that the crossing can't invert symbolically,
      solved by enumerate-and-evaluate over the sources' *complete* finite
      domains (:func:`~pyrung.core.analysis.pilot.tide_tables.solve_calc_preimage`),
      pinning only the FORCED source values (those shared by every satisfying
      assignment).

    A decode transition (literal write gated on ``src == v``) carries its pin in
    its *guard*, which the caller layers on separately.  Empty dict when no
    data-flow pin is derivable — never a fabricated binding.
    """
    pins = _producer_pins(reverse_result, eq_target(tag, value))
    if pins:
        return pins
    # Non-affine Math decode: no symbolic inverse, so solve the expression over
    # the sources' complete finite domains and pin only the forced values.
    from pyrung.core.analysis.pilot.tide_tables import solve_calc_preimage

    domains = env.prior.nd_domains if env.prior is not None else None
    pins = solve_calc_preimage(tag, value, env.snapshot, env.pdg, env.program, domains=domains)
    return pins or {}


def _writer_guard_verdict(
    env: _TraceEnv,
    ri: int,
    tag: str,
    value: Any,
    reverse_result: ReverseResult,
    guard_expr: Any,
) -> str:
    """Tide-tables verdict for a candidate writer's guard under its own fire pins.

    Fixes the pins the writer itself forces to produce ``value``
    (:func:`_transition_fire_pins` — the
    inverted copy/affine source, never a borrowed pin) and enumerates the
    remaining guard operands over the ``DomainPrior``'s ``nd_domains`` (the
    prover-derived complete domains; a Bool resolves to ``(False, True)``, a
    missing domain punts inside the tide tables). Returns one of
    ``GUARD_DEAD``/``GUARD_SAT``/``GUARD_PUNT``.

    Memoized on ``(rung id, fire-pins, guard route key)``: the verdict is a pure
    function of those plus the trace-invariant snapshot/domains, so one enumeration
    per distinct writer/pin/guard suffices for the whole ``trace_back`` recursion.

    ``guard_verdict`` owns the complete-domain requirement before returning
    ``GUARD_DEAD``. This adapter owns only the writer's fire pins and trace-local
    memoization.
    """
    from pyrung.core.analysis.pilot.tide_tables import guard_verdict

    pins = _transition_fire_pins(env, tag, value, reverse_result)
    key = (ri, tuple(sorted(pins.items(), key=lambda kv: kv[0])), _expr_route_key(guard_expr))
    cached = env.guard_memo.get(key)
    if cached is not None:
        return cached

    nd_domains = env.prior.nd_domains if env.prior is not None else None
    verdict = guard_verdict(
        guard_expr,
        fixed=pins,
        snapshot=env.snapshot,
        pdg=env.pdg,
        program=env.program,
        domains=nd_domains,
    )
    env.guard_memo[key] = verdict
    return verdict


def _select_table_enablement_value(
    env: _TraceEnv,
    arms: list[TraceNode],
) -> _TraceSelection[TraceNode]:
    """Choose one value proved to satisfy a constant-table enablement gate."""

    alternatives: list[_TraceAlternative[TraceNode]] = []
    for arm in arms:
        nodes = [arm]
        has_no_dead_end = _route_judgment.route_has_no_dead_end(nodes)
        alternatives.append(
            _trace_alternative(
                choice=arm,
                nodes=nodes,
                rank=(
                    0 if has_no_dead_end else 1,
                    *_route_judgment.trace_score(nodes, env.pdg),
                ),
                env=env,
            )
        )
    return _select_trace_alternative(tuple(alternatives))


def _table_enablement_prereqs(
    env: _TraceEnv,
    ro: Any,
    tag: str,
    value: Any,
    reverse_result: ReverseResult,
    *,
    _visited: set[tuple[str, Any]],
    _ancestry: tuple[tuple[str, Any], ...],
    _depth: int,
) -> list[TraceNode]:
    """Prerequisites for an enablement flag decided by a constant-table predicate.

    A PackML transition (``copy(StateReq, StateCur)``, an affine
    ``math(StateReq + k, StateCur)``, or a decode ``copy(10, StateCur)`` gated on
    ``StateReq == 10``) is gated by ``isStateEnbl_Yes==1``, whose own writer is
    gated by ``stateMask[StateReq] & disabledMask[Mode] == 0``.  That predicate
    register is recomputed from ``StateReq`` every scan, so its snapshot value is
    stale w.r.t. the planned transition and trace would otherwise read the gate
    as satisfied.  The trigger is *semantic*, not idiom-shaped: whenever the
    transition's fire-time pins are soundly derivable
    (:func:`_transition_fire_pins` — the inverted data-flow source and/or the
    guard's own required conjuncts), consult the tide tables with those pins
    fixed and surface the steerable index — the mode — that makes the gate hold,
    as an ``Or`` whose cheapest arm trace drives.  No derivable pin ⇒ punt
    (never enumerate an unpinned predicate — that would surface prerequisites
    unconditioned on the actual transition).
    """
    sp = ro.sp_tree()
    if sp is None:
        return []
    pins = _transition_fire_pins(env, tag, value, reverse_result)

    from pyrung.core.analysis.pilot.tide_tables import solve_table_predicate

    domains = env.prior.nd_domains if env.prior is not None else None
    required = _condition_required_values(_sp_to_expr(sp))
    prereqs: list[TraceNode] = []
    seen_idx: set[str] = set()
    for flag_tag, flag_val in required:
        if flag_tag == tag or flag_tag in pins:
            continue
        # Fire-time pins for this flag's gate: the data-flow pin plus the
        # guard's *other* required conjuncts (a decode transition carries its
        # source pin in its own guard, not in data flow — those conjuncts hold
        # the scan the writer fires, so they are sound pins for the recomputed
        # predicate).  Nothing pinned means the planned transition constrains
        # nothing the tide tables could key on, so this path punts.
        fixed = dict(pins)
        for other_tag, other_val in required:
            if other_tag not in (tag, flag_tag) and other_tag not in fixed:
                fixed[other_tag] = other_val
        if not fixed:
            continue
        for pred_tag, op, bound in _flag_gate_comparisons(env, flag_tag, flag_val):
            sol = solve_table_predicate(
                pred_tag,
                bound,
                op,
                env.snapshot,
                env.pdg,
                env.program,
                fixed=fixed,
                domains=domains,
            )
            if sol is None:
                continue
            for idx_tag, idx_vals in sol.per_tag.items():
                if idx_tag in seen_idx or not idx_vals:
                    continue
                if any(_values_match(env.snapshot.get(idx_tag), v) for v in idx_vals):
                    continue  # already in a satisfying mode — gate genuinely holds
                seen_idx.add(idx_tag)
                arms = [
                    _trace_back(
                        env,
                        idx_tag,
                        v,
                        _visited=set(_visited),
                        _ancestry=_ancestry,
                        _depth=_depth + 1,
                    )
                    for v in idx_vals
                ]
                selection = _select_table_enablement_value(env, arms)
                selected = selection.chosen or selection.blocked_alternative
                if selected is None:
                    continue
                # A blocked value is retained only as the exact frontier. The
                # containing writer and action gates still own exclusion.
                selected.choice.data_flow = "enable"
                prereqs.append(selected.choice)
    return prereqs
