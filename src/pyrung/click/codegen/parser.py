from __future__ import annotations

import csv
import os
import re
import tempfile
import warnings
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TypeVar

from laddercodec import (
    Code,
    CsvLocation,
    LaddercodecError,
    RefusedFieldWarning,
    Rung,
    Tee,
    read_bundle,
    read_csv,
)

from pyrung.click.codegen._syntax import _cell_text, _csv_string_value
from pyrung.click.codegen.analyzer import _analyze_rungs
from pyrung.click.codegen.models import _RawRung, _SubroutineInfo
from pyrung.click.codegen.utils import _slugify
from pyrung.click.validation.portability import _subroutine_name_problems

# ---------------------------------------------------------------------------
# Phase 1: Parse CSV → Raw Rungs
# ---------------------------------------------------------------------------

_T = TypeVar("_T")

MAIN_PROGRAM = "Main program"

# laddercodec's rung marker, which it reads after it strips the cell.
_RUNG_MARKER = re.compile(r"R[0-9]*")


def _subroutine_program(name: str) -> str:
    return f'Subroutine "{name}"'


def _check_subroutine_names(names: Iterable[str]) -> None:
    """Raise ``ValueError`` naming a subroutine whose name the export would refuse too.

    A ``LadderBundle``'s names become file names, so the import checks them before it
    writes any file. A bad name could write outside the folder, and two names that differ
    only in case would be one file on Windows.
    """
    problems = _subroutine_name_problems(names)
    if problems:
        _code, name, message = problems[0]
        raise ValueError(f"{_subroutine_program(name)}: {message}")


def _csv_text(cell: object) -> str:
    """Return laddercodec's CSV text of a contact or an instruction."""
    to_csv = getattr(cell, "to_csv", None)
    if to_csv is None:
        # read_csv() makes only cells that have text. Decoded bytes can hold one that has none.
        raise TypeError(f"laddercodec returned {cell!r}, which has no CSV text")
    return to_csv()


def _raw_rung(rung: Rung, *, typed_quotes: bool) -> _RawRung:
    """Return the raw rung of laddercodec's *rung*.

    Each contact and instruction gets laddercodec's text for it, in the spelling that the
    importer reads.
    """
    contacts: dict[int, tuple[str, int, int]] = {}
    for row, cells in enumerate(rung.conditions):
        for col, cell in enumerate(cells):
            contact = cell.contact if isinstance(cell, Tee) else cell
            if isinstance(contact, str):
                continue
            text = _cell_text(_csv_text(contact), contact=True, typed_quotes=typed_quotes)
            contacts[id(contact)] = (text, row, col)
    afs = [
        token
        if isinstance(token, str)
        else _cell_text(_csv_text(token), contact=False, typed_quotes=typed_quotes)
        for token in rung.instructions
    ]
    return _RawRung(rung=rung, afs=afs, contacts=contacts, typed_quotes=typed_quotes)


def _raw_rungs(rungs: Iterable[Rung], *, typed_quotes: bool = True) -> list[_RawRung]:
    return [_raw_rung(rung, typed_quotes=typed_quotes) for rung in rungs]


def _rung_number(path: Path, rung_line: int) -> int | None:
    """Return the number, counted from 1, of the rung whose ``R`` row starts on line
    *rung_line* of the CSV file at *path*. Return None if the file can't be read."""
    count = 0
    start = 1
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle)
            for fields in reader:
                if start > rung_line:
                    break
                if fields and _RUNG_MARKER.fullmatch(fields[0].strip()):
                    count += 1
                start = reader.line_num + 1
    except (OSError, UnicodeError, csv.Error):
        return None
    return count or None


def _read(
    read: Callable[[], _T],
    program: Callable[[Path | None], str],
    *,
    folder: Path | None = None,
) -> _T:
    """Return what *read* returns. Raise ``ValueError`` for an error that laddercodec raises.

    Also raise ``ValueError`` for an option that CLICK doesn't offer, such as ``oneshot=1``
    on a ``latch()``. The message names the program and the rung, then gives laddercodec's
    message. *program* returns the program of the file that the error names, and the file
    follows it in brackets. When *folder* is a temporary folder, the message leaves the
    file out of that prefix and names each file by its path inside *folder*.
    """

    def refuse(exc: LaddercodecError, text: str) -> ValueError:
        location = CsvLocation.of(exc)
        file = None if location is None or location.file is None else Path(location.file)
        if folder is not None:
            text = text.replace(f"{folder}{os.sep}", "")
        where = program(file)
        if folder is None and file is not None:
            # The analysis names a file that the user gave in the same words.
            where = f"{where} ({file.name})"
        if file is not None and location is not None and location.rung_line is not None:
            number = _rung_number(file, location.rung_line)
            if number is not None:
                where = f"{where}, rung {number}"
        return ValueError(f"{where}: {text}")

    try:
        with warnings.catch_warnings(record=True) as caught:
            # The importer reads with unchecked=True, so a value that CLICK's dialog refuses
            # reaches it as written. pyrung's own checks then report most such values.
            warnings.simplefilter("always", RefusedFieldWarning)
            result = read()
    except LaddercodecError as exc:
        raise refuse(exc, str(exc)) from None
    for warning in caught:
        if not isinstance(warning.message, RefusedFieldWarning):
            warnings.warn_explicit(
                warning.message, warning.category, warning.filename, warning.lineno
            )
            continue
        for error in warning.message.errors:
            # No pyrung instruction holds an option that CLICK doesn't offer, so the
            # generated code could not keep it.
            if error.code == Code.OPTION_NOT_OFFERED:
                location = CsvLocation.of(error)
                at = f" (at {location})" if location is not None else ""
                raise refuse(error, f"{error}{at}")
    return result


def _bundle_program(file: Path | None) -> str:
    """Return the program of *file*, a file of a bundle folder."""
    if file is not None and file.parent.name == "subroutines":
        return _subroutine_program(file.name[: -len(".csv")])
    return MAIN_PROGRAM


def _parse_csv(csv_path: Path, *, program: str = MAIN_PROGRAM) -> list[_RawRung]:
    """Read the ladder CSV at *csv_path* into raw rungs.

    For a file that laddercodec can't read, raise ``ValueError``. Its message names
    *program* and the rung, then gives laddercodec's message.
    """
    rungs = _read(lambda: read_csv(csv_path, as_written=True, unchecked=True), lambda _: program)
    return _raw_rungs(rungs)


def _parse_folder(dir_path: Path) -> tuple[list[_RawRung], list[tuple[str, list[_RawRung]]]]:
    """Read the bundle folder *dir_path*, which holds ``main.csv`` and ``subroutines/``.

    Return the raw rungs of the main program, and the file stem and raw rungs of each
    subroutine.
    """
    subroutine_dir = dir_path / "subroutines"
    if subroutine_dir.is_dir():
        # The same words as for a main.csv beside its subroutines.
        _check_subroutine_names(
            path.stem
            for path in sorted(subroutine_dir.iterdir())
            if path.is_file() and path.suffix.lower() == ".csv"
        )
    project = _read(lambda: read_bundle(dir_path, as_written=True, unchecked=True), _bundle_program)
    subs = [(program.name, _raw_rungs(program.rungs)) for program in project.subroutines]
    return _raw_rungs(project.main.rungs), subs


def _read_rows(all_rows: Iterable[Iterable[str]], *, program: str = MAIN_PROGRAM) -> list[Rung]:
    """Return laddercodec's rungs of the rows of one ladder CSV, header first.

    laddercodec reads only files, so the rows go to a temporary ``main.csv``.
    """
    rows = [list(row) for row in all_rows]
    if not rows:
        return []
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        path = folder / "main.csv"
        _write_csv(path, rows)
        return _read(
            lambda: read_csv(path, as_written=True, unchecked=True),
            lambda _: program,
            folder=folder,
        )


def _parse_rows(
    all_rows: Iterable[Iterable[str]], *, typed_quotes: bool = True, program: str = MAIN_PROGRAM
) -> list[_RawRung]:
    """Read the rows of one ladder CSV, header first, into raw rungs.

    With *typed_quotes*, each text of a Copy, a Search or a compare that holds a quote is
    rewritten with each inner quote written twice, which is how the rest of the importer
    reads it. Pass False to keep each cell as laddercodec writes it.
    """
    return _raw_rungs(_read_rows(all_rows, program=program), typed_quotes=typed_quotes)


def _parse_bundle_rows(
    main_rows: Iterable[Iterable[str]],
    subroutine_rows: Iterable[tuple[str, Iterable[Iterable[str]]]],
) -> tuple[list[_RawRung], list[tuple[str, list[_RawRung]]]]:
    """Read the rows of a ``LadderBundle`` as :func:`_parse_folder` reads a folder.

    laddercodec reads only files, so the rows go to a temporary folder under the bundle's
    own file names. Each error then names ``main.csv`` or ``subroutines/<name>.csv``.
    """
    subroutines = list(subroutine_rows)
    order = [sub_name for sub_name, _rows in subroutines]
    _check_subroutine_names(order)
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        _write_csv(folder / "main.csv", main_rows)
        (folder / "subroutines").mkdir()
        for sub_name, rows in subroutines:
            _write_csv(folder / "subroutines" / f"{sub_name}.csv", rows)
        project = _read(
            lambda: read_bundle(folder, as_written=True, unchecked=True),
            _bundle_program,
            folder=folder,
        )
    subs = {program.name: _raw_rungs(program.rungs) for program in project.subroutines}
    return _raw_rungs(project.main.rungs), [(sub_name, subs[sub_name]) for sub_name in order]


def _write_csv(path: Path, rows: Iterable[Iterable[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows(rows)


# ---------------------------------------------------------------------------
# Subroutine Parsing
# ---------------------------------------------------------------------------


def _find_call_names(raw_rungs: list[_RawRung]) -> dict[str, str]:
    """Scan main rungs for call("name") tokens → {slug: original_name}."""
    call_names: dict[str, str] = {}
    call_re = re.compile(r'^call\("(.*)"\)$')
    for rung in raw_rungs:
        for af in rung.afs:
            m = call_re.match(af)
            if m:
                name = _csv_string_value(f'"{m.group(1)}"')
                call_names[_slugify(name)] = name
    return call_names


def _analyze_subroutines(
    files: list[tuple[str, list[_RawRung]]],
    call_names: dict[str, str],
    *,
    folder: Path | None,
) -> list[_SubroutineInfo]:
    """Return the analyzed rungs of each subroutine in *files*.

    Each item of *files* is a file stem and the raw rungs of that file. Each subroutine
    takes the name that the main program's ``call()`` gives it. Errors name the subroutine
    by its file stem, as the errors of the read do. When *folder* is the subroutines
    folder, raise ``ValueError`` for a ``call()`` that names a subroutine with no file
    there, and name each file in the errors of the analysis. A ``LadderBundle`` has no
    folder.
    """
    # call_names keys are slugified; file stems may preserve original
    # casing (e.g. sub_fillFilling.csv).  Slugify file stems too so both
    # sides match consistently.
    stems = {_slugify(stem) for stem, _ in files}
    missing = sorted(slug for slug in call_names if slug not in stems)
    if missing and folder is not None:
        expected = ", ".join(f"{slug}.csv" for slug in missing)
        raise ValueError(f"Missing subroutine CSV file(s) in {folder}: {expected}")

    subs: list[_SubroutineInfo] = []
    for stem, raw in files:
        name = call_names.get(_slugify(stem), stem)
        analyzed = _analyze_rungs(
            raw,
            source_name=_subroutine_program(stem),
            file_name=None if folder is None else f"{stem}.csv",
            subroutine=True,
        )
        subs.append(_SubroutineInfo(name=name, analyzed=analyzed))
    return subs


def _parse_subroutines(dir_path: Path, call_names: dict[str, str]) -> list[_SubroutineInfo]:
    """Read each ``subroutines/<name>.csv`` beside a main CSV and match it to a call() name."""
    subroutine_dir = dir_path / "subroutines"
    if not subroutine_dir.is_dir():
        raise ValueError(
            f"subroutines directory not found in {dir_path}; expected {subroutine_dir}"
        )
    paths = [
        path
        for path in sorted(subroutine_dir.iterdir())
        if path.is_file() and path.suffix.lower() == ".csv"
    ]
    # read_bundle() checks the names of a folder's files. Each read_csv() here does not.
    _check_subroutine_names(path.stem for path in paths)
    files = [
        (path.stem, _parse_csv(path, program=_subroutine_program(path.stem))) for path in paths
    ]
    return _analyze_subroutines(files, call_names, folder=subroutine_dir)
