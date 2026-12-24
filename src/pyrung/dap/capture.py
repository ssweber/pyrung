"""Session capture buffer for the DAP console.

Passive recording layer: every console command evaluated while a
recording is active gets appended to the buffer with its scan_id
and timestamp.  ``record ACTION`` / ``record stop`` bracket a
named capture.  On stop the buffer yields a plain-text transcript
that ``replay`` runs, and ``record save`` writes it to a file.

A Modbus write is recorded as the console command that makes the same change.  The
transcript writes the scans that passed between two commands as ``run N``.  A replay
then runs the same scans as the session, whatever advanced them.  A ``run`` ends at the
scan in which a rung puts the PLC in STOP, so the transcript starts another one there.

The transcript starts with the commands that set the session's mode, memory, forces and
links as they were at ``record`` (``pyrung.dap.start_state``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pyrung.core.state import SystemState, value_changed
from pyrung.core.time_mode import TimeMode
from pyrung.dap.console import ConsoleResult, refuse_words, register, strip_comment
from pyrung.dap.execution_flow import in_stop, scans_ended_body
from pyrung.dap.expressions import Compare, ExpressionParseError
from pyrung.dap.expressions import parse as parse_condition
from pyrung.dap.grammar import Slot
from pyrung.dap.handlers.stack_variables_evaluate import condition_predicate, parse_known_condition
from pyrung.dap.recording import (
    RECORDING_SUFFIX,
    FinishedRecording,
    RecordingFormatError,
    RecordingHeader,
    parse_header,
    program_sha256,
    pyrung_version,
)
from pyrung.dap.start_state import START_PREFIX, StartState, apply_start_values_locked
from pyrung.dap.waiting import WaitingTable

#: A CLICK keeps a Real to about 7 significant digits.  So ``assert`` treats two Reals
#: as equal when they are within one part in a million (or 1e-6 near zero).
REAL_TOLERANCE = 1e-6


@dataclass(frozen=True)
class CaptureEntry:
    """A single recorded console command."""

    command: str
    scan_id: int | None
    timestamp: float
    provenance: str = "console"
    #: How many scans the session had committed when the command ended.  The count goes on
    #: through a STOP -> RUN, which restarts ``scan_id`` at 0.
    scans: int | None = None
    #: How many scans the session had committed when a replay must run the command.
    #: ``None`` means ``scans``.  A typed ``step`` or ``run`` sets it to the count when the
    #: command started.  A Modbus write that waits for the next scan sets it one past ``scans``.
    scans_at: int | None = None
    #: How many of the buffer's ``restarts`` came before the command.
    restarts: int = 0


@dataclass(frozen=True)
class ProvenanceLine:
    """A transcript line, split into its provenance and its console command."""

    source: str | None
    command: str


def parse_provenance_line(line: str) -> ProvenanceLine:
    """Parse a ``source: command`` transcript line.

    A source can contain colons, as in
    ``harness:analog:thermal: patch TankTemp 2.0``.  Splitting on the
    final ``": "`` keeps the full provenance source.
    """

    stripped = line.strip()
    source, sep, command = stripped.rpartition(": ")
    if sep and source and not any(ch.isspace() for ch in source):
        return ProvenanceLine(source=source, command=command.strip())
    return ProvenanceLine(source=None, command=stripped)


@dataclass
class CaptureBuffer:
    """Accumulates console commands between ``record`` / ``record stop``."""

    action: str | None = None
    entries: list[CaptureEntry] = field(default_factory=list)
    start_scan_id: int | None = None
    start_timestamp: float = 0.0
    #: How many scans the session had committed when the recording started.
    start_scans: int | None = None
    #: The time in seconds of each scan committed since the start, or ``None`` for a scan
    #: with a fixed scan time.
    scan_times: list[float | None] = field(default_factory=list)
    #: The scan counts at which the PLC entered STOP at the end of a scan.
    stops: list[int] = field(default_factory=list)
    #: The scan counts at which the PLC left STOP because a scan was about to run.
    restarts: list[int] = field(default_factory=list)
    header: RecordingHeader = field(default_factory=RecordingHeader)
    program_path: Path | None = None
    #: The console commands that set the session again as it was when the recording started.
    start_state: StartState | None = None
    #: The last stopped recording, which ``record save`` writes.
    finished: FinishedRecording | None = None

    @property
    def recording(self) -> bool:
        return self.action is not None

    def start(
        self,
        action: str,
        scan_id: int | None,
        timestamp: float,
        *,
        header: RecordingHeader | None = None,
        program_path: Path | None = None,
        scans: int | None = None,
        start_state: StartState | None = None,
    ) -> None:
        self.action = action
        self.entries = []
        self.start_scan_id = scan_id
        self.start_timestamp = timestamp
        self.start_scans = scans
        self.scan_times = []
        self.stops = []
        self.restarts = []
        self.header = header if header is not None else RecordingHeader()
        self.program_path = program_path
        self.start_state = start_state

    def scan_committed(self, scan_time: float | None) -> None:
        """Record the time in seconds of a scan that committed, or ``None`` if it is unknown."""
        if self.recording:
            self.scan_times.append(scan_time)

    def plc_stopped(self, scans: int) -> None:
        """Record that the PLC entered STOP at the end of scan number *scans* of the session."""
        if self.recording:
            self.stops.append(scans)

    def plc_restarted(self, scans: int) -> None:
        """Record that a PLC in STOP restarted to run the scan after scan number *scans*."""
        if self.recording:
            self.restarts.append(scans)

    def append(
        self,
        command: str,
        scan_id: int | None,
        timestamp: float,
        provenance: str = "console",
        *,
        scans: int | None = None,
        scans_at: int | None = None,
        restarts: int | None = None,
    ) -> None:
        """Record *command*.  *restarts* defaults to the restarts recorded so far."""
        if self.recording:
            self.entries.append(
                CaptureEntry(
                    command,
                    scan_id,
                    timestamp,
                    provenance=provenance,
                    scans=scans,
                    scans_at=scans_at,
                    restarts=len(self.restarts) if restarts is None else restarts,
                )
            )

    def scan_restarted(self, scans: int) -> None:
        """Move each Modbus write that waits for a later scan into the restarted scan.

        A Modbus write that lands while continue runs waits a scan, because the scan in
        progress has already read the patches.  When something restarts that scan, the
        restarted scan reads the write.  *scans* is how many scans the session has committed.
        """
        for index in range(len(self.entries) - 1, -1, -1):
            entry = self.entries[index]
            if entry.scans is not None and entry.scans < scans:
                break
            if entry.scans_at is not None and entry.scans_at > scans:
                self.entries[index] = replace(entry, scans_at=scans)

    def stop(self, end_scans: int | None = None) -> tuple[str, list[CaptureEntry]]:
        """Stop recording and return ``(transcript, raw_entries)``.

        The transcript names the program by its file name, as a recording saved beside it does.
        It starts with the commands that set the mode, the memory, the forces and the links
        as they were when the recording started.  It writes a ``run N`` for the scans that
        passed between two commands, and for the scans between the last command and
        *end_scans*, so a replay runs the same scans.  *end_scans* is how many scans the
        session has committed.  Before the lines that run scans, it writes ``scan_times``
        lines with the time each scan took, unless every one of those scans took the
        header's fixed scan time.

        The next scan of a PLC in STOP restarts it.  The restart drops the forces and keeps
        the patches.  A command can come after the restart and before that scan commits.  The
        transcript then writes ``mode run`` before the command, so that the replay's restart
        does not drop a force that the command set.  It also ends in ``mode run`` when the
        recording stops there with no command, so that the replay leaves the PLC in RUN too.
        """
        start = self.start_state
        lines: list[str] = list(start.lines) if start is not None else []
        cursor = self.start_scans
        restarts = 0  # How many restarts the replay has made by the end of ``lines``.
        for entry in self.entries:
            at = entry.scans_at if entry.scans_at is not None else entry.scans
            if at is not None and end_scans is not None:
                # A write that waits for a scan the recording never reached is still pending.
                at = min(at, end_scans)
            if at is not None and cursor is not None and at > cursor:
                lines += self._run_lines(cursor, at)
                cursor = at
            if entry.restarts > restarts:
                restarts = entry.restarts
                if self.restarts[restarts - 1] == cursor:
                    lines.append("mode run")
            if at is not None and entry.scans is not None and entry.scans > at:
                # A typed step or run that ran these scans.
                lines += self._scan_time_lines(at, entry.scans)
            if entry.provenance == "console":
                lines.append(entry.command)
            else:
                lines.append(f"{entry.provenance}: {entry.command}")
            cursor = _latest(cursor, at, entry.scans)
        if end_scans is not None and cursor is not None and end_scans > cursor:
            lines += self._run_lines(cursor, end_scans)
            cursor = end_scans
        if len(self.restarts) > restarts and self.restarts[-1] == cursor:
            lines.append("mode run")
        self.finished = FinishedRecording(
            header=replace(self.header, action=self.action),
            program_path=self.program_path,
            commands=lines,
            notice=start.notice if start is not None else None,
        )
        raw = list(self.entries)
        self.action = None
        self.entries = []
        self.start_state = None
        folder = self.program_path.parent if self.program_path is not None else None
        return self.finished.text(folder), raw

    def _run_lines(self, first: int, last: int) -> list[str]:
        """Return the lines that run the scans after count *first* up to count *last*.

        One ``run`` ends at each scan in which the PLC entered STOP, because a replayed
        ``run`` ends there too.  The next ``run`` restarts the PLC, as the session did.
        """
        lines: list[str] = []
        for end in [*(count for count in self.stops if first < count < last), last]:
            lines += self._scan_time_lines(first, end)
            lines.append(f"run {end - first}")
            first = end
        return lines

    def _scan_time_lines(self, first: int, last: int) -> list[str]:
        """Return ``scan_times`` lines for the scans after count *first* up to count *last*.

        Return no lines when every one of those scans took the header's fixed scan time,
        because the replay gives each scan that time.  A typed ``scan_times`` gives a scan
        another time at a fixed scan time too.
        """
        if self.start_scans is None:
            return []
        times = self.scan_times[first - self.start_scans : last - self.start_scans]
        if len(times) != last - first or any(seconds is None for seconds in times):
            return []
        fixed = None if self.header.realtime else self.header.scan_time
        if fixed is not None and all(seconds == fixed for seconds in times):
            return []
        words = [repr(float(seconds)) for seconds in times if seconds is not None]
        return [
            "scan_times " + " ".join(words[index : index + _SCAN_TIMES_PER_LINE])
            for index in range(0, len(words), _SCAN_TIMES_PER_LINE)
        ]

    def reset(self) -> None:
        self.action = None
        self.entries = []
        self.start_scan_id = None
        self.start_timestamp = 0.0
        self.start_scans = None
        self.scan_times = []
        self.stops = []
        self.restarts = []
        self.header = RecordingHeader()
        self.program_path = None
        self.start_state = None
        self.finished = None


# ---------------------------------------------------------------------------
# Console verb
# ---------------------------------------------------------------------------

#: ``scan_times`` is left out because the recording writes every scan's time itself.
_CAPTURE_EXCLUDED = frozenset({"record", "replay", "help", "pause", "continue", "scan_times"})

#: Console verbs that run scans.
_SCAN_VERBS = frozenset({"step", "run"})

#: How many scan times one ``scan_times`` line holds.
_SCAN_TIMES_PER_LINE = 10


def _latest(*counts: int | None) -> int | None:
    known = [count for count in counts if count is not None]
    return max(known) if known else None


def scans_committed(adapter: Any) -> int | None:
    """Return how many scans the session has committed, or ``None`` with no session."""
    session = getattr(adapter, "_session", None)
    return session.scans_committed if session is not None else None


@dataclass(frozen=True)
class CaptureMark:
    """Where a recording stood when a console command started."""

    runner: Any
    scans: int | None
    entries: int
    restarts: int


def capture_mark(adapter: Any) -> CaptureMark | None:
    """Return where the recording stands, or ``None`` when nothing is recording."""
    capture: CaptureBuffer | None = getattr(adapter, "_capture", None)
    runner = getattr(adapter, "_runner", None)
    if capture is None or not capture.recording or runner is None:
        return None
    return CaptureMark(
        runner, scans_committed(adapter), len(capture.entries), len(capture.restarts)
    )


def capture_hook(
    adapter: Any,
    verb: str,
    expression: str,
    *,
    provenance: str = "console",
    mark: CaptureMark | None = None,
    result: ConsoleResult | None = None,
) -> None:
    """Called by ``dispatch()`` after every successful command.

    A ``step`` or ``run`` is kept as typed only when its replay runs the same scans.
    Otherwise the recording leaves it out, and ``stop`` writes its scans as a ``run N``.
    """
    capture: CaptureBuffer | None = getattr(adapter, "_capture", None)
    if capture is None or not capture.recording or verb in _CAPTURE_EXCLUDED:
        return
    if verb == "mode" and [word.lower() for word in expression.split()[1:2]] == ["stop"]:
        # ``capture_stop_entered`` records it at the scan where the PLC enters STOP.
        return
    scans_at = None
    restarts = None
    if verb in _SCAN_VERBS:
        if mark is None or not _replays_same_scans(adapter, capture, expression, mark, result):
            return
        # The replay runs the command from where the session started it.
        scans_at = mark.scans
        restarts = mark.restarts
    _append_locked(
        adapter,
        capture,
        expression.strip(),
        provenance=provenance,
        scans_at=scans_at,
        restarts=restarts,
    )


def capture_stop_entered(adapter: Any, line: str = "mode stop") -> None:
    """Record *line*, the command that asked for STOP, when the PLC enters STOP.

    While continue runs, a STOP request waits until the scans pause, so the request's own
    scan is too early.  A Modbus write to SC50 asks for STOP without a console command.
    A ``mode stop`` with forces or patches applies them at once.  The worker runs no scan
    between that request and STOP, so the replay of the line at STOP is the same.
    """
    capture: CaptureBuffer | None = getattr(adapter, "_capture", None)
    if capture is not None and capture.recording:
        _append_locked(adapter, capture, line, provenance="console", scans_at=None)


def _append_locked(
    adapter: Any,
    capture: CaptureBuffer,
    command: str,
    *,
    provenance: str,
    scans_at: int | None,
    restarts: int | None = None,
) -> None:
    runner = getattr(adapter, "_runner", None)
    timestamp = runner.current_state.timestamp if runner else 0.0
    scan_id = runner.current_state.scan_id if runner else getattr(adapter, "_current_scan_id", None)
    capture.append(
        command,
        scan_id,
        timestamp,
        provenance=provenance,
        scans=scans_committed(adapter),
        scans_at=scans_at,
        restarts=restarts,
    )


def _replays_same_scans(
    adapter: Any,
    capture: CaptureBuffer,
    expression: str,
    mark: CaptureMark,
    result: ConsoleResult | None,
) -> bool:
    """Return whether a replay of *expression* runs the scans that it ran here.

    A breakpoint or a stop can end a ``step`` or a ``run`` early.  A harness input recorded
    during it must replay between its scans.  So must a Modbus write that waited for one of
    its scans.  A duration on realtime scans runs a different number of scans each time.
    """
    from pyrung.dap.console import _run_spec, _stop_requested

    if result is None or result.hit_breakpoint or _stop_requested(adapter):
        return False
    if adapter._runner is not mark.runner or len(capture.entries) != mark.entries:
        return False
    if mark.scans is not None and any(
        entry.scans_at is not None and entry.scans_at > mark.scans for entry in capture.entries
    ):
        return False
    parts = expression.split()
    if parts[0].lower() == "run" and len(parts) > 1 and parts[1].lower() != "until":
        try:
            int(_run_spec(parts[1:]))
        except ValueError:
            return mark.runner.time_mode != TimeMode.REALTIME
    return True


def capture_modbus_write(adapter: Any, before: Mapping[str, Any]) -> None:
    """Record the patches that a Modbus write queued, as one ``modbus: patch`` line.

    *before* holds the pending patches from before the write.  A tag is written by the
    name that the console's ``patch`` accepts, or by its address.  A replay applies the
    line at the scan that applied the write.
    """
    from pyrung.dap.console import format_literal, quote_name

    capture: CaptureBuffer | None = getattr(adapter, "_capture", None)
    runner = getattr(adapter, "_runner", None)
    if capture is None or not capture.recording or runner is None:
        return
    words: list[str] = []
    for name, value in runner.pending_patches.items():
        if name in before and not value_changed(before[name], value):
            continue
        target = _console_target_locked(adapter, name)
        if target is not None:
            words += [quote_name(target), format_literal(value)]
    if not words:
        return
    state = runner.current_state
    scans = scans_committed(adapter)
    # The scan in progress has already read the patches, so the write waits for the scan
    # after it.  ``scan_restarted`` moves it back if something restarts that scan.
    if scans is not None and adapter._scan_gen is not None:
        scans_at: int | None = scans + 1
    else:
        scans_at = scans
    capture.append(
        "patch " + " ".join(words),
        state.scan_id,
        state.timestamp,
        provenance="modbus",
        scans=scans,
        scans_at=scans_at,
    )


def _console_target_locked(adapter: Any, name: str) -> str | None:
    """Return the tag name or address that a replay reads as *name*.

    A tag that the program does not know by name has its address stand in.  Return
    ``None`` when no target names the tag.
    """
    candidates = [name]
    tag_map = getattr(adapter, "_tag_map", None)
    if tag_map is not None:
        try:
            candidates.append(tag_map.resolve(name))
        except KeyError:
            pass
    for target in candidates:
        try:
            if adapter._resolve_target_locked(target) == name:
                return target
        except adapter.DAPAdapterError:
            continue
    return None


_RECORD_USAGE = "record <action> | record stop | record save [file]"


@register("record", usage=_RECORD_USAGE, group="capture")
def _cmd_record(adapter: Any, expression: str) -> ConsoleResult:
    parts = expression.split()
    if len(parts) < 2:
        raise adapter.DAPAdapterError(f"Usage: {_RECORD_USAGE}")

    sub = parts[1]
    capture: CaptureBuffer = adapter._capture

    if sub.lower() != "save":
        hint = "" if sub.lower() == "stop" else "The name of an action is one word."
        refuse_words(adapter, "record", parts[2:], hint)

    if sub.lower() == "stop":
        if not capture.recording:
            raise adapter.DAPAdapterError(
                "No recording is running. Start one with 'record <action>'."
            )
        transcript, _entries = capture.stop(scans_committed(adapter))
        return ConsoleResult(
            f"Recording stopped. 'record save' writes it to {_default_file_name(capture.finished)}.\n"
            f"{transcript}"
        )

    if sub.lower() == "save":
        rest = expression.split(None, 2)[2:]
        return _save_recording(adapter, capture, rest[0] if rest else None)

    if capture.recording:
        raise adapter.DAPAdapterError(
            f"Already recording '{capture.action}'. Use 'record stop' first."
        )

    from pyrung.dap.handlers.simulation import clock_locked
    from pyrung.dap.start_state import capture_start_locked

    action_name = sub
    runner = adapter._require_runner_locked()
    scan_id = runner.current_state.scan_id
    timestamp = runner.current_state.timestamp

    program_text = getattr(adapter, "_program_path", None)
    program_path = Path(program_text) if program_text else None
    realtime = runner.time_mode == TimeMode.REALTIME
    header = RecordingHeader(
        program_sha256=program_sha256(program_path) if program_path is not None else None,
        pyrung_version=pyrung_version(),
        scan_time=None if realtime else runner.dt,
        realtime=realtime,
        harness=adapter._harness is not None,
        rtc=clock_locked(adapter),
        keep_forces_on_run=runner.keep_forces_on_run,
    )
    capture.start(
        action_name,
        scan_id,
        timestamp,
        header=header,
        program_path=program_path,
        scans=scans_committed(adapter),
        start_state=capture_start_locked(adapter),
    )
    return ConsoleResult(f"Recording '{action_name}' from scan {scan_id}")


def _default_file_name(finished: FinishedRecording | None) -> str:
    action = finished.header.action if finished is not None else None
    return f"{action}{RECORDING_SUFFIX}"


def _save_recording(adapter: Any, capture: CaptureBuffer, file_text: str | None) -> ConsoleResult:
    stopped = ""
    if capture.recording:
        capture.stop(scans_committed(adapter))
        stopped = "Recording stopped. "
    finished = capture.finished
    if finished is None:
        raise adapter.DAPAdapterError("Nothing to save. Start a recording with 'record <action>'.")
    target = resolve_session_path(adapter, file_text or _default_file_name(finished))
    if not target.suffix:
        target = target.with_name(target.name + RECORDING_SUFFIX)
    if not target.parent.is_dir():
        raise adapter.DAPAdapterError(f"Folder not found: {target.parent}")
    replaced = " (replaced the file that was there)" if target.exists() else ""
    try:
        target.write_text(finished.text(target.parent), encoding="utf-8")
    except OSError as exc:
        raise adapter.DAPAdapterError(f"Cannot write {target}: {exc}") from exc
    text = (
        f"{stopped}Saved '{finished.header.action}' ({len(finished.commands)} command(s))"
        f" to {target}{replaced}"
    )
    if finished.notice is not None:
        text += f"\n{finished.notice}"
    return ConsoleResult(text)


def resolve_session_path(adapter: Any, text: str) -> Path:
    """Read a file path typed at the console, taking a relative one from the program's folder.

    The debugger's own working folder depends on how it was started, so the program's
    folder is the one place ``record save`` and ``replay`` both know.
    """
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    path = Path(text).expanduser()
    program_text = getattr(adapter, "_program_path", None)
    if not path.is_absolute() and program_text:
        path = Path(program_text).parent / path
    return path.resolve()


# ---------------------------------------------------------------------------
# Assert verb
# ---------------------------------------------------------------------------

_ASSERT_USAGE = "Usage: assert <tag> == <value>"


@register(
    "assert",
    usage="assert <tag> == <value>",
    group="capture",
    slots=(Slot(kind="tag", label="tag"), Slot(kind="value", label="value", keyword="==")),
)
def _cmd_assert(adapter: Any, expression: str) -> ConsoleResult:
    parts = expression.strip().split(None, 1)
    if len(parts) < 2:
        raise adapter.DAPAdapterError(_ASSERT_USAGE)
    state = _live_state_locked(adapter, parts[1])
    parsed = parse_known_condition(adapter, state, parts[1])
    if not isinstance(parsed, Compare) or parsed.op != "==" or parsed.right is None:
        raise adapter.DAPAdapterError(_ASSERT_USAGE)

    name = parsed.tag.name
    expected = parsed.right.value
    actual = adapter._state_value_for_reference(state, name)

    if isinstance(actual, float) and isinstance(expected, int | float):
        matched = math.isclose(actual, expected, rel_tol=REAL_TOLERANCE, abs_tol=REAL_TOLERANCE)
    else:
        matched = condition_predicate(adapter, parsed)(state)
    if not matched:
        raise adapter.DAPAdapterError(f"assert failed: {name} = {actual!r}, expected {expected!r}")
    return ConsoleResult(f"assert ok: {name} = {actual!r}")


def _live_state_locked(adapter: Any, expression: str) -> SystemState:
    """Return the state with each tag that *expression* names at the value ``get`` shows.

    That is the value the next scan reads.  It counts the forces, the pending patches and
    the system tags, which the committed state does not hold.  Before the first scan of a PLC
    that starts from a dump, a clock shows the dump's value, and the scan reads the PLC's own.
    """
    runner = adapter._require_runner_locked()
    overlay = runner._live_overlay()
    try:
        references = adapter._expression_references(parse_condition(expression))
    except ExpressionParseError:
        references = set()  # parse_known_condition reports the error
    missing = object()
    for name in references:
        if name not in overlay:
            value = runner.live_value(name, missing)
            if value is not missing:
                overlay[name] = value
    return runner.current_state.with_tags(overlay)


# ---------------------------------------------------------------------------
# Scan times verb
# ---------------------------------------------------------------------------

_SCAN_TIMES_USAGE = "scan_times <seconds> [<seconds> ...]"


@register(
    "scan_times",
    usage=_SCAN_TIMES_USAGE,
    group="capture",
    hint="(how long the next scans take)",
)
def _cmd_scan_times(adapter: Any, expression: str) -> ConsoleResult:
    from pyrung.dap import execution_flow

    words = expression.split()[1:]
    if not words:
        raise adapter.DAPAdapterError(f"Usage: {_SCAN_TIMES_USAGE}")
    times: list[float] = []
    for word in words:
        try:
            seconds = float(word)
        except ValueError:
            seconds = math.nan
        if not math.isfinite(seconds) or seconds < 0:
            raise adapter.DAPAdapterError(
                f"scan_times: '{word}' is not a number of seconds of 0 or more."
            )
        times.append(seconds)
    adapter._session.scan_times.extend(times)
    # The scan in progress took its time from the clock before this command ran.
    execution_flow.invalidate_mid_scan(adapter)
    count = len(adapter._session.scan_times)
    return ConsoleResult(f"The next {count} scan(s) take the times given.")


# ---------------------------------------------------------------------------
# Replay verb
# ---------------------------------------------------------------------------


_REPLAY_USAGE = "replay <filepath> [--harness current|recorded|off]"


@register("replay", usage=_REPLAY_USAGE, group="capture")
def _cmd_replay(adapter: Any, expression: str) -> ConsoleResult:
    parts = expression.strip().split(None, 1)
    if len(parts) < 2:
        raise adapter.DAPAdapterError(f"Usage: {_REPLAY_USAGE}")
    # A replay sets the clock and the harness, and no recorded line does that again.
    if adapter._capture.recording:
        raise adapter.DAPAdapterError("Cannot replay while recording. Run 'record stop' first.")

    filepath_text, harness_mode = _parse_replay_args(parts[1].strip())
    filepath = resolve_session_path(adapter, filepath_text)
    if not filepath.is_file():
        raise adapter.DAPAdapterError(f"File not found: {filepath}")
    return replay_file(adapter, filepath, harness_mode)


def replay_file(adapter: Any, filepath: Path, harness_mode: str | None) -> ConsoleResult:
    """Run every command of a transcript, and stop at the first that fails.

    The console's ``replay`` and pytest both replay through here. A failure raises
    ``DAPAdapterError`` with ``replay_line`` and ``replay_reason`` set. With no
    *harness_mode*, a recording made with the harness off replays with no harness.
    """
    from pyrung.dap.console import (
        _now_at_scan,
        _stop_requested,
        dispatch,
        queue_stop_for_error,
        scan_mark,
        scans_ran_since,
    )

    lines = filepath.read_text(encoding="utf-8").splitlines()
    try:
        header = parse_header(lines)
    except RecordingFormatError as exc:
        error = adapter.DAPAdapterError(f"Replay error at line {exc.line}: {exc}")
        error.replay_line = exc.line
        error.replay_reason = str(exc)
        raise error from exc
    if harness_mode is None:
        harness_mode = "off" if header.harness is False else "current"
    lines = [strip_comment(line) for line in lines]
    commands = _replay_commands(lines, harness_mode=harness_mode)

    scan_time_note = _apply_scan_time(adapter, header)
    _apply_rtc(adapter, header)
    if header.keep_forces_on_run is not None:
        adapter._require_runner_locked().keep_forces_on_run = header.keep_forces_on_run
    # The recording's lines make its waiting forces and links again, so none from this
    # session may stay.
    adapter._waiting = WaitingTable()
    _configure_replay_harness(adapter, harness_mode)
    # A recording from 0.27.0 or earlier has no `keep forces on run` line and no start lines,
    # so it keeps the session's bench links.
    has_start_lines = header.keep_forces_on_run is not None
    # A patch from this session would reach the replay's first scan.  In RUN, a recording with
    # no start lines keeps those patches, because it runs on from the session as it is.
    dropped_note = None
    if has_start_lines or in_stop(adapter):
        dropped_note = _drop_waiting_patches(adapter)
    if harness_mode == "current" and has_start_lines:
        from pyrung.dap.links import sync_harness_locked

        # The recording's link lines make its bench links again, from no bench link.
        adapter._bench_links = {}
        adapter._bench_links_on = True
        sync_harness_locked(adapter)

    executed = 0
    hit_bp = False
    stopped = False
    last_stop: dict[str, Any] | None = None
    start = scan_mark(adapter)
    try:
        for lineno, cmd in commands:
            try:
                if lines[lineno - 1].strip().startswith(START_PREFIX):
                    result = apply_start_values_locked(adapter, cmd)
                elif parse_provenance_line(lines[lineno - 1]).source == "modbus":
                    result = _replay_modbus_write(adapter, cmd)
                else:
                    result = dispatch(adapter, cmd)
            except Exception as exc:
                text = (
                    f"Replay error at line {lineno}: {exc}\n"
                    f"Executed {executed}/{len(commands)} command(s)"
                )
                error = adapter.DAPAdapterError("\n".join(filter(None, [text, dropped_note])))
                error.stop_queued = getattr(exc, "stop_queued", False)
                error.replay_line = lineno
                error.replay_reason = str(exc)
                if last_stop is not None or scans_ran_since(adapter, start):
                    # Queue a "step" stop and never a reload's "entry" stop, because an
                    # "entry" stop would clear the editor's decorations.
                    queue_stop_for_error(adapter, error)
                raise error from exc
            executed += 1
            for event_name, body in result.events:
                if event_name == "stopped":
                    last_stop = body
            if result.hit_breakpoint:
                hit_bp = True
                break
            # A stop ends the line that it reached and the replay with it.  Each later
            # line would otherwise see the flag and end after one scan.
            if _stop_requested(adapter):
                stopped = True
                break
    finally:
        # Scan times that the replay never used must not time the scans after it.  The scan
        # in progress has taken the first of them, so it restarts.
        if adapter._session.scan_times:
            from pyrung.dap import execution_flow

            adapter._session.scan_times.clear()
            execution_flow.invalidate_mid_scan(adapter)

    scan_id = _now_at_scan(adapter)
    remaining = len(commands) - executed
    suffix = ""
    if hit_bp:
        suffix = f". A breakpoint stopped the replay with {remaining} command(s) left"
        last_stop = adapter._stopped_body("breakpoint")
    elif stopped:
        suffix = f". A stop ended the replay with {remaining} command(s) left (stopped)"
    if last_stop is not None and last_stop["reason"] == "step":
        # A later line can have changed the mode since the scans that sent this stop.
        last_stop = scans_ended_body(adapter, "step")
    # One stop at the end tells the client where the replay left the scan.
    events: list[tuple[str, dict[str, Any] | None]] = (
        [("stopped", last_stop)] if last_stop is not None else []
    )
    text = (
        f"Replayed {executed}/{len(commands)} command(s), now at scan {scan_id}"
        f" [harness={harness_mode}]{suffix}"
    )
    notes = [note for note in (scan_time_note, dropped_note) if note is not None]
    return ConsoleResult("\n".join([*notes, text]), events=events, hit_breakpoint=hit_bp)


def _drop_waiting_patches(adapter: Any) -> str | None:
    """Drop the patches that wait for the next scan, and return a note that names their tags."""
    from pyrung.dap import execution_flow

    runner = adapter._require_runner_locked()
    names = list(runner.pending_patches)
    if not names:
        return None
    # A paused scan has applied them already, so it starts again without them.
    execution_flow.invalidate_mid_scan(adapter)
    runner._input_overrides.clear_patches()
    return f"Note: the replay dropped the patches that waited in this session ({', '.join(names)})."


def _replay_modbus_write(adapter: Any, command: str) -> ConsoleResult:
    """Replay a recorded Modbus write, which patches its tags as the write did.

    A Modbus write patches a tag that no rung uses.  The console's ``patch`` skips such a
    tag, so the replay patches the tags itself.
    """
    from pyrung.dap import execution_flow
    from pyrung.dap.console import _split_words, dispatch, unquote_name

    words = _split_words(command)
    if not words or words[0].lower() != "patch" or len(words) % 2 == 0:
        return dispatch(adapter, command)
    values = {
        adapter._resolve_target_locked(unquote_name(target)): adapter._parse_literal(raw)
        for target, raw in zip(words[1::2], words[2::2], strict=True)
    }
    adapter._require_runner_locked().patch(values)
    execution_flow.invalidate_mid_scan(adapter)
    return ConsoleResult(f"Modbus wrote {', '.join(values)}")


def _apply_scan_time(adapter: Any, header: RecordingHeader) -> str | None:
    """Give the PLC the recording's scan time, because its timers count by it.

    Only a PLC that has run no scan takes it. A change drops the scan history, and a
    replay in the middle of a session must leave that history alone.
    """
    runner = adapter._require_runner_locked()
    if header.realtime:
        mode, dt = TimeMode.REALTIME, runner.dt
    elif header.scan_time is not None:
        mode, dt = TimeMode.FIXED_STEP, header.scan_time
    else:
        return None
    if runner.time_mode == mode and (mode == TimeMode.REALTIME or runner.dt == dt):
        return None
    recorded = _scan_time_text(mode, dt)
    if runner.current_state.scan_id != 0 or adapter._scan_gen is not None:
        current = _scan_time_text(runner.time_mode, runner.dt)
        return (
            f"Note: the recording ran at a scan time of {recorded}. "
            f"This PLC has already scanned, so the replay keeps its {current}."
        )
    runner._set_time_mode(mode, dt=dt)
    return f"Scan time set to {recorded}, as recorded"


def _apply_rtc(adapter: Any, header: RecordingHeader) -> None:
    """Set the PLC's clock to the one the recording started with, so ``rtc`` tags read the same.

    A recording without an ``rtc`` line leaves the clock alone.
    """
    if header.rtc is None:
        return
    from pyrung.dap.handlers.simulation import set_clock_locked

    set_clock_locked(adapter, header.rtc)


def _scan_time_text(mode: TimeMode, dt: float) -> str:
    return "realtime" if mode == TimeMode.REALTIME else f"{dt!r} s"


def _parse_replay_args(rest: str) -> tuple[str, str | None]:
    modes = {"current", "recorded", "off"}
    tokens = rest.split()
    mode: str | None = None
    if len(tokens) >= 2 and tokens[-2] == "--harness" and tokens[-1] in modes:
        mode = tokens[-1]
        return " ".join(tokens[:-2]), mode
    if len(tokens) >= 2 and tokens[-1] in modes:
        mode = tokens[-1]
        return " ".join(tokens[:-1]), mode
    return rest, mode


#: Bench-link verbs change the harness wiring.  A replay runs them only with the current
#: harness.
_LINK_VERBS = frozenset({"link", "unlink", "restore", "links"})


def _replay_commands(lines: list[str], *, harness_mode: str) -> list[tuple[int, str]]:
    commands: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith(START_PREFIX):
            # Splitting on ": " would break a quoted tag name that holds it.
            commands.append((i + 1, stripped.removeprefix(START_PREFIX).strip()))
            continue
        parsed = parse_provenance_line(stripped)
        if parsed.source is not None and parsed.source.startswith("harness:"):
            if harness_mode in {"current", "off"}:
                continue
            commands.append((i + 1, parsed.command))
            continue
        verb = parsed.command.split(maxsplit=1)[0].lower()
        if verb in _LINK_VERBS and harness_mode != "current":
            # Recorded feedback already reflects the wiring.  "off" means no harness.
            continue
        commands.append((i + 1, parsed.command))
    return commands


def _configure_replay_harness(adapter: Any, harness_mode: str) -> None:
    if harness_mode == "current":
        if adapter._harness is None:
            from pyrung.dap.harness_console import try_auto_install

            try_auto_install(adapter)
        return

    from pyrung.dap.harness_console import uninstall_harness

    uninstall_harness(adapter)
