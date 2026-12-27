"""A one-shot in a subroutine that the first scan does not call keeps its memory."""

from __future__ import annotations

from pyrung.core import (
    PLC,
    Bool,
    Program,
    call,
    latch,
    out,
    reset,
    rung,
    subroutine,
)


def _oneshot_in_late_subroutine() -> Program:
    """A one-shot in a subroutine that the first scan does not call.

    ``Bad`` latches when the subroutine is re-entered with ``T`` held and the
    one-shot does not fire: it fired before ``G`` dropped, and its memory kept
    it from firing again.
    """
    G = Bool("G", external=True)
    T = Bool("T", external=True)
    P = Bool("P")
    W = Bool("W")
    Bad = Bool("Bad")
    with Program(strict=False) as logic:
        with rung(G):
            call("sub")
        with rung(~G, T):
            latch(W)
        with rung(~T):
            reset(W)
        with rung(P):
            reset(W)
        with rung(G, T, ~P, W):
            latch(Bad)
        with subroutine("sub"):
            with rung(T):
                out(P, oneshot=True)
    return logic


def test_a_held_one_shot_does_not_fire_when_its_subroutine_runs_again():
    plc = PLC(_oneshot_in_late_subroutine(), dt=0.010)
    for g, t in [(True, True), (True, True), (False, True), (True, True)]:
        plc.patch({"G": g, "T": t})
        plc.step()
    assert plc.current_state.tags["Bad"] is True
