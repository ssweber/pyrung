"""A force holds its tag for the whole scan, as a CLICK override does.

Every read in the scan sees the forced value, and every write to the tag is discarded.
After the release, the tag keeps the forced value until something writes it.

Two readings from a real CLICK (CLICK V4.00, C2-03CPU, firmware 4.00) set the rule.  An
override is set by hand in CLICK's Data View, so the conformance suite cannot drive one,
and these readings are core tests instead.

- b45: while an override held C2 ON, a contact below ``OUT C2`` read ON.  When the
  override was released, the falling-edge contacts above and below the OUT each fired once.
- b46: while an override held C2 ON, a ``RST C2`` ran, and C2 stayed ON.  After the
  release C2 was still ON.
"""

from __future__ import annotations

import pytest

from pyrung.core import (
    PLC,
    Block,
    Bool,
    Int,
    Program,
    Real,
    TagType,
    Timer,
    copy,
    event_drum,
    fall,
    math,
    on_delay,
    out,
    reset,
    rung,
)


def _b45_program() -> Program:
    c1, c2, c3, c4 = Bool("C1"), Bool("C2"), Bool("C3"), Bool("C4")
    ds1, ds2 = Int("DS1"), Int("DS2")
    with Program(strict=False) as logic:
        with rung(fall(c2)):
            math(ds2 + 1, ds2)
        with rung(c2):
            out(c4)
        with rung(c1):
            out(c2)
        with rung(c2):
            out(c3)
        with rung(fall(c2)):
            math(ds1 + 1, ds1)
    return logic


def _plc(logic: Program) -> PLC:
    """Return an interpreted PLC.  A compiled kernel refuses a force on a tag a rung writes."""
    return PLC(logic, dt=0.01)


def _tags(plc: PLC, *names: str) -> tuple:
    return tuple(plc.current_state.tags.get(name) for name in names)


class TestB45:
    """b45: an override holds C2 for the whole scan, above and below ``OUT C2``."""

    def test_a_contact_below_the_writer_reads_the_force(self) -> None:
        plc = _plc(_b45_program())
        plc.force("C2", True)
        plc.run(3)

        assert _tags(plc, "C2", "C3", "C4") == (True, True, True)

    def test_both_falling_edges_fire_once_after_the_release(self) -> None:
        plc = _plc(_b45_program())
        plc.force("C2", True)
        plc.run(3)
        assert _tags(plc, "DS1", "DS2") == (0, 0)

        plc.unforce("C2")
        plc.step()
        # OUT C2 writes OFF in the release scan, so the edge below it fires there.
        assert _tags(plc, "C2", "DS1", "DS2") == (False, 1, 0)
        plc.step()
        # The edge above the OUT read ON in the release scan, so it fires one scan later.
        assert _tags(plc, "C2", "DS1", "DS2") == (False, 1, 1)
        plc.run(3)
        assert _tags(plc, "DS1", "DS2") == (1, 1)


class TestB46:
    """b46: an override freezes the bit, and the writes made under it are discarded."""

    def test_a_reset_under_the_force_is_discarded(self) -> None:
        c2, c10 = Bool("C2"), Bool("C10", external=True)
        with Program(strict=False) as logic:
            with rung(c10):
                reset(c2)
        plc = _plc(logic)
        plc.force(c2, True)
        plc.step()

        plc.patch({c10.name: True})
        plc.step()
        assert _tags(plc, "C2") == (True,)
        plc.patch({c10.name: False})
        plc.step()

        plc.unforce(c2)
        plc.run(2)
        assert _tags(plc, "C2") == (True,)


class TestEveryType:
    @pytest.mark.parametrize(
        ("tag", "forced", "written"),
        [(Int("FhsInt"), 7, 5), (Real("FhsReal"), 2.5, 9.0)],
        ids=["int", "real"],
    )
    def test_a_forced_word_ignores_a_rung_and_reads_as_forced(self, tag, forced, written) -> None:
        seen = Bool("FhsSeen")
        with Program(strict=False) as logic:
            with rung():
                copy(written, tag)
            with rung(tag == forced):
                out(seen)
        plc = _plc(logic)
        plc.force(tag, forced)
        plc.run(2)
        assert _tags(plc, tag.name, seen.name) == (forced, True)

        plc.unforce(tag)
        plc.step()
        assert _tags(plc, tag.name, seen.name) == (written, False)


Slots = Block("FhsSlot", TagType.INT, 1, 10)


def test_a_forced_pointer_aims_every_write_for_the_whole_scan() -> None:
    pointer = Int("FhsPtr")
    with Program(strict=False) as logic:
        with rung():
            copy(5, pointer)
            copy(9, Slots[pointer])
    plc = _plc(logic)
    plc.force(pointer, 3)
    plc.step()

    assert plc.current_state.tags[pointer.name] == 3
    assert plc.current_state.tags[Slots[3].name] == 9
    assert plc.current_state.tags.get(Slots[5].name, 0) == 0


class TestTimer:
    def _timer_plc(self) -> tuple[PLC, Timer]:
        wait = Timer("FhsWait")
        with Program(strict=False) as logic:
            with rung():
                on_delay(wait, 100)
        return _plc(logic), wait

    def test_a_forced_acc_stays_and_done_follows_it(self) -> None:
        plc, wait = self._timer_plc()
        plc.force(wait.Acc, 50)
        plc.run(20)
        assert _tags(plc, wait.Acc.name, wait.Done.name) == (50, False)

        plc.force(wait.Acc, 150)
        plc.step()
        assert _tags(plc, wait.Acc.name, wait.Done.name) == (150, True)

    def test_the_acc_counts_on_from_the_forced_value_after_the_release(self) -> None:
        plc, wait = self._timer_plc()
        plc.force(wait.Acc, 50)
        plc.run(3)
        plc.unforce(wait.Acc)
        plc.step()
        assert plc.current_state.tags[wait.Acc.name] == 60

    def test_a_forced_done_stays_while_the_acc_runs(self) -> None:
        plc, wait = self._timer_plc()
        plc.force(wait.Done, False)
        plc.run(15)
        acc, done = _tags(plc, wait.Acc.name, wait.Done.name)
        assert done is False
        assert acc >= 100


def test_a_forced_drum_step_holds_the_drum() -> None:
    """Check pyrung's rule for a forced drum step.  Nobody has seen a CLICK do this."""
    step, done = Int("FhsStep"), Bool("FhsDrumDone")
    out1, out2 = Bool("FhsOut1"), Bool("FhsOut2")
    event, clear = Bool("FhsEvent", external=True), Bool("FhsClear", external=True)
    with Program(strict=False) as logic:
        with rung():
            event_drum(
                outputs=[out1, out2],
                events=[event, event, event],
                pattern=[[1, 0], [0, 1], [1, 1]],
                current_step=step,
                completion_flag=done,
            ).reset(clear)
    plc = _plc(logic)
    plc.force(step, 2)
    plc.step()
    assert _tags(plc, step.name, out1.name, out2.name) == (2, False, True)

    # The event moves the drum.  The move writes step 3's row, and the write to the step
    # register is discarded.
    plc.patch({event.name: True})
    plc.step()
    assert _tags(plc, step.name, out1.name, out2.name) == (2, True, True)
    plc.patch({event.name: False})
    plc.step()
    assert plc.current_state.tags[step.name] == 2

    plc.unforce(step)
    plc.run(2)
    assert plc.current_state.tags[step.name] == 2
    # The drum runs on from the step that was forced.
    plc.patch({event.name: True})
    plc.step()
    assert plc.current_state.tags[step.name] == 3


def test_history_of_a_forced_scan_equals_the_scan_stepped() -> None:
    def session() -> PLC:
        plc = PLC(_b45_program(), dt=0.01)
        plc.force("C2", True)
        return plc

    plc = session()
    for scan in range(1, 9):
        if scan == 5:
            plc.unforce("C2")
        plc.step()
    stepped = session()
    expected = {0: dict(stepped.current_state.tags)}
    for scan in range(1, 9):
        if scan == 5:
            stepped.unforce("C2")
        stepped.step()
        expected[scan] = dict(stepped.current_state.tags)
    plc._recent_state_cache.clear()
    plc._replay_slabs.clear()
    for scan in range(1, 9):
        assert dict(plc.history.at(scan).tags) == expected[scan]
        assert dict(plc.replay_to(scan).state.tags) == expected[scan]


def test_a_force_made_inside_a_paused_scan_is_recorded_on_the_next_scan() -> None:
    """The history must record the forces that each scan held, for replay to repeat it."""
    plc = PLC(_b45_program(), dt=0.01)
    plc.step()
    steps = plc._scan_steps()
    next(steps)
    plc.force("C2", True)
    for _ in steps:
        pass
    assert plc.current_state.tags["C2"] is False
    plc.step()
    assert plc.current_state.tags["C2"] is True

    log = plc._scan_log.snapshot()
    assert plc._replay_force_map_at_scan(2, log) == {}
    assert plc._replay_force_map_at_scan(3, log) == {"C2": True}
    plc._recent_state_cache.clear()
    plc._replay_slabs.clear()
    assert plc.replay_to(2).state.tags["C2"] is False
    assert plc.replay_to(3).state.tags["C2"] is True


@pytest.mark.parametrize("again", [5, 6])
@pytest.mark.parametrize("gone", ["clear_forces", "unforce"])
def test_replay_holds_a_force_that_was_removed_and_set_again(again: int, gone: str) -> None:
    speed, fast = Int("Speed"), Bool("Fast")
    with Program(strict=False) as logic:
        with rung():
            copy(1, speed)
        with rung(speed >= 5):
            out(fast)
    plc = PLC(logic, dt=0.01)
    plc.force(speed, 5)
    plc.step()
    plc.clear_forces() if gone == "clear_forces" else plc.unforce(speed)
    plc.force(speed, again)
    plc.run(3)
    plc.clear_forces()
    plc.step()

    assert "cannot repeat" not in str(plc.why(fast, scan=2))
    plc._recent_state_cache.clear()
    plc._replay_slabs.clear()
    for scan, value in enumerate([5, again, again, again, 1], 1):
        for state in (plc.replay_to(scan).state, plc.history.at(scan)):
            assert (state.tags["Speed"], state.tags["Fast"]) == (value, value >= 5)


def test_replay_holds_a_force_that_was_cleared_inside_its_scan() -> None:
    """The clear takes effect from the next scan, so the paused scan keeps its forces."""
    plc = PLC(_b45_program(), dt=0.01)
    plc.force("C2", True)
    plc.step()
    steps = plc._scan_steps()
    next(steps)
    plc.clear_forces()
    for _ in steps:
        pass
    plc.step()
    held = [plc.history.at(scan).tags["C2"] for scan in (1, 2, 3)]
    assert held == [True, True, False]

    plc._recent_state_cache.clear()
    plc._replay_slabs.clear()
    for scan in (1, 2, 3):
        assert plc.replay_to(scan).state.tags["C2"] is held[scan - 1]
