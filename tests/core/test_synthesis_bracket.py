"""Test that the PLC runs the plant rungs of a hand-built overlay with each scan.

The overlay holds a debounce coil of the shape that the harness builds.  It must reproduce
the dwell without the harness.
"""

from __future__ import annotations

from pyrung import Bool, Int, Program, copy, rung
from pyrung.core.condition import BitCondition
from pyrung.core.runner import PLC
from pyrung.core.site_memory import PLANT_NAMESPACE, bind_sites
from pyrung.core.synthesis import (
    Synthesis,
    bool_feedback_rungs,
)


def _prog() -> Program:
    Enable = Bool("Enable", external=True)
    Fb = Bool("Fb")
    Stage = Int("Stage")
    with Program() as prog:
        with rung(Enable, Fb):
            copy(1, Stage)
    return prog


def _plant_overlay(plc: PLC, *, on_ms: int, off_ms: int) -> Synthesis:
    En = plc._known_tags_by_name["Enable"]
    Fb = plc._known_tags_by_name["Fb"]
    rungs = bool_feedback_rungs(
        enable=BitCondition(En),
        fb_tag=Fb,
        on_done=Bool("__cpl_ond__Fb"),
        on_acc=Int("__cpl_on__Fb"),
        off_done=Bool("__cpl_offd__Fb"),
        off_acc=Int("__cpl_off__Fb"),
        on_delay_ms=on_ms,
        off_delay_ms=off_ms,
    )
    # The coil keeps its memory of the rung under its place in the plant.
    bind_sites(rungs, namespace=PLANT_NAMESPACE)
    return Synthesis(plant=rungs)


def _run(plc: PLC, en_seq: list[bool]) -> list[bool]:
    out = []
    for en in en_seq:
        plc.patch({"Enable": en})
        plc.step()
        out.append(plc.state.tags["Fb"])
    return out


def test_plant_ton_reproduces_dwell() -> None:
    plc = PLC(_prog(), dt=0.1)
    plc._synthesis = _plant_overlay(plc, on_ms=200, off_ms=100)
    # on_delay 200ms = 2 scans, off_delay 100ms = 1 scan; En held 4 then 3 off.
    # __plant__ is the pre-logic input-read: it reads the *previous* commit's En,
    # so the committed feedback lags the command by one scan (feedback is an
    # input): rise at scan 3.  The debounce's off side compares a scan after the
    # fall it sees at scan 6, so Fb falls at scan 7.
    assert _run(plc, [True] * 4 + [False] * 3) == [False, False, True, True, True, True, False]


def test_plant_rides_through_a_dip_shorter_than_the_off_delay() -> None:
    plc = PLC(_prog(), dt=0.1)
    plc._synthesis = _plant_overlay(plc, on_ms=300, off_ms=200)
    # A one-scan dip in a held command: the off side never reaches 200 ms, and the
    # rise after it does not clear Fb, so Fb stays on through it.
    seq = [True] * 5 + [False] + [True] * 5
    assert _run(plc, seq) == [False] * 3 + [True] * 8


def test_plant_glitch_is_suppressed() -> None:
    plc = PLC(_prog(), dt=0.1)
    plc._synthesis = _plant_overlay(plc, on_ms=300, off_ms=100)  # 3-scan on-delay
    # A 1-scan glitch (< on_delay) never sustains the TON → Fb stays False.
    assert _run(plc, [True] + [False] * 6) == [False] * 7


def test_empty_synthesis_is_inert() -> None:
    plc = PLC(_prog(), dt=0.1)
    plc._synthesis = Synthesis()  # no holds, no plant
    # Fb is never synthesized; the program never sets Stage.
    assert _run(plc, [True, True, True]) == [False, False, False]
    assert plc.state.tags["Stage"] == 0


def test_a_user_rung_of_the_same_shape_solves_row_by_row() -> None:
    # The same two rules as user branches.  The second reads the first's write,
    # so they cancel and W stays False.  A CLICK does the same.
    from pyrung import branch, latch, reset

    W = Bool("W")
    with Program() as prog:
        with rung():
            with branch(~W):
                latch(W)
            with branch(W):
                reset(W)
    plc = PLC(prog)
    seq = []
    for _ in range(3):
        plc.step()
        seq.append(plc.current_state.tags["W"])
    assert seq == [False, False, False]
