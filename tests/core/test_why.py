"""Tests for why() causal chain analysis (snapshot-only backward walk).

Uses the same worked example as test_causal_chain.py but operates on a
frozen snapshot instead of recorded history.  Validates the three branches
(stateless, stateful-cleared, reset path) and multi-tag merging.
"""

from __future__ import annotations

from pyrung.core import (
    PLC,
    And,
    Block,
    Bool,
    Char,
    Int,
    Or,
    Program,
    TagType,
    Timer,
    copy,
    forloop,
    latch,
    math,
    on_delay,
    out,
    reset,
    rung,
    search,
    to_value,
)
from pyrung.core.state import SystemState

# ---------------------------------------------------------------------------
# Shared program builders
# ---------------------------------------------------------------------------


def _build_worked_example():
    """Same program as test_causal_chain's worked example.

    Rung 0: And(Sensor_Pressure, Permissive_OK, ~Faulted) → latch(Sts_FaultTripped)
    Rung 1: And(Sts_FaultTripped, Cmd_Reset) → reset(Sts_FaultTripped)
    Rung 2: Sts_FaultTripped → out(Alarm_Horn), reset(Cmd_Run)
    """
    Sensor_Pressure = Bool("Sensor_Pressure")
    Permissive_OK = Bool("Permissive_OK")
    Faulted = Bool("Faulted")
    Sts_FaultTripped = Bool("Sts_FaultTripped")
    Cmd_Reset = Bool("Cmd_Reset")
    Alarm_Horn = Bool("Alarm_Horn")
    Cmd_Run = Bool("Cmd_Run")

    with Program() as logic:
        with rung(And(Sensor_Pressure, Permissive_OK, ~Faulted)):
            latch(Sts_FaultTripped)

        with rung(And(Sts_FaultTripped, Cmd_Reset)):
            reset(Sts_FaultTripped)

        with rung(Sts_FaultTripped):
            out(Alarm_Horn)
            reset(Cmd_Run)

    return logic


def _build_or_example():
    """Program with an OR condition to test ambiguity.

    Rung 0: Or(SensorA, SensorB) → out(Alarm)
    """
    SensorA = Bool("SensorA")
    SensorB = Bool("SensorB")
    Alarm = Bool("Alarm")

    with Program() as logic:
        with rung(Or(SensorA, SensorB)):
            out(Alarm)

    return logic


def _build_chain():
    """Simple 3-hop OTE chain: A → B → C → Output.

    Rung 0: A → out(B)
    Rung 1: B → out(C)
    Rung 2: C → out(Output)
    """
    A = Bool("A")
    B = Bool("B")
    C = Bool("C")
    Output = Bool("Output")

    with Program() as logic:
        with rung(A):
            out(B)
        with rung(B):
            out(C)
        with rung(C):
            out(Output)

    return logic


# ---------------------------------------------------------------------------
# Stateless (OTE) tests
# ---------------------------------------------------------------------------


class TestStateless:
    """OTE-driven tags: rung condition IS the explanation."""

    def test_simple_chain_all_true(self) -> None:
        """Walk backward through a 3-hop OTE chain where everything is TRUE."""
        logic = _build_chain()
        state = SystemState().with_tags({"A": True, "B": True, "C": True, "Output": True})
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Output")

        assert result.mode == "why"
        assert result.effect.tag_name == "Output"
        assert result.effect.to_value is True

        assert len(result.conjunctive_roots) == 1
        assert result.conjunctive_roots[0].tag_name == "A"
        assert result.confidence == 1.0

        step_tags = [s.transition.tag_name for s in result.steps]
        assert "B" in step_tags
        assert "C" in step_tags
        assert "Output" in step_tags

    def test_why_str_is_one_indexed(self) -> None:
        """Why-mode rendering shows ``rN`` 1-indexed; rung_index stays 0-based."""
        logic = _build_chain()
        state = SystemState().with_tags({"A": True, "B": True, "C": True, "Output": True})
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Output")

        # out(B)/out(C)/out(Output) live on rung_index 0/1/2.
        assert {s.rung_index for s in result.steps} == {0, 1, 2}
        rendered = str(result)
        assert "r1:" in rendered
        assert "r2:" in rendered
        assert "r3:" in rendered
        assert "r0:" not in rendered

    def test_why_not_finds_blocker(self) -> None:
        """OTE FALSE: attribute() finds the blocking contact (SERIES FALSE)."""
        logic = _build_chain()
        state = SystemState().with_tags({"A": True, "B": False, "C": False, "Output": False})
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Output")

        assert result.mode == "why"
        assert result.effect.to_value is False

        root_tags = [r.tag_name for r in result.conjunctive_roots]
        assert "A" in root_tags
        # A has not reached Output yet.
        assert "the next scan stores Output = True" in str(result)

    def test_or_only_true_branch_matters(self) -> None:
        """PARALLEL TRUE: only the TRUE branch is reported as root."""
        logic = _build_or_example()
        state = SystemState().with_tags({"SensorA": True, "SensorB": False, "Alarm": True})
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Alarm")

        root_tags = [r.tag_name for r in result.conjunctive_roots]
        assert "SensorA" in root_tags
        assert "SensorB" not in root_tags
        assert result.confidence == 1.0


# ---------------------------------------------------------------------------
# Stateful (latch/reset) tests
# ---------------------------------------------------------------------------


class TestStateful:
    """Latched tags: trigger may have cleared."""

    def test_latch_trigger_cleared(self) -> None:
        """Latch ON but trigger rung FALSE — contacts are ambiguous candidates."""
        logic = _build_worked_example()
        state = SystemState().with_tags(
            {
                "Sensor_Pressure": False,
                "Permissive_OK": True,
                "Faulted": False,
                "Sts_FaultTripped": True,
                "Cmd_Reset": False,
                "Alarm_Horn": True,
                "Cmd_Run": False,
            }
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Sts_FaultTripped")

        assert result.mode == "why"
        assert result.effect.to_value is True

        ambiguous_tags = [r.tag_name for r in result.ambiguous_roots]
        assert "Sensor_Pressure" in ambiguous_tags

    def test_latch_trigger_still_active(self) -> None:
        """Latch rung still TRUE — attribution is definitive, not ambiguous."""
        logic = _build_worked_example()
        state = SystemState().with_tags(
            {
                "Sensor_Pressure": True,
                "Permissive_OK": True,
                "Faulted": False,
                "Sts_FaultTripped": True,
                "Cmd_Reset": False,
                "Alarm_Horn": True,
                "Cmd_Run": False,
            }
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Sts_FaultTripped")

        assert result.mode == "why"
        conjunctive_tags = [r.tag_name for r in result.conjunctive_roots]
        assert "Sensor_Pressure" in conjunctive_tags
        assert result.confidence == 1.0

    def test_reset_path_explains_why_latch_held(self) -> None:
        """Reset rung is FALSE — the diagnosis explains what's blocking reset."""
        logic = _build_worked_example()
        state = SystemState().with_tags(
            {
                "Sensor_Pressure": False,
                "Permissive_OK": True,
                "Faulted": False,
                "Sts_FaultTripped": True,
                "Cmd_Reset": False,
                "Alarm_Horn": True,
                "Cmd_Run": False,
            }
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Sts_FaultTripped")

        reset_steps = [
            s
            for s in result.steps
            if s.rung_index == 1 and s.transition.tag_name == "Sts_FaultTripped"
        ]
        assert len(reset_steps) == 1
        reset_step = reset_steps[0]
        blocker_tags = [t.tag_name for t in reset_step.triggers]
        assert "Cmd_Reset" in blocker_tags


# ---------------------------------------------------------------------------
# Multi-tag tests
# ---------------------------------------------------------------------------


class TestMultiTag:
    """Multiple tags share the backward walk via visited set."""

    def test_multi_tag_shared_walk(self) -> None:
        """Two tags from the same chain share structure."""
        logic = _build_worked_example()
        state = SystemState().with_tags(
            {
                "Sensor_Pressure": True,
                "Permissive_OK": True,
                "Faulted": False,
                "Sts_FaultTripped": True,
                "Cmd_Reset": False,
                "Alarm_Horn": True,
                "Cmd_Run": False,
            }
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Alarm_Horn", "Sts_FaultTripped")

        assert result.mode == "why"
        assert result.effect.tag_name == "Alarm_Horn"
        assert len(result.effects) == 2
        assert result.effects[0].tag_name == "Alarm_Horn"
        assert result.effects[1].tag_name == "Sts_FaultTripped"

    def test_multi_tag_merges_at_shared_root(self) -> None:
        """Both tags ultimately trace to the same external input."""
        logic = _build_worked_example()
        state = SystemState().with_tags(
            {
                "Sensor_Pressure": True,
                "Permissive_OK": True,
                "Faulted": False,
                "Sts_FaultTripped": True,
                "Cmd_Reset": False,
                "Alarm_Horn": True,
                "Cmd_Run": False,
            }
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Alarm_Horn", "Sts_FaultTripped")

        root_tags = [r.tag_name for r in result.conjunctive_roots]
        assert root_tags.count("Sensor_Pressure") == 1


# ---------------------------------------------------------------------------
# Structural fidelity
# ---------------------------------------------------------------------------


class TestFidelity:
    """All why() steps use structural fidelity."""

    def test_all_steps_structural(self) -> None:
        logic = _build_chain()
        state = SystemState().with_tags({"A": True, "B": True, "C": True, "Output": True})
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Output")

        for step in result.steps:
            assert step.fidelity == "structural"
            assert step.enablers == ()


# ---------------------------------------------------------------------------
# Fill station snapshot
# ---------------------------------------------------------------------------


class TestFillStation:
    """Explain the fill station example from a fault snapshot."""

    @staticmethod
    def _build():
        FillEnable = Bool("FillEnable")
        FillValve = Bool("FillValve")
        Bool("FlowSensor", external=True)
        FlowAlarm = Bool("FlowAlarm")
        StartBtn = Bool("StartBtn")
        LevelSensor = Bool("LevelSensor", external=True)

        with Program() as logic:
            with rung(StartBtn, ~LevelSensor, ~FlowAlarm):
                latch(FillEnable)
            with rung(LevelSensor):
                reset(FillEnable)
            with rung(FlowAlarm):
                reset(FillEnable)
            with rung(FillEnable):
                out(FillValve)

        return logic

    def test_fill_valve_on_traces_to_inputs(self) -> None:
        """FillValve ON → FillEnable → StartBtn + ~LevelSensor + ~FlowAlarm."""
        logic = self._build()
        state = SystemState().with_tags(
            {
                "StartBtn": True,
                "LevelSensor": False,
                "FlowAlarm": False,
                "FillEnable": True,
                "FillValve": True,
            }
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("FillValve")

        assert result.mode == "why"
        root_tags = [r.tag_name for r in result.conjunctive_roots]
        assert "StartBtn" in root_tags

    def test_fill_valve_off_finds_blocker(self) -> None:
        """FillValve OFF because FillEnable is OFF — reset by FlowAlarm."""
        logic = self._build()
        state = SystemState().with_tags(
            {
                "StartBtn": True,
                "LevelSensor": False,
                "FlowAlarm": True,
                "FillEnable": False,
                "FillValve": False,
            }
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("FillValve")

        assert result.mode == "why"
        assert result.effect.to_value is False


# ---------------------------------------------------------------------------
# Phase 2: Write-before-read skipping
# ---------------------------------------------------------------------------


class TestWriteBeforeRead:
    """A tag that a rung writes on every scan before another rung reads it."""

    @staticmethod
    def _build():
        """Program where Intermediate is always written before read.

        Rung 0: (unconditional) copy(Sensor, Intermediate)
        Rung 1: Intermediate → out(Output)
        """
        Sensor = Bool("Sensor")
        Intermediate = Bool("Intermediate")
        Output = Bool("Output")

        with Program() as logic:
            with rung():
                copy(Sensor, Intermediate)
            with rung(Intermediate):
                out(Output)

        return logic

    def test_the_walk_goes_through_the_tag_to_its_source(self) -> None:
        logic = self._build()
        state = SystemState().with_tags({"Sensor": True, "Intermediate": True, "Output": True})
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Output")

        step_tags = [s.transition.tag_name for s in result.steps]
        assert step_tags == ["Output", "Intermediate"]

        assert [r.tag_name for r in result.conjunctive_roots] == ["Sensor"]
        assert result.ambiguous_roots == []

    def test_a_tag_its_instruction_reads_back_is_walked(self) -> None:
        """Check that an Acc or the result of a continuous search is not scan-local.

        Both carry over from one scan to the next.
        """
        timer = Timer("W")
        table = Block("Table", TagType.INT, 1, 20)
        result = Int("Result")
        found = Bool("Found")
        hold = Bool("Hold", external=True)
        output = Bool("Output")
        held_by_hold = (
            (lambda: on_delay(timer, 50, "ms"), timer.Acc, 20),
            (
                lambda: search(
                    table.select(1, 10) == 0, result=result, found=found, continuous=True
                ),
                result,
                3,
            ),
        )
        for owner, tag, threshold in held_by_hold:
            with Program() as logic:
                with rung():
                    owner()
                with rung(hold):
                    copy(0, tag)
                with rung(tag >= threshold):
                    out(output)
            plc = PLC(logic=logic, dt=0.010)
            for _ in range(5):
                plc.step()
            plc.patch({"Hold": True})
            plc.step()

            chain = plc.why(output)
            assert plc.state.tags[tag.name] == 0
            assert tag.name in [s.transition.tag_name for s in chain.steps]
            assert "Hold" in [r.tag_name for r in chain.conjunctive_roots]

    def test_a_number_that_a_text_copy_left_alone_is_walked(self) -> None:
        """Check that why() shows the rung that set a number when the key holds a letter."""
        key = Char("KeyChar", external=True)
        level = Int("KeyLevel")
        override = Bool("Override", external=True)
        lamp = Bool("Lamp")
        with Program() as logic:
            with rung():
                copy(key, level, convert=to_value)
            with rung(override):
                copy(9, level)
            with rung(level > 5):
                out(lamp)
        plc = PLC(logic=logic, dt=0.010)
        plc.patch({"KeyChar": "x", "Override": True})
        plc.step()
        plc.patch({"Override": False})
        plc.step()

        chain = plc.why(lamp)
        assert plc.state.tags["KeyLevel"] == 9
        assert "KeyLevel" in [s.transition.tag_name for s in chain.steps]
        assert "Override" in str(chain)

    def test_a_table_read_that_always_writes_hides_a_later_rung(self) -> None:
        """Check that why() leaves out a rung whose value the next table read replaced."""
        table = Block("Table", TagType.INT, 1, 5, default_factory=lambda addr: addr * 10)
        recipe = Int("Recipe", external=True, min=1, max=5, default=1)
        level = Int("Level")
        lamp = Bool("Lamp")

        def read_by_recipe() -> None:
            copy(table[recipe], level)

        def read_by_loop() -> None:
            with forloop(3) as loop:
                copy(table[loop.idx + 1], level)

        for read in (read_by_recipe, read_by_loop):
            with Program() as logic:
                with rung():
                    read()
                with rung(Bool("Man", external=True)):
                    copy(9, level)
                with rung(level > 5):
                    out(lamp)
            plc = PLC(logic=logic, dt=0.010)
            plc.step()

            chain = plc.why(lamp)
            assert [s.transition.tag_name for s in chain.steps] == ["Lamp", "Level"]
            assert chain.steps[1].rung_index == 0
            assert "Man" not in str(chain)


# ---------------------------------------------------------------------------
# Phase 2: Init-constant pinning
# ---------------------------------------------------------------------------


class TestInitConstant:
    """Init-constant tags are evidence anchors — treated as leaves."""

    @staticmethod
    def _build():
        """Program with a latch-guarded init constant.

        Rung 0: ~InitDone → copy(42, Setpoint), latch(InitDone)
        Rung 1: And(Enable, Sensor) → out(Output)

        InitDone is a self-latching Bool guard (Pattern A).
        Setpoint is written only under that guard with a literal value.
        """
        InitDone = Bool("InitDone")
        Setpoint = Int("Setpoint")
        Enable = Bool("Enable")
        Sensor = Bool("Sensor")
        Output = Bool("Output")

        with Program() as logic:
            with rung(~InitDone):
                copy(42, Setpoint)
                latch(InitDone)
            with rung(And(Enable, Sensor)):
                out(Output)

        return logic

    def test_init_constant_is_leaf(self) -> None:
        """InitDone (self-latching guard) should be treated as a leaf."""
        logic = self._build()
        state = SystemState().with_tags(
            {"InitDone": True, "Setpoint": 42, "Enable": True, "Sensor": True, "Output": True}
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Output")

        step_tags = [s.transition.tag_name for s in result.steps]
        assert "InitDone" not in step_tags


# ---------------------------------------------------------------------------
# Phase 2: Back-propagation
# ---------------------------------------------------------------------------


class TestBackPropagation:
    """Functional dependencies constrain source values from targets."""

    @staticmethod
    def _build():
        """Program with a Math chain: Scaled = Raw + 10.

        Rung 0: (unconditional) math(Raw + 10, Scaled)
        Rung 1: Enable → out(Output)
        """
        Raw = Int("Raw")
        Scaled = Int("Scaled")
        Enable = Bool("Enable")
        Output = Bool("Output")

        with Program() as logic:
            with rung():
                math(Raw + 10, Scaled)
            with rung(Enable):
                out(Output)

        return logic

    def test_back_propagation_infers_source(self) -> None:
        """back_propagate_value should infer Raw from Scaled."""
        from pyrung.core.analysis.reverse_edges import (
            back_propagate_value,
            build_reverse_edge_map,
        )

        logic = self._build()
        edge_map = build_reverse_edge_map(logic)
        result = back_propagate_value(edge_map, "Scaled", 42)

        assert "Raw" in result
        assert result["Raw"] == 32

    def test_back_propagation_identity_copy(self) -> None:
        """Identity copy: back-propagation through copy(A, B)."""
        from pyrung.core.analysis.reverse_edges import (
            back_propagate_value,
            build_reverse_edge_map,
        )

        A = Int("A")
        B = Int("B")

        with Program() as logic:
            with rung():
                copy(A, B)

        edge_map = build_reverse_edge_map(logic)
        result = back_propagate_value(edge_map, "B", 99)
        assert result.get("A") == 99


# ---------------------------------------------------------------------------
# Phase 3: Instruction labels
# ---------------------------------------------------------------------------


class TestInstructionLabels:
    """Steps carry the instruction name that wrote the tag."""

    def test_ote_chain_labels(self) -> None:
        logic = _build_chain()
        state = SystemState().with_tags({"A": True, "B": True, "C": True, "Output": True})
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Output")

        for step in result.steps:
            assert step.instruction == "out"

    def test_latch_and_reset_labels(self) -> None:
        logic = _build_worked_example()
        state = SystemState().with_tags(
            {
                "Sensor_Pressure": True,
                "Permissive_OK": True,
                "Faulted": False,
                "Sts_FaultTripped": True,
                "Cmd_Reset": False,
                "Alarm_Horn": True,
                "Cmd_Run": False,
            }
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Alarm_Horn")

        instructions = {s.transition.tag_name: s.instruction for s in result.steps}
        assert instructions["Sts_FaultTripped"] in ("latch", "reset")
        assert instructions["Alarm_Horn"] == "out"

    def test_copy_label(self) -> None:
        A = Int("A")
        B = Int("B")
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                copy(A, B)

        state = SystemState().with_tags({"A": 5, "B": 5, "Enable": True})
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("B")

        step_labels = {s.transition.tag_name: s.instruction for s in result.steps}
        assert step_labels.get("B") == "copy"


# ---------------------------------------------------------------------------
# Phase 3: Kind annotations
# ---------------------------------------------------------------------------


class TestKind:
    """Steps carry the correct kind annotation."""

    def test_a_latch_whose_set_rung_is_off_keeps_its_value(self) -> None:
        logic = _build_worked_example()
        state = SystemState().with_tags(
            {
                "Sensor_Pressure": False,
                "Permissive_OK": True,
                "Faulted": False,
                "Sts_FaultTripped": True,
                "Cmd_Reset": False,
                "Alarm_Horn": True,
                "Cmd_Run": False,
            }
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Sts_FaultTripped")

        # No rung stores the bit now, and the state does not show which inputs set it.
        assert [(end.tag_name, end.kind) for end in result.ends] == [("Sts_FaultTripped", "kept")]
        assert [t.tag_name for t in result.ambiguous_roots] == [
            "Sensor_Pressure",
            "Permissive_OK",
            "Faulted",
        ]

    def test_trigger_cleared_kind(self) -> None:
        plc = PLC(logic=_build_worked_example())
        plc.patch({"Sensor_Pressure": True, "Permissive_OK": True})
        plc.step()
        plc.patch({"Sensor_Pressure": False})
        plc.step()

        (latch_step,) = [s for s in plc.why("Sts_FaultTripped").steps if s.rung_index == 0]
        assert latch_step.kind == "trigger_cleared"

    def test_transient_kind(self) -> None:
        """Latch rung active but tag is False — transient."""
        logic = _build_worked_example()
        state = SystemState().with_tags(
            {
                "Sensor_Pressure": True,
                "Permissive_OK": True,
                "Faulted": False,
                "Sts_FaultTripped": False,
                "Cmd_Reset": False,
                "Alarm_Horn": False,
                "Cmd_Run": False,
            }
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("Alarm_Horn")

        latch_step = next(
            s
            for s in result.steps
            if s.transition.tag_name == "Sts_FaultTripped" and s.rung_index == 0
        )
        assert latch_step.kind == "transient"

    def test_reset_active_kind(self) -> None:
        """Latch tag FALSE, reset rung active — reset_active."""
        FillEnable = Bool("FillEnable")
        FillValve = Bool("FillValve")
        FlowAlarm = Bool("FlowAlarm")
        StartBtn = Bool("StartBtn")
        LevelSensor = Bool("LevelSensor", external=True)

        with Program() as logic:
            with rung(StartBtn, ~LevelSensor, ~FlowAlarm):
                latch(FillEnable)
            with rung(LevelSensor):
                reset(FillEnable)
            with rung(FlowAlarm):
                reset(FillEnable)
            with rung(FillEnable):
                out(FillValve)

        state = SystemState().with_tags(
            {
                "StartBtn": True,
                "LevelSensor": False,
                "FlowAlarm": True,
                "FillEnable": False,
                "FillValve": False,
            }
        )
        plc = PLC(logic=logic, initial_state=state)
        result = plc.why("FillValve")

        reset_step = next((s for s in result.steps if s.kind == "reset_active"), None)
        assert reset_step is not None
        assert reset_step.instruction == "reset"
        trigger_tags = [t.tag_name for t in reset_step.triggers]
        assert "FlowAlarm" in trigger_tags


# ---------------------------------------------------------------------------
# Forces: the answer names them
# ---------------------------------------------------------------------------


class TestForced:
    def _plc(self):
        go = Bool("Go", external=True)
        lamp = Bool("Lamp")
        relay = Bool("Relay")
        motor = Bool("Motor")
        clear = Bool("Clear", external=True)
        sealed = Bool("Sealed")
        with Program(strict=False) as logic:
            with rung(go):
                out(lamp)
            with rung(go):
                out(relay)
            with rung(relay):
                out(motor)
            with rung(go):
                latch(sealed)
            with rung(clear):
                reset(sealed)
        return PLC(logic, dt=0.01)

    def test_a_tag_forced_off_with_its_rung_true_says_so(self) -> None:
        plc = self._plc()
        plc.force("Go", True)
        plc.step()
        plc.force("Lamp", False)
        plc.step()

        chain = plc.why("Lamp")

        assert chain.forced == {"Lamp": False, "Go": True}
        text = str(chain)
        assert "Lamp is forced False" in text
        assert "no writer is firing now" not in text
        assert "  r1: out(Lamp) -- Go" in text

    def test_a_tag_forced_on_with_its_rung_false_says_so(self) -> None:
        plc = self._plc()
        plc.force("Lamp", True)
        plc.step()

        text = str(plc.why("Lamp"))

        assert "Lamp = True  [why]" in text
        assert "Lamp is forced True" in text
        assert "no writer is firing now" not in text
        assert "  r1: out(Lamp) -- Go(False)" in text

    def test_a_forced_latch_is_not_called_blocked(self) -> None:
        plc = self._plc()
        plc.force("Sealed", True)
        plc.step()

        text = str(plc.why("Sealed"))

        assert "Sealed is forced True" in text
        assert "no writer is firing now" not in text
        assert "*" not in text

    def test_a_forced_input_is_marked_among_the_roots(self) -> None:
        plc = self._plc()
        plc.force("Go", True)
        plc.step()

        text = str(plc.why("Lamp"))

        assert "roots: Go forced" in text
        assert "  r1: out(Lamp) -- Go" in text
        assert "is forced" not in text

    def test_a_rung_below_a_forced_tag_reads_the_force(self) -> None:
        """Relay's rung would write it True.  The force discards the write, so Motor is False."""
        plc = self._plc()
        plc.force("Go", True)
        plc.force("Relay", False)
        plc.step()

        chain = plc.why("Motor")

        assert plc.current_state.tags["Motor"] is False
        assert chain.forced == {"Relay": False, "Go": True}
        text = str(chain)
        assert "Motor = False  [why]" in text
        assert "Relay is forced False: the scan discards every rung write to it" in text
        assert "no writer is firing now" not in text
        assert "*" not in text
        assert "  r3: out(Motor) -- Relay(False)" in text

    def test_a_force_no_scan_has_applied_is_pending(self) -> None:
        plc = self._plc()
        plc.step()
        plc.force("Lamp", True)

        chain = plc.why("Lamp")

        assert chain.forced == {}
        assert chain.force_pending == {"Lamp": True}
        text = str(chain)
        assert "Lamp = False  [why]" in text
        assert "Lamp is forced True from the next scan" in text
        assert chain.to_dict()["force_pending"] == {"Lamp": True}

    def test_a_force_outside_the_chain_stays_out_of_it(self) -> None:
        plc = self._plc()
        plc.force("Clear", True)
        plc.step()

        chain = plc.why("Lamp")

        assert chain.forced == {}
        assert chain.force_pending == {}
        assert "forced" not in chain.to_dict()
        assert "forced" not in str(chain)

    def test_a_forced_value_does_not_feed_back_propagation(self) -> None:
        source = Int("Source")
        copied = Int("Copied")
        go = Bool("Go", external=True)
        with Program(strict=False) as logic:
            with rung(go):
                copy(source, copied)
        plc = PLC(logic, dt=0.01)
        plc.force("Copied", 42)
        plc.step()

        chain = plc.why("Copied")

        assert chain.forced == {"Copied": 42}
        assert all(r.to_value != 42 for r in chain.conjunctive_roots if r.tag_name == "Source")

    def test_no_force_leaves_the_answer_as_it_was(self) -> None:
        plc = self._plc()
        plc.step()

        chain = plc.why("Sealed")

        assert chain.forced == {}
        assert "no writer is firing now" in str(chain)

    def test_a_latch_that_fired_and_holds_does_not_claim_it_never_fired(self) -> None:
        plc = self._plc()
        plc.patch({"Go": True})
        plc.step()
        plc.patch({"Go": False})
        plc.step()

        text = str(plc.why("Sealed"))

        assert "Sealed = True  [why]" in text
        assert "  r4: latch(Sealed) at scan 1, off now -- Go" in text
        assert " *r5: reset(Sealed) -- blocked Clear(False)" in text
        assert "roots: Go at scan 1, Clear(False) blocks reset" in text
        assert "no writer is firing now" not in text
        assert "has fired" not in text


# ---------------------------------------------------------------------------
# Pluggable frontier: terminate the walk at caller-actionable tags
# ---------------------------------------------------------------------------


class TestFrontier:
    """``frontier=`` terminates the backward walk at internal tags."""

    def test_frontier_terminates_at_internal_tag(self) -> None:
        """A frontier predicate stops the walk at B (program-written) as a
        conjunctive root; default mode walks through B to the true root A."""
        from pyrung.core.analysis.causal import why_cause
        from pyrung.core.analysis.pdg import build_program_graph

        logic = _build_chain()  # A -> out(B), B -> out(C), C -> out(Output)
        state = SystemState().with_tags({"A": True, "B": True, "C": True, "Output": True})
        plc = PLC(logic=logic, initial_state=state)
        pdg = build_program_graph(plc._program)
        scans = plc._scans_for_why()

        # Default mode: walks through B and C to the external root A.
        default = why_cause(
            logic=plc._logic,
            state=plc._state,
            tags=["Output"],
            pdg=pdg,
            program=plc._program,
            scans=scans,
        )
        assert [r.tag_name for r in default.conjunctive_roots] == ["A"]
        assert "B" in [s.transition.tag_name for s in default.steps]

        # Frontier mode: B is "actionable" — the walk terminates there even
        # though B has a writer.
        result = why_cause(
            logic=plc._logic,
            state=plc._state,
            tags=["Output"],
            pdg=pdg,
            program=plc._program,
            scans=scans,
            frontier=lambda name: name == "B",
        )
        root_tags = [r.tag_name for r in result.conjunctive_roots]
        assert root_tags == ["B"]
        assert result.conjunctive_roots[0].to_value is True
        step_tags = [s.transition.tag_name for s in result.steps]
        assert "B" not in step_tags  # B's writer rung was never expanded
        assert "A" not in step_tags  # nothing beyond the frontier

    def test_frontier_none_preserves_default(self) -> None:
        """``frontier=None`` is bit-identical to the pre-frontier walk."""
        from pyrung.core.analysis.causal import why_cause
        from pyrung.core.analysis.pdg import build_program_graph

        logic = _build_chain()
        state = SystemState().with_tags({"A": True, "B": False, "C": False, "Output": False})
        plc = PLC(logic=logic, initial_state=state)
        pdg = build_program_graph(plc._program)
        scans = plc._scans_for_why()

        with_kw = why_cause(
            logic=plc._logic,
            state=plc._state,
            tags=["Output"],
            pdg=pdg,
            program=plc._program,
            scans=scans,
            frontier=None,
        )
        without_kw = why_cause(
            logic=plc._logic,
            state=plc._state,
            tags=["Output"],
            pdg=pdg,
            program=plc._program,
            scans=scans,
        )
        assert with_kw.to_dict() == without_kw.to_dict()
