"""Import a CSV with stray spaces and padded markers, as laddercodec reads it.

laddercodec strips each cell before it reads it, so a space in a blank cell changes
nothing. A marker or a cell with spaces around it reads as the same marker or cell. Each
case imports the logic as drawn or is refused. None of them takes another cell's text.
"""

from __future__ import annotations

import csv
import warnings
from pathlib import Path

import pytest
from laddercodec import CSV_HEADER

from pyrung.click import ladder_to_pyrung
from pyrung.click.ladder.types import LadderBundle
from tests.click.helpers import as_drawn_comments, refused

_WIDTH = 31


def _row(marker: str, cells: list[str], af: str = "") -> list[str]:
    return [marker, *cells, *[""] * (_WIDTH - len(cells)), af]


def _wire(first: str, af: str, marker: str = "") -> list[str]:
    return _row(marker, [first, *["-"] * (_WIDTH - 1)], af)


def _import(tmp_path: Path, rows: list[list[str]], *, name: str = "ladder.csv") -> str:
    path = tmp_path / name
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows([CSV_HEADER, *rows])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ladder_to_pyrung(path)


def _same(tmp_path: Path, spaced: list[list[str]], plain: list[list[str]]) -> None:
    (tmp_path / "spaced").mkdir()
    (tmp_path / "plain").mkdir()
    assert _import(tmp_path / "spaced", spaced) == _import(tmp_path / "plain", plain)


_OR_RUNG = _row("R", ["X001", "T", *["-"] * 29], "out(Y001)")


@pytest.mark.parametrize(
    "last",
    [
        [_wire("X003", "copy(DS1,DS2)")],
        [_wire("X003", "count_up(CT1,CTD1,preset=5)"), _wire("X004", ".reset()")],
    ],
    ids=["copy", "count_up"],
)
def test_a_space_in_a_blank_cell_changes_nothing(tmp_path: Path, last) -> None:
    spaced = [_OR_RUNG, _row("", ["X002", " "]), *last]
    plain = [_OR_RUNG, _row("", ["X002"]), *last]
    _same(tmp_path, spaced, plain)


@pytest.mark.parametrize("marker", ["R ", " R"])
def test_a_rung_marker_with_a_space_starts_a_rung(tmp_path: Path, marker: str) -> None:
    first = _wire("X001", "copy(DS1,TXT1,convert=to_text())", marker="R")
    spaced = [first, _wire("X002", "out(Y002)", marker=marker)]
    plain = [first, _wire("X002", "out(Y002)", marker="R")]
    _same(tmp_path, spaced, plain)


@pytest.mark.parametrize("text", ["X005", "Start pump"])
def test_a_comment_marker_with_a_space_is_a_comment(tmp_path: Path, text: str) -> None:
    rungs = [_wire("X001", "copy(DS1,DS2)", marker="R"), _wire("X002", "out(Y002)")]
    last = _wire("X003", "out(Y003)", marker="R")
    spaced = [*rungs, _row(" #", [text]), last]
    plain = [*rungs, _row("#", [text]), last]
    _same(tmp_path, spaced, plain)
    assert f"comment({text!r})" in _import(tmp_path, spaced)


def test_an_output_cell_with_a_space_imports_the_output(tmp_path: Path) -> None:
    _same(
        tmp_path,
        [_wire("X001", " out(Y001)", marker="R")],
        [_wire("X001", "out(Y001)", marker="R")],
    )


def test_a_tee_cell_with_spaces_imports_the_tee(tmp_path: Path) -> None:
    def rows(tee: str) -> list[list[str]]:
        return [
            _row("R", ["X001", "X002", tee, "T", *["-"] * 27], "out(Y001)"),
            _row("", ["", "", "X004"]),
        ]

    _same(tmp_path, rows(" T:X003 "), rows("T:X003"))
    assert "with rung(X001, X002, Or(X003, X004)):" in _import(tmp_path, rows(" T:X003 "))


def test_a_contact_with_spaces_keeps_no_wire_down(tmp_path: Path) -> None:
    rows = [
        _row("R", ["X001", "X002", " X003 ", "T", *["-"] * 27], "out(Y001)"),
        _row("", ["", "", "X004"]),
    ]
    # The spaces don't make " X003 " a tee, so X004 has no wire to the rung.
    _import(tmp_path, rows)
    assert as_drawn_comments(tmp_path / "ladder.csv") == [
        refused(
            "row 2, column C in CLICK's numbering: the contact's input has no line connection "
            "(C0202)"
        )
    ]


def test_a_short_row_is_refused_with_the_file_name(tmp_path: Path) -> None:
    path = tmp_path / "my_ladder.csv"
    path.write_text(",".join(CSV_HEADER) + "\nR,X001,-,out(Y001)\n", encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        ladder_to_pyrung(path)
    message = str(caught.value)
    assert message.startswith(
        "Main program (my_ladder.csv), rung 1: Expected 33 columns; got 4 (at "
    )
    assert str(path) in message


def test_another_header_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "my_ladder.csv"
    header = ["marker", *(f"C{i}" for i in range(31)), "AF"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows([header, _wire("X001", "out(Y001)", marker="R")])
    with pytest.raises(ValueError, match=r"^Main program \(my_ladder\.csv\): ") as caught:
        ladder_to_pyrung(path)
    assert str(path) in str(caught.value)


def test_a_bundle_refusal_names_main_csv() -> None:
    row = ("R", "X001", *["-"] * 30, "bogus(Y1)")
    bundle = LadderBundle(main_rows=(CSV_HEADER, row), subroutine_rows=())
    with pytest.raises(ValueError) as caught:
        ladder_to_pyrung(bundle)
    message = str(caught.value)
    assert message.startswith("Main program, rung 1: Could not read 'bogus(Y1)'")
    assert message.endswith("(at main.csv, line 2, rung at line 2, row 1, column AF)")
