"""Test a marker in a For loop: the import, the stop it makes, the export and the finding.

The markers are ``as_drawn()``, for a rung that CLICK's Syntax Check refuses, and
``undecoded()``, for a rung that laddercodec could not decode.
"""

from __future__ import annotations

import re
import warnings
from pathlib import Path
from typing import Any

import pytest
from laddercodec import CSV_HEADER, Undecoded, read_csv, write_csv
from laddercodec.undecoded import marker_rung

from pyrung.circuitpy import P1AM, generate_circuitpy
from pyrung.circuitpy.codegen import compile_kernel
from pyrung.click import (
    TagMap,
    as_drawn,
    ladder_to_pyrung,
    pyrung_to_ladder,
    undecoded,
    undecoded_notice,
)
from pyrung.click.as_drawn import AsDrawnInstruction, as_drawn_rungs
from pyrung.click.ladder.types import LadderBundle, LadderExportError
from pyrung.click.undecoded import UndecodedInstruction, undecoded_rungs
from pyrung.core import (
    PLC,
    Bool,
    CompiledPLC,
    Int,
    Program,
    call,
    forloop,
    math,
    out,
    rung,
    subroutine,
)
from tests.core.kernel_step import step_compiled_kernel
from tests.patching import patch_names

_NO_BOX = "row 1, column A in CLICK's numbering: the contact's output reaches no box (C0202)"
_ERROR = "bad bytes at offset 12"


def _row(marker: str, cells: dict[int, str], af: str = "") -> tuple[str, ...]:
    """Return a CSV row with *cells* by column index, from A at 0, and *af* in AF."""
    row = [marker, *[""] * 31, af]
    for column, text in cells.items():
        row[column + 1] = text
    return tuple(row)


def _contact(contact: str, af: str) -> tuple[str, ...]:
    """Return a one-row rung: *contact* in column A, a wire to AF, and *af* in AF."""
    return _row("R", {0: contact, **dict.fromkeys(range(1, 31), "-")}, af)


# A contact with no wire to its output. CLICK's Syntax Check refuses it (C0202).
_UNWIRED = _row("R", {0: "X006"}, "out(Y005)")
_END = _row("R", dict.fromkeys(range(31), "-"), "end()")

_LOOP_MAIN = (
    CSV_HEADER,
    _contact("X001", "for(3)"),
    _contact("X002", "out(Y002)"),
    _UNWIRED,
    _contact("X003", "out(Y003)"),
    _contact("-", "next()"),
    _contact("X004", "out(Y004)"),
)


def _load(code: str) -> dict[str, Any]:
    namespace: dict[str, Any] = {}
    exec(compile(code, "<generated>", "exec"), namespace)
    return namespace


def _program_text(code: str) -> str:
    return code.partition("# --- Program ---")[2]


@pytest.fixture
def imported() -> tuple[str, dict[str, Any]]:
    code = ladder_to_pyrung(LadderBundle(main_rows=_LOOP_MAIN, subroutine_rows=()))
    return code, _load(code)


# ---- The import ------------------------------------------------------------------------------


def test_the_import_keeps_a_refused_body_rung_as_a_marker(imported) -> None:
    code, namespace = imported
    assert (
        "        with forloop(3):\n"
        "            with rung(X002):\n"
        "                out(Y002)\n"
        f'            comment("CLICK refuses this rung: {_NO_BOX}. Redraw it in CLICK.")\n'
        "            with rung():\n"
        '                as_drawn("""\n'
        "                R,X006,"
    ) in code
    markers = list(as_drawn_rungs(namespace["logic"]))
    assert [(scope, index) for scope, index, _ in markers] == [(None, 0)]
    assert markers[0][2].rows == (_UNWIRED,)


def test_the_import_refuses_a_refused_for_rung() -> None:
    main = (CSV_HEADER, _row("R", {0: "X001"}, "for(3)"), _contact("-", "next()"))
    expected = (
        f"Main program, rung 1: CLICK refuses this rung: {_NO_BOX}. pyrung cannot keep a For "
        "or Next rung as as_drawn(). In CLICK, draw the missing wire. Then read the program "
        "again."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        ladder_to_pyrung(LadderBundle(main_rows=main, subroutine_rows=()))


def _undecoded_source(tmp_path: Path, afs: list[tuple[str, str]], at: int, stop: str) -> Path:
    """Write a main.csv of *afs* with a marker at rung *at*, and return its folder."""
    return _markers_source(tmp_path, afs, [Undecoded(_ERROR, at, 0, 31, stop)])  # type: ignore[arg-type]


def _markers_source(tmp_path: Path, afs: list[tuple[str, str]], markers: list[Undecoded]) -> Path:
    """Write a main.csv of *afs* with each of *markers* at its rung, and return its folder."""
    seed = tmp_path / "seed.csv"
    seed.write_text(
        "\n".join([",".join(CSV_HEADER), *(",".join(_contact(*af)) for af in afs)]) + "\n",
        encoding="utf-8",
    )
    rungs: list[Any] = list(read_csv(seed))
    seed.unlink()
    source = tmp_path / "ladder"
    source.mkdir()
    for marker in sorted(markers, key=lambda found: found.rung):
        rungs.insert(marker.rung, marker_rung(marker))
    write_csv(source / "main.csv", rungs)
    return source


_UNDECODED_AFS = [
    ("X001", "for(3)"),
    ("X002", "out(Y002)"),
    ("X003", "out(Y003)"),
    ("-", "next()"),
    ("X004", "out(Y004)"),
]


def test_the_import_keeps_an_undecoded_body_rung_as_a_marker(tmp_path: Path) -> None:
    code = ladder_to_pyrung(_undecoded_source(tmp_path, _UNDECODED_AFS, 2, "end"))
    assert (
        "        with forloop(3):\n"
        "            with rung(X002):\n"
        "                out(Y002)\n"
        f"            comment('UNDECODED: CLICK rung 3, row 1: {_ERROR}')\n"
        "            with rung():\n"
        f'                undecoded("{_ERROR}", rung=2, row=0, column=31, stop="end")\n'
    ) in code
    logic = _load(code)["logic"]
    assert [(scope, index) for scope, index, _ in undecoded_rungs(logic)] == [(None, 0)]
    assert len(logic.rungs) == 2


def test_the_import_checks_the_stop_of_an_undecoded_body_rung(tmp_path: Path) -> None:
    source = _undecoded_source(tmp_path, _UNDECODED_AFS, 2, "return")
    expected = r"Main program \(main.csv\), rung 3: the undecoded marker says stop=return"
    with pytest.raises(ValueError, match=expected):
        ladder_to_pyrung(source)


_MAY_HOLD = (
    "Main program (main.csv), rung {at}: laddercodec could not decode this rung inside a For "
    "loop, and the rung may have held a for() or a next(). {why} So pyrung cannot tell which "
    "rungs the loop holds. Rewrite the rung in CLICK, then read the program again."
)


def test_the_import_refuses_a_marker_that_may_have_held_the_inner_for(tmp_path: Path) -> None:
    # In CLICK the marker held the inner for(), so Y005 is in the outer loop. Read with the
    # marker as a rung in the loop, the first next() closes the outer loop instead.
    afs = [
        ("X001", "for(2)"),
        ("X002", "out(Y002)"),
        ("-", "next()"),
        ("X005", "out(Y005)"),
        ("-", "next()"),
        ("X006", "out(Y006)"),
    ]
    why = "CLICK rung 6 is a next() with no for() above it."
    with pytest.raises(ValueError, match=f"^{re.escape(_MAY_HOLD.format(at=2, why=why))}$"):
        ladder_to_pyrung(_undecoded_source(tmp_path, afs, 1, "end"))


def test_the_import_refuses_a_marker_that_may_have_held_the_inner_next(tmp_path: Path) -> None:
    # In CLICK the marker held the inner next(), so Y005 follows both loops. Read with the
    # marker as a rung in the loop, the last next() closes the inner loop. Y005 lands in
    # the outer loop.
    afs = [
        ("X001", "for(2)"),
        ("X002", "for(3)"),
        ("X003", "out(Y002)"),
        ("X004", "out(Y003)"),
        ("-", "next()"),
        ("X005", "out(Y005)"),
    ]
    why = "The rungs end inside a For loop that has no next()."
    with pytest.raises(ValueError, match=f"^{re.escape(_MAY_HOLD.format(at=4, why=why))}$"):
        ladder_to_pyrung(_undecoded_source(tmp_path, afs, 3, "end"))


def test_the_import_refuses_a_marker_that_may_have_held_the_next(tmp_path: Path) -> None:
    afs = [("X001", "for(3)"), ("X002", "out(Y002)")]
    why = "The rungs end inside a For loop that has no next()."
    with pytest.raises(ValueError, match=f"^{re.escape(_MAY_HOLD.format(at=3, why=why))}$"):
        ladder_to_pyrung(_undecoded_source(tmp_path, afs, 2, "end"))


def test_the_import_keeps_a_marker_whose_loops_pair_up(tmp_path: Path) -> None:
    afs = [
        ("X001", "for(2)"),
        ("X002", "for(3)"),
        ("X003", "out(Y002)"),
        ("-", "next()"),
        ("X004", "out(Y003)"),
        ("-", "next()"),
        ("X005", "out(Y005)"),
    ]
    logic = _load(ladder_to_pyrung(_undecoded_source(tmp_path, afs, 3, "end")))["logic"]
    (marker,) = (marker for _, _, marker in undecoded_rungs(logic))
    assert marker.in_loop and len(logic.rungs) == 2


def test_the_import_refuses_two_markers_that_may_have_held_a_for_and_its_next(
    tmp_path: Path,
) -> None:
    # In CLICK the first marker held a for(1) and the second held the next() of the for(3).
    # Read with both markers as rungs in the loop, the for() and next() rungs still pair up.
    # But Y005 lands in the for(2). In CLICK it is in the for(3), which runs only while X002
    # is on.
    afs = [
        ("X001", "for(2)"),
        ("X002", "for(3)"),
        ("X003", "out(Y003)"),
        ("-", "next()"),
        ("X005", "out(Y005)"),
        ("-", "next()"),
        ("X008", "out(Y008)"),
    ]
    markers = [Undecoded(_ERROR, 2, 0, 31, "end"), Undecoded(_ERROR, 6, 0, 31, "end")]
    why = "CLICK rung 7 is another rung that laddercodec could not decode."
    with pytest.raises(ValueError, match=f"^{re.escape(_MAY_HOLD.format(at=3, why=why))}$"):
        ladder_to_pyrung(_markers_source(tmp_path, afs, markers))


def test_the_import_refuses_a_second_marker_after_the_loop(tmp_path: Path) -> None:
    afs = [("X001", "for(2)"), ("X002", "out(Y002)"), ("-", "next()"), ("X003", "out(Y003)")]
    markers = [Undecoded(_ERROR, 1, 0, 31, "end"), Undecoded(_ERROR, 5, 0, 31, "end")]
    why = "CLICK rung 6 is another rung that laddercodec could not decode."
    with pytest.raises(ValueError, match=f"^{re.escape(_MAY_HOLD.format(at=2, why=why))}$"):
        ladder_to_pyrung(_markers_source(tmp_path, afs, markers))


def test_the_import_keeps_a_marker_in_a_loop_that_stands_for_the_rest(tmp_path: Path) -> None:
    # laddercodec stopped reading at the marker, so the loop's next() is in the unread rungs.
    afs = [("X001", "for(3)"), ("X002", "out(Y002)")]
    markers = [Undecoded(_ERROR, 2, 0, 31, "end", to_the_end=True)]
    code = ladder_to_pyrung(_markers_source(tmp_path, afs, markers))
    logic = _load(code)["logic"]
    (marker,) = (marker for _, _, marker in undecoded_rungs(logic))
    assert marker.in_loop and marker.to_the_end and len(logic.rungs) == 1
    runner = PLC(logic, dt=0.010)
    runner.patch({"X001": True, "X002": True})
    runner.step()
    assert runner.current_state.tags["Y002"] is True


# ---- The scan --------------------------------------------------------------------------------

_GO, _COUNT, _AFTER_IN_LOOP, _AFTER = Bool("Go"), Int("Count"), Bool("InLoop"), Bool("After")
_ROWS = "R,X006\n"


def _marker(kind: str, stop: str) -> None:
    if kind == "as_drawn":
        as_drawn(_ROWS, stop=stop)  # type: ignore[arg-type]
    else:
        undecoded(_ERROR, rung=2, stop=stop)  # type: ignore[arg-type]


def _main_loop(kind: str) -> Program:
    """Return a program whose For loop of 3 counts and then reaches the marker.

    A rung in the loop follows the marker, and a rung follows the loop.
    """
    with Program(strict=False) as logic:
        with rung(_GO), forloop(3):
            with rung():
                math(_COUNT + 1, _COUNT)
            with rung():
                _marker(kind, "end")
            with rung():
                out(_AFTER_IN_LOOP)
        with rung():
            out(_AFTER)
    return logic


def _nested_loop(kind: str) -> Program:
    """Return a program that reaches the marker in a loop of 3 inside a loop of 3."""
    with Program(strict=False) as logic:
        with rung(_GO), forloop(3):
            with rung(), forloop(3):
                with rung():
                    math(_COUNT + 1, _COUNT)
                with rung():
                    _marker(kind, "end")
            with rung():
                out(_AFTER_IN_LOOP)
        with rung():
            out(_AFTER)
    return logic


def _sub_loop(kind: str) -> Program:
    """Return a program that calls a subroutine whose loop reaches the marker.

    A rung in main follows the call.
    """
    main_after = Bool("MainAfter")
    with Program(strict=False) as logic:
        with rung():
            call("Sub")
        with rung():
            out(main_after)
        with subroutine("Sub"):
            with rung(_GO), forloop(3):
                with rung():
                    math(_COUNT + 1, _COUNT)
                with rung():
                    _marker(kind, "return")
                with rung():
                    out(_AFTER_IN_LOOP)
            with rung():
                out(_AFTER)
    return logic


_KINDS = ["as_drawn", "undecoded"]
_ENGINES = [PLC, CompiledPLC]


@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize("build", [_main_loop, _nested_loop], ids=["loop", "nested loop"])
@pytest.mark.parametrize("kind", _KINDS)
def test_a_scan_ends_at_a_marker_in_a_loop(kind, build, engine) -> None:
    runner = engine(build(kind), dt=0.010)
    runner.patch({"Go": True})
    runner.step()
    tags = runner.current_state.tags
    # One iteration runs up to the marker. Nothing after it runs.
    assert tags["Count"] == 1
    assert not tags.get("InLoop", False) and not tags.get("After", False)

    runner.run_for(0.1)
    assert runner.current_state.tags["Count"] == 11

    # With the loop's rung false, the scan never reaches the marker.
    runner.patch({"Go": False})
    runner.step()
    tags = runner.current_state.tags
    assert tags["Count"] == 11 and tags["After"] is True


@pytest.mark.parametrize("engine", _ENGINES)
@pytest.mark.parametrize("kind", _KINDS)
def test_a_subroutine_returns_at_a_marker_in_a_loop(kind, engine) -> None:
    runner = engine(_sub_loop(kind), dt=0.010)
    runner.patch({"Go": True})
    runner.step()
    tags = runner.current_state.tags
    assert tags["Count"] == 1
    assert not tags.get("InLoop", False) and not tags.get("After", False)
    # The return leaves only the subroutine.
    assert tags["MainAfter"] is True


@pytest.mark.parametrize("blockless", [False, True])
@pytest.mark.parametrize("kind", _KINDS)
def test_the_kernel_ends_at_a_marker_in_a_loop(kind, blockless) -> None:
    for build in (_main_loop, _sub_loop):
        compiled = compile_kernel(build(kind), blockless=blockless)
        kernel = compiled.create_kernel()
        kernel.tags["Go"] = True
        step_compiled_kernel(compiled, kernel, dt=0.010)
        assert kernel.tags["Count"] == 1
        assert not kernel.tags.get("InLoop", False) and not kernel.tags.get("After", False)


@pytest.mark.parametrize("kind", _KINDS)
def test_circuitpython_refuses_a_marker_in_a_loop(kind) -> None:
    hardware = P1AM()
    hardware.slot(1, "P1-08SIM")
    # The message is the one that a marker outside a loop gets.
    with pytest.raises(NotImplementedError, match=rf"A code.py cannot run {kind}\(\)"):
        generate_circuitpy(_main_loop(kind), hardware, target_scan_ms=10.0)


def test_the_imported_loop_runs_as_drawn(imported) -> None:
    _, namespace = imported
    for engine in _ENGINES:
        runner = engine(namespace["logic"], dt=0.010)
        patch_names(runner, {f"X00{n}": True for n in range(1, 7)})
        runner.step()
        tags = runner.current_state.tags
        assert tags["Y002"] is True
        assert not any(tags.get(name, False) for name in ("Y003", "Y004", "Y005"))


# ---- The export ------------------------------------------------------------------------------


def test_the_export_writes_the_rows_between_for_and_next(imported, tmp_path: Path) -> None:
    code, namespace = imported
    with pytest.warns(UserWarning, match="CLK_AS_DRAWN"):
        bundle = pyrung_to_ladder(namespace["logic"], namespace["mapping"])
    assert bundle.main_rows == (*_LOOP_MAIN, _END)
    bundle.write(tmp_path)
    assert _program_text(ladder_to_pyrung(tmp_path)) == _program_text(code)


@pytest.mark.parametrize("options", [{}, {"validate": False}], ids=str)
def test_the_export_refuses_an_undecoded_marker_in_a_loop(tmp_path: Path, options) -> None:
    code = ladder_to_pyrung(_undecoded_source(tmp_path, _UNDECODED_AFS, 2, "end"))
    namespace = _load(code)
    with pytest.raises(LadderExportError, match="CLICK cannot take undecoded"):
        pyrung_to_ladder(namespace["logic"], namespace["mapping"], **options)


# ---- The finding and the notice --------------------------------------------------------------


def _findings(logic: Program, code: str) -> list[Any]:
    report = TagMap({}).validate(logic, mode="warn")
    everything = (*report.errors, *report.warnings, *report.hints)
    return [finding for finding in everything if finding.code == code]


def test_click_validation_reports_a_marker_in_a_loop(imported) -> None:
    _, namespace = imported
    (finding,) = _findings(namespace["logic"], "CLK_AS_DRAWN")
    assert finding.message == (
        f"CLICK's Syntax Check refuses the rung at {finding.location}: {_NO_BOX}. A scan "
        "ends at this rung when its For loop reaches it. The loop stops, and no rung after "
        "it in main runs on that scan."
    )
    # A marker in a loop is not a return_early() in a loop.
    assert not _findings(namespace["logic"], "CLK_FORLOOP_RETURN_INSIDE")

    (finding,) = _findings(_sub_loop("undecoded"), "undecoded-rung")
    assert finding.message.endswith(
        "The subroutine returns at this rung when its For loop reaches it. The loop stops, "
        "and no rung after it runs on that call."
    )


def test_the_notice_names_the_rung_that_holds_the_loop(imported) -> None:
    _, namespace = imported
    assert undecoded_notice(namespace["logic"]) == (
        f"CLICK's Syntax Check refuses the rung at main rung 1: {_NO_BOX}. A scan ends at "
        "this rung when its For loop reaches it. The loop stops, and no rung after it in main "
        "runs on that scan."
    )


def test_core_check_reads_a_marker_in_a_loop() -> None:
    for kind in _KINDS:
        for build in (_main_loop, _nested_loop, _sub_loop):
            build(kind).check()


# ---- Where the DSL takes a marker ------------------------------------------------------------


@pytest.mark.parametrize("kind", _KINDS)
def test_a_body_rung_with_no_conditions_of_its_own_takes_a_marker(kind) -> None:
    with Program(strict=False) as logic:
        with rung(_GO), forloop(2):
            with rung():
                _marker(kind, "end")
    (loop,) = logic.rungs[0]._instructions
    (marker,) = loop.instructions
    assert isinstance(marker, AsDrawnInstruction | UndecodedInstruction)
    assert marker.in_loop


@pytest.mark.parametrize("kind", _KINDS)
def test_a_marker_in_a_loop_must_be_alone_in_a_body_rung(kind) -> None:
    alone = "must be the only thing in a rung with no conditions"
    with pytest.raises(RuntimeError, match=alone), Program(strict=False):
        with rung(), forloop(2):
            _marker(kind, "end")
    with pytest.raises(RuntimeError, match=alone), Program(strict=False):
        with rung(), forloop(2), rung(_GO):
            _marker(kind, "end")
    with pytest.raises(RuntimeError, match=alone), Program(strict=False):
        with rung(), forloop(2), rung():
            out(_AFTER)
            _marker(kind, "end")


@pytest.mark.parametrize("kind", _KINDS)
def test_a_markers_stop_in_a_loop_must_match_its_scope(kind) -> None:
    with pytest.raises(RuntimeError, match="Pass stop='end' there"), Program(strict=False):
        with rung(), forloop(2), rung():
            _marker(kind, "return")
    with pytest.raises(RuntimeError, match="Pass stop='return' there"), Program(strict=False):
        with subroutine("Sub"), rung(), forloop(2), rung():
            _marker(kind, "end")


def test_the_export_check_warns_once_per_marker(imported) -> None:
    _, namespace = imported
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        pyrung_to_ladder(namespace["logic"], namespace["mapping"])
    assert sum("[CLK_AS_DRAWN]" in str(warning.message) for warning in caught) == 1
