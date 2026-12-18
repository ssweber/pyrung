"""A force on an address that no rung uses waits, and a reload that reaches the address applies it.

The program maps Spare to C2, and no rung uses Spare.  ``pack_bits`` reads X003..X010,
so a rung reaches X005 through the range.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.adapter import DAPAdapter
from pyrung.dap.modbus import SessionDataProvider
from pyrung.dap.protocol import read_message
from pyrung.dap.waiting import is_reached

_SOURCE = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, PLC, Program, rung, out, pack_bits

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

start = Bool("Start")
spare = Bool("Spare")
motor = Bool("Motor")

with Program(strict=False) as prog:
{rungs}
    with rung():
        pack_bits(x.select(3, 10), ds[1])

mapping = TagMap({{start: x[1], spare: c[2], motor: y[1]}})
runner = PLC(prog, dt=0.010)
"""

_START_RUNG = "    with rung(start):\n        out(motor)\n"
_SPARE_RUNG = "    with rung(spare):\n        out(c[1])\n"


def _source(*rungs: str) -> str:
    return _SOURCE.format(rungs="".join(rungs) or "    pass\n")


def _drain(stream: io.BytesIO) -> list[dict[str, Any]]:
    reader = io.BytesIO(stream.getvalue())
    messages: list[dict[str, Any]] = []
    while (message := read_message(reader)) is not None:
        messages.append(message)
    stream.seek(0)
    stream.truncate(0)
    return messages


class _Session:
    def __init__(self, tmp_path: Path, source: str, **launch_args: Any) -> None:
        self.out = io.BytesIO()
        self.adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=self.out)
        self.script = tmp_path / "logic.py"
        self.script.write_text(source, encoding="utf-8")
        launched = self.request("launch", {"program": str(self.script), **launch_args})
        assert launched["success"], launched
        self.request("configurationDone")

    def send(self, command: str, arguments: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        self.adapter.handle_request(
            {"seq": 1, "type": "request", "command": command, "arguments": arguments or {}}
        )
        self.adapter._drain_internal_events()
        return _drain(self.out)

    def request(self, command: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        (response,) = [m for m in self.send(command, arguments) if m.get("type") == "response"]
        return response

    def say(self, line: str) -> dict[str, Any]:
        return self.request("evaluate", {"expression": line, "context": "repl"})

    def frame_after(self, command: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send a request and return the last state frame that it sent."""
        messages = self.send(command, arguments)
        frames = [m["body"] for m in messages if m.get("event") == "pyrungScanFrame"]
        assert frames, [m.get("event") or m.get("command") for m in messages]
        frame = frames[-1]
        _assert_waiting_is_unreached(self.adapter, frame)
        return frame

    @property
    def runner(self) -> Any:
        return self.adapter._runner


def _console_body(response: dict[str, Any]) -> dict[str, Any]:
    """Return the fields that a console verb adds to the ``evaluate`` response body."""
    assert response["success"] is True, response.get("message")
    return {k: v for k, v in response["body"].items() if k not in ("result", "variablesReference")}


def _assert_waiting_is_unreached(adapter: DAPAdapter, frame: dict[str, Any]) -> None:
    """Check that no rung of the frame's runner reaches a force that the frame says waits."""
    assert set(frame["waiting"]) == {"forces", "links"}
    assert "waiting" not in frame["trace"]
    for entry in frame["waiting"]["forces"]:
        assert entry["tag"] is None or not is_reached(adapter._runner, entry["tag"])
        assert entry["tag"] not in frame["trace"]["forces"]


_SPARE_WAITS = {"address": "C2", "tag": "Spare", "value": True}


@pytest.fixture
def session(tmp_path: Path) -> _Session:
    return _Session(tmp_path, _source(_START_RUNG))


# ---------------------------------------------------------------------------
# A force on an address that no rung uses
# ---------------------------------------------------------------------------


def test_a_force_on_an_address_no_rung_uses_waits(session: _Session):
    sent = session.request("pyrungForce", {"tag": "C2", "value": True})

    assert sent["success"] is True
    assert sent["body"] == {
        "tag": "Spare",
        "address": "C2",
        "value": True,
        "waiting": True,
        "code": "unreached",
        "forces": {},
        "waitingForces": [_SPARE_WAITS],
    }
    assert dict(session.runner.forces) == {}


def test_a_force_that_the_program_sets_before_launch_stays_on_the_plc(tmp_path: Path):
    source = _source(_START_RUNG) + 'runner.force("Spare", True)\n'
    session = _Session(tmp_path, source)

    frame = session.frame_after("pyrungStepScan")

    assert frame["trace"]["forces"] == {"Spare": True}
    assert frame["waiting"]["forces"] == []


def test_a_force_on_a_tag_the_plc_already_forces_changes_that_force(tmp_path: Path):
    source = _source(_START_RUNG) + 'runner.force("Spare", True)\n'
    session = _Session(tmp_path, source)

    sent = session.request("pyrungForce", {"tag": "Spare", "value": False})
    frame = session.frame_after("pyrungStepScan")

    assert (sent["body"]["waiting"], sent["body"]["waitingForces"]) == (False, [])
    assert "code" not in sent["body"]
    assert frame["trace"]["forces"] == {"Spare": False}
    assert frame["waiting"]["forces"] == []

    moded = session.request("pyrungSetMode", {"mode": "stop", "forces": {"C2": True}})
    assert (moded["body"]["forces"], moded["body"]["waitingForces"]) == ({"Spare": True}, [])

    unforced = session.request("pyrungUnforce", {"tag": "Spare"})
    assert (unforced["body"]["removed"], unforced["body"]["waiting"]) == (True, False)
    assert unforced["body"]["forces"] == {}


def test_a_force_in_a_change_to_run_waits_when_the_change_clears_the_plcs_force(
    tmp_path: Path,
):
    # STOP -> RUN drops the program's force on Spare, so the new force on Spare must wait.
    session = _Session(tmp_path, _source(_START_RUNG) + 'runner.force("Spare", True)\n')
    session.request("pyrungSetMode", {"mode": "stop"})

    moded = session.request("pyrungSetMode", {"mode": "run", "forces": {"Spare": False}})

    assert moded["body"]["forces"] == {}
    assert moded["body"]["waitingForces"] == [{"address": "C2", "tag": "Spare", "value": False}]


def test_the_console_force_reports_what_the_request_reports(tmp_path: Path):
    (tmp_path / "console").mkdir()
    (tmp_path / "requests").mkdir()
    console = _Session(tmp_path / "console", _source(_START_RUNG))
    requests = _Session(tmp_path / "requests", _source(_START_RUNG))

    said = console.say("force Spare true")
    sent = requests.request("pyrungForce", {"tag": "Spare", "value": True})

    assert said["body"]["result"] == (
        "No rung uses Spare (C2), so the force waits. "
        "It applies at the first reload where a rung uses C2."
    )
    assert _console_body(said) == sent["body"]


def test_every_frame_lists_the_waiting_forces(session: _Session):
    frame = session.frame_after("pyrungStepScan")
    assert frame["waiting"] == {"forces": [], "links": []}

    frame = session.frame_after("pyrungForce", {"tag": "C2", "value": True})
    assert frame["waiting"] == {"forces": [_SPARE_WAITS], "links": []}
    assert frame["trace"]["forces"] == {}

    frame = session.frame_after("pyrungStepScan")
    assert frame["waiting"]["forces"] == [_SPARE_WAITS]


def test_the_force_list_and_the_forces_scope_show_a_waiting_force(session: _Session):
    session.request("pyrungForce", {"tag": "Start", "value": True})
    session.request("pyrungForce", {"tag": "C2", "value": True})

    listed = session.request("pyrungListForces")["body"]
    assert listed == {"forces": {"Start": True}, "waiting": [_SPARE_WAITS]}

    scope = session.request("variables", {"variablesReference": DAPAdapter.FORCES_SCOPE_REF})
    names = [variable["name"] for variable in scope["body"]["variables"]]
    assert names == ["Start", "C2 (waits for a rung)"]


def test_an_address_that_names_no_tag_waits_with_no_tag(session: _Session):
    # No TagMap entry and no bank slot names TD5.
    sent = session.request("pyrungForce", {"tag": "td5", "value": 7})

    assert sent["body"]["tag"] is None
    assert sent["body"]["waitingForces"] == [{"address": "TD5", "tag": None, "value": 7}]


def test_a_bank_slot_no_rung_uses_waits_under_its_slot_name(session: _Session):
    sent = session.request("pyrungForce", {"tag": "c5", "value": True})

    assert sent["body"]["waitingForces"] == [{"address": "C5", "tag": "C5", "value": True}]


def test_a_slot_a_range_reaches_takes_the_force_at_once(session: _Session):
    sent = session.request("pyrungForce", {"tag": "X005", "value": True})

    assert (sent["body"]["waiting"], sent["body"]["tag"]) == (False, "X005")
    assert dict(session.runner.forces) == {"X005": True}
    assert session.adapter._waiting.forces == {}


def test_a_typo_is_refused_and_never_waits(session: _Session):
    sent = session.request("pyrungForce", {"tag": "Nope", "value": True})
    said = session.say("force Nope true")

    assert sent["success"] is said["success"] is False
    assert sent["body"] == said["body"] == {"code": "unknown", "targets": ["Nope"]}
    assert session.adapter._waiting.forces == {}


def test_a_value_the_address_cannot_hold_is_refused(session: _Session):
    sent = session.request("pyrungForce", {"tag": "C2", "value": "hello"})

    assert sent["body"] == {"code": "bad value", "targets": ["C2"]}
    assert session.adapter._waiting.forces == {}


def test_an_xd_word_is_refused_with_its_code(session: _Session):
    sent = session.request("pyrungForce", {"tag": "XD0", "value": 1})

    assert sent["body"] == {"code": "word image", "targets": ["XD0"]}


def test_unforce_and_clear_forces_remove_a_waiting_force(session: _Session):
    session.request("pyrungForce", {"tag": "C2", "value": True})
    sent = session.request("pyrungUnforce", {"tag": "Spare"})
    assert sent["body"] == {
        "tag": "Spare",
        "address": "C2",
        "removed": True,
        "waiting": True,
        "forces": {},
        "waitingForces": [],
    }

    session.request("pyrungForce", {"tag": "C2", "value": True})
    said = session.say("clear_forces")
    assert _console_body(said) == {"forces": {}, "waitingForces": []}
    assert session.adapter._waiting.forces == {}


def test_a_modbus_write_to_a_waiting_address_goes_through(session: _Session):
    session.request("pyrungForce", {"tag": "C2", "value": True})

    SessionDataProvider(session.adapter).write("C2", False)

    assert session.runner.pending_patches == {"Spare": False}
    assert [entry.key for entry in session.adapter._waiting.forces.values()] == ["C2"]


# ---------------------------------------------------------------------------
# patch and mode
# ---------------------------------------------------------------------------


def test_a_patch_applies_the_points_a_rung_uses_and_lists_the_rest(session: _Session):
    sent = session.request(
        "pyrungPatch", {"patches": {"Start": True, "C2": True, "Nope": 1, "X005": True}}
    )

    assert sent["body"] == {
        "patched": {"Start": True, "X005": True},
        "unreached": ["C2", "Nope"],
        "unknown": ["Nope"],
        "pendingPatches": {"Start": True, "X005": True},
    }


def test_the_console_patch_names_why_it_skipped_each_target(session: _Session):
    said = session.say("patch Start true C2 true Nope 1")

    assert said["body"]["result"] == (
        "Patched Start=True\nSkipped unknown tag: Nope\nSkipped C2 because no rung uses it."
    )


def test_the_console_mode_names_why_it_skipped_each_patch(session: _Session):
    session.say("mode stop")
    said = session.say('mode run {"patches": {"Start": true, "C2": true, "Nope": 1}}')

    assert said["body"]["result"] == (
        "Mode: RUN\nSkipped unknown tag: Nope\nSkipped C2 because no rung uses it."
    )
    assert (said["body"]["unreached"], said["body"]["unknown"]) == (["C2", "Nope"], ["Nope"])


def test_a_patch_no_rung_uses_is_refused(session: _Session):
    sent = session.request("pyrungPatch", {"patches": {"C2": True, "Nope": 1}})
    said = session.say("patch C2 true Nope 1")

    assert (
        sent["message"]
        == said["message"]
        == ("No rung uses C2. Unknown tag: Nope. Nothing was patched.")
    )
    assert sent["body"] == said["body"] == {"code": "unreached", "targets": ["C2", "Nope"]}
    assert session.runner.pending_patches == {}


def test_a_mode_change_holds_a_force_no_rung_uses_as_waiting(session: _Session):
    session.request("pyrungSetMode", {"mode": "stop"})
    sent = session.request("pyrungSetMode", {"mode": "run", "forces": {"Start": True, "C2": True}})

    assert sent["body"]["forces"] == {"Start": True}
    assert sent["body"]["waitingForces"] == [_SPARE_WAITS]
    assert session.runner.mode == "run"


def test_a_mode_change_whose_patches_no_rung_uses_is_refused(session: _Session):
    session.request("pyrungSetMode", {"mode": "stop"})
    sent = session.request("pyrungSetMode", {"mode": "run", "patches": {"C2": True}})

    assert sent["body"] == {"code": "unreached", "targets": ["C2"]}
    assert session.runner.mode == "stop"


# ---------------------------------------------------------------------------
# STOP -> RUN and forks
# ---------------------------------------------------------------------------


def test_stop_to_run_drops_waiting_forces_without_keep_forces_on_run(session: _Session):
    session.request("pyrungForce", {"tag": "C2", "value": True})
    session.request("pyrungSetMode", {"mode": "stop"})

    frame = session.frame_after("pyrungSetMode", {"mode": "run"})

    assert frame["waiting"]["forces"] == []


def test_stop_to_run_keeps_waiting_forces_with_keep_forces_on_run(tmp_path: Path):
    session = _Session(tmp_path, _source(_START_RUNG), keepForcesOnRun=True)
    session.request("pyrungForce", {"tag": "C2", "value": True})
    session.request("pyrungSetMode", {"mode": "stop"})

    frame = session.frame_after("pyrungSetMode", {"mode": "run"})

    assert frame["waiting"]["forces"] == [_SPARE_WAITS]


def test_a_fork_never_drops_the_sessions_waiting_forces(session: _Session):
    session.request("pyrungForce", {"tag": "C2", "value": True})
    fork = session.runner.fork()

    fork.stop()
    fork.start()
    fork.reboot()

    assert fork._on_forces_cleared is None
    assert list(session.adapter._waiting.forces) == ["C2"]


def test_fork_at_keeps_the_waiting_forces_and_hands_the_runner_the_drop(session: _Session):
    for _ in range(3):
        session.request("pyrungStepScan")
    session.request("pyrungForce", {"tag": "C2", "value": True})
    old_runner = session.runner

    assert session.request("pyrungForkAt", {"scanId": 1})["success"] is True

    assert session.runner is not old_runner
    assert old_runner._on_forces_cleared is None
    assert list(session.adapter._waiting.forces) == ["C2"]
    session.runner.reboot()
    assert session.adapter._waiting.forces == {}


# ---------------------------------------------------------------------------
# Reload
# ---------------------------------------------------------------------------


def test_a_reload_that_reaches_the_address_applies_the_waiting_force(session: _Session):
    session.request("pyrungForce", {"tag": "C2", "value": True})
    session.script.write_text(_source(_START_RUNG, _SPARE_RUNG), encoding="utf-8")

    messages = session.send("evaluate", {"expression": "reload", "context": "repl"})

    (response,) = [m for m in messages if m.get("type") == "response"]
    assert "The waiting force on C2 now holds Spare." in response["body"]["result"]
    assert response["body"]["carried"] == [
        {
            "tag": "Spare",
            "kind": "force",
            "old": "C2",
            "new": "C2",
            "dropped": False,
            "value": True,
            "to": "Spare",
            "waited": True,
            "waiting": False,
        }
    ]
    frames = [m["body"] for m in messages if m.get("event") == "pyrungScanFrame"]
    assert frames[-1]["waiting"]["forces"] == []
    assert frames[-1]["trace"]["forces"] == {"Spare": True}
    _assert_waiting_is_unreached(session.adapter, frames[-1])
    assert dict(session.runner.forces) == {"Spare": True}


def test_a_reload_that_still_misses_the_address_reports_the_force_waiting(session: _Session):
    session.request("pyrungForce", {"tag": "C2", "value": True})

    response = session.say("reload")

    assert "The force on C2 still waits for a rung." in response["body"]["result"]
    (entry,) = response["body"]["carried"]
    assert (entry["to"], entry["waited"], entry["waiting"]) == ("Spare", True, True)
    assert list(session.adapter._waiting.forces) == ["C2"]


def test_a_reload_that_removes_a_forced_tags_rung_holds_the_force_waiting(session: _Session):
    session.request("pyrungForce", {"tag": "Start", "value": True})
    # A range into X reaches every tag that the TagMap puts in X, so the range goes too.
    no_rung_uses_x = _source().replace("pack_bits(x.select(3, 10), ds[1])", "out(c[9])")
    session.script.write_text(no_rung_uses_x, encoding="utf-8")

    frame = session.frame_after("evaluate", {"expression": "reload", "context": "repl"})

    assert frame["waiting"]["forces"] == [{"address": "X001", "tag": "Start", "value": True}]
    assert frame["trace"]["forces"] == {}


def test_a_waiting_force_loses_to_a_carried_force_on_the_same_tag(session: _Session):
    session.request("pyrungForce", {"tag": "Start", "value": True})
    session.request("pyrungForce", {"tag": "C2", "value": False})
    # Start moves to C2, so the waiting force on C2 would hold Start.
    swapped = _source(_START_RUNG).replace("start: x[1], spare: c[2]", "start: c[2], spare: x[1]")
    session.script.write_text(swapped, encoding="utf-8")

    response = session.say("reload")

    assert (
        "Dropped the waiting force on C2 because the force on Start keeps Start."
        in response["body"]["result"]
    )
    waited = [entry for entry in response["body"]["carried"] if entry["waited"]]
    assert waited == [
        {
            "tag": "Spare",
            "kind": "force",
            "old": "C2",
            "new": None,
            "dropped": True,
            "reason": "conflict",
            "value": False,
            "to": None,
            "waited": True,
            "waiting": False,
        }
    ]
    assert dict(session.runner.forces) == {"Start": True}
    assert session.adapter._waiting.forces == {}


def test_a_recording_names_a_waiting_force_by_its_address(session: _Session):
    session.say("record waits")
    session.request("pyrungForce", {"tag": "Spare", "value": True})

    stopped = session.say("record stop")

    assert "force C2 true" in stopped["body"]["result"].splitlines()


def test_a_recorded_waiting_force_replays_to_the_same_state(tmp_path: Path):
    for folder in ("recorded", "replayed"):
        (tmp_path / folder).mkdir()
    recorded = _Session(tmp_path / "recorded", _source(_START_RUNG))
    recorded.say("record waits")
    recorded.request("pyrungForce", {"tag": "Spare", "value": True})
    recorded.say("force C3 true")
    recorded.say("force Start true")
    recorded.say("step")
    recorded.say("record save")
    path = recorded.script.parent / "waits.rec"
    lines = set(path.read_text(encoding="utf-8").splitlines())
    assert {"force C2 true", "force C3 true", "force Start true"} <= lines

    replayed = _Session(tmp_path / "replayed", _source(_START_RUNG))
    result = replayed.say(f"replay {path}")

    assert result["success"] is True, result.get("message")
    assert replayed.runner.current_state.scan_id == recorded.runner.current_state.scan_id == 1
    assert dict(replayed.runner.forces) == dict(recorded.runner.forces) == {"Start": True}
    assert (
        replayed.adapter._waiting.forces_body()
        == recorded.adapter._waiting.forces_body()
        == [_SPARE_WAITS, {"address": "C3", "tag": "C3", "value": True}]
    )
    assert replayed.runner.current_state.tags["Motor"] is True


# ---------------------------------------------------------------------------
# A planned reload
# ---------------------------------------------------------------------------


def test_a_planned_reload_moves_a_waiting_force_to_a_tag_a_rung_uses(session: _Session):
    session.request("pyrungForce", {"tag": "Spare", "value": True})
    session.script.write_text(
        _source(_START_RUNG, "    with rung(spare2):\n        out(c[1])\n")
        .replace('spare = Bool("Spare")', 'spare = Bool("Spare")\nspare2 = Bool("Spare2")')
        .replace("spare: c[2]", "spare: c[2], spare2: c[5]"),
        encoding="utf-8",
    )

    sent = session.request("pyrungReload", {"forces": {"Spare": "Spare2"}})

    assert sent["success"] is True, sent.get("message")
    assert "The waiting force on C2 now holds Spare2." in sent["body"]["result"]
    (entry,) = [e for e in sent["body"]["carried"] if e["kind"] == "force"]
    assert (entry["tag"], entry["old"], entry["to"], entry["new"]) == (
        "Spare",
        "C2",
        "Spare2",
        "C5",
    )
    assert (entry["planned"], entry["waited"], entry["waiting"]) == (True, True, False)
    assert dict(session.runner.forces) == {"Spare2": True}
    assert session.adapter._waiting.forces == {}


def test_a_planned_reload_releases_a_waiting_force_named_by_its_address(session: _Session):
    session.request("pyrungForce", {"tag": "Spare", "value": True})

    sent = session.request("pyrungReload", {"forces": {"C2": None}})

    assert sent["success"] is True, sent.get("message")
    assert "Released the waiting force on C2." in sent["body"]["result"]
    (entry,) = [e for e in sent["body"]["carried"] if e["kind"] == "force"]
    assert (entry["planned"], entry["released"], entry["waited"], entry["waiting"]) == (
        True,
        True,
        True,
        False,
    )
    assert session.adapter._waiting.forces == {}
    assert dict(session.runner.forces) == {}


def test_a_plan_that_names_no_force_reports_it_not_forced(session: _Session):
    sent = session.request("pyrungReload", {"forces": {"Spare": "Spare"}})

    assert "The plan names a force on Spare, but Spare is not forced." in sent["body"]["result"]


# ---------------------------------------------------------------------------
# A program whose link the harness cannot run
# ---------------------------------------------------------------------------


def test_a_reload_to_a_program_with_a_bad_link_is_refused_with_its_code(session: _Session):
    session.request("pyrungForce", {"tag": "Spare", "value": True})
    bad_link = (
        _source(_START_RUNG, "    with rung(cmd == 1):\n        out(aux)\n")
        .replace("Bool, PLC", "Bool, Int, PLC")
        .replace(
            'motor = Bool("Motor")',
            'motor = Bool("Motor")\ncmd = Int("Cmd")\n'
            "from pyrung.core.physical import Physical\n"
            'aux = Bool("Aux", physical=Physical("Aux", on_delay="0ms"), link="Cmd:Bogus")',
        )
    )
    session.script.write_text(bad_link, encoding="utf-8")

    sent = session.say("reload")

    assert sent["success"] is False
    assert sent["message"].startswith("The program declares a link that pyrung cannot run.")
    assert sent["body"] == {"code": "bad link", "targets": ["Spare"]}
    assert session.adapter._waiting.forces_body() == [_SPARE_WAITS]
