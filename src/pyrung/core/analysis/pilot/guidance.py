"""Bounded breadth-first survey of assignments at one exact scan boundary.

The compiled kernel screens single changes before pairs. Promising changes
are checked on ordinary disposable PLC forks. Only their observations escape;
there is no successor queue, predecessor chain, retained fork, or future act.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Any

from pyrung.core._messages import internal_error
from pyrung.core.analysis.pilot.compass import CompassObservation
from pyrung.core.analysis.pilot.physical import upstream_through_plant
from pyrung.core.analysis.pilot.session_overrides import (
    drop_patches,
    queue_patch,
    replace_forces,
    session_overrides,
)
from pyrung.core.analysis.pilot.skiff import _declared_domain, _skiff_expectation, run_pinned_scan
from pyrung.core.analysis.pilot.steer import StaleBearingError
from pyrung.core.analysis.pilot.world_key import ReadIdentity
from pyrung.core.analysis.sp_values import _values_match
from pyrung.core.compiled_plc import CompiledPLC
from pyrung.core.kernel import ReplayKernel
from pyrung.core.tag import TagType


@dataclass(frozen=True, slots=True)
class _KernelSnapshot:
    """A kernel's tags, memory and edge bits.  Blocks reload from the tags."""

    tags: dict[str, Any]
    memory: dict[str, Any]
    prev: dict[str, Any]
    scan_id: int
    timestamp: float


def _snapshot_kernel(kernel: ReplayKernel) -> _KernelSnapshot:
    return _KernelSnapshot(
        tags=dict(kernel.tags),
        memory=dict(kernel.memory),
        prev=dict(kernel.prev),
        scan_id=kernel.scan_id,
        timestamp=kernel.timestamp,
    )


def _restore_kernel(kernel: ReplayKernel, snap: _KernelSnapshot) -> None:
    kernel.tags.clear()
    kernel.tags.update(snap.tags)
    kernel.memory.clear()
    kernel.memory.update(snap.memory)
    kernel.prev.clear()
    kernel.prev.update(snap.prev)
    kernel.scan_id = snap.scan_id
    kernel.timestamp = snap.timestamp


@dataclass(frozen=True)
class SurveyResult:
    observations: tuple[CompassObservation, ...] = ()
    evaluations: int = 0
    confirmations: int = 0
    reason: str = ""


def survey_current_inputs(world: Any, *, max_evaluations: int = 64) -> SurveyResult:
    """Survey finite current-scan assignments; findings grant no adoption."""
    state, ctx = world.state, world.context
    work = state.work
    frame = world.frame
    if ReadIdentity.capture(work, ctx.compass.knowledge) != world.read_identity:
        raise StaleBearingError(
            internal_error("cannot survey inputs from a stale current-world read")
        )
    relevant = frozenset(
        node.tag
        for node in frame.tree.iter_nodes()
        if node.tag in ctx.pdg.writers_of and node.tag not in ctx.steerable
    )
    cone = set(relevant) | upstream_through_plant(
        ctx.pdg, getattr(work, "_harness", None), relevant
    )
    changes = []
    for name in sorted(ctx.steerable & cone):
        ref = work._tag_known_or_reached(name)
        domain = (
            (False, True) if ref is not None and ref.type is TagType.BOOL else _declared_domain(ref)
        )
        if domain is None:
            continue
        for value in domain:
            if (name, value) not in ctx.blocked_actions and not _values_match(
                frame.snap.get(name), value
            ):
                changes.append((name, value))
    if not changes or not relevant:
        return SurveyResult(reason="no finite relevant input domain")
    compiled = work._compiled_replay_supported_kernel()
    if compiled is None or work._dt_override_for_next_scan is not None:
        return SurveyResult(reason="current execution configuration has no compiled survey")
    overrides = session_overrides(work)
    if overrides.meet_rung_writes(ctx.pdg):
        return SurveyResult(reason="a session force on a tag that a rung writes")
    replay = CompiledPLC(
        work._soft_exec_program(),
        work.state,
        dt=work._dt,
        compiled=compiled,
        tags_rungs_reach=work._soft_exec_tags_rungs_reach(),
        program_graph=lambda: ctx.pdg,
    )
    replay._set_rtc_internal(work._system_runtime._rtc_now(work.state), work.state.timestamp)
    source = _snapshot_kernel(replay._kernel)
    evaluations = 0
    confirmations = 0

    def preview(actions: tuple[tuple[str, Any], ...]) -> dict[str, Any] | None:
        nonlocal evaluations
        if evaluations >= max_evaluations or state.budget.remaining(ctx.max_scans) < 1:
            return None
        state.budget.charge()
        evaluations += 1
        _restore_kernel(replay._kernel, source)
        for spec in compiled.block_specs.values():
            replay._kernel.load_block_from_tags(spec)
        replay._state = work.state
        replay._sync_runtime_flags_from_state()
        drop_patches(replay)
        replace_forces(replay, overrides.forces)
        queue_patch(replay, {**overrides.patches, **dict(actions)})
        replay.step_replay()
        return dict(replay._kernel.tags)

    baseline = preview(())
    if baseline is None:
        return SurveyResult(evaluations=evaluations, reason="survey budget exhausted")
    allowed = frozenset(work.state.tags) | frozenset(work.tags)
    control = None
    # Width is bounded before evaluation, and cardinality is breadth-first.
    # Even a pair is one simultaneous assignment, never two future steps.
    for width in (1, 2):
        for actions in itertools.combinations(changes, width):
            if len({name for name, _value in actions}) != width:
                continue
            prediction = preview(actions)
            if prediction is None:
                return SurveyResult(
                    evaluations=evaluations,
                    confirmations=confirmations,
                    reason="survey budget exhausted",
                )
            useful = tuple(
                tag
                for tag in sorted(relevant)
                if not _values_match(prediction.get(tag), baseline.get(tag))
                and not _values_match(prediction.get(tag), frame.snap.get(tag))
            )
            if not useful:
                continue
            # Require an ordinary control and intervention from the same
            # source; a compiled prediction is never navigation evidence.
            needed = 2 if control is None else 1
            if state.budget.remaining(ctx.max_scans) < needed:
                return SurveyResult(
                    evaluations=evaluations,
                    confirmations=confirmations,
                    reason="confirmation budget exhausted",
                )
            if control is None:
                state.budget.charge()
                confirmations += 1
                control = run_pinned_scan(work, allowed, ctx.pdg, pilot_rungs=state.pilot_rungs)
            state.budget.charge()
            confirmations += 1
            result = run_pinned_scan(
                work, allowed, ctx.pdg, pilot_rungs=state.pilot_rungs, actions=actions
            )
            cause: Any = actions[0] if width == 1 else actions
            observations = tuple(
                CompassObservation(
                    "edge",
                    tag,
                    cause,
                    frame.snap.get(tag),
                    result.after.get(tag),
                    frame.key,
                    tuple(sorted(frame.snap.items())),
                    actions,
                    _skiff_expectation(result, ctx, tag, result.after.get(tag)),
                )
                for tag in useful
                if _values_match(result.after.get(tag), prediction.get(tag))
                and _values_match(control.after.get(tag), frame.snap.get(tag))
            )
            if observations:
                return SurveyResult(
                    observations, evaluations, confirmations, "confirmed current-scan effect"
                )
    return SurveyResult(
        evaluations=evaluations,
        confirmations=confirmations,
        reason="no useful effect in bounded assignment survey",
    )
