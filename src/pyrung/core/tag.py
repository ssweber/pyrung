"""Tag definitions for the immutable PLC engine.

Tags are lightweight references to values in SystemState.
They carry type metadata but hold no runtime state.
"""

from __future__ import annotations

import weakref
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import TYPE_CHECKING, Any, ClassVar, cast

from pyrung.core._source import _capture_source
from pyrung.core.live_binding import get_active_runner
from pyrung.core.storage import (
    BLANK_CHAR,
    char_default,
    check_real_value,
    store_char,
    text_refusal,
)

if TYPE_CHECKING:
    from pyrung.core.condition import Condition
    from pyrung.core.memory_block import Block, BlockRange
    from pyrung.core.physical import Physical


class TagType(Enum):
    """Data types for tags (IEC 61131-3 naming)."""

    BOOL = "bool"  # Boolean: True/False
    INT = "int"  # 16-bit signed: -32768 to 32767
    DINT = "dint"  # 32-bit signed (Double INT)
    REAL = "real"  # float, within CLICK's REAL range (see Real)
    WORD = "word"  # 16-bit unsigned
    CHAR = "char"  # Single ASCII character


#: The value that a tag of each type starts at when its declaration gives no default.
TYPE_ZEROS: dict[TagType, Any] = {
    TagType.BOOL: False,
    TagType.INT: 0,
    TagType.DINT: 0,
    TagType.REAL: 0.0,
    TagType.WORD: 0,
    TagType.CHAR: BLANK_CHAR,
}


ChoiceKey = int | float | str
ChoiceMap = dict[ChoiceKey, str]

BandPredicate = int | float | str
BandMap = dict[str, BandPredicate]


def _normalize_default_value(raw: object) -> object:
    """Resolve tag-backed defaults to plain scalar values."""
    value = raw
    while isinstance(value, Tag):
        value = value.initial_value
    return value


def _structured_choice_items(raw: object, *, owner: str):
    structure_kind = getattr(raw, "_structure_kind", None)
    if structure_kind not in {"udt", "named_array"}:
        return None

    count = getattr(raw, "count", None)
    if count != 1:
        raise TypeError(
            f"{owner} accept a structure only when its count is 1, got count={count!r}."
        )

    try:
        field_names = tuple(cast(Any, raw).field_names)
    except Exception as exc:  # pragma: no cover - defensive
        raise TypeError(f"{owner} structure choices must expose field_names.") from exc

    def _items():
        for field_name in field_names:
            tag = getattr(raw, field_name)
            yield tag.initial_value, field_name

    return _items()


def _normalize_choices(
    raw: object,
    *,
    tag_type: TagType,
    owner: str = "choices",
) -> ChoiceMap | None:
    if raw is None:
        return None
    if tag_type == TagType.BOOL:
        raise TypeError(f"{owner} are not supported for BOOL tags.")

    struct_items = _structured_choice_items(raw, owner=owner)
    if struct_items is not None:
        items = struct_items
    elif isinstance(raw, type) and issubclass(raw, IntEnum):
        items = ((member.value, member.name) for member in raw)
    else:
        try:
            items = dict(cast(Mapping[object, object] | Any, raw)).items()
        except (TypeError, ValueError) as exc:
            raise TypeError(
                f"{owner} must be a mapping, IntEnum type, or count-one structure, "
                f"got {type(raw).__name__}."
            ) from exc

    normalized: ChoiceMap = {}
    for key, label in items:
        if isinstance(key, bool) or not isinstance(key, (int, float, str)):
            raise TypeError(f"{owner} keys must be int, float, or str, got {key!r}.")
        if not isinstance(label, str):
            raise TypeError(f"{owner} labels must be strings, got {label!r}.")
        if tag_type is TagType.CHAR and isinstance(key, str) and (refused := text_refusal(key)):
            raise ValueError(f"{owner} got the key {key!r}. {refused}")
        normalized[key] = label

    return normalized or None


def refuse_system_point_in_block(name: str, block_name: str, addr: int) -> None:
    """Raise if *name* is a system point.  Only a dialect's own bank makes a slot for one."""
    from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME

    if name in SYSTEM_TAGS_BY_NAME:
        raise ValueError(
            f"Cannot put {name!r} in {block_name}[{addr}]: the name is reserved for "
            "system points, and a system point can't live in a block."
        )


_metadata_edits = 0


def note_metadata_edit() -> None:
    """Count one change to a tag's settings made after the tag exists.

    Analysis cached on a Program reads its tags' settings when it runs.  A slot
    configured later, a tag mapped onto a bank, or a TagMap marking tags external
    can change what such a cache holds, so it compares this count first.
    """
    global _metadata_edits
    _metadata_edits += 1


def metadata_edits() -> int:
    """Return how many times `note_metadata_edit` has been called in this process."""
    return _metadata_edits


@dataclass(frozen=True)
class MappingEntry:
    """Logical-to-hardware mapping declaration used by TagMap."""

    source: Tag | Block
    target: Tag | BlockRange


@dataclass(frozen=True)
class Tag:
    """A reference to a value in SystemState.

    Tags define what a value is (name, type, behavior) but hold no runtime state.
    Values live only in SystemState.tags.

    Attributes:
        name: Unique identifier for this tag.
        type: Data type (BOOL, INT, DINT, REAL, WORD, CHAR).
        default: The value that the tag starts at, and that a non-retentive tag goes back to
            at each STOP to RUN. None means the type's zero. A retentive tag always starts
            at the type's zero, because a CLICK never loads the initial value of a retentive
            address.
        retentive: Whether the tag keeps its value through STOP to RUN and a power cycle.
        initial_value: The default as it was written. It differs from ``default`` only on a
            retentive tag. The CLICK export writes it to the Initial Value column.
        comment: Optional address comment metadata for CSV round-tripping.
        comment_extra: The parts of a CLICK Address Comment that pyrung does not read,
            such as another tool's ``<Cmd.Params bg="Green">`` marker. pyrung never reads
            this text. The nickname CSV export writes it back into the comment.
    """

    name: str
    type: TagType = TagType.BOOL
    default: Any = field(default=None)
    retentive: bool = False
    comment: str = ""
    choices: ChoiceMap | None = None
    readonly: bool = False
    external: bool = False
    final: bool = False
    public: bool = False
    physical: Physical | None = None
    link: str | None = None
    min: int | float | None = None
    max: int | float | None = None
    uom: str | None = None
    band: BandMap | None = None
    comment_extra: str = ""
    # Validation sometimes needs to distinguish an omitted default (which the
    # runtime fills with the type's zero) from an intentionally configured zero.
    _default_explicit: bool = field(init=False, repr=False, compare=False)
    initial_value: Any = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        self._set_start(self.default, self.retentive)

        # Mutual exclusivity checks
        if self.readonly and self.final:
            raise ValueError(
                f"Tag {self.name!r}: readonly and final are mutually exclusive. readonly means "
                "nothing writes the tag, and final means exactly one instruction writes it. "
                "Choose one."
            )
        if self.readonly and self.external:
            raise ValueError(
                f"Tag {self.name!r}: readonly and external are mutually exclusive. readonly "
                "means nothing writes the tag, and external means something outside the ladder "
                "writes it. Choose one."
            )
        if self.min is not None and self.max is not None and self.min >= self.max:
            raise ValueError(f"Tag {self.name!r}: min must be less than max.")
        if self.choices is not None and (self.min is not None or self.max is not None):
            raise ValueError(f"Tag {self.name!r}: choices cannot be combined with min/max.")
        if self.readonly and self.physical is not None:
            raise ValueError(f"Tag {self.name!r}: readonly cannot be combined with physical.")
        if self.physical is not None and self.physical.kind != "delay" and self.link is None:
            raise ValueError(
                f"Tag {self.name!r}: physical {self.physical.kind} requires link. "
                "Set link= to the command that this feedback answers."
            )

    def _set_start(self, written: Any, retentive: bool) -> None:
        """Set the tag's retentive flag, and the values that follow from the written default."""
        initial = _normalize_default_value(written)
        zero = TYPE_ZEROS.get(self.type, 0)
        if initial is None:
            initial = zero
        if self.type == TagType.CHAR:
            # check() and how() read a Char tag's default as the one character it holds.
            initial = char_default(initial, f"Char tag {self.name!r}")
        if self.type == TagType.REAL:
            check_real_value(initial, f"Tag {self.name!r}: default")
            if isinstance(initial, int):
                # A REAL holds a float, as a patch, force or store makes one.
                initial = float(initial)
        # Use object.__setattr__ because frozen=True
        object.__setattr__(self, "_default_explicit", written is not None)
        object.__setattr__(self, "retentive", retentive)
        object.__setattr__(self, "initial_value", initial)
        object.__setattr__(self, "default", zero if retentive else initial)

    def __hash__(self) -> int:
        return hash(self.name)

    @property
    def has_explicit_default(self) -> bool:
        """Whether the tag's initial value was configured rather than inferred."""
        return self._default_explicit

    def _resolve_choice(self, value: object) -> object:
        if self.choices is not None and isinstance(value, str):
            for k, v in self.choices.items():
                if v == value:
                    return k
            if value not in self.choices:
                self.choice(value)
        if self.type == TagType.CHAR:
            return store_char(value)
        return value

    def choice(self, label: str) -> ChoiceKey:
        """Return the stored value for a choice label.

        This is the explicit counterpart to the string-label shorthand accepted
        by tag comparisons.  It is especially useful for writes and assertions,
        where a bare string would otherwise be interpreted as text::

            copy(State.choice("RUNNING"), State)
            assert State.value == State.choice("RUNNING")

        Args:
            label: A label from this tag's ``choices`` mapping.

        Raises:
            ValueError: If the tag has no choices or the label is unknown.
        """
        if self.choices is None:
            raise ValueError(f"Tag {self.name!r} has no choices.")
        for value, candidate in self.choices.items():
            if candidate == label:
                return value
        available = ", ".join(repr(candidate) for candidate in self.choices.values())
        raise ValueError(
            f"Choice label {label!r} not found in choices for tag {self.name!r}. "
            f"Available: {available}."
        )

    def __eq__(self, other: object) -> Condition:  # ty: ignore[invalid-method-override]
        """Create equality comparison condition."""
        from pyrung.core.condition import CompareEq, text_window_condition

        value = self._resolve_choice(other)
        cond = text_window_condition(cast(Any, self), value, equal=True)
        if cond is None:
            cond = CompareEq(cast(Any, self), value)
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond

    def __ne__(self, other: object) -> Condition:  # ty: ignore[invalid-method-override]
        """Create inequality comparison condition."""
        from pyrung.core.condition import CompareNe, text_window_condition

        value = self._resolve_choice(other)
        cond = text_window_condition(cast(Any, self), value, equal=False)
        if cond is None:
            cond = CompareNe(cast(Any, self), value)
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond

    def __lt__(self, other: Any) -> Condition:
        """Create less-than comparison condition."""
        from pyrung.core.condition import CompareLt

        cond = CompareLt(cast(Any, self), self._resolve_choice(other))
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond

    def __le__(self, other: Any) -> Condition:
        """Create less-than-or-equal comparison condition."""
        from pyrung.core.condition import CompareLe

        cond = CompareLe(cast(Any, self), self._resolve_choice(other))
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond

    def __gt__(self, other: Any) -> Condition:
        """Create greater-than comparison condition."""
        from pyrung.core.condition import CompareGt

        cond = CompareGt(cast(Any, self), self._resolve_choice(other))
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond

    def __ge__(self, other: Any) -> Condition:
        """Create greater-than-or-equal comparison condition."""
        from pyrung.core.condition import CompareGe

        cond = CompareGe(cast(Any, self), self._resolve_choice(other))
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond

    def __or__(self, other: object) -> Any:
        """Bitwise OR expression: Tag | value."""
        from pyrung.core.condition import Condition as CondBase
        from pyrung.core.expression import TagExpr

        if self.type == TagType.BOOL:
            if isinstance(other, (Tag, CondBase)):
                raise TypeError(
                    f"Cannot use '|' to combine conditions. Use Or({self.name}, ...) instead."
                )
            if isinstance(other, (int, float)):
                raise TypeError(
                    f"Cannot use bitwise | between Bool tag {self.name!r} and {other!r}. "
                    "This is usually a precedence mistake. "
                    f"Add parentheses, as in {self.name} | (Speed > 50)."
                )
        if isinstance(other, CondBase):
            raise TypeError(
                f"Cannot use | between tag {self.name!r} and a condition. "
                "To combine conditions, use Or(...)."
            )
        return TagExpr(self) | cast(Any, other)

    def __ror__(self, other: Any) -> Any:
        """Bitwise OR expression (reverse): value | Tag."""
        from pyrung.core.condition import Condition as CondBase
        from pyrung.core.expression import TagExpr

        if self.type == TagType.BOOL:
            if isinstance(other, (Tag, CondBase)):
                raise TypeError(
                    f"Cannot use '|' to combine conditions. Use Or(..., {self.name}) instead."
                )
            if isinstance(other, (int, float)):
                raise TypeError(
                    f"Cannot use bitwise | between {other!r} and Bool tag {self.name!r}. "
                    "This is usually a precedence mistake. "
                    f"Add parentheses, as in (Speed > 50) | {self.name}."
                )
        if isinstance(other, CondBase):
            raise TypeError(
                f"Cannot use | between a condition and tag {self.name!r}. "
                "To combine conditions, use Or(...)."
            )
        return other | TagExpr(self)

    def __bool__(self) -> bool:
        """Prevent accidental use as boolean."""
        raise TypeError(
            f"Cannot use Tag '{self.name}' as boolean. "
            "Use it in a rung condition instead: rung(tag) or rung(tag == value)"
        )

    @property
    def value(self) -> Any:
        """Read or write this tag's value through the active runner scope.

        Returns the current value as seen by the runner, including any pending
        patches or forces. Writes are staged as one-shot patches consumed at
        the next `step()`.

        Raises:
            RuntimeError: If called outside a ``with PLC(...) as plc:`` block.

        Example:
            ```python
            with PLC(logic) as plc:
                print(StartButton.value)    # read current value
                StartButton.value = True    # queue for next scan
            ```
        """
        runner = _require_active_runner(self.name)
        return runner.live_value(self.name, self.default)

    @value.setter
    def value(self, new_value: Any) -> None:
        runner = _require_active_runner(self.name)
        # PLC.patch() refuses the name of a tag that no rung uses.
        runner._input_overrides.patch({self.name: new_value})

    def map_to(self, target: Tag) -> MappingEntry:
        """Create a logical-to-hardware mapping entry.

        If *target* is a block slot (e.g. ``ds[165]``), the tag is
        registered as the canonical occupant of that address so that
        ``block[addr]`` returns this tag directly. ``Block.reset()``
        clears the registration with the slot overrides. A system point
        cannot be registered this way (`refuse_system_point_in_block`).
        """
        block = getattr(target, "_pyrung_block", None)
        if block is not None:
            addr: int = getattr(target, "_pyrung_block_addr")  # noqa: B009
            refuse_system_point_in_block(self.name, block.name, addr)
            existing = block._mapped_tags.get(addr)
            if existing is not None and existing is not self and existing.name != self.name:
                raise ValueError(
                    f"Slot {block.name}[{addr}] mapping conflict: "
                    f"already mapped to {existing.name!r}, "
                    f"cannot remap to {self.name!r}."
                )
            block._mapped_tags[addr] = self
            block._slot_names_changed += 1
            note_metadata_edit()
            block._tag_cache.pop(addr, None)
            # This is the slot. A text compare's window (`text_window_condition`) and a
            # store of several elements (`_store_block`) use it. The reference is weak, so
            # the mapping alone does not keep the bank alive.
            object.__setattr__(self, "_pyrung_hw_slot", (weakref.ref(block), addr))
        return MappingEntry(source=self, target=target)

    # =========================================================================
    # Arithmetic Operators -> Expression
    # =========================================================================

    def __add__(self, other: Any) -> Any:
        """Create addition expression: Tag + value."""
        from pyrung.core.expression import TagExpr

        return TagExpr(self) + other

    def __radd__(self, other: Any) -> Any:
        """Create addition expression: value + Tag."""
        from pyrung.core.expression import TagExpr

        return other + TagExpr(self)

    def __sub__(self, other: Any) -> Any:
        """Create subtraction expression: Tag - value."""
        from pyrung.core.expression import TagExpr

        return TagExpr(self) - other

    def __rsub__(self, other: Any) -> Any:
        """Create subtraction expression: value - Tag."""
        from pyrung.core.expression import TagExpr

        return other - TagExpr(self)

    def __mul__(self, other: Any) -> Any:
        """Create multiplication expression: Tag * value."""
        from pyrung.core.expression import TagExpr

        return TagExpr(self) * other

    def __rmul__(self, other: Any) -> Any:
        """Create multiplication expression: value * Tag."""
        from pyrung.core.expression import TagExpr

        return other * TagExpr(self)

    def __truediv__(self, other: Any) -> Any:
        """Create division expression: Tag / value."""
        from pyrung.core.expression import TagExpr

        return TagExpr(self) / other

    def __rtruediv__(self, other: Any) -> Any:
        """Create division expression: value / Tag."""
        from pyrung.core.expression import TagExpr

        return other / TagExpr(self)

    def __floordiv__(self, other: Any) -> Any:
        """Create floor division expression: Tag // value."""
        from pyrung.core.expression import TagExpr

        return TagExpr(self) // other

    def __rfloordiv__(self, other: Any) -> Any:
        """Create floor division expression: value // Tag."""
        from pyrung.core.expression import TagExpr

        return other // TagExpr(self)

    def __mod__(self, other: Any) -> Any:
        """Create modulo expression: Tag % value."""
        from pyrung.core.expression import TagExpr

        return TagExpr(self) % other

    def __rmod__(self, other: Any) -> Any:
        """Create modulo expression: value % Tag."""
        from pyrung.core.expression import TagExpr

        return other % TagExpr(self)

    def __pow__(self, other: Any) -> Any:
        """Create power expression: Tag ** value."""
        from pyrung.core.expression import TagExpr

        return TagExpr(self) ** other

    def __rpow__(self, other: Any) -> Any:
        """Create power expression: value ** Tag."""
        from pyrung.core.expression import TagExpr

        return other ** TagExpr(self)

    def __neg__(self) -> Any:
        """Create negation expression: -Tag."""
        from pyrung.core.expression import TagExpr

        return -TagExpr(self)

    def __pos__(self) -> Any:
        """Create positive expression: +Tag."""
        from pyrung.core.expression import TagExpr

        return +TagExpr(self)

    def __abs__(self) -> Any:
        """Create absolute value expression: abs(Tag)."""
        from pyrung.core.expression import TagExpr

        return abs(TagExpr(self))

    # =========================================================================
    # Bitwise Operators -> Expression
    # =========================================================================

    def __and__(self, other: Any) -> Any:
        """Bitwise AND expression: Tag & value."""
        from pyrung.core.condition import Condition as CondBase
        from pyrung.core.expression import TagExpr

        if self.type == TagType.BOOL and isinstance(other, (Tag, CondBase)):
            raise TypeError(
                f"Cannot use '&' to combine conditions. Use And({self.name}, ...) instead."
            )
        return TagExpr(self) & other

    def __rand__(self, other: Any) -> Any:
        """Bitwise AND expression (reverse): value & Tag."""
        from pyrung.core.condition import Condition as CondBase
        from pyrung.core.expression import TagExpr

        if self.type == TagType.BOOL:
            if isinstance(other, (Tag, CondBase)):
                raise TypeError(
                    f"Cannot use '&' to combine conditions. Use And(..., {self.name}) instead."
                )
            if isinstance(other, (int, float)):
                raise TypeError(
                    f"Cannot use bitwise & between {other!r} and Bool tag {self.name!r}. "
                    "This is usually a precedence mistake. "
                    f"Add parentheses, as in (Speed > 50) & {self.name}."
                )

        return other & TagExpr(self)

    def __xor__(self, other: Any) -> Any:
        """Create bitwise XOR expression: Tag ^ value."""
        from pyrung.core.expression import TagExpr

        return TagExpr(self) ^ other

    def __rxor__(self, other: Any) -> Any:
        """Create bitwise XOR expression: value ^ Tag."""
        from pyrung.core.expression import TagExpr

        return other ^ TagExpr(self)

    def __lshift__(self, other: Any) -> Any:
        """Create left shift expression: Tag << value."""
        from pyrung.core.expression import TagExpr

        return TagExpr(self) << other

    def __rlshift__(self, other: Any) -> Any:
        """Create left shift expression: value << Tag."""
        from pyrung.core.expression import TagExpr

        return other << TagExpr(self)

    def __rshift__(self, other: Any) -> Any:
        """Create right shift expression: Tag >> value."""
        from pyrung.core.expression import TagExpr

        return TagExpr(self) >> other

    def __rrshift__(self, other: Any) -> Any:
        """Create right shift expression: value >> Tag."""
        from pyrung.core.expression import TagExpr

        return other >> TagExpr(self)

    def __invert__(self) -> Any:
        """Create a normally-closed condition for BOOL, bitwise invert expression otherwise."""
        if self.type == TagType.BOOL:
            from pyrung.core.condition import NormallyClosedCondition

            cond = NormallyClosedCondition(cast(Any, self))
            cond.source_file, cond.source_line = _capture_source(depth=2)
            return cond

        from pyrung.core.expression import TagExpr

        return ~TagExpr(self)


def _require_active_runner(tag_name: str):
    runner = get_active_runner()
    if runner is None:
        raise RuntimeError(
            f"You can read or write {tag_name}.value only inside a 'with PLC(...) as plc:' block."
        )
    return runner


class LiveTag(Tag):
    """Tag with runner-bound staged value access via `.value`.

    `LiveTag` is the concrete type returned by all IEC constructor functions
    (`Bool`, `Int`, `Dint`, `Real`, `Word`, `Char`) and by block indexing.
    It extends `Tag` with the `.value` property, which provides read/write
    access to the current runner state.

    Note:
        `.value` requires an active runner scope. Access outside
        a ``with PLC(...) as plc:`` block raises `RuntimeError`.
    """


@dataclass(frozen=True)
class ImmediateRef:
    """An I/O tag or range used as CLICK immediate I/O.

    The Click export writes it as an immediate contact or coil.  pyrung's
    simulation and the generated CircuitPython code use the plain tag.
    """

    value: Tag | BlockRange

    def __post_init__(self) -> None:
        from pyrung.core.memory_block import BlockRange

        if not isinstance(self.value, Tag | BlockRange):
            raise TypeError(
                f"ImmediateRef value must be Tag or BlockRange, got {type(self.value).__name__}."
            )

    @property
    def tag(self) -> Tag:
        """Backward-compatible alias for tag-wrapped immediate operands."""
        if isinstance(self.value, Tag):
            return self.value
        raise TypeError("ImmediateRef.tag is only available when value wraps a Tag.")

    def __invert__(self) -> Condition:
        """Create a normally-closed immediate contact condition."""
        from pyrung.core.condition import NormallyClosedCondition

        cond = NormallyClosedCondition(cast(Any, self))
        cond.source_file, cond.source_line = _capture_source(depth=2)
        return cond


def immediate(value: Tag | BlockRange | ImmediateRef) -> ImmediateRef:
    """Wrap a tag or block range as an immediate operand."""
    from pyrung.core.memory_block import BlockRange

    if isinstance(value, ImmediateRef):
        return value
    if isinstance(value, Tag | BlockRange):
        return ImmediateRef(value)
    raise TypeError(
        f"immediate() expects Tag, BlockRange, or ImmediateRef, got {type(value).__name__}."
    )


@dataclass(frozen=True, eq=False)
class InputTag(Tag):
    """Tag representing a physical input channel.

    `InputTag` instances are produced exclusively by indexing an `InputBlock`.
    They add the `.immediate` property for CLICK's immediate I/O.

    `.immediate` semantics by context:

    - **Simulation:** no runtime effect.
    - **Click dialect:** the ladder export writes an immediate contact. Click
      validation checks its placement.
    - **CircuitPython dialect:** no effect. The generated code reads the input
      at the start of the scan, as for a plain tag.

    You cannot create an `InputTag` directly; use `InputBlock[n]` instead.

    Example:
        ```python
        X = InputBlock("X", TagType.BOOL, 1, 16)
        sensor = X[3]          # LiveInputTag
        sensor.immediate       # ImmediateRef: immediate I/O on a CLICK
        ```
    """

    @property
    def immediate(self) -> ImmediateRef:
        """Return an ImmediateRef, which the Click export writes as immediate I/O."""
        return ImmediateRef(self)


def tag_written_from_outside(tag: Tag) -> bool:
    """Return whether something outside the ladder can write *tag*.

    A tag with no ladder writer is a constant only when this is False.  So every check
    that reads "no writer" as "constant" asks this first.  Four kinds of tag count.

    - An ``external`` tag.
    - A physical input.
    - A field feedback (``link=``).  The field sets it, and a harness sets it in a test.
      A ``physical=`` without ``link=`` is only metadata, so it does not count.
    - A system tag the runtime writes, such as a clock or an RTC field.  ``RUNTIME_VALUES``
      in ``core/system_points.py`` lists the values the runtime gives it.
    """
    if tag.external or isinstance(tag, InputTag) or tag.link is not None:
        return True
    # system_points imports this module, so the import waits until a call.
    from pyrung.core.system_points import RUNTIME_VALUES

    return tag.name in RUNTIME_VALUES


@dataclass(frozen=True, eq=False)
class OutputTag(Tag):
    """Tag representing a physical output channel.

    `OutputTag` instances are produced exclusively by indexing an `OutputBlock`.
    They add the `.immediate` property for CLICK's immediate I/O.

    `.immediate` semantics by context:

    - **Simulation:** no runtime effect.
    - **Click dialect:** the ladder export writes an immediate coil. Click
      validation checks its placement.
    - **CircuitPython dialect:** no effect. The generated code writes the output
      at the end of the scan, as for a plain tag.

    You cannot create an `OutputTag` directly; use `OutputBlock[n]` instead.

    Example:
        ```python
        Y = OutputBlock("Y", TagType.BOOL, 1, 16)
        valve = Y[1]           # LiveOutputTag
        valve.immediate        # ImmediateRef: immediate I/O on a CLICK
        ```
    """

    @property
    def immediate(self) -> ImmediateRef:
        """Return an ImmediateRef, which the Click export writes as immediate I/O."""
        return ImmediateRef(self)


class LiveInputTag(LiveTag, InputTag):
    """InputTag with runner-bound staged value access via .value."""


class LiveOutputTag(LiveTag, OutputTag):
    """OutputTag with runner-bound staged value access via .value."""


class _TagTypeBase(LiveTag):
    """Base class for tag type marker constructors."""

    _tag_type: ClassVar[TagType]
    _default_retentive: ClassVar[bool]

    def __init__(
        self,
        name: str | None = None,
        *,
        default: Any = None,
        retentive: bool | None = None,
        comment: str = "",
        comment_extra: str = "",
        choices: type[IntEnum] | ChoiceMap | None = None,
        readonly: bool = False,
        external: bool = False,
        final: bool = False,
        public: bool = False,
        physical: Physical | None = None,
        link: str | None = None,
        min: int | float | None = None,
        max: int | float | None = None,
        uom: str | None = None,
        band: BandMap | None = None,
    ) -> None:
        # __new__ returns LiveTag and bypasses this initializer.
        return None

    def __new__(
        cls,
        name: str | None = None,
        *,
        default: Any = None,
        retentive: bool | None = None,
        comment: str = "",
        comment_extra: str = "",
        choices: type[IntEnum] | ChoiceMap | None = None,
        readonly: bool = False,
        external: bool = False,
        final: bool = False,
        public: bool = False,
        physical: Physical | None = None,
        link: str | None = None,
        min: int | float | None = None,
        max: int | float | None = None,
        uom: str | None = None,
        band: BandMap | None = None,
    ) -> LiveTag:
        import sys

        from pyrung.core._naming import _resolve_name

        name = _resolve_name(cls.__name__, name, sys._getframe(1), stacklevel=3)
        if retentive is None:
            # A CLICK loads an initial value only at an address that is not retentive.
            retentive = cls._default_retentive and default is None
        if not isinstance(name, str):
            raise TypeError(f"{cls.__name__}() name must be a string.")
        if not isinstance(comment, str):
            raise TypeError(f"{cls.__name__}() comment must be a string.")
        if not isinstance(comment_extra, str):
            raise TypeError(f"{cls.__name__}() comment_extra must be a string.")
        normalized_choices = _normalize_choices(
            choices,
            tag_type=cls._tag_type,
            owner=f"{cls.__name__}() choices",
        )
        return LiveTag(
            name,
            cls._tag_type,
            default,
            retentive,
            comment,
            normalized_choices,
            bool(readonly),
            bool(external),
            bool(final),
            bool(public),
            physical,
            link,
            min,
            max,
            uom,
            band,
            comment_extra,
        )


class Bool(_TagTypeBase):
    """Create a BOOL (1-bit boolean) tag.

    Not retentive by default — resets to `False` on power cycle.

    Example:
        ```python
        Button = Bool("Button")
        Light  = Bool("Light", retentive=True)
        ```
    """

    _tag_type = TagType.BOOL
    _default_retentive = False


class Int(_TagTypeBase):
    """Create an INT (16-bit signed integer, −32768 to 32767) tag.

    Retentive unless you give it a default. A tag with a default goes back to it at each
    STOP to RUN. The other numeric types and `Char` follow the same rule.

    Example:
        ```python
        Step     = Int("Step")                   # retentive
        Setpoint = Int("Setpoint", default=70)   # starts at 70 at each STOP to RUN
        Scratch  = Int("Scratch", retentive=False)
        ```
    """

    _tag_type = TagType.INT
    _default_retentive = True


class Dint(_TagTypeBase):
    """Create a DINT (32-bit signed integer, ±2 147 483 647) tag.

    Retentive unless you give it a default. Use for counters or values that exceed INT range.

    Example:
        ```python
        TotalCount = Dint("TotalCount")
        ```
    """

    _tag_type = TagType.DINT
    _default_retentive = True


class Real(_TagTypeBase):
    """Create a REAL (floating-point) tag.

    Retentive unless you give it a default. Use for analog presets and process values.

    pyrung keeps a REAL at Python's 64-bit precision, but a CLICK REAL is a
    32-bit IEEE 754 float. ``16777216.0 + 1`` reads 16777217 in pyrung and
    16777216 on a CLICK. The range is CLICK's float32 range, so a finite value
    never leaves +/-3.4028235E+38. A Math or ``copy`` result past that range
    is +/-Inf, as a CLICK stores it (``math()`` also sets
    ``system.fault.out_of_range``). A default or literal must be finite and in
    range. A patch or force may be +/-Inf or NaN, but never a finite value past
    the range.

    Example:
        ```python
        Temperature = Real("Temperature")
        FlowRate    = Real("FlowRate", retentive=False)
        ```
    """

    _tag_type = TagType.REAL
    _default_retentive = True


class Word(_TagTypeBase):
    """Create a WORD (16-bit unsigned integer, 0x0000–0xFFFF) tag.

    Retentive unless you give it a default. Use for bit-packed status registers or hex values.
    In the Click dialect, `Hex` is an alias for `Word`.

    Example:
        ```python
        StatusWord = Word("StatusWord")
        ```
    """

    _tag_type = TagType.WORD
    _default_retentive = True


class Char(_TagTypeBase):
    """Create a CHAR tag.  It holds one byte, shown as its Windows-1252 character.

    Retentive unless you give it a default. Use for single-character text values.
    For multi-character strings, use a `Block` of `CHAR` tags.
    In the Click dialect, `Txt` is an alias for `Char`.

    Example:
        ```python
        ModeChar = Char("ModeChar")
        ```
    """

    _tag_type = TagType.CHAR
    _default_retentive = True
