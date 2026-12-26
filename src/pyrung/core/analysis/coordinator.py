"""Work a goal back to moves, by asking every tool the same question about each need.

A need is a condition on the program's tags, in the shape that the rungs have themselves
(``Atom``, ``And``, ``Or``).  A tool takes one atom that does not hold and returns answers.
Every answer has the same shape: the smaller needs that must hold together, and optionally a
move on an input or a wait for something that comes by itself.  The coordinator asks the same
question about each smaller need.  So a tool never knows which tool comes next.

:meth:`Coordinator.join` is the only place that decides about needs that must hold on one scan.
The loop keeps a need over many scans.  It asks :meth:`Coordinator.threats` what ended the need.
"""

from __future__ import annotations

import math
import time
from collections import Counter, deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from pyrung.core.analysis.crossings import forward, propose, reverse
from pyrung.core.analysis.crossings._ranges import stored_value_possible
from pyrung.core.analysis.pdg import resolve_rung
from pyrung.core.analysis.pilot.advance import build_advance_index
from pyrung.core.analysis.pilot.avoid import _avoid_weighed_names
from pyrung.core.analysis.pilot.static_expressions import index_values
from pyrung.core.analysis.pilot.tide_tables import _read_table, table_operand_from_copy
from pyrung.core.analysis.prove.expr import _eval_expr_from_state, _expression_value
from pyrung.core.analysis.return_guards import effective_reach_chains, scope_reach_chains
from pyrung.core.analysis.simplified import (
    And,
    Atom,
    Const,
    Expr,
    Or,
    _condition_to_expr,
    _conditions_list_to_expr,
    _negate,
    render,
)
from pyrung.core.analysis.sp_values import _SnapshotView
from pyrung.core.analysis.write_sites import instruction_writes_tag
from pyrung.core.crossing import (
    UNKNOWN,
    Affine,
    AffineCmp,
    Cmp,
    CondAttr,
    CrossingContext,
    Eq,
    Literal,
    Mask,
    Prior,
    Quant,
)
from pyrung.core.expression import Expression
from pyrung.core.instruction.coils import OutInstruction
from pyrung.core.instruction.control import ForLoopInstruction
from pyrung.core.instruction.operands import TagArg
from pyrung.core.system_points import READ_ONLY_SYSTEM_TAG_NAMES
from pyrung.core.tag import TagType

FORMS = {"==": "eq", "!=": "ne", "<": "lt", "<=": "le", ">": "gt", ">=": "ge"}
OPS = {form: op for op, form in FORMS.items()}
FLIP = {"lt": "gt", "le": "ge", "gt": "lt", "ge": "le", "eq": "eq", "ne": "ne"}
YES, NO = Const(True), Const(False)

# What a move costs.  An input is what an operator has.  A tag that nothing writes and that is
# not declared external is a set point or a constant, so it is moved only if no input will do.
INPUT, SET_POINT, WAIT = 1.0, 4.0, 0.5
STEP = 0.01  # each answer costs a little, so the shortest chain of needs wins
MAX_WAYS = 8
MAX_ASKED = 4000
MAX_TURNS = 12  # how often the ways of one need are worked out again
MAX_TABLE = 2000


@dataclass(frozen=True)
class Answer:
    """What one tool says would make a need hold."""

    needs: Expr = YES  # must hold together, and the coordinator asks about each
    move: Atom | None = None  # an input that an operator can set
    wait: Atom | None = None  # comes by itself while `needs` hold
    scans: int = 0  # about how long the wait is, or 0 when nothing tells
    cost: float = 0.0
    later: bool = False  # the need holds only on a scan after the one where `needs` hold


@dataclass(frozen=True)
class Wait:
    """Something that comes by itself after about *scans* scans, while *needs* hold."""

    until: Expr
    scans: int = 0
    needs: Expr = YES


@dataclass(frozen=True)
class Way:
    """One way from the state now to a need: what to do first, and what is left after it."""

    cost: float = 0.0
    now: frozenset[Atom] = frozenset()  # inputs to set together
    keep: frozenset[Atom] = frozenset()  # inputs that are right already
    waits: frozenset[Wait] = frozenset()
    later: bool = False


def atom(tag: str, op: str, value: Any) -> Atom:
    """Return the need ``tag op value``, as a contact when *value* is a bool."""
    if isinstance(value, bool) and op in ("==", "!="):
        return Atom(tag, "xic" if value is (op == "==") else "xio")
    return Atom(tag, FORMS[op], value)


def constraint(need: Atom) -> Eq | Cmp:
    """Return *need* in the shape that the crossings and the timers read."""
    if need.form in ("xic", "xio"):
        return Eq(need.tag, frozenset({need.form == "xic"}))
    if need.form == "eq":
        return Eq(need.tag, frozenset({need.operand}))
    if need.form == "truthy":
        return Cmp(need.tag, "!=", 0)
    return Cmp(need.tag, OPS[need.form], need.operand)


def negate(expr: Expr) -> Expr:
    """Return the need that *expr* does not hold.  An edge is absent unless something moves."""
    if isinstance(expr, And | Or):
        return (Or if isinstance(expr, And) else And)(tuple(negate(t) for t in expr.terms))
    if isinstance(expr, Atom) and expr.form in ("rise", "fall"):
        return YES
    if isinstance(expr, Atom) and expr.form == "truthy":
        return Atom(expr.tag, "eq", 0)
    return _negate(expr)


def reads(expr: Expr, tag: str) -> bool:
    if isinstance(expr, And | Or):
        return any(reads(term, tag) for term in expr.terms)
    return isinstance(expr, Atom) and expr.tag == tag


class Coordinator:
    """Asks the tools, for one program."""

    def __init__(self, plc: Any, pdg: Any, inputs: frozenset[str], avoid: Any) -> None:
        self.plc, self.pdg, self.inputs, self.avoid = plc, pdg, inputs, avoid
        self.program = plc._program
        self.deadline = math.inf
        self.tags = {**plc._known_tags_by_name, **pdg.tags}
        self.owners = build_advance_index(self.program, plc._harness)
        self.written: dict[tuple[int, str], tuple[tuple[Any, Expr], ...]] = {}
        self.tools = (
            self.by_input,
            self.by_edge,
            self.by_operand,
            self.by_value,
            self.by_pointer,
            self.by_progress,
            self.by_clock,
            self.by_rungs,
        )
        chains = scope_reach_chains(self.program, pdg)
        self.scope = {
            i: Or(
                tuple(
                    And((_conditions_list_to_expr(list(c.conditions)), *c.return_guards))
                    for c in effective_reach_chains(self.program, pdg, node, scope_chains=chains)
                )
            )
            for i, node in enumerate(pdg.rung_nodes)
        }
        sites = pdg.call_sites()
        for i, node in enumerate(pdg.rung_nodes):
            into = [site.node_index for site in sites if site.callee == node.subroutine]
            if len(into) == 1:
                counts = self.loops(resolve_rung(self.program, pdg.rung_nodes[into[0]]), node)
                self.scope[i] = Or(tuple(And((t, *counts)) for t in self.scope[i].terms))
        calls = {site.callee: site.node_index for site in reversed(sites)}
        self.order = {}
        for i, node in enumerate(pdg.rung_nodes):
            path, at, seen = [i], node, set()
            while at.subroutine in calls and at.subroutine not in seen:
                seen.add(at.subroutine)
                path.append(calls[at.subroutine])
                at = pdg.rung_nodes[path[-1]]
            self.order[i] = tuple(reversed(path))

    @staticmethod
    def turns(loop: ForLoopInstruction) -> tuple[Expr, ...]:
        """Return the need that a For runs its body at all, when its count is a tag."""
        return (atom(loop.count.tag.name, ">=", 1),) if isinstance(loop.count, TagArg) else ()

    def loops(self, caller: Any, node: Any) -> tuple[Expr, ...]:
        """Return what the For instructions around the call of *node*'s subroutine need."""
        for item in getattr(caller, "_instructions", ()):
            if isinstance(item, ForLoopInstruction):
                for inner in item.body:
                    calls = getattr(inner, "_instructions", (inner,))
                    if any(getattr(c, "subroutine_name", None) == node.subroutine for c in calls):
                        return self.turns(item)
        return ()

    # ------------------------------------------------------------------ one state

    def read(self, plc: Any, goal: Expr) -> list[Way]:
        """Return the ways to *goal* from the state of *plc*, the cheapest first."""
        self.plc = plc
        state = plc.state
        self.now: dict[str, Any] = {name: tag.default for name, tag in self.tags.items()}
        self.now.update(state.tags)
        for name in READ_ONLY_SYSTEM_TAG_NAMES & self.tags.keys():
            self.now[name] = plc._system_runtime.resolve(name, state)[1]
        self.known: dict[Atom, list[Way]] = {}
        self.agreed: dict[frozenset[Atom], dict[str, Any] | None] = {}
        self.quiet: dict[Any, tuple[Expr, ...]] = {}
        self.unread: dict[str, str] = {}  # what no tool could read, by rung or tag
        self.dead: dict[str, str] = {}  # the needs with no answer
        self.circular: dict[str, str] = {}  # the needs with no answer that does not need itself
        self.goal = goal
        self.work_back(goal)
        return self.ways(goal)

    def holds(self, expr: Expr) -> bool:
        return _eval_expr_from_state(expr, self.now) is True

    def lost(self, expr: Expr) -> list[Expr]:
        """Return the parts of *expr* that do not hold now."""
        if isinstance(expr, And):
            return [part for term in expr.terms for part in self.lost(term)]
        edge = isinstance(expr, Atom) and expr.form in ("rise", "fall")
        return [] if edge or self.holds(expr) else [expr]

    def threats(
        self, lost: Expr, before: Mapping[str, Any], asked: tuple[str, ...] = ()
    ) -> list[Expr]:
        """Return what would have kept each rung from ending *lost*, which held on *before*.

        A contact that a running time turned on would have needed that time to start again.  A
        contact that was still right before is asked about in turn.
        """
        if render(lost) in asked or not isinstance(lost, Atom):
            return []
        after, out = self.now, []
        self.now = {**after, lost.tag: before[lost.tag]}

        def causes(expr: Expr) -> Iterator[Atom]:
            if isinstance(expr, And | Or):
                for term in expr.terms:
                    if self.holds(term):
                        yield from causes(term)
            elif isinstance(expr, Atom) and expr.tag != lost.tag:
                yield expr

        for node in sorted(self.pdg.writers_of.get(lost.tag, ())):
            for _instr, power in self.instructions(node, lost.tag):
                for cause in causes(power) if self.holds(power) else ():
                    owner = self.owners.resolve(cause.tag)
                    clock = owner.profile.accumulator if owner is not None else None
                    out.append(atom(clock.name, "==", 0) if clock is not None else negate(cause))
        deeper = [t for t in out if isinstance(t, Atom) and _eval_expr_from_state(t, before)]
        for threat in deeper:
            if threat.tag not in self.inputs:
                out += self.threats(threat, before, (*asked, render(lost)))
        self.now = after
        return out

    def fixed(self, need: Atom) -> list[Atom]:
        """Return *need* against a plain value, when its tag is an input."""
        if need.tag not in self.inputs or need.form in ("rise", "fall"):
            return []
        if not self.bound(need):
            return [need]
        return [a.needs for a in self.by_operand(need) if isinstance(a.needs, Atom)][-1:]

    # ------------------------------------------------------------------ the coordinator

    def ways(self, expr: Expr) -> list[Way]:
        """Return the ways to make *expr* hold, the cheapest first."""
        if isinstance(expr, Const):
            return [Way()] if expr.value else []
        if isinstance(expr, Or):
            return self.best([way for term in expr.terms for way in self.ways(term)])
        if isinstance(expr, And):
            joined = [Way()]
            for term in sorted(expr.terms, key=self.holds, reverse=True):
                answers = self.ways(term)
                joined = self.best([w for a in joined for b in answers for w in self.join(a, b)])
                if not joined:
                    break
            return joined
        if self.holds(expr):
            return [Way(keep=frozenset(self.fixed(expr)))]
        return self.known.get(expr, [])

    def parts(self, expr: Expr) -> list[Atom]:
        """Return the needs inside *expr* that do not hold.  One that is never met has none."""
        if isinstance(expr, And) and NO in expr.terms:
            return []
        if isinstance(expr, And | Or):
            return [part for term in expr.terms for part in self.parts(term)]
        return [expr] if isinstance(expr, Atom) and not self.holds(expr) else []

    def work_back(self, goal: Expr) -> None:
        """Ask the tools about *goal*, then about each smaller need, each need once.

        Needs that need each other are common, such as the steps of a sequence.  So the ways
        are worked out from the moves up, and a need is worked out again when one below it
        finds a better way.
        """
        answers: dict[Atom, list[Answer]] = {}
        above: dict[Atom, set[Atom]] = {}
        queue = deque(self.parts(goal))
        while queue and len(answers) < MAX_ASKED and time.perf_counter() < self.deadline:
            need = queue.popleft()
            if need in answers:
                continue
            self.need = need
            answers[need] = [answer for tool in self.tools for answer in tool(need)]
            for part in {p: None for a in answers[need] for p in self.parts(a.needs)}:
                above.setdefault(part, set()).add(need)
                queue.append(part)
        todo = dict.fromkeys(reversed(answers))
        turns: Counter[Atom] = Counter()
        while todo and time.perf_counter() < self.deadline:
            need = next(iter(todo))
            del todo[need]
            found = self.best([way for answer in answers[need] for way in self.meet(answer)])
            before, self.known[need] = self.known.get(need), found
            cheaper = found and (not before or found[0].cost < before[0].cost - STEP / 2)
            if cheaper and turns[need] < MAX_TURNS:
                turns[need] += 1
                todo.update(dict.fromkeys(n for n in above.get(need, ()) if n in answers))
        for need, given in answers.items():
            if not self.known.get(need):
                leaf = not any(self.parts(answer.needs) for answer in given)
                kind = self.dead if leaf else self.circular
                kind.setdefault(render(need), self.writers_text(need.tag))

    def meet(self, answer: Answer) -> Iterator[Way]:
        """Yield the ways of one answer: the ways of its needs, then its move or its wait."""
        for way in self.ways(answer.needs):
            cost = way.cost + answer.cost + STEP
            way = replace(way, cost=cost, later=way.later or answer.later)
            if answer.move is not None:
                way = replace(way, now=way.now | {answer.move})
            if answer.wait is not None:
                # The wait starts only once the needs hold.
                if not way.now and not way.waits:
                    wait = Wait(answer.wait, answer.scans, answer.needs)
                    way = replace(way, waits=frozenset((wait,)))
                # An operator would rather do something than wait for long.
                seconds = answer.scans * (self.plc._dt or 0)
                way = replace(way, cost=way.cost + WAIT + min(seconds / 10, 3), later=True)
            elif not way.now and not way.waits:
                # Nothing is left to do, yet the need does not hold.  The next scan decides.
                way = replace(way, waits=frozenset((Wait(self.goal, 2),)), cost=way.cost + WAIT)
            yield way

    def join(self, a: Way, b: Way) -> list[Way]:
        """Return the ways to have both.  This is the only rule for needs that hold together.

        Inputs that are wanted on the same scan must agree on a value.  A need that takes more
        than one scan goes first, and the inputs of the other wait for their turn.  Setting
        them all at once is the second choice.
        """
        # A first step that both need counts once.
        shared = INPUT if a.now & b.now else WAIT if a.waits & b.waits else 0
        cost = max(a.cost, b.cost, a.cost + b.cost - shared)
        both = Way(cost, a.now | b.now, a.keep | b.keep, a.waits | b.waits, a.later or b.later)
        together = self.agree(both.now | both.keep)
        if not (a.now or a.waits) or not (b.now or b.waits) or not (a.later or b.later):
            if together:
                return [both]
            # What is right already must change first and come back later.
            return [replace(both, keep=frozenset(), cost=cost + 1, later=True)] * both.later
        out = []
        for first, other in [(a, b)] * a.later + [(b, a)] * b.later:
            clash = not self.agree(first.now | other.keep)
            out.append(Way(cost + clash, first.now, first.keep, first.waits, True))
        # Two needs that both take time can run side by side.  The two never cost less than one
        # of them, or a need that needs itself would get cheaper on each turn.
        beside = max(a.cost, b.cost, cost - 0.1) if a.later and b.later else cost + 0.3
        return out + [replace(both, cost=beside)] * together

    def best(self, ways: list[Way]) -> list[Way]:
        """Return the cheapest ways that differ in what they do first."""
        seen, out = set(), []
        for way in sorted(ways, key=lambda w: (w.cost, len(w.now), sorted(map(render, w.now)))):
            first = (way.now, way.waits, way.later)
            if first not in seen:
                seen.add(first)
                out.append(way)
        return out[:MAX_WAYS]

    def agree(self, wanted: frozenset[Atom]) -> bool:
        return self.values(wanted) is not None

    def values(self, wanted: frozenset[Atom]) -> dict[str, Any] | None:
        """Return one value for each input that meets all of *wanted*, or None."""
        if wanted not in self.agreed:
            self.agreed[wanted] = self.agreed_on(wanted)
        return self.agreed[wanted]

    def agreed_on(self, wanted: frozenset[Atom]) -> dict[str, Any] | None:
        by_tag: dict[str, list[Atom]] = {}
        for need in wanted:
            by_tag.setdefault(need.tag, []).append(need)
        out = {}
        for name, needs in by_tag.items():
            value = self.pick(name, needs)
            if value is None:
                return None
            out[name] = value
        return out

    def pick(self, name: str, needs: list[Atom]) -> Any:
        """Return a value that *name* can hold and that meets all *needs*, near the value now."""
        tag, now = self.tags[name], self.now[name]
        if tag.type is TagType.BOOL:
            options = [now, True, False]
        else:
            named = [n.operand for n in needs if n.operand is not None]
            numbers = [v for v in named if isinstance(v, int | float)]
            whole = tag.type is not TagType.REAL
            steps = [int(v // 1) + d if whole else v + d for v in numbers for d in (0, 1, -1)]
            ends = sorted(numbers)
            middles = [(x + y) / 2 for x, y in zip(ends, ends[1:], strict=False) if not whole]
            limits = [v for v in (tag.min, tag.max) if v is not None]
            options = [
                now,
                *named,
                *steps,
                *middles,
                *limits,
                tag.default,
                0,
                1,
                *(tag.choices or ()),
            ]
        for value in options:
            if (
                stored_value_possible(tag.type, value)
                and (tag.choices is None or value in tag.choices)
                and (tag.min is None or value >= tag.min)
                and (tag.max is None or value <= tag.max)
                and all(_eval_expr_from_state(need, {name: value}) for need in needs)
            ):
                return value
        return None

    # ------------------------------------------------------------------ the tools

    def by_input(self, need: Atom) -> Iterator[Answer]:
        """An input: set it."""
        if need.tag not in self.inputs or need.form in ("rise", "fall") or self.bound(need):
            return
        value = self.pick(need.tag, [need])
        if value is None or _avoid_weighed_names(self.avoid, {**self.now, need.tag: value}):
            return
        tag = self.tags[need.tag]
        given = tag.external or tag.type is TagType.BOOL or self.pdg.writers_of.get(need.tag)
        yield Answer(move=need, cost=INPUT if given else SET_POINT)

    def by_edge(self, need: Atom) -> Iterator[Answer]:
        """A rising or falling contact: the other level first, then the level."""
        if need.form in ("rise", "fall"):
            on, off = Atom(need.tag, "xic"), Atom(need.tag, "xio")
            before, after = (off, on) if need.form == "rise" else (on, off)
            if self.holds(before):
                yield Answer(after)
            else:
                yield Answer(before, cost=INPUT, later=True)

    def owned(self, tag: str, instr: Any) -> bool:
        """Return whether *instr* moves *tag* over time, so ``by_progress`` answers for it."""
        owner = self.owners.resolve(tag)
        return owner is not None and owner.instruction is instr

    def bound(self, need: Atom) -> bool:
        """Return whether *need* compares with something that is not a plain value."""
        return need.operand_is_tag or isinstance(need.operand, Expression)

    def by_operand(self, need: Atom) -> Iterator[Answer]:
        """A comparison with a tag or a formula: with its value now, or move the other side."""
        if not self.bound(need) or need.tag not in self.now:
            return
        value: Any
        if isinstance(need.operand, Expression):
            value = _expression_value(need.operand, self.now)
        else:
            side: Any = self.now.get(need.operand)
            value: Any = side if need.operand_scale == 1 else need.operand_scale * side
            value = value if need.operand_offset == 0 else value + need.operand_offset
            if need.operand_scale == 1 and not isinstance(value, str | bool):
                other = self.now[need.tag] - need.operand_offset
                yield Answer(atom(need.operand, OPS[FLIP[need.form]], other), cost=SET_POINT)
        if value is None:
            self.unread[render(need)] = "the value of the formula on the right"
            return
        yield Answer(atom(need.tag, OPS[need.form], value))

    def by_value(self, need: Atom) -> Iterator[Answer]:
        """A limit on a number that a rung stores: one value that meets it."""
        value, step = need.operand, {"gt": 1, "lt": -1, "ge": 0, "le": 0, "ne": 1}.get(need.form)
        if step is None or not isinstance(value, int | float) or self.owners.resolve(need.tag):
            return
        if need.tag in self.inputs or isinstance(value, bool):
            return
        values = (value + step, value - 1, 0, 1) if need.form == "ne" else (value + step,)
        yield Answer(
            Or(tuple(atom(need.tag, "==", v) for v in values if v != value or not step)), cost=0.1
        )

    def by_pointer(self, need: Atom) -> Iterator[Answer]:
        """A pointer element: the element that the pointer selects now."""
        if need.indirect_ref is None:
            if need.unsupported is not None:
                self.unread[render(need)] = "this kind of contact"
            return
        try:
            element = need.indirect_ref.resolve_ctx(_SnapshotView(dict(self.now), {}))
        except Exception:  # noqa: BLE001 - a pointer out of range selects nothing
            element = None
        if element is None or element.name not in self.tags:
            self.unread[render(need)] = "the element that the pointer selects"
            return
        yield Answer(replace(need, tag=element.name, indirect_ref=None))

    def by_progress(self, need: Atom) -> Iterator[Answer]:
        """A timer, a counter, a drum or a simulated sensor: what must hold while it runs."""
        owner = self.owners.resolve(need.tag)
        if owner is None or self.bound(need) or need.form in ("rise", "fall"):
            return
        profile = owner.profile
        wanted = constraint(need)
        step = profile.plan(wanted, self.now)
        if step is None and profile.accumulator is not None:
            # It has gone past the value, so it has to start again.
            step = profile.plan(Eq(profile.accumulator.name, frozenset({0})), self.now)
        if step is None:
            self.unread[f"{need.tag}"] = f"how to get {render(need)} from its instruction"
            return

        def demand(d: Any) -> Expr:
            expr = _condition_to_expr(d.condition)
            return expr if d.value else negate(expr)

        held = [demand(d) for d in step.holds if d.condition is not None]
        # While it runs, its own reset stays off.  The generated code of a timer or a counter
        # says so itself.  A drum has only the field.
        reset = getattr(owner.instruction, "reset_condition", None)
        asked = [d.condition for d in (*step.holds, step.pulse) if d is not None]
        if not any(condition is reset for condition in asked):
            controls = profile.completion_controls
            if controls is not None:
                held += [demand(d) for d in controls if all(d.condition is not c for c in asked)]
            elif reset is not None:
                held.append(negate(_condition_to_expr(reset)))
        until = self.need_of(step.until)
        if not isinstance(until, Atom) or self.holds(until):
            until = need
        linear: Any = profile.linear
        if step.pulse is None:
            scans = linear.estimate_scans(wanted, self.now, self.plc._dt) if linear else 0
            if not scans and owner.instruction is None:
                # A simulated sensor says itself how long it still takes.
                harness: Any = self.plc._harness
                due = harness.pending_ms().get(need.tag) if harness is not None else None
                scans = due and int(due / ((self.plc._dt or 0.01) * 1000)) + 2
            yield Answer(And(tuple(held)), wait=until, scans=scans or 0)
            return
        # A counter counts the edges of its rung, so its rung goes off between two counts.
        left = max(1, (linear.distance(wanted, self.now) if linear else 1) or 1)
        pulse = demand(step.pulse)
        if self.holds(pulse):
            yield Answer(And((*held, negate(pulse))), cost=2 * left - 1, later=True)
        else:
            yield Answer(And((*held, pulse)), cost=2 * (left - 1), later=True)

    def by_clock(self, need: Atom) -> Iterator[Answer]:
        """A clock bit or another system tag: it moves by itself."""
        if need.tag in READ_ONLY_SYSTEM_TAG_NAMES and need.form not in ("rise", "fall"):
            if need.tag.startswith(("sys.clock", "sys.scan_c", "rtc.")) and not self.bound(need):
                yield Answer(wait=need)

    def by_rungs(self, need: Atom) -> Iterator[Answer]:
        """The rungs that write the tag: power on the rung, and the value that it stores."""
        if self.bound(need) or need.form in ("rise", "fall"):
            return
        wanted = constraint(need)
        context = CrossingContext(snapshot=self.now, tags_by_name=self.tags)
        for node in sorted(self.pdg.writers_of.get(need.tag, ())):
            for instr, power in self.instructions(node, need.tag):
                if self.owned(need.tag, instr):
                    continue
                known = False
                for value, powered, cost in self.stored(node, instr, need, wanted, context):
                    known = True
                    run = power if powered else negate(power)
                    oneshot = getattr(instr, "_oneshot", False) and self.holds(power)
                    if oneshot and powered:
                        yield Answer(negate(power), cost=INPUT, later=True)
                        continue
                    if (node, need) not in self.quiet:
                        self.quiet[node, need] = tuple(self.undisturbed(node, need))
                    others = self.quiet[node, need]
                    # Out writes on each scan, and so does a rung without a contact.
                    level = isinstance(instr, OutInstruction) or isinstance(power, Const)
                    yield Answer(And((value, run, *others)), cost=cost, later=not level)
                if not known:
                    text = f"{type(instr).__name__.removesuffix('Instruction')} for {render(need)}"
                    self.unread[self.rung(node)] = text

    # ------------------------------------------------------------------ what a rung stores

    def instructions(self, node: int, tag: str) -> tuple[tuple[Any, Expr], ...]:
        """Return the instructions of a rung that write *tag*, with the power each needs."""
        if (node, tag) not in self.written:
            self.written[node, tag] = tuple(self.written_by(node, tag))
        return self.written[node, tag]

    def written_by(self, node: int, tag: str) -> Iterator[tuple[Any, Expr]]:

        def walk(items: Any, power: Expr) -> Iterator[tuple[Any, Expr]]:
            for item in items:
                if hasattr(item, "_instructions"):
                    inner = _conditions_list_to_expr(item._conditions)
                    yield from walk(item._instructions, And((power, inner)))
                elif isinstance(item, ForLoopInstruction):
                    yield from walk(item.body, And((power, *self.turns(item))))
                elif instruction_writes_tag(item, tag):
                    yield item, power

        rung = resolve_rung(self.program, self.pdg.rung_nodes[node])
        if rung is not None:
            terms = [t for t in self.scope[node].terms if not self.never(t)]
            simple = terms[0] if len(terms) == 1 else Or(tuple(terms))
            if isinstance(simple, And) and all(t == YES for t in simple.terms):
                simple = YES
            yield from walk(rung._instructions, simple)

    @staticmethod
    def never(expr: Expr) -> bool:
        return isinstance(expr, And) and NO in expr.terms

    def stored(
        self, node: int, instr: Any, need: Atom, wanted: Any, context: CrossingContext
    ) -> Iterator[tuple[Expr, bool, float]]:
        """Yield what makes *instr* store a value that meets *need*.

        Each item is the need on its sources, whether the rung must have power, and a cost.
        """
        claim = forward(instr, need.tag, context)
        if isinstance(claim, Literal):
            meets = _eval_expr_from_state(need, {need.tag: claim.value}) is True
            yield (YES if meets else NO), True, 0
            return
        if isinstance(claim, Affine) and claim.source == need.tag:
            # It adds to itself, so it has to run a number of times.
            gap = (need.operand or 0) - self.now[need.tag]
            if claim.scale == 1 and claim.offset and gap / claim.offset > 0:
                times = -(-gap // claim.offset)
                yield YES, True, times - 1
            else:
                yield NO, True, 0
            return
        exact = reverse(instr, None, wanted, context)
        guess = propose(instr, None, wanted, context)
        for branches, cost in ((exact.branches, 0), (guess.branches, 0.1)):
            for branch in branches:
                powered = all(getattr(c, "expected", True) for c in branch)
                terms = tuple(self.need_of(c, need.tag) for c in branch)
                if NO not in terms:
                    yield And(terms) if terms else YES, powered, cost
                elif cost == 0:
                    yield NO, powered, 0
        rung = resolve_rung(self.program, self.pdg.rung_nodes[node])
        table = table_operand_from_copy(rung, need.tag, self.now, self.pdg, self.program)
        if table is not None:
            # An index that comes from outside can select any element of the block.
            pointer, block = self.tags.get(table.index_tag), table.block
            low = getattr(pointer, "min", None)
            high = getattr(pointer, "max", None)
            anywhere = range(0 if low is None else low, (block.end if high is None else high) + 1)
            known = index_values(table.index_tag, self.now, self.pdg, self.program)
            for indexes in (known, anywhere[:MAX_TABLE]):
                met = [
                    index
                    for index in indexes
                    if (value := _read_table(table, index, self.now)) is not None
                    and _eval_expr_from_state(need, {need.tag: value})
                ]
                for index in met[:MAX_WAYS]:
                    yield atom(table.index_tag, "==", index), True, 0
                if met:
                    break

    def need_of(self, part: Any, written: str = "") -> Expr:
        """Return a crossing's constraint as a need.  NO stands for one that cannot be met."""
        if isinstance(part, Eq):
            return (
                Or(tuple(atom(part.tag, "==", v) for v in part.values))
                if (len(part.values) != 1)
                else atom(part.tag, "==", next(iter(part.values)))
            )
        if isinstance(part, Cmp):
            return replace(atom(part.tag, part.op, part.bound), operand_is_tag=part.bound_is_tag)
        if isinstance(part, AffineCmp):
            return Atom(part.tag, FORMS[part.op], part.bound_tag, True, part.scale, part.offset)
        if isinstance(part, CondAttr):
            return YES
        if isinstance(part, Mask):
            now = self.now.get(part.tag, 0)
            return atom(part.tag, "==", (now & ~part.mask) | part.bits)
        if isinstance(part, Prior) and part.source != written:
            return self.prior(part)
        if isinstance(part, Quant):
            terms = tuple(
                replace(atom(name, part.op, part.value), operand_is_tag=part.value_is_tag)
                for name in part.block
            )
            return (Or if part.kind == "exists" else And)(terms)
        return NO

    def prior(self, part: Prior) -> Expr:
        need = self.need
        if need.form in ("xic", "xio"):
            return Atom(part.source, need.form)
        return atom(part.source, OPS[need.form], (need.operand - part.offset) / part.scale)

    def undisturbed(self, node: int, need: Atom) -> Iterator[Expr]:
        """Yield what stops each later rung of the scan from writing over the value."""
        for other in sorted(self.pdg.writers_of.get(need.tag, ())):
            if self.order[other] <= self.order[node]:
                continue
            for instr, power in self.instructions(other, need.tag):
                if self.owned(need.tag, instr):
                    continue
                if isinstance(instr, OutInstruction):
                    yield power if need.form == "xic" else negate(power)
                    continue
                claim = forward(instr, need.tag, CrossingContext(self.now, self.tags))
                value = claim.value if isinstance(claim, Literal) else UNKNOWN
                if value is not UNKNOWN and _eval_expr_from_state(need, {need.tag: value}):
                    continue
                # A rung that reads the value and then moves on is the next step, not a clash.
                if not reads(power, need.tag):
                    yield negate(power)

    # ------------------------------------------------------------------ text

    def rung(self, node: int) -> str:
        at = self.pdg.rung_nodes[node]
        where = f" of {at.subroutine}" if at.subroutine else ""
        return f"rung {at.rung_index + 1}{where}"

    def writers_text(self, tag: str) -> str:
        writers = sorted(self.pdg.writers_of.get(tag, ()))
        return ", ".join(self.rung(w) for w in writers) or "no rung writes it"
