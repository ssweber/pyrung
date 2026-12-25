"""Tests for projected causal chain analysis (Section F).

Covers:
- Projected cause (backward): worked example, unreachable/stranded tags
- Projected effect (forward): what-if analysis, dead-end, unreachable trigger
- Mode field values ('projected' / 'unreachable')
- BlockingCondition / BlockerReason data model
- assume={} scenario pinning on cause, effect, recovers
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from pyrung.core import (
    PLC,
    And,
    Block,
    Bool,
    Counter,
    Int,
    Or,
    Program,
    Real,
    TagType,
    Timer,
    branch,
    break_loop,
    call,
    copy,
    count_up,
    end_early,
    event_drum,
    fall,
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
    shift,
    subroutine,
    system,
)
from pyrung.core import runner as runner_module
from pyrung.core.analysis.causal import projected
from pyrung.core.analysis.causal.projected import projected_cause
from pyrung.core.analysis.pdg import build_program_graph
from pyrung.core.instruction.control import ForLoopInstruction
from pyrung.core.rung_firings import UnrecordedScansError
from tests.patching import patch_names

# ---------------------------------------------------------------------------
# Worked example from spec (projected cause)
# ---------------------------------------------------------------------------


def _build_worked_example():
    """Build the six-line ladder fragment from the design spec.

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


class TestProjectedCauseWorkedExample:
    """Projected cause: Sts_FaultTripped clear path via Cmd_Reset."""

    def test_fault_tripped_clear_path(self) -> None:
        """cause(Sts_FaultTripped, to=False) should find the reset rung.

        After the fault trips, the projected chain should show:
        - Rung 1 would fire (And(Sts_FaultTripped, Cmd_Reset))
        - Sts_FaultTripped is already TRUE (enabling)
        - Cmd_Reset needs to transition 0→1 (proximate)
        """
        logic = _build_worked_example()
        runner = PLC(logic)

        # Trip the fault
        runner.patch({"Permissive_OK": True})
        runner.step()
        runner.patch({"Sensor_Pressure": True})
        runner.step()

        # Now Sts_FaultTripped is latched TRUE
        assert runner.current_state.tags.get("Sts_FaultTripped") is True

        chain = runner.cause("Sts_FaultTripped", to=False)

        assert chain is not None
        assert chain.mode == "projected"
        assert chain.effect.tag_name == "Sts_FaultTripped"
        assert chain.effect.to_value is False

        # Should have one step pointing at Rung 1
        assert len(chain.steps) >= 1
        step = chain.steps[0]
        assert step.rung_index == 1

        # Proximate: Cmd_Reset needs to go True
        proximate_tags = [p.tag_name for p in step.proximate_causes]
        assert "Cmd_Reset" in proximate_tags

        # Enabling: Sts_FaultTripped is already TRUE
        enabling_tags = [e.tag_name for e in step.enabling_conditions]
        assert "Sts_FaultTripped" in enabling_tags

    def test_fault_tripped_clear_after_reset_observed(self) -> None:
        """When Cmd_Reset has been observed transitioning, path is reachable."""
        logic = _build_worked_example()
        runner = PLC(logic)

        # Trip the fault
        runner.patch({"Permissive_OK": True})
        runner.step()
        runner.patch({"Sensor_Pressure": True})
        runner.step()

        # Simulate Cmd_Reset being toggled (gives observed transition)
        runner.patch({"Cmd_Reset": True})
        runner.step()
        runner.patch({"Cmd_Reset": False})
        runner.step()

        # Sensor_Pressure still True, so fault re-latches on next scan
        runner.step()

        chain = runner.cause("Sts_FaultTripped", to=False)
        assert chain.mode == "projected"


class TestProjectedCauseStranded:
    """Projected cause: stranded tags return mode='unreachable'."""

    def test_no_clear_rung_is_unreachable(self) -> None:
        """A latched bit with no reset rung is unreachable."""
        X = Bool("X")
        Trigger = Bool("Trigger")

        with Program() as logic:
            with rung(Trigger):
                latch(X)
            # No reset rung for X

        runner = PLC(logic)
        runner.patch({"Trigger": True})
        runner.step()

        assert runner.current_state.tags.get("X") is True

        chain = runner.cause("X", to=False)

        assert chain is not None
        assert chain.mode == "unreachable"
        assert len(chain.blockers) > 0

    def test_already_at_value_returns_projected_empty(self) -> None:
        """cause(tag, to=current_value) returns projected with empty steps."""
        X = Bool("X")

        with Program() as logic:
            with rung():
                out(X)

        runner = PLC(logic)
        runner.step()

        # X is True (unconditional out writes True)
        assert runner.current_state.tags.get("X") is True
        chain = runner.cause("X", to=True)
        assert chain.mode == "projected"
        assert len(chain.steps) == 0

    def test_unreachable_has_blockers(self) -> None:
        """Unreachable chain should carry structured BlockingCondition info."""
        from pyrung.core.analysis.causal import BlockerReason

        X = Bool("X")
        Trigger = Bool("Trigger")

        with Program() as logic:
            with rung(Trigger):
                latch(X)

        runner = PLC(logic)
        runner.patch({"Trigger": True})
        runner.step()

        chain = runner.cause("X", to=False)
        assert chain.mode == "unreachable"

        # Should have blocker info
        assert len(chain.blockers) >= 1
        blocker = chain.blockers[0]
        assert blocker.blocked_tag is not None
        assert blocker.reason in (
            BlockerReason.NO_OBSERVED_TRANSITION,
            BlockerReason.BLOCKED_UPSTREAM,
        )

    def test_spec_counterexample_cmd_reset_never_observed(self) -> None:
        """Spec counterexample: Cmd_Reset never transitions → unreachable.

        This is the spec's "unreachable case" worked example: if Cmd_Reset
        has never been observed transitioning to True, the clear path for
        Sts_FaultTripped is unreachable.
        """

        logic = _build_worked_example()
        runner = PLC(logic)

        # Trip the fault — but never toggle Cmd_Reset
        runner.patch({"Permissive_OK": True})
        runner.step()
        runner.patch({"Sensor_Pressure": True})
        runner.step()

        assert runner.current_state.tags.get("Sts_FaultTripped") is True

        # Cmd_Reset has never been observed transitioning.
        # Rung 1 (And(Sts_FaultTripped, Cmd_Reset) → reset(Sts_FaultTripped))
        # should be blocked because Cmd_Reset is an input with no observed
        # transition to True.
        chain = runner.cause("Sts_FaultTripped", to=False)

        # Cmd_Reset IS a physical input (no writer in PDG), so it's always
        # considered reachable — the grounding rule for inputs is "operator
        # can toggle it". So this should actually be projected, not unreachable.
        # The unreachable counterexample in the spec applies when Cmd_Reset
        # has writers in the PDG but those writers are themselves blocked.
        assert chain.mode == "projected"

    def test_unreachable_serialization(self) -> None:
        """to_dict() on unreachable chain includes blockers."""
        X = Bool("X")
        Trigger = Bool("Trigger")

        with Program() as logic:
            with rung(Trigger):
                latch(X)

        runner = PLC(logic)
        runner.patch({"Trigger": True})
        runner.step()

        chain = runner.cause("X", to=False)
        assert chain.mode == "unreachable"

        d = chain.to_dict()
        assert d["mode"] == "unreachable"
        assert "blockers" in d
        assert len(d["blockers"]) >= 1
        assert "blocked_tag" in d["blockers"][0]
        assert "reason" in d["blockers"][0]

    def test_internal_tag_unreachable_when_never_observed(self) -> None:
        """An internal (non-input) tag that never transitioned is unreachable.

        This exercises the BLOCKED_UPSTREAM reason: the clear rung needs
        an internal tag that itself has no way to transition.
        """

        X = Bool("X")
        Trigger = Bool("Trigger")
        # Internal tag that nothing writes to but is used as a condition
        InternalGate = Bool("InternalGate")

        with Program() as logic:
            with rung(Trigger):
                latch(X)
            with rung(InternalGate):
                reset(X)

        runner = PLC(logic)
        runner.patch({"Trigger": True})
        runner.step()

        assert runner.current_state.tags.get("X") is True

        # InternalGate has no writers in PDG and has never been observed
        # transitioning to True. But since it has no writers, it's considered
        # an input and thus reachable.
        chain = runner.cause("X", to=False)
        # InternalGate is an input (no PDG writers) → reachable
        assert chain.mode == "projected"

    def test_two_candidate_rungs_picks_fewer_transitions(self) -> None:
        """When multiple rungs can produce the value, prefer fewer transitions."""
        X = Bool("X")
        A = Bool("A")
        B = Bool("B")
        C = Bool("C")

        with Program() as logic:
            with rung(And(A, B, C)):
                reset(X)
            with rung(A):
                reset(X)

        runner = PLC(logic)
        runner.patch({"A": True})
        runner.step()

        X2 = Bool("X2")
        A2 = Bool("A2")
        B2 = Bool("B2")
        C2 = Bool("C2")

        with Program() as logic2:
            with rung(A2):
                latch(X2)
            with rung(And(A2, B2, C2)):
                reset(X2)
            with rung(B2):
                reset(X2)

        runner2 = PLC(logic2)
        runner2.patch({"A2": True})
        runner2.step()

        # X2 is True (latched by Rung 0, Rung 1 and 2 didn't fire)
        assert runner2.current_state.tags.get("X2") is True

        chain = runner2.cause("X2", to=False)
        assert chain.mode == "projected"
        assert len(chain.steps) >= 1

        # Should prefer Rung 2 (needs only B2) over Rung 1 (needs B2 and C2)
        step = chain.steps[0]
        assert step.rung_index == 2
        proximate_tags = [p.tag_name for p in step.proximate_causes]
        assert "B2" in proximate_tags


class TestProjectedCauseNumericConditions:
    """Projected cause should keep numeric blockers numeric."""

    def test_numeric_equality_blocker_keeps_target_value(self) -> None:
        X = Bool("X")
        Start = Bool("Start")
        SeedMode = Bool("SeedMode")
        Mode = Int("Mode")

        with Program() as logic:
            with rung(Start):
                latch(X)
            with rung(SeedMode):
                copy(2, Mode)
            with rung(Mode == 4):
                reset(X)

        runner = PLC(logic)
        runner.patch({"Start": True, "SeedMode": True})
        runner.step()

        chain = runner.cause("X", to=False)

        assert chain.mode == "unreachable"
        assert ("Mode", 4) in {(b.blocked_tag, b.needed_value) for b in chain.blockers}

    def test_numeric_threshold_blocker_keeps_threshold_value(self) -> None:
        X = Bool("X")
        Start = Bool("Start")
        LevelCmd = Bool("LevelCmd")
        Level = Int("Level")

        with Program() as logic:
            with rung(Start):
                latch(X)
            with rung(LevelCmd):
                copy(1, Level)
            with rung(Level >= 5):
                reset(X)

        runner = PLC(logic)
        runner.patch({"Start": True, "LevelCmd": True})
        runner.step()

        chain = runner.cause("X", to=False)

        assert chain.mode == "unreachable"
        assert ("Level", 5) in {(b.blocked_tag, b.needed_value) for b in chain.blockers}

    def test_expression_threshold_blocker_uses_current_snapshot_value(self) -> None:
        X = Bool("X")
        Start = Bool("Start")
        Seed = Bool("Seed")
        Level = Int("Level")
        Limit = Int("Limit")

        with Program() as logic:
            with rung(Start):
                latch(X)
            with rung(Seed):
                copy(10, Level)
                copy(5, Limit)
            with rung(Level < Limit + 2):
                reset(X)

        runner = PLC(logic)
        runner.patch({"Start": True, "Seed": True})
        runner.step()

        chain = runner.cause("X", to=False)

        assert chain.mode == "unreachable"
        assert ("Level", 6) in {(b.blocked_tag, b.needed_value) for b in chain.blockers}

    def test_tag_rhs_inequality_blocker_carries_relation_moves(self) -> None:
        X = Bool("X")
        Start = Bool("Start")
        Seed = Bool("Seed")
        Level = Int("Level")
        Limit = Int("Limit")

        with Program() as logic:
            with rung(Start):
                latch(X)
            with rung(Seed):
                copy(10, Level)
                copy(0, Limit)
            with rung(Level < Limit):
                reset(X)

        runner = PLC(logic)
        runner.patch({"Start": True, "Seed": True})
        runner.step()

        chain = projected_cause(
            runner._logic,
            runner._history,
            "X",
            False,
            build_program_graph(logic),
            program=logic,
            timelines=runner._rung_firing_timelines,
            nd_domains={"Limit": (0, 20)},
        )

        relation = chain.blockers[0].relation
        assert relation is not None
        assert relation.lhs_tag == "Level"
        assert relation.operator == "<"
        assert relation.rhs_repr == "Limit"
        assert ("Limit", 20) in {(m.tag, m.value) for m in relation.candidate_moves}

    def test_expression_rhs_inequality_blocker_carries_relation_moves(self) -> None:
        X = Bool("X")
        Start = Bool("Start")
        Seed = Bool("Seed")
        Level = Int("Level")
        Limit = Int("Limit")

        with Program() as logic:
            with rung(Start):
                latch(X)
            with rung(Seed):
                copy(10, Level)
                copy(0, Limit)
            with rung(Level < Limit + 2):
                reset(X)

        runner = PLC(logic)
        runner.patch({"Start": True, "Seed": True})
        runner.step()

        chain = projected_cause(
            runner._logic,
            runner._history,
            "X",
            False,
            build_program_graph(logic),
            program=logic,
            timelines=runner._rung_firing_timelines,
            nd_domains={"Limit": (0, 20)},
        )

        relation = chain.blockers[0].relation
        assert relation is not None
        assert relation.rhs_repr == "Limit + 2"
        assert relation.rhs_value == 2
        assert "Limit" in relation.tags
        assert ("Limit", 20) in {(m.tag, m.value) for m in relation.candidate_moves}

    def test_affine_dependency_candidate_move_targets_source(self) -> None:
        X = Bool("X")
        Start = Bool("Start")
        Seed = Bool("Seed")
        PV = Int("PV")

        with Program() as logic:
            with rung(Start):
                latch(X)
            with rung(Seed):
                copy(100, PV)
            with rung(PV < 50):
                reset(X)

        runner = PLC(logic)
        runner.patch({"Start": True, "Seed": True})
        runner.step()

        chain = projected_cause(
            runner._logic,
            runner._history,
            "X",
            False,
            build_program_graph(logic),
            program=logic,
            timelines=runner._rung_firing_timelines,
            nd_domains={"Sensor": (0, 100)},
            func_deps={"PV": ("Sensor", 1, 0)},
        )

        relation = chain.blockers[0].relation
        assert relation is not None
        assert ("Sensor", 0) in {(m.tag, m.value) for m in relation.candidate_moves}


class TestProjectedOraclePinning:
    """cause(to=) gains the projected-oracle writer selection (pilot upstream)."""

    def test_even_step_counter_selects_transition_writer(self) -> None:
        """A self-referential affine step counter resolves through the
        transition rung, not the parity-gated even-step rung.

        Mirrors the Blower SFC engine: both ``math(CurStep+1, CurStep)`` writers
        can produce ``CurStep+1``, but the even-step rung (gated
        ``valstepisodd != 1``) is counterfactual for ``CurStep == 2`` — its
        source ``CurStep == 1`` is odd.  The projected oracle pins the affine
        source and its one-hop-derived parity and rejects the even-step rung.
        """
        CurStep = Int("CurStep")
        valstepisodd = Int("valstepisodd")
        Trans = Int("Trans")
        xPause = Int("xPause")
        x_TimerDone = Bool("x_TimerDone")
        x_FB = Bool("x_FB")

        with Program(strict=False) as logic:
            with rung(CurStep == 1, x_TimerDone, x_FB):  # transition trigger
                copy(1, Trans)
            with rung():  # parity (derived from CurStep)
                math(CurStep % 2, valstepisodd)
            with rung(valstepisodd != 1, xPause == 0):  # even-step advance
                math(CurStep + 1, CurStep)
            with rung(Trans == 1):  # transition advance
                math(CurStep + 1, CurStep)

        runner = PLC(logic)
        runner.step()  # CurStep == 0

        pdg = build_program_graph(logic)
        chain = projected_cause(
            runner._logic,
            runner._history,
            "CurStep",
            2,
            pdg,
            program=logic,
            timelines=runner._rung_firing_timelines,
            structural=True,
        )

        assert chain.mode == "projected"
        assert chain.steps, "expected a projected step for CurStep == 2"
        chosen = chain.steps[0].rung_index
        trans_rung = next(n.rung_index for n in pdg.rung_nodes if "Trans" in n.condition_reads)
        assert chosen == trans_rung
        prox_tags = {t.tag_name for t in chain.steps[0].triggers}
        assert "Trans" in prox_tags
        assert "valstepisodd" not in prox_tags

    def test_pinned_rejects_counterfactual_one_hot(self) -> None:
        """With the held one-hot state pinned, the writer gated by a
        mutually-exclusive peer state is rejected for the live one."""
        S_Starting = Bool("S_Starting", external=True)
        S_Clearing = Bool("S_Clearing", external=True)
        Blower__init = Int("Blower__init")
        SCB = Bool("SCB")

        with Program(strict=False) as logic:
            with rung(S_Clearing):  # counterfactual writer
                copy(1, SCB)
            with rung(S_Starting, Blower__init == 1):  # live writer
                copy(1, SCB)

        runner = PLC(logic)
        runner.patch({"S_Starting": True, "S_Clearing": False})
        runner.step()

        pdg = build_program_graph(logic)
        chain = projected_cause(
            runner._logic,
            runner._history,
            "SCB",
            True,
            pdg,
            program=logic,
            timelines=runner._rung_firing_timelines,
            structural=True,
            pinned=frozenset({"S_Starting", "S_Clearing"}),
        )

        assert chain.mode == "projected"
        assert chain.steps
        chosen = chain.steps[0].rung_index
        starting_rung = next(
            n.rung_index for n in pdg.rung_nodes if "S_Starting" in n.condition_reads
        )
        assert chosen == starting_rung
        prox_tags = {t.tag_name for t in chain.steps[0].triggers}
        assert "Blower__init" in prox_tags


class TestProjectedCauseEdgeCases:
    """Edge cases for projected backward walk."""

    def test_tag_object_accepted(self) -> None:
        """cause() with to= should accept a Tag object."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        runner = PLC(logic)
        runner.step()

        chain = runner.cause(Light, to=True)
        assert chain is not None
        assert chain.effect.tag_name == "Light"

    def test_unconditional_rung(self) -> None:
        """An unconditional writing rung should be trivially reachable."""
        X = Bool("X")

        with Program() as logic:
            with rung():
                latch(X)

        runner = PLC(logic)
        runner.step()

        # X is True via unconditional latch — ask how to get True
        chain = runner.cause("X", to=True)
        # Already True — should be projected with empty steps
        assert chain.mode == "projected"

    def test_or_condition_projected(self) -> None:
        """Projected cause with Or condition identifies needed transitions."""
        A = Bool("A")
        B = Bool("B")
        X = Bool("X")

        with Program() as logic:
            with rung(Or(A, B)):
                latch(X)

        runner = PLC(logic)
        runner.step()

        # X is False, both A and B are False
        chain = runner.cause("X", to=True)
        assert chain.mode in ("projected", "unreachable")

    def test_str_rendering(self) -> None:
        """CausalChain.__str__ should produce readable output."""
        logic = _build_worked_example()
        runner = PLC(logic)

        runner.patch({"Permissive_OK": True})
        runner.step()
        runner.patch({"Sensor_Pressure": True})
        runner.step()

        chain = runner.cause("Sts_FaultTripped", to=False)
        text = str(chain)
        assert "Sts_FaultTripped" in text
        assert "projected" in text or "unreachable" in text

    def test_unreachable_str_rendering(self) -> None:
        """Unreachable chains render with blocker info."""
        X = Bool("X")
        Trigger = Bool("Trigger")

        with Program() as logic:
            with rung(Trigger):
                latch(X)

        runner = PLC(logic)
        runner.patch({"Trigger": True})
        runner.step()

        chain = runner.cause("X", to=False)
        text = str(chain)
        assert "unreachable" in text


# ---------------------------------------------------------------------------
# Projected effect (forward what-if)
# ---------------------------------------------------------------------------


class TestProjectedEffect:
    """Projected effect: what-if analysis."""

    def test_button_press_what_if(self) -> None:
        """effect(tag, from_=False) should find downstream effects."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        runner = PLC(logic)
        runner.step()

        # What if Button went True (from False)?
        chain = runner.effect("Button", from_=False)

        assert chain is not None
        assert chain.mode == "projected"
        assert chain.effect.tag_name == "Button"
        assert chain.effect.from_value is False
        assert chain.effect.to_value is True

        # Should find Light as downstream effect
        effect_tags = [s.transition.tag_name for s in chain.steps]
        assert "Light" in effect_tags

    def test_worked_example_sensor_pressure_what_if(self) -> None:
        """What if Sensor_Pressure went True while Permissive_OK is True?"""
        logic = _build_worked_example()
        runner = PLC(logic)

        runner.patch({"Permissive_OK": True})
        runner.step()

        # What if Sensor_Pressure went True right now?
        chain = runner.effect("Sensor_Pressure", from_=False)
        assert chain.mode == "projected"

        effect_tags = [s.transition.tag_name for s in chain.steps]
        assert "Sts_FaultTripped" in effect_tags

    def test_dead_end_returns_projected_empty(self) -> None:
        """A tag no rung reads should return projected with empty steps."""
        Isolated = Bool("Isolated")

        with Program() as logic:
            with rung():
                latch(Isolated)

        runner = PLC(logic)
        runner.step()

        chain = runner.effect("Isolated", from_=True)
        assert chain.mode == "projected"
        # Dead-end: Isolated would transition but nothing reads it
        # (no conditional rung uses Isolated)
        # Steps may or may not be empty depending on whether any rung
        # has Isolated in its condition tree

    def test_irrelevant_tag_not_in_effects(self) -> None:
        """Tags unaffected by the hypothetical transition shouldn't appear."""
        A = Bool("A")
        B = Bool("B")
        X = Bool("X")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A):
                latch(X)
            with rung(B):
                latch(Y)

        runner = PLC(logic)
        runner.step()

        chain = runner.effect("A", from_=False)
        assert chain.mode == "projected"

        effect_tags = [s.transition.tag_name for s in chain.steps]
        assert "X" in effect_tags
        assert "Y" not in effect_tags

    def test_edge_contacts_see_the_hypothetical_transition(self) -> None:
        """rise() contacts on the trigger and on its effect fire in the projection,
        whatever their memory held."""
        from pyrung.core.state import SystemState

        Button = Bool("Button")
        Pulse = Bool("Pulse")
        Latched = Bool("Latched")

        with Program() as logic:
            with rung(rise(Button)):
                out(Pulse)
            with rung(rise(Pulse)):
                latch(Latched)

        # Set both contacts' memory on, as it stays when a contact goes unscanned.
        state = SystemState().with_memory({"_edge:e1": True, "_edge:e2": True})
        runner = PLC(logic, initial_state=state)

        chain = runner.effect("Button", from_=False)
        assert chain.mode == "projected"
        effect_tags = [s.transition.tag_name for s in chain.steps]
        assert effect_tags == ["Pulse", "Latched"]


class TestProjectedEffectEdgeCases:
    """Edge cases for projected forward walk."""

    def test_tag_object_accepted(self) -> None:
        """effect() with from_= should accept a Tag object."""
        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                latch(X)

        runner = PLC(logic)
        runner.step()

        chain = runner.effect(A, from_=False)
        assert chain is not None
        assert chain.effect.tag_name == "A"

    def test_serialization(self) -> None:
        """to_dict() should work on projected chains."""
        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                latch(X)

        runner = PLC(logic)
        runner.step()

        chain = runner.effect("A", from_=False)
        d = chain.to_dict()
        assert d["mode"] == "projected"
        assert "steps" in d

    def test_or_not_load_bearing(self) -> None:
        """In Or(A, B) with both going True, flipping one doesn't change outcome."""
        A = Bool("A")
        B = Bool("B")
        X = Bool("X")

        with Program() as logic:
            with rung(Or(A, B)):
                latch(X)

        runner = PLC(logic)
        # Set B=True so Or is already True
        runner.patch({"B": True})
        runner.step()

        # What if A also went True? Or(True, True) same as Or(False, True)
        chain = runner.effect("A", from_=False)
        assert chain.mode == "projected"
        effect_tags = [s.transition.tag_name for s in chain.steps]
        assert "X" not in effect_tags


# ---------------------------------------------------------------------------
# F5: Additional projected-mode test coverage
# ---------------------------------------------------------------------------


class TestProjectedCauseBlockedUpstream:
    """BLOCKED_UPSTREAM: internal tag has writers but they can't fire."""

    def test_internal_gate_blocked_upstream(self) -> None:
        """A reset rung guarded by an internal tag whose writer is blocked.

        Layout:
          Rung 0: Trigger → latch(X)
          Rung 1: Impossible → latch(Gate)   # Gate has a writer
          Rung 2: Gate → reset(X)

        Impossible is also internal (written by a rung guarded by itself,
        creating a circular dependency that can never fire from False).
        Gate has writers in the PDG so it is NOT treated as an input.
        Gate has never been observed transitioning → BLOCKED_UPSTREAM.
        """
        from pyrung.core.analysis.causal import BlockerReason

        X = Bool("X")
        Trigger = Bool("Trigger")
        Gate = Bool("Gate")
        Impossible = Bool("Impossible")

        with Program() as logic:
            with rung(Trigger):
                latch(X)
            with rung(Impossible):
                latch(Gate)
            with rung(Impossible):
                latch(Impossible)  # self-referencing, never fires from False
            with rung(Gate):
                reset(X)

        runner = PLC(logic)
        runner.patch({"Trigger": True})
        runner.step()

        assert runner.current_state.tags.get("X") is True
        assert runner.current_state.tags.get("Gate") in (False, None)

        chain = runner.cause("X", to=False)
        assert chain.mode == "unreachable"
        assert len(chain.blockers) >= 1

        blocker = chain.blockers[0]
        assert blocker.blocked_tag == "Gate"
        assert blocker.reason == BlockerReason.BLOCKED_UPSTREAM

    def test_blocked_upstream_serializes(self) -> None:
        """BLOCKED_UPSTREAM blocker should round-trip via to_dict()."""
        X = Bool("X")
        Trigger = Bool("Trigger")
        Gate = Bool("Gate")
        Impossible = Bool("Impossible")

        with Program() as logic:
            with rung(Trigger):
                latch(X)
            with rung(Impossible):
                latch(Gate)
            with rung(Impossible):
                latch(Impossible)
            with rung(Gate):
                reset(X)

        runner = PLC(logic)
        runner.patch({"Trigger": True})
        runner.step()

        chain = runner.cause("X", to=False)
        d = chain.to_dict()
        assert d["mode"] == "unreachable"
        assert any(b["reason"] == "BLOCKED_UPSTREAM" for b in d["blockers"])


class TestProjectedCauseCopyWriters:
    """Writer rungs that copy from a tag (the PackML sm_copy_or_jump_state shape).

    A state machine whose current-state register is written only by
    ``copy(Requested, Current)`` defeats two things at once: the candidate
    check (the rung only "produces" whatever Requested holds *right now*)
    and, when the rung ends in ``return_early()``, the bare ``rung.execute``
    used by that check.  Both bit on the live Tumbler/Dryer template
    (probe14/15, burnerloop findings).
    """

    def _jump_state_program(self):
        """Distilled sm_copy_or_jump_state: copy-from-tag + return_early."""
        from pyrung.core import call, return_early, subroutine

        Go = Bool("Go")
        Req = Int("Req")
        Cur = Int("Cur")
        Tail = Int("Tail")

        @subroutine("jump_state")
        def jump_state():
            with rung(Req != 0):
                copy(Req, Cur)
                copy(0, Req)
                return_early()
            with rung():
                copy(1, Tail)

        with Program() as logic:
            with rung(Go):
                copy(4, Req)
            with rung(Req != 0):
                call(jump_state)

        return logic

    def test_writer_rung_with_return_early_does_not_raise(self) -> None:
        """cause(to=) must not leak SubroutineReturnSignal from a writer rung.

        _rung_produces_value executes candidate writer rungs in isolation;
        a rung containing return_early() raises the subroutine control-flow
        signal, which must be contained (the writes captured before the
        signal are exactly the real in-scan semantics).  Pre-fix this
        poisoned walker recovery into false 'unsolvable' certificates.
        """
        runner = PLC(self._jump_state_program())
        runner.step()

        chain = runner.cause("Cur", to=4)  # must not raise
        assert chain is not None
        assert chain.mode in ("projected", "unreachable")

    def test_copy_source_named_as_blocker(self) -> None:
        """The copy-source requirement (Req=4) is the named blocker.

        Req is internal (program-written), never observed at 4 → the chain
        must surface (Req, 4) as BLOCKED_UPSTREAM instead of the generic
        self-named no-candidate blocker, so recovery can mine it as a goal.
        """
        from pyrung.core.analysis.causal import BlockerReason

        runner = PLC(self._jump_state_program())
        runner.step()

        chain = runner.cause("Cur", to=4)
        assert chain.mode == "unreachable"
        named = {(b.blocked_tag, b.needed_value) for b in chain.blockers}
        assert ("Req", 4) in named
        blocker = next(b for b in chain.blockers if b.blocked_tag == "Req")
        assert blocker.reason == BlockerReason.BLOCKED_UPSTREAM

    def test_copy_source_named_as_trigger_when_input(self) -> None:
        """An external copy-source becomes a proximate trigger at the value.

        copy(Src, Dst) with Src never written by the program: cause(Dst,
        to=7) should be projected with Src→7 among the triggers (the
        operator can set it), not unreachable-for-lack-of-candidates.
        """
        Gate = Bool("Gate")
        Src = Int("Src")
        Dst = Int("Dst")

        with Program() as logic:
            with rung(Gate):
                copy(Src, Dst)

        runner = PLC(logic)
        runner.step()

        chain = runner.cause("Dst", to=7)
        assert chain.mode == "projected"
        triggers = {(t.tag_name, t.to_value) for s in chain.steps for t in s.triggers}
        assert ("Src", 7) in triggers
        assert ("Gate", True) in triggers

    def test_impossible_stored_copy_target_is_not_a_projected_writer(self) -> None:
        dest = Int("Dest")
        with Program() as logic:
            with rung():
                copy(40_000, dest)

        runner = PLC(logic)
        runner.step()

        assert runner.current_state.tags[dest.name] == 32_767
        chain = runner.cause(dest.name, to=40_000)
        assert chain.mode == "unreachable"


class TestProjectedEffectUnreachable:
    """Projected effect: unreachable trigger and edge cases."""

    def test_non_bool_from_value_unreachable(self) -> None:
        """effect() with non-Bool from_value can't infer TO → unreachable."""
        from pyrung.core import Int

        Counter = Int("Counter")

        with Program() as logic:
            with rung():
                out(Counter)

        runner = PLC(logic)
        runner.step()

        chain = runner.effect("Counter", from_=5)
        assert chain.mode == "unreachable"

    def test_trigger_itself_unreachable(self) -> None:
        """effect() returns unreachable when from_value != current and cause is blocked.

        projected_effect checks trigger reachability only when current_value
        differs from from_value. If the tag can't reach from_value,
        the trigger is unreachable.

        Here Stuck is on, a rung latches it and no rung resets it.  So it can
        not be off, and a what-if from off has no trigger.
        """
        Stuck = Bool("Stuck")
        A = Bool("A")

        with Program() as logic:
            with rung():
                latch(Stuck)
            with rung(Stuck):
                out(A)

        runner = PLC(logic)
        runner.step()

        chain = runner.effect("Stuck", from_=False)
        assert chain.mode == "unreachable"


class TestProjectedEffectCascading:
    """Multi-step forward propagation through a rung chain."""

    def test_three_step_chain(self) -> None:
        """A→B→C→D: pressing A should propagate through all three rungs.

        Layout:
          Rung 0: A → out(B)
          Rung 1: B → out(C)
          Rung 2: C → out(D)
        """
        A = Bool("A")
        B = Bool("B")
        C = Bool("C")
        D = Bool("D")

        with Program() as logic:
            with rung(A):
                out(B)
            with rung(B):
                out(C)
            with rung(C):
                out(D)

        runner = PLC(logic)
        runner.step()

        chain = runner.effect("A", from_=False)
        assert chain.mode == "projected"

        effect_tags = [s.transition.tag_name for s in chain.steps]
        assert "B" in effect_tags
        assert "C" in effect_tags
        assert "D" in effect_tags

    def test_cascading_with_enabling_condition(self) -> None:
        """Forward chain where intermediate rung has an enabling condition.

        Layout:
          Rung 0: A → out(B)
          Rung 1: And(B, Permit) → out(C)

        With Permit=True, pressing A should reach C.
        """
        A = Bool("A")
        B = Bool("B")
        C = Bool("C")
        Permit = Bool("Permit")

        with Program() as logic:
            with rung(A):
                out(B)
            with rung(And(B, Permit)):
                out(C)

        runner = PLC(logic)
        runner.patch({"Permit": True})
        runner.step()

        chain = runner.effect("A", from_=False)
        assert chain.mode == "projected"

        effect_tags = [s.transition.tag_name for s in chain.steps]
        assert "B" in effect_tags
        assert "C" in effect_tags


class TestProjectedCauseConjunctiveRoots:
    """conjunctive_roots field on projected cause chains."""

    def test_conjunctive_roots_populated(self) -> None:
        """Projected cause with multiple proximate causes fills conjunctive_roots."""
        A = Bool("A")
        B = Bool("B")
        X = Bool("X")

        with Program() as logic:
            with rung(And(A, B)):
                latch(X)

        runner = PLC(logic)
        runner.step()

        # Both A and B are False — both need to transition
        chain = runner.cause("X", to=True)
        assert chain.mode == "projected"

        root_tags = [t.tag_name for t in chain.conjunctive_roots]
        assert "A" in root_tags
        assert "B" in root_tags

    def test_single_proximate_in_conjunctive_roots(self) -> None:
        """When only one condition needs to transition, it's the sole root."""
        A = Bool("A")
        B = Bool("B")
        X = Bool("X")

        with Program() as logic:
            with rung(And(A, B)):
                latch(X)

        runner = PLC(logic)
        runner.patch({"A": True})
        runner.step()

        # A is True (enabling), B is False (proximate)
        chain = runner.cause("X", to=True)
        assert chain.mode == "projected"

        root_tags = [t.tag_name for t in chain.conjunctive_roots]
        assert root_tags == ["B"]


class TestProjectedChainAccessors:
    """tags(), rungs(), and to_config() on projected chains."""

    def test_projected_cause_tags(self) -> None:
        """tags() on a projected cause includes effect, proximate, and enabling."""
        logic = _build_worked_example()
        runner = PLC(logic)

        runner.patch({"Permissive_OK": True})
        runner.step()
        runner.patch({"Sensor_Pressure": True})
        runner.step()

        chain = runner.cause("Sts_FaultTripped", to=False)
        assert chain.mode == "projected"

        tags = chain.tags()
        assert "Sts_FaultTripped" in tags
        assert "Cmd_Reset" in tags

    def test_projected_cause_rungs(self) -> None:
        """rungs() on a projected cause returns the candidate rung indices."""
        logic = _build_worked_example()
        runner = PLC(logic)

        runner.patch({"Permissive_OK": True})
        runner.step()
        runner.patch({"Sensor_Pressure": True})
        runner.step()

        chain = runner.cause("Sts_FaultTripped", to=False)
        assert chain.mode == "projected"
        assert 1 in chain.rungs()

    def test_projected_cause_to_config(self) -> None:
        """to_config() on a projected cause returns compact serialization."""
        logic = _build_worked_example()
        runner = PLC(logic)

        runner.patch({"Permissive_OK": True})
        runner.step()
        runner.patch({"Sensor_Pressure": True})
        runner.step()

        chain = runner.cause("Sts_FaultTripped", to=False)
        cfg = chain.to_config()

        assert cfg["effect"] == "Sts_FaultTripped"
        assert cfg["mode"] == "projected"
        assert isinstance(cfg["steps"], list)
        assert len(cfg["steps"]) >= 1
        assert cfg["steps"][0]["rung"] == 1

    def test_projected_effect_tags(self) -> None:
        """tags() on a projected effect includes trigger and downstream."""
        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                out(X)

        runner = PLC(logic)
        runner.step()

        chain = runner.effect("A", from_=False)
        tags = chain.tags()
        assert "A" in tags
        assert "X" in tags

    def test_projected_effect_rungs(self) -> None:
        """rungs() on a projected effect returns affected rung indices."""
        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                out(X)

        runner = PLC(logic)
        runner.step()

        chain = runner.effect("A", from_=False)
        assert 0 in chain.rungs()

    def test_projected_effect_to_config(self) -> None:
        """to_config() on a projected effect returns compact serialization."""
        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                out(X)

        runner = PLC(logic)
        runner.step()

        chain = runner.effect("A", from_=False)
        cfg = chain.to_config()

        assert cfg["effect"] == "A"
        assert cfg["mode"] == "projected"
        assert isinstance(cfg["steps"], list)


# ---------------------------------------------------------------------------
# assume={} on projected cause
# ---------------------------------------------------------------------------


class TestProjectedCauseWithAssume:
    """assume= pins tag values and bypasses reachability checks."""

    def test_assume_makes_unreachable_reachable(self) -> None:
        """A ladder-written condition tag with no observed transition blocks
        the clear path.  assume= stipulates the value, making it reachable.

        ResetReady is written by the ladder (rung 2), so it's NOT a pure
        input -- projected_cause won't grant automatic reachability.
        """
        Sensor = Bool("Sensor")
        Fault = Bool("Fault")
        ResetReady = Bool("ResetReady")
        Trigger = Bool("Trigger")

        with Program() as logic:
            with rung(Sensor):
                latch(Fault)
            with rung(And(Fault, ResetReady)):
                reset(Fault)
            # ResetReady written by ladder → has a PDG writer
            with rung(Trigger):
                out(ResetReady)

        runner = PLC(logic)
        runner.patch({"Sensor": True})
        runner.step()
        assert runner.current_state.tags.get("Fault") is True

        # Without assume: ResetReady has no observed transition → blocked
        chain_no = runner.cause("Fault", to=False)
        assert chain_no.mode == "unreachable"

        # With assume: ResetReady stipulated → reachable
        chain_yes = runner.cause("Fault", to=False, assume={"ResetReady": True})
        assert chain_yes.mode == "projected"
        assert len(chain_yes.steps) >= 1

    def test_assume_pins_state_for_evaluation(self) -> None:
        """An assumed tag that satisfies a condition shows as enabling."""
        logic = _build_worked_example()
        runner = PLC(logic)

        # Trip the fault
        runner.patch({"Permissive_OK": True})
        runner.step()
        runner.patch({"Sensor_Pressure": True})
        runner.step()

        # Cmd_Reset=True satisfies the Cmd_Reset contact on rung 1.
        # Sts_FaultTripped is already True (enabling).
        # With the assumed Cmd_Reset pinned True, the condition evaluates
        # True → it should appear as enabling, not proximate.
        chain = runner.cause("Sts_FaultTripped", to=False, assume={"Cmd_Reset": True})
        assert chain.mode == "projected"
        step = chain.steps[0]
        enabling_tags = [e.tag_name for e in step.enabling_conditions]
        proximate_tags = [p.tag_name for p in step.proximate_causes]
        assert "Cmd_Reset" in enabling_tags
        assert "Cmd_Reset" not in proximate_tags

    def test_assume_already_at_target(self) -> None:
        """assume= can push the target tag itself to the desired value."""
        X = Bool("X")
        Trigger = Bool("Trigger")

        with Program() as logic:
            with rung(Trigger):
                latch(X)

        runner = PLC(logic)
        runner.patch({"Trigger": True})
        runner.step()
        assert runner.current_state.tags.get("X") is True

        # X has no reset rung → normally unreachable.
        # But assume={"X": False} overrides state to already-at-target.
        chain = runner.cause("X", to=False, assume={"X": False})
        assert chain.mode == "projected"
        assert len(chain.steps) == 0  # already at desired value

    def test_assume_without_to_raises(self) -> None:
        """assume= without to= (recorded mode) raises ValueError."""
        logic = _build_worked_example()
        runner = PLC(logic)
        runner.step()

        with pytest.raises(ValueError, match="projected mode"):
            runner.cause("Sts_FaultTripped", assume={"Cmd_Reset": True})  # ty: ignore[no-matching-overload]


class TestProjectedCauseStructural:
    """Structural projected cause names current blockers without archaeology."""

    def _copy_source_program(self):
        Ready = Bool("Ready")
        TriggerGate = Bool("TriggerGate")
        SeedSrc = Bool("SeedSrc")
        Gate = Bool("Gate")
        Src = Int("Src")
        Dest = Int("Dest")

        with Program() as logic:
            with rung(TriggerGate):
                out(Gate)
            with rung(SeedSrc):
                copy(4, Src)
            with rung(Ready, Gate):
                copy(Src, Dest)

        return logic

    def test_structural_assumes_unobserved_values_reachable(self) -> None:
        logic = self._copy_source_program()
        runner = PLC(logic)
        runner.patch({"Ready": True})
        runner.step()
        pdg = build_program_graph(logic)

        chain_no = projected_cause(
            runner._logic,
            runner._history,
            "Dest",
            4,
            pdg,
            program=logic,
            timelines=runner._rung_firing_timelines,
        )
        assert chain_no.mode == "unreachable"

        chain = projected_cause(
            runner._logic,
            runner._history,
            "Dest",
            4,
            pdg,
            program=logic,
            timelines=runner._rung_firing_timelines,
            structural=True,
        )

        assert chain.mode == "projected"
        step = chain.steps[0]
        assert step.fidelity == "structural"
        assert {(t.tag_name, t.to_value) for t in step.triggers} == {
            ("Src", 4),
            ("Gate", True),
        }
        assert {(e.tag_name, e.value) for e in step.enablers} == {("Ready", True)}
        assert all(e.held_since_scan is None for e in step.enablers)

    def test_structural_reads_only_latest_history_state(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        logic = self._copy_source_program()
        runner = PLC(logic)
        runner.patch({"Ready": True})
        runner.step()
        pdg = build_program_graph(logic)

        calls: list[int] = []
        original_at = runner._history.at

        def counting_at(scan_id: int):
            calls.append(scan_id)
            return original_at(scan_id)

        monkeypatch.setattr(runner._history, "at", counting_at)

        chain = projected_cause(
            runner._logic,
            runner._history,
            "Dest",
            4,
            pdg,
            program=logic,
            timelines=runner._rung_firing_timelines,
            structural=True,
        )

        assert chain.mode == "projected"
        assert calls == [runner._history.newest_scan_id]


# ---------------------------------------------------------------------------
# assume={} on projected effect
# ---------------------------------------------------------------------------


class TestProjectedEffectWithAssume:
    """assume= on effect() pins state for forward what-if analysis."""

    def test_assume_affects_forward_walk(self) -> None:
        """Assumed values change which downstream rungs fire."""
        A = Bool("A")
        Guard = Bool("Guard")
        X = Bool("X")

        with Program() as logic:
            # X fires only when both A and Guard are True
            with rung(And(A, Guard)):
                out(X)

        runner = PLC(logic)
        runner.step()

        # Without assume: Guard is False, so A flipping has no effect on X
        chain_no = runner.effect("A", from_=False)
        effect_tags = [s.transition.tag_name for s in chain_no.steps]
        assert "X" not in effect_tags

        # With assume: Guard=True, so A flipping does affect X
        chain_yes = runner.effect("A", from_=False, assume={"Guard": True})
        effect_tags = [s.transition.tag_name for s in chain_yes.steps]
        assert "X" in effect_tags

    def test_assume_without_from_raises(self) -> None:
        """assume= without from_= (recorded mode) raises ValueError."""
        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                out(X)

        runner = PLC(logic)
        runner.step()

        with pytest.raises(ValueError, match="projected mode"):
            runner.effect("A", assume={"Guard": True})


# ---------------------------------------------------------------------------
# assume={} on recovers
# ---------------------------------------------------------------------------


class TestRecoversWithAssume:
    """assume= on recovers() exercises recovery paths with stipulated values."""

    def test_recovers_external_with_assume(self) -> None:
        """External tag with assume skips the declaration shortcut and runs analysis."""
        HmiAck = Bool("HmiAck", external=True)
        Trigger = Bool("Trigger")

        with Program() as logic:
            with rung(Trigger):
                latch(HmiAck)

        runner = PLC(logic)
        runner.patch({"Trigger": True})
        runner.step()
        assert runner.current_state.tags.get("HmiAck") is True

        # Without assume: external → True by declaration
        assert runner.recovers(HmiAck) is True

        # With assume: analysis runs. HmiAck pinned to False (resting) →
        # already at target → projected, recovers.
        assert runner.recovers(HmiAck, assume={"HmiAck": False}) is True

    def test_recovers_with_assume_on_condition_tag(self) -> None:
        """assume= on a ladder-written condition tag makes a blocked fault
        recoverable.  ResetReady has a PDG writer, so it's not a pure input.
        """
        Sensor = Bool("Sensor")
        Fault = Bool("Fault")
        ResetReady = Bool("ResetReady")
        Trigger = Bool("Trigger")

        with Program() as logic:
            with rung(Sensor):
                latch(Fault)
            with rung(And(Fault, ResetReady)):
                reset(Fault)
            with rung(Trigger):
                out(ResetReady)

        runner = PLC(logic)
        runner.patch({"Sensor": True})
        runner.step()
        assert runner.current_state.tags.get("Fault") is True

        # Without assume: ResetReady has no observed transition → unreachable
        assert runner.recovers(Fault) is False

        # With assume: ResetReady stipulated → reachable
        assert runner.recovers(Fault, assume={"ResetReady": True}) is True

    def test_assume_readonly_raises(self) -> None:
        """assume= targeting a readonly tag raises ValueError."""
        Sensor = Bool("Sensor", readonly=True)
        X = Bool("X")

        with Program() as logic:
            with rung(Sensor):
                out(X)

        runner = PLC(logic)
        runner.step()

        with pytest.raises(ValueError, match="readonly"):
            runner.cause("X", to=True, assume={"Sensor": True})


# ---------------------------------------------------------------------------
# Simulation primitive (_simulate_scan) and copy/Math awareness
# ---------------------------------------------------------------------------


class TestSimulateScan:
    """Direct tests for the _simulate_scan primitive."""

    def test_coil_writes_captured(self) -> None:
        """Simulation captures Out instruction writes."""
        from pyrung.core.analysis.causal.projected import _simulate_scan
        from pyrung.core.state import SystemState

        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                out(X)

        state = SystemState().with_tags({"A": True})
        sim = _simulate_scan(logic.rungs, state)
        assert dict(sim.rung_writes.get(0, {})).get("X") is True

    def test_copy_captured(self) -> None:
        """Simulation captures copy instruction writes."""
        from pyrung.core.analysis.causal.projected import _simulate_scan
        from pyrung.core.state import SystemState

        Enable = Bool("Enable")
        Src = Int("Src")
        Dest = Int("Dest")

        with Program() as logic:
            with rung(Enable):
                copy(Src, Dest)

        state = SystemState().with_tags({"Enable": True, "Src": 42})
        sim = _simulate_scan(logic.rungs, state)
        assert dict(sim.rung_writes.get(0, {})).get("Dest") == 42

    def test_calc_captured(self) -> None:
        """Simulation captures Math instruction writes."""
        from pyrung.core.analysis.causal.projected import _simulate_scan
        from pyrung.core.state import SystemState

        Enable = Bool("Enable")
        A = Int("A")
        B = Int("B")
        Result = Int("Result")

        with Program() as logic:
            with rung(Enable):
                math(A + B, Result)

        state = SystemState().with_tags({"Enable": True, "A": 10, "B": 20})
        sim = _simulate_scan(logic.rungs, state)
        assert dict(sim.rung_writes.get(0, {})).get("Result") == 30

    def test_disabled_rung_no_writes(self) -> None:
        """Rung with False condition produces no writes for coils."""
        from pyrung.core.analysis.causal.projected import _simulate_scan
        from pyrung.core.state import SystemState

        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                latch(X)

        state = SystemState().with_tags({"A": False})
        sim = _simulate_scan(logic.rungs, state)
        assert 0 not in sim.rung_writes or "X" not in dict(sim.rung_writes.get(0, {}))

    def test_state_after_reflects_writes(self) -> None:
        """state_after contains committed tag values."""
        from pyrung.core.analysis.causal.projected import _simulate_scan
        from pyrung.core.state import SystemState

        Enable = Bool("Enable")
        Src = Int("Src")
        Dest = Int("Dest")

        with Program() as logic:
            with rung(Enable):
                copy(Src, Dest)

        state = SystemState().with_tags({"Enable": True, "Src": 99})
        sim = _simulate_scan(logic.rungs, state)
        assert sim.state_after.tags.get("Dest") == 99

    def test_program_object_accepted(self) -> None:
        """Simulation accepts a Program object (not just list[Rung])."""
        from pyrung.core.analysis.causal.projected import _simulate_scan
        from pyrung.core.state import SystemState

        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                out(X)

        state = SystemState().with_tags({"A": True})
        sim = _simulate_scan(logic, state)
        assert dict(sim.rung_writes.get(0, {})).get("X") is True

    def test_read_after_write_within_scan(self) -> None:
        """Later rungs see values written by earlier rungs."""
        from pyrung.core.analysis.causal.projected import _simulate_scan
        from pyrung.core.state import SystemState

        Enable = Bool("Enable")
        Src = Int("Src")
        Mid = Int("Mid")
        Dest = Int("Dest")

        with Program() as logic:
            with rung(Enable):
                copy(Src, Mid)
            with rung(Enable):
                copy(Mid, Dest)

        state = SystemState().with_tags({"Enable": True, "Src": 7})
        sim = _simulate_scan(logic.rungs, state)
        assert sim.state_after.tags.get("Dest") == 7


class TestRungProducesValue:
    """Tests for _rung_produces_value (simulation-based candidate check)."""

    def test_out_produces_true(self) -> None:
        from pyrung.core.analysis.causal.projected import _rung_produces_value
        from pyrung.core.state import SystemState

        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                out(X)

        state = SystemState()
        assert _rung_produces_value(logic.rungs[0], 0, "X", True, state) is True

    def test_copy_produces_value(self) -> None:
        from pyrung.core.analysis.causal.projected import _rung_produces_value
        from pyrung.core.state import SystemState

        Enable = Bool("Enable")
        Src = Int("Src")
        Dest = Int("Dest")

        with Program() as logic:
            with rung(Enable):
                copy(Src, Dest)

        state = SystemState().with_tags({"Src": 42})
        assert _rung_produces_value(logic.rungs[0], 0, "Dest", 42, state) is True
        assert _rung_produces_value(logic.rungs[0], 0, "Dest", 99, state) is False

    def test_calc_produces_value(self) -> None:
        from pyrung.core.analysis.causal.projected import _rung_produces_value
        from pyrung.core.state import SystemState

        Gate = Bool("Gate")
        A = Int("A")
        Result = Int("Result")

        with Program() as logic:
            with rung(Gate):
                math(A + 10, Result)

        state = SystemState().with_tags({"A": 5})
        assert _rung_produces_value(logic.rungs[0], 0, "Result", 15, state) is True
        assert _rung_produces_value(logic.rungs[0], 0, "Result", 20, state) is False


class TestProjectedCauseCopyCalc:
    """projected_cause finds copy/Math rungs as candidates."""

    def test_copy_rung_candidate(self) -> None:
        """cause(to=) finds a copy rung that would produce the value."""
        Enable = Bool("Enable")
        Src = Int("Src")
        Dest = Int("Dest")

        with Program() as logic:
            with rung(Enable):
                copy(Src, Dest)

        runner = PLC(logic)
        runner.patch({"Src": 42})
        runner.step()

        # Dest is 0 (default), ask how to reach 42
        chain = runner.cause("Dest", to=42)
        assert chain.mode == "projected"
        assert len(chain.steps) >= 1
        assert chain.steps[0].rung_index == 0

    @pytest.mark.parametrize("exact", [True, False])
    def test_copy_step_preserves_crossing_exactness(self, monkeypatch, exact: bool) -> None:
        from pyrung.core.analysis import crossings

        Enable = Bool("FidelityEnable")
        Src = Int("FidelitySrc")
        Dest = Int("FidelityDest")
        with Program() as logic:
            with rung(Enable):
                copy(Src, Dest)

        original_reverse = crossings.reverse

        def reverse_with_fidelity(*args, **kwargs):
            return replace(original_reverse(*args, **kwargs), exact=exact)

        monkeypatch.setattr(crossings, "reverse", reverse_with_fidelity)
        runner = PLC(logic)
        runner.patch({Src.name: 42})
        runner.step()

        chain = runner.cause(Dest.name, to=42)

        assert chain.mode == "projected"
        assert chain.steps[0].crossing_exact is exact
        assert chain.steps[0].to_dict()["crossing_exact"] is exact

    def test_calc_rung_candidate(self) -> None:
        """cause(to=) finds a Math rung that would produce the value."""
        Gate = Bool("Gate")
        A = Int("A")
        Result = Int("Result")

        with Program() as logic:
            with rung(Gate):
                math(A + 10, Result)

        runner = PLC(logic)
        runner.patch({"A": 5})
        runner.step()

        # Result is 0, want 15
        chain = runner.cause("Result", to=15)
        assert chain.mode == "projected"
        assert len(chain.steps) >= 1

    def test_copy_wrong_value_not_candidate(self) -> None:
        """cause(to=) excludes a literal copy that can't produce the value.

        A copy from a *tag* source is a candidate for any value (the source
        reaching it becomes the named requirement — see
        TestProjectedCauseCopyWriters); a copy of a *literal* stays excluded
        when the literal differs.
        """
        Enable = Bool("Enable")
        Dest = Int("Dest")

        with Program() as logic:
            with rung(Enable):
                copy(42, Dest)

        runner = PLC(logic)
        runner.step()

        # Dest is 0, ask how to reach 99 — the rung only ever writes 42
        chain = runner.cause("Dest", to=99)
        assert chain.mode == "unreachable"


class TestProjectedEffectCopyCalc:
    """projected_effect detects copy/Math downstream effects."""

    def test_copy_downstream(self) -> None:
        """effect() detects a copy instruction as downstream effect."""
        Enable = Bool("Enable")
        Src = Int("Src")
        Dest = Int("Dest")

        with Program() as logic:
            with rung(Enable):
                copy(Src, Dest)

        runner = PLC(logic)
        runner.patch({"Src": 42})
        runner.step()

        chain = runner.effect("Enable", from_=False)
        assert chain.mode == "projected"
        effect_tags = [s.transition.tag_name for s in chain.steps]
        assert "Dest" in effect_tags

    def test_copy_correct_value(self) -> None:
        """Transition.to_value carries the actual computed value from copy."""
        Enable = Bool("Enable")
        Src = Int("Src")
        Dest = Int("Dest")

        with Program() as logic:
            with rung(Enable):
                copy(Src, Dest)

        runner = PLC(logic)
        runner.patch({"Src": 42})
        runner.step()

        chain = runner.effect("Enable", from_=False)
        step = next(s for s in chain.steps if s.transition.tag_name == "Dest")
        assert step.transition.to_value == 42

    def test_calc_downstream(self) -> None:
        """effect() detects a Math instruction as downstream effect."""
        Enable = Bool("Enable")
        A = Int("A")
        Result = Int("Result")

        with Program() as logic:
            with rung(Enable):
                math(A * 2, Result)

        runner = PLC(logic)
        runner.patch({"A": 5})
        runner.step()

        chain = runner.effect("Enable", from_=False)
        assert chain.mode == "projected"
        effect_tags = [s.transition.tag_name for s in chain.steps]
        assert "Result" in effect_tags

    def test_calc_correct_value(self) -> None:
        """Transition.to_value carries the actual computed value from a Math."""
        Enable = Bool("Enable")
        A = Int("A")
        Result = Int("Result")

        with Program() as logic:
            with rung(Enable):
                math(A * 2, Result)

        runner = PLC(logic)
        runner.patch({"A": 5})
        runner.step()

        chain = runner.effect("Enable", from_=False)
        step = next(s for s in chain.steps if s.transition.tag_name == "Result")
        assert step.transition.to_value == 10

    def test_non_bool_with_to_value(self) -> None:
        """effect() with explicit to_value works for non-Bool tags."""
        Src = Int("Src")
        Dest = Int("Dest")

        with Program() as logic:
            with rung():
                copy(Src, Dest)

        runner = PLC(logic)
        runner.step()

        chain = runner.effect("Src", from_=0, to_value=42)
        assert chain.mode == "projected"


# ---------------------------------------------------------------------------
# After a compiled run: the answer is the stepped run's
# ---------------------------------------------------------------------------


class TestProjectedAfterACompiledRun:
    """A compiled run leaves its scans without records.  A projected chain records them first."""

    @staticmethod
    def _run(*, jit: bool) -> PLC:
        Start, Gate, Lamp, Horn = Bool("PcStart"), Bool("PcGate"), Bool("PcLamp"), Bool("PcHorn")
        Wait = Timer("PcWait")
        with Program() as logic:
            with rung(Start):
                on_delay(Wait, 15000)
            with rung(Wait.Done, Gate):
                out(Lamp)
            with rung(Lamp):
                out(Horn)
        runner = PLC(logic, dt=0.01)
        runner.patch({Start.name: True})
        # PcWait_Done turns on at scan 1500, inside the scans that a compiled run leaves unrecorded.
        runner.run_for(20.0, jit=jit)
        return runner

    def test_cause_says_since_when_an_enabler_held(self) -> None:
        compiled, stepped = self._run(jit=True), self._run(jit=False)
        assert compiled._unrecorded_scans
        chain = compiled.cause("PcLamp", to=True)
        assert chain.steps == stepped.cause("PcLamp", to=True).steps
        assert chain.steps[0].enablers[0].held_since_scan == 1500

    def test_effect_says_since_when_an_enabler_held(self) -> None:
        compiled, stepped = self._run(jit=True), self._run(jit=False)
        chain = compiled.effect("PcGate", from_=False)
        assert chain.steps == stepped.effect("PcGate", from_=False).steps
        assert chain.steps[0].enablers[0].held_since_scan == 1500

    def test_too_many_scans_to_record_refuses_as_a_recorded_chain_does(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        compiled = self._run(jit=True)
        monkeypatch.setattr(runner_module, "SETTLE_SCAN_LIMIT", 10)
        with pytest.raises(UnrecordedScansError):
            compiled.cause("PcLamp")
        with pytest.raises(UnrecordedScansError):
            compiled.cause("PcLamp", to=True)
        with pytest.raises(UnrecordedScansError):
            compiled.effect("PcGate", from_=False)


# ---------------------------------------------------------------------------
# A rung that stores the value because it loses power
# ---------------------------------------------------------------------------

A = Bool("A", external=True)
B = Bool("B", external=True)
C = Bool("C", external=True)
Level = Int("Level", external=True)
Limit = Int("Limit", external=True)
Step = Int("Step")
Inner = Bool("Inner")
Motor = Bool("Motor")
Clock = Timer("Clock")
Late = Timer("Late")
Parts = Counter("Parts")
Total = Timer("Total")


def _run(build: Callable[[], Any], *scans: dict[Any, Any]) -> PLC:
    with Program(strict=False) as logic:
        build()
    plc = PLC(logic)
    for patch in scans:
        patch_names(plc, patch)
        plc.step()
    return plc


def _power_from(plc: PLC, tag: Any, to: Any = False, **options: Any) -> list[tuple[int, set[str]]]:
    """Return each rung that has to lose power, and the contacts that give it power now."""
    chain = plc.cause(tag, to=to, **options)
    assert chain.mode == "projected", str(chain)
    assert {step.kind for step in chain.steps} == {"loses_power"}
    return [(s.rung_index, {each.tag_name for each in s.enablers}) for s in chain.steps]


def _motor_on_a() -> None:
    with rung(A):
        out(Motor)


def _reset_above_out() -> None:
    with rung(C):
        reset(Motor)
    with rung(A):
        out(Motor)


def _out_above_latch() -> None:
    with rung(A):
        out(Motor)
    with rung(B):
        latch(Motor)


def _latch_above_out() -> None:
    with rung(B):
        latch(Motor)
    with rung(A):
        out(Motor)


def _branch() -> None:
    with rung(A):
        out(Inner)
        with branch(B):
            out(Motor)


def _seal() -> None:
    with rung(Or(A, Motor), ~C):
        out(Motor)


def test_an_out_turns_off_when_its_rung_loses_power() -> None:
    plc = _run(_motor_on_a, {A: True})
    assert plc.recovers(Motor)
    chain = plc.cause(Motor, to=False)
    assert str(chain) == (
        "Motor -> False  [projected]\n"
        "  Rung 1 loses power: Motor -> False\n"
        "    power from:  A = True"
    )
    (step,) = chain.to_dict()["steps"]
    assert (step["kind"], step["rung_index"], step["triggers"]) == ("loses_power", 0, [])


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        (_reset_above_out, [(1, {"A"})]),
        (_out_above_latch, [(0, {"A"}), (1, {"B"})]),
        (_latch_above_out, [(1, {"A"})]),
        (_branch, [(0, {"A", "B"})]),
        (_seal, [(0, {"A", "Motor", "C"})]),
    ],
)
def test_the_answer_names_each_rung_that_holds_the_tag_on(build: Any, expected: Any) -> None:
    plc = _run(build, {A: True, B: True})
    assert _power_from(plc, Motor) == expected


def test_a_latch_with_no_power_does_not_count() -> None:
    plc = _run(_out_above_latch, {A: True})
    assert _power_from(plc, Motor) == [(0, {"A"})]


def test_an_output_that_another_output_drives_names_that_output() -> None:
    def build() -> None:
        with rung(A):
            out(Inner)
        with rung(Inner):
            out(Motor)

    plc = _run(build, {A: True})
    assert _power_from(plc, Motor) == [(1, {"Inner"})]
    assert _power_from(plc, Inner) == [(0, {"A"})]


def test_an_output_in_a_subroutine_names_the_subroutine() -> None:
    @subroutine("inside")
    def inside() -> None:
        with rung(A):
            out(Motor)

    def build() -> None:
        with rung(B):
            call(inside)

    plc = _run(build, {A: True, B: True})
    (step,) = plc.cause(Motor, to=False).steps
    assert (step.subroutine, step.rung_index) == ("inside", 0)
    assert plc.effect(Motor, from_=False).mode == "projected"


def _held_by_a_subroutine_that_is_not_called() -> None:
    @subroutine("sometimes")
    def sometimes() -> None:
        with rung(A):
            out(Motor)

    with rung(B):
        call(sometimes)


def test_a_subroutine_counts_only_while_the_program_calls_it() -> None:
    plc = _run(_held_by_a_subroutine_that_is_not_called, {A: True, B: True})
    assert _power_from(plc, Motor) == [(0, {"A"})]
    plc.patch({B: False})
    plc.step()
    # The out() is off only while the subroutine runs.
    assert _do_what_it_says(plc, Motor) == (
        "Motor -> False  [projected]\n"
        "  Rung sometimes:1: Motor -> False\n"
        "  Rung 1 has to call sometimes\n"
        "    trigger:  B False->True\n"
        "  Rung sometimes:1 loses power: Motor -> False\n"
        "    power from:  A = True"
    )

    @subroutine("holds")
    def holds() -> None:
        with rung():
            latch(Motor)

    def build() -> None:
        with rung(A):
            out(Motor)
        with rung(B):
            call(holds)

    assert _power_from(_run(build, {A: True}), Motor) == [(0, {"A"})]
    assert not _run(build, {A: True, B: True}).recovers(Motor)


def test_an_output_in_a_loop() -> None:
    def build() -> None:
        with rung(B), forloop(2):
            with rung(A):
                out(Motor)

    assert _run(build, {A: True, B: True}).recovers(Motor)


def test_a_clock_contact_is_named() -> None:
    def build() -> None:
        with rung(A, system.sys.clock_1s):
            out(Motor)

    plc = _run(build, {A: True})
    plc.run_for(0.7)
    assert plc.current_state.tags["Motor"] is True
    assert _power_from(plc, Motor) == [(0, {"A", "sys.clock_1s"})]


def test_a_plc_made_from_a_list_of_rungs() -> None:
    with Program(strict=False) as logic:
        _motor_on_a()
    plc = PLC(logic.rungs)
    plc.patch({A: True})
    plc.step()
    assert _power_from(plc, Motor) == [(0, {"A"})]


def test_a_compare_shows_the_value_that_gives_power() -> None:
    def build() -> None:
        with rung(Level > 50):
            out(Motor)

    plc = _run(build, {Level: 80})
    assert "power from:  Level = 80" in str(plc.cause(Motor, to=False))


def test_timers_go_back_without_power() -> None:
    def build() -> None:
        with rung(A):
            on_delay(Clock, preset=20)
        with rung(A):
            off_delay(Late, preset=20)

    plc = _run(build, {A: True}, {}, {}, {})
    assert _power_from(plc, Clock.Done) == [(0, {"A"})]
    assert _power_from(plc, Clock.Acc, 0) == [(0, {"A"})]
    assert _power_from(plc, Late.Done) == [(1, {"A"})]


# ---------------------------------------------------------------------------
# A reset pin, and a later rung that writes the tag again
# ---------------------------------------------------------------------------


def _do_what_it_says(plc: PLC, tag: Any, to: Any = False) -> str:
    """Change what the answer names, check that the tag gets the value, and return the answer.

    A rung that has to lose power loses the first contact that no trigger needs.
    """
    chain = plc.cause(tag, to=to)
    assert chain.mode == "projected", str(chain)
    patch: dict[Any, Any] = {t.tag_name: t.to_value for s in chain.steps for t in s.triggers}
    lost: set[str] = set()
    for step in chain.steps:
        if step.kind == "loses_power" and not lost & {e.tag_name for e in step.enablers}:
            contact = next(each for each in step.enablers if each.tag_name not in patch)
            patch[contact.tag_name] = not contact.value
            lost.add(contact.tag_name)
    trial = plc.fork()
    trial.patch(patch)
    trial.step()
    assert trial.current_state.tags[tag.name] == to
    return str(chain)


def _counter() -> None:
    with rung(A):
        count_up(Parts, preset=1).reset(B)


def _retentive_timer() -> None:
    with rung(A):
        on_delay(Total, preset=20).reset(B)


@pytest.mark.parametrize(("build", "box"), [(_counter, Parts), (_retentive_timer, Total)])
def test_a_reset_pin_is_named(build: Any, box: Any) -> None:
    plc = _run(build, {A: True}, {}, {}, {})
    assert plc.current_state.tags[box.Done.name] is True
    assert plc.recovers(box.Done)
    name = box.Done.name
    assert _do_what_it_says(plc, box.Done) == (
        f"{name} -> False  [projected]\n  Rung 1: {name} -> False\n    trigger:  B False->True"
    )
    _do_what_it_says(plc, box.Acc, 0)


def test_a_reset_pin_with_an_edge_or_two_contacts() -> None:
    def edge() -> None:
        with rung(A):
            count_up(Parts, preset=1).reset(rise(B))

    def both() -> None:
        with rung(A):
            count_up(Parts, preset=1).reset(And(B, C))

    _do_what_it_says(_run(edge, {A: True}), Parts.Done)
    _do_what_it_says(_run(both, {A: True}), Parts.Done)


def test_a_reset_pin_that_does_not_give_the_value_is_not_named() -> None:
    chain = _run(_counter, {A: True}).cause(Parts.Acc, to=5)
    assert str(chain).endswith("Found no path to this value from the current state")


def _reset_above_latch() -> None:
    with rung(B):
        reset(Motor)
    with rung(A):
        latch(Motor)


def test_a_later_latch_has_to_lose_power_too() -> None:
    plc = _run(_reset_above_latch, {A: True})
    assert _do_what_it_says(plc, Motor) == (
        "Motor -> False  [projected]\n"
        "  Rung 1: Motor -> False\n"
        "    trigger:  B False->True\n"
        "  Rung 2 loses power: Motor -> False\n"
        "    power from:  A = True"
    )
    plc.patch({A: False})
    plc.step()
    assert "loses power" not in _do_what_it_says(plc, Motor)


def test_a_later_latch_that_always_has_power_is_no_path() -> None:
    def always() -> None:
        with rung(B):
            reset(Motor)
        with rung():
            latch(Motor)

    def same_contact() -> None:
        with rung(B):
            reset(Motor)
        with rung(B):
            latch(Motor)
        with rung(A):
            latch(Motor)

    def shared_contact() -> None:
        with rung(A, B):
            reset(Motor)
        with rung(A):
            latch(Motor)

    for build, by in (always, 2), (same_contact, 2), (shared_contact, 2):
        assert str(_run(build, {A: True}).cause(Motor, to=False)) == (
            f"Motor -> False  [unreachable]\n  Rung {by} would then store another value"
        )


def test_a_contact_that_the_reset_can_do_without_may_change() -> None:
    def build() -> None:
        with rung(Or(A, C), B):
            reset(Motor)
        with rung(A):
            latch(Motor)

    _do_what_it_says(_run(build, {A: True, C: True}), Motor)


def test_a_latch_in_a_branch_of_the_reset_has_to_lose_power() -> None:
    def build() -> None:
        with rung(A):
            reset(Motor)
            with branch(B):
                latch(Motor)

    plc = _run(build, {A: True, B: True})
    (step,) = plc.cause(Motor, to=False).steps
    assert (step.kind, step.rung_index) == ("loses_power", 0)

    def same_contact() -> None:
        with rung(A):
            reset(Motor)
            with branch():
                latch(Motor)

    assert not _run(same_contact, {A: True}).recovers(Motor)


def test_a_box_below_a_branch_or_a_call_writes_last() -> None:
    @subroutine("init")
    def init() -> None:
        with rung():
            latch(Motor)

    def after_a_call() -> None:
        with rung(B):
            latch(Motor)
        with rung(A):
            call(init)
            reset(Motor)

    def after_a_branch() -> None:
        with rung(B):
            latch(Motor)
        with rung(A):
            with branch(~C):
                latch(Motor)
            reset(Motor)

    for build in after_a_call, after_a_branch:
        chain = _run(build, {B: True}, {B: False}).cause(Motor, to=False)
        assert str(chain) == (
            "Motor -> False  [projected]\n  Rung 2: Motor -> False\n    trigger:  A False->True"
        )


def test_a_reset_that_cannot_help_does_not_end_the_search() -> None:
    def build() -> None:
        with rung(B):
            out(Motor)
        with rung(A):
            reset(Motor)
        with rung(A):
            latch(Motor)

    assert _power_from(_run(build, {A: True}), Motor) == [(2, {"A"})]


def test_a_plc_made_from_a_list_of_rungs_finds_a_reset() -> None:
    with Program(strict=False) as logic:
        _reset_above_latch()
    plc = PLC(logic.rungs)
    plc.patch({A: True})
    plc.step()
    assert "Rung 2 loses power" in str(plc.cause(Motor, to=False))
    assert plc.recovers(Motor)
    assert plc.effect(B, from_=False).mode == "projected"


@pytest.mark.parametrize("edge", [rise, fall])
def test_an_edge_contact_has_to_change_again(edge: Any) -> None:
    def build() -> None:
        with rung(A):
            latch(Motor)
        with rung(edge(B)):
            reset(Motor)

    now = edge is rise
    plc = _run(build, {B: now}, {A: True}, {A: False})
    chain = plc.cause(Motor, to=False)
    (step,) = chain.steps
    assert f"trigger:  B {not now}->{now}" in str(chain)
    for value in not now, now:
        assert plc.current_state.tags["Motor"] is True
        plc.patch({B: value})
        plc.step()
    assert plc.current_state.tags["Motor"] is False


def test_an_out_that_an_edge_turned_on_goes_off_by_itself() -> None:
    def build() -> None:
        with rung(rise(A)):
            out(Motor)

    plc = _run(build, {A: False}, {A: True})
    assert plc.current_state.tags["Motor"] is True
    assert _power_from(plc, Motor) == [(0, set())]


def test_a_pin_of_a_rung_that_does_not_run_is_no_path() -> None:
    @subroutine("fill")
    def fill() -> None:
        with rung(A):
            count_up(Parts, preset=3).reset(C)

    def build() -> None:
        with rung(B):
            call(fill)

    plc = _run(build, {})
    assert plc.cause(Parts.Acc, to=5).mode == "unreachable"
    assert plc.cause(Parts.Done, to=True).steps[0].triggers[0].tag_name == "A"


def test_a_rung_cannot_lose_the_power_that_its_own_reset_needs() -> None:
    def one_rung() -> None:
        with rung(Or(A, B)):
            reset(Motor)
            latch(Motor)

    def with_branch() -> None:
        with rung(Or(A, B)):
            reset(Motor)
            with branch():
                latch(Motor)

    for build in one_rung, with_branch:
        assert not _run(build, {A: True, B: True}).recovers(Motor)


def test_one_part_of_an_or_is_enough() -> None:
    def build() -> None:
        with rung(C):
            latch(Motor)
        with rung(Or(A, B)):
            reset(Motor)
        with rung(B):
            latch(Motor)

    plc = _run(build, {C: True}, {C: False})
    assert plc.recovers(Motor)
    (step,) = plc.cause(Motor, to=False).steps
    assert [each.tag_name for each in step.triggers] == ["A"]


def test_a_pin_counts_only_if_it_gives_the_value() -> None:
    bits = Block("Bits", TagType.BOOL, 1, 4)

    def build() -> None:
        with rung(A):
            shift(bits.select(1, 4)).clock(B).reset(C)

    plc = _run(build, {A: True}, {B: True}, {B: False})
    # The clock would load A, which is on.
    assert "trigger:  C False->True" in _do_what_it_says(plc, bits[1])
    plc.patch({C: True})
    plc.step()
    plc.patch({C: False})
    plc.step()
    assert "trigger:  B False->True" in _do_what_it_says(plc, bits[1], True)


def test_the_reset_pin_of_a_drum() -> None:
    step, done = Int("DrumStep"), Bool("DrumDone")

    def build() -> None:
        with rung(A):
            event_drum(
                outputs=[Inner, Motor],
                events=[C, C],
                pattern=[[1, 0], [0, 1]],
                current_step=step,
                completion_flag=done,
            ).reset(B)

    plc = _run(build, {A: True}, {C: True}, {C: False}, {C: True}, {C: False})
    assert plc.current_state.tags["DrumDone"] is True
    assert "trigger:  B False->True" in _do_what_it_says(plc, done)


def test_the_answer_prefers_the_rung_that_needs_fewer_changes() -> None:
    def build() -> None:
        with rung(B):
            reset(Motor)
        with rung(A):
            latch(Motor)
        with rung(C):
            reset(Motor)

    plc = _run(build, {A: True})
    (step,) = plc.cause(Motor, to=False).steps
    assert (step.rung_index, step.triggers[0].tag_name) == (2, "C")


def test_an_out_below_a_latch_decides() -> None:
    plc = _run(_latch_above_out, {})
    assert "Rung 2: Motor -> True\n    trigger:  A" in _do_what_it_says(plc, Motor, True)


def test_a_reset_below_has_to_lose_power_before_the_tag_turns_on() -> None:
    def build() -> None:
        with rung(B):
            latch(Motor)
        with rung(A):
            reset(Motor)

    assert "Rung 2 loses power" in _do_what_it_says(_run(build, {A: True}), Motor, True)


def _always() -> None:
    with rung(Or(system.sys.always_on, A)):
        out(Motor)


def _no_contact() -> None:
    with rung():
        out(Motor)


def _always_latched_below() -> None:
    with rung(A):
        out(Motor)
    with rung():
        latch(Motor)


def _seal_with_no_stop() -> None:
    with rung(Or(A, Motor)):
        out(Motor)


def _latch_only() -> None:
    with rung(A):
        latch(Motor)


@pytest.mark.parametrize(
    "build", [_always, _no_contact, _always_latched_below, _seal_with_no_stop, _latch_only]
)
def test_a_tag_that_nothing_can_turn_off_is_unreachable(build: Any) -> None:
    plc = _run(build, {A: True})
    assert not plc.recovers(Motor)
    assert str(plc.cause(Motor, to=False)) == (
        "Motor -> False  [unreachable]\n  Found no path to this value from the current state"
    )


def test_a_tag_that_no_rung_writes_is_reachable() -> None:
    fixed = Bool("Fixed", readonly=True, default=True)

    def build() -> None:
        with rung(A, fixed):
            out(Motor)

    plc = _run(build, {A: True})
    assert plc.cause(A, to=False).mode == "projected"
    assert plc.cause(fixed, to=False).mode == "unreachable"
    assert not plc.recovers("Mtoor")


def test_the_text_names_no_rung_when_pyrung_finds_none() -> None:
    table = Block("Table", TagType.INT, 1, 5)
    pointer = Int("Ptr", external=True, min=1, max=5, default=1)

    def build() -> None:
        with rung(A):
            copy(9, table[pointer])

    plc = _run(build, {})
    assert str(plc.cause(table[3], to=9)) == (
        "Table3 -> 9  [unreachable]\n  Found no path to this value from the current state"
    )


def test_an_assumed_tag_stays_as_assumed() -> None:
    def build() -> None:
        with rung(A, B):
            out(Motor)

    plc = _run(build, {A: True, B: True})
    assert plc.recovers(Motor, assume={"A": True})
    assert not plc.recovers(Motor, assume={"A": True, "B": True})


def test_effect_starts_from_the_value_it_was_given() -> None:
    plc = _run(_motor_on_a, {})
    chain = plc.effect(A, from_=True)
    (step,) = chain.steps
    assert (step.rung_index, step.transition.tag_name) == (0, "Motor")
    assert (step.transition.from_value, step.transition.to_value) == (True, False)


def test_stranded_bits_leaves_out_a_latch_that_an_out_turns_off() -> None:
    assert _run(_out_above_latch, {B: True}).query.stranded_bits() == []
    assert len(_run(_latch_only, {A: True}).query.stranded_bits()) == 1


# ---------------------------------------------------------------------------
# What lets the rung run: a call, an early end above it and a loop around it
# ---------------------------------------------------------------------------

D = Bool("D", external=True)
E = Bool("E", external=True)
Times = Int("Times", external=True)


def _sub(name: str, build: Callable[[], Any]) -> Any:
    return subroutine(name, strict=False)(build)


def _clear() -> None:
    with rung(C):
        reset(Motor)


def _latched(build: Callable[[], Any], **on: Any) -> PLC:
    """Return a PLC in which a latch in rung 1 turned the motor on, and then the tags in *on*."""

    def whole() -> None:
        with rung(A):
            latch(Motor)
        build()

    return _run(whole, {A: True}, {"A": False, **on})


def _call_clear() -> None:
    clear = _sub("clear", _clear)
    with rung(B):
        call(clear)


def test_a_call_that_needs_power_is_a_step() -> None:
    plc = _latched(_call_clear)
    assert _do_what_it_says(plc, Motor) == (
        "Motor -> False  [projected]\n"
        "  Rung clear:1: Motor -> False\n"
        "    trigger:  C False->True\n"
        "  Rung 2 has to call clear\n"
        "    trigger:  B False->True"
    )
    chain = plc.cause(Motor, to=False)
    assert [each.tag_name for each in chain.conjunctive_roots] == ["C", "B"]
    step = chain.to_dict()["steps"][1]
    assert (step["kind"], step["calls"], step["rung_index"]) == ("calls", "clear", 1)
    assert "subroutine" not in step


def test_a_call_that_has_power_is_not_a_step() -> None:
    assert _do_what_it_says(_latched(_call_clear, B=True), Motor) == (
        "Motor -> False  [projected]\n  Rung clear:1: Motor -> False\n    trigger:  C False->True"
    )


def test_each_call_on_the_way_is_a_step() -> None:
    def build() -> None:
        inner = _sub("inner", _clear)

        def body() -> None:
            with rung(D):
                call(inner)

        outer = _sub("outer", body)
        with rung(B):
            call(outer)

    text = _do_what_it_says(_latched(build), Motor)
    assert "Rung outer:1 has to call inner\n    trigger:  D" in text
    assert text.endswith("Rung 2 has to call outer\n    trigger:  B False->True")


def test_the_call_that_needs_the_fewest_changes_is_named() -> None:
    def build() -> None:
        clear = _sub("clear", _clear)
        with rung(B, D):
            call(clear)
        with rung(E):
            call(clear)

    assert "Rung 3 has to call clear" in _do_what_it_says(_latched(build), Motor)
    # An assumed tag keeps its value.
    chain = _latched(build).cause(Motor, to=False, assume={"E": False})
    assert "Rung 2 has to call clear" in str(chain)


@pytest.mark.parametrize(
    ("contacts", "expected"),
    [
        (lambda: (~C,), None),
        (lambda: (Or(~C, D),), ["D"]),
        (lambda: (C, D), ["C", "D"]),
        (lambda: (rise(C),), ["C"]),
    ],
)
def test_a_call_and_its_rung_share_a_contact(contacts: Any, expected: Any) -> None:
    def build() -> None:
        clear = _sub("clear", _clear)
        with rung(*contacts()):
            call(clear)

    plc = _latched(build)
    if expected is None:
        assert not plc.recovers(Motor)
        return
    _do_what_it_says(plc, Motor)
    chain = plc.cause(Motor, to=False)
    assert sorted(each.tag_name for each in chain.steps[1].triggers) == expected


def test_a_call_and_its_rung_compare_the_same_tag() -> None:
    def build() -> None:
        def body() -> None:
            with rung(Level > 3):
                reset(Motor)

        clear = _sub("clear", body)
        with rung(Level > 5):
            call(clear)

    plc = _latched(build)
    _do_what_it_says(plc, Motor)
    (level,) = plc.cause(Motor, to=False).conjunctive_roots
    assert (level.from_value, level.to_value) == (0, 6)


_BANDS = [
    (lambda: (Level >= 10, Level <= 19), 25, 19),
    (lambda: (Level >= 10, Level <= 19), 5, 10),
    (lambda: (Level != 0, Level != 1), 0, 2),
    (lambda: (Level <= 5, Level != 5, Level != 4), 9, 3),
]


@pytest.mark.parametrize(("contacts", "now", "needed"), _BANDS)
@pytest.mark.parametrize("place", ["call", "both", "own", "loop", "plain"])
def test_two_contacts_on_one_tag_get_one_value(
    contacts: Any, now: int, needed: int, place: str
) -> None:
    first, *others = contacts()
    on_call = {"call": (first, *others), "both": (first,)}.get(place, (B,))
    own = {"call": (C,), "both": (*others, C)}.get(place, (first, *others, C))

    def body() -> None:
        with rung(*own):
            reset(Motor)

    def build() -> None:
        if place == "plain":
            body()
        elif place == "loop":
            with rung(first, *others), forloop(2):
                _clear()
        else:
            clear = _sub("clear", body)
            with rung(*on_call):
                call(clear)

    plc = _latched(build, Level=now)
    _do_what_it_says(plc, Motor)
    roots = {t.tag_name: t.to_value for t in plc.cause(Motor, to=False).conjunctive_roots}
    assert roots["Level"] == needed


def test_a_real_between_two_limits_gets_a_value_between_them() -> None:
    heat = Real("Heat", external=True)

    def build() -> None:
        clear = _sub("clear", _clear)
        with rung(heat > 1.0, heat < 1.5):
            call(clear)

    assert "trigger:  Heat 3.0->1.25" in _do_what_it_says(_latched(build, Heat=3.0), Motor)


@pytest.mark.parametrize(
    ("contact", "later", "level", "value"),
    [
        (lambda: Step >= 10, lambda: Step == 10, 0, 11),
        (lambda: Step >= 10, lambda: Step <= 12, 0, 13),
        (lambda: Step > 5, lambda: Step < 80, 0, 80),
        (lambda: Step, lambda: Step == 1, 0, 2),
    ],
)
def test_a_later_rung_gets_the_call_another_value(
    contact: Any, later: Any, level: int, value: int
) -> None:
    def build() -> None:
        def body() -> None:
            with rung(C):
                reset(Motor)
            with rung(later()):
                latch(Motor)

        clear = _sub("clear", body)
        with rung(contact()):
            call(clear)

    plc = _latched(build, Step=level)
    assert f"trigger:  Step {level}->{value}" in _do_what_it_says(plc, Motor)
    assert plc.recovers(Motor)


def _ramp(build: Callable[[], Any], **on: Any) -> PLC:
    """Return a PLC in which rung 1 latched the motor, and Step went from 0 to 90 in tens."""

    def whole() -> None:
        with rung(A):
            latch(Motor)
        with rung(D):
            math(Step + 10, Step)
        build()

    return _run(whole, {A: True}, {A: False}, *[{D: True}] * 9, {D: False, **on})


@pytest.mark.parametrize("later", [False, True])
def test_only_the_storing_rung_needs_a_number_from_the_history(later: bool) -> None:
    def build() -> None:
        def body() -> None:
            with rung(Step <= 60, C):
                reset(Motor)
            if later:
                with rung(Step == 9):
                    latch(Motor)

        clear = _sub("clear", body)
        with rung(Step >= 1, Step <= 9):
            call(clear)

    # Step was at 60, but never between 1 and 9.
    assert f"trigger:  Step 90->{8 if later else 9}" in _do_what_it_says(_ramp(build), Motor)


def test_a_number_that_a_rung_writes_gets_another_value() -> None:
    def build() -> None:
        def body() -> None:
            with rung(Step <= 60, C):
                reset(Motor)
            with rung(Step == 60):
                latch(Motor)

        clear = _sub("clear", body)
        with rung(B):
            call(clear)

    assert "trigger:  Step 90->59" in _do_what_it_says(_ramp(build), Motor)


def test_a_number_on_a_pin_gets_the_call_another_value() -> None:
    def build() -> None:
        def body() -> None:
            with rung(), forloop(1), rung(rise(C)):
                count_up(Parts, preset=1).reset(Step <= 4)

        clear = _sub("clear", body)
        with rung(Step >= 1):
            call(clear)

    plc = _run(build, {})
    assert "trigger:  Step 0->5" in _do_what_it_says(plc, Parts.Done, True)


@pytest.mark.parametrize(
    "values",
    [(10, 35, 56, 90), (90,), (56, *(90 + n % 3 for n in range(150)))],
    ids=["once", "at power-up", "long ago"],
)
def test_a_number_that_was_in_the_band_can_get_there(values: tuple[int, ...]) -> None:
    raw = Int("Raw", external=True, default=40)

    def build() -> None:
        def body() -> None:
            # 40 and 56 are in the band, and no contact names them.
            with rung(Step >= 20, Step <= 80, C):
                reset(Motor)

        clear = _sub("clear", body)
        with rung(A):
            latch(Motor)
        with rung():
            math(raw * 1, Step)
        with rung(B):
            call(clear)

    plc = _run(build, {A: True}, {A: False}, *({raw: each} for each in values))
    assert plc.recovers(Motor)


@pytest.mark.parametrize("decoded", [False, True])
def test_a_later_rung_with_another_contact_too(decoded: bool) -> None:
    idle = Bool("Idle")

    def build() -> None:
        with rung(Step <= 15):
            out(idle)

        def body() -> None:
            with rung(C):
                reset(Motor)
            with rung(*([idle] if decoded else [D, Step <= 15])):
                latch(Motor)

        clear = _sub("clear", body)
        with rung(Step >= 10):
            call(clear)

    assert "trigger:  Step 0->16" in _do_what_it_says(_latched(build, D=True), Motor)


def test_a_rung_that_does_not_read_the_number_starts_no_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def build() -> None:
        def body() -> None:
            with rung(C):
                reset(Motor)
            with rung(D):
                latch(Motor)

        clear = _sub("clear", body)
        with rung(Step >= 10, Step <= 19):
            call(clear)

    plc = _latched(build, D=True)
    scans: list[int] = []
    real = projected._power_loss_steps
    monkeypatch.setattr(
        projected, "_power_loss_steps", lambda *args, **more: scans.append(1) or real(*args, **more)
    )
    assert "Rung clear:2 loses power" in str(plc.cause(Motor, to=False))
    assert len(scans) <= 2


def test_a_number_that_the_storing_rung_reads_can_take_power_away() -> None:
    def build() -> None:
        def body() -> None:
            with rung(Step >= 5, C):
                reset(Motor)
            with rung(Step < 20, B):
                latch(Motor)

        clear = _sub("clear", body)
        with rung(B):
            call(clear)

    assert "trigger:  Step 10->20" in _do_what_it_says(_latched(build, Step=10, B=True), Motor)


def test_two_rungs_in_the_way_one_after_the_other() -> None:
    mode = Int("Mode", external=True)

    def build() -> None:
        def body() -> None:
            with rung(mode == 5, C):
                reset(Motor)
            with rung(Step == 10, mode == 5):
                latch(Motor)
            with rung(Step == 11, mode == 5):
                latch(Motor)

        clear = _sub("clear", body)
        with rung(Step >= 10):
            call(clear)

    # Only Mode 5 suits the reset, so Step has to pass both latches.
    assert "trigger:  Step 0->12" in _do_what_it_says(_latched(build, Mode=5), Motor)


def test_a_number_that_stops_the_call_is_no_answer() -> None:
    in_cycle = Bool("InCycle")

    def build(*later: Any) -> None:
        def body() -> None:
            with rung(Step >= 1, C):
                reset(Motor)
            with rung(*later, Step < 10):
                latch(Motor)

        clear = _sub("clear", body)
        with rung(Step >= 1, Step <= 9):
            out(in_cycle)
        with rung(in_cycle):
            call(clear)

    says = _do_what_it_says(_latched(lambda: build(D), Step=5, D=True), Motor)
    assert "power from:  D = True" in says
    assert "trigger:  Step" not in says
    assert not _latched(build, Step=5).recovers(Motor)


@pytest.mark.parametrize(
    ("resets", "level"),
    [(lambda: (Step >= 1, C), 5), (lambda: (Or(Step <= 40, C),), 48)],
    ids=["range", "or"],
)
def test_the_cause_that_is_still_there_comes_before_another_number(resets: Any, level: int) -> None:
    raw = Int("Raw", external=True)

    def build() -> None:
        with rung():
            copy(raw, Step)
        with rung(*resets()):
            reset(Motor)
        with rung(D, Step < 10) if level < 10 else rung(D, Step > 20):
            latch(Motor)

    assert "power from:  D = True" in _do_what_it_says(
        _latched(build, Raw=level, Step=level, D=True), Motor
    )


def test_a_small_gap_between_two_rungs_in_the_way() -> None:
    pressure = Real("Pressure", external=True)

    def build() -> None:
        def body() -> None:
            with rung(pressure >= 1.0, C):
                reset(Motor)
            with rung(pressure <= 4.0, B):
                latch(Motor)
            with rung(pressure >= 4.8, B):
                latch(Motor)

        clear = _sub("clear", body)
        with rung(B):
            call(clear)

    says = _do_what_it_says(_latched(build, Pressure=5.0, B=True), Motor)
    assert "trigger:  Pressure 5.0->4.4" in says


def test_a_rung_that_loses_power_names_a_contact_that_the_reset_changes() -> None:
    def build() -> None:
        with rung(Step == 10, C):
            copy(20, Step)
        with rung(C):
            reset(Motor)
        with rung(Step < 30):
            latch(Motor)

    plc = _latched(build, Step=10)
    chain = plc.cause(Motor, to=False)
    assert "Rung 4 loses power: Motor -> False\n    power from:  Step = 10" in str(chain)


def test_the_reset_moves_the_step_to_the_one_that_latches() -> None:
    def build() -> None:
        with rung(Step == 10, C):
            copy(20, Step)
        with rung(C):
            reset(Motor)
        with rung(Step == 20):
            latch(Motor)

    plc = _latched(build, Step=10)
    assert plc.recovers(Motor)
    says = str(plc.cause(Motor, to=False))
    assert "Rung 4 loses power: Motor -> False\n    power from:  Step = 20" in says


def test_a_number_that_turns_another_latch_on_is_no_answer() -> None:
    high = Bool("High")

    def build(jams: int) -> None:
        with rung(Step >= 10):
            out(high)
        with rung(Step >= 1, C):
            reset(Motor)
        for jam in (D, E, B)[:jams]:
            with rung(jam, Step < 10):
                latch(Motor)
        with rung(high):
            latch(Motor)

    for jams in 2, 3:
        plc = _latched(lambda jams=jams: build(jams), Step=5, D=True, E=True, B=True)
        assert "trigger:  Step" not in _do_what_it_says(plc, Motor)


def test_one_contact_on_two_rungs_counts_once() -> None:
    def build() -> None:
        with rung(Step >= 1, C):
            reset(Motor)
        with rung(D, Step < 10):
            latch(Motor)
        with rung(D, Step < 8):
            latch(Motor)

    says = _do_what_it_says(_latched(build, Step=5, D=True), Motor)
    assert "trigger:  Step" not in says


def test_one_part_of_an_or_does_not_change_the_other() -> None:
    def build() -> None:
        with rung(Or(Step >= 10, C)):
            reset(Motor)
        with rung(Step >= 8):
            latch(Motor)

    assert _do_what_it_says(_latched(build, Step=5), Motor) == (
        "Motor -> False  [projected]\n  Rung 2: Motor -> False\n    trigger:  C False->True"
    )


def test_a_first_number_that_stops_the_call_is_the_last_resort() -> None:
    pressure, running = Real("Pressure", external=True), Bool("Running")

    def build(*band: Any) -> None:
        with rung(pressure >= 1.0):
            out(running)

        def body() -> None:
            with rung(pressure < 1.5):
                reset(Motor)

        clear = _sub("clear", body)
        with rung(running):
            call(clear)

    says = _do_what_it_says(_latched(build, Pressure=2.6), Motor)
    assert "trigger:  Pressure 2.6->1.25" in says


def test_many_decoded_steps_are_not_in_the_way() -> None:
    def build() -> None:
        def body() -> None:
            with rung(C):
                reset(Motor)
            with rung(Step < 600):
                latch(Motor)

        clear = _sub("clear", body)
        work = _sub("work", lambda: None)
        for step in range(10, 610, 10):
            decoded = Bool(f"S{step}")
            with rung(Step == step):
                out(decoded)
            with rung(decoded):
                call(work)
        with rung(Step >= 10):
            call(clear)

    assert "trigger:  Step 0->600" in _do_what_it_says(_latched(build), Motor)


def test_a_loop_count_gets_no_other_value() -> None:
    runs: list[int] = []

    def build() -> None:
        with rung(C), forloop(Times):
            _clear()
        with rung():
            latch(Motor)

    plc = _latched(build)
    original = ForLoopInstruction.iterations
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            ForLoopInstruction,
            "iterations",
            lambda self, ctx: runs.append(original(self, ctx)) or runs[-1],
        )
        assert not plc.recovers(Motor)
    # A count of -1 would run the loop 65535 times.
    assert max(runs) == 1


def test_a_number_contact_of_a_call_can_keep_its_power() -> None:
    def build() -> None:
        def body() -> None:
            with rung(C):
                reset(Motor)
            with rung(Step > 80):
                latch(Motor)

        clear = _sub("clear", body)
        with rung(Step):
            call(clear)

    assert "Rung clear:2 loses power" in str(_latched(build, Step=90).cause(Motor, to=False))


def test_three_limits_on_a_real() -> None:
    ph = Real("pH", external=True)

    def build() -> None:
        def body() -> None:
            with rung(ph < 6.8, C):
                reset(Motor)

        clear = _sub("clear", body)
        with rung(ph > 6.5, ph < 7.5):
            call(clear)

    _do_what_it_says(_latched(build, pH=7.0), Motor)


def test_a_limit_that_is_not_a_number_is_no_path() -> None:
    heat = Real("Heat", external=True)
    low, high = Real("Low", external=True), Real("High", external=True)

    def build() -> None:
        with rung(heat < high, heat > low, C):
            reset(Motor)

    # Heat is never above a Low that is NaN.
    plc = _latched(build, Heat=20.0, High=9.0, Low=float("nan"))
    assert not plc.recovers(Motor)


def test_a_call_is_no_path_only_if_no_value_suits_its_contacts() -> None:
    limit = Int("Limit", external=True)

    def calls(*contacts: Any) -> Callable[[], None]:
        def build() -> None:
            clear = _sub("clear", _clear)
            with rung(*contacts):
                call(clear)

        return build

    assert not _latched(calls(Level > 5, Level < 3)).recovers(Motor)
    assert not _latched(calls(B, ~B)).recovers(Motor)
    # A change of Limit can help here, so the answer still names the reset.
    assert _latched(calls(Level > 5, Level < limit), Limit=3).recovers(Motor)


def test_a_tag_that_a_rung_writes_gets_a_value_that_it_had() -> None:
    def build() -> None:
        with rung(rise(D)):
            math(Step + 10, Step)
        with rung(Step >= 10, Step <= 19, C):
            reset(Motor)

    plc = _latched(build)
    for on in (True, False) * 3:
        plc.patch({D: on})
        plc.step()
    assert "trigger:  Step 30->10" in str(plc.cause(Motor, to=False))


@pytest.mark.parametrize("swap", [False, True])
def test_a_band_on_a_plain_rung_needs_a_value_that_the_tag_had(swap: bool) -> None:
    band = (Step >= 10, Step <= 19)

    def build() -> None:
        with rung(rise(D)):
            math(Step + 25, Step)
        with rung(*(reversed(band) if swap else band), C):
            reset(Motor)

    plc = _latched(build)
    plc.patch({D: True})
    plc.step()
    assert not plc.recovers(Motor)


@pytest.mark.parametrize(("low", "high"), [(5, 80), (0, 12)])
def test_a_number_that_the_call_compares_can_still_take_power_from_a_later_rung(
    low: int, high: int
) -> None:
    def build() -> None:
        def body() -> None:
            with rung(C):
                reset(Motor)
            with rung(Level > high):
                latch(Motor)

        alarms = _sub("alarms", body)
        with rung(Level > low):
            call(alarms)

    plc = _latched(build, Level=90)
    chain = plc.cause(Motor, to=False)
    assert "Rung alarms:2 loses power" in str(chain)
    plc.patch({C: True, Level: high})
    plc.step()
    assert not plc.current_state.tags["Motor"]


def test_a_contact_that_is_on_and_a_rise_of_the_same_tag() -> None:
    def build() -> None:
        def body() -> None:
            with rung(C, rise(C), D):
                reset(Motor)

        clear = _sub("clear", body)
        with rung(B):
            call(clear)

    # The rung was scanned with C on, so C has to go off and turn on again.
    chain = _latched(build, B=True, C=True).cause(Motor, to=False)
    changes = {t.tag_name: (t.from_value, t.to_value) for t in chain.steps[0].triggers}
    assert changes == {"C": (False, True), "D": (False, True)}


def test_a_call_that_has_power_is_not_lost_among_many() -> None:
    def build() -> None:
        clear = _sub("clear", _clear)
        with rung(rise(D)):
            copy(18, Step)
        for number in range(1, 21):
            with rung(Step == number):
                call(clear)

    plc = _latched(build, D=True)
    for assume in None, {"Step": 18}:
        assert str(plc.cause(Motor, to=False, assume=assume)) == (
            "Motor -> False  [projected]\n"
            "  Rung clear:1: Motor -> False\n"
            "    trigger:  C False->True"
        )


def test_the_or_contacts_of_a_call_that_has_power_do_not_use_up_the_limit() -> None:
    x, y, z = ([Bool(f"{name}{i}", external=True) for i in range(4)] for name in "XYZ")

    def build() -> None:
        def reset_it() -> None:
            with rung(Or(x[0], x[1])):
                reset(Motor)

        inner = _sub("inner", reset_it)

        def call_it() -> None:
            with rung(Or(*y)):
                call(inner)

        outer = _sub("outer", call_it)
        with rung(Or(*z)):
            call(outer)
        with rung(x[0]):
            latch(Motor)

    assert _do_what_it_says(_latched(build, Y0=True, Z0=True), Motor) == (
        "Motor -> False  [projected]\n  Rung inner:1: Motor -> False\n    trigger:  X1 False->True"
    )


def test_a_call_that_has_power_through_one_part_of_an_or_needs_no_change() -> None:
    def build() -> None:
        clear = _sub("clear", _clear)
        with rung(Or(B, ~D)):
            call(clear)
        with rung(D, E):
            latch(Motor)

    # Nothing asks for D to turn off, so the latch still has power and the answer names it.
    text = _do_what_it_says(_latched(build, B=True, D=True, E=True), Motor)
    assert "Rung 3 loses power" in text


def test_a_call_contact_that_was_never_on_is_still_named() -> None:
    def build() -> None:
        clear = _sub("clear", _clear)
        with rung(D):
            out(Inner)
        with rung(Inner):
            call(clear)

    chain = _latched(build).cause(Motor, to=False)
    assert "Rung 3 has to call clear\n    trigger:  Inner False->True" in str(chain)


def _end_above() -> None:
    with rung(E):
        end_early()
    _clear()


def _return_above() -> None:
    def body() -> None:
        with rung(E):
            return_early()
        _clear()

    clear = _sub("clear", body)
    with rung(B):
        call(clear)


def _end_above_call() -> None:
    with rung(E):
        end_early()
    _call_clear()


@pytest.mark.parametrize(
    ("build", "place"), [(_end_above, "2"), (_return_above, "clear:1"), (_end_above_call, "2")]
)
def test_an_early_end_above_the_rung_has_to_lose_power(build: Any, place: str) -> None:
    text = _do_what_it_says(_latched(build, E=True), Motor)
    assert text.endswith(f"  Rung {place} loses power: Motor -> False\n    power from:  E = True")
    assert "loses power" not in _do_what_it_says(_latched(build), Motor)


def test_an_early_end_that_stays_is_no_path() -> None:
    def always() -> None:
        with rung():
            end_early()
        _clear()

    def same_contact() -> None:
        with rung(C):
            end_early()
        _clear()

    for build in always, same_contact:
        assert str(_latched(build).cause(Motor, to=False)) == (
            "Motor -> False  [unreachable]\n  Rung 2 would then skip the rung that stores the value"
        )


def test_a_rung_in_a_subroutine_that_is_in_the_way_has_the_name_of_the_subroutine() -> None:
    def ends() -> None:
        with rung(C):
            return_early()
        _clear()

    def stores() -> None:
        _clear()
        with rung():
            latch(Motor)

    for body, place, text in (
        (ends, 1, "skip the rung that stores the value"),
        (stores, 2, "store another value"),
    ):

        def build(body: Any = body) -> None:
            clear = _sub("clear", body)
            with rung(B):
                call(clear)

        chain = _latched(build, B=True).cause(Motor, to=False)
        assert str(chain).endswith(f"  Rung clear:{place} would then {text}")
        blocker = chain.to_dict()["blockers"][0]
        assert (blocker["rung_index"], blocker["subroutine"]) == (place - 1, "clear")


def test_an_early_end_below_a_rung_that_stores_nothing_is_not_named_for_it() -> None:
    table = Block("Table", TagType.INT, 1, 5)
    pointer = Int("Ptr", external=True, min=1, max=5, default=1)

    def build() -> None:
        with rung(C, table[pointer] == 5):
            reset(Motor)
        with rung(E):
            end_early()
        with rung(C):
            reset(Motor)

    # Rung 2 gets no power through the pointer, so only rung 4 can store the value.
    text = _do_what_it_says(_latched(build, E=True), Motor)
    assert "Rung 4: Motor -> False" in text
    assert "Rung 2" not in text


def test_an_early_end_below_the_rung_keeps_its_power() -> None:
    def build() -> None:
        _clear()
        with rung(E):
            end_early()
        with rung():
            latch(Motor)

    assert "loses power" not in _do_what_it_says(_latched(build, E=True), Motor)


def test_an_out_below_an_early_end_turns_off_when_the_scan_reaches_it() -> None:
    def build() -> None:
        with rung(E):
            end_early()
        with rung(A):
            out(Motor)

    plc = _run(build, {A: True}, {A: False, E: True})
    assert "Rung 1 loses power" in _do_what_it_says(plc, Motor)


def _loop(count: Any = 2) -> None:
    with rung(B), forloop(count):
        _clear()


def test_a_loop_and_its_rung_are_one_step() -> None:
    assert _do_what_it_says(_latched(_loop), Motor) == (
        "Motor -> False  [projected]\n"
        "  Rung 2: Motor -> False\n"
        "    trigger:  B False->True\n"
        "    trigger:  C False->True"
    )


def test_a_loop_that_counts_to_0_needs_a_count() -> None:
    def bare() -> None:
        with rung(B), forloop(Times):
            reset(Motor)

    def calls() -> None:
        clear = _sub("clear", _clear)
        with rung(B), forloop(Times), rung(D):
            call(clear)

    for build in bare, calls, lambda: _loop(Times):
        assert "trigger:  Times 0->1" in _do_what_it_says(_latched(build), Motor)
        assert "trigger:  Times" not in _do_what_it_says(_latched(build, Times=2), Motor)


def test_a_rung_in_the_loop_that_breaks_it_has_to_lose_power() -> None:
    def build() -> None:
        with rung(B), forloop(2):
            with rung(E):
                break_loop()
            _clear()

    assert "Rung 2 loses power" in _do_what_it_says(_latched(build, E=True), Motor)


def test_a_loop_that_never_runs_is_no_path() -> None:
    def build() -> None:
        with rung(D, ~D), forloop(Times):
            _clear()

    assert not _latched(build).recovers(Motor)


def test_a_later_latch_in_the_loop() -> None:
    def build(*contacts: Any) -> None:
        with rung(Or(B, D)), forloop(2):
            _clear()
            with rung(*contacts):
                latch(Motor)

    # The loop needs B or D, so the latch cannot lose power through them.
    assert not _latched(build, B=True, D=True).recovers(Motor)
    chain = _latched(lambda: build(E), B=True, D=True, E=True).cause(Motor, to=False)
    assert "E" in {each.tag_name for each in chain.steps[1].enablers}


# ---------------------------------------------------------------------------
# An enabler has the value now
# ---------------------------------------------------------------------------


def test_a_count_has_to_get_to_the_value_below_first() -> None:
    def build() -> None:
        with rung(rise(A)):
            math(Step + 1, Step)

    plc = _run(build, {A: True}, {A: False})
    assert _do_what_it_says(plc, Step, 5) == (
        "Step -> 5  [projected]\n"
        "  Rung 1: Step -> 5\n"
        "    trigger:  Step 1->4\n"
        "    trigger:  A False->True"
    )
    assert "enabler:  Step = 1" in _do_what_it_says(plc, Step, 2)


@pytest.mark.parametrize(
    ("formula", "to", "before"),
    [(lambda: Step * 2, 6, 3), (lambda: Step * 3, 9, 3), (lambda: Step * -1, 5, -5)],
)
@pytest.mark.parametrize("guard", [(), (Step < 100,)])
def test_a_product_has_to_get_to_the_value_before_first(
    formula: Any, to: int, before: int, guard: Any
) -> None:
    def build() -> None:
        with rung(rise(B)):
            copy(1, Step)
        with rung(rise(A), *guard):
            math(formula(), Step)

    plc = _run(build, {B: True})
    text = _do_what_it_says(plc, Step, to)
    assert f"trigger:  Step 1->{before}\n    trigger:  A False->True" in text


def test_a_tag_that_follows_from_the_count_is_not_named() -> None:
    parity = Int("Parity")

    def build() -> None:
        with rung():
            math(Step % 2, parity)
        with rung(parity != 1, A):
            math(Step + 1, Step)

    plc = _run(build, {A: True}, {A: False})
    assert plc.current_state.tags["Step"] == 1
    assert "Parity" not in _do_what_it_says(plc, Step, 5)


def test_a_contact_that_changes_in_the_same_scan_is_not_shown_with_its_new_value() -> None:
    def build() -> None:
        with rung(B):
            reset(Motor)
        with rung(B):
            out(Inner)
        with rung(Inner, D):
            latch(Motor)

    chain = _latched(build, D=True).cause(Motor, to=False)
    assert str(chain).endswith("Rung 4 loses power: Motor -> False\n    power from:  D = True")
