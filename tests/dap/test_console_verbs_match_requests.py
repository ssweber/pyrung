"""Each console verb that changes the PLC accepts, refuses and reports as its request does.

A client can drive the session with console commands in place of the structured
requests.  So for each input, the verb must succeed or fail as the request does, with
the same message, the same change to the PLC and a body the client can read.
"""

from __future__ import annotations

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
def requests(tmp_path: Path) -> Any:
    session = _Session(tmp_path / "requests")
    yield session
    session.close()


def _verb_body(response: dict[str, Any]) -> dict[str, Any]:
    assert response["success"] is True, response.get("message")
    return {k: v for k, v in response["body"].items() if k not in _EVALUATE_FIELDS}


def _same_outcome(console_response: dict[str, Any], request_response: dict[str, Any]) -> None:
    assert console_response["success"] is request_response["success"]
    assert console_response.get("message") == request_response.get("message")


# ---------------------------------------------------------------------------
# force, unforce, clear_forces
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target", "typed", "value"),
    [
        pytest.param("rtc.apply_date", "true", True, id="writable system tag"),
        pytest.param("sys.always_on", "false", False, id="read-only system tag"),
        pytest.param("Nope", "1", 1, id="unknown tag"),
        pytest.param("Level", "hello", "hello", id="value the tag cannot hold"),
    ],
)
def test_force_refuses_what_the_request_refuses(
    console: _Session, requests: _Session, target: str, typed: str, value: Any
):
    said = console.say(f"force {target} {typed}")
    sent = requests.request("pyrungForce", {"tag": target, "value": value})
    assert said["success"] is False
    assert "Internal adapter error" not in said["message"]
    _same_outcome(said, sent)
    assert dict(console.runner.forces) == dict(requests.runner.forces) == {}


def test_a_force_on_a_system_tag_says_to_patch_it(console: _Session):
    said = console.say("force rtc.apply_date true")
    assert said["message"] == (
        "cannot force: Tag 'rtc.apply_date' is a system tag. You cannot force it. Patch it instead."
    )


def test_force_reports_the_value_held_and_every_force(console: _Session, requests: _Session):
    console.say("force Button true")
    body = _verb_body(console.say("force Level 9"))
    assert body == {"tag": "Level", "value": 9, "forces": {"Button": True, "Level": 9}}

    requests.request("pyrungForce", {"tag": "Button", "value": True})
    requests.request("pyrungForce", {"tag": "Level", "value": 9})
    assert requests.request("pyrungListForces")["body"]["forces"] == body["forces"]


def test_unforce_of_a_tag_with_no_force_does_nothing(console: _Session, requests: _Session):
    said = console.say("unforce Button")
    sent = requests.request("pyrungUnforce", {"tag": "Button"})
    _same_outcome(said, sent)
    assert said["body"]["result"] == "Button was not forced"
    assert _verb_body(said) == {"tag": "Button", "removed": False, "forces": {}}


def test_unforce_reports_the_force_it_removed(console: _Session):
    console.say("force Button true")
    console.say("force Level 3")
    said = console.say("unforce Button")
    assert said["body"]["result"] == "Removed force Button"
    assert _verb_body(said) == {"tag": "Button", "removed": True, "forces": {"Level": 3}}


def test_unforce_refuses_an_unknown_tag_as_the_request_does(console: _Session, requests: _Session):
    _same_outcome(console.say("unforce Nope"), requests.request("pyrungUnforce", {"tag": "Nope"}))


def test_clear_forces_reports_no_forces(console: _Session):
    console.say("force Button true")
    assert _verb_body(console.say("clear_forces")) == {"forces": {}}
    assert dict(console.runner.forces) == {}


# ---------------------------------------------------------------------------
# patch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "patches"),
    [
        pytest.param("patch sys.always_on false", {"sys.always_on": False}, id="read-only"),
        pytest.param("patch Nope 1", {"Nope": 1}, id="one unknown tag"),
        pytest.param("patch Level hello", {"Level": "hello"}, id="bad value"),
        pytest.param("patch Nope 1 Gone 2", {"Nope": 1, "Gone": 2}, id="only unknown tags"),
        pytest.param(
            "patch Button true Level hello",
            {"Button": True, "Level": "hello"},
            id="one bad value refuses every pair",
        ),
        pytest.param(
            "patch Button true Nope 1 sys.always_on false",
            {"Button": True, "Nope": 1, "sys.always_on": False},
            id="a read-only tag refuses every pair",
        ),
    ],
)
def test_patch_refuses_what_the_request_refuses(
    console: _Session, requests: _Session, line: str, patches: dict[str, Any]
):
    said = console.say(line)
    sent = requests.request("pyrungPatch", {"patches": patches})
    assert said["success"] is False
    assert "Internal adapter error" not in said["message"]
    _same_outcome(said, sent)
    assert console.runner.pending_patches == requests.runner.pending_patches == {}


def test_a_patch_of_one_unknown_tag_keeps_its_message(console: _Session, requests: _Session):
    said = console.say("patch Nope 1")
    assert said["message"] == "Unknown tag 'Nope'."
    sent = requests.request("pyrungPatch", {"tag": "Nope", "value": 1})
    _same_outcome(said, sent)


def test_a_patch_of_only_unknown_tags_names_them(console: _Session):
    assert console.say("patch Nope 1 Gone 2")["message"] == (
        "Unknown tags: Nope, Gone. Nothing was patched."
    )


def test_a_patch_of_several_tags_reaches_one_scan(console: _Session, requests: _Session):
    said = console.say("patch Button true Level 7")
    assert said["body"]["result"] == "Patched Button=True, Level=7"
    body = _verb_body(said)
    assert body == {
        "patched": {"Button": True, "Level": 7},
        "unreached": [],
        "pendingPatches": {"Button": True, "Level": 7},
    }
    sent = requests.request("pyrungPatch", {"patches": {"Button": True, "Level": 7}})
    assert sent["body"] == body

    console.say("step")
    state = console.runner.current_state
    assert state.scan_id == 1
    assert state.tags["Light"] is True
    assert state.tags["Latched"] == 7


def test_a_patch_skips_an_unknown_tag_and_applies_the_rest(console: _Session, requests: _Session):
    said = console.say("patch Button true Nope 1 Level 3")
    assert said["body"]["result"] == "Patched Button=True, Level=3\nSkipped unknown tag: Nope"
    body = _verb_body(said)
    assert body == {
        "patched": {"Button": True, "Level": 3},
        "unreached": ["Nope"],
        "pendingPatches": {"Button": True, "Level": 3},
    }
    sent = requests.request("pyrungPatch", {"patches": {"Button": True, "Nope": 1, "Level": 3}})
    assert sent["success"] is True
    assert sent["body"] == body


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
        "Put quotes around a value that holds a space."
    )
    assert console.runner.pending_patches == {}


def test_a_patch_that_names_a_tag_twice_is_refused(console: _Session):
    said = console.say("patch Level 1 Level 2")
    assert said["message"] == "patch names Level twice."
    assert console.runner.pending_patches == {}


def test_a_patch_that_names_one_tag_by_two_names_is_refused(tmp_path: Path):
    for side in ("console", "request"):
        (tmp_path / side).mkdir()
    adapters = [_launch(tmp_path / side, _CLICK_PROGRAM) for side in ("console", "request")]
    try:
        (console_adapter, console_out), (request_adapter, request_out) = adapters
        said = _response(
            _request(
                console_adapter,
                console_out,
                "evaluate",
                {"expression": "patch Start_PB true Motor true X001 false"},
            )
        )
        sent = _response(
            _request(
                request_adapter,
                request_out,
                "pyrungPatch",
                {"patches": {"Start_PB": True, "Motor": True, "X001": False}},
            )
        )
        assert said["message"] == "Start_PB and X001 both name the tag Start_PB. Patch it once."
        _same_outcome(said, sent)
        for adapter, _out in adapters:
            assert adapter._runner is not None
            assert adapter._runner.pending_patches == {}
    finally:
        for adapter, out in adapters:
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
# mode and pyrungSetMode
# ---------------------------------------------------------------------------


def test_set_mode_skips_an_unknown_patch_and_enters_run(requests: _Session):
    requests.request("pyrungSetMode", {"mode": "stop"})
    sent = requests.request("pyrungSetMode", {"mode": "run", "patches": {"Level": 4, "Nope": 1}})
    assert sent["success"] is True, sent.get("message")
    assert sent["body"] == {
        "mode": "run",
        "forces": {},
        "pendingPatches": {"Level": 4},
        "unreached": ["Nope"],
    }
    assert requests.runner.mode == "run"


def test_set_mode_enters_run_when_every_patch_is_unknown(requests: _Session):
    requests.request("pyrungSetMode", {"mode": "stop"})
    sent = requests.request("pyrungSetMode", {"mode": "run", "patches": {"Nope": 1}})
    assert sent["success"] is True, sent.get("message")
    assert sent["body"]["unreached"] == ["Nope"]
    assert requests.runner.mode == "run"


def test_set_mode_still_refuses_an_unknown_force(requests: _Session):
    requests.request("pyrungSetMode", {"mode": "stop"})
    sent = requests.request("pyrungSetMode", {"mode": "run", "forces": {"Nope": 1}})
    assert sent["message"] == "Unknown tag 'Nope'."
    assert requests.runner.mode == "stop"


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"patches": {"Level": "hello", "Nope": 1}}, id="a bad patch value"),
        pytest.param({"forces": {"Button": True, "Level": "hello"}}, id="a bad force value"),
        pytest.param({"forces": {"sys.always_on": False}}, id="a read-only force"),
        pytest.param({"forces": {"rtc.apply_date": True}}, id="a system tag force"),
        pytest.param({"patches": {"Button": True, "sys.always_on": False}}, id="read-only patch"),
    ],
)
@pytest.mark.parametrize("start", ["stop", "run"])
def test_set_mode_that_refuses_a_value_changes_nothing(
    requests: _Session, start: str, overrides: dict[str, Any]
):
    requests.request("pyrungStepScan")
    requests.request("pyrungSetMode", {"mode": start})
    assert requests.request("pyrungForce", {"tag": "Latched", "value": 9})["success"] is True
    assert requests.request("pyrungPatch", {"tag": "Level", "value": 4})["success"] is True
    scan_id = requests.runner.current_state.scan_id
    target = "run" if start == "stop" else "stop"

    sent = requests.request("pyrungSetMode", {"mode": target, **overrides})
    assert sent["success"] is False
    runner = requests.runner
    assert runner.mode == start
    assert dict(runner.forces) == {"Latched": 9}
    assert runner.pending_patches == {"Level": 4}
    assert runner.current_state.scan_id == scan_id
    assert requests.adapter._pending_stop is False


def test_set_mode_from_stop_that_refuses_a_value_stays_in_stop(requests: _Session):
    requests.request("pyrungSetMode", {"mode": "stop"})
    sent = requests.request(
        "pyrungSetMode", {"mode": "run", "forces": {"Button": True, "Level": "hello"}}
    )
    assert (
        sent["message"] == "cannot force Level: force() of Level: INT holds a number, not 'hello'"
    )
    assert requests.runner.mode == "stop"
    assert dict(requests.runner.forces) == {}


def test_mode_returns_the_body_that_the_request_returns(console: _Session, requests: _Session):
    for typed in ("stop", "run"):
        console.say("patch Level 2")
        requests.request("pyrungPatch", {"tag": "Level", "value": 2})
        said = console.say(f"mode {typed}")
        sent = requests.request("pyrungSetMode", {"mode": typed})
        assert _verb_body(said) == sent["body"]
    assert _verb_body(console.say("mode"))["mode"] == "run"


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
# speed
# ---------------------------------------------------------------------------


def test_speed_returns_the_body_that_the_request_returns(console: _Session, requests: _Session):
    said = console.say("speed 2")
    sent = requests.request("pyrungSetSpeed", {"speed": 2})
    assert _verb_body(said) == sent["body"] == {"speed": 2.0}
    assert _verb_body(console.say("speed max")) == {"speed": 0.0}


# ---------------------------------------------------------------------------
# monitor and unmonitor
# ---------------------------------------------------------------------------


def test_monitor_returns_the_body_that_the_request_returns(console: _Session, requests: _Session):
    said = console.say("monitor Light")
    sent = requests.request("pyrungAddMonitor", {"tag": "Light"})
    assert (
        _verb_body(said)
        == sent["body"]
        == {"id": sent["body"]["id"], "tag": "Light", "enabled": True}
    )

    monitor_id = _verb_body(said)["id"]
    removed = _verb_body(console.say("unmonitor Light"))
    assert removed == requests.request("pyrungRemoveMonitor", {"id": monitor_id})["body"]
    assert removed == {"id": monitor_id, "removed": True}


def test_unmonitor_of_a_tag_with_no_monitor_does_nothing(console: _Session, requests: _Session):
    said = console.say("unmonitor Light")
    sent = requests.request("pyrungRemoveMonitor", {"id": 999})
    _same_outcome(said, sent)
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
