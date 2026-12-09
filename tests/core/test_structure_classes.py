"""Tests for the structure classes: UDT, NamedArray, Timer and Counter.

A structure class made from the same declaration and arguments makes the same tags as
the @udt or @named_array class, or the clone() call, that it replaces. The name of a call
comes from its first argument or from a plain assignment.
"""

from __future__ import annotations

from enum import IntEnum
from types import SimpleNamespace
from typing import Any, cast

import pytest

from pyrung import (
    UDT,
    Bool,
    Counter,
    Dint,
    Field,
    Int,
    NamedArray,
    Program,
    PyrungNameError,
    Real,
    Timer,
    auto,
    blockcopy,
    call,
    fill,
    named_array,
    out,
    rung,
    subroutine,
    udt,
)
from pyrung.core.memory_block import Block
from pyrung.core.physical import Physical
from pyrung.core.structure import (
    UNSET,
    InstanceView,
    _DoneAccRuntime,
    _FieldSpec,
    _NamedArrayRuntime,
    _StructRuntime,
)
from pyrung.core.tag import TagType
from pyrung.core.validation.structure_names import DuplicateStructureNameError

LIMIT_SWITCH = Physical("LimitSwitch", on_delay="20ms", off_delay="10ms")


class Mode(IntEnum):
    IDLE = 0
    RUN = 1


class PumpType(UDT):
    Running: Bool
    Id: Int = auto(start=10, step=2)
    Mode: Int = Field(default=1, choices=Mode)
    Flow: Real = Field(retentive=False, min=0, max=100, uom="gpm")
    Total: Dint = Field(readonly=False, external=True)
    Label: str = "a"
    Cmd: Bool = Field(public=True, final=False)
    Fb: Bool = Field(physical=LIMIT_SWITCH, link="Cmd", readonly=False)


def _old_pump(**kwargs: Any) -> _StructRuntime:
    @udt(**kwargs)
    class Pump:
        Running: Bool
        Id: Int = auto(start=10, step=2)
        Mode: Int = Field(default=1, choices=Mode)
        Flow: Real = Field(retentive=False, min=0, max=100, uom="gpm")
        Total: Dint = Field(readonly=False, external=True)
        Label: str = "a"
        Cmd: Bool = Field(public=True, final=False)
        Fb: Bool = Field(physical=LIMIT_SWITCH, link="Cmd", readonly=False)

    return cast(Any, Pump)


class SlotType(NamedArray, base_type=Int, stride=3):
    Cmd = 0
    Id = auto()
    Speed = Field(default=7, public=True)


def _old_slot(**kwargs: Any) -> _NamedArrayRuntime:
    @named_array(Int, **{"stride": 3, **kwargs})
    class Slot:
        Cmd = 0
        Id = auto()
        Speed = Field(default=7, public=True)

    return cast(Any, Slot)


_TAG_FIELDS = (
    "name",
    "type",
    "default",
    "retentive",
    "comment",
    "choices",
    "readonly",
    "external",
    "final",
    "public",
    "physical",
    "link",
    "min",
    "max",
    "uom",
)


def _tags_of(struct: Any) -> list[tuple[object, ...]]:
    return [
        tuple(getattr(struct._blocks[field_name][index], key) for key in _TAG_FIELDS)
        for field_name in struct.field_names
        for index in range(1, struct.count + 1)
    ]


def _assert_same_structure(new: Any, old: Any) -> None:
    assert new.name == old.name
    assert new.count == old.count
    assert new.field_names == old.field_names
    assert new._structure_kind == old._structure_kind
    assert new._original_field_specs == old._original_field_specs
    for flag in ("always_number", "readonly", "external", "final", "public"):
        assert getattr(new, flag) == getattr(old, flag), flag
    for field_name in new.field_names:
        assert new._blocks[field_name].name == old._blocks[field_name].name
    assert _tags_of(new) == _tags_of(old)


_CALL_ARGUMENTS = [
    {},
    {"count": 3},
    {"count": 1, "always_number": True},
    {"count": 2, "always_number": True},
    {"readonly": True},
    {"external": True},
    {"final": True},
    {"public": True},
    {"count": 2, "readonly": True, "public": True},
    {"count": 2, "external": True, "public": True},
]


@pytest.mark.parametrize("kwargs", _CALL_ARGUMENTS)
def test_udt_subclass_makes_the_same_tags_as_the_decorator(kwargs: dict[str, Any]) -> None:
    Pump = PumpType(**kwargs)

    _assert_same_structure(Pump, _old_pump(**kwargs))


@pytest.mark.parametrize("kwargs", [*_CALL_ARGUMENTS, {"count": 2, "stride": 5}])
def test_named_array_subclass_makes_the_same_tags_as_the_decorator(
    kwargs: dict[str, Any],
) -> None:
    Slot = SlotType(**kwargs)
    old = _old_slot(**kwargs)

    _assert_same_structure(Slot, old)
    assert Slot.type == old.type == TagType.INT
    assert Slot.stride == old.stride
    assert Slot._instance_block.name == old._instance_block.name
    assert repr(Slot.instance_select(1, Slot.count)) == repr(old.instance_select(1, old.count))


def test_field_flag_in_field_beats_the_flag_of_the_call() -> None:
    Pump = PumpType(count=2, external=False, public=False, final=True)

    assert Pump.Total[1].external is True
    assert Pump.Cmd[2].public is True
    assert Pump.Cmd[2].final is False
    assert Pump.Running[1].final is True


def test_each_call_makes_new_tags() -> None:
    Pump = PumpType()
    Other = PumpType()

    assert Pump.Running.name == "Pump_Running"
    assert Other.Running.name == "Other_Running"
    assert Pump.Running is not Other.Running


def test_structure_classes_make_instances_of_themselves() -> None:
    Pump = PumpType(count=2)
    Slot = SlotType()
    Fill = Timer()

    assert isinstance(Pump, PumpType)
    assert isinstance(Pump, UDT)
    assert isinstance(Pump, _StructRuntime)
    assert isinstance(Slot, _NamedArrayRuntime)
    assert isinstance(Fill, _DoneAccRuntime)
    assert repr(Pump).startswith("PumpType('Pump', count=2,")
    assert repr(Fill) == "Timer('Fill', count=1, fields=('Done', 'Acc', 'EN', 'TT'))"
    assert Pump.Running[1]._pyrung_structure_runtime is Pump
    assert isinstance(Pump.Running, Block)
    assert isinstance(Pump[2], InstanceView)
    assert Pump[2].Flow.name == "Pump2_Flow"


def test_class_body_defaults_are_removed_from_the_class() -> None:
    assert "Id" not in vars(PumpType)
    assert "Cmd" not in vars(SlotType)
    Slot = SlotType(count=2)
    assert isinstance(Slot.Cmd, Block)


# ---------------------------------------------------------------------------
# Timer and Counter
# ---------------------------------------------------------------------------


def test_timer_call_makes_the_same_tags_as_clone() -> None:
    Fill = Timer()

    _assert_same_structure(Fill, Timer.clone("Fill"))


def test_timer_pool_makes_the_same_tags_as_clone() -> None:
    T = Timer("T", count=500)

    _assert_same_structure(T, Timer.clone("T", count=500))


def test_counter_call_makes_the_same_tags_as_clone() -> None:
    Batch = Counter()

    _assert_same_structure(Batch, Counter.clone("Batch"))


def test_timer_fields_match_the_built_in_timer() -> None:
    assert Timer("Fill")._original_field_specs == (
        _FieldSpec("Done", TagType.BOOL, UNSET, retentive=False),
        _FieldSpec("Acc", TagType.INT, UNSET, retentive=False),
        _FieldSpec("EN", TagType.BOOL, UNSET, retentive=False, final=True),
        _FieldSpec("TT", TagType.BOOL, UNSET, retentive=False, final=True),
    )
    assert Counter("Batch")._original_field_specs == (
        _FieldSpec("Done", TagType.BOOL, UNSET, retentive=True),
        _FieldSpec("Acc", TagType.DINT, UNSET, retentive=True),
        _FieldSpec("CU", TagType.BOOL, UNSET, retentive=False, final=True),
        _FieldSpec("CD", TagType.BOOL, UNSET, retentive=False, final=True),
    )


def test_timer_call_takes_nicknames_retentive_and_comments() -> None:
    options: dict[str, Any] = {
        "nicknames": {"Done": "FillDone", "Acc": "FillTime"},
        "retentive": {"Acc": True},
        "comments": {"Done": "fill finished"},
    }
    Fill = Timer(**options)

    _assert_same_structure(Fill, Timer.clone("Fill", **options))
    assert Fill.Done.name == "FillDone"
    assert Fill.Acc.retentive is True
    assert Fill.Done.comment == "fill finished"


def test_timer_call_refuses_a_nickname_for_a_pool() -> None:
    with pytest.raises(ValueError, match="count=1"):
        Timer("T", count=2, nicknames={"Done": "X"})


def test_timer_call_applies_its_flags_to_each_field() -> None:
    Batch = Counter(public=True)

    assert Batch.public is True
    assert all(Batch._blocks[name][1].public for name in Batch.field_names)
    assert Batch.CU.final is True


@pytest.mark.parametrize(
    ("cls", "names"), [(Timer, "EN and TT are final"), (Counter, "CU and CD are final")]
)
def test_readonly_timer_or_counter_raises_at_the_call(cls: Any, names: str) -> None:
    with pytest.raises(ValueError, match=f"{cls.__name__}'s {names}.*Drop readonly="):
        cls("Fill", readonly=True)


def test_old_timer_and_counter_forms_still_work() -> None:
    assert isinstance(Timer[1], InstanceView)
    assert Timer[1].Done.name == "Timer_Done"
    assert Timer.Done is Timer[1].Done
    assert Counter.Acc.name == "Counter_Acc"
    assert Timer.name == "Timer"
    assert Timer.field_names == ("Done", "Acc", "EN", "TT")
    assert Timer.clone("X").Done.name == "X_Done"


# ---------------------------------------------------------------------------
# The name
# ---------------------------------------------------------------------------


def test_name_comes_from_a_plain_assignment() -> None:
    Pump = PumpType()
    Slot = SlotType()
    Fill = Timer()
    Batch = Counter()

    assert (Pump.name, Slot.name, Fill.name, Batch.name) == ("Pump", "Slot", "Fill", "Batch")


def test_name_comes_from_an_annotated_assignment() -> None:
    Pump: PumpType = PumpType(count=2)

    assert Pump.name == "Pump"


def test_name_comes_from_an_attribute_assignment() -> None:
    plant = SimpleNamespace()
    plant.Feed = PumpType()

    assert plant.Feed.name == "Feed"


def test_name_passed_first_wins_over_the_assignment() -> None:
    Pump = PumpType("Feed")
    T = Timer("Tmr", count=2)
    Slot = SlotType(name="Bay")

    assert (Pump.name, T.name, Slot.name) == ("Feed", "Tmr", "Bay")


def _make_pump() -> PumpType:
    return PumpType()


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda: PumpType(), id="lambda"),
        pytest.param(_make_pump, id="return"),
        pytest.param(lambda: [Timer() for _ in range(2)], id="comprehension"),
        pytest.param(lambda: str(Counter()), id="argument"),
    ],
)
def test_call_without_a_plain_assignment_asks_for_the_name(make: Any) -> None:
    with pytest.raises(PyrungNameError, match="Pass the name as the first argument"):
        make()


def test_tuple_assignment_asks_for_the_name() -> None:
    with pytest.raises(PyrungNameError, match=r'SlotType\("Name"\)'):
        A, B = SlotType(), SlotType()  # noqa: F841


def test_name_must_be_a_string() -> None:
    with pytest.raises(TypeError, match="must be a string"):
        PumpType(cast(Any, 5))


# ---------------------------------------------------------------------------
# Indexing the class
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cls", [PumpType, SlotType])
def test_indexing_the_class_says_to_make_the_tags_first(cls: Any) -> None:
    with pytest.raises(TypeError, match=rf'T = {cls.__name__}\("T"\)'):
        cls[1]


@pytest.mark.parametrize("cls", [UDT, NamedArray])
def test_indexing_a_base_class_says_to_subclass_it(cls: Any) -> None:
    with pytest.raises(TypeError, match=f"Subclass {cls.__name__}, then call the subclass"):
        cls[1]


# ---------------------------------------------------------------------------
# Declaring a structure class
# ---------------------------------------------------------------------------


def test_base_classes_declare_no_fields() -> None:
    with pytest.raises(TypeError, match="UDT declares no fields"):
        UDT("Pump")
    with pytest.raises(TypeError, match="NamedArray declares no fields"):
        NamedArray("Slot")


def test_a_structure_class_cannot_be_subclassed() -> None:
    with pytest.raises(TypeError, match="Subclass UDT"):

        class BigPumpType(PumpType):
            Extra: Bool

    with pytest.raises(TypeError, match="Subclass NamedArray"):

        class WideSlotType(SlotType):  # ty: ignore[missing-argument]
            Extra = 0

    with pytest.raises(TypeError, match="You cannot subclass Timer. .* Subclass UDT"):

        class SlowTimer(Timer):
            Extra: Bool


def test_named_array_needs_a_base_type() -> None:
    with pytest.raises(TypeError, match="needs a base type"):

        class SlotType(NamedArray):  # ty: ignore[missing-argument]
            Cmd = 0


def test_named_array_stride_must_hold_its_fields() -> None:
    with pytest.raises(ValueError, match="stride must be >= declared field count"):

        class SlotType(NamedArray, base_type=Int, stride=1):
            Cmd = 0
            Id = 0


def test_a_bad_declaration_raises_at_the_class() -> None:
    with pytest.raises(ValueError, match="auto\\(\\) works only on INT"):

        class AlarmType(UDT):
            On: Bool = auto()

    with pytest.raises(ValueError, match="links to unknown field"):

        class ValveType(UDT):
            Fb: Bool = Field(physical=LIMIT_SWITCH, link="Nope")

    with pytest.raises(ValueError, match="reserved"):

        class StationType(UDT):
            count: Int


def test_udt_class_refuses_the_named_array_keywords() -> None:
    with pytest.raises(TypeError, match="Only NamedArray takes base_type=, stride="):

        class PumpType(UDT, base_type=Int, stride=2):
            Running: Bool


# ---------------------------------------------------------------------------
# Two structures with one name
# ---------------------------------------------------------------------------


def test_making_two_structures_with_one_name_is_allowed() -> None:
    first = PumpType("Pump")
    second = PumpType("Pump")

    assert first.Running.name == second.Running.name


def test_program_rejects_two_structures_with_one_name() -> None:
    first = PumpType("Pump")
    second = PumpType("Pump")
    Light = Bool("Light")
    Horn = Bool("Horn")

    with pytest.raises(DuplicateStructureNameError, match="two different structures named 'Pump'"):
        with Program():
            with rung(first.Running):
                out(Light)
            with rung(second.Running):
                out(Horn)


def test_program_rejects_two_structures_with_one_name_in_different_fields() -> None:
    first = Timer("Fill")
    second = Timer("Fill")
    Light = Bool("Light")
    Lamp = Bool("Lamp")

    with pytest.raises(DuplicateStructureNameError, match="'Fill'"):
        with Program():
            with rung(first.Done):
                out(Light)
            with rung(second.TT):
                out(Lamp)


def test_program_rejects_a_range_of_a_structure_with_the_same_name() -> None:
    first = SlotType("Slot", count=2)
    second = SlotType("Slot", count=2)
    Clear = Bool("Clear")

    with pytest.raises(DuplicateStructureNameError, match="'Slot'"):
        with Program():
            with rung(Clear):
                fill(0, first.Cmd.select(1, 2))
                blockcopy(first.Id.select(1, 2), second.Speed.select(1, 2))


def test_program_rejects_two_structures_with_one_name_across_a_subroutine() -> None:
    first = PumpType("Pump")
    second = PumpType("Pump")
    Light = Bool("Light")

    with pytest.raises(DuplicateStructureNameError, match="'Pump'"):
        with Program():
            with rung(first.Running):
                call("Sub")
            with subroutine("Sub"):
                with rung(second.Cmd):
                    out(Light)


def test_program_accepts_one_structure_used_many_times() -> None:
    Pump = PumpType(count=2)
    Fill = Timer()
    Light = Bool("Light")
    Lamp = Bool("Lamp")

    with Program():
        with rung(Pump.Running[1], Fill.Done):
            out(Light)
        with rung(Pump[2].Running, Timer[1].Done):
            out(Pump[2].Cmd)
        with rung(Fill.TT):
            out(Lamp)


def test_program_ignores_structures_mapped_onto_a_block_that_it_only_ranges_over() -> None:
    ds = Block("DS", TagType.INT, 1, 20)
    first = SlotType("Slot")
    second = SlotType("Slot")
    first.map_to(ds.select(1, 3))
    second.map_to(ds.select(4, 6))
    assert ds._mapped_tags
    Clear = Bool("Clear")

    with Program():
        with rung(Clear):
            fill(0, ds.select(10, 12))


def test_program_rejects_the_old_timer_beside_a_new_timer_of_the_same_name() -> None:
    T = Timer("Timer")
    Light = Bool("Light")
    Lamp = Bool("Lamp")

    with pytest.raises(DuplicateStructureNameError, match="'Timer'"):
        with Program():
            with rung(Timer[1].Done):
                out(Light)
            with rung(T.Done):
                out(Lamp)
