"""Debug Adapter Protocol server for pyrung."""

from __future__ import annotations

import queue
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping
from dataclasses import replace
from typing import Any, BinaryIO, ClassVar, TypeVar

ParsedArgs = TypeVar("ParsedArgs")

from pyrung.core import PLC
from pyrung.core.context import ScanContext
from pyrung.core.debug_trace import RungTraceEvent, TraceEvent, TraceRegion
from pyrung.core.rung import Rung
from pyrung.core.runner import ScanStep
from pyrung.core.state import SystemState
from pyrung.core.storage import REAL_MAX, char_to_byte, holds_char
from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME
from pyrung.dap import execution_flow
from pyrung.dap.args import parse_args
from pyrung.dap.breakpoints import BreakpointManager, SourceBreakpoint
from pyrung.dap.cancel import CancelToken, is_stop_request
from pyrung.dap.errors import DAPAdapterError
from pyrung.dap.formatter import DAPFormatter
from pyrung.dap.handlers import (
    breakpoint_requests,
    causal,
    force_patch,
    graph_slice,
    history_seek,
    lifecycle_launch,
    link_requests,
    monitor_data_breakpoints,
    simulation,
    stack_variables_evaluate,
)
from pyrung.dap.internal_tags import visible_tags
from pyrung.dap.protocol import (
    MessageSequencer,
    make_event,
    make_response,
    read_message,
    write_message,
)
from pyrung.dap.session import DebugSession
from pyrung.dap.waiting import WaitingTable

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]


def _settled_rung_event(events: tuple[RungTraceEvent, ...]) -> RungTraceEvent:
    """Return the rung's first event (its own step) with every region as the scan left them.

    The trace of a rung or branch step holds a region for that rung or branch, then one
    for each of its direct branches, in order.  So does each step of an instruction on it.
    A branch reads its conditions when the scan reaches it, so its region is final only
    from then on.  A later event has the final region.

    This function matches regions by the event's place in the rung's tree
    (``branch_path``), not by their source span, because two branches built by one helper
    share a span.  It keeps nested branches too, including those under an unpowered
    branch.  Such a branch has no step of its own, but its instructions do.  It skips the
    steps of a called subroutine or a loop body, because they are not this rung's.
    """
    first = events[0]
    if first.trace is None or len(events) == 1:
        return first
    settled: dict[tuple[int, ...], TraceRegion] = {}
    for event in events:
        path = event.branch_path
        if event.trace is None or path is None or event.call_stack != first.call_stack:
            continue
        regions = event.trace.regions
        if not regions or regions[0].kind == "instruction":
            continue
        settled[path] = regions[0]
        for ordinal, region in enumerate(regions[1:]):
            settled[(*path, ordinal)] = region
    if not settled:
        return first
    return replace(first, trace=TraceEvent(regions=[settled[path] for path in sorted(settled)]))


class DAPAdapter:
    """DAP orchestrator that routes protocol commands to internal handler modules."""

    DAPAdapterError = DAPAdapterError

    TRACE_VERSION = 1
    THREAD_ID = 1
    TAGS_SCOPE_REF = 1
    FORCES_SCOPE_REF = 2
    MEMORY_SCOPE_REF = 3
    MONITORS_SCOPE_REF = 4

    def __init__(
        self,
        *,
        in_stream: BinaryIO | None = None,
        out_stream: BinaryIO | None = None,
    ) -> None:
        self._in_stream = in_stream if in_stream is not None else sys.stdin.buffer
        self._out_stream = out_stream if out_stream is not None else sys.stdout.buffer
        self._seq = MessageSequencer()
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue()
        self._reader_thread: threading.Thread | None = None
        self._continue_thread: threading.Thread | None = None
        self._pause_event = threading.Event()
        self._stop_event = threading.Event()
        self._state_lock = threading.Lock()
        self._cancel = CancelToken()
        self._formatter = DAPFormatter()
        self._session = DebugSession()

        self._breakpoints = BreakpointManager()
        self._monitor_handles: dict[int, Any] = {}
        self._monitor_meta: dict[int, monitor_data_breakpoints.MonitorMeta] = {}
        self._monitor_scope_ref: int = self.MONITORS_SCOPE_REF
        self._monitor_values: dict[int, str] = {}
        self._data_bp_handles: dict[str, Any] = {}
        self._data_bp_meta: dict[str, monitor_data_breakpoints.DataBreakpointMeta] = {}
        self._pending_snapshot_labels_by_scan: dict[int, set[str]] = {}

        from pyrung.dap.capture import CaptureBuffer

        self._capture = CaptureBuffer()
        self._live_server: Any = None
        self._harness: Any = None
        # The runner on which a history panel refresh last ran out of what it may step again.
        self._tag_changes_ran_out_on: Any = None
        # Bench links (pyrung.dap.links): session wiring over the program's
        # declared links, kept across reloads.
        self._bench_links: dict[str, Any] = {}
        self._bench_links_on = True
        self._links_revision = 0
        # The forces on addresses that no rung uses yet (pyrung.dap.waiting).  Each change
        # replaces the whole table.
        self._waiting = WaitingTable()
        self._bounds_accumulator: dict[str, Any] = {}

        # Simulator controls: real-time pacing, STOP requests from Modbus,
        # Click address resolution, and the optional Modbus TCP server.
        self._speed: float = 0.0
        self._clock: Callable[[], float] = time.monotonic
        self._pace_wait: Callable[[float], object] = self._pause_event.wait
        # The line that a recording gets when a STOP that waits on the worker is entered.
        self._pending_stop: str | None = None
        # What the continue worker is doing, one of the phases in execution_flow.
        self._worker_phase = execution_flow.IDLE
        # The request that each thread is handling.  A thread of ``pyrung live`` handles none.
        self._handling = threading.local()
        # The request that started the latest continue worker, or None for a live command.
        self._worker_request: dict[str, Any] | None = None
        # A pause that the worker has not taken yet.  A pause does not wait for the state lock.
        self._pause_request: str | None = None
        # launch.keepForcesOnRun; None leaves the program's own setting.
        self._keep_forces_on_run: bool | None = None
        self._click_provider: Any = None
        self._modbus_fallback: Any = None
        self._has_tag_map = False
        self._tag_map: Any = None
        self._modbus: Any = None
        self._actual_speed: float | None = None
        self._state_frame_lock = threading.Lock()
        self._state_frame_queued = False
        self._state_frame_source: dict[str, Any] | None = None
        # Records initialize's supportsInvalidatedEvent.  A client that leaves it out gets
        # no ``invalidated`` event.
        self._client_supports_invalidated = False
        # Holds the id of each thread whose command dropped a paused scan.  Each thread
        # sends its own "invalidated" event, so a Modbus write never sends one for a request
        # still running on the main thread.  A "stopped" event, sent or queued, clears them
        # all, because the client fetches the call stack after it anyway.
        self._stack_stale_threads: set[int] = set()

        import pyrung.dap.bounds_console  # noqa: F401
        import pyrung.dap.harness_console  # noqa: F401
        import pyrung.dap.links  # noqa: F401
        import pyrung.dap.reload_console  # noqa: F401

    @property
    def _runner(self) -> PLC | None:
        return self._session.runner

    @_runner.setter
    def _runner(self, value: PLC | None) -> None:
        # Only the session's own runner may drop the session's waiting forces.  A runner it
        # let go of, or a fork, restarts without touching them.
        old = self._session.runner
        if old is not None and old is not value:
            old._on_forces_cleared = None
        if value is not None:
            value._on_forces_cleared = self._drop_waiting_forces
        self._session.runner = value

    def _drop_waiting_forces(self) -> None:
        """Drop the waiting forces, as a STOP -> RUN or a reboot drops the runner's forces."""
        self._waiting = self._waiting.without_forces()

    @property
    def _scan_gen(self) -> Generator[ScanStep, None, None] | None:
        return self._session.scan_gen

    @_scan_gen.setter
    def _scan_gen(self, value: Generator[ScanStep, None, None] | None) -> None:
        self._session.scan_gen = value

    @property
    def _current_scan_id(self) -> int | None:
        return self._session.current_scan_id

    @_current_scan_id.setter
    def _current_scan_id(self, value: int | None) -> None:
        self._session.current_scan_id = value

    @property
    def _current_step(self) -> ScanStep | None:
        return self._session.current_step

    @_current_step.setter
    def _current_step(self, value: ScanStep | None) -> None:
        self._session.current_step = value

    @property
    def _current_rung_index(self) -> int | None:
        return self._session.current_rung_index

    @_current_rung_index.setter
    def _current_rung_index(self, value: int | None) -> None:
        self._session.current_rung_index = value

    @property
    def _current_rung(self) -> Rung | None:
        return self._session.current_rung

    @_current_rung.setter
    def _current_rung(self, value: Rung | None) -> None:
        self._session.current_rung = value

    @property
    def _current_ctx(self) -> ScanContext | None:
        return self._session.current_ctx

    @_current_ctx.setter
    def _current_ctx(self, value: ScanContext | None) -> None:
        self._session.current_ctx = value

    @property
    def _program_path(self) -> str | None:
        return self._session.program_path

    @_program_path.setter
    def _program_path(self, value: str | None) -> None:
        self._session.program_path = value

    @property
    def _pending_predicate_pause(self) -> bool:
        return self._session.pending_predicate_pause

    @_pending_predicate_pause.setter
    def _pending_predicate_pause(self, value: bool) -> None:
        self._session.pending_predicate_pause = value

    @property
    def _configuration_done(self) -> bool:
        return self._session.configuration_done

    @_configuration_done.setter
    def _configuration_done(self, value: bool) -> None:
        self._session.configuration_done = value

    def run(self) -> None:
        """Run the adapter loop until EOF or disconnect."""
        self._reader_thread = threading.Thread(
            target=self._reader_loop, daemon=True, name="pyrung-dap-reader"
        )
        self._reader_thread.start()

        while not self._stop_event.is_set():
            try:
                item = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue

            kind = item.get("kind")
            if kind == "request":
                self.handle_request(item["message"])
                continue
            if kind == "stop_answer":
                self._send_stop_answer(item["message"], item["text"])
                continue
            if kind == "internal_event":
                self._send_event(item["event"], item.get("body"))
                continue
            if kind == "state_frame":
                self._send_state_frame()
                continue
            if kind == "eof":
                self._stop_event.set()

        self._pause_event.set()
        thread = self._continue_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)

    def _reader_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                message = read_message(self._in_stream)
            except Exception:
                self._queue.put({"kind": "eof"})
                return
            if message is None:
                self._queue.put({"kind": "eof"})
                return
            if message.get("type") != "request":
                continue
            if is_stop_request(message):
                # The main thread may be running the very command that this stop ends, so
                # the stop takes effect now.  Its answer waits its turn in the queue.
                text = self._cancel.stop()
                self._queue.put({"kind": "stop_answer", "message": message, "text": text})
                continue
            self._queue.put({"kind": "request", "message": message})

    def handle_request(self, request: dict[str, Any]) -> None:
        """Handle one already-parsed DAP request object."""
        # The worker may have stopped while this request waited in the queue. The client must
        # learn of that stop before it gets the answer or an event of this request.
        self._handling.request = request
        stop_sent = self._send_worker_stop(request)
        command = request.get("command")
        if not isinstance(command, str):
            self._send_response(request, success=False, message="Invalid request command")
            return
        if is_stop_request(request):
            # Answer a stop without the state lock, because a console command sent over
            # ``pyrung live`` may hold it.
            self._send_stop_answer(request, self._cancel.stop())
            return

        handler = getattr(self, f"_on_{command}", None)
        if handler is None:
            self._send_response(request, success=False, message=f"Unsupported command: {command}")
            return

        check_state = command not in simulation.LOCK_FREE_COMMANDS
        if check_state:
            with self._state_lock:
                before = self._state_fingerprint_locked()
        try:
            try:
                body, events = handler(request.get("arguments") or {})
            finally:
                # The handler may have paused the continue worker. A later ``stopped`` event of
                # that worker would hide the ``stopped`` event of this request.  If the handler
                # started a worker that has stopped already, that stop goes out after the answer.
                if check_state:
                    stop_sent = self._send_worker_stop(request) or stop_sent
            self._send_response(request, success=True, body=body)
            for event_name, event_body in events:
                self._send_event(event_name, event_body)
                if event_name == "stopped":
                    self._emit_trace_event()
        except DAPAdapterError as exc:
            self._send_response(request, success=False, body=exc.body(), message=str(exc))
        except Exception as exc:  # pragma: no cover - defensive fail-safe path
            self._send_response(request, success=False, message=f"Internal adapter error: {exc}")
        if not check_state:
            return
        with self._state_lock:
            changed = self._state_fingerprint_locked() != before
            stale = self._take_stale_stack_locked()
        if changed:
            # After a stop, the frame of an earlier Modbus write or live command goes first, so
            # that the last frame names this request.
            if stop_sent and self._take_queued("state_frame", lambda _item: True):
                self._send_state_frame()
            self._send_state_frame(simulation.request_source(command, request.get("arguments")))
        if stale:
            self._send_event(*self._stack_invalidated_event())

    def _send_response(
        self,
        request: dict[str, Any],
        *,
        success: bool,
        body: dict[str, Any] | None = None,
        message: str | None = None,
    ) -> None:
        envelope = make_response(
            seq=self._seq.next(),
            request=request,
            success=success,
            body=body,
            message=message,
        )
        write_message(self._out_stream, envelope)

    def _send_stop_answer(self, request: dict[str, Any], text: str) -> None:
        """Answer an ``evaluate`` of a console ``stop`` with the text that ``stop()`` returned."""
        self._send_response(request, success=True, body={"result": text, "variablesReference": 0})

    def _send_event(self, event: str, body: dict[str, Any] | None = None) -> None:
        if event == "stopped":
            self._stack_stale_threads.clear()
        envelope = make_event(seq=self._seq.next(), event=event, body=body)
        write_message(self._out_stream, envelope)

    def _mark_stack_stale_locked(self) -> None:
        """Note that this thread's command dropped a paused scan."""
        self._stack_stale_threads.add(threading.get_ident())

    def _take_stale_stack_locked(self) -> bool:
        """Return True once after this thread's command drops a paused scan.

        The caller then sends :meth:`_stack_invalidated_event`.  A client that did not declare
        ``supportsInvalidatedEvent`` gets nothing.
        """
        ident = threading.get_ident()
        stale = ident in self._stack_stale_threads
        self._stack_stale_threads.discard(ident)
        return stale and self._client_supports_invalidated

    def _stack_invalidated_event(self) -> tuple[str, dict[str, Any]]:
        """Return the event that makes the client fetch the call stack again.

        VS Code then highlights the rung where the next step starts, not the rung of the
        dropped scan.
        """
        return "invalidated", {"areas": ["stacks"], "threadId": self.THREAD_ID}

    def _enqueue_internal_event(
        self, event: str, body: dict[str, Any] | None = None, *, worker_stop: bool = False
    ) -> None:
        """Queue *event* for the main thread to send.

        The continue worker sets *worker_stop* on the events that tell the client it stopped.
        """
        if event == "stopped":
            # The queued stop goes out after this request's answer.  An "invalidated" event
            # sent now would make the client fetch the call stack twice.
            self._stack_stale_threads.clear()
        item = {"kind": "internal_event", "event": event, "body": body, "worker_stop": worker_stop}
        if worker_stop:
            item["started_by"] = self._worker_request
        self._queue.put(item)

    def _send_worker_stop(self, request: dict[str, Any]) -> bool:
        """Send the queued events of a continue worker's stop now, and the events before them.

        Leave the stop of a worker that *request* started in the queue.  Return False if there
        is no event to send.
        """
        events = self._take_queued(
            "internal_event",
            lambda item: item.get("worker_stop") and item["started_by"] is not request,
        )
        for item in events:
            self._send_event(item["event"], item.get("body"))
        return bool(events)

    def _take_queued(
        self, kind: str, up_to: Callable[[dict[str, Any]], object]
    ) -> list[dict[str, Any]]:
        """Remove the items of *kind* from the queue and return them in their order.

        Leave every item that is behind the last one for which *up_to* is true.
        """
        with self._queue.mutex:
            items = list(self._queue.queue)
            end = max((i for i, item in enumerate(items, start=1) if up_to(item)), default=0)
            taken = [item for item in items[:end] if item.get("kind") == kind]
            rest = [item for item in items[:end] if item.get("kind") != kind]
            self._queue.queue.clear()
            self._queue.queue.extend(rest + items[end:])
        return taken

    def _state_fingerprint_locked(self) -> tuple[Any, ...] | None:
        return simulation.state_fingerprint_locked(self)

    def _send_state_frame(self, source: dict[str, Any] | None = None) -> None:
        """Send a ``pyrungScanFrame`` describing the current state now.

        Without *source*, sends the queued frame with its latest source.

        The continue worker builds and queues each of its frames under the state lock.  So a
        worker frame that is in the queue when this frame is built shows no later state, and
        it goes out first.  The events queued before that worker frame go out before it.
        """
        if source is None:
            with self._state_frame_lock:
                self._state_frame_queued = False
                source = self._state_frame_source
                self._state_frame_source = None
        with self._state_lock:
            body = simulation.state_frame_body_locked(self, source)
            earlier = self._take_queued(
                "internal_event", lambda item: item.get("event") == "pyrungScanFrame"
            )
        for item in earlier:
            self._send_event(item["event"], item.get("body"))
        if body is not None:
            self._send_event("pyrungScanFrame", body)

    def _request_state_frame(self, source: dict[str, Any]) -> None:
        """Queue one ``pyrungScanFrame`` from any thread.

        Requests coalesce until the frame is sent; the last *source* wins.
        """
        with self._state_frame_lock:
            self._state_frame_source = source
            if self._state_frame_queued:
                return
            self._state_frame_queued = True
        self._queue.put({"kind": "state_frame"})

    def _pause_executor(self) -> None:
        simulation.pause_executor(self)

    def _executor_running_locked(self) -> bool:
        """Return True while the continue worker runs scans, finishing the last one included."""
        return execution_flow.executor_running_locked(self)

    def _resolve_target_locked(self, target: str) -> str:
        return simulation.resolve_target_locked(self, target)

    def _emit_trace_event(self) -> None:
        with self._state_lock:
            body = self._stop_trace_body_locked()
        if body is not None:
            self._send_event("pyrungTrace", body)

    def _parse_request_args(self, model: type[ParsedArgs], args: Any) -> ParsedArgs:
        """Parse handler arguments while preserving legacy non-object failures."""
        if not isinstance(args, dict):
            typename = type(args).__name__
            raise AttributeError(f"'{typename}' object has no attribute 'get'")
        return parse_args(model, args, error=DAPAdapterError)

    def _on_initialize(self, _args: dict[str, Any]) -> HandlerResult:
        return lifecycle_launch.on_initialize(self, _args)

    def _on_configurationDone(self, _args: dict[str, Any]) -> HandlerResult:
        return lifecycle_launch.on_configuration_done(self, _args)

    def _on_disconnect(self, _args: dict[str, Any]) -> HandlerResult:
        return lifecycle_launch.on_disconnect(self, _args)

    def _on_terminate(self, _args: dict[str, Any]) -> HandlerResult:
        return lifecycle_launch.on_terminate(self, _args)

    def _on_threads(self, _args: dict[str, Any]) -> HandlerResult:
        return lifecycle_launch.on_threads(self, _args)

    def _on_launch(self, args: dict[str, Any]) -> HandlerResult:
        return lifecycle_launch.on_launch(self, args)

    def _discover_runner(self, namespace: dict[str, Any]) -> PLC:
        return lifecycle_launch.discover_runner(self, namespace)

    def _on_stackTrace(self, args: dict[str, Any]) -> HandlerResult:
        return stack_variables_evaluate.on_stack_trace(self, args)

    def _on_scopes(self, _args: dict[str, Any]) -> HandlerResult:
        return stack_variables_evaluate.on_scopes(self, _args)

    def _on_variables(self, args: dict[str, Any]) -> HandlerResult:
        return stack_variables_evaluate.on_variables(self, args)

    def _on_next(self, _args: dict[str, Any]) -> HandlerResult:
        return execution_flow.on_next(self, _args)

    def _on_stepIn(self, _args: dict[str, Any]) -> HandlerResult:
        return execution_flow.on_step_in(self, _args)

    def _on_stepOut(self, _args: dict[str, Any]) -> HandlerResult:
        return execution_flow.on_step_out(self, _args)

    def _on_continue(self, _args: dict[str, Any]) -> HandlerResult:
        return execution_flow.on_continue(self, _args)

    def _on_pause(self, _args: dict[str, Any]) -> HandlerResult:
        return execution_flow.on_pause(self, _args)

    def _on_setBreakpoints(self, args: dict[str, Any]) -> HandlerResult:
        return breakpoint_requests.on_set_breakpoints(self, args)

    def _requested_breakpoints(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        return breakpoint_requests.requested_breakpoints(self, args)

    def _on_evaluate(self, args: dict[str, Any]) -> HandlerResult:
        return stack_variables_evaluate.on_evaluate(self, args)

    def _evaluate_watch_expression_locked(self, expression: str) -> Any:
        return stack_variables_evaluate.evaluate_watch_expression_locked(self, expression)

    def _effective_evaluate_state_locked(self) -> SystemState:
        return stack_variables_evaluate.effective_evaluate_state_locked(self)

    def _expression_references(self, expr: Any) -> set[str]:
        return stack_variables_evaluate.expression_references(self, expr)

    def _state_has_reference(self, state: SystemState, name: str) -> bool:
        return stack_variables_evaluate.state_has_reference(self, state, name)

    def _state_value_for_reference(self, state: SystemState, name: str) -> Any:
        return stack_variables_evaluate.state_value_for_reference(self, state, name)

    def _on_dataBreakpointInfo(self, args: dict[str, Any]) -> HandlerResult:
        return monitor_data_breakpoints.on_data_breakpoint_info(self, args)

    def _on_setDataBreakpoints(self, args: dict[str, Any]) -> HandlerResult:
        return monitor_data_breakpoints.on_set_data_breakpoints(self, args)

    def _on_pyrungAddMonitor(self, args: dict[str, Any]) -> HandlerResult:
        return monitor_data_breakpoints.on_pyrung_add_monitor(self, args)

    def _on_pyrungRemoveMonitor(self, args: dict[str, Any]) -> HandlerResult:
        return monitor_data_breakpoints.on_pyrung_remove_monitor(self, args)

    def _on_pyrungListMonitors(self, _args: dict[str, Any]) -> HandlerResult:
        return monitor_data_breakpoints.on_pyrung_list_monitors(self, _args)

    def _on_pyrungFindLabel(self, args: dict[str, Any]) -> HandlerResult:
        return monitor_data_breakpoints.on_pyrung_find_label(self, args)

    def _on_pyrungHistoryInfo(self, _args: dict[str, Any]) -> HandlerResult:
        return history_seek.on_pyrung_history_info(self, _args)

    def _on_pyrungSeek(self, args: dict[str, Any]) -> HandlerResult:
        return history_seek.on_pyrung_seek(self, args)

    def _on_pyrungTagChanges(self, args: dict[str, Any]) -> HandlerResult:
        return history_seek.on_pyrung_tag_changes(self, args)

    def _on_pyrungForkAt(self, args: dict[str, Any]) -> HandlerResult:
        return history_seek.on_pyrung_fork_at(self, args)

    def _on_pyrungListForces(self, _args: dict[str, Any]) -> HandlerResult:
        return force_patch.on_pyrung_list_forces(self, _args)

    def _on_pyrungListLinks(self, _args: dict[str, Any]) -> HandlerResult:
        return link_requests.on_pyrung_list_links(self, _args)

    def _on_pyrungModbusInfo(self, _args: dict[str, Any]) -> HandlerResult:
        return simulation.on_pyrung_modbus_info(self, _args)

    def _on_pyrungGraph(self, _args: dict[str, Any]) -> HandlerResult:
        return graph_slice.on_pyrung_graph(self, _args)

    def _on_pyrungSlice(self, args: dict[str, Any]) -> HandlerResult:
        return graph_slice.on_pyrung_slice(self, args)

    def _on_pyrungQuery(self, args: dict[str, Any]) -> HandlerResult:
        return graph_slice.on_pyrung_query(self, args)

    def _on_pyrungCausal(self, args: dict[str, Any]) -> HandlerResult:
        return causal.on_pyrung_causal(self, args)

    def _continue_worker(self) -> None:
        execution_flow.continue_worker(self)

    def _advance_one_step_locked(self, *, start_next: bool = True) -> bool:
        return execution_flow.advance_one_step_locked(self, start_next=start_next)

    def _advance_with_step_logpoints_locked(self, *, start_next: bool = True) -> bool:
        return execution_flow.advance_with_step_logpoints_locked(self, start_next=start_next)

    def _step_until(self, should_stop: Callable[[ScanStep | None], bool]) -> None:
        execution_flow.step_until(self, should_stop)

    def _assert_can_step_locked(self) -> None:
        execution_flow.assert_can_step_locked(self)

    def _thread_running_locked(self) -> bool:
        return execution_flow.thread_running_locked(self)

    def _current_rung_hits_breakpoint_locked(self) -> bool:
        return execution_flow.current_rung_hits_breakpoint_locked(self)

    def _process_logpoints_for_current_rung_locked(self) -> None:
        execution_flow.process_logpoints_for_current_rung_locked(self)

    def _rebuild_breakpoint_index_locked(self) -> None:
        runner = self._require_runner_locked()
        self._breakpoints.rebuild_index(runner)

    def _canonical_path(self, path: str | None) -> str | None:
        return self._breakpoints.canonical_path(path)

    def _compile_condition(self, source: str) -> Callable[[SystemState], bool]:
        return breakpoint_requests.compile_condition_for_breakpoint(self, source)

    def _parse_hit_condition(self, raw_value: Any) -> int | None:
        return breakpoint_requests.parse_hit_condition(self, raw_value)

    def _monitor_variables(self) -> list[dict[str, Any]]:
        return monitor_data_breakpoints.monitor_variables(self)

    def _build_monitor_callback(
        self,
        *,
        tag_name: str,
        monitor_id_ref: dict[str, int],
    ) -> Callable[[Any, Any], None]:
        return monitor_data_breakpoints.build_monitor_callback(
            self,
            tag_name=tag_name,
            monitor_id_ref=monitor_id_ref,
        )

    def _build_data_breakpoint_callback(self, *, data_id: str) -> Callable[[Any, Any], None]:
        return monitor_data_breakpoints.build_data_breakpoint_callback(self, data_id=data_id)

    def _data_id_for_tag(self, tag_name: str) -> str:
        return monitor_data_breakpoints.data_id_for_tag(self, tag_name)

    def _tag_from_data_id(self, data_id: str) -> str | None:
        return monitor_data_breakpoints.tag_from_data_id(self, data_id)

    def _handle_logpoint_hit_locked(
        self,
        breakpoint: SourceBreakpoint,
        state: SystemState,
        *,
        active_scan_id: int | None,
    ) -> None:
        if breakpoint.snapshot_label:
            if active_scan_id is None:
                self._record_snapshot_locked(label=breakpoint.snapshot_label, state=state)
            else:
                pending = self._pending_snapshot_labels_by_scan.setdefault(active_scan_id, set())
                pending.add(breakpoint.snapshot_label)
            return

        message = breakpoint.log_message or ""
        output_text = f"{message}\n"
        buffer = self._session.scan_frame_buffer
        if buffer is not None:
            buffer.outputs.append(output_text)
        else:
            self._enqueue_internal_event(
                "output",
                {"category": "console", "output": output_text},
            )

    def _record_snapshot_locked(self, *, label: str, state: SystemState) -> None:
        runner = self._runner
        if runner is None:
            return
        metadata = runner._snapshot_metadata_for_state(state)
        runner.history._label_scan(label, state.scan_id, metadata=metadata)
        snapshot_payload = {
            "label": label,
            "scanId": state.scan_id,
            "timestamp": state.timestamp,
            "rtcIso": metadata["rtc_iso"],
            "rtcOffsetSeconds": metadata["rtc_offset_seconds"],
        }
        output_text = f"Snapshot taken: {label} (scan {state.scan_id})\n"
        buffer = self._session.scan_frame_buffer
        if buffer is not None:
            buffer.snapshots.append(snapshot_payload)
            buffer.outputs.append(output_text)
        else:
            self._enqueue_internal_event("pyrungSnapshot", snapshot_payload)
            self._enqueue_internal_event(
                "output",
                {"category": "console", "output": output_text},
            )

    def _flush_pending_snapshots_locked(self) -> None:
        runner = self._runner
        if runner is None:
            return
        committed_scan_id = runner.current_state.scan_id
        labels = self._pending_snapshot_labels_by_scan.pop(committed_scan_id, None)
        if not labels:
            return
        state = runner.current_state
        for label in sorted(labels):
            self._record_snapshot_locked(label=label, state=state)

    def _clear_debug_registrations_locked(self) -> None:
        monitor_data_breakpoints.clear_debug_registrations_locked(self)

    def _require_runner_locked(self) -> PLC:
        if self._runner is None:
            raise DAPAdapterError("No program is loaded. Launch a program first.")
        return self._runner

    def _shutdown(self) -> HandlerResult:
        return lifecycle_launch.shutdown(self)

    def _top_level_rungs(self, runner: PLC) -> list[Rung]:
        """Return top-level rungs through the runner's public debug API."""
        return list(runner.debug.iter_top_level_rungs())

    def _current_trace_body_locked(self) -> dict[str, Any] | None:
        runner = self._runner
        if runner is None:
            return None

        body = self._formatter.current_trace_body(
            event_result=runner.debug.last_event(),
            current_scan_id=runner.current_state.scan_id,
            trace_version=self.TRACE_VERSION,
            canonical_path=self._canonical_path,
            format_value=self._format_value,
        )
        if body is not None:
            body["forces"] = force_patch.json_safe_forces(self._shown_forces_locked())
            body["tagValues"] = self._tag_values_body(self._step_tags_locked(runner))
            body["tagTypes"] = self._tag_types_locked(runner)
            body["tagHints"] = self._tag_hints_locked(runner)
            body["tagGroups"] = self._tag_groups_locked(runner)
        return body

    def _stop_trace_body_locked(self, *, allow_empty: bool = False) -> dict[str, Any] | None:
        """Return the trace that a stop shows.

        Inside a paused scan it is the paused step's trace.  Between scans it is the whole
        last committed scan.
        """
        if self._current_ctx is not None:
            body = self._current_trace_body_locked()
            if body is not None:
                return body
        return self._live_trace_body_locked(allow_empty=allow_empty)

    def _shown_forces_locked(self) -> dict[str, Any]:
        """Return the forces that the Forces scope and a step's trace show.

        Inside a paused scan they are the forces that the scan holds.  A ``PLC.force()`` call
        made while the scan is paused takes effect from the next scan.  Between scans they
        are the forces that the next scan will hold.
        """
        ctx = self._current_ctx
        runner = self._require_runner_locked()
        if ctx is not None:
            return dict(ctx._forces_applied or {})
        return dict(runner.forces)

    def _step_tags_locked(self, runner: PLC) -> Mapping[str, Any]:
        """Return the tags that a step's trace shows.

        Inside a paused scan they are the scan's draft, which the paused rung reads.  The
        draft holds every write that the scan has made so far.  These include its forces,
        its patches and the writes of the rungs above.  Outside a scan they are the last
        committed scan.
        """
        ctx = self._current_ctx
        if ctx is None:
            # committed state: outside a paused scan, a trace shows the scan that it traced
            return runner.current_state.tags
        return ctx.original_state.with_tags(runner._live_overlay(ctx)).tags

    def _committed_tags_shown_locked(self, runner: PLC) -> Mapping[str, Any]:
        """Return the tags that a trace between scans shows.

        These are the last committed scan's tags, with every force laid over them.  Each
        force shows its forced value at once, as a CLICK in STOP shows a written override.
        The scans that held a force committed that value already, so only a force made
        since the last commit changes what shows.  Queued patches stay
        out, because a client shows them from ``pendingPatches``.  Inside a paused scan, a
        force made after the scan started takes effect from the next scan, so it stays out.
        """
        # committed state: the trace shows the last committed scan, with the forces laid over it
        tags = runner.current_state.tags
        forces = runner.forces
        if self._current_ctx is not None or not forces:
            return tags
        return runner.current_state.with_tags(dict(forces)).tags

    def _live_trace_body_locked(self, *, allow_empty: bool = False) -> dict[str, Any] | None:
        """Build a single merged trace body from the last committed scan.

        Return ``None`` when no rung has a trace yet.  With *allow_empty*, return a body
        with no regions instead, so values and forces still flow.
        """
        runner = self._runner
        if runner is None:
            return None
        scan_id = runner.current_state.scan_id
        all_regions: list[dict[str, Any]] = []
        for rung_id, _rung in enumerate(runner.debug.iter_top_level_rungs()):
            try:
                trace = runner.debug.rung_trace(rung_id)
            except KeyError:
                continue
            if not trace.events:
                continue
            body = self._formatter.current_trace_body(
                event_result=(scan_id, rung_id, _settled_rung_event(trace.events)),
                current_scan_id=scan_id,
                trace_version=self.TRACE_VERSION,
                canonical_path=self._canonical_path,
                format_value=self._format_value,
            )
            if body is not None:
                all_regions.extend(body.get("regions", []))
        if not all_regions and not allow_empty:
            return None
        return {
            "traceVersion": self.TRACE_VERSION,
            "traceSource": "inspect",
            "scanId": scan_id,
            "rungId": None,
            "step": None,
            "regions": all_regions,
            "forces": force_patch.json_safe_forces(runner.forces),
            "tagValues": self._tag_values_body(self._committed_tags_shown_locked(runner)),
            "tagTypes": self._tag_types_locked(runner),
            "tagHints": self._tag_hints_locked(runner),
            "tagGroups": self._tag_groups_locked(runner),
        }

    def _stopped_body(self, reason: str) -> dict[str, Any]:
        return {"reason": reason, "threadId": self.THREAD_ID, "allThreadsStopped": True}

    def _as_dap_variables(self, values: dict[str, Any]) -> list[dict[str, Any]]:
        variables: list[dict[str, Any]] = []
        for name in sorted(values):
            value = values[name]
            variables.append(
                {
                    "name": name,
                    "value": self._format_value(value),
                    "type": type(value).__name__,
                    "variablesReference": 0,
                }
            )
        return variables

    def _tag_values_body(self, tags: Any) -> dict[str, str]:
        """Return the formatted values of the program's tags, without pyrung's internal ones."""
        return {name: self._format_value(value) for name, value in visible_tags(tags).items()}

    def _format_value(self, value: Any) -> str:
        if isinstance(value, str):
            # CLICK's Data View shows a TXT byte outside printable ASCII as $ and two hex
            # digits: $00 for a blank, $C8 for C8h. The table gives the byte, so the euro sign
            # shows as $80.
            if len(value) == 1 and holds_char(value):
                byte = char_to_byte(value)
                if not 0x20 <= byte <= 0x7E:
                    return f"${byte:02X}"
            return value
        return repr(value)

    @staticmethod
    def _tag_types_locked(runner: Any) -> dict[str, str]:
        return {name: tag.type.value for name, tag in runner._known_tags_by_name.items()}

    _TYPE_RANGE_DEFAULTS: ClassVar[dict[str, tuple[int | float, int | float]]] = {
        "int": (-32768, 32767),
        "dint": (-2147483648, 2147483647),
        "real": (-REAL_MAX, REAL_MAX),
        "word": (0, 65535),
    }

    @staticmethod
    def _tag_hints_locked(runner: Any) -> dict[str, dict[str, Any]]:
        hints: dict[str, dict[str, Any]] = {}
        for name, tag in runner._known_tags_by_name.items():
            entry: dict[str, Any] = {}
            choices = getattr(tag, "choices", None)
            if choices is not None:
                entry["choices"] = {str(key): label for key, label in choices.items()}
            if getattr(tag, "readonly", False):
                entry["readonly"] = True
            if getattr(tag, "external", False):
                entry["external"] = True
            if getattr(tag, "final", False):
                entry["final"] = True
            if getattr(tag, "public", False):
                entry["public"] = True
            tag_min = getattr(tag, "min", None)
            tag_max = getattr(tag, "max", None)
            type_val = tag.type.value
            if tag_min is not None or tag_max is not None:
                if tag_min is not None:
                    entry["min"] = tag_min
                if tag_max is not None:
                    entry["max"] = tag_max
                entry["rangeDefault"] = False
            elif choices is None and type_val in DAPAdapter._TYPE_RANGE_DEFAULTS:
                default_min, default_max = DAPAdapter._TYPE_RANGE_DEFAULTS[type_val]
                entry["min"] = default_min
                entry["max"] = default_max
                entry["rangeDefault"] = True
            if entry:
                hints[name] = entry
        # A force on any system tag raises, so a client can leave out its force control.
        for name in SYSTEM_TAGS_BY_NAME:
            hints.setdefault(name, {})["system"] = True
        return hints

    @staticmethod
    def _tag_groups_locked(runner: Any) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = {}
        for name, tag in runner._known_tags_by_name.items():
            group = getattr(tag, "_pyrung_structure_name", None)
            if group is not None:
                groups.setdefault(group, []).append(name)
        return groups

    def _parse_literal(self, raw_value: str) -> bool | int | float | str:
        text = raw_value.strip()
        lowered = text.lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
        if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
            return text[1:-1]
        try:
            return int(text)
        except ValueError:
            pass
        try:
            return float(text)
        except ValueError:
            return text

    def _unique_instances(self, candidates: Any, cls: type[Any]) -> list[Any]:
        seen: set[int] = set()
        result: list[Any] = []
        for value in candidates:
            if isinstance(value, cls):
                obj_id = id(value)
                if obj_id in seen:
                    continue
                seen.add(obj_id)
                result.append(value)
        return result

    def _drain_internal_events(self) -> int:
        """Drain queued internal events (used by tests without run loop)."""
        processed = 0
        pending: list[dict[str, Any]] = []
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item.get("kind") == "internal_event":
                self._send_event(item["event"], item.get("body"))
                processed += 1
                continue
            if item.get("kind") == "state_frame":
                self._send_state_frame()
                processed += 1
                continue
            pending.append(item)
        for item in pending:
            self._queue.put(item)
        return processed
