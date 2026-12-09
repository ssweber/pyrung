"""Warn mode does not hide a fault that the export refuses even when its code is allowed.

Most findings let the program through once the caller passes the code to ``allow=``. These
faults have no CLICK form to write, so the export refuses them either way. Validation
reports each one as an error in both modes.
"""

from __future__ import annotations

import pytest

from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder, receive, send
from pyrung.click.ladder import LadderExportError
from pyrung.click.validation import validate_click_program
from pyrung.click.validation.findings import _NEVER_EXPORTED
from pyrung.core import (
    Block,
    Int,
    Or,
    Program,
    TagType,
    branch,
    event_drum,
    forloop,
    immediate,
    rung,
    search,
    shift,
    to_binary,
    to_text,
)
from pyrung.core.expression import LiteralExpr
from pyrung.core.program import blockcopy, copy, latch, math, out, toggle

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()


def _two_texts_read_two_ways():
    with Program(strict=False) as logic:
        with rung(LiteralExpr('A"=="B') == LiteralExpr("C")):
            out(c[1])
    return logic, TagMap()


def _copy_range_gap():
    with Program() as logic:
        with rung():
            blockcopy(y.select(1, 21), c.select(1, 17))
    return logic, TagMap()


def _math_range_gap():
    values = Block("V", TagType.INT, 1, 3)
    result = Int("Result")
    with Program() as logic:
        with rung():
            math(values.select(1, 3).max(), result)
    mapping = TagMap(
        {values[1]: ds[1], values[2]: ds[2], values[3]: ds[5], result: ds[10]},
        include_system=False,
    )
    return logic, mapping


def _wide_constant_into_a_hex_register():
    with Program() as logic:
        with rung():
            copy(70000, dh[1])
    return logic, TagMap()


def _text_past_the_bank():
    with Program() as logic:
        with rung():
            copy("a" * 10, txt[999])
    return logic, TagMap()


def _binary_past_the_bank():
    with Program() as logic:
        with rung():
            copy(10, txt[1000], convert=to_binary)
    return logic, TagMap()


_FORMS = {
    "compare of two texts that reads two ways": _two_texts_read_two_ways,
    "block copy range with a gap": _copy_range_gap,
    "math range with a gap": _math_range_gap,
    "wide constant into a hex register": _wide_constant_into_a_hex_register,
    "copy text past TXT1000": _text_past_the_bank,
    "copy binary past TXT1000": _binary_past_the_bank,
}


def _codes(report):
    return {finding.code for finding in (*report.errors, *report.warnings, *report.hints)}


@pytest.mark.parametrize("form", _FORMS)
def test_the_export_refuses_the_fault_when_every_code_it_takes_is_allowed(form):
    logic, mapping = _FORMS[form]()
    codes = _codes(validate_click_program(logic, mapping, mode="strict"))
    assert codes
    with pytest.raises(LadderExportError):
        pyrung_to_ladder(logic, mapping, allow=sorted(codes - _NEVER_EXPORTED))


@pytest.mark.parametrize("form", _FORMS)
def test_warn_mode_reports_the_fault_as_an_error(form):
    logic, mapping = _FORMS[form]()
    report = validate_click_program(logic, mapping, mode="warn")
    assert report.errors
    assert report.warnings == ()
    # The inline expression of the two-text compare is a finding that allow= lets through.
    assert [h.code for h in report.hints if h.code != "CLK_EXPR_ONLY_IN_MATH"] == []


def test_a_compare_of_two_texts_with_one_reading_is_only_an_inline_expression():
    # pyrung builds a compare of two texts only from expressions. Validation and the export
    # refuse that as an expression in a condition, and allowing it writes the compare.
    with Program(strict=False) as logic:
        with rung(LiteralExpr("A") == LiteralExpr("B")):
            out(c[1])
    report = validate_click_program(logic, TagMap(), mode="strict")
    assert {finding.code for finding in report.errors} == {"CLK_EXPR_ONLY_IN_MATH"}
    with pytest.raises(LadderExportError, match="CLK_EXPR_ONLY_IN_MATH"):
        pyrung_to_ladder(logic, TagMap())
    bundle = pyrung_to_ladder(logic, TagMap(), allow=["CLK_EXPR_ONLY_IN_MATH"])
    assert '"A"=="B"' in [cell for row in bundle.main_rows for cell in row]


def test_a_compare_of_two_texts_that_reads_two_ways_has_a_coded_finding_and_refusal():
    logic, mapping = _two_texts_read_two_ways()
    report = validate_click_program(logic, mapping, mode="strict")
    assert "invalid-text-constant" in {finding.code for finding in report.errors}
    with pytest.raises(LadderExportError, match=r"\[invalid-text-constant\]"):
        pyrung_to_ladder(logic, mapping, allow=["CLK_EXPR_ONLY_IN_MATH"])
    with pytest.raises(LadderExportError, match="invalid-text-constant: "):
        pyrung_to_ladder(logic, mapping, allow=["CLK_EXPR_ONLY_IN_MATH", "invalid-text-constant"])


def _offset_pointer():
    blk = Block("Blk", TagType.INT, 1, 10)
    idx = Int("Idx")
    dest = Int("Dest")
    with Program(strict=False) as logic:
        with rung():
            copy(blk[idx], dest)
    mapping = TagMap(
        [idx.map_to(ds[1]), dest.map_to(ds[2]), blk.map_to(ds.select(100, 109))],
        include_system=False,
    )
    return logic, mapping


def _one_rung(write):
    def build():
        with Program(strict=False) as logic:
            with rung(x[1]):
                write()
        return logic, TagMap()

    return build


def _drum_with_an_or_event():
    event_drum(
        outputs=[y[1], c[2]],
        events=[x[3], Or(c[5], c[6])],
        pattern=[[1, 0], [0, 1]],
        current_step=ds[1],
        completion_flag=c[9],
    ).reset(x[4])


def _compare_text_with_a_nul():
    with Program(strict=False) as logic:
        with rung(txt[1] == "a\x00b"):
            out(c[1])
    return logic, TagMap()


_STATUS = {"success": c[4], "error": c[5], "exception_response": ds[21]}


def _send_to_a_name():
    send(target="plc2", remote_start="DS1", source=ds[1], sending=c[3], **_STATUS)


def _receive_from_a_name():
    receive(target="plc2", remote_start="DS1", dest=ds[1], receiving=c[3], **_STATUS)


def _forloop_then_out():
    with forloop(3):
        out(c[1])
    out(c[2])


def _forloop_then_branch():
    with forloop(3):
        out(c[1])
    with branch(x[2]):
        out(c[2])


def _forloop_in_a_branch():
    out(c[2])
    with branch(x[2]):
        with forloop(3):
            out(c[1])


def _loop_rung_with_a_forloop_then_out():
    with forloop(3):
        with rung(x[4]):
            with forloop(2):
                out(c[1])
            out(c[2])


# Each form, with the code of its finding. The export refuses each one whatever allow=
# holds, so warn mode reports it as an error.
_NEVER_WRITTEN = {
    "pointer with a block offset": (_offset_pointer, "CLK_PTR_BLOCK_OFFSET"),
    "shift over a pointer range": (
        _one_rung(lambda: shift(c.select(ds[1], ds[2])).clock(x[2]).reset(x[3])),
        "CLK_INDIRECT_BLOCK_RANGE_NOT_ALLOWED",
    ),
    "search over a pointer range": (
        _one_rung(lambda: search(ds.select(ds[1], ds[2]) == 5, result=ds[10], found=c[1])),
        "CLK_INDIRECT_BLOCK_RANGE_NOT_ALLOWED",
    ),
    "drum event that is not an address": (_one_rung(_drum_with_an_or_event), "not-an-address"),
    "refused math formula": (
        _one_rung(lambda: math(c[1] + 5, ds[100])),
        "math-operand-bank",
    ),
    "exponential text from an integer": (
        _one_rung(lambda: copy(ds[1], txt[1], convert=to_text(exponential=True))),
        "option-not-offered",
    ),
    "immediate toggle in C": (_one_rung(lambda: toggle(immediate(c[2]))), "immediate-coil-not-y"),
    "immediate toggle in X": (_one_rung(lambda: toggle(immediate(x[2]))), "bank-not-allowed"),
    "immediate latch in X": (_one_rung(lambda: latch(immediate(x[2]))), "bank-not-allowed"),
    "immediate out in X": (_one_rung(lambda: out(immediate(x[2]))), "bank-not-allowed"),
    "copy of text with a NUL": (
        _one_rung(lambda: copy("a\x00b", txt[1])),
        "invalid-text-constant",
    ),
    "compare with text that holds a NUL": (_compare_text_with_a_nul, "invalid-text-constant"),
    "search for text with a NUL": (
        _one_rung(lambda: search(txt.select(1, 5) == "a\x00", result=ds[1], found=c[2])),
        "invalid-text-constant",
    ),
    "send to a target that is only a name": (
        _one_rung(_send_to_a_name),
        "CLK_MODBUS_TARGET_NAME_ONLY",
    ),
    "receive from a target that is only a name": (
        _one_rung(_receive_from_a_name),
        "CLK_MODBUS_TARGET_NAME_ONLY",
    ),
    "forloop beside another instruction": (_one_rung(_forloop_then_out), "CLK_FORLOOP_NOT_ALONE"),
    "forloop beside a branch": (_one_rung(_forloop_then_branch), "CLK_FORLOOP_NOT_ALONE"),
    "forloop inside a branch": (_one_rung(_forloop_in_a_branch), "CLK_FORLOOP_NOT_ALONE"),
    "forloop beside another instruction in a loop's rung": (
        _one_rung(_loop_rung_with_a_forloop_then_out),
        "CLK_FORLOOP_NOT_ALONE",
    ),
}


@pytest.mark.parametrize("code", sorted(_NEVER_EXPORTED))
def test_allow_refuses_to_name_a_code_that_the_export_never_writes(code):
    logic, mapping = _one_rung(lambda: out(c[1]))()
    with pytest.raises(ValueError, match=f"allow= names {code}. The CLICK export can never"):
        pyrung_to_ladder(logic, mapping, allow=[code])


@pytest.mark.parametrize("form", _NEVER_WRITTEN)
@pytest.mark.parametrize("mode", ["warn", "strict"])
def test_validation_reports_a_finding_that_the_export_never_writes_as_an_error(form, mode):
    build, code = _NEVER_WRITTEN[form]
    logic, mapping = build()
    report = validate_click_program(logic, mapping, mode=mode)
    assert [finding.code for finding in report.errors] == [code]
    assert report.warnings == ()
    assert report.hints == ()


@pytest.mark.parametrize("form", _NEVER_WRITTEN)
def test_the_export_refuses_a_finding_that_it_never_writes_whatever_allow_holds(form):
    build, code = _NEVER_WRITTEN[form]
    logic, mapping = build()
    if code in _NEVER_EXPORTED:
        with pytest.raises(ValueError, match=f"allow= names {code}. The CLICK export can never"):
            pyrung_to_ladder(logic, mapping, allow=[code])
    else:
        with pytest.raises(LadderExportError):
            pyrung_to_ladder(logic, mapping, allow=[code])


def test_a_nul_on_its_own_exports_as_its_character_code():
    with Program(strict=False) as logic:
        with rung(txt[2] == "\x00"):
            copy("\x00", txt[1])
    assert validate_click_program(logic, TagMap(), mode="strict").errors == ()
    bundle = pyrung_to_ladder(logic, TagMap())
    assert sum(cell.count("$00") for row in bundle.main_rows for cell in row) == 2


def test_an_immediate_toggle_in_x_fails_on_immediate_coil_not_y_when_its_bank_is_allowed():
    logic, mapping = _NEVER_WRITTEN["immediate toggle in X"][0]()
    with pytest.raises(LadderExportError, match="immediate-coil-not-y: immediate"):
        pyrung_to_ladder(logic, mapping, allow=["bank-not-allowed"])
