"""Tests for the pyrung-live server and client."""

from __future__ import annotations

import io
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.adapter import DAPAdapter
from pyrung.dap.cancel import CancelToken
from pyrung.dap.live import _build_command_epilog, list_sessions, send_command
from pyrung.dap.protocol import read_message

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _drain_messages(stream: io.BytesIO) -> list[dict[str, Any]]:
    data = stream.getvalue()
    reader = io.BytesIO(data)
    messages: list[dict[str, Any]] = []
    while True:
        message = read_message(reader)
        if message is None:
            break
        messages.append(message)
    stream.seek(0)
    stream.truncate(0)
    return messages


def _send_request(
    adapter: DAPAdapter,
    out_stream: io.BytesIO,
    *,
    seq: int,
    command: str,
    arguments: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    adapter.handle_request(
        {"seq": seq, "type": "request", "command": command, "arguments": arguments or {}}
    )
    return _drain_messages(out_stream)


def _runner_script() -> str:
    return (
        "from pyrung.core import Bool, Int, PLC, Program, rung, out, copy\n"
        "\n"
        "button = Bool('Button')\n"
        "light = Bool('Light')\n"
        "counter = Int('Counter')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(button):\n"
        "        out(light)\n"
        "    with rung():\n"
        "        copy(0, counter)\n"
        "\n"
        "runner = PLC(prog, dt=0.010)\n"
    )


def _setup_with_session(tmp_path: Path, session_name: str) -> tuple[DAPAdapter, io.BytesIO]:
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script_path = tmp_path / "logic.py"
    script_path.write_text(_runner_script(), encoding="utf-8")
    _send_request(
        adapter,
        out_stream,
        seq=1,
        command="launch",
        arguments={"program": str(script_path), "session": session_name},
    )
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)
    return adapter, out_stream


@pytest.fixture()
def live_session(tmp_path: Path):
    """Yield (adapter, out_stream, session_name) with a running LiveServer."""
    session_name = f"test_{id(tmp_path)}"
    adapter, out_stream = _setup_with_session(tmp_path, session_name)
    yield adapter, out_stream, session_name
    if adapter._live_server is not None:
        adapter._live_server.stop()


@pytest.fixture()
def slow_verb():
    """Register a `slowtest` verb that blocks under the state lock until cancelled.

    It polls the cancel token as `run` does, but it can only end by a stop.
    """
    from pyrung.dap import console as console_mod

    started = threading.Event()

    @console_mod.register("slowtest", usage="slowtest", group="")
    def _cmd_slowtest(adapter: Any, _expression: str) -> console_mod.ConsoleResult:
        started.set()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if adapter._cancel.requested:
                return console_mod.ConsoleResult("ended early (stopped)")
            time.sleep(0.01)
        return console_mod.ConsoleResult("completed")

    yield started
    console_mod._REGISTRY.pop("slowtest", None)


# ---------------------------------------------------------------------------
# Server lifecycle
# ---------------------------------------------------------------------------


def test_cli_help_includes_capture_commands():
    help_text = _build_command_epilog()
    assert "capture:" in help_text
    assert "record <action> | record stop" in help_text


@pytest.mark.parametrize(
    ("arguments", "line"),
    [
        pytest.param(["why", "Running", "Fault"], "why Running Fault", id="why"),
        pytest.param(
            ["run", "until", "Light == 1", "within", "5"],
            "run until Light == 1 within 5",
            id="run until",
        ),
        pytest.param(["run", "500 ms"], "run 500 ms", id="run duration"),
        pytest.param(
            ["mode", "run", '{"forces": {"Button": true}}'],
            'mode run {"forces": {"Button": true}}',
            id="mode json",
        ),
        pytest.param(["reload", '{"plan": [1, 2]}'], 'reload {"plan": [1, 2]}', id="reload json"),
        pytest.param(['force "Start PB" true'], 'force "Start PB" true', id="whole line"),
    ],
)
def test_the_shell_arguments_reach_the_session_joined_by_spaces(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str], line: str
):
    import pyrung.dap.live as live_mod

    sent: list[str] = []

    def _send(_session: str, command: str, **_kwargs: Any) -> tuple[bool, str]:
        sent.append(command)
        return True, ""

    monkeypatch.setattr(live_mod, "send_command", _send)
    monkeypatch.setattr("sys.argv", ["pyrung live", "-s", "any", *arguments])
    try:
        live_mod.main()
    except SystemExit as exc:
        assert exc.code in (None, 0)
    assert sent == [line]


class TestServerLifecycle:
    def test_server_starts_on_launch(self, live_session: Any):
        adapter, _out, session_name = live_session
        assert adapter._live_server is not None
        assert adapter._live_server._session_name == session_name

    def test_session_name_defaults_to_stem(self, tmp_path: Path):
        out_stream = io.BytesIO()
        adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
        script_path = tmp_path / "my_program.py"
        script_path.write_text(_runner_script(), encoding="utf-8")
        _send_request(
            adapter,
            out_stream,
            seq=1,
            command="launch",
            arguments={"program": str(script_path)},
        )
        assert adapter._live_server._session_name == "my_program"
        adapter._live_server.stop()

    def test_server_stops_on_disconnect(self, tmp_path: Path):
        session_name = f"test_disconnect_{id(tmp_path)}"
        adapter, out_stream = _setup_with_session(tmp_path, session_name)
        assert adapter._live_server is not None
        _send_request(adapter, out_stream, seq=10, command="disconnect")
        assert adapter._live_server is None


# ---------------------------------------------------------------------------
# Client ↔ Server communication
# ---------------------------------------------------------------------------


class TestClientServer:
    def test_send_command_success(self, live_session: Any):
        _adapter, _out, session_name = live_session
        ok, text = send_command(session_name, "help")
        assert ok is True
        assert "execution:" in text

    def test_simplified_says_why_a_tag_has_no_form(self, live_session: Any):
        _adapter, _out, session_name = live_session
        ok, text = send_command(session_name, "simplified Counter")
        assert ok is True
        assert text.strip() == (
            "Counter has no simplified form. Its type is Int, and only a Bool has a form."
        )

    def test_send_step_command(self, live_session: Any):
        _adapter, _out, session_name = live_session
        ok, text = send_command(session_name, "step 2")
        assert ok is True
        assert "Stepped" in text
        assert "scan" in text.lower()

    def test_send_command_accepts_on_progress(self, live_session: Any):
        # ClickNick's console imports it from pyrung.live and passes on_progress.
        from pyrung.live import send_command

        adapter, _out, session_name = live_session
        ok, text = send_command(session_name, "force Button true", on_progress=lambda _text: None)
        assert (ok, text) == send_command(session_name, "force Button true")
        assert ok is True
        assert adapter._runner.forces["Button"] is True

    def test_send_force_command(self, live_session: Any):
        adapter, _out, session_name = live_session
        ok, text = send_command(session_name, "force Button true")
        assert ok is True
        assert adapter._runner.forces["Button"] is True

    def test_send_invalid_command(self, live_session: Any):
        _adapter, _out, session_name = live_session
        ok, text = send_command(session_name, "nonexistent_verb")
        assert ok is False
        assert "Unknown command" in text

    def test_a_failed_replay_answers_as_an_error(self, live_session: Any, tmp_path: Path):
        _adapter, _out, session_name = live_session
        transcript = tmp_path / "session.txt"
        transcript.write_text("step\nbadcommand xyz\n", encoding="utf-8")
        ok, text = send_command(session_name, f"replay {transcript}")
        assert ok is False
        assert text.startswith("Replay error at line 2: ")

    def test_a_failed_replay_stops_a_chain(
        self,
        live_session: Any,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ):
        from pyrung.dap.live import main

        adapter, _out, session_name = live_session
        transcript = tmp_path / "session.txt"
        transcript.write_text("badcommand xyz\n", encoding="utf-8")
        monkeypatch.setattr(
            "sys.argv",
            ["pyrung live", "-s", session_name, f"replay {transcript}; force Button true"],
        )
        with pytest.raises(SystemExit) as exc_info:
            main()
        assert exc_info.value.code == 1
        assert "Replay error at line 1" in capsys.readouterr().out
        assert "Button" not in adapter._runner.forces

    def test_send_empty_command(self, live_session: Any):
        _adapter, _out, session_name = live_session
        ok, text = send_command(session_name, "")
        assert ok is False

    def test_multiple_sequential_connections(self, live_session: Any):
        _adapter, _out, session_name = live_session
        for i in range(3):
            ok, text = send_command(session_name, "help")
            assert ok is True, f"connection {i} failed"

    def test_connection_refused_for_bad_session(self):
        with pytest.raises((ConnectionRefusedError, FileNotFoundError)):
            send_command("nonexistent_session_xyz", "help")


# ---------------------------------------------------------------------------
# Cooperative cancellation
# ---------------------------------------------------------------------------


class TestCancelToken:
    def test_a_request_holds_until_the_reset(self):
        token = CancelToken()
        assert token.requested is False
        token.request()
        assert token.requested is True
        token.reset()
        assert token.requested is False


class TestStopCommand:
    def test_stop_with_nothing_running(self, live_session: Any):
        _adapter, _out, session_name = live_session
        ok, text = send_command(session_name, "stop")
        assert ok is True
        assert text == "Nothing running."

    def test_stop_cancels_inflight_command(self, live_session: Any, slow_verb: threading.Event):
        _adapter, _out, session_name = live_session
        result: dict[str, Any] = {}

        def _run() -> None:
            ok, text = send_command(session_name, "slowtest")
            result["ok"], result["text"] = ok, text

        worker = threading.Thread(target=_run, daemon=True)
        worker.start()
        assert slow_verb.wait(5.0), "slowtest never started"

        # The command now holds _state_lock. This must still be answered.
        ok, text = send_command(session_name, "stop")
        assert ok is True
        assert "Stop requested" in text
        assert "slowtest" in text

        worker.join(5.0)
        assert not worker.is_alive(), "cancelled command did not unwind"
        assert result["ok"] is True
        assert result["text"] == "ended early (stopped)"

    def test_session_usable_after_cancel(self, live_session: Any, slow_verb: threading.Event):
        _adapter, _out, session_name = live_session

        worker = threading.Thread(
            target=lambda: send_command(session_name, "slowtest"), daemon=True
        )
        worker.start()
        assert slow_verb.wait(5.0)
        send_command(session_name, "stop")
        worker.join(5.0)
        assert not worker.is_alive()

        # The stale stop flag must not poison the next command.
        ok, text = send_command(session_name, "step 1")
        assert ok is True, text
        assert "Stepped" in text

    @pytest.mark.parametrize("command", ["run 10m", "run 1000000", "run until Light within 10m"])
    def test_stop_ends_a_run_and_keeps_its_scans(self, live_session: Any, command: str):
        adapter, _out, session_name = live_session
        result: dict[str, Any] = {}

        def _run() -> None:
            result["ok"], result["text"] = send_command(session_name, command)

        start_scan = adapter._runner.current_state.scan_id
        worker = threading.Thread(target=_run, daemon=True)
        worker.start()
        deadline = time.monotonic() + 5.0
        text = ""
        while time.monotonic() < deadline:
            _ok, text = send_command(session_name, "stop")
            if "Stop requested" in text:
                break
            time.sleep(0.01)
        assert "Stop requested" in text

        worker.join(10.0)
        assert not worker.is_alive(), f"{command} kept running after stop"
        assert result["ok"] is True, result["text"]
        assert "(stopped)" in result["text"]
        assert adapter._runner.current_state.scan_id > start_scan

    def test_a_stop_does_not_outlive_its_command(
        self, live_session: Any, slow_verb: threading.Event
    ):
        adapter, _out, session_name = live_session
        worker = threading.Thread(
            target=lambda: send_command(session_name, "slowtest"), daemon=True
        )
        worker.start()
        assert slow_verb.wait(5.0)
        send_command(session_name, "stop")
        worker.join(5.0)
        assert not worker.is_alive()
        assert adapter._cancel.requested is False

        # A run that does not go through `pyrung live`, such as ClickNick's evaluate path,
        # must run in full.
        from pyrung.dap.console import dispatch

        with adapter._state_lock:
            result = dispatch(adapter, "run 5")
        assert "Ran 5 scan(s)" in result.text
        assert "(stopped)" not in result.text

    def test_inflight_cleared_after_normal_completion(self, live_session: Any):
        _adapter, _out, session_name = live_session
        ok, _text = send_command(session_name, "step 1")
        assert ok is True
        ok, text = send_command(session_name, "stop")
        assert text == "Nothing running."


def _evaluate(expression: str, seq: int) -> dict[str, Any]:
    return {
        "seq": seq,
        "type": "request",
        "command": "evaluate",
        "arguments": {"expression": expression, "context": "repl"},
    }


def _response(messages: list[dict[str, Any]], seq: int) -> dict[str, Any]:
    return next(m for m in messages if m["type"] == "response" and m["request_seq"] == seq)


def _wait_until_running(adapter: DAPAdapter) -> None:
    deadline = time.monotonic() + 5.0
    while adapter._cancel._command is None:
        assert time.monotonic() < deadline, "the command never started"
        time.sleep(0.005)


class TestStopFromEitherChannel:
    """A stop sent over `pyrung live` or DAP evaluate ends a command sent over either."""

    def test_a_live_stop_ends_a_run_sent_by_evaluate(self, live_session: Any):
        adapter, out_stream, session_name = live_session
        start_scan = adapter._runner.current_state.scan_id
        worker = threading.Thread(
            target=lambda: adapter.handle_request(_evaluate("run 10m", seq=20)), daemon=True
        )
        worker.start()
        _wait_until_running(adapter)

        ok, text = send_command(session_name, "stop")
        assert (ok, text) == (True, "Stop requested (run 10m).")

        worker.join(10.0)
        assert not worker.is_alive(), "run 10m kept running after stop"
        response = _response(_drain_messages(out_stream), 20)
        assert response["success"] is True
        assert response["body"]["result"].endswith(" (stopped)")
        assert adapter._runner.current_state.scan_id > start_scan
        assert send_command(session_name, "stop") == (True, "Nothing running.")

    def test_an_evaluate_stop_ends_a_run_sent_by_live(self, live_session: Any):
        adapter, out_stream, session_name = live_session
        result: dict[str, Any] = {}

        def _run() -> None:
            result["ok"], result["text"] = send_command(session_name, "run 10m")

        worker = threading.Thread(target=_run, daemon=True)
        worker.start()
        _wait_until_running(adapter)

        # The run holds the state lock, and the stop must not wait for it.
        stop = threading.Thread(
            target=lambda: adapter.handle_request(_evaluate("stop", seq=21)), daemon=True
        )
        stop.start()
        stop.join(5.0)
        assert not stop.is_alive(), "the stop waited for the run"
        worker.join(10.0)
        assert not worker.is_alive(), "run 10m kept running after stop"
        assert result["ok"] is True, result["text"]
        assert result["text"].endswith(" (stopped)")
        response = _response(_drain_messages(out_stream), 21)
        assert response["body"]["result"] == "Stop requested (run 10m)."

    def test_a_live_stop_ends_a_step_sent_by_evaluate(self, live_session: Any):
        adapter, out_stream, session_name = live_session
        start_scan = adapter._runner.current_state.scan_id
        worker = threading.Thread(
            target=lambda: adapter.handle_request(_evaluate("step 1000000", seq=22)),
            daemon=True,
        )
        worker.start()
        _wait_until_running(adapter)

        ok, text = send_command(session_name, "stop")
        assert (ok, text) == (True, "Stop requested (step 1000000).")

        worker.join(10.0)
        assert not worker.is_alive(), "step 1000000 kept running after stop"
        response = _response(_drain_messages(out_stream), 22)
        assert response["success"] is True
        assert response["body"]["result"].endswith(" (stopped)")
        # The step ends between scans, with every scan that it ran committed.
        assert adapter._current_scan_id is None
        assert adapter._runner.current_state.scan_id > start_scan
        assert send_command(session_name, "stop") == (True, "Nothing running.")

    def test_a_live_stop_ends_a_step_sent_by_live(self, live_session: Any):
        adapter, _out_stream, session_name = live_session
        start_scan = adapter._runner.current_state.scan_id
        result: dict[str, Any] = {}

        def _step() -> None:
            result["ok"], result["text"] = send_command(session_name, "step 1000000")

        worker = threading.Thread(target=_step, daemon=True)
        worker.start()
        _wait_until_running(adapter)

        ok, text = send_command(session_name, "stop")
        assert (ok, text) == (True, "Stop requested (step 1000000).")

        worker.join(10.0)
        assert not worker.is_alive(), "step 1000000 kept running after stop"
        assert result["ok"] is True, result["text"]
        assert result["text"].endswith(" (stopped)")
        assert adapter._current_scan_id is None
        assert adapter._runner.current_state.scan_id > start_scan

    def test_a_live_stop_ends_a_replay_sent_by_evaluate(self, live_session: Any, tmp_path: Path):
        adapter, out_stream, session_name = live_session
        recording = tmp_path / "long.rec"
        recording.write_text("step 1000000\nstep 1000000\nstep 1000000\n", encoding="utf-8")
        line = f"replay {recording}"
        worker = threading.Thread(
            target=lambda: adapter.handle_request(_evaluate(line, seq=23)), daemon=True
        )
        worker.start()
        _wait_until_running(adapter)

        assert send_command(session_name, "stop") == (True, f"Stop requested ({line}).")

        worker.join(10.0)
        assert not worker.is_alive(), "the replay kept running after stop"
        response = _response(_drain_messages(out_stream), 23)
        assert response["success"] is True
        # The stop ends the first line, and the replay runs none of the rest.
        result = response["body"]["result"]
        assert result.startswith("Replayed 1/3 command(s)")
        assert result.endswith("with 2 command(s) left (stopped)")
        assert adapter._current_scan_id is None

    def test_a_live_stop_ends_a_replay_sent_by_live(self, live_session: Any, tmp_path: Path):
        adapter, _out_stream, session_name = live_session
        recording = tmp_path / "long.rec"
        recording.write_text("step 1000000\nstep 1000000\n", encoding="utf-8")
        result: dict[str, Any] = {}

        def _replay() -> None:
            result["ok"], result["text"] = send_command(session_name, f"replay {recording}")

        worker = threading.Thread(target=_replay, daemon=True)
        worker.start()
        _wait_until_running(adapter)

        ok, text = send_command(session_name, "stop")
        assert ok is True
        assert text == f"Stop requested (replay {recording})."

        worker.join(10.0)
        assert not worker.is_alive(), "the replay kept running after stop"
        assert result["ok"] is True, result["text"]
        assert result["text"].startswith("Replayed 1/2 command(s)")
        assert result["text"].endswith("with 1 command(s) left (stopped)")

    def test_an_evaluate_stop_ends_a_run_sent_by_evaluate(self, live_session: Any):
        from pyrung.dap.protocol import write_message

        adapter, out_stream, _session_name = live_session
        read_fd, write_fd = os.pipe()
        adapter._in_stream = os.fdopen(read_fd, "rb")
        writer = os.fdopen(write_fd, "wb")
        loop = threading.Thread(target=adapter.run, daemon=True)
        loop.start()
        try:
            write_message(writer, _evaluate("run 10m", seq=30))
            writer.flush()
            _wait_until_running(adapter)
            # The main loop is busy with the run, so the reader thread must act on the stop.
            write_message(writer, _evaluate("stop", seq=31))
            writer.flush()
        finally:
            writer.close()
        loop.join(10.0)
        assert not loop.is_alive(), "run 10m kept running after stop"

        messages = _drain_messages(out_stream)
        assert _response(messages, 30)["body"]["result"].endswith(" (stopped)")
        assert _response(messages, 31)["body"]["result"] == "Stop requested (run 10m)."

    def test_an_evaluate_stop_with_nothing_running(self, live_session: Any):
        adapter, out_stream, _session_name = live_session
        adapter.handle_request(_evaluate("stop", seq=40))
        response = _response(_drain_messages(out_stream), 40)
        assert response["success"] is True
        assert response["body"]["result"] == "Nothing running."

    def test_a_live_stop_cancels_a_command_sent_by_evaluate(
        self, live_session: Any, slow_verb: threading.Event
    ):
        adapter, out_stream, session_name = live_session
        worker = threading.Thread(
            target=lambda: adapter.handle_request(_evaluate("slowtest", seq=50)), daemon=True
        )
        worker.start()
        assert slow_verb.wait(5.0)
        assert send_command(session_name, "stop") == (True, "Stop requested (slowtest).")
        worker.join(5.0)
        assert not worker.is_alive()
        response = _response(_drain_messages(out_stream), 50)
        # The same text as `pyrung live` answers.
        assert response["body"]["result"] == "ended early (stopped)"
        assert adapter._cancel.requested is False


# ---------------------------------------------------------------------------
# Session listing
# ---------------------------------------------------------------------------


class TestListSessions:
    def test_list_includes_active_session(self, live_session: Any):
        _adapter, _out, session_name = live_session
        sessions = list_sessions()
        assert session_name in sessions

    def test_list_excludes_stopped_session(self, tmp_path: Path):
        session_name = f"test_list_stop_{id(tmp_path)}"
        adapter, out_stream = _setup_with_session(tmp_path, session_name)
        assert adapter._live_server is not None
        adapter._live_server.stop()
        adapter._live_server = None
        sessions = list_sessions()
        assert session_name not in sessions
