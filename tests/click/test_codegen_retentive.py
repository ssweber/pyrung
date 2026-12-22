"""An import keeps the settings of each row of the nickname CSV.

Most tests compare every row of a nickname CSV with the bank tags of the generated code.
"""

from __future__ import annotations

import csv
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyclickplc
import pytest
from laddercodec import CSV_HEADER
from pyclickplc.addresses import AddressRecord, get_addr_key, parse_address
from pyclickplc.banks import DEFAULT_RETENTIVE
from pyclickplc.blocks import parse_block_tag

from pyrung import PLC, Block, TagType
from pyrung.click import CodegenIdentityError, TagMap, ladder_to_pyrung, ladder_to_pyrung_project
from pyrung.click.codegen import api
from tests.click.helpers import exec_with_source
from tests.click.test_nickname_round_trip import codegen_differences, tag_map_export

# Each bank's data type and an initial value that is not the type default.
BANKS = {
    "X": ("BIT", "1"),
    "Y": ("BIT", "1"),
    "C": ("BIT", "1"),
    "T": ("BIT", "1"),
    "CT": ("BIT", "1"),
    "DS": ("INT", "42"),
    "DD": ("INT2", "100000"),
    "DH": ("HEX", "00FF"),
    "DF": ("FLOAT", "1.5"),
    "TD": ("INT", "42"),
    "CTD": ("INT2", "100000"),
    "TXT": ("TEXT", "a"),
}
PARSE: dict[str, Callable[[str], object]] = {
    "BIT": lambda text: text == "1",
    "INT": lambda text: int(text or 0),
    "INT2": lambda text: int(text or 0),
    "HEX": lambda text: int(text or "0", 16),
    "FLOAT": lambda text: float(text or 0),
    "TEXT": lambda text: text or "\0",
}

# (address, nickname, retentive, comment) and, if it is not the one in BANKS, the initial value.
Row = tuple


def _addr(bank: str, number: int) -> str:
    return f"{bank}{number:03}" if bank in {"X", "Y"} else f"{bank}{number}"


def _write(tmp_path: Path, rows: list[Row], rungs: tuple[str, ...]) -> tuple[Path, Path]:
    """Write a program and its nickname CSV, and return their paths."""
    header = list(CSV_HEADER)
    main = tmp_path / "main.csv"
    with main.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for i, instruction in enumerate(rungs):
            # A pin such as .reset() is a row of the rung above it.
            marker = "" if instruction.startswith(".") else "R"
            writer.writerow([marker, f"X{21 + i:03}", *["-"] * 30, instruction])
    nicknames = tmp_path / "nicknames.csv"
    with nicknames.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["Address", "Data Type", "Nickname", "Initial Value", "Retentive", "Address Comment"]
        )
        for address, nickname, retentive, comment, *initial in rows:
            data_type, value = BANKS[parse_address(address)[0]]
            if initial:
                value = initial[0]
            yes_no = "Yes" if retentive else "No"
            writer.writerow([address, data_type, nickname, value, yes_no, comment])
    return main, nicknames


def _import(
    tmp_path: Path, export: str, rows: list[Row], rungs: tuple[str, ...] = ("out(C500)",)
) -> tuple[str, dict[str, Any], Path]:
    """Import a program with these nickname rows and run the generated declarations."""
    main, nicknames = _write(tmp_path, rows, rungs)
    if export == "single":
        code = ladder_to_pyrung(main, nickname_csv=nicknames)
    else:
        files = ladder_to_pyrung_project(main, nickname_csv=nicknames)
        code = files["src/plc/tags.py"]
        (tmp_path / "first_export.csv").write_text(files["nicknames.pyrung.csv"], encoding="utf-8")
    namespace: dict[str, Any] = {}
    exec_with_source(code, namespace)
    return code, namespace, nicknames


def _settings(row: AddressRecord) -> tuple[bool, object]:
    """Return the Retentive setting and the default that the tag of *row* must have."""
    parse = PARSE[BANKS[row.memory_type][0]]
    return row.retentive, parse("" if row.retentive else row.initial_value)


def _comment(row: AddressRecord) -> str:
    return parse_block_tag(row.comment).remaining_text.strip()


def _check_every_row(namespace: dict[str, Any], nicknames: Path) -> None:
    """Compare each CSV row with the bank tag at its address."""
    records = pyclickplc.read_csv(nicknames)
    assert records
    for row in records.values():
        bank = namespace[row.memory_type.lower()]
        tag = bank[row.address]
        assert (tag.retentive, tag.default) == _settings(row), row
        if not row.nickname:
            # A tag that has no nickname has its comment on the bank slot.
            assert bank.slot(row.address).comment == _comment(row), row


def _stored(path: Path) -> dict[int, tuple[object, ...]]:
    """Return the cells of each row. An empty initial value is the same value as a zero.

    A row that only has the settings of its bank is left out, as the export does.
    """
    rows = {
        key: (
            row.nickname,
            row.comment,
            row.retentive,
            PARSE[BANKS[row.memory_type][0]](row.initial_value),
        )
        for key, row in pyclickplc.read_csv(path).items()
    }
    return {key: cells for key, cells in rows.items() if cells != ("", "", False, False)}


def _check_round_trip(namespace: dict[str, Any], nicknames: Path, tmp_path: Path) -> None:
    """Export the tags with and without the imported file, and compare each row.

    ``project_to_csv.py`` passes the imported file, so its export must hold the same rows,
    with the stored initial value of each retentive row.
    """
    kept = tmp_path / "kept.csv"
    namespace["mapping"].to_nickname_file(
        kept, blocks=namespace["blocks"], base=nicknames, base_export=tmp_path / "first_export.csv"
    )
    assert _stored(kept) == _stored(nicknames)

    out = tmp_path / "exported.csv"
    namespace["mapping"].to_nickname_file(out, blocks=namespace["blocks"])
    exported = pyclickplc.read_csv(out)
    named = [row.nickname for row in exported.values() if row.nickname]
    assert len(named) == len(set(named))
    for key, row in pyclickplc.read_csv(nicknames).items():
        comment = _comment(row)
        if key not in exported:
            # The export leaves out a row that only has the settings of its bank.
            bank_default = (
                DEFAULT_RETENTIVE[row.memory_type],
                PARSE[BANKS[row.memory_type][0]](""),
            )
            assert (_settings(row), comment) == (bank_default, ""), row
            continue
        assert _settings(exported[key]) == _settings(row), row
        if not row.nickname:
            # The export marks each mapped input as [external].
            assert _comment(exported[key]).removeprefix("[external]").strip() == comment, row


# Each group makes the rows of one bank. *first* and *second* are two Retentive settings.


def _flat(bank: str, at: int, first: bool, second: bool) -> list[Row]:
    return [
        (_addr(bank, at), "", first, "blank row"),
        (_addr(bank, at + 1), "Named", second, ""),
        (_addr(bank, at + 2), _addr(bank, at + 2), first, ""),
    ]


def _blank(rows: list[Row]) -> list[Row]:
    """Clear the initial values, so only ``retentive=`` can say No in the generated code."""
    return [(*row, "") for row in rows]


def _block(bank: str, at: int, first: bool, second: bool) -> list[Row]:
    return [
        (_addr(bank, at), "", first, "<G:block> blank row"),
        (_addr(bank, at + 1), "Named", second, ""),
        (_addr(bank, at + 2), "", second, "</G:block>"),
    ]


def _udt(bank: str, at: int, first: bool, second: bool) -> list[Row]:
    return [
        (_addr(bank, at), "", first, "<M.v:udt> blank row"),
        (_addr(bank, at + 1), "Named", second, ""),
        (_addr(bank, at + 2), "", second, "another"),
        (_addr(bank, at + 3), "", first, "</M.v:udt>"),
    ]


def _udt_of_two_fields(bank: str, at: int, first: bool, second: bool) -> list[Row]:
    return [
        (_addr(bank, at), "", first, "<M.v:udt>"),
        (_addr(bank, at + 1), "", second, "</M.v:udt>"),
        (_addr(bank, at + 2), "", second, "<M.w:udt>"),
        (_addr(bank, at + 3), "", first, "</M.w:udt> blank row"),
    ]


def _udt_of_one(bank: str, at: int, first: bool, second: bool) -> list[Row]:
    return [
        (_addr(bank, at), "", first, "<M.v:udt /> blank row"),
        (_addr(bank, at + 1), "M_w", second, "<M.w:udt />"),
    ]


def _udt_that_becomes_blocks(bank: str, at: int, first: bool, second: bool) -> list[Row]:
    return [
        (_addr(bank, at), "", first, "<M.v:udt>"),
        (_addr(bank, at + 1), "", second, "</M.v:udt>"),
        (_addr(bank, at + 2), "", second, "<M.w:udt /> blank row"),
    ]


def _named_array(bank: str, at: int, first: bool, second: bool) -> list[Row]:
    return [
        (_addr(bank, at), "Ch1_v", first, "<Ch:named_array(3,1)>"),
        (_addr(bank, at + 1), "Ch2_v", second, ""),
        (_addr(bank, at + 2), "", second, "</Ch:named_array(3,1)> blank row"),
    ]


def _named_array_with_gaps(bank: str, at: int, first: bool, second: bool) -> list[Row]:
    return [
        (_addr(bank, at), "Ch1_a", first, "<Ch:named_array(2,4)>"),
        (_addr(bank, at + 1), "Ch1_b", second, ""),
        (_addr(bank, at + 2), "", first, "gap"),
        (_addr(bank, at + 3), "", second, ""),
        (_addr(bank, at + 4), "Ch2_a", second, ""),
        (_addr(bank, at + 5), "", first, "blank field"),
        (_addr(bank, at + 6), "", second, ""),
        (_addr(bank, at + 7), "", first, "</Ch:named_array(2,4)> last gap"),
    ]


def _named_array_of_one(bank: str, at: int, first: bool, second: bool) -> list[Row]:
    return [
        (_addr(bank, at), "Ch_a", first, "<Ch:named_array(1,3)>"),
        (_addr(bank, at + 1), "Ch_b", second, ""),
        (_addr(bank, at + 2), "", second, "</Ch:named_array(1,3)> gap"),
    ]


def _named_array_with_inner_gap(bank: str, at: int, first: bool, second: bool) -> list[Row]:
    return [
        (_addr(bank, at), "Ch1_a", first, "<Ch:named_array(2,3)>"),
        (_addr(bank, at + 1), "", second, "inner gap"),
        (_addr(bank, at + 2), "Ch1_b", second, ""),
        (_addr(bank, at + 3), "Ch2_a", first, ""),
        (_addr(bank, at + 4), "", first, ""),
        (_addr(bank, at + 5), "Ch2_b", second, "</Ch:named_array(2,3)>"),
    ]


Group = Callable[[str, int, bool, bool], list[Row]]
GROUPS: list[Group] = [
    _flat,
    _block,
    _udt,
    _udt_of_two_fields,
    _udt_of_one,
    _udt_that_becomes_blocks,
    _named_array,
    _named_array_with_gaps,
    _named_array_of_one,
    _named_array_with_inner_gap,
]
PAIRS = [(False, False), (False, True), (True, False), (True, True)]


def _start(bank: str) -> int:
    return 1 if bank in {"X", "Y"} else 101


@pytest.mark.parametrize("pair", PAIRS)
@pytest.mark.parametrize("bank", BANKS)
@pytest.mark.parametrize("group", GROUPS)
@pytest.mark.parametrize("export", ["single", "project"])
def test_import_keeps_every_row(
    tmp_path: Path, export: str, group: Group, bank: str, pair: tuple[bool, bool]
) -> None:
    rows = group(bank, _start(bank), *pair)
    _, namespace, nicknames = _import(tmp_path, export, rows)
    _check_every_row(namespace, nicknames)


@pytest.mark.parametrize("pair", PAIRS)
@pytest.mark.parametrize("bank", BANKS)
@pytest.mark.parametrize("group", GROUPS)
def test_project_export_keeps_every_row(
    tmp_path: Path, group: Group, bank: str, pair: tuple[bool, bool]
) -> None:
    rows = group(bank, _start(bank), *pair)
    _, namespace, nicknames = _import(tmp_path, "project", rows)
    _check_round_trip(namespace, nicknames, tmp_path)


@pytest.mark.parametrize("loaded", ["", "other"])
@pytest.mark.parametrize("pair", PAIRS)
@pytest.mark.parametrize(("bank", "other"), [("C", "1"), ("DS", "5"), ("DF", "2.5"), ("TXT", "b")])
@pytest.mark.parametrize(
    "group",
    [_named_array, _named_array_with_gaps, _named_array_with_inner_gap, _udt, _udt_of_two_fields],
)
def test_project_export_keeps_the_stored_value_beside_other_defaults(
    tmp_path: Path, group: Group, bank: str, other: str, pair: tuple[bool, bool], loaded: str
) -> None:
    """A structure's field takes its default from a row that a CLICK loads.

    A retentive row beside it keeps its own stored value, which is the one in ``BANKS``.
    """
    value = other if loaded else ""
    rows = [row if row[2] else (*row, value) for row in group(bank, 101, *pair)]
    _, namespace, nicknames = _import(tmp_path, "project", rows)
    _check_round_trip(namespace, nicknames, tmp_path)


@pytest.mark.parametrize("retentive", [False, True])
@pytest.mark.parametrize("nickname", ["", "Named"])
@pytest.mark.parametrize(
    ("bank", "rung"),
    [
        ("T", "copy(T1,C500)"),
        ("CT", "copy(CT1,C500)"),
        ("TD", "copy(TD1,DS900)"),
        ("CTD", "copy(CTD1,DD900)"),
    ],
)
def test_project_export_keeps_a_timer_or_counter_address_that_a_rung_only_reads(
    tmp_path: Path, bank: str, rung: str, nickname: str, retentive: bool
) -> None:
    rows = [(f"{bank}1", nickname, retentive, "")]
    _, namespace, nicknames = _import(tmp_path, "project", rows, (rung,))
    _check_round_trip(namespace, nicknames, tmp_path)
    if nickname:
        exported = pyclickplc.read_csv(tmp_path / "exported.csv")
        assert [row.nickname for row in exported.values()] == [nickname]


@pytest.mark.parametrize("name", ["T", "TD", "CT", "CTD", "C"])
def test_project_export_writes_no_bank_rows_for_a_group_with_the_name_of_a_bank(
    tmp_path: Path, name: str
) -> None:
    rows = [("DS101", "Hot", True, f"<{name}:block>"), ("DS102", "Cold", True, f"</{name}:block>")]
    _, namespace, nicknames = _import(tmp_path, "project", rows)
    _check_round_trip(namespace, nicknames, tmp_path)
    exported = pyclickplc.read_csv(tmp_path / "exported.csv")
    assert [row.display_address for row in exported.values()] == ["DS101", "DS102"]


@pytest.mark.parametrize("name", ["T", "DS"])
def test_export_keeps_a_hand_written_block_that_stands_for_a_bank(
    tmp_path: Path, name: str
) -> None:
    block = Block(name, TagType.BOOL if name == "T" else TagType.INT, 1, 9000)
    block.slot(3, name="Foo")
    block.slot(8000, name="PastTheBank")
    out = tmp_path / "out.csv"
    TagMap([]).to_nickname_file(out, blocks=[block])
    assert [row.display_address for row in pyclickplc.read_csv(out).values()] == [f"{name}3"]


@pytest.mark.parametrize("group", GROUPS)
@pytest.mark.parametrize("pair", PAIRS)
def test_import_keeps_every_row_that_a_rung_uses(
    tmp_path: Path, group: Group, pair: tuple[bool, bool]
) -> None:
    rows = group("DS", 101, *pair)
    rungs = tuple(f"copy({row[0]},DS900)" for row in rows)
    _, namespace, nicknames = _import(tmp_path, "single", rows, rungs)
    _check_every_row(namespace, nicknames)


@pytest.mark.parametrize(
    "initial_values", [("42", "42", "42", "42"), ("9", "5", "10", "15")], ids=["same", "auto"]
)
@pytest.mark.parametrize("pair", PAIRS)
def test_a_udt_default_follows_the_retentive_setting_of_its_own_row(
    tmp_path: Path, initial_values: tuple[str, ...], pair: tuple[bool, bool]
) -> None:
    settings = [pair[0], pair[1], pair[1], pair[1]]
    comments = ["<M.v:udt>", "", "", "</M.v:udt>"]
    rows = [(f"DS{101 + i}", "", settings[i], comments[i], initial_values[i]) for i in range(4)]
    _, namespace, nicknames = _import(tmp_path, "single", rows)
    _check_every_row(namespace, nicknames)


@pytest.mark.parametrize("bank", BANKS)
@pytest.mark.parametrize("export", ["single", "project"])
def test_a_udt_row_with_only_its_marker_has_the_bank_default(
    tmp_path: Path, export: str, bank: str
) -> None:
    at = _start(bank)
    default = DEFAULT_RETENTIVE[bank]
    rows = [
        (_addr(bank, at), "", default, "<M.v:udt>", ""),
        (_addr(bank, at + 1), "", not default, ""),
        (_addr(bank, at + 3), "", default, "</M.v:udt>", ""),
    ]
    _, namespace, nicknames = _import(tmp_path, export, rows)
    _check_every_row(namespace, nicknames)
    # The CSV has no row for the third address.
    assert namespace[bank.lower()][at + 2].retentive is default


TIMER = ("on_delay(T1,TD1,preset=5,unit=Tms)",)
COUNTER = ("count_up(CT1,CTD1,preset=5)", ".reset()")


@pytest.mark.parametrize("pair", PAIRS)
@pytest.mark.parametrize("nickname", ["", "Ti"])
@pytest.mark.parametrize(
    ("done", "acc", "rungs"), [("T", "TD", TIMER), ("CT", "CTD", COUNTER)], ids=["timer", "counter"]
)
@pytest.mark.parametrize("export", ["single", "project"])
def test_import_keeps_the_rows_of_a_timer_or_counter(
    tmp_path: Path,
    export: str,
    done: str,
    acc: str,
    rungs: tuple[str, ...],
    nickname: str,
    pair: tuple[bool, bool],
) -> None:
    rows = [
        (f"{done}1", nickname and f"{nickname}_Done", pair[0], "done"),
        (f"{acc}1", nickname and f"{nickname}_Acc", pair[1], "acc"),
    ]
    _, namespace, nicknames = _import(tmp_path, export, rows, rungs)
    _check_every_row(namespace, nicknames)
    if export == "project":
        _check_round_trip(namespace, nicknames, tmp_path)


def test_a_timer_starts_from_the_initial_value_of_its_accumulator(tmp_path: Path) -> None:
    rows = [("T1", "", False, ""), ("TD1", "", False, "")]
    _, namespace, _ = _import(tmp_path, "single", rows, TIMER)
    assert PLC(namespace["logic"]).current_state.tags["TD1"] == 42


@pytest.mark.parametrize("bank", BANKS)
def test_bank_defaults_write_no_settings(tmp_path: Path, bank: str) -> None:
    at = _start(bank)
    rows = [
        (_addr(bank, at), "Speed", DEFAULT_RETENTIVE[bank], "", ""),
        (_addr(bank, at + 1), "", DEFAULT_RETENTIVE[bank], "", ""),
    ]
    code, *_ = _import(tmp_path, "single", rows)
    assert "retentive" not in code
    assert "default" not in code


def test_an_inner_gap_in_a_named_array_is_a_warning_or_an_error(tmp_path: Path) -> None:
    rows = _named_array_with_inner_gap("DS", 101, False, False)
    _, nicknames = _write(tmp_path, rows, ("out(C500)",))
    mapping = TagMap.from_nickname_file(nicknames)
    assert mapping.structures == ()
    assert mapping.structure_warnings == (
        "pyrung imported the named array 'Ch' as separate tags, because it has a gap before a "
        "named field.",
    )
    assert mapping.resolve("Ch1_b") == "DS103"
    with pytest.raises(ValueError, match="'Ch' has a gap before a named field"):
        TagMap.from_nickname_file(nicknames, mode="strict")


# Each of these takes one setting away from the declarations that codegen has collected.


def _clear(name: str) -> Callable[[Any], None]:
    return lambda collection: getattr(collection, name).clear()


def _clear_tag_retentive(collection: Any) -> None:
    for decl in collection.tags.values():
        decl.retentive = None


def _clear_structure(name: str) -> Callable[[Any], None]:
    def clear(collection: Any) -> None:
        for decl in collection.structures:
            getattr(decl, name).clear()

    return clear


def _clear_block_retentive(collection: Any) -> None:
    for decl in collection.plain_blocks:
        for slot in decl.slots.values():
            slot.retentive = True


def _clear_clone_retentive(collection: Any) -> None:
    for decl in collection.timer_counter_clones:
        decl.retentive.clear()


@pytest.mark.parametrize(
    ("rows", "rungs", "lose", "message"),
    [
        (_blank(_flat("DS", 101, False, False)), (), _clear_tag_retentive, "DS102"),
        (_blank(_flat("DS", 101, False, False)), (), _clear("unmapped_retentive"), "DS101"),
        (_flat("C", 101, False, False), (), _clear("unmapped_defaults"), "C101"),
        (_block("DS", 101, False, True), (), _clear_block_retentive, r"DS101 \(G1\)"),
        (
            _udt("DS", 101, False, True),
            (),
            _clear_structure("field_slot_retentive"),
            r"DS102 \(Named\)",
        ),
        (
            [(*_udt("DS", 101, False, False)[i], value) for i, value in enumerate("5955")],
            (),
            _clear_structure("field_slot_default"),
            r"DS102 \(Named\)",
        ),
        (
            _named_array("DS", 101, False, True),
            (),
            _clear_structure("field_slot_retentive"),
            r"DS102 \(Ch2_v\)",
        ),
        (
            [("T1", "", True, ""), ("TD1", "", True, "")],
            TIMER,
            _clear_clone_retentive,
            r"\n  T1 Retentive: the nickname CSV needs Yes, but the generated code exports No\.\n",
        ),
        (
            [("T1", "", False, ""), ("TD1", "", False, "")],
            TIMER,
            _clear("mapped_slot_settings"),
            r"\n  TD1 Initial Value: the nickname CSV needs .42., "
            r"but the generated code exports no value\.$",
        ),
    ],
)
def test_the_self_check_finds_a_lost_setting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rows: list[Row],
    rungs: tuple[str, ...],
    lose: Callable[[Any], None],
    message: str,
) -> None:
    collect = api._collect_operands

    def collect_and_lose(*args: Any, **kwargs: Any) -> Any:
        collection = collect(*args, **kwargs)
        lose(collection)
        return collection

    main, nicknames = _write(tmp_path, rows, rungs or ("out(C500)",))
    ladder_to_pyrung(main, nickname_csv=nicknames)
    ladder_to_pyrung_project(main, nickname_csv=nicknames)
    monkeypatch.setattr(api, "_collect_operands", collect_and_lose)
    with pytest.raises(CodegenIdentityError, match=message):
        ladder_to_pyrung(main, nickname_csv=nicknames)
    with pytest.raises(CodegenIdentityError, match=message):
        ladder_to_pyrung_project(main, nickname_csv=nicknames)
    ladder_to_pyrung(main, nickname_csv=nicknames, validate=False)
    # The project still saves the first export of the code that it generated.
    files = ladder_to_pyrung_project(main, nickname_csv=nicknames, validate=False)
    assert "nicknames.pyrung.csv" in files


def test_the_self_check_names_each_address_and_setting_that_differs() -> None:
    """The error lists one line per differing setting, so a user can report the rows."""

    def record(address: str, **settings: Any) -> tuple[int, AddressRecord]:
        memory_type, index = parse_address(address)
        data_type = pyclickplc.banks.BANKS[memory_type].data_type
        row = AddressRecord(memory_type, index, data_type=data_type, **settings)
        return get_addr_key(memory_type, index), row

    imported = dict(
        [
            record("DS1", nickname="Speed", initial_value="7", retentive=True),
            record("C2", initial_value="1"),
            record("SD21", nickname="Nick21", initial_value="5", retentive=True),
        ]
    )
    exported = dict(
        [
            record("DS1", nickname="Speed", initial_value="3"),
            record("SD21", nickname="Nick21", initial_value="6"),
        ]
    )

    with pytest.raises(CodegenIdentityError) as raised:
        api._verify_codegen_identity(imported, exported)

    assert str(raised.value) == (
        "The generated code would not rebuild these settings of the nickname CSV. This is a "
        "bug in pyrung. Please report it with your nickname CSV.\n"
        "  C2 Initial Value: the nickname CSV needs '1', but the generated code exports no "
        "value.\n"
        "  DS1 (Speed) Retentive: the nickname CSV needs Yes, but the generated code exports "
        "No.\n"
        "  DS1 (Speed) Initial Value: the nickname CSV needs no value, but the generated code "
        "exports '3'.\n"
        "  SD21 (Nick21) Initial Value: the nickname CSV needs '5', but the generated code "
        "exports '6'."
    )
    assert str(raised.value).isascii()


# The generated project must export what the tag map alone exports.


def _check_matches_tag_map(namespace: dict[str, Any], nicknames: Path, tmp_path: Path) -> None:
    """Compare the generated project's export with the export of the tag map alone, by row.

    ``CODEGEN_EXCLUSIONS`` in ``test_nickname_round_trip`` names the differences left out.
    """
    by_code = tmp_path / "by_code.csv"
    namespace["mapping"].to_nickname_file(by_code, blocks=namespace["blocks"])
    by_tag_map = tag_map_export(nicknames, tmp_path)
    assert pyclickplc.read_csv(by_tag_map.path)
    rows = codegen_differences(by_tag_map, by_code)
    assert not rows, "\n".join(rows)


def _with_named_comments(rows: list[Row]) -> list[Row]:
    """Give each row that has a nickname a comment of its own, after any marker."""
    return [
        (address, nickname, retentive, f"{comment} about {nickname}".strip(), *initial)
        if nickname
        else (address, nickname, retentive, comment, *initial)
        for address, nickname, retentive, comment, *initial in rows
    ]


@pytest.mark.parametrize("pair", [(False, True), (True, False)])
@pytest.mark.parametrize("bank", BANKS)
@pytest.mark.parametrize("group", GROUPS)
def test_project_export_matches_the_tag_map_export(
    tmp_path: Path, group: Group, bank: str, pair: tuple[bool, bool]
) -> None:
    rows = _with_named_comments(group(bank, _start(bank), *pair))
    _, namespace, nicknames = _import(tmp_path, "project", rows)
    _check_matches_tag_map(namespace, nicknames, tmp_path)


@pytest.mark.parametrize(
    ("done", "acc", "acc_meta", "rungs"),
    [
        ("T", "TD", "[min=0, max=900, uom=ms]", TIMER),
        ("CT", "CTD", "[readonly, choices=Empty:0|Full:5]", COUNTER),
    ],
    ids=["timer", "counter"],
)
def test_project_export_keeps_the_metadata_of_a_timer_or_counter(
    tmp_path: Path, done: str, acc: str, acc_meta: str, rungs: tuple[str, ...]
) -> None:
    rows = [
        (f"{done}1", "Ti_Done", False, "[public] done"),
        (f"{acc}1", "Ti_Acc", False, f"{acc_meta} acc"),
    ]
    code, namespace, nicknames = _import(tmp_path, "project", rows, rungs)
    assert "Ti = " in code  # the rows are one Timer or Counter
    _check_matches_tag_map(namespace, nicknames, tmp_path)


def test_project_export_keeps_a_tag_named_after_its_address(tmp_path: Path) -> None:
    rows = [("X021", "X021", False, "[public] start"), ("C500", "C500", False, "lamp")]
    _, namespace, nicknames = _import(tmp_path, "project", rows)
    _check_matches_tag_map(namespace, nicknames, tmp_path)
    exported = pyclickplc.read_csv(tmp_path / "by_code.csv")
    x021, c500 = (exported[get_addr_key(*parse_address(a))] for a in ("X021", "C500"))
    assert (x021.nickname, x021.comment) == ("X021", "[external, public] start")
    assert (c500.nickname, c500.comment) == ("", "lamp")


@pytest.mark.parametrize(
    "rows",
    [
        [("DS101", "Speed", False, "<M.v:udt /> about"), ("DS102", "M_w", True, "<M.w:udt />")],
        [
            ("DS101", "Left", False, "<M.v:udt> left one"),
            ("DS102", "Right", True, "</M.v:udt>"),
            ("C101", "M1_on", False, "<M.on:udt>"),
            ("C102", "", True, "</M.on:udt> blank"),
        ],
    ],
    ids=["one_instance", "two_instances"],
)
def test_project_export_keeps_the_nicknames_and_marker_of_a_udt(
    tmp_path: Path, rows: list[Row]
) -> None:
    _, namespace, nicknames = _import(tmp_path, "project", rows)
    _check_matches_tag_map(namespace, nicknames, tmp_path)
    exported = pyclickplc.read_csv(tmp_path / "by_code.csv")
    for address, nickname, _retentive, comment in rows:
        row = exported[get_addr_key(*parse_address(address))]
        assert parse_block_tag(row.comment).name == parse_block_tag(comment).name, row
        if nickname:
            assert row.nickname == nickname, row


def test_project_keeps_the_sc_and_sd_rows_in_system_tags(tmp_path: Path) -> None:
    main, nicknames = _write(tmp_path, [], ("out(SC100)", "out(C500)"))
    nicknames.write_text(
        "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n"
        'SC1,BIT,"_Always_ON",0,No,""\n'
        'SC2,BIT,"_1st_SCAN",0,No,"[public] first pass"\n'
        'SC7,BIT,"_1sec_Clock",0,No,"Heartbeat"\n'
        'SC100,BIT,"_Port_2_Ready_Flag",1,No,"[public] check wiring"\n'
        'SC101,BIT,"My_Flag",0,No,"mine"\n'
        'SD13,INT,"_Fixed_Scan_Time_Setup",1,No,""\n'
        'SD29,INT,"_RTC_New_Year(4 digits)",0,No,"year [readonly]"\n'
        'SD40,INT,"_Port1_Received_Data_Len",0,No,"[readonly, public] bytes in"\n'
        'SD41,INT,"_Port1_No_Comm_Time",7,No,"timeout"\n'
        'SD42,INT,"_Port1_Rcv_Pkt_High_Cnt",0,No,"packets [readonly]"\n'
        'SD150,INT,"_RemotePLC_Connect_Cnt",0,No,""\n'
        'SD1000,INT,"My_Word",0,No,"[public] word"\n',
        encoding="utf-8",
    )
    files = ladder_to_pyrung_project(main, nickname_csv=nicknames)
    tags, system_tags = files["src/plc/tags.py"], files["src/plc/system_tags.py"]
    assert (
        "sc.slot(100, name='_Port_2_Ready_Flag', comment='check wiring', public=True,"
        " default=True)\n"
        "_Port_2_Ready_Flag = sc[100]\n"
    ) in system_tags
    # A bank refuses readonly= at a system point, so the flags stay in the comment.
    assert (
        "sd.slot(40, name='_Port1_Received_Data_Len', comment='[readonly, public] bytes in')"
    ) in system_tags
    assert "sd.slot(42, name='_Port1_Rcv_Pkt_High_Cnt', comment='packets [readonly]')" in (
        system_tags
    )
    assert "sd.slot(41, name='_Port1_No_Comm_Time', comment='timeout', default=7)" in system_tags
    assert "sd.slot(150, name='_RemotePLC_Connect_Cnt')\n" in system_tags
    # An address that a system tag holds gets its row's settings and no name.
    assert "sc.slot(2, comment='first pass', public=True)\n" in system_tags
    assert "sc.slot(7, comment='Heartbeat')\n" in system_tags
    assert "sd.slot(13, default=1)\n" in system_tags
    assert "sd.slot(29, comment='year [readonly]')\n" in system_tags
    assert "sc.slot(1," not in system_tags
    assert "_Port" not in tags and "_RemotePLC" not in tags
    assert "sc.slot(101, name='My_Flag', comment='mine')" in tags
    assert "from .system_tags import _Port_2_Ready_Flag" in files["src/plc/main.py"]
    # main imports system_tags.py when it uses none of its names, so the export has the rows.
    (tmp_path / "unused").mkdir()
    unused_main, _ = _write(tmp_path / "unused", [], ("out(C500)",))
    unused = ladder_to_pyrung_project(unused_main, nickname_csv=nicknames)
    assert "from . import system_tags  # noqa: F401" in unused["src/plc/main.py"]
    single = ladder_to_pyrung(main, nickname_csv=nicknames)
    assert "sc.slot(100, name='_Port_2_Ready_Flag'" in single
    assert "sd.slot(13, default=1)\n" in single
    exec_with_source(single, {})

    namespace: dict[str, Any] = {}
    exec_with_source(tags, namespace)
    exec_with_source(system_tags.replace("from .tags import blocks\n", ""), namespace)
    assert namespace["_Port_2_Ready_Flag"].name == "_Port_2_Ready_Flag"
    _check_matches_tag_map(namespace, nicknames, tmp_path)
    exported = pyclickplc.read_csv(tmp_path / "by_code.csv")
    # SC1 holds only CLICK's own name, so the export leaves it out.
    assert [
        (row.display_address, row.nickname, row.initial_value, row.comment)
        for row in exported.values()
    ] == [
        ("SC2", "_1st_SCAN", "0", "[public] first pass"),
        ("SC7", "_1sec_Clock", "0", "Heartbeat"),
        ("SC100", "_Port_2_Ready_Flag", "1", "[public] check wiring"),
        ("SC101", "My_Flag", "0", "mine"),
        ("SD13", "_Fixed_Scan_Time_Setup", "1", ""),
        ("SD29", "_RTC_New_Year(4 digits)", "0", "year [readonly]"),
        ("SD40", "_Port1_Received_Data_Len", "0", "[readonly, public] bytes in"),
        ("SD41", "_Port1_No_Comm_Time", "7", "timeout"),
        ("SD42", "_Port1_Rcv_Pkt_High_Cnt", "0", "packets [readonly]"),
        ("SD150", "_RemotePLC_Connect_Cnt", "0", ""),
        ("SD1000", "My_Word", "0", "[public] word"),
    ]


def test_project_keeps_the_comment_parts_pyrung_does_not_read_at_a_system_address(
    tmp_path: Path,
) -> None:
    main, nicknames = _write(tmp_path, [], ("out(C500)",))
    nicknames.write_text(
        "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n"
        'SC2,BIT,"_1st_SCAN",0,No,"<Cmd.Params bg=""Green""> first pass"\n'
        'SC7,BIT,"_1sec_Clock",0,No,"[public, lock] Heartbeat"\n',
        encoding="utf-8",
    )
    files = ladder_to_pyrung_project(main, nickname_csv=nicknames)
    tags, system_tags = files["src/plc/tags.py"], files["src/plc/system_tags.py"]
    assert (
        "sc.slot(2, comment='first pass', comment_extra='<Cmd.Params bg=\"Green\">')\n"
    ) in system_tags
    assert "sc.slot(7, comment='Heartbeat', public=True, comment_extra='[lock]')\n" in system_tags

    namespace: dict[str, Any] = {}
    exec_with_source(tags, namespace)
    exec_with_source(system_tags.replace("from .tags import blocks\n", ""), namespace)
    _check_matches_tag_map(namespace, nicknames, tmp_path)
    exported = pyclickplc.read_csv(tmp_path / "by_code.csv")
    assert [(row.display_address, row.comment) for row in exported.values()] == [
        ("SC2", '<Cmd.Params bg="Green"> first pass'),
        ("SC7", "[public, lock] Heartbeat"),
    ]


def test_project_exports_an_sc_or_sd_row_that_has_a_setting_and_no_nickname(
    tmp_path: Path,
) -> None:
    main, nicknames = _write(tmp_path, [], ("out(C500)",))
    nicknames.write_text(
        "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n"
        'C500,BIT,"Lamp",0,No,""\n'
        'SC26,BIT,"",0,No,"check wiring"\n'
        'SD300,INT,"",7,No,""\n',
        encoding="utf-8",
    )
    tags = ladder_to_pyrung_project(main, nickname_csv=nicknames)["src/plc/tags.py"]
    assert "sc.slot(26, comment='check wiring')\n" in tags
    assert "sd.slot(300, default=7)\n" in tags

    namespace: dict[str, Any] = {}
    exec_with_source(tags, namespace)
    _check_matches_tag_map(namespace, nicknames, tmp_path)
    exported = pyclickplc.read_csv(tmp_path / "by_code.csv")
    # CLICK names SC26, so its row gets that nickname. The catalog has no name for SD300.
    assert [
        (row.display_address, row.nickname, row.initial_value, row.comment)
        for row in exported.values()
    ] == [
        ("C500", "Lamp", "0", ""),
        ("SC26", "_Watchdog Timer Error", "0", "check wiring"),
        ("SD300", "", "7", ""),
    ]
