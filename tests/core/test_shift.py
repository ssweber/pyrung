"""Tests for shift instruction and chaining API."""

import pytest

from pyrung.core import Block, Bool, Int, Program, SystemState, TagType, latch, rung, shift
from tests.conftest import evaluate_program


class TestShiftInstruction:
    """Behavior tests for shift register runtime semantics."""

    def test_rising_edge_only(self, runner_factory):
        """Shift occurs only on clock OFF->ON transitions."""
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program() as logic:
            with rung(Data):
                shift(C.select(1, 3)).clock(Clock).reset(Reset)

        runner = runner_factory(logic)
        runner.patch(
            {"Data": True, "Clock": False, "Reset": False, "C1": True, "C2": False, "C3": False}
        )
        runner.step()
        assert runner.current_state.tags["C1"] is True
        assert runner.current_state.tags["C2"] is False
        assert runner.current_state.tags["C3"] is False

        # Rising edge: shift once.
        runner.patch({"Clock": True})
        runner.step()
        assert runner.current_state.tags["C1"] is True
        assert runner.current_state.tags["C2"] is True
        assert runner.current_state.tags["C3"] is False

        # Still high: no additional shift.
        runner.step()
        assert runner.current_state.tags["C1"] is True
        assert runner.current_state.tags["C2"] is True
        assert runner.current_state.tags["C3"] is False

        # Falling edge: no shift.
        runner.patch({"Clock": False})
        runner.step()
        assert runner.current_state.tags["C1"] is True
        assert runner.current_state.tags["C2"] is True
        assert runner.current_state.tags["C3"] is False

    def test_clock_reads_at_box_entry(self, runner_factory):
        """clock() reads at box entry, so a clock latched on the wire above shifts this scan."""
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program() as logic:
            with rung(Data):
                latch(Clock)
            with rung(Data).continued():
                shift(C.select(1, 3)).clock(Clock).reset(Reset)

        runner = runner_factory(logic)
        runner.patch(
            {"Data": True, "Clock": False, "Reset": False, "C1": False, "C2": False, "C3": False}
        )

        runner.step()
        assert runner.current_state.tags["Clock"] is True
        assert runner.current_state.tags["C1"] is True

    def test_reset_clears_full_range(self):
        """Reset condition clears every bit in the selected range."""
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program() as logic:
            with rung(Data):
                shift(C.select(2, 7)).clock(Clock).reset(Reset)

        state = SystemState().with_tags(
            {
                "Data": True,
                "Clock": False,
                "Reset": True,
                "C2": True,
                "C3": True,
                "C4": True,
                "C5": True,
                "C6": True,
                "C7": True,
            }
        )
        new_state = evaluate_program(logic, state)
        for name in ("C2", "C3", "C4", "C5", "C6", "C7"):
            assert new_state.tags[name] is False

    def test_reset_overwrites_on_simultaneous_clock_edge(self, runner_factory):
        """Reset dominates outputs when reset and clock edge happen together."""
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program() as logic:
            with rung(Data):
                shift(C.select(1, 3)).clock(Clock).reset(Reset)

        runner = runner_factory(logic)
        runner.patch(
            {"Data": True, "Clock": False, "Reset": False, "C1": False, "C2": True, "C3": True}
        )
        runner.step()

        # Rising edge with reset active.
        runner.patch({"Clock": True, "Reset": True})
        runner.step()
        assert runner.current_state.tags["C1"] is False
        assert runner.current_state.tags["C2"] is False
        assert runner.current_state.tags["C3"] is False

    def test_direction_forward_low_to_high(self, runner_factory):
        """shift(C.select(...)) moves data from lower addresses to higher addresses."""
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program() as logic:
            with rung(Data):
                shift(C.select(2, 7)).clock(Clock).reset(Reset)

        runner = runner_factory(logic)
        runner.patch({"Data": False, "Clock": False, "Reset": False, "C2": True, "C7": False})
        runner.step()
        runner.patch({"Clock": True})
        runner.step()

        assert runner.current_state.tags["C2"] is False
        assert runner.current_state.tags["C3"] is True

    def test_direction_reverse_high_to_low(self, runner_factory):
        """shift(C.select(...).reverse()) moves data from higher to lower addresses."""
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program() as logic:
            with rung(Data):
                shift(C.select(2, 7).reverse()).clock(Clock).reset(Reset)

        runner = runner_factory(logic)
        runner.patch({"Data": False, "Clock": False, "Reset": False, "C2": False, "C7": True})
        runner.step()
        runner.patch({"Clock": True})
        runner.step()

        assert runner.current_state.tags["C7"] is False
        assert runner.current_state.tags["C6"] is True

    def test_rung_true_shifts_in_true(self, runner_factory):
        """When rung condition is true, shifted-in data bit is true."""
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program() as logic:
            with rung(Data):
                shift(C.select(1, 3)).clock(Clock).reset(Reset)

        runner = runner_factory(logic)
        runner.patch(
            {"Data": True, "Clock": False, "Reset": False, "C1": False, "C2": False, "C3": False}
        )
        runner.step()
        runner.patch({"Clock": True})
        runner.step()

        assert runner.current_state.tags["C1"] is True

    def test_rung_false_shifts_in_false(self, runner_factory):
        """Terminal execution still shifts on clock edge even when rung is false."""
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program() as logic:
            with rung(Data):
                shift(C.select(1, 3)).clock(Clock).reset(Reset)

        runner = runner_factory(logic)
        runner.patch(
            {"Data": False, "Clock": False, "Reset": False, "C1": True, "C2": True, "C3": False}
        )
        runner.step()
        runner.patch({"Clock": True})
        runner.step()

        assert runner.current_state.tags["C1"] is False
        assert runner.current_state.tags["C2"] is True
        assert runner.current_state.tags["C3"] is True

    def test_int_mapped_onto_a_bool_slot_shifts_like_its_neighbours(self, runner_factory):
        """An Int mapped onto a slot of a Bool block takes the shifted bit as a Bool slot does.

        Both runners store the same values.
        """
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        Cb = Block("Cb", TagType.BOOL, 1, 8)
        Int("Stray").map_to(Cb[2])

        with Program(strict=False) as logic:
            with rung(Data):
                shift(Cb.select(1, 4)).clock(Clock).reset(Reset)

        # PLC puts an unwritten Stray into its state, and CompiledPLC does not. The start
        # state holds all four slots, so the two states match before the shift writes them.
        start = SystemState().with_tags({"Cb1": False, "Stray": 0, "Cb3": False, "Cb4": False})
        runner = runner_factory(logic, initial_state=start)
        seen = []
        for data, clock in ((True, False), (True, True), (False, False), (False, True)):
            runner.patch({"Data": data, "Clock": clock, "Reset": False})
            runner.step()
            tags = runner.current_state.tags
            seen.append(tuple(tags[name] for name in ("Cb1", "Stray", "Cb3", "Cb4")))

        assert seen == [
            (False, 0, False, False),
            (True, False, False, False),
            (True, False, False, False),
            (False, True, False, False),
        ]

    def test_non_bool_range_is_refused_at_build(self):
        """Shift requires a Bool range, and the program refuses another when it is built."""
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        DS = Block("DS", TagType.INT, 1, 100)

        with Program():
            with rung(Data):
                with pytest.raises(TypeError, match="of Int tags as bit_range"):
                    shift(DS.select(1, 3)).clock(Clock).reset(Reset)

    def test_indirect_reversed_bounds_sets_sc44_and_writes_nothing(self):
        """A start past the end is an address error, as it is for fill()."""
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        Start = Int("Start")
        End = Int("End")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program() as logic:
            with rung(Data):
                shift(C.select(Start, End)).clock(Clock).reset(Reset)

        state = SystemState().with_tags(
            {"Data": True, "Clock": True, "Reset": False, "Start": 8, "End": 2}
        )
        new_state = evaluate_program(logic, state)
        assert new_state.tags["fault.address_error"] is True
        assert new_state.tags.get("C2", False) is False

    def test_indirect_range_in_a_gap_shifts_nothing(self):
        """A sparse block's gap holds no tags, so the shift writes nothing and sets no flag."""
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        Start = Int("Start")
        End = Int("End")
        X = Block("X", TagType.BOOL, 1, 816, valid_ranges=((1, 16), (21, 36)))

        with Program() as logic:
            with rung(Data):
                shift(X.select(Start, End)).clock(Clock).reset(Reset)

        state = SystemState().with_tags(
            {"Data": True, "Clock": True, "Reset": False, "Start": 17, "End": 20}
        )
        new_state = evaluate_program(logic, state)
        assert new_state.tags.get("fault.address_error", False) is False
        assert new_state.tags.get("X21", False) is False


class TestShiftBuilder:
    """Builder API tests for shift().clock().reset()."""

    def test_clock_then_reset_adds_and_executes(self):
        Data = Bool("Data")
        Clock = Bool("Clock")
        Reset = Bool("Reset")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program() as logic:
            with rung(Data):
                shift(C.select(1, 3)).clock(Clock).reset(Reset)

        state = SystemState().with_tags({"Data": True, "Clock": True, "Reset": False, "C1": False})
        new_state = evaluate_program(logic, state)
        assert new_state.tags["C1"] is True

    def test_reset_before_clock_raises(self):
        Data = Bool("Data")
        Reset = Bool("Reset")
        C = Block("C", TagType.BOOL, 1, 100)

        with pytest.raises(RuntimeError, match="clock"):
            with Program():
                with rung(Data):
                    shift(C.select(1, 3)).reset(Reset)

    def test_shift_builder_requires_clock_then_reset_chain_completion(self):
        Data = Bool("Data")
        Clock = Bool("Clock")
        C = Block("C", TagType.BOOL, 1, 100)

        with pytest.raises(
            RuntimeError, match="shift\\(\\.\\.\\.\\)\\.clock\\(\\.\\.\\.\\)\\.reset"
        ):
            with Program():
                with rung(Data):
                    shift(C.select(1, 3)).clock(Clock)

    def test_clock_rejects_int_tag_condition(self):
        Data = Bool("Data")
        ClockValue = Int("ClockValue")
        Reset = Bool("Reset")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program():
            with rung(Data):
                with pytest.raises(TypeError, match="so it cannot be a condition by itself"):
                    shift(C.select(1, 3)).clock(ClockValue).reset(Reset)

    def test_reset_rejects_int_tag_condition(self):
        Data = Bool("Data")
        Clock = Bool("Clock")
        ResetValue = Int("ResetValue")
        C = Block("C", TagType.BOOL, 1, 100)

        with Program():
            with rung(Data):
                with pytest.raises(TypeError, match="so it cannot be a condition by itself"):
                    shift(C.select(1, 3)).clock(Clock).reset(ResetValue)
