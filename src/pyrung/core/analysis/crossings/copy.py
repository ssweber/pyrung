"""What a copy or a fill stores in one destination.

A constant and a readonly tag give the stored value.  A tag and an affine expression give
their relation to the destination.  A converting copy and a pointer give ``UNKNOWN``.
"""

from __future__ import annotations

from typing import Any, TypeGuard, assert_never

from pyrung.core.analysis.crossings import BaseCrossing, register
from pyrung.core.analysis.crossings._ranges import (
    range_tags,
)
from pyrung.core.crossing import (
    UNKNOWN,
    Affine,
    CrossingContext,
    Literal,
)
from pyrung.core.expression import BinaryExpr, LiteralExpr, TagExpr, UnaryExpr
from pyrung.core.instruction.conversions import (
    LITERAL,
    _store_copy_value_to_tag_type,
    copy_source_kind,
    copy_store_transform,
)
from pyrung.core.instruction.data_transfer import (
    CopyInstruction,
    FillInstruction,
)
from pyrung.core.instruction.operands import (
    ConstArg,
    ExprArg,
    PointerArg,
    PointerRangeArg,
    RangeArg,
    TagArg,
    Value,
)
from pyrung.core.tag import Tag, TagType

_NO_STORED_VALUE = object()


def _source(instr: CopyInstruction | FillInstruction) -> Value:
    """Return the value that a copy or a fill stores."""
    return instr.source if isinstance(instr, CopyInstruction) else instr.value


def _named_source(src: Value) -> Tag | None:
    """Return the tag that *src* reads, or ``None`` for any other source.

    A pointer, a constant and an expression return ``None``.  A tag in ``immediate()``
    returns the tag.
    """
    match src:
        case TagArg(tag=tag):
            return tag
        case PointerArg() | ConstArg() | ExprArg():
            return None
        case _:
            assert_never(src)


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _affine_of(src: Any) -> tuple[Any, int | float, int | float] | None:
    """``(source_tag, scale, offset)`` when *src* is an affine map over one tag.

    The copy-source analogue of ``math()``'s affine forward: recognises ``+tag`` /
    ``-tag`` and ``tag ± k`` / ``k ± tag`` / ``tag * k`` / ``k * tag`` with a
    numeric literal *k* and a single source tag.  A non-affine, multi-tag, or
    non-numeric expression (or a plain tag / literal) yields ``None``.
    """
    if isinstance(src, UnaryExpr):
        if isinstance(src.operand, TagExpr):
            if src.symbol == "+":
                return src.operand.tag, 1, 0
            if src.symbol == "-":
                return src.operand.tag, -1, 0
        return None
    if not isinstance(src, BinaryExpr) or src.symbol not in ("+", "-", "*"):
        return None
    left, right = src.left, src.right
    left_tag = left.tag if isinstance(left, TagExpr) else None
    right_tag = right.tag if isinstance(right, TagExpr) else None
    left_lit = left.value if isinstance(left, LiteralExpr) else None
    right_lit = right.value if isinstance(right, LiteralExpr) else None

    if left_tag is not None and _is_number(right_lit):  # tag <op> k
        if src.symbol == "+":
            return left_tag, 1, right_lit
        if src.symbol == "-":
            return left_tag, 1, -right_lit
        return left_tag, right_lit, 0  # tag * k
    if right_tag is not None and _is_number(left_lit):  # k <op> tag
        if src.symbol == "+":
            return right_tag, 1, left_lit
        if src.symbol == "-":
            return right_tag, -1, left_lit  # k - tag == -tag + k
        return right_tag, left_lit, 0  # k * tag
    return None  # both tags / both literals / nested -> not single-tag affine


def _dest_type(instr: Any, dest_name: str, ctx: CrossingContext) -> TagType | None:
    """The destination element's type — from the instruction, else the context.

    A tag dest has its own type, in ``immediate()`` or not.  A pointer or a fill range
    has the type of its block.  Any other dest takes the type from the context's tag
    table.
    """
    match getattr(instr, "dest", None):
        case TagArg(tag=tag):
            return tag.type
        case PointerArg(ref=ref):
            return ref.block.type
        case RangeArg(span=span) | PointerRangeArg(span=span):
            return span.block.type
    tag = ctx.tags_by_name.get(dest_name)
    t = getattr(tag, "type", None)
    return t if isinstance(t, TagType) else None


def _dest_tag(instr: Any, dest_name: str, ctx: CrossingContext) -> Any | None:
    """Resolve the concrete destination element named by *dest_name*."""
    match getattr(instr, "dest", None):
        case TagArg(tag=tag) if tag.name == dest_name:
            return tag
        case RangeArg(span=span):
            for tag in range_tags(span) or ():
                if tag.name == dest_name:
                    return tag
    return ctx.tags_by_name.get(dest_name)


def _stored_literal(
    instr: Any, dest_name: str, value: Any, ctx: CrossingContext, source: Any = LITERAL
) -> Any:
    """Apply the instruction's concrete destination-storage semantics to *value*.

    *source* is the store's ``copy_source_kind``.  It is a constant, or the type of a
    readonly tag.  A Fill of a real into TXTs stores one character of its text in each
    TXT, so the result is that character.
    """
    real_writes = instr.real_writes() if isinstance(instr, FillInstruction) else None
    if real_writes is not None:
        chars = {tag.name: char for tag, char in real_writes}
        return chars.get(dest_name, _NO_STORED_VALUE)
    dest = _dest_tag(instr, dest_name, ctx)
    if dest is None:
        return _NO_STORED_VALUE
    # Multi-character CHAR writes are fan-out/fault paths, not a scalar literal.
    if getattr(dest, "type", None) is TagType.CHAR and isinstance(value, str) and len(value) > 1:
        return _NO_STORED_VALUE
    try:
        return _store_copy_value_to_tag_type(value, dest, source)
    except (TypeError, ValueError, OverflowError):
        return _NO_STORED_VALUE


class CopyCrossing(BaseCrossing):
    """The forward claim of a copy and a fill."""

    def forward(self, instr: Any, target_tag: str, ctx: CrossingContext) -> Any:
        if isinstance(instr, FillInstruction) and instr.real_text is not None:
            stored = _stored_literal(instr, target_tag, instr.real_text, ctx)
            return Literal(stored) if stored is not _NO_STORED_VALUE else UNKNOWN
        if getattr(instr, "convert", None) is not None:
            return UNKNOWN
        src = _source(instr)
        storage = copy_store_transform(_dest_type(instr, target_tag, ctx), copy_source_kind(src))
        if storage is None:
            return UNKNOWN
        named = _named_source(src)
        if named is not None:
            if named.readonly:
                stored = _stored_literal(instr, target_tag, named.default, ctx, named.type)
                return Literal(stored) if stored is not _NO_STORED_VALUE else UNKNOWN
            return Affine(source=named.name, scale=1, offset=0, storage=storage)
        match src:
            case ConstArg(value=bool() | int() | float() | str() as constant):
                stored = _stored_literal(instr, target_tag, constant, ctx)
                return Literal(stored) if stored is not _NO_STORED_VALUE else UNKNOWN
            case ExprArg(expr=expr):
                affine = _affine_of(expr)  # copy(scale*S + off, D) -> the affine relation
                if affine is not None:
                    src_tag, scale, offset = affine
                    if not getattr(src_tag, "readonly", False):
                        return Affine(
                            source=src_tag.name,
                            scale=scale,
                            offset=offset,
                            storage=storage,
                        )
        return UNKNOWN


register(CopyInstruction, CopyCrossing())
register(FillInstruction, CopyCrossing())
