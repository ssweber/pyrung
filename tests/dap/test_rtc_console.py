"""The console's ``rtc`` verb, and the PLC's clock in the state frames.

Each line goes through the adapter's ``evaluate`` request, as a client sends it.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.grammar import command_grammar
from pyrung.dap.live import send_command
from tests.dap.test_simulation import (
    _events,
    _flush,
    _launch,
    _request,
    _response,
    _shutdown,
    _wait_for,
)

_PROGRAM = """\
from pyrung.core import Bool, Int, PLC, Program, rung, copy, out, system

day = Int("Day")
hour = Int("Hour")
minute = Int("Minute")
sec = Int("Sec")
evening = Bool("Evening")

with Program(strict=False) as prog:
    with rung():
        copy(system.rtc.day, day)
        copy(system.rtc.hour, hour)
        copy(system.rtc.minute, minute)
        copy(system.rtc.second, sec)
    with rung(system.rtc.hour == 18):
        out(evening)

runner = PLC(prog, dt=0.010)
"""

_START = datetime(2026, 3, 5, 6, 30, 15, 250000)

#: Each form that sets the clock, and the clock that it leaves when typed at ``_START``.
_FORMS = [
    ("rtc 17:59:50", "2026-03-05T17:59:50"),
    ("rtc 17:59", "2026-03-05T17:59:00"),
    ("rtc 2026-12-31", "2026-12-31T06:30:15"),
    ("rtc 2026-12-31 23:59:50", "2026-12-31T23:59:50"),
    ("rtc 2026-12-31 23:59", "2026-12-31T23:59:00"),
]


class _Session:
    def __init__(self, folder: Path) -> None:
        folder.mkdir(exist_ok=True)
        self.adapter, self.out = _launch(folder, _PROGRAM)

    @property
    def runner(self) -> Any:
        assert self.adapter._runner is not None
        return self.adapter._runner

    @property
    def clock(self) -> datetime:
        return self.runner._rtc_at_sim_time(self.runner.current_state.timestamp)

    @property
    def tags(self) -> dict[str, Any]:
        return dict(self.runner.current_state.tags)

    def send(self, line: str) -> list[dict[str, Any]]:
        return _request(self.adapter, self.out, "evaluate", {"expression": line})

    def say(self, line: str) -> dict[str, Any]:
        """Return the body of the answer to *line*."""
        response = _response(self.send(line))
        assert response["success"], response.get("message")
        return response["body"]

    def request(self, command: str) -> list[dict[str, Any]]:
        return _request(self.adapter, self.out, command)

    def wait_for(self, event: str, predicate: Any = None) -> dict[str, Any]:
        return _wait_for(self.adapter, self.out, event, predicate)[0]


@pytest.fixture
def session(tmp_path: Path) -> Any:
    session = _Session(tmp_path / "session")
    session.runner.set_rtc(_START)
    yield session
    _shutdown(session.adapter, session.out)


def _answer(rtc: str) -> dict[str, Any]:
    return {
        "result": f"Clock: {rtc.replace('T', ' ')}",
        "variablesReference": 0,
        "rtc": rtc,
    }


# ---------------------------------------------------------------------------
# The forms
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["run", "stop"])
def test_rtc_alone_shows_the_clock_and_changes_nothing(session: _Session, mode: str):
    session.say(f"mode {mode}")
    messages = session.send("rtc")
    assert _response(messages)["body"] == _answer("2026-03-05T06:30:15")
    assert _events(messages, "pyrungScanFrame") == []
    assert session.clock == _START


@pytest.mark.parametrize("mode", ["run", "stop"])
@pytest.mark.parametrize(("line", "rtc"), _FORMS)
def test_each_form_sets_the_clock_and_sends_a_frame(
    session: _Session, mode: str, line: str, rtc: str
):
    session.say("step")
    session.runner.set_rtc(_START)
    session.say(f"mode {mode}")
    before = session.tags

    messages = session.send(line)

    assert _response(messages)["body"] == _answer(rtc)
    frames = _events(messages, "pyrungScanFrame")
    assert [(frame["rtc"], frame["mode"]) for frame in frames] == [(rtc, mode)]
    # The line writes no tag.  The next scan reads the new time.
    assert session.tags == before
    session.say("step")
    expected = datetime.fromisoformat(rtc)
    assert [session.tags[name] for name in ("Day", "Hour", "Minute", "Sec")] == [
        expected.day,
        expected.hour,
        expected.minute,
        expected.second,
    ]


def test_a_date_keeps_the_time_of_day_to_the_microsecond(session: _Session):
    session.say("rtc 2026-12-31")
    assert session.clock == _START.replace(month=12, day=31)


def test_a_time_starts_at_the_beginning_of_its_second(session: _Session):
    session.say("rtc 17:59:50")
    assert session.clock == datetime(2026, 3, 5, 17, 59, 50)


def test_setting_the_same_time_again_sends_a_frame_in_stop(session: _Session):
    session.say("mode stop")
    for _ in range(2):
        frames = _events(session.send("rtc 2026-12-31 23:59:50"), "pyrungScanFrame")
        assert [frame["rtc"] for frame in frames] == ["2026-12-31T23:59:50"]


def test_the_time_stays_after_stop_to_run(session: _Session):
    session.say("run 7")
    session.say("mode stop")
    session.say("rtc 2026-12-31 23:59:59")
    assert session.say("mode run")["mode"] == "run"
    assert session.say("rtc")["rtc"] == "2026-12-31T23:59:59"
    session.say("run 1 s")
    assert session.say("rtc")["rtc"] == "2027-01-01T00:00:00"


def test_a_rung_reads_the_new_hour_at_the_next_scan(session: _Session):
    session.say("step")
    assert session.tags["Evening"] is False
    session.say("rtc 18:00")
    assert session.tags["Evening"] is False
    session.say("step")
    assert session.tags["Evening"] is True


def test_a_clock_set_inside_a_scan_restarts_the_scan(session: _Session):
    session.request("next")
    session.request("next")
    assert session.adapter._scan_gen is not None
    session.say("rtc 18:00")
    assert session.adapter._scan_gen is None
    session.say("step")
    assert session.runner.current_state.scan_id == 1
    assert (session.tags["Hour"], session.tags["Evening"]) == (18, True)


@pytest.mark.parametrize(("line", "rtc"), _FORMS)
def test_each_form_works_while_continue_runs(session: _Session, line: str, rtc: str):
    session.adapter._speed = 1.0
    session.request("continue")
    session.wait_for("pyrungScanFrame", lambda body: body["running"])

    said = session.say(line)["rtc"]

    # Scans run on while the lines are sent, so the clock may have moved past the second.
    expected = datetime.fromisoformat(rtc)
    assert 0 <= (datetime.fromisoformat(said) - expected).total_seconds() < 30
    frame = session.wait_for("pyrungScanFrame", lambda body: body["rtc"] >= rtc)
    assert frame["running"] is True
    assert session.adapter._continue_thread is not None
    session.request("pause")
    session.wait_for("stopped")
    assert (session.tags["Day"], session.tags["Hour"]) == (expected.day, expected.hour)


# ---------------------------------------------------------------------------
# Refusals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "2026-02-30",
        "2026-02-30 12:00",
        "2026-13-01",
        "24:00",
        "17:60",
        "23:59:60",
        "17",
        "noon",
        "17:59:50 2026-12-31",
        "2026-12-31 23:59:50 now",
    ],
)
def test_a_refused_line_leaves_the_clock_alone(session: _Session, text: str):
    messages = session.send(f"rtc {text}")
    response = _response(messages)
    assert response["success"] is False
    assert response["message"] == (
        f"'{text}' is not a valid date or time. Usage: rtc [YYYY-MM-DD] [HH:MM[:SS]], such as "
        "rtc 2026-12-31, rtc 17:59 or rtc 2026-12-31 23:59:50"
    )
    assert _events(messages, "pyrungScanFrame") == []
    assert session.clock == _START


# ---------------------------------------------------------------------------
# State frames
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["run", "stop"])
def test_the_first_frame_after_a_launch_has_the_clock(tmp_path: Path, mode: str):
    adapter, out = _launch(tmp_path, _PROGRAM, configure=False, startMode=mode)
    assert adapter._runner is not None
    adapter._runner.set_rtc(_START)
    messages = _request(adapter, out, "configurationDone") + _flush(adapter, out)
    frames = _events(messages, "pyrungScanFrame")
    assert frames[0]["rtc"] == "2026-03-05T06:30:15"
    assert frames[0]["mode"] == mode
    _shutdown(adapter, out)


def test_the_clock_in_the_frames_moves_with_the_scans(session: _Session):
    session.say("rtc 23:59:59")
    frames = _events(session.send("run 1 s"), "pyrungScanFrame")
    assert frames[-1]["rtc"] == "2026-03-06T00:00:00"


def test_a_clock_that_runs_past_the_year_9999_keeps_the_session(tmp_path: Path):
    source = _PROGRAM.replace("system.rtc.hour == 18", "evening")
    for name in ("day", "hour", "minute", "second"):
        source = source.replace(f"system.rtc.{name}", "1")
    adapter, out = _launch(tmp_path, source)
    refused = _response(_request(adapter, out, "evaluate", {"expression": "rtc 9999-12-31"}))
    assert (refused["success"], refused["message"]) == (False, "rtc cannot set the year 9999")
    # A program can still get there with set_rtc().
    assert adapter._runner is not None
    adapter._runner.set_rtc(datetime(9999, 12, 31, 23, 59, 59))
    messages = _request(adapter, out, "evaluate", {"expression": "run 2 s"})
    assert _response(messages)["success"], messages
    assert _events(messages, "pyrungScanFrame")[-1]["rtc"] == "9999-12-31T23:59:59"
    said = _response(_request(adapter, out, "evaluate", {"expression": "rtc 2026-12-31 08:00"}))
    assert said["body"] == _answer("2026-12-31T08:00:00")
    _shutdown(adapter, out)


def test_an_rtc_line_from_pyrung_live_sends_a_frame(tmp_path: Path):
    adapter, out = _launch(tmp_path, _PROGRAM, session="rtc-live", startMode="stop")
    assert adapter._runner is not None
    adapter._runner.set_rtc(_START)
    assert send_command("rtc-live", "rtc 17:59") == (True, "Clock: 2026-03-05 17:59:00")
    frame, _seen = _wait_for(
        adapter, out, "pyrungScanFrame", lambda body: body["source"]["origin"] == "live"
    )
    assert (frame["rtc"], frame["mode"]) == ("2026-03-05T17:59:00", "stop")
    _shutdown(adapter, out)


# ---------------------------------------------------------------------------
# Recordings
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("line", [line for line, _rtc in _FORMS])
def test_a_recorded_rtc_line_replays_with_the_same_tags(
    session: _Session, tmp_path: Path, line: str
):
    def scans(played: _Session) -> list[dict[str, Any]]:
        last = played.runner.current_state.scan_id
        return [
            {
                name: played.runner.history.at(scan).tags[name]
                for name in ("Day", "Hour", "Minute", "Sec", "Evening")
            }
            for scan in range(1, last + 1)
        ]

    session.say("record clock")
    for typed in ("run 100", line, "run 1100", "mode stop", "rtc 18:00", "rtc", "mode run"):
        session.say(typed)
    session.say("run 20")
    session.say("record save")
    path = tmp_path / "session" / "clock.rec"
    commands = [text for text in path.read_text(encoding="utf-8").splitlines() if text[:1] != "#"]
    assert commands[2:] == [
        "run 100",
        line,
        "run 1100",
        "mode stop",
        "rtc 18:00",
        "rtc",
        "mode run",
        "run 20",
    ]

    # The replay launches with today's clock, so a line that sets one part needs the
    # recorded clock for the other.
    replayed = _Session(tmp_path / "replayed")
    replayed.say(f"replay {path}")
    assert replayed.clock == session.clock
    assert scans(replayed) == scans(session)
    assert session.tags["Evening"] is True
    _shutdown(replayed.adapter, replayed.out)


# ---------------------------------------------------------------------------
# Autocomplete
# ---------------------------------------------------------------------------


def test_the_grammar_offers_no_literal_word():
    grammar = command_grammar()["rtc"]
    assert grammar.group == "execution"
    assert [(slot.kind, slot.label, slot.required, slot.choices) for slot in grammar.slots] == [
        ("text", "YYYY-MM-DD", False, ()),
        ("text", "HH:MM[:SS]", False, ()),
    ]
