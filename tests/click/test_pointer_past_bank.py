"""Test CLK_PTR_PAST_BANK, which flags a pointer whose known values can run past its bank.

A CLICK writes into the memory past the bank, and pyrung drops the write, so the finding
warns. The check never reports a pointer with no known bound.
"""

from __future__ import annotations

import warnings

import pytest

from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder
from pyrung.click.validation import CLK_PTR_PAST_BANK, validate_click_program
from pyrung.core import Block, Int, Program, TagType, forloop, rung
from pyrung.core.program import blockcopy, copy, math

_blocks = ClickBlocks()
ds, dd, c = _blocks.ds, _blocks.dd, _blocks.c


def _found(prog, mapping, mode="warn"):
    report = validate_click_program(prog, mapping, mode=mode)
    return [
        f for f in (*report.errors, *report.warnings, *report.hints) if f.code == CLK_PTR_PAST_BANK
    ]


def _copy_through(pointer, bank=dd):
    out = Int("Out")
    with Program(strict=False) as prog:
        with rung():
            copy(bank[pointer], out)
    return prog, TagMap({pointer: ds[1], out: ds[2]}, include_system=False)


_AT = "at main.rung[1].instruction[0](CopyInstruction).instruction.source"


def test_choices_inside_the_bank_are_no_finding():
    ptr = Int("Ptr", choices={1: "v1", 500: "v500", 1000: "v1000"})
    assert _found(*_copy_through(ptr)) == []


def test_choices_past_the_bank_warn():
    ptr = Int("Ptr", choices={0: "v0", 5: "v5", 1001: "v1001", 1531: "v1531"})
    (finding,) = _found(*_copy_through(ptr))
    assert finding.severity == "warning"
    assert finding.message == (
        f"DD[Ptr] {_AT} can reach DD1001. DD ends at DD1000. pyrung reads 0 there."
    )
    assert finding.message.isascii() and finding.suggestion.isascii()


def test_a_copy_write_through_a_dd_pointer_says_what_a_click_does():
    ptr = Int("Ptr", choices={1: "v1", 1531: "v1531"})
    src = Int("Src")
    with Program(strict=False) as prog:
        with rung():
            copy(src, dd[ptr])
    mapping = TagMap({ptr: ds[1], src: ds[2]}, include_system=False)
    (finding,) = _found(prog, mapping)
    assert finding.message == (
        "DD[Ptr] at main.rung[1].instruction[0](CopyInstruction).instruction.dest can "
        "reach DD1531. DD ends at DD1000. A CLICK Copy writes there and raises no flag. "
        "pyrung drops the write."
    )


def test_min_and_max_past_the_bank_warn():
    ptr = Int("Ptr", min=1, max=1010)
    (finding,) = _found(*_copy_through(ptr))
    assert "can reach DD1001" in finding.message


def test_a_pointer_with_no_known_bound_is_no_finding():
    assert _found(*_copy_through(Int("Ptr"))) == []


def test_a_pointer_bounded_by_the_copies_that_write_it_warns():
    ptr = Int("Ptr")
    out = Int("Out")
    go = Int("Go")
    with Program(strict=False) as prog:
        with rung(go == 1):
            copy(5, ptr)
        with rung(go == 2):
            copy(1200, ptr)
        with rung():
            copy(dd[ptr], out)
    mapping = TagMap({ptr: ds[1], out: ds[2], go: ds[3]}, include_system=False)
    (finding,) = _found(prog, mapping)
    assert "can reach DD1200" in finding.message


def test_a_pointer_bounded_inside_the_bank_by_its_writers_is_no_finding():
    ptr = Int("Ptr")
    out = Int("Out")
    with Program(strict=False) as prog:
        with rung():
            copy(900, ptr)
            copy(dd[ptr], out)
    mapping = TagMap({ptr: ds[1], out: ds[2]}, include_system=False)
    assert _found(prog, mapping) == []


@pytest.mark.parametrize(("picked", "found"), [(0, True), (1, False)])
def test_a_power_on_value_counts_when_the_copy_skips_its_write(picked, found):
    # With Pick at 0, copy(Table[Pick], Ptr) reads below the table and writes nothing. Ptr
    # then keeps its power-on 1200.
    table = Block("Table", TagType.INT, 1, 2)
    pick = Int("Pick")
    ptr = Int("Ptr", default=1200)
    out = Int("Out")
    with Program(strict=False) as prog:
        with rung():
            copy(10, table[1])
            copy(20, table[2])
            copy(picked, pick)
            copy(table[pick], ptr)
        with rung():
            copy(dd[ptr], out)
    mapping = TagMap(
        [table.map_to(ds.select(11, 12)), pick.map_to(ds[1]), ptr.map_to(ds[2]), out.map_to(ds[3])],
        include_system=False,
    )
    assert ["can reach DD1200" in f.message for f in _found(prog, mapping)] == [True] * found


def test_a_pointer_from_a_loop_index_is_no_finding():
    # Both loops write Ptr and the same index tag. The first reads DS through Ptr, and the
    # second reads DD.
    ptr = Int("Ptr")
    out = Int("Out")
    with Program(strict=False) as prog:
        with rung():
            with forloop(4000) as loop:
                math(loop.idx + 1, ptr)
                copy(ds[ptr], out)
        with rung():
            with forloop(10) as loop:
                math(loop.idx + 1, ptr)
                copy(dd[ptr], out)
    mapping = TagMap({ptr: ds[4101], out: ds[4102]}, include_system=False)
    assert _found(prog, mapping) == []


def test_a_mapped_block_range_counts_in_hardware_addresses():
    table = Block("Table", TagType.INT, 1, 100)
    out = Block("Out", TagType.INT, 1, 200)

    def report(end):
        with Program(strict=False) as prog:
            with rung():
                blockcopy(table.select(1, end), out.select(1, 150))
        mapping = TagMap(
            [
                table.map_to(ds.select(4401, 4500)),
                out.map_to(ds.select(11, 210)),
                end.map_to(ds[1]),
            ],
            include_system=False,
        )
        return _found(prog, mapping)

    assert report(Int("End", choices={1: "a", 100: "b"})) == []
    (finding,) = report(Int("End", choices={1: "a", 150: "b"}))
    assert "The indirect range on Table" in finding.message
    assert "ends at DS4550. DS ends at DS4500." in finding.message


def test_an_offset_block_pointer_gets_only_the_offset_finding():
    from pyrung.click.validation import CLK_PTR_BLOCK_OFFSET

    table = Block("Table", TagType.INT, 1, 100)
    ptr = Int("Ptr", choices={1: "a", 150: "b"})
    out = Int("Out")
    with Program(strict=False) as prog:
        with rung():
            copy(table[ptr], out)
    mapping = TagMap(
        [table.map_to(ds.select(4401, 4500)), ptr.map_to(ds[1]), out.map_to(ds[2])],
        include_system=False,
    )
    assert _found(prog, mapping) == []
    report = validate_click_program(prog, mapping, mode="strict")
    assert [f.code for f in report.errors] == [CLK_PTR_BLOCK_OFFSET]


def test_a_range_whose_end_passes_the_bank_warns_though_its_start_does_not():
    start = Int("Start", choices={1: "v1", 10: "v10"})
    end = Int("End", choices={20: "v20", 1005: "v1005"})
    dest = Block("Dest", TagType.INT, 1, 2000)
    with Program(strict=False) as prog:
        with rung():
            blockcopy(dd.select(1, 5), dest.select(1, 5))
            blockcopy(dd.select(start, end), dest.select(1, 1000))
    mapping = TagMap({start: ds[1], end: ds[2], dest: ds.select(2001, 4000)}, include_system=False)
    found = _found(prog, mapping)
    assert [f.message for f in found if "indirect range" in f.message] == [
        "The indirect range on DD at "
        "main.rung[1].instruction[1](BlockCopyInstruction).instruction.source "
        "ends at DD1005. DD ends at DD1000. pyrung reads 0 there."
    ]


def test_a_range_that_stays_inside_the_bank_is_no_finding():
    start = Int("Start", choices={1: "v1", 10: "v10"})
    end = Int("End", choices={20: "v20", 1000: "v1000"})
    dest = Block("Dest", TagType.INT, 1, 2000)
    with Program(strict=False) as prog:
        with rung():
            blockcopy(dd.select(start, end), dest.select(1, 1000))
    mapping = TagMap({start: ds[1], end: ds[2], dest: ds.select(2001, 4000)}, include_system=False)
    assert _found(prog, mapping) == []


def test_strict_mode_reports_an_error_but_export_only_warns():
    ptr = Int("Ptr", choices={1: "v1", 1531: "v1531"})
    prog, mapping = _copy_through(ptr)
    assert [f.severity for f in _found(prog, mapping, mode="strict")] == ["error"]
    with pytest.warns(UserWarning, match=CLK_PTR_PAST_BANK):
        pyrung_to_ladder(prog, mapping)


def test_export_of_a_pointer_inside_the_bank_does_not_warn():
    prog, mapping = _copy_through(Int("Ptr", choices={1: "v1", 1000: "v1000"}))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        pyrung_to_ladder(prog, mapping)


def test_a_pointer_read_in_a_rung_condition_warns():
    ptr = Int("Ptr", choices={1: "v1", 1500: "v1500"})
    out = Int("Out")
    with Program(strict=False) as prog:
        with rung(dd[ptr] > 0):
            copy(1, out)
    mapping = TagMap({ptr: ds[1], out: ds[2]}, include_system=False)
    (finding,) = _found(prog, mapping)
    assert finding.message == (
        "DD[Ptr] at main.rung[1].condition can reach DD1500. DD ends at DD1000. "
        "pyrung reads 0 there."
    )


def test_a_pointer_read_in_a_for_body_branch_names_the_branch():
    from pyrung.core import Bool, forloop
    from pyrung.core.program import branch

    ptr = Int("Ptr", choices={1: "v1", 1500: "v1500"})
    out = Int("Out")
    gate = Bool("Gate")
    with Program(strict=False) as prog:
        with rung():
            with forloop(2):
                with rung(gate):
                    with branch(dd[ptr] > 0):
                        copy(1, out)
    mapping = TagMap({ptr: ds[1], out: ds[2], gate: c[1]}, include_system=False)
    (finding,) = _found(prog, mapping)
    assert "at main.rung[1].body_rung[0].branch[0].condition can reach" in finding.message


def test_a_for_loop_index_with_a_constant_count_is_bounded_by_the_count():
    from pyrung.core import forloop

    out = Int("Out")

    def report(count):
        with Program(strict=False) as prog:
            with rung():
                with forloop(count) as loop:
                    copy(dd[loop.idx], out)
        return _found(prog, TagMap({out: ds[2]}, include_system=False))

    assert report(1000) == []
    (finding,) = report(1100)
    assert "can reach DD1001" in finding.message
    # The index's values stop at 65535, so the largest count does not build 2 ** 31 of them.
    (finding,) = report(2**31 - 1)
    assert "can reach DD1001" in finding.message


def test_a_program_with_no_pointer_builds_no_value_sets(monkeypatch):
    from pyrung.click.validation import pointer_range

    def refuse(self):
        raise AssertionError("value sets built")

    monkeypatch.setattr(pointer_range._PointerBounds, "_build", refuse)
    out = Int("Out")
    with Program(strict=False) as prog:
        with rung():
            copy(ds[1], out)
    assert _found(prog, TagMap({out: ds[2]}, include_system=False)) == []


def test_the_docs_example_with_a_lone_max_warns():
    ptr = Int("Ptr", max=1010)
    (finding,) = _found(*_copy_through(ptr))
    assert "can reach DD1010" in finding.message


def test_a_lone_min_is_no_finding():
    assert _found(*_copy_through(Int("Ptr", min=1))) == []


def test_a_range_wider_than_the_value_cap_still_reports_its_end():
    start = Int("Start", choices={1: "v1"})
    end = Int("End", choices={20: "v20", 4200: "v4200"})
    dest = Block("Dest", TagType.INT, 1, 2000)
    with Program(strict=False) as prog:
        with rung():
            blockcopy(dd.select(start, end), dest.select(1, 1000))
    mapping = TagMap({start: ds[1], end: ds[2], dest: ds.select(2001, 4000)}, include_system=False)
    (finding,) = _found(prog, mapping)
    assert "ends at DD4200" in finding.message


def test_a_pointer_write_into_its_bank_keeps_the_declared_range():
    # copy(0, DS[At]) may store into Ptr's slot DS1. Ptr then holds its declared 1..1010
    # plus the 0 that the write stores, so it still reaches past DD1000.
    ptr = Int("Ptr", min=1, max=1010)
    at = Int("At", external=True)
    out = Int("Out")
    with Program(strict=False) as prog:
        with rung():
            copy(dd[ptr], out)
        with rung():
            copy(0, ds[at])
    mapping = TagMap({ptr: ds[1], out: ds[2], at: ds[3]}, include_system=False)
    (finding,) = _found(prog, mapping)
    assert finding.message == (
        f"DD[Ptr] {_AT} can reach DD1001. DD ends at DD1000. pyrung reads 0 there."
    )
