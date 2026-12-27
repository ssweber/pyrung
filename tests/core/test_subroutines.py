"""Compiled parity tests for subroutine/call instructions."""

from __future__ import annotations

import pytest

from pyrung.core import (
    Bool,
    Int,
    Program,
    call,
    copy,
    out,
    return_early,
    rung,
    subroutine,
)


class TestSubroutineCall:
    def test_subroutine_executes_when_called(self, runner_factory):
        Button = Bool("Button")
        Light = Bool("Light")
        SubLight = Bool("SubLight")

        with Program() as logic:
            with rung(Button):
                out(Light)
                call("my_sub")

            with subroutine("my_sub"):
                with rung():
                    out(SubLight)

        runner = runner_factory(logic)
        runner.patch({"Button": True})
        runner.step()
        assert runner.current_state.tags["Light"] is True
        assert runner.current_state.tags["SubLight"] is True

    def test_subroutine_not_called_when_rung_false(self, runner_factory):
        Button = Bool("Button")
        SubLight = Bool("SubLight")

        with Program() as logic:
            with rung(Button):
                call("my_sub")

            with subroutine("my_sub"):
                with rung():
                    out(SubLight)

        runner = runner_factory(logic)
        runner.patch({"Button": False})
        runner.step()
        assert runner.current_state.tags["SubLight"] is False

    def test_decorator_form(self, runner_factory):
        Button = Bool("Button")
        SubLight = Bool("SubLight")

        @subroutine("init")
        def init_sequence():
            with rung():
                out(SubLight)

        with Program() as logic:
            with rung(Button):
                call(init_sequence)

        runner = runner_factory(logic)
        runner.patch({"Button": True})
        runner.step()
        assert runner.current_state.tags["SubLight"] is True

    def test_subroutine_shares_state(self, runner_factory):
        Enable = Bool("Enable")
        Counter = Int("Counter")

        with Program() as logic:
            with rung(Enable):
                copy(Counter + 1, Counter)
                call("add_more")

            with subroutine("add_more"):
                with rung():
                    copy(Counter + 10, Counter)

        runner = runner_factory(logic)
        runner.patch({"Enable": True, "Counter": 0})
        runner.step()
        assert runner.current_state.tags["Counter"] == 11

    def test_multiple_subroutines(self, runner_factory):
        Enable = Bool("Enable")
        A = Bool("A")
        B = Bool("B")

        with Program() as logic:
            with rung(Enable):
                call("sub_a")
                call("sub_b")

            with subroutine("sub_a"):
                with rung():
                    out(A)

            with subroutine("sub_b"):
                with rung():
                    out(B)

        runner = runner_factory(logic)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["A"] is True
        assert runner.current_state.tags["B"] is True

    def test_nested_call(self, runner_factory):
        Enable = Bool("Enable")
        Deep = Bool("Deep")

        with Program() as logic:
            with rung(Enable):
                call("outer")

            with subroutine("outer"):
                with rung():
                    call("inner")

            with subroutine("inner"):
                with rung():
                    out(Deep)

        runner = runner_factory(logic)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Deep"] is True


class TestReturnEarlyPlacement:
    def test_return_early_in_the_main_program_says_what_to_do(self):
        Button = Bool("Button")

        with pytest.raises(RuntimeError, match="call it only inside one.*ends by itself"):
            with Program():
                with rung(Button):
                    return_early()

    def test_return_early_without_a_program_is_refused(self):
        Button = Bool("Button")

        with pytest.raises(RuntimeError, match="while a Program is open"):
            with rung(Button):
                return_early()


class TestProgramSubroutines:
    """Program(subroutines=...) holds every subroutine, called or not, as CLICK does."""

    def test_list_keeps_an_uncalled_subroutine(self):
        Light = Bool("Light")

        @subroutine("spare")
        def spare():
            with rung():
                out(Light)

        with Program(subroutines=[spare]) as logic:
            with rung():
                out(Bool("Other"))

        assert list(logic.subroutines) == ["spare"]
        assert [finding.code for finding in logic.check()] == ["CALL_NEVER_CALLED"]

    def test_called_subroutine_is_added_once(self, runner_factory):
        Button = Bool("Button")
        Count = Int("Count")

        @subroutine("bump")
        def bump():
            with rung():
                copy(Count + 1, Count)

        with Program(subroutines=[bump]) as logic:
            with rung(Button):
                call(bump)

        assert len(logic.subroutines["bump"]) == 1
        assert [finding.code for finding in logic.check()] == []
        runner = runner_factory(logic)
        runner.patch({"Button": True})
        runner.step()
        assert runner.current_state.tags["Count"] == 1

    def test_package_takes_every_module(self, tmp_path, monkeypatch):
        package = tmp_path / "subpkg_uncalled"
        package.mkdir()
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "first.py").write_text(
            "from pyrung import Bool, out, rung, subroutine\n\n\n"
            '@subroutine("first")\n'
            "def first():\n"
            "    with rung():\n"
            '        out(Bool("FirstLight"))\n',
            encoding="utf-8",
        )
        # second imports first, so first must not be taken twice.
        (package / "second.py").write_text(
            "from pyrung import call, rung, subroutine\n"
            "from .first import first\n\n\n"
            '@subroutine("second")\n'
            "def second():\n"
            "    with rung():\n"
            "        call(first)\n",
            encoding="utf-8",
        )
        (package / "group").mkdir()
        (package / "group" / "__init__.py").write_text("", encoding="utf-8")
        (package / "group" / "deep.py").write_text(
            "from pyrung import Bool, out, rung, subroutine\n\n\n"
            '@subroutine("deep")\n'
            "def deep():\n"
            "    with rung():\n"
            '        out(Bool("DeepLight"))\n',
            encoding="utf-8",
        )
        monkeypatch.syspath_prepend(str(tmp_path))
        import importlib
        import sys

        try:
            pkg = importlib.import_module("subpkg_uncalled")
            with Program(subroutines=pkg) as logic:
                with rung():
                    out(Bool("MainLight"))
        finally:
            for name in [n for n in sys.modules if n.startswith("subpkg_uncalled")]:
                del sys.modules[name]

        assert sorted(logic.subroutines) == ["deep", "first", "second"]
        findings = [(f.code, f.target_name) for f in logic.check()]
        assert findings == [
            ("CALL_NEVER_CALLED", "deep"),
            ("CALL_NEVER_CALLED", "first"),
            ("CALL_NEVER_CALLED", "second"),
        ]

    def test_two_subroutines_with_one_name_are_refused(self):
        @subroutine("twin")
        def one():
            with rung():
                out(Bool("A"))

        @subroutine("twin")
        def two():
            with rung():
                out(Bool("B"))

        with pytest.raises(ValueError, match="share the name 'twin'"):
            with Program(subroutines=[one, two]):
                pass
        # The refused program must not stay open for later rungs.
        assert Program._current() is None

    def test_single_function_is_accepted(self):
        @subroutine("solo")
        def solo():
            with rung():
                out(Bool("SoloLight"))

        with Program(subroutines=solo) as logic:
            pass

        assert list(logic.subroutines) == ["solo"]


def test_node_firings_holds_the_writes_of_the_subroutine_rungs() -> None:
    from pyrung.core.context import RungId, ScanContext
    from pyrung.core.executor import execute_program
    from pyrung.core.state import SystemState

    Light, SubLight, Count = Bool("Light"), Bool("SubLight"), Int("Count")
    with Program() as logic:
        with rung():
            out(Light)
            call("my_sub")
        with subroutine("my_sub"):
            with rung():
                out(SubLight)
            with rung(~Light):
                copy(5, Count)

    ctx = ScanContext(SystemState())
    execute_program(logic, ctx)

    assert ctx.node_firings == {RungId("my_sub", 0): {"SubLight": True}}
