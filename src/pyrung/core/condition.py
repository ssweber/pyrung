"""Condition classes for the immutable PLC engine.

Conditions are evaluated lazily at scan time against SystemState.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeAlias

from pyrung.core.storage import text_refusal
from pyrung.core.tag import TagType

if TYPE_CHECKING:
    from pyrung.core.context import ConditionView, ScanContext
    from pyrung.core.memory_block import IndirectExprRef, IndirectRef
    from pyrung.core.tag import ImmediateRef, Tag


ConditionTerm: TypeAlias = "Condition | Tag | ImmediateRef"
ConditionGroup: TypeAlias = "tuple[ConditionTerm, ...] | list[ConditionTerm]"
ConditionInput: TypeAlias = "ConditionTerm | ConditionGroup"


def _contact_tag(value: Tag | ImmediateRef) -> Tag:
    from pyrung.core.tag import ImmediateRef, Tag

    if isinstance(value, ImmediateRef):
        if not isinstance(value.value, Tag):
            raise TypeError(
                f"Immediate contact requires a Tag operand. Got {type(value.value).__name__}."
            )
        return value.value
    return value


class Condition(ABC):
    """Base class for all conditions.

    Conditions are pure functions: evaluate(state) -> bool.
    They read from state but never modify it.

    Supports both direct evaluation via evaluate(state) and
    context-based evaluation via evaluate(ctx) for batched scans.
    """

    source_file: str | None = None
    source_line: int | None = None
    # Edge contacts only: the site key that ``bind_sites`` stamps (``e{N}``).  See
    # :mod:`pyrung.core.site_memory`.
    _site_key: str | None = None
    _site_program_owned: bool = False
    # The binding that stamped ``_site_key``.  It is a ``Program``, or one token shared by
    # every binding that no program owns.  Another binding copies the object first.
    _site_owner: object | None = None

    @abstractmethod
    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        """Evaluate this condition against a ScanContext or ConditionView.

        Accepts either a live ScanContext (read-after-write within a scan)
        or a ConditionView of one row, taken as the solve reaches it.
        """
        pass

    def __eq__(self, other: object) -> bool:
        """Identity comparison, with helpful error for precedence mistakes."""
        if not isinstance(other, Condition):
            raise TypeError(
                f"Cannot compare Condition with {type(other).__name__}. "
                f"Use Or() or And() to combine conditions: Or(Button, Step == 0)"
            )
        return self is other

    def __bool__(self) -> bool:
        raise TypeError(
            f"Cannot use Condition '{type(self).__name__}' as boolean. "
            "Use .evaluate(ctx) inside a scan, or compare against .default "
            "for plain-value assertions: assert val == Tag.default"
        )

    def __hash__(self) -> int:
        """Allow conditions to be used in sets/dicts."""
        return id(self)

    def __repr__(self) -> str:
        """Render as the pyrung source that built this condition.

        The default object repr is an address, which makes a condition opaque
        everywhere it is shown -- logs, exceptions, plan output, and golden
        files.  :func:`~pyrung.core.validation.render.render_condition` is the
        neutral owner of that text and never fails; import it lazily because it
        reads this module's classes.  This is presentation only: ``==`` and
        ``hash`` remain identity-based, so an equal repr is not equality.
        """
        try:
            from pyrung.core.validation.render import render_condition

            return render_condition(self)
        except Exception:  # noqa: BLE001 - repr must never raise
            return f"<{type(self).__name__}>"


def _is_char(value: Any) -> bool:
    """Return True if *value* is a Char tag or a pointer into a Char block."""
    return getattr(getattr(value, "block", value), "type", None) is TagType.CHAR


def refuse_char_text(left: Any, value: Any, *, orders: bool = False) -> None:
    """Raise ``ValueError`` for a compare that a CLICK cannot make with text.

    An order compare (when *orders* is set) is refused when either side is a Char or text,
    because a CLICK compares text only with == or !=.  Any compare of an expression with a
    Char or text is refused, because an expression reads only numbers.  Text that no Char
    holds is refused in any compare of a Char.
    """
    is_text = isinstance(value, str) or _is_char(left) or _is_char(value)
    if not is_text:
        return
    # Imported here because operands imports this module.
    from pyrung.core.instruction.operands import _holds_text, _is_range, describe

    if orders:
        side = left if _is_char(left) else value
        advice = (
            "To order characters, copy each one into an Int tag with convert=to_ascii and "
            "compare the Int tags."
            if _is_char(side)
            else "Write the number without quotes."
        )
        raise ValueError(
            f"An order compare (<, <=, > or >=) got {describe(side)}. A CLICK compares text "
            f"only with == or !=. {advice}"
        )
    # A range is left to search(), whose refusal of an expression names the search.
    text, other = (left, value) if _is_char(left) else (value, left)
    if _is_operation(other) and not _is_range(text):
        advice = text_advice(text) if _is_char(text) else "Write the number without quotes."
        raise ValueError(
            f"A compare of {describe(other)} got {describe(text)}. An expression reads only "
            f"numbers. {advice}"
        )
    if not isinstance(value, str):
        return
    if not _holds_text(left):
        return
    reason = text_refusal(value)
    if reason is not None:
        raise ValueError(f"A compare of {describe(left)} got the text {value!r}. {reason}")


def _is_operation(value: Any) -> bool:
    """Return True if *value* is an expression other than a bare tag or constant."""
    from pyrung.core.expression import Expression, LiteralExpr, TagExpr

    return isinstance(value, Expression) and type(value) not in (TagExpr, LiteralExpr)


def text_advice(text: Any) -> str:
    """Return what to write in place of *text*, where only a number belongs."""
    if isinstance(text, str):
        return "Pass a number in its place."
    return "Copy the text into a number tag first, with copy(..., convert=to_value)."


def refuse_text_operand(expression: Any, operand: Any) -> None:
    """Raise ``TypeError`` if *operand* is a Char tag, a Char pointer, a Char range or text.

    The scan cannot compute with text, and an expression must not raise in a scan.  So
    pyrung refuses the expression when it is built.
    """
    if isinstance(operand, str) or _is_char(operand):
        from pyrung.core.instruction.operands import describe
        from pyrung.core.validation.render import operand_name

        raise TypeError(
            f"The expression {operand_name(expression)} got {describe(operand)}. An "
            f"expression reads only numbers. {text_advice(operand)}"
        )


class _Compare(Condition):
    """A compare of a tag with a value, which may be a tag, a pointer or an expression."""

    #: True for <, <=, > and >=.
    _orders = False

    def __init__(self, tag: Tag, value: Any):
        refuse_char_text(tag, value, orders=self._orders)
        self.tag = tag
        self.value = value
        self._value_kind = _classify_value(value)


class _IndirectCompare(Condition):
    """A compare of a pointer, ``block[index]``, with a value."""

    #: True for <, <=, > and >=.
    _orders = False

    def __init__(self, indirect_ref: IndirectRef | IndirectExprRef, value: Any):
        from pyrung.core.tag import Tag

        refuse_char_text(indirect_ref, value, orders=self._orders)
        self.indirect_ref = indirect_ref
        self.value = value
        self._value_is_tag = isinstance(value, Tag)


class CompareEq(_Compare):
    """Equality comparison: tag == value or tag == other_tag."""

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        tag_value = ctx.get_tag(self.tag.name, self.tag.default)
        other_value = _resolve_classified(self.value, self._value_kind, ctx)
        return tag_value == other_value


class CompareNe(_Compare):
    """Inequality comparison: tag != value or tag != other_tag."""

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        tag_value = ctx.get_tag(self.tag.name, self.tag.default)
        other_value = _resolve_classified(self.value, self._value_kind, ctx)
        return tag_value != other_value


_VALUE_LITERAL = 0
_VALUE_TAG = 1
_VALUE_EXPR = 2


_VALUE_INDIRECT = 3


def _classify_value(value: Any) -> int:
    from pyrung.core.expression import Expression
    from pyrung.core.memory_block import IndirectExprRef, IndirectRef
    from pyrung.core.tag import Tag

    if isinstance(value, Expression):
        return _VALUE_EXPR
    if isinstance(value, Tag):
        return _VALUE_TAG
    if isinstance(value, (IndirectRef, IndirectExprRef)):
        return _VALUE_INDIRECT
    return _VALUE_LITERAL


def _resolve_value(value: Any, ctx: ScanContext | ConditionView) -> Any:
    """Resolve a Tag, IndirectRef, IndirectExprRef, Expression, or literal value."""
    from pyrung.core.expression import Expression
    from pyrung.core.memory_block import IndirectExprRef, IndirectRef
    from pyrung.core.tag import Tag

    if isinstance(value, Expression):
        return value.evaluate(ctx)
    if isinstance(value, Tag):
        return ctx.get_tag(value.name, value.default)
    if isinstance(value, (IndirectRef, IndirectExprRef)):
        return value.read_ctx(ctx)
    return value


def _resolve_classified(value: Any, kind: int, ctx: ScanContext | ConditionView) -> Any:
    if kind == _VALUE_EXPR:
        return value.evaluate(ctx)
    if kind == _VALUE_TAG:
        return ctx.get_tag(value.name, value.default)
    if kind == _VALUE_INDIRECT:
        return value.read_ctx(ctx)
    return value


class CompareLt(_Compare):
    """Less-than comparison: tag < value."""

    _orders = True

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        tag_value = ctx.get_tag(self.tag.name, self.tag.default)
        other_value = _resolve_classified(self.value, self._value_kind, ctx)
        return tag_value < other_value


class CompareLe(_Compare):
    """Less-than-or-equal comparison: tag <= value."""

    _orders = True

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        tag_value = ctx.get_tag(self.tag.name, self.tag.default)
        other_value = _resolve_classified(self.value, self._value_kind, ctx)
        return tag_value <= other_value


class CompareGt(_Compare):
    """Greater-than comparison: tag > value."""

    _orders = True

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        tag_value = ctx.get_tag(self.tag.name, self.tag.default)
        other_value = _resolve_classified(self.value, self._value_kind, ctx)
        return tag_value > other_value


class CompareGe(_Compare):
    """Greater-than-or-equal comparison: tag >= value."""

    _orders = True

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        tag_value = ctx.get_tag(self.tag.name, self.tag.default)
        other_value = _resolve_classified(self.value, self._value_kind, ctx)
        return tag_value >= other_value


class BitCondition(Condition):
    """Normally open contact (XIC) - true when bit is on.

    This is the default condition when a BOOL tag is used directly in a Rung.
    """

    def __init__(self, tag: Tag | ImmediateRef):
        self.tag = tag
        self._resolved_tag = _contact_tag(tag)

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        return bool(ctx.get_tag(self._resolved_tag.name, False))


class IntTruthyCondition(Condition):
    """INT truthiness contact - true when value is nonzero."""

    def __init__(self, tag: Tag):
        self.tag = tag

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        return int(ctx.get_tag(self.tag.name, self.tag.default)) != 0


class NormallyClosedCondition(Condition):
    """Normally closed contact (XIO) - true when bit is off.

    The inverse of BitCondition.
    """

    def __init__(self, tag: Tag | ImmediateRef):
        self.tag = tag
        self._resolved_tag = _contact_tag(tag)

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        return not bool(ctx.get_tag(self._resolved_tag.name, False))


class _EdgeCondition(Condition):
    """An edge contact: a site with memory of its own (``_edge:e{N}``).

    The memory holds the bit as this contact last saw it.  The row stores it whenever the
    contact's row is scanned, powered or not.  The memory is off at RUN, as in CLICK.  Two
    contacts on one tag each compare against their own last look.  So does the same contact
    in a subroutine called twice, and the same contact in a For body on successive
    iterations.  The row stores the memory after it takes its condition view
    (:func:`pyrung.core.site_memory.scan_edge_frame`).  So ``evaluate()`` only reads.  The
    bit and the memory both come from the view.
    """

    _memory_key: str | None = None

    def __init__(self, tag: Tag | ImmediateRef):
        self.tag = tag
        self._resolved_tag = _contact_tag(tag)

    @property
    def _site_key(self) -> str | None:  # type: ignore[override]
        key = self._memory_key
        return None if key is None else key[len("_edge:") :]

    @_site_key.setter
    def _site_key(self, key: str | None) -> None:
        self._memory_key = None if key is None else f"_edge:{key}"

    def _edges(self, ctx: ScanContext | ConditionView) -> tuple[bool, bool]:
        key = self._memory_key
        if key is None:
            from pyrung.core.site_memory import edge_memory_key

            key = edge_memory_key(self)  # raises: never bound
        current = bool(ctx.get_tag(self._resolved_tag.name, False))
        previous = bool(ctx.get_memory(key, False))
        return current, previous


class RisingEdgeCondition(_EdgeCondition):
    """Rising edge contact.  It is true when the bit is on and was off at its last look."""

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        current, previous = self._edges(ctx)
        return current and not previous


class FallingEdgeCondition(_EdgeCondition):
    """Falling edge contact.  It is true when the bit is off and was on at its last look."""

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        current, previous = self._edges(ctx)
        return previous and not current


# =============================================================================
# Indirect Comparison Conditions
# =============================================================================
#
# The left operand is a block element addressed at scan time: an IndirectRef
# (``block[pointer_tag]``) or an IndirectExprRef (``block[expr]``).  Both
# read through ``read_ctx``.  An address outside the block reads as 0, with no
# fault flag.


class IndirectCompareEq(_IndirectCompare):
    """Equality comparison: ``block[index] == value``."""

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        resolved_value = self.indirect_ref.read_ctx(ctx)
        if self._value_is_tag:
            other_value = ctx.get_tag(self.value.name, self.value.default)
        else:
            other_value = _resolve_value(self.value, ctx)
        return resolved_value == other_value


class IndirectCompareNe(_IndirectCompare):
    """Inequality comparison: ``block[index] != value``."""

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        resolved_value = self.indirect_ref.read_ctx(ctx)
        if self._value_is_tag:
            other_value = ctx.get_tag(self.value.name, self.value.default)
        else:
            other_value = _resolve_value(self.value, ctx)
        return resolved_value != other_value


class IndirectCompareLt(_IndirectCompare):
    """Less-than comparison: ``block[index] < value``."""

    _orders = True

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        tag_value = self.indirect_ref.read_ctx(ctx)
        return tag_value < _resolve_value(self.value, ctx)


class IndirectCompareLe(_IndirectCompare):
    """Less-than-or-equal comparison: ``block[index] <= value``."""

    _orders = True

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        tag_value = self.indirect_ref.read_ctx(ctx)
        return tag_value <= _resolve_value(self.value, ctx)


class IndirectCompareGt(_IndirectCompare):
    """Greater-than comparison: ``block[index] > value``."""

    _orders = True

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        tag_value = self.indirect_ref.read_ctx(ctx)
        return tag_value > _resolve_value(self.value, ctx)


class IndirectCompareGe(_IndirectCompare):
    """Greater-than-or-equal comparison: ``block[index] >= value``."""

    _orders = True

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        tag_value = self.indirect_ref.read_ctx(ctx)
        return tag_value >= _resolve_value(self.value, ctx)


# =============================================================================
# Composite Conditions (And / Or)
# =============================================================================


def _as_condition(cond: object) -> Condition:
    """Normalize a Tag/Condition into a concrete Condition."""
    from pyrung.core.tag import ImmediateRef, Tag, TagType

    if isinstance(cond, ImmediateRef):
        wrapped = cond.value
        if not isinstance(wrapped, Tag):
            raise TypeError(
                f"Immediate contact requires a Tag operand. Got {type(wrapped).__name__}."
            )
        if wrapped.type != TagType.BOOL:
            raise TypeError(
                f"Immediate contact Tag '{wrapped.name}' must be BOOL, got {wrapped.type.name}."
            )
        return BitCondition(cond)

    if isinstance(cond, Tag):
        if cond.type == TagType.BOOL:
            return BitCondition(cond)
        if cond.type in (TagType.INT, TagType.DINT):
            return IntTruthyCondition(cond)
        raise TypeError(
            f"Tag '{cond.name}' is {cond.type.name}, so it cannot be a condition by itself. "
            "Compare it instead, as in tag == value or tag > 0."
        )
    if isinstance(cond, Condition):
        return cond
    raise TypeError(f"Expected Condition or Tag, got {type(cond)}")


def _flatten_condition_inputs(
    *conditions: object,
    coerce: Callable[[object], Condition] = _as_condition,
    group_empty_error: str = "condition group cannot be empty",
) -> list[Condition]:
    """Flatten variadic and grouped condition inputs into concrete Conditions."""

    flattened: list[Condition] = []

    for condition in conditions:
        if isinstance(condition, tuple | list):
            if not condition:
                raise ValueError(group_empty_error)
            for item in condition:
                flattened.append(coerce(item))
        else:
            flattened.append(coerce(condition))
    return flattened


class AllCondition(Condition):
    """AND condition - true when all sub-conditions are true.

    Example:
        with rung(And(Ready, AutoMode)):
            out(StartPermissive)
    """

    def __init__(self, *conditions: ConditionInput):
        self.conditions = _flatten_condition_inputs(
            *conditions,
            coerce=_as_condition,
            group_empty_error="And() group cannot be empty",
        )

        if not self.conditions:
            raise ValueError("And() requires at least one condition")

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        for cond in self.conditions:
            if not cond.evaluate(ctx):
                return False
        return True


class AnyCondition(Condition):
    """OR condition - true when any sub-condition is true.

    Example:
        with rung(Step == 1, Or(Start, oCmdStart)):
            out(Light)
    """

    def __init__(self, *conditions: ConditionTerm):
        self.conditions: list[Condition] = []
        for cond in conditions:
            if isinstance(cond, tuple | list):
                raise TypeError(
                    "Or() does not accept tuple/list groups. Use And(...) for grouped AND terms."
                )
            self.conditions.append(_as_condition(cond))

        if not self.conditions:
            raise ValueError("Or() requires at least one condition")

    def evaluate(self, ctx: ScanContext | ConditionView) -> bool:
        for cond in self.conditions:
            if cond.evaluate(ctx):
                return True
        return False


def text_window_condition(tag: Tag, value: Any, *, equal: bool) -> Condition | None:
    """Return the condition that CLICK reads for a CHAR compared with a longer literal.

    An example is ``txt[771] == "AB"``.  CLICK compares the literal over the TXT and the
    ones after it, one character each.  So the compare is the And of each character's
    compare (for ``!=``, the Or of each ``!=``), and every analysis reads it that way.  The
    compare as written is kept on the result as ``_text_window``, for the exporter
    (:func:`text_window_of`).  Return ``None`` for any other compare, and where the block
    ends before the literal does.

    A tag mapped onto a bank slot reads the slots after the one it was mapped to,
    ``bank[addr + 1]`` on, whichever tags hold them.  The mapping is recorded when it is
    made (``Tag.map_to``, ``Block.map_to``, a TagMap), so how the bank was read before does
    not matter.  A tag with no mapping reads the next elements of the block that declared
    it.  In a ``named_array``, it reads the next slots of its layout instead, with the other
    fields of the instance first.  A ``Char`` of no block is compared as written.

    A logical compare mapped before the program is built is CLICK-exact, with no finding.
    One mapped after the program is built reads the layout, and export refuses it where it
    differs (``CLK_TEXT_WINDOW_NOT_CONTIGUOUS``).
    """
    from pyrung.core.tag import TagType

    if tag.type is not TagType.CHAR or not isinstance(value, str) or len(value) < 2:
        return None
    # Check the text as written first, so the error names the tag that the author wrote.
    refuse_char_text(tag, value)
    hw_slot = getattr(tag, "_pyrung_hw_slot", None)
    # Held weakly: once the bank is gone, nothing maps the tag there.
    block, addr = (hw_slot[0](), hw_slot[1]) if hw_slot is not None else (None, None)
    mapped = block is not None
    if not mapped:
        block = getattr(tag, "_pyrung_home_block", None)
        addr = getattr(tag, "_pyrung_home_addr", None)
    if block is None or not isinstance(addr, int):
        return None
    try:
        if mapped:
            tags = [block._tag_at(addr + offset) for offset in range(len(value))]
        else:
            tags = _text_window_tags(block, addr, len(value))
    except (IndexError, KeyError, ValueError):
        return None
    if tags is None:
        return None
    cond: Condition
    if equal:
        cond = AllCondition(*(CompareEq(t, char) for t, char in zip(tags, value, strict=True)))
        written: Condition = CompareEq(tag, value)
    else:
        cond = AnyCondition(*(CompareNe(t, char) for t, char in zip(tags, value, strict=True)))
        written = CompareNe(tag, value)
    setattr(cond, "_text_window", written)  # noqa: B010 - not a field of the condition
    return cond


def _text_window_tags(block: Any, addr: int, length: int) -> list[Tag] | None:
    """Return the *length* Chars from ``block[addr]`` on, in the order they map to TXT."""
    runtime = getattr(block, "_pyrung_structure_runtime", None)
    if getattr(block, "_pyrung_structure_kind", None) != "named_array" or runtime is None:
        return [block._tag_at(addr + offset) for offset in range(length)]
    # The layout is instance-major.  Each instance takes ``stride`` slots, with its fields first.
    fields: tuple[str, ...] = runtime._field_order
    stride: int = runtime.stride
    start = (addr - 1) * stride + fields.index(block._pyrung_structure_field)
    tags: list[Tag] = []
    for position in range(start, start + length):
        instance, offset = divmod(position, stride)
        if instance >= runtime.count or offset >= len(fields):
            return None  # past the last instance, or a slot no field holds
        tags.append(runtime._blocks[fields[offset]]._tag_at(instance + 1))
    return tags


def text_window_of(condition: Condition) -> Condition:
    """Return *condition* as written, the one compare of a :func:`text_window_condition`."""
    return getattr(condition, "_text_window", condition)


def _normalize_and_condition(
    *conditions: object,
    coerce: Callable[[object], Condition] = _as_condition,
    empty_error: str = "condition requires at least one condition",
    group_empty_error: str = "condition group cannot be empty",
) -> Condition:
    """Normalize variadic/grouped inputs into one Condition with AND semantics."""
    normalized = _flatten_condition_inputs(
        *conditions,
        coerce=coerce,
        group_empty_error=group_empty_error,
    )
    if not normalized:
        raise ValueError(empty_error)
    if len(normalized) == 1:
        return normalized[0]
    return AllCondition(*normalized)
