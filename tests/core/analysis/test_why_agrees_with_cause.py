"""why() against cause() and against the next scans, on small generated programs.

The programs hold what makes a dump misleading.  Some examples are a scratch tag that a
later rung overwrites, a pulse that the last rung clears, rungs that hold each other on, a
one-shot, a counter, a pointer and a pulse that clears a value and stores it again.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from math import inf as math_inf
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
    latch,
    math,
    on_delay,
    out,
    reset,
    rise,
    rung,
    subroutine,
)
from pyrung.core.analysis.causal import CausalChain, Transition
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


def _program(pick: random.Random) -> Program:
    with Program(strict=False) as program:
        with subroutine("Sub"):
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


def _generated(seed: int, quiet_scans: int = 0) -> tuple[PLC, PLC]:
    """Return a PLC that ran a few scans, and one that starts from its tags.

    The inputs do not change in the last *quiet_scans*.
    """
    pick = random.Random(seed)
    program = _program(pick)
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


def _last_write(plc: PLC, name: str, scan: int, before: float = math_inf) -> Any:
    """Return the last write to the tag up to a place in a scan, whatever it changed."""
    while scan > 0:
        journal = plc._replay_rung_write_projection_at(scan)
        found = [w for w in journal.writes if w.transition.tag_name == name and w.ordinal < before]
        if found:
            return found[-1]
        scan, before = scan - 1, math_inf
    return None


def _was_reset(journal: Any, run: Any) -> bool:
    """Return whether the run left the count at 0."""
    writes = journal.writes_for_run(run)
    return [w.transition.to_value for w in writes if w.transition.tag_name == "Ct_Acc"] == [0]


def _what_is_missing(plc: PLC, answer: CausalChain) -> str | None:
    """Check each step against the scan that it names, without the code that why() uses."""
    ends = {end.tag_name for end in answer.ends}
    known = {t.tag_name for t in answer.conjunctive_roots} | ends
    rungs = {(s.transition.tag_name, s.subroutine, s.rung_index) for s in answer.steps}
    for step in answer.steps:
        if step.kind in ("latch_blocked", "reset_blocked", "reset_inconsistent"):
            continue
        if step.kind in ("waiting", "overwritten"):
            # The rung did not store the value that the step shows.
            continue
        name, scan = step.transition.tag_name, step.transition.scan_id
        journal = plc._replay_rung_write_projection_at(scan)
        writes = [
            w
            for w in journal.writes
            if (w.transition.tag_name, w.rung_id.subroutine, w.rung_id.rung_index)
            == (name, step.subroutine, step.rung_index)
            and w.transition.to_value == step.transition.to_value
            and w.branch_path == step.branch_path
        ]
        if not writes:
            return f"no rung stored {name} in scan {scan}"
        run = writes[-1].run
        if name == "Ct_Done" and _was_reset(journal, run):
            continue
        shown = {t.tag_name for t in step.triggers} | {r.tag_name for r in step.reads}
        for read in journal.reads_for_run(run):
            source, tag = read.occurrence.source, read.occurrence.name
            counts = tag.startswith(("T_", "Ct_"))
            made = [w for w in journal.writes_for_run(run) if w.transition.tag_name == tag]
            if counts and not (read.occurrence.value and made and made[-1].transition.to_value):
                continue
            if read.instruction is not None and (counts or tag == name):
                wrote = _last_write(plc, tag, scan, read.ordinal)
                before = _last_write(plc, tag, scan - 1)
                if (
                    not tag.startswith("T_")
                    and read.instruction is writes[-1].instruction
                    and wrote is not None
                    and wrote.instruction is not None
                    and wrote.instruction.instruction is read.instruction.instruction
                    and before is not None
                    and wrote.rung_id == before.rung_id == run.rung_id
                    and wrote.run.enabled
                    and value_changed(wrote.transition.from_value, wrote.transition.to_value)
                    and answer.complete
                    and tag == name
                ):
                    return f"earlier counts of {tag} are left out"
                continue
            contacts = render_rung_args(run.rung._conditions)
            if (
                read.instruction is None
                and run.enabled
                and not counts
                and tag not in shown
                and "Or(" not in contacts
            ):
                return f"{tag} is missing in the contacts of {name}"
            if tag not in shown or tag.startswith(("sys.", "T_", "Ct_")) or source == "resolved":
                continue
            if read.instruction is None and tag not in {t.tag_name for t in step.triggers}:
                # The rung reads the tag twice.  The step shows the other read.
                continue
            wrote = _last_write(plc, tag, scan, read.ordinal)
            if wrote is None:
                if tag not in known and tag not in {each[0] for each in rungs}:
                    return f"{tag} has no source"
            elif (tag, wrote.rung_id.subroutine, wrote.rung_id.rung_index) not in rungs and (
                tag not in ends
            ):
                return f"another rung stored {tag} last"
    return None


Writer = tuple[str, str | None, int]


def _writers(chain: CausalChain, tag: str | None = None) -> list[Writer]:
    return [
        (s.transition.tag_name, s.subroutine, s.rung_index)
        for s in chain.steps
        if tag in (None, s.transition.tag_name)
    ]


def _shares_its_rung(plc: PLC, writer: Writer) -> bool:
    """Return whether two branches of the rung write the tag.  cause() can mix them up."""
    pdg = plc._ensure_pdg()
    nodes = [pdg.rung_nodes[index] for index in pdg.writers_of[writer[0]]]
    return sum((node.subroutine, node.rung_index) == writer[1:] for node in nodes) > 1


def check_live(plc: PLC, tag: str) -> str | None:
    """Return what is wrong with the answer of a PLC that has its history."""
    answer = plc.why(tag)
    kinds = {end.kind for end in answer.ends} - {"power_on"}
    if kinds - {"limit", "earlier_counts"} or answer.complete != (not kinds):
        return f"{kinds} is no end for a whole history"
    if "limit" in kinds and "not followed further back" not in str(answer):
        return "a path ends in silence"
    stored_last = _last_write(plc, tag, plc.current_state.scan_id)
    if stored_last is not None and tag != "Ct_Done":
        by = (tag, stored_last.rung_id.subroutine, stored_last.rung_id.rung_index)
        if not answer.steps or by != _writers(answer)[0]:
            return "the first step is not the last rung that stored the value"
    missing = _what_is_missing(plc, answer)
    if missing:
        return missing
    recorded = plc.cause(tag)
    if recorded is None or not recorded.steps:
        return None
    first, last = recorded.steps[0], answer.steps[0]
    scan = last.transition.scan_id
    journal = plc._replay_rung_write_projection_at(scan)
    stored = journal.final_write(tag)
    writer = (tag, last.subroutine, last.rung_index)
    if stored is None or writer != (tag, stored.rung_id.subroutine, stored.rung_id.rung_index):
        return "another rung stored the value last"
    if scan != first.transition.scan_id:
        # The rung stores the value again.  cause() explains the change before that.
        return None
    shown = {(t.tag_name, repr(t.to_value)) for t in last.triggers}
    shown |= {(r.tag_name, repr(r.value)) for r in last.reads if r.tag_name != tag}
    read: set[tuple[str, str]] = set()
    run = stored.run
    while run is not None:
        read |= {(r.occurrence.name, repr(r.occurrence.value)) for r in journal.reads_for_run(run)}
        run = journal.parent_run(run)
    # A timer and a counter show the count that they stored.
    read |= {
        (w.transition.tag_name, repr(w.transition.to_value))
        for w in journal.writes
        if w.transition.tag_name in ("T_Acc", "Ct_Acc")
    }
    # A rung does not read the contacts that come after the one that decides it.
    if {each for each in shown if each[0] in dict(read)} - read:
        return "no rung read that value"
    if writer not in _writers(recorded, tag):
        return "cause() names another rung"
    if (
        stored.branch_path
        or sum(write.transition.tag_name == tag for write in journal.writes) > 1
        or _shares_its_rung(plc, writer)
        or (tag == "Ct_Done" and (not stored.run.enabled or _was_reset(journal, stored.run)))
    ):
        # cause() does not tell these writes or branches apart.  It also names the contacts of
        # a counter that its reset cleared.
        return None
    names = {t.tag_name for t in last.triggers} | {r.tag_name for r in last.reads}
    expected = {t.tag_name for t in first.triggers} | {e.tag_name for e in first.enablers}
    if expected - names - {tag}:
        return "a source is missing"
    return None


def check_dump(plc: PLC, dump: PLC, tag: str) -> str | None:
    """Return what is wrong with the answer of a PLC that starts from the tags.

    The next scans of the PLC that ran show which rungs hold a value.  Its history shows
    which inputs started it.
    """
    answer = dump.why(tag)
    if any(end.kind == "changing" for end in answer.ends):
        return "the next scan changes nothing"
    after = plc.fork()
    for _ in range(3):
        after.step()
        journal = after._replay_rung_write_projection_at(after.current_state.scan_id)
        stored = {
            (w.transition.tag_name, w.rung_id.subroutine, w.rung_id.rung_index): set()
            for w in journal.writes
        }
        for w in journal.writes:
            rung_id = w.rung_id
            stored[w.transition.tag_name, rung_id.subroutine, rung_id.rung_index].add(
                repr(w.transition.to_value)
            )
        for writer, step in zip(_writers(answer), answer.steps, strict=True):
            if writer[0].startswith("T_"):
                continue
            holds = repr(step.transition.to_value) in stored.get(writer, set())
            if step.kind in ("attributed", "reset_active") and not holds:
                return f"{writer} does not hold the value"
            changes = stored.get(writer, set()) - {repr(dump.state.tags.get(writer[0]))}
            blocked = step.kind in ("latch_blocked", "reset_blocked")
            if blocked and changes and not _shares_its_rung(plc, writer):
                return f"{writer} is not blocked"
        for end in answer.ends:
            if end.kind == "kept" and any(writer[0] == end.tag_name for writer in stored):
                return f"a rung stores {end.tag_name}"
        for step in answer.steps:
            for each in (*step.triggers, *step.reads):
                value = each.to_value if isinstance(each, Transition) else each.value
                if (
                    each.tag_name.startswith(("T_", "Ct_"))
                    and value is not None
                    and value != dump.state.tags[each.tag_name]
                ):
                    return f"the dump holds another value of {each.tag_name}"
            if any(t.tag_name == "sys.scan_counter" and t.known for t in step.triggers):
                return "the dump does not hold the scan counter"
    others = {t.tag_name for t in answer.ambiguous_roots}
    shown = {(t.tag_name, repr(t.to_value)) for t in answer.conjunctive_roots}
    names_rungs = "can be set by" in str(answer) or not answer.starters_known
    unexplained = {t.tag_name for t in answer.unexplained}
    # The reader does not ask what cleared another tag, so its inputs count as shown.
    cleared = {end.tag_name for end in answer.ends if not end.value} - unexplained
    shown |= {
        (t.tag_name, repr(t.to_value)) for each in cleared for t in plc.why(each).conjunctive_roots
    }
    for name in unexplained:
        # The other tags have holders that need no start.  An input that is shown at its
        # present value does not say that another value started the tag.
        wrote = _last_write(plc, name, plc.current_state.scan_id)
        if wrote is None:
            continue
        holding = {(t.tag_name, repr(t.to_value)) for t in dump.why(name).conjunctive_roots}
        live = plc.why(name)
        # A scan counter that only blocks a rung started nothing.
        counter = any(
            t.tag_name == "sys.scan_counter"
            for step in live.steps
            if step.kind != "latch_blocked"
            for t in step.triggers
        )
        for root in live.conjunctive_roots:
            if root.tag_name == "sys.scan_counter" and not counter:
                continue
            if (root.tag_name, repr(root.to_value)) in shown | holding:
                continue
            if root.tag_name not in others and not names_rungs:
                return f"{root.tag_name} started {name}"
        if wrote.run.enabled:
            by = (name, wrote.rung_id.subroutine, wrote.rung_id.rung_index)
            setters = {(s.tag_name, s.subroutine, s.rung_index) for s in answer.setters}
            if by not in setters:
                return f"r{by[2] + 1} can set {name}"
    quiet = [end for end in answer.ends if end.tag_name not in unexplained]
    if not answer.complete and all(end.kind == "power_on" for end in answer.ends):
        return "a path ends in silence"
    if any(end.value for end in quiet if end.kind in ("kept", "own_count", "loop", "not_in_dump")):
        return "the answer does not say that a value has no start"
    return None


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
_FOUND = [10113, 10148, 10223, 30132, 60028, 80080, 80234, 80235, 90034, 90078]
_SEEDS = [*(range(start, start + 25) for start in range(0, 100, 25)), _FOUND]


@pytest.mark.parametrize("seeds", _SEEDS, ids=lambda seeds: str(seeds[0]))
def test_why_agrees_with_cause(seeds: Sequence[int]) -> None:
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
