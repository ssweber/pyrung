"""Check a Copy of a hex constant into TXT, ``copy(0xF, TXT1, convert=to_text(hex=True))``.

The expected characters, the saved end address and the refusals are what CLICK 4.00 and a
C2-03CPU did with ``Fh``, ``10h``, ``ABh`` and ``FFFFh``, and with pasted ``Eh``, ``1Eh``
and ``AEh``.
"""

from __future__ import annotations

import re
import warnings

import pytest
from laddercodec import Code, Copy

from pyrung import PLC, Block, Bool, Int, Program, TagType, copy, rung
from pyrung.click import (
    ClickBlocks,
    TagMap,
    ladder_to_pyrung,
    ladder_to_pyrung_project,
    pyrung_to_ladder,
)
from pyrung.click.ladder import LadderExportError
from pyrung.click.ladder.instructions import hex_text_spelling
from pyrung.click.ladder.types import LadderBundle
from pyrung.click.validation import CLK_TEXT_PAST_BANK, validate_click_program
from pyrung.click.validation.families.copy import _copy_kwargs, refusals_of
from pyrung.core import CompiledPLC, out, system, to_ascii, to_text
from pyrung.core.analysis.write_sites import instruction_write_targets
from pyrung.core.validation.render import declared_call
from tests.circuitpy.test_codegen import _on_every_backend
from tests.click.test_codegen import _GRID_WIDTH, _make_row

_blocks = ClickBlocks()
x, ds, dh, df, txt = _blocks.x, _blocks.ds, _blocks.dh, _blocks.df, _blocks.txt


def _program(value, target=None, **options) -> Program:
    with Program(strict=False) as program:
        with rung(x[1]):
            copy(
                value,
                txt[1] if target is None else target,
                convert=to_text(hex=True, **options),
            )
    return program


def _export(program: Program, *, allow=()) -> LadderBundle:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return pyrung_to_ladder(program, TagMap({}, include_system=False), allow=allow)


def _findings(program: Program) -> list[str]:
    report = validate_click_program(program, TagMap({}, include_system=False))
    return [f.code for f in (*report.errors, *report.warnings, *report.hints)]


def _import(token: str) -> str:
    header = ("marker", *(f"c{i}" for i in range(_GRID_WIDTH - 2)), "AF")
    rows = (header, tuple(_make_row("R", {0: "X001"}, token)))
    return ladder_to_pyrung(LadderBundle(main_rows=rows, subroutine_rows=()))


@pytest.mark.parametrize(
    ("value", "options", "text"),
    [
        (0x0, {}, "0"),
        (0x0, {"suppress_zero": False}, "0000"),
        (0xF, {}, "F"),
        (0xF, {"suppress_zero": False}, "000F"),
        (0x10, {}, "10"),
        (0x10, {"suppress_zero": False}, "0010"),
        (0xAB, {}, "AB"),
        (0xAB, {"suppress_zero": False}, "00AB"),
        (0xE, {}, "E"),
        (0xE, {"suppress_zero": False}, "000E"),
        (0x1E, {}, "1E"),
        (0x1E, {"suppress_zero": False}, "001E"),
        (0xAE, {}, "AE"),
        (0xAE, {"suppress_zero": False}, "00AE"),
        (0xFFFF, {}, "FFFF"),
        (0xFFFF, {"suppress_zero": False}, "FFFF"),
        (0xF, {"termination_code": "$0D"}, "F\r"),
        (0xF, {"termination_code": "$0D", "suppress_zero": False}, "000F\r"),
    ],
)
def test_every_backend_writes_the_hex_text(monkeypatch, value, options, text):
    chars = Block("Txt", TagType.CHAR, 1, 6)
    codes = [Int(f"Code{i}") for i in range(1, 7)]
    fault = Bool("Fault")
    with Program(strict=False) as program:
        with rung():
            copy("------", chars[1])
            copy(value, chars[1], convert=to_text(hex=True, **options))
        with rung():
            for i, code in enumerate(codes, start=1):
                copy(chars[i], code, convert=to_ascii)
        with rung(system.fault.out_of_range):
            out(fault)
    watch = (*codes, fault)
    expected = (*(ord(char) for char in text.ljust(6, "-")), False)
    results = _on_every_backend(program, monkeypatch, watch, scans=1)
    assert results == {name: expected for name in results}


@pytest.mark.parametrize("runner", [PLC, CompiledPLC])
def test_characters_past_txt1000_are_dropped_with_no_flag(runner):
    plc = runner(_program(0xF, txt[999], suppress_zero=False))
    plc.patch({x[1]: True, txt[998]: "-"})
    plc.step()
    tags = plc.current_state.tags
    assert [tags[txt[n].name] for n in (998, 999, 1000)] == ["-", "0", "0"]
    assert not tags.get(system.fault.out_of_range.name, False)
    assert not tags.get(system.fault.address_error.name, False)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (-1, "only an integer constant from 0 to 65535"),
        (0x10000, "only an integer constant from 0 to 65535"),
        (15.0, "only an integer constant, such as 0xF"),
        (ds[1], "only an integer constant, such as 0xF"),
        (dh[1], "only an integer constant, such as 0xF"),
        (df[1], "only an integer constant, such as 0xF"),
        (ds[ds[1]], "only an integer constant, such as 0xF"),
        (True, "writes no Bool into a Char tag"),
        ("F", "to_text() reads a number, not text"),
        (ds[1] + 1, "writes no expression into a Char tag"),
    ],
)
def test_only_an_integer_constant_of_16_bits_builds(value, message):
    with pytest.raises(ValueError, match=re.escape(message)) as refused:
        _program(value)
    assert str(refused.value).isascii()


def test_hex_into_a_number_is_refused():
    with pytest.raises(ValueError, match=r"to_text\(\) stores only into a Char tag"):
        _program(0xF, ds[1])


def test_hex_and_exponential_are_refused_together():
    with pytest.raises(ValueError, match="hex=True and exponential=True"):
        to_text(hex=True, exponential=True)


def test_a_finding_prints_the_option():
    (instruction,) = _program(0xF, termination_code="$0D").rungs[0]._instructions
    call = declared_call(instruction)
    assert call.text == "copy(0xF, TXT1, convert=to_text(hex=True, termination_code='$0D'))"


def test_analysis_counts_the_characters_that_the_copy_writes():
    for options, count in (({}, 2), ({"suppress_zero": False}, 4)):
        (instruction,) = _program(0x10, **options).rungs[0]._instructions
        names = [tag.name for tag in instruction_write_targets(instruction)]
        assert [n for n in names if n.startswith("TXT")] == [f"TXT{i + 1}" for i in range(count)]


@pytest.mark.parametrize(
    ("value", "options", "token"),
    [
        (0xF, {}, "copy(Fh,TXT1,convert=to_text(suppress_zero=1,termination_code=none))"),
        (
            0xAB,
            {"suppress_zero": False},
            "copy(ABh,TXT1,convert=to_text(suppress_zero=0,termination_code=none))",
        ),
        (0x0, {}, "copy(0h,TXT1,convert=to_text(suppress_zero=1,termination_code=none))"),
    ],
)
def test_the_export_round_trips(value, options, token):
    program = _program(value, **options)
    assert _findings(program) == []
    bundle = _export(program)
    assert bundle.main_rows[1][-1] == token
    code = ladder_to_pyrung(bundle)
    suppress = options.get("suppress_zero", True)
    assert f"copy(0x{value:X}, TXT1, convert=to_text(suppress_zero={suppress}, hex=True))" in code
    namespace: dict = {}
    exec(code, namespace)
    assert _export(namespace["logic"]).main_rows[1][-1] == token


@pytest.mark.parametrize(
    ("token", "generated"),
    [
        (
            "copy(000Fh,TXT1,convert=to_text(suppress_zero=0,termination_code=none))",
            "to_text(suppress_zero=False, hex=True)",
        ),
        ("copy(Fh,TXT1,convert=to_text())", "to_text(hex=True)"),
        (
            "copy(fh,TXT1,convert=to_text(suppress_zero=1,termination_code=$0D))",
            'to_text(suppress_zero=True, termination_code="$0D", hex=True)',
        ),
        (
            "copy(Fh,TXT[DS1],convert=to_text(suppress_zero=1,termination_code=none))",
            "to_text(suppress_zero=True, hex=True)",
        ),
    ],
)
def test_the_import_keeps_the_hex_text(token, generated):
    code = _import(token)
    assert f"convert={generated})" in code
    exec(code, {})


@pytest.mark.parametrize(
    "token",
    [
        "copy(15,TXT1,convert=to_text(suppress_zero=1,termination_code=none))",
        "copy(Fh,TXT1,convert=to_binary)",
        "copy(Eh,TXT1,convert=to_binary)",
        "copy(Fh,DH1)",
        "copy(Eh,DH1)",
    ],
)
def test_the_import_leaves_other_copies_alone(token):
    assert "hex=True" not in _import(token)


@pytest.mark.parametrize("constant", ["Eh", "eh", "0Eh", "1E5h", "AEh", "CAFEh"])
@pytest.mark.parametrize("target", ["TXT1", "TXT[DS1]"])
def test_the_import_reads_a_constant_with_an_e_as_hex(constant, target):
    code = _import(
        f"copy({constant},{target},convert=to_text(suppress_zero=1,termination_code=none))"
    )
    value = int(constant[:-1], 16)
    assert [int(v, 16) for v in re.findall(r"copy\((0x[0-9A-Fa-f]+), ", code)] == [value]
    assert "convert=to_text(suppress_zero=True, hex=True))" in code
    exec(code, {})


@pytest.mark.parametrize("target", ["TXT1", "TXT[DS1]"])
@pytest.mark.parametrize("constant", ["Fh", "000Fh", "Eh", "FFFFh"])
def test_the_import_reads_a_bare_copy_as_suppress_zero(constant, target):
    code = _import(f"copy({constant},{target},oneshot=1)")
    assert "oneshot=True, convert=to_text(hex=True))" in code
    exec(code, {})


def test_the_import_of_a_bare_copy_runs():
    namespace: dict = {}
    exec(_import("copy(AEh,TXT1)"), namespace)
    plc = PLC(namespace["logic"])
    plc.patch({"X001": True})
    plc.step()
    assert "".join(plc.current_state.tags[f"TXT{i}"] for i in (1, 2)) == "AE"


def test_a_project_import_of_a_bare_copy_imports_to_text(tmp_path):
    header = ("marker", *(f"c{i}" for i in range(_GRID_WIDTH - 2)), "AF")
    rows = (header, tuple(_make_row("R", {0: "X001"}, "copy(Fh,TXT1)")))
    bundle = LadderBundle(main_rows=rows, subroutine_rows=())
    ladder_to_pyrung_project(bundle, output_dir=tmp_path)
    main = next(p for p in tmp_path.rglob("*.py") if "hex=True" in p.read_text("utf-8"))
    assert re.search(r"import[^#]*\bto_text\b", main.read_text("utf-8"))


def test_the_export_of_a_termination_code_needs_allow():
    # laddercodec 0.5.1 refuses this Copy. A CLICK accepts it.
    program = _program(0xF, termination_code="$0D")
    assert _findings(program) == ["option-not-offered"]
    with pytest.raises(LadderExportError, match="option-not-offered"):
        _export(program)
    token = _export(program, allow=("option-not-offered",)).main_rows[1][-1]
    assert token == "copy(Fh,TXT1,convert=to_text(suppress_zero=1,termination_code=$0D))"
    assert 'termination_code="$0D", hex=True)' in _import(token)


def test_a_finding_shows_the_constant_in_hex():
    program = _program(0xCAFE, txt[1000])
    report = validate_click_program(program, TagMap({}, include_system=False))
    found = (*report.errors, *report.warnings, *report.hints)
    (finding,) = [f for f in found if f.code == Code.TEXT_PAST_BANK]
    assert "copy(0xCAFE, TXT1000, convert=to_text(hex=True))" in str(finding)


@pytest.mark.parametrize(
    ("token", "message"),
    [
        ("copy(10000h,TXT1,convert=to_text(suppress_zero=1))", r"0h\.\.FFFFh"),
        ("copy(10000h,TXT1)", r"0h\.\.FFFFh"),
        ("copy(10000h,TXT[DS1])", r"0h\.\.FFFFh"),
        ("copy(Fh,TXT1,convert=to_text(exponential=1))", "needs a Real source"),
    ],
)
def test_the_import_refuses_a_copy_that_click_does_not_have(token, message):
    with pytest.raises(ValueError, match=message):
        _import(token)


@pytest.mark.parametrize(
    ("value", "spelling"),
    [
        (0xE, "0Eh"),
        (0x1E, "01Eh"),
        (0x2E0, "2E0h"),
        (0x1E5, "1E5h"),
        (0xE0, "E0h"),
        (0xAE, "AEh"),
        (0x1AE, "1AEh"),
        (0xCAFE, "CAFEh"),
        (0xFFFE, "FFFEh"),
        # A CLICK has not run these two. laddercodec accepts them.
        (0x123E, "123Eh"),
        (0xEEEE, "EEEEh"),
    ],
)
@pytest.mark.parametrize("suppress", [True, False])
def test_the_export_of_a_constant_with_an_e_round_trips(value, spelling, suppress):
    program = _program(value, suppress_zero=suppress)
    assert _findings(program) == []
    bundle = _export(program)
    assert bundle.main_rows[1][-1].startswith(f"copy({spelling},TXT1,")
    namespace: dict = {}
    exec(ladder_to_pyrung(bundle), namespace)
    (instruction,) = namespace["logic"].rungs[0]._instructions
    assert instruction.source.value == value
    assert instruction.convert.hex
    assert _export(namespace["logic"]).main_rows == bundle.main_rows


def test_laddercodec_accepts_every_exported_spelling():
    (instruction,) = _program(0xF).rungs[0]._instructions
    kwargs = _copy_kwargs(instruction, instruction.source)
    refused = [
        spelling
        for spelling in map(hex_text_spelling, range(0x10000))
        if "E" in spelling and refusals_of(lambda s=spelling: Copy(source=s, dest="TXT1", **kwargs))
    ]
    assert refused == []


@pytest.mark.parametrize(
    ("value", "highest"),
    [(0xF, 999), (0xE, 998), (0x1E, 997), (0x10, 998), (0xAB, 998), (0xFFFF, 996)],
)
def test_the_last_txt_counts_the_constant_as_click_saves_it(value, highest):
    # CLICK saves Fh into TXT1 with TXT2 as its last TXT, and FFFFh with TXT5. It refused Fh
    # into TXT1000, which would end at TXT1001. Eh and 1Eh count the zero that the export adds.
    assert Code.TEXT_PAST_BANK not in _findings(_program(value, txt[highest], suppress_zero=False))
    program = _program(value, txt[highest + 1], suppress_zero=False)
    assert Code.TEXT_PAST_BANK in _findings(program)
    with pytest.raises(LadderExportError, match="runs past TXT1000"):
        _export(program, allow=(Code.TEXT_PAST_BANK,))


def test_text_that_loses_characters_past_txt1000_warns_and_exports():
    program = _program(0xF, txt[999], suppress_zero=False)
    assert _findings(program) == [CLK_TEXT_PAST_BANK]
    assert _export(program).main_rows[1][-1].startswith("copy(Fh,TXT999,")
