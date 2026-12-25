"""A patch or force leaves the tag with a value that its own type can serve.

A Modbus read packs a tag's value by the tag's type. ``struct`` raises on a float in an INT,
so a value of another type would be a register that nobody can read.
"""

from __future__ import annotations

import math as pymath
from typing import Any

import pytest
from pyclickplc.addresses import parse_address
from pyclickplc.banks import BANKS
from pyclickplc.modbus import pack_value

from pyrung.click import ClickBlocks, ClickDataProvider, TagMap
from pyrung.core import (
    PLC,
    Block,
    Bool,
    Char,
    Dint,
    Int,
    Program,
    Real,
    TagType,
    Word,
    blockcopy,
    copy,
    math,
    out,
    rung,
    search,
)
from pyrung.core.compiled_plc import CompiledPLC
from tests.core.test_fault_flags import _run
from tests.patching import patch_names

ds = ClickBlocks()[6]
Enable, Lamp = Bool("Enable"), Bool("Lamp")
Ii, D, W = Int("I"), Dint("D"), Word("W")
R, C = Real("R"), Char("C")
TAGS = {"I": Ii, "D": D, "W": W, "R": R, "C": C, "Enable": Enable}


def _program() -> Program:
    with Program(strict=False) as program:
        with rung(Enable):
            out(Lamp)
            copy(Ii, D)
        with rung(Lamp):
            copy(W, W)
            copy(R, R)
            copy(C, C)
    return program


def _engines() -> list[Any]:
    return [PLC(_program(), dt=0.01), CompiledPLC(_program(), dt=0.01)]


def _reading_program() -> Program:
    """Read each tag of ``TAGS`` and write none of them.

    A CompiledPLC refuses a scan in which a rung may write a forced tag.  So a CompiledPLC
    runs this program, and a PLC runs ``_program()``.
    """
    with Program(strict=False) as program:
        with rung(Enable):
            out(Lamp)
            copy(Ii, Int("IOut"))
        with rung(Lamp):
            copy(D, Dint("DOut"))
            copy(W, Word("WOut"))
            copy(R, Real("ROut"))
            copy(C, Char("COut"))
    return program


HELD = [
    # A zero of another type used to be published over the default value that it equals.
    ("I", 0.0, 0),
    ("I", False, 0),
    ("I", -0.0, 0),
    ("I", True, 1),
    ("I", 2.0, 2),
    ("D", 7.0, 7),
    ("W", 0.0, 0),
    ("Enable", 0, False),
    ("Enable", 1, True),
    ("Enable", 0.0, False),
    ("R", 0, 0.0),
    ("R", 3, 3.0),
    ("R", True, 1.0),
    ("R", -0.0, -0.0),
    ("C", "", "\x00"),
    ("C", "A", "A"),
    # These match what a copy() of the same value stores.
    ("I", 3.14, 3),
    ("I", 70000, 32767),
    ("I", -70000.0, -32768),
    ("D", 0xFFFF0001, 2147483647),
    ("W", -1, 65535),
    ("W", 65537, 1),
    ("I", pymath.inf, 32767),
    ("I", -pymath.inf, -32768),
    ("I", pymath.nan, 0),
    # Not bool(inf). A non-finite value is stored as 0 in anything except a clamp's bound.
    ("Enable", pymath.inf, False),
    ("Enable", -pymath.inf, False),
    ("Enable", pymath.nan, False),
]


def _same(held: Any, want: Any) -> bool:
    return type(held) is type(want) and pymath.copysign(1, held) == pymath.copysign(1, want)


@pytest.mark.parametrize(("name", "value", "want"), HELD, ids=repr)
@pytest.mark.parametrize("by_tag", [False, True], ids=["by name", "by tag"])
def test_a_patch_stores_what_the_tag_holds(name: str, value: Any, want: Any, by_tag: bool) -> None:
    for plc in _engines():
        plc.patch({TAGS[name] if by_tag else name: value})
        plc.step()
        held = plc.current_state.tags[name]
        assert held == want
        assert type(held) is type(want)
        if isinstance(want, float):
            assert _same(held, want)


@pytest.mark.parametrize(("name", "value", "want"), HELD, ids=repr)
def test_a_force_stores_what_the_tag_holds(name: str, value: Any, want: Any) -> None:
    for plc in (PLC(_program(), dt=0.01), CompiledPLC(_reading_program(), dt=0.01)):
        plc.force(name, value)
        assert type(plc.forces[name]) is type(want)
        plc.step()
        held = plc.current_state.tags[name]
        assert held == want
        assert type(held) is type(want)


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("I", "abc", "INT holds a number"),
        ("Enable", "x", "BOOL holds a number"),
        ("R", "1.5", "REAL holds a number"),
        ("W", "", "WORD holds a number"),
        ("C", "AB", "one Windows-1252 character"),
        ("C", 65, "one Windows-1252 character"),
        ("C", 0, "one Windows-1252 character"),
        ("R", 1e39, "outside the REAL range"),
    ],
)
def test_a_value_no_store_can_make_sense_of_is_refused(name: str, value: Any, message: str) -> None:
    for plc in _engines():
        with pytest.raises(ValueError, match=message):
            plc.patch({name: value})
        with pytest.raises(ValueError, match=message):
            plc.force(name, value)
        assert name not in plc.forces


@pytest.mark.parametrize("value", [pymath.inf, -pymath.inf, pymath.nan])
def test_a_real_still_takes_inf_and_nan(value: float) -> None:
    for plc in _engines():
        plc.patch({R: value})
        plc.step()
        assert repr(plc.current_state.tags["R"]) == repr(value)


@pytest.mark.parametrize("value", [pymath.inf, -pymath.inf, pymath.nan])
def test_a_copy_of_a_non_finite_into_a_bool_is_false_on_each_engine(value: float) -> None:
    def program() -> Program:
        with Program(strict=False) as built:
            with rung():
                copy(Real("Src"), Bool("Dst"))
        return built

    for plc in (PLC(program(), dt=0.01), CompiledPLC(program(), dt=0.01)):
        plc.patch({"Src": value})
        plc.step()
        assert plc.current_state.tags["Dst"] is False
    looped = PLC(program(), dt=0.01)
    looped.patch({"Src": value})
    looped.run(1_500)
    assert looped.state.tags["Dst"] is False


@pytest.mark.parametrize(
    "engine", ["kernel_legacy", "kernel_blockless", "circuitpy", "circuitpy_rt"]
)
@pytest.mark.parametrize(
    "held", [lambda big, _: big * big, lambda big, _: 0 - big * big, lambda _, inf: inf - inf]
)
def test_a_copy_of_a_non_finite_into_a_bool_is_false_in_generated_code(
    held, engine, monkeypatch
) -> None:
    big, inf, src = Real("Big", default=3e38), Real("Inf"), Real("Src")
    dst = Bool("Dst", default=True)
    with Program(strict=False) as program:
        with rung():
            math(big * big, inf)
            math(held(big, inf), src)
            copy(src, dst)

    held_src, held_dst = _run(program, engine, (src, dst), monkeypatch)
    assert not pymath.isfinite(held_src)
    assert held_dst is False


def test_a_name_nothing_reads_has_no_type_to_hold() -> None:
    """A patched name that nothing in the program types keeps the value as written."""
    plc = PLC(_program(), dt=0.01)
    patch_names(plc, {"NoSuchTag": 0.5})
    plc.step()
    assert plc.state.tags["NoSuchTag"] == 0.5


def test_a_replay_holds_what_the_scan_held() -> None:
    plc = PLC(_program(), dt=0.01)
    for scan in range(1, 41):
        plc.patch({"I": 3.14, "Enable": 1} if scan == 10 else {})
        plc.step()
    truth = plc.history.at(11)
    assert type(truth.tags["I"]) is int
    plc._reset_cache(plc.state)
    again = plc.history.at(11)
    assert repr(again.tags["I"]) == "3"
    assert again.tags["Enable"] is True


def _slots_only_a_range_uses() -> tuple[Program, Any]:
    slots = Block("DS", TagType.INT, 1, 5)
    run, hit, found = Bool("Run"), Bool("Hit"), Int("Found")
    with Program(strict=False) as program:
        with rung(run):
            search(slots.select(1, 3) >= 3.5, result=Int("Result"), found=hit)
        with rung(hit):
            copy(1, found)
    return program, slots


def _names_a_slot_only_a_range_uses() -> Program:
    slots, other = Block("DS", TagType.INT, 1, 5), Block("DR", TagType.REAL, 1, 5)
    with Program(strict=False) as program:
        with rung():
            blockcopy(slots.select(1, 3), other.select(1, 3))
    return program


def _names_a_slot_only_a_pointer_reaches() -> Program:
    slots, pointer = Block("DS", TagType.INT, 1, 5), Int("P", default=1)
    with Program(strict=False) as program:
        with rung():
            copy(slots[pointer], Real("Shown"))
    return program


@pytest.mark.parametrize(
    "build", [_names_a_slot_only_a_range_uses, _names_a_slot_only_a_pointer_reaches]
)
@pytest.mark.parametrize("engine", [PLC, CompiledPLC])
@pytest.mark.parametrize("value,held", [(99999, 32767), (3.9, 3), (True, 1)])
def test_a_slot_patched_by_name_holds_its_type_on_both_engines(build, engine, value, held) -> None:
    plc = engine(build(), dt=0.01)
    plc.patch({"DS2": value})
    plc.step()
    assert repr(plc.current_state.tags["DS2"]) == repr(held)


@pytest.mark.parametrize("engine", [PLC, CompiledPLC])
def test_a_slot_patched_by_name_refuses_what_it_cannot_hold(engine) -> None:
    plc = engine(_names_a_slot_only_a_range_uses(), dt=0.01)
    with pytest.raises(ValueError, match="holds a number"):
        plc.patch({"DS2": "txt"})


def test_a_slot_by_name_means_the_same_before_and_after_it_is_patched_by_tag() -> None:
    slots = Block("DS", TagType.INT, 1, 5)
    with Program(strict=False) as program:
        with rung():
            blockcopy(slots.select(1, 3), Block("DR", TagType.REAL, 1, 5).select(1, 3))
    plc = PLC(program, dt=0.01)
    held = []
    for key in ("DS2", slots[2], "DS2"):
        plc.patch({key: 99999})
        plc.step()
        held.append(plc.state.tags["DS2"])
    assert held == [32767, 32767, 32767]


def test_a_fork_knows_the_slots_its_parent_does() -> None:
    plc = PLC(_names_a_slot_only_a_range_uses(), dt=0.01)
    plc.patch({"DS2": 99999})
    plc.step()
    forked = plc.fork()
    assert forked._tags_rungs_reach is plc._tags_rungs_reach
    forked.patch({"DS3": 99999})
    forked.step()
    assert forked.state.tags["DS3"] == 32767


def test_a_slot_outside_what_rungs_reach_stays_as_given_on_both_engines() -> None:
    """A slot that nothing in the program reaches has "no type to hold", like any other name."""
    for engine in (PLC, CompiledPLC):
        plc = engine(_names_a_slot_only_a_range_uses(), dt=0.01)
        patch_names(plc, {"DS5": 0.5})
        plc.step()
        assert plc.current_state.tags["DS5"] == 0.5


@pytest.mark.parametrize("engine", [PLC, CompiledPLC])
@pytest.mark.parametrize(
    "value,by_name,by_tag", [(99999, 99999, 32767), (3.9, 3.9, 3)], ids=["past an int", "fraction"]
)
@pytest.mark.parametrize(
    "order",
    [("name", "tag", "name"), ("tag", "name", "tag"), ("tag", "tag", "name")],
    ids="-".join,
)
def test_a_slot_nothing_reaches_means_the_same_whichever_came_first(
    engine, value, by_name, by_tag, order
) -> None:
    slots = Block("DS", TagType.INT, 1, 5)
    with Program(strict=False) as program:
        with rung():
            blockcopy(slots.select(1, 3), Block("DR", TagType.REAL, 1, 5).select(1, 3))
    plc = engine(program, dt=0.01)
    held = []
    for how_named in order:
        if how_named == "name":
            patch_names(plc, {"DS5": value})
        else:
            plc.patch({slots[5]: value})
        plc.step()
        held.append(plc.current_state.tags["DS5"])
    assert held == [by_name if how_named == "name" else by_tag for how_named in order]


def _touch_the_slot(slots: Block, program: Program) -> None:
    _ = slots[5]


def _patch_it_by_tag_on_an_earlier_runner(slots: Block, program: Program) -> None:
    earlier = PLC(program, dt=0.01)
    earlier.patch({slots[5]: 1})
    earlier.step()


def _validate_the_range(slots: Block, program: Program) -> None:
    slots.select(1, 5).tags()


@pytest.mark.parametrize(
    "happened",
    [_touch_the_slot, _patch_it_by_tag_on_an_earlier_runner, _validate_the_range],
    ids=["touched", "by tag on an earlier runner", "its range listed"],
)
@pytest.mark.parametrize("engine", [PLC, CompiledPLC])
def test_a_name_means_what_the_rungs_say_whatever_else_happened_to_the_program(
    engine, happened
) -> None:
    slots = Block("DS", TagType.INT, 1, 5)
    with Program(strict=False) as program:
        with rung():
            blockcopy(slots.select(1, 3), Block("DR", TagType.REAL, 1, 5).select(1, 3))
    happened(slots, program)
    plc = engine(program, dt=0.01)
    patch_names(plc, {"DS5": 99999, "DS2": 99999})
    plc.step()
    assert plc.current_state.tags["DS5"] == 99999
    assert plc.current_state.tags["DS2"] == 32767


@pytest.mark.parametrize("engine", [PLC, CompiledPLC])
def test_a_tag_mapped_onto_a_block_a_rung_uses_holds_its_type_on_both_engines(engine) -> None:
    slots = Block("DS", TagType.INT, 1, 5)
    Int("Mapped").map_to(slots[5])
    with Program(strict=False) as program:
        with rung():
            blockcopy(slots.select(1, 3), Block("DR", TagType.REAL, 1, 5).select(1, 3))
    plc = engine(program, dt=0.01)
    plc.patch({"Mapped": 99999})
    plc.step()
    assert plc.current_state.tags["Mapped"] == 32767


@pytest.mark.parametrize("engine", [PLC, CompiledPLC])
def test_a_name_a_rung_names_holds_its_type_on_both_engines(engine) -> None:
    slots = Block("DS", TagType.INT, 1, 5)
    with Program(strict=False) as program:
        with rung():
            copy(slots[5], Int("Shown"))
    plc = engine(program, dt=0.01)
    plc.patch({"DS5": 99999, "Shown": 3.9})
    plc.step()
    assert plc.current_state.tags["DS5"] == 32767


@pytest.mark.parametrize("engine", [PLC, CompiledPLC])
def test_a_force_by_tag_does_not_change_what_a_name_means_after_it(engine) -> None:
    spare = Int("Spare")
    with Program(strict=False) as program:
        with rung():
            out(Bool("Lit"))
    plc = engine(program, dt=0.01)
    plc.force(spare, 99999)
    plc.step()
    assert plc.current_state.tags["Spare"] == 32767
    plc.unforce("Spare")
    plc.force("Spare", 99999)
    plc.step()
    assert plc.current_state.tags["Spare"] == 99999


def test_a_fork_keeps_what_a_name_means() -> None:
    slots = Block("DS", TagType.INT, 1, 5)
    with Program(strict=False) as program:
        with rung():
            blockcopy(slots.select(1, 3), Block("DR", TagType.REAL, 1, 5).select(1, 3))
    plc = PLC(program, dt=0.01)
    plc.patch({slots[5]: 99999})
    plc.step()
    forked = plc.fork()
    forked.patch({"DS5": 99999})
    forked.step()
    assert forked.state.tags["DS5"] == 99999


def test_a_tag_a_harness_registers_is_known_by_name_after_an_override_named_it() -> None:
    spare = Int("Spare2")
    with Program(strict=False) as program:
        with rung():
            out(Bool("Lit2"))
    plc = PLC(program, dt=0.01)
    plc.patch({spare: 1})
    plc._register_known_tag(spare)
    plc.patch({"Spare2": 99999})
    plc.step()
    assert plc.state.tags["Spare2"] == 32767


def test_a_replay_gives_a_slot_named_by_string_what_the_scan_gave_it() -> None:
    """Replay a slot named by string with the value that the scan was given.

    The log recorded that value, whatever type the runner would give it now.
    """
    program, _ = _slots_only_a_range_uses()
    plc = PLC(program, dt=0.01)
    plc.patch_as_recorded({"Run": True, "DS2": 3.9})
    live = {}
    for _ in range(6):
        plc.step()
        live[plc.state.scan_id] = plc.state
    assert live[1].tags["DS2"] == 3.9
    assert live[1].tags["Hit"] is True
    assert live[6].tags["Found"] == 1
    assert plc._compiled_replay_supported_kernel() is not None
    for scan in (1, 3, 6):
        plc._reset_cache(plc.state)
        again = plc.history.at(scan)
        for name in ("DS2", "Hit", "Found"):
            assert repr(again.tags[name]) == repr(live[scan].tags[name]), (scan, name)
    plc._reset_cache(plc.state)
    forked = plc.fork_from(3)
    assert forked.state.tags["DS2"] == 3.9
    forked.step()
    assert forked.state.tags["Hit"] is True


def test_a_replay_takes_text_in_a_slot_as_the_scan_did() -> None:
    slots = Block("DS", TagType.INT, 1, 5)
    other = Block("DD", TagType.INT, 1, 5)
    with Program(strict=False) as program:
        with rung(Bool("Run")):
            blockcopy(slots.select(1, 3), other.select(1, 3))
    plc = PLC(program, dt=0.01)
    plc.patch_as_recorded({"DS2": "txt"})
    plc.run(5)
    assert plc.state.tags["DS2"] == "txt"
    plc._reset_cache(plc.state)
    assert plc.history.at(3).tags["DS2"] == "txt"
    plc._reset_cache(plc.state)
    assert plc.fork_from(3).state.tags["DS2"] == "txt"
    plc._reset_cache(plc.state)
    assert plc.replay_to(3).state.tags["DS2"] == "txt"


def test_a_replay_past_a_name_the_runner_learned_later_holds_what_was_given() -> None:
    """Replay past a name that the runner did not know when it was patched but knows at the seek."""
    plc = PLC(_program(), dt=0.01)
    patch_names(plc, {"Spare": "text"})
    plc.run(4)
    assert plc.state.tags["Spare"] == "text"
    plc.force(Int("Spare"), 7)
    plc.unforce("Spare")
    plc._reset_cache(plc.state)
    assert plc.history.at(2).tags["Spare"] == "text"


def test_a_kernel_run_starts_from_what_the_tag_holds() -> None:
    plc = PLC(_program(), dt=0.01)
    plc.patch({"I": 0.0, "Enable": 0})
    plc.force("W", 2.0)
    plc.run_for(30.0)
    twin = PLC(_program(), dt=0.01)
    twin.patch({"I": 0, "Enable": False})
    twin.force("W", 2)
    for _ in range(plc.state.scan_id):
        twin.step()
    assert repr(dict(plc.state.tags)) == repr(dict(twin.state.tags))


@pytest.mark.parametrize("value", [0.0, 2.5, False, True, 70000])
def test_a_modbus_read_serves_a_patched_register(value: Any) -> None:
    tag = Int("Mapped")
    with Program(strict=False) as program:
        with rung(Enable):
            copy(tag, tag)
    plc = PLC(program, dt=0.01)
    provider = ClickDataProvider(plc, TagMap({tag: ds[1]}))

    plc.patch({tag.name: value})
    plc.step()

    read = provider.read("DS1")
    assert type(read) is int
    bank, _index = parse_address("DS1")
    pack_value(read, BANKS[bank].data_type)
