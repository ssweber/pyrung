"""The VS Code Chain tab reads the field names of an ``effect()`` answer."""

from __future__ import annotations

import json
from pathlib import Path

from pyrung import PLC, Bool, Program, call, out, rung, subroutine

STEP = Path(__file__).parents[2] / "editors/vscode/pyrung-debug/test/causeStep.json"


def test_the_extension_tests_use_a_real_step() -> None:
    """A renamed field must fail here, because the panel would show nothing for it."""
    start, guard = Bool("Start", external=True), Bool("Guard", external=True)
    motor, running = Bool("Motor"), Bool("Running")
    with Program(strict=False) as logic:
        with subroutine("Drive"):
            with rung(start, guard):
                out(motor)
        with rung():
            out(running)
        with rung():
            call("Drive")
    plc = PLC(logic, dt=0.01)
    plc.patch({guard: True})
    plc.step()
    plc.step()
    plc.patch({start: True})
    plc.step()

    chain = plc.effect(start)

    assert chain is not None
    assert chain.to_dict()["steps"][0] == json.loads(STEP.read_text(encoding="utf-8"))
