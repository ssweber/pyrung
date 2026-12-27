"""Tests of what a timer or a counter says about its accumulator."""

from __future__ import annotations

from pyrung.core import (
    PLC,
    Bool,
    Counter,
    Dint,
    Int,
    Program,
    Timer,
    count_down,
    count_up,
    off_delay,
    on_delay,
    out,
    rung,
    time_drum,
)
from pyrung.core.instruction.advance import AdvanceProfile
from pyrung.core.tag import Tag
from pyrung.core.validation._common import walk_instructions

Ctr = Counter("Counter")


def _only_profile(program: Program) -> AdvanceProfile | None:
    profiles = [
        profile
        for instruction in walk_instructions(program)
        if (profile := instruction.advance_profile()) is not None
    ]
    return profiles[0] if profiles else None


def test_each_timer_and_counter_names_its_registers_direction_and_preset() -> None:
    run = Bool("run", external=True)
    reset = Bool("reset", external=True)
    preset = Dint("Preset", external=True)
    timer = Timer("T")
    # An off delay's preset turns Done off, so it has no preset that turns Done on.
    cases = (
        (lambda: on_delay(timer, 2000, "ms"), timer, 1, 2000),
        (lambda: off_delay(timer, 1000, "ms"), timer, 1, None),
        (lambda: count_up(Ctr, preset=-5).reset(reset), Ctr, 1, -5),
        (lambda: count_down(Ctr, preset=preset).reset(reset), Ctr, -1, preset),
    )
    for build, owner, direction, done_at in cases:
        with Program() as program:
            with rung(run):
                build()
        profile = _only_profile(program)
        assert profile is not None
        assert profile.accumulator is owner.Acc
        assert profile.done is owner.Done
        assert profile.direction == direction
        if isinstance(done_at, Tag):
            assert profile.preset is done_at
        else:
            assert profile.preset == done_at


def test_a_counter_with_a_negative_preset_is_done_at_acc_0() -> None:
    run = Bool("run", external=True)
    reset = Bool("reset", external=True)
    with Program() as program:
        with rung(run):
            count_up(Ctr, preset=-5).reset(reset)
    plc = PLC(program, dt=0.010)
    plc.step()
    assert plc.state.tags[Ctr.Acc.name] == 0
    assert plc.state.tags[Ctr.Done.name] is True


def test_other_instructions_have_no_advance_profile() -> None:
    source = Bool("source", external=True)
    with Program() as program:
        with rung(source):
            out(Bool("result"))
        with rung(source):
            time_drum(
                outputs=[Bool("Y1")],
                presets=[50, 60],
                pattern=[[1], [0]],
                current_step=Int("Step"),
                accumulator=Int("DrumAcc"),
                completion_flag=Bool("DrumDone"),
            ).reset(Bool("Reset", external=True))
    assert _only_profile(program) is None
