"""A nicknames CSV that goes through import and export comes back with the same rows.

A user imports a CLICK project with ``ladder_to_pyrung_project``, then runs the generated
``project_to_csv.py`` with no edits. The import saves the project's first export as
``nicknames.pyrung.csv``, and the script passes it and the imported file to the export. The
exported nicknames CSV must hold the rows that the imported one held. Nothing imported is
lost and no row is added.

The test names each way a row changed, such as ``rows_added``. ``KNOWN_LOSSES`` lists the
ways that are allowed today, with the reason, and it is empty. ``test_no_unnamed_loss``
fails on any other change. The edit cases at the end check that an edit changes only the
cells it touches.
"""

from __future__ import annotations

import csv
import importlib
import linecache
import os
import py_compile
import re
import runpy
import shutil
import sys
import types
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from pyclickplc.addresses import format_address_display, parse_address
from pyclickplc.blocks import parse_block_tag
from pyclickplc.system import AUTOMATIONDIRECT_SYSTEM_NICKNAMES

from pyrung.click import ClickBlocks, TagMap
from pyrung.click.codegen import api as codegen_api
from pyrung.click.codegen import (
    export_project_nicknames,
    ladder_to_pyrung,
    ladder_to_pyrung_project,
)
from pyrung.click.system_mappings import SYSTEM_CLICK_SLOTS
from pyrung.click.tag_map._parsers import TagMeta, parse_tag_meta

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

#: Each input is a directory with ``main.csv`` and the nicknames file that goes with it.
INPUTS: dict[str, tuple[Path, Path]] = {
    "tumbler": (FIXTURES / "tumbler" / "csv", FIXTURES / "tumbler" / "csv" / "nicknames.csv"),
    "conveyor": (
        FIXTURES / "nick_roundtrip" / "conveyor" / "csv",
        FIXTURES / "nick_roundtrip" / "conveyor" / "csv" / "nicknames.csv",
    ),
    "shapes": (
        FIXTURES / "nick_roundtrip" / "shapes" / "csv",
        FIXTURES / "nick_roundtrip" / "shapes" / "csv" / "nicknames.csv",
    ),
}


@dataclass(frozen=True)
class Known:
    """A loss that exists today: why, and the inputs that show it."""

    reason: str
    shown_by: frozenset[str]


KNOWN_LOSSES: dict[str, Known] = {}

# ---------------------------------------------------------------------------
# The round trip
# ---------------------------------------------------------------------------


def read_rows(path: Path) -> dict[str, dict[str, str]]:
    """Return the CSV rows by address, with every cell as text."""
    with open(path, newline="", encoding="cp1252") as handle:
        rows = list(csv.DictReader(handle))
    addresses = [row["Address"] for row in rows]
    assert len(addresses) == len(set(addresses)), f"{path} holds an address twice"
    return {row["Address"]: row for row in rows}


@dataclass(frozen=True)
class RoundTrip:
    """The exports of a generated project with no edits."""

    #: The first export that the import saved, which is the base export of the merge.
    plain: Path
    #: The export of ``project_to_csv.py`` with neither nickname file in the project.
    plain_now: Path
    #: The export of ``project_to_csv.py``. ``KNOWN_LOSSES`` reads this one.
    merged: Path


def generate(csv_dir: Path, nicknames: Path | None, workdir: Path) -> None:
    """Import *csv_dir* and *nicknames* and write the generated project into *workdir*."""
    ladder_to_pyrung_project(csv_dir, nickname_csv=nicknames, output_dir=workdir)


def run_export(workdir: Path) -> Path:
    """Run the generated ``project_to_csv.py`` of *workdir* and return its nicknames CSV."""
    with project(workdir):
        runpy.run_path(str(workdir / "project_to_csv.py"), run_name="__main__")
    return workdir / "csv_output" / "nicknames.csv"


@contextmanager
def project(workdir: Path) -> Iterator[types.ModuleType]:
    """Import the generated project in *workdir* and yield its ``plc.tags`` module.

    It also imports ``plc.system_tags``, as ``plc.main`` does, because that module sets the
    SC and SD rows.
    """

    def forget_project() -> None:
        for name in [n for n in sys.modules if n == "plc" or n.startswith("plc.")]:
            del sys.modules[name]

    sys.path.insert(0, str(workdir / "src"))
    forget_project()
    try:
        tags = importlib.import_module("plc.tags")
        if (workdir / "src" / "plc" / "system_tags.py").exists():
            importlib.import_module("plc.system_tags")
        yield tags
    finally:
        sys.path.remove(str(workdir / "src"))
        forget_project()


def round_trip(csv_dir: Path, nicknames: Path, workdir: Path) -> RoundTrip:
    """Import, write the project, run its export with no edits, and return the exported CSVs."""
    generate(csv_dir, nicknames, workdir)
    merged = run_export(workdir).replace(workdir / "merged.csv")
    # With neither nickname file, the script exports what the code holds.
    aside = workdir / "aside"
    aside.mkdir()
    for name in ("nicknames.csv", "nicknames.pyrung.csv"):
        (workdir / name).replace(aside / name)
    plain_now = run_export(workdir).replace(workdir / "plain_now.csv")
    for name in ("nicknames.csv", "nicknames.pyrung.csv"):
        (aside / name).replace(workdir / name)
    return RoundTrip(workdir / "nicknames.pyrung.csv", plain_now, merged)


# ---------------------------------------------------------------------------
# Naming what changed
# ---------------------------------------------------------------------------

_BRACKET_GROUP = re.compile(r"\[[^\[\]]*\]")
_START_FORM = re.compile(r"\(start=(\d+)\)")


def _has_lock(comment: str) -> bool:
    """Return True if a bracket group of *comment* holds the ``lock`` flag."""
    return any(
        "lock" in [t.strip() for t in group[1:-1].split(",")]
        for group in _BRACKET_GROUP.findall(comment)
    )


def _without_lock(comment: str) -> str:
    """Return *comment* with the ``lock`` token cut out of its bracket groups.

    Only the group changes. A group left empty goes, with the space before it.
    """

    def strip_group(match: re.Match[str]) -> str:
        tokens = [t.strip() for t in match.group()[1:-1].split(",")]
        if "lock" not in tokens:
            return match.group()
        kept = [t for t in tokens if t != "lock"]
        return f"[{', '.join(kept)}]" if kept else "\0"

    return re.sub(r"\s*\0", "", _BRACKET_GROUP.sub(strip_group, comment)).strip()


def _same_value(column_type: str, before: str, after: str) -> bool:
    """Return True if both cells hold the same number or text, however they are written."""
    try:
        if column_type == "HEX":
            return int(before, 16) == int(after, 16)
        if column_type == "FLOAT":
            return float(before) == float(after)
        if column_type in ("BIT", "INT", "INT2"):
            return int(before) == int(after)
    except ValueError:
        return False
    return before == after


def _marker_text(comment: str) -> str | None:
    """Return the block marker as the comment writes it, or None."""
    for match in re.finditer(r"</?[^<>]*>", comment):
        if parse_block_tag(match.group()).name is not None:
            return match.group()
    return None


def _free_text(rest: str) -> str:
    """Return *rest* with its metadata groups cut out. Spacing inside the text stays."""
    return _BRACKET_GROUP.sub(
        lambda m: "" if parse_tag_meta(m.group())[0] is not None else m.group(), rest
    ).strip()


def _comment_losses(before: str, after: str) -> set[str]:
    """Name the ways the comment *after* differs from *before*.

    A difference that no category names is ``other:...``. ``comment_layout`` is only for a
    comment that keeps every part and moves them: the same marker text, the same metadata,
    the same free text, in another order or position.
    """
    found: set[str] = set()
    if _has_lock(before) and not _has_lock(after):
        found.add("lock_flag")
        before = _without_lock(before)
    if before.strip() == after.strip():
        return found

    tag_before, tag_after = parse_block_tag(before), parse_block_tag(after)
    meta_before, _ = parse_tag_meta(tag_before.remaining_text)
    meta_after, _ = parse_tag_meta(tag_after.remaining_text)
    text_before = _free_text(tag_before.remaining_text)
    text_after = _free_text(tag_after.remaining_text)
    marker_before, marker_after = _marker_text(before), _marker_text(after)

    differs = False
    if tag_before.name is None and tag_after.name is not None:
        found.add("other:marker_gained")
        differs = True
    elif tag_before.name is not None and tag_after.name is None:
        found.add("marker_dropped")
        differs = True
    elif tag_before.name is not None and tag_after.name is not None:
        if (tag_before.name, tag_before.tag_type) != (tag_after.name, tag_after.tag_type):
            same_form = tag_before.tag_type == tag_after.tag_type and (
                _START_FORM.sub(r"(\1)", tag_before.name)
                == _START_FORM.sub(r"(\1)", tag_after.name)
                or (
                    # A named_array written with no arguments gets its (count,stride) back.
                    re.fullmatch(rf"{re.escape(tag_before.name)}\(\d+,\d+\)", tag_after.name)
                    is not None
                    and tag_before.name.endswith(":named_array")
                )
            )
            found.add("marker_form" if same_form else "other:marker_changed")
            differs = True
        if tag_before.bg_color != tag_after.bg_color:
            found.add("marker_dropped" if tag_after.bg_color is None else "other:marker_bg")
            differs = True
        if not differs and marker_before != marker_after:
            found.add("other:marker_spacing")
            differs = True
    if meta_before != meta_after:
        if meta_before is None:
            found.add("meta_added")
        elif meta_after is None:
            found.add("meta_dropped")
        else:
            found.add("other:meta_changed")
        differs = True
    if text_before != text_after:
        if text_before and not text_after:
            found.add("comment_text")
        elif " ".join(text_before.split()) == text_after:
            found.add("comment_spaces")
        else:
            found.add("other:text_changed")
        differs = True
    if not differs:
        found.add("comment_layout")
    return found


#: The SC and SD addresses that pyrung models as system tags.
_SYSTEM_ADDRESSES = frozenset(parse_address(slot.hardware.name) for slot in SYSTEM_CLICK_SLOTS)


def _bare_system_row(address: str, row: dict[str, str]) -> bool:
    """Return True if *row* is at a system tag's address and holds only CLICK's own nickname.

    Such a row has a nickname that starts with ``_``, no comment, and the zero of its type.
    """
    value = row["Initial Value"]
    return (
        parse_address(address) in _SYSTEM_ADDRESSES
        and row["Nickname"].startswith("_")
        and row["Address Comment"] == ""
        and (value == "" or _same_value(row["Data Type"], "0", value))
    )


def row_losses(
    address: str, before: dict[str, str] | None, after: dict[str, str] | None
) -> set[str]:
    """Name each way the exported row differs from the imported row, or return an empty set.

    A name that no category was ever made for starts with ``other:``. Some names, such
    as ``lock_flag``, belong to categories that a fix removed. ``test_no_unnamed_loss``
    fails on every name outside ``KNOWN_LOSSES``.
    """
    if before == after:
        return set()
    bank = "".join(ch for ch in address if ch.isalpha())
    if before is None:
        return {"rows_added"}
    if after is None:
        return {"sc_sd_dropped"} if _bare_system_row(address, before) else {f"other:dropped:{bank}"}

    found: set[str] = set()
    if before["Data Type"] != after["Data Type"]:
        found.add("other:data_type")
    if before["Retentive"] != after["Retentive"]:
        found.add("other:retentive")
    if before["Nickname"] != after["Nickname"]:
        found.add("rows_added" if before["Nickname"] == "" else "other:nickname")
    if before["Initial Value"] != after["Initial Value"]:
        if _same_value(before["Data Type"], before["Initial Value"], after["Initial Value"]):
            found.add("value_form")
        elif before["Retentive"] == "Yes" and _same_value(
            before["Data Type"],
            "0" if before["Data Type"] != "TEXT" else "",
            after["Initial Value"],
        ):
            found.add("retentive_initial")
        else:
            found.add("other:initial_value")
    if before["Address Comment"] != after["Address Comment"]:
        found |= _comment_losses(before["Address Comment"], after["Address Comment"])
    return found


def losses_of(imported: Path, exported: Path) -> dict[str, list[str]]:
    """Return the addresses that changed, by category, with the rows in the message."""
    before, after = read_rows(imported), read_rows(exported)
    by_category: dict[str, list[str]] = {}
    for address in sorted(before.keys() | after.keys()):
        row_in, row_out = before.get(address), after.get(address)
        for category in row_losses(address, row_in, row_out):
            by_category.setdefault(category, []).append(
                f"{address}: in {list(row_in.values())[1:] if row_in else None}"
                f" -> out {list(row_out.values())[1:] if row_out else None}"
            )
    return by_category


# ---------------------------------------------------------------------------
# What code generation loses
# ---------------------------------------------------------------------------
#
# The generated project's export is compared with the export of the tag map alone. A row
# that differs shows something the generated code dropped, whatever the tag map loses.

#: Differences that the comparison leaves out, and why.
CODEGEN_EXCLUSIONS: dict[str, str] = {
    "retentive_initial": (
        "The generated project exports a retentive row's initial value as the zero of its"
        " type. The tag map alone writes the stored value. The merge with the imported file"
        " writes it back."
    ),
    "unnamed_row_kept": (
        "The tag map holds the settings of a row that has no nickname and no block or"
        " structure field, such as a gap in a named array. Its own export leaves those"
        " settings out. The generated code sets that row on its bank, and its export writes"
        " the row. So the comparison checks that row against the input row, with its initial"
        " value in any form. At an SC or SD address that CLICK names, the export writes"
        " CLICK's nickname from pyclickplc's catalog, so the comparison expects that nickname."
    ),
    "system_comment_kept": (
        "A row has CLICK's own SC or SD nickname and a flag that a bank refuses at a system"
        " point, such as [readonly]. The generated code keeps the whole comment as text, so"
        " the row comes back as the input held it. The tag map's own export moves the flags"
        " to the front. So the comparison checks that row against the input row."
    ),
}


@dataclass(frozen=True)
class TagMapExport:
    """The export of a tag map alone, and the input rows that the generated code keeps."""

    path: Path
    #: The input rows that the comparison reads in place of the tag map's rows, by address.
    #: These are the rows of ``unnamed_row_kept`` and ``system_comment_kept``.
    as_input: dict[str, dict[str, str]]


def _refused_at_a_system_point(comment: str) -> bool:
    """Return True if *comment* holds a flag other than final, public or uom.

    A flag that pyrung does not read goes to ``comment_extra``, which a bank takes there.
    """
    meta, _ = parse_tag_meta(comment)
    return meta is not None and meta != TagMeta(
        final=meta.final, public=meta.public, uom=meta.uom, unread=meta.unread
    )


def tag_map_export(nicknames: Path, workdir: Path) -> TagMapExport:
    """Import *nicknames* into a tag map and export the tag map.

    The export gets fresh hardware blocks, as the generated ``tags.py`` passes its own.
    """
    exported = workdir / "tag_map_nicknames.csv"
    mapping = TagMap.from_nickname_file(nicknames)
    mapping.to_nickname_file(exported, blocks=ClickBlocks())
    unnamed = (
        mapping._source_unmapped_comments.keys()
        | mapping._source_unmapped_retentive.keys()
        | mapping._source_unmapped_defaults.keys()
    )
    source = read_rows(nicknames)
    addresses = {format_address_display(bank, address) for bank, address in unnamed}
    addresses |= {
        address
        for address, row in source.items()
        if address[:2] in ("SC", "SD")
        and row["Nickname"].startswith("_")
        and _refused_at_a_system_point(row["Address Comment"])
    }
    as_input = {address: source[address] for address in addresses}
    for bank, address in unnamed:
        guidance = AUTOMATIONDIRECT_SYSTEM_NICKNAMES.get((bank, address))
        if guidance is not None:
            display = format_address_display(bank, address)
            as_input[display] = {**as_input[display], "Nickname": guidance.nickname}
    return TagMapExport(exported, as_input)


def codegen_differences(by_tag_map: TagMapExport, by_code: Path) -> list[str]:
    """Return each row where *by_code* differs from *by_tag_map*, with both rows.

    ``CODEGEN_EXCLUSIONS`` names the differences left out.
    """
    expected, actual = read_rows(by_tag_map.path), read_rows(by_code)
    found: list[str] = []
    for address in sorted(expected.keys() | actual.keys() | by_tag_map.as_input.keys()):
        want, got = expected.get(address), actual.get(address)
        if address in by_tag_map.as_input:
            want = by_tag_map.as_input[address]  # unnamed_row_kept, system_comment_kept
        if want is not None and got is not None:
            got = dict(got)
            if address in by_tag_map.as_input and _same_value(
                got["Data Type"], want["Initial Value"], got["Initial Value"]
            ):
                got["Initial Value"] = want["Initial Value"]  # value_form, from the input row
            if (
                want["Retentive"] == got["Retentive"] == "Yes"
                and got["Initial Value"] != want["Initial Value"]
                and _same_value(
                    got["Data Type"],
                    "0" if got["Data Type"] != "TEXT" else "",
                    got["Initial Value"],
                )
            ):
                got["Initial Value"] = want["Initial Value"]  # retentive_initial
        if want != got:
            found.append(
                f"{address}: tag map {list(want.values())[1:] if want else None}"
                f" -> generated {list(got.values())[1:] if got else None}"
            )
    return found


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def exports(tmp_path_factory: pytest.TempPathFactory) -> dict[str, RoundTrip]:
    """Run each input through the round trip once and return the exported CSVs."""
    return {
        name: round_trip(csv_dir, nicknames, tmp_path_factory.mktemp(name))
        for name, (csv_dir, nicknames) in INPUTS.items()
    }


@pytest.fixture(scope="module")
def losses(exports: dict[str, RoundTrip]) -> dict[str, dict[str, list[str]]]:
    return {name: losses_of(INPUTS[name][1], trip.merged) for name, trip in exports.items()}


def _show(rows: list[str], limit: int = 8) -> str:
    more = f"\n... and {len(rows) - limit} more" if len(rows) > limit else ""
    return "\n".join(rows[:limit]) + more


@pytest.mark.parametrize("name", list(INPUTS))
def test_no_unnamed_loss(losses, name: str):
    """No row changes in a way that KNOWN_LOSSES does not allow."""
    other = {k: v for k, v in losses[name].items() if k not in KNOWN_LOSSES}
    assert not other, "\n".join(f"{k}:\n{_show(v)}" for k, v in other.items())


@pytest.mark.parametrize("name", list(INPUTS))
def test_round_trip_writes_the_imported_rows(exports: dict[str, RoundTrip], name: str):
    """With no edits, every cell of the export is the imported file's text."""
    assert read_rows(exports[name].merged) == read_rows(INPUTS[name][1])


@pytest.mark.parametrize("name", list(INPUTS))
def test_the_saved_first_export_is_the_export_of_the_generated_code(
    exports: dict[str, RoundTrip], name: str
):
    """The import saves what ``project_to_csv.py`` exports from the code alone, row for row."""
    assert read_rows(exports[name].plain) == read_rows(exports[name].plain_now)


def test_the_export_stops_without_the_first_export(shapes_base, tmp_path: Path):
    """With the imported file but no first export, the script says so and writes nothing."""
    base_dir, _base_export = shapes_base
    workdir = tmp_path / "project"
    shutil.copytree(base_dir, workdir, ignore=shutil.ignore_patterns("__pycache__"))
    (workdir / "nicknames.pyrung.csv").unlink()
    with pytest.raises(SystemExit) as stopped:
        run_export(workdir)
    message = str(stopped.value.code)
    assert message.startswith("Stopped: nicknames.pyrung.csv is missing.")
    assert "import the CLICK project again" in message
    assert "rename or delete nicknames.csv" in message
    assert message.isascii()
    assert not (workdir / "csv_output").exists()


SYSTEM_ROWS = [
    "SC202,BIT,,1,Yes,",
    "SD13,INT,,1,Yes,",
    "SD21,INT,Nick21,5,Yes,",
    "SD150,INT,,5,Yes,",
    "SD300,INT,MyThing,5,Yes,note",
    "SD301,INT,Other,7,No,",
]


def test_a_yes_on_system_rows_keeps_the_value_and_writes_the_file_back(tmp_path: Path):
    """CLICK sets the Retentive cell of SC and SD, so the import keeps the value of each row."""
    csv_dir = tmp_path / "csv"
    shutil.copytree(INPUTS["shapes"][0], csv_dir)
    header = "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment"
    (csv_dir / "nicknames.csv").write_text("\n".join([header, *SYSTEM_ROWS]) + "\n")
    workdir = tmp_path / "project"
    generate(csv_dir, csv_dir / "nicknames.csv", workdir)
    first = read_rows(workdir / "nicknames.pyrung.csv")
    expected = {"SC202": "1", "SD13": "1", "SD21": "5", "SD150": "5", "SD300": "5", "SD301": "7"}
    assert {a: first[a]["Initial Value"] for a in expected} == expected
    assert {first[a]["Retentive"] for a in expected} == {"No"}
    assert read_rows(run_export(workdir)) == read_rows(csv_dir / "nicknames.csv")


def test_the_first_export_leaves_nothing_in_linecache(tmp_path: Path):
    csv_dir, nicknames = INPUTS["shapes"]
    before = set(linecache.cache)
    ladder_to_pyrung_project(csv_dir, nickname_csv=nicknames)
    assert [name for name in linecache.cache if name not in before] == []


@pytest.mark.parametrize("validate", [True, False])
def test_code_that_raises_writes_no_first_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, validate: bool
):
    """With validation off, the import warns and still writes the code."""

    def raises(files: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(codegen_api, "_export_of_project", raises)
    csv_dir, nicknames = INPUTS["shapes"]
    if validate:
        with pytest.raises(RuntimeError, match="boom"):
            ladder_to_pyrung_project(csv_dir, nickname_csv=nicknames, output_dir=tmp_path)
        assert not (tmp_path / "src").exists()
        return
    with pytest.warns(UserWarning, match=r"wrote no nicknames\.pyrung\.csv.*RuntimeError: boom"):
        files = ladder_to_pyrung_project(
            csv_dir, nickname_csv=nicknames, output_dir=tmp_path, validate=False
        )
    assert "nicknames.pyrung.csv" not in files
    assert not (tmp_path / "nicknames.pyrung.csv").exists()
    assert (tmp_path / "nicknames.csv").exists()
    assert (tmp_path / "src" / "plc" / "main.py").exists()


def test_an_import_without_a_nickname_file_saves_no_first_export(tmp_path: Path):
    files = ladder_to_pyrung_project(INPUTS["shapes"][0], output_dir=tmp_path)
    assert "nicknames.pyrung.csv" not in files
    assert not (tmp_path / "nicknames.pyrung.csv").exists()


_LADDER_HEADER = "marker," + ",".join(
    [chr(code) for code in range(ord("A"), ord("Z") + 1)] + ["AA", "AB", "AC", "AD", "AE", "AF"]
)


def _ladder_row(marker: str, contact: str, instruction: str) -> str:
    return ",".join([marker, contact, *["-"] * 31, instruction])


def _ladder_file(path: Path, *rows: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([_LADDER_HEADER, *rows]) + "\n", encoding="utf-8")


@pytest.mark.parametrize("called", [True, False])
def test_import_exports_a_program_that_does_not_build(tmp_path: Path, called: bool):
    """The import writes the first export of a project whose program cannot be built.

    A CLICK has no nested calls, so a real project never has this shape. It stands in for
    any program that does not build. A program that does not build still exports its
    rows. For example, a user may edit a rung in a logic file so that the program no
    longer builds.
    """
    csv_dir = tmp_path / "csv"
    _ladder_file(
        csv_dir / "main.csv",
        _ladder_row("R1", "X001", "out(Y001)"),
        _ladder_row("R2", "-", f'"call(""{"SubA" if called else "SubB"}"")"'),
    )
    _ladder_file(
        csv_dir / "subroutines" / "SubA.csv",
        _ladder_row("R1", "-", '"call(""Zqgone"")"'),
        _ladder_row("R2", "-", "return()"),
    )
    _ladder_file(
        csv_dir / "subroutines" / "SubB.csv",
        _ladder_row("R1", "C1", "out(Y002)"),
        _ladder_row("R2", "-", "return()"),
    )
    nicknames = csv_dir / "nicknames.csv"
    nicknames.write_text(
        "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n"
        "X001,BIT,Start,0,No,Start button [lock]\n"
        "Y001,BIT,Lamp,0,No,\n"
        "SC202,BIT,,1,Yes,\n"
        "DS1,INT,Speed,7,No,\n"
        "DS2,INT,Count,5,Yes,\n"
    )
    workdir = tmp_path / "project"

    generate(csv_dir, nicknames, workdir)

    sub_a = (workdir / "src" / "plc" / "subroutines" / "_sub_sub_a.py").read_text()
    assert 'call("Zqgone")' in sub_a
    assert "zqgone import" not in sub_a
    first = read_rows(workdir / "nicknames.pyrung.csv")
    assert first["X001"]["Nickname"] == "Start"
    assert first["X001"]["Address Comment"] == "[external, lock] Start button"
    assert first["Y001"]["Nickname"] == "Lamp"
    assert (first["DS1"]["Nickname"], first["DS1"]["Initial Value"]) == ("Speed", "7")
    assert first["DS1"]["Retentive"] == "No"
    # CLICK never loads the initial value of a retentive address, so the code starts it at 0.
    assert (first["DS2"]["Nickname"], first["DS2"]["Retentive"]) == ("Count", "Yes")
    assert first["DS2"]["Initial Value"] in {"", "0"}
    assert first["SC202"]["Initial Value"] == "1"
    # project_to_csv.py cannot import main.py here, so run its nickname export by hand. With
    # the base, it writes the imported file back.
    with project(workdir) as tags:
        tags.mapping.to_nickname_file(
            workdir / "merged.csv",
            blocks=tags.blocks,
            base=workdir / "nicknames.csv",
            base_export=workdir / "nicknames.pyrung.csv",
        )
    assert read_rows(workdir / "merged.csv") == read_rows(nicknames)
    # The single-file form runs the same check on its tags.
    assert 'call("Zqgone")' in ladder_to_pyrung(csv_dir, nickname_csv=nicknames)
    # A program that does not build still exports, and the file matches the saved one.
    export_project_nicknames(workdir / "src" / "plc", tmp_path / "again.csv")
    assert (tmp_path / "again.csv").read_bytes() == (workdir / "nicknames.pyrung.csv").read_bytes()


@pytest.mark.parametrize("name", list(INPUTS))
def test_export_project_nicknames_writes_the_saved_first_export(
    exports: dict[str, RoundTrip], tmp_path: Path, name: str
):
    """The function writes ``nicknames.pyrung.csv`` byte for byte, line endings included."""
    saved = exports[name].plain
    written = tmp_path / "nicknames.csv"
    count = export_project_nicknames(str(saved.parent / "src" / "plc"), str(written))
    assert written.read_bytes() == saved.read_bytes()
    assert count == len(read_rows(saved))


def test_export_project_nicknames_runs_only_the_tags(shapes_base, tmp_path: Path):
    """The export runs neither ``__init__.py`` nor ``main.py``, and leaves the process as it was.

    A ``plc`` package that the process has imported stays imported.
    """
    base_dir, base_export = shapes_base
    workdir = tmp_path / "project"
    shutil.copytree(base_dir, workdir, ignore=shutil.ignore_patterns("__pycache__"))
    package_dir = workdir / "src" / "plc"
    for name in ("__init__.py", "main.py"):
        (package_dir / name).write_text("raise RuntimeError('ran')\n", encoding="utf-8")
    plc = types.ModuleType("plc")
    path, modules, cache = list(sys.path), set(sys.modules), set(linecache.cache)
    sys.modules["plc"] = plc
    try:
        export_project_nicknames(package_dir, tmp_path / "out.csv")
        assert sys.modules["plc"] is plc
    finally:
        del sys.modules["plc"]
    assert (tmp_path / "out.csv").read_bytes() == base_export.read_bytes()
    assert sys.path == path
    assert [name for name in set(sys.modules) - modules if "generated" in name] == []
    assert set(linecache.cache) - cache == set()
    assert not (package_dir / "__pycache__").exists()


def test_export_project_nicknames_reads_tags_py_as_it_is_now(shapes_base, tmp_path: Path):
    """An edit that keeps the size and the modification time of ``tags.py`` still exports."""
    base_dir, _base_export = shapes_base
    workdir = tmp_path / "project"
    shutil.copytree(base_dir, workdir, ignore=shutil.ignore_patterns("__pycache__"))
    tags_py = workdir / "src" / "plc" / "tags.py"
    # A plain import would load this .pyc, because the edit keeps the size and the time.
    py_compile.compile(
        str(tags_py), doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP
    )
    stat = tags_py.stat()
    text = tags_py.read_text(encoding="utf-8")
    assert "name='StartBtn'" in text
    tags_py.write_text(text.replace("name='StartBtn'", "name='StartBtx'"), encoding="utf-8")
    os.utime(tags_py, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert tags_py.stat().st_size == stat.st_size

    export_project_nicknames(tags_py.parent, tmp_path / "out.csv")

    assert read_rows(tmp_path / "out.csv")["X001"]["Nickname"] == "StartBtx"


def test_a_second_import_replaces_system_tags_py(tmp_path: Path):
    """An import without SC or SD rows still writes ``system_tags.py``, over an older one."""
    csv_dir, nicknames = INPUTS["shapes"]
    without_rows = tmp_path / "without_rows.csv"
    lines = nicknames.read_bytes().splitlines(keepends=True)
    without_rows.write_bytes(b"".join(line for line in lines if not line.startswith(b"S")))
    workdir = tmp_path / "project"
    system_tags = workdir / "src" / "plc" / "system_tags.py"
    generate(csv_dir, nicknames, workdir)
    assert "sd.slot(13, default=1)" in system_tags.read_text(encoding="utf-8")

    generate(csv_dir, without_rows, workdir)

    assert (
        system_tags.read_text(encoding="utf-8") == "# Generated by pyrung from Click ladder CSV\n"
    )
    export_project_nicknames(workdir / "src" / "plc", tmp_path / "out.csv")
    saved = workdir / "nicknames.pyrung.csv"
    assert (tmp_path / "out.csv").read_bytes() == saved.read_bytes()
    assert not [address for address in read_rows(saved) if address.startswith("S")]
    # main.py does not import the empty file, and the program still builds.
    assert "system_tags" not in (workdir / "src" / "plc" / "main.py").read_text(encoding="utf-8")
    with project(workdir):
        importlib.import_module("plc.main")


@pytest.mark.parametrize("name", ["mapping", "blocks"])
def test_export_project_nicknames_names_what_tags_py_lacks(tmp_path: Path, name: str):
    (tmp_path / "tags.py").write_text(f"{name} = None\n", encoding="utf-8")
    missing = "blocks" if name == "mapping" else "mapping"
    with pytest.raises(ValueError, match=rf"tags\.py defines no {missing}\.") as refused:
        export_project_nicknames(tmp_path, tmp_path / "out.csv")
    assert "_pyrung_generated" not in str(refused.value)
    assert not (tmp_path / "out.csv").exists()


def test_export_project_nicknames_rejects_a_folder_without_tags_py(tmp_path: Path):
    with pytest.raises(ValueError, match=r"holds no tags\.py") as refused:
        export_project_nicknames(tmp_path, tmp_path / "out.csv")
    assert str(refused.value).isascii()
    assert not (tmp_path / "out.csv").exists()


@pytest.fixture(scope="module")
def tag_map_exports(tmp_path_factory: pytest.TempPathFactory) -> dict[str, TagMapExport]:
    return {
        name: tag_map_export(nicknames, tmp_path_factory.mktemp(f"{name}-tag-map"))
        for name, (_csv_dir, nicknames) in INPUTS.items()
    }


@pytest.mark.parametrize("name", list(INPUTS))
def test_generated_code_keeps_what_the_tag_map_holds(exports, tag_map_exports, name: str):
    """The generated project exports each row as the tag map alone exports it.

    ``CODEGEN_EXCLUSIONS`` lists the differences that this test leaves out.
    """
    rows = codegen_differences(tag_map_exports[name], exports[name].plain)
    assert not rows, f"{len(rows)} rows differ:\n{_show(rows)}"


@pytest.mark.parametrize("name", list(INPUTS))
def test_tag_map_export_keeps_retentive_initial_values(tag_map_exports, name: str):
    """The tag map's own export writes the initial value of each imported retentive row."""
    _csv_dir, nicknames = INPUTS[name]
    rows = losses_of(nicknames, tag_map_exports[name].path).get("retentive_initial", [])
    assert not rows, f"{len(rows)} rows changed:\n{_show(rows)}"


def test_shapes_import_as_structures():
    """The shapes input imports its named arrays and UDTs, so the test covers them."""
    _csv_dir, nicknames = INPUTS["shapes"]
    mapping = TagMap.from_nickname_file(nicknames)
    kinds = {s.name: s.kind for s in mapping._structures}
    expected = {"Zone": "named_array", "Pump": "named_array", "Motor": "udt"}
    assert expected.items() <= kinds.items()


@pytest.mark.parametrize(
    ("name", "at_least"), [("tumbler", 3000), ("conveyor", 30), ("shapes", 60)]
)
def test_inputs_hold_their_rows(name: str, at_least: int):
    """An input that lost its rows would compare nothing."""
    assert len(read_rows(INPUTS[name][1])) >= at_least


def test_known_losses_name_real_inputs():
    for category, known in KNOWN_LOSSES.items():
        assert known.shown_by <= set(INPUTS), category


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ("<Foo:block>", "<Bar:block>", {"other:marker_changed"}),
        ("<Foo:block>", "<Foo:named_array(2,1)>", {"other:marker_changed"}),
        ("<Foo:block>", "<Foo />", {"other:marker_changed"}),
        ("hi", "<Foo:block> hi", {"other:marker_gained"}),
        ("<Foo:block>", "</Foo:block>", {"other:marker_changed"}),
        ("<Foo:named_array(2,3)>", "<Foo:named_array(3,3)>", {"other:marker_changed"}),
        ("<Foo:block(10)>", "<Foo:block(11)>", {"other:marker_changed"}),
        ("<Foo:block(start=0)>", "<Foo:block(1)>", {"other:marker_changed"}),
        ("<Foo:block(start=0)>", "<Foo:block(0)>", {"marker_form"}),
        ("<Foo:named_array>", "<Foo:named_array(1,20)>", {"marker_form"}),
        ("<Foo:block>", "<Foo:block >", {"other:marker_spacing"}),
        ('<Foo:block bg="Red">', "<Foo:block>", {"marker_dropped"}),
        ("<Foo:block>", "", {"marker_dropped"}),
        ("a b", "a  b", {"other:text_changed"}),
        ("a  b", "a b", {"comment_spaces"}),
        ("a b", "ab", {"other:text_changed"}),
        ("a b [public]", "a b  [public]", {"comment_layout"}),
        ("a  b [lock]", "a  b", {"lock_flag"}),
        ("a  b [public, lock]", "a b [public]", {"lock_flag", "comment_spaces"}),
        ("[public, lock] a", "[public] a", {"lock_flag"}),
        ("[public, lock] a", "[public] [lock] a", {"comment_layout"}),
        ("[public, spare] a", "[public] a", {"other:meta_changed"}),
        ('<Cmd.Params bg="Green">', "", {"marker_dropped"}),
        ("[public, final]", "[final, public]", {"comment_layout"}),
        ("a <Foo:block>", "<Foo:block> a", {"comment_layout"}),
        ("[public]", "[public, external]", {"other:meta_changed"}),
        ("[max=5]", "[max=6]", {"other:meta_changed"}),
        ("[public]", "", {"meta_dropped"}),
        ("", "[external]", {"meta_added"}),
        ("a note", "", {"comment_text"}),
        ("a note", "another", {"other:text_changed"}),
    ],
)
def test_comment_classifier(before: str, after: str, expected: set[str]):
    assert _comment_losses(before, after) == expected


@pytest.mark.parametrize(
    ("kind", "before", "after", "expected"),
    [
        ("INT", "5", "0", {"retentive_initial"}),
        ("INT", "5", "7", {"other:initial_value"}),
        ("HEX", "037F", "37F", {"value_form"}),
        ("FLOAT", "0", "0.0", {"value_form"}),
        ("TEXT", "A", "", {"retentive_initial"}),
    ],
)
def test_initial_value_classifier(kind: str, before: str, after: str, expected: set[str]):
    row = {
        "Address": "DS1",
        "Data Type": kind,
        "Nickname": "n",
        "Initial Value": before,
        "Retentive": "Yes",
        "Address Comment": "",
    }
    assert row_losses("DS1", row, {**row, "Initial Value": after}) == expected


@pytest.mark.parametrize(
    ("address", "nickname", "value", "comment", "expected"),
    [
        ("SC1", "_Always_ON", "0", "", {"sc_sd_dropped"}),
        ("SD13", "_Fixed_Scan_Time_Setup", "0", "", {"sc_sd_dropped"}),
        ("SD13", "_Fixed_Scan_Time_Setup", "1", "", {"other:dropped:SD"}),
        ("SC1", "_Always_ON", "0", "always", {"other:dropped:SC"}),
        ("SC100", "_Port_2_Ready_Flag", "0", "", {"other:dropped:SC"}),
        ("SC150", "", "0", "spare", {"other:dropped:SC"}),
        ("SD300", "", "7", "", {"other:dropped:SD"}),
    ],
)
def test_dropped_row_classifier(
    address: str, nickname: str, value: str, comment: str, expected: set[str]
):
    row = {
        "Address": address,
        "Data Type": "BIT" if address.startswith("SC") else "INT",
        "Nickname": nickname,
        "Initial Value": value,
        "Retentive": "No",
        "Address Comment": comment,
    }
    assert row_losses(address, row, None) == expected


# ---------------------------------------------------------------------------
# Edits
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def shapes_base(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Generate the shapes project once, and return its folder and its first export."""
    csv_dir, nicknames = INPUTS["shapes"]
    workdir = tmp_path_factory.mktemp("shapes-base")
    generate(csv_dir, nicknames, workdir)
    return workdir, workdir / "nicknames.pyrung.csv"


#: Each edit to the generated ``tags.py``, and the rows it changes. A row maps to the cells
#: that change, or to None if the export leaves the row out.
EDITS: dict[str, tuple[tuple[str, str], dict[str, dict[str, str] | None]]] = {
    "rename": (
        ("ds.slot(1, name='Setpoint',", "ds.slot(1, name='SetpointPsi',"),
        {"DS1": {"Nickname": "SetpointPsi"}},
    ),
    "comment-text": (
        ("comment='Guard door'", "comment='Guard gate'"),
        {"X004": {"Address Comment": "Guard gate [external, final]"}},
    ),
    "comment-text-before-marker": (
        ("AlarmFlags.slot(1, comment='Alarm flags')", "AlarmFlags.slot(1, comment='Alarm bits')"),
        {"C10": {"Address Comment": "Alarm bits <AlarmFlags:block>"}},
    ),
    "add-flag": (
        (
            "x.slot(2, name='StopBtn', external=True)",
            "x.slot(2, name='StopBtn', external=True, public=True)",
        ),
        {"X002": {"Address Comment": "[external, public]"}},
    ),
    # A CLICK keeps a retentive value with the address, so the stored 2 stays on DS4.
    "delete-retentive": (
        ("ds.slot(4, name='State', choices={0: 'IDLE', 1: 'RUN', 2: 'FAULT'}, public=True)\n", ""),
        {"DS4": {"Nickname": "", "Address Comment": ""}},
    ),
    "delete": (
        ("ds.slot(3, name='Recipe', retentive=False, default=-5)\n", ""),
        {"DS3": None},
    ),
    # The Retentive change also takes the program's initial value, so the stored 100000 goes.
    "flip-retentive": (
        ("dd.slot(1, name='TotalCount')", "dd.slot(1, name='TotalCount', retentive=False)"),
        {"DD1": {"Initial Value": "0", "Retentive": "No"}},
    ),
    "change-default": (
        ("default=-5)", "default=-7)"),
        {"DS3": {"Initial Value": "-7"}},
    ),
    # The block's unnamed slots get no names, though an export without a base names them
    # after the block. C12 and C1002 keep the names AlarmFlags3 and CmdBits11 from the
    # file, though each is the name that its block would give the slot.
    "rename-block": (
        ('Block("CmdBits",', 'Block("Cmds",'),
        {
            "C1001": {"Address Comment": "<Cmds:block(10)>"},
            "C1010": {"Address Comment": "</Cmds:block(10)>"},
        },
    ),
    "rename-block-with-text": (
        ('Block("AlarmFlags",', 'Block("Alarms",'),
        {
            "C10": {"Address Comment": "Alarm flags <Alarms:block>"},
            "C16": {"Address Comment": "</Alarms:block> End of alarm flags"},
        },
    ),
    "rename-slot-named-like-its-block": (
        ("name='CmdBits11'", "name='CmdReady'"),
        {"C1002": {"Nickname": "CmdReady"}},
    ),
    # A structure's field names come from the structure, so renaming it renames them.
    "rename-udt": (
        ('MotorType("Motor",', 'MotorType("Mtr",'),
        {
            "C101": {"Nickname": "Mtr1_cmd", "Address Comment": "<Mtr.cmd:udt>"},
            "C102": {"Nickname": "Mtr2_cmd", "Address Comment": "</Mtr.cmd:udt>"},
            "DS301": {
                "Nickname": "Mtr1_mode",
                "Address Comment": "<Mtr.mode:udt> [choices=Off:0|On:1]",
            },
            "DS302": {"Nickname": "Mtr2_mode", "Address Comment": "</Mtr.mode:udt>"},
        },
    ),
    "rename-named-array": (
        ('PumpType("Pump",', 'PumpType("Pmp",'),
        {
            "DS201": {"Nickname": "Pmp1_speed", "Address Comment": "<Pmp:named_array(2,3)>"},
            "DS202": {"Nickname": "Pmp1_current"},
            "DS204": {"Nickname": "Pmp2_speed"},
            "DS205": {"Nickname": "Pmp2_current"},
            "DS206": {"Address Comment": "</Pmp:named_array(2,3)>"},
        },
    ),
    "system-comment": (
        ("sc.slot(7, comment='Heartbeat')", "sc.slot(7, comment='Pulse')"),
        {"SC7": {"Address Comment": "Pulse"}},
    ),
    "system-default": (
        ("sd.slot(13, default=1)", "sd.slot(13, default=2)"),
        {"SD13": {"Initial Value": "2"}},
    ),
    "change-hex-default": (
        ("default=16,", "default=32,"),
        {"DH2": {"Initial Value": "20"}},
    ),
}


@pytest.mark.parametrize("edit", list(EDITS))
def test_an_edit_changes_only_its_cells(shapes_base, tmp_path: Path, edit: str):
    base_dir, _base_export = shapes_base
    (old, new), changed = EDITS[edit]
    workdir = tmp_path / "edited"
    shutil.copytree(base_dir, workdir, ignore=shutil.ignore_patterns("__pycache__"))
    for module in ("tags.py", "system_tags.py"):
        source = workdir / "src" / "plc" / module
        text = source.read_text(encoding="utf-8")
        if old in text:
            assert text.count(old) == 1, old
            source.write_text(text.replace(old, new), encoding="utf-8")
            break
    else:
        raise AssertionError(f"no generated module holds {old!r}")
    exported = run_export(workdir)

    expected = read_rows(INPUTS["shapes"][1])
    for address, cells in changed.items():
        if cells is None:
            del expected[address]
        else:
            expected[address] = {**expected[address], **cells}
    assert read_rows(exported) == expected
