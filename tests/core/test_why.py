"""why() shows whole rungs with live values.

Most tests compare the whole text of an answer.  Each answer is asked of the PLC that ran, and of
a new PLC that has only its tags, as from a tag dump.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime
from typing import Any

import pytest

from pyrung import (
    PLC,
    Block,
    Bool,
    Counter,
    Int,
    ModbusTcpTarget,
    Or,
    Program,
    TagType,
    Timer,
    Word,
    blockcopy,
    branch,
    break_loop,
    call,
    copy,
    count_up,
    fall,
    fill,
    forloop,
    immediate,
    latch,
    math,
    on_delay,
    out,
    receive,
    reset,
    return_early,
    rise,
    run_enabled_function,
    run_function,
    rung,
    shift,
    subroutine,
    unpack_to_bits,
)
from pyrung.core.analysis.causal import LiveRungs
from pyrung.core.state import SystemState
from pyrung.core.system_points import system

GO, STOP, PE, JAM = (Bool(name, external=True) for name in ("Go", "Stop", "PE", "Jam"))
A, PTR = Int("A", external=True), Int("Ptr", external=True)
MOTOR, LAMP, REQUEST = Bool("Motor"), Bool("Lamp"), Bool("Request")
STEP, X = Int("Step", choices={0: "IDLE", 1: "FILL", 2: "MIX"}), Int("X")
TIMER, COUNTER = Timer("T"), Counter("Ct")


def run(build: Callable[[], None], *scans: dict[str, Any]) -> PLC:
    """Run one scan for each patch of *scans*."""
    with Program(strict=False) as logic:
        build()
    plc = PLC(logic, dt=0.01)
    for patch in scans:
        plc.patch(patch)
        plc.step()
    return plc


def dump(plc: PLC, **tags: Any) -> PLC:
    """Return a PLC that has only the tags of *plc*, without the clocks."""
    held = {k: v for k, v in plc.state.tags.items() if not k.startswith(("sys.", "rtc."))}
    return PLC(plc._program, dt=0.01, initial_state=SystemState().with_tags({**held, **tags}))


def lines(answer: LiveRungs) -> list[str]:
    """Return the lines of the text, without the one that explains the star."""
    return [line for line in str(answer).splitlines() if "(* =" not in line]


def push(name: str) -> list[dict[str, Any]]:
    return [{name: True}, {name: False}]


def sealed_motor() -> None:
    with rung(Or(GO, MOTOR), ~STOP):
        out(MOTOR)


def latched_motor() -> None:
    with rung(GO):
        latch(REQUEST)
    with rung(REQUEST, ~JAM):
        latch(MOTOR)
    with rung(STOP):
        reset(REQUEST)
        reset(MOTOR)


def sequence() -> None:
    with rung(STEP == 0, GO):
        copy(1, STEP)
    with rung(STEP == 1, PE):
        copy(2, STEP)
    with rung(STEP == 2):
        on_delay(TIMER, 50, "ms")
    with rung(TIMER.Done):
        copy(0, STEP)


def parts_counter() -> None:
    with rung(PE):
        count_up(COUNTER, 3).reset(STOP)
    with rung(COUNTER.Done):
        out(LAMP)


def tracked_parts() -> None:
    zone = Block("Z", TagType.BOOL, 1, 4)
    with rung(PE):
        shift(zone.select(1, 4)).clock(GO).reset(STOP)
    with rung(zone[3]):
        out(LAMP)


def called() -> None:
    with rung(GO):
        call("Fill")
    with subroutine("Fill"):
        with rung(JAM):
            return_early()
        with rung(PE):
            latch(LAMP)


def recipe() -> None:
    table = Block("Q", TagType.INT, 1, 5)
    with rung(GO):
        copy(table[PTR], X)
    with rung(X > A):
        out(LAMP)


def written_by_pointer() -> None:
    table = Block("Q", TagType.INT, 1, 5)
    with rung(GO):
        copy(A, table[PTR])
    with rung(table[2] > 3):
        out(LAMP)


def two_branches() -> None:
    with rung(GO):
        with branch(LAMP):
            reset(LAMP)
        with branch(LAMP):
            latch(MOTOR)


def summed() -> None:
    table, picked = Block("Q", TagType.INT, 1, 3), Int("Picked")
    with rung():
        copy(0, X)
    with rung(GO):
        with forloop(3) as each:
            copy(table[each.idx + 1], picked)
            math(X + picked, X)


def shared_register() -> None:
    with rung():
        copy(A, X)
    with rung(X > 3):
        out(LAMP)
    with rung():
        copy(0, X)


#: What ran, the tag that is asked about, and the answer.
ANSWERS: dict[str, tuple[Callable[[], None], list[dict[str, Any]], str, list[str]]] = {
    "a motor that holds itself on": (
        sealed_motor,
        push("Go"),
        "Motor",
        [
            "Motor = True  [why]",
            "  on  r1: out(Motor) -- Or(*Go(False), Motor(True)), ~Stop(False)",
        ],
    ),
    "a latch that a jam stops": (
        latched_motor,
        [*push("Go"), {"Jam": True}],
        "Motor",
        [
            "Motor = True  [why]",
            "  off r2: latch(Motor) -- Request(True), *~Jam(True)",
            "  off r3: reset(Request), reset(Motor) -- *Stop(False)",
            "  off r1: latch(Request) -- *Go(False)",
        ],
    ),
    "a step that waits": (
        sequence,
        [{}, *push("Go")],
        "Step",
        [
            "Step = FILL  [why]",
            "  off r2: copy(2, Step) -- Step(FILL) == 1, *PE(False)",
            "  off r4: copy(0, Step) -- *T.Done(False)",
            "  off r1: copy(1, Step) -- *Step(FILL) == 0, *Go(False)",
            "  off r3: on_delay(T, preset=50) -- *Step(FILL) == 2; reads T.Acc(0)",
        ],
    ),
    "a step with a timer": (
        sequence,
        [{}, *push("Go"), *push("PE"), {}],
        "Step",
        [
            "Step = MIX  [why]",
            "  off r4: copy(0, Step) -- *T.Done(False)",
            "  off r1: copy(1, Step) -- *Step(MIX) == 0, *Go(False)",
            "  off r2: copy(2, Step) -- *Step(MIX) == 1, *PE(False)",
            "  on  r3: on_delay(T, preset=50) -- Step(MIX) == 2; reads T.Acc(30)",
        ],
    ),
    "a counter that waits": (
        parts_counter,
        push("PE") * 2,
        "Lamp",
        [
            "Lamp = False  [why]",
            "  off r2: out(Lamp) -- *Ct.Done(False)",
            "  off r1: count_up(Ct, preset=3) -- *PE(False); reset: *Stop(False); reads Ct.Acc(2)",
        ],
    ),
    "a reset that is on": (
        parts_counter,
        [*push("PE"), {"Stop": True}],
        "Lamp",
        [
            "Lamp = False  [why]",
            "  off r2: out(Lamp) -- *Ct.Done(False)",
            "  off r1: count_up(Ct, preset=3) -- *PE(False); reset: Stop(True); reads Ct.Acc(0)",
        ],
    ),
    "a shift register": (
        tracked_parts,
        [{"PE": True}, *push("Go")],
        "Lamp",
        [
            "Lamp = False  [why]",
            "  off r2: out(Lamp) -- *Z3(False)",
            "  on  r1: shift(Z1..Z4) -- PE(True); clock: *Go(False); reset: *Stop(False)",
        ],
    ),
    "a subroutine that no rung calls": (
        called,
        [{"PE": True}],
        "Lamp",
        [
            "Lamp = False  [why]",
            "  not run Fill r2: latch(Lamp) -- PE(True)",
            '  off r1: call("Fill") -- *Go(False)',
            "  not run Fill r1: return_early() -- *Jam(False)",
        ],
    ),
    "a rung that return_early skips": (
        called,
        [{"PE": True, "Go": True, "Jam": True}],
        "Lamp",
        [
            "Lamp = False  [why]",
            "  not run Fill r2: latch(Lamp) -- PE(True)",
            '  on  r1: call("Fill") -- Go(True)',
            "  on  Fill r1: return_early() -- Jam(True)",
        ],
    ),
    "a rung that return_early can skip": (
        called,
        [{"PE": True, "Go": True}],
        "Lamp",
        [
            "Lamp = True  [why]",
            "  on  Fill r2: latch(Lamp) -- PE(True)",
            '  on  r1: call("Fill") -- Go(True)',
            "  off Fill r1: return_early() -- *Jam(False)",
        ],
    ),
    "a value read through a pointer": (
        recipe,
        [{"Q2": 7, "Ptr": 2}, *push("Go")],
        "Lamp",
        [
            "Lamp = True  [why]",
            "  on  r2: out(Lamp) -- X(7) > A(0)",
            "  off r1: copy(Q[Ptr(2)], X) -- *Go(False); reads Q2(7)",
        ],
    ),
    "a value stored through a pointer": (
        written_by_pointer,
        [{"A": 5, "Ptr": 2, "Go": True}],
        "Lamp",
        [
            "Lamp = True  [why]",
            "  on  r2: out(Lamp) -- Q2(5) > 3",
            "  on  r1: copy(A(5), Q[Ptr(2)]) to Q2 -- Go(True)",
        ],
    ),
    "a loop": (
        summed,
        [{"Go": True, "Q1": 4, "Q3": 3}],
        "X",
        [
            "X = 7  [why]",
            "  on  r1: copy(0, X) -- no condition",
            "  on  r2: forloop(3) -- Go(True)",
            "  on  r2: copy(Q[(_forloop_idx(2) + 1)], Picked) -- Go(True); reads Q3(3)",
            # The last pass added 3 to the 4 that was there.
            "  on  r2: math((X(4) + Picked(3)), X) -- Go(True)",
        ],
    ),
    "a register that a later rung uses": (
        shared_register,
        [{"A": 5}, {}],
        "Lamp",
        [
            "Lamp = True  [why]",
            # The contact read 5, though X holds 0 when the scan ends.
            "  on  r2: out(Lamp) -- X(5) > 3",
            "  on  r1: copy(A(5), X) -- no condition",
            "  on  r3: copy(0, X) -- no condition",
        ],
    ),
    "an input": (sealed_motor, [{}], "Go", ["Go = False  [why]", "  no rung writes it"]),
}


@pytest.mark.parametrize("case", ANSWERS)
def test_the_whole_answer(case: str) -> None:
    build, scans, tag, expected = ANSWERS[case]
    plc = run(build, *scans)
    assert lines(plc.why(tag)) == expected
    assert lines(dump(plc).why(tag)) == expected


def test_one_contact_can_read_two_values_in_a_rung() -> None:
    # The first branch resets the bit between the two contacts.
    plc = run(two_branches, {"Lamp": True, "Go": True})
    assert lines(plc.why(MOTOR)) == [
        "Motor = False  [why]",
        "  off r1 branch 2: latch(Motor) -- Go(True), *Lamp(False)",
        "  on  r1 branch 1: reset(Lamp) -- Go(True), Lamp(True)",
    ]


def _two_copies() -> None:
    with rung(GO):
        copy(A, X)
        copy(PTR, STEP)
    with rung(X > 3, STEP > 3):
        out(LAMP)


def _two_calculations() -> None:
    with rung(GO):
        math(A * 2, STEP)
        math(STEP + PTR, X)
    with rung(X > 100):
        out(LAMP)


def _two_rungs_in_a_loop() -> None:
    with rung(GO):
        with forloop(2):
            with rung(JAM):
                latch(MOTOR)
            with rung(PE):
                latch(REQUEST)
    with rung(MOTOR, REQUEST):
        out(LAMP)


def _copies_beside_a_call_and_a_return() -> None:
    with rung(GO):
        copy(A, X)
        call("Sub")
    with rung(X > 3, STEP > 3):
        out(LAMP)
    with subroutine("Sub"):
        with rung(JAM):
            copy(PTR, STEP)
            return_early()
        with rung():
            copy(0, X)


#: Rungs with several instructions that lead to the lamp, and the lines below that of the lamp.
SEVERAL: dict[str, tuple[Callable[[], None], list[str]]] = {
    "two copies": (
        _two_copies,
        ["  on  r1: copy(A(5), X), copy(Ptr(1), Step) -- Go(True)"],
    ),
    "a calculation in two steps": (
        _two_calculations,
        ["  on  r1: math((A(5) * 2), Step), math((Step(10) + Ptr(1)), X) -- Go(True)"],
    ),
    "two rungs in a loop": (
        _two_rungs_in_a_loop,
        [
            "  on  r1: forloop(2) -- Go(True)",
            "  off r1: latch(Motor) -- Go(True), *Jam(False)",
            "  off r1: latch(Request) -- Go(True), *PE(False)",
        ],
    ),
    "a call and an early return": (
        _copies_beside_a_call_and_a_return,
        [
            '  on  r1: copy(A(5), X), call("Sub") -- Go(True)',
            "  on  Sub r2: copy(0, X) -- no condition",
            "  off Sub r1: copy(Ptr(1), Step), return_early() -- *Jam(False)",
        ],
    ),
}


@pytest.mark.parametrize("case", SEVERAL)
def test_a_rung_shows_each_instruction_that_leads_to_the_tag(case: str) -> None:
    build, expected = SEVERAL[case]
    plc = run(build, {"Go": True, "A": 5, "Ptr": 1}, {})
    for each in (plc, dump(plc)):
        assert lines(each.why(LAMP))[2:] == expected


def test_the_rungs_of_a_loop_have_their_own_lines() -> None:
    answer = run(_two_rungs_in_a_loop, {"Go": True}).why(MOTOR, REQUEST)
    first = _two_rungs_in_a_loop.__code__.co_firstlineno
    found = {each["instructions"][0]: each["source_line"] for each in answer.to_dict()["rungs"]}
    assert found == {
        "forloop(2)": first + 2,
        "latch(Motor)": first + 3,
        "latch(Request)": first + 5,
    }


COUNT, TOTAL = Int("Count"), Int("Total")


def _loop_of_plain_instructions() -> None:
    table, picked = Block("Q", TagType.INT, 1, 3), Int("Picked")
    with rung(GO), forloop(A) as each:
        copy(table[each.idx + 1], picked)
        with rung(PE):
            break_loop()
        math(X + picked, X)
        with forloop(2):
            math(COUNT + 1, COUNT)
        copy(X, TOTAL)
    with rung(TOTAL > 3, COUNT > 0):
        out(LAMP)


def _loop_lines(**inputs: Any) -> list[str]:
    plc = run(_loop_of_plain_instructions, {"Q1": 4, "Q2": 5, **inputs})
    return [line.split(" -- ")[0] for line in lines(plc.why(LAMP))[2:]]


def test_each_instruction_directly_in_a_loop_has_its_own_entry() -> None:
    plc = run(_loop_of_plain_instructions, {"Q1": 4, "Q2": 5, "Go": True, "A": 2})
    first = _loop_of_plain_instructions.__code__.co_firstlineno
    shown = plc.why(LAMP).to_dict()["rungs"][1:]
    # They stay in the order of the program, though the walk met them in another one.
    assert [(rung["instructions"], rung["source_line"] - first) for rung in shown] == [
        (["forloop(A)"], 2),
        (["copy(Q[(_forloop_idx + 1)], Picked)"], 3),
        (["break_loop()"], 4),
        (["math((X + Picked), X)"], 6),
        (["forloop(2)"], 7),
        (["math((Count + 1), Count)"], 8),
        (["copy(X, Total)"], 9),
    ]
    assert [rung["others"] for rung in shown] == [0] * 7
    assert [rung["writes"] for rung in shown] == [
        ["_forloop_idx"],
        ["Picked"],
        [],
        ["X"],
        ["_forloop_idx2"],
        ["Count"],
        ["Total"],
    ]


@pytest.mark.parametrize(
    ("inputs", "states"),
    [
        ({"Go": True, "A": 2}, ["on", "on", "off", "on", "on", "on", "on"]),
        # The break ends the first pass.  The instructions below it never ran.
        ({"Go": True, "A": 2, "PE": True}, ["on", "on", "on", *["not run"] * 4]),
        ({"Go": True, "A": 0}, ["on", *["not run"] * 6]),
        ({"A": 2}, ["off", *["not run"] * 6]),
    ],
)
def test_an_instruction_of_a_loop_says_if_it_ran(inputs: dict[str, Any], states: list[str]) -> None:
    shown = _loop_lines(**inputs)
    assert [line.split(" r1: ")[0].strip() for line in shown] == states


def test_a_loop_stays_in_one_place_among_other_rungs() -> None:
    def build() -> None:
        with rung(GO), forloop(2):
            with rung(PE):
                latch(LAMP)
            copy(A, X)
            with rung(X > 3):
                latch(LAMP)
        with rung(JAM):
            latch(LAMP)

    answer = run(build, {"Go": True, "Jam": True, "A": 5}).why(LAMP)
    assert [line.split(" -- ")[0] for line in lines(answer)[1:]] == [
        "  on  r1: forloop(2)",
        "  off r1: latch(Lamp)",
        "  on  r1: copy(A(5), X)",
        "  on  r1: latch(Lamp)",
        "  on  r2: latch(Lamp)",
    ]


def test_a_call_in_a_loop_shows_the_loop() -> None:
    def build() -> None:
        with rung(GO), forloop(A):
            call("Sub")
        with subroutine("Sub"), rung(PE):
            latch(LAMP)

    # The count is 0, so the call did not run.
    assert lines(run(build, {"Go": True, "PE": True}).why(LAMP))[1:] == [
        "  not run Sub r1: latch(Lamp) -- PE(True)",
        "  on  r1: forloop(A(0)) -- Go(True)",
        '  not run r1: call("Sub") -- Go(True)',
    ]


def test_writes_holds_only_what_the_rung_can_write() -> None:
    big = Block("Big", TagType.INT, 1, 2000)
    fault = system.fault.division_error

    def build() -> None:
        with rung(), forloop(3) as each:
            with rung(GO):
                latch(MOTOR)
                with branch(PE):
                    latch(REQUEST)
                copy(5, STEP)
            with rung(JAM):
                math(10 / A, X)
            copy(each.idx, big[each.idx + 1])
        with rung(MOTOR, REQUEST, X > 0, fault, big[2] > 0):
            out(LAMP)

    plc = run(build, {"Go": True, "Jam": True, "A": 2})
    shown = plc.why(LAMP).rungs
    assert [(rung.instructions[0].text.split("(")[0], rung.writes) for rung in shown[1:]] == [
        ("forloop", ("_forloop_idx",)),
        ("latch", ("Motor", "Step")),
        ("latch", ("Request",)),
        # The flag leads to the lamp, so the calculation lists it.
        ("math", ("X", "fault.division_error")),
        # Each pass stored in another element.
        ("copy", ("Big1", "Big2", "Big3")),
    ]
    # The heading still finds the rung in the loop that writes a forced tag.
    plc.force(MOTOR, False)
    plc.force(PE, True)
    plc.step()
    assert [line for line in lines(plc.why(LAMP)) if "forced" in line] == [
        "  Motor is forced False: the scan discards every rung write to it",
        "  PE is forced True",
    ]


def _once_in_the_first_pass() -> None:
    with rung(), forloop(3) as each:
        with rung(each.idx == 0), forloop(2):
            copy(5, X)


def _with_a_last_count_of_0() -> None:
    with rung():
        copy(2, COUNT)
    with rung(), forloop(2):
        with rung(), forloop(COUNT):
            copy(5, X)
        copy(0, COUNT)


def _in_a_branch_of_a_rung_in_a_loop() -> None:
    with rung(), forloop(3) as each, rung():
        copy(1, STEP)
        with branch(each.idx == 1), forloop(2):
            copy(5, X)


@pytest.mark.parametrize(
    ("build", "inner", "shown"),
    [
        (
            _once_in_the_first_pass,
            "off forloop(2) -- *_forloop_idx(2) == 0",
            "_forloop_idx(0) == 0",
        ),
        (_with_a_last_count_of_0, "on forloop(Count(0)) -- no condition", "no condition"),
        (
            _in_a_branch_of_a_rung_in_a_loop,
            "off forloop(2) -- *_forloop_idx(2) == 1",
            "_forloop_idx(1) == 1",
        ),
    ],
)
def test_an_instruction_shows_the_last_pass_that_reached_it(
    build: Callable[[], None], inner: str, shown: str
) -> None:
    answer = [
        " ".join(line.replace(" r1:", "").replace(" r2:", "").split())
        for line in lines(run(build, {}).why(X))
    ]
    # The For has its own last pass, which did not reach the copy.
    assert inner in answer
    assert f"on copy(5, X) -- {shown}" in answer


def test_a_loop_in_a_subroutine_shows_each_call() -> None:
    def build() -> None:
        for number in (1, 2):
            with rung():
                copy(number, COUNT)
                call("Sub")
        with subroutine("Sub"), rung(), forloop(2):
            copy(COUNT, X)
            with rung():
                copy(COUNT, X)

    entries = run(build, {}).why(X).to_dict()["rungs"]
    found = [(each["run"], each["reads"][0]["value"]) for each in entries if "X" in each["writes"]]
    assert found == [(1, 1), (2, 2), (1, 1), (2, 2)]


def test_a_rung_has_the_number_of_the_call_that_reached_it() -> None:
    def build() -> None:
        with rung():
            call("Sub")
            copy(1, COUNT)
            call("Sub")
        with subroutine("Sub"):
            with rung(COUNT == 0):
                return_early()
            with rung():
                latch(LAMP)

    entries = run(build, {}).why(LAMP).rungs
    assert [each.run for each in entries if each.label == "Sub r2"] == [2]


_INTS, _BITS, _CHARS = (
    Block("Big", kind, 1, 3000) for kind in (TagType.INT, TagType.BOOL, TagType.CHAR)
)
_FEW, _TEXT = Block("Few", TagType.INT, 1, 3), Block("Text", TagType.CHAR, 1, 3)
_FIXED: dict[str, tuple[Block, Callable[[], Any]]] = {
    "blockcopy": (_INTS, lambda: blockcopy(_FEW.select(1, 3), _INTS.select(100, 102))),
    "fill": (_INTS, lambda: fill(7, _INTS.select(100, 102))),
    "receive": (
        _INTS,
        lambda: receive(
            target=ModbusTcpTarget("peer", "127.0.0.1"),
            remote_start="DS1",
            dest=_INTS.select(100, 102),
            receiving=MOTOR,
            success=REQUEST,
        ),
    ),
    "unpack_to_bits": (_BITS, lambda: unpack_to_bits(Word("Bits"), _BITS.select(100, 115))),
    "shift": (_BITS, lambda: shift(_BITS.select(100, 107)).clock(PE).reset(JAM)),
    "out": (_BITS, lambda: out(_BITS.select(100, 102))),
    "latch": (_BITS, lambda: latch(_BITS.select(100, 102))),
    "reset": (_BITS, lambda: reset(_BITS.select(100, 102))),
    "fill of a text": (_CHARS, lambda: fill("a", _CHARS.select(100, 102))),
    "blockcopy of a text": (
        _CHARS,
        lambda: blockcopy(_TEXT.select(1, 3), _CHARS.select(100, 102)),
    ),
}


@pytest.mark.parametrize("in_a_rung", [False, True])
@pytest.mark.parametrize("name", _FIXED)
def test_an_instruction_leads_only_to_what_it_can_write(name: str, in_a_rung: bool) -> None:
    block, fixed = _FIXED[name]

    def build() -> None:
        with rung(GO), forloop(2) as each:
            window = block.select(each.idx + 1, each.idx + 16)
            if block is _BITS:
                unpack_to_bits(Word("Bits"), window)
            else:
                fill("a" if block is _CHARS else 7, window)
            # The same block and the same rung, but the pointer reaches other elements.
            if in_a_rung:
                with rung():
                    fixed()
            else:
                fixed()

    plc = run(build, {})
    shown = [rung for tag in ("Big1", "Big100") for rung in plc.why(tag).rungs]
    # The For and the pointer have the index in their text.
    of_fixed = [each for each in shown if "forloop" not in each.instructions[0].text]
    assert [each.leads_to[0] for each in of_fixed] == ["Big100"]
    assert "Big100" in of_fixed[0].writes
    assert "Big1" not in of_fixed[0].writes


@pytest.mark.parametrize("in_a_loop", [False, True])
def test_a_pointer_that_moved_on_still_shows(in_a_loop: bool) -> None:
    """The value came from a pointer, and the rung is off now."""
    load, at = Bool("Load", external=True), Int("At", external=True)

    def build() -> None:
        with rung(load):
            with forloop(1) if in_a_loop else nullcontext():
                copy(1, _INTS[40])
                copy(7, _INTS[at + 0])

    plc = run(build, {"Load": True, "At": 40})
    plc.patch({"Load": False, "At": 3})
    plc.step()

    answer = str(plc.why("Big40"))
    assert "copy(1, Big40)" in answer
    assert "copy(7, Big[" in answer


def test_a_pointer_past_its_bounds_still_shows() -> None:
    load, at = Bool("Load", external=True), Int("At", min=1, max=20)
    free = Int("Free")

    def build() -> None:
        with rung():
            copy(40, at)
        with rung(load):
            copy(1, _INTS[40])
            copy(7, _INTS[at])
            copy(9, _INTS[free])

    with pytest.warns(UserWarning, match="At=40"):
        plc = run(build, {"Load": True})
        plc.patch({"Load": False})
        plc.step()

    answer = str(plc.why("Big40"))
    assert "copy(7, Big[At(40)])" in answer
    assert "copy(40, At)" in answer


def test_each_pointer_writes_only_what_it_stored() -> None:
    def build() -> None:
        with rung(), forloop(2) as each:
            copy(7, _INTS[each.idx + 1])
            copy(8, _INTS[each.idx + 100])

    plc = run(build, {})
    pointers = plc.why("Big1").rungs[1:]
    assert [each.writes for each in pointers] == [("Big1", "Big2"), ("Big100", "Big101")]


def test_a_pointer_outside_its_block_still_lists_the_asked_tag() -> None:
    at = Int("At", external=True)

    def build() -> None:
        with rung(GO):
            copy(7, _INTS[at])

    plc = run(build, {"Go": True, "At": 3})
    plc.patch({"At": 0})
    plc.step()

    (shown,) = plc.why("Big3").rungs
    assert (shown.powered, shown.writes) == (True, ("Big3",))


def test_two_asked_tags_can_share_a_rung() -> None:
    def build() -> None:
        with rung(GO):
            latch(MOTOR)
            copy(A, X)
            latch(LAMP)

    answer = run(build, {"Go": True}).why(MOTOR, LAMP)
    assert lines(answer)[2:] == ["  on  r1: latch(Motor), latch(Lamp) and 1 more -- Go(True)"]
    (shown,) = answer.to_dict()["rungs"]
    assert (shown["instructions"], shown["others"]) == (["latch(Motor)", "latch(Lamp)"], 1)
    assert shown["leads_to"] == ["Motor", "Lamp"]


def test_a_block_copy_shows_the_element_that_leads_to_the_tag_first() -> None:
    source, dest = Block("Src", TagType.INT, 1, 20), Block("Dst", TagType.INT, 1, 20)

    def build() -> None:
        with rung():
            blockcopy(source.select(1, 20), dest.select(1, 20))
        with rung(dest[17] > 3):
            out(LAMP)

    text = lines(run(build, {"Src17": 9}).why(LAMP))[2]
    assert "; reads Src17(9), Src1(0), Src2(0)," in text


def test_a_choice_label_can_be_the_name_of_a_tag() -> None:
    def build() -> None:
        with rung(STEP == Int("FILL")):
            out(LAMP)

    plc = run(build, {"Step": 1, "FILL": 1})
    assert lines(plc.why(LAMP))[1] == "  on  r1: out(Lamp) -- Step(FILL) == FILL(1)"


def test_each_call_of_a_subroutine_has_its_entry() -> None:
    def build() -> None:
        with rung(GO):
            call("Sub")
        with rung():
            call("Sub")
        with subroutine("Sub"):
            with rung(rise(PE)):
                latch(LAMP)

    plc = run(build, {}, {"Go": True, "PE": True})
    calls = ['  on  r1: call("Sub") -- Go(True)', '  on  r2: call("Sub") -- no condition']
    assert lines(plc.why(LAMP)) == [
        "Lamp = True  [why]",
        "  on  Sub r1: latch(Lamp) -- rise(PE(True))",
        "  off Sub r1: latch(Lamp) -- *rise(PE(True))",
        *calls,
    ]


def test_the_dict_tells_two_calls_of_a_subroutine_apart() -> None:
    def build() -> None:
        with rung(GO):
            call("Sub")
        with rung(JAM):
            call("Sub")
        with subroutine("Sub"):
            with rung(REQUEST):
                latch(LAMP)
            with rung():
                latch(REQUEST)

    answer = run(build, {"Go": True, "Jam": True}).why(LAMP).to_dict()
    entries = [each for each in answer["rungs"] if each["label"] == "Sub r1"]
    assert sorted((each["run"], each["powered"]) for each in entries) == [(1, False), (2, True)]


def test_a_rung_that_the_scan_did_not_run_comes_last() -> None:
    def build() -> None:
        with rung(GO):
            call("Fill")
        with rung(STOP, JAM):
            reset(LAMP)
        with subroutine("Fill"):
            with rung(PE):
                latch(LAMP)

    # The rung in Fill has a contact that passes power, and the reset has none.
    plc = run(build, {"PE": True})
    expected = [
        "Lamp = False  [why]",
        "  off r2: reset(Lamp) -- *Stop(False), *Jam(False)",
        "  not run Fill r1: latch(Lamp) -- PE(True)",
        '  off r1: call("Fill") -- *Go(False)',
    ]
    assert lines(plc.why(LAMP)) == expected
    assert lines(dump(plc).why(LAMP)) == expected


def test_an_immediate_contact_says_so() -> None:
    def build() -> None:
        with rung(immediate(GO), ~immediate(STOP), rise(immediate(PE))):
            out(LAMP)

    assert lines(run(build, {"Go": True}).why(LAMP))[1] == (
        "  off r1: out(Lamp) --"
        " immediate(Go(True)), ~immediate(Stop(False)), *rise(immediate(PE(False)))"
    )


def test_a_pointer_into_a_large_block_says_where_it_stores() -> None:
    big = Block("Big", TagType.INT, 1, 2000)

    def build() -> None:
        with rung(GO):
            copy(A, big[PTR])
        with rung(big[5] > 3):
            out(LAMP)

    plc = run(build, {"Go": True, "A": 7, "Ptr": 5})
    assert [rung.writes for rung in plc.why(LAMP).rungs] == [("Lamp",), ("Big5",)]
    # The pointer aims at another element, and the rung can still write the one asked about.
    plc.patch({"Go": False, "Ptr": 9})
    plc.step()
    assert plc.why(LAMP).rungs[1].writes == ("Big5", "Big9")


def test_a_long_answer_is_cut_in_the_text_only() -> None:
    alarms = [Bool(f"Alm{i}") for i in range(1, 21)]

    def build() -> None:
        for number, alarm in enumerate(alarms, start=1):
            with rung(Bool(f"Al{number}", external=True)):
                latch(alarm)
        with rung(PE):
            for alarm in alarms:
                reset(alarm)
        with rung(Or(*alarms)):
            out(LAMP)
        with rung(GO, ~LAMP):
            out(MOTOR)

    answer = run(build, {"Go": True}).why(MOTOR)
    assert len(answer.rungs) == 23
    assert {f"Al{i}" for i in range(1, 21)} <= set(answer.tags())
    text = lines(answer)
    assert len(text) == 16
    assert text[2].endswith("*Alm7(False), *Alm8(False), and 12 more)")
    assert text[-1] == (
        "  and 9 more rungs for Alm12, Alm13, Alm14, Alm15, Alm16, Alm17, Alm18, Alm19, and 1 more:"
        " r12, r13, r14, r15, r16, r17, r18, r19, and 1 more"
    )

    # The contact that decides a long row comes first.
    answer = run(build, {"Go": True, "Al13": True}).why(LAMP)
    assert "Or(Alm13(True), *Alm1(False)," in lines(answer)[1]


def test_a_dump_does_not_know_a_clock() -> None:
    def build() -> None:
        with rung(GO, system.sys.clock_1s):
            out(LAMP)

    plc = run(build, {"Go": True})
    assert lines(plc.why(LAMP))[1] == "  off r1: out(Lamp) -- Go(True), *sys.clock_1s(False)"
    answer = dump(plc).why(LAMP)
    assert lines(answer) == [
        "Lamp = False, depends on a value not in the dump  [why]",
        "  (? = cannot tell)",
        "  ?   r1: out(Lamp) -- Go(True), ?sys.clock_1s(not in the dump)",
    ]
    assert answer.rungs[0].powered is None
    assert not answer.asked[0].known


def test_a_dump_does_not_know_whether_a_clock_skipped_a_rung() -> None:
    def build() -> None:
        with rung(GO):
            call("Sub")
        with subroutine("Sub"):
            with rung(system.sys.scan_counter > 2):
                return_early()
            with rung(PE):
                out(LAMP)

    plc = run(build, {"Go": True, "PE": True})
    assert lines(plc.why(LAMP))[1] == "  on  Sub r2: out(Lamp) -- PE(True)"
    assert lines(dump(plc).why(LAMP))[2:] == [
        "  ?   Sub r2: out(Lamp) -- PE(True)",
        '  on  r1: call("Sub") -- Go(True)',
        "  ?   Sub r1: return_early() -- ?sys.scan_counter(not in the dump) > 2",
    ]


def test_a_dump_that_does_not_last_says_so() -> None:
    plc = run(sealed_motor, *push("Go"))
    assert lines(dump(plc, Stop=True).why(MOTOR)) == [
        "Motor = True  [why]",
        "  these values do not last: one scan from them stores Motor = False",
        "  off r1: out(Motor) -- Or(*Go(False), Motor(True)), *~Stop(True)",
    ]


def test_an_edge_that_no_scan_looked_at_is_unknown() -> None:
    def build() -> None:
        with rung(GO):
            call("Sub")
        with subroutine("Sub"):
            with rung(rise(PE)):
                latch(LAMP)
            with rung(fall(PE)):
                reset(LAMP)

    plc = run(build, {"PE": True})
    # An input that is on did not just turn off.
    expected = [
        "  not run Sub r1: latch(Lamp) -- ?rise(PE(True))",
        "  not run Sub r2: reset(Lamp) -- *fall(PE(True))",
        '  off r1: call("Sub") -- *Go(False)',
    ]
    assert lines(plc.why(LAMP))[1:] == expected
    assert lines(dump(plc).why(LAMP))[1:] == expected


def test_a_dump_shows_the_time_that_turned_a_contact_on() -> None:
    def build() -> None:
        with rung(GO):
            on_delay(TIMER, 50)
        with rung(TIMER.Acc >= 30):
            out(LAMP)

    # The PLC has counted 20 ms, and the scan from the dump counts 10 more.
    plc = run(build, {"Go": True}, {})
    assert lines(dump(plc).why(LAMP)) == [
        "Lamp = False  [why]",
        "  these values do not last: one scan from them stores T_Acc = 30, Lamp = True",
        "  on  r2: out(Lamp) -- T.Acc(30) >= 30",
        "  on  r1: on_delay(T, preset=50) -- Go(True); reads T.Acc(20)",
    ]


def _tank(calls: list[bool]) -> Callable[[], None]:
    """A function that keeps the level of a tank, and a rung that stops the pump."""

    def fill(pump: bool) -> dict[str, Any]:
        calls.append(pump)
        return {"level": 10 * sum(calls)}

    def build() -> None:
        with rung():
            run_function(fill, ins={"pump": MOTOR}, outs={"level": X})
        with rung(GO, ~LAMP):
            out(MOTOR)
        with rung(X >= 30):
            out(LAMP)

    return build


PRESENT = "  why() cannot repeat a scan here, so it reads the rungs with the present values"


@pytest.mark.parametrize("scans", [3, 60])
@pytest.mark.parametrize("history", [None, 0])
def test_why_calls_no_function_that_keeps_state(scans: int, history: int | None) -> None:
    calls: list[bool] = []
    with Program(strict=False) as logic:
        _tank(calls)()
    plc = PLC(logic, dt=0.01, history=history)
    plc.patch({"Go": True})
    plc.run(scans)
    level, full, called = plc.state.tags["X"], plc.state.tags["Lamp"], len(calls)
    # A fork and a reloaded program do not know what the function returned in the last scan.
    reloaded = PLC(logic, dt=0.01, initial_state=plc.state)
    for each, ran in ((plc, True), (dump(plc), True), (plc.fork(), False), (reloaded, False)):
        answer = each.why(LAMP)
        # The rung read the level that the last call returned, and not that of one more call.
        assert (answer.ran, answer.rungs[0].powered) == (ran, full)
        assert (PRESENT in str(answer)) is not ran
        assert f"X({level}) >= 30" in str(answer)
        assert "run_function(X) -- no condition; reads Motor(" in str(answer)
    assert len(calls) == called


def _counting(calls: list[int]) -> Callable[..., dict[str, Any]]:
    def count(*_enabled: bool) -> dict[str, Any]:
        calls.append(len(calls) + 1)
        return {"n": calls[-1]}

    return count


def _in_a_loop(count: Any) -> None:
    with rung(), forloop(2):
        run_function(count, outs={"n": X})


def _in_a_subroutine_called_twice(count: Any) -> None:
    with subroutine("Sub"), rung():
        run_function(count, outs={"n": X})
    for _ in range(2):
        with rung():
            call("Sub")


def _in_a_rung(instruction: Callable[[Any], Any]) -> Callable[[Any], None]:
    def build(count: Any) -> None:
        with rung(GO):
            instruction(count)

    return build


#: Places for a function that returns how often it was called.
CALLS: dict[str, Callable[[Any], None]] = {
    "run_function": _in_a_rung(lambda f: run_function(f, outs={"n": X})),
    "one shot": _in_a_rung(lambda f: run_function(f, outs={"n": X}, oneshot=True)),
    "run_enabled_function": _in_a_rung(lambda f: run_enabled_function(f, outs={"n": X})),
    "no outputs": _in_a_rung(lambda f: run_function(f)),
    "a pointer": _in_a_rung(
        lambda f: run_function(f, outs={"n": Block("N", TagType.INT, 1, 3)[PTR]})
    ),
    "a loop": _in_a_loop,
    "a subroutine": _in_a_subroutine_called_twice,
}


@pytest.mark.parametrize("place", ["a loop", "a subroutine"])
def test_a_dump_does_not_know_each_result_of_a_function_that_ran_twice(place: str) -> None:
    first, second = Int("First"), Int("Second")
    calls: list[int] = []
    count = _counting(calls)
    with Program(strict=False) as logic:
        if place == "a loop":
            seen = Block("Seen", TagType.INT, 1, 2)
            first = seen[1]
            with rung(), forloop(2) as i:
                run_function(count, outs={"n": X})
                copy(X, seen[i.idx + 1])
        else:
            with subroutine("Sub"), rung():
                run_function(count, outs={"n": X})
            for result in (first, second):
                with rung():
                    call("Sub")
                    copy(X, result)
        with rung(first == 1):
            out(LAMP)
    plc = PLC(logic, dt=0.01)
    plc.step()
    assert (plc.state.tags["Lamp"], plc.state.tags["X"], len(calls)) == (True, 2, 2)
    # X holds the second result only, so a scan from the dump would turn the lamp off.
    for each, ran in ((plc, True), (dump(plc), False)):
        answer = each.why(LAMP)
        assert (answer.ran, answer.rungs[0].powered) == (ran, True)
        assert (PRESENT in str(answer)) is not ran
    assert len(calls) == 2


@pytest.mark.parametrize("place", CALLS)
def test_why_shows_what_a_function_returned_before_a_rung_replaced_it(place: str) -> None:
    calls: list[int] = []

    def build() -> None:
        CALLS[place](_counting(calls))
        with rung(X > 2):
            latch(LAMP)
            copy(0, X)

    plc = run(build, {"Go": True, "Ptr": 2}, {}, {})
    called = len(calls)
    read = called if place in ("run_function", "run_enabled_function", "a loop") else 0
    read = {"one shot": 1, "a subroutine": called}.get(place, read)
    answer = plc.why(LAMP)
    assert answer.ran
    assert f"{'on ' if read > 2 else 'off'} r{len(plc._logic)}: latch(Lamp)" in str(answer)
    assert f"X({read}) > 2" in str(answer)
    from_a_dump = dump(plc).why(LAMP)
    # A dump cannot say what the function returned, because the last rung can clear it.
    assert from_a_dump.ran is (place == "no outputs")
    assert len(calls) == called


def _limited(function: Any) -> None:
    with rung():
        run_function(function, ins={"a": A}, outs={"n": X})
    with rung(X > 100):
        copy(100, X)
    with rung(X >= 100):
        out(LAMP)


def _never_negative(function: Any) -> None:
    with rung():
        run_function(function, ins={"a": A}, outs={"n": X})
    with rung(X < 0):
        copy(0, X)
    with rung(X >= 0):
        out(LAMP)


def _consumed(function: Any) -> None:
    with rung():
        run_function(function, ins={"a": A}, outs={"n": X})
    with rung(X == 10):
        latch(LAMP)
        copy(0, X)


def _double(a: int) -> dict[str, int]:
    return {"n": a * 2}


#: Rungs that change a function's result, the input, and the line of the rung that does it.
CHANGED = {
    "a limit": (_limited, 250, "  on  r2: copy(100, X) -- X(500) > 100"),
    "no negative": (_never_negative, -4, "  on  r2: copy(0, X) -- X(-8) < 0"),
    "a command": (_consumed, 5, "  on  r2: latch(Lamp), copy(0, X) -- X(10) == 10"),
}


@pytest.mark.parametrize("case", CHANGED)
def test_a_rung_that_changes_the_result_of_a_function_was_on(case: str) -> None:
    build, value, expected = CHANGED[case]
    kept: list[int] = []

    def keeps(a: int) -> dict[str, int]:
        kept.append(a)
        return {"n": a * 2}

    plain = run(lambda: build(_double), {"A": value}, {})
    keeping = run(lambda: build(keeps), {"A": value}, {})
    for each in (plain, dump(plain), keeping):
        answer = each.why(LAMP)
        assert answer.ran
        assert expected in lines(answer)
    assert not dump(keeping).why(LAMP).ran
    assert len(kept) == 2


def test_why_uses_the_result_as_it_was_returned() -> None:
    held = {"n": 0}

    def count() -> dict[str, int]:
        held["n"] += 1
        return held

    def build() -> None:
        with rung():
            run_function(count, outs={"n": X})
        with rung(X > 2):
            latch(LAMP)

    plc = run(build, {}, {})
    held["n"] = 9
    assert "  off r2: latch(Lamp) -- *X(2) > 2" in lines(plc.why(LAMP))


def test_why_after_a_compiled_run_shows_the_scan_that_ran() -> None:
    def build() -> None:
        with rung():
            run_function(_double, ins={"a": A}, outs={"n": X})
        with rung(GO):
            on_delay(TIMER, 20, "sec")
        with rung(rise(TIMER.Done), GO):
            latch(MOTOR)
        with rung(STOP):
            reset(MOTOR)
        with rung(X > 3, system.sys.clock_1s):
            out(LAMP)

    with Program(strict=False) as logic:
        build()
    plc = PLC(logic, dt=0.01)
    plc.patch({"Go": True, "A": 5})
    plc.run_until(MOTOR)
    assert "  on  r3: latch(Motor) -- rise(T.Done(True)), Go(True)" in lines(plc.why(MOTOR))
    for seconds in (10.3, 60.7, 600.6):
        plc.run_for(seconds)
        on = plc.state.tags["Lamp"]
        answer = plc.why(LAMP)
        assert answer.ran
        assert lines(answer)[0] == f"Lamp = {on}  [why]"
        assert f"X(10) > 3, {'' if on else '*'}sys.clock_1s({on})" in str(answer)


@pytest.mark.parametrize("interval", [1, 5])
def test_a_plc_that_keeps_little_history_shows_its_last_scan(interval: int) -> None:
    calls: list[int] = []

    def build() -> None:
        with rung():
            run_function(_counting(calls), outs={"n": X})
        with rung(GO, X > 3):
            out(LAMP)

    with Program(strict=False) as logic:
        build()
    plc = PLC(logic, dt=0.01, history=0, checkpoint_interval=interval)
    plc.patch({"Go": True})
    for scan in range(1, 40):
        plc.step()
        answer = plc.why(LAMP)
        assert answer.ran
        assert f"X({scan}) > 3" in str(answer)
    assert len(calls) == 39


def test_a_reloaded_plc_knows_its_clocks() -> None:
    def build() -> None:
        with rung(GO, system.sys.clock_1s, system.sys.scan_counter > 3):
            out(LAMP)

    plc = run(build, {"Go": True}, *[{}] * 60)
    on = plc.state.tags["Lamp"]
    assert plc._program is not None
    answer = PLC(plc._program, dt=0.01, initial_state=plc.state).why(LAMP)
    assert not answer.ran
    assert "not in the dump" not in str(answer)
    assert answer.rungs[0].powered is on


def test_why_answers_when_a_pointer_no_longer_fits() -> None:
    def build() -> None:
        with rung():
            run_function(lambda: {"n": 2}, outs={"n": STEP})
        with rung():
            run_function(lambda: {"n": 7}, outs={"n": Block("N", TagType.INT, 1, 3)[STEP]})
        with rung(X == 0):
            out(LAMP)
        with rung():
            copy(0, STEP)

    plc = run(build, {}, {})
    for each in (plc, plc.fork(), dump(plc)):
        assert "r3: out(Lamp) -- X(0) == 0" in str(each.why(LAMP))


def test_a_long_rung_shows_the_instruction_behind_the_contact_that_is_off() -> None:
    source, dest = Block("In", TagType.BOOL, 1, 30), Block("Reg", TagType.BOOL, 1, 30)

    def build() -> None:
        with rung():
            for at in range(1, 31):
                copy(source[at], dest[at])
        with rung(*(dest[at] for at in range(1, 31))):
            out(LAMP)

    plc = run(build, {f"In{at}": at != 25 for at in range(1, 31)})
    line = lines(plc.why(LAMP))[2]
    assert line.startswith("  on  r1: copy(In25(False), Reg25), copy(In1(True), Reg1), ")
    assert " and 22 more -- " in line


def test_tags_that_the_last_scan_did_not_store_show_the_present_values() -> None:
    plc = run(sealed_motor, {"Go": True})
    plc._edit_tip_tags({"Motor": False})
    answer = plc.why(MOTOR)
    assert not answer.ran
    assert lines(answer)[-1] == "  on  r1: out(Motor) -- Or(Go(True), *Motor(False)), ~Stop(False)"


def test_a_plc_made_from_a_list_of_rungs_shows_the_present_values() -> None:
    with Program(strict=False) as logic:
        sealed_motor()
    plc = PLC(list(logic.rungs), dt=0.01)
    plc.patch({"Go": True})
    plc.step()
    answer = plc.why(MOTOR)
    assert not answer.ran
    assert lines(answer)[-1] == "  on  r1: out(Motor) -- Or(Go(True), Motor(True)), ~Stop(False)"


def test_a_rung_in_a_loop_shows_its_last_pass() -> None:
    def build() -> None:
        with rung(GO):
            with forloop(2):
                with rung(~LAMP, PE):
                    latch(LAMP)

    # The first pass turned the lamp on.
    assert lines(run(build, {"Go": True, "PE": True}).why(LAMP))[1:] == [
        "  on  r1: forloop(2) -- Go(True)",
        "  off r1: latch(Lamp) -- Go(True), *~Lamp(True), PE(True)",
    ]


def test_a_break_that_can_skip_a_rung_is_shown() -> None:
    def build() -> None:
        with rung(GO):
            with forloop(2):
                with rung(JAM):
                    break_loop()
                with rung(PE):
                    latch(LAMP)

    assert lines(run(build, {"Go": True, "PE": True, "Jam": True}).why(LAMP))[1:] == [
        "  on  r1: forloop(2) -- Go(True)",
        "  on  r1: break_loop() -- Go(True), Jam(True)",
        "  not run r1: latch(Lamp) -- Go(True), PE(True)",
    ]


def test_a_stopped_plc_says_so() -> None:
    plc = run(sealed_motor, *push("Go"))
    plc.stop()
    answer = plc.why(MOTOR)
    assert answer.stopped
    assert lines(answer)[0] == "Motor = True  [why]  (the PLC is in STOP)"


def test_two_tags_share_one_answer() -> None:
    answer = run(latched_motor, {"Go": True}).why(MOTOR, "Request")
    assert [each.tag_name for each in answer.asked] == ["Motor", "Request"]
    assert [rung.label for rung in answer.rungs] == ["r2", "r3", "r1"]
    assert lines(answer)[:2] == ["Motor = True  [why]", "Request = True"]


def test_an_earlier_scan_shows_its_own_values() -> None:
    plc = run(latched_motor, {"Go": True}, {"Go": False, "Jam": True}, {"Stop": True})
    plc.force(MOTOR, True)
    plc.stop()
    assert str(plc.why(MOTOR, REQUEST, scan=2)).splitlines() == [
        "Motor = True at scan 2  [why]",
        "Request = True",
        "  (* = passes no power)",
        "  off r2: latch(Motor) -- Request(True), *~Jam(True)",
        "  off r3: reset(Request), reset(Motor) -- *Stop(False)",
        "  off r1: latch(Request) -- *Go(False)",
    ]
    answer = plc.why(MOTOR, scan=1).to_dict()
    assert answer["effect"] == {"tag": "Motor", "scan": 1, "from": None, "to": True}
    assert (answer["stopped"], answer["force_pending"]) == (False, {})


def test_the_last_scan_can_be_named() -> None:
    plc = run(sealed_motor, *push("Go"))
    plc.force(MOTOR, False)
    plc.stop()
    named, plain = str(plc.why(MOTOR, scan=2)), str(plc.why(MOTOR))
    assert named.startswith("Motor = True at scan 2  [why]  (the PLC is in STOP)\n")
    assert named.replace(" at scan 2", "") == plain


def test_an_earlier_scan_has_the_forces_that_it_held() -> None:
    plc = run(_relay, {})
    plc.force(MOTOR, True)
    plc.step()
    plc.unforce(MOTOR)
    plc.step()
    found = [plc.why(MOTOR, scan=scan) for scan in (1, 2, 3)]
    assert [each.forced for each in found] == [{}, {"Motor": True}, {}]
    assert [each.force_pending for each in found] == [{}, {}, {}]


def test_an_earlier_scan_reads_the_clock_of_its_time() -> None:
    def build() -> None:
        with rung(system.rtc.minute == 30):
            out(LAMP)

    plc = run(build)
    plc.set_rtc(datetime(2026, 1, 1, 7, 30))
    plc.step()
    plc.set_rtc(datetime(2026, 1, 1, 7, 45))
    plc.step()
    assert "*rtc.minute(45) == 30" in str(plc.why(LAMP))
    assert "on  r1: out(Lamp) -- rtc.minute(30) == 30" in str(plc.why(LAMP, scan=1))
    # A list of rungs cannot repeat a scan.  The clock still belongs to it.
    assert plc._program is not None
    rungs = PLC(list(plc._program.rungs), dt=0.01)
    rungs.set_rtc(datetime(2026, 1, 1, 7, 30))
    rungs.step()
    rungs.set_rtc(datetime(2026, 1, 1, 7, 45))
    rungs.step()
    answer = rungs.why(LAMP, scan=1)
    assert not answer.ran
    assert "on  r1: out(Lamp) -- rtc.minute(30) == 30" in str(answer)


def test_an_earlier_scan_does_not_call_a_function_that_keeps_state() -> None:
    calls: list[bool] = []
    with Program(strict=False) as logic:
        _tank(calls)()
    for source in (logic, list(logic.rungs)):
        plc = PLC(source, dt=0.01, cache=0)
        plc.patch({"Go": True})
        levels = {}
        for scan in range(1, 61):
            plc.step()
            levels[scan] = plc.state.tags["X"]
        called = len(calls)
        for each in (plc, plc.fork()):
            answer = each.why(LAMP, scan=50)
            assert not answer.ran
            assert str(answer).splitlines()[1] == (
                "  why() cannot repeat this scan, so it reads the rungs with the values after it"
            )
            assert f"X({levels[50]}) >= 30" in str(answer)
            # The history dropped this state.  Only the function could bring it back.
            with pytest.raises(ValueError, match="scan 5. .* The scans from 40 on are still"):
                each.why(LAMP, scan=5)
        assert len(calls) == called


def test_why_says_which_scans_it_can_show() -> None:
    plc = run(sealed_motor, *[{}] * 5)
    for scan in (-1, 0, 6):
        with pytest.raises(ValueError, match=f"can show scans 1 to 5, got scan {scan}$"):
            plc.why(MOTOR, scan=scan)
    wrong: list[Any] = [True, 2.0, "2"]
    for each in wrong:
        with pytest.raises(TypeError, match="scan must be an int or None"):
            plc.why(MOTOR, scan=each)
    for new in (run(sealed_motor), dump(plc)):
        with pytest.raises(ValueError, match="has not run one yet"):
            new.why(MOTOR, scan=0)
    assert plc._program is not None
    short = PLC(plc._program, dt=0.01, history=0, checkpoint_interval=5)
    for _ in range(23):
        short.step()
    oldest = short.history.oldest_scan_id
    assert oldest > 0
    assert short.why(MOTOR, scan=oldest + 1).ran
    # The state before the oldest one is gone, so that scan cannot run again.
    with pytest.raises(ValueError, match=f"can show scans {oldest + 1} to 23, got scan {oldest}$"):
        short.why(MOTOR, scan=oldest)


def test_why_needs_a_tag() -> None:
    plc = run(sealed_motor, {})
    with pytest.raises(ValueError, match="at least one tag"):
        plc.why()


def test_the_dict_holds_each_contact() -> None:
    def build() -> None:
        with rung(immediate(GO), ~STOP, A > 3, rise(PE)):
            out(LAMP)

    answer = run(build, {"Go": True, "A": 5}).why(LAMP).to_dict()
    assert json.loads(json.dumps(answer)) == answer
    assert answer["mode"] == "why"
    assert answer["effect"] == {"tag": "Lamp", "scan": 1, "from": None, "to": False}
    (shown,) = answer["rungs"]
    assert shown["source_file"].endswith("test_why.py")
    assert (shown["subroutine"], shown["powered"], shown["writes"]) == (None, False, ["Lamp"])

    def contact(kind: str, tag: str, value: Any, on: bool, **more: Any) -> dict[str, Any]:
        entry = {"kind": kind, "operands": [tag], "operator": None, "immediate": False}
        return {**entry, "tags": [tag], "values": [value], "known": True, "on": on, **more}

    assert shown["contacts"] == [
        contact("no", "Go", True, True, immediate=True),
        contact("nc", "Stop", False, True),
        contact("compare", "A", 5, True, operands=["A", "3"], operator=">"),
        contact("rise", "PE", False, False),
    ]


def test_the_dict_holds_the_printed_lines() -> None:
    plc = run(parts_counter, *push("PE") * 2)
    answer = plc.why(LAMP).to_dict()
    assert answer["heading"] == ["Lamp = False  [why]", "(* = passes no power)"]
    assert [(rung["label"], rung["lines"]) for rung in answer["rungs"]] == [
        ("r2", ["out(Lamp)", "*Ct.Done(False)"]),
        (
            "r1",
            ["count_up(Ct, preset=3)", "*PE(False)", "reset: *Stop(False)", "reads Ct.Acc(2)"],
        ),
    ]
    assert plc.why(PE).to_dict()["heading"] == ["PE = False  [why]", "no rung writes it"]


# ---------------------------------------------------------------------------
# Forces
# ---------------------------------------------------------------------------


def _relay() -> None:
    with rung(GO):
        out(REQUEST)
    with rung(REQUEST):
        out(MOTOR)


def test_a_forced_tag_says_that_the_rungs_do_not_count() -> None:
    plc = run(_relay)
    plc.force(GO, True)
    plc.force(REQUEST, False)
    plc.step()
    answer = plc.why(MOTOR)
    assert answer.forced == {"Request": False, "Go": True}
    assert lines(answer) == [
        "Motor = False  [why]",
        "  Request is forced False: the scan discards every rung write to it",
        "  Go is forced True",
        "  off r2: out(Motor) -- *Request(False)",
        "  on  r1: out(Request) -- Go(True)",
    ]


def test_a_force_that_no_scan_has_applied_is_pending() -> None:
    plc = run(_relay, {})
    plc.force(MOTOR, True)
    answer = plc.why(MOTOR)
    assert (answer.forced, answer.force_pending) == ({}, {"Motor": True})
    assert lines(answer)[1] == "  Motor is forced True from the next scan"


def test_a_force_on_another_tag_is_left_out() -> None:
    plc = run(_relay)
    plc.force(JAM, True)
    plc.step()
    assert "forced" not in str(plc.why(MOTOR))


# ---------------------------------------------------------------------------
# Back-propagation
# ---------------------------------------------------------------------------


def test_back_propagation_infers_the_source() -> None:
    from pyrung.core.analysis.reverse_edges import back_propagate_value, build_reverse_edge_map

    raw, scaled, copied = Int("Raw"), Int("Scaled"), Int("Copied")
    with Program() as logic:
        with rung():
            math(raw + 10, scaled)
        with rung():
            copy(raw, copied)
    edges = build_reverse_edge_map(logic)
    assert back_propagate_value(edges, "Scaled", 42)["Raw"] == 32
    assert back_propagate_value(edges, "Copied", 99)["Raw"] == 99
