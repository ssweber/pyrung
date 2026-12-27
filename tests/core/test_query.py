"""Test ``plc.query.cold_rungs()``, ``plc.query.hot_rungs()`` and the merge of coverage reports."""

from __future__ import annotations

from pyrung.core import (
    PLC,
    And,
    Bool,
    Program,
    Timer,
    call,
    latch,
    on_delay,
    out,
    reset,
    subroutine,
)
from pyrung.core.program import rung

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _build_recoverable():
    """Return a program that latches a fault and has a rung to reset it.

    Rung 0: Sensor → latch(Fault)
    Rung 1: And(Fault, Reset) → reset(Fault)
    Rung 2: Fault → out(Alarm)
    """
    Sensor = Bool("Sensor")
    Fault = Bool("Fault")
    Reset = Bool("Reset")
    Alarm = Bool("Alarm")

    with Program() as logic:
        with rung(Sensor):
            latch(Fault)
        with rung(And(Fault, Reset)):
            reset(Fault)
        with rung(Fault):
            out(Alarm)

    return logic, Sensor, Fault, Reset, Alarm


def test_synthesis_rungs_do_not_enter_public_coverage_universe() -> None:
    """Synthetic node identities never shift or extend user coverage labels."""
    Enable = Bool("CoverageEnable")
    Output = Bool("CoverageOutput")
    with Program() as program:
        with rung(Enable):
            out(Output)

    plc = PLC(program)
    from pyrung.core.instruction.coils import LatchInstruction
    from pyrung.core.synthesis import Synthesis, _rung_holding

    plc._synthesis = Synthesis(plant=[_rung_holding(None, LatchInstruction(Enable))])
    plc.step()

    assert plc.query.hot_rungs() == ["1"]
    assert plc.query.cold_rungs() == []


# ---------------------------------------------------------------------------
# cold_rungs / hot_rungs
# ---------------------------------------------------------------------------


class TestColdRungs:
    """plc.query.cold_rungs() — rungs that never fired."""

    def test_latch_and_reset_cold_before_input(self) -> None:
        logic, _Sensor, _Fault, _Reset, _Alarm = _build_recoverable()
        runner = PLC(logic)
        runner.step()

        # latch/reset rungs (1, 2) are no-ops when disabled → cold.
        # out() rung (3) writes False even when disabled → not cold.
        cold = runner.query.cold_rungs()
        assert cold == ["1", "2"]

    def test_some_cold_after_input(self) -> None:
        logic, _Sensor, _Fault, _Reset, _Alarm = _build_recoverable()
        runner = PLC(logic)
        runner.patch({"Sensor": True})
        runner.step()

        # Rung 1 fired (latched Fault), Rung 3 fired (out Alarm)
        # Rung 2 is cold (needs Fault AND Reset, Reset is False)
        cold = runner.query.cold_rungs()
        assert "2" in cold
        assert "1" not in cold
        assert "3" not in cold

    def test_no_cold_all_exercised(self) -> None:
        logic, _Sensor, _Fault, _Reset, _Alarm = _build_recoverable()
        runner = PLC(logic)
        runner.patch({"Sensor": True})
        runner.step()  # Rung 0, 2 fire
        runner.patch({"Reset": True})
        runner.step()  # Rung 1 fires (Fault AND Reset)

        cold = runner.query.cold_rungs()
        assert cold == []


class TestHotRungs:
    """plc.query.hot_rungs() — rungs that fired every scan."""

    def test_out_rungs_are_always_hot(self) -> None:
        """out() writes both True and False, so out-rungs fire every scan."""
        A = Bool("A")
        X = Bool("X")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A):
                out(X)
            with rung(A):
                out(Y)

        runner = PLC(logic)
        runner.patch({"A": True})
        runner.step()
        runner.step()

        hot = runner.query.hot_rungs()
        assert "1" in hot
        assert "2" in hot

    def test_latch_rung_not_hot_when_intermittent(self) -> None:
        """latch() is no-op when disabled, so it only fires some scans."""
        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                latch(X)

        runner = PLC(logic)
        runner.patch({"A": True})
        runner.step()  # fires
        runner.patch({"A": False})
        runner.step()  # doesn't fire

        assert "1" not in runner.query.hot_rungs()

    def test_no_hot_when_only_latch_reset(self) -> None:
        """Programs with only latch/reset have no hot rungs when nothing enables."""
        A = Bool("A")
        B = Bool("B")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                latch(X)
            with rung(B):
                reset(X)

        runner = PLC(logic)
        runner.step()

        assert runner.query.hot_rungs() == []

    def test_hot_across_all_scans(self) -> None:
        """A rung must fire every scan to be hot."""
        A = Bool("A")
        X = Bool("X")

        with Program() as logic:
            with rung(A):
                latch(X)

        runner = PLC(logic)
        runner.patch({"A": True})
        runner.step()  # fires
        runner.patch({"A": False})
        runner.step()  # doesn't fire (latch is no-op when disabled)

        # Rung 1 only fired on scan 1, not scan 2
        hot = runner.query.hot_rungs()
        assert "1" not in hot


class TestSubroutineColdHot:
    """cold_rungs / hot_rungs see subroutine rungs (labelled ``Sub:N``)."""

    def test_uncalled_subroutine_rungs_are_cold(self) -> None:
        """A subroutine never called shows its rungs as cold ``Sub:N`` labels."""
        Enable = Bool("Enable")
        Trigger = Bool("Trigger")
        Out = Bool("Out")

        @subroutine("Sub")
        def sub():
            with rung(Trigger):
                out(Out)

        with Program() as prog:
            with rung(Enable):
                call(sub)

        runner = PLC(prog)
        runner.step()  # Enable False → subroutine never called

        # Pre-fix this was invisible: subroutine rungs weren't in the universe.
        assert "Sub:1" in runner.query.cold_rungs()

    def test_called_subroutine_rung_is_hot(self) -> None:
        """A subroutine rung that fires every scan is hot, labelled ``Sub:N``."""
        Enable = Bool("Enable")
        Out = Bool("Out")

        @subroutine("Sub")
        def sub():
            with rung(Enable):
                out(Out)

        with Program() as prog:
            with rung(Enable):
                call(sub)

        runner = PLC(prog)
        runner.patch({"Enable": True})
        runner.step()
        runner.step()

        assert "Sub:1" in runner.query.hot_rungs()
        # Not cold once it has fired.
        assert "Sub:1" not in runner.query.cold_rungs()

    def test_main_and_subroutine_same_index_are_distinct(self) -> None:
        """A main rung and a subroutine rung sharing index 0 get distinct labels."""
        Enable = Bool("Enable")
        Out = Bool("Out")

        @subroutine("Sub")
        def sub():
            with rung(Enable):  # subroutine rung index 0
                out(Out)

        with Program() as prog:
            with rung(Enable):  # main rung index 0
                call(sub)

        runner = PLC(prog)
        runner.step()  # nothing enabled → subroutine never runs

        cold = runner.query.cold_rungs()
        # The subroutine rung (index 0) is reported separately from main rungs.
        assert "Sub:1" in cold

    def test_subroutine_called_twice_per_scan_dedups(self) -> None:
        """A subroutine called from two sites in one scan records one entry per rung."""
        A = Bool("A")
        B = Bool("B")
        Out = Bool("Out")

        @subroutine("Sub")
        def sub():
            with rung(A):
                out(Out)

        with Program() as prog:
            with rung(A):
                call(sub)
            with rung(B):
                call(sub)

        runner = PLC(prog)
        runner.patch({"A": True, "B": True})
        # Two calls per scan must not violate the timeline's one-entry-per-scan
        # invariant — the per-scan node firing dict dedups by RungId.
        runner.step()
        runner.step()

        assert "Sub:1" in runner.query.hot_rungs()


class TestForkColdHot:
    """A fork answers cold_rungs / hot_rungs as the same scans stepped in one runner do."""

    @staticmethod
    def _program():
        Every, Go, Early, Late, Later = (
            Bool("FkEvery"),
            Bool("FkGo"),
            Bool("FkEarly"),
            Bool("FkLate"),
            Bool("FkLater"),
        )

        @subroutine("FkSub")
        def sub():
            with rung(Go):
                latch(Early)
            with rung():
                out(Every)

        with Program() as prog:
            with rung():
                out(Every)
            with rung(Go):
                latch(Early)
            with rung(Late):
                latch(Later)
            with rung():
                call(sub)
        return prog

    @staticmethod
    def _step(runner: PLC, first: int, last: int) -> None:
        # Go is on at scan 2 only, before the fork.  Late is on at scan 15 only, after it.
        for scan in range(first, last + 1):
            runner.patch({"FkGo": scan == 2, "FkLate": scan == 15})
            runner.step()

    def _answers(self, runner: PLC) -> tuple[list[str], list[str]]:
        return runner.query.cold_rungs(), runner.query.hot_rungs()

    def test_a_fork_reads_the_scans_it_inherited(self) -> None:
        stepped = PLC(self._program())
        self._step(stepped, 1, 20)
        parent = PLC(self._program())
        self._step(parent, 1, 10)
        fork = parent.fork()
        self._step(fork, 11, 20)
        assert self._answers(stepped) == ([], ["1", "4", "FkSub:2"])
        assert self._answers(fork) == self._answers(stepped)

    def test_a_fork_from_an_earlier_scan_reads_only_that_far(self) -> None:
        stepped = PLC(self._program())
        self._step(stepped, 1, 8)
        parent = PLC(self._program())
        self._step(parent, 1, 20)
        fork = parent.fork(scan_id=5)
        self._step(fork, 6, 8)
        assert self._answers(stepped) == (["3"], ["1", "4", "FkSub:2"])
        assert self._answers(fork) == self._answers(stepped)

    def test_a_fork_of_a_fork_reads_both_parents(self) -> None:
        stepped = PLC(self._program())
        self._step(stepped, 1, 20)
        first = PLC(self._program())
        self._step(first, 1, 7)
        second = first.fork()
        self._step(second, 8, 12)
        third = second.fork()
        self._step(third, 13, 20)
        assert self._answers(third) == self._answers(stepped)

    def test_a_fork_of_a_compiled_run_reads_the_scans_the_run_left_unrecorded(self) -> None:
        Start, Every, Seen = Bool("FcStart"), Bool("FcEvery"), Bool("FcSeen")
        Wait = Timer("FcWait")
        with Program() as prog:
            with rung():
                out(Every)
            with rung(Start):
                on_delay(Wait, 15000)
            with rung(Wait.Done):
                latch(Seen)

        def run(*, jit: bool) -> PLC:
            # Wait is Done from scan 1500 to 2000, inside the part a compiled run leaves unrecorded.
            runner = PLC(prog, dt=0.01)
            runner.patch({"FcStart": True})
            runner.run_for(20.0, jit=jit)
            runner.patch({"FcStart": False})
            runner.step()
            return runner

        stepped, parent = run(jit=False), run(jit=True)
        assert parent._unrecorded_scans
        fork = parent.fork()
        for runner in (stepped, fork):
            for _ in range(5):
                runner.step()
        assert self._answers(stepped) == ([], ["1", "2"])
        assert self._answers(fork) == self._answers(stepped)


# ---------------------------------------------------------------------------
# CoverageReport merge
# ---------------------------------------------------------------------------


class TestCoverageReport:
    """CoverageReport with merge() — set algebra across tests."""

    def test_report_from_query(self) -> None:
        logic, _Sensor, _Fault, _Reset, _Alarm = _build_recoverable()
        runner = PLC(logic)
        runner.patch({"Sensor": True})
        runner.step()

        report = runner.query.report()
        assert isinstance(report.cold_rungs, frozenset)
        assert isinstance(report.hot_rungs, frozenset)

    def test_merge_cold_rungs_intersection(self) -> None:
        """Cold rungs merge by intersection — only cold if no test fired it."""
        from pyrung.core.analysis.query import CoverageReport

        r1 = CoverageReport(cold_rungs=frozenset({"0", "1", "2"}))
        r2 = CoverageReport(cold_rungs=frozenset({"1", "2", "3"}))
        merged = r1.merge(r2)
        assert merged.cold_rungs == frozenset({"1", "2"})

    def test_merge_hot_rungs_intersection(self) -> None:
        """Hot rungs merge by intersection — only hot if hot in every test."""
        from pyrung.core.analysis.query import CoverageReport

        r1 = CoverageReport(hot_rungs=frozenset({"0", "1"}))
        r2 = CoverageReport(hot_rungs=frozenset({"1", "2"}))
        merged = r1.merge(r2)
        assert merged.hot_rungs == frozenset({"1"})

    def test_merge_monotonic_shrinkage(self) -> None:
        """Each merge can only shrink residuals, never grow them."""
        from pyrung.core.analysis.query import CoverageReport

        r1 = CoverageReport(
            cold_rungs=frozenset({"0", "1", "2", "3"}),
        )
        r2 = CoverageReport(
            cold_rungs=frozenset({"2", "3", "4"}),
        )
        merged = r1.merge(r2)
        assert len(merged.cold_rungs) <= min(len(r1.cold_rungs), len(r2.cold_rungs))

    def test_to_dict(self) -> None:
        from pyrung.core.analysis.query import CoverageReport

        r = CoverageReport(
            cold_rungs=frozenset({"2", "0"}),
            hot_rungs=frozenset({"1"}),
        )
        d = r.to_dict()
        assert d == {"cold_rungs": ["0", "2"], "hot_rungs": ["1"]}

    def test_end_to_end_two_tests_merge(self) -> None:
        """Simulate two tests against the same program, merge reports."""
        # Test 1: trip the fault but don't reset
        logic, _Sensor, _Fault, _Reset, _Alarm = _build_recoverable()
        runner1 = PLC(logic)
        runner1.patch({"Sensor": True})
        runner1.step()
        report1 = runner1.query.report()

        # Test 2: trip the fault AND reset
        logic2, _, _, _, _ = _build_recoverable()
        runner2 = PLC(logic2)
        runner2.patch({"Sensor": True})
        runner2.step()
        runner2.patch({"Reset": True})
        runner2.step()
        report2 = runner2.query.report()

        merged = report1.merge(report2)

        # Test 2 exercised the reset rung (rung 2) → it is not cold in merged
        assert "2" not in merged.cold_rungs
