"""A replay starts from the session as it was when the recording started.

A recording starts with the console commands that set the mode, the memory, the forces and
the links again.  The memory is one ``start: patch`` line of every tag that holds a value other
than its power-on value, and the replay writes it before the first scan.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.console import format_literal
from pyrung.dap.recording import parse_header, replay_recording
from tests.dap.test_recording_waits import _lines, _Session
from tests.patching import patch_names

_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Char, Int, PLC, Program, rung, latch, out, math, rise, copy

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

start = Bool("Start")
lamp = Bool("Lamp")
press = Bool("Press")
latched = Bool("Latched")
spare = Bool("Spare")
cmd = Bool("Cmd")
motor = Bool("Motor")
count = Int("Count")
speed = Int("Speed", default=100)
presses = Int("Presses")
unused = Int("Unused")
mark = Char("Mark")
echo = Char("Echo")

with Program(strict=False) as prog:
    with rung(start):
        out(lamp)
    with rung(press):
        latch(latched)
    with rung(cmd):
        out(motor)
    with rung(latched):
        math(count + speed, count)
    with rung(rise(press)):
        math(presses + 1, presses)
    with rung():
        copy(mark, echo)

mapping = TagMap(
    {
        start: x[1],
        lamp: c[1],
        press: x[3],
        latched: c[3],
        spare: c[2],
        cmd: x[2],
        motor: y[1],
        count: ds[1],
        speed: ds[2],
        unused: ds[4],
        mark: txt[1],
    }
)
runner = PLC(prog, dt=0.010)
"""

_NO_TAG_MAP = """\
from pyrung.core import Bool, Int, PLC, Program, rung, latch, math

press = Bool("Press")
latched = Bool("Latched")
count = Int("Count")

with Program(strict=False) as prog:
    with rung(press):
        latch(latched)
    with rung(latched):
        math(count + 1, count)

runner = PLC(prog, dt=0.010)
"""


def _press_then_record(session: _Session, name: str) -> None:
    """Latch C3 with a press of X003, then start recording with X003 released."""
    session.say("patch Press true")
    session.say("step 1")
    session.say("patch Press false")
    session.say("step 1")
    assert session.runner.current_state.tags["Latched"] is True
    assert session.say(f"record {name}").startswith(f"Recording '{name}'")


_COMPARED = ("Start", "Lamp", "Press", "Latched", "Spare", "Cmd", "Motor", "Count", "Speed")


def _user_tags(session: _Session) -> dict[str, Any]:
    """Return the values that ``get`` shows, with the queued patches and the forces over them."""
    return {name: session.runner.live_value(name, None) for name in _COMPARED}


def _same_session(recorded: _Session, replayed: _Session) -> None:
    assert replayed.runner.mode == recorded.runner.mode
    assert dict(replayed.runner.forces) == dict(recorded.runner.forces)
    assert replayed.adapter._waiting.body() == recorded.adapter._waiting.body()
    assert replayed.adapter._bench_links == recorded.adapter._bench_links
    assert replayed.adapter._bench_links_on == recorded.adapter._bench_links_on
    assert _user_tags(replayed) == _user_tags(recorded)


def _replay(tmp_path: Path, path: Path, *options: str) -> _Session:
    replayed = _Session(tmp_path / "replayed", _PROGRAM)
    result = replayed.say(" ".join(["replay", str(path), *options]))
    assert result.startswith("Replayed"), result
    return replayed


class TestTheFirstLines:
    def test_the_start_line_holds_each_tag_that_left_its_power_on_value(self, tmp_path: Path):
        session = _Session(tmp_path, _PROGRAM)
        session.say("patch Speed 0")
        _press_then_record(session, "latch")
        session.say("step 1")
        session.say("record save")
        session.close()

        text = (tmp_path / "latch.rec").read_text(encoding="utf-8")
        assert parse_header(text.splitlines()).keep_forces_on_run is False
        # Speed's power-on value is 100.  Count stays 0, because Speed is 0.
        assert _lines(text) == [
            "mode run",
            "clear_forces",
            "start: patch Presses 1 Speed 0 Latched true",
            "step 1",
        ]

    def test_a_session_fresh_from_launch_gets_no_start_line(self, tmp_path: Path):
        session = _Session(tmp_path, _PROGRAM)
        session.say("record fresh")
        session.say("step 1")
        answer = session.say("record save")
        session.close()
        assert (
            answer == f"Recording stopped. Saved 'fresh' (3 command(s)) to {tmp_path / 'fresh.rec'}"
        )
        text = (tmp_path / "fresh.rec").read_text(encoding="utf-8")
        assert _lines(text) == ["mode run", "clear_forces", "step 1"]

    def test_the_answer_names_what_the_replay_cannot_restore(self, tmp_path: Path):
        session = _Session(tmp_path, _PROGRAM)
        # X003 stays pressed, so rise() remembers it as on.
        session.say("patch Press true")
        session.say("step 1")
        # A Modbus client can queue a write to a tag that no rung uses.  The console cannot.
        patch_names(session.runner, {"Unused": 7})
        session.say("record pressed")
        answer = session.say("record save")
        session.close()
        assert answer.splitlines()[-1] == (
            "The replay cannot restore edge detection"
            " or the queued patches to tags that no rung uses (Unused)."
        )

    def test_a_tag_that_no_rung_uses_replays_its_value(self, tmp_path: Path):
        session = _Session(tmp_path, _PROGRAM)
        # A Modbus client can write a tag that no rung uses.  The console cannot.
        patch_names(session.runner, {"Unused": 5})
        session.say("step 1")
        session.say("record unused")
        answer = session.say("record save")
        session.close()
        assert answer.count("\n") == 0, answer

        replayed = _replay(tmp_path, tmp_path / "unused.rec")
        assert replayed.runner.current_state.tags["Unused"] == 5
        replayed.close()

    def test_a_program_with_no_tag_map_gets_the_start_line_too(self, tmp_path: Path):
        session = _Session(tmp_path, _NO_TAG_MAP)
        _press_then_record(session, "latch")
        session.say("step 2")
        count = session.runner.current_state.tags["Count"]
        session.say("record save")
        session.close()

        text = (tmp_path / "latch.rec").read_text(encoding="utf-8")
        assert "start: patch Latched true Count 2" in _lines(text)
        replayed = _Session(tmp_path / "replayed", _NO_TAG_MAP)
        replayed.say(f"replay {tmp_path / 'latch.rec'}")
        assert replayed.runner.current_state.tags["Count"] == count == 4
        replayed.close()


class TestReplay:
    def test_a_held_input_stays_held_through_pytest(self, pytester: pytest.Pytester):
        """X001 held on (a Simulator switch) keeps C1 on in the replay, scan after scan."""
        session = _Session(pytester.path, _PROGRAM)
        # A Simulator switch patches X001 once.  No rung writes an input, so it stays on.
        session.say("patch X001 true")
        session.say("step 1")
        session.say("record held")
        session.say("step 3")
        assert session.say("assert Lamp == true") == "assert ok: Lamp = True"
        session.say("step 5")
        session.say("assert Start == true")
        session.say("assert Lamp == true")
        session.say("record save")
        session.close()

        text = (pytester.path / "held.rec").read_text(encoding="utf-8")
        assert "start: patch Lamp true Start true" in _lines(text)
        # Without the start line, the replay starts with X001 and C1 off.
        (pytester.path / "no_patch.rec").write_text(
            "\n".join(line for line in text.splitlines() if not line.startswith("start: ")) + "\n",
            encoding="utf-8",
        )
        result = pytester.runpytest("-p", "pyrung.pytest_plugin", "--pyrung-coverage-json=")
        result.assert_outcomes(passed=1, failed=1)
        result.stdout.fnmatch_lines(
            ["*no_patch.rec:*: assert failed: Lamp = False, expected True*"]
        )

    @pytest.mark.parametrize("value", [" ", "'", '"', "\\", "#", ","])
    def test_a_char_value_replays_as_the_same_value(self, tmp_path: Path, value: str):
        session = _Session(tmp_path, _PROGRAM)
        session.runner.patch({"Mark": value})
        session.say("step 1")
        session.say("record mark")
        session.say("step 1")
        session.say("record save")
        session.close()

        replayed = _replay(tmp_path, tmp_path / "mark.rec")
        assert replayed.runner.current_state.tags["Mark"] == value
        assert replayed.runner.current_state.tags["Echo"] == value
        replayed.close()

    def test_a_console_replay_on_a_stopped_session_runs_from_the_memory(self, tmp_path: Path):
        session = _Session(tmp_path, _PROGRAM)
        _press_then_record(session, "latch")
        session.say("step 1")
        session.say("assert Latched == true")
        session.say("record save")
        session.say("patch Latched false")
        session.say("step 1")
        session.say("force Cmd true")
        session.say("mode stop")

        result = session.say(f"replay {tmp_path / 'latch.rec'}")
        assert result.startswith("Replayed 5/5"), result
        assert session.runner.mode == "run"
        assert dict(session.runner.forces) == {}
        assert session.runner.current_state.tags["Latched"] is True
        session.close()


def _forces(session: _Session) -> None:
    session.say("force Cmd true")


def _waiting_force(session: _Session) -> None:
    assert session.say("force Spare true").startswith("No rung uses Spare (C2)")


def _queued_patch(session: _Session) -> None:
    session.say("patch Cmd true")


def _links(session: _Session) -> None:
    session.say("link X005 Motor on_delay=0ms")
    session.say("links bench off")


@pytest.mark.parametrize(
    ("before", "lines"),
    [
        pytest.param(_forces, ["force Cmd true"], id="forces"),
        pytest.param(_waiting_force, ["force C2 true"], id="waiting-force"),
        pytest.param(_queued_patch, ["patch Cmd true"], id="queued-patch"),
        pytest.param(_links, ["link X005 Y001 on_delay=0ms", "links bench off"], id="links"),
    ],
)
def test_the_state_at_the_start_replays_the_same(
    tmp_path: Path, before: Callable[[_Session], None], lines: list[str]
):
    recorded = _Session(tmp_path / "recorded", _PROGRAM)
    before(recorded)
    recorded.say("record start")
    recorded.say("step 2")
    recorded.say("record save")
    path = recorded.script.parent / "start.rec"
    assert _lines(path.read_text(encoding="utf-8")) == [
        "mode run",
        "clear_forces",
        *lines,
        "step 2",
    ]

    replayed = _replay(tmp_path, path, "--harness current")
    _same_session(recorded, replayed)
    recorded.close()
    replayed.close()


def test_a_recording_that_starts_in_stop_replays_in_stop(tmp_path: Path):
    recorded = _Session(tmp_path / "recorded", _PROGRAM)
    _press_then_record(recorded, "warmup")
    recorded.say("record stop")
    recorded.say("mode stop")
    recorded.say("record stopped")
    recorded.say("patch Cmd true")
    recorded.say("assert Latched == true")
    # The switch to RUN resets the tags that are not retentive, such as Latched.  Count and
    # Presses keep their values.
    recorded.say("mode run")
    recorded.say("step 1")
    answer = recorded.say("record save")
    path = recorded.script.parent / "stopped.rec"
    assert _lines(path.read_text(encoding="utf-8")) == [
        "mode stop",
        "clear_forces",
        "start: patch Presses 1 Count 200 Latched true",
        "patch Cmd true",
        "assert Latched == true",
        "mode run",
        "step 1",
    ]
    assert answer.count("\n") == 0, answer
    assert recorded.say("get Latched Count Presses") == (
        "Latched = False\nCount = 200\nPresses = 1"
    )

    replayed = _replay(tmp_path, path)
    _same_session(recorded, replayed)
    assert replayed.say("get Latched Count Presses") == recorded.say("get Latched Count Presses")
    recorded.close()
    replayed.close()


def _assert_values(session: _Session, *names: str) -> None:
    """Add an ``assert`` to the recording for each of *names*, with its value now."""
    for name in names:
        value = session.runner.live_value(name, None)
        assert session.say(f"assert {name} == {format_literal(value)}").startswith("assert ok")


@pytest.mark.parametrize(
    "before_the_first_scan",
    [
        pytest.param(["mode stop", "mode run"], id="stop-then-run"),
        pytest.param(["mode stop", "step 1"], id="stop-then-step"),
    ],
)
def test_the_start_values_outlast_a_change_before_the_first_scan(
    tmp_path: Path, before_the_first_scan: list[str]
):
    recorded = _Session(tmp_path / "recorded", _PROGRAM)
    recorded.say("patch Press true")
    recorded.say("step 1")
    recorded.say("record changed")
    for line in before_the_first_scan:
        assert not recorded.say(line).startswith("Error"), line
    recorded.say("step 1")
    _assert_values(recorded, "Count", "Presses", "Latched")
    recorded.say("record save")
    path = recorded.script.parent / "changed.rec"
    assert recorded.runner.current_state.tags["Presses"] == 1

    # The plugin's replay runs the asserts, and raises at the first that fails.
    assert replay_recording(path).startswith("Replayed")
    replayed = _replay(tmp_path, path)
    _same_session(recorded, replayed)
    recorded.close()
    replayed.close()


def test_a_reload_waits_for_the_recording_to_stop(tmp_path: Path):
    """No recording holds a ``reload``, so none drops its start values that way."""
    session = _Session(tmp_path, _PROGRAM)
    session.say("patch Press true")
    session.say("step 1")
    session.say("record reload")
    response = session.request("evaluate", {"expression": "reload", "context": "repl"})
    assert response["message"] == "Cannot reload while recording. Run 'record stop' first."
    session.close()


def test_a_console_replay_drops_the_bench_links_of_the_session_that_replays_it(tmp_path: Path):
    recorded = _Session(tmp_path / "recorded", _PROGRAM)
    recorded.say("link X001 Motor on_delay=0ms")
    assert len(recorded.adapter._bench_links) == 1
    recorded.say("record linked")
    recorded.say("step 2")
    recorded.say("record save")
    path = recorded.script.parent / "linked.rec"

    other = _Session(tmp_path / "other", _PROGRAM)
    other.say("link X003 Motor on_delay=0ms")
    other.say("links bench off")
    assert other.say(f"replay {path} --harness current").startswith("Replayed")
    assert list(other.adapter._bench_links) == list(recorded.adapter._bench_links)
    assert other.adapter._bench_links_on is True
    _same_session(recorded, other)
    recorded.close()
    other.close()


def test_the_replay_keeps_the_forces_through_run_when_the_session_did(tmp_path: Path):
    recorded = _Session(tmp_path / "recorded", _PROGRAM)
    recorded.runner.keep_forces_on_run = True
    recorded.say("force Cmd true")
    recorded.say("record keep")
    recorded.say("mode stop")
    recorded.say("mode run")
    recorded.say("step 1")
    assert recorded.say("assert Motor == true") == "assert ok: Motor = True"
    recorded.say("record save")
    path = recorded.script.parent / "keep.rec"
    assert "# keep forces on run: on" in path.read_text(encoding="utf-8").splitlines()

    # A fresh session clears its forces when it enters RUN, unless the header says otherwise.
    replayed = _replay(tmp_path, path)
    assert replayed.runner.keep_forces_on_run is True
    _same_session(recorded, replayed)
    recorded.close()
    replayed.close()
