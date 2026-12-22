"""why() against cause() on small generated programs.

The programs hold what makes a snapshot misleading: a scratch tag that a later rung
overwrites, a default that a later rung replaces, latches, branches, a subroutine, a
one-shot and system contacts.
"""

from __future__ import annotations

import random
from typing import Any

import pytest

from pyrung import (
    PLC,
    And,
    Bool,
    Int,
    Program,
    Timer,
    branch,
    call,
    copy,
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


def _contact(pick: random.Random) -> Any:
    kind = pick.randrange(8)
    if kind < 3:
        tag = pick.choice(SWITCHES + BITS)
        return ~tag if pick.random() < 0.3 else tag
    if kind < 6:
        number = pick.choice(NUMBERS + INPUTS)
        return pick.choice([number > 3, number == 5, number != 0, number <= 2])
    if kind == 6:
        return pick.choice([system.sys.first_scan, TIMER.Done])
    return rise(pick.choice(SWITCHES))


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
    with rung(*([And(*contacts)] if len(contacts) == 2 else contacts)):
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
        for _ in range(pick.randint(3, 7)):
            _rung(pick)
        with rung(_contact(pick)):
            call("Sub")
        _rung(pick)
    return program


def _generated(seed: int) -> tuple[PLC, PLC]:
    """Return a PLC that ran a few scans, and one that starts from its tags."""
    pick = random.Random(seed)
    program = _program(pick)
    plc = PLC(program, dt=0.01)
    for _ in range(pick.randint(1, 5)):
        patch: dict[str, Any] = {tag.name: pick.choice([0, 3, 5]) for tag in INPUTS}
        patch |= {tag.name: pick.random() < 0.5 for tag in SWITCHES}
        plc.patch(patch)
        plc.step()
    dump = PLC(program, dt=0.01, initial_state=SystemState().with_tags(dict(plc.state.tags)))
    return plc, dump


def written(plc: PLC) -> list[str]:
    """Return the tags of the program that its rungs write."""
    return [tag.name for tag in NUMBERS + BITS if plc._ensure_pdg().writers_of.get(tag.name)]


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
    if "?" in str(answer) or answer.ambiguous_roots or answer.confidence != 1.0:
        return "uncertain"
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
    read = {(r.occurrence.name, repr(r.occurrence.value)) for r in journal.reads}
    # A rung does not read a contact after one that is off.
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
    """Return what is wrong with the answer of a PLC that starts from the tags."""
    answer, live, recorded = dump.why(tag), plc.why(tag), plc.cause(tag)
    # One more scan shows which rung stores the value again, and from what.
    again = dump.fork()
    again.step()
    journal = again._replay_rung_write_projection_at(again.current_state.scan_id)
    stores_again = {
        (write.transition.tag_name, write.rung_id.subroutine, write.rung_id.rung_index)
        for write in journal.writes
        if not value_changed(
            write.transition.to_value, dump.state.tags.get(write.transition.tag_name)
        )
    }

    reached = {(r.tag_name, repr(r.to_value)) for r in live.conjunctive_roots}
    reached |= {(r.occurrence.name, repr(r.occurrence.value)) for r in journal.reads}
    # A rung that is off does not read each contact that keeps it off.
    reached |= {
        (t.tag_name, repr(dump.state.tags.get(t.tag_name)))
        for step in answer.steps
        if step.kind == "latch_blocked"
        for t in step.triggers
    }
    if recorded is not None:
        reached |= {(r.tag_name, repr(r.value)) for r in recorded.roots}
    for root in answer.conjunctive_roots:
        if (root.tag_name, repr(root.to_value)) not in reached:
            return f"{root.tag_name} is called certain"

    shown = _writers(answer)
    certain = {
        writer
        for writer, step in zip(shown, answer.steps, strict=True)
        if not step.uncertain
        and step.kind in ("attributed", "reset_active")
        # The value that a rung stored in the middle of the scan is not in the tags.
        and not value_changed(
            step.transition.to_value, dump.state.tags.get(step.transition.tag_name)
        )
    }
    for writer in certain - set(_writers(live)) - stores_again:
        return f"{writer} is called certain"
    explained = {name for name, *_ in certain}
    stored = set(_writers(recorded)) if recorded is not None else set()
    for writer in _writers(live):
        # A certain step explains its tag without the rung that stored it first.
        if writer[0] in explained:
            break
        if writer in stored and writer not in shown:
            return f"{writer} is missing"
    return None


@pytest.mark.parametrize("seeds", [range(start, start + 25) for start in range(0, 100, 25)])
def test_why_agrees_with_cause(seeds: range) -> None:
    for seed in seeds:
        plc, dump = _generated(seed)
        for tag in written(plc):
            assert check_live(plc, tag) is None, (seed, tag)
            assert check_dump(plc, dump, tag) is None, (seed, tag)
