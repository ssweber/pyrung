"""``why()`` on the PackML bench shows the rungs that can store the state."""

from __future__ import annotations

import pytest

from pyrung.core.runner import PLC
from pyrung.core.state import SystemState


@pytest.mark.parametrize("scans_later", [1, 50])
def test_why_shows_the_rungs_that_can_store_the_state(scans_later: int) -> None:
    """``StateRequested`` holds 0 again when the scan ends.

    So the scan does not show the abort command at work.  ``cause()`` follows the history.
    """
    from examples.packml_bench import CmdAbort, CmdChgRequest, logic

    plc = PLC(logic, dt=0.010)
    plc.step()
    plc.patch({CmdAbort: True, CmdChgRequest: True})
    plc.step()  # → ABORTING
    plc.patch({CmdAbort: False, CmdChgRequest: False})
    plc.step()  # → ABORTED
    for _ in range(scans_later):
        plc.step()

    answer = plc.why("StateCurrent")
    assert [rung.label for rung in answer.rungs[:2]] == ["r1", "sm_copy_or_jump_state r10"]
    assert not answer.rungs[1].ran
    # The text leaves CmdAbort out, and the object holds it.
    assert "CmdAbort" in answer.tags()
    assert len(answer.rungs) > 50
    assert len(str(answer).splitlines()) < 20

    tags = dict(plc.current_state.tags)
    dump = PLC(logic, initial_state=SystemState().with_tags(tags))
    # A dump has no earlier scans, so only the running PLC can say where to look next.
    *text, trail = str(answer).splitlines()
    assert trail == "  to trace back: StateCurrent (since scan 3), InitDone (since scan 1)"
    assert str(dump.why("StateCurrent")).splitlines() == text
