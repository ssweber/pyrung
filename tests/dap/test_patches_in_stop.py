"""A patch that waits when the debugged PLC leaves STOP reaches the first scan in RUN.

That holds for each command and button that runs scans.  A recording of such a session has
to replay the same scans.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.modbus import SessionDataProvider
from tests.dap.test_recording_waits import _commands, _lines, _Session
from tests.dap.test_stop_by_a_rung import Scan, _assert_replays, _free_run, _record, committed

__all__ = ["committed"]

_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Int, PLC, Program, math, out, rung, system

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

start = Bool("Start", external=True)
recipe = Int("Recipe", retentive=True)
motor = Bool("Motor")
count = Int("Count", retentive=False)

with Program(strict=False) as prog:
    with rung(start, recipe == 7):
        out(motor)
    with rung():
        math(count + 1, count)
    with rung(count == 5):
        out(system.sys.cmd_mode_stop)

mapping = TagMap({start: x[1], recipe: ds[1], motor: y[1], count: ds[2]})
runner = PLC(prog, dt=0.010)
"""


def _tags(session: _Session) -> dict[str, Any]:
    tags = session.runner.current_state.tags
    return {name: tags[name] for name in ("Start", "Recipe", "Motor")}


ON = {"Start": True, "Recipe": 7, "Motor": True}


def _say(*lines: str) -> Callable[[_Session], None]:
    def drive(session: _Session) -> None:
        for line in lines:
            session.say(line)

    return drive


def _press_next(session: _Session) -> None:
    scans = session.adapter._session.scans_committed
    while session.adapter._session.scans_committed == scans:
        session.ok("next")


@pytest.mark.parametrize(
    "run",
    [
        pytest.param(_say("step"), id="step"),
        pytest.param(_say("run 3"), id="run"),
        pytest.param(_say("run 20ms"), id="run for"),
        pytest.param(_say("run until Motor within 1"), id="run until"),
        pytest.param(_say("mode run", "step"), id="mode run"),
        pytest.param(_free_run, id="continue"),
        pytest.param(_press_next, id="step button"),
    ],
)
def test_the_first_scan_applies_a_patch_made_in_stop(
    tmp_path: Path, run: Callable[[_Session], None]
):
    session = _Session(tmp_path, _PROGRAM)
    _say("step", "mode stop", "patch Start true Recipe 3", "patch Recipe 7")(session)
    run(session)
    assert _tags(session) == ON
    assert dict(session.runner.pending_patches) == {}
    session.close()


def _modbus_writes(session: _Session) -> None:
    provider = SessionDataProvider(session.adapter)
    session.say("mode stop")
    provider.write("X001", True)
    provider.write("DS1", 7)
    session.say("run 3")


@pytest.mark.parametrize(
    ("drive", "commands"),
    [
        pytest.param(
            _say("step 2", "mode stop", "patch Start true Recipe 7", "run 3"),
            ["step 2", "mode stop", "patch Start true Recipe 7", "run 3"],
            id="typed in STOP",
        ),
        pytest.param(
            _say("patch Start true Recipe 7", "mode stop", "run 3"),
            ["patch Start true Recipe 7", "mode stop", "run 3"],
            id="queued before the STOP",
        ),
        pytest.param(
            _say(
                "mode stop",
                "patch Start true Recipe 5",
                'mode run {"patches": {"DS1": 7}}',
                "run 3",
            ),
            [
                "mode stop",
                "patch Start true Recipe 5",
                'mode run {"patches": {"DS1": 7}}',
                "run 3",
            ],
            id="mode run with a patch",
        ),
        pytest.param(
            _modbus_writes,
            ["mode stop", "modbus: patch Start true", "modbus: patch Recipe 7", "run 3"],
            id="Modbus",
        ),
        pytest.param(
            _say("run 200", "patch Start true Recipe 7", "run 3"),
            ["run 200", "patch Start true Recipe 7", "run 3"],
            id="after a rung stops the PLC",
        ),
    ],
)
def test_a_recording_replays_the_same_first_scan(
    tmp_path: Path,
    committed: dict[int, list[Scan]],
    drive: Callable[[_Session], None],
    commands: list[str],
):
    def checked(session: _Session) -> None:
        drive(session)
        assert _tags(session) == ON

    assert _assert_replays(tmp_path, committed, checked, _PROGRAM) == commands


def test_a_recording_that_starts_with_a_patch_waiting_in_stop(
    tmp_path: Path, committed: dict[int, list[Scan]]
):
    path, recorded = _record(
        tmp_path / "recorded",
        _say("run 3"),
        _PROGRAM,
        before=_say("patch Recipe 4", "step", "mode stop", "patch Start true Recipe 7"),
    )
    lines = _lines(path.read_text(encoding="utf-8"))
    assert lines[:2] == ["mode stop", "clear_forces"]
    assert lines[2].startswith("start: patch ") and "Recipe 4" in lines[2]
    assert lines[3:] == ["patch Start true Recipe 7", "run 3"]
    assert _tags(recorded) == ON

    replayed = _Session(tmp_path / "replayed", _PROGRAM)
    replayed.say(f"replay {path}")
    assert committed[id(replayed.adapter)] == committed[id(recorded.adapter)][1:]
    recorded.close()
    replayed.close()


@pytest.mark.parametrize("mode", ["run", "stop"])
def test_a_replay_drops_the_patches_of_the_session_that_replays_it(
    tmp_path: Path, committed: dict[int, list[Scan]], mode: str
):
    path, recorded = _record(tmp_path / "recorded", _say("patch Recipe 7", "step 2"), _PROGRAM)
    assert _commands(path.read_text(encoding="utf-8")) == ["patch Recipe 7", "step 2"]

    other = _Session(tmp_path / "other", _PROGRAM)
    _say(f"mode {mode}", "patch Start true")(other)
    note = "Note: the replay dropped the patches that waited in this session (Start)."
    assert other.say(f"replay {path}").startswith(f"{note}\nReplayed ")
    assert committed[id(other.adapter)] == committed[id(recorded.adapter)]
    recorded.close()
    other.close()


@pytest.mark.parametrize("mode", ["run", "stop"])
def test_a_file_with_no_start_lines_drops_the_patches_only_in_stop(tmp_path: Path, mode: str):
    session = _Session(tmp_path, _PROGRAM)
    (tmp_path / "typed.rec").write_text("patch Recipe 7\nstep 1\n", encoding="utf-8")
    _say(f"mode {mode}", "patch Start true")(session)
    reply = session.say("replay typed.rec")
    assert ("dropped the patches" in reply) is (mode == "stop")
    assert _tags(session) == (
        ON if mode == "run" else {"Start": False, "Recipe": 7, "Motor": False}
    )
    session.close()


def test_a_replay_that_fails_names_every_patch_it_dropped(tmp_path: Path):
    session = _Session(tmp_path, _PROGRAM)
    (tmp_path / "typed.rec").write_text("frobnicate\n", encoding="utf-8")
    _say("mode stop", "patch Start true Recipe 7")(session)
    reply = session.request("evaluate", {"expression": "replay typed.rec", "context": "repl"})
    assert reply["message"].startswith("Replay error at line 1: ")
    assert reply["message"].endswith("that waited in this session (Start, Recipe).")
    session.close()


def test_a_replay_with_no_patch_waiting_says_nothing_of_patches(tmp_path: Path):
    session = _Session(tmp_path, _PROGRAM)
    (tmp_path / "typed.rec").write_text("mode stop\nstep 1\n", encoding="utf-8")
    session.say("mode stop")
    assert session.say("replay typed.rec").startswith("Replayed 2/2")
    session.close()
