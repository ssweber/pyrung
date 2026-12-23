"""A recording replays the session it recorded, scan for scan.

Each test records a session that advances and changes the PLC in one way, saves it, and
replays the file on a fresh session of the same program.  The replay must store the same
tag values at every scan as the recorded session did.
"""

from __future__ import annotations

import io
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.adapter import DAPAdapter
from pyrung.dap.capture import CaptureBuffer
from pyrung.dap.console import format_literal
from pyrung.dap.modbus import SessionDataProvider
from pyrung.dap.protocol import read_message
from pyrung.dap.recording import replay_recording

_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Int, PLC, Program, rung, latch, reset, math, copy

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

start = Bool("Start")
stop = Bool("Stop")
running = Bool("Running")
count = Int("Count")
level = Int("Level")
latched = Int("Latched")
unused = Int("Unused")

with Program(strict=False) as prog:
    with rung(start):
        latch(running)
    with rung(stop):
        reset(running)
    with rung(running):
        math(count + 1, count)
    with rung():
        copy(level, latched)

mapping = TagMap(
    {
        start: c[1],
        stop: c[2],
        running: y[1],
        count: ds[1],
        level: ds[2],
        latched: ds[3],
        unused: ds[4],
    }
)
runner = PLC(prog, dt=0.010)
"""

_LINKS_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Int, PLC, Program, rung, out, math
from pyrung.core.physical import Physical

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

cmd = Bool("Cmd")
motor = Bool("Motor")
aux = Bool("Aux", physical=Physical("Aux", on_delay="20ms", off_delay="10ms"), link="Motor")
spare = Bool("Spare")
running = Bool("Running")
lamp = Bool("Lamp")
ticks = Int("Ticks")

with Program(strict=False) as prog:
    with rung(cmd):
        out(motor)
    with rung(aux):
        out(running)
    with rung(spare):
        out(lamp)
    with rung(running):
        math(ticks + 1, ticks)

mapping = TagMap({cmd: x[1], motor: y[1], aux: x[2], spare: x[3], running: y[2], lamp: y[3]})
runner = PLC(prog, dt=0.010)
"""

_REALTIME_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Int, PLC, Program, Timer, rung, latch, copy, on_delay

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

start = Bool("Start")
running = Bool("Running")
level = Int("Level")
latched = Int("Latched")
ton = Timer("Ton")

with Program(strict=False) as prog:
    with rung(start):
        latch(running)
    with rung(running):
        # Long enough that three scans paced by time.sleep(0.002) leave it running.  A
        # Windows sleep can last 16 ms.
        on_delay(ton, preset=100)
    with rung():
        copy(level, latched)

mapping = TagMap({start: c[1], running: y[1], level: ds[2], latched: ds[3]})
runner = PLC(prog, realtime=True)
"""

_CLOCK_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Int, PLC, Program, rung, copy, system

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

sec = Int("Sec")
minute = Int("Minute")

with Program(strict=False) as prog:
    with rung():
        copy(system.rtc.second, sec)
        copy(system.rtc.minute, minute)

mapping = TagMap({sec: ds[1], minute: ds[2]})
runner = PLC(prog, SCAN_TIME)
"""

_RAISING_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Int, PLC, Program, rung, math, system

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

bad = Bool("Bad")
count = Int("Count")

with Program(strict=False) as prog:
    with rung():
        math(count + 1, count)
    with rung(bad):
        math(count + 0, system.sys.scan_time_max_ms)  # read-only

mapping = TagMap({bad: c[1], count: ds[1]})
runner = PLC(prog, dt=0.010)
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _drain(stream: io.BytesIO) -> list[dict[str, Any]]:
    reader = io.BytesIO(stream.getvalue())
    messages: list[dict[str, Any]] = []
    while (message := read_message(reader)) is not None:
        messages.append(message)
    stream.seek(0)
    stream.truncate(0)
    return messages


class _Session:
    """One debug session on a program, driven the way a client drives it."""

    def __init__(self, folder: Path, program: str) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.out = io.BytesIO()
        self.adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=self.out)
        self.script = folder / "logic.py"
        self.script.write_text(program, encoding="utf-8")
        self.ok("launch", {"program": str(self.script), "session": None})
        self.ok("configurationDone")

    def request(self, command: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        self.adapter.handle_request(
            {"seq": 1, "type": "request", "command": command, "arguments": arguments or {}}
        )
        self.adapter._drain_internal_events()
        responses = [m for m in _drain(self.out) if m.get("type") == "response"]
        assert len(responses) == 1
        return responses[0]

    def ok(self, command: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self.request(command, arguments)
        assert response["success"], response
        return response.get("body") or {}

    def say(self, expression: str) -> str:
        return self.ok("evaluate", {"expression": expression, "context": "repl"})["result"]

    def step_scan(self) -> None:
        """Press Step Over until one more scan commits.

        Step Over records no console line, so a recording counts these scans as a wait.  The
        last press leaves the next scan open at its first rung.
        """
        target = self.scan_id + 1
        for _ in range(50):
            if self.scan_id >= target:
                return
            self.ok("next")
        raise AssertionError("Step Over never finished the scan")

    @property
    def runner(self) -> Any:
        runner = self.adapter._runner
        assert runner is not None
        return runner

    @property
    def scan_id(self) -> int:
        return self.runner.current_state.scan_id

    def free_run(self, scans: int) -> None:
        """Continue until *scans* more scans commit, then pause."""
        self.free_run_until(lambda: True, scans)

    def free_run_until(self, during: Callable[[], object], scans: int) -> None:
        """Continue, call *during* once a few scans have run, and pause after *scans* scans."""
        target = self.scan_id + scans
        self.ok("continue")
        _wait(lambda: self.scan_id >= target // 2)
        during()
        _wait(lambda: self.scan_id >= target)
        self.pause()

    def pause(self) -> None:
        thread = self.adapter._continue_thread
        self.ok("pause")
        if thread is not None:
            thread.join(timeout=5.0)
            assert not thread.is_alive()
        self.adapter._drain_internal_events()
        _drain(self.out)

    def history(self) -> list[tuple[float, dict[str, Any]]]:
        """Return each committed scan's timestamp and tags, from the first scan history holds."""
        history = self.runner.history
        return [
            (history.at(scan_id).timestamp, dict(history.at(scan_id).tags))
            for scan_id in range(history.oldest_scan_id, history.newest_scan_id + 1)
        ]

    def close(self) -> None:
        if self.adapter._continue_thread is not None:
            self.pause()
        self.request("disconnect")


def _wait(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.001)


def _record_and_replay(
    tmp_path: Path, drive: Callable[[_Session], None], program: str = _PROGRAM
) -> tuple[str, _Session, _Session]:
    """Record *drive* on one session, then replay the saved file on a fresh one.

    Return the recording's text, the recorded session and the replaying session.  Both
    sessions are still open.
    """
    recorded = _Session(tmp_path / "recorded", program)
    recorded.say("record session")
    drive(recorded)
    recorded.say("record save")
    path = recorded.script.parent / "session.rec"
    text = path.read_text(encoding="utf-8")

    replayed = _Session(tmp_path / "replayed", program)
    result = replayed.say(f"replay {path}")
    assert result.startswith("Replayed"), result
    return text, recorded, replayed


def _assert_same_scans(recorded: _Session, replayed: _Session) -> None:
    assert replayed.scan_id == recorded.scan_id
    assert replayed.history() == recorded.history()
    assert dict(replayed.runner.forces) == dict(recorded.runner.forces)
    assert dict(replayed.runner.pending_patches) == dict(recorded.runner.pending_patches)


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line and not line.startswith("#")]


def _commands(text: str) -> list[str]:
    """Return the recording's commands after the two lines that every recording starts with.

    Each session here starts in RUN with no forces.
    """
    commands = _lines(text)
    assert commands[:2] == ["mode run", "clear_forces"], commands
    return commands[2:]


# ---------------------------------------------------------------------------
# Every way a session advances
# ---------------------------------------------------------------------------


class TestWaits:
    def test_typed_steps_and_runs_stay_as_typed(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            session.say("patch Start true")
            session.say("run 20")
            session.say("patch Start false")
            session.say("step 3")
            session.say("run until Count == 30 within 100")
            session.say("run 50ms")
            session.say("patch Stop true")
            session.say("step")

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert _commands(text) == [
            "patch Start true",
            "run 20",
            "patch Start false",
            "step 3",
            "run until Count == 30 within 100",
            "run 50ms",
            "patch Stop true",
            "step",
        ]
        assert recorded.runner.current_state.tags["Count"] == 35
        _assert_same_scans(recorded, replayed)

    def test_vscode_step_buttons_replay_as_waits(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            session.ok("next")
            session.ok("next")
            session.say("patch Start true")
            session.ok("stepIn")
            session.step_scan()
            for _ in range(7):
                session.ok("next")
            session.ok("stepOut")
            session.say("patch Start false Level 4")
            session.step_scan()
            session.step_scan()
            session.ok("next")

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert any(line.startswith("run ") for line in _commands(text))
        assert recorded.scan_id > 3
        _assert_same_scans(recorded, replayed)

    def test_a_free_run_replays_the_scans_it_ran(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            session.say("patch Start true")
            session.free_run(40)
            session.say("patch Stop true")
            session.free_run(10)
            session.say("patch Stop false Level 7")
            session.ok("next")

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert _commands(text)[1].startswith("run ")
        _assert_same_scans(recorded, replayed)

    def test_changes_made_while_continue_runs_replay_at_their_scan(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            session.free_run_until(
                lambda: session.ok("evaluate", {"expression": "patch Start true"}), 60
            )
            session.free_run_until(lambda: session.say("patch Level 12"), 40)
            session.free_run_until(lambda: session.say("force Stop true"), 30)

        _text, recorded, replayed = _record_and_replay(tmp_path, drive)
        _assert_same_scans(recorded, replayed)

    def test_a_step_that_a_breakpoint_ends_early_replays_the_scans_it_ran(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            # ``step`` stops on a breakpoint at the first rung of a scan.
            line = (
                session.script.read_text(encoding="utf-8")
                .splitlines()
                .index("    with rung(start):")
            )
            session.ok(
                "setBreakpoints",
                {
                    "source": {"path": str(session.script)},
                    "breakpoints": [{"line": line + 1, "condition": "Count == 5"}],
                },
            )
            session.say("patch Start true")
            assert "(breakpoint)" in session.say("step 20")
            session.ok(
                "setBreakpoints", {"source": {"path": str(session.script)}, "breakpoints": []}
            )
            session.say("step 4")

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert "step 20" not in _commands(text)
        assert "step 4" in _commands(text)
        _assert_same_scans(recorded, replayed)

    def test_the_scans_after_the_last_command_replay(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            session.say("patch Start true")
            session.step_scan()
            session.step_scan()

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert _commands(text) == ["patch Start true", "run 2"]
        _assert_same_scans(recorded, replayed)

    def test_waits_count_scans_across_stop_and_run(self, tmp_path: Path):
        # Entering RUN restarts the scan number at 0, so the waits cannot come from it.
        def drive(session: _Session) -> None:
            session.say("patch Start true")
            session.step_scan()
            session.step_scan()
            session.ok("evaluate", {"expression": "mode stop"})
            session.say("step 5")
            session.ok("evaluate", {"expression": "mode stop"})
            session.ok("evaluate", {"expression": 'mode run {"patches": {"Start": true}}'})
            for _ in range(9):
                session.step_scan()
            session.say("patch Start false")

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert _commands(text) == [
            "patch Start true",
            "run 2",
            "mode stop",
            "step 5",
            "mode stop",
            'mode run {"patches": {"Start": true}}',
            "run 9",
            "patch Start false",
        ]
        _assert_same_scans(recorded, replayed)

    def test_a_step_that_raises_counts_no_scan(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            session.say("patch Bad true")
            for _ in range(2):
                response = session.request("evaluate", {"expression": "step", "context": "repl"})
                assert response["success"] is False
                assert "read-only system point" in response["message"]
            assert session.scan_id == 0
            session.say("patch Bad false")
            session.say("step 2")

        text, recorded, replayed = _record_and_replay(tmp_path, drive, _RAISING_PROGRAM)
        assert _commands(text) == ["patch Bad true", "patch Bad false", "step 2"]
        assert recorded.adapter._session.scans_committed == 2
        _assert_same_scans(recorded, replayed)

    def test_a_realtime_session_replays_each_scan_time(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            provider = SessionDataProvider(session.adapter)
            # The first scan's time counts from the launch, so the timer starts after it.
            session.step_scan()
            session.say("patch Start true")
            for _ in range(3):
                time.sleep(0.002)
                session.step_scan()
            result = session.say("run until Ton_Done within 5 s")
            assert "is true" in result
            assert not result.startswith("Ran 0 ")
            session.free_run_until(lambda: provider.write("DS2", 4), 30)
            time.sleep(0.002)
            session.say("step 2")

        text, recorded, replayed = _record_and_replay(tmp_path, drive, _REALTIME_PROGRAM)
        commands = _commands(text)
        # A typed run until stays as typed, because each scan replays the time it took.
        assert "run until Ton_Done within 5 s" in commands
        assert "modbus: patch Level 4" in commands
        times = [
            float(word)
            for line in commands
            if line.startswith("scan_times ")
            for word in line.split()[1:]
        ]
        assert len(times) == recorded.adapter._session.scans_committed
        assert len(set(times)) > 1
        history = recorded.history()
        assert history[-1][1]["Ton_Done"] is True
        assert history[-1][1]["Latched"] == 4
        _assert_same_scans(recorded, replayed)

        # Without the scan times, the scans take their times from the clock again.
        untimed = tmp_path / "untimed.rec"
        lines = (tmp_path / "recorded" / "session.rec").read_text(encoding="utf-8").splitlines()
        untimed.write_text(
            "\n".join(line for line in lines if not line.startswith("scan_times ")) + "\n",
            encoding="utf-8",
        )
        clocked = _Session(tmp_path / "clocked", _REALTIME_PROGRAM)
        clocked.say(f"replay {untimed}")
        assert clocked.history() != recorded.history()

    def test_a_realtime_run_for_a_time_replays_as_waits(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            session.say("patch Start true")
            session.say("run 5ms")

        text, recorded, replayed = _record_and_replay(tmp_path, drive, _REALTIME_PROGRAM)
        commands = _commands(text)
        assert "run 5ms" not in commands
        assert commands[1].startswith("scan_times ")
        _assert_same_scans(recorded, replayed)

    def test_scan_times_sets_how_long_the_next_scans_take(self, tmp_path: Path):
        session = _Session(tmp_path, _PROGRAM)
        session.say("step")
        session.say("scan_times 0.5 0.25")
        session.say("step 3")
        times = [timestamp for timestamp, _tags in session.history()]
        assert times == pytest.approx([0.0, 0.01, 0.51, 0.76, 0.77])
        response = session.request("evaluate", {"expression": "scan_times -1", "context": "repl"})
        assert response["success"] is False
        assert "'-1' is not a number of seconds" in response["message"]

    def test_a_replay_leaves_no_scan_times_behind(self, tmp_path: Path):
        path = tmp_path / "short.rec"
        path.write_text(
            "# action: short\n# program: session/logic.py\nscan_times 0.5 0.5 0.5\nstep 1\n",
            encoding="utf-8",
        )
        session = _Session(tmp_path / "session", _PROGRAM)
        session.say(f"replay {path}")
        session.say("step")
        times = [timestamp for timestamp, _tags in session.history()]
        assert times == pytest.approx([0.0, 0.5, 0.51])

    def test_typed_scan_times_at_a_fixed_scan_time_replay(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            session.say("patch Start true")
            session.say("scan_times 0.5 0.25")
            session.say("step 3")
            session.say("step 2")

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        # The scans after the typed times take the fixed scan time, so they need no line.
        assert _commands(text) == [
            "patch Start true",
            "scan_times 0.5 0.25 0.01",
            "step 3",
            "step 2",
        ]
        times = [timestamp for timestamp, _tags in recorded.history()]
        assert times == pytest.approx([0.0, 0.5, 0.75, 0.76, 0.77, 0.78])
        _assert_same_scans(recorded, replayed)

    @pytest.mark.parametrize("scan_time", ["dt=0.010", "realtime=True"])
    def test_the_clock_replays_as_recorded(self, tmp_path: Path, scan_time: str):
        program = _CLOCK_PROGRAM.replace("SCAN_TIME", scan_time)
        # The replay launches with today's clock, so it must take the recorded one.
        started = datetime(2026, 1, 2, 9, 59, 59, 955000)

        def drive(session: _Session) -> None:
            # Eight scans of at least 10 ms each take the clock past the minute.
            for _ in range(8):
                time.sleep(0.012)
                session.step_scan()

        recorded = _Session(tmp_path / "recorded", program)
        # A realtime first scan counts its time from the launch, so it runs before the clock is set.
        recorded.step_scan()
        recorded.runner.set_rtc(started)
        recorded.say("record session")
        drive(recorded)
        recorded.say("record save")
        path = recorded.script.parent / "session.rec"
        assert f"# rtc: {started.isoformat()}" in path.read_text(encoding="utf-8")
        replayed = _Session(tmp_path / "replayed", program)
        replayed.say(f"replay {path}")

        clock = [(tags["Minute"], tags["Sec"]) for _time, tags in recorded.history()[2:]]
        assert clock[0] == (59, 59)
        assert clock[-1] == (0, 0)
        # The replay never ran the scan before the recording.  That scan sets the scan time
        # tags, so the test compares the clock that each recorded scan read.
        assert [(tags["Minute"], tags["Sec"]) for _time, tags in replayed.history()[1:]] == clock

    def test_a_recording_with_no_clock_leaves_the_clock_alone(self, tmp_path: Path):
        session = _Session(tmp_path / "session", _CLOCK_PROGRAM.replace("SCAN_TIME", "dt=0.010"))
        started = datetime(2026, 1, 2, 9, 30, 15)
        session.runner.set_rtc(started)
        path = tmp_path / "old.rec"
        path.write_text("# action: old\nstep 1\n", encoding="utf-8")
        session.say(f"replay {path}")
        assert session.runner.current_state.tags["Sec"] == 15

    def test_a_clock_that_is_not_a_date_is_refused(self, tmp_path: Path):
        session = _Session(tmp_path / "session", _PROGRAM)
        path = tmp_path / "bad.rec"
        path.write_text("# action: bad\n# rtc: noon\nstep 1\n", encoding="utf-8")
        response = session.request("evaluate", {"expression": f"replay {path}", "context": "repl"})
        assert response["success"] is False
        assert "rtc must be a date and time" in response["message"]

    def test_a_recording_with_no_waits_replays_as_before(self, tmp_path: Path):
        typed = _Session(tmp_path / "typed", _PROGRAM)
        for command in ("patch Start true", "step 3", "patch Level 2", "run 4"):
            typed.say(command)
        path = tmp_path / "old.rec"
        path.write_text(
            "# action: old\n# program: typed/logic.py\n"
            "patch Start true\nstep 3\npatch Level 2\nrun 4\n",
            encoding="utf-8",
        )
        replayed = _Session(tmp_path / "replayed", _PROGRAM)
        assert replayed.say(f"replay {path}").startswith("Replayed 4/4")
        _assert_same_scans(typed, replayed)
        assert "Replayed 4/4" in replay_recording(path)


# ---------------------------------------------------------------------------
# Modbus writes
# ---------------------------------------------------------------------------


class TestModbusWrites:
    def test_a_write_while_paused_replays_at_its_scan(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            provider = SessionDataProvider(session.adapter)
            session.say("step 2")
            provider.write("C1", True)
            session.ok("next")
            provider.write("DS2", 9)
            session.step_scan()
            session.step_scan()
            provider.write("DS4", 3)
            provider.write("C1", False)
            session.say("step 2")

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert "modbus: patch Start true" in _commands(text)
        assert "modbus: patch Level 9" in _commands(text)
        # No rung uses Unused.  The console's patch would skip it, but the replay of a
        # Modbus write patches it as the write did.
        assert "modbus: patch Unused 3" in _commands(text)
        _assert_same_scans(recorded, replayed)
        assert replayed.runner.current_state.tags["Latched"] == 9

    def test_a_write_to_a_forced_tag_does_nothing_in_the_replay_either(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            provider = SessionDataProvider(session.adapter)
            session.say("force Level 5")
            session.say("step 2")
            provider.write("DS2", 9)
            session.say("step 2")
            session.say("unforce Level")
            session.say("step 1")

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert "modbus: patch Level 9" in _commands(text)
        assert [tags["Latched"] for _time, tags in recorded.history()][1:] == [5, 5, 5, 5, 5]
        _assert_same_scans(recorded, replayed)

    def test_a_write_while_continue_runs_replays_at_its_scan(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            provider = SessionDataProvider(session.adapter)
            session.say("patch Start true")
            session.free_run_until(lambda: provider.write("DS2", 21), 60)
            session.free_run_until(lambda: provider.write("C2", True), 40)

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert "modbus: patch Level 21" in _commands(text)
        _assert_same_scans(recorded, replayed)

    def test_a_write_waits_for_the_scan_after_the_one_in_progress(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        # While continue runs, the scan in progress has already read the patches.
        def drive(session: _Session) -> None:
            provider = SessionDataProvider(session.adapter)
            session.say("step 3")
            session.ok("next")
            with monkeypatch.context() as patched:
                patched.setattr(session.adapter, "_executor_running_locked", lambda: True)
                provider.write("DS2", 6)
            session.step_scan()
            assert session.runner.current_state.tags["Latched"] == 0
            session.step_scan()
            assert session.runner.current_state.tags["Latched"] == 6

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert _commands(text) == ["step 3", "run 1", "modbus: patch Level 6", "run 1"]
        _assert_same_scans(recorded, replayed)

    def test_a_write_moves_into_a_scan_that_restarts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        # A console patch restarts the scan in progress, and the restarted scan reads both.
        def drive(session: _Session) -> None:
            provider = SessionDataProvider(session.adapter)
            session.say("step 3")
            session.ok("next")
            with monkeypatch.context() as patched:
                patched.setattr(session.adapter, "_executor_running_locked", lambda: True)
                provider.write("DS2", 6)
            session.say("patch Start true")
            session.step_scan()
            assert session.runner.current_state.tags["Latched"] == 6

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert _commands(text) == [
            "step 3",
            "modbus: patch Level 6",
            "patch Start true",
            "run 1",
        ]
        _assert_same_scans(recorded, replayed)

    def test_a_typed_run_over_a_waiting_write_replays_as_waits(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        # A replay of "run 5" would apply the write before the run's first scan.
        def drive(session: _Session) -> None:
            provider = SessionDataProvider(session.adapter)
            session.say("step 3")
            session.ok("next")
            with monkeypatch.context() as patched:
                patched.setattr(session.adapter, "_executor_running_locked", lambda: True)
                provider.write("DS2", 6)
            session.say("run 5")

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert _commands(text) == ["step 3", "run 1", "modbus: patch Level 6", "run 4"]
        _assert_same_scans(recorded, replayed)

    def test_a_write_to_sc50_replays_as_stop(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            provider = SessionDataProvider(session.adapter)
            session.say("patch Start true")
            session.say("step 3")
            provider.write("SC50", True)
            assert session.runner.mode == "stop"
            session.say("step 3")

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert _commands(text) == ["patch Start true", "step 3", "mode stop", "step 3"]
        _assert_same_scans(recorded, replayed)

    def test_a_stop_asked_for_while_continue_runs_replays_where_it_entered(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            provider = SessionDataProvider(session.adapter)
            session.say("patch Start true")
            session.ok("continue")
            _wait(lambda: session.scan_id >= 20)
            thread = session.adapter._continue_thread
            provider.write("SC50", True)
            assert thread is not None
            thread.join(timeout=5.0)
            session.adapter._drain_internal_events()
            _drain(session.out)
            assert session.runner.mode == "stop"
            session.say("step")

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        commands = _commands(text)
        assert commands.count("mode stop") == 1
        assert commands[1].startswith("run ")
        assert commands[2] == "mode stop"
        _assert_same_scans(recorded, replayed)

    def test_a_write_the_recording_never_reached_stays_pending(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        def drive(session: _Session) -> None:
            provider = SessionDataProvider(session.adapter)
            session.say("step 2")
            session.ok("next")
            with monkeypatch.context() as patched:
                patched.setattr(session.adapter, "_executor_running_locked", lambda: True)
                provider.write("DS2", 6)

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert _commands(text) == ["step 2", "modbus: patch Level 6"]
        _assert_same_scans(recorded, replayed)


# ---------------------------------------------------------------------------
# Console commands that change the PLC
# ---------------------------------------------------------------------------


class TestChanges:
    def test_force_patch_mode_and_speed_replay_as_typed(self, tmp_path: Path):
        mode_run = 'mode run {"forces": {"Level": 2}, "patches": {"C1": true, "Nope": 1}}'
        typed = [
            "speed 0",
            "patch C1 true",
            None,
            "patch Start false Nope 1 Level 3",
            "force Stop true",
            None,
            "unforce Stop",
            "unforce Stop",
            "force DS2 8",
            "force Start true",
            None,
            "clear_forces",
            None,
            "mode stop",
            mode_run,
            None,
            None,
        ]

        def drive(session: _Session) -> None:
            for line in typed:
                if line is None:
                    session.step_scan()
                else:
                    session.say(line)

        text, recorded, replayed = _record_and_replay(tmp_path, drive)
        assert _commands(text) == [
            "speed 0",
            "patch C1 true",
            "run 1",
            "patch Start false Nope 1 Level 3",
            "force Stop true",
            "run 1",
            "unforce Stop",
            "unforce Stop",
            "force DS2 8",
            "force Start true",
            "run 1",
            "clear_forces",
            "run 1",
            "mode stop",
            mode_run,
            "run 2",
        ]
        _assert_same_scans(recorded, replayed)

    def test_link_commands_replay_with_the_harness(self, tmp_path: Path):
        def drive(session: _Session) -> None:
            session.ok("evaluate", {"expression": "patch Cmd true"})
            session.ok("evaluate", {"expression": "link Spare Motor on_delay=0ms"})
            for _ in range(4):
                session.step_scan()
            session.ok("evaluate", {"expression": "links disable Spare"})
            session.say("run 30ms")
            session.ok("evaluate", {"expression": "unlink Aux"})
            session.step_scan()
            session.ok("evaluate", {"expression": "restore Aux"})
            session.free_run(20)
            session.ok("evaluate", {"expression": "patch Cmd false"})
            session.say("run 50ms")

        text, recorded, replayed = _record_and_replay(tmp_path, drive, _LINKS_PROGRAM)
        commands = _commands(text)
        assert "link Spare Motor on_delay=0ms" in commands
        assert "links disable Spare" in commands
        assert "unlink Aux" in commands
        assert "restore Aux" in commands
        # No harness input landed during this run, so it stays as typed.
        assert "run 30ms" in commands
        # The harness turned Aux off during this run, so the run became waits around it.
        assert "run 50ms" not in commands
        assert "harness:nominal: patch Aux False" in commands
        assert recorded.runner.current_state.tags["Ticks"] > 0
        _assert_same_scans(recorded, replayed)

    def test_fork_at_is_refused_while_recording(self, tmp_path: Path):
        session = _Session(tmp_path, _PROGRAM)
        session.say("step 3")
        session.say("record session")
        response = session.request("pyrungForkAt", {"scanId": 1})
        assert response["success"] is False
        assert response["message"] == "Cannot fork while recording. Run 'record stop' first."
        session.say("record stop")
        session.ok("pyrungForkAt", {"scanId": 1})

    def test_replay_is_refused_while_recording(self, tmp_path: Path):
        path = tmp_path / "inner.rec"
        path.write_text("# action: inner\n# harness: off\nstep 2\n", encoding="utf-8")
        session = _Session(tmp_path / "session", _PROGRAM)
        session.say("record session")
        response = session.request("evaluate", {"expression": f"replay {path}", "context": "repl"})
        assert response["success"] is False
        assert response["message"] == "Cannot replay while recording. Run 'record stop' first."
        assert session.scan_id == 0
        session.say("record stop")
        assert session.say(f"replay {path}").startswith("Replayed")
        assert session.scan_id == 2


# ---------------------------------------------------------------------------
# The transcript
# ---------------------------------------------------------------------------


class TestTranscript:
    def test_stop_writes_the_scans_between_commands(self):
        buffer = CaptureBuffer()
        buffer.start("act", scan_id=0, timestamp=0.0, scans=10)
        buffer.append("patch A 1", 0, 0.0, scans=10)
        buffer.append("step 5", 5, 0.0, scans=15, scans_at=10)
        buffer.append("patch A 0", 20, 0.0, scans=30)
        buffer.append("patch B 1", 1, 0.0, provenance="modbus", scans=31, scans_at=32)
        transcript, _entries = buffer.stop(40)
        assert _lines(transcript) == [
            "patch A 1",
            "step 5",
            "run 15",
            "patch A 0",
            "run 2",
            "modbus: patch B 1",
            "run 8",
        ]

    def test_a_restarted_scan_takes_the_writes_that_waited_for_it(self):
        buffer = CaptureBuffer()
        buffer.start("act", scan_id=0, timestamp=0.0, scans=0)
        buffer.append("patch A 1", 0, 0.0, provenance="modbus", scans=4, scans_at=5)
        buffer.append("get A", 0, 0.0, scans=4)
        buffer.scan_restarted(4)
        transcript, entries = buffer.stop(6)
        assert entries[0].scans_at == 4
        assert _lines(transcript) == ["run 4", "modbus: patch A 1", "get A", "run 2"]

    @pytest.mark.parametrize(
        "value", [True, False, 0, -5, 1.5, 1e-07, "5", "true", "a b", '"', "'", ""]
    )
    def test_format_literal_reads_back_as_the_same_value(self, value: Any):
        adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=io.BytesIO())
        from pyrung.dap.console import _split_words

        words = _split_words(f"patch Tag {format_literal(value)}")
        assert len(words) == 3
        parsed = adapter._parse_literal(words[2])
        assert parsed == value
        assert type(parsed) is type(value)
