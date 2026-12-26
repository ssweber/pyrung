"""Execute, verify, and optionally adopt one Compass Bearing."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace

import pyrung.core.analysis.pilot.attempt_verification as _attempt_verification
import pyrung.core.analysis.pilot.entry_execution as _entry_execution
import pyrung.core.analysis.pilot.theory_recording as _theory_recording
import pyrung.core.analysis.pilot.trial_commit as _trial_commit
from pyrung.core._messages import internal_error
from pyrung.core.analysis.pilot.compass import (
    ActionNogoodObservation,
    CompassObservation,
    ProgramContinuationObservation,
)
from pyrung.core.analysis.pilot.navigation_contracts import (
    BatchPulse,
    Bearing,
    IntrascanPulse,
    NavigationConstraints,
    ObserveScan,
    OrientationResult,
    OrientationWorld,
    ProgramContinuation,
    ProgramScan,
    Pulse,
    TargetSpec,
    _proof_rejection_identity,
    act_identity,
)
from pyrung.core.analysis.pilot.requirement_evidence import (
    _derive_attempt_requirements,
    _retain_expectation_receipt,
    _selected_terminal_target_expectations,
)
from pyrung.core.analysis.pilot.session_overrides import session_overrides
from pyrung.core.analysis.pilot.steer import execute
from pyrung.core.analysis.pilot.theory_evidence import (
    _theory_transition_from_attempt,
    _TheoryTransitionEvidence,
)
from pyrung.core.analysis.pilot.types import (
    _AcceptedTrial,
    _AttemptResult,
    _IterationFrame,
    _PilotContext,
    _PilotState,
)
from pyrung.core.analysis.pilot.world import _CausalCheckpoint, _Checkpoint

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AttemptTransition:
    """One current-world orientation and its locally adopted trial result.

    The supplied state/context are the transaction boundary. Post-commit
    progress policy, probing, event emission, and repetition remain outside
    this non-looping seam.
    """

    result: OrientationResult
    frame: _IterationFrame
    attempt: _AttemptResult | None = None
    trial: _AcceptedTrial | None = None
    theory_transition: _TheoryTransitionEvidence | None = None
    adoption_checkpoint: _CausalCheckpoint | None = None


def record_attempt(
    attempt: _AttemptResult,
    frame: _IterationFrame,
    state: _PilotState,
    ctx: _PilotContext,
) -> None:
    """Commit knowledge from an attempt, whether accepted or rejected.

    Runs after each execution/verification wrapper and before any accepted world
    is assessed. Compass observations, excursion holds, and nogoods commit even
    when the trial is rejected so negative knowledge survives world reverts.
    """
    # The commit point: apply() returns the next compass value; this single
    # assignment replaces the context's compass (a value, never a shared
    # mutable advanced behind readers' backs).
    observations = attempt.observations
    if attempt.trial is not None and isinstance(
        attempt.trial.attempt.bearing.act,
        (Pulse, BatchPulse),
    ):
        # A verified pulse already carries its complete before/after/timeline
        # receipt into the committed execution.  Retain the positive causal
        # edges Compass can navigate immediately; do not eagerly materialize
        # a tombstone for every unrelated trace leaf that happened not to move.
        # Rejected attempts keep their negative empirical evidence because it
        # prevents another probe in the exact reverted world.
        observations = tuple(
            observation
            for observation in observations
            if not isinstance(observation, CompassObservation) or observation.kind == "edge"
        )
    knowledge_observations = [
        *observations,
        *(
            ActionNogoodObservation(
                frame.key, ("pair", pair), getattr(frame, "rejection_scope", None)
            )
            for pair in attempt.nogood_pairs
        ),
    ]
    ctx.compass, _ = ctx.compass.apply(knowledge_observations)
    if attempt.avoid_names:
        # Knowledge: which avoid conditions excluded a path, for a naming decline.
        state.avoid_names.update(attempt.avoid_names)


def prepare_oriented_result(
    state: _PilotState,
    result: OrientationResult,
    world: OrientationWorld,
    frame: _IterationFrame,
) -> None:
    """Install the minimal current-world bookkeeping needed before execution."""

    if state.key_config is None:
        state.key_config = world.key_config
    if state.best_trend is None:
        state.best_trend = frame.distance_before
        state.seen_keys.add(frame.key)
    if not state.checkpoints and isinstance(result, Bearing):
        state.checkpoints.append(
            _Checkpoint(
                key=frame.key,
                world=state.snapshot_world(),
                trend=frame.distance_before,
                objective=result.objective,
            )
        )
    if isinstance(result, Bearing):
        state.recorded_root_route = world.root_route


def transition_once(
    state: _PilotState,
    ctx: _PilotContext,
    target: TargetSpec,
    constraints: NavigationConstraints,
    *,
    oriented: OrientationResult | None = None,
    resolve_excursion: bool = True,
    derive_requirements: bool = True,
    derivation_checkpoint: _CausalCheckpoint | None = None,
    defer_adoption: bool = False,
    record_rejection: bool = True,
) -> AttemptTransition:
    """Orient and locally settle exactly one current-world result.

    A Bearing passes through the ordinary executor, excursion resolver,
    observation/nogood application, verification, and local commit.  A
    NeedProbe or Stuck result is returned without acting.  The function never
    probes, monitors post-commit progress, emits events, or repeats.

    Mutations are scoped entirely by the live ``state`` and ``ctx`` supplied by
    the outer loop.
    """

    result = oriented
    if result is None:
        raw_world = OrientationWorld(
            world_key=(),
            snapshot=dict(state.work.state.tags),
            frame=None,
            state=state,
            context=ctx,
            key_config=state.key_config,
        )
        result = ctx.compass.orient(raw_world, target, constraints)

    orientation_read = result.orientation
    if orientation_read is None:
        raise RuntimeError(internal_error("Compass orientation omitted its current-world reading"))
    # Preserve the exact route alternative selected by this Orientation read.
    # The shared drive context intentionally carries no retained route, but
    # execution and verification of this one bearing must see its chart edge.
    execution_ctx = replace(ctx, route=orientation_read.world.root_route)
    orientation_world = replace(
        orientation_read.world,
        state=state,
        context=execution_ctx,
        key_config=state.key_config or orientation_read.world.key_config,
    )
    frame = orientation_world.frame
    prepare_oriented_result(state, result, orientation_world, frame)
    if not isinstance(result, Bearing):
        return AttemptTransition(result=result, frame=frame)

    terminal_target_expectations = _selected_terminal_target_expectations(
        frame,
        target,
        ctx,
    )
    act = result.act
    attempt_source_checkpoint = _CausalCheckpoint(
        key=frame.key,
        world=state.snapshot_world(),
        objective=result.objective,
        configured_inputs=ctx.configured_inputs | session_overrides(state.work).names,
    )
    expectation_checkpoint = (
        attempt_source_checkpoint
        if (
            result.expectation is not None
            or terminal_target_expectations
            or isinstance(result.act, (ObserveScan, ProgramScan, IntrascanPulse))
        )
        else None
    )
    requirements_before_theory_recording = _theory_recording._requirement_identities(state)
    attempt = execute(result, orientation_world)
    if resolve_excursion and attempt.excursion_attempt is not None:
        attempt = _attempt_verification.resolve_excursion(
            attempt,
            state,
            ctx,
            attempt_source_checkpoint,
        )
    for terminal_target_expectation in terminal_target_expectations:
        result, attempt = _attempt_verification.promote_transient_target_failure(
            result,
            attempt,
            terminal_target_expectation,
            frame,
            state,
            ctx,
            local_repair_checkpoint=derivation_checkpoint,
        )
        act = result.act
    executed_for_derivation = attempt.executed_attempt
    landing_checkpoint = (
        attempt_source_checkpoint
        if executed_for_derivation is not None
        and (
            executed_for_derivation.landing_expectation is not None
            or (
                attempt.trial is not None
                and attempt.trial.execution.scan_progress is not None
                and attempt.trial.execution.scan_progress.landing_owns_tip
            )
        )
        else None
    )
    receipt_checkpoint = derivation_checkpoint or expectation_checkpoint or landing_checkpoint
    intrascan_report = None
    causal_checkpoint = receipt_checkpoint
    crossing = getattr(act, "crossing", None)
    verification_hypothesis = bool(crossing is not None and crossing.verify_required)
    # A verification-required crossing is itself the causal hypothesis.  Its
    # failed downstream expectation explains why verification rejected it, but
    # does not authorize turning that explanation into setup work for the same
    # conjecture.  Let ordinary whole-act nogooding expose a sibling branch.
    if derive_requirements and not verification_hypothesis and not attempt.avoid_names:
        # An avoid receipt is a final Compass admissibility judgment about this
        # path, not evidence that WorkingTheory should repair the rejected
        # execution.  Deriving setup work here would suppress the route nogood
        # below and repeatedly propose the same forbidden coast.
        intrascan_report = _derive_attempt_requirements(
            attempt,
            state,
            ctx,
            causal_checkpoint,
        )
    theory_transition = None
    try:
        theory_transition = _theory_transition_from_attempt(
            state,
            attempt,
            result,
            receipt_checkpoint,
            prior_requirement_identities=requirements_before_theory_recording,
            intrascan_report=intrascan_report,
        )
        if theory_transition is None and attempt.correction_requirement is not None:
            theory_transition = _theory_recording._theory_transition_from_regression_requirement(
                state,
                attempt.correction_requirement,
                result,
                evidence=(
                    (
                        "exact-excursion-requirement",
                        attempt.correction_requirement.diagnostic_snapshot(),
                    ),
                ),
            )
    except Exception:  # noqa: BLE001 - optional theory conversion cannot change the drive
        logger.debug("pilot: working theory observation failed", exc_info=True)
    record_attempt(attempt, frame, state, ctx)

    executed = attempt.executed_attempt
    dwell_scans = (
        executed.pulse.fork.state.scan_id - executed.pulse.scan_before
        if executed is not None
        and not defer_adoption
        and attempt.trial is not None
        and _trial_commit.productive_dwell(attempt.trial, state)
        else 0
    )
    if executed is not None and executed.execution is not None and executed.execution.spans:
        state.budget.charge_execution(executed.execution, dwell_scans=dwell_scans)
    else:
        state.budget.charge(dwell_scans=dwell_scans)

    if isinstance(act, ProgramContinuation) and act.mode == "seek":
        stop_reason = (
            attempt.stall_receipt.stop_reason
            if attempt.stall_receipt is not None
            else (
                attempt.trial.execution.coast_receipt.stop_reason
                if (attempt.trial is not None and attempt.trial.execution.coast_receipt is not None)
                else "program-continuation"
            )
        )
        ctx.compass, _ = ctx.compass.apply(
            (ProgramContinuationObservation(frame.key, stop_reason),)
        )

    if attempt.trial is None:
        if attempt.avoid_names:
            # Compass owns admissibility. An exact avoid receipt rejects this
            # executable act even if the same counterfactual also exposes a
            # temporal requirement or is running as a controlled setup.
            # WorkingTheory must not keep retrying a path the user's constraint
            # has already ruled out.
            ctx.compass, _ = ctx.compass.apply(
                (
                    ActionNogoodObservation(
                        result.world_key, act_identity(act), getattr(frame, "rejection_scope", None)
                    ),
                )
            )
        elif not record_rejection:
            pass
        elif _theory_recording._records_controlling_need(theory_transition):
            # The act exposed a missing temporal condition. That is exact
            # refinement evidence, not proof that the act is impossible in
            # this world once the condition is composed into the scan.
            pass
        elif attempt.proof_rejection:
            # The rejected act may have installed temporary rungs. The next read starts without
            # them, so the rejection belongs to the world from before the act.
            state.proof_rejected_acts.add(
                _proof_rejection_identity(
                    frame.key,
                    frame.snap,
                    state.key_config,
                    attempt_source_checkpoint.world.pilot_rungs,
                    act,
                )
            )
        else:
            ctx.compass, _ = ctx.compass.apply(
                (
                    ActionNogoodObservation(
                        result.world_key, act_identity(act), getattr(frame, "rejection_scope", None)
                    ),
                )
            )
        return AttemptTransition(
            result=result,
            frame=frame,
            attempt=attempt,
            theory_transition=theory_transition,
        )

    if defer_adoption:
        return AttemptTransition(
            result=result,
            frame=frame,
            attempt=attempt,
            trial=attempt.trial,
            theory_transition=theory_transition,
            adoption_checkpoint=receipt_checkpoint,
        )

    trial = _trial_commit.adopt_trial(attempt.trial, frame, state, ctx)
    if isinstance(act, ObserveScan):
        if expectation_checkpoint is None:
            raise RuntimeError(internal_error("entry observation lost its source checkpoint"))
        executed = attempt.executed_attempt
        if executed is None:
            raise RuntimeError(internal_error("entry observation lost its exact execution"))
        _entry_execution.retain_entry_bearing_execution(
            state,
            expectation_checkpoint,
            executed,
        )
    _retain_expectation_receipt(
        trial,
        state,
        receipt_checkpoint,
    )
    return AttemptTransition(
        result=result,
        frame=frame,
        attempt=attempt,
        trial=trial,
        theory_transition=theory_transition,
        adoption_checkpoint=receipt_checkpoint,
    )


def adopt_deferred_transition(
    transition: AttemptTransition,
    state: _PilotState,
    ctx: _PilotContext,
) -> AttemptTransition:
    """Adopt the exact fork whose controlling attempt was already recorded."""

    if transition.attempt is None or transition.trial is None:
        raise ValueError(internal_error("deferred adoption requires one accepted trial"))
    if not isinstance(transition.result, Bearing):
        raise ValueError(internal_error("deferred adoption requires one Bearing"))
    trial = _trial_commit.adopt_trial(transition.trial, transition.frame, state, ctx)
    _retain_expectation_receipt(
        trial,
        state,
        transition.adoption_checkpoint,
    )
    return replace(
        transition,
        trial=trial,
        adoption_checkpoint=None,
    )
