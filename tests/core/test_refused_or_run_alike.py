"""Forms that built and then raised in a scan, or raised at build with no words.

Each form here is refused when the program is built, with words that say what to write
instead.  Or it builds, and it runs the same in the interpreted runtime, the compiled
kernel and the generated CircuitPython code, with no exception out of a scan.
"""

from __future__ import annotations

from typing import Any

import pytest

from pyrung import (
    PLC,
    Program,
    blockcopy,
    copy,
    fill,
    forloop,
    immediate,
    math,
    out,
    pack_bits,
    randint,
    receive,
    rung,
    search,
    send,
    shift,
    sqrt,
    system,
    unpack_to_bits,
)
from pyrung.circuitpy import P1AM, generate_circuitpy
from pyrung.circuitpy.codegen import compile_kernel
from pyrung.click import ClickBlocks
from pyrung.core import CompiledPLC, Tag
from pyrung.core.expression import LiteralExpr
from tests.circuitpy.test_codegen import _context_for_program, _run_single_scan_source
from tests.core.kernel_step import step_compiled_kernel

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

# ``circuitpy_rt`` splits the generated code into ``code.py`` and ``pyrung_rt.py``,
# which ``code.py`` imports its helpers from.
_ENGINES = [
    "interpreted",
    "compiled",
    "kernel_legacy",
    "kernel_blockless",
    "circuitpy",
    "circuitpy_rt",
]


class _StubBase:
    def rollCall(self, modules):
        return None

    def readDiscrete(self, slot):
        return 0

    def writeDiscrete(self, value, slot):
        return None

    def readAnalog(self, slot, ch):
        return 0

    def writeAnalog(self, value, slot, ch):
        return None

    def readTemperature(self, slot, ch):
        return 0.0


def _first_scan(prog: Program, engine: str, tags: tuple[Tag, ...], monkeypatch) -> tuple:
    """Return the values of *tags* after one scan of *prog* on *engine*."""
    if engine in ("interpreted", "compiled"):
        runner = (PLC if engine == "interpreted" else CompiledPLC)(prog, dt=0.010)
        runner.step()
        state = runner.current_state.tags
        return tuple(state.get(tag.name, tag.default) for tag in tags)
    if engine in ("kernel_legacy", "kernel_blockless"):
        compiled = compile_kernel(prog, blockless=engine == "kernel_blockless")
        kernel = compiled.create_kernel()
        step_compiled_kernel(compiled, kernel, dt=0.010)
        return tuple(kernel.tags.get(tag.name, tag.default) for tag in tags)
    hw = P1AM()
    hw.slot(1, "P1-08SIM")
    split = engine == "circuitpy_rt"
    result = generate_circuitpy(prog, hw, target_scan_ms=10.0, runstop=None, force_runtime=split)
    namespace = _run_single_scan_source(
        result.code, monkeypatch, _StubBase(), runtime_source=result.runtime
    )
    ctx = _context_for_program(prog, hw)
    # A block slot's symbol is an item of the block's list, such as ``_b_DS[0]``.
    return tuple(eval(ctx.symbol_for_tag(tag), namespace) for tag in tags)


def _refusal(build: Any) -> str:
    """Return the type and words of the error that refuses the program that *build* writes."""
    with pytest.raises((TypeError, ValueError)) as caught:
        with Program(strict=False):
            with rung(c[1]):
                build()
    message = str(caught.value)
    assert message.isascii()
    return f"{type(caught.value).__name__}: {message}"


# Form 1: CLICK's For has no immediate count.


def _immediate_count() -> None:
    with forloop(immediate(yd[1])):
        out(c[7])


def test_an_immediate_forloop_count_is_refused() -> None:
    assert _refusal(_immediate_count) == (
        "TypeError: forloop() got the Word tag YD1 in immediate() as count. Pass a whole "
        "number, a tag, a pointer to one or an expression, without immediate()."
    )


# Form 2: a status bit or code of send() or receive() is one tag, with no immediate().


@pytest.mark.parametrize(
    ("build", "message"),
    [
        (
            lambda: send(target="p", remote_start="DS1", source=ds[1], sending=immediate(y[1])),
            "TypeError: send() got the Bool tag Y001 in immediate() as sending. Pass one tag, "
            "without immediate().",
        ),
        (
            lambda: send(target="p", remote_start="DS1", source=ds[1], success=immediate(y[1])),
            "TypeError: send() got the Bool tag Y001 in immediate() as success. Pass one tag, "
            "without immediate().",
        ),
        (
            lambda: receive(target="p", remote_start="DS1", dest=ds[1], error=immediate(y[2])),
            "TypeError: receive() got the Bool tag Y002 in immediate() as error. Pass one tag, "
            "without immediate().",
        ),
        (
            lambda: receive(
                target="p", remote_start="DS1", dest=ds[1], exception_response=immediate(yd[1])
            ),
            "TypeError: receive() got the Word tag YD1 in immediate() as exception_response. "
            "Pass one tag, without immediate().",
        ),
        (
            lambda: receive(target="p", remote_start="DS1", dest=ds[1], receiving=c[ds[3]]),
            "TypeError: receive() got the Bool pointer C[DS3] as receiving. Pass one tag.",
        ),
        (
            lambda: send(target="p", remote_start="DS1", source=ds[1], sending=5),
            "TypeError: send() got the constant 5 as sending. Pass one tag.",
        ),
    ],
    ids=["send-sending", "send-success", "receive-error", "receive-code", "pointer", "constant"],
)
def test_a_send_or_receive_status_that_is_not_one_tag_is_refused(build, message) -> None:
    assert _refusal(build) == message


# Form 3: a range with a pointer that is outside its block, or whose start is past its
# end.  Each of the six instructions sets SC44 and writes nothing.  A rung that is off
# reads no range and raises nothing.

_PTR = ds[50]
_CLOCK = c[91]
_DONE = c[200]

# Each form, and the cells that it would write.
_BAD_RANGE_FORMS = {
    "blockcopy": (lambda r: blockcopy(r(ds), ds.select(11, 12)), (ds[11],)),
    "fill": (lambda r: fill(3, r(ds)), (ds[1],)),
    "pack_bits": (lambda r: pack_bits(r(c), dh[2]), (dh[2],)),
    "unpack_to_bits": (lambda r: unpack_to_bits(dh[1], r(c)), (c[1], c[2])),
    "shift": (lambda r: shift(r(c)).clock(_CLOCK).reset(c[92]), (c[1], c[2])),
    "search": (lambda r: search(r(ds) == 7, result=ds[60], found=c[101]), (ds[60], c[101])),
}

_BAD_RANGES = {
    "end-below-block": (lambda b: b.select(1, _PTR), 0),
    "start-below-block": (lambda b: b.select(_PTR, 5), 0),
    "start-past-end": (lambda b: b.select(_PTR, 5), 9),
    "end-past-block": (lambda b: b.select(1, _PTR), 9999),
}


def _bad_range_program(form: str, bad_range: str, rung_on: bool) -> Program:
    """Return a program whose second rung runs *form* over *bad_range*."""
    select, pointer = _BAD_RANGES[bad_range]
    with Program(strict=False) as prog:
        with rung():
            copy(pointer, _PTR)
            copy(7, ds[1])
            copy(5, dh[1])
            out(c[1])
            out(c[2])
            out(_CLOCK)
            out(c[95])
        with rung(c[95] if rung_on else c[96]):
            _BAD_RANGE_FORMS[form][0](select)
        with rung():
            out(_DONE)
    return prog


def _after_first_scan(form: str, bad_range: str, rung_on: bool, engine: str, monkeypatch):
    """Return SC44, the last rung's coil and the cells that *form* would write."""
    prog = _bad_range_program(form, bad_range, rung_on)
    watched = (system.fault.address_error, _DONE, *_BAD_RANGE_FORMS[form][1])
    return _first_scan(prog, engine, watched, monkeypatch)


# Before the form runs, the first rung leaves C1 and C2 on, DS1 at 7 and the rest at 0.
_UNWRITTEN = {
    "blockcopy": (0,),
    "fill": (7,),
    "pack_bits": (0,),
    "unpack_to_bits": (True, True),
    "shift": (True, True),
    "search": (0, False),
}


@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize("bad_range", list(_BAD_RANGES))
@pytest.mark.parametrize("form", list(_BAD_RANGE_FORMS))
def test_a_bad_pointer_range_sets_sc44_and_writes_nothing(form, bad_range, engine, monkeypatch):
    after = _after_first_scan(form, bad_range, True, engine, monkeypatch)
    assert after == (True, True, *_UNWRITTEN[form])


@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize("bad_range", list(_BAD_RANGES))
@pytest.mark.parametrize("form", list(_BAD_RANGE_FORMS))
def test_a_bad_pointer_range_on_a_rung_that_is_off_raises_nothing(
    form, bad_range, engine, monkeypatch
):
    after = _after_first_scan(form, bad_range, False, engine, monkeypatch)
    # A shift acts on its clock's rising edge with its rung off too.
    assert after == (form == "shift", True, *_UNWRITTEN[form])


# Form 4: search() forms that CLICK's Search cannot hold.

_SEARCH = {"result": ds[60], "found": c[101]}


@pytest.mark.parametrize(
    ("build", "message"),
    [
        (
            lambda: search(txt.select(1, 3) > "A", **_SEARCH),
            "ValueError: An order compare (<, <=, > or >=) got the range TXT1..TXT3 of Char tags. "
            "A CLICK compares text only with == or !=. To order characters, copy each one into an "
            "Int tag with convert=to_ascii and compare the Int tags.",
        ),
        (
            lambda: search(txt.select(ds[5], ds[6]) <= txt[9], **_SEARCH),
            "ValueError: An order compare (<, <=, > or >=) got the range TXT[DS5..DS6] of Char "
            "tags. A CLICK compares text only with == or !=. To order characters, copy each one "
            "into an Int tag with convert=to_ascii and compare the Int tags.",
        ),
        (
            lambda: search(txt.select(1, 3) == "", **_SEARCH),
            "ValueError: search() got empty text as the value. A text search takes at least "
            'one character. Pass "\\x00" to find a blank character.',
        ),
        (
            lambda: search(txt.select(1, 3) == LiteralExpr(""), **_SEARCH),
            "TypeError: search() got the expression '' as value in a text search. Pass text, "
            "a Char tag or a pointer to one.",
        ),
        (
            lambda: search(txt.select(1, 3) != ds[1] + 1, **_SEARCH),
            "TypeError: search() got the expression (DS1 + 1) as value in a text search. "
            "Pass text, a Char tag or a pointer to one.",
        ),
        (
            lambda: search(ds.select(1, 3) == None, **_SEARCH),  # noqa: E711
            "TypeError: search() got None as value. Pass one tag, a pointer to one, a constant "
            "or an expression.",
        ),
        (
            lambda: search(ds.select(1, 3) == (ds[1] > 2), **_SEARCH),
            "TypeError: search() got the condition DS1 > 2 as value. Pass one tag, a pointer to "
            "one, a constant or an expression.",
        ),
        (
            lambda: search(ds.select(1, 3) == ds.select(4, 6), **_SEARCH),
            "TypeError: search() got the range DS4..DS6 of Int tags as value. Pass one tag, a "
            "pointer to one, a constant or an expression.",
        ),
        (
            lambda: search(c.select(1, 3) == 1, **_SEARCH),
            "TypeError: search() got the range C1..C3 of Bool tags in the comparison. Pass a "
            "range of Int, Dint, Real, Word or Char tags from .select().",
        ),
        (
            lambda: math(ds.select(1, 2), c[3]),
            "TypeError: math() got the range DS1..DS2 of Int tags as expression, and C3 holds a "
            "bit. Pass a number, a tag, a pointer to one or an expression.",
        ),
    ],
    ids=[
        "text-order",
        "text-order-with-pointers",
        "empty-text",
        "expression-text",
        "expression-of-numbers",
        "None",
        "condition",
        "range-value",
        "bool-range",
        "math-range-into-bool",
    ],
)
def test_a_form_that_click_cannot_hold_is_refused(build, message) -> None:
    assert _refusal(build) == message


# Form 6: a Real into a Word.  Form 7: text anywhere in a math() formula.

_REAL_INTO_WORD = (
    "A Math into a Word computes only whole numbers. "
    "Copy the Word tags into Int or Dint tags, write the Math into an Int, Dint or Real tag, "
    "then copy() the result"
)
_TEXT = "A Math reads only numbers. Copy the text into a number tag first, with copy(..., "
_IN_EXPRESSION = (
    "An expression reads only numbers. Copy the text into a number tag first, with "
    "copy(..., convert=to_value)."
)


@pytest.mark.parametrize(
    ("build", "message"),
    [
        (
            lambda: math(df[1], dh[2]),
            f"TypeError: math() got the Real tag DF1 as expression, and DH2 is a Word tag. "
            f"{_REAL_INTO_WORD} into DH2.",
        ),
        (
            lambda: math(ds[1] + df[2], yd[2]),
            f"TypeError: math() got the Real tag DF2 inside the expression, and YD2 is a Word "
            f"tag. {_REAL_INTO_WORD} into YD2.",
        ),
        (
            lambda: math(df.select(1, 3).sum(), dh[2]),
            f"TypeError: math() got the range DF1..DF3 of Real tags inside the expression, and "
            f"DH2 is a Word tag. {_REAL_INTO_WORD} into DH2.",
        ),
        (
            lambda: math(dh[1] * 1.5, dh[2]),
            f"TypeError: math() got the constant 1.5 inside the expression, and DH2 is a Word "
            f"tag. {_REAL_INTO_WORD} into DH2.",
        ),
        (
            lambda: math(sqrt(dh[1]), dh[2]),
            f"TypeError: math() got the expression sqrt(DH1) as expression, and DH2 is a Word "
            f"tag. {_REAL_INTO_WORD} into DH2.",
        ),
        (
            lambda: math(dh[1] ** 2, dh[2]),
            f"TypeError: math() got the expression (DH1 ** 2) as expression, and DH2 is a Word "
            f"tag. {_REAL_INTO_WORD} into DH2.",
        ),
        (
            lambda: math(txt[1], df[1]),
            f"TypeError: math() got the Char tag TXT1 as expression. {_TEXT}convert=to_value).",
        ),
        (
            lambda: math(ds[1] + txt[2], ds[3]),
            f"TypeError: The expression (DS1 + TXT2) got the Char tag TXT2. {_IN_EXPRESSION}",
        ),
        (
            lambda: math(txt[ds[100]], ds[3]),
            f"TypeError: math() got the Char pointer TXT[DS100] as expression. "
            f"{_TEXT}convert=to_value).",
        ),
        (
            lambda: math(txt.select(1, 2).sum(), df[3]),
            "TypeError: The expression TXT.select(1, 2).sum() got the range TXT1..TXT2 of Char "
            f"tags. {_IN_EXPRESSION}",
        ),
        (
            lambda: math(txt[1] & 0xF, dh[3]),
            f"TypeError: The expression (TXT1 & 15) got the Char tag TXT1. {_IN_EXPRESSION}",
        ),
        (
            # A Real bound gives a draw of 0, but CLICK still refuses the Char tag.
            lambda: math(randint(txt[1], 2.5), ds[3]),
            f"TypeError: The expression randint(TXT1, 2.5) got the Char tag TXT1. {_IN_EXPRESSION}",
        ),
        (
            lambda: math("5", ds[3]),
            "TypeError: math() got the text '5' as expression. A Math reads only numbers. Pass "
            "a number in its place.",
        ),
    ],
    ids=[
        "real-tag",
        "real-tag-in-formula",
        "real-range-sum",
        "fraction",
        "function",
        "power",
        "char-tag",
        "char-in-formula",
        "char-pointer",
        "char-range-sum",
        "char-in-hex",
        "char-in-randint-with-a-real-bound",
        "text-constant",
    ],
)
def test_a_math_that_click_cannot_hold_is_refused(build, message) -> None:
    assert _refusal(build) == message


@pytest.mark.parametrize("engine", _ENGINES)
def test_a_math_into_a_word_with_a_whole_real_constant_runs_alike(engine, monkeypatch) -> None:
    with Program(strict=False) as prog:
        with rung():
            copy(3, dh[1])
            math(dh[1] * 5.0, dh[2])
    assert _first_scan(prog, engine, (dh[2],), monkeypatch) == (15,)


# Form 5: outside a Math, a power of two ints past the double range is +/-Inf, as in a
# Math.  In the range it is exact.  pyrung does not compute a power that is surely past
# the range, because Python's exact ``5 ** 2147483647`` would take hours.

_SAME_POWER_CANCELS = ds[1] ** dd[1] - ds[1] ** dd[1] == 0


@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize(
    ("base", "exp", "condition", "expected"),
    [
        pytest.param(5, 2147483647, ds[1] ** dd[1] > 5, True, id="huge-exponent"),
        pytest.param(-5, 2147483647, ds[1] ** dd[1] < 0, True, id="negative-base-odd"),
        pytest.param(-5, 2147483646, ds[1] ** dd[1] > 0, True, id="negative-base-even"),
        pytest.param(2, 1039, ds[1] ** dd[1] > 5, True, id="past-1038-is-large"),
        # Inf - Inf is NaN, so only an exact power cancels.
        pytest.param(2, 1039, _SAME_POWER_CANCELS, False, id="past-1038-is-inf"),
        pytest.param(2, 1023, _SAME_POWER_CANCELS, True, id="exact"),
        pytest.param(2, 1024, _SAME_POWER_CANCELS, False, id="past-the-range-is-inf"),
        pytest.param(32767, 70, _SAME_POWER_CANCELS, False, id="small-exponent-past-the-range"),
        # The answer does not change with the exponent when the power meets a float.
        pytest.param(2, 1023, ds[1] ** dd[1] * 0.5 > 5, True, id="exact-meets-a-float"),
        pytest.param(2, 1024, ds[1] ** dd[1] * 0.5 > 5, True, id="past-the-range-meets-a-float"),
        pytest.param(2, 1100, ds[1] ** dd[1] * 0.5 > 5, True, id="inf-meets-a-float"),
        pytest.param(2, 0, ds[1] ** 2000 > 5, True, id="literal-exponent"),
        pytest.param(2, 0, ds[1] ** 2000 - ds[1] ** 2000 == 0, False, id="literal-exponent-inf"),
        pytest.param(2, 0, (ds[1] ** 1000) ** 2 > 5, True, id="exact-base"),
        pytest.param(2, 1031, ((0 - ds[1]) ** dd[1]) ** 3 < 0, True, id="base-past-doubles"),
    ],
)
def test_a_power_in_a_rung_condition_runs_alike(
    base, exp, condition, expected, engine, monkeypatch
) -> None:
    with Program(strict=False) as prog:
        with rung():
            copy(base, ds[1])
            copy(exp, dd[1])
        with rung(condition):
            out(c[2])
    assert _first_scan(prog, engine, (c[2],), monkeypatch) == (expected,)
