"""Known-good prefix: cold boot to the burner loop.

This test drives the generated tumbler program like a test bench, with no
shortcuts:

1. Hold physical permissives/feedback true.
2. Select Production mode.
3. Pulse Clear, Reset, Start.
4. Keep the rotate sensor moving while the SFCs initialize.
5. Wait until Heat reaches step 3 and turns on the burner output.

The test asserts the order of the stages and that the program reaches them. It does not
assert scan numbers.
"""

from __future__ import annotations

from tests.tumbler.bench import Bench

# The burner loop turns on after about 420 scans.
BURNER_BUDGET = 1_000

DIAG = (
    "Sts_UnitModeCurrent",
    "Sts_StateCurrent",
    "Internal__Step",
    "Rotate_CurStep",
    "Blower_CurStep",
    "Heat_CurStep",
    "HeatDelay_Tmr_Acc",
    "HeatDelay_Tmr_Done",
    "o_BurnerLoop",
    "y_BurnerLoop",
)

STARTING_DIAG = (
    "Sts_StateCurrent",
    "Sts_StateRequested",
    "Sts_StateCompleteBool",
    "Sts_StateCompleteFlag",
    "A_StateTimeCurrent_tmr_Acc",
    "Rotate__init",
    "Blower__init",
    "Rotate_Error",
    "Blower_Error",
    "BlowerErrorDelay_Tmr_Acc",
    "A_Alm12_Blower_Trig",
    "A_Alm12_Status",
    "A_AlmExtent",
)


def test_failed_start_aborts_on_missing_blower_feedback(tumbler_logic) -> None:
    """Missing blower feedback in STARTING reaches ABORTED through alarm 12."""
    failed = Bench(tumbler_logic)
    failed.force_physical()
    failed.force("x_BlowerFB", False)
    failed.step()
    failed.enter_production()
    failed.pulse("Cmd_State_Clear")
    failed.pulse("Cmd_State_Reset")
    failed.pulse("Cmd_State_Start")
    assert failed.get("Sts_StateCurrent") == 3, failed.snapshot(STARTING_DIAG)
    aborted = failed.step_until(lambda: failed.get("Sts_StateCurrent") == 9, 600)
    assert aborted, failed.snapshot(STARTING_DIAG)
    assert failed.get("A_Alm12_Blower_Trig") is True, failed.snapshot(STARTING_DIAG)


def test_burnerloop_prefix(tumbler_logic) -> None:
    b = Bench(tumbler_logic)

    # Physical permissives and feedback, then the first scan.
    b.force_physical()
    b.step()
    assert b.get("Sts_StateCurrent") == 9, (
        f"cold boot should settle in ABORTED(9): {b.snapshot(DIAG)}"
    )

    # Production mode.  A cold boot lands in Manual mode where all PackML
    # states are disabled; skipping this hits false-unreachable.
    b.enter_production()
    assert b.get("Sts_UnitModeCurrent") == 1, f"Production mode not latched: {b.snapshot(DIAG)}"

    # Clear -> Reset -> Start.
    b.pulse("Cmd_State_Clear")
    b.pulse("Cmd_State_Reset")
    b.pulse("Cmd_State_Start")

    # A wait on the program's own timers:
    # - Rotate initializes around 4 s, Blower around 7 s.
    # - Execute then starts HeatDelay_Tmr; Heat_xCall follows around 10 s later.
    # - Heat reaches CurStep 3 roughly 2 s after it is called.
    execute_scan: int | None = None

    def note_execute() -> bool:
        nonlocal execute_scan
        if execute_scan is None and b.get("Sts_StateCurrent") == 6:
            execute_scan = b.scan
        return b.get("y_BurnerLoop") is True

    reached = b.step_until(note_execute, BURNER_BUDGET)
    assert reached, f"y_BurnerLoop not reached within {BURNER_BUDGET} scans: {b.snapshot(DIAG)}"

    # Stage truth at the hit: EXECUTE(6) preceded the burner loop, the SFC is
    # in the Dry step, and the internal burner output backs the physical one.
    assert execute_scan is not None, "never saw EXECUTE(6) before the burner loop"
    assert b.burner_hit_scan is not None
    assert execute_scan <= b.burner_hit_scan
    assert b.get("Sts_StateCurrent") == 6, b.snapshot(DIAG)
    assert b.get("Internal__Step") == 101, b.snapshot(DIAG)
    assert b.get("S_CurrStep_Dry") is True, b.snapshot(DIAG)
    assert b.get("Heat_CurStep") == 3, b.snapshot(DIAG)
    assert b.get("o_BurnerLoop") is True, b.snapshot(DIAG)
