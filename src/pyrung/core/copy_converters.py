from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Literal

ConvertMode = Literal["value", "ascii", "text", "binary"]


@dataclass(frozen=True)
class CopyConverter:
    """Typed wrapper for copy-family text conversion modes.

    Passed as ``convert=`` to :func:`copy`. Not used elsewhere.

    Examples::

        copy(DS[1], Txt[1], convert=to_text())
        copy(ModeChar, DS[1], convert=to_value)
        copy(ModeChar, DS[1], convert=to_ascii)
        copy(DS[1], Txt[1], convert=to_binary)
    """

    mode: ConvertMode
    suppress_zero: bool = True
    exponential: bool = False
    termination_code: int | None = None
    # False, True, or the number of hex digits that the export writes (4 writes 000Fh).
    hex: bool | int = False
    # The termination code as the author wrote it, such as "$0D", so a finding can quote it.
    written_termination_code: int | str | None = field(default=None, compare=False, repr=False)
    # Python treats True as equal to 1, so without this field hex=True would equal hex=1.
    # The two can export different digits. to_text exports 0xE as 0Eh with True, and as Eh
    # with 1.
    _hex_is_count: bool = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_hex_is_count", not isinstance(self.hex, bool))

    def __call__(self, **kwargs: object) -> CopyConverter:
        """Allow ``to_binary()`` to work the same as ``to_binary``.

        ``to_binary(hex=True)`` marks an integer constant that CLICK holds in hex, such as
        ``1Eh``. It stores the same character as ``to_binary``. ``to_binary(hex=4)`` also
        sets how many digits the export writes, such as ``000Fh``.
        ``to_binary(termination_code="$0D")`` writes the code into the next TXT.
        """
        if not kwargs:
            return self
        if self.mode == "binary" and set(kwargs) <= {"hex", "termination_code"}:
            converter = self
            if "hex" in kwargs:
                converter = replace(converter, hex=_hex_option(kwargs["hex"], "to_binary()"))
            if "termination_code" in kwargs:
                code = kwargs["termination_code"]
                if code is not None and not isinstance(code, (int, str)):
                    raise TypeError("termination_code must be int, str, or None")
                converter = replace(
                    converter,
                    termination_code=_normalize_termination_code(code),
                    written_termination_code=code,
                )
            return converter
        if self.mode == "binary":
            raise TypeError(
                "to_binary takes only hex= and termination_code=. Write to_binary, "
                'to_binary(hex=True) or to_binary(termination_code="$0D").'
            )
        raise TypeError(f"to_{self.mode} takes no arguments. Only to_text() takes options.")


def _hex_option(value: object, caller: str) -> bool | int:
    """Return the ``hex=`` value that *caller* stores: True, False or a digit count.

    A count is an int of 1 or more. True and False are not counts, although Python
    treats True as 1.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value < 1:
            raise ValueError(
                f"{caller} got hex={value}. hex= takes True, or the number of hex digits to "
                "write, from 1 up. Write hex=True for the fewest digits."
            )
        return value
    raise TypeError(
        f"{caller} got hex={value!r}. hex= takes True, or the number of hex digits to write, "
        "such as hex=4 for 000Fh."
    )


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _normalize_termination_code(value: int | str | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, str):
        # $XX hex notation (Click PLC convention, e.g. "$0D" → 13)
        if value.startswith("$") and len(value) >= 2:
            hex_part = value[1:]
            try:
                value = int(hex_part, 16)
            except ValueError:
                raise ValueError(
                    f"termination_code hex string {value!r} contains invalid hex digits"
                ) from None
        elif len(value) == 1:
            value = ord(value)
        else:
            raise ValueError(
                "termination_code string must be a single character or $XX hex notation"
            )
    if not isinstance(value, int):
        raise TypeError("termination_code must be int, str, or None")
    if value < 0 or value > 127:
        raise ValueError(f"termination_code must be in ASCII range 0..127, got {value}.")
    return value


# ---------------------------------------------------------------------------
# Converters
# ---------------------------------------------------------------------------


def to_text(
    *,
    suppress_zero: bool = True,
    exponential: bool = False,
    termination_code: int | str | None = None,
    hex: bool | int = False,
) -> CopyConverter:
    """Numeric → Text conversion.

    Corresponds to the Click PLC Copy Option 4a (Numeric→Text) and
    Option 4c (Float→Text).

    Args:
        suppress_zero: When True (default), leading zeros are omitted
            (Click PLC "Suppress zero"). When False, leading zeros fill
            the full digit width of the source data type. A Real
            source ignores it.
        exponential: When True, use scientific notation
            (Click PLC "Exponential Numbering", Option 4c). Only a
            Real source takes it. CLICK export refuses it from any other.
        termination_code: An ASCII code (int 0–127), single character,
            or ``$XX`` hex string appended after the converted text.
            Corresponds to the Click PLC "Termination Code" option
            (C0-1x and C2-x CPUs).
        hex: When True, an integer constant is written in hex, as a
            Word is. Corresponds to a hex constant in the CLICK Copy
            dialog, such as ``Fh``. Only an integer constant from 0 to
            0xFFFF takes it. A number such as 4 also sets how many
            digits the CLICK export writes (``000Fh``). It does not
            change the text that the Copy writes.

    Examples::

        copy(DS[1], Txt[1], convert=to_text())
        copy(DS[1], Txt[1], convert=to_text(suppress_zero=False))
        copy(DF[1], Txt[1], convert=to_text(exponential=True))
        copy(DS[1], Txt[1], convert=to_text(termination_code=0))
        copy(DS[1], Txt[1], convert=to_text(termination_code="$0D"))
        copy(0xAB, Txt[1], convert=to_text(hex=True))
        copy(0xF, Txt[1], convert=to_text(hex=4))   # exports as 000Fh
    """
    hex = _hex_option(hex, "to_text()")
    if hex and exponential:
        raise ValueError(
            f"to_text() got hex={hex} and exponential=True. hex={hex} writes an integer "
            "constant, and exponential=True writes a Real. Remove one of them."
        )
    return CopyConverter(
        mode="text",
        suppress_zero=bool(suppress_zero),
        exponential=bool(exponential),
        termination_code=_normalize_termination_code(termination_code),
        hex=hex,
        written_termination_code=termination_code,
    )


to_value: CopyConverter = CopyConverter(mode="value")
"""Text → Numeric conversion using the character's face value.

Corresponds to Click PLC "Copy Character Value" (Option 4b).

Example::

    # CHAR '5' → numeric 5
    copy(ModeChar, DS[1], convert=to_value)
"""

to_ascii: CopyConverter = CopyConverter(mode="ascii")
"""Text → Numeric conversion using the ASCII code.

Corresponds to Click PLC "Copy ASCII Code Value" (Option 4b).

Example::

    # CHAR '5' → ASCII 53
    copy(ModeChar, DS[1], convert=to_ascii)
"""

to_binary: CopyConverter = CopyConverter(mode="binary")
"""Numeric → Text conversion as raw binary.

Corresponds to Click PLC "Copy Binary" (Option 4a). The numeric value
is stored directly as an ASCII character.

Example::

    # DS1=123 → '{' (ASCII 123)
    copy(DS[1], Txt[1], convert=to_binary)
    # A CLICK Copy Binary of the hex constant 1Eh
    copy(0x1E, Txt[1], convert=to_binary(hex=True))
    # A CLICK Copy Binary of 001Eh. The export writes 3 digits.
    copy(0x1E, Txt[1], convert=to_binary(hex=3))
    # DS1=123 -> '{' in Txt1 and CR in Txt2 (Termination Code $0D)
    copy(DS[1], Txt[1], convert=to_binary(termination_code="$0D"))
"""


__all__ = [
    "CopyConverter",
    "ConvertMode",
    "to_text",
    "to_value",
    "to_ascii",
    "to_binary",
]
