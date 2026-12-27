"""Unit tests for the synthesis rung factory (``core/synthesis.py``).

Structural only — these assert the factory builds the right rungs/instructions
from data.  Behavioural verification (the bracket actually reproduces the dwell)
lives with the runner bracket hook, which is what *runs* these rungs.
"""

from __future__ import annotations

from pyrung import Bool, Int
from pyrung.core.condition import BitCondition, CompareEq
from pyrung.core.instruction.out_variants import DebounceInstruction, FlasherInstruction
from pyrung.core.synthesis import (
    Synthesis,
    bool_feedback_rungs,
    pulse_feedback_rungs,
)


def _timers(stem: str) -> dict[str, Bool | Int]:
    return {
        "on_done": Bool(f"__{stem}_ond__Fb"),
        "on_acc": Int(f"__{stem}_on__Fb"),
        "off_done": Bool(f"__{stem}_offd__Fb"),
        "off_acc": Int(f"__{stem}_off__Fb"),
    }


def test_bool_feedback_rungs_are_one_debounce_coil() -> None:
    En = Bool("Enable")
    Fb = Bool("Fb")
    timers = _timers("cpl")

    rungs = bool_feedback_rungs(
        enable=BitCondition(En), fb_tag=Fb, **timers, on_delay_ms=200, off_delay_ms=100
    )

    (rung,) = rungs
    (coil,) = rung._instructions
    assert isinstance(coil, DebounceInstruction)
    assert coil.target.tag is Fb
    assert tuple(
        arg.tag for arg in (coil.on_done, coil.on_acc, coil.off_done, coil.off_acc)
    ) == tuple(timers.values())
    assert (coil.on_preset.value, coil.off_preset.value, coil.unit.name) == (
        200,
        100,
        "Tms",
    )
    (power,) = rung._conditions
    assert isinstance(power, BitCondition)
    assert power._resolved_tag is En
    assert coil.enable_condition is power


def test_bool_feedback_rungs_accept_a_trigger_compare() -> None:
    Mode = Int("Mode")
    Fb = Bool("Fb")
    rungs = bool_feedback_rungs(
        enable=CompareEq(Mode, 2), fb_tag=Fb, **_timers("cpl"), on_delay_ms=0, off_delay_ms=0
    )
    (cond,) = rungs[0]._conditions
    assert isinstance(cond, CompareEq)


def test_pulse_feedback_rungs_are_one_flasher_coil() -> None:
    En = Bool("Enable")
    Fb = Bool("Fb")
    timers = _timers("pls")

    rungs = pulse_feedback_rungs(
        enable=BitCondition(En), fb_tag=Fb, **timers, on_dwell_ms=8, off_dwell_ms=40_000
    )

    (rung,) = rungs
    (coil,) = rung._instructions
    assert isinstance(coil, FlasherInstruction)
    assert coil.target.tag is Fb
    assert tuple(
        arg.tag for arg in (coil.on_done, coil.on_acc, coil.off_done, coil.off_acc)
    ) == tuple(timers.values())
    # One unit for both sides, as on a CLICK: 8 ms rounds up to a second.
    assert (coil.on_preset.value, coil.off_preset.value, coil.unit.name) == (1, 40, "Ts")


def test_synthesis_container() -> None:
    syn = Synthesis()
    assert syn.is_empty()

    Fb = Bool("Fb")
    syn.plant.extend(
        bool_feedback_rungs(
            enable=BitCondition(Bool("En")),
            fb_tag=Fb,
            **_timers("cpl"),
            on_delay_ms=0,
            off_delay_ms=0,
        )
    )
    assert not syn.is_empty()
    assert len(syn.plant) == 1
