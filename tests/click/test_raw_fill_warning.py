"""Check the warning for each imported CLICK instruction that pyrung cannot run.

laddercodec keeps an instruction as raw() when pyrung has no form for it, such as a Fill
with a termination code or an Email. A raw() does nothing when pyrung runs, so the import
warns once for each one.
"""

from __future__ import annotations

import warnings

from laddercodec import CSV_HEADER
from laddercodec.instructions.raw import RawInstruction

from pyrung import PLC
from pyrung.click import TagMap, ladder_to_pyrung, pyrung_to_ladder
from pyrung.click.ladder.types import LadderBundle
from tests.click.test_codegen import _contact_row

_HEADER = CSV_HEADER

# The token that laddercodec 0.7.1 writes for fill("A",TXT1..TXT5) with code $0D.
_RAW_FILL = (
    'raw(Copy,0x2721,1,rows=2,sub=2,6074="A",6075=,6076=TXT1,6077=TXT5,2206=0,11f8=0,'
    "2223=2,3218=8976,2227=0,1221=-1,3216=13,1201=0,0000=)"
)
# The same Fill with no termination code.
_RAW_FILL_NO_CODE = _RAW_FILL.replace("1221=-1,3216=13", "1221=0,3216=0")
# The same Fill with an empty termination flag.
_RAW_FILL_EMPTY_FLAG = _RAW_FILL.replace("1221=-1,3216=13", "1221=,3216=0")
# The same Fill in laddercodec's hex form, which shows no fields.
_RAW_FILL_HEX = f"raw(Copy,{RawInstruction.from_csv_token(_RAW_FILL).blob.hex()},rows=2,sub=2)"
_RAW_EMAIL = 'raw(Email,0x2737,1,6235="TEST",607c=C1,3218=9748,0000=)'
_RAW_COPY = "raw(Copy,0x2711,1,6066=Y001,3218=8193,0000=)"


def _main(*tokens: str) -> tuple[tuple[str, ...], ...]:
    return (_HEADER, *(tuple(_contact_row("R", "X001", token)) for token in tokens))


def _import(bundle: LadderBundle) -> tuple[str, list[str]]:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        code = ladder_to_pyrung(bundle)
    return code, [str(w.message) for w in caught if "cannot run" in str(w.message)]


def _warnings_for(token: str) -> list[str]:
    _code, found = _import(LadderBundle(main_rows=_main(token), subroutine_rows=()))
    return found


def test_a_fill_with_a_termination_code_warns_with_its_rung():
    rows = _main("out(Y001)", "out(Y002)", "out(Y003)", _RAW_FILL)
    code, found = _import(LadderBundle(main_rows=rows, subroutine_rows=()))
    assert found == [
        "pyrung cannot run the Fill into TXT1 with a termination code in main, rung 4. "
        "The simulation skips it."
    ]
    assert found[0].isascii()
    namespace: dict = {}
    exec(code, namespace)
    plc = PLC(namespace["logic"])
    plc.patch({"X001": True})
    plc.step()
    assert not any(name.startswith("TXT") for name in plc.current_state.tags)


def test_a_fill_in_a_subroutine_names_the_subroutine():
    main = _main('call("Worker")')
    sub = (_HEADER, tuple(_contact_row("R", "X001", _RAW_FILL)))
    _code, found = _import(LadderBundle(main_rows=main, subroutine_rows=(("Worker", sub),)))
    assert found == [
        'pyrung cannot run the Fill into TXT1 with a termination code in subroutine "Worker", '
        "rung 1. The simulation skips it."
    ]


def test_a_raw_fill_with_no_termination_code_warns_without_the_code():
    for token in (_RAW_FILL_NO_CODE, _RAW_FILL_EMPTY_FLAG):
        assert _warnings_for(token) == [
            "pyrung cannot run the Fill into TXT1 in main, rung 1. The simulation skips it."
        ]


def test_a_raw_fill_in_hex_form_warns_as_a_fill():
    # laddercodec writes the hex form back with its fields, so the import names the Fill.
    assert _warnings_for(_RAW_FILL_HEX) == [
        "pyrung cannot run the Fill into TXT1 with a termination code in main, rung 1. "
        "The simulation skips it."
    ]


def test_every_other_raw_instruction_warns_once_with_its_class():
    rows = _main(_RAW_COPY, _RAW_EMAIL)
    _code, found = _import(LadderBundle(main_rows=rows, subroutine_rows=()))
    assert found == [
        "pyrung cannot run the Copy in main, rung 1. The simulation skips it.",
        "pyrung cannot run the Email in main, rung 2. The simulation skips it.",
    ]


def test_the_export_of_a_raw_instruction_does_not_warn():
    code, _found = _import(LadderBundle(main_rows=_main(_RAW_EMAIL), subroutine_rows=()))
    namespace: dict = {}
    exec(code, namespace)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        pyrung_to_ladder(namespace["logic"], TagMap({}, include_system=False))
    assert [str(w.message) for w in caught if "cannot run" in str(w.message)] == []


def test_a_fill_that_pyrung_runs_does_not_warn():
    assert _warnings_for('fill("A",TXT1..TXT5)') == []
