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
from pyclickplc.addresses import format_address_display, parse_address
from pyclickplc.blocks import parse_block_tag
from pyclickplc.system import AUTOMATIONDIRECT_SYSTEM_NICKNAMES

from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder
from pyrung.click.codegen import ladder_to_pyrung_project
from pyrung.click.ladder.types import LadderExportError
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

#: The line of ``project_to_csv.py`` that writes the nicknames file.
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
        "The export leaves out a row at an SC or SD address that pyrung models as a system tag"
        " when the row holds only CLICK's own nickname. Such a row has a nickname that starts"
        " with `_`, no comment and the value 0, such as SC1 `_Always_ON`.",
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
    "comment_spaces": Known(
        "A run of spaces in a comment's free text becomes one space, and the spaces at its"
        " ends are dropped.",
        frozenset({"tumbler"}),
    ),
    "marker_dropped": Known(
        "A marker that pyrung does not know, and the bg= colour of a block marker, are dropped.",
        frozenset({"tumbler", "shapes"}),
    ),
    "marker_form": Known(
        "A block marker is written in another form. block(start=0) becomes block(0), and"
        " named_array becomes named_array(1,20).",
        frozenset({"tumbler", "shapes"}),
    ),
    "meta_added": Known(
        "The export adds bracket metadata the import did not hold, such as [external] on an X row.",
        frozenset({"tumbler"}),
    ),
    "comment_layout": Known(
        "A comment keeps its marker, metadata and text and writes them in another order. Flags"
        " are sorted and text before a marker moves after it.",
        frozenset({"tumbler", "shapes"}),
    ),
    "lock_flag": Known(
        "The lock flag is dropped. Open question for Sam: keep it as text, or keep dropping it.",
        frozenset({"conveyor", "shapes"}),
    ),
}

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
        # The same steps as project_to_csv.py.
        main = importlib.import_module("plc.main")
        tags = importlib.import_module("plc.tags")
        output_dir = workdir / "csv_output"
        try:
            pyrung_to_ladder(main.logic, tags.mapping).write(output_dir)
        except LadderExportError:
            # The tumbler fixture holds a 25-character nickname, and the ladder export
            # refuses it. The nicknames export does not read the ladder, so it still runs.
            # Any other input must export its ladder.
            if csv_dir != INPUTS["tumbler"][0]:
                raise
            output_dir.mkdir(exist_ok=True)
        exported = output_dir / "nicknames.csv"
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

    A name outside ``KNOWN_LOSSES`` starts with ``other:``.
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
        "The generated code gives a retentive address the zero of its type as its initial"
        " value, on purpose. What it should write waits on a hardware answer: does a CLICK"
        " load the initial value of a retentive address?"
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
    "marker_bg": (
        "The generated code drops the bg= colour of a block or structure marker, because no"
        " public argument sets it. How to declare it waits on a decision."
        " test_generated_code_keeps_marker_colour tracks it."
    ),
}

_MARKER_BG = re.compile(r'(<[^<>]*?)\s+bg="[^"]*"')


@dataclass(frozen=True)
class TagMapExport:
    """The export of a tag map alone, and the input rows that the generated code keeps."""

    path: Path
    #: The input rows that the comparison reads in place of the tag map's rows, by address.
    #: These are the rows of ``unnamed_row_kept`` and ``system_comment_kept``.
    as_input: dict[str, dict[str, str]]


def _refused_at_a_system_point(comment: str) -> bool:
    """Return True if *comment* holds a flag other than final, public or uom."""
    meta, _ = parse_tag_meta(comment)
    return meta is not None and meta != TagMeta(final=meta.final, public=meta.public, uom=meta.uom)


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


def codegen_differences(
    by_tag_map: TagMapExport, by_code: Path, *, ignore_bg: bool = True
) -> list[str]:
    """Return each row where *by_code* differs from *by_tag_map*, with both rows.

    ``CODEGEN_EXCLUSIONS`` names the differences left out. ``ignore_bg=False`` counts the
    ``marker_bg`` difference.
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
            if (
                ignore_bg
                and _MARKER_BG.sub(r"\1", want["Address Comment"]) == got["Address Comment"]
            ):
                got["Address Comment"] = want["Address Comment"]  # marker_bg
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
def exports(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Run each input through the round trip once and return the exported CSV."""
    return {
        name: round_trip(csv_dir, nicknames, tmp_path_factory.mktemp(name))
        for name, (csv_dir, nicknames) in INPUTS.items()
    }


@pytest.fixture(scope="module")
def losses(exports: dict[str, Path]) -> dict[str, dict[str, list[str]]]:
    return {name: losses_of(INPUTS[name][1], exported) for name, exported in exports.items()}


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
    rows = codegen_differences(tag_map_exports[name], exports[name])
    assert not rows, f"{len(rows)} rows differ:\n{_show(rows)}"


@pytest.mark.parametrize(
    "name",
    [
        pytest.param(
            name,
            marks=[pytest.mark.xfail(strict=True, reason=CODEGEN_EXCLUSIONS["marker_bg"])]
            if name in ("tumbler", "shapes")
            else [],
        )
        for name in INPUTS
    ],
)
def test_generated_code_keeps_marker_colour(exports, tag_map_exports, name: str):
    rows = codegen_differences(tag_map_exports[name], exports[name], ignore_bg=False)
    assert not rows, f"{len(rows)} rows differ:\n{_show(rows)}"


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
