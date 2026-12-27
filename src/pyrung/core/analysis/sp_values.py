"""Read tag values out of a program's structure."""

from __future__ import annotations

from typing import Any

from pyrung.core.analysis.write_sites import instruction_writes_tag
from pyrung.core.crossing import UNKNOWN


def _values_match(a: Any, b: Any) -> bool:
    """Loose equality for tag values (``1 == True``, ``0 == False``).

    Objects whose ``==`` builds a deferred Condition (an ``IndirectRef``
    leaking out of static extraction) raise on truth-testing; they cannot
    match a concrete value, so that is a non-match, never a crash.
    """
    if a is b:
        return True
    try:
        if a == b:
            return True
    except TypeError:
        return False
    return False


def _written_value_for_tag(rung_obj: Any, tag_name: str) -> Any:
    """Forward-classify what *rung_obj* writes to *tag_name*.

    Returns ``Literal(value)``, ``Affine(source, scale, offset)``, or
    :data:`~pyrung.core.crossing.UNKNOWN`.
    """
    from pyrung.core.analysis import crossings as _crossings
    from pyrung.core.crossing import CrossingContext
    from pyrung.core.tag import metadata_edits

    edits = metadata_edits()
    stamped = getattr(rung_obj, "_written_value_cache", None)
    cache = stamped[1] if stamped is not None and stamped[0] == edits else None
    if cache is not None and tag_name in cache:
        return cache[tag_name]
    instr = _writer_for_tag(rung_obj, tag_name)
    if instr is None:
        result = UNKNOWN
    else:
        result = _crossings.forward(instr, tag_name, CrossingContext())
    if cache is None:
        cache = {}
        try:
            rung_obj._written_value_cache = (edits, cache)
        except (AttributeError, TypeError):
            return result
    cache[tag_name] = result
    return result


def _writer_for_tag(rung_obj: Any, tag_name: str) -> Any | None:
    """The first instruction with an exact static write to *tag_name*."""
    if rung_obj is None:
        return None
    cache = getattr(rung_obj, "_writer_by_tag_cache", None)
    if cache is not None and tag_name in cache:
        return cache[tag_name]
    result = None
    for instr in getattr(rung_obj, "_instructions", ()):
        if instruction_writes_tag(instr, tag_name):
            result = instr
            break
    if cache is None:
        cache = {}
        try:
            rung_obj._writer_by_tag_cache = cache
        except (AttributeError, TypeError):
            return result
    cache[tag_name] = result
    return result


def _expr_tag_names(expr: Any) -> set[str] | None:
    """Distinct tag names an index ``Expression`` reads.

    ``None`` for shapes the chase can't reason about (block sums, unknown
    nodes) — the conservative refusal, same direction as the pre-chase
    behavior.
    """
    from pyrung.core.expression import (
        BinaryExpr,
        LiteralExpr,
        MathFuncExpr,
        ShiftFuncExpr,
        TagExpr,
        UnaryExpr,
    )

    if isinstance(expr, TagExpr):
        return {expr.tag.name}
    if isinstance(expr, LiteralExpr):
        return set()
    if isinstance(expr, BinaryExpr):
        left = _expr_tag_names(expr.left)
        right = _expr_tag_names(expr.right)
        if left is None or right is None:
            return None
        return left | right
    if isinstance(expr, (UnaryExpr, MathFuncExpr)):
        return _expr_tag_names(expr.operand)
    if isinstance(expr, ShiftFuncExpr):
        value = _expr_tag_names(expr.value)
        count = _expr_tag_names(expr.count)
        if value is None or count is None:
            return None
        return value | count
    return None
