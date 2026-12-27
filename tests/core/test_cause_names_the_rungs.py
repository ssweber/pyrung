"""Test that ``cause()`` names the rungs that ran, with the values that each contact read."""

from __future__ import annotations

from typing import Any

import pytest

from pyrung.core import (
    PLC,
    And,
    Bool,
    Int,
    Or,
    Program,
    branch,
    call,
    copy,
    latch,
    out,
    reset,
    rise,
    subroutine,
)
from pyrung.core.memory_block import IntBlock
from pyrung.core.program import rung

A, B, M, N, X, Y, Z, Go = (Bool(name) for name in ("A", "B", "M", "N", "X", "Y", "Z", "Go"))


def _rungs(plc: PLC, tag: Any, scan: int | None = None) -> list[str]:
    """Return the lines of the answer that name a rung."""
    lines = [line.strip() for line in str(plc.cause(tag, scan=scan)).splitlines()]
    return [line for line in lines if line.startswith(("on ", "off "))]


def _after(program: Program, *patches: dict[str, Any]) -> PLC:
    """Run one scan for each entry of *patches*."""
    plc = PLC(program)
    for patch in patches:
        plc.patch(patch)
        plc.step()
    return plc


def test_a_tag_that_never_changed_has_no_cause() -> None:
    with Program() as program:
        with rung():
            out(X)
    plc = _after(program, {}, {})
    assert plc.cause("NonExistent") is None
    assert plc.cause(X, scan=2) is None


def test_the_worked_example_of_the_docs() -> None:
    Pressure, Permissive, Faulted = Bool("Pressure"), Bool("Permissive"), Bool("Faulted")
    Tripped, Reset, Horn = Bool("Tripped"), Bool("Reset"), Bool("Horn")
    with Program() as program:
        with rung(And(Pressure, Permissive, ~Faulted)):
            latch(Tripped)
        with rung(And(Tripped, Reset)):
            reset(Tripped)
        with rung(Tripped):
            out(Horn)
    plc = _after(program, {"Permissive": True}, {}, {"Pressure": True}, {})
    answer = plc.cause(Tripped)
    assert answer is not None and answer.scan_id == 3
    assert "from outside the program: Pressure False->True" in str(answer)
    assert _rungs(plc, Tripped) == [
        "on  r1: latch(Tripped) -- Pressure(False->True), Permissive(True), ~Faulted(False)"
        "    [was off]"
    ]


def test_an_or_marks_the_part_that_passes_no_power() -> None:
    with Program() as program:
        with rung(Or(A, B)):
            latch(X)
    assert _rungs(_after(program, {"A": True}), X) == ["on  r1: latch(X) -- Or(A(True), *B(False))"]


def test_a_fork_answers_for_the_scan_that_its_parent_ran() -> None:
    with Program() as program:
        with rung(A):
            latch(X)
    parent = _after(program, {}, {"A": True})
    child = parent.fork()
    assert str(child.cause(X, scan=2)) == str(parent.cause(X, scan=2))
    assert _rungs(child, X, scan=2) == ["on  r1: latch(X) -- A(False->True)    [was off]"]


def test_a_command_that_the_same_scan_clears_is_named_with_the_value_it_had() -> None:
    Enter = Bool("Enter", external=True)
    Execute, Door = Bool("Execute"), Bool("Door", external=True)
    State, Command, Requested = Int("State"), Int("Command"), Int("Requested")
    with Program() as program:
        with rung(State == 6):
            out(Execute)
        with rung(Enter):
            copy(6, State)
        with rung(Execute, ~Door):
            copy(4, Command)
        with rung(Command == 4):
            copy(10, Requested)
        with rung(Requested != 0):
            copy(Requested, State)
            copy(0, Requested)
            copy(0, Command)
    plc = _after(program, {"Enter": True}, {"Enter": False})
    tags = plc.state.tags
    assert (tags["State"], tags["Command"], tags["Requested"]) == (10, 0, 0)
    rungs = _rungs(plc, State)
    assert "on  r4: copy(10, Requested) -- Command(0->4) == 4    [was off]" in rungs
    assert "on  r3: copy(4, Command) -- Execute(False->True), ~Door(False)    [was off]" in rungs


@pytest.mark.parametrize("mode", ["ModeA", "ModeB"])
def test_a_write_in_a_subroutine_names_the_subroutine(mode: str) -> None:
    ModeA, ModeB = Bool("ModeA", external=True), Bool("ModeB", external=True)

    @subroutine("Shared")
    def shared() -> None:
        with rung(Go):
            latch(X)

    with Program() as program:
        with rung(ModeA):
            call(shared)
        with rung(ModeB):
            call(shared)
        with rung(X):
            out(Y)
    plc = _after(program, *[{mode: True}] * 20, {"Go": True})
    assert _rungs(plc, X) == ["on  Shared r1: latch(X) -- Go(False->True)    [was off]"]


def test_a_second_call_does_not_replace_the_call_that_wrote() -> None:
    Gate, Output = Bool("Gate"), Int("Output")

    @subroutine("Twice")
    def twice() -> None:
        with rung(Gate):
            copy(1, Output)

    with Program(strict=False) as program:
        with rung():
            latch(Gate)
            call(twice)
        with rung():
            reset(Gate)
            call(twice)
    assert _rungs(_after(program, {}), Output)[0] == "on  Twice r1: copy(1, Output) -- Gate(True)"


def test_a_contact_that_the_subroutine_resets_below_is_named_as_it_was_read() -> None:
    @subroutine("Consume")
    def consume() -> None:
        with rung(M):
            latch(X)
        with rung(M):
            reset(M)

    with Program() as program:
        with rung(Go):
            call(consume)
    plc = _after(program, {"Go": True}, {"M": True})
    assert (plc.state.tags["X"], plc.state.tags["M"]) == (True, False)
    assert _rungs(plc, X) == ["on  Consume r1: latch(X) -- M(False->True)    [was off]"]


def test_a_bit_set_and_reset_in_one_scan_is_followed_to_its_writer() -> None:
    @subroutine("UseAndReset")
    def use_and_reset() -> None:
        with rung(M):
            latch(X)
        with rung():
            reset(M)

    with Program() as program:
        with rung(rise(A)):
            copy(A, M)
            call(use_and_reset)
    assert _rungs(_after(program, {"A": True}), X)[:2] == [
        "on  UseAndReset r1: latch(X) -- M(True)",
        'on  r1: copy(A(True), M), call("UseAndReset") -- rise(A(True))',
    ]


def test_a_copy_through_a_pointer_into_a_big_block_names_the_slot() -> None:
    Source, Pointer = Int("Source"), Int("Pointer")
    big = IntBlock(1, 2000, name="Big")
    with Program() as program:
        with rung(A):
            copy(42, Source)
            copy(500, Pointer)
        with rung():
            copy(Source, big[Pointer])
    assert _rungs(_after(program, {"A": True}), "Big500") == [
        "on  r2: copy(Source(42), Big[Pointer(500)]) to Big500 -- no condition",
        "on  r1: copy(42, Source), copy(500, Pointer) -- A(True)",
    ]


# A branch does not read the contacts above it again. A write above the branch to one of them
# does not reach the branch.


def test_a_branch_shows_the_value_that_the_trunk_read() -> None:
    with Program(strict=False) as program:
        with rung(A):
            reset(A)
            with branch(B):
                out(Y)
    plc = _after(program, {}, {"A": True, "B": True})
    assert (plc.state.tags["Y"], plc.state.tags["A"]) == (True, False)
    assert (
        _rungs(plc, Y)[0]
        == "on  r1 branch 1: out(Y) -- A(False->True), B(False->True)    [was off]"
    )


def _nested_branches() -> Program:
    with Program(strict=False) as program:
        with rung(A):
            with branch(M):
                reset(M)
                with branch(N):
                    out(Y)
    return program


def test_a_nested_branch_shows_the_value_that_the_middle_branch_read() -> None:
    plc = _after(_nested_branches(), {"A": True}, {"M": True, "N": True})
    assert (plc.state.tags["Y"], plc.state.tags["M"]) == (True, False)
    assert _rungs(plc, Y)[0] == (
        "on  r1 branch 1 branch 1: out(Y) -- A(True), M(False->True), N(False->True)    [was off]"
    )


def test_a_branch_run_finds_the_view_that_each_contact_was_read_on() -> None:
    program = _nested_branches()
    plc = _after(program, {"A": True, "M": True, "N": True})
    capture = plc._replay_capture_at(plc.state.scan_id)
    assert capture is not None
    trunk, middle, inner = sorted(capture.runs, key=lambda run: run.depth)
    a_cond, m_cond, n_cond = inner.rung._conditions
    assert trunk.inherited_views == ()
    assert inner.condition_view(a_cond) is trunk.view
    assert inner.condition_view(m_cond) is middle.view
    assert inner.condition_view(n_cond) is inner.view
    assert inner.view is not None and inner.view.get_tag("M") is False
    assert m_cond.evaluate(inner.condition_view(m_cond)) is True


def test_one_condition_object_on_two_rows_is_read_on_each_row() -> None:
    shared = Or(A, Z)
    with Program(strict=False) as program:
        with rung(Go, shared):
            reset(A)
            latch(Z)
            with branch(shared):
                out(Y)
    # The trunk read A on. The branch read Z on, because the trunk reset A above it.
    assert _rungs(_after(program, {"A": True}, {"Go": True}), Y)[0] == (
        "on  r1 branch 1: out(Y) -- Go(False->True), Or(A(True), *Z(False)), "
        "Or(*A(True->False), Z(False->True))    [was off]"
    )
