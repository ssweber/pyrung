"""Check ``copy(..., convert=to_binary(termination_code="$0D"))``.

The PLC readings come from a C2-03CPU on firmware 4.00 (clicknick
``buildbot/jobs/plc-questions/b43``). A Copy Binary into TXTa with termination code $0D
wrote the value's low byte into TXTa and 0D into TXTa+1. It wrote no other TXT and set no
flag, even for 4142h. CLICK saved each constant as typed, and its last TXT counts the
characters typed. The refusals past TXT1000 are laddercodec's, which match that count.
"""

from __future__ import annotations

import warnings

import pytest

from pyrung import Block, Bool, Char, Int, Program, TagType, copy, fill, rung
from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder
from pyrung.click.ladder import LadderExportError
from pyrung.click.validation import validate_click_program
from pyrung.core import out, system, to_ascii, to_binary, to_text
from pyrung.core.analysis.write_sites import instruction_write_targets
from pyrung.core.validation.render import declared_call
from tests.circuitpy.test_codegen import _on_every_backend
from tests.click.test_hex_binary_and_fill import _import, _round_trip

_blocks = ClickBlocks()
x, ds, dd, txt = _blocks.x, _blocks.ds, _blocks.dd, _blocks.txt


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


#: Each b43 row: the constant as CLICK saved it, the pyrung call, and the byte in TXTa.
_B43_ROWS = [
    ("Fh", lambda dest: copy(0xF, dest, convert=to_binary(hex=True, termination_code="$0D")), 0x0F),
    ("15", lambda dest: copy(15, dest, convert=to_binary(termination_code="$0D")), 0x0F),
    ("000Fh", lambda dest: copy(0xF, dest, convert=to_binary(hex=4, termination_code="$0D")), 0x0F),
    (
        "1Eh",
        lambda dest: copy(0x1E, dest, convert=to_binary(hex=True, termination_code="$0D")),
        0x1E,
    ),
    (
        "4142h",
        lambda dest: copy(0x4142, dest, convert=to_binary(hex=True, termination_code="$0D")),
        0x42,
    ),
]


@pytest.mark.parametrize(("saved", "write", "byte"), _B43_ROWS, ids=[row[0] for row in _B43_ROWS])
def test_every_backend_writes_the_byte_then_the_code(monkeypatch, saved, write, byte):
    """PLC reading: the low byte goes into TXTa, 0D into TXTa+1, and nothing else changes."""
    chars = Block("Txt", TagType.CHAR, 1, 5)
    codes = [Int(f"Code{i}") for i in range(1, 6)]
    fault = Bool("Fault")
    with Program(strict=False) as program:
        with rung():
            copy("-----", chars[1])
            write(chars[2])
        with rung():
            for i, code in enumerate(codes, start=1):
                copy(chars[i], code, convert=to_ascii)
        with rung(system.fault.out_of_range):
            out(fault)
    expected = (ord("-"), byte, 0x0D, ord("-"), ord("-"), False)
    results = _on_every_backend(program, monkeypatch, (*codes, fault), scans=1)
    assert results == {name: expected for name in results}


def test_a_register_source_writes_its_low_byte_then_the_code(monkeypatch):
    """A register past one byte loses its high byte with no flag, as plain to_binary does.

    b43 read constants only. A register follows the same rule.
    """
    chars = Block("Txt", TagType.CHAR, 1, 4)
    codes = [Int(f"Code{i}") for i in range(1, 5)]
    value = Int("Value", default=0x4142)
    fault = Bool("Fault")
    with Program(strict=False) as program:
        with rung():
            copy("----", chars[1])
            copy(value, chars[1], convert=to_binary(termination_code=13))
        with rung():
            for i, code in enumerate(codes, start=1):
                copy(chars[i], code, convert=to_ascii)
        with rung(system.fault.out_of_range):
            out(fault)
    expected = (0x42, 0x0D, ord("-"), ord("-"), False)
    results = _on_every_backend(program, monkeypatch, (*codes, fault), scans=1)
    assert results == {name: expected for name in results}


def test_the_code_past_the_last_txt_is_dropped(monkeypatch):
    """The byte lands in the last TXT of the block, and the code is dropped with no flag."""
    chars = Block("Txt", TagType.CHAR, 1, 2)
    codes = [Int(f"Code{i}") for i in range(1, 3)]
    fault = Bool("Fault")
    with Program(strict=False) as program:
        with rung():
            copy("--", chars[1])
            copy(0x41, chars[2], convert=to_binary(termination_code="$0D"))
        with rung():
            for i, code in enumerate(codes, start=1):
                copy(chars[i], code, convert=to_ascii)
        with rung(system.fault.out_of_range):
            out(fault)
    results = _on_every_backend(program, monkeypatch, (*codes, fault), scans=1)
    assert results == {name: (ord("-"), 0x41, False) for name in results}


def test_a_char_in_no_block_sets_the_flag_and_writes_nothing(monkeypatch):
    """A Char that is in no block has no next TXT for the code."""
    source = Int("Source", default=65)
    msg = Char("Msg")
    fault = Bool("Fault")
    with Program(strict=False) as program:
        with rung():
            copy(source, msg, convert=to_binary(termination_code=13))
        with rung(system.fault.out_of_range):
            out(fault)
    results = _on_every_backend(program, monkeypatch, (msg, fault), scans=1)
    assert results == {name: (msg.default, True) for name in results}


@pytest.mark.parametrize("saved", [row[0] for row in _B43_ROWS])
def test_the_b43_tokens_import_and_export_unchanged(saved):
    """PLC reading: CLICK saved each constant as typed, and laddercodec reads this token."""
    token = f"copy({saved},TXT101,convert=to_binary(termination_code=$0D))"
    assert _round_trip(token) == token


@pytest.mark.parametrize(
    ("token", "call"),
    [
        (
            "copy(Fh,TXT1,convert=to_binary(termination_code=$0D))",
            'copy(0xF, TXT1, convert=to_binary(hex=True, termination_code="$0D"))',
        ),
        (
            "copy(000Fh,TXT1,convert=to_binary(termination_code=$0D))",
            'copy(0x000F, TXT1, convert=to_binary(hex=4, termination_code="$0D"))',
        ),
        (
            "copy(15,TXT1,convert=to_binary(termination_code=$0D))",
            'copy(15, TXT1, convert=to_binary(termination_code="$0D"))',
        ),
        (
            "copy(DS1,TXT1,convert=to_binary(termination_code=$0D))",
            'copy(DS1, TXT1, convert=to_binary(termination_code="$0D"))',
        ),
    ],
)
def test_import_writes_the_keyword(token, call):
    assert call in _import(token)


def test_a_register_source_round_trips():
    token = "copy(DS1,TXT1,convert=to_binary(termination_code=$0D))"
    assert _round_trip(token) == token


@pytest.mark.parametrize(
    "token",
    [
        "copy(DS1,TXT1,convert=to_binary(suppress_zero=1))",
        "copy(DS1,TXT1,convert=to_binary(termination_code=13))",
    ],
)
def test_import_refuses_other_options(token):
    with pytest.raises(ValueError, match="to_binary"):
        _import(token)


def test_import_reads_termination_code_none_as_no_code():
    # laddercodec reads termination_code=none as no code and writes the cell as to_binary.
    token = "copy(DS1,TXT1,convert=to_binary(termination_code=none))"
    assert _import(token) == _import("copy(DS1,TXT1,convert=to_binary)")


@pytest.mark.parametrize("code", ["$0D", "\r", 13], ids=["dollar", "char", "int"])
def test_export_writes_the_code_as_click_does(code):
    program = _build(lambda: copy(ds[1], txt[1], convert=to_binary(termination_code=code)))
    assert _export(program) == "copy(DS1,TXT1,convert=to_binary(termination_code=$0D))"


@pytest.mark.parametrize(
    ("make", "highest"),
    [
        (lambda a: copy(0xF, txt[a], convert=to_binary(hex=True, termination_code="$0D")), 999),
        (lambda a: copy(15, txt[a], convert=to_binary(termination_code="$0D")), 999),
        (lambda a: copy(0xF, txt[a], convert=to_binary(hex=4, termination_code="$0D")), 996),
        (lambda a: copy(0x4142, txt[a], convert=to_binary(hex=True, termination_code="$0D")), 996),
    ],
)
def test_the_last_txt_counts_the_saved_constant(make, highest):
    """PLC reading: CLICK's last TXT is TXTa plus the characters typed, less one."""
    assert "text-past-bank" not in _findings(_build(lambda: make(highest)))
    assert "text-past-bank" in _findings(_build(lambda: make(highest + 1)))
    with pytest.raises(LadderExportError, match="TXT1000"):
        _export(_build(lambda: make(highest + 1)))


def test_a_register_into_the_last_txt_warns_that_the_code_is_dropped():
    findings = _findings(
        _build(lambda: copy(ds[1], txt[1000], convert=to_binary(termination_code=13)))
    )
    assert "CLK_TEXT_PAST_BANK" in findings
    assert "CLK_TEXT_PAST_BANK" not in _findings(
        _build(lambda: copy(ds[1], txt[999], convert=to_binary(termination_code=13)))
    )


def test_analysis_counts_the_second_txt():
    for options, names in (({}, ["TXT1"]), ({"termination_code": "$0D"}, ["TXT1", "TXT2"])):
        program = _build(lambda o=options: copy(ds[1], txt[1], convert=to_binary(**o)))
        (instruction,) = program.rungs[0]._instructions
        written = [tag.name for tag in instruction_write_targets(instruction)]
        assert [n for n in written if n.startswith("TXT")] == names


def test_a_finding_prints_the_option():
    program = _build(lambda: copy(0xF, txt[1], convert=to_binary(hex=4, termination_code="$0D")))
    (instruction,) = program.rungs[0]._instructions
    call = declared_call(instruction).text
    assert call == "copy(0x000F, TXT1, convert=to_binary(hex=4, termination_code='$0D'))"


def test_the_build_refuses_a_code_into_a_number():
    with pytest.raises(ValueError, match="needs a Char target"):
        _build(lambda: copy(1.5, dd[1], convert=to_binary(termination_code="$0D")))


@pytest.mark.parametrize(
    ("options", "error", "match"),
    [
        ({"suppress_zero": False}, TypeError, "to_binary takes only hex= and termination_code="),
        ({"termination_code": 200}, ValueError, "0..127"),
        ({"termination_code": "AB"}, ValueError, "single character"),
        ({"termination_code": 1.5}, TypeError, "int, str, or None"),
    ],
)
def test_to_binary_refuses_bad_options(options, error, match):
    with pytest.raises(error, match=match):
        to_binary(**options)


def test_a_code_of_none_is_plain_to_binary():
    assert to_binary(termination_code=None) == to_binary


@pytest.mark.parametrize(
    ("make", "match"),
    [
        (
            lambda: copy(40000, _blocks.df[1], convert=to_binary(hex=4)),
            "hex=4 stores only into a Char",
        ),
        (lambda: copy(ds[1], txt[1], convert=to_binary(hex=4)), "Remove hex=4"),
        (lambda: copy(0x10000, txt[1], convert=to_binary(hex=5)), "hex=5 accepts only"),
        (lambda: copy(0xF, txt[1], convert=to_text(hex=4, exponential=True)), "got hex=4 and"),
        (lambda: fill(0xF, ds.select(1, 4), hex=1), "hex=1 fills only Char tags"),
        (lambda: fill(0x1F, txt.select(1, 4), hex=1), "hex=1 accepts only one hex digit"),
    ],
)
def test_a_refusal_names_the_count_that_you_wrote(make, match):
    with pytest.raises(ValueError, match=match):
        _build(make)
