"""why() against cause() and against the next scans, on small generated programs.

The programs hold what makes a dump misleading.  Some examples are a scratch tag that a
later rung overwrites, a pulse that the last rung clears, rungs that hold each other on, a
one-shot and a counter.
"""

from __future__ import annotations

import random
from typing import Any

import pytest

from pyrung import (
    PLC,
    And,
    Bool,
    Counter,
    Int,
    Or,
    Program,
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
from pyrung.core.analysis.causal import CausalChain
from pyrung.core.state import SystemState, value_changed
from pyrung.core.system_points import system

INPUTS = [Int("A", external=True), Int("D", external=True)]
SWITCHES = [Bool(name, external=True) for name in ("Go", "Stop", "Mode")]
NUMBERS = [Int("Tmp"), Int("X"), Int("Y")]
BITS = [Bool("Lamp"), Bool("Motor"), Bool("Ready")]
TIMER = Timer("T")
COUNTER = Counter("Ct")
PULSE, SCRATCH = Bool("Pulse"), Int("Scratch")
HELD = [Bool("Held1"), Bool("Held2")]


def _contact(pick: random.Random) -> Any:
    kind = pick.randrange(8)
    if kind < 3:
        tag = pick.choice(SWITCHES + BITS)
        return ~tag if pick.random() < 0.3 else tag
    if kind < 6:
        number = pick.choice(NUMBERS + INPUTS)
        return pick.choice([number > 3, number == 5, number != 0, number <= 2])
    if kind == 6:
        return pick.choice([system.sys.first_scan, TIMER.Done, COUNTER.Done, COUNTER.Acc >= 1])
    return pick.choice([rise(pick.choice(SWITCHES)), PULSE, SCRATCH == 5, *HELD])


def _instruction(pick: random.Random) -> None:
    kind = pick.randrange(9)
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
    else:
        out(bit)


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
        with rung(_contact(pick)):
            count_up(COUNTER, 2).reset(pick.choice(SWITCHES))
        with rung(rise(pick.choice(SWITCHES))):
            out(PULSE)
        with rung(pick.choice(SWITCHES)):
            copy(5, SCRATCH, oneshot=True)
        with rung(Or(_contact(pick), HELD[1])):
            out(HELD[0])
        for _ in range(pick.randint(3, 7)):
            _rung(pick)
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
    for _ in range(pick.randint(1, 5)):
        patch: dict[str, Any] = {tag.name: pick.choice([0, 3, 5]) for tag in INPUTS}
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
    if kinds - {"limit"} or answer.complete != (not kinds):
        return f"{kinds} is no end for a whole history"
    if "limit" in kinds and "not followed further back" not in str(answer):
        return "a path ends in silence"
    recorded = plc.cause(tag)
    if recorded is None or not recorded.steps:
        return None
    first, last = recorded.steps[0], answer.steps[0]
    scan = last.transition.scan_id
    if scan not in (first.transition.scan_id, plc.current_state.scan_id):
        return "another scan"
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
    ):
        # cause() does not tell these writes or branches apart.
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
    named = {t.tag_name for t in answer.conjunctive_roots + answer.ambiguous_roots}
    for name in (t.tag_name for t in answer.unexplained):
        # The other tags have holders that need no start.
        holding = {t.tag_name for t in dump.why(name).conjunctive_roots}
        missing = {t.tag_name for t in plc.why(name).conjunctive_roots} - named - holding
        if missing:
            return f"{missing} started {name}"
    if not answer.complete and not answer.unexplained:
        return "a path ends in silence"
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


@pytest.mark.parametrize("seeds", [range(start, start + 25) for start in range(0, 100, 25)])
def test_why_agrees_with_cause(seeds: range) -> None:
    for seed in seeds:
        plc, _dump = _generated(seed)
        for tag in written(plc):
            assert check_live(plc, tag) is None, (seed, tag)


@pytest.mark.parametrize("seeds", [range(start, start + 25) for start in range(0, 100, 25)])
def test_a_dump_says_what_holds_a_value(seeds: range) -> None:
    checked = 0
    for seed in seeds:
        plc, dump = _generated(seed, quiet_scans=4)
        if settled(plc):
            checked += 1
            for tag in written(plc):
                assert check_dump(plc, dump, tag) is None, (seed, tag)
    assert checked > 10
