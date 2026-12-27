"""A cache kept on a program or rung must not answer from a definition that was edited since."""

from __future__ import annotations

from pyrung import (
    PLC,
    Block,
    Bool,
    Int,
    Program,
    TagType,
    copy,
    rung,
)
from pyrung.core.analysis.sp_values import _written_value_for_tag
from pyrung.core.crossing import Literal


def _limit_block() -> Block:
    return Block("Lim", TagType.INT, 1, 4)


def test_written_value_follows_a_readonly_default_edit():
    limits = _limit_block()
    Dest = Int("Dest")
    Go = Bool("Go")
    with Program() as prog:
        with rung(Go):
            copy(limits[1], Dest)
    rung0 = prog.rungs[0]
    assert not isinstance(_written_value_for_tag(rung0, "Dest"), Literal)
    limits.slot(1, readonly=True, default=5)
    assert _written_value_for_tag(rung0, "Dest") == Literal(5)


def test_plc_graph_follows_a_slot_rename():
    limits = _limit_block()
    Dest = Int("Dest")
    Go = Bool("Go")
    with Program() as prog:
        with rung(Go):
            copy(limits[2], Dest)
    plc = PLC(prog)
    assert plc.dataview.inputs().tags == {"Lim2", "Go"}
    limits.slot(2, name="Renamed")
    assert plc.dataview.inputs().tags == {"Renamed", "Go"}


def test_capture_filter_follows_a_slot_rename_without_a_graph_call():
    limits = _limit_block()
    Dest = Int("Dest")
    Go = Bool("Go")
    with Program() as prog:
        with rung(Go):
            copy(limits[2], Dest)
    plc = PLC(prog)
    plc.step()
    assert "Lim2" in (plc._consumed_tags_for_capture() or ())
    limits.slot(2, name="Renamed")
    plc.step()
    retained = plc._consumed_tags_for_capture()
    assert retained is not None
    assert "Renamed" in retained
    assert "Lim2" not in retained
