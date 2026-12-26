"""``how()`` as one loop: ask the coordinator, try a move on a fork, read the result, repeat.

Every state that a move reached stays in a queue with the ways that were not tried from it.
The loop always tries the cheapest way that is left, so it goes back without a rule for it.
"""

from __future__ import annotations

import heapq
import itertools
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from pyrung.core.analysis.coordinator import YES, Coordinator, Way, atom
from pyrung.core.analysis.graph import Plan, PlanStatus, PlanStep, _format_value
from pyrung.core.analysis.pdg import build_program_graph
from pyrung.core.analysis.pilot import multitarget, static_proofs
from pyrung.core.analysis.pilot.avoid import _avoid_scan_names, _avoid_weighed_names
from pyrung.core.analysis.pilot.drive_setup import (
    _waiting_overrides,
    modbus_levers,
    start_fork,
)
from pyrung.core.analysis.pilot.navigation_contracts import TargetSpec
from pyrung.core.analysis.pilot.overlay import _atom_condition, fork_with_pilot_rungs
from pyrung.core.analysis.pilot.physical import install_harness, upstream_through_plant
from pyrung.core.analysis.pilot.session_overrides import session_overrides
from pyrung.core.analysis.simplified import And, Atom, render
from pyrung.core.analysis.steerable import compute_steerable
from pyrung.core.condition import AnyCondition
from pyrung.core.relations import relations_for

WALL_S = 30.0
SETTLE = 4  # scans that a move gets to show an effect
BLIND_WAIT = 2000  # scans for a wait whose length nothing tells
MAX_WAIT = 2_000_000
STALE = 0.5  # what each move costs that did not bring the goal nearer


@dataclass(frozen=True)
class Move:
    """What the loop did between two states.  It sets inputs, or it waits."""

    sets: tuple[tuple[str, Any], ...] = ()
    waits: tuple[tuple[Any, int], ...] = ()
    scans: int = 0


@dataclass(frozen=True)
class Node:
    """A state that the loop reached, and how."""

    plc: Any
    moves: tuple[Move, ...] = ()
    left: float = math.inf  # the cost of the cheapest way from here
    stale: int = 0


class Loop:
    """One question to ``how()``."""

    def __init__(
        self, plc: Any, carry: Any, targets: Any, reached: Any, avoid: Any, unlink: Any
    ) -> None:
        self.reached: Callable[[Any], bool] = reached
        self.avoid = avoid
        overrides = session_overrides(plc)
        work = start_fork(plc)
        pdg = build_program_graph(plc._program)
        feedback = install_harness(work, unlink=unlink)
        self.waiting = _waiting_overrides(plc, overrides)
        if self.waiting:
            work.step()
        carry(work)
        inputs = set(compute_steerable(pdg, work.tags, plc._program))
        inputs |= {n for n in modbus_levers(plc._program) or () if pdg.readers_of.get(n)}
        self.facts = static_proofs.facts_for(
            SimpleNamespace(
                work=work,
                overrides=overrides,
                steerable=frozenset(inputs - feedback),
                pdg=pdg,
                diag_snapshot=dict(work.state.tags),
                program=plc._program,
            )
        )
        inputs -= feedback | overrides.forces.keys()
        self.root = work
        self.asks = Coordinator(work, pdg, frozenset(inputs), avoid)
        self.goal = And(tuple(p if p is not None else atom(t, "==", v) for t, v, p in targets))
        names = {t for t, _v, _p in targets} | {
            p.operand for *_, p in targets if p and p.operand_is_tag
        }
        cone = set(upstream_through_plant(pdg, work._harness, names) | names)
        clocked = set()
        for owner in self.asks.owners.owners.values():
            channels = {tag.name for tag in owner.profile.channels}
            cone |= channels if channels & cone else set()
            # A count is progress.  A running time is not.
            facts = relations_for(owner.instruction) if owner.instruction else None
            counts = facts is not None and facts.counts_on_rise
            if owner.profile.accumulator is not None and not counts:
                clocked.add(owner.profile.accumulator.name)
        self.cone = sorted(cone - clocked)
        self.work = 0
        self.tried = 0
        self.missed: dict[str, str] = {}  # the waits that ended without what they waited for

    # ------------------------------------------------------------------ one move

    def trips(self, plc: Any, before: Any) -> bool:
        """Return whether this scan does what avoid= forbids and the scan before did not."""
        if self.avoid is None:
            return False
        names = _avoid_scan_names(self.avoid, dict(plc.state.tags))
        return bool(set(names) - set(_avoid_weighed_names(self.avoid, before)))

    def run(self, start: Any, move: Move, better: Callable[[Any], bool] | None = None) -> Any:
        """Do *move* on a fork of *start*.  Return the fork, or None if avoid= forbids it."""
        plc = fork_with_pilot_rungs(start, (), history_budget=math.inf)
        if move.waits and not move.sets:
            return plc if self.wait(plc, move) else None
        if move.sets:
            plc.patch(dict(move.sets))
        for _ in range(move.scans or SETTLE):
            before = dict(plc.state.tags)
            plc.step()
            self.work += 1
            if self.trips(plc, before):
                return None
            if self.reached(plc.state.tags) or not plc._running:
                break
            if not move.scans and better is not None and better(plc):
                break
        return plc

    def wait(self, plc: Any, move: Move) -> bool:
        """Run until the goal or one of the waits holds.  Return False if avoid= trips."""
        known = [scans for _need, scans in move.waits]
        limit = min(MAX_WAIT, max(known) + 10 if all(known) else BLIND_WAIT)
        limit = move.scans or limit
        members = getattr(self.avoid, "members", ())
        before = dict(plc.state.tags)
        opaque = any(m.condition is None for m in members)
        if opaque or _avoid_weighed_names(self.avoid, before):
            goals = [need for need, _ in move.waits]
            for _ in range(limit):
                plc.step()
                self.work += 1
                if self.trips(plc, before):
                    return False
                before = dict(plc.state.tags)
                self.asks.now = {**self.asks.now, **before}
                if self.reached(before) or any(map(self.asks.holds, goals)) or not plc._running:
                    return True
                if time.perf_counter() > self.deadline:
                    return True
            return True
        stops = [_atom_condition(plc, need) for need, _ in move.waits]
        stops += [_atom_condition(plc, self.goal), *(m.condition for m in members)]
        began = plc.state.scan_id
        plc.run_until(AnyCondition(*stops), max_cycles=limit)
        self.work += 3 + (plc.state.scan_id - began) // 100
        return not self.trips(plc, before)

    # ------------------------------------------------------------------ the loop

    def key(self, node: Node) -> Any:
        """Return what makes two states the same for the goal.  A running time does not count."""
        tags = node.plc.state.tags
        # The clock bits are not in the state.  The last read has them.
        value = [
            self.asks.now.get(n) if n.startswith("sys.clock") else tags.get(n) for n in self.cone
        ]
        return round(node.left, 2), tuple(value)

    def search(self, max_scans: int, wall_s: float) -> tuple[Node | None, Node, str]:
        """Return the node that reached the goal or None, the nearest node, and why it ended."""
        self.deadline = time.perf_counter() + min(wall_s, WALL_S)
        queue: list[Any] = []
        order = itertools.count()

        def add(node: Node, ways: list[Way]) -> None:
            for way in ways:
                rank = way.cost + STALE * node.stale
                heapq.heappush(queue, (rank, -len(node.moves), next(order), node, way))

        ways = self.asks.read(self.root, self.goal)
        nearest = Node(self.root, left=ways[0].cost if ways else math.inf)
        self.note(nearest)
        add(nearest, ways)
        seen = {self.key(nearest)}
        while queue:
            if self.work > max_scans:
                return None, nearest, f"the search used its max_scans={max_scans}"
            if time.perf_counter() > self.deadline:
                return None, nearest, f"the search ran out of its {min(wall_s, WALL_S):g} s"
            _rank, _depth, _n, node, way = heapq.heappop(queue)
            self.asks.read(node.plc, YES)
            sets = self.asks.values(way.now | way.keep) or self.asks.values(way.now) or {}
            sets = {n: v for n, v in sets.items() if v != self.asks.now[n]}
            move = Move(tuple(sorted(sets.items())), () if sets else tuple(way.waits))
            if _avoid_weighed_names(self.avoid, {**self.asks.now, **sets}) and sets:
                continue
            found: list[Way] = []

            def better(plc: Any, node: Node = node) -> bool:
                nonlocal found
                found = self.asks.read(plc, self.goal)
                return bool(found) and found[0].cost < node.left

            self.tried += 1
            plc = self.run(node.plc, move, better)
            if plc is None:
                continue
            scans = plc.state.scan_id - node.plc.state.scan_id
            moves = (*node.moves, Move(move.sets, move.waits, scans))
            if self.reached(plc.state.tags):
                return Node(plc, moves), nearest, ""
            if not plc._running:
                continue
            nearer = better(plc)
            for need, _ in () if nearer or move.sets else move.waits:
                if not self.asks.holds(need) and need != self.goal:
                    off = " and ".join(self.asks.missing(need)) or "nothing that a tool can name"
                    self.missed[render(need)] = off
            if not found:
                continue
            left = found[0].cost
            child = Node(plc, moves, left, 0 if left < node.left else node.stale + 1)
            if (key := self.key(child)) in seen:
                continue
            seen.add(key)
            if left < nearest.left:
                nearest = child
                self.note(child)
            add(child, found)
        return None, nearest, ""

    def note(self, node: Node) -> None:
        self.open, self.unread = {**self.asks.dead, **self.asks.circular}, dict(self.asks.unread)

    def trim(self, node: Node) -> Node:
        """Leave out each input that the goal does not need, and run the rest again."""
        kept = list(node.moves)
        trials = [(i, name) for i, move in enumerate(kept) for name, _ in move.sets]
        if len(trials) > 24:
            return node
        for i, name in reversed(trials):
            trial = list(kept)
            sets = tuple(pair for pair in trial[i].sets if pair[0] != name)
            trial[i] = Move(sets, trial[i].waits, trial[i].scans)
            if not sets:
                del trial[i]
            plc: Any = self.root
            for move in trial:
                plc = self.run(plc, Move(move.sets, move.waits, move.scans if move.sets else 0))
                if (
                    plc is None
                    or self.reached(plc.state.tags)
                    or time.perf_counter() > self.deadline
                ):
                    break
            if plc is not None and plc is not self.root and self.reached(plc.state.tags):
                if plc.state.scan_id <= node.plc.state.scan_id:
                    kept, node = trial, Node(plc, tuple(trial))
        return node

    # ------------------------------------------------------------------ the plan

    def journal(self, node: Node) -> tuple[PlanStep, ...]:
        """Return the plan's steps.  An input that goes on and off again and again is one step."""
        steps: list[PlanStep] = []
        scan = self.root.state.scan_id
        moves = list(node.moves)
        while moves:
            move = moves.pop(0)
            scans, names, times = move.scans, [n for n, _ in move.sets], 1
            last = move.sets
            while len(names) == 1 and moves and [n for n, _ in moves[0].sets] == names:
                scans += moves[0].scans
                times += 1
                last = moves.pop(0).sets
            text = [render(need) for need, _ in move.waits if need != self.goal]
            notes = ()
            if times > 1:
                end = _format_value(last[0][1])
                notes = (
                    f"then change it {times - 1} more times in {scans} scans, to end at {end}",
                )
            steps.append(
                PlanStep(
                    kind="pulse" if move.sets else "coast",
                    scan=scan,
                    scans=scans,
                    inputs=move.sets,
                    label=", ".join(names) or "wait",
                    transition=" or ".join(text),
                    notes=notes,
                )
            )
            scan += scans
        return tuple(steps)

    def why(self, ended: str) -> str:
        """Return the open need, its rung, and what no tool could read."""
        parts = [ended or f"how() tried every move that it found, {self.tried} in all"]
        if self.unread:
            parts += [
                "no tool can read " + ", ".join(f"{v} ({k})" for k, v in [*self.unread.items()][:3])
            ]
        for need, off in [*self.missed.items()][:3]:
            parts.append(f"a wait for {need} ended without it, because it needs {off}")
        still = self.open or {
            render(term): self.asks.writers_text(term.tag)
            for term in self.goal.terms
            if isinstance(term, Atom) and not self.asks.holds(term)
        }
        waiting = ", ".join(f"{need} ({rung})" for need, rung in [*still.items()][:3])
        return ". ".join(parts) + (f"; still waiting on {waiting}" if waiting else "")


def coordinated_how(
    plc: Any,
    carry: Callable[[Any], None],
    targets: list[Any],
    reached: Callable[[Any], bool],
    *,
    max_scans: int,
    avoid: Any,
    unlink: list[str] | None,
    wall_s: float | None,
) -> Plan:
    """Answer ``how()`` for *targets* on forks of *plc*."""
    loop = Loop(plc, carry, targets, reached, avoid, unlink)
    goal = TargetSpec.conjunction(tuple(TargetSpec(*target) for target in targets))
    overrides = session_overrides(plc)

    def plan(status: PlanStatus, **parts: Any) -> Plan:
        return Plan(
            reachable=status is PlanStatus.REACHED,
            status=status,
            target_tag=goal.tag,
            target_value=goal.value,
            target_predicate=goal.predicate,
            targets=tuple((t, v) for t, v, _ in targets) if len(targets) > 1 else (),
            anchor_scan=plc.state.scan_id,
            session_inputs=dict(overrides.inputs),
            waiting_overrides=loop.waiting,
            **parts,
        )

    loop.trips(loop.root, {})
    if reached(loop.root.state.tags):
        return plan(PlanStatus.REACHED, fork=loop.root)
    if len(targets) > 1:
        possible, proof = multitarget.analyze(loop.facts, targets)
        if not possible:
            return plan(PlanStatus.CANNOT_REACH, reason=proof)
    elif goal.predicate is None:
        proof = static_proofs.linked_feedback_block(goal.tag, goal.value, loop.facts)
        if proof is not None:
            return plan(PlanStatus.CANNOT_REACH, reason=proof)
    found, _nearest, ended = loop.search(max_scans, WALL_S if wall_s is None else wall_s)
    if found is None:
        return plan(PlanStatus.STOPPED, reason=loop.why(ended))
    found = loop.trim(found)
    return plan(PlanStatus.REACHED, fork=found.plc, journal=loop.journal(found))
