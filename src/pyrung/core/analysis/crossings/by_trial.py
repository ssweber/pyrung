"""Find what one source tag must be by evaluating the formula that the rung writes.

A symbolic inverse knows some shapes of a formula.  This module evaluates the formula at
trial values of one tag, with every other tag at its value now.  It doubles the distance
from the value now until the target holds, then halves the interval to find the boundary.
The answers are candidates that a caller must verify on a scan.
"""

from __future__ import annotations

import math
import operator
from collections.abc import Callable, Iterable
from typing import Any

from pyrung.core.analysis.crossings._ranges import type_bounds
from pyrung.core.crossing import (
    NO_CROSSING_PROPOSAL,
    UNKNOWN,
    Affine,
    Aggregate,
    Cmp,
    Constraint,
    CrossingContext,
    CrossingProposal,
    Eq,
    evaluate_forward,
)
from pyrung.core.instruction.calc import CalcInstruction
from pyrung.core.storage import store_value
from pyrung.core.tag import TagType

_OPS = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}
_REAL_REACH = 1e9
_MAX_SOURCES = 8


def _formula(
    instr: Any, claim: Any, tag: str, ctx: CrossingContext
) -> tuple[Iterable[str], Callable[[str, Any], Any]] | None:
    """Return the source tags of *instr* and a function that computes what it stores."""
    if isinstance(instr, CalcInstruction):
        from pyrung.core.analysis.sp_values import _expr_tag_names, _SnapshotView
        from pyrung.core.instruction.conversions import calc_store_transform

        dest = ctx.tags_by_name.get(tag, instr.dest.tag)
        names, store = _expr_tag_names(instr.expression), calc_store_transform(dest.type)
        if names and store is not None:
            snapshot = dict(ctx.snapshot)
            return names, lambda name, x: store_value(
                instr.expression.evaluate(_SnapshotView(snapshot, {name: x})), store
            )
    if isinstance(claim, Affine):
        return (claim.source,), lambda name, x: evaluate_forward(claim, {name: x})
    if isinstance(claim, Aggregate):
        return claim.tags, lambda name, x: evaluate_forward(claim, {**ctx.snapshot, name: x})
    return None


def _boundary(good: Callable[[Any], bool], start: Any, low: Any, high: Any, whole: bool) -> Any:
    """Return the value nearest to *start* where *good* turns true, going from *low* to *high*."""
    found = []
    for limit, sign in ((high, 1), (low, -1)):
        bad, step = start, 1
        while bad != limit:
            x = min(start + step, limit) if sign > 0 else max(start - step, limit)
            if good(x):
                for _ in range(64):
                    middle = (bad + x) // 2 if whole else (bad + x) / 2
                    if middle in (bad, x):
                        break
                    bad, x = (bad, middle) if good(middle) else (middle, x)
                if not whole:
                    x = next((r for d in range(7) if good(r := round(x, d))), x)
                found.append((x < 0, abs(x - start), sign, x))  # a level or a side is not negative
                break
            bad, step = x, step * 2
    return min(found)[2:] if found else None


def propose_by_trial(
    instr: Any, claim: Any, target: Constraint, ctx: CrossingContext
) -> CrossingProposal:
    """Return one candidate for each source tag that can meet *target* by itself."""
    if isinstance(target, Eq) and len(target.values) == 1:
        tag, op, bound = target.tag, "==", next(iter(target.values))
    elif isinstance(target, Cmp) and not target.bound_is_tag:
        tag, op, bound = target.tag, target.op, target.bound
    else:
        return NO_CROSSING_PROPOSAL
    formula = _formula(instr, claim, tag, ctx)
    if formula is None or isinstance(bound, (bool, str)):
        return NO_CROSSING_PROPOSAL
    names, stored = formula

    def value(name: str, x: Any) -> Any:
        try:
            result = stored(name, x)
        except (ArithmeticError, TypeError, ValueError):
            return math.nan
        return math.nan if result is UNKNOWN else result

    branches = []
    for name in sorted(names)[:_MAX_SOURCES]:
        source, now = ctx.tags_by_name.get(name), ctx.snapshot.get(name)
        if source is None or name == tag or not isinstance(now, (int, float)):
            continue
        whole = source.type is not TagType.REAL
        if source.type is TagType.BOOL:
            branches += [
                (Eq(name, frozenset({x})),)
                for x in (True, False)
                if x != now and _OPS[op](value(name, x), bound)
            ]
            continue
        low, high = type_bounds(source.type) or (-_REAL_REACH, _REAL_REACH)
        low = low if source.min is None else source.min
        high = high if source.max is None else source.max
        if op != "==":
            edge = _boundary(lambda x, n=name: _OPS[op](value(n, x), bound), now, low, high, whole)
            if edge is not None:
                branches.append((Cmp(name, ">=" if edge[0] > 0 else "<=", edge[1]),))
            continue
        # The formula passes the value where its sign of (stored - value) changes.
        side = value(name, now) >= bound
        for test in (operator.ge, operator.gt):
            edge = _boundary(
                lambda x, n=name, t=test, s=side: t(value(n, x), bound) != s,
                now,
                low,
                high,
                whole,
            )
            near = () if edge is None else (edge[1], edge[1] - 1, edge[1] + 1)
            hit = next((x for x in near if value(name, x) == bound), None)
            if hit is not None:
                branches.append((Eq(name, frozenset({hit})),))
                break
    if not branches:
        return NO_CROSSING_PROPOSAL
    return CrossingProposal(branches=tuple(branches), reason="formula evaluated at trial values")
