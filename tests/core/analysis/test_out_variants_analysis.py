"""The advance profile of each out coil variant names only what the coil writes."""

from __future__ import annotations

from pyrung import (
    Bool,
    Program,
    Timer,
    debounce,
    flasher,
    out,
    rung,
    timed,
    toggle,
)

T = Timer("AT", count=4)


def _coil(verb: str, target: Bool) -> None:
    if verb == "toggle":
        toggle(target)
    elif verb == "debounce":
        debounce(target, on=(T[1], 30), off=(T[2], 20))
    elif verb == "flasher":
        flasher(target, on=(T[1], 30), off=(T[2], 20))
    elif verb == "timed":
        timed(target, T[1], 30)
    else:
        timed(target, T[1], 30, maintained=True)


def _program(verb: str) -> Program:
    btn, y, z = Bool("Btn", external=True), Bool("Y"), Bool("Z")
    with Program(strict=False) as logic:
        with rung(btn):
            _coil(verb, y)
        with rung(y):
            out(z)
    return logic


VERBS = ["toggle", "debounce", "flasher", "timed", "maintained"]


def test_advance_profile_channels_are_declared_writes() -> None:
    from pyrung.core.analysis.write_sites import (
        instruction_write_targets,
        static_write_target_names,
    )
    from pyrung.core.validation._common import walk_instructions

    for verb in VERBS:
        for instr in walk_instructions(_program(verb)):
            profile = instr.advance_profile()
            if profile is None:
                continue
            writes = {
                name
                for target in instruction_write_targets(instr)
                for name in static_write_target_names(target)
            }
            assert {tag.name for tag in profile.channels} <= writes
