"""Remove temporary logic that a reached plan does not need, found by running the plan without it.

The pilot installs temporary logic when the trace says an input has to stay where it is
through a wait.  Often nothing would have moved the input.  A plain Set holds it as well,
or the program holds it itself.  The trace can't always tell, but running the plan can.

So once a plan has reached, each piece of temporary logic is tried in the order it went in.
The plan is run again from its anchor without the logic, and then with a Set of the logic's
value in its place.  The simpler plan is kept only if it still reaches the goal on the same
scan, with nothing to avoid on the way.  Each wait watches the avoid checks as the drive's
own seeks do, and every check is judged again where each wait ends.  A check that raises on
a try's state ends that try, not how().  That state is not the plan's, and the plan the
drive found stands.

A release (logic holding an input False) is tried as a Set first, so a command that the
plan lets go of stays let go of.  When that Set comes too soon for a person (below), the
release is tried left out, and the command may stay pressed.  A note on the relation that an
install satisfies goes with its Set.  The relation is the requirement and the value is an
example.  An install of several rungs with notes stays, because its notes don't say which
note belongs to which rung.

A person can't make two moves less than a second apart.  So a Set isn't tried when another
Set that the text prints comes less than a second before or after it.  Sets on one scan
count as one move, because one Data View write makes them all.  The logic is then tried only
left out, as for an input that nothing can Set.

The text leaves out a patch of an input that the logic holds.  So logic over an input that
the recording patches to its value where the logic goes in is only ever that Set (or stays,
when the Set comes too soon).  Logic over an input that the recording patches on another scan
while the logic is in stays.  Without it, the replay would make a patch that the text doesn't
name.

The kept plan is that new run, so what it says and what it replays are one recording.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from pyrung.core.analysis.graph import Plan, PlanStep
from pyrung.core.analysis.pilot.avoid import _avoid_scan_names, _AvoidCheckRaised
from pyrung.core.analysis.pilot.budget import (
    SearchOutOfMemory,
    SearchOutOfTime,
    WallClock,
    search_limits,
)
from pyrung.core.analysis.pilot.coast import CoastSession, CoastTrigger
from pyrung.core.analysis.pilot.overlay import PILOT_RUNGS_BUILT_FROM, fork_with_pilot_rungs
from pyrung.core.analysis.pilot.recording import with_logic
from pyrung.core.analysis.pilot.session_overrides import (
    queue_patch,
    replace_forces,
    session_overrides,
)
from pyrung.core.analysis.pilot.world_key import _rung_identity
from pyrung.core.coast_run import memo_of

# Each try runs the whole plan again.  A plan's own scans mostly run in the guarded loop, so a
# try costs a small part of the search that found it.  This limit stops a slow try from costing
# more.
_WALL_S = 2.0

# A person needs about a second between two moves, so the trim hands them no Set closer than that
# to another Set the plan prints.
_HUMAN_FLOOR_S = 1.0

_Change = Mapping[tuple[Any, ...], str]

# A wait between two of the plan's moves ends only when its scan count runs out.
_NEVER = CoastTrigger(
    name="replayed wait", kind="dwell", predicate=lambda _state: False, predicate_reads=()
)


def _timeline(plan: Plan) -> list[tuple[int, tuple[Any, ...]]] | None:
    """Return each scan from the anchor on where the temporary logic changed, and what ran there.

    Read the recording's own epochs, which keep the holds their scans ran under.  The hold
    log would not do, because it also keeps what reverted attempts installed.  Return None
    if a hold doesn't say what it was built from.
    """
    recording = plan.fork
    timeline: list[tuple[int, tuple[Any, ...]]] = []
    previous: tuple[tuple[Any, ...], ...] | None = None
    for epoch, first, _last in recording._causal_lineage.epochs_covering(
        plan.anchor_scan + 1, recording.state.scan_id
    ):
        holds = () if epoch.synthesis is None else tuple(epoch.synthesis.holds)
        rungs: list[Any] = []
        for hold in holds:
            built_from = getattr(hold, PILOT_RUNGS_BUILT_FROM, None)
            if built_from is None:
                return None
            rungs.extend(built_from)
        keys = tuple(_rung_identity(rung) for rung in rungs)
        if keys != previous:
            timeline.append((first, tuple(rungs)))
            previous = keys
    return timeline


def _installed(timeline: list[tuple[int, tuple[Any, ...]]]) -> list[Any]:
    """Return each piece of temporary logic once, in the order it went in."""
    seen: set[tuple[Any, ...]] = set()
    rungs: list[Any] = []
    for _first, active in timeline:
        for rung in active:
            key = _rung_identity(rung)
            if key not in seen:
                seen.add(key)
                rungs.append(rung)
    return rungs


def _left(clock: WallClock | None) -> float:
    """Return the seconds a try has left.  No clock (the wall clock turned off) means no bound."""
    return math.inf if clock is None else clock.left()


def _ran_clear(fork: Any, scans: int, avoid: Any, limits: Callable[[], None]) -> bool:
    """Run *scans* scans, as a seek does.  Return False if a state to avoid came up on the way.

    The avoid checks are armed where the wait starts, as a seek arms them, and every one is
    judged again where it ends.  The try's own clock bounds the wait.
    """
    session = CoastSession(fork)
    if avoid is not None:
        session.arm_avoid(avoid)
    memo = memo_of(fork)
    memo.check_limits = limits
    try:
        receipt = session.seek((_NEVER,), budget=scans)
    finally:
        memo.check_limits = None
    return not receipt.avoided and not _avoid_scan_names(avoid, dict(fork.state.tags))


def _drive(
    plan: Plan,
    timeline: list[tuple[int, tuple[Any, ...]]],
    change: _Change,
    goal: Callable[[Any], bool],
    avoid: Any,
    clock: WallClock | None,
) -> Any | None:
    """Run the plan again from its anchor with *change* made.  Return None if that doesn't reach."""
    recording = plan.fork
    tip = recording.state.scan_id
    snap = recording._scan_log.snapshot()
    patches = snap.patches_by_scan
    fork = fork_with_pilot_rungs(recording, (), scan_id=plan.anchor_scan)
    # A checkpoint records the forces whether or not they changed.  Only a change is a step.
    forces: dict[int, Mapping[str, Any]] = {}
    previous = repr(dict(session_overrides(fork).forces))
    for scan in sorted(snap.force_changes_by_scan):
        record = snap.force_changes_by_scan[scan]
        if scan <= plan.anchor_scan:
            replace_forces(fork, record)
        elif repr(record) != previous:
            forces[scan] = record
        previous = repr(record)
    # Everything applies before a scan: the logic its epoch ran, and the patch or force recorded
    # at it.  So each is a mark at the scan before.
    starts = {first - 1: rungs for first, rungs in timeline}
    marks = sorted(set(starts) | {scan - 1 for scan in patches} | {scan - 1 for scan in forces})
    limits = search_limits(clock)
    # A Set goes in where its logic first did, once, as the plan's text has it.
    set_already: set[tuple[Any, ...]] = set()
    kept: tuple[tuple[Any, ...], ...] = ()
    try:
        while fork.state.scan_id < tip:
            if _left(clock) <= 0:
                return None
            at = fork.state.scan_id
            sets: dict[str, Any] = {}
            if at in starts:
                rungs = starts[at]
                for rung in rungs:
                    key = _rung_identity(rung)
                    if change.get(key) == "set" and key not in set_already:
                        set_already.add(key)
                        sets[rung.dest] = rung.value
                active = tuple(rung for rung in rungs if _rung_identity(rung) not in change)
                keys = tuple(_rung_identity(rung) for rung in active)
                if keys != kept:
                    fork = fork_with_pilot_rungs(fork, active)
                    kept = keys
            patch = {**patches.get(at + 1, {}), **sets}
            if patch:
                queue_patch(fork, patch)
            if at + 1 in forces:
                replace_forces(fork, forces[at + 1])
            until = min([mark for mark in marks if at < mark < tip] or [tip])
            if not _ran_clear(fork, until - at, avoid, limits) or fork.state.scan_id != until:
                return None
    except (_AvoidCheckRaised, SearchOutOfTime, SearchOutOfMemory):
        return None
    if not goal(dict(fork.state.tags)):
        return None
    return fork


def _without(rungs: tuple[Any, ...], change: _Change) -> tuple[Any, ...]:
    return tuple(rung for rung in rungs if _rung_identity(rung) not in change)


def _names_left(
    names: tuple[str, ...], gone: tuple[Any, ...], kept: tuple[Any, ...]
) -> tuple[str, ...]:
    dropped = {rung.dest for rung in gone} - {rung.dest for rung in kept}
    return tuple(name for name in names if name not in dropped)


def _journal(journal: tuple[PlanStep, ...], change: _Change) -> tuple[PlanStep, ...]:
    """Return the journal with the dropped logic gone and each Set where its logic went in."""
    steps: list[PlanStep] = []
    # Positions in *steps* where taking a step out of the plan left two waits next to each other.
    joins: set[int] = set()
    for step in journal:
        if not step.rungs:
            steps.append(step)
            continue
        kept = _without(step.rungs, change)
        gone = tuple(rung for rung in step.rungs if _rung_identity(rung) in change)
        if not gone:
            steps.append(step)
            continue
        if step.kind == "force":
            sets = tuple(
                (rung.dest, rung.value) for rung in gone if change[_rung_identity(rung)] == "set"
            )
            if sets:
                steps.append(
                    PlanStep(
                        kind="patch",
                        scan=step.scan,
                        scans=0,
                        inputs=sets,
                        label=", ".join(dict.fromkeys(tag for tag, _value in sets)),
                        # Only a step of one rung is trimmed with notes on.  The notes are its own.
                        notes=step.notes,
                    )
                )
            if kept:
                inputs = tuple((rung.dest, rung.value) for rung in kept)
                steps.append(
                    replace(
                        step,
                        inputs=inputs,
                        label=", ".join(dict.fromkeys(tag for tag, _value in inputs)),
                        rungs=kept,
                    )
                )
            elif not sets:
                joins.add(len(steps))
            continue
        if step.kind == "revoke":
            if kept:
                inputs = tuple((rung.dest, rung.value) for rung in kept)
                steps.append(
                    replace(
                        step,
                        inputs=inputs,
                        label=", ".join(dict.fromkeys(tag for tag, _value in inputs)),
                        rungs=kept,
                    )
                )
            else:
                joins.add(len(steps))
            continue
        steps.append(
            replace(
                step,
                rungs=kept,
                steady_holds=_names_left(step.steady_holds, gone, kept),
                pulsing_holds=_names_left(step.pulsing_holds, gone, kept),
            )
        )
    return _joined_waits(steps, joins)


def _bare_wait(step: PlanStep) -> bool:
    return (
        step.kind == "coast"
        and not step.rungs
        and not step.steady_holds
        and not step.pulsing_holds
        and not step.notes
    )


def _joined_waits(steps: list[PlanStep], joins: set[int]) -> tuple[PlanStep, ...]:
    """Join two waits that are left next to each other once the logic between them is gone."""
    joined: list[PlanStep] = []
    for index, step in enumerate(steps):
        last = joined[-1] if joined else None
        if (
            index in joins
            and last is not None
            and _bare_wait(last)
            and _bare_wait(step)
            and not last.transition
        ):
            joined[-1] = replace(
                step,
                scan=last.scan,
                scans=last.scans + step.scans,
                waiting_for=tuple(dict.fromkeys((*last.waiting_for, *step.waiting_for))),
            )
            continue
        joined.append(step)
    return tuple(joined)


def _too_fast(plan: Plan, change: _Change) -> bool:
    """Return whether a Set in *change* comes less than a second from another printed Set."""
    dt = plan.dt
    if not dt:
        return False
    least = _HUMAN_FLOOR_S / dt - 1e-9
    sets = {
        step.scan
        for step in plan.journal
        if step.kind == "force"
        for rung in step.rungs
        if change.get(_rung_identity(rung)) == "set"
    }
    printed = {
        step.scan for step in _journal(plan.journal, change) if step.kind in ("patch", "pulse")
    }
    return any(other != scan and abs(other - scan) < least for scan in sets for other in printed)


def _hold_log(hold_log: tuple[Any, ...], change: _Change) -> tuple[Any, ...]:
    entries = []
    for entry in hold_log:
        kept = _without(entry.pilot_rungs, change)
        if kept:
            entries.append(replace(entry, pilot_rungs=kept))
    return tuple(entries)


def _patches_under(
    plan: Plan, timeline: list[tuple[int, tuple[Any, ...]]], rung: Any
) -> tuple[bool, bool]:
    """Return whether the recording patches *rung*'s input where it goes in, and while it is in.

    The plan's text leaves out a patch of an input that the logic holds.  So taking the logic
    out leaves a patch that the text doesn't name.  A patch where the logic went in, to its
    own value, becomes its Set.
    """
    key = _rung_identity(rung)
    patches = plan.fork._scan_log.snapshot().patches_by_scan
    tip = plan.fork.state.scan_id
    ends = [first for first, _rungs in timeline[1:]] + [tip + 1]
    installs: list[int] = []
    scans: list[range] = []
    for (first, rungs), end in zip(timeline, ends, strict=True):
        if any(_rung_identity(other) == key for other in rungs):
            if not scans or scans[-1].stop != first:
                installs.append(first)
            scans.append(range(first, end))
    at_install = elsewhere = False
    for scan, patch in patches.items():
        if rung.dest not in patch or not any(scan in active for active in scans):
            continue
        if scan == installs[0] and patch[rung.dest] == rung.value:
            at_install = True
        else:
            elsewhere = True
    return at_install, elsewhere


def trim_holds(
    plan: Plan,
    goal: Callable[[Any], bool],
    avoid: Any,
    settable: frozenset[str],
    clock: WallClock | None,
) -> Plan:
    """Return *plan* without the temporary logic that it can reach *goal* without.

    If no logic can come out, return *plan* as it was.
    """
    if not plan.reachable or plan.fork is None:
        return plan
    timeline = _timeline(plan)
    installed = _installed(timeline or [])
    if timeline is None or not installed:
        return plan
    own = WallClock.starting_now(_WALL_S if clock is None else min(_WALL_S, clock.left()))
    # A note says what relation the logic satisfies.  An install of one rung hands its notes to
    # the Set in its place.  An install of several rungs can't say which note belongs to which
    # rung, so its logic stays.
    noted = {
        _rung_identity(rung)
        for step in plan.journal
        if step.kind == "force" and step.notes and len(step.rungs) > 1
        for rung in step.rungs
    }

    change: dict[tuple[Any, ...], str] = {}
    fork = None
    for rung in installed:
        key = _rung_identity(rung)
        if key in noted:
            continue
        at_install, elsewhere = _patches_under(plan, timeline, rung)
        if elsewhere:
            continue
        # A release is tried as a Set of False first, because dropping it leaves a command
        # where it was pressed.
        tries = ("set", "drop") if rung.value is False else ("drop", "set")
        # If the recording patched the input to its value where the logic went in, dropping
        # the logic gives that Set.
        for what in ("set",) if at_install else tries:
            if what == "set" and rung.dest not in settable:
                continue
            if _left(own) <= 0:
                break
            trial = {**change, key: what}
            if what == "set" and _too_fast(plan, trial):
                continue
            tried = _drive(plan, timeline, trial, goal, avoid, own)
            if tried is not None:
                change, fork = trial, tried
                break
    if fork is None:
        return plan
    # The caller gets the fork to run, without the memo of the tries.
    fork._coast_memo = None
    return replace(
        plan,
        fork=fork,
        journal=tuple(with_logic(fork, step) for step in _journal(plan.journal, change)),
        hold_log=_hold_log(plan.hold_log, change),
    )
