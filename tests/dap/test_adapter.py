"""Tests for the pyrung DAP adapter handlers."""

from __future__ import annotations

import io
import json
import os
import queue
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from pyrung.core import Counter
from pyrung.core.debug_trace import RungTraceEvent
from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME
from pyrung.dap.adapter import DAPAdapter
from pyrung.dap.protocol import read_message

Counter2 = Counter("Counter2")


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
        {
            "seq": seq,
            "type": "request",
            "command": command,
            "arguments": arguments or {},
        }
    )
    return _drain_messages(out_stream)


def _write_script(tmp_path: Path, name: str, content: str) -> Path:
    script_path = tmp_path / name
    script_path.write_text(content, encoding="utf-8")
    return script_path


def _line_number(script_path: Path, needle: str) -> int:
    for line_number, line in enumerate(
        script_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if needle in line:
            return line_number
    raise AssertionError(f"Could not find line containing {needle!r}")


def _single_response(messages: list[dict[str, Any]]) -> dict[str, Any]:
    responses = [msg for msg in messages if msg.get("type") == "response"]
    assert len(responses) == 1
    return responses[0]


def _stopped_events(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [msg for msg in messages if msg.get("type") == "event" and msg.get("event") == "stopped"]


def _trace_events(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        msg for msg in messages if msg.get("type") == "event" and msg.get("event") == "pyrungTrace"
    ]


def _events(messages: list[dict[str, Any]], event_name: str) -> list[dict[str, Any]]:
    return [
        msg for msg in messages if msg.get("type") == "event" and msg.get("event") == event_name
    ]


def _scan_frame_events(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _events(messages, "pyrungScanFrame")


def _drain_internal_events_with_wait(adapter: DAPAdapter, *, timeout: float = 0.1) -> int:
    processed = adapter._drain_internal_events()
    if processed:
        return processed

    try:
        item = adapter._queue.get(timeout=timeout)
    except queue.Empty:
        return 0

    if item.get("kind") != "internal_event":
        adapter._queue.put(item)
        return 0

    adapter._send_event(item["event"], item.get("body"))
    return 1 + adapter._drain_internal_events()


def _wait_for_stop_reason(
    adapter: DAPAdapter,
    out_stream: io.BytesIO,
    *,
    reason: str,
    attempts: int = 100,
    already: list[dict[str, Any]] | None = None,
) -> bool:
    """Wait for a stop with *reason*, looking first in *already*.

    Pass the messages of the request that started the worker as *already*.  A worker that
    stops at once can send its events with that request's response.
    """
    pending = list(already or [])
    for _ in range(attempts):
        flushed = pending + _drain_messages(out_stream)
        pending = []
        stops = _stopped_events(flushed)
        if stops and stops[0]["body"]["reason"] == reason:
            return True
        _drain_internal_events_with_wait(adapter)
    return False


def _wait_for_event(
    adapter: DAPAdapter,
    out_stream: io.BytesIO,
    *,
    event_name: str,
    predicate: Any = None,
    attempts: int = 100,
) -> dict[str, Any] | None:
    for _ in range(attempts):
        flushed = _drain_messages(out_stream)
        matches = _events(flushed, event_name)
        for match in matches:
            if predicate is None or predicate(match):
                return match
        _drain_internal_events_with_wait(adapter)
    return None


def _runner_script() -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, out\n"
        "\n"
        "button = Bool('Button')\n"
        "light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(button):\n"
        "        out(light)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def _conditional_breakpoint_script(*, button: bool) -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, out\n"
        "from pyrung.core.state import SystemState\n"
        "\n"
        "button = Bool('Button')\n"
        "light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(button):\n"
        "        out(light)\n"
        "\n"
        f"runner = PLC(prog, initial_state=SystemState().with_tags({{'Button': {button!r}}}))\n"
    )


def _monitor_change_script() -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, out\n"
        "\n"
        "Tick = Bool('Tick')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        out(Tick)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def _snapshot_once_script() -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, out\n"
        "from pyrung.core.state import SystemState\n"
        "\n"
        "Tick = Bool('Tick')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        out(Tick)\n"
        "\n"
        "runner = PLC(prog, initial_state=SystemState().with_tags({'Tick': False}))\n"
    )


def _counter_change_script() -> str:
    return (
        "from pyrung.core import Int, PLC, Program, rung, copy\n"
        "\n"
        "Counter = Int('Counter')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        copy(Counter + 1, Counter)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def _tag_hints_script() -> str:
    return (
        "from enum import IntEnum\n"
        "from pyrung.core import Int, PLC, Program, rung, copy\n"
        "\n"
        "class Mode(IntEnum):\n"
        "    IDLE = 0\n"
        "    RUN = 1\n"
        "\n"
        "ModeTag = Int('ModeTag', choices=Mode, readonly=True)\n"
        "Plain = Int('Plain')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        copy(0, ModeTag)\n"
        "        copy(0, Plain)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def _history_changes_script() -> str:
    return (
        "from enum import IntEnum\n"
        "from pyrung.core import Bool, Int, PLC, Program, rung, copy, latch, reset\n"
        "\n"
        "class ConveyorState(IntEnum):\n"
        "    IDLE = 0\n"
        "    DETECTING = 1\n"
        "    SORTING = 2\n"
        "\n"
        "StepCount = Int('StepCount')\n"
        "State = Int('State', choices=ConveyorState)\n"
        "Running = Bool('Running')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        copy(StepCount + 1, StepCount)\n"
        "    with rung(StepCount == 1):\n"
        "        copy(1, State)\n"
        "        latch(Running)\n"
        "    with rung(StepCount == 3):\n"
        "        copy(2, State)\n"
        "    with rung(StepCount == 5):\n"
        "        reset(Running)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def _char_runner_script() -> str:
    return (
        "from pyrung.core import Char, PLC, Program, rung, copy\n"
        "\n"
        "Mode = Char('Mode')\n"
        "Mirror = Char('Mirror')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        copy(Mode, Mirror)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def _program_only_script() -> str:
    return (
        "from pyrung.core import Bool, Program, rung, out\n"
        "\n"
        "button = Bool('Button')\n"
        "light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(button):\n"
        "        out(light)\n"
    )


def _unconditional_script() -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, out\n"
        "\n"
        "light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        out(light)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def _two_rung_unconditional_script() -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, out\n"
        "\n"
        "light = Bool('Light')\n"
        "other = Bool('Other')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        out(light)\n"
        "    with rung():\n"
        "        out(other)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def _empty_logic_runner_script() -> str:
    return "from pyrung.core import PLC\n\nrunner = PLC()\n"


def _composite_condition_script() -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, And, Or, out\n"
        "\n"
        "start = Bool('Start')\n"
        "ready = Bool('Ready')\n"
        "auto = Bool('Auto')\n"
        "light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(Or(start, And(ready, auto))):\n"
        "        out(light)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def _all_of_short_circuit_script() -> str:
    return (
        "from pyrung.core import Bool, Int, PLC, Program, rung, And, out\n"
        "\n"
        "Step = Int('Step')\n"
        "AutoMode = Bool('AutoMode')\n"
        "Light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(And(Step == 1, AutoMode)):\n"
        "        out(Light)\n"
        "\n"
        "runner = PLC(prog)\n"
        "runner.patch({'Step': 0, 'AutoMode': True})\n"
    )


def _any_of_short_circuit_script() -> str:
    return (
        "from pyrung.core import Bool, Int, PLC, Program, rung, Or, out\n"
        "\n"
        "Step = Int('Step')\n"
        "AutoMode = Bool('AutoMode')\n"
        "Light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(Or(Step == 0, AutoMode)):\n"
        "        out(Light)\n"
        "\n"
        "runner = PLC(prog)\n"
        "runner.patch({'Step': 0, 'AutoMode': False})\n"
    )


def _any_of_rise_short_circuit_script() -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, Or, out, rise\n"
        "\n"
        "Pulse = Bool('Pulse')\n"
        "AutoMode = Bool('AutoMode')\n"
        "Light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(Or(rise(Pulse), AutoMode)):\n"
        "        out(Light)\n"
        "\n"
        "runner = PLC(prog)\n"
        "runner.patch({'Pulse': True, 'AutoMode': False})\n"
    )


def _indirect_condition_script() -> str:
    return (
        "from pyrung.core import Block, Bool, Int, PLC, Program, rung, TagType, out\n"
        "\n"
        "Step = Block('Step', TagType.INT, 0, 9, address_formatter=lambda name, addr: f\"{name}[{addr}]\")\n"
        "CurStep = Int('CurStep')\n"
        "DebugStep = Int('DebugStep')\n"
        "Light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(Step[CurStep] == DebugStep):\n"
        "        out(Light)\n"
        "\n"
        "runner = PLC(prog)\n"
        "runner.patch({'CurStep': 1, 'Step[1]': 0, 'DebugStep': 5})\n"
    )


def _right_indirect_condition_script() -> str:
    return (
        "from pyrung.core import Block, Bool, Int, PLC, Program, rung, TagType, out\n"
        "\n"
        "Step = Block('Step', TagType.INT, 0, 9, address_formatter=lambda name, addr: f\"{name}[{addr}]\")\n"
        "CurStep = Int('CurStep')\n"
        "DebugStep = Int('DebugStep')\n"
        "Light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(DebugStep == Step[CurStep]):\n"
        "        out(Light)\n"
        "\n"
        "runner = PLC(prog)\n"
        "runner.patch({'CurStep': 1, 'Step[1]': 0, 'DebugStep': 5})\n"
    )


def _right_indirect_expr_condition_script() -> str:
    return (
        "from pyrung.core import Block, Bool, Int, PLC, Program, rung, TagType, out\n"
        "\n"
        "Step = Block('Step', TagType.INT, 0, 9, address_formatter=lambda name, addr: f\"{name}[{addr}]\")\n"
        "CurStep = Int('CurStep')\n"
        "DebugStep = Int('DebugStep')\n"
        "Light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(DebugStep == Step[CurStep + 1]):\n"
        "        out(Light)\n"
        "\n"
        "runner = PLC(prog)\n"
        "runner.patch({'CurStep': 4, 'Step[5]': 5, 'DebugStep': 5})\n"
    )


def _nested_debug_script() -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, branch, call, out, subroutine\n"
        "\n"
        "main_light = Bool('MainLight')\n"
        "branch_light = Bool('BranchLight')\n"
        "sub_light = Bool('SubLight')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with subroutine('init_sub'):\n"
        "        with rung():\n"
        "            out(sub_light)\n"
        "\n"
        "    with rung():\n"
        "        call('init_sub')\n"
        "        with branch():\n"
        "            out(branch_light)\n"
        "        out(main_light)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def _chained_builder_debug_script() -> str:
    return (
        "from pyrung.core import Block, Bool, Counter, PLC, Program, rung, TagType, Timer, count_down, count_up, on_delay, shift\n"
        "\n"
        "Counter2 = Counter('Counter2')\n"
        "Ctr = Counter('Counter')\n"
        "Tmr = Timer('Timer')\n"
        "\n"
        "Enable = Bool('Enable')\n"
        "Down = Bool('Down')\n"
        "Reset = Bool('Reset')\n"
        "Clock = Bool('Clock')\n"
        "C = Block('C', TagType.BOOL, 1, 8)\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(Enable):\n"
        "        cu_builder = count_up(Ctr, preset=5)\n"
        "        cu_builder = cu_builder.down(Down)\n"
        "        cu_builder.reset(Reset)\n"
        "\n"
        "    with rung(Enable):\n"
        "        cd_builder = count_down(Counter2, preset=5)\n"
        "        cd_builder.reset(Reset)\n"
        "\n"
        "    with rung(Enable):\n"
        "        timer_builder = on_delay(Tmr, preset=50)\n"
        "        timer_builder.reset(Reset)\n"
        "\n"
        "    with rung(Enable):\n"
        "        shift_builder = shift(C.select(1, 3))\n"
        "        shift_builder = shift_builder.clock(Clock)\n"
        "        shift_builder.reset(Reset)\n"
        "\n"
        "runner = PLC(prog)\n"
        "runner.patch({'Enable': True, 'Down': True, 'Reset': False, 'Clock': True})\n"
    )


def _nested_debug_autorun_script() -> str:
    return (
        "import os\n"
        "from pyrung.core import Bool, Int, PLC, Program, rung, branch, call, copy, out, return_early, subroutine\n"
        "\n"
        "Step = Int('Step')\n"
        "AutoMode = Bool('AutoMode')\n"
        "MainLight = Bool('MainLight')\n"
        "AutoLight = Bool('AutoLight')\n"
        "SubLight = Bool('SubLight')\n"
        "SkippedAfterReturn = Bool('SkippedAfterReturn')\n"
        "\n"
        "with Program(strict=False) as logic:\n"
        "    with rung(Step == 0):\n"
        "        out(MainLight)\n"
        "        with branch(AutoMode):\n"
        "            out(AutoLight)\n"
        "            copy(1, Step, oneshot=True)\n"
        "        call('init_sub')\n"
        "\n"
        "    with subroutine('init_sub'):\n"
        "        with rung():\n"
        "            out(SubLight)\n"
        "            return_early()\n"
        "            out(SkippedAfterReturn)\n"
        "\n"
        "runner = PLC(logic)\n"
        "runner.patch({'Step': 0, 'AutoMode': True, 'MainLight': False, 'AutoLight': False, 'SubLight': False, 'SkippedAfterReturn': False})\n"
        "if os.getenv('PYRUNG_DAP_ACTIVE') != '1':\n"
        "    runner.step()\n"
    )


def _end_early_script() -> str:
    return (
        "from pyrung.core import Bool, Int, PLC, Program, end_early, math, out, rung\n"
        "\n"
        "Stop = Bool('Stop')\n"
        "Lamp = Bool('Lamp')\n"
        "Count = Int('Count')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        math(Count + 1, Count)\n"
        "    with rung(Stop):\n"
        "        end_early()\n"
        "    with rung(Count > 0):\n"
        "        out(Lamp)\n"
        "\n"
        "runner = PLC(prog)\n"
        "runner.patch({'Stop': True})\n"
    )


def _end_early_adapter(tmp_path: Path) -> tuple[DAPAdapter, io.BytesIO, Path]:
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "end_early.py", _end_early_script())
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    return adapter, out_stream, script


def _release_the_end(adapter: DAPAdapter) -> None:
    with adapter._state_lock:
        assert adapter._runner is not None
        adapter._runner.patch({"Stop": False})


def _branch_unpowered_after_first_scan_script() -> str:
    return (
        "from pyrung.core import Bool, Int, PLC, Program, rung, branch, copy, out\n"
        "\n"
        "Step = Int('Step')\n"
        "AutoMode = Bool('AutoMode')\n"
        "MainLight = Bool('MainLight')\n"
        "AutoLight = Bool('AutoLight')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(Step == 0):\n"
        "        out(MainLight)\n"
        "        with branch(AutoMode):\n"
        "            out(AutoLight)\n"
        "            copy(1, Step, oneshot=True)\n"
        "\n"
        "runner = PLC(prog)\n"
        "runner.patch({'Step': 0, 'AutoMode': True, 'MainLight': False, 'AutoLight': False})\n"
    )


def _branch_then_call_script() -> str:
    return (
        "from pyrung.core import Bool, Int, PLC, Program, rung, branch, call, copy, out, subroutine\n"
        "\n"
        "Step = Int('Step')\n"
        "AutoMode = Bool('AutoMode')\n"
        "BranchDone = Bool('BranchDone')\n"
        "SubLight = Bool('SubLight')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with subroutine('sub'):\n"
        "        with rung(Step == 1):\n"
        "            out(SubLight)\n"
        "\n"
        "    with rung(Step == 0):\n"
        "        with branch(AutoMode):\n"
        "            out(BranchDone)\n"
        "            copy(1, Step, oneshot=True)\n"
        "        call('sub')\n"
        "\n"
        "runner = PLC(prog)\n"
        "runner.patch({'Step': 0, 'AutoMode': True, 'BranchDone': False, 'SubLight': False})\n"
    )


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("\x00", "$00"),
        ("\xc8", "$C8"),
        ("\x7f", "$7F"),
        ("\n", "$0A"),
        ("€", "$80"),
        ("’", "$92"),
        ("\x81", "$81"),
        ("A", "A"),
        ("~", "~"),
    ],
)
def test_a_txt_byte_outside_printable_ascii_shows_as_click_shows_it(value, shown):
    # CLICK 4.00's Data View shows a TXT holding C8h as $C8.
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=io.BytesIO())
    assert adapter._format_value(value) == shown


def test_initialize_advertises_capabilities():
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)

    messages = _send_request(adapter, out_stream, seq=1, command="initialize")
    response = _single_response(messages)
    body = response["body"]
    assert response["success"] is True
    assert body["supportsConfigurationDoneRequest"] is True
    assert body["supportsEvaluateForHovers"] is False
    assert body["supportsStepBack"] is False
    assert body["supportsStepOut"] is True
    assert body["supportsTerminateRequest"] is True
    initialized = [
        msg for msg in messages if msg.get("type") == "event" and msg.get("event") == "initialized"
    ]
    assert initialized


def test_terminate_stops_adapter_and_emits_terminated_event():
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)

    messages = _send_request(adapter, out_stream, seq=1, command="terminate")
    response = _single_response(messages)
    assert response["success"] is True
    terminated = [
        msg for msg in messages if msg.get("type") == "event" and msg.get("event") == "terminated"
    ]
    assert terminated
    assert adapter._stop_event.is_set() is True
    assert adapter._pause_event.is_set() is True


def test_launch_with_runner_emits_entry_stop(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    messages = _send_request(
        adapter,
        out_stream,
        seq=1,
        command="launch",
        arguments={"program": str(script)},
    )

    response = _single_response(messages)
    assert response["success"] is True
    stopped = _stopped_events(messages)
    assert stopped
    assert stopped[0]["body"]["reason"] == "entry"
    assert adapter._runner is not None


def test_launch_wraps_single_program_when_runner_is_omitted(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "program_only.py", _program_only_script())

    messages = _send_request(
        adapter,
        out_stream,
        seq=1,
        command="launch",
        arguments={"program": str(script)},
    )

    response = _single_response(messages)
    assert response["success"] is True
    assert adapter._runner is not None


def test_launch_reports_clear_discovery_error(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "empty.py", "x = 1\n")

    messages = _send_request(
        adapter,
        out_stream,
        seq=1,
        command="launch",
        arguments={"program": str(script)},
    )

    response = _single_response(messages)
    assert response["success"] is False
    assert "The program defines no PLC and no Program." in response["message"]


def test_launch_with_two_plcs_asks_which_one(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path,
        "two.py",
        "from pyrung.core import PLC, Program\n"
        "\n"
        "with Program(strict=False) as one:\n"
        "    pass\n"
        "with Program(strict=False) as two:\n"
        "    pass\n"
        "\n"
        "first = PLC(one)\n"
        "second = PLC(two)\n",
    )

    messages = _send_request(
        adapter,
        out_stream,
        seq=1,
        command="launch",
        arguments={"program": str(script)},
    )

    response = _single_response(messages)
    assert response["success"] is False
    assert (
        "pyrung cannot tell which PLC to debug. Found 2 PLC(s), 2 Program(s)."
        in (response["message"])
    )


def test_launch_requires_program_string(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    _write_script(tmp_path, "logic.py", _runner_script())

    messages = _send_request(
        adapter,
        out_stream,
        seq=1,
        command="launch",
        arguments={"program": 123},
    )

    response = _single_response(messages)
    assert response["success"] is False
    assert response["message"] == "launch.program must be a Python file path"


def test_launch_with_snapshot_seeds_initial_state(tmp_path: Path, monkeypatch: Any):
    """snapshotPath in launch args seeds the PLC with CSV tag values."""
    # In production the DAP subprocess runs with cwd=project_dir;
    # replicate that by making tmp_path importable.
    monkeypatch.syspath_prepend(str(tmp_path))

    # Write a tags.py that exposes a TagMap as `mapping`
    tags_script = (
        "from pyrung.click import ClickBlocks, TagMap\n"
        "from pyrung.core import Bool, Tag, TagType\n"
        "x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()\n"
        "Sensor = Bool('Sensor')\n"
        "Level = Tag('Level', TagType.INT)\n"
        "Speed = Tag('Speed', TagType.INT, default=5)\n"
        "mapping = TagMap({Sensor: c[1], Level: ds[1], Speed: ds[2]})\n"
    )
    _write_script(tmp_path, "tags.py", tags_script)

    # Write run.py that imports tags and builds a PLC
    run_script = (
        "from pyrung.core import PLC, Program, rung, out\n"
        "from tags import Sensor, Level\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(Sensor):\n"
        "        out(Level)\n"
        "runner = PLC(prog)\n"
    )
    _write_script(tmp_path, "run.py", run_script)

    # Mock pyclickplc.read_plc_data so we don't need a real CSV
    csv_path = tmp_path / "snapshot.csv"
    csv_path.write_text("")
    monkeypatch.setattr(
        "pyclickplc.read_plc_data",
        lambda path, **kw: {"C1": True, "DS1": 42, "DS2": 0},
    )

    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=1,
        command="launch",
        arguments={"program": str(tmp_path / "run.py"), "snapshotPath": str(csv_path)},
    )

    response = _single_response(messages)
    assert response["success"] is True
    assert adapter._runner is not None
    state = adapter._runner._state
    assert state.tags["Sensor"] is True
    assert state.tags["Level"] == 42
    assert state.tags["Speed"] == 0


def test_launch_with_snapshot_finds_tag_map_in_generated_package(tmp_path: Path, monkeypatch: Any):
    """snapshotPath works for the generated ``src/plc`` layout, not just flat ``tags.py``."""
    package_dir = tmp_path / "src" / "plc"
    package_dir.mkdir(parents=True)
    monkeypatch.syspath_prepend(str(tmp_path / "src"))
    # A top-level ``tags`` left behind by another test must not stand in for
    # this project's ``plc.tags``.
    for name in ("tags", "plc", "plc.tags", "plc.main"):
        monkeypatch.delitem(sys.modules, name, raising=False)

    _write_script(package_dir, "__init__.py", "")
    _write_script(
        package_dir,
        "tags.py",
        "from pyrung.click import ClickBlocks, TagMap\n"
        "from pyrung.core import Bool, Tag, TagType\n"
        "blocks = ClickBlocks()\n"
        "x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks\n"
        # Plain nicknames live on the bank slot, with no TagMap entry.
        "x.slot(1, name='Start')\n"
        "Start = x[1]\n"
        "Pump = Bool('Pump')\n"
        "Speed = Tag('Speed', TagType.INT)\n"
        "mapping = TagMap({Pump: c[1], Speed: ds[1]})\n",
    )
    _write_script(
        package_dir,
        "main.py",
        "from pyrung.core import Program, rung, copy, out\n"
        "from .tags import Pump, Speed, Start, ds, mapping\n"
        "with Program(strict=False) as logic:\n"
        "    with rung(Start, Pump):\n"
        "        out(Speed)\n"
        "        copy(ds[5], ds[6])\n",
    )
    _write_script(
        tmp_path,
        "run.py",
        "from pyrung import PLC\nfrom plc.main import logic\nrunner = PLC(logic)\n",
    )

    csv_path = tmp_path / "snapshot.csv"
    csv_path.write_text("")
    monkeypatch.setattr(
        "pyclickplc.read_plc_data",
        lambda path, **kw: {"C1": True, "DS1": 42, "X001": True, "DS5": 7},
    )

    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)

    try:
        messages = _send_request(
            adapter,
            out_stream,
            seq=1,
            command="launch",
            arguments={"program": str(tmp_path / "run.py"), "snapshotPath": str(csv_path)},
        )
    finally:
        for name in ("plc", "plc.tags", "plc.main"):
            sys.modules.pop(name, None)

    response = _single_response(messages)
    assert response["success"] is True, response.get("message")
    assert adapter._runner is not None
    state = adapter._runner._state
    assert state.tags["Pump"] is True
    assert state.tags["Speed"] == 42
    assert state.tags["Start"] is True
    assert state.tags["DS5"] == 7


def test_launch_with_snapshot_rejects_file_without_plc_data(tmp_path: Path, monkeypatch: Any):
    """A CSV that is not a PLC data dump fails loudly instead of seeding nothing."""
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "tags", raising=False)
    _write_script(
        tmp_path,
        "tags.py",
        "from pyrung.click import ClickBlocks, TagMap\n"
        "from pyrung.core import Bool\n"
        "x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()\n"
        "Sensor = Bool('Sensor')\n"
        "mapping = TagMap({Sensor: c[1]})\n",
    )
    _write_script(
        tmp_path,
        "run.py",
        "from pyrung.core import PLC, Program, rung, out\n"
        "from tags import Sensor\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(Sensor):\n"
        "        out(Sensor)\n"
        "runner = PLC(prog)\n",
    )
    nicknames = tmp_path / "nicknames.csv"
    nicknames.write_text(
        "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n"
        'C1,BIT,"Sensor",0,No,""\n'
    )

    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)

    try:
        messages = _send_request(
            adapter,
            out_stream,
            seq=1,
            command="launch",
            arguments={"program": str(tmp_path / "run.py"), "snapshotPath": str(nicknames)},
        )
    finally:
        sys.modules.pop("tags", None)

    response = _single_response(messages)
    assert response["success"] is False
    assert "no PLC data found in nicknames.csv" in response["message"]


def test_launch_with_snapshot_reports_a_malformed_row_as_a_launch_error(
    tmp_path: Path, monkeypatch: Any
):
    """Fail the launch with the reader's message when the reader rejects a row."""

    def reject(path: Any, **kw: Any) -> Any:
        raise ValueError("row 7: expected 4 cells, found 5")

    monkeypatch.setattr("pyclickplc.read_plc_data", reject)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "tags", raising=False)
    _write_script(
        tmp_path,
        "tags.py",
        "from pyrung.click import ClickBlocks, TagMap\n"
        "from pyrung.core import Bool\n"
        "x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()\n"
        "Sensor = Bool('Sensor')\n"
        "mapping = TagMap({Sensor: c[1]})\n",
    )
    _write_script(
        tmp_path,
        "run.py",
        "from pyrung.core import PLC, Program, rung, out\n"
        "from tags import Sensor\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(Sensor):\n"
        "        out(Sensor)\n"
        "runner = PLC(prog)\n",
    )
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)

    try:
        messages = _send_request(
            adapter,
            out_stream,
            seq=1,
            command="launch",
            arguments={
                "program": str(tmp_path / "run.py"),
                "snapshotPath": str(tmp_path / "data.csv"),
            },
        )
    finally:
        sys.modules.pop("tags", None)

    response = _single_response(messages)
    assert response["success"] is False
    assert "Cannot load snapshot: row 7: expected 4 cells, found 5" in response["message"]


def test_launch_with_snapshot_loads_the_rest_of_a_dump_with_unclear_txt(
    tmp_path: Path, monkeypatch: Any
):
    """Start from the rest of the file and name the TXT addresses that pyclickplc cannot read."""
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "tags", raising=False)
    _write_script(
        tmp_path,
        "tags.py",
        "from pyrung.click import ClickBlocks, TagMap\n"
        "from pyrung.core import Tag, TagType\n"
        "blocks = ClickBlocks()\n"
        "x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks\n"
        "Level = Tag('Level', TagType.INT)\n"
        "First = Tag('First', TagType.CHAR)\n"
        "Unclear = Tag('Unclear', TagType.CHAR, default='z')\n"
        "mapping = TagMap({Level: ds[1], First: txt[1], Unclear: txt[13]})\n",
    )
    _write_script(
        tmp_path,
        "run.py",
        "from pyrung.core import PLC, Program, rung, copy\n"
        "from tags import Level, First, Unclear, txt\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        copy(txt[12], txt[30])\n"
        "        copy(Unclear, txt[31])\n"
        "runner = PLC(prog)\n",
    )
    # CLICK writes a TXT comma without quotes. These rows hold a comma and an empty
    # address, so pyclickplc cannot tell what TXT13..TXT20 hold.
    dump = tmp_path / "data.csv"
    dump.write_text(
        "<DS=START>\n"
        "Address,1,2,3,4,5,6,7,8,9,10,\n"
        "DS1,42,0,0,0,0,0,0,0,0,0,\n"
        "</DS=END>\n"
        "<TXT=START>\n"
        "Address,1,2,3,4,5,6,7,8,9,10,\n"
        "TXT1,A,B,C,,,,,,,,\n"
        "TXT11,H,i,,,,,,,,,,\n"
        "</TXT=END>\n",
        encoding="utf-8",
    )
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)

    try:
        messages = _send_request(
            adapter,
            out_stream,
            seq=1,
            command="launch",
            arguments={"program": str(tmp_path / "run.py"), "snapshotPath": str(dump)},
        )
    finally:
        sys.modules.pop("tags", None)

    response = _single_response(messages)
    assert response["success"] is True, response.get("message")
    skipped = [f"TXT{n}" for n in range(13, 21)]
    assert response["body"] == {"skippedAddresses": skipped}
    assert adapter._runner is not None
    state = adapter._runner._state
    assert state.tags["Level"] == 42
    assert state.tags["First"] == "A"
    assert state.tags["TXT12"] == "i"
    # The tag on TXT13 keeps its power-on value.
    assert state.tags["Unclear"] == "z"

    adapter._drain_internal_events()
    outputs = [event["body"] for event in _events(_drain_messages(out_stream), "output")]
    assert outputs == [
        {
            "category": "console",
            "output": "pyrung skipped TXT13..TXT20 in data.csv and left them at their "
            "power-on values. CLICK writes a TXT comma without quotes, so their values in "
            "the file are unclear. The rest of the file loaded. Check these addresses in "
            "CLICK.\n",
        }
    ]


def test_variables_non_object_arguments_keep_legacy_internal_error_shape(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    adapter.handle_request(
        {
            "seq": 2,
            "type": "request",
            "command": "variables",
            "arguments": [1],
        }
    )
    response = _single_response(_drain_messages(out_stream))
    assert response["success"] is False
    assert response["message"] == "Internal adapter error: 'list' object has no attribute 'get'"


def test_set_breakpoints_non_object_arguments_keep_legacy_internal_error_shape(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    adapter.handle_request(
        {
            "seq": 2,
            "type": "request",
            "command": "setBreakpoints",
            "arguments": [1],
        }
    )
    response = _single_response(_drain_messages(out_stream))
    assert response["success"] is False
    assert response["message"] == "Internal adapter error: 'list' object has no attribute 'get'"


def test_variables_reference_coerces_numeric_string(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="variables",
        arguments={"variablesReference": "1"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert "variables" in response["body"]


def test_stacktrace_startframe_and_levels_coerce_numeric_strings(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=2, command="next")
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=3,
        command="stackTrace",
        arguments={"startFrame": "0", "levels": "1"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["totalFrames"] >= 1
    assert len(response["body"]["stackFrames"]) == 1


def test_pyrung_add_monitor_requires_non_empty_tag(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungAddMonitor",
        arguments={"tag": "   "},
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert response["message"] == "pyrungAddMonitor.tag is required"


def test_pyrung_remove_monitor_requires_int_id(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungRemoveMonitor",
        arguments={"id": "1"},
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert response["message"] == "pyrungRemoveMonitor.id must be an integer"


def test_pyrung_find_label_requires_non_empty_label(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungFindLabel",
        arguments={"label": ""},
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert response["message"] == "pyrungFindLabel.label is required"


def test_set_breakpoints_verifies_instruction_line(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    # line 8 is the `out(light)` instruction in _runner_script.
    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="setBreakpoints",
        arguments={"source": {"path": str(script)}, "lines": [8, 999]},
    )
    response = _single_response(messages)
    breakpoints = response["body"]["breakpoints"]
    assert breakpoints[0]["line"] == 8 and breakpoints[0]["verified"] is True
    assert breakpoints[1]["line"] == 999 and breakpoints[1]["verified"] is False


def test_set_breakpoints_accepts_relative_path(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    relative = os.path.relpath(script, start=Path.cwd())
    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="setBreakpoints",
        arguments={"source": {"path": relative}, "lines": [8]},
    )
    response = _single_response(messages)
    bp = response["body"]["breakpoints"][0]
    assert bp["line"] == 8 and bp["verified"] is True


def test_next_advances_one_rung_and_emits_step_stop(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="next")
    response = _single_response(messages)
    assert response["success"] is True
    stopped = _stopped_events(messages)
    assert stopped and stopped[0]["body"]["reason"] == "step"
    assert adapter._current_rung_index == 0


def test_next_with_empty_logic_runner_keeps_scan_stack_frame(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "empty_runner.py", _empty_logic_runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="next")
    response = _single_response(messages)
    assert response["success"] is True
    stopped = _stopped_events(messages)
    assert stopped and stopped[0]["body"]["reason"] == "step"
    assert adapter._current_step is None

    stack_messages = _send_request(adapter, out_stream, seq=3, command="stackTrace")
    stack_response = _single_response(stack_messages)
    assert stack_response["body"]["stackFrames"][0]["name"] == "Scan"


def test_stepin_enters_subroutine_but_next_skips_to_top_level_rung(tmp_path: Path):
    stepin_out = io.BytesIO()
    stepin_adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=stepin_out)
    script = _write_script(tmp_path, "nested_logic.py", _nested_debug_script())

    _send_request(
        stepin_adapter, stepin_out, seq=1, command="launch", arguments={"program": str(script)}
    )
    _drain_messages(stepin_out)
    _send_request(stepin_adapter, stepin_out, seq=2, command="stepIn")
    _drain_messages(stepin_out)

    call_line = _line_number(script, "call('init_sub')")
    assert stepin_adapter._current_step is not None
    assert stepin_adapter._current_step.kind == "instruction"
    assert stepin_adapter._current_step.subroutine_name is None
    assert stepin_adapter._current_step.source_line == call_line

    _send_request(stepin_adapter, stepin_out, seq=3, command="stepIn")
    _drain_messages(stepin_out)
    assert stepin_adapter._current_step is not None
    assert stepin_adapter._current_step.kind == "instruction"
    assert stepin_adapter._current_step.subroutine_name == "init_sub"

    next_out = io.BytesIO()
    next_adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=next_out)
    _send_request(
        next_adapter, next_out, seq=1, command="launch", arguments={"program": str(script)}
    )
    _drain_messages(next_out)
    _send_request(next_adapter, next_out, seq=2, command="next")
    _drain_messages(next_out)

    assert next_adapter._current_step is not None
    assert next_adapter._current_step.kind == "rung"
    assert next_adapter._current_rung_index == 0


def test_stepout_returns_from_subroutine_to_caller_context(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "nested_logic.py", _nested_debug_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="stepIn")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="stepIn")
    _drain_messages(out_stream)

    assert adapter._current_step is not None
    origin_stack_len = len(adapter._current_step.call_stack)
    assert origin_stack_len > 0

    messages = _send_request(adapter, out_stream, seq=4, command="stepOut")
    response = _single_response(messages)
    assert response["success"] is True
    stopped = _stopped_events(messages)
    assert stopped and stopped[0]["body"]["reason"] == "step"
    assert adapter._current_step is not None
    assert len(adapter._current_step.call_stack) < origin_stack_len


def test_stepout_exits_branch_to_parent_depth(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path, "branch_unpowered.py", _branch_unpowered_after_first_scan_script()
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="stepIn")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="stepIn")
    _drain_messages(out_stream)

    assert adapter._current_step is not None
    origin_depth = adapter._current_step.depth
    assert origin_depth > 0

    messages = _send_request(adapter, out_stream, seq=4, command="stepOut")
    response = _single_response(messages)
    assert response["success"] is True
    stopped = _stopped_events(messages)
    assert stopped and stopped[0]["body"]["reason"] == "step"
    assert adapter._current_step is not None
    assert adapter._current_step.depth < origin_depth


def test_stepout_from_top_level_advances_to_new_scan_context(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="next")
    _drain_messages(out_stream)

    assert adapter._current_step is not None
    assert adapter._current_step.depth == 0
    assert len(adapter._current_step.call_stack) == 0
    origin_ctx = adapter._current_ctx

    messages = _send_request(adapter, out_stream, seq=3, command="stepOut")
    response = _single_response(messages)
    assert response["success"] is True
    stopped = _stopped_events(messages)
    assert stopped and stopped[0]["body"]["reason"] == "step"
    assert adapter._current_step is not None
    assert adapter._current_ctx is not origin_ctx


def test_console_step_from_entry_commits_one_scan_and_opens_none(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    assert adapter._current_ctx is None

    messages = _send_request(
        adapter, out_stream, seq=2, command="evaluate", arguments={"expression": "step"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    stopped = _stopped_events(messages)
    assert stopped and stopped[0]["body"]["reason"] == "step"
    assert adapter._current_ctx is None
    assert adapter._current_scan_id is None
    assert adapter._runner.current_state.scan_id == 1


def test_console_step_from_nested_step_finishes_that_scan(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "nested_logic.py", _nested_debug_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="stepIn")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="stepIn")
    _drain_messages(out_stream)

    assert adapter._current_step is not None
    assert len(adapter._current_step.call_stack) > 0
    origin_ctx = adapter._current_ctx
    origin_scan_id = adapter._current_scan_id

    messages = _send_request(
        adapter, out_stream, seq=4, command="evaluate", arguments={"expression": "step"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    stopped = _stopped_events(messages)
    assert stopped and stopped[0]["body"]["reason"] == "step"
    assert origin_ctx is not None
    assert adapter._current_ctx is None
    assert adapter._runner.current_state.scan_id == origin_scan_id


def test_stepin_walks_chained_builder_substeps_with_friendly_labels_and_trace_lines(
    tmp_path: Path,
):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "chained_debug.py", _chained_builder_debug_script())
    expected_path = os.path.normcase(os.path.normpath(os.path.abspath(str(script))))

    expected = [
        ("Count Up", _line_number(script, "cu_builder = count_up(Ctr, preset=5)")),
        ("Count Down", _line_number(script, "cu_builder = cu_builder.down(Down)")),
        ("Reset", _line_number(script, "cu_builder.reset(Reset)")),
        (
            "Count Down",
            _line_number(script, "cd_builder = count_down(Counter2, preset=5)"),
        ),
        ("Reset", _line_number(script, "cd_builder.reset(Reset)")),
        (
            "Enable",
            _line_number(script, "timer_builder = on_delay(Tmr, preset=50)"),
        ),
        ("Reset", _line_number(script, "timer_builder.reset(Reset)")),
        ("Data", _line_number(script, "shift_builder = shift(C.select(1, 3))")),
        ("Clock", _line_number(script, "shift_builder = shift_builder.clock(Clock)")),
        ("Reset", _line_number(script, "shift_builder.reset(Reset)")),
    ]

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    first_messages = _send_request(adapter, out_stream, seq=2, command="stepIn")
    _single_response(first_messages)
    assert adapter._current_step is not None
    assert adapter._current_step.kind == "instruction"
    assert adapter._current_step.instruction_kind == expected[0][0]
    assert adapter._current_step.source_line == expected[0][1]

    stack_messages = _send_request(adapter, out_stream, seq=3, command="stackTrace")
    stack_response = _single_response(stack_messages)
    assert expected[0][0] in stack_response["body"]["stackFrames"][0]["name"]

    first_trace = _trace_events(first_messages)
    assert first_trace
    first_body = first_trace[0]["body"]
    assert first_body["step"]["instructionKind"] == expected[0][0]
    assert first_body["step"]["line"] == expected[0][1]
    assert first_body["step"]["source"]["path"] == expected_path
    assert len(first_body["regions"]) == 1
    assert len(first_body["regions"][0]["conditions"]) == 1
    assert first_body["regions"][0]["conditions"][0]["line"] == expected[0][1]

    seq = 4
    for instruction_kind, source_line in expected[1:]:
        messages = _send_request(adapter, out_stream, seq=seq, command="stepIn")
        seq += 1
        _single_response(messages)
        assert adapter._current_step is not None
        assert adapter._current_step.kind == "instruction"
        assert adapter._current_step.instruction_kind == instruction_kind
        assert adapter._current_step.source_line == source_line

        traces = _trace_events(messages)
        assert traces
        body = traces[0]["body"]
        assert body["step"]["instructionKind"] == instruction_kind
        assert body["step"]["line"] == source_line
        assert len(body["regions"]) == 1
        conditions = body["regions"][0]["conditions"]
        assert len(conditions) == 1
        assert conditions[0]["line"] == source_line


def test_stacktrace_includes_subroutine_context_when_paused_inside_call(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "nested_logic.py", _nested_debug_script())
    sub_rung_line = _line_number(script, "with rung():")
    expected_path = os.path.normcase(os.path.normpath(os.path.abspath(str(script))))

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="stepIn")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="stepIn")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=4, command="stackTrace")
    response = _single_response(messages)
    frames = response["body"]["stackFrames"]
    sub_frame = next(frame for frame in frames if frame["name"] == "Subroutine init_sub")
    assert sub_frame["source"]["path"] == expected_path
    assert sub_frame["line"] == sub_rung_line


def test_stacktrace_includes_subroutine_name_in_instruction_frame(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "nested_logic.py", _nested_debug_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="stepIn")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="stepIn")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=4, command="stackTrace")
    response = _single_response(messages)
    frames = response["body"]["stackFrames"]
    assert "OutInstruction" in frames[0]["name"]
    assert "init_sub" in frames[0]["name"]


def test_stacktrace_uses_call_instruction_line_when_paused_on_call(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "nested_logic.py", _nested_debug_script())
    call_line = _line_number(script, "call('init_sub')")

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="stepIn")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="stackTrace")
    response = _single_response(messages)
    frames = response["body"]["stackFrames"]
    assert frames[0]["line"] == call_line
    assert "CallInstruction" in frames[0]["name"]


def test_next_emits_trace_event_with_condition_details(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="next")
    traces = _trace_events(messages)
    assert traces
    body = traces[0]["body"]
    assert body["traceVersion"] == DAPAdapter.TRACE_VERSION
    assert body["traceSource"] == "live"
    assert body["scanId"] == 1
    assert body["rungId"] == 0
    assert body["step"]["kind"] == "rung"
    assert body["step"]["enabledState"] == "disabled_local"
    assert body["step"]["displayStatus"] == "disabled"
    assert body["step"]["displayText"] == "[OFF] Rung"
    expected_path = os.path.normcase(os.path.normpath(os.path.abspath(str(script))))
    assert body["step"]["source"]["path"] == expected_path
    regions = body["regions"]
    assert regions
    assert regions[0]["enabledState"] == "disabled_local"
    assert regions[0]["source"]["path"] == expected_path
    conditions = regions[0]["conditions"]
    assert conditions
    assert conditions[0]["status"] == "false"
    assert conditions[0]["source"]["path"] == expected_path
    assert isinstance(conditions[0]["summary"], str) and conditions[0]["summary"]
    assert isinstance(conditions[0]["annotation"], str) and conditions[0]["annotation"].startswith(
        "[F]"
    )
    detail_names = {item["name"] for item in conditions[0]["details"]}
    assert {"tag", "value"}.issubset(detail_names)


def test_trace_body_uses_committed_core_event_when_no_inflight_scan_context(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    # First next stops on scan 1 rung without exhausting the generator.
    _send_request(adapter, out_stream, seq=2, command="next")
    _drain_messages(out_stream)

    # Second next crosses StopIteration and starts scan 2.
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    # Drop in-flight scan context so runner.debug.last_event() falls back to committed data.
    if adapter._scan_gen is not None:
        adapter._scan_gen.close()
    adapter._scan_gen = None
    adapter._current_scan_id = None
    adapter._current_step = None
    adapter._current_ctx = None
    adapter._current_rung = None
    adapter._current_rung_index = None

    body = adapter._current_trace_body_locked()
    assert body is not None
    assert body["traceSource"] == "inspect"
    assert body["scanId"] == 1
    assert body["rungId"] == 0
    assert body["step"]["kind"] == "instruction"
    assert body["regions"]


def test_trace_body_with_unsupported_trace_type_returns_empty_regions(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="next")
    _drain_messages(out_stream)

    assert adapter._runner is not None
    inspect_event = adapter._runner.debug.last_event()
    assert inspect_event is not None
    scan_id, rung_id, event = inspect_event
    adapter._runner._latest_inflight_trace_event = (
        scan_id,
        rung_id,
        RungTraceEvent(
            kind=event.kind,
            source_file=event.source_file,
            source_line=event.source_line,
            end_line=event.end_line,
            subroutine_name=event.subroutine_name,
            depth=event.depth,
            call_stack=event.call_stack,
            enabled_state=event.enabled_state,
            instruction_kind=event.instruction_kind,
            trace="unexpected-trace-type",
        ),
    )

    body = adapter._current_trace_body_locked()
    assert body is not None
    assert body["traceSource"] == "live"
    assert body["regions"] == []


def test_next_trace_formats_composite_conditions_with_operators(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "composite_logic.py", _composite_condition_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="next")
    traces = _trace_events(messages)
    assert traces
    body = traces[0]["body"]
    conditions = body["regions"][0]["conditions"]
    assert conditions

    expression = str(conditions[0]["expression"])
    assert "|" in expression
    assert "&" in expression
    assert "Or" not in expression
    assert "And" not in expression
    details = {item["name"]: item["value"] for item in conditions[0]["details"]}
    terms = str(details.get("terms", ""))
    assert "(true)" in terms or "(false)" in terms
    assert "=True" not in terms
    assert "=False" not in terms
    assert conditions[0]["annotation"].startswith("[")


def test_next_trace_marks_short_circuited_all_of_child_as_skipped(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "all_of_short_circuit.py", _all_of_short_circuit_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="next")
    traces = _trace_events(messages)
    assert traces
    condition = traces[0]["body"]["regions"][0]["conditions"][0]
    details = {item["name"]: item["value"] for item in condition["details"]}
    terms = str(details.get("terms", ""))
    assert "Step(0) == 1(false)" in terms
    assert "AutoMode(skipped)" in terms


def test_next_trace_marks_short_circuited_any_of_child_as_skipped(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "any_of_short_circuit.py", _any_of_short_circuit_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="next")
    traces = _trace_events(messages)
    assert traces
    condition = traces[0]["body"]["regions"][0]["conditions"][0]
    details = {item["name"]: item["value"] for item in condition["details"]}
    terms = str(details.get("terms", ""))
    assert "Step(0) == 0(true)" in terms
    assert "AutoMode(skipped)" in terms


def test_next_trace_any_of_with_rise_term_keeps_skipped_child(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path, "any_of_rise_short_circuit.py", _any_of_rise_short_circuit_script()
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="next")
    traces = _trace_events(messages)
    assert traces
    condition = traces[0]["body"]["regions"][0]["conditions"][0]
    details = {item["name"]: item["value"] for item in condition["details"]}
    terms = str(details.get("terms", "")).lower()
    assert "prev(false)" in terms
    assert "automode(skipped)" in terms


def test_next_trace_emits_pointer_condition_details(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "pointer_logic.py", _indirect_condition_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="next")
    traces = _trace_events(messages)
    assert traces
    condition = traces[0]["body"]["regions"][0]["conditions"][0]
    assert condition["status"] == "false"
    assert condition["expression"] == "Step[CurStep] == DebugStep"

    details = {item["name"]: item["value"] for item in condition["details"]}
    assert details["left"] == "Step[1]"
    assert details["left_value"] == "0"
    assert details["right_value"] == "5"
    assert details["left_pointer_expr"] == "Step[CurStep]"
    assert details["left_pointer"] == "CurStep"
    assert details["left_pointer_value"] == "1"


def test_next_trace_emits_right_pointer_condition_details(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "right_pointer_logic.py", _right_indirect_condition_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="next")
    traces = _trace_events(messages)
    assert traces
    condition = traces[0]["body"]["regions"][0]["conditions"][0]
    # DebugStep=5, Step[CurStep=1]=0 → 5 != 0 → false
    assert condition["status"] == "false"
    assert condition["expression"] == "DebugStep == Step[CurStep]"

    details = {item["name"]: item["value"] for item in condition["details"]}
    assert details["right"] == "Step[1]"
    assert details["right_value"] == "0"
    assert details["right_pointer_expr"] == "Step[CurStep]"
    assert details["right_pointer"] == "CurStep"
    assert details["right_pointer_value"] == "1"


def test_next_trace_collapses_right_pointer_expression_to_resolved_tag(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path, "right_pointer_expr_logic.py", _right_indirect_expr_condition_script()
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="next")
    traces = _trace_events(messages)
    assert traces
    condition = traces[0]["body"]["regions"][0]["conditions"][0]
    # DebugStep=5, Step[CurStep + 1 = 5]=5 -> 5 == 5 -> true
    assert condition["status"] == "true"

    details = {item["name"]: item["value"] for item in condition["details"]}
    assert details["right"] == "Step[5]"
    assert details["right_value"] == "5"
    assert "right_pointer_expr" not in details


def test_set_breakpoints_verifies_subroutine_line(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "nested_logic.py", _nested_debug_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    sub_line = _line_number(script, "out(sub_light)")
    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="setBreakpoints",
        arguments={"source": {"path": str(script)}, "lines": [sub_line, 9999]},
    )
    response = _single_response(messages)
    breakpoints = response["body"]["breakpoints"]
    assert breakpoints[0]["line"] == sub_line and breakpoints[0]["verified"] is True
    assert breakpoints[1]["line"] == 9999 and breakpoints[1]["verified"] is False


def test_continue_hits_subroutine_breakpoint(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "nested_logic.py", _nested_debug_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    sub_line = _line_number(script, "out(sub_light)")
    _send_request(
        adapter,
        out_stream,
        seq=2,
        command="setBreakpoints",
        arguments={"source": {"path": str(script)}, "lines": [sub_line]},
    )
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="continue")
    response = _single_response(messages)
    assert response["success"] is True

    assert _wait_for_stop_reason(adapter, out_stream, reason="breakpoint") is True
    assert adapter._current_step is not None
    assert adapter._current_step.kind == "subroutine"
    assert adapter._current_step.subroutine_name == "init_sub"


def test_launch_sets_dap_env_flag_to_skip_script_autorun(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "nested_autorun.py", _nested_debug_autorun_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="stepIn")
    _drain_messages(out_stream)

    assert adapter._current_step is not None
    assert adapter._current_step.kind == "instruction"


def test_live_trace_has_no_region_for_a_rung_that_an_end_skipped(tmp_path: Path):
    adapter, out_stream, script = _end_early_adapter(tmp_path)
    skipped_line = _line_number(script, "with rung(Count > 0)")

    def region_lines() -> set[int]:
        with adapter._state_lock:
            body = adapter._live_trace_body_locked()
        assert body is not None
        return {region["line"] for region in body["regions"]}

    _send_request(adapter, out_stream, seq=3, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)
    assert skipped_line not in region_lines()

    # The adapter has already begun the next scan, so the patch lands a scan later.
    _release_the_end(adapter)
    _send_request(adapter, out_stream, seq=4, command="evaluate", arguments={"expression": "step"})
    _send_request(adapter, out_stream, seq=5, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)
    assert adapter._runner is not None
    assert adapter._runner.current_state.tags["Stop"] is False
    assert skipped_line in region_lines()


def test_a_breakpoint_on_a_rung_that_an_end_skips_fires_once_the_end_is_off(tmp_path: Path):
    adapter, out_stream, script = _end_early_adapter(tmp_path)
    _send_request(
        adapter,
        out_stream,
        seq=3,
        command="setBreakpoints",
        arguments={"source": {"path": str(script)}, "lines": [_line_number(script, "out(Lamp)")]},
    )
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=4, command="continue")
    assert _wait_for_stop_reason(adapter, out_stream, reason="breakpoint", attempts=20) is False
    _send_request(adapter, out_stream, seq=5, command="pause")
    assert _wait_for_stop_reason(adapter, out_stream, reason="pause") is True

    _release_the_end(adapter)
    started = _send_request(adapter, out_stream, seq=6, command="continue")
    assert _wait_for_stop_reason(adapter, out_stream, reason="breakpoint", already=started) is True
    assert adapter._current_rung_index == 2


def test_stepin_from_an_end_goes_to_the_first_rung_of_the_next_scan(tmp_path: Path):
    adapter, out_stream, script = _end_early_adapter(tmp_path)
    _send_request(adapter, out_stream, seq=3, command="stepIn")
    _send_request(adapter, out_stream, seq=4, command="stepIn")
    _drain_messages(out_stream)
    assert adapter._current_step is not None
    assert adapter._current_step.source_line == _line_number(script, "end_early()")
    scan_id = adapter._current_scan_id
    assert scan_id is not None

    _send_request(adapter, out_stream, seq=5, command="stepIn")
    _drain_messages(out_stream)
    assert adapter._current_scan_id == scan_id + 1
    assert adapter._current_rung_index == 0
    assert adapter._current_step.source_line == _line_number(script, "math(Count + 1, Count)")


def test_stepin_with_unpowered_branch_stays_on_top_rung(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path, "branch_unpowered.py", _branch_unpowered_after_first_scan_script()
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    # First scan executes branch and oneshot sets Step=1.
    _send_request(adapter, out_stream, seq=2, command="next")
    _drain_messages(out_stream)
    assert adapter._current_step is not None
    assert adapter._current_step.kind == "rung"

    # Subsequent scans have Step!=0, so parent rung false and branch should not be surfaced.
    _send_request(adapter, out_stream, seq=3, command="stepIn")
    _drain_messages(out_stream)
    assert adapter._current_step is not None
    assert adapter._current_step.kind == "instruction"

    _send_request(adapter, out_stream, seq=4, command="stepIn")
    _drain_messages(out_stream)
    assert adapter._current_step is not None
    assert adapter._current_step.kind == "instruction"


def test_stepin_skips_powered_branch_when_no_subroutine(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "branch_only.py", _branch_unpowered_after_first_scan_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    # First scan has a powered branch but no subroutine call.
    _send_request(adapter, out_stream, seq=2, command="stepIn")
    _drain_messages(out_stream)
    assert adapter._current_step is not None
    assert adapter._current_step.kind == "instruction"


def test_stepin_skips_branch_and_enters_subroutine(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "branch_then_call.py", _branch_then_call_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=2, command="stepIn")
    _drain_messages(out_stream)
    assert adapter._current_step is not None
    assert adapter._current_step.kind == "instruction"


def test_continue_hits_breakpoint_and_emits_stopped_event(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(
        adapter,
        out_stream,
        seq=2,
        command="setBreakpoints",
        arguments={"source": {"path": str(script)}, "lines": [8]},
    )
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="continue")
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["allThreadsContinued"] is True

    assert _wait_for_stop_reason(adapter, out_stream, reason="breakpoint") is True


def test_pause_stops_running_continue_loop(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=2, command="continue")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="pause")
    _drain_messages(out_stream)

    assert _wait_for_stop_reason(adapter, out_stream, reason="pause") is True


def test_continue_pause_cycles_emit_single_pause_stop_per_cycle(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    seq = 2
    for _ in range(3):
        _send_request(adapter, out_stream, seq=seq, command="continue")
        seq += 1
        _drain_messages(out_stream)
        _send_request(adapter, out_stream, seq=seq, command="pause")
        seq += 1
        _drain_messages(out_stream)

        pause_stops = 0
        for _ in range(100):
            flushed = _drain_messages(out_stream)
            for stopped in _stopped_events(flushed):
                if stopped["body"]["reason"] == "pause":
                    pause_stops += 1
            if pause_stops:
                break
            _drain_internal_events_with_wait(adapter)
        assert pause_stops == 1

        # After a pause transition, additional drains should not emit duplicate stops.
        for _ in range(5):
            adapter._drain_internal_events()
            flushed = _drain_messages(out_stream)
            assert _stopped_events(flushed) == []


def test_continue_breakpoint_stop_emits_trace_once(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    _send_request(
        adapter,
        out_stream,
        seq=3,
        command="setBreakpoints",
        arguments={"source": {"path": str(script)}, "lines": [8]},
    )
    _drain_messages(out_stream)

    # The worker can stop before the continue request returns, so keep its messages.
    started = _send_request(adapter, out_stream, seq=4, command="continue")

    breakpoint_stops = 0
    frames = 0
    for _ in range(100):
        flushed = started + _drain_messages(out_stream)
        started = []
        for stopped in _stopped_events(flushed):
            if stopped["body"]["reason"] == "breakpoint":
                breakpoint_stops += 1
        frames += len(_scan_frame_events(flushed))
        if breakpoint_stops and frames:
            break
        _drain_internal_events_with_wait(adapter)

    assert breakpoint_stops == 1
    assert frames >= 1

    for _ in range(5):
        adapter._drain_internal_events()
        flushed = _drain_messages(out_stream)
        assert _stopped_events(flushed) == []


def test_variables_overlay_pending_mid_scan_values(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic_two_rung.py", _two_rung_unconditional_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    # First next lands on rung 0 step (before instructions).
    _send_request(adapter, out_stream, seq=2, command="next")
    _drain_messages(out_stream)
    # Second next advances past rung 0 content, landing on rung 1 step.
    # Rung 0's out(light) has now executed; its effect is pending in the scan context.
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=4,
        command="variables",
        arguments={"variablesReference": adapter.TAGS_SCOPE_REF},
    )
    response = _single_response(messages)
    variables = {item["name"]: item["value"] for item in response["body"]["variables"]}
    assert variables["Light"] == "True"


@pytest.mark.parametrize(
    ("line", "light"),
    [
        ("force Light false", "False"),
        ("unforce Light", "True"),
        ("clear_forces", "True"),
    ],
)
def test_a_force_command_while_paused_mid_scan_starts_the_scan_again(
    tmp_path: Path, line: str, light: str
):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic_two_rung.py", _two_rung_unconditional_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    if not line.startswith("force"):
        assert adapter._runner is not None
        adapter._runner.force("Light", False)
    # Pause the scan after rung 0 has written Light.
    _send_request(adapter, out_stream, seq=2, command="next")
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)
    assert adapter._scan_gen is not None

    messages = _send_request(
        adapter, out_stream, seq=7, command="evaluate", arguments={"expression": line}
    )
    assert _single_response(messages)["success"] is True
    assert adapter._scan_gen is None

    _send_request(adapter, out_stream, seq=5, command="next")
    _send_request(adapter, out_stream, seq=6, command="next")
    messages = _send_request(
        adapter,
        out_stream,
        seq=7,
        command="variables",
        arguments={"variablesReference": adapter.TAGS_SCOPE_REF},
    )
    response = _single_response(messages)
    variables = {item["name"]: item["value"] for item in response["body"]["variables"]}
    assert variables["Light"] == light


def _paused_in_a_later_scan(
    tmp_path: Path, forces: dict[str, Any] | None = None
) -> tuple[DAPAdapter, io.BytesIO]:
    """Pause on rung 1 of a scan that follows a scan stepped to its end."""
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic_two_rung.py", _two_rung_unconditional_script())
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    # Scan frames go out only after configurationDone.
    _send_request(adapter, out_stream, seq=10, command="configurationDone")
    assert adapter._runner is not None
    for name, value in (forces or {}).items():
        adapter._runner.force(name, value)
    for seq in range(2, 7):
        _send_request(adapter, out_stream, seq=seq, command="next")
    _drain_messages(out_stream)
    assert adapter._scan_gen is not None
    assert adapter._current_rung_index == 0
    return adapter, out_stream


@pytest.mark.parametrize(
    ("line", "forces"),
    [
        ("force Light True", {"Light": True}),
        ("unforce Light", {}),
        ("clear_forces", {}),
    ],
    ids=["force same", "unforce", "clear"],
)
def test_a_force_command_that_changes_no_force_keeps_the_paused_scan(
    tmp_path: Path, line: str, forces: dict[str, Any]
):
    adapter, out_stream = _paused_in_a_later_scan(tmp_path, forces)
    step = adapter._current_step

    _send_request(
        adapter,
        out_stream,
        seq=7,
        command="evaluate",
        arguments={"expression": line, "context": "repl"},
    )

    assert adapter._scan_gen is not None
    assert adapter._current_step is step


def test_a_dropped_paused_scan_leaves_the_editor_at_the_scan_boundary(tmp_path: Path):
    adapter, out_stream = _paused_in_a_later_scan(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=7,
        command="evaluate",
        arguments={"expression": "force Light false"},
    )

    assert adapter._scan_gen is None
    # The frame shows the last committed scan, not the dropped step.
    frames = _scan_frame_events(messages)
    assert frames
    assert frames[-1]["body"]["trace"]["step"] is None
    # A later request that sends a frame must not bring the dropped step back.
    messages = _send_request(
        adapter, out_stream, seq=8, command="evaluate", arguments={"expression": "patch Light true"}
    )
    assert all(frame["body"]["trace"]["step"] is None for frame in _scan_frame_events(messages))


def test_evaluate_force_commands_mutate_force_map(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "force Button true"},
    )
    assert adapter._runner is not None
    assert adapter._runner.forces["Button"] is True

    _send_request(
        adapter,
        out_stream,
        seq=3,
        command="evaluate",
        arguments={"expression": "unforce Button"},
    )
    assert "Button" not in adapter._runner.forces

    _send_request(
        adapter,
        out_stream,
        seq=4,
        command="evaluate",
        arguments={"expression": "force Button false"},
    )
    _send_request(
        adapter,
        out_stream,
        seq=5,
        command="evaluate",
        arguments={"expression": "clear_forces"},
    )
    assert dict(adapter._runner.forces) == {}


def test_evaluate_watch_predicate_expression_returns_boolean_result(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path, "conditional_logic.py", _conditional_breakpoint_script(button=True)
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "Button == true", "context": "watch"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["result"] == "True"


def test_evaluate_watch_bare_tag_returns_raw_value(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path,
        "seeded_state.py",
        (
            "from pyrung.core import PLC\n"
            "from pyrung.core.state import SystemState\n"
            "\n"
            "runner = PLC(initial_state=SystemState().with_tags({'Counter': 7}))\n"
        ),
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "Counter", "context": "watch"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["result"] == "7"


def test_evaluate_watch_udt_count_one_qualified_reference_resolves(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path,
        "udt_state.py",
        (
            "from pyrung.core import Bool, PLC, UDT\n"
            "from pyrung.core.state import SystemState\n"
            "\n"
            "class TmrType(UDT):\n"
            "    GreenDone: Bool\n"
            "Tmr = TmrType()\n"
            "\n"
            "runner = PLC(initial_state=SystemState().with_tags({'Tmr_GreenDone': True}))\n"
        ),
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "Tmr.GreenDone == true", "context": "watch"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["result"] == "True"


def test_evaluate_watch_indexed_tag_reference_resolves(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path,
        "indexed_state.py",
        (
            "from pyrung.core import PLC\n"
            "from pyrung.core.state import SystemState\n"
            "\n"
            "runner = PLC(initial_state=SystemState().with_tags({'DS1': 123}))\n"
        ),
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "DS[1]", "context": "watch"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["result"] == "123"


def test_evaluate_watch_struct_instance_reference_resolves_with_unique_suffix(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path,
        "struct_state.py",
        (
            "from pyrung.core import PLC\n"
            "from pyrung.core.state import SystemState\n"
            "\n"
            "runner = PLC(initial_state=SystemState().with_tags({'Alarm1_id': 42}))\n"
        ),
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "alarms[1].id", "context": "watch"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["result"] == "42"


def test_evaluate_watch_named_array_instance_reference_resolves(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path,
        "named_array_state.py",
        (
            "from pyrung.core import PLC\n"
            "from pyrung.core.state import SystemState\n"
            "\n"
            "runner = PLC(initial_state=SystemState().with_tags({'SubName1_xCall': 9}))\n"
        ),
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "SubName[1].xCall", "context": "watch"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["result"] == "9"


def test_evaluate_watch_field_index_reference_resolves(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path,
        "field_index_state.py",
        (
            "from pyrung.core import PLC\n"
            "from pyrung.core.state import SystemState\n"
            "\n"
            "runner = PLC(initial_state=SystemState().with_tags({'SubName1_xCall': 9}))\n"
        ),
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "SubName.xCall[1]", "context": "watch"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["result"] == "9"


def test_evaluate_watch_struct_instance_reference_ambiguous_suffix_errors(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path,
        "struct_state_ambiguous.py",
        (
            "from pyrung.core import PLC\n"
            "from pyrung.core.state import SystemState\n"
            "\n"
            "runner = PLC(\n"
            "    initial_state=SystemState().with_tags({'Alarm1_id': 42, 'Pump1_id': 84})\n"
            ")\n"
        ),
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "items[1].id", "context": "watch"},
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert "Unknown tag or memory reference: items[1].id" in response["message"]


def test_evaluate_watch_uses_pending_values_mid_scan(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic_two_rung.py", _two_rung_unconditional_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    # First next lands on rung 0 step (before instructions).
    _send_request(adapter, out_stream, seq=2, command="next")
    _drain_messages(out_stream)
    # Second next advances past rung 0 content, landing on rung 1 step.
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=4,
        command="evaluate",
        arguments={"expression": "Light", "context": "watch"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["result"] == "True"


def test_evaluate_watch_unknown_reference_returns_error(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "MissingTag", "context": "watch"},
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert "Unknown tag or memory reference: MissingTag" in response["message"]


def test_evaluate_repl_non_command_points_to_watch(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "Button == true", "context": "repl"},
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert "add it to the Watch panel." in response["message"]


def test_conditional_breakpoint_stops_when_condition_is_true(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path, "conditional_logic.py", _conditional_breakpoint_script(button=True)
    )
    line = _line_number(script, "out(light)")

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    set_messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="setBreakpoints",
        arguments={
            "source": {"path": str(script)},
            "breakpoints": [{"line": line, "condition": "Button == true"}],
        },
    )
    set_response = _single_response(set_messages)
    assert set_response["body"]["breakpoints"][0]["verified"] is True

    _send_request(adapter, out_stream, seq=3, command="continue")
    _drain_messages(out_stream)

    assert _wait_for_stop_reason(adapter, out_stream, reason="breakpoint") is True


def test_set_breakpoints_with_bad_condition_returns_unverified(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())
    line = _line_number(script, "out(light)")

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="setBreakpoints",
        arguments={
            "source": {"path": str(script)},
            "breakpoints": [{"line": line, "condition": "MotorTemp >>"}],
        },
    )
    response = _single_response(messages)
    breakpoint = response["body"]["breakpoints"][0]
    assert breakpoint["verified"] is False
    assert "Expected literal value" in breakpoint["message"]


def test_snapshot_logpoint_emits_snapshot_event_and_label_lookup(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "monitor_change.py", _monitor_change_script())
    line = _line_number(script, "out(Tick)")

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=3,
        command="setBreakpoints",
        arguments={
            "source": {"path": str(script)},
            "breakpoints": [{"line": line, "logMessage": "Snapshot: tick_hit"}],
        },
    )
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=4, command="continue")
    _drain_messages(out_stream)

    saw_snapshot = False
    saw_output = False
    snapshot_event_body: dict[str, Any] | None = None
    for _ in range(100):
        _drain_internal_events_with_wait(adapter)
        flushed = _drain_messages(out_stream)
        for frame in _scan_frame_events(flushed):
            body = frame.get("body", {})
            for s in body.get("snapshots", []):
                if s.get("label") == "tick_hit":
                    saw_snapshot = True
                    snapshot_event_body = s
            for o in body.get("outputs", []):
                if "Snapshot taken: tick_hit" in o:
                    saw_output = True
        if saw_snapshot and saw_output:
            break
    assert saw_snapshot is True
    assert saw_output is True
    assert snapshot_event_body is not None
    assert isinstance(snapshot_event_body.get("rtcIso"), str)
    assert isinstance(snapshot_event_body.get("rtcOffsetSeconds"), (int, float))

    _send_request(adapter, out_stream, seq=5, command="pause")
    _drain_messages(out_stream)
    assert _wait_for_stop_reason(adapter, out_stream, reason="pause") is True

    messages = _send_request(
        adapter,
        out_stream,
        seq=6,
        command="pyrungFindLabel",
        arguments={"label": "tick_hit"},
    )
    response = _single_response(messages)
    matches = response["body"]["matches"]
    assert matches
    assert matches[0]["scanId"] >= 1
    assert isinstance(matches[0]["rtcIso"], str)
    assert isinstance(matches[0]["rtcOffsetSeconds"], (int, float))


def test_snapshot_logpoint_labels_active_scan(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "snapshot_once.py", _snapshot_once_script())
    line = _line_number(script, "out(Tick)")

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=3,
        command="setBreakpoints",
        arguments={
            "source": {"path": str(script)},
            "breakpoints": [
                {
                    "line": line,
                    "condition": "Tick == false",
                    "logMessage": "Snapshot: tick_once",
                }
            ],
        },
    )
    _drain_messages(out_stream)

    # Tick changes only in the first scan. The frame of that scan can arrive with the answer
    # to `continue`, so keep these messages.
    flushed = _send_request(adapter, out_stream, seq=4, command="continue")

    snapshot_scan_id = None
    for _ in range(100):
        for frame in _scan_frame_events(flushed):
            for s in frame.get("body", {}).get("snapshots", []):
                if s.get("label") == "tick_once":
                    snapshot_scan_id = int(s["scanId"])
                    break
            if snapshot_scan_id is not None:
                break
        if snapshot_scan_id is not None:
            break
        _drain_internal_events_with_wait(adapter)
        flushed = _drain_messages(out_stream)
    assert snapshot_scan_id is not None

    _send_request(adapter, out_stream, seq=5, command="pause")
    _drain_messages(out_stream)
    assert _wait_for_stop_reason(adapter, out_stream, reason="pause") is True

    messages = _send_request(
        adapter,
        out_stream,
        seq=6,
        command="pyrungFindLabel",
        arguments={"label": "tick_once"},
    )
    response = _single_response(messages)
    matches = response["body"]["matches"]
    assert len(matches) == 1
    assert matches[0]["scanId"] == snapshot_scan_id
    assert snapshot_scan_id == 1
    assert isinstance(matches[0]["rtcIso"], str)
    assert isinstance(matches[0]["rtcOffsetSeconds"], (int, float))


def test_plain_logpoint_emits_output_and_execution_continues(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "monitor_change.py", _monitor_change_script())
    line = _line_number(script, "out(Tick)")

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=3,
        command="setBreakpoints",
        arguments={
            "source": {"path": str(script)},
            "breakpoints": [{"line": line, "logMessage": "Tick executed"}],
        },
    )
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=4, command="continue")
    _drain_messages(out_stream)

    found_output = False
    for _ in range(100):
        _drain_internal_events_with_wait(adapter)
        flushed = _drain_messages(out_stream)
        for frame in _scan_frame_events(flushed):
            for o in frame.get("body", {}).get("outputs", []):
                if "Tick executed" in o:
                    found_output = True
                    break
            if found_output:
                break
        if found_output:
            break
    assert found_output is True

    _send_request(adapter, out_stream, seq=5, command="pause")
    _drain_messages(out_stream)
    assert _wait_for_stop_reason(adapter, out_stream, reason="pause") is True


def test_source_breakpoint_hit_condition_triggers_on_every_nth_hit(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "monitor_change.py", _monitor_change_script())
    line = _line_number(script, "out(Tick)")

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="setBreakpoints",
        arguments={
            "source": {"path": str(script)},
            "breakpoints": [{"line": line, "hitCondition": "2"}],
        },
    )
    response = _single_response(messages)
    assert response["body"]["breakpoints"][0]["verified"] is True

    _send_request(adapter, out_stream, seq=3, command="continue")
    _drain_messages(out_stream)
    assert _wait_for_stop_reason(adapter, out_stream, reason="breakpoint") is True
    first_scan = adapter._current_scan_id
    assert first_scan is not None

    _send_request(adapter, out_stream, seq=4, command="continue")
    _drain_messages(out_stream)
    assert _wait_for_stop_reason(adapter, out_stream, reason="breakpoint") is True
    second_scan = adapter._current_scan_id
    assert second_scan is not None
    assert second_scan == first_scan + 2


def test_step_next_emits_plain_logpoint_output(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "monitor_change.py", _monitor_change_script())
    line = _line_number(script, "out(Tick)")

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=2,
        command="setBreakpoints",
        arguments={
            "source": {"path": str(script)},
            "breakpoints": [{"line": line, "logMessage": "step log"}],
        },
    )
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    output_event = _wait_for_event(
        adapter,
        out_stream,
        event_name="output",
        predicate=lambda event: "step log" in str(event.get("body", {}).get("output", "")),
    )
    assert output_event is not None


def test_step_next_emits_snapshot_event_and_labels_history(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "monitor_change.py", _monitor_change_script())
    line = _line_number(script, "out(Tick)")

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=2,
        command="setBreakpoints",
        arguments={
            "source": {"path": str(script)},
            "breakpoints": [{"line": line, "logMessage": "Snapshot: step_snapshot"}],
        },
    )
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=4, command="next")
    _drain_messages(out_stream)

    snapshot_event = _wait_for_event(
        adapter,
        out_stream,
        event_name="pyrungSnapshot",
        predicate=lambda event: event.get("body", {}).get("label") == "step_snapshot",
    )
    assert snapshot_event is not None
    snapshot_scan_id = int(snapshot_event["body"]["scanId"])
    assert isinstance(snapshot_event["body"]["rtcIso"], str)
    assert isinstance(snapshot_event["body"]["rtcOffsetSeconds"], (int, float))

    messages = _send_request(
        adapter,
        out_stream,
        seq=5,
        command="pyrungFindLabel",
        arguments={"label": "step_snapshot"},
    )
    response = _single_response(messages)
    matches = response["body"]["matches"]
    assert matches
    assert int(matches[0]["scanId"]) == snapshot_scan_id
    assert isinstance(matches[0]["rtcIso"], str)
    assert isinstance(matches[0]["rtcOffsetSeconds"], (int, float))


def test_next_with_source_breakpoint_reports_step_reason(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "monitor_change.py", _monitor_change_script())
    line = _line_number(script, "out(Tick)")

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=2,
        command="setBreakpoints",
        arguments={"source": {"path": str(script)}, "breakpoints": [{"line": line}]},
    )
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="next")
    stops = _stopped_events(messages)
    assert stops
    assert stops[0]["body"]["reason"] == "step"


def test_monitor_scope_and_variables_requests(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path, "conditional_logic.py", _conditional_breakpoint_script(button=True)
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    add_messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungAddMonitor",
        arguments={"tag": "Button"},
    )
    add_response = _single_response(add_messages)
    monitor_id = add_response["body"]["id"]
    assert add_response["body"]["tag"] == "Button"

    scope_messages = _send_request(adapter, out_stream, seq=3, command="scopes")
    scope_response = _single_response(scope_messages)
    scopes = scope_response["body"]["scopes"]
    monitor_scope = next(scope for scope in scopes if scope["name"] == "PLC Monitors")

    variable_messages = _send_request(
        adapter,
        out_stream,
        seq=4,
        command="variables",
        arguments={"variablesReference": monitor_scope["variablesReference"]},
    )
    variable_response = _single_response(variable_messages)
    monitor_values = {
        entry["name"]: entry["value"] for entry in variable_response["body"]["variables"]
    }
    assert monitor_values["Button"] == "True"

    remove_messages = _send_request(
        adapter,
        out_stream,
        seq=5,
        command="pyrungRemoveMonitor",
        arguments={"id": monitor_id},
    )
    remove_response = _single_response(remove_messages)
    assert remove_response["body"]["removed"] is True


def test_data_breakpoint_info_and_stop_on_change(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "monitor_change.py", _monitor_change_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungAddMonitor",
        arguments={"tag": "Tick"},
    )
    _drain_messages(out_stream)

    info_messages = _send_request(
        adapter,
        out_stream,
        seq=3,
        command="dataBreakpointInfo",
        arguments={"variablesReference": adapter.MONITORS_SCOPE_REF, "name": "Tick"},
    )
    info_response = _single_response(info_messages)
    data_id = info_response["body"]["dataId"]
    assert data_id == "tag:Tick"

    set_data_messages = _send_request(
        adapter,
        out_stream,
        seq=4,
        command="setDataBreakpoints",
        arguments={"breakpoints": [{"dataId": data_id}]},
    )
    set_data_response = _single_response(set_data_messages)
    assert set_data_response["body"]["breakpoints"][0]["verified"] is True

    _send_request(adapter, out_stream, seq=5, command="continue")
    _drain_messages(out_stream)

    assert _wait_for_stop_reason(adapter, out_stream, reason="data breakpoint") is True


def test_set_data_breakpoints_preserves_response_order(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "monitor_change.py", _monitor_change_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungAddMonitor",
        arguments={"tag": "Tick"},
    )
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=3,
        command="setDataBreakpoints",
        arguments={
            "breakpoints": [
                {"dataId": "tag:Tick"},
                {"dataId": "   "},
            ]
        },
    )
    response = _single_response(messages)
    breakpoints = response["body"]["breakpoints"]
    assert len(breakpoints) == 2
    assert breakpoints[0]["verified"] is True
    assert breakpoints[1]["verified"] is False
    assert breakpoints[1]["message"] == "dataId is required"


def test_data_breakpoint_hit_condition_triggers_on_every_nth_change(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "counter_change.py", _counter_change_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungAddMonitor",
        arguments={"tag": "Counter"},
    )
    _drain_messages(out_stream)

    set_messages = _send_request(
        adapter,
        out_stream,
        seq=3,
        command="setDataBreakpoints",
        arguments={"breakpoints": [{"dataId": "tag:Counter", "hitCondition": "2"}]},
    )
    set_response = _single_response(set_messages)
    assert set_response["body"]["breakpoints"][0]["verified"] is True

    _send_request(adapter, out_stream, seq=4, command="continue")
    _drain_messages(out_stream)
    assert _wait_for_stop_reason(adapter, out_stream, reason="data breakpoint") is True
    first_scan = adapter._runner.current_state.scan_id if adapter._runner is not None else None
    assert first_scan is not None

    _send_request(adapter, out_stream, seq=5, command="continue")
    _drain_messages(out_stream)
    assert _wait_for_stop_reason(adapter, out_stream, reason="data breakpoint") is True
    second_scan = adapter._runner.current_state.scan_id if adapter._runner is not None else None
    assert second_scan is not None
    assert second_scan == first_scan + 2


def test_monitor_callback_emits_custom_event(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "monitor_change.py", _monitor_change_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    _send_request(
        adapter,
        out_stream,
        seq=3,
        command="pyrungAddMonitor",
        arguments={"tag": "Tick"},
    )
    _drain_messages(out_stream)

    # Tick changes only in the first scan. The frame of that scan can arrive with the answer
    # to `continue`, so keep these messages.
    flushed = _send_request(adapter, out_stream, seq=4, command="continue")

    found_monitor = None
    for _ in range(100):
        for frame in _scan_frame_events(flushed):
            for m in frame.get("body", {}).get("monitors", []):
                if m.get("tag") == "Tick":
                    found_monitor = m
                    break
            if found_monitor:
                break
        if found_monitor:
            break
        _drain_internal_events_with_wait(adapter)
        flushed = _drain_messages(out_stream)
    assert found_monitor is not None
    assert found_monitor["tag"] == "Tick"

    _send_request(adapter, out_stream, seq=5, command="pause")
    _drain_messages(out_stream)
    assert _wait_for_stop_reason(adapter, out_stream, reason="pause") is True


def test_shutdown_clears_monitor_and_data_breakpoint_registrations(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "monitor_change.py", _monitor_change_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungAddMonitor",
        arguments={"tag": "Tick"},
    )
    _drain_messages(out_stream)
    _send_request(
        adapter,
        out_stream,
        seq=3,
        command="setDataBreakpoints",
        arguments={"breakpoints": [{"dataId": "tag:Tick"}]},
    )
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=4, command="terminate")
    _drain_messages(out_stream)

    assert adapter._monitor_handles == {}
    assert adapter._monitor_meta == {}
    assert adapter._monitor_values == {}
    assert adapter._data_bp_handles == {}
    assert adapter._data_bp_meta == {}


# ---------------------------------------------------------------------------
# pyrungHistoryInfo / pyrungSeek
# ---------------------------------------------------------------------------


def test_pyrung_history_info_returns_range_at_entry(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="pyrungHistoryInfo")
    response = _single_response(messages)
    assert response["success"] is True
    body = response["body"]
    assert body["minScanId"] == 0
    assert body["maxScanId"] == 0
    assert body["playhead"] == 0
    assert body["count"] == 1


def test_pyrung_history_info_grows_after_stepping(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=2, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=4, command="pyrungHistoryInfo")
    response = _single_response(messages)
    body = response["body"]
    assert body["minScanId"] == 0
    assert body["maxScanId"] > 0
    assert body["count"] > 1


def test_pyrung_seek_returns_tags_at_scan(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _unconditional_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    # Step a couple of scans so history accumulates.
    _send_request(adapter, out_stream, seq=2, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)

    # Seek back to scan 0.
    messages = _send_request(
        adapter, out_stream, seq=4, command="pyrungSeek", arguments={"scanId": 0}
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["scanId"] == 0
    assert "tags" in response["body"]


def test_pyrung_seek_requires_integer_scan_id(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter, out_stream, seq=2, command="pyrungSeek", arguments={"scanId": "abc"}
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert "integer" in response["message"]


def test_pyrung_seek_rejects_evicted_scan(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter, out_stream, seq=2, command="pyrungSeek", arguments={"scanId": 999}
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert "not retained" in response["message"]


def test_pyrung_seek_updates_playhead(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _unconditional_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=2, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)

    # Playhead should be at the latest scan after stepping.
    messages = _send_request(adapter, out_stream, seq=3, command="pyrungHistoryInfo")
    info_after_step = _single_response(messages)["body"]
    assert info_after_step["playhead"] == info_after_step["maxScanId"]

    # Seek to scan 0.
    _send_request(adapter, out_stream, seq=4, command="pyrungSeek", arguments={"scanId": 0})
    _drain_messages(out_stream)

    # Playhead should now be 0.
    messages = _send_request(adapter, out_stream, seq=5, command="pyrungHistoryInfo")
    info_after_seek = _single_response(messages)["body"]
    assert info_after_seek["playhead"] == 0


def test_history_requests_succeed_while_continue_is_running_and_pause_still_works(
    tmp_path: Path,
):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "history_changes.py", _history_changes_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="continue")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="pyrungHistoryInfo")
    response = _single_response(messages)
    assert response["success"] is True

    messages = _send_request(
        adapter,
        out_stream,
        seq=4,
        command="pyrungTagChanges",
        arguments={"tags": ["State"], "count": 10},
    )
    response = _single_response(messages)
    assert response["success"] is True

    _send_request(adapter, out_stream, seq=5, command="pause")
    _drain_messages(out_stream)
    assert _wait_for_stop_reason(adapter, out_stream, reason="pause") is True


def test_pyrung_tag_changes_returns_only_matching_scans_and_supports_pagination(
    tmp_path: Path,
):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "history_changes.py", _history_changes_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    for seq in range(2, 7):
        _send_request(
            adapter, out_stream, seq=seq, command="evaluate", arguments={"expression": "step"}
        )
        _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=7,
        command="pyrungTagChanges",
        arguments={"tags": ["State", "Running"], "count": 2},
    )
    response = _single_response(messages)
    assert response["success"] is True
    entries = response["body"]["entries"]
    assert [entry["scanId"] for entry in entries] == [5, 3]
    assert [entry["prevScanId"] for entry in entries] == [4, 2]
    assert entries[0]["changes"] == {"Running": ["True", "False"]}
    assert entries[1]["changes"] == {"State": ["1", "2"]}

    messages = _send_request(
        adapter,
        out_stream,
        seq=8,
        command="pyrungTagChanges",
        arguments={"tags": ["State", "Running"], "count": 2, "beforeScan": 3},
    )
    response = _single_response(messages)
    assert response["success"] is True
    entries = response["body"]["entries"]
    assert [entry["scanId"] for entry in entries] == [1]
    assert [entry["prevScanId"] for entry in entries] == [0]
    assert entries[0]["changes"] == {
        "State": ["0", "1"],
        "Running": ["False", "True"],
    }

    # afterScan: only entries newer than scan 3
    messages = _send_request(
        adapter,
        out_stream,
        seq=9,
        command="pyrungTagChanges",
        arguments={"tags": ["State", "Running"], "count": 50, "afterScan": 3},
    )
    response = _single_response(messages)
    assert response["success"] is True
    entries = response["body"]["entries"]
    assert [entry["scanId"] for entry in entries] == [5]
    assert entries[0]["changes"] == {"Running": ["True", "False"]}

    # afterScan + beforeScan: window between scan 1 and scan 5
    messages = _send_request(
        adapter,
        out_stream,
        seq=10,
        command="pyrungTagChanges",
        arguments={
            "tags": ["State", "Running"],
            "count": 50,
            "afterScan": 1,
            "beforeScan": 5,
        },
    )
    response = _single_response(messages)
    assert response["success"] is True
    entries = response["body"]["entries"]
    assert [entry["scanId"] for entry in entries] == [3]
    assert entries[0]["changes"] == {"State": ["1", "2"]}

    # afterScan at latest: no new entries
    messages = _send_request(
        adapter,
        out_stream,
        seq=11,
        command="pyrungTagChanges",
        arguments={"tags": ["State", "Running"], "count": 50, "afterScan": 5},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["entries"] == []


def test_pyrung_fork_at_replaces_runner_and_can_step_from_branch(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "history_changes.py", _history_changes_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    for seq in range(2, 7):
        _send_request(
            adapter, out_stream, seq=seq, command="evaluate", arguments={"expression": "step"}
        )
        _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=7,
        command="pyrungAddMonitor",
        arguments={"tag": "Running"},
    )
    _drain_messages(out_stream)
    _send_request(
        adapter,
        out_stream,
        seq=8,
        command="setDataBreakpoints",
        arguments={"breakpoints": [{"dataId": "tag:Running"}]},
    )
    _drain_messages(out_stream)
    assert adapter._monitor_handles
    assert adapter._data_bp_handles

    messages = _send_request(
        adapter,
        out_stream,
        seq=9,
        command="pyrungForkAt",
        arguments={"scanId": 3},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["scanId"] == 3
    assert adapter._runner is not None
    assert response["body"]["timestamp"] == adapter._runner.current_state.timestamp
    assert adapter._runner.current_state.scan_id == 3
    assert _stopped_events(messages)[0]["body"]["reason"] == "pause"
    assert adapter._monitor_handles == {}
    assert adapter._monitor_meta == {}
    assert adapter._monitor_values == {}
    assert adapter._data_bp_handles == {}
    assert adapter._data_bp_meta == {}
    assert adapter._scan_gen is None
    assert adapter._current_step is None

    _send_request(adapter, out_stream, seq=10, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)
    assert adapter._runner.current_state.scan_id == 4
    assert adapter._runner.current_state.tags["StepCount"] == 4
    assert adapter._runner.current_state.tags["State"] == 2
    assert adapter._runner.current_state.tags["Running"] is True

    _send_request(adapter, out_stream, seq=11, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)
    assert adapter._runner.current_state.scan_id == 5
    assert adapter._runner.current_state.tags["StepCount"] == 5
    assert adapter._runner.current_state.tags["Running"] is False


# ---------------------------------------------------------------------------
# Live trace emission during continue
# ---------------------------------------------------------------------------


def test_continue_emits_scan_frames(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    flushed = _send_request(adapter, out_stream, seq=3, command="continue")

    # Pause once the worker has committed a scan.  A pause before its first advance would
    # find no scan open.
    runner = adapter._runner
    assert runner is not None
    deadline = time.monotonic() + 5.0
    while runner.current_state.scan_id < 2:
        assert time.monotonic() < deadline, "the worker committed no scan"
        time.sleep(0.001)
    # The worker may stop and send its frames during a request, so those messages count too.
    flushed += _send_request(adapter, out_stream, seq=4, command="pause")

    # Collect all messages until the pause stop.
    frames: list[dict[str, Any]] = _scan_frame_events(flushed)
    stopped = bool(_stopped_events(flushed))
    for _ in range(200):
        if stopped:
            break
        _drain_internal_events_with_wait(adapter)
        flushed = _drain_messages(out_stream)
        frames.extend(_scan_frame_events(flushed))
        stopped = bool(_stopped_events(flushed))

    assert stopped, "Expected pause stop"
    assert len(frames) >= 1, "Expected at least one pyrungScanFrame"
    # The plain pause stops inside a scan, so the last frame shows the paused step.
    assert adapter._current_ctx is not None
    assert frames[-1]["body"]["trace"]["step"] is not None
    for frame in frames:
        body = frame["body"]
        if body["running"] or body["changes"]:
            # A running frame shows a whole scan. When changes are pending at the stop, the
            # worker sends them in a frame of the committed scan before the stop frame.
            assert body["trace"]["step"] is None
        else:
            assert body["trace"]["step"] is not None
        assert "tagValues" in body["trace"]
        assert "changes" in body
        assert "monitors" in body


def test_continue_scan_frame_requires_configuration_done(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    # Deliberately omit configurationDone.

    _send_request(adapter, out_stream, seq=2, command="continue")
    _drain_messages(out_stream)

    # Let the continue thread run — scans complete, but no frames should emit.
    time.sleep(0.05)
    _send_request(adapter, out_stream, seq=3, command="pause")
    _drain_messages(out_stream)

    frames: list[dict[str, Any]] = []
    for _ in range(200):
        _drain_internal_events_with_wait(adapter)
        flushed = _drain_messages(out_stream)
        frames.extend(_scan_frame_events(flushed))
        if _stopped_events(flushed):
            break

    assert frames == [], "No scan frames should emit without configurationDone"


def test_step_frames_carry_the_step_trace(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    # Perform several step-next commands.
    for seq_num in range(3, 8):
        messages = _send_request(adapter, out_stream, seq=seq_num, command="next")
        traces = _trace_events(messages)
        for trace in traces:
            assert trace["body"]["step"] is not None, (
                "Step commands should never emit traces with step=None"
            )
        # The state frame after a step must not replace the step trace (editor
        # decorations follow the latest trace of either event).
        frames = _scan_frame_events(messages)
        assert len(frames) == 1
        assert frames[0]["body"]["trace"] == traces[-1]["body"]
        assert frames[0]["body"]["changes"] == []
        assert frames[0]["body"]["running"] is False


# ---------------------------------------------------------------------------
# force / unforce / clear_forces / patch, and pyrungListForces
# ---------------------------------------------------------------------------


def test_pyrung_force_sets_force_and_appears_in_trace(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    # Step to get first stopped state
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    # Force a tag from the console
    messages = _send_request(
        adapter,
        out_stream,
        seq=4,
        command="evaluate",
        arguments={"expression": "force Button true"},
    )
    response = _single_response(messages)
    assert response["success"] is True

    # Runner should reflect the force
    assert adapter._runner.forces["Button"] is True

    # Step and check trace has forces field
    messages = _send_request(adapter, out_stream, seq=5, command="next")
    traces = _trace_events(messages)
    assert traces
    assert traces[0]["body"]["forces"] == {"Button": True}


def test_pyrung_unforce_removes_force(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    # Force then unforce
    _send_request(
        adapter,
        out_stream,
        seq=4,
        command="evaluate",
        arguments={"expression": "force Button true"},
    )
    messages = _send_request(
        adapter, out_stream, seq=5, command="evaluate", arguments={"expression": "unforce Button"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert "Button" not in adapter._runner.forces


def test_pyrung_clear_forces_removes_all(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    _send_request(
        adapter,
        out_stream,
        seq=4,
        command="evaluate",
        arguments={"expression": "force Button true"},
    )
    _send_request(
        adapter, out_stream, seq=5, command="evaluate", arguments={"expression": "force Light true"}
    )

    messages = _send_request(
        adapter, out_stream, seq=6, command="evaluate", arguments={"expression": "clear_forces"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert dict(adapter._runner.forces) == {}


def test_pyrung_patch_sets_one_shot_value(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=4,
        command="evaluate",
        arguments={"expression": "patch Button true"},
    )
    response = _single_response(messages)
    assert response["success"] is True

    # Patch does NOT appear in forces
    assert "Button" not in adapter._runner.forces


def test_pyrung_list_forces_returns_current_map(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    # Empty before any forces
    messages = _send_request(adapter, out_stream, seq=3, command="pyrungListForces")
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["forces"] == {}

    _send_request(adapter, out_stream, seq=4, command="next")
    _drain_messages(out_stream)

    # Add a force and re-query
    _send_request(
        adapter,
        out_stream,
        seq=5,
        command="evaluate",
        arguments={"expression": "force Button true"},
    )
    messages = _send_request(adapter, out_stream, seq=6, command="pyrungListForces")
    response = _single_response(messages)
    assert response["body"]["forces"] == {"Button": True}


_FORCE_USAGE = "Usage: force <tag> <value>. Put quotes around a #."


@pytest.mark.parametrize(
    ("line", "usage"),
    [
        ("force", _FORCE_USAGE),
        ("force Button", _FORCE_USAGE),
        ("unforce", "Usage: unforce <tag>"),
    ],
)
def test_a_force_without_a_tag_shows_the_usage(tmp_path: Path, line: str, usage: str):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter, out_stream, seq=2, command="evaluate", arguments={"expression": line}
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert response["message"] == usage
    assert dict(adapter._runner.forces) == {}


@pytest.mark.parametrize(
    "command",
    [
        "pyrungForce",
        "pyrungUnforce",
        "pyrungClearForces",
        "pyrungPatch",
        "pyrungSetMode",
        "pyrungSetSpeed",
        "pyrungLink",
        "pyrungUnlink",
        "pyrungRestoreLink",
        "pyrungSetLinks",
        "pyrungReload",
        "pyrungStepScan",
    ],
)
def test_a_request_that_changed_state_is_unsupported(tmp_path: Path, command: str):
    """A client changes state with a console line in an ``evaluate`` request."""
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    runner = adapter._runner
    assert runner is not None
    state = runner.current_state

    messages = _send_request(
        adapter, out_stream, seq=2, command=command, arguments={"tag": "Button", "value": True}
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert response["message"] == f"Unsupported command: {command}"
    assert adapter._runner is runner
    assert runner.current_state is state
    assert dict(runner.forces) == {}
    assert runner.pending_patches == {}


def test_pyrung_force_accepts_string_value(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _char_runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": 'force Mode "Z"'},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert adapter._runner.forces["Mode"] == "Z"


def test_pyrung_unforce_unforced_tag_succeeds_idempotent(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter, out_stream, seq=2, command="evaluate", arguments={"expression": "unforce Button"}
    )
    response = _single_response(messages)
    assert response["success"] is True


def test_pyrung_unforce_unknown_tag_returns_error(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="evaluate",
        arguments={"expression": "unforce Nonexistent"},
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert response["message"] == "Unknown tag 'Nonexistent'."


def test_pyrung_patch_batch_applies_multiple_tags(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=4,
        command="evaluate",
        arguments={"expression": "patch Button true Light true"},
    )
    response = _single_response(messages)
    assert response["success"] is True

    # Patches do NOT appear in forces
    assert "Button" not in adapter._runner.forces
    assert "Light" not in adapter._runner.forces


def test_trace_forces_field_empty_when_no_forces(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="next")
    traces = _trace_events(messages)
    assert traces
    assert traces[0]["body"]["forces"] == {}


def test_trace_forces_field_present_after_force_and_unforce(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    # Force Button
    _send_request(
        adapter,
        out_stream,
        seq=4,
        command="evaluate",
        arguments={"expression": "force Button true"},
    )

    messages = _send_request(adapter, out_stream, seq=5, command="next")
    traces = _trace_events(messages)
    assert traces
    assert traces[0]["body"]["forces"] == {"Button": True}

    # Unforce Button
    _send_request(
        adapter, out_stream, seq=6, command="evaluate", arguments={"expression": "unforce Button"}
    )

    messages = _send_request(adapter, out_stream, seq=7, command="next")
    traces = _trace_events(messages)
    assert traces
    assert traces[0]["body"]["forces"] == {}


def test_trace_tag_values_present_on_step(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="next")
    traces = _trace_events(messages)
    assert traces
    body = traces[0]["body"]
    assert "tagValues" in body
    tag_values = body["tagValues"]
    assert isinstance(tag_values, dict)
    assert "Button" in tag_values
    assert "Light" in tag_values


def test_trace_tag_values_reflect_forced_state(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    # Force Button to True
    _send_request(
        adapter,
        out_stream,
        seq=4,
        command="evaluate",
        arguments={"expression": "force Button true"},
    )

    # The force drops the paused scan.  The next step starts the scan again, and the step
    # after it commits the scan that held the force.
    _send_request(adapter, out_stream, seq=5, command="next")
    messages = _send_request(adapter, out_stream, seq=6, command="next")
    traces = _trace_events(messages)
    assert traces
    tag_values = traces[0]["body"]["tagValues"]
    # tagValues shows the committed scan, which held the force
    assert tag_values["Button"] == "True"


def test_trace_tag_hints_present_for_choice_and_readonly_tags(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _tag_hints_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="next")
    traces = _trace_events(messages)
    assert traces
    body = traces[0]["body"]
    mode_hints = body["tagHints"]["ModeTag"]
    assert mode_hints == {"choices": {"0": "IDLE", "1": "RUN"}, "readonly": True}
    plain_hints = body["tagHints"]["Plain"]
    assert plain_hints == {"min": -32768, "max": 32767, "rangeDefault": True}


def test_live_trace_body_includes_tag_hints(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _tag_hints_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=4, command="next")
    _drain_messages(out_stream)

    with adapter._state_lock:
        body = adapter._live_trace_body_locked()

    assert body is not None
    mode_hints = body["tagHints"]["ModeTag"]
    assert mode_hints == {"choices": {"0": "IDLE", "1": "RUN"}, "readonly": True}
    plain_hints = body["tagHints"]["Plain"]
    assert plain_hints == {"min": -32768, "max": 32767, "rangeDefault": True}


#: Tags that pyrung adds itself (a bracket's rule bit, a harness coupling's timer)
#: and user tags that only look like them.
_INTERNAL_TAGS = ("__on1__N", "__cpl_ond__Fb")
_LOOKALIKE_TAGS = ("N", "__Mine", "__a__b", "__spare__1", "__init__")


def _internal_tags_script() -> str:
    lines = [
        "from pyrung.core import Int, PLC, Program, rung, math",
        "",
        "with Program(strict=False) as prog:",
    ]
    for name in _INTERNAL_TAGS + _LOOKALIKE_TAGS:
        lines += ["    with rung():", f"        math(Int({name!r}) + 1, Int({name!r}))"]
    lines += ["", "runner = PLC(prog)", ""]
    return "\n".join(lines)


def _assert_only_program_tags(names: Any) -> None:
    shown = set(names)
    assert set(_LOOKALIKE_TAGS) <= shown, sorted(shown)
    assert not shown & set(_INTERNAL_TAGS), sorted(shown)


def test_trace_and_seek_tag_values_leave_out_internal_tags(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _internal_tags_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=3, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)

    with adapter._state_lock:
        live = adapter._live_trace_body_locked()
        current = adapter._current_trace_body_locked()
    seek = _single_response(
        _send_request(adapter, out_stream, seq=4, command="pyrungSeek", arguments={"scanId": 1})
    )
    assert live is not None
    assert current is not None
    for values in (live["tagValues"], current["tagValues"], seek["body"]["tags"]):
        _assert_only_program_tags(values)
        assert values["N"] == "1"


def test_variables_and_changes_leave_out_internal_tags(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _internal_tags_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)
    for seq in (3, 4):
        _send_request(
            adapter, out_stream, seq=seq, command="evaluate", arguments={"expression": "step"}
        )
        _drain_messages(out_stream)

    variables = _single_response(
        _send_request(
            adapter,
            out_stream,
            seq=5,
            command="variables",
            arguments={"variablesReference": adapter.TAGS_SCOPE_REF},
        )
    )["body"]["variables"]
    _assert_only_program_tags(item["name"] for item in variables)

    entries = _single_response(
        _send_request(
            adapter,
            out_stream,
            seq=6,
            command="pyrungTagChanges",
            arguments={"tags": [*_INTERNAL_TAGS, *_LOOKALIKE_TAGS], "count": 10},
        )
    )["body"]["entries"]
    assert entries
    for entry in entries:
        _assert_only_program_tags(entry["changes"])

    # Check the changes that a scan frame carries during Continue.
    runner = adapter._runner
    assert runner is not None
    first_scan = runner.current_state.scan_id
    flushed = _send_request(adapter, out_stream, seq=7, command="continue")
    deadline = time.monotonic() + 5.0
    while runner.current_state.scan_id < first_scan + 2:
        assert time.monotonic() < deadline, "the worker committed no scan"
        time.sleep(0.001)
    flushed += _send_request(adapter, out_stream, seq=8, command="pause")
    frames: list[dict[str, Any]] = []
    for _ in range(200):
        frames.extend(_scan_frame_events(flushed))
        if _stopped_events(flushed):
            break
        _drain_internal_events_with_wait(adapter)
        flushed = _drain_messages(out_stream)
    changed = [frame["body"]["changes"] for frame in frames if frame["body"]["changes"]]
    assert changed, "Expected a scan frame with changes"
    for changes in changed:
        _assert_only_program_tags(change["tag"] for change in changes)


def _tag_range_hints_script() -> str:
    return (
        "from pyrung.core import Bool, Char, Dint, Int, Real, Word, PLC, Program, rung, copy\n"
        "\n"
        "flag = Bool('Flag')\n"
        "temp = Int('Temp', min=0, max=100)\n"
        "pressure = Dint('Pressure')\n"
        "setpoint = Real('Setpoint', min=-10.0, max=50.0)\n"
        "raw = Word('Raw')\n"
        "label = Char('Label')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung():\n"
        "        copy(0, temp)\n"
        "        copy(0, pressure)\n"
        "        copy(0.0, setpoint)\n"
        "        copy(0, raw)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def test_tag_hints_min_max_declared_ranges(tmp_path: Path):
    """Tags with explicit min/max emit declared ranges."""
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _tag_range_hints_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="next")
    traces = _trace_events(messages)
    assert traces
    hints = traces[0]["body"]["tagHints"]

    assert hints["Temp"]["min"] == 0
    assert hints["Temp"]["max"] == 100
    assert hints["Temp"]["rangeDefault"] is False

    assert hints["Setpoint"]["min"] == -10.0
    assert hints["Setpoint"]["max"] == 50.0
    assert hints["Setpoint"]["rangeDefault"] is False


def test_tag_hints_min_max_type_defaults(tmp_path: Path):
    """Tags without explicit min/max emit type-default ranges for numeric types."""
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _tag_range_hints_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="next")
    traces = _trace_events(messages)
    assert traces
    hints = traces[0]["body"]["tagHints"]

    assert hints["Pressure"]["min"] == -2147483648
    assert hints["Pressure"]["max"] == 2147483647
    assert hints["Pressure"]["rangeDefault"] is True

    assert hints["Raw"]["min"] == 0
    assert hints["Raw"]["max"] == 65535
    assert hints["Raw"]["rangeDefault"] is True


def test_tag_hints_no_min_max_for_bool_and_char(tmp_path: Path):
    """BOOL and CHAR tags should not have min/max in hints."""
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _tag_range_hints_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="next")
    traces = _trace_events(messages)
    assert traces
    hints = traces[0]["body"]["tagHints"]

    assert "Flag" not in hints
    assert "min" not in hints.get("Label", {})
    assert "max" not in hints.get("Label", {})


def test_trace_tag_groups_for_structured_tags(tmp_path: Path):
    """tagGroups maps structure name to its member tag names."""
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _chained_builder_debug_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="next")
    traces = _trace_events(messages)
    assert traces
    body = traces[0]["body"]
    assert "tagGroups" in body
    tag_groups = body["tagGroups"]
    assert isinstance(tag_groups, dict)

    # Counter and Timer are structured UDTs — they should produce groups
    assert "Counter" in tag_groups
    assert "Timer" in tag_groups
    assert "Counter2" in tag_groups

    # Each group should list its member tag names (Done, Acc, etc.)
    counter_members = tag_groups["Counter"]
    assert isinstance(counter_members, list)
    assert len(counter_members) >= 2  # at least Done + Acc
    assert any("Done" in m for m in counter_members)
    assert any("Acc" in m for m in counter_members)


def test_trace_tag_groups_empty_for_plain_tags(tmp_path: Path):
    """Programs with only plain tags should have an empty tagGroups."""
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=3, command="next")
    traces = _trace_events(messages)
    assert traces
    body = traces[0]["body"]
    assert body["tagGroups"] == {}
    # Only the system tags carry a hint, the one that says a force on them raises.
    assert body["tagHints"] == {name: {"system": True} for name in SYSTEM_TAGS_BY_NAME}


def test_existing_debug_console_force_commands_still_work(tmp_path: Path):
    """Ensure the Debug Console text commands are unaffected."""
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _runner_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    # Debug Console: force
    messages = _send_request(
        adapter,
        out_stream,
        seq=4,
        command="evaluate",
        arguments={"expression": "force Button true", "context": "repl"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert adapter._runner.forces["Button"] is True

    # Debug Console: unforce
    messages = _send_request(
        adapter,
        out_stream,
        seq=5,
        command="evaluate",
        arguments={"expression": "unforce Button", "context": "repl"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert "Button" not in adapter._runner.forces

    # Debug Console: clear_forces
    _send_request(
        adapter,
        out_stream,
        seq=6,
        command="evaluate",
        arguments={"expression": "force Button true", "context": "repl"},
    )
    messages = _send_request(
        adapter,
        out_stream,
        seq=7,
        command="evaluate",
        arguments={"expression": "clear_forces", "context": "repl"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert dict(adapter._runner.forces) == {}


def test_pyrung_force_read_only_tag_returns_error(tmp_path: Path):
    script_content = (
        "from pyrung.core import Bool, Int, PLC, Program, rung, out\n"
        "\n"
        "button = Bool('Button')\n"
        "light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(button):\n"
        "        out(light)\n"
        "\n"
        "runner = PLC(prog)\n"
    )
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", script_content)

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    # Try to force sys.always_on which is a read-only system point
    messages = _send_request(
        adapter,
        out_stream,
        seq=4,
        command="evaluate",
        arguments={"expression": "force sys.always_on false"},
    )
    response = _single_response(messages)
    assert response["success"] is False
    assert "cannot force:" in response["message"]


def test_pyrung_force_numeric_value_types(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _counter_change_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _send_request(adapter, out_stream, seq=2, command="configurationDone")
    _drain_messages(out_stream)

    _send_request(adapter, out_stream, seq=3, command="next")
    _drain_messages(out_stream)

    # Force with int
    messages = _send_request(
        adapter, out_stream, seq=7, command="evaluate", arguments={"expression": "force Counter 99"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert adapter._runner.forces["Counter"] == 99

    # Force with a float. Counter is an Int, so it stores what a copy() of 3.14 would store
    messages = _send_request(
        adapter,
        out_stream,
        seq=5,
        command="evaluate",
        arguments={"expression": "force Counter 3.14"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert adapter._runner.forces["Counter"] == 3
    assert type(adapter._runner.forces["Counter"]) is int

    # An Int cannot hold text, and the session says so
    for seq, verb in ((6, "force"), (7, "patch")):
        messages = _send_request(
            adapter,
            out_stream,
            seq=seq,
            command="evaluate",
            arguments={"expression": f'{verb} Counter "hello"'},
        )
        response = _single_response(messages)
        assert response["success"] is False
        assert "INT holds a number" in response["message"]
    assert adapter._runner.forces["Counter"] == 3

    # A zero of another type stores an Int too
    for seq, line in ((8, "patch Counter 0.0"), (9, "force Counter 0.0")):
        messages = _send_request(
            adapter, out_stream, seq=seq, command="evaluate", arguments={"expression": line}
        )
        assert _single_response(messages)["success"] is True
    assert type(adapter._runner.forces["Counter"]) is int
    assert type(adapter._runner._input_overrides.pending_patches["Counter"]) is int


# ------------------------------------------------------------------
# pyrungGraph / pyrungSlice
# ------------------------------------------------------------------


def _graph_script() -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, out, latch\n"
        "\n"
        "button = Bool('Button')\n"
        "relay = Bool('Relay')\n"
        "light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(button):\n"
        "        latch(relay)\n"
        "    with rung(relay):\n"
        "        out(light)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def test_pyrung_graph_returns_valid_json(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _graph_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(adapter, out_stream, seq=2, command="pyrungGraph")
    response = _single_response(messages)
    assert response["success"] is True

    body = response["body"]
    assert isinstance(body["rungNodes"], list)
    assert isinstance(body["tagRoles"], dict)
    assert isinstance(body["graphEdges"], list)
    assert "Button" in body["tagRoles"]
    assert "Relay" in body["tagRoles"]
    assert "Light" in body["tagRoles"]

    # Check that graph edges are bipartite
    for edge in body["graphEdges"]:
        assert edge["type"] in ("condition", "data", "write")
        if edge["type"] in ("condition", "data"):
            assert not edge["source"].startswith("rung:")
            assert edge["target"].startswith("rung:")
        else:
            assert edge["source"].startswith("rung:")
            assert not edge["target"].startswith("rung:")


def test_pyrung_slice_upstream(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _graph_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungSlice",
        arguments={"tag": "Light", "direction": "upstream"},
    )
    response = _single_response(messages)
    assert response["success"] is True

    body = response["body"]
    assert "Light" in body["tags"]
    assert "Relay" in body["tags"]
    assert "Button" in body["tags"]


def test_pyrung_slice_downstream(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _graph_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungSlice",
        arguments={"tag": "Button", "direction": "downstream"},
    )
    response = _single_response(messages)
    assert response["success"] is True

    body = response["body"]
    assert "Button" in body["tags"]
    assert "Relay" in body["tags"]
    assert "Light" in body["tags"]


def test_pyrung_slice_of_a_subroutine_coil_shows_the_call_condition(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path,
        "logic.py",
        "from pyrung import Bool, PLC, Program, rung, call, out, subroutine\n"
        "\n"
        "permit = Bool('Permit')\n"
        "enable = Bool('Enable')\n"
        "start = Bool('Start')\n"
        "motor = Bool('Motor')\n"
        "\n"
        "@subroutine('Drive')\n"
        "def drive():\n"
        "    with rung(start):\n"
        "        out(motor)\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(permit):\n"
        "        out(enable)\n"
        "    with rung(enable):\n"
        "        call(drive)\n"
        "\n"
        "runner = PLC(prog)\n",
    )

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungSlice",
        arguments={"tag": "Motor", "direction": "both"},
    )
    upstream = _single_response(messages)["body"]["upstream"]
    messages = _send_request(
        adapter,
        out_stream,
        seq=3,
        command="pyrungSlice",
        arguments={"tag": "Enable", "direction": "downstream"},
    )
    downstream = _single_response(messages)["body"]["tags"]

    assert upstream == ["Enable", "Start"]
    assert "Motor" in downstream


def test_pyrung_slice_requires_tag(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _graph_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungSlice",
        arguments={"direction": "upstream"},
    )
    response = _single_response(messages)
    assert response["success"] is False


def test_pyrung_slice_requires_valid_direction(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _graph_script())

    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungSlice",
        arguments={"tag": "Light", "direction": "sideways"},
    )
    response = _single_response(messages)
    assert response["success"] is False


# ------------------------------------------------------------------
# pyrungQuery
# ------------------------------------------------------------------


def _query_adapter(tmp_path: Path):
    """Set up an adapter with the graph script launched, return (adapter, out_stream)."""
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _graph_script())
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    return adapter, out_stream


def test_pyrung_query_bare_contains(tmp_path: Path):
    adapter, out_stream = _query_adapter(tmp_path)

    messages = _send_request(
        adapter, out_stream, seq=2, command="pyrungQuery", arguments={"query": "Relay"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert "Relay" in response["body"]["tags"]
    assert "Button" not in response["body"]["tags"]


def test_pyrung_query_role_filter(tmp_path: Path):
    adapter, out_stream = _query_adapter(tmp_path)

    # i: should return only inputs (Button)
    messages = _send_request(
        adapter, out_stream, seq=2, command="pyrungQuery", arguments={"query": "i:"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert "Button" in response["body"]["tags"]
    assert "Relay" not in response["body"]["tags"]
    assert "Light" not in response["body"]["tags"]


def test_pyrung_query_role_with_contains(tmp_path: Path):
    adapter, out_stream = _query_adapter(tmp_path)

    # t:Light — terminals matching "Light"
    messages = _send_request(
        adapter, out_stream, seq=2, command="pyrungQuery", arguments={"query": "t:Light"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["tags"] == ["Light"]


def test_pyrung_query_upstream_slice(tmp_path: Path):
    adapter, out_stream = _query_adapter(tmp_path)

    messages = _send_request(
        adapter, out_stream, seq=2, command="pyrungQuery", arguments={"query": "upstream:Light"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert "Button" in response["body"]["tags"]
    assert "Relay" in response["body"]["tags"]
    # upstream excludes the tag itself
    assert "Light" not in response["body"]["tags"]


def test_pyrung_query_downstream_slice(tmp_path: Path):
    adapter, out_stream = _query_adapter(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungQuery",
        arguments={"query": "downstream:Button"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert "Relay" in response["body"]["tags"]
    assert "Light" in response["body"]["tags"]


def test_pyrung_query_chained(tmp_path: Path):
    adapter, out_stream = _query_adapter(tmp_path)

    # upstream:Light + p: — upstream of Light, filtered to pivots only
    messages = _send_request(
        adapter,
        out_stream,
        seq=2,
        command="pyrungQuery",
        arguments={"query": "upstream:Light p:"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["tags"] == ["Relay"]


def test_pyrung_query_returns_roles(tmp_path: Path):
    adapter, out_stream = _query_adapter(tmp_path)

    messages = _send_request(
        adapter, out_stream, seq=2, command="pyrungQuery", arguments={"query": "i:"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["roles"]["Button"] == "input"


def test_pyrung_query_empty_string_fails(tmp_path: Path):
    adapter, out_stream = _query_adapter(tmp_path)

    messages = _send_request(
        adapter, out_stream, seq=2, command="pyrungQuery", arguments={"query": ""}
    )
    response = _single_response(messages)
    assert response["success"] is False


def test_pyrung_query_missing_query_fails(tmp_path: Path):
    adapter, out_stream = _query_adapter(tmp_path)

    messages = _send_request(adapter, out_stream, seq=2, command="pyrungQuery", arguments={})
    response = _single_response(messages)
    assert response["success"] is False


# ------------------------------------------------------------------
# pyrungCausal
# ------------------------------------------------------------------


def _causal_script() -> str:
    return (
        "from pyrung.core import Bool, PLC, Program, rung, out, latch\n"
        "\n"
        "button = Bool('Button')\n"
        "relay = Bool('Relay')\n"
        "light = Bool('Light')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(button):\n"
        "        latch(relay)\n"
        "    with rung(relay):\n"
        "        out(light)\n"
        "\n"
        "runner = PLC(prog)\n"
    )


def _causal_adapter(tmp_path: Path):
    """Launch the causal script, step a few scans so history accumulates.

    Uses the DAP-native step/patch path end-to-end so the test covers the
    full stack — including that the console's ``step`` populates ``rung_firings``.
    """
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic.py", _causal_script())
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)
    _send_request(
        adapter,
        out_stream,
        seq=3,
        command="evaluate",
        arguments={"expression": "patch Button true"},
    )
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=4, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=5, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)
    return adapter, out_stream


def test_pyrung_causal_recorded_cause(tmp_path: Path):
    adapter, out_stream = _causal_adapter(tmp_path)

    messages = _send_request(
        adapter, out_stream, seq=10, command="pyrungCausal", arguments={"query": "cause:Relay"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    body = response["body"]
    assert body["command"] == "cause"
    assert body["ok"] is True
    chain = body["chain"]
    assert chain["mode"] == "cause"
    crumb = {"scan": 2, "kind": "changed"}
    expected = {"tag": "Relay", "scan": 2, "from": False, "to": True, "crumb": crumb}
    assert chain["effect"] == expected
    assert chain["outside"] == {"Button": [False, True]}
    (rung,) = chain["rungs"]
    assert (rung["label"], rung["powered"], rung["ran"]) == ("r1", True, True)
    assert rung["lines"] == ["latch(Relay)", "Button(False->True)", "was off"]
    assert rung["crumbs"] == {"Button": {"scan": 2, "kind": "changed"}}


def test_pyrung_causal_recorded_effect(tmp_path: Path):
    adapter, out_stream = _causal_adapter(tmp_path)

    messages = _send_request(
        adapter, out_stream, seq=10, command="pyrungCausal", arguments={"query": "effect:Button"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    body = response["body"]
    assert body["command"] == "effect"
    assert body["ok"] is True
    chain = body["chain"]
    assert chain["mode"] == "recorded"
    chain_tags = {chain["effect"]["tag"]} | {s["transition"]["tag"] for s in chain["steps"]}
    assert {"Relay", "Light"} <= chain_tags


def test_pyrung_causal_branch_reads_trunk_contact_on_trunk_row(tmp_path: Path):
    """cause() shows the contact A as the branch read it, before the reset of A.

    The rung resets A above its branch.  The branch still has the power that A gave the trunk.
    """
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path,
        "logic.py",
        "from pyrung.core import Bool, PLC, Program, rung, branch, out, reset\n"
        "\n"
        "a = Bool('A')\n"
        "b = Bool('B')\n"
        "y = Bool('Y')\n"
        "\n"
        "with Program(strict=False) as prog:\n"
        "    with rung(a):\n"
        "        reset(a)\n"
        "        with branch(b):\n"
        "            out(y)\n"
        "\n"
        "runner = PLC(prog)\n",
    )
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)
    for seq, tag in ((3, "A"), (4, "B")):
        _send_request(
            adapter,
            out_stream,
            seq=seq,
            command="evaluate",
            arguments={"expression": f"patch {tag} true"},
        )
        _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=5, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)

    messages = _send_request(
        adapter, out_stream, seq=10, command="pyrungCausal", arguments={"query": "cause:Y"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    chain = response["body"]["chain"]
    branch, *_rest = chain["rungs"]
    assert branch["label"] == "r1 branch 1"
    assert branch["lines"] == ["out(Y)", "A(False->True), B(False->True)", "was off"]


def test_pyrung_causal_cause_at_scan(tmp_path: Path):
    adapter, out_stream = _causal_adapter(tmp_path)

    # First resolve which scan Relay transitioned on via cause:Relay, then
    # look it up by explicit scan.
    bootstrap = _send_request(
        adapter, out_stream, seq=10, command="pyrungCausal", arguments={"query": "cause:Relay"}
    )
    scan = _single_response(bootstrap)["body"]["chain"]["effect"]["scan"]

    messages = _send_request(
        adapter,
        out_stream,
        seq=11,
        command="pyrungCausal",
        arguments={"query": f"cause:Relay@{scan}"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    assert response["body"]["chain"]["effect"]["scan"] == scan


def test_pyrung_causal_projected_cause_unreachable(tmp_path: Path):
    """Relay has no unlatch rung, so clearing it is unreachable."""
    adapter, out_stream = _causal_adapter(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=10,
        command="pyrungCausal",
        arguments={"query": "cause:Relay:false"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    body = response["body"]
    assert body["ok"] is False
    chain = body["chain"]
    assert chain["mode"] == "unreachable"


def test_pyrung_causal_recovers_false(tmp_path: Path):
    adapter, out_stream = _causal_adapter(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=10,
        command="pyrungCausal",
        arguments={"query": "recovers:Relay"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    body = response["body"]
    assert body["command"] == "recovers"
    assert body["ok"] is False
    # Witness chain is attached so the UI can explain why.
    assert body["chain"] is not None
    assert body["chain"]["mode"] == "unreachable"


def test_pyrung_causal_recorded_cause_miss_returns_null_chain(tmp_path: Path):
    """The answer says why there is no chain, and the Chain tab shows that text."""
    adapter, out_stream = _causal_adapter(tmp_path)
    reasons = {
        "Nonexistent": "The program has no tag named Nonexistent.",
        "Relay@3": "Relay did not change in scan 3.",
        "Relay@9": "cause can answer for the scans 1 to 3, not for scan 9.",
        "rtc.second": "rtc.second is set by the PLC, not by a rung.",
    }
    for seq, (asked, reason) in enumerate(reasons.items(), 10):
        messages = _send_request(
            adapter,
            out_stream,
            seq=seq,
            command="pyrungCausal",
            arguments={"query": f"cause:{asked}"},
        )
        response = _single_response(messages)
        assert response["success"] is True
        body = response["body"]
        assert (body["ok"], body["chain"], body["reason"]) == (False, None, reason)


def test_pyrung_causal_empty_query_fails(tmp_path: Path):
    adapter, out_stream = _causal_adapter(tmp_path)

    messages = _send_request(
        adapter, out_stream, seq=10, command="pyrungCausal", arguments={"query": ""}
    )
    response = _single_response(messages)
    assert response["success"] is False


def test_pyrung_causal_unknown_command_fails(tmp_path: Path):
    adapter, out_stream = _causal_adapter(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=10,
        command="pyrungCausal",
        arguments={"query": "bogus:Relay"},
    )
    response = _single_response(messages)
    assert response["success"] is False


def test_pyrung_causal_missing_colon_fails(tmp_path: Path):
    adapter, out_stream = _causal_adapter(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=10,
        command="pyrungCausal",
        arguments={"query": "cause Relay"},
    )
    response = _single_response(messages)
    assert response["success"] is False


def test_pyrung_causal_bad_scan_fails(tmp_path: Path):
    adapter, out_stream = _causal_adapter(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=10,
        command="pyrungCausal",
        arguments={"query": "cause:Relay@notanumber"},
    )
    response = _single_response(messages)
    assert response["success"] is False


def test_pyrung_causal_why_single(tmp_path: Path):
    adapter, out_stream = _causal_adapter(tmp_path)

    messages = _send_request(
        adapter, out_stream, seq=10, command="pyrungCausal", arguments={"query": "why:Light"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    body = response["body"]
    assert body["command"] == "why"
    assert body["ok"] is True
    chain = body["chain"]
    assert chain["mode"] == "why"
    assert chain["effect"]["tag"] == "Light"


def test_pyrung_causal_why_multi_tag(tmp_path: Path):
    adapter, out_stream = _causal_adapter(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=10,
        command="pyrungCausal",
        arguments={"query": "why:Light,Relay"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    body = response["body"]
    assert body["command"] == "why"
    chain = body["chain"]
    assert chain["mode"] == "why"
    effect_tags = {e["tag"] for e in chain.get("effects", [])}
    assert {"Light", "Relay"} <= effect_tags


def _ask_causal(tmp_path: Path, query: str) -> dict[str, Any]:
    adapter, out_stream = _causal_adapter(tmp_path)
    return _single_response(
        _send_request(
            adapter, out_stream, seq=10, command="pyrungCausal", arguments={"query": query}
        )
    )


@pytest.mark.parametrize("query", ["why:Light@1", "why:Light@1, Relay@1", "why:Light,Relay@1"])
def test_pyrung_causal_why_of_an_earlier_scan(tmp_path: Path, query: str):
    chain = _ask_causal(tmp_path, query)["body"]["chain"]
    assert {each["scan"] for each in chain["effects"]} == {1}
    assert " at scan 1  [why]" in chain["heading"][0]


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("why:Light@1,Relay@2", "why shows one scan at a time"),
        ("why:Light@99", "why() can show scans 1 to "),
        ("why:Light@x", "scan after '@' must be an integer"),
        ("why:@1", "Write the tag right before the '@'"),
        ("why:Light:true@1", "why takes no value"),
    ],
)
def test_pyrung_causal_why_refuses_a_scan_it_cannot_show(tmp_path: Path, query: str, message: str):
    response = _ask_causal(tmp_path, query)
    assert response["success"] is False
    assert message in response["message"]


@pytest.mark.parametrize("query", ['why:"Mot@or"', 'why:"Mot@or"@1', 'why:Light@1,"Mot@or"'])
def test_pyrung_causal_why_reads_a_quoted_name(tmp_path: Path, query: str):
    effects = _ask_causal(tmp_path, query)["body"]["chain"]["effects"]
    assert effects[-1]["tag"] == "Mot@or"


def test_console_why_carries_the_answer_as_data(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(
        tmp_path,
        "logic.py",
        """\
from pyrung import Bool, Char, Int, PLC, Program, Real, SystemState, branch, latch, out, rung

Go = Bool("Go", external=True)
Level = Real("Level", external=True)
Grade = Char("Grade", external=True, default="x")
Step = Int("Step", external=True, default=1, choices={1: "FILL"})
Motor = Bool("Motor")

with Program(strict=False) as logic:
    with rung(Level > 1.5, Grade == "x", Step == 1):
        out(Motor)
        with branch(Go):
            latch(Motor)
        with branch(~Go):
            latch(Motor)

# A calculation that overflows stores an infinite value.
runner = PLC(logic, initial_state=SystemState().with_tags({"Level": float("inf")}))
""",
    )
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    for seq, line in ((2, "step"), (3, "why Motor")):
        messages = _send_request(
            adapter, out_stream, seq=seq, command="evaluate", arguments={"expression": line}
        )
    body = _single_response(messages)["body"]
    assert body["result"].startswith("Motor = True  [why]")
    answer = body["why"]
    # A DAP client refuses the Infinity that json.dumps() writes for a float.
    json.dumps(answer, allow_nan=False)

    rungs = {tuple(each["branch"]): each for each in answer["rungs"]}
    assert len(rungs) == len(answer["rungs"]) == 3
    assert [rungs[place]["powered"] for place in ((), (0,), (1,))] == [True, False, True]
    assert [rungs[place]["source_line"] for place in ((), (0,), (1,))] == [10, 12, 14]
    for each in answer["rungs"]:
        assert Path(each["source_file"]).name == "logic.py"
        assert each["writes"] == ["Motor"]

    fields = ("kind", "operands", "tags", "values", "on")
    assert [tuple(each[name] for name in fields) for each in rungs[(0,)]["contacts"]] == [
        ("compare", ["Level", "1.5"], ["Level"], ["inf"], True),
        ("compare", ["Grade", "'x'"], ["Grade"], ["x"], True),
        ("compare", ["Step", "1"], ["Step"], [1], True),
        ("no", ["Go"], ["Go"], [False], False),
    ]


def test_pyrung_causal_why_empty_tag_fails(tmp_path: Path):
    adapter, out_stream = _causal_adapter(tmp_path)

    messages = _send_request(
        adapter, out_stream, seq=10, command="pyrungCausal", arguments={"query": "why:"}
    )
    response = _single_response(messages)
    assert response["success"] is False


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


def _how_adapter(tmp_path: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = _write_script(tmp_path, "logic_how.py", _how_script())
    _send_request(adapter, out_stream, seq=1, command="launch", arguments={"program": str(script)})
    _drain_messages(out_stream)
    _send_request(adapter, out_stream, seq=2, command="evaluate", arguments={"expression": "step"})
    _drain_messages(out_stream)
    return adapter, out_stream


def test_pyrung_causal_how_single(tmp_path: Path):
    adapter, out_stream = _how_adapter(tmp_path)

    messages = _send_request(
        adapter, out_stream, seq=10, command="pyrungCausal", arguments={"query": "how:Running"}
    )
    response = _single_response(messages)
    assert response["success"] is True
    body = response["body"]
    assert body["command"] == "how"
    assert body["ok"] is True
    assert "path" in body


def test_pyrung_causal_how_multi_tag(tmp_path: Path):
    adapter, out_stream = _how_adapter(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=10,
        command="pyrungCausal",
        arguments={"query": "how:Running,Done"},
    )
    response = _single_response(messages)
    assert response["success"] is True, response
    body = response["body"]
    assert body["ok"] is True, body
    assert "Running" in body["path"] and "Done" in body["path"], body


def test_pyrung_causal_how_empty_tag_fails(tmp_path: Path):
    adapter, out_stream = _how_adapter(tmp_path)

    messages = _send_request(
        adapter, out_stream, seq=10, command="pyrungCausal", arguments={"query": "how:"}
    )
    response = _single_response(messages)
    assert response["success"] is False


def test_pyrung_causal_how_expression(tmp_path: Path):
    adapter, out_stream = _how_adapter(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=10,
        command="pyrungCausal",
        arguments={"query": "how:Running == true"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    body = response["body"]
    assert body["command"] == "how"
    assert body["ok"] is True


def test_pyrung_causal_how_expression_comparison(tmp_path: Path):
    adapter, out_stream = _how_adapter(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=10,
        command="pyrungCausal",
        arguments={"query": "how:Running == false"},
    )
    response = _single_response(messages)
    assert response["success"] is True
    body = response["body"]
    assert body["command"] == "how"


def test_pyrung_causal_how_compound_comparisons(tmp_path: Path):
    """Comma-separated comparison conjuncts are a multi-target conjunction."""
    adapter, out_stream = _how_adapter(tmp_path)

    messages = _send_request(
        adapter,
        out_stream,
        seq=10,
        command="pyrungCausal",
        arguments={"query": "how:Running == true, Done == true"},
    )
    response = _single_response(messages)
    assert response["success"] is True, response
    body = response["body"]
    assert body["ok"] is True, body
    assert "Running" in body["path"] and "Done" in body["path"], body
