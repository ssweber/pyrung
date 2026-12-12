"""Tests for laddercodec CSV → pyrung codegen (``ladder_to_pyrung``)."""

from __future__ import annotations

import csv
import re
import textwrap
import warnings
from itertools import product
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from pyrung.click import (
    ClickBlocks,
    CodegenIdentityError,
    TagMap,
    ladder_to_pyrung,
    ladder_to_pyrung_project,
    pyrung_to_ladder,
)

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()
from pyrung.click.codegen.analyzer import _analyze_rungs
from pyrung.click.codegen.parser import _parse_csv
from pyrung.click.codegen.utils import _parse_af_args
from pyrung.core import (
    Block,
    Bool,
    Int,
    Or,
    Program,
    Real,
    TagType,
    Timer,
    rung,
)
from pyrung.core.program import (
    branch,
    comment,
    copy,
    fill,
    latch,
    math,
    on_delay,
    out,
    reset,
)
from tests.click.helpers import (
    build_program,
    exec_with_source,
    join_continued,
    normalize_pyrung,
    pyrung_import_names,
    strip_pyrung_boilerplate,
)

Tmr = Timer("Timer")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _export_csv(program: Program, tag_map: TagMap, tmp_path: Path) -> Path:
    """Export a program to CSV bundle and return the main.csv path."""
    bundle = pyrung_to_ladder(program, tag_map)
    bundle.write(tmp_path)
    return tmp_path / "main.csv"


def _round_trip(
    program: Program,
    tag_map: TagMap,
    tmp_path: Path,
    *,
    nicknames: dict[str, str] | None = None,
) -> tuple[str, list[tuple[str, ...]], list[tuple[str, ...]]]:
    """Full round-trip: program → CSV → codegen → exec → CSV₂.

    Returns (generated_code, original_rows, reproduced_rows).
    """
    bundle = pyrung_to_ladder(program, tag_map)
    original_rows = list(bundle.main_rows)

    # Write full bundle (main.csv + subroutines/*.csv)
    csv_dir = tmp_path / "original"
    bundle.write(csv_dir)

    # If subroutines exist, pass directory; otherwise pass main.csv
    has_subs = bool(bundle.subroutine_rows)
    csv_input = csv_dir if has_subs else csv_dir / "main.csv"
    code = ladder_to_pyrung(csv_input, nicknames=nicknames)

    # Execute the generated code (exec_with_source resets the banks first —
    # the original TagMap already claimed bank slot identities)
    ns: dict = {}
    exec_with_source(code, ns)

    # Re-export
    logic2 = ns["logic"]
    mapping2 = ns["mapping"]
    bundle2 = pyrung_to_ladder(logic2, mapping2)
    reproduced_rows = list(bundle2.main_rows)

    return code, original_rows, reproduced_rows


def _codegen_body(source: str) -> str:
    logic, mapping = build_program(source)
    bundle = pyrung_to_ladder(logic, mapping)
    return strip_pyrung_boilerplate(ladder_to_pyrung(bundle))


def _strip_codegen_program_body(code: str) -> str:
    """Extract the generated Program body while preserving rung comments."""
    lines = code.splitlines()

    prog_start = None
    for i, line in enumerate(lines):
        if line.lstrip().startswith("with Program"):
            prog_start = i
            break

    if prog_start is None:
        raise ValueError(f"Expected 'with Program' in generated code, got:\n{code[:200]}")

    base_indent = len(lines[prog_start]) - len(lines[prog_start].lstrip())
    body_lines: list[str] = []
    for line in lines[prog_start + 1 :]:
        stripped = line.strip()
        if not stripped:
            body_lines.append("")
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= base_indent:
            break
        body_lines.append(line[base_indent + 4 :])

    return normalize_pyrung("\n".join(body_lines))


def _codegen_program_body(source: str) -> str:
    logic, mapping = build_program(source)
    bundle = pyrung_to_ladder(logic, mapping)
    return _strip_codegen_program_body(ladder_to_pyrung(bundle))


def _assert_codegen_body(source: str, expected: str) -> None:
    assert _codegen_body(source) == normalize_pyrung(textwrap.dedent(expected))


def _assert_wires_import_as(source: str, expected: str) -> None:
    """Assert that *source*, exported with its continued rungs joined into one CLICK rung, imports
    as *expected*."""
    logic, mapping = build_program(source)
    bundle = join_continued(pyrung_to_ladder(logic, mapping), logic)
    code = strip_pyrung_boilerplate(ladder_to_pyrung(bundle))
    assert code == normalize_pyrung(textwrap.dedent(expected))


def _assert_codegen_program_body(source: str, expected: str) -> None:
    assert _codegen_program_body(source) == normalize_pyrung(textwrap.dedent(expected))


def _assert_generated_code(actual: str, expected: str) -> None:
    assert normalize_pyrung(actual) == normalize_pyrung(textwrap.dedent(expected))


def _assert_codegen_full(
    source: str, expected: str, *, nicknames: dict[str, str] | None = None
) -> None:
    logic, mapping = build_program(source)
    bundle = pyrung_to_ladder(logic, mapping)
    _assert_generated_code(ladder_to_pyrung(bundle, nicknames=nicknames), expected)


_REPO_ROOT = Path(__file__).resolve().parents[2]
_WHEATSTONE_FIXTURE = _REPO_ROOT / "tests" / "fixtures" / "wheatstone_bridge.csv"
_WHEATSTONE_CONTACTS = ("X001", "X002", "X003", "X004", "X005")


# ---------------------------------------------------------------------------
# Phase 1: CSV parsing tests
# ---------------------------------------------------------------------------


class TestCsvParsing:
    def test_simple_rung(self, tmp_path: Path):
        csv_path = tmp_path / "test.csv"
        rows = [
            [
                "marker",
                *[chr(ord("A") + i) for i in range(26)],
                *[f"A{chr(ord('A') + i)}" for i in range(5)],
                "AF",
            ],
            ["R", "X001", *["-"] * 30, "out(Y001)"],
        ]
        with csv_path.open("w", newline="") as f:
            csv.writer(f).writerows(rows)

        raw_rungs = _parse_csv(csv_path)
        assert len(raw_rungs) == 1
        assert raw_rungs[0].comment_lines == []
        assert raw_rungs[0].rows == [rows[1]]

    def test_comment_rows(self, tmp_path: Path):
        csv_path = tmp_path / "test.csv"
        rows = [
            [
                "marker",
                *[chr(ord("A") + i) for i in range(26)],
                *[f"A{chr(ord('A') + i)}" for i in range(5)],
                "AF",
            ],
            ["#", "Start motor"],
            ["#", "when button pressed"],
            ["R", "X001", *["-"] * 30, "out(Y001)"],
        ]
        with csv_path.open("w", newline="") as f:
            csv.writer(f).writerows(rows)

        raw_rungs = _parse_csv(csv_path)
        assert len(raw_rungs) == 1
        assert raw_rungs[0].comment_lines == ["Start motor", "when button pressed"]

    def test_multiple_rungs(self, tmp_path: Path):
        csv_path = tmp_path / "test.csv"
        header = [
            "marker",
            *[chr(ord("A") + i) for i in range(26)],
            *[f"A{chr(ord('A') + i)}" for i in range(5)],
            "AF",
        ]
        rows = [
            header,
            ["R", "X001", *["-"] * 30, "out(Y001)"],
            ["R", "X002", *["-"] * 30, "latch(Y002)"],
        ]
        with csv_path.open("w", newline="") as f:
            csv.writer(f).writerows(rows)

        raw_rungs = _parse_csv(csv_path)
        assert len(raw_rungs) == 2


# ---------------------------------------------------------------------------
# Phase 2: Topology analysis tests
# ---------------------------------------------------------------------------


class TestTopologyAnalysis:
    def test_simple_and_chain(self, tmp_path: Path):
        """Simple AND: X001 - X002 → out(Y001)."""
        A = Bool("A")
        B = Bool("B")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A, B):
                out(Y)

        mapping = TagMap({A: x[1], B: x[2], Y: y[1]}, include_system=False)
        csv_path = _export_csv(logic, mapping, tmp_path)

        raw_rungs = _parse_csv(csv_path)
        analyzed = _analyze_rungs(raw_rungs, subroutine=False)
        assert len(analyzed) == 1
        r = analyzed[0]
        assert _find_parallel(r.condition_tree) is None
        assert _leaf_labels(r.condition_tree) == ["X001", "X002"]
        assert [instruction.af_token for instruction in r.instructions] == ["out(Y001)"]

    def test_or_expansion(self, tmp_path: Path):
        """OR: Or(A, B) → out(Y)."""
        A = Bool("A")
        B = Bool("B")
        Y = Bool("Y")

        with Program() as logic:
            with rung(Or(A, B)):
                out(Y)

        mapping = TagMap({A: x[1], B: x[2], Y: y[1]}, include_system=False)
        csv_path = _export_csv(logic, mapping, tmp_path)

        raw_rungs = _parse_csv(csv_path)
        analyzed = _analyze_rungs(raw_rungs, subroutine=False)
        assert len(analyzed) == 1
        r = analyzed[0]
        par = _find_parallel(r.condition_tree)
        assert par is not None
        assert len(par.children) == 2

    def test_or_with_trailing_and(self, tmp_path: Path):
        """OR + AND: Or(A, B), Ready → out(Y)."""
        A = Bool("A")
        B = Bool("B")
        Ready = Bool("Ready")
        Y = Bool("Y")

        with Program() as logic:
            with rung(Or(A, B), Ready):
                out(Y)

        mapping = TagMap({A: x[1], B: x[2], Ready: c[1], Y: y[1]}, include_system=False)
        csv_path = _export_csv(logic, mapping, tmp_path)

        raw_rungs = _parse_csv(csv_path)
        analyzed = _analyze_rungs(raw_rungs, subroutine=False)
        assert len(analyzed) == 1
        r = analyzed[0]
        par = _find_parallel(r.condition_tree)
        assert par is not None
        assert len(par.children) == 2
        assert sorted(_leaf_labels(child) for child in par.children) == [["X001"], ["X002"]]
        assert set(_leaf_labels(r.condition_tree)) == {"X001", "X002", "C1"}

    def test_multiple_outputs(self, tmp_path: Path):
        """Multiple outputs: same conditions, different instructions."""
        A = Bool("A")
        Y1 = Bool("Y1")
        Y2 = Bool("Y2")

        with Program() as logic:
            with rung(A):
                out(Y1)
                latch(Y2)

        mapping = TagMap({A: x[1], Y1: y[1], Y2: y[2]}, include_system=False)
        csv_path = _export_csv(logic, mapping, tmp_path)

        raw_rungs = _parse_csv(csv_path)
        analyzed = _analyze_rungs(raw_rungs, subroutine=False)
        assert len(analyzed) == 1
        r = analyzed[0]
        assert _leaf_labels(r.condition_tree) == ["X001"]
        assert [instruction.af_token for instruction in r.instructions] == [
            "out(Y001)",
            "latch(Y002)",
        ]

    def test_pin_rows(self, tmp_path: Path):
        """Timer with .reset() pin."""
        Enable = Bool("Enable")
        Reset = Bool("Reset")

        with Program() as logic:
            with rung(Enable):
                on_delay(Tmr, preset=100, unit="Tms").reset(Reset)

        mapping = TagMap(
            {Enable: x[1], Reset: x[2], Tmr.Done: t[1], Tmr.Acc: td[1]},
            include_system=False,
        )
        csv_path = _export_csv(logic, mapping, tmp_path)

        raw_rungs = _parse_csv(csv_path)
        analyzed = _analyze_rungs(raw_rungs, subroutine=False)
        assert len(analyzed) == 1
        r = analyzed[0]
        assert len(r.instructions) == 1
        assert len(r.instructions[0].pins) == 1
        assert r.instructions[0].pins[0].name == "reset"

    def test_branch(self, tmp_path: Path):
        """Branch: shared condition + branch-specific conditions."""
        A = Bool("A")
        Mode = Bool("Mode")
        Y1 = Bool("Y1")
        Y2 = Bool("Y2")

        with Program() as logic:
            with rung(A):
                out(Y1)
                with branch(Mode):
                    out(Y2)

        mapping = TagMap(
            {A: x[1], Mode: x[2], Y1: y[1], Y2: y[2]},
            include_system=False,
        )
        csv_path = _export_csv(logic, mapping, tmp_path)

        raw_rungs = _parse_csv(csv_path)
        analyzed = _analyze_rungs(raw_rungs, subroutine=False)
        assert len(analyzed) == 1
        r = analyzed[0]
        assert len(r.instructions) == 2

    def test_comment(self, tmp_path: Path):
        """Comment on rung."""
        A = Bool("A")
        Y = Bool("Y")

        with Program() as logic:
            comment("Start motor")
            with rung(A):
                out(Y)

        mapping = TagMap({A: x[1], Y: y[1]}, include_system=False)
        csv_path = _export_csv(logic, mapping, tmp_path)

        raw_rungs = _parse_csv(csv_path)
        analyzed = _analyze_rungs(raw_rungs, subroutine=False)
        assert analyzed[0].comment == "Start motor"

    def test_multiline_comment(self, tmp_path: Path):
        """Multi-line comment."""
        A = Bool("A")
        Y = Bool("Y")

        with Program() as logic:
            comment("Line 1\nLine 2")
            with rung(A):
                out(Y)

        mapping = TagMap({A: x[1], Y: y[1]}, include_system=False)
        csv_path = _export_csv(logic, mapping, tmp_path)

        raw_rungs = _parse_csv(csv_path)
        analyzed = _analyze_rungs(raw_rungs, subroutine=False)
        assert analyzed[0].comment == "Line 1\nLine 2"


# ---------------------------------------------------------------------------
# Phase 2 graph-walk edge cases (synthetic grids)
# ---------------------------------------------------------------------------

# _CONDITION_COLS (31) + marker + AF = 33 cells per row.
_GRID_WIDTH = 33


def _make_row(marker: str, cells: dict[int, str], af: str = "") -> list[str]:
    """Build a 33-cell row from a sparse column map.

    *cells* maps 0-based condition-column index → value.
    Unmentioned columns are blank.
    """
    row = [""] * _GRID_WIDTH
    row[0] = marker
    row[-1] = af
    for col, val in cells.items():
        row[col + 1] = val  # +1 to skip marker
    return row


def _fill_dashes(cells: dict[int, str], start: int, end: int) -> dict[int, str]:
    """Fill condition columns [start, end) with '-' in *cells* (mutates)."""
    for col in range(start, end):
        cells.setdefault(col, "-")
    return cells


def _contact_row(marker: str, contact: str, af: str) -> list[str]:
    """Build a row with *contact* in column A and wires from it to the output *af*."""
    return _make_row(marker, _fill_dashes({0: contact}, 1, 31), af)


def _find_parallel(node):
    """Return the first ``Parallel`` node found in the tree, or ``None``."""
    from pyrung.click._topology import Parallel, Series

    if node is None:
        return None
    if isinstance(node, Parallel):
        return node
    if isinstance(node, Series):
        for child in node.children:
            result = _find_parallel(child)
            if result is not None:
                return result
    return None


def _collect_leaves(node) -> list:
    """Collect all ``Leaf`` nodes from an SP tree in order."""
    from pyrung.click._topology import Leaf, Parallel, Series

    if node is None:
        return []
    if isinstance(node, Leaf):
        return [node]
    if isinstance(node, (Series, Parallel)):
        leaves: list = []
        for child in node.children:
            leaves.extend(_collect_leaves(child))
        return leaves
    return []


def _leaf_labels(node) -> list[str]:
    """Collect all leaf labels from an SP tree in order."""
    return [leaf.label for leaf in _collect_leaves(node)]


def _eval_tree(node, values: dict[str, bool]) -> bool:
    """Evaluate an SP tree against a contact-value mapping."""
    from pyrung.click._topology import Leaf, Parallel, Series

    if node is None:
        return True
    if isinstance(node, Leaf):
        return values[node.label]
    if isinstance(node, Series):
        return all(_eval_tree(child, values) for child in node.children)
    if isinstance(node, Parallel):
        return any(_eval_tree(child, values) for child in node.children)
    raise TypeError(f"Unsupported SP node: {type(node)!r}")


def _is_reachable(start: str, sink: str, edges: list[tuple[str, str]]) -> bool:
    """Return whether *sink* is reachable through closed-contact conductivity."""
    stack = [start]
    seen: set[str] = set()
    adjacency: dict[str, list[str]] = {}
    for src, dst in edges:
        adjacency.setdefault(src, []).append(dst)
        adjacency.setdefault(dst, []).append(src)

    while stack:
        node = stack.pop()
        if node == sink:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(adjacency.get(node, ()))

    return False


def _wheatstone_expected(contacts: tuple[str, str, str, str, str], values: dict[str, bool]) -> bool:
    """Brute-force reachability for the canonical 5-edge bridge shape."""
    contact_edges = [
        ("source", "M1", contacts[0]),
        ("source", "M2", contacts[1]),
        ("M1", "sink", contacts[2]),
        ("M2", "sink", contacts[3]),
        ("M1", "M2", contacts[4]),
    ]
    active_edges = [(src, dst) for src, dst, label in contact_edges if values[label]]
    return _is_reachable("source", "sink", active_edges)


def _make_wheatstone_rows(
    contacts: tuple[str, str, str, str, str],
    *,
    offset: int = 0,
    af_token: str = "out(Y001)",
) -> list[list[str]]:
    """Build a Wheatstone bridge rung, optionally shifted right by *offset* columns."""
    if not 0 <= offset <= 27:
        raise ValueError(f"offset must keep the 4-column bridge in bounds, got {offset}")

    x001, x002, x003, x004, x005 = contacts

    top = {offset: x001, offset + 1: "T", offset + 2: x003, offset + 3: "T"}
    _fill_dashes(top, 0, offset)
    _fill_dashes(top, offset + 4, 31)

    middle = {offset + 1: x005, offset + 2: "|", offset + 3: "|"}

    bottom = {offset: x002, offset + 1: "-", offset + 2: x004}
    _fill_dashes(bottom, 0, offset)

    return [
        _make_row("R", top, af=af_token),
        _make_row("", middle),
        _make_row("", bottom),
    ]


@st.composite
def _wheatstone_grid(draw):
    """Generate renamed and shifted Wheatstone bridge grids."""
    contacts = tuple(
        draw(
            st.lists(
                st.integers(min_value=1, max_value=999).map(lambda n: f"X{n:03d}"),
                min_size=5,
                max_size=5,
                unique=True,
            )
        )
    )
    offset = draw(st.integers(min_value=0, max_value=27))
    return _make_wheatstone_rows(contacts, offset=offset), contacts, offset


class TestDroppedContactValidation:
    """A source contact wired to no output must not vanish silently.

    A second contact stacked in condition column 0 on a continuation row can
    resemble an OR branch while lacking the required tee/down wiring. Its right
    side then dangles, and the reachable-subgraph filter in ``_sp_reduce``
    prunes it. See the analyzer's dropped-contact detection.
    """

    @staticmethod
    def _dropped_or_rung():
        """R1 with X001 reaching out(Y001) and X002 dangling (no tee wiring)."""
        from pyrung.click.codegen.models import _RawRung

        row0 = _make_row("R", _fill_dashes({0: "X001"}, 1, 31), af="out(Y001)")
        row1 = _make_row("", {0: "X002"})  # no T on row0, no trailing wires: dangles
        return _RawRung(comment_lines=[], rows=[row0, row1])

    def test_dropped_contact_warns_by_default(self):
        from pyrung.click.codegen.analyzer import _analyze_rungs

        rung = self._dropped_or_rung()
        with pytest.warns(UserWarning, match="connects to no output"):
            analyzed = _analyze_rungs([rung], subroutine=False)

        # X001 survives; the dangling X002 is omitted from the logic.
        labels = _leaf_labels(analyzed[0].condition_tree)
        for instruction in analyzed[0].instructions:
            labels.extend(_leaf_labels(instruction.branch_tree))
        assert "X001" in labels
        assert "X002" not in labels

    def test_dropped_contact_raises_when_validate(self):
        from pyrung.click.codegen.analyzer import _analyze_rungs

        rung = self._dropped_or_rung()
        # The error reports the contact, so no warning comes before it.
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            with pytest.raises(ValueError, match="X002"):
                _analyze_rungs([rung], validate=True, subroutine=False)

    @pytest.mark.parametrize(
        ("subroutine", "source_name", "place"),
        [
            (False, None, "main, rung 2"),
            (True, 'Subroutine "Worker"', 'subroutine "Worker", rung 2'),
        ],
    )
    def test_dropped_contact_warning_names_program_and_rung(self, subroutine, source_name, place):
        from pyrung.click.codegen.analyzer import _analyze_rungs
        from pyrung.click.codegen.models import _RawRung

        first = _RawRung(
            comment_lines=[],
            rows=[_make_row("R", _fill_dashes({0: "X001"}, 1, 31), af="out(Y001)")],
        )
        with pytest.warns(UserWarning) as caught:
            _analyze_rungs(
                [first, self._dropped_or_rung()],
                subroutine=subroutine,
                source_name=source_name,
            )
        (message,) = [str(w.message) for w in caught]
        assert message.startswith(f"In {place}, contact 'X002' on row 2 connects to no output.")
        assert message.isascii()

    def test_wired_or_is_not_flagged(self):
        """A correctly tee-wired OR keeps both contacts and never warns/raises."""
        from pyrung.click.codegen.analyzer import _analyze_rungs
        from pyrung.click.codegen.models import _RawRung

        # Row 0 carries a T down-connector; row 1's contact wires up through it.
        row0 = _make_row("R", _fill_dashes({0: "X001", 1: "T"}, 2, 31), af="out(Y001)")
        row1 = _make_row("", {0: "X002"})
        rung = _RawRung(comment_lines=[], rows=[row0, row1])

        for validate in (False, True):
            with warnings.catch_warnings():
                warnings.simplefilter("error")  # any warning becomes a failure
                analyzed = _analyze_rungs([rung], validate=validate, subroutine=False)
            par = _find_parallel(analyzed[0].condition_tree)
            assert par is not None
            assert sorted(_leaf_labels(c) for c in par.children) == [["X001"], ["X002"]]

    def test_equal_labels_in_two_cells_stay_two_contacts(self):
        """Two C001 cells are two contacts (two reads), each kept on its own branch."""
        from pyrung.click.codegen.models import _RawRung

        row0 = _make_row(
            "R",
            _fill_dashes({0: "rise(X001)", 1: "T:C001"}, 2, 31),
            af="copy(0,DS001,oneshot=1)",
        )
        row1 = _make_row(
            "",
            _fill_dashes({1: "C001"}, 2, 31),
            af="reset(C010..C012)",
        )

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            analyzed = _analyze_rungs(
                [_RawRung(comment_lines=[], rows=[row0, row1])], validate=True, subroutine=False
            )

        assert _leaf_labels(analyzed[0].condition_tree) == ["rise(X001)"]
        assert [instruction.af_token for instruction in analyzed[0].instructions] == [
            "copy(0,DS001,oneshot=1)",
            "reset(C010..C012)",
        ]
        assert [_leaf_labels(i.branch_tree) for i in analyzed[0].instructions] == [
            ["C001"],
            ["C001"],
        ]

    @pytest.mark.parametrize("source_kind", ["bundle", "directory"])
    def test_subroutine_error_identifies_subroutine_and_one_indexed_rung(
        self, tmp_path: Path, source_kind: str
    ):
        """Public imports locate a malformed rung in either supported source form."""
        from pyrung.click.ladder.types import LadderBundle

        header = tuple(["marker", *[f"col_{i}" for i in range(31)], "AF"])
        main_rung = _make_row(
            "R",
            _fill_dashes({0: "X001"}, 1, 31),
            af='call("Worker")',
        )
        valid_sub_rung = _make_row(
            "R",
            _fill_dashes({0: "X002"}, 1, 31),
            af="out(Y001)",
        )
        dropped_row = _make_row(
            "R",
            _fill_dashes({0: "X003"}, 1, 31),
            af="out(Y002)",
        )
        dangling_row = _make_row("", {0: "X004"})
        bundle = LadderBundle(
            main_rows=(header, tuple(main_rung)),
            subroutine_rows=(
                (
                    "worker",
                    (
                        header,
                        tuple(valid_sub_rung),
                        tuple(dropped_row),
                        tuple(dangling_row),
                    ),
                ),
            ),
        )

        if source_kind == "directory":
            bundle.write(tmp_path)
            source = tmp_path
        else:
            source = bundle

        match = (
            r'^Subroutine "Worker", rung 2: The rung has contacts that connect to no '
            r"output: X004 \(row 2\)\."
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with pytest.raises(ValueError, match=match):
                ladder_to_pyrung(source)


class TestGapBeforeOutput:
    """A CLICK draws the wire up to every output, so the import adds no wire of its own."""

    _HEADER = tuple(["marker", *[f"col_{i}" for i in range(31)], "AF"])

    def _import(self, row: list[str], **kwargs) -> str:
        from pyrung.click.ladder.types import LadderBundle

        bundle = LadderBundle(main_rows=(self._HEADER, tuple(row)), subroutine_rows=())
        return ladder_to_pyrung(bundle, **kwargs)

    @pytest.mark.parametrize("validate", [True, False])
    def test_blank_cells_before_the_output_are_refused(self, validate: bool):
        row = _make_row("R", {0: "X001"}, af="out(Y001)")
        match = (
            r"^Main program, rung 1: Row 1 has blank cells before its output out\(Y001\)\. "
            r"No wire reaches the output\."
        )
        with pytest.raises(ValueError, match=match):
            self._import(row, validate=validate)

    def test_wires_up_to_the_output_are_accepted(self):
        code = self._import(_contact_row("R", "X001", "out(Y001)"))
        assert "with rung(X001):\n        out(Y001)" in code

    def test_a_gap_between_two_contacts_is_refused(self):
        row = _make_row("R", _fill_dashes({0: "X001", 2: "X002"}, 3, 31), af="out(Y001)")
        match = (
            r"^Main program, rung 1: The rung has contacts that connect to no output: "
            r"X001 \(row 1\), X002 \(row 1\)\."
        )
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with pytest.raises(ValueError, match=match):
                self._import(row)


class TestGraphWalkEdgeCases:
    """Synthetic grids exercising SP graph reduction from the Phase 2 spec."""

    def test_forced_bidirectional_or(self):
        """OR alternative on row 1 reaches AF via UP through T (forced bidi).

        Row 0: R | X001 | T | - ... - | out(Y001)
        Row 1:   | X002 | - |         |
        """
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        row0 = _make_row("R", _fill_dashes({0: "X001", 1: "T"}, 2, 31), af="out(Y001)")
        row1 = _make_row("", {0: "X002"})
        rung = _RawRung(comment_lines=[], rows=[row0, row1])

        result = _analyze_single_rung(rung)
        par = _find_parallel(result.condition_tree)
        assert par is not None
        assert len(par.children) == 2
        assert sorted(_leaf_labels(child) for child in par.children) == [["X001"], ["X002"]]
        assert [instruction.af_token for instruction in result.instructions] == ["out(Y001)"]

    def test_up_right_diagonal(self):
        """Cell connects UP-RIGHT to a T when the bridge cell is blank (gap).

        Row 0:   |      | T | - ... - | out(Y001)
        Row 1:   | X001 |   |         |

        X001 at (1,0) has blank to its right at (1,1).  T at (0,1) has
        'down', so the diagonal UP-RIGHT rule fires: X001 → T → AF.
        """
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        row0 = _make_row("R", _fill_dashes({1: "T"}, 2, 31), af="out(Y001)")
        row1 = _make_row("", {0: "X001"})
        rung = _RawRung(comment_lines=[], rows=[row0, row1])

        result = _analyze_single_rung(rung)
        assert _leaf_labels(result.condition_tree) == ["X001"]
        assert [instruction.af_token for instruction in result.instructions] == ["out(Y001)"]

    def test_bridge_connects_branch(self):
        """T forces bidirectional down to a '-' bridge, connecting a second AF.

        Row 0: R | X001 | T | - ... - | out(Y001)
        Row 1:   |      | - | - ... - | out(Y002)
                          ^bridge at (1,1) — T forces connection

        Single root (X001).  T forks: right→Y001, down→bridge→Y002.
        """
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        r0 = _make_row("R", _fill_dashes({0: "X001", 1: "T"}, 2, 31), af="out(Y001)")
        r1 = _make_row("", _fill_dashes({1: "-"}, 2, 31), af="out(Y002)")
        result = _analyze_single_rung(_RawRung(comment_lines=[], rows=[r0, r1]))

        assert _leaf_labels(result.condition_tree) == ["X001"]
        assert [instruction.af_token for instruction in result.instructions] == [
            "out(Y001)",
            "out(Y002)",
        ]

    def test_three_way_or(self):
        """Three OR alternatives: X001, X002, X003 all reach the same AF.

        Row 0: R | X001 | T | - ... - | out(Y001)
        Row 1:   | X002 | T |         |
        Row 2:   | X003 | - |         |
        """
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        row0 = _make_row("R", _fill_dashes({0: "X001", 1: "T"}, 2, 31), af="out(Y001)")
        row1 = _make_row("", {0: "X002", 1: "|"})
        row2 = _make_row("", {0: "X003"})
        rung = _RawRung(comment_lines=[], rows=[row0, row1, row2])

        result = _analyze_single_rung(rung)
        par = _find_parallel(result.condition_tree)
        assert par is not None
        assert len(par.children) == 3
        assert sorted(_leaf_labels(child) for child in par.children) == [
            ["X001"],
            ["X002"],
            ["X003"],
        ]

    def test_nested_t_cascade(self):
        """Nested T cascade: T at (0,1) forks, T at (1,1) forks again.

        Row 0: R | btn | T | -   ... - | out(L1)
        Row 1:   |     | T | auto ... - | out(L2)
        Row 2:   |     | - | -   ... - | out(L3)

        Expected: shared=[btn], three instructions in scan order (right-first).
        """
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        row0 = _make_row("R", _fill_dashes({0: "btn", 1: "T"}, 2, 31), af="out(L1)")
        row1 = _make_row("", _fill_dashes({1: "T", 2: "auto"}, 3, 31), af="out(L2)")
        row2 = _make_row("", _fill_dashes({1: "-"}, 2, 31), af="out(L3)")
        rung = _RawRung(comment_lines=[], rows=[row0, row1, row2])

        result = _analyze_single_rung(rung)
        assert _find_parallel(result.condition_tree) is None
        assert _leaf_labels(result.condition_tree) == ["btn"]
        assert [instruction.af_token for instruction in result.instructions] == [
            "out(L1)",
            "out(L2)",
            "out(L3)",
        ]

        # The instruction for L2 has a branch-local condition containing "auto"
        l2_instr = next(i for i in result.instructions if i.af_token == "out(L2)")
        assert l2_instr.branch_tree is not None
        assert _leaf_labels(l2_instr.branch_tree) == ["auto"]

        # L1 and L3 have no branch-local conditions
        l1_instr = next(i for i in result.instructions if i.af_token == "out(L1)")
        l3_instr = next(i for i in result.instructions if i.af_token == "out(L3)")
        assert l1_instr.branch_tree is None
        assert l3_instr.branch_tree is None

    def test_unconditional_rung(self):
        """rung with no conditions — all dashes to AF."""
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        row = _make_row("R", _fill_dashes({}, 0, 31), af="out(Y001)")
        rung = _RawRung(comment_lines=[], rows=[row])

        result = _analyze_single_rung(rung)
        assert result.condition_tree is None
        assert [instruction.af_token for instruction in result.instructions] == ["out(Y001)"]

    def test_af_only_rows_share_an_implicit_source(self):
        """AF-only rows stay on the graph path and preserve all outputs."""
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        rows = [
            _make_row("R", {}, af="out(Y001)"),
            _make_row("", {}, af="out(Y002)"),
        ]
        rung = _RawRung(comment_lines=[], rows=rows)

        result = _analyze_single_rung(rung)
        assert result.condition_tree is None
        assert [instr.af_token for instr in result.instructions] == ["out(Y001)", "out(Y002)"]
        assert all(instr.branch_tree is None for instr in result.instructions)

    def test_or_with_three_trailing_and(self):
        """OR alternatives followed by multiple shared trailing AND conditions.

        Row 0: R | X001 | T | C1 | C2 | - ... | out(Y001)
        Row 1:   | X002 | - |    |    |       |
        """
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        row0 = _make_row(
            "R", _fill_dashes({0: "X001", 1: "T", 2: "C1", 3: "C2"}, 4, 31), af="out(Y001)"
        )
        row1 = _make_row("", {0: "X002"})
        rung = _RawRung(comment_lines=[], rows=[row0, row1])

        result = _analyze_single_rung(rung)
        par = _find_parallel(result.condition_tree)
        assert par is not None
        assert len(par.children) == 2
        assert sorted(_leaf_labels(child) for child in par.children) == [["X001"], ["X002"]]
        assert set(_leaf_labels(result.condition_tree)) == {"X001", "X002", "C1", "C2"}

    def test_pin_attached_to_correct_instruction(self):
        """Pin row attaches to its nearest preceding instruction.

        Real encoder layout for branch + timer w/ pin:
        Row 0: R | X001 | T | - ... | out(Y001)
        Row 1:   |      | - | - ... | on_delay(T1)
        Row 2:   | X002 | - | - ... | .reset()

        Pin (.reset at row 2) attaches to on_delay (row 1), not out (row 0).
        """
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        row0 = _make_row("R", _fill_dashes({0: "X001", 1: "T"}, 2, 31), af="out(Y001)")
        row1 = _make_row("", _fill_dashes({1: "-"}, 2, 31), af="on_delay(T1)")
        row2 = _make_row("", _fill_dashes({0: "X002"}, 1, 31), af=".reset()")
        rung = _RawRung(comment_lines=[], rows=[row0, row1, row2])

        result = _analyze_single_rung(rung)
        assert _leaf_labels(result.condition_tree) == ["X001"]
        assert [instruction.af_token for instruction in result.instructions] == [
            "out(Y001)",
            "on_delay(T1)",
        ]
        assert result.instructions[0].pins == []
        assert len(result.instructions[1].pins) == 1
        assert result.instructions[1].pins[0].name == "reset"
        assert result.instructions[1].pins[0].conditions == ["X002"]

    def test_pin_row_after_padding_row_attaches(self):
        """A padding row between an instruction and its pin is allowed (CLICK draws it)."""
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        row0 = _make_row("R", _fill_dashes({0: "X001"}, 1, 31), af="on_delay(T1)")
        row1 = _make_row("", {})
        row2 = _make_row("", _fill_dashes({0: "X002"}, 1, 31), af=".reset()")
        rung = _RawRung(comment_lines=[], rows=[row0, row1, row2])

        result = _analyze_single_rung(rung)
        assert [pin.name for pin in result.instructions[0].pins] == ["reset"]
        assert result.instructions[0].pins[0].conditions == ["X002"]

    def test_pin_row_without_instruction_rejected(self):
        """A pin label with no instruction row above it cannot be attributed."""
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        row0 = _make_row("R", _fill_dashes({0: "X002"}, 1, 31), af=".reset()")
        row1 = _make_row("", _fill_dashes({0: "X001"}, 1, 31), af="on_delay(T1)")
        rung = _RawRung(comment_lines=[], rows=[row0, row1])

        with pytest.raises(ValueError, match="no instruction row above it"):
            _analyze_single_rung(rung)

    def test_noncanonical_left_edge_not_col0(self):
        """Non-canonical grid: first content starts at column 1, not column 0.

        Row 0: R |   | X001 | - ... | out(Y001)

        Fallback root finding should locate X001 at col 1.
        """
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        row = _make_row("R", _fill_dashes({1: "X001"}, 2, 31), af="out(Y001)")
        rung = _RawRung(comment_lines=[], rows=[row])

        result = _analyze_single_rung(rung)
        assert _leaf_labels(result.condition_tree) == ["X001"]
        assert [instruction.af_token for instruction in result.instructions] == ["out(Y001)"]

    def test_adjacency_table_content_default(self):
        """Content tokens (contacts, comparisons) default to left/right exits.

        Ensures tokens like 'DS1==5' are traversed the same as '-'.
        """
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        row = _make_row("R", _fill_dashes({0: "X001", 1: "DS1==5"}, 2, 31), af="out(Y001)")
        rung = _RawRung(comment_lines=[], rows=[row])

        result = _analyze_single_rung(rung)
        assert _leaf_labels(result.condition_tree) == ["X001", "DS1==5"]
        assert [instruction.af_token for instruction in result.instructions] == ["out(Y001)"]

    def test_warns_when_imported_topology_bypasses_a_contact(self):
        """Collapsed contact cells should warn instead of disappearing silently."""
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        rows = [
            _make_row(
                "R",
                _fill_dashes({0: "C1204", 1: "rise(C4)", 2: "T:DD2==DS353", 3: "T"}, 4, 31),
                af="copy(DS362,DS3,oneshot=1)",
            ),
            _make_row("", _fill_dashes({2: "T", 3: "T"}, 4, 31)),
            _make_row("", _fill_dashes({2: "|"}, 3, 31), af="copy(1,DS4,oneshot=1)"),
            _make_row("", _fill_dashes({2: "T"}, 3, 31)),
            _make_row("", _fill_dashes({2: "T:~C1263"}, 3, 31), af="latch(C1614)"),
            _make_row("", _fill_dashes({2: "T:~C1262"}, 3, 31), af="latch(C1615)"),
            _make_row("", _fill_dashes({2: "~C1264"}, 3, 31), af="latch(C1616)"),
        ]
        rung = _RawRung(comment_lines=[], rows=rows)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = _analyze_single_rung(rung)

        assert [str(item.message) for item in caught] == [
            "In the imported ladder, a wire runs around contact 'DD2==DS353', so the "
            "contact has no effect. The generated code leaves the contact out."
        ]
        labels = set(_leaf_labels(result.condition_tree))
        for instruction in result.instructions:
            labels.update(_leaf_labels(instruction.branch_tree))
        assert "DD2==DS353" not in labels

    def test_another_case_t_fork_down_through_contact(self):
        """T fork down through contact reaches second AF without reverse leakage."""
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        rows = [
            _make_row("R", _fill_dashes({0: "X001", 1: "T"}, 2, 31), af="out(Y001)"),
            _make_row("", {1: "X003", 2: "|"}),
            _make_row("", _fill_dashes({0: "X002"}, 1, 31), af="out(Y002)"),
        ]
        rung = _RawRung(comment_lines=[], rows=rows)
        result = _analyze_single_rung(rung)

        assert result.condition_tree is None
        assert [instruction.af_token for instruction in result.instructions] == [
            "out(Y001)",
            "out(Y002)",
        ]
        assert [_leaf_labels(instruction.branch_tree) for instruction in result.instructions] == [
            ["X001"],
            ["X001", "X003", "X002"],
        ]

    def test_or_with_all_offs_t_prefix_rows_above_output(self):
        """T:-prefixed stacked OR rows above output row remain reachable."""
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        rows = [
            _make_row("R", {1: "T:X006", 2: "X007", 3: "|"}),
            _make_row("", {1: "T:X004", 2: "X005", 3: "|"}),
            _make_row("", _fill_dashes({0: "X001", 1: "X002", 2: "X003"}, 3, 31), af="out(Y001)"),
        ]
        rung = _RawRung(comment_lines=[], rows=rows)
        result = _analyze_single_rung(rung)

        assert [instruction.af_token for instruction in result.instructions] == ["out(Y001)"]
        assert set(_leaf_labels(result.condition_tree)) == {
            "X001",
            "X002",
            "X003",
            "X004",
            "X005",
            "X006",
            "X007",
        }
        par = _find_parallel(result.condition_tree)
        assert par is not None

    def test_crazy_mid_grid_vertical_or_stack(self):
        """Mid-grid vertical stack yields unconditional and OR-branch outputs."""
        from pyrung.click.codegen.analyzer import _analyze_single_rung
        from pyrung.click.codegen.models import _RawRung

        rows = [
            _make_row("R", {}),
            _make_row("", _fill_dashes({}, 0, 31), af="out(Y001)"),
            _make_row("", {}),
            _make_row("", {2: "T", 3: "X010", 4: "T"}),
            _make_row("", {4: "|"}),
            _make_row("", _fill_dashes({4: "T:X001"}, 5, 31), af="out(Y002)"),
            _make_row("", _fill_dashes({4: "T:X002"}, 5, 31), af="out(Y002)"),
            _make_row("", _fill_dashes({4: "X003", 5: "X004"}, 6, 31), af="out(Y002)"),
        ]
        rung = _RawRung(comment_lines=[], rows=rows)
        # This degenerate grid leaves its mid-grid contacts wired to no output,
        # so they are dropped and every output becomes unconditional. The drops
        # are the documented outcome, so assert the warning rather than ignore it.
        with pytest.warns(UserWarning, match="connects to no output"):
            result = _analyze_single_rung(rung)

        assert result.condition_tree is None
        assert [instruction.af_token for instruction in result.instructions] == [
            "out(Y001)",
            "out(Y002)",
            "out(Y002)",
            "out(Y002)",
        ]

    def test_bridge_reduction_is_stable_across_edge_order(self):
        """Bridge-topology fallback should choose the same expansion edge each time."""
        from pyrung.click._topology import Leaf, Parallel
        from pyrung.click.codegen.analyzer import _Edge, _sp_reduce, _trees_equal

        s, u, v, t = 0, 1, 2, 3
        edges = [
            _Edge(s, u, Leaf("A"), 0, 0),
            _Edge(s, v, Leaf("B"), 1, 0),
            _Edge(u, t, Leaf("C"), 0, 1),
            _Edge(v, t, Leaf("D"), 1, 1),
            _Edge(u, v, Leaf("E"), 0, 2),
        ]

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree_a = _sp_reduce(s, t, edges)
            tree_b = _sp_reduce(s, t, [edges[4], *edges[:4]])

        assert tree_a is not None
        assert tree_b is not None
        assert _trees_equal(tree_a, tree_b)
        assert isinstance(tree_a, Parallel)
        assert {label for label in _leaf_labels(tree_a)} == {"A", "B", "C", "D", "E"}


class TestShannonBridgeCoverage:
    def test_wheatstone_bridge_csv(self):
        """The real Wheatstone fixture triggers Shannon expansion and preserves all contacts."""
        raw_rungs = _parse_csv(_WHEATSTONE_FIXTURE)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            analyzed = _analyze_rungs(raw_rungs, subroutine=False)

        assert len(analyzed) == 1
        assert [str(item.message) for item in caught] == [
            "The rung has a bridge, a contact that joins two parallel branches. The "
            "generated code rewrites the rung as branches with the same logic. Some "
            "contacts may appear more than once."
        ]

        result = analyzed[0]
        assert [instruction.af_token for instruction in result.instructions] == ["out(Y001)"]

        tree = result.condition_tree
        assert tree is not None
        assert {leaf.label for leaf in _collect_leaves(tree)} == set(_WHEATSTONE_CONTACTS)

    def test_wheatstone_bridge_truth_table(self):
        """The Shannon-expanded tree matches brute-force reachability for all 2^5 inputs."""
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = _analyze_rungs(_parse_csv(_WHEATSTONE_FIXTURE), subroutine=False)[
                0
            ].condition_tree

        assert tree is not None

        for bits in product([False, True], repeat=5):
            values = dict(zip(_WHEATSTONE_CONTACTS, bits, strict=True))
            expected = _wheatstone_expected(_WHEATSTONE_CONTACTS, values)
            actual = _eval_tree(tree, values)
            assert actual == expected, f"Mismatch for {values}"

    @pytest.mark.hypothesis
    @settings(max_examples=40, deadline=None)
    @given(_wheatstone_grid())
    def test_wheatstone_bridge_variants_round_trip(self, grid):
        """Renamed and shifted bridge variants still trigger Shannon and stay stable."""
        from pyrung.click.codegen.analyzer import (
            _analyze_single_rung,
            _grid_to_graph,
            _sp_reduce,
            _trees_equal,
        )
        from pyrung.click.codegen.models import _RawRung

        rows, contacts, offset = grid
        rung = _RawRung(comment_lines=[], rows=rows)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = _analyze_single_rung(rung)

        assert [str(item.message) for item in caught] == [
            "The rung has a bridge, a contact that joins two parallel branches. The "
            "generated code rewrites the rung as branches with the same logic. Some "
            "contacts may appear more than once."
        ]

        tree = result.condition_tree
        assert tree is not None
        assert {leaf.label for leaf in _collect_leaves(tree)} == set(contacts)

        for bits in product([False, True], repeat=5):
            values = dict(zip(contacts, bits, strict=True))
            expected = _wheatstone_expected(contacts, values)
            actual = _eval_tree(tree, values)
            assert actual == expected, f"offset={offset}, values={values}"

        source, sinks, edges, _ = _grid_to_graph(rows, set())
        assert source is not None
        assert len(sinks) == 1
        sink, _, _ = sinks[0]

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree_a = _sp_reduce(source, sink, edges)
            tree_b = _sp_reduce(source, sink, list(reversed(edges)))

        assert tree_a is not None
        assert tree_b is not None
        assert _trees_equal(tree_a, tree_b)


# ---------------------------------------------------------------------------
# Phase 3: Operand inference tests
# ---------------------------------------------------------------------------


class TestOperandInference:
    def test_all_prefix_types(self, tmp_path: Path):
        """Verify correct tag types inferred from all operand prefixes."""
        from pyrung.click.codegen.utils import _parse_operand_prefix

        cases = [
            ("X001", "Bool", "x", 1),
            ("Y001", "Bool", "y", 1),
            ("C1", "Bool", "c", 1),
            ("DS1", "Int", "ds", 1),
            ("DD1", "Dint", "dd", 1),
            ("DH1", "Word", "dh", 1),
            ("DF1", "Real", "df", 1),
            ("T1", "Bool", "t", 1),
            ("TD1", "Int", "td", 1),
            ("CT1", "Bool", "ct", 1),
            ("CTD1", "Dint", "ctd", 1),
            ("SC1", "Bool", "sc", 1),
            ("SD1", "Int", "sd", 1),
            ("TXT1", "Char", "txt", 1),
        ]
        for operand, expected_type, expected_block, expected_idx in cases:
            result = _parse_operand_prefix(operand)
            assert result is not None, f"Failed to parse {operand}"
            _, tag_type, block_var, idx = result
            assert tag_type == expected_type, f"{operand}: expected {expected_type}, got {tag_type}"
            assert block_var == expected_block, (
                f"{operand}: expected {expected_block}, got {block_var}"
            )
            assert idx == expected_idx, f"{operand}: expected {expected_idx}, got {idx}"

    def test_longer_prefix_wins(self):
        """CTD matches before CT, TD matches before T."""
        from pyrung.click.codegen.utils import _parse_operand_prefix

        result = _parse_operand_prefix("CTD1")
        assert result is not None
        _, tag_type, block_var, _ = result
        assert block_var == "ctd"
        assert tag_type == "Dint"

        result = _parse_operand_prefix("TD1")
        assert result is not None
        _, tag_type, block_var, _ = result
        assert block_var == "td"
        assert tag_type == "Int"


# ---------------------------------------------------------------------------
# AF argument parsing
# ---------------------------------------------------------------------------


class TestAfArgParsing:
    def test_simple_args(self):
        args, kwargs = _parse_af_args("Y001")
        assert args == ["Y001"]
        assert kwargs == []

    def test_kwargs(self):
        args, kwargs = _parse_af_args("T1,TD1,preset=100,unit=Tms")
        assert args == ["T1", "TD1"]
        assert kwargs == [("preset", "100"), ("unit", "Tms")]

    def test_nested_brackets(self):
        args, kwargs = _parse_af_args("outputs=[C1,C2],events=[X001,X002]")
        assert kwargs == [("outputs", "[C1,C2]"), ("events", "[X001,X002]")]

    def test_comparison_not_kwarg(self):
        """DS1==5 should not be split as kwarg."""
        args, kwargs = _parse_af_args("DS1==5")
        assert args == ["DS1==5"]
        assert kwargs == []


# ---------------------------------------------------------------------------
# Round-trip golden tests
# ---------------------------------------------------------------------------


class TestRoundTrip:
    def test_simple_contact_coil(self):
        """Simple: X001 → out(Y001)."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
            """,
            """
            with rung(X001):
                out(Y001)
            """,
        )

    def test_and_chain(self):
        """AND chain: X001, X002 → out(Y001)."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1, X2):
                    out(Y1)
            """,
            """
            with rung(X001, X002):
                out(Y001)
            """,
        )

    def test_negated_contact(self):
        """NC contact: ~X001 → out(Y001)."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(~X1):
                    out(Y1)
            """,
            """
            with rung(~X001):
                out(Y001)
            """,
        )

    def test_rise_fall(self):
        """Edge contacts: rise(X001), fall(X002)."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(rise(X1)):
                    out(Y1)
                with rung(fall(X2)):
                    out(Y2)
            """,
            """
            with rung(rise(X001)):
                out(Y001)

            with rung(fall(X002)):
                out(Y002)
            """,
        )

    def test_or_expansion(self):
        """OR: Or(A, B) → out(Y)."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(Or(X1, X2)):
                    out(Y1)
            """,
            """
            with rung(Or(X001, X002)):
                out(Y001)
            """,
        )

    def test_or_with_trailing_and(self):
        """OR + trailing AND."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(Or(X1, X2), C1):
                    out(Y1)
            """,
            """
            with rung(Or(X001, X002), C1):
                out(Y001)
            """,
        )

    def test_three_way_or(self):
        """3-branch OR."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(Or(X1, X2, C1)):
                    out(Y1)
            """,
            """
            with rung(Or(X001, X002, C1)):
                out(Y001)
            """,
        )

    def test_two_way_comparison_or(self):
        """2-way comparison OR emits as Or(...)."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(Or(DS1 == 1, DS1 == 2)):
                    out(Y1)
            """,
            """
            with rung(Or(DS1 == 1, DS1 == 2)):
                out(Y001)
            """,
        )

    def test_mid_rung_or(self):
        """OR after AND exercises T: prefix on mid-rung contacts."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1, Or(X2, C1)):
                    out(Y1)
            """,
            """
            with rung(X001, Or(X002, C1)):
                out(Y001)
            """,
        )

    def test_two_series_ors(self):
        """Two sequential ORs: first at col 0 (bare), second mid-rung (T: prefix)."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(Or(X1, X2), Or(C1, C2)):
                    out(Y1)
            """,
            """
            with rung(Or(X001, X002), Or(C1, C2)):
                out(Y001)
            """,
        )

    def test_multiple_outputs(self):
        """Multiple outputs from same conditions."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                    latch(Y2)
                    reset(Y3)
            """,
            """
            with rung(X001):
                out(Y001)
                latch(Y002)
                reset(Y003)
            """,
        )

    def test_comment(self):
        """rung with single-line comment."""
        _assert_codegen_program_body(
            """
            comment("Start motor")
            with rung(X1):
                out(Y1)
            """,
            """
            comment('Start motor')
            with rung(X001):
                out(Y001)
            """,
        )

    def test_multiline_comment(self):
        """rung with multi-line comment."""
        _assert_codegen_program_body(
            """
            comment("Line 1\\nLine 2")
            with rung(X1):
                out(Y1)
            """,
            '''
            comment("""\\
                Line 1
                Line 2""")
            with rung(X001):
                out(Y001)
            ''',
        )

    def test_multiline_comment_with_triple_quotes(self):
        """Multi-line comment containing triple-double-quotes must not break syntax."""
        source = '''
        comment('First line contains """\\nSecond line')
        with rung(X1):
            out(Y1)
        '''
        logic, mapping = build_program(source)

        code = ladder_to_pyrung(pyrung_to_ladder(logic, mapping))
        namespace: dict = {}
        exec_with_source(code, namespace)

        assert "comment('''" in code
        assert namespace["logic"].rungs[0].comment == 'First line contains """\nSecond line'

    def test_multiline_comment_ending_in_double_quote_compiles(self):
        """A trailing quote must not combine with the triple-quote delimiter."""
        source = """
        comment('First line\\nSecond line ends with "')
        with rung(X1):
            out(Y1)
        """
        logic, mapping = build_program(source)

        code = ladder_to_pyrung(pyrung_to_ladder(logic, mapping))
        namespace: dict = {}
        exec_with_source(code, namespace)

        assert "comment('''" in code
        assert namespace["logic"].rungs[0].comment == 'First line\nSecond line ends with "'

    def test_multiline_comment_uses_repr_when_no_triple_delimiter_is_safe(self):
        """Both delimiters plus a backslash take the universal repr fallback."""
        from pyrung.click.codegen.emitter import _emit_comment

        text = 'Contains """ and ' + "'''" + " delimiters\nContains \\ separator"
        lines: list[str] = []
        _emit_comment(lines, text, 0)
        generated = "\n".join(lines)
        captured: list[str] = []

        exec_with_source(generated, {"comment": captured.append})

        assert generated.startswith("comment(\n")
        assert captured == [text]

    def test_comparison_condition(self):
        """Comparison: DS1 == 5 → out(Y001)."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(DS1 == 5):
                    out(Y1)
            """,
            """
            with rung(DS1 == 5):
                out(Y001)
            """,
        )

    def test_timer_with_reset(self):
        """Timer with .reset() pin."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    on_delay(Tmr, preset=100, unit="Tms").reset(X2)
            """,
            """
            with rung(X001):
                on_delay(T1, 100).reset(X002)
            """,
        )

    def test_timer_non_default_unit_uses_friendly_positional_args(self):
        """Non-default timer units emit friendly positional syntax."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    on_delay(Tmr, preset=5, unit="Ts")
            """,
            """
            with rung(X001):
                on_delay(T1, 5, "sec")
            """,
        )

    def test_counter_with_pins(self):
        """Counter with .down() and .reset() pins."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    count_up(Ctr, preset=10).down(X2).reset(X3)
            """,
            """
            with rung(X001):
                count_up(CT1, 10).down(X002).reset(X003)
            """,
        )

    def test_copy(self):
        """Copy instruction."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    copy(DS1, DS2)
            """,
            """
            with rung(X001):
                copy(DS1, DS2)
            """,
        )

    def test_branch(self):
        """Branch with conditions."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                    with branch(X2):
                        out(Y2)
            """,
            """
            with rung(X001):
                out(Y001)
                with branch(X002):
                    out(Y002)
            """,
        )

    def test_branch_local_or(self):
        """branch(Or(...)) survives round-trip and stays branch-local."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                    with branch(Or(X2, X3)):
                        out(Y2)
            """,
            """
            with rung(X001):
                out(Y001)
                with branch(Or(X002, X003)):
                    out(Y002)
            """,
        )

    def test_branch_local_or_with_series_suffix_and_sibling_outputs(self):
        """Local branch OR with siblings before/after the branch stays row-identical."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                    with branch(Or(X2, X3), X4):
                        out(Y2)
                    out(Y3)
            """,
            """
            with rung(X001):
                out(Y001)
                with branch(Or(X002, X003), X004):
                    out(Y002)
                out(Y003)
            """,
        )

    def test_branch_series_then_local_or_followed_by_sibling_output(self):
        """A branch block can end on a lower OR leg and still resume the parent rung correctly."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    with branch(X2, Or(X3, X4)):
                        out(Y1)
                    out(Y2)
            """,
            """
            with rung(X001):
                with branch(X002, Or(X003, X004)):
                    out(Y001)
                out(Y002)
            """,
        )

    def test_branch_series_then_three_way_local_or_followed_by_sibling_output(self):
        """Three-way branch-local OR keeps the parent continuation visible on intermediate rows."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    with branch(X2, Or(X3, X4, X5)):
                        out(Y1)
                    out(Y2)
            """,
            """
            with rung(X001):
                with branch(X002, Or(X003, X004, X005)):
                    out(Y001)
                out(Y002)
            """,
        )

    def test_nested_branch(self):
        """Nested branch blocks export/import as equivalent row-identical topology."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    with branch(X2):
                        out(Y1)
                        with branch(X3):
                            out(Y2)
            """,
            """
            with rung(X001, X002):
                out(Y001)
                with branch(X003):
                    out(Y002)
            """,
        )

    def test_branch_2_deep(self):
        """2-deep nesting emits flat branch(B, C)."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                    with branch(X2, C1):
                        out(Y2)
            """,
            """
            with rung(X001):
                out(Y001)
                with branch(X002, C1):
                    out(Y002)
            """,
        )

    def test_branch_3_deep(self):
        """3-deep nesting emits flat branch(B, C, D)."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                    with branch(X2, C1, C2):
                        out(Y2)
            """,
            """
            with rung(X001):
                out(Y001)
                with branch(X002, C1, C2):
                    out(Y002)
            """,
        )

    def test_branch_interleaved_across_depths(self):
        """Multiple branches at same level with different depths."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                    with branch(X2):
                        out(Y2)
                    with branch(C1):
                        out(Y3)
            """,
            """
            with rung(X001):
                out(Y001)
                with branch(X002):
                    out(Y002)
                with branch(C1):
                    out(Y003)
            """,
        )

    def test_forloop(self):
        """For/next loop."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    with forloop(3, oneshot=True):
                        out(Y1)
            """,
            """
            with rung(X001):
                with forloop(3, oneshot=True):
                    out(Y001)
            """,
        )

    def test_immediate_contact(self):
        """Immediate contact."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(immediate(X1)):
                    out(Y1)
            """,
            """
            with rung(immediate(X001)):
                out(Y001)
            """,
        )

    def test_immediate_coil(self):
        """Immediate coil (immediate only in AF, not conditions)."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    out(immediate(Y1))
            """,
            """
            with rung(X001):
                out(immediate(Y001))
            """,
        )

    def test_calc(self):
        """Math instruction."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    math(DS1 + DS2, DS3)
            """,
            """
            with rung(X001):
                math(DS1 + DS2, DS3)
            """,
        )

    def test_calc_decimal_operators(self):
        """Math with power, modulo, and math functions (decimal-mode) round-trips."""
        _assert_codegen_body(
            """
            from pyrung.core.expression import sqrt
            with rung(X1):
                math(DS1**2, DS3)
            with rung(X1):
                math(DS1 % DS2, DS3)
            with rung(X1):
                math(sqrt(DS1), DS3)
            """,
            """
            with rung(X001):
                math(DS1**2, DS3)

            with rung(X001):
                math(DS1 % DS2, DS3)

            with rung(X001):
                math(sqrt(DS1), DS3)
            """,
        )

    def test_calc_hex_shift_operators(self):
        """Math with LSH/RSH (hex-mode) round-trips."""
        _assert_codegen_body(
            """
            from pyrung.core.expression import lsh
            with rung(X1):
                math(DH1 << 3, DH3)
            with rung(X1):
                math(lsh(DH1, 4), DH3)
            """,
            """
            with rung(X001):
                math(lsh(DH1, 0x3), DH3)

            with rung(X001):
                math(lsh(DH1, 0x4), DH3)
            """,
        )

    def test_calc_bitwise_codegen(self):
        """Math with AND/OR/XOR round-trips through Click-native operators."""
        _assert_codegen_body(
            """
            with rung(X1):
                math(DH1 & DH2, DH3)
            with rung(X1):
                math(DH1 | DH2, DH3)
            with rung(X1):
                math(DH1 ^ DH2, DH3)
            """,
            """
            with rung(X001):
                math(DH1 & DH2, DH3)

            with rung(X001):
                math(DH1 | DH2, DH3)

            with rung(X001):
                math(DH1 ^ DH2, DH3)
            """,
        )

    def test_click_hex_literal_in_comparison(self, tmp_path: Path):
        """Click hex literal ``0000h`` in a condition becomes ``0x0000`` in Python."""
        csv_path = tmp_path / "test.csv"
        header = [
            "marker",
            *[chr(ord("A") + i) for i in range(26)],
            *[f"A{chr(ord('A') + i)}" for i in range(5)],
            "AF",
        ]
        rows = [
            header,
            ["R", "DH001==0000h", *["-"] * 30, "out(C001)"],
            ["R", "DH001==FFFFh", *["-"] * 30, "out(C002)"],
        ]
        with csv_path.open("w", newline="") as f:
            csv.writer(f).writerows(rows)

        code = ladder_to_pyrung(csv_path)
        assert _strip_codegen_program_body(code) == normalize_pyrung(
            textwrap.dedent(
                """
                with rung(DH001 == 0x0000):
                    out(C001)

                with rung(DH001 == 0xFFFF):
                    out(C002)
                """
            )
        )

        # Generated code must be valid Python
        ns: dict = {}
        exec_with_source(code, ns)

    def test_click_hex_literal_in_calc(self, tmp_path: Path):
        """Click hex literal in a Math expression becomes ``0x`` in Python."""
        csv_path = tmp_path / "test.csv"
        header = [
            "marker",
            *[chr(ord("A") + i) for i in range(26)],
            *[f"A{chr(ord('A') + i)}" for i in range(5)],
            "AF",
        ]
        rows = [
            header,
            ["R", "-", *["-"] * 30, "math(DH001 AND 00FFh,DH002)"],
            ["R", "-", *["-"] * 30, "math(DH001 AND FFFFh,DH003)"],
        ]
        with csv_path.open("w", newline="") as f:
            csv.writer(f).writerows(rows)

        code = ladder_to_pyrung(csv_path)
        assert _strip_codegen_program_body(code) == normalize_pyrung(
            textwrap.dedent(
                """
                with rung():
                    math(DH001 & 0x00FF, DH002)

                with rung():
                    math(DH001 & 0xFFFF, DH003)
                """
            )
        )

        ns: dict = {}
        exec_with_source(code, ns)

    def test_pointer_indirect_addressing(self, tmp_path: Path):
        """Click pointer syntax DH[DS134] renders as dh[tag_var] with correct import."""
        csv_path = tmp_path / "test.csv"
        header = [
            "marker",
            *[chr(ord("A") + i) for i in range(26)],
            *[f"A{chr(ord('A') + i)}" for i in range(5)],
            "AF",
        ]
        rows = [
            header,
            ["R", "-", *["-"] * 30, "copy(DH[DS134],DH051)"],
        ]
        with csv_path.open("w", newline="") as f:
            csv.writer(f).writerows(rows)

        code = ladder_to_pyrung(csv_path)
        _assert_generated_code(
            code,
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, copy
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            DS134 = ds[134]
            DH051 = dh[51]

            # --- Tag Map ---
            mapping = TagMap({})

            # --- Program ---
            with Program() as logic:
                with rung():
                    copy(dh[DS134], DH051)

            """,
        )
        # Must be valid Python
        ns: dict = {}
        exec_with_source(code, ns)

    def test_calc_sum_codegen(self):
        """Math with SUM(range) round-trips through colon-range syntax."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    math(dh.select(1, 5).sum(), dh[100])
            """,
            """
            with rung(X001):
                math(dh.select(1, 5).sum(), DH100)
            """,
        )

    def test_calc_range_aggregates_codegen(self):
        """MAX/MIN/MDN/AVG import back to .max()/.min()/.median()/.mean()."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    math(ds.select(1, 5).max(), ds[100])
                    math(ds.select(1, 5).min(), ds[101])
                    math(dd.select(1, 4).median(), dd[100])
                    math(df.select(1, 4).mean(), df[100])
                    math(dh.select(1, 3).max(), dh[100])
            """,
            """
            with rung(X001):
                math(ds.select(1, 5).max(), DS100)
                math(ds.select(1, 5).min(), DS101)
                math(dd.select(1, 4).median(), DD100)
                math(df.select(1, 4).mean(), DF100)
                math(dh.select(1, 3).max(), DH100)
            """,
        )

    def test_calc_range_aggregate_in_expression_codegen(self):
        """Aggregates compose with arithmetic and ABS inside one formula."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    math(ds.select(1, 5).max() + abs(ds[6]) * 2, ds[100])
            """,
            """
            with rung(X001):
                math(ds.select(1, 5).max() + (abs(DS6) * 2), DS100)
            """,
        )

    def test_calc_bool_range_sum_codegen(self):
        """SUM over a bit bank imports back to .sum() on the bit range."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    math(c.select(1, 8).sum(), ds[100])
            """,
            """
            with rung(X001):
                math(c.select(1, 8).sum(), DS100)
            """,
        )

    def test_calc_abs_codegen(self):
        """ABS imports as the Python builtin abs, with no expression import."""
        logic, mapping = build_program(
            """
            with Program() as p:
                with rung(X1):
                    math(abs(ds[1]), ds[2])
            """
        )
        bundle = pyrung_to_ladder(logic, mapping)
        assert "math(ABS ( DS1 ),DS2,mode=decimal)" in [row[-1] for row in bundle.main_rows]
        code = ladder_to_pyrung(bundle)
        assert "math(abs(DS1), DS2)" in code
        assert "pyrung.core.expression" not in code
        ns: dict = {}
        exec_with_source(code, ns)

    def test_calc_randint_codegen(self):
        """RAND imports as randint, from pyrung.core.expression."""
        logic, mapping = build_program(
            """
            with Program() as p:
                with rung(X1):
                    math(randint(1, 6), ds[2])
                    math(randint(ds[1], 6) + 1, ds[3])
            """
        )
        bundle = pyrung_to_ladder(logic, mapping)
        rows = [row[-1] for row in bundle.main_rows]
        assert "math(RAND ( 1 , 6 ),DS2,mode=decimal)" in rows
        code = ladder_to_pyrung(bundle)
        assert "randint" in pyrung_import_names(code)
        assert "math(randint(1, 6), DS2)" in code
        assert "math(randint(DS1, 6) + 1, DS3)" in code
        ns: dict = {}
        exec_with_source(code, ns)

    def test_calc_aggregates_and_abs_full_round_trip(self, tmp_path: Path):
        """pyrung -> CSV -> pyrung -> CSV is stable, and the import runs the same."""
        from pyrung.core import PLC

        with Program() as logic:
            with rung(x[1]):
                math(ds.select(1, 4).max(), ds[100])
                math(ds.select(1, 4).min(), ds[101])
                math(ds.select(1, 4).median(), ds[102])
                math(ds.select(1, 4).mean(), ds[103])
                math(c.select(1, 4).sum(), ds[104])
                math(abs(ds[5]) + ds.select(1, 4).max(), ds[105])
        mapping = TagMap({})
        code, original_rows, reproduced_rows = _round_trip(logic, mapping, tmp_path)
        assert original_rows == reproduced_rows

        ns: dict = {}
        exec_with_source(code, ns)
        inputs = {
            "X001": True,
            "DS1": 3,
            "DS2": -7,
            "DS3": 10,
            "DS4": 4,
            "DS5": -2,
            "C1": True,
            "C3": True,
        }
        results = []
        for program in (logic, ns["logic"]):
            plc = PLC(program, dt=0.01)
            plc.patch(inputs)
            plc.step()
            results.append({f"DS{n}": plc.current_state.tags[f"DS{n}"] for n in range(100, 106)})
        assert (
            results[0]
            == results[1]
            == {
                "DS100": 10,
                "DS101": -7,
                "DS102": 3,
                "DS103": 2,
                "DS104": 2,
                "DS105": 12,
            }
        )

    def test_fill(self):
        """Fill instruction."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    fill(0, ds.select(1, 10))
            """,
            """
            with rung(X001):
                fill(0, ds.select(1, 10))
            """,
        )

    def test_unpack_to_bits(self):
        """Unpack instruction with range."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    unpack_to_bits(DS1, c.select(1, 16))
            """,
            """
            with rung(X001):
                unpack_to_bits(DS1, c.select(1, 16))
            """,
        )

    def test_shift(self):
        """Shift register with .clock() and .reset() pins."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    shift(c.select(1, 8)).clock(X2).reset(X3)
            """,
            """
            with rung(X001):
                shift(c.select(1, 8)).clock(X002).reset(X003)
            """,
        )

    def test_search(self):
        """Search instruction."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    search(ds.select(1, 4) == DS5, result=DS6, found=C1)
            """,
            """
            with rung(X001):
                search(ds.select(1, 4) == DS5, result=DS6, found=C1)
            """,
        )

    def test_event_drum(self):
        """Event drum with reset pin."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    event_drum(
                        outputs=[Y1, Y2],
                        events=[X3, X4],
                        pattern=[[1, 0], [0, 1]],
                        current_step=DS1,
                        completion_flag=C1,
                    ).reset(X2)
            """,
            """
            with rung(X001):
                event_drum(outputs=[Y001, Y002], events=[X003, X004], pattern=[[1, 0], [0, 1]], current_step=DS1, completion_flag=C1).reset(X002)
            """,
        )

    def test_time_drum(self):
        """Time drum with reset pin."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    time_drum(
                        outputs=[Y1, Y2],
                        presets=[100, 200],
                        unit="Tms",
                        pattern=[[1, 0], [0, 1]],
                        current_step=DS1,
                        accumulator=TD1,
                        completion_flag=C1,
                    ).reset(X2)
            """,
            """
            with rung(X001):
                time_drum(outputs=[Y001, Y002], presets=[100, 200], unit="Tms", pattern=[[1, 0], [0, 1]], current_step=DS1, accumulator=TD1, completion_flag=C1).reset(X002)
            """,
        )

    def test_time_event_drum(self):
        """Time & event drum: blank presets and events round-trip as None."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    time_event_drum(
                        outputs=[Y1, Y2, Y3],
                        presets=[100, None, DS5],
                        events=[None, X3, X4],
                        unit="Tms",
                        pattern=[[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                        current_step=DS1,
                        accumulator=TD1,
                        completion_flag=C1,
                    ).reset(X2).jog(X5)
            """,
            """
            with rung(X001):
                time_event_drum(outputs=[Y001, Y002, Y003], presets=[100, None, DS5], events=[None, X003, X004], unit="Tms", pattern=[[1, 0, 0], [0, 1, 0], [0, 0, 1]], current_step=DS1, accumulator=TD1, completion_flag=C1).reset(X002).jog(X005)
            """,
        )

    def test_toggle(self):
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    toggle(Y1)
                with rung(X2):
                    toggle(immediate(Y2))
            """,
            """
            with rung(X001):
                toggle(Y001)

            with rung(X002):
                toggle(immediate(Y002))
            """,
        )

    def test_debounce(self):
        """Each phase's Timer is rebuilt from its Done and Acc operands."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    debounce(Y1, on=(Timers[1], 100), off=(Timers[2], DS5))
                with rung(X2):
                    debounce(Y2, on=(Timers[3], 1), off=(Timers[4], 2), unit="sec")
            """,
            """
            with rung(X001):
                debounce(Y001, on=(T1, 100), off=(T2, DS5))

            with rung(X002):
                debounce(Y002, on=(T3, 1), off=(T4, 2), unit="sec")
            """,
        )

    def test_flasher(self):
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    flasher(Y1, on=(Timers[3], 500), off=(Timers[4], DS1))
            """,
            """
            with rung(X001):
                flasher(Y001, on=(T3, 500), off=(T4, DS1))
            """,
        )

    def test_timed(self):
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    timed(Y1, Timers[5], 1000)
                with rung(X2):
                    timed(Y2, Timers[6], 3, "min", maintained=True)
            """,
            """
            with rung(X001):
                timed(Y001, T5, 1000)

            with rung(X002):
                timed(Y002, T6, 3, "min", maintained=True)
            """,
        )

    def test_send(self):
        """Send instruction with ModbusTcpTarget."""
        _assert_codegen_body(
            """
            with rung(X1):
                send(
                    target=ModbusTcpTarget("plc2", "192.168.1.2"),
                    remote_start="DS1",
                    source=DS1,
                    sending=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
            """,
            """
            with rung(X001):
                send(target=ModbusTcpTarget(name="plc2", ip="192.168.1.2", port=502, device_id=1), remote_start="DS1", source=DS1, sending=C1, success=C2, error=C3, exception_response=DS2)
            """,
        )

    def test_receive(self):
        """Receive instruction with ModbusTcpTarget."""
        _assert_codegen_body(
            """
            with rung(X1):
                receive(
                    target=ModbusTcpTarget("plc2", "192.168.1.2"),
                    remote_start="DS1",
                    dest=DS1,
                    receiving=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
            """,
            """
            with rung(X001):
                receive(target=ModbusTcpTarget(name="plc2", ip="192.168.1.2", port=502, device_id=1), remote_start="DS1", dest=DS1, receiving=C1, success=C2, error=C3, exception_response=DS2)
            """,
        )

    def test_send_rtu(self):
        """Send instruction with ModbusRtuTarget."""
        _assert_codegen_body(
            """
            with rung(X1):
                send(
                    target=ModbusRtuTarget("vfd1", "/dev/ttyUSB0", device_id=5, com_port="cpu2"),
                    remote_start="DS1",
                    source=DS1,
                    sending=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
            """,
            """
            with rung(X001):
                send(target=ModbusRtuTarget(name="vfd1", com_port="cpu2", device_id=5), remote_start="DS1", source=DS1, sending=C1, success=C2, error=C3, exception_response=DS2)
            """,
        )

    def test_receive_rtu(self):
        """Receive instruction with ModbusRtuTarget."""
        _assert_codegen_body(
            """
            with rung(X1):
                receive(
                    target=ModbusRtuTarget("vfd1", "/dev/ttyUSB0", device_id=5, com_port="slot0_1"),
                    remote_start="DS1",
                    dest=DS1,
                    receiving=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
            """,
            """
            with rung(X001):
                receive(target=ModbusRtuTarget(name="vfd1", com_port="slot0_1", device_id=5), remote_start="DS1", dest=DS1, receiving=C1, success=C2, error=C3, exception_response=DS2)
            """,
        )

    def test_send_modbus_address(self):
        """Send instruction with ModbusAddress remote_start."""
        _assert_codegen_body(
            """
            with rung(X1):
                send(
                    target=ModbusTcpTarget("plc2", "192.168.1.2"),
                    remote_start=ModbusAddress(0, RegisterType.HOLDING),
                    source=DS1,
                    sending=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
            """,
            """
            with rung(X001):
                send(target=ModbusTcpTarget(name="plc2", ip="192.168.1.2", port=502, device_id=1), remote_start=ModbusAddress(address=400001), source=DS1, sending=C1, success=C2, error=C3, exception_response=DS2)
            """,
        )

    def test_receive_modbus_address(self):
        """Receive instruction with ModbusAddress remote_start."""
        _assert_codegen_body(
            """
            with rung(X1):
                receive(
                    target=ModbusTcpTarget("plc2", "192.168.1.2"),
                    remote_start=ModbusAddress(0, RegisterType.HOLDING),
                    dest=DS1,
                    receiving=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
            """,
            """
            with rung(X001):
                receive(target=ModbusTcpTarget(name="plc2", ip="192.168.1.2", port=502, device_id=1), remote_start=ModbusAddress(address=400001), dest=DS1, receiving=C1, success=C2, error=C3, exception_response=DS2)
            """,
        )

    def test_send_rtu_modbus_address(self):
        """Send with ModbusRtuTarget and ModbusAddress remote_start."""
        _assert_codegen_body(
            """
            with rung(X1):
                send(
                    target=ModbusRtuTarget("vfd1", com_port="slot1_2", device_id=2),
                    remote_start=ModbusAddress(100, RegisterType.HOLDING),
                    source=DS1,
                    sending=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
            """,
            """
            with rung(X001):
                send(target=ModbusRtuTarget(name="vfd1", com_port="slot1_2", device_id=2), remote_start=ModbusAddress(address=400101), source=DS1, sending=C1, success=C2, error=C3, exception_response=DS2)
            """,
        )

    def test_receive_rtu_modbus_address(self):
        """Receive with ModbusRtuTarget and ModbusAddress remote_start."""
        _assert_codegen_body(
            """
            with rung(X1):
                receive(
                    target=ModbusRtuTarget("vfd1", com_port="slot1_2", device_id=2),
                    remote_start=ModbusAddress(100, RegisterType.HOLDING),
                    dest=DS1,
                    receiving=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
            """,
            """
            with rung(X001):
                receive(target=ModbusRtuTarget(name="vfd1", com_port="slot1_2", device_id=2), remote_start=ModbusAddress(address=400101), dest=DS1, receiving=C1, success=C2, error=C3, exception_response=DS2)
            """,
        )

    @pytest.mark.parametrize(
        ("csv_address", "python_address", "register_type", "raw"),
        [
            # laddercodec writes CLICK's hex addressing with the register type it implies.
            (
                "ModbusAddress(address=50Eh,register_type=holding)",
                'ModbusAddress(address="50Eh", register_type=RegisterType.HOLDING)',
                "HOLDING",
                0x50E,
            ),
            (
                "ModbusAddress(address=0h,register_type=coil)",
                'ModbusAddress(address="0h", register_type=RegisterType.COIL)',
                "COIL",
                0,
            ),
            (
                "ModbusAddress(address=FFFEh,register_type=input)",
                'ModbusAddress(address="FFFEh", register_type=RegisterType.INPUT)',
                "INPUT",
                0xFFFE,
            ),
            (
                "ModbusAddress(address=10h,register_type=discrete_input)",
                'ModbusAddress(address="10h", register_type=RegisterType.DISCRETE_INPUT)',
                "DISCRETE_INPUT",
                0x10,
            ),
            # MODBUS 984 coils are 1..65536; CLICK writes them without padding.
            (
                "ModbusAddress(address=17)",
                "ModbusAddress(address=16, register_type=RegisterType.COIL)",
                "COIL",
                16,
            ),
            (
                "ModbusAddress(address=300005)",
                "ModbusAddress(address=300005)",
                "INPUT",
                4,
            ),
        ],
    )
    def test_receive_csv_modbus_address(self, csv_address, python_address, register_type, raw):
        """CSV remote addresses import as the same Modbus register and export as written."""
        from pyrung.click.ladder.types import LadderBundle

        header = (
            "marker",
            *tuple(
                [chr(ord("A") + i) for i in range(26)] + [f"A{chr(ord('A') + i)}" for i in range(5)]
            ),
            "AF",
        )
        af = (
            'receive(target=ModbusTcpTarget(name="tcp",ip="192.168.1.10",port=502,device_id=1),'
            f"remote_start={csv_address},dest=DS1,receiving=C1,success=C2,error=C3,"
            "exception_response=DS2)"
        )
        bundle = LadderBundle(
            main_rows=(header, tuple(_contact_row("R", "X001", af))),
            subroutine_rows=(),
        )

        code = ladder_to_pyrung(bundle)
        assert f"remote_start={python_address}" in code
        assert ("RegisterType" in code.split("with Program")[0]) == (
            "register_type=" in python_address
        )

        ns: dict = {}
        exec_with_source(code, ns)
        instruction = ns["logic"].rungs[0]._instructions[0]
        assert instruction.remote_address.register_type.name == register_type
        assert instruction.remote_address.address == raw

        # This test is about how the address is written. It pairs a coil or discrete-input
        # address with DS1, so it lets the pairing finding through.
        rows = pyrung_to_ladder(ns["logic"], ns["mapping"], allow=("bank-not-allowed",)).main_rows
        assert f"remote_start={csv_address}," in rows[1][-1]

    @pytest.mark.parametrize(
        "csv_address",
        [
            "ModbusAddress(address=50Eh,register_type=bogus)",
            "ModbusAddress(address=400001,register_type=holding)",
            "ModbusAddress(address=DS1)",
            "ModbusAddress(offset=1)",
        ],
    )
    def test_receive_csv_modbus_address_rejects_unknown_forms(self, csv_address):
        from pyrung.click.ladder.types import LadderBundle

        header = (
            "marker",
            *tuple(
                [chr(ord("A") + i) for i in range(26)] + [f"A{chr(ord('A') + i)}" for i in range(5)]
            ),
            "AF",
        )
        af = (
            'receive(target=ModbusTcpTarget(name="tcp",ip="192.168.1.10",port=502,device_id=1),'
            f"remote_start={csv_address},dest=DS1,receiving=C1,success=C2,error=C3,"
            "exception_response=DS2)"
        )
        bundle = LadderBundle(
            main_rows=(header, tuple(_contact_row("R", "X001", af))),
            subroutine_rows=(),
        )

        with pytest.raises(ValueError, match="Unsupported CSV operand expression"):
            ladder_to_pyrung(bundle)

    @pytest.mark.parametrize("instruction", ["send", "receive"])
    @pytest.mark.parametrize("left_off", ["busy", "success", "error", "exception_response"])
    def test_status_bit_left_off_round_trips(self, instruction, left_off):
        """CLICK lets you leave any Send/Receive status bit off. It stays off through import."""
        busy = "sending" if instruction == "send" else "receiving"
        operand = "source=DS1" if instruction == "send" else "dest=DS1"
        bits = {busy: "C1", "success": "C2", "error": "C3", "exception_response": "DS2"}
        del bits[busy if left_off == "busy" else left_off]
        call = (
            f'{instruction}(target=ModbusTcpTarget(name="plc2", ip="192.168.1.2", port=502, '
            f'device_id=1), remote_start="DS1", {operand}, '
            + ", ".join(f"{k}={v}" for k, v in bits.items())
            + ")"
        )
        _assert_codegen_body(f"with rung(X1):\n    {call}", f"with rung(X001):\n    {call}")

        logic, mapping = build_program(f"with rung(X1):\n    {call}")
        bundle = pyrung_to_ladder(logic, mapping)
        ns: dict = {}
        exec_with_source(ladder_to_pyrung(bundle), ns)
        assert pyrung_to_ladder(ns["logic"], ns["mapping"]).main_rows == bundle.main_rows

    @pytest.mark.parametrize(
        "target",
        [
            'ModbusTcpTarget(name="plc2", ip="192.168.1.2", port=502, device_id=1, com_port="wlan")',
            'ModbusTcpTarget(name="plc2", ip="192.168.1.2", port=502, device_id=DS2420)',
            'ModbusRtuTarget(name="vfd1", com_port="cpu3", device_id=DS7)',
        ],
    )
    def test_click_v4_target_forms_round_trip(self, target):
        """The WLAN port, CPU port 3 and a DS device ID survive export and import."""
        call = (
            f'receive(target={target}, remote_start="DS1", dest=DS1, receiving=C1, '
            "success=C2, error=C3, exception_response=DS2)"
        )
        _assert_codegen_body(f"with rung(X1):\n    {call}", f"with rung(X001):\n    {call}")

        logic, mapping = build_program(f"with rung(X1):\n    {call}")
        bundle = pyrung_to_ladder(logic, mapping)
        ns: dict = {}
        exec_with_source(ladder_to_pyrung(bundle), ns)
        assert pyrung_to_ladder(ns["logic"], ns["mapping"]).main_rows == bundle.main_rows

    def test_event_drum_jump_step_is_keyword(self):
        """A drum's jump pin imports as .jump(cond, step=...). The step argument is keyword-only."""
        _assert_codegen_body(
            """
            with rung(X1):
                event_drum(outputs=[C1, C2], events=[C3, C4], pattern=[[1, 0], [0, 1]], current_step=DS1, completion_flag=C5).reset(C6).jump(C7, step=DS2).jog(C8)
            """,
            """
            with rung(X001):
                event_drum(outputs=[C1, C2], events=[C3, C4], pattern=[[1, 0], [0, 1]], current_step=DS1, completion_flag=C5).reset(C6).jump(C7, step=DS2).jog(C8)
            """,
        )
        logic, mapping = build_program(
            """
            with rung(X1):
                event_drum(outputs=[C1, C2], events=[C3, C4], pattern=[[1, 0], [0, 1]], current_step=DS1, completion_flag=C5).reset(C6).jump(C7, step=DS2).jog(C8)
            """
        )
        bundle = pyrung_to_ladder(logic, mapping)
        ns: dict = {}
        exec_with_source(ladder_to_pyrung(bundle), ns)
        assert pyrung_to_ladder(ns["logic"], ns["mapping"]).main_rows == bundle.main_rows

    @pytest.mark.parametrize(
        ("source_operand", "source", "generated"),
        [
            ("DS1", "to_text()", "to_text(suppress_zero=True)"),
            ("DS1", "to_text(suppress_zero=False)", "to_text(suppress_zero=False)"),
            (
                "DS1",
                'to_text(termination_code="$0D")',
                'to_text(suppress_zero=True, termination_code="$0D")',
            ),
            (
                "DS1",
                "to_text(termination_code=19)",
                'to_text(suppress_zero=True, termination_code="$13")',
            ),
            # A DF source writes only exponential. suppress_zero does not apply to it.
            ("DF1", "to_text(suppress_zero=False)", "to_text(exponential=False)"),
            ("DF1", "to_text(exponential=True)", "to_text(exponential=True)"),
            ("2.5", "to_text()", "to_text(exponential=False)"),
        ],
    )
    def test_copy_to_text(self, source_operand, source, generated):
        """to_text writes the one flag its source has. It keeps CLICK's termination_code=none."""
        _assert_codegen_body(
            f"""
            with rung(X1):
                copy({source_operand}, TXT1, convert={source})
            """,
            f"""
            with rung(X001):
                copy({source_operand}, TXT1, convert={generated})
            """,
        )

    @pytest.mark.parametrize(
        ("source", "refused"),
        [
            ("DS1", True),
            ("DD1", True),
            ("DH1", True),
            ("5", True),
            # A Real constant and a DF pointer are Real sources.
            ("2.5", False),
            ("DF[DS1]", False),
            ("DF1", False),
        ],
    )
    def test_import_refuses_to_text_exponential_from_an_integer(self, source, refused):
        """CLICK offers Exponential Numbering only for a DF source. Import refuses it elsewhere."""
        from pyrung.click.ladder.types import LadderBundle

        header = (
            "marker",
            *tuple(
                [chr(ord("A") + i) for i in range(26)] + [f"A{chr(ord('A') + i)}" for i in range(5)]
            ),
            "AF",
        )
        af = f"copy({source},TXT1,convert=to_text(exponential=1,termination_code=none))"
        bundle = LadderBundle(
            main_rows=(header, tuple(_contact_row("R", "X001", af))),
            subroutine_rows=(),
        )
        if refused:
            with pytest.raises(
                ValueError,
                match=rf"needs a Real source, such as a DF or a Real constant\. The source here is {re.escape(source)}\.",
            ):
                ladder_to_pyrung(bundle)
        else:
            assert "to_text(exponential=True)" in ladder_to_pyrung(bundle)

    def test_send_block_range(self):
        """Send with BlockRange source round-trips through DS1..DS3."""
        _assert_codegen_body(
            """
            with rung(X1):
                send(
                    target=ModbusTcpTarget("plc2", "192.168.1.2"),
                    remote_start="DS1",
                    source=ds.select(1, 3),
                    sending=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS4,
                )
            """,
            """
            with rung(X001):
                send(target=ModbusTcpTarget(name="plc2", ip="192.168.1.2", port=502, device_id=1), remote_start="DS1", source=ds.select(1, 3), sending=C1, success=C2, error=C3, exception_response=DS4)
            """,
        )

    def test_receive_block_range(self):
        """Receive with BlockRange dest round-trips through DS1..DS3."""
        _assert_codegen_body(
            """
            with rung(X1):
                receive(
                    target=ModbusTcpTarget("plc2", "192.168.1.2"),
                    remote_start="DS1",
                    dest=ds.select(1, 3),
                    receiving=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS4,
                )
            """,
            """
            with rung(X001):
                receive(target=ModbusTcpTarget(name="plc2", ip="192.168.1.2", port=502, device_id=1), remote_start="DS1", dest=ds.select(1, 3), receiving=C1, success=C2, error=C3, exception_response=DS4)
            """,
        )

    def test_subroutine(self):
        """Subroutine with call() and return."""
        _assert_codegen_body(
            """
            with rung(X1):
                out(Y1)
                call("init")

            with subroutine("init"):
                with rung():
                    out(Y2)
            """,
            """
            with rung(X001):
                out(Y001)
                call("init")

            with subroutine("init"):
                with rung():
                    out(Y002)
            """,
        )

    def test_subroutine_with_conditions(self):
        """Subroutine rungs with conditions."""
        _assert_codegen_body(
            """
            with rung(X1):
                call("worker")

            with subroutine("worker"):
                with rung(X2):
                    out(Y1)
                with rung():
                    out(Y2)
            """,
            """
            with rung(X001):
                call("worker")

            with subroutine("worker"):
                with rung(X002):
                    out(Y001)

                with rung():
                    out(Y002)
            """,
        )

    def test_rise_fall_or_with_three_outputs(self):
        """Regression: rise/fall OR with 3 outputs in one rung round-trips."""
        _assert_codegen_body(
            """
            with rung(Or(rise(C1), fall(C2))):
                copy(1, DS1)
                copy(C2, C4)
                call("SubName")

            with subroutine("SubName"):
                with rung():
                    out(C4)
            """,
            """
            with rung(Or(rise(C1), fall(C2))):
                copy(1, DS1)
                copy(C2, C4)
                call("SubName")

            with subroutine("SubName"):
                with rung():
                    out(C4)
            """,
        )


# ---------------------------------------------------------------------------
# In-memory round-trip tests (LadderBundle → ladder_to_pyrung, no disk I/O)
# ---------------------------------------------------------------------------


class TestInMemoryRoundTrip:
    def test_bundle_round_trip_no_disk(self):
        """ladder_to_pyrung(bundle) produces valid code without writing CSV to disk."""
        A = Bool("A")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A):
                out(Y)

        mapping = TagMap({A: x[1], Y: y[1]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        code = ladder_to_pyrung(bundle)

        ns: dict = {}
        exec_with_source(code, ns)

        logic2 = ns["logic"]
        mapping2 = ns["mapping"]
        bundle2 = pyrung_to_ladder(logic2, mapping2)

        assert list(bundle.main_rows) == list(bundle2.main_rows)

    def test_bundle_round_trip_with_subroutines(self, tmp_path: Path):
        """ladder_to_pyrung(bundle) handles subroutine rows in-memory."""
        from pyrung.core.program import call, subroutine

        A = Bool("A")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A):
                call("my_sub")

            with subroutine("my_sub"):
                with rung(A):
                    out(Y)

        mapping = TagMap({A: x[1], Y: y[1]}, include_system=False)

        # First via disk (reference)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "ref"
        bundle.write(csv_dir)
        code_disk = ladder_to_pyrung(csv_dir)

        # Then via in-memory
        code_mem = ladder_to_pyrung(bundle)

        assert code_disk == code_mem

    def test_disk_round_trip_with_subroutines_from_main_csv_path(self, tmp_path: Path):
        """Passing main.csv still loads sibling subroutine CSV files."""
        from pyrung.core.program import call, subroutine

        A = Bool("A")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A):
                call("my_sub")

            with subroutine("my_sub"):
                with rung(A):
                    out(Y)

        mapping = TagMap({A: x[1], Y: y[1]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "ref"
        bundle.write(csv_dir)

        assert (csv_dir / "subroutines" / "my_sub.csv").exists()
        assert ladder_to_pyrung(csv_dir / "main.csv") == ladder_to_pyrung(csv_dir)

    def test_disk_import_requires_subroutines_directory(self, tmp_path: Path):
        """Subroutine imports require the sibling subroutines directory."""
        from pyrung.core.program import call, subroutine

        A = Bool("A")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A):
                call("my_sub")

            with subroutine("my_sub"):
                with rung(A):
                    out(Y)

        mapping = TagMap({A: x[1], Y: y[1]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "missing_subs"
        bundle.write(csv_dir)

        (csv_dir / "subroutines" / "my_sub.csv").unlink()
        (csv_dir / "subroutines").rmdir()

        with pytest.raises(ValueError, match="subroutines directory not found"):
            ladder_to_pyrung(csv_dir)

        with pytest.raises(ValueError, match="subroutines directory not found"):
            ladder_to_pyrung(csv_dir / "main.csv")

    def test_bundle_round_trip_type_error(self):
        """ladder_to_pyrung rejects unsupported source types."""
        with pytest.raises(TypeError, match="source must be"):
            ladder_to_pyrung(42)


# ---------------------------------------------------------------------------
# Nickname merge tests
# ---------------------------------------------------------------------------


class TestNicknameMerge:
    def test_dict_nicknames(self, tmp_path: Path):
        """Dict-based: verify generated code uses nickname variable names."""
        A = Bool("A")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A):
                out(Y)

        mapping = TagMap({A: x[1], Y: y[1]}, include_system=False)
        csv_path = _export_csv(logic, mapping, tmp_path)

        nicks = {"X001": "start_button", "Y001": "motor_out"}
        code = ladder_to_pyrung(csv_path, nicknames=nicks)
        _assert_generated_code(
            code,
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, out
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            x.slot(1, name='start_button')
            y.slot(1, name='motor_out')
            start_button = x[1]  # X001
            motor_out = y[1]  # Y001

            # --- Tag Map ---
            mapping = TagMap({})

            # --- Program ---
            with Program() as logic:
                with rung(start_button):
                    out(motor_out)

            """,
        )

    def test_dict_nicknames_reserved_python_names_prefixed(self):
        """Reserved Python names become safe variable identifiers."""
        _assert_codegen_full(
            """
            with rung(X1):
                copy(DS1, DS2)
            """,
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, copy
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            ds.slot(1, name='True')
            ds.slot(2, name='False')
            _True = ds[1]  # DS1
            _False = ds[2]  # DS2
            X001 = x[1]

            # --- Tag Map ---
            mapping = TagMap({})

            # --- Program ---
            with Program() as logic:
                with rung(X001):
                    copy(_True, _False)

            """,
            nicknames={"DS1": "True", "DS2": "False"},
        )

    def test_dict_nicknames_prefixed_names_remain_unique(self, tmp_path: Path):
        """Sanitized identifiers stay unique if a nickname already has the prefix."""
        Enable = Bool("Enable")
        Src = Int("Src")
        Dst = Int("Dst")

        with Program() as logic:
            with rung(Enable):
                copy(Src, Dst)

        mapping = TagMap({Enable: x[1], Src: ds[1], Dst: ds[2]}, include_system=False)
        nicks = {"DS1": "True", "DS2": "_True"}
        code = ladder_to_pyrung(_export_csv(logic, mapping, tmp_path), nicknames=nicks)
        _assert_generated_code(
            code,
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, copy
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            ds.slot(1, name='True')
            ds.slot(2, name='_True')
            _True = ds[1]  # DS1
            _True_2 = ds[2]  # DS2
            X001 = x[1]

            # --- Tag Map ---
            mapping = TagMap({})

            # --- Program ---
            with Program() as logic:
                with rung(X001):
                    copy(_True, _True_2)

            """,
        )

    def test_dict_nicknames_codegen(self):
        """Nicknames round-trip: generated code re-exports same CSV."""
        _assert_codegen_full(
            """
            with rung(X1):
                out(Y1)
            """,
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, out
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            x.slot(1, name='start_button')
            y.slot(1, name='motor_out')
            start_button = x[1]  # X001
            motor_out = y[1]  # Y001

            # --- Tag Map ---
            mapping = TagMap({})

            # --- Program ---
            with Program() as logic:
                with rung(start_button):
                    out(motor_out)

            """,
            nicknames={"X001": "start_button", "Y001": "motor_out"},
        )

    def test_no_nicknames(self, tmp_path: Path):
        """Without nicknames, raw operand names are used."""
        A = Bool("A")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A):
                out(Y)

        mapping = TagMap({A: x[1], Y: y[1]}, include_system=False)
        csv_path = _export_csv(logic, mapping, tmp_path)
        code = ladder_to_pyrung(csv_path)
        _assert_generated_code(
            code,
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, out
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            X001 = x[1]
            Y001 = y[1]

            # --- Tag Map ---
            mapping = TagMap({})

            # --- Program ---
            with Program() as logic:
                with rung(X001):
                    out(Y001)

            """,
        )

    def test_both_raises(self, tmp_path: Path):
        """Providing both nickname_csv and nicknames raises ValueError."""
        csv_path = tmp_path / "dummy.csv"
        csv_path.write_text("marker,A\n")

        with pytest.raises(ValueError, match="not both"):
            ladder_to_pyrung(csv_path, nickname_csv="foo.csv", nicknames={"X001": "a"})

    def test_named_timer(self):
        """Timer with nickname emits Timer() declaration."""
        _assert_codegen_full(
            """
            with rung(X1):
                on_delay(Tmr, preset=100, unit="Tms")
            """,
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, Timer, on_delay
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            X001 = x[1]

            # --- Clones ---
            OvenTimer = Timer("OvenTimer", nicknames={'Done': 'OvenTimer', 'Acc': 'TD1'})

            # --- Tag Map ---
            mapping = TagMap([
                OvenTimer.Done.map_to(t[1]),
                OvenTimer.Acc.map_to(td[1]),
            ])

            # --- Program ---
            with Program() as logic:
                with rung(X001):
                    on_delay(OvenTimer, 100)

            """,
            nicknames={"T1": "OvenTimer"},
        )

    def test_named_timer_runs_from_a_string(self):
        """The Timer call carries its name, so the code needs no source file."""
        logic, mapping = build_program(
            """
            with rung(X1):
                on_delay(Tmr, preset=100, unit="Tms")
            """
        )
        code = ladder_to_pyrung(pyrung_to_ladder(logic, mapping), nicknames={"T1": "OvenTimer"})
        namespace: dict[str, object] = {}
        exec(compile(code, "<generated>", "exec"), namespace)
        assert namespace["OvenTimer"].Done.name == "OvenTimer"

    def test_generated_structures_never_look_up_their_names(self, tmp_path, monkeypatch):
        """Every structure, timer and counter call in generated code passes its name."""
        from pyrung import UDT, Counter, NamedArray, count_up
        from pyrung.core import _naming, structure

        class PumpType(UDT):
            Run: bool = False
            Speed: int = 0

        class ChanType(NamedArray, base_type=Int, stride=2):
            id = 0
            val = 0

        Pump = PumpType(count=2)
        Chan = ChanType(count=2)
        Tmr = Timer()
        Cnt = Counter()
        Go = Bool()
        x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()
        with Program() as logic:
            with rung(Go):
                out(Pump[1].Run)
                copy(Chan[1].id, Chan[2].val)
                copy(Pump[1].Speed, Pump[2].Speed)
            with rung(Go):
                on_delay(Tmr, 100)
            with rung(Go):
                count_up(Cnt, 5).reset(x[2])
        mapping = TagMap(
            [
                Go.map_to(x[1]),
                Pump.Run.map_to(c.select(1, 2)),
                Pump.Speed.map_to(ds.select(1, 2)),
                *Chan.map_to(ds.select(101, 104)),
                Tmr.Done.map_to(t[1]),
                Tmr.Acc.map_to(td[1]),
                Cnt.Done.map_to(ct[1]),
                Cnt.Acc.map_to(ctd[1]),
            ]
        )
        nickname_csv = tmp_path / "nicknames.csv"
        mapping.to_nickname_file(nickname_csv)
        code = ladder_to_pyrung(pyrung_to_ladder(logic, mapping), nickname_csv=nickname_csv)
        for call in (
            'Pump = PumpType("Pump", count=2)',
            'Chan = ChanType("Chan", count=2)',
            'Tmr = Timer("Tmr"',
            'Cnt = Counter("Cnt"',
        ):
            assert call in code

        def no_lookup(frame):
            raise AssertionError("generated code looked up a name")

        monkeypatch.setattr(_naming, "_infer_assignment_name", no_lookup)
        monkeypatch.setattr(structure, "_infer_assignment_name", no_lookup)
        exec(compile(code, "<generated>", "exec"), {})

    def test_named_timer_done_suffix_stripped(self):
        """Nickname ending in _Done has suffix stripped for the clone name."""
        _assert_codegen_full(
            """
            with rung(X1):
                on_delay(Tmr, preset=100, unit="Tms")
            """,
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, Timer, on_delay
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            X001 = x[1]

            # --- Clones ---
            OvenTimer = Timer("OvenTimer", nicknames={'Done': 'OvenTimer_Done', 'Acc': 'TD1'})

            # --- Tag Map ---
            mapping = TagMap([
                OvenTimer.Done.map_to(t[1]),
                OvenTimer.Acc.map_to(td[1]),
            ])

            # --- Program ---
            with Program() as logic:
                with rung(X001):
                    on_delay(OvenTimer, 100)

            """,
            nicknames={"T1": "OvenTimer_Done"},
        )

    @pytest.mark.parametrize(
        ("source_nicknames", "clone_name", "expected_nicknames"),
        [
            (
                {"T1": "HeatingComplete", "TD1": "HeatingElapsedMs"},
                "HeatingComplete",
                {"Done": "HeatingComplete", "Acc": "HeatingElapsedMs"},
            ),
            (
                {"TD1": "HeatingElapsed_Acc"},
                "HeatingElapsed",
                {"Done": "T1", "Acc": "HeatingElapsed_Acc"},
            ),
        ],
    )
    def test_timer_preserves_each_present_nickname(
        self,
        tmp_path: Path,
        source_nicknames: dict[str, str],
        clone_name: str,
        expected_nicknames: dict[str, str],
    ):
        """Done and accumulator nicknames survive codegen independently."""
        import pyclickplc
        from pyclickplc.addresses import get_addr_key

        logic, mapping = build_program(
            """
            with rung(X1):
                on_delay(Tmr, preset=100, unit="Tms")
            """
        )
        bundle = pyrung_to_ladder(logic, mapping)
        code = ladder_to_pyrung(bundle, nicknames=source_nicknames)

        expected_arg = repr(expected_nicknames)
        assert f'{clone_name} = Timer("{clone_name}", nicknames={expected_arg})' in code

        namespace = exec_with_source(code)
        nickname_path = tmp_path / "nicknames.csv"
        namespace["mapping"].to_nickname_file(nickname_path)
        rows = pyclickplc.read_csv(nickname_path)

        # Each address keeps the nickname it came with. No address gets a new one.
        for address, (bank, index) in {"T1": ("T", 1), "TD1": ("TD", 1)}.items():
            row = rows.get(get_addr_key(bank, index))
            assert (row.nickname if row is not None else None) == source_nicknames.get(address)

    @pytest.mark.parametrize(
        ("records", "expected_retentive"),
        [
            ({}, ""),
            ({("TD", 1): ("", True)}, ", retentive={'Acc': True}"),
            ({("T", 1): ("OvenTimer", False), ("TD", 1): ("", True)}, ", retentive={'Acc': True}"),
        ],
        ids=["bank-default", "unnamed-retentive-td", "named-t-retentive-td"],
    )
    def test_timer_clone_conforms_to_its_addresses_retentive(
        self, tmp_path: Path, records, expected_retentive: str
    ):
        """The clone gets the retentive policy that its T/TD rows set, or the bank default when
        they set none. Export writes the same rows back."""
        import pyclickplc
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import BANKS

        logic, mapping = build_program(
            """
            with rung(X1):
                on_delay(Tmr, preset=100, unit="Tms")
            """
        )
        csv_dir = tmp_path / "csv"
        pyrung_to_ladder(logic, mapping).write(csv_dir)
        nick_path = tmp_path / "nicknames.csv"
        source = {
            get_addr_key(bank, index): AddressRecord(
                memory_type=bank,
                address=index,
                nickname=nickname,
                comment="",
                initial_value="0",
                retentive=retentive,
                data_type=BANKS[bank].data_type,
            )
            for (bank, index), (nickname, retentive) in records.items()
        }
        pyclickplc.write_csv(nick_path, source)

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)
        clone_line = next(line for line in code.splitlines() if "Timer(" in line)
        assert clone_line.endswith(f"{expected_retentive})")

        namespace = exec_with_source(code)
        out_path = tmp_path / "out.csv"
        namespace["mapping"].to_nickname_file(out_path)
        assert pyclickplc.read_csv(out_path) == pyclickplc.read_csv(nick_path)

    @pytest.mark.parametrize(
        ("records", "expected_comments"),
        [
            ({("TD", 1): ("", "Elapsed")}, ", comments={'Acc': 'Elapsed'})"),
            ({("T", 1): ("", "Cured")}, ", comments={'Done': 'Cured'})"),
            (
                {("T", 1): ("OvenTimer", "Cured"), ("TD", 1): ("", "Elapsed")},
                ", comments={'Done': 'Cured', 'Acc': 'Elapsed'})",
            ),
            (
                {("T", 1): ("OvenTimer", "Cured"), ("TD", 1): ("OvenTime", "Elapsed")},
                ", comments={'Done': 'Cured', 'Acc': 'Elapsed'})",
            ),
        ],
        ids=["unnamed-td", "unnamed-t", "named-t-unnamed-td", "named-t-named-td"],
    )
    def test_timer_clone_keeps_its_addresses_comments(
        self, tmp_path: Path, records, expected_comments: str
    ):
        """A T/TD row's comment goes onto the clone, named or not. Export writes it back
        on the same row and adds no nickname."""
        import pyclickplc
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import BANKS

        logic, mapping = build_program(
            """
            with rung(X1):
                on_delay(Tmr, preset=100, unit="Tms")
            """
        )
        csv_dir = tmp_path / "csv"
        pyrung_to_ladder(logic, mapping).write(csv_dir)
        nick_path = tmp_path / "nicknames.csv"
        source = {
            get_addr_key(bank, index): AddressRecord(
                memory_type=bank,
                address=index,
                nickname=nickname,
                comment=comment,
                initial_value="0",
                retentive=False,
                data_type=BANKS[bank].data_type,
            )
            for (bank, index), (nickname, comment) in records.items()
        }
        pyclickplc.write_csv(nick_path, source)

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)
        clone_line = next(line for line in code.splitlines() if "Timer(" in line)
        assert clone_line.endswith(expected_comments)
        assert "td.slot(" not in code and "t.slot(" not in code

        namespace = exec_with_source(code)
        out_path = tmp_path / "out.csv"
        namespace["mapping"].to_nickname_file(out_path)
        assert pyclickplc.read_csv(out_path) == pyclickplc.read_csv(nick_path)

    def test_generated_code_keeps_the_comment_parts_pyrung_does_not_read(self, tmp_path: Path):
        """Markers, their colours and unread flags go into comment_extra and come back out."""
        import pyclickplc
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import BANKS

        logic, mapping = build_program(
            """
            with rung(X1):
                on_delay(Tmr, preset=100, unit="Tms")
            """
        )
        csv_dir = tmp_path / "csv"
        pyrung_to_ladder(logic, mapping).write(csv_dir)
        rows = {
            ("T", 1): ("OvenTimer", '<Admin.Timers bg="Red"> Cure'),
            ("TD", 1): ("", ""),
            ("Y", 1): ("Lamp", "[public, lock] Run lamp"),
            ("C", 1): ("Seq1", '<Seq:block bg="Blue"> First step'),
            ("C", 2): ("Seq2", ""),
            ("C", 3): ("Seq3", "</Seq:block>"),
            ("DS", 1): ("Pump1_speed", '<Pump.speed:udt bg="Red">'),
            ("DS", 2): ("Pump2_speed", "</Pump.speed:udt>"),
            ("C", 11): ("Pump1_run", "<Pump.run:udt>"),
            ("C", 12): ("Pump2_run", "</Pump.run:udt>"),
            ("DS", 11): ("Zone1_temp", '<Zone:named_array(2,1) bg="Teal">'),
            ("DS", 12): ("Zone2_temp", "</Zone:named_array(2,1)>"),
            ("DS", 21): ("Spare", '<Cmd.Params bg="Green"> [readonly] Oven'),
        }
        nick_path = tmp_path / "nicknames.csv"
        pyclickplc.write_csv(
            nick_path,
            {
                get_addr_key(bank, index): AddressRecord(
                    memory_type=bank,
                    address=index,
                    nickname=nickname,
                    comment=comment,
                    initial_value="0",
                    retentive=False,
                    data_type=BANKS[bank].data_type,
                )
                for (bank, index), (nickname, comment) in rows.items()
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)
        assert "comment_extra='[lock]'" in code
        assert "comment_extra='bg=\"Blue\"'" in code
        assert "comment_extra={'speed': 'bg=\"Red\"'}" in code
        assert "comment_extra='bg=\"Teal\"'" in code
        assert "comment_extra='<Admin.Timers bg=\"Red\">'" in code
        assert "comment_extra='<Cmd.Params bg=\"Green\">'" in code

        namespace = exec_with_source(code)
        out_path = tmp_path / "out.csv"
        # A bank's slot() settings reach the export through blocks=.
        banks = [value for value in namespace.values() if isinstance(value, Block)]
        namespace["mapping"].to_nickname_file(out_path, blocks=banks)
        exported = pyclickplc.read_csv(out_path)
        for (bank, index), (_, want) in rows.items():
            row = exported.get(get_addr_key(bank, index))
            assert (row.comment if row is not None else "") == want, (bank, index)

    def test_named_counter(self):
        """Counter with nickname emits Counter() declaration."""
        _assert_codegen_full(
            """
            with rung(X1):
                count_up(Ctr, preset=10).reset(X2)
            """,
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, Counter, count_up
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            X001 = x[1]
            X002 = x[2]

            # --- Clones ---
            PartCounter = Counter("PartCounter", nicknames={'Done': 'PartCounter', 'Acc': 'CTD1'})

            # --- Tag Map ---
            mapping = TagMap([
                PartCounter.Done.map_to(ct[1]),
                PartCounter.Acc.map_to(ctd[1]),
            ])

            # --- Program ---
            with Program() as logic:
                with rung(X001):
                    count_up(PartCounter, 10).reset(X002)

            """,
            nicknames={"CT1": "PartCounter"},
        )

    def test_counter_preserves_distinct_acc_nickname(self, tmp_path: Path):
        import pyclickplc
        from pyclickplc.addresses import get_addr_key

        logic, mapping = build_program(
            """
            with rung(X1):
                count_up(Ctr, preset=10).reset(X2)
            """
        )
        bundle = pyrung_to_ladder(logic, mapping)
        code = ladder_to_pyrung(
            bundle,
            nicknames={"CT1": "PartsComplete", "CTD1": "LifetimeParts"},
        )

        assert (
            "PartsComplete = Counter(\"PartsComplete\", nicknames={'Done': 'PartsComplete', 'Acc': 'LifetimeParts'})"
        ) in code

        namespace = exec_with_source(code)
        nickname_path = tmp_path / "nicknames.csv"
        namespace["mapping"].to_nickname_file(nickname_path)
        rows = pyclickplc.read_csv(nickname_path)

        assert rows[get_addr_key("CT", 1)].nickname == "PartsComplete"
        assert rows[get_addr_key("CTD", 1)].nickname == "LifetimeParts"

    def test_timer_without_nickname_invents_none(self, tmp_path: Path):
        """The fields of an unnamed Timer are named after their addresses. Export
        writes no nickname for them."""
        _assert_codegen_full(
            """
            with rung(X1):
                on_delay(Tmr, preset=100, unit="Tms")
            """,
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, Timer, on_delay
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            X001 = x[1]

            # --- Clones ---
            T1 = Timer("T1", nicknames={'Done': 'T1', 'Acc': 'TD1'})

            # --- Tag Map ---
            mapping = TagMap([
                T1.Done.map_to(t[1]),
                T1.Acc.map_to(td[1]),
            ])

            # --- Program ---
            with Program() as logic:
                with rung(X001):
                    on_delay(T1, 100)

            """,
        )

        import pyclickplc
        from pyclickplc.addresses import get_addr_key

        logic, mapping = build_program(
            """
            with rung(X1):
                on_delay(Tmr, preset=100, unit="Tms")
            """
        )
        generated = ladder_to_pyrung(pyrung_to_ladder(logic, mapping))
        namespace = exec_with_source(generated)
        nickname_path = tmp_path / "nicknames.csv"
        namespace["mapping"].to_nickname_file(nickname_path)
        rows = pyclickplc.read_csv(nickname_path)

        assert get_addr_key("T", 1) not in rows
        assert get_addr_key("TD", 1) not in rows

    def test_named_timer_condition_reference(self):
        """Timer done-bit used as condition renders as Slug.Done."""
        _assert_codegen_full(
            """
            with rung(X1):
                on_delay(Tmr, preset=100, unit="Tms")
            with rung(Tmr.Done):
                out(Y1)
            """,
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, Timer, on_delay, out
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            X001 = x[1]
            Y001 = y[1]

            # --- Clones ---
            OvenTimer = Timer("OvenTimer", nicknames={'Done': 'OvenTimer', 'Acc': 'TD1'})

            # --- Tag Map ---
            mapping = TagMap([
                OvenTimer.Done.map_to(t[1]),
                OvenTimer.Acc.map_to(td[1]),
            ])

            # --- Program ---
            with Program() as logic:
                with rung(X001):
                    on_delay(OvenTimer, 100)

                with rung(OvenTimer.Done):
                    out(Y001)

            """,
            nicknames={"T1": "OvenTimer"},
        )


# ---------------------------------------------------------------------------
# Code generation structure tests
# ---------------------------------------------------------------------------


class TestCodeGeneration:
    def test_imports_minimal(self, tmp_path: Path):
        """Minimal program generates correct imports."""
        A = Bool("A")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A):
                out(Y)

        mapping = TagMap({A: x[1], Y: y[1]}, include_system=False)
        csv_path = _export_csv(logic, mapping, tmp_path)
        code = ladder_to_pyrung(csv_path)
        import_lines = "\n".join(
            line
            for line in code.splitlines()
            if line.startswith("from ") or "ClickBlocks()" in line
        )
        assert normalize_pyrung(import_lines) == normalize_pyrung(
            textwrap.dedent(
                """
                from pyrung import Program, rung, out
                from pyrung.click import ClickBlocks, TagMap
                x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()
                """
            )
        )

    def test_output_file(self, tmp_path: Path):
        """output_path writes the generated file."""
        A = Bool("A")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A):
                out(Y)

        mapping = TagMap({A: x[1], Y: y[1]}, include_system=False)
        csv_path = _export_csv(logic, mapping, tmp_path)

        out_path = tmp_path / "generated.py"
        code = ladder_to_pyrung(csv_path, output_path=out_path)

        assert out_path.exists()
        assert out_path.read_text(encoding="utf-8") == code

    def test_tag_map_in_output(self, tmp_path: Path):
        """Generated code includes a TagMap constructor."""
        A = Bool("A")
        Y = Bool("Y")

        with Program() as logic:
            with rung(A):
                out(Y)

        mapping = TagMap({A: x[1], Y: y[1]}, include_system=False)
        csv_path = _export_csv(logic, mapping, tmp_path)
        code = ladder_to_pyrung(csv_path)
        mapping_block = code.split("# --- Tag Map ---", maxsplit=1)[1].split(
            "# --- Program ---", maxsplit=1
        )[0]
        assert normalize_pyrung(mapping_block) == normalize_pyrung(
            textwrap.dedent(
                """
                mapping = TagMap({})
                """
            )
        )


# ---------------------------------------------------------------------------
# Structured codegen tests
# ---------------------------------------------------------------------------


class TestContinuedRoundTrip:
    """A CLICK rung of several wires imports as a rung and one continued rung per other wire."""

    def test_a_continued_rung_exports_as_a_rung_of_its_own(self):
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                with rung(X2).continued():
                    out(Y2)
            """,
            """
            with rung(X001):
                out(Y001)

            with rung(X002):
                out(Y002)
            """,
        )

    def test_simple_continuation(self):
        """Two independent wires: primary rung + continued rung."""
        _assert_wires_import_as(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                with rung(X2).continued():
                    out(Y2)
            """,
            """
            with rung(X001):
                out(Y001)
            with rung(X002).continued():
                out(Y002)
            """,
        )

    def test_continued_chain(self):
        """Three consecutive continued rungs round-trip as a chain."""
        _assert_wires_import_as(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                with rung(X2).continued():
                    out(Y2)
                with rung(C1).continued():
                    out(Y3)
            """,
            """
            with rung(X001):
                out(Y001)
            with rung(X002).continued():
                out(Y002)
            with rung(C1).continued():
                out(Y003)
            """,
        )

    def test_continuation_with_branch(self):
        """Continued rung with a branch inside it."""
        _assert_wires_import_as(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                with rung(X2).continued():
                    out(Y2)
                    with branch(X3):
                        out(Y3)
            """,
            """
            with rung(X001):
                out(Y001)
            with rung(X002).continued():
                out(Y002)
                with branch(X003):
                    out(Y003)
            """,
        )

    def test_continuation_with_branch_local_or(self):
        """continued() stays stable when the continued rung has branch-local OR."""
        _assert_wires_import_as(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                with rung(X2).continued():
                    with branch(Or(X3, X4)):
                        out(Y2)
            """,
            """
            with rung(X001):
                out(Y001)
            with rung(X002, Or(X003, X004)).continued():
                out(Y002)
            """,
        )

    def test_nested_branch_outputs_preserve_inner_shared_prefix(self):
        """Nested shared prefixes should come back as nested branch() blocks."""
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    with branch(X2):
                        with branch(X3):
                            out(Y1)
                        with branch(X4):
                            out(Y2)
                    with branch(X5):
                        out(Y3)
            """,
            """
            with rung(X001):
                with branch(X002):
                    with branch(X003):
                        out(Y001)
                    with branch(X004):
                        out(Y002)
                with branch(X005):
                    out(Y003)
            """,
        )

    def test_greedy_group_prefix_shrinks_but_stays_nonempty(self):
        """Growing a group shrinks the shared prefix; recursion recovers deeper nesting.

        Outputs: B·C·G, B·C·H, B·E under rung A.
        Pair {1,2} shares [B,C]; triple {1,2,3} shares only [B].
        ``_group_outputs`` absorbs the globally-shared B into the rung
        condition.  The emitter's greedy loop then finds C shared between
        the first two outputs and nests them.
        """
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    with branch(X2, X3, X5):
                        out(Y1)
                    with branch(X2, X3, X6):
                        out(Y2)
                    with branch(X2, X4):
                        out(Y3)
            """,
            """
            with rung(X001, X002):
                with branch(X003):
                    with branch(X005):
                        out(Y001)
                    with branch(X006):
                        out(Y002)
                with branch(X004):
                    out(Y003)
            """,
        )

    def test_greedy_group_disjoint_consecutive_groups(self):
        """Consecutive outputs with disjoint prefixes form separate groups.

        Outputs: B·C (standalone), D·E, D·F under rung A.
        {1,2} share nothing, so output 1 is emitted alone.  Then {2,3}
        share D and are grouped.
        """
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    with branch(X2, X3):
                        out(Y1)
                    with branch(X4, X5):
                        out(Y2)
                    with branch(X4, X6):
                        out(Y3)
            """,
            """
            with rung(X001):
                with branch(X002, X003):
                    out(Y001)
                with branch(X004):
                    with branch(X005):
                        out(Y002)
                    with branch(X006):
                        out(Y003)
            """,
        )

    def test_greedy_group_all_share_single_prefix(self):
        """All outputs share the same single-level prefix — one group.

        Outputs: B·C, B·D, B·E under rung A.
        All three share [B]; ``_group_outputs`` absorbs B into the rung
        condition, leaving C, D, E as flat sibling branches.
        """
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    with branch(X2, X3):
                        out(Y1)
                    with branch(X2, X4):
                        out(Y2)
                    with branch(X2, X5):
                        out(Y3)
            """,
            """
            with rung(X001, X002):
                with branch(X003):
                    out(Y001)
                with branch(X004):
                    out(Y002)
                with branch(X005):
                    out(Y003)
            """,
        )

    def test_greedy_group_four_outputs_two_disjoint_pairs(self):
        """Four outputs forming two independent pairs with different prefixes.

        Outputs: B·C, B·D, E·F, E·G under rung A.
        {1,2} share B; {3,4} share E; {2,3} share nothing.
        Should emit two separate grouped branches.
        """
        _assert_codegen_body(
            """
            with Program() as p:
                with rung(X1):
                    with branch(X2, X3):
                        out(Y1)
                    with branch(X2, X4):
                        out(Y2)
                    with branch(X5, X6):
                        out(Y3)
                    with branch(X5, X7):
                        out(Y4)
            """,
            """
            with rung(X001):
                with branch(X002):
                    with branch(X003):
                        out(Y001)
                    with branch(X004):
                        out(Y002)
                with branch(X005):
                    with branch(X006):
                        out(Y003)
                    with branch(X007):
                        out(Y004)
            """,
        )


class TestStructuredCodegen:
    def _make_nickname_csv(self, tmp_path, records):
        """Helper to write a nickname CSV and return its path."""
        import pyclickplc

        path = tmp_path / "nicknames.csv"
        pyclickplc.write_csv(path, records)
        return path

    def test_flat_tag_codegen_emits_physical_range_metadata(self, tmp_path: Path):
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Pressure = Real("Pressure")

        with Program() as logic:
            with rung(Enable):
                copy(Pressure, Pressure)

        mapping = TagMap({Enable: x[1], Pressure: df[101]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DF", 101): AddressRecord(
                    memory_type="DF",
                    address=101,
                    nickname="Pressure",
                    comment="[link=Enable, approach_to=100, approach_rate=0.3, min=0, max=100, uom=psi]",
                    initial_value="0.0",
                    retentive=True,
                    data_type=DataType.FLOAT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert (
            "Pressure_physical = Physical('Pressure', approach_to=100.0, approach_rate=0.3)" in code
        )
        assert (
            "df.slot(101, name='Pressure', physical=Pressure_physical,"
            " link='Enable', min=0, max=100, uom='psi')"
        ) in code
        assert "Pressure = df[101]" in code

    def test_flat_tag_codegen_emits_choices_and_flags_metadata(self, tmp_path: Path):
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        ConfigOK = Bool("ConfigOK")
        Done = Bool("Done")
        Mode = Int("Mode")

        with Program() as logic:
            with rung(Enable):
                out(Done)
            with rung(ConfigOK):
                copy(Mode, Mode)
            with rung(Mode == 1):
                copy(0, Mode)

        mapping = TagMap(
            {Enable: x[1], ConfigOK: x[2], Done: c[101], Mode: ds[101]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="[external, public]",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("X", 2): AddressRecord(
                    memory_type="X",
                    address=2,
                    nickname="ConfigOK",
                    comment="[readonly]",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 101): AddressRecord(
                    memory_type="C",
                    address=101,
                    nickname="Done",
                    comment="[final]",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("DS", 101): AddressRecord(
                    memory_type="DS",
                    address=101,
                    nickname="Mode",
                    comment="[choices=Off:0|On:1]",
                    initial_value="0",
                    retentive=True,
                    data_type=DataType.INT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "x.slot(1, name='Enable', external=True, public=True)" in code
        assert "x.slot(2, name='ConfigOK', readonly=True)" in code
        assert "c.slot(101, name='Done', final=True)" in code
        assert "ds.slot(101, name='Mode', choices={0: 'Off', 1: 'On'})" in code
        assert "Enable = x[1]" in code
        assert "ConfigOK = x[2]" in code
        assert "Done = c[101]" in code
        assert "Mode = ds[101]" in code
        assert "with rung(Mode == Mode.choice('On')):" in code
        assert "copy(Mode.choice('Off'), Mode)" in code

    def test_udt_codegen_emits_physical_field_metadata(self, tmp_path: Path):
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Motor_running = Bool("Motor1_running")
        Motor_mode = Int("Motor1_mode")

        with Program() as logic:
            with rung(Enable):
                out(Motor_running)

        mapping = TagMap(
            {Enable: x[1], Motor_running: c[102], Motor_mode: ds[101]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("C", 101): AddressRecord(
                    memory_type="C",
                    address=101,
                    nickname="Motor1_cmd",
                    comment="<Motor.cmd:udt />",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 102): AddressRecord(
                    memory_type="C",
                    address=102,
                    nickname="Motor1_running",
                    comment=(
                        "<Motor.running:udt /> "
                        "[external, public, link=cmd, physical=MotorFb, on_delay=T#2ms, off_delay=T#1ms]"
                    ),
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("DS", 101): AddressRecord(
                    memory_type="DS",
                    address=101,
                    nickname="Motor1_mode",
                    comment="<Motor.mode:udt /> [choices=Off:0|On:1]",
                    initial_value="0",
                    retentive=True,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 102): AddressRecord(
                    memory_type="DS",
                    address=102,
                    nickname="Motor2_mode",
                    comment="</Motor.mode:udt>",
                    initial_value="0",
                    retentive=True,
                    data_type=DataType.INT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "MotorFb_physical = Physical('MotorFb', on_delay='T#2ms', off_delay='T#1ms')" in code
        assert (
            "running: Bool = Field(external=True, public=True, "
            "physical=MotorFb_physical, link='cmd')"
        ) in code
        assert "mode: Int = Field(choices={0: 'Off', 1: 'On'})" in code

    def test_project_tags_file_imports_physical_for_metadata(self, tmp_path: Path):
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Pressure = Real("Pressure")

        with Program() as logic:
            with rung(Enable):
                copy(Pressure, Pressure)

        mapping = TagMap({Enable: x[1], Pressure: df[101]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)
        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DF", 101): AddressRecord(
                    memory_type="DF",
                    address=101,
                    nickname="Pressure",
                    comment="[link=Enable, approach_to=100, approach_rate=0.3]",
                    initial_value="0.0",
                    retentive=True,
                    data_type=DataType.FLOAT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        files = ladder_to_pyrung_project(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "Physical" in files["src/plc/tags.py"]
        assert (
            "Pressure_physical = Physical('Pressure', approach_to=100.0, approach_rate=0.3)"
            in files["src/plc/tags.py"]
        )

    def test_named_array_codegen(self, tmp_path: Path):
        """Named array: codegen emits a NamedArray subclass, its call and .map_to()."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Channel_id_1 = Int("Channel1_id")
        Channel_id_2 = Int("Channel2_id")

        with Program() as logic:
            with rung(Enable):
                copy(Channel_id_1, Channel_id_2)

        mapping = TagMap(
            {Enable: x[1], Channel_id_1: ds[101], Channel_id_2: ds[103]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        # Build nickname CSV with named_array metadata
        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 101): AddressRecord(
                    memory_type="DS",
                    address=101,
                    nickname="Channel1_id",
                    comment="<Channel:named_array(2,2)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 102): AddressRecord(
                    memory_type="DS",
                    address=102,
                    nickname="Channel1_val",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 103): AddressRecord(
                    memory_type="DS",
                    address=103,
                    nickname="Channel2_id",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 104): AddressRecord(
                    memory_type="DS",
                    address=104,
                    nickname="Channel2_val",
                    comment="</Channel:named_array(2,2)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "class ChannelType(NamedArray, base_type=Int" in code
        assert "Channel = ChannelType(" in code
        assert "Channel[1].id" in code or "Channel[2].id" in code
        assert "ds.select(" in code
        assert "mapping = TagMap([" in code
        assert "*Channel.map_to(" in code

    def test_named_array_codegen_accepts_sparse_nicknames(self, tmp_path: Path):
        """Sparse named_array nicknames still round-trip through codegen."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Channel_id_1 = Int("Channel1_id")
        Channel_id_2 = Int("Channel2_id")

        with Program() as logic:
            with rung(Enable):
                copy(Channel_id_1, Channel_id_2)

        mapping = TagMap(
            {Enable: x[1], Channel_id_1: ds[101], Channel_id_2: ds[103]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 101): AddressRecord(
                    memory_type="DS",
                    address=101,
                    nickname="Channel1_id",
                    comment="<Channel:named_array(2,2)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 102): AddressRecord(
                    memory_type="DS",
                    address=102,
                    nickname="",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 103): AddressRecord(
                    memory_type="DS",
                    address=103,
                    nickname="Channel2_id",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 104): AddressRecord(
                    memory_type="DS",
                    address=104,
                    nickname="",
                    comment="</Channel:named_array(2,2)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "class ChannelType(NamedArray, base_type=Int, stride=2):" in code
        assert 'Channel = ChannelType("Channel", count=2)' in code
        assert "id = Field(retentive=False)" in code
        assert "Channel[1].id" in code or "Channel[2].id" in code
        assert "val =" not in code
        # The structure call carries its name, so the code needs no source file.
        exec(compile(code, "<generated>", "exec"), {})

    # ---- Per-slot / auto() default round-trip (identity gap) --------------

    def _named_array_id_records(self, id_initials, *, id_retentive=False):
        """Records for a ``Chan`` named_array (fields id, val; stride 2).

        ``id`` gets the given per-instance initial values; ``val`` is all 0.
        """
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        n = len(id_initials)
        records = {
            get_addr_key("X", 1): AddressRecord(
                memory_type="X",
                address=1,
                nickname="Enable",
                comment="",
                initial_value="0",
                retentive=False,
                data_type=DataType.BIT,
            ),
        }
        for i, init in enumerate(id_initials):
            id_addr = 101 + 2 * i
            val_addr = 102 + 2 * i
            open_marker = f"<Chan:named_array({n},2)>" if i == 0 else ""
            close_marker = f"</Chan:named_array({n},2)>" if i == n - 1 else ""
            records[get_addr_key("DS", id_addr)] = AddressRecord(
                memory_type="DS",
                address=id_addr,
                nickname=f"Chan{i + 1}_id",
                comment=open_marker,
                initial_value=str(init),
                retentive=id_retentive,
                data_type=DataType.INT,
            )
            records[get_addr_key("DS", val_addr)] = AddressRecord(
                memory_type="DS",
                address=val_addr,
                nickname=f"Chan{i + 1}_val",
                comment=close_marker,
                initial_value="0",
                retentive=False,
                data_type=DataType.INT,
            )
        return records

    def _codegen_named_array_ids(self, tmp_path, id_initials, *, id_retentive=False, validate=True):
        """Emit pyrung source for a ``Chan`` named_array with the given id initials."""
        Enable = Bool("Enable")
        Chan_id_1 = Int("Chan1_id")
        Chan_id_2 = Int("Chan2_id")

        # Reference two id tags so the array's base type is imported by codegen.
        with Program() as logic:
            with rung(Enable):
                copy(Chan_id_1, Chan_id_2)

        mapping = TagMap(
            {Enable: x[1], Chan_id_1: ds[101], Chan_id_2: ds[103]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)
        nick_path = self._make_nickname_csv(
            tmp_path, self._named_array_id_records(id_initials, id_retentive=id_retentive)
        )
        return ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path, validate=validate)

    def _tags_file_named_array_ids_project(self, tmp_path, id_initials):
        """Emit the multi-file project's ``tags.py`` for a ``Chan`` named_array."""
        Enable = Bool("Enable")
        Chan_id_1 = Int("Chan1_id")
        Chan_id_2 = Int("Chan2_id")

        with Program() as logic:
            with rung(Enable):
                copy(Chan_id_1, Chan_id_2)

        mapping = TagMap(
            {Enable: x[1], Chan_id_1: ds[101], Chan_id_2: ds[103]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)
        nick_path = self._make_nickname_csv(tmp_path, self._named_array_id_records(id_initials))
        files = ladder_to_pyrung_project(csv_dir, nickname_csv=nick_path)
        return files["src/plc/tags.py"]

    def _reconstruct_ids(self, code, count):
        """Exec generated code and return the default of each Chan.id tag."""
        ns = exec_with_source(code)
        chan = ns["Chan"]
        return [chan._blocks["id"][i].default for i in range(1, count + 1)]

    def test_named_array_auto_default_sequence(self, tmp_path: Path):
        """Divergent 1..N id defaults compress to auto() and reconstruct exactly."""
        code = self._codegen_named_array_ids(tmp_path, [1, 2, 3])
        assert "id = Field(retentive=False, default=auto())" in code
        assert "Chan.id.slot(" not in code  # clean run needs no per-slot lines
        assert self._reconstruct_ids(code, 3) == [1, 2, 3]

    def test_named_array_auto_start_step(self, tmp_path: Path):
        """Non-1/1 arithmetic run emits auto(start=, step=)."""
        code = self._codegen_named_array_ids(tmp_path, [5, 7, 9])
        assert "id = Field(retentive=False, default=auto(start=5, step=2))" in code
        assert self._reconstruct_ids(code, 3) == [5, 7, 9]

    def test_named_array_hybrid_auto_with_deviant(self, tmp_path: Path):
        """Clean run with a lone deviant emits auto() + one per-slot override."""
        code = self._codegen_named_array_ids(tmp_path, [1, 2, 99])
        assert "id = Field(retentive=False, default=auto())" in code
        assert "Chan.id.slot(3, default=99)" in code
        assert self._reconstruct_ids(code, 3) == [1, 2, 99]

    def test_named_array_non_arithmetic_per_slot_defaults(self, tmp_path: Path):
        """Non-arithmetic defaults fall back to scalar base + per-slot overrides (no auto)."""
        code = self._codegen_named_array_ids(tmp_path, [7, 7, 3])
        assert "id = Field(retentive=False, default=7)" in code
        assert "auto(" not in code
        assert "Chan.id.slot(3, default=3)" in code
        assert self._reconstruct_ids(code, 3) == [7, 7, 3]

    def test_project_tags_file_imports_auto(self, tmp_path: Path):
        """Multi-file project tags.py that emits auto() must import it (regression).

        The single-file emitter imported ``auto`` for structure defaults, but the
        project-mode ``_emit_tags_imports`` did not — so a generated ``tags.py``
        raised ``NameError: name 'auto' is not defined`` on import/exec.
        """
        tags = self._tags_file_named_array_ids_project(tmp_path, [1, 2, 3])
        assert "default=auto()" in tags
        import_line = next(ln for ln in tags.splitlines() if ln.startswith("from pyrung import"))
        imported = {
            name.strip() for name in import_line.removeprefix("from pyrung import").split(",")
        }
        assert "auto" in imported
        # The tags file must exec cleanly on its own (no NameError for auto).
        exec_with_source(tags)

    def test_named_array_retentive_divergence_not_reconstructed(self, tmp_path: Path):
        """Retentive fields drop power-on defaults; validate does not flag the loss."""
        # Divergent source initials on a retentive field — pyrung's model discards
        # them, so codegen emits no default and validate=True must not raise.
        code = self._codegen_named_array_ids(tmp_path, [1, 2, 3], id_retentive=True)
        assert "id = Field()" in code
        assert "auto(" not in code
        assert "Chan.id.slot(" not in code
        assert self._reconstruct_ids(code, 3) == [0, 0, 0]

    def test_validate_catches_default_collapse(self, tmp_path: Path, monkeypatch):
        """validate=True raises when the emitted representation drops source values."""
        # Force the pre-fix collapse: field default = slot-1 value, no overrides.
        monkeypatch.setattr(
            "pyrung.click.codegen.collector._summarize_field_defaults",
            lambda defaults, *, type_name, retentive: (defaults[0] if defaults else None, {}),
        )
        with pytest.raises(CodegenIdentityError, match=r"DS103 \(Chan2_id\)"):
            self._codegen_named_array_ids(tmp_path, [1, 2, 3], validate=True)
        # validate=False bypasses the check (still collapses, but does not raise).
        code = self._codegen_named_array_ids(tmp_path, [1, 2, 3], validate=False)
        assert self._reconstruct_ids(code, 3) == [1, 1, 1]

    def test_format_default_unit(self):
        """_format_default renders AutoDefault as auto(...); scalars unchanged."""
        from pyrung.click.codegen.emitter import _format_default
        from pyrung.core.structure import AutoDefault

        assert _format_default(AutoDefault(start=1, step=1)) == "auto()"
        assert _format_default(AutoDefault(start=5, step=2)) == "auto(start=5, step=2)"
        assert _format_default(AutoDefault(start=1, step=3)) == "auto(step=3)"
        assert _format_default(AutoDefault(start=4, step=1)) == "auto(start=4)"
        assert _format_default(7) == "7"
        assert _format_default("x") == "'x'"

    def test_named_array_single_field_not_duplicated_as_block(self, tmp_path: Path):
        """A count=1 single-field named_array must not also emit a plain block.

        Its field maps as one block entry; re-emitting it as a plain block would
        map the same hardware twice and raise a duplicate-name conflict on exec.
        """
        from pyrung.core import NamedArray

        class ArrType(NamedArray, base_type=Int):
            f0 = 0

        Enable = Bool("Enable")
        runtime = ArrType("Arr")

        with Program(strict=False) as logic:
            with rung(Enable):
                copy(runtime[1].f0, runtime[1].f0)

        mapping = TagMap(
            [Enable.map_to(x[1]), *runtime.map_to(ds.select(100, 100))],
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)
        nick_path = tmp_path / "nicknames.csv"
        mapping.to_nickname_file(nick_path)

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert 'Block("Arr.f0"' not in code  # no phantom duplicate plain block
        ns = exec_with_source(code)  # must not raise a hardware-address conflict
        assert "mapping" in ns

    def test_udt_codegen(self, tmp_path: Path):
        """UDT: codegen emits a UDT subclass, its call and .map_to()."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Motor_running = Bool("Motor1_running")
        Motor_speed = Int("Motor1_speed")

        with Program() as logic:
            with rung(Enable):
                out(Motor_running)

        mapping = TagMap(
            {Enable: x[1], Motor_running: c[101], Motor_speed: ds[1001]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 1001): AddressRecord(
                    memory_type="DS",
                    address=1001,
                    nickname="Motor1_speed",
                    comment="<Motor.speed:udt>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 1002): AddressRecord(
                    memory_type="DS",
                    address=1002,
                    nickname="Motor2_speed",
                    comment="</Motor.speed:udt>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("C", 101): AddressRecord(
                    memory_type="C",
                    address=101,
                    nickname="Motor1_running",
                    comment="<Motor.running:udt>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 102): AddressRecord(
                    memory_type="C",
                    address=102,
                    nickname="Motor2_running",
                    comment="</Motor.running:udt>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "class MotorType(UDT):" in code
        assert "Motor = MotorType(" in code
        assert "Motor[1].running" in code
        assert "mapping = TagMap([" in code
        assert "Motor.running.map_to(" in code
        assert "Motor.speed.map_to(" in code

    def test_udt_field_range_codegen_uses_structure_not_plain_block(self, tmp_path: Path):
        """A range that exactly matches one UDT field should stay structured."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Bits = Block("Bits", TagType.BOOL, 1, 10)

        with Program() as logic:
            with rung(Enable):
                reset(Bits.select(1, 10))

        mapping = TagMap({Enable: x[1], Bits: c.select(1031, 1040)}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("C", 1031): AddressRecord(
                    memory_type="C",
                    address=1031,
                    nickname="Sts1_TagBitsA",
                    comment="<Sts.TagBitsA:udt>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 1040): AddressRecord(
                    memory_type="C",
                    address=1040,
                    nickname="Sts10_TagBitsA",
                    comment="</Sts.TagBitsA:udt>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "class StsType(UDT):" in code
        assert 'Sts = StsType("Sts", count=10)' in code
        assert "TagBitsA: Bool = False" in code
        assert "Sts.TagBitsA.map_to(c.select(1031, 1040))" in code
        assert "reset(Sts.TagBitsA.select(1, 10))" in code
        assert 'C1031_to_C1040 = Block("C1031_to_C1040"' not in code

    def test_plain_block_range_codegen_uses_full_block_and_aliases(self, tmp_path: Path):
        """Plain named blocks become first-class Blocks with used slot aliases."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Bits = Block("Bits", TagType.BOOL, 1, 3)

        with Program() as logic:
            with rung(Enable):
                out(Bits[1])
                reset(Bits.select(1, 3))

        mapping = TagMap({Enable: x[1], Bits: c.select(1004, 1006)}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("C", 1001): AddressRecord(
                    memory_type="C",
                    address=1001,
                    nickname="",
                    comment="<CmdTagBits:block>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 1004): AddressRecord(
                    memory_type="C",
                    address=1004,
                    nickname="Cmd_Mode_Production",
                    comment="[external, final, public, on_delay=T#2ms]",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 1019): AddressRecord(
                    memory_type="C",
                    address=1019,
                    nickname="",
                    comment="</CmdTagBits:block>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert 'CmdTagBits = Block("CmdTagBits", TagType.BOOL, 1, 19)' in code
        assert (
            "Cmd_Mode_Production_physical = Physical('Cmd_Mode_Production', on_delay='T#2ms')"
            in code
        )
        assert (
            "CmdTagBits.slot(4, name='Cmd_Mode_Production', external=True, final=True, "
            "public=True, physical=Cmd_Mode_Production_physical)"
        ) in code
        assert "Cmd_Mode_Production = CmdTagBits[4]" in code
        assert "out(Cmd_Mode_Production)" in code
        assert "reset(CmdTagBits.select(4, 6))" in code
        assert "CmdTagBits: c.select(1001, 1019)" in code
        assert 'Bool("Cmd_Mode_Production")' not in code

    def test_indirectly_read_block_is_still_reconstructed(self, tmp_path: Path):
        """A block only ever read through ``dh[idx]`` still reaches tags.py.

        Its registers never appear as literal operands, so a usage-driven pass
        dropped the whole block — losing the nicknames *and* the initial values
        that make it a config table.
        """
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Idx = Int("Idx")
        Out = Int("Out")

        with Program() as logic:
            with rung():
                copy(dh[Idx], Out)

        mapping = TagMap({Idx: ds[1], Out: ds[2]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        def _dh(address: int, nickname: str, comment: str, initial: str) -> AddressRecord:
            return AddressRecord(
                memory_type="DH",
                address=address,
                nickname=nickname,
                comment=comment,
                initial_value=initial,
                retentive=False,
                data_type=DataType.HEX,
            )

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DH", 200): _dh(200, "", "<ModeCfg:block>", "0"),
                get_addr_key("DH", 201): _dh(201, "Cfg_Prod", "", "0000"),
                get_addr_key("DH", 202): _dh(202, "Cfg_Maint", "", "1BE4"),
                get_addr_key("DH", 203): _dh(203, "Cfg_Manual", "</ModeCfg:block>", "1FFF"),
                get_addr_key("DS", 1): AddressRecord(
                    memory_type="DS",
                    address=1,
                    nickname="Idx",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 2): AddressRecord(
                    memory_type="DS",
                    address=2,
                    nickname="Out",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert 'ModeCfg = Block("ModeCfg", TagType.WORD, 1, 4)' in code
        assert "ModeCfg.slot(2, name='Cfg_Prod')" in code
        assert "ModeCfg.slot(3, name='Cfg_Maint', default=7140)" in code
        assert "ModeCfg.slot(4, name='Cfg_Manual', default=8191)" in code
        assert "ModeCfg: dh.select(200, 203)" in code
        assert 'C1004_to_C1006 = Block("C1004_to_C1006"' not in code

    def test_plain_block_explicit_start_uses_logical_indices(self, tmp_path: Path):
        """Explicit plain-block starts should preserve logical slot numbering."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Bits = Block("Bits", TagType.BOOL, 1, 3)

        with Program() as logic:
            with rung(Enable):
                reset(Bits.select(1, 3))

        mapping = TagMap({Enable: x[1], Bits: c.select(1004, 1006)}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("C", 1001): AddressRecord(
                    memory_type="C",
                    address=1001,
                    nickname="",
                    comment="<CmdTagBits:block(10)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 1019): AddressRecord(
                    memory_type="C",
                    address=1019,
                    nickname="",
                    comment="</CmdTagBits:block(10)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert 'CmdTagBits = Block("CmdTagBits", TagType.BOOL, 10, 28)' in code
        assert "reset(CmdTagBits.select(13, 15))" in code

    def test_raw_range_codegen_inlines_hardware_bank_without_helper(self, tmp_path: Path):
        """Unnamed raw windows should use bank .select() inline, not helper Blocks."""
        Enable = Bool("Enable")
        Bits = Block("Bits", TagType.BOOL, 1, 3)

        with Program() as logic:
            with rung(Enable):
                reset(Bits.select(1, 3))

        mapping = TagMap({Enable: x[1], Bits: c.select(1004, 1006)}, include_system=False)
        _assert_generated_code(
            ladder_to_pyrung(pyrung_to_ladder(logic, mapping)),
            """
            \"\"\"Auto-generated pyrung program from laddercodec CSV.\"\"\"

            from pyrung import Program, rung, reset
            from pyrung.click import ClickBlocks, TagMap
            x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

            # --- Tags ---
            X001 = x[1]

            # --- Tag Map ---
            mapping = TagMap({})

            # --- Program ---
            with Program() as logic:
                with rung(X001):
                    reset(c.select(1004, 1006))

            """,
        )

    def test_dense_named_array_backing_range_codegen_uses_instance_select(self, tmp_path: Path):
        """Dense named_array backing windows should rewrite to instance_select()."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Window = Block("Window", TagType.INT, 1, 4)

        with Program() as logic:
            with rung(Enable):
                fill(0, Window.select(1, 4))

        mapping = TagMap({Enable: x[1], Window: ds.select(501, 504)}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 501): AddressRecord(
                    memory_type="DS",
                    address=501,
                    nickname="Channel1_id",
                    comment="<Channel:named_array(2,2)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 502): AddressRecord(
                    memory_type="DS",
                    address=502,
                    nickname="Channel1_val",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 503): AddressRecord(
                    memory_type="DS",
                    address=503,
                    nickname="Channel2_id",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 504): AddressRecord(
                    memory_type="DS",
                    address=504,
                    nickname="Channel2_val",
                    comment="</Channel:named_array(2,2)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "class ChannelType(NamedArray, base_type=Int, stride=2):" in code
        assert 'Channel = ChannelType("Channel", count=2)' in code
        assert "fill(0, Channel.instance_select(1, 2))" in code

    def test_sparse_named_array_backing_range_uses_instance_select(self, tmp_path: Path):
        """Named_array windows with stride gaps should rewrite to instance_select()."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Window = Block("Window", TagType.INT, 1, 6)

        with Program() as logic:
            with rung(Enable):
                fill(0, Window.select(1, 6))

        mapping = TagMap({Enable: x[1], Window: ds.select(501, 506)}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 501): AddressRecord(
                    memory_type="DS",
                    address=501,
                    nickname="Sensor1_raw",
                    comment="<Sensor:named_array(2,3)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 502): AddressRecord(
                    memory_type="DS",
                    address=502,
                    nickname="Sensor1_scaled",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 503): AddressRecord(
                    memory_type="DS",
                    address=503,
                    nickname="",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 504): AddressRecord(
                    memory_type="DS",
                    address=504,
                    nickname="Sensor2_raw",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 505): AddressRecord(
                    memory_type="DS",
                    address=505,
                    nickname="Sensor2_scaled",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 506): AddressRecord(
                    memory_type="DS",
                    address=506,
                    nickname="",
                    comment="</Sensor:named_array(2,3)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "class SensorType(NamedArray, base_type=Int, stride=3):" in code
        assert 'Sensor = SensorType("Sensor", count=2)' in code
        assert "fill(0, Sensor.instance_select(1, 2))" in code

    def test_partial_named_array_range_gets_comment(self, tmp_path: Path):
        """Sub-instance range within a named_array emits raw select with comment."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Window = Block("Window", TagType.INT, 1, 4)

        with Program() as logic:
            with rung(Enable):
                fill(0, Window.select(2, 3))

        mapping = TagMap({Enable: x[1], Window: ds.select(501, 504)}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 501): AddressRecord(
                    memory_type="DS",
                    address=501,
                    nickname="Channel1_id",
                    comment="<Channel:named_array(2,2)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 502): AddressRecord(
                    memory_type="DS",
                    address=502,
                    nickname="Channel1_val",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 503): AddressRecord(
                    memory_type="DS",
                    address=503,
                    nickname="Channel2_id",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 504): AddressRecord(
                    memory_type="DS",
                    address=504,
                    nickname="Channel2_val",
                    comment="</Channel:named_array(2,2)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "ds.select(502, 503)" in code
        assert "# Channel: val..id" in code

    def test_bare_block_marker_stays_raw_and_imports_tags(self, tmp_path: Path):
        """Bare block markers should be grouping-only and not reconstruct semantics."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Bits = Block("Bits", TagType.BOOL, 1, 3)

        with Program() as logic:
            with rung(Enable):
                out(Bits[1])
                reset(Bits.select(1, 3))

        mapping = TagMap({Enable: x[1], Bits: c.select(1004, 1006)}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("C", 1001): AddressRecord(
                    memory_type="C",
                    address=1001,
                    nickname="",
                    comment="<CmdTagBits>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 1004): AddressRecord(
                    memory_type="C",
                    address=1004,
                    nickname="Cmd_Mode_Production",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 1019): AddressRecord(
                    memory_type="C",
                    address=1019,
                    nickname="",
                    comment="</CmdTagBits>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "c.slot(1004, name='Cmd_Mode_Production')" in code
        assert "Cmd_Mode_Production = c[1004]" in code
        assert "out(Cmd_Mode_Production)" in code
        assert "reset(c.select(1004, 1006))" in code
        assert 'CmdTagBits = Block("CmdTagBits"' not in code
        assert "Cmd_Mode_Production = CmdTagBits[4]" not in code

    def test_bare_dotted_marker_stays_raw_and_imports_tags(self, tmp_path: Path):
        """Bare dotted markers should stay grouping-only and not reconstruct UDTs."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Config_timeout = Int("Config1_timeout")

        with Program() as logic:
            with rung(Enable):
                copy(Config_timeout, Config_timeout)

        mapping = TagMap({Enable: x[1], Config_timeout: ds[301]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 301): AddressRecord(
                    memory_type="DS",
                    address=301,
                    nickname="Config1_timeout",
                    comment="<Config.timeout />",
                    initial_value="100",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("C", 201): AddressRecord(
                    memory_type="C",
                    address=201,
                    nickname="Config1_enabled",
                    comment="<Config.enabled />",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert (
            "ds.slot(301, name='Config1_timeout', retentive=False, default=100, "
            "comment_extra='<Config.timeout />')" in code
        )
        assert "Config1_timeout = ds[301]" in code
        assert "(UDT):" not in code
        assert "copy(Config1_timeout, Config1_timeout)" in code

    def test_mixed_structured_and_flat(self, tmp_path: Path):
        """Mixed: some tags in structures, some flat → both coexist."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Ch_id = Int("Channel1_id")
        Flat = Int("FlatTag")

        with Program() as logic:
            with rung(Enable):
                copy(Ch_id, Flat)

        mapping = TagMap(
            {Enable: x[1], Ch_id: ds[101], Flat: ds[200]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 101): AddressRecord(
                    memory_type="DS",
                    address=101,
                    nickname="Channel1_id",
                    comment="<Channel:named_array(1,2)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 102): AddressRecord(
                    memory_type="DS",
                    address=102,
                    nickname="Channel1_val",
                    comment="</Channel:named_array(1,2)>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 200): AddressRecord(
                    memory_type="DS",
                    address=200,
                    nickname="FlatTag",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        # Should have both structure and flat tags
        assert "class ChannelType(NamedArray, base_type=Int" in code
        assert "Channel = ChannelType(" in code
        assert "ds.slot(200, name='FlatTag', retentive=False)" in code
        assert "FlatTag = ds[200]" in code

    def test_singleton_structure_no_index(self, tmp_path: Path):
        """Singleton structure (count=1) → no instance index in references."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Config_timeout = Int("Config1_timeout")

        with Program() as logic:
            with rung(Enable):
                copy(Config_timeout, Config_timeout)

        mapping = TagMap(
            {Enable: x[1], Config_timeout: ds[301]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 301): AddressRecord(
                    memory_type="DS",
                    address=301,
                    nickname="Config1_timeout",
                    comment="<Config.timeout:udt />",
                    initial_value="100",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("C", 201): AddressRecord(
                    memory_type="C",
                    address=201,
                    nickname="Config1_enabled",
                    comment="<Config.enabled:udt />",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        # Singleton → should use Config.timeout not Config[1].timeout
        assert "Config.timeout" in code
        assert "Config[1]" not in code

    def test_nickname_csv_preserves_custom_non_reserved_sc_sd_aliases(self, tmp_path: Path):
        """Custom SC/SD nicknames should import for non-reserved system addresses."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        ModeReady = Bool("ModeReady")
        RecipeShadow = Int("RecipeShadow")
        Mirror = Int("Mirror")

        with Program() as logic:
            with rung(ModeReady):
                copy(RecipeShadow, Mirror)

        mapping = TagMap(
            {ModeReady: sc[20], RecipeShadow: sd[91], Mirror: ds[1]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("SC", 20): AddressRecord(
                    memory_type="SC",
                    address=20,
                    nickname="ModeReady",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("SD", 91): AddressRecord(
                    memory_type="SD",
                    address=91,
                    nickname="RecipeShadow",
                    comment="",
                    initial_value="123",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 1): AddressRecord(
                    memory_type="DS",
                    address=1,
                    nickname="Mirror",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "sc.slot(20, name='ModeReady')" in code
        assert "sd.slot(91, name='RecipeShadow', default=123)" in code
        assert "ds.slot(1, name='Mirror', retentive=False)" in code
        assert "ModeReady = sc[20]" in code
        assert "RecipeShadow = sd[91]" in code
        assert "Mirror = ds[1]" in code
        assert "with rung(ModeReady):" in code
        assert "copy(RecipeShadow, Mirror)" in code
        assert "system.rtc.year2" not in code

    def test_retentive_tag_suppresses_initial_value(self, tmp_path: Path):
        """Retentive registers use type default, not CSV initial_value."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        UnitMode = Int("C_UnitMode")
        StepCount = Int("StepCount")
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                copy(UnitMode, StepCount)

        mapping = TagMap(
            {Enable: x[1], UnitMode: ds[1], StepCount: ds[2]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 1): AddressRecord(
                    memory_type="DS",
                    address=1,
                    nickname="C_UnitMode",
                    comment="",
                    initial_value="5",
                    retentive=True,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 2): AddressRecord(
                    memory_type="DS",
                    address=2,
                    nickname="StepCount",
                    comment="",
                    initial_value="10",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        # Retentive DS1: initial_value=5 suppressed → no default= kwarg
        assert "ds.slot(1, name='C_UnitMode')" in code
        assert "C_UnitMode = ds[1]" in code
        assert "default=5" not in code
        # Non-retentive DS2: initial_value=10 preserved
        assert "ds.slot(2, name='StepCount', retentive=False, default=10)" in code
        assert "StepCount = ds[2]" in code

    def test_unnamed_row_configuration_is_emitted_for_indirect_read(self, tmp_path: Path):
        """An unnamed configured CSV cell remains available through indirect addressing."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        from pyrung import PLC

        Pointer = Int("Pointer")
        Result = Int("Result")

        with Program(strict=False) as logic:
            with rung():
                copy(ds[Pointer], Result)

        mapping = TagMap({Pointer: ds[1], Result: ds[2]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 1): AddressRecord(
                    memory_type="DS",
                    address=1,
                    nickname="Pointer",
                    comment="",
                    initial_value="820",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 2): AddressRecord(
                    memory_type="DS",
                    address=2,
                    nickname="Result",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 820): AddressRecord(
                    memory_type="DS",
                    address=820,
                    nickname="",
                    comment="",
                    initial_value="25",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 821): AddressRecord(
                    memory_type="DS",
                    address=821,
                    nickname="",
                    comment="",
                    initial_value="99",
                    retentive=True,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 822): AddressRecord(
                    memory_type="DS",
                    address=822,
                    nickname="",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 823): AddressRecord(
                    memory_type="DS",
                    address=823,
                    nickname="",
                    comment="Indirect table note",
                    initial_value="0",
                    retentive=True,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 824): AddressRecord(
                    memory_type="DS",
                    address=824,
                    nickname="",
                    comment="",
                    initial_value="0",
                    retentive=True,
                    data_type=DataType.INT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        assert "ds.slot(820, retentive=False, default=25)" in code
        assert "ds.slot(821, default=99)" not in code
        assert "ds.slot(822, retentive=False)" in code
        assert "ds.slot(822, retentive=False, default=0)" not in code
        assert "ds.slot(823, comment='Indirect table note')" in code
        assert "ds.slot(824" not in code
        assert "DS820 =" not in code

        namespace = exec_with_source(code)
        assert namespace["ds"].slot(820).retentive is False
        assert namespace["ds"].slot(823).comment == "Indirect table note"
        plc = PLC(namespace["logic"])
        plc.step()
        assert plc.current_state.tags[namespace["Result"].name] == 25

    def test_retentive_block_slot_suppresses_initial_value(self, tmp_path: Path):
        """Retentive block slots use type default, not CSV initial_value."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Mode = Int("Mode")

        with Program() as logic:
            with rung(Enable):
                copy(Mode, Mode)

        mapping = TagMap({Enable: x[1], Mode: ds[1]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 1): AddressRecord(
                    memory_type="DS",
                    address=1,
                    nickname="Modes_current",
                    comment="<Modes:block>",
                    initial_value="3",
                    retentive=True,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 2): AddressRecord(
                    memory_type="DS",
                    address=2,
                    nickname="Modes_target",
                    comment="</Modes:block>",
                    initial_value="0",
                    retentive=True,
                    data_type=DataType.INT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        # Retentive block: initial_value=3 on slot 1 suppressed
        assert "default=3" not in code
        assert "retentive=True" in code

    def test_retentive_udt_field_suppresses_initial_value(self, tmp_path: Path):
        """Retentive UDT fields use type default, not CSV initial_value."""
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Motor_mode = Int("Motor1_mode")

        with Program() as logic:
            with rung(Enable):
                copy(Motor_mode, Motor_mode)

        mapping = TagMap({Enable: x[1], Motor_mode: ds[101]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv_out"
        bundle.write(csv_dir)

        nick_path = self._make_nickname_csv(
            tmp_path,
            {
                get_addr_key("DS", 101): AddressRecord(
                    memory_type="DS",
                    address=101,
                    nickname="Motor1_mode",
                    comment="<Motor.mode:udt>",
                    initial_value="7",
                    retentive=True,
                    data_type=DataType.INT,
                ),
                get_addr_key("DS", 102): AddressRecord(
                    memory_type="DS",
                    address=102,
                    nickname="Motor2_mode",
                    comment="</Motor.mode:udt>",
                    initial_value="7",
                    retentive=True,
                    data_type=DataType.INT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        code = ladder_to_pyrung(csv_dir / "main.csv", nickname_csv=nick_path)

        # Retentive UDT field: initial_value=7 suppressed
        assert "default=7" not in code
        assert "mode: Int = Field()" in code


class TestNop:
    """Test NOP / empty rung codegen and round-trip."""

    def test_empty_rung_codegen_emits_pass(self):
        """Empty (pass) rung survives program → CSV NOP → codegen → exec → CSV₂."""
        _assert_codegen_program_body(
            """
            comment("Section header")
            with rung():
                pass
            with rung(X1):
                out(Y1)
            """,
            """
            comment('Section header')
            with rung():
                pass

            with rung(X001):
                out(Y001)
            """,
        )

    def test_explicit_nop_codegen_normalizes_to_pass(self):
        """Explicit nop() rung survives round-trip via NOP in CSV."""
        _assert_codegen_program_body(
            """
            comment("Explicit NOP")
            with rung():
                nop()
            with rung(X1):
                out(Y1)
            """,
            """
            comment('Explicit NOP')
            with rung():
                pass

            with rung(X001):
                out(Y001)
            """,
        )

    def test_bare_text_rejected(self, tmp_path: Path):
        """Unknown bare text in AF column raises ValueError."""
        from pyrung.click.codegen.emitter import _render_af_token
        from pyrung.click.codegen.models import _OperandCollection

        collection = _OperandCollection()
        with pytest.raises(
            ValueError, match="is not an instruction or an operand that pyrung knows"
        ):
            _render_af_token("BOGUS", collection, None)

    def test_blank_raw_rung_preserved_as_pass(self):
        """A raw blank rung should survive import as an explicit pass rung."""
        from pyrung.click.ladder.types import LadderBundle

        header = (
            "marker",
            *tuple(
                [chr(ord("A") + i) for i in range(26)] + [f"A{chr(ord('A') + i)}" for i in range(5)]
            ),
            "AF",
        )
        bundle = LadderBundle(
            main_rows=(
                header,
                tuple(_make_row("R", {})),
                tuple(_contact_row("R", "X001", "out(Y001)")),
            ),
            subroutine_rows=(),
        )

        body = _strip_codegen_program_body(ladder_to_pyrung(bundle))
        assert body == normalize_pyrung(
            textwrap.dedent(
                """
            with rung():
                pass

            with rung(X001):
                out(Y001)
            """
            )
        )

    def test_partial_rung_without_output_fails_loudly(self):
        """A rung with conditions but no completed output object should be rejected."""
        from pyrung.click.ladder.types import LadderBundle

        header = (
            "marker",
            *tuple(
                [chr(ord("A") + i) for i in range(26)] + [f"A{chr(ord('A') + i)}" for i in range(5)]
            ),
            "AF",
        )
        bundle = LadderBundle(
            main_rows=(
                header,
                tuple(_make_row("R", {0: "X001"})),
            ),
            subroutine_rows=(),
        )

        with pytest.raises(ValueError, match="no path joins the left rail to an output"):
            ladder_to_pyrung(bundle)

    def test_render_pin_rejects_lossy_flat_conditions(self):
        """Pins must not truncate multi-token conditions down to the first token."""
        from pyrung.click.codegen.emitter import _render_pin
        from pyrung.click.codegen.models import _OperandCollection, _PinInfo

        pin = _PinInfo(
            name="reset",
            arg="",
            conditions=["X001", "X002"],
            condition_tree=None,
        )

        with pytest.raises(ValueError, match="cannot be rendered losslessly"):
            _render_pin(pin, _OperandCollection(), None)


class TestIndexedMarkerImport:
    """Import CSVs with Rn (numbered) markers."""

    def _make_header(self) -> tuple[str, ...]:
        return (
            "marker",
            *tuple(
                [chr(ord("A") + i) for i in range(26)] + [f"A{chr(ord('A') + i)}" for i in range(5)]
            ),
            "AF",
        )

    def test_parse_rows_accepts_numbered_markers(self):
        from pyrung.click.codegen.parser import _parse_rows

        rows = [
            list(self._make_header()),
            list(_contact_row("R1", "X001", "out(Y001)")),
            list(_contact_row("R2", "X002", "out(Y002)")),
        ]
        parsed = _parse_rows(rows)
        assert len(parsed) == 2

    def test_parse_rows_accepts_bare_and_numbered_markers(self):
        from pyrung.click.codegen.parser import _parse_rows

        rows = [
            list(self._make_header()),
            list(_contact_row("R", "X001", "out(Y001)")),
            list(_contact_row("R5", "X002", "out(Y002)")),
        ]
        parsed = _parse_rows(rows)
        assert len(parsed) == 2

    def test_ladder_to_pyrung_accepts_indexed_bundle(self):
        from pyrung.click.ladder.types import LadderBundle

        bundle = LadderBundle(
            main_rows=(
                self._make_header(),
                tuple(_contact_row("R1", "X001", "out(Y001)")),
                tuple(_contact_row("R2", "X002", "out(Y002)")),
            ),
            subroutine_rows=(),
        )
        code = ladder_to_pyrung(bundle)
        assert "out(X001)" in code or "out(Y001)" in code

    def test_round_trip_with_index(self, tmp_path: Path):
        Enable = Bool("Enable")
        Output = Bool("Output")
        with Program() as logic:
            with rung(Enable):
                out(Output)
        mapping = TagMap({Enable: x[1], Output: y[1]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping, index=True)

        markers = [row[0] for row in bundle.main_rows[1:]]
        assert markers[0] == "R1"
        assert markers[1] == "R2"  # end()

        code = ladder_to_pyrung(bundle)
        assert "out(Y001)" in code

    def test_project_index_annotates_rungs(self):
        from pyrung.click.ladder.types import LadderBundle

        bundle = LadderBundle(
            main_rows=(
                self._make_header(),
                tuple(_contact_row("R", "X001", "out(Y001)")),
                tuple(_contact_row("R", "X002", "out(Y002)")),
                tuple(_make_row("R", {}, "out(Y003)")),
            ),
            subroutine_rows=(),
        )
        files = ladder_to_pyrung_project(bundle, index=True)
        main = files["src/plc/main.py"]
        assert "with rung(X001):  # R1" in main
        assert "with rung(X002):  # R2" in main
        assert "with rung():  # R3" in main

    def test_project_index_false_no_annotations(self):
        from pyrung.click.ladder.types import LadderBundle

        bundle = LadderBundle(
            main_rows=(
                self._make_header(),
                tuple(_contact_row("R", "X001", "out(Y001)")),
            ),
            subroutine_rows=(),
        )
        files = ladder_to_pyrung_project(bundle, index=False)
        assert "# R" not in files["src/plc/main.py"]


class TestMapBeforeProgram:
    """The generated code maps before it builds the program, so a text compare reads the hardware."""

    @pytest.mark.parametrize(
        ("addr", "lit", "expected"),
        [
            (13, "AB", ["Rec3_a", "Rec1_b"]),
            (2, "XY", ["Padded1_b", "TXT3"]),
        ],
    )
    def test_text_window_round_trips_with_no_finding(self, tmp_path, addr, lit, expected):
        from pyrung.click.validation import CLK_TEXT_WINDOW_NOT_CONTIGUOUS, validate_click_program
        from pyrung.core import UDT, Char, NamedArray
        from pyrung.core.condition import AllCondition

        class PaddedType(NamedArray, base_type=Char, stride=3):
            a = ""
            b = ""

        Padded = PaddedType(count=2)

        class RecType(UDT):
            a: Char
            b: Char

        Rec = RecType(count=3)

        blocks = ClickBlocks()
        src_map = TagMap(
            [
                *Padded.map_to(blocks.txt.select(1, 6)),
                Rec.a.map_to(blocks.txt.select(11, 13)),
                Rec.b.map_to(blocks.txt.select(14, 16)),
                Bool("Hit").map_to(blocks.c[1]),
            ],
            include_system=False,
        )
        nick = tmp_path / "Address.csv"
        src_map.to_nickname_file(nick)

        hit = Bool("Hit")
        with Program(strict=False) as prog:
            with rung(blocks.txt[addr] == lit):
                out(hit)
        bundle = pyrung_to_ladder(prog, TagMap({hit: blocks.c[1]}, include_system=False))
        source = ladder_to_pyrung(bundle, nickname_csv=nick)
        assert source.index("mapping = TagMap") < source.index("with Program")

        ns: dict = {}
        exec_with_source(source, ns)
        cond = ns["logic"].rungs[0]._conditions[0]
        assert isinstance(cond, AllCondition)
        assert [c.tag.name for c in cond.conditions][:1] == expected[:1]
        assert [c.tag.name for c in cond.conditions][1] == expected[1]
        report = validate_click_program(ns["logic"], ns["mapping"], mode="strict")
        assert [f for f in report.errors if f.code == CLK_TEXT_WINDOW_NOT_CONTIGUOUS] == []


def _write_one_register_send(main: Path) -> None:
    """Replace the Send cell of *main* with laddercodec's own FC06 Send of one TXT."""
    from dataclasses import replace

    from laddercodec import Send

    with main.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    for row in rows:
        if row[-1].startswith("send("):
            send_row = replace(Send.from_csv_token(row[-1]), quantity=1, function_code=6)
            assert send_row.function_code is None  # FC06 is the default for quantity 1
            assert "source=TXT41," in send_row.to_csv()
            row[-1] = send_row.to_csv()
    with main.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(rows)


def test_a_one_register_send_of_txt_imports_as_two_characters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLICK's Send with FC06 reads quantity 1 and moves the register that holds an odd TXT
    and the TXT after it.  The import writes the pair, and the run sends both characters in
    one register, low byte first."""
    from concurrent.futures import Future
    from typing import Any

    from pyrung.core import PLC, send
    from pyrung.core.instruction.send_receive import ModbusAddress, ModbusTcpTarget, RegisterType
    from pyrung.core.instruction.send_receive import _core as modbus_core
    from pyrung.core.instruction.send_receive._core import _RequestResult

    pair = Block("Pair", TagType.CHAR, 1, 2)
    En, Ok, Bu, Er, Ex = Bool("En"), Bool("Ok"), Bool("Bu"), Bool("Er"), Int("Ex")
    with Program(strict=False) as program:
        with rung(En):
            send(
                target=ModbusTcpTarget(name="p", ip="127.0.0.1"),
                remote_start=ModbusAddress(0x100, RegisterType.HOLDING),
                source=pair.select(1, 2),
                sending=Bu,
                success=Ok,
                error=Er,
                exception_response=Ex,
            )
    tag_map = TagMap(
        {En: x[1], pair: txt.select(41, 42), Ok: c[1], Bu: c[2], Er: c[3], Ex: ds[1]},
        include_system=False,
    )
    main = _export_csv(program, tag_map, tmp_path)
    assert "source=TXT41..TXT42" in main.read_text(encoding="utf-8")
    _write_one_register_send(main)

    code = ladder_to_pyrung(main)
    assert "source=txt.select(41, 42)" in code
    ns: dict = {}
    exec_with_source(code, ns)

    requests: list[dict[str, Any]] = []

    def submit(**request: Any) -> Future[_RequestResult]:
        requests.append(request)
        done: Future[_RequestResult] = Future()
        done.set_result(_RequestResult(ok=True, exception_code=0))
        return done

    monkeypatch.setattr(modbus_core, "_submit_raw_send_request", submit)
    plc = PLC(ns["logic"])
    plc.patch({"TXT41": "W", "TXT42": "X", "X001": True})
    plc.step()
    assert requests[0]["registers"] == [0x5857]


_SEND_CELL = (
    'send(target=ModbusTcpTarget(name="p",ip="127.0.0.1",port=502,device_id=1),'
    "remote_start={remote},source={source},sending=C2,success=C1,error=C3,"
    "exception_response=DS1)"
)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("TXT41", "TXT41..TXT42"),
        ("TXT999", "TXT999..TXT1000"),
        ("TXT42", "TXT42"),
        ("TXT1000", "TXT1000"),
        ("TXT41..TXT42", "TXT41..TXT42"),
    ],
)
def test_only_an_odd_lone_txt_send_becomes_a_pair(source: str, expected: str) -> None:
    from pyrung.click.codegen._syntax import _txt_send_pair

    cell = _SEND_CELL.format(remote="ModbusAddress(address=400257)", source=source)
    assert _txt_send_pair(cell) == cell.replace(f"source={source}", f"source={expected}")


def test_a_send_to_a_click_address_keeps_its_one_txt() -> None:
    from pyrung.click.codegen._syntax import _txt_send_pair

    cell = _SEND_CELL.format(remote='"DS1"', source="TXT41")
    assert _txt_send_pair(cell) == cell


def test_a_one_txt_receive_row_is_refused_on_import(tmp_path: Path) -> None:
    csv_path = tmp_path / "main.csv"
    header = ["marker", *[chr(c) for c in range(ord("A"), ord("A") + 31)], "AF"]
    cell = (
        'receive(target=ModbusTcpTarget(name="p",ip="127.0.0.1",port=502,device_id=1),'
        "remote_start=ModbusAddress(address=400257),dest=TXT41,receiving=C2,success=C1,"
        "error=C3,exception_response=DS1)"
    )
    row = ["R", "X001", *["-"] * 30, cell]
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows([header, row])
    code = ladder_to_pyrung(csv_path)
    ns: dict = {}
    with pytest.raises(ValueError, match="Use an even number of Char tags"):
        exec_with_source(code, ns)
