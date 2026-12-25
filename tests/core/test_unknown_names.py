"""patch() and force() refuse a name that no tag has."""

from __future__ import annotations

import pytest

from pyrung.click import ClickBlocks, ClickDataProvider, TagMap
from pyrung.core import (
    PLC,
    Block,
    Bool,
    Harness,
    Int,
    Physical,
    Program,
    Real,
    SystemState,
    TagType,
    copy,
    out,
    rung,
    to_text,
)

Go = Bool("Go", external=True)
Y = Bool("Y")
Ptr = Int("Ptr", min=1, max=5, default=1)


def _program() -> Program:
    table = Block("Table", TagType.INT, 1, 5)
    message = Block("Message", TagType.CHAR, 1, 9)
    with Program(strict=False) as logic:
        with rung(Go):
            out(Y)
            copy(table[Ptr], Int("Read"))
            copy(Ptr, message[1], convert=to_text())
    return logic


@pytest.mark.parametrize("verb", ["patch", "force", "forced"])
def test_a_typo_is_refused_and_changes_nothing(verb: str) -> None:
    plc = PLC(_program())
    with pytest.raises(KeyError, match="No tag is named 'Goo'"):
        if verb == "patch":
            plc.patch({"Go": True, "Goo": True})
        elif verb == "force":
            plc.force("Goo", True)
        else:
            with plc.forced({"Go": True, "Goo": True}):
                pass
    assert not plc.pending_patches
    assert not plc.forces


@pytest.mark.parametrize(
    ("name", "value"),
    [("Go", True), ("Table4", 7), ("Message3", "x"), ("rtc.new_hour", 7), ("Seeded", 7)],
)
def test_a_name_that_means_something_is_patched(name: str, value: object) -> None:
    plc = PLC(_program(), initial_state=SystemState().with_tags({"Seeded": 0}))
    plc.patch({name: value})
    plc.step()
    assert plc.state.tags[name] == value


def test_a_tag_that_no_rung_uses_is_patched_and_forced_as_a_tag() -> None:
    plc = PLC(_program())
    spare, other = Int("Spare"), Int("Other")
    plc.patch({spare: 3})
    plc.force(other, 4)
    plc.patch({"Spare": 5})  # The PLC knows the name now.
    plc.step()
    assert (plc.state.tags["Spare"], plc.state.tags["Other"]) == (5, 4)


def test_value_and_modbus_write_a_tag_that_no_rung_uses() -> None:
    plc = PLC(_program())
    spare, remote = Int("Spare"), Int("Remote")
    with plc:
        spare.value = 3
    ds = ClickBlocks().ds
    ClickDataProvider(plc, TagMap({remote: ds[1]})).write("DS1", 4)
    plc.step()
    assert (plc.state.tags["Spare"], plc.state.tags["Remote"]) == (3, 4)


@pytest.mark.parametrize("installed", [False, True])
def test_a_name_that_only_a_physical_uses_is_patched(installed: bool) -> None:
    temp = Real(
        "Temp", link="Heat", physical=Physical("Temp", approach_to="Ambient", approach_rate=0.3)
    )
    with Program(strict=False) as logic:
        with rung(Go):
            out(Bool("Heat"))
        with rung(temp > 50.0):
            out(Y)
    plc = PLC(logic, dt=0.01)
    if installed:
        with pytest.warns(UserWarning, match="approaches Ambient"):
            Harness(plc).install()
    plc.patch({"Ambient": 20.0})
    plc.step()
    assert plc.state.tags["Ambient"] == 20.0
    with pytest.raises(KeyError, match="Ambiant"):
        plc.patch({"Ambiant": 20.0})
