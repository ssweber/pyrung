"""Tests for the structure classes: UDT, NamedArray, Timer and Counter.

Calling a structure class makes its tags. The name of a call comes from its first
argument or from a plain assignment.
"""

from __future__ import annotations

import gc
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
    out,
    rung,
    subroutine,
)
from pyrung.core import runner, structure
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


class SlotType(NamedArray, base_type=Int, stride=3):
    Cmd = 0
    Id = auto()
    Speed = Field(default=7, public=True)


def _names(block: Block, count: int) -> list[str]:
    return [block[index].name for index in range(1, count + 1)]


@pytest.mark.parametrize(
    ("kwargs", "names"),
    [
        ({}, ["Pump_Running"]),
        ({"always_number": True}, ["Pump1_Running"]),
        ({"count": 3}, ["Pump1_Running", "Pump2_Running", "Pump3_Running"]),
    ],
)
def test_udt_call_names_each_tag(kwargs: dict[str, Any], names: list[str]) -> None:
    Pump = PumpType(**kwargs)

    assert Pump.name == "Pump"
    assert Pump.count == len(names)
    assert _names(Pump._blocks["Running"], Pump.count) == names


def test_udt_call_reads_each_field_from_the_class_body() -> None:
    Pump = PumpType(count=2)

    assert Pump.field_names == ("Running", "Id", "Mode", "Flow", "Total", "Label", "Cmd", "Fb")
    assert Pump._structure_kind == "udt"
    assert (Pump.Running[1].type, Pump.Running[1].retentive) == (TagType.BOOL, False)
    assert [Pump.Id[1].default, Pump.Id[2].default] == [10, 12]
    assert Pump.Mode[2].default == 1
    assert Pump.Mode[2].choices is not None
    flow = Pump.Flow[1]
    assert (flow.type, flow.retentive, flow.min, flow.max, flow.uom) == (
        TagType.REAL,
        False,
        0,
        100,
        "gpm",
    )
    assert (Pump.Total[1].type, Pump.Total[1].retentive) == (TagType.DINT, True)
    assert (Pump.Label[1].type, Pump.Label[1].default) == (TagType.CHAR, "a")
    assert (Pump.Fb[1].physical, Pump.Fb[1].link) == (LIMIT_SWITCH, "Cmd")


# The fields of PumpType whose Field() sets each flag.
_FIELDS_THAT_SET = {
    "readonly": {"Total", "Fb"},
    "external": {"Total"},
    "final": {"Cmd"},
    "public": {"Cmd"},
}


@pytest.mark.parametrize("flag", sorted(_FIELDS_THAT_SET))
def test_udt_call_flag_reaches_each_field_that_leaves_it_unset(flag: str) -> None:
    Pump = PumpType(count=2, **{flag: True})

    assert getattr(Pump, flag) is True
    for field_name in Pump.field_names:
        if field_name in _FIELDS_THAT_SET[flag]:
            continue
        for index in (1, 2):
            assert getattr(Pump._blocks[field_name][index], flag) is True, field_name


def test_named_array_call_lays_out_its_instances() -> None:
    Slot = SlotType(count=2)

    assert (Slot.name, Slot.type, Slot.stride, Slot._structure_kind) == (
        "Slot",
        TagType.INT,
        3,
        "named_array",
    )
    assert _names(Slot._blocks["Cmd"], 2) == ["Slot1_Cmd", "Slot2_Cmd"]
    assert [Slot.Id[1].default, Slot.Id[2].default] == [1, 2]
    assert (Slot.Speed[2].default, Slot.Speed[2].public) == (7, True)
    assert [tag.name for tag in Slot.instance(2).tags()] == ["Slot2_Cmd", "Slot2_Id", "Slot2_Speed"]
    assert repr(Slot.instance_select(1, 2)) == "Slot.instance_select(1, 2)"
    assert Slot.hardware_span(1) == (1, 6)


def test_named_array_call_overrides_the_stride() -> None:
    Slot = SlotType(count=2, stride=5)

    assert Slot.stride == 5
    assert Slot.hardware_span(1) == (1, 10)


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


def test_timer_call_makes_one_timer() -> None:
    Fill = Timer()

    assert (Fill.name, Fill.count) == ("Fill", 1)
    assert [Fill.Done.name, Fill.Acc.name, Fill.EN.name, Fill.TT.name] == [
        "Fill_Done",
        "Fill_Acc",
        "Fill_EN",
        "Fill_TT",
    ]


def test_timer_pool_numbers_its_tags() -> None:
    T = Timer("T", count=500)

    assert T.count == 500
    assert T[500].Done.name == "T500_Done"
    assert _names(T._blocks["Acc"], 2) == ["T1_Acc", "T2_Acc"]


def test_counter_call_makes_one_counter() -> None:
    Batch = Counter()

    assert [Batch.Done.name, Batch.Acc.name] == ["Batch_Done", "Batch_Acc"]
    assert (Batch.Acc.type, Batch.Acc.retentive) == (TagType.DINT, True)


def test_timer_fields_match_the_built_in_timer() -> None:
    assert tuple(Timer("Fill")._field_specs.values()) == (
        _FieldSpec("Done", TagType.BOOL, UNSET, retentive=False),
        _FieldSpec("Acc", TagType.INT, UNSET, retentive=False),
        _FieldSpec("EN", TagType.BOOL, UNSET, retentive=False, final=True),
        _FieldSpec("TT", TagType.BOOL, UNSET, retentive=False, final=True),
    )
    assert tuple(Counter("Batch")._field_specs.values()) == (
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


@pytest.mark.parametrize("cls", [PumpType, SlotType, Timer, Counter])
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
        with rung(Pump[2].Running, Fill.Done):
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


def test_program_skips_the_walk_when_no_two_live_structures_share_a_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(structure, "_LIVE_BY_NAME", {})
    monkeypatch.setattr(structure, "_SHARED_NAMES", set())

    def _no_walk(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the duplicate-name check walked the program")

    monkeypatch.setattr(runner, "_iter_tags_and_edge_names", _no_walk)
    Pump = PumpType(count=2)
    Fill = Timer()

    with Program():
        with rung(Pump.Running[1], Fill.Done):
            out(Pump.Cmd[2])


def test_a_name_stops_being_shared_once_its_other_structure_is_freed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(structure, "_LIVE_BY_NAME", {})
    monkeypatch.setattr(structure, "_SHARED_NAMES", set())
    first = PumpType("Pump")
    second = PumpType("Pump")

    assert structure.names_shared_by_live_structures() == {"Pump"}
    del second
    gc.collect()
    assert structure.names_shared_by_live_structures() == frozenset()
    assert first.name == "Pump"


def test_comment_extra_goes_to_each_field_block() -> None:
    pump = PumpType("Pump", comment_extra='bg="Red"')
    assert {block.comment_extra for block in pump._blocks.values()} == {'bg="Red"'}

    slots = SlotType("Slots", count=2, comment_extra='bg="Teal"')
    assert {block.comment_extra for block in slots._blocks.values()} == {'bg="Teal"'}


def test_udt_comment_extra_mapping_names_fields() -> None:
    pump = PumpType("Pump", comment_extra={"Running": 'bg="Red"'})
    assert pump._blocks["Running"].comment_extra == 'bg="Red"'
    assert pump._blocks["Id"].comment_extra == ""

    with pytest.raises(ValueError, match="Missing"):
        PumpType("Pump", comment_extra={"Missing": 'bg="Red"'})
    with pytest.raises(TypeError, match="comment_extra"):
        PumpType("Pump", comment_extra=cast(Any, 3))
    with pytest.raises(TypeError, match="comment_extra"):
        SlotType("Slots", comment_extra=cast(Any, {"Cmd": 'bg="Red"'}))
