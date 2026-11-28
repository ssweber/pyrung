"""Check the byte that a text Copy stores for a Windows-1252 character: the ``txt_bytes``
group (part ``follow7_reads``).

A CLICK C2-03CPU on firmware 4.00 ran these stores in a short program written for the
question (reading b29), and pyrung was changed to match.  No case here has run on a CLICK
yet.  The case does all its work on the scan it fires (``probe_kit.once``).

- ``euro_and_quote`` copies the text "€" into TXT461 and "’" into TXT462.  Result1 and
  Result2 hold the byte of each TXT, read with Copy ASCII.  A CLICK stores the Windows-1252
  bytes, 80h (128) and 92h (146).  If the Copy stored the low byte of each character's code
  point, as a CLICK loads a TXT initial value, the bytes would read ACh (172) and 19h (25).

The case owns what ``memory.OWNED_APART`` lists under this group.
"""

from __future__ import annotations

from typing import Any

from pyrung.conformance import Group, assert_all_passed, case, run
from pyrung.core import copy, fill, rung, to_ascii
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
    ],
)


def test_txt_bytes():
    assert_all_passed(run(group))
