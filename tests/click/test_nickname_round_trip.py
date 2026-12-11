"""A nicknames CSV that goes through import and export comes back with the same rows.

A user imports a CLICK project with ``ladder_to_pyrung_project``, then runs the generated
``project_to_csv.py`` with no edits. The exported nicknames CSV must hold the rows that the
imported one held. Nothing imported is lost and no row is added.

Each way a row can change is one category in ``KNOWN_LOSSES``. Each category is a strict xfail
on the inputs where it shows today. A fix removes its category from ``KNOWN_LOSSES`` and nothing
else. A row that changes in a way no category names fails ``test_no_unnamed_loss``.
"""

from __future__ import annotations

import csv
import importlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from pyclickplc.blocks import parse_block_tag

from pyrung.click import TagMap
from pyrung.click.codegen import ladder_to_pyrung_project
from pyrung.click.tag_map._parsers import parse_tag_meta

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

#: The calls that ``project_to_csv.py`` makes for the nicknames file.
EXPORT_CALL = 'mapping.to_nickname_file(output_dir / "nicknames.csv", blocks=blocks)'


@dataclass(frozen=True)
class Known:
    """A loss that exists today: why, and the inputs that show it."""

    reason: str
    shown_by: frozenset[str]


KNOWN_LOSSES: dict[str, Known] = {
    "rows_added": Known(
        "The export holds rows, or nicknames on rows, that the import did not hold. Blank"
        " slots inside a block get invented nicknames.",
        frozenset({"tumbler", "shapes"}),
    ),
    "sc_sd_dropped": Known(
        "SC and SD rows are not exported, including a set value such as SD13 = 1.",
        frozenset({"tumbler", "conveyor", "shapes"}),
    ),
    "retentive_initial": Known(
        "A retentive row's initial value is exported as 0.",
        frozenset({"tumbler", "conveyor", "shapes"}),
    ),
    "value_form": Known(
        "An initial value is written in another form. Hex 037F becomes 37F and float 0 becomes 0.0.",
        frozenset({"tumbler", "shapes"}),
    ),
    "comment_text": Known(
        "Free comment text on a row is dropped.",
        frozenset({"tumbler", "shapes"}),
    ),
    "marker_dropped": Known(
        "A marker that pyrung does not know, and the bg= colour of a block marker, are dropped.",
        frozenset({"tumbler", "shapes"}),
    ),
    "marker_form": Known(
        "A block marker is written in another form. block(start=0) becomes block(0).",
        frozenset({"shapes"}),
    ),
    "meta_dropped": Known(
        "A row's bracket metadata (flags, choices, min, max) is dropped or changed.",
        frozenset({"shapes"}),
    ),
    "meta_added": Known(
        "The export adds bracket metadata the import did not hold, such as [external] on an X row.",
        frozenset({"tumbler"}),
    ),
    "comment_layout": Known(
        "A comment keeps its parts and writes them in another order. Flags are sorted and text"
        " before a marker moves after it.",
        frozenset({"tumbler", "shapes"}),
    ),
    "lock_flag": Known(
        "The lock flag is dropped. Open question for Sam: keep it as text, or keep dropping it.",
        frozenset({"tumbler", "conveyor", "shapes"}),
    ),
}

COLUMNS = ("Data Type", "Nickname", "Initial Value", "Retentive", "Address Comment")


# ---------------------------------------------------------------------------
# The round trip
# ---------------------------------------------------------------------------


def read_rows(path: Path) -> dict[str, dict[str, str]]:
    """Return the CSV rows by address, with every cell as text."""
    with open(path, newline="", encoding="cp1252") as handle:
        return {row["Address"]: row for row in csv.DictReader(handle)}


def round_trip(csv_dir: Path, nicknames: Path, workdir: Path) -> Path:
    """Import, write the project, run its export with no edits, and return the exported CSV."""
    files = ladder_to_pyrung_project(csv_dir, nickname_csv=nicknames)
    assert EXPORT_CALL in files["project_to_csv.py"], "the generated export no longer matches"
    for relative, text in files.items():
        target = workdir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def forget_project() -> None:
        for name in [n for n in sys.modules if n == "plc" or n.startswith("plc.")]:
            del sys.modules[name]

    sys.path.insert(0, str(workdir / "src"))
    forget_project()
    try:
        tags = importlib.import_module("plc.tags")
        exported = workdir / "exported_nicknames.csv"
        tags.mapping.to_nickname_file(exported, blocks=tags.blocks)
    finally:
        sys.path.remove(str(workdir / "src"))
        forget_project()
    return exported


# ---------------------------------------------------------------------------
# Naming what changed
# ---------------------------------------------------------------------------

_BRACKET_GROUP = re.compile(r"\[[^\[\]]*\]")
_START_FORM = re.compile(r"\(start=(\d+)\)")


def _without_lock(comment: str) -> str:
    """Return *comment* with the ``lock`` flag taken out of its bracket groups."""

    def strip_group(match: re.Match[str]) -> str:
        tokens = [t.strip() for t in match.group()[1:-1].split(",")]
        if "lock" not in tokens:
            return match.group()
        kept = [t for t in tokens if t != "lock"]
        return f"[{', '.join(kept)}]" if kept else ""

    return re.sub(r"\s{2,}", " ", _BRACKET_GROUP.sub(strip_group, comment)).strip()


def _has_lock(comment: str) -> bool:
    return _without_lock(comment) != comment.strip()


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


def _comment_losses(before: str, after: str) -> set[str]:
    """Name the ways the comment *after* differs from *before*."""
    found: set[str] = set()
    if _has_lock(before) and not _has_lock(after):
        found.add("lock_flag")
        before = _without_lock(before)
    if before.strip() == after.strip():
        return found

    tag_before, tag_after = parse_block_tag(before), parse_block_tag(after)
    meta_before, text_before = parse_tag_meta(tag_before.remaining_text)
    meta_after, text_after = parse_tag_meta(tag_after.remaining_text)

    named = False
    if tag_before.name is not None:
        if tag_after.name is None or tag_before.bg_color != tag_after.bg_color:
            found.add("marker_dropped")
            named = True
        elif (_START_FORM.sub(r"(\1)", tag_before.name), tag_before.tag_type) == (
            _START_FORM.sub(r"(\1)", tag_after.name),
            tag_after.tag_type,
        ) and tag_before.name != tag_after.name:
            found.add("marker_form")
            named = True
    if meta_before != meta_after:
        found.add("meta_added" if meta_before is None else "meta_dropped")
        named = True
    if text_before.strip() != text_after.strip():
        found.add("comment_text")
        named = True
    if not named:
        found.add("comment_layout")
    return found


def row_losses(
    address: str, before: dict[str, str] | None, after: dict[str, str] | None
) -> set[str]:
    """Name each way the exported row differs from the imported row, or return an empty set.

    A name outside ``KNOWN_LOSSES`` starts with ``other:``.
    """
    if before == after:
        return set()
    bank = "".join(ch for ch in address if ch.isalpha())
    if before is None:
        return {"rows_added"}
    if after is None:
        return {"sc_sd_dropped"} if bank in ("SC", "SD") else {f"other:dropped:{bank}"}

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
        elif before["Retentive"] == "Yes":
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
# Tests
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def losses(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, list[str]]]:
    """Run each input through the round trip once."""
    result: dict[str, dict[str, list[str]]] = {}
    for name, (csv_dir, nicknames) in INPUTS.items():
        workdir = tmp_path_factory.mktemp(name)
        exported = round_trip(csv_dir, nicknames, workdir)
        result[name] = losses_of(nicknames, exported)
    return result


def _params() -> list:
    params = []
    for name in INPUTS:
        for category, known in KNOWN_LOSSES.items():
            marks = []
            if name in known.shown_by:
                marks.append(pytest.mark.xfail(strict=True, reason=known.reason))
            params.append(pytest.param(name, category, marks=marks, id=f"{name}-{category}"))
    return params


def _show(rows: list[str], limit: int = 8) -> str:
    more = f"\n... and {len(rows) - limit} more" if len(rows) > limit else ""
    return "\n".join(rows[:limit]) + more


@pytest.mark.parametrize(("name", "category"), _params())
def test_round_trip_keeps_rows(losses, name: str, category: str):
    rows = losses[name].get(category, [])
    assert not rows, f"{len(rows)} rows changed ({category}):\n{_show(rows)}"


@pytest.mark.parametrize("name", list(INPUTS))
def test_no_unnamed_loss(losses, name: str):
    """A row changes in a way that no category in KNOWN_LOSSES names."""
    other = {k: v for k, v in losses[name].items() if k not in KNOWN_LOSSES}
    assert not other, "\n".join(f"{k}:\n{_show(v)}" for k, v in other.items())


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
