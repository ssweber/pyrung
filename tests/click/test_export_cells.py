"""Write each contact, coil, timer and counter cell from the laddercodec object that pyrung builds.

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
from pyrung.click.validation.families.counters import counter_cell
from pyrung.click.validation.families.timers import timer_cell
from pyrung.click.validation.fields import build_cell
from pyrung.core import Block, Counter, TagType, Timer
from pyrung.core.program import (
    Program,
    count_down,
    count_up,
    off_delay,
    on_delay,
    out,
    rung,
)

x, y, _c, t, ct, _sc, ds, _dd, _dh, _df, _xd, _yd, _xu, _yu, td, ctd, *_ = ClickBlocks()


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


def _timers_and_counters() -> tuple[Program, TagMap]:
    mapping = TagMap(
        [
            Timer._blocks["Done"].map_to(t.select(1, 1)),
            Timer._blocks["Acc"].map_to(td.select(1, 1)),
            Counter._blocks["Done"].map_to(ct.select(1, 1)),
            Counter._blocks["Acc"].map_to(ctd.select(1, 1)),
        ],
        include_system=False,
    )
    with Program() as logic:
        with rung(x[1]):
            on_delay(Timer[1], preset=100).reset(x[2])
        with rung(x[1]):
            off_delay(Timer[1], preset=ds[1], unit="Ts")
        with rung(x[1]):
            count_up(Counter[1], preset=5).down(x[3]).reset(x[2])
        with rung(x[1]):
            count_down(Counter[1], preset=-7).reset(x[2])
    return logic, mapping


def _boxes(bundle) -> list[str]:
    return [cell for row in bundle.main_rows[1:] for cell in row[1:] if "(" in cell]


def test_timer_and_counter_cells_are_laddercodec_text():
    logic, mapping = _timers_and_counters()
    assert _boxes(pyrung_to_ladder(logic, mapping)) == [
        "on_delay(T1,TD1,preset=100,unit=Tms)",
        ".reset()",
        "off_delay(T1,TD1,preset=DS1,unit=Ts)",
        "count_up(CT1,CTD1,preset=5)",
        ".down()",
        ".reset()",
        "count_down(CT1,CTD1,preset=-7)",
        ".reset()",
        "end()",
    ]


def test_timer_and_counter_cells_build_laddercodec_objects():
    logic, _mapping = _timers_and_counters()
    on, off, up, down = (r._instructions[0] for r in logic.rungs)
    built = timer_cell(on, done="T1", accumulator="TD1", preset="100", unit="Tms")
    assert built.cell.retained is True
    built = timer_cell(off, done="T1", accumulator="TD1", preset="DS1", unit="Ts")
    assert (built.cell.kind, built.cell.retained) == ("off_delay", False)
    built = counter_cell(up, done="CT1", accumulator="CTD1", preset="5")
    assert (built.cell.kind, built.cell.down_enabled) == ("count_up", True)
    built = counter_cell(down, done="CT1", accumulator="CTD1", preset="-7")
    assert built.cell.kind == "count_down"


def test_an_allowed_timer_preset_refusal_writes_laddercodec_text():
    # laddercodec refuses a preset above 32767. The caller allowed it, so the export writes
    # the Timer that laddercodec built with that code allowed.
    with Program() as logic:
        with rung(x[1]):
            off_delay(Timer[1], preset=40000, unit="Th")
    _logic, mapping = _timers_and_counters()
    with pytest.raises(LadderExportError, match="constant-out-of-range"):
        pyrung_to_ladder(logic, mapping)
    bundle = pyrung_to_ladder(logic, mapping, allow=["constant-out-of-range"])
    assert _boxes(bundle)[0] == "off_delay(T1,TD1,preset=40000,unit=Th)"
