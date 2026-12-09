"""Check comparison semantics: domains, and monotone, reset, order, zero and stepper operands.

Ten rules run in one pass over every comparison in every rung condition. That covers
main, subroutines and branches, and both the ``Compare*`` leaf family and the
expression-tree ``ExprCompare``:

* ``CMP_ALWAYS_FALSE`` / ``CMP_ALWAYS_TRUE`` — a comparison has one truth value
  over complete declared or producer-derived domains. **warning** / **info**.

* ``CMP_EQ_ON_MONOTONE`` — ``==`` / ``!=`` against a self-advancing register
  (a timer's ``Acc``, a counter accumulator).  The register steps by ``rate_per_scan``
  each scan and can jump *over* the compared value between scans, so the equality
  may never latch.  **warning**.  The ``== 0`` / ``!= 0`` floor check is edge-safe and
  exempt.

* ``CMP_EQ_ON_COMPUTED_REAL`` — ``==`` / ``!=`` where a side is a REAL the ladder
  computes: written by ``math()`` (directly, or through a ``copy()`` of such a REAL) or
  an inline computed REAL expression.  Rounding can step over the exact value.  The
  ``mean()`` of a short Int, Word or Bool range is exact, and so is that mean plus or
  minus an integer.  It is flagged only against a value that the mean cannot equal
  exactly, such as 3.3333 against the mean of three slots.  A longer range is flagged
  against any value, because its sum can pass 2**22, where a P1AM float rounds.
  A REAL nothing writes (analog input, setpoint), one only ``copy()``-ed from a
  constant or integer, and ``== 0`` / ``!= 0`` are exempt; ordered compares are
  never flagged.  **advisory**.

* ``CMP_TRUE_AT_RESET`` — an ordered comparison that is TRUE at the accumulator's
  reset value (``Acc = 0``) and FALSE at the crossing: the exact complement of a
  completion check, firing a spurious pulse on every state entry where ``Acc``
  resets.  Gated to up-from-zero accumulators with the comparand matching the
  configured preset — zero false positives.  **warning**.

* ``CMP_STATIC_ON_LEFT`` — the operand-order convention: the moving value on the
  left, the threshold on the right.  This is always an **advisory** because reversing
  both the operands and operator preserves the program's behavior.  Confidence only
  sharpens the wording.  ``==`` and ``!=`` are exempt because their order conveys no
  direction.  A monotone register on the right that is true at reset escalates
  through ``CMP_TRUE_AT_RESET`` instead.

* ``CMP_OPERAND_NO_WRITER`` — a numeric tag used directly in a comparison has no
  ladder writer.  Explicit defaults, external inputs, physical inputs, read-only
  constants, and numeric ``==``/``!= 0``/``1`` Boolean conventions are exempt.
  The missing source may be intentional, so this is an **advisory**.

* ``CMP_PRESET_STAYS_ZERO`` — the same high-confidence check for a tag-valued
  preset of a timer, a counter, a drum step, or a debounce, flasher or timed coil.
  A drum step whose preset stays 0 ends at once.  Literal zero remains an
  intentional, supported elapsed-accumulator idiom and is exempt.  **warning**.

* ``CMP_STEPPER_VALUE_NOT_SET`` — a discrete stepping tag is tested for
  equality with a numeric value that none of its fully understood direct or
  indirect producers can establish.  Unknown writer paths punt rather than
  speculate.  **warning**.

* ``CMP_REPEATED_STATE_VALUE`` — repeated equality checks against the same
  discrete numeric values have become hard to read or maintain as raw numbers.
  Suggests a named read-only reference or one mapped Bool status tag.  **advisory**.

"Dynamic" (belongs on the left) is any program-written tag, self-advancing register,
or inline computed expression; "static" is a literal, an ``S.`` constant, or any
never-written tag (an external sensor and an HMI setpoint both land here — the rule
does not classify measurement vs threshold, it grades the finding by confidence).
Math-derived provenance is recovered via shared affine analysis and sharpens the
message without changing the verdict.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, assert_never

from pyrung.core.analysis.affine import extract_forward_affine
from pyrung.core.analysis.write_sites import instruction_written_tags
from pyrung.core.condition import (
    AllCondition,
    AnyCondition,
    CompareEq,
    CompareGe,
    CompareGt,
    CompareLe,
    CompareLt,
    CompareNe,
)
from pyrung.core.expression import (
    ExprCompare,
    Expression,
    LiteralExpr,
    TagExpr,
)
from pyrung.core.instruction.operands import ConstArg, ExprArg, PointerArg, TagArg
from pyrung.core.tag import ImmediateRef, Tag, TagType
from pyrung.core.validation._common import (
    RungLoc,
    _collect_write_sites,
    iter_rungs,
    site_frame,
    walk_instructions,
)
from pyrung.core.validation.display import FindingDisplay, Frame, _FindingTextMixin
from pyrung.core.validation.render import (
    caret_of,
    operand_name,
    with_rung_line,
)
from pyrung.core.validation.render import (
    render_expr as render_source_expr,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pyrung.core.analysis.pdg import ProgramGraph
    from pyrung.core.condition import Condition
    from pyrung.core.instruction.advance import AdvanceProfile
    from pyrung.core.program import Program
    from pyrung.core.validation.context import ValidationContext
    from pyrung.core.validation.severity import Severity

CMP_EQ_ON_MONOTONE = "CMP_EQ_ON_MONOTONE"
CMP_EQ_ON_COMPUTED_REAL = "CMP_EQ_ON_COMPUTED_REAL"
CMP_TRUE_AT_RESET = "CMP_TRUE_AT_RESET"
CMP_STATIC_ON_LEFT = "CMP_STATIC_ON_LEFT"
CMP_OPERAND_NO_WRITER = "CMP_OPERAND_NO_WRITER"
CMP_PRESET_STAYS_ZERO = "CMP_PRESET_STAYS_ZERO"
CMP_STEPPER_VALUE_NOT_SET = "CMP_STEPPER_VALUE_NOT_SET"
CMP_REPEATED_STATE_VALUE = "CMP_REPEATED_STATE_VALUE"
CMP_ALWAYS_FALSE = "CMP_ALWAYS_FALSE"
CMP_ALWAYS_TRUE = "CMP_ALWAYS_TRUE"

_NUMERIC_TAG_TYPES = frozenset({TagType.INT, TagType.DINT, TagType.REAL, TagType.WORD})
_DISCRETE_NUMERIC_TAG_TYPES = frozenset({TagType.INT, TagType.DINT, TagType.WORD})

# Repeated-state advice is deliberately statistical. Keep every tuning knob here
# so the rule can be made quieter or more eager without hunting through its logic.
_REPEATED_STATE_SINGLE_VALUE_MIN_RUNGS = 4
_REPEATED_STATE_BREADTH_MIN_VALUES = 2
_REPEATED_STATE_BREADTH_MIN_RUNGS_PER_VALUE = 2
_REPEATED_STATE_DISPERSION_MIN_RUNGS = 2
_REPEATED_STATE_CROSS_SCOPE_MIN_SCOPES = 2
_REPEATED_STATE_MIN_INTERVENING_RUNGS = 8
_REPEATED_STATE_BOOLISH_VALUES = frozenset({0, 1})

_SYMBOL_BY_CLASS: dict[type, str] = {
    CompareEq: "==",
    CompareNe: "!=",
    CompareLt: "<",
    CompareLe: "<=",
    CompareGt: ">",
    CompareGe: ">=",
}

# Operator with the two operands swapped (``a < b`` ⟺ ``b > a``).
_FLIP: dict[str, str] = {
    "==": "==",
    "!=": "!=",
    "<": ">",
    ">": "<",
    "<=": ">=",
    ">=": "<=",
}

_COMPARE_VALUE: dict[str, Any] = {
    "==": lambda left, right: left == right,
    "!=": lambda left, right: left != right,
    "<": lambda left, right: left < right,
    "<=": lambda left, right: left <= right,
    ">": lambda left, right: left > right,
    ">=": lambda left, right: left >= right,
}

# ---------------------------------------------------------------------------
# Normalised comparison model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Operand:
    """One side of a comparison, classified for both compare families.

    ``kind`` ∈ ``"tag"`` | ``"literal"`` | ``"computed"`` | ``"opaque"``.  ``name``
    is the tag name (``kind == "tag"``), ``value`` the literal (``kind ==
    "literal"``), ``raw`` the source object for rendering computed expressions.
    """

    kind: str
    name: str | None
    value: Any
    raw: Any


@dataclass(frozen=True)
class _Compare:
    """A single comparison lifted out of a rung condition."""

    rung_loc: RungLoc
    op: str
    left: _Operand
    right: _Operand
    cond: Condition  # identity is the dedup key across the three passes
    rung_conds: tuple[Condition, ...]  # the enclosing rung's conditions, for `with rung(...)`

    @property
    def loc(self) -> str:
        return self.rung_loc.compact


def _operand_of(value: Any) -> _Operand:
    """Classify a ``Compare*`` operand (a Tag, ImmediateRef, Expression, or literal)."""
    if isinstance(value, ImmediateRef):
        value = value.value
    if isinstance(value, Tag):
        return _Operand("tag", value.name, None, value)
    if isinstance(value, Expression):
        return _operand_of_expr(value)
    if isinstance(value, (int, float)):
        return _Operand("literal", None, value, value)
    return _Operand("opaque", None, None, value)


def _operand_of_expr(expr: Expression) -> _Operand:
    """Classify an ``ExprCompare`` side (an expression tree)."""
    if isinstance(expr, TagExpr):
        return _Operand("tag", expr.tag.name, None, expr)
    if isinstance(expr, LiteralExpr):
        return _Operand("literal", None, expr.value, expr)
    # Arithmetic, math/shift functions and range aggregates: a computed value.
    return _Operand("computed", None, None, expr)


def _render(op: _Operand) -> str:
    if op.kind == "tag":
        if isinstance(op.raw, Tag):
            return operand_name(op.raw)
        if isinstance(op.raw, TagExpr):
            return operand_name(op.raw.tag)
        return op.name or "?"
    if op.kind == "literal":
        return str(op.value)
    if op.kind == "computed":
        return _render_expr(op.raw)
    return "?"


def _render_expr(expr: Any) -> str:
    return render_source_expr(expr)


def _render_compare(cmp: _Compare) -> str:
    return f"{_render(cmp.left)} {cmp.op} {_render(cmp.right)}"


def _operand_domain(
    operand: _Operand,
    domains: dict[str, tuple[Any, ...]],
) -> tuple[Any, ...] | None:
    if operand.kind == "literal":
        return (operand.value,)
    if operand.kind == "tag" and operand.name is not None:
        return domains.get(operand.name)
    return None


def _constant_result(
    cmp: _Compare,
    domains: dict[str, tuple[Any, ...]],
) -> bool | None:
    """Return a comparison's sole truth value, or None when it can vary."""
    if cmp.left.kind == "tag" and cmp.right.kind == "tag" and cmp.left.name == cmp.right.name:
        domain = domains.get(cmp.left.name)
        if domain is None:
            return None
        outcomes: set[bool] = set()
        for value in domain:
            try:
                outcomes.add(bool(_COMPARE_VALUE[cmp.op](value, value)))
            except (TypeError, ValueError):
                return None
            if len(outcomes) > 1:
                return None
        return next(iter(outcomes)) if outcomes else None
    left = _operand_domain(cmp.left, domains)
    right = _operand_domain(cmp.right, domains)
    if left is None or right is None:
        return None
    outcomes: set[bool] = set()
    for left_value in left:
        for right_value in right:
            try:
                outcomes.add(bool(_COMPARE_VALUE[cmp.op](left_value, right_value)))
            except (TypeError, ValueError):
                return None
            if len(outcomes) > 1:
                return None
    return next(iter(outcomes)) if outcomes else None


def _format_domain_values(domain: tuple[Any, ...], tag: Tag | None = None) -> str:
    """Render a closed domain compactly: ``0..90``, ``1, 3, 5``, or an elided list.

    A small ``choices`` domain keeps its labels (``0 ('Idle'), 1 ('Run')``) so the
    reader sees the named states rather than bare numbers.
    """
    values = list(domain)
    if tag is not None and tag.choices and len(values) <= 8:
        return ", ".join(_choice_value(tag, v) for v in values)
    ints = [v for v in values if isinstance(v, int) and not isinstance(v, bool)]
    if len(ints) == len(values) and len(values) > 1:
        ordered = sorted(ints)
        if ordered[-1] - ordered[0] == len(ordered) - 1:
            return f"{ordered[0]}..{ordered[-1]}"
        values = ordered
    if len(values) <= 8:
        return ", ".join(str(v) for v in values)
    shown = (*values[:5], "...", *values[-2:])
    return f"{', '.join(str(v) for v in shown)} ({len(values)} values)"


def _writer_locations(name: str, graph: Any) -> str:
    """``Main:R2, Main:R7`` for the rungs that write *name* (``...`` past three)."""
    from pyrung.core.validation._common import compact_location

    nodes = sorted(graph.writers_of.get(name) or ())
    locs = [
        compact_location(n.scope, n.subroutine, n.rung_index, n.branch_path)
        for n in (graph.rung_nodes[i] for i in nodes)
    ]
    if len(locs) > 3:
        locs = [*locs[:3], "..."]
    return ", ".join(locs)


def _missing_writer_hint(tag: Tag) -> str:
    return f"set {operand_name(tag)} in the ladder, or mark it external"


def _domain_provenance(tag: Tag, domain: tuple[Any, ...], graph: Any) -> tuple[str, str]:
    """``(why the domain is closed, how to widen it)`` for one operand tag.

    The domain is closed either by a declaration on the tag (``choices``,
    ``min``/``max``, Bool) or because every ladder writer is understood.  The
    hint names which, so the engineer knows whether to fix the declaration or the
    writers.
    """
    from pyrung.core.analysis.value_domains import declared_value_domain

    name = operand_name(tag)
    values = _format_domain_values(domain, tag)
    if declared_value_domain(tag) is not None:
        if tag.type is TagType.BOOL:
            return f"{name} is a Bool", "change the comparison"
        if tag.choices:
            return (
                f"{name}'s choices are declared on the tag",
                f"change the comparison or add the value to {name}'s choices",
            )
        return (
            f"{name} is declared min={tag.min}, max={tag.max}",
            f"change the comparison or widen {name}'s min/max",
        )
    if tag.readonly:
        return f"{name} is readonly and always {values}", "change the comparison"
    writers = _writer_locations(tag.name, graph)
    if not writers:
        return "", _missing_writer_hint(tag)
    return (
        f"{name} is only written at {writers}",
        f"change the comparison or write the expected value to {name}",
    )


def _constant_display(
    cmp: _Compare,
    result: bool,
    domains: dict[str, tuple[Any, ...]],
    graph: Any,
) -> FindingDisplay:
    """Explain a one-valued comparison by naming each operand's closed domain."""
    verdict = "always true" if result else "always false"
    seen: set[str] = set()
    reasons: list[str] = []
    fixes: list[str] = []
    labels: list[str] = []
    for operand in (cmp.left, cmp.right):
        tag = _operand_tag(operand)
        if tag is None or tag.name in seen or tag.name not in domains:
            continue
        seen.add(tag.name)
        domain = domains[tag.name]
        reason, fix = _domain_provenance(tag, domain, graph)
        if reason:
            reasons.append(reason)
        fixes.append(fix)
        labels.append(f"{operand_name(tag)} is only {_format_domain_values(domain, tag)}")
    label = f"{verdict}: {'; '.join(labels)}" if labels else verdict
    if result:
        hint = "remove the redundant comparison"
    else:
        hint = fixes[0] if len(fixes) == 1 else "change the comparison or the operands' domains"
    if reasons:
        hint = f"{'; '.join(reasons)}; {hint}"
    return FindingDisplay(
        code=CMP_ALWAYS_TRUE if result else CMP_ALWAYS_FALSE,
        severity="info" if result else "warning",
        frames=(_cmp_frame(cmp, label),),
        hint=hint,
    )


def _iter_compares(program: Program) -> Iterator[_Compare]:
    """Yield every comparison in every rung condition, both compare families."""
    for loc, rung in iter_rungs(program):
        conds = tuple(rung._conditions)
        for cond in conds:
            yield from _compares_in(loc, cond, conds)


def _compares_in(
    loc: RungLoc, cond: Condition, rung_conds: tuple[Condition, ...]
) -> Iterator[_Compare]:
    if isinstance(cond, (AllCondition, AnyCondition)):
        for sub in cond.conditions:
            yield from _compares_in(loc, sub, rung_conds)
    elif isinstance(cond, (CompareEq, CompareNe, CompareLt, CompareLe, CompareGt, CompareGe)):
        yield _Compare(
            loc,
            _SYMBOL_BY_CLASS[type(cond)],
            _operand_of(cond.tag),
            _operand_of(cond.value),
            cond,
            rung_conds,
        )
    elif isinstance(cond, ExprCompare):
        yield _Compare(
            loc,
            cond.symbol,
            _operand_of_expr(cond.left),
            _operand_of_expr(cond.right),
            cond,
            rung_conds,
        )


# ---------------------------------------------------------------------------
# Program-level indexes
# ---------------------------------------------------------------------------


def _acc_index(program: Program) -> dict[str, AdvanceProfile]:
    """Map scalar advance coordinates to their instruction profiles."""
    index: dict[str, AdvanceProfile] = {}
    for instr in walk_instructions(program):
        profile = instr.advance_profile()
        if profile is not None and profile.accumulator is not None and profile.linear is not None:
            index[profile.accumulator.name] = profile
    return index


def _written_names(graph: ProgramGraph) -> set[str]:
    """Every tag name a rung may write, a write through a pointer included."""
    return {name for name, nodes in graph.writers_of.items() if nodes} | set(
        graph.unlisted_written()
    )


def _calc_derived_names(program: Program) -> set[str]:
    """Tag names that are the product of a calculation (Math expr or affine transform).

    Reuses shared affine analysis so an identity ``copy`` is
    excluded while a ``dest = src ± k`` / Math expression is admitted.
    """
    from pyrung.core.instruction.calc import CalcInstruction

    names: set[str] = set()
    for instr in walk_instructions(program):
        affine = extract_forward_affine(instr)
        non_identity = affine is not None and (affine[1] != 1 or affine[2] != 0)
        if isinstance(instr, CalcInstruction) or non_identity:
            names.update(tag.name for tag in instruction_written_tags(instr))
    return names


# Every float on pyrung's targets holds each integer below this limit exactly.  A CLICK
# REAL is a 32-bit float, exact below 2**24.  A CircuitPython float on the P1AM has 30
# bits, exact below about 2**22.
_EXACT_FLOAT_LIMIT = 2**22

# The largest magnitude that a tag of each integer type holds.
_INTEGER_BOUNDS = {"BOOL": 1, "INT": 32_768, "WORD": 65_535, "DINT": 2**31}


@dataclass(frozen=True)
class _Mean:
    """A value built from the ``mean()`` of integer ranges and integers alone.

    *lengths* lists the slot count of each mean, with None for a range with pointer
    bounds.  *bound* is the largest magnitude that the value can reach.
    """

    lengths: frozenset[int | None]
    bound: int

    def join(self, other: _Mean) -> _Mean:
        return _Mean(self.lengths | other.lengths, max(self.bound, other.bound))


def _integer_term_bound(expr: Any) -> int | None:
    """Return the largest magnitude of *expr* if it is an integer constant or tag, else None."""
    from pyrung.core.expression import LiteralExpr, TagExpr

    match expr:
        case LiteralExpr(value=bool()):
            return None
        case LiteralExpr(value=int() as value):
            return abs(value)
        case LiteralExpr(value=float() as value) if value.is_integer():
            return int(abs(value))
        case TagExpr(tag=tag):
            return _INTEGER_BOUNDS.get(tag.type.name)
    return None


def _mean_of(expr: Any) -> _Mean | None:
    """Return *expr* as a :class:`_Mean`, or None if it holds anything but means and integers.

    A mean passes through ``+`` and ``-`` with an integer, unary minus and ``abs()``.  It
    passes through ``*`` by an integer only when each slot count is a power of two.  Then
    the mean has an exact binary value.  The mean of 49 slots times 49 can round to
    0.9999999999999999 instead of 1.
    """
    from pyrung.core.expression import BinaryExpr, RangeAggregateExpr, UnaryExpr
    from pyrung.core.memory_block import BlockRange

    match expr:
        case RangeAggregateExpr(kind="mean", block_range=span):
            type_name = getattr(getattr(getattr(span, "block", None), "type", None), "name", None)
            bound = _INTEGER_BOUNDS.get(type_name)
            if bound is None:
                return None
            return _Mean(frozenset({len(span) if isinstance(span, BlockRange) else None}), bound)
        case UnaryExpr(symbol="-" | "abs", operand=operand):
            return _mean_of(operand)
        case BinaryExpr(symbol="+" | "-" | "*" as symbol, left=left, right=right):
            mean, term = _mean_of(left), _integer_term_bound(right)
            if mean is None:
                mean, term = _mean_of(right), _integer_term_bound(left)
            if mean is None or term is None:
                return None
            if symbol != "*":
                return _Mean(mean.lengths, mean.bound + term)
            if all(n is not None and n & (n - 1) == 0 for n in mean.lengths):
                return _Mean(mean.lengths, mean.bound * term)
    return None


def _join_held(old: _Mean | None, new: _Mean | None) -> _Mean | None:
    """Return what a REAL holds when one writer stores *old* and another stores *new*."""
    if old is None or new is None:
        return None
    return old.join(new)


def _computed_real_names(program: Program) -> dict[str, _Mean | None]:
    """Return each REAL tag that the ladder computes, mapped to what it holds.

    A tag counts if it receives a float ``math()`` result, or a ``copy()`` of one,
    followed to a fixed point. A REAL that is only copied from constants or integer
    tags, or never written, is not in the map.  A REAL that holds only the ``mean()``
    of integer ranges, and integers, maps to a :class:`_Mean`.  Any other REAL maps to
    None.
    """
    from pyrung.core.expression import may_be_float
    from pyrung.core.instruction.calc import CalcInstruction
    from pyrung.core.instruction.data_transfer import CopyInstruction

    names: dict[str, _Mean | None] = {}

    def add(name: str, held: _Mean | None) -> bool:
        joined = _join_held(names[name], held) if name in names else held
        if name in names and names[name] == joined:
            return False
        names[name] = joined
        return True

    copies: list[tuple[str, str]] = []
    for instr in walk_instructions(program):
        match instr:
            case CalcInstruction(dest=TagArg(tag=dest)) if dest.type is TagType.REAL:
                if may_be_float(instr.expression):
                    add(dest.name, _mean_of(instr.expression))
            case CopyInstruction(dest=TagArg(tag=dest)) if dest.type is TagType.REAL:
                match instr.source:
                    case TagArg(tag=source):
                        if source.type is TagType.REAL:
                            copies.append((source.name, dest.name))
                    case ExprArg(expr=expr):
                        if may_be_float(expr):
                            add(dest.name, _mean_of(expr))
                    case PointerArg() | ConstArg():
                        pass
                    case _:
                        assert_never(instr.source)
    changed = True
    while changed:
        changed = False
        for src, dst in copies:
            if src in names and add(dst, names[src]):
                changed = True
    return names


def _computed_real_operand(
    op: _Operand, computed_reals: dict[str, _Mean | None]
) -> tuple[_Operand, _Mean | None] | None:
    """Return *op* and what it holds if it is a computed REAL, else None."""
    from pyrung.core.expression import may_be_float

    if op.kind == "tag":
        if op.name not in computed_reals:
            return None
        return op, computed_reals[op.name]
    if op.kind == "computed" and may_be_float(op.raw):
        return op, _mean_of(op.raw)
    return None


def _mean_compares_exactly(mean: _Mean, other: _Operand) -> bool:
    """Return True if ``==`` between *mean* and *other* gives the exact answer on every target.

    A mean of n integers is k / n, and the division rounds correctly.  Each slot count n
    must be known, and the largest sum, the bound times n, must be below
    ``_EXACT_FLOAT_LIMIT``.  Then every value on the way is exact, and the mean equals an
    integer exactly when k / n is that integer.  It equals a fraction c exactly when c
    times n is an integer for each n.  On a longer range, two means can lie closer
    together than a float can tell apart, so a long range is never exempt.  Neither is a
    Dint mean, which can exceed the limit, or a range with pointer bounds.
    """
    from fractions import Fraction
    from math import isfinite

    from pyrung.core.expression import INTEGER_TAG_TYPE_NAMES

    if not all(n is not None and mean.bound * n < _EXACT_FLOAT_LIMIT for n in mean.lengths):
        return False
    if other.kind == "literal":
        value = other.value
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
            return False
        exact = Fraction(value)
        return all((exact * n).denominator == 1 for n in mean.lengths if n is not None)
    tag = _operand_tag(other)
    return tag is not None and tag.type.name in INTEGER_TAG_TYPE_NAMES


def _computed_real_eq_display(
    cmp: _Compare, operand: _Operand, other: _Operand, mean: _Mean | None
) -> FindingDisplay:
    from pyrung.core.expression import RangeAggregateExpr

    name = _render(operand)
    if mean is None:
        label = f"{name} is a computed REAL"
        hint = (
            f"rounding can step over the exact value: compare {name} with a range "
            f"(>= and <= together) or a tolerance instead of {cmp.op}"
        )
    else:
        if operand.kind != "computed":
            label = f"{name} holds a mean of integers"
        elif isinstance(operand.raw, RangeAggregateExpr):
            label = f"{name} is a mean of integers"
        else:
            label = f"{name} is computed from a mean of integers"
        hint = (
            f"a mean of integers can be a fraction or round, so it may never equal "
            f"{_render(other)} exactly: compare {name} with a range (>= and <= together) "
            f"or a tolerance instead of {cmp.op}"
        )
    return FindingDisplay(
        code=CMP_EQ_ON_COMPUTED_REAL,
        severity="advisory",
        frames=(_cmp_frame(cmp, label),),
        hint=hint,
    )


# ---------------------------------------------------------------------------
# Operand classification
# ---------------------------------------------------------------------------


def _is_dynamic(op: _Operand, written: set[str], acc: dict[str, AdvanceProfile]) -> bool:
    """True when the operand is a value the program produces: written or self-advancing."""
    if op.kind == "computed":
        return True
    if op.kind == "tag":
        return op.name in written or op.name in acc
    return False


def _is_static(op: _Operand, written: set[str], acc: dict[str, AdvanceProfile]) -> bool:
    """True when the operand is not program-produced: a literal or a never-written tag.

    Deliberately coarse: an external sensor input and an HMI setpoint both land here
    because neither is written by the ladder.  The rule does not pretend to tell a
    live measurement from a threshold; that ambiguity is reflected in the wording
    (see :func:`_static_on_left_finding`), not by trying to classify it away.
    """
    if op.kind == "literal":
        return True
    if op.kind == "tag":
        return op.name not in written and op.name not in acc
    return False


def _is_calc(op: _Operand, calc: set[str]) -> bool:
    if op.kind == "computed":
        return True
    return op.kind == "tag" and op.name in calc


# ---------------------------------------------------------------------------
# Operand sources and zero-preset establishment
# ---------------------------------------------------------------------------


def _operand_tag(op: _Operand) -> Tag | None:
    """Return the direct tag represented by *op*, if it is one."""
    if isinstance(op.raw, Tag):
        return op.raw
    if isinstance(op.raw, TagExpr):
        return op.raw.tag
    return None


def _tag_stays_zero(tag: Tag, graph: Any) -> bool:
    """Return True if *tag* provably stays at numeric zero inside the ladder.

    pyrung gives every numeric tag a real zero initialization value. The defect that this
    rule targets is narrower than ordinary "use before initialization". The tag has no
    ladder writer at all, so that zero never changes. A configured default, a tag that
    the outside writes (see ``ProgramGraph.written_from_outside``) or a read-only zero
    constant carries explicit intent, and this rule leaves it alone.
    """
    if (
        tag.type not in _NUMERIC_TAG_TYPES
        or tag.default != 0
        or getattr(tag, "has_explicit_default", False)
    ):
        return False
    if tag.readonly or graph.written_from_outside(tag.name):
        return False
    return not graph.may_be_written(tag.name)


def _tag_has_no_writer(tag: Tag, graph: Any) -> bool:
    """Whether *tag* is an undeclared numeric source with no ladder writer."""
    if tag.type not in _NUMERIC_TAG_TYPES or getattr(tag, "has_explicit_default", False):
        return False
    if tag.readonly or graph.written_from_outside(tag.name):
        return False
    return not graph.may_be_written(tag.name)


def _no_writer_operand(cmp: _Compare, graph: Any) -> tuple[_Operand, Tag] | None:
    """Prefer the conventional right-hand bound, then check the left operand."""
    if _is_boolish_numeric_compare(cmp):
        return None
    for operand in (cmp.right, cmp.left):
        tag = _operand_tag(operand)
        if tag is not None and _tag_has_no_writer(tag, graph):
            return operand, tag
    return None


def _is_boolish_numeric_compare(cmp: _Compare) -> bool:
    """Whether a numeric comparison is being used as a Boolean convention."""
    if cmp.op not in ("==", "!="):
        return False
    for tag_operand, literal_operand in ((cmp.left, cmp.right), (cmp.right, cmp.left)):
        tag = _operand_tag(tag_operand)
        value = literal_operand.value
        if (
            tag is not None
            and tag.type in _NUMERIC_TAG_TYPES
            and literal_operand.kind == "literal"
            and not isinstance(value, bool)
            and value in (0, 1)
        ):
            return True
    return False


def _is_default_only_boolish_compare(cmp: _Compare, graph: Any) -> bool:
    """An unwritten zero default alone does not make a writable numeric flag constant."""
    from pyrung.core.analysis.value_domains import declared_value_domain

    if not _is_boolish_numeric_compare(cmp):
        return False
    return any(
        tag is not None
        and not tag.readonly
        and tag.default == 0
        and not graph.may_be_written(tag.name)
        and not graph.written_from_outside(tag.name)
        and declared_value_domain(tag) is None
        for tag in (_operand_tag(cmp.left), _operand_tag(cmp.right))
    )


def _accumulated_presets(
    instr: Any,
) -> tuple[tuple[Tag, tuple[TagArg | ConstArg | None, ...]], ...]:
    """Return each accumulator of *instr* with the presets that it counts to.

    Return an empty tuple for an instruction that counts to no preset.
    """
    from pyrung.core.instruction.counters import CountDownInstruction, CountUpInstruction
    from pyrung.core.instruction.drums import _TimedDrumInstruction
    from pyrung.core.instruction.out_variants import (
        DebounceInstruction,
        FlasherInstruction,
        TimedInstruction,
    )
    from pyrung.core.instruction.timers import OffDelayInstruction, OnDelayInstruction

    match instr:
        case (
            OnDelayInstruction()
            | OffDelayInstruction()
            | CountUpInstruction()
            | CountDownInstruction()
        ):
            return ((instr.accumulator.tag, (instr.preset,)),)
        case _TimedDrumInstruction():
            return ((instr.accumulator.tag, tuple(instr.presets)),)
        case DebounceInstruction() | FlasherInstruction():
            return (
                (instr.on_acc.tag, (instr.on_preset,)),
                (instr.off_acc.tag, (instr.off_preset,)),
            )
        case TimedInstruction():
            return ((instr.timer_acc.tag, (instr.on_preset,)),)
        case _:
            return ()


def _preset_sites(program: Program, graph: Any) -> list[tuple[Any, Tag, Tag]]:
    """Return ``(write_site, preset_tag, accumulator)`` for each preset that stays 0.

    The instructions are timers, counters, time drums and the debounce, flasher and
    timed coils.  Each pair of an accumulator and a preset tag appears once.
    """
    sites: list[tuple[Any, Tag, Tag]] = []
    seen: set[int] = set()
    for site in _collect_write_sites(program):
        instr = site.instruction
        accumulated = _accumulated_presets(instr)
        if not accumulated or id(instr) in seen:
            continue
        # _collect_write_sites emits a site for each tag that the instruction writes.
        # The first accumulator's site anchors the finding.
        if site.target_name != accumulated[0][0].name:
            continue
        seen.add(id(instr))
        for acc, presets in accumulated:
            named: set[str] = set()
            for preset in presets:
                match preset:
                    case TagArg(tag=tag) if tag.name not in named:
                        if _tag_stays_zero(tag, graph):
                            sites.append((site, tag, acc))
                        named.add(tag.name)
                    case TagArg() | ConstArg() | None:
                        pass
                    case _:
                        assert_never(preset)
    return sites


def _preset_display(site: Any, preset: Tag) -> FindingDisplay:
    from pyrung.core.instruction.drums import _TimedDrumInstruction
    from pyrung.core.validation.render import OUT_COIL_SIDES

    name = operand_name(preset)
    label = "preset stays 0"
    # A drum's line does not show its presets, so the hint names the tag.
    if isinstance(site.instruction, _TimedDrumInstruction):
        hint = (
            f"step preset {name} stays 0, so the step ends at once. Set it to the "
            "step's intended time, or mark it external"
        )
    elif type(site.instruction).__name__ in OUT_COIL_SIDES:
        hint = f"set {name} to the intended time, or mark it external"
    else:
        hint = f"set {name} to the intended delay or count, or mark it external"
    return FindingDisplay(
        code=CMP_PRESET_STAYS_ZERO,
        severity="warning",
        frames=(site_frame(site, caret_token=name, caret_label=label),),
        hint=hint,
    )


def _no_writer_operand_display(cmp: _Compare, operand: _Operand, tag: Tag) -> FindingDisplay:
    header = with_rung_line(cmp.rung_conds)
    token = _render(operand)
    span = caret_of(header, token)
    frame = Frame(
        location=cmp.loc,
        lines=(header,),
        caret=(0, span[0], span[1]) if span else None,
        caret_label="no ladder writer" if span else "",
    )
    return FindingDisplay(
        code=CMP_OPERAND_NO_WRITER,
        severity="advisory",
        frames=(frame,),
        hint=_missing_writer_hint(tag),
    )


def _stepper_value_display(
    cmp: _Compare,
    tag_operand: _Operand,
    literal_operand: _Operand,
    domain: tuple[Any, ...],
) -> FindingDisplay:
    if len(domain) <= 8:
        values = ", ".join(str(value) for value in domain)
    else:
        shown = (*domain[:5], "...", *domain[-2:])
        values = f"{', '.join(str(value) for value in shown)} ({len(domain)} values)"
    header = with_rung_line(cmp.rung_conds)
    literal = _render(literal_operand)
    span = caret_of(header, literal)
    frame = Frame(
        location=cmp.loc,
        lines=(header,),
        caret=(0, span[0], span[1]) if span else None,
        caret_label=f"{_render(tag_operand)} never set to {literal}" if span else "",
    )
    return FindingDisplay(
        code=CMP_STEPPER_VALUE_NOT_SET,
        severity="warning",
        frames=(frame,),
        hint=(
            f"{_render(tag_operand)} is established as: {values}; "
            "check the comparison or add the missing copy"
        ),
    )


def _unset_stepper_value(
    cmp: _Compare,
    stepping: frozenset[str],
    produced_domains: dict[str, tuple[Any, ...]],
) -> tuple[_Operand, _Operand, tuple[Any, ...]] | None:
    """Return a fully evidenced missing equality value, otherwise punt.

    Ordered comparisons are intentionally excluded: ``State >= 3`` can be
    useful even when a discrete state register jumps from 2 to 4.  ``!=`` is
    also excluded because defensive exclusions are commonly intentional and a
    warning there would be more pedantic than useful.
    """
    if cmp.op != "==":
        return None
    for tag_operand, literal_operand in ((cmp.left, cmp.right), (cmp.right, cmp.left)):
        if (
            tag_operand.kind != "tag"
            or tag_operand.name not in stepping
            or literal_operand.kind != "literal"
            or isinstance(literal_operand.value, bool)
            or not isinstance(literal_operand.value, (int, float))
        ):
            continue
        domain = produced_domains.get(tag_operand.name)
        if domain is not None and literal_operand.value not in domain:
            return tag_operand, literal_operand, domain
    return None


# ---------------------------------------------------------------------------
# Repeated state-value comparisons
# ---------------------------------------------------------------------------

_RungKey = tuple[str, str | None, int]
_ScopeKey = tuple[str, str | None]


def _rung_key(cmp: _Compare) -> _RungKey:
    loc = cmp.rung_loc
    return loc.scope, loc.subroutine, loc.rung_index


def _scope_key(cmp: _Compare) -> _ScopeKey:
    loc = cmp.rung_loc
    return loc.scope, loc.subroutine


def _state_literal_pair(cmp: _Compare) -> tuple[Tag, int] | None:
    """Return a direct discrete-tag equality and its integer literal."""
    if cmp.op != "==":
        return None
    for tag_operand, literal_operand in ((cmp.left, cmp.right), (cmp.right, cmp.left)):
        tag = _operand_tag(tag_operand)
        value = literal_operand.value
        if (
            tag is not None
            and tag.type in _DISCRETE_NUMERIC_TAG_TYPES
            and literal_operand.kind == "literal"
            and isinstance(value, int)
            and not isinstance(value, bool)
        ):
            return tag, value
    return None


def _dedupe_top_level_rungs(compares: list[_Compare]) -> list[_Compare]:
    """Keep one comparison per top-level rung, collapsing parallel branches."""
    seen: set[_RungKey] = set()
    unique: list[_Compare] = []
    for cmp in compares:
        key = _rung_key(cmp)
        if key not in seen:
            seen.add(key)
            unique.append(cmp)
    return unique


def _scope_label(scope: _ScopeKey) -> str:
    return "Main" if scope[0] == "main" else scope[1] or "subroutine"


def _state_value_dispersion_reasons(
    value: int,
    sites: list[_Compare],
    all_sites: dict[int, list[_Compare]],
    tag: Tag,
) -> list[str]:
    if len(sites) < _REPEATED_STATE_DISPERSION_MIN_RUNGS:
        return []

    scopes = {_scope_key(cmp) for cmp in sites}
    if len(scopes) >= _REPEATED_STATE_CROSS_SCOPE_MIN_SCOPES:
        names = ", ".join(_scope_label(scope) for scope in sorted(scopes))
        return [f"{_choice_value(tag, value)} is compared in {names}"]

    scope = next(iter(scopes))
    rung_indexes = sorted(cmp.rung_loc.rung_index for cmp in sites)
    reasons: list[str] = []
    largest_gap = max(
        (right - left - 1 for left, right in zip(rung_indexes, rung_indexes[1:], strict=False)),
        default=0,
    )
    if largest_gap >= _REPEATED_STATE_MIN_INTERVENING_RUNGS:
        reasons.append(
            f"{_choice_value(tag, value)} is compared again after {largest_gap} intervening rungs "
            f"(limit: {_REPEATED_STATE_MIN_INTERVENING_RUNGS})"
        )

    first, last = rung_indexes[0], rung_indexes[-1]
    interleaved = sorted(
        other_value
        for other_value, other_sites in all_sites.items()
        if other_value != value
        and any(
            _scope_key(cmp) == scope and first < cmp.rung_loc.rung_index < last
            for cmp in other_sites
        )
    )
    if interleaved:
        values = ", ".join(_choice_value(tag, other) for other in interleaved)
        reasons.append(
            f"{_choice_value(tag, value)} is compared on both sides of another value ({values})"
        )
    return reasons


def _choice_value(tag: Tag, value: int) -> str:
    label = tag.choices.get(value) if tag.choices is not None else None
    return f"{value} ({label!r})" if label is not None else str(value)


def _repeated_state_findings(compares: list[_Compare]) -> list[CmpConditionFinding]:
    """One advisory per tag whose raw state comparisons cross a tuning threshold."""
    grouped: dict[str, tuple[Tag, dict[int, list[_Compare]]]] = {}
    for cmp in compares:
        pair = _state_literal_pair(cmp)
        if pair is None:
            continue
        tag, value = pair
        _stored_tag, by_value = grouped.setdefault(tag.name, (tag, {}))
        by_value.setdefault(value, []).append(cmp)

    findings: list[CmpConditionFinding] = []
    for tag_name, (tag, raw_by_value) in grouped.items():
        if set(raw_by_value) <= _REPEATED_STATE_BOOLISH_VALUES:
            continue

        by_value = {value: _dedupe_top_level_rungs(sites) for value, sites in raw_by_value.items()}
        repeated = {
            value: sites
            for value, sites in by_value.items()
            if len(sites) >= _REPEATED_STATE_BREADTH_MIN_RUNGS_PER_VALUE
        }
        qualifying: set[int] = {
            value
            for value, sites in by_value.items()
            if len(sites) >= _REPEATED_STATE_SINGLE_VALUE_MIN_RUNGS
        }
        if len(repeated) >= _REPEATED_STATE_BREADTH_MIN_VALUES:
            qualifying.update(repeated)
        for value, sites in by_value.items():
            dispersion_reasons = _state_value_dispersion_reasons(value, sites, by_value, tag)
            if dispersion_reasons:
                qualifying.add(value)
        if not qualifying:
            continue

        ordered_values = sorted(qualifying)
        descriptions = [
            f"{_choice_value(tag, value)} on {len(by_value[value])} rungs"
            for value in ordered_values
        ]
        problem = f"{tag_name} compares {'; '.join(descriptions)}."
        frames = tuple(
            _cmp_frame(cmp, "repeated raw value")
            for value in ordered_values
            for cmp in by_value[value]
        )
        display = FindingDisplay(
            code=CMP_REPEATED_STATE_VALUE,
            severity="advisory",
            frames=frames,
            problem=problem,
            hint="name the value with a read-only tag, or map it once to a Bool status tag",
        )
        findings.append(
            CmpConditionFinding(CMP_REPEATED_STATE_VALUE, tag_name, display, "advisory")
        )
    return findings


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CmpConditionFinding(_FindingTextMixin):
    """A comparison-semantics finding (monotone/reset/operand-order)."""

    code: str
    target_name: str
    display: FindingDisplay
    severity: Severity

    @property
    def message(self) -> str:
        return self.display.as_text()


@dataclass(frozen=True)
class CmpConditionReport:
    findings: tuple[CmpConditionFinding, ...]

    def summary(self) -> str:
        if not self.findings:
            return "No comparison-semantics findings."
        return f"{len(self.findings)} comparison-semantics finding(s)."


# ---------------------------------------------------------------------------
# Rule 1 — CMP_EQ_ON_MONOTONE
# ---------------------------------------------------------------------------


def _monotone_side(
    cmp: _Compare, acc: dict[str, AdvanceProfile]
) -> tuple[_Operand, _Operand, AdvanceProfile] | None:
    """Return ``(register_operand, comparand, profile)`` when one side is an
    accumulator, else ``None``.  Prefers the left side if both are registers."""
    for reg, other in ((cmp.left, cmp.right), (cmp.right, cmp.left)):
        if reg.kind == "tag" and reg.name in acc:
            return reg, other, acc[reg.name]
    return None


def _done_hint(profile: AdvanceProfile) -> str:
    if profile.done is None:
        return ""
    return f" (or the '{operand_name(profile.done)}' done bit)"


def _eq_display(
    cmp: _Compare, reg: _Operand, comparand: _Operand, profile: AdvanceProfile
) -> FindingDisplay:
    assert profile.linear is not None
    order = ">=" if profile.linear.direction > 0 else "<="
    hint = (
        f"use < or > to say which side of {_render(comparand)} should be true"
        if cmp.op == "!="
        else f"use {_render(reg)} {order} {_render(comparand)}{_done_hint(profile)}"
    )
    return FindingDisplay(
        code=CMP_EQ_ON_MONOTONE,
        severity="warning",
        frames=(_cmp_frame(cmp, f"can skip past {_render(comparand)}"),),
        hint=hint,
    )


def _cmp_frame(cmp: _Compare, label: str = "") -> Frame:
    """A frame showing the comparison inside its ``with rung(...):`` header.

    The caret underlines the whole comparison and carries *label* — the problem in
    short form (``true at reset``, ``can skip past 5``).
    """
    header = with_rung_line(cmp.rung_conds)
    span = caret_of(header, _render_compare(cmp))
    return Frame(
        location=cmp.loc,
        lines=(header,),
        caret=(0, span[0], span[1]) if span else None,
        caret_label=label if span else "",
    )


# ---------------------------------------------------------------------------
# Rule 2 — CMP_TRUE_AT_RESET (shared by the STATIC_ON_LEFT escalation)
# ---------------------------------------------------------------------------


def _matches_preset(comparand: _Operand, preset: Any) -> bool:
    """True when the comparand is the accumulator's configured preset."""
    if isinstance(preset, Tag):
        return comparand.kind == "tag" and comparand.name == preset.name
    if isinstance(preset, (int, float)):
        return comparand.kind == "literal" and abs(comparand.value) == abs(preset)
    return False


def _true_at_reset_finding(
    cmp: _Compare, acc: dict[str, AdvanceProfile]
) -> CmpConditionFinding | None:
    """A CMP_TRUE_AT_RESET finding when *cmp* is TRUE at ``Acc = 0``, else ``None``.

    Gated to up-from-zero accumulators (``direction > 0``) whose comparand matches
    the configured preset — the botched-completion-check shape.  The ``Acc``-below-
    threshold orientation (``Acc < preset`` / ``Acc <= preset`` in register-left
    form) is exactly the predicate that is true from the scan the timer starts and
    false at the crossing.
    """
    side = _monotone_side(cmp, acc)
    if side is None:
        return None
    reg, comparand, profile = side
    if profile.linear is None or profile.linear.direction <= 0:
        return None
    reg_is_left = cmp.left is reg
    reg_left_op = cmp.op if reg_is_left else _FLIP[cmp.op]
    if reg_left_op not in ("<", "<="):  # must read "Acc below threshold"
        return None
    from pyrung.core.crossing import Eq

    if profile.done is None:
        return None
    boundary_step = profile.plan(Eq(profile.done.name, frozenset((True,))), {})
    boundary = boundary_step.until if boundary_step is not None else None
    preset = getattr(boundary, "bound", None)
    if getattr(boundary, "bound_is_tag", False):
        preset_matches = comparand.kind == "tag" and comparand.name == str(preset)
    else:
        preset_matches = _matches_preset(comparand, preset)
    if not preset_matches:
        return None
    return CmpConditionFinding(
        CMP_TRUE_AT_RESET,
        cmp.loc,
        _true_at_reset_display(cmp, reg, comparand, profile),
        "warning",
    )


def _true_at_reset_display(
    cmp: _Compare, reg: _Operand, comparand: _Operand, profile: AdvanceProfile
) -> FindingDisplay:
    label = f"true when {_render(reg)} is 0"
    return FindingDisplay(
        code=CMP_TRUE_AT_RESET,
        severity="warning",
        frames=(_cmp_frame(cmp, label),),
        hint=f"did you mean {_render(reg)} >= {_render(comparand)}{_done_hint(profile)}?",
    )


# ---------------------------------------------------------------------------
# Rule 3 — CMP_STATIC_ON_LEFT
# ---------------------------------------------------------------------------


def _static_on_left_finding(
    cmp: _Compare,
    written: set[str],
    acc: dict[str, AdvanceProfile],
    calc: set[str],
) -> CmpConditionFinding | None:
    """An advisory to put the moving value on the conventional left side.

    The rewrite is behavior-preserving in every confidence tier.  Certainty about
    the moving operand changes the explanation, not the severity.
    """
    if cmp.op in ("==", "!=") or not (
        _is_static(cmp.left, written, acc) and _is_dynamic(cmp.right, written, acc)
    ):
        return None

    flip = f"{_render(cmp.right)} {_FLIP[cmp.op]} {_render(cmp.left)}"

    if cmp.right.kind == "tag" and cmp.right.name in acc:
        changing = _render(cmp.right)
        display = FindingDisplay(
            code=CMP_STATIC_ON_LEFT,
            severity="advisory",
            frames=(_cmp_frame(cmp, f"{changing} changes, but it is on the right"),),
            hint=f"put the changing value on the left: {flip}",
        )
        return CmpConditionFinding(CMP_STATIC_ON_LEFT, cmp.loc, display, "advisory")

    changing = _render(cmp.right)
    label = (
        f"{changing} is calculated and may be what changes"
        if _is_calc(cmp.right, calc)
        else f"{changing} may be what changes"
    )
    display = FindingDisplay(
        code=CMP_STATIC_ON_LEFT,
        severity="advisory",
        frames=(_cmp_frame(cmp, label),),
        hint=f"if {changing} changes, put it on the left: {flip}",
    )
    return CmpConditionFinding(CMP_STATIC_ON_LEFT, cmp.loc, display, "advisory")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def validate_cmp_conditions(
    program: Program,
    *,
    _context: ValidationContext | None = None,
) -> CmpConditionReport:
    """Validate comparison semantics and zero-valued operands/presets.

    Each comparison is reported at most once.  The preset rule is instruction-
    scoped and can coexist with a distinct comparison error, but it owns the usual
    ``Acc >= same_preset`` completion comparison so the same zero is not reported
    twice.
    """
    from pyrung.core.analysis.prove.classify import (
        _compute_stepping_tags,
    )
    from pyrung.core.validation.context import ValidationContext

    acc = _acc_index(program)
    calc = _calc_derived_names(program)
    context = _context or ValidationContext(program)
    graph = context.graph
    written = _written_names(graph)
    stepping = _compute_stepping_tags(program, graph)
    produced_domains = context.produced_domains
    closed_domains = context.closed_domains

    compares = list(_iter_compares(program))
    claimed: set[int] = set()
    findings: list[CmpConditionFinding] = []

    preset_sites = _preset_sites(program, graph)
    zero_preset_pairs = {(acc.name, preset.name) for _site, preset, acc in preset_sites}
    reported: set[tuple[int, str]] = set()
    for site, preset, _acc in preset_sites:
        # A coil whose on and off sides share one preset tag gets one finding.
        key = (id(site.instruction), preset.name)
        if key in reported:
            continue
        reported.add(key)
        findings.append(
            CmpConditionFinding(
                CMP_PRESET_STAYS_ZERO,
                preset.name,
                _preset_display(site, preset),
                "warning",
            )
        )

    # 1. Equality against a self-advancing register (warning). The reset-floor check
    #    (== 0 / != 0) is edge-safe and exempt.
    for cmp in compares:
        if cmp.op not in ("==", "!="):
            continue
        side = _monotone_side(cmp, acc)
        if side is None:
            continue
        reg, comparand, profile = side
        if comparand.kind == "literal" and comparand.value == 0:
            continue
        findings.append(
            CmpConditionFinding(
                CMP_EQ_ON_MONOTONE,
                cmp.loc,
                _eq_display(cmp, reg, comparand, profile),
                "warning",
            )
        )
        claimed.add(id(cmp.cond))

    # 1b. Equality against a REAL the ladder computes (advisory).  The comparison
    #     stays unclaimed: the other rules judge their own operands.
    computed_reals = _computed_real_names(program)
    for cmp in compares:
        if cmp.op not in ("==", "!="):
            continue
        for real, other in ((cmp.left, cmp.right), (cmp.right, cmp.left)):
            found = _computed_real_operand(real, computed_reals)
            if found is None:
                continue
            operand, mean = found
            if other.kind == "literal" and other.value == 0:
                break
            if mean is not None and _mean_compares_exactly(mean, other):
                # A mean of integers is exact, so == against a value that it can reach is sound.
                break
            findings.append(
                CmpConditionFinding(
                    CMP_EQ_ON_COMPUTED_REAL,
                    cmp.loc,
                    _computed_real_eq_display(cmp, operand, other, mean),
                    "advisory",
                )
            )
            break

    # 2. A numeric operand has no declared source.  A comparison that mirrors a
    #    zero timer/counter preset belongs to the more specific preset finding.
    no_writer_sites: set[tuple[str, str]] = set()
    for cmp in compares:
        if id(cmp.cond) in claimed:
            continue
        if _is_default_only_boolish_compare(cmp, graph):
            # Preserve the no-writer exemption through the later constant pass.
            claimed.add(id(cmp.cond))
            continue
        no_writer = _no_writer_operand(cmp, graph)
        if no_writer is None:
            continue
        operand, tag = no_writer
        operand_names = {
            op.name for op in (cmp.left, cmp.right) if op.kind == "tag" and op.name is not None
        }
        mirrors_zero_preset = any(
            {acc_name, preset_name} == operand_names for acc_name, preset_name in zero_preset_pairs
        )
        site_key = (tag.name, cmp.loc)
        if not mirrors_zero_preset and site_key not in no_writer_sites:
            no_writer_sites.add(site_key)
            findings.append(
                CmpConditionFinding(
                    CMP_OPERAND_NO_WRITER,
                    tag.name,
                    _no_writer_operand_display(cmp, operand, tag),
                    "advisory",
                )
            )
        claimed.add(id(cmp.cond))

    # 3. A stepping tag compared for equality with a value no complete producer
    #    path can establish.  This owns the comparison before stylistic checks.
    for cmp in compares:
        if id(cmp.cond) in claimed:
            continue
        missing = _unset_stepper_value(cmp, stepping, produced_domains)
        if missing is None:
            continue
        tag_operand, literal_operand, domain = missing
        findings.append(
            CmpConditionFinding(
                CMP_STEPPER_VALUE_NOT_SET,
                tag_operand.name or cmp.loc,
                _stepper_value_display(cmp, tag_operand, literal_operand, domain),
                "warning",
            )
        )
        claimed.add(id(cmp.cond))

    # 4. A comparison whose complete operand domains yield one truth value.
    #    Preserve the more specific stays-zero and stepper diagnostics above.
    for cmp in compares:
        if id(cmp.cond) in claimed:
            continue
        result = _constant_result(cmp, closed_domains)
        if result is None:
            continue
        if result and cmp.op in ("<", "<=", ">", ">="):
            # Boundary checks remain useful defenses even when current domains
            # make them true. Do not let later style rules reclaim the guard.
            claimed.add(id(cmp.cond))
            continue
        code = CMP_ALWAYS_TRUE if result else CMP_ALWAYS_FALSE
        severity: Severity = "info" if result else "warning"
        findings.append(
            CmpConditionFinding(
                code, cmp.loc, _constant_display(cmp, result, closed_domains, graph), severity
            )
        )
        claimed.add(id(cmp.cond))

    # 5. True-at-reset completion check (warning), either operand order.
    for cmp in compares:
        if id(cmp.cond) in claimed or cmp.op not in ("<", "<=", ">", ">="):
            continue
        finding = _true_at_reset_finding(cmp, acc)
        if finding is not None:
            findings.append(finding)
            claimed.add(id(cmp.cond))

    # 6. Operand-order convention (advisory) for whatever remains.
    for cmp in compares:
        if id(cmp.cond) in claimed:
            continue
        finding = _static_on_left_finding(cmp, written, acc, calc)
        if finding is not None:
            findings.append(finding)

    # 7. Program-level readability advice is independent of the per-comparison
    #    ownership above: an otherwise valid comparison can still be repeated.
    findings.extend(_repeated_state_findings(compares))

    return CmpConditionReport(findings=tuple(findings))
