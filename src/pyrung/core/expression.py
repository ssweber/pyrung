"""Math expression support for pyrung engine.

Enables native Python expressions with Tags in conditions and instruction arguments:
    with rung((DS[1] + DS[2]) > 100):     # Expression in condition
    copy(DS[1] * 2 + Offset, Result)      # Expression in copy source
"""

from __future__ import annotations

import functools
import itertools
import math
import operator
import weakref
from abc import ABC, abstractmethod
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from pyrung.core._source import _capture_source

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from pyrung.core.context import ConditionView, ScanContext
    from pyrung.core.memory_block import BlockRange
    from pyrung.core.tag import Tag

Numeric = int | float


# =============================================================================
# Operator functions
# =============================================================================


#: While ``math()`` evaluates its formula, this holds the list that the failing operations
#: append their fault flags (tag names) to. It is ``None`` everywhere else.
#:
#: A math error affects only the operation that failed, as in CLICK's Math. The
#: operation returns 0 and the formula carries on. Hardware, 2026-11-06: ``7 / 0 + 5``
#: and ``(7 / 0 + 1) * 5`` are 5, into a DF too, and so is ``SQRT(-4.0) + 5``.
#: In a Math the failing operation also adds its flag to this list:
#:
#: - A division by zero adds SC40 (``fault.division_error``).
#: - A domain error or a MOD by zero adds SC46 (``fault.math_operation_error``).
#: - An Inf or NaN into a bitwise operation, or ``abs()`` of a type's bottom value,
#:   adds SC43 (``fault.out_of_range``).
#: - A :class:`QuietMathError` adds no flag.
#:
#: ``math()`` sets the flags once the formula is done. A REAL can hold +/-Inf itself
#: (a Math overflow), so ``math()`` cannot tell a division by zero from an Inf operand
#: afterwards.
#:
#: Everywhere else (a rung condition, a copy source, a forloop count, a pointer
#: expression) an expression is permissive in the same way and sets no flag. That is
#: pyrung's choice, because CLICK has no expressions outside Math. See
#: :func:`_permissive`.
CALC_FAULTS: ContextVar[list[str] | None] = ContextVar("pyrung_calc_faults", default=None)

DIVISION_FAULT = "fault.division_error"
OUT_OF_RANGE_FAULT = "fault.out_of_range"
MATH_OPERATION_FAULT = "fault.math_operation_error"


def _permissive(error: Exception) -> int:
    """Return 0 as the value of an operation that raised *error*.

    The 0 replaces only that operation's term. Inside a Math (:data:`CALC_FAULTS`)
    this function also records the error's flag.
    """
    faults = CALC_FAULTS.get()
    if faults is not None:
        if isinstance(error, ZeroDivisionError):
            faults.append(DIVISION_FAULT)
        elif isinstance(error, OverflowError):
            faults.append(OUT_OF_RANGE_FAULT)
        elif isinstance(error, MathDomainError):
            faults.append(MATH_OPERATION_FAULT)
    return 0


class QuietMathError(ArithmeticError):
    """A math error CLICK's Math answers with 0 and no fault flag.

    ``0 ** 0`` is such an error (a CLICK read 0 and no flag). Only
    :func:`_op_pow_calc`, which :func:`~pyrung.core.instruction.calc.calc_form` puts
    in a Math, raises it. The operation is 0 and the formula carries on, as for every
    math error (:data:`CALC_FAULTS`). So ``0 ^ 0 + 5`` is 5 (hardware, 2026-11-10).
    Outside a Math, ``0 ** 0`` is 1, as in Python.
    """


#: A CLICK Math computes in doubles, so it rounds an integer step past this limit.
DOUBLE_EXACT_LIMIT = 1 << 53


def to_double(value: int) -> float:
    """Return an integer step past :data:`DOUBLE_EXACT_LIMIT` as the double a CLICK holds.

    Python rounds an int to the nearest double, as the double operation would. An int
    past the double range becomes +/-Inf.
    """
    try:
        return float(value)
    except OverflowError:
        return math.inf if value > 0 else -math.inf


def _op_div(a: Numeric, b: Numeric) -> Numeric:
    if b == 0:
        faults = CALC_FAULTS.get()
        if faults is not None:
            faults.append(DIVISION_FAULT)
        return 0
    return a / b


def _op_hex_div(a: Numeric, b: Numeric) -> Numeric:
    """Return ``a / b`` rounded down to a whole number, as a CLICK's hex Math divides.

    A CLICK was read rounding each quotient down, whatever the signs.  ``7h / 2h * 2h``
    stores 6h.  ``( 0h - DH1 ) / 3h`` with 1h stores FFFFh, which is -1, and
    ``5h / ( 0h - 3h )`` stores FFFEh, which is -2 (hardware, 2026-11-26 and 2026-11-27).
    That is Python's ``//``.  The hex MOD truncates instead (:func:`_op_mod`), so
    ``5h MOD ( 0h - 3h )`` stores 2h.  ``calc_form`` runs ``/`` as this function in a hex
    Math.  A division by 0 is 0 and sets SC40, as in :func:`_op_div`.

    A float operand comes from a float constant, a ``**``, ``sqrt()`` or another math
    function, or a step past 2 ** 53.  The function then rounds the double quotient down,
    so ``3 / 0.1`` is 30.  Python's ``//`` would round the exact quotient and give 29.
    """
    if b == 0:
        faults = CALC_FAULTS.get()
        if faults is not None:
            faults.append(DIVISION_FAULT)
        return 0
    if isinstance(a, int) and isinstance(b, int):
        return a // b
    quotient = a / b
    return quotient // 1 if math.isfinite(quotient) else quotient


def _op_mod(a: Numeric, b: Numeric) -> Numeric:
    """Return ``a MOD b`` as CLICK's Math computes it, truncated with the sign of *a*.

    ``-7 MOD 2`` is -1 and ``7 MOD -2`` is 1, for Int and Real alike. That matches C's
    ``fmod``. Python's ``%`` floors instead. ``math()`` runs ``%`` as this function.
    Anywhere else ``%`` is Python's.

    A MOD by 0 raises :class:`MathDomainError`. In a Math the MOD is then 0 and sets
    SC46, and the rest of the formula runs. A CLICK stored 1 for ``( DS1 MOD DS2 ) + DS3``
    with 5, 0 and 1, and 0 for a hex ``DH1 MOD DH2`` with 5h and 0h. Both set SC46
    (hardware, 2026-11-26). Into a DF the MOD is 0.0 (``7.5 MOD 0.0`` read 0.0).

    A float 0 has the dividend's sign, as ``fmod`` gives it. A CLICK stored -0.0 for
    ``DF -0.0 MOD DF 5.0`` (hardware, 2026-11-26).
    """
    if b == 0:
        raise MathDomainError("MOD by zero")
    remainder = abs(a) % abs(b)
    if not remainder and isinstance(remainder, float):
        return math.copysign(0.0, a)
    return -remainder if a < 0 else remainder


def _op_pow(a: Numeric, b: Numeric) -> Numeric:
    """Return ``a ** b``, with +/-Inf for a float result past the float range (IEEE 754).

    Python raises ``OverflowError`` where ``*`` would give Inf. Here ``Big ** 2`` is
    Inf, as ``Big * Big`` is, and it is not a math error. The sign follows IEEE. The
    result is negative only for a negative base and an odd integer exponent.

    A power of two ints is exact while it is in the double range. Past the range it is
    +/-Inf, as a Math rounds it, so the result never depends on how large the exponent
    is. A power that is surely past the range is not computed, because Python's exact
    ``5 ** 2147483647`` would take hours. The limits come before the log, so an exponent
    too large for a float gives Inf here too, as in the generated ``_pow``.
    """
    if type(a) is int and type(b) is int and b > 0 and abs(a) > 1:
        if b > POW_EXACT_MAX or abs(a) >= DOUBLE_INT_LIMIT or int_power_past_doubles(a, b):
            return -math.inf if a < 0 and b % 2 else math.inf
        result = a**b
        if -DOUBLE_INT_LIMIT < result < DOUBLE_INT_LIMIT:
            return result
        return -math.inf if result < 0 else math.inf
    try:
        result = a**b
    except OverflowError:
        if not (isinstance(a, float) or isinstance(b, float)):
            raise  # an int too large for a float: in a Math the result is 0, with SC43
        odd = b % 2 == 1 if isinstance(b, int) else b.is_integer() and int(b) % 2 == 1
        negative = a < 0 and odd
        return -math.inf if negative else math.inf
    if isinstance(result, complex):
        # A negative base to a fractional power (``(-8.0) ** 0.5``) has no real value.
        # That is a math error, as ``sqrt(-1)`` is (a Math sets SC46).
        raise MathDomainError(f"({a!r}) ** {b!r}: math domain error")
    return result


#: ln(2 ** 1024) is about 709.8.  A power whose natural log is above 709.8 is past the
#: double range.  ``POW_LOG_LIMIT`` is 10 higher, so a rounding error in the log never
#: marks a finite power as Inf.
POW_LOG_LIMIT = 720.0

#: ln(2) * 1039 is above ``POW_LOG_LIMIT``.  So a power of an int other than -1, 0 and 1
#: is past the double range when the exponent is above ``POW_EXACT_MAX``.  Up to it, the
#: exact power is cheap.
POW_EXACT_MAX = int(POW_LOG_LIMIT / math.log(2))

#: The smallest int that ``float()`` rounds past the double range.
DOUBLE_INT_LIMIT = 2**1024 - 2**970


def int_power_past_doubles(a: Numeric, b: Numeric) -> bool:
    """Return whether ``a ** b`` of two ints is surely past the double range.

    Such a power is +/-Inf, so :func:`_op_pow` need not compute it.  Python's exact
    ``5 ** 2147483647`` would take hours.  The test reads only a log, so it is cheap.
    """
    return (
        type(a) is int
        and type(b) is int
        and b > 0
        and abs(a) > 1
        and math.log(abs(a)) * b > POW_LOG_LIMIT
    )


def _op_pow_calc(a: Numeric, b: Numeric) -> Numeric:
    """Return ``a ** b`` as a Math computes it.

    ``0 ^ 0`` raises :class:`QuietMathError`, and 0 to a negative power is +Inf.
    CLICK's Math stores +Inf for ``0.0 ^ -1.0`` into a DF. It stores 0 for
    ``0 ^ -1 + 5`` into a DS, because the whole formula is +Inf (hardware, 2026-11-10).
    Python raises ``ZeroDivisionError`` for both.

    A power of two ints past the double range is +/-Inf.  This function tests the log
    first (:func:`int_power_past_doubles`).  So an exponent too large for a float raises
    ``OverflowError``, and the Math stores 0 with SC43, as the generated ``_pow_calc``
    does.
    """
    if a == 0 and b <= 0:
        if b == 0:
            raise QuietMathError(f"({a!r}) ** {b!r}")
        return math.inf
    if int_power_past_doubles(a, b):
        return -math.inf if a < 0 and b % 2 else math.inf
    return _op_pow(a, b)


#: Maps each op of a formula to the op that ``math()`` runs in its place (``calc_form``).
CALC_OPS: dict[Any, Any] = {operator.mod: _op_mod, _op_pow: _op_pow_calc}


def bit_operand(value: Numeric) -> int:
    """Return ``int(value)`` for an operand of a bitwise or shift operation.

    ``int()`` raises ``OverflowError`` for an Inf. For a NaN it raises ``ValueError``,
    so this function raises ``OverflowError`` for a NaN too. In a Math the operation
    is then 0 and sets the out-of-range flag for either. The compiled kernel and the
    generated CircuitPython use the ``_bit_int`` helper, which does the same.
    """
    if value != value:  # NaN
        raise OverflowError("cannot convert float NaN to integer")
    return int(value)


def _op_and(a: Numeric, b: Numeric) -> int:
    return bit_operand(a) & bit_operand(b)


def _op_or(a: Numeric, b: Numeric) -> int:
    return bit_operand(a) | bit_operand(b)


def _op_xor(a: Numeric, b: Numeric) -> int:
    return bit_operand(a) ^ bit_operand(b)


def shift_count(value: Numeric) -> int:
    """Return ``bit_operand(value)`` for a shift count, which must not be negative.

    A negative count raises ``OverflowError``, where Python raises ``ValueError``. So in
    a Math the shift is 0 and sets the out-of-range flag. That is pyrung's choice.
    The compiled kernel and the generated CircuitPython use ``_shift_count``.
    """
    count = bit_operand(value)
    if count < 0:
        raise OverflowError("negative shift count")
    return count


def _op_lshift(a: Numeric, b: Numeric) -> int:
    return bit_operand(a) << shift_count(b)


def _op_rshift(a: Numeric, b: Numeric) -> int:
    return bit_operand(a) >> shift_count(b)


def _op_invert(a: Numeric) -> int:
    return ~bit_operand(a)


#: The bottom of each signed range, which ABS cannot take. ``math()`` swaps ``abs()`` of
#: an Int or Dint tag for the op of its own type. The error affects only the ABS, as
#: for every math error. ``ABS(DS1) + 1`` with DS1 = -32768 is 1 with SC43, and
#: ``ABS(DS1)`` into a DD is 0 with SC43 (hardware, 2026-11-10).
ABS_FLOORS: dict[str, int] = {"INT": -32768, "DINT": -2147483648}


def _abs_of_int(a: Numeric) -> Numeric:
    """Return the ABS of an Int.

    ``ABS(-32768)`` has no Int result, so it raises ``OverflowError``. In a Math the ABS
    is 0, with SC43.
    """
    if a == -32768:
        raise OverflowError("ABS of -32768")
    return abs(a)


def _abs_of_dint(a: Numeric) -> Numeric:
    """Return the ABS of a Dint.

    ``ABS(-2147483648)`` has no Dint result, so it raises ``OverflowError``. In a Math
    the ABS is 0, with SC43.
    """
    if a == -2147483648:
        raise OverflowError("ABS of -2147483648")
    return abs(a)


#: Maps a tag type name to the ``abs()`` that ``math()`` runs for a tag of that type.
ABS_OF_TYPE: dict[str, Any] = {"INT": _abs_of_int, "DINT": _abs_of_dint}


# =============================================================================
# Base Expression Class
# =============================================================================


class Expression(ABC):
    """Base class for all mathematical expressions.

    Expressions are lazy-evaluated at scan time against a ScanContext.
    They can be composed using arithmetic operators and compared to
    produce Conditions.
    """

    @abstractmethod
    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        """Evaluate this expression against a ScanContext.

        Args:
            ctx: ScanContext for resolving tag values.

        Returns:
            The numeric result of the expression.
        """
        pass

    # =========================================================================
    # Arithmetic Operators -> Expression
    # =========================================================================

    def __add__(self, other: Expression | Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), operator.add, "+")

    def __radd__(self, other: Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), operator.add, "+")

    def __sub__(self, other: Expression | Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), operator.sub, "-")

    def __rsub__(self, other: Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), operator.sub, "-")

    def __mul__(self, other: Expression | Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), operator.mul, "*")

    def __rmul__(self, other: Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), operator.mul, "*")

    def __truediv__(self, other: Expression | Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), _op_div, "/")

    def __rtruediv__(self, other: Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), _op_div, "/")

    def __floordiv__(self, other: Expression | Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), operator.floordiv, "//")

    def __rfloordiv__(self, other: Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), operator.floordiv, "//")

    def __mod__(self, other: Expression | Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), operator.mod, "%")

    def __rmod__(self, other: Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), operator.mod, "%")

    def __pow__(self, other: Expression | Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), _op_pow, "**")

    def __rpow__(self, other: Numeric) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), _op_pow, "**")

    def __neg__(self) -> UnaryExpr:
        return UnaryExpr(_wrap(self), operator.neg, "-")

    def __pos__(self) -> UnaryExpr:
        return UnaryExpr(_wrap(self), operator.pos, "+")

    def __abs__(self) -> UnaryExpr:
        return UnaryExpr(_wrap(self), abs, "abs")

    # =========================================================================
    # Bitwise Operators -> Expression
    # =========================================================================

    def __and__(self, other: Expression | int) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), _op_and, "&")

    def __rand__(self, other: int) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), _op_and, "&")

    def __or__(self, other: Expression | int) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), _op_or, "|")

    def __ror__(self, other: int) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), _op_or, "|")

    def __xor__(self, other: Expression | int) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), _op_xor, "^")

    def __rxor__(self, other: int) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), _op_xor, "^")

    def __lshift__(self, other: Expression | int) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), _op_lshift, "<<")

    def __rlshift__(self, other: int) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), _op_lshift, "<<")

    def __rshift__(self, other: Expression | int) -> BinaryExpr:
        return BinaryExpr(_wrap(self), _wrap(other), _op_rshift, ">>")

    def __rrshift__(self, other: int) -> BinaryExpr:
        return BinaryExpr(_wrap(other), _wrap(self), _op_rshift, ">>")

    def __invert__(self) -> UnaryExpr:
        return UnaryExpr(_wrap(self), _op_invert, "~")

    # =========================================================================
    # Comparison Operators -> Condition
    # =========================================================================
    #
    # A block element addressed at scan time (``DS[idx]``, ``DS[idx + 1]``) is not an
    # Expression. ``_wrap`` would freeze it into a LiteralExpr that compares the ref
    # object itself. These methods return NotImplemented instead. Python then asks the
    # ref for the reflected comparison (``expr < DS[i]`` becomes ``DS[i] > expr``), and
    # that builds an IndirectCompare condition.

    def __eq__(self, other: object) -> ExprCompare:  # ty: ignore[invalid-method-override]
        if _is_indexed_element(other):
            return NotImplemented
        cond = ExprCompare(_wrap(self), _wrap(other), operator.eq, "==")
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond

    def __ne__(self, other: object) -> ExprCompare:  # ty: ignore[invalid-method-override]
        if _is_indexed_element(other):
            return NotImplemented
        cond = ExprCompare(_wrap(self), _wrap(other), operator.ne, "!=")
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond

    def __lt__(self, other: Expression | Numeric) -> ExprCompare:
        if _is_indexed_element(other):
            return NotImplemented
        cond = ExprCompare(_wrap(self), _wrap(other), operator.lt, "<")
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond

    def __le__(self, other: Expression | Numeric) -> ExprCompare:
        if _is_indexed_element(other):
            return NotImplemented
        cond = ExprCompare(_wrap(self), _wrap(other), operator.le, "<=")
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond

    def __gt__(self, other: Expression | Numeric) -> ExprCompare:
        if _is_indexed_element(other):
            return NotImplemented
        cond = ExprCompare(_wrap(self), _wrap(other), operator.gt, ">")
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond

    def __ge__(self, other: Expression | Numeric) -> ExprCompare:
        if _is_indexed_element(other):
            return NotImplemented
        cond = ExprCompare(_wrap(self), _wrap(other), operator.ge, ">=")
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond


# =============================================================================
# Helper to wrap literals
# =============================================================================


def _is_indexed_element(value: Any) -> bool:
    """Return True if *value* is a block element addressed at scan time."""
    from pyrung.core.memory_block import IndirectExprRef, IndirectRef

    return isinstance(value, (IndirectRef, IndirectExprRef))


def _refuse_pointer(value: Any) -> None:
    """Raise ``TypeError`` if *value* is a pointer, which an expression cannot compute with.

    A ``LiteralExpr`` would hold the pointer as a constant and never read its element.
    :func:`~pyrung.core.condition.refuse_text_operand` refuses a pointer into Char tags,
    because that pointer needs other advice.
    """
    from pyrung.core.tag import TagType

    if _is_indexed_element(value) and value.block.type is not TagType.CHAR:
        from pyrung.core.instruction.operands import describe

        raise TypeError(
            f"An expression got {describe(value)} as an operand. pyrung cannot compute with "
            "a pointer. copy() the pointer's element into a tag first, and use that tag in "
            "the expression."
        )


def _wrap(value: Any) -> Expression:
    """Wrap a value as an Expression if it isn't already."""
    from pyrung.core.tag import Tag

    if isinstance(value, Expression):
        return value
    if isinstance(value, Tag):
        return TagExpr(value)
    return LiteralExpr(value)


def _side(expr: Any) -> Any:
    """Return the tag or constant that *expr* wraps, or *expr* itself."""
    if type(expr) is TagExpr:
        return expr.tag
    if type(expr) is LiteralExpr:
        return expr.value
    return expr


def _refuse_text(node: Expression, *operands: Any) -> None:
    """Refuse *node* when the program is built if one of its operands is text."""
    for operand in operands:
        refuse_text_operand(node, _side(operand))


# =============================================================================
# Tag Expression (wraps a Tag for expression operations)
# =============================================================================


class TagExpr(Expression):
    """Expression that reads a Tag's value."""

    def __init__(self, tag: Any):
        from pyrung.core.tag import Tag

        if not isinstance(tag, Tag):
            raise TypeError(f"Expected Tag, got {type(tag)}")
        self.tag = tag

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        return ctx.get_tag(self.tag.name, self.tag.default)

    def __repr__(self) -> str:
        return f"TagExpr({self.tag.name})"


# =============================================================================
# Literal Expression
# =============================================================================


class LiteralExpr(Expression):
    """A constant that ``math()`` keeps in its formula, so the operation on it runs at scan time.

    Python computes an operation between two numbers when it loads the source, before
    pyrung sees the operation. ``math(5 / 0, DS1)`` raises ``ZeroDivisionError`` then.
    ``math(LiteralExpr(5) / 0, DS1)`` stores 0 and sets the division-error flag, as a
    CLICK does.
    """

    def __init__(self, value: Numeric):
        _refuse_pointer(value)
        self.value = value

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        return self.value

    def __repr__(self) -> str:
        return f"LiteralExpr({self.value})"


# =============================================================================
# Binary Expression (replaces Add/Sub/Mul/Div/FloorDiv/Mod/Pow/And/Or/Xor/LShift/RShift)
# =============================================================================


class BinaryExpr(Expression):
    """Binary operation: left <op> right."""

    def __init__(self, left: Expression, right: Expression, op: Any, symbol: str):
        self.left = left
        self.right = right
        self.op = op
        self.symbol = symbol
        _refuse_text(self, left, right)

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        left = self.left.evaluate(ctx)
        right = self.right.evaluate(ctx)
        try:
            return self.op(left, right)
        except (ArithmeticError, ValueError) as error:
            return _permissive(error)

    def __repr__(self) -> str:
        return f"({self.left} {self.symbol} {self.right})"


def _calc_step(result: Numeric) -> Numeric:
    """Return *result* as a Math step holds it, with an integer past 2 ** 53 as a double.

    A CLICK Math computes in doubles (hardware, 2026-11-05: ``a * a - (a * a - 1)``
    with ``a`` = 2147483647 is 0). Outside a Math an integer step stays exact.
    """
    if (
        type(result) is int
        and not -DOUBLE_EXACT_LIMIT <= result <= DOUBLE_EXACT_LIMIT
        and CALC_FAULTS.get() is not None
    ):
        return to_double(result)
    return result


_NEG_DOUBLE_EXACT_LIMIT = -DOUBLE_EXACT_LIMIT


class CalcBinaryExpr(BinaryExpr):
    """A :class:`BinaryExpr` of a Math formula, whose steps are doubles.

    See :func:`_calc_step`. ``calc_form`` builds these. An expression anywhere else does
    not pay for the check, and its integer steps stay exact.
    """

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        left = self.left.evaluate(ctx)
        right = self.right.evaluate(ctx)
        try:
            result = self.op(left, right)
        except (ArithmeticError, ValueError) as error:
            return _permissive(error)
        if type(result) is int and (
            result > DOUBLE_EXACT_LIMIT or result < _NEG_DOUBLE_EXACT_LIMIT
        ):
            return _calc_step(result)
        return result


# =============================================================================
# Unary Expression (replaces Neg/Pos/Abs/Invert)
# =============================================================================


class UnaryExpr(Expression):
    """Unary operation: <op>(operand)."""

    def __init__(self, operand: Expression, op: Any, symbol: str):
        self.operand = operand
        self.op = op
        self.symbol = symbol
        _refuse_text(self, operand)

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        operand = self.operand.evaluate(ctx)
        try:
            return self.op(operand)
        except (ArithmeticError, ValueError) as error:
            return _permissive(error)

    def __repr__(self) -> str:
        if self.symbol == "abs":
            return f"abs({self.operand})"
        return f"({self.symbol}{self.operand})"


class CalcUnaryExpr(UnaryExpr):
    """A :class:`UnaryExpr` of a Math formula, whose steps are doubles.

    It behaves as :class:`CalcBinaryExpr` does.
    """

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        operand = self.operand.evaluate(ctx)
        try:
            result = self.op(operand)
        except (ArithmeticError, ValueError) as error:
            return _permissive(error)
        if type(result) is int and (
            result > DOUBLE_EXACT_LIMIT or result < _NEG_DOUBLE_EXACT_LIMIT
        ):
            return _calc_step(result)
        return result


class DoubleBinaryExpr(CalcBinaryExpr):
    """A step of a decimal Math that converts both operands to doubles.

    A CLICK computes this Math in doubles, so a DS of 0 is the double +0.0. A product or
    a MOD can then give -0.0. ``DS1 * DS2`` with 0 and -5 stores -0.0 into a DF
    (hardware, 2026-11-26). Into a Real, ``calc_form`` builds this class for ``+``,
    ``-``, ``*``, ``/``, MOD and ``**``. These are the operators of CLICK's decimal Math.
    Into any other type it builds this class for ``**`` only. A DS or a DD then stores
    the low bits of the double: ``3 ^ 35`` into a DD stores -651126888 (hardware,
    2026-11-27).

    A power of two ints is computed exactly and then rounded to the nearest double.  The
    C library's ``pow()`` does not always return the nearest double.  On Windows,
    ``10.0 ** 23.0`` returns the double just above it.  A DD would then store -150994944
    for ``10 ^ 23``, in place of -167772160.  The generated code computes the same exact
    power.
    """

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        left = self.left.evaluate(ctx)
        right = self.right.evaluate(ctx)
        try:
            if self.op is _op_pow_calc and type(left) is int and type(right) is int:
                result = self.op(left, right)
                return to_double(result) if type(result) is int else result
            return self.op(float(left), float(right))
        except (ArithmeticError, ValueError) as error:
            return _permissive(error)


class DoubleUnaryExpr(CalcUnaryExpr):
    """A minus sign, plus sign or ABS of a decimal Math into a Real.

    It converts its operand to a double. So ``- DS1`` with DS1 = 0 stores -0.0 into a DF
    (hardware, 2026-11-26).
    """

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        operand = self.operand.evaluate(ctx)
        try:
            return self.op(float(operand))
        except (ArithmeticError, ValueError) as error:
            return _permissive(error)


# =============================================================================
# Expression Comparison Condition (replaces ExprCompareEq/Ne/Lt/Le/Gt/Ge)
# =============================================================================


from pyrung.core.condition import Condition, refuse_char_text, refuse_text_operand


class ExprCompare(Condition):
    """Comparison condition for expressions: left <op> right."""

    def __init__(self, left: Expression, right: Expression, op: Any, symbol: str):
        # refuse_char_text looks for text on its right.  A compare that starts with a
        # LiteralExpr of text, such as LiteralExpr("x") < DS1 + 0, puts the text on the left,
        # so swap the sides.
        left_side, right_side = _side(left), _side(right)
        if isinstance(left_side, str):
            left_side, right_side = right_side, left_side
        refuse_char_text(left_side, right_side, orders=symbol in ("<", "<=", ">", ">="))
        self.left = left
        self.right = right
        self.op = op
        self.symbol = symbol

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        return self.op(self.left.evaluate(ctx), self.right.evaluate(ctx))


# =============================================================================
# Math Functions
# =============================================================================


class MathDomainError(ValueError):
    """Raised when a math function or a MOD gets an operand outside its domain.

    Examples are ``sqrt`` of a negative, ``log``/``log10`` of 0 or a negative,
    ``asin``/``acos`` outside -1..1, and a MOD by 0. ``math()`` turns it into CLICK's
    math-operation error (SC46). The operation is 0 and the formula carries on
    (``SQRT(-4.0) + 5`` is 5). The flag stays on until the next Math clears it, and
    the PLC stays in RUN.
    """


#: The math functions with a restricted domain. These can raise MathDomainError.
DOMAIN_LIMITED_MATH_FUNCS = frozenset({"sqrt", "log", "log10", "asin", "acos"})


def math_func_value(func: Any, name: str, value: Numeric) -> Numeric:
    """Return ``func(value)``, with the IEEE 754 result for a +/-Inf or NaN operand.

    A ``ValueError`` from one of :data:`DOMAIN_LIMITED_MATH_FUNCS` is a domain error
    (``sqrt(-1)``, ``asin(Inf)``), and this function raises :class:`MathDomainError`.
    Any other function raises only for a non-finite operand (``sin(Inf)``). Its IEEE
    result is NaN, and this function returns that.
    """
    try:
        return func(value)
    except ValueError:
        if name not in DOMAIN_LIMITED_MATH_FUNCS:
            return math.nan
        raise MathDomainError(f"{name}({value!r}): math domain error") from None


class MathFuncExpr(Expression):
    """Base class for single-argument math function expressions."""

    def __init__(self, operand: Expression, func: Any, name: str):
        self.operand = operand
        self.func = func
        self.name = name
        _refuse_text(self, operand)

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        operand = self.operand.evaluate(ctx)
        try:
            return math_func_value(self.func, self.name, operand)
        except (ArithmeticError, ValueError) as error:
            return _permissive(error)

    def __repr__(self) -> str:
        return f"{self.name}({self.operand})"


def sqrt(x: Expression | Numeric | Tag) -> MathFuncExpr:
    """Square root function."""
    return MathFuncExpr(_wrap(x), math.sqrt, "sqrt")


def sin(x: Expression | Numeric | Tag) -> MathFuncExpr:
    """Sine function (radians)."""
    return MathFuncExpr(_wrap(x), math.sin, "sin")


def cos(x: Expression | Numeric | Tag) -> MathFuncExpr:
    """Cosine function (radians)."""
    return MathFuncExpr(_wrap(x), math.cos, "cos")


def tan(x: Expression | Numeric | Tag) -> MathFuncExpr:
    """Tangent function (radians)."""
    return MathFuncExpr(_wrap(x), math.tan, "tan")


def asin(x: Expression | Numeric | Tag) -> MathFuncExpr:
    """Arc sine function (returns radians)."""
    return MathFuncExpr(_wrap(x), math.asin, "asin")


def acos(x: Expression | Numeric | Tag) -> MathFuncExpr:
    """Arc cosine function (returns radians)."""
    return MathFuncExpr(_wrap(x), math.acos, "acos")


def atan(x: Expression | Numeric | Tag) -> MathFuncExpr:
    """Arc tangent function (returns radians)."""
    return MathFuncExpr(_wrap(x), math.atan, "atan")


def radians(x: Expression | Numeric | Tag) -> MathFuncExpr:
    """Convert degrees to radians."""
    return MathFuncExpr(_wrap(x), math.radians, "radians")


def degrees(x: Expression | Numeric | Tag) -> MathFuncExpr:
    """Convert radians to degrees."""
    return MathFuncExpr(_wrap(x), math.degrees, "degrees")


def log10(x: Expression | Numeric | Tag) -> MathFuncExpr:
    """Base-10 logarithm."""
    return MathFuncExpr(_wrap(x), math.log10, "log10")


def log(x: Expression | Numeric | Tag) -> MathFuncExpr:
    """Natural logarithm."""
    return MathFuncExpr(_wrap(x), math.log, "log")


# PI constant as an expression
PI = LiteralExpr(math.pi)


# =============================================================================
# Shift/Rotate Functions (Click-specific)
# =============================================================================


class ShiftFuncExpr(Expression):
    """Base class for shift/rotate function expressions."""

    def __init__(self, value: Expression, count: Expression, func: Any, name: str):
        self.value = value
        self.count = count
        self.func = func
        self.name = name
        _refuse_text(self, value, count)

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        value = self.value.evaluate(ctx)
        count = self.count.evaluate(ctx)
        try:
            result = self.func(bit_operand(value), bit_operand(count))
        except (ArithmeticError, ValueError) as error:
            return _permissive(error)
        if type(result) is int and (
            result > DOUBLE_EXACT_LIMIT or result < _NEG_DOUBLE_EXACT_LIMIT
        ):
            return _calc_step(result)
        return result

    def __repr__(self) -> str:
        return f"{self.name}({self.value}, {self.count})"


def lsh(x: Expression | int | Tag, n: Expression | int | Tag) -> ShiftFuncExpr:
    """Left shift function: lsh(value, count)."""
    return ShiftFuncExpr(_wrap(x), _wrap(n), lambda v, c: v << shift_count(c), "lsh")


def rsh(x: Expression | int | Tag, n: Expression | int | Tag) -> ShiftFuncExpr:
    """Right shift function: rsh(value, count)."""
    return ShiftFuncExpr(_wrap(x), _wrap(n), lambda v, c: v >> shift_count(c), "rsh")


def _rotate_left_16(value: int, count: int) -> int:
    """Rotate left on 16-bit value."""
    count = count % 16
    value = value & 0xFFFF
    return ((value << count) | (value >> (16 - count))) & 0xFFFF


def _rotate_right_16(value: int, count: int) -> int:
    """Rotate right on 16-bit value."""
    count = count % 16
    value = value & 0xFFFF
    return ((value >> count) | (value << (16 - count))) & 0xFFFF


def lro(x: Expression | int | Tag, n: Expression | int | Tag) -> ShiftFuncExpr:
    """Rotate left function (16-bit): lro(value, count)."""
    return ShiftFuncExpr(_wrap(x), _wrap(n), _rotate_left_16, "lro")


def rro(x: Expression | int | Tag, n: Expression | int | Tag) -> ShiftFuncExpr:
    """Rotate right function (16-bit): rro(value, count)."""
    return ShiftFuncExpr(_wrap(x), _wrap(n), _rotate_right_16, "rro")


# =============================================================================
# Random Draw (CLICK RAND)
# =============================================================================

#: Name prefix of the hidden tag each ``randint`` site reads its draw from.
RANDINT_TAG_PREFIX = "_rand."

#: Stream seed for every draw. It is fixed, so two runs of one program agree.
RANDINT_SEED = 0x5EED

_MASK64 = (1 << 64) - 1
_randint_site_counter = itertools.count(1)
_randint_sites: weakref.WeakValueDictionary[str, RandIntExpr] = weakref.WeakValueDictionary()


def _splitmix64(x: int) -> int:
    x = (x + 0x9E3779B97F4A7C15) & _MASK64
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & _MASK64
    return x ^ (x >> 31)


def randint_draw(site: int, scan_id: int, lo: int, hi: int) -> int:
    """Return the draw of *site* on scan *scan_id*.

    This is a pure function, so replay, seek and fork reproduce the draw. If ``lo > hi``,
    it draws from ``hi..lo``.
    """
    if lo > hi:
        lo, hi = hi, lo
    z = _splitmix64(_splitmix64(RANDINT_SEED ^ site) ^ (scan_id & _MASK64))
    return lo + z % (hi - lo + 1)


def _finite(value: Numeric) -> bool:
    return not isinstance(value, float) or math.isfinite(value)


def _integer_operand(operand: Expression) -> bool:
    """Return True if a ``randint`` bound is an integer literal or an integer tag."""
    from pyrung.core.tag import TagType

    if isinstance(operand, LiteralExpr):
        return not isinstance(operand.value, float)
    if isinstance(operand, TagExpr):
        return operand.tag.type != TagType.REAL
    return False


def _real_tag_operand(operand: Expression) -> bool:
    """Return True if a ``randint`` bound is a bare ``Real`` tag."""
    from pyrung.core.tag import TagType

    return isinstance(operand, TagExpr) and operand.tag.type == TagType.REAL


def _randint_tag_name(site: int, cut: str = "cut") -> str:
    """Return the name of the draw tag of *site*.

    A negative *site* is a cut draw of ``~site``, and *cut* is the kind of cut.
    """
    return f"{RANDINT_TAG_PREFIX}{site}" if site >= 0 else f"{RANDINT_TAG_PREFIX}{~site}.{cut}"


def _operand_span(operand: Expression) -> tuple[int, int] | None:
    """Return the lowest and highest integer that a ``randint`` bound can take.

    Return ``None`` if the bound does not declare them.
    """
    if isinstance(operand, LiteralExpr):
        return int(operand.value), int(operand.value)
    if isinstance(operand, TagExpr):
        tag = operand.tag
        if tag.choices:
            keys = [int(k) for k in tag.choices]
            return min(keys), max(keys)
        if tag.min is not None and tag.max is not None:
            return math.ceil(tag.min), math.floor(tag.max)
    return None


class RandIntExpr(Expression):
    """``randint(lo, hi)``: an integer drawn each scan, ``lo..hi`` inclusive.

    The draw is an input, not a computation. Each site owns a hidden external tag
    (``_rand.<n>``). The scan's input drain writes that tag after patches. A ``patch()``
    of the tag overrides the draw for one scan, and a ``force()`` pins it. Logic reads
    the tag. The static facts see an external input over ``lo..hi`` (inclusive), or over
    the hull of a bound tag's declared ``min``/``max``/``choices``. Bounds that are tags
    are read at the start of the scan.

    Some forms never reach the draw, as a CLICK reads them. A ``patch()`` or ``force()``
    of their tag changes nothing.

    - A bare ``Real`` tag as a bound reads 0 with no flag.
    - Equal bounds, whether constants or tags holding one value, are a math error. The
      site reads 0, with SC46 in a Math.
    - Any other bound is read as an integer. If it evaluates to Inf or NaN, the site
      reads 0, with SC43 in a Math.

    A math error of the site zeroes only the site: ``randint(7, 7) + 5`` is 5
    (hardware, 2026-11-05).

    This class is a sibling of the other expression classes and never a subclass. No
    ``LiteralExpr`` or ``MathFuncExpr`` arm may treat a draw as a pure function of its
    operands.
    """

    def __init__(
        self, lo: Expression, hi: Expression, *, site: int | None = None, cut: str = "cut"
    ) -> None:
        from pyrung.core.tag import Tag, TagType

        self.lo = lo
        self.hi = hi
        _refuse_text(self, lo, hi)
        self.site = next(_randint_site_counter) if site is None else site
        # The draw's range is the bounds themselves when they are literal. Otherwise it is
        # the hull of what each bound tag declares. A draw never leaves
        # min(lo, hi)..max(lo, hi).
        lo_span = _operand_span(lo)
        hi_span = _operand_span(hi)
        bounds: dict[str, Any] = {}
        if lo_span is not None and hi_span is not None:
            low = min(lo_span[0], hi_span[0])
            high = max(lo_span[1], hi_span[1])
            bounds["default"] = low
            if low < high:
                bounds["min"], bounds["max"] = low, high
        self.tag = Tag(
            _randint_tag_name(self.site, cut),
            TagType.DINT,
            external=True,
            comment="randint draw",
            **bounds,
        )
        _randint_sites[self.tag.name] = self
        #: A bare ``Real`` tag as a bound: the site reads 0, whatever it holds.
        self.real_bounds = _real_tag_operand(lo) or _real_tag_operand(hi)
        #: Equal integer constants: the site is a math error.
        self.equal_bounds = (
            not self.real_bounds
            and isinstance(lo, LiteralExpr)
            and isinstance(hi, LiteralExpr)
            and _integer_operand(lo)
            and _integer_operand(hi)
            and lo.value == hi.value
        )
        #: Whether a bound can evaluate to Inf or NaN (see :meth:`evaluate`).
        self.checks_bounds = not (_integer_operand(lo) and _integer_operand(hi))
        #: Whether the bounds are read as the site is reached, to detect equal bounds
        #: (or Inf or NaN). This is true for every form except two integer constants.
        self.reads_bounds = not (
            self.real_bounds
            or (
                isinstance(lo, LiteralExpr)
                and isinstance(hi, LiteralExpr)
                and _integer_operand(lo)
                and _integer_operand(hi)
            )
        )

    def with_cut_bounds(
        self, lo: Expression, hi: Expression, *, unsigned: bool = False
    ) -> RandIntExpr:
        """Return the draw that a Math reads when it cuts the bounds to *lo* and *hi*.

        The cut draw is a second site with its own tag (``expr.cut_tag``). Each cut has
        one draw, as each pasted RAND in CLICK draws its own. This expression is not
        changed, so a Math that keeps the constants still draws over them, and the export
        writes them. Every Math that cuts finds the cut site by name and reads the same
        one. A decimal Math cuts only a bound past a Dint's range, to 32 bits. A hex Math
        (*unsigned*) cuts to 16 bits. It draws from its own site (``_rand.<n>.ucut``)
        when its cut differs from the decimal one.
        """
        site = ~self.site
        cut = "ucut" if unsigned else "cut"
        found = _randint_sites.get(_randint_tag_name(site, cut))
        return RandIntExpr(lo, hi, site=site, cut=cut) if found is None else found

    @property
    def cut_tag(self) -> Any:
        """Return the tag of the draw that a decimal Math reads.

        This is ``tag`` if no constant is cut.
        """
        from pyrung.core.instruction.calc import cut_int_constants

        return cut_int_constants(self).tag

    @property
    def ucut_tag(self) -> Any:
        """Return the tag of the draw that a hex Math reads.

        This is ``cut_tag`` where the unsigned cut is the signed one. It is ``tag`` if no
        constant is cut.
        """
        from pyrung.core.instruction.calc import calc_form

        return calc_form(self, "hex").tag

    def draw(self, ctx: ScanContext, numbers: Mapping[int, int]) -> int:
        """Return this scan's draw, from the bounds as the scan starts.

        *numbers* is the program's :func:`randint_numbers`. The site's number in
        *numbers* seeds the draw, so a program draws the same values whatever
        ``randint()`` calls came before it.

        A site that reads no draw, or a bound that is Inf or NaN, draws the tag's
        default. :meth:`evaluate` decides what the site reads instead.
        """
        if self.real_bounds:
            return self.tag.default
        lo = self.lo.evaluate(ctx)
        hi = self.hi.evaluate(ctx)
        if not (_finite(lo) and _finite(hi)):
            return self.tag.default
        number = numbers[_base_site(self.site)]
        seed = number if self.site >= 0 else ~number
        return randint_draw(seed, ctx.scan_id, int(lo), int(hi))

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        if self.real_bounds:
            return 0
        if self.equal_bounds:
            return self._site_error(MATH_OPERATION_FAULT)
        if self.reads_bounds:
            lo = self.lo.evaluate(ctx)
            hi = self.hi.evaluate(ctx)
            if not (_finite(lo) and _finite(hi)):
                # A bound holding Inf or NaN has no integer range, so a Math sets SC43.
                # That is pyrung's choice. CLICK's editor accepts no such bound.
                return self._site_error(OUT_OF_RANGE_FAULT)
            if int(lo) == int(hi):
                return self._site_error(MATH_OPERATION_FAULT)
        return ctx.get_tag(self.tag.name, self.tag.default)

    @staticmethod
    def _site_error(flag: str) -> int:
        """Return 0 for a math error of the site.

        In a Math this records *flag* (:data:`CALC_FAULTS`), as for any math error.
        Only the site is zeroed, and the rest of the formula runs. Outside a Math it
        sets no flag, as for any math error there.
        """
        faults = CALC_FAULTS.get()
        if faults is not None:
            faults.append(flag)
        return 0

    def __repr__(self) -> str:
        return f"randint({format_expr(self.lo)}, {format_expr(self.hi)})"


def randint(lo: Expression | int | Tag, hi: Expression | int | Tag) -> RandIntExpr:
    """Return a random integer from ``lo`` to ``hi`` inclusive, drawn once per scan.

    This is CLICK's ``RAND``. Use it inside ``math()``. Draws are deterministic per scan,
    so replay, seek and fork see the same values. In a test, call ``patch()`` or
    ``force()`` on the site's tag (``expr.tag``) to choose a draw.

    A bare ``Real`` tag as a bound reads 0 with no flag. Equal bounds, whether constants
    or tag values, are a math error. The ``randint`` reads 0, the rest of the formula
    runs, and a Math sets SC46.

    A decimal Math draws over the whole bounds and stores the draw as it stores any
    result. Into an ``Int``, a draw outside -32768..32767 wraps and sets SC43. A hex Math
    cuts each constant bound to 16 bits, and that draw is its own (``expr.ucut_tag``).
    """
    return RandIntExpr(_wrap(lo), _wrap(hi))


def is_randint_tag(name: str) -> bool:
    """Return True if *name* is the hidden draw tag of a ``randint`` site."""
    return name.startswith(RANDINT_TAG_PREFIX)


def any_randint_sites() -> bool:
    """Return True if any ``randint`` site is alive.

    A program that holds a site keeps it alive.
    """
    return len(_randint_sites) > 0


def randint_sites(tag_names: Iterable[str]) -> tuple[RandIntExpr, ...]:
    """Return the live ``randint`` sites among *tag_names*, in site order."""
    sites = [_randint_sites.get(name) for name in tag_names if is_randint_tag(name)]
    return tuple(sorted((s for s in sites if s is not None), key=lambda s: s.site))


def _base_site(site: int) -> int:
    """Return the site that a cut draw (``~site``) was cut from, or *site* itself."""
    return site if site >= 0 else ~site


def randint_numbers(
    tag_names: Iterable[str], numbered: Mapping[int, int] | None = None
) -> dict[int, int]:
    """Number each ``randint`` among *tag_names* as 1, 2, ... in the order given.

    The numbering starts after the sites that are already *numbered*. The keys are
    ``site`` numbers, and a cut draw takes the number of the site it was cut from. If
    you give the tags in the order that the rungs reach them, the numbers come from the
    program alone.
    """
    numbers = dict(numbered or {})
    for name in tag_names:
        site = _randint_sites.get(name) if is_randint_tag(name) else None
        if site is not None:
            numbers.setdefault(_base_site(site.site), len(numbers) + 1)
    return numbers


# =============================================================================
# Aggregate Functions
# =============================================================================


def _range_dsl(block_range: BlockRange) -> str:
    """Return the DSL spelling of a static block range, such as ``DS.select(1, 10)``."""
    text = f"{block_range.block.name}.select({block_range.start}, {block_range.end})"
    if block_range.reverse_order:
        text += ".reverse()"
    return text


def sum_values(values: Iterable[Any]) -> Numeric:
    """Add *values* plainly from left to right, as the compiled backends do (``a + b + c``).

    The builtin ``sum()`` adds floats with compensation on Python 3.12 and later. A Real
    range sum would then differ in the last bit between interpreter versions, and from
    the generated code. An empty range returns 0.
    """
    iterator = iter(values)
    try:
        total = next(iterator)
    except StopIteration:
        return 0
    return functools.reduce(operator.add, iterator, total)


class SumExpr(Expression):
    """Sum of all tag values in a block range (added plain left to right)."""

    def __init__(self, block_range: BlockRange) -> None:
        self.block_range = block_range
        _refuse_text(self, block_range)

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        return sum_values(ctx.get_tag(tag.name, tag.default) for tag in self.block_range)

    def __repr__(self) -> str:
        return f"{_range_dsl(self.block_range)}.sum()"


#: The range aggregates other than sum, spelled as pyrung spells them. CLICK calls them
#: MAX, MIN, MDN and AVG.
RANGE_AGGREGATE_KINDS: tuple[str, ...] = ("max", "min", "median", "mean")


def aggregate_values(kind: str, values: list[Any] | tuple[Any, ...]) -> Numeric:
    """Compute one range aggregate over member values that are already read.

    :class:`RangeAggregateExpr` and crossing forward evaluation share this function, so
    every consumer computes the same number. The compiled backend emits the same
    operations inline (``_primitives.py``), in the same member order:

    - ``max`` / ``min``: Python ``max`` / ``min``.
    - ``mean``: left-to-right ``+`` then ``/ n``. The quotient is exact, and Math's
      destination conversion decides truncation.
    - ``median``: the middle of the sorted values. For an even count it is the mean of
      the two middle values, truncated toward zero when the range is integer, as on a
      CLICK.

    An empty range returns 0.
    """
    if not values:
        return 0
    if kind == "max":
        return max(values)
    if kind == "min":
        return min(values)
    if kind == "mean":
        total = values[0]
        for value in values[1:]:
            total = total + value
        return total / len(values)
    if kind == "median":
        ordered = sorted(values)
        mid = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[mid]
        pair = ordered[mid - 1] + ordered[mid]
        if type(pair) is int:
            # CLICK: MDN of an integer range is an integer. It is the mean of the
            # middle two values, truncated toward zero.
            return pair // 2 if pair >= 0 else -(-pair // 2)
        return pair / 2
    raise ValueError(f"Unknown range aggregate kind: {kind!r}")


class RangeAggregateExpr(Expression):
    """The ``max``, ``min``, ``median`` or ``mean`` of the tag values in a block range.

    This class is a sibling of :class:`SumExpr` and not a subclass. Every
    ``isinstance(x, SumExpr)`` arm computes or exports a sum, and must not see these.
    """

    def __init__(self, kind: str, block_range: BlockRange) -> None:
        if kind not in RANGE_AGGREGATE_KINDS:
            raise ValueError(
                f"Unknown range aggregate kind {kind!r}; expected one of "
                f"{', '.join(RANGE_AGGREGATE_KINDS)}"
            )
        self.kind = kind
        self.block_range = block_range
        _refuse_text(self, block_range)

    def evaluate(self, ctx: ScanContext | ConditionView) -> Numeric:
        values = [ctx.get_tag(tag.name, tag.default) for tag in self.block_range]
        return aggregate_values(self.kind, values)

    def __repr__(self) -> str:
        return f"{_range_dsl(self.block_range)}.{self.kind}()"


#: Tag type names whose value is always an integer (never Inf or NaN).
INTEGER_TAG_TYPE_NAMES = frozenset({"BOOL", "INT", "DINT", "WORD"})


def may_be_float(expr: Any) -> bool:
    """Return False only when *expr* is integer-valued, so it is never Inf or NaN.

    A float can be Inf or NaN (``Inf - Inf``). These can make one:

    - a REAL operand or a float constant;
    - a ``/`` or a ``**``;
    - a math function;
    - the ``mean`` of a block range, which divides with ``/`` even for an integer range.

    This function treats anything it does not recognise as a float. It reads the
    formula's operands, not how a Math computes them. So ``A + 1`` with an Int A is
    integer-valued even in a Math into a Real, which computes the sum in doubles.
    """
    from pyrung.core.tag import ImmediateRef

    if isinstance(expr, TagExpr):
        tag = expr.tag.tag if isinstance(expr.tag, ImmediateRef) else expr.tag
        return tag.type.name not in INTEGER_TAG_TYPE_NAMES
    if isinstance(expr, LiteralExpr):
        return isinstance(expr.value, float)
    if isinstance(expr, BinaryExpr):
        return expr.symbol in ("/", "**") or may_be_float(expr.left) or may_be_float(expr.right)
    if isinstance(expr, UnaryExpr):
        return expr.symbol != "~" and may_be_float(expr.operand)
    if isinstance(expr, (ShiftFuncExpr, RandIntExpr)):
        return False
    if isinstance(expr, RangeAggregateExpr) and expr.kind == "mean":
        return True
    if isinstance(expr, (SumExpr, RangeAggregateExpr)):
        block = getattr(expr.block_range, "block", None)
        return getattr(getattr(block, "type", None), "name", None) not in INTEGER_TAG_TYPE_NAMES
    return True


#: The tag type names that an index may be built from. A pointer holds an address.
INDEX_TAG_TYPE_NAMES = frozenset({"INT", "DINT"})


def is_integer_index(expr: Any) -> bool:
    """Return True if *expr* may index a block.

    The expression must be built only from Int and Dint tags, integer constants and
    integer operations. ``/``, ``**`` and the math functions can make a float. A ``Real``,
    ``Word``, ``Bool`` or ``Char`` operand is not an address. The ``mean`` and ``median``
    of a block range can be fractional. This function treats anything it does not
    recognise as not an index.
    """
    from pyrung.core.tag import ImmediateRef

    if isinstance(expr, TagExpr):
        tag = expr.tag.tag if isinstance(expr.tag, ImmediateRef) else expr.tag
        return getattr(getattr(tag, "type", None), "name", None) in INDEX_TAG_TYPE_NAMES
    if isinstance(expr, LiteralExpr):
        return isinstance(expr.value, int)
    if isinstance(expr, BinaryExpr):
        return (
            expr.symbol not in ("/", "**")
            and is_integer_index(expr.left)
            and is_integer_index(expr.right)
        )
    if isinstance(expr, UnaryExpr):
        return is_integer_index(expr.operand)
    if isinstance(expr, ShiftFuncExpr):
        return is_integer_index(expr.value) and is_integer_index(expr.count)
    if isinstance(expr, RandIntExpr):
        return is_integer_index(expr.lo) and is_integer_index(expr.hi)
    if isinstance(expr, SumExpr) or (
        isinstance(expr, RangeAggregateExpr) and expr.kind in ("max", "min")
    ):
        block = getattr(expr.block_range, "block", None)
        return getattr(getattr(block, "type", None), "name", None) in INDEX_TAG_TYPE_NAMES
    return False


# =============================================================================
# Expression Formatting (DSL-friendly text)
# =============================================================================


def format_expr(expr: Expression) -> str:
    """Convert an Expression tree to DSL-friendly text.

    Examples:
        TagExpr(Tag("DS1")) → "DS1"
        LiteralExpr(42) → "42"
        BinaryExpr(+) → "A + B"
        MathFuncExpr sqrt(X) → "sqrt(X)"
        ShiftFuncExpr lsh(A, 3) → "lsh(A, 3)"
    """
    # Leaf nodes
    if isinstance(expr, TagExpr):
        return expr.tag.name
    if isinstance(expr, LiteralExpr):
        return repr(expr.value)
    # Range aggregates — DSL method form, e.g. DS.select(1, 5).sum()
    if isinstance(expr, SumExpr):
        return f"{_range_dsl(expr.block_range)}.sum()"
    if isinstance(expr, RangeAggregateExpr):
        return f"{_range_dsl(expr.block_range)}.{expr.kind}()"
    if isinstance(expr, RandIntExpr):
        return f"randint({format_expr(expr.lo)}, {format_expr(expr.hi)})"
    # ShiftFuncExpr — two-argument shift/rotate functions (before MathFuncExpr)
    if isinstance(expr, ShiftFuncExpr):
        return f"{expr.name}({format_expr(expr.value)}, {format_expr(expr.count)})"
    # MathFuncExpr — single-argument math functions
    if isinstance(expr, MathFuncExpr):
        return f"{expr.name}({format_expr(expr.operand)})"
    # Unary operations
    if isinstance(expr, UnaryExpr):
        inner = format_expr(expr.operand)
        if expr.symbol == "abs":
            return f"abs({inner})"
        if isinstance(expr.operand, BinaryExpr):
            return f"{expr.symbol}({inner})"
        return f"{expr.symbol}{inner}"
    # Binary operations
    if isinstance(expr, BinaryExpr):
        left_str = format_expr(expr.left)
        right_str = format_expr(expr.right)
        if isinstance(expr.left, BinaryExpr) or (
            expr.symbol == "**" and left_str.startswith(("-", "+", "~"))
        ):
            # Python applies ** before a sign on its left, so -A ** 2 reads as -(A ** 2).
            left_str = f"({left_str})"
        if isinstance(expr.right, BinaryExpr):
            right_str = f"({right_str})"
        return f"{left_str} {expr.symbol} {right_str}"
    # Unknown expression type — fallback
    return repr(expr)
