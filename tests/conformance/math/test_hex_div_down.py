"""Test what a hex Math's ``/`` stores for a dividend below 0: the ``hex_div_down`` group.

The group is in part ``follow6_reads`` (``suite.APART_PARTS``), on memory of its own.  Every
tag in it is a DH, so each Math runs in hex mode.  The expectations are what a CLICK stored
on 2026-11-27, each formula in a program of its own.  The case runs once (``probe_kit``).  A
Copy of a DH into a slot keeps its 16 bits, so FFFFh reads -1.  Each DH result starts at
BEEFh, so a Math that writes nothing reads -16657.

- ``negative_quotient``: ``( 0h - DH ) / 3h`` with DH = 1h (Result1).  A division that rounds
  down gives -1 (FFFFh) and sets SC43.  A division that truncates toward 0 gives 0 with no
  SC43.  A division on 32 unsigned bits gives 5555h (21845) and sets SC43.  Then
  ``( 0h - DH ) MOD 3h`` (Result2).  A MOD that truncates gives -1 (FFFFh) and sets SC43.  The
  MOD that matches a division that rounds down gives 2 with no SC43.  ErrorCode adds 1 for
  SC43 after the division and 2 for SC43 after the MOD.  A CLICK reads -1, -1 and 3.

- ``minus_constant``: a minus sign before a typed constant, with DH = 3h. CLICK applies the
  minus sign to 5h first, so ``- 5h MOD DH`` (Result1) is FFFEh (-2). The result is below 0, so
  it sets SC43. ``FFFBh MOD DH`` (Result2) is 2h and sets no flag. ErrorCode adds 1 for SC43
  after the first and 2 for SC43 after the second, and reads 1. The export writes the first
  formula as ``- 5h MOD DH``. It must not write ``FFFBh``, which gives 2h. Round b29 read both
  formulas on a CLICK in a program of their own. A CLICK ran this case on 2026-11-28 and it
  passed.

No case divides by a value below 0.  Round b23 read four such formulas, and
``tests/click/test_click_formula.py`` runs them on every backend.

The cases own what ``memory.OWNED_APART`` lists under this group.
"""

from __future__ import annotations

from pyrung.conformance import Group, assert_all_passed, case, run
from pyrung.core import LiteralExpr, copy, fill, math, rung, system
from tests.conformance.memory import dh
from tests.conformance.probe_kit import finish, flag_bit, once

SC43 = system.fault.out_of_range

#: Each DH result starts here.  As an Int it reads -16657.
UNWRITTEN = 0xBEEF


def prove_negative_quotient(slot):
    with rung(*once(slot)):
        copy(1, dh[195])
        fill(UNWRITTEN, dh.select(196, 197))
        math((0 - dh[195]) / 3, dh[196])
    flag_bit(slot, SC43, slot.ErrorCode, 1)
    with rung(*once(slot)):
        math((0 - dh[195]) % 3, dh[197])
    flag_bit(slot, SC43, slot.ErrorCode, 2)
    with rung(*once(slot)):
        copy(dh[196], slot.Result1)
        copy(dh[197], slot.Result2)
    finish(slot)


def init_negative_quotient(slot):
    fill(0, dh.select(195, 197))


def prove_minus_constant(slot):
    three = dh[198]
    with rung(*once(slot)):
        math(-LiteralExpr(5) % three, dh[199])
    flag_bit(slot, SC43, slot.ErrorCode, 1)
    with rung(*once(slot)):
        math(LiteralExpr(0xFFFB) % three, dh[200])
    flag_bit(slot, SC43, slot.ErrorCode, 2)
    with rung(*once(slot)):
        copy(dh[199], slot.Result1)
        copy(dh[200], slot.Result2)
    finish(slot)


def init_minus_constant(slot):
    copy(3, dh[198])
    fill(UNWRITTEN, dh.select(199, 200))


group = Group(
    "hex_div_down",
    [
        case(
            "A hex Math rounds a quotient below 0 down, and its MOD truncates. ( 0h - DH ) / 3h "
            "with 1h is FFFFh (Result1 = -1). ( 0h - DH ) MOD 3h is FFFFh too (Result2 = -1). "
            "Each sets SC43 (ErrorCode = 3).",
            ladder=prove_negative_quotient,
            init=init_negative_quotient,
            expect={"Result1": -1, "Result2": -1, "ErrorCode": 3},
        ),
        case(
            "In a hex Math, CLICK applies a minus sign before a typed constant first, and FFFBh "
            "is the constant 65531. With DH = 3h, - 5h MOD DH is FFFEh (Result1 = -2) and sets "
            "SC43. FFFBh MOD DH is 2h (Result2) and sets no flag. So ErrorCode = 1.",
            ladder=prove_minus_constant,
            init=init_minus_constant,
            id="minus_constant",
            expect={"Result1": -2, "Result2": 2, "ErrorCode": 1},
        ),
    ],
)


def test_hex_div_down():
    assert_all_passed(run(group))
