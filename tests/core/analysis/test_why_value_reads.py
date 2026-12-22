"""why() follows a stored value back to the tags that its rung read.

Where the PLC has run, a test also compares the answer with ``cause()``, which reads the
recorded scan.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from pyrung import (
    PLC,
    Block,
    Bool,
    Char,
    Counter,
    Int,
    Program,
    Timer,
    Word,
    blockcopy,
    call,
    copy,
    count_up,
    end_early,
    forloop,
    latch,
    math,
    on_delay,
    out,
    pack_bits,
    receive,
    reset,
    return_early,
    rise,
    run_function,
    rung,
    search,
    shift,
    subroutine,
    to_value,
    unpack_to_bits,
)
from pyrung.core.analysis.causal import CausalChain, ChainStep
from pyrung.core.instruction.send_receive import ModbusTcpTarget
from pyrung.core.state import SystemState
from pyrung.core.system_points import system
from pyrung.core.tag import TagType

A = Int("A", external=True)
B = Int("B")
C = Int("C")
GO = Bool("Go", external=True)
X = Int("X")
LAMP = Bool("Lamp")

Scan = dict[str, Any]


def _run(build: Callable[[], None], *scans: Scan) -> PLC:
    """Run the rungs of *build*, with one patch before each scan."""
    with Program(strict=False) as program:
        build()
    plc = PLC(program, dt=0.01)
    for patch in scans:
        plc.patch(patch)
        plc.step()
    return plc


def _step(chain: CausalChain, tag: str, rung_index: int | None = None) -> ChainStep:
    (step,) = [
        s
        for s in chain.steps
        if s.transition.tag_name == tag and rung_index in (None, s.rung_index)
    ]
    return step


def _reads(step: ChainStep) -> dict[str, Any]:
    """Return the value of each read, with ``"?"`` after the name of an uncertain one."""
    return {r.tag_name + ("?" if r.uncertain else ""): r.value for r in step.reads}


def _certain(chain: CausalChain) -> set[str]:
    return {t.tag_name for t in chain.conjunctive_roots}


def _uncertain(chain: CausalChain) -> set[str]:
    return {t.tag_name for t in chain.ambiguous_roots}


def _recorded_roots(plc: PLC, tag: str) -> set[str]:
    chain = plc.cause(tag)
    assert chain is not None
    return {root.tag_name for root in chain.roots}


# ---------------------------------------------------------------------------
# The programs of issue #249
# ---------------------------------------------------------------------------


def _copy_then_math() -> None:
    with rung():
        copy(A, B)
    with rung(GO):
        math(B + 1, C)
    with rung(B > 3):
        out(LAMP)


def test_a_copy_ends_at_its_source() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})

    assert str(plc.why(B)) == "B = 5  [why]\n  roots: A(5)\n  r1: copy(B) -- reads A(5)"
    assert _certain(plc.why(B)) == _recorded_roots(plc, "B")


def test_a_calculation_shows_each_rung_down_to_the_input() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})

    assert str(plc.why(C)) == (
        "C = 6  [why]\n"
        "  roots: Go, A(5)\n"
        "  r1: copy(B) -- reads A(5)\n"
        "  r2: math(C) -- Go, reads B(5)"
    )
    assert _certain(plc.why(C)) == _recorded_roots(plc, "C")


def test_a_compared_contact_is_followed_through_its_copy() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})

    chain = plc.why(LAMP)
    assert [s.transition.tag_name for s in chain.steps] == ["B", "Lamp"]
    assert _certain(chain) == _recorded_roots(plc, "Lamp") == {"A"}


def test_a_snapshot_alone_gives_the_same_answer() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})
    with Program(strict=False) as program:
        _copy_then_math()
    tags = {"A": 5, "B": 5, "C": 6, "Go": True, "Lamp": True}
    bare = PLC(program, initial_state=SystemState().with_tags(tags))

    for tag in (B, C, LAMP):
        assert str(bare.why(tag)) == str(plc.why(tag))


def test_a_source_that_may_have_changed_is_uncertain() -> None:
    # C holds 5 + 1 from the first scan.  A is 7 by now.
    plc = _run(_copy_then_math, {"A": 5, "Go": True}, {"Go": False}, {"A": 7})

    chain = plc.why(C)
    assert str(chain) == (
        "C = 6  [why]\n"
        "  roots: Go(False)?, A(7)?\n"
        "  (* = blocked, would need different value)\n"
        "  r1: copy(B) -- reads A(7)\n"
        " *r2: math(C) -- held Go(False), reads B(7)?"
    )
    assert chain.conjunctive_roots == []


# ---------------------------------------------------------------------------
# Constants and rungs with no condition
# ---------------------------------------------------------------------------


def _constants() -> None:
    with rung():
        out(LAMP)
    with rung():
        copy(6, B)
    with rung(GO):
        copy(5, C)


@pytest.mark.parametrize(
    ("tag", "line"),
    [
        ("Lamp", "r1: out(Lamp) -- no condition"),
        ("B", "r2: copy(B) -- no condition"),
        ("C", "r3: copy(C) -- Go"),
    ],
)
def test_a_constant_shows_its_rung_and_no_reads(tag: str, line: str) -> None:
    plc = _run(_constants, {"Go": True})

    chain = plc.why(tag)
    (step,) = chain.steps
    assert str(chain).splitlines()[-1].strip() == line
    assert step.reads == ()
    assert step.unconditional is (tag != "C")
    assert chain.ambiguous_roots == []


def test_an_unconditional_reset_is_shown() -> None:
    def rungs() -> None:
        with rung(GO):
            latch(LAMP)
        with rung():
            reset(LAMP)

    plc = _run(rungs, {"Go": True})
    assert "r2: reset(Lamp) -- no condition" in str(plc.why(LAMP))


def test_a_reset_that_is_off_again_is_shown() -> None:
    stop = Bool("Stop", external=True)

    def rungs() -> None:
        with rung(GO):
            latch(LAMP)
        with rung(stop):
            reset(LAMP)

    chain = _run(rungs, {"Go": True}, {"Go": False, "Stop": True}, {"Stop": False}).why(LAMP)
    assert [(s.rung_index, s.instruction) for s in chain.steps] == [(0, "latch"), (1, "reset")]
    assert str(chain).splitlines()[-1] == "  no writer is firing now (2 blocked): r1, r2"
    # Go is what keeps the lamp off, so Stop is no root.
    assert _certain(chain) == {"Go"}
    assert chain.ambiguous_roots == []


def test_a_one_time_setpoint_shows_the_rung_that_stores_it() -> None:
    done, setpoint = Bool("InitDone"), Int("Setpoint")

    def rungs() -> None:
        with rung(~done):
            copy(42, setpoint)
            latch(done)
        with rung(setpoint > 40):
            out(LAMP)

    chain = _run(rungs, {}, {}).why(LAMP)
    assert _step(chain, "Setpoint").rung_index == 0
    assert "copy(Setpoint) -- held InitDone" in str(chain)


def test_a_tag_that_never_changes_reads_as_a_constant() -> None:
    def rungs() -> None:
        with rung():
            copy(Int("LIMIT", default=9, readonly=True), B)

    chain = _run(rungs, {}).why(B)
    assert _step(chain, "B").reads == ()
    assert chain.conjunctive_roots == []


# ---------------------------------------------------------------------------
# Rungs that feed themselves or each other
# ---------------------------------------------------------------------------


def test_a_tag_that_its_own_rung_reads_shows_no_value() -> None:
    def rungs() -> None:
        with rung(GO):
            math(B + A, B)

    chain = _run(rungs, {"Go": True, "A": 2}, {}).why(B)
    # B is 4.  The rung read 2, which the snapshot no longer holds.
    assert _reads(_step(chain, "B")) == {"B": None, "A": 2}
    assert "math(B) -- Go, reads B before the write, A(2)" in str(chain)
    assert _certain(chain) == {"Go", "A"}


def test_rungs_that_feed_each_other_are_shown_once() -> None:
    def rungs() -> None:
        with rung():
            copy(C, B)
        with rung():
            math(B + 1, C)

    chain = _run(rungs, {}, {}).why(B)
    assert sorted((s.rung_index, s.transition.tag_name) for s in chain.steps) == [
        (0, "B"),
        (1, "C"),
    ]
    # Rung 2 changed C after rung 1 read it.
    assert _reads(_step(chain, "B")) == {"C?": 2}


def test_several_instructions_in_one_rung_chain_through_their_tags() -> None:
    def rungs() -> None:
        with rung(GO):
            copy(A, B)
            math(B * 2, C)
            copy(0, X)
            copy(C, X)

    plc = _run(rungs, {"Go": True, "A": 3})
    chain = plc.why(X)
    # copy(0, X) is not an explanation, because copy(C, X) always replaces it.
    assert _reads(_step(chain, "X")) == {"C": 6}
    assert _certain(chain) == {"Go", "A"} == _recorded_roots(plc, "X")


def test_a_long_chain_of_copies_reaches_its_source() -> None:
    tags = [Int(f"Hop{i}") for i in range(1200)]

    def rungs() -> None:
        with rung():
            copy(A, tags[0])
        for source, dest in zip(tags, tags[1:], strict=False):
            with rung():
                copy(source, dest)

    chain = _run(rungs, {"A": 3}).why(tags[-1])
    assert len(chain.steps) == 1200
    assert _certain(chain) == {"A"}


# ---------------------------------------------------------------------------
# Pointers and blocks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("size", [5, 2000])
def test_a_copy_through_a_pointer_reads_the_pointer_and_the_element(size: int) -> None:
    table = Block("Table", TagType.INT, 1, size)
    pointer = Int("Ptr", external=True, default=1)

    def rungs() -> None:
        with rung():
            copy(table[pointer], X)

    plc = _run(rungs, {"Ptr": 3, "Table3": 9, "Table2": 4})
    chain = plc.why(X)
    assert _reads(_step(chain, "X")) == {"Ptr": 3, "Table3": 9}
    assert _certain(chain) == {"Ptr", "Table3"} == _recorded_roots(plc, "X")


def test_a_pointer_that_moved_makes_the_element_uncertain() -> None:
    table = Block("Table", TagType.INT, 1, 5)
    pointer = Int("Ptr", min=1, max=5, default=1)

    def rungs() -> None:
        with rung(GO):
            copy(table[pointer], X)
            math(pointer + 1, pointer)

    chain = _run(rungs, {"Go": True, "Table1": 11, "Table2": 22}).why(X)
    # X is 11 from Table1.  The pointer picks Table2 now.
    assert _reads(_step(chain, "X")) == {"Ptr?": 2, "Table2?": 22}
    assert _certain(chain) == {"Go"}


def test_a_write_through_a_pointer_that_moved_on_is_uncertain() -> None:
    table = Block("Table", TagType.INT, 1, 5)
    pointer = Int("Ptr", external=True, min=1, max=5, default=1)

    def rungs() -> None:
        with rung(GO):
            copy(A, table[pointer])

    plc = _run(rungs, {"Go": True, "A": 7}, {"A": 8, "Ptr": 2})
    assert _reads(_step(plc.why("Table2"), "Table2")) == {"A": 8, "Ptr": 2}
    assert _reads(_step(plc.why("Table1"), "Table1")) == {"A?": 8, "Ptr?": 2}


def test_a_block_copy_reads_the_element_at_the_same_position() -> None:
    source, dest = Block("Src", TagType.INT, 1, 5), Block("Dst", TagType.INT, 11, 15)

    def rungs() -> None:
        with rung(GO):
            blockcopy(source.select(1, 5), dest.select(11, 15))

    plc = _run(rungs, {"Go": True, "Src1": 1, "Src3": 3})
    chain = plc.why("Dst13")
    assert _reads(_step(chain, "Dst13")) == {"Src3": 3}
    assert _certain(chain) == {"Go", "Src3"} <= _recorded_roots(plc, "Dst13")
    # No scan has written Src2, so the state lacks it.
    assert str(plc.why("Dst12")).splitlines()[1] == "  roots: Go, Src2(0)"


def test_a_loop_marks_what_its_index_picked_uncertain() -> None:
    table, dest = Block("Src", TagType.INT, 1, 5), Block("Dst", TagType.INT, 1, 5)

    def rungs() -> None:
        with rung(GO):
            with forloop(3) as loop:
                copy(table[loop.idx + 1], dest[loop.idx + 1])
                copy(A, X)

    plc = _run(rungs, {"Go": True, "Src1": 1, "Src2": 2, "Src3": 3, "A": 4})
    assert _reads(_step(plc.why(X), "X")) == {"A": 4}
    assert all(read.uncertain for read in _step(plc.why("Dst2"), "Dst2").reads)


def test_a_shift_reads_the_bit_before() -> None:
    bits = Block("Bit", TagType.BOOL, 1, 4)
    clock, clear = Bool("Clock", external=True), Bool("Clear", external=True)

    def rungs() -> None:
        with rung(GO):
            shift(bits.select(1, 4)).clock(clock).reset(clear)

    chain = _run(rungs, {"Go": True}, {"Clock": True}).why("Bit3")
    # The shift stores only when its clock rises, so nothing it read is certain.
    assert set(_reads(_step(chain, "Bit3"))) == {"Bit2?", "Clock?", "Clear?"}


def test_packed_bits_are_followed_through_the_word() -> None:
    bits, word = Block("In", TagType.BOOL, 1, 16), Word("W")
    flags = Block("Flag", TagType.BOOL, 1, 16)

    def rungs() -> None:
        with rung():
            pack_bits(bits.select(1, 16), word)
        with rung():
            unpack_to_bits(word, flags.select(1, 16))

    plc = _run(rungs, {"In3": True})
    chain = plc.why("Flag3")
    assert _reads(_step(chain, "Flag3")) == {"W": 4}
    assert _recorded_roots(plc, "Flag3") == {"In3"} <= _certain(chain)


def test_a_long_list_of_sources_is_shortened_in_print_only() -> None:
    table = Block("Table", TagType.INT, 1, 40)

    def rungs() -> None:
        with rung():
            math(table.select(1, 40).sum(), X)

    few = _run(rungs, {"Table1": 1, "Table30": 3}).why(X)
    assert "reads Table1(1), Table30(3), and 38 that are 0" in str(few)
    assert "roots: Table1(1), Table30(3), and 38 that are 0" in str(few)
    assert len(_step(few, "X").reads) == 40

    many = _run(rungs, {f"Table{i}": 1 for i in range(1, 21)}).why(X)
    assert "Table8(1), and 32 more" in str(many)
    assert "Table9" not in str(many)


# ---------------------------------------------------------------------------
# Instructions that keep a value from scan to scan
# ---------------------------------------------------------------------------


def test_a_timer_shows_its_preset_and_accumulator() -> None:
    timer, preset = Timer("T"), Int("Preset", external=True)

    def rungs() -> None:
        with rung(GO):
            on_delay(timer, preset, "ms")
        with rung(timer.Done):
            out(LAMP)

    plc = _run(rungs, {"Go": True, "Preset": 20}, {}, {})
    chain = plc.why(LAMP)
    assert _reads(_step(chain, "T_Done")) == {"Preset": 20, "T_Acc": 30}
    assert _certain(chain) == {"Go", "Preset"}
    # The accumulator has no source but the timer, so it gets no step of its own.
    assert [s.transition.tag_name for s in chain.steps] == ["T_Done", "Lamp"]


def test_an_accumulator_that_another_rung_sets_is_followed() -> None:
    timer = Timer("T")

    def rungs() -> None:
        with rung(GO):
            on_delay(timer, 50, "ms")
        with rung(Bool("Skip", external=True)):
            copy(A, timer.Acc)

    chain = _run(rungs, {"Go": True}).why(timer.Done)
    assert [s.rung_index for s in chain.steps if s.transition.tag_name == "T_Acc"] == [0, 1]
    assert "Skip" in _uncertain(chain)


def test_a_counter_that_waits_marks_its_sources_uncertain() -> None:
    counter, preset = Counter("Ct"), Int("Preset", external=True)
    clear = Bool("Clear", external=True)

    def rungs() -> None:
        with rung(GO):
            count_up(counter, preset).reset(clear)

    chain = _run(rungs, {"Go": True, "Preset": 1}, {"Go": False}).why(counter.Done)
    assert _reads(_step(chain, "Ct_Done")) == {"Preset?": 1, "Ct_Acc?": 1, "Clear?": False}


def test_a_one_shot_marks_its_source_uncertain() -> None:
    def rungs() -> None:
        with rung(GO):
            copy(A, B, oneshot=True)

    chain = _run(rungs, {"Go": True, "A": 1}, {"A": 4}).why(B)
    # B is 1.  The rung is still on, and A has moved since its one write.
    assert _reads(_step(chain, "B")) == {"A?": 4}
    assert _certain(chain) == {"Go"}


def test_a_text_that_may_be_no_number_marks_its_source_uncertain() -> None:
    def rungs() -> None:
        with rung():
            copy(Char("Key", external=True), B, convert=to_value)

    chain = _run(rungs, {"Key": "7"}, {"Key": "x"}).why(B)
    assert _reads(_step(chain, "B")) == {"Key?": "x"}


def test_a_function_shows_its_inputs() -> None:
    def rungs() -> None:
        with rung():
            run_function(lambda a: {"r": a + 1}, ins={"a": A}, outs={"r": B})

    assert _reads(_step(_run(rungs, {"A": 3}).why(B), "B")) == {"A": 3}


def test_a_search_shows_the_searched_range() -> None:
    table, found = Block("Table", TagType.INT, 1, 3), Bool("Found")

    def rungs() -> None:
        with rung(GO):
            search(table.select(1, 3) >= A, result=X, found=found)

    chain = _run(rungs, {"Go": True, "A": 5, "Table2": 9}).why(X)
    names = {r.tag_name for r in _step(chain, "X").reads}
    assert {"A", "Table1", "Table2", "Table3"} <= names


def test_a_received_value_shows_its_rung() -> None:
    # The value comes from another PLC, so no tag of this program explains it.
    with Program(strict=False) as program:
        with rung(GO):
            receive(
                target=ModbusTcpTarget("peer", "127.0.0.1"),
                remote_start="DS1",
                dest=X,
                receiving=Bool("Receiving"),
                success=Bool("Ok"),
                error=Bool("Failed"),
                exception_response=Int("Code"),
            )
        with rung(X > 5):
            out(LAMP)
    state = SystemState().with_tags({"X": 8, "Go": True, "Lamp": True})

    chain = PLC(program, initial_state=state).why(LAMP)
    assert "r1: receive(X) -- Go" in str(chain)
    assert _step(chain, "X").reads == ()


def test_a_system_tag_is_a_source() -> None:
    def rungs() -> None:
        with rung():
            copy(system.sys.scan_counter, B)

    chain = _run(rungs, {}).why(B)
    assert [r.tag_name for r in _step(chain, "B").reads] == ["sys.scan_counter"]
    assert _certain(chain) == {"sys.scan_counter"}


def test_a_fault_flag_leads_to_the_division() -> None:
    divisor = Int("Divisor", external=True)

    def rungs(divisions: int) -> Callable[[], None]:
        def build() -> None:
            for _ in range(divisions):
                with rung():
                    math(A / divisor, X)
            with rung(system.fault.division_error):
                out(LAMP)

        return build

    one = _run(rungs(1), {"A": 1}).why(LAMP)
    assert "Divisor" in _uncertain(one)
    # With two divisions the snapshot cannot say which one failed.  Both are shown.
    two = _run(rungs(2), {"A": 1}).why(LAMP)
    assert [s.rung_index for s in two.steps] == [0, 1, 2]
    assert _certain(two) | _uncertain(two) == set()


# ---------------------------------------------------------------------------
# Several rungs that write one tag
# ---------------------------------------------------------------------------


def test_a_rung_that_a_later_rung_overwrites_is_shown_as_such() -> None:
    def rungs() -> None:
        with rung():
            copy(A, X)
        with rung(GO):
            copy(Int("D", external=True), X)

    plc = _run(rungs, {"A": 1, "D": 2, "Go": True})
    chain = plc.why(X)
    assert "r1: copy(X) -- reads A(1), overwritten by a later rung" in str(chain)
    assert _step(chain, "X", 0).kind == "overwritten"
    assert _certain(chain) == {"Go", "D"} == _recorded_roots(plc, "X")


def test_a_rung_that_stores_another_constant_is_marked() -> None:
    pulse = Bool("Pulse", external=True)

    def rungs() -> None:
        with rung():
            copy(0, X)
        with rung(rise(pulse)):
            copy(A, X)

    plc = _run(rungs, {"A": 5}, {"Pulse": True})
    chain = plc.why(X)
    # The snapshot cannot show the edge, so rung 2 looks off.  Rung 1 stores 0, not 5.
    assert _step(chain, "X", 0).kind == "transient"
    assert _reads(_step(chain, "X", 1)) == {"A?": 5}

    plc.step()
    # Rung 1 stored the 0.
    chain = plc.why(X)
    assert _step(chain, "X", 0).kind == "attributed"
    assert _step(chain, "X", 1).kind == "latch_blocked"


def test_a_rung_whose_contact_changed_after_it_ran_is_shown() -> None:
    # Rung 2 stores 0 with Mode off, and then rung 3 turns Mode on.
    mode = Bool("Mode")

    def rungs() -> None:
        with rung():
            copy(A, X)
        with rung(~mode):
            copy(0, X)
        with rung(GO):
            out(mode)

    plc = _run(rungs, {"Go": True})
    recorded = plc.cause(X)
    assert recorded is None or recorded.steps[0].rung_index == 1
    assert [s.rung_index for s in plc.why(X).steps if s.transition.tag_name == "X"] == [0, 1]


def test_a_rung_that_turned_on_after_it_ran_is_uncertain() -> None:
    # Rung 1 did not run with Mode on yet, so B is still 0.
    mode = Bool("Mode")

    def rungs() -> None:
        with rung(mode):
            copy(A, B)
        with rung(GO):
            latch(mode)

    plc = _run(rungs, {"Go": True, "A": 5})
    assert _reads(_step(plc.why(B), "B")) == {"A?": 5}
    plc.step()
    assert _reads(_step(plc.why(B), "B")) == {"A": 5}


def test_a_coil_that_turned_off_after_the_read_is_uncertain() -> None:
    ready = Bool("Ready")

    def rungs() -> None:
        with rung():
            copy(ready, B)
        with rung(GO):
            out(ready)

    plc = _run(rungs, {"Go": True}, {}, {"Go": False})
    assert plc.state.tags["B"] == 1
    assert _reads(_step(plc.why(B), "B")) == {"Ready?": False}


def test_two_rungs_that_are_off_are_both_shown() -> None:
    def rungs() -> None:
        with rung(GO):
            copy(A, X)
        with rung(Bool("Other", external=True)):
            copy(Int("D", external=True), X)

    chain = _run(rungs, {"Go": True, "A": 5}, {"Go": False}).why(X)
    assert [s.rung_index for s in chain.steps] == [0, 1]
    assert _uncertain(chain) == {"Go", "A", "Other", "D"}


def test_a_long_report_puts_the_rungs_that_are_off_on_one_line() -> None:
    states = 25

    def rungs() -> None:
        for number in range(states):
            with rung(Bool(f"To{number}", external=True)):
                copy(number, X)
        with rung(X > 3):
            out(LAMP)

    chain = _run(rungs, {"To9": True}, {"To9": False}).why(LAMP)
    listed = ", ".join(f"r{number + 1}" for number in range(states))
    assert str(chain).splitlines()[-1] == f" *X: {listed}"
    assert len(chain.steps) == states + 1


# ---------------------------------------------------------------------------
# Rungs that the scan skips
# ---------------------------------------------------------------------------


def test_a_subroutine_that_no_rung_calls_now_is_uncertain() -> None:
    def rungs() -> None:
        with subroutine("Load"):
            with rung():
                copy(A, B)
        with rung(GO):
            call("Load")

    plc = _run(rungs, {"Go": True, "A": 1})
    assert _reads(_step(plc.why(B), "B")) == {"A": 1}
    plc.patch({"Go": False, "A": 4})
    plc.step()
    assert _reads(_step(plc.why(B), "B")) == {"A?": 4}


@pytest.mark.parametrize("in_subroutine", [False, True])
def test_a_rung_below_an_early_end_is_uncertain(in_subroutine: bool) -> None:
    stop = Bool("Stop", external=True)

    def skipped(leave: Callable[[], None]) -> None:
        with rung(stop):
            leave()
        with rung():
            copy(A, B)

    def rungs() -> None:
        if in_subroutine:
            with subroutine("Load"):
                skipped(return_early)
            with rung():
                call("Load")
        else:
            skipped(end_early)

    plc = _run(rungs, {"A": 1})
    assert _reads(_step(plc.why(B), "B")) == {"A": 1}
    plc.patch({"Stop": True, "A": 4})
    plc.step()
    assert _reads(_step(plc.why(B), "B")) == {"A?": 4}


# ---------------------------------------------------------------------------
# Forces, several tags and JSON
# ---------------------------------------------------------------------------


def test_a_forced_source_is_named() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})
    plc.force("A", 9)
    plc.step()

    chain = plc.why(B)
    assert chain.forced == {"A": 9}
    assert "roots: A(9) forced" in str(chain)


def test_two_tags_share_their_common_source() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})

    chain = plc.why(C, LAMP)
    assert [s.rung_index for s in chain.steps] == [0, 1, 2]
    assert _certain(chain) == {"Go", "A"}


def test_the_reads_reach_the_json() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True}, {"Go": False})

    first, second = plc.why(C).to_dict()["steps"]
    # Rung numbers in JSON start at 0.
    assert (first["rung_index"], second["rung_index"]) == (0, 1)
    assert first["reads"] == [{"tag": "A", "value": 5}]
    assert first["unconditional"] is True
    assert second["reads"] == [{"tag": "B", "value": 5, "uncertain": True}]
    assert "unconditional" not in second

    recorded = plc.cause(C)
    assert recorded is not None
    assert all("reads" not in step for step in recorded.to_dict()["steps"])


def test_the_tags_of_a_chain_include_its_sources() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})
    assert {"A", "B", "C", "Go"} <= set(plc.why(C).tags())
