"""Click validation for nicknames CLICK cannot hold."""

import pytest
from pyclickplc.validation import NICKNAME_MAX_LENGTH

import pyclickplc
from pyrung import Block, Bool, Field, Int, NamedArray, Program, TagType, copy, out, rung
from pyrung.click import ClickBlocks, TagMap
from pyrung.click.ladder import LadderExportError, pyrung_to_ladder
from pyrung.click.validation import CLK_NICKNAME_TOO_LONG

LONG = "N" * (NICKNAME_MAX_LENGTH + 1)
LIMIT = "N" * NICKNAME_MAX_LENGTH


def _too_long(report):
    return [f for f in report.errors if f.code == CLK_NICKNAME_TOO_LONG]


def test_mapped_tag_nickname_over_limit():
    blocks = ClickBlocks()
    start = Bool(LONG)
    with Program() as logic:
        with rung(start):
            out(blocks.y[1])

    mapping = TagMap({start: blocks.x[1]}, include_system=False)
    findings = _too_long(mapping.validate(logic, mode="strict"))

    assert len(findings) == 1
    assert f"{LONG!r} at X001" in findings[0].message
    assert findings[0].location.startswith("main.rung[1]")


def test_nickname_at_limit_passes():
    blocks = ClickBlocks()
    start = Bool(LIMIT)
    with Program() as logic:
        with rung(start):
            out(blocks.y[1])

    mapping = TagMap({start: blocks.x[1]}, include_system=False)
    assert _too_long(mapping.validate(logic, mode="strict")) == []


def test_bank_slot_nickname_over_limit():
    blocks = ClickBlocks()
    blocks.c.slot(2, name=LONG)
    with Program() as logic:
        with rung(blocks.c[2]):
            out(blocks.y[1])

    findings = _too_long(TagMap({}, include_system=False).validate(logic, mode="strict"))

    assert len(findings) == 1
    assert f"{LONG!r} at C2" in findings[0].message


def test_unused_mapped_tag_is_located_in_tag_map():
    blocks = ClickBlocks()
    with Program() as logic:
        with rung(blocks.x[1]):
            out(blocks.y[1])

    mapping = TagMap({Bool(LONG): blocks.c[1]}, include_system=False)
    findings = _too_long(mapping.validate(logic, mode="strict"))

    assert [f.location for f in findings] == ["tag_map"]


def test_warn_mode_reports_a_hint():
    blocks = ClickBlocks()
    start = Bool(LONG)
    with Program() as logic:
        with rung(start):
            out(blocks.y[1])

    report = TagMap({start: blocks.x[1]}, include_system=False).validate(logic)

    assert [f.code for f in report.hints] == [CLK_NICKNAME_TOO_LONG]


def test_ladder_export_refuses_long_nickname():
    blocks = ClickBlocks()
    start = Bool(LONG)
    with Program() as logic:
        with rung(start):
            out(blocks.y[1])

    with pytest.raises(LadderExportError, match=CLK_NICKNAME_TOO_LONG):
        pyrung_to_ladder(logic, TagMap({start: blocks.x[1]}, include_system=False))


class _Count(NamedArray, base_type=Int, stride=2):
    ProcessedCtToday = Field()
    other = Field()


def _long_tail_map() -> tuple[TagMap, Program]:
    blocks = ClickBlocks()
    counts = _Count("A_Prod", count=12)
    with Program() as logic:
        with rung(blocks.x[1]):
            copy(1, counts[12].ProcessedCtToday)
    return TagMap(counts.map_to(blocks.ds.select(1, 24))), logic


def test_a_long_name_that_pyrung_made_for_a_later_instance_is_left_out(tmp_path):
    """The export leaves out A_Prod10_ProcessedCtToday, and the import makes it again."""
    mapping, logic = _long_tail_map()
    assert _too_long(mapping.validate(logic, mode="strict")) == []
    pyrung_to_ladder(logic, mapping)
    path = tmp_path / "nicknames.csv"
    mapping.to_nickname_file(path)
    rows = {row.display_address: row.nickname for row in pyclickplc.read_csv(path).values()}
    assert rows["DS17"] == "A_Prod9_ProcessedCtToday"
    assert rows.get("DS19", "") == ""
    assert rows["DS20"] == "A_Prod10_other"
    again = TagMap.from_nickname_file(path)
    again_path = tmp_path / "again.csv"
    again.to_nickname_file(again_path)
    assert pyclickplc.read_csv(again_path) == pyclickplc.read_csv(path)
    assert [(s.name, s.kind, s.count) for s in again._structures] == [("A_Prod", "named_array", 12)]


def test_a_long_name_that_pyrung_made_for_a_block_slot_is_left_out(tmp_path):
    blocks = ClickBlocks()
    readings = Block("Line1_Reading_Archives", TagType.INT, 1, 200)
    mapping = TagMap([readings.map_to(blocks.ds.select(1, 200))], include_system=False)
    path = tmp_path / "nicknames.csv"
    mapping.to_nickname_file(path)
    rows = {row.display_address: row.nickname for row in pyclickplc.read_csv(path).values()}
    assert rows["DS99"] == "Line1_Reading_Archives99"
    assert rows.get("DS100", "") == ""
    again = TagMap.from_nickname_file(path)
    (entry,) = again.blocks()
    assert entry.logical[100].name == "Line1_Reading_Archives100"
    assert again.resolve(entry.logical, 100) == "DS100"


def test_a_long_first_instance_name_is_still_reported():
    """The import reads the field's name from the first instance, so it must fit."""
    blocks = ClickBlocks()
    counts = _Count("A_Production_Line", count=2)
    with Program() as logic:
        with rung(blocks.x[1]):
            copy(1, counts[1].ProcessedCtToday)
    mapping = TagMap(counts.map_to(blocks.ds.select(1, 4)))
    findings = _too_long(mapping.validate(logic, mode="strict"))
    assert [f.message.split(" at ")[1][:4] for f in findings] == ["DS1 "]
