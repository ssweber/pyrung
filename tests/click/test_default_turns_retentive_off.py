"""A tag starts at the value that a CLICK gives it.

A CLICK loads the initial value of a non-retentive address at each STOP to RUN. It never loads
the initial value of a retentive address. So a default that the author writes turns retentive
off, zero included. With ``retentive=True`` beside it, the tag starts at its type's zero.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pyclickplc
import pytest
from pyclickplc.addresses import AddressRecord, get_addr_key

from pyrung import (
    PLC,
    UDT,
    Block,
    Bool,
    Char,
    Counter,
    Dint,
    Field,
    Int,
    IntBlock,
    NamedArray,
    Program,
    Real,
    TagType,
    Word,
    auto,
    copy,
    out,
    rung,
)
from pyrung.click import ClickBlocks, ClickBlockSet, TagMap, pyrung_to_ladder
from pyrung.click.validation import CLK_RETENTIVE_INITIAL_VALUE
from pyrung.core import Tag
from tests.circuitpy.test_named_slot_power_on import (
    _RUN_STOP_RUN,
    _generate,
    _run,
    _scan_with_switch,
)


class Declared(NamedTuple):
    """A tag, its map onto a CLICK, the banks, and the address that holds the tag."""

    tag: Tag
    mapping: TagMap
    blocks: ClickBlockSet
    bank: str
    address: int


def _tag(**settings: Any) -> Callable[[], Declared]:
    def build() -> Declared:
        blocks = ClickBlocks()
        tag = Int("Level", **settings)
        mapping = TagMap({tag: blocks.ds[20]}, include_system=False)
        return Declared(tag, mapping, blocks, "DS", 20)

    return build


def _bank_slot(**settings: Any) -> Callable[[], Declared]:
    def build() -> Declared:
        blocks = ClickBlocks()
        blocks.ds.slot(20, name="Level", **settings)
        return Declared(blocks.ds[20], TagMap({}, include_system=False), blocks, "DS", 20)

    return build


def _bank_slot_after_first_use(**settings: Any) -> Callable[[], Declared]:
    def build() -> Declared:
        blocks = ClickBlocks()
        tag = blocks.ds[20]
        blocks.ds.slot(20, name="Level", **settings)
        assert blocks.ds[20] is tag
        return Declared(tag, TagMap({}, include_system=False), blocks, "DS", 20)

    return build


def _slot_range(**settings: Any) -> Callable[[], Declared]:
    def build() -> Declared:
        blocks = ClickBlocks()
        blocks.ds.slot(20, 25, **settings)
        return Declared(blocks.ds[22], TagMap({}, include_system=False), blocks, "DS", 22)

    return build


def _block(make: Callable[[], Block], **settings: Any) -> Callable[[], Declared]:
    def build() -> Declared:
        levels = make()
        if settings:
            levels.slot(2, **settings)
        blocks = ClickBlocks()
        mapping = TagMap({levels: blocks.ds.select(20, 23)}, include_system=False)
        return Declared(levels[2], mapping, blocks, "DS", 21)

    return build


def _named_array(value: Any) -> Callable[[], Declared]:
    def build() -> Declared:
        class TankType(NamedArray, base_type=Int, stride=2):
            Id = Field()
            Level = value() if callable(value) else value

        tank: Any = TankType("Tank", count=2)
        blocks = ClickBlocks()
        mapping = TagMap([*tank.map_to(blocks.ds.select(20, 23))], include_system=False)
        return Declared(tank[2].Level, mapping, blocks, "DS", 23)

    return build


def _udt(value: Any) -> Callable[[], Declared]:
    def build() -> Declared:
        class TankType(UDT):
            Full: Bool
            Level: Int = value() if callable(value) else value

        tank: Any = TankType("Tank", count=2)
        blocks = ClickBlocks()
        mapping = TagMap([tank.Level.map_to(blocks.ds.select(20, 21))], include_system=False)
        return Declared(tank[2].Level, mapping, blocks, "DS", 21)

    return build


def _udt_without_a_value() -> Declared:
    class TankType(UDT):
        Full: Bool
        Level: Int

    tank: Any = TankType("Tank", count=2)
    blocks = ClickBlocks()
    mapping = TagMap([tank.Level.map_to(blocks.ds.select(20, 21))], include_system=False)
    return Declared(tank[2].Level, mapping, blocks, "DS", 21)


def _counter_acc() -> Declared:
    blocks = ClickBlocks()
    count = Counter("Boxes")
    mapping = TagMap({count.Done: blocks.ct[1], count.Acc: blocks.ctd[1]}, include_system=False)
    return Declared(count.Acc, mapping, blocks, "CTD", 1)


# Each case is the declaration, whether the tag is retentive, and the default that it writes.
KEEPS, RELOADS = True, False
FORMS = [
    ("tag", _tag(), KEEPS, None),
    ("tag-default", _tag(default=5), RELOADS, 5),
    ("tag-default-zero", _tag(default=0), RELOADS, 0),
    ("tag-default-retentive", _tag(default=5, retentive=True), KEEPS, 5),
    ("tag-default-none", _tag(default=None), KEEPS, None),
    ("tag-not-retentive", _tag(retentive=False), RELOADS, None),
    ("slot-default", _bank_slot(default=5), RELOADS, 5),
    ("slot-default-zero", _bank_slot(default=0), RELOADS, 0),
    ("slot-default-retentive", _bank_slot(default=5, retentive=True), KEEPS, 5),
    ("slot-default-none", _bank_slot(default=None), KEEPS, None),
    ("slot-later-default", _bank_slot_after_first_use(default=5), RELOADS, 5),
    ("slot-later-retentive", _bank_slot_after_first_use(default=5, retentive=True), KEEPS, 5),
    ("slot-range-default", _slot_range(default=5), RELOADS, 5),
    ("slot-range-retentive", _slot_range(default=5, retentive=True), KEEPS, 5),
    ("block", _block(lambda: IntBlock(1, 4, name="Levels")), KEEPS, None),
    ("block-slot", _block(lambda: IntBlock(1, 4, name="Levels"), default=5), RELOADS, 5),
    (
        "retentive-block-slot",
        _block(lambda: Block("Levels", TagType.INT, 1, 4, retentive=True), default=5),
        RELOADS,
        5,
    ),
    (
        "block-factory",
        _block(lambda: IntBlock(1, 4, name="Levels", default_factory=lambda at: at * 10)),
        RELOADS,
        20,
    ),
    (
        "retentive-block-factory",
        _block(
            lambda: IntBlock(
                1, 4, name="Levels", retentive=True, default_factory=lambda at: at * 10
            )
        ),
        KEEPS,
        20,
    ),
    ("array-field", _named_array(Field), KEEPS, None),
    ("array-value", _named_array(5), RELOADS, 5),
    ("array-zero", _named_array(0), RELOADS, 0),
    ("array-auto", _named_array(lambda: auto(start=4)), RELOADS, 5),
    ("array-retentive", _named_array(lambda: Field(default=5, retentive=True)), KEEPS, 5),
    ("udt-no-value", _udt_without_a_value, KEEPS, None),
    ("udt-field", _udt(Field), KEEPS, None),
    ("udt-value", _udt(5), RELOADS, 5),
    ("udt-zero", _udt(0), RELOADS, 0),
    ("udt-auto", _udt(lambda: auto(start=4)), RELOADS, 5),
    ("udt-retentive", _udt(lambda: Field(default=5, retentive=True)), KEEPS, 5),
    ("counter-acc", _counter_acc, KEEPS, None),
]


def _start(retentive: bool, written: int | None) -> int:
    return 0 if retentive or written is None else written


def _program(tag: Tag) -> Program:
    """``Tr`` writes 7 to the tag, and ``Seen`` shows what the tag holds."""
    with Program(strict=False) as program:
        with rung(Bool("Tr", retentive=False)):
            copy(7, tag)
        with rung():
            copy(tag, Dint("Seen", retentive=False))
    return program


def _export(
    mapping: TagMap, path: Path, blocks: ClickBlockSet | None = None
) -> dict[int, AddressRecord]:
    mapping.to_nickname_file(path, blocks=blocks)
    return pyclickplc.read_csv(path)


form = pytest.mark.parametrize(
    ("build", "retentive", "written"),
    [pytest.param(*case[1:], id=case[0]) for case in FORMS],
)


@form
def test_a_tag_starts_and_restarts_as_declared(
    build: Callable[[], Declared], retentive: bool, written: int | None
) -> None:
    tag = build().tag
    start = _start(retentive, written)
    assert (tag.retentive, tag.default) == (retentive, start)

    plc = PLC(_program(tag), dt=0.010)
    plc.step()
    assert plc.current_state.tags["Seen"] == start
    plc.patch({"Tr": True})
    plc.step()
    assert plc.current_state.tags[tag.name] == 7

    plc.stop()
    plc.start()
    plc.step()
    assert plc.current_state.tags["Seen"] == (7 if retentive else start)


@form
def test_the_export_writes_the_declared_row(
    build: Callable[[], Declared], retentive: bool, written: int | None, tmp_path: Path
) -> None:
    """The initial value is the default as written, on a retentive row too."""
    declared = build()
    rows = _export(declared.mapping, tmp_path / "n.csv", declared.blocks)
    row = rows.get(get_addr_key(declared.bank, declared.address))
    if row is None:
        # A row that only has the settings of its bank is left out.
        assert (retentive, written) == (True, None)
        return
    assert (row.retentive, int(row.initial_value or 0)) == (retentive, written or 0)


@form
def test_p1am_code_starts_and_restarts_as_declared(
    build: Callable[[], Declared],
    retentive: bool,
    written: int | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = _start(retentive, written)
    first_scan = _run(_generate(_program(build().tag)), monkeypatch)
    assert first_scan["_t_Seen"] == start
    # Scan 2 writes 7, and the switch is in STOP for scans 5 and 6.
    restarted = _scan_with_switch(_program(build().tag), _RUN_STOP_RUN, monkeypatch)
    assert restarted["_t_Seen"] == (7 if retentive else start)


@pytest.mark.parametrize(
    ("make", "value", "zero"),
    [(Dint, 5, 0), (Real, 1.5, 0.0), (Word, 5, 0), (Char, "g", Char("Blank").default)],
)
def test_every_type_follows_the_rule(make: Any, value: object, zero: object) -> None:
    assert make("A").retentive is True
    assert (make("B", default=value).retentive, make("B", default=value).default) == (False, value)
    assert make("C", default=zero).retentive is False
    kept = make("D", default=value, retentive=True)
    assert (kept.retentive, kept.default, kept.initial_value) == (True, zero, value)


def test_a_bool_keeps_only_what_retentive_true_says() -> None:
    assert Bool("A", default=True).retentive is False
    kept = Bool("B", default=True, retentive=True)
    assert (kept.default, kept.initial_value) == (False, True)


def test_a_reset_slot_goes_back_to_the_bank() -> None:
    ds = ClickBlocks().ds
    ds.slot(20, default=5)
    assert ds.slot(20).retentive is False
    ds.slot(20).reset()
    assert (ds[20].retentive, ds[20].default) == (True, 0)


def test_retentive_and_default_can_come_in_either_order() -> None:
    ds = ClickBlocks().ds
    ds.slot(20, default=5)
    ds.slot(20, retentive=True)
    ds.slot(21, retentive=True)
    ds.slot(21, default=5)
    for address in (20, 21):
        tag = ds[address]
        assert (tag.retentive, tag.default, tag.initial_value) == (True, 0, 5)


def test_a_tag_gives_its_setting_to_the_slot_it_is_mapped_to() -> None:
    ds = ClickBlocks().ds
    Int("Setpoint", default=70).map_to(ds[20])
    Int("Total").map_to(ds[21])
    assert (ds.slot(20).retentive, ds.slot(20).default) == (False, 70)
    assert ds.slot(21).retentive is True


# -- The CLICK check


def _findings(mapping: TagMap, program: Program) -> list[Any]:
    report = mapping.validate(program)
    return [
        finding
        for finding in (*report.errors, *report.warnings, *report.hints)
        if finding.code == CLK_RETENTIVE_INITIAL_VALUE
    ]


@form
def test_the_check_warns_only_about_a_default_that_a_click_never_loads(
    build: Callable[[], Declared], retentive: bool, written: int | None
) -> None:
    declared = build()
    report = declared.mapping.validate(_program(declared.tag))
    here = f"{declared.bank}{declared.address} "
    warned = [
        finding
        for finding in report.warnings
        if finding.code == CLK_RETENTIVE_INITIAL_VALUE and finding.message.startswith(here)
    ]
    assert len(warned) == (1 if retentive and written else 0)
    assert CLK_RETENTIVE_INITIAL_VALUE not in {f.code for f in (*report.errors, *report.hints)}


def test_the_ladder_export_warns_and_still_exports() -> None:
    blocks = ClickBlocks()
    enable, light, level = Bool("Enable"), Bool("Light"), Int("Level", default=5, retentive=True)
    with Program() as program:
        with rung(enable):
            copy(3, level)
        with rung(level > 3):
            out(light)
    mapping = TagMap({enable: blocks.x[1], light: blocks.c[1], level: blocks.ds[20]})
    (finding,) = _findings(mapping, program)
    assert finding.message.startswith("DS20 (Level) is retentive and has the initial value 5.")
    with pytest.warns(UserWarning, match=CLK_RETENTIVE_INITIAL_VALUE):
        assert pyrung_to_ladder(program, mapping)


ROWS = (
    "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n"
    'DS20,INT,"Level","42","Yes",""\n'
    'DS21,INT,"Limit","9","No",""\n'
    'DS30,INT,"Tank1_Id","1","Yes","<Tank:named_array(2,2)>"\n'
    'DS31,INT,"Tank1_Level","42","Yes",""\n'
    'DS32,INT,"Tank2_Id","2","Yes",""\n'
    'DS33,INT,"Tank2_Level","43","No","</Tank:named_array(2,2)>"\n'
)


def test_an_imported_retentive_row_gives_no_warning(tmp_path: Path) -> None:
    source = tmp_path / "project.csv"
    source.write_text(ROWS, encoding="utf-8")
    mapping = TagMap.from_nickname_file(source)
    with Program(strict=False) as program:
        with rung():
            out(Bool("Light"))
    assert _findings(mapping, program) == []


def test_an_import_and_export_keeps_each_stored_initial_value(tmp_path: Path) -> None:
    source = tmp_path / "project.csv"
    source.write_text(ROWS, encoding="utf-8")
    exported = _export(TagMap.from_nickname_file(source), tmp_path / "again.csv")
    for key, row in pyclickplc.read_csv(source).items():
        assert (exported[key].initial_value, exported[key].retentive) == (
            row.initial_value,
            row.retentive,
        ), row


# -- The export that keeps an imported file


def _merged_export(
    tmp_path: Path, declare: Callable[[ClickBlockSet, bool], TagMap], rows: str = ROWS
) -> dict[int, AddressRecord]:
    """Export as ``project_to_csv.py`` does. ``declare`` is told if the author edited the code."""
    source, first, out = (tmp_path / name for name in ("nicknames.csv", "first.csv", "out.csv"))
    source.write_text(rows, encoding="utf-8")
    blocks = ClickBlocks()
    declare(blocks, False).to_nickname_file(first, blocks=blocks)
    blocks = ClickBlocks()
    declare(blocks, True).to_nickname_file(out, blocks=blocks, base=source, base_export=first)
    return pyclickplc.read_csv(out)


def test_a_project_that_0_25_0_generated_names_each_row_that_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """0.25.0 wrote a retentive field as ``X = 0``, which this version reads as not retentive."""

    def declare(blocks: ClickBlockSet, today: bool) -> TagMap:
        zero = 0 if today else Field()

        class TankType(NamedArray, base_type=Int, stride=2):
            Id = zero
            Level = zero

        tank: Any = TankType("Tank", count=2)
        blocks.ds.slot(20, name="Level")
        blocks.ds.slot(21, name="Limit", retentive=False, default=9)
        return TagMap([*tank.map_to(blocks.ds.select(30, 33))])

    rows = _merged_export(tmp_path, declare)
    changed = [("DS30", "Tank1_Id"), ("DS31", "Tank1_Level"), ("DS32", "Tank2_Id")]
    assert capsys.readouterr().out.splitlines() == [
        f"{address} ({name}): Retentive is Yes in nicknames.csv and No in this export."
        for address, name in changed
    ]
    level = rows[get_addr_key("DS", 20)]
    assert (level.initial_value, level.retentive) == ("42", True)


@pytest.mark.parametrize(
    "edited, exported", [({}, "42"), ({"default": 7}, "7"), ({"default": 0}, "0")]
)
def test_the_export_keeps_a_stored_value_until_the_author_writes_one(
    edited: dict[str, Any],
    exported: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def declare(blocks: ClickBlockSet, today: bool) -> TagMap:
        settings = {"retentive": True, **edited} if today else {}
        blocks.ds.slot(20, name="Level", **settings)
        return TagMap({})

    row = _merged_export(tmp_path, declare)[get_addr_key("DS", 20)]
    assert (row.initial_value, row.retentive) == (exported, True)
    assert "DS20" not in capsys.readouterr().out


def _field_rows(bank: str, data_type: str, *rows: tuple[str, str]) -> str:
    """Return a nickname file that holds one UDT field, given as (initial value, Retentive)."""
    marks = ["<Tank.Level:udt>", *[""] * (len(rows) - 2), "</Tank.Level:udt>"]
    return "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n" + "".join(
        f'{bank}{101 + i},{data_type},"Tank{i + 1}_Level",{value},{retentive},"{mark}"\n'
        for i, ((value, retentive), mark) in enumerate(zip(rows, marks, strict=True))
    )


# What 0.27.1 generated for a field whose first row is not retentive. Each case has the rows,
# the field, and the settings of its slots.
KEPT = {"retentive": True}
CODE_0_27_1 = [
    pytest.param(
        ("C", "BIT", ("0", "No"), ("1", "Yes")), Bool, False, {2: KEPT}, id="bool-no-default"
    ),
    pytest.param(
        ("DS", "INT", ("5", "No"), ("42", "Yes")),
        Int,
        lambda: Field(retentive=False, default=auto(start=5, step=-5)),
        {2: KEPT},
        id="int-auto",
    ),
    pytest.param(
        ("DS", "INT", ("5", "No"), ("5", "No"), ("42", "Yes")),
        Int,
        lambda: Field(retentive=False, default=5),
        {3: {**KEPT, "default": 0}},
        id="int-zero-over-the-field",
    ),
    pytest.param(
        ("DF", "FLOAT", ("1.5", "No"), ("2.5", "Yes")),
        Real,
        lambda: Field(retentive=False, default=1.5),
        {2: {**KEPT, "default": 0.0}},
        id="real-zero-over-the-field",
    ),
    pytest.param(
        ("TXT", "TEXT", ("a", "No"), ("b", "Yes")),
        Char,
        lambda: Field(retentive=False, default="a"),
        {2: {**KEPT, "default": ""}},
        id="char-blank-over-the-field",
    ),
    pytest.param(
        ("TXT", "TEXT", ("", "No"), ("b", "Yes")),
        Char,
        lambda: Field(retentive=False, default="\x00"),
        {2: {**KEPT, "default": ""}},
        id="char-blank-over-a-blank-field",
    ),
]


@pytest.mark.parametrize("kind", ["udt", "named_array"])
@pytest.mark.parametrize(("rows", "make", "value", "slots"), CODE_0_27_1)
def test_code_that_0_27_1_generated_exports_the_imported_rows(
    rows: tuple[Any, ...],
    make: Any,
    value: Any,
    slots: dict[int, dict[str, Any]],
    kind: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bank, count = rows[0], len(rows) - 2
    text = _field_rows(*rows)
    if kind == "named_array":
        marker = f"Tank:named_array({count},1)"
        text = text.replace("Tank.Level:udt", marker)

    def declare(blocks: ClickBlockSet, today: bool) -> TagMap:
        level = value() if callable(value) else value
        if kind == "udt":
            fields = {"__annotations__": {"Level": make}, "Level": level}
            tank: Any = type("TankType", (UDT,), fields)("Tank", count=count)
        else:
            tank = type(NamedArray)("TankType", (NamedArray,), {"Level": level}, base_type=make)(
                "Tank", count=count
            )
        for index, settings in slots.items():
            tank.Level.slot(index, **settings)
        window = getattr(blocks, bank.lower()).select(101, 100 + count)
        entries = tank.map_to(window) if kind == "named_array" else [tank.Level.map_to(window)]
        return TagMap([*entries])

    exported = _merged_export(tmp_path, declare, text)
    assert exported == pyclickplc.read_csv(tmp_path / "nicknames.csv")
    assert capsys.readouterr().out == ""


def test_an_auto_field_that_0_27_1_generated_names_its_retentive_first_row(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """0.27.1 left ``retentive=`` out of this field, so the default now turns it off."""

    def declare(blocks: ClickBlockSet, today: bool) -> TagMap:
        class TankType(UDT):
            Level: Int = Field(default=auto(start=0, step=9)) if today else Field()

        tank: Any = TankType("Tank", count=2)
        tank.Level.slot(2, retentive=False, default=9)
        return TagMap([tank.Level.map_to(blocks.ds.select(101, 102))])

    _merged_export(tmp_path, declare, _field_rows("DS", "INT", ("0", "Yes"), ("9", "No")))
    assert capsys.readouterr().out.splitlines() == [
        "DS101 (Tank1_Level): Retentive is Yes in nicknames.csv and No in this export."
    ]


def test_a_default_written_on_a_retentive_slot_wins_over_the_stored_value(tmp_path: Path) -> None:
    def declare(blocks: ClickBlockSet, today: bool) -> TagMap:
        class TankType(UDT):
            Level: Int = Field(default=5)

        tank: Any = TankType("Tank", count=2)
        tank.Level.slot(2, retentive=True, **({"default": 7} if today else {}))
        return TagMap([tank.Level.map_to(blocks.ds.select(101, 102))])

    rows = _merged_export(tmp_path, declare, _field_rows("DS", "INT", ("5", "No"), ("42", "Yes")))
    assert rows[get_addr_key("DS", 102)].initial_value == "7"


def test_a_slot_that_is_made_retentive_takes_no_default_from_its_field() -> None:
    class TankType(UDT):
        Level: Int = Field(default=5)

    tank: Any = TankType("Tank", count=2)
    tank.Level.slot(2, retentive=True)
    assert (tank[1].Level.default, tank[1].Level.retentive) == (5, False)
    kept = tank[2].Level
    assert (kept.default, kept.initial_value, kept.has_explicit_default) == (0, 0, False)
    assert tank.Level.slot(2).default == 0
