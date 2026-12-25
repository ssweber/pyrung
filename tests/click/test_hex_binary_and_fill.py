"""Check ``fill(0xF, ..., hex=True)`` and ``copy(0x1E, ..., convert=to_binary(hex=True))``.

A C2-03CPU on firmware 4.00 stored "F" in TXT1..TXT4 for ``fill(Fh,TXT1..TXT4)`` and left
the other TXT alone. The other refusals and the TXT counts are laddercodec's.
"""

from __future__ import annotations

import re
import warnings

import pytest
from laddercodec import CSV_HEADER

from pyrung import PLC, Block, Bool, Int, Program, TagType, copy, fill, rung
from pyrung.click import ClickBlocks, TagMap, ladder_to_pyrung, pyrung_to_ladder
from pyrung.click.ladder import LadderExportError
from pyrung.click.ladder.types import LadderBundle
from pyrung.click.validation import validate_click_program
from pyrung.core import CompiledPLC, out, system, to_ascii, to_binary
from pyrung.core.validation.render import declared_call
from tests.circuitpy.test_codegen import _on_every_backend
from tests.click.test_codegen import _contact_row
from tests.patching import patch_names

_blocks = ClickBlocks()
x, ds, txt = _blocks.x, _blocks.ds, _blocks.txt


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


def _findings(program: Program) -> list[str]:
    report = validate_click_program(program, TagMap({}, include_system=False))
    return [f.code for f in (*report.errors, *report.warnings, *report.hints)]


def _import(token: str) -> str:
    header = CSV_HEADER
    rows = (header, tuple(_contact_row("R", "X001", token)))
    return ladder_to_pyrung(LadderBundle(main_rows=rows, subroutine_rows=()))


def _round_trip(token: str) -> str:
    """Import *token*, run the code, and return the token that the export writes."""
    namespace: dict = {}
    exec(_import(token), namespace)
    return _export(namespace["logic"])


# fill(..., hex=True)


@pytest.mark.parametrize(("value", "char"), [(0x0, "0"), (0x9, "9"), (0xA, "A"), (0xF, "F")])
def test_every_backend_fills_the_digit(monkeypatch, value, char):
    chars = Block("Txt", TagType.CHAR, 1, 6)
    codes = [Int(f"Code{i}") for i in range(1, 7)]
    fault = Bool("Fault")
    with Program(strict=False) as program:
        with rung():
            copy("------", chars[1])
            fill(value, chars.select(2, 5), hex=True)
        with rung():
            for i, code in enumerate(codes, start=1):
                copy(chars[i], code, convert=to_ascii)
        with rung(system.fault.out_of_range):
            out(fault)
    expected = (ord("-"), *[ord(char)] * 4, ord("-"), False)
    results = _on_every_backend(program, monkeypatch, (*codes, fault), scans=1)
    assert results == {name: expected for name in results}


@pytest.mark.parametrize(
    ("value", "dest", "message"),
    [
        (0xE, txt.select(1, 4), 'reads Eh as the real 0.0. Write fill("E", ...)'),
        (0x10, txt.select(1, 4), "only one hex digit, an integer constant from 0 to 0xF"),
        (-1, txt.select(1, 4), "only one hex digit"),
        ("F", txt.select(1, 4), "only one hex digit"),
        (15.0, txt.select(1, 4), "only one hex digit"),
        (True, txt.select(1, 4), "only one hex digit"),
        (ds[1], txt.select(1, 4), "only one hex digit"),
        (0xF, ds.select(1, 4), "hex=True fills only Char tags"),
    ],
)
def test_a_hex_fill_refuses_anything_but_one_digit_into_txt(value, dest, message):
    with pytest.raises(ValueError, match=re.escape(message)) as refused:
        _build(lambda: fill(value, dest, hex=True))
    assert str(refused.value).isascii()


def test_a_finding_shows_the_hex_fill():
    (instruction,) = _build(lambda: fill(0xF, txt.select(1, 4), hex=True)).rungs[0]._instructions
    assert declared_call(instruction).text == "fill(0xF, TXT1..TXT4, hex=True)"


@pytest.mark.parametrize(
    ("value", "dest", "token"),
    [
        (0xF, txt.select(1, 4), "fill(Fh,TXT1..TXT4)"),
        (0x0, txt.select(1, 4), "fill(0h,TXT1..TXT4)"),
        (0xA, txt.select(999, 1000), "fill(Ah,TXT999..TXT1000)"),
    ],
)
def test_a_hex_fill_exports_and_round_trips(value, dest, token):
    program = _build(lambda: fill(value, dest, hex=True))
    assert _findings(program) == []
    assert _export(program) == token
    assert _round_trip(token) == token


def test_a_hex_fill_of_one_txt_is_refused_with_advice():
    program = _build(lambda: fill(0xF, txt.select(1, 1), hex=True))
    with pytest.raises(LadderExportError, match=re.escape('Write copy("F", ...) instead')):
        _export(program)


@pytest.mark.parametrize("token", ["fill(Fh,TXT1..TXT4)", "fill(fh,TXT1..TXT4,oneshot=1)"])
def test_the_import_of_a_hex_fill_runs(token):
    code = _import(token)
    assert "fill(0xF, txt.select(1, 4), hex=True" in code
    namespace: dict = {}
    exec(code, namespace)
    for runner in (PLC, CompiledPLC):
        plc = runner(namespace["logic"])
        patch_names(plc, {"X001": True, "TXT5": "-"})
        plc.step()
        tags = plc.current_state.tags
        assert [tags[f"TXT{i}"] for i in range(1, 6)] == ["F", "F", "F", "F", "-"]
        assert not tags.get(system.fault.out_of_range.name, False)


@pytest.mark.parametrize("token", ["fill(15,DS1..DS4)", "fill(Fh,DH1..DH4)", "fill(5,TXT1..TXT4)"])
def test_the_import_leaves_other_fills_alone(token):
    assert "hex=True" not in _import(token)


# to_binary(hex=True)


@pytest.mark.parametrize("value", [0xE, 0x1E, 0x41])
def test_hex_binary_stores_what_plain_binary_stores(value):
    hex_program = _build(lambda: copy(value, txt[1], convert=to_binary(hex=True)))
    plain_program = _build(lambda: copy(value, txt[1], convert=to_binary))
    for runner in (PLC, CompiledPLC):
        stored = []
        for program in (hex_program, plain_program):
            plc = runner(program)
            plc.patch({x[1]: True})
            plc.step()
            stored.append(plc.current_state.tags[txt[1].name])
        assert stored == [chr(value), chr(value)]


@pytest.mark.parametrize(
    ("value", "target", "message"),
    [
        (-1, txt[1], "only an integer constant from 0 to 65535"),
        (0x10000, txt[1], "only an integer constant from 0 to 65535"),
        (ds[1], txt[1], "only an integer constant, such as 0xF"),
        (0x8000, _blocks.df[1], "to_binary(hex=True) with the Real tag DF1 as the target"),
    ],
)
def test_hex_binary_needs_a_16_bit_constant_into_txt(value, target, message):
    with pytest.raises(ValueError, match=re.escape(message)) as refused:
        _build(lambda: copy(value, target, convert=to_binary(hex=True)))
    assert str(refused.value).isascii()


def test_to_binary_takes_only_hex():
    assert to_binary() is to_binary
    with pytest.raises(TypeError, match="to_binary takes only hex="):
        to_binary(suppress_zero=False)


def test_a_finding_shows_the_hex_binary():
    program = _build(lambda: copy(0x1E, txt[1], convert=to_binary(hex=True)))
    (instruction,) = program.rungs[0]._instructions
    assert declared_call(instruction).text == "copy(0x1E, TXT1, convert=to_binary(hex=True))"


@pytest.mark.parametrize(
    "token",
    [
        "copy(Fh,TXT1,convert=to_binary)",
        "copy(Eh,TXT1,convert=to_binary)",
        "copy(1Eh,TXT1,convert=to_binary)",
        "copy(10h,TXT1,convert=to_binary)",
        "copy(FFFFh,TXT[DS1],convert=to_binary)",
    ],
)
def test_a_hex_binary_copy_round_trips(token):
    code = _import(token)
    assert "convert=to_binary(hex=True))" in code
    assert _round_trip(token) == token


@pytest.mark.parametrize(("token", "value"), [("copy(fh,TXT1,convert=to_binary)", 0xF)])
def test_the_import_of_a_lower_case_hex_binary_exports_in_capitals(token, value):
    assert f"copy(0x{value:X}, " in _import(token)
    assert _round_trip(token) == "copy(Fh,TXT1,convert=to_binary)"


@pytest.mark.parametrize(
    ("value", "highest"),
    [(0xF, 999), (0xE, 999), (0x1E, 998), (0x10, 998), (0xFFFF, 996)],
)
def test_the_last_txt_counts_the_hex_spelling(value, highest):
    """CLICK counts one TXT for each character of the constant, ``h`` included."""

    def program_at(address: int) -> Program:
        return _build(lambda: copy(value, txt[address], convert=to_binary(hex=True)))

    assert _findings(program_at(highest)) == []
    assert "text-past-bank" in _findings(program_at(highest + 1))
    with pytest.raises(LadderExportError, match=f"Start it at TXT{highest} or lower"):
        _export(program_at(highest + 1))
