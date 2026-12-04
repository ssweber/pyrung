"""Check ``hex=`` with a digit count, such as ``to_binary(hex=4)`` for CLICK's ``000Fh``.

CLICK 4.00 saved a Copy Binary of ``000Fh`` into TXT1 as typed (laddercodec's capture
``copy_number_txt`` case02). A count keeps those digits through import and export. It does
not change what the Copy or Fill writes. The refusals past TXT1000 are laddercodec's.
"""

from __future__ import annotations

import re
import warnings

import pytest

from pyrung import Block, Bool, Int, Program, TagType, copy, fill, rung
from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder
from pyrung.click.ladder import LadderExportError
from pyrung.core import out, system, to_ascii, to_binary, to_text
from pyrung.core.validation.render import declared_call
from tests.circuitpy.test_codegen import _on_every_backend
from tests.click.test_hex_binary_and_fill import _import, _round_trip

_blocks = ClickBlocks()
x, txt = _blocks.x, _blocks.txt

_TEXT = "to_text(suppress_zero=1,termination_code=none)"


def _build(write) -> Program:
    with Program(strict=False) as program:
        with rung(x[1]):
            write()
    return program


def _export(program: Program) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        bundle = pyrung_to_ladder(program, TagMap({}, include_system=False))
    return bundle.main_rows[1][-1]


@pytest.mark.parametrize(
    ("token", "generated"),
    [
        ("copy(Fh,TXT1,convert=to_binary)", "copy(0xF, TXT1, convert=to_binary(hex=True))"),
        ("copy(0Fh,TXT1,convert=to_binary)", "copy(0x0F, TXT1, convert=to_binary(hex=2))"),
        ("copy(000Fh,TXT1,convert=to_binary)", "copy(0x000F, TXT1, convert=to_binary(hex=4))"),
        ("copy(1Eh,TXT1,convert=to_binary)", "copy(0x1E, TXT1, convert=to_binary(hex=True))"),
        ("copy(01Eh,TXT1,convert=to_binary)", "copy(0x01E, TXT1, convert=to_binary(hex=3))"),
        (f"copy(Fh,TXT1,convert={_TEXT})", "convert=to_text(suppress_zero=True, hex=True))"),
        (f"copy(000Fh,TXT1,convert={_TEXT})", "convert=to_text(suppress_zero=True, hex=4))"),
        (f"copy(0Eh,TXT1,convert={_TEXT})", "convert=to_text(suppress_zero=True, hex=True))"),
        (f"copy(01Eh,TXT1,convert={_TEXT})", "convert=to_text(suppress_zero=True, hex=True))"),
        (f"copy(Eh,TXT1,convert={_TEXT})", "convert=to_text(suppress_zero=True, hex=1))"),
        (f"copy(1Eh,TXT1,convert={_TEXT})", "convert=to_text(suppress_zero=True, hex=2))"),
        (f"copy(00Eh,TXT1,convert={_TEXT})", "convert=to_text(suppress_zero=True, hex=3))"),
        ("fill(Fh,TXT1..TXT4)", "fill(0xF, txt.select(1, 4), hex=True)"),
    ],
)
def test_the_import_writes_a_count_only_when_hex_true_writes_other_digits(token, generated):
    assert generated in _import(token)
    assert _round_trip(token) == token


@pytest.mark.parametrize(
    "token",
    [
        "copy(000Fh,TXT1,convert=to_binary)",
        "copy(0000Fh,TXT[DS1],convert=to_binary)",
        f"copy(00ABh,TXT1,convert={_TEXT})",
        "copy(000Fh,TXT1,convert=to_text(suppress_zero=0,termination_code=$0D))",
    ],
)
def test_the_round_trip_keeps_the_leading_zeros(token):
    assert _round_trip(token) == token


def test_the_import_of_a_fill_with_leading_zeros_is_refused_at_build():
    """laddercodec refuses ``0Fh`` in a Fill into TXT, as CLICK's Fill takes one character."""
    code = _import("fill(0Fh,TXT1..TXT4)")
    assert "hex=2" in code
    with pytest.raises(ValueError, match="CLICK's Fill into TXT takes one hex digit"):
        exec(code, {})


@pytest.mark.parametrize(
    ("write", "spelling"),
    [
        (lambda: copy(0xF, txt[1], convert=to_binary(hex=4)), "000Fh"),
        (lambda: copy(0xF, txt[1], convert=to_binary(hex=1)), "Fh"),
        (lambda: copy(0xE, txt[1], convert=to_text(hex=1)), "Eh"),
        (lambda: copy(0xE, txt[1], convert=to_text(hex=True)), "0Eh"),
        (lambda: copy(0xAB, txt[1], convert=to_text(hex=5)), "000ABh"),
        (lambda: fill(0xF, txt.select(1, 4), hex=1), "Fh"),
    ],
)
def test_the_export_writes_exactly_the_count(write, spelling):
    assert re.match(rf"(copy|fill)\({spelling},", _export(_build(write)))


def test_hex_true_and_hex_1_are_different_converters():
    assert to_text(hex=True) != to_text(hex=1)
    assert to_binary(hex=True) != to_binary(hex=1)
    assert to_text(hex=4) == to_text(hex=4)


@pytest.mark.parametrize(
    ("make", "error", "message"),
    [
        (lambda: to_text(hex=0), ValueError, "got hex=0. hex= takes True, or the number"),
        (lambda: to_binary(hex=-2), ValueError, "got hex=-2. hex= takes True"),
        (lambda: to_binary(hex="4"), TypeError, "got hex='4'. hex= takes True"),
        (lambda: to_text(hex=1.5), TypeError, "got hex=1.5"),
        (
            lambda: _build(lambda: fill(0xF, txt.select(1, 4), hex=0)),
            ValueError,
            "fill() got hex=0",
        ),
    ],
)
def test_a_count_below_1_or_not_an_int_is_refused(make, error, message):
    with pytest.raises(error, match=re.escape(message)) as refused:
        make()
    assert str(refused.value).isascii()


@pytest.mark.parametrize(
    ("write", "message"),
    [
        (
            lambda: copy(0x1E, txt[1], convert=to_binary(hex=1)),
            "0x1E has 2 hex digits, and hex=1 writes only 1. Write hex=2 or more, or hex=True",
        ),
        (
            lambda: copy(0xFFFF, txt[1], convert=to_text(hex=3)),
            "0xFFFF has 4 hex digits, and hex=3 writes only 3.",
        ),
        (
            lambda: fill(0xF, txt.select(1, 4), hex=2),
            "CLICK's Fill into TXT takes one hex digit, such as Fh. Write hex=True",
        ),
    ],
)
def test_a_count_that_cannot_hold_the_constant_is_refused(write, message):
    with pytest.raises(ValueError, match=re.escape(message)) as refused:
        _build(write)
    assert str(refused.value).isascii()


def test_a_finding_shows_the_count():
    program = _build(lambda: copy(0xF, txt[1], convert=to_binary(hex=4)))
    (instruction,) = program.rungs[0]._instructions
    assert declared_call(instruction).text == "copy(0x000F, TXT1, convert=to_binary(hex=4))"
    program = _build(lambda: copy(0xF, txt[1], convert=to_text(hex=4, suppress_zero=False)))
    (instruction,) = program.rungs[0]._instructions
    assert (
        declared_call(instruction).text
        == "copy(0x000F, TXT1, convert=to_text(suppress_zero=False, hex=4))"
    )


@pytest.mark.parametrize(
    ("convert", "text"),
    [
        (to_text(hex=4), "F"),
        (to_text(hex=4, suppress_zero=False), "000F"),
        (to_binary(hex=4), "\x0f"),
    ],
)
def test_every_backend_writes_the_same_as_hex_true(monkeypatch, convert, text):
    chars = Block("Txt", TagType.CHAR, 1, 6)
    codes = [Int(f"Code{i}") for i in range(1, 7)]
    fault = Bool("Fault")
    with Program(strict=False) as program:
        with rung():
            copy("------", chars[1])
            copy(0xF, chars[1], convert=convert)
        with rung():
            for i, code in enumerate(codes, start=1):
                copy(chars[i], code, convert=to_ascii)
        with rung(system.fault.out_of_range):
            out(fault)
    expected = (*(ord(char) for char in text.ljust(6, "-")), False)
    results = _on_every_backend(program, monkeypatch, (*codes, fault), scans=1)
    assert results == {name: expected for name in results}


@pytest.mark.parametrize(
    ("make", "highest"),
    [
        (lambda address: copy(0xF, txt[address], convert=to_binary(hex=4)), 996),
        (lambda address: copy(0xF, txt[address], convert=to_binary(hex=2)), 998),
        (lambda address: copy(0xF, txt[address], convert=to_text(hex=4)), 996),
        (lambda address: copy(0xE, txt[address], convert=to_text(hex=1)), 999),
    ],
)
def test_the_last_txt_counts_the_digits_of_the_count(make, highest):
    """CLICK counts one TXT for each character of the constant as saved, ``h`` included."""
    from pyrung.click.validation import validate_click_program

    def findings(address: int) -> list[str]:
        report = validate_click_program(
            _build(lambda: make(address)), TagMap({}, include_system=False)
        )
        return [f.code for f in (*report.errors, *report.warnings, *report.hints)]

    assert "text-past-bank" not in findings(highest)
    assert "text-past-bank" in findings(highest + 1)
    with pytest.raises(LadderExportError, match="TXT1000"):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            pyrung_to_ladder(_build(lambda: make(highest + 1)), TagMap({}, include_system=False))
