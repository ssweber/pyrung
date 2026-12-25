"""how() answers: a plan, a proof or a stop with a reason, never a Python error from inside."""

from __future__ import annotations

from typing import Any

import pytest

from examples.learn import assignment
from examples.packml_bench import S as PackmlStates
from examples.packml_bench import StateCurrent
from examples.packml_bench import logic as packml
from pyrung import (
    PLC,
    And,
    Block,
    Bool,
    Int,
    Or,
    Program,
    TagType,
    Timer,
    copy,
    fill,
    latch,
    math,
    on_delay,
    out,
    rung,
    system,
)
from pyrung.core.analysis.graph import PlanStatus
from pyrung.core.analysis.pilot.api import pilot_events
from tests.fixtures import pilot_bootstrap_guard_overwrite as guard

BOUND: dict[str, Any] = {"wall_clock_s": 30.0, "max_scans": 3000}


def test_a_scan_already_past_the_entry_stops_with_a_reason() -> None:
    """Scan 0 gives the target and the next scan overwrites it, so the state must be cleared."""
    plc = PLC(guard.logic, dt=0.01)
    plc.step()

    plan = plc.how(guard.SequenceState == guard.TARGET, **BOUND)

    assert plan.status is PlanStatus.STOPPED
    assert (plan.reason or "").startswith("how() found no next step that makes progress")
    assert plan.restart.clear == {guard.SequenceState.name: 0}


def test_the_same_entry_from_cold_still_reaches() -> None:
    plan = PLC(guard.logic, dt=0.01).how(guard.SequenceState == guard.TARGET, **BOUND)
    assert plan.status is PlanStatus.REACHED, plan.reason


@pytest.mark.parametrize("warm", [0, 1, 2])
def test_assignment_warmed_reaches(warm: int) -> None:
    """Two warm scans once raised TheoryInvariantError here."""
    plc = PLC(assignment.logic, dt=0.01)
    for _ in range(warm):
        plc.step()
    plan = plc.how(assignment.CycleCount == 5, **BOUND)
    assert plan.status is PlanStatus.REACHED, plan.reason


class TestArithmeticInARung:
    def _program(self) -> tuple[Program, Any, Any, Any]:
        watch = Timer("Watch")
        limit = Int("Limit", default=20)
        enable = Bool("Enable", external=True)
        hit = Bool("Hit")
        with Program(strict=False) as program:
            with rung(enable):
                on_delay(watch, 1000)
            with rung(watch.Acc + 1 >= limit):
                latch(hit)
        return program, hit, watch, enable

    def test_a_guard_with_arithmetic_is_no_unsupported_construct(self) -> None:
        program, hit, _watch, _enable = self._program()
        plan = PLC(program, dt=0.01).how(hit, **BOUND)
        assert plan.status is PlanStatus.REACHED, plan.reason
        assert plan.fork is not None
        assert plan.fork.state.tags[hit.name]

    @pytest.mark.parametrize("form", ["ge", "eq"])
    def test_a_tag_compared_with_arithmetic(self, form: str) -> None:
        """``Acc == Limit + 10`` once raised a TypeError from inside how()."""
        watch = Timer("Watch")
        limit = Int("Limit", default=20)
        hit = Bool("Hit")
        with Program(strict=False) as program:
            with rung(Bool("Enable", external=True)):
                on_delay(watch, 1000)
            with rung(watch.Acc >= limit + 1 if form == "ge" else watch.Acc == limit + 10):
                latch(hit)
        plan = PLC(program, dt=0.01).how(hit, **BOUND)
        assert plan.status is PlanStatus.REACHED, plan.reason

    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="how() has no lever that sets Lvl to the value Tb[P] reads, so it stops",
    )
    def test_a_tag_compared_with_a_pointer_element(self) -> None:
        """``Lvl == Tb[P]`` once raised a TypeError from inside how()."""
        level = Int("Lvl", external=True, min=0, max=20)
        table = Block("Tb", TagType.INT, 1, 3)
        hit = Bool("Hit")
        with Program(strict=False) as program:
            with rung(Bool("Ld", external=True)):
                copy(7, table[2])
            with rung(level == table[Int("P", external=True, min=1, max=3)], level > 5):
                latch(hit)
        plan = PLC(program, dt=0.01).how(hit, **BOUND)
        assert plan.status is PlanStatus.REACHED, plan.reason

    @pytest.mark.parametrize(("entry", "status"), [(9, "REACHED"), (5, "STOPPED")])
    def test_an_avoid_compared_with_a_pointer_element(self, entry: int, status: str) -> None:
        """Start copies 5 into Lvl, so only a Tb1 of 5 puts the route in ``Lvl == Tb[P]``.

        That avoid once tripped on every state, so how() stopped for either Tb1.
        """
        level, pointer = Int("Lvl"), Int("P", default=1)
        table = Block("Tb", TagType.INT, 1, 3)
        hit = Bool("Hit")
        with Program(strict=False) as program:
            with rung(Bool("Dummy")):
                copy(table[pointer], Int("Sink"))
            with rung(Bool("Start", external=True)):
                copy(5, level)
            with rung(level == 5):
                latch(hit)
        plc = PLC(program, dt=0.01)
        plc.patch({"Tb1": entry, "P": 1})
        plc.step()
        plan = plc.how(hit, avoid=level == table[pointer], **BOUND)
        assert plan.status is PlanStatus[status], plan.reason

    def test_a_tag_not_equal_to_arithmetic(self) -> None:
        """``A != B + 2`` beside ``A == B + 2`` once raised a TypeError from inside how()."""
        left, right = (
            Int("EA", external=True, min=0, max=10),
            Int("EB", external=True, min=0, max=10),
        )
        hit = Bool("Hit")
        with Program(strict=False) as program:
            with rung(left == right + 2):
                out(Bool("Two"))
            with rung(left != right + 2, Bool("Go", external=True)):
                latch(hit)
        plan = PLC(program, dt=0.01).how(hit, **BOUND)
        assert plan.status is PlanStatus.REACHED, plan.reason

    def test_a_writer_whose_guard_reads_a_tag_through_arithmetic_is_not_dead(self) -> None:
        """No Lvl value satisfies ``Lvl == Sp + 2`` while Sp is 30.

        SetSp copies 1 into Sp, and Lvl 3 then satisfies it.

        Reading Sp at its value now once judged the latch's guard dead, and how() stopped.
        """
        level = Int("Lvl", external=True, min=0, max=5)
        setpoint = Int("Sp", default=30)
        hit = Bool("Hit")
        with Program(strict=False) as program:
            with rung(Bool("SetSp", external=True)):
                copy(1, setpoint)
            with rung(level == setpoint + 2):
                latch(hit)
        plan = PLC(program, dt=0.01).how(hit, **BOUND)
        assert plan.status is PlanStatus.REACHED, plan.reason

    def test_a_goal_holding_arithmetic_twice_keeps_one(self) -> None:
        """Merging goals once hashed each value, and an expression has no hash."""
        from pyrung.core.analysis.pilot.navigation_contracts import TargetSpec

        arithmetic = TargetSpec("A", Int("B") + 2)
        merged = TargetSpec.conjunction((arithmetic, TargetSpec("C", 3), arithmetic))
        assert [member.tag for member in merged.members] == ["A", "C"]

    def test_packml_with_an_avoid_on_a_state_it_starts_in(self) -> None:
        plc = PLC(packml, dt=0.01)
        plan = plc.how(
            StateCurrent == PackmlStates.COMPLETED.default,
            avoid=lambda state: state[StateCurrent.name] == 0,
            **BOUND,
        )
        assert plan.status is PlanStatus.REACHED, plan.reason


class TestTargetForms:
    def _program(self) -> tuple[Program, Any, Any, Any]:
        watch = Timer("Watch")
        enable = Bool("Enable", external=True)
        other = Bool("Other", external=True)
        hit = Bool("Hit")
        with Program(strict=False) as program:
            with rung(enable):
                on_delay(watch, 100)
            with rung(watch.Done, other):
                latch(hit)
        return program, watch, other, hit

    def test_a_tag_operand_no_rung_uses_is_a_clear_error(self) -> None:
        """Its value could be a default, a force or a patch, so no literal can stand in for it."""
        program, watch, _other, _hit = self._program()
        setpoint = Int("Sp", default=500)
        with pytest.raises(ValueError, match="compared with Sp, and no rung uses that tag"):
            PLC(program, dt=0.01).how(watch.Acc >= setpoint, **BOUND)

    def test_a_tag_operand_no_rung_uses_in_the_event_stream(self) -> None:
        program, watch, _other, _hit = self._program()
        setpoint = Int("Sp", default=500)
        with pytest.raises(ValueError, match="compared with Sp, and no rung uses that tag"):
            list(pilot_events(PLC(program, dt=0.01), watch.Acc >= setpoint, max_scans=3000))

    def test_a_tag_operand_a_rung_reads_is_judged_live(self) -> None:
        watch = Timer("Watch")
        setpoint = Int("Sp", default=500)
        enable, hit = Bool("Enable", external=True), Bool("Hit")
        with Program(strict=False) as program:
            with rung(enable):
                on_delay(watch, 2000)
            with rung(watch.Acc >= setpoint):
                latch(hit)
        plan = PLC(program, dt=0.01).how(watch.Acc >= setpoint, **BOUND)
        if plan.status is PlanStatus.REACHED:
            assert plan.fork is not None
            assert plan.fork.state.tags[watch.Acc.name] >= 500
        else:
            assert plan.status is PlanStatus.STOPPED, plan.reason

    def test_arithmetic_in_the_target_is_a_clear_error(self) -> None:
        program, watch, _other, _hit = self._program()
        limit = Int("Limit", default=5)
        with pytest.raises(ValueError, match="compared with arithmetic"):
            PLC(program, dt=0.01).how(watch.Acc >= limit + 1, **BOUND)

    def test_an_equal_target_with_arithmetic_is_a_clear_error(self) -> None:
        program, watch, _other, _hit = self._program()
        limit = Int("Limit", default=5)
        with pytest.raises(ValueError, match="compared with arithmetic"):
            PLC(program, dt=0.01).how(watch.Acc == limit + 1, **BOUND)

    @pytest.mark.parametrize("offset", [0, 1])
    def test_an_equal_target_with_a_pointer_element_is_a_clear_error(self, offset: int) -> None:
        """``Held == Tb[P + 1]`` once raised a TypeError from inside how()."""
        held = Int("Held")
        table = Block("Tb", TagType.INT, 1, 3)
        entry = Int("P", external=True, min=1, max=2)
        with Program(strict=False) as program:
            with rung(Bool("Grab", external=True)):
                copy(Int("Lvl", external=True, min=0, max=20), held)
        element = table[entry + 1] if offset else table[entry]
        with pytest.raises(ValueError, match="compared with a pointer element"):
            PLC(program, dt=0.01).how(held == element, **BOUND)

    def test_and_is_several_targets(self) -> None:
        program, watch, _other, hit = self._program()
        plan = PLC(program, dt=0.01).how(And(hit, watch.Done), **BOUND)
        assert plan.status is PlanStatus.REACHED, plan.reason
        assert plan.fork is not None
        assert plan.fork.state.tags[hit.name] and plan.fork.state.tags[watch.Done.name]

    def test_a_normally_closed_member_of_and(self) -> None:
        program, watch, other, hit = self._program()
        plan = PLC(program, dt=0.01).how(And(hit, ~other), **BOUND)
        assert plan.status is PlanStatus.REACHED, plan.reason
        assert plan.fork is not None
        assert plan.fork.state.tags[hit.name] and not plan.fork.state.tags[other.name]

    def test_a_goal_member_no_rung_uses_holds_at_its_default(self) -> None:
        program, _watch, other, hit = self._program()
        absent = Bool("Absent")
        plan = PLC(program, dt=0.01).how(And(hit, ~absent, other), **BOUND)
        assert plan.status is PlanStatus.REACHED, plan.reason

    def test_a_goal_member_no_rung_uses_never_moves(self) -> None:
        program, _watch, _other, hit = self._program()
        plan = PLC(program, dt=0.01).how(hit, Bool("Absent"), **BOUND)
        assert plan.status is PlanStatus.STOPPED, plan.reason

    def test_a_goal_member_no_rung_uses_at_a_default_of_on(self) -> None:
        program, _watch, _other, hit = self._program()
        absent = Bool("Absent", default=True)
        assert PLC(program, dt=0.01).how(hit, ~absent, **BOUND).status is PlanStatus.STOPPED

    def test_a_relational_goal_on_a_tag_no_rung_uses(self) -> None:
        program, _watch, _other, _hit = self._program()
        plan = PLC(program, dt=0.01).how(Int("AbsentCount") >= 5, **BOUND)
        assert plan.status is PlanStatus.STOPPED, plan.reason

    def test_a_system_bit_in_a_goal_is_no_unused_tag(self) -> None:
        program, _watch, other, hit = self._program()
        plan = PLC(program, dt=0.01).how(hit, other, system.sys.always_on, **BOUND)
        assert plan.status is PlanStatus.STOPPED
        assert "no rung uses" not in (plan.reason or "")

    def test_or_is_a_clear_error(self) -> None:
        program, watch, _other, hit = self._program()
        with pytest.raises(ValueError, match="does not accept an either-or target"):
            PLC(program, dt=0.01).how(Or(hit, watch.Done), **BOUND)


class TestGoalsOnSlotsARangeWrites:
    """A slot first named by the goal is written through a range or pointer: rungs do use it."""

    def _reach(self, write: Any, goal: Any) -> PlanStatus:
        go, done = Bool("Go", external=True), Bool("X")
        with Program(strict=False) as program:
            with rung(go):
                write()
                latch(done)
        return PLC(program, dt=0.01).how(*goal(done), **BOUND).status

    def test_fill(self) -> None:
        bank = Block("B", TagType.INT, 1, 5)
        status = self._reach(lambda: fill(7, bank.select(1, 3)), lambda done: (bank[2] == 7, done))
        assert status is PlanStatus.REACHED

    def test_a_pointer(self) -> None:
        bank = Block("B", TagType.INT, 1, 5)
        index = Int("Idx", external=True, default=2)
        status = self._reach(lambda: copy(7, bank[index]), lambda done: (bank[2] == 7, done))
        assert status is PlanStatus.REACHED

    def test_a_pointer_range(self) -> None:
        bank = Block("B", TagType.INT, 1, 5)
        index = Int("Idx", external=True, default=2)
        status = self._reach(
            lambda: fill(7, bank.select(index, index + 1)), lambda done: (bank[2] == 7, done)
        )
        assert status is PlanStatus.REACHED

    def test_a_relation_on_a_slot_says_no_false_reason(self) -> None:
        go, done = Bool("Go", external=True), Bool("X")
        bank = Block("B", TagType.INT, 1, 5)
        with Program(strict=False) as program:
            with rung(go):
                fill(7, bank.select(1, 3))
                latch(done)
        plan = PLC(program, dt=0.01).how(bank[3] >= 5, **BOUND)
        assert "no rung uses" not in (plan.reason or "")


class TestAnOperandNoRungHasGiven:
    """A goal compared with a tag no rung has given a value gets an answer, not a TypeError."""

    def test_a_system_tag_no_scan_has_written(self) -> None:
        go, count = Bool("Go", external=True), Int("Count")
        with Program(strict=False) as program:
            with rung(go):
                math(count + 1, count)
            with rung(go):
                copy(7, system.rtc.new_second)
        plc = PLC(program, dt=0.01)
        plc.step()
        assert system.rtc.new_second.name not in plc.state.tags

        plan = plc.how(count > system.rtc.new_second, **BOUND)

        assert plan.status is PlanStatus.REACHED, plan.reason
        tags = plan.replay().state.tags
        assert tags["Count"] > tags[system.rtc.new_second.name] == 7

    @pytest.mark.parametrize("given", ["patch", "force"])
    def test_a_tag_only_a_patch_or_force_by_name_gives(self, given: str) -> None:
        go, count = Bool("Go", external=True), Int("Count")
        with Program(strict=False) as program:
            with rung(go):
                math(count + 1, count)
        plc = PLC(program, dt=0.01)
        plc.step()
        if given == "patch":
            plc._input_overrides.patch({"Lim": 5})
        else:
            plc._input_overrides.add_force("Lim", 5)
        plc.step()

        plan = plc.how(count > Int("Lim"), **BOUND)

        assert plan.status is PlanStatus.REACHED, plan.reason
        assert plan.replay().state.tags["Count"] > 5

    @pytest.mark.parametrize("given", ["patch", "force"])
    def test_a_restart_drops_a_tag_only_a_patch_or_force_by_name_gives(self, given: str) -> None:
        """A latch blocks the goal until STOP -> RUN, and the restart drops Lim."""
        go, trip = Bool("Go", external=True), Bool("Trip", external=True)
        stuck, count, limit = Bool("Stuck"), Int("Count"), Int("Lim")
        with Program(strict=False) as program:
            with rung(trip):
                latch(stuck)
            with rung(go, ~stuck):
                math(count + 1, count)
        plc = PLC(program, dt=0.01)
        plc.patch({"Trip": True})
        plc.step()
        plc.patch({"Trip": False})
        plc.step()
        if given == "patch":
            plc._input_overrides.patch({"Lim": 5})
        else:
            plc._input_overrides.add_force("Lim", 5)
        plc.step()

        by_hand = plc.fork()
        by_hand.stop()
        by_hand.start()
        by_hand.patch({"Go": True})
        by_hand.step()
        assert "Lim" not in by_hand.state.tags
        scans = by_hand.state.scan_id
        by_hand.run_until(count > limit, max_cycles=5)
        assert by_hand.state.scan_id - scans < 5  # Stepping reads the goal as holding.

        plan = plc.how(count > limit, **BOUND)

        assert plan.status is PlanStatus.REACHED, plan.reason
        assert plan.restart is not None


class TestOpaqueAvoids:
    def _program(self) -> tuple[Program, Any, Any]:
        bank = Block("Bank", TagType.INT, 1, 3)
        index = Int("Idx", external=True, default=1)
        go = Bool("Go", external=True)
        done = Bool("Done")
        with Program(strict=False) as program:
            with rung(go):
                copy(5, bank[index])
                latch(done)
        return program, done, bank[index]

    def test_a_pointer_avoid_the_route_stays_clear_of(self) -> None:
        program, done, slot = self._program()
        plan = PLC(program, dt=0.01).how(done, avoid=slot >= 9000, **BOUND)
        assert plan.status is PlanStatus.REACHED, plan.reason

    def test_a_pointer_avoid_the_route_trips(self) -> None:
        program, done, slot = self._program()
        plan = PLC(program, dt=0.01).how(done, avoid=slot == 5, **BOUND)
        assert plan.status is not PlanStatus.REACHED, plan.reason


class TestOpaqueAvoidGoesTrueMidCoast:
    """The violation comes and goes while a timer runs, with no input moving."""

    def _program(self) -> tuple[Program, Any, Any, Any, Any]:
        timer = Timer("T")
        bank = Block("B", TagType.INT, 1, 3)
        plain = Int("A")
        index = Int("Idx", external=True, default=1)
        run, hit = Bool("Run", external=True), Bool("Hit")
        with Program(strict=False) as program:
            with rung(run):
                on_delay(timer, 2000)
            with rung(timer.Acc >= 500, timer.Acc < 600):
                copy(9, bank[1])
                copy(9, plain)
            with rung(timer.Acc >= 600):
                copy(0, bank[1])
                copy(0, plain)
            with rung(timer.Done):
                latch(hit)
        return program, hit, bank, plain, index

    def test_the_route_reaches_without_the_avoid(self) -> None:
        program, hit, *_ = self._program()
        assert PLC(program, dt=0.01).how(hit, **BOUND).status is PlanStatus.REACHED

    @pytest.mark.parametrize(
        "avoid",
        [
            lambda bank, plain, index: bank[index] >= 5,
            lambda bank, plain, index: plain + 1 >= 6,
            lambda bank, plain, index: Or(bank[index] >= 5, plain == -1),
        ],
        ids=["pointer", "expression", "pointer in an or"],
    )
    def test_it_is_seen(self, avoid: Any) -> None:
        program, hit, bank, plain, index = self._program()
        plan = PLC(program, dt=0.01).how(hit, avoid=avoid(bank, plain, index), **BOUND)
        assert plan.status is not PlanStatus.REACHED, plan.reason

    @pytest.mark.parametrize(
        ("avoid", "said"),
        [
            (lambda bank, plain, index: bank[index] >= 5, "B[Idx] >= 5"),
            (lambda bank, plain, index: plain + 1 >= 6, "(A + 1) >= 6"),
        ],
        ids=["pointer", "expression"],
    )
    def test_the_reason_names_it(self, avoid: Any, said: str) -> None:
        program, hit, bank, plain, index = self._program()
        plan = PLC(program, dt=0.01).how(hit, avoid=avoid(bank, plain, index), **BOUND)
        assert said in (plan.reason or ""), plan.reason
