"""Handle the DAP requests that control the simulator.

These cover RUN/STOP mode, pacing speed, state frames and Modbus.  This module
handles the pyrungSetMode, pyrungSetSpeed and pyrungModbusInfo custom requests.
It also resolves Click addresses for force and patch targets.  It builds the
``pyrungScanFrame`` bodies that go out after state changes outside continue.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pyrung.dap import execution_flow, waiting
from pyrung.dap.handlers.force_patch import (
    json_safe_forces,
    refusal_code,
    refuse_unreached,
    resolve_patch_targets_locked,
)
from pyrung.dap.waiting import WaitingForce, held_value, is_reached, locate, view_locked, waits

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]

_MODES = ("run", "stop")

#: How long a mode change waits for a running continue worker to pause.
_PAUSE_JOIN_TIMEOUT = 2.0


@dataclass(frozen=True)
class _SetModeRequestArgs:
    mode: Any = None
    patches: Any = None
    forces: Any = None


@dataclass(frozen=True)
class _SetSpeedRequestArgs:
    speed: Any = None


#: Requests answered without the state lock.  They must not wait behind a
#: long command that holds it, so no state frame check runs around them.
LOCK_FREE_COMMANDS = frozenset(
    {
        "initialize",
        "configurationDone",
        "threads",
        "pause",
        "disconnect",
        "terminate",
        "pyrungModbusInfo",
    }
)


# ---------------------------------------------------------------------------
# Mode
# ---------------------------------------------------------------------------


def enter_stop_locked(adapter: Any, *, line: str = "mode stop") -> None:
    """Abandon any partial scan and put the runner in STOP mode.

    A recording gets *line*, the console command that asked for STOP.
    """
    adapter._pending_stop = None
    runner = adapter._require_runner_locked()
    execution_flow.invalidate_mid_scan(adapter)
    adapter._current_scan_id = None
    runner.stop()
    from pyrung.dap.capture import capture_stop_entered

    capture_stop_entered(adapter, line)


def request_stop_locked(adapter: Any, *, line: str = "mode stop") -> None:
    """Enter STOP now, or ask a running continue worker to do it as it pauses.

    A STOP entered under a running worker would be undone by the worker's next
    scan, because every scan starts with a STOP -> RUN transition.  So the
    worker enters STOP itself once it has stopped scanning.  A worker that is
    already stopping runs no more scans, so STOP is entered at once and the
    request's own frame carries the new mode.

    A recording gets *line* at the scan where the PLC enters STOP.  A deferred STOP
    keeps *line* until the worker enters STOP.  A plain ``mode stop`` that arrives
    while a STOP with forces waits keeps the waiting line, so the recording still
    holds those forces.
    """
    if adapter._executor_running_locked():
        if adapter._pending_stop is None or line != "mode stop":
            adapter._pending_stop = line
        execution_flow.request_pause(adapter, finish_scan=False)
        return
    enter_stop_locked(adapter, line=line)


def set_mode_locked(
    adapter: Any,
    mode: str,
    *,
    forces: Mapping[str, bool | int | float | str] | None = None,
    patches: Mapping[str, bool | int | float | str] | None = None,
    stop_line: str = "mode stop",
) -> None:
    """Change PLC mode, then apply *forces* and *patches* (targets already resolved).

    Setting ``run`` while in STOP performs the STOP -> RUN transition without
    executing a scan.  The transition resets non-retentive values and clears
    forces and patches.  The overrides given here are applied after the
    transition and before any scan, so the first scan sees them.  Every value is checked
    before the mode changes, so a refusal leaves the mode, the forces and the patches as
    they were.  Entering STOP adds *stop_line* to a recording.
    """
    runner = adapter._require_runner_locked()
    check_overrides_locked(adapter, forces=forces, patches=patches)
    if mode == "stop":
        request_stop_locked(adapter, line=stop_line)
    else:
        # A RUN request cancels a STOP still waiting on the worker.
        adapter._pending_stop = None
        if runner.mode == "stop":
            if adapter._thread_running_locked():
                raise adapter.DAPAdapterError(
                    "Cannot enter RUN while the debugger is running scans. Pause first."
                )
            execution_flow.invalidate_mid_scan(adapter)
            adapter._current_scan_id = None
            runner.start()
    for name, value in (forces or {}).items():
        _apply(adapter, "force", lambda n=name, v=value: runner.force(n, v), [name])
    if patches:
        _apply(adapter, "patch", lambda: runner.patch(dict(patches)), list(patches))
    if forces or patches:
        execution_flow.invalidate_mid_scan(adapter)


def check_overrides_locked(
    adapter: Any,
    *,
    forces: Mapping[str, bool | int | float | str] | None = None,
    patches: Mapping[str, bool | int | float | str] | None = None,
) -> None:
    """Raise the error that applying *forces* and *patches* would raise, and change nothing.

    The targets must be resolved already.  The values go to a blank copy of the runner's
    forces and patches, which runs the same checks.
    """
    runner = adapter._require_runner_locked()
    trial = runner._input_overrides.blank()
    for name, value in (forces or {}).items():
        _apply(adapter, "force", lambda n=name, v=value: trial.add_force(n, v), [name])
    if patches:
        _apply(adapter, "patch", lambda: trial.patch(dict(patches)), list(patches))


def _apply(adapter: Any, verb: str, action: Any, names: list[str]) -> None:
    try:
        action()
    except KeyError as exc:
        missing = exc.args[0] if exc.args and exc.args[0] in names else names[0]
        raise waiting.unknown(str(missing)) from exc
    except (ValueError, TypeError) as exc:
        code = refusal_code(adapter._require_runner_locked(), verb, names)
        raise adapter.DAPAdapterError(
            f"cannot {verb} {', '.join(names)}: {exc}", code=code, targets=names
        ) from exc


#: Console verbs that run scans or swap the runner.  They pause a running worker first.
PAUSE_FIRST_VERBS = frozenset({"step", "run", "reload"})


def pause_before_console_command(adapter: Any, expression: str) -> None:
    """Pause a running continue worker before a command that runs scans or sets the mode.

    Call this without the state lock.  Anyone can drive, and the last command wins.  A
    ``step``, ``run`` or ``reload`` sent while continue runs pauses it and then executes.
    ``mode run`` and ``mode stop``, with or without forces and patches, pause it too, as
    the ``pyrungSetMode`` request does.  ``mode`` alone only reads the mode, so it leaves
    the worker running.

    A ``mode`` or ``reload`` line is checked before the pause, as its request checks its
    arguments.  A line that it refuses leaves the worker running.
    """
    parts = expression.strip().split()
    if not parts:
        return
    verb = parts[0].lower()
    pause = verb in PAUSE_FIRST_VERBS
    if verb == "mode":
        from pyrung.dap.console import parse_mode_line

        pause = parse_mode_line(adapter, expression)[0] is not None
    elif verb == "reload":
        from pyrung.dap.reload_console import parse_reload_line

        parse_reload_line(adapter, expression)
    if pause:
        pause_executor(adapter)


def pause_executor(adapter: Any) -> None:
    """Pause a running continue worker and wait for it to finish (no lock held)."""
    with adapter._state_lock:
        thread = adapter._continue_thread
        if thread is None or not thread.is_alive():
            return
        execution_flow.request_pause(adapter, finish_scan=False)
    thread.join(timeout=_PAUSE_JOIN_TIMEOUT)
    if thread.is_alive():
        raise adapter.DAPAdapterError("Timed out waiting for execution to pause")


Overrides = dict[str, bool | int | float | str]


def _target_values(adapter: Any, raw: Any, *, field: str) -> Overrides | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise adapter.DAPAdapterError(f"{field} must be an object")
    values: Overrides = {}
    for target, value in raw.items():
        if not isinstance(target, str) or not target.strip():
            raise adapter.DAPAdapterError(f"{field} keys must be non-empty strings")
        if not isinstance(value, (bool, int, float, str)):
            raise adapter.DAPAdapterError(f"{field}[{target!r}] must be a bool, number, or string")
        values[target.strip()] = value
    return values


def parse_mode_overrides(
    adapter: Any, forces: Any, patches: Any, *, prefix: str
) -> tuple[Overrides | None, Overrides | None]:
    """Check the shape of a mode change's *forces* and *patches*, and return them.

    The errors name each field as ``<prefix>.forces`` or ``<prefix>.patches``.
    """
    return (
        _target_values(adapter, forces, field=f"{prefix}.forces"),
        _target_values(adapter, patches, field=f"{prefix}.patches"),
    )


def change_mode_locked(
    adapter: Any,
    mode: str,
    forces: Overrides | None,
    patches: Overrides | None,
    *,
    typed: str | None = None,
) -> dict[str, Any]:
    """Set *mode*, apply *forces* and *patches*, and return the response body.

    The ``pyrungSetMode`` request and the console's ``mode`` both call this, so they refuse
    and change the same things.  The targets are tag names or CLICK addresses.  The forces
    follow the ``force`` rule.  A force target that names nothing refuses the whole change,
    and a force that no rung reaches waits.  The patches follow the ``patch`` rule.  A
    patch target that no rung reaches is skipped and listed in ``unreached``.  If no rung
    reaches any patch target, the whole change is refused.

    A recording gets one line for the change.  The console passes the line it ran as
    *typed*.  For a request, the line is the console command that makes the same change.
    A ``mode stop`` line is recorded at the scan where the PLC enters STOP, because a
    running worker enters STOP later.  ``dispatch`` records a typed ``mode run`` line, and
    this records a request's.
    """
    from pyrung.dap.capture import capture_command

    runner = adapter._require_runner_locked()
    clears_forces = mode == "run" and runner.mode == "stop" and not runner._keep_forces_on_run
    resolved_forces, held_back = _split_forces_locked(adapter, forces, clears_forces)
    targets = resolve_patch_targets_locked(adapter, patches or {})
    if patches and not targets.names:
        raise refuse_unreached(adapter, targets)
    names = targets.names
    resolved_patches = {names[t]: value for t, value in (patches or {}).items() if t in names}
    recorded_forces = {**(resolved_forces or {}), **{w.key: w.value for w in held_back}}
    command = (
        typed.strip()
        if typed is not None
        else mode_command(mode, recorded_forces, resolved_patches)
    )
    set_mode_locked(
        adapter, mode, forces=resolved_forces, patches=resolved_patches, stop_line=command
    )
    # Added after the transition, so that a STOP -> RUN without keepForcesOnRun keeps them.
    for entry in held_back:
        adapter._waiting = adapter._waiting.with_force(entry)
    if typed is None and mode == "run":
        capture_command(adapter, command)
    return mode_body_locked(
        adapter, unreached=list(targets.unreached), unknown=list(targets.unknown)
    )


def _split_forces_locked(
    adapter: Any, values: Overrides | None, clears_forces: bool = False
) -> tuple[Overrides | None, list[WaitingForce]]:
    """Split a mode change's forces into the ones that act and the ones that wait.

    Return the tag name and value of each force that goes to the runner, and an entry for
    each force that waits.  A target that names nothing raises, and so does a value that
    a waiting force's address cannot hold.

    Set *clears_forces* when the change goes from STOP to RUN and drops the PLC's forces.
    A force that the PLC holds now is gone by then, so it cannot keep a tag that no rung
    reaches out of the waiting table.
    """
    if values is None:
        return None, []
    view = view_locked(adapter)
    acting: Overrides = {}
    held_back: list[WaitingForce] = []
    for target, value in values.items():
        located = locate(view, target)
        name = located.name
        if clears_forces:
            goes_to_runner = name is not None and is_reached(view.runner, name)
        else:
            goes_to_runner = name is not None and not waits(view.runner, name)
        if goes_to_runner:
            acting[name] = value
            continue
        try:
            held = held_value(view, located, value)
        except ValueError as exc:
            raise adapter.DAPAdapterError(
                f"cannot force {target}: {exc}", code="bad value", targets=[target]
            ) from exc
        held_back.append(WaitingForce(located.key, located.name, located.address, held))
    return acting, held_back


def mode_command(mode: str, forces: Overrides | None, patches: Overrides | None) -> str:
    """Return the console line for a mode change with *forces* and *patches*."""
    overrides = {key: value for key, value in (("forces", forces), ("patches", patches)) if value}
    if not overrides:
        return f"mode {mode}"
    return f"mode {mode} {json.dumps(overrides, ensure_ascii=False)}"


def on_pyrung_set_mode(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    parsed = adapter._parse_request_args(_SetModeRequestArgs, args)
    mode = parsed.mode
    if mode not in _MODES:
        raise adapter.DAPAdapterError('pyrungSetMode.mode must be "run" or "stop"')
    forces, patches = parse_mode_overrides(
        adapter, parsed.forces, parsed.patches, prefix="pyrungSetMode"
    )

    with adapter._state_lock:
        adapter._require_runner_locked()
    pause_executor(adapter)

    with adapter._state_lock:
        body = change_mode_locked(adapter, mode, forces, patches)
    return body, []


def mode_body_locked(
    adapter: Any, *, unreached: list[str] | None = None, unknown: list[str] | None = None
) -> dict[str, Any]:
    """Return the response body of a mode change, the same for the request and the console."""
    runner = adapter._require_runner_locked()
    return {
        "mode": runner.mode,
        "forces": json_safe_forces(runner.forces),
        "waitingForces": adapter._waiting.forces_body(),
        "pendingPatches": json_safe_forces(runner.pending_patches),
        "unreached": unreached or [],
        "unknown": unknown or [],
    }


# ---------------------------------------------------------------------------
# Speed
# ---------------------------------------------------------------------------


def parse_speed(adapter: Any, raw: Any, *, prefix: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise adapter.DAPAdapterError(f"{prefix} must be a number")
    speed = float(raw)
    if not math.isfinite(speed) or speed < 0:
        raise adapter.DAPAdapterError(f"{prefix} must be >= 0 (0 = unpaced)")
    return speed


def on_pyrung_set_speed(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    parsed = adapter._parse_request_args(_SetSpeedRequestArgs, args)
    from pyrung.dap.capture import capture_command

    speed = parse_speed(adapter, parsed.speed, prefix="pyrungSetSpeed.speed")
    with adapter._state_lock:
        adapter._speed = speed
        capture_command(adapter, f"speed {speed!r}")
    return {"speed": speed}, []


# ---------------------------------------------------------------------------
# Modbus
# ---------------------------------------------------------------------------


def on_pyrung_modbus_info(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    from pyrung.dap.modbus import modbus_info

    return modbus_info(adapter._modbus), []


# ---------------------------------------------------------------------------
# Address targets
# ---------------------------------------------------------------------------


def resolve_target_locked(adapter: Any, target: str) -> str:
    """Return the tag name for *target*, a tag name or a Click address.

    :func:`pyrung.dap.waiting.locate` decides where *target* lands.  This refuses an
    address that names no tag, with the code ``unknown``.  It does not ask whether a rung
    reaches the tag.
    """
    located = locate(view_locked(adapter), target)
    if located.name is None:
        raise waiting.unknown(
            target, f"Unknown tag '{target}' (address {located.key} is not mapped to a tag)"
        )
    return located.name


# ---------------------------------------------------------------------------
# State frames
# ---------------------------------------------------------------------------


class _Same:
    """Hold an object, and equal only a holder of that same object.

    A fingerprint cannot hold an ``id()``.  Python can give a new object the id of a freed
    one, and then the fingerprint misses the change.  The holder keeps its object alive, so
    no new object can take its place.
    """

    __slots__ = ("obj",)

    def __init__(self, obj: object) -> None:
        self.obj = obj

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Same) and other.obj is self.obj

    def __hash__(self) -> int:
        return id(self.obj)


def state_fingerprint_locked(adapter: Any) -> tuple[Any, ...] | None:
    """Return a cheap value that changes whenever a state frame is due.

    While continue runs, the worker's own frames report committed scans, so the
    fingerprint leaves out the committed state.
    """
    runner = adapter._runner
    if runner is None:
        return None
    executing = adapter._executor_running_locked()
    return (
        _Same(runner),
        None if executing else _Same(runner.current_state),
        None if executing else _Same(adapter._current_step),
        tuple(runner.forces.items()),
        _Same(adapter._waiting),
        tuple(runner.pending_patches.items()),
        runner.mode,
        adapter._speed,
        executing,
        adapter._links_revision,
    )


def frame_body_locked(
    adapter: Any,
    *,
    running: bool,
    trace_body: dict[str, Any] | None = None,
    changes: list[dict[str, Any]] | None = None,
    changes_scan_id: int | None = None,
    monitors: list[dict[str, Any]] | None = None,
    snapshots: list[dict[str, Any]] | None = None,
    outputs: list[str] | None = None,
    source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a ``pyrungScanFrame`` body for the current runner.

    *changes* end at the committed scan *changes_scan_id*.  The client files them under the
    frame's ``scanId``, the scan of the trace.  A frame refuses changes of another scan.  The
    History panel would otherwise list them at a scan that never committed them.

    *source* says who caused the frame: ``{"origin": "dap" | "live" |
    "worker" | "modbus" | "autoreload", "command": str}``.
    """
    runner = adapter._require_runner_locked()
    if trace_body is None:
        trace_body = adapter._live_trace_body_locked(allow_empty=True)
    assert trace_body is not None
    scan_id = trace_body.get("scanId")
    if changes and changes_scan_id != scan_id:
        raise ValueError(
            f"a frame of scan {scan_id} cannot carry the changes of scan {changes_scan_id}"
        )
    return {
        "scanId": scan_id,
        "trace": trace_body,
        "monitors": monitors or [],
        "changes": changes or [],
        "snapshots": snapshots or [],
        "outputs": outputs or [],
        "mode": runner.mode,
        "running": running,
        "speed": adapter._speed,
        "actualSpeed": adapter._actual_speed if running else None,
        "pendingPatches": json_safe_forces(runner.pending_patches),
        # The session holds the waiting forces, not a scan.  So they stay out of ``trace``.
        "waiting": adapter._waiting.body(),
        "linksRevision": adapter._links_revision,
        "linksPending": adapter._harness.pending_ms() if adapter._harness is not None else {},
        "source": source,
    }


def state_frame_body_locked(adapter: Any, source: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a frame body for a state change outside the continue worker's own cadence.

    Return None if there is no runner or configuration is not done.
    """
    if adapter._runner is None or not adapter._configuration_done:
        return None
    # A frame that says the PLC is not running carries the trace that a stop shows.  Editor
    # decorations then keep showing the paused rung rather than a merged scan.  A worker that
    # has a pause to act on counts as stopped, so its last frames agree with its stop.
    running = adapter._executor_running_locked()
    trace_body = None if running else adapter._stop_trace_body_locked(allow_empty=True)
    return frame_body_locked(
        adapter,
        running=running,
        trace_body=trace_body,
        source=source,
    )


def request_source(command: str, args: Any) -> dict[str, Any]:
    """Return the ``source`` of a frame caused by a DAP request."""
    if command == "evaluate" and isinstance(args, dict):
        expression = args.get("expression")
        if isinstance(expression, str) and expression.strip():
            return {"origin": "dap", "command": expression.strip()}
    return {"origin": "dap", "command": command}
