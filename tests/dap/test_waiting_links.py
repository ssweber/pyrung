"""A bench link with an end that no rung uses waits, and a reload that reaches it applies it.

The program maps Spare to C2, and no rung uses Spare.  ``pack_bits`` reads X003..X010,
so a rung reaches X005 through the range.  Motor is the enable that a rung writes.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.adapter import DAPAdapter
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


def _declared_source(*rungs: str) -> str:
    """Return the program with a link from Motor to Spare that it declares itself."""
    return _source(*rungs).replace(
        'spare = Bool("Spare")',
        "from pyrung.core.physical import Physical\n"
        'spare = Bool("Spare", physical=Physical("Spare", on_delay="0ms"), link="Motor")',
    )


def _drain(stream: io.BytesIO) -> list[dict[str, Any]]:
    reader = io.BytesIO(stream.getvalue())
    messages: list[dict[str, Any]] = []
    while (message := read_message(reader)) is not None:
        messages.append(message)
    stream.seek(0)
    stream.truncate(0)
    return messages


class _Session:
    def __init__(self, tmp_path: Path, source: str) -> None:
        self.out = io.BytesIO()
        self.adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=self.out)
        self.script = tmp_path / "logic.py"
        self.launch(source)

    def launch(self, source: str) -> None:
        self.script.write_text(source, encoding="utf-8")
        launched = self.request("launch", {"program": str(self.script)})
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

    def ok(self, command: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self.request(command, arguments)
        assert response["success"] is True, response.get("message")
        return response.get("body") or {}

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

    def rows(self) -> list[dict[str, Any]]:
        return self.ok("pyrungListLinks")["links"]

    def waiting_rows(self) -> list[dict[str, Any]]:
        return [row for row in self.rows() if row["waiting"]]

    @property
    def runner(self) -> Any:
        return self.adapter._runner


def _console_body(response: dict[str, Any]) -> dict[str, Any]:
    """Return the fields that a console verb adds to the ``evaluate`` response body."""
    assert response["success"] is True, response.get("message")
    return {k: v for k, v in response["body"].items() if k not in ("result", "variablesReference")}


def _assert_waiting_is_unreached(adapter: DAPAdapter, frame: dict[str, Any]) -> None:
    """Check that each waiting link of the frame has an end that no rung reaches."""
    assert set(frame["waiting"]) == {"forces", "links"}
    for entry in frame["waiting"]["links"]:
        assert set(entry) == {"feedback", "address", "end"}
        assert entry["end"] in ("feedback", "enable", "both")
        if entry["end"] != "enable" and entry["feedback"] != entry["address"]:
            assert not is_reached(adapter._runner, entry["feedback"])
        assert entry["feedback"] not in adapter._bench_links


_SPARE_WAITS = {"feedback": "Spare", "address": "C2", "end": "feedback"}
_LINK_SPARE = {"feedback": "C2", "enable": "Motor", "onDelay": "0ms"}
_SPARE_WAITS_TEXT = (
    "No rung uses Spare (C2), so the bench link on Spare waits for a rung. "
    "It applies at the first reload where rungs use both of its ends."
)


@pytest.fixture
def session(tmp_path: Path) -> _Session:
    return _Session(tmp_path, _source(_START_RUNG))


# ---------------------------------------------------------------------------
# A link with an end that no rung uses
# ---------------------------------------------------------------------------


def test_a_link_whose_feedback_no_rung_uses_waits(session: _Session):
    body = session.ok("pyrungLink", _LINK_SPARE)

    assert body == {
        "text": _SPARE_WAITS_TEXT,
        "command": "link C2 Y001 on_delay=0ms",
        "waiting": True,
        "code": "unreached",
        "end": "feedback",
        "address": "C2",
    }
    assert session.adapter._bench_links == {}
    assert session.adapter._waiting.links_body() == [_SPARE_WAITS]


def test_a_link_whose_enable_no_rung_uses_waits(session: _Session):
    body = session.ok("pyrungLink", {"feedback": "X005", "enable": "C2", "onDelay": "0ms"})

    assert (body["waiting"], body["end"], body["address"]) == (True, "enable", "X005")
    assert body["command"] == "link X005 C2 on_delay=0ms"
    assert session.adapter._waiting.links_body() == [
        {"feedback": "X005", "address": "X005", "end": "enable"}
    ]


def test_a_link_with_both_ends_unused_waits_on_both(session: _Session):
    body = session.ok("pyrungLink", {"feedback": "C3", "enable": "C2", "onDelay": "0ms"})

    assert (body["waiting"], body["end"], body["address"]) == (True, "both", "C3")
    assert session.adapter._waiting.links_body() == [
        {"feedback": "C3", "address": "C3", "end": "both"}
    ]


def test_a_typo_is_refused_and_never_waits(session: _Session):
    sent = session.request("pyrungLink", {"feedback": "Spare", "enable": "Motr", "onDelay": "0ms"})

    assert sent["success"] is False
    assert sent["body"] == {"code": "unknown", "targets": ["Motr"]}
    assert session.adapter._waiting.links == {}


def test_a_link_that_could_never_run_is_refused_while_its_enable_waits(session: _Session):
    # A rung writes Motor, so no link may drive it.
    sent = session.request("pyrungLink", {"feedback": "Motor", "enable": "C2", "onDelay": "0ms"})

    assert sent["success"] is False
    assert sent["message"].startswith("cannot link Motor: Motor is written by the program")
    assert sent["body"] == {"code": "invalid", "targets": ["Motor"]}
    assert session.adapter._waiting.links == {}


def test_a_trigger_the_enable_cannot_hold_has_the_code_bad_value(session: _Session):
    # Start has no choices, so it has no label "Open".
    sent = session.request(
        "pyrungLink", {"feedback": "X005", "enable": "Start:Open", "onDelay": "0ms"}
    )

    assert sent["success"] is False
    assert sent["body"] == {"code": "bad value", "targets": ["X005"]}


def test_a_read_only_feedback_has_the_code_read_only(tmp_path: Path):
    source = _source(_START_RUNG, "    with rung(lock):\n        out(c[3])\n").replace(
        'motor = Bool("Motor")', 'motor = Bool("Motor")\nlock = Bool("Lock", readonly=True)'
    )
    session = _Session(tmp_path, source)

    sent = session.request("pyrungLink", {"feedback": "Lock", "enable": "Start", "onDelay": "0ms"})

    assert sent["success"] is False
    assert sent["message"] == "cannot link Lock: Lock is readonly"
    assert sent["body"] == {"code": "read only", "targets": ["Lock"]}


def test_a_slot_a_range_reaches_takes_the_link_at_once(session: _Session):
    body = session.ok("pyrungLink", {"feedback": "X005", "enable": "Motor", "onDelay": "0ms"})

    assert body == {
        "text": "Linked Motor -> X005 on the bench",
        "command": "link X005 Motor on_delay=0ms",
        "waiting": False,
    }
    assert list(session.adapter._bench_links) == ["X005"]
    assert session.adapter._waiting.links == {}

    session.say("patch Start true")
    session.say("step 2")
    assert session.runner.current_state.tags["X005"] is True


def test_a_slot_a_range_reaches_can_enable_a_link(session: _Session):
    body = session.ok("pyrungLink", {"feedback": "X006", "enable": "X005", "onDelay": "0ms"})

    assert body["waiting"] is False
    assert list(session.adapter._bench_links) == ["X006"]


def test_the_console_link_reports_what_the_request_reports(tmp_path: Path):
    (tmp_path / "console").mkdir()
    (tmp_path / "requests").mkdir()
    console = _Session(tmp_path / "console", _source(_START_RUNG))
    requests = _Session(tmp_path / "requests", _source(_START_RUNG))

    said = console.say("link C2 Motor on_delay=0ms")
    sent = requests.ok("pyrungLink", _LINK_SPARE)

    assert said["body"]["result"] == _SPARE_WAITS_TEXT
    assert _console_body(said) == sent
    assert console.adapter._waiting.links_body() == requests.adapter._waiting.links_body()

    refused = console.say("link Spare Motr on_delay=0ms")
    assert refused["success"] is False
    assert refused["body"] == {"code": "unknown", "targets": ["Motr"]}


def test_a_new_link_on_the_same_feedback_replaces_the_waiting_one(session: _Session):
    session.ok("pyrungLink", _LINK_SPARE)
    session.ok("pyrungLink", {"feedback": "Spare", "enable": "C3", "onDelay": "0ms"})

    assert session.adapter._waiting.links_body() == [
        {"feedback": "Spare", "address": "C2", "end": "both"}
    ]


# ---------------------------------------------------------------------------
# Frames and listings
# ---------------------------------------------------------------------------


def test_every_frame_lists_the_waiting_links(session: _Session):
    frame = session.frame_after("pyrungStepScan")
    assert frame["waiting"]["links"] == []

    session.ok("pyrungLink", _LINK_SPARE)
    frame = session.frame_after("pyrungStepScan")
    assert frame["waiting"]["links"] == [_SPARE_WAITS]

    session.ok("pyrungUnlink", {"feedback": "Spare"})
    frame = session.frame_after("pyrungStepScan")
    assert frame["waiting"]["links"] == []


def test_the_link_list_shows_a_waiting_link_as_a_row(session: _Session):
    session.ok("pyrungLink", _LINK_SPARE)

    assert session.waiting_rows() == [
        {
            "feedback": "Spare",
            "source": "bench",
            "cut": False,
            # A waiting link names each end by its address.
            "enable": "Y001",
            "trigger": None,
            "kind": "delay",
            "onDelay": "0ms",
            "offDelay": None,
            "flasherOn": None,
            "flasherOff": None,
            "timed": None,
            "maintained": False,
            "toggle": False,
            "rampOn": None,
            "rampOff": None,
            "approachTo": None,
            "approachRate": None,
            "keys": "on_delay=0ms",
            "physical": "Spare",
            "system": None,
            "enabled": True,
            "active": False,
            "pending": False,
            "waiting": True,
            "end": "feedback",
            "address": "C2",
        }
    ]
    listing = session.say("links")["body"]["result"]
    assert "  bench    Y001 -> Spare  on_delay=0ms (waits for a rung: feedback)" in listing


# ---------------------------------------------------------------------------
# unlink, restore and links enable|disable
# ---------------------------------------------------------------------------


def test_unlink_and_restore_remove_a_waiting_link(session: _Session):
    session.ok("pyrungLink", _LINK_SPARE)
    body = session.ok("pyrungUnlink", {"feedback": "C2"})
    assert body == {"text": "Removed the waiting bench link on Spare", "waiting": False}
    assert session.adapter._waiting.links == {}

    session.ok("pyrungLink", _LINK_SPARE)
    body = session.ok("pyrungRestoreLink", {"feedback": "Spare"})
    assert body == {"text": "Removed the waiting bench link on Spare"}
    assert session.adapter._waiting.links == {}


def test_unlink_on_a_feedback_no_rung_uses_waits_as_a_cut(session: _Session):
    body = session.ok("pyrungUnlink", {"feedback": "Spare"})

    assert body == {
        "text": (
            "No rung uses Spare (C2), so the bench cut on Spare waits for a rung. "
            "It applies at the first reload where rungs use C2."
        ),
        "waiting": True,
        "code": "unreached",
        "end": "feedback",
        "address": "C2",
    }
    (row,) = session.waiting_rows()
    assert (row["feedback"], row["cut"], row["end"]) == ("Spare", True, "feedback")
    assert session.say("unlink Spare")["body"]["waiting"] is True
    assert len(session.adapter._waiting.links) == 1


def test_links_enable_and_disable_reach_a_waiting_link(session: _Session):
    session.ok("pyrungLink", _LINK_SPARE)

    assert session.say("links disable Spare")["success"] is True
    assert session.waiting_rows()[0]["enabled"] is False

    body = session.ok("pyrungSetLinks", {"enabled": {"C2": True}})
    assert [row["enabled"] for row in body["links"] if row["waiting"]] == [True]


def test_a_disabled_waiting_link_applies_disabled(session: _Session):
    session.ok("pyrungLink", _LINK_SPARE)
    session.say("links disable Spare")
    session.script.write_text(_source(_START_RUNG, _SPARE_RUNG), encoding="utf-8")

    assert session.say("reload")["success"] is True

    assert session.adapter._bench_links["Spare"].enabled is False
    assert session.adapter._waiting.links == {}


# ---------------------------------------------------------------------------
# Mode changes, forks and launch
# ---------------------------------------------------------------------------


def test_stop_to_run_keeps_waiting_links(session: _Session):
    session.ok("pyrungLink", _LINK_SPARE)
    session.request("pyrungSetMode", {"mode": "stop"})

    frame = session.frame_after("pyrungSetMode", {"mode": "run"})

    assert frame["waiting"]["links"] == [_SPARE_WAITS]


def test_fork_at_keeps_the_waiting_links(session: _Session):
    for _ in range(3):
        session.request("pyrungStepScan")
    session.ok("pyrungLink", _LINK_SPARE)

    assert session.request("pyrungForkAt", {"scanId": 1})["success"] is True

    assert session.adapter._waiting.links_body() == [_SPARE_WAITS]


def test_a_launch_whose_program_reaches_the_ends_applies_the_waiting_link(session: _Session):
    session.ok("pyrungLink", _LINK_SPARE)

    session.launch(_source(_START_RUNG, _SPARE_RUNG))

    assert session.adapter._waiting.links == {}
    coupling = session.adapter._bench_links["Spare"].coupling
    assert coupling is not None
    assert (coupling.fb_name, coupling.en_name) == ("Spare", "Motor")


# ---------------------------------------------------------------------------
# Reload
# ---------------------------------------------------------------------------


def test_a_reload_that_reaches_both_ends_applies_the_waiting_link(session: _Session):
    session.ok("pyrungLink", _LINK_SPARE)
    session.script.write_text(_source(_START_RUNG, _SPARE_RUNG), encoding="utf-8")

    messages = session.send("evaluate", {"expression": "reload", "context": "repl"})

    (response,) = [m for m in messages if m.get("type") == "response"]
    assert "The waiting bench change on C2 now runs on Spare." in response["body"]["result"]
    assert response["body"]["carried"] == [
        {
            "tag": "Spare",
            "kind": "link",
            "feedback": "Spare",
            "old": "C2",
            "new": "C2",
            "to": "Spare",
            "dropped": False,
            "enabled": True,
            "waited": True,
            "waiting": False,
        }
    ]
    frames = [m["body"] for m in messages if m.get("event") == "pyrungScanFrame"]
    assert frames[-1]["waiting"]["links"] == []
    assert list(session.adapter._bench_links) == ["Spare"]

    session.say("patch Start true")
    session.say("step 2")
    assert session.runner.current_state.tags["Spare"] is True


def test_a_reload_that_still_misses_an_end_keeps_the_link_waiting(session: _Session):
    session.ok("pyrungLink", _LINK_SPARE)

    response = session.say("reload")

    assert "The bench change on Spare still waits for a rung." in response["body"]["result"]
    (entry,) = response["body"]["carried"]
    assert (entry["to"], entry["waited"], entry["waiting"], entry["end"]) == (
        "Spare",
        True,
        True,
        "feedback",
    )
    assert session.adapter._waiting.links_body() == [_SPARE_WAITS]


def test_a_reload_that_removes_a_bench_links_rung_holds_the_link_waiting(tmp_path: Path):
    session = _Session(tmp_path, _source(_START_RUNG, _SPARE_RUNG))
    assert session.ok("pyrungLink", _LINK_SPARE)["waiting"] is False
    session.script.write_text(_source(_START_RUNG), encoding="utf-8")

    messages = session.send("evaluate", {"expression": "reload", "context": "repl"})

    (response,) = [m for m in messages if m.get("type") == "response"]
    text = response["body"]["result"]
    assert "No rung uses Spare (C2), so the bench link on Spare waits for a rung." in text
    (entry,) = response["body"]["carried"]
    assert (entry["feedback"], entry["dropped"], entry["waited"], entry["waiting"]) == (
        "Spare",
        False,
        False,
        True,
    )
    assert (entry["to"], entry["new"], entry["end"]) == ("Spare", "C2", "feedback")
    frames = [m["body"] for m in messages if m.get("event") == "pyrungScanFrame"]
    assert frames[-1]["waiting"]["links"] == [_SPARE_WAITS]
    assert session.adapter._bench_links == {}

    # The link applies again once a rung uses Spare.
    session.script.write_text(_source(_START_RUNG, _SPARE_RUNG), encoding="utf-8")
    assert session.say("reload")["success"] is True
    assert list(session.adapter._bench_links) == ["Spare"]
    assert session.adapter._waiting.links == {}


def test_a_waiting_cut_the_program_does_not_link_drops_as_unlinked(session: _Session):
    session.ok("pyrungUnlink", {"feedback": "Spare"})
    session.script.write_text(_source(_START_RUNG, _SPARE_RUNG), encoding="utf-8")

    response = session.say("reload")

    (entry,) = response["body"]["carried"]
    assert (entry["kind"], entry["dropped"], entry["reason"], entry["waited"]) == (
        "cut",
        True,
        "unlinked",
        True,
    )
    assert session.adapter._bench_links == {}
    assert session.adapter._waiting.links == {}


def test_a_waiting_cut_applies_to_a_link_the_program_declares(session: _Session):
    session.ok("pyrungUnlink", {"feedback": "Spare"})
    session.script.write_text(_declared_source(_START_RUNG, _SPARE_RUNG), encoding="utf-8")

    assert session.say("reload")["success"] is True

    assert session.adapter._bench_links["Spare"].coupling is None
    assert session.adapter._waiting.links == {}


def test_a_planned_reload_moves_a_waiting_link_to_ends_a_rung_uses(session: _Session):
    session.ok("pyrungLink", _LINK_SPARE)
    session.script.write_text(_source(_START_RUNG), encoding="utf-8")

    sent = session.request("pyrungReload", {"links": {"C2": {"fb": "X005", "en": "Motor"}}})

    assert sent["success"] is True, sent.get("message")
    (entry,) = [e for e in sent["body"]["carried"] if e["kind"] == "link"]
    assert (entry["tag"], entry["to"], entry["planned"], entry["waited"], entry["waiting"]) == (
        "C2",
        "X005",
        True,
        True,
        False,
    )
    assert "The waiting bench link on Spare now runs on X005." in sent["body"]["result"]
    assert list(session.adapter._bench_links) == ["X005"]
    assert session.adapter._waiting.links == {}


def test_a_planned_reload_removes_a_waiting_link(session: _Session):
    session.ok("pyrungLink", _LINK_SPARE)

    sent = session.request("pyrungReload", {"links": {"Spare": None}})

    assert sent["success"] is True, sent.get("message")
    (entry,) = [e for e in sent["body"]["carried"] if e["kind"] == "link"]
    assert (entry["released"], entry["waited"], entry["waiting"]) == (True, True, False)
    assert "Removed the bench link on Spare." in sent["body"]["result"]
    assert session.adapter._waiting.links == {}


# ---------------------------------------------------------------------------
# Triggers, and tags that no rung uses yet
# ---------------------------------------------------------------------------

_CHOICES_SOURCE = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Int, PLC, Program, rung, out, copy

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

start = Bool("Start")
spare = Bool("Spare")
motor = Bool("Motor")
mode = Int("Mode", choices={0: "Off", 1: "Run"})
level = Int("Level", choices={0: "Low", 1: "High"})

with Program(strict=False) as prog:
    with rung(start):
        out(motor)
        copy(1, mode)

mapping = TagMap({start: x[1], spare: c[2], motor: y[1], mode: ds[5], level: ds[6]})
runner = PLC(prog, dt=0.010)
"""


@pytest.fixture
def choices(tmp_path: Path) -> _Session:
    """A session where a rung uses Mode, and no rung uses Spare or Level."""
    return _Session(tmp_path, _CHOICES_SOURCE)


def test_a_label_on_an_enable_a_rung_uses_waits_as_its_value(choices: _Session):
    body = choices.ok("pyrungLink", {"feedback": "Spare", "enable": "Mode:Run", "onDelay": "0ms"})

    assert body["command"] == "link C2 DS5:1 on_delay=0ms"
    (row,) = choices.waiting_rows()
    assert (row["enable"], row["trigger"]) == ("DS5", 1)


def test_a_label_on_an_enable_that_waits_stays_text(choices: _Session):
    body = choices.ok("pyrungLink", {"feedback": "Spare", "enable": "Level:High", "onDelay": "0ms"})

    assert body["command"] == "link C2 DS6:High on_delay=0ms"
    (row,) = choices.waiting_rows()
    assert (row["enable"], row["trigger"], row["end"]) == ("DS6", "High", "both")


@pytest.mark.parametrize(
    ("feedback", "enable", "keys", "code", "message"),
    [
        (
            "Spare",
            "Start",
            {"rampOn": "0.5"},
            "invalid",
            "cannot link Spare: Spare is bool; ramp and approach drive a number",
        ),
        ("Spare", "Level:Bogus", {"onDelay": "0ms"}, "bad value", None),
        ("Spare", "~Level", {"onDelay": "0ms"}, "bad value", None),
    ],
)
def test_a_tag_no_rung_uses_is_still_checked_at_once(
    choices: _Session,
    feedback: str,
    enable: str,
    keys: dict[str, str],
    code: str,
    message: str | None,
):
    sent = choices.request("pyrungLink", {"feedback": feedback, "enable": enable, **keys})

    assert sent["success"] is False
    assert sent["body"] == {"code": code, "targets": [feedback]}
    if message is not None:
        assert sent["message"] == message
    assert choices.adapter._waiting.links == {}


def test_every_link_row_has_an_address_and_an_end(tmp_path: Path):
    session = _Session(tmp_path, _declared_source(_START_RUNG, _SPARE_RUNG))
    session.say("link X005 Motor on_delay=0ms")
    session.say("unlink C4")
    session.say("link C3 Motor on_delay=0ms")

    places = {
        (row["source"], row["feedback"], row["address"], row["end"]) for row in session.rows()
    }

    assert places == {
        ("project", "Spare", "C2", None),
        ("bench", "X005", "X005", None),
        ("bench", "C3", "C3", "feedback"),
        ("bench", "C4", "C4", "feedback"),
    }


# ---------------------------------------------------------------------------
# Two links that end on one feedback after a reload
# ---------------------------------------------------------------------------

_CLASH_SOURCE = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, PLC, Program, rung, out

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

start = Bool("Start")
spare = Bool("Spare")
motor = Bool("Motor")
pump = Bool("Pump")
drive = Bool("Drive")

with Program(strict=False) as prog:
{rungs}
mapping = TagMap({{{mapping}}})
runner = PLC(prog, dt=0.010)
"""
_START_OUT_C5 = "    with rung(start):\n        out(c[5])\n"
_START_OUT_DRIVE = "    with rung(start):\n        out(drive)\n"


def _clash_source(mapping: str, *rungs: str) -> str:
    return _CLASH_SOURCE.format(rungs="".join(rungs), mapping=mapping)


def _reload_to(session: _Session, source: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Reload *source* and return the response and the last state frame."""
    session.script.write_text(source, encoding="utf-8")
    messages = session.send("evaluate", {"expression": "reload", "context": "repl"})
    (response,) = [m for m in messages if m.get("type") == "response"]
    assert response["success"] is True, response.get("message")
    frames = [m["body"] for m in messages if m.get("event") == "pyrungScanFrame"]
    _assert_waiting_is_unreached(session.adapter, frames[-1])
    return response, frames[-1]


def _assert_one_entry_per_feedback(session: _Session) -> None:
    feedbacks = [row["feedback"] for row in session.rows() if row["source"] == "bench"]
    assert len(feedbacks) == len(set(feedbacks)), feedbacks


def test_the_reviewers_probe_keeps_the_running_link_and_drops_the_waiting_one(tmp_path: Path):
    before = "start: x[1], spare: c[2], motor: y[1], pump: c[7]"
    session = _Session(tmp_path, _clash_source(before, _START_RUNG, _SPARE_RUNG))
    session.say("link Spare Motor on_delay=0ms")
    session.say("link Pump C9 on_delay=0ms")
    assert list(session.adapter._bench_links) == ["Spare"]
    assert session.adapter._waiting.links_body() == [
        {"feedback": "Pump", "address": "C7", "end": "both"}
    ]

    after = "start: x[1], spare: c[7], motor: y[1], pump: c[8]"
    response, frame = _reload_to(session, _clash_source(after, _START_RUNG, _SPARE_RUNG))

    assert list(session.adapter._bench_links) == ["Spare"]
    assert frame["waiting"]["links"] == []
    pump = next(e for e in response["body"]["carried"] if e["tag"] == "Pump")
    assert (pump["dropped"], pump["reason"]) == (True, "conflict")
    assert (
        "Dropped the waiting bench change on Pump: the bench link on Spare already runs on C7."
        in response["body"]["result"]
    )
    _assert_one_entry_per_feedback(session)


def test_a_running_link_keeps_its_feedback_from_a_link_that_would_wait_there(tmp_path: Path):
    # Case a: the waiting link at C7 would wait for its enable on Spare's new address.
    before = "start: x[1], spare: c[2], motor: y[1]"
    session = _Session(tmp_path, _clash_source(before, _START_RUNG, _SPARE_RUNG))
    session.say("link Spare Motor on_delay=0ms")
    session.say("link C7 C9 on_delay=0ms")

    after = "start: x[1], spare: c[7], motor: y[1]"
    _reload_to(session, _clash_source(after, _START_RUNG, _SPARE_RUNG))

    assert session.adapter._bench_links["Spare"].coupling.en_name == "Motor"
    assert session.adapter._waiting.links == {}
    _assert_one_entry_per_feedback(session)


def test_a_link_that_starts_to_wait_keeps_its_feedback_from_one_that_would_apply(
    tmp_path: Path,
):
    # Case b: no rung uses Motor after the reload, so the bench link on Spare waits at C7.
    # The waiting link on C7 would apply to Spare there.
    before = "start: x[1], spare: c[2], motor: y[1], pump: c[7]"
    session = _Session(tmp_path, _clash_source(before, _START_RUNG, _SPARE_RUNG))
    session.say("link Spare Motor on_delay=0ms")
    session.say("link Pump Start on_delay=0ms")

    after = "start: x[1], spare: c[7], motor: y[1]"
    response, frame = _reload_to(session, _clash_source(after, _START_OUT_C5, _SPARE_RUNG))

    assert session.adapter._bench_links == {}
    (entry,) = session.adapter._waiting.links.values()
    assert (entry.feedback, entry.enable, entry.end) == ("Spare", "Y001", "enable")
    assert frame["waiting"]["links"] == [{"feedback": "Spare", "address": "C7", "end": "enable"}]
    pump = next(e for e in response["body"]["carried"] if e["tag"] == "Pump")
    assert (pump["dropped"], pump["reason"]) == (True, "conflict")
    _assert_one_entry_per_feedback(session)


def test_a_link_that_applies_keeps_its_feedback_from_one_that_would_wait_there(
    tmp_path: Path,
):
    # Case c: Y001 is Drive after the reload, so the bench link on Spare applies with
    # Drive as its enable.  The waiting link on C9 would still wait there for C11.
    before = "start: x[1], spare: c[2], motor: y[1]"
    session = _Session(tmp_path, _clash_source(before, _START_RUNG, _SPARE_RUNG))
    session.say("link Spare Motor on_delay=0ms")
    session.say("link C9 C11 on_delay=0ms")

    after = "start: x[1], spare: c[9], drive: y[1]"
    response, _frame = _reload_to(session, _clash_source(after, _START_OUT_DRIVE, _SPARE_RUNG))

    assert session.adapter._bench_links["Spare"].coupling.en_name == "Drive"
    assert session.adapter._waiting.links == {}
    dropped = next(e for e in response["body"]["carried"] if e["tag"] == "C9")
    assert (dropped["dropped"], dropped["reason"]) == (True, "conflict")
    _assert_one_entry_per_feedback(session)


# ---------------------------------------------------------------------------
# Recording and replay
# ---------------------------------------------------------------------------


def test_a_recorded_waiting_link_replays_to_the_same_state(tmp_path: Path):
    for folder in ("recorded", "replayed"):
        (tmp_path / folder).mkdir()
    recorded = _Session(tmp_path / "recorded", _source(_START_RUNG))
    recorded.say("record waits")
    recorded.ok("pyrungLink", {"feedback": "Spare", "enable": "Motor", "onDelay": "0ms"})
    recorded.ok("pyrungUnlink", {"feedback": "C3"})
    recorded.say("link X005 Motor on_delay=0ms")
    recorded.say("links disable Spare")
    recorded.say("record save")
    path = recorded.script.parent / "waits.rec"
    lines = set(path.read_text(encoding="utf-8").splitlines())
    assert {"link C2 Y001 on_delay=0ms", "unlink C3", "link X005 Motor on_delay=0ms"} <= lines

    replayed = _Session(tmp_path / "replayed", _source(_START_RUNG))
    # The recording began with no harness, so the link lines replay only with this one.
    result = replayed.say(f"replay {path} --harness current")

    assert result["success"] is True, result.get("message")
    assert (
        replayed.adapter._waiting.links_body()
        == recorded.adapter._waiting.links_body()
        == [_SPARE_WAITS, {"feedback": "C3", "address": "C3", "end": "feedback"}]
    )
    assert replayed.adapter._waiting.links == recorded.adapter._waiting.links
    assert list(replayed.adapter._bench_links) == list(recorded.adapter._bench_links) == ["X005"]


def test_a_replay_starts_with_no_waiting_forces_or_links(session: _Session):
    session.say("record empty")
    session.say("record save")
    path = session.script.parent / "empty.rec"
    session.say("force C3 true")
    session.ok("pyrungLink", _LINK_SPARE)
    assert session.adapter._waiting.forces and session.adapter._waiting.links

    result = session.say(f"replay {path} --harness current")

    assert result["success"] is True, result.get("message")
    assert session.adapter._waiting.body() == {"forces": [], "links": []}
