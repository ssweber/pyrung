"""Automatically generated module split."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, assert_never

from pyrung.core.copy_converters import CopyConverter, _hex_option, to_text
from pyrung.core.memory_block import (
    PastBankError,
    _element_name,
    _store_block,
)
from pyrung.core.storage import (
    check_real_literal,
    check_real_value,
    computed_real,
    float32,
    saved_real,
    store_value,
)
from pyrung.core.tag import Tag, TagType

from .base import Instruction, OneShotMixin
from .conversions import (
    _NUMBER_TYPES,
    BINARY_BITS,
    BINARY_VALUE,
    LITERAL,
    _as_single_ascii_char,
    _ascii_char_from_code,
    _binary_bits_into,
    _copy_clamps,
    _render_text_from_numeric,
    _store_copy_value_to_tag_type,
    _store_numeric_text_digits,
    _text_from_source_value,
    copy_binary_store,
    copy_source_kind,
    copy_store_transform,
)
from .operands import (
    RANGE,
    TAG,
    VALUE,
    ConstArg,
    Dest,
    ExprArg,
    NumberInto,
    Operand,
    PointerArg,
    PointerRangeArg,
    RangeArg,
    Span,
    TagArg,
    TextInto,
    Value,
    check_rules,
    describe,
    parse_value,
)
from .resolvers import (
    _sequential_tags,
    _set_fault_address_error,
    _set_fault_out_of_range,
    _termination_char,
    resolve_source_type_tag_ctx,
)
from .utils import guard_oneshot_execution

if TYPE_CHECKING:
    from pyrung.core.context import ScanContext
    from pyrung.core.memory_block import IndirectExprRef, IndirectRef

_COPY_DEST = TAG.of(arg="target")


def _one_value(parsed: Value | Span) -> Value:
    """Return *parsed*, the source of a Copy or the value of a Fill.

    Each builder refuses a range with its own message before it parses, so *parsed* is
    never a range.
    """
    match parsed:
        case RangeArg() | PointerRangeArg():
            raise AssertionError("the builder refuses a range before it parses")
        case TagArg() | PointerArg() | ConstArg() | ExprArg():
            return parsed
        case _:
            assert_never(parsed)


def _read(source: Value, ctx: ScanContext) -> Any:
    """Return the value that *source* reads on this scan."""
    match source:
        case TagArg(tag=tag):
            return ctx.get_tag(tag.name, tag.default)
        case PointerArg(ref=ref):
            try:
                element = ref.resolve_ctx(ctx)
            except PastBankError:
                # pyrung has no memory past a bank, so the read returns the type's zero.
                return ref.block._type_default()
            return ctx.get_tag(element.name, element.default)
        case ExprArg(expr=expr):
            return expr.evaluate(ctx)
        case ConstArg(value=value):
            return value
        case _:
            assert_never(source)


def _dest_tag(dest: Dest, ctx: ScanContext) -> Tag:
    """Return the tag that *dest* writes on this scan."""
    match dest:
        case TagArg(tag=tag):
            return tag
        case PointerArg(ref=ref):
            return ref.resolve_ctx(ctx)
        case _:
            assert_never(dest)


def _span_tags(span: Span, ctx: ScanContext) -> list[Tag]:
    """Return the tags that *span* holds on this scan."""
    match span:
        case RangeArg(span=fixed):
            return fixed.tags()
        case PointerRangeArg(span=pointed):
            return pointed.resolve_ctx(ctx).tags()
        case _:
            assert_never(span)


_COPY_TEXT = TextInto(value="source", dest="dest", writes="copy", convert="convert")
_FILL_TEXT = TextInto(value="value", dest="dest", writes="fill")
_BLOCK_COPY_TEXT = TextInto(value="source", dest="dest", writes="blockcopy", convert="convert")
# A refusal from fill() names its destination "the target".
_FILL_ARGS = {"dest": Operand(arg="target")}


def _plain_text_converter(source: Any, dest: Any) -> CopyConverter | None:
    """Return the conversion that a Copy or a Fill with no ``convert=`` makes across text.

    :class:`TextInto` picks the one into a TXT.  A TXT into a number reads its digit, as
    ``to_value`` does, and as CLICK's plain Copy does.  Return ``None`` for any other
    store.  *dest* may also be the range of a Fill.
    """
    from pyrung.core.copy_converters import to_value

    into_text = _COPY_TEXT.converter(source, dest)
    if into_text is not None:
        return into_text
    if (
        copy_source_kind(source) is TagType.CHAR
        and (_range_type(dest) or copy_source_kind(dest)) in _NUMBER_TYPES
    ):
        return to_value
    return None


def _number_text(value: Any, source_tag: Tag | None, converter: CopyConverter) -> str:
    """Return the text that the ``to_text()`` *converter* writes for the number *value*.

    A Copy writes this text from its target on.  A Fill of an integer constant writes it
    into each element of its range, when the text is one character.
    """
    rendered = _render_text_from_numeric(
        value,
        source_tag=source_tag,
        suppress_zero=converter.suppress_zero,
        pad=None,
        exponential=converter.exponential,
        as_word=bool(converter.hex),
    )
    return rendered + _termination_char(converter.termination_code)


def _range_type(value: Any) -> TagType | None:
    """Return the tag type of *value* if it is a range from ``.select()``, or None.

    *value* is an argument as the author passed it.
    """
    parsed = parse_value(value)
    match parsed:
        case RangeArg(span=span) | PointerRangeArg(span=span):
            return span.block.type
        case TagArg() | PointerArg() | ConstArg() | ExprArg():
            return None
        case _:
            assert_never(parsed)


def _is_range(value: Any) -> bool:
    """Return True if *value*, an argument as the author passed it, is a range."""
    return _range_type(value) is not None


def _span_type(span: Span) -> TagType:
    """Return the tag type of the range that *span* holds."""
    match span:
        case RangeArg(span=fixed):
            return fixed.block.type
        case PointerRangeArg(span=pointed):
            return pointed.block.type
        case _:
            assert_never(span)


def _refuse_text_that_stores_no_number(what: str, value: Any, dest_type: Any) -> None:
    """Raise ``ValueError`` for a text constant that a store into *dest_type* cannot read.

    A store of a text constant into a number register reads the text as a number, so
    ``"12"`` stores 12.  Text that is not a number would raise on every scan.
    """
    if not isinstance(value, str) or dest_type not in _NUMBER_TYPES:
        return
    advice = "Write the number without quotes."
    if what == "copy()":
        advice += " To read the digits of a TXT, copy the TXT with convert=to_value."
    storage = copy_store_transform(dest_type, LITERAL)
    if storage is None:
        return
    try:
        store_value(value, storage)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(
            f"{what} of the text {value!r} into a number register ({dest_type.name}) cannot "
            f"store a number. {advice}"
        ) from None


# The target types that the CLICK export accepts for each converter of a single Copy.
# CLICK accepts to_binary into a Dint or a Real only from some sources, and
# ``copy_binary_store`` names them.
_CONVERTER_TARGETS: dict[str, tuple[TagType, ...]] = {
    "text": (TagType.CHAR,),
    "binary": (TagType.CHAR, TagType.DINT, TagType.REAL),
    "value": (TagType.INT, TagType.DINT, TagType.WORD),
    "ascii": (TagType.INT, TagType.DINT, TagType.WORD),
}


def _refuse_converter_into(
    convert: Any, dest: Any, authored: Any, source: Value, authored_source: Any
) -> None:
    """Raise ``ValueError`` for a converter that cannot store into the type of *dest*.

    The CLICK export refuses such a Copy whatever its source.  Without the refusal, most
    such forms would store nothing and set the out-of-range flag.  The message names
    *authored*, the target as the user wrote it, so a TXT range is named whole.

    Also raise for a source that CLICK's Copy dialog offers the converter no option for.
    *source* is the parsed source, and *authored_source* is the source as the user wrote it.
    """
    if not isinstance(convert, CopyConverter):
        return
    allowed = _CONVERTER_TARGETS.get(convert.mode)
    target_type = copy_source_kind(dest)
    if (
        convert.mode == "binary"
        and convert.termination_code is not None
        and isinstance(target_type, TagType)
        and target_type is not TagType.CHAR
    ):
        raise ValueError(
            f"copy() got convert=to_binary(termination_code=...) with {describe(authored)} as "
            "the target. A termination code goes into the next TXT, so it needs a Char "
            "target. Leave termination_code out."
        )
    if (
        convert.mode == "binary"
        and target_type in (TagType.DINT, TagType.REAL)
        and copy_binary_store(source, target_type) is None
    ):
        raise ValueError(
            f"copy() got convert=to_binary with {describe(authored_source)} as the source and "
            f"{describe(authored)} as the target. to_binary stores into a Dint only from a "
            "Real tag or a Real constant, such as 1.5, and into a Real only from a Dint tag or "
            "an integer constant outside -32768..32767. Leave convert out."
        )
    shown = "to_text()" if convert.mode == "text" else f"to_{convert.mode}"
    if allowed is None or not isinstance(target_type, TagType) or target_type in allowed:
        _refuse_converter_from(convert, shown, source, authored_source, authored, target_type)
        if convert.hex:
            _refuse_hex_source(convert, source, authored_source, authored, target_type)
        return
    names = [tag_type.name.capitalize() for tag_type in allowed]
    article = "an" if names[0][0] in "AEIOU" else "a"
    if len(names) == 1:
        kinds, advice = f"{article} {names[0]} tag", f"copy into {article} {names[0]} tag"
    else:
        kinds = f"{article} {', '.join(names[:-1])} or {names[-1]} tag"
        advice = "copy into a tag of one of those types"
    raise ValueError(
        f"copy() got convert={shown} with {describe(authored)} as the target. {shown} stores "
        f"only into {kinds}. Leave convert out, or {advice}."
    )


def _refuse_converter_from(
    convert: CopyConverter,
    shown: str,
    source: Value,
    authored_source: Any,
    authored: Any,
    target_type: Any,
) -> None:
    """Raise ``ValueError`` for a source that CLICK's Copy dialog offers *convert* no option for.

    The target already suits the converter.  ``to_value`` and ``to_ascii`` read a TXT, and
    laddercodec refuses a text constant for them.
    ``to_text()`` and ``to_binary`` write a number into TXT, so a text source has nothing for
    them to convert.  CLICK's dialog also hides Copy Binary from a DF into a TXT, and
    laddercodec refuses a Real constant there too.
    """
    kind = copy_source_kind(source)
    text = kind is TagType.CHAR or (isinstance(source, ConstArg) and isinstance(source.value, str))
    real = kind is TagType.REAL or (
        isinstance(source, ConstArg) and isinstance(source.value, float)
    )
    if convert.mode in ("value", "ascii"):
        if kind is TagType.CHAR:
            return
        reads = "only a Char tag or a Char pointer"
    elif convert.mode in ("text", "binary") and text:
        reads = "a number, not text"
    elif convert.mode == "binary" and real and target_type is TagType.CHAR:
        reads = "no Real tag or Real constant when it writes into Char tags"
    else:
        return
    raise ValueError(
        f"copy() got convert={shown} with {describe(authored_source)} as the source and "
        f"{describe(authored)} as the target. {shown} reads {reads}. Leave convert out, or "
        "use a converter that matches the source and target."
    )


def _refuse_hex_source(
    convert: CopyConverter, source: Value, authored_source: Any, authored: Any, target_type: Any
) -> None:
    """Raise ``ValueError`` for a Copy that ``hex=True`` cannot write.

    ``hex=True`` marks a CLICK hex constant into TXT, which is 16 bits.  A register has no
    such option, because its bank decides the text.
    """
    option = f"hex={convert.hex}"
    shown = f"to_{convert.mode}({option})"
    if target_type is not TagType.CHAR:
        raise ValueError(
            f"copy() got {shown} with {describe(authored)} as the target. {option} stores "
            f"only into a Char tag. Remove {option}."
        )
    value = source.value if isinstance(source, ConstArg) else None
    got = f"copy() got {shown} with {describe(authored_source)} as the source."
    if not isinstance(value, int) or isinstance(value, bool):
        word = " A Word tag is written in hex without it." if convert.mode == "text" else ""
        raise ValueError(
            f"{got} {option} accepts only an integer constant, such as 0xF. Remove {option}.{word}"
        )
    if not 0 <= value <= 0xFFFF:
        raise ValueError(
            f"{got} {option} accepts only an integer constant from 0 to 65535 (0xFFFF)."
        )
    _refuse_short_hex_count(convert.hex, value, got)


def _refuse_short_hex_count(count: bool | int, value: int, got: str) -> None:
    """Raise ``ValueError`` if the digit count *count* is too small for *value*.

    The count is how many hex digits the CLICK export writes, so it must fit every digit.
    """
    needed = len(f"{value:X}")
    if not isinstance(count, bool) and count < needed:
        raise ValueError(
            f"{got} 0x{value:X} has {needed} hex digits, and hex={count} writes only {count}. "
            f"Write hex={needed} or more, or hex=True for the fewest digits."
        )


def _copy_dest(dest: Any) -> Any:
    """Return the register that a Copy into *dest* writes first.

    A Copy has one destination.  For a TXT range from ``.select()``, the Copy starts at
    the range's first TXT and writes on through the block, as the CLICK export's Copy
    into that TXT does.  Any other range is refused.
    """
    parsed = parse_value(dest)
    match parsed:
        case RangeArg(span=span) if span.block.type is TagType.CHAR:
            tags = span.tags()
            if not tags:
                raise ValueError("copy() into an empty range writes nothing. Copy into one TXT.")
            return tags[0]
        case PointerRangeArg(span=span):
            raise TypeError(
                "copy() writes one register, and its destination here is a range with a "
                f"pointer. Copy into one element with a pointer, as in {span.block.name}[Ptr]."
            )
        case RangeArg():
            raise TypeError(
                "copy() writes one register, and its destination here is a range. Use fill() "
                "to write one value into a range, or blockcopy() to copy a range."
            )
        case TagArg() | PointerArg() | ConstArg() | ExprArg():
            return dest
        case _:
            assert_never(parsed)


def _block_copy_dest(source: Span, dest: Any) -> Any:
    """Return the range that a Block Copy from *source* into *dest* writes.

    CLICK's Block Copy takes only the first destination address and writes one element
    for each source element.  So a single tag as *dest* becomes that range of its block.
    *dest* is the argument as the author passed it.
    """
    parsed = parse_value(dest)
    match parsed:
        case RangeArg() | PointerRangeArg():
            return dest
        case TagArg(tag=target):
            pass
        case PointerArg() | ConstArg() | ExprArg():
            raise TypeError(
                "blockcopy() writes a range. Pass the destination as a range from .select()."
            )
        case _:
            assert_never(parsed)
    match source:
        case RangeArg(span=span):
            count = len(span)
        case PointerRangeArg():
            raise TypeError(
                f"blockcopy() into {target.name} reads a range with a pointer, so pyrung cannot "
                "tell where the destination ends. Pass the destination as a range from "
                ".select()."
            )
        case _:
            assert_never(source)
    found = _store_block(target)
    if found is None:
        raise TypeError(
            f"blockcopy() into {target.name} needs the block that holds {target.name}. Pass "
            "the destination as a range from .select()."
        )
    block, addr = found
    size = block.end - block.start + 1
    if count > size:
        raise ValueError(
            f"blockcopy() into {target.name} copies {count} elements, and its block holds "
            f"only {size}."
        )
    end = addr + count - 1
    if end > block.end:
        raise ValueError(
            f"blockcopy() into {target.name} copies {count} elements, which run past "
            f"{_element_name(block, block.end)} at the end of its block. Start it at "
            f"{_element_name(block, block.end - count + 1)} or lower."
        )
    return block.select(addr, end)


def _source_past_end_keeps(source: Value, ctx: ScanContext) -> bool:
    """Return True for a pointer *source* past the end of a bank whose Copy then writes nothing.

    CLICK leaves the destination of a Copy from past DS, DH, DF or TXT, with no flag
    (``Block._past_end_keeps``); past any other bank the read is the type's zero.
    """
    if not isinstance(source, PointerArg) or not source.block._past_end_keeps:
        return False
    try:
        source.ref.resolve_ctx(ctx)
    except PastBankError:
        return True
    except (IndexError, TypeError):
        return False
    return False


class CopyInstruction(OneShotMixin, Instruction):
    """Copy a single value from source to destination (CPY/MOV).

    Source may be a literal value, `Tag`, `IndirectRef`, `IndirectExprRef`, or
    a string literal.  Destination may be a `Tag` or `IndirectRef`.  The builder parses
    both, so ``source`` holds a ``Value`` and ``dest`` a ``Dest``
    (:mod:`pyrung.core.instruction.operands`).

    Pass ``convert=`` to enable text/numeric conversion (see
    :mod:`pyrung.core.copy_converters`).  With none, a number register or a number
    constant into a CHAR writes its text (``to_text()``).  A CHAR into a number reads its
    digit (``to_value``).  CLICK's plain Copy does the same.  ``convert`` holds the
    converter that runs, and ``authored_convert`` holds the one that was written.

    **Clamping semantics:** Out-of-range values are clamped to the
    destination type's min/max (e.g. copying 40 000 into an INT tag produces
    32 767) and the out-of-range flag (``system.fault.out_of_range``, CLICK's
    SC43) is set.  +/-Inf into an INT clamps the same way, and NaN stores 0 with
    no flag.  A REAL into a DINT clamps with no flag, and a NaN stores
    -2147483648.  A CLICK was read doing both for a Copy of a DF into a DD.
    This differs from `CalcInstruction`, which wraps.  A WORD
    into an INT keeps its bits (0xFFFF is -1); into a WORD a constant keeps its
    low 16 bits, and a DINT or REAL clamps past 65535 and below 0 keeps its low
    16 bits, with no flag (see ``copy_store_transform``).

    **Pointer errors:** A pointer below its bank sets the address-error fault
    flag and skips the copy. A pointer past its bank raises no flag: a
    destination there drops the write, and a source there reads as 0, or, past a
    bank marked ``_past_end_keeps`` (CLICK's DS, DH, DF and TXT), leaves the
    destination as it was.  A text or its digits written over several elements
    writes the ones the destination's block holds and drops the rest, with no flag.

    **Fault flags:** A copy clears the out-of-range and address-error flags as it
    starts, before it reads its source, and sets each it raises.  A one-shot copy
    that does not fire leaves them.

    Args:
        source: Value to copy from.
        dest: Tag or indirect reference to copy into.
        convert: Optional :class:`CopyConverter` for text/numeric conversion.
        oneshot: When True, execute only on the rung's rising edge (once per
            False→True transition). Default False.
    """

    _reads = ("source",)
    _writes = ("dest",)
    _call_operands = (("source", "source"), ("target", "dest"))
    _call_keywords = ("convert", "oneshot")
    _fault_writes = ("fault.address_error", "fault.out_of_range")
    _fault_follows = _fault_writes
    _conditions = ()
    _structural_fields = ("convert",)
    _operands = {"source": VALUE, "dest": _COPY_DEST}
    _operand_rules = (NumberInto(value="source", dest="dest"),)

    def __init__(
        self,
        source: Tag | IndirectRef | IndirectExprRef | str | Any,
        dest: Tag | IndirectRef | IndirectExprRef,
        *,
        convert: CopyConverter | None = None,
        oneshot: bool = False,
    ):
        OneShotMixin.__init__(self, oneshot)
        if source is None:
            raise TypeError("copy() needs a source: a tag, a pointer or a constant.")
        if _is_range(source):
            raise TypeError("copy() reads one value. Use blockcopy() to copy a range.")
        authored_dest = dest
        dest = _copy_dest(dest)
        # TextInto refuses a source that is not text into a Char tag, such as a Bool or an
        # expression, before a check below names a different fault.
        check_rules(
            {"dest": _COPY_DEST},
            (_COPY_TEXT,),
            "copy()",
            {"source": source, "dest": authored_dest, "convert": convert},
        )
        check_real_literal(source, dest, "copy() source")
        if convert is None:
            _refuse_text_that_stores_no_number("copy()", source, copy_source_kind(dest))
        self.source: Value = _one_value(VALUE.parse("copy()", "source", source))
        self.dest: Dest = _COPY_DEST.parse("copy()", "target", dest)
        check_rules(self._operands, self._operand_rules, "copy()", {"source": source, "dest": dest})
        _refuse_converter_into(convert, dest, authored_dest, self.source, source)
        self.authored_convert = convert
        self.convert = convert if convert is not None else _plain_text_converter(source, dest)

    @property
    def target(self) -> Dest:
        return self.dest

    @guard_oneshot_execution
    def execute(self, ctx: ScanContext, enabled: bool) -> None:
        resolved_target: Tag | None
        try:
            resolved_target = _dest_tag(self.dest, ctx)
        except PastBankError:
            # The write is dropped with no flag.  The source is still read.
            resolved_target = None
        except (IndexError, TypeError):
            # Only a pointer raises.  It points below its bank, or its index is not a number.
            _set_fault_address_error(ctx)
            return

        convert = self.convert
        if convert is not None:
            if resolved_target is not None and not _source_past_end_keeps(self.source, ctx):
                self._execute_converter_copy(ctx, resolved_target, convert)
            return

        if _source_past_end_keeps(self.source, ctx):
            return
        try:
            value = _read(self.source, ctx)
        except IndexError:
            _set_fault_address_error(ctx)
            return
        except TypeError:
            if isinstance(self.source, PointerArg):
                _set_fault_address_error(ctx)
                return
            raise

        if resolved_target is None:
            return
        if resolved_target.type.name == "REAL" and isinstance(self.source, ExprArg):
            value = computed_real(value)

        # String literal fan-out: "00026" → sequential CHAR tags, as many as the block holds
        from pyrung.core.tag import TagType

        if isinstance(value, str) and len(value) > 1 and resolved_target.type == TagType.CHAR:
            try:
                chars = [_as_single_ascii_char(ch) for ch in value]
                targets = _sequential_tags(resolved_target, len(chars))
                updates = {t.name: ch for t, ch in zip(targets, chars, strict=False)}
            except (TypeError, ValueError):
                _set_fault_out_of_range(ctx)
                return
            ctx.set_tags(updates)
            return

        self._store_value(ctx, value, resolved_target)

    def _store_value(self, ctx: ScanContext, value: Any, resolved_target: Tag) -> None:
        source = copy_source_kind(self.source)
        stored = _store_copy_value_to_tag_type(value, resolved_target, source)
        ctx.set_tag(resolved_target.name, stored)
        if _copy_clamps(value, resolved_target, source):
            _set_fault_out_of_range(ctx)

    def _execute_converter_copy(
        self, ctx: ScanContext, resolved_target: Tag, converter: CopyConverter
    ) -> None:
        mode = converter.mode
        if mode in {"value", "ascii"}:
            self._copy_text_to_numeric(ctx, resolved_target, converter, mode=mode)
            return
        if mode == "text":
            self._copy_numeric_to_text(ctx, resolved_target, converter)
            return
        if mode == "binary":
            self._copy_binary(ctx, resolved_target, converter)
            return
        _set_fault_out_of_range(ctx)

    def _copy_text_to_numeric(
        self,
        ctx: ScanContext,
        resolved_target: Tag,
        converter: CopyConverter,
        *,
        mode: str,
    ) -> None:
        try:
            source_value = _read(self.source, ctx)
        except IndexError:
            _set_fault_address_error(ctx)
            return
        except TypeError:
            if isinstance(self.source, PointerArg):
                _set_fault_address_error(ctx)
            else:
                _set_fault_out_of_range(ctx)
            return
        except ValueError:
            _set_fault_out_of_range(ctx)
            return

        try:
            text = _text_from_source_value(source_value)
            targets = _sequential_tags(resolved_target, len(text))
            updates = _store_numeric_text_digits(text, targets, mode=mode)
        except (TypeError, ValueError):
            _set_fault_out_of_range(ctx)
            return
        ctx.set_tags(updates)

    def _copy_numeric_to_text(
        self, ctx: ScanContext, resolved_target: Tag, converter: CopyConverter
    ) -> None:
        if resolved_target.type != TagType.CHAR:
            _set_fault_out_of_range(ctx)
            return

        source = self.source
        source_tag: Tag | None = None
        try:
            match source:
                case TagArg(tag=tag):
                    source_tag = tag
                case PointerArg(ref=ref):
                    source_tag = resolve_source_type_tag_ctx(ref, ctx)
                case ConstArg() | ExprArg():
                    pass
                case _:
                    assert_never(source)
            value = _read(source, ctx)
        except IndexError:
            _set_fault_address_error(ctx)
            return
        except TypeError:
            if isinstance(source, PointerArg):
                _set_fault_address_error(ctx)
            else:
                _set_fault_out_of_range(ctx)
            return
        except ValueError:
            _set_fault_out_of_range(ctx)
            return

        try:
            rendered = _number_text(value, source_tag, converter)
            chars = [_as_single_ascii_char(char) for char in rendered]
            targets = _sequential_tags(resolved_target, len(chars))
            updates = {target.name: char for target, char in zip(targets, chars, strict=False)}
        except (TypeError, ValueError, OverflowError):
            _set_fault_out_of_range(ctx)
            return

        ctx.set_tags(updates)

    def _copy_binary(
        self, ctx: ScanContext, resolved_target: Tag, converter: CopyConverter
    ) -> None:
        store = copy_binary_store(self.source, resolved_target.type)
        if store == BINARY_VALUE:
            self._store_value(ctx, _read(self.source, ctx), resolved_target)
            return
        if store == BINARY_BITS:
            try:
                stored = _binary_bits_into(_read(self.source, ctx), resolved_target.type)
            except IndexError:
                _set_fault_address_error(ctx)
                return
            except TypeError:
                if isinstance(self.source, PointerArg):
                    _set_fault_address_error(ctx)
                else:
                    _set_fault_out_of_range(ctx)
                return
            except (ValueError, OverflowError):
                _set_fault_out_of_range(ctx)
                return
            ctx.set_tag(resolved_target.name, stored)
            return
        if resolved_target.type != TagType.CHAR:
            _set_fault_out_of_range(ctx)
            return

        try:
            value = int(_read(self.source, ctx))
        except IndexError:
            _set_fault_address_error(ctx)
            return
        except TypeError:
            if isinstance(self.source, PointerArg):
                _set_fault_address_error(ctx)
            else:
                _set_fault_out_of_range(ctx)
            return
        except (ValueError, OverflowError):
            # int() raises ValueError for NaN and OverflowError for +/-Inf.
            _set_fault_out_of_range(ctx)
            return

        try:
            char = _ascii_char_from_code(value & 0xFF)
        except ValueError:
            _set_fault_out_of_range(ctx)
            return

        if converter.termination_code is None:
            ctx.set_tag(resolved_target.name, char)
            return
        # A CLICK was observed to write the low byte, then the code into the next TXT,
        # with no flag even when the value is past one byte.
        chars = [char, _termination_char(converter.termination_code)]
        try:
            # A Char in no block has no next TXT. CompiledPLC and CircuitPython flag it too.
            targets = _sequential_tags(resolved_target, len(chars))
        except ValueError:
            _set_fault_out_of_range(ctx)
            return
        ctx.set_tags({target.name: c for target, c in zip(targets, chars, strict=False)})


class BlockCopyInstruction(OneShotMixin, Instruction):
    """Block copy instruction.

    Copies values from a source BlockRange to a destination BlockRange.
    Both ranges must have the same length.

    Source and dest can be BlockRange or IndirectBlockRange (resolved at scan time).

    Pass ``convert=to_value`` or ``convert=to_ascii`` for text→numeric block
    conversion (Click PLC Block Copy Option 4).  Only ``value`` and ``ascii``
    modes are supported for block copy.  With none, a TXT range into a number range
    runs ``to_value``, as a plain ``copy()`` does.  ``convert`` holds the converter
    that runs, and ``authored_convert`` holds the one that was written.

    A single tag as *dest* is the first address of the destination.  The Block Copy
    writes one element of its block for each source element, as CLICK's does.  ``dest``
    holds that range, and ``authored_dest`` holds the tag that was written.

    The builder parses both ranges, so ``source`` and ``dest`` each hold a ``Span``
    (:mod:`pyrung.core.instruction.operands`).
    """

    _reads = ("source",)
    _writes = ("dest",)
    _call_operands = (("source", "source"), ("dest", "dest"))
    _call_keywords = ("convert", "oneshot")
    _fault_writes = ("fault.address_error", "fault.out_of_range")
    _fault_follows = _fault_writes
    _conditions = ()
    _structural_fields = ("convert",)

    def __init__(
        self,
        source: Any,
        dest: Any,
        *,
        convert: CopyConverter | None = None,
        oneshot: bool = False,
    ):
        if convert is not None and convert.mode not in {"value", "ascii"}:
            raise ValueError(
                "blockcopy() accepts only the to_value and to_ascii converters, "
                f"got to_{convert.mode}."
            )
        OneShotMixin.__init__(self, oneshot)
        if not _is_range(source):
            raise TypeError(
                "blockcopy() reads a range from .select(). Use copy() to copy one value, "
                "or fill() to write one value into a range."
            )
        authored_dest = dest
        self.source: Span = RANGE.parse("blockcopy()", "source", source)
        dest = _block_copy_dest(self.source, dest)
        self.dest: Span = RANGE.parse("blockcopy()", "dest", dest)
        self.authored_dest: Value | Span = parse_value(authored_dest)
        match self.source, self.dest:
            case RangeArg(span=fixed_source), RangeArg(span=fixed_dest):
                # len() counts what execute() copies: the fields of a named_array, not its gaps.
                source_count, dest_count = len(fixed_source), len(fixed_dest)
                if source_count != dest_count:
                    raise ValueError(
                        "blockcopy() needs ranges of the same length. The source has "
                        f"{source_count} tags, and the destination has {dest_count}."
                    )
            case _:
                # The scan checks the length of a range with pointers.
                pass
        check_rules(
            {},
            (_BLOCK_COPY_TEXT,),
            "blockcopy()",
            {"source": source, "dest": dest, "convert": convert},
        )
        self.authored_convert = convert
        if convert is None and _span_type(self.source) is TagType.CHAR:
            if _span_type(self.dest) in _NUMBER_TYPES:
                from pyrung.core.copy_converters import to_value

                convert = to_value
        self.convert = convert

    @guard_oneshot_execution
    def execute(self, ctx: ScanContext, enabled: bool) -> None:
        try:
            dst_tags = _span_tags(self.dest, ctx)
        except IndexError:
            _set_fault_address_error(ctx)
            return

        if self.convert is not None:
            self._execute_converter_block_copy(ctx, self.convert, dst_tags)
            return

        try:
            src_tags = _span_tags(self.source, ctx)
        except IndexError:
            _set_fault_address_error(ctx)
            return

        if len(src_tags) != len(dst_tags):
            raise ValueError(
                "blockcopy() needs ranges of the same length. "
                f"The source has {len(src_tags)} tags, and the destination has {len(dst_tags)}."
            )

        updates = {}
        for src_tag, dst_tag in zip(src_tags, dst_tags, strict=True):
            value = ctx.get_tag(src_tag.name, src_tag.default)
            updates[dst_tag.name] = _store_copy_value_to_tag_type(value, dst_tag, src_tag.type)
            if _copy_clamps(value, dst_tag, src_tag.type):
                _set_fault_out_of_range(ctx)
        ctx.set_tags(updates)

    def _execute_converter_block_copy(
        self, ctx: ScanContext, converter: CopyConverter, dst_tags: list[Tag]
    ) -> None:
        try:
            src_tags = _span_tags(self.source, ctx)
        except IndexError:
            _set_fault_address_error(ctx)
            return
        if len(src_tags) != len(dst_tags):
            raise ValueError(
                "blockcopy() needs ranges of the same length. "
                f"The source has {len(src_tags)} tags, and the destination has {len(dst_tags)}."
            )

        # A character that does not convert leaves its own element unchanged and faults.
        # The other characters are written (CLICK: "1A2" over 99s is 1, 99, 2).
        updates = {}
        for src_tag, dst_tag in zip(src_tags, dst_tags, strict=True):
            try:
                char = _as_single_ascii_char(ctx.get_tag(src_tag.name, src_tag.default))
                updates[dst_tag.name] = _store_numeric_text_digits(
                    char, [dst_tag], mode=converter.mode
                )[dst_tag.name]
            except (IndexError, TypeError, ValueError, OverflowError):
                _set_fault_out_of_range(ctx)
        ctx.set_tags(updates)


def _refuse_hex_fill(value: Any, dest_type: Any, count: bool | int) -> None:
    """Raise ``ValueError`` for a ``fill(..., hex=True)`` that CLICK has no Fill for.

    CLICK's Fill into TXT takes a hex constant of one digit, such as ``Fh``.  It reads
    ``Eh`` as the real 0.0.  laddercodec refuses ``0Fh`` there, so a count above 1 is
    refused too.
    """
    got = f"fill() got hex={count} with {describe(value)} as the value."
    if not isinstance(count, bool) and count > 1:
        raise ValueError(
            f"{got} CLICK's Fill into TXT takes one hex digit, such as Fh. "
            "Write hex=True, or use copy() to write more digits."
        )
    if dest_type is not TagType.CHAR:
        raise ValueError(f"{got} hex={count} fills only Char tags. Remove hex={count}.")
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 0xF:
        raise ValueError(
            f"{got} hex={count} accepts only one hex digit, an integer constant from 0 to 0xF. "
            "To write more than one character, use copy()."
        )
    if value == 0xE:
        raise ValueError(
            f'{got} CLICK\'s Fill reads Eh as the real 0.0. Write fill("E", ...) to fill "E".'
        )


def fill_real_text(value: float) -> str:
    """Return the text that a CLICK's Fill writes for the real constant *value*.

    A CLICK was observed to store the constant as a 32-bit float and write it with 7
    digits after the point. So 123.456 is "123.4560013".
    """
    single = float32(value)
    assert single is not None, "the builder refuses a real past the REAL range"
    return f"{single:.7f}"


def fill_real_writes(dest: list[Tag], text: str) -> tuple[tuple[Tag, str], ...]:
    """Return each TXT that a Fill of a real's *text* into the TXTs *dest* changes, with its character.

    A CLICK writes the whole text at each TXT of the range in turn, first to last. Each
    write covers part of the one before. So each TXT but the last keeps the text's first
    character, and the whole text starts at the last TXT. pyrung drops the characters
    past the end of the block.
    """
    tail = _sequential_tags(dest[-1], len(text))
    return (
        *((tag, text[0]) for tag in dest[:-1]),
        *zip(tail, text, strict=False),
    )


def _saved_fill_real(value: Any, dest: Span, authored: Any) -> float:
    """Return the real that a Fill of *value* into a TXT range holds, or raise ``ValueError``.

    The result is the constant the export writes, so the run and the export agree.
    CLICK's Fill takes a fixed range of two or more TXTs. It refuses one TXT (OBJ-012),
    and it has no range set by a pointer. *authored* is the range as the author wrote it.
    """
    got = f"fill() got the real {value!r} and {describe(authored)} as the target."
    if not isinstance(dest, RangeArg):
        raise ValueError(
            f"{got} A Fill of a real into Char tags needs a fixed range, such as txt.select(1, 4)."
        )
    if len(dest.span.tags()) < 2:
        raise ValueError(
            f"{got} CLICK's Fill refuses a range of one TXT (OBJ-012). Fill two or more, or "
            "copy() the real into the TXT with convert=to_text()."
        )
    check_real_value(value, "fill() value")
    saved = saved_real(value)
    assert saved is not None, "check_real_value() refuses a real that CLICK cannot hold"
    return saved


class FillInstruction(OneShotMixin, Instruction):
    """Fill instruction.

    Writes a constant value to every element in a destination BlockRange.

    Value can be a literal, Tag, or Expression (resolved once, written to all).
    Dest can be BlockRange or IndirectBlockRange (resolved at scan time).  The builder
    parses both, so ``value`` holds a ``Value`` and ``dest`` a ``Span``
    (:mod:`pyrung.core.instruction.operands`).

    An integer constant into a TXT range writes its text, as a plain ``copy()`` into one TXT
    does.  ``convert`` holds that ``to_text()`` converter, and is ``None`` for any other
    Fill.  The builder stores True and False there as 1 and 0.  It refuses a Bool tag, a
    number register or an expression there.  Text of more than one character sets the
    out-of-range flag and writes nothing.

    With ``hex=True``, the value is a CLICK hex constant of one digit, such as ``Fh``, and
    each TXT gets that digit.  ``convert`` then holds ``to_text()`` with the same ``hex``.
    ``hex=1`` is the same as ``hex=True`` here.

    A real constant into a TXT range runs as a CLICK runs it.  ``real_text`` holds the
    text it writes, such as "1.5000000", and is ``None`` for any other Fill.
    :meth:`real_writes` gives each TXT it changes, and those TXTs run past the end of the
    range.
    """

    _reads = ("value",)
    _writes = ("dest",)
    _call_operands = (("value", "value"), ("dest", "dest"))
    _call_keywords = ("hex", "oneshot")
    _fault_writes = ("fault.address_error", "fault.out_of_range")
    _fault_follows = _fault_writes
    _conditions = ()
    _structural_fields = ()
    _operands = {"value": VALUE}
    _operand_rules = (NumberInto(value="value", dest="dest"),)

    def __init__(self, value: Any, dest: Any, *, oneshot: bool = False, hex: bool | int = False):
        OneShotMixin.__init__(self, oneshot)
        if not _is_range(dest):
            raise TypeError(
                "fill() writes a range. Pass the destination as a range from .select(), "
                "or use copy() to write one register."
            )
        self.dest: Span = RANGE.parse("fill()", "dest", dest)
        if value is None:
            raise TypeError("fill() needs a value: a tag, a pointer or a constant.")
        if _is_range(value):
            raise TypeError("fill() writes one value. Use blockcopy() to copy a range.")
        dest_type = _span_type(self.dest)
        self.hex = _hex_option(hex, "fill()")
        self.real_text: str | None = None
        if dest_type is TagType.CHAR and isinstance(value, float) and not self.hex:
            saved = _saved_fill_real(value, self.dest, dest)
            self.real_text = fill_real_text(saved)
            self.value = _one_value(VALUE.parse("fill()", "value", saved))
            self.convert = None
            return
        if self.hex:
            # A hex digit such as 0xF writes one character, so the checks of a decimal
            # number into TXT below do not apply.
            _refuse_hex_fill(value, dest_type, self.hex)
            self.value = _one_value(VALUE.parse("fill()", "value", value))
            self.convert = to_text(hex=self.hex)
            return
        if dest_type is TagType.CHAR and isinstance(value, bool):
            # The export writes True as 1, and a CLICK fills the digit "1".
            value = int(value)
        check_rules(_FILL_ARGS, (_FILL_TEXT,), "fill()", {"value": value, "dest": dest})
        if copy_source_kind(value) is TagType.CHAR and dest_type in _NUMBER_TYPES:
            raise TypeError(
                "fill() cannot write a TXT into a number register. Copy the TXT into a "
                "number register with copy(..., convert=to_value), then fill() from that "
                "register."
            )
        _refuse_text_that_stores_no_number("fill()", value, dest_type)
        check_real_literal(value, dest, "fill() value")
        self.value: Value = _one_value(VALUE.parse("fill()", "value", value))
        check_rules(self._operands, self._operand_rules, "fill()", {"value": value, "dest": dest})
        self.convert = _plain_text_converter(value, dest)

    def real_writes(self) -> tuple[tuple[Tag, str], ...] | None:
        """Return each TXT that a Fill of a real changes, with its character, or ``None``.

        The tags come from the blocks each time, because a later ``map_to`` can change
        which tag holds an address past the range.
        """
        if self.real_text is None or not isinstance(self.dest, RangeArg):
            return None
        return fill_real_writes(self.dest.span.tags(), self.real_text)

    @guard_oneshot_execution
    def execute(self, ctx: ScanContext, enabled: bool) -> None:
        real_writes = self.real_writes()
        if real_writes is not None:
            ctx.set_tags({tag.name: char for tag, char in real_writes})
            return
        try:
            dst_tags = _span_tags(self.dest, ctx)
            value = _read(self.value, ctx)
        except IndexError:
            _set_fault_address_error(ctx)
            return
        if self.convert is not None:
            try:
                char = _as_single_ascii_char(_number_text(value, None, self.convert))
            except (TypeError, ValueError, OverflowError):
                _set_fault_out_of_range(ctx)
                return
            ctx.set_tags({dst_tag.name: char for dst_tag in dst_tags})
            return
        if dst_tags and dst_tags[0].type.name == "REAL" and isinstance(self.value, ExprArg):
            value = computed_real(value)

        source = copy_source_kind(self.value)
        updates = {}
        for dst_tag in dst_tags:
            if dst_tag.type.name == "CHAR" and isinstance(value, str):
                updates[dst_tag.name] = _as_single_ascii_char(value)
            else:
                updates[dst_tag.name] = _store_copy_value_to_tag_type(value, dst_tag, source)
        ctx.set_tags(updates)
        if dst_tags and _copy_clamps(value, dst_tags[0], source):
            _set_fault_out_of_range(ctx)
