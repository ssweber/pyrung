"""Every console verb that names a tag reads a name in quotes, such as ``"Start PB"``.

A recording writes a tag name that holds a space in quotes, so its replay runs the same
commands.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.console import name_words, quote_name, unquote_name
from pyrung.dap.expressions import Compare, Literal, TagRef, parse
from pyrung.dap.modbus import SessionDataProvider
from tests.dap.test_recording_waits import (
    _assert_same_scans,
    _commands,
    _record_and_replay,
    _Session,
)

_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Int, PLC, Program, rung, out, copy
from pyrung.core.physical import Physical

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

start = Bool("Start PB")
motor = Bool("Motor Run")
aux = Bool(
    "Motor Aux", physical=Physical("Motor Aux", on_delay="20ms", off_delay="10ms"), link="Motor Run"
)
running = Bool("Running")
speed = Int("Line Speed")
seen = Int("Seen")

with Program(strict=False) as prog:
    with rung(start):
        out(motor)
    with rung(aux):
        out(running)
    with rung():
        copy(speed, seen)

mapping = TagMap(
    {start: c[1], motor: y[1], aux: x[2], running: y[2], speed: ds[1], seen: ds[2]}
)
runner = PLC(prog, dt=0.010)
"""


@pytest.fixture
def session(tmp_path: Path) -> Any:
    opened = _Session(tmp_path / "session", _PROGRAM)
    yield opened
    opened.close()


# ---------------------------------------------------------------------------
# Reading a quoted name
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "words"),
    [
        pytest.param('force "Start PB" true', ["force", '"Start PB"', "true"], id="quoted"),
        pytest.param("get Running Seen", ["get", "Running", "Seen"], id="bare"),
        pytest.param("get 'Start PB'", ["get", "'Start PB'"], id="single quotes"),
        pytest.param('cause "Start PB"@5', ["cause", '"Start PB"@5'], id="scan after quotes"),
        pytest.param('link A ~"Start PB"', ["link", "A", '~"Start PB"'], id="tilde"),
        pytest.param('get "Start PB', ["get", '"Start', "PB"], id="no closing quote"),
    ],
)
def test_name_words_keep_a_quoted_name_in_one_word(line: str, words: list[str]):
    assert name_words(line) == words


@pytest.mark.parametrize(
    "name",
    ["Start PB", "Running", "Bob's PB", 'Say "hi" now', "'Quoted'", '"Quoted', "'Quoted", "X001"],
)
def test_a_quoted_name_reads_back_as_the_same_name(name: str):
    assert unquote_name(quote_name(name)) == name


def test_a_name_without_a_space_is_written_as_it_is():
    assert quote_name("Running") == "Running"
    assert quote_name("Start PB") == '"Start PB"'


def test_force_unforce_and_patch_read_a_quoted_name(session: _Session):
    assert session.say('force "Start PB" true') == "Forced Start PB=True"
    assert dict(session.runner.forces) == {"Start PB": True}
    assert session.say('unforce "Start PB"') == "Removed force Start PB"
    assert dict(session.runner.forces) == {}

    session.say("patch \"Line Speed\" 5 'Start PB' true")
    assert dict(session.runner.pending_patches) == {"Line Speed": 5, "Start PB": True}


def test_force_reads_a_quoted_text_value_after_a_quoted_name(session: _Session):
    response = session.request("evaluate", {"expression": 'force "Line Speed" "a b"'})
    # The name resolved, so the refusal is about the value.
    assert response["success"] is False
    assert response["body"]["targets"] == ["Line Speed"]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param('get "Start PB" "Line Speed"', "Start PB = False\nLine Speed = 0", id="get"),
        pytest.param('why "Motor Run"', "Motor Run", id="why"),
        pytest.param('upstream "Motor Run"', "Start PB", id="upstream"),
        pytest.param('downstream "Start PB"', "Motor Run", id="downstream"),
        pytest.param('recovers "Motor Run"', "recovers: True", id="recovers"),
        pytest.param('simplified "Motor Run"', "Start PB", id="simplified"),
        pytest.param('cause "Motor Run":true', "Start PB", id="cause with a value"),
        pytest.param('effect "Start PB":true', "Start PB -> False", id="effect with a value"),
        pytest.param('assert "Line Speed" == 0', "assert ok: Line Speed = 0", id="assert"),
        pytest.param('how "Motor Run"', "Start PB", id="how"),
    ],
)
def test_a_verb_that_names_a_tag_reads_a_quoted_name(session: _Session, line: str, expected: str):
    assert expected in session.say(line)


def test_why_reads_a_scan_behind_a_quoted_name(session: _Session):
    session.say("step 2")
    assert session.say('why "Motor Run"@1').startswith("Motor Run = False at scan 1  [why]")


def test_a_watch_expression_reads_a_quoted_name(session: _Session):
    session.say("patch \"Line Speed\" 5 'Start PB' true")
    session.say("step")
    watch = {"context": "watch"}
    assert session.ok("evaluate", {"expression": '"Line Speed"', **watch})["result"] == "5"
    condition = {"expression": '"Start PB" & ("Line Speed" > 4)', **watch}
    assert session.ok("evaluate", condition)["result"] == "True"


def test_a_quoted_tag_name_in_an_expression_reads_a_backslash_as_itself():
    # The console verbs read a backslash in a quoted name as itself, so `assert` must too.
    assert parse('"Path\\To X" == 1') == Compare(
        tag=TagRef(name="Path\\To X"), op="==", right=Literal(value=1)
    )
    # A text value keeps its escapes.
    assert parse("Sep == 'a\\'b'") == Compare(
        tag=TagRef(name="Sep"), op="==", right=Literal(value="a'b")
    )


@pytest.mark.parametrize(
    ("line", "expected", "absent"),
    [
        pytest.param('dataview upstream:"Motor Run"', "Start PB", "Seen", id="upstream"),
        pytest.param("dataview downstream:'Start PB'", "Motor Run", "Seen", id="downstream"),
        pytest.param('dataview "Line Speed"', "Line Speed", "Motor Run", id="text"),
    ],
)
def test_dataview_reads_a_quoted_name(session: _Session, line: str, expected: str, absent: str):
    said = session.say(line)
    assert expected in said
    assert absent not in said


def test_cause_reads_a_scan_after_a_quoted_name(session: _Session):
    session.say("patch 'Start PB' true")
    session.say("step 2")
    assert session.say('cause "Motor Run"@1').startswith("Motor Run False->True at scan 1  [cause]")


def test_run_until_reads_a_quoted_name(session: _Session):
    session.say('force "Start PB" true')
    assert '"Motor Run" is true' in session.say('run until "Motor Run" within 5')


def test_monitor_and_unmonitor_read_a_quoted_name(session: _Session):
    assert session.say('monitor "Motor Run"').startswith("Monitor added: Motor Run ")
    assert session.say('unmonitor "Motor Run"') == "Monitor removed: Motor Run"


def test_the_link_verbs_read_a_quoted_name(session: _Session):
    said = session.say('link "Motor Aux" "Start PB" on_delay=20ms')
    assert said == "Linked Start PB -> Motor Aux on the bench"
    assert "Disabled" in session.say('links disable "Motor Aux"')
    assert "Enabled" in session.say('links enable "Motor Aux"')
    assert "Restored" in session.say('restore "Motor Aux"')
    assert "Cut the link on Motor Aux" in session.say('unlink "Motor Aux"')
    session.say('link "Motor Aux" ~"Start PB" on_delay=20ms')
    assert "~Start PB -> Motor Aux" in session.say("links")
    session.say('link "Motor Aux" "Line Speed":3 on_delay=20ms')
    assert "Line Speed:3 -> Motor Aux" in session.say("links")


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------


def test_each_verb_records_a_quoted_name_that_replays(tmp_path: Path):
    def drive(session: _Session) -> None:
        session.ok("evaluate", {"expression": 'force "Start PB" true'})
        session.say("step 2")
        session.ok("evaluate", {"expression": 'patch "Line Speed" 7 Running true'})
        session.say("step")
        session.ok("evaluate", {"expression": 'unforce "Start PB"'})
        session.ok("evaluate", {"expression": 'link "Motor Aux" "Start PB" on_delay=10ms'})
        session.ok("evaluate", {"expression": 'links disable "Motor Aux"'})
        session.ok("evaluate", {"expression": 'links enable "Motor Aux"'})
        session.say("step 3")
        session.ok("evaluate", {"expression": 'unlink "Motor Aux"'})
        session.say("step")
        session.ok("evaluate", {"expression": 'restore "Motor Aux"'})
        session.say("step 3")

    text, recorded, replayed = _record_and_replay(tmp_path, drive, _PROGRAM)
    commands = _commands(text)
    assert 'force "Start PB" true' in commands
    assert 'patch "Line Speed" 7 Running true' in commands
    assert 'unforce "Start PB"' in commands
    assert 'link "Motor Aux" "Start PB" on_delay=10ms' in commands
    assert 'links disable "Motor Aux"' in commands
    assert 'unlink "Motor Aux"' in commands
    assert 'restore "Motor Aux"' in commands
    _assert_same_scans(recorded, replayed)
    recorded.close()
    replayed.close()


def test_a_modbus_write_records_a_name_with_a_space_in_quotes(tmp_path: Path):
    def drive(session: _Session) -> None:
        provider = SessionDataProvider(session.adapter)
        session.say("step 2")
        provider.write("DS1", 9)
        session.say("step 2")

    text, recorded, replayed = _record_and_replay(tmp_path, drive, _PROGRAM)
    assert 'modbus: patch "Line Speed" 9' in _commands(text)
    _assert_same_scans(recorded, replayed)
    assert replayed.runner.current_state.tags["Seen"] == 9
    recorded.close()
    replayed.close()


def test_a_recording_replays_a_name_that_holds_a_colon_and_a_space(tmp_path: Path):
    program = _PROGRAM.replace("Line Speed", "Line: Speed")

    def drive(session: _Session) -> None:
        session.say("step 2")
        SessionDataProvider(session.adapter).write("DS1", 9)
        session.say("step 2")

    text, recorded, replayed = _record_and_replay(tmp_path, drive, program)
    assert 'modbus: patch "Line: Speed" 9' in _commands(text)
    _assert_same_scans(recorded, replayed)
    assert replayed.runner.current_state.tags["Seen"] == 9
    recorded.close()
    replayed.close()


@pytest.mark.parametrize("harness", ["", "  --harness  off", " off"])
def test_replay_keeps_the_spaces_of_a_file_name(session: _Session, harness: str):
    session.say("record session")
    session.say("step")
    session.say('record save "a  b.rec"')
    assert session.say(f'replay "a  b.rec"{harness}').startswith("Replayed 3/3")


def test_a_typed_quoted_name_records_as_typed(tmp_path: Path):
    def drive(session: _Session) -> None:
        session.say('force "Start PB" true')
        session.say("step 2")

    text, recorded, replayed = _record_and_replay(tmp_path, drive, _PROGRAM)
    assert _commands(text)[0] == 'force "Start PB" true'
    _assert_same_scans(recorded, replayed)
    recorded.close()
    replayed.close()
