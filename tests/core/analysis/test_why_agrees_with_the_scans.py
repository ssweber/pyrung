"""why() against the scan that it reads and against the next scans, on generated programs.

The programs hold what makes a dump misleading.  Some examples are a scratch tag that a
later rung overwrites, a pulse that the last rung clears, rungs that hold each other on, a
one-shot, a counter, a pointer and a pulse that clears a value and stores it again.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping, Sequence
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
    branch,
    call,
    copy,
    count_up,
    end_early,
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
from pyrung.core.analysis.causal import CausalChain
from pyrung.core.state import SystemState, value_changed
from pyrung.core.system_points import system
from pyrung.core.validation.render import render_rung_args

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


def _rung(pick: random.Random) -> None:
    contacts = [_contact(pick) for _ in range(pick.choice([0, 1, 1, 2]))]
    both = pick.choice([And, And, Or])
    with rung(*([both(*contacts)] if len(contacts) == 2 else contacts)):
        if pick.random() < 0.25:
            for _ in range(2):
                with branch(_contact(pick)):
                    _instruction(pick)
        else:
            _instruction(pick)


def _leave(pick: random.Random, leave: Callable[[], None]) -> None:
    """Add a rung that skips the rungs below it, often because of a clock."""
    count = system.sys.scan_counter
    with rung(pick.choice([count > 2, count < 3, _contact(pick)])):
        leave()


def _program(pick: random.Random, ends_early: bool) -> Program:
    with Program(strict=False) as program:
        with subroutine("Sub", strict=False):
            if ends_early:
                _rung(pick)
                _leave(pick, return_early)
            _rung(pick)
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
            _rung(pick)
        if ends_early and pick.random() < 0.7:
            _leave(pick, end_early)
            _rung(pick)
        if pick.random() < 0.5:
            _clear_and_store_again(pick)
        with rung(_contact(pick)):
            call("Sub")
        _rung(pick)
        with rung(HELD[0]):
            out(HELD[1])
        with rung():
            reset(PULSE)
            copy(0, SCRATCH)
    return program


#: The programs of these seeds can end a scan or leave a subroutine early.
ENDS_EARLY = 200_000


def _generated(seed: int, quiet_scans: int = 0) -> tuple[PLC, PLC]:
    """Return a PLC that ran a few scans, and one that starts from its tags.

    The inputs do not change in the last *quiet_scans*.
    """
    pick = random.Random(seed)
    program = _program(pick, ends_early=seed >= ENDS_EARLY)
    plc = PLC(program, dt=0.01)
    for _ in range(pick.randint(1, 6)):
        patch: dict[str, Any] = {tag.name: pick.choice([0, 3, 5]) for tag in INPUTS}
        patch["Ptr"] = pick.randint(1, 3)
        patch |= {tag.name: pick.random() < 0.5 for tag in SWITCHES}
        plc.patch(patch)
        plc.step()
    for _ in range(quiet_scans):
        plc.step()
    dump = PLC(program, dt=0.01, initial_state=SystemState().with_tags(dict(plc.state.tags)))
    return plc, dump


def written(plc: PLC) -> list[str]:
    """Return the tags of the program that its rungs write."""
    tags = [*NUMBERS, *BITS, *HELD, COUNTER.Done]
    return [tag.name for tag in tags if plc._ensure_pdg().writers_of.get(tag.name)]


Place = tuple[str | None, int]


def _label(place: Place) -> str:
    return f"r{place[1] + 1}" if place[0] is None else f"{place[0]} r{place[1] + 1}"


def _place(each: Any) -> Place:
    return each.subroutine, each.rung_index


def _writers(plc: PLC, name: str) -> set[Place]:
    pdg = plc._ensure_pdg()
    return {_place(pdg.rung_nodes[index]) for index in pdg.writers_of.get(name, ())}


def _writes(journal: Any, name: str) -> list[Any]:
    return [w for w in journal.writes if w.transition.tag_name == name]


def _last_write(plc: PLC, name: str) -> tuple[Any, Any, int] | None:
    """Return the last write to the tag in the whole history, with its journal and scan."""
    for scan in range(plc.current_state.scan_id, 0, -1):
        journal = plc._replay_rung_write_projection_at(scan)
        found = _writes(journal, name)
        if found:
            return found[-1], journal, scan
    return None


def check_steps(answer: CausalChain, journal: Any, now: Mapping[str, Any]) -> str | None:
    """Check each line against the scan, without the code that why() uses."""
    for step in answer.steps:
        name, value, place = step.transition.tag_name, step.transition.to_value, _place(step)
        runs = [run for run in journal.runs if _place(run.rung_id) == place]
        stored = [
            w.transition.to_value for w in _writes(journal, name) if _place(w.rung_id) == place
        ]
        counts = name.startswith(("T_", "Ct_"))
        if step.kind in ("attributed", "reset_active", "transient") and not counts:
            if value not in stored:
                return f"{_label(place)} did not store {value} in {name}"
        every = [w.transition.to_value for w in _writes(journal, name)]
        if step.kind == "overwritten" and not any(value_changed(v, now[name]) for v in every):
            return f"no rung overwrote what {_label(place)} stored in {name}"
        if step.kind in ("latch_blocked", "reset_blocked", "off_elsewhere"):
            here = [run for run in runs if step.branch_path in ((), *_paths(journal, run))]
            if not counts and here and all(run.enabled for run in here):
                return f"{_label(place)} was on, and is called blocked for {name}"
        if step.kind in ("waiting", "elsewhere") and not any(run.enabled for run in runs):
            return f"{_label(place)} was off, and is called on for {name}"
        read = _values_read(journal, runs)
        shown = [(t.tag_name, repr(t.to_value)) for t in step.triggers]
        shown += [(r.tag_name, repr(r.value)) for r in step.reads if r.tag_name != name]
        for tag, text in shown:
            if any(each in read for each in shown if each[0] == tag):
                # A rung and its branch can read two values, and a rung that is off skips one.
                continue
            # A timer and a counter show the count that they stored.
            if not tag.startswith(("T_", "Ct_")) and tag in dict(read) and (tag, text) not in read:
                return f"no rung read {tag} as {text}"
    return None


def _paths(journal: Any, run: Any) -> list[tuple[int, ...]]:
    return [w.branch_path for w in journal.writes_for_run(run)]


def _values_read(journal: Any, runs: list[Any]) -> set[tuple[str, str]]:
    """Return each value that the runs read, and for the other tags each value of the scan.

    A rung does not read the contacts that come after the one that decides it.
    """
    rows = list(runs)
    for run in rows:
        parent = journal.parent_run(run)
        rows += [] if parent is None or parent in rows else [parent]
    read = {
        (r.occurrence.name, repr(r.occurrence.value))
        for run in rows
        for r in journal.reads_for_run(run)
    }
    names = {name for name, _value in read}
    every = {(r.occurrence.name, repr(r.occurrence.value)) for r in journal.reads}
    for w in journal.writes:
        change = w.transition
        every |= {(change.tag_name, repr(v)) for v in (change.from_value, change.to_value)}
    return read | {each for each in every if each[0] not in names}


def check_nothing_is_left_out(plc: PLC, answer: CausalChain, asked: str) -> str | None:
    """Check that each rung and each value of the answer is accounted for."""
    ends = {end.tag_name for end in answer.ends}
    if answer.complete != (not ends):
        return "the answer does not say that a path stops"
    named: dict[str, set[str]] = {}
    for step in answer.steps:
        named.setdefault(step.transition.tag_name, set()).add(_label(_place(step)))
    explained = {asked} | ({end.tag_name for end in answer.ends if end.kind in ("kept", "default")})
    for folded in answer.folded:
        named.setdefault(folded.tag_name, set()).update(folded.rungs)
    for held in answer.held:
        named.setdefault(held.tag_name, set()).update(held.rungs())
    for tag in explained:
        for place in _writers(plc, tag):
            if _label(place) not in named.get(tag, ()):
                return f"{_label(place)} writes {tag} and is left out"
    known = {t.tag_name for t in (*answer.conjunctive_roots, *answer.resets)} | ends | set(named)
    for step in answer.steps:
        for each in (*step.triggers, *step.reads):
            if each.tag_name not in known and not each.tag_name.startswith(("T_", "Ct_")):
                return f"{each.tag_name} has no source"
    return None


def check_held(plc: PLC, answer: CausalChain) -> str | None:
    """Check what can have set a value against the rung that did, as the history shows it."""
    now = plc.state.tags
    for held in answer.held:
        found = _last_write(plc, held.tag_name)
        if found is None or value_changed(found[0].transition.to_value, held.value):
            continue
        write, journal, scan = found
        if not write.run.enabled:
            continue
        place = _place(write.rung_id)
        if place not in {_place(each) for each in held.setters}:
            return f"{_label(place)} set {held.tag_name}"
        if not held.is_short() or scan == plc.current_state.scan_id:
            continue
        contacts = render_rung_args(write.run.rung._conditions)
        for read in journal.reads_for_run(write.run):
            name = read.occurrence.name
            if (
                read.instruction is None
                and "Or(" not in contacts
                and name in {tag.name for tag in SWITCHES}
                and value_changed(read.occurrence.value, now[name])
                and name not in held.inputs
            ):
                return f"{name} set {held.tag_name}"
    return None


def check_live(plc: PLC, tag: str) -> str | None:
    """Return what is wrong with the answer of a PLC that has run."""
    answer = plc.why(tag)
    journal = plc._replay_rung_write_projection_at(plc.current_state.scan_id)
    stored = _writes(journal, tag)
    if stored and tag != "Ct_Done":
        first = answer.steps[0]
        if _place(first) != _place(stored[-1].rung_id) or first.transition.tag_name != tag:
            return "the first step is not the last rung that stored the value"
    return (
        check_steps(answer, journal, plc.state.tags)
        or check_nothing_is_left_out(plc, answer, tag)
        or check_held(plc, answer)
    )


def check_dump(plc: PLC, dump: PLC, tag: str) -> str | None:
    """Return what is wrong with the answer of a PLC that starts from the tags.

    The next scans of the PLC that ran show which rungs hold a value.
    """
    answer = dump.why(tag)
    if any(end.kind == "changing" for end in answer.ends):
        return "the next scan changes nothing"
    after = plc.fork()
    for _ in range(3):
        after.step()
        journal = after._replay_rung_write_projection_at(after.current_state.scan_id)
        for step in answer.steps:
            name, place = step.transition.tag_name, _place(step)
            if name.startswith("T_"):
                continue
            made = [
                w.transition.to_value for w in _writes(journal, name) if _place(w.rung_id) == place
            ]
            if step.kind in ("attributed", "reset_active") and not name.startswith("Ct_"):
                if step.transition.to_value not in made:
                    return f"{_label(place)} does not hold {name}"
            blocked = step.kind in ("latch_blocked", "reset_blocked") and not step.branch_path
            if blocked and any(value_changed(each, plc.state.tags[name]) for each in made):
                return f"{_label(place)} is not blocked"
        for end in answer.ends:
            if end.kind == "kept" and _writes(journal, end.tag_name):
                return f"a rung stores {end.tag_name}"
    if any(t.tag_name == "sys.scan_counter" and t.known for s in answer.steps for t in s.triggers):
        return "the dump does not hold the scan counter"
    # The two differ in what they know of the clock and in how far the timer has come.
    reads = plc._ensure_pdg().readers_of
    if not any(name.startswith("sys.") for name in reads) and "T_" not in str(answer):
        if str(answer) != str(plc.why(tag)):
            return "the PLC that ran says something else"
    return check_nothing_is_left_out(plc, answer, tag) or check_held(plc, answer)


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
_SEEDS = [*(range(start, start + 25) for start in range(0, 100, 25)), _FOUND]
_SEEDS += [range(start, start + 25) for start in range(ENDS_EARLY, ENDS_EARLY + 50, 25)]


@pytest.mark.parametrize("seeds", _SEEDS, ids=lambda seeds: str(seeds[0]))
def test_why_agrees_with_its_scan(seeds: Sequence[int]) -> None:
    for seed in seeds:
        plc, _dump = _generated(seed)
        for tag in written(plc):
            assert check_live(plc, tag) is None, (seed, tag)


@pytest.mark.parametrize("seeds", _SEEDS, ids=lambda seeds: str(seeds[0]))
def test_a_dump_says_what_holds_a_value(seeds: Sequence[int]) -> None:
    checked = 0
    for seed in seeds:
        plc, dump = _generated(seed, quiet_scans=4)
        if settled(plc):
            checked += 1
            for tag in written(plc):
                assert check_dump(plc, dump, tag) is None, (seed, tag)
    assert checked > len(seeds) // 2
