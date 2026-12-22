"""The debugger's commands end at the scan in which a rung puts the PLC in STOP.

The program turns SC50 on in scan 50, and the PLC is in STOP at the end of scan 51.  The
next command that runs scans restarts the PLC.  A recording of such a session has to replay
the same scans.
"""

from __future__ import annotations

import io
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap import execution_flow
from pyrung.dap.capture import CaptureBuffer
from pyrung.dap.live import send_command
from pyrung.dap.modbus import SessionDataProvider
from pyrung.dap.recording import ReplayFailed, replay_recording
from tests.dap.test_recording_waits import _commands, _drain, _lines, _Session

STOP_SCAN = 51

_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Int, PLC, Program, copy, math, out, rung, system

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

count = Int("Count", retentive=False)
total = Int("Total", retentive=True)
level = Int("Level")
latched = Int("Latched")

with Program(strict=False) as prog:
    with rung():
        math(count + 1, count)
        math(total + 1, total)
    with rung():
        copy(level, latched)
    with rung(count == 50):
        out(system.sys.cmd_mode_stop)

mapping = TagMap({count: ds[1], total: ds[2], level: ds[3], latched: ds[4]})
runner = PLC(prog, dt=0.010)
"""

#: SC50 is on from the first scan, so each start of the PLC runs two scans.
_STOPS_AT_ONCE = """\
from pyrung.core import Int, PLC, Program, math, out, rung, system

total = Int("Total", retentive=True)

with Program(strict=False) as prog:
    with rung():
        math(total + 1, total)
        out(system.sys.cmd_mode_stop)

runner = PLC(prog, dt=0.010)
"""

_NO_RUNGS = """\
from pyrung.core import PLC, Program

with Program(strict=False) as prog:
    pass

runner = PLC(prog, dt=0.010)
"""

_HARNESS = """\
from pyrung.core import Bool, Int, PLC, Program, math, out, rung, system
from pyrung.core.physical import Physical

motor = Bool("Motor")
aux = Bool("Aux", physical=Physical("Aux", on_delay="20ms", off_delay="10ms"), link="Motor")
running = Bool("Running")
count = Int("Count", retentive=False)

with Program(strict=False) as prog:
    with rung():
        out(motor)
        math(count + 1, count)
    with rung(aux):
        out(running)
    with rung(count == 9):
        out(system.sys.cmd_mode_stop)

runner = PLC(prog, dt=0.010)
"""


Scan = tuple[int, float, str, dict[str, Any], dict[str, Any]]


@pytest.fixture
def committed(monkeypatch: pytest.MonkeyPatch) -> dict[int, list[Scan]]:
    """Return a dict that collects every scan that each adapter commits, by the adapter's id.

    A restart drops the PLC's history, so the history alone cannot show the scans before it.
    """
    scans: dict[int, list[Scan]] = {}
    note_commit = execution_flow._note_commit_locked

    def spy(adapter: Any, runner: Any, before: Any) -> None:
        state = runner.current_state
        if state is not before:
            scans.setdefault(id(adapter), []).append(
                (
                    state.scan_id,
                    state.timestamp,
                    runner.mode,
                    dict(state.tags),
                    dict(runner.forces),
                )
            )
        note_commit(adapter, runner, before)

    monkeypatch.setattr(execution_flow, "_note_commit_locked", spy)
    return scans


@pytest.fixture
def session(tmp_path: Path) -> Any:
    opened = _Session(tmp_path, _PROGRAM)
    yield opened
    opened.close()


def _messages(session: _Session, command: str, **arguments: Any) -> list[dict[str, Any]]:
    """Send a request and return every message that it caused, the worker's included."""
    session.adapter.handle_request(
        {"seq": 1, "type": "request", "command": command, "arguments": arguments}
    )
    return _finish(session)


def _finish(session: _Session) -> list[dict[str, Any]]:
    """Wait for the continue worker to end by itself, and return the messages sent."""
    thread = session.adapter._continue_thread
    if thread is not None:
        thread.join(timeout=20.0)
        assert not thread.is_alive(), "Continue went on"
    session.adapter._drain_internal_events()
    return _drain(session.out)


def _events(messages: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [m["body"] for m in messages if m.get("type") == "event" and m.get("event") == name]


def _free_run(session: _Session) -> None:
    """Press Continue and wait until the PLC stops itself."""
    messages = _messages(session, "continue")
    assert len(_events(messages, "stopped")) == 1
    assert session.runner.mode == "stop"


def _break_on_the_first_rung(session: _Session, condition: str) -> None:
    text = session.script.read_text(encoding="utf-8").splitlines()
    session.ok(
        "setBreakpoints",
        {
            "source": {"path": str(session.script)},
            "breakpoints": [{"line": text.index("    with rung():") + 1, "condition": condition}],
        },
    )


def _assert_in_stop(session: _Session, scan_id: int = STOP_SCAN) -> None:
    assert session.runner.mode == "stop"
    assert session.scan_id == scan_id
    assert session.adapter._scan_gen is None
    assert session.adapter._current_scan_id is None


# ---------------------------------------------------------------------------
# Typed commands
# ---------------------------------------------------------------------------


class TestConsole:
    @pytest.mark.parametrize(
        ("line", "reply"),
        [
            ("run 200", "Ran 51 scan(s), now at scan 51 (PLC in STOP)"),
            ("step 200", "Stepped 51 scan(s), now at scan 51 (PLC in STOP)"),
            ("run 2 s", "Ran 51 scan(s) (0.510s elapsed) (PLC in STOP)"),
        ],
    )
    def test_a_run_ends_in_stop_and_the_next_one_restarts(
        self, session: _Session, line: str, reply: str
    ):
        for runs in (1, 2, 3):
            assert session.say(line) == reply
            _assert_in_stop(session)
            tags = session.runner.current_state.tags
            assert (tags["Count"], tags["Total"]) == (51, 51 * runs)

    def test_a_run_that_ends_before_the_stop_names_no_stop(self, session: _Session):
        assert session.say("run 50") == "Ran 50 scan(s), now at scan 50"
        assert session.runner.mode == "run"
        assert session.say("step") == "Stepped 1 scan(s), now at scan 51 (PLC in STOP)"
        assert session.say("step") == "Stepped 1 scan(s), now at scan 1"

    def test_a_run_for_a_time_counts_from_the_restart(self, session: _Session):
        session.say("run 200")
        assert session.say("run 100ms") == "Ran 10 scan(s) (0.100s elapsed)"

    def test_run_until_fails_when_the_stop_comes_first(self, session: _Session):
        # The second wait starts and ends at scan 51.  The client must hear of its scans too.
        for _ in range(2):
            messages = _messages(
                session,
                "evaluate",
                expression="run until Count == 60 within 200",
                context="repl",
            )
            response = next(m for m in messages if m["type"] == "response")
            assert response["success"] is False
            assert response["message"] == (
                "run until: Count == 60 still false when the PLC entered STOP, "
                "after 51 scan(s) (0.510s)"
            )
            assert _events(messages, "stopped")[0]["description"] == "PLC in STOP"
            _assert_in_stop(session)

    @pytest.mark.parametrize("limit", ["200", "51", "2 s"])
    def test_run_until_succeeds_at_the_scan_that_enters_stop(self, session: _Session, limit: str):
        reply = session.say(f"run until Count == 51 within {limit}")
        assert reply == (
            "Ran 51 scan(s) (0.510s elapsed), now at scan 51, Count == 51 is true (PLC in STOP)"
        )
        _assert_in_stop(session)

    def test_run_until_restarts_the_plc_and_counts_its_time_from_there(self, session: _Session):
        session.say("run 200")
        reply = session.say("run until Count == 20 within 210ms")
        assert reply.startswith("Ran 20 scan(s) (0.200s elapsed), now at scan 20")

    def test_a_breakpoint_on_the_first_rung_does_not_restart_the_plc(self, session: _Session):
        _break_on_the_first_rung(session, "Count == 51")
        assert session.say("run 200") == "Ran 51 scan(s), now at scan 51 (PLC in STOP)"
        _assert_in_stop(session)

    def test_a_breakpoint_in_run_still_ends_the_command(self, session: _Session):
        _break_on_the_first_rung(session, "Count == 5")
        assert session.say("run 200") == "Ran 5 scan(s), now at scan 6 (breakpoint)"

    def test_a_program_that_stops_in_its_first_scans(self, tmp_path: Path):
        session = _Session(tmp_path, _STOPS_AT_ONCE)
        for _ in range(3):
            assert session.say("run 10") == "Ran 2 scan(s), now at scan 2 (PLC in STOP)"
        session.runner.patch({"sys.cmd_mode_stop": True})  # A restart drops this patch.
        assert session.say("step") == "Stepped 1 scan(s), now at scan 1"
        session.runner.patch({"sys.cmd_mode_stop": True})
        assert session.say("run 10") == "Ran 1 scan(s), now at scan 2 (PLC in STOP)"
        session.close()

    def test_a_program_with_no_rungs(self, tmp_path: Path):
        session = _Session(tmp_path, _NO_RUNGS)
        session.runner.patch({"sys.cmd_mode_stop": True})
        reply = session.say("run 10")
        scans = session.scan_id
        assert reply == f"Ran {scans} scan(s), now at scan {scans} (PLC in STOP)"
        assert scans < 10
        assert session.say("run 3") == "Ran 3 scan(s), now at scan 3"
        session.runner.patch({"sys.cmd_mode_stop": True})
        _free_run(session)
        session.close()


# ---------------------------------------------------------------------------
# The step buttons
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("button", ["next", "stepIn", "stepOut"])
def test_a_step_button_ends_between_scans_in_stop(session: _Session, button: str):
    session.say("run 50")
    for _ in range(50):
        messages = _messages(session, button)
        stopped = _events(messages, "stopped")
        assert len(stopped) == 1
        if session.runner.mode == "stop":
            break
        assert "description" not in stopped[0]
    _assert_in_stop(session)
    assert stopped[0] == {
        "reason": "step",
        "threadId": 1,
        "allThreadsStopped": True,
        "description": "PLC in STOP",
    }
    trace = _events(messages, "pyrungTrace")[-1]
    assert trace["scanId"] == STOP_SCAN
    assert trace["regions"]

    session.ok(button)
    assert session.runner.mode == "run"
    assert session.adapter._current_scan_id == 1


# ---------------------------------------------------------------------------
# Continue
# ---------------------------------------------------------------------------


class TestContinue:
    def test_continue_ends_in_stop_and_the_next_one_restarts(self, session: _Session):
        for runs in (1, 2):
            messages = _messages(session, "continue")
            _assert_in_stop(session)
            assert session.runner.current_state.tags["Total"] == 51 * runs
            assert _events(messages, "stopped") == [
                {
                    "reason": "pause",
                    "threadId": 1,
                    "allThreadsStopped": True,
                    "description": "PLC in STOP",
                }
            ]
            frames = [
                frame
                for frame in _events(messages, "pyrungScanFrame")
                if frame["source"] == execution_flow.WORKER_SOURCE
            ]
            assert (frames[-1]["mode"], frames[-1]["running"]) == ("stop", False)
            assert frames[-1]["scanId"] == STOP_SCAN
            assert "Count" in {change["tag"] for change in frames[-1]["changes"]}
            # No frame may say that a PLC in STOP is running.
            assert all(frame["mode"] == "run" for frame in frames if frame["running"])
            assert session.adapter._worker_phase == execution_flow.IDLE

    def test_a_data_breakpoint_in_the_same_scan_keeps_its_reason(self, session: _Session):
        session.say("monitor Count")
        session.ok(
            "setDataBreakpoints",
            {"breakpoints": [{"dataId": "tag:Count", "condition": "Count == 51"}]},
        )
        (stopped,) = _events(_messages(session, "continue"), "stopped")
        assert (stopped["reason"], stopped["description"]) == ("data breakpoint", "PLC in STOP")
        _assert_in_stop(session)

    def test_a_breakpoint_on_the_first_rung_does_not_restart_the_plc(self, session: _Session):
        _break_on_the_first_rung(session, "Count == 51")
        (stopped,) = _events(_messages(session, "continue"), "stopped")
        assert stopped["reason"] == "pause"
        _assert_in_stop(session)

    def test_continue_from_a_paused_scan_ends_in_stop(self, session: _Session):
        session.say("run 50")
        session.ok("next")
        _free_run(session)
        _assert_in_stop(session)

    def test_a_console_line_after_continue_finds_the_plc_in_stop(self, session: _Session):
        _free_run(session)
        assert session.say("mode") == "Mode: STOP"
        assert session.say("mode run") == "Mode: RUN"
        assert session.scan_id == 0

    def test_a_live_client(self, tmp_path: Path):
        session = _Session(tmp_path, _PROGRAM)
        session.ok("launch", {"program": str(session.script), "session": "rungstop"})
        session.ok("configurationDone")
        assert send_command("rungstop", "continue") == (True, "Continuing")
        (stopped,) = _events(_finish(session), "stopped")
        assert stopped["description"] == "PLC in STOP"
        assert send_command("rungstop", "mode") == (True, "Mode: STOP")
        ok, text = send_command("rungstop", "run 200")
        assert ok
        assert text == "Ran 51 scan(s), now at scan 51 (PLC in STOP)"
        session.close()


# ---------------------------------------------------------------------------
# Recordings
# ---------------------------------------------------------------------------


def _record(
    folder: Path,
    drive: Callable[[_Session], None],
    program: str = _PROGRAM,
    before: Callable[[_Session], None] | None = None,
) -> tuple[Path, _Session]:
    recorded = _Session(folder, program)
    if before is not None:
        before(recorded)
    recorded.say("record session")
    drive(recorded)
    recorded.say("record save")
    return recorded.script.parent / "session.rec", recorded


def _assert_replays(
    tmp_path: Path,
    committed: dict[int, list[Scan]],
    drive: Callable[[_Session], None],
    program: str = _PROGRAM,
    *,
    harness: str = "current",
) -> list[str]:
    """Record *drive*, replay it on a fresh session, and compare every scan of the two.

    Return the recording's commands.
    """
    path, recorded = _record(tmp_path / "recorded", drive, program)
    replayed = _Session(tmp_path / "replayed", program)
    reply = replayed.say(f"replay {path} --harness {harness}")
    commands = _commands(path.read_text(encoding="utf-8"))
    assert "left" not in reply
    theirs, ours = committed[id(recorded.adapter)], committed[id(replayed.adapter)]
    assert [scan[:3] for scan in ours] == [scan[:3] for scan in theirs], commands
    if harness == "current":
        assert ours == theirs, commands
        assert replayed.runner.mode == recorded.runner.mode
        assert dict(replayed.runner.forces) == dict(recorded.runner.forces)
        assert dict(replayed.runner.pending_patches) == dict(recorded.runner.pending_patches)
    recorded.close()
    replayed.close()
    return commands


class TestRecordings:
    def test_typed_commands_stay_as_typed(self, tmp_path: Path, committed: dict[int, list[Scan]]):
        lines = [
            "run 200",
            "run 2 s",
            "step 200",
            "patch Level 4",
            "run 7",
            "patch Level 5",
            "run until Count == 51 within 100",
            "run 1",
        ]

        def drive(session: _Session) -> None:
            for line in lines:
                session.say(line)

        assert _assert_replays(tmp_path, committed, drive) == lines

    def test_continue_through_several_stops(self, tmp_path: Path, committed: dict[int, list[Scan]]):
        def drive(session: _Session) -> None:
            _free_run(session)
            _free_run(session)
            session.say("patch Level 3")
            session.say("step 5")
            session.say("patch Level 6")
            _free_run(session)
            _free_run(session)

        commands = _assert_replays(tmp_path, committed, drive)
        assert commands == [
            "run 51",
            "run 51",
            "patch Level 3",
            "step 5",
            "patch Level 6",
            "run 46",
            "run 51",
        ]

    def test_the_step_buttons_through_a_stop(
        self, tmp_path: Path, committed: dict[int, list[Scan]]
    ):
        def drive(session: _Session) -> None:
            session.say("run 49")
            for _ in range(12):
                session.ok("next")
            assert session.adapter._session.scans_committed > STOP_SCAN

        commands = _assert_replays(tmp_path, committed, drive)
        assert commands[:2] == ["run 49", "run 2"]
        assert len(commands) == 3

    def test_a_change_in_the_first_scan_after_the_restart(
        self, tmp_path: Path, committed: dict[int, list[Scan]]
    ):
        # The restart drops the force and the patch made in STOP.  The ones made in the
        # paused first scan stay, so the replay has to restart the PLC before them.
        def drive(session: _Session) -> None:
            session.say("run 200")
            session.say("force Level 8")
            session.ok("next")
            assert dict(session.runner.forces) == {}
            session.say("patch Level 9")
            session.say("step 2")
            assert session.runner.current_state.tags["Latched"] == 9
            session.say("run 200")
            session.ok("next")
            session.say("force Level 7")
            session.say("step 3")
            assert session.runner.current_state.tags["Latched"] == 7

        assert _assert_replays(tmp_path, committed, drive) == [
            "run 200",
            "force Level 8",
            "mode run",
            "patch Level 9",
            "step 2",
            "run 200",
            "mode run",
            "force Level 7",
            "step 3",
        ]

    @pytest.mark.parametrize(
        "last", [["run 200"], ["run 200", "patch Level 4", "step 3", "mode stop"]]
    )
    def test_a_recording_that_ends_in_the_first_scan_after_a_restart(
        self, tmp_path: Path, committed: dict[int, list[Scan]], last: list[str]
    ):
        def drive(session: _Session) -> None:
            for line in last:
                session.say(line)
            session.ok("next")

        assert _assert_replays(tmp_path, committed, drive) == [*last, "mode run"]

    def test_a_recording_of_continue_that_ends_after_a_restart(
        self, tmp_path: Path, committed: dict[int, list[Scan]]
    ):
        def drive(session: _Session) -> None:
            _free_run(session)
            session.ok("next")

        assert _assert_replays(tmp_path, committed, drive) == ["run 51", "mode run"]

    def test_a_wait_in_the_first_scan_after_the_restart(
        self, tmp_path: Path, committed: dict[int, list[Scan]]
    ):
        # In STOP, Count is 51, and the wait would run no scan.
        def drive(session: _Session) -> None:
            session.say("run 200")
            session.ok("next")
            session.say("run until Count == 51 within 100")

        assert _assert_replays(tmp_path, committed, drive) == [
            "run 200",
            "mode run",
            "run until Count == 51 within 100",
        ]

    def test_mode_stop_in_the_first_scan_after_the_restart(
        self, tmp_path: Path, committed: dict[int, list[Scan]]
    ):
        def drive(session: _Session) -> None:
            session.say("run 200")
            session.ok("next")
            session.say("mode stop")
            session.ok("next")
            session.say("patch Level 2")
            session.say("step")

        assert _assert_replays(tmp_path, committed, drive) == [
            "run 200",
            "mode run",
            "mode stop",
            "mode run",
            "patch Level 2",
            "step",
        ]

    def test_mode_commands_after_the_stop(self, tmp_path: Path, committed: dict[int, list[Scan]]):
        def drive(session: _Session) -> None:
            _free_run(session)
            session.say("mode stop")
            session.say('mode run {"patches": {"Level": 5}}')
            session.say("step 2")
            session.say("mode stop")
            session.say("run 200")

        assert _assert_replays(tmp_path, committed, drive) == [
            "run 51",
            "mode stop",
            'mode run {"patches": {"Level": 5}}',
            "step 2",
            "mode stop",
            "run 200",
        ]

    def test_modbus_writes_around_the_stop(
        self, tmp_path: Path, committed: dict[int, list[Scan]], monkeypatch: pytest.MonkeyPatch
    ):
        def write_while_running(session: _Session, value: int) -> None:
            with monkeypatch.context() as patched:
                patched.setattr(session.adapter, "_executor_running_locked", lambda: True)
                SessionDataProvider(session.adapter).write("DS3", value)

        def drive(session: _Session) -> None:
            session.say("run 50")
            session.ok("next")
            write_while_running(session, 11)  # Waits for the scan that the restart drops.
            _free_run(session)
            session.ok("next")
            write_while_running(session, 12)  # Waits for scan 2 of the new run.
            session.say("run 5")
            session.say("run 200")
            session.ok("next")
            write_while_running(session, 13)
            session.say("force Count 3")  # Restarts scan 1, which then takes the write.
            session.say("step 2")

        assert _assert_replays(tmp_path, committed, drive) == [
            "run 50",
            "run 1",
            "modbus: patch Level 11",
            "run 1",
            "modbus: patch Level 12",
            "run 4",
            "run 200",
            "mode run",
            "modbus: patch Level 13",
            "force Count 3",
            "step 2",
        ]

    def test_a_failed_wait_replays_its_scans(
        self, tmp_path: Path, committed: dict[int, list[Scan]]
    ):
        def drive(session: _Session) -> None:
            response = session.request(
                "evaluate", {"expression": "run until Count == 60 within 100", "context": "repl"}
            )
            assert response["success"] is False
            session.say("run 3")

        assert _assert_replays(tmp_path, committed, drive) == ["run 51", "run 3"]

    def test_a_realtime_session_replays_each_scan_time(
        self, tmp_path: Path, committed: dict[int, list[Scan]]
    ):
        def drive(session: _Session) -> None:
            _free_run(session)
            session.say("run 1 s")  # The clock decides how many scans this runs.
            session.say("step 4")

        program = _PROGRAM.replace("dt=0.010", "realtime=True")
        commands = _assert_replays(tmp_path, committed, drive, program)
        runs = [line for line in commands if not line.startswith("scan_times")]
        assert runs == ["run 51", "run 51", "step 4"]

    def test_typed_scan_times_across_a_stop(self, tmp_path: Path, committed: dict[int, list[Scan]]):
        def drive(session: _Session) -> None:
            session.say("run 49")
            session.say("scan_times 0.5 0.25 0.125 0.75")
            _free_run(session)
            session.say("step 3")

        assert _assert_replays(tmp_path, committed, drive) == [
            "run 49",
            "scan_times 0.5 0.25",
            "run 2",
            "scan_times 0.125 0.75 0.01",
            "step 3",
        ]

    @pytest.mark.parametrize("harness", ["current", "recorded"])
    def test_harness_inputs_across_a_stop(
        self, tmp_path: Path, committed: dict[int, list[Scan]], harness: str
    ):
        def drive(session: _Session) -> None:
            _free_run(session)
            session.say("run 200")
            session.say("step 6")

        _assert_replays(tmp_path, committed, drive, _HARNESS, harness=harness)

    def test_a_program_that_stops_in_its_first_scans(
        self, tmp_path: Path, committed: dict[int, list[Scan]]
    ):
        def drive(session: _Session) -> None:
            for _ in range(3):
                _free_run(session)
            for _ in range(5):
                session.ok("next")

        commands = _assert_replays(tmp_path, committed, drive, _STOPS_AT_ONCE)
        assert commands[:3] == ["run 2", "run 2", "run 2"]

    @pytest.mark.parametrize("scans", [50, 51])
    def test_a_recording_that_starts_at_the_stop(
        self, tmp_path: Path, committed: dict[int, list[Scan]], scans: int
    ):
        # After scan 50, SC50 is on and the PLC is still in RUN.  After scan 51 it is in STOP.
        def before(session: _Session) -> None:
            session.say(f"run {scans}")
            committed.clear()

        path, recorded = _record(
            tmp_path / "recorded",
            lambda session: [session.say(line) for line in ("run 200", "run 3")] and None,
            before=before,
        )
        replayed = _Session(tmp_path / "replayed", _PROGRAM)
        replayed.say(f"replay {path}")
        theirs, ours = committed[id(recorded.adapter)], committed[id(replayed.adapter)]
        # The scan ids before the first restart count from the recording's start.
        assert [(mode, tags["Total"]) for _id, _time, mode, tags, _forces in ours] == [
            (mode, tags["Total"]) for _id, _time, mode, tags, _forces in theirs
        ]
        recorded.close()
        replayed.close()

    def test_a_recording_replayed_as_a_test(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            _free_run(session)
            session.say("assert Count == 51")
            session.say("step 2")
            session.say("assert Total == 53")

        path, recorded = _record(tmp_path, drive)
        recorded.close()
        assert replay_recording(path).startswith("Replayed 6/6")

        # The program stops itself before the wait's condition holds, so the test must fail.
        text = path.read_text(encoding="utf-8")
        path.write_text(
            text.replace("run 51", "run until Count == 60 within 100"), encoding="utf-8"
        )
        with pytest.raises(ReplayFailed, match="still false when the PLC entered STOP"):
            replay_recording(path)

    def test_the_stop_event_after_a_replay_shows_the_mode_it_ends_in(self, tmp_path: Path):
        session = _Session(tmp_path, _PROGRAM)
        path = tmp_path / "typed.rec"
        for lines, description in (("run 200\n", "PLC in STOP"), ("run 200\nmode run\n", None)):
            path.write_text(lines, encoding="utf-8")
            messages = _messages(
                session, "evaluate", expression=f"replay {path.name}", context="repl"
            )
            (stopped,) = _events(messages, "stopped")
            assert stopped.get("description") == description
        session.close()


def test_the_transcript_splits_the_scans_at_each_stop():
    buffer = CaptureBuffer()
    buffer.start("act", scan_id=0, timestamp=0.0, scans=10)
    for scans in (15, 22, 30):
        buffer.plc_stopped(scans)
        buffer.plc_restarted(scans)
    buffer.append("patch A 1", 0, 0.0, scans=30)
    buffer.append("patch A 2", 0, 0.0, scans=30)
    buffer.append("patch A 3", 0, 0.0, scans=31)
    transcript, _entries = buffer.stop(33)
    assert _lines(transcript) == [
        "run 5",
        "run 7",
        "run 8",
        "mode run",
        "patch A 1",
        "patch A 2",
        "run 1",
        "patch A 3",
        "run 2",
    ]


def test_an_adapter_with_no_program_is_not_in_stop():
    from pyrung.dap.adapter import DAPAdapter

    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=io.BytesIO())
    assert execution_flow.in_stop(adapter) is False
