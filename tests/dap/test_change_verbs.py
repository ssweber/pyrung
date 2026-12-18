"""What each console verb that changes the PLC accepts, refuses and reports.

A client changes the PLC only through these verbs, sent as ``evaluate`` requests.  So each
refusal must name its targets in the body, and each success must return a body that the
client can read.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.live import send_command
from pyrung.dap.recording import replay_recording
from tests.dap.test_simulation import (
    _CLICK_PROGRAM,
    _events,
    _launch,
    _request,
    _response,
    _shutdown,
    _wait_for,
)

_PROGRAM = """\
from pyrung.core import Bool, Char, Int, PLC, Program, rung, out, copy

button = Bool("Button")
light = Bool("Light")
level = Int("Level")
latched = Int("Latched")
sep = Char("Sep")
sep_seen = Char("SepSeen")

with Program(strict=False) as prog:
    with rung(button):
        out(light)
    with rung():
        copy(level, latched)
        copy(sep, sep_seen)

runner = PLC(prog, dt=0.010)
"""

#: The fields that the evaluate request adds around a console verb's own body.
_EVALUATE_FIELDS = ("result", "variablesReference")


class _Session:
    def __init__(self, tmp_path: Path) -> None:
        tmp_path.mkdir(exist_ok=True)
        self.adapter, self.out = _launch(tmp_path, _PROGRAM)

    @property
    def runner(self) -> Any:
        runner = self.adapter._runner
        assert runner is not None
        return runner

    def request(self, command: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return _response(_request(self.adapter, self.out, command, arguments))

    def say(self, line: str) -> dict[str, Any]:
        return self.request("evaluate", {"expression": line})

    def close(self) -> None:
        _shutdown(self.adapter, self.out)


@pytest.fixture
def console(tmp_path: Path) -> Any:
    session = _Session(tmp_path / "console")
    yield session
    session.close()


@pytest.fixture
def monitors(tmp_path: Path) -> Any:
    session = _Session(tmp_path / "monitors")
    yield session
    session.close()


def _verb_body(response: dict[str, Any]) -> dict[str, Any]:
    assert response["success"] is True, response.get("message")
    return {k: v for k, v in response["body"].items() if k not in _EVALUATE_FIELDS}


def _refused(response: dict[str, Any], message: str, code: str, targets: list[str]) -> None:
    assert response["success"] is False
    assert response["message"] == message
    assert response["body"] == {"code": code, "targets": targets}


# ---------------------------------------------------------------------------
# force, unforce, clear_forces
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "message", "code"),
    [
        pytest.param(
            "force rtc.apply_date true",
            "cannot force: Tag 'rtc.apply_date' is a system tag. "
            "You cannot force it. Patch it instead.",
            "read only",
            id="writable system tag",
        ),
        pytest.param(
            "force sys.always_on false",
            "cannot force: Tag 'sys.always_on' is a read-only system point. You cannot write it.",
            "read only",
            id="read-only system tag",
        ),
        pytest.param("force Nope 1", "Unknown tag 'Nope'.", "unknown", id="unknown tag"),
        pytest.param(
            "force Level hello",
            "cannot force: force() of Level: INT holds a number, not 'hello'",
            "bad value",
            id="value the tag cannot hold",
        ),
    ],
)
def test_force_refuses_a_tag_or_value_it_cannot_write(
    console: _Session, line: str, message: str, code: str
):
    _refused(console.say(line), message, code, [line.split()[1]])
    assert dict(console.runner.forces) == {}


def test_force_reports_the_value_held_and_every_force(console: _Session):
    console.say("force Button true")
    body = _verb_body(console.say("force Level 9"))
    assert body == {
        "tag": "Level",
        "address": None,
        "value": 9,
        "waiting": False,
        "forces": {"Button": True, "Level": 9},
        "waitingForces": [],
    }
    assert console.request("pyrungListForces")["body"]["forces"] == body["forces"]


def test_unforce_of_a_tag_with_no_force_does_nothing(console: _Session):
    said = console.say("unforce Button")
    assert said["body"]["result"] == "Button was not forced"
    body = _verb_body(said)
    assert body == {
        "tag": "Button",
        "address": None,
        "removed": False,
        "waiting": False,
        "forces": {},
        "waitingForces": [],
    }


def test_unforce_reports_the_force_it_removed(console: _Session):
    console.say("force Button true")
    console.say("force Level 3")
    said = console.say("unforce Button")
    assert said["body"]["result"] == "Removed force Button"
    assert _verb_body(said) == {
        "tag": "Button",
        "address": None,
        "removed": True,
        "waiting": False,
        "forces": {"Level": 3},
        "waitingForces": [],
    }


def test_unforce_refuses_an_unknown_tag(console: _Session):
    _refused(console.say("unforce Nope"), "Unknown tag 'Nope'.", "unknown", ["Nope"])


def test_clear_forces_reports_no_forces(console: _Session):
    console.say("force Button true")
    assert _verb_body(console.say("clear_forces")) == {"forces": {}, "waitingForces": []}
    assert dict(console.runner.forces) == {}


# ---------------------------------------------------------------------------
# patch
# ---------------------------------------------------------------------------


_READ_ONLY = "Tag 'sys.always_on' is a read-only system point. You cannot write it."


@pytest.mark.parametrize(
    ("line", "message", "code", "targets"),
    [
        pytest.param(
            "patch sys.always_on false",
            f"cannot patch: {_READ_ONLY}",
            "read only",
            ["sys.always_on"],
            id="read-only",
        ),
        pytest.param(
            "patch Nope 1", "Unknown tag 'Nope'.", "unknown", ["Nope"], id="one unknown tag"
        ),
        pytest.param(
            "patch Level hello",
            "cannot patch: patch() of Level: INT holds a number, not 'hello'",
            "bad value",
            ["Level"],
            id="bad value",
        ),
        pytest.param(
            "patch Nope 1 Gone 2",
            "Unknown tags: Nope, Gone. Nothing was patched.",
            "unknown",
            ["Nope", "Gone"],
            id="only unknown tags",
        ),
        pytest.param(
            "patch Button true Level hello",
            "cannot patch: patch() of Level: INT holds a number, not 'hello'",
            "bad value",
            ["Button", "Level"],
            id="one bad value refuses every pair",
        ),
        pytest.param(
            "patch Button true Nope 1 sys.always_on false",
            f"cannot patch: {_READ_ONLY}",
            "read only",
            ["Button", "sys.always_on"],
            id="a read-only tag refuses every pair",
        ),
    ],
)
def test_patch_refuses_a_tag_or_value_it_cannot_write(
    console: _Session, line: str, message: str, code: str, targets: list[str]
):
    _refused(console.say(line), message, code, targets)
    assert console.runner.pending_patches == {}


def test_a_patch_of_several_tags_reaches_one_scan(console: _Session):
    said = console.say("patch Button true Level 7")
    assert said["body"]["result"] == "Patched Button=True, Level=7"
    assert _verb_body(said) == {
        "patched": {"Button": True, "Level": 7},
        "unreached": [],
        "unknown": [],
        "pendingPatches": {"Button": True, "Level": 7},
    }

    console.say("step")
    state = console.runner.current_state
    assert state.scan_id == 1
    assert state.tags["Light"] is True
    assert state.tags["Latched"] == 7


def test_a_patch_skips_an_unknown_tag_and_applies_the_rest(console: _Session):
    said = console.say("patch Button true Nope 1 Level 3")
    assert said["body"]["result"] == "Patched Button=True, Level=3\nSkipped unknown tag: Nope"
    assert _verb_body(said) == {
        "patched": {"Button": True, "Level": 3},
        "unreached": ["Nope"],
        "unknown": ["Nope"],
        "pendingPatches": {"Button": True, "Level": 3},
    }


def test_a_patch_names_every_tag_it_skipped(console: _Session):
    said = console.say("patch Nope 1 Button true Gone 2")
    assert said["body"]["result"] == "Patched Button=True\nSkipped unknown tags: Nope, Gone"
    assert _verb_body(said)["unreached"] == ["Nope", "Gone"]


@pytest.mark.parametrize(
    ("line", "held"),
    [
        pytest.param('patch Sep " " Button true', {"Sep": " ", "Button": True}, id="a space"),
        pytest.param("patch Sep ' ' Level 2", {"Sep": " ", "Level": 2}, id="single quotes"),
        pytest.param('patch Sep "5"', {"Sep": "5"}, id="a quoted number stays text"),
        pytest.param("patch Sep '", {"Sep": "'"}, id="a lone quote is the value"),
        pytest.param('patch Sep "\'"', {"Sep": "'"}, id="a quoted quote"),
    ],
)
def test_a_quoted_value_stays_one_value(console: _Session, line: str, held: dict[str, Any]):
    said = console.say(line)
    assert _verb_body(said)["patched"] == held
    assert console.runner.pending_patches == held


@pytest.mark.parametrize(
    "line",
    [
        "patch",
        "patch Button",
        "patch Button true Level",
        'patch Sep "a b',
    ],
)
def test_a_patch_without_a_value_for_each_tag_shows_the_usage(console: _Session, line: str):
    said = console.say(line)
    assert said["success"] is False
    assert said["message"] == (
        "Usage: patch <tag> <value> [<tag> <value> ...]. "
        "Put quotes around a tag name or a value that holds a space."
    )
    assert console.runner.pending_patches == {}


def test_a_patch_that_names_a_tag_twice_is_refused(console: _Session):
    said = console.say("patch Level 1 Level 2")
    assert said["message"] == "patch names Level twice."
    assert console.runner.pending_patches == {}


def test_a_patch_that_names_one_tag_by_two_names_is_refused(tmp_path: Path):
    adapter, out = _launch(tmp_path, _CLICK_PROGRAM)
    try:
        said = _response(
            _request(
                adapter,
                out,
                "evaluate",
                {"expression": "patch Start_PB true Motor true X001 false"},
            )
        )
        _refused(
            said,
            "Start_PB and X001 both name the tag Start_PB. Patch it once.",
            "duplicate",
            ["Start_PB", "X001"],
        )
        assert adapter._runner is not None
        assert adapter._runner.pending_patches == {}
    finally:
        _shutdown(adapter, out)


def test_a_recorded_patch_of_several_tags_replays_to_the_same_scans(tmp_path: Path):
    session = _Session(tmp_path)
    try:
        for line in (
            "record several_tags",
            "patch Button true Nope 1 Level 7",
            "step 1",
            "assert Light == true",
            "assert Latched == 7",
            "record save",
        ):
            assert session.say(line)["success"] is True, line
    finally:
        session.close()
    saved = tmp_path / "several_tags.rec"
    lines = saved.read_text(encoding="utf-8").splitlines()
    assert lines.count("patch Button true Nope 1 Level 7") == 1
    assert "step 1" in lines
    replay_recording(saved)


# ---------------------------------------------------------------------------
# mode
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("typed", "pending"), [("stop", {"Level": 2}), ("run", {})])
def test_mode_reports_the_mode_forces_and_patches(
    console: _Session, typed: str, pending: dict[str, Any]
):
    if typed == "run":
        console.say("mode stop")
    console.say("patch Level 2")
    assert _verb_body(console.say(f"mode {typed}")) == {
        "mode": typed,
        "forces": {},
        "waitingForces": [],
        "pendingPatches": pending,
        "unreached": [],
        "unknown": [],
    }
    assert _verb_body(console.say("mode"))["mode"] == typed


def test_mode_pauses_a_running_continue_first(console: _Session):
    console.request("continue")
    _wait_for(console.adapter, console.out, "pyrungScanFrame", lambda b: b["running"] is True)

    said = console.say("mode stop")
    assert said["body"]["result"] == "Mode: STOP"
    assert console.adapter._continue_thread is None
    assert console.runner.mode == "stop"


def test_mode_alone_leaves_continue_running(console: _Session):
    console.request("continue")
    _wait_for(console.adapter, console.out, "pyrungScanFrame", lambda b: b["running"] is True)

    said = console.say("mode")
    assert said["body"]["result"] == "Mode: RUN"
    thread = console.adapter._continue_thread
    assert isinstance(thread, threading.Thread) and thread.is_alive()
    console.request("pause")
    thread.join(timeout=5.0)


def test_mode_through_pyrung_live_pauses_a_running_continue_first(tmp_path: Path):
    adapter, out = _launch(tmp_path, _PROGRAM, session="modelive")
    try:
        _request(adapter, out, "continue")
        _wait_for(adapter, out, "pyrungScanFrame", lambda b: b["running"] is True)
        ok, text = send_command("modelive", "mode stop")
        assert ok, text
        assert text == "Mode: STOP"
        assert adapter._continue_thread is None
        assert adapter._runner is not None and adapter._runner.mode == "stop"
    finally:
        _shutdown(adapter, out)


# ---------------------------------------------------------------------------
# mode with forces and patches
# ---------------------------------------------------------------------------


def _plc_view(session: _Session) -> dict[str, Any]:
    runner = session.runner
    return {
        "mode": runner.mode,
        "forces": dict(runner.forces),
        "pending": dict(runner.pending_patches),
        "scan": runner.current_state.scan_id,
        "tags": dict(runner.current_state.tags),
    }


def _mode_line(mode: str, overrides: dict[str, Any]) -> str:
    return f"mode {mode} {json.dumps(overrides)}"


@pytest.mark.parametrize(
    ("start", "mode", "overrides", "forces", "pending", "skipped", "next_scan"),
    [
        pytest.param(
            "stop",
            "run",
            {"forces": {"Button": True}, "patches": {"Level": 4, "Nope": 1}},
            {"Button": True},
            {"Level": 4},
            ["Nope"],
            {"Light": True, "Latched": 4},
            id="run with forces and patches",
        ),
        pytest.param(
            "stop",
            "run",
            {"forces": {"Level": 3}},
            {"Level": 3},
            {},
            [],
            {"Light": False, "Latched": 3},
            id="run with forces",
        ),
        pytest.param(
            "run",
            "stop",
            {"patches": {"Sep": " "}},
            {},
            {"Sep": " "},
            [],
            None,
            id="stop with patches",
        ),
        pytest.param(
            "run",
            "stop",
            {"forces": {"Button": True}},
            {"Button": True},
            {},
            [],
            None,
            id="stop with forces",
        ),
        pytest.param("stop", "run", {}, {}, {}, [], {"Latched": 0}, id="an empty object"),
    ],
)
def test_mode_with_json_applies_its_forces_and_patches(
    console: _Session,
    start: str,
    mode: str,
    overrides: dict[str, Any],
    forces: dict[str, Any],
    pending: dict[str, Any],
    skipped: list[str],
    next_scan: dict[str, Any] | None,
):
    console.say("step")
    console.say(f"mode {start}")

    said = console.say(_mode_line(mode, overrides))

    assert _verb_body(said) == {
        "mode": mode,
        "forces": forces,
        "waitingForces": [],
        "pendingPatches": pending,
        "unreached": skipped,
        "unknown": skipped,
    }
    runner = console.runner
    assert (runner.mode, dict(runner.forces), dict(runner.pending_patches)) == (
        mode,
        forces,
        pending,
    )
    if next_scan is not None:
        console.say("step")
        tags = runner.current_state.tags
        assert {name: tags[name] for name in next_scan} == next_scan


def test_mode_with_json_names_the_patches_it_skipped(console: _Session):
    console.say("mode stop")
    said = console.say(_mode_line("run", {"patches": {"Level": 4, "Nope": 1}}))
    assert said["body"]["result"] == "Mode: RUN\nSkipped unknown tag: Nope"
    assert _verb_body(said)["unreached"] == ["Nope"]


@pytest.mark.parametrize(
    ("overrides", "message", "code", "targets"),
    [
        pytest.param(
            {"forces": {"Nope": 1}},
            "Unknown tag 'Nope'.",
            "unknown",
            ["Nope"],
            id="an unknown force",
        ),
        # A patch that reaches nothing is refused, so the mode change is refused with it.
        pytest.param(
            {"patches": {"Nope": 1}},
            "Unknown tag 'Nope'.",
            "unknown",
            ["Nope"],
            id="only an unknown patch",
        ),
        pytest.param(
            {"patches": {"Level": "hello", "Nope": 1}},
            "cannot patch Level: patch() of Level: INT holds a number, not 'hello'",
            "bad value",
            ["Level"],
            id="a bad patch value",
        ),
        pytest.param(
            {"forces": {"Button": True, "Level": "hello"}},
            "cannot force Level: force() of Level: INT holds a number, not 'hello'",
            "bad value",
            ["Level"],
            id="a bad force value",
        ),
        pytest.param(
            {"forces": {"sys.always_on": False}},
            f"cannot force sys.always_on: {_READ_ONLY}",
            "read only",
            ["sys.always_on"],
            id="a read-only force",
        ),
        pytest.param(
            {"forces": {"rtc.apply_date": True}},
            "cannot force rtc.apply_date: Tag 'rtc.apply_date' is a system tag. "
            "You cannot force it. Patch it instead.",
            "read only",
            ["rtc.apply_date"],
            id="a system tag force",
        ),
        pytest.param(
            {"patches": {"Button": True, "sys.always_on": False}},
            f"cannot patch Button, sys.always_on: {_READ_ONLY}",
            "read only",
            ["Button", "sys.always_on"],
            id="read-only patch",
        ),
    ],
)
@pytest.mark.parametrize("start", ["stop", "run"])
def test_mode_with_a_bad_value_refuses_the_whole_line(
    console: _Session,
    start: str,
    overrides: dict[str, Any],
    message: str,
    code: str,
    targets: list[str],
):
    console.say("step")
    console.say(f"mode {start}")
    assert console.say("force Latched 9")["success"] is True
    assert console.say("patch Level 4")["success"] is True
    before = _plc_view(console)
    target = "run" if start == "stop" else "stop"

    _refused(console.say(_mode_line(target, overrides)), message, code, targets)

    assert _plc_view(console) == before
    assert console.adapter._pending_stop is None


@pytest.mark.parametrize(
    "line",
    [
        "mode run {",
        "mode run [1, 2]",
        "mode run 5",
        'mode run {"force": {"Button": true}}',
        'mode stop {"forces": {"Button": true}} extra',
        "mode walk",
    ],
)
def test_mode_with_malformed_json_shows_the_usage(console: _Session, line: str):
    before = _plc_view(console)
    said = console.say(line)
    assert said["success"] is False
    assert said["message"] == (
        'Usage: mode [run|stop] [{"forces": {<tag>: <value>}, "patches": {<tag>: <value>}}]'
    )
    assert _plc_view(console) == before


def test_mode_with_a_field_that_is_not_an_object_is_refused(console: _Session):
    said = console.say('mode run {"forces": [1]}')
    assert said["message"] == "mode.forces must be an object"


def test_mode_with_json_pauses_a_running_continue_first(console: _Session):
    console.request("continue")
    _wait_for(console.adapter, console.out, "pyrungScanFrame", lambda b: b["running"] is True)

    said = console.say(_mode_line("stop", {"forces": {"Button": True}}))
    assert said["body"]["result"] == "Mode: STOP"
    assert console.adapter._continue_thread is None
    assert console.runner.mode == "stop"
    assert dict(console.runner.forces) == {"Button": True}


@pytest.mark.parametrize(
    "line",
    [
        "mode run {",
        "mode stop [1]",
        'mode stop {"force": {"Button": true}}',
        'mode run {"forces": [1]}',
        'mode stop {"patches": {"Level": [1]}}',
        "reload {",
        "reload []",
        'reload {"forces": [1]}',
    ],
)
def test_a_refused_json_line_leaves_continue_running(console: _Session, line: str):
    console.request("continue")
    _wait_for(console.adapter, console.out, "pyrungScanFrame", lambda b: b["running"] is True)
    runner = console.runner

    said = console.say(line)

    assert said["success"] is False
    thread = console.adapter._continue_thread
    assert isinstance(thread, threading.Thread) and thread.is_alive()
    assert console.adapter._runner is runner
    console.request("pause")
    thread.join(timeout=5.0)
    assert runner.mode == "run"
    assert dict(runner.forces) == {}


def test_a_stop_with_forces_that_waits_on_the_worker_records_one_line(tmp_path: Path):
    from pyrung.dap.handlers.simulation import change_mode_locked

    line = 'mode stop {"forces": {"Button": true}}'

    def drive(session: _Session) -> None:
        adapter = session.adapter
        session.request("continue")
        _wait_for(adapter, session.out, "pyrungScanFrame", lambda b: b["running"] is True)
        # Another client's Continue can start between a command's pause and its lock.  The
        # STOP then waits on the worker, and the recording gets its line when STOP is entered.
        with adapter._state_lock:
            change_mode_locked(adapter, "stop", {"Button": True}, None, typed=line)
            assert adapter._pending_stop == line
        thread = adapter._continue_thread
        if thread is not None:
            thread.join(timeout=5.0)
        assert session.runner.mode == "stop"
        assert session.say("assert Button == true")["success"] is True

    lines = _recorded_lines(tmp_path, "deferred_stop", drive)
    assert lines.count(line) == 1
    assert "mode stop" not in lines
    assert lines.index(line) < lines.index("assert Button == true")


def _recorded_lines(tmp_path: Path, name: str, drive: Any) -> list[str]:
    session = _Session(tmp_path)
    try:
        assert session.say(f"record {name}")["success"] is True
        drive(session)
        assert session.say("record save")["success"] is True
    finally:
        session.close()
    saved = tmp_path / f"{name}.rec"
    replay_recording(saved)
    return [line for line in saved.read_text(encoding="utf-8").splitlines() if line[:1] != "#"]


def test_a_mode_with_forces_and_a_skipped_patch_records_one_line_that_replays(tmp_path: Path):
    typed = [
        'mode stop {"forces": {"Button": true}}',
        'mode run {"forces": {"Level": 3}, "patches": {"Sep": " ", "Nope": 1}}',
    ]

    def drive(session: _Session) -> None:
        for line in (*typed, "step", "assert Latched == 3", "assert SepSeen == ' '"):
            assert session.say(line)["success"] is True, line

    assert _recorded_lines(tmp_path, "set_mode", drive)[:4] == ["mode run", "clear_forces", *typed]


# ---------------------------------------------------------------------------
# reload with a plan
# ---------------------------------------------------------------------------


_KEPT = "The force on Button is not in the plan, so it stays on Button."


@pytest.mark.parametrize(
    ("plan", "warnings", "carried", "forces"),
    [
        pytest.param(
            {"forces": {"Button": None}},
            ["Released the force on Button."],
            [("Button", None, True, True, False)],
            {},
            id="release a force",
        ),
        pytest.param(
            {"forces": {"Button": "Light"}},
            ["Moved the force on Button to Light."],
            [("Button", "Light", True, False, False)],
            {"Light": True},
            id="move a force",
        ),
        pytest.param(
            {"forces": {"Nope": "Light"}, "links": {}, "declared": {}},
            [_KEPT, "The plan names a force on Nope, but Nope is not forced."],
            [("Button", "Button", False, False, False), ("Nope", None, True, False, True)],
            {"Button": True},
            id="no match",
        ),
        pytest.param(
            {},
            [_KEPT],
            [("Button", "Button", False, False, False)],
            {"Button": True},
            id="an empty plan",
        ),
    ],
)
def test_reload_with_a_plan_moves_each_force_it_names(
    console: _Session,
    plan: dict[str, Any],
    warnings: list[str],
    carried: list[tuple[str, str | None, bool, bool, bool]],
    forces: dict[str, Any],
):
    console.say("force Button true")
    console.say("step")

    said = console.say(f"reload {json.dumps(plan)}")

    assert said["success"] is True, said.get("message")
    assert said["body"]["result"] == "\n".join(
        ["Reloaded at scan 1 (6 tag(s))", "Warnings:", *(f"  {line}" for line in warnings)]
    )
    assert [
        (entry["tag"], entry["to"], entry["planned"], entry["released"], entry["dropped"])
        for entry in _verb_body(said)["carried"]
    ] == carried
    assert dict(console.runner.forces) == forces


def test_reload_without_a_plan_reports_carried(console: _Session):
    said = console.say("reload")
    assert _verb_body(said) == {"carried": []}


@pytest.mark.parametrize(
    "line",
    ["reload {", "reload []", 'reload {"force": {}}', "reload plan"],
)
def test_reload_with_malformed_json_shows_the_usage(console: _Session, line: str):
    runner = console.runner
    said = console.say(line)
    assert said["success"] is False
    assert said["message"] == (
        'Usage: reload [{"forces": {...}, "links": {...}, "declared": {...}}]'
    )
    assert console.adapter._runner is runner


def test_reload_with_a_field_that_is_not_an_object_is_refused(console: _Session):
    said = console.say('reload {"forces": ["Button"]}')
    assert said["success"] is False
    assert said["message"] == "reload.forces must be an object"


def test_reload_with_a_plan_pauses_a_running_continue_first(console: _Session):
    console.request("continue")
    _wait_for(console.adapter, console.out, "pyrungScanFrame", lambda b: b["running"] is True)

    said = console.say('reload {"forces": {}}')
    assert said["success"] is True, said.get("message")
    assert console.adapter._continue_thread is None


# ---------------------------------------------------------------------------
# frames between scans
# ---------------------------------------------------------------------------


def _frame_after(session: _Session, line: str) -> dict[str, Any]:
    messages = _request(session.adapter, session.out, "evaluate", {"expression": line})
    assert _response(messages)["success"] is True
    return _events(messages, "pyrungScanFrame")[-1]


@pytest.mark.parametrize("mode", ["run", "stop"])
def test_a_force_between_scans_shows_in_the_next_frame(console: _Session, mode: str):
    console.say("step")
    console.say(f"mode {mode}")
    scan_id = console.runner.current_state.scan_id

    frame = _frame_after(console, "force Level 7")
    assert frame["scanId"] == scan_id
    assert frame["trace"]["tagValues"]["Level"] == "7"

    frame = _frame_after(console, "patch Button true")
    assert frame["trace"]["tagValues"]["Level"] == "7"
    assert frame["trace"]["tagValues"]["Button"] == "False"
    assert frame["pendingPatches"] == {"Button": True}


# ---------------------------------------------------------------------------
# speed
# ---------------------------------------------------------------------------


def test_speed_reports_the_speed(console: _Session):
    assert _verb_body(console.say("speed 2")) == {"speed": 2.0}
    assert _verb_body(console.say("speed max")) == {"speed": 0.0}


# ---------------------------------------------------------------------------
# monitor and unmonitor
# ---------------------------------------------------------------------------


def test_monitor_returns_the_body_that_the_request_returns(console: _Session, monitors: _Session):
    said = console.say("monitor Light")
    sent = monitors.request("pyrungAddMonitor", {"tag": "Light"})
    assert (
        _verb_body(said)
        == sent["body"]
        == {"id": sent["body"]["id"], "tag": "Light", "enabled": True}
    )

    monitor_id = _verb_body(said)["id"]
    removed = _verb_body(console.say("unmonitor Light"))
    assert removed == monitors.request("pyrungRemoveMonitor", {"id": monitor_id})["body"]
    assert removed == {"id": monitor_id, "removed": True}


def test_unmonitor_of_a_tag_with_no_monitor_does_nothing(console: _Session, monitors: _Session):
    said = console.say("unmonitor Light")
    sent = monitors.request("pyrungRemoveMonitor", {"id": 999})
    assert said["success"] is sent["success"] is True
    assert said["body"]["result"] == "No monitor on Light"
    assert _verb_body(said) == {"id": None, "removed": False}
    assert sent["body"]["removed"] is False


# ---------------------------------------------------------------------------
# assert
# ---------------------------------------------------------------------------


def test_assert_reads_a_patch_that_no_scan_has_taken(console: _Session):
    console.say("patch Level 5")
    assert console.say("get Level")["body"]["result"] == "Level = 5"
    said = console.say("assert Level == 5")
    assert said["success"] is True, said.get("message")
    assert said["body"]["result"] == "assert ok: Level = 5"


def test_assert_reads_a_force(console: _Session):
    console.say("force Button true")
    said = console.say("assert Button == true")
    assert said["success"] is True, said.get("message")


def test_assert_fails_on_the_value_that_get_shows(console: _Session):
    console.say("patch Level 5")
    said = console.say("assert Level == 0")
    assert said["message"] == "assert failed: Level = 5, expected 0"


def test_assert_reads_the_value_that_the_next_scan_reads(console: _Session):
    console.say("patch Level 5")
    console.say("force Button true")
    assert console.say("assert Latched == 0")["success"] is True
    console.say("step")
    assert console.say("assert Latched == 5")["success"] is True
    assert console.say("assert Light == true")["success"] is True


def test_assert_after_a_force_frame_matches_the_frame(console: _Session):
    messages = _request(
        console.adapter, console.out, "evaluate", {"expression": "force Button true"}
    )
    frame = _events(messages, "pyrungScanFrame")[-1]
    assert frame["trace"]["forces"] == {"Button": True}
    assert console.say("assert Button == true")["success"] is True


def _literal(value: Any) -> str:
    return str(value).lower() if isinstance(value, bool) else repr(value)


@pytest.mark.parametrize("scans", [0, 3])
@pytest.mark.parametrize("name", ["sys.always_on", "sys.first_scan", "sys.scan_counter"])
def test_assert_reads_a_system_tag_as_get_shows_it(console: _Session, name: str, scans: int):
    for _ in range(scans):
        console.say("step")
    shown = console.say(f"get {name}")
    assert shown["success"] is True, shown.get("message")
    value = console.runner.live_value(name)
    assert shown["body"]["result"] == f"{name} = {value!r}"

    said = console.say(f"assert {name} == {_literal(value)}")
    assert said["success"] is True, said.get("message")
    assert said["body"]["result"] == f"assert ok: {name} = {value!r}"
