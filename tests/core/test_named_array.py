"""Tests for @named_array.

Note: ``cast(Any, ...)`` is used throughout because ty does not yet infer
the return type of class decorators.  @named_array replaces the class with a
``_NamedArrayRuntime`` instance, but ty still sees the original class.
Tracking issue: https://github.com/astral-sh/ty/issues/143
"""

from __future__ import annotations

from enum import IntEnum
from typing import Any, ClassVar, cast

import pytest

from pyrung.core import Block, BlockRange, Field, Int, NamedArray, Tag, TagType, auto
from pyrung.core.tag import LiveTag, MappingEntry


def test_named_array_stride_creates_unmapped_gaps():
    class AlarmType(NamedArray, base_type=Int, stride=4):
        id = auto()
        val = 0

    Alarm = AlarmType(count=2)

    alarms = cast(Any, Alarm)
    assert alarms.stride == 4
    assert alarms.field_names == ("id", "val")
    assert alarms[1].id.name == "Alarm1_id"
    assert alarms[2].val.name == "Alarm2_val"


def test_named_array_range_length_validation():
    class AlarmType(NamedArray, base_type=Int, stride=3):
        id = Field()
        val = Field()

    Alarm = AlarmType(count=2)

    alarms = cast(Any, Alarm)
    hardware = Block("HW", TagType.INT, 1, 20)

    with pytest.raises(ValueError, match="expects"):
        alarms.map_to(hardware.select(1, 5))


def test_named_array_interleaved_addresses_are_correct():
    class AlarmType(NamedArray, base_type=Int, stride=3):
        id = auto()
        val = 0

    Alarm = AlarmType(count=2)

    alarms = cast(Any, Alarm)
    hardware = Block("HW", TagType.INT, 1, 20)
    entries = alarms.map_to(hardware.select(1, 6))

    assert len(entries) == 4
    assert [entry.source.name for entry in entries] == [
        "Alarm1_id",
        "Alarm1_val",
        "Alarm2_id",
        "Alarm2_val",
    ]
    assert all(isinstance(entry.source, Tag) for entry in entries)
    assert all(isinstance(entry.target, Tag) for entry in entries)
    assert [entry.target._pyrung_block_addr for entry in entries] == [1, 2, 4, 5]
    # map_to registers the member as canonical occupant of the hardware slot
    assert [hardware[addr].name for addr in [1, 2, 4, 5]] == [
        "Alarm1_id",
        "Alarm1_val",
        "Alarm2_id",
        "Alarm2_val",
    ]


def test_named_array_width_one_emits_block_mapping():
    class SingleType(NamedArray, base_type=Int, stride=1):
        value = auto()

    Single = SingleType(count=3)

    singles = cast(Any, Single)
    hardware = Block("HW", TagType.INT, 1, 20)
    entries = singles.map_to(hardware.select(10, 12))

    assert len(entries) == 1
    mapping = entries[0]
    assert isinstance(mapping, MappingEntry)
    assert isinstance(mapping.source, Block)
    assert isinstance(mapping.target, BlockRange)
    assert mapping.source is singles.value
    assert mapping.target.start == 10
    assert mapping.target.end == 12


def test_named_array_width_greater_than_one_emits_tag_mappings():
    class AlarmType(NamedArray, base_type=Int, stride=2):
        id = Field()
        val = Field()

    Alarm = AlarmType(count=2)

    alarms = cast(Any, Alarm)
    hardware = Block("HW", TagType.INT, 1, 20)
    entries = alarms.map_to(hardware.select(1, 4))

    assert len(entries) == 4
    assert all(isinstance(entry.source, Tag) for entry in entries)
    assert all(isinstance(entry.target, Tag) for entry in entries)


def test_named_array_retentive_inherits_from_base_type():
    """Fields inherit retentive from the named_array base type."""
    from pyrung.core import Bool

    class IntFieldsType(NamedArray, base_type=Int, stride=2):
        speed = 0
        preset = 0

    IntFields = IntFieldsType(count=1)

    class BoolFieldsType(NamedArray, base_type=Bool, stride=2):
        running = None
        alarm = None

    BoolFields = BoolFieldsType(count=1)

    int_fields = cast(Any, IntFields)
    bool_fields = cast(Any, BoolFields)

    assert int_fields.speed.retentive is True  # Int → retentive
    assert int_fields.preset.retentive is True
    assert bool_fields.running.retentive is False  # Bool → non-retentive
    assert bool_fields.alarm.retentive is False


def test_named_array_retentive_explicit_field_overrides_base_type():
    """Field(retentive=...) overrides the base type default."""

    class SetpointsType(NamedArray, base_type=Int, stride=2):
        speed = Field(retentive=False)  # override Int's default True
        pressure = 0  # inherits Int default True

    Setpoints = SetpointsType(count=1)

    sp = cast(Any, Setpoints)
    assert sp.speed.retentive is False
    assert sp.pressure.retentive is True


def test_named_array_field_choices_and_readonly_thread_through_blocks_and_fields():
    class Mode(IntEnum):
        IDLE = 0
        RUN = 1

    class DeviceStatesType(NamedArray, base_type=Int, stride=1):
        mode = Field(choices=Mode, readonly=True)

    DeviceStates = DeviceStatesType(count=2)

    states = cast(Any, DeviceStates)
    assert states.fields["mode"].choices == {0: "IDLE", 1: "RUN"}
    assert states.fields["mode"].readonly is True
    assert states.mode.slot(1).choices == {0: "IDLE", 1: "RUN"}
    assert states.mode.slot(1).readonly is True
    assert states[2].mode.choices == {0: "IDLE", 1: "RUN"}
    assert states[2].mode.readonly is True


def test_named_array_decorator_readonly_defaults_and_field_override():
    class DeviceStatesType(NamedArray, base_type=Int, stride=2):
        mode = 0
        editable = Field(readonly=False)

    DeviceStates = DeviceStatesType(count=2, readonly=True)

    states = cast(Any, DeviceStates)
    assert states.fields["mode"].readonly is True
    assert states.mode.slot(1).readonly is True
    assert states[2].mode.readonly is True
    assert states.fields["editable"].readonly is False
    assert states.editable.slot(1).readonly is False
    assert states[2].editable.readonly is False


def test_named_array_auto_default_restricted_by_base_type():
    with pytest.raises(ValueError, match="works only on INT, DINT and WORD"):

        class _AlarmType(NamedArray, base_type="BOOL"):
            id = auto()

        _Alarm = _AlarmType(count=2)


def test_named_array_allows_underscored_field_names():
    class AlarmType(NamedArray, base_type=Int, stride=2):
        _x = 0
        val = 0

    Alarm = AlarmType(count=1)

    alarms = cast(Any, Alarm)
    assert alarms.field_names == ("_x", "val")
    assert alarms[1]._x.name == "Alarm__x"
    assert alarms[1].val.name == "Alarm_val"


def test_named_array_clone_produces_independent_copy_with_new_name():
    class TaskType(NamedArray, base_type=Int, stride=3):
        call = auto()
        init = 0
        reset = 0

    Task = TaskType(count=2)

    Pump = cast(Any, Task).clone("Pump")
    Valve = cast(Any, Task).clone("Valve")

    assert Pump.name == "Pump"
    assert Valve.name == "Valve"
    assert Pump.count == 2
    assert Pump.stride == 3
    assert Pump.type == TagType.INT
    assert Pump.field_names == ("call", "init", "reset")

    assert Pump[1].call.name == "Pump1_call"
    assert Valve[2].init.name == "Valve2_init"
    assert Pump[1].call.default == 1
    assert Pump[2].call.default == 2

    # Original is unaffected
    task = cast(Any, Task)
    assert task[1].call.name == "Task1_call"


def test_named_array_clone_allows_count_and_stride_override():
    class TaskType(NamedArray, base_type=Int, stride=3):
        call = auto()
        init = 0

    Task = TaskType(count=2)

    Pump = cast(Any, Task).clone("Pump", count=3, stride=2)

    assert Pump.count == 3
    assert Pump.stride == 2
    assert Pump[1].call.name == "Pump1_call"
    assert Pump[3].init.name == "Pump3_init"

    hardware = Block("HW", TagType.INT, 1, 20)
    entries = Pump.map_to(hardware.select(1, 6))
    assert len(entries) == 6

    original = cast(Any, Task)
    assert original.count == 2
    assert original.stride == 3


def test_named_array_skips_classvar_fields():
    class AlarmType(NamedArray, base_type=Int, stride=1):
        _meta: ClassVar[int] = 123
        val = 0

    Alarm = AlarmType(count=1)

    alarms = cast(Any, Alarm)
    assert alarms.field_names == ("val",)
    with pytest.raises(AttributeError):
        _ = alarms._meta


def test_named_array_count_one_returns_livetag_from_getattr():
    class AlarmType(NamedArray, base_type=Int):
        id = auto()

    Alarm = AlarmType()

    alarm = cast(Any, Alarm)
    assert isinstance(alarm.id, LiveTag)
    assert alarm.id.name == "Alarm_id"
    assert alarm.id.default == 1


def test_named_array_count_one_map_to_succeeds():
    class AlarmType(NamedArray, base_type=Int, stride=2):
        id = 0
        val = 0

    Alarm = AlarmType()

    alarm = cast(Any, Alarm)
    hardware = Block("HW", TagType.INT, 1, 20)
    entries = alarm.map_to(hardware.select(1, 2))

    assert len(entries) == 2
    assert [entry.source.name for entry in entries] == ["Alarm_id", "Alarm_val"]
    assert [entry.target._pyrung_block_addr for entry in entries] == [1, 2]
    # map_to registers the member as canonical occupant of the hardware slot
    assert [hardware[addr].name for addr in [1, 2]] == ["Alarm_id", "Alarm_val"]


def test_named_array_instance_returns_single_instance_range():
    class AlarmType(NamedArray, base_type=Int, stride=2):
        id = auto()
        val = 0

    Alarm = AlarmType(count=2)

    alarms = cast(Any, Alarm)
    selected = alarms.instance(1)

    assert isinstance(selected, BlockRange)
    assert list(selected.addresses) == [1, 2]
    assert [tag.name for tag in selected.tags()] == ["Alarm1_id", "Alarm1_val"]
    assert repr(selected) == "Alarm.instance(1)"


def test_named_array_instance_select_multiple_instances():
    class AlarmType(NamedArray, base_type=Int, stride=2):
        id = auto()
        val = 0

    Alarm = AlarmType(count=3)

    alarms = cast(Any, Alarm)
    selected = alarms.instance_select(2, 3)

    assert list(selected.addresses) == [3, 4, 5, 6]
    assert [tag.name for tag in selected.tags()] == [
        "Alarm2_id",
        "Alarm2_val",
        "Alarm3_id",
        "Alarm3_val",
    ]
    assert [tag.name for tag in selected.reverse().tags()] == [
        "Alarm3_val",
        "Alarm3_id",
        "Alarm2_val",
        "Alarm2_id",
    ]
    assert repr(selected) == "Alarm.instance_select(2, 3)"


def test_named_array_instance_works_with_sparse_layout():
    class AlarmType(NamedArray, base_type=Int, stride=3):
        id = auto()
        val = 0

    Alarm = AlarmType(count=2)

    alarms = cast(Any, Alarm)
    selected = alarms.instance(1)

    assert list(selected.addresses) == [1, 2, 3]
    assert [tag.name for tag in selected.tags()] == ["Alarm1_id", "Alarm1_val"]


def test_named_array_instance_select_works_with_sparse_layout():
    class AlarmType(NamedArray, base_type=Int, stride=3):
        id = auto()
        val = 0

    Alarm = AlarmType(count=2)

    alarms = cast(Any, Alarm)
    selected = alarms.instance_select(1, 2)

    assert list(selected.addresses) == [1, 2, 3, 4, 5, 6]
    assert [tag.name for tag in selected.tags()] == [
        "Alarm1_id",
        "Alarm1_val",
        "Alarm2_id",
        "Alarm2_val",
    ]


def test_named_array_always_number_forces_numbered_names_for_count_one():
    class TaskType(NamedArray, base_type=Int, stride=2):
        call = auto()
        done = 0

    Task = TaskType(always_number=True)

    task = cast(Any, Task)
    assert task.call.name == "Task1_call"
    assert task.done.name == "Task1_done"
    assert task[1].call.name == "Task1_call"


def test_named_array_always_number_has_no_effect_when_count_greater_than_one():
    class TaskType(NamedArray, base_type=Int, stride=2):
        call = auto()
        done = 0

    Task = TaskType(count=2, always_number=True)

    tasks = cast(Any, Task)
    assert tasks[1].call.name == "Task1_call"
    assert tasks[2].done.name == "Task2_done"


def test_named_array_always_number_default_is_false():
    class TaskType(NamedArray, base_type=Int):
        call = auto()

    Task = TaskType()

    task = cast(Any, Task)
    assert task.always_number is False
    assert task.call.name == "Task_call"


def test_named_array_always_number_clone_preserves_flag():
    class TaskType(NamedArray, base_type=Int):
        call = auto()

    Task = TaskType(always_number=True)

    Job = cast(Any, Task).clone("Job")
    assert Job.call.name == "Job1_call"
    assert Job.always_number is True
