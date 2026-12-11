"""Row-level tests of ``merge_nickname_records``: the imported file, its first export, and now."""

from __future__ import annotations

from pathlib import Path

import pytest
from pyclickplc.addresses import AddressRecord

from pyrung import Bool, Char, Program, out, rung
from pyrung.click import ClickBlocks, TagMap
from pyrung.click.tag_map._merge import _merge_comment, merge_nickname_records
from pyrung.click.validation import CLK_TXT_INITIAL_REFUSED, CLK_TXT_INITIAL_VALUE


def row(address: str, nickname: str = "", value: str = "", retentive=None, comment: str = ""):
    return AddressRecord.from_address(
        address, nickname=nickname, initial_value=value, retentive=retentive, comment=comment
    )


def keyed(*rows: AddressRecord) -> dict[int, AddressRecord]:
    return {r.addr_key: r for r in rows}


def merge_one(base, base_export, current) -> AddressRecord | None:
    """Merge one address. Pass None for a side that has no row there."""
    sides = [keyed(r) if r is not None else {} for r in (base, base_export, current)]
    merged = merge_nickname_records(*sides)
    assert len(merged) <= 1
    return next(iter(merged.values()), None)


def test_no_edit_keeps_the_base_text():
    base = row("DH1", "Status", "037F", comment="Status  word [readonly]")
    first = row("DH1", "Status", "37F", comment="[readonly] Status word")
    assert merge_one(base, first, first) is base


def test_a_changed_nickname_keeps_the_other_cells():
    base = row("DS1", "Speed", "100", True, "[min=0]  fast")
    first = row("DS1", "Speed", "0", True, "[min=0] fast")
    now = row("DS1", "Rate", "0", True, "[min=0] fast")
    assert merge_one(base, first, now) == row("DS1", "Rate", "100", True, "[min=0]  fast")


def test_a_changed_value_is_written_as_the_program_writes_it():
    base = row("DH1", "Mask", "0010", False)
    first = row("DH1", "Mask", "10", False)
    now = row("DH1", "Mask", "20", False)
    assert merge_one(base, first, now) == row("DH1", "Mask", "20", False)


def test_a_retentive_change_takes_the_program_value():
    base = row("DS1", "Count", "7", True)
    first = row("DS1", "Count", "0", True)
    now = row("DS1", "Count", "0", False)
    assert merge_one(base, first, now) == row("DS1", "Count", "0", False)


def test_an_unnamed_base_row_survives():
    base = row("C5", "", "1", False, "Spare")
    assert merge_one(base, None, None) is base


def test_a_row_the_program_adds_alone_is_left_out():
    """The first export named a blank slot. The base had no row, and nothing changed."""
    added = row("C7", "Sts_State21")
    assert merge_one(None, added, added) is None


def test_a_deleted_retentive_tag_keeps_the_stored_value_on_its_address():
    base = row("DS4", "State", "2", True, "[public]")
    first = row("DS4", "State", "0", True, "[public]")
    assert merge_one(base, first, None) == row("DS4", "", "2", True)


def test_a_deleted_tag_with_nothing_left_is_left_out():
    base = row("DS3", "Recipe", "-5", False)
    assert merge_one(base, base, None) is None


def test_a_new_tag_is_written():
    now = row("DS9", "Fresh", "3", False, "new")
    assert merge_one(None, None, now) == now


@pytest.mark.parametrize(
    ("base", "first", "now", "expected"),
    [
        # The text changes. The base's metadata group stays where it was.
        ("Guard door [external]", "[external] Guard door", "[external] Gate", "Gate [external]"),
        # A flag joins the base's group, after its tokens.
        ("[public,lock]", "[public, lock]", "[readonly, public, lock]", "[public, lock, readonly]"),
        # A flag goes, and the others keep the base's spelling.
        ("[min=0,  max=10] x", "[min=0, max=10] x", "[max=10] x", "[max=10] x"),
        # A changed value replaces its token in place.
        ("[min=0, max=10]", "[min=0, max=10]", "[min=0, max=20]", "[min=0, max=20]"),
        # The base has no group. The new one goes after the marker.
        ("<A:block>  note", "<A:block> note", "<A:block> [public] note", "<A:block> [public] note"),
        # A renamed block keeps the base's text around it.
        (
            'note <A:block bg="Red">',
            '<A:block bg="Red"> note',
            '<B:block bg="Red"> note',
            'note <B:block bg="Red">',
        ),
        # A foreign marker the program did not touch keeps its place.
        (
            '<Cmd.Params bg="Green"> run  it',
            '<Cmd.Params bg="Green"> run it',
            '<Cmd.Params bg="Green"> stop',
            '<Cmd.Params bg="Green"> stop',
        ),
        # A bracket group that is the user's text stays text.
        ("see [note] here", "see [note] here", "see [note] there", "see [note] there"),
        # The program clears the comment.
        ("[public] x", "[public] x", "", ""),
    ],
)
def test_comment_merges_part_by_part(base: str, first: str, now: str, expected: str):
    assert _merge_comment(base, first, now) == expected


def test_comment_that_does_not_read_back_is_the_program_comment():
    """The merge would give choices= twice, so the result is the program's comment."""
    base = "[choices=A:1] [choices=B:2]"
    first = "[choices=A:1]"
    now = "[readonly, choices=A:1]"
    assert _merge_comment(base, first, now) == now


def test_to_nickname_file_needs_both_bases(tmp_path: Path):
    mapping = TagMap({}, include_system=False)
    with pytest.raises(ValueError, match="base= and base_export="):
        mapping.to_nickname_file(tmp_path / "out.csv", base=tmp_path / "in.csv")


def _write(path: Path, *lines: str) -> Path:
    header = "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment"
    path.write_bytes(("\r\n".join((header, *lines)) + "\r\n").encode("cp1252"))
    return path


_NEVER_LOADS = "A CLICK never loads the initial value of a retentive address."


def _file_advice(name: str, retentive: str = "No") -> str:
    """A copy on the first scan would overwrite a retentive value, so it gets no copy."""
    clear = f"Clear the Initial Value of TXT1 in {name}"
    if retentive == "Yes":
        return f"{clear}. {_NEVER_LOADS}"
    return f"{clear}, and copy '\\n' into TXT1 on the first scan."


def test_a_refused_value_in_the_base_names_the_base_file(tmp_path: Path):
    """The value comes from the file, so the advice is to change the file."""
    base = _write(tmp_path / "nicknames.csv", 'TXT1,TEXT,"Greeting","\n",Yes,""')
    first = _write(tmp_path / "first.csv", 'TXT1,TEXT,"Greeting",,Yes,""')
    tag = Char("Greeting", retentive=True)
    mapping = TagMap({tag: ClickBlocks().txt[1]}, include_system=False)
    with pytest.raises(ValueError) as refused:
        mapping.to_nickname_file(tmp_path / "out.csv", base=base, base_export=first)
    assert _file_advice("nicknames.csv", "Yes") in str(refused.value)


@pytest.mark.parametrize("retentive", ["Yes", "No"])
def test_a_refused_value_from_the_imported_file_names_the_file(tmp_path: Path, retentive: str):
    """No default in the program sets the value, so the advice is to change the file."""
    path = _write(tmp_path / "hand.csv", f'TXT1,TEXT,"Greeting","\n",{retentive},""')
    mapping = TagMap.from_nickname_file(path)
    with pytest.raises(ValueError) as refused:
        mapping.to_nickname_file(tmp_path / "out.csv")
    assert _file_advice("hand.csv", retentive) in str(refused.value)

    greeting = next(e.logical for e in mapping.tags() if e.logical.name == "Greeting")
    with Program() as logic:
        with rung(greeting == "A"):
            out(Bool("Hello"))
    report = mapping.validate(logic)
    messages = [f.message for f in report.errors if f.code == CLK_TXT_INITIAL_REFUSED]
    assert len(messages) == 1 and messages[0].endswith(_file_advice("hand.csv", retentive))


def test_a_value_from_the_imported_file_gets_file_advice_in_its_hint(tmp_path: Path):
    path = _write(tmp_path / "hand.csv", 'TXT1,TEXT,"Greeting",€,No,""')
    mapping = TagMap.from_nickname_file(path)
    greeting = next(e.logical for e in mapping.tags() if e.logical.name == "Greeting")
    with Program() as logic:
        with rung(greeting == "A"):
            out(Bool("Hello"))
    report = mapping.validate(logic)
    hints = [f for f in report.hints if f.code == CLK_TXT_INITIAL_VALUE]
    assert [f.suggestion for f in hints] == [
        "Clear the Initial Value of TXT1 in hand.csv, and store '\u20ac' with copy() in a rung"
        " on system.sys.first_scan."
    ]


def test_a_bank_slot_at_a_row_that_the_map_does_not_hold_gets_no_file_advice(tmp_path: Path):
    """The program sets TXT2's value, though the file wrote the same value at TXT2."""
    path = _write(tmp_path / "hand.csv", 'TXT1,TEXT,"Greeting","A",No,""', 'TXT2,TEXT,"",€,No,""')
    mapping = TagMap.from_nickname_file(path)
    blocks = ClickBlocks()
    blocks.txt.slot(2, default="\u20ac", retentive=False)
    with Program() as logic:
        with rung(blocks.txt[2] == "A"):
            out(Bool("Hello"))
    report = mapping.validate(logic)
    hints = [f for f in report.hints if f.code == CLK_TXT_INITIAL_VALUE]
    assert [f.suggestion for f in hints] == [
        "Leave the default blank, and store '\u20ac' with copy() in a rung on"
        " system.sys.first_scan."
    ]
