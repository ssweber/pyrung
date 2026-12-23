"""why() says what holds a value now, from the exact record of one scan.

A PLC that has run steps its last scan again.  ``_dump`` gives a PLC that has only the tags,
and it steps a scan that starts from them.  ``_both`` checks that the two answers agree.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest

from pyrung import (
    PLC,
    Block,
    Bool,
    Char,
    Counter,
    Int,
    Or,
    Physical,
    Program,
    Timer,
    Word,
    blockcopy,
    branch,
    break_loop,
    call,
    copy,
    count_down,
    count_up,
    debounce,
    end_early,
    event_drum,
    fall,
    flasher,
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
    time_drum,
    time_event_drum,
    timed,
    to_value,
    unpack_to_bits,
)
from pyrung.core.analysis.causal import CausalChain, ChainStep
from pyrung.core.harness import Harness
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


def _dump(plc: PLC, **given: Any) -> PLC:
    """Return a PLC that starts from the tags of *plc* and those *given*, with no history."""
    assert plc._program is not None
    tags = {**plc.current_state.tags, **given}
    return PLC(plc._program, dt=0.01, initial_state=SystemState().with_tags(tags))


def _both(plc: PLC, tag: Any) -> CausalChain:
    """Return the answer of *plc*, which a dump of its tags has to give as well."""
    chain = plc.why(tag)
    assert str(_dump(plc).why(tag)) == str(chain)
    return chain


def _step(chain: CausalChain, tag: str, rung_index: int | None = None) -> ChainStep:
    (step,) = [
        s
        for s in chain.steps
        if s.transition.tag_name == tag and rung_index in (None, s.rung_index)
    ]
    return step


def _reads(step: ChainStep) -> dict[str, Any]:
    return {r.tag_name: r.value for r in step.reads}


def _roots(chain: CausalChain) -> set[str]:
    return {t.tag_name for t in chain.conjunctive_roots}


def _starters(chain: CausalChain) -> set[str]:
    """Return the other inputs that could have started it."""
    return {t.tag_name for t in chain.ambiguous_roots}


def _ends(chain: CausalChain) -> set[tuple[str, str]]:
    return {(end.tag_name, end.kind) for end in chain.ends}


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


def test_a_plc_that_has_not_run_yet_steps_a_scan_on_a_copy() -> None:
    Go = Bool("Go", external=True)
    Motor = Bool("Motor")
    with Program() as logic:
        with rung(Go):
            latch(Motor)
    plc = PLC(logic)

    assert str(plc.why(Motor)) == (
        "Motor = False  [why]\n"
        "  roots: Go(False)\n"
        "  no rung is storing it now, and it is at its default\n"
        "  no rung stores this value\n"
        " *r1: latch(Motor) -- blocked Go(False)"
    )


def test_a_copy_ends_at_its_source() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})

    assert str(plc.why(B)) == "B = 5  [why]\n  roots: A(5)\n  r1: copy(B) -- reads A(5)"
    assert _roots(plc.why(B)) == _recorded_roots(plc, "B")


def test_a_calculation_shows_each_rung_down_to_the_input() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})

    assert str(plc.why(C)) == (
        "C = 6  [why]\n"
        "  roots: Go, A(5)\n"
        "  r2: math(C) -- Go, reads B(5)\n"
        "  r1: copy(B) -- reads A(5)"
    )
    assert _roots(plc.why(C)) == _recorded_roots(plc, "C")


def test_a_compared_contact_is_followed_through_its_copy() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})

    chain = plc.why(LAMP)
    assert [s.transition.tag_name for s in chain.steps] == ["Lamp", "B"]
    assert _roots(chain) == _recorded_roots(plc, "Lamp") == {"A"}


def test_a_snapshot_alone_gives_the_same_answer() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})
    with Program(strict=False) as program:
        _copy_then_math()
    tags = {"A": 5, "B": 5, "C": 6, "Go": True, "Lamp": True}
    bare = PLC(program, initial_state=SystemState().with_tags(tags))

    for tag in (B, C, LAMP):
        assert str(bare.why(tag)) == str(plc.why(tag))


def test_a_source_that_may_have_changed_is_only_a_candidate() -> None:
    # C holds 5 + 1 from the first scan.  A is 7 by now.
    plc = _run(_copy_then_math, {"A": 5, "Go": True}, {"Go": False}, {"A": 7})

    chain = _both(plc, C)
    assert str(chain) == (
        "C = 6  [why]\n"
        "  roots: Go(False)\n"
        "  could have set it: Go (r2), A (r1)\n"
        "  no rung is storing it now, so it keeps its value\n"
        " *r2: math(C) -- blocked Go(False)"
    )
    assert chain.confidence == 0.5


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


def test_a_reset_that_is_off_again_is_named() -> None:
    stop = Bool("Stop", external=True)

    def rungs() -> None:
        with rung(GO):
            latch(LAMP)
        with rung(stop):
            reset(LAMP)

    plc = _run(rungs, {"Go": True}, {"Go": False, "Stop": True}, {"Stop": False})
    # Go keeps the lamp off.  Stop could have turned it off.
    assert str(_both(plc, LAMP)).splitlines()[1:] == [
        "  roots: Go(False)",
        "  could have turned it off: Stop (r2)",
        "  no rung is storing it now, and it is at its default",
        " *r1: latch(Lamp) -- blocked Go(False)",
    ]


def test_a_one_time_setpoint_shows_the_rung_that_stores_it() -> None:
    done, setpoint = Bool("InitDone"), Int("Setpoint")

    def rungs() -> None:
        with rung(~done):
            copy(42, setpoint)
            latch(done)
        with rung(setpoint > 40):
            out(LAMP)

    plc = _run(rungs, {}, {})
    assert str(_both(plc, LAMP)).splitlines()[1:] == [
        "  no rung is storing this now, so it keeps its value: Setpoint(42)",
        "  Setpoint can be set by:",
        "    r1: copy(42, Setpoint) -- needs ~InitDone",
        "  r2: out(Lamp) -- Setpoint(42)",
    ]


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
    assert _roots(chain) == {"Go", "A"}


def test_rungs_that_feed_each_other_do_not_loop() -> None:
    def rungs() -> None:
        with rung():
            copy(C, B)
        with rung():
            math(B + 1, C)

    plc = _run(rungs, *[{} for _ in range(9)])
    # Rung 2 changed C after rung 1 read it, so C(8) comes from the scan before.
    assert str(plc.why(B)).splitlines()[1:] == [
        "  a rung read what an earlier scan stored: C(8)",
        "  C(8) can be set by:",
        "    r2: math((B + 1), C)",
        "  r1: copy(B) -- reads C(8)",
    ]
    assert plc.why(B).confidence == 0.5
    assert "one scan from them stores B = 9" in str(_dump(plc).why(B))


def test_a_loop_without_an_input_says_so() -> None:
    def rungs() -> None:
        with rung():
            copy(C, B)
        with rung():
            copy(B, C)

    assert str(_both(_run(rungs, {}, {}), B)).splitlines()[1:] == [
        "  no input holds it: these rungs read back their own values",
        "  r1: copy(B) -- reads C(0)",
        "  r2: copy(C) -- reads B(0)",
    ]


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
    assert _roots(chain) == {"Go", "A"} == _recorded_roots(plc, "X")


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
    assert _roots(chain) == {"A"}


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
    assert _roots(chain) == {"Ptr", "Table3"} == _recorded_roots(plc, "X")


def test_a_dump_does_not_know_the_element_of_a_pointer_that_moved() -> None:
    table = Block("Table", TagType.INT, 1, 5)
    pointer = Int("Ptr", min=1, max=5, default=1)

    def rungs() -> None:
        with rung(GO):
            copy(table[pointer], X)
            math(pointer + 1, pointer)

    plc = _run(rungs, {"Go": True, "Table1": 11, "Table2": 22})
    assert _reads(_step(plc.why(X), "X")) == {"Ptr": 1, "Table1": 11}
    # X is 11 from Table1.  The pointer picks Table2 now.
    chain = _dump(plc).why(X)
    assert "one scan from them stores X = 22" in str(chain)
    assert _reads(_step(chain, "X")) == {"Ptr": 2, "Table2": 22}
    assert chain.confidence < 1.0


def test_a_write_through_a_pointer_that_moved_on() -> None:
    table = Block("Table", TagType.INT, 1, 5)
    pointer = Int("Ptr", external=True, min=1, max=5, default=1)

    def rungs() -> None:
        with rung(GO):
            copy(A, table[pointer])

    plc = _run(rungs, {"Go": True, "A": 7}, {"A": 8, "Ptr": 2})
    assert _reads(_step(_both(plc, "Table2"), "Table2")) == {"A": 8, "Ptr": 2}
    assert str(_both(plc, "Table1")).splitlines()[1:] == [
        "  roots: Go, Ptr(2), A(8)",
        "  could have set it: A, Ptr (r1)",
        "  no rung is storing it now, so it keeps its value",
        "  r1: copy(Table1), stores elsewhere -- Go, reads Ptr(2), A(8)",
    ]
    plc.patch({"Go": False})
    plc.step()
    assert " *r1: copy(Table1), would store elsewhere -- blocked Go(False)" in str(
        _both(plc, "Table1")
    )


def test_a_block_copy_reads_the_element_at_the_same_position() -> None:
    source, dest = Block("Src", TagType.INT, 1, 5), Block("Dst", TagType.INT, 11, 15)

    def rungs() -> None:
        with rung(GO):
            blockcopy(source.select(1, 5), dest.select(11, 15))

    plc = _run(rungs, {"Go": True, "Src1": 1, "Src3": 3})
    chain = plc.why("Dst13")
    assert _reads(_step(chain, "Dst13")) == {"Src3": 3}
    assert _roots(chain) == {"Go", "Src3"} <= _recorded_roots(plc, "Dst13")
    # No scan has written Src2, so the state lacks it.
    assert str(plc.why("Dst12")).splitlines()[1] == "  roots: Go, Src2(0)"


def test_a_loop_shows_what_its_index_picked() -> None:
    table, dest = Block("Src", TagType.INT, 1, 5), Block("Dst", TagType.INT, 1, 5)

    def rungs() -> None:
        with rung(GO):
            with forloop(3) as loop:
                copy(table[loop.idx + 1], dest[loop.idx + 1])
                copy(A, X)

    plc = _run(rungs, {"Go": True, "Src1": 1, "Src2": 2, "Src3": 3, "A": 4})
    for each in (plc, _dump(plc)):
        assert _reads(_step(each.why(X), "X")) == {"A": 4}
        assert _reads(_step(each.why("Dst2"), "Dst2")) == {"_forloop_idx": 1, "Src2": 2}
        assert _roots(each.why("Dst2")) == {"Go", "Src2"}


def test_a_shift_reads_the_bit_before() -> None:
    bits = Block("Bit", TagType.BOOL, 1, 4)
    clock, clear = Bool("Clock", external=True), Bool("Clear", external=True)

    def rungs() -> None:
        with rung(GO):
            shift(bits.select(1, 4)).clock(clock).reset(clear)

    plc = _run(rungs, {"Go": True}, {"Clock": True})
    step = plc.why("Bit3").steps[0]
    assert set(_reads(step)) == {"Bit2", "Clock", "Clear"}
    # The shift stores only when its clock rises, so from a dump it waits.
    chain = _dump(plc).why("Bit3")
    assert [(s.rung_index, s.kind) for s in chain.steps] == [(0, "waiting")]
    assert _ends(chain) == {("Bit3", "default")}
    assert {"Go", "Clock"} <= _starters(chain)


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
    assert _recorded_roots(plc, "Flag3") == {"In3"} <= _roots(chain)


def test_a_long_list_of_sources_is_shortened_in_print_only() -> None:
    table = Block("Table", TagType.INT, 1, 40)

    def rungs() -> None:
        with rung():
            math(table.select(1, 40).sum(), X)

    many = _run(rungs, {f"Table{i}": 1 for i in range(1, 21)}).why(X)
    assert "Table8(1), and 32 more" in str(many)
    assert "Table9" not in str(many)
    assert len(_step(many, "X").reads) == 40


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
    assert _roots(chain) == {"Go", "Preset"} == _recorded_roots(plc, "Lamp")
    assert [s.transition.tag_name for s in chain.steps] == ["Lamp", "T_Done"]
    assert str(_dump(plc).why(LAMP)) == str(chain)
    assert _dump(plc).why(LAMP).confidence == 1.0


def test_an_accumulator_that_another_rung_sets_is_followed() -> None:
    timer = Timer("T")

    def rungs() -> None:
        with rung(GO):
            on_delay(timer, 50, "ms")
        with rung(Bool("Skip", external=True)):
            copy(A, timer.Acc)

    plc = _run(rungs, {"Go": True, "Skip": True, "A": 30}, {"Skip": False}, {})
    chain = _both(plc, timer.Done)
    assert [s.rung_index for s in chain.steps] == [0, 1]
    assert _roots(chain) == {"Go", "Skip"}
    # A part of the count can come from A.
    assert _ends(chain) == {("T_Acc", "earlier_counts")}


def test_a_counter_that_waits_shows_its_count() -> None:
    counter, preset = Counter("Ct"), Int("Preset", external=True)
    clear = Bool("Clear", external=True)

    def rungs() -> None:
        with rung(GO):
            count_up(counter, preset).reset(clear)

    plc = _run(rungs, {"Go": True, "Preset": 1}, {"Go": False})
    assert str(_both(plc, counter.Done)).splitlines()[1:] == [
        "  roots: Go(False), Preset(1), Clear(False) blocks reset",
        "  earlier counts are not shown: Ct_Acc(1)",
        "  r1: count_up(Ct_Done) -- Go(False), reads Clear(False), Ct_Acc(1), Preset(1)",
    ]


def test_a_one_shot_that_has_fired_does_not_hold_its_value() -> None:
    def rungs() -> None:
        with rung(GO):
            copy(A, B, oneshot=True)

    # B is 1.  The rung is still on, and A has moved since its one write.
    chain = _both(_run(rungs, {"Go": True, "A": 1}, {"A": 4}), B)
    assert [s.kind for s in chain.steps] == ["waiting"]
    assert _ends(chain) == {("B", "kept")}
    assert _starters(chain) == {"Go", "A"}


def test_a_text_that_is_no_number_leaves_the_value() -> None:
    def rungs() -> None:
        with rung():
            copy(Char("Key", external=True), B, convert=to_value)

    plc = _run(rungs, {"Key": "7"}, {"Key": "x"})
    assert str(_both(plc, B)).splitlines()[1:] == [
        "  roots: Key('x')",
        "  could have set it: Key (r1)",
        "  no rung is storing it now, so it keeps its value",
        "  r1: copy(B), waiting -- reads Key('x')",
    ]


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
    # The search stops at the element that it finds.
    assert names == {"A", "Table1", "Table2"}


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

    assert str(PLC(program, initial_state=state).why(LAMP)).splitlines()[1:] == [
        "  roots: Go",
        "  no rung is storing this now, so it keeps its value: X(8)",
        "  X can be set by:",
        "    r1: receive(X) -- needs Go",
        "  r2: out(Lamp) -- X(8)",
        "  r1: receive(X), waiting -- Go",
    ]


def test_a_system_tag_is_a_source() -> None:
    def rungs() -> None:
        with rung():
            copy(system.sys.scan_counter, B)

    chain = _run(rungs, {}).why(B)
    assert [r.tag_name for r in _step(chain, "B").reads] == ["sys.scan_counter"]
    assert _roots(chain) == {"sys.scan_counter"}


def test_a_fault_flag_leads_to_each_division() -> None:
    divisor = Int("Divisor", external=True)

    def rungs() -> None:
        for _ in range(2):
            with rung():
                math(A / divisor, X)
        with rung(system.fault.division_error):
            out(LAMP)

    chain = _both(_run(rungs, {"A": 1}), LAMP)
    assert [(s.rung_index, s.kind) for s in chain.steps] == [
        (2, "attributed"),
        (1, "attributed"),
        (0, "overwritten"),
    ]
    assert _roots(chain) == {"A", "Divisor"}


# ---------------------------------------------------------------------------
# Several rungs that write one tag
# ---------------------------------------------------------------------------


def test_a_rung_that_a_later_rung_overwrites_is_marked() -> None:
    def rungs() -> None:
        with rung():
            copy(A, X)
        with rung(GO):
            copy(Int("D", external=True), X)

    chain = _both(_run(rungs, {"A": 1, "D": 2, "Go": True}), X)
    assert str(chain).splitlines()[1:] == [
        "  roots: Go, D(2), A(1)",
        "  r2: copy(X) -- Go, reads D(2)",
        " *r1: copy(X), overwritten -- reads A(1)",
    ]


def test_a_rung_that_stores_another_constant_is_shown() -> None:
    pulse = Bool("Pulse", external=True)

    def rungs() -> None:
        with rung():
            copy(0, X)
        with rung(rise(pulse)):
            copy(A, X)

    plc = _run(rungs, {"A": 5}, {"Pulse": True})
    # Rung 1 stores 0, not 5.
    assert str(plc.why(X)).splitlines()[2:] == [
        "  r2: copy(X) -- rise(Pulse), reads A(5)",
        " *r1: copy(X), overwritten -- no condition",
    ]
    # The edge is over, so one more scan stores the 0 of rung 1.
    assert "one scan from them stores X = 0" in str(_dump(plc).why(X))

    plc.step()
    assert [(s.rung_index, s.kind) for s in _both(plc, X).steps] == [
        (0, "attributed"),
        (1, "latch_blocked"),
    ]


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
    # Rung 2 read Mode as it was before rung 3.
    (contact,) = _step(plc.why(X), "X", 1).triggers
    assert (contact.tag_name, contact.to_value) == ("Mode", False)
    assert plc.why(X).steps[0].rung_index == 1

    # With Mode on, rung 1 stores the same 0 again.
    assert _dump(plc).why(X).steps[0].rung_index == 0


def test_a_rung_that_turned_on_after_it_ran() -> None:
    # Rung 1 did not run with Mode on yet, so B is still 0.
    mode = Bool("Mode")

    def rungs() -> None:
        with rung(mode):
            copy(A, B)
        with rung(GO):
            latch(mode)

    plc = _run(rungs, {"Go": True, "A": 5})
    assert " *r1: copy(B) -- blocked Mode(False)" in str(plc.why(B)).splitlines()
    assert _ends(plc.why(B)) == {("B", "default"), ("Mode", "earlier_scan")}
    assert "one scan from them stores B = 5" in str(_dump(plc).why(B))
    plc.step()
    assert _reads(_step(_both(plc, B), "B")) == {"A": 5}


def test_a_coil_that_turned_off_after_the_read() -> None:
    ready = Bool("Ready")

    def rungs() -> None:
        with rung():
            copy(ready, B)
        with rung(GO):
            out(ready)

    plc = _run(rungs, {"Go": True}, {}, {"Go": False})
    assert plc.state.tags["B"] == 1
    assert str(plc.why(B)).splitlines()[1:] == [
        "  could have turned Ready on: Go (r2)",
        "  a rung read what an earlier scan stored: Ready",
        "  r1: copy(B) -- reads Ready",
    ]
    assert "one scan from them stores B = 0" in str(_dump(plc).why(B))


def test_the_rungs_that_could_have_stored_a_value_are_named() -> None:
    def rungs() -> None:
        with rung(GO):
            copy(A, X)
        with rung(Bool("Other", external=True)):
            copy(D, X)

    plc = _run(rungs, {"Go": True, "A": 5}, {"Go": False})
    # A holds the value still.  A list of what has to change would leave it out.
    assert str(_both(plc, X)).splitlines()[1:] == [
        "  roots: Go(False), Other(False)",
        "  no rung is storing it now, so it keeps its value",
        "  can be set by:",
        "    r1: copy(A, X) -- needs Go, A == 5",
        "    r2: copy(D, X) -- needs Other, D == 5",
        " *r1: copy(X) -- blocked Go(False)",
        " *r2: copy(X) -- blocked Other(False)",
    ]


def test_a_long_list_of_inputs_is_counted() -> None:
    states = 25

    def rungs() -> None:
        for number in range(states):
            with rung(Bool(f"To{number}", external=True)):
                copy(9, X)
        with rung(X > 3):
            out(LAMP)

    chain = _both(_run(rungs, {"To9": True}, {"To9": False}), LAMP)
    # A few rungs say more than a list of 25 inputs.
    assert str(chain).splitlines()[2:] == [
        "  X can be set by:",
        *(f"    r{number + 1}: copy(9, X) -- needs To{number}" for number in range(4)),
        "    and 21 more rungs",
        "  r26: out(Lamp) -- X(9)",
    ]
    assert len(_starters(chain)) == len(chain.held[0].setters) == states


# ---------------------------------------------------------------------------
# Rungs that the scan skips
# ---------------------------------------------------------------------------


def test_a_subroutine_that_no_rung_calls_now() -> None:
    def rungs() -> None:
        with subroutine("Load"):
            with rung():
                copy(A, B)
        with rung(GO):
            call("Load")

    plc = _run(rungs, {"Go": True, "A": 1})
    assert _reads(_step(_both(plc, B), "B")) == {"A": 1}
    plc.patch({"Go": False, "A": 4})
    plc.step()
    assert str(_both(plc, B)).splitlines()[1:] == [
        "  roots: Go(False)",
        "  could have set it: A (Load r1), Go (r1)",
        "  no rung is storing it now, so it keeps its value",
        "  --- Load ---",
        " *r1: copy(B) -- blocked Go(False)",
    ]


@pytest.mark.parametrize("in_subroutine", [False, True])
def test_a_rung_below_an_early_end(in_subroutine: bool) -> None:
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
    assert _reads(_step(_both(plc, B), "B")) == {"A": 1}
    plc.patch({"Stop": True, "A": 4})
    plc.step()
    assert str(_both(plc, B)).splitlines()[-1] == " *r2: copy(B), not reached"
    assert _ends(plc.why(B)) == {("B", "kept")}


# ---------------------------------------------------------------------------
# Forces
# ---------------------------------------------------------------------------


def test_a_forced_source_is_named() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})
    plc.force("A", 9)
    plc.step()

    chain = plc.why(B)
    assert chain.forced == {"A": 9}
    assert "roots: A(9) forced" in str(chain)


# ---------------------------------------------------------------------------
# The same example live and from a dump
# ---------------------------------------------------------------------------

D = Int("D", external=True)
GO_2 = Bool("Go2", external=True)


def _reused_scratch_tag() -> None:
    with rung():
        copy(A, X)
    with rung(X > 3):
        out(LAMP)
    with rung():
        copy(D, X)


def _default_then_override() -> None:
    with rung():
        copy(0, X)
    with rung(GO):
        copy(5, X)
    with rung(X > 3):
        latch(LAMP)


def _scratch_tag_behind_a_contact() -> None:
    with rung(GO):
        copy(A, B)
    with rung(GO):
        math(B + 1, X)
    with rung():
        copy(D, B)


def _first_scan() -> None:
    with rung():
        copy(A, X)
    with rung(system.sys.first_scan):
        copy(D, X)


def _wide_block_copy() -> None:
    block = Block("Q", TagType.INT, 1, 3)
    with rung(GO):
        blockcopy(block.select(1, 2), block.select(2, 3))
    with rung(GO):
        copy(A, block[1])


def _two_branches() -> None:
    with rung():
        with branch(GO):
            copy(A, X)
        with branch(GO_2):
            copy(D, X)


_ON = {"Go": True, "A": 5, "D": 9}


@pytest.mark.parametrize(
    ("build", "scans", "tag", "live", "dump"),
    [
        (_reused_scratch_tag, [{"A": 5, "D": 9}], "Lamp", {"A": 5}, {"A": 5}),
        (_default_then_override, [{"Go": True}, {"Go": False}], "Lamp", None, None),
        (_scratch_tag_behind_a_contact, [_ON], "X", {"Go": True, "A": 5}, {"Go": True, "A": 5}),
        (_scratch_tag_behind_a_contact, [_ON, {"Go": False, "A": 6}], "X", None, None),
        (
            _first_scan,
            [{"A": 3, "D": 3}],
            "X",
            {"sys.first_scan": True, "D": 3, "A": 3},
            {"sys.first_scan": False, "A": 3},
        ),
        (
            _first_scan,
            [{"A": 3, "D": 3}, {}],
            "X",
            {"sys.first_scan": False, "A": 3},
            {"sys.first_scan": False, "A": 3},
        ),
        (_wide_block_copy, [_ON, {}, {}], "Q3", {"Go": True, "A": 5}, {"Go": True, "A": 5}),
        (_two_branches, [_ON | {"Go2": True}], "X", _ON | {"Go2": True}, _ON | {"Go2": True}),
        (_two_branches, [_ON | {"Go2": True}, {"Go2": False, "Go": False}], "X", None, None),
    ],
)
def test_the_roots_are_what_the_scan_read(
    build: Callable[[], None],
    scans: list[Scan],
    tag: str,
    live: dict[str, Any] | None,
    dump: dict[str, Any] | None,
) -> None:
    plc = _run(build, *scans)
    for chain, expected in ((plc.why(tag), live), (_dump(plc).why(tag), dump)):
        assert (chain.confidence == 1.0) == (expected is not None)
        if expected is None:
            # No rung stores the value now.  Go is among what could have stored it.
            assert "Go" in _starters(chain)
        else:
            assert {r.tag_name: r.to_value for r in chain.conjunctive_roots} == expected


# ---------------------------------------------------------------------------
# What a dump can say
# ---------------------------------------------------------------------------

START, STOP = Bool("Start", external=True), Bool("Stop", external=True)
MOTOR, AUX, PULSE = Bool("Motor"), Bool("Aux"), Bool("Pulse")
ENABLE = Bool("Enable", external=True)


def _motor_with_relay() -> None:
    with rung(Or(START, AUX), ~STOP):
        out(MOTOR)
    with rung(MOTOR):
        out(AUX)


def _latched_motor() -> None:
    with rung(START):
        latch(MOTOR)
    with rung(STOP):
        reset(MOTOR)


def test_a_motor_with_a_relay_is_held_by_both_rungs() -> None:
    chain = _both(_run(_motor_with_relay, {"Start": True}, {"Start": False}, {}), MOTOR)
    assert str(chain) == (
        "Motor = True  [why]\n"
        "  roots: Stop(False)\n"
        "  could have turned it on: Start (r1)\n"
        "  r1: out(Motor) -- Aux, Stop(False)\n"
        "  r2: out(Aux) -- Motor"
    )
    assert [(held.tag_name, held.inputs) for held in chain.held] == [("Motor", {"Start": ("r1",)})]
    assert chain.confidence == 0.5


def test_a_latch_keeps_its_value() -> None:
    plc = _run(_latched_motor, {"Start": True}, {"Start": False}, {})
    assert str(_both(plc, MOTOR)) == (
        "Motor = True  [why]\n"
        "  roots: Stop(False) blocks reset\n"
        "  could have turned it on: Start (r1)\n"
        "  no rung is storing it now, so it keeps its value\n"
        " *r2: reset(Motor) -- blocked Stop(False)"
    )


def _pulse_from_an_edge() -> None:
    with rung(rise(GO)):
        out(PULSE)
    with rung(PULSE, ENABLE):
        latch(LAMP)
    with rung(GO_2):
        latch(LAMP)
    with rung():
        reset(PULSE)


def _pulse_from_a_one_shot() -> None:
    with rung(GO):
        copy(1, X, oneshot=True)
    with rung(X == 1, ENABLE):
        latch(LAMP)
    with rung(GO_2):
        latch(LAMP)
    with rung():
        copy(0, X)


def _pulse_from_the_first_scan() -> None:
    with rung(system.sys.first_scan):
        out(PULSE)
    with rung(PULSE, ENABLE):
        latch(LAMP)
    with rung(GO_2):
        latch(LAMP)
    with rung():
        reset(PULSE)


def _pulse_from_a_count() -> None:
    counter = Counter("Ct")
    with rung(GO):
        count_up(counter, 9).reset(STOP)
    with rung(counter.Acc >= 1, ENABLE):
        latch(LAMP)
    with rung(GO_2):
        latch(LAMP)
    with rung():
        copy(0, counter.Acc)


@pytest.mark.parametrize(
    "build",
    [
        _pulse_from_an_edge,
        _pulse_from_a_one_shot,
        _pulse_from_the_first_scan,
        _pulse_from_a_count,
    ],
)
def test_a_pulse_that_is_over_is_not_credited(build: Callable[[], None]) -> None:
    # Go and Enable were never on together with the pulse.  Go2 latched the lamp.
    scans = [{}, {"Go": True}, {}, {"Go2": True}, {"Go2": False}, {"Enable": True}, {}, {}]
    chain = _both(_run(build, *scans), LAMP)
    assert chain.steps == []
    assert chain.conjunctive_roots == []
    assert "Go2" in _starters(chain)
    assert chain.confidence < 1.0
    # The rung of the pulse can have done it too, so the answer does not leave it out.
    assert "1 more rung would store the same value in Lamp: r2" in str(chain)


def _two_that_hold_each_other() -> None:
    with rung(Or(GO, AUX)):
        out(LAMP)
    with rung(LAMP):
        out(AUX)


def _three_that_hold_each_other() -> None:
    with rung(Or(GO, AUX)):
        out(LAMP)
    with rung(LAMP):
        out(MOTOR)
    with rung(MOTOR):
        out(AUX)


def _copy_onto_itself() -> None:
    with rung(rise(GO)):
        copy(1, LAMP)
    with rung():
        copy(LAMP, LAMP)


@pytest.mark.parametrize(
    ("build", "rungs"),
    [
        (_two_that_hold_each_other, [0, 1]),
        (_three_that_hold_each_other, [0, 2, 1]),
        (_copy_onto_itself, [1]),
    ],
)
def test_a_loop_does_not_prove_itself(build: Callable[[], None], rungs: list[int]) -> None:
    chain = _both(_run(build, {"Go": True}, {"Go": False}, {}), LAMP)
    assert [s.rung_index for s in chain.steps] == rungs
    assert chain.conjunctive_roots == []
    assert _starters(chain) == {"Go"}
    assert chain.confidence == 0.5


# ---------------------------------------------------------------------------
# Where a trail stops
# ---------------------------------------------------------------------------


def _loop_that_starts_in_the_same_scan() -> None:
    with rung(rise(GO)):
        copy(A, B)
    with rung():
        copy(B, C)
    with rung():
        copy(C, B)


def _count_that_starts_in_the_same_scan() -> None:
    with rung(rise(GO)):
        copy(A, B)
    with rung():
        math(B + 1, B)


@pytest.mark.parametrize(
    ("build", "end"),
    [
        (_loop_that_starts_in_the_same_scan, "loop"),
        # The rung has added to B on every scan since.
        (_count_that_starts_in_the_same_scan, "earlier_counts"),
    ],
)
def test_a_loop_shows_the_rung_that_can_start_it(build: Callable[[], None], end: str) -> None:
    chain = _run(build, {"A": 5}, {"Go": True}, {"A": 9}, {}).why(B)
    assert ("B", end) in _ends(chain)
    assert _step(chain, "B", 0).kind == "latch_blocked"


def _lamp_from_a_kept_value() -> None:
    with rung(GO):
        copy(A, B)
    with rung(B > 3):
        out(LAMP)


# ---------------------------------------------------------------------------
# The whole answer, live and from a dump
# ---------------------------------------------------------------------------

GO_3 = Bool("Go3", external=True)
PTR, LEVEL = Int("Ptr", external=True), Int("Level", external=True)
FILL, TOTAL = Bool("Fill"), Int("Total")
TABLE = Block("Q", TagType.INT, 1, 3)
BOXES, WAIT = Counter("Box"), Timer("Wait")


def _contact_with_a_pointer() -> None:
    with rung():
        copy(D, TABLE[2])
    with rung(A < TABLE[PTR]):
        out(LAMP)


def _clear_and_latch_again() -> None:
    with rung(rise(GO)):
        reset(LAMP)
    with rung(rise(GO)):
        latch(LAMP)
    with rung(rise(GO_3)):
        latch(LAMP)


def _store_the_same_value() -> None:
    with rung(GO_3):
        copy(A, X)
    with rung(GO):
        copy(D, X)


def _level_started_it() -> None:
    with rung(LEVEL > 80):
        latch(FILL)
    with rung(FILL, LEVEL > 10):
        out(MOTOR)


def _two_writes_in_one_rung() -> None:
    with rung(GO):
        copy(0, X)
        copy(5, X)


def _copy_from_a_pointer() -> None:
    with rung():
        copy(D, TABLE[2])
    with rung(GO):
        copy(TABLE[PTR], X)


def _clock_contact() -> None:
    with rung(GO, system.sys.clock_1s):
        out(LAMP)


def _clock_behind_a_bit() -> None:
    with rung(system.sys.clock_1s):
        out(FILL)
    with rung(FILL, GO):
        out(LAMP)


def _clock_stores_a_value() -> None:
    with rung(system.sys.clock_1s):
        copy(5, X)


def _boxes() -> None:
    with rung(Or(rise(GO), rise(GO_2))):
        count_up(BOXES, 3).reset(STOP)
    with rung(BOXES.Done):
        out(LAMP)


def _total() -> None:
    with rung(rise(GO)):
        math(TOTAL + A, TOTAL)


def _running_timer() -> None:
    with rung(GO):
        on_delay(WAIT, 50, "ms")
    with rung(WAIT.Acc > 30):
        out(LAMP)


def _three_states() -> None:
    with rung(X == 2, GO_3):
        copy(0, X)
    with rung(X == 1, GO_2):
        copy(2, X)
    with rung(X == 0, GO):
        copy(1, X)


def _state_from_a_request() -> None:
    wanted, enable = Int("Wanted"), Bool("Switch")
    for number, name in enumerate(("ToA", "ToB", "ToC", "ToD", "ToE")):
        with rung(Bool(name, external=True)):
            copy(number + 1, wanted)
            latch(enable)
    with rung(enable):
        call("Move")
    with subroutine("Move"):
        with rung(wanted != 0):
            copy(wanted, X)
        with rung():
            copy(0, wanted)
            reset(enable)


def _pressed(*names: str) -> list[Scan]:
    """Return one scan with each input on, and one with it off again."""
    return [{name: on} for name in names for on in (True, False)]


_KEPT = "no rung is storing it now, so it keeps its value"
_FILL_KEPT = "no rung is storing this now, so it keeps its value: Fill"


@pytest.mark.parametrize(
    ("build", "scans", "tag", "expected"),
    [
        pytest.param(
            _contact_with_a_pointer,
            [{"A": 1, "D": 5, "Ptr": 2}, {}],
            "Lamp",
            [
                "roots: A(1), Ptr(2), D(5)",
                "r2: out(Lamp) -- A(1), Ptr(2), Q2(5)",
                "r1: copy(Q2) -- reads D(5)",
            ],
            id="a contact shows its pointer and the element",
        ),
        pytest.param(
            _clear_and_latch_again,
            _pressed("Go3", "Go"),
            "Lamp",
            [
                "roots: Go(False) blocks reset",
                "could have turned it on: Go (r2), Go3 (r3)",
                _KEPT,
                "*r1: reset(Lamp) -- blocked rise(Go)",
            ],
            id="an input can both set and clear a bit",
        ),
        pytest.param(
            _store_the_same_value,
            [{"A": 5, "D": 5}, *_pressed("Go3", "Go")],
            "X",
            [
                "roots: Go3(False), Go(False)",
                _KEPT,
                "can be set by:",
                "  r1: copy(A, X) -- needs Go3, A == 5",
                "  r2: copy(D, X) -- needs Go, D == 5",
                "*r1: copy(X) -- blocked Go3(False)",
                "*r2: copy(X) -- blocked Go(False)",
            ],
            id="either copy can have stored the value",
        ),
        pytest.param(
            _level_started_it,
            [{"Level": 90}, {"Level": 50}, {}],
            "Motor",
            [
                "roots: Level(50)",
                "could have turned Fill on: Level (r1)",
                "no rung is storing this now, so it keeps its value: Fill",
                "r2: out(Motor) -- Fill, Level(50)",
            ],
            id="an input holds the motor and also started it",
        ),
        pytest.param(
            _two_writes_in_one_rung,
            _pressed("Go"),
            "X",
            [
                "roots: Go(False)",
                "could have set it: Go (r1)",
                _KEPT,
                "*r1: copy(X) -- blocked Go(False)",
            ],
            id="a rung that writes the tag twice can be the one",
        ),
        pytest.param(
            _copy_from_a_pointer,
            [{"D": 5, "Ptr": 2}, {"Go": True}, {"Go": False, "D": 0}, {}],
            "X",
            [
                "roots: Go(False)",
                _KEPT,
                "can be set by:",
                "  r2: copy(Q[Ptr], X) -- needs Go",
                "*r2: copy(X) -- blocked Go(False)",
            ],
            id="no list of inputs is complete behind a pointer",
        ),
        pytest.param(
            _boxes,
            _pressed("Go", "Go2", "Go"),
            "Lamp",
            [
                "roots: Go(False), Go2(False), Stop(False) blocks reset",
                "earlier counts are not shown: Box_Acc(3)",
                "r2: out(Lamp) -- Box_Done",
                "r1: count_up(Box_Done) -- no rise(Go), no rise(Go2), reads Stop(False), Box_Acc(3)",
            ],
            id="a count shows both of its inputs",
        ),
        pytest.param(
            _total,
            [{"A": 5}, *_pressed("Go"), {"A": 3}, *_pressed("Go")],
            "Total",
            [
                "roots: Go(False)",
                "could have set it: A, Go (r1)",
                _KEPT,
                "earlier counts are not shown",
                "*r1: math(Total) -- blocked rise(Go)",
            ],
            id="an earlier part of a total came from another value",
        ),
        pytest.param(
            _running_timer,
            [{"Go": True}, {}, {}, {}],
            "Lamp",
            [
                "roots: Go",
                "r2: out(Lamp) -- Wait_Acc(40)",
                "r1: on_delay(Wait_Acc) -- Go",
            ],
            id="a running timer shows its time",
        ),
        pytest.param(
            _three_states,
            _pressed("Go", "Go2", "Go3", "Go", "Go2", "Go3", "Go", "Go2", "Go3", "Go"),
            "X",
            [
                "roots: Go2(False)",
                "could have set it: Go (r3)",
                _KEPT,
                # The sequence is at 1, and this rung is its next step.
                "*r2: copy(X) -- blocked Go2(False)",
                "1 more rung waits for another value of X: r1",
            ],
            id="a sequence that went round",
        ),
    ],
)
def test_the_whole_answer(
    build: Callable[[], None], scans: list[Scan], tag: str, expected: list[str]
) -> None:
    chain = _both(_run(build, *scans), tag)
    lines = str(chain).splitlines()[1:]
    assert [line.strip() if line[:4] != "    " else line[2:] for line in lines] == expected
    vague = ("earlier counts", "could have", "can be set")
    assert (
        chain.complete
        == (chain.confidence == 1.0)
        == (not any(words in str(chain) for words in vague))
    )


@pytest.mark.parametrize(
    ("build", "tag", "live", "dump"),
    [
        pytest.param(
            _clock_contact,
            "Lamp",
            ["roots: sys.clock_1s, Go", "r1: out(Lamp) -- Go, sys.clock_1s"],
            ["roots: Go", "r1: out(Lamp) -- Go, sys.clock_1s (not in the dump)"],
            id="a dump holds no clock",
        ),
        pytest.param(
            _clock_behind_a_bit,
            "Lamp",
            [
                "roots: sys.clock_1s, Go",
                "r2: out(Lamp) -- Fill, Go",
                "r1: out(Fill) -- sys.clock_1s",
            ],
            [
                "roots: Go",
                "r2: out(Lamp) -- Fill (may have been different), Go",
                "r1: out(Fill) -- sys.clock_1s (not in the dump)",
            ],
            id="a bit that hangs on a clock keeps the value in the dump",
        ),
        pytest.param(
            _clock_stores_a_value,
            "X",
            ["roots: sys.clock_1s", "r1: copy(X) -- sys.clock_1s"],
            ["r1: copy(X), may be on -- sys.clock_1s (not in the dump)"],
            id="a dump does not say whether the clock stores the value now",
        ),
    ],
)
def test_a_dump_does_not_know_the_clock(
    build: Callable[[], None], tag: str, live: list[str], dump: list[str]
) -> None:
    plc = _run(build, {"Go": True}, *[{}] * 60)
    for chain, expected in ((plc.why(tag), live), (_dump(plc).why(tag), dump)):
        assert [line.strip() for line in str(chain).splitlines()[1:]] == expected
        assert chain.complete == (chain.confidence == 1.0) == (expected is live)


def test_many_inputs_lead_to_one_rung() -> None:
    chain = _both(_run(_state_from_a_request, *_pressed("ToC"), {}), X)
    lines = [line.strip() for line in str(chain).splitlines()[1:]]
    assert "Move r1: copy(Wanted, X) -- needs Switch, Wanted == 3" in lines
    # The text has no room for each rung that can ask for a move.  The object has them all.
    asks = [step for step in chain.steps if step.transition.tag_name == "Wanted"]
    assert [step.triggers[0].tag_name for step in asks] == ["ToA", "ToB", "ToC", "ToD", "ToE"]
    assert len(lines) == 14
    assert lines[-1] == "and 4 more rungs about Wanted, Switch"


def test_a_long_answer_says_the_most_about_the_asked_tag() -> None:
    first, second = Int("First"), Int("Second")
    switches = [Bool(f"S{number}", external=True) for number in range(24)]

    def rungs() -> None:
        for number, switch in enumerate(switches):
            with rung(switch):
                copy(number + 1, (first, second, X)[number // 8])
        with rung(X == 20, first != 3, second != 4):
            copy(1, B)

    chain = _both(_run(rungs, *_pressed("S19")), B)
    lines = str(chain).splitlines()
    assert len(lines) == 15
    assert lines[2:4] == [
        "  r25: copy(B) -- X(20), First(0), Second(0)",
        "  could have set X: S19 (r20)",
    ]
    assert len(chain.steps) == 24
    # Each rung that the text leaves out is counted.
    named = {line.split(":")[0].strip(" *") for line in lines if ": copy" in line}
    more = int(lines[-1].split()[1])
    assert lines[-1].endswith(" more rungs about First, Second")
    assert len(named) + more == 24


@pytest.mark.parametrize("scans", [1, 4])
@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize("in_subroutine", [False, True])
def test_a_dump_does_not_know_whether_a_clock_ended_the_scan(
    scans: int, ended: bool, in_subroutine: bool
) -> None:
    """The scan counter starts again after a dump, so the copy ends its scan in the other case."""
    count = system.sys.scan_counter

    def skipped(leave: Callable[[], None]) -> None:
        with rung(count > 2 if ended else count < 3):
            leave()
        with rung():
            copy(D, X)
        with rung(GO):
            copy(9, X)

    def rungs() -> None:
        with subroutine("Load", strict=False):
            skipped(return_early)
        with rung():
            copy(A, X)
        if in_subroutine:
            with rung():
                call("Load")
        else:
            skipped(end_early)

    chain = _dump(_run(rungs, {"A": 5, "D": 5}, *[{}] * (scans - 1))).why(X)
    kinds = {(s.subroutine, s.rung_index): s.kind for s in chain.steps}
    below = ("Load", 1) if in_subroutine else (None, 2)
    assert kinds[below] == "maybe"
    # Go is off, so this rung stores nothing whether or not the scan reaches it.
    assert kinds[below[0], below[1] + 1] == "latch_blocked"
    assert kinds[None, 0] == "attributed"
    assert "may be on -- sys.scan_counter (not in the dump)" in str(chain)
    assert chain.confidence == 0.5


@pytest.mark.parametrize("ended", [False, True])
def test_a_dump_does_not_know_whether_a_clock_ended_a_loop(ended: bool) -> None:
    count = system.sys.scan_counter

    def rungs() -> None:
        with rung():
            copy(A, X)
        with rung(), forloop(2):
            with rung(count > 2 if ended else count < 3):
                break_loop()
            with rung():
                copy(D, X)

    chain = _dump(_run(rungs, {"A": 5, "D": 5}, {}, {}, {})).why(X)
    assert {s.rung_index: s.kind for s in chain.steps} == {0: "attributed", 1: "maybe"}
    assert chain.confidence == 0.5


def test_a_rung_in_a_loop_shows_its_own_contact() -> None:
    def rungs() -> None:
        with rung():
            copy(A, X)
        with rung(), forloop(2):
            with rung(GO):
                copy(D, X)

    plc = _run(rungs, {"A": 5, "D": 7})
    assert " *r2: copy(X) -- blocked Go(False)" in str(_both(plc, X)).splitlines()
    plc.patch({"Go": True})
    plc.step()
    assert str(_both(plc, X)).splitlines()[1:] == [
        "  roots: Go, D(7), A(5)",
        "  r2: copy(X) -- Go, reads D(7)",
        " *r1: copy(X), overwritten -- reads A(5)",
    ]


def test_a_rung_above_a_clock_is_not_credited_with_another_value() -> None:
    def rungs() -> None:
        with rung():
            copy(A, X)
        with rung(system.sys.scan_counter > 2):
            copy(D, X)

    # Rung 2 stored the 9.  It is off in the scan of the copy.
    chain = _dump(_run(rungs, {"A": 5, "D": 9}, {}, {}, {})).why(X)
    assert {s.rung_index: s.kind for s in chain.steps} == {0: "overwritten", 1: "maybe"}


def test_a_constant_shows_its_value_in_a_comparison() -> None:
    idle, state = Int("Idle", default=4, readonly=True), Int("State", external=True)

    def rungs() -> None:
        with rung(state == idle):
            out(LAMP)

    chain = _both(_run(rungs, {"State": 7}), LAMP)
    assert str(chain).splitlines()[1:] == [
        "  roots: State(7)",
        "  r1: out(Lamp) -- State(7), Idle(4)",
    ]


def test_a_total_that_its_rung_clears_first_has_no_earlier_counts() -> None:
    def rungs() -> None:
        with rung(GO):
            copy(0, X)
            math(X + 2, X)

    assert "earlier counts" not in str(_both(_run(rungs, *_pressed("Go")), X))


def test_a_program_that_cannot_run_a_scan_shows_its_rungs() -> None:
    def fail() -> dict[str, Any]:
        raise RuntimeError("no device")

    def rungs() -> None:
        with rung(Or(GO, MOTOR), ~STOP):
            out(MOTOR)
        with rung(GO_2):
            latch(MOTOR)
        with rung(MOTOR, system.sys.clock_1s):
            copy(A, X)
        with rung():
            run_function(fail)

    with Program(strict=False) as program:
        rungs()
    state = SystemState().with_tags({"Motor": True, "A": 5, "X": 5})
    plc = PLC(program, initial_state=state)
    assert str(plc.why(MOTOR)).splitlines() == [
        "Motor = True  [why]",
        "  why() cannot run a scan here, so it reads the rungs with the present values",
        "  roots: Stop(False)",
        "  could have turned it on: Go (r1), Go2 (r2)",
        "  r1: out(Motor) -- Motor, Stop(False)",
    ]
    assert plc.why(MOTOR).confidence == 0.5
    assert "  r3: copy(X), may be on -- Motor, sys.clock_1s (not known), reads A(5)" in str(
        plc.why(X)
    )


def test_a_dump_does_not_say_what_a_clock_changes_next() -> None:
    plc = _dump(_run(_clock_contact, {"Go": True}, *[{}] * 60))
    chain = plc.why(LAMP)
    assert ("sys.clock_1s", "not_in_dump") in _ends(chain)
    clock = chain.to_dict()["steps"][0]["triggers"][-1]
    assert (clock["tag"], clock["to"], clock["known"]) == ("sys.clock_1s", None, False)


@pytest.mark.parametrize(
    ("given", "lamp", "expected"),
    [
        ({"sys.clock_1s": True}, True, ["roots: sys.clock_1s, Go", "sys.clock_1s"]),
        ({"sys.clock_1s": False}, False, ["roots: sys.clock_1s(False)", "sys.clock_1s(False)"]),
        ({}, True, ["roots: Go", "sys.clock_1s (not in the dump)"]),
        # A clock says nothing about the scan counter.
        ({"sys.scan_counter": 7}, True, ["roots: Go", "sys.clock_1s (not in the dump)"]),
    ],
)
def test_a_dump_can_hold_the_clock(given: dict[str, Any], lamp: bool, expected: list[str]) -> None:
    chain = _dump(_run(_clock_contact), Go=True, Lamp=lamp, **given).why(LAMP)
    roots, clock = expected
    go = "Go, " if lamp else ""
    assert str(chain).splitlines()[1:] == [f"  {roots}", f"  r1: out(Lamp) -- {go}{clock}"]
    assert chain.complete == ("sys.clock_1s" in given)


@pytest.mark.parametrize("fork", [False, True])
def test_set_rtc_gives_a_dump_its_date(fork: bool) -> None:
    bit = Bool("Bit")

    def rungs() -> None:
        with rung(system.rtc.hour == 9):
            out(LAMP)
        with rung(system.sys.scan_counter > 2):
            out(bit)

    def answers(clock: datetime | None) -> list[str]:
        plc = _dump(_run(rungs), Lamp=True, Bit=True)
        if clock is not None:
            plc.set_rtc(clock)
        plc = plc.fork() if fork else plc
        return [str(plc.why(tag)).splitlines()[-1] for tag in (LAMP, bit)]

    counter = "  r2: out(Bit) -- sys.scan_counter (not in the dump)"
    assert answers(None) == ["  r1: out(Lamp) -- rtc.hour (not in the dump)", counter]
    # The hour does not go on to 10 while the copy steps its scans.
    clock = datetime(2026, 1, 2, 9, 59, 59, 999_999)
    assert answers(clock) == ["  r1: out(Lamp) -- rtc.hour(9)", counter]


def test_a_clock_can_decide_a_call_that_leads_to_another_call() -> None:
    def rungs() -> None:
        with subroutine("Inner"), rung(GO):
            latch(LAMP)
        with subroutine("Outer"), rung():
            call("Inner")
        with rung(system.sys.scan_counter > 2):
            call("Outer")

    # The scan counter starts again after a dump, so the copy makes no call.
    chain = _dump(_run(rungs, *[{"Go": True}] * 4)).why(LAMP)
    assert _ends(chain) == {("Lamp", "not_in_dump")}
    assert str(chain).splitlines()[1:] == [
        "  could have turned it on: sys.scan_counter (r1)",
        "  1 more rung would store the same value in Lamp: Inner r1",
    ]


def test_a_rung_that_a_clock_may_turn_on_says_so() -> None:
    def rungs() -> None:
        with rung(GO):
            latch(LAMP)
        with rung(system.sys.scan_counter > 1):
            reset(LAMP)
        with rung(GO_2):
            latch(LAMP)

    # The dump cannot show that the reset is on, and that rung 3 latches the lamp after it.
    chain = _dump(_run(rungs, {"Go": True, "Go2": True}, {}, {})).why(LAMP)
    assert str(chain).splitlines()[1:] == [
        "  roots: Go2, Go",
        "  r3: latch(Lamp) -- Go2",
        "  r1: latch(Lamp) -- Go",
        "  r2: reset(Lamp), may be on -- sys.scan_counter (not in the dump)",
    ]


def test_a_rung_that_a_clock_turns_on_later_did_not_store_the_value() -> None:
    def rungs() -> None:
        with rung(system.sys.scan_counter < 3, GO):
            latch(LAMP)

    # The scan counter starts again after a dump, so the rung is on in the scan of the copy.
    plc = _run(rungs, {}, {}, {}, {"Go": True})
    assert str(_dump(plc).why(LAMP)).splitlines()[1:] == [
        "  roots: Go",
        "  r1: latch(Lamp), may be on -- sys.scan_counter (not in the dump), Go",
    ]


def test_a_patched_value_is_held_like_any_other() -> None:
    # One scan does not show that a patch set B.
    plc = _run(_lamp_from_a_kept_value, {"Go": True, "A": 2}, {"Go": False}, {"B": 7}, {})
    chain = _both(plc, LAMP)
    assert "no rung is storing this now, so it keeps its value: B(7)" in str(chain)
    assert chain.confidence == 0.5


def test_a_reset_makes_the_old_count_unimportant() -> None:
    plc = _run(_boxes, *_pressed("Go", "Go2"), {"Stop": True}, {})
    chain = _both(plc, BOXES.Done)
    assert str(chain).splitlines()[1:] == [
        "  roots: Stop",
        "  r1: count_up(Box_Done) -- reads Stop",
    ]
    assert chain.confidence == 1.0


def _conveyor() -> None:
    e_stop, jam, ack = (Bool(name, external=True) for name in ("EStop", "Jam", "Ack"))
    run, alarm, speed = Bool("Run"), Bool("Alarm"), Int("Speed")
    with rung(Or(START, run), ~STOP, ~e_stop, ~alarm):
        out(run)
    with rung(run, jam):
        latch(alarm)
    with rung(ack, ~jam):
        reset(alarm)
    with rung(run):
        copy(A, speed)
    with rung(~run):
        copy(0, speed)


def test_the_start_of_what_holds_a_value_is_named() -> None:
    scans = [{"Start": True, "A": 30}, {"Start": False}, {}]
    chain = _both(_run(_conveyor, *scans), "Speed")
    # The start of the speed is the start of the motor.
    assert "  could have turned Run on: Start (r1)" in str(chain).splitlines()
    assert [held.tag_name for held in chain.held] == ["Alarm", "Run"]

    chain = _both(_run(_conveyor, *scans, {"Jam": True}, {"Jam": False}, {}), "Run")
    assert str(chain).splitlines()[1:] == [
        "  roots: Start(False), Ack(False) blocks reset",
        "  could have turned Alarm on: Jam (r2), Start (r1)",
        "  no rung is storing this now, so it keeps its value: Alarm",
        "  r1: out(Run) -- Start(False), Run(False), Alarm",
        " *r3: reset(Alarm) -- blocked Ack(False)",
    ]


def test_a_held_value_reaches_the_json() -> None:
    chain = _dump(_run(_state_from_a_request, *_pressed("ToC"))).why(X)
    answer = chain.to_dict()
    assert answer["held"] == [
        {
            "tag": "X",
            "value": 3,
            "inputs": {f"To{name}": (f"r{number}",) for number, name in enumerate("ABCDE", 1)},
            "inputs_known": True,
            "setters": (
                {
                    "rung_index": 0,
                    "subroutine": "Move",
                    "instruction": "copy(Wanted, X)",
                    "needs": "Switch",
                    "source": "Wanted",
                },
            ),
        }
    ]
    assert {"tag": "Wanted", "kind": "same", "rungs": ["Move r2"]} in answer["folded"]
    assert _starters(chain) == {"ToA", "ToB", "ToC", "ToD", "ToE"}


# ---------------------------------------------------------------------------
# Forces and the bench
# ---------------------------------------------------------------------------


def test_a_forced_tag_shows_what_its_rung_reads() -> None:
    plc = _run(_copy_then_math, {"A": 5})
    plc.force("B", 9)
    plc.step()
    assert str(plc.why(B)) == (
        "B = 9  [why]\n"
        "  B is forced 9: the scan discards every rung write to it\n"
        "  roots: B(9) forced\n"
        "  r1: copy(B) -- reads A(5)"
    )


def test_a_feedback_from_the_bench_leads_to_its_coil() -> None:
    enable = Bool("En")
    feedback = Bool(
        "Fb",
        physical=Physical("limit", on_delay="20ms", off_delay="20ms"),
        link="En",
        external=True,
    )

    def rungs() -> None:
        with rung(GO):
            out(enable)
        with rung(feedback):
            latch(LAMP)

    plc = _run(rungs)
    Harness(plc).install()
    plc.patch({"Go": True})
    for _ in range(6):
        plc.step()
    chain = plc.why(feedback)
    assert [s.transition.tag_name for s in chain.steps] == ["Fb", "En"]
    assert _roots(chain) == {"Go"}


def test_a_long_answer_prints_the_way_to_its_inputs() -> None:
    states = [Int(f"Step{i}") for i in range(20)]

    def rungs() -> None:
        with rung(GO):
            copy(A, states[0])
        for source, dest in zip(states, states[1:], strict=False):
            with rung(source == 5):
                copy(source, dest)
        with rung():
            math(states[-1] + sum(states[1:19], states[0]), X)

    chain = _run(rungs, {"Go": True, "A": 5}).why(X)
    assert len(chain.steps) == 21
    lines = str(chain).splitlines()
    assert lines[1:3] == [
        "  roots: Go, A(5)",
        "  r21: math(X) -- reads Step19(5), Step0(5), Step1(5), Step2(5), Step3(5),"
        " Step4(5), Step5(5), Step6(5), and 12 more",
    ]
    assert len(lines) == 15
    assert lines[-1].startswith("  and 9 more rungs: r11, r12, ")


# ---------------------------------------------------------------------------
# Sequences, several tags and JSON
# ---------------------------------------------------------------------------


def test_a_sequence_names_the_rung_of_its_step() -> None:
    state, wanted = Int("State"), Int("Wanted")

    def rungs() -> None:
        with rung(state == 0, GO):
            copy(1, wanted)
        with rung(state == 1, GO_2):
            copy(2, wanted)
        with rung(wanted != 0):
            copy(wanted, state)
            copy(0, wanted)

    # Rung 3 stores every state.  Only rung 2 asks for state 2.
    plc = _run(rungs, {"Go": True}, {"Go": False, "Go2": True}, {"Go2": False}, {})
    assert "  could have set it: Go2 (r2)" in str(_both(plc, "State")).splitlines()


def test_a_rung_that_counts_says_that_earlier_counts_are_missing() -> None:
    def rungs() -> None:
        with rung(GO_2):
            copy(D, X)
        with rung(X < 50):
            math(X + 1, X)

    plc = _run(rungs, {"Go2": True, "D": 4}, {"Go2": False}, *[{} for _ in range(20)])
    chain = plc.why(X)
    assert [s.rung_index for s in chain.steps] == [1, 0]
    assert ("X", "earlier_counts") in _ends(chain)
    assert "a rung read what an earlier scan stored: X(25)" in str(chain)


def test_the_answer_leaves_the_plc_as_it_was() -> None:
    plc = _dump(_run(_reused_scratch_tag, {"A": 5, "D": 9}))
    plc.patch({"A": 1})
    before = plc.current_state
    # The pending patch does not explain the lamp.
    assert _roots(plc.why(LAMP)) == {"A"}
    assert "A(5)" in str(plc.why(LAMP))
    assert plc.current_state is before
    plc.step()
    assert plc.current_state.tags["A"] == 1


def test_two_tags_share_their_common_source() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})

    chain = plc.why(C, LAMP)
    assert [s.rung_index for s in chain.steps] == [1, 0, 2]
    assert _roots(chain) == {"Go", "A"}


def test_the_reads_reach_the_json() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})

    first, second = plc.why(C).to_dict()["steps"]
    # Rung numbers in JSON start at 0.
    assert (first["rung_index"], second["rung_index"]) == (1, 0)
    assert first["reads"] == [{"tag": "B", "value": 5}]
    assert "unconditional" not in first
    assert second["reads"] == [{"tag": "A", "value": 5}]
    assert second["unconditional"] is True

    plc.patch({"Go": False})
    plc.step()
    answer = plc.why(C).to_dict()
    assert (answer["complete"], answer["stopped"]) == (False, False)
    assert answer["ends"] == [{"tag": "C", "value": 6, "kind": "kept"}]

    recorded = plc.cause(C)
    assert recorded is not None
    assert all("reads" not in step for step in recorded.to_dict()["steps"])


def test_the_tags_of_a_chain_include_its_sources() -> None:
    plc = _run(_copy_then_math, {"A": 5, "Go": True})
    assert {"A", "B", "C", "Go"} <= set(plc.why(C).tags())


# ---------------------------------------------------------------------------
# What a value waits for
# ---------------------------------------------------------------------------

CLOCK, RESET = Bool("Clock", external=True), Bool("Reset", external=True)
HOURS, ON_FOR, OFF_FOR = Timer("Hours"), Timer("OnFor"), Timer("OffFor")
STEP, STEP_TIME = Int("DrumStep"), Int("DrumTime")
VALVES, DRUM_DONE = [Bool("Fill"), Bool("Mix")], Bool("DrumDone")
FULL, MIXED = Bool("Full", external=True), Bool("Mixed", external=True)
ZONE = Block("Zone", TagType.BOOL, 1, 3)


def _lamp_from(done: Any) -> None:
    with rung(done):
        out(LAMP)


def _counts_up() -> None:
    with rung(GO):
        count_up(BOXES, 3).reset(RESET)
    _lamp_from(BOXES.Done)


def _counts_up_and_down() -> None:
    with rung(rise(GO)):
        count_up(BOXES, 3).down(rise(GO_2)).reset(RESET)
    _lamp_from(BOXES.Acc >= 2)


def _counts_down() -> None:
    with rung(GO):
        count_down(BOXES, -3).reset(RESET)
    _lamp_from(BOXES.Done)


def _adds_up_time() -> None:
    with rung(GO):
        on_delay(HOURS, 50, "ms").reset(RESET)
    _lamp_from(HOURS.Done)


def _debounces() -> None:
    with rung(GO):
        debounce(FILL, on=(ON_FOR, 50), off=(OFF_FOR, 50))
    _lamp_from(FILL)


def _event_drum() -> None:
    with rung(GO):
        event_drum(
            outputs=VALVES,
            events=[FULL, MIXED],
            pattern=[[1, 0], [0, 1]],
            current_step=STEP,
            completion_flag=DRUM_DONE,
        ).reset(RESET)
    _lamp_from(DRUM_DONE)


def _time_drum() -> None:
    with rung(GO):
        time_drum(
            outputs=VALVES,
            presets=[50, 50],
            unit="ms",
            pattern=[[1, 0], [0, 1]],
            current_step=STEP,
            accumulator=STEP_TIME,
            completion_flag=DRUM_DONE,
        ).reset(RESET)
    _lamp_from(DRUM_DONE)


def _time_event_drum() -> None:
    with rung(GO):
        time_event_drum(
            outputs=VALVES,
            presets=[50, 50],
            unit="ms",
            events=[FULL, MIXED],
            pattern=[[1, 0], [0, 1]],
            current_step=STEP,
            accumulator=STEP_TIME,
            completion_flag=DRUM_DONE,
        ).reset(RESET)
    _lamp_from(DRUM_DONE)


def _shifts() -> None:
    with rung(GO):
        shift(ZONE.select(1, 3)).clock(CLOCK).reset(RESET)
    _lamp_from(ZONE[3])


def _receives() -> None:
    target = ModbusTcpTarget(name="peer", ip="127.0.0.1", port=1, device_id=1)
    with rung(GO):
        receive(
            target=target,
            remote_start="DS1",
            dest=X,
            receiving=Bool("RxBusy"),
            success=Bool("RxOk"),
            error=Bool("RxError"),
            exception_response=Int("RxException"),
        )
    _lamp_from(X > 5)


def _converts_text() -> None:
    with rung(GO):
        copy(Char("Key", external=True), X, convert=to_value)
    _lamp_from(X > 3)


_STARTED: list[Scan] = [{"Go": True}, {}]
_RESET_AFTER: list[Scan] = [{"Go": False}, {"Reset": True}, {"Reset": False}, {}]


@pytest.mark.parametrize(
    ("build", "scans", "expected"),
    [
        (
            _counts_up,
            [{}, {}],
            "*r1: count_up(Box_Done) -- blocked Go(False), reads Reset(False), Box_Acc(0)",
        ),
        (
            _counts_up,
            [*_STARTED, {"Go": False}, {}],
            "*r1: count_up(Box_Done) -- blocked Go(False), reads Reset(False), Box_Acc(1)",
        ),
        (
            _counts_up,
            [*_STARTED, *_RESET_AFTER],
            "*r1: count_up(Box_Done) -- blocked Go(False), reads Reset(False), Box_Acc(0)",
        ),
        (
            _counts_up_and_down,
            [*_pressed("Go", "Go", "Go2"), {}],
            "*r1: count_up(Box_Acc) -- blocked rise(Go), reads Reset(False), Go2(False)",
        ),
        (
            _counts_down,
            [{}, {}],
            "*r1: count_down(Box_Done) -- blocked Go(False), reads Reset(False), Box_Acc(0)",
        ),
        (
            _adds_up_time,
            [*_STARTED, *_RESET_AFTER],
            "*r1: on_delay(Hours_Done) -- blocked Go(False), reads Reset(False), Hours_Acc(0)",
        ),
        (_debounces, _STARTED, "r1: debounce(Fill), waiting -- Go, reads OnFor_Acc(20)"),
        (
            _event_drum,
            _STARTED,
            "r1: event_drum(DrumDone), waiting -- Go, reads DrumStep(1), Reset(False), Full(False)",
        ),
        (
            _event_drum,
            [*_STARTED, *_RESET_AFTER, {"Go": True}, {}],
            "r1: event_drum(DrumDone), waiting -- Go, reads DrumStep(1), Reset(False), Full(False)",
        ),
        (
            _time_drum,
            _STARTED,
            "r1: time_drum(DrumDone), waiting -- Go, reads DrumStep(1), Reset(False), DrumTime(10)",
        ),
        (
            _time_event_drum,
            _STARTED,
            "r1: time_event_drum(DrumDone), waiting -- Go, reads DrumStep(1), Reset(False),"
            " DrumTime(10)",
        ),
        (_shifts, _STARTED, "r1: shift(Zone3), waiting -- Go, reads Clock(False), Reset(False)"),
        (_receives, _STARTED, "r1: receive(X), waiting -- Go"),
        (
            _converts_text,
            [{"Go": True, "Key": "x"}, {}],
            "r1: copy(X), waiting -- Go, reads Key('x')",
        ),
    ],
)
def test_the_answer_names_the_rung_that_the_value_waits_for(
    build: Callable[[], None], scans: list[Scan], expected: str
) -> None:
    chain = _both(_run(build, *scans), LAMP)
    assert not chain.effect.to_value
    assert expected in [line.strip() for line in str(chain).splitlines()]
    assert "Go" in _roots(chain)


def test_a_shift_stores_its_rung_in_the_first_bit() -> None:
    plc = _run(_shifts, {"Go": True}, {"Clock": True})
    step = plc.why("Zone1").steps[0]
    assert [t.tag_name for t in step.triggers] == ["Go"]
    assert "Zone2" not in _reads(step)


def test_the_cu_bit_follows_the_rung_while_the_reset_is_on() -> None:
    plc = _run(_counts_up, {"Go": True, "Reset": True}, {})
    assert "  roots: Go, Reset" in str(plc.why(BOXES.CU)).splitlines()
    # The reset alone holds the Done bit off.
    assert "  roots: Reset" in str(plc.why(BOXES.Done)).splitlines()


def test_a_stopped_plc_says_which_rungs_hold_a_value() -> None:
    def rungs() -> None:
        with rung(Or(GO, MOTOR), ~STOP, ~LAMP):
            out(MOTOR)
        with rung(GO_2):
            latch(LAMP)
        with rung(LAMP):
            out(system.sys.cmd_mode_stop)

    plc = _run(rungs, {"Go": True}, {"Go": False})
    plc.run_for(600)
    plc.patch({"Go2": True})
    plc.step()
    plc.step()
    before = plc.state
    assert str(plc.why(MOTOR)).splitlines() == [
        "Motor = False  [why]  (the PLC is in STOP)",
        "  roots: Go2",
        # The motor was still on when this scan began, so only the lamp opened the rung.
        "  r1: out(Motor) -- Lamp",
        "  r2: latch(Lamp) -- Go2",
    ]
    assert plc.state is before

    running = _run(rungs, {"Go": True}, {"Go": False})
    running.run_for(600)
    running.stop()
    assert (
        "  r1: out(Motor) -- Motor, Stop(False), Lamp(False)"
        in str(running.why(MOTOR)).splitlines()
    )


def test_only_an_input_that_can_have_done_it_is_named() -> None:
    def motor() -> None:
        with rung(Or(GO, MOTOR), ~STOP, ~GO_2):
            out(MOTOR)

    # A start button that is off cannot have turned the motor off.
    plc = _run(motor, *_pressed("Go", "Stop"), {})
    assert "  could have turned it off: Stop, Go2 (r1)" in str(_both(plc, MOTOR)).splitlines()

    # A reset cannot turn on a bit of a shift.
    zone = _run(_shifts, {"Go": True}, *_pressed("Clock", "Clock", "Clock"), {"Go": False})
    assert "  could have turned it on: Clock, Go (r1)" in str(_both(zone, "Zone3")).splitlines()


def test_a_motor_with_many_permissives_names_them() -> None:
    def rungs() -> None:
        with rung(Or(GO, MOTOR), ~STOP, ~GO_2, FULL, MIXED, ~GO_3):
            out(MOTOR)

    plc = _run(rungs, {"Full": True, "Mixed": True}, *_pressed("Go", "Go3"), {})
    # One rung reads them all, so they fit in one line.
    assert str(_both(plc, MOTOR)).splitlines()[1:] == [
        "  roots: Go(False)",
        "  could have turned it off: Stop, Go2, Full, Mixed, Go3 (r1)",
        "  r1: out(Motor) -- Go(False), Motor(False)",
    ]


def test_a_subroutine_with_two_calls_names_both() -> None:
    def rungs() -> None:
        with rung(GO):
            call("StartPump")
        with rung(GO_2):
            call("StartPump")
        with subroutine("StartPump"):
            with rung(FULL, MIXED, ~STOP):
                latch(LAMP)

    plc = _run(rungs, {"Full": True, "Mixed": True, "Go": True}, {"Go": False})
    chain = _both(plc, LAMP)
    assert str(chain).splitlines()[1:] == [
        "  could have turned it on: Go (r1), Go2 (r2)",
        "  no rung is storing it now, so it keeps its value",
        "  1 more rung would store the same value in Lamp: StartPump r1",
    ]
    (setter,) = chain.held[0].setters
    assert setter.needs == "Full, Mixed, ~Stop, a call to StartPump"


def test_a_dump_shows_a_timed_output_as_the_dump_holds_it() -> None:
    def rungs() -> None:
        with rung(GO):
            timed(LAMP, ON_FOR, 50)

    # One more scan reaches the preset.
    chain = _both(_run(rungs, {"Go": True}, {}, {}, {}), LAMP)
    assert "  r1: timed(Lamp) -- Go, reads OnFor_Acc(40)" in str(chain).splitlines()


def test_each_reset_that_holds_a_bit_off_is_named() -> None:
    def rungs() -> None:
        with rung(GO):
            latch(LAMP)
        with rung(STOP):
            reset(LAMP)
        with rung(GO_2):
            reset(LAMP)

    plc = _run(rungs, {"Go": True, "Stop": True, "Go2": True}, {})
    assert str(_both(plc, LAMP)).splitlines()[1:] == [
        "  roots: Go2, Go, Stop",
        "  r3: reset(Lamp) -- Go2",
        " *r1: latch(Lamp), overwritten -- Go",
        "  r2: reset(Lamp) -- Stop",
    ]


def test_a_value_that_a_wait_reads_is_not_called_changing() -> None:
    # The flasher moves its memory in every scan, so the copy never settles.
    fault, blink = Bool("Fault"), Bool("Blink")

    def rungs() -> None:
        with rung(GO):
            latch(fault)
        with rung(fault):
            flasher(blink, on=(ON_FOR, 50), off=(OFF_FOR, 50))
        with rung(blink):
            out(LAMP)

    plc = _run(rungs, {"Go": True}, {"Go": False}, *[{}] * 6)
    assert not plc.state.tags["Lamp"]
    chain = _dump(plc).why(LAMP)
    assert [s.rung_index for s in chain.steps] == [2, 1]
    assert _starters(chain) == {"Go"}


def test_a_reset_of_a_range_is_shown() -> None:
    bits = Block("Bit", TagType.BOOL, 1, 5)

    def rungs() -> None:
        with rung(GO):
            latch(bits[2])
        with rung(STOP):
            reset(bits.select(1, 5))

    chain = _both(_run(rungs, *_pressed("Go")), "Bit2")
    assert str(chain).splitlines()[1:] == [
        "  roots: Stop(False) blocks reset",
        "  could have turned it on: Go (r1)",
        "  no rung is storing it now, so it keeps its value",
        " *r2: reset(Bit2) -- blocked Stop(False)",
    ]


def test_a_chain_of_edges_settles_before_a_dump_answers() -> None:
    pulses = [Bool(f"P{number}") for number in range(6)]

    def rungs() -> None:
        with rung(rise(GO)):
            out(pulses[0])
        for before, after in zip(pulses, pulses[1:], strict=False):
            with rung(fall(before)):
                out(after)

    chain = _both(_run(rungs, *_pressed("Go"), *[{}] * 8), "P5")
    assert [s.rung_index for s in chain.steps] == [5, 4, 3, 2, 1, 0]
    assert chain.confidence == 1.0
