"""Export findings for forms CLICK v4's editor dialogs refuse (checked by hand, 2026-11-06).

Each refused form is a finding, and export refuses it unless you allow it.  A refused Math
formula is the exception.  The export refuses it even when you allow the code.  Each accepted
form next to it (checked the same day) gets no finding.
"""

from __future__ import annotations

import contextlib

import pytest
from laddercodec import Code

from pyrung import debounce, flasher, timed
from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder
from pyrung.click.ladder import LadderExportError
from pyrung.click.validation import (
    validate_click_program,
)
from pyrung.core import Bool, Counter, Int, Or, Timer, Word, forloop, randint
from pyrung.core.program import (
    Branch,
    Program,
    copy,
    count_up,
    fill,
    math,
    rung,
    search,
    time_drum,
    time_event_drum,
)

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()


def _program(body) -> Program:
    prog = Program(strict=False)
    with prog:
        body()
    return prog


def _found(body, code: str, tag_map: TagMap | None = None) -> list:
    """Return the findings of *code* in strict mode, and check each has ASCII text."""
    report = validate_click_program(_program(body), tag_map or TagMap(), mode="strict")
    found = [f for f in report.errors if f.code == code]
    for finding in found:
        assert finding.message.isascii(), finding.message
        assert finding.suggestion and finding.suggestion.isascii(), finding.suggestion
    return found


def _export_refuses(
    body, code: str, tag_map: TagMap | None = None, allowed: tuple[str, ...] = ()
) -> None:
    """Check that export refuses *code* and passes once it is allowed.

    *allowed* lists the other findings of the form, which are allowed in both runs."""
    prog, tag_map = _program(body), tag_map or TagMap()
    with pytest.raises(LadderExportError, match=code):
        pyrung_to_ladder(prog, tag_map, allow=allowed)
    assert pyrung_to_ladder(prog, tag_map, allow=(code, *allowed)).main_rows


def _export_refuses_even_when_allowed(body, code: str, allowed: tuple[str, ...] = ()) -> None:
    """Check that export refuses *code*, and still refuses the cell when *code* is allowed.

    laddercodec won't build the cell, so the export has nothing to write."""
    prog, tag_map = _program(body), TagMap()
    with pytest.raises(LadderExportError, match=code):
        pyrung_to_ladder(prog, tag_map, allow=allowed)
    with pytest.raises(LadderExportError, match="Could not write math"):
        pyrung_to_ladder(prog, tag_map, allow=(code, *allowed))


# --- A constant into bit memory -----------------------------------------------------


@pytest.mark.parametrize("value", [2, 1, 0, False])
@pytest.mark.parametrize("bit", [c[1], y[1]], ids=["C", "Y"])
def test_a_constant_copied_into_a_bit_is_refused(value, bit):
    def body():
        with rung(x[1]):
            copy(value, bit)

    # copy(False, bit) also warns when the program is built: use reset().
    warned = (
        pytest.warns(UserWarning, match="use reset") if value is False else contextlib.nullcontext()
    )
    with warned:
        (finding,) = _found(body, "constant-into-bit")
        _export_refuses(body, "constant-into-bit")
    assert finding.message.startswith(f"CLICK refuses copy({value!r}, {bit.name}) at ")


@pytest.mark.parametrize("value", [2, True, 0, False])
def test_a_constant_filled_into_bits_is_refused(value):
    def body():
        with rung(x[1]):
            fill(value, c.select(1, 4))

    # CLICK's Fill takes no bit range as its destination, whatever the value.
    (finding,) = _found(body, "bank-not-allowed")
    assert finding.message.startswith(f"CLICK refuses fill({value!r}, C1..C4) at ")
    _export_refuses(body, "bank-not-allowed")


def test_a_constant_into_a_register_and_a_bit_into_a_bit_pass():
    def body():
        with rung(x[1]):
            copy(2, ds[1])
            copy(2.7, ds[2])
            copy(c[1], c[2])
            fill(0, ds.select(10, 14))
            fill(7, dd.select(1, 2))

    assert _found(body, "constant-into-bit") == []


# --- A bit in a Math formula --------------------------------------------------------


@pytest.mark.parametrize("bank", [x, y, c, t, ct, sc], ids=lambda bank: bank.name)
@pytest.mark.parametrize(
    "build",
    [
        lambda b: b[1] + 5,
        lambda b: b[1],
        lambda b: (ds[1] + b[2]) * 2,
        lambda b: ds[1] + b.select(1, 2).sum() + b[2],
    ],
    ids=["sum", "bare", "nested", "beside-a-bit-sum"],
)
def test_a_bit_in_a_math_formula_is_refused(build, bank):
    def body():
        with rung(x[1]):
            math(build(bank), ds[100])

    (finding,) = _found(body, Code.MATH_OPERAND_BANK)
    assert f"{bank.name}" in finding.message
    assert "bits only as the range of SUM ( a : b )" in finding.message
    if bank is ct:
        assert "select(1, 1)" not in finding.suggestion
        # SUM over CT is a finding of its own, in the formula that has a bit sum.
        allowed = (Code.SUM_BANK_UNAVAILABLE,)
    else:
        assert "select(1, 1).sum()" in finding.suggestion
        assert "0 in pyrung" in finding.suggestion
        allowed = ()
    _export_refuses_even_when_allowed(body, Code.MATH_OPERAND_BANK, allowed=allowed)


def test_each_bit_is_named_once():
    def body():
        with rung(x[1]):
            math(c[1] + c[2] * c[1], ds[100])

    findings = _found(body, Code.MATH_OPERAND_BANK)
    assert [f.display.frames[0].caret_label for f in findings] == [
        "C1 is refused",
        "C2 is refused",
    ]


@pytest.mark.parametrize(
    "build, dest",
    [
        (lambda: c.select(1, 8).sum(), ds[100]),
        (lambda: c.select(1, 1).sum() + 5, ds[100]),
        (lambda: c.select(1, 8).sum() + ds[1], ds[100]),
        (lambda: ds[1] * 2 + dd[1], dd[100]),
        (lambda: dd[1] * 40000, dd[100]),
        (lambda: randint(1, 2) + dh[1], dh[100]),
    ],
    ids=[
        "bit-sum",
        "one-bit-sum",
        "bit-sum-in-formula",
        "registers",
        "wide-constant",
        "rand-in-hex",
    ],
)
def test_a_formula_without_a_bit_operand_passes(build, dest):
    def body():
        with rung(x[1]):
            math(build(), dest)

    assert _found(body, Code.MATH_OPERAND_BANK) == []


def test_a_one_bit_sum_exports_as_a_range_of_one_bit():
    def body():
        with rung(x[1]):
            math(c.select(1, 1).sum() + 5, dd[100])

    rows = pyrung_to_ladder(_program(body), TagMap()).main_rows
    assert any("SUM ( C1 : C1 ) + 5" in cell for row in rows for cell in row)


def test_a_bit_rand_bound_is_the_rand_finding_only():
    def body():
        with rung(x[1]):
            math(randint(c[1], 9), ds[100])

    assert _found(body, Code.MATH_OPERAND_BANK) == []


# --- The Math Result ----------------------------------------------------------------


@pytest.mark.parametrize(
    "dest",
    [x[1], y[1], c[1], t[1], ct[1], sc[50], sc[52], xd[1]],
    ids=lambda dest: dest.name,
)
def test_a_math_result_outside_the_dialogs_banks_is_refused(dest):
    def body():
        with rung(x[2]):
            math(ds[1] + 1, dest)

    (finding,) = _found(body, Code.BANK_NOT_ALLOWED)
    # A system tag's name does not show its address, so the message adds the address.
    shown = "sys.cmd_mode_stop (SC50)" if dest.name == "sys.cmd_mode_stop" else dest.name
    assert f"{shown} is not allowed" in finding.message
    assert "This field takes DS, DD, DF, TD, CTD, SD." in finding.display.hint
    _export_refuses(body, Code.BANK_NOT_ALLOWED)


def test_a_math_result_in_each_bank_the_dialog_takes_passes():
    def body():
        with rung(x[1]):
            math(ds[1] + 1, ds[2])
            math(ds[1] + 1, dd[2])
            math(ds[1] + 1, df[2])
            math(ds[1] + 1, td[2])
            math(ds[1] + 1, ctd[2])
            math(dh[1] + 1, dh[2])

    assert _found(body, Code.BANK_NOT_ALLOWED) == []


def test_a_decimal_math_into_dh_is_refused_as_a_mixed_math():
    # The dialog refuses a decimal Math into DH (2026-11-06).  A non-Word operand makes the
    # Math decimal, and a decimal Math takes no DH result.
    def body():
        with rung(x[1]):
            math(ds[1] + 1, dh[3])

    (finding,) = _found(body, Code.BANK_NOT_ALLOWED)
    assert finding.display.frames[0].caret_label == "DH3 is not allowed"
    _export_refuses(body, Code.BANK_NOT_ALLOWED)


# --- Search banks -------------------------------------------------------------------


@pytest.mark.parametrize("result", [dd[1], td[1]], ids=["DD", "TD"])
def test_a_search_result_must_be_a_ds(result):
    def body():
        with rung(x[1]):
            search(ds.select(1, 10) == 5, result=result, found=c[1])

    (finding,) = _found(body, "bank-not-allowed")
    assert "Search.result takes DS" in finding.message
    _export_refuses(body, "bank-not-allowed")


def test_a_search_range_outside_the_dialogs_banks_is_refused():
    def body():
        with rung(x[1]):
            search(sd.select(1, 10) == 5, result=ds[100], found=c[1])

    (finding,) = _found(body, "bank-not-allowed")
    assert "SD1..SD10" in finding.message
    assert "DS, DD, DH, DF, TD, CTD, TXT" in finding.message
    _export_refuses(body, "bank-not-allowed")


def test_a_search_over_each_bank_the_dialog_takes_passes():
    def body():
        with rung(x[1]):
            search(ds.select(1, 10) == 5, result=ds[100], found=c[1])
            search(dd.select(1, 10) > 5, result=ds[101], found=c[2])
            search(dh.select(1, 10) == 5, result=ds[102], found=c[3])
            search(df.select(1, 10) >= 2.5, result=ds[103], found=c[4])
            search(td.select(1, 10) < 5, result=ds[104], found=c[5])
            search(ctd.select(1, 10) != 5, result=ds[105], found=c[6])
            search(txt.select(1, 10) == "A", result=ds[106], found=c[7])

    assert _found(body, "bank-not-allowed") == []


# --- Constant presets ----------------------------------------------------------------

Timers = Timer.clone("RefusalTimers", count=4)


def _timer_map(*extra) -> TagMap:
    return TagMap(
        [
            Timers._blocks["Done"].map_to(t.select(1, 4)),
            Timers._blocks["Acc"].map_to(td.select(1, 4)),
            *extra,
        ],
        include_system=False,
    )


@pytest.mark.parametrize(
    "build, count",
    [
        (lambda: flasher(y[1], on=(Timers[1], 0), off=(Timers[2], 10)), 1),
        (lambda: flasher(y[1], on=(Timers[1], 10), off=(Timers[2], -1)), 1),
        (lambda: flasher(y[1], on=(Timers[1], 0), off=(Timers[2], 0)), 2),
        (lambda: timed(y[1], Timers[1], 0), 1),
        (lambda: timed(y[1], Timers[1], -5), 1),
        (lambda: debounce(y[1], on=(Timers[1], -1), off=(Timers[2], 10)), 1),
        (lambda: debounce(y[1], on=(Timers[1], 10), off=(Timers[2], -1)), 1),
    ],
    ids=["flasher-on-0", "flasher-off-minus", "flasher-both-0", "timed-0", "timed-minus",
         "debounce-on-minus", "debounce-off-minus"],
)  # fmt: skip
def test_a_constant_out_coil_preset_below_the_dialogs_floor_is_refused(build, count):
    def body():
        with rung(x[1]):
            build()

    found = _found(body, Code.CONSTANT_OUT_OF_RANGE, _timer_map())
    assert len(found) == count
    _export_refuses(body, Code.CONSTANT_OUT_OF_RANGE, _timer_map())


def test_out_coil_presets_the_dialog_takes_pass():
    preset = Int("OnTime")

    def body():
        with rung(x[1]):
            flasher(y[1], on=(Timers[1], 1), off=(Timers[2], 1))
            timed(y[2], Timers[3], 1)
            debounce(y[3], on=(Timers[4], 0), off=(Timers[1], 0))
            # A register preset takes any value, 0 and below included.
            flasher(y[4], on=(Timers[2], preset), off=(Timers[3], preset))
            timed(y[5], Timers[4], preset)

    assert _found(body, Code.CONSTANT_OUT_OF_RANGE, _timer_map(preset.map_to(ds[1]))) == []


def test_a_negative_constant_drum_step_is_refused_and_zero_passes():
    step, done = Int("Step"), Bool("Done")
    tag_map = TagMap([step.map_to(ds[1]), done.map_to(c[1])], include_system=False)

    def body():
        with rung(x[1]):
            time_drum(
                outputs=[y[1]],
                presets=[0, -1, 100],
                pattern=[[1], [0], [1]],
                current_step=step,
                accumulator=td[1],
                completion_flag=done,
            ).reset(x[2])
        with rung(x[1]):
            time_event_drum(
                outputs=[y[2]],
                presets=[-2, None],
                events=[None, x[3]],
                pattern=[[1], [0]],
                current_step=ds[2],
                accumulator=td[2],
                completion_flag=c[2],
            ).reset(x[2])

    report = validate_click_program(_program(body), tag_map, mode="strict")
    found = []
    for finding in report.errors:
        frame = finding.display.frames[0]
        assert frame.caret is not None
        _line, start, width = frame.caret
        found.append((finding.code, frame.lines[0][start : start + width]))
    # laddercodec refuses the negative presets, and each caret marks its item.
    assert found == [(Code.CONSTANT_OUT_OF_RANGE, "-1"), (Code.CONSTANT_OUT_OF_RANGE, "-2")]


# --- Compare: hex with decimal ---------------------------------------------------------
# Inst_Compare's OnOK pairs a hex operand (XD, YD, DH, an h constant) only with a hex one
# (CLICK v4 Help 202).  A paste skips the dialog, so such a rung is one the editor cannot make.


@pytest.mark.parametrize(
    "build",
    [
        lambda w, n: w == n,
        lambda w, n: n < w,
        lambda w, n: w > ds[7],
        lambda w, n: dh[2] == dd[1],
        lambda w, n: xd[1] != ds[1],
    ],
    ids=["word-int", "int-word", "word-ds", "dh-dd", "xd-ds"],
)
def test_a_hex_operand_against_a_decimal_one_is_refused(build):
    word, number = Word("W"), Int("N")
    tag_map = TagMap([word.map_to(dh[1]), number.map_to(ds[1])], include_system=False)

    def body():
        with rung(build(word, number)):
            copy(1, ds[9])

    found = _found(body, "compare-mixed-types", tag_map)
    assert len(found) == 1
    _export_refuses(body, "compare-mixed-types", tag_map)


@pytest.mark.parametrize(
    "build",
    [lambda n: dh[ds[1]] == n, lambda n: ds[ds[1]] <= dh[2]],
    ids=["pointer-dh", "pointer-ds"],
)
def test_a_hex_compare_through_a_pointer_is_refused_for_the_pointer(build):
    # A compare takes no pointer at all, so laddercodec reports the pointer alone.
    number = Int("N")
    tag_map = TagMap([number.map_to(ds[2])], include_system=False)

    def body():
        with rung(build(number)):
            copy(1, ds[9])

    assert len(_found(body, "pointer-outside-copy", tag_map)) == 1
    assert _found(body, "compare-mixed-types", tag_map) == []


def test_compares_the_dialog_takes_are_not_flagged():
    word, other, number = Word("W"), Word("V"), Int("N")
    tag_map = TagMap(
        [word.map_to(dh[1]), other.map_to(dh[2]), number.map_to(ds[1])], include_system=False
    )

    def body():
        with rung(word == other, word > 255, number < 70000, ds[2] == number, dh[ds[1]] == dh[3]):
            copy(1, ds[9])

    assert _found(body, "compare-mixed-types", tag_map) == []


def test_a_hex_compare_inside_an_or_and_a_branch_is_refused():
    word, number = Word("W"), Int("N")
    tag_map = TagMap([word.map_to(dh[1]), number.map_to(ds[1])], include_system=False)

    def body():
        with rung(x[1]):
            copy(1, ds[9])
            with Branch(Or(x[2], word == number)):
                copy(2, ds[9])

    found = _found(body, "compare-mixed-types", tag_map)
    assert len(found) == 1


def test_a_hex_compare_in_a_forloop_body_and_a_counter_reset_is_refused():
    word, number, cnt = Word("W"), Int("N"), Counter.clone("Cnt")
    tag_map = TagMap([word.map_to(dh[1]), number.map_to(ds[1])], include_system=False)

    def body():
        with rung(x[1]):
            with forloop(3):
                with rung(word == number):
                    copy(1, ds[9])
        with rung(x[2]):
            count_up(cnt, 10).reset(word > number)

    found = _found(body, "compare-mixed-types", tag_map)
    assert len(found) == 2


# --- Text against a number -------------------------------------------------------------
# CLICK's Compare takes text on both sides or a number on both sides, and refuses a mix with
# OBJ-007. laddercodec's code for it is compare-mixed-types.


@pytest.mark.parametrize(
    "build",
    [
        lambda: txt[1] == 5,
        lambda: txt[1] != 1.5,
        lambda: txt[1] == ds[1],
        lambda: ds[1] == txt[1],
        lambda: dh[1] == txt[1],
        lambda: ds[1] == "A",
        lambda: dd[1] != "A",
        lambda: dh[1] == "A",
        lambda: "A" == ds[1],
        lambda: ds[1] == 'A"B',
    ],
    ids=[
        "txt-int",
        "txt-real",
        "txt-ds",
        "ds-txt",
        "dh-txt",
        "ds-text",
        "dd-text",
        "dh-text",
        "text-ds",
        "ds-quoted-text",
    ],
)
def test_text_against_a_number_is_refused(build):
    def body():
        with rung(build()):
            copy(1, ds[9])

    (finding,) = _found(body, "compare-mixed-types")
    assert "OBJ-007" in finding.message
    _export_refuses(body, "compare-mixed-types")
    # Warn mode reports it as a hint, and the export lets it through once it is allowed.
    report = validate_click_program(_program(body), TagMap(), mode="warn")
    assert [f.code for f in report.hints] == ["compare-mixed-types"]


@pytest.mark.parametrize(
    "build",
    [
        lambda: txt[1] == txt[2],
        lambda: txt[1] == "A",
        lambda: txt[1] != 'A"B',
        lambda: ds[1] == 5,
        lambda: ds[1] == ds[2],
        lambda: dh[1] == 5,
    ],
    ids=["txt-txt", "txt-text", "txt-quoted-text", "ds-int", "ds-ds", "dh-int"],
)
def test_text_against_text_and_number_against_number_are_not_flagged(build):
    def body():
        with rung(build()):
            copy(1, ds[9])

    assert _found(body, "compare-mixed-types") == []


# --- For count ------------------------------------------------------------------------
# The editor refuses a negative constant count.  pyrung's forloop() already refuses any
# constant below 1 (tests/core/test_forloop.py), so there is no finding to add.


def test_a_constant_for_count_of_70000_passes():
    def body():
        with rung(x[1]):
            with forloop(70000):
                copy(1, ds[1])

    report = validate_click_program(_program(body), TagMap(), mode="strict")
    assert report.errors == ()
