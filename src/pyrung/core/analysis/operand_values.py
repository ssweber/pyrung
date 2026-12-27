"""The tag name or the constant that an operand holds."""

from __future__ import annotations

from typing import Any, assert_never

from pyrung.core.instruction.operands import (
    ConstArg,
    ExprArg,
    PointerArg,
    TagArg,
    Value,
)


def tag_name_from_value(value: Any) -> str | None:
    """Extract a source tag name from a raw instruction operand/expression node."""
    from pyrung.core.expression import TagExpr
    from pyrung.core.tag import ImmediateRef, Tag

    raw = value.value if isinstance(value, ImmediateRef) else value
    if isinstance(raw, Tag):
        return raw.name
    if isinstance(raw, TagExpr):
        return raw.tag.name
    return None


def literal_value_from_value(value: Any) -> Any | None:
    """Extract a plain literal value from a raw instruction operand/expression node."""
    from pyrung.core.expression import LiteralExpr
    from pyrung.core.tag import ImmediateRef

    raw = value.value if isinstance(value, ImmediateRef) else value
    if isinstance(raw, LiteralExpr):
        return raw.value
    if isinstance(raw, (bool, int, float)):
        return raw
    return None


def value_tag_name(value: Value) -> str | None:
    """Return the name of the tag that a copy or fill source stores unchanged, or None.

    A pointer, a constant or any other expression returns None.
    """
    match value:
        case TagArg(tag=tag):
            return tag.name
        case ExprArg(expr=expr):
            return tag_name_from_value(expr)
        case PointerArg() | ConstArg():
            return None
        case _:
            assert_never(value)
