"""What ``math()`` stores: an affine relation to one tag, or an aggregate over a range."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from pyrung.core.analysis.crossings import BaseCrossing, register
from pyrung.core.analysis.reverse_edges import calc_reverse_edge
from pyrung.core.crossing import (
    UNKNOWN,
    Affine,
    Aggregate,
    CrossingContext,
)
from pyrung.core.expression import (
    BinaryExpr,
    LiteralExpr,
    RangeAggregateExpr,
    SumExpr,
    TagExpr,
    UnaryExpr,
)
from pyrung.core.instruction.calc import CalcInstruction
from pyrung.core.instruction.conversions import calc_store_transform
from pyrung.core.tag import TagType


def _type_of(name: str | None, ctx: CrossingContext) -> TagType | None:
    tag = ctx.tags_by_name.get(name) if name is not None else None
    t = getattr(tag, "type", None)
    return t if isinstance(t, TagType) else None


def _tag_name(node: Any) -> str | None:
    if isinstance(node, TagExpr):
        return getattr(node.tag, "name", None)
    return None


def _lit_value(node: Any) -> int | float | None:
    if isinstance(node, LiteralExpr) and isinstance(node.value, (int, float)):
        return node.value
    return None


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class CalcCrossing(BaseCrossing):
    """The forward claim of ``math()``."""

    def forward(self, instr: Any, target_tag: str, ctx: CrossingContext) -> Any:
        claim = self._raw_forward(instr)
        dest_type = _type_of(target_tag, ctx) or instr.dest.tag.type
        storage = calc_store_transform(dest_type)
        if storage is None:
            return UNKNOWN
        if isinstance(claim, (Affine, Aggregate)):
            return replace(claim, storage=storage)
        return claim

    def _raw_forward(self, instr: Any) -> Any:
        """Classify the pre-storage expression; callers apply storage checks."""
        expr = instr.expression
        if isinstance(expr, SumExpr):
            return Aggregate(tags=tuple(tag.name for tag in expr.block_range))
        if isinstance(expr, RangeAggregateExpr):
            return Aggregate(
                tags=tuple(tag.name for tag in expr.block_range),
                operation=expr.kind,
            )
        edge = calc_reverse_edge(expr)
        if edge is None:
            return UNKNOWN
        src, _ = edge
        if isinstance(expr, UnaryExpr):
            if expr.symbol == "+":
                return Affine(source=src, scale=1, offset=0)
            if expr.symbol == "-":
                return Affine(source=src, scale=-1, offset=0)
            return UNKNOWN
        if not isinstance(expr, BinaryExpr):
            return UNKNOWN
        left_tag = _tag_name(expr.left)
        right_tag = _tag_name(expr.right)
        left_lit = _lit_value(expr.left)
        right_lit = _lit_value(expr.right)
        if left_tag is not None and right_lit is not None:
            if expr.symbol == "+":
                return Affine(source=left_tag, scale=1, offset=right_lit)
            if expr.symbol == "-":
                return Affine(source=left_tag, scale=1, offset=-right_lit)
            if expr.symbol == "*":
                return Affine(source=left_tag, scale=right_lit, offset=0)
        if right_tag is not None and left_lit is not None:
            if expr.symbol == "+":
                return Affine(source=right_tag, scale=1, offset=left_lit)
            if expr.symbol == "-":
                return Affine(source=right_tag, scale=-1, offset=left_lit)
            if expr.symbol == "*":
                return Affine(source=right_tag, scale=left_lit, offset=0)
        return UNKNOWN


register(CalcInstruction, CalcCrossing())
