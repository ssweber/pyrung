"""Import an immediate contact in both spellings that laddercodec reads.

pyrung's export and laddercodec write ``X001.immediate``. A CSV from pyrung 0.22.0 or
earlier holds ``immediate(X001)``.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

import pytest
from laddercodec import CSV_HEADER, read_bundle, write_bundle

from pyrung import PLC
from pyrung.click import ladder_to_pyrung, ladder_to_pyrung_project, pyrung_to_ladder
from pyrung.click.ladder.types import LadderBundle
from pyrung.core import CompiledPLC
from tests.click.helpers import build_program, exec_with_source, rows_logic
from tests.patching import patch_names

_HEADER = CSV_HEADER

Row = tuple[str, ...]


def _row(marker: str, cells: list[str], af: str, fill: str = "-") -> Row:
    return (marker, *cells, *[fill] * (31 - len(cells)), af)


_END = _row("R", [], "end()")

# Each program is written with the suffix.
_PROGRAMS: dict[str, list[Row]] = {
    "single": [_row("R", ["X001.immediate"], "out(Y001)")],
    "nc": [_row("R", ["~X001.immediate"], "out(Y001)")],
    "series": [_row("R", ["X002", "X001.immediate", "~X003.immediate"], "out(Y001)")],
    "or": [
        _row("R", ["X001.immediate", "T"], "out(Y001)"),
        _row("", ["~X002.immediate"], "", ""),
    ],
    "or_wire_down": [
        _row("R", ["X004", "T:X001.immediate", "T"], "out(Y001)"),
        _row("", ["", "T:~X002.immediate", "|"], "", ""),
        _row("", ["", "X003"], "", ""),
    ],
    "branch": [
        _row("R", ["X001.immediate", "T", "~X002.immediate"], "out(Y001)"),
        _row("", ["", "-", "X003.immediate"], "out(Y002)"),
    ],
    "pin_rows": [
        _row("R", ["X001.immediate"], "count_up(CT1,CTD1,preset=3)"),
        _row("", ["~X002.immediate"], ".reset()"),
    ],
    "pin_row_or": [
        _row("R", ["X001"], "count_up(CT1,CTD1,preset=3)"),
        _row("", ["X002.immediate", "T"], ".reset()"),
        _row("", ["~X003.immediate"], "", ""),
    ],
}


def _wrapped(rows: list[Row]) -> list[Row]:
    return [
        tuple(re.sub(r"(X\d+)\.immediate", r"immediate(\1)", cell) for cell in row) for row in rows
    ]


def _bundle(main: list[Row], subroutine: list[Row] | None = None) -> LadderBundle:
    subs = () if subroutine is None else (("sub", (_HEADER, *subroutine)),)
    return LadderBundle(main_rows=(_HEADER, *main, _END), subroutine_rows=subs)


def _one(cell: str) -> LadderBundle:
    return _bundle([_row("R", [cell], "out(Y001)")])


def _through_laddercodec(source: LadderBundle, directory: Path) -> Path:
    """Write *source*, then have laddercodec read it and write it again."""
    source.write(directory / "in")
    write_bundle(directory / "out", read_bundle(directory / "in"))
    return directory / "out"


@pytest.mark.parametrize("name", _PROGRAMS)
def test_both_spellings_import_the_same(name: str) -> None:
    rows = _PROGRAMS[name]
    code = ladder_to_pyrung(_bundle(rows))
    assert code == ladder_to_pyrung(_bundle(_wrapped(rows)))
    assert code.count("immediate(X0") == sum(c.count(".immediate") for r in rows for c in r)
    exec_with_source(code)


@pytest.mark.parametrize("name", _PROGRAMS)
def test_laddercodec_csv_round_trips(name: str, tmp_path: Path) -> None:
    rows = _PROGRAMS[name]
    first = _through_laddercodec(_bundle(rows), tmp_path / "first")
    text = (first / "main.csv").read_text(encoding="utf-8")
    assert text.count(".immediate") == sum(c.count(".immediate") for r in rows for c in r)

    code = ladder_to_pyrung(first)
    ns = exec_with_source(code)
    exported = pyrung_to_ladder(ns["logic"], ns["mapping"])
    assert ladder_to_pyrung(exported) == code

    # The exported program is the one that laddercodec read.
    second = _through_laddercodec(exported, tmp_path / "second")
    assert read_bundle(second) == read_bundle(first)
    assert ladder_to_pyrung(second) == code


def test_project_with_subroutine_nicknames_and_structures(tmp_path: Path) -> None:
    suffix = _bundle(
        [
            _row("R", ["~X001.immediate"], 'call("sub")'),
            _row("R", ["X003.immediate"], "count_up(CT1,CTD1,preset=3)"),
            _row("", ["X004.immediate"], ".reset()"),
        ],
        [_row("R", ["X002.immediate"], "out(Y001)"), _row("R", [], "return()")],
    )
    wrapper = LadderBundle(
        main_rows=tuple(_wrapped(list(suffix.main_rows))),
        subroutine_rows=tuple(
            (name, tuple(_wrapped(list(rows)))) for name, rows in suffix.subroutine_rows
        ),
    )
    nicknames = tmp_path / "nicknames.csv"
    with nicknames.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["Address", "Data Type", "Nickname", "Initial Value", "Retentive", "Address Comment"]
        )
        writer.writerow(["X001", "BIT", "Guard", "0", "No", ""])
        writer.writerow(["X002", "BIT", "Door_Open", "0", "No", "<Door.Open:udt />"])
        writer.writerow(["X003", "BIT", "immediate_Part", "0", "No", ""])
        writer.writerow(["CT1", "BIT", "Parts_Done", "0", "No", ""])
        writer.writerow(["CTD1", "INT2", "Parts_Acc", "0", "Yes", ""])
    written = _through_laddercodec(suffix, tmp_path / "codec")
    assert ".immediate" in next((written / "subroutines").iterdir()).read_text(encoding="utf-8")

    expected = ladder_to_pyrung_project(wrapper, nickname_csv=nicknames)
    assert ladder_to_pyrung_project(suffix, nickname_csv=nicknames) == expected
    assert ladder_to_pyrung_project(written, nickname_csv=nicknames) == expected
    main = expected["src/plc/main.py"]
    assert "~immediate(Guard)" in main
    assert "= Counter(" in expected["src/plc/tags.py"]
    sub = next(text for path, text in expected.items() if path.endswith("_sub.py"))
    assert "immediate(Door" in sub

    single = ladder_to_pyrung(written, nickname_csv=nicknames)
    assert single == ladder_to_pyrung(wrapper, nickname_csv=nicknames)
    exec_with_source(single)


@pytest.mark.parametrize(
    "cell",
    [
        "rise(X001).immediate",
        "fall(X001).immediate",
        "rise(X001.immediate)",
        "~rise(X001).immediate",
        "immediate(X001).immediate",
        "DS1==DS2.immediate",
        "Start.immediate",
        "DS1.immediate",
        "X999999.immediate",
    ],
)
def test_other_suffixes_are_refused(cell: str) -> None:
    # laddercodec refuses some of these cells as it reads the CSV, and pyrung the rest.
    with pytest.raises(ValueError, match="Unsupported CSV operand expression|as a condition cell"):
        ladder_to_pyrung(_one(cell))


def test_an_immediate_contact_under_a_wire_marker_imports():
    # laddercodec reads |: as T:, a wire down from the cell. A one-row rung has no row below.
    assert ladder_to_pyrung(_one("|:X001.immediate")) == ladder_to_pyrung(_one("X001.immediate"))


@pytest.mark.parametrize("af", ["out(Y001.immediate)", "toggle(Y001.immediate)"])
def test_a_coil_has_no_suffix_form(af: str) -> None:
    with pytest.raises(ValueError, match="Unsupported CSV operand expression"):
        ladder_to_pyrung(_bundle([_row("R", ["X001"], af)]))


def test_text_and_comments_keep_the_suffix() -> None:
    code = ladder_to_pyrung(
        _bundle(
            [
                ("#", "X001.immediate"),
                _row("R", ['TXT1=="X001.immediate"'], 'copy("X001.immediate",TXT11)'),
            ]
        )
    )
    assert 'TXT1 == "X001.immediate"' in code
    assert 'copy("X001.immediate", TXT11)' in code
    assert "comment('X001.immediate')" in code
    assert "immediate(X001)" not in code


_DRUM = "outputs=[C11,C12],pattern=[[1,0],[0,1]],current_step=DS1,completion_flag=C15"
_BOXES: dict[str, str] = {
    "on_delay": "on_delay(Tmr, preset=100)",
    "on_delay_reset": "on_delay(Tmr, preset=100).reset(PIN)",
    "off_delay": "off_delay(Tmr, preset=100)",
    "count_up": "count_up(Ctr, preset=5).reset(PIN)",
    "count_up_down": "count_up(Ctr, preset=5).down(PIN).reset(PIN)",
    "count_down": "count_down(Ctr, preset=-5).reset(PIN)",
    "shift": "shift(C1..C4).clock(PIN).reset(PIN)",
    "event_drum": f"event_drum(events=[C13,C14],{_DRUM}).reset(PIN).jump(PIN, step=DS2).jog(PIN)",
    "time_drum": (
        f"time_drum(presets=[100,200],accumulator=Tmr.Acc,{_DRUM})"
        ".reset(PIN).jump(PIN, step=DS2).jog(PIN)"
    ),
    "time_event_drum": (
        f"time_event_drum(presets=[100,200],events=[C13,C14],accumulator=Tmr.Acc,{_DRUM})"
        ".reset(PIN).jump(PIN, step=DS2).jog(PIN)"
    ),
    "toggle": "toggle(Y1)",
    "toggle_immediate": "toggle(immediate(Y1))",
    "debounce": "debounce(Y1, on=(Timers[1], 3), off=(Timers[2], 3))",
    "flasher": "flasher(Y1, on=(Timers[1], 3), off=(Timers[2], 3))",
    "timed": "timed(Y1, Timers[1], 3)",
}
_DRUM_CSV = "outputs=[C11,C12],{},pattern=[[1,0],[0,1]],current_step=DS1,{}completion_flag=C15"
_DRUM_CSV_EVENTS = _DRUM_CSV.format("events=[C13,C14]", "")
_DRUM_CSV_TIMES = _DRUM_CSV.format("presets=[1000,1000],unit=Tms", "accumulator=TD1,")
_DRUM_CSV_BOTH = _DRUM_CSV.format(
    "presets=[1000,1000],unit=Tms,events=[C13,C14]", "accumulator=TD1,"
)
_CONTACTS = {
    "no": "immediate(X1)",
    "nc": "~immediate(X1)",
    "series": "And(X2, immediate(X1), ~immediate(X3))",
    "or": "Or(immediate(X1), ~immediate(X2), X3)",
}


@pytest.mark.parametrize("box", _BOXES)
@pytest.mark.parametrize("contact", _CONTACTS)
def test_an_immediate_contact_on_each_box_round_trips(
    box: str, contact: str, tmp_path: Path
) -> None:
    written = _CONTACTS[contact]
    # The rung's contacts and each pin's contacts are immediate.
    source = f"with rung({written}):\n    {_BOXES[box].replace('PIN', written)}\n"
    logic, mapping = build_program(source)
    exported = pyrung_to_ladder(logic, mapping)
    read = _through_laddercodec(exported, tmp_path / "first")
    # laddercodec keeps each immediate contact.
    in_text = (tmp_path / "first" / "in" / "main.csv").read_text(encoding="utf-8")
    out_text = (read / "main.csv").read_text(encoding="utf-8")
    assert out_text.count(".immediate") == in_text.count(".immediate") > 0

    code = ladder_to_pyrung(read)
    ns = exec_with_source(code)
    again = pyrung_to_ladder(ns["logic"], ns["mapping"])
    assert rows_logic(again.main_rows) == rows_logic(exported.main_rows)
    assert ladder_to_pyrung(again) == code


@pytest.mark.parametrize("plc_class", [PLC, CompiledPLC])
@pytest.mark.parametrize("cell", ["X002.immediate", "~X002.immediate"])
@pytest.mark.parametrize(
    ("box", "pins", "watch"),
    [
        ("count_up(CT1,CTD1,preset=5)", [".reset()"], "CTD1"),
        ("count_up(CT1,CTD1,preset=5)", ["X005 .down()", ".reset()"], "CTD1"),
        ("count_down(CT1,CTD1,preset=-5)", [".reset()"], "CTD1"),
        ("on_delay(T1,TD1,preset=1000,unit=Tms)", [".reset()"], "TD1"),
        ("shift(C1..C4)", ["X001 .clock()", ".reset()"], "C1"),
        ("shift(C1..C4)", [".clock()", "X005 .reset()"], "C1"),
        (f"event_drum({_DRUM_CSV_EVENTS})", [".reset()"], "DS1"),
        (f"event_drum({_DRUM_CSV_EVENTS})", ["X005 .reset()", ".jump(DS2)"], "DS1"),
        (f"event_drum({_DRUM_CSV_EVENTS})", ["X005 .reset()", ".jog()"], "DS1"),
        (f"time_drum({_DRUM_CSV_TIMES})", [".reset()"], "DS1"),
        (f"time_drum({_DRUM_CSV_TIMES})", ["X005 .reset()", ".jump(DS2)"], "DS1"),
        (f"time_drum({_DRUM_CSV_TIMES})", ["X005 .reset()", ".jog()"], "DS1"),
        (f"time_event_drum({_DRUM_CSV_BOTH})", [".reset()"], "DS1"),
        (f"time_event_drum({_DRUM_CSV_BOTH})", ["X005 .reset()", ".jump(DS2)"], "DS1"),
        (f"time_event_drum({_DRUM_CSV_BOTH})", ["X005 .reset()", ".jog()"], "DS1"),
    ],
)
def test_an_imported_pin_reads_its_input(
    box: str, pins: list[str], watch: str, cell: str, plc_class: Any
) -> None:
    """A pin is written ``X005 .reset()``, or ``.reset()`` when it reads *cell*."""
    rows = [_row("R", ["X001"], box)]
    for pin in pins:
        contact, _, token = pin.rpartition(" ")
        rows.append(_row("", [contact or cell], token))

    negated = cell.startswith("~")

    def run(text: str, pin_on: bool) -> list[object]:
        plain = [tuple(text if c == cell else c for c in row) for row in rows]
        logic: Any = exec_with_source(ladder_to_pyrung(_bundle(plain)))["logic"]
        plc = plc_class(logic)
        seen = []
        for scan in range(4):
            # A count and a clock need an edge, so the pin turns on after the first scan.
            contact = pin_on and scan > 0
            patch_names(plc, {"X001": scan != 1, "X002": contact != negated, "X005": False})
            if watch == "DS1" and scan == 0:
                # Reset and jump go to step 1. Jog goes from step 1 to step 2.
                patch_names(plc, {"DS1": 1 if pins[-1] == ".jog()" else 2, "DS2": 1})
            plc.step()
            seen.append(plc.current_state.tags.get(watch))
        return seen

    for pin_on in (False, True):
        assert run(cell, pin_on) == run(cell.removesuffix(".immediate"), pin_on)
    assert run(cell, False) != run(cell, True)


def test_an_allowed_immediate_contact_outside_x_round_trips() -> None:
    # The caller allowed immediate-contact-not-x, so the export writes C1.immediate.
    logic, mapping = build_program(
        "with rung(immediate(C1), Or(~immediate(Y3), X4)):\n    out(Y1)\n"
    )
    exported = pyrung_to_ladder(logic, mapping, allow=["immediate-contact-not-x"])
    assert exported.main_rows[1][1:3] == ("C1.immediate", "T:~Y003.immediate")

    code = ladder_to_pyrung(exported)
    ns = exec_with_source(code)
    again = pyrung_to_ladder(ns["logic"], ns["mapping"], allow=["immediate-contact-not-x"])
    assert rows_logic(again.main_rows) == rows_logic(exported.main_rows)


def test_an_immediate_drum_event_keeps_the_wrapper_and_round_trips() -> None:
    # A drum's events are text inside its box. laddercodec's drum has no immediate event,
    # so the box keeps pyrung's spelling, immediate(X001).
    source = f"with rung(X5):\n    event_drum(events=[immediate(X1), ~X2],{_DRUM}).reset(X6)\n"
    logic, mapping = build_program(source)
    exported = pyrung_to_ladder(logic, mapping, allow=["not-an-address"])
    assert "events=[immediate(X001),~X002]" in exported.main_rows[1][-1]

    code = ladder_to_pyrung(exported)
    ns = exec_with_source(code)
    again = pyrung_to_ladder(ns["logic"], ns["mapping"], allow=["not-an-address"])
    assert rows_logic(again.main_rows) == rows_logic(exported.main_rows)
