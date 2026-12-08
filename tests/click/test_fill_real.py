"""Check ``fill(1.5, txt.select(1, 4))``, a Fill of a real constant into TXTs.

CLICK accepts this Fill and runs it in a surprising way. pyrung runs it the same way and
warns. The expected text comes from a C2-03CPU on firmware 4.00 (reading b42). The CLICK
wrote the real's text with 7 digits after the point at each TXT of the range in turn. So
each TXT but the last kept the first character, and the whole text started at the last
TXT. No flag came on. The refusal of a range of one TXT is CLICK's (OBJ-012).

These were not read on a CLICK: a text that runs past TXT1000, a real with 7 or more digits
before the point, and a very small real.
"""

from __future__ import annotations

import re
import warnings

import pytest

from pyrung import PLC, Block, Bool, Program, TagType, copy, fill, out, rung, system
from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder
from pyrung.click.validation import CLK_FILL_REAL_PAST_RANGE, validate_click_program
from pyrung.core import CompiledPLC
from pyrung.core.analysis.write_sites import (
    instruction_partial_write_targets,
    instruction_write_targets,
)
from pyrung.core.instruction.data_transfer import fill_real_text
from tests.circuitpy.test_codegen import _on_every_backend
from tests.click.test_hex_binary_and_fill import _export, _import, _round_trip

_blocks = ClickBlocks()
x, y, ds, txt = _blocks.x, _blocks.y, _blocks.ds, _blocks.txt


def _build(write) -> Program:
    with Program(strict=False) as program:
        with rung(x[1]):
            write()
    return program


def _warnings(program: Program) -> list[str]:
    report = validate_click_program(program, TagMap({}, include_system=False))
    return [f.message for f in report.warnings if f.code == CLK_FILL_REAL_PAST_RANGE]


# What the CLICK stored (b42): the value, and the TXTs from the range's first on.
_PLC_READINGS = [
    (1.5, "1111.5000000"),
    (0.0, "0000.0000000"),
    (-2.5, "----2.5000000"),
    (123.456, "111123.4560013"),
]


@pytest.mark.parametrize(("value", "text"), _PLC_READINGS)
def test_every_backend_writes_what_a_click_wrote(monkeypatch, value, text):
    chars = Block("Txt", TagType.CHAR, 1, 20)
    fault = Bool("Fault")
    with Program(strict=False) as program:
        with rung():
            fill("*", chars.select(1, 20))
            fill(value, chars.select(1, 4))
        with rung(system.fault.out_of_range):
            out(fault)
    watch = [*(chars[i] for i in range(1, 21)), fault]
    expected = (*text.ljust(20, "*"), False)
    results = _on_every_backend(program, monkeypatch, watch, scans=1)
    assert results == {name: expected for name in results}


@pytest.mark.parametrize(("value", "text"), _PLC_READINGS)
def test_the_text_has_7_digits_of_a_32_bit_real(value, text):
    # The text of the last TXT on, from the CLICK's reading.
    assert fill_real_text(value) == text[3:]


def test_the_text_stops_at_the_end_of_the_block(monkeypatch):
    chars = Block("Txt", TagType.CHAR, 1, 8)
    with Program(strict=False) as program:
        with rung():
            fill(1.5, chars.select(1, 4))
    results = _on_every_backend(program, monkeypatch, list(chars.select(1, 8).tags()), scans=1)
    assert results == {name: tuple("1111.500") for name in results}


def test_the_text_stops_at_txt1000():
    program = _build(lambda: fill(1.5, txt.select(997, 1000)))
    for runner in (PLC, CompiledPLC):
        plc = runner(program)
        plc.patch({x[1]: True})
        plc.step()
        tags = plc.current_state.tags
        assert [tags.get(f"TXT{i}") for i in range(996, 1001)] == [None, "1", "1", "1", "1"]


@pytest.mark.parametrize(
    ("dest", "message"),
    [
        (
            lambda: txt.select(1, 1),
            "fill() got the real 1.5 and the range TXT1..TXT1 of Char tags as the target. "
            "CLICK's Fill refuses a range of one TXT (OBJ-012). Fill two or more, or copy() "
            "the real into the TXT with convert=to_text().",
        ),
        (
            lambda: txt.select(ds[1], ds[2]),
            "fill() got the real 1.5 and the range TXT[DS1..DS2] of Char tags as the target. "
            "A Fill of a real into Char tags needs a fixed range, such as txt.select(1, 4).",
        ),
    ],
    ids=["one TXT", "pointer range"],
)
def test_a_real_fill_needs_a_fixed_range_of_two_or_more(dest, message):
    with pytest.raises(ValueError, match=re.escape(message)):
        _build(lambda: fill(1.5, dest()))


@pytest.mark.parametrize("value", [float("nan"), float("inf"), 1e39])
def test_a_real_fill_needs_a_real_that_a_click_holds(value):
    with pytest.raises(ValueError, match="fill\\(\\) value"):
        _build(lambda: fill(value, txt.select(1, 4)))


@pytest.mark.parametrize(
    ("value", "dest", "token"),
    [
        (1.5, txt.select(1, 4), "fill(1.5,TXT1..TXT4)"),
        (0.0, txt.select(65, 68), "fill(0.0,TXT65..TXT68)"),
        (-2.5, txt.select(129, 132), "fill(-2.5,TXT129..TXT132)"),
    ],
)
def test_a_real_fill_exports_and_round_trips(value, dest, token):
    assert _export(_build(lambda: fill(value, dest))) == token
    assert _round_trip(token) == token


def _filled_text(program: Program) -> str:
    plc = PLC(program)
    plc.patch({"X001": True})
    plc.step()
    tags = plc.current_state.tags
    return "".join(tags.get(f"TXT{i}", "") for i in range(1, 30))


@pytest.mark.parametrize(
    ("value", "token", "text"),
    [
        (-0.0, "fill(0.0,TXT1..TXT4)", "0000.0000000"),
        (3.14159265, "fill(3.141593,TXT1..TXT4)", "3333.1415930"),
        (1.2345678, "fill(1.234568,TXT1..TXT4)", "1111.2345680"),
        (12345678.0, "fill(1.234568E+07,TXT1..TXT4)", "11112345680.0000000"),
    ],
)
def test_pyrung_runs_the_constant_that_the_export_writes(value, token, text):
    # The export keeps 7 significant digits, so the Fill runs the rounded constant.
    program = _build(lambda: fill(value, txt.select(1, 4)))
    assert _export(program) == token
    namespace: dict = {}
    exec(_import(token), namespace)
    assert _filled_text(program) == _filled_text(namespace["logic"]) == text


@pytest.mark.parametrize("token", ["fill(Eh,TXT1..TXT4)", "fill(eh,TXT1..TXT4)"])
def test_the_import_reads_eh_as_the_real_zero(token):
    # CLICK's Fill dialog saved Eh as 0.0, and the CLICK filled "0000.0000000" (b42).
    code = _import(token)
    assert "fill(0.0, txt.select(1, 4))" in code
    namespace: dict = {}
    exec(code, namespace)
    plc = PLC(namespace["logic"])
    plc.patch({"X001": True})
    plc.step()
    tags = plc.current_state.tags
    assert "".join(tags[f"TXT{i}"] for i in range(1, 13)) == "0000.0000000"
    assert _export(namespace["logic"]) == "fill(0.0,TXT1..TXT4)"


def test_the_warning_names_the_txts_past_the_range():
    program = _build(lambda: fill(1.5, txt.select(1, 4)))
    (message,) = _warnings(program)
    assert message == (
        "On a CLICK, this fill() of 1.5 writes TXT1..TXT12, 8 TXTs past the end of TXT1..TXT4."
    )


def test_the_warning_says_what_pyrung_drops_past_txt1000():
    program = _build(lambda: fill(1.5, txt.select(997, 1000)))
    (message,) = _warnings(program)
    assert message == (
        "On a CLICK, this fill() of 1.5 writes its text 8 TXTs past the end of "
        "TXT997..TXT1000, and past TXT1000 at the end of the bank. pyrung's block ends at "
        "TXT1000, so pyrung drops the last 8 characters."
    )


def test_the_warning_spells_the_constant_as_the_export_does():
    program = _build(lambda: fill(3.4e38, txt.select(1, 4)))
    (message,) = _warnings(program)
    assert message.startswith("On a CLICK, this fill() of 3.4E+38 writes ")
    assert _export(program) == "fill(3.4E+38,TXT1..TXT4)"


def test_the_warning_says_what_pyrung_drops_past_a_mapped_block():
    name = Block("Name", TagType.CHAR, 1, 8)
    program = _build(lambda: fill(1.5, name.select(1, 4)))
    tag_map = TagMap([name.map_to(txt.select(1, 8))], include_system=False)
    report = validate_click_program(program, tag_map)
    (message,) = [f.message for f in report.warnings if f.code == CLK_FILL_REAL_PAST_RANGE]
    assert message == (
        "On a CLICK, this fill() of 1.5 writes TXT1..TXT12, 8 TXTs past the end of "
        "TXT1..TXT4. pyrung's block ends at Name8, so pyrung drops the last 4 characters."
    )


def test_the_export_only_warns():
    program = _build(lambda: fill(1.5, txt.select(1, 4)))
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        bundle = pyrung_to_ladder(program, TagMap({}, include_system=False))
    assert bundle.main_rows[1][-1] == "fill(1.5,TXT1..TXT4)"
    assert any(CLK_FILL_REAL_PAST_RANGE in str(w.message) for w in caught)


def test_the_txts_past_the_range_are_write_targets():
    program = _build(lambda: fill(1.5, txt.select(1, 4)))
    (instruction,) = program.rungs[0]._instructions
    targets = instruction_write_targets(instruction)
    assert [getattr(t, "name", None) for t in targets[1:]] == [f"TXT{i}" for i in range(5, 13)]
    assert instruction_partial_write_targets(instruction) == ()


def test_cause_and_how_follow_the_txts_past_the_range():
    with Program(strict=False) as program:
        with rung(x[1]):
            fill(1.5, txt.select(1, 4))
        with rung(txt[12] == "0"):
            out(y[1])
        with rung(txt[12] == "5"):
            out(y[2])
    plc = PLC(program)
    assert plc.how(y[1]).reachable
    assert not plc.how(y[2]).reachable
    plc.patch({x[1]: True})
    plc.step()
    chain = plc.cause(y[1])
    assert chain is not None
    assert "TXT12" in str(chain)
    assert "X001" in str(chain)


def test_a_real_fill_builds_in_a_strict_program():
    with Program():
        with rung(x[1]):
            fill(1.5, txt.select(1, 4))
        with rung(txt[12] == "0"):
            copy(1, ds[1])
