"""A patch that waits when the program reloads reaches the first scan after the reload."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap import reload_console
from pyrung.dap.modbus import SessionDataProvider
from tests.dap.test_recording_waits import _lines, _Session
from tests.dap.test_stop_by_a_rung import Scan, _record, committed
from tests.patching import patch_names

__all__ = ["committed"]

_PROGRAM = """\
from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool, Int, PLC, Program, copy, out, rung

x, y, c, t, ct, sc, ds, *_ = ClickBlocks()

start = Bool("Start", external=True)
recipe = Int("Recipe", retentive=True)
spare = Int("Spare")
seen = Int("Seen", retentive=True)

with Program(strict=False) as prog:
    with rung(start):
        out(Bool("Motor"))
    with rung():
        copy(recipe, seen)

mapping = TagMap({start: x[1], recipe: ds[1], spare: ds[2], seen: ds[3]})
runner = PLC(prog, dt=0.010)
"""

_READ_SPARE = ("copy(recipe, seen)", "copy(recipe, seen)\n        copy(spare, ds[9])")
_NO_RECIPE = [
    ("copy(recipe, seen)", "copy(spare, seen)"),
    ("recipe: ds[1], ", ""),
    ('recipe = Int("Recipe", retentive=True)\n', ""),
]


def _edit(session: _Session, *changes: tuple[str, str]) -> None:
    text = session.script.read_text(encoding="utf-8")
    for old, new in changes:
        assert old in text
        text = text.replace(old, new)
    session.script.write_text(text, encoding="utf-8")


def _tags(session: _Session, *names: str) -> tuple[Any, ...]:
    return tuple(session.runner.current_state.tags.get(name) for name in names)


def _pending(session: _Session) -> dict[str, Any]:
    return dict(session.runner.pending_patches)


@pytest.fixture
def session(tmp_path: Path) -> Any:
    made = _Session(tmp_path, _PROGRAM)
    yield made
    made.close()


@pytest.mark.parametrize("line", ["reload", 'reload {"forces": {}}'])
@pytest.mark.parametrize("mode", ["run", "stop"])
def test_the_first_scan_after_a_reload_applies_a_waiting_patch(
    session: _Session, mode: str, line: str
):
    session.say("step 2")
    session.say(f"mode {mode}")
    session.say("patch Start true Recipe 7")
    reply = session.say(line)
    assert "patch" not in reply
    assert session.runner.mode == mode
    assert _tags(session, "Start", "Recipe") == (False, 0)
    assert _pending(session) == {"Start": True, "Recipe": 7}

    session.say("step")
    assert _tags(session, "Start", "Motor", "Seen") == (True, True, 7)
    assert _pending(session) == {}


def test_a_patch_applies_once_after_two_reloads(session: _Session):
    session.say("patch Recipe 7")
    session.say("reload")
    session.say("reload")
    session.say("step")
    session.say("patch Recipe 3")
    session.say("step")
    session.say("reload")
    session.say("step")
    assert _tags(session, "Recipe", "Seen") == (3, 3)


def test_a_patch_in_a_scan_that_the_reload_abandons_still_applies(session: _Session):
    session.say("patch Start true Recipe 7")
    session.ok("next")
    assert session.adapter._scan_gen is not None
    session.say("reload")
    session.say("step")
    assert _tags(session, "Motor", "Seen") == (True, 7)


def test_autoreload_keeps_a_patch_and_names_the_one_it_drops(
    session: _Session, monkeypatch: pytest.MonkeyPatch
):
    session.say("patch Start true Recipe 7")
    adapter = session.adapter
    events: list[tuple[str, Any]] = []
    monkeypatch.setattr(adapter, "_enqueue_internal_event", lambda e, b=None: events.append((e, b)))
    monkeypatch.setattr(adapter, "_request_state_frame", lambda _info: None)

    class OneEdit:
        """Edits the program on the first wait, then stops the loop."""

        calls = 0

        def wait(self, timeout: float) -> bool:
            self.calls += 1
            if self.calls == 1:
                _edit(session, *_NO_RECIPE)
                stat = session.script.stat()
                os.utime(session.script, (stat.st_atime, stat.st_mtime + 5))
            return self.calls > 2

    reload_console._autoreload_loop(adapter, session.script.parent, OneEdit())  # type: ignore[arg-type]
    output = next(body["output"] for name, body in events if name == "output")
    assert "Dropped the patch on Recipe because no rung of the new program uses Recipe." in output
    assert _pending(session) == {"Start": True}


@pytest.mark.parametrize(
    ("changes", "line", "pending"),
    [
        pytest.param(
            [('Int("Recipe"', 'Int("Batch"')],
            "Moved the patch on Recipe to Batch at DS1.",
            {"Batch": 7},
            id="renamed at its address",
        ),
        pytest.param(
            [("recipe: ds[1]", "recipe: ds[5]")],
            "The patch on Recipe moved from DS1 to DS5.",
            {"Recipe": 7},
            id="moved to another address",
        ),
        pytest.param(
            [("copy(recipe, seen)", "copy(spare, seen)")],
            None,
            {"Recipe": 7},
            id="in the program, but no rung uses it",
        ),
        pytest.param(
            _NO_RECIPE,
            "Dropped the patch on Recipe because no rung of the new program uses Recipe.",
            {},
            id="gone",
        ),
        pytest.param(
            [
                ('Int("Recipe", retentive=True)', 'Bool("Recipe")'),
                ("recipe: ds[1]", "recipe: c[1]"),
            ],
            "Dropped the patch on Recipe because Recipe is a Bool in the new program.",
            {},
            id="another type",
        ),
    ],
)
def test_a_patch_goes_where_a_force_goes(
    session: _Session, changes: list[tuple[str, str]], line: str | None, pending: dict[str, Any]
):
    session.say("patch Recipe 7")
    _edit(session, *changes)
    body = session.ok("evaluate", {"expression": "reload", "context": "repl"})
    named = [text.strip() for text in body["result"].splitlines() if "patch" in text]
    assert named == ([] if line is None else [line])
    assert body["carried"] == []
    assert _pending(session) == pending


def test_a_patch_on_a_renamed_tag_yields_to_the_patch_on_the_tag_with_that_name(session: _Session):
    _edit(session, _READ_SPARE)
    session.say("reload")
    session.say("patch Recipe 7 Spare 3")
    # Spare takes DS1, the address that Recipe had.
    _edit(session, *_NO_RECIPE, ("spare: ds[2]", "spare: ds[1]"))
    reply = session.say("reload")
    assert "Dropped the patch on Recipe because Spare has a patch of its own." in reply
    assert "The patch on Spare moved from DS2 to DS1." in reply
    assert _pending(session) == {"Spare": 3}


def test_a_patch_moves_to_a_name_whose_own_patch_is_dropped(session: _Session):
    session.say("patch Start true Recipe 7")
    # The Int at DS1 takes the name Start, and the Bool that had it gets a new name.
    _edit(session, ('Bool("Start"', 'Bool("Begin"'), ('Int("Recipe"', 'Int("Start"'))
    reply = session.say("reload")
    assert "Dropped the patch on Start because Start is an Int in the new program." in reply
    assert "Moved the patch on Recipe to Start at DS1." in reply
    assert _pending(session) == {"Start": 7}


def test_a_modbus_write_follows_an_unused_address_to_its_new_name(session: _Session):
    SessionDataProvider(session.adapter).write("DS2", 5)
    _edit(session, ('Int("Spare")', 'Int("Extra")'))
    reply = session.say("reload")
    assert "Moved the patch on Spare to Extra at DS2." in reply
    assert _pending(session) == {"Extra": 5}


def test_a_patch_on_a_tag_that_gets_an_address_says_so(tmp_path: Path):
    session = _Session(tmp_path, _PROGRAM.replace("recipe: ds[1], ", ""))
    session.say("patch Recipe 7")
    session.script.write_text(_PROGRAM, encoding="utf-8")
    assert "The patch on Recipe is now at DS1." in session.say("reload")
    assert _pending(session) == {"Recipe": 7}
    session.close()


def test_a_patch_that_the_new_program_refuses_is_dropped(session: _Session):
    # No rung uses Spare yet, so nothing checks the value against its type.
    patch_names(session.runner, {"Spare": "AB", "Recipe": 7})
    _edit(session, _READ_SPARE)
    reply = session.say("reload")
    assert "Dropped the patch on Spare because the new program refuses it (patch() of" in reply
    assert _pending(session) == {"Recipe": 7}


def test_a_modbus_write_to_an_address_that_no_rung_uses_stays(session: _Session):
    SessionDataProvider(session.adapter).write("DS2", 5)
    assert _pending(session) == {"Spare": 5}
    assert "patch" not in session.say("reload")
    assert _pending(session) == {"Spare": 5}


def test_a_program_with_no_tag_map_keeps_a_patch(tmp_path: Path):
    session = _Session(tmp_path, _PROGRAM)
    _edit(
        session, ("mapping = TagMap({start: x[1], recipe: ds[1], spare: ds[2], seen: ds[3]})", "")
    )
    session.say("reload")
    session.say("patch Start true Recipe 7")
    _edit(session, ('Int("Recipe"', 'Int("Batch"'))
    reply = session.say("reload")
    assert "Dropped the patch on Recipe because no rung of the new program uses Recipe." in reply
    assert _pending(session) == {"Start": True}
    session.close()


@pytest.mark.parametrize("edit", ["with rung(:", "raise RuntimeError('no')", "del runner, prog"])
def test_a_reload_that_fails_keeps_the_waiting_patches(session: _Session, edit: str):
    session.say("mode stop")
    session.say("patch Start true Recipe 7")
    runner = session.runner
    session.script.write_text(_PROGRAM + edit, encoding="utf-8")
    reply = session.request("evaluate", {"expression": "reload", "context": "repl"})
    assert reply["success"] is False
    assert session.runner is runner
    session.say("step")
    assert _tags(session, "Motor", "Seen") == (True, 7)


@pytest.mark.parametrize("mode", ["run", "stop"])
def test_a_recording_made_after_the_reload_replays_the_patch(
    tmp_path: Path, committed: dict[int, list[Scan]], mode: str
):
    def before(session: _Session) -> None:
        for line in ("step", f"mode {mode}", "patch Start true Recipe 7", "reload"):
            session.say(line)

    path, recorded = _record(
        tmp_path / "recorded", lambda session: [session.say("run 3")], _PROGRAM, before=before
    )
    assert "patch Start true Recipe 7" in _lines(path.read_text(encoding="utf-8"))
    replayed = _Session(tmp_path / "replayed", _PROGRAM)
    replayed.say(f"replay {path}")
    # The first session ran one scan before the recording.  In RUN, its scan numbers and
    # times go on from that scan.
    theirs, ours = committed[id(recorded.adapter)][1:], committed[id(replayed.adapter)]
    assert [scan[2:] for scan in ours] == [scan[2:] for scan in theirs]
    assert _tags(replayed, "Motor", "Seen") == (True, 7)
    recorded.close()
    replayed.close()
