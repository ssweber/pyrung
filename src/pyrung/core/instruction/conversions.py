"""Automatically generated module split."""

from __future__ import annotations

import math
import re
import struct
from typing import Any

from pyrung.core.storage import (
    StoreTransform,
    byte_to_char,
    char_to_byte,
    holds_char,
    real_in_range,
    store_char,
    store_real,
    store_value,
)
from pyrung.core.tag import Tag, TagType

from .operands import ConstArg, ExprArg, PointerArg, TagArg

_DINT_MIN = -2147483648


_DINT_MAX = 2147483647


_INT_MIN = -32768


_INT_MAX = 32767


#: A store's source that is a constant written in the instruction (``copy(70000, Word)``).
LITERAL = "literal"

#: The text a pack_text into a REAL reads as a number.
_REAL_TEXT = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")

_NUMBER_TYPES = frozenset({TagType.INT, TagType.DINT, TagType.WORD, TagType.REAL})


def copy_source_kind(source: Any) -> Any:
    """Return what a Copy, Block copy or Fill store depends on in its *source* operand.

    The result is the source's ``TagType`` for a tag or a pointer, and :data:`LITERAL` for
    a constant.  It is ``None`` for anything else, such as an expression.  An expression
    stores as a register does.  *source* is a parsed operand of a Copy or a Fill, or the
    raw operand of another instruction.
    """
    from pyrung.core.memory_block import IndirectExprRef, IndirectRef
    from pyrung.core.tag import ImmediateRef

    match source:
        case TagArg(tag=tag):
            return tag.type
        case PointerArg():
            return source.block.type
        case ConstArg(value=value):
            return LITERAL if isinstance(value, (bool, int, float, str)) else None
        case ExprArg():
            return None
    if isinstance(source, ImmediateRef):
        source = source.value
    if isinstance(source, Tag):
        return source.type
    if isinstance(source, (IndirectRef, IndirectExprRef)):
        return source.block.type
    if isinstance(source, (bool, int, float, str)):
        return LITERAL
    return None


def copy_store_transform(tag_type: Any, source: Any = None) -> StoreTransform | None:
    """Return the destination conversion that copy, blockcopy and fill use.

    *source* is :func:`copy_source_kind` of the source.  ``None`` means the source is
    not known, or the store is not a Copy, such as a patch or a receive.  ``None`` keeps
    the plain store, where a Word wraps.  From a known source, CLICK's rules apply:

    - Into a Word, a constant keeps its low 16 bits (70000 is 4464).  From a DINT or
      a REAL, past 65535 it clamps and below 0 keeps the low 16 bits (``"word"``).
    - Into an Int, a Word keeps its bits (0xFFFF is -1); anything else clamps.
    - Into a DINT, a REAL clamps, and a NaN stores -2147483648.

    A bit is truthy from any source (CLICK's editor refuses a number into a bit).
    """
    from pyrung.core.tag import TagType

    if tag_type is TagType.INT:
        if source is TagType.WORD:
            return StoreTransform("wrap", _INT_MIN, _INT_MAX)
        return StoreTransform("clamp", _INT_MIN, _INT_MAX)
    if tag_type is TagType.DINT:
        if source is TagType.REAL:
            return StoreTransform("clamp", _DINT_MIN, _DINT_MAX, nan=_DINT_MIN)
        return StoreTransform("clamp", _DINT_MIN, _DINT_MAX)
    if tag_type is TagType.WORD:
        if source in (TagType.DINT, TagType.REAL):
            return StoreTransform("word", 0, 0xFFFF)
        return StoreTransform("wrap", 0, 0xFFFF)
    if tag_type is TagType.REAL:
        return StoreTransform("real")
    if tag_type is TagType.BOOL:
        return StoreTransform("bool")
    if tag_type is TagType.CHAR:
        return StoreTransform("char")
    return None


def calc_store_transform(tag_type: Any, mode: str = "decimal") -> StoreTransform | None:
    """Destination conversion used by Math and packing result stores."""
    from pyrung.core.tag import TagType

    if mode == "hex" and tag_type in {TagType.INT, TagType.DINT, TagType.WORD}:
        return StoreTransform("wrap", 0, 0xFFFF)
    if tag_type is TagType.INT:
        return StoreTransform("wrap", _INT_MIN, _INT_MAX)
    if tag_type is TagType.DINT:
        return StoreTransform("wrap", _DINT_MIN, _DINT_MAX)
    if tag_type is TagType.WORD:
        return StoreTransform("wrap", 0, 0xFFFF)
    if tag_type is TagType.REAL:
        return StoreTransform("real")
    if tag_type is TagType.BOOL:
        return StoreTransform("bool")
    if tag_type is TagType.CHAR:
        return StoreTransform("char")
    return None


def _clamp_dint(value: int) -> int:
    """Clamp integer to DINT (32-bit signed) range."""
    return max(_DINT_MIN, min(_DINT_MAX, value))


def _int_to_float_bits(n: int) -> float:
    """Reinterpret a 32-bit unsigned integer bit pattern as IEEE 754 float."""
    return struct.unpack("<f", struct.pack("<I", int(n) & 0xFFFFFFFF))[0]


def _float_to_int_bits(f: float) -> int:
    """Reinterpret an IEEE 754 float bit pattern as 32-bit unsigned integer.

    A NaN keeps its bits.  A CLICK's Unpack Copy gives the bits that a client wrote, and
    a NaN that a Math computes holds 0xFFFFFFFF (``storage.CLICK_NAN``).
    """
    return struct.unpack("<I", struct.pack("<f", float(f)))[0]


#: The pairs of source and target type that a Copy Binary moves the 32 bits between.  A
#: CLICK was read moving them unchanged from a DF into a DD and back, with no flag.
_BINARY_BIT_MOVES = frozenset({(TagType.REAL, TagType.DINT), (TagType.DINT, TagType.REAL)})

#: :func:`copy_binary_store` for a Copy Binary that moves the 32 bits unchanged.
BINARY_BITS = "bits"

#: :func:`copy_binary_store` for a Copy Binary that stores what a plain Copy stores.
BINARY_VALUE = "value"


def copy_binary_store(source: Any, target_type: Any) -> str | None:
    """Return how a Copy Binary from the parsed *source* stores into a *target_type* number.

    CLICK's Copy dialog offers Copy Binary into a number only from the other 32-bit type.
    Return :data:`BINARY_BITS` from a Real register into a Dint, or from a Dint register
    into a Real.  Return :data:`BINARY_VALUE` from a Real constant, such as 1.5, into a Dint,
    or from an integer constant outside -32768..32767 into a Real.  A CLICK was read storing
    1 for 1.5 into a DD, and 40000.0 for 40000 into a DF, with no flag.  Return ``None`` for
    any other pair, which ``copy()`` refuses.
    """
    if (copy_source_kind(source), target_type) in _BINARY_BIT_MOVES:
        return BINARY_BITS
    if not isinstance(source, ConstArg):
        return None
    value = source.value
    if target_type is TagType.DINT and isinstance(value, float):
        return BINARY_VALUE
    if (
        target_type is TagType.REAL
        and isinstance(value, int)
        and not isinstance(value, bool)
        and not _INT_MIN <= value <= _INT_MAX
    ):
        return BINARY_VALUE
    return None


def _binary_bits_into(value: Any, target_type: TagType) -> int | float:
    """Return what a Copy Binary stores in *target_type* from the other 32-bit type's *value*."""
    if target_type is TagType.DINT:
        bits = _float_to_int_bits(value)
        return bits - 0x100000000 if bits > _DINT_MAX else bits
    return _int_to_float_bits(int(value))


def _ascii_char_from_code(code: int) -> str:
    """Return the character that a Char shows for the byte *code*, 0..255."""
    return byte_to_char(code)


def _as_single_ascii_char(value: Any) -> str:
    """Return the CHAR that *value* stores as.  It is one table character, and a blank is NUL.

    A CLICK TXT is one byte, and ``storage.TXT_CHARS`` names the character of each byte.
    """
    if not isinstance(value, str):
        raise ValueError("CHAR value must be a string")
    if not holds_char(value):
        raise ValueError("CHAR value must be blank or one TXT character")
    return store_char(value)


def _text_from_source_value(value: Any) -> str:
    """Return the source text for a text->numeric copy.  A blank reads as one NUL."""
    if isinstance(value, str):
        return store_char(value)
    raise ValueError("text conversion source must resolve to str")


def _store_numeric_text_digits(text: str, targets: list[Tag], *, mode: str) -> dict[str, Any]:
    """Convert each character of *text* to a number and write it into *targets* in turn.

    *targets* may be shorter, because the block can end first.  The function still checks
    every character.  It drops the ones past the last target.
    """
    updates: dict[str, Any] = {}
    if len(targets) > len(text):
        raise ValueError("source/destination text length mismatch")

    for index, char in enumerate(text):
        if mode == "value":
            if char == "\x00":
                numeric = 0  # CLICK: Character Value of NUL writes 0, no fault
            elif char < "0" or char > "9":
                raise ValueError("Copy Character Value accepts only digits 0-9")
            else:
                numeric = ord(char) - ord("0")
        elif mode == "ascii":
            numeric = char_to_byte(char)
        else:
            raise ValueError(f"Unsupported text->numeric mode: {mode}")
        if index < len(targets):
            target = targets[index]
            updates[target.name] = _store_copy_value_to_tag_type(numeric, target)
    return updates


def _format_int_text(value: int, width: int, suppress_zero: bool, *, signed: bool = True) -> str:
    """Return a number's text.

    With *signed* False, for a Word, the text is hex.  0xAB is "AB" with *suppress_zero*.
    Without it, zeros pad the text to *width*, as in "00AB".
    """
    if suppress_zero:
        return str(value) if signed else f"{value:X}"
    if not signed:
        return f"{value:0{width}X}"
    if value < 0:
        return f"-{abs(value):0{width}d}"
    return f"{value:0{width}d}"


def _render_text_from_numeric(
    value: Any,
    *,
    source_tag: Tag | None,
    suppress_zero: bool,
    pad: int | None = None,
    exponential: bool,
    as_word: bool = False,
) -> str:
    """Return the text that ``to_text()`` writes for the number *value*.

    With *as_word* True, the text is the one that a Word of that value has.
    """
    from pyrung.core.tag import TagType

    source_type = source_tag.type if source_tag is not None else None
    if as_word:
        source_type = TagType.WORD
    if source_type == TagType.REAL or isinstance(value, float):
        numeric = float(value)
        if not math.isfinite(numeric):
            # CLICK writes these as text, lowercase, with no flag.
            return "nan" if numeric != numeric else ("inf" if numeric > 0 else "-inf")
        return f"{numeric:.7E}" if exponential else f"{numeric:.7f}"

    number = int(value)
    effective_suppress_zero = suppress_zero if pad is None else False
    signed_width = max(pad - 1, 0) if pad is not None and number < 0 else pad

    if source_type == TagType.WORD:
        width = 4 if pad is None else pad
        return _format_int_text(number & 0xFFFF, width, effective_suppress_zero, signed=False)
    if source_type == TagType.DINT:
        width = 10 if signed_width is None else signed_width
        return _format_int_text(number, width, effective_suppress_zero)
    if source_type == TagType.INT:
        width = 5 if signed_width is None else signed_width
        return _format_int_text(number, width, effective_suppress_zero)
    if pad is None:
        return str(number) if suppress_zero else f"{number:05d}"
    width = 5 if signed_width is None else signed_width
    return _format_int_text(number, width, suppress_zero=False)


def _parse_pack_text_value(text: str, dest_tag: Tag) -> Any:
    from pyrung.core.tag import TagType

    if text == "":
        raise ValueError("empty text cannot be parsed")

    if dest_tag.type in {TagType.INT, TagType.DINT}:
        # CLICK: the parse stops at a decimal point ("12.5" is 12); any other
        # character that is not a digit refuses the text.  A value past the
        # destination clamps in the store, and the store raises the fault.
        match = re.fullmatch(r"([+-]?\d+)(?:\.\d*)?", text)
        if match is None:
            raise ValueError("integer parse failed")
        return int(match.group(1), 10)

    if dest_tag.type == TagType.WORD:
        if not re.fullmatch(r"[0-9A-Fa-f]+", text):
            raise ValueError("hex parse failed")
        parsed = int(text, 16)
        if parsed < 0 or parsed > 0xFFFF:
            raise ValueError("hex out of WORD range")
        return parsed

    if dest_tag.type == TagType.REAL:
        # CLICK stores a number past the REAL range as +/-Inf with no flag.  Python's float()
        # also reads "inf" and "nan", which are not numbers to a CLICK.
        if _REAL_TEXT.fullmatch(text) is None:
            raise ValueError("REAL parse failed")
        return store_real(float(text))

    raise TypeError(
        f"pack_text destination must be INT, DINT, WORD, or REAL; got {dest_tag.type.name}"
    )


def _store_copy_value_to_tag_type(value: Any, tag: Tag, source: Any = None) -> Any:
    """Store value using copy/blockcopy/fill conversion semantics.

    *source* is :func:`copy_source_kind` of the source (see :func:`copy_store_transform`).
    """
    storage = copy_store_transform(tag.type, source)
    return value if storage is None else store_value(value, storage)


def _copy_clamps(value: Any, tag: Tag, source: Any = None) -> bool:
    """Return True when a Copy of the number *value* into *tag* stops at a limit, raising SC43.

    Only an INT or DINT clamps with the flag.  A Word's clamp raises none.  Nor does a
    REAL register's clamp into a DINT (CLICK: DF 1.0E+10 into a DD,
    ``flag_probe/bulk_ops_clear_flags``).  +/-Inf clamps.  NaN does not.
    """
    storage = copy_store_transform(tag.type, source)
    if storage is None or storage.kind != "clamp" or not isinstance(value, (int, float)):
        return False
    if source is TagType.REAL and tag.type is TagType.DINT:
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return not math.isnan(value)
    assert storage.lower is not None and storage.upper is not None
    return not storage.lower <= int(value) <= storage.upper


def _truncate_to_tag_type(value: Any, tag: Tag, mode: str = "decimal") -> Any:
    """Truncate a value to fit the destination tag's type.

    Implements hardware-verified modular wrapping used by math() result stores:
    - INT: 16-bit signed (-32768 to 32767)
    - DINT: 32-bit signed (-2147483648 to 2147483647)
    - WORD: 16-bit unsigned (0 to 65535)
    - REAL: float; past CLICK's range (+/-3.4028235E+38) it is +/-Inf
    - BOOL: truthiness
    - CHAR: no truncation

    In "hex" mode, all integer types wrap at 16-bit unsigned (0-65535).

    Args:
        value: The computed value to truncate.
        tag: The destination tag (used for type info).
        mode: "decimal" (default signed) or "hex" (unsigned 16-bit).

    Returns:
        Value truncated to the tag's type range.
    """
    storage = calc_store_transform(tag.type, mode)
    return value if storage is None else store_value(value, storage)


def _math_out_of_range_for_dest(value: Any, dest: Tag, mode: str) -> bool:
    """Return True if math result exceeds destination storage range.

    A REAL result past +/-3.4028235E+38 (stored as +/-Inf), or already +/-Inf,
    is out of range.  So is +/-Inf headed for an integer register, which stores
    0.  NaN is in range everywhere.  A REAL holds it, and an integer stores 0.
    """
    from pyrung.core.tag import TagType

    if isinstance(value, float) and math.isnan(value):
        return False
    if dest.type == TagType.REAL and mode != "hex":
        return isinstance(value, (int, float)) and not real_in_range(value)
    if isinstance(value, float) and math.isinf(value):
        return mode == "hex" or dest.type in (TagType.INT, TagType.DINT, TagType.WORD)

    try:
        int_value = int(value)
    except (TypeError, ValueError, OverflowError):
        return False

    if mode == "hex":
        return int_value < 0 or int_value > 0xFFFF

    if dest.type == TagType.INT:
        return int_value < _INT_MIN or int_value > _INT_MAX
    if dest.type == TagType.DINT:
        return int_value < _DINT_MIN or int_value > _DINT_MAX
    if dest.type == TagType.WORD:
        return int_value < 0 or int_value > 0xFFFF
    return False
