"""The debugger shows what the PLC holds at the point that the user looks at.

Paused inside a scan, these show the scan's draft, which is what the paused rung reads:

- the step's trace, and the frame that carries it
- the Tags pane and the Forces scope
- the watches

A step, a breakpoint and a plain pause stop inside a scan.  A scan step and a pause that
finishes the scan stop between scans, and then each of these shows the last committed scan.

The console's ``get`` and ``assert`` read the last committed scan, with the queued patches
and the forces over it.  A replay runs a recorded ``assert`` between scans, where no paused
scan exists.

``pyrungSeek`` answers with the tags and the forces that the scan it found held.
"""

from __future__ import annotations

import copy
import io
import time
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap import execution_flow
from pyrung.dap.adapter import DAPAdapter
from pyrung.dap.handlers import simulation
from pyrung.dap.protocol import read_message

# Rung 1 writes Level, rung 2 writes Light, and rung 3 reads both.
_PROGRAM = """\
from pyrung.core import Bool, Int, PLC, Program, copy, out, rung

button = Bool("Button")
light = Bool("Light")
level = Int("Level")
seen = Int("Seen")

with Program(strict=False) as prog:
    with rung():
        copy(5, level)
    with rung(button):
        out(light)
    with rung(light):
        copy(level, seen)

runner = PLC(prog)
"""


def _wait_until(condition: Any, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "the condition never held"
        time.sleep(0.001)


def _drain(stream: io.BytesIO) -> list[dict[str, Any]]:
    reader = io.BytesIO(stream.getvalue())
    messages: list[dict[str, Any]] = []
    while (message := read_message(reader)) is not None:
        messages.append(message)
    stream.seek(0)
    stream.truncate(0)
    return messages


class _Session:
    def __init__(self, tmp_path: Path, program: str = _PROGRAM) -> None:
        self.out = io.BytesIO()
        self.adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=self.out)
        self.script = tmp_path / "logic.py"
        self.script.write_text(program, encoding="utf-8")
        assert self.request("launch", {"program": str(self.script)})[0]["success"]
        self.request("configurationDone")

    def run_until_stopped(
        self, stop: tuple[str, dict[str, Any]] | None = None
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Send ``continue``, then the *stop* request, and wait for the worker to stop.

        Return the ``stopped`` body and every event sent from ``continue`` on.  The worker may
        stop before ``continue`` returns, so the events of each request count too.
        """
        _, events = self.request("continue")
        if stop is not None:
            runner = self.adapter._runner
            assert runner is not None
            # Stop once the worker has committed a scan.  A stop before its first advance
            # would find no scan open.
            _wait_until(lambda: runner.current_state.scan_id >= 2)
            command, arguments = stop
            events += self.request(command, arguments)[1]
        deadline = time.monotonic() + 5.0
        while not _event_bodies(events, "stopped"):
            assert time.monotonic() < deadline, "the worker did not stop"
            self.adapter._drain_internal_events()
            events += [m for m in _drain(self.out) if m.get("type") == "event"]
        # The worker queues "stopped" and its trace while it holds the state lock.
        with self.adapter._state_lock:
            pass
        self.adapter._drain_internal_events()
        events += [m for m in _drain(self.out) if m.get("type") == "event"]
        (stopped,) = _event_bodies(events, "stopped")
        return stopped, events

    def breakpoint_on(self, text: str) -> None:
        line = self.script.read_text(encoding="utf-8").splitlines().index(text) + 1
        response, _ = self.request(
            "setBreakpoints",
            {"source": {"path": str(self.script)}, "breakpoints": [{"line": line}]},
        )
        assert response["body"]["breakpoints"][0]["verified"] is True

    def request(
        self, command: str, arguments: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Send one request.  Return its response and the events that followed it."""
        self.adapter.handle_request(
            {"seq": 1, "type": "request", "command": command, "arguments": arguments or {}}
        )
        self.adapter._drain_internal_events()
        messages = _drain(self.out)
        responses = [m for m in messages if m.get("type") == "response"]
        assert len(responses) == 1, responses
        events = [m for m in messages if m.get("type") == "event"]
        return responses[0], events

    def console(self, expression: str) -> dict[str, Any]:
        response, _ = self.request("evaluate", {"expression": expression, "context": "repl"})
        return response

    def variables(self, ref: int) -> dict[str, str]:
        response, _ = self.request("variables", {"variablesReference": ref})
        return {v["name"]: v["value"] for v in response["body"]["variables"]}

    def watch(self, expression: str) -> str:
        response, _ = self.request("evaluate", {"expression": expression, "context": "watch"})
        return response["body"]["result"]

    def next_to_rung(self, index: int) -> list[dict[str, Any]]:
        """Step with ``next`` until the debugger pauses on rung *index*.

        Return the events of the last step.
        """
        events: list[dict[str, Any]] = []
        for _ in range(20):
            _, events = self.request("next")
            if self.adapter._current_rung_index == index:
                return events
        raise AssertionError(f"never paused on rung {index}")

    def shutdown(self) -> None:
        self.request("disconnect")


@pytest.fixture
def session(tmp_path: Path):
    world = _Session(tmp_path)
    yield world
    world.shutdown()


def _event_bodies(events: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [event["body"] for event in events if event.get("event") == name]


@pytest.mark.parametrize(
    ("forces", "tag", "draft", "next_scan_reads"),
    [
        # Rung 1 wrote Level.  The committed state still holds 0.
        ({}, "Level", "5", "0"),
        # The force discards rung 1's write to Level.
        ({"Level": 9}, "Level", "9", "9"),
        # Button is off, so rung 2 writes Light off.  The force discards that write.
        ({"Light": True}, "Light", "True", "True"),
    ],
)
def test_each_pane_shows_the_paused_scan(
    session: _Session, forces: dict[str, Any], tag: str, draft: str, next_scan_reads: str
):
    for name, value in forces.items():
        line = f"force {name} {str(value).lower()}"
        assert session.request("evaluate", {"expression": line})[0]["success"]

    events = session.next_to_rung(2)

    assert session.adapter._runner is not None
    assert session.adapter._runner.current_state.scan_id == 0
    (trace,) = _event_bodies(events, "pyrungTrace")
    assert trace["rungId"] == 2
    # The id of the paused scan, whose draft the values come from.
    assert trace["scanId"] == session.adapter._current_scan_id == 1
    assert trace["tagValues"][tag] == draft
    (frame,) = _event_bodies(events, "pyrungScanFrame")
    assert frame["trace"]["tagValues"][tag] == draft
    assert session.variables(session.adapter.TAGS_SCOPE_REF)[tag] == draft
    assert session.watch(tag) == draft
    shown_forces = session.variables(session.adapter.FORCES_SCOPE_REF)
    assert shown_forces == {name: repr(value) for name, value in forces.items()}

    # The console reads the value that the next scan starts from.  The paused scan has not
    # stored the writes of its rungs yet.
    assert session.console(f"get {tag}")["body"]["result"] == f"{tag} = {next_scan_reads}"
    assert session.console(f"assert {tag} == {next_scan_reads}")["success"]


_DUMP_PROGRAM = """\
from pyrung.core import Bool, PLC, Program, out, rung, system
from pyrung.core.state import SystemState

light = Bool("Light")
other = Bool("Other")

with Program(strict=False) as prog:
    with rung(system.sys.clock_1s):
        out(light)
    with rung(light):
        out(other)

runner = PLC(prog, initial_state=SystemState().with_tags({"sys.clock_1s": True}))
"""


def test_a_paused_first_scan_shows_what_its_rungs_read_and_why_shows_the_dump(tmp_path: Path):
    """The first scan does not read the clock of a dump, and it is off at that scan."""
    session = _Session(tmp_path, _DUMP_PROGRAM)
    try:
        clock = "sys.clock_1s"
        assert session.variables(session.adapter.TAGS_SCOPE_REF)[clock] == "True"
        events = session.next_to_rung(1)
        (trace,) = _event_bodies(events, "pyrungTrace")
        assert trace["tagValues"]["Light"] == "False"
        assert clock not in trace["tagValues"]
        assert clock not in session.variables(session.adapter.TAGS_SCOPE_REF)
        # The scan has not committed, so the PLC still stands at the dump.
        assert "sys.clock_1s(True)" in session.console("why Light")["body"]["result"]
        assert session.console(f"get {clock}")["body"]["result"] == f"{clock} = True"
    finally:
        session.shutdown()


_TAGS = ("Button", "Light", "Level", "Seen")


def _stop_frame(events: list[dict[str, Any]]) -> dict[str, Any]:
    frames = [body for body in _event_bodies(events, "pyrungScanFrame") if not body["running"]]
    assert frames
    return frames[-1]


def _shown(values: dict[str, str]) -> dict[str, str]:
    return {name: values[name] for name in _TAGS}


def test_a_breakpoint_stop_shows_the_paused_scan(session: _Session):
    session.breakpoint_on("    with rung(button):")

    stopped, events = session.run_until_stopped()

    assert stopped["reason"] == "breakpoint"
    assert session.adapter._current_rung_index == 1
    assert session.adapter._runner is not None
    assert session.adapter._runner.current_state.scan_id == 0
    frame = _stop_frame(events)
    (trace,) = _event_bodies(events, "pyrungTrace")
    for body in (frame["trace"], trace):
        assert body["step"] is not None
        assert body["scanId"] == 1
        # Rung 1 wrote 5 to Level in this scan.  The committed scan holds 0.
        assert body["tagValues"]["Level"] == "5"
    assert session.variables(session.adapter.TAGS_SCOPE_REF)["Level"] == "5"


def test_a_plain_pause_during_continue_shows_the_paused_scan(session: _Session):
    stopped, events = session.run_until_stopped(("pause", {}))

    assert stopped["reason"] == "pause"
    scan_id = session.adapter._current_scan_id
    assert session.adapter._current_ctx is not None
    frame = _stop_frame(events)
    (trace,) = _event_bodies(events, "pyrungTrace")
    tags = _shown(session.variables(session.adapter.TAGS_SCOPE_REF))
    for body in (frame["trace"], trace):
        assert body["step"] is not None
        assert body["scanId"] == scan_id
        assert _shown(body["tagValues"]) == tags


@pytest.mark.parametrize(
    "stop",
    [
        ("pause", {"pyrungFinishScan": True}),
        ("evaluate", {"expression": "pause", "context": "repl"}),
    ],
    ids=["dap", "console"],
)
def test_a_pause_that_finishes_the_scan_stops_between_scans(
    session: _Session, stop: tuple[str, dict[str, Any]]
):
    stopped, events = session.run_until_stopped(stop)

    assert stopped["reason"] == "pause"
    adapter = session.adapter
    assert adapter._runner is not None
    assert adapter._current_ctx is None
    assert adapter._scan_gen is None
    committed = adapter._runner.current_state.scan_id
    assert committed > 0
    frame = _stop_frame(events)
    (trace,) = _event_bodies(events, "pyrungTrace")
    tags = _shown(session.variables(adapter.TAGS_SCOPE_REF))
    for body in (frame["trace"], trace):
        assert body["step"] is None
        assert body["scanId"] == committed
        assert _shown(body["tagValues"]) == tags


def test_a_pause_that_finishes_the_scan_still_stops_at_a_breakpoint(session: _Session):
    session.next_to_rung(0)
    session.breakpoint_on("    with rung(button):")
    adapter = session.adapter

    stopped = _run_worker_here(session, finish_scan=True)["stopped"]

    assert stopped["reason"] == "breakpoint"
    assert adapter._current_rung_index == 1
    assert adapter._current_scan_id == 1


def _run_worker_here(session: _Session, *, finish_scan: bool | None) -> dict[str, Any]:
    """Run the continue worker in this thread until it stops.

    With *finish_scan* True or False, a pause of that kind is already waiting when the worker
    starts.  Return the ``stopped`` body under ``"stopped"`` and every event under ``"events"``.
    """
    adapter = session.adapter
    # start_worker_locked would start a thread.  The test runs the worker in the test's thread.
    adapter._worker_phase = execution_flow.RUNNING
    if finish_scan is not None:
        execution_flow.request_pause(adapter, finish_scan=finish_scan)
    adapter._continue_worker()
    assert adapter._worker_phase == execution_flow.IDLE
    adapter._drain_internal_events()
    events = [m for m in _drain(session.out) if m.get("type") == "event"]
    (stopped,) = _event_bodies(events, "stopped")
    return {"stopped": stopped, "events": events}


def test_a_worker_that_finishes_the_scan_counts_as_running(
    session: _Session, monkeypatch: pytest.MonkeyPatch
):
    session.next_to_rung(0)
    adapter = session.adapter
    seen: list[dict[str, Any]] = []
    advance = adapter._advance_one_step_locked

    def advance_then_build_a_frame(*, start_next: bool = True) -> bool:
        advanced = advance(start_next=start_next)
        # A request that lands now, while the worker finishes the scan, builds this frame.
        frame = simulation.state_frame_body_locked(adapter, {"origin": "test"})
        assert frame is not None
        assert adapter._runner is not None
        seen.append(
            {
                **frame,
                "committed": adapter._runner.current_state.scan_id,
                "phase": adapter._worker_phase,
            }
        )
        return advanced

    monkeypatch.setattr(adapter, "_advance_one_step_locked", advance_then_build_a_frame)

    stopped = _run_worker_here(session, finish_scan=True)["stopped"]

    assert stopped["reason"] == "pause"
    assert seen
    assert seen[-1]["committed"] == 1
    for frame in seen:
        assert frame["phase"] == execution_flow.FINISHING
        assert frame["running"] is True
        assert frame["trace"]["step"] is None
        assert frame["scanId"] == frame["committed"]


def test_a_plain_pause_wins_over_one_that_finishes_the_scan(session: _Session):
    session.next_to_rung(0)
    adapter = session.adapter
    execution_flow.request_pause(adapter, finish_scan=False)

    stopped = _run_worker_here(session, finish_scan=True)["stopped"]

    assert stopped["reason"] == "pause"
    assert adapter._scan_gen is not None
    assert adapter._current_rung_index == 0


def test_a_request_after_the_workers_last_frame_sees_the_stop(
    session: _Session, monkeypatch: pytest.MonkeyPatch
):
    adapter = session.adapter
    session.breakpoint_on("    with rung(button):")
    seen: list[dict[str, Any]] = []
    build = simulation.frame_body_locked

    def build_then_look(adapter_: Any, **kwargs: Any) -> dict[str, Any]:
        frame = build(adapter_, **kwargs)
        if kwargs.get("source") is execution_flow.WORKER_SOURCE and not kwargs["running"]:
            # A request in the gap before the worker ends builds this frame.
            request_frame = simulation.state_frame_body_locked(adapter, {"origin": "test"})
            assert request_frame is not None
            seen.append(request_frame)
        return frame

    monkeypatch.setattr(simulation, "frame_body_locked", build_then_look)

    _run_worker_here(session, finish_scan=None)

    (request_frame,) = seen
    assert request_frame["running"] is False
    assert request_frame["trace"]["step"] is not None
    assert request_frame["trace"]["scanId"] == adapter._current_scan_id == 1


def test_a_stop_asked_for_while_the_worker_runs_is_entered_at_a_breakpoint(
    session: _Session, monkeypatch: pytest.MonkeyPatch
):
    adapter = session.adapter
    session.breakpoint_on("    with rung(button):")
    hits_breakpoint = adapter._current_rung_hits_breakpoint_locked

    def hit_then_ask_for_stop() -> bool:
        hit = hits_breakpoint()
        if hit:
            # A replayed ``mode stop`` lands after the worker has hit the breakpoint.  The
            # worker stops for the breakpoint, not for the pause that the STOP asks for.
            simulation.request_stop_locked(adapter)
        return hit

    monkeypatch.setattr(adapter, "_current_rung_hits_breakpoint_locked", hit_then_ask_for_stop)

    stopped = _run_worker_here(session, finish_scan=None)["stopped"]

    assert stopped["reason"] == "breakpoint"
    assert adapter._runner is not None
    assert adapter._runner.mode == "stop"
    assert adapter._pending_stop is None


def test_a_pause_that_finishes_the_scan_with_no_scan_open_stops_at_once(session: _Session):
    adapter = session.adapter
    assert adapter._scan_gen is None

    stopped = _run_worker_here(session, finish_scan=True)["stopped"]
    assert stopped["reason"] == "pause"
    assert adapter._runner is not None
    assert adapter._runner.current_state.scan_id == 0
    assert adapter._scan_gen is None


def test_a_scan_step_stops_between_scans(session: _Session):
    session.next_to_rung(2)

    _, events = session.request("evaluate", {"expression": "step"})

    adapter = session.adapter
    assert adapter._current_ctx is None
    assert adapter._runner is not None
    assert adapter._runner.current_state.scan_id == 1
    (trace,) = _event_bodies(events, "pyrungTrace")
    (frame,) = _event_bodies(events, "pyrungScanFrame")
    for body in (frame["trace"], trace):
        assert body["step"] is None
        assert body["scanId"] == 1
        assert body["tagValues"]["Level"] == "5"
    assert session.variables(adapter.TAGS_SCOPE_REF)["Level"] == "5"
    assert session.console("get Level")["body"]["result"] == "Level = 5"


# Count changes on every scan, so each committed scan has a change to report.
_COUNTING_PROGRAM = """\
from pyrung.core import Int, PLC, Program, copy, rung, system

count = Int("Count")
other = Int("Other")

with Program(strict=False) as prog:
    with rung():
        copy(system.sys.scan_counter, count)
    with rung():
        copy(count, other)

runner = PLC(prog)
"""


def test_each_frame_carries_the_changes_of_its_own_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    session = _Session(tmp_path, _COUNTING_PROGRAM)
    try:
        # Hold back every frame after the first, so the changes of scans 2..4 wait for the stop.
        monkeypatch.setattr(execution_flow, "FRAME_INTERVAL_SECONDS", 1e9)
        line = _COUNTING_PROGRAM.splitlines().index("        copy(count, other)") + 1
        response, _ = session.request(
            "setBreakpoints",
            {
                "source": {"path": str(session.script)},
                "breakpoints": [{"line": line, "hitCondition": "5"}],
            },
        )
        assert response["body"]["breakpoints"][0]["verified"] is True

        stopped, events = session.run_until_stopped()

        adapter = session.adapter
        runner = adapter._runner
        assert runner is not None
        assert stopped["reason"] == "breakpoint"
        assert adapter._current_scan_id == 5
        assert runner.current_state.scan_id == 4
        frames = _event_bodies(events, "pyrungScanFrame")
        with_changes = [frame for frame in frames if frame["changes"]]
        assert [frame["scanId"] for frame in with_changes] == [1, 4]
        for frame in with_changes:
            committed = runner.history.at(frame["scanId"]).tags
            for change in frame["changes"]:
                assert change["current"] == adapter._format_value(committed[change["tag"]])
        assert frames[-1]["scanId"] == 5
        assert frames[-1]["running"] is False
        assert frames[-1]["changes"] == []
    finally:
        session.shutdown()


def test_a_frame_refuses_the_changes_of_another_scan(session: _Session):
    adapter = session.adapter
    with adapter._state_lock:
        trace = adapter._live_trace_body_locked(allow_empty=True)
        assert trace is not None
        change = {"tag": "Level", "previous": "0", "current": "5"}
        with pytest.raises(ValueError, match="scan 0 cannot carry the changes of scan 1"):
            simulation.frame_body_locked(
                adapter, running=False, trace_body=trace, changes=[change], changes_scan_id=1
            )


def test_each_step_sends_a_frame_when_python_reuses_the_id_of_the_last_step(
    session: _Session, monkeypatch: pytest.MonkeyPatch
):
    # Python can give a new step the id() of the step that it replaced.  Here every object
    # gets the same id, so a frame that keyed on the step's id would never be sent.
    monkeypatch.setattr(simulation, "id", lambda _obj: 0, raising=False)

    for rung_index in (0, 1, 2):
        _, events = session.request("next")
        assert session.adapter._current_rung_index == rung_index
        (frame,) = _event_bodies(events, "pyrungScanFrame")
        assert frame["trace"]["rungId"] == rung_index


def test_the_frame_check_sees_a_new_state_that_reuses_the_id_of_the_last_one(
    session: _Session, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(simulation, "id", lambda _obj: 0, raising=False)
    session.next_to_rung(1)
    runner = session.adapter._runner
    assert runner is not None

    with session.adapter._state_lock:
        before = simulation.state_fingerprint_locked(session.adapter)
        # Only the state changes.  The runner and the paused step stay the same.
        runner._state = runner.current_state.with_tags({"Level": 3})
        assert simulation.state_fingerprint_locked(session.adapter) != before


def test_the_frame_check_sees_a_new_runner_that_reuses_the_id_of_the_last_one(
    session: _Session, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(simulation, "id", lambda _obj: 0, raising=False)
    session.next_to_rung(1)
    runner = session.adapter._runner
    assert runner is not None

    with session.adapter._state_lock:
        before = simulation.state_fingerprint_locked(session.adapter)
        # Only the runner changes.  The copy holds the same state, and the step stays.
        session.adapter._runner = copy.copy(runner)
        try:
            assert simulation.state_fingerprint_locked(session.adapter) != before
        finally:
            session.adapter._runner = runner


def test_a_force_made_inside_a_paused_scan_shows_from_the_next_scan(session: _Session):
    session.next_to_rung(2)
    runner = session.adapter._runner
    assert runner is not None

    # PLC.force() keeps the paused scan.  The scan holds no force, and its rung 1 wrote 5.
    runner.force("Level", 9)

    assert session.variables(session.adapter.FORCES_SCOPE_REF) == {}
    assert session.variables(session.adapter.TAGS_SCOPE_REF)["Level"] == "5"

    session.next_to_rung(0)

    assert session.variables(session.adapter.FORCES_SCOPE_REF) == {"Level": "9"}
    assert session.variables(session.adapter.TAGS_SCOPE_REF)["Level"] == "9"


def test_seek_answers_with_the_forces_that_the_scan_held(session: _Session):
    session.request("evaluate", {"expression": "step"})  # commits scan 1, with no force
    session.request("evaluate", {"expression": "force Button true"})
    session.request("evaluate", {"expression": "step"})  # scan 2
    session.request("evaluate", {"expression": "step"})  # scan 3
    session.request("evaluate", {"expression": "unforce Button"})
    session.request("evaluate", {"expression": "force Level 7"})
    session.request("evaluate", {"expression": "step"})  # scan 4
    session.request("evaluate", {"expression": "force Light false"})  # no scan held it yet

    held = {}
    for scan_id in range(5):
        response, _ = session.request("pyrungSeek", {"scanId": scan_id})
        assert response["success"], response
        held[scan_id] = response["body"]["forces"]

    assert held == {
        0: {},
        1: {},
        2: {"Button": True},
        3: {"Button": True},
        4: {"Level": 7},
    }
    response, _ = session.request("pyrungSeek", {"scanId": 2})
    assert response["body"]["tags"]["Light"] == "True"
    response, _ = session.request("pyrungListForces")
    assert response["body"]["forces"] == {"Level": 7, "Light": False}


def test_seek_after_a_fork_reads_the_forces_from_the_parent_scans(session: _Session):
    session.request("evaluate", {"expression": "force Button true"})
    for _ in range(3):
        session.request("evaluate", {"expression": "step"})  # scans 1..3 hold the force
    session.request("evaluate", {"expression": "clear_forces"})
    session.request("evaluate", {"expression": "step"})  # scan 4

    response, _ = session.request("pyrungForkAt", {"scanId": 3})
    assert response["success"], response
    session.request("evaluate", {"expression": "force Level 2"})
    session.request("evaluate", {"expression": "step"})  # scan 4 of the fork

    response, _ = session.request("pyrungSeek", {"scanId": 2})
    assert response["body"]["forces"] == {"Button": True}
    response, _ = session.request("pyrungSeek", {"scanId": 4})
    assert response["body"]["forces"] == {"Level": 2}


def test_seek_in_a_fork_that_changes_no_force(session: _Session):
    session.request("evaluate", {"expression": "force Level 9"})
    for _ in range(3):
        session.request("evaluate", {"expression": "step"})  # scans 1..3 hold the force

    # The fork starts with no force and sets none.
    response, _ = session.request("pyrungForkAt", {"scanId": 2})
    assert response["success"], response
    session.request("evaluate", {"expression": "step"})  # scan 3 of the fork
    session.request("evaluate", {"expression": "step"})  # scan 4 of the fork

    response, _ = session.request("pyrungSeek", {"scanId": 2})
    assert response["body"]["forces"] == {"Level": 9}
    assert response["body"]["tags"]["Level"] == "9"
    response, _ = session.request("pyrungSeek", {"scanId": 4})
    assert response["body"]["forces"] == {}
    assert response["body"]["tags"]["Level"] == "5"
