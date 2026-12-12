"""The import refuses a subroutine name that CLICK or a file name can't hold.

A ``LadderBundle``'s subroutine names become file names in a temporary folder, so the
import checks every name before it writes a file.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from laddercodec import CSV_HEADER

from pyrung.click import ladder_to_pyrung
from pyrung.click.codegen import parser
from pyrung.click.ladder.types import LadderBundle


def _rows(token: str) -> tuple[tuple[str, ...], ...]:
    return (CSV_HEADER, tuple(["R", "-"] + ["-"] * 30 + [token]))


def _bundle(*names: str) -> LadderBundle:
    return LadderBundle(
        main_rows=_rows(f'call("{names[0]}")'),
        subroutine_rows=tuple((name, _rows("out(Y001)")) for name in names),
    )


def _write(path: Path, rows: tuple[tuple[str, ...], ...]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)


@pytest.fixture
def no_file_written(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(path: Path, rows: object) -> None:
        raise AssertionError(f"the import wrote {path}")

    monkeypatch.setattr(parser, "_write_csv", refuse)


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("a/b", "'a/b' holds /."),
        ("a:b", "'a:b' holds :."),
        ("a" * 25, f"'{'a' * 25}' is 25 characters."),
        ("CON", "CLICK refuses 'CON' as a subroutine name."),
        (" Pump", "Subroutine ' Pump' starts or ends with a space."),
        ("Pump\x01", "Subroutine 'Pump\\x01' holds the control character U+0001."),
    ],
)
def test_a_bundle_name_is_refused_before_any_file_is_written(
    name: str, reason: str, no_file_written: None
) -> None:
    with pytest.raises(ValueError) as caught:
        ladder_to_pyrung(_bundle(name))
    assert str(caught.value).startswith(f'Subroutine "{name}": {reason}')


def test_two_bundle_names_equal_but_for_case_are_refused(no_file_written: None) -> None:
    with pytest.raises(
        ValueError,
        match=r"^Subroutine \"pump\": Subroutines 'Pump' and 'pump' have the same name to CLICK",
    ):
        ladder_to_pyrung(_bundle("Pump", "pump"))


@pytest.mark.parametrize("through", ["main.csv", "the folder"])
def test_a_name_over_24_characters_is_refused_with_one_message(tmp_path: Path, through) -> None:
    name = "a" * 25
    _write(tmp_path / "main.csv", _rows(f'call("{name}")'))
    (tmp_path / "subroutines").mkdir()
    _write(tmp_path / "subroutines" / f"{name}.csv", _rows("out(Y001)"))
    source = tmp_path / "main.csv" if through == "main.csv" else tmp_path
    with pytest.raises(ValueError) as caught:
        ladder_to_pyrung(source)
    assert str(caught.value) == (
        f"Subroutine \"{name}\": '{name}' is 25 characters. A subroutine name is at most 24. "
        "Rename the subroutine."
    )


def test_a_name_of_24_characters_is_read() -> None:
    code = ladder_to_pyrung(_bundle("a" * 24))
    assert f'subroutine("{"a" * 24}")' in code


@pytest.mark.parametrize(
    "rows",
    [
        pytest.param(_rows("on_delay(T1)"), id="a cell that laddercodec refuses"),
        pytest.param(
            (CSV_HEADER, tuple(["R", "X001"] + [""] * 30 + ["out(Y001)"])), id="a missing wire"
        ),
    ],
)
def test_errors_of_the_read_and_of_the_analysis_name_the_same_subroutine(
    rows: tuple[tuple[str, ...], ...],
) -> None:
    # main calls "Worker" and the subroutine's own name is "worker".
    bundle = LadderBundle(main_rows=_rows('call("Worker")'), subroutine_rows=(("worker", rows),))
    with pytest.raises(ValueError, match='^Subroutine "worker"'):
        ladder_to_pyrung(bundle)
