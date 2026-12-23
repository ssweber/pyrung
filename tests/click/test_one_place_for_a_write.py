"""Every reader of a tag returns the tag's force, then a pending write, then the committed value.

A written value stays in one place, the runner's patch queue, until a scan that applied it
commits.  The tests write Speed each way that a debug session offers and read it back each
way.  They do this at these moments:

- before a scan
- while the debugger pauses a scan
- after the debugger drops or finishes the paused scan
- after a scan raises

A force comes before a write, because the next scan stores the force.  Inside a paused scan,
the Tags pane and the watches show the scan's draft instead, which is what its next rung
reads.  The last reader is a rung that copies Speed, read after the next scan.
``why()`` explains the present state, so it leaves out a force or a write that still waits.
``CompiledPLC`` has no debug session, so its own tests check its two writers before a scan
and after a scan raises.

The tests named ``test_probe_*`` are the scenarios that review of this change ran by hand.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pyclickplc import ClickClient
from pyclickplc.banks import DataType
from pyclickplc.modbus import MODBUS_MAPPINGS, pack_value
from pyclickplc.server import ClickServer, _ClickDeviceContext

from pyrung.click import ClickBlocks, ClickDataProvider, TagMap
from pyrung.core import PLC, Block, Bool, CompiledPLC, Int, Program, Tag, TagType, copy, out, rung
from pyrung.core.analysis.pilot.drive_setup import prepare_drive
from pyrung.core.instruction import Instruction
from pyrung.core.state import SystemState
from pyrung.dap import console, execution_flow
from pyrung.dap.adapter import DAPAdapter
from pyrung.dap.handlers.simulation import frame_body_locked
from pyrung.dap.modbus import SessionDataProvider
from pyrung.dap.protocol import read_message

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

SPEED = Int("Speed")

# The second rung raises once each time the test creates the file named "fail" beside the
# program.  The debugger loads the program itself, so the test passes the flag through a file.
_PROGRAM = """\
from pathlib import Path

from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Int, PLC, Program, copy, rung
from pyrung.core.instruction import Instruction

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

speed = Int("Speed")
witness = Int("Witness")
fail = Path(__file__).with_name("fail")


class _FailOnce(Instruction):
    def execute(self, ctx, enabled):
        if fail.exists():
            fail.unlink()
            raise RuntimeError("the scan raised")


with Program(strict=False) as prog:
    with rung():
        copy(speed, witness)
    with rung():
        pass
prog.rungs[1].add_instruction(_FailOnce())

mapping = TagMap({speed: ds[1]})
runner = PLC(prog, dt=0.010)
"""


@pytest.fixture(autouse=True)
def session_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Write the debugger's live-session port files to this test's folder."""
    import pyrung.dap.live as live_mod

    directory = tmp_path / "sessions"
    monkeypatch.setattr(live_mod, "_SESSION_DIR", directory)
    return directory


def _drain(stream: io.BytesIO) -> list[dict[str, Any]]:
    reader = io.BytesIO(stream.getvalue())
    messages: list[dict[str, Any]] = []
    while (message := read_message(reader)) is not None:
        messages.append(message)
    stream.seek(0)
    stream.truncate(0)
    return messages


class _Session:
    """A debugger session over the program above, with the tools to write and read Speed."""

    def __init__(self, tmp_path: Path, program: str = _PROGRAM) -> None:
        self.out = io.BytesIO()
        self.adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=self.out)
        script = tmp_path / "logic.py"
        script.write_text(program, encoding="utf-8")
        self.fail_flag = tmp_path / "fail"
        assert self.request("launch", {"program": str(script), "session": None})["success"]
        self.request("configurationDone")
        self.adapter._drain_internal_events()
        _drain(self.out)

    @property
    def runner(self) -> PLC:
        runner = self.adapter._runner
        assert runner is not None
        return runner

    def request(self, command: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        self.adapter.handle_request(
            {"seq": 1, "type": "request", "command": command, "arguments": arguments or {}}
        )
        responses = [m for m in _drain(self.out) if m.get("type") == "response"]
        assert len(responses) == 1, responses
        return responses[0]

    def pause_a_scan_that_took(self, value: int) -> None:
        """Queue *value*, then start a debug scan and pause it at its first step."""
        self.runner.patch({"Speed": value})
        with self.adapter._state_lock:
            execution_flow.advance_one_step_locked(self.adapter)
        assert self.adapter._scan_gen is not None

    def finish_the_paused_scan(self) -> None:
        """Run the paused scan to its commit, and clear the debugger's place in it."""
        gen = self.adapter._scan_gen
        if gen is not None:
            for _ in gen:
                pass
        self.adapter._scan_gen = None
        self.adapter._current_step = None
        self.adapter._current_rung_index = None
        self.adapter._current_rung = None
        self.adapter._current_ctx = None

    def drop_the_paused_scan(self) -> None:
        with self.adapter._state_lock:
            execution_flow.invalidate_mid_scan(self.adapter)

    def raise_in_the_next_scan(self) -> None:
        self.fail_flag.write_text("", encoding="utf-8")
        with pytest.raises(RuntimeError, match="the scan raised"):
            self.runner.step()

    def witness_after_the_next_scan(self) -> int:
        self.runner.step()
        return self.runner.current_state.tags["Witness"]

    def shutdown(self) -> None:
        self.request("disconnect")
        self.adapter._drain_internal_events()


@pytest.fixture
def session(tmp_path: Path):
    world = _Session(tmp_path)
    yield world
    world.shutdown()


def _over_modbus(provider: Any, action: Callable[[ClickClient], Any]) -> Any:
    async def run() -> Any:
        server = ClickServer(provider, host="127.0.0.1", port=0)
        await server.start()
        try:
            async with ClickClient("127.0.0.1", server.bound_port) as client:
                return await action(client)
        finally:
            await server.stop()

    return asyncio.run(run())


# -- writers --------------------------------------------------------------------------------


def _write_over_modbus(world: _Session, value: int) -> None:
    async def action(client: ClickClient) -> None:
        await client.ds.write(1, value)

    _over_modbus(SessionDataProvider(world.adapter), action)


def _write_with_patch(world: _Session, value: int) -> None:
    world.runner.patch({"Speed": value})


def _write_tag_value(world: _Session, value: int) -> None:
    with world.runner:
        SPEED.value = value


def _write_console_patch(world: _Session, value: int) -> None:
    console.dispatch(world.adapter, f"patch Speed {value}")


def _write_panel_patch(world: _Session, value: int) -> None:
    """Write as the Data View does, with a ``patch`` line sent as an ``evaluate`` request."""
    response = world.request("evaluate", {"expression": f"patch Speed {value}"})
    assert response["success"], response.get("message")


WRITERS: dict[str, Callable[[_Session, int], None]] = {
    "modbus": _write_over_modbus,
    "plc.patch": _write_with_patch,
    "Tag.value": _write_tag_value,
    "console patch": _write_console_patch,
    "evaluate patch": _write_panel_patch,
}

# A debugger write drops a paused scan.  A Modbus write drops it too, unless the debugger
# is running a continue.  These writers never drop a scan.
NEVER_DROP_THE_SCAN = ("plc.patch", "Tag.value")
LEAVE_THE_SCAN_RUNNING = ("modbus", *NEVER_DROP_THE_SCAN)


# -- readers --------------------------------------------------------------------------------


def _read_over_modbus(world: _Session) -> str:
    return str(SessionDataProvider(world.adapter).read("DS1"))


def _read_tag_value(world: _Session) -> str:
    with world.runner:
        return str(SPEED.value)


def _read_live_value(world: _Session) -> str:
    return str(world.runner.live_value(SPEED))


def _read_frame(world: _Session) -> str:
    """Read the frame as a client shows it: a force, then a pending patch, then the trace."""
    with world.adapter._state_lock:
        body = frame_body_locked(world.adapter, running=False)
    trace = body["trace"]
    for layer in (trace["forces"], body["pendingPatches"], trace["tagValues"]):
        if "Speed" in layer:
            return str(layer["Speed"])
    raise AssertionError("the frame has no Speed")


def _read_tags_pane(world: _Session) -> str:
    response = world.request("variables", {"variablesReference": world.adapter.TAGS_SCOPE_REF})
    shown = {v["name"]: v["value"] for v in response["body"]["variables"]}
    return shown["Speed"]


def _read_watch(world: _Session) -> str:
    response = world.request("evaluate", {"expression": "Speed", "context": "watch"})
    return response["body"]["result"]


def _read_console_get(world: _Session) -> str:
    text = console.dispatch(world.adapter, "get Speed").text
    name, _, value = text.partition(" = ")
    assert name == "Speed"
    return value


def _read_why_trial(world: _Session) -> str:
    """Read Speed as the first rung of why()'s trial scan sees it."""
    trial = world.runner._trial_scan(world.runner.current_state)
    assert trial is not None
    return str(trial.runs[0].view.get_tag("Speed"))


def _read_pilot(world: _Session) -> str:
    """Read Speed as how() sees the scan it starts from."""
    with world.adapter._state_lock:
        setup = prepare_drive(world.runner, unlink=None)
    return str(setup.diag_snapshot["Speed"])


READERS: dict[str, Callable[[_Session], str]] = {
    "modbus": _read_over_modbus,
    "Tag.value": _read_tag_value,
    "live_value": _read_live_value,
    "frame": _read_frame,
    "Tags pane": _read_tags_pane,
    "watch": _read_watch,
    "console get": _read_console_get,
    "PILOT": _read_pilot,
}


def _every_reader(world: _Session) -> dict[str, str]:
    return {name: read(world) for name, read in READERS.items()}


def _all(value: int) -> dict[str, str]:
    return dict.fromkeys(READERS, str(value))


# Inside a paused scan, these readers show the scan's draft, which is what its next rung
# reads.  The other readers read memory.
DRAFT_READERS = ("Tags pane", "watch")


def _paused(draft: int, memory: int) -> dict[str, str]:
    return {name: str(draft if name in DRAFT_READERS else memory) for name in READERS}


# -- the contract ---------------------------------------------------------------------------


@pytest.mark.parametrize("writer", WRITERS)
def test_a_write_before_a_scan_reads_back_everywhere(session: _Session, writer: str):
    WRITERS[writer](session, 5)

    assert _every_reader(session) == _all(5)
    assert session.witness_after_the_next_scan() == 5


@pytest.mark.parametrize("writer", WRITERS)
def test_why_does_not_explain_the_present_with_a_waiting_write(session: _Session, writer: str):
    present = str(session.runner.current_state.tags.get("Speed", 0))
    WRITERS[writer](session, 5)
    assert _read_why_trial(session) == present != "5"

    session.runner.force("Speed", 7)
    assert _read_why_trial(session) == present

    # The next scan stores the force, so the force is part of the present from then on.
    assert session.witness_after_the_next_scan() == 7
    assert _read_why_trial(session) == "7"


@pytest.mark.parametrize("finish", ["drop", "commit"])
def test_a_write_that_a_paused_scan_took_reads_back_everywhere(session: _Session, finish: str):
    session.pause_a_scan_that_took(1)
    assert _every_reader(session) == _all(1)

    if finish == "drop":
        session.drop_the_paused_scan()
    else:
        session.finish_the_paused_scan()

    assert _every_reader(session) == _all(1)
    assert session.witness_after_the_next_scan() == 1
    assert dict(session.runner.pending_patches) == {}


@pytest.mark.parametrize("writer", WRITERS)
def test_a_write_while_a_scan_is_paused_survives_the_dropped_scan(session: _Session, writer: str):
    session.pause_a_scan_that_took(1)
    WRITERS[writer](session, 5)
    still_paused = writer in NEVER_DROP_THE_SCAN
    assert (session.adapter._scan_gen is not None) == still_paused
    assert _every_reader(session) == (_paused(1, 5) if still_paused else _all(5))

    session.drop_the_paused_scan()

    assert _every_reader(session) == _all(5)
    assert session.witness_after_the_next_scan() == 5


@pytest.mark.parametrize("writer", LEAVE_THE_SCAN_RUNNING)
def test_a_write_while_a_scan_is_paused_waits_for_the_scan_after_it(
    session: _Session, writer: str, monkeypatch: pytest.MonkeyPatch
):
    """Check a write between the debug steps of a scan that then commits.

    This is a write during continue.  The debugger does not drop the scan, so the scan
    commits the value that it took.  The write waits for the next scan.
    """
    session.pause_a_scan_that_took(1)
    monkeypatch.setattr(session.adapter, "_executor_running_locked", lambda: True)
    WRITERS[writer](session, 5)
    monkeypatch.undo()
    assert _every_reader(session) == _paused(1, 5)

    session.finish_the_paused_scan()

    assert session.runner.current_state.tags["Witness"] == 1
    assert _every_reader(session) == _all(5)
    assert session.witness_after_the_next_scan() == 5


_LATCH_PROGRAM = """\
from pyrung.core import Bool, PLC, Program, latch, rung

flag = Bool("Flag")
seen = Bool("Seen")

with Program(strict=False) as prog:
    with rung():
        latch(flag)
    with rung(flag):
        latch(seen)

runner = PLC(prog, dt=0.010)
"""


def _read_flag(world: _Session) -> dict[str, str]:
    pane = world.request("variables", {"variablesReference": world.adapter.TAGS_SCOPE_REF})
    shown = {v["name"]: v["value"] for v in pane["body"]["variables"]}
    watch = world.request("evaluate", {"expression": "Flag", "context": "watch"})
    return {"Tags pane": shown["Flag"], "watch": watch["body"]["result"]}


def test_a_paused_pane_shows_the_force_after_a_rung_that_writes_the_tag(tmp_path: Path):
    """Rung 1 latches Flag, and the force discards the write.  Rung 2 reads Flag off."""
    world = _Session(tmp_path, _LATCH_PROGRAM)
    try:
        world.runner.force("Flag", False)
        assert _read_flag(world) == {"Tags pane": "False", "watch": "False"}
        with world.adapter._state_lock:
            while world.adapter._current_rung_index != 1:
                execution_flow.advance_one_step_locked(world.adapter)

        assert _read_flag(world) == {"Tags pane": "False", "watch": "False"}

        world.finish_the_paused_scan()
        assert world.runner.current_state.tags["Seen"] is False
        assert _read_flag(world) == {"Tags pane": "False", "watch": "False"}
    finally:
        world.shutdown()


@pytest.mark.parametrize("writer", WRITERS)
def test_a_write_survives_a_scan_that_raises(session: _Session, writer: str):
    WRITERS[writer](session, 5)

    session.raise_in_the_next_scan()

    assert _every_reader(session) == _all(5)
    assert session.witness_after_the_next_scan() == 5


@pytest.mark.parametrize("writer", WRITERS)
def test_a_force_comes_before_a_write_for_every_reader(session: _Session, writer: str):
    WRITERS[writer](session, 5)
    session.runner.force("Speed", 7)

    assert _every_reader(session) == _all(7)
    assert session.witness_after_the_next_scan() == 7


#: The copy() of an Int that holds text raises.  Only a state made by hand can hold one.
_BAD = SystemState().with_tags({"Bad": "boom"})


def _witness_program() -> tuple[Program, Tag, Tag, Tag]:
    """Return a program that copies Speed to Witness, and a tag that makes a scan raise."""
    speed = Int("Speed")
    witness = Int("Witness")
    fail = Bool("Fail")
    with Program(strict=False) as logic:
        with rung():
            copy(speed, witness)
        with rung(fail):
            copy(Int("Bad"), Int("Copied"))
    return logic, speed, witness, fail


RUNNER_WRITERS: dict[str, Callable[[Any, Tag, int], None]] = {
    "patch": lambda runner, tag, value: runner.patch({tag: value}),
    "patch_as_recorded": lambda runner, tag, value: runner.patch_as_recorded({tag.name: value}),
}


@pytest.mark.parametrize("moment", ["before a scan", "after a scan raises", "under a force"])
@pytest.mark.parametrize("writer", RUNNER_WRITERS)
def test_the_compiled_runner_reads_a_write_as_the_interpreted_runner_does(writer: str, moment: str):
    expected = 7 if moment == "under a force" else 5
    seen = []
    for runner_class in (PLC, CompiledPLC):
        logic, speed, witness, fail = _witness_program()
        runner = runner_class(logic, initial_state=_BAD)
        RUNNER_WRITERS[writer](runner, speed, 5)
        if moment == "under a force":
            runner.force(speed, 7)
        if moment == "after a scan raises":
            runner.patch({fail: True})
            with pytest.raises(ValueError, match="boom"):
                runner.step()
            runner.patch({fail: False})
        read = runner.live_value(speed)
        runner.step()
        seen.append((read, runner.current_state.tags[witness.name], dict(runner.pending_patches)))

    assert seen == [(expected, expected, {}), (expected, expected, {})]


# -- the scenarios that review ran by hand --------------------------------------------------


def _serve(block: Block, slots: Any) -> tuple[PLC, ClickDataProvider]:
    runner = PLC(logic=[])
    return runner, ClickDataProvider(runner, TagMap({block: slots}))


def test_probe_txt_pairs_read_back_before_the_scan_and_are_stored():
    runner, provider = _serve(Block("Letter", TagType.CHAR, 1, 8), txt.select(1, 8))

    async def action(client: ClickClient) -> str:
        await client.txt.write(1, list("ABCDEFGH"))
        return "".join((await client.txt.read(1, 8)).values())

    assert _over_modbus(provider, action) == "ABCDEFGH"
    runner.step()
    assert "".join(runner.current_state.tags[f"Letter{i}"] for i in range(1, 9)) == "ABCDEFGH"


def test_probe_df_halves_written_one_register_at_a_time():
    runner, provider = _serve(Block("Level", TagType.REAL, 1, 1), df.select(1, 1))
    low, high = pack_value(2.5, DataType.FLOAT)

    async def action(client: ClickClient) -> None:
        await client._write_registers(28672, [low])
        await client._write_registers(28673, [high])

    _over_modbus(provider, action)
    runner.step()
    assert runner.current_state.tags["Level1"] == 2.5


def test_probe_b_dh_read_change_write_twice():
    runner, provider = _serve(Block("Flags", TagType.WORD, 1, 1), dh.select(1, 1))

    async def action(client: ClickClient) -> None:
        for bit in (0x1, 0x2):
            await client.dh.write(1, int(await client.dh[1]) | bit)

    _over_modbus(provider, action)
    runner.step()
    assert runner.current_state.tags["Flags1"] == 0x3


def test_probe_b_c1_toggled_twice_ends_where_it_started():
    runner, provider = _serve(Block("Valve", TagType.BOOL, 1, 1), c.select(1, 1))

    async def action(client: ClickClient) -> None:
        for _ in range(2):
            await client.c.write(1, not await client.c[1])

    _over_modbus(provider, action)
    runner.step()
    assert runner.current_state.tags["Valve1"] is False


def test_probe_b_sd29_reads_back_before_the_scan():
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, TagMap(), blocks=ClickBlocks())

    provider.write("SD29", 2030)
    before = provider.read("SD29")
    runner.step()

    assert (before, provider.read("SD29")) == (2030, 2030)


def test_probe_b_y001_reads_back_in_its_bit_and_its_word():
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, TagMap({Tag("Drive", TagType.BOOL): y[1]}))

    provider.write("Y001", True)

    assert (provider.read("Y001"), provider.read("YD0")) == (True, 1)


def _paused_txt_pair() -> tuple[PLC, Any, Any, int]:
    letters = Block("Letter", TagType.CHAR, 1, 2)
    with Program() as logic:
        with rung():
            out(Tag("Lamp", TagType.BOOL))
    runner = PLC(logic=logic)
    context = _ClickDeviceContext(ClickDataProvider(runner, TagMap({letters: txt.select(1, 2)})))
    base = MODBUS_MAPPINGS["TXT"].base
    context.setValues(16, base, [ord("A")])
    steps = runner.debug.scan_steps_debug()
    next(steps)
    register = context.getValues(3, base, 1)[0]
    context.setValues(16, base, [(register & 0x00FF) | (ord("B") << 8)])
    return runner, steps, context, base


def _letters(runner: PLC) -> str:
    return "".join(runner.current_state.tags.get(f"Letter{i}", "\x00") for i in (1, 2))


def test_probe_c_dropped_scan_keeps_a_read_change_write():
    runner, steps, _context, _base = _paused_txt_pair()

    steps.close()
    runner.step()

    assert _letters(runner) == "AB"


def test_probe_c_committed_scan_keeps_a_read_change_write():
    runner, steps, _context, _base = _paused_txt_pair()

    for _ in steps:
        pass
    assert _letters(runner) == "A\x00"
    runner.step()

    assert _letters(runner) == "AB"


def _seen_inside_the_scan(advance: Callable[[PLC], Any]) -> list[Any]:
    seen: list[Any] = []

    class _ReadsSpeed(Instruction):
        def execute(self, ctx: Any, enabled: bool) -> None:
            seen.append(SPEED.value)

    with Program() as logic:
        with rung():
            pass
    logic.rungs[0].add_instruction(_ReadsSpeed())
    runner = PLC(logic=logic, dt=0.01)
    with runner:
        runner.patch({SPEED: 7})
        advance(runner)
    return seen


@pytest.mark.parametrize(
    "advance",
    [
        pytest.param(lambda r: [r.step() for _ in range(3)], id="probe_d-step"),
        pytest.param(lambda r: r.run(cycles=3), id="probe_e-run"),
        pytest.param(lambda r: r.run_for(0.03), id="probe_e-run_for"),
    ],
)
def test_probe_d_e_tag_value_inside_the_scan_that_took_a_write(advance):
    seen = _seen_inside_the_scan(advance)

    # Under --fold-check, the stepped twins of run_for() read it again.
    assert seen[:3] == [7, 7, 7]
    assert set(seen) == {7}
