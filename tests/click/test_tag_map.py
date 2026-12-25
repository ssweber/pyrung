"""Tests for Click TagMap logical-to-hardware mapping."""

from __future__ import annotations

from enum import IntEnum
from typing import Any, cast

import pyclickplc
import pytest
from pyclickplc.addresses import AddressRecord, get_addr_key
from pyclickplc.banks import DataType

from pyrung.click import QUIET_FLAGS, ClickBlocks, SystemNicknameRepairRequired, TagMap

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()
from pyrung.click.tag_map._nickname_io import nickname_records
from pyrung.click.tag_map._parsers import (
    TagMeta,
    _compose_address_comment,
    _extract_address_comment,
    format_tag_meta,
    parse_tag_meta,
)
from pyrung.core import PLC, Block, Bool, Char, Int, Or, Physical, Program, Tag, TagType, out, rung


def test_resolve_standalone_tag():
    valve = Bool("Valve")
    mapping = TagMap({valve: c[1]})

    assert mapping.resolve(valve) == "C1"
    assert mapping.resolve("Valve") == "C1"


def test_from_nickname_file_surfaces_documented_system_repairs(tmp_path):
    path = tmp_path / "nicknames.csv"
    path.write_text(
        "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n"
        'SD132,INT,"_Port1_AL_Denied_Count",0,No,""\n'
        'SD133,INT,"_WLAN_AL_Denied_Count",0,No,""\n'
        'SD134,INT,"",0,No,""\n'
        'SD135,INT,"",0,No,""\n',
        encoding="utf-8",
    )

    with pytest.raises(SystemNicknameRepairRequired) as exc_info:
        TagMap.from_nickname_file(path)

    repairs = exc_info.value.repairs
    assert [repair.display_address for repair in repairs] == ["SD132", "SD133"]
    assert repairs[0].replacement == "_Port1_AL_Denied_No1_Cnt"
    assert "CLICK system nicknames need repair" in str(exc_info.value)


_CSV_HEADER = "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n"


def test_from_nickname_file_strips_the_spaces_around_a_nickname(tmp_path):
    path = tmp_path / "nicknames.csv"
    path.write_text(_CSV_HEADER + 'C1,BIT," Pump ",0,No,""\n', encoding="utf-8")

    mapping = TagMap.from_nickname_file(path)

    assert mapping.resolve("Pump") == "C1"


def test_from_nickname_file_names_the_line_of_a_malformed_row(tmp_path):
    path = tmp_path / "nicknames.csv"
    path.write_text(
        _CSV_HEADER + 'C1,BIT,"Pump",0,No,""\n' + 'ZZ9,BIT,"Valve",0,No,""\n', encoding="utf-8"
    )

    with pytest.raises(ValueError, match=r"nicknames\.csv line 3: Address 'ZZ9' is not a CLICK"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_reads_true_and_1_as_retentive(tmp_path):
    path = tmp_path / "nicknames.csv"
    path.write_text(
        _CSV_HEADER + 'C1,BIT,"Pump",0,True,""\n' + 'C2,BIT,"Fan",0,1,""\n', encoding="utf-8"
    )

    mapping = TagMap.from_nickname_file(path)
    out_path = tmp_path / "out.csv"
    mapping.to_nickname_file(out_path)
    rows = pyclickplc.read_csv(out_path)

    assert rows[get_addr_key("C", 1)].retentive is True
    assert rows[get_addr_key("C", 2)].retentive is True


def test_from_nickname_file_refuses_names_that_differ_only_in_case(tmp_path):
    path = tmp_path / "nicknames.csv"
    path.write_text(
        _CSV_HEADER + 'C1,BIT,"Pump",0,No,""\n' + 'C2,BIT,"pump",0,No,""\n', encoding="utf-8"
    )

    with pytest.raises(ValueError, match=r"nicknames\.csv: nickname pump at C2 repeats Pump at C1"):
        TagMap.from_nickname_file(path)


@pytest.mark.parametrize("name", ["_always_on", "_Always_ON"], ids=["other_case", "exact"])
def test_from_nickname_file_refuses_a_row_that_repeats_a_system_nickname(tmp_path, name):
    path = tmp_path / "nicknames.csv"
    path.write_text(
        _CSV_HEADER + 'SC1,BIT,"_Always_ON",0,No,""\n' + f'DS1,INT,"{name}",0,No,""\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=f"{name} at DS1 repeats _Always_ON at SC1"):
        TagMap.from_nickname_file(path)


def test_resolve_block_slot():
    alarms = Block("Alarm", TagType.BOOL, 1, 3)
    mapping = TagMap({alarms: c.select(101, 103)})

    assert mapping.resolve(alarms, 1) == "C101"
    assert mapping.resolve(alarms, 3) == "C103"


def test_resolve_block_slot_sparse_bank():
    alarms = Block("Alarm", TagType.BOOL, 1, 17)
    mapping = TagMap({alarms: x.select(1, 21)})

    assert mapping.resolve(alarms, 17) == "X021"


def test_offset_for_block():
    alarms = Block("Alarm", TagType.BOOL, 1, 3)
    mapping = TagMap({alarms: c.select(101, 103)})

    assert mapping._offset_for(alarms) == 100


def test_offset_for_sparse_block_raises():
    alarms = Block("Alarm", TagType.BOOL, 1, 17)
    mapping = TagMap({alarms: x.select(1, 21)})

    with pytest.raises(ValueError, match="affine"):
        mapping._offset_for(alarms)


def test_map_to_syntax():
    valve = Bool("Valve")
    alarms = Block("Alarm", TagType.BOOL, 1, 2)
    mapping = TagMap([valve.map_to(c[1]), alarms.map_to(c.select(101, 102))])

    assert mapping.resolve("Valve") == "C1"
    assert mapping.resolve(alarms, 2) == "C102"


def test_dict_constructor():
    valve = Bool("Valve")
    alarms = Block("Alarm", TagType.BOOL, 1, 2)
    mapping = TagMap({valve: c[1], alarms: c.select(101, 102)})

    assert mapping.resolve("Valve") == "C1"
    assert mapping.resolve(alarms, 1) == "C101"


def test_empty_map():
    mapping = TagMap(include_system=False)

    assert len(mapping) == 0
    assert mapping.tags() == ()
    assert mapping.blocks() == ()
    assert mapping.entries == ()
    assert mapping.mapped_slots() == ()


def test_contains_tag_name_and_object():
    valve = Bool("Valve")
    mapping = TagMap({valve: c[1]})

    assert "Valve" in mapping
    assert valve in mapping
    assert Bool("Valve") in mapping


def test_mapped_slots_include_standalone_and_block_slots():
    valve = Bool("Valve")
    alarms = Block("Alarm", TagType.BOOL, 1, 2)
    mapping = TagMap({valve: c[1], alarms: x.select(1, 2)}, include_system=False)

    slots = mapping.mapped_slots()
    assert len(slots) == 3

    assert slots[0].hardware_address == "C1"
    assert slots[0].memory_type == "C"
    assert slots[0].address == 1
    assert slots[0].logical_name == "Valve"
    assert slots[0].default is False

    assert slots[1].hardware_address == "X001"
    assert slots[1].memory_type == "X"
    assert slots[1].address == 1
    assert slots[1].logical_name == "Alarm1"

    assert slots[2].hardware_address == "X002"
    assert slots[2].memory_type == "X"
    assert slots[2].address == 2
    assert slots[2].logical_name == "Alarm2"


def test_mapped_slots_use_canonical_default_metadata():
    value = Tag("Value", TagType.INT, default=5)
    mapping = TagMap({value: ds[1]}, include_system=False)

    slots = mapping.mapped_slots()
    assert len(slots) == 1
    assert slots[0].default == 5


def test_mapped_slots_reuses_frozen_snapshot():
    value = Tag("Value", TagType.INT)
    mapping = TagMap({value: ds[1]}, include_system=False)

    assert mapping.mapped_slots() is mapping.mapped_slots()


def test_contains_block():
    alarms = Block("Alarm", TagType.BOOL, 1, 2)
    mapping = TagMap({alarms: c.select(101, 102)})

    assert alarms in mapping


def test_len_counts_entries_not_slots():
    valve = Bool("Valve")
    alarms = Block("Alarm", TagType.BOOL, 1, 20)
    mapping = TagMap({valve: c[1], alarms: c.select(101, 120)})

    assert len(mapping) == 2


def test_type_mismatch_tag_raises():
    value = Tag("Value", TagType.INT)

    with pytest.raises(ValueError, match="Tag 'Value' is INT, and C holds BOOL"):
        TagMap({value: c[1]})


def test_type_mismatch_block_raises():
    values = Block("Values", TagType.INT, 1, 2)

    with pytest.raises(ValueError, match="Block 'Values' is INT, and C holds BOOL"):
        TagMap({values: c.select(101, 102)})


def test_block_size_mismatch_raises():
    alarms = Block("Alarm", TagType.BOOL, 1, 20)

    with pytest.raises(ValueError, match="has 20 slots, but the CLICK range it maps to has 17"):
        TagMap({alarms: x.select(1, 21)})


def test_address_conflict_tag_tag_raises():
    valve = Bool("Valve")
    pump = Bool("Pump")

    with pytest.raises(ValueError, match="conflict"):
        TagMap({valve: c[1], pump: c[1]})


def test_address_conflict_tag_block_raises():
    valve = Bool("Valve")
    alarms = Block("Alarm", TagType.BOOL, 1, 3)

    with pytest.raises(ValueError, match="map to the same CLICK address"):
        TagMap({valve: c[101], alarms: c.select(100, 102)})


def test_address_conflict_block_block_raises():
    alarm_a = Block("AlarmA", TagType.BOOL, 1, 3)
    alarm_b = Block("AlarmB", TagType.BOOL, 1, 3)

    with pytest.raises(ValueError, match="map to the same CLICK address"):
        TagMap({alarm_a: c.select(100, 102), alarm_b: c.select(102, 104)})


def test_name_conflict_standalone_tags_raises():
    first = Bool("Valve")
    second = Bool("Valve")

    with pytest.raises(ValueError, match="Two tags have the name"):
        TagMap([first.map_to(c[1]), second.map_to(c[2])])


def test_name_conflict_standalone_and_block_slot_raises():
    valve = Bool("Alarm1")
    alarms = Block("Alarm", TagType.BOOL, 1, 2)
    with pytest.raises(ValueError, match="Two tags have the name"):
        TagMap({valve: c[1], alarms: c.select(101, 102)})


def test_name_conflict_across_blocks_raises():
    alarm_a = Block("AlarmA", TagType.BOOL, 1, 1)
    alarm_b = Block("AlarmB", TagType.BOOL, 1, 1)
    alarm_a.slot(1, name="Shared")
    alarm_b.slot(1, name="Shared")

    with pytest.raises(ValueError, match="Two tags have the name"):
        TagMap({alarm_a: c.select(101, 101), alarm_b: c.select(201, 201)})


def test_name_conflict_from_block_name_ending_in_digit_has_specific_hint():
    template = Block("Template.Subroutines", TagType.BOOL, 26, 26)
    template_2 = Block("Template.Subroutines2", TagType.BOOL, 6, 6)

    with pytest.raises(ValueError, match="does not end in a number"):
        TagMap({template: c.select(101, 101), template_2: c.select(201, 201)})


def test_block_slot_name_rename_exported_to_csv(tmp_path):
    alarms = Block("Alarm", TagType.BOOL, 1, 2)
    alarms.slot(1, name="Alarm_1")
    mapping = TagMap({alarms: c.select(101, 102)})
    path = tmp_path / "renamed.csv"
    mapping.to_nickname_file(path)
    rows = pyclickplc.read_csv(path)
    assert rows[get_addr_key("C", 101)].nickname == "Alarm_1"


def test_nickname_validation_warnings_standalone():
    bad = Bool("Bad-Name")
    mapping = TagMap({bad: c[1]})

    assert mapping.warnings
    assert "invalid" in mapping.warnings[0]


def test_nickname_validation_warnings_block_slots():
    bad_block = Block("Bad-", TagType.BOOL, 1, 2)
    mapping = TagMap({bad_block: c.select(101, 102)})

    assert mapping.warnings


def test_nickname_validation_warns_leading_underscore():
    mapping = TagMap({Bool("_Bad"): c[1]})

    assert mapping.warnings
    assert "Cannot start with _" in mapping.warnings[0]


def test_nickname_file_is_cp1252_and_reads_back(tmp_path):
    mapping = TagMap({Int("Température"): ds[1]})

    path = tmp_path / "accent.csv"
    mapping.to_nickname_file(path)

    assert b'"Temp\xe9rature"' in path.read_bytes()
    assert TagMap.from_nickname_file(path).resolve("Température") == "DS1"
    assert pyclickplc.read_csv(path)[get_addr_key("DS", 1)].nickname == "Température"


@pytest.mark.parametrize("nickname", ["温度", "Pump😀"])
def test_nickname_file_refuses_a_character_cp1252_lacks(tmp_path, nickname):
    mapping = TagMap({Int(nickname): ds[1]})

    with pytest.raises(ValueError, match=r"DS1 .*cp1252"):
        mapping.to_nickname_file(tmp_path / "bad.csv")


def test_to_nickname_file_sparse_only_mapped_rows(tmp_path):
    valve = Bool("Valve")
    alarms = Block("Alarm", TagType.BOOL, 1, 2)
    mapping = TagMap({valve: c[1], alarms: c.select(101, 102)})

    path = tmp_path / "mapped.csv"
    count = mapping.to_nickname_file(path)
    rows = pyclickplc.read_csv(path)

    assert count == 3
    assert len(rows) == 3
    assert get_addr_key("C", 1) in rows
    assert get_addr_key("C", 101) in rows
    assert get_addr_key("C", 102) in rows


def test_to_nickname_file_uses_first_class_slot_name_and_runtime_policy(tmp_path):
    alarms = Block("Alarm", TagType.BOOL, 1, 1, retentive=False)
    alarms.slot(1, name="Alarm_1", retentive=True, default=True, comment="First alarm")
    mapping = TagMap({alarms: c.select(101, 101)})

    path = tmp_path / "slot_metadata.csv"
    mapping.to_nickname_file(path)
    rows = pyclickplc.read_csv(path)
    record = rows[get_addr_key("C", 101)]

    assert record.nickname == "Alarm_1"
    assert record.retentive is True
    assert record.initial_value == "1"
    assert record.comment == "<Alarm:block /> First alarm"


def test_to_nickname_file_uses_first_class_slot_runtime_policy(tmp_path):
    alarms = Block("AlarmCfg", TagType.BOOL, 1, 1, retentive=False)
    alarms.slot(1, retentive=True, default=True)
    mapping = TagMap({alarms: c.select(301, 301)})

    path = tmp_path / "slot_runtime.csv"
    mapping.to_nickname_file(path)
    rows = pyclickplc.read_csv(path)
    record = rows[get_addr_key("C", 301)]

    assert record.retentive is True
    assert record.initial_value == "1"


def test_from_nickname_file_round_trip(tmp_path):
    valve = Bool("Valve", comment="Main valve")
    alarms = Block("Alarm", TagType.BOOL, 1, 2)
    alarms.slot(1, name="Alarm_1", default=True, comment="First alarm")
    alarms.slot(2, comment="Last alarm")
    mapping = TagMap({valve: c[1], alarms: c.select(101, 102)})

    path = tmp_path / "round_trip.csv"
    mapping.to_nickname_file(path)
    restored = TagMap.from_nickname_file(path)

    assert restored.resolve("Valve") == "C1"
    assert restored.tags()[0].logical.comment == "Main valve"
    restored_block = next(block_entry.logical for block_entry in restored.blocks())
    assert restored.resolve(restored_block, 1) == "C101"
    assert restored_block[1].name == "Alarm_1"
    assert restored_block[1].default is True
    assert restored_block[1].comment == "First alarm"
    assert restored_block[2].comment == "Last alarm"


def test_tag_meta_parser_round_trips_valid_metadata():
    meta, remaining = parse_tag_meta("[choices=IDLE:0|RUN:1, readonly] Motor speed")

    assert meta == TagMeta(readonly=True, choices={0: "IDLE", 1: "RUN"})
    assert remaining == "Motor speed"
    assert format_tag_meta(meta) == "[readonly, choices=IDLE:0|RUN:1]"


def test_tag_meta_parser_accepts_bool_choice_preset():
    meta, remaining = parse_tag_meta("[choices=Bool] Enabled flag")

    assert meta == TagMeta(choices={0: "False", 1: "True"})
    assert remaining == "Enabled flag"
    assert format_tag_meta(meta) == "[choices=Bool]"


def test_tag_meta_parser_formats_verbose_bool_choices_as_preset():
    meta, remaining = parse_tag_meta("[choices=False:0|True:1] Enabled flag")

    assert meta == TagMeta(choices={0: "False", 1: "True"})
    assert remaining == "Enabled flag"
    assert format_tag_meta(meta) == "[choices=Bool]"


def test_tag_meta_parser_round_trips_range_metadata():
    meta, remaining = parse_tag_meta("[min=0,max=100,uom=psi] Pressure")

    assert meta == TagMeta(min=0, max=100, uom="psi")
    assert remaining == "Pressure"
    assert format_tag_meta(meta) == "[min=0, max=100, uom=psi]"


def test_tag_meta_parser_round_trips_physical_metadata():
    meta, remaining = parse_tag_meta(
        "[link=Enable, physical=MotorFb, on_delay=T#2ms, off_delay=T#1ms, system=Line1] Feedback"
    )

    assert remaining == "Feedback"
    assert meta == TagMeta(
        link="Enable",
        physical="MotorFb",
        on_delay="T#2ms",
        off_delay="T#1ms",
        system="Line1",
    )
    assert (
        format_tag_meta(meta)
        == "[link=Enable, physical=MotorFb, on_delay=T#2ms, off_delay=T#1ms, system=Line1]"
    )


def test_tag_meta_link_takes_a_trigger():
    meta, remaining = parse_tag_meta("[link=State:SORTING, on_delay=1s] Sorted")

    assert remaining == "Sorted"
    assert meta == TagMeta(link="State:SORTING", on_delay="1s")
    assert format_tag_meta(meta) == "[link=State:SORTING, on_delay=1s]"


def test_tag_meta_link_takes_a_normally_closed_enable():
    meta, remaining = parse_tag_meta("[link=~Vent_Sol, on_delay=1s] Vent")

    assert remaining == "Vent"
    assert meta == TagMeta(link="~Vent_Sol", on_delay="1s")
    assert format_tag_meta(meta) == "[link=~Vent_Sol, on_delay=1s]"


def test_tag_meta_link_rejects_normally_closed_with_a_trigger():
    with pytest.raises(ValueError, match="Invalid bracket metadata link value"):
        parse_tag_meta("[link=~State:A, on_delay=1s] Sorted")


def test_tag_meta_link_rejects_a_second_trigger():
    with pytest.raises(ValueError, match="Invalid bracket metadata link value"):
        parse_tag_meta("[link=State:A:B, on_delay=1s] Sorted")


def test_tag_meta_rejects_system_without_physical_details():
    with pytest.raises(ValueError, match="system= in bracket metadata needs a physical key"):
        parse_tag_meta("[system=Line1] Feedback")


def test_tag_meta_parser_preserves_deterministic_order_with_range_metadata():
    meta = TagMeta(
        readonly=True,
        external=True,
        final=True,
        public=True,
        choices={0: "Off", 1: "On"},
        min=0,
        max=100,
        uom="psi",
    )

    assert (
        format_tag_meta(meta)
        == "[readonly, external, final, public, min=0, max=100, uom=psi, choices=Off:0|On:1]"
    )


def test_tag_meta_parser_leaves_literal_bracket_text_untouched():
    meta, remaining = parse_tag_meta("[WIP] Motor speed")
    comment, extracted_meta, extra, _ = _extract_address_comment("[WIP] Motor speed")

    assert meta is None
    assert remaining == "[WIP] Motor speed"
    assert comment == "[WIP] Motor speed"
    assert extracted_meta is None
    assert extra == ""
    assert _compose_address_comment(comment, tag_meta=extracted_meta) == "[WIP] Motor speed"


def test_format_tag_meta_rejects_invalid_choice_label_characters():
    with pytest.raises(ValueError, match="choice label"):
        format_tag_meta(TagMeta(choices={0: "Run|Fast"}))


def test_nickname_file_round_trip_preserves_block_tag_meta_bg_color_and_comment(tmp_path):
    class Mode(IntEnum):
        IDLE = 0
        RUN = 1

    mode_block = Block("Mode", TagType.INT, 1, 1, comment_extra='bg="#FFCDD2"')
    mode_block.slot(1, comment="Motor speed", choices=Mode, readonly=True)
    mapping = TagMap({mode_block: ds.select(501, 501)})

    path = tmp_path / "tag_meta_round_trip.csv"
    mapping.to_nickname_file(path)
    rows = pyclickplc.read_csv(path)
    record = rows[get_addr_key("DS", 501)]

    assert (
        record.comment == '<Mode:block bg="#FFCDD2" /> [readonly, choices=IDLE:0|RUN:1] Motor speed'
    )

    comment, tag_meta, extra, _ = _extract_address_comment(record.comment, "Mode:block")
    assert comment == "Motor speed"
    assert tag_meta == TagMeta(readonly=True, choices={0: "IDLE", 1: "RUN"})
    assert extra == ""

    restored = TagMap.from_nickname_file(path)
    restored_block = restored.blocks()[0].logical

    assert restored_block.comment_extra == 'bg="#FFCDD2"'
    assert restored_block[1].comment_extra == ""
    assert restored_block[1].comment == "Motor speed"
    assert restored_block[1].choices == {0: "IDLE", 1: "RUN"}
    assert restored_block[1].readonly is True


def test_nickname_file_round_trip_preserves_range_tag_meta(tmp_path):
    pressure = Tag("Pressure", TagType.REAL, min=0, max=100, uom="psi")
    mapping = TagMap({pressure: df[101]})

    path = tmp_path / "range_meta_round_trip.csv"
    mapping.to_nickname_file(path)
    rows = pyclickplc.read_csv(path)
    record = rows[get_addr_key("DF", 101)]

    assert record.comment == "[min=0, max=100, uom=psi]"

    restored = TagMap.from_nickname_file(path)
    restored_tag = restored.tags()[0].logical
    assert restored_tag.min == 0
    assert restored_tag.max == 100
    assert restored_tag.uom == "psi"


def test_nickname_file_emits_bool_choice_preset_for_int_boolean_tags(tmp_path):
    enabled = Tag("Enabled", TagType.INT, choices={0: "False", 1: "True"})
    mapping = TagMap({enabled: ds[501]})

    path = tmp_path / "int_bool_meta.csv"
    mapping.to_nickname_file(path)
    rows = pyclickplc.read_csv(path)
    record = rows[get_addr_key("DS", 501)]

    assert record.comment == "[choices=Bool]"

    restored = TagMap.from_nickname_file(path)
    restored_tag = restored.tags()[0].logical
    assert restored_tag.type == TagType.INT
    assert restored_tag.choices == {0: "False", 1: "True"}


def test_nickname_file_round_trip_preserves_physical_tag_meta(tmp_path):
    feedback_physical = Physical("MotorFb", on_delay="T#2ms", off_delay="T#1ms")
    running = Tag("Running", TagType.BOOL, physical=feedback_physical, link="Enable")
    mapping = TagMap({running: c[101]})

    path = tmp_path / "physical_meta_round_trip.csv"
    mapping.to_nickname_file(path)
    rows = pyclickplc.read_csv(path)
    record = rows[get_addr_key("C", 101)]

    assert record.comment == "[link=Enable, physical=MotorFb, on_delay=T#2ms, off_delay=T#1ms]"

    restored = TagMap.from_nickname_file(path)
    restored_tag = restored.tags()[0].logical
    assert restored_tag.link == "Enable"
    assert restored_tag.physical == feedback_physical


@pytest.mark.parametrize(
    ("keywords", "tag_type", "addr", "expected_tokens"),
    [
        (dict(ramp_on=0.8, ramp_off=-0.05), TagType.REAL, df[101], "ramp_on=0.8, ramp_off=-0.05"),
        (dict(ramp_on=2.5), TagType.REAL, df[104], "ramp_on=2.5]"),
        (
            dict(approach_to=180.0, approach_rate=0.3),
            TagType.REAL,
            df[102],
            "approach_to=180, approach_rate=0.3",
        ),
        (
            dict(approach_to="SetPt", approach_rate=0.3),
            TagType.REAL,
            df[103],
            "approach_to=SetPt, approach_rate=0.3",
        ),
        (
            dict(flasher_on="8ms", flasher_off="8ms"),
            TagType.BOOL,
            c[201],
            "flasher_on=8ms, flasher_off=8ms",
        ),
        (dict(timed="200ms", maintained=True), TagType.BOOL, c[202], "timed=200ms, maintained"),
        (dict(timed="1s"), TagType.BOOL, c[203], "timed=1s]"),
        (dict(toggle=True), TagType.BOOL, c[204], "link=Enable, toggle]"),
    ],
)
def test_nickname_file_round_trip_preserves_physical_keys(
    tmp_path, keywords, tag_type, addr, expected_tokens
):
    # Every kind must survive to_nickname_file -> from_nickname_file, written as its own keys.
    physical = Physical("Fb", **keywords)
    fb = Tag("Fb", tag_type, physical=physical, link="Enable")
    mapping = TagMap({fb: addr}, include_system=False)

    path = tmp_path / "physical_keys_round_trip.csv"
    mapping.to_nickname_file(path)
    record = next(r for r in pyclickplc.read_csv(path).values() if r.nickname == "Fb")
    assert expected_tokens in record.comment

    restored = TagMap.from_nickname_file(path)
    restored_tag = next(e.logical for e in restored.tags() if e.logical.name == "Fb")
    assert restored_tag.physical == physical


def test_from_nickname_file_resolves_named_physical_reference(tmp_path):
    path = tmp_path / "physical_reference.csv"
    records = {
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="FirstFb",
            comment="[physical=MotorFb, on_delay=T#2ms, off_delay=T#1ms]",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 102): AddressRecord(
            memory_type="C",
            address=102,
            nickname="SecondFb",
            comment="[link=Cmd, physical=MotorFb]",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    first, second = [entry.logical for entry in restored.tags()]

    assert first.physical == Physical("MotorFb", on_delay="T#2ms", off_delay="T#1ms")
    assert second.physical == first.physical
    assert second.link == "Cmd"


def test_from_nickname_file_rejects_conflicting_physical_definition(tmp_path):
    path = tmp_path / "physical_conflict.csv"
    records = {
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="FirstFb",
            comment="[physical=MotorFb, on_delay=T#2ms]",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 102): AddressRecord(
            memory_type="C",
            address=102,
            nickname="SecondFb",
            comment="[physical=MotorFb, on_delay=T#3ms]",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="conflicts"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_hydrates_block_slot_runtime_policy(tmp_path):
    path = tmp_path / "slot_runtime_import.csv"
    records = {
        get_addr_key("C", 401): AddressRecord(
            memory_type="C",
            address=401,
            nickname="AlarmCfg1",
            comment="<AlarmCfg:block>",
            initial_value="1",
            retentive=True,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 402): AddressRecord(
            memory_type="C",
            address=402,
            nickname="AlarmCfg2",
            comment="</AlarmCfg:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    block = restored.blocks()[0].logical
    assert block[1].retentive is True
    # A CLICK never loads a retentive row's initial value. The export writes it back.
    assert block[1].default is False
    assert block[2].retentive is False
    assert block[2].default is False
    exported = tmp_path / "exported.csv"
    restored.to_nickname_file(exported)
    assert pyclickplc.read_csv(exported)[get_addr_key("C", 401)].initial_value == "1"


def test_from_nickname_file_sparse_block_rows_preserve_full_span(tmp_path):
    path = tmp_path / "sparse.csv"
    records = {
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="Alarm1",
            comment="<Alarm:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 200): AddressRecord(
            memory_type="C",
            address=200,
            nickname="Alarm100",
            comment="</Alarm:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    assert len(restored.blocks()) == 1

    block = restored.blocks()[0].logical
    assert block.start == 1
    assert block.end == 100
    assert restored.resolve(block, 1) == "C101"
    assert restored.resolve(block, 100) == "C200"


def test_from_nickname_file_rejects_blank_block_nickname(tmp_path):
    path = tmp_path / "marker_only_boundary.csv"
    records = {
        get_addr_key("C", 401): AddressRecord(
            memory_type="C",
            address=401,
            nickname="AlarmCfg1",
            comment="<AlarmCfg:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 402): AddressRecord(
            memory_type="C",
            address=402,
            nickname="",
            comment="</AlarmCfg:block>",
            initial_value="",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    block = restored.blocks()[0].logical

    assert restored.resolve(block, 1) == "C401"
    assert restored.resolve(block, 2) == "C402"
    assert block[1].name == "AlarmCfg1"
    assert block[2].name == "AlarmCfg2"


def test_from_nickname_file_allows_blank_block_nickname_when_boundary_has_extra_metadata(tmp_path):
    path = tmp_path / "blank_block_name.csv"
    records = {
        get_addr_key("C", 401): AddressRecord(
            memory_type="C",
            address=401,
            nickname="AlarmCfg1",
            comment="<AlarmCfg:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 402): AddressRecord(
            memory_type="C",
            address=402,
            nickname="",
            comment="</AlarmCfg:block> Boundary note",
            initial_value="1",
            retentive=True,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    block = restored.blocks()[0].logical

    assert restored.resolve(block, 2) == "C402"
    assert block[2].name == "AlarmCfg2"
    assert block[2].comment == "Boundary note"
    assert block[2].default is False  # a retentive row starts at zero
    assert block[2].retentive is True
    exported = tmp_path / "exported.csv"
    restored.to_nickname_file(exported)
    assert pyclickplc.read_csv(exported)[get_addr_key("C", 402)].initial_value == "1"


def test_from_nickname_file_allows_blank_block_nickname_for_internal_metadata_row(tmp_path):
    path = tmp_path / "blank_internal_block_name.csv"
    records = {
        get_addr_key("C", 501): AddressRecord(
            memory_type="C",
            address=501,
            nickname="AlarmCfg1",
            comment="<AlarmCfg:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 502): AddressRecord(
            memory_type="C",
            address=502,
            nickname="",
            comment="Held state",
            initial_value="1",
            retentive=True,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 503): AddressRecord(
            memory_type="C",
            address=503,
            nickname="AlarmCfg3",
            comment="</AlarmCfg:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    block = restored.blocks()[0].logical

    assert restored.resolve(block, 2) == "C502"
    assert block[2].name == "AlarmCfg2"
    assert block[2].comment == "Held state"
    assert block[2].default is False  # a retentive row starts at zero
    assert block[2].retentive is True
    exported = tmp_path / "exported.csv"
    restored.to_nickname_file(exported)
    assert pyclickplc.read_csv(exported)[get_addr_key("C", 502)].initial_value == "1"


def test_from_nickname_file_rejects_invalid_block_nickname(tmp_path):
    path = tmp_path / "invalid_block_name.csv"
    records = {
        get_addr_key("C", 501): AddressRecord(
            memory_type="C",
            address=501,
            nickname="Bad-Name",
            comment="<AlarmCfg:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 502): AddressRecord(
            memory_type="C",
            address=502,
            nickname="AlarmCfg2",
            comment="</AlarmCfg:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="C501"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_rejects_duplicate_block_nickname(tmp_path):
    path = tmp_path / "duplicate_block_name.csv"
    records = {
        get_addr_key("C", 601): AddressRecord(
            memory_type="C",
            address=601,
            nickname="AlarmCfg",
            comment="<AlarmCfg:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 602): AddressRecord(
            memory_type="C",
            address=602,
            nickname="AlarmCfg",
            comment="</AlarmCfg:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="C602"):
        TagMap.from_nickname_file(path)


def test_block_entry_by_name_found():
    alarms = Block("Alarm", TagType.BOOL, 1, 3)
    mapping = TagMap({alarms: c.select(101, 103)})

    entry = mapping._block_entry_by_name("Alarm")
    assert entry is not None
    assert entry.logical is alarms


def test_block_entry_by_name_not_found():
    mapping = TagMap(include_system=False)

    assert mapping._block_entry_by_name("NoSuchBlock") is None


def test_from_nickname_file_udt_grouping_success(tmp_path):
    path = tmp_path / "udt_success.csv"
    records = {
        get_addr_key("DS", 1001): AddressRecord(
            memory_type="DS",
            address=1001,
            nickname="Alarm1_id",
            comment="<Alarm.id:udt>",
            initial_value="1",
            retentive=True,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 1002): AddressRecord(
            memory_type="DS",
            address=1002,
            nickname="Alarm2_id",
            comment="</Alarm.id:udt>",
            initial_value="2",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="Alarm1_On",
            comment="<Alarm.On:udt>",
            initial_value="1",
            retentive=True,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 102): AddressRecord(
            memory_type="C",
            address=102,
            nickname="Alarm2_On",
            comment="</Alarm.On:udt>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    assert len(restored.structures) == 1
    struct = restored.structures[0]
    assert struct.kind == "udt"
    assert struct.name == "Alarm"
    assert struct.count == 2
    assert struct.stride is None
    assert restored.structure_by_name("Alarm") == struct
    assert restored.structure_warnings == ()

    runtime = cast(Any, struct.runtime)
    assert restored.resolve(runtime[2].id) == "DS1002"
    assert restored.resolve(runtime[1].On) == "C101"


def test_from_nickname_file_udt_grouping_count_mismatch_falls_back(tmp_path):
    path = tmp_path / "udt_fallback.csv"
    records = {
        get_addr_key("DS", 1001): AddressRecord(
            memory_type="DS",
            address=1001,
            nickname="Alarm1_id",
            comment="<Alarm.id:udt>",
            initial_value="1",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 1002): AddressRecord(
            memory_type="DS",
            address=1002,
            nickname="Alarm2_id",
            comment="</Alarm.id:udt>",
            initial_value="2",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="Alarm1_On",
            comment="<Alarm.On:udt />",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    assert restored.structures == ()
    assert restored.structure_by_name("Alarm") is None
    assert restored.structure_warnings
    assert "Alarm" in restored.structure_warnings[0]
    assert restored._block_entry_by_name("Alarm.id") is not None
    assert restored._block_entry_by_name("Alarm.On") is not None


def test_from_nickname_file_udt_grouping_count_mismatch_fails_in_strict_mode(tmp_path):
    path = tmp_path / "udt_fallback_fail.csv"
    records = {
        get_addr_key("DS", 1001): AddressRecord(
            memory_type="DS",
            address=1001,
            nickname="Alarm1_id",
            comment="<Alarm.id:udt>",
            initial_value="1",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 1002): AddressRecord(
            memory_type="DS",
            address=1002,
            nickname="Alarm2_id",
            comment="</Alarm.id:udt>",
            initial_value="2",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="Alarm1_On",
            comment="<Alarm.On:udt />",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="Cannot import the :udt fields of 'Alarm' as one udt"):
        TagMap.from_nickname_file(path, mode="strict")


def test_from_nickname_file_udt_grouping_success_in_strict_mode(tmp_path):
    path = tmp_path / "udt_success_strict_mode.csv"
    records = {
        get_addr_key("DS", 1001): AddressRecord(
            memory_type="DS",
            address=1001,
            nickname="Alarm1_id",
            comment="<Alarm.id:udt>",
            initial_value="1",
            retentive=True,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 1002): AddressRecord(
            memory_type="DS",
            address=1002,
            nickname="Alarm2_id",
            comment="</Alarm.id:udt>",
            initial_value="2",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="Alarm1_On",
            comment="<Alarm.On:udt>",
            initial_value="1",
            retentive=True,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 102): AddressRecord(
            memory_type="C",
            address=102,
            nickname="Alarm2_On",
            comment="</Alarm.On:udt>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path, mode="strict")
    assert len(restored.structures) == 1
    assert restored.structures[0].kind == "udt"
    assert restored.structure_warnings == ()


def test_from_nickname_file_named_array_success(tmp_path):
    path = tmp_path / "named_array_success.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="AlarmPacked1_id",
            comment="<AlarmPacked:named_array(2,3)>",
            initial_value="1",
            retentive=True,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 502): AddressRecord(
            memory_type="DS",
            address=502,
            nickname="AlarmPacked1_val",
            comment="",
            initial_value="10",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 503): AddressRecord(
            memory_type="DS",
            address=503,
            nickname="",
            comment="",
            initial_value="",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 504): AddressRecord(
            memory_type="DS",
            address=504,
            nickname="AlarmPacked2_id",
            comment="",
            initial_value="2",
            retentive=True,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 505): AddressRecord(
            memory_type="DS",
            address=505,
            nickname="AlarmPacked2_val",
            comment="",
            initial_value="20",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 506): AddressRecord(
            memory_type="DS",
            address=506,
            nickname="",
            comment="</AlarmPacked:named_array(2,3)>",
            initial_value="",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    assert len(restored.structures) == 1
    struct = restored.structures[0]
    assert struct.kind == "named_array"
    assert struct.name == "AlarmPacked"
    assert struct.count == 2
    assert struct.stride == 3
    assert restored.structure_warnings == ()

    runtime = cast(Any, struct.runtime)
    assert restored.resolve(runtime[1].id) == "DS501"
    assert restored.resolve(runtime[2].id) == "DS504"
    assert restored.resolve(runtime[2].val) == "DS505"


def test_from_nickname_file_named_array_sparse_nicknames_accepted(tmp_path):
    """Sparse nicknames are fine — only populated rows are registered."""
    path = tmp_path / "named_array_sparse.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="AlarmPacked1_id",
            comment="<AlarmPacked:named_array(2,3)>",
            initial_value="1",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 502): AddressRecord(
            memory_type="DS",
            address=502,
            nickname="AlarmPacked1_val",
            comment="",
            initial_value="10",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 504): AddressRecord(
            memory_type="DS",
            address=504,
            nickname="AlarmPacked2_id",
            comment="",
            initial_value="2",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 506): AddressRecord(
            memory_type="DS",
            address=506,
            nickname="",
            comment="</AlarmPacked:named_array(2,3)>",
            initial_value="",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    mapping = TagMap.from_nickname_file(path)
    struct = mapping.structure_by_name("AlarmPacked")
    assert struct is not None
    runtime = cast(Any, struct.runtime)
    assert mapping.resolve(runtime[1].id) == "DS501"
    assert mapping.resolve(runtime[2].id) == "DS504"


def test_from_nickname_file_named_array_bad_nickname_pattern_raises(tmp_path):
    path = tmp_path / "named_array_bad_pattern.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="AlarmPacked1-id",
            comment="<AlarmPacked:named_array(1,1) />",
            initial_value="1",
            retentive=False,
            data_type=DataType.INT,
        )
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="invalid nickname"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_named_array_inconsistent_offset_raises(tmp_path):
    path = tmp_path / "named_array_bad_offset.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="AlarmPacked1_id",
            comment="<AlarmPacked:named_array(2,3)>",
            initial_value="1",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 502): AddressRecord(
            memory_type="DS",
            address=502,
            nickname="AlarmPacked1_val",
            comment="",
            initial_value="10",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 504): AddressRecord(
            memory_type="DS",
            address=504,
            nickname="AlarmPacked2_val",
            comment="",
            initial_value="20",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 505): AddressRecord(
            memory_type="DS",
            address=505,
            nickname="AlarmPacked2_id",
            comment="",
            initial_value="2",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 506): AddressRecord(
            memory_type="DS",
            address=506,
            nickname="",
            comment="</AlarmPacked:named_array(2,3)>",
            initial_value="",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="appears at offset"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_named_array_count_one_compact_names_infer_no_always_number(tmp_path):
    """count=1 with compact nicknames (Task_call) → always_number=False."""
    path = tmp_path / "na_compact.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="Task_call",
            comment="<Task:named_array(1,2)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 502): AddressRecord(
            memory_type="DS",
            address=502,
            nickname="Task_done",
            comment="</Task:named_array(1,2)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    struct = restored.structures[0]
    assert struct.name == "Task"
    assert struct.count == 1
    runtime = cast(Any, struct.runtime)
    assert runtime.always_number is False
    assert restored.resolve(runtime.call) == "DS501"
    assert restored.resolve(runtime.done) == "DS502"


def test_from_nickname_file_named_array_count_one_numbered_names_infer_always_number(tmp_path):
    """count=1 with numbered nicknames (Task1_call) → always_number=True."""
    path = tmp_path / "na_numbered.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="Task1_call",
            comment="<Task:named_array(1,2)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 502): AddressRecord(
            memory_type="DS",
            address=502,
            nickname="Task1_done",
            comment="</Task:named_array(1,2)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    struct = restored.structures[0]
    assert struct.name == "Task"
    assert struct.count == 1
    runtime = cast(Any, struct.runtime)
    assert runtime.always_number is True
    assert restored.resolve(runtime[1].call) == "DS501"
    assert restored.resolve(runtime[1].done) == "DS502"


def test_from_nickname_file_named_array_explicit_always_number_marker(tmp_path):
    """Explicit always_number in marker overrides inference."""
    path = tmp_path / "na_explicit.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="Task1_call",
            comment="<Task:named_array(1,2,always_number)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 502): AddressRecord(
            memory_type="DS",
            address=502,
            nickname="Task1_done",
            comment="</Task:named_array(1,2,always_number)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    struct = restored.structures[0]
    runtime = cast(Any, struct.runtime)
    assert runtime.always_number is True
    assert restored.resolve(runtime[1].call) == "DS501"


def test_from_nickname_file_structured_identifier_policy_rejects_invalid_tokens(tmp_path):
    path = tmp_path / "invalid_structured_name.csv"
    records = {
        get_addr_key("DS", 701): AddressRecord(
            memory_type="DS",
            address=701,
            nickname="Bad1",
            comment="<Alarm.bad-name:udt />",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        )
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="Invalid udt marker"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_rejects_duplicate_block_definition_names(tmp_path):
    path = tmp_path / "duplicate_block_defs.csv"
    records = {
        get_addr_key("DS", 801): AddressRecord(
            memory_type="DS",
            address=801,
            nickname="A1",
            comment="<Alarm.id:udt />",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 802): AddressRecord(
            memory_type="DS",
            address=802,
            nickname="A2",
            comment="<Alarm.id:udt />",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="Duplicate block definition name"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_named_array_bare_marker_infers_count_and_stride(tmp_path):
    """Task:named_array (no args) → count=1, stride inferred from row span."""
    path = tmp_path / "na_bare.csv"
    records = {
        get_addr_key("DS", 601): AddressRecord(
            memory_type="DS",
            address=601,
            nickname="Task_call",
            comment="<Task:named_array>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 602): AddressRecord(
            memory_type="DS",
            address=602,
            nickname="Task_done",
            comment="</Task:named_array>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    struct = restored.structures[0]
    assert struct.name == "Task"
    assert struct.count == 1
    assert struct.stride == 2
    runtime = cast(Any, struct.runtime)
    assert restored.resolve(runtime.call) == "DS601"
    assert restored.resolve(runtime.done) == "DS602"


def test_from_nickname_file_named_array_count_only_infers_stride(tmp_path):
    """Task:named_array(2) → count=2, stride inferred from row span / count."""
    path = tmp_path / "na_count_only.csv"
    records = {
        get_addr_key("DS", 701): AddressRecord(
            memory_type="DS",
            address=701,
            nickname="Task1_call",
            comment="<Task:named_array(2)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 702): AddressRecord(
            memory_type="DS",
            address=702,
            nickname="Task1_done",
            comment="",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 703): AddressRecord(
            memory_type="DS",
            address=703,
            nickname="Task2_call",
            comment="",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 704): AddressRecord(
            memory_type="DS",
            address=704,
            nickname="Task2_done",
            comment="</Task:named_array(2)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    struct = restored.structures[0]
    assert struct.name == "Task"
    assert struct.count == 2
    assert struct.stride == 2
    runtime = cast(Any, struct.runtime)
    assert restored.resolve(runtime[1].call) == "DS701"
    assert restored.resolve(runtime[2].done) == "DS704"


def test_from_nickname_file_named_array_indivisible_row_count_raises(tmp_path):
    """Task:named_array(3) with 4 rows → not divisible, raises."""
    path = tmp_path / "na_indivisible.csv"
    records = {
        get_addr_key("DS", 801): AddressRecord(
            memory_type="DS",
            address=801,
            nickname="Task1_a",
            comment="<Task:named_array(3)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 802): AddressRecord(
            memory_type="DS",
            address=802,
            nickname="",
            comment="",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 803): AddressRecord(
            memory_type="DS",
            address=803,
            nickname="",
            comment="",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 804): AddressRecord(
            memory_type="DS",
            address=804,
            nickname="",
            comment="</Task:named_array(3)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="not divisible"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_rejects_named_array_then_udt_same_name(tmp_path):
    """Same base name as :named_array then .attr:udt → error."""
    path = tmp_path / "na_then_udt.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="Alarm_id",
            comment="<Alarm:named_array(1,1) />",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="A1",
            comment="<Alarm.On:udt />",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="used as both"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_rejects_udt_then_named_array_same_name(tmp_path):
    """Same base name as .attr:udt then :named_array → error (DS bank first)."""
    path = tmp_path / "udt_then_na.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="Alarm_id",
            comment="<Alarm:named_array(1,1) />",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 601): AddressRecord(
            memory_type="DS",
            address=601,
            nickname="A1",
            comment="<Alarm.On:udt />",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="used as both named_array and udt"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_rejects_duplicate_named_array_markers(tmp_path):
    """Two :named_array markers for the same base name → error."""
    path = tmp_path / "dup_na.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="Task_call",
            comment="<Task:named_array(1,1) />",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 502): AddressRecord(
            memory_type="DS",
            address=502,
            nickname="Task_done",
            comment="<Task:named_array(1,1) />",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="Duplicate block definition name|used as both"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_rejects_block_and_named_array_collision(tmp_path):
    """Same base name as :block and :named_array → error."""
    path = tmp_path / "block_na_collision.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="Alarm1",
            comment="<Alarm:block />",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 601): AddressRecord(
            memory_type="DS",
            address=601,
            nickname="Alarm_id",
            comment="<Alarm:named_array(1,1) />",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="used as both block and named_array"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_named_array_instance2_new_field_raises(tmp_path):
    """Instance 2 introduces a field not in instance 1 → error."""
    path = tmp_path / "na_inst2_new_field.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="Alarm1_id",
            comment="<Alarm:named_array(2,2)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 502): AddressRecord(
            memory_type="DS",
            address=502,
            nickname="",
            comment="",
            initial_value="",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 503): AddressRecord(
            memory_type="DS",
            address=503,
            nickname="Alarm2_id",
            comment="",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 504): AddressRecord(
            memory_type="DS",
            address=504,
            nickname="Alarm2_extra",
            comment="</Alarm:named_array(2,2)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="instance 2 introduces field.*not present in instance 1"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_named_array_instance1_no_named_fields_raises(tmp_path):
    """Instance 1 has no named fields but instance 2 does → error."""
    path = tmp_path / "na_inst1_empty.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="",
            comment="<Alarm:named_array(2,2)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 502): AddressRecord(
            memory_type="DS",
            address=502,
            nickname="",
            comment="",
            initial_value="",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 503): AddressRecord(
            memory_type="DS",
            address=503,
            nickname="Alarm2_id",
            comment="",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 504): AddressRecord(
            memory_type="DS",
            address=504,
            nickname="",
            comment="</Alarm:named_array(2,2)>",
            initial_value="",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="instance 1 has no named fields"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_plain_block_auto_starts_at_zero_for_zero_address(tmp_path):
    path = tmp_path / "plain_block_start_zero.csv"
    records = {
        get_addr_key("XD", 0): AddressRecord(
            memory_type="XD",
            address=0,
            nickname="Word0",
            comment="<WordBank:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.HEX,
        ),
        get_addr_key("XD", 2): AddressRecord(
            memory_type="XD",
            address=2,
            nickname="Word2",
            comment="</WordBank:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.HEX,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    block = restored.blocks()[0].logical
    assert block.name == "WordBank"
    assert block.start == 0
    assert block.end == 2
    assert restored.resolve(block, 0) == "XD0"
    assert restored.resolve(block, 2) == "XD1"


def test_from_nickname_file_plain_block_explicit_start_override(tmp_path):
    path = tmp_path / "plain_block_explicit_start.csv"
    records = {
        get_addr_key("XD", 0): AddressRecord(
            memory_type="XD",
            address=0,
            nickname="Word5",
            comment="<WordBank:block(5)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.HEX,
        ),
        get_addr_key("XD", 2): AddressRecord(
            memory_type="XD",
            address=2,
            nickname="Word7",
            comment="</WordBank:block(5)>",
            initial_value="0",
            retentive=False,
            data_type=DataType.HEX,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    block = restored.blocks()[0].logical
    assert block.name == "WordBank"
    assert block.start == 5
    assert block.end == 7
    assert restored.resolve(block, 5) == "XD0"
    assert restored.resolve(block, 7) == "XD1"


def test_from_nickname_file_plain_block_invalid_explicit_start_tag_raises(tmp_path):
    path = tmp_path / "plain_block_bad_start_tag.csv"
    records = {
        get_addr_key("XD", 0): AddressRecord(
            memory_type="XD",
            address=0,
            nickname="Word0",
            comment="<WordBank:block(start=-1) />",
            initial_value="0",
            retentive=False,
            data_type=DataType.HEX,
        )
    }
    pyclickplc.write_csv(path, records)

    with pytest.raises(ValueError, match="Invalid block start tag"):
        TagMap.from_nickname_file(path)


def test_from_nickname_file_invalid_mode_raises_immediately(tmp_path):
    missing_path = tmp_path / "does_not_exist.csv"
    with pytest.raises(ValueError, match="Invalid mode"):
        TagMap.from_nickname_file(missing_path, mode=cast(Any, "nope"))


def test_to_nickname_file_exports_named_array_markers_from_structured_metadata(tmp_path):
    source = tmp_path / "source_named_array.csv"
    records = {
        get_addr_key("DS", 901): AddressRecord(
            memory_type="DS",
            address=901,
            nickname="AlarmPacked1_id",
            comment="<AlarmPacked:named_array(2,3)>",
            initial_value="1",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 902): AddressRecord(
            memory_type="DS",
            address=902,
            nickname="AlarmPacked1_val",
            comment="",
            initial_value="10",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 904): AddressRecord(
            memory_type="DS",
            address=904,
            nickname="AlarmPacked2_id",
            comment="",
            initial_value="2",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 905): AddressRecord(
            memory_type="DS",
            address=905,
            nickname="AlarmPacked2_val",
            comment="",
            initial_value="20",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 906): AddressRecord(
            memory_type="DS",
            address=906,
            nickname="",
            comment="</AlarmPacked:named_array(2,3)>",
            initial_value="",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(source, records)

    restored = TagMap.from_nickname_file(source)
    exported = tmp_path / "exported_named_array.csv"
    restored.to_nickname_file(exported)
    exported_rows = pyclickplc.read_csv(exported)

    assert exported_rows[get_addr_key("DS", 901)].comment == "<AlarmPacked:named_array(2,3)>"
    # End marker is synthesized because DS906 is a gap for this named-array layout.
    assert exported_rows[get_addr_key("DS", 906)].comment == "</AlarmPacked:named_array(2,3)>"
    assert exported_rows[get_addr_key("DS", 906)].nickname == ""


# ---------------------------------------------------------------------------
# owner_of() tests
# ---------------------------------------------------------------------------


def test_owner_of_unmapped_address():
    mapping = TagMap(include_system=False)
    assert mapping._owner_of("DS999") is None


def test_owner_of_named_array(tmp_path):
    path = tmp_path / "na.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="Channel1_id",
            comment="<Channel:named_array(2,3)>",
            initial_value="1",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 502): AddressRecord(
            memory_type="DS",
            address=502,
            nickname="Channel1_val",
            comment="",
            initial_value="10",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 503): AddressRecord(
            memory_type="DS",
            address=503,
            nickname="",
            comment="",
            initial_value="",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 504): AddressRecord(
            memory_type="DS",
            address=504,
            nickname="Channel2_id",
            comment="",
            initial_value="2",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 505): AddressRecord(
            memory_type="DS",
            address=505,
            nickname="Channel2_val",
            comment="",
            initial_value="20",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 506): AddressRecord(
            memory_type="DS",
            address=506,
            nickname="",
            comment="</Channel:named_array(2,3)>",
            initial_value="",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    owner = restored._owner_of("DS501")
    assert owner is not None
    assert owner.structure_name == "Channel"
    assert owner.instance == 1
    assert owner.field == "id"
    assert owner.structure_type == "named_array"

    owner2 = restored._owner_of("DS505")
    assert owner2 is not None
    assert owner2.instance == 2
    assert owner2.field == "val"


def test_owner_of_udt(tmp_path):
    path = tmp_path / "udt.csv"
    records = {
        get_addr_key("DS", 1001): AddressRecord(
            memory_type="DS",
            address=1001,
            nickname="Motor1_speed",
            comment="<Motor.speed:udt>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 1002): AddressRecord(
            memory_type="DS",
            address=1002,
            nickname="Motor2_speed",
            comment="</Motor.speed:udt>",
            initial_value="0",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="Motor1_running",
            comment="<Motor.running:udt>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 102): AddressRecord(
            memory_type="C",
            address=102,
            nickname="Motor2_running",
            comment="</Motor.running:udt>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    owner = restored._owner_of("DS1001")
    assert owner is not None
    assert owner.structure_name == "Motor"
    assert owner.instance == 1
    assert owner.field == "speed"
    assert owner.structure_type == "udt"

    owner2 = restored._owner_of("C102")
    assert owner2 is not None
    assert owner2.structure_name == "Motor"
    assert owner2.instance == 2
    assert owner2.field == "running"
    assert owner2.structure_type == "udt"


def test_owner_of_singleton(tmp_path):
    """Singleton structure (count=1) → instance is None."""
    path = tmp_path / "singleton.csv"
    records = {
        get_addr_key("DS", 301): AddressRecord(
            memory_type="DS",
            address=301,
            nickname="Config1_timeout",
            comment="<Config.timeout:udt />",
            initial_value="100",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("C", 201): AddressRecord(
            memory_type="C",
            address=201,
            nickname="Config1_enabled",
            comment="<Config.enabled:udt />",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    owner = restored._owner_of("DS301")
    assert owner is not None
    assert owner.structure_name == "Config"
    assert owner.instance is None
    assert owner.field == "timeout"
    assert owner.structure_type == "udt"


def test_owner_of_plain_block(tmp_path):
    path = tmp_path / "plain.csv"
    records = {
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="Alarm1",
            comment="<Alarm:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 102): AddressRecord(
            memory_type="C",
            address=102,
            nickname="Alarm2",
            comment="</Alarm:block>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    owner = restored._owner_of("C101")
    assert owner is not None
    assert owner.structure_name == "Alarm"
    assert owner.instance == 1
    assert owner.field is None
    assert owner.structure_type == "block"


def test_bare_plain_block_marker_is_group_only(tmp_path):
    path = tmp_path / "bare_plain_group.csv"
    records = {
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="Alarm1",
            comment="<Alarm>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 102): AddressRecord(
            memory_type="C",
            address=102,
            nickname="Alarm2",
            comment="</Alarm>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    assert restored.blocks() == ()
    assert restored._owner_of("C101") is None
    assert restored.resolve("Alarm1") == "C101"
    assert restored.resolve("Alarm2") == "C102"


def test_bare_dotted_marker_is_group_only(tmp_path):
    path = tmp_path / "bare_dotted_group.csv"
    records = {
        get_addr_key("DS", 301): AddressRecord(
            memory_type="DS",
            address=301,
            nickname="Config1_timeout",
            comment="<Config.timeout />",
            initial_value="100",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("C", 201): AddressRecord(
            memory_type="C",
            address=201,
            nickname="Config1_enabled",
            comment="<Config.enabled />",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    assert restored.structures == ()
    assert restored._owner_of("DS301") is None
    assert restored.resolve("Config1_timeout") == "DS301"
    assert restored.resolve("Config1_enabled") == "C201"


def test_group_block_import_stays_standalone_tags(tmp_path):
    path = tmp_path / "group.csv"
    records = {
        get_addr_key("C", 101): AddressRecord(
            memory_type="C",
            address=101,
            nickname="AlarmA",
            comment="<Alarm:group>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("C", 102): AddressRecord(
            memory_type="C",
            address=102,
            nickname="AlarmB",
            comment="</Alarm:group>",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    assert restored._block_entry_by_name("Alarm") is None
    assert restored._owner_of("C101") is None
    assert restored.resolve("AlarmA") == "C101"
    assert restored.resolve("AlarmB") == "C102"


def test_owner_of_structure_wins_over_block(tmp_path):
    """When a named_array overlays a block, named_array wins."""
    path = tmp_path / "overlap.csv"
    records = {
        get_addr_key("DS", 501): AddressRecord(
            memory_type="DS",
            address=501,
            nickname="Packed1_id",
            comment="<Packed:named_array(1,2)>",
            initial_value="1",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("DS", 502): AddressRecord(
            memory_type="DS",
            address=502,
            nickname="Packed1_val",
            comment="</Packed:named_array(1,2)>",
            initial_value="10",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    owner = restored._owner_of("DS501")
    assert owner is not None
    assert owner.structure_type == "named_array"
    assert owner.structure_name == "Packed"


def test_from_nickname_file_preserves_custom_sc_sd_nicknames_for_non_reserved_addresses(tmp_path):
    path = tmp_path / "custom_system_banks.csv"
    records = {
        get_addr_key("SC", 20): AddressRecord(
            memory_type="SC",
            address=20,
            nickname="ModeReady",
            comment="",
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        ),
        get_addr_key("SD", 91): AddressRecord(
            memory_type="SD",
            address=91,
            nickname="RecipeShadow",
            comment="",
            initial_value="123",
            retentive=False,
            data_type=DataType.INT,
        ),
        get_addr_key("SD", 20): AddressRecord(
            memory_type="SD",
            address=20,
            nickname="DontOverrideRtcYear2",
            comment="",
            initial_value="2026",
            retentive=False,
            data_type=DataType.INT,
        ),
    }
    pyclickplc.write_csv(path, records)

    restored = TagMap.from_nickname_file(path)
    custom_slots = {
        slot.logical_name: slot for slot in restored.mapped_slots() if slot.source == "user"
    }
    system_slots = {
        slot.logical_name: slot for slot in restored.mapped_slots() if slot.source == "system"
    }

    assert restored.resolve("ModeReady") == "SC20"
    assert restored.resolve("RecipeShadow") == "SD91"
    assert custom_slots["ModeReady"].hardware_address == "SC20"
    assert custom_slots["RecipeShadow"].hardware_address == "SD91"

    with pytest.raises(KeyError):
        restored.resolve("DontOverrideRtcYear2")

    assert restored.resolve("rtc.year2") == "SD20"
    assert system_slots["rtc.year2"].hardware_address == "SD20"


# ── tags_from_plc_data ──────────────────────────────────────────────


def test_tags_from_plc_data_standalone_tags():
    valve = Bool("Valve")
    speed = Tag("Speed", TagType.INT)
    mapping = TagMap({valve: c[1], speed: ds[1]})

    data = {"C1": True, "DS1": 42, "DS999": 100}
    result = mapping.tags_from_plc_data(data)

    assert result == {"Valve": True, "Speed": 42}


def test_tags_from_plc_data_block_slots():
    alarms = Block("Alarm", TagType.BOOL, 1, 3)
    mapping = TagMap({alarms: c.select(101, 103)})

    data = {"C101": True, "C102": False, "C103": True}
    result = mapping.tags_from_plc_data(data)

    assert result == {"Alarm1": True, "Alarm2": False, "Alarm3": True}


def test_tags_from_plc_data_skips_unmapped():
    valve = Bool("Valve")
    mapping = TagMap({valve: c[1]})

    data = {"C1": True, "C999": True, "DS50": 7, "X001": False}
    result = mapping.tags_from_plc_data(data)

    assert result == {"Valve": True}


def test_tags_from_plc_data_empty_data():
    valve = Bool("Valve")
    mapping = TagMap({valve: c[1]})

    assert mapping.tags_from_plc_data({}) == {}


def test_tags_from_plc_data_skips_xd_yd():
    """XD/YD are mirrored word views; tags_from_plc_data should skip them."""
    valve = Bool("Valve")
    mapping = TagMap({valve: x[1]})

    data = {"X001": True, "XD0u": 1}
    result = mapping.tags_from_plc_data(data)

    assert result == {"Valve": True}


def test_tags_from_plc_data_includes_system_tags():
    """System tags (SC/SD) should be translated when present."""
    mapping = TagMap({}, include_system=True)

    data = {"SC11": True}
    result = mapping.tags_from_plc_data(data)

    assert "_PLC_Mode" in result or len(result) == 1


def test_tags_from_plc_data_blocks_seed_unmapped_bank_slots():
    """Bank slots used without a TagMap entry resolve through *blocks*."""
    blocks = ClickBlocks()
    blocks.x.slot(1, name="Start")
    valve = Bool("Valve")
    mapping = TagMap({valve: blocks.c[1]})

    data = {"C1": True, "X001": True, "DS5": 7, "T1": True, "DS99999": 1, "bogus": 1}

    assert mapping.tags_from_plc_data(data) == {"Valve": True}
    # Mapped slots keep their logical name; timer banks and bad addresses are skipped.
    assert mapping.tags_from_plc_data(data, blocks=blocks) == {
        "Valve": True,
        "Start": True,
        "DS5": 7,
    }


# ── load_snapshot ──────────────────────────────────────────────────


def test_load_snapshot_returns_system_state(tmp_path, monkeypatch):
    from pyrung.core.state import SystemState

    valve = Bool("Valve_LS")
    speed = Tag("Speed", TagType.INT)
    mapping = TagMap({valve: c[1], speed: ds[1]})

    csv = tmp_path / "data.csv"
    csv.write_text("")

    fake_data = {"C1": True, "DS1": 42, "DS999": 100}
    monkeypatch.setattr(
        "pyclickplc.read_plc_data",
        lambda path, **kw: fake_data,
    )

    state = mapping.load_snapshot(csv)

    assert isinstance(state, SystemState)
    assert state.tags["Valve_LS"] is True
    assert state.tags["Speed"] == 42
    assert "DS999" not in state.tags


def test_load_snapshot_keeps_a_zero_that_is_not_the_default(tmp_path):
    blocks = ClickBlocks()
    blocks.ds.slot(3, name="Slot", default=9)
    speed, level = Int("Speed", default=5), Int("Level")
    mapping = TagMap({speed: blocks.ds[1], level: blocks.ds[2]})
    dump = tmp_path / "data.csv"
    pyclickplc.write_plc_data(dump, {"DS1": 0, "DS2": 0, "DS3": 0})

    state = mapping.load_snapshot(dump, blocks=blocks)

    assert state.tags["Speed"] == 0
    assert state.tags["Slot"] == 0
    assert "Level" not in state.tags


@pytest.mark.parametrize("skip_default", [True, False])
def test_load_snapshot_reads_an_empty_txt_as_a_cold_start_does(tmp_path, skip_default):
    empty, marked, alarm = Char("Empty"), Char("Marked", default="A"), Bool("Alarm")
    with Program(strict=False) as logic:
        with rung(Or(empty != "", marked != "")):
            out(alarm)
    dump = tmp_path / "data.csv"
    pyclickplc.write_plc_data(dump, {"TXT1": "", "TXT2": ""})

    mapping = TagMap({empty: txt[1], marked: txt[2]})
    state = mapping.load_snapshot(dump, skip_default=skip_default)

    assert dict(state.tags) == ({} if skip_default else {"Empty": "\0"}) | {"Marked": "\0"}
    plc = PLC(logic, initial_state=state)
    plc.step()
    assert plc.state.tags["Alarm"] is False


# ── patch_snapshot ───────────────────────────────────────────────


def test_patch_snapshot_patches_a_whole_dump_into_a_running_plc(tmp_path):
    blocks = ClickBlocks()
    go, lamp, speed, unused = Bool("Go"), Bool("Lamp"), Int("Speed"), Int("Unused")
    with Program(strict=False) as logic:
        with rung(go):
            out(lamp)
        with rung(blocks.ds[3] > 5, speed > 5):
            out(Bool("Fast"))
    mapping = TagMap(
        {go: blocks.x[1], lamp: blocks.y[1], speed: blocks.ds[1], unused: blocks.ds[2]}
    )
    dump = tmp_path / "data.csv"
    clock_and_date = {"SC1": True, "SC7": True, "SD20": 1999, "SD24": 3, "SD25": 4, "SD26": 5}
    values = {"X001": True, "DS1": 0, "DS2": 8, "DS3": 7, "DS4": 6}
    pyclickplc.write_plc_data(dump, {**values, **clock_and_date})
    plc = PLC(logic, dt=0.01)
    plc.patch({speed: 50})
    plc.step()

    mapping.patch_snapshot(plc, dump, blocks=blocks)
    assert not any(name.startswith(("sys.", "rtc.")) for name in plc.pending_patches)
    plc.step()

    tags = plc.state.tags
    assert tags["Lamp"] is True
    assert (tags["Speed"], tags["Unused"], tags["DS3"], tags["DS4"]) == (0, 8, 7, 6)


def test_patch_snapshot_leaves_an_unclear_txt_as_it_is(tmp_path):
    from pyrung.click import SkippedAddressesWarning

    first, unclear = Tag("First", TagType.CHAR), Tag("Unclear", TagType.CHAR)
    mapping = TagMap({first: txt[1], unclear: txt[13]})
    dump = tmp_path / "data.csv"
    dump.write_text(_UNCLEAR_TXT_DUMP, encoding="utf-8")
    plc = PLC([])
    plc.patch({unclear: "q"})
    plc.step()

    with pytest.warns(SkippedAddressesWarning, match="left them at their present values") as record:
        mapping.patch_snapshot(plc, dump)
    plc.step()

    assert record[0].filename == __file__
    assert plc.state.tags["First"] == "A"
    assert plc.state.tags["Unclear"] == "q"


def test_patch_snapshot_refuses_a_malformed_dump(tmp_path):
    dump = tmp_path / "data.csv"
    dump.write_text("<DS=START>\nAddress,1,2,\nDS1,1,2,3,4,\n</DS=END>\n", encoding="utf-8")
    plc = PLC([])
    with pytest.raises(ValueError, match="Cannot load snapshot: "):
        TagMap({}).patch_snapshot(plc, dump)
    assert not plc.pending_patches


def test_load_snapshot_names_the_row_of_a_malformed_dump(tmp_path):
    mapping = TagMap({Tag("Level", TagType.INT): ds[1]})
    dump = tmp_path / "data.csv"
    dump.write_text("<DS=START>\nAddress,1,2,\nDS1,5,6,7,8,\n<DS=END>\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Cannot load snapshot: DS1 row has 4 cells, not 2"):
        mapping.load_snapshot(dump)


def test_load_snapshot_reads_a_dump_as_click_writes_it(tmp_path):
    import math as _math

    import pyclickplc

    note = Tag("Note", TagType.CHAR)
    level = Tag("Level", TagType.REAL)
    mapping = TagMap({note: txt[1], level: df[1]})
    dump = tmp_path / "data.csv"
    pyclickplc.write_plc_data(dump, {"TXT1": " ", "DF1": 1.5})
    # CLICK writes a text space as $20, and shows a float it can't display as Err-Format.
    text = dump.read_text(encoding="utf-8")
    assert "$20" in text
    dump.write_text(text.replace("1.50000000", "Err-Format", 1), encoding="utf-8")

    state = mapping.load_snapshot(dump)

    assert state.tags["Note"] == " "
    assert _math.isnan(state.tags["Level"])


# CLICK writes a TXT comma without quotes. These rows hold a comma and an empty address,
# so pyclickplc cannot tell what TXT13..TXT20 hold.
_UNCLEAR_TXT_DUMP = (
    "<DS=START>\n"
    "Address,1,2,3,4,5,6,7,8,9,10,\n"
    "DS1,42,0,0,0,0,0,0,0,0,0,\n"
    "</DS=END>\n"
    "<TXT=START>\n"
    "Address,1,2,3,4,5,6,7,8,9,10,\n"
    "TXT1,A,B,C,,,,,,,,\n"
    "TXT11,H,i,,,,,,,,,,\n"
    "</TXT=END>\n"
)


def test_load_snapshot_loads_the_rest_of_a_dump_with_unclear_txt(tmp_path):
    from pyrung.click import SkippedAddressesWarning

    mapping = TagMap(
        {
            Tag("Level", TagType.INT): ds[1],
            Tag("First", TagType.CHAR): txt[1],
            Tag("Empty", TagType.CHAR, default="y"): txt[4],
            Tag("Second", TagType.CHAR): txt[12],
            Tag("Unclear", TagType.CHAR, default="z"): txt[13],
        }
    )
    dump = tmp_path / "data.csv"
    dump.write_text(_UNCLEAR_TXT_DUMP, encoding="utf-8")

    # skip_default=False keeps an empty TXT as NUL, so a skipped address differs from an empty one.
    with pytest.warns(SkippedAddressesWarning) as record:
        state = mapping.load_snapshot(dump, skip_default=False)

    assert state.tags["Level"] == 42
    assert state.tags["First"] == "A"
    assert state.tags["Empty"] == "\0"
    assert state.tags["Second"] == "i"
    assert "Unclear" not in state.tags
    [warning] = record
    assert warning.filename == __file__
    assert isinstance(warning.message, SkippedAddressesWarning)
    assert warning.message.addresses == tuple(f"TXT{n}" for n in range(13, 21))
    assert str(warning.message) == (
        "pyrung skipped TXT13..TXT20 in data.csv and left them at their power-on values. "
        "CLICK writes a TXT comma without quotes, so their values in the file are unclear. "
        "The rest of the file loaded. Check these addresses in CLICK."
    )


@pytest.mark.parametrize(
    ("addresses", "text"),
    [
        (("TXT5",), "TXT5"),
        (("TXT5", "TXT6"), "TXT5..TXT6"),
        (("TXT3", "TXT5", "TXT6", "TXT7", "TXT20"), "TXT3, TXT5..TXT7, TXT20"),
    ],
)
def test_address_runs_joins_consecutive_addresses(addresses, text):
    from pyrung.click.tag_map._errors import address_runs

    assert address_runs(addresses) == text


def test_skipped_addresses_warning_pickles_and_copies():
    import copy
    import pickle

    from pyrung.click import SkippedAddressesWarning

    warning = SkippedAddressesWarning("message", ("TXT13", "TXT14"))

    for clone in (pickle.loads(pickle.dumps(warning)), copy.copy(warning), copy.deepcopy(warning)):
        assert type(clone) is SkippedAddressesWarning
        assert str(clone) == "message"
        assert clone.addresses == ("TXT13", "TXT14")


# ===================================================================
# Input-mapped tags stamped external
# ===================================================================


def test_stamp_external_standalone_tags():
    from pyrung.core import Int

    button = Bool("Button")
    motor = Bool("Motor")
    speed = Int("Speed")

    TagMap({button: x[1], motor: y[1], speed: ds[1]})

    assert button.external
    assert not motor.external
    assert not speed.external


def test_stamp_external_block_range():
    sensors = Block("Sensor", TagType.BOOL, 1, 4)
    outputs = Block("Out", TagType.BOOL, 1, 4)

    TagMap(
        {sensors: x.select(1, 4), outputs: y.select(1, 4)},
        include_system=False,
    )

    assert all(sensors[i].external for i in range(1, 5))
    assert all(not outputs[i].external for i in range(1, 5))


def test_stamp_external_noop_when_already_external():
    button = Bool("Button", external=True)
    TagMap({button: x[1]}, include_system=False)
    assert button.external


def test_no_stamp_for_non_input():
    motor = Bool("Motor")
    TagMap({motor: c[1]}, include_system=False)
    assert not motor.external


# ===================================================================
# The parts of a nickname comment that pyrung does not read
# ===================================================================


@pytest.mark.parametrize(
    ("comment", "meta", "rest"),
    [
        ("[lock] Motor", TagMeta(unread=("lock",)), "Motor"),
        ("[readonly, lock] Motor", TagMeta(readonly=True, unread=("lock",)), "Motor"),
        (
            "[lock, readonly, min=0] Motor",
            TagMeta(readonly=True, min=0, unread=("lock",)),
            "Motor",
        ),
        ("[public, spare, lock] Motor", TagMeta(public=True, unread=("spare", "lock")), "Motor"),
    ],
)
def test_tag_meta_parser_keeps_the_tokens_it_does_not_read(comment, meta, rest):
    assert parse_tag_meta(comment) == (meta, rest)


@pytest.mark.parametrize(
    "group", ["[readonly, lock]", "[lock]", "[public, lock, spare]", "[readonly, min=0, lock]"]
)
def test_format_tag_meta_writes_the_unread_tokens_in_the_same_group(group):
    meta, rest = parse_tag_meta(group)
    assert rest == ""
    assert format_tag_meta(meta) == group


def test_format_tag_meta_refuses_an_unread_token_that_would_split_the_group():
    with pytest.raises(ValueError, match="token"):
        format_tag_meta(TagMeta(unread=("a, b",)))


def _write_rows(path, *rows: tuple[str, int, str, str]) -> None:
    """Write a nicknames CSV of (memory type, address, nickname, comment) rows."""
    data_types = {"C": DataType.BIT, "Y": DataType.BIT, "DS": DataType.INT}
    pyclickplc.write_csv(
        path,
        {
            get_addr_key(memory_type, address): AddressRecord(
                memory_type=memory_type,
                address=address,
                nickname=nickname,
                comment=comment,
                initial_value="",
                retentive=memory_type == "DS",
                data_type=data_types[memory_type],
            )
            for memory_type, address, nickname, comment in rows
        },
    )


def _round_trip_comments(tmp_path, *rows: tuple[str, int, str, str]) -> tuple[TagMap, dict]:
    """Import *rows*, export them, and return the tag map and the exported comments."""
    source = tmp_path / "in.csv"
    _write_rows(source, *rows)
    mapping = TagMap.from_nickname_file(source)
    out = tmp_path / "out.csv"
    mapping.to_nickname_file(out)
    exported = pyclickplc.read_csv(out)
    return mapping, {
        (memory_type, address): exported[get_addr_key(memory_type, address)].comment
        for memory_type, address, _, _ in rows
    }


def test_lock_flag_is_kept_and_written_back(tmp_path):
    """An older pyrung wrote ``lock`` on output rows. pyrung keeps it but does not read it."""
    mapping, comments = _round_trip_comments(
        tmp_path,
        ("Y", 1, "Motor", "[lock] Main motor"),
        ("DS", 1, "Speed", "[readonly, lock] Line speed"),
    )
    by_name = {entry.logical.name: entry.logical for entry in mapping.tags()}
    assert by_name["Motor"].comment == "Main motor"
    assert by_name["Motor"].comment_extra == "[lock]"
    assert by_name["Speed"].comment == "Line speed"
    assert by_name["Speed"].comment_extra == "[lock]"
    assert by_name["Speed"].readonly is True
    assert comments == {
        ("Y", 1): "[lock] Main motor",
        ("DS", 1): "[readonly, lock] Line speed",
    }


def test_block_marker_colour_lives_on_the_block(tmp_path):
    mapping, comments = _round_trip_comments(
        tmp_path,
        ("C", 1, "Run1", '<Run:block bg="Red"> First'),
        ("C", 2, "Run2", ""),
        ("C", 3, "Run3", "</Run:block>"),
    )
    block = mapping.blocks()[0].logical
    assert block.comment_extra == 'bg="Red"'
    assert block.slot(1).comment == "First"
    assert block.slot(1).comment_extra == ""
    assert block.slot(3).comment == ""
    assert block.slot(3).comment_extra == ""
    assert comments == {
        ("C", 1): '<Run:block bg="Red"> First',
        ("C", 2): "",
        ("C", 3): "</Run:block>",
    }


def test_first_slot_comment_that_starts_with_bg_is_text(tmp_path):
    mapping, comments = _round_trip_comments(
        tmp_path,
        ("C", 1, "Run1", '<Run:block> bg="Blue" note'),
        ("C", 2, "Run2", "</Run:block>"),
    )
    block = mapping.blocks()[0].logical
    assert block.comment_extra == ""
    assert block.slot(1).comment == 'bg="Blue" note'
    assert comments[("C", 1)] == '<Run:block> bg="Blue" note'


def test_foreign_marker_is_kept_as_written(tmp_path):
    mapping, comments = _round_trip_comments(
        tmp_path,
        ("DS", 1, "Temp", '<Cmd.Params bg="Green"> [readonly] Oven temp'),
        ("DS", 2, "Speed", "</Cmd.Params>"),
        ("DS", 3, "Empty", ""),
    )
    by_name = {entry.logical.name: entry.logical for entry in mapping.tags()}
    assert by_name["Temp"].comment == "Oven temp"
    assert by_name["Temp"].comment_extra == '<Cmd.Params bg="Green">'
    assert by_name["Temp"].readonly is True
    assert by_name["Speed"].comment == ""
    assert by_name["Speed"].comment_extra == "</Cmd.Params>"
    assert by_name["Empty"].comment == ""
    assert by_name["Empty"].comment_extra == ""
    assert comments == {
        ("DS", 1): '<Cmd.Params bg="Green"> [readonly] Oven temp',
        ("DS", 2): "</Cmd.Params>",
        ("DS", 3): "",
    }


def test_comment_in_another_order_gets_one_stable_order(tmp_path):
    rows = (("DS", 1, "Mode", '[public, spare] Unit mode <Cmd.Ints bg="Green">'),)
    with pytest.warns(UserWarning, match="spare"):
        first, comments = _round_trip_comments(tmp_path, *rows)
    assert comments[("DS", 1)] == '<Cmd.Ints bg="Green"> [public, spare] Unit mode'

    again = tmp_path / "again"
    again.mkdir()
    rows = (("DS", 1, "Mode", comments[("DS", 1)]),)
    with pytest.warns(UserWarning, match="spare"):
        second, comments_again = _round_trip_comments(again, *rows)
    assert comments_again == comments
    tag_first = first.tags()[0].logical
    tag_second = second.tags()[0].logical
    assert (tag_first.comment, tag_first.comment_extra) == (
        tag_second.comment,
        tag_second.comment_extra,
    )
    assert tag_first.comment == "Unit mode"
    assert tag_first.comment_extra == '<Cmd.Ints bg="Green"> [spare]'


def test_unknown_flag_warns_at_import(tmp_path, recwarn):
    path = tmp_path / "typo.csv"
    _write_rows(
        path, ("C", 1, "Pump", "[public, readonyl] Pump run"), ("C", 2, "Fan", "[lock] Fan")
    )
    mapping = TagMap.from_nickname_file(path)

    messages = [str(warning.message) for warning in recwarn.list]
    assert len(messages) == 1
    assert "the flag 'readonyl'" in messages[0]
    assert "C1" in messages[0]
    assert "lock" not in messages[0]
    assert "lock" in QUIET_FLAGS
    pump = mapping.tags()[0].logical
    assert pump.readonly is False
    assert pump.public is True
    assert pump.comment == "Pump run"
    assert pump.comment_extra == "[readonyl]"


def test_two_unknown_flags_warn_once(tmp_path, recwarn):
    path = tmp_path / "typos.csv"
    _write_rows(
        path, ("C", 1, "Pump", "[public, readonyl] Pump"), ("C", 2, "Fan", "[public, spare] Fan")
    )
    TagMap.from_nickname_file(path)

    messages = [str(warning.message) for warning in recwarn.list]
    assert len(messages) == 1
    assert "the flags 'readonyl' (Pump at C1), 'spare' (Fan at C2)" in messages[0]


def test_row_with_no_nickname_keeps_its_whole_comment(tmp_path):
    path = tmp_path / "unnamed.csv"
    comment = '<Cmd.Params bg="Green"> [lock] spare register'
    _write_rows(path, ("DS", 5, "", comment))
    mapping = TagMap.from_nickname_file(path)
    assert mapping._source_unmapped_comments == {("DS", 5): comment}


def test_comment_extra_on_a_structure_is_written_in_its_marker(tmp_path):
    rows = (
        ("DS", 1, "Zone1_temp", '<Zone:named_array(2,1) bg="Teal"> Zone'),
        ("DS", 2, "Zone2_temp", "</Zone:named_array(2,1)>"),
    )
    mapping, comments = _round_trip_comments(tmp_path, *rows)
    zone = mapping.structure_by_name("Zone")
    assert zone is not None
    assert cast(Any, zone.runtime)._blocks["temp"].comment_extra == 'bg="Teal"'
    assert comments == {
        ("DS", 1): '<Zone:named_array(2,1) bg="Teal"> Zone',
        ("DS", 2): "</Zone:named_array(2,1)>",
    }


def test_block_map_to_stamps_slot_identity_onto_bank():
    """A block-mapped register is one tag: the bank slot IS the logical slot.

    Without this an indirect ``dh[expr]`` reader saw a blank 0 instead of the
    configured value — a config table mapped as a block was a blank ROM.
    """
    cfg = Block("Cfg", TagType.WORD, 1, 3)
    cfg.slot(1, name="Cfg_Prod", default=0x0000)
    cfg.slot(2, name="Cfg_Maint", default=0x1BE4)
    cfg.slot(3, name="Cfg_Manual", default=0x1FFF)

    TagMap({cfg: dh.select(201, 203)}, include_system=False)

    assert dh[201] is cfg[1]
    assert dh[202] is cfg[2]
    assert dh[203] is cfg[3]
    assert dh[202].name == "Cfg_Maint"
    assert dh[202].default == 0x1BE4
    assert dh[203].default == 0x1FFF


def test_named_array_map_to_stamps_slot_identity_onto_bank():
    from pyrung.core import Int, NamedArray

    class AlarmType(NamedArray, base_type=Int):
        id = 0

    Alarm = AlarmType(count=2)

    TagMap({Alarm._blocks["id"]: ds.select(1001, 1002)}, include_system=False)

    assert ds[1001] is Alarm[1].id
    assert ds[1002] is Alarm[2].id


def test_from_nickname_file_names_an_address_link_by_its_nickname(tmp_path):
    path = tmp_path / "address_link.csv"

    def bit(memory_type: str, address: int, nickname: str, comment: str = "") -> AddressRecord:
        return AddressRecord(
            memory_type=memory_type,
            address=address,
            nickname=nickname,
            comment=comment,
            initial_value="0",
            retentive=False,
            data_type=DataType.BIT,
        )

    records = {
        get_addr_key("Y", 1): bit("Y", 1, "Motor_Run"),
        get_addr_key("X", 2): bit("X", 2, "Motor_Aux", "[on_delay=2s, link=Y001]"),
        get_addr_key("X", 3): bit("X", 3, "Valve_Open", "[on_delay=1s, link=y5]"),
        get_addr_key("X", 4): bit("X", 4, "Pump_Aux", "[on_delay=1s, link=Motor_Run]"),
        get_addr_key("X", 5): bit("X", 5, "Motor_Off", "[on_delay=1s, link=~Y001]"),
    }
    pyclickplc.write_csv(path, records)

    links = {
        entry.logical.name: entry.logical.link for entry in TagMap.from_nickname_file(path).tags()
    }

    assert links["Motor_Aux"] == "Motor_Run"
    assert links["Valve_Open"] == "Y005"  # no nickname: the name codegen gives the slot
    assert links["Pump_Aux"] == "Motor_Run"
    assert links["Motor_Off"] == "~Motor_Run"


def test_tag_named_after_its_address_exports_without_a_nickname(tmp_path):
    """A tag with nothing to say beyond its address, such as T7 or TD7, gets no nickname. A tag
    that is named after its address but carries metadata keeps the name, so the row reads back
    as that tag."""
    from pyrung import Int, Timer

    timer = Timer("T7", nicknames={"Done": "T7", "Acc": "TD7"})
    speed = Int("DS1", min=0, max=100, comment="speed", readonly=True, default=5)
    start = Bool("X001", external=True, comment="start pb")
    mapping = TagMap(
        [
            timer.Done.map_to(t[7]),
            timer.Acc.map_to(td[7]),
            speed.map_to(ds[1]),
            start.map_to(x[1]),
        ],
        include_system=False,
    )
    path = tmp_path / "nicknames.csv"
    mapping.to_nickname_file(path)

    rows = pyclickplc.read_csv(path)
    assert get_addr_key("T", 7) not in rows
    assert get_addr_key("TD", 7) not in rows

    back = {e.logical.name: e.logical for e in TagMap.from_nickname_file(path).tags()}
    assert (back["DS1"].readonly, back["DS1"].min, back["DS1"].max) == (True, 0, 100)
    assert back["DS1"].comment == "speed"
    assert back["X001"].external is True


def test_to_nickname_file_marks_the_fields_of_a_one_instance_udt(tmp_path):
    from pyrung.core import UDT

    class PumpType(UDT):
        speed: Int
        on: Bool

    pump = PumpType("Pump")
    mapping = TagMap([pump.speed.map_to(ds[11]), pump.on.map_to(c[11])], include_system=False)
    path = tmp_path / "nicknames.csv"
    mapping.to_nickname_file(path)

    rows = pyclickplc.read_csv(path)
    assert rows[get_addr_key("DS", 11)].comment == "<Pump.speed:udt />"
    assert rows[get_addr_key("C", 11)].comment == "<Pump.on:udt />"
    back = TagMap.from_nickname_file(path)
    assert [(s.name, s.kind, s.count) for s in back.structures] == [("Pump", "udt", 1)]


def test_to_nickname_file_round_trips_a_udt_mapped_one_instance_at_a_time(tmp_path):
    from pyrung.core import UDT

    class PumpType(UDT):
        speed: Int

    pump = PumpType("Pump", count=2)
    mapping = TagMap({pump.speed[1]: ds[11], pump.speed[2]: ds[12]}, include_system=False)
    path = tmp_path / "nicknames.csv"
    mapping.to_nickname_file(path)

    rows = pyclickplc.read_csv(path)
    assert [rows[get_addr_key("DS", n)].comment for n in (11, 12)] == ["", ""]
    back = TagMap.from_nickname_file(path)
    assert sorted(e.logical.name for e in back.tags()) == ["Pump1_speed", "Pump2_speed"]


def test_to_nickname_file_writes_a_named_sc_or_sd_slot():
    blocks = ClickBlocks()
    blocks.sc.slot(100, name="Port_2_Ready", comment="port two")
    blocks.sd.slot(40, name="Port1_Bytes")
    records = nickname_records(TagMap([], include_system=False), blocks=blocks)

    assert [(r.display_address, r.nickname, r.comment) for r in records.values()] == [
        ("SC100", "Port_2_Ready", "port two"),
        ("SD40", "Port1_Bytes", ""),
    ]


def test_to_nickname_file_writes_an_unnamed_sc_or_sd_slot_that_holds_a_setting():
    blocks = ClickBlocks()
    blocks.sc.slot(1, comment="always")
    blocks.sd.slot(29, comment="Year to set", default=2024)
    blocks.sc.slot(26, comment="check wiring")
    blocks.sd.slot(150, comment="remote")
    blocks.sd.slot(300, default=7)
    records = nickname_records(TagMap([], include_system=False), blocks=blocks)

    # SC1 and SD29 are system tags. CLICK names SC26 too, so each of these rows gets
    # CLICK's own nickname. pyclickplc's catalog has no name for SD150 or SD300.
    assert [
        (row.display_address, row.nickname, row.initial_value, row.comment)
        for row in records.values()
    ] == [
        ("SC1", "_Always_ON", "0", "always"),
        ("SC26", "_Watchdog Timer Error", "0", "check wiring"),
        ("SD29", "_RTC_New_Year(4 digits)", "2024", "Year to set"),
        ("SD150", "", "0", "remote"),
        ("SD300", "", "7", ""),
    ]


def test_a_nickname_file_round_trips_the_settings_of_a_system_address(tmp_path):
    source = tmp_path / "in.csv"
    source.write_text(
        "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n"
        'SC1,BIT,"_Always_ON",0,No,""\n'
        'SC2,BIT,"_1st_SCAN",0,No,"first [public]"\n'
        'SC7,BIT,"_1sec_Clock",0,No,"Heartbeat"\n'
        'SD13,INT,"_Fixed_Scan_Time_Setup",1,No,""\n'
        'SD29,INT,"_RTC_New_Year(4 digits)",0,No,"year [readonly]"\n',
        encoding="utf-8",
    )
    exported = tmp_path / "out.csv"
    TagMap.from_nickname_file(source).to_nickname_file(exported, blocks=ClickBlocks())

    # SC1 holds only CLICK's own name, so the export leaves it out.
    assert [
        (row.display_address, row.nickname, row.initial_value, row.comment)
        for row in pyclickplc.read_csv(exported).values()
    ] == [
        ("SC2", "_1st_SCAN", "0", "[public] first"),
        ("SC7", "_1sec_Clock", "0", "Heartbeat"),
        ("SD13", "_Fixed_Scan_Time_Setup", "1", ""),
        ("SD29", "_RTC_New_Year(4 digits)", "0", "year [readonly]"),
    ]


@pytest.mark.parametrize(
    ("comment", "public"),
    [
        ("[public, lock] Heartbeat", True),
        ('<Cmd.Params bg="Green"> Heartbeat', False),
        ('<Cmd.Params bg="Green"> [public] Heartbeat', True),
    ],
    ids=["lock_flag", "foreign_marker", "foreign_marker_and_flag"],
)
def test_a_system_address_keeps_the_comment_parts_pyrung_does_not_read(tmp_path, comment, public):
    source = tmp_path / "in.csv"
    source.write_text(
        "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n"
        f'SC7,BIT,"_1sec_Clock",0,No,"{comment.replace(chr(34), chr(34) * 2)}"\n',
        encoding="utf-8",
    )
    mapping = TagMap.from_nickname_file(source)
    settings = mapping._source_system_rows[("SC", 7)]
    assert settings.comment == "Heartbeat"
    assert (settings.meta is not None and settings.meta.public) is public

    exported = tmp_path / "out.csv"
    mapping.to_nickname_file(exported, blocks=ClickBlocks())
    rows = pyclickplc.read_csv(exported)
    assert rows[get_addr_key("SC", 7)].comment == comment


def test_load_snapshot_reports_a_malformed_row_as_a_snapshot_error(tmp_path, monkeypatch):
    mapping = TagMap({Bool("Valve_LS"): c[1]})
    csv = tmp_path / "data.csv"
    csv.write_text("")

    def reject(path, **kw):
        raise ValueError("row 7: expected 4 cells, found 5")

    monkeypatch.setattr("pyclickplc.read_plc_data", reject)

    with pytest.raises(ValueError, match="Cannot load snapshot: row 7: expected 4 cells, found 5"):
        mapping.load_snapshot(csv)
