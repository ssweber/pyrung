"""Write each contact and coil cell from the laddercodec object that pyrung builds for it.

When laddercodec cannot build the object, only an export that skips validation writes
pyrung's own text for the cell. A checked export refuses the cell, even under allow=.
"""

from __future__ import annotations

import pytest
from laddercodec import Coil, Contact

from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder
from pyrung.click.ladder import LadderExportError
from pyrung.click.ladder._exporter import _LadderExporter
from pyrung.click.ladder.types import _RenderError
from pyrung.click.tag_map._map import unmapped_tag_text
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


def test_an_export_without_validation_writes_an_unmapped_contact_by_name():
    bundle = pyrung_to_ladder(_unmapped_contact(), TagMap([], include_system=False), validate=False)
    assert bundle.main_rows[1][1] == "Valves2"


def test_a_checked_export_refuses_an_unmapped_contact_even_when_allowed():
    # CLICK cannot paste a cell that names no address, so allow= does not let it through.
    with pytest.raises(LadderExportError, match="Tag 'Valves2' is not mapped"):
        pyrung_to_ladder(
            _unmapped_contact(), TagMap([], include_system=False), allow=[CLK_BANK_UNRESOLVED]
        )


def _exporter() -> _LadderExporter:
    return _LadderExporter(tag_map=TagMap([], include_system=False), program=Program())


def test_an_unbuildable_cell_is_refused_with_what_to_do():
    # laddercodec's Contact refuses a name that is not an address, even with allow=.
    # The error names the tag, not the cell's text ~Valves2.
    built = build_cell(lambda **allow: Contact("Valves2", kind="nc", **allow), lambda: "~Valves2")
    assert built.cell is None
    with pytest.raises(_RenderError) as caught:
        _exporter()._cell_text(built, path="condition", source=None)
    assert caught.value.issue["message"] == unmapped_tag_text("Valves2")


def test_a_refused_cell_that_laddercodec_can_build_keeps_its_object():
    built = build_cell(lambda **allow: Coil("DS1", **allow), lambda: "pyrung's text")
    assert [str(r.code) for r in built.refusals] == ["bank-not-allowed"]
    assert built.cell is not None
    assert _exporter()._cell_text(built, path="instruction", source=None) == "out(DS1)"
