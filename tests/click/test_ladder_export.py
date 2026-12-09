"""Tests for Click ladder CSV export (`pyrung_to_ladder`)."""

from __future__ import annotations

import csv
import functools
import io
import json
import re
import textwrap
from pathlib import Path

import pytest

from pyrung.click import (
    ClickBlocks,
    LadderExportError,
    ModbusTcpTarget,
    TagMap,
    ladder_to_pyrung,
    pyrung_to_ladder,
    receive,
    send,
)

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()
from pyrung.core import (
    And,
    Block,
    BlockRange,
    Bool,
    Counter,
    Dint,
    Int,
    Or,
    Program,
    Tag,
    TagType,
    Timer,
    immediate,
    randint,
    rung,
)
from pyrung.core.program import (
    blockcopy,
    branch,
    calc,
    call,
    comment,
    copy,
    count_down,
    event_drum,
    fill,
    forloop,
    math,
    off_delay,
    on_delay,
    out,
    pack_bits,
    pack_text,
    pack_words,
    return_early,
    search,
    shift,
    subroutine,
    time_drum,
    unpack_to_bits,
    unpack_to_words,
)
from tests.click.drawing_rule import check_scope
from tests.click.helpers import build_program, exec_with_source, normalize_csv

Tmr = Timer("Timer")
Ctr = Counter("Counter")

Counter3 = Counter("Counter3")
Timer2 = Timer("Timer2")


def _header() -> tuple[str, ...]:
    return (
        "marker",
        *tuple(
            [chr(ord("A") + i) for i in range(26)] + [f"A{chr(ord('A') + i)}" for i in range(5)]
        ),
        "AF",
    )


def _row(marker: str, prefix: list[str], af: str) -> tuple[str, ...]:
    cells = list(prefix)
    cells.extend(["-"] * (31 - len(cells)))
    return tuple([marker, *cells, af])


def _blank_row(marker: str, prefix: list[str], af: str = "") -> tuple[str, ...]:
    """Like _row but pads with blanks (OR continuation rows have no wires)."""
    cells = list(prefix)
    cells.extend([""] * (31 - len(cells)))
    return tuple([marker, *cells, af])


_END_ROW = _row("R", [], "end()")


def _literal_csv_rows(csv_text: str) -> list[tuple[str, ...]]:
    parsed_rows: list[tuple[str, ...]] = []
    for row in csv.reader(io.StringIO(textwrap.dedent(csv_text).strip()), strict=True):
        if row and row[0] != "#" and len(row) > 33:
            row = [*row[:32], ",".join(row[32:])]
        parsed_rows.append(tuple(row))
    rows = tuple(parsed_rows)
    return normalize_csv(rows)


def _assert_export_main_rows(source: str, expected_csv: str) -> None:
    logic, mapping = build_program(source)
    bundle = pyrung_to_ladder(logic, mapping)
    assert normalize_csv(bundle.main_rows) == _literal_csv_rows(expected_csv)
    check_scope(bundle.main_rows)


def test_header_and_width_invariants():
    A = Bool("A")
    B = Bool("B")

    with Program() as logic:
        with rung(A):
            out(B)

    mapping = TagMap({A: x[1], B: y[1]}, include_system=False)
    bundle = pyrung_to_ladder(logic, mapping)

    assert bundle.main_rows[0] == _header()
    assert all(len(row) == 33 for row in bundle.main_rows)


def test_named_click_slots_ending_in_digits_export_as_hardware_addresses():
    blocks = ClickBlocks()
    blocks.x.slot(1, name="Pedal1", external=True)
    blocks.x.slot(2, name="Motor10", external=True)
    blocks.c.slot(1, name="RecordTopThickness")

    with Program() as logic:
        with rung(blocks.x[1], blocks.x[2]):
            out(blocks.c[1])

    bundle = pyrung_to_ladder(logic, TagMap({}, include_system=False))

    assert normalize_csv(tuple(bundle.main_rows)) == _literal_csv_rows(
        """
        R,X001,X002,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(C1)
        """
    )


def test_unmapped_raw_click_address_name_still_exports():
    RawInput = Bool("X001")
    RawOutput = Bool("C1")

    with Program() as logic:
        with rung(RawInput):
            out(RawOutput)

    bundle = pyrung_to_ladder(logic, TagMap({}, include_system=False))

    assert normalize_csv(tuple(bundle.main_rows)) == _literal_csv_rows(
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(C1)
        """
    )


def test_unmapped_numbered_nickname_is_not_treated_as_click_address():
    Motor10 = Bool("Motor10")
    RawOutput = Bool("C1")

    with Program() as logic:
        with rung(Motor10):
            out(RawOutput)

    with pytest.raises(LadderExportError, match=r"(?s)CLK_BANK_UNRESOLVED.*condition\.tag"):
        pyrung_to_ladder(logic, TagMap({}, include_system=False))
    with pytest.raises(LadderExportError, match="Tag 'Motor10' is not mapped"):
        pyrung_to_ladder(logic, TagMap({}, include_system=False), validate=False)


def test_export_roundtrip_guard_rejects_missing_pin_row():
    from pyrung.click.ladder._exporter import _LadderExporter
    from pyrung.click.ladder.types import _RenderError

    logic, mapping = build_program(
        """
        with rung(X1):
            on_delay(Tmr, preset=100, unit="Tms").reset(X2)
        """
    )

    exporter = _LadderExporter(tag_map=mapping, program=logic)
    rendered_rows, _ = exporter._render_scope(logic.rungs, scope="main", subroutine_name=None)
    mutated_rows = [row for row in rendered_rows if row[-1] != ".reset()"]

    with pytest.raises(_RenderError, match="pin count mismatch"):
        exporter._validate_scope_roundtrip(
            source_rungs=logic.rungs,
            rendered_rows=mutated_rows,
            scope="main",
            subroutine_name=None,
        )


def test_and_example_golden():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1, X2):
                out(Y1)
        """,
        """
        R,X001,X002,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        """,
    )


def test_or_expansion_with_trailing_and_golden():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(Or(X1, X2), C1):
                out(Y1)
        """,
        """
        R,X001,T:C1,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,X002,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,
        """,
    )


def _rows(*rows: str) -> list[tuple[str, ...]]:
    """Expand each row from its leading cells. Wires reach ``out(...)``, and other rows stop."""
    expanded = []
    for row in rows:
        *cells, last = row.split(",")
        if last.startswith("out("):
            cells.extend(["-"] * (32 - len(cells)))
            expanded.append((*cells, last))
        else:
            cells.append(last)
            expanded.append((*cells, *[""] * (33 - len(cells))))
    return expanded


def _assert_or_merge(source: str, expected: list[tuple[str, ...]]) -> None:
    """Assert that the rows export as drawn, and that a read back exports the same rows again."""
    logic, mapping = build_program(source)
    bundle = pyrung_to_ladder(logic, mapping)
    assert list(bundle.main_rows[1:-1]) == expected
    check_scope(bundle.main_rows)
    namespace: dict[str, object] = {}
    exec_with_source(ladder_to_pyrung(bundle), namespace)
    again = pyrung_to_ladder(namespace["logic"], namespace["mapping"])
    assert again.main_rows == bundle.main_rows


@pytest.mark.parametrize(
    ("conditions", "rows"),
    [
        pytest.param(
            "X1, Or(X2, X3), X4",
            ["R,X001,T:X002,T:X004,out(Y001)", ",,X003,"],
            id="bit-after-mid-rung-or",
        ),
        pytest.param(
            "Or(X1, X2), ~X3", ["R,X001,T:~X003,out(Y001)", ",X002,"], id="normally-closed"
        ),
        pytest.param(
            "Or(X1, X2), rise(X3)", ["R,X001,T:rise(X003),out(Y001)", ",X002,"], id="rise"
        ),
        pytest.param(
            "Or(X1, X2), fall(X3)", ["R,X001,T:fall(X003),out(Y001)", ",X002,"], id="fall"
        ),
        pytest.param(
            "Or(X1, X2), DS1 >= 4", ["R,X001,T:DS1>=4,out(Y001)", ",X002,"], id="comparison"
        ),
        pytest.param(
            "Or(X1, X2), And(X3, X4)",
            ["R,X001,T:X003,X004,out(Y001)", ",X002,"],
            id="and-group",
        ),
        pytest.param(
            "Or(X1, X2), Or(X3), X4",
            ["R,X001,T:X003,X004,out(Y001)", ",X002,"],
            id="one-way-or-is-a-contact",
        ),
        pytest.param(
            "Or(And(X1, X2), X3), X4",
            ["R,X001,X002,T:X004,out(Y001)", ",X003,-,"],
            id="unequal-branches",
        ),
        pytest.param(
            "Or(X1, X2, X3), X4",
            ["R,X001,T:X004,out(Y001)", ",X002,|,", ",X003,"],
            id="three-way",
        ),
        pytest.param(
            "X1, Or(X2, X3, X4), X5",
            ["R,X001,T:X002,T:X005,out(Y001)", ",,T:X003,|,", ",,X004,"],
            id="three-way-mid-rung",
        ),
        pytest.param(
            "Or(X1, X2), Or(X3, X4), X5",
            ["R,X001,T:X003,T:X005,out(Y001)", ",X002,X004,"],
            id="series-ors-on-the-rail-share-the-merge-column",
        ),
        pytest.param(
            "X1, Or(X2, X3), Or(X4, X5)",
            ["R,X001,T:X002,T:X004,T,out(Y001)", ",,X003,X005,"],
            id="series-ors-after-a-contact-share-the-merge-column",
        ),
        pytest.param(
            "X1, Or(Or(X2, X3), X4)",
            ["R,X001,T:X002,T,out(Y001)", ",,T:X003,|,", ",,X004,"],
            id="or-inside-an-or-is-one-or",
        ),
        pytest.param(
            "Or(X1, X2), X3, Or(X4, X5)",
            ["R,X001,T:X003,T:X004,T,out(Y001)", ",X002,,X005,"],
            id="contact-between-ors",
        ),
    ],
)
def test_contact_after_or_merge_shares_the_merge_cell(conditions: str, rows: list[str]):
    _assert_or_merge(
        f"""
        with Program() as p:
            with rung({conditions}):
                out(Y1)
        """,
        _rows(*rows),
    )


@pytest.mark.parametrize(
    ("build", "rows"),
    [
        pytest.param(
            lambda: (x[1], Or(txt[1] != "AB", x[5])),
            ['R,X001,T:TXT1!="AB",T,out(C1)', ",,X005,"],
            id="in-an-or",
        ),
        pytest.param(
            lambda: (x[1], Or(txt[1] != "AB", x[5])),
            ['R,X001,T:TXT1!="AB",T,out(C1)', ",,X005,out(C2)"],
            id="in-an-or-with-two-outputs",
        ),
        pytest.param(
            lambda: (x[1], Or(x[2], x[3]), Or(txt[1] != "AB", x[5])),
            ['R,X001,T:X002,T:TXT1!="AB",T,out(C1)', ",,X003,X005,"],
            id="in-ors-in-series",
        ),
    ],
)
def test_a_text_compare_with_a_longer_literal_stays_one_compare_in_an_or(build, rows):
    # Underneath, TXT1 != "AB" is an Or of one compare per character.
    outputs = sum(row.split(",")[-1].startswith("out(") for row in rows)
    with Program(strict=False) as logic:
        with rung(*build()):
            for index in range(outputs):
                out(c[index + 1])
    bundle = pyrung_to_ladder(logic, TagMap({}, include_system=False))
    assert list(bundle.main_rows[1:-1]) == _rows(*rows)
    namespace: dict[str, object] = {}
    exec_with_source(ladder_to_pyrung(bundle), namespace)
    again = pyrung_to_ladder(namespace["logic"], namespace["mapping"])
    assert again.main_rows == bundle.main_rows


@pytest.mark.parametrize(
    ("conditions", "rows"),
    [
        pytest.param(
            "X1, Or(X2, X3)", ["R,X001,T:X002,T,out(Y001)", ",,X003,"], id="merge-ends-the-rung"
        ),
        pytest.param(
            "Or(X1, X2), Or(X3, X4)",
            ["R,X001,T:X003,T,out(Y001)", ",X002,X004,"],
            id="series-ors-on-the-rail",
        ),
    ],
)
def test_or_merge_keeps_its_bare_t(conditions: str, rows: list[str]):
    _assert_or_merge(
        f"""
        with Program() as p:
            with rung({conditions}):
                out(Y1)
        """,
        _rows(*rows),
    )


def test_or_merge_carries_a_branch_split():
    # A branch hangs from the Or's merge column, as in R34 of the CLICK save
    # (test_ladder_topology.py).
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(Or(X1, X2)):
                out(Y1)
                with branch(C1):
                    out(Y2)
        """,
        """
        R,X001,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,X002,C1,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
        """,
    )


def test_contact_merged_with_or_then_split_keeps_the_split_marker():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(Or(X1, X2), X3):
                out(Y1)
                out(Y2)
        """,
        """
        R,X001,T:X003,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,X002,,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
        """,
    )


def test_merged_contact_reads_back_as_the_or_it_was_written_as():
    logic, mapping = build_program(
        """
        with Program() as p:
            with rung(DS1 != 0, Or(DS2 == 2, DS2 >= 4), DS2 <= 6):
                out(C1)
        """
    )
    bundle = pyrung_to_ladder(logic, mapping)
    # This is Conf_Drum's rung as CLICK saved it.
    assert bundle.main_rows[1][:5] == ("R", "DS1!=0", "T:DS2==2", "T:DS2<=6", "-")
    assert bundle.main_rows[2][:4] == ("", "", "DS2>=4", "")
    assert "Rung(DS1 != 0, Or(DS2 == 2, DS2 >= 4), DS2 <= 6)" in ladder_to_pyrung(bundle).replace(
        "with rung(", "Rung("
    )


def test_branch_row_is_continuation_after_parent_conditions():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                out(Y1)
                with branch(X2):
                    out(Y2)
        """,
        """
        R,X001,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,,X002,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
        """,
    )


def test_multiple_branches_stack_vertical_markers():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                out(Y1)
                with branch(X2):
                    out(Y2)
                with branch(X3):
                    out(Y3)
        """,
        """
        R,X001,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,,T:X002,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
        ,,X003,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y003)
        """,
    )


def test_parent_instruction_after_branch_stays_on_parent_path():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                out(Y1)
                with branch(X2):
                    out(Y2)
                out(Y3)
        """,
        """
        R,X001,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,,T:X002,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
        ,,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y003)
        """,
    )


def test_branch_local_or_expands_with_click_topology():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                out(Y1)
                with branch(Or(X2, X3)):
                    out(Y2)
        """,
        """
        R,X001,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,,T:X002,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
        ,,X003,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,
        """,
    )


def test_branch_local_or_with_series_suffix_stays_mechanical():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                out(Y1)
                with branch(Or(X2, X3), X4):
                    out(Y2)
        """,
        """
        R,X001,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,,T:X002,T:X004,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
        ,,X003,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,
        """,
    )


def test_branch_local_or_with_series_suffix_pushes_post_branch_siblings_down():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                out(Y1)
                with branch(Or(X2, X3), X4):
                    out(Y2)
                out(Y3)
        """,
        """
        R,X001,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,,T:X002,T:X004,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
        ,,T:X003,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,
        ,,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y003)
        """,
    )


def test_branch_with_series_then_local_or_keeps_click_merge_topology():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                with branch(X2, Or(X3, X4)):
                    out(Y1)
                out(Y2)
        """,
        """
        R,X001,T:X002,T:X003,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,,|,X004,,,,,,,,,,,,,,,,,,,,,,,,,,,,,
        ,,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
        """,
    )


def test_branch_with_series_then_three_way_local_or_keeps_parent_continuation_visible():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                with branch(X2, Or(X3, X4, X5)):
                    out(Y1)
                out(Y2)
        """,
        """
        R,X001,T:X002,T:X003,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,,|,T:X004,|,,,,,,,,,,,,,,,,,,,,,,,,,,,,
        ,,|,X005,,,,,,,,,,,,,,,,,,,,,,,,,,,,,
        ,,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
        """,
    )


def test_multiple_instruction_rows_share_powered_path():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1, X2):
                out(Y1)
                latch(Y2)
                reset(Y3)
        """,
        """
        R,X001,X002,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,,,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,latch(Y002)
        ,,,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,reset(Y003)
        """,
    )


def test_immediate_contact_and_coils_render_canonical_tokens():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(immediate(X1)):
                out(immediate(Y1))
                latch(immediate(Y2))
                reset(immediate(Y3))
        """,
        """
        R,X001.immediate,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(immediate(Y001))
        ,,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,latch(immediate(Y002))
        ,,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,reset(immediate(Y003))
        """,
    )


def test_immediate_contiguous_range_renders_compact_token():
    Start = Bool("Start")
    Outputs = Block("Outputs", TagType.BOOL, 1, 4)

    with Program() as logic:
        with rung(Start):
            out(immediate(Outputs.select(1, 4)))

    mapping = TagMap(
        {
            Start: x[1],
            Outputs: y.select(1, 4),
        },
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)

    assert normalize_csv(tuple(bundle.main_rows)) == _literal_csv_rows(
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(immediate(Y001..Y004))
        """
    )


def test_vertical_wire_stack_for_three_or_branches():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(Or(X1, X2, X3), C1):
                out(Y1)
        """,
        """
        R,X001,T:C1,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,X002,|
        ,X003
        """,
    )


def test_builder_pin_rows_are_independent_continuations():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                count_up(Ctr, preset=5).down(X2).reset(X3)
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,count_up(CT1,CTD1,preset=5)
        ,X002,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,.down()
        ,X003,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,.reset()
        """,
    )


def test_forloop_lowers_to_for_body_and_next_rows():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                with forloop(3, oneshot=True):
                    out(Y1)
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,for(3,oneshot=1)
        R,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        R,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,next()
        """,
    )


def test_subroutine_files_sorted_and_return_tailed(tmp_path: Path):
    Start = Bool("Start")
    SubOut = Bool("SubOut")

    with Program() as logic:
        with rung(Start):
            call("beta-two")
            call("alpha")

        with subroutine("alpha"):
            with rung():
                out(SubOut)

        with subroutine("beta-two"):
            with rung():
                return_early()

    mapping = TagMap({Start: x[1], SubOut: y[1]}, include_system=False)
    bundle = pyrung_to_ladder(logic, mapping)
    assert [name for name, _ in bundle.subroutine_rows] == ["alpha", "beta-two"]
    assert normalize_csv(tuple(bundle.main_rows)) == _literal_csv_rows(
        """
        R,X001,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,call("beta-two")
        ,,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,call("alpha")
        """
    )
    alpha_rows = dict(bundle.subroutine_rows)["alpha"]
    beta_rows = dict(bundle.subroutine_rows)["beta-two"]
    assert normalize_csv(alpha_rows) == _literal_csv_rows(
        """
        R,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        R,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,return()
        """
    )
    assert normalize_csv(beta_rows) == _literal_csv_rows(
        """
        R,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,return()
        """
    )

    out_dir = tmp_path / "ladder"
    bundle.write(out_dir)
    assert (out_dir / "main.csv").exists()
    assert (out_dir / "subroutines" / "alpha.csv").exists()
    assert (out_dir / "subroutines" / "beta-two.csv").exists()


def test_bundle_writes_one_rung_source_entry_per_click_rung(tmp_path: Path):
    Enable = Bool("Enable")
    Light1 = Bool("Light1")
    Light2 = Bool("Light2")

    with Program() as logic:
        with rung(Enable):
            out(Light1)
        with rung(Enable).continued():
            out(Light2)

    mapping = TagMap(
        {Enable: x[1], Light1: y[1], Light2: y[2]},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)

    # The continued rung is a CLICK rung of its own, and it has its own source span.
    assert [entry.rung for entry in bundle.main_sources] == [1, 2, 3]
    assert [len(entry.sources) for entry in bundle.main_sources] == [1, 1, 0]  # 3 is end()
    first, second = bundle.main_sources[0].sources[0], bundle.main_sources[1].sources[0]
    assert first.source_line is not None and second.source_line is not None
    assert first.source_line < second.source_line
    for source in (first, second):
        assert source.source_file is not None
        assert Path(source.source_file).samefile(__file__)
        assert source.source_line is not None
        assert source.end_line is not None
        assert source.end_line >= source.source_line

    out_dir = tmp_path / "ladder"
    bundle.write(out_dir)
    manifest = json.loads((out_dir / "rung_sources.json").read_text(encoding="utf-8"))
    assert manifest["version"] == 1
    assert [entry["rung"] for entry in manifest["main"]] == [1, 2, 3]
    assert [len(entry["sources"]) for entry in manifest["main"]] == [1, 1, 0]


def test_the_click_rungs_of_a_rung_with_no_contact_share_its_source_span():
    with Program() as logic:
        with rung():
            out(y[1])
            out(y[2])
        with rung(x[1]):
            out(y[3])

    bundle = pyrung_to_ladder(logic, TagMap(include_system=False))
    first, second, third, _end = bundle.main_sources
    assert first.sources == second.sources
    line, next_line = first.sources[0].source_line, third.sources[0].source_line
    assert line is not None and next_line is not None
    assert next_line > line


def _quote_search(value):
    Enable = Bool("Enable")
    Chars = Block("Chars", TagType.CHAR, 1, 4)
    Result = Int("Result")
    Found = Bool("Found")

    with Program() as logic:
        with rung(Enable):
            search(Chars.select(1, 4) == value, result=Result, found=Found)
        with rung(Enable):
            search(Chars.select(1, 4) == "normal", result=Result, found=Found)

    mapping = TagMap(
        {
            Enable: x[1],
            Chars: txt.select(1, 4),
            Result: ds[1],
            Found: c[1],
        },
        include_system=False,
    )
    return logic, mapping


def test_a_quote_on_its_own_exports_as_its_character_code():
    # $22 is the code of the quote character.
    bundle = pyrung_to_ladder(*_quote_search('"'))
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]

    assert tokens == [
        "search(TXT1..TXT4 == $22,result=DS1,found=C1)",
        'search(TXT1..TXT4 == "normal",result=DS1,found=C1)',
        "end()",
    ]


def test_a_quote_on_its_own_loads_from_the_csv(tmp_path: Path):
    from laddercodec import read_csv

    bundle = pyrung_to_ladder(*_quote_search('"'))
    out_dir = tmp_path / "ladder"
    bundle.write(out_dir)

    values = [
        getattr(instruction, "value", None)
        for loaded in read_csv(out_dir / "main.csv")
        for instruction in loaded.instructions
    ]
    assert "$22" in values


def test_a_search_writes_a_quote_among_other_characters_as_typed(tmp_path: Path):
    from laddercodec import read_csv

    logic, mapping = _quote_search('sub"name')
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens[0] == 'search(TXT1..TXT4 == "sub"name",result=DS1,found=C1)'
    bundle.write(tmp_path)
    values = [
        getattr(instruction, "value", None)
        for loaded in read_csv(tmp_path / "main.csv")
        for instruction in loaded.instructions
    ]
    assert values[0] == '"sub"name"'


def test_tokens_include_explicit_defaults_and_oneshot():
    Enable = Bool("Enable")
    Light = Bool("Light")
    Dest1 = Int("Dest1")
    Dest2 = Int("Dest2")
    Result = Int("Result")
    Found = Bool("Found")
    Data = Block("Data", TagType.INT, 1, 2)
    Chars = Block("Chars", TagType.CHAR, 1, 2)
    PackDest = Int("PackDest")

    with Program() as logic:
        with rung(Enable):
            out(Light)
        with rung(Enable):
            copy(5, Dest1)
        with rung(Enable):
            math(Dest1 + 1, Dest2)
        with rung(Enable):
            search(Data.select(1, 2) == 1, result=Result, found=Found)
        with rung(Enable):
            pack_text(Chars.select(1, 2), PackDest)

    mapping = TagMap(
        {
            Enable: x[1],
            Light: y[1],
            Dest1: ds[1],
            Dest2: ds[2],
            Result: ds[3],
            Found: c[1],
            Data: ds.select(10, 11),
            Chars: txt.select(1, 2),
            PackDest: ds[4],
        },
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]

    assert tokens == [
        "out(Y001)",
        "copy(5,DS1)",
        "math(DS1 + 1,DS2,mode=decimal)",
        "search(DS10..DS11 == 1,result=DS3,found=C1)",
        "pack_text(TXT1..TXT2,DS4)",
        "end()",
    ]


def test_calc_hex_token_uses_inferred_hex_mode():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                math(DH1 | DH2, DH3)
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,math(DH1 OR DH2,DH3,mode=hex)
        """,
    )


def test_calc_refuses_wide_constants_even_when_allowed():
    # pyrung runs the 3000000000 as its low 32 bits, as a pasted one ran on a CLICK.
    # Validation refuses it ("math-constant-out-of-range"), because CLICK's editor does.
    # laddercodec won't build the formula, so the export refuses it even when you allow
    # the code. An export that skips the checks writes the formula as written.
    from pyrung.click.ladder import LadderExportError

    logic, mapping = build_program(
        """
        with Program() as p:
            with rung(X1):
                math(DD1 / 3000000000, DS1)
        """
    )
    with pytest.raises(LadderExportError, match="math-constant-out-of-range"):
        pyrung_to_ladder(logic, mapping)
    with pytest.raises(LadderExportError, match="Could not write math"):
        pyrung_to_ladder(logic, mapping, allow=("math-constant-out-of-range",))
    bundle = pyrung_to_ladder(logic, mapping, validate=False)
    assert normalize_csv(bundle.main_rows) == _literal_csv_rows(
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,math(DD1 / 3000000000,DS1,mode=decimal)
        """
    )


def test_calc_token_uses_click_native_operators():
    """Math expressions use Click-native operator syntax in CSV tokens."""
    from pyrung.core.expression import lsh, rsh, sqrt

    Enable = Bool("Enable")
    A = Int("A")
    B = Int("B")
    Result = Int("Result")
    H1 = Block("H1", TagType.WORD, 1, 1)
    H2 = Block("H2", TagType.WORD, 1, 1)
    HDest = Block("HDest", TagType.WORD, 1, 1)

    with Program() as logic:
        # Decimal-mode operators
        with rung(Enable):
            math(A**2, Result)  # Power → ^
        with rung(Enable):
            math(A % B, Result)  # Modulo → MOD
        with rung(Enable):
            math(A + B, Result)  # Addition with spaces
        with rung(Enable):
            math(sqrt(A), Result)  # MathFuncExpr → uppercase Click name
        # Hex-mode operators (WORD tags)
        with rung(Enable):
            math(H1[1] << 3, HDest[1])  # Left shift operator → LSH
        with rung(Enable):
            math(H1[1] >> 1, HDest[1])  # Right shift operator → RSH
        with rung(Enable):
            math(lsh(H1[1], 4), HDest[1])  # ShiftFuncExpr
        with rung(Enable):
            math(rsh(H1[1], 2), HDest[1])  # ShiftFuncExpr
        with rung(Enable):
            math(H1[1] & H2[1], HDest[1])  # AND
        with rung(Enable):
            math(H1[1] | H2[1], HDest[1])  # OR
        with rung(Enable):
            math(H1[1] ^ H2[1], HDest[1])  # XOR

    mapping = TagMap(
        {
            Enable: x[1],
            A: ds[1],
            B: ds[2],
            Result: ds[3],
            H1[1]: dh[1],
            H2[1]: dh[2],
            HDest[1]: dh[3],
        },
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]

    assert tokens == [
        "math(DS1 ^ 2,DS3,mode=decimal)",
        "math(DS1 MOD DS2,DS3,mode=decimal)",
        "math(DS1 + DS2,DS3,mode=decimal)",
        "math(SQRT ( DS1 ),DS3,mode=decimal)",
        "math(LSH ( DH1 , 3h ),DH3,mode=hex)",
        "math(RSH ( DH1 , 1h ),DH3,mode=hex)",
        "math(LSH ( DH1 , 4h ),DH3,mode=hex)",
        "math(RSH ( DH1 , 2h ),DH3,mode=hex)",
        "math(DH1 AND DH2,DH3,mode=hex)",
        "math(DH1 OR DH2,DH3,mode=hex)",
        "math(DH1 XOR DH2,DH3,mode=hex)",
        "end()",
    ]


def test_calc_math_func_names_use_click_convention():
    """All math function names map to Click formula-pad names."""
    from pyrung.core.expression import (
        acos,
        asin,
        atan,
        cos,
        degrees,
        log,
        log10,
        radians,
        sin,
        sqrt,
        tan,
    )
    from pyrung.core.tag import Real

    Enable = Bool("Enable")
    A = Real("A")
    Result = Real("Result")

    func_and_click_name = [
        (sqrt, "SQRT"),
        (sin, "SIN"),
        (cos, "COS"),
        (tan, "TAN"),
        (asin, "ASIN"),
        (acos, "ACOS"),
        (atan, "ATAN"),
        (radians, "RAD"),
        (degrees, "DEG"),
        (log10, "LOG"),
        (log, "LN"),
    ]

    for func, click_name in func_and_click_name:
        with Program() as logic:
            with rung(Enable):
                math(func(A), Result)

        mapping = TagMap(
            {Enable: x[1], A: df[1], Result: df[2]},
            include_system=False,
        )
        bundle = pyrung_to_ladder(logic, mapping)
        tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
        assert tokens == [f"math({click_name} ( DF1 ),DF2,mode=decimal)", "end()"], (
            f"{func.__name__} should export as {click_name}, tokens={tokens}"
        )


def test_mixed_family_calc_fails_precheck_with_math_operand_bank():
    Enable = Bool("Enable")
    A = Int("A")
    H = Block("H", TagType.WORD, 1, 1)
    Dest = Int("Dest")

    with Program() as logic:
        with rung(Enable):
            math(A + H[1], Dest)

    mapping = TagMap(
        {
            Enable: x[1],
            A: ds[1],
            H[1]: dh[1],
            Dest: ds[2],
        },
        include_system=False,
    )

    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, mapping)

    assert list(exc_info.value.issues) == [
        {
            "path": "main.rung[1].instruction[0](CalcInstruction).instruction",
            "message": (
                "[math-operand-bank] error\n"
                " --> Main:R1\n"
                "  |\n"
                "  |  math((A + H1), Dest)\n"
                "  |       ^^^^^^^^ DH1 is refused\n"
                "  |\n"
                "  = hint: A decimal Math takes only DS, DD, DF, TD, CTD and SD registers and "
                "decimal constants, and X, Y, C, T and SC bits only as the range of "
                "SUM ( a : b ). Split it into a math() of WORD tags and a math() of the other "
                "tags. Pass the result from one to the other through a tag. CLICK's error is "
                "OBJ-1002."
            ),
            "source_file": None,
            "source_line": None,
        }
    ]


def test_tokens_cover_remaining_instruction_families_and_pin_rows():
    Enable = Bool("Enable")

    SrcBlock = Block("SrcBlock", TagType.INT, 1, 3)
    DstBlock = Block("DstBlock", TagType.INT, 1, 3)
    Bits = Block("Bits", TagType.BOOL, 1, 32)
    Words = Block("Words", TagType.INT, 1, 2)
    DWord = Dint("DWord")

    TonReset = Bool("TonReset")

    CdReset = Bool("CdReset")

    ShiftClock = Bool("ShiftClock")
    ShiftReset = Bool("ShiftReset")

    DrumReset = Bool("DrumReset")
    DrumJump = Bool("DrumJump")
    DrumJog = Bool("DrumJog")
    DrumStep = Int("DrumStep")
    DrumAcc = Int("DrumAcc")
    DrumDone = Bool("DrumDone")
    DrumOut1 = Bool("DrumOut1")
    DrumOut2 = Bool("DrumOut2")
    Event1 = Bool("Event1")
    Event2 = Bool("Event2")

    SendSource = Int("SendSource")
    SendBusy = Bool("SendBusy")
    SendSuccess = Bool("SendSuccess")
    SendError = Bool("SendError")
    SendEx = Int("SendEx")
    RecvDest = Int("RecvDest")
    RecvBusy = Bool("RecvBusy")
    RecvSuccess = Bool("RecvSuccess")
    RecvError = Bool("RecvError")
    RecvEx = Int("RecvEx")

    with Program() as logic:
        with rung(Enable):
            blockcopy(SrcBlock.select(1, 3), DstBlock.select(1, 3), oneshot=True)
        with rung(Enable):
            fill(7, DstBlock.select(1, 3), oneshot=True)
        with rung(Enable):
            pack_bits(Bits.select(1, 16), DWord, oneshot=True)
        with rung(Enable):
            pack_words(Words.select(1, 2), DWord, oneshot=True)
        with rung(Enable):
            unpack_to_bits(DWord, Bits.select(1, 32), oneshot=True)
        with rung(Enable):
            unpack_to_words(DWord, Words.select(1, 2), oneshot=True)
        with rung(Enable):
            on_delay(Tmr, preset=100).reset(TonReset)
        with rung(Enable):
            off_delay(Timer2, preset=50)
        with rung(Enable):
            count_down(Counter3, preset=9).reset(CdReset)
        with rung(Enable):
            shift(Bits.select(1, 8)).clock(ShiftClock).reset(ShiftReset)
        with rung(Enable):
            event_drum(
                outputs=[DrumOut1, DrumOut2],
                events=[Event1, Event2],
                pattern=[[1, 0], [0, 1]],
                current_step=DrumStep,
                completion_flag=DrumDone,
            ).reset(DrumReset).jump(DrumJump, step=DrumStep).jog(DrumJog)
        with rung(Enable):
            time_drum(
                outputs=[DrumOut1, DrumOut2],
                presets=[100, 200],
                pattern=[[1, 0], [0, 1]],
                current_step=DrumStep,
                accumulator=DrumAcc,
                completion_flag=DrumDone,
            ).reset(DrumReset).jump(DrumJump, step=DrumStep).jog(DrumJog)
        with rung(Enable):
            send(
                target=ModbusTcpTarget("plc1", "127.0.0.1", port=502, device_id=3),
                remote_start="DS1",
                source=SendSource,
                sending=SendBusy,
                success=SendSuccess,
                error=SendError,
                exception_response=SendEx,
            )
        with rung(Enable):
            receive(
                target=ModbusTcpTarget("plc2", "127.0.0.1", port=502, device_id=4),
                remote_start="DS2",
                dest=RecvDest,
                receiving=RecvBusy,
                success=RecvSuccess,
                error=RecvError,
                exception_response=RecvEx,
            )

    mapping = TagMap(
        {
            Enable: x[1],
            SrcBlock: ds.select(100, 102),
            DstBlock: ds.select(200, 202),
            Bits: c.select(10, 41),
            Words: ds.select(300, 301),
            DWord: dd[1],
            Tmr.Done: t[1],
            Tmr.Acc: td[1],
            TonReset: x[2],
            Timer2.Done: t[2],
            Timer2.Acc: td[2],
            Counter3.Done: ct[3],
            Counter3.Acc: ctd[3],
            CdReset: x[3],
            ShiftClock: x[4],
            ShiftReset: x[5],
            DrumReset: x[6],
            DrumJump: x[7],
            DrumJog: x[8],
            DrumStep: ds[10],
            DrumAcc: td[10],
            DrumDone: c[2],
            DrumOut1: y[1],
            DrumOut2: c[1],
            Event1: x[9],
            Event2: sc[50],
            SendSource: ds[20],
            SendBusy: c[3],
            SendSuccess: c[4],
            SendError: c[5],
            SendEx: ds[21],
            RecvDest: ds[22],
            RecvBusy: c[6],
            RecvSuccess: c[7],
            RecvError: c[8],
            RecvEx: ds[23],
        },
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]

    assert tokens == [
        "blockcopy(DS100..DS102,DS200..DS202,oneshot=1)",
        "fill(7,DS200..DS202,oneshot=1)",
        "pack_bits(C10..C25,DD1,oneshot=1)",
        "pack_words(DS300..DS301,DD1,oneshot=1)",
        "unpack_to_bits(DD1,C10..C41,oneshot=1)",
        "unpack_to_words(DD1,DS300..DS301,oneshot=1)",
        "on_delay(T1,TD1,preset=100,unit=Tms)",
        ".reset()",
        "off_delay(T2,TD2,preset=50,unit=Tms)",
        "count_down(CT3,CTD3,preset=9)",
        ".reset()",
        "shift(C10..C17)",
        ".clock()",
        ".reset()",
        "event_drum(outputs=[Y001,C1],events=[X009,SC50],pattern=[[1,0],[0,1]],current_step=DS10,completion_flag=C2)",
        ".reset()",
        ".jump(DS10)",
        ".jog()",
        "time_drum(outputs=[Y001,C1],presets=[100,200],unit=Tms,pattern=[[1,0],[0,1]],current_step=DS10,accumulator=TD10,completion_flag=C2)",
        ".reset()",
        ".jump(DS10)",
        ".jog()",
        'send(target=ModbusTcpTarget(name="plc1",ip="127.0.0.1",port=502,device_id=3),remote_start="DS1",source=DS20,sending=C3,success=C4,error=C5,exception_response=DS21)',
        'receive(target=ModbusTcpTarget(name="plc2",ip="127.0.0.1",port=502,device_id=4),remote_start="DS2",dest=DS22,receiving=C6,success=C7,error=C8,exception_response=DS23)',
        "end()",
    ]


def test_precheck_and_issue_payload():
    A = Int("A")
    Dest = Int("Dest")

    with Program() as logic:
        with rung():
            copy(A * 2, Dest)

    mapping = TagMap({A: ds[1], Dest: ds[2]}, include_system=False)

    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, mapping)

    assert list(exc_info.value.issues) == [
        {
            "path": "main.rung[1].instruction[0](CopyInstruction).instruction.source",
            "message": (
                "[CLK_EXPR_ONLY_IN_MATH] error\n"
                "  Expression used outside a math() instruction at "
                "main.rung[1].instruction[0](CopyInstruction).instruction.source.\n"
                " --> main.rung[1].instruction[0](CopyInstruction).instruction.source\n"
                "  = hint: Expression 'A * 2' cannot be used directly here. Move it into "
                "math(A * 2, temp) and use temp in this context."
            ),
            "source_file": None,
            "source_line": None,
        }
    ]
    # The exception text prints the finding once, without the path in front of it.
    lines = str(exc_info.value).splitlines()
    assert lines[1] == "  [CLK_EXPR_ONLY_IN_MATH] error"
    assert lines[3] == "   --> main.rung[1].instruction[0](CopyInstruction).instruction.source"
    assert len(lines) == 5
    assert all(line.startswith("    ") for line in (lines[2], lines[4]))


def test_export_error_puts_the_place_before_an_issue_that_is_no_finding():
    error = LadderExportError(
        [
            {"path": "main.rung[1]", "message": "One line."},
            {"path": "main.rung[2]", "message": "First line.\nSecond line."},
        ]
    )
    assert str(error).splitlines()[1:] == [
        "  main.rung[1]: One line.",
        "  main.rung[2]: First line.",
        "    Second line.",
    ]


def test_immediate_non_contiguous_range_fails_with_explicit_diagnostic():
    Start = Bool("Start")
    Outputs = Block("Outputs", TagType.BOOL, 1, 4)

    with Program() as logic:
        with rung(Start):
            out(immediate(Outputs.select(1, 4)))

    mapping = TagMap(
        {
            Start: x[1],
            Outputs[1]: y[1],
            Outputs[2]: y[3],
            Outputs[3]: y[4],
            Outputs[4]: y[6],
        },
        include_system=False,
    )

    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, mapping)

    (issue,) = exc_info.value.issues
    assert issue["path"] == "main.rung[1].instruction[0](OutInstruction).instruction"
    assert issue["message"].startswith(
        "[CLK_COPY_RANGE_NOT_CONSECUTIVE] error\n"
        "  CLICK refuses out(immediate(Outputs1..Outputs4)) at "
        "main.rung[1].instruction[0](OutInstruction).instruction. "
        "Outputs1..Outputs4 maps onto [Y001,Y003,Y004,Y006]."
    )


def test_immediate_contact_outside_x_fails_with_explicit_diagnostic():
    Sensor = Bool("Sensor")
    Coil = Bool("Coil")

    with Program() as logic:
        with rung(immediate(Sensor)):
            out(Coil)

    mapping = TagMap({Sensor: c[1], Coil: y[1]}, include_system=False)

    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, mapping)

    assert [issue["message"] for issue in exc_info.value.issues] == [
        "[immediate-contact-not-x] error\n"
        " --> Main:R1\n"
        "  |\n"
        "  |  with rung(immediate(Sensor)):\n"
        "  |            ^^^^^^^^^^^^^^^^^ Sensor (C1) is not allowed\n"
        "  |\n"
        "  = hint: An immediate contact takes X only. Map it to an X input, or use a plain contact."
    ]


def test_immediate_in_copy_fails_with_context_diagnostic():
    Enable = Bool("Enable")
    Source = Bool("Source")
    Dest = Int("Dest")

    with Program() as logic:
        with rung(Enable):
            copy(immediate(Source), Dest)

    mapping = TagMap(
        {
            Enable: x[1],
            Source: x[2],
            Dest: ds[1],
        },
        include_system=False,
    )

    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, mapping)

    assert exc_info.value.issues[0] == {
        "path": "main.rung[1].instruction[0](CopyInstruction).instruction.source",
        "message": (
            "[CLK_IMMEDIATE_CONTEXT_NOT_ALLOWED] error\n"
            "  immediate() is not allowed at "
            "main.rung[1].instruction[0](CopyInstruction).instruction.source. CLICK accepts "
            "immediate() only on a contact or a coil.\n"
            " --> main.rung[1].instruction[0](CopyInstruction).instruction.source\n"
            "  = hint: Use immediate() only on a contact, or on the target of out(), "
            "latch(), reset() or toggle()."
        ),
        "source_file": None,
        "source_line": None,
    }


def test_nested_subroutine_call_issue_includes_source_location():
    A = Bool("A")
    SubOut = Bool("SubOut")

    with Program() as logic:
        with rung(A):
            call("outer")

        with subroutine("outer"):
            with rung():
                call("inner")

        with subroutine("inner"):
            with rung():
                out(SubOut)

    mapping = TagMap({A: x[1], SubOut: y[1]}, include_system=False)

    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, mapping)

    issue = exc_info.value.issues[0]
    assert issue["path"] == "subroutine[outer].rung[1].instruction[0](CallInstruction)"
    assert issue["message"] == (
        "This call() is inside a subroutine. CLICK does not support nested "
        "subroutine calls. Call both subroutines from the main program."
    )
    assert isinstance(issue["source_file"], str)
    assert Path(issue["source_file"]).samefile(__file__)
    assert isinstance(issue["source_line"], int)


# --- Rung comment rows ---


def test_comment_single_line():
    _assert_export_main_rows(
        """
        with Program() as p:
            comment("Turn on B when A is true.")
            with rung(X1):
                out(Y1)
        """,
        """
        #,Turn on B when A is true.
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        """,
    )


def test_comment_multi_line():
    _assert_export_main_rows(
        """
        with Program() as p:
            comment("Line one.\\nLine two.")
            with rung(X1):
                out(Y1)
        """,
        """
        #,Line one.
        #,Line two.
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        """,
    )


def test_no_comment_no_extra_rows():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                out(Y1)
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        """,
    )


def test_comment_with_branches():
    A = Bool("A")
    Mode = Bool("Mode")
    Y1 = Bool("Y1")
    Y2 = Bool("Y2")

    with Program() as logic:
        comment("Branching rung.")
        with rung(A):
            with branch(Mode):
                out(Y1)
            with branch(~Mode):
                out(Y2)

    mapping = TagMap({A: x[1], Mode: c[1], Y1: y[1], Y2: y[2]}, include_system=False)
    bundle = pyrung_to_ladder(logic, mapping)

    # Comment row should be first, before the R row
    assert bundle.main_rows[1] == ("#", "Branching rung.")
    assert bundle.main_rows[2][0] == "R"


def test_empty_branch_comment_fails_round_trip_validation():
    logic, mapping = build_program("""
        with Program() as p:
            comment("No rows should be emitted.")
            with rung(X1):
                with branch(C1):
                    pass
    """)

    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, mapping)

    issue = exc_info.value.issues[0]
    assert issue["path"] == "main"
    assert issue["message"] == (
        "CSV round-trip validation failed: comment sequence mismatch: "
        "expected ['No rows should be emitted.'], got []"
    )


@pytest.mark.parametrize(
    ("text", "allow"),
    [
        ("x" * 1500, ()),
        ("x" * 1500, ("comment-too-long",)),
        # 800 characters, but each é takes more than one byte.
        ("é" * 800, ()),
    ],
)
def test_the_export_refuses_a_comment_that_click_cannot_store(text, allow):
    from pyrung import PLC

    with Program() as logic:
        comment(text)
        with rung(x[1]):
            out(y[1])
    PLC(logic).step()  # The program still builds and runs.

    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, TagMap(include_system=False), allow=allow)
    issue = exc_info.value.issues[0]
    assert issue["path"] == "main.rung[1]"
    assert str(issue["message"]).startswith("The comment is too long: CLICK would store")
    assert Path(str(issue["source_file"])).samefile(__file__)


def _with_extra_finding(monkeypatch, program_name: str):
    """Make the export's check() also report an unwired input on the first rung of a program."""
    from laddercodec import Code, Finding

    from pyrung.click.ladder import _exporter

    real_check = _exporter.check
    extra = Finding(
        rung=0,
        code=Code.UNWIRED_INPUT,
        click_id=None,
        captured=False,
        row=0,
        column=31,
        message="row 1, column AF: this input has no wire.",
        program=program_name,
    )
    monkeypatch.setattr(_exporter, "check", lambda project: [*real_check(project), extra])


def test_the_export_refuses_a_check_finding_and_names_its_rung(monkeypatch):
    _with_extra_finding(monkeypatch, "Main Program")
    with Program() as logic:
        with rung(x[1]):
            out(y[1])
    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, TagMap(include_system=False))
    (issue,) = exc_info.value.issues
    assert issue["path"] == "main.rung[1]"
    # The path says where the finding is, so the message leaves out laddercodec's cell.
    assert issue["message"] == "This input has no wire."


def test_the_export_drops_the_cell_from_a_finding_in_clicks_numbering():
    from laddercodec import Code, Finding

    from pyrung.click.ladder._exporter import _finding_message

    finding = Finding(
        rung=0,
        code=Code.UNWIRED_INPUT,
        click_id="C0202",
        captured=True,
        row=1,
        column=3,
        message="row 2, column D in CLICK's numbering: this input has no wire. (CLICK: C0202)",
        program="Main Program",
    )
    assert _finding_message(finding) == "This input has no wire. (CLICK: C0202)"


def test_allowing_a_laddercodec_code_lets_its_finding_through(monkeypatch):
    _with_extra_finding(monkeypatch, "Main Program")
    with Program() as logic:
        with rung(x[1]):
            out(y[1])
    pyrung_to_ladder(logic, TagMap(include_system=False), allow=["unwired-input"])


def test_a_subroutine_called_main_program_gets_its_own_findings():
    with Program(strict=False) as logic:
        with rung(x[1]):
            call("Main Program")
        with subroutine("Main Program"):
            comment("x" * 1500)
            with rung(x[2]):
                out(y[2])
    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, TagMap(include_system=False))
    (issue,) = exc_info.value.issues
    assert issue["path"] == "subroutine[Main Program].rung[1]"


def test_a_comment_breaks_lines_only_at_a_newline():
    with Program() as logic:
        comment("One\rTwo\nThree")
        with rung(x[1]):
            out(y[1])
    rows = pyrung_to_ladder(logic, TagMap(include_system=False)).main_rows
    assert rows[1:3] == (("#", "One\rTwo"), ("#", "Three"))


# --- Subroutine names ---


def _program_with_subroutines(*names: str) -> Program:
    with Program(strict=False) as logic:
        for index, name in enumerate(names, start=1):
            with rung(x[index]):
                call(name)
        for index, name in enumerate(names, start=1):
            with subroutine(name):
                with rung(x[index]):
                    out(y[index])
    return logic


@pytest.mark.parametrize(
    ("names", "code", "message"),
    [
        # laddercodec words these refusals. The test checks that each names the subroutine.
        (("a" * 25,), "invalid-subroutine-name", repr("a" * 25)),
        (("Fill/Drain",), "invalid-subroutine-name", "'Fill/Drain'"),
        (("CON",), "invalid-subroutine-name", "'CON'"),
        (("   ",), "blank-field", "has a blank name"),
        (("Pump", "pump"), "duplicate-subroutine-name", "ignores the case of A-Z"),
        # laddercodec's write_bundle() would refuse these names or change them.
        (("Fill\tTank",), "invalid-subroutine-name", "control character U+0009"),
        ((" Pump",), "invalid-subroutine-name", "starts or ends with a space"),
        (("Pump ",), "invalid-subroutine-name", "starts or ends with a space"),
        (("É1", "é1"), "duplicate-subroutine-name", "would be one file on Windows"),
        (("i1", "ı1"), "duplicate-subroutine-name", "would be one file on Windows"),
    ],
)
def test_the_export_refuses_a_subroutine_name_that_click_refuses(names, code, message):
    from pyrung import PLC
    from pyrung.click.validation import validate_click_program

    logic = _program_with_subroutines(*names)
    PLC(logic).step()  # The program still builds and runs.

    report = validate_click_program(logic, TagMap(include_system=False), mode="warn")
    (finding,) = [f for f in report.warnings if f.code == code]
    assert message in finding.message
    if code == "invalid-subroutine-name":
        assert finding.message.endswith(". Rename the subroutine.")
    # The message holds laddercodec's words for the rule, but not its CLICK id.
    assert "GUI-" not in finding.message
    strict = validate_click_program(logic, TagMap(include_system=False), mode="strict")
    assert [f.message for f in strict.errors if f.code == code] == [finding.message]

    with pytest.raises(LadderExportError, match=re.escape(message)):
        pyrung_to_ladder(logic, TagMap(include_system=False))
    # Allowing the code doesn't help, because the export could not write the file.
    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, TagMap(include_system=False), allow=[code])
    (issue,) = exc_info.value.issues
    assert issue["path"] == f"subroutine[{names[-1]}]"
    assert issue["message"] == finding.message


def test_a_subroutine_name_with_a_quote_mark_is_refused():
    from pyrung.click.validation.portability import _subroutine_name_problems

    # The program refuses the name before the export sees it.
    with pytest.raises(ValueError, match="double quote"):
        _program_with_subroutines('Say "hi"')
    ((code, _name, message),) = _subroutine_name_problems(['Say "hi"'])
    assert code == "invalid-subroutine-name"
    assert "'Say \"hi\"'" in message
    assert message.endswith(". Rename the subroutine.")
    assert "GUI-" not in message


def test_a_subroutine_name_with_a_space_inside_exports():
    logic = _program_with_subroutines("Fill Tank")
    bundle = pyrung_to_ladder(logic, TagMap(include_system=False))
    assert [name for name, _rows in bundle.subroutine_rows] == ["Fill Tank"]


def test_write_creates_the_subroutines_folder_with_no_subroutines(tmp_path):
    with Program() as logic:
        with rung(x[1]):
            out(y[1])
    pyrung_to_ladder(logic, TagMap(include_system=False)).write(tmp_path)
    assert (tmp_path / "subroutines").is_dir()
    assert list((tmp_path / "subroutines").iterdir()) == []


# --- Hand-drawn Or patterns (tests/fixtures/click_or_topology.csv), importer only ---


_NATIVE_OR_TOPOLOGY_FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "click_or_topology.csv"
)


@functools.lru_cache(maxsize=1)
def _native_or_topology_rows() -> dict[int, tuple[tuple[str, ...], ...]]:
    patterns: dict[int, list[tuple[str, ...]]] = {}
    current_pattern: int | None = None

    with _NATIVE_OR_TOPOLOGY_FIXTURE.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        for row in reader:
            if not row:
                continue

            marker = row[0]
            if marker == "#":
                text = row[1].strip() if len(row) > 1 else ""
                match = re.match(r"^(\d+)\.", text)
                if match is not None:
                    current_pattern = int(match.group(1))
                    patterns[current_pattern] = []
                continue

            if marker in {"R", ""} and current_pattern is not None:
                patterns[current_pattern].append(tuple(row))

    return {key: tuple(rows) for key, rows in patterns.items()}


def _assert_native_pattern(
    *,
    pattern_id: int,
    logic: Program,
    mapping: TagMap,
    expected_rows: tuple[tuple[str, ...], ...],
) -> None:
    """The hand-drawn pattern imports as *logic*, and *logic* exports as *expected_rows*.

    The fixture was drawn by hand and never saved by a CLICK, so it pins only what the importer
    reads. The export draws the form that CLICK's syntax check keeps (test_ladder_topology.py).
    """
    from pyrung.click.ladder._exporter import _LadderExporter

    exporter = _LadderExporter(tag_map=mapping, program=logic)
    exporter._validate_scope_roundtrip(
        source_rungs=logic.rungs,
        rendered_rows=list(_native_or_topology_rows()[pattern_id]),
        scope="main",
        subroutine_name=None,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    assert bundle.main_rows == (_header(), *expected_rows, _END_ROW)


def test_native_or_topology_fixture_shape():
    patterns = _native_or_topology_rows()
    assert set(patterns) == set(range(1, 9))
    assert all(len(row) == 33 for rows in patterns.values() for row in rows)


def test_native_pattern_1_mid_rung_or():
    X001 = Bool("X001")
    X002 = Bool("X002")
    C1 = Bool("C1")
    Y001 = Bool("Y001")

    with Program() as logic:
        with rung(X001, Or(X002, C1)):
            out(Y001)

    mapping = TagMap({X001: x[1], X002: x[2], C1: c[1], Y001: y[1]}, include_system=False)
    expected = (
        _row("R", ["X001", "T:X002", "T"], "out(Y001)"),
        _blank_row("", ["", "C1"]),
    )
    _assert_native_pattern(pattern_id=1, logic=logic, mapping=mapping, expected_rows=expected)


def test_native_pattern_2_series_ors():
    X001 = Bool("X001")
    X002 = Bool("X002")
    C1 = Bool("C1")
    C2 = Bool("C2")
    Y001 = Bool("Y001")

    with Program() as logic:
        with rung(Or(X001, X002), Or(C1, C2)):
            out(Y001)

    mapping = TagMap({X001: x[1], X002: x[2], C1: c[1], C2: c[2], Y001: y[1]}, include_system=False)
    expected = (
        _row("R", ["X001", "T:C1", "T"], "out(Y001)"),
        _blank_row("", ["X002", "C2"]),
    )
    _assert_native_pattern(pattern_id=2, logic=logic, mapping=mapping, expected_rows=expected)


def test_native_pattern_3_or_plus_branch():
    X001 = Bool("X001")
    X002 = Bool("X002")
    C1 = Bool("C1")
    Y001 = Bool("Y001")
    Y002 = Bool("Y002")

    with Program() as logic:
        with rung(Or(X001, X002)):
            out(Y001)
            with branch(C1):
                out(Y002)

    mapping = TagMap(
        {X001: x[1], X002: x[2], C1: c[1], Y001: y[1], Y002: y[2]},
        include_system=False,
    )
    expected = (
        _row("R", ["X001", "T"], "out(Y001)"),
        _row("", ["X002", "C1"], "out(Y002)"),
    )
    _assert_native_pattern(pattern_id=3, logic=logic, mapping=mapping, expected_rows=expected)


def test_native_pattern_4_three_way_or_plus_branch():
    X001 = Bool("X001")
    X002 = Bool("X002")
    X003 = Bool("X003")
    C1 = Bool("C1")
    Y001 = Bool("Y001")
    Y002 = Bool("Y002")

    with Program() as logic:
        with rung(Or(X001, X002, X003)):
            out(Y001)
            with branch(C1):
                out(Y002)

    mapping = TagMap(
        {X001: x[1], X002: x[2], X003: x[3], C1: c[1], Y001: y[1], Y002: y[2]},
        include_system=False,
    )
    expected = (
        _row("R", ["X001", "T"], "out(Y001)"),
        _row("", ["X002", "T:C1"], "out(Y002)"),
        _blank_row("", ["X003"]),
    )
    _assert_native_pattern(pattern_id=4, logic=logic, mapping=mapping, expected_rows=expected)


def test_native_pattern_5_combined_or_multi_output_branch():
    X001 = Bool("X001")
    X002 = Bool("X002")
    X003 = Bool("X003")
    X004 = Bool("X004")
    C1 = Bool("C1")
    Y001 = Bool("Y001")
    Y002 = Bool("Y002")
    Y003 = Bool("Y003")

    with Program() as logic:
        with rung(X001, Or(X002, X003, X004)):
            out(Y001)
            with branch(C1):
                out(Y002)
            out(Y003)

    mapping = TagMap(
        {
            X001: x[1],
            X002: x[2],
            X003: x[3],
            X004: x[4],
            C1: c[1],
            Y001: y[1],
            Y002: y[2],
            Y003: y[3],
        },
        include_system=False,
    )
    expected = (
        _row("R", ["X001", "T:X002", "T"], "out(Y001)"),
        _row("", ["", "T:X003", "T:C1"], "out(Y002)"),
        _row("", ["", "X004"], "out(Y003)"),
    )
    _assert_native_pattern(pattern_id=5, logic=logic, mapping=mapping, expected_rows=expected)


def test_native_pattern_6_mid_rung_or_with_nested_all_of():
    X001 = Bool("X001")
    X002 = Bool("X002")
    X003 = Bool("X003")
    C1 = Bool("C1")
    C2 = Bool("C2")
    C3 = Bool("C3")
    Y001 = Bool("Y001")

    with Program() as logic:
        with rung(X001, Or(X002, And(C1, C2, C3), X003)):
            out(Y001)

    mapping = TagMap(
        {X001: x[1], X002: x[2], X003: x[3], C1: c[1], C2: c[2], C3: c[3], Y001: y[1]},
        include_system=False,
    )
    expected = (
        _row("R", ["X001", "T:X002", "-", "-", "T"], "out(Y001)"),
        _blank_row("", ["", "T:C1", "C2", "C3", "|"]),
        _blank_row("", ["", "X003", "-", "-"]),
    )
    _assert_native_pattern(pattern_id=6, logic=logic, mapping=mapping, expected_rows=expected)


def test_native_pattern_7_or_with_two_branches():
    X001 = Bool("X001")
    X002 = Bool("X002")
    C1 = Bool("C1")
    C2 = Bool("C2")
    Y001 = Bool("Y001")
    Y002 = Bool("Y002")
    Y003 = Bool("Y003")

    with Program() as logic:
        with rung(Or(X001, X002)):
            out(Y001)
            with branch(C1):
                out(Y002)
            with branch(C2):
                out(Y003)

    mapping = TagMap(
        {X001: x[1], X002: x[2], C1: c[1], C2: c[2], Y001: y[1], Y002: y[2], Y003: y[3]},
        include_system=False,
    )
    expected = (
        _row("R", ["X001", "T"], "out(Y001)"),
        _row("", ["X002", "T:C1"], "out(Y002)"),
        _row("", ["", "C2"], "out(Y003)"),
    )
    _assert_native_pattern(pattern_id=7, logic=logic, mapping=mapping, expected_rows=expected)


def test_native_pattern_8_series_ors_plus_branch():
    X001 = Bool("X001")
    X002 = Bool("X002")
    X003 = Bool("X003")
    C1 = Bool("C1")
    C2 = Bool("C2")
    Y001 = Bool("Y001")
    Y002 = Bool("Y002")

    with Program() as logic:
        with rung(Or(X001, X002), Or(C1, C2)):
            out(Y001)
            with branch(X003):
                out(Y002)

    mapping = TagMap(
        {X001: x[1], X002: x[2], X003: x[3], C1: c[1], C2: c[2], Y001: y[1], Y002: y[2]},
        include_system=False,
    )
    expected = (
        _row("R", ["X001", "T:C1", "T"], "out(Y001)"),
        _row("", ["X002", "C2", "X003"], "out(Y002)"),
    )
    _assert_native_pattern(pattern_id=8, logic=logic, mapping=mapping, expected_rows=expected)


def test_calc_sum_expr_renders_colon_range():
    """SumExpr renders as SUM ( first : last ) with spaced colon syntax."""
    Enable = Bool("Enable")
    DH = Block("DH", TagType.WORD, 1, 10)
    Dest = Block("Dest", TagType.WORD, 1, 1)

    with Program() as logic:
        with rung(Enable):
            math(DH.select(1, 5).sum(), Dest[1])

    mapping = TagMap(
        {Enable: x[1], Dest[1]: dh[100], **{DH[i]: dh[i] for i in range(1, 11)}},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens == ["math(SUM ( DH1 : DH5 ),DH100,mode=hex)", "end()"]


def test_calc_sum_expr_hex_mode():
    """SumExpr on WORD block infers hex mode."""
    Enable = Bool("Enable")
    DH = Block("DH", TagType.WORD, 1, 10)
    Dest = Block("Dest", TagType.WORD, 1, 1)

    with Program() as logic:
        with rung(Enable):
            math(DH.select(1, 3).sum(), Dest[1])

    mapping = TagMap(
        {Enable: x[1], Dest[1]: dh[100], **{DH[i]: dh[i] for i in range(1, 11)}},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens == ["math(SUM ( DH1 : DH3 ),DH100,mode=hex)", "end()"]


def test_calc_sum_expr_decimal_mode():
    """SumExpr on INT block infers decimal mode."""
    Enable = Bool("Enable")
    DS = Block("DS", TagType.INT, 1, 10)
    Result = Int("Result")

    with Program() as logic:
        with rung(Enable):
            math(DS.select(1, 5).sum(), Result)

    mapping = TagMap(
        {Enable: x[1], Result: ds[100], **{DS[i]: ds[i] for i in range(1, 11)}},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens == ["math(SUM ( DS1 : DS5 ),DS100,mode=decimal)", "end()"]


@pytest.mark.parametrize(
    ("method", "click_name"),
    [("max", "MAX"), ("min", "MIN"), ("median", "MDN"), ("mean", "AVG")],
)
def test_calc_range_aggregate_renders_click_name(method, click_name):
    """Render max/min/median/mean like SUM, with CLICK's MAX/MIN/MDN/AVG names."""
    Enable = Bool("Enable")
    DS = Block("DS", TagType.INT, 1, 10)
    Result = Int("Result")

    with Program() as logic:
        with rung(Enable):
            math(getattr(DS.select(1, 5), method)(), Result)

    mapping = TagMap(
        {Enable: x[1], Result: ds[100], **{DS[i]: ds[i] for i in range(1, 11)}},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens == [f"math({click_name} ( DS1 : DS5 ),DS100,mode=decimal)", "end()"]


def test_calc_range_aggregate_hex_mode():
    """Keep MAX over a WORD range in hex mode. CLICK allows MAX/MIN/MDN/AVG in hex."""
    Enable = Bool("Enable")
    DH = Block("DH", TagType.WORD, 1, 10)
    Dest = Block("Dest", TagType.WORD, 1, 1)

    with Program() as logic:
        with rung(Enable):
            math(DH.select(1, 3).max(), Dest[1])

    mapping = TagMap(
        {Enable: x[1], Dest[1]: dh[100], **{DH[i]: dh[i] for i in range(1, 11)}},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens == ["math(MAX ( DH1 : DH3 ),DH100,mode=hex)", "end()"]


def test_calc_bool_range_sum_renders_plain_sum():
    """Render SUM over a bit bank as plain SUM. CLICK has no separate spelling."""
    Enable = Bool("Enable")
    Flags = Block("Flags", TagType.BOOL, 1, 8)
    Count = Int("Count")

    with Program() as logic:
        with rung(Enable):
            math(Flags.select(1, 8).sum(), Count)

    mapping = TagMap(
        {Enable: x[1], Count: ds[100], **{Flags[i]: c[i] for i in range(1, 9)}},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens == ["math(SUM ( C1 : C8 ),DS100,mode=decimal)", "end()"]


def test_calc_abs_renders_uppercase():
    """Render abs(x) as CLICK's ABS ( x ), with the spaces that CLICK's formula editor writes."""
    Enable = Bool("Enable")
    Delta = Int("Delta")
    Result = Int("Result")

    with Program() as logic:
        with rung(Enable):
            math(abs(Delta), Result)
            math(abs(Delta - 5) * 2, Result)

    mapping = TagMap({Enable: x[1], Delta: ds[50], Result: ds[100]}, include_system=False)
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens == [
        "math(ABS ( DS50 ),DS100,mode=decimal)",
        "math(ABS ( DS50 - 5 ) * 2,DS100,mode=decimal)",
        "end()",
    ]


def test_calc_randint_renders_rand():
    """Render randint(lo, hi) as CLICK's RAND ( lo , hi ). The hidden draw tag never shows."""
    Enable = Bool("Enable")
    Lo = Int("Lo")
    Hi = Int("Hi")
    Result = Int("Result")

    with Program() as logic:
        with rung(Enable):
            math(randint(1, 100), Result)
            math(randint(Lo, Hi) * 2, Result)

    mapping = TagMap({Enable: x[1], Lo: ds[1], Hi: ds[2], Result: ds[100]}, include_system=False)
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens == [
        "math(RAND ( 1 , 100 ),DS100,mode=decimal)",
        "math(RAND ( DS1 , DS2 ) * 2,DS100,mode=decimal)",
        "end()",
    ]


def test_calc_randint_of_words_is_hex():
    """Ignore the hidden draw tag as an operand, so RAND of WORD bounds into a WORD is hex."""
    Enable = Bool("Enable")
    Lo = Tag("Lo", TagType.WORD)
    Hi = Tag("Hi", TagType.WORD)
    Result = Tag("Result", TagType.WORD)

    with Program() as logic:
        with rung(Enable):
            math(randint(Lo, Hi), Result)

    mapping = TagMap(
        {Enable: x[1], Lo: dh[105], Hi: dh[106], Result: dh[205]}, include_system=False
    )
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens == ["math(RAND ( DH105 , DH106 ),DH205,mode=hex)", "end()"]


def test_calc_grouping_parens_render_spaced():
    """Space grouping parens like a call's. CLICK writes ( a + b ) and - ( a + b )."""
    Enable = Bool("Enable")
    A = Int("A")
    B = Int("B")
    Result = Int("Result")

    with Program() as logic:
        with rung(Enable):
            math(A * (B + 1), Result)
            math(-(A + 2), Result)

    mapping = TagMap({Enable: x[1], A: ds[1], B: ds[2], Result: ds[3]}, include_system=False)
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens == [
        "math(DS1 * ( DS2 + 1 ),DS3,mode=decimal)",
        "math(- ( DS1 + 2 ),DS3,mode=decimal)",
        "end()",
    ]


def test_calc_range_aggregate_composes_with_abs():
    Enable = Bool("Enable")
    DS = Block("DS", TagType.INT, 1, 10)
    Delta = Int("Delta")
    Result = Int("Result")

    with Program() as logic:
        with rung(Enable):
            math(DS.select(1, 5).max() + abs(Delta), Result)

    mapping = TagMap(
        {
            Enable: x[1],
            Delta: ds[50],
            Result: ds[100],
            **{DS[i]: ds[i] for i in range(1, 11)},
        },
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    tokens = [row[-1] for row in bundle.main_rows[1:] if row[-1] != ""]
    assert tokens == ["math(MAX ( DS1 : DS5 ) + ABS ( DS50 ),DS100,mode=decimal)", "end()"]


# ---- ExportSummary tests ----


def test_summary_has_no_rename_for_math():
    """Report no rename for math() or calc(), because math() is CLICK's Math by name."""
    Enable = Bool("Enable")
    A = Int("A")
    B = Int("B")
    Result = Int("Result")

    with Program() as logic:
        with rung(Enable):
            math(A + B, Result)

    mapping = TagMap(
        {Enable: x[1], A: ds[1], B: ds[2], Result: ds[3]},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    s = bundle.export_summary
    assert s.renames == ()
    assert s.added_end is True
    assert s.summary() == "Added:   end() on main"

    with pytest.warns(FutureWarning), Program() as old:
        with rung(Enable):
            calc(A + B, Result)
    assert pyrung_to_ladder(old, mapping).export_summary.renames == ()


def test_summary_has_no_renames_without_one():
    """Report no rename for a program with nothing that CLICK names differently."""
    Enable = Bool("Enable")
    Light = Bool("Light")

    with Program() as logic:
        with rung(Enable):
            out(Light)

    mapping = TagMap(
        {Enable: x[1], Light: y[1]},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    s = bundle.export_summary
    assert s.renames == ()
    assert s.summary() == "Added:   end() on main"


def test_summary_counts_forloop_next():
    """Summary reports correct count of next() additions."""
    Enable = Bool("Enable")
    Light = Bool("Light")

    with Program() as logic:
        with rung(Enable):
            with forloop(3):
                out(Light)
        with rung(Enable):
            with forloop(2):
                out(Light)

    mapping = TagMap(
        {Enable: x[1], Light: y[1]},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    s = bundle.export_summary
    assert s.added_next == 2
    assert s.renames == (("forloop", "for"),)
    assert (
        s.summary() == "Renamed: forloop -> for\nAdded:   next() closing 2 for-loops, end() on main"
    )


def test_summary_counts_subroutine_return():
    """Summary reports return() additions on subroutines."""
    Enable = Bool("Enable")
    Light = Bool("Light")

    with Program() as logic:
        with rung(Enable):
            call("MySub")
        with subroutine("MySub"):
            with rung(Enable):
                out(Light)

    mapping = TagMap(
        {Enable: x[1], Light: y[1]},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    s = bundle.export_summary
    assert s.added_return == 1
    assert s.summary() == "Added:   return() on 1 subroutine, end() on main"


def test_summary_return_not_counted_when_explicit():
    """Summary does not count return() when subroutine already ends with one."""
    Enable = Bool("Enable")
    Light = Bool("Light")

    with Program() as logic:
        with rung(Enable):
            call("MySub")
        with subroutine("MySub"):
            with rung(Enable):
                out(Light)
            with rung():
                return_early()

    mapping = TagMap(
        {Enable: x[1], Light: y[1]},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    s = bundle.export_summary
    assert s.added_return == 0


def test_conditional_return_at_end_still_gets_tail():
    """Add CLICK's unconditional RET to a subroutine that ends in a conditional return()."""
    Enable = Bool("Enable")
    Light = Bool("Light")

    with Program() as logic:
        with rung(Enable):
            call("MySub")
        with subroutine("MySub"):
            with rung(Enable):
                out(Light)
            with rung(Enable):
                return_early()

    mapping = TagMap({Enable: x[1], Light: y[1]}, include_system=False)
    bundle = pyrung_to_ladder(logic, mapping)
    assert bundle.export_summary.added_return == 1
    assert normalize_csv(dict(bundle.subroutine_rows)["MySub"])[-2:] == _literal_csv_rows(
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,return()
        R,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,return()
        """
    )


def test_summary_end_always_present():
    """Summary always reports end() on main."""
    Enable = Bool("Enable")
    Light = Bool("Light")

    with Program() as logic:
        with rung(Enable):
            out(Light)

    mapping = TagMap(
        {Enable: x[1], Light: y[1]},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    assert bundle.export_summary.added_end is True
    assert bundle.export_summary.summary() == "Added:   end() on main"


def test_summary_str_format():
    """Summary string format matches expected two-line layout."""
    Enable = Bool("Enable")
    A = Int("A")
    B = Int("B")
    Result = Int("Result")
    Coil = Bool("Coil")

    with Program() as logic:
        with rung(Enable):
            math(A + B, Result)
        with rung(Enable):
            with forloop(3):
                out(Coil)
        with rung(Enable):
            call("MySub")
        with subroutine("MySub"):
            with rung(Enable):
                out(Coil)

    mapping = TagMap(
        {Enable: x[1], A: ds[1], B: ds[2], Result: ds[3], Coil: c[1]},
        include_system=False,
    )
    bundle = pyrung_to_ladder(logic, mapping)
    assert str(bundle.export_summary) == (
        "Renamed: forloop -> for\n"
        "Added:   next() closing 1 for-loop, return() on 1 subroutine, end() on main"
    )


def test_send_rtu_target_token():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                send(
                    target=ModbusRtuTarget("vfd1", "/dev/ttyUSB0", device_id=5, com_port="slot0_1"),
                    remote_start="DS1",
                    source=DS1,
                    sending=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,send(target=ModbusRtuTarget(name="vfd1",com_port="slot0_1",device_id=5),remote_start="DS1",source=DS1,sending=C1,success=C2,error=C3,exception_response=DS2)
        """,
    )


def test_receive_rtu_target_token():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                receive(
                    target=ModbusRtuTarget("vfd1", "/dev/ttyUSB0", device_id=3, com_port="cpu2"),
                    remote_start="DS1",
                    dest=DS1,
                    receiving=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,receive(target=ModbusRtuTarget(name="vfd1",com_port="cpu2",device_id=3),remote_start="DS1",dest=DS1,receiving=C1,success=C2,error=C3,exception_response=DS2)
        """,
    )


def test_send_modbus_address_token():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                send(
                    target=ModbusTcpTarget("plc2", "192.168.1.2", device_id=1),
                    remote_start=ModbusAddress(0, RegisterType.HOLDING),
                    source=DS1,
                    sending=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,send(target=ModbusTcpTarget(name="plc2",ip="192.168.1.2",port=502,device_id=1),remote_start=ModbusAddress(address=400001),source=DS1,sending=C1,success=C2,error=C3,exception_response=DS2)
        """,
    )


def test_receive_modbus_address_token():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                receive(
                    target=ModbusTcpTarget("plc2", "192.168.1.2", device_id=1),
                    remote_start=ModbusAddress(0, RegisterType.HOLDING),
                    dest=DS1,
                    receiving=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,receive(target=ModbusTcpTarget(name="plc2",ip="192.168.1.2",port=502,device_id=1),remote_start=ModbusAddress(address=400001),dest=DS1,receiving=C1,success=C2,error=C3,exception_response=DS2)
        """,
    )


@pytest.mark.parametrize(
    ("target", "token"),
    [
        (
            'ModbusTcpTarget("plc2", "192.168.1.2", com_port="wlan")',
            'ModbusTcpTarget(name="plc2",ip="192.168.1.2",port=502,device_id=1,com_port="wlan")',
        ),
        (
            'ModbusTcpTarget("plc2", "192.168.1.2", com_port="ethernet")',
            'ModbusTcpTarget(name="plc2",ip="192.168.1.2",port=502,device_id=1)',
        ),
        (
            'ModbusTcpTarget("plc2", "192.168.1.2", device_id=DS2420)',
            'ModbusTcpTarget(name="plc2",ip="192.168.1.2",port=502,device_id=DS2420)',
        ),
        (
            'ModbusRtuTarget("vfd1", com_port="cpu3", device_id=DS7)',
            'ModbusRtuTarget(name="vfd1",com_port="cpu3",device_id=DS7)',
        ),
    ],
)
def test_click_v4_target_forms_export(target, token):
    """The WLAN port, CPU port 3 and a DS device ID export in laddercodec's forms."""
    _assert_export_main_rows(
        f"""
        with Program() as p:
            with rung(X1):
                send(target={target}, remote_start="DS1", source=DS1, sending=C1, success=C2,
                     error=C3, exception_response=DS2)
        """,
        f"""
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,send(target={token},remote_start="DS1",source=DS1,sending=C1,success=C2,error=C3,exception_response=DS2)
        """,
    )


@pytest.mark.parametrize("register", ["TD1", "SD50"])
def test_device_id_outside_ds_is_refused(register):
    """Refuse an Int tag on TD or SD as a device ID.

    CLICK's Slave ID box accepts a number or a DS address.
    """
    logic, mapping = build_program(
        f"""
        with Program() as p:
            with rung(X1):
                receive(target=ModbusTcpTarget("plc2", "192.168.1.2", device_id={register}),
                        remote_start="DS1", dest=DS1)
        """
    )
    with pytest.raises(LadderExportError, match="is not an address from DS1 to DS4500"):
        pyrung_to_ladder(logic, mapping)


@pytest.mark.parametrize("source", ["DS1", "DD1", "DH1", "5"])
def test_to_text_exponential_from_an_integer_is_refused(source):
    """The export refuses Exponential Numbering from a source that is not Real.

    CLICK offers Exponential Numbering only for a Real source.
    """
    logic, mapping = build_program(
        f"""
        with Program() as p:
            with rung(X1):
                copy({source}, TXT1, convert=to_text(exponential=True))
        """
    )
    with pytest.raises(
        LadderExportError,
        match="option-not-offered",
    ):
        pyrung_to_ladder(logic, mapping)
    with pytest.raises(
        LadderExportError,
        match=rf"needs a Real source, such as a DF or a Real constant\. The source here is {source}\.",
    ):
        pyrung_to_ladder(logic, mapping, validate=False)


@pytest.mark.parametrize(
    ("source", "rendered", "convert", "flag"),
    [
        ("DF1", "DF1", "to_text()", "exponential=0"),
        ("2.5", "2.5", "to_text()", "exponential=0"),
        ("df[DS1]", "DF[DS1]", "to_text()", "exponential=0"),
        ("2.5", "2.5", "to_text(exponential=True)", "exponential=1"),
        ("df[DS1]", "DF[DS1]", "to_text(exponential=True)", "exponential=1"),
        ("DS1", "DS1", "to_text()", "suppress_zero=1"),
        ("5", "5", "to_text()", "suppress_zero=1"),
    ],
)
def test_to_text_writes_the_flag_its_source_type_has(source, rendered, convert, flag):
    """Write only the exponential flag for a Real source, even a constant or a pointer."""
    _assert_export_main_rows(
        f"""
        with Program() as p:
            with rung(X1):
                copy({source}, TXT1, convert={convert})
        """,
        f"""
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,copy({rendered},TXT1,convert=to_text({flag},termination_code=none))
        """,
    )


def test_send_rtu_modbus_address_token():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                send(
                    target=ModbusRtuTarget("vfd1", com_port="slot1_2", device_id=2),
                    remote_start=ModbusAddress(100, RegisterType.HOLDING),
                    source=DS1,
                    sending=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,send(target=ModbusRtuTarget(name="vfd1",com_port="slot1_2",device_id=2),remote_start=ModbusAddress(address=400101),source=DS1,sending=C1,success=C2,error=C3,exception_response=DS2)
        """,
    )


def test_receive_rtu_modbus_address_token():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                receive(
                    target=ModbusRtuTarget("vfd1", com_port="slot1_2", device_id=2),
                    remote_start=ModbusAddress(100, RegisterType.HOLDING),
                    dest=DS1,
                    receiving=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,receive(target=ModbusRtuTarget(name="vfd1",com_port="slot1_2",device_id=2),remote_start=ModbusAddress(address=400101),dest=DS1,receiving=C1,success=C2,error=C3,exception_response=DS2)
        """,
    )


@pytest.mark.parametrize(
    ("remote_start", "dest", "csv_address"),
    [
        ('ModbusAddress("50eh")', "DS1", "address=50Eh,register_type=holding"),
        ('ModbusAddress("10h", RegisterType.COIL)', "C11", "address=10h,register_type=coil"),
        ("ModbusAddress(300005)", "DS1", "address=300005"),
        ("ModbusAddress(0x50E)", "DS1", "address=401295"),
        ("ModbusAddress(16, RegisterType.COIL)", "C11", "address=17"),
    ],
    ids=["hex", "hex-coil", "984", "raw", "raw-coil"],
)
def test_receive_modbus_address_keeps_its_notation(remote_start, dest, csv_address):
    """Export hex addresses as hex, and 984 and raw offsets as MODBUS 984."""
    _assert_export_main_rows(
        f"""
        with Program() as p:
            with rung(X1):
                receive(
                    target=ModbusTcpTarget("plc2", "192.168.1.2", device_id=1),
                    remote_start={remote_start},
                    dest={dest},
                    receiving=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS2,
                )
        """,
        f"""
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,receive(target=ModbusTcpTarget(name="plc2",ip="192.168.1.2",port=502,device_id=1),remote_start=ModbusAddress({csv_address}),dest={dest},receiving=C1,success=C2,error=C3,exception_response=DS2)
        """,
    )


def test_send_block_range_token():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                send(
                    target=ModbusTcpTarget("plc2", "192.168.1.2"),
                    remote_start="DS1",
                    source=DS1..DS3,
                    sending=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS4,
                )
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,send(target=ModbusTcpTarget(name="plc2",ip="192.168.1.2",port=502,device_id=1),remote_start="DS1",source=DS1..DS3,sending=C1,success=C2,error=C3,exception_response=DS4)
        """,
    )


def test_receive_block_range_token():
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                receive(
                    target=ModbusTcpTarget("plc2", "192.168.1.2"),
                    remote_start="DS1",
                    dest=DS1..DS3,
                    receiving=C1,
                    success=C2,
                    error=C3,
                    exception_response=DS4,
                )
        """,
        """
        R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,receive(target=ModbusTcpTarget(name="plc2",ip="192.168.1.2",port=502,device_id=1),remote_start="DS1",dest=DS1..DS3,receiving=C1,success=C2,error=C3,exception_response=DS4)
        """,
    )


def test_or_before_two_copies_puts_the_second_copy_below_both_rows_of_the_first():
    """A Copy box is two rows tall on a CLICK. The second Copy starts on the row below it.

    CLICK's editor draws this rung the same way.
    """
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(Or(rise(C1), fall(C2))):
                copy(DS1, DS2)
                copy(DS3, DS4)
                call("sub")

            with subroutine("sub"):
                with rung():
                    out(C3)
        """,
        """
        R,rise(C1),T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,"copy(DS1,DS2)"
        ,fall(C2),|,,,,,,,,,,,,,,,,,,,,,,,,,,,,,,
        ,,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,"copy(DS3,DS4)"
        ,,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,"call(""sub"")"
        """,
    )


# --- Nested branch export ---


def test_nested_branch_export_pushes_later_siblings_down():
    """Nested branches keep source order and push later siblings below the nested block."""
    _assert_export_main_rows(
        """
        with Program() as p:
            with rung(X1):
                with branch(X2):
                    out(Y1)
                    with branch(X3):
                        out(Y2)
                with branch(X4):
                    out(Y3)
        """,
        """
        R,X001,T:X002,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
        ,,|,X003,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
        ,,X004,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y003)
        """,
    )


def test_branch_rendered_height_over_32_rows_raises_clear_error():
    A = Bool("A")
    conditions = [Bool(f"C{i}") for i in range(1, 33)]
    outputs = [Bool(f"O{i}") for i in range(1, 34)]

    with Program(strict=False) as logic:
        with rung(A):
            out(outputs[0])
            for condition, out_tag in zip(conditions, outputs[1:], strict=True):
                with branch(condition):
                    out(out_tag)

    mapping: dict[Tag | Block, Tag | BlockRange] = {A: x[1]}
    for idx, condition in enumerate(conditions, start=1):
        mapping[condition] = c[idx]
    for idx, out_tag in enumerate(outputs, start=100):
        mapping[out_tag] = c[idx]

    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, TagMap(mapping, include_system=False))

    issue = exc_info.value.issues[0]
    assert issue["path"] == "main.rung[1]"
    assert re.fullmatch(
        r"This rung draws \d+ rows, and CLICK allows 32\. Split it into smaller rungs\.",
        str(issue["message"]),
    )
    assert isinstance(issue["source_file"], str)
    assert Path(issue["source_file"]).samefile(__file__)
    assert isinstance(issue["source_line"], int)


def test_a_rung_with_no_output_over_32_rows_is_refused():
    contacts = [c[i] for i in range(1, 34)]
    with Program() as logic:
        with rung(Or(*contacts)):
            pass
    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, TagMap(include_system=False))
    assert exc_info.value.issues[0]["message"] == (
        "This rung draws 33 rows, and CLICK allows 32. Split it into smaller rungs."
    )


def test_a_loop_of_31_coils_exports_as_33_rungs():
    # The For, each coil of the body and the Next are CLICK rungs of their own, so the
    # 32-row limit applies to each of them alone.
    with Program(strict=False) as logic:
        with rung(x[1]):
            with forloop(2):
                for index in range(1, 32):
                    out(c[index])
    rows = pyrung_to_ladder(logic, TagMap(include_system=False)).main_rows[1:]
    assert [row[-1] for row in rows[1:-2]] == [f"out(C{i})" for i in range(1, 32)]
    assert all(row[0] == "R" for row in rows)


def test_33_coils_on_the_rail_export_as_33_rungs():
    # Each coil that hangs straight from the rail is a CLICK rung of its own, so the
    # 32-row limit applies to each coil alone.
    with Program(strict=False) as logic:
        with rung():
            for index in range(1, 34):
                out(c[index])
    rows = pyrung_to_ladder(logic, TagMap(include_system=False)).main_rows[1:]
    assert [row[-1] for row in rows] == [*(f"out(C{i})" for i in range(1, 34)), "end()"]
    assert all(row[0] == "R" for row in rows)


def test_17_copies_under_one_contact_are_refused_as_34_rows():
    # A Copy box is two rows tall on a CLICK.
    with Program(strict=False) as logic:
        with rung(x[1]):
            for index in range(1, 18):
                copy(ds[index], ds[100 + index])
    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, TagMap(include_system=False))
    assert exc_info.value.issues[0]["message"] == (
        "This rung draws 34 rows, and CLICK allows 32. Split it into smaller rungs."
    )


def _line_of(marker: str) -> int:
    """Return the line of this file that holds *marker*."""
    lines = Path(__file__).read_text(encoding="utf-8").splitlines()
    return next(number for number, line in enumerate(lines, start=1) if line.endswith(marker))


def _wide_branch_on_the_rail() -> None:
    with rung():
        out(c[1])
        with branch(*(c[100 + k] for k in range(32))):  # wide branch on the rail
            out(c[2])


def _tall_branch_on_the_rail() -> None:
    with rung():
        out(c[1])
        with branch(c[100]):  # tall branch on the rail
            for index in range(1, 18):
                copy(ds[index], ds[100 + index])


@pytest.mark.parametrize(
    ("build", "marker", "message"),
    [
        (_wide_branch_on_the_rail, "# wide branch on the rail", "This rung is wider"),
        (_tall_branch_on_the_rail, "# tall branch on the rail", "This rung draws 34 rows"),
    ],
    ids=["too-wide", "too-tall"],
)
def test_a_branch_on_the_rail_that_click_cannot_hold_names_its_with_branch_line(
    build, marker, message
):
    # The export draws each branch on the rail as a CLICK rung of its own.
    with Program(strict=False) as logic:
        build()
    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, TagMap(include_system=False))
    issue = exc_info.value.issues[0]
    assert str(issue["message"]).startswith(message)
    assert Path(str(issue["source_file"])).samefile(__file__)
    assert issue["source_line"] == _line_of(marker)


def test_a_pin_whose_or_joins_past_ae_names_the_pin_line():
    # 30 contacts fill A to AD and the Or fills AE. Only the wire that joins the Or's legs
    # falls past AE, so the error names the contact in AE.
    contacts = [c[101 + k] for k in range(30)]
    with Program(strict=False) as logic:
        with rung(x[1]):
            on_delay(Tmr, 100).reset(And(*contacts, Or(c[40], c[41])))  # pin past AE
    # The Timer is not mapped, so only an export without the checks reaches the layout.
    with pytest.raises(LadderExportError) as exc_info:
        pyrung_to_ladder(logic, TagMap(include_system=False), validate=False)
    issue = exc_info.value.issues[0]
    assert str(issue["message"]).startswith("This rung is wider")
    assert str(issue["path"]).endswith(".pin[reset].condition")
    assert Path(str(issue["source_file"])).samefile(__file__)
    assert issue["source_line"] == _line_of("# pin past AE")


# ---------------------------------------------------------------------------
# continued() export tests
# ---------------------------------------------------------------------------


class TestContinuedExport:
    """Each continued rung exports as a CLICK rung of its own, as CLICK's syntax check draws it."""

    def test_continued_rung_is_its_own_click_rung(self):
        _assert_export_main_rows(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                with rung(X2).continued():
                    out(Y2)
            """,
            """
            R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
            R,X002,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
            """,
        )

    def test_continued_after_branch(self):
        """Continuation after a rung with branches."""
        _assert_export_main_rows(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                    with branch(X3):
                        out(Y2)
                with rung(X2).continued():
                    out(Y3)
            """,
            """
            R,X001,T,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
            ,,X003,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
            R,X002,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y003)
            """,
        )

    def test_continued_with_own_conditions(self):
        """Continued rung with its own conditions exports correctly."""
        _assert_export_main_rows(
            """
            with Program() as p:
                with rung(X1):
                    out(Y1)
                with rung(X2, C1).continued():
                    out(Y2)
            """,
            """
            R,X001,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y001)
            R,X002,C1,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,-,out(Y002)
            """,
        )


# ---------------------------------------------------------------------------
# index=True export tests
# ---------------------------------------------------------------------------


def _markers(bundle_rows: tuple[tuple[str, ...], ...]) -> list[str]:
    """Extract marker column from all data rows (skip header)."""
    return [row[0] for row in bundle_rows[1:]]


class TestIndexedMarkers:
    """Rung markers are numbered R1, R2, ... when index=True."""

    def test_index_false_default_bare_R(self):
        A = Bool("A")
        B = Bool("B")
        with Program() as logic:
            with rung(A):
                out(B)
        mapping = TagMap({A: x[1], B: y[1]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        markers = _markers(bundle.main_rows)
        assert all(m in ("R", "") for m in markers)

    def test_index_true_sequential(self):
        A = Bool("A")
        B = Bool("B")
        C = Bool("C")
        with Program() as logic:
            with rung(A):
                out(B)
            with rung(A):
                out(C)
        mapping = TagMap({A: x[1], B: y[1], C: y[2]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping, index=True)
        markers = _markers(bundle.main_rows)
        assert markers[0] == "R1"
        assert markers[1] == "R2"
        assert markers[2] == "R3"  # end()

    def test_index_true_numbers_a_continued_rung(self):
        A = Bool("A")
        B = Bool("B")
        C = Bool("C")
        with Program() as logic:
            with rung(A):
                out(B)
            with rung(A).continued():
                out(C)
        mapping = TagMap({A: x[1], B: y[1], C: y[2]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping, index=True)
        markers = _markers(bundle.main_rows)
        assert markers[0] == "R1"
        assert markers[1] == "R2"  # continued
        assert markers[2] == "R3"  # end()

    def test_index_true_forloop_sequential(self):
        A = Bool("A")
        B = Bool("B")
        with Program() as logic:
            with rung(A):
                with forloop(3):
                    out(B)
        mapping = TagMap({A: x[1], B: y[1]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping, index=True)
        markers = _markers(bundle.main_rows)
        assert markers[0] == "R1"  # for()
        assert markers[1] == "R2"  # out()
        assert markers[2] == "R3"  # next()
        assert markers[3] == "R4"  # end()

    def test_index_true_restarts_per_subroutine(self):
        A = Bool("A")
        B = Bool("B")
        with Program() as logic:
            with rung(A):
                out(B)
            with rung(A):
                call("Sub1")
            with subroutine("Sub1"):
                with rung(A):
                    out(B)
                with rung(A):
                    out(B)
        mapping = TagMap({A: x[1], B: y[1]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping, index=True)

        main_markers = _markers(bundle.main_rows)
        assert main_markers[0] == "R1"
        assert main_markers[1] == "R2"  # call
        assert main_markers[2] == "R3"  # end()

        sub_name, sub_rows = bundle.subroutine_rows[0]
        sub_markers = _markers(sub_rows)
        assert sub_markers[0] == "R1"  # restarts at 1
        assert sub_markers[1] == "R2"
        assert sub_markers[2] == "R3"  # return()


# --- A fill() of one register exports as a Copy ---------------------------------------
#
# CLICK's Fill dialog needs a range of at least two registers (checked on the editor,
# 2026-11-07), so a one-register Fill is pasted as the Single Copy of the same value.


def _single_fill_tokens(body, *, allow: tuple[str, ...] = ()) -> list[str]:
    with Program(strict=False) as logic:
        with rung(x[1]):
            body()
    bundle = pyrung_to_ladder(logic, TagMap(), allow=allow)
    return [row[-1] for row in bundle.main_rows[1:] if row[-1] not in ("", "end()")]


def test_one_register_fill_exports_the_full_row_of_a_single_copy():
    with Program(strict=False) as logic:
        with rung(x[1]):
            fill(7, ds.select(5, 5), oneshot=True)
    rows = pyrung_to_ladder(logic, TagMap()).main_rows
    expected = _literal_csv_rows(
        "R,X001," + ",".join(["-"] * 30) + ',"copy(7,DS5,oneshot=1)"\n'
        "R," + ",".join(["-"] * 31) + ",end()"
    )
    assert normalize_csv(rows) == expected


def test_two_register_fill_is_still_a_fill():
    assert _single_fill_tokens(lambda: fill(7, ds.select(5, 6), oneshot=True)) == [
        "fill(7,DS5..DS6,oneshot=1)"
    ]


@pytest.mark.parametrize(
    ("build", "token"),
    [
        (lambda: fill(7, ds.select(5, 5)), "copy(7,DS5)"),
        (lambda: fill(ds[1], ds.select(5, 5)), "copy(DS1,DS5)"),
        (lambda: fill(2.5, df.select(3, 3)), "copy(2.5,DF3)"),
        (lambda: fill(10, dh.select(7, 7)), "copy(Ah,DH7)"),
        (lambda: fill("A", txt.select(5, 5)), 'copy("A",TXT5)'),
        (lambda: fill("", txt.select(5, 5)), "copy($00,TXT5)"),
        (lambda: fill("\x00", txt.select(5, 5)), "copy($00,TXT5)"),
        (lambda: fill(txt[1], txt.select(5, 5)), "copy(TXT1,TXT5)"),
    ],
)
def test_one_register_fill_exports_a_copy_of_the_same_value(build, token):
    assert _single_fill_tokens(build) == [token]


def test_one_register_fill_into_text_from_a_number_register_is_refused_at_build():
    # CLICK's Fill accepts no number register into TXT, though its Copy does.
    with pytest.raises(ValueError, match=r"^fill\(\) got the Int tag DS1 as the value"):
        _single_fill_tokens(lambda: fill(ds[1], txt.select(5, 5)))


def test_one_register_fill_keeps_the_checks_of_a_copy():
    with pytest.raises(LadderExportError, match="constant-into-bit") as exc_info:
        _single_fill_tokens(lambda: fill(1, c.select(1, 1)))
    assert "|  fill(1, C1..C1)" in str(exc_info.value)
    with pytest.raises(LadderExportError, match="CLK_EXPR_ONLY_IN_MATH"):
        _single_fill_tokens(lambda: fill(ds[1] + 1, ds.select(5, 5)))


def test_one_register_fill_refuses_text_that_a_copy_would_convert():
    with pytest.raises(LadderExportError, match="Copy between text and a number converts"):
        _single_fill_tokens(lambda: fill(5, txt.select(5, 5)))
    with pytest.raises(TypeError, match=r"fill\(\) cannot write a TXT into a number register"):
        _single_fill_tokens(lambda: fill(txt[1], ds.select(5, 5)))


def test_one_register_fill_refuses_several_characters():
    # laddercodec's Fill takes one character, and so does the build.
    with pytest.raises(ValueError, match="writes one character into every Char tag"):
        _single_fill_tokens(lambda: fill("AB", txt.select(5, 5)))


def test_pointer_range_fill_is_still_refused():
    # Its length is unknown at export, so the export never turns it into a Copy.
    ptr = Int("Ptr")
    with pytest.raises(LadderExportError, match="CLK_INDIRECT_BLOCK_RANGE_NOT_ALLOWED"):
        with Program(strict=False) as logic:
            with rung(x[1]):
                fill(1, ds.select(ptr, ptr))
        pyrung_to_ladder(logic, TagMap({ptr: ds[1]}, include_system=False))


@pytest.mark.parametrize("value", [7, 40000, -40000])
def test_one_register_fill_and_its_copy_store_alike(value):
    from pyrung import PLC

    def run(build):
        with Program(strict=False) as logic:
            with rung():
                build()
        runner = PLC(logic)
        runner.step()
        return runner.current_state.tags

    filled = run(lambda: fill(value, ds.select(5, 5)))
    copied = run(lambda: copy(value, ds[5]))
    assert filled["DS5"] == copied["DS5"]
    assert filled.get("SC43") == copied.get("SC43")


def test_one_register_fill_costs_what_the_copy_costs():
    from pyrung.click.ladder.steps import estimate_steps

    def total(build):
        with Program(strict=False) as logic:
            with rung(x[1]):
                build()
        return estimate_steps(pyrung_to_ladder(logic, TagMap())).total

    assert total(lambda: fill(7, ds.select(5, 5))) == total(lambda: copy(7, ds[5]))
