"""Tests for DAP simulator controls: mode, speed, frames, address targets, Modbus."""

from __future__ import annotations

import asyncio
import io
import math
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.adapter import DAPAdapter
from pyrung.dap.execution_flow import (
    PACE_MAX_LAG_SECONDS,
    WORKER_SOURCE,
    ScanPacer,
    SpeedMeter,
    request_pause,
)
from pyrung.dap.handlers.simulation import frame_body_locked
from pyrung.dap.live import send_command
from pyrung.dap.modbus import SessionDataProvider
from pyrung.dap.protocol import read_message, write_message
from tests.patching import patch_names

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _drain_messages(stream: io.BytesIO) -> list[dict[str, Any]]:
    reader = io.BytesIO(stream.getvalue())
    messages: list[dict[str, Any]] = []
    while (message := read_message(reader)) is not None:
        messages.append(message)
    stream.seek(0)
    stream.truncate(0)
    return messages


def _request(
    adapter: DAPAdapter,
    out_stream: io.BytesIO,
    command: str,
    arguments: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    adapter.handle_request(
        {"seq": 1, "type": "request", "command": command, "arguments": arguments or {}}
    )
    return _drain_messages(out_stream)


def _response(messages: list[dict[str, Any]]) -> dict[str, Any]:
    responses = [m for m in messages if m.get("type") == "response"]
    assert len(responses) == 1
    return responses[0]


def _events(messages: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [m["body"] for m in messages if m.get("type") == "event" and m.get("event") == name]


def _flush(adapter: DAPAdapter, out_stream: io.BytesIO) -> list[dict[str, Any]]:
    adapter._drain_internal_events()
    return _drain_messages(out_stream)


def _wait_for(
    adapter: DAPAdapter,
    out_stream: io.BytesIO,
    name: str,
    predicate: Any = None,
    timeout: float = 5.0,
    *,
    already: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Wait for event *name*, looking first in *already*.

    Pass the messages of the request that started the worker as *already*.  A worker that
    stops at once can send its events with that request's response.
    """
    seen: list[dict[str, Any]] = []
    pending = list(already or [])
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        messages = pending + _flush(adapter, out_stream)
        pending = []
        seen.extend(messages)
        for body in _events(messages, name):
            if predicate is None or predicate(body):
                return body, seen
        time.sleep(0.01)
    raise AssertionError(f"no {name} event matched; saw {[m.get('event') for m in seen]}")


_PROGRAM = """\
from pyrung.core import Bool, Int, PLC, Program, rung, out, copy

button = Bool("Button")
light = Bool("Light")
level = Int("Level")
latched = Int("Latched")

with Program(strict=False) as prog:
    with rung(button):
        out(light)
    with rung():
        copy(level, latched)

runner = PLC(prog, dt=0.010)
"""

_CLICK_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Int, PLC, Program, rung, out, copy

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

start = Bool("Start_PB")
motor = Bool("Motor")
speed = Int("Speed")
stop_pb = x.slot(2, name="Stop_PB")

with Program(strict=False) as prog:
    with rung(start, ~x[2]):
        out(motor)
    with rung():
        copy(speed, ds[10])

mapping = TagMap({start: x[1], motor: y[1], speed: ds[1]})
runner = PLC(prog, dt=0.010)
"""


def _launch(
    tmp_path: Path,
    source: str = _PROGRAM,
    *,
    configure: bool = True,
    **launch_args: Any,
) -> tuple[DAPAdapter, io.BytesIO]:
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = tmp_path / "logic.py"
    script.write_text(source, encoding="utf-8")
    messages = _request(
        adapter, out_stream, "launch", {"program": str(script), "session": None, **launch_args}
    )
    assert _response(messages)["success"], messages
    if configure:
        _request(adapter, out_stream, "configurationDone")
        _flush(adapter, out_stream)
    return adapter, out_stream


def _shutdown(adapter: DAPAdapter, out_stream: io.BytesIO) -> None:
    _request(adapter, out_stream, "disconnect")
    _flush(adapter, out_stream)


# ---------------------------------------------------------------------------
# Pacing
# ---------------------------------------------------------------------------


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_pacer_unpaced_never_waits():
    clock = _FakeClock()
    pacer = ScanPacer(clock)
    assert [pacer.delay(0.0, t * 0.01) for t in range(5)] == [0.0] * 5


def test_pacer_keeps_sim_time_at_wall_time_times_speed():
    clock = _FakeClock()
    pacer = ScanPacer(clock)
    assert pacer.delay(2.0, 0.0) == 0.0  # baseline
    assert pacer.delay(2.0, 0.010) == pytest.approx(0.005)
    clock.now += 0.005
    assert pacer.delay(2.0, 0.020) == pytest.approx(0.005)
    # The scan runs late but within the lag bound. The pacer returns no wait and keeps its
    # baseline.
    clock.now += 0.020
    assert pacer.delay(2.0, 0.030) == 0.0
    assert pacer.delay(2.0, 0.040) == pytest.approx(0.0)


def test_pacer_does_not_burst_after_falling_far_behind():
    clock = _FakeClock()
    pacer = ScanPacer(clock)
    pacer.delay(1.0, 0.0)
    clock.now += 5.0  # a long stall
    assert pacer.delay(1.0, 0.010) == 0.0
    # The baseline was reset, so the next scan waits a full period again
    # instead of running 5 seconds of scans flat out.
    assert pacer.delay(1.0, 0.020) == pytest.approx(0.010)
    assert PACE_MAX_LAG_SECONDS < 5.0


def test_pacer_resets_on_speed_change_and_time_reset():
    clock = _FakeClock()
    pacer = ScanPacer(clock)
    pacer.delay(1.0, 0.0)
    assert pacer.delay(1.0, 0.010) == pytest.approx(0.010)
    assert pacer.delay(4.0, 0.020) == 0.0  # new baseline
    assert pacer.delay(4.0, 0.030) == pytest.approx(0.0025)
    assert pacer.delay(4.0, 0.0) == 0.0  # STOP -> RUN restarted the clock


def test_speed_meter_reports_sim_over_wall_ratio():
    clock = _FakeClock()
    meter = SpeedMeter(clock)
    assert meter.sample(0.0) is None
    clock.now += 0.25
    assert meter.sample(1.0) is None  # window not complete yet
    clock.now += 0.25
    assert meter.sample(3.15) == pytest.approx(6.3)


def test_continue_worker_paces_with_injected_clock(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path, speed=2.0)
    clock = _FakeClock()
    waits: list[float] = []

    def fake_wait(seconds: float) -> bool:
        waits.append(seconds)
        clock.now += seconds
        if len(waits) >= 20:
            request_pause(adapter, finish_scan=False)
        return adapter._pause_event.is_set()

    adapter._clock = clock
    adapter._pace_wait = fake_wait
    started = _request(adapter, out_stream, "continue")
    _wait_for(adapter, out_stream, "stopped", lambda b: b["reason"] == "pause", already=started)

    assert len(waits) >= 19
    # With dt = 10 ms at 2x real time, every scan after the baseline waits 5 ms.
    assert waits[1:] == pytest.approx([0.005] * (len(waits) - 1))
    _shutdown(adapter, out_stream)


def test_continue_sends_frames_for_a_program_with_no_rungs(tmp_path: Path):
    source = """\
from pyrung.core import PLC, Program

with Program(strict=False) as prog:
    pass

runner = PLC(prog, dt=0.010)
"""
    adapter, out_stream = _launch(tmp_path, source, speed=0)
    _request(adapter, out_stream, "continue")
    body, _seen = _wait_for(
        adapter, out_stream, "pyrungScanFrame", lambda b: b["running"] and b["scanId"] >= 5
    )
    assert body["scanId"] >= 5
    _request(adapter, out_stream, "pause")
    _wait_for(adapter, out_stream, "stopped")
    _shutdown(adapter, out_stream)


def test_frames_show_no_change_when_an_equal_value_is_written(tmp_path: Path):
    """Writing ``False`` over ``0``, or ``-0.0`` over ``0.0``, replaces the stored value.

    The frame shows no change.
    """
    source = """from pyrung.core import Bool, Int, PLC, Program, Real, rung, math, out

Coiled = Int("Coiled")
Gained = Real("Gained")
Never = Bool("Never")
Ticks = Int("Ticks")

with Program(strict=False) as prog:
    with rung(Never):
        out(Coiled)
    with rung():
        math(0.0 * -1.0, Gained)
    with rung():
        math(Ticks + 1, Ticks)

runner = PLC(prog, dt=0.010)
"""
    adapter, out_stream = _launch(tmp_path, source, speed=0)
    runner = adapter._runner
    assert runner is not None
    assert type(runner.current_state.tags["Coiled"]) is int
    assert type(runner.current_state.tags["Gained"]) is float
    assert math.copysign(1.0, runner.current_state.tags["Gained"]) == 1.0

    _request(adapter, out_stream, "continue")
    _body, seen = _wait_for(
        adapter, out_stream, "pyrungScanFrame", lambda b: b["running"] and b["scanId"] >= 5
    )
    _request(adapter, out_stream, "pause")
    _body, tail = _wait_for(adapter, out_stream, "stopped")

    assert runner.current_state.tags["Coiled"] is False
    assert math.copysign(1.0, runner.current_state.tags["Gained"]) == -1.0
    frames = _events(seen + tail, "pyrungScanFrame")
    changed = {change["tag"] for frame in frames for change in frame["changes"]}
    assert "Ticks" in changed
    assert changed.isdisjoint({"Coiled", "Gained"})
    _shutdown(adapter, out_stream)


def test_speed_console_verb(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    assert adapter._speed == 0.0

    messages = _request(adapter, out_stream, "evaluate", {"expression": "speed 1.5"})
    assert _response(messages)["body"] == {
        "result": "Speed: 1.5x real time",
        "variablesReference": 0,
        "speed": 1.5,
    }
    frames = _events(messages, "pyrungScanFrame")
    assert frames[-1]["speed"] == 1.5

    bad = _request(adapter, out_stream, "evaluate", {"expression": "speed -1"})
    assert _response(bad)["success"] is False

    messages = _request(adapter, out_stream, "evaluate", {"expression": "speed max"})
    assert _response(messages)["body"]["result"] == "Speed: unpaced"
    assert adapter._speed == 0.0
    messages = _request(adapter, out_stream, "evaluate", {"expression": "speed 3"})
    assert _response(messages)["body"]["result"] == "Speed: 3x real time"
    _shutdown(adapter, out_stream)


# ---------------------------------------------------------------------------
# Mode
# ---------------------------------------------------------------------------


def test_start_mode_stop_and_default(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path, startMode="stop")
    assert adapter._runner is not None and adapter._runner.mode == "stop"
    _shutdown(adapter, out_stream)

    adapter, out_stream = _launch(tmp_path)
    assert adapter._runner is not None and adapter._runner.mode == "run"
    _shutdown(adapter, out_stream)

    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = tmp_path / "logic.py"
    messages = _request(
        adapter, out_stream, "launch", {"program": str(script), "startMode": "pause"}
    )
    assert _response(messages)["success"] is False


def test_mode_run_applies_forces_and_patches_before_first_scan(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    runner = adapter._runner
    assert runner is not None
    _request(adapter, out_stream, "evaluate", {"expression": "force Latched 9"})

    messages = _request(adapter, out_stream, "evaluate", {"expression": "mode stop"})
    assert _response(messages)["body"]["mode"] == "stop"
    assert _events(messages, "pyrungScanFrame")[-1]["mode"] == "stop"
    assert runner.mode == "stop"

    messages = _request(
        adapter,
        out_stream,
        "evaluate",
        {"expression": 'mode run {"forces": {"Button": true}, "patches": {"Level": 42}}'},
    )
    body = _response(messages)["body"]
    # STOP -> RUN cleared the old force before it applied the new ones.
    assert body == {
        "result": "Mode: RUN",
        "variablesReference": 0,
        "mode": "run",
        "forces": {"Button": True},
        "waitingForces": [],
        "pendingPatches": {"Level": 42},
        "unreached": [],
        "unknown": [],
    }
    frame = _events(messages, "pyrungScanFrame")[-1]
    assert frame["mode"] == "run"
    assert frame["running"] is False
    assert frame["trace"]["forces"] == {"Button": True}
    assert frame["pendingPatches"] == {"Level": 42}
    # No scan ran. The transition reset scan_id without executing logic.
    assert runner.current_state.scan_id == 0
    assert runner.current_state.tags.get("Light", False) is False

    _request(adapter, out_stream, "evaluate", {"expression": "step"})
    tags = runner.current_state.tags
    assert runner.current_state.scan_id == 1
    assert tags["Light"] is True
    assert tags["Latched"] == 42
    _shutdown(adapter, out_stream)


def test_keep_forces_on_run_launch_argument(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path, keepForcesOnRun=True)
    runner = adapter._runner
    assert runner is not None and runner.keep_forces_on_run is True
    _request(adapter, out_stream, "evaluate", {"expression": "force Button true"})
    _request(adapter, out_stream, "evaluate", {"expression": "mode stop"})
    messages = _request(
        adapter, out_stream, "evaluate", {"expression": 'mode run {"forces": {"Level": 2}}'}
    )
    assert _response(messages)["body"]["forces"] == {"Button": True, "Level": 2}

    # Reload keeps the launch setting.
    _request(adapter, out_stream, "evaluate", {"expression": "reload"})
    assert adapter._runner is not None and adapter._runner.keep_forces_on_run is True
    _shutdown(adapter, out_stream)

    adapter, out_stream = _launch(tmp_path)
    assert adapter._runner is not None and adapter._runner.keep_forces_on_run is False
    _shutdown(adapter, out_stream)


def test_mode_pauses_running_executor(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    _request(adapter, out_stream, "continue")
    _wait_for(adapter, out_stream, "pyrungScanFrame", lambda b: b["running"] is True)

    messages = _request(adapter, out_stream, "evaluate", {"expression": "mode stop"})
    assert _response(messages)["success"] is True
    assert adapter._continue_thread is None
    assert adapter._runner is not None and adapter._runner.mode == "stop"
    _shutdown(adapter, out_stream)


def _state_frames(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _events(messages, "pyrungScanFrame")


def test_stop_from_free_running_run_ends_on_a_stop_frame(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    _request(adapter, out_stream, "continue")
    _wait_for(adapter, out_stream, "pyrungScanFrame", lambda b: b["running"] is True)

    # handle_request returns after the worker has paused and queued its last frame,
    # so this order is the same on every run.
    seen = _request(adapter, out_stream, "evaluate", {"expression": "mode stop"})
    seen += _flush(adapter, out_stream)

    frames = _state_frames(seen)
    assert frames, seen
    assert frames[-1]["mode"] == "stop"
    assert frames[-1]["running"] is False
    assert frames[-1]["source"] == {"origin": "dap", "command": "mode stop"}
    _shutdown(adapter, out_stream)


def _launch_and_pause(tmp_path: Path) -> tuple[DAPAdapter, io.BytesIO]:
    """Launch, continue, then pause and wait until the worker has exited.

    The `pause` request does not wait for the worker. Joining the thread here makes sure that
    the worker's last frame and its `stopped` event are queued before the next request starts.
    The test calls handle_request directly, so no loop sends them in the meantime.
    """
    adapter, out_stream = _launch(tmp_path)
    _request(adapter, out_stream, "continue")
    _wait_for(adapter, out_stream, "pyrungScanFrame", lambda b: b["running"] is True)
    thread = adapter._continue_thread  # The worker clears it when it ends.
    assert thread is not None
    _request(adapter, out_stream, "pause")
    thread.join(timeout=5.0)
    assert not thread.is_alive()
    return adapter, out_stream


@pytest.mark.parametrize(
    ("line", "stops"),
    [
        ("mode stop", ["pause"]),
        ("step", ["pause", "step"]),
    ],
)
def test_command_after_the_worker_exited_ends_on_the_command_frame(
    tmp_path: Path, line: str, stops: list[str]
):
    adapter, out_stream = _launch_and_pause(tmp_path)
    seen = _request(adapter, out_stream, "evaluate", {"expression": line})
    seen += _flush(adapter, out_stream)

    frames = _state_frames(seen)
    assert frames[-1]["source"] == {"origin": "dap", "command": line}
    assert [m["body"]["reason"] for m in seen if m.get("event") == "stopped"] == stops
    _shutdown(adapter, out_stream)


def test_force_after_a_pause_ends_on_the_force_frame(tmp_path: Path):
    # A force does not pause the worker. handle_request must send the worker's queued last
    # frame before the force's frame.
    adapter, out_stream = _launch_and_pause(tmp_path)
    seen = _request(adapter, out_stream, "evaluate", {"expression": "force Button true"})
    seen += _flush(adapter, out_stream)

    frames = _state_frames(seen)
    assert frames[-1]["source"] == {"origin": "dap", "command": "force Button true"}
    assert frames[-1]["trace"]["forces"] == {"Button": True}
    _shutdown(adapter, out_stream)


def test_step_from_free_running_run_ends_on_the_step_frame(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    _request(adapter, out_stream, "continue")
    _wait_for(adapter, out_stream, "pyrungScanFrame", lambda b: b["running"] is True)

    seen = _request(adapter, out_stream, "evaluate", {"expression": "step"})
    seen += _flush(adapter, out_stream)

    frames = _state_frames(seen)
    assert frames[-1]["running"] is False
    assert frames[-1]["source"] == {"origin": "dap", "command": "step"}
    # The worker's own last frame is still sent, ahead of the request's frame.
    assert any((f["source"] or {}).get("origin") == "worker" for f in frames[:-1])
    _shutdown(adapter, out_stream)


def test_mode_rejects_bad_mode(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    messages = _request(adapter, out_stream, "evaluate", {"expression": "mode program"})
    assert _response(messages)["success"] is False
    assert adapter._runner is not None and adapter._runner.mode == "run"
    _shutdown(adapter, out_stream)


def test_mode_console_verb(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    messages = _request(adapter, out_stream, "evaluate", {"expression": "mode stop"})
    assert _response(messages)["body"]["result"] == "Mode: STOP"
    frame = _events(messages, "pyrungScanFrame")[-1]
    assert frame["mode"] == "stop"
    assert frame["source"] == {"origin": "dap", "command": "mode stop"}
    messages = _request(adapter, out_stream, "evaluate", {"expression": "mode"})
    assert _response(messages)["body"]["result"] == "Mode: STOP"
    messages = _request(adapter, out_stream, "evaluate", {"expression": "mode run"})
    assert _response(messages)["body"]["result"] == "Mode: RUN"
    _shutdown(adapter, out_stream)


def test_step_while_continuing_pauses_then_steps(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    _request(adapter, out_stream, "continue")
    _wait_for(adapter, out_stream, "pyrungScanFrame", lambda b: b["running"] is True)

    messages = _request(adapter, out_stream, "evaluate", {"expression": "step 3"})
    assert _response(messages)["success"] is True
    assert adapter._continue_thread is None
    assert _events(messages, "pyrungScanFrame")[-1]["running"] is False

    _request(adapter, out_stream, "continue")
    _wait_for(adapter, out_stream, "pyrungScanFrame", lambda b: b["running"] is True)
    messages = _request(adapter, out_stream, "evaluate", {"expression": "step"})
    assert _response(messages)["success"] is True
    _shutdown(adapter, out_stream)


# ---------------------------------------------------------------------------
# Address targets
# ---------------------------------------------------------------------------


def test_address_targets_resolve_through_tag_map(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path, _CLICK_PROGRAM)
    runner = adapter._runner
    assert runner is not None

    _request(adapter, out_stream, "evaluate", {"expression": "force X001 true"})
    # A slot named on the Click bank itself (blocks, not the TagMap).
    _request(adapter, out_stream, "evaluate", {"expression": "force x2 false"})
    assert dict(runner.forces) == {"Start_PB": True, "Stop_PB": False}

    _request(adapter, out_stream, "evaluate", {"expression": "patch DS1 7 Motor true"})
    assert dict(runner.pending_patches) == {"Speed": 7, "Motor": True}

    messages = _request(adapter, out_stream, "evaluate", {"expression": "unforce X001"})
    assert _response(messages)["success"] is True
    assert dict(runner.forces) == {"Stop_PB": False}

    # A tag name that looks like an address wins over the address.
    messages = _request(adapter, out_stream, "evaluate", {"expression": "patch DS10 3"})
    assert _response(messages)["success"] is True
    assert runner.pending_patches["DS10"] == 3
    _shutdown(adapter, out_stream)


def test_unknown_targets_are_errors(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path, _CLICK_PROGRAM)
    runner = adapter._runner
    assert runner is not None

    messages = _request(adapter, out_stream, "evaluate", {"expression": "patch Nope 1"})
    response = _response(messages)
    assert response["message"] == "Unknown tag 'Nope'."
    assert response["body"] == {"code": "unknown", "targets": ["Nope"]}

    messages = _request(
        adapter, out_stream, "evaluate", {"expression": 'mode run {"forces": {"Nope": 1}}'}
    )
    assert _response(messages)["success"] is False

    messages = _request(adapter, out_stream, "evaluate", {"expression": "force Nope 1"})
    assert _response(messages)["success"] is False
    messages = _request(adapter, out_stream, "evaluate", {"expression": "force X001 1"})
    assert _response(messages)["success"] is True
    assert dict(runner.forces) == {"Start_PB": 1}
    assert adapter._waiting.forces == {}
    _shutdown(adapter, out_stream)


def test_addresses_no_rung_uses_wait(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path, _CLICK_PROGRAM)
    runner = adapter._runner
    assert runner is not None

    # No TagMap entry names TD5, CTD3 or C5, and no rung uses them, so each force waits.
    messages = _request(adapter, out_stream, "evaluate", {"expression": "force td5 1"})
    assert _response(messages)["body"]["waiting"] is True
    messages = _request(
        adapter, out_stream, "evaluate", {"expression": 'mode run {"forces": {"CTD3": 1}}'}
    )
    assert _response(messages)["success"] is True
    messages = _request(adapter, out_stream, "evaluate", {"expression": "force C5 true"})
    assert _response(messages)["body"]["code"] == "unreached"
    assert dict(runner.forces) == {}
    assert list(adapter._waiting.forces) == ["TD5", "CTD3", "C5"]
    _shutdown(adapter, out_stream)


def test_addresses_without_tag_map_are_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Discovery also accepts a top-level ``tags`` module; other tests may leave one.
    monkeypatch.delitem(sys.modules, "tags", raising=False)
    adapter, out_stream = _launch(tmp_path)
    messages = _request(adapter, out_stream, "evaluate", {"expression": "force C5 true"})
    assert _response(messages)["message"] == (
        "Unknown tag 'C5' (address C5 is not mapped to a tag; the project has no TagMap)"
    )
    _shutdown(adapter, out_stream)


# ---------------------------------------------------------------------------
# Patches are never lost between scans
# ---------------------------------------------------------------------------


def test_patch_after_console_step_lands_in_the_next_step_scan(tmp_path: Path):
    # `step N` stops on the first rung of the following scan, after that scan's prepare
    # phase has run. A patch sent at that point must still reach the next scan.
    adapter, out_stream = _launch(tmp_path)
    runner = adapter._runner
    assert runner is not None
    _request(adapter, out_stream, "evaluate", {"expression": "step 5"})

    _request(adapter, out_stream, "evaluate", {"expression": "patch Level 7"})
    messages = _request(adapter, out_stream, "evaluate", {"expression": "step"})

    frame = _events(messages, "pyrungScanFrame")[-1]
    assert frame["pendingPatches"] == {}
    assert runner.current_state.tags["Level"] == 7
    assert runner.current_state.tags["Latched"] == 7
    _shutdown(adapter, out_stream)


def test_patch_drained_by_an_abandoned_scan_is_queued_again(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    runner = adapter._runner
    assert runner is not None
    _request(adapter, out_stream, "evaluate", {"expression": "patch Level 4"})

    # One rung into the scan, the patch is taken but not yet committed.
    messages = _request(adapter, out_stream, "next")
    assert dict(runner.pending_patches) == {"Level": 4}
    assert _events(messages, "pyrungScanFrame")[-1]["pendingPatches"] == {"Level": 4}

    # A console force restarts the partial scan. The patch must survive the restart.
    _request(adapter, out_stream, "evaluate", {"expression": "force Button true"})
    assert dict(runner.pending_patches) == {"Level": 4}

    messages = _request(adapter, out_stream, "evaluate", {"expression": "step"})
    assert runner.current_state.tags["Latched"] == 4
    assert runner.current_state.tags["Light"] is True
    assert _events(messages, "pyrungScanFrame")[-1]["pendingPatches"] == {}
    _shutdown(adapter, out_stream)


def test_modbus_write_while_paused_lands_in_the_next_step_scan(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path, _CLICK_PROGRAM)
    runner = adapter._runner
    assert runner is not None
    provider = SessionDataProvider(adapter)
    _request(adapter, out_stream, "evaluate", {"expression": "step 5"})

    provider.write("DS1", 13)
    _request(adapter, out_stream, "evaluate", {"expression": "step"})
    assert runner.current_state.tags["Speed"] == 13
    assert provider.read("DS10") == 13
    _shutdown(adapter, out_stream)


def test_lock_free_requests_do_not_wait_for_the_state_lock(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    for command in ("pause", "threads", "pyrungModbusInfo"):
        done = threading.Event()

        def send(command: str = command, done: threading.Event = done) -> None:
            adapter.handle_request(
                {"seq": 9, "type": "request", "command": command, "arguments": {}}
            )
            done.set()

        with adapter._state_lock:  # e.g. a long `how` from pyrung live
            worker = threading.Thread(target=send)
            worker.start()
            assert done.wait(timeout=1.0), f"{command} waited for the state lock"
        worker.join(timeout=1.0)
    _flush(adapter, out_stream)
    _shutdown(adapter, out_stream)


# ---------------------------------------------------------------------------
# Frames
# ---------------------------------------------------------------------------


def test_frames_follow_dap_state_changes(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path, configure=False)
    messages = _request(adapter, out_stream, "configurationDone")
    messages += _flush(adapter, out_stream)
    frame = _events(messages, "pyrungScanFrame")[-1]
    assert frame["source"] == {"origin": "dap", "command": "configurationDone"}
    assert frame["mode"] == "run"
    assert frame["running"] is False
    assert frame["speed"] == 0.0
    assert frame["actualSpeed"] is None
    assert frame["pendingPatches"] == {}
    assert frame["trace"]["forces"] == {}

    messages = _request(adapter, out_stream, "evaluate", {"expression": "force Button true"})
    frame = _events(messages, "pyrungScanFrame")[-1]
    assert frame["trace"]["forces"] == {"Button": True}
    assert frame["source"] == {"origin": "dap", "command": "force Button true"}

    messages = _request(adapter, out_stream, "evaluate", {"expression": "patch Level 5"})
    assert _events(messages, "pyrungScanFrame")[-1]["pendingPatches"] == {"Level": 5}

    messages = _request(adapter, out_stream, "evaluate", {"expression": "step"})
    frame = _events(messages, "pyrungScanFrame")[-1]
    assert frame["pendingPatches"] == {}
    assert frame["trace"]["tagValues"]["Latched"] == "5"

    messages = _request(adapter, out_stream, "evaluate", {"expression": "clear_forces"})
    assert _events(messages, "pyrungScanFrame")[-1]["trace"]["forces"] == {}

    # Queries do not emit frames.
    messages = _request(adapter, out_stream, "pyrungListForces")
    assert _events(messages, "pyrungScanFrame") == []
    _shutdown(adapter, out_stream)


def test_worker_frames_report_running_and_source(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    _request(adapter, out_stream, "continue")
    frame, _ = _wait_for(
        adapter,
        out_stream,
        "pyrungScanFrame",
        lambda b: (b["source"] or {}).get("origin") == "worker",
    )
    assert frame["running"] is True
    assert frame["source"] == {"origin": "worker", "command": "continue"}
    _request(adapter, out_stream, "pause")
    final, _ = _wait_for(
        adapter,
        out_stream,
        "pyrungScanFrame",
        lambda b: b["running"] is False and (b["source"] or {}).get("origin") == "worker",
    )
    assert final["actualSpeed"] is None
    _shutdown(adapter, out_stream)


def _queue_worker_frame(adapter: DAPAdapter, *, running: bool = True) -> None:
    """Run a scan and queue its frame, as the continue worker does."""
    with adapter._state_lock:
        adapter._runner.step()
        scan_id = adapter._runner.current_state.scan_id
        change = {"tag": "Latched", "previous": "0", "current": str(scan_id)}
        body = frame_body_locked(
            adapter,
            running=running,
            changes=[change],
            changes_scan_id=scan_id,
            source=WORKER_SOURCE,
        )
        adapter._enqueue_internal_event("pyrungScanFrame", body, worker_stop=not running)


def _scan_and_origin(messages: list[dict[str, Any]]) -> list[tuple[int, str]]:
    return [(f["scanId"], f["source"]["origin"]) for f in _state_frames(messages)]


def test_a_command_frame_follows_the_worker_frames_queued_before_it(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    _queue_worker_frame(adapter)
    _queue_worker_frame(adapter)
    adapter._runner.step()

    seen = _request(adapter, out_stream, "evaluate", {"expression": "patch Level 5"})
    seen += _flush(adapter, out_stream)

    assert _scan_and_origin(seen) == [(1, "worker"), (2, "worker"), (3, "dap")]
    frames = _state_frames(seen)
    assert [len(f["changes"]) for f in frames] == [1, 1, 0]
    assert frames[-1]["pendingPatches"] == {"Level": 5}
    _shutdown(adapter, out_stream)


def test_a_queued_state_frame_follows_the_worker_frames_queued_after_it(tmp_path: Path):
    # A Modbus write only asks for a frame. The main thread builds it later, so the frame
    # can show a later scan than the worker frames behind it in the queue.
    adapter, out_stream = _launch(tmp_path)
    adapter._request_state_frame({"origin": "modbus", "command": "write DS1"})
    _queue_worker_frame(adapter)
    adapter._runner.step()

    assert _scan_and_origin(_flush(adapter, out_stream)) == [(1, "worker"), (2, "modbus")]
    _shutdown(adapter, out_stream)


def test_a_queued_state_frame_follows_the_last_worker_frame(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    adapter._request_state_frame({"origin": "modbus", "command": "write DS1"})
    _queue_worker_frame(adapter)
    _queue_worker_frame(adapter, running=False)

    seen = _request(adapter, out_stream, "evaluate", {"expression": "force Button true"})
    seen += _flush(adapter, out_stream)

    expected = [(1, "worker"), (2, "worker"), (2, "modbus"), (2, "dap")]
    assert _scan_and_origin(seen) == expected
    _shutdown(adapter, out_stream)


def test_a_worker_stop_goes_out_before_the_answer_to_a_waiting_request(tmp_path: Path):
    # A Modbus frame and a `next` wait in the queue while the worker stops. The Modbus frame
    # takes the worker's last frame out of the queue, and the `stopped` event stays behind.
    adapter, out_stream = _launch_and_pause(tmp_path)
    worker_items = list(adapter._queue.queue)
    adapter._queue.queue.clear()
    assert [item["event"] for item in worker_items[-2:]] == ["stopped", "pyrungTrace"]
    adapter._request_state_frame({"origin": "modbus", "command": "write DS1"})
    request = {"seq": 2, "type": "request", "command": "next", "arguments": {}}
    for item in [{"kind": "request", "message": request}, *worker_items]:
        adapter._queue.put(item)

    adapter.run()  # Ends when the queue is empty, because the input stream is empty.

    messages = _drain_messages(out_stream)
    order = [
        "answer" if m["type"] == "response" else m["body"].get("reason", "trace")
        for m in messages
        if m["type"] == "response" or m["event"] in ("stopped", "pyrungTrace")
    ]
    assert order == ["pause", "trace", "answer", "step", "trace"]
    scans = [scan for scan, _origin in _scan_and_origin(messages)]
    assert scans == sorted(scans)
    _shutdown(adapter, out_stream)


def _launch_with_breakpoint(tmp_path: Path, **launch_args: Any) -> tuple[DAPAdapter, io.BytesIO]:
    """Launch with a breakpoint on the first rung, which every Continue meets at once."""
    adapter, out_stream = _launch(tmp_path, **launch_args)
    script = tmp_path / "logic.py"
    line = script.read_text(encoding="utf-8").splitlines().index("        out(light)") + 1
    breakpoints = {"source": {"path": str(script)}, "breakpoints": [{"line": line}]}
    _request(adapter, out_stream, "evaluate", {"expression": "force Button true"})
    _request(adapter, out_stream, "setBreakpoints", breakpoints)
    _flush(adapter, out_stream)
    return adapter, out_stream


def _wait_for_worker_end(adapter: DAPAdapter) -> None:
    deadline = time.monotonic() + 5.0
    while adapter._continue_thread is not None:
        assert time.monotonic() < deadline, "the worker did not stop"
        time.sleep(0.001)


def _answers_and_stops(messages: list[dict[str, Any]]) -> list[str]:
    return [
        "answer" if m["type"] == "response" else m["body"]["reason"]
        for m in messages
        if m["type"] == "response" or m["event"] == "stopped"
    ]


@pytest.mark.parametrize(
    ("command", "arguments"),
    [("continue", {}), ("evaluate", {"expression": "continue"})],
)
def test_a_stop_goes_out_after_the_answer_to_the_request_that_started_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, arguments: dict[str, Any]
):
    # The worker stops before the request is answered.
    adapter, out_stream = _launch_with_breakpoint(tmp_path)
    handler = getattr(DAPAdapter, f"_on_{command}")

    def wait_for_the_worker(self: DAPAdapter, args: dict[str, Any]) -> Any:
        result = handler(self, args)
        _wait_for_worker_end(self)
        return result

    monkeypatch.setattr(DAPAdapter, f"_on_{command}", wait_for_the_worker)
    messages = _request(adapter, out_stream, command, arguments)
    messages += _flush(adapter, out_stream)

    assert _answers_and_stops(messages) == ["answer", "breakpoint"]
    _shutdown(adapter, out_stream)


def test_the_stop_of_a_live_run_goes_out_before_the_answer_to_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session_dir: Path
):
    # A live command starts the run while a request waits, and the run stops before the answer.
    adapter, out_stream = _launch_with_breakpoint(tmp_path, session="order")
    handler = DAPAdapter._on_evaluate

    def continue_first(self: DAPAdapter, args: dict[str, Any]) -> Any:
        ok, text = send_command("order", "continue")
        assert ok, text
        _wait_for_worker_end(self)
        return handler(self, args)

    monkeypatch.setattr(DAPAdapter, "_on_evaluate", continue_first)
    messages = _request(adapter, out_stream, "evaluate", {"expression": "force Level 5"})
    messages += _flush(adapter, out_stream)

    assert _answers_and_stops(messages) == ["breakpoint", "answer"]
    last = [m["body"] for m in messages if m.get("event") in ("pyrungScanFrame", "pyrungTrace")][-1]
    assert last["trace"]["forces"] == {"Button": True, "Level": 5}
    _shutdown(adapter, out_stream)


def test_frames_arrive_in_scan_order_while_a_client_patches(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    read_end, write_end = os.pipe()
    with open(read_end, "rb") as requests, open(write_end, "wb") as client:
        adapter._in_stream = requests
        server = threading.Thread(target=adapter.run, daemon=True)
        server.start()

        def send(command: str, **arguments: Any) -> None:
            message = {"seq": 1, "type": "request", "command": command, "arguments": arguments}
            write_message(client, message)

        send("continue")
        # On a busy machine a request can take 0.05 s.  The adapter must still answer all of
        # them before the join below gives up.
        for _ in range(100):
            send("evaluate", expression="patch Level 5")
            time.sleep(0.015)
        send("disconnect")
        server.join(timeout=10.0)
        assert not server.is_alive()

    frames = _scan_and_origin(_drain_messages(out_stream))
    assert {origin for _scan, origin in frames} == {"worker", "dap"}
    scans = [scan for scan, _origin in frames]
    assert scans == sorted(scans)


def test_live_commands_emit_events_and_frames(tmp_path: Path, session_dir: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = tmp_path / "logic.py"
    script.write_text(_PROGRAM, encoding="utf-8")
    _request(adapter, out_stream, "launch", {"program": str(script), "session": "simlive"})
    _request(adapter, out_stream, "configurationDone")
    _flush(adapter, out_stream)

    ok, text = send_command("simlive", "force Button true")
    assert ok, text
    messages = _flush(adapter, out_stream)
    frame = _events(messages, "pyrungScanFrame")[-1]
    assert frame["trace"]["forces"] == {"Button": True}
    assert frame["source"] == {"origin": "live", "command": "force Button true"}

    ok, text = send_command("simlive", "step 2")
    assert ok, text
    messages = _flush(adapter, out_stream)
    assert [b["reason"] for b in _events(messages, "stopped")] == ["step"]
    assert len(_events(messages, "pyrungTrace")) == 1
    frame = _events(messages, "pyrungScanFrame")[-1]
    assert frame["trace"]["tagValues"]["Light"] == "True"
    assert frame["source"] == {"origin": "live", "command": "step 2"}

    ok, text = send_command("simlive", "get Light")
    assert ok, text
    assert _events(_flush(adapter, out_stream), "pyrungScanFrame") == []

    ok, text = send_command("simlive", "force Bogus 1")
    assert not ok
    assert "Unknown tag 'Bogus'." in text
    _shutdown(adapter, out_stream)


def test_live_step_while_continuing_pauses_first(tmp_path: Path, session_dir: Path):
    out_stream = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
    script = tmp_path / "logic.py"
    script.write_text(_PROGRAM, encoding="utf-8")
    _request(adapter, out_stream, "launch", {"program": str(script), "session": "simstep"})
    _request(adapter, out_stream, "configurationDone")
    _request(adapter, out_stream, "continue")
    _wait_for(adapter, out_stream, "pyrungScanFrame", lambda b: b["running"] is True)

    ok, text = send_command("simstep", "step 1")
    assert ok, text
    assert adapter._continue_thread is None
    _shutdown(adapter, out_stream)


# ---------------------------------------------------------------------------
# Modbus
# ---------------------------------------------------------------------------


def _modbus_launch(tmp_path: Path, **modbus: Any) -> tuple[DAPAdapter, io.BytesIO]:
    config = {"host": "127.0.0.1", "port": 0, **modbus}
    return _launch(tmp_path, _CLICK_PROGRAM, modbus=config)


def test_modbus_info_without_server(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path)
    messages = _request(adapter, out_stream, "pyrungModbusInfo")
    assert _response(messages)["body"] == {
        "running": False,
        "host": None,
        "port": None,
        "clients": 0,
        "error": None,
    }
    _shutdown(adapter, out_stream)


def test_modbus_server_round_trip_and_stop(tmp_path: Path):
    from pyclickplc import ClickClient

    adapter, out_stream = _modbus_launch(tmp_path)
    info = _response(_request(adapter, out_stream, "pyrungModbusInfo"))["body"]
    assert info["running"] is True
    assert info["error"] is None
    port = info["port"]
    assert port > 0

    runner = adapter._runner
    assert runner is not None
    _request(adapter, out_stream, "evaluate", {"expression": "patch Speed 11"})
    _request(adapter, out_stream, "evaluate", {"expression": "step"})

    async def exchange() -> Any:
        async with ClickClient("127.0.0.1", port) as plc:
            value = await plc.addr.read("DS1")
            await plc.addr.write("DS1", 25)
            return value

    value = asyncio.run(exchange())
    assert dict(value) == {"DS1": 11}
    assert dict(runner.pending_patches) == {"Speed": 25}
    frame, _ = _wait_for(adapter, out_stream, "pyrungScanFrame")
    assert frame["source"] == {"origin": "modbus", "command": "write DS1"}
    assert frame["pendingPatches"] == {"Speed": 25}

    _shutdown(adapter, out_stream)
    assert adapter._modbus is None
    # The port is free again.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))


def test_modbus_server_on_port_0_reports_the_port_it_bound():
    from pyrung.dap.modbus import ModbusConfig, ModbusSimServer

    server = ModbusSimServer(object(), ModbusConfig(host="127.0.0.1", port=0))
    try:
        assert server.start() is True
        assert server.port > 0
        with socket.create_connection(("127.0.0.1", server.port), timeout=2):
            pass
    finally:
        server.stop()


def test_modbus_bind_failure_does_not_fail_launch(tmp_path: Path):
    with socket.socket() as blocker:
        blocker.bind(("127.0.0.1", 0))
        blocker.listen()
        port = blocker.getsockname()[1]
        out_stream = io.BytesIO()
        adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out_stream)
        script = tmp_path / "logic.py"
        script.write_text(_CLICK_PROGRAM, encoding="utf-8")
        messages = _request(
            adapter,
            out_stream,
            "launch",
            {"program": str(script), "modbus": {"host": "127.0.0.1", "port": port}},
        )
        assert _response(messages)["success"] is True
        outputs = [b["output"] for b in _events(_flush(adapter, out_stream), "output")]
        assert any("Modbus TCP server not started" in text for text in outputs)

        info = _response(_request(adapter, out_stream, "pyrungModbusInfo"))["body"]
        assert info["running"] is False
        assert info["port"] == port
        assert info["error"].startswith(f"Cannot listen on 127.0.0.1:{port}")
        _shutdown(adapter, out_stream)


def test_modbus_provider_writes_hold_the_state_lock(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path, _CLICK_PROGRAM)
    provider = SessionDataProvider(adapter)
    runner = adapter._runner
    assert runner is not None

    with adapter._state_lock:
        writer = threading.Thread(target=provider.write, args=("DS1", 5))
        writer.start()
        writer.join(timeout=0.2)
        assert writer.is_alive(), "write must wait for the state lock"
        assert dict(runner.pending_patches) == {}
    writer.join(timeout=2.0)
    assert dict(runner.pending_patches) == {"Speed": 5}
    assert provider.read("Y001") is False
    _shutdown(adapter, out_stream)


def test_modbus_provider_follows_reloaded_runner(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path, _CLICK_PROGRAM)
    provider = SessionDataProvider(adapter)
    first = adapter._runner
    messages = _request(adapter, out_stream, "evaluate", {"expression": "reload"})
    assert _response(messages)["success"] is True
    assert adapter._runner is not first
    provider.write("DS1", 8)
    assert adapter._runner is not None
    assert dict(adapter._runner.pending_patches) == {"Speed": 8}
    _shutdown(adapter, out_stream)


def test_modbus_stop_command_pauses_and_enters_stop(tmp_path: Path):
    adapter, out_stream = _launch(tmp_path, _CLICK_PROGRAM)
    provider = SessionDataProvider(adapter)
    _request(adapter, out_stream, "continue")
    _wait_for(adapter, out_stream, "pyrungScanFrame", lambda b: b["running"] is True)

    provider.write("SC50", True)
    _, seen = _wait_for(adapter, out_stream, "stopped", lambda b: b["reason"] == "pause")
    frames = [f for f in _events(seen, "pyrungScanFrame") if f["mode"] == "stop"]
    assert frames
    assert frames[-1]["running"] is False
    assert adapter._runner is not None and adapter._runner.mode == "stop"
    _shutdown(adapter, out_stream)


_RAISING_PROGRAM = """from pyrung.core import Bool, Int, PLC, Program, rung, out, copy
from pyrung.core.instruction import Instruction

button = Bool("Button")
light = Bool("Light")
level = Int("Level")
latched = Int("Latched")
calls = []


class _Boom(Instruction):
    def execute(self, ctx, enabled):
        calls.append(1)
        if len(calls) == 5:
            raise RuntimeError("scan blew up")


with Program(strict=False) as prog:
    with rung():
        pass
    with rung(button):
        out(light)
    with rung():
        copy(level, latched)
prog.rungs[0].add_instruction(_Boom())

runner = PLC(prog, dt=0.010)
"""


def _free_run_until_raise(tmp_path: Path) -> tuple[DAPAdapter, io.BytesIO, list[dict[str, Any]]]:
    adapter, out_stream = _launch(tmp_path, _RAISING_PROGRAM)
    started = _request(adapter, out_stream, "continue")
    _, seen = _wait_for(adapter, out_stream, "stopped", already=started)
    thread = adapter._continue_thread
    if thread is not None:
        thread.join(timeout=5.0)
        assert not thread.is_alive()
    return adapter, out_stream, seen


def test_a_scan_that_raises_in_a_free_run_ends_on_a_stopped_event(tmp_path: Path):
    adapter, out_stream, seen = _free_run_until_raise(tmp_path)

    stopped = _events(seen, "stopped")[-1]
    assert stopped["reason"] == "exception"
    assert "scan blew up" in stopped["text"]
    frames = _events(seen, "pyrungScanFrame")
    assert frames[-1]["running"] is False
    # The worker's last frame comes before the stopped event.  The continue request can send
    # a frame of its own after both.
    events = [m for m in seen if m.get("type") == "event"]
    names = [m["event"] for m in events]
    worker_frames = [
        i
        for i, m in enumerate(events)
        if m["event"] == "pyrungScanFrame" and m["body"]["source"]["origin"] == "worker"
    ]
    assert worker_frames
    assert names.index("stopped") > max(worker_frames)
    _shutdown(adapter, out_stream)


def test_a_session_steps_and_continues_after_a_scan_raised_in_a_free_run(tmp_path: Path):
    adapter, out_stream, _ = _free_run_until_raise(tmp_path)

    messages = _request(adapter, out_stream, "evaluate", {"expression": "step"})
    assert _response(messages)["success"] is True
    assert _events(messages, "stopped")[-1]["reason"] == "step"

    _request(adapter, out_stream, "continue")
    _wait_for(adapter, out_stream, "pyrungScanFrame", lambda b: b["running"] is True)
    _request(adapter, out_stream, "pause")
    _shutdown(adapter, out_stream)


def test_a_patch_pending_when_a_scan_raises_is_applied_by_the_next_step(tmp_path: Path):
    source = _RAISING_PROGRAM.replace("== 5", "== 1")
    adapter, out_stream = _launch(tmp_path, source)
    assert adapter._runner is not None
    adapter._runner.patch({"Button": True})
    started = _request(adapter, out_stream, "continue")
    _, seen = _wait_for(adapter, out_stream, "stopped", already=started)
    assert _events(seen, "stopped")[-1]["reason"] == "exception"
    assert adapter._runner.current_state.scan_id == 0
    thread = adapter._continue_thread
    if thread is not None:
        thread.join(timeout=5.0)

    _request(adapter, out_stream, "evaluate", {"expression": "step"})
    assert adapter._runner.current_state.tags["Light"] is True
    _shutdown(adapter, out_stream)


_NO_RUNGS_PROGRAM = """from pyrung.core import PLC, Program

with Program(strict=False) as prog:
    pass

runner = PLC(prog, dt=0.010)
"""


def test_a_raise_in_a_scan_with_no_rungs_ends_on_its_own_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """With no rungs to step through, continue runs whole scans.  Its stop shows the error."""
    adapter, out_stream = _launch(tmp_path, _NO_RUNGS_PROGRAM)
    runner = adapter._runner
    assert runner is not None
    end_of_scan = runner._system_runtime.on_scan_end
    raised: list[bool] = []

    def raise_once(ctx: Any) -> None:
        if not raised:
            raised.append(True)
            raise RuntimeError("the scan raised")
        end_of_scan(ctx)

    monkeypatch.setattr(runner._system_runtime, "on_scan_end", raise_once)
    patch_names(runner, {"Flag": True})
    started = _request(adapter, out_stream, "continue")
    _, seen = _wait_for(adapter, out_stream, "stopped", already=started)
    thread = adapter._continue_thread
    if thread is not None:
        thread.join(timeout=5.0)

    stopped = _events(seen, "stopped")[-1]
    assert stopped["reason"] == "exception"
    assert stopped["text"] == "the scan raised"
    assert runner.current_state.scan_id == 0
    _request(adapter, out_stream, "evaluate", {"expression": "step"})
    assert runner.current_state.tags["Flag"] is True
    _shutdown(adapter, out_stream)


def test_a_raise_after_a_scan_frame_still_ends_on_a_stopped_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    adapter, out_stream = _launch(tmp_path)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no trace")

    monkeypatch.setattr("pyrung.dap.bounds_console.emit_bounds_violations", broken)
    started = _request(adapter, out_stream, "continue")
    _, seen = _wait_for(adapter, out_stream, "stopped", already=started)

    stopped = _events(seen, "stopped")[-1]
    assert stopped["reason"] == "exception"
    assert "no trace" in stopped["text"]
    thread = adapter._continue_thread
    if thread is not None:
        thread.join(timeout=5.0)
        assert not thread.is_alive()
    _shutdown(adapter, out_stream)
