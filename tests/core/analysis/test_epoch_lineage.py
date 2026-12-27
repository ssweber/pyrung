"""The history that a fork takes from its parents, and what a later fork may see of it."""

from __future__ import annotations

from datetime import datetime

import pytest
from pyrsistent import pmap, pvector

from pyrung import PLC, Bool, Program, latch, rung, system
from pyrung.core.analysis.causal import CausalChain, EnablingCondition, Transition
from pyrung.core.condition import AnyCondition
from pyrung.core.context import RungId


def _branching_history_program() -> tuple[Program, Bool, Bool]:
    command = Bool("BranchCommand", external=True)
    seen = Bool("BranchSeen")
    with Program() as program:
        with rung(command):
            latch(seen)
    return program, command, seen


def test_inherited_history_is_clamped_at_a_historical_fork_boundary() -> None:
    program, command, seen = _branching_history_program()
    parent = PLC(program)
    parent.step()
    boundary = parent.state
    child = parent.fork(scan_id=boundary.scan_id)

    parent.patch({command.name: True})
    parent.step()
    parent_future = parent.state
    assert parent_future.tags[seen.name] is True

    assert child.history.oldest_scan_id == 0
    assert child.history.newest_scan_id == boundary.scan_id
    assert child.history.at(boundary.scan_id) == boundary
    assert not child.history.contains(parent_future.scan_id)
    with pytest.raises(KeyError):
        child.history.at(parent_future.scan_id)

    child.step()
    assert child.state.scan_id == parent_future.scan_id
    assert child.state.tags[seen.name] is False
    assert child.history.at(child.state.scan_id) == child.state
    assert child.history.at(child.state.scan_id) != parent_future

    # A second boundary must also exclude the immediate parent's later firing
    # timeline, not merely its states. Both parent branches latch ``seen`` after
    # their child was forked; neither transition belongs to the grandchild.
    grandchild = child.fork()
    child.patch({command.name: True})
    child.step()
    assert child.state.tags[seen.name] is True

    grandchild.step()
    assert grandchild.state.tags[seen.name] is False
    assert grandchild.history.previous_transition(seen) is None
    assert grandchild.cause(seen, scan=grandchild.state.scan_id) is None


def test_fork_without_log_inheritance_keeps_history_local() -> None:
    program, _command, _seen = _branching_history_program()
    parent = PLC(program)
    parent.step()
    parent.step()

    local = parent.fork(inherit_log=False)
    boundary_scan = local.state.scan_id
    assert not local._causal_lineage.sealed_epochs
    assert local.history.oldest_scan_id == boundary_scan
    assert local.history.newest_scan_id == boundary_scan
    assert local.history.contains(boundary_scan)
    assert not local.history.contains(boundary_scan - 1)
    with pytest.raises(KeyError):
        local.history.at(boundary_scan - 1)

    local.step()
    assert tuple(local.history.scan_ids()) == (boundary_scan, boundary_scan + 1)


def test_committed_transitions_cross_epoch_lineage_without_state_replay(monkeypatch) -> None:
    """A+B+C remains one cheap history under each epoch's owning overlay."""
    program, command, _seen = _branching_history_program()
    root = PLC(program)
    root.patch({command.name: True})
    root.step()

    child = root.fork()
    child.patch({command.name: False})
    child.step()
    grandchild = child.fork()
    grandchild.step()

    def forbid_state_replay(*_args, **_kwargs):
        raise AssertionError("indexed transition lookup reconstructed an old state")

    monkeypatch.setattr(type(grandchild.history), "at", forbid_state_replay)

    latest = grandchild.history.previous_transition(command)
    parent = grandchild.history.previous_transition(
        command,
        to=True,
        at_or_before=1,
    )
    assert latest == Transition(command.name, 2, True, False)
    assert parent == Transition(command.name, 1, False, True)


def test_noninherited_fork_uses_its_boundary_as_causal_initial_state() -> None:
    """A local history never borrows endpoint values from discarded ancestry."""
    program, command, _seen = _branching_history_program()
    parent = PLC(program)
    parent.patch({command.name: True})
    parent.step()

    local = parent.fork(inherit_log=False)
    local.patch({command.name: False})
    local.step()

    assert local.history.previous_transition(command) == Transition(
        command.name,
        2,
        True,
        False,
    )


@pytest.mark.parametrize("mutation", ["reboot", "restart", "trim"])
def test_child_causal_history_is_independent_of_later_parent_mutation(mutation: str) -> None:
    program, command, seen = _branching_history_program()
    parent = PLC(program, history=1000)
    parent.patch({command.name: True})
    parent.step()
    parent.step()
    child = parent.fork()
    expected_states = tuple(child.history.range(0, child.state.scan_id + 1))
    expected_cause = child.cause(seen, scan=1)
    assert expected_cause is not None

    if mutation == "reboot":
        parent.reboot()
    elif mutation == "restart":
        parent.stop()
        parent.step()
    else:
        parent._trim_history_before(parent.state.scan_id)

    assert tuple(child.history.range(0, child.state.scan_id + 1)) == expected_states
    after = child.cause(seen, scan=1)
    assert after is not None
    assert after.to_dict() == expected_cause.to_dict()


def test_fork_from_inherited_scan_discards_descendant_suffix() -> None:
    program, command, seen = _branching_history_program()
    root = PLC(program)
    root.patch({command.name: True})
    root.step()
    root.patch({command.name: False})
    root.step()
    child = root.fork()
    child.step()

    historical = child.fork(scan_id=1)

    assert tuple(historical.history.scan_ids()) == (0, 1)
    assert historical.state == root.history.at(1)
    cause = historical.cause(seen, scan=1)
    assert cause is not None
    assert cause.scan_id == 1


def test_composite_observed_writers_checks_both_owned_alternating_parities() -> None:
    parent = PLC(logic=[])
    parent.run(3)
    timelines = parent._rung_firing_timelines
    timelines.append(7, 1, pmap({"EvenWrite": True}))
    timelines.append(7, 2, pmap({"OddWrite": True}))
    timelines.append(7, 3, pmap({"EvenWrite": True}))

    both = parent.fork(scan_id=3)
    assert both._causal_rung_firing_timelines.observed_writers_of("EvenWrite") == {7}
    assert both._causal_rung_firing_timelines.observed_writers_of("OddWrite") == {7}

    # The stored range includes both patterns, but this historical branch owns
    # only its first parity. The future odd write must not leak through payload.
    clipped = parent.fork(scan_id=1)
    assert clipped._causal_rung_firing_timelines.observed_writers_of("EvenWrite") == {7}
    assert clipped._causal_rung_firing_timelines.observed_writers_of("OddWrite") == set()


def test_historical_fork_uses_executing_epochs_rtc_base() -> None:
    root = PLC(logic=[])
    root.set_rtc(datetime(2024, 1, 2, 3, 4, 5))
    root.step()
    expected = root._system_runtime._rtc_now(root.state)
    child = root.fork()
    child.set_rtc(datetime(2035, 6, 7, 8, 9, 10))
    child.step()

    historical = child.fork(scan_id=1)

    assert historical._system_runtime._rtc_now(historical.state) == expected


def test_child_trim_and_reboot_reset_only_its_retained_floor() -> None:
    parent = PLC(logic=[], history=1000)
    parent.run(2)
    child = parent.fork()
    child.run(2)

    child._trim_history_before(3)
    assert child.history.oldest_scan_id == 3
    assert tuple(child.history.scan_ids()) == (3, 4)
    assert not child._causal_lineage.sealed_epochs

    child.reboot()
    assert child.history.oldest_scan_id == 0
    assert tuple(child.history.scan_ids()) == (0,)
    assert not child._causal_lineage.sealed_epochs


def test_repeated_boundary_forks_do_not_create_executed_empty_epochs() -> None:
    root = PLC(logic=[])
    root.step()
    child = root.fork().fork().fork()

    assert [(first, last) for _owner, first, last in child._causal_epoch_intervals()] == [(0, 1)]

    child.step()
    assert [(first, last) for _owner, first, last in child._causal_epoch_intervals()] == [
        (0, 1),
        (2, 2),
    ]


def test_causal_lineage_owns_boundary_and_preclips_covering_epochs() -> None:
    root = PLC(logic=[])
    root.run(2)
    child = root.fork()
    child.run(2)

    parent_epoch = child._causal_lineage.sealed_epochs[-1]
    assert child._causal_lineage.owner_at(2).epoch is parent_epoch
    assert child._causal_lineage.owner_at(3).epoch.first_scan == 3
    assert child._causal_lineage.owner_at(5) is None
    covering = list(child._causal_lineage.epochs_covering(1, 3))
    assert [(first, last) for _epoch, first, last in covering] == [(1, 2), (3, 3)]
    assert covering[0][0] is parent_epoch
    assert covering[1][0].first_scan == 3


def test_causal_lineage_newest_clamps_each_epoch_and_range_spans_lineage() -> None:
    program, command, _seen = _branching_history_program()
    root = PLC(program)
    root.patch({command.name: True})
    root.step()  # Root rung firing at scan 1.
    root.patch({command.name: False})
    root.step()

    child = root.fork()
    child.patch({command.name: True})
    child.step()  # Child rung firing at scan 3.
    child.patch({command.name: False})
    child.step()
    grandchild = child.fork()
    grandchild.step()

    selected = frozenset({RungId(None, 0)})
    assert grandchild._node_latest_firing_at_or_before(selected, 5) == 3
    assert grandchild._node_latest_firing_at_or_before(selected, 2) == 1
    assert [state.scan_id for state in grandchild._causal_history_range(1, 6)] == [
        1,
        2,
        3,
        4,
        5,
    ]

    # Even a corrupt epoch-local index containing a post-fork entry cannot
    # leak it: newest passes the parent its owned boundary, not the query tip.
    parent_epoch = grandchild._causal_lineage.sealed_epochs[0]
    parent_epoch.rung_firing_timelines.append(99, 2, pmap({"Leak": True}))
    parent_epoch.rung_firing_timelines.append(99, 3, pmap({"Leak": True}))
    assert (
        grandchild._node_latest_firing_at_or_before(
            frozenset({RungId(None, 99)}),
            5,
        )
        == 2
    )
