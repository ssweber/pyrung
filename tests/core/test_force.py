"""Tests for PLC force() debug overrides."""

from __future__ import annotations

import pytest

from pyrung.core import PLC, Bool, Int, Program, out, rise, rung, system


class _SetTagRung:
    def __init__(self, name: str, value: bool | int | float | str) -> None:
        self._name = name
        self._value = value

    def evaluate(self, ctx) -> None:  # noqa: ANN001
        ctx.set_tag(self._name, self._value)


class _MidCycleWriteProbeRung:
    """Checks that logic sees writes it made in the same scan."""

    def evaluate(self, ctx) -> None:  # noqa: ANN001
        ctx.set_tag("Signal", False)
        ctx.set_tag("SawOwnWrite", ctx.get_tag("Signal"))


def _empty_program() -> Program:
    with Program(strict=False) as logic:
        pass
    return logic


class TestPLCForce:
    def test_add_force_persists_across_scans(self, runner_factory):
        runner = runner_factory(_empty_program())
        runner.force(Bool("Button"), True)

        runner.patch({"Button": False})
        runner.step()
        assert runner.current_state.tags["Button"] is True

        runner.patch({"Button": False})
        runner.step()
        assert runner.current_state.tags["Button"] is True

    def test_add_force_accepts_tag_object(self, runner_factory):
        button = Bool("Button")
        runner = runner_factory(_empty_program())

        runner.force(button, True)
        runner.step()

        assert runner.current_state.tags["Button"] is True

    @pytest.mark.parametrize(
        ("point", "says"),
        [
            (system.sys.always_on, "read-only system point. You cannot write it"),
            (system.rtc.new_second, "system tag. You cannot force it. Patch it instead"),
            (system.rtc.apply_date, "system tag. You cannot force it. Patch it instead"),
            (system.sys.cmd_mode_stop, "system tag. You cannot force it. Patch it instead"),
        ],
    )
    def test_add_force_rejects_every_system_point(self, runner_factory, point, says):
        runner = runner_factory(_empty_program())

        with pytest.raises(ValueError, match=says):
            runner.force(point, True)
        with pytest.raises(ValueError, match=says), runner.forced({point: True}):
            pass
        assert dict(runner.forces) == {}

    def test_a_writable_system_point_still_takes_a_patch(self, runner_factory):
        runner = runner_factory(_empty_program())

        runner.patch({system.rtc.new_second: 5})
        runner.step()

        assert runner.current_state.tags["rtc.new_second"] == 5

    def test_remove_force(self, runner_factory):
        runner = runner_factory(_empty_program())
        runner.force(Bool("Light"), True)

        runner.unforce("Light")
        runner.patch({"Light": False})
        runner.step()

        assert runner.current_state.tags["Light"] is False

    def test_remove_force_accepts_tag_object(self, runner_factory):
        light = Bool("Light")
        runner = runner_factory(_empty_program())
        runner.force(light, True)

        runner.unforce(light)
        runner.patch({"Light": False})
        runner.step()

        assert runner.current_state.tags["Light"] is False

    def test_remove_force_nonexistent_raises(self, runner_factory):
        runner = runner_factory(_empty_program())

        with pytest.raises(KeyError):
            runner.unforce("Missing")

    def test_clear_forces(self, runner_factory):
        runner = runner_factory(_empty_program())
        runner.force(Bool("A"), True)
        runner.force(Bool("B"), False)

        runner.clear_forces()
        runner.patch({"A": False, "B": True})
        runner.step()

        assert dict(runner.forces) == {}
        assert runner.current_state.tags["A"] is False
        assert runner.current_state.tags["B"] is True

    def test_force_overwrites_patch(self, runner_factory):
        runner = runner_factory(_empty_program())
        runner.force(Bool("A"), True)

        runner.patch({"A": False})
        runner.step()

        assert runner.current_state.tags["A"] is True

    def test_force_reasserts_after_logic(self):
        runner = PLC(logic=[_SetTagRung("A", False)])
        runner.force(Bool("A"), True)

        runner.step()

        assert runner.current_state.tags["A"] is True

    def test_a_read_after_a_write_to_a_forced_tag_sees_the_force(self):
        runner = PLC(logic=[_MidCycleWriteProbeRung()])
        runner.force(Bool("Signal"), True)

        runner.step()

        assert runner.current_state.tags["Signal"] is True
        assert runner.current_state.tags["SawOwnWrite"] is True

    def test_force_context_manager_temporary(self, runner_factory):
        runner = runner_factory(_empty_program())

        with runner.forced({Bool("A"): True}):
            runner.step()
            assert runner.current_state.tags["A"] is True
            assert dict(runner.forces) == {"A": True}

        runner.patch({"A": False})
        runner.step()

        assert dict(runner.forces) == {}
        assert runner.current_state.tags["A"] is False

    def test_force_context_manager_accepts_tag_keys(self, runner_factory):
        a = Bool("A")
        runner = runner_factory(_empty_program())

        with runner.forced({a: True}):
            runner.step()
            assert runner.current_state.tags["A"] is True
            assert dict(runner.forces) == {"A": True}

        runner.patch({"A": False})
        runner.step()

        assert dict(runner.forces) == {}
        assert runner.current_state.tags["A"] is False

    def test_force_context_manager_nested(self, runner_factory):
        runner = runner_factory(_empty_program())
        runner.force(Bool("Outer"), True)

        with runner.forced({Bool("Outer"): False, Bool("Mid"): True}):
            assert dict(runner.forces) == {"Outer": False, "Mid": True}
            with runner.forced({Bool("Mid"): False, Bool("Inner"): True}):
                assert dict(runner.forces) == {"Outer": False, "Mid": False, "Inner": True}
            assert dict(runner.forces) == {"Outer": False, "Mid": True}

        assert dict(runner.forces) == {"Outer": True}

    def test_force_context_manager_exception_safe(self, runner_factory):
        runner = runner_factory(_empty_program())
        runner.force(Bool("Baseline"), True)

        with pytest.raises(RuntimeError, match="boom"):
            with runner.forced({Bool("Temp"): True}):
                raise RuntimeError("boom")

        assert dict(runner.forces) == {"Baseline": True}

    def test_forces_property_readonly(self, runner_factory):
        runner = runner_factory(_empty_program())
        runner.force(Bool("A"), True)

        active_forces = runner.forces
        assert dict(active_forces) == {"A": True}

        with pytest.raises(TypeError):
            active_forces["A"] = False

    def test_force_and_edge_detection(self, runner_factory):
        button = Bool("Button")
        pulse = Bool("Pulse")
        with Program() as logic:
            with rung(rise(button)):
                out(pulse)

        runner = runner_factory(logic)
        runner.force(button, True)

        runner.step()
        assert runner.current_state.tags["Pulse"] is True

        runner.step()
        assert runner.current_state.tags["Pulse"] is False

    def test_force_multiple_tags(self, runner_factory):
        runner = runner_factory(_empty_program())
        runner.force(Bool("A"), True)
        runner.force(Int("Count"), 42)

        runner.step()

        assert runner.current_state.tags["A"] is True
        assert runner.current_state.tags["Count"] == 42

    def test_peek_live_reflects_force(self):
        count = Int("Count")
        runner = PLC(logic=[])
        runner.force(count, 7)

        with runner:
            assert count.value == 7


def test_a_fork_starts_without_the_forces_and_patches_of_its_parent() -> None:
    go, hit, other = Bool("Go"), Bool("Hit"), Bool("Other")
    with Program(strict=False) as logic:
        with rung(go):
            out(hit)
    plc = PLC(logic, dt=0.01)
    plc.force("Go", False)
    plc.patch({other: True})

    fork = plc.fork()

    assert dict(fork.forces) == {}
    assert fork._pending_patches == {}
