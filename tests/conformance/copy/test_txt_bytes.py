"""Check the byte that a text Copy stores for a Windows-1252 character: the ``txt_bytes``
group (part ``follow7_reads``).

A CLICK C2-03CPU on firmware 4.00 ran these stores in a short program written for the
question (reading b29), and pyrung was changed to match.  The same CLICK ran every case here on
2026-11-28 and each passed.  Each case does all its work on the scan it fires (``probe_kit.once``).

- ``euro_and_quote`` copies the text "€" into TXT461 and "’" into TXT462.  Result1 and
  Result2 hold the byte of each TXT, read with Copy ASCII.  A CLICK stores the Windows-1252
  bytes, 80h (128) and 92h (146).  If the Copy stored the low byte of each character's code
  point, as a CLICK loads a TXT initial value, the bytes would read ACh (172) and 19h (25).

A CLICK C2-03CPU on firmware 4.00 ran the next two cases' Copies in a program of their own
(reading b31).  Each Copy's TXT and the TXT after it start at 2Dh ("-"), so a closing 00h
would show.  Each result holds two bytes, the first times 100 plus the second.

- ``hex_codes`` copies ``$0A`` into TXT463, ``$1F`` into TXT465, ``$7F`` into TXT467 and
  ``$81`` into TXT469.  Result1..Result4 hold each TXT's byte and the byte of the TXT after
  it.  A CLICK writes each code's own byte and leaves the next TXT at 2Dh, so Result1 reads
  10*100 + 45.
- ``quoted_code`` copies the text "A$0AB" into TXT471.  Inside quotes ``$0A`` is three plain
  characters, so a CLICK writes 41h 24h 30h 41h 42h into TXT471..TXT475 and leaves TXT476 at
  2Dh.  Result1..Result3 hold TXT471..TXT476 in pairs.

A CLICK C2-03CPU on firmware 4.00 ran the Copies of the next case in programs of their own
(readings b35 and b36).  This case itself has not run on a CLICK.

- ``hex_constant`` copies the constants Fh and ABh with Suppress zero, and Fh and 10h without
  it.  Each result holds two bytes, as above.  A CLICK writes hex digits, 4 of them without
  Suppress zero.  Fh is "F", ABh is "AB", and Fh and 10h are "000F" and "0010".  The decimal
  values would read "15", "171", "00015" and "00016".

The cases own what ``memory.OWNED_APART`` lists under this group.
"""

from __future__ import annotations

from typing import Any

from pyrung.conformance import Group, assert_all_passed, case, run
from pyrung.core import copy, fill, math, rung, to_ascii, to_text
from tests.conformance.memory import txt
from tests.conformance.probe_kit import finish, once


def prove_euro_and_quote(slot: Any) -> None:
    with rung(*once(slot)):
        copy("€", txt[461])
        copy("’", txt[462])
    with rung(*once(slot)):
        copy(txt[461], slot.Result1, convert=to_ascii)
        copy(txt[462], slot.Result2, convert=to_ascii)
    finish(slot)


def init_euro_and_quote(slot: Any) -> None:
    fill("\x00", txt.select(461, 462))


def _pair(slot: Any, first: int, into: Any) -> None:
    """``into`` = the byte of TXT *first* times 100, plus the byte of the TXT after it."""
    with rung(*once(slot)):
        copy(txt[first], into, convert=to_ascii)
        copy(txt[first + 1], slot.Scratch, convert=to_ascii)
        math(into * 100 + slot.Scratch, into)


def prove_hex_codes(slot: Any) -> None:
    with rung(*once(slot)):
        copy("\n", txt[463])
        copy("\x1f", txt[465])
        copy("\x7f", txt[467])
        copy("\x81", txt[469])
    for first, into in zip(
        (463, 465, 467, 469), (slot.Result1, slot.Result2, slot.Result3, slot.Result4), strict=True
    ):
        _pair(slot, first, into)
    finish(slot)


def init_hex_codes(slot: Any) -> None:
    fill("-", txt.select(463, 470))


def prove_quoted_code(slot: Any) -> None:
    with rung(*once(slot)):
        copy("A$0AB", txt[471])
    for first, into in zip(
        (471, 473, 475), (slot.Result1, slot.Result2, slot.Result3), strict=True
    ):
        _pair(slot, first, into)
    finish(slot)


def init_quoted_code(slot: Any) -> None:
    fill("-", txt.select(471, 476))


def prove_hex_constant(slot: Any) -> None:
    with rung(*once(slot)):
        copy(0xF, txt[477], convert=to_text(hex=True))
        copy(0xAB, txt[479], convert=to_text(hex=True))
        copy(0xF, txt[481], convert=to_text(hex=True, suppress_zero=False))
        copy(0x10, txt[486], convert=to_text(hex=True, suppress_zero=False))
    for first, into in zip(
        (477, 479, 483, 488, 489),
        (slot.Result1, slot.Result2, slot.Result3, slot.Result4, slot.ErrorCode),
        strict=True,
    ):
        _pair(slot, first, into)
    finish(slot)


def init_hex_constant(slot: Any) -> None:
    fill("-", txt.select(477, 490))


group = Group(
    "txt_bytes",
    [
        case(
            "A text Copy of the euro sign into TXT461 stores 80h (Result1 = 128), and of the "
            "right single quotation mark into TXT462 stores 92h (Result2 = 146)",
            ladder=prove_euro_and_quote,
            init=init_euro_and_quote,
            expect={"Result1": 128, "Result2": 146},
        ),
        case(
            "A Copy of $0A, $1F, $7F or $81 writes that byte and leaves the next TXT at 2Dh "
            "(Result1 = 0Ah*100 + 2Dh, Result2 = 1Fh*100 + 2Dh, Result3 = 7Fh*100 + 2Dh, "
            "Result4 = 81h*100 + 2Dh)",
            ladder=prove_hex_codes,
            init=init_hex_codes,
            expect={
                "Result1": 0x0A * 100 + 0x2D,
                "Result2": 0x1F * 100 + 0x2D,
                "Result3": 0x7F * 100 + 0x2D,
                "Result4": 0x81 * 100 + 0x2D,
            },
        ),
        case(
            'A Copy of the text "A$0AB" writes five characters into TXT471..TXT475, 41h 24h '
            "30h 41h 42h, and leaves TXT476 at 2Dh (Result1 = 41h*100 + 24h, Result2 = "
            "30h*100 + 41h, Result3 = 42h*100 + 2Dh)",
            ladder=prove_quoted_code,
            init=init_quoted_code,
            expect={
                "Result1": 0x41 * 100 + 0x24,
                "Result2": 0x30 * 100 + 0x41,
                "Result3": 0x42 * 100 + 0x2D,
            },
        ),
        case(
            "A Copy of a hex constant writes hex digits: Fh is F and leaves the next TXT at 2Dh "
            "(Result1 = 46h*100 + 2Dh), ABh is AB (Result2 = 41h*100 + 42h). With Do not "
            "suppress zero, Fh ends in 0F (Result3 = 30h*100 + 46h), and 10h is 0010 and leaves "
            "the next TXT (Result4 = 31h*100 + 30h, ErrorCode = 30h*100 + 2Dh)",
            ladder=prove_hex_constant,
            init=init_hex_constant,
            expect={
                "Result1": 0x46 * 100 + 0x2D,
                "Result2": 0x41 * 100 + 0x42,
                "Result3": 0x30 * 100 + 0x46,
                "Result4": 0x31 * 100 + 0x30,
                "ErrorCode": 0x30 * 100 + 0x2D,
            },
        ),
    ],
)


def test_txt_bytes():
    assert_all_passed(run(group))
