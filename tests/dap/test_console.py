"""Tests for the DAP console command dispatcher."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from pyrung.core import AvoidCheckError
from pyrung.dap.adapter import DAPAdapter
from pyrung.dap.protocol import read_message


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


def _write_script(tmp_path: Path, name: str, content: str) -> Path:
    script_path = tmp_path / name
    script_path.write_text(content, encoding="utf-8")
    return script_path


def _single_response(messages: list[dict[str, Any]]) -> dict[str, Any]:
    responses = [msg for msg in messages if msg.get("type") == "response"]
    assert len(responses) == 1
    return responses[0]


def _stopped_events(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [msg for msg in messages if msg.get("type") == "event" and msg.get("event") == "stopped"]


def _runner_script(*, dt: float = 0.010) -> str:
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
        f"runner = PLC(prog, dt={dt!r})\n"
    )


def _how_script() -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, out, latch\n"
        "\n"
        "start = Bool('Start', external=True)\n"
        "running = Bool('Running')\n"
        "done = Bool('Done')\n"
        "\n"
        "with Program() as prog:\n"
        "    with rung(start):\n"
        "        latch(running)\n"
        "    with rung(running):\n"
        "        out(done)\n"
        "\n"
        "runner = PLC(prog, dt=0.010)\n"
    )


def _how_multi_avoid_script() -> str:
    """``Filling`` reachable via three OR levers — the union-avoid shape."""
    return (
        "from pyrung.core import Bool, Int, PLC, Program, rung, Or, copy, out\n"
        "\n"
        "a = Bool('A', external=True)\n"
        "b = Bool('B', external=True)\n"
        "c = Bool('C', external=True)\n"
        "step = Int('Step', default=1)\n"
        "filling = Bool('Filling')\n"
        "\n"
        "with Program() as prog:\n"
        "    with rung(Or(a, b, c)):\n"
        "        copy(2, step)\n"
        "    with rung(step == 2):\n"
        "        out(filling)\n"
        "\n"
        "runner = PLC(prog, dt=0.010)\n"
    )


def _setup_how_multi_avoid(tmp_path: Path) -> tuple[DAPAdapter, io.BytesIO]:
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic_multi_avoid.py", _how_multi_avoid_script())
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)
    return adapter, out_stream


def _compound_script() -> str:
    """Mode change resets the step sequencer — the compound-goal shape."""
    return (
        "from pyrung.core import Bool, Int, PLC, Program, rung, copy\n"
        "\n"
        "go1 = Bool('Go1', external=True)\n"
        "go2 = Bool('Go2', external=True)\n"
        "mode_btn = Bool('ModeBtn', external=True)\n"
        "mode = Int('Mode')\n"
        "step = Int('Step')\n"
        "\n"
        "with Program() as prog:\n"
        "    with rung(go1, step == 0):\n"
        "        copy(1, step)\n"
        "    with rung(go2, step == 1):\n"
        "        copy(2, step)\n"
        "    with rung(mode_btn, mode == 0):\n"
        "        copy(2, mode)\n"
        "        copy(0, step)\n"
        "\n"
        "runner = PLC(prog, dt=0.010)\n"
    )


def _setup_compound(tmp_path: Path) -> tuple[DAPAdapter, io.BytesIO]:
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic_compound.py", _compound_script())
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)
    return adapter, out_stream


def _setup_how(tmp_path: Path) -> tuple[DAPAdapter, io.BytesIO]:
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic_how.py", _how_script())
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)
    return adapter, out_stream


def _setup(tmp_path: Path, *, dt: float = 0.010) -> tuple[DAPAdapter, io.BytesIO]:
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script(dt=dt))
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)
    return adapter, out_stream


def _repl(
    adapter: DAPAdapter, out_stream: io.BytesIO, expression: str, *, seq: int = 10
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    messages = _send_request(
        adapter,
        out_stream,
        seq=seq,
        command="evaluate",
        arguments={"expression": expression, "context": "repl"},
    )
    response = _single_response(messages)
    stopped = _stopped_events(messages)
    return response, stopped


# ---------------------------------------------------------------------------
# Existing verbs (regression)
# ---------------------------------------------------------------------------


class TestForceVerbs:
    def test_force(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "force Button true")
        assert resp["success"] is True
        assert adapter._runner.forces["Button"] is True

    def test_unforce(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        _repl(adapter, out, "force Button true", seq=10)
        resp, _ = _repl(adapter, out, "unforce Button", seq=11)
        assert resp["success"] is True
        assert "Button" not in adapter._runner.forces

    def test_clear_forces(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        _repl(adapter, out, "force Button true", seq=10)
        resp, _ = _repl(adapter, out, "clear_forces", seq=11)
        assert resp["success"] is True
        assert dict(adapter._runner.forces) == {}

    def test_force_says_what_the_tag_holds(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "force Counter 99999", seq=10)
        assert resp["body"]["result"] == "Forced Counter=32767"
        resp, _ = _repl(adapter, out, "force Counter 3.7", seq=11)
        assert resp["body"]["result"] == "Forced Counter=3"
        resp, _ = _repl(adapter, out, "force Button 1", seq=12)
        assert resp["body"]["result"] == "Forced Button=True"
        resp, _ = _repl(adapter, out, "force Counter abc", seq=13)
        assert resp["success"] is False
        assert "INT holds a number" in resp["message"]


# ---------------------------------------------------------------------------
# Patch
# ---------------------------------------------------------------------------


class TestPatch:
    def test_patch_sets_value(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "patch Button true")
        assert resp["success"] is True
        assert "Patched" in resp["body"]["result"]

    def test_patch_says_what_the_tag_will_hold(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "patch Counter 99999", seq=10)
        assert resp["body"]["result"] == "Patched Counter=32767"
        resp, _ = _repl(adapter, out, "patch Button 0", seq=11)
        assert resp["body"]["result"] == "Patched Button=False"

    def test_patch_missing_args(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "patch Button")
        assert resp["success"] is False


# ---------------------------------------------------------------------------
# Step
# ---------------------------------------------------------------------------


class TestStep:
    def test_step_one(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        scan_before = adapter._runner.current_state.scan_id
        resp, stopped = _repl(adapter, out, "step")
        assert resp["success"] is True
        assert "1 scan(s)" in resp["body"]["result"]
        assert adapter._runner.current_state.scan_id == scan_before + 1
        assert len(stopped) >= 1

    def test_step_n(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        scan_before = adapter._runner.current_state.scan_id
        resp, stopped = _repl(adapter, out, "step 5")
        assert resp["success"] is True
        assert "5 scan(s)" in resp["body"]["result"]
        assert adapter._runner.current_state.scan_id == scan_before + 5
        assert len(stopped) >= 1

    def test_step_bad_count(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "step abc")
        assert resp["success"] is False

    def test_step_zero(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "step 0")
        assert resp["success"] is False

    def test_step_emits_stopped_event(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        _, stopped = _repl(adapter, out, "step")
        assert len(stopped) >= 1
        assert stopped[0]["body"]["reason"] == "step"


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------


class TestRun:
    def test_run_cycles(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        scan_before = adapter._runner.current_state.scan_id
        resp, stopped = _repl(adapter, out, "run 10")
        assert resp["success"] is True
        assert "10 scan(s)" in resp["body"]["result"]
        assert adapter._runner.current_state.scan_id == scan_before + 10
        assert len(stopped) >= 1

    def test_run_duration(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        ts_before = adapter._runner.current_state.timestamp
        resp, stopped = _repl(adapter, out, "run 100ms")
        assert resp["success"] is True
        assert "scan(s)" in resp["body"]["result"]
        ts_after = adapter._runner.current_state.timestamp
        assert ts_after - ts_before >= 0.099
        assert len(stopped) >= 1

    def test_run_duration_with_split_unit(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        ts_before = adapter._runner.current_state.timestamp
        resp, stopped = _repl(adapter, out, "run 100 ms")
        assert resp["success"] is True
        ts_after = adapter._runner.current_state.timestamp
        assert ts_after - ts_before >= 0.099
        assert len(stopped) >= 1

    def test_run_duration_seconds(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        ts_before = adapter._runner.current_state.timestamp
        resp, _ = _repl(adapter, out, "run 1s")
        assert resp["success"] is True
        ts_after = adapter._runner.current_state.timestamp
        assert ts_after - ts_before >= 0.999

    def test_run_missing_spec(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "run")
        assert resp["success"] is False

    def test_run_bad_spec(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "run foobar")
        assert resp["success"] is False


def _ticks_script() -> str:
    return (
        "from pyrung.core import Bool, Int, PLC, Program, rung, math, out\n"
        "\n"
        "ticks = Int('Ticks')\n"
        "done = Bool('Done')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        math(ticks + 1, ticks)\n"
        "    with rung(ticks >= 5):\n"
        "        out(done)\n"
        "\n"
        "runner = PLC(prog, dt=0.010)\n"
    )


def _setup_ticks(tmp_path: Path) -> tuple[DAPAdapter, io.BytesIO]:
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "ticks.py", _ticks_script())
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    return adapter, out_stream


class TestRunUntil:
    def test_run_until_stops_on_the_scan_the_condition_holds(self, tmp_path: Path):
        adapter, out = _setup_ticks(tmp_path)
        resp, stopped = _repl(adapter, out, "run until Done within 20")
        assert resp["success"] is True
        assert "Ran 5 scan(s)" in resp["body"]["result"]
        assert resp["body"]["result"].endswith(", Done is true")
        assert adapter._runner.current_state.tags["Ticks"] == 5
        assert [event["body"]["reason"] for event in stopped] == ["step"]

    def test_run_until_takes_a_comparison_and_a_duration(self, tmp_path: Path):
        adapter, out = _setup_ticks(tmp_path)
        resp, _ = _repl(adapter, out, "run until Ticks == 3 within 1 s")
        assert resp["success"] is True
        assert adapter._runner.current_state.tags["Ticks"] == 3

    def test_run_until_runs_no_scan_when_the_condition_already_holds(self, tmp_path: Path):
        adapter, out = _setup_ticks(tmp_path)
        resp, _ = _repl(adapter, out, "run until ~Done within 20")
        assert resp["success"] is True
        assert "Ran 0 scan(s)" in resp["body"]["result"]

    def test_run_until_fails_past_its_scan_count(self, tmp_path: Path):
        adapter, out = _setup_ticks(tmp_path)
        resp, _ = _repl(adapter, out, "run until Done within 3")
        assert resp["success"] is False
        assert resp["message"] == "run until: Done still false after 3 scan(s) (0.030s)"
        assert adapter._runner.current_state.tags["Ticks"] == 3

    def test_run_until_fails_past_its_duration(self, tmp_path: Path):
        adapter, out = _setup_ticks(tmp_path)
        resp, _ = _repl(adapter, out, "run until Ticks > 100 within 200ms")
        assert resp["success"] is False
        assert resp["message"].startswith("run until: Ticks > 100 still false after ")
        assert "(0.200s)" in resp["message"]

    def test_run_until_names_an_unknown_tag(self, tmp_path: Path):
        adapter, out = _setup_ticks(tmp_path)
        resp, _ = _repl(adapter, out, "run until Lamp within 20")
        assert resp["success"] is False
        assert resp["message"] == "Unknown tag or memory reference: Lamp"

    def test_run_until_needs_a_limit(self, tmp_path: Path):
        adapter, out = _setup_ticks(tmp_path)
        for text in ("run until", "run until Done", "run until within 20"):
            resp, _ = _repl(adapter, out, text)
            assert resp["success"] is False
            assert resp["message"].startswith("Usage: run until <expression> within")
        resp, _ = _repl(adapter, out, "run until Done within 0")
        assert resp["message"] == "The scan count must be 1 or more."
        resp, _ = _repl(adapter, out, "run until Done within soon")
        assert resp["message"] == (
            "Cannot read 'soon' as a scan count or a duration. "
            "Write a number such as 10, or a time such as 500ms."
        )

    def test_a_timed_out_run_until_stops_a_replay_at_its_line(self, tmp_path: Path):
        adapter, out = _setup_ticks(tmp_path)
        transcript = tmp_path / "session.txt"
        transcript.write_text(
            "run until Ticks == 2 within 5\nrun until Ticks == 1 within 5\nstep\n",
            encoding="utf-8",
        )
        resp, _ = _repl(adapter, out, f"replay {transcript}")
        assert resp["success"] is False
        message = resp["message"]
        assert "Replay error at line 2: run until: Ticks == 1 still false after 5 scan(s)" in (
            message
        )
        assert "Executed 1/3" in message

    def test_a_timed_out_run_until_queues_the_stop_for_the_scans_it_ran(self, tmp_path: Path):
        adapter, out = _setup_ticks(tmp_path)
        resp, stopped = _repl(adapter, out, "run until Done within 3")
        assert resp["success"] is False
        assert stopped == []
        adapter._drain_internal_events()
        assert [event["body"]["reason"] for event in _stopped_events(_drain_messages(out))] == [
            "step"
        ]


def _setup_failing_scan(tmp_path: Path) -> tuple[DAPAdapter, io.BytesIO]:
    # The third scan raises partway, after Ticks reaches 3.
    script = (
        "from pyrung.core import Int, PLC, Program, rung, math, system\n"
        "\n"
        "ticks = Int('Ticks')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        math(ticks + 1, ticks)\n"
        "    with rung(ticks >= 3):\n"
        "        math(ticks + 0, system.sys.scan_time_max_ms)  # read-only\n"
        "\n"
        "runner = PLC(prog, dt=0.010)\n"
    )
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    path = _write_script(tmp_path, "failing.py", script)
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(path)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    return adapter, out_stream


class TestAScanThatRaises:
    def _queued_stops(self, adapter: DAPAdapter, out: io.BytesIO) -> list[str]:
        adapter._drain_internal_events()
        return [event["body"]["reason"] for event in _stopped_events(_drain_messages(out))]

    def test_step_queues_a_stop_for_the_scans_it_ran(self, tmp_path: Path):
        adapter, out = _setup_failing_scan(tmp_path)
        resp, stopped = _repl(adapter, out, "step 5")
        assert resp["success"] is False
        assert stopped == []
        assert adapter._runner.current_state.scan_id == 2
        assert self._queued_stops(adapter, out) == ["step"]

    def test_run_queues_a_stop_for_the_scans_it_ran(self, tmp_path: Path):
        adapter, out = _setup_failing_scan(tmp_path)
        resp, _ = _repl(adapter, out, "run 5")
        assert resp["success"] is False
        assert self._queued_stops(adapter, out) == ["step"]

    def test_a_replay_whose_first_line_fails_queues_one_stop(self, tmp_path: Path):
        adapter, out = _setup_failing_scan(tmp_path)
        transcript = tmp_path / "session.txt"
        transcript.write_text("step 5\n", encoding="utf-8")
        resp, stopped = _repl(adapter, out, f"replay {transcript}")
        assert resp["success"] is False
        assert resp["message"].startswith("Replay error at line 1: ")
        assert stopped == []
        assert self._queued_stops(adapter, out) == ["step"]

    def test_a_step_that_fails_on_its_first_scan_queues_no_stop(self, tmp_path: Path):
        adapter, out = _setup_failing_scan(tmp_path)
        _repl(adapter, out, "step 2")
        resp, _ = _repl(adapter, out, "step")
        assert resp["success"] is False
        assert self._queued_stops(adapter, out) == []


# ---------------------------------------------------------------------------
# Cause / Effect / Recovers
# ---------------------------------------------------------------------------


class TestCausalVerbs:
    def test_cause_with_transition(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        _repl(adapter, out, "patch Button true", seq=10)
        _repl(adapter, out, "step", seq=11)
        resp, _ = _repl(adapter, out, "cause Light", seq=12)
        assert resp["success"] is True
        body = resp["body"]
        assert body["result"].startswith("Light False->True at scan ")
        assert body["cause"]["mode"] == "cause"
        assert body["cause"]["rungs"][0]["label"] == "r1"

    def test_a_crumb_of_cause_is_the_line_to_type_next(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        program = (
            "from pyrung.core import Bool, PLC, Program, out, rung\n"
            "enable, go = Bool('Main Enable', external=True), Bool('Go', external=True)\n"
            "with Program(strict=False) as prog:\n"
            "    with rung(enable, go):\n"
            "        out(Bool('Lamp'))\n"
            "runner = PLC(prog, dt=0.010)\n"
        )
        script = _write_script(tmp_path, "crumbs.py", program)
        _send_request(adapter, out, seq=4, command="launch", arguments={"program": str(script)})
        _drain_messages(out)
        lines = ("step", "patch 'Main Enable' true", "step", "patch Go true", "step")
        for seq, line in enumerate(lines, 10):
            _repl(adapter, out, line, seq=seq)
        body = _repl(adapter, out, "cause Lamp@3", seq=20)[0]["body"]
        crumb = 'same in scan 2: Main Enable (cause "Main Enable"@2)'
        assert crumb in body["result"]
        assert crumb in body["cause"]["rungs"][0]["lines"]
        back = _repl(adapter, out, 'cause "Main Enable"@2', seq=21)[0]["body"]
        assert back["result"].startswith("Main Enable False->True at scan 2  [cause]")
        why = _repl(adapter, out, "why Lamp", seq=22)[0]["body"]["result"]
        assert why.splitlines()[-1] == (
            '  to trace back: Lamp (cause Lamp@3), Go (cause Go@3), Main Enable (cause "Main Enable"@2)'
        )

    def test_cause_says_why_it_has_no_answer(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "cause Light")
        assert resp["success"] is True
        reason = "Light did not change in the scans that the history holds."
        assert resp["body"]["result"] == resp["body"]["reason"] == reason
        assert resp["body"]["cause"] is None
        reasons = {
            "cause sys.clock_1s": "sys.clock_1s is set by the PLC, not by a rung.",
            "cause sys.first_scan@1": "sys.first_scan is set by the PLC, not by a rung.",
            "cause rtc.second": "rtc.second is set by the PLC, not by a rung.",
            # A rung can write this one.
            "cause rtc.new_hour": "rtc.new_hour did not change in the scans that the history holds.",
            "cause sys.clock": "The program has no tag named sys.clock.",
        }
        for seq, (line, reason) in enumerate(reasons.items(), 20):
            assert _repl(adapter, out, line, seq=seq)[0]["body"]["result"] == reason

    def test_cause_missing_tag(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "cause")
        assert resp["success"] is False

    def test_effect(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        _repl(adapter, out, "patch Button true", seq=10)
        _repl(adapter, out, "step", seq=11)
        resp, _ = _repl(adapter, out, "effect Button", seq=12)
        assert resp["success"] is True

    def test_recovers(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "recovers Light")
        assert resp["success"] is True
        assert "recovers:" in resp["body"]["result"]

    @pytest.mark.parametrize(
        "line, hint",
        [
            (
                "cause Light to=false",
                "right after the tag, as in cause Motor@5 or cause Motor:false.",
            ),
            (
                "effect Button from=false",
                "right after the tag, as in effect Motor@5 or effect Motor:false.",
            ),
            ("Recovers Light Button", "in quotes. Usage: recovers <tag>"),
            ("upstream Light Button", "in quotes. Usage: upstream <tag>"),
            ("downstream Light Button", "in quotes. Usage: downstream <tag>"),
            ("simplified Light Button", "in quotes. Usage: simplified [tag]"),
            ("monitor Light Button", "in quotes. Usage: monitor <tag>"),
            ("unmonitor Light Button", "in quotes. Usage: unmonitor <tag>"),
        ],
    )
    def test_a_command_for_one_tag_refuses_more_words(self, tmp_path: Path, line: str, hint: str):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, line)
        assert resp["success"] is False
        message = resp["message"]
        assert message.startswith(f"{line.split()[0].lower()} takes one tag.")
        assert hint in message

    @pytest.mark.parametrize(
        "line, unused",
        [
            ("clear_forces Button", "Button"),
            ("autoreload stop", "stop"),
            ("autoreload off now", "now"),
            ("step 1 2", "2"),
            ("step 1 scan 2", "2"),
            ("run 1 2", "2"),
            ("run 10 ms extra", "extra"),
            ("run 10ms scans", "scans"),
            ("run until Light within 5 scans 2", "2"),
            ("record my test", "test"),
            ("bounds Light", "Light"),
            ("bounds clear Light", "Light"),
        ],
    )
    def test_a_command_refuses_a_word_it_does_not_use(self, tmp_path: Path, line: str, unused: str):
        adapter, out = _setup(tmp_path)
        _repl(adapter, out, "force Button true")
        scan = adapter._runner.current_state.scan_id
        resp, _ = _repl(adapter, out, line)
        assert resp["success"] is False
        verb = line.split()[0]
        assert resp["message"].startswith(f"{verb} does not use '{unused}'.")
        assert f"Usage: {verb}" in resp["message"]
        if verb == "clear_forces":
            assert "type unforce Button." in resp["message"]
        assert dict(adapter._runner.forces) == {"Button": True}
        assert adapter._runner.current_state.scan_id == scan
        assert not adapter._capture.recording
        assert getattr(adapter, "_autoreload_thread", None) is None

    @pytest.mark.parametrize(
        "line",
        [
            "cause Light",
            "effect Button",
            "recovers Light",
            "why Light Button",
            "get Button Light",
            "upstream Light",
            "simplified",
            "simplified Light",
            "monitor Button",
            "unmonitor Button",
            "unforce Button",
            "clear_forces",
            "bounds",
            "bounds clear",
            "step",
            "step 5",
            "run 100",
            "run 500ms",
            "run 2 s",
            "run until Button within 500",
            "record start_machine",
            "autoreload off",
        ],
    )
    def test_a_line_of_the_guide_works_with_its_comment(self, tmp_path: Path, line: str):
        replies = []
        for number, text in enumerate((line, f"{line}   # what the guide says, in 5 words")):
            (tmp_path / str(number)).mkdir()
            adapter, out = _setup(tmp_path / str(number))
            _repl(adapter, out, "force Button true")
            _repl(adapter, out, "step")
            resp, _ = _repl(adapter, out, text)
            assert resp["success"] is True, resp
            replies.append((resp["body"]["result"], adapter._runner.current_state.scan_id))
        assert replies[0] == replies[1]

    def test_a_scan_count_can_end_with_the_word_scans(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        start = adapter._runner.current_state.scan_id
        lines = ("step 1 scan", "run 2 scans", "run until Light within 3 scans", "run 10 ms")
        for line, ran in zip(lines, (1, 3, 6, 7), strict=True):
            resp, _ = _repl(adapter, out, line)
            # The light never comes on, so "run until" ends with an error of its own.
            assert "does not use" not in resp.get("message", "")
            assert adapter._runner.current_state.scan_id == start + ran

    def test_why_single_tag(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        _repl(adapter, out, "patch Button true", seq=10)
        _repl(adapter, out, "step", seq=11)
        resp, _ = _repl(adapter, out, "why Light", seq=12)
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "Light" in result
        assert "why" in result

    def test_why_missing_tag(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "why")
        assert resp["success"] is False

    def test_why_multi_tag(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        _repl(adapter, out, "patch Button true", seq=10)
        _repl(adapter, out, "step", seq=11)
        resp, _ = _repl(adapter, out, "why Light Button", seq=12)
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "Light" in result

    @pytest.mark.parametrize("line", ["why Light Button@1", "why Light@1 Button@1"])
    def test_why_shows_an_earlier_scan(self, tmp_path: Path, line: str):
        adapter, out = _setup(tmp_path)
        for seq, command in enumerate(("patch Button true", "step", "patch Button false", "step")):
            _repl(adapter, out, command, seq=10 + seq)
        now = _repl(adapter, out, "why Light Button", seq=20)[0]["body"]
        then = _repl(adapter, out, line, seq=21)[0]["body"]
        assert now["result"].startswith("Light = False  [why]\nButton = False\n")
        assert then["result"].startswith("Light = True at scan 1  [why]\nButton = True\n")
        assert (now["why"]["effect"]["scan"], then["why"]["effect"]["scan"]) == (2, 1)

    @pytest.mark.parametrize(
        ("line", "message"),
        [
            ("why Light@1 Button@2", "why shows one scan at a time, and this question names scans"),
            ("why Light@99", "why() can show scans 1 to 1, got scan 99"),
            ("why Light@", "scan after '@' must be an integer"),
            ("why Light @1", "Write the tag right before the '@'"),
            ('why "Light":true@1', "why takes no value"),
            ("why Light:true@1", "why takes no value"),
            ("why Light:true", "why takes no value"),
        ],
    )
    def test_why_refuses_a_scan_it_cannot_show(self, tmp_path: Path, line: str, message: str):
        adapter, out = _setup(tmp_path)
        _repl(adapter, out, "step", seq=11)
        resp, _ = _repl(adapter, out, line, seq=12)
        assert resp["success"] is False
        assert message in resp["message"]

    def test_how_single_tag(self, tmp_path: Path):
        adapter, out = _setup_how(tmp_path)
        resp, _ = _repl(adapter, out, "how Running", seq=10)
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "Reached" in result or "Cannot reach" in result or "Stopped" in result

    def test_how_missing_tag(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "how")
        assert resp["success"] is False

    def test_how_multi_tag(self, tmp_path: Path):
        """Comma-separated targets are a conjunction: both must hold at the end."""
        adapter, out = _setup_how(tmp_path)
        resp, _ = _repl(adapter, out, "how Running, Done", seq=10)
        assert resp["success"] is True, resp
        result = resp["body"]["result"]
        assert "Running" in result and "Done" in result, result
        assert "Reached" in result, result

    def test_how_avoid(self, tmp_path: Path):
        adapter, out = _setup_how(tmp_path)
        resp, _ = _repl(adapter, out, "how Done avoid ~Start", seq=10)
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "Reached" in result or "Cannot reach" in result or "Stopped" in result

    def test_how_reports_an_avoid_check_that_raises(self, tmp_path: Path, monkeypatch):
        """A console condition cannot raise on demand, so the test stages the planner's error."""
        adapter, out = _setup_how(tmp_path)

        def raises(*_args, **_kwargs):
            raise AvoidCheckError("Start > 'x'", TypeError("cannot compare"))

        monkeypatch.setattr(adapter._require_runner_locked().__class__, "how", raises)

        resp, _ = _repl(adapter, out, "how Done avoid ~Start", seq=10)

        assert resp["success"] is False
        assert resp["message"].startswith("how avoid: avoid check")
        assert "Internal adapter error" not in resp["message"]

    def test_how_avoid_multiple_is_union(self, tmp_path: Path):
        """Comma-separated ``avoid`` conditions are a union of exclusions: both A
        and B are excluded, so the planner reaches ``Filling`` via the clean C
        lever.  (A single ``avoid`` still forwards unchanged — see test_how_avoid.)
        """
        adapter, out = _setup_how_multi_avoid(tmp_path)
        resp, _ = _repl(adapter, out, "how Filling avoid A, B", seq=10)
        assert resp["success"] is True, resp
        result = resp["body"]["result"]
        assert "Reached" in result, result

    def test_how_compound_comparisons(self, tmp_path: Path):
        """Comma-separated comparison conjuncts are a multi-target conjunction."""
        adapter, out = _setup_compound(tmp_path)
        resp, _ = _repl(adapter, out, "how Step == 2, Mode == 2", seq=10)
        assert resp["success"] is True, resp
        result = resp["body"]["result"]
        assert "Step" in result and "Mode" in result, result

    def test_how_avoid_missing_expr(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "how Light avoid")
        assert resp["success"] is False
        assert "after 'avoid'" in resp["message"]

    def test_how_reports_plan(self, tmp_path: Path):
        adapter, out = _setup_how(tmp_path)
        resp, _ = _repl(adapter, out, "how Running", seq=10)
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "Reached" in result
        assert "Running" in result

    def test_how_already_at_target(self, tmp_path: Path):
        adapter, out = _setup_how(tmp_path)
        _repl(adapter, out, "force Start true", seq=10)
        _repl(adapter, out, "step 2", seq=11)
        resp, _ = _repl(adapter, out, "how Running", seq=12)
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "in 0 scan" in result

    def test_how_progress_explains_long_investigation(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        progress = _PilotProgressFormatter()
        fragments = [
            progress.format(
                PilotEvent(
                    "letrun_ejection",
                    910,
                    {"channel_tag": "State", "from_value": 6, "to_value": 10},
                )
            ),
            progress.format(
                PilotEvent(
                    "departure_check_started",
                    910,
                    {"channel_tag": "State", "from_value": 6, "to_value": 10},
                )
            ),
            progress.format(
                PilotEvent(
                    "investigation_started",
                    910,
                    {"channel_tag": "State", "from_value": 6, "to_value": 10},
                )
            ),
        ]

        assert fragments == [
            "  State jumped 6 -> 10",
            " Checking...",
            " unexpected.\n  Can how() prevent this move?",
        ]

        result = progress.format(
            PilotEvent(
                "trend_regression",
                950,
                {"investigation": {"confirmed_detail": ({"holds": (("DoorClosed", True),)},)}},
            )
        )
        assert result == " Yes -- keep DoorClosed=True.\n"

    def test_how_progress_puts_what_how_waits_for_on_its_own_line(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        reason = (
            "how() used up max_scans after 5 units of search work and 0 scans of waiting. "
            "Pass a larger max_scans to search further; still waiting on Done=True (have False)"
        )
        text = _PilotProgressFormatter().format(PilotEvent("stuck", 5, {"reason": reason}))

        assert text == (
            "\nStopping: how() used up max_scans after 5 units of search work and 0 scans of "
            "waiting. Pass a larger max_scans to search further.\n"
            "Waiting for: Done=True (have False)\n"
        )

    def test_how_progress_streams_trial_result_on_the_same_line(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        progress = _PilotProgressFormatter()
        trying = progress.format(PilotEvent("candidate_try", 10, {"applied": (("Start", True),)}))
        accepted = progress.format(
            PilotEvent("candidate_accepted", 11, {"applied": (("Start", True),)})
        )

        assert trying == "\nTrying Start=True..."
        assert accepted == " done.\n"

    def test_how_progress_streams_an_atomic_widening_batch(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        actions = (("ModeRequest", True), ("Production", True))
        progress = _PilotProgressFormatter()

        trying = progress.format(PilotEvent("candidate_try", 10, {"applied": actions}))
        accepted = progress.format(PilotEvent("widening_accepted", 11, {"applied": actions}))

        assert trying == "\nTrying ModeRequest=True, Production=True..."
        assert accepted == " done.\n"

    def test_how_progress_streams_an_exact_crossing_as_one_atomic_pulse(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        actions = (("ModeRequest", True), ("Production", True))
        progress = _PilotProgressFormatter()

        trying = progress.format(PilotEvent("crossing_try", 10, {"actions": actions}))
        accepted = progress.format(PilotEvent("crossing_accepted", 11, {"applied": actions}))

        assert trying == "\nTrying ModeRequest=True, Production=True..."
        assert accepted == " done.\n"

    def test_how_progress_closes_a_rejected_exact_crossing(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        actions = (("ModeRequest", True), ("Production", True))
        progress = _PilotProgressFormatter()

        trying = progress.format(PilotEvent("crossing_try", 10, {"actions": actions}))
        rejected = progress.format(PilotEvent("crossing_rejected", 11, {"actions": actions}))

        assert trying == "\nTrying ModeRequest=True, Production=True..."
        assert rejected == " no useful change.\n"

    def test_how_progress_calls_prerequisite_controls_set_and_explains_why(self):
        from pyrung import Bool, Int
        from pyrung.core.analysis.pilot.overlay import PilotRung
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        temperature = Int("ProgressTest_Temperature", external=True)
        low_band = Int("ProgressTest_LowBand")
        target = Bool("ProgressTest_Target")
        progress = _PilotProgressFormatter()

        result = progress.format(
            PilotEvent(
                "candidates_built",
                10,
                {
                    "prerequisite_pilot_rungs": (PilotRung(temperature.name, -1, ~target),),
                    "lever_notes": {
                        temperature.name: (
                            f"held {temperature.name} < {low_band.name} "
                            f"(e.g., {temperature.name} = -1)"
                        )
                    },
                },
            )
        )

        assert result == (
            "  Set ProgressTest_Temperature=-1 to satisfy "
            "ProgressTest_Temperature < ProgressTest_LowBand.\n"
        )

    def test_how_progress_closes_an_implicit_valid_check_before_the_next_action(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        progress = _PilotProgressFormatter()
        progress.format(
            PilotEvent(
                "departure_check_started",
                10,
                {"channel_tag": "State", "from_value": 2, "to_value": 4},
            )
        )

        fragment = progress.format(PilotEvent("candidate_try", 11, {"applied": (("Start", True),)}))

        assert fragment == " valid.\n\nTrying Start=True..."

    def test_how_progress_excludes_a_sustained_control_from_the_trial(self):
        from pyrung import Bool, Int
        from pyrung.core.analysis.pilot.overlay import PilotRung
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        target = Bool("ProgressTest_PulseTarget")
        temperature = Int("ProgressTest_PulseTemperature", external=True)
        progress = _PilotProgressFormatter()
        progress.format(
            PilotEvent(
                "candidates_built",
                10,
                {
                    "prerequisite_pilot_rungs": (PilotRung(temperature.name, -1, ~target),),
                },
            )
        )

        fragment = progress.format(
            PilotEvent(
                "candidate_try",
                11,
                {"applied": (("Start", True), (temperature.name, -1))},
            )
        )

        assert fragment == "\nTrying Start=True..."

    def test_how_progress_resumes_without_repeating_the_wait_target(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        progress = _PilotProgressFormatter()
        progress._after_correction = True

        assert (
            progress.format(PilotEvent("bearing_coast", 10, {"channel_tag": "HeatDelayDone"}))
            == "\n  Resuming..."
        )

    def test_how_progress_distinguishes_history_rebase_from_pilotrung_resume(self):
        from types import SimpleNamespace

        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        progress = _PilotProgressFormatter()
        progress._after_correction = True

        repaired = progress.format(
            PilotEvent(
                "requirement_locally_repaired",
                1,
                {
                    "requirement": SimpleNamespace(
                        provenance="program-guard-rebase",
                        source_scan=0,
                    ),
                    "assignments": (("HeelBase", True),),
                },
            )
        )
        coast = progress.format(
            PilotEvent("bearing_coast", 1, {"channel_tag": "WaitToSettle_2_Done"})
        )

        assert repaired == (
            "  Went back to scan 0 and applied HeelBase=True. Looking for the next step from there.\n"
        )
        assert coast == "  Waiting for WaitToSettle_2_Done..."

    def test_how_progress_prints_the_exact_self_guarded_correction(self):
        from pyrung import Bool
        from pyrung.core.analysis.pilot.overlay import PilotRung
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.core.condition import AllCondition
        from pyrung.dap.console import _PilotProgressFormatter

        watchdog_done = Bool("ProgressTest_WatchdogDone")
        sensor = Bool("ProgressTest_Sensor", external=True)
        correction = PilotRung(
            sensor.name,
            True,
            AllCondition(watchdog_done == False, sensor != True),  # noqa: E712
        )
        progress = _PilotProgressFormatter()
        progress.format(PilotEvent("investigation_started", 10))

        result = progress.format(
            PilotEvent(
                "trend_regression",
                20,
                {"investigation": {"confirmed_detail": ({"holds": (correction,)},)}},
            )
        )

        assert result == (
            " Yes -- with rung(~ProgressTest_WatchdogDone, "
            "~ProgressTest_Sensor): out(ProgressTest_Sensor).\n"
        )

    def test_how_progress_prints_working_theory_corrective_rung(self):
        from types import SimpleNamespace

        from pyrung import Bool
        from pyrung.core.analysis.pilot.overlay import PilotRung
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        running = Bool("ProgressTest_TheoryRunning")
        sail = Bool("ProgressTest_TheorySail", external=True)
        correction = PilotRung(sail.name, True, running == True)  # noqa: E712
        progress = _PilotProgressFormatter()
        progress.format(PilotEvent("investigation_started", 10))

        result = progress.format(
            PilotEvent(
                "trend_regression",
                20,
                {
                    "investigation": {
                        "working_theory": True,
                        "requirement": SimpleNamespace(corrective_pilot_rungs=(correction,)),
                    }
                },
            )
        )

        assert result == (
            " Yes -- with rung(ProgressTest_TheoryRunning): out(ProgressTest_TheorySail).\n"
        )

    def test_how_progress_groups_corrections_on_their_exact_rung(self):
        from pyrung import Bool, Int
        from pyrung.core.analysis.pilot.overlay import PilotRung
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        state = Int("ProgressTest_State")
        door = Bool("ProgressTest_Door", external=True)
        lint_door = Bool("ProgressTest_LintDoor", external=True)
        guard = state == 6
        corrections = (
            PilotRung(door.name, True, guard),
            PilotRung(lint_door.name, True, guard),
        )
        progress = _PilotProgressFormatter()
        progress.format(PilotEvent("investigation_started", 10))

        result = progress.format(
            PilotEvent(
                "trend_regression",
                20,
                {"investigation": {"confirmed_detail": ({"holds": corrections},)}},
            )
        )

        assert result == (
            " Yes -- with rung(ProgressTest_State == 6): "
            "out(ProgressTest_Door); out(ProgressTest_LintDoor).\n"
        )

    def test_how_progress_keeps_intrascan_investigation_grounded_in_the_channel(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        progress = _PilotProgressFormatter()
        progress.format(PilotEvent("investigation_started", 10))

        pending = progress.format(
            PilotEvent(
                "trend_regression",
                11,
                {"investigation": {}, "position": (("HeelStep", 40),)},
            )
        )
        correction = progress.format(
            PilotEvent(
                "theory_correction_composed",
                11,
                {
                    "configuration": (("FirstWatchdogMs", 21),),
                    "requirement_conditions": (("FirstWatchdogMs", ">", 20),),
                    "superseded_configuration_identities": (("old",),),
                    "position": (("HeelStep", 40),),
                },
            )
        )

        assert pending == " Not yet -- returned to HeelStep=40 to investigate.\n"
        assert correction == (
            "  Working theory at HeelStep=40: refine the setting to "
            "FirstWatchdogMs=21 before retrying (FirstWatchdogMs > 20).\n"
        )

    def test_how_progress_names_actual_temporary_logic_revocation_and_replacement(self):
        from pyrung import Bool, Int
        from pyrung.core.analysis.pilot.overlay import PilotRung
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        state = Int("ProgressTest_RevokeState")
        go = Bool("ProgressTest_RevokeGo", external=True)
        old = PilotRung(go.name, True, state == 6)
        replacement = PilotRung(go.name, False, state == 6)
        progress = _PilotProgressFormatter()
        progress.format(PilotEvent("investigation_started", 10))

        result = progress.format(
            PilotEvent(
                "trend_regression",
                20,
                {
                    "revoked_pilot_rungs": (old,),
                    "investigation": {
                        "confirmed_detail": ({"holds": (replacement,)},),
                    },
                },
            )
        )

        assert result == (
            " Yes.\n"
            "  Remove temporary logic: with rung(ProgressTest_RevokeState == 6): "
            "out(ProgressTest_RevokeGo).\n"
            "  Replace with: with rung(): reset(ProgressTest_RevokeGo).\n"
        )

    def test_how_progress_surfaces_exploratory_inputs_as_guidance(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _PilotProgressFormatter

        progress = _PilotProgressFormatter()
        result = progress.format(
            PilotEvent(
                "guidance_requested",
                10,
                {
                    "candidates": (
                        {"actions": (("PossibleStart", True),)},
                        {"actions": (("PossibleReset", True), ("Mode", 2))},
                    )
                },
            )
        )

        assert result == (
            "\nhow() has no evidence that these input changes help, so it does not try them:\n"
            "    PossibleStart=True\n"
            "    Mode=2, PossibleReset=True\n"
            "  To try one, set it yourself and run how again.\n"
        )

    def test_how_progress_describes_observed_motion(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _format_pilot_progress

        event = PilotEvent(
            "bearing_coast_accepted",
            120,
            {
                "scan_before": 100,
                "scan_after": 120,
                "bearing_coast_channel_tag": "State",
                "bearing_coast_before_value": 6,
                "bearing_coast_actual_value": 7,
            },
        )

        assert _format_pilot_progress(event) == "  State 6 -> 7 after 20 scans.\n"

    def test_how_progress_reports_loop_and_interpreted_work(self):
        from pyrung.core.analysis.pilot.types import PilotEvent
        from pyrung.dap.console import _format_pilot_progress

        event = PilotEvent(
            "bearing_coast_accepted",
            3897,
            {
                "scan_before": 100,
                "scan_after": 3897,
                "bearing_coast_channel_tag": "State",
                "bearing_coast_before_value": 6,
                "bearing_coast_actual_value": 7,
                "coast_stretched_scans": 3300,
                "coast_kernel_scans": 497,
            },
        )

        assert (
            _format_pilot_progress(event)
            == "  State 6 -> 7 after 3797 scans (3,300 run on the fast path, 497 run one at a time).\n"
        )


# ---------------------------------------------------------------------------
# DataView / Upstream / Downstream
# ---------------------------------------------------------------------------


class TestDataViewVerbs:
    def test_dataview_contains(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "dataview Button")
        assert resp["success"] is True
        assert "Button" in resp["body"]["result"]

    def test_dataview_role_prefix(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "dataview t:")
        assert resp["success"] is True
        assert "tag(s)" in resp["body"]["result"]

    def test_dataview_no_match(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "dataview ZZZnonexistent")
        assert resp["success"] is True
        assert "No matching" in resp["body"]["result"]

    def test_dataview_missing_query(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "dataview")
        assert resp["success"] is False

    def test_upstream(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "upstream Light")
        assert resp["success"] is True
        assert "Button" in resp["body"]["result"]

    def test_downstream(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "downstream Button")
        assert resp["success"] is True
        assert "Light" in resp["body"]["result"]

    def test_upstream_missing_tag(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "upstream")
        assert resp["success"] is False

    def test_downstream_missing_tag(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "downstream")
        assert resp["success"] is False


# ---------------------------------------------------------------------------
# Monitor / Unmonitor
# ---------------------------------------------------------------------------


class TestMonitorVerbs:
    def test_monitor_adds(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "monitor Button")
        assert resp["success"] is True
        assert "Monitor added" in resp["body"]["result"]
        assert len(adapter._monitor_meta) == 1

    def test_unmonitor_removes(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        _repl(adapter, out, "monitor Button", seq=10)
        resp, _ = _repl(adapter, out, "unmonitor Button", seq=11)
        assert resp["success"] is True
        assert "Monitor removed" in resp["body"]["result"]
        assert len(adapter._monitor_meta) == 0

    def test_unmonitor_of_a_tag_with_no_monitor_does_nothing(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "unmonitor NonExistent")
        assert resp["success"] is True
        assert resp["body"]["result"] == "No monitor on NonExistent"
        assert resp["body"]["removed"] is False

    def test_monitor_missing_tag(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "monitor")
        assert resp["success"] is False


# ---------------------------------------------------------------------------
# Ladder checks
# ---------------------------------------------------------------------------


class TestCheckVerb:
    def test_check_clean_program(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "check")
        assert resp["success"] is True
        assert resp["body"]["result"] == "No findings."

    def test_check_prints_finding(self, tmp_path: Path):
        adapter, out = _setup_how(tmp_path)
        resp, _ = _repl(adapter, out, "check COIL_STUCK_HIGH")
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "[COIL_STUCK_HIGH] warning" in result
        assert "never reset" in result
        assert "COIL_STUCK_HIGH: 1" in result

    def test_check_rejects_unknown_selector(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "check NOT_A_RULE")
        assert resp["success"] is False
        assert "Unknown rule code or category" in resp["message"]

    def test_check_uses_runner_scan_period(self, tmp_path: Path, monkeypatch):
        adapter, out = _setup(tmp_path, dt=0.05)
        program = adapter._runner.program
        original_check = program.check
        observed: dict[str, float] = {}

        def recording_check(**kwargs):
            observed["dt"] = kwargs["dt"]
            return original_check(**kwargs)

        monkeypatch.setattr(program, "check", recording_check)

        resp, _ = _repl(adapter, out, "check")

        assert resp["success"] is True
        assert observed["dt"] == 0.05


# ---------------------------------------------------------------------------
# Simplified
# ---------------------------------------------------------------------------


class TestSimplifiedVerb:
    def test_simplified_single_tag(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "simplified Light")
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "Light = Button" in result
        assert "permissives: Button" in result
        assert "writer(s)" in result

    def test_simplified_all(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "simplified")
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "terminal(s)" in result
        assert "Light" in result
        assert "permissives: Button" in result

    def test_simplified_non_terminal(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "simplified Button")
        assert resp["success"] is False
        assert "not a terminal" in resp["message"]

    def test_simplified_unknown_tag(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "simplified ZZZnonexistent")
        assert resp["success"] is False
        assert "Unknown tag" in resp["message"]


# ---------------------------------------------------------------------------
# Help and error handling
# ---------------------------------------------------------------------------


class TestHelpAndErrors:
    def test_help_lists_all_verbs(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "help")
        assert resp["success"] is True
        result = resp["body"]["result"]
        for verb in [
            "force",
            "unforce",
            "patch",
            "step",
            "run",
            "cause",
            "effect",
            "check",
            "monitor",
            "simplified",
            "help",
        ]:
            assert verb in result

    def test_unknown_command(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "foobar")
        assert resp["success"] is False
        assert "Unknown command" in resp["message"]
        assert "Available:" in resp["message"]

    def test_unknown_command_still_mentions_watch(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "Button == true")
        assert resp["success"] is False
        assert "Watch" in resp["message"]

    def test_documented_command_reference_matches_runtime_help(self):
        from pyrung.dap.console import _format_grouped_help
        from pyrung.dap.grammar import command_grammar

        command_grammar()  # Import every module that contributes console verbs.
        source = (Path(__file__).parents[2] / "docs/guides/console.md").read_text(encoding="utf-8")
        start = "<!-- dap-console-help:start -->"
        end = "<!-- dap-console-help:end -->"
        payload = source.split(start, 1)[1].split(end, 1)[0].strip()
        assert payload.startswith("```text\n")
        assert payload.endswith("\n```")
        documented = payload.removeprefix("```text\n").removesuffix("\n```")
        assert documented == _format_grouped_help()


# ---------------------------------------------------------------------------
# Enriched dataview output
# ---------------------------------------------------------------------------


def _udt_script() -> str:
    return (
        "from pyrung.core import Bool, Int, Real, Field, Physical, PLC, Program, rung, out, UDT\n"
        "\n"
        "class PumpType(UDT):\n"
        "    Running: Bool\n"
        "    Speed: Int = Field(min=0, max=100, uom='rpm')\n"
        "Pump = PumpType()\n"
        "\n"
        "enable = Bool('Enable', external=True)\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(enable):\n"
        "        out(Pump.Running)\n"
        "        out(Pump.Speed)\n"
        "\n"
        "runner = PLC(prog, dt=0.010)\n"
    )


def _setup_udt(tmp_path: Path) -> tuple[DAPAdapter, io.BytesIO]:
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic_udt.py", _udt_script())
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)
    return adapter, out_stream


class TestEnrichedDataview:
    def test_dataview_shows_type(self, tmp_path: Path):
        adapter, out = _setup_udt(tmp_path)
        resp, _ = _repl(adapter, out, "dataview Speed")
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "Int" in result

    def test_dataview_shows_external_flag(self, tmp_path: Path):
        adapter, out = _setup_udt(tmp_path)
        resp, _ = _repl(adapter, out, "dataview Enable")
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "external" in result

    def test_dataview_shows_min_max_uom(self, tmp_path: Path):
        adapter, out = _setup_udt(tmp_path)
        resp, _ = _repl(adapter, out, "dataview Speed")
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "min:0" in result
        assert "max:100" in result
        assert "uom:rpm" in result

    def test_dataview_shows_structure_info(self, tmp_path: Path):
        adapter, out = _setup_udt(tmp_path)
        resp, _ = _repl(adapter, out, "dataview Running")
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "udt:Pump.Running" in result


class TestStructuresVerb:
    def test_structures_lists_udt(self, tmp_path: Path):
        adapter, out = _setup_udt(tmp_path)
        resp, _ = _repl(adapter, out, "structures")
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "UDTs:" in result
        assert "Pump" in result
        assert "Running" in result
        assert "Speed" in result

    def test_structures_shows_field_metadata(self, tmp_path: Path):
        adapter, out = _setup_udt(tmp_path)
        resp, _ = _repl(adapter, out, "structures")
        assert resp["success"] is True
        result = resp["body"]["result"]
        assert "min:0" in result
        assert "max:100" in result
        assert "uom:rpm" in result

    def test_structures_no_structures(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "structures")
        assert resp["success"] is True
        assert "No structures found" in resp["body"]["result"]

    def test_help_includes_structures(self, tmp_path: Path):
        adapter, out = _setup(tmp_path)
        resp, _ = _repl(adapter, out, "help")
        assert resp["success"] is True
        assert "structures" in resp["body"]["result"]
