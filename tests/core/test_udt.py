"""Tests for @udt and shared structured utilities.

Note: ``cast(Any, ...)`` is used throughout because ty does not yet infer
the return type of class decorators.  @udt replaces the class with a
``_StructRuntime`` instance, but ty still sees the original class.
Tracking issue: https://github.com/astral-sh/ty/issues/143
"""

from __future__ import annotations

from enum import IntEnum
from typing import Any, ClassVar, cast

import pytest

from pyrung.core import UDT, Bool, Field, Int, Real, TagType, auto
from pyrung.core.tag import LiveTag


def test_udt_builds_blocks_with_correct_types():
    class AlarmType(UDT):
        id: Int
        on: Bool

    Alarm = AlarmType(count=3)

    alarms = cast(Any, Alarm)
    assert alarms.id.type == TagType.INT
    assert alarms.on.type == TagType.BOOL


def test_udt_uses_expected_tag_name_pattern():
    class AlarmType(UDT):
        id: Int
        On: Bool

    Alarm = AlarmType(count=3)

    alarms = cast(Any, Alarm)
    assert alarms[1].id.name == "Alarm1_id"
    assert alarms[3].On.name == "Alarm3_On"


def test_udt_literal_and_auto_defaults_resolve_per_instance():
    class AlarmType(UDT):
        id: Int = auto(start=10, step=5)
        val: int = 7
        Time: Int

    Alarm = AlarmType(count=3)

    alarms = cast(Any, Alarm)
    assert alarms[1].id.default == 10
    assert alarms[2].id.default == 15
    assert alarms[3].id.default == 20
    assert alarms[2].val.default == 7
    assert alarms[2].Time.default == 0


def test_udt_retentive_policy_inherited_by_generated_tags():
    class AlarmType(UDT):
        id: Int = Field(retentive=True)
        On: Bool = Field(retentive=False)

    Alarm = AlarmType(count=2)

    alarms = cast(Any, Alarm)
    assert alarms[1].id.retentive is True
    assert alarms[1].On.retentive is False


def test_udt_retentive_inherits_from_base_type():
    """Fields without explicit retentive inherit from their tag type."""

    class SensorType(UDT):
        active: Bool  # Bool → retentive=False
        reading: Int  # Int → retentive=True
        hi_limit: Real  # Real → retentive=True

    Sensor = SensorType(count=1)

    sensor = cast(Any, Sensor)
    assert sensor.active.retentive is False
    assert sensor.reading.retentive is True
    assert sensor.hi_limit.retentive is True


def test_udt_retentive_explicit_overrides_type_default():
    """Field(retentive=...) overrides the type default."""

    class SensorType(UDT):
        active: Bool = Field(retentive=True)
        reading: Int = Field(retentive=False)

    Sensor = SensorType(count=1)

    sensor = cast(Any, Sensor)
    assert sensor.active.retentive is True  # overridden from Bool default False
    assert sensor.reading.retentive is False  # overridden from Int default True


def test_udt_field_choices_and_readonly_thread_through_blocks_and_fields():
    class Mode(IntEnum):
        IDLE = 0
        RUN = 1

    class DeviceType(UDT):
        mode: Int = Field(choices=Mode, readonly=True)

    Device = DeviceType(count=2)

    device = cast(Any, Device)
    assert device.fields["mode"].choices == {0: "IDLE", 1: "RUN"}
    assert device.fields["mode"].readonly is True
    assert device.mode.slot(1).choices == {0: "IDLE", 1: "RUN"}
    assert device.mode.slot(1).readonly is True
    assert device[2].mode.choices == {0: "IDLE", 1: "RUN"}
    assert device[2].mode.readonly is True


def test_udt_decorator_readonly_defaults_and_field_override():
    class DeviceType(UDT):
        mode: Int
        editable: Int = Field(readonly=False)

    Device = DeviceType(count=2, readonly=True)

    device = cast(Any, Device)
    assert device.fields["mode"].readonly is True
    assert device.mode.slot(1).readonly is True
    assert device[2].mode.readonly is True
    assert device.fields["editable"].readonly is False
    assert device.editable.slot(1).readonly is False
    assert device[2].editable.readonly is False


def test_udt_rejects_invalid_declarations():
    with pytest.raises(ValueError, match="count"):

        class _BadCountType(UDT):
            id: Int

        _BadCount = _BadCountType(count=0)

    with pytest.raises(ValueError, match="At least one field"):

        class _NoFieldsType(UDT):
            pass

        _NoFields = _NoFieldsType(count=1)

    with pytest.raises(TypeError, match="is not a tag type"):

        class _BadAnnotationType(UDT):
            id: list[int]

        _BadAnnotation = _BadAnnotationType(count=1)


def test_udt_rejects_auto_default_for_non_numeric_type():
    with pytest.raises(ValueError, match="works only on INT, DINT and WORD"):

        class _BadAutoType(UDT):
            flag: Bool = auto()

        _BadAuto = _BadAutoType(count=1)


def test_instance_view_validates_index_and_missing_attributes():
    class AlarmType(UDT):
        id: Int

    Alarm = AlarmType(count=2)

    alarms = cast(Any, Alarm)
    with pytest.raises(IndexError, match="has no instance"):
        _ = alarms[0]

    with pytest.raises(IndexError, match="has no instance"):
        _ = alarms[3]

    with pytest.raises(AttributeError, match="no field"):
        _ = alarms[1].missing


def test_udt_allows_underscored_fields():
    class AlarmType(UDT):
        _x: Int = 0  # ty: ignore[invalid-assignment]
        val: Int = 1  # ty: ignore[invalid-assignment]

    Alarm = AlarmType(count=1)

    alarms = cast(Any, Alarm)
    assert alarms.field_names == ("_x", "val")
    assert alarms[1]._x.name == "Alarm__x"
    assert alarms[1].val.name == "Alarm_val"


def test_udt_clone_produces_independent_copy_with_new_name():
    class TaskType(UDT):
        call: Bool
        init: Bool
        reset: Int = auto()

    Task = TaskType(count=3)

    Pump = cast(Any, Task).clone("Pump")
    Valve = cast(Any, Task).clone("Valve")

    assert Pump.name == "Pump"
    assert Valve.name == "Valve"
    assert Pump.count == 3
    assert Pump.field_names == ("call", "init", "reset")

    assert Pump[1].call.name == "Pump1_call"
    assert Valve[2].init.name == "Valve2_init"
    assert Pump[1].reset.default == 1
    assert Pump[2].reset.default == 2

    # Original is unaffected
    task = cast(Any, Task)
    assert task[1].call.name == "Task1_call"


def test_udt_skips_classvar_fields():
    class AlarmType(UDT):
        _meta: ClassVar[int] = 123
        val: Int = 1  # ty: ignore[invalid-assignment]

    Alarm = AlarmType(count=1)

    alarms = cast(Any, Alarm)
    assert alarms.field_names == ("val",)
    with pytest.raises(AttributeError):
        _ = alarms._meta


def test_udt_count_one_returns_livetag_from_getattr():
    class AlarmType(UDT):
        id: Int

    Alarm = AlarmType()

    alarm = cast(Any, Alarm)
    assert isinstance(alarm.id, LiveTag)
    assert alarm.id.name == "Alarm_id"
    assert alarm.id.type == TagType.INT


def test_udt_count_one_naming_has_no_number():
    class AlarmType(UDT):
        id: Int
        On: Bool

    Alarm = AlarmType()

    alarm = cast(Any, Alarm)
    assert alarm.id.name == "Alarm_id"
    assert alarm.On.name == "Alarm_On"


def test_udt_count_one_getitem_supports_only_index_one():
    class AlarmType(UDT):
        id: Int

    Alarm = AlarmType()

    alarm = cast(Any, Alarm)
    assert alarm[1].id is alarm.id
    with pytest.raises(IndexError, match="has no instance"):
        _ = alarm[0]
    with pytest.raises(IndexError, match="has no instance"):
        _ = alarm[2]


def test_udt_count_one_clone_preserves_count():
    class DeviceType(UDT):
        total: Int

    Device = DeviceType()

    Pump = cast(Any, Device).clone("Pump")
    assert Pump.total.name == "Pump_total"
    assert Pump[1].total is Pump.total


def test_udt_clone_allows_count_override():
    class DeviceType(UDT):
        total: Int

    Device = DeviceType()

    Pump = cast(Any, Device).clone("Pump", count=3)
    assert Pump.count == 3
    assert Pump[1].total.name == "Pump1_total"
    assert Pump[3].total.name == "Pump3_total"

    original = cast(Any, Device)
    assert original.count == 1
    assert original.total.name == "Device_total"


def test_udt_count_one_fields_and_field_names():
    class AlarmType(UDT):
        id: Int = 1  # ty: ignore[invalid-assignment]
        On: Bool = Field(retentive=True)

    Alarm = AlarmType()

    alarm = cast(Any, Alarm)
    assert alarm.field_names == ("id", "On")
    assert set(alarm.fields.keys()) == {"id", "On"}
    assert alarm.fields["id"].type == TagType.INT
    assert alarm.fields["id"].default == 1
    assert alarm.fields["On"].retentive is True


def test_udt_always_number_forces_numbered_names_for_count_one():
    class AlarmType(UDT):
        id: Int
        On: Bool

    Alarm = AlarmType(always_number=True)

    alarm = cast(Any, Alarm)
    assert alarm.id.name == "Alarm1_id"
    assert alarm.On.name == "Alarm1_On"
    assert alarm[1].id.name == "Alarm1_id"


def test_udt_always_number_has_no_effect_when_count_greater_than_one():
    class AlarmType(UDT):
        id: Int

    Alarm = AlarmType(count=3, always_number=True)

    alarms = cast(Any, Alarm)
    assert alarms[1].id.name == "Alarm1_id"
    assert alarms[3].id.name == "Alarm3_id"


def test_udt_always_number_clone_preserves_flag():
    class DeviceType(UDT):
        total: Int

    Device = DeviceType(always_number=True)

    Pump = cast(Any, Device).clone("Pump")
    assert Pump.total.name == "Pump1_total"
    assert Pump.always_number is True


def test_udt_always_number_default_is_false():
    class AlarmType(UDT):
        id: Int

    Alarm = AlarmType()

    alarm = cast(Any, Alarm)
    assert alarm.always_number is False
    assert alarm.id.name == "Alarm_id"
