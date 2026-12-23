"""CircuitPython code generation (feature-complete v1)."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, assert_never

from pyrung.circuitpy.codegen._constants import _IDENT_RE, _STORE_TYPE_HELPERS
from pyrung.core.instruction.coils import reset_value_for_type
from pyrung.core.instruction.conversions import copy_source_kind, copy_store_transform
from pyrung.core.instruction.operands import Coil, RangeArg, TagArg
from pyrung.core.memory_block import BlockRange, IndirectBlockRange
from pyrung.core.tag import TagType

if TYPE_CHECKING:
    from pyrung.circuitpy.codegen.context import CodegenContext


def _indent_body(lines: list[str], spaces: int) -> list[str]:
    prefix = " " * spaces
    return [f"{prefix}{line}" if line else line for line in lines]


def _bool_literal(expr: str) -> bool | None:
    stripped = expr.strip()
    if stripped == "True":
        return True
    if stripped == "False":
        return False
    return None


def _optional_value_type_name(value: Any) -> str | None:
    """Return the type of the tag or pointer *value* reads, as :func:`copy_source_kind` takes it.

    An ``immediate()`` operand has its tag's type.  For anything else the function returns
    ``None``.
    """
    kind = copy_source_kind(value)
    return kind.name if isinstance(kind, TagType) else None


def _value_type_name(value: Any) -> str:
    name = _optional_value_type_name(value)
    if name is None:
        raise TypeError(f"Unsupported typed value target: {type(value).__name__}")
    return name


def _store_coerce_expr(source_expr: str, dest_type: str, ctx: CodegenContext) -> str:
    helper = _STORE_TYPE_HELPERS.get(dest_type)
    if helper is not None:
        ctx.mark_helper(helper)
        return f"{helper}({source_expr})"
    ctx.mark_helper("_store_copy_value_to_type")
    return f'_store_copy_value_to_type({source_expr}, "{dest_type}")'


def _copy_store_expr(source_expr: str, dest_type: str, source: Any, ctx: CodegenContext) -> str:
    """Return *source_expr* as a Copy, Block copy or Fill stores it into *dest_type*.

    *source* is the store's ``copy_source_kind`` (``copy_store_transform``).  A Word
    from a register clamps past 65535, and a Word into an Int keeps its bits.  A NaN from
    a REAL into a DINT stores -2147483648.  Any other store is :func:`_store_coerce_expr`'s.
    """
    store = copy_store_transform(TagType[dest_type], source)
    kind = None if store is None else store.kind
    if dest_type == "WORD" and kind == "word":
        ctx.mark_helper("_store_word_clamped")
        return f"_store_word_clamped({source_expr})"
    if dest_type == "INT" and kind == "wrap":
        ctx.mark_helper("_wrap_int")
        return f"_wrap_int({source_expr}, 16, True)"
    if dest_type == "DINT" and store is not None and store.nan != 0:
        ctx.mark_helper("_store_dint")
        ctx.mark_helper("_store_dint_from_real")
        return f"_store_dint_from_real({source_expr})"
    return _store_coerce_expr(source_expr, dest_type, ctx)


def _range_type_name(range_value: Any) -> str:
    if isinstance(range_value, (BlockRange, IndirectBlockRange)):
        return range_value.block.type.name
    raise TypeError(f"Expected BlockRange or IndirectBlockRange, got {type(range_value).__name__}")


def _static_range_length(range_value: Any) -> int | None:
    if isinstance(range_value, BlockRange):
        return len(range_value)
    return None


def _coil_reset_value(target: Coil, ctx: CodegenContext) -> str:
    # RESET writes the core engine's OFF/zero value; for CHAR that is NUL,
    # the same blank an unwritten TXT holds.
    match target:
        case TagArg(tag=tag):
            return repr(reset_value_for_type(tag.type))
        case RangeArg(span=span):
            binding = ctx.block_bindings[id(span.block)]
            return repr(reset_value_for_type(binding.tag_type))
        case _:
            assert_never(target)


def _global_line(symbols: list[str], indent: int) -> str | None:
    if not symbols:
        return None
    return f"{' ' * indent}global {', '.join(symbols)}"


def _default_literal(value: Any) -> str | None:
    """Return Python source for a default, or None for one that no literal can spell.

    ``repr`` is not source for every default a slot can carry: an ``IntEnum`` member
    spells ``<Color.BLUE: 2>``, and ``float("inf")`` spells a bare ``inf``.
    """
    if isinstance(value, bool):
        return repr(value)
    if isinstance(value, int):
        return int.__repr__(value)
    if isinstance(value, float):
        return float.__repr__(value) if math.isfinite(value) else None
    if isinstance(value, str):
        return str.__repr__(value)
    return None


def _ret_defaults_literal(ctx: CodegenContext) -> dict[str, Any]:
    return {name: ctx.retentive_tags[name].default for name in sorted(ctx.retentive_tags)}


def _ret_types_literal(ctx: CodegenContext) -> dict[str, str]:
    return {name: ctx.retentive_tags[name].type.name for name in sorted(ctx.retentive_tags)}


def _source_location(obj: Any) -> str:
    src_file = getattr(obj, "source_file", None)
    src_line = getattr(obj, "source_line", None)
    if src_file is None or src_line is None:
        return "unknown"
    return f"{src_file}:{src_line}"


def _mangle_symbol(logical_name: str, prefix: str, used: set[str]) -> str:
    sanitized = _IDENT_RE.sub("_", logical_name)
    if not sanitized:
        sanitized = "_"
    if sanitized[0].isdigit():
        sanitized = f"_{sanitized}"
    candidate = f"{prefix}{sanitized}"
    if candidate not in used:
        used.add(candidate)
        return candidate
    n = 2
    while True:
        next_candidate = f"{candidate}_{n}"
        if next_candidate not in used:
            used.add(next_candidate)
            return next_candidate
        n += 1


#: The function that runs the main rungs.  A code.py always has it.  A kernel has it only
#: when the main rungs hold an ``end_early()``, whose ``return`` must not skip the step's
#: write-back of the tags.
MAIN_RUNGS_FUNCTION = "_run_main_rungs"


def _subroutine_symbol(name: str) -> str:
    base = _IDENT_RE.sub("_", name)
    if not base:
        base = "_"
    if base[0].isdigit():
        base = f"_{base}"
    return f"_sub_{base}"


def _io_kind(tag_type: TagType) -> str:
    if tag_type == TagType.BOOL:
        return "discrete"
    if tag_type == TagType.INT:
        return "analog"
    if tag_type == TagType.REAL:
        return "temperature"
    raise ValueError(f"Unsupported CircuitPython I/O tag type: {tag_type.name}")
