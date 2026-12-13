"""as_drawn(): the import, the stop it makes, the export, the finding and the refusals."""

from __future__ import annotations

import re
import sys
import warnings
from pathlib import Path
from typing import Any

import pytest
from laddercodec import CSV_HEADER, encode, read_csv

from pyrung.circuitpy import P1AM, generate_circuitpy
from pyrung.circuitpy.codegen import compile_kernel
from pyrung.click import (
    TagMap,
    as_drawn,
    ladder_to_pyrung,
    pyrung_to_ladder,
    undecoded_notice,
)
from pyrung.click.as_drawn import AsDrawnInstruction, as_drawn_rungs, rows_text
from pyrung.click.codegen.api import ladder_to_pyrung_project
from pyrung.click.ladder import LadderExportError
from pyrung.click.ladder.types import LadderBundle
from pyrung.core import (
    PLC,
    Bool,
    CompiledPLC,
    Program,
    branch,
    call,
    forloop,
    out,
    rung,
    subroutine,
)
from tests.core.kernel_step import step_compiled_kernel

_BRIDGE = "the circuit is not series-parallel (C0001)"
_NO_BOX = "row 1, column A in CLICK's numbering: the contact's output reaches no box (C0202)"


def _row(marker: str, cells: dict[int, str], af: str = "") -> tuple[str, ...]:
    """Return a CSV row with *cells* by column index, from A at 0, and *af* in AF."""
    row = [marker, *[""] * 31, af]
    for column, text in cells.items():
        row[column + 1] = text
    return tuple(row)


def _wires(cells: dict[int, str], start: int) -> dict[int, str]:
    return {**cells, **{column: "-" for column in range(start, 31) if column not in cells}}


def _contact(contact: str, af: str) -> tuple[str, ...]:
    return _row("R", _wires({0: contact}, 1), af)


# CLICK's Syntax Check refuses a bridge. The two comment rows belong to the rung.
_BRIDGE_ROWS = (
    ("#", "The bridge"),
    ("#", 'Its comment holds "quotes", a comma and a \\ backslash'),
    _row("R", _wires({0: "X001", 1: "T", 2: "X003", 3: "T"}, 4), "out(Y001)"),
    _row("", {1: "X005", 2: "|", 3: "|"}),
    _row("", {0: "X002", 1: "-", 2: "X004"}),
)

# A contact with no wire to its output. CLICK's Syntax Check refuses it (C0202).
_UNWIRED_ROWS = (_row("R", {0: "X006"}, "out(Y005)"),)

_MAIN = (
    CSV_HEADER,
    _contact("X001", "out(Y001)"),
    *_BRIDGE_ROWS,
    _contact("X002", "out(Y002)"),
    _contact("X003", 'call("Sub")'),
)
_SUB = (
    CSV_HEADER,
    _contact("X004", "out(Y003)"),
    *_UNWIRED_ROWS,
    _contact("X005", "out(Y004)"),
)


def _bundle() -> LadderBundle:
    return LadderBundle(main_rows=_MAIN, subroutine_rows=(("Sub", _SUB),))


def _load(code: str) -> dict[str, Any]:
    namespace: dict[str, Any] = {}
    exec(compile(code, "<generated>", "exec"), namespace)
    return namespace


@pytest.fixture
def imported() -> tuple[str, dict[str, Any]]:
    code = ladder_to_pyrung(_bundle())
    return code, _load(code)


# ---- The import ------------------------------------------------------------------------------


def test_the_import_writes_a_refused_rung_as_its_rows(imported) -> None:
    code, _ = imported
    assert "from pyrung.click import ClickBlocks, TagMap, as_drawn" in code
    expected = (
        f"    comment('CLICK refuses this rung: {_BRIDGE}. Redraw it in CLICK.')\n"
        "    with rung():\n"
        '        as_drawn(r"""\n'
        "        #,The bridge\n"
        '        #,"Its comment holds ""quotes"", a comma and a \\ backslash"\n'
        f"        R,X001,T,X003,T,{','.join(['-'] * 27)},out(Y001)\n"
        "        ,,X005,|,|\n"
        "        ,X002,-,X004\n"
        '        """, stop="end")\n'
    )
    assert expected in code
    assert 'as_drawn("""\n            R,X006,' in code and 'stop="return")' in code


def test_the_rows_hold_the_rung_and_its_comment(imported) -> None:
    _, namespace = imported
    logic = namespace["logic"]
    markers = list(as_drawn_rungs(logic))
    assert [(scope, index) for scope, index, _ in markers] == [(None, 1), ("Sub", 1)]
    main_marker, sub_marker = (marker for _, _, marker in markers)
    assert main_marker.rows == _BRIDGE_ROWS
    assert (main_marker.stop, sub_marker.stop) == ("end", "return")
    assert logic.rungs[1].comment == f"CLICK refuses this rung: {_BRIDGE}. Redraw it in CLICK."
    assert logic.subroutines["Sub"][1].comment == (
        f"CLICK refuses this rung: {_NO_BOX}. Redraw it in CLICK."
    )


def test_the_project_import_exports_every_rung_again(tmp_path: Path) -> None:
    out_dir = tmp_path / "project"
    files = ladder_to_pyrung_project(_bundle(), output_dir=out_dir)
    assert "from pyrung.click import as_drawn" in files["src/plc/subroutines/_sub_sub.py"]
    assert "from pyrung.click import as_drawn" in files["src/plc/main.py"]
    sys.path.insert(0, str(out_dir / "src"))
    try:
        from plc.main import logic
        from plc.tags import mapping
    finally:
        sys.path.remove(str(out_dir / "src"))
        for name in [name for name in sys.modules if name == "plc" or name.startswith("plc.")]:
            del sys.modules[name]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        bundle = pyrung_to_ladder(logic, mapping)
    assert bundle.main_rows == (*_MAIN, _end_rung())
    assert bundle.subroutine_rows == (("Sub", (*_SUB, _return_rung())),)


def test_the_import_writes_a_coil_above_a_box_on_its_input_wire_as_its_rows() -> None:
    # circuits() reads this rung, but CLICK refuses it (C000A).
    rows = (
        _row("R", _wires({0: "X001", 1: "T"}, 2), "out(Y002)"),
        _row("", _wires({1: "X003"}, 2), "on_delay(T2,TD2,preset=1000,unit=Tms)"),
        _row("", _wires({0: "X002"}, 1), ".reset()"),
    )
    main = (CSV_HEADER, *rows, _contact("X004", "out(Y003)"))
    code = ladder_to_pyrung(LadderBundle(main_rows=main, subroutine_rows=()))
    assert '(C000A). Redraw it in CLICK.")' in code
    assert 'as_drawn("""\n        R,X001,T,' in code
    _load(code)


def test_the_import_refuses_a_refused_rung_inside_a_for_loop() -> None:
    main = (CSV_HEADER, _contact("X001", "for(3)"), *_UNWIRED_ROWS, _contact("-", "next()"))
    bundle = LadderBundle(main_rows=main, subroutine_rows=())
    expected = (
        f"Main program, rung 2: CLICK refuses this rung: {_NO_BOX}. pyrung keeps such a "
        "rung as as_drawn() only outside a For loop. In CLICK, draw the missing wire. Then "
        "read the program again."
    )
    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        ladder_to_pyrung(bundle)


# ---- The scan --------------------------------------------------------------------------------

_ALL_ON = {f"X00{n}": True for n in range(1, 7)}


@pytest.mark.parametrize("engine", [PLC, CompiledPLC])
def test_no_rung_after_a_marker_runs(imported, engine) -> None:
    _, namespace = imported
    runner = engine(namespace["logic"], dt=0.010)
    runner.patch(_ALL_ON)
    runner.step()
    runner.run_for(0.5)
    tags = runner.current_state.tags
    # Main ends at its marker, so Y002 stays off and Sub is never called.
    assert tags["Y001"] is True
    assert not any(tags.get(name, False) for name in ("Y002", "Y003", "Y004"))


def _sub_rows() -> str:
    return "R,X006\n"


def _called_sub() -> Program:
    """Main calls Sub. Sub writes A, returns at its marker and never writes B."""
    a, b, go, after = Bool("A"), Bool("B"), Bool("Go"), Bool("After")
    with Program(strict=False) as logic:
        with rung(go):
            call("Sub")
        with rung(go):
            out(after)
        with subroutine("Sub"):
            with rung():
                out(a)
            with rung():
                as_drawn(_sub_rows(), stop="return")
            with rung():
                out(b)
    return logic


@pytest.mark.parametrize("engine", [PLC, CompiledPLC])
def test_a_subroutine_returns_at_its_marker(engine) -> None:
    runner = engine(_called_sub(), dt=0.010)
    runner.patch({"Go": True})
    runner.step()
    tags = runner.current_state.tags
    assert (tags["A"], tags.get("B", False), tags["After"]) == (True, False, True)


@pytest.mark.parametrize("blockless", [False, True])
def test_the_kernel_stops_at_the_marker_too(imported, blockless) -> None:
    _, namespace = imported
    compiled = compile_kernel(namespace["logic"], blockless=blockless)
    kernel = compiled.create_kernel()
    kernel.tags.update(_ALL_ON)
    step_compiled_kernel(compiled, kernel, dt=0.010)
    assert kernel.tags["Y001"] is True
    assert not kernel.tags.get("Y002", False)

    compiled = compile_kernel(_called_sub(), blockless=blockless)
    kernel = compiled.create_kernel()
    kernel.tags["Go"] = True
    step_compiled_kernel(compiled, kernel, dt=0.010)
    assert (kernel.tags["A"], kernel.tags.get("B", False), kernel.tags["After"]) == (
        True,
        False,
        True,
    )


# ---- The export ------------------------------------------------------------------------------


def _end_rung() -> tuple[str, ...]:
    return _row("R", _wires({}, 0), "end()")


def _return_rung() -> tuple[str, ...]:
    return _row("R", _wires({}, 0), "return()")


@pytest.mark.parametrize("options", [{}, {"validate": False}], ids=str)
def test_the_export_writes_the_rows_and_every_rung_after_them(imported, options) -> None:
    _, namespace = imported
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        bundle = pyrung_to_ladder(namespace["logic"], namespace["mapping"], **options)
    assert bundle.main_rows == (*_MAIN, _end_rung())
    assert bundle.subroutine_rows == (("Sub", (*_SUB, _return_rung())),)


def test_the_export_refuses_a_marker_with_a_comment_too_long() -> None:
    # The export lets through only the wiring findings on a marker. CLICK can't store this
    # comment.
    rows = (("#", "x" * 1500), *_BRIDGE_ROWS[2:])
    with Program(strict=False) as logic:
        with rung():
            as_drawn(rows_text(rows), stop="end")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(LadderExportError, match="The comment is too long"):
            pyrung_to_ladder(logic, TagMap({}))


def test_the_export_warns_about_each_marker(imported) -> None:
    _, namespace = imported
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        pyrung_to_ladder(namespace["logic"], namespace["mapping"])
    assert sum("[CLK_AS_DRAWN]" in str(warning.message) for warning in caught) == 2


def test_the_export_imports_as_the_same_program(imported, tmp_path: Path) -> None:
    code, namespace = imported
    with pytest.warns(UserWarning, match="CLK_AS_DRAWN"):
        bundle = pyrung_to_ladder(namespace["logic"], namespace["mapping"])
    bundle.write(tmp_path)
    # The export adds return() to the subroutine, so the import names return_early.
    program = code.partition("# --- Program ---")[2]
    assert ladder_to_pyrung(tmp_path).partition("# --- Program ---")[2] == program


@pytest.mark.parametrize(
    ("comment", "opening"),
    [
        ('Say """hi"""', "as_drawn('''"),
        ("Say \"\"\" and ''' both", "as_drawn('"),
        ("A\ttab", "as_drawn('"),
    ],
    ids=["triple double quotes", "both triple quotes", "a tab"],
)
def test_the_rows_keep_any_comment(comment: str, opening: str) -> None:
    rows = (CSV_HEADER, ("#", comment), *_BRIDGE_ROWS[2:])
    code = ladder_to_pyrung(LadderBundle(main_rows=rows, subroutine_rows=()))
    assert f"        {opening}" in code
    namespace = _load(code)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        bundle = pyrung_to_ladder(namespace["logic"], namespace["mapping"])
    assert bundle.main_rows == (*rows, _end_rung())


def test_laddercodec_encodes_the_export_as_it_encodes_the_source(imported, tmp_path: Path) -> None:
    _, namespace = imported
    with pytest.warns(UserWarning, match="CLK_AS_DRAWN"):
        bundle = pyrung_to_ladder(namespace["logic"], namespace["mapping"])
    # The source ends each program as the export does, with end() or return().
    source_bundle = LadderBundle(
        main_rows=(*_MAIN, _end_rung()), subroutine_rows=(("Sub", (*_SUB, _return_rung())),)
    )
    source_bundle.write(tmp_path / "source")
    bundle.write(tmp_path / "export")

    # Match files by name without case, because the writers may differ in the case of a
    # subroutine's file name and Linux file names are case-sensitive.
    def files(root: Path) -> dict[str, Path]:
        return {path.relative_to(root).as_posix().lower(): path for path in root.rglob("*.csv")}

    source_files, export_files = files(tmp_path / "source"), files(tmp_path / "export")
    assert {"main.csv", "subroutines/sub.csv"} <= source_files.keys()
    assert source_files.keys() == export_files.keys()
    for name, path in source_files.items():
        source = read_csv(path, as_written=True)
        export = read_csv(export_files[name], as_written=True)
        assert encode(export) == encode(source)


# ---- The finding and the refusals ------------------------------------------------------------


def _findings(logic: Program, mode: str) -> list[Any]:
    report = TagMap({}).validate(logic, mode=mode)
    return [
        finding
        for finding in (*report.errors, *report.warnings, *report.hints)
        if finding.code == "CLK_AS_DRAWN"
    ]


@pytest.mark.parametrize(("mode", "severity"), [("warn", "warning"), ("strict", "error")])
def test_click_validation_reports_each_marker(imported, mode, severity) -> None:
    _, namespace = imported
    findings = _findings(namespace["logic"], mode)
    assert [finding.severity for finding in findings] == [severity, severity]
    main, sub = findings
    assert main.message == (
        f"CLICK's Syntax Check refuses the rung at {main.location}: {_BRIDGE}. "
        "Each scan ends at this rung, so no rung after it in main runs."
    )
    assert "main.rung[2]" in main.location
    assert main.suggestion == (
        "In CLICK, redraw the rung as contacts in series and in parallel. Then import the "
        "project again. Until then, the export to CLICK writes the rung as it is."
    )
    assert sub.message.endswith(
        f"{_NO_BOX}. The subroutine returns at this rung, so no rung after it runs."
    )
    assert sub.suggestion is not None and sub.suggestion.startswith(
        "In CLICK, draw the missing wire."
    )
    for finding in findings:
        assert "delete" not in f"{finding.message} {finding.suggestion}".lower()
        assert "remove the rung" not in f"{finding.message} {finding.suggestion}".lower()


def test_the_notice_names_each_marker(imported) -> None:
    _, namespace = imported
    assert undecoded_notice(namespace["logic"]).splitlines() == [
        f"CLICK's Syntax Check refuses the rung at main rung 2: {_BRIDGE}. Each scan ends at "
        "this rung, so no rung after it in main runs.",
        f"CLICK's Syntax Check refuses the rung at subroutine 'Sub' rung 2: {_NO_BOX}. The "
        "subroutine returns at this rung, so no rung after it runs.",
    ]


def test_circuitpython_refuses_a_marker() -> None:
    hardware = P1AM()
    hardware.slot(1, "P1-08SIM")
    with pytest.raises(NotImplementedError, match=r"A code.py cannot run as_drawn\(\)"):
        generate_circuitpy(_called_sub(), hardware, target_scan_ms=10.0)


# ---- Where the DSL takes a marker ------------------------------------------------------------


def test_a_marker_must_be_alone_in_a_rung_of_its_own() -> None:
    go, light = Bool("Go"), Bool("Light")
    alone = "must be the only thing in a rung with no conditions"
    with pytest.raises(RuntimeError, match=alone), Program(strict=False):
        with rung(go):
            as_drawn(_sub_rows(), stop="end")
    with pytest.raises(RuntimeError, match=alone), Program(strict=False):
        with rung():
            out(light)
            as_drawn(_sub_rows(), stop="end")
    with pytest.raises(RuntimeError, match=alone), Program(strict=False):
        with rung(), branch(go):
            as_drawn(_sub_rows(), stop="end")
    with pytest.raises(RuntimeError, match=alone), Program(strict=False):
        with rung(), forloop(2):
            as_drawn(_sub_rows(), stop="end")


def test_a_markers_stop_must_match_its_scope() -> None:
    with pytest.raises(RuntimeError, match="Pass stop='end' there"), Program(strict=False):
        with rung():
            as_drawn(_sub_rows(), stop="return")  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="Pass stop='return' there"), Program(strict=False):
        with subroutine("Sub"), rung():
            as_drawn(_sub_rows(), stop="end")


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (
            ",".join(_contact("X001", "out(Y001)")),
            "CLICK's Syntax Check accepts the rung in as_drawn(), so pyrung can run it.",
        ),
        ("R,X006\nR,X007\n", "Its rows hold 2 rungs."),
        (",".join(_contact("X001", "on_delay(T1)")), "laddercodec cannot read"),
    ],
    ids=["accepted", "two rungs", "unreadable"],
)
def test_as_drawn_refuses_rows_that_are_not_one_refused_rung(rows: str, message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)), Program(strict=False), rung():
        as_drawn(rows, stop="end")


def test_as_drawn_takes_its_rows_as_one_string() -> None:
    with pytest.raises(ValueError, match="needs its rows as one string"):
        with Program(strict=False), rung():
            as_drawn(["R,X006"], stop="end")  # type: ignore[arg-type]


def test_as_drawn_ignores_the_indent_and_blank_lines() -> None:
    with Program(strict=False) as logic:
        with rung():
            as_drawn(
                """

                R,X006

                """,
                stop="end",
            )
    marker = logic.rungs[0]._instructions[0]
    assert isinstance(marker, AsDrawnInstruction)
    assert marker.rows == (_row("R", {0: "X006"}),)
