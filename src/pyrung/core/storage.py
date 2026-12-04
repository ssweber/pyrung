"""Neutral destination-store semantics shared by runtime and analysis."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class StoreTransform:
    """One concrete conversion applied when a value enters destination storage."""

    kind: str = "identity"
    lower: int | None = None
    upper: int | None = None
    #: The value that a ``clamp``, ``wrap`` or ``word`` store writes for a NaN.  It is 0,
    #: except for a Copy of a REAL into a DINT.  A CLICK stores -2147483648 there.
    nan: int = 0


IDENTITY_STORE = StoreTransform()

#: Largest finite magnitude a CLICK REAL holds (+/-3.4028235E+38).  pyrung
#: keeps a REAL at 64-bit precision but never outside this range.  A result
#: past it is +/-Inf, as a CLICK's float32 Math stores it.
REAL_MAX = 3.4028235e38

#: The NaN that a CLICK's Math stores.  It reads 0xFFFF:0xFFFF over Modbus.
CLICK_NAN: float = struct.unpack("<f", struct.pack("<I", 0xFFFFFFFF))[0]


#: How many significant digits CLICK keeps of a REAL constant.
REAL_CONSTANT_DIGITS = 7


def float32(value: float) -> float | None:
    """Return *value* rounded to a 32-bit float, or None when it is too large for one."""
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except OverflowError:
        return None


def real_constant_digits(single: float) -> str:
    """Return the digits CLICK keeps of the 32-bit float *single*, such as ``"1.234568e+07"``.

    These are the fewest digits that read back as *single*, but never more than 7.
    So a value that needs 8 or 9 digits, such as 1 / 3, loses its last digits.
    """
    digits = repr(single)
    for precision in range(1, REAL_CONSTANT_DIGITS + 1):
        digits = f"{single:.{precision - 1}e}"
        if float32(float(digits)) == single:
            break
    return digits


def saved_real(value: float) -> float | None:
    """Return the REAL constant a CLICK holds for *value*, or None when it holds none.

    The export writes the constant with at most 7 significant digits, and CLICK stores
    it as a 32-bit float. So 3.14159265 comes back as 3.141593, and -0.0 as 0.0.
    """
    if not math.isfinite(value):
        return None
    single = float32(value)
    if single is None:
        return None
    if single == 0:
        return 0.0
    return float32(float(real_constant_digits(single)))


def computed_real(value: Any) -> Any:
    """Return *value*, with a NaN replaced by :data:`CLICK_NAN`.

    pyrung calls this on what a Math or an arithmetic expression computes.  A CLICK's
    Math stores one NaN whatever made it.  A NaN that a client writes, or that a Copy
    moves, keeps its own bits, so a plain store does not call this.
    """
    return CLICK_NAN if value != value else value


#: The blank CHAR.  A CLICK TXT is one byte, so blank and NUL ($00) are the
#: same value.  An unwritten TXT, ``fill("")`` and ``reset()`` all leave NUL.
BLANK_CHAR = "\x00"


#: The highest byte that a Char holds.  A CLICK TXT is one byte.
CHAR_CODE_MAX = 255

#: The character that a Char shows for each byte, indexed by the byte.  The table is
#: Windows-1252, the code page of a CLICK project's files.  Windows-1252 has no character
#: for the bytes 81h, 8Dh, 8Fh, 90h and 9Dh.  Each of these shows the control character
#: with the same code, U+0081 to U+009D, as CLICK's own project database does.  A CLICK
#: was observed storing 80h for a text Copy of "€" and 92h for "’".
TXT_CHARS: str = "".join(
    bytes([byte]).decode("cp1252", errors="ignore") or chr(byte) for byte in range(256)
)

_TXT_BYTES: dict[str, int] = {char: byte for byte, char in enumerate(TXT_CHARS)}

#: What a Char tag holds, for the errors that refuse anything else.
CHAR_HOLDS = "one Windows-1252 character"


def code_point(char: Any) -> str:
    """Return the ASCII name of *char*'s code point, such as "U+20AC", for an error."""
    if isinstance(char, str) and len(char) == 1:
        return f"U+{ord(char):04X}"
    return "not one character"


def char_to_byte(char: str) -> int:
    """Return the byte that a Char holds when it shows *char*.

    Raise ``ValueError`` for a character that no byte shows, such as U+0100.  Every path
    where a character becomes a byte calls this, or reads :data:`TXT_CHARS`.
    """
    byte = _TXT_BYTES.get(char)
    if byte is None:
        raise ValueError(f"no TXT byte shows the character {char!r} ({code_point(char)})")
    return byte


def byte_to_char(byte: int) -> str:
    """Return the character that a Char shows when it holds *byte*.

    Raise ``ValueError`` for a number outside 0..255.
    """
    if not 0 <= byte <= CHAR_CODE_MAX:
        raise ValueError(f"a TXT byte is 0..{CHAR_CODE_MAX}, not {byte}")
    return TXT_CHARS[byte]


#: The error that a plain Char store raises for a value that :func:`holds_char` refuses.
#: Every runtime raises the same text.  Build-time rules refuse every write that could
#: store such a value, so this error means a path skipped them.
NOT_A_CHAR = (
    "pyrung tried to store {!r} in a Char tag. A Char tag holds "
    + CHAR_HOLDS
    + ". This is a bug in pyrung. Please report it with the traceback. The traceback names "
    "the instruction that made the store."
)


def holds_char(value: Any) -> bool:
    """Return True if a Char tag can hold *value*.

    A Char holds one of the 256 characters of :data:`TXT_CHARS`.  ``""`` is the blank, and
    a store turns it into NUL.  The generated code renders the same test from
    ``pyrung.circuitpy.codegen._helpers``.
    """
    return isinstance(value, str) and (value == "" or value in _TXT_BYTES)


def text_refusal(text: str) -> str | None:
    """Return the refusal for the first character of *text* that no Char holds, or None.

    copy(), fill(), a compare and a search call it when the program is built.  A Char tag
    calls it for each choice key when the tag is made.  ``Harness.install()`` calls it for
    each link trigger.
    """
    wide = next((ch for ch in text if not holds_char(ch)), None)
    if wide is None:
        return None
    return (
        f"A Char tag holds {CHAR_HOLDS}. {wide!r} ({code_point(wide)}) is not a "
        "Windows-1252 character. Pass only Windows-1252 characters."
    )


def store_char(value: Any) -> Any:
    """Return the value a CHAR holds when *value* is stored.  ``""`` becomes NUL.

    Every path that stores into a CHAR (instruction writes, reset, patch and
    force, tag defaults) goes through here, so the engine has one blank.
    """
    return BLANK_CHAR if isinstance(value, str) and value == "" else value


def char_default(value: Any, owner: str) -> str:
    """Return what a Char holds for the default *value*, or raise if no Char holds it.

    A tag and a block slot both check their default here, so a slot default set after the
    tag exists meets the same rule.  *owner* names the tag or slot in the error.
    """
    if not holds_char(value):
        error = ValueError if isinstance(value, str) else TypeError
        named = f" ({code_point(value)})" if isinstance(value, str) and len(value) == 1 else ""
        raise error(
            f"{owner} got the default {value!r}{named}. A Char tag holds {CHAR_HOLDS}. "
            "Pass one, or '' for a blank."
        )
    return store_char(value)


def real_in_range(value: Any) -> bool:
    """Return True when *value* is a finite REAL: within +/-``REAL_MAX`` (not Inf, not NaN)."""
    return -REAL_MAX <= value <= REAL_MAX


def check_real_value(value: Any, what: str, *, allow_non_finite: bool = False) -> None:
    """Raise ``ValueError`` when a user-supplied REAL value is out of range.

    A finite value past +/-``REAL_MAX`` is always refused, because no float32 holds
    it.  +/-Inf and NaN are also refused unless *allow_non_finite* is set.  A REAL
    register holds them (a Math overflow stores +/-Inf).  So a patch or force may
    write one, but a constant or default cannot be one.  Non-numbers are left to
    the caller's own checks.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if real_in_range(value):
            return
        if allow_non_finite and isinstance(value, float) and not math.isfinite(value):
            return
        if isinstance(value, float) and math.isnan(value):
            raise ValueError(f"{what} is NaN. A REAL constant or default cannot be NaN.")
        raise ValueError(
            f"{what}: {value!r} is outside the REAL range -3.4028235E+38..3.4028235E+38"
        )


def store_real(value: Any) -> float:
    """Return the value a REAL holds when *value* is stored.  Past +/-``REAL_MAX`` it is +/-Inf.

    A CLICK REAL is a float32, so a result past its range is +/-Inf (not a
    saturated +/-``REAL_MAX``).  Inf and NaN are kept.  pyrung keeps a finite
    value at 64-bit precision.  The function only compares the value with the
    range and never rounds it through float32.
    """
    try:
        real = float(value)
    except OverflowError:  # an int too large for a float
        return math.inf if value > 0 else -math.inf
    if real > REAL_MAX:
        return math.inf
    if real < -REAL_MAX:
        return -math.inf
    return real


#: The floor of a ``"word"`` store.  A value under it stores as the floor does (0x8000).
WORD_STORE_FLOOR = -32768


def store_value(value: Any, storage: StoreTransform) -> Any:
    """Apply *storage* or raise when its descriptor/value is invalid.

    Besides ``identity``, ``real``, ``bool``, ``char``, ``clamp`` and ``wrap``:

    - ``word``: a Copy into a Word from a register.  Past *upper* it clamps.  Below 0
      it keeps the low 16 bits of the value, after stopping the value at
      ``WORD_STORE_FLOOR`` (-1 is 0xFFFF, -Inf 0x8000, +Inf 0xFFFF).
    """

    kind = storage.kind
    if kind == "identity":
        return value
    if kind == "real":
        return store_real(value)
    if kind == "char":
        # The copy-family handlers turn TypeError and ValueError into the out-of-range
        # flag.  A RuntimeError reaches the caller, so a write that skipped the build rules
        # fails loudly.
        if not holds_char(value):
            raise RuntimeError(NOT_A_CHAR.format(value))
        return store_char(value)
    if isinstance(value, float) and not math.isfinite(value):
        # A clamp pins +/-Inf at its bound.  An infinity that wraps is 0.
        if kind == "bool":
            return False
        if value != value:
            return storage.nan
        if kind == "clamp" and storage.lower is not None:
            return storage.upper if value > 0 else storage.lower
        if kind == "word" and storage.upper is not None:
            return storage.upper if value > 0 else WORD_STORE_FLOOR & 0xFFFF
        return 0
    if kind == "bool":
        return bool(value)
    if kind not in {"clamp", "wrap", "word"}:
        raise ValueError(f"unknown store transform: {kind!r}")
    if storage.lower is None or storage.upper is None:
        raise ValueError(f"{kind} store requires inclusive bounds")

    integer = int(value)
    if kind == "clamp":
        return max(storage.lower, min(storage.upper, integer))
    if kind == "word":
        if integer > storage.upper:
            return storage.upper
        return max(WORD_STORE_FLOOR, integer) & 0xFFFF

    span = storage.upper - storage.lower + 1
    if span <= 0:
        raise ValueError("wrap store requires an ordered, non-empty range")
    return ((integer - storage.lower) % span) + storage.lower


def check_real_literal(value: Any, dest: Any, what: str) -> None:
    """Refuse a literal *value* stored into a REAL *dest* (a tag, an indirect
    reference or a range) outside CLICK's REAL range."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return
    dest_type = getattr(dest, "type", None)
    if dest_type is None:
        dest_type = getattr(getattr(dest, "block", None), "type", None)
    if getattr(dest_type, "name", None) == "REAL":
        check_real_value(value, what)


__all__ = [
    "BLANK_CHAR",
    "CHAR_CODE_MAX",
    "CHAR_HOLDS",
    "CLICK_NAN",
    "IDENTITY_STORE",
    "REAL_CONSTANT_DIGITS",
    "REAL_MAX",
    "StoreTransform",
    "TXT_CHARS",
    "WORD_STORE_FLOOR",
    "byte_to_char",
    "char_default",
    "char_to_byte",
    "check_real_literal",
    "check_real_value",
    "code_point",
    "computed_real",
    "float32",
    "holds_char",
    "real_constant_digits",
    "real_in_range",
    "saved_real",
    "store_char",
    "store_real",
    "store_value",
    "text_refusal",
]
