"""Long ``run_for()`` / ``run_until()`` runs through the compiled kernel.

This skips nothing.  Every scan executes, so a run cannot land anywhere that stepping
would not.  A run starts interpreted and moves to the kernel only once it has run long
enough for that to pay.  It stays interpreted when something has to watch each scan (a
``when()``, a monitor, a callable stop predicate).  It stays interpreted when the program
has no kernel, for example because it has a ``run_function`` that a kernel cannot copy.
It stays interpreted while a tag that a rung writes is forced, because a compiled rung
writes its tags directly and no force can stop that write.  It also stays interpreted for
as long as a kernel cannot say what a scan adds to the state.  A rung may store a default
into a tag that the state does not have yet.

Compiled scans record no causal timelines.  The runner lists their range as unrecorded
scans.  The first question that reaches one of those scans steps it again.

Between real scans, the guarded loop of :mod:`pyrung.core.scan_trace` runs the scans that
repeat the one before.  Its scans end in the same kernel state that a real scan would
leave.  So everything here treats them alike.  A compiled stop predicate and the bounds
watch are guards inside the loop.  They fail before the scan that would matter commits.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from operator import itemgetter
from typing import TYPE_CHECKING, Any

from pyrung.core import jit_stats
from pyrung.core.bounds import TagConstraint, check_bounds
from pyrung.core.compiled_plc import CompiledPLC, absent_scalars
from pyrung.core.input_overrides import forces_meet_rung_writes
from pyrung.core.scan_trace import TOTALS, ScanLoop, may_store_a_default
from pyrung.core.state import SystemState
from pyrung.core.system_points import _MODE_RUN_KEY
from pyrung.core.time_mode import TimeMode, run_for_deadline

if TYPE_CHECKING:
    from pyrung.core.kernel import CompiledKernel
    from pyrung.core.runner import PLC

# Scans a run takes interpreted before it moves to the kernel.  Short runs never
# compile and keep their causal records; tests/fold_check.py lowers this to send
# every run through the kernel.
INTERPRETED_PREFIX = 1000

# Test mode: each is called with the runner and the materialized state after each
# firing of the guarded loop, so the scans between exits can be compared with stepping.
LOOP_OBSERVERS: list[Callable[[PLC, SystemState], None]] = []


def _stepped_scans_until(
    start: float, seconds: float, dt: float, *, max_scans: int = 5_000_000
) -> int | None:
    """Return how many fixed-step scans ``run_for(seconds)`` runs from a clock at *start*.

    The count adds *dt* the way stepping does, so float drift comes out the same.  Return
    None when *dt* cannot get there or the count would exceed *max_scans*.
    """
    if dt <= 0 or not math.isfinite(dt) or seconds / dt > max_scans:
        return None
    target = run_for_deadline(start, seconds, dt)
    t = start
    n = 0
    while t < target:
        t += dt
        n += 1
    return n


def _replace_tip_state(runner: PLC, state: SystemState) -> None:
    """Install *state* as the tip without a scan.

    Keep the runner's plain-dict read mirror of the tip tags while *state* has the tip's
    tags.  Any other change drops the mirror.  The next scan rebuilds it.
    """
    if runner._state_tags_read_cache_state is runner._state:
        if state.tags is runner._state.tags:
            runner._state_tags_read_cache_state = state
        else:
            runner._state_tags_read_cache_state = None
    runner._state = state


def _someone_watches_each_scan(plc: PLC) -> bool:
    for registration in plc._breakpoints_by_id.values():
        if registration.enabled and not registration.removed:
            return True
    for registration in plc._monitors_by_id.values():
        if registration.enabled and not registration.removed:
            return True
    return False


def _step(
    plc: PLC,
    scans: int,
    predicate: Callable[[SystemState], bool] | None,
) -> tuple[int, bool]:
    """Step up to *scans* interpreted scans; return the scans run and whether the run ends there.

    The run ends when *predicate* holds, a breakpoint asks to pause or the PLC enters STOP.
    """
    for used in range(1, scans + 1):
        plc._consume_pause_request()
        plc._run_single_scan(consume_pause_request=False)
        pause_requested = plc._consume_pause_request()
        hit = predicate is not None and bool(predicate(plc._state))
        if hit or pause_requested or not plc._running:
            if jit_stats.ACTIVE:
                jit_stats.add_scans("interpreted", used)
            return used, True
    if jit_stats.ACTIVE:
        jit_stats.add_scans("interpreted", scans)
    return scans, False


def run_scans(
    plc: PLC,
    scans: int,
    predicate: Callable[[SystemState], bool] | None = None,
    *,
    compiled_predicate: bool = True,
) -> SystemState:
    """Run *scans* scans, or until *predicate* holds on a committed scan.

    A scan in which the PLC enters STOP is the run's last.

    *compiled_predicate* says that *predicate* depends only on the state it is handed.
    A plain callable cannot promise that, so it keeps the run interpreted.
    """
    if not jit_stats.ACTIVE:
        return _run_scans(plc, scans, predicate, compiled_predicate, None)
    run = jit_stats.Run("run_for()/run_until()")
    try:
        return _run_scans(plc, scans, predicate, compiled_predicate, run)
    finally:
        run.end(plc._state.scan_id + 1)


def _run_scans(
    plc: PLC,
    scans: int,
    predicate: Callable[[SystemState], bool] | None,
    compiled_predicate: bool,
    run: jit_stats.Run | None,
) -> SystemState:
    prefix = max(1, INTERPRETED_PREFIX)
    used, stopped = _step(plc, min(scans, prefix), predicate)
    if stopped or used >= scans:
        if run is not None:
            jit_stats.add_decline("interpreted: ended in the interpreted prefix")
        return plc._state
    stays_interpreted = _why_interpreted(plc, predicate, compiled_predicate)
    if stays_interpreted is not None:
        if run is not None:
            jit_stats.add_decline(f"interpreted: {stays_interpreted}")
        _step(plc, scans - used, predicate)
        return plc._state
    kernel = plc._compiled_replay_supported_kernel()
    if kernel is None:
        if run is not None:
            jit_stats.add_decline("interpreted: no kernel")
        _step(plc, scans - used, predicate)
        return plc._state
    remaining = scans - used
    while remaining and _kernel_cannot_say_what_it_adds(plc, kernel):
        ran, stopped = _step(plc, min(remaining, prefix), predicate)
        TOTALS["interpreted: a tag not in the state may get its default"] += ran
        if run is not None:
            jit_stats.add_decline("interpreted: a tag not in the state may get its default")
        remaining -= ran
        if stopped:
            return plc._state
    if remaining:
        remaining = _run_compiled(plc, kernel, remaining, predicate, run)
    if remaining:
        _step(plc, remaining, predicate)
    return plc._state


def _why_interpreted(
    plc: PLC, predicate: Callable[[SystemState], bool] | None, compiled_predicate: bool
) -> str | None:
    if predicate is not None and not compiled_predicate:
        return "a callable stop predicate"
    if plc._replay_mode:
        return "replay mode"
    if plc._program is None:
        return "no program"
    if plc._time_mode != TimeMode.FIXED_STEP:
        return "not fixed-step time"
    if _someone_watches_each_scan(plc):
        return "a breakpoint or monitor"
    forces = plc._input_overrides.forces
    if forces and forces_meet_rung_writes(forces, plc._ensure_pdg()):
        return "a force on a tag that a rung writes"
    return None


def _kernel_cannot_say_what_it_adds(plc: PLC, kernel: CompiledKernel) -> bool:
    absent = absent_scalars(kernel, plc._state.tags)
    return may_store_a_default(kernel, absent) or any(name in plc._forces for name in absent)


def _run_compiled(
    plc: PLC,
    kernel: CompiledKernel,
    budget: int,
    predicate: Callable[[SystemState], bool] | None,
    run: jit_stats.Run | None = None,
) -> int:
    """Run up to *budget* kernel scans; return the scans left to step interpreted.

    The run undoes a scan that raises, or that may have written a value outside a tag's
    bounds.  The tip stays at the last state materialized, and the scans from there on step
    interpreted.  That raises or warns exactly as stepping does.
    """
    start = plc._state
    first_scan_id = start.scan_id + 1
    replay = CompiledPLC(
        plc._soft_exec_program(),
        initial_state=start,
        dt=plc._dt,
        compiled=kernel,
        exact_anchor=True,
        program_graph=plc._ensure_pdg,
    )
    # The base itself: a timedelta rounds, so a moved base can read 1 us apart.
    replay._set_rtc_internal(plc._rtc_base, plc._rtc_base_sim_time)
    replay.rtc_applied = []
    replay._input_overrides._forces.update(plc._input_overrides.forces)

    interval = plc._checkpoint_interval
    bounds = _BoundsWatch(replay, plc._constrained_tags) if plc._constrained_tags else None
    if bounds is not None and bounds.violated():
        # A value already out of range: a scan rewriting it warns, unseen here.
        if run is not None:
            jit_stats.add_decline("interpreted: a value already out of its bounds")
        return budget
    settled = start  # the last state known exact, and where a failed run resumes
    used = 0
    undone = False
    # Loop scans and real scans past *settled*, which an undone run takes back.
    unsettled = [0, 0]
    loop = ScanLoop(replay, kernel, budget, predicate, plc._constrained_tags)
    loop.jit = run
    plc._epoch_caches.on_tip_advanced()
    while used < budget:
        # Stop the loop at each checkpoint: it has to be installed on its scan.
        to_checkpoint = interval - replay._kernel.scan_id % interval
        ran = loop.advance(min(budget - used, to_checkpoint))
        if ran:
            used += ran
            unsettled[0] += ran
            checkpoint = replay._kernel.scan_id % interval == 0
            if checkpoint or LOOP_OBSERVERS:
                settled = replay._materialize_replay_state()
                unsettled = [0, 0]
                if checkpoint:
                    _install(plc, replay, settled, first_scan_id)
                    first_scan_id = settled.scan_id + 1
                for observer in LOOP_OBSERVERS:
                    observer(plc, settled)
            continue
        try:
            replay.step_replay(defer_flush=True)
        except Exception:
            loop.real_scan_failed("raised")
            undone = True
            break
        if bounds is not None and bounds.moved() and bounds.violated():
            loop.real_scan_failed("left bounds")
            undone = True
            break
        loop.real_scan_ran()
        used += 1
        unsettled[1] += 1
        scan_id = replay._kernel.scan_id
        checkpoint = scan_id % interval == 0
        # Only a real scan can enter STOP.  The guarded loop never runs a scan that turns on the
        # STOP command, or the scan after it, which reads the command.
        stopped = not replay._kernel.memory.get(_MODE_RUN_KEY, True)
        if predicate is None and not checkpoint and not stopped:
            continue
        state = replay._materialize_replay_state()
        settled = state
        unsettled = [0, 0]
        if checkpoint:
            _install(plc, replay, state, first_scan_id)
            first_scan_id = state.scan_id + 1
        if predicate is not None and predicate(state):
            loop.stop_held()
            break
        if stopped:
            break
    loop.finish()
    if undone:
        used = settled.scan_id - start.scan_id
        if run is not None:
            # These scans run again interpreted, and count there.
            run.undo(settled.scan_id)
            if unsettled[1]:
                jit_stats.add_scans("compiled", -unsettled[1])
            if any(unsettled):
                jit_stats.add_scans("undone", sum(unsettled))
    elif settled.scan_id != replay._kernel.scan_id:
        settled = replay._materialize_replay_state()
    if settled.scan_id != plc._state.scan_id:
        _install(plc, replay, settled, first_scan_id)
    if settled.scan_id > start.scan_id:
        plc._bounds_violations = {}
    return budget - used if undone else 0


class _BoundsWatch:
    """Notice a constrained tag changing, at the cost of a few C calls a scan.

    The kernel does not report writes, so an in-range rewrite goes unseen.  It
    cannot warn, and the watch starts from values known to be in range.
    """

    def __init__(self, replay: CompiledPLC, constrained: dict[str, TagConstraint]) -> None:
        kernel = replay._kernel
        self._constrained = constrained
        scalars = [n for n in constrained if n in kernel.tags and n not in replay._block_pos]
        cells: dict[str, list[tuple[str, int]]] = {}
        for name in constrained:
            position = replay._block_pos.get(name)
            if position is not None:
                cells.setdefault(position[0], []).append((name, position[1]))
        # (names, itemgetter, source): the getter always yields a tuple.
        self._groups: list[tuple[tuple[str, ...], Callable[[Any], Any], Any]] = []
        if scalars:
            self._groups.append((tuple(scalars), itemgetter(*scalars, scalars[0]), kernel.tags))
        for symbol, entries in cells.items():
            indices = [index for _name, index in entries]
            self._groups.append(
                (
                    tuple(name for name, _index in entries),
                    itemgetter(*indices, indices[0]),
                    kernel.blocks[symbol],
                )
            )
        self._seen = [get(source) for _names, get, source in self._groups]

    def moved(self) -> bool:
        now = [get(source) for _names, get, source in self._groups]
        if now == self._seen:
            return False
        self._seen = now
        return True

    def violated(self) -> bool:
        values = {
            name: value
            for (names, _get, _source), seen in zip(self._groups, self._seen, strict=True)
            for name, value in zip(names, seen, strict=False)
        }
        return bool(check_bounds(values, self._constrained))


def _install(
    plc: PLC, replay: CompiledPLC, state: SystemState, first_scan_id: int | None = None
) -> None:
    """Make *state* the tip and leave the runner as a commit would.

    The replay's RTC applies are recorded under their own scans.  The state is cached and
    checkpointed on its interval.  History is trimmed, and the run flags are read from the
    state.  Applies of scans past *state* wait.  If those scans are undone, the replay's
    applies go with them.  The scans from *first_scan_id* ran with no records.  They are
    noted before the trim, so the trim removes the ones before the oldest kept scan.
    """
    previous_tip = plc._state.scan_id
    applied = replay.rtc_applied or []
    while applied and applied[0][0] <= state.scan_id:
        scan_id, base, base_sim_time = applied.pop(0)
        plc._set_rtc_and_record(base, base_sim_time, scan_id=scan_id)
    _replace_tip_state(plc, state)
    plc._record_landing(first_scan_id)
    plc._apply_history_retention(state.scan_id)
    plc._sync_runtime_flags_from_state()
    if plc._playhead == previous_tip:
        plc._playhead = state.scan_id
