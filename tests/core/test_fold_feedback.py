"""Test long runs over harness analog feedback, and over slots that a run first touches late.

A ``ramp_on`` or ``approach_to`` plant moves its value every scan. So the loop must stop at the
scan where a rung would read that value as crossed. The value there must be the one that
stepping leaves. If no rung can see the value, or the value has settled, the run stays in the loop.

A slot that is absent from the state when a run starts joins it on the first scan that touches it.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest

from pyrung import (
    Block,
    Bool,
    Counter,
    Int,
    Program,
    Real,
    TagType,
    Timer,
    blockcopy,
    branch,
    call,
    copy,
    count_down,
    count_up,
    fall,
    forloop,
    latch,
    math,
    on_delay,
    out,
    rise,
    rung,
    subroutine,
    system,
    time_drum,
)
from pyrung.click import ClickBlocks
from pyrung.core.coast_run import coast_until
from pyrung.core.harness import Coupling, Harness
from pyrung.core.physical import Physical
from pyrung.core.runner import PLC
from tests.core.scan_loop_counts import ScansOutsideLoop

pytestmark = pytest.mark.usefixtures("loop_from_first_scan")

Enable, Hit, Tog = Bool("Enable"), Bool("Hit"), Bool("Tog")
Shown = Real("Shown")
T, Win = Timer.clone("T"), Timer.clone("Win")

_FRESH = itertools.count()


def _ramp(on: float, off: float = 0.0) -> dict[str, Any]:
    return {"ramp_on": on, "ramp_off": off}


def _approach(to: float | str, rate: float) -> dict[str, Any]:
    return {"approach_to": to, "approach_rate": rate}


RAMP = _ramp(1.0, -0.5)
ODD_RAMP = _ramp(0.37, -0.11)
APPROACH = _approach(100.0, 0.3)
PROFILES = [
    pytest.param(RAMP, 5.0, id="ramp"),
    pytest.param(ODD_RAMP, 2.0, id="odd-ramp"),
    pytest.param(APPROACH, 30.0, id="approach"),
]


def _temp(profile: Any) -> Real:
    return Real("Temp", physical=Physical("TempSensor", **profile), link="Enable")


def _plant(
    profile: Any,
    reader: Callable[[Real], None],
    *,
    toggle: bool = False,
    enable: Callable[[], None] | None = None,
    far_s: int = 40,
) -> PLC:
    """Build a PLC with a harness plant, the rungs of *reader* and a far timer.

    The far timer opens a long window for the run to cover.
    """
    Temp = _temp(profile)
    with Program(strict=False) as prog:
        if toggle:
            with rung(~Tog):
                out(Tog)
        if enable is not None:
            enable()
        else:
            with rung():
                out(Enable)
        reader(Temp)
        with rung():
            on_delay(T, far_s, "s")
    plc = PLC(prog, dt=0.010)
    Harness(plc).install()
    return plc


def _latch_at(threshold: float) -> Callable[[Real], None]:
    def reader(temp: Real) -> None:
        with rung(temp >= threshold):
            latch(Hit)

    return reader


def _stepped(make: Callable[[], PLC], scan_id: int) -> PLC:
    ref = make()
    while ref.state.scan_id < scan_id:
        ref.step()
    return ref


def _tags(plc: PLC) -> dict[str, Any]:
    return {k: v for k, v in plc.state.tags.items() if k != "sys.scan_time"}


def _assert_exact(plc: PLC, make: Callable[[], PLC]) -> None:
    ref = _stepped(make, plc.state.scan_id)
    assert _tags(plc) == _tags(ref)


def _first_hit(make: Callable[[], PLC], budget: int = 3_000) -> int | None:
    ref = make()
    for _ in range(budget):
        ref.step()
        if ref.state.tags.get("Hit"):
            return ref.state.scan_id
    return None


def _kernel_scans(plc: PLC) -> ScansOutsideLoop:
    return ScansOutsideLoop(plc)


def _coast(plc: PLC, predicate: Any, budget: int = 3_000, **kwargs: Any) -> tuple[bool, dict]:
    stats: dict[str, int] = {}
    reached = coast_until(plc, predicate, budget=budget, stats=stats, **kwargs)
    return reached, stats


def _hit(state: Any) -> bool:
    return bool(state.tags.get("Hit"))


class TestRunOverAnalogFeedback:
    """A rung comparing the feedback bounds the window, and the run lands on the stepped value."""

    @pytest.mark.parametrize(("profile", "threshold"), PROFILES)
    def test_run_until_lands_on_the_crossing(self, profile: Any, threshold: float) -> None:
        make = lambda: _plant(profile, _latch_at(threshold))  # noqa: E731
        expected = _first_hit(make)
        assert expected is not None
        plc = make()
        counter = _kernel_scans(plc)
        plc.run_until(Hit, max_cycles=3_000)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)
        assert counter["n"] < expected / 5  # the run stays in the loop up to the crossing

    @pytest.mark.parametrize(("profile", "threshold"), PROFILES)
    def test_run_for_is_exact_past_the_crossing(self, profile: Any, threshold: float) -> None:
        make = lambda: _plant(profile, _latch_at(threshold))  # noqa: E731
        plc = make()
        plc.run_for(30.0)
        assert plc.state.tags.get("Hit") is True
        _assert_exact(plc, make)

    @pytest.mark.parametrize(("profile", "threshold"), PROFILES)
    def test_a_condition_on_the_feedback_ends_the_run(self, profile: Any, threshold: float) -> None:
        make = lambda: _plant(profile, _latch_at(1e30))  # noqa: E731
        Temp = _temp(profile)
        stepped = make()
        while not stepped.state.tags.get("Temp", 0.0) >= threshold:
            stepped.step()
        plc = make()
        plc.run_until(Temp >= threshold, max_cycles=3_000)
        assert plc.state.scan_id == stepped.state.scan_id
        assert _tags(plc) == _tags(stepped)

    def test_an_opaque_predicate_on_the_feedback_ends_the_run(self) -> None:
        make = lambda: _plant(RAMP, _latch_at(1e30))  # noqa: E731
        stepped = make()
        while not stepped.state.tags.get("Temp", 0.0) >= 5.0:
            stepped.step()
        plc = make()
        plc.run_until(lambda s: s.tags.get("Temp", 0.0) >= 5.0, max_cycles=3_000)
        assert plc.state.scan_id == stepped.state.scan_id
        assert _tags(plc) == _tags(stepped)

    def test_a_copy_reader_sees_every_value(self) -> None:
        def reader(temp: Real) -> None:
            with rung():
                copy(temp, Shown)
            with rung(Shown >= 5.0):
                latch(Hit)

        make = lambda: _plant(RAMP, reader)  # noqa: E731
        expected = _first_hit(make)
        plc = make()
        plc.run_until(Hit, max_cycles=3_000)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    def test_decay_after_the_enable_drops_is_exact(self) -> None:
        def enable() -> None:
            with rung():
                on_delay(Win, 1_000)
            with rung(~Win.Done):
                out(Enable)

        make = lambda: _plant(RAMP, _latch_at(1e30), enable=enable)  # noqa: E731
        plc = make()
        counter = _kernel_scans(plc)
        plc.run_for(30.0)
        _assert_exact(plc, make)
        assert counter["n"] < 500
        assert plc.state.tags["Temp"] < 0.0

    def test_a_tag_setpoint_moved_by_a_rung_is_exact(self) -> None:
        SetPt = Real("SetPt", default=50.0)

        def make() -> PLC:
            def reader(temp: Real) -> None:
                with rung():
                    on_delay(Win, 7_000)
                with rung(Win.Done):
                    copy(5.0, SetPt)
                with rung(temp >= 20.0):
                    latch(Hit)

            return _plant(_approach("SetPt", 0.3), reader)

        plc = make()
        plc.run_for(30.0)
        _assert_exact(plc, make)

    def test_a_forced_feedback_is_exact(self) -> None:
        def make() -> PLC:
            plc = _plant(RAMP, _latch_at(5.0))
            plc.force("Temp", 2.0)
            return plc

        plc = make()
        plc.run_for(30.0)
        assert plc.state.tags.get("Temp") == 2.0
        _assert_exact(plc, make)

    def test_compiled_replay_seek_matches(self) -> None:
        plc = _plant(RAMP, _latch_at(5.0))
        ran = {}
        for _ in range(1_200):
            plc.step()
            ran[plc.state.scan_id] = plc.state
        seek = plc.replay_to(1_150)
        assert seek.state.scan_id == 1_150
        assert dict(seek.state.tags) == dict(ran[1_150].tags)


class TestFeedbackStaysInTheLoop:
    """A settled plant, or one that no reader can see cross, does not make the run step."""

    @staticmethod
    def _copy_reader(temp: Real) -> None:
        with rung():
            copy(temp, Shown)
        with rung(Shown >= 1e30):
            latch(Hit)

    def test_a_settled_approach_folds_under_a_copy_reader(self) -> None:
        def make() -> PLC:
            return _plant(_approach(100.0, 5.0), self._copy_reader, far_s=800)

        plc = make()
        plc.run_for(40.0)  # the plant is moving and a rung reads every value, so this stretch steps
        assert plc.state.tags["Temp"] < 100.0
        _assert_exact(plc, make)
        while plc.state.tags["Temp"] != plc.state.tags["Shown"] or plc.state.scan_id < 12_000:
            plc.step()
        counter = _kernel_scans(plc)
        plc.run_for(600.0)
        assert counter["n"] < 50
        assert plc.state.tags["Temp"] == pytest.approx(100.0)

    def test_a_replay_steps_on_as_its_source_did(self) -> None:
        """A replay runs its plant on every scan, the same as the harness of the source run.

        A single scan's step is under half an ulp here, so Temp has stopped and must stay stopped.
        """
        plc = _plant(_approach(100.0, 5.0), self._copy_reader, far_s=800)
        ran = {}
        for _ in range(4_000):
            plc.step()
            ran[plc.state.scan_id] = plc.state
        replay = plc.replay_to(1_000)
        assert replay._harness is not None
        assert replay._synthesis is not None
        assert plc._synthesis is not None
        assert len(replay._synthesis.plant) == len(plc._synthesis.plant), "one plant, not two"
        counter = _kernel_scans(replay)
        replay.run_for(30.0)
        assert replay.state.scan_id == 4_000
        assert counter["n"] < 50, "the seek ran in the loop, as a live PLC's does"
        assert replay.state.tags == ran[4_000].tags
        assert replay.state.memory == ran[4_000].memory

        replay._recent_state_cache.clear()
        replay._replay_slabs.clear()
        for scan in (2_000, 3_000, 3_999, 4_000):
            assert replay.history.at(scan).tags["Temp"].hex() == ran[scan].tags["Temp"].hex(), scan
            assert replay.history.at(scan).tags == ran[scan].tags, scan

    def test_a_plant_at_rest_folds_under_a_copy_reader(self) -> None:
        def enable() -> None:
            with rung(Tog, ~Tog):
                out(Enable)

        plc = _plant(_ramp(1.0), self._copy_reader, enable=enable)
        counter = _kernel_scans(plc)
        plc.run_for(30.0)
        assert counter["n"] < 50
        assert plc.state.tags.get("Temp", 0.0) == 0.0

    def test_an_unread_value_folds(self) -> None:
        def reader(temp: Real) -> None:
            with rung():
                math(temp * 2.0, Shown)

        make = lambda: _plant(RAMP, reader)  # noqa: E731
        plc = make()
        counter = _kernel_scans(plc)
        plc.run_for(30.0)
        assert counter["n"] < 50
        assert plc.state.tags["Shown"] > 50.0
        _assert_exact(plc, make)

    def test_a_far_comparison_folds_to_the_timer(self) -> None:
        make = lambda: _plant(RAMP, _latch_at(1e30))  # noqa: E731
        plc = make()
        counter = _kernel_scans(plc)
        plc.run_for(30.0)
        assert counter["n"] < 50
        _assert_exact(plc, make)

    def test_a_coast_runs_over_a_settled_plant(self) -> None:
        make = lambda: _plant(_approach(0.0, 0.3), _latch_at(1e30), toggle=True)  # noqa: E731
        plc = make()
        _reached, stats = _coast(plc, _hit, budget=3_000, predicate_reads=frozenset({"Hit"}))
        assert stats["stretched_scans"] > 2_500
        _assert_exact(plc, make)

    def test_a_coast_runs_beside_a_plant_at_rest(self) -> None:
        def enable() -> None:
            with rung(Bool("Never")):
                out(Enable)

        make = lambda: _plant(RAMP, _latch_at(1e30), toggle=True, enable=enable)  # noqa: E731
        plc = make()
        _reached, stats = _coast(plc, _hit, budget=3_000, predicate_reads=frozenset({"Hit"}))
        assert stats["stretched_scans"] > 2_500
        _assert_exact(plc, make)

    def test_a_coast_runs_over_a_plant_that_repeats_with_it(self) -> None:
        def enable() -> None:
            with rung(Tog):
                out(Enable)

        ramp = _ramp(1.0, -1.0)
        make = lambda: _plant(ramp, _latch_at(1e30), toggle=True, enable=enable)  # noqa: E731
        plc = make()
        _reached, stats = _coast(plc, _hit, budget=3_000, predicate_reads=frozenset({"Hit"}))
        assert stats["stretched_scans"] > 2_500
        _assert_exact(plc, make)


class TestCoastOverAMovingPlant:
    """With a plant that is still moving under a cycle, the coast lands where stepping lands."""

    @pytest.mark.parametrize(("profile", "threshold"), PROFILES)
    def test_coast_lands_on_the_crossing(self, profile: Any, threshold: float) -> None:
        make = lambda: _plant(profile, _latch_at(threshold), toggle=True)  # noqa: E731
        expected = _first_hit(make)
        plc = make()
        reached, _stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    def test_the_plant_is_exact_with_no_crossing(self) -> None:
        make = lambda: _plant(RAMP, _latch_at(1e30), toggle=True)  # noqa: E731
        plc = make()
        _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert plc.state.tags["Temp"] == pytest.approx(0.01 * (plc.state.scan_id - 1))
        _assert_exact(plc, make)

    def test_an_enable_toggled_by_the_cycle_is_exact(self) -> None:
        def enable() -> None:
            with rung(Tog):
                out(Enable)

        make = lambda: _plant(ODD_RAMP, _latch_at(2.0), toggle=True, enable=enable)  # noqa: E731
        expected = _first_hit(make)
        plc = make()
        reached, _stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    def test_an_opaque_predicate_on_the_feedback(self) -> None:
        make = lambda: _plant(RAMP, _latch_at(1e30), toggle=True)  # noqa: E731
        stepped = make()
        while not stepped.state.tags.get("Temp", 0.0) >= 5.0:
            stepped.step()
        plc = make()
        reached, _stats = _coast(plc, lambda s: s.tags.get("Temp", 0.0) >= 5.0)
        assert reached
        assert plc.state.scan_id == stepped.state.scan_id
        assert _tags(plc) == _tags(stepped)

    def test_a_callback_beside_the_plant_cannot_hide_its_crossing(self) -> None:
        def make() -> PLC:
            plc = _plant(RAMP, _latch_at(5.0), toggle=True)
            plc.when(lambda s: bool(s.tags.get("Tog"))).do(lambda s: None)
            return plc

        expected = _first_hit(make)
        plc = make()
        reached, _stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)


def _counter() -> Any:
    counter = Counter.clone("C")
    with rung(Tog):
        count_up(counter, 99999).reset(Bool("R"))
    return counter.Acc


def _down_counter() -> Any:
    counter = Counter.clone("C")
    with rung(Tog):
        count_down(counter, -99999).reset(Bool("R"))
    return counter.Acc


def _timer() -> Any:
    timer = Timer.clone("Q")
    with rung():
        on_delay(timer, 900, "s")
    return timer.Acc


def _drum() -> Any:
    acc = Int("DAcc")
    with rung():
        time_drum(
            outputs=[Bool("O1"), Bool("O2")],
            presets=[900, 900],
            unit="s",
            pattern=[[1, 0], [0, 1]],
            current_step=Int("Step"),
            accumulator=acc,
            completion_flag=Bool("DDone"),
        ).reset(Bool("R"))
    return acc


def _on_an_accumulator(
    source: Callable[[], Any],
    feedback: str,
    profile: Any,
    threshold: float,
    *,
    mirrored: bool = False,
) -> Callable[[], PLC]:
    """Build a PLC whose plant writes an accumulator, under a cycle that the toggle repeats."""

    def make() -> PLC:
        with Program(strict=False) as prog:
            with rung(~Tog):
                out(Tog)
            with rung():
                out(Enable)
            acc = source()
            shown = acc
            if mirrored:
                shown = Int("Mir")
                with rung():
                    copy(acc, shown)
            with rung(shown >= threshold):
                latch(Hit)
            with rung():
                on_delay(T, 40, "s")
        plc = PLC(prog, dt=0.010)
        harness = Harness(plc)
        harness.set_overrides({feedback: Coupling("Enable", feedback, Physical("S", **profile))})
        harness.install()
        return plc

    return make


FAST_APPROACH = _approach(30000.0, 0.1)
SHORT_APPROACH = _approach(5000.0, 0.2)
STEEP_RAMP = _ramp(100.0)
ACCUMULATOR_PLANTS = [
    pytest.param(_counter, "C_Acc", FAST_APPROACH, 20000, id="counter-approach"),
    pytest.param(_counter, "C_Acc", SHORT_APPROACH, 4000, id="counter-short-approach"),
    pytest.param(_counter, "C_Acc", STEEP_RAMP, 800, id="counter-ramp"),
    pytest.param(_down_counter, "C_Acc", FAST_APPROACH, 20000, id="down-counter-approach"),
    pytest.param(_timer, "Q_Acc", FAST_APPROACH, 20000, id="timer-approach"),
    pytest.param(_timer, "Q_Acc", STEEP_RAMP, 800, id="timer-ramp"),
    pytest.param(_drum, "DAcc", FAST_APPROACH, 20000, id="drum-approach"),
    pytest.param(_drum, "DAcc", STEEP_RAMP, 800, id="drum-ramp"),
]


class TestPlantOnAnAccumulator:
    """A plant on an accumulator has no constant rate, so the run never extrapolates it."""

    @pytest.mark.parametrize(("source", "feedback", "profile", "threshold"), ACCUMULATOR_PLANTS)
    def test_a_coast_reaches_the_crossing(
        self, source: Any, feedback: str, profile: Any, threshold: float
    ) -> None:
        make = _on_an_accumulator(source, feedback, profile, threshold)
        expected = _first_hit(make)
        assert expected is not None
        plc = make()
        reached, _stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    @pytest.mark.parametrize(
        ("source", "feedback"),
        [
            pytest.param(_counter, "C_Acc", id="counter"),
            pytest.param(_timer, "Q_Acc", id="timer"),
            pytest.param(_drum, "DAcc", id="drum"),
        ],
    )
    def test_a_copy_of_it_steps_too(self, source: Any, feedback: str) -> None:
        make = _on_an_accumulator(source, feedback, SHORT_APPROACH, 4000, mirrored=True)
        expected = _first_hit(make)
        assert expected is not None
        plc = make()
        reached, _stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    @pytest.mark.parametrize(("source", "feedback", "profile", "threshold"), ACCUMULATOR_PLANTS)
    def test_a_run_until_lands_on_the_crossing(
        self, source: Any, feedback: str, profile: Any, threshold: float
    ) -> None:
        make = _on_an_accumulator(source, feedback, profile, threshold)
        expected = _first_hit(make)
        plc = make()
        plc.run_until(Hit, max_cycles=3_000)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)


class TestAPlantLinkedToAnAccumulator:
    """A plant at rest repeats, and a link to an accumulator ends the stretch."""

    @staticmethod
    def _make(link: str, source: Callable[[], Any], threshold: float) -> Callable[[], PLC]:
        def make() -> PLC:
            temp = Real("Temp", physical=Physical("S", ramp_on=1.0, ramp_off=-0.5), link=link)
            with Program(strict=False) as prog:
                with rung(~Tog):
                    out(Tog)
                source()
                with rung(temp >= threshold):
                    latch(Hit)
            plc = PLC(prog, dt=0.010)
            Harness(plc).install()
            return plc

        return make

    @pytest.mark.parametrize(
        ("link", "source", "threshold", "first"),
        [
            pytest.param("C_Acc:300", _counter, 0.005, 600, id="counter"),
            pytest.param("C_Acc:50", _counter, 0.01, 100, id="counter-near"),
            pytest.param("Q_Acc:5", _timer, 0.5, 550, id="timer"),
        ],
    )
    def test_the_run_reaches_the_link(
        self, link: str, source: Any, threshold: float, first: int
    ) -> None:
        make = self._make(link, source, threshold)
        assert _first_hit(make) == first
        plc = make()
        reached, _stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert plc.state.scan_id == first
        _assert_exact(plc, make)

    def test_the_plant_is_exact_after_the_link_passes(self) -> None:
        make = self._make("C_Acc:300", _counter, 1e30)
        plc = make()
        _coast(plc, _hit, budget=2_600, predicate_reads=frozenset({"Hit"}))
        reference = _stepped(make, plc.state.scan_id)
        assert _tags(plc) == _tags(reference)
        assert plc.state.tags["Temp"] != 0.0
        for _ in range(5):
            plc.step()
            reference.step()
        assert _tags(plc) == _tags(reference)


class TestDeclaredPredicateOnTheFeedback:
    """A declared read of a plant, with no comparison, gives the run only the value to go by."""

    @staticmethod
    def _past_five(state: Any) -> bool:
        return state.tags.get("Temp", 0.0) >= 5.0

    @pytest.mark.parametrize("toggle", [False, True])
    def test_it_ends_the_run_on_the_crossing(self, toggle: bool) -> None:
        make = lambda: _plant(RAMP, _latch_at(1e30), toggle=toggle)  # noqa: E731
        stepped = make()
        while not self._past_five(stepped.state):
            stepped.step()
        plc = make()
        reached, _stats = _coast(plc, self._past_five, predicate_reads=frozenset({"Temp"}))
        assert reached
        assert plc.state.scan_id == stepped.state.scan_id
        assert _tags(plc) == _tags(stepped)

    def test_a_declared_read_of_the_feedback(self) -> None:
        make = lambda: _plant(RAMP, _latch_at(1e30))  # noqa: E731
        stepped = make()
        while not self._past_five(stepped.state):
            stepped.step()
        plc = make()
        counter = _kernel_scans(plc)
        reached, _stats = _coast(
            plc,
            self._past_five,
            predicate_reads=frozenset({"Temp"}),
        )
        assert reached
        assert plc.state.scan_id == stepped.state.scan_id
        assert counter["n"] < 50
        assert _tags(plc) == _tags(stepped)


def _banked(
    reader: Callable[[Any, Int], None],
    *,
    toggle: bool = False,
    named: bool = True,
    size: int = 8,
    slot: int = 2,
    profile: Any = RAMP,
    enable: bool = True,
) -> Callable[[], PLC]:
    """Build a PLC with a plant in a block slot, the rungs of *reader* and a far timer.

    If *named* is true, a far comparison names the slot, and that declares the plant.
    Otherwise an override adds the plant and no rung names the slot.
    """

    def make() -> PLC:
        bank = Block("Bk", TagType.REAL, 1, size)
        if named:
            bank.slot(slot, physical=Physical("S", **profile), link="Enable")
        pointer = Int("Idx", default=slot)
        with Program(strict=False) as prog:
            if toggle:
                with rung(~Tog):
                    out(Tog)
            if enable:
                with rung():
                    out(Enable)
            else:
                with rung(Bool("Never")):
                    out(Enable)
            reader(bank, pointer)
            if named:
                with rung(bank[slot] >= 1e30):
                    out(Bool("Far"))
            with rung():
                on_delay(T, 40, "s")
        plc = PLC(prog, dt=0.010)
        harness = Harness(plc)
        if not named:
            physical = Physical("S", **profile)
            harness.set_overrides({f"Bk{slot}": Coupling("Enable", f"Bk{slot}", physical)})
        harness.install()
        return plc

    return make


def _compare_through(bank: Any, pointer: Int) -> None:
    with rung(bank[pointer] >= 5.0):
        latch(Hit)


def _compare_through_a_bounded_pointer(bank: Any, _pointer: Int) -> None:
    with rung(bank[Int("Bounded", default=2, min=1, max=4)] >= 5.0):
        latch(Hit)


def _copy_through(bank: Any, pointer: Int) -> None:
    with rung():
        copy(bank[pointer], Shown)
    with rung(Shown >= 5.0):
        latch(Hit)


def _compare_in_a_loop(bank: Any, _pointer: Int) -> None:
    with rung():
        with forloop(4) as loop:
            with rung(bank[loop.idx + 1] >= 5.0):
                latch(Hit)


def _compare_through_two_pointers(bank: Any, pointer: Int) -> None:
    with rung(bank[pointer + Int("Off")] >= 5.0):
        latch(Hit)


def _compare_on_a_branch(bank: Any, pointer: Int) -> None:
    with rung():
        with branch(bank[pointer] >= 5.0):
            latch(Hit)


def _compare_in_a_subroutine(bank: Any, pointer: Int) -> None:
    with subroutine("ReadBank"):
        with rung(bank[pointer] >= 5.0):
            latch(Hit)
    with rung():
        call("ReadBank")


POINTER_READERS = [
    pytest.param(_compare_through, id="compare"),
    pytest.param(_compare_through_a_bounded_pointer, id="bounded"),
    pytest.param(_copy_through, id="copy"),
    pytest.param(_compare_in_a_loop, id="loop"),
    pytest.param(_compare_through_two_pointers, id="two-pointers"),
    pytest.param(_compare_on_a_branch, id="branch"),
    pytest.param(_compare_in_a_subroutine, id="subroutine"),
]


class TestPlantReadThroughAPointer:
    """``B[Idx]`` names no slot, so the read goes by the block that holds the plant."""

    @pytest.mark.parametrize("reader", POINTER_READERS)
    def test_run_until_lands_on_the_read(self, reader: Any) -> None:
        make = _banked(reader)
        expected = _first_hit(make)
        plc = make()
        plc.run_until(Hit, max_cycles=800)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    @pytest.mark.parametrize("reader", POINTER_READERS)
    def test_a_coast_does_not_carry_it_past_the_read(self, reader: Any) -> None:
        make = _banked(reader, toggle=True)
        expected = _first_hit(make)
        plc = make()
        reached, _stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    def test_a_slot_no_rung_names(self) -> None:
        make = _banked(_compare_through, named=False)
        expected = _first_hit(make)
        plc = make()
        plc.run_until(Hit, max_cycles=800)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    def test_a_block_too_big_to_list(self) -> None:
        make = _banked(_compare_through_two_pointers, size=2_000, slot=1_500)
        expected = _first_hit(make)
        plc = make()
        plc.run_until(Hit, max_cycles=800)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    def test_a_timer_behind_the_read_runs_exact(self) -> None:
        def reader(bank: Any, pointer: Int) -> None:
            with rung(bank[pointer] >= 5.0):
                on_delay(Win, 99, "s")
            with rung(Win.Acc > 0):
                latch(Hit)

        make = _banked(reader)
        plc = make()
        plc.run_for(8.0)
        assert plc.state.tags["Hit"] is True
        _assert_exact(plc, make)

    def test_an_instruction_condition_runs_exact(self) -> None:
        def reader(bank: Any, pointer: Int) -> None:
            with rung():
                on_delay(Win, 99, "s").reset(bank[pointer] >= 5.0)

        make = _banked(reader)
        plc = make()
        plc.run_for(8.0)
        _assert_exact(plc, make)
        ref = _stepped(make, plc.state.scan_id)
        assert plc.state.memory.get("_frac:Win_Acc") == ref.state.memory.get("_frac:Win_Acc")

    def test_compiled_replay_seek_matches(self) -> None:
        def reader(bank: Any, pointer: Int) -> None:
            with rung(bank[pointer] >= 14.5):
                latch(Hit)

        plc = _banked(reader)()
        ran = {}
        for _ in range(1_600):
            plc.step()
            ran[plc.state.scan_id] = plc.state
        for target in (1_449, 1_460, 1_599):
            seek = plc.replay_to(target)
            assert seek.state.scan_id == target
            assert dict(seek.state.tags) == dict(ran[target].tags)

    @pytest.mark.parametrize("kind", ["int", "real"])
    def test_a_tag_mapped_onto_the_bank(self, kind: str) -> None:
        def make() -> PLC:
            blocks = ClickBlocks()
            if kind == "int":
                bank = blocks.ds
                ramp = Physical("S", ramp_on=130.0)
                temp: Any = Int("Mapped", physical=ramp, link="Enable")
                threshold: float = 500
            else:
                bank = blocks.df
                temp = Real("Mapped", physical=Physical("S", **RAMP), link="Enable")
                threshold = 5.0
            temp.map_to(bank[2])
            pointer = Int("Idx", default=2)
            with Program(strict=False) as prog:
                with rung():
                    out(Enable)
                with rung(bank[pointer] >= threshold):
                    latch(Hit)
                with rung():
                    on_delay(T, 40, "s")
            plc = PLC(prog, dt=0.010)
            Harness(plc).install()
            return plc

        expected = _first_hit(make)
        plc = make()
        plc.run_until(Hit, max_cycles=800)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)


class TestPointerReadsStayInTheLoop:
    """A pointer that cannot show a moving plant does not make the run step."""

    @staticmethod
    def _folds(make: Callable[[], PLC]) -> None:
        plc = make()
        counter = _kernel_scans(plc)
        plc.run_for(8.0)
        assert counter["n"] < 50
        _assert_exact(plc, make)

    def test_a_read_nothing_can_see(self) -> None:
        def reader(bank: Any, pointer: Int) -> None:
            with rung():
                copy(bank[pointer], Shown)

        self._folds(_banked(reader))

    def test_a_pointer_into_another_block(self) -> None:
        def reader(_bank: Any, pointer: Int) -> None:
            other = Block("Ot", TagType.REAL, 1, 8)
            with rung(other[pointer] >= 5.0):
                latch(Hit)

        self._folds(_banked(reader))

    def test_a_write_through_a_pointer(self) -> None:
        def reader(bank: Any, pointer: Int) -> None:
            with rung(Bool("Never")):
                copy(0.0, bank[pointer])

        self._folds(_banked(reader))

    def test_a_settled_plant(self) -> None:
        self._folds(_banked(_compare_through, profile=_approach(0.0, 0.3)))

    def test_a_plant_at_rest(self) -> None:
        self._folds(_banked(_compare_through, enable=False))

    def test_a_settled_plant_under_a_coast(self) -> None:
        make = _banked(_compare_through, profile=_approach(0.0, 0.3), toggle=True)
        plc = make()
        _reached, stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert stats["stretched_scans"] > 2_500
        _assert_exact(plc, make)


def _behind_a_pointer(
    writer: Callable[[Any], None],
    *,
    plant: bool = True,
    kind: TagType = TagType.REAL,
) -> Callable[[], PLC]:
    """Build a PLC where *writer* fills ``Cb[3]`` and rungs read that slot as ``Cb[Jx]``."""

    def make() -> PLC:
        slots = Block("Cb", kind, 1, 8)
        index = Int("Jx", default=3)
        with Program(strict=False) as prog:
            if plant:
                with rung():
                    out(Enable)
            writer(slots)
            with rung(slots[index] >= 5):
                latch(Hit)
            with rung(slots[index] >= 5):
                on_delay(Timer.clone("Q"), 99, "s")
            with rung():
                on_delay(T, 40, "s")
        plc = PLC(prog, dt=0.010)
        Harness(plc).install()
        return plc

    return make


def _copy_a_plant_through_a_pointer(slots: Any) -> None:
    bank = Block("Bk", TagType.REAL, 1, 8)
    bank.slot(2, physical=Physical("S", ramp_on=1.0), link="Enable")
    with rung():
        copy(bank[Int("Idx", default=2)], slots[3])
    with rung(bank[2] >= 1e30):
        out(Bool("Far"))


def _copy_a_plant_slot(slots: Any) -> None:
    bank = Block("Bk", TagType.REAL, 1, 8)
    bank.slot(2, physical=Physical("S", ramp_on=1.0), link="Enable")
    with rung():
        copy(bank[2], slots[3])
    with rung(bank[2] >= 1e30):
        out(Bool("Far"))


def _copy_a_plant(slots: Any) -> None:
    with rung():
        copy(_temp(_ramp(1.0)), slots[3])


def _copy_an_accumulator(slots: Any) -> None:
    timer = Timer.clone("D")
    with rung():
        on_delay(timer, 90, "s")
    with rung():
        copy(timer.Acc, slots[3])


def _count_in_a_slot(slots: Any) -> None:
    with rung():
        math(slots[3] + 1, slots[3])


REBUILT_THROUGH_A_POINTER = [
    pytest.param(_copy_a_plant_through_a_pointer, True, TagType.REAL, id="plant-by-pointer"),
    pytest.param(_copy_a_plant_slot, True, TagType.REAL, id="plant-slot"),
    pytest.param(_copy_a_plant, True, TagType.REAL, id="plant-tag"),
    pytest.param(_copy_an_accumulator, False, TagType.INT, id="timer"),
    pytest.param(_count_in_a_slot, False, TagType.INT, id="self-calc"),
]


class TestOutputReadThroughAPointer:
    """A slot that a pointer can reach has a reader, whatever writes the slot and however."""

    @pytest.mark.parametrize(("writer", "plant", "kind"), REBUILT_THROUGH_A_POINTER)
    def test_run_until_stops_on_the_crossing(self, writer: Any, plant: bool, kind: TagType) -> None:
        make = _behind_a_pointer(writer, plant=plant, kind=kind)
        expected = _first_hit(make, budget=4_000)
        assert expected is not None
        plc = make()
        plc.run_until(Hit, max_cycles=4_000)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    @pytest.mark.parametrize(("writer", "plant", "kind"), REBUILT_THROUGH_A_POINTER)
    def test_run_for_is_exact(self, writer: Any, plant: bool, kind: TagType) -> None:
        make = _behind_a_pointer(writer, plant=plant, kind=kind)
        plc = make()
        plc.run_for(30.0)
        _assert_exact(plc, make)

    @pytest.mark.parametrize(("writer", "plant", "kind"), REBUILT_THROUGH_A_POINTER)
    def test_a_coast_stops_on_the_crossing(self, writer: Any, plant: bool, kind: TagType) -> None:
        make = _behind_a_pointer(writer, plant=plant, kind=kind)
        expected = _first_hit(make, budget=4_000)
        plc = make()
        reached, _stats = _coast(plc, _hit, budget=4_000, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    def test_a_mapped_accumulator(self) -> None:
        def make() -> PLC:
            blocks = ClickBlocks()
            timer = Timer.clone("D")
            timer.Acc.map_to(blocks.ds[5])
            with Program(strict=False) as prog:
                with rung():
                    on_delay(timer, 90, "s")
                with rung(blocks.ds[Int("Jx", default=5)] >= 5):
                    latch(Hit)
                with rung():
                    on_delay(T, 40, "s")
            return PLC(prog, dt=0.010)

        expected = _first_hit(make, budget=4_000)
        assert expected == 500
        plc = make()
        plc.run_until(Hit, max_cycles=4_000)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    def test_copies_a_value_walks_through(self) -> None:
        """Each copy reads the slot that the next copy writes, so a value takes scans to arrive."""

        def make() -> PLC:
            slots = Block("Cb", TagType.INT, 1, 8)
            index = Int("Jx", default=1)
            timer = Timer.clone("D")
            with Program(strict=False) as prog:
                with rung():
                    on_delay(timer, 5, "s")
                with rung(slots[index + 3] >= 7):
                    latch(Hit)
                with rung():
                    copy(slots[index + 2], slots[4])
                with rung():
                    copy(slots[index + 1], slots[3])
                with rung():
                    copy(slots[index], slots[2])
                with rung(timer.Done):
                    copy(7, slots[1])
                with rung():
                    on_delay(T, 40, "s")
            return PLC(prog, dt=0.010)

        expected = _first_hit(make, budget=4_000)
        assert expected is not None
        plc = make()
        plc.run_until(Hit, max_cycles=4_000)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    def test_a_range_through_a_pointer(self) -> None:
        def make() -> PLC:
            slots = Block("Cb", TagType.INT, 1, 8)
            shown = Block("Od", TagType.INT, 1, 2)
            index = Int("Jx", default=3)
            with Program(strict=False) as prog:
                _copy_an_accumulator(slots)
                with rung():
                    blockcopy(slots.select(index, index + 1), shown.select(1, 2))
                with rung(shown[1] >= 5):
                    latch(Hit)
                with rung():
                    on_delay(T, 40, "s")
            return PLC(prog, dt=0.010)

        expected = _first_hit(make, budget=4_000)
        assert expected == 500
        plc = make()
        plc.run_until(Hit, max_cycles=4_000)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)


def _readout_behind_a_pointer(*, cycle: bool, gated: bool, through_copy: bool) -> Callable[[], PLC]:
    """Build a PLC that displays a slow timer.

    It runs ``math(Total - Timer.Acc, Cb[3])`` and reads the result as ``Cb[Jx]``.
    """

    def make() -> PLC:
        slots = Block("Cb", TagType.INT, 1, 8)
        index = Int("Jx", default=3)
        total = Int("TotalT", default=60)
        go = Bool("Go", default=True)
        toggle = Bool("Tog")
        timer = Timer.clone("D")
        with Program(strict=False) as prog:
            if cycle:
                with rung(~toggle):
                    out(toggle)
            with rung():
                on_delay(timer, 90, "min")
            with rung(go) if gated else rung():
                math(total - timer.Acc, slots[3])
            if through_copy:
                seen = Int("Seen")
                with rung():
                    copy(slots[index], seen)
                with rung(seen != 0, seen <= 58):
                    latch(Hit)
            else:
                with rung(slots[index] != 0, slots[index] <= 58):
                    latch(Hit)
            with rung():
                on_delay(T, 90, "min")
        return PLC(prog, dt=0.1)

    return make


class TestAReadoutThroughAPointer:
    """The value stays longer than a cycle's ring is long, so only the reader can stop a stretch."""

    @pytest.mark.parametrize("cycle", [False, True], ids=["plain", "cycling"])
    @pytest.mark.parametrize("gated", [False, True], ids=["always", "gated"])
    @pytest.mark.parametrize("through_copy", [False, True], ids=["contact", "copied"])
    def test_a_stop_lands_on_the_crossing(
        self, cycle: bool, gated: bool, through_copy: bool
    ) -> None:
        make = _readout_behind_a_pointer(cycle=cycle, gated=gated, through_copy=through_copy)
        expected = _first_hit(make, budget=2_000)
        assert expected is not None

        plain = make()
        plain.run_until(Hit, max_cycles=2_000)
        assert plain.state.scan_id == expected
        _assert_exact(plain, make)

        coasted = make()
        reached, _stats = _coast(coasted, _hit, budget=2_000, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert coasted.state.scan_id == expected
        _assert_exact(coasted, make)


SECOND = system.rtc.second


def _mapped_slot(slots: Any) -> Int:
    """Return a name mapped to ``Cb[3]``. The name is on the slot, but not on the block."""
    name = Int("Cp")
    name.map_to(slots[3])
    return name


def _read_by_contact(slots: Any, index: Int) -> None:
    with rung(slots[index] == Int("Want")):
        latch(Hit)


def _clock_copied(slots: Any, index: Int) -> None:
    with rung():
        copy(SECOND, _mapped_slot(slots))
    _read_by_contact(slots, index)


def _clock_calculated(slots: Any, index: Int) -> None:
    with rung():
        math(SECOND + 1, _mapped_slot(slots))
    _read_by_contact(slots, index)


def _clock_chained(slots: Any, index: Int) -> None:
    middle = Int("Mid")
    with rung():
        copy(SECOND, middle)
    with rung():
        copy(middle, _mapped_slot(slots))
    _read_by_contact(slots, index)


def _clock_read_in_a_subroutine(slots: Any, index: Int) -> None:
    with rung():
        copy(SECOND, _mapped_slot(slots))
    with subroutine("Sb"):
        _read_by_contact(slots, index)
    with rung():
        call("Sb")


def _clock_read_in_a_loop(slots: Any, index: Int) -> None:
    seen = Int("Seen")
    with rung():
        copy(SECOND, _mapped_slot(slots))
    with rung():
        with forloop(1):
            copy(slots[index], seen)
    with rung(seen == Int("Want")):
        latch(Hit)


def _clock_read_gating_an_out(slots: Any, index: Int) -> None:
    held = Bool("Held")
    with rung():
        copy(SECOND, _mapped_slot(slots))
    with rung(slots[index] == Int("Want")):
        out(held)
    with rung(held):
        latch(Hit)


def _clock_in_a_mapped_block(slots: Any, index: Int) -> None:
    names = Block("Sn", TagType.INT, 1, 4)
    names.map_to(slots.select(1, 4))
    with rung():
        copy(SECOND, names[3])
    _read_by_contact(slots, index)


CLOCK_ON_A_MAPPED_NAME = [
    pytest.param(_clock_copied, id="copy"),
    pytest.param(_clock_calculated, id="calc"),
    pytest.param(_clock_chained, id="chain"),
    pytest.param(_clock_read_in_a_subroutine, id="subroutine"),
    pytest.param(_clock_read_in_a_loop, id="forloop"),
    pytest.param(_clock_read_gating_an_out, id="gating-out"),
    pytest.param(_clock_in_a_mapped_block, id="mapped-block"),
]


def _clock_behind_a_pointer(body: Callable[[Any, Int], None], *, cycle: bool) -> Callable[[], PLC]:
    def make() -> PLC:
        slots = Block("Cb", TagType.INT, 1, 8)
        index = Int("Jx", default=3)
        with Program(strict=False) as prog:
            if cycle:
                with rung(~Tog):
                    out(Tog)
            body(slots, index)
            with rung():
                on_delay(T, 400, "s")
        plc = PLC(prog, dt=0.010)
        plc.patch({"Want": 7})
        plc.set_rtc(datetime(2026, 1, 5, 12, 0, 0))
        return plc

    return make


class TestAClockCopyThroughAPointer:
    """A mirror of the clock on a mapped name has a reader that only the block can show."""

    @pytest.mark.parametrize("body", CLOCK_ON_A_MAPPED_NAME)
    def test_run_until_stops_on_the_crossing(self, body: Any) -> None:
        make = _clock_behind_a_pointer(body, cycle=False)
        expected = _first_hit(make)
        assert expected is not None
        plc = make()
        plc.run_until(Hit, max_cycles=3_000)
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    @pytest.mark.parametrize("body", CLOCK_ON_A_MAPPED_NAME)
    def test_run_for_is_exact(self, body: Any) -> None:
        make = _clock_behind_a_pointer(body, cycle=False)
        plc = make()
        plc.run_for(30.0)
        _assert_exact(plc, make)

    @pytest.mark.parametrize("body", CLOCK_ON_A_MAPPED_NAME)
    def test_a_coast_stops_on_the_crossing(self, body: Any) -> None:
        make = _clock_behind_a_pointer(body, cycle=True)
        expected = _first_hit(make)
        assert expected is not None
        plc = make()
        reached, _stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)

    def test_a_declared_index_keeps_the_mirror(self) -> None:
        """With a bounded index, the graph lists the reader and the run stays in the loop."""

        def make() -> PLC:
            slots = Block("Cb", TagType.INT, 1, 8)
            with Program(strict=False) as prog:
                _clock_copied(slots, Int("Jx", default=3, min=1, max=8))
                with rung():
                    on_delay(T, 400, "s")
            plc = PLC(prog, dt=0.010)
            plc.patch({"Want": 7})
            plc.set_rtc(datetime(2026, 1, 5, 12, 0, 0))
            return plc

        plc = make()
        scans = _kernel_scans(plc)
        plc.run_until(Hit, max_cycles=3_000)
        assert plc.state.scan_id == _first_hit(make)
        assert scans["n"] < 100
        _assert_exact(plc, make)


class TestOutputsThatStayUnread:
    """A pointer that cannot show the output does not make the run step."""

    @staticmethod
    def _folds(reader: Callable[[Any], None]) -> None:
        def make() -> PLC:
            slots = Block("Cb", TagType.INT, 1, 8)
            with Program(strict=False) as prog:
                _copy_an_accumulator(slots)
                reader(slots)
                with rung():
                    on_delay(T, 40, "s")
            return PLC(prog, dt=0.010)

        plc = make()
        counter = _kernel_scans(plc)
        plc.run_for(8.0)
        assert counter["n"] < 50
        _assert_exact(plc, make)

    def test_a_write_through_a_pointer(self) -> None:
        def reader(slots: Any) -> None:
            with rung(Bool("Never")):
                copy(0, slots[Int("Jx", default=3)])

        self._folds(reader)

    def test_a_pointer_into_another_block(self) -> None:
        def reader(_slots: Any) -> None:
            other = Block("Ot", TagType.INT, 1, 8)
            with rung(other[Int("Jx", default=3)] >= 5):
                latch(Hit)

        self._folds(reader)

    def test_a_bounded_pointer_short_of_the_output(self) -> None:
        def reader(slots: Any) -> None:
            with rung(slots[Int("Jx", default=5, min=5, max=6)] >= 5):
                latch(Hit)

        self._folds(reader)


class TestBoolFeedbackUnderACoast:
    """A bool plant runs on real timers, so a cold start must watch the timers as they appear."""

    @staticmethod
    def _bool_plant(physical: Physical, reader: Callable[[Bool], None]) -> PLC:
        Fb = Bool("Fb", physical=physical, link="Enable")
        with Program(strict=False) as prog:
            with rung(~Tog):
                out(Tog)
            with rung():
                out(Enable)
            reader(Fb)
            with rung():
                on_delay(T, 40, "s")
        plc = PLC(prog, dt=0.010)
        Harness(plc).install()
        return plc

    @staticmethod
    def _contact(fb: Bool) -> None:
        with rung(fb):
            latch(Hit)

    @staticmethod
    def _first_fall(fb: Bool) -> None:
        with rung(fall(fb)):
            latch(Hit)

    @staticmethod
    def _third_rise(fb: Bool) -> None:
        count = Int("Cnt")
        with rung(rise(fb)):
            math(count + 1, count)
        with rung(count == 3):
            latch(Hit)

    # A plain contact sees the flasher on at its first scan, so there is nothing to wait for.
    # The first fall comes a whole on phase later.
    @pytest.mark.parametrize("reader", ["_first_fall", "_third_rise"])
    def test_a_pulse_from_a_cold_start_lands_on_the_reader(self, reader: str) -> None:
        physical = Physical("Sensor", flasher_on="2s", flasher_off="3s")
        make = lambda: self._bool_plant(physical, getattr(self, reader))  # noqa: E731
        expected = _first_hit(make)
        assert expected is not None
        plc = make()
        reached, stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert plc.state.scan_id == expected
        assert stats["stretched_scans"] > 0
        _assert_exact(plc, make)

    def test_a_dwell_from_a_cold_start_lands_on_the_reader(self) -> None:
        physical = Physical("Sensor", on_delay="5s")
        make = lambda: self._bool_plant(physical, self._contact)  # noqa: E731
        expected = _first_hit(make)
        assert expected is not None
        plc = make()
        reached, _stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        assert reached
        assert plc.state.scan_id == expected
        _assert_exact(plc, make)


class TestApproachToAKnownTag:
    def test_harness_installs_with_a_setpoint_the_program_uses(self) -> None:
        SetPt = Real("SetPt", default=50.0)

        def reader(temp: Real) -> None:
            with rung(SetPt > 1000.0, temp >= 0.0):
                latch(Hit)

        plc = _plant(_approach("SetPt", 0.3), reader)
        plc.run_for(5.0)
        assert plc.state.tags["Temp"] > 0.0


class TestSlotFirstTouchedInsideTheRun:
    """A slot that is absent when a run starts is watched from the scan that adds it."""

    @staticmethod
    def _run(
        body: Callable[[Any, Timer, Bool], None], watched: int, first: dict[str, Any] | None = None
    ) -> None:
        # Use a fresh block, and run the coast on it before any other PLC uses it. An earlier
        # PLC on the block would seed the slot.
        bank = Block(f"FreshBank{next(_FRESH)}", TagType.INT, 1, 400)
        Delay = Timer.clone("Delay")

        def make() -> PLC:
            with Program(strict=False) as prog:
                with rung(~Tog):
                    out(Tog)
                with rung():
                    on_delay(Delay, 1_000)
                body(bank, Delay, Hit)
                with rung():
                    on_delay(T, 40, "s")
            plc = PLC(prog, dt=0.010)
            plc.patch(first or {})
            plc.step()
            return plc

        plc = make()
        present_at_start = set(plc.state.tags)
        reached, _stats = _coast(plc, _hit, predicate_reads=frozenset({"Hit"}))
        expected = _first_hit(make)
        assert expected is not None
        assert bank[watched].name not in present_at_start
        assert reached
        assert plc.state.scan_id == expected
        # The block now has a slot for each use, so a later PLC starts with all of them.
        ref = _stepped(make, plc.state.scan_id)
        fresh = {k: v for k, v in _tags(ref).items() if k not in plc.state.tags}
        assert not any(fresh.values())
        assert _tags(plc) == {k: v for k, v in _tags(ref).items() if k not in fresh}

    def test_a_ramp_held_only_in_a_slot(self) -> None:
        Ptr, A, B = Int("Ptr"), Int("A"), Int("B")

        def body(bank: Any, delay: Timer, hit: Bool) -> None:
            with rung(delay.Done):
                copy(bank[Ptr], A)
                math(A + 1, B)
                copy(B, bank[Ptr])
                copy(0, A)
                copy(0, B)
            with rung(bank[Ptr] >= 500):
                latch(hit)

        self._run(body, 300, {"Ptr": 300})

    def test_an_equality_crossed_in_a_slot(self) -> None:
        Ptr, A, B = Int("Ptr"), Int("A"), Int("B")

        def body(bank: Any, delay: Timer, hit: Bool) -> None:
            with rung(delay.Done):
                copy(bank[Ptr], A)
                math(A + 2, B)
                copy(B, bank[Ptr])
                copy(0, A)
                copy(0, B)
            with rung(bank[Ptr] == 1_000):
                latch(hit)

        self._run(body, 300, {"Ptr": 300})

    def test_a_shift_through_slots_reached_by_a_pointer(self) -> None:
        Ptr, Src = Int("Ptr"), Int("Src")

        def body(bank: Any, delay: Timer, hit: Bool) -> None:
            with rung(delay.Done):
                blockcopy(bank.select(101, 109), bank.select(102, 110))
                copy(1, bank[Ptr])
            with rung(bank[Src] > 0):
                latch(hit)

        self._run(body, 110, {"Ptr": 101, "Src": 110})
