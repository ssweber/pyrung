"""Execution-flow ownership for DAP stepping/continue behavior.

Owns step, continue, and pause execution control paths.
Must preserve stop reasons, queue timing, and thread cleanup semantics.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from pyrung.core.runner import ScanStep
from pyrung.core.state import value_changed
from pyrung.dap.internal_tags import visible_tag_names

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]


def on_next(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    adapter._pause_executor()
    with adapter._state_lock:
        adapter._assert_can_step_locked()
        adapter._step_until(
            lambda step: step is None or step.kind == "rung",
        )
    return {}, [("stopped", scans_ended_body(adapter, "step"))]


def on_step_in(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    adapter._pause_executor()
    with adapter._state_lock:
        adapter._assert_can_step_locked()
        adapter._step_until(
            lambda step: (
                step is None or step.kind not in {"branch", "rung", "subroutine", "loop_body"}
            ),
        )
    return {}, [("stopped", scans_ended_body(adapter, "step"))]


def on_step_out(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    adapter._pause_executor()
    with adapter._state_lock:
        adapter._assert_can_step_locked()
        origin_step = adapter._current_step
        origin_ctx = adapter._current_ctx
        if origin_step is None:
            adapter._step_until(lambda _step: True)
        else:
            origin_depth = origin_step.depth
            origin_stack_len = len(origin_step.call_stack)
            adapter._step_until(
                lambda step: (
                    step is None
                    or len(step.call_stack) < origin_stack_len
                    or step.depth < origin_depth
                    or adapter._current_ctx is not origin_ctx
                ),
            )
    return {}, [("stopped", scans_ended_body(adapter, "step"))]


def in_stop(adapter: Any) -> bool:
    """Return True while the PLC is in STOP.

    After a scan, that means a rung stopped the PLC.  The next scan would restart it, so a
    command that runs scans ends there.
    """
    runner = adapter._runner
    return runner is not None and runner.mode == "stop"


def scans_ended_body(adapter: Any, reason: str) -> dict[str, Any]:
    """Return the body of the "stopped" event for a command that ran scans.

    In STOP the body has a ``description``, which VS Code shows in its call stack.
    """
    body = adapter._stopped_body(reason)
    if in_stop(adapter):
        body["description"] = "PLC in STOP"
    return body


def step_scan_locked(adapter: Any) -> None:
    """Run one whole scan, or the rest of the paused one, and stop with no scan open.

    A CLICK finishes its scan before it stops, so a stop between scans shows the committed
    scan.
    """
    if adapter._scan_gen is None and not adapter._advance_with_step_logpoints_locked():
        return  # A program with no rungs ran its whole scan in that one advance.
    while adapter._advance_with_step_logpoints_locked(start_next=False):
        pass

    from pyrung.dap.bounds_console import emit_bounds_violations

    emit_bounds_violations(adapter)


# What the continue worker is doing.  Only code that holds ``_state_lock`` changes it, and
# every check of whether the PLC runs reads it.
IDLE = "idle"  # No worker.
RUNNING = "running"  # The worker runs scans.
FINISHING = "finishing"  # The worker runs the open scan to its end, then stops.
STOPPING = "stopping"  # The worker scans no more and sends its stop.


def on_continue(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    with adapter._state_lock:
        adapter._require_runner_locked()
        start_worker_locked(adapter)
    return {"allThreadsContinued": True}, []


def start_worker_locked(adapter: Any) -> bool:
    """Start the continue worker, or return False when one is active."""
    if adapter._worker_phase != IDLE:
        return False
    adapter._pause_request = None
    adapter._pause_event.clear()
    adapter._worker_request = getattr(adapter._handling, "request", None)
    adapter._worker_phase = RUNNING
    thread = threading.Thread(
        target=adapter._continue_worker,
        daemon=True,
        name="pyrung-dap-continue",
    )
    adapter._continue_thread = thread
    thread.start()
    return True


def on_pause(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    request_pause(adapter, finish_scan=args.get("pyrungFinishScan") is True)
    return {}, []


def request_pause(adapter: Any, *, finish_scan: bool) -> None:
    """Ask the continue worker to stop.

    With *finish_scan* it runs the open scan to its end first, as a CLICK does, and stops
    with no scan open.  Otherwise it stops at the next rung.  A plain pause wins over one
    that finishes the scan.

    A long request can hold the state lock, and a pause must not wait for it.  So a pause
    leaves a request, and the worker takes it at its next step.
    """
    if not finish_scan:
        adapter._pause_request = STOPPING
    elif adapter._pause_request is None:
        adapter._pause_request = FINISHING
    adapter._pause_event.set()  # Wakes a worker that waits to pace its scans.


def _take_pause_request_locked(adapter: Any) -> None:
    """Move the worker to the phase that the pause asks for."""
    request = adapter._pause_request
    if request == STOPPING and adapter._worker_phase in (RUNNING, FINISHING):
        adapter._worker_phase = STOPPING
    elif request == FINISHING and adapter._worker_phase == RUNNING:
        adapter._worker_phase = FINISHING


#: Real-time pacing stops catching up once it falls this far behind.
PACE_MAX_LAG_SECONDS = 0.1

#: Minimum wall time between two continue-mode scan frames.
FRAME_INTERVAL_SECONDS = 0.033


class ScanPacer:
    """Keep simulation time ~= wall time x speed while continue runs.

    The caller calls ``delay()`` once per committed scan.  It returns how long to wait
    before the next scan.  Pacing never changes the scan period (dt).  It only inserts
    waits.  When the simulation falls more than ``PACE_MAX_LAG_SECONDS`` behind,
    ``delay()`` resets the baseline instead of bursting scans to catch up.
    """

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._speed = 0.0
        self._wall0: float | None = None
        self._sim0 = 0.0

    def delay(self, speed: float, sim_time: float) -> float:
        now = self._clock()
        if speed <= 0:
            self._wall0 = None
            return 0.0
        if self._wall0 is None or speed != self._speed or sim_time < self._sim0:
            self._reset(now, sim_time, speed)
            return 0.0
        ahead = self._wall0 + (sim_time - self._sim0) / speed - now
        if ahead > 0:
            return ahead
        if -ahead > PACE_MAX_LAG_SECONDS:
            self._reset(now, sim_time, speed)
        return 0.0

    def _reset(self, now: float, sim_time: float, speed: float) -> None:
        self._wall0 = now
        self._sim0 = sim_time
        self._speed = speed


class SpeedMeter:
    """Measures the ratio of simulation time to wall time while continue runs.

    The reading updates at most every ``WINDOW_SECONDS`` of wall time.  That keeps it
    steady enough to display ("6.3x" when the PLC cannot keep up).
    """

    WINDOW_SECONDS = 0.5

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._wall0: float | None = None
        self._sim0 = 0.0
        self.value: float | None = None

    def sample(self, sim_time: float) -> float | None:
        now = self._clock()
        if self._wall0 is None or sim_time < self._sim0:
            self._wall0, self._sim0 = now, sim_time
            return self.value
        elapsed = now - self._wall0
        if elapsed >= self.WINDOW_SECONDS:
            self.value = (sim_time - self._sim0) / elapsed
            self._wall0, self._sim0 = now, sim_time
        return self.value


#: The ``source`` of the frames that the continue worker emits.
WORKER_SOURCE: dict[str, Any] = {"origin": "worker", "command": "continue"}


def continue_worker(adapter: Any) -> None:
    from pyrung.dap.bounds_console import emit_bounds_violations
    from pyrung.dap.handlers.simulation import enter_stop_locked, frame_body_locked
    from pyrung.dap.session import ScanFrameBuffer

    clock = adapter._clock
    pacer = ScanPacer(clock)
    meter = SpeedMeter(clock)
    last_emit_time: float | None = None

    def _emit_scan_frame(*, force: bool = False, running: bool = True) -> None:
        nonlocal last_emit_time
        if not adapter._configuration_done:
            return
        now = clock()
        if (
            not force
            and last_emit_time is not None
            and (now - last_emit_time) < FRAME_INTERVAL_SECONDS
        ):
            return

        buffer = adapter._session.scan_frame_buffer
        if buffer is None:
            return

        with adapter._state_lock:
            if adapter._runner is None:
                return
            # A program with no rungs has no trace; its frames still carry the scan.
            no_rungs = not adapter._top_level_rungs(adapter._runner)
            if running:
                # The scan that the worker opened after this commit has run no rung yet.
                trace_body = adapter._live_trace_body_locked(allow_empty=force or no_rungs)
            else:
                trace_body = adapter._stop_trace_body_locked(allow_empty=True)
            if trace_body is None:
                return
            committed = adapter._runner.current_state
            # committed state: a frame's changes compare one committed scan with the last
            current_tags = dict(committed.tags)

            changes: list[dict[str, Any]] = []
            prev = buffer.previous_tags
            for tag_name in visible_tag_names(set(prev.keys()) | set(current_tags.keys())):
                old_val = prev.get(tag_name)
                new_val = current_tags.get(tag_name)
                if value_changed(old_val, new_val):
                    changes.append(
                        {
                            "tag": tag_name,
                            "previous": adapter._format_value(old_val),
                            "current": adapter._format_value(new_val),
                        }
                    )

            if changes and trace_body.get("scanId") != committed.scan_id:
                # A stop inside a scan shows that scan, and it has committed nothing.  The
                # changes go first, in a frame of the committed scan that they end at.
                adapter._enqueue_internal_event(
                    "pyrungScanFrame",
                    frame_body_locked(
                        adapter,
                        running=running,
                        trace_body=adapter._live_trace_body_locked(allow_empty=True),
                        changes=changes,
                        changes_scan_id=committed.scan_id,
                        source=WORKER_SOURCE,
                    ),
                )
                changes = []

            frame_body = frame_body_locked(
                adapter,
                running=running,
                trace_body=trace_body,
                changes=changes,
                changes_scan_id=committed.scan_id,
                monitors=buffer.monitors,
                snapshots=buffer.snapshots,
                outputs=buffer.outputs,
                source=WORKER_SOURCE,
            )
            # Queue the frame while the lock is held. The main thread builds its own frames under
            # the same lock, so it finds this older frame in the queue and sends it first.
            adapter._enqueue_internal_event("pyrungScanFrame", frame_body, worker_stop=not running)
        last_emit_time = now

        buffer.monitors = []
        buffer.snapshots = []
        buffer.outputs = []
        buffer.previous_tags = current_tags

    # Every way the worker ends sends one last frame (running False), then a ``stopped``
    # event with this reason. A disconnect (``_stop_event``) sends the frame only.
    stop: dict[str, Any] | None = None
    try:
        adapter._pending_predicate_pause = False
        with adapter._state_lock:
            runner = adapter._runner
            if runner is None:
                return
            adapter._session.scan_frame_buffer = ScanFrameBuffer(
                # committed state: a frame's changes compare one committed scan with the last
                previous_tags=dict(runner.current_state.tags),
            )

        try:
            while not adapter._stop_event.is_set():
                with adapter._state_lock:
                    if adapter._runner is None:
                        return
                    _take_pause_request_locked(adapter)
                    # A pause that finishes the scan keeps going until the open scan commits.
                    if adapter._worker_phase == FINISHING and adapter._scan_gen is None:
                        adapter._worker_phase = STOPPING
                    if adapter._worker_phase == STOPPING:
                        stop = adapter._stopped_body("pause")
                        break
                    finishing = adapter._worker_phase == FINISHING
                    old_scan_id = adapter._current_scan_id
                    old_state = adapter._runner.current_state
                    try:
                        advanced = adapter._advance_one_step_locked(start_next=not finishing)
                    except Exception:
                        # The scan did not commit. Drop it so the next step starts fresh.
                        invalidate_mid_scan(adapter)
                        raise
                    adapter._flush_pending_snapshots_locked()
                    hit_breakpoint = adapter._current_rung_hits_breakpoint_locked()
                    adapter._flush_pending_snapshots_locked()
                    hit_data_breakpoint = adapter._pending_predicate_pause
                    if hit_data_breakpoint:
                        adapter._pending_predicate_pause = False
                    committed = adapter._runner is not None and (
                        adapter._runner.current_state is not old_state
                    )
                    # With no rungs to step through, each advance is a whole committed scan.
                    scan_completed = (
                        advanced
                        and old_scan_id is not None
                        and adapter._current_scan_id != old_scan_id
                    ) or (not advanced and committed)
                    plc_stopped = committed and in_stop(adapter)
                    if plc_stopped:
                        # Set under the same lock as the scan, so that a request that comes
                        # next finds a worker that runs no more scans.
                        adapter._worker_phase = STOPPING
                        stop = scans_ended_body(
                            adapter, "data breakpoint" if hit_data_breakpoint else "pause"
                        )
                    speed = adapter._speed
                    sim_time = adapter._runner.current_state.timestamp if adapter._runner else 0.0

                if scan_completed:
                    if not plc_stopped:
                        _emit_scan_frame()
                    emit_bounds_violations(adapter)

                if plc_stopped:
                    break  # The worker's last frame shows this scan.

                if hit_breakpoint:
                    stop = adapter._stopped_body("breakpoint")
                    break

                if hit_data_breakpoint:
                    stop = adapter._stopped_body("data breakpoint")
                    break

                if committed:
                    adapter._actual_speed = meter.sample(sim_time)
                wait = pacer.delay(speed, sim_time) if committed else 0.0
                if wait > 0:
                    adapter._pace_wait(wait)
                elif not advanced and speed <= 0:
                    time.sleep(0.005)
        except Exception as exc:
            # A raise in the scan, a frame or a bounds check ends the run like any other stop.
            stop = {**adapter._stopped_body("exception"), "text": str(exc) or repr(exc)}
        with adapter._state_lock:
            # From here on a request's frame says the PLC is not running.  It shows the stop,
            # as the worker's last frame does.
            adapter._worker_phase = STOPPING
            # A STOP asked for while the worker ran waits for its end, whatever ends it.
            if adapter._pending_stop and adapter._runner is not None:
                enter_stop_locked(adapter, line=adapter._pending_stop)
        try:
            _emit_scan_frame(force=True, running=False)
        except Exception:
            pass  # The stopped event still goes out.
    finally:
        with adapter._state_lock:
            adapter._continue_thread = None
            adapter._worker_phase = IDLE
            adapter._pause_request = None
            adapter._pending_predicate_pause = False
            # A STOP asked for after the worker's last frame still takes effect.
            if adapter._pending_stop and adapter._runner is not None:
                enter_stop_locked(adapter, line=adapter._pending_stop)
            adapter._pending_stop = None
            adapter._actual_speed = None
            adapter._session.scan_frame_buffer = None
            adapter._pause_event.clear()
            # A client may answer "stopped" with "continue" at once.  This worker has cleared
            # its thread and its flags by then, so that request starts a new worker.
            if stop is not None:
                adapter._enqueue_internal_event("stopped", stop, worker_stop=True)
                # A stop that a request causes sends its trace after "stopped", and so does this.
                trace_body = adapter._stop_trace_body_locked()
                if trace_body is not None:
                    adapter._enqueue_internal_event("pyrungTrace", trace_body, worker_stop=True)


def invalidate_mid_scan_if_forces_changed(adapter: Any, before: dict[str, Any]) -> None:
    """Drop a paused scan only if a request changed the forces from *before*.

    An unforce of a tag with no force, or a force to the value it already has, keeps the
    step position.
    """
    if dict(adapter._require_runner_locked().forces) != before:
        invalidate_mid_scan(adapter)


def invalidate_mid_scan(adapter: Any) -> None:
    """Drop a paused scan so the next step starts the scan again from its first rung.

    A request that changes a force or a patch while a scan is paused calls this.  The
    restarted scan then applies the change.  Without the drop, the change would wait for
    the scan after it.

    The dropped scan never commits, so the patches it applied stay queued for the next
    scan.  Closing the generator ends the scan now, rather than whenever Python frees it.
    """
    if adapter._scan_gen is None:
        return
    adapter._scan_gen.close()
    adapter._scan_gen = None
    capture = getattr(adapter, "_capture", None)
    if capture is not None and capture.recording:
        capture.scan_restarted(adapter._session.scans_committed)
    adapter._current_step = None
    adapter._current_rung_index = None
    adapter._current_rung = None
    adapter._current_ctx = None
    # With no scan open, the next frame carries the last committed scan.  A "stopped" event
    # here would double the one that a mode change or a replay already sends.
    # The call stack still shows the dropped rung.  The thread that ran the command sends an
    # "invalidated" event, unless a "stopped" event is sent or queued first.  A running worker's
    # call stack is not on show, so its drops need no event.
    if not adapter._thread_running_locked():
        adapter._mark_stack_stale_locked()


def advance_one_step_locked(adapter: Any, *, start_next: bool = True) -> bool:
    """Advance to the next step, and return False when no scan is open after it.

    When the open scan ends, it commits.  With *start_next* the next scan then opens at its
    first step.  Without it, no scan is open.  No scan opens after one in which the PLC
    enters STOP, because opening a scan restarts the PLC.  A program with no rungs runs one
    whole scan.
    """
    runner = adapter._require_runner_locked()
    if not adapter._top_level_rungs(runner):
        restart_from_stop_locked(adapter)
        before = runner.current_state
        _take_recorded_scan_time(adapter, runner)
        runner.step()
        _note_commit_locked(adapter, runner, before)
        _close_scan_locked(adapter)
        return False

    try:
        if adapter._scan_gen is None:
            _start_scan_locked(adapter, runner)
        before = runner.current_state
        try:
            step = next(adapter._scan_gen)
        except StopIteration:
            # The generator ends after it commits the scan.
            _note_commit_locked(adapter, runner, before)
            if not start_next or in_stop(adapter):
                _close_scan_locked(adapter)
                return False
            _start_scan_locked(adapter, runner)
            step = next(adapter._scan_gen)
    except Exception:
        # A raise ends the generator before its scan commits.  The next advance must start
        # a fresh scan, and must not count the dead one as committed.
        invalidate_mid_scan(adapter)
        raise

    adapter._current_step = step
    adapter._current_rung_index = step.rung_index
    adapter._current_rung = step.rung
    adapter._current_ctx = step.ctx
    return True


def _close_scan_locked(adapter: Any) -> None:
    adapter._scan_gen = None
    adapter._current_scan_id = None
    adapter._current_step = None
    adapter._current_rung_index = None
    adapter._current_rung = None
    adapter._current_ctx = None


def restart_from_stop_locked(adapter: Any) -> None:
    """Put a PLC that is in STOP back in RUN, as its next scan would, and run no scan.

    A command that counts time calls this before it reads the clock, because the restart
    sets the clock back to 0.
    """
    if not in_stop(adapter):
        return
    adapter._runner.start()
    capture = getattr(adapter, "_capture", None)
    if capture is not None:
        capture.plc_restarted(adapter._session.scans_committed)


def _start_scan_locked(adapter: Any, runner: Any) -> None:
    restart_from_stop_locked(adapter)
    _take_recorded_scan_time(adapter, runner)
    adapter._scan_gen = runner.debug.scan_steps_debug()
    adapter._current_scan_id = runner.current_state.scan_id + 1


def _take_recorded_scan_time(adapter: Any, runner: Any) -> None:
    """Give the scan about to start the next time that ``scan_times`` queued.

    The time stays queued until the scan commits, because a restarted scan takes it again.
    """
    queued = adapter._session.scan_times
    if queued:
        runner._dt_override_for_next_scan = queued[0]


def _note_commit_locked(adapter: Any, runner: Any, before: Any) -> None:
    """Count the scan that just ended, if it committed a state other than *before*."""
    if runner.current_state is before:
        return
    session = adapter._session
    session.scans_committed += 1
    if session.scan_times:
        session.scan_times.popleft()
    capture = getattr(adapter, "_capture", None)
    if capture is not None and capture.recording:
        capture.scan_committed(runner.current_state.memory.get("_dt"))
        if in_stop(adapter):
            capture.plc_stopped(session.scans_committed)


def advance_with_step_logpoints_locked(adapter: Any, *, start_next: bool = True) -> bool:
    advanced = adapter._advance_one_step_locked(start_next=start_next)
    adapter._flush_pending_snapshots_locked()
    adapter._process_logpoints_for_current_rung_locked()
    adapter._flush_pending_snapshots_locked()
    return advanced


def step_until(adapter: Any, should_stop: Callable[[ScanStep | None], bool]) -> None:
    if not adapter._advance_with_step_logpoints_locked():
        return
    while not should_stop(adapter._current_step):
        if not adapter._advance_with_step_logpoints_locked():
            return


def assert_can_step_locked(adapter: Any) -> None:
    adapter._require_runner_locked()
    if adapter._thread_running_locked():
        raise adapter.DAPAdapterError(
            "Cannot step while the debugger is running scans. Pause first."
        )


def thread_running_locked(adapter: Any) -> bool:
    """Return True while a continue worker is active, stopping included."""
    return adapter._worker_phase != IDLE


def executor_running_locked(adapter: Any) -> bool:
    """Return True while the continue worker runs scans, finishing the last one included."""
    return adapter._worker_phase in (RUNNING, FINISHING)


def current_rung_hits_breakpoint_locked(adapter: Any) -> bool:
    return _rung_hits_breakpoint_locked(adapter, adapter._current_rung, adapter._current_scan_id)


def stop_at_next_scan_breakpoint_locked(adapter: Any) -> bool:
    """Between scans, stop on a breakpoint at the first rung of the next scan.

    A breakpoint stops inside a scan, so a hit opens the next scan at that rung.  With no
    hit, no scan opens.  The breakpoint's condition reads the committed state, whether or not
    a scan is open.
    """
    runner = adapter._require_runner_locked()
    rungs = adapter._top_level_rungs(runner)
    if adapter._scan_gen is not None or not rungs:
        return False
    if not _rung_hits_breakpoint_locked(adapter, rungs[0], runner.current_state.scan_id + 1):
        return False
    adapter._advance_with_step_logpoints_locked()
    return True


def _rung_hits_breakpoint_locked(adapter: Any, rung: Any, scan_id: int | None) -> bool:
    return adapter._breakpoints.current_rung_hits_breakpoint(
        current_rung=rung,
        current_scan_id=scan_id,
        runner=adapter._runner,
        on_logpoint_hit=lambda breakpoint, state, scan_id: adapter._handle_logpoint_hit_locked(
            breakpoint,
            state,
            active_scan_id=scan_id,
        ),
    )


def process_logpoints_for_current_rung_locked(adapter: Any) -> None:
    adapter._breakpoints.process_logpoints_for_current_rung(
        current_rung=adapter._current_rung,
        current_scan_id=adapter._current_scan_id,
        runner=adapter._runner,
        on_logpoint_hit=lambda breakpoint, state, scan_id: adapter._handle_logpoint_hit_locked(
            breakpoint,
            state,
            active_scan_id=scan_id,
        ),
    )
