"""Test CLK_PTR_PAST_BANK, which flags a pointer whose known values can run past its bank.

A CLICK writes into the memory past the bank, and pyrung drops the write, so the finding
warns. The check never reports a pointer with no known bound.
"""

from __future__ import annotations

import warnings

import pytest

from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder
from pyrung.click.validation import CLK_PTR_PAST_BANK, validate_click_program
from pyrung.core import Block, Bool, Int, Program, TagType, forloop, rung
from pyrung.core.program import blockcopy, branch, call, copy, fill, math, subroutine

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
    out = Int("Out")

    def report(count, *after):
        with Program(strict=False) as prog:
            with rung():
                with forloop(count) as loop:
                    copy(dd[loop.idx], out)
            for shorter in after:
                with rung():
                    with forloop(shorter):
                        copy(1, out)
        return _found(prog, TagMap({out: ds[2]}, include_system=False))

    assert report(1000) == []
    (finding,) = report(1100)
    assert "can reach DD1001" in finding.message
    # Another loop after it writes the same index tag.
    assert "can reach DD1001" in report(1100, 3)[0].message
    assert report(1000, 4000) == []
    # The index's values stop at 65535, so the largest count does not build 2 ** 31 of them.
    (finding,) = report(2**31 - 1)
    assert "can reach DD1001" in finding.message


_OUT = Int("Out")
_PTR = Int("Ptr")
_COUNT = Int("Count")
_GATE = Bool("Gate")


def _loop(count, body):
    """Return a rung that runs *body* in a loop."""

    def build():
        with rung():
            with forloop(count) as loop:
                body(loop)

    return build


def _nested(outer, inner, body):
    def build():
        with rung():
            with forloop(outer) as row:
                with forloop(inner) as col:
                    body(row, col)

    return build


def _read_dd(loop):
    copy(dd[loop.idx + 1], _OUT)


def _read_ds(loop):
    copy(ds[loop.idx + 1], _OUT)


def _contact(loop):
    with rung(dd[loop.idx + 1] > 0):
        copy(1, _OUT)


def _branch_contact(loop):
    with rung(_GATE):
        with branch(dd[loop.idx + 1] > 0):
            copy(1, _OUT)


def _read_then_loop(loop):
    _read_dd(loop)
    with forloop(4000) as inner:
        _read_ds(inner)


def _loop_then_read(loop):
    with forloop(4000) as inner:
        _read_ds(inner)
    _read_dd(loop)


def _read_then_call(loop):
    _read_dd(loop)
    call("Sub")


def _call_then_read(loop):
    call("Sub")
    _read_dd(loop)


def _write_the_index_then_read(loop):
    copy(5, loop.idx)
    _read_dd(loop)


def _through_a_pointer(bank):
    def body(loop):
        math(loop.idx + 1, _PTR)
        copy(bank[_PTR], _OUT)

    return body


def _grid(row, col):
    copy(ds[row.idx * 100 + col.idx + 1], _OUT)


#: Each row is a rung, and the address that a finding names or None for a correct rung.
_LOOPS = {
    "a read": (_loop(10, _read_dd), None),
    "a read past the bank": (_loop(1100, _read_dd), "DD1001"),
    "a write": (_loop(10, lambda loop: copy(0, dd[loop.idx + 1])), None),
    "a write past the bank": (_loop(1100, lambda loop: copy(0, dd[loop.idx + 1])), "DD1001"),
    "a loop longer than the value cap": (_loop(4500, _read_ds), None),
    "a loop longer than the value cap, past the bank": (_loop(4501, _read_ds), "DS4501"),
    "a range": (_loop(100, lambda n: fill(0, dd.select(n.idx * 10 + 1, n.idx * 10 + 10))), None),
    "a range past the bank": (
        _loop(101, lambda n: fill(0, dd.select(n.idx * 10 + 1, n.idx * 10 + 10))),
        "DD1010",
    ),
    "a range longer than the value cap, past the bank": (
        _loop(4600, lambda n: fill(0, ds.select(n.idx + 1, n.idx + 2))),
        "DS4601",
    ),
    "a contact": (_loop(10, _contact), None),
    "a contact past the bank": (_loop(1100, _contact), "DD1001"),
    "a branch contact": (_loop(10, _branch_contact), None),
    "a branch contact past the bank": (_loop(1100, _branch_contact), "DD1001"),
    "an inner index": (_nested(4000, 10, lambda _row, col: _read_dd(col)), None),
    "an inner index past the bank": (_nested(2, 1100, lambda _row, col: _read_dd(col)), "DD1001"),
    "an outer index in the inner loop": (_nested(10, 4000, lambda row, _col: _read_dd(row)), None),
    "an outer index in the inner loop, past the bank": (
        _nested(1100, 2, lambda row, _col: _read_dd(row)),
        "DD1001",
    ),
    "both indexes": (_nested(45, 100, _grid), None),
    "both indexes past the bank": (_nested(46, 100, _grid), "DS4501"),
    "a read above a nested loop": (_loop(10, _read_then_loop), None),
    "a read below a nested loop": (_loop(10, _loop_then_read), None),
    "a read below a nested loop, past the bank": (_loop(1100, _loop_then_read), "DD1001"),
    "a tag count": (_loop(_COUNT, _read_dd), None),
    # A call runs Sub's loop, and Sub's loop leaves its last value in the index.
    "a read above a call": (_loop(10, _read_then_call), None),
    "a read above a call, past the bank": (_loop(1100, _read_then_call), "DD1001"),
    "a read below a call": (_loop(1100, _call_then_read), None),
    "a read of an index that the body writes": (_loop(1100, _write_the_index_then_read), None),
    "a pointer from the index": (_loop(10, _through_a_pointer(dd)), None),
}


@pytest.mark.parametrize("where", ["above", "below", "in a subroutine"])
@pytest.mark.parametrize("name", _LOOPS)
def test_each_loop_index_is_checked_against_its_own_loop(name, where):
    """Check one loop beside a loop of 4000 and a loop of 3, which use the same index tag."""
    build, past = _LOOPS[name]

    def others():
        _loop(4000, _through_a_pointer(ds))()
        _loop(4000, _read_ds)()
        _loop(3, _read_ds)()

    with Program(strict=False) as prog:
        if where == "in a subroutine":
            others()
            with rung():
                call("Checked")
            with subroutine("Checked"):
                build()
        elif where == "above":
            build()
            others()
        else:
            others()
            build()
        with subroutine("Sub"):
            _loop(3, _read_ds)()
    mapping = TagMap(
        {_OUT: ds[1], _PTR: ds[2], _COUNT: ds[3], _GATE: c[1]},
        include_system=False,
    )
    messages = [finding.message for finding in _found(prog, mapping)]
    if past is None:
        assert messages == []
    else:
        (message,) = messages
        assert f" {past}. " in message


@pytest.mark.parametrize(("counts", "found"), [((1100,), True), ((1100, 3), False)])
def test_an_index_read_outside_its_loop_needs_a_single_loop(counts, found):
    with Program(strict=False) as prog:
        for count in counts:
            with rung():
                with forloop(count) as loop:
                    copy(1, _OUT)
        with rung():
            _read_dd(loop)
    assert bool(_found(prog, TagMap({_OUT: ds[1]}, include_system=False))) is found


def test_a_loop_that_fills_a_table_does_not_write_a_pointer_outside_it():
    with Program(strict=False) as prog:
        _loop(10, lambda loop: copy(2000, ds[loop.idx + 1]))()
        with rung():
            copy(dd[_PTR], _OUT)
    mapping = TagMap({_OUT: ds[101], _PTR: ds[100]}, include_system=False)
    assert _found(prog, mapping) == []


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
