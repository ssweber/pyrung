"""The VS Code Data View changes the PLC through console lines sent as DAP ``evaluate``.

The extension builds each line in ``editors/vscode/pyrung-debug/consoleCommands.js``.  The
lines in this file are the ones that its tests expect, so a change to one list needs the
same change to the other.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME
from pyrung.dap.console import _split_words
from pyrung.dap.live import send_command
from tests.dap.test_simulation import _events, _flush, _launch, _request, _response, _shutdown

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


class _Session:
    def __init__(self, tmp_path: Path, *, invalidated: bool = True, session: str | None = None):
        tmp_path.mkdir(exist_ok=True)
        self.folder = tmp_path
        launch_args = {"session": session} if session else {}
        self.adapter, self.out = _launch(tmp_path, _PROGRAM, **launch_args)
        self.send("initialize", {"supportsInvalidatedEvent": invalidated})

    @property
    def runner(self) -> Any:
        runner = self.adapter._runner
        assert runner is not None
        return runner

    def send(self, command: str, arguments: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return _request(self.adapter, self.out, command, arguments)

    def say(self, line: str) -> dict[str, Any]:
        return _response(self.send("evaluate", {"expression": line, "context": "repl"}))

    def ok(self, line: str) -> dict[str, Any]:
        response = self.say(line)
        assert response["success"] is True, response.get("message")
        return response["body"]

    def pause_mid_scan(self) -> None:
        """Step to the second rung of a scan, so the scan is open and not committed."""
        self.send("next")
        self.send("next")
        _flush(self.adapter, self.out)
        assert self.adapter._scan_gen is not None
        assert self.adapter._current_rung_index == 1

    def top_frame(self) -> str:
        frames = _response(self.send("stackTrace", {"threadId": 1}))["body"]["stackFrames"]
        return frames[0]["name"]

    def close(self) -> None:
        _shutdown(self.adapter, self.out)


@pytest.fixture
def session(tmp_path: Path) -> Any:
    opened = _Session(tmp_path / "view")
    yield opened
    opened.close()


# ---------------------------------------------------------------------------
# A recording keeps what the Data View does
# ---------------------------------------------------------------------------

#: Data View actions, as the extension sends them, with console steps between them.
_DATA_VIEW_LINES = [
    "force Button true",
    "step 1",
    'patch Level 5 Sep " "',
    "step 1",
    "unforce Button",
    "patch Button false",
    "step 1",
]


def test_a_recording_keeps_each_data_view_action_and_replays_the_same_scans(tmp_path: Path):
    first = _Session(tmp_path / "first")
    try:
        first.ok("record data_view")
        for line in _DATA_VIEW_LINES:
            first.ok(line)
        first.ok("record save")
        recording = first.folder / "data_view.rec"
        commands = [
            line
            for line in recording.read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")
        ]
        assert commands == _DATA_VIEW_LINES
        recorded = [dict(first.runner.history.at(i).tags) for i in first.runner.history.scan_ids()]
    finally:
        first.close()

    second = _Session(tmp_path / "second")
    try:
        second.ok(f'replay "{recording.as_posix()}"')
        replayed = [
            dict(second.runner.history.at(i).tags) for i in second.runner.history.scan_ids()
        ]
    finally:
        second.close()

    assert replayed == recorded
    assert recorded[-1]["Light"] is False
    assert recorded[-1]["Latched"] == 5
    assert recorded[-1]["SepSeen"] == " "


# ---------------------------------------------------------------------------
# A typed value reaches the verb unchanged
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "value"),
    [
        ("patch Sep true", True),
        ("patch Sep false", False),
        ("patch Sep 5", 5),
        ("patch Sep -2.5", -2.5),
        ("patch Sep 1e+21", 1e21),
        ('patch Sep "5"', "5"),
        ('patch Sep "true"', "true"),
        ('patch Sep " "', " "),
        ('patch Sep "a b"', "a b"),
        ("patch Sep '\"'", '"'),
        ("patch Sep 'say \"hi\" now'", 'say "hi" now'),
        ('patch Sep "\'"', "'"),
        ('patch Sep "it\'s""', "it's\""),
    ],
)
def test_patch_reads_each_quoted_word_back_as_the_typed_value(
    session: _Session, line: str, value: Any
):
    tag, word = _split_words(line)[1:]
    assert tag == "Sep"
    read = session.adapter._parse_literal(word)
    assert read == value
    assert type(read) is type(value)


@pytest.mark.parametrize(
    ("line", "request_value"),
    [
        ('patch Sep " "', " "),
        ("patch Sep '\"'", '"'),
        ('patch Sep "\'"', "'"),
        ('patch Sep "5"', "5"),
        ('patch Sep "a b"', "a b"),
        ("patch Level 7", 7),
    ],
)
def test_a_quoted_patch_does_what_the_request_did(
    tmp_path: Path, session: _Session, line: str, request_value: Any
):
    target = line.split()[1]
    requests = _Session(tmp_path / "requests")
    try:
        said = session.say(line)
        sent = _response(requests.send("pyrungPatch", {"tag": target, "value": request_value}))
        assert said["success"] is sent["success"]
        assert said.get("message") == sent.get("message")
        assert dict(session.runner.pending_patches) == dict(requests.runner.pending_patches)
    finally:
        requests.close()


@pytest.mark.parametrize(
    ("line", "request_value"),
    [
        ('force Sep "\'"', "'"),
        ('force Sep "it\'s "a""', 'it\'s "a"'),
        ('force Sep "5"', "5"),
        ("force Level 9", 9),
    ],
)
def test_force_reads_the_rest_of_its_line_inside_double_quotes(
    tmp_path: Path, session: _Session, line: str, request_value: Any
):
    target = line.split()[1]
    requests = _Session(tmp_path / "requests")
    try:
        said = session.say(line)
        sent = _response(requests.send("pyrungForce", {"tag": target, "value": request_value}))
        assert said["success"] is sent["success"]
        assert said.get("message") == sent.get("message")
        assert dict(session.runner.forces) == dict(requests.runner.forces)
    finally:
        requests.close()


# ---------------------------------------------------------------------------
# Write all with a tag that the program does not have
# ---------------------------------------------------------------------------


def test_write_all_with_an_unknown_tag_applies_the_rest_and_names_it(session: _Session):
    body = session.ok("patch Button true Nope 1")
    assert body["unreached"] == ["Nope"]
    assert body["patched"] == {"Button": True}
    assert dict(session.runner.pending_patches) == {"Button": True}


# ---------------------------------------------------------------------------
# The system hint
# ---------------------------------------------------------------------------


def test_every_tag_with_the_system_hint_refuses_a_force(session: _Session):
    session.ok("step 1")
    session.send("next")
    trace = _events(session.send("next"), "pyrungTrace")[-1]
    hints = trace["tagHints"]
    system = sorted(name for name, hint in hints.items() if hint.get("system"))
    assert system == sorted(SYSTEM_TAGS_BY_NAME)
    assert "system" not in hints.get("Button", {})
    for name in system:
        refused = session.say(f"force {name} true")
        assert refused["success"] is False
        assert refused["message"].startswith("cannot force: Tag ")
    # Patch stays where the runner allows it.
    assert session.ok("patch rtc.apply_date true")["patched"] == {"rtc.apply_date": True}


# ---------------------------------------------------------------------------
# The call stack after a change drops the paused scan
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setup", "line"),
    [
        (None, "force Light true"),
        ("force Light true", "unforce Light"),
        ("force Light true", "clear_forces"),
        (None, "patch Level 3"),
        (None, 'patch Sep "a"'),
    ],
)
def test_a_change_that_drops_the_paused_scan_sends_one_invalidated_and_no_stop(
    session: _Session, setup: str | None, line: str
):
    if setup:
        session.ok(setup)
    session.pause_mid_scan()
    assert session.top_frame() == "Rung 2"

    messages = session.send("evaluate", {"expression": line, "context": "repl"})

    assert _response(messages)["success"] is True
    assert _events(messages, "invalidated") == [{"areas": ["stacks"], "threadId": 1}]
    assert _events(messages, "stopped") == []
    assert session.top_frame() == "Rung 1"
    # The event goes out once, not again with the next command.
    assert _events(session.send("evaluate", {"expression": "get Light"}), "invalidated") == []


def test_a_force_request_that_drops_the_paused_scan_sends_invalidated_too(session: _Session):
    session.pause_mid_scan()
    messages = session.send("pyrungForce", {"tag": "Light", "value": True})
    assert _events(messages, "invalidated") == [{"areas": ["stacks"], "threadId": 1}]
    assert _events(messages, "stopped") == []


def test_a_change_that_keeps_the_paused_scan_sends_no_invalidated(session: _Session):
    session.ok("force Light true")
    session.pause_mid_scan()
    messages = session.send("evaluate", {"expression": "force Light true"})
    assert session.adapter._scan_gen is not None
    assert _events(messages, "invalidated") == []


def test_a_change_with_no_scan_open_sends_no_invalidated(session: _Session):
    assert session.adapter._scan_gen is None
    messages = session.send("evaluate", {"expression": "force Light true"})
    assert _events(messages, "invalidated") == []


def test_a_client_that_did_not_ask_for_invalidated_gets_none(tmp_path: Path):
    quiet = _Session(tmp_path / "quiet", invalidated=False)
    try:
        quiet.pause_mid_scan()
        messages = quiet.send("evaluate", {"expression": "force Light true"})
        assert quiet.adapter._scan_gen is None
        assert _events(messages, "invalidated") == []
    finally:
        quiet.close()


def test_a_replay_that_drops_the_paused_scan_sends_its_stop_and_no_invalidated(
    session: _Session,
):
    recording = session.folder / "force_then_step.rec"
    recording.write_text("# program: logic.py\nforce Light true\nstep 1\n", encoding="utf-8")
    session.pause_mid_scan()

    messages = session.send(
        "evaluate", {"expression": f'replay "{recording.as_posix()}"', "context": "repl"}
    )

    assert _response(messages)["success"] is True
    assert len(_events(messages, "stopped")) == 1
    assert _events(messages, "invalidated") == []


def test_a_replay_that_drops_the_paused_scan_and_fails_sends_its_queued_stop_only(
    session: _Session,
):
    recording = session.folder / "force_step_fail.rec"
    recording.write_text(
        "# program: logic.py\nforce Light true\nstep 1\nnot_a_command\n", encoding="utf-8"
    )
    session.pause_mid_scan()

    answer = session.send(
        "evaluate", {"expression": f'replay "{recording.as_posix()}"', "context": "repl"}
    )
    queued = _flush(session.adapter, session.out)

    assert _response(answer)["success"] is False
    assert _events(answer, "invalidated") == []
    assert len(_events(queued, "stopped")) == 1
    assert _events(queued, "invalidated") == []


def test_a_thread_sends_invalidated_only_for_the_scan_its_own_command_dropped(
    session: _Session,
):
    session.pause_mid_scan()
    adapter = session.adapter
    with adapter._state_lock:
        adapter._mark_stack_stale_locked()
    taken: list[bool] = []

    def other_thread() -> None:
        with adapter._state_lock:
            taken.append(adapter._take_stale_stack_locked())

    worker = threading.Thread(target=other_thread)
    worker.start()
    worker.join()

    assert taken == [False]
    with adapter._state_lock:
        assert adapter._take_stale_stack_locked() is True


def test_a_change_through_pyrung_live_sends_one_invalidated(tmp_path: Path):
    live = _Session(tmp_path / "live", session="dataviewlive")
    try:
        live.pause_mid_scan()
        ok, text = send_command("dataviewlive", "force Light true")
        assert ok, text
        messages = _flush(live.adapter, live.out)
        assert _events(messages, "invalidated") == [{"areas": ["stacks"], "threadId": 1}]
        assert _events(messages, "stopped") == []
        assert live.top_frame() == "Rung 1"
    finally:
        live.close()
