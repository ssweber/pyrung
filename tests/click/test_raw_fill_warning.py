"""Check the warning for an imported CLICK Fill with a termination code.

pyrung's fill() has no termination code, so laddercodec keeps that Fill as raw(). A raw()
does nothing when pyrung runs, so the import warns.
"""

from __future__ import annotations

import warnings

import pytest

from pyrung import PLC
from pyrung.click import ladder_to_pyrung
from pyrung.click.ladder.types import LadderBundle
from tests.click.test_codegen import _GRID_WIDTH, _make_row

_HEADER = ("marker", *(f"c{i}" for i in range(_GRID_WIDTH - 2)), "AF")

# The token that laddercodec 0.7.1 writes for fill("A",TXT1..TXT5) with code $0D.
_RAW_FILL = (
    'raw(Copy,0x2721,1,rows=2,sub=2,6074="A",6075=,6076=TXT1,6077=TXT5,2206=0,11f8=0,'
    "2223=2,3218=8976,2227=0,1221=-1,3216=13,1201=0,0000=)"
)
# The same Fill with no termination code.
_RAW_FILL_NO_CODE = _RAW_FILL.replace("1221=-1,3216=13", "1221=0,3216=0")


def _main(*tokens: str) -> tuple[tuple[str, ...], ...]:
    return (_HEADER, *(tuple(_make_row("R", {0: "X001"}, token)) for token in tokens))


def _import(bundle: LadderBundle) -> tuple[str, list[str]]:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        code = ladder_to_pyrung(bundle)
    return code, [str(w.message) for w in caught if "termination code" in str(w.message)]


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
    sub = (_HEADER, tuple(_make_row("R", {0: "X001"}, _RAW_FILL)))
    _code, found = _import(LadderBundle(main_rows=main, subroutine_rows=(("Worker", sub),)))
    assert found == [
        'pyrung cannot run the Fill into TXT1 with a termination code in subroutine "Worker", '
        "rung 1. The simulation skips it."
    ]


@pytest.mark.parametrize("token", [_RAW_FILL_NO_CODE, 'fill("A",TXT1..TXT5)'])
def test_a_fill_with_no_termination_code_does_not_warn(token):
    _code, found = _import(LadderBundle(main_rows=_main(token), subroutine_rows=()))
    assert found == []
