"""A lone ``#`` starts a comment at the end of any Console line."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

import pyrung.dap.live as live
from pyrung.dap.console import strip_comment
from pyrung.live import split_commands
from tests.dap.test_recording_waits import _commands, _Session, _wait

_GUIDES = Path(__file__).parents[2] / "docs" / "guides"

#: Every tag that a commented line of the guides names.
_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Char, Int, PLC, Program, Real, copy, latch, math, out, rung
from pyrung.core.physical import Physical

blocks = ClickBlocks()
x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = blocks

button = Bool("Button", external=True)
start = Bool("Start", external=True)
start_pb = Bool("Start PB")
stop = Bool("Stop")
light = Bool("Light")
motor = Bool("Motor")
motor_out = Bool("MotorOut")
running = Bool("Running")
done = Bool("Done")
is_sorted = Bool("Sorted")
aux = Bool("Aux", physical=Physical("Aux", on_delay="20ms", off_delay="10ms"), link="Motor")
state = Int("State", choices={1: "IDLE", 2: "HELD"})
count = Int("Count")
counter = Int("Counter")
speed = Int("Speed")
speed_seen = Int("SpeedSeen")
level = Int("Level")
level_seen = Int("LevelSeen")
temp = Real("Temp")
temp_seen = Real("TempSeen")
flow = Real("Flow")
sep = Char("Sep")
sep_seen = Char("SepSeen")

with Program(strict=False) as prog:
    with rung(button):
        out(light)
    with rung(start, ~stop):
        latch(running)
    with rung(start_pb):
        out(motor)
    with rung(motor, aux):
        out(motor_out)
    with rung(state == 2, is_sorted):
        out(done)
    with rung():
        math(count + 1, count)
        copy(counter, ds[10])
        copy(speed, speed_seen)
        copy(level, level_seen)
        copy(temp, temp_seen)
        copy(flow, df[10])
        copy(sep, sep_seen)

mapping = TagMap(
    {
        button: x[1],
        aux: x[2],
        is_sorted: x[3],
        motor: y[1],
        light: y[2],
        flow: df[5],
        temp: df[3],
        state: ds[1],
        level: ds[2],
        sep: txt[1],
    }
)
runner = PLC(prog, dt=0.010)
"""

#: The state in which each line of the guides has something to do.  Light changes in scan 5.
_BEFORE = (
    "rtc 2026-12-30 08:00",
    "patch State 2 Temp 72.5 Sorted true",
    "step 4",
    "force Button true",
    "step",
    "link X002 Y001 on_delay=1s",
    "monitor Button",
)


def _guide_lines() -> list[str]:
    """Return each line with a comment in the ``text`` blocks of the Console guides.

    A ``pyrung live`` line is for a shell, not for the Console.
    """
    lines: list[str] = []
    for name in ("console.md", "dap-vscode.md"):
        text = (_GUIDES / name).read_text(encoding="utf-8")
        for block in re.findall(r"^```text\n(.*?)^```", text, re.MULTILINE | re.DOTALL):
            lines += [
                line
                for line in block.splitlines()
                if re.search(r"\S\s+#\s", line) and not line.startswith("pyrung live")
            ]
    return lines


@pytest.fixture
def session(tmp_path: Path) -> Any:
    opened = _Session(tmp_path / "session", _PROGRAM)
    yield opened
    opened.close()


def _evaluate(session: _Session, line: str) -> dict[str, Any]:
    response = session.request("evaluate", {"expression": line, "context": "repl"})
    return {key: response.get(key) for key in ("success", "message", "body")}


def _live(session: _Session, line: str) -> str:
    """Return the answer that ``pyrung live`` receives for *line*."""

    class _Connection:
        sent: list[bytes] = []

        def recv_bytes(self) -> bytes:
            return line.encode("utf-8")

        def send_bytes(self, data: bytes) -> None:
            self.sent.append(data)

    connection = _Connection()
    live.LiveServer(session.adapter, "unused")._handle(connection)
    return connection.sent[-1].decode("utf-8")


def _outcome(folder: Path, line: str) -> tuple[Any, ...]:
    """Run *line* on a session of its own, and return its answer and what it changed."""
    session = _Session(folder, _PROGRAM)
    try:
        for before in _BEFORE:
            session.say(before)
        verb = line.split()[0]
        if verb == "pause":
            session.say("continue")
        if verb == "replay" or line.startswith("record save"):
            session.say("record start_machine")
            session.say("step 2")
        if verb == "replay":
            session.say("record save")
        if verb == "modbus:":
            # Only a recording holds such a line.
            (folder / "modbus.rec").write_text(f"{line}\nstep\n", encoding="utf-8")
            line = "replay modbus.rec"
        answer = _evaluate(session, line)
        assert answer["success"], (line, answer)
        runner = session.runner
        if verb in ("continue", "pause"):
            if verb == "continue":
                session.pause()
            _wait(lambda: not session.adapter._thread_running_locked())
            return (str(answer),)
        return (
            str(answer).replace(folder.name, "<folder>"),
            session.scan_id,
            runner.mode,
            dict(runner.current_state.tags),
            dict(runner.forces),
            dict(runner.pending_patches),
            session.adapter._speed,
            list(session.adapter._session.scan_times),
            session.adapter._capture.action,
        )
    finally:
        session.say("autoreload off")
        session.close()


def test_the_guides_have_lines_with_a_comment():
    verbs = {line.split()[0] for line in _guide_lines()}
    assert {"force", "patch", "mode", "speed", "rtc", "how", "check", "replay"} <= verbs
    assert {"scan_times", "assert", "reload", "dataview", "autoreload", "modbus:"} <= verbs


@pytest.mark.parametrize("line", _guide_lines())
def test_a_line_of_the_guides_works_the_same_with_its_comment(tmp_path: Path, line: str):
    bare = re.split(r"\s+#\s", line, maxsplit=1)[0]
    # A finding of `check` is laid out by the length of the program's path.
    assert _outcome(tmp_path / "folder_1", line) == _outcome(tmp_path / "folder_2", bare)


# ---------------------------------------------------------------------------
# What is a comment
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "stripped"),
    [
        ("step 5  # start it", "step 5"),
        ("step 5 #", "step 5"),
        ("step 5\t#\tstart it", "step 5"),
        ("# only a comment", ""),
        ("force Msg a # b", "force Msg a"),
        ("patch Sep #", "patch Sep"),
        ("step 1 # one # two", "step 1"),
        # An apostrophe is not an opening quote.
        ("force Start true  # don't hold it", "force Start true"),
        ("force Msg don't  # it's text", "force Msg don't"),
        ("unlink X002  # cut the program's link, or the bench's", "unlink X002"),
        # A quote with no partner is an ordinary character.
        ("patch Ch '  # one quote", "patch Ch '"),
        ("patch Ch '  # it's one quote", "patch Ch '"),
        ('patch Ch "  # one quote', 'patch Ch "'),
        # The Data View writes one double quote like this.
        ('force Ch """  # a "quote" character', 'force Ch """'),
        # Text after the quotes.
        ('cause "Start PB"@5  # why', 'cause "Start PB"@5'),
        ('patch Ch "\\"  # a backslash', 'patch Ch "\\"'),
        ('dataview i:"Start PB"  # inputs', 'dataview i:"Start PB"'),
        ('mode run {"patches": {"Ch": "\\""}}  # a "quote"', 'mode run {"patches": {"Ch": "\\""}}'),
        ('run until Ch=="#" within 5  # wait', 'run until Ch=="#" within 5'),
    ],
)
def test_the_comment_goes(line: str, stripped: str):
    assert strip_comment(line) == stripped


@pytest.mark.parametrize(
    "line",
    [
        'patch Sep "#"',
        'force Msg "a # b"',
        "force Msg 'a # b'",
        'force Msg say "a # b"',
        "patch A #1 B x# C a#b",
        "patch Bob's 1 Sep ' # '",
        'patch A "\\" B " # "',
        'patch A "\'" B " # " C \'"\' D " # "',
        'cause "Tank # 1"@5',
        'link "Tank # 1" ~"Tank # 2":1 on_delay=1s',
        'dataview upstream:"Tank # 1"',
        'mode run {"patches":{"Msg":"a # b"}}',
        'mode run {"patches": {"Bob\'s": "it\'s", "D": "\\\\"}}',
        'reload {"forces":{"Tank # 1":true,"B":" # "}}',
        'run until Msg == "a # b" within 5',
        'run until (Msg=="a # b")|("Tank # 1") within 5',
        'how "Tank # 1", ~"Tank # 2" avoid Msg != "a # b"',
        'replay "runs/try # 2.rec" --harness off',
    ],
)
def test_a_hash_in_quotes_or_in_a_word_stays(line: str):
    assert strip_comment(line) == line
    assert strip_comment(f'{line}  # don\'t keep "this"') == line


# ---------------------------------------------------------------------------
# Each way in
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("line", ["patch Sep #", "force Sep #", "patch Sep # Button true"])
def test_a_bare_hash_as_a_value_is_refused_with_the_way_to_write_it(session: _Session, line: str):
    answer = _evaluate(session, line)
    assert answer["success"] is False
    assert "around a #." in answer["message"]
    assert not session.runner.pending_patches and not session.runner.forces

    assert session.say('patch Sep "#"') == "Patched Sep='#'"


@pytest.mark.parametrize("context", ["repl", None])
def test_a_mode_line_with_a_comment_pauses_a_running_continue(session: _Session, context: Any):
    session.ok("continue")
    line = 'mode stop {"patches": {"Sep": "#"}}  # don\'t run'
    session.ok("evaluate", {"expression": line, "context": context})
    assert session.runner.mode == "stop"
    assert session.runner.pending_patches == {"Sep": "#"}


def test_a_watch_expression_has_no_comment(session: _Session):
    response = session.request("evaluate", {"expression": "Light # x", "context": "watch"})
    assert response["success"] is False


@pytest.mark.parametrize(
    "line",
    ["force Button true", "patch Speed 5 Sep '#'", "dataview i:", "mode stop", "speed 2", "bad"],
)
def test_live_gives_the_same_answer_with_a_comment(session: _Session, line: str):
    assert _live(session, f"{line}  # don't ask") == _live(session, line)


def test_live_refuses_a_line_that_is_only_a_comment(session: _Session):
    assert _live(session, "# a note") == _live(session, " ")


def test_a_semicolon_in_a_comment_does_not_start_a_command(monkeypatch: pytest.MonkeyPatch):
    sent: list[str] = []

    def _send(_session: str, command: str, **_kwargs: Any) -> tuple[bool, str]:
        sent.append(command)
        return True, ""

    monkeypatch.setattr(live, "send_command", _send)
    monkeypatch.setattr("sys.argv", ["pyrung live", "-s", "any", "step 1; step 2  # one; two"])
    with pytest.raises(SystemExit):
        live.main()
    assert sent == ["step 1", "step 2"]


def test_a_recording_holds_the_lines_without_their_comments(session: _Session):
    session.say("record session")
    lines = ("patch Sep '#'", "mode stop", "mode run", "step 2", "assert Sep == '#'")
    for line in lines:
        session.say(f"{line}  # don't keep this")
    session.say("record save  # done")
    text = (session.script.parent / "session.rec").read_text(encoding="utf-8")
    assert _commands(text) == list(lines)
    assert session.say("replay session.rec  # again").startswith("Replayed 7/7")


def test_a_replay_reads_comments_on_every_kind_of_line(session: _Session):
    (session.script.parent / "noted.rec").write_text(
        "# action: noted\n"
        "mode run  # note: from the top\n"
        "  # a comment of its own\n"
        "start: patch Speed 5 Sep '#'  # note: the start\n"
        "modbus: patch Level 21  # note: the HMI wrote this\n"
        "force Button true  # don't let go\n"
        "step  # one scan\n",
        encoding="utf-8",
    )
    assert session.say("replay noted.rec").startswith("Replayed 5/5")
    tags = session.runner.current_state.tags
    assert (tags["SpeedSeen"], tags["SepSeen"], tags["LevelSeen"]) == (5, "#", 21)
    assert dict(session.runner.forces) == {"Button": True}


def test_a_path_with_a_lone_hash_goes_in_quotes(session: _Session):
    session.say("record session")
    session.say("step")
    session.say('record save "try # 2.rec"  # the second try')
    assert (session.script.parent / "try # 2.rec").is_file()
    for harness in ("", " --harness off"):
        answer = session.say(f'replay "try # 2.rec"{harness}  # again')
        assert answer.startswith("Replayed 3/3")


def test_live_with_only_a_comment_says_that_it_got_no_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    # cmd.exe does not remove a comment.
    monkeypatch.setattr("sys.argv", ["pyrung live", "-s", "any", "#", "list", "sessions"])
    with pytest.raises(SystemExit):
        live.main()
    assert "No command given" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("line", "commands"),
    [
        ("step", ["step"]),
        ("force Button true; step 5;get Light", ["force Button true", "step 5", "get Light"]),
        ("patch Sep ';'; step", ["patch Sep ';'", "step"]),
        ('patch Sep ";";step', ['patch Sep ";"', "step"]),
        ('cause "Tank; 1"@5 ; step', ['cause "Tank; 1"@5', "step"]),
        ("step 5  # one; two", ["step 5"]),
        ("force Msg don't; step", ["force Msg don't", "step"]),
        (
            'mode run {"patches": {"Sep": ";"}}; step',
            ['mode run {"patches": {"Sep": ";"}}', "step"],
        ),
        (" ; ;step; ", ["step"]),
        ("# a; b", []),
        ("", []),
    ],
)
def test_a_line_splits_into_its_commands(line: str, commands: list[str]):
    assert split_commands(line) == commands


def test_live_sends_each_command_of_a_line(monkeypatch: pytest.MonkeyPatch):
    sent: list[str] = []

    def send(_session: str, command: str, **_options: Any) -> tuple[bool, str]:
        sent.append(command)
        return True, ""

    monkeypatch.setattr(live, "send_command", send)
    monkeypatch.setattr("sys.argv", ["pyrung live", "-s", "any", "patch Sep ';'; step"])
    with pytest.raises(SystemExit) as ended:
        live.main()
    assert ended.value.code == 0
    assert sent == ["patch Sep ';'", "step"]
