"""Tests for pytest plugin and whitelist (Sections H3 + H4).

Covers:
- H3: CoverageCollector, session merge, JSON output
- H4: Whitelist loading (TOML), check_whitelist, CI gating
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pyrung.core import PLC, And, Bool, Program, Timer, latch, on_delay, out, reset, rung, runner
from pyrung.core.analysis.query import CoverageReport
from pyrung.core.rung_firings import UnrecordedScansError
from pyrung.pytest_plugin import (
    CoverageCollector,
    Whitelist,
    check_whitelist,
    load_whitelist,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_recoverable():
    """Return a program that latches a fault and has a rung to reset it."""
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


# ---------------------------------------------------------------------------
# H3: CoverageCollector
# ---------------------------------------------------------------------------


class TestCoverageCollector:
    """Unit tests for CoverageCollector without pytest hooks."""

    def test_empty_collector_merge_returns_none(self) -> None:
        collector = CoverageCollector()
        assert collector.merge() is None

    def test_collect_from_plc(self) -> None:
        logic, *_ = _build_recoverable()
        runner = PLC(logic)
        runner.patch({"Sensor": True})
        runner.step()

        collector = CoverageCollector()
        collector.collect(runner)
        assert len(collector.reports) == 1
        assert isinstance(collector.reports[0], CoverageReport)

    def test_collect_covers_a_long_compiled_run(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # A rung that fires only in the compiled middle of a run is not cold.
        def long_run(*, stepped: bool) -> PLC:
            Slow = Timer("Slow")
            Once = Bool("Once")
            Never = Bool("Never")
            with Program() as logic:
                with rung():
                    on_delay(Slow, 5000)
                with rung(Slow.Acc == 3000):
                    latch(Once)
                with rung(Slow.Acc == 9000):
                    latch(Never)
            plc = PLC(logic, dt=0.001)
            if stepped:
                for _ in range(4000):
                    plc.step()
            else:
                plc.run_for(4.0)
            return plc

        monkeypatch.setattr(runner, "SETTLE_SCAN_LIMIT", 10)
        plc = long_run(stepped=False)
        assert plc._unrecorded_scans
        with pytest.raises(UnrecordedScansError):
            plc.query.cold_rungs()  # the query refuses, because the run left some scans unrecorded

        collector = CoverageCollector()
        collector.collect(plc)
        monkeypatch.setattr(runner, "SETTLE_SCAN_LIMIT", 250_000)
        report = collector.merge()
        assert report is not None
        assert report.cold_rungs == long_run(stepped=True).query.report().cold_rungs == {"3"}

        assert check_whitelist(report, Whitelist(cold_rungs=frozenset({"3"}))) == set()

    def test_collect_report_directly(self) -> None:
        report = CoverageReport(cold_rungs=frozenset({"0"}))
        collector = CoverageCollector()
        collector.collect_report(report)
        assert len(collector.reports) == 1

    def test_merge_single_report(self) -> None:
        logic, *_ = _build_recoverable()
        runner = PLC(logic)
        runner.patch({"Sensor": True})
        runner.step()

        collector = CoverageCollector()
        collector.collect(runner)
        merged = collector.merge()
        assert merged is not None
        assert isinstance(merged, CoverageReport)

    def test_merge_two_plc_runs(self) -> None:
        """Two tests against the same program: merged cold shrinks."""
        # Test 1: trip fault, don't reset
        logic, *_ = _build_recoverable()
        runner1 = PLC(logic)
        runner1.patch({"Sensor": True})
        runner1.step()

        # Test 2: trip fault AND reset
        logic2, *_ = _build_recoverable()
        runner2 = PLC(logic2)
        runner2.patch({"Sensor": True})
        runner2.step()
        runner2.patch({"Reset": True})
        runner2.step()

        collector = CoverageCollector()
        collector.collect(runner1)
        collector.collect(runner2)
        merged = collector.merge()

        assert merged is not None
        # Test 2 exercised the reset rung (rung 2) → not cold in merged
        assert "2" not in merged.cold_rungs


# ---------------------------------------------------------------------------
# H4: Whitelist
# ---------------------------------------------------------------------------


class TestWhitelist:
    """Whitelist loading and check_whitelist."""

    def test_load_missing_file(self, tmp_path: Path) -> None:
        wl = load_whitelist(tmp_path / "nonexistent.toml")
        assert wl == Whitelist()

    def test_load_empty_file(self, tmp_path: Path) -> None:
        p = tmp_path / "whitelist.toml"
        p.write_text("", encoding="utf-8")
        wl = load_whitelist(p)
        assert wl == Whitelist()

    def test_load_cold_rungs(self, tmp_path: Path) -> None:
        p = tmp_path / "whitelist.toml"
        p.write_text(
            "[cold_rungs]\nallow = [22, 91, 104]\n",
            encoding="utf-8",
        )
        wl = load_whitelist(p)
        # Integer entries are coerced to string labels for back-compat.
        assert wl.cold_rungs == frozenset({"22", "91", "104"})

    def test_load_ignores_a_table_it_does_not_know(self, tmp_path: Path) -> None:
        # Older releases read [stranded_chains], so a project may still have the table.
        p = tmp_path / "whitelist.toml"
        p.write_text(
            '[cold_rungs]\nallow = [5]\n\n[stranded_chains]\nallow = ["Fault"]\n',
            encoding="utf-8",
        )
        assert load_whitelist(p) == Whitelist(cold_rungs=frozenset({"5"}))

    def test_load_cold_rungs_string_labels(self, tmp_path: Path) -> None:
        p = tmp_path / "whitelist.toml"
        p.write_text(
            '[cold_rungs]\nallow = ["22", "MySub:3"]\n',
            encoding="utf-8",
        )
        wl = load_whitelist(p)
        assert wl.cold_rungs == frozenset({"22", "MySub:3"})

    def test_check_whitelist_all_covered(self) -> None:
        report = CoverageReport(cold_rungs=frozenset({"22", "91"}))
        assert check_whitelist(report, Whitelist(cold_rungs=frozenset({"22", "91"}))) == set()

    def test_check_whitelist_new_findings(self) -> None:
        report = CoverageReport(cold_rungs=frozenset({"22", "91", "200"}))
        assert check_whitelist(report, Whitelist(cold_rungs=frozenset({"22", "91"}))) == {"200"}

    def test_check_whitelist_empty(self) -> None:
        report = CoverageReport(cold_rungs=frozenset({"1", "2"}))
        assert check_whitelist(report, Whitelist()) == {"1", "2"}

    def test_check_whitelist_no_findings(self) -> None:
        assert check_whitelist(CoverageReport(), Whitelist(cold_rungs=frozenset({"1"}))) == set()


# ---------------------------------------------------------------------------
# H3/H4: Integration with pytester
# ---------------------------------------------------------------------------


class TestPluginIntegration:
    """Integration tests using pytester to exercise the full plugin."""

    def test_json_output(self, pytester: pytest.Pytester) -> None:
        """Plugin writes pyrung_coverage.json with merged report."""
        pytester.makeconftest(
            """
            import pytest
            from pyrung.core import PLC, Bool, Program, rung, latch, out
            from pyrung.pytest_plugin import CoverageCollector

            pytest_plugins = ["pyrung.pytest_plugin"]

            @pytest.fixture
            def plc(pyrung_coverage):
                Sensor = Bool("Sensor")
                Fault = Bool("Fault")
                with Program() as logic:
                    with rung(Sensor):
                        latch(Fault)
                    with rung(Fault):
                        out(Bool("Alarm"))
                runner = PLC(logic)
                yield runner
                pyrung_coverage.collect(runner)
            """
        )
        pytester.makepyfile(
            """
            def test_trip_fault(plc):
                plc.patch({"Sensor": True})
                plc.step()
                assert plc.current_state.tags["Fault"] is True
            """
        )
        result = pytester.runpytest("--pyrung-coverage-json=coverage.json")
        result.assert_outcomes(passed=1)

        import json

        coverage_path = pytester.path / "coverage.json"
        assert coverage_path.exists()
        data = json.loads(coverage_path.read_text(encoding="utf-8"))
        assert data == {"cold_rungs": [], "hot_rungs": ["1", "2"]}

    def test_json_output_disabled(self, pytester: pytest.Pytester) -> None:
        """Empty string disables JSON output."""
        pytester.makeconftest(
            """
            import pytest
            from pyrung.core import PLC, Bool, Program, rung, out
            from pyrung.pytest_plugin import CoverageCollector

            pytest_plugins = ["pyrung.pytest_plugin"]

            @pytest.fixture
            def plc(pyrung_coverage):
                A = Bool("A")
                with Program() as logic:
                    with rung(A):
                        out(Bool("X"))
                runner = PLC(logic)
                yield runner
                pyrung_coverage.collect(runner)
            """
        )
        pytester.makepyfile(
            """
            def test_noop(plc):
                plc.step()
            """
        )
        result = pytester.runpytest("--pyrung-coverage-json=")
        result.assert_outcomes(passed=1)
        # No coverage file should be written
        assert not (pytester.path / "pyrung_coverage.json").exists()

    @pytest.mark.parametrize(
        ("whitelist", "failure"),
        [('[cold_rungs]\nallow = ["2"]\n', None), ("", "*New cold rungs not in whitelist: 2.*")],
    )
    def test_whitelist(
        self, pytester: pytest.Pytester, whitelist: str, failure: str | None
    ) -> None:
        """A cold rung fails the run unless the whitelist allows it."""
        pytester.makeconftest(
            """
            import pytest
            from pyrung.core import PLC, Bool, Program, rung, latch
            pytest_plugins = ["pyrung.pytest_plugin"]

            @pytest.fixture
            def plc(pyrung_coverage):
                with Program() as logic:
                    with rung(Bool("Sensor")):
                        latch(Bool("Fault"))
                    with rung(Bool("Never")):
                        latch(Bool("Other"))
                runner = PLC(logic)
                yield runner
                pyrung_coverage.collect(runner)
            """
        )
        pytester.makepyfile(
            """
            def test_trip(plc):
                plc.patch({"Sensor": True})
                plc.step()
            """
        )
        wl = pytester.path / "whitelist.toml"
        wl.write_text(whitelist, encoding="utf-8")
        result = pytester.runpytest(f"--pyrung-whitelist={wl}", "--pyrung-coverage-json=")
        result.assert_outcomes(passed=1)
        assert (result.ret != 0) is (failure is not None)
        if failure:
            result.stdout.fnmatch_lines([failure])

    def test_no_fixture_usage_no_crash(self, pytester: pytest.Pytester) -> None:
        """Plugin loaded but fixture never used → no crash, no output."""
        pytester.makeconftest(
            """
            pytest_plugins = ["pyrung.pytest_plugin"]
            """
        )
        pytester.makepyfile(
            """
            def test_plain():
                assert 1 + 1 == 2
            """
        )
        result = pytester.runpytest("--pyrung-coverage-json=coverage.json")
        result.assert_outcomes(passed=1)
        assert not (pytester.path / "coverage.json").exists()

    def test_multiple_tests_merge(self, pytester: pytest.Pytester) -> None:
        """Reports from multiple tests merge correctly."""
        pytester.makeconftest(
            """
            import pytest
            from pyrung.core import PLC, Bool, Program, rung, And, latch, out, reset
            pytest_plugins = ["pyrung.pytest_plugin"]

            @pytest.fixture
            def plc(pyrung_coverage):
                Sensor = Bool("Sensor")
                Fault = Bool("Fault")
                ResetBtn = Bool("ResetBtn")
                Alarm = Bool("Alarm")
                with Program() as logic:
                    with rung(Sensor):
                        latch(Fault)
                    with rung(And(Fault, ResetBtn)):
                        reset(Fault)
                    with rung(Fault):
                        out(Alarm)
                runner = PLC(logic)
                yield runner
                pyrung_coverage.collect(runner)
            """
        )
        pytester.makepyfile(
            """
            def test_trip_only(plc):
                plc.patch({"Sensor": True})
                plc.step()

            def test_trip_and_reset(plc):
                plc.patch({"Sensor": True})
                plc.step()
                plc.patch({"ResetBtn": True})
                plc.step()
            """
        )
        result = pytester.runpytest("--pyrung-coverage-json=coverage.json")
        result.assert_outcomes(passed=2)

        import json

        data = json.loads((pytester.path / "coverage.json").read_text(encoding="utf-8"))
        # test_trip_and_reset exercises the reset rung (rung 2) → not cold
        assert "2" not in data["cold_rungs"]
