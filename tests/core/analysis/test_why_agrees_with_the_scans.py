"""why() against the scan that it reads and against the next scans, on generated programs.

The programs hold what makes a dump misleading.  Some examples are a scratch tag that a
later rung overwrites, a pulse that the last rung clears, rungs that hold each other on, a
one-shot, a counter, a pointer and a pulse that clears a value and stores it again.  Some
programs also have rungs with several instructions, which can include a call or an early return.

The last tests ask for each scan again when the run is over.  The answer has to be the one that
why() gave right after that scan.
"""

from __future__ import annotations

import random
import re
from collections import Counter as Counts
from collections.abc import Callable, Sequence
from copy import deepcopy
from datetime import datetime
from typing import Any

import pytest

from pyrung import (
    PLC,
    And,
    Block,
    Bool,
    Counter,
    Int,
    Or,
    Program,
    TagType,
    Timer,
    blockcopy,
    branch,
    break_loop,
    call,
    copy,
    count_up,
    end_early,
    fall,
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
from pyrung.core.analysis.causal import LiveRung, LiveRungs
from pyrung.core.analysis.write_sites import instruction_fault_writes, instruction_written_tags
from pyrung.core.executor import InstructionRun, LoopIterationRun, RungRun
from pyrung.core.instruction.control import (
    BreakInstruction,
    CallInstruction,
    ForLoopInstruction,
    ReturnInstruction,
)
from pyrung.core.memory_block import IndirectExprRef, IndirectRef
from pyrung.core.rung import Rung, dsl_call
from pyrung.core.state import SystemState, value_changed
from pyrung.core.system_points import system
from pyrung.core.validation._common import walk_instructions
from pyrung.core.validation.render import render_instruction
from tests.patching import patch_names

INPUTS = [Int("A", external=True), Int("D", external=True)]
SWITCHES = [Bool(name, external=True) for name in ("Go", "Stop", "Mode")]
NUMBERS = [Int("Tmp"), Int("X"), Int("Y")]
BITS = [Bool("Lamp"), Bool("Motor"), Bool("Ready")]
TIMER = Timer("T")
COUNTER = Counter("Ct")
PULSE, SCRATCH = Bool("Pulse"), Int("Scratch")
HELD = [Bool("Held1"), Bool("Held2")]
TABLE, POINTER = Block("Q", TagType.INT, 1, 3), Int("Ptr", external=True)


def _contact(pick: random.Random) -> Any:
    kind = pick.randrange(9)
    if kind < 3:
        tag = pick.choice(SWITCHES + BITS)
        return ~tag if pick.random() < 0.3 else tag
    if kind < 6:
        number = pick.choice(NUMBERS + INPUTS)
        return pick.choice([number > 3, number == 5, number != 0, number <= 2])
    if kind == 6:
        return pick.choice([system.sys.first_scan, TIMER.Done, COUNTER.Done, COUNTER.Acc >= 1])
    if kind == 7:
        return pick.choice(
            [
                TABLE[POINTER] > 3,
                INPUTS[0] < TABLE[POINTER],
                system.sys.scan_counter > 2,
                system.sys.scan_counter < 3,
            ]
        )
    return pick.choice([rise(pick.choice(SWITCHES)), PULSE, SCRATCH == 5, *HELD])


def _instruction(pick: random.Random) -> None:
    kind = pick.randrange(13)
    number, bit = pick.choice(NUMBERS), pick.choice(BITS)
    if kind < 3:
        copy(pick.choice(INPUTS + NUMBERS), number)
    elif kind == 3:
        copy(pick.choice([0, 5]), number)
    elif kind == 4:
        math(pick.choice(INPUTS + NUMBERS) + pick.choice([1, *INPUTS]), number)
    elif kind == 5:
        copy(pick.choice(INPUTS), number, oneshot=True)
    elif kind == 6:
        latch(bit)
    elif kind == 7:
        reset(bit)
    elif kind == 8:
        out(bit)
    elif kind == 9:
        copy(TABLE[POINTER], number)
    elif kind == 10:
        copy(pick.choice(INPUTS), pick.choice([TABLE[1], TABLE[2], TABLE[POINTER]]))
    elif kind == 11:
        copy(0, number)
        pick.choice([lambda: copy(INPUTS[0], number), lambda: math(number + INPUTS[1], number)])()
    else:
        reset(bit)
        latch(bit)


def _clear_and_store_again(pick: random.Random) -> None:
    """Add two rungs on one pulse, which often leave the tag at the value that it had."""
    switch, number, bit = pick.choice(SWITCHES), pick.choice(NUMBERS), pick.choice(BITS)
    if pick.random() < 0.5:
        with rung(rise(switch)):
            reset(bit)
        with rung(rise(switch)):
            latch(bit)
    else:
        with rung(rise(switch)):
            copy(0, number)
        with rung(rise(switch)):
            math(number + pick.choice(INPUTS), number)


def _some(pick: random.Random, several: bool) -> None:
    """Add an instruction, or up to four with *several*."""
    for _ in range(pick.randint(1, 4) if several else 1):
        _instruction(pick)


def _rung(pick: random.Random, several: bool = False) -> None:
    contacts = [_contact(pick) for _ in range(pick.choice([0, 1, 1, 2]))]
    both = pick.choice([And, And, Or])
    with rung(*([both(*contacts)] if len(contacts) == 2 else contacts)):
        if pick.random() < 0.25:
            for _ in range(2):
                with branch(_contact(pick)):
                    _some(pick, several)
        else:
            _some(pick, several)


def _leave(pick: random.Random, leave: Callable[[], None], several: bool = False) -> None:
    """Add a rung that skips the rungs below it, often because of a clock."""
    count = system.sys.scan_counter
    with rung(pick.choice([count > 2, count < 3, _contact(pick)])):
        if several:
            _some(pick, several)
        leave()


def _program(pick: random.Random, ends_early: bool, several: bool) -> Program:
    with Program(strict=False) as program:
        with subroutine("Sub", strict=False):
            if ends_early:
                _rung(pick, several)
                _leave(pick, return_early, several)
            _rung(pick, several)
        with rung(SWITCHES[0]):
            on_delay(TIMER, 20, "ms")
        with rung(Or(rise(pick.choice(SWITCHES)), _contact(pick))):
            count_up(COUNTER, 2).reset(pick.choice(SWITCHES))
        with rung(rise(pick.choice(SWITCHES))):
            out(PULSE)
        with rung(pick.choice(SWITCHES)):
            copy(5, SCRATCH, oneshot=True)
        with rung(Or(_contact(pick), HELD[1])):
            out(HELD[0])
        for _ in range(pick.randint(3, 7)):
            _rung(pick, several)
        if ends_early and pick.random() < 0.7:
            _leave(pick, end_early, several)
            _rung(pick, several)
        if pick.random() < 0.5:
            _clear_and_store_again(pick)
        with rung(_contact(pick)):
            if several:
                _some(pick, several)
            call("Sub")
            if several:
                _some(pick, several)
        _rung(pick, several)
        with rung(HELD[0]):
            out(HELD[1])
        with rung():
            reset(PULSE)
            copy(0, SCRATCH)
    return program


#: The programs of these seeds can end a scan or leave a subroutine early.
ENDS_EARLY = 200_000
#: Those of these seeds can also have several instructions in a rung.
SEVERAL = 400_000


def _generated(seed: int, quiet_scans: int = 0) -> tuple[PLC, PLC]:
    """Return a PLC that ran a few scans, and one that starts from its tags.

    The inputs do not change in the last *quiet_scans*.
    """
    pick = random.Random(seed)
    program = _program(pick, ends_early=seed >= ENDS_EARLY, several=seed >= SEVERAL)
    plc = PLC(program, dt=0.01)
    for _ in range(pick.randint(1, 6)):
        patch: dict[str, Any] = {tag.name: pick.choice([0, 3, 5]) for tag in INPUTS}
        patch["Ptr"] = pick.randint(1, 3)
        patch |= {tag.name: pick.random() < 0.5 for tag in SWITCHES}
        patch_names(plc, patch)
        plc.step()
    for _ in range(quiet_scans):
        plc.step()
    dump = PLC(program, dt=0.01, initial_state=SystemState().with_tags(dict(plc.state.tags)))
    return plc, dump


def written(plc: PLC) -> list[str]:
    """Return the tags of the program that its rungs write."""
    tags = [*NUMBERS, *BITS, *HELD, COUNTER.Done]
    return [tag.name for tag in tags if plc._ensure_pdg().writers_of.get(tag.name)]


Place = tuple[str | None, int, tuple[int, ...]]


def _writers(plc: PLC, name: str) -> set[Place]:
    pdg = plc._ensure_pdg()
    nodes = [pdg.rung_nodes[index] for index in pdg.all_writers_of(name)]
    return {(node.subroutine, node.rung_index, node.branch_path) for node in nodes}


def _rung_at(plc: PLC, place: Place) -> Rung:
    program = plc._program
    subroutine_name, index, branches = place
    rungs = program.rungs if subroutine_name is None else program.subroutines[subroutine_name]
    found = rungs[index]
    for each in branches:
        found = found._branches[each]
    return found


def _place(shown: LiveRung) -> Place:
    return shown.subroutine, shown.rung_index, shown.branch_path


def _run_of(plc: PLC, journal: Any, shown: LiveRung) -> Any:
    """Return the run of a rung in the journal, or None if the scan did not reach it."""
    rung = _rung_at(plc, _place(shown))
    # No program calls its subroutine twice, so each rung runs once at most.
    return next((run for run in journal.runs if run.rung is rung), None)


def check_rungs(plc: PLC, answer: LiveRungs, journal: Any) -> str | None:
    """Check each rung against a scan, without the code that why() uses."""
    for shown in answer.rungs:
        run = _run_of(plc, journal, shown)
        if shown.ran != (run is not None):
            return f"{shown.label} ran is {shown.ran}"
        if run is None:
            continue
        if shown.powered not in (run.enabled, None):
            return f"{shown.label} power is {shown.powered}"
        # The journal lists only the contacts that decided the rung.
        rows = [run] if run.kind != "branch" else [journal.parent_run(run), run]
        read = {
            (r.occurrence.name, repr(r.occurrence.value))
            for row in rows
            for r in journal.reads_for_run(row)
        }
        names = {name for name, _value in read}
        # A contact that decided nothing can read a tag that the rung writes later.
        own = [write.transition for write in journal.writes_for_run(run)]
        read |= {(change.tag_name, repr(change.from_value)) for change in own}
        if run.kind == "branch":
            # A branch above can write a tag between the contacts of the rung and of this one.
            changes = [write.transition for write in journal.writes]
            read |= {(c.tag_name, repr(v)) for c in changes for v in (c.from_value, c.to_value)}
        values = [value for contact in shown.contacts() for value in contact.values]
        for value in (*values, *shown.reads):
            # why() shows the count of a timer or a counter as it is after the scan.
            if not value.known or value.tag_name.startswith(("T_", "Ct_")):
                continue
            if value.tag_name in names and (value.tag_name, repr(value.value)) not in read:
                return f"{shown.label} did not read {value.tag_name} as {value.value}"
    return None


def _may_write(instr: Any, name: str) -> bool:
    if name in {tag.name for tag in instruction_written_tags(instr)}:
        return True
    dest = getattr(getattr(instr, "dest", None), "ref", None)
    return isinstance(dest, IndirectRef) and name in {TABLE[at].name for at in (1, 2, 3)}


def check_instructions(plc: PLC, answer: LiveRungs, followed: set[str]) -> str | None:
    """Check that each rung shows all of its instructions that write a followed tag."""
    for shown in answer.rungs:
        inside = [
            each
            for each in _rung_at(plc, _place(shown))._instructions
            if not isinstance(each, Rung)
        ]
        # The text of an answer leaves out the pins, and ends with where a pointer stores.  It
        # names what a function writes.
        texts = [each.text for each in shown.instructions]
        wanted = [
            render_instruction(each, "")[0].split(").")[0].removesuffix(")")
            for each in inside
            if any(_may_write(each, name) for name in followed)
        ]
        for text in wanted:
            if sum(each.startswith(text) for each in texts) < wanted.count(text):
                return f"{shown.label} leaves out {text}"
        if len(texts) + shown.others != len(inside):
            return f"{shown.label} counts {shown.others} other instructions"
    return None


def check_nothing_is_left_out(plc: PLC, answer: LiveRungs, asked: str) -> str | None:
    """Check that the answer holds every instruction that writes the tag, and what it read."""
    places = {_place(each) for each in answer.rungs}
    followed = {asked}
    for shown in answer.rungs:
        contacts = shown.contacts() if not shown.powered else []
        followed |= {value.tag_name for contact in contacts for value in contact.values}
        followed |= {value.tag_name for value in shown.reads}
    for name in followed:
        if left := _writers(plc, name) - places:
            return f"{left} writes {name}"
    return check_instructions(plc, answer, followed)


def check_reasons(answer: LiveRungs) -> None:
    """Check the reasons against the rest of the data, without the walk that found them."""
    data = answer.to_dict()
    rungs, asked = data["rungs"], {each["tag"] for each in data["effects"]}

    def uses(rung: dict[str, Any]) -> set[tuple[Any, ...]]:
        """Return each tag that a rung leads back to, with how it uses the tag."""
        contacts = [("contact", None, each) for each in rung["contacts"]]
        for pin, each in rung["pins"].items():
            contacts += [("pin", pin, contact) for contact in each["contacts"]]
        found = {(use, pin, tag, c["on"]) for use, pin, c in contacts for tag in c["tags"]}
        return found | {("read", None, each["tag"], None) for each in rung["reads"]}

    used = [uses(shown) for shown in rungs]
    loops = [r for r in rungs if r["instructions"][0].startswith("forloop(")]
    for shown in rungs:
        reasons, label = shown["reasons"], shown["label"]
        calls = [text for text in shown["instructions"] if text.startswith("call(")]
        returns = any(text.startswith(_RETURNS) for text in shown["instructions"])
        assert reasons, f"{label} has no reason"
        keys = [{**each, "rungs": None} for each in reasons]
        assert all(keys.count(each) == 1 for each in keys), (label, reasons)
        # They lead to the same things as the rung does.
        named = {"call": "a call", "return": "a return"}
        assert {each["tag"] or named[each["use"]] for each in reasons} == set(shown["leads_to"])
        for each in reasons:
            loop = any(text.startswith(_LOOPS) for text in shown["instructions"])
            assert loop or not each["loop"], (label, each)
            assert not each["aims_elsewhere"] or each["tag"], (label, each)
            if each["loop"]:
                # Another part of the program rung does what the reason says.
                same = {**each, "loop": False, "aims_elsewhere": None}
                places = [r for r in rungs if _place_of(r) == _place_of(shown)]
                assert same in [{**e, "aims_elsewhere": None} for r in places for e in r["reasons"]]
            elif each["tag"]:
                _check_aim(shown, each, any(_place_of(r) == _place_of(shown) for r in loops))
            if each["use"] == "asked":
                assert each["rungs"] == [] and each["tag"] in asked
                continue
            assert each["rungs"] == sorted({*each["rungs"]}) != []
            for at in each["rungs"]:
                other, use = rungs[at], (each["use"], each["pin"], each["tag"], each["on"])
                if each["tag"]:
                    assert use in used[at], (label, each)
                    continue
                assert each["subroutine"] == other["subroutine"]
                if each["use"] == "call":
                    assert each["loop"] or f'call("{other["subroutine"]}")' in calls
                else:
                    assert shown["subroutine"] == other["subroutine"]
                    assert shown["rung_index"] < other["rung_index"]
        # Nothing that leads here is left out.
        told = {(at, e["use"], e["pin"], e["tag"], e["on"]) for e in reasons for at in e["rungs"]}
        assert asked & {*shown["writes"]} <= {e["tag"] for e in reasons if e["use"] == "asked"}
        for at, other in enumerate(rungs):
            for use, pin, tag, on in used[at]:
                # The walk does not follow a contact that passes no power in a rung with power.
                followed = use != "contact" or on is not False or not other["powered"]
                if followed and tag in shown["writes"]:
                    assert (at, use, pin, tag, on) in told, (label, other["label"], tag)
            if f'call("{other["subroutine"]}")' in calls:
                assert (at, "call", None, None, None) in told, (label, other["label"])
            above = shown["rung_index"] < other["rung_index"]
            if returns and above and shown["subroutine"] == other["subroutine"]:
                assert (at, "return", None, None, None) in told, (label, other["label"])
    text = [each for each in str(answer).splitlines() if re.match("  (on|off|[?]|not run) ", each)]
    assert all(re.search(r"\S    \[\w.*\]$", line) for line in text), text


_LOOPS = "forloop(", "break_loop(", "continue_loop("
_RETURNS = "return_early(", "end_early("
#: The text of an instruction that stores through a pointer, and where the pointer aims.
_THROUGH_A_POINTER = re.compile(r".*\[[^\]]*\]\)(?: to (.*))?")


def _place_of(rung: dict[str, Any]) -> tuple[Any, ...]:
    return rung["subroutine"], rung["rung_index"], tuple(rung["branch"])


def _check_aim(shown: dict[str, Any], reason: dict[str, Any], in_a_loop: bool) -> None:
    """Check that a reason says when no pointer of the rung aims at the tag."""
    name, fault = reason["tag"], (shown["label"], shown["instructions"], reason)
    pointers = [_THROUGH_A_POINTER.fullmatch(text) for text in shown["instructions"]]
    aims = [tag for each in pointers if each and each[1] for tag in each[1].split(", ")]
    if reason["aims_elsewhere"]:
        assert any(pointers) and name not in aims, fault
        assert not any(re.search(rf"[ (]{re.escape(name)}\)$", t) for t in shown["instructions"])
    elif all(pointers) and not in_a_loop:
        # In a loop, a pointer can have aimed at the tag in an earlier pass.
        assert name in aims, fault
    if all(pointers) and name in aims:
        assert not reason["aims_elsewhere"], fault


def check_inputs(plc: PLC, answer: LiveRungs, asked: str) -> str | None:
    """Check that the answer names each input that can change the tag in the next scan."""

    def after(patch: dict[str, Any]) -> Any:
        trial = plc.fork()
        trial.patch(patch)
        trial.step()
        return trial.state.tags[asked]

    tags = plc.state.tags
    patches: list[dict[str, Any]] = [{tag.name: not tags[tag.name]} for tag in SWITCHES]
    patches += [{name: value} for name in ("A", "D") for value in (0, 3, 5, 9)]
    patches += [{"Ptr": value} for value in (1, 2, 3)]
    named, same = answer.tags(), after({})
    for patch in patches:
        (name,) = patch
        if name not in named and value_changed(after(patch), same):
            return f"{patch} changes {asked}, and the answer does not name {name}"
    return None


def _text(answer: LiveRungs) -> list[str]:
    """Return the lines of an answer, without the one that depends on what the history holds."""
    return [each for each in str(answer).splitlines() if not each.startswith("  to trace back: ")]


def check_dump(plc: PLC, dump: PLC, tag: str) -> str | None:
    """Return what is wrong with the answer of a PLC that starts from the tags.

    The next scans of the PLC that ran show what the dump cannot know.
    """
    answer = dump.why(tag)
    check_reasons(answer)
    if answer.changing:
        return "the next scan changes nothing"
    after = plc.fork()
    for _ in range(3):
        after.step()
        journal = after._replay_rung_write_projection_at(after.current_state.scan_id)
        for shown in answer.rungs:
            run = _run_of(after, journal, shown)
            if run is not None and shown.powered not in (run.enabled, None):
                return f"{shown.label} power is {shown.powered}"
    read = [value for rung in answer.rungs for each in rung.contacts() for value in each.values]
    if any(value.tag_name == "sys.scan_counter" and value.known for value in read):
        return "the dump does not hold the scan counter"
    # The two differ in what they know of the clock.
    if not any(name.startswith("sys.") for name in plc._ensure_pdg().readers_of):
        if _text(answer) != _text(plc.why(tag)):
            return "the PLC that ran says something else"
    return check_nothing_is_left_out(plc, answer, tag)


def settled(plc: PLC) -> bool:
    """Return whether the last scan changed nothing but the timer."""
    last = plc.current_state.scan_id
    before, now = plc.history.at(last - 1).tags, plc.history.at(last).tags
    return all(
        not value_changed(before.get(name), value)
        for name, value in now.items()
        if not name.startswith(("T_", "sys.", "rtc."))
    )


#: Longer searches found faults in these programs.
_FOUND = [10113, 10148, 10223, 30073, 30132, 40008, 60028, 80080, 80234, 80235, 90034, 90078]
_FOUND += [300199, 300262, 300434]
_SEEDS = [*(range(start, start + 25) for start in range(0, 100, 25)), _FOUND]
_SEEDS += [range(start, start + 25) for start in range(ENDS_EARLY, ENDS_EARLY + 50, 25)]
_SEEDS += [range(start, start + 25) for start in range(SEVERAL, SEVERAL + 100, 25)]


@pytest.mark.parametrize("seeds", _SEEDS, ids=lambda seeds: str(seeds[0]))
def test_why_agrees_with_its_scan(seeds: Sequence[int]) -> None:
    for seed in seeds:
        plc, _dump = _generated(seed)
        journal = plc._replay_rung_write_projection_at(plc.current_state.scan_id)
        for tag in written(plc):
            answer = plc.why(tag)
            assert check_rungs(plc, answer, journal) is None, (seed, tag)
            check_reasons(answer)
            assert check_nothing_is_left_out(plc, answer, tag) is None, (seed, tag)
        # The pointer into the small table often aims at another element than the asked one.
        for at in (1, 2, 3):
            if TABLE[at].name in plc._ensure_pdg().tags:
                check_reasons(plc.why(TABLE[at]))


@pytest.mark.parametrize("seeds", _SEEDS, ids=lambda seeds: str(seeds[0]))
def test_a_settled_plc_names_what_can_change_the_tag(seeds: Sequence[int]) -> None:
    checked = 0
    for seed in seeds:
        plc, dump = _generated(seed, quiet_scans=4)
        if settled(plc):
            checked += 1
            for tag in written(plc):
                assert check_inputs(plc, plc.why(tag), tag) is None, (seed, tag)
                assert check_dump(plc, dump, tag) is None, (seed, tag)
    assert checked > len(seeds) // 2


#: What each scan answered, by scan and asked tags.
Answers = dict[int, dict[tuple[str, ...], dict[str, Any]]]
SUM, BIG = Int("Sum"), Bool("Big")
LARGE, INNER = Block("Large", TagType.INT, 1, 2000), Int("Inner")
#: One element for each writer in the loops.
ELEMENTS = [LARGE[at].name for at in (2, 11, 501, 601, 701)]


def _nested_loops(pick: random.Random, each: Any) -> None:
    """Add loops in the body of a loop.  Some passes do not reach them or run them 0 times."""
    start = pick.choice([500, 700])
    copy(pick.choice([INPUTS[0], INPUTS[1]]), LARGE[each.idx + start])
    with rung(pick.choice([each.idx == 0, each.idx == 1, _contact(pick)])):
        if pick.random() < 0.5:
            _some(pick, True)
        with forloop(pick.choice([2, INNER])) as again:
            copy(again.idx, LARGE[again.idx + 600])
            _instruction(pick)
            with rung(_contact(pick)):
                _some(pick, True)
    if pick.random() < 0.3:
        with rung(_contact(pick)):
            break_loop()
    with rung(*[_contact(pick)] * pick.randint(0, 1)):
        copy(each.idx, INNER)
        with branch(pick.choice([each.idx == 1, _contact(pick)])):
            with forloop(pick.choice([1, INNER])):
                _instruction(pick)
    # The same block, but no pointer.
    blockcopy(TABLE.select(1, 3), LARGE.select(10, 12))


def _timed_program(pick: random.Random) -> Program:
    """Return a program with clocks, edges, a loop, a subroutine that runs twice and a stop."""
    with Program(strict=False) as program:
        with subroutine("Twice", strict=False):
            _rung(pick, several=True)
            _leave(pick, return_early)
            with rung(fall(pick.choice(SWITCHES))):
                math(SUM + 1, SUM)
            with rung(_contact(pick)), forloop(2) as each:
                _nested_loops(pick, each)
        with rung(SWITCHES[0]):
            on_delay(TIMER, 30, "ms")
        with rung(Or(rise(pick.choice(SWITCHES)), system.sys.clock_10ms)):
            count_up(COUNTER, 3).reset(pick.choice(SWITCHES))
        with rung():
            call("Twice")
        with rung(_contact(pick)), forloop(pick.choice([3, INPUTS[0]])) as each:
            math(SUM + INPUTS[1], SUM)
            with rung(_contact(pick)):
                latch(BIG)
                _some(pick, True)
            copy(SUM, LARGE[each.idx + 1])
            _nested_loops(pick, each)
        with rung(LARGE[2] > 9, system.rtc.second > 5):
            reset(BIG)
        for _ in range(3):
            _rung(pick, several=True)
        with rung(_contact(pick)):
            call("Twice")
        with rung(SWITCHES[1], SWITCHES[2], INPUTS[0] == 0, INPUTS[1] == 5):
            out(system.sys.cmd_mode_stop)
    return program


def _asked(plc: PLC) -> list[str]:
    return [*written(plc), SUM.name, BIG.name, INNER.name, *ELEMENTS]


def _data(answer: LiveRungs) -> dict[str, Any]:
    """Return an answer as data, with its text and without the scan that its first line names."""
    first, *rest = _text(answer)
    data = answer.to_dict()
    data["heading"] = data["heading"][1:]
    return data | {"text": [first.replace(f" at scan {answer.scan_id}  [why]", "  [why]"), *rest]}


def _take_crumbs(data: Any) -> list[tuple[str, dict[str, Any]]]:
    """Remove the crumbs from an answer, and return each with its tag."""
    if isinstance(data, list):
        return [each for item in data for each in _take_crumbs(item)]
    if not isinstance(data, dict):
        return []
    found = [*data.pop("crumbs", {}).items()]
    if "crumb" in data:
        found.append((data["tag"], data.pop("crumb")))
    return found + [each for item in data.values() for each in _take_crumbs(item)]


def _check_crumbs(then: Any, now: Any, oldest: int) -> None:
    """Check that the crumbs did not change, except for those that the history no longer holds."""
    for (tag, was), (other, crumb) in zip(_take_crumbs(then), _take_crumbs(now), strict=True):
        dropped = {"scan": 0, "kind": "same"}
        assert tag == other
        assert crumb == was or crumb == dropped and (was["scan"] or 0) <= oldest, (tag, was, crumb)


def _ask_now(plc: PLC, kept: Answers) -> None:
    """Keep the answers for all tags together and for one tag, another in each scan."""
    scan, tags = plc.current_state.scan_id, _asked(plc)
    questions = [tuple(tags), (tags[scan % len(tags)],)]
    kept[scan] = {asked: _data(plc.why(*asked)) for asked in questions}


def _run_on(plc: PLC, pick: random.Random, scans: int, kept: Answers) -> None:
    """Run *plc* with inputs that change between its scans, and keep each scan's answers."""
    for _ in range(scans):
        if pick.random() < 0.6:
            patch: dict[str, Any] = {tag.name: pick.choice([0, 3, 5]) for tag in INPUTS}
            patch |= {tag.name: pick.random() < 0.5 for tag in SWITCHES}
            patch_names(plc, {**patch, "Ptr": pick.randint(1, 3)})
        kind = pick.randrange(8)
        if kind == 0:
            plc.force(pick.choice([*BITS, *SWITCHES]), pick.random() < 0.5)
        elif kind == 1:
            plc.force(pick.choice(NUMBERS), pick.choice([0, 5]))
        elif kind == 2:
            plc.clear_forces()
        elif kind == 3:
            plc.set_rtc(datetime(2026, 1, 1, 12, 0, pick.randrange(60)))
        elif kind == 4 and pick.random() < 0.3:
            plc.stop()
        if plc.mode == "stop":
            # The next scan restarts the PLC, and the history starts again.
            kept.clear()
        if kind == 5:
            plc.run_for(pick.choice([0.05, 0.4]))
        else:
            plc.step()
        _ask_now(plc, kept)


def _stop_by_a_rung(plc: PLC, kept: Answers) -> None:
    """Patch the inputs that turn the last rung on.  The PLC enters STOP in the scan after it."""
    plc.clear_forces()
    plc.patch({"Stop": True, "Mode": True, "A": 0, "D": 5})
    while plc.mode == "run":
        plc.step()
        _ask_now(plc, kept)


def _check_each_scan(plc: PLC, kept: Answers) -> int:
    """Ask *plc* for each kept scan that its history holds, and return how many answers it gave."""
    scans = [scan for scan in kept if scan > plc.history.oldest_scan_id]
    state, forces = plc.current_state, dict(plc._forces)
    for scan in reversed(scans):
        for asked, answer in kept[scan].items():
            again = plc.why(*asked, scan=scan)
            assert f" at scan {scan}  [why]" in str(again).splitlines()[0]
            then, now = deepcopy(answer), deepcopy(_data(again))
            _check_crumbs(then, now, plc.history.oldest_scan_id)
            assert again.ran and now == then, (scan, asked)
    assert plc.current_state is state and dict(plc._forces) == forces
    return sum(len(kept[scan]) for scan in scans)


_HISTORIES: list[dict[str, Any]] = [
    {},
    {"history": 0, "checkpoint_interval": 5},
    {"history": 12, "checkpoint_interval": 4},
    {"cache": 0, "checkpoint_interval": 50},
]


@pytest.mark.parametrize("seed", range(16))
def test_an_earlier_scan_has_the_answer_that_it_gave(seed: int) -> None:
    pick = random.Random(seed)
    plc, kept = PLC(_timed_program(pick), dt=0.01, **_HISTORIES[seed % 4]), {}
    _run_on(plc, pick, 30, kept)
    if seed % 3 == 0 and plc.mode == "run":
        _stop_by_a_rung(plc, kept)
    fork, inherited = plc.fork(), dict(kept)
    last = plc.current_state.scan_id
    _check_each_scan(plc, {last: kept[last]})
    # Nothing that happens after the last scan belongs to an earlier one.
    plc.force("Motor", True)
    plc.patch({"A": 9})
    plc.set_rtc(datetime(2030, 5, 5))
    checked = _check_each_scan(plc, {scan: kept[scan] for scan in [*kept][:-1]})
    _run_on(fork, pick, 10, inherited)
    checked += _check_each_scan(fork, inherited)
    assert checked > 0


class _Journal:
    """What each rung and each instruction did in a scan, by the number of the call it was in."""

    def __init__(self, journal: Any) -> None:
        self.passes: dict[int, dict[int, tuple[Any, list[Any]]]] = {}
        self.stored: dict[int, set[str]] = {}
        changes = [write.transition for write in journal.writes]
        #: Each value that a tag had before or after a write.
        self.values = {
            (c.tag_name, repr(value)) for c in changes for value in (c.from_value, c.to_value)
        }
        self._calls: Counts[str] = Counts()
        self._walk([run for run in journal.runs if journal.parent_run(run) is None], 1, [])

    def _walk(self, body: Sequence[Any], call: int, rungs: list[Any]) -> None:
        for item in body:
            if isinstance(item, RungRun):
                # A later pass replaces an earlier one.
                self.passes.setdefault(id(item.rung), {})[call] = item, [*rungs, item]
                self._walk(item.body, call, [*rungs, item])
            elif isinstance(item, InstructionRun):
                instr, inside = item.instruction, call
                self.passes.setdefault(id(instr), {})[call] = item, rungs
                if isinstance(instr, CallInstruction):
                    self._calls[instr.subroutine_name] += 1
                    inside = self._calls[instr.subroutine_name]
                own = [item, *(each for each in item.body if isinstance(each, LoopIterationRun))]
                names = {
                    w.name
                    for each in own
                    for w in each.direct_write_occurrences
                    if w.domain == "tag"
                }
                self.stored.setdefault(id(instr), set()).update(names)
                self._walk(item.body, inside, [] if isinstance(instr, CallInstruction) else rungs)
            elif isinstance(item, LoopIterationRun):
                self._walk(item.body, call, rungs)


#: A rung as CLICK draws it.  It has the rung that holds it, the For or the instruction directly in
#: a loop (or None), and its instructions.
Drawn = tuple[Rung, Any, list[Any]]


def _drawn(holder: Rung, items: Sequence[Any], in_a_loop: bool = False) -> list[Drawn]:
    found: list[Drawn] = []
    own = [each for each in items if not isinstance(each, (Rung, ForLoopInstruction))]
    if own and not in_a_loop:
        found.append((holder, None, own))
    for item in items:
        if isinstance(item, Rung):
            found += _drawn(item, item._execution_items)
        elif isinstance(item, ForLoopInstruction):
            found += [(holder, item, [item]), *_drawn(holder, item.body, in_a_loop=True)]
        elif in_a_loop:
            found.append((holder, item, [item]))
    return found


def _can_write(instr: Any, name: str) -> bool:
    if name.startswith("fault."):
        return name in instruction_fault_writes(instr)
    dest = getattr(getattr(instr, "dest", None), "ref", None)
    if isinstance(dest, IndirectExprRef):
        # An input sets how far the index of a loop goes, so this can be any element.
        return name.startswith(LARGE.name)
    return _may_write(instr, name)


def _fault_of(shown: LiveRung, row: Drawn, journal: _Journal) -> str | None:
    """Return what the entry of a rung says that the scan did not do."""
    holder, alone, inside = row
    passes = journal.passes.get(id(holder if alone is None else alone), {})
    if shown.ran != bool(passes):
        return f"ran is {shown.ran}"
    stored = set().union(*(journal.stored.get(id(each), set()) for each in inside))
    if left := {name for name in stored if "." not in name} - {*shown.writes}:
        return f"writes leaves out {left}"
    # A For and a break_loop() lead to what the loop writes.
    leaves = isinstance(inside[0], (ForLoopInstruction, BreakInstruction))
    named = {*shown.writes, *(() if leaves else shown.leads_to)} - {"a call", "a return"}
    if wrong := {name for name in named if not any(_can_write(each, name) for each in inside)}:
        return f"no instruction writes {wrong}"
    if not passes:
        return None
    if shown.run not in passes:
        return f"call {shown.run} did not reach it"
    item, rungs = passes[shown.run]
    if shown.powered != rungs[-1].enabled:
        return f"power is {shown.powered}"
    read = {(r.name, repr(r.value)) for each in rungs for r in each.direct_read_occurrences}
    names = {name for name, _value in read}
    values = [value for contact in shown.conditions.contacts() for value in contact.values]
    # The journal lists no read of a contact that decided nothing.  That contact can have read
    # what a rung then replaced.  The index of a loop has to be that of the pass.
    read |= {each for each in journal.values if not each[0].startswith("_forloop")}
    if alone is not None:
        # A one-shot that is done reads only its memory.
        reads = [each for each in item.direct_read_occurrences if each.domain == "tag"]
        own = {(each.name, repr(each.value)) for each in reads}
        for value in shown.reads:
            if own and (value.tag_name, repr(value.value)) not in own:
                return f"it did not use {value.tag_name} as {value.value}"
    for value in values:
        if value.tag_name in names and (value.tag_name, repr(value.value)) not in read:
            return f"it did not read {value.tag_name} as {value.value}"
    return None


def check_entries(plc: PLC, answer: LiveRungs, journal: _Journal) -> str | None:
    """Check each entry against the scan.  Return the first that agrees with no rung."""
    for shown in answer.rungs:
        rung = _rung_at(plc, _place(shown))
        texts = [each.text for each in shown.instructions]
        faults = []
        for row in _drawn(
            rung, [each for each in rung._instructions if not isinstance(each, Rung)]
        ):
            holder, alone, inside = row
            known = [_text_of(each) for each in inside]
            if (alone or holder).source_line != shown.source_line or len(inside) != len(
                texts
            ) + shown.others:
                continue
            if all(any(text.startswith(each) for each in known) for text in texts):
                faults.append(_fault_of(shown, row, journal))
        if not faults or None not in faults:
            return f"{shown.label} {texts} of call {shown.run}: {faults}"
    return None


def _text_of(instr: Any) -> str:
    if isinstance(instr, CallInstruction):
        return f'call("{instr.subroutine_name}")'
    if isinstance(instr, (BreakInstruction, ReturnInstruction)):
        return dsl_call(instr)
    return render_instruction(instr, "")[0].split(").")[0].removesuffix(")")


@pytest.mark.parametrize("seed", range(24))
def test_each_entry_agrees_with_the_passes_of_its_loop(seed: int) -> None:
    pick = random.Random(seed)
    plc = PLC(_timed_program(pick), dt=0.01)
    for _ in range(12):
        _run_on(plc, pick, 1, {})
        scan = plc._replay_rung_write_projection_at(plc.current_state.scan_id)
        answer, journal = plc.why(*_asked(plc)), _Journal(scan)
        assert check_entries(plc, answer, journal) is None, plc.current_state.scan_id
        check_reasons(answer)
        check_reasons(plc.why(_asked(plc)[plc.current_state.scan_id % len(_asked(plc))]))
        # An instruction that stored in an asked tag has an entry.
        texts = [each.text for shown in answer.rungs for each in shown.instructions]
        for instr in walk_instructions(plc._program):
            if journal.stored.get(id(instr), set()) & {*_asked(plc)}:
                assert any(text.startswith(_text_of(instr)) for text in texts), _text_of(instr)


@pytest.mark.parametrize("seed", range(4))
def test_asking_for_an_earlier_scan_changes_nothing(seed: int) -> None:
    def ran(asks: bool) -> tuple[PLC, Answers]:
        pick, kept = random.Random(seed), {}
        plc = PLC(_timed_program(pick), dt=0.01, **_HISTORIES[seed])
        plc.set_rtc(datetime(2026, 1, 1))
        for _ in range(6):
            _run_on(plc, pick, 5, kept)
            if asks:
                _check_each_scan(plc, kept)
        return plc, kept

    (asked, after), (left_alone, expected) = ran(True), ran(False)
    assert after == expected
    assert asked.current_state.tags == left_alone.current_state.tags
    for scan in asked.history.scan_ids():
        assert asked.history.at(scan).tags == left_alone.history.at(scan).tags
    assert str(asked.cause(SUM)) == str(left_alone.cause(SUM))
