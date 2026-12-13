"""Every import error about a rung starts with one form of the program and the rung.

The read, the analysis and the rendering each raise errors, and each names the program,
the file the user gave and the rung in the same words.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from laddercodec import CSV_HEADER

from pyrung.click import ladder_to_pyrung
from pyrung.click.ladder.types import LadderBundle


def _row(token: str, marker: str = "R", contact: str = "X001") -> tuple[str, ...]:
    return tuple([marker, contact] + ["-"] * 30 + [token])


# The rows of one rung for each stage that raises: the read, the analysis of the
# rungs, and the rendering. The analysis refuses a next() with no for() above it.
_CELLS = {
    "read": [_row("latch(Y001,oneshot=1)")],
    "analysis": [_row("next()", contact="-")],
    "rendering": [_row("math(DS1 +,DS2)")],
}


def _write(path: Path, rows: list[tuple[str, ...]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)


def _program(rows: list[tuple[str, ...]]) -> list[tuple[str, ...]]:
    return [CSV_HEADER, _row("out(Y002)"), *rows]


@pytest.mark.parametrize("stage", list(_CELLS))
@pytest.mark.parametrize("through", ["folder", "main.csv"])
def test_a_subroutine_error_names_the_subroutine_its_file_and_the_rung(
    tmp_path: Path, stage: str, through: str
) -> None:
    _write(tmp_path / "main.csv", [CSV_HEADER, _row('call("Pump")')])
    (tmp_path / "subroutines").mkdir()
    _write(tmp_path / "subroutines" / "Pump.csv", _program(_CELLS[stage]))
    source = tmp_path if through == "folder" else tmp_path / "main.csv"
    with pytest.raises(ValueError, match=r'^Subroutine "Pump" \(Pump\.csv\), rung 2: '):
        ladder_to_pyrung(source)


@pytest.mark.parametrize("stage", list(_CELLS))
def test_a_main_program_error_names_its_file_and_the_rung(tmp_path: Path, stage: str) -> None:
    _write(tmp_path / "ladder.csv", _program(_CELLS[stage]))
    with pytest.raises(ValueError, match=r"^Main program \(ladder\.csv\), rung 2: "):
        ladder_to_pyrung(tmp_path / "ladder.csv")


@pytest.mark.parametrize("stage", list(_CELLS))
def test_a_bundle_error_names_no_file(stage: str) -> None:
    # A LadderBundle has no files of its own, so the prefix names none.
    bundle = LadderBundle(
        main_rows=tuple([CSV_HEADER, _row('call("Pump")')]),
        subroutine_rows=(("Pump", tuple(_program(_CELLS[stage]))),),
    )
    with pytest.raises(ValueError, match=r'^Subroutine "Pump", rung 2: '):
        ladder_to_pyrung(bundle)
