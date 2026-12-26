"""The reasons of why(): for each rung of an answer, the asked tag or the rung that led to it.

The programs of test_why.py are checked with ``check_reasons``, which reads only the other data of
an answer.  test_why_agrees_with_the_scans.py does the same with generated programs.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from pyrung import (
    Block,
    Bool,
    Int,
    Or,
    TagType,
    branch,
    break_loop,
    call,
    copy,
    count_up,
    end_early,
    forloop,
    latch,
    math,
    on_delay,
    out,
    reset,
    return_early,
    rise,
    rung,
    subroutine,
)
from pyrung.core.analysis.causal import LiveRungs
from pyrung.core.system_points import system
from tests.core import test_why
from tests.core.test_why import (
    COUNTER,
    GO,
    JAM,
    LAMP,
    MOTOR,
    PE,
    PTR,
    REQUEST,
    STEP,
    STOP,
    TIMER,
    A,
    X,
    dump,
    run,
)

from .test_why_agrees_with_the_scans import check_reasons

READY, AUTO = Bool("Ready"), Bool("Auto")


def reasons(answer: LiveRungs) -> list[tuple[str, list[dict[str, Any]]]]:
    """Return the label and the reasons of each rung, without the keys that say nothing."""
    data = answer.to_dict()
    assert json.loads(json.dumps(data)) == data
    return [
        (
            each["label"],
            [{k: v for k, v in r.items() if k == "on" or v} for r in each["reasons"]],
        )
        for each in data["rungs"]
    ]


def told(answer: LiveRungs) -> list[str]:
    """Return the label of each printed rung with its reason."""
    every = [each for each in str(answer).splitlines() if each.endswith("]") and " -- " in each]
    return [each.split(":")[0].split()[-1] + each[each.rindex("    [") + 3 :] for each in every]


def asked(tag: str) -> dict[str, Any]:
    return {"use": "asked", "tag": tag, "on": None}


def contact(at: int, tag: str, on: bool | None) -> dict[str, Any]:
    use = {"use": "contact", "tag": tag, "on": on}
    return use | {"rungs": [at]}


def _motor() -> None:
    with rung(GO):
        out(READY)
    with rung(PE):
        out(AUTO)
    with rung(READY, AUTO, STOP):
        out(MOTOR)


def test_a_contact_that_passes_power() -> None:
    answer = run(_motor, {"Go": True, "PE": True}).why(MOTOR)
    assert reasons(answer) == [
        ("r3", [asked("Motor")]),
        ("r1", [contact(0, "Ready", True)]),
        ("r2", [contact(0, "Auto", True)]),
    ]
    assert told(answer) == ["r3 [writes Motor]", "r1 [for Ready in r3]", "r2 [for Auto in r3]"]


def test_a_contact_that_passes_none() -> None:
    answer = run(_motor, {"PE": True}).why(MOTOR)
    assert reasons(answer)[1:] == [
        ("r1", [contact(0, "Ready", False)]),
        ("r2", [contact(0, "Auto", True)]),
    ]
    assert told(answer)[1:] == ["r1 [for *Ready in r3]", "r2 [for Auto in r3]"]


def test_a_contact_that_a_dump_does_not_know() -> None:
    def build() -> None:
        with rung(system.sys.clock_1s):
            out(READY)
        with rung(READY):
            out(LAMP)

    answer = dump(run(build, {})).why(LAMP)
    assert reasons(answer)[1] == ("r1", [contact(0, "Ready", None)])
    assert told(answer)[1] == "r1 [for ?Ready in r2]"


def test_a_pin_and_a_value() -> None:
    def build() -> None:
        with rung(GO):
            out(READY)
        with rung(GO):
            copy(A, X)
        with rung(PE):
            count_up(COUNTER, X).reset(READY)

    answer = run(build, {}).why(COUNTER.Done)
    pin = {"use": "pin", "rungs": [0], "tag": "Ready", "pin": "reset", "on": False}
    assert reasons(answer) == [
        # The counter reads its own count.
        ("r3", [asked("Ct_Done"), {"use": "read", "rungs": [0], "tag": "Ct_Acc", "on": None}]),
        ("r1", [pin]),
        ("r2", [{"use": "read", "rungs": [0], "tag": "X", "on": None}]),
    ]
    assert told(answer)[1:] == ["r1 [for *Ready in r3]", "r2 [for X in r3]"]


def _two_calls() -> None:
    with rung(GO):
        call("Sub")
    with rung(STOP):
        call("Sub")
    with subroutine("Sub"):
        with rung(JAM):
            return_early()
        with rung(PE):
            latch(LAMP)


def test_a_call_and_an_early_return_in_a_subroutine_that_two_rungs_call() -> None:
    answer = run(_two_calls, {"Go": True, "PE": True}).why(LAMP)
    labels = [label for label, _reasons in reasons(answer)]
    assert labels == ["Sub r2", "r1", "r2", "Sub r1"]
    called = [{"use": "call", "rungs": [0, 3], "subroutine": "Sub", "on": None}]
    returns = {"use": "return", "rungs": [0], "subroutine": "Sub", "on": None}
    assert [found for _label, found in reasons(answer)] == [
        [asked("Lamp")],
        called,
        called,
        [returns],
    ]
    assert told(answer)[1:3] == ["r1 [calls Sub]", "r2 [calls Sub]"]
    assert str(answer).count("    [can skip Sub r2]") == 1


def test_a_reason_names_each_call_of_a_rung() -> None:
    """The rung has one entry for each call, and the text names it once."""

    def build() -> None:
        with rung():
            copy(1, X)
            call("Sub")
        with rung():
            copy(2, X)
            call("Sub")
        with subroutine("Sub"):
            with rung(X == 1):
                latch(LAMP)

    answer = run(build, {}).why(LAMP)
    found = dict(reasons(answer))["r1"]
    # The contact is on in the first call and off in the second one.
    assert [(each["use"], each["on"], each["rungs"]) for each in found] == [
        ("call", None, [0, 1]),
        ("contact", True, [0]),
        ("contact", False, [1]),
    ]
    assert told(answer)[-1].endswith("[for *X == 1 in Sub r1; calls Sub]")


def test_the_end_of_a_scan() -> None:
    def build() -> None:
        with rung(JAM):
            end_early()
        with rung(GO):
            out(LAMP)

    answer = run(build, {"Go": True, "Jam": True}).why(LAMP)
    assert reasons(answer)[1] == ("r1", [{"use": "return", "rungs": [0], "on": None}])
    assert told(answer)[1] == "r1 [can skip r2]"


def test_a_branch() -> None:
    def build() -> None:
        with rung(GO):
            out(MOTOR)
            with branch(PE):
                out(READY)
        with rung(READY):
            out(LAMP)

    answer = run(build, {"Go": True}).why(LAMP)
    # The rung around the branch does not write the tag, so it is not here.
    assert reasons(answer) == [
        ("r2", [asked("Lamp")]),
        ("r1 branch 1", [contact(0, "Ready", False)]),
    ]


def test_a_loop_says_that_it_only_holds_the_writer() -> None:
    def build() -> None:
        with rung(GO), forloop(2):
            with rung(JAM):
                break_loop()
            copy(A, X)
            with rung(PE):
                call("Sub")
        with subroutine("Sub"), rung():
            copy(0, STEP)
        with rung(X > 3, STEP > 3):
            out(LAMP)

    answer = run(build, {"Go": True, "A": 5}).why(LAMP)
    found = [(rung["instructions"][0], rung["reasons"]) for rung in answer.to_dict()["rungs"]]
    loops = [(text, {(each["use"], each["loop"]) for each in each_of}) for text, each_of in found]
    held = {("contact", True), ("call", True)}
    assert loops[1:] == [
        ("forloop(2)", held),
        ("break_loop()", held),
        ("copy(A, X)", {("contact", False)}),
        ('call("Sub")', {("call", False)}),
        ("copy(0, Step)", {("contact", False)}),
    ]
    assert told(answer)[1] == "r1 [in the rung that calls Sub; in the rung that writes X]"


def test_a_pointer() -> None:
    table = Block("Q", TagType.INT, 1, 5)

    def build() -> None:
        with rung(GO):
            copy(3, PTR)
        with rung():
            copy(A, table[PTR])
        with rung(table[2] > 3):
            out(LAMP)

    assert reasons(run(build, {"A": 5, "Ptr": 2}).why(LAMP)) == [
        ("r3", [asked("Lamp")]),
        ("r2", [contact(0, "Q2", True)]),
        # The copy reads the pointer to know where to store.
        ("r1", [{"use": "read", "rungs": [1], "tag": "Ptr", "on": None}]),
    ]


@pytest.mark.parametrize("size", [10, 256, 2000])
@pytest.mark.parametrize("on", [True, False])
def test_a_pointer_that_aims_elsewhere_can_write_the_tag(size: int, on: bool) -> None:
    table = Block("Q", TagType.INT, 1, size)

    def build() -> None:
        with rung(GO):
            copy(A, table[PTR])
        with rung(table[2] > 3):
            out(LAMP)

    plc = run(build, {"A": 1, "Ptr": 2, "Go": True}, {"Go": on})
    assert told(plc.why("Q2")) == ["r1 [writes Q2]"]
    assert told(plc.why(LAMP))[1] == "r1 [for *Q2 > 3 in r2]"
    plc.patch({"Ptr": 7})
    plc.step()
    for each in (plc, dump(plc)):
        asked_tag, lamp = each.why("Q2"), each.why(LAMP)
        assert reasons(asked_tag) == [("r1", [{**asked("Q2"), "aims_elsewhere": True}])]
        assert reasons(lamp)[1] == ("r1", [{**contact(0, "Q2", False), "aims_elsewhere": True}])
        assert told(asked_tag) == ["r1 [can write Q2]"]
        assert told(lamp)[1] == "r1 [can write Q2 for r2]"


def test_a_pointer_beside_an_instruction_that_writes_the_tag() -> None:
    table = Block("Q", TagType.INT, 1, 5)

    def build() -> None:
        with rung():
            copy(A, table[PTR])
            copy(1, table[2])

    assert told(run(build, {"Ptr": 4}).why("Q2")) == ["r1 [writes Q2]"]


def test_a_pointer_in_a_loop_wrote_the_tag_in_an_earlier_pass() -> None:
    table = Block("Q", TagType.INT, 1, 9)

    def build() -> None:
        with rung(), forloop(3) as each:
            copy(A, table[each.idx + 1])

    plc = run(build, {})
    assert told(plc.why("Q1"))[1] == "r1 [writes Q1]"
    # No pass stored in Q9, and the For says so too.
    never = told(plc.why("Q9"))
    assert never[0].startswith("r1 [in the rung that can write Q9; ")
    assert never[1] == "r1 [can write Q9]"


def test_a_contact_is_named_as_the_other_rung_has_it() -> None:
    def build() -> None:
        with rung(GO):
            latch(READY)
        with rung(~READY, rise(READY), X == 0):
            out(LAMP)
        with rung(JAM):
            copy(1, X)
        with rung(PE):
            count_up(COUNTER, 3).reset(~READY)

    answer = run(build, {"Go": True}).why(LAMP, COUNTER.Done)
    found = dict(each.split(" ", 1) for each in told(answer))
    assert found["r1"] == "[for *~Ready in r2, r4]"
    assert found["r3"] == "[for X == 0 in r2]"


def _loops_side_by_side() -> None:
    with rung(GO):
        with forloop(2):
            copy(A, X)
        with forloop(2):
            with rung(JAM):
                break_loop()
            copy(A, STEP)
    with rung(X > 3):
        out(LAMP)


def _a_loop_beside_the_writer() -> None:
    with rung(GO), forloop(2):
        with forloop(2):
            with rung(JAM):
                break_loop()
            copy(A, STEP)
        copy(A, X)
    with rung(X > 3):
        out(LAMP)


def _a_loop_around_the_writer() -> None:
    with rung(GO), forloop(2):
        with rung(JAM):
            break_loop()
        with forloop(2):
            copy(A, X)
    with rung(X > 3):
        out(LAMP)


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        (_loops_side_by_side, ["forloop(2)", "copy(A, X)", "forloop(2)", "break_loop()"]),
        (_a_loop_beside_the_writer, ["forloop(2)", "forloop(2)", "break_loop()", "copy(A, X)"]),
        (_a_loop_around_the_writer, ["forloop(2)", "break_loop()", "forloop(2)", "copy(A, X)"]),
    ],
)
def test_every_loop_of_the_rung_is_here(build: Callable[[], None], expected: list[str]) -> None:
    plc = run(build, {}, {"Go": True, "A": 5})
    answer = plc.why(LAMP)
    check_reasons(answer)
    assert [each.instructions[0].text for each in answer.rungs[1:]] == expected
    cause = plc.cause(LAMP)
    assert cause is not None
    names = {each.instructions[0].text for each in cause.rungs}
    assert names <= {"out(Lamp)", *expected}


def test_a_break_before_a_reader_in_the_same_rung() -> None:
    def build() -> None:
        with rung(GO):
            with forloop(2):
                with rung(JAM):
                    break_loop()
                copy(A, X)
            math(X + 1, STEP)

    plc = run(build, {"Go": True, "A": 5, "Jam": True})
    plc.patch({"Jam": False})
    plc.step()
    cause = plc.cause(STEP)
    assert cause is not None
    assert "break_loop()" in {each.instructions[0].text for each in cause.rungs}
    assert "Jam True->False" in str(cause)


def test_a_break_that_skips_an_early_return() -> None:
    def build() -> None:
        with rung():
            call("Sub")
        with subroutine("Sub"), rung(GO), forloop(2):
            with forloop(2):
                with rung(PE):
                    break_loop()
                with rung(JAM):
                    return_early()
            copy(A, X)

    for skipped, value in ((True, 5), (False, 0)):
        plc = run(build, {"Go": True, "Jam": True, "A": 5, "PE": skipped})
        assert plc.state.tags["X"] == value
        answer = plc.why(X)
        check_reasons(answer)
        assert "PE(" in str(answer)


def test_another_rung_with_the_same_label() -> None:
    def build() -> None:
        with rung(), forloop(2):
            copy(A, X)
            copy(X, STEP)
        for _ in range(2):
            with rung():
                call("Sub")
        with rung(STEP > 3):
            out(LAMP)
        with subroutine("Sub"):
            with rung():
                math(TOTAL + 1, TOTAL)

    plc = run(build, {})
    looped = [each.split(" ", 1)[1] for each in told(plc.why(LAMP))]
    assert looped[1:] == [
        "[in the rung that writes Step, X]",
        "[for X in this rung]",
        "[for *Step > 3 in r4]",
    ]
    plc = run(build_two_calls, {})
    assert [each for each in told(plc.why(LAMP)) if "another call" in each] == [
        "r1 [for *Total > 9 in r3; for Total in another call]"
    ] * 2


TOTAL = Int("Total")


def build_two_calls() -> None:
    for _ in range(2):
        with rung():
            call("Sub")
    with rung(TOTAL > 9):
        out(LAMP)
    with subroutine("Sub"), rung():
        math(TOTAL + 1, TOTAL)


def test_a_sequencer_has_a_short_list_of_reasons() -> None:
    lamps = [Bool(f"L{at}") for at in range(60)]

    def build() -> None:
        for at in range(30):
            with rung(TOTAL == at, Bool(f"In{at}", external=True)):
                copy(at + 1, TOTAL)
        for at, lamp in enumerate(lamps):
            with rung(TOTAL == at % 30):
                out(lamp)
        with rung(Or(*lamps)):
            out(LAMP)

    answer = run(build, {}).why(LAMP)
    # Each step has one reason for the contacts that pass power and one for the others.
    assert max(len(each) for _label, each in reasons(answer)) == 2
    check_reasons(answer)


def test_two_rungs_can_lead_to_each_other() -> None:
    def build() -> None:
        with rung(Or(GO, MOTOR)):
            out(READY)
        with rung(READY):
            out(MOTOR)

    answer = run(build, {}).why(READY)
    assert reasons(answer) == [
        ("r1", [asked("Ready"), contact(1, "Ready", False)]),
        ("r2", [contact(0, "Motor", False)]),
    ]
    # The text of the first rung does not name the other use of the asked tag.
    assert told(answer) == ["r1 [writes Ready]", "r2 [for *Motor in r1]"]


def test_a_rung_can_lead_to_itself() -> None:
    def build() -> None:
        with rung():
            math(X + 1, X)
        with rung(X > 3):
            out(LAMP)

    answer = run(build, {}).why(LAMP)
    own = {"use": "read", "rungs": [1], "tag": "X", "on": None}
    assert reasons(answer)[1] == ("r1", [contact(0, "X", False), own])
    assert told(answer)[1] == "r1 [for *X > 3 in r2]"


def test_the_text_puts_what_blocks_first_and_stays_short() -> None:
    def build() -> None:
        with rung(GO):
            out(READY)
            out(AUTO)
        with rung(READY, AUTO, MOTOR):
            out(LAMP)
        for _ in range(5):
            with rung(~READY, PE):
                latch(MOTOR)
        with rung(READY):
            on_delay(TIMER, 50)
        with rung(TIMER.Done):
            reset(MOTOR)

    answer = run(build, {"Go": True}).why(LAMP)
    # Ready passes power in two rungs, and comes after the five that it keeps off.
    first = next(each for each in told(answer) if each.startswith("r1 "))
    assert first == "r1 [for *~Ready in r3, r4, and 3 more; for Ready in r2, r8; and 1 more]"


def test_the_marks_are_explained_when_a_long_answer_hides_their_rung() -> None:
    def build() -> None:
        for _ in range(16):
            with rung():
                latch(LAMP)
                latch(READY)
        with rung(READY, STOP):
            latch(LAMP)
        with rung(~READY):
            latch(LAMP)

    text = str(run(build, {}).why(LAMP))
    assert "  (* = passes no power)" in text
    assert "[writes Lamp; for *~Ready in r18; and 1 more]" in text


def test_the_reasons_are_not_among_the_drawn_lines() -> None:
    answer = run(_motor, {}).why(MOTOR).to_dict()
    assert not any(
        "writes" in line or "for " in line for r in answer["rungs"] for line in r["lines"]
    )


def test_cause_has_no_reasons() -> None:
    cause = run(_motor, {}, {"Go": True, "PE": True, "Stop": True}).cause(MOTOR)
    assert cause is not None
    assert not any("reasons" in rung for rung in cause.to_dict()["rungs"])
    assert "[writes" not in str(cause)


def _programs() -> dict[str, tuple[Callable[[], None], list[dict[str, Any]], Any]]:
    several = {
        name: (build, [{"Go": True, "A": 5, "Ptr": 1}, {}], LAMP)
        for name, (build, _lines) in test_why.SEVERAL.items()
    }
    loop = test_why._loop_of_plain_instructions
    return {
        **{name: (build, scans, tag) for name, (build, scans, tag, _) in test_why.ANSWERS.items()},
        **several,
        "a loop of plain instructions": (loop, [{"Go": True, "A": 2}], LAMP),
        "two branches": (test_why.two_branches, [{"Lamp": True, "Go": True}], MOTOR),
        "two calls": (_two_calls, [{"Go": True, "Stop": True, "PE": True}], LAMP),
        "two asked tags": (test_why.latched_motor, [{"Go": True}], (MOTOR, REQUEST)),
    }


@pytest.mark.parametrize("name", _programs())
def test_every_rung_has_a_reason_that_the_answer_shows(name: str) -> None:
    build, scans, tags = _programs()[name]
    plc = run(build, *scans)
    for each in (plc, dump(plc)):
        check_reasons(each.why(*(tags if isinstance(tags, tuple) else [tags])))
