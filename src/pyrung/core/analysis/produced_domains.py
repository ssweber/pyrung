"""The finite values that the writes of a program can give each tag.

:func:`produced_value_domains` lists them for the tags whose every writer it
understands.  Validation compares them with the literals that a program tests for.
"""

from __future__ import annotations

import math
import operator
from typing import TYPE_CHECKING, Any, assert_never

from pyrung.core.analysis.reverse_edges import literal_value_from_value as _literal_value_from_value
from pyrung.core.analysis.reverse_edges import tag_name_from_value as _tag_name_from_value
from pyrung.core.analysis.reverse_edges import value_tag_name
from pyrung.core.instruction.operands import (
    ConstArg,
    ExprArg,
    PointerArg,
    PointerRangeArg,
    RangeArg,
    Span,
    TagArg,
    Value,
    operand_tag_names,
    parse_value,
)
from pyrung.core.memory_block import IndirectBlockRange, IndirectExprRef, IndirectRef
from pyrung.core.system_points import RUNTIME_VALUES
from pyrung.core.tag import TagType

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph
    from pyrung.core.program import Program
    from pyrung.core.tag import Tag


def written_names(instr: Any) -> list[str]:
    """Return the name of each tag that *instr* writes.

    The destinations are the ones ``write_sites`` reads from the instruction's
    declarations, with the receive payload and timer and counter status bits.
    A write through a pointer becomes the elements it can reach.  In a block of
    more than 1000 elements, it is none unless a plain pointer's ``choices=`` or a
    ``min=``/``max=`` span of 1000 or fewer bounds it.

    A receive payload counts as written here, but a peer can store any value in it.
    """
    from pyrung.core.analysis.write_sites import instruction_write_targets
    from pyrung.core.validation._common import _resolve_tag_names

    names: dict[str, None] = {}
    for target in instruction_write_targets(instr):
        static = _resolve_tag_names(target)
        names.update(dict.fromkeys(static or _expand_indirect_tag_names(target)))
    return list(names)


def _receive_dest_names(program: Program) -> set[str]:
    from pyrung.core.instruction.send_receive._core import ModbusReceiveInstruction
    from pyrung.core.validation._common import walk_instructions

    names: set[str] = set()
    for instr in walk_instructions(program):
        if not isinstance(instr, ModbusReceiveInstruction):
            continue
        match instr.dest:
            case TagArg(tag=tag):
                names.add(tag.name)
            case RangeArg(span=span):
                names.update(tag.name for tag in span.tags())
            case _:
                assert_never(instr.dest)
    return names


_NO_LITERAL_WRITE = object()


def _normalize_literal_write_value(source: Value, target: Tag) -> Any | object:
    """Return the concrete value stored by a literal copy/fill write."""
    from pyrung.core.instruction.conversions import copy_source_kind

    match source:
        case TagArg(tag=tag) if tag.readonly:
            value = tag.default
        case ConstArg(value=value):
            pass
        case TagArg() | PointerArg() | ExprArg():
            return _NO_LITERAL_WRITE
        case _:
            assert_never(source)
    return _stored_literal(value, copy_source_kind(source), target)


def _stored_literal(value: Any, source: Any, target: Tag) -> Any | object:
    """Return the value that a Copy of the constant *value* stores in *target*.

    *source* is :func:`~pyrung.core.instruction.conversions.copy_source_kind` of the
    copy's source.  Return ``_NO_LITERAL_WRITE`` when the copy stores no single constant.
    """
    from pyrung.core.instruction.conversions import _store_copy_value_to_tag_type

    if not isinstance(value, (bool, int, float, str)):
        return _NO_LITERAL_WRITE
    # A Copy of "ABC" into a CHAR writes one character into each of the next three.
    if target.type is TagType.CHAR and isinstance(value, str) and len(value) > 1:
        return _NO_LITERAL_WRITE
    return _store_copy_value_to_tag_type(value, target, source)


def _literal_write_values(
    instr: Any,
    tags: dict[str, Tag],
) -> dict[str, Any] | None:
    """Return normalized literal values for copy/fill targets, if any."""
    from pyrung.core.instruction.data_transfer import CopyInstruction, FillInstruction

    if isinstance(instr, CopyInstruction):
        if instr.convert is not None:
            return None
        source = instr.source
    elif isinstance(instr, FillInstruction):
        real_writes = instr.real_writes()
        if real_writes is not None:
            # A real into TXTs writes one character of its text into each TXT.
            return {tag.name: char for tag, char in real_writes}
        if instr.convert is not None:
            return None
        source = instr.value
    else:
        return None

    values: dict[str, Any] = {}
    for target_name in written_names(instr):
        target = tags.get(target_name)
        if target is None:
            return None
        stored = _normalize_literal_write_value(source, target)
        if stored is _NO_LITERAL_WRITE:
            return None
        values[target_name] = stored
    return values


#: The most values an interval domain lists (a wider one has no domain).
_INTERVAL_DOMAIN_CAP = 1000


def _declared_domain(tag: Tag) -> tuple[Any, ...] | None:
    """Return a direct metadata domain when one is finite and explicit."""
    if tag.type == TagType.BOOL:
        return (False, True)
    if tag.choices is not None:
        return tuple(sorted(tag.choices.keys()))
    if tag.min is None or tag.max is None:
        return None
    if not isinstance(tag.min, int | float) or not isinstance(tag.max, int | float):
        return None
    if int(tag.min) != tag.min or int(tag.max) != tag.max:
        return None
    domain_size = tag.max - tag.min + 1
    if domain_size > 1000:
        return None
    return tuple(range(int(tag.min), int(tag.max) + 1))


def _domain_for_source_tag(
    tag_name: str,
    graph: ProgramGraph,
    known_domains: dict[str, tuple[Any, ...]],
) -> tuple[Any, ...] | None:
    """Resolve the best current finite domain for a source tag.

    A tag a write through a pointer may store into unlisted has no known writer values.
    """
    if graph.unlisted_writers_of(tag_name):
        return None
    if tag_name in known_domains:
        return known_domains[tag_name]

    tag = graph.tags.get(tag_name)
    if tag is None:
        return None
    if tag_name in RUNTIME_VALUES:
        # The runtime writes it, so its default is not its only value.
        return RUNTIME_VALUES[tag_name]
    # A tag that nothing writes stays at its default.
    if tag_name not in graph.writers_of and not graph.written_from_outside(tag_name):
        return (tag.default,)
    return _declared_domain(tag)


def _domain_from_indirect_source(
    indirect: IndirectRef,
    target: Tag,
    graph: ProgramGraph,
    known_domains: dict[str, tuple[Any, ...]],
) -> tuple[Any, ...] | None:
    """Infer a target domain from an indirect-ref copy/fill source.

    Resolves ``block[pointer]`` to its addressable elements using the
    pointer's known finite domain, then unions the element domains:

    - an in-range element with a known domain contributes that domain;
    - an in-range element that is never written contributes its slot
      default (its value is then constant);
    - an index past the block reads the type's zero;
    - an index below the block faults the copy, which leaves the target
      unwritten — it retains a prior value, so only the target's own
      default is genuinely new (retention is otherwise closed under the
      structural fixed point that unions every writer).

    Returns None when the index set cannot be bounded, or when an in-range
    element is written but has no inferred domain — the caller then leaves
    the source unresolved.  A write through a pointer that lists no targets
    counts as a writer with no domain (``ProgramGraph.unlisted_writers_of``).
    """
    block = indirect.block
    pointer = indirect.pointer

    ptr_name = getattr(pointer, "name", None)
    index_domain: tuple[Any, ...] | None = None
    if ptr_name is not None and ptr_name in known_domains:
        index_domain = known_domains[ptr_name]
    if not index_domain and pointer is not None:
        index_domain = _declared_domain(pointer)
    if not index_domain:
        return None

    values: set[Any] = set()
    for raw_addr in index_domain:
        if isinstance(raw_addr, bool) or not isinstance(raw_addr, int):
            return None
        if raw_addr > block.end:
            values.add(block._type_default())
            continue
        if raw_addr < block.start:
            values.add(target.default)
            continue
        element_name = block._effective_slot_name(raw_addr)
        if graph.unlisted_writers_at(block, raw_addr) or graph.unlisted_writers_of(element_name):
            return None
        if element_name in known_domains:
            values.update(known_domains[element_name])
        elif element_name in graph.writers_of:
            return None
        else:
            values.add(block._effective_slot_policy(raw_addr)[1])
        if len(values) > 1000:
            return None
    if not values:
        return None
    return tuple(sorted(values))


def _domain_from_copy_like_value(
    source: Value | Span,
    target: Tag,
    graph: ProgramGraph,
    known_domains: dict[str, tuple[Any, ...]],
    *,
    calc_mode: str | None = None,
) -> tuple[Any, ...] | None:
    """Infer a target domain from a copy/fill-style source operand.

    *calc_mode* is the mode of a ``math()`` that stores the operand, or ``None`` for a
    Copy or Fill.  A ``math()`` wraps where a Copy clamps.
    """
    from pyrung.core.instruction.conversions import copy_source_kind

    source_tag_name: str | None = None
    literal: Any = None
    pointer: IndirectRef | None = None
    match source:
        case TagArg(tag=tag):
            source_tag_name = tag.name
        case ExprArg(expr=expr):
            source_tag_name = _tag_name_from_value(expr)
            literal = _literal_value_from_value(expr)
        case ConstArg(value=value):
            literal = _literal_value_from_value(value)
        case PointerArg(ref=IndirectRef() as ref):
            pointer = ref
        case PointerArg() | RangeArg() | PointerRangeArg():
            pass
        case _:
            assert_never(source)

    if source_tag_name is not None:
        domain = _domain_for_source_tag(source_tag_name, graph, known_domains)
        if domain is None:
            return None
        return _stored_domain(domain, copy_source_kind(source), target, calc_mode)

    if literal is not None:
        if calc_mode is not None:
            return _stored_domain((literal,), None, target, calc_mode)
        stored = _stored_literal(literal, copy_source_kind(literal), target)
        if stored is _NO_LITERAL_WRITE:
            return None
        return (stored,)

    if pointer is None:
        return None
    domain = _domain_from_indirect_source(pointer, target, graph, known_domains)
    if domain is None:
        return None
    return _stored_domain(domain, copy_source_kind(source), target, calc_mode)


def _stored_domain(
    domain: tuple[Any, ...], source: Any, target: Tag, calc_mode: str | None = None
) -> tuple[Any, ...] | None:
    """Return the values that a Copy from a *source* with *domain* stores in *target*.

    A Copy converts as it stores, so a DD 40000 copied into a DS stores 32767.  *source*
    is :func:`~pyrung.core.instruction.conversions.copy_source_kind` of the source.  With
    a *calc_mode* the store is a ``math()`` result's, which wraps (40000 stores -25536).
    """
    from pyrung.core.instruction.conversions import calc_store_transform, copy_store_transform
    from pyrung.core.storage import store_value

    if any(not isinstance(value, (bool, int, float)) for value in domain):
        keep = calc_mode is None and target.type is TagType.CHAR
        return domain if keep and all(isinstance(v, str) for v in domain) else None
    if calc_mode is None:
        storage = copy_store_transform(target.type, source)
    else:
        storage = calc_store_transform(target.type, calc_mode)
    # dict.fromkeys removes duplicates and keeps the order.  Of equal values, such as 1 and
    # 1.0, it keeps the first.  It runs in linear time, which matters because a domain can
    # hold thousands of values.
    if storage is None:
        return tuple(dict.fromkeys(domain))
    low, high = storage.lower, storage.upper
    if storage.kind in ("clamp", "wrap", "word") and low is not None and high is not None:
        # Each of these kinds stores a whole number that is in its range unchanged.
        if all(type(v) is int and low <= v <= high for v in domain):
            return tuple(dict.fromkeys(domain))
    return tuple(dict.fromkeys(store_value(value, storage) for value in domain))


def _interval_bounds(
    node: Any,
    graph: ProgramGraph,
    known_domains: dict[str, tuple[Any, ...]],
) -> tuple[float, float] | None:
    """Resolve min/max interval for an expression node, or None if unbounded."""
    from pyrung.core.expression import BinaryExpr, CalcBinaryExpr, RangeAggregateExpr

    if isinstance(node, RangeAggregateExpr):
        # max/min/median/mean all lie in the hull of the member intervals.
        hull: tuple[float, float] | None = None
        for member in node.block_range.tags():
            bounds = _interval_bounds(member, graph, known_domains)
            if bounds is None:
                return None
            hull = bounds if hull is None else (min(hull[0], bounds[0]), max(hull[1], bounds[1]))
        return hull

    literal = _literal_value_from_value(node)
    if literal is not None and isinstance(literal, (int, float)):
        return (literal, literal)

    tag_name = _tag_name_from_value(node)
    if tag_name is not None:
        if tag_name in known_domains:
            vals = known_domains[tag_name]
            if vals:
                return (min(vals), max(vals))
            return None
        tag = graph.tags.get(tag_name)
        if tag is not None and tag.choices is not None:
            values = tuple(value for value in tag.choices.keys() if isinstance(value, (int, float)))
            if values:
                return (min(values), max(values))
        if tag is not None and tag.min is not None and tag.max is not None:
            return (tag.min, tag.max)
        return None

    if not isinstance(node, BinaryExpr):
        return None

    left = _interval_bounds(node.left, graph, known_domains)
    right = _interval_bounds(node.right, graph, known_domains)
    if left is None or right is None:
        return None
    bounds = _binary_bounds(node, left, right)
    if bounds is None or not isinstance(node, CalcBinaryExpr):
        return bounds
    return _math_step_bounds(bounds)


def _binary_bounds(
    node: Any, left: tuple[float, float], right: tuple[float, float]
) -> tuple[float, float] | None:
    """Return bounds for *node* over two intervals, or None.

    The bounds of an int step are exact, and ``_interval_bounds`` then rounds them as a
    Math step rounds its result (``_math_step_bounds``).
    """
    from pyrung.core.expression import DoubleBinaryExpr

    a_lo, a_hi = left
    b_lo, b_hi = right
    ends = (a_lo, a_hi, b_lo, b_hi)
    if isinstance(node, DoubleBinaryExpr):
        # The step computes in doubles, so its corners must too.  A Dint stores the low
        # bits of the double.
        try:
            a_lo, a_hi, b_lo, b_hi = (float(end) for end in ends)
        except OverflowError:
            return None

    if node.symbol in ("/", "//") and b_lo <= 0 <= b_hi:
        # When the divisor can be 0, the corners do not bound the quotient.  With D in
        # -10..10, the corners of 10 // D are -1 and 1, but 10 // 1 is 10.
        return None

    if node.symbol == "%":
        # A modulo is not monotone, so the corners do not bound it.  The result is
        # smaller than the divisor in size.  A Math's MOD truncates, so the result has
        # the dividend's sign (0 for a MOD by 0).  Python's % outside a Math floors, so
        # the result has the divisor's sign.
        size = max(abs(b_lo), abs(b_hi))
        if node.op is operator.mod:
            return (-size if b_lo < 0 else 0, size if b_hi > 0 else 0)
        return (max(a_lo, -size) if a_lo < 0 else 0, min(a_hi, size) if a_hi > 0 else 0)

    if node.symbol in ("&", "|", "^"):
        return _bitwise_bounds(node, left, right)

    if node.symbol not in _CORNER_SYMBOLS:
        return None

    # With the count held, a shift never falls as the value rises, whatever the value's
    # sign.  With the value held, the result only rises or only falls as the count rises.
    # So the corners bound a shift.  When the count can be negative, the corner with the
    # lowest count raises, and the function returns None.  A count past _WIDEST_SHIFT would
    # build a huge int.
    if node.symbol == "<<" and b_hi > _WIDEST_SHIFT:
        return None
    if node.symbol == "**":
        if max(abs(b_lo), abs(b_hi)) > _WIDEST_SHIFT:
            # The corner would build a huge int.
            return None
        if not all(type(end) is int for end in ends):
            return _power_bounds(node.op, a_lo, a_hi, b_lo, b_hi)
        # A scan rounds the exact power of two ints to a double, and it calls pow() when
        # either operand is a float.  Int ends do not tell which.  A Real with a choice
        # key of 10 holds 10.0, and a mean() of ints divides.  So the bounds cover both,
        # in a hex Math too.  _interval_bounds then rounds the ends of the exact power to
        # doubles.
        try:
            floats = _power_bounds(node.op, *(float(end) for end in ends))
        except OverflowError:
            return None
        exact = _power_bounds(node.op, *ends)
        if floats is None or exact is None:
            return None
        return (min(floats[0], exact[0]), max(floats[1], exact[1]))

    try:
        corners = [node.op(a, b) for a in (a_lo, a_hi) for b in (b_lo, b_hi)]
        # A corner can be +Inf or NaN, for example from a Math's 0 ** -1.  An integer
        # stores 0 for it, and the corners do not bound 0.  An int past a double's range
        # raises OverflowError here.
        if not all(isinstance(c, (int, float)) and math.isfinite(c) for c in corners):
            return None
    except (ArithmeticError, ValueError):
        return None
    return (min(corners), max(corners))


def _math_step_bounds(bounds: tuple[float, float]) -> tuple[float, float] | None:
    """Return *bounds* of a Math step's exact result, rounded as the step rounds, or None.

    A Math rounds an int step past 2 ** 53 to the nearest double (``CalcBinaryExpr``).
    Rounding never reverses the order of two values, and it leaves a double unchanged.  So
    the rounded ends bound each rounded int result and each double result.  An end past
    the double range rounds to Inf.  An Int, Dint or Word stores 0 for Inf, and the ends
    do not bound 0.  So the function returns None when either end rounds to Inf.
    """
    from pyrung.core.expression import DOUBLE_EXACT_LIMIT, to_double

    lo, hi = (
        to_double(end) if type(end) is int and abs(end) > DOUBLE_EXACT_LIMIT else end
        for end in bounds
    )
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return None
    return (lo, hi)


#: The operations whose extremes over two intervals lie at the four corners.  Hold one
#: operand, and the result only rises or only falls as the other operand rises.  A power
#: does that only for a base of 0 or more.  ``_binary_bounds`` handles a negative base,
#: and a divisor that can be 0, before it computes the corners.
_CORNER_SYMBOLS = frozenset({"+", "-", "*", "/", "//", "**", "<<", ">>"})

#: The widest left shift, and the largest exponent, that ``_binary_bounds`` computes.
#: 2 ** 1024 is past a double.
_WIDEST_SHIFT = 1024


def _power_bounds(
    op: Any, a_lo: float, a_hi: float, b_lo: float, b_hi: float
) -> tuple[float, float] | None:
    """Return bounds for ``op(a, b)``, a power, over two intervals, or None."""
    try:
        if a_lo < 0:
            bounds = _negative_base_power_bounds(a_lo, a_hi, b_lo, b_hi)
            corners = list(bounds) if bounds is not None else None
        else:
            corners = [op(a, b) for a in (a_lo, a_hi) for b in (b_lo, b_hi)]
        if corners is None:
            return None
        # A corner can be +Inf or NaN, for example from a Math's 0 ** -1.  An integer
        # stores 0 for it, and the corners do not bound 0.
        if not all(isinstance(c, (int, float)) and math.isfinite(c) for c in corners):
            return None
    except (ArithmeticError, ValueError):
        return None
    return (min(corners), max(corners))


def _negative_base_power_bounds(
    a_lo: float, a_hi: float, b_lo: float, b_hi: float
) -> tuple[float, float] | None:
    """Return bounds for a power whose base can be negative, or None.

    The function returns a bound only when the exponent is a single whole number of 1 or
    more.  An odd exponent keeps the order of the bases, so the ends bound the power.  An
    even exponent turns at 0.  With A in -2..2, both ends of ``A ** 2`` give 4, but
    ``1 ** 2`` is 1.
    """
    if b_lo != b_hi or b_lo < 1 or b_lo != int(b_lo):
        return None
    exponent = int(b_lo)
    try:
        ends = (a_lo**exponent, a_hi**exponent)
        if exponent % 2 == 0 and a_hi > 0:
            ends = (0, max(ends))
        if not all(math.isfinite(end) for end in ends):
            return None
    except (ArithmeticError, ValueError):
        return None
    return (min(ends), max(ends))


def _bitwise_bounds(
    node: Any, left: tuple[float, float], right: tuple[float, float]
) -> tuple[int, int] | None:
    """Return bounds for an AND, OR or XOR of two intervals, or None.

    These operations are not monotone, so the corners do not bound them.  With A in
    2..5, the corners of ``A ^ 1`` are 3 and 4, but ``4 ^ 1`` is 5.  Each operand is cut
    to a whole number first (``bit_operand``).  ``int()`` of a smaller number is never
    larger, so the cut ends bound the cut operand.
    """
    try:
        (a_lo, a_hi), (b_lo, b_hi) = ((int(lo), int(hi)) for lo, hi in (left, right))
    except (OverflowError, ValueError):
        return None
    if a_lo == a_hi and b_lo == b_hi:
        value = node.op(a_lo, b_lo)
        return (value, value)
    if node.symbol == "&":
        # A mask such as 0xFFFF keeps every bit of an operand that fits in it.
        for (lo, hi), (m_lo, m_hi) in (((a_lo, a_hi), (b_lo, b_hi)), ((b_lo, b_hi), (a_lo, a_hi))):
            if m_lo == m_hi >= 0 and m_lo & (m_lo + 1) == 0 and 0 <= lo and hi <= m_lo:
                return (lo, hi)
        # x & m keeps only bits that are set in m.  So with m of 0 or more, x & m is in 0..m.
        tops = [hi for lo, hi in ((a_lo, a_hi), (b_lo, b_hi)) if lo >= 0]
        return (0, min(tops)) if tops else None
    if a_lo < 0 or b_lo < 0:
        # A negative int has every bit above its top bit set, so an OR or XOR with one can
        # be negative.
        return None
    # OR and XOR of two numbers below 2 ** n stay below 2 ** n.
    return (0, (1 << max(a_hi, b_hi).bit_length()) - 1)


def _domain_from_calc_expression(
    expression: Any,
    target: Tag,
    graph: ProgramGraph,
    known_domains: dict[str, tuple[Any, ...]],
    *,
    mode: str = "decimal",
) -> tuple[Any, ...] | None:
    """Infer a target domain from a supported Math expression shape."""
    from pyrung.core.expression import BinaryExpr

    direct = _domain_from_copy_like_value(
        parse_value(expression),
        target,
        graph,
        known_domains,
        calc_mode=mode,
    )
    if direct is not None:
        return direct

    if (
        isinstance(expression, BinaryExpr)
        and expression.symbol == "%"
        and _integer_dividend(expression.left)
    ):
        modulus = _literal_value_from_value(expression.right)
        if isinstance(modulus, int) and not isinstance(modulus, bool) and 0 < modulus <= 1000:
            # A Math's MOD truncates, so a dividend that may be negative reaches
            # -(modulus - 1).  The destination stores that value like any other (a Word
            # holds -1 as 65535).  Python's % floors into 0..modulus - 1.
            dividend = _interval_bounds(expression.left, graph, known_domains)
            if expression.op is operator.mod or (dividend is not None and dividend[0] >= 0):
                values: range = range(modulus)
            else:
                values = range(1 - modulus, modulus)
            from pyrung.core.instruction.conversions import _truncate_to_tag_type

            return tuple(sorted({_truncate_to_tag_type(value, target, mode) for value in values}))

    points = _power_point_values(expression, target, graph, known_domains, mode)
    if points is not None:
        return points

    bounds = _interval_bounds(expression, graph, known_domains)
    if bounds is None:
        return None
    lo, hi = bounds
    from pyrung.core.expression import RangeAggregateExpr
    from pyrung.core.instruction.conversions import _truncate_to_tag_type

    lo_t = _truncate_to_tag_type(lo, target, mode)
    hi_t = _truncate_to_tag_type(hi, target, mode)
    if not isinstance(lo_t, (int, float)) or not isinstance(hi_t, (int, float)):
        return None
    if isinstance(expression, RangeAggregateExpr) and (lo_t != int(lo) or hi_t != int(hi)):
        # The destination wraps part of the member hull (e.g. a DD range into
        # an INT), so the stored values are no longer the interval lo..hi.
        return None
    if isinstance(lo_t, int) and isinstance(hi_t, int):
        # Listing a wide interval runs out of memory.  A store that wraps part
        # of the interval leaves lo above hi, and that range would be empty.
        if hi - lo + 1 > _INTERVAL_DOMAIN_CAP or lo_t > hi_t:
            return None
        return tuple(range(lo_t, hi_t + 1))
    return None


def _power_point_values(
    expression: Any,
    target: Tag,
    graph: ProgramGraph,
    known_domains: dict[str, tuple[Any, ...]],
    mode: str,
) -> tuple[Any, ...] | None:
    """Return what a Math stores for a double power of two single ints, or None.

    A scan gives either the exact power rounded to a double or ``pow()`` on floats
    (``_binary_bounds``).  Past 2 ** 53 the two can be a double apart, which is wider
    than ``_INTERVAL_DOMAIN_CAP``.  So this function lists both values.
    """
    from pyrung.core.expression import DoubleBinaryExpr, to_double
    from pyrung.core.instruction.conversions import _truncate_to_tag_type

    if not isinstance(expression, DoubleBinaryExpr) or expression.symbol != "**":
        return None
    left = _interval_bounds(expression.left, graph, known_domains)
    right = _interval_bounds(expression.right, graph, known_domains)
    if left is None or right is None or left[0] != left[1] or right[0] != right[1]:
        return None
    base, exponent = left[0], right[0]
    if type(base) is not int or type(exponent) is not int or abs(exponent) > _WIDEST_SHIFT:
        return None
    try:
        exact = expression.op(base, exponent)
        results = (
            to_double(exact) if type(exact) is int else exact,
            expression.op(float(base), float(exponent)),
        )
    except (ArithmeticError, ValueError):
        return None
    # A fraction, such as 2 ** -1, takes the interval below, which allows for rounding.
    if not all(isinstance(r, (int, float)) and math.isfinite(r) and r == int(r) for r in results):
        return None
    stored = {_truncate_to_tag_type(r, target, mode) for r in results}
    # Like the interval below, this lists only whole numbers.
    if not all(type(value) is int for value in stored):
        return None
    return tuple(sorted(stored))


#: Operations that keep whole numbers whole (a Math's step past 2 ** 53 is a
#: double, but still a whole one).
_WHOLE_BINARY_SYMBOLS = frozenset({"+", "-", "*", "//", "%", "&", "|", "^", "<<", ">>"})
_WHOLE_UNARY_SYMBOLS = frozenset({"-", "+", "~", "abs"})


def _integer_dividend(value: Any) -> bool:
    """Return True when *value* is a whole number, so its MOD by n is one of n integers.

    Built from integer tags and constants by operations that keep whole numbers
    whole (``(CurStep + 1) % 6``).  A Real dividend has a fractional remainder
    (``2.5 % 3`` is 2.5), and so may a ``/``, a ``**`` or a ``mean()``.  The
    interval bounds cover those instead.
    """
    from pyrung.core.expression import (
        INTEGER_TAG_TYPE_NAMES,
        BinaryExpr,
        LiteralExpr,
        TagExpr,
        UnaryExpr,
    )
    from pyrung.core.tag import ImmediateRef

    if isinstance(value, TagExpr):
        tag = value.tag.tag if isinstance(value.tag, ImmediateRef) else value.tag
        return tag.type.name in INTEGER_TAG_TYPE_NAMES
    if isinstance(value, BinaryExpr):
        return (
            value.symbol in _WHOLE_BINARY_SYMBOLS
            and _integer_dividend(value.left)
            and _integer_dividend(value.right)
        )
    if isinstance(value, UnaryExpr):
        return value.symbol in _WHOLE_UNARY_SYMBOLS and _integer_dividend(value.operand)
    if isinstance(value, LiteralExpr):
        value = value.value
    return isinstance(value, int)


def _domain_from_drum_instruction(
    instr: Any,
    target_name: str,
) -> tuple[Any, ...] | None:
    """Infer target domain for drum instruction outputs."""
    step_count = len(instr.pattern)
    if target_name == instr.current_step.tag.name:
        return tuple(range(1, step_count + 1))
    if target_name == instr.completion_flag.tag.name:
        return (False, True)
    for output in instr.outputs:
        if target_name == output.tag.name:
            return (False, True)
    return None


def _domain_from_copy_convert(instr: Any) -> tuple[Any, ...] | None:
    """Infer target domain for copy with a text↔numeric converter."""
    from pyrung.core.copy_converters import CopyConverter

    convert = instr.convert
    if not isinstance(convert, CopyConverter):
        return None
    if convert.mode == "ascii":
        return tuple(range(0, 256))
    if convert.mode == "value":
        return tuple(range(0, 10))
    return None


def _domain_from_search_instruction(
    instr: Any,
    target_name: str,
) -> tuple[Any, ...] | None:
    """Infer target domain for search instruction outputs."""
    if target_name == instr.found.tag.name:
        return (False, True)
    if target_name == instr.result.tag.name:
        search_range: Span = instr.search_range
        match search_range:
            case RangeArg(span=span):
                return (-1, *range(span.start, span.end + 1))
            case PointerRangeArg():
                return None
            case _:
                assert_never(search_range)
    return None


def _domain_from_blockcopy(
    instr: Any,
    target_name: str,
    known_domains: dict[str, tuple[Any, ...]],
) -> tuple[Any, ...] | None:
    """Infer target domain for a blockcopy by mapping the corresponding source element.

    With an indexed window on either side (``DS.select(Ptr, Ptr + 1)``) the
    position is unknown, so the target takes any source element's value.
    """
    source_names = operand_tag_names(instr.source, _expand_indirect_tag_names)
    dest_names = operand_tag_names(instr.dest, _expand_indirect_tag_names)
    if not dest_names or target_name not in dest_names:
        return ()
    if _has_pointers(instr.source) or _has_pointers(instr.dest):
        if not source_names or any(name not in known_domains for name in source_names):
            return None
        values = {value for name in source_names for value in known_domains[name]}
        return tuple(sorted(values, key=repr))
    idx = dest_names.index(target_name)
    if idx >= len(source_names):
        return None
    source_name = source_names[idx]
    if source_name == target_name:
        return known_domains.get(target_name, ())
    return known_domains.get(source_name) if source_name in known_domains else None


def _domain_from_write_instruction(
    instr: Any,
    target_name: str,
    target: Tag,
    graph: ProgramGraph,
    known_domains: dict[str, tuple[Any, ...]],
) -> tuple[Any, ...] | None:
    """Infer a target domain from one supported writer instruction."""
    from pyrung.core.instruction.calc import CalcInstruction
    from pyrung.core.instruction.data_transfer import (
        BlockCopyInstruction,
        CopyInstruction,
        FillInstruction,
    )

    if isinstance(instr, CopyInstruction):
        if instr.convert is not None:
            return _domain_from_copy_convert(instr)
        return _domain_from_copy_like_value(
            instr.source,
            target,
            graph,
            known_domains,
        )

    if isinstance(instr, FillInstruction):
        real_writes = instr.real_writes()
        if real_writes is not None:
            # A real into TXTs writes one fixed character into each TXT.
            chars = {tag.name: char for tag, char in real_writes}
            return (chars[target_name],) if target_name in chars else None
        if instr.convert is not None:
            return _domain_from_copy_convert(instr)
        return _domain_from_copy_like_value(
            instr.value,
            target,
            graph,
            known_domains,
        )

    if isinstance(instr, BlockCopyInstruction):
        if instr.convert is not None:
            return None
        domain = _domain_from_blockcopy(instr, target_name, known_domains)
        if not domain:
            return domain
        match instr.source:
            case RangeArg(span=span) | PointerRangeArg(span=span):
                return _stored_domain(domain, span.block.type, target)
            case _:
                assert_never(instr.source)

    if isinstance(instr, CalcInstruction):
        if instr.dest.tag.name != target_name:
            return None
        return _domain_from_calc_expression(
            instr.expression,
            target,
            graph,
            known_domains,
            mode=instr.mode,
        )

    from pyrung.core.instruction.drums import (
        EventDrumInstruction,
        TimeDrumInstruction,
        TimeEventDrumInstruction,
    )

    if isinstance(instr, (TimeDrumInstruction, EventDrumInstruction, TimeEventDrumInstruction)):
        return _domain_from_drum_instruction(instr, target_name)

    from pyrung.core.instruction.advanced import SearchInstruction

    if isinstance(instr, SearchInstruction):
        return _domain_from_search_instruction(instr, target_name)

    return None


def _within_limits(target: Tag, values: set[Any]) -> tuple[Any, ...] | None:
    """Return the values inside the tag's ``min`` and ``max``, or None for more than 1000."""
    if target.min is not None:
        values = {v for v in values if v >= target.min}
    if target.max is not None:
        values = {v for v in values if v <= target.max}
    if len(values) > 1000:
        return None
    return tuple(sorted(values))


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


def produced_value_domains(
    program: Program,
    graph: ProgramGraph,
) -> dict[str, tuple[Any, ...]]:
    """Return the finite values that only program producers justify.

    This does not look at comparisons.  A caller asks whether anything in the
    program produces the literal of a comparison, and the literal itself is no
    evidence for that.

    A domain is returned only when every writer of the tag is understood.  The
    fixed point covers literal and named copies, bounded calculations, and
    constant/finite indirect-table reads.  Unknown sources, self-fed calculations,
    and writes through a pointer that list no targets give no domain.
    """
    from pyrung.core.instruction.calc import CalcInstruction
    from pyrung.core.instruction.data_transfer import (
        BlockCopyInstruction,
        CopyInstruction,
        FillInstruction,
    )
    from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME
    from pyrung.core.validation._common import walk_instructions

    by_target: dict[str, list[Any]] = {}
    for instr in walk_instructions(program):
        for target_name in written_names(instr):
            by_target.setdefault(target_name, []).append(instr)

    # A write through a pointer may store into a tag without being listed as one of the
    # tag's writers. So such a tag has no complete set of writers.  The remote device
    # decides what a receive() stores in its payload, so a payload has none either, even
    # without ``external``.
    incomplete_targets = (
        graph.unlisted_written()
        | _receive_dest_names(program)
        | {
            name
            for name, tag in graph.tags.items()
            if graph.writers_of.get(name) and (tag.readonly or graph.written_from_outside(name))
        }
    )

    known: dict[str, tuple[Any, ...]] = {}
    for name, tag in graph.tags.items():
        # The runtime and the fault flags of instructions write the system tags, not rungs.
        if name in incomplete_targets or name in SYSTEM_TAGS_BY_NAME:
            continue
        writers = graph.writers_of.get(name)
        if tag.readonly:
            known[name] = (tag.default,)
        elif not writers:
            declared = _declared_domain(tag)
            if graph.written_from_outside(name):
                # A Real between whole-number bounds can hold any value between them, so
                # the whole numbers alone would leave values out.
                if declared is not None and tag.type is not TagType.REAL:
                    known[name] = declared
            else:
                known[name] = (tag.default,)

    def dependencies_are_known(instr: Any, target_name: str) -> bool:
        """Prevent write helpers from falling back to comparison-derived bounds."""
        source: Value | None = None
        if isinstance(instr, CopyInstruction):
            source = instr.source
        elif isinstance(instr, FillInstruction):
            source = instr.value

        if source is not None:
            source_name = value_tag_name(source)
            if source_name is not None:
                # An identity self-copy only retains the already-accounted-for
                # value; it is not an unknown producer.
                return source_name == target_name or source_name in known
            # A literal has no dependency.  Other indirect/expression forms punt.
            match source:
                case PointerArg(ref=IndirectRef(pointer=pointer)):
                    return pointer.name in known
                case PointerArg() | TagArg():
                    return False
                case ConstArg(value=value):
                    return _literal_value_from_value(value) is not None
                case ExprArg(expr=expr):
                    return _literal_value_from_value(expr) is not None
                case _:
                    assert_never(source)

        if isinstance(instr, CalcInstruction):
            refs = _expr_tag_names(instr.expression)
            return refs is not None and target_name not in refs and refs <= known.keys()

        if isinstance(instr, BlockCopyInstruction):
            sources = operand_tag_names(instr.source)
            return bool(sources) and set(sources) <= known.keys()

        # Drums, searches, and converting copies have intrinsic finite domains;
        # unsupported instruction types will return None below.
        return True

    changed = True
    while changed:
        changed = False
        for target_name, writers in by_target.items():
            if target_name in incomplete_targets or target_name in known:
                continue
            target = graph.tags.get(target_name)
            if target is None:
                continue

            candidate_values: set[Any] = {target.default}
            complete = True
            for instr in writers:
                if not dependencies_are_known(instr, target_name):
                    complete = False
                    break
                # A self-copy contributes no new value beyond retention.
                if isinstance(instr, CopyInstruction | FillInstruction):
                    source = instr.source if isinstance(instr, CopyInstruction) else instr.value
                    if value_tag_name(source) == target_name:
                        continue
                domain = _domain_from_write_instruction(
                    instr,
                    target_name,
                    target,
                    graph,
                    known,
                )
                if domain is None:
                    complete = False
                    break
                candidate_values.update(domain)

            if not complete:
                continue
            merged = _within_limits(target, candidate_values)
            if merged is not None:
                known[target_name] = merged
                changed = True

    return known


def _expand_indirect_tag_names(dest: Any) -> list[str]:
    """Expand indirect refs to possible concrete target tag names.

    For IndirectRef, uses pointer min/max/choices to tighten the range.
    For unbounded IndirectRef, IndirectBlockRange, or IndirectExprRef, falls
    back to already-materialized tags in the block (avoids forcing creation
    of all block elements in large blocks).  Past 1000 elements that is none.
    """
    match dest:
        case IndirectRef(block=block, pointer=ptr):
            lo = block.start
            hi = block.end
            if ptr.min is not None:
                lo = max(lo, int(ptr.min))
            if ptr.max is not None:
                hi = min(hi, int(ptr.max))
            if lo > hi:
                return []
            if ptr.choices is not None:
                addrs = sorted(int(a) for a in ptr.choices if lo <= int(a) <= hi)
                return [block._get_tag(addr).name for addr in addrs]
            size = hi - lo + 1
            if size > 1000:
                return []
            return [block._get_tag(addr).name for addr in range(lo, hi + 1)]
        case IndirectBlockRange(block=block) | IndirectExprRef(block=block):
            size = block.end - block.start + 1
            if size > 1000:
                return []
            return [block._get_tag(addr).name for addr in range(block.start, block.end + 1)]
        case _:
            return []


def _has_pointers(span: Span) -> bool:
    """Return whether the scan reads the ends of *span* from pointers."""
    match span:
        case PointerRangeArg():
            return True
        case RangeArg():
            return False
        case _:
            assert_never(span)
