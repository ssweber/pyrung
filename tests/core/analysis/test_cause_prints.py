"""What ``cause()`` prints for the programs that its answers were chosen by.

Each program is short enough to check by hand.  An answer is read as a person at a machine reads
it, so the tests compare the whole text.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable
from textwrap import dedent
from typing import Any

from pyrung import (
    PLC,
    Block,
    Bool,
    Counter,
    Harness,
    Int,
    Or,
    Physical,
    Program,
    TagType,
    Timer,
    break_loop,
    call,
    copy,
    count_up,
    forloop,
    latch,
    math,
    off_delay,
    on_delay,
    out,
    reset,
    return_early,
    rise,
    rung,
    subroutine,
    system,
)
from pyrung.core.synthesis import Synthesis, copy_hold_rung
from tests.patching import patch_names

Scan = dict[str, Any] | Callable[[PLC], None]


def _input(name: str) -> Bool:
    return Bool(name, external=True)


def _run(program: Program, *scans: Scan) -> PLC:
    """Run one scan for each entry, with its patches.  A function changes the PLC between scans."""
    plc = PLC(program, dt=0.01)
    for each in scans:
        if isinstance(each, dict):
            plc.patch(each)
            plc.step()
        else:
            each(plc)
    return plc


def _text(expected: str) -> str:
    return dedent(expected).strip("\n")


A, B, X, Y, Go, Stop = (_input(name) for name in ("A", "B", "X", "Y", "Go", "Stop"))
Motor, Lamp, Run = Bool("Motor"), Bool("Lamp"), Bool("Run")
M, Mode, State = Int("M"), Int("Mode"), Int("State", default=1)


def _seal_in() -> PLC:
    with Program(strict=False) as program:
        with rung(Or(Go, Motor), ~Stop):
            out(Motor)
        with rung(Motor, B):
            out(Lamp)
    return _run(program, {}, {"Go": True}, {"Go": False}, {}, {"B": True})


def test_a_motor_that_a_button_started() -> None:
    assert str(_seal_in().cause(Motor)) == _text("""
        Motor False->True at scan 2  [cause]
          from outside the program: Go False->True
          (* = passes no power)
          on  r1: out(Motor) -- Or(Go(False->True), *Motor(False)), ~Stop(False)    [was off]
                same in scan 1: Stop (since the start)
    """)


def test_a_lamp_below_a_motor_leads_back_to_the_button() -> None:
    plc = _seal_in()
    assert str(plc.cause(Lamp)) == _text("""
        Lamp False->True at scan 5  [cause]
          from outside the program: B False->True
          on  r2: out(Lamp) -- Motor(True), B(False->True)    [was off]
                same in scan 4: Motor (since scan 2)
    """)
    # The crumb names the scan to ask about next.
    back = plc.cause(Motor, scan=2)
    assert "from outside the program: Go False->True" in str(back)


def test_a_latched_fault() -> None:
    trip, fault, auto = Bool("Trip"), Bool("Fault"), _input("Auto")
    with Program(strict=False) as program:
        with rung(Stop):
            latch(trip)
        with rung(trip, auto):
            latch(fault)
    plc = _run(program, {}, {"Auto": True}, {}, {}, {"Stop": True})
    assert str(plc.cause(fault)) == _text("""
        Fault False->True at scan 5  [cause]
          from outside the program: Stop False->True
          on  r2: latch(Fault) -- Trip(False->True), Auto(True)    [was off]
                same in scan 4: Auto (since scan 2)
          on  r1: latch(Trip) -- Stop(False->True)    [was off]
    """)


def test_a_batch_counter() -> None:
    batch, part = Counter("Batch"), _input("Part")
    with Program(strict=False) as program:
        with rung(part):
            count_up(batch, preset=3).reset(Stop)
        with rung(batch.Done):
            out(Lamp)
    pulses: list[Scan] = [{"Part": True}, {"Part": False}]
    plc = _run(program, {}, *pulses, *pulses, {"Part": True})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp False->True at scan 6  [cause]
          from outside the program: Part False->True
          (* = passes no power)
          on  r2: out(Lamp) -- Batch.Done(False->True)    [was off]
          on  r1: count_up(Batch, preset=3) -- Part(False->True); reset: *Stop(False); reads Batch.Acc(2->3)    [was off]
    """)


def test_a_timer_whose_input_stayed_on() -> None:
    wait = Timer("Wait")
    with Program(strict=False) as program:
        with rung(Go):
            on_delay(wait, preset=50)
        with rung(wait.Done):
            out(Lamp)
    plc = _run(program, {}, {"Go": True}, *[{}] * 8)
    assert str(plc.cause(Lamp)) == _text("""
        Lamp False->True at scan 6  [cause]
          on  r2: out(Lamp) -- Wait.Done(False->True)    [was off]
          on  r1: on_delay(Wait, preset=50) -- Go(True); reads Wait.Acc(40->50)
                same in scan 5: Go (since scan 2)
    """)


def test_a_sequencer_with_ten_steps_and_two_crumbs_back() -> None:
    step, valve = Int("Step", default=1), Bool("Valve")
    with Program(strict=False) as program:
        for at in range(1, 11):
            with rung(step == at, _input(f"Done{at}")):
                copy(at % 10 + 1, step)
        with rung(step == 7):
            out(valve)
    scans = [{f"Done{at}": True} for at in range(1, 7)]
    plc = _run(program, *(each for scan in scans for each in ({}, scan)))
    assert str(plc.cause(valve)) == _text("""
        Valve False->True at scan 12  [cause]
          from outside the program: Done6 False->True
          on  r11: out(Valve) -- Step(6->7) == 7    [was off]
          on  r6: copy(7, Step) -- Step(6) == 6, Done6(False->True)    [was off]
                same in scan 11: Step (since scan 10)
    """)
    assert str(plc.cause(step, scan=10)) == _text("""
        Step 5->6 at scan 10  [cause]
          from outside the program: Done5 False->True
          on  r5: copy(6, Step) -- Step(5) == 5, Done5(False->True)    [was off]
                same in scan 9: Step (since scan 8)
    """)
    assert str(plc.cause(step, scan=8)) == _text("""
        Step 4->5 at scan 8  [cause]
          from outside the program: Done4 False->True
          on  r4: copy(5, Step) -- Step(4) == 4, Done4(False->True)    [was off]
                same in scan 7: Step (since scan 6)
    """)


def test_a_step_that_changed_after_the_rung_had_read_it() -> None:
    following = Int("Next", default=1)
    with Program(strict=False) as program:
        with rung(following != State):
            copy(following, State)
        with rung(State == 1, A):
            copy(2, following)
        with rung(State == 2, B):
            copy(3, following)
    plc = _run(program, {}, {"A": True}, {}, {}, {"B": True}, {})
    assert str(plc.cause(State)) == _text("""
        State 2->3 at scan 6  [cause]
          on  r1: copy(Next(2->3), State) -- Next(2->3) != State(2)    [was off]
                changed in scan 5, after this rung read it: Next
                same in scan 5: State (since scan 3)
    """)
    late = {"Next": {"scan": 5, "kind": "late"}, "State": {"scan": 3, "kind": "same"}}
    assert _crumbs(plc, State) == [late]
    assert str(plc.cause(following, scan=5)) == _text("""
        Next 2->3 at scan 5  [cause]
          from outside the program: B False->True
          on  r3: copy(3, Next) -- State(2) == 2, B(False->True)    [was off]
                same in scan 4: State (since scan 3)
    """)


def test_a_scratch_tag() -> None:
    with Program(strict=False) as program:
        with rung():
            copy(0, M)
        with rung(A):
            copy(5, M)
        with rung(M == 5):
            out(Lamp)
        with rung():
            copy(0, M)
    plc = _run(program, {"A": True}, {}, {"A": False})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp True->False at scan 3  [cause]
          from outside the program: A True->False
          (* = passes no power)
          off r3: out(Lamp) -- *M(5->0) == 5    [was on]
                changed by a rung after this rung read it: M
          off r2: copy(5, M) -- *A(True->False)    [was on]
    """)


def test_a_fault_summary_bit() -> None:
    summary = Bool("Summary")
    with Program(strict=False) as program:
        with rung(X):
            latch(summary)
        with rung(Y):
            latch(summary)
        with rung(~summary, A):
            out(Run)
        with rung():
            reset(summary)
    plc = _run(program, {"X": True, "A": True}, {}, {"X": False})
    assert str(plc.cause(Run)) == _text("""
        Run False->True at scan 3  [cause]
          from outside the program: X True->False
          (* = passes no power)
          on  r3: out(Run) -- ~Summary(True->False), A(True)    [was off]
                changed by a rung after this rung read it: Summary
                same in scan 2: A (since scan 1)
          off r1: latch(Summary) -- *X(True->False)    [was on]
    """)


def test_a_total_with_a_reset_above_it() -> None:
    total = Int("Total")
    with Program(strict=False) as program:
        with rung(Stop):
            copy(0, total)
        with rung(A):
            math(total + 1, total)
    plc = _run(program, {"A": True, "Stop": True}, {}, {}, {"Stop": False})
    assert str(plc.cause(total)) == _text("""
        Total 1->2 at scan 4  [cause]
          from outside the program: Stop True->False
          (* = passes no power)
          on  r2: math((Total(0->1) + 1), Total) -- A(True)
                changed by a rung after this rung read it: Total
                same in scan 3: A (since scan 1)
          off r1: copy(0, Total) -- *Stop(True->False)    [was on]
    """)


def test_a_recipe_through_a_pointer() -> None:
    recipe, at = Block("Recipe", TagType.INT, 1, 50), Int("At", external=True)
    with Program(strict=False) as program:
        with rung(recipe[at] > 5):
            out(Lamp)
    plc = _run(program, {"At": 4}, {}, {"Recipe4": 7})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp False->True at scan 3  [cause]
          from outside the program: Recipe4 0->7
          on  r1: out(Lamp) -- Recipe[At(4)] > 5 with Recipe4(0->7)    [was off]
                same in scan 2: At (since scan 1)
    """)
    plc = _run(program, {"Recipe4": 7, "At": 3}, {}, {"At": 4})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp False->True at scan 3  [cause]
          from outside the program: At 3->4
          on  r1: out(Lamp) -- Recipe[At(3->4)] > 5 with Recipe4(7, before Recipe3(0))    [was off]
                same in scan 2: Recipe4 (since scan 1)
    """)
    plc = _run(program, {"At": 3}, {}, {"Recipe4": 7, "At": 4})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp False->True at scan 3  [cause]
          from outside the program: At 3->4, Recipe4 0->7
          on  r1: out(Lamp) -- Recipe[At(3->4)] > 5 with Recipe4(7, before Recipe3(0))    [was off]
    """)


def test_a_force_that_holds_a_tag_and_one_that_ended() -> None:
    with Program(strict=False) as program:
        with rung(A):
            out(Run)
        with rung(Run, B):
            out(Lamp)
    scans: list[Scan] = [{}, lambda plc: plc.force(Run, True), {}, {"B": True}]
    plc = _run(program, *scans)
    assert str(plc.cause(Lamp)) == _text("""
        Lamp False->True at scan 3  [cause]
          Run is forced True
          from outside the program: B False->True
          on  r2: out(Lamp) -- Run(True), B(False->True)    [was off]
                same in scan 2: Run (since scan 2)
    """)
    plc = _run(program, *scans, lambda plc: plc.unforce(Run), {})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp True->False at scan 4  [cause]
          Run was forced True in the scan before
          (* = passes no power)
          off r2: out(Lamp) -- *Run(True->False), B(True)    [was on]
                same in scan 3: B (since scan 3)
          off r1: out(Run) -- *A(False)    [stored Run only in this scan]
                same in scan 3: A (since the start)
    """)


def test_a_rung_that_turned_off() -> None:
    with Program(strict=False) as program:
        with rung():
            copy(1, Mode)
        with rung(A):
            copy(2, Mode)
    plc = _run(program, {"A": True}, {}, {"A": False})
    assert str(plc.cause(Mode)) == _text("""
        Mode 2->1 at scan 3  [cause]
          from outside the program: A True->False
          (* = passes no power)
          on  r1: copy(1, Mode) -- no condition
          off r2: copy(2, Mode) -- *A(True->False)    [was on]
    """)


def test_a_comparison_names_both_of_its_tags() -> None:
    temp, limit = Int("Temp", external=True), Int("Limit", external=True)
    hot = Bool("Hot")
    with Program(strict=False) as program:
        with rung(temp > limit):
            out(Lamp)
        with rung(temp + 1 > limit):
            latch(hot)
    plc = _run(program, {"Limit": 40}, {}, {"Temp": 50})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp False->True at scan 3  [cause]
          from outside the program: Temp 0->50
          on  r1: out(Lamp) -- Temp(0->50) > Limit(40)    [was off]
                same in scan 2: Limit (since scan 1)
    """)
    assert str(plc.cause(hot)) == _text("""
        Hot False->True at scan 3  [cause]
          from outside the program: Temp 0->50
          on  r2: latch(Hot) -- (Temp(0->50) + 1) > Limit(40)    [was off]
                same in scan 2: Limit (since scan 1)
    """)


def test_a_one_shot_that_ends() -> None:
    pulse = Bool("Pulse")
    with Program(strict=False) as program:
        with rung(rise(Go)):
            out(pulse)
    plc = _run(program, {}, {"Go": True}, {})
    assert str(plc.cause(pulse)) == _text("""
        Pulse True->False at scan 3  [cause]
          (* = passes no power)
          off r1: out(Pulse) -- *rise(Go(True))    [was on]
                same in scan 2: Go (since scan 2)
    """)
    with Program(strict=False) as program:
        with rung():
            copy(0, M)
        with rung(Go):
            copy(5, M, oneshot=True)
    plc = _run(program, {}, {"Go": True}, {})
    assert str(plc.cause(M)) == _text("""
        M 5->0 at scan 3  [cause]
          on  r1: copy(0, M) -- no condition
          on  r2: copy(5, M, oneshot=True) -- Go(True)    [stored M only in the scan before]
                same in scan 2: Go (since scan 2)
    """)


def test_packml_after_an_abort() -> None:
    from examples.packml_bench import logic

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        plc = PLC(logic, dt=0.01)
    plc.step()
    for asked in (True, False):
        plc.patch({"CmdAbort": asked, "CmdChgRequest": asked})
        plc.step()
    assert str(plc.cause("StateCurrent")) == _text("""
        StateCurrent ABORTING->ABORTED at scan 3  [cause]
          from outside the program: CmdChgRequest True->False, CmdAbort True->False
          (* = passes no power)
          on  sm_copy_or_jump_state r10: copy(StateRequested(ABORTING->ABORTED), StateCurrent), copy(0, StateCompleteBool), copy(0, StateRequested) and 3 more -- StateEnableYes(True) == 1
                same in scan 2: StateEnableYes
          on  sm_state_complete2_request r10: copy(S.ABORTED(9), StateRequested) and 1 more -- StateCurrent(ABORTING) == S.ABORTING(8)    [was not run]
                same in scan 2: StateCurrent (since scan 2)
          not run sm_ctrl_cmd2_state_request r10: copy(S.ABORTING(8), StateRequested) and 1 more -- CmdValidYes(True), CtrlCmd(Abort) == 8, Or(StateCurrent(STOPPED) == S.STOPPED(2), and 13 more that stayed off)    [was on, with these values]
          on  r24: call("sm_state_complete2_request") -- StateCompleteBool(False->True) == 1    [was off]
          off r14: call("sm_ctrl_cmd2_state_request") and 1 more -- *rise(CmdChgRequest(True->False)), *CtrlCmd(Abort->Undefined) >= 1, CtrlCmd(Abort->Undefined) <= 10    [was on]
          on  r17: copy(1, StateCompleteBool) -- StateCurrent(STOPPED->ABORTING) == S.ABORTING(8)    [was off]
                changed in scan 2, after this rung read it: StateCurrent
          off sm_map_cmd2_val r9: copy(8, CtrlCmd) -- *CmdAbort(True->False)    [was on]
    """)


# -- A rung that is off now ---------------------------------------------------------------


def test_an_off_delay_that_times_out() -> None:
    wait, stopped = Timer("Wait"), Bool("Stopped")
    with Program(strict=False) as program:
        with rung(Go):
            off_delay(wait, preset=20)
        with rung(~wait.Done):
            out(stopped)
    plc = _run(program, {}, {"Go": True}, {"Go": False}, {})
    assert str(plc.cause(stopped)) == _text("""
        Stopped False->True at scan 4  [cause]
          (* = passes no power)
          on  r2: out(Stopped) -- ~Wait.Done(True->False)    [was off]
          off r1: off_delay(Wait, preset=20) -- *Go(False); reads Wait.Acc(10->20)
                same in scan 3: Go (since scan 3)
    """)


def test_a_subroutine_called_again_after_its_input_turned_off() -> None:
    with Program(strict=False) as program:
        with subroutine("Zone"):
            with rung(A):
                out(Run)
        with rung(Go):
            call("Zone")
    plc = _run(program, {}, {"Go": True, "A": True}, {"Go": False, "A": False}, {}, {"Go": True})
    assert str(plc.cause(Run)) == _text("""
        Run True->False at scan 5  [cause]
          from outside the program: Go False->True
          (* = passes no power)
          off Zone r1: out(Run) -- *A(False)    [was not run]
                same in scan 4: A (since scan 3)
          on  r1: call("Zone") -- Go(False->True)    [was off]
    """)


def test_a_long_or_that_stayed_off_names_its_last_change_first() -> None:
    wait, stopped = Timer("Wait"), Bool("Stopped")
    with Program(strict=False) as program:
        with rung(Or(*(_input(f"Fault{at}") for at in range(1, 13)))):
            off_delay(wait, preset=20)
        with rung(~wait.Done):
            out(stopped)
    plc = _run(program, {}, {"Fault11": True}, {"Fault11": False}, {})
    assert str(plc.cause(stopped)) == _text("""
        Stopped False->True at scan 4  [cause]
          (* = passes no power)
          on  r2: out(Stopped) -- ~Wait.Done(True->False)    [was off]
          off r1: off_delay(Wait, preset=20) -- Or(12 contacts that stayed off); reads Wait.Acc(10->20)
                same in scan 3: Fault11 (since scan 3), Fault1 (since the start), Fault2 (since the start), Fault3 (since the start), Fault4 (since the start), Fault5 (since the start), Fault6 (since the start), Fault7 (since the start), and 4 more
    """)


def test_a_contact_beside_one_that_passes_power_keeps_nothing_off() -> None:
    with Program(strict=False) as program:
        with rung(Or(A, B), Go):
            out(Lamp)
    plc = _run(program, {"B": True, "Go": True}, {}, {"Go": False})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp True->False at scan 3  [cause]
          from outside the program: Go True->False
          (* = passes no power)
          off r1: out(Lamp) -- Or(*A(False), B(True)), *Go(True->False)    [was on]
                same in scan 2: B (since scan 1)
    """)


def test_a_bit_that_the_last_rung_resets() -> None:
    with Program(strict=False) as program:
        with rung(Go):
            out(Lamp)
        with rung():
            reset(Go)
    plc = _run(program, {}, {"Go": True}, {})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp True->False at scan 3  [cause]
          (* = passes no power)
          off r1: out(Lamp) -- *Go(True->False)    [was on]
                changed by a rung after this rung read it: Go
    """)
    # Scan 2 ended with the value of Go that it started with, so it has no answer.
    assert plc.cause(Go, scan=2) is None


# -- Values that no rung of the program stored --------------------------------------------


def _valve() -> PLC:
    valve = Bool("Valve")
    lim = Physical("Lim", on_delay="20ms", off_delay="20ms")
    opened = Bool("Opened", external=True, physical=lim, link="Valve")
    with Program(strict=False) as program:
        with rung(Go):
            out(valve)
        with rung(opened):
            out(Lamp)
    plc = PLC(program, dt=0.01)
    Harness(plc).install()
    plc.step()
    plc.patch({"Go": True})
    plc.run(8)
    return plc


def test_a_feedback_of_the_physical_harness() -> None:
    plc = _valve()
    assert str(plc.cause(Lamp)) == _text("""
        Lamp False->True at scan 4  [cause]
          the physical harness stored Opened, driven by Valve (since scan 2)
          from outside the program: Opened False->True
          on  r2: out(Lamp) -- Opened(False->True)    [was off]
    """)
    answer = plc.cause("Opened", scan=4)
    assert str(answer) == _text("""
        Opened False->True at scan 4  [cause]
          the physical harness stored Opened, driven by Valve (since scan 2)
    """)
    assert answer.to_dict()["harness"] == {"Opened": {"Valve": 2}}
    assert "from outside the program: Go False->True" in str(plc.cause("Valve", scan=2))


def test_a_patch_that_replaces_a_feedback() -> None:
    plc = _valve()
    plc.patch({"Opened": False})
    plc.step()
    assert str(plc.cause("Opened")) == _text("""
        Opened True->False at scan 10  [cause]
          no rung stored this value, so it came from outside the program
    """)


def test_a_value_that_how_holds() -> None:
    with Program(strict=False) as program:
        with rung(Go):
            out(Lamp)
    plc = PLC(program, dt=0.01)
    plc._synthesis = Synthesis(holds=[copy_hold_rung(value=True, dest=Go, guard=A)])
    plc.step()
    patch_names(plc, {"A": True})
    plc.run(2)
    assert str(plc.cause(Go)) == _text("""
        Go False->True at scan 3  [cause]
          no rung stored this value, so it came from outside the program
    """)


def test_a_fault_flag_that_no_scan_set() -> None:
    with Program(strict=False) as program:
        with rung(system.fault.division_error):
            out(Lamp)
    assert _run(program, {}, {}).cause(system.fault.division_error) is None


def test_a_plc_made_from_rungs_says_that_it_cannot_compare() -> None:
    with Program(strict=False) as program:
        with rung(Go):
            out(Lamp)
    plc = PLC(list(program.rungs), dt=0.01)
    plc.step()
    plc.patch({"Go": True})
    plc.step()
    assert str(plc.cause(Lamp)) == _text("""
        Lamp False->True at scan 2  [cause]
          cause() cannot repeat these scans, so it cannot compare them (it never can for a PLC made from a list of rungs)
          on  r1: out(Lamp) -- Go(True)
    """)


# -- What an answer states about itself ---------------------------------------------------


def test_a_subroutine_that_the_scan_did_not_call() -> None:
    speed = Int("Speed")
    with Program(strict=False) as program:
        with subroutine("Fill"):
            with rung(A):
                copy(5, speed)
        with rung():
            copy(1, speed)
        with rung(Go):
            call("Fill")
    plc = _run(program, {"Go": True, "A": True}, {}, {"Go": False})
    assert str(plc.cause(speed)) == _text("""
        Speed 5->1 at scan 3  [cause]
          from outside the program: Go True->False
          (* = passes no power)
          on  r1: copy(1, Speed) -- no condition
          not run Fill r1: copy(5, Speed) -- A(True)    [was on, with these values]
          off r2: call("Fill") -- *Go(True->False)    [was on]
    """)


def test_a_subroutine_that_two_rungs_call() -> None:
    with Program(strict=False) as program:
        with subroutine("Fill"):
            with rung():
                copy(Mode, M)
        with rung(A):
            call("Fill")
        with rung(B):
            call("Fill")
    plc = _run(program, {"A": True}, {}, {"A": False, "B": True, "Mode": 4})
    assert str(plc.cause(M)) == _text("""
        M 0->4 at scan 3  [cause]
          from outside the program: Mode 0->4, B False->True, A True->False
          (* = passes no power)
          on  Fill r1 (called by r2): copy(Mode(0->4), M) -- no condition    [was not run]
          not run Fill r1 (called by r1): copy(Mode(0), M) -- no condition    [was on, with these values]
          on  r2: call("Fill") -- B(False->True)    [was off]
          off r1: call("Fill") -- *A(True->False)    [was on]
    """)


def test_a_return_that_ended_a_subroutine_early() -> None:
    with Program(strict=False) as program:
        with subroutine("Fill"):
            with rung(X):
                return_early()
            with rung():
                copy(7, M)
        with rung():
            copy(0, M)
        with rung():
            call("Fill")
    plc = _run(program, {}, {}, {"X": True})
    assert str(plc.cause(M)) == _text("""
        M 7->0 at scan 3  [cause]
          from outside the program: X False->True
          on  r1: copy(0, M) -- no condition
          not run Fill r2: copy(7, M) -- no condition    [was on, with these values]
          on  Fill r1: return_early() -- X(False->True)    [was off]
    """)


def test_a_loop_shows_its_last_pass_and_says_so() -> None:
    with Program(strict=False) as program:
        with rung():
            copy(0, M)
        with rung(A):
            with forloop(4):
                with rung(Stop):
                    break_loop()
                math(M + 1, M)
        with rung(M == 4):
            out(Lamp)
    plc = _run(program, {"A": True}, {}, {"Stop": True})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp True->False at scan 3  [cause]
          a rung in a loop shows its last pass
          from outside the program: Stop False->True
          (* = passes no power)
          off r3: out(Lamp) -- *M(4->0) == 4    [was on]
          on  r2: forloop(4) -- A(True)
                same in scan 2: A (since scan 1)
          on  r2: break_loop() -- A(True), Stop(False->True)    [was off]
                same in scan 2: A (since scan 1)
          not run r2: math((M(3) + 1), M) -- A(True)    [was on, with these values]
    """)


def test_a_long_or_counts_the_contacts_that_stayed_off() -> None:
    faults = [_input(f"Fault{at}") for at in range(1, 13)]
    with Program(strict=False) as program:
        with rung(Or(*faults)):
            out(Lamp)
    plc = _run(program, {"Fault3": True}, {}, {"Fault3": False})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp True->False at scan 3  [cause]
          from outside the program: Fault3 True->False
          (* = passes no power)
          off r1: out(Lamp) -- Or(*Fault3(True->False), and 11 more that stayed off)    [was on]
    """)
    plc = _run(program, {}, {"Fault3": True, "Fault12": True})
    assert str(plc.cause(Lamp)) == _text("""
        Lamp False->True at scan 2  [cause]
          from outside the program: Fault3 False->True, Fault12 False->True
          (* = passes no power)
          on  r1: out(Lamp) -- Or(Fault3(False->True), Fault12(False->True), and 10 more that stayed off)    [was off]
    """)


def test_the_first_scan_has_no_scan_before_it() -> None:
    with Program(strict=False) as program:
        with rung(A):
            out(Lamp)
    assert str(_run(program, {"A": True}).cause(Lamp)) == _text("""
        Lamp False->True at scan 1  [cause]
          it is the first scan, so there is no scan before to compare with
          on  r1: out(Lamp) -- A(True)
    """)


def test_a_tag_that_did_not_change_has_no_answer() -> None:
    slots = Block("Slot", TagType.INT, 1, 2000)
    with Program(strict=False) as program:
        with rung(Go):
            copy(M, slots[Mode])
    # The first write stores the 0 that the slot had.
    plc = _run(program, {"Mode": 7}, {"Go": True})
    assert plc.current_state.tags["Slot7"] == 0
    assert plc.cause("Slot7") is None
    assert plc.cause(Go, scan=1) is None


# -- The data -----------------------------------------------------------------------------


def _crumbs(plc: PLC, tag: Any, scan: int | None = None) -> list[dict[str, Any]]:
    answer = plc.cause(tag, scan)
    assert answer is not None
    return [each["crumbs"] for each in answer.to_dict()["rungs"]]


def test_each_tag_of_a_rung_has_a_crumb() -> None:
    lamp, *_rest = _crumbs(_seal_in(), Lamp)
    assert lamp == {"Motor": {"scan": 2, "kind": "same"}, "B": {"scan": 5, "kind": "changed"}}


def test_a_rung_that_did_not_run_in_the_scan_before() -> None:
    with Program(strict=False) as program:
        with subroutine("Fill"):
            with rung(A):
                out(Lamp)
        with rung(Go):
            call("Fill")
    plc = _run(program, {"A": True}, {}, {"Go": True})
    first, *_rest = plc.cause(Lamp).to_dict()["rungs"]
    assert (first["ran"], first["before"]["ran"]) == (True, False)
    # The scan before did not read A, so the values are those that it ended with.
    assert first["before"]["contacts"][0]["values"] == [True]
    assert first["crumbs"] == {"A": {"scan": 1, "kind": "same"}}


def test_a_tag_that_a_rung_reads_at_two_moments_has_two_crumbs() -> None:
    """The contact reads M before the rung stores another value in it, and the copy after."""
    shown = Int("Shown")
    with Program(strict=False) as program:
        with rung(M == 0, Go):
            copy(Mode, M)
            copy(M, shown)
            copy(0, M)
    plc = _run(program, {"Go": True, "Mode": 3}, {}, {"Mode": 5})
    rung_ = plc.cause(shown).to_dict()["rungs"][0]
    assert rung_["crumbs"]["M"] == {"scan": None, "kind": "same"}
    later = {each["tag"]: each["crumb"] for each in rung_["reads"] if "crumb" in each}
    assert later == {"M": {"scan": None, "kind": "changed"}}
