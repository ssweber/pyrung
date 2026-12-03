"""Automatically generated module split."""

from __future__ import annotations

import math
import operator
import re
from enum import IntEnum
from typing import Any, NoReturn, assert_never

from pyrung.circuitpy.codegen._constants import (
    _DINT_MAX,
    _DINT_MIN,
    _FAULT_ADDRESS_ERROR_TAG,
    _FAULT_OUT_OF_RANGE_TAG,
    _INT_MAX,
    _INT_MIN,
    _TYPE_DEFAULTS,
)
from pyrung.circuitpy.codegen._util import (
    _indent_body,
    _optional_value_type_name,
)
from pyrung.circuitpy.codegen.context import (
    CodegenContext,
)
from pyrung.core.expression import (
    ABS_FLOORS,
    ABS_OF_TYPE,
    CALC_OPS,
    DOMAIN_LIMITED_MATH_FUNCS,
    DOUBLE_EXACT_LIMIT,
    DOUBLE_INT_LIMIT,
    POW_EXACT_MAX,
    BinaryExpr,
    CalcBinaryExpr,
    CalcUnaryExpr,
    DoubleBinaryExpr,
    DoubleUnaryExpr,
    Expression,
    LiteralExpr,
    MathFuncExpr,
    RandIntExpr,
    RangeAggregateExpr,
    ShiftFuncExpr,
    SumExpr,
    TagExpr,
    UnaryExpr,
    _op_hex_div,
    _op_pow,
    may_be_float,
)
from pyrung.core.instruction.operands import Coil, ConstArg, Preset, RangeArg, TagArg
from pyrung.core.memory_block import (
    BlockRange,
    IndirectBlockRange,
    IndirectExprRef,
    IndirectRef,
)
from pyrung.core.relations.records import Read, TagValue
from pyrung.core.tag import ImmediateRef, Tag, TagType

from ._emit import emit_if_enabled, emit_oneshot


def _snapshot_tag_symbol(
    tag: Tag | ImmediateRef,
    ctx: CodegenContext,
    *,
    scalar_snapshots: dict[str, str] | None = None,
    block_snapshots: dict[int, str] | None = None,
) -> str:
    if isinstance(tag, ImmediateRef):
        tag = tag.tag
    text = _tag_symbol_text(
        tag, ctx, scalar_snapshots=scalar_snapshots, block_snapshots=block_snapshots
    )
    if ctx.recorder is not None:
        text = ctx.recorder.mark(Read(TagValue(tag.name), tag.default), text)
    return text


def _tag_symbol_text(
    tag: Tag,
    ctx: CodegenContext,
    *,
    scalar_snapshots: dict[str, str] | None,
    block_snapshots: dict[int, str] | None,
) -> str:
    block_info = ctx.tag_block_addresses.get(tag.name)
    if block_info is not None and block_snapshots is not None:
        block_id, addr = block_info
        block_symbol = block_snapshots.get(block_id)
        if block_symbol is not None:
            binding = ctx.block_bindings.get(block_id)
            if binding is None:
                raise RuntimeError(f"Missing block binding for condition tag {tag.name!r}")
            return f"{block_symbol}[{ctx.block_index(block_id, addr)}]"

    if scalar_snapshots is not None:
        snapshot_symbol = scalar_snapshots.get(tag.name)
        if snapshot_symbol is not None:
            return snapshot_symbol

    if ctx.blockless and (block_info is not None or tag.name in ctx.dict_backed_tag_names):
        return f"tags.get({tag.name!r}, {tag.default!r})"

    return ctx.symbol_for_tag(tag)


def _block_name_expr(
    block_id: int,
    index_expr: str,
    ctx: CodegenContext,
) -> str:
    return f"{ctx.block_name_tuple_symbol(block_id)}[{index_expr}]"


def _range_item_read_expr(
    range_value: Any,
    symbol: str,
    key_expr: str,
    ctx: CodegenContext,
) -> str:
    if isinstance(range_value, BlockRange):
        layout = ctx.static_range_layout(range_value)
        if not layout.uses_backing_storage:
            return f"{symbol}[{key_expr}]"
    if not ctx.blockless:
        return f"{symbol}[{key_expr}]"
    binding = ctx.block_bindings[id(range_value.block)]
    default = _TYPE_DEFAULTS[binding.tag_type]
    return f"{symbol}.get({key_expr}, {default!r})"


def _range_item_write_expr(symbol: str, key_expr: str, value_expr: str) -> str:
    return f"{symbol}[{key_expr}] = {value_expr}"


def _compile_expression_impl(
    expr: Expression,
    ctx: CodegenContext,
    *,
    scalar_snapshots: dict[str, str] | None = None,
    block_snapshots: dict[int, str] | None = None,
    strict: bool = False,
) -> str:
    """Return a Python expression string with explicit parentheses.

    An operation that can fail gives 0 and the rest runs, as in the core.  Such an
    operation goes through ``_permissive_op``, ``_permissive_math`` or a helper of its
    own.  Pass *strict* for a Math.  Then each failing operation also appends its flag's
    code to the Math's ``_calc_flags`` (:data:`CALC_FLAGS`, core ``CALC_FAULTS``).  The
    Math sets those flags after the formula, and nothing in the formula raises.
    """
    if isinstance(expr, TagExpr):
        return _snapshot_tag_symbol(
            expr.tag,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
        )
    if isinstance(expr, LiteralExpr):
        return _compile_constant(expr.value)

    if isinstance(expr, BinaryExpr):
        left = _compile_expression_impl(
            expr.left,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
            strict=strict,
        )
        right = _compile_expression_impl(
            expr.right,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
            strict=strict,
        )
        calc_op = expr.op is CALC_OPS.get(_PYTHON_OPS.get(expr.symbol))
        flags = CALC_FLAGS if strict else None
        if isinstance(expr, DoubleBinaryExpr):
            if calc_op and expr.symbol == "**":
                # The core computes a power of two ints exactly and rounds it to a double
                # (DoubleBinaryExpr).  _pow and _pow_calc compute the same power, and
                # _dbl() rounds it.  float() keeps the step a float, as _int_bound expects
                # of a double step.  The jit cannot trace _pow_calc's log, so a literal
                # exponent that needs no guard calls _pow (_exact_power_literal).
                ctx.mark_helper("_math_func")
                ctx.mark_helper("_pow")
                ctx.mark_helper("_dbl")
                if _exact_power_literal(expr.right, ctx):
                    return f"float(_dbl(_pow({left}, {right})))"
                ctx.mark_helper("_pow_calc")
                ctx.mark_helper("_term_fail")
                return f"float(_dbl(_pow_calc({left}, {right}, {flags})))"
            left, right = _double_operands(expr, left, right)
        if expr.op is _op_hex_div:
            # A hex Math's / rounds the quotient down (core _op_hex_div).  // gives the same
            # quotient for whole operands.  The fast path takes a Word tag or a whole constant
            # over a positive whole constant, so no operand is a float and the divisor is
            # never 0.  With a float, // rounds the exact quotient down, and 3 // 0.1 is 29
            # where the helper gives 30.
            if _non_negative_int(expr.left) and _positive_int_literal(expr.right):
                return f"({left} // {right})"
            ctx.mark_helper("_hex_div")
            return f"_hex_div({left}, {right}, {flags})"
        if (not strict or not isinstance(expr, CalcBinaryExpr)) and (
            _binary_may_raise(expr) or _may_be_huge(expr.left) or _may_be_huge(expr.right)
        ):
            # This applies outside a Math.  In a Math it applies only to a randint()
            # bound, because calc_form keeps its ops.
            symbol = {"%": "mod", "**": "pow0"}[expr.symbol] if calc_op else expr.symbol
            return _permissive_op(symbol, left, right, ctx, flags)
        if expr.symbol in _BITWISE_SYMBOLS:
            if _binary_may_raise(expr) or (strict and _may_be_double(left, right)):
                # In a Math, an Inf or NaN operand or a negative shift count gives 0
                # with SC43.  A Math's integer step past 2 ** 53 is a double (_dbl).
                # Such a double may be Inf or NaN too, as in lsh(1, 2000).  An operand
                # without _dbl is an integer of at most 2 ** 53, so int() is safe.
                compiled = _permissive_op(expr.symbol, left, right, ctx, flags)
                return _calc_step(expr, compiled, ctx, strict)
            left_int = _bit_int_expr(expr.left, left, ctx)
            right_int = _bit_int_expr(expr.right, right, ctx)
            if expr.symbol in ("<<", ">>"):
                right_int = _shift_count_expr(expr.right, right_int, ctx)
            return _calc_step(expr, f"({left_int} {expr.symbol} {right_int})", ctx, strict)
        if calc_op and expr.symbol == "**" and not _exact_power_literal(expr.right, ctx):
            # A Math's ** follows core _op_pow_calc.  0 ^ 0 is 0 with no flag.  0 to
            # a negative power is +Inf.  A complex result is 0 with SC46.  An integer
            # power past the double range is Inf without being computed.  A literal
            # exponent that needs no guard stays inline (_exact_power_literal).
            ctx.mark_helper("_math_func")
            ctx.mark_helper("_pow")
            ctx.mark_helper("_pow_calc")
            ctx.mark_helper("_term_fail")
            return _calc_step(expr, f"_pow_calc({left}, {right}, {flags})", ctx, strict)
        if expr.symbol == "**" and (
            _may_be_float(expr.left)
            or _may_be_float(expr.right)
            or isinstance(expr, DoubleBinaryExpr)
            or (strict and _may_be_double(left, right))
        ):
            # _pow returns +/-Inf for a float overflow, as the core's _op_pow does.
            # It raises _MathDomainError for a complex result.  An integer power is
            # exact and never overflows.  A Math's stepped double (_dbl) is a float,
            # so lsh(1, 1000) ** 2 is Inf and not an OverflowError.
            ctx.mark_helper("_math_func")
            ctx.mark_helper("_pow")
            return _calc_step(expr, f"_pow({left}, {right})", ctx, strict)
        if (
            calc_op
            and expr.symbol == "%"
            and not (_non_negative(expr.left) and _positive_literal(expr.right))
        ):
            # A Math's MOD truncates, so the result has the sign of the dividend.
            # A MOD by 0 is 0 with SC46.  Both follow the core's _op_mod.  Python's
            # % floors instead.  A nonzero constant divisor never sets SC46, so that
            # call passes None for the flag list.  A Math with no other step that can
            # fail then builds no flag list.
            # Every call passes three arguments, because scan_trace matches a helper
            # call by its argument count and does not fill in a default.
            ctx.mark_helper("_mod")
            mod_flags = None if _non_zero_literal(expr.right) else flags
            return f"_mod({left}, {right}, {mod_flags})"
        if expr.symbol in ("/", "//") and not _non_zero_literal(expr.right):
            # A Math's division by 0 is 0 with SC40.  If the divisor is a tag, the
            # zero test is inline.  The exception is a dividend that appends flags of
            # its own, because a skipped dividend would lose them.  Otherwise a helper
            # reads the divisor once.
            ctx.mark_helper("_term_fail")
            if isinstance(expr.right, TagExpr) and not _appends_flags(left):
                compiled = (
                    f"(({left} {expr.symbol} {right}) if {right} else _term_fail({flags}, 40))"
                )
            else:
                helper = "_calc_div" if expr.symbol == "/" else "_calc_floordiv"
                ctx.mark_helper(helper)
                compiled = f"{helper}({left}, {right}, {flags})"
            return _calc_step(expr, compiled, ctx, strict)
        if expr.symbol == "**" and not calc_op and not _int_bound(expr) < DOUBLE_INT_LIMIT:
            # The core's _op_pow gives +/-Inf for an int power past the double range, and
            # _pow does the same.  A literal exponent above 64 has no bound.
            ctx.mark_helper("_math_func")
            ctx.mark_helper("_pow")
            return f"_pow({left}, {right})"
        if expr.symbol == "**" and left.startswith("-"):
            # Python applies ** before a minus sign on its left, so -2 ** 2 is -4. A
            # negative constant is the only operand that renders with a bare sign.
            left = f"({left})"
        return _calc_step(expr, f"({left} {expr.symbol} {right})", ctx, strict)

    if isinstance(expr, UnaryExpr):
        inner = _compile_expression_impl(
            expr.operand,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
            strict=strict,
        )
        if isinstance(expr, DoubleUnaryExpr):
            inner = _float_without_call(expr.operand, inner) or f"float({inner})"
        flags = CALC_FLAGS if strict else None
        if expr.symbol == "abs":
            floor = _abs_floor(expr)
            if floor is not None:
                # In a Math, abs() of an Int or Dint tag (see calc_form) turns the
                # bottom of the range into 0, with SC43.
                ctx.mark_helper("_abs_int")
                ctx.mark_helper("_term_fail")
                return f"_abs_int({inner}, {floor}, {flags})"
            return _calc_step(expr, f"abs({inner})", ctx, strict)
        if expr.symbol == "~":
            if _may_be_float(expr.operand) or (strict and _may_be_double(inner)):
                compiled = _permissive_op("~", inner, "0", ctx, flags)
                return _calc_step(expr, compiled, ctx, strict) if strict else compiled
            return _calc_step(expr, f"(~{_bit_int_expr(expr.operand, inner, ctx)})", ctx, strict)
        return _calc_step(expr, f"({expr.symbol}({inner}))", ctx, strict)

    if isinstance(expr, MathFuncExpr):
        if expr.name not in _ALLOWED_MATH_FUNCS:
            raise TypeError(f"Unsupported expression type: {type(expr).__name__}")
        # _math_func passes a non-finite operand through, as MathFuncExpr.evaluate
        # does.  _permissive_math also gives 0 for a domain error (SC46 in a Math)
        # and for an integer too large for a float (SC43).
        operand = _compile_expression_impl(
            expr.operand,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
            strict=strict,
        )
        if expr.name in DOMAIN_LIMITED_MATH_FUNCS or _may_be_huge(expr.operand):
            ctx.mark_helper("_permissive_math")
            tail = f", {CALC_FLAGS}" if strict else ""
            return f"_permissive_math(math.{expr.name}, {operand}{tail})"
        ctx.mark_helper("_math_func")
        return f"_math_func(math.{expr.name}, {operand})"

    if isinstance(expr, ShiftFuncExpr):
        value = _compile_expression_impl(
            expr.value,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
            strict=strict,
        )
        count = _compile_expression_impl(
            expr.count,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
            strict=strict,
        )
        if (
            _may_be_float(expr.value)
            or _may_be_float(expr.count)
            or (expr.name in ("lsh", "rsh") and not _non_negative_literal(expr.count))
            or (strict and _may_be_double(value, count))
        ):
            compiled = _permissive_op(expr.name, value, count, ctx, CALC_FLAGS if strict else None)
            return _calc_step(expr, compiled, ctx, strict) if strict else compiled
        value_int = _bit_int_expr(expr.value, value, ctx)
        count_int = _bit_int_expr(expr.count, count, ctx)
        if expr.name in ("lsh", "rsh"):
            count_int = _shift_count_expr(expr.count, count_int, ctx)
        if expr.name == "lsh":
            return _calc_step(expr, f"({value_int} << {count_int})", ctx, strict)
        if expr.name == "rsh":
            return _calc_step(expr, f"({value_int} >> {count_int})", ctx, strict)
        if expr.name == "lro":
            return (
                f"(((({value_int} & 0xFFFF) << ({count_int} % 16)) | "
                f"(({value_int} & 0xFFFF) >> (16 - ({count_int} % 16)))) & 0xFFFF)"
            )
        if expr.name == "rro":
            return (
                f"(((({value_int} & 0xFFFF) >> ({count_int} % 16)) | "
                f"(({value_int} & 0xFFFF) << (16 - ({count_int} % 16)))) & 0xFFFF)"
            )
        raise TypeError(f"Unsupported expression type: {type(expr).__name__}")

    if isinstance(expr, SumExpr):
        terms = [
            _snapshot_tag_symbol(
                tag,
                ctx,
                scalar_snapshots=scalar_snapshots,
                block_snapshots=block_snapshots,
            )
            for tag in expr.block_range
        ]
        return f"({' + '.join(terms)})"

    if isinstance(expr, RandIntExpr):
        # This follows RandIntExpr.evaluate.  A bare Real tag as a bound reads 0.
        # Equal bounds, or a bound that holds Inf or NaN, make the site 0.  In a Math
        # the site appends its flag to the Math's _calc_flags (CALC_FLAGS), as any
        # failing operation does.  Only the site is zeroed.
        if expr.real_bounds:
            return "0"
        flags = CALC_FLAGS if strict else "None"
        if expr.equal_bounds:
            if not strict:
                return "0"
            ctx.mark_helper("_term_fail")
            return f"_term_fail({flags}, 46)"
        draw = ""
        if ctx.kernel_runtime:
            # The runner's input drain wrote this scan's draw into the site tag.
            draw = _snapshot_tag_symbol(
                expr.tag,
                ctx,
                scalar_snapshots=scalar_snapshots,
                block_snapshots=block_snapshots,
            )
            if not expr.reads_bounds:
                return draw
        lo = _compile_expression_impl(
            expr.lo,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
            strict=strict,
        )
        hi = _compile_expression_impl(
            expr.hi,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
            strict=strict,
        )
        if expr.reads_bounds:
            ctx.mark_helper("_bit_int")
            ctx.mark_helper("_term_fail")
            if ctx.kernel_runtime:
                ctx.mark_helper("_rand_term")
                return f"_rand_term({flags}, {draw}, {lo}, {hi})"
            ctx.uses_random = True
            ctx.mark_helper("_rand_draw")
            return f"_rand_draw({flags}, {lo}, {hi})"
        ctx.uses_random = True
        lo, hi = _bit_int_expr(expr.lo, lo, ctx), _bit_int_expr(expr.hi, hi, ctx)
        return f"random.randint(min({lo}, {hi}), max({lo}, {hi}))"

    if isinstance(expr, RangeAggregateExpr):
        return _compile_range_aggregate(
            expr,
            [
                _snapshot_tag_symbol(
                    tag,
                    ctx,
                    scalar_snapshots=scalar_snapshots,
                    block_snapshots=block_snapshots,
                )
                for tag in expr.block_range
            ],
        )

    raise TypeError(f"Unsupported expression type: {type(expr).__name__}")


def _compile_range_aggregate(expr: RangeAggregateExpr, terms: list[str]) -> str:
    """Return inline code for ``max``/``min``/``median``/``mean`` over a static range.

    Mirrors :func:`pyrung.core.expression.aggregate_values` operation for
    operation (same member order, same left-to-right sum), so the interpreted
    and compiled backends store identical values. CircuitPython has no
    ``statistics`` module, so median and mean are spelled out.
    """
    if not terms:
        return "0"
    count = len(terms)
    members = f"({', '.join(terms)},)"
    if expr.kind == "max":
        return f"max({members})"
    if expr.kind == "min":
        return f"min({members})"
    if expr.kind == "mean":
        return f"(({' + '.join(terms)}) / {count})"
    if expr.kind == "median":
        mid = count // 2
        if count % 2:
            return f"sorted({members})[{mid}]"
        return (
            f"((lambda _s: (lambda _t: (_t // 2 if _t >= 0 else -(-_t // 2)) "
            f"if type(_t) is int else _t / 2)(_s[{mid - 1}] + _s[{mid}]))(sorted({members})))"
        )
    raise TypeError(f"Unsupported range aggregate kind: {expr.kind!r}")


_BITWISE_SYMBOLS = frozenset({"&", "|", "^", "<<", ">>"})

#: The op each symbol runs outside a Math; ``calc_form`` swaps it for its CALC_OPS one.
_PYTHON_OPS = {"%": operator.mod, "**": _op_pow}


def _non_zero_literal(expr: Any) -> bool:
    return isinstance(expr, LiteralExpr) and expr.value != 0


def _positive_literal(expr: Any) -> bool:
    return isinstance(expr, LiteralExpr) and expr.value > 0


def _non_negative_literal(expr: Any) -> bool:
    return isinstance(expr, LiteralExpr) and expr.value >= 0


def _non_negative_int_literal(expr: Any) -> bool:
    return isinstance(expr, LiteralExpr) and isinstance(expr.value, int) and expr.value >= 0


def _positive_int_literal(expr: Any) -> bool:
    return isinstance(expr, LiteralExpr) and isinstance(expr.value, int) and expr.value > 0


#: The list a Math's failing operations append their flags' codes to (``_term_fail``).
CALC_FLAGS = "_calc_flags"

_CALC_FLAGS_RE = re.compile(rf"\b{CALC_FLAGS}\b")


def _appends_flags(compiled: str) -> bool:
    """Return whether the compiled Math code *compiled* can append to :data:`CALC_FLAGS`."""
    return _CALC_FLAGS_RE.search(compiled) is not None


_DOUBLE_RE = re.compile(r"\b_dbl\(")


def _may_be_double(*compiled: str) -> bool:
    """Return whether a compiled Math operand can hold a double from an integer step.

    A Math's integer step past 2 ** 53 is a double (:func:`_calc_step`, ``_dbl``).
    Such a double may be +/-Inf or NaN, as in ``lsh(1, 2000)`` or Inf - Inf, where
    :func:`_may_be_float` sees an integer.  ``int()`` of one raises.  So a bitwise,
    shift or address use of such an operand needs its guard.  A float's ``**`` raises
    past the float range, so a power of such an operand needs ``_pow``.  An integer
    operand without ``_dbl`` is at most 2 ** 53 in size.
    """
    return any(_DOUBLE_RE.search(code) is not None for code in compiled)


#: Tag types whose value is never negative.
_UNSIGNED_TYPES = frozenset({TagType.BOOL, TagType.WORD})


def _non_negative(expr: Any) -> bool:
    """Return whether *expr* is a non-negative constant or a Bool or Word tag.

    -0.0 is negative here, because a MOD's 0 has the dividend's sign.
    """
    if isinstance(expr, LiteralExpr):
        return expr.value >= 0 and math.copysign(1, expr.value) > 0
    return isinstance(expr, TagExpr) and expr.tag.type in _UNSIGNED_TYPES


def _non_negative_int(expr: Any) -> bool:
    """Return whether *expr* is an int constant of 0 or more or a Bool or Word tag."""
    if isinstance(expr, LiteralExpr):
        return _non_negative_int_literal(expr)
    return isinstance(expr, TagExpr) and expr.tag.type in _UNSIGNED_TYPES


def _abs_floor(expr: UnaryExpr) -> int | None:
    """Return the range bottom that an ``abs()`` swapped by calc_form (ABS_OF_TYPE) refuses."""
    for type_name, op in ABS_OF_TYPE.items():
        if expr.op is op:
            return ABS_FLOORS[type_name]
    return None


#: The largest magnitude of each integer tag type.
_TYPE_BOUNDS = {
    TagType.BOOL: 1,
    TagType.INT: 1 << 15,
    TagType.DINT: 1 << 31,
    TagType.WORD: 0xFFFF,
    TagType.REAL: 0,  # a Real holds a float (an int default is stored as one)
}


def _int_bound(expr: Any) -> float:
    """Return a bound on the magnitude of *expr* when it is an integer (inf if unknown).

    In a Math, a step whose bound is past ``DOUBLE_EXACT_LIMIT`` goes through ``_dbl``,
    as in the core's ``_calc_step``.  A float result needs no bound, so its bound is 0.
    But ``int()`` of a float can be near 2 ** 1024, so a bit op on a float has no bound
    (:func:`_reads_int_of_float`).
    """
    if _reads_int_of_float(expr):
        return math.inf
    if isinstance(expr, bool):
        return 1
    if isinstance(expr, int):
        return abs(expr)
    if isinstance(expr, float):
        return 0
    if isinstance(expr, LiteralExpr):
        return _int_bound(expr.value)
    if isinstance(expr, TagExpr):
        return _TYPE_BOUNDS.get(expr.tag.type, math.inf)
    if isinstance(expr, (DoubleBinaryExpr, DoubleUnaryExpr)):
        return 0
    if isinstance(expr, BinaryExpr):
        left, right = _int_bound(expr.left), _int_bound(expr.right)
        symbol = expr.symbol
        if symbol in ("+", "-"):
            return left + right
        if symbol == "*":
            # A 0 bound means a 0 or a float.  The product is then a 0 or a float too,
            # and inf * 0 is NaN.
            return 0 if left == 0 or right == 0 else left * right
        if symbol == "/":
            # A hex Math's / of integers is an integer no larger than the dividend.
            return left if expr.op is _op_hex_div else 0
        if symbol in ("//", "%", ">>"):
            return left
        if symbol in ("&", "|", "^"):
            return 2 * max(left, right) + 1
        if symbol == "<<" and _small_count_literal(expr.right):
            return left * (1 << expr.right.value)
        if symbol == "**" and _small_count_literal(expr.right):
            return left**expr.right.value
        return math.inf
    if isinstance(expr, UnaryExpr):
        return _int_bound(expr.operand) + (1 if expr.symbol == "~" else 0)
    if isinstance(expr, MathFuncExpr):
        return 0
    if isinstance(expr, ShiftFuncExpr):
        if expr.name in ("lro", "rro"):
            return 0xFFFF
        if expr.name == "rsh":
            return _int_bound(expr.value)
        if _small_count_literal(expr.count):
            return _int_bound(expr.value) * (1 << expr.count.value)
        return math.inf
    if isinstance(expr, RandIntExpr):
        return 1 << 31
    if isinstance(expr, SumExpr):
        return sum(_TYPE_BOUNDS.get(tag.type, math.inf) for tag in expr.block_range)
    if isinstance(expr, RangeAggregateExpr):
        return max((_TYPE_BOUNDS.get(tag.type, math.inf) for tag in expr.block_range), default=0)
    return math.inf


def _reads_int_of_float(expr: Any) -> bool:
    """Return whether *expr* is a bit op or a shift that reads ``int()`` of a float.

    ``int()`` of a double can be near 2 ** 1024, so such a step has no bound and goes
    through ``_dbl``.  The core's ``_calc_step`` rounds the step to a double too, so a
    later bit op reads the same low bits on every engine.  ``lro()`` and ``rro()`` keep
    16 bits, so they need no rule.
    """
    if isinstance(expr, BinaryExpr):
        return expr.symbol in _BITWISE_SYMBOLS and (
            _may_be_float(expr.left) or _may_be_float(expr.right)
        )
    if isinstance(expr, UnaryExpr):
        return expr.symbol == "~" and _may_be_float(expr.operand)
    if isinstance(expr, ShiftFuncExpr):
        return expr.name in ("lsh", "rsh") and _may_be_float(expr.value)
    return False


def _small_count_literal(expr: Any) -> bool:
    """Return whether *expr* is an int constant from 0 to 64."""
    return _non_negative_int_literal(expr) and expr.value <= 64


def _exact_power_literal(expr: Any, ctx: CodegenContext) -> bool:
    """Return whether *expr* is a literal exponent whose power skips ``_pow_calc``'s guard.

    The jit traces ``_pow``, but it cannot trace the log in ``_pow_calc``.  So the kernel
    computes the exact power for an exponent up to ``POW_EXACT_MAX``.  On the board a
    Dint to the 1038th power has about 32000 bits, and nothing traces code.py.  So
    code.py computes the exact power only up to 64 and reads the log above it.
    """
    limit = POW_EXACT_MAX if ctx.kernel_runtime else 64
    return _non_negative_int_literal(expr) and 1 <= expr.value <= limit


def _calc_step(expr: Any, compiled: str, ctx: CodegenContext, strict: bool) -> str:
    """Wrap *compiled*, a step of a Math, in ``_dbl`` if its value can pass 2 ** 53.

    The core ``_calc_step`` makes the same decision.  A step is a ``CalcBinaryExpr`` or
    ``CalcUnaryExpr`` (what ``calc_form`` builds), or a shift in a Math.
    """
    if isinstance(expr, (BinaryExpr, UnaryExpr)):
        stepped = isinstance(expr, (CalcBinaryExpr, CalcUnaryExpr))
    else:
        stepped = strict
    if not stepped or _int_bound(expr) <= DOUBLE_EXACT_LIMIT:
        return compiled
    ctx.mark_helper("_dbl")
    return f"_dbl({compiled})"


def _float_without_call(expr: Any, compiled: str) -> str | None:
    """Return code for *expr* that is already a float, or None.

    A constant becomes a float literal.  A Real tag holds a float, so *compiled* is
    returned as it is.
    """
    if isinstance(expr, LiteralExpr):
        return _compile_constant(float(expr.value))
    if isinstance(expr, TagExpr) and expr.tag.type is TagType.REAL:
        return compiled
    return None


def _double_operands(expr: DoubleBinaryExpr, left: str, right: str) -> tuple[str, str]:
    """Return the compiled operands of *expr*, a step that computes in doubles.

    Python computes an int with a float in doubles, so the step needs only one float
    operand.  If neither operand is a constant or a Real tag, the left one goes through
    ``float()``.  The core converts both operands, and the result is the same.
    """
    left_float = _float_without_call(expr.left, left)
    right_float = _float_without_call(expr.right, right)
    if left_float is None and right_float is None:
        return f"float({left})", right
    return left_float or left, right_float or right


def _binary_may_raise(expr: BinaryExpr) -> bool:
    """Return whether *expr* can raise on a math error (and so, outside a Math, give 0).

    A division by a non-zero constant, a power with a non-negative integer
    constant exponent (positive in a Math), a bitwise operation on integers and a shift by a
    non-negative constant cannot; ``+``, ``-`` and ``*`` never do (a float
    overflow is Inf).  Each of them can raise when an operand is an integer too
    large for a float (:func:`_may_be_huge`), which the caller checks.
    """
    symbol = expr.symbol
    if symbol in ("/", "//", "%"):
        return not _non_zero_literal(expr.right)
    if symbol == "**":
        # A negative exponent of 0 divides by zero (in a Math, 0 ** 0 is an
        # error too); a fractional one of a negative base is complex.
        if expr.op is CALC_OPS[_op_pow]:
            return not _positive_int_literal(expr.right)
        return not _non_negative_int_literal(expr.right)
    if symbol in ("&", "|", "^"):
        return _may_be_float(expr.left) or _may_be_float(expr.right)
    if symbol in ("<<", ">>"):
        return (
            _may_be_float(expr.left)
            or _may_be_float(expr.right)
            or not _non_negative_literal(expr.right)
        )
    return False


def _may_be_huge(expr: Any) -> bool:
    """Whether *expr* may be an integer too large for a float (past 2 ** 1024).

    A ``**`` makes one from tags (``2 ** E``, ``BD ** 40``), and so can a left
    shift by more than a literal 64.  Such an integer is exact, but an operation
    that turns it into a float (``* 0.5``, ``/``, ``sin``) raises
    ``OverflowError``.  ``+``, ``-``, ``*`` of tags alone stay far below it.
    """
    if isinstance(expr, BinaryExpr):
        if expr.symbol == "**":
            return True
        if expr.symbol == "<<" and not _small_shift_literal(expr.right):
            return True
        return _may_be_huge(expr.left) or _may_be_huge(expr.right)
    if isinstance(expr, ShiftFuncExpr):
        if expr.name == "lsh" and not _small_shift_literal(expr.count):
            return True
        return _may_be_huge(expr.value) or _may_be_huge(expr.count)
    if isinstance(expr, UnaryExpr):
        return _may_be_huge(expr.operand)
    return False


def _small_shift_literal(expr: Any) -> bool:
    return isinstance(expr, LiteralExpr) and isinstance(expr.value, int) and expr.value <= 64


def _shift_count_expr(expr: Any, compiled: str, ctx: CodegenContext) -> str:
    """Return a shift count.  A negative one raises OverflowError (core ``shift_count``)."""
    if _non_negative_literal(expr):
        return compiled
    ctx.mark_helper("_bit_int")
    ctx.mark_helper("_shift_count")
    return f"_shift_count({compiled})"


def _permissive_op(
    op: str, left: str, right: str, ctx: CodegenContext, flags: str | None = None
) -> str:
    """Return ``_permissive_op(op, left, right)``, which gives the operation or 0 on a math error.

    The core's expressions give 0 where an operation raises (``_permissive`` in
    pyrung.core.expression).  In a Math (*flags*, :data:`CALC_FLAGS`) the
    error's flag is also appended.
    """
    ctx.mark_helper("_bit_int")
    ctx.mark_helper("_shift_count")
    ctx.mark_helper("_math_func")
    ctx.mark_helper("_mod")
    ctx.mark_helper("_pow")
    ctx.mark_helper("_pow_calc")
    ctx.mark_helper("_term_fail")
    ctx.mark_helper("_permissive_op")
    tail = f", {flags}" if flags else ""
    return f"_permissive_op({op!r}, {left}, {right}{tail})"


def _may_be_float(expr: Any) -> bool:
    """Return whether *expr* can compile to a float, so it may be Inf or NaN.

    This is the core's ``may_be_float``, which reads only the formula's operands.  A
    double step (``DoubleBinaryExpr``, ``DoubleUnaryExpr``) always gives a float, even
    from Int operands, so an operation on it needs the guard of a float operand.
    """
    if isinstance(expr, (DoubleBinaryExpr, DoubleUnaryExpr)):
        return True
    if isinstance(expr, BinaryExpr):
        return expr.symbol in ("/", "**") or _may_be_float(expr.left) or _may_be_float(expr.right)
    if isinstance(expr, UnaryExpr):
        return expr.symbol != "~" and _may_be_float(expr.operand)
    return may_be_float(expr)


def _bit_int_expr(expr: Any, compiled: str, ctx: CodegenContext) -> str:
    """Return ``int(compiled)`` for a bitwise or shift operand.

    An operand that may be NaN goes through ``_bit_int``, which raises
    ``OverflowError`` for NaN as ``int()`` does for Inf (the core's
    ``bit_operand``), not the ``ValueError`` of ``int(nan)``.  An operation whose
    operand may be Inf or NaN is guarded by ``_permissive_op`` or ``_rand_*``,
    which make it 0, with the out-of-range flag in a Math.
    """
    if _may_be_float(expr):
        ctx.mark_helper("_bit_int")
        return f"_bit_int({compiled})"
    return f"int({compiled})"


_ALLOWED_MATH_FUNCS = frozenset(
    {
        "sqrt",
        "sin",
        "cos",
        "tan",
        "asin",
        "acos",
        "atan",
        "radians",
        "degrees",
        "log10",
        "log",
    }
)


def _copy_converter_target_info(
    target: Tag | IndirectRef | IndirectExprRef,
    ctx: CodegenContext,
    stem: str,
) -> tuple[list[str], str, str, str | None, str]:
    if isinstance(target, Tag):
        block_info = ctx.tag_block_addresses.get(target.name)
        if block_info is None or ctx.blockless:
            return [], "scalar", _compile_lvalue(target, ctx), None, target.type.name
        block_id, addr = block_info
        binding = ctx.block_bindings.get(block_id)
        if binding is None:
            raise RuntimeError(f"Missing block binding for tag-backed target {target.name!r}")
        symbol = ctx.symbol_for_block(binding.block)
        start_var = f"_{stem}_start_idx"
        return (
            [f"{start_var} = {ctx.block_index(block_id, addr)}"],
            "block",
            symbol,
            start_var,
            target.type.name,
        )

    if isinstance(target, IndirectRef):
        binding = ctx.block_bindings.get(id(target.block))
        if binding is None:
            raise RuntimeError(f"Missing block binding for indirect target {target.block.name!r}")
        symbol = ctx.symbol_for_block(target.block)
        helper = ctx.use_indirect_block(binding.block_id)
        start_var = f"_{stem}_start_idx"
        ptr = _compile_value(target.pointer, ctx)
        if ctx.blockless:
            return (
                [f"{start_var} = {helper}(int({ptr}))"],
                "blockless_dynamic",
                ctx.block_name_tuple_symbol(binding.block_id),
                start_var,
                binding.tag_type.name,
            )
        return (
            [f"{start_var} = {helper}(int({ptr}))"],
            "block",
            symbol,
            start_var,
            binding.tag_type.name,
        )

    if isinstance(target, IndirectExprRef):
        binding = ctx.block_bindings.get(id(target.block))
        if binding is None:
            raise RuntimeError(
                f"Missing block binding for indirect expression target {target.block.name!r}"
            )
        symbol = ctx.symbol_for_block(target.block)
        helper = ctx.use_indirect_block(binding.block_id)
        start_var = f"_{stem}_start_idx"
        expr = _compile_expression_impl(target.expr, ctx)
        if ctx.blockless:
            return (
                [f"{start_var} = {helper}(int({expr}))"],
                "blockless_dynamic",
                ctx.block_name_tuple_symbol(binding.block_id),
                start_var,
                binding.tag_type.name,
            )
        return (
            [f"{start_var} = {helper}(int({expr}))"],
            "block",
            symbol,
            start_var,
            binding.tag_type.name,
        )

    raise TypeError(f"Unsupported copy modifier target type: {type(target).__name__}")


_SEQUENTIAL_TAG_RE = re.compile(r"^(.*?)(\d+)$")


def _parse_sequential_tag_name(name: str) -> tuple[str, int, int] | None:
    m = _SEQUENTIAL_TAG_RE.match(name)
    if m is None:
        return None
    prefix, suffix = m.groups()
    return prefix, int(suffix), len(suffix)


def _compute_sequential_reloads(
    target_name: str,
    ctx: CodegenContext,
    following_names: list[str] | None = None,
) -> list[tuple[int, str]] | None:
    """Return the referenced scalars that a store of several elements from *target_name* writes.

    *following_names* are the elements after the target in its block
    (``element_names_after``); a tag in no block counts on by name.
    """
    if following_names is not None:
        reloads = [
            (offset, ctx.symbol_for_tag(ctx.referenced_tags[name]))
            for offset, name in enumerate(following_names, start=1)
            if name in ctx.referenced_tags
            and name != target_name
            and name not in ctx.tag_block_addresses
            and name not in ctx.dict_backed_tag_names
        ]
        return reloads or None
    seq = _parse_sequential_tag_name(target_name)
    if seq is None:
        return None
    prefix, base, width = seq
    reloads = []
    for tag_name in list(ctx.referenced_tags):
        if (
            tag_name == target_name
            or tag_name in ctx.tag_block_addresses
            or tag_name in ctx.dict_backed_tag_names
        ):
            continue
        m = _SEQUENTIAL_TAG_RE.match(tag_name)
        if m is None:
            continue
        t_prefix = m.group(1)
        if t_prefix != prefix:
            continue
        t_idx = int(m.group(2))
        offset = t_idx - base
        if offset <= 0:
            continue
        expected_name = f"{prefix}{t_idx:0{width}d}"
        if expected_name != tag_name:
            continue
        tag = ctx.referenced_tags[tag_name]
        symbol = ctx.symbol_for_tag(tag)
        reloads.append((offset, symbol))
    return sorted(reloads) if reloads else None


def _counted_names(following_names: list[str]) -> tuple[str, int, int] | None:
    """Return the ``prefix``, base and width that most of *following_names* count on from.

    Offset 1 is ``f"{prefix}{base + 1:0{width}d}"``.  The function tries the first, middle
    and last name, because one of them may be a named slot or a mapped tag.
    """
    best: tuple[int, tuple[str, int, int]] | None = None
    for offset in sorted({1, (len(following_names) + 1) // 2, len(following_names)}):
        seq = _parse_sequential_tag_name(following_names[offset - 1])
        if seq is None:
            continue
        prefix, number, digits = seq
        suffix = following_names[offset - 1][len(prefix) :]
        width = digits if suffix.startswith("0") and digits > 1 else 1
        counted = (prefix, number - offset, width)
        misses = sum(
            name != f"{prefix}{counted[1] + i:0{width}d}"
            for i, name in enumerate(following_names, start=1)
        )
        if best is None or misses < best[0]:
            best = (misses, counted)
    return None if best is None else best[1]


def _counted_name_expr(prefix: str, base: int, width: int) -> str:
    """Return kernel source for the name ``f"{prefix}{base + _seq_i:0{width}d}"``.

    The prefix is a user's block name.  It goes in as a literal (``repr``) and never into
    an f-string, where a brace, a backslash or a quote would change it.
    """
    number = f'f"{{{base} + _seq_i}}"' if width <= 1 else f'f"{{{base} + _seq_i:0{width}d}}"'
    return f"{prefix!r} + {number}"


def _kernel_following_store_lines(values_var: str, following_names: list[str]) -> list[str]:
    """Return the kernel's stores of the elements after a static target, by their names.

    Most names are counted on from the address.  The rest are listed.  These are a named
    slot and a tag mapped onto the address.
    """
    if not following_names:
        return []
    stop = f"min(len({values_var}), {len(following_names) + 1})"
    counted = _counted_names(following_names)
    if counted is None:
        return [
            f"    _seq_names = {tuple(following_names)!r}",
            f"    for _seq_i in range(1, {stop}):",
            f"        tags[_seq_names[_seq_i - 1]] = {values_var}[_seq_i]",
        ]
    prefix, base, width = counted
    renamed = {
        offset: name
        for offset, name in enumerate(following_names, start=1)
        if name != f"{prefix}{base + offset:0{width}d}"
    }
    name_expr = _counted_name_expr(prefix, base, width)
    if not renamed:
        return [
            f"    for _seq_i in range(1, {stop}):",
            f"        tags[{name_expr}] = {values_var}[_seq_i]",
        ]
    return [
        f"    _seq_names = {renamed!r}",
        f"    for _seq_i in range(1, {stop}):",
        f"        tags[_seq_names.get(_seq_i) or {name_expr}] = {values_var}[_seq_i]",
    ]


def _number_text_lines(
    text_var: str, value_expr: str, source: Any, converter: Any, ctx: CodegenContext
) -> list[str]:
    """Return the lines that set *text_var* to a ``to_text()`` rendering of *value_expr*.

    ``copy()`` and ``fill()`` into Char share these lines, as the core shares ``_number_text``.
    """
    ctx.mark_helper("_render_text_from_numeric")
    ctx.mark_helper("_termination_char")
    source_type = "WORD" if converter.hex else _optional_value_type_name(source)
    return [
        f"{text_var} = _render_text_from_numeric(",
        f"    {value_expr},",
        f"    source_type={source_type!r},",
        f"    suppress_zero={converter.suppress_zero!r},",
        "    pad=None,",
        f"    exponential={converter.exponential!r},",
        ")",
        f"{text_var} += _termination_char({converter.termination_code!r})",
    ]


def _copy_converter_write_lines(
    *,
    values_var: str,
    target_kind: str,
    target_symbol: str,
    target_start_var: str | None,
    fault_body: list[str],
    target_name: str | None = None,
    sequential_reloads: list[tuple[int, str]] | None = None,
    kernel: bool = False,
    fit: int | None = None,
    following_names: list[str] | None = None,
) -> list[str]:
    """Write *values_var*'s elements from the target on, as many as its block holds.

    *fit* is how many elements a static target's block holds from it
    (``block_room``), ``None`` for a tag in no block, and *following_names* the
    elements after a scalar one (``element_names_after``); an indexed target's
    block array ends where its block does.  The rest are dropped, with no flag.
    """
    if target_kind == "scalar":
        first = [
            f"if len({values_var}) >= 1:",
            f"    {target_symbol} = {values_var}[0]",
        ]
        reloads = sequential_reloads or []
        if following_names is not None:
            # A target in a block: the elements after it are the block's own.
            lines = list(first)
            if kernel:
                # The kernel keeps every tag in ``tags``; generated board code has
                # no such dict and stores only the registers it references (below).
                lines += _kernel_following_store_lines(values_var, following_names)
            for offset, symbol in reloads:
                if offset <= len(following_names):
                    lines.append(f"    if len({values_var}) > {offset}:")
                    lines.append(f"        {symbol} = {values_var}[{offset}]")
            return lines
        seq = _parse_sequential_tag_name(target_name) if target_name else None
        if seq is not None:
            prefix, base, width = seq
            lines = list(first)
            if kernel:
                lines += [
                    f"    for _seq_i in range(1, len({values_var})):",
                    f"        tags[{_counted_name_expr(prefix, base, width)}] = {values_var}[_seq_i]",
                ]
            for offset, symbol in reloads:
                lines.append(f"    if len({values_var}) > {offset}:")
                lines.append(f"        {symbol} = {values_var}[{offset}]")
            return lines
        return [
            f"if len({values_var}) > 1:",
            *_indent_body(fault_body, 4),
            f"elif len({values_var}) == 1:",
            f"    {target_symbol} = {values_var}[0]",
        ]

    if target_start_var is None:
        raise RuntimeError(f"copy modifier {target_kind} target is missing start index")
    count = f"min(len({values_var}), len({target_symbol}) - {target_start_var})"
    if fit is not None:
        count = f"min(len({values_var}), {fit}, len({target_symbol}) - {target_start_var})"
    store = (
        f"tags[{target_symbol}[{target_start_var} + _copy_offset]]"
        if target_kind == "blockless_dynamic"
        else f"{target_symbol}[{target_start_var} + _copy_offset]"
    )
    return [
        f"for _copy_offset in range({count}):",
        f"    {store} = {values_var}[_copy_offset]",
    ]


def _fault_follow_lines(instr: Any, ctx: CodegenContext) -> list[str]:
    """Return the lines that clear *instr*'s followed flags when it starts, before it reads.

    A raise in the instruction's body sets the flags again.  A source naming one of the
    flags reads it off.  The lines run on each scan that the instruction runs.
    For a Math they also run on a scan where its rung is false or its one-shot does not
    fire (``guard_oneshot_execution``).
    """
    return [f"{ctx.symbol_if_referenced(name)} = False" for name in instr._fault_follows]


def _compile_guarded_instruction(
    instr: Any,
    enabled_expr: str,
    ctx: CodegenContext,
    indent: int,
    enabled_body: list[str],
    *,
    disabled_body: list[str] | None = None,
) -> list[str]:
    sp = " " * indent
    settle = _fault_follow_lines(instr, ctx)
    # A Math clears its flags on every path, so the lines go ahead of the
    # one-shot test.  Any other instruction clears its flags only as its body runs.
    idle = settle if instr._fault_settles_idle else []
    run_settle = [] if instr._fault_settles_idle else settle
    if ctx.used_indirect_blocks:
        enabled_body = [
            "try:",
            *[f"    {line}" for line in enabled_body],
            "except IndexError:",
            "    pass",
        ]
    disabled = [*idle, *(disabled_body or ())]
    if getattr(instr, "oneshot", False):
        key = f"_oneshot:{ctx.state_key_for(instr)}"
        if ctx._current_function is not None:
            ctx.mark_function_global(ctx._current_function, "_mem")
        fire = [*run_settle, *enabled_body]
        oneshot = emit_oneshot(key, enabled_expr, fire=fire, off=disabled, before=idle)
        return [f"{sp}{line}" for line in oneshot]
    body = emit_if_enabled(enabled_expr, [*settle, *enabled_body], otherwise=disabled)
    return [f"{sp}{line}" for line in body]


def _compile_assignment_lines(
    target: Tag | IndirectRef | IndirectExprRef,
    value_expr: str,
    ctx: CodegenContext,
    *,
    indent: int,
) -> list[str]:
    lvalue = _compile_lvalue(target, ctx)
    return [f"{' ' * indent}{lvalue} = {value_expr}"]


def _compile_lvalue(target: Tag | IndirectRef | IndirectExprRef, ctx: CodegenContext) -> str:
    if isinstance(target, Tag):
        if ctx.blockless and (
            target.name in ctx.tag_block_addresses or target.name in ctx.dict_backed_tag_names
        ):
            return f"tags[{target.name!r}]"
        return ctx.symbol_for_tag(target)
    if isinstance(target, IndirectRef):
        block_id = id(target.block)
        binding = ctx.block_bindings.get(block_id)
        if binding is None:
            raise RuntimeError(f"Missing block binding for indirect target {target.block.name!r}")
        helper = ctx.use_indirect_block(binding.block_id)
        ptr = _compile_value(target.pointer, ctx)
        index_expr = f"{helper}(int({ptr}))"
        if ctx.blockless:
            return f"tags[{_block_name_expr(binding.block_id, index_expr, ctx)}]"
        block_symbol = ctx.symbol_for_block(target.block)
        return f"{block_symbol}[{index_expr}]"
    if isinstance(target, IndirectExprRef):
        block_id = id(target.block)
        binding = ctx.block_bindings.get(block_id)
        if binding is None:
            raise RuntimeError(
                f"Missing block binding for indirect expression target {target.block.name!r}"
            )
        helper = ctx.use_indirect_block(binding.block_id)
        expr = _compile_expression_impl(target.expr, ctx)
        index_expr = f"{helper}(int({expr}))"
        if ctx.blockless:
            return f"tags[{_block_name_expr(binding.block_id, index_expr, ctx)}]"
        block_symbol = ctx.symbol_for_block(target.block)
        return f"{block_symbol}[{index_expr}]"
    raise TypeError(f"Unsupported assignment target: {type(target).__name__}")


def _compile_range_setup(
    range_value: Any,
    ctx: CodegenContext,
    *,
    stem: str,
    include_addresses: bool,
) -> tuple[list[str], str, str, str]:
    if not isinstance(range_value, (BlockRange, IndirectBlockRange)):
        raise TypeError(
            f"Expected BlockRange or IndirectBlockRange, got {type(range_value).__name__}"
        )
    if isinstance(range_value, BlockRange):
        name = ctx.next_name(stem)
        indices_var = f"_{name}_{'names' if ctx.blockless else 'indices'}"
        addrs_var = f"_{name}_addrs"
        layout = ctx.static_range_layout(range_value)
        addresses = list(layout.addresses)
        if not layout.uses_backing_storage:
            symbol = f"_{name}_values"
            value_exprs = [_compile_value(tag, ctx) for tag in layout.tags]
            lines = [f"{symbol} = [{', '.join(value_exprs)}]"]
            indices_expr = _sequence_expr(list(range(len(layout.tags))))
            lines.append(f"{indices_var} = {indices_expr}")
            if include_addresses:
                lines.append(f"{addrs_var} = {_sequence_expr(addresses)}")
            else:
                addrs_var = "[]"
            return lines, symbol, indices_var, addrs_var
        binding = ctx.block_bindings[id(range_value.block)]
        symbol = "tags" if ctx.blockless else ctx.symbol_for_block(range_value.block)
        if ctx.blockless:
            indices_expr = repr(tuple(binding.block._get_tag(addr).name for addr in addresses))
        else:
            indices = [ctx.block_index(binding.block_id, addr) for addr in addresses]
            indices_expr = _sequence_expr(indices)
        lines = [f"{indices_var} = {indices_expr}"]
        if include_addresses:
            lines.append(f"{addrs_var} = {_sequence_expr(addresses)}")
        else:
            addrs_var = "[]"
        return lines, symbol, indices_var, addrs_var

    binding = ctx.block_bindings[id(range_value.block)]
    symbol = "tags" if ctx.blockless else ctx.symbol_for_block(range_value.block)
    helper = ctx.use_window_addrs_block(binding.block_id)
    name = ctx.next_name(stem)
    start_var = f"_{name}_start"
    end_var = f"_{name}_end"
    addr_var = f"_{name}_addr"
    idx_var = f"_{name}_{'name' if ctx.blockless else 'idx'}"
    indices_var = f"_{name}_{'names' if ctx.blockless else 'indices'}"
    addrs_var = f"_{name}_addrs"
    start_expr = _compile_address_expr(range_value.start_expr, ctx)
    end_expr = _compile_address_expr(range_value.end_expr, ctx)
    lines = [
        f"{start_var} = int({start_expr})",
        f"{end_var} = int({end_expr})",
        f"{indices_var} = []",
    ]
    if include_addresses:
        lines.append(f"{addrs_var} = []")
    else:
        addrs_var = "[]"
    lines.append(f"for {addr_var} in {helper}({start_var}, {end_var}):")
    resolved_expr = f"{addr_var} - {binding.start}"
    if ctx.blockless:
        name_expr = _block_name_expr(binding.block_id, resolved_expr, ctx)
        lines.append(f"    {idx_var} = {name_expr}")
    else:
        lines.append(f"    {idx_var} = {resolved_expr}")
    lines.append(f"    {indices_var}.append({idx_var})")
    if include_addresses:
        lines.append(f"    {addrs_var}.append(int({addr_var}))")
    if range_value.reverse_order:
        lines.append(f"{indices_var}.reverse()")
        if include_addresses:
            lines.append(f"{addrs_var}.reverse()")
    return lines, symbol, indices_var, addrs_var


def _compile_range_flush(
    range_value: Any,
    symbol: str,
    ctx: CodegenContext,
) -> list[str]:
    """Flush a specialized static range's value list to its semantic tags."""

    if not isinstance(range_value, BlockRange):
        return []
    layout = ctx.static_range_layout(range_value)
    if layout.uses_backing_storage:
        return []
    return [
        f"{_compile_lvalue(tag, ctx)} = {symbol}[{index}]" for index, tag in enumerate(layout.tags)
    ]


def _sequence_expr(values: list[int]) -> str:
    if not values:
        return "[]"
    if len(values) == 1:
        return repr(range(values[0], values[0] + 1))

    step = values[1] - values[0]
    if step != 0 and all(values[i + 1] - values[i] == step for i in range(len(values) - 1)):
        return repr(range(values[0], values[-1] + step, step))
    return repr(values)


def _pack_store_expr(value_expr: str, dest_type: str, ctx: CodegenContext) -> str:
    if dest_type == "REAL":
        ctx.mark_helper("_int_to_float_bits")
        return f"_int_to_float_bits({value_expr})"
    if dest_type == "INT":
        ctx.mark_helper("_wrap_int")
        return f"_wrap_int(int({value_expr}), 16, True)"
    if dest_type == "DINT":
        ctx.mark_helper("_wrap_int")
        return f"_wrap_int(int({value_expr}), 32, True)"
    if dest_type == "WORD":
        return f"(int({value_expr}) & 0xFFFF)"
    raise TypeError(f"Unsupported pack destination type: {dest_type}")


def _calc_store_expr(value_expr: str, dest_type: str, mode: str, ctx: CodegenContext) -> str:
    if mode == "hex":
        return f"(int({value_expr}) & 0xFFFF)"
    if dest_type == "BOOL":
        return f"bool({value_expr})"
    if dest_type == "REAL":
        return f"float({value_expr})"
    if dest_type == "CHAR":
        raise TypeError(
            "math() cannot write into a Char tag, because a Char tag holds only text. "
            "This is a bug in pyrung. Please report it."
        )
    if dest_type == "WORD":
        return f"(int({value_expr}) & 0xFFFF)"
    if dest_type == "INT":
        ctx.mark_helper("_wrap_int")
        return f"_wrap_int(int({value_expr}), 16, True)"
    if dest_type == "DINT":
        ctx.mark_helper("_wrap_int")
        return f"_wrap_int(int({value_expr}), 32, True)"
    return value_expr


def _load_cast_expr(value_expr: str, tag_type: str) -> str:
    if tag_type == "BOOL":
        return f"bool({value_expr})"
    if tag_type == "INT":
        return f"max({_INT_MIN}, min({_INT_MAX}, int({value_expr})))"
    if tag_type == "DINT":
        return f"max({_DINT_MIN}, min({_DINT_MAX}, int({value_expr})))"
    if tag_type == "WORD":
        return f"(int({value_expr}) & 0xFFFF)"
    if tag_type == "REAL":
        return f"float({value_expr})"
    if tag_type == "CHAR":
        # A blank TXT is NUL; a saved "" (or a non-string) loads as one.
        return f"(({value_expr} or '\\x00') if isinstance({value_expr}, str) else '\\x00')"
    return value_expr


def _compile_set_out_of_range_fault_body(ctx: CodegenContext) -> list[str]:
    fault_symbol = ctx.symbol_if_referenced(_FAULT_OUT_OF_RANGE_TAG)
    if fault_symbol is None:
        return ["pass"]
    return [f"{fault_symbol} = True"]


def _copy_clamp_condition(value_var: str, dest_type: str, source_type: str | None) -> str | None:
    """Return the test for whether a Copy of *value_var* into *dest_type* stops at a limit.

    Return None if the Copy cannot stop at a limit.  The test is false for a value that the
    store only truncates.  For example, 32767.5 into an INT stores 32767 and does not count
    as a clamp.  +/-Inf passes
    and NaN compares false, because a clamp pins Inf and stores NaN as 0.  Text converts
    in the store and never clamps here.  A Word into an INT keeps its bits.  A REAL
    register clamps into a DINT with no flag (``_copy_clamps``).
    """
    bounds = {"INT": (-32768, 32767), "DINT": (-2147483648, 2147483647)}.get(dest_type)
    if bounds is None or source_type == "CHAR":
        return None
    if dest_type == "DINT" and source_type == "REAL":
        return None
    if dest_type == "INT" and source_type == "WORD":
        return None
    lower, upper = bounds
    return f"{value_var} >= {upper + 1} or {value_var} <= {lower - 1}"


def _compile_set_address_error_fault_body(ctx: CodegenContext) -> list[str]:
    fault_symbol = ctx.symbol_if_referenced(_FAULT_ADDRESS_ERROR_TAG)
    if fault_symbol is None:
        return ["pass"]
    return [f"{fault_symbol} = True"]


def _compile_target_write_lines(
    target: Coil,
    value_expr: str,
    ctx: CodegenContext,
    indent: int,
) -> list[str]:
    sp = " " * indent
    match target:
        case TagArg(tag=tag):
            return [f"{sp}{_compile_lvalue(tag, ctx)} = {value_expr}"]
        case RangeArg(span=span):
            return _compile_range_write_lines(span, value_expr, ctx, sp)
        case _:
            assert_never(target)


def _compile_range_write_lines(
    span: BlockRange, value_expr: str, ctx: CodegenContext, sp: str
) -> list[str]:
    layout = ctx.static_range_layout(span)
    if not layout.uses_backing_storage:
        lines = [f"{sp}{_compile_lvalue(tag, ctx)} = {value_expr}" for tag in layout.tags]
        return lines if lines else [f"{sp}pass"]

    if ctx.blockless:
        setup, symbol, indices_var, _ = _compile_range_setup(
            span,
            ctx,
            stem="targetwrite",
            include_addresses=False,
        )
        lines = [f"{sp}{line}" for line in setup]
        lines.extend(
            [
                f"{sp}for _target_name in {indices_var}:",
                f"{sp}    {_range_item_write_expr(symbol, '_target_name', value_expr)}",
            ]
        )
        return lines

    binding = ctx.block_bindings[id(span.block)]
    symbol = ctx.symbol_for_block(span.block)
    lines: list[str] = []
    for addr in span.addresses:
        index = ctx.block_index(binding.block_id, addr)
        lines.append(f"{sp}{symbol}[{index}] = {value_expr}")
    return lines if lines else [f"{sp}pass"]


def _compile_address_expr(
    addr: int | Tag | Any,
    ctx: CodegenContext,
    *,
    scalar_snapshots: dict[str, str] | None = None,
    block_snapshots: dict[int, str] | None = None,
) -> str:
    if isinstance(addr, int):
        return repr(addr)
    if isinstance(addr, Tag):
        return _snapshot_tag_symbol(
            addr,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
        )
    if isinstance(addr, Expression):
        return _compile_expression_impl(
            addr,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
        )
    raise TypeError(f"Unsupported indirect address expression type: {type(addr).__name__}")


def _compile_condition_element_read(
    block: Any,
    binding: Any,
    addr_expr: str,
    ctx: CodegenContext,
    block_snapshots: dict[int, str] | None,
) -> str:
    """Return a rung condition's read of ``block[addr]``.  Outside the block it reads 0, no flag."""
    index_expr = f"{ctx.use_condition_index_block(binding.block_id)}(int({addr_expr}))"
    return _element_read_or_default(block, binding, index_expr, ctx, block_snapshots)


def _compile_source_element_read(
    block: Any,
    binding: Any,
    addr_expr: str,
    ctx: CodegenContext,
    block_snapshots: dict[int, str] | None,
) -> str:
    """Return an instruction's read of ``block[addr]``.

    Past the block it reads 0 with no flag.  Below the block it sets the address-error
    flag and raises an IndexError (``_read_index_*``).
    """
    index_expr = f"{ctx.use_read_index_block(binding.block_id)}(int({addr_expr}))"
    return _element_read_or_default(block, binding, index_expr, ctx, block_snapshots)


def _past_end_keeps(value: Any) -> bool:
    """Return True for a pointer into a bank whose Copy writes nothing past its end."""
    return isinstance(value, (IndirectRef, IndirectExprRef)) and value.block._past_end_keeps


def _refuse(ctx: CodegenContext, error: type[Exception], message: str) -> NoReturn:
    """Raise *error* for an instruction that stepping raises on, or make the kernel decline.

    `generate_circuitpy()` raises *error*.  Stepping raises it only when the instruction
    reaches the check.  An instruction on a rung that does not run never reaches it.  A
    pack or unpack with a pointer outside its bank does not reach it either.  So the
    runner's kernel raises `NotImplementedError`, and the runner steps those scans.
    """
    if ctx.kernel_runtime:
        raise NotImplementedError(message)
    raise error(message)


def _pointer_check_lines(ref: Any, ctx: CodegenContext, *, past_end_drops: bool) -> list[str]:
    """Return lines that check the pointer *ref* on one side of a copy, pack or unpack.

    *ref* is a copy's target, the destination of `pack_bits()` or `pack_words()`, or an
    unpack's source.  Stepping checks this pointer before it touches the other side, so the
    caller puts these lines first.  A pointer below its bank or in a gap sets the
    address-error flag and raises IndexError, and the guard drops the instruction.

    With *past_end_drops*, a pointer past the bank's end raises with no flag.  The
    destination of `pack_bits()` or `pack_words()` needs this.  Without it, a pointer past
    the end passes.  A copy's target needs that, because stepping still reads the source.
    An unpack's source needs it too, because stepping reads past the end as the type's zero.

    Return no lines for anything but a pointer.
    """
    if not isinstance(ref, (IndirectRef, IndirectExprRef)):
        return []
    binding = ctx.block_bindings.get(id(ref.block))
    if binding is None:
        raise RuntimeError(f"Missing block binding for indirect ref {ref.block.name!r}")
    helper = ctx.use_indirect_block(binding.block_id)
    if isinstance(ref, IndirectRef):
        addr_expr = _compile_value(ref.pointer, ctx)
    else:
        addr_expr = _compile_expression_impl(ref.expr, ctx)
    if past_end_drops:
        return [f"{helper}(int({addr_expr}))"]
    addr_var = f"_{ctx.next_name('ptr')}_addr"
    return [
        f"{addr_var} = int({addr_expr})",
        f"if {addr_var} <= {binding.end}:",
        f"    {helper}({addr_var})",
    ]


def _copy_source_past_end_test(value: Any, ctx: CodegenContext) -> str | None:
    """Return a test that a Copy's source pointer is past the end of its bank.

    Return ``None`` for a source that :func:`_past_end_keeps` does not hold.
    """
    if not _past_end_keeps(value):
        return None
    binding = ctx.block_bindings.get(id(value.block))
    if binding is None:
        raise RuntimeError(f"Missing block binding for indirect ref {value.block.name!r}")
    if isinstance(value, IndirectRef):
        addr_expr = _compile_value(value.pointer, ctx)
    else:
        addr_expr = _compile_expression_impl(value.expr, ctx)
    return f"int({addr_expr}) > {binding.end}"


def _compile_copy_source(value: Any, ctx: CodegenContext) -> str:
    """Return a Copy's source, read as :func:`_compile_value` reads it.

    A pointer into a bank whose Copy writes nothing past its end (``Block._past_end_keeps``)
    is the exception.  Past the end, such a pointer raises IndexError with no flag
    (``_resolve_index_*``), and the guard drops the copy.
    """
    if not _past_end_keeps(value):
        return _compile_value(value, ctx)
    binding = ctx.block_bindings.get(id(value.block))
    if binding is None:
        raise RuntimeError(f"Missing block binding for indirect ref {value.block.name!r}")
    if isinstance(value, IndirectRef):
        addr_expr = _compile_value(value.pointer, ctx)
    else:
        addr_expr = _compile_expression_impl(value.expr, ctx)
    index_expr = f"{ctx.use_indirect_block(binding.block_id)}(int({addr_expr}))"
    return _element_read_or_default(value.block, binding, index_expr, ctx, None)


def _element_read_or_default(
    block: Any,
    binding: Any,
    index_expr: str,
    ctx: CodegenContext,
    block_snapshots: dict[int, str] | None,
) -> str:
    """Read the element at *index_expr*, or the type's zero if it is -1."""
    block_id = id(block)
    default = _TYPE_DEFAULTS[binding.tag_type]
    if block_snapshots is not None and block_id in block_snapshots:
        ctx.mark_helper("_cond_elem")
        return f"_cond_elem({block_snapshots[block_id]}, {index_expr}, {default!r})"
    if ctx.blockless:
        ctx.mark_helper("_cond_tag_elem")
        names = ctx.block_name_tuple_symbol(binding.block_id)
        return f"_cond_tag_elem(tags, {names}, {index_expr}, {default!r})"
    ctx.mark_helper("_cond_elem")
    return f"_cond_elem({ctx.symbol_for_block(block)}, {index_expr}, {default!r})"


def _compile_indirect_value(
    indirect_ref: IndirectRef,
    ctx: CodegenContext,
    *,
    scalar_snapshots: dict[str, str] | None = None,
    block_snapshots: dict[int, str] | None = None,
    condition: bool = False,
) -> str:
    binding = ctx.block_bindings.get(id(indirect_ref.block))
    if binding is None:
        raise RuntimeError(f"Missing block binding for indirect ref {indirect_ref.block.name!r}")
    ptr = _compile_value(
        indirect_ref.pointer,
        ctx,
        scalar_snapshots=scalar_snapshots,
        block_snapshots=block_snapshots,
    )
    if condition:
        return _compile_condition_element_read(
            indirect_ref.block, binding, ptr, ctx, block_snapshots
        )
    return _compile_source_element_read(indirect_ref.block, binding, ptr, ctx, block_snapshots)


def _compile_value(
    value: Any,
    ctx: CodegenContext,
    *,
    scalar_snapshots: dict[str, str] | None = None,
    block_snapshots: dict[int, str] | None = None,
    strict: bool = False,
    condition: bool = False,
) -> str:
    """Return *value* as a Python expression.

    Pass *strict* for a Math (see _compile_expression_impl).  Pass *condition* for a rung
    condition's operand.  Then an indexed element outside its block reads as 0, with no
    fault flag.
    """
    if isinstance(value, ImmediateRef):
        value = value.value
    if isinstance(value, Tag):
        return _snapshot_tag_symbol(
            value,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
        )
    if isinstance(value, IndirectRef):
        return _compile_indirect_value(
            value,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
            condition=condition,
        )
    if isinstance(value, IndirectExprRef):
        binding = ctx.block_bindings.get(id(value.block))
        if binding is None:
            raise RuntimeError(
                f"Missing block binding for indirect expression ref {value.block.name!r}"
            )
        expr = _compile_expression_impl(
            value.expr,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
            strict=strict,
        )
        if condition:
            return _compile_condition_element_read(value.block, binding, expr, ctx, block_snapshots)
        if strict and _may_be_double(expr):
            # A Math's integer step past 2 ** 53 is a double (_dbl), so the address
            # can be +/-Inf or NaN, which _addr_int makes -1: below every block,
            # the address error and nothing written (core IndirectExprRef.resolve_ctx).
            ctx.mark_helper("_addr_int")
            expr = f"_addr_int({expr})"
        return _compile_source_element_read(value.block, binding, expr, ctx, block_snapshots)
    if isinstance(value, Expression):
        return _compile_expression_impl(
            value,
            ctx,
            scalar_snapshots=scalar_snapshots,
            block_snapshots=block_snapshots,
            strict=strict,
        )
    return _compile_constant(value)


def _compile_preset(preset: Preset, ctx: CodegenContext) -> str:
    """Return a preset or a step number as a Python expression: the tag's symbol or the constant."""
    match preset:
        case TagArg(tag=tag):
            return _compile_value(tag, ctx)
        case ConstArg(value=value):
            return _compile_constant(value)
        case _:
            assert_never(preset)


class UnsupportedValue(NotImplementedError):
    """Raised when generated code cannot hold a value that the program reads.

    The runner treats it as a kernel it cannot build and steps the scans.
    ``compile_instruction`` adds the call and its place to the message, and sets
    ``located``.
    """

    located = False


def _compile_constant(value: Any) -> str:
    """Return *value* as a Python literal, or raise :class:`UnsupportedValue`.

    Only the constants that generated code reads the way stepping does pass.  The repr()
    of anything else, such as a range, a structure, a Block, Inf, NaN or bytes, either
    names something that generated code does not define or computes something else.
    """
    if type(value) in (bool, int, str) or (type(value) is float and math.isfinite(value)):
        return repr(value)
    if isinstance(value, IntEnum):
        # Stepping stores the member's number.  A StrEnum stays out, because stepping
        # stores the member itself in a TXT.
        return repr(int(value))
    raise UnsupportedValue(f"It reads {_shown_value(value)} as a value.")


def _shown_value(value: Any) -> str:
    """Return how the program wrote *value*, as far as it can be told."""
    from enum import Enum

    from pyrung.core.memory_block import Block, RangeSlotView, SlotView
    from pyrung.core.structure import InstanceView

    if isinstance(value, Enum):
        return f"{type(value).__name__}.{value.name}"
    if isinstance(value, InstanceView):
        return f"{value._owner.name}[{value._index}]"
    if isinstance(value, (SlotView, RangeSlotView)):
        return "a .slot() view"
    if isinstance(value, (BlockRange, IndirectBlockRange)):
        return "a range from .select()"
    if isinstance(value, Block):
        return f"the whole block {value.name}"
    name = getattr(value, "name", None)
    return name if isinstance(name, str) else repr(value)
