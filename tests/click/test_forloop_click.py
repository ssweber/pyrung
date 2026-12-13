"""CLICK export and import of forloop body rungs, Break/Continue and nested loops."""

from __future__ import annotations

import textwrap

import pytest

from pyrung.click import LadderExportError, ladder_to_pyrung, pyrung_to_ladder
from tests.click.helpers import (
    build_program,
    normalize_csv,
    normalize_pyrung,
    strip_pyrung_boilerplate,
)

_SOURCE = """
with Program(strict=False) as p:
    with rung(X1):
        with forloop(3):
            out(Y1)
            comment("skip odd")
            with rung(X2):
                continue_loop()
            with rung(C1, X3):
                out(Y2)
                copy(1, DS1)
            with rung(X4):
                with forloop(2):
                    math(DS2 + 1, DS2)
                    with rung(C2):
                        break_loop()
            with forloop(DS3):
                out(Y3)
"""


def test_body_rungs_export_between_for_and_next():
    logic, mapping = build_program(_SOURCE)
    bundle = pyrung_to_ladder(logic, mapping)
    rows = normalize_csv(bundle.main_rows)
    tokens = [(row[0], row[-1]) for row in rows]
    assert tokens == [
        ("R", "for(3)"),
        ("R", "out(Y001)"),
        ("#", "skip odd"),
        ("R", "continue()"),
        ("R", "out(Y002)"),
        ("", "copy(1,DS1)"),
        ("R", "for(2)"),
        ("R", "math(DS2 + 1,DS2,mode=decimal)"),
        ("R", "break()"),
        ("R", "next()"),
        ("R", "for(DS3)"),
        ("R", "out(Y003)"),
        ("R", "next()"),
        ("R", "next()"),
    ]
    # Body-rung contacts sit on the rail of their own rung.
    assert rows[3][1] == "X002"
    assert rows[4][1:3] == ("C1", "X003")


def test_conditioned_body_rung_rows():
    logic, mapping = build_program(
        """
        with rung(X1):
            with forloop(2):
                with rung(X2):
                    break_loop()
        """
    )
    bundle = pyrung_to_ladder(logic, mapping)
    rows = normalize_csv(bundle.main_rows)[:3]
    assert [(row[1], row[-1]) for row in rows] == [
        ("X001", "for(2)"),
        ("X002", "break()"),
        ("-", "next()"),
    ]
    assert all(set(row[2:-1]) == {"-"} for row in rows)


def test_import_restores_body_rungs_and_nesting():
    logic, mapping = build_program(_SOURCE)
    code = ladder_to_pyrung(pyrung_to_ladder(logic, mapping))
    assert "comment('skip odd')" in code
    assert strip_pyrung_boilerplate(code) == normalize_pyrung(
        textwrap.dedent(
            """
            with rung(X001):
                with forloop(3):
                    out(Y001)
                    with rung(X002):
                        continue_loop()
                    with rung(C1, X003):
                        out(Y002)
                        copy(1, DS1)
                    with rung(X004):
                        with forloop(2):
                            math(DS2 + 1, DS2)
                            with rung(C2):
                                break_loop()
                    with forloop(DS3):
                        out(Y003)
            """
        )
    )


def test_imported_program_exports_the_same_rows():
    logic, mapping = build_program(_SOURCE)
    bundle = pyrung_to_ladder(logic, mapping)
    namespace: dict[str, object] = {}
    exec(ladder_to_pyrung(bundle), namespace)  # noqa: S102
    again = pyrung_to_ladder(namespace["logic"], mapping)
    assert normalize_csv(again.main_rows) == normalize_csv(bundle.main_rows)


# Body rungs with branches: two coils on branches, a NOP leg beside a coil, a nested
# branch, and a branch in a body rung of a nested loop.
_BRANCHED = """
with rung(X001):
    with forloop(3):
        with rung(X002):
            with branch(X003):
                out(Y001)
            with branch(X004, X005):
                out(Y002)
        with rung(C1):
            out(Y003)
            with branch(C2):
                nop()
        with rung(C3):
            out(Y004)
            with branch(C4):
                copy(1, DS1)
                with branch(C5):
                    out(Y005)
        with rung(C6):
            with forloop(2):
                with rung(C7):
                    out(Y006)
                    with branch(C8):
                        out(Y007)
"""


@pytest.mark.filterwarnings(r"ignore:\[CLK_NOP_NO_COIL\]")
def test_body_rung_branches_export_as_click_draws_them():
    logic, mapping = build_program(_BRANCHED)
    rows = normalize_csv(pyrung_to_ladder(logic, mapping).main_rows)
    assert [(row[0], row[1:4], row[-1]) for row in rows] == [
        ("R", ("X001", "-", "-"), "for(3)"),
        ("R", ("X002", "T:X003", "-"), "out(Y001)"),
        ("", ("", "X004", "X005"), "out(Y002)"),
        ("R", ("C1", "T", "-"), "out(Y003)"),
        ("", ("", "C2", "-"), "NOP"),
        ("R", ("C3", "T", "-"), "out(Y004)"),
        ("", ("", "C4", "T"), "copy(1,DS1)"),
        ("", ("", "", "C5"), "out(Y005)"),
        ("R", ("C6", "-", "-"), "for(2)"),
        ("R", ("C7", "T", "-"), "out(Y006)"),
        ("", ("", "C8", "-"), "out(Y007)"),
        ("R", ("-", "-", "-"), "next()"),
        ("R", ("-", "-", "-"), "next()"),
    ]


@pytest.mark.filterwarnings(r"ignore:\[CLK_NOP_NO_COIL\]")
def test_body_rung_branches_import_as_branches_and_export_the_same_rows():
    logic, mapping = build_program(_BRANCHED)
    bundle = pyrung_to_ladder(logic, mapping)
    code = ladder_to_pyrung(bundle)
    assert strip_pyrung_boilerplate(code) == normalize_pyrung(textwrap.dedent(_BRANCHED))
    namespace: dict[str, object] = {}
    exec(code, namespace)  # noqa: S102
    again = pyrung_to_ladder(namespace["logic"], mapping)
    assert normalize_csv(again.main_rows) == normalize_csv(bundle.main_rows)


def test_a_rung_of_two_wires_in_a_loop_imports_as_branches():
    # pyrung has no .continued() in a For loop, so each wire becomes a branch of one
    # body rung.  The export draws each branch as a body rung of its own, as it draws a
    # .continued() rung outside a loop.
    from laddercodec import CSV_HEADER

    from pyrung.click.ladder.types import LadderBundle

    def wire(marker: str, contacts: list[str], af: str) -> tuple[str, ...]:
        cells = [*contacts, *["-"] * (31 - len(contacts))]
        return (marker, *cells, af)

    rows = (
        CSV_HEADER,
        wire("R", ["X001"], "for(3)"),
        wire("R", ["X004", "C2"], "out(Y004)"),
        wire("", ["X005"], "copy(1,DS1)"),
        wire("R", ["-"], "next()"),
    )
    code = ladder_to_pyrung(LadderBundle(main_rows=rows, subroutine_rows=()))
    assert strip_pyrung_boilerplate(code) == normalize_pyrung(
        textwrap.dedent(
            """
            with rung(X001):
                with forloop(3):
                    with rung():
                        with branch(X004, C2):
                            out(Y004)
                        with branch(X005):
                            copy(1, DS1)
            """
        )
    )
    namespace: dict[str, object] = {}
    exec(code, namespace)  # noqa: S102
    again = normalize_csv(pyrung_to_ladder(namespace["logic"], namespace["mapping"]).main_rows)
    assert [(row[0], row[1:3], row[-1]) for row in again] == [
        ("R", ("X001", "-"), "for(3)"),
        ("R", ("X004", "C2"), "out(Y004)"),
        ("R", ("X005", "-"), "copy(1,DS1)"),
        ("R", ("-", "-"), "next()"),
    ]


def test_summary_renames_loop_exits_and_counts_nested_next():
    logic, mapping = build_program(_SOURCE)
    summary = pyrung_to_ladder(logic, mapping).export_summary
    assert ("break_loop", "break") in summary.renames
    assert ("continue_loop", "continue") in summary.renames
    assert summary.added_next == 3


def _loop_codes(source: str) -> list[str]:
    from pyrung.click.validation import validate_click_program

    logic, mapping = build_program(source)
    report = validate_click_program(logic, mapping, mode="strict")
    return sorted(f.code for f in report.errors if f.code.startswith("CLK_FORLOOP"))


def test_validation_counts_loop_depth_through_calls():
    assert _loop_codes(_SOURCE) == []
    deep = """
with Program(strict=False) as p:
    with subroutine("inner"):
        with rung():
            with forloop(2):
                with forloop(2):
                    out(Y2)
    with rung(X1):
        with forloop(2):
            with forloop(2):
                call("inner")
"""
    assert _loop_codes(deep) == ["CLK_FORLOOP_NESTING_DEPTH"]


def test_validation_flags_inner_oneshot_and_return_inside_a_loop():
    source = """
with Program(strict=False) as p:
    with subroutine("work"):
        with rung(X1):
            with forloop(3, oneshot=True):
                with forloop(2, oneshot=True):
                    out(Y1)
                with rung(X2):
                    return_early()
    with rung():
        call("work")
"""
    assert _loop_codes(source) == ["CLK_FORLOOP_INNER_ONESHOT", "CLK_FORLOOP_RETURN_INSIDE"]


def test_validation_flags_end_early_inside_a_loop():
    from pyrung.click.validation import validate_click_program

    source = """
with Program(strict=False) as p:
    with rung(X1):
        with forloop(3):
            with rung(X2):
                end_early()
"""
    logic, mapping = build_program(source)
    report = validate_click_program(logic, mapping, mode="strict")
    [finding] = [f for f in report.errors if f.code == "CLK_FORLOOP_RETURN_INSIDE"]
    assert finding.message.startswith("end_early() inside the forloop at main rung 1.")


_DEEP_THROUGH_CALL = """
with Program(strict=False) as p:
    with subroutine("inner"):
        with rung():
            with forloop(2):
                with forloop(2):
                    out(Y2)
    with rung(X1):
        with forloop(2):
            with forloop(2):
                call("inner")
"""

_INNER_ONESHOT = """
with Program(strict=False) as p:
    with rung(X1):
        with forloop(3):
            with forloop(2, oneshot=True):
                out(Y1)
"""

_RETURN_INSIDE = """
with Program(strict=False) as p:
    with subroutine("work"):
        with rung(X1):
            with forloop(3):
                with rung(X2):
                    return_early()
    with rung():
        call("work")
"""

_END_INSIDE = """
with Program(strict=False) as p:
    with rung(X1):
        with forloop(3):
            with rung(X2):
                end_early()
"""


@pytest.mark.parametrize(
    ("source", "code", "check_code"),
    [
        (_DEEP_THROUGH_CALL, "CLK_FORLOOP_NESTING_DEPTH", "for-nesting-depth"),
        (_INNER_ONESHOT, "CLK_FORLOOP_INNER_ONESHOT", "oneshot-inside-loop"),
        (_RETURN_INSIDE, "CLK_FORLOOP_RETURN_INSIDE", "return-inside-loop"),
        (_END_INSIDE, "CLK_FORLOOP_RETURN_INSIDE", "return-inside-loop"),
    ],
)
def test_allowing_a_loop_finding_also_allows_laddercodecs_finding(source, code, check_code):
    from laddercodec import Project, check

    from pyrung.click.ladder import _exporter

    logic, mapping = build_program(source)
    # The export draws the shape that laddercodec's check() reports.
    seen: list[str] = []

    def spy(project: Project):
        found = check(project)
        seen.extend(str(finding.code) for finding in found)
        return found

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_exporter, "check", spy)
        pyrung_to_ladder(logic, mapping, allow=[code])
    assert check_code in seen


def test_allowing_a_nested_call_still_refuses_it():
    logic, mapping = build_program(_NESTED)
    with pytest.raises(LadderExportError, match="nested subroutine calls"):
        pyrung_to_ladder(logic, mapping, allow=["CLK_NESTED_CALL"])


def test_validation_sees_body_rung_contacts():
    from pyrung.click import ClickBlocks, TagMap
    from pyrung.click.validation import validate_click_program
    from pyrung.core import Program, forloop, out, rung

    blocks = ClickBlocks()
    with Program(strict=False) as logic:
        with rung(blocks.x[1]):
            with forloop(2):
                with rung(blocks.ds[blocks.ds[1]] == 0):
                    out(blocks.y[1])
                with rung(blocks.ds[blocks.ds[2]] == 0):
                    out(blocks.y[2])
    report = validate_click_program(logic, TagMap(include_system=False), mode="strict")
    locations = sorted(f.location for f in report.errors if f.code == "pointer-outside-copy")
    assert locations == [
        "main.rung[1].body_rung[0].condition[0]",
        "main.rung[1].body_rung[1].condition[0]",
    ]


def _nested_call_findings(source: str, mode: str = "strict"):
    from pyrung.click.validation import validate_click_program

    logic, mapping = build_program(source)
    report = validate_click_program(logic, mapping, mode=mode)
    return [
        f for f in (*report.errors, *report.warnings, *report.hints) if f.code == "CLK_NESTED_CALL"
    ]


_NESTED = """
with Program(strict=False) as p:
    with subroutine("inner"):
        with rung():
            out(Y2)
    with subroutine("outer"):
        with rung(X2):
            call("inner")
    with rung():
        call("outer")
"""


def test_validation_flags_a_call_inside_a_subroutine():
    (finding,) = _nested_call_findings(_NESTED)
    assert finding.severity == "error"
    assert finding.location == "subroutine 'outer' rung 1"
    assert "nested subroutine calls" in finding.message
    assert finding.suggestion
    assert finding.message.isascii() and finding.suggestion.isascii()
    (hint,) = _nested_call_findings(_NESTED, mode="warn")
    assert hint.severity == "hint"


def test_validation_flags_a_call_in_a_loop_or_branch_of_a_subroutine():
    source = """
with Program(strict=False) as p:
    with subroutine("inner"):
        with rung():
            out(Y2)
    with subroutine("outer"):
        with rung(X2):
            with forloop(2):
                call("inner")
        with rung(X3):
            out(Y3)
            with branch(X4):
                call("inner")
    with rung():
        call("outer")
"""
    findings = _nested_call_findings(source)
    assert [f.location for f in findings] == [
        "subroutine 'outer' rung 1",
        "subroutine 'outer' rung 2",
    ]


def test_validation_accepts_calls_from_main_only():
    assert _nested_call_findings(_SOURCE) == []
    source = """
with Program(strict=False) as p:
    with subroutine("work"):
        with rung():
            out(Y2)
    with rung(X1):
        with forloop(2):
            call("work")
"""
    assert _nested_call_findings(source) == []


def test_validation_flags_a_call_in_a_loop_body_rung_of_a_subroutine():
    source = """
with Program(strict=False) as p:
    with subroutine("inner"):
        with rung():
            out(Y2)
    with subroutine("outer"):
        with rung():
            with forloop(2):
                with rung(X2):
                    call("inner")
    with rung():
        call("outer")
"""
    (finding,) = _nested_call_findings(source)
    assert finding.location == "subroutine 'outer' rung 1"
