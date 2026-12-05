"""Write each contact and coil cell from the laddercodec object that pyrung builds for it.

When laddercodec cannot build the object, the export writes pyrung's own text for the
cell. It does so in an export that skips validation, and in an export whose caller allowed
every refusal. Otherwise the export refuses the cell.
"""

from __future__ import annotations

import pytest
from laddercodec import Coil, Contact

from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder
from pyrung.click.ladder._exporter import _LadderExporter
from pyrung.click.ladder.types import _RenderError
from pyrung.click.validation import CLK_BANK_UNRESOLVED
from pyrung.click.validation.fields import build_cell
from pyrung.core import Block, TagType
from pyrung.core.program import Program, out, rung

x, y, *_ = ClickBlocks()


def _unmapped_contact() -> Program:
    # The tag map leaves Valves out, so the contact has a name and no address.
    valves = Block("Valves", TagType.BOOL, 1, 4)
    with Program() as logic:
        with rung(valves[2]):
            out(y[1])
    return logic


def _first_cell(bundle) -> str:
    return bundle.main_rows[1][1]


def test_an_export_without_validation_writes_an_unmapped_contact_by_name():
    bundle = pyrung_to_ladder(_unmapped_contact(), TagMap([], include_system=False), validate=False)
    assert _first_cell(bundle) == "Valves2"


def test_an_allowed_unmapped_contact_exports_by_name():
    bundle = pyrung_to_ladder(
        _unmapped_contact(), TagMap([], include_system=False), allow=[CLK_BANK_UNRESOLVED]
    )
    assert _first_cell(bundle) == "Valves2"


def _exporter() -> _LadderExporter:
    return _LadderExporter(tag_map=TagMap([], include_system=False), program=Program())


def _unbuildable_contact():
    # laddercodec's Contact refuses a name that is not an address, even with allow=.
    return build_cell(lambda **allow: Contact("Valves2", **allow), lambda: "Valves2")


def test_an_unbuildable_cell_is_refused_when_its_refusal_was_not_allowed():
    built = _unbuildable_contact()
    assert built.cell is None
    with pytest.raises(_RenderError, match="Could not write Valves2"):
        _exporter()._cell_text(built, path="condition", source=None)


@pytest.mark.parametrize("code", [CLK_BANK_UNRESOLVED, "not-an-address"])
def test_an_unbuildable_cell_is_written_when_its_refusal_was_allowed(code: str):
    exporter = _exporter()
    exporter._allow = frozenset({code})
    assert exporter._cell_text(_unbuildable_contact(), path="condition", source=None) == "Valves2"


def test_a_refused_cell_that_laddercodec_can_build_keeps_its_object():
    built = build_cell(lambda **allow: Coil("DS1", **allow), lambda: "pyrung's text")
    assert [str(r.code) for r in built.refusals] == ["bank-not-allowed"]
    assert built.cell is not None
    assert _exporter()._cell_text(built, path="instruction", source=None) == "out(DS1)"
