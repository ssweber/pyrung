"""The compiled kernel runs a scan under a force only when no rung may write a forced tag.

A compiled rung writes its tags directly, and no force can stop the write.  So every path
that runs the kernel steps such a scan interpreted.  A force on a tag that no rung writes,
such as an input, keeps the kernel.
"""

from __future__ import annotations

from concurrent.futures import Future

import pytest

from pyrung import Block, Bool, Int, Program, TagType, Timer, copy, latch, on_delay, out, rung
from pyrung.click import ModbusTcpTarget, receive
from pyrung.core import CompiledPLC, jit_stats, system
from pyrung.core.analysis.pilot.session_overrides import replace_forces
from pyrung.core.compiled_run import INTERPRETED_PREFIX
from pyrung.core.input_overrides import forces_meet_rung_writes
from pyrung.core.instruction.send_receive import _core as _sr
from pyrung.core.runner import PLC

Start = Bool("FkgStart", external=True)
Motor, Seen, Never = Bool("FkgMotor"), Bool("FkgSeen"), Bool("FkgNever")
Count = Int("FkgCount")
Wait = Timer("FkgWait")
SCANS = INTERPRETED_PREFIX + 1500
DECLINE = "interpreted: a force on a tag that a rung writes"


def _program() -> Program:
    """Rung 1 writes Motor.  Rung 2 reads it mid-scan, so the force model shows there."""
    with Program(strict=False) as program:
        with rung(Start):
            out(Motor)
        with rung(Motor):
            latch(Seen)
            copy(7, Count)
        with rung(Start):
            on_delay(Wait, 3000)
    return program


def _session(force: dict[str, object]) -> PLC:
    plc = PLC(_program(), dt=0.01)
    plc.patch({Start.name: True})
    for name, value in force.items():
        plc.force(name, value)
    return plc


def _stepped(force: dict[str, object]) -> list[dict]:
    """Return the tags after each scan, stepped one scan at a time."""
    plc = _session(force)
    states = [dict(plc.state.tags)]
    for _ in range(SCANS):
        plc.step()
        states.append(dict(plc.state.tags))
    return states


def _ran(force: dict[str, object]) -> tuple[PLC, jit_stats.JitStats]:
    plc = _session(force)
    with jit_stats.collect() as stats:
        plc.run_until(Never, max_cycles=SCANS)
    return plc, stats


def test_a_force_on_a_tag_a_rung_writes_keeps_the_run_interpreted() -> None:
    plc, stats = _ran({Motor.name: False})
    assert stats.declines[DECLINE] == 1
    assert not stats.scans.get("compiled")
    stepped = _stepped({Motor.name: False})
    assert dict(plc.state.tags) == stepped[-1]
    # The force discards rung 1's write, so rung 2 reads Motor off.
    assert plc.state.tags[Seen.name] is False
    assert plc.state.tags[Motor.name] is False


def test_a_force_on_an_input_keeps_the_kernel() -> None:
    plc, stats = _ran({Start.name: True})
    assert DECLINE not in stats.declines
    assert stats.scans["compiled"] > 0
    assert dict(plc.state.tags) == _stepped({Start.name: True})[-1]


def test_a_compiled_plc_refuses_a_scan_whose_rung_writes_a_forced_tag() -> None:
    compiled = CompiledPLC(_program(), dt=0.01)
    compiled.force(Start.name, True)
    compiled.step()
    compiled.step_replay()
    compiled.force(Motor.name, False)
    with pytest.raises(
        RuntimeError, match="FkgMotor forced, because a rung or the runtime writes FkgMotor"
    ):
        compiled.step()
    with pytest.raises(RuntimeError, match="FkgMotor"):
        compiled.step_replay()
    compiled.unforce(Motor.name)
    compiled.step()


@pytest.mark.parametrize("forced", [Motor, Start], ids=["written", "input"])
def test_history_across_a_forced_scan_equals_the_scan_stepped(forced) -> None:
    force = {forced.name: forced is Start}
    plc, _stats = _ran(force)
    stepped = _stepped(force)
    kernel = plc._replay_kernel_from(SCANS - 1)
    assert (kernel is None) == (forced is Motor)
    plc._recent_state_cache.clear()
    plc._replay_slabs.clear()
    for scan in (1, 5, 450, SCANS - 300, SCANS - 1):
        assert dict(plc.history.at(scan).tags) == stepped[scan]
        assert dict(plc.replay_to(scan).state.tags) == stepped[scan]


def test_a_released_force_gives_the_kernel_back_after_the_next_checkpoint() -> None:
    plc = _session({Motor.name: False})
    plc.run_until(Never, max_cycles=450)
    plc.unforce(Motor.name)
    plc.run_until(Never, max_cycles=1450)
    twin = _session({Motor.name: False})
    stepped = [dict(twin.state.tags)]
    for scan in range(1, 1901):
        if scan == 451:
            twin.unforce(Motor.name)
        twin.step()
        stepped.append(dict(twin.state.tags))
    assert dict(plc.state.tags) == stepped[-1]
    # The checkpoint at scan 600 records no force, so a replay from it may use the kernel.
    assert plc._replay_kernel_from(300) is None
    assert plc._replay_kernel_from(650) is not None
    plc._recent_state_cache.clear()
    plc._replay_slabs.clear()
    for scan in (300, 449, 450, 451, 700, 1899):
        assert dict(plc.history.at(scan).tags) == stepped[scan]


def test_a_held_system_tag_keeps_the_run_interpreted() -> None:
    """PILOT's probe can hold a system tag that ``force()`` refuses.

    The runtime clears ``rtc.apply_date`` at the end of each scan.  The interpreted scan
    drops that write to the held tag, and the kernel would land it.
    """
    apply_date = system.rtc.apply_date.name

    def session() -> PLC:
        plc = _session({})
        replace_forces(plc, {apply_date: True})
        return plc

    plc = session()
    assert forces_meet_rung_writes((apply_date,), plc._ensure_pdg())
    with jit_stats.collect() as stats:
        plc.run_until(Never, max_cycles=SCANS)
    assert not stats.scans.get("compiled")
    twin = session()
    for _ in range(SCANS):
        twin.step()
    assert dict(plc.state.tags) == dict(twin.state.tags)
    assert plc.state.tags[apply_date] is True


Slots = Block("FkgSlot", TagType.INT, 1, 10)
Spied = Int("FkgSpied")
POINTERS = {
    "choices": Int("FkgChoicePtr", choices={1: "one", 2: "two"}),
    "min and max": Int("FkgRangePtr", min=1, max=3),
}


def _pointer_program(pointer: Int) -> Program:
    """Move a bounded pointer out of its bounds, write through it, read, and move it back.

    The pointer ends each scan in bounds.  So a run's bounds check sees nothing, and only
    the slot that the rung reaches out of bounds shows the force model.
    """
    with Program(strict=False) as program:
        with rung(Start):
            copy(7, pointer)
            copy(9, Slots[pointer])
            copy(Slots[7], Spied)
            copy(1, pointer)
    return program


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("kind", POINTERS)
def test_a_write_through_a_bounded_pointer_counts_out_of_its_bounds(kind: str) -> None:
    program = _pointer_program(POINTERS[kind])
    forced = Slots[7].name

    def session() -> PLC:
        plc = PLC(program, dt=0.01)
        plc.patch({Start.name: True})
        plc.force(forced, 0)
        return plc

    assert forces_meet_rung_writes((forced,), session()._ensure_pdg())
    plc = session()
    with jit_stats.collect() as stats:
        plc.run_until(Never, max_cycles=SCANS)
    assert stats.declines[DECLINE] == 1
    assert not stats.scans.get("compiled")
    twin = session()
    stepped = [dict(twin.state.tags)]
    for _ in range(SCANS):
        twin.step()
        stepped.append(dict(twin.state.tags))
    assert dict(plc.state.tags) == stepped[-1]
    # The force discards the write to the forced slot, so the read finds the forced 0.
    assert plc.state.tags[Spied.name] == 0
    assert plc._replay_kernel_from(SCANS - 2, SCANS - 1) is None
    plc._recent_state_cache.clear()
    plc._replay_slabs.clear()
    for scan in (3, 450, SCANS - 1):
        assert dict(plc.history.at(scan).tags) == stepped[scan]
        assert dict(plc.replay_to(scan).state.tags) == stepped[scan]


@pytest.mark.filterwarnings("ignore")
def test_a_patch_that_puts_a_choices_pointer_out_of_its_bounds_replays_interpreted() -> None:
    pointer = Int("FkgPatchedPtr", external=True, choices={1: "one", 2: "two"})
    with Program(strict=False) as program:
        with rung(Start):
            copy(6, Slots[pointer])
            copy(Slots[8], Spied)
    plc = PLC(program, dt=0.01)
    plc.patch({Start.name: True, pointer.name: 8})
    plc.force(Slots[8].name, 0)
    recorded = {}
    for scan in range(1, 6):
        plc.step()
        recorded[scan] = dict(plc.state.tags)
    assert recorded[5][Spied.name] == 0
    assert plc._replay_kernel_from(3, 4) is None
    plc._recent_state_cache.clear()
    plc._replay_slabs.clear()
    for scan in range(1, 6):
        assert dict(plc.replay_to(scan).state.tags) == recorded[scan]


Level, Local = Int("FkgLevel"), Int("FkgLocal")
RxBusy, RxOk, Enable = Bool("FkgRxBusy"), Bool("FkgRxOk"), Bool("FkgEnable")
_LIVE = ModbusTcpTarget("fkg", "127.0.0.1", port=502, device_id=1)


def _receive_program() -> Program:
    with Program(strict=False) as program:
        with rung(Enable):
            receive(target=_LIVE, remote_start="DS1", dest=Level, receiving=RxBusy, success=RxOk)
        with rung(RxOk):
            copy(Level, Local)
    return program


def test_a_forced_receive_destination_replays_as_it_was_stepped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    futures: list[Future] = []

    def submit(**_kwargs):
        futures.append(Future())
        return futures[-1]

    monkeypatch.setattr(_sr, "_submit_click_receive_request", submit)
    plc = PLC(_receive_program(), dt=0.01)
    plc.force(Level.name, 3)
    plc.patch({Enable.name: True})
    recorded: dict[int, dict] = {}
    for scan in range(1, 7):
        if scan == 5:
            futures[0].set_result(_sr._RequestResult(ok=True, exception_code=0, values=(9,)))
            plc.patch({Enable.name: False})
        plc.step()
        recorded[scan] = dict(plc.state.tags)
    # The force discards the 9 that receive() writes, so the copy below it reads 3.
    assert (recorded[5][Local.name], recorded[5][Level.name]) == (3, 3)
    assert recorded[5][RxOk.name] is True
    assert plc._scan_log.snapshot().io_drains_by_scan
    # The program graph lists the destination and the status bits as written by a rung.
    graph = plc._ensure_pdg()
    for tag in (Level, RxBusy, RxOk):
        assert forces_meet_rung_writes((tag.name,), graph)
    # A live target gets no kernel.  Give the session one, as a how() fork has.
    plc._modbus_stubbed = True
    plc._compiled_replay_kernel = None
    kernel = plc._compiled_replay_supported_kernel()
    assert kernel is not None
    assert plc._replay_kernel_from(5) is None
    plc._recent_state_cache.clear()
    plc._replay_slabs.clear()
    for scan in range(1, 7):
        assert dict(plc.replay_to(scan).state.tags) == recorded[scan]
        assert dict(plc.history.at(scan).tags) == recorded[scan]
    # The kernel writes the recorded answer after its scan, over the force.  It refuses.
    with pytest.raises(RuntimeError, match="FkgLevel forced"):
        plc._compiled_fork_at(5, kernel)
    assert len(futures) == 1
