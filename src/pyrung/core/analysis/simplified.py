"""Simplified Boolean form per terminal tag.

For every terminal, ``simplified_forms`` runs one scan of the program from power-up on
expressions instead of values (:class:`_Scan`).  It then simplifies the expression that the
terminal holds and renders it as a formula.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Set
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from pyrung.core.analysis.pdg import (
    TagRole,
    _extract_instruction_writes,
    _extract_reads_from_condition,
    _items_hold_return,
    _visit_indirect_refs,
    build_program_graph,
)
from pyrung.core.analysis.sp_tree import SPLeaf, SPNode, SPSeries
from pyrung.core.analysis.write_sites import instruction_write_targets
from pyrung.core.condition import AllCondition, AnyCondition
from pyrung.core.expression import Expression, TagExpr, is_randint_tag, may_be_float
from pyrung.core.instruction.base import Instruction
from pyrung.core.instruction.coils import (
    LatchInstruction,
    OutInstruction,
    ResetInstruction,
    coil_tags,
)
from pyrung.core.instruction.control import (
    CallInstruction,
    ForLoopInstruction,
    ReturnInstruction,
)
from pyrung.core.instruction.counters import CountDownInstruction, CountUpInstruction
from pyrung.core.instruction.timers import OffDelayInstruction, OnDelayInstruction
from pyrung.core.memory_block import IndirectBlockRange, IndirectExprRef, IndirectRef
from pyrung.core.rung import dsl_call
from pyrung.core.tag import Tag, TagType
from pyrung.core.validation._common import rung_label
from pyrung.core.validation.render import operand_name, render_condition

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph
    from pyrung.core.condition import Condition
    from pyrung.core.program import Program
    from pyrung.core.rung import Rung


# ---------------------------------------------------------------------------
# Expression types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Atom:
    """Leaf: a single contact or comparison.

    ``operand_is_tag`` preserves whether a comparison's right-hand operand was
    a tag reference before the condition was lowered to names. A string operand
    is otherwise ambiguous: it may be a literal string or the name of a tag.
    Consumers must use this receipt rather than guessing from ``str``.
    """

    tag: str
    # "xic"|"xio"|"rise"|"fall"|"truthy"|"eq"|"ne"|"lt"|"le"|"gt"|"ge", or "not_" and one of
    # "rise", "fall", "lt", "le", "gt" and "ge"
    form: str
    operand: Any = None
    operand_is_tag: bool = False
    operand_scale: int | float = 1
    operand_offset: int | float = 0
    # Unknown Condition subclasses historically became a synthetic
    # ``Atom(type_name, "xic")``. Keep that conservative projection for
    # existing simplified-expression consumers, but retain the raw construct so
    # readers with a strict support boundary can report that they did not
    # understand it.
    unsupported: Any = field(default=None, compare=False, hash=False, repr=False)
    # The pointer element an indirect comparison reads (``DS[Ptr] == 5``).  Its atom's
    # tag is only the comparison's class name.
    indirect_ref: Any = field(default=None, compare=False, hash=False, repr=False)
    # Whether a side can be NaN.  Then ``~(R < 5.0)`` is not ``R >= 5.0``.
    may_be_nan: bool = field(default=False, compare=False, hash=False, repr=False)

    def _key(self) -> tuple[str, str, Any, bool, int | float, int | float]:
        return (
            self.tag,
            self.form,
            _operand_key(self.operand),
            self.operand_is_tag,
            self.operand_scale,
            self.operand_offset,
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Atom):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())


class _ByIdentity:
    """An operand that equals only itself.

    An expression or a pointer element answers ``==`` with a condition, and an
    expression has no hash.  So an atom compares and hashes such an operand by identity.
    """

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _ByIdentity) and other.value is self.value

    def __hash__(self) -> int:
        return id(self.value)

    def __repr__(self) -> str:
        return repr(self.value)


def _operand_key(operand: Any) -> Any:
    if isinstance(operand, (Expression, IndirectRef, IndirectExprRef, IndirectBlockRange)):
        return _ByIdentity(operand)
    try:
        hash(operand)
    except TypeError:
        return _ByIdentity(operand)
    return operand


@dataclass(frozen=True)
class And:
    """Conjunction of terms."""

    terms: tuple[Expr, ...]


@dataclass(frozen=True)
class Or:
    """Disjunction of terms."""

    terms: tuple[Expr, ...]


@dataclass(frozen=True)
class Const:
    """Boolean constant (unconditional rung or annihilated expression)."""

    value: bool


Expr = Atom | And | Or | Const


class PermissiveSet(Set[str]):
    """Positive Boolean tags required by every path through a terminal form.

    Iteration yields logical tag names. Membership accepts either a logical name
    or a :class:`Tag`, keeping assertions tag-first without retaining Tag object
    identity in the simplified expression tree.
    """

    __slots__ = ("_names",)

    def __init__(self, names: frozenset[str]) -> None:
        self._names = names

    def __contains__(self, item: object) -> bool:
        if isinstance(item, Tag):
            return item.name in self._names
        return isinstance(item, str) and item in self._names

    def __iter__(self) -> Iterator[str]:
        return iter(sorted(self._names))

    def __len__(self) -> int:
        return len(self._names)

    def __repr__(self) -> str:
        if not self._names:
            return "set()"
        return "{" + ", ".join(repr(name) for name in sorted(self._names)) + "}"


@dataclass(frozen=True)
class TerminalForm:
    """The Boolean expression for one terminal tag, or the reason that there is none.

    The expression agrees with the value that a scan from power-up leaves in the tag.  A tag
    in it that some rung writes stands for the value that the reading rung sees.  When pyrung
    can't be sure of the expression, ``expr`` is None and ``reason`` says why.
    """

    tag: str
    expr: Expr | None
    writer_count: int
    pivot_count: int
    depth: int
    reason: str = ""

    @property
    def permissives(self) -> PermissiveSet:
        """Positive Boolean tags required on every path that makes this form true.

        Raises ``ValueError`` when the tag has no form.
        """
        if self.expr is None:
            raise ValueError(str(self))
        return PermissiveSet(_required_tags(self.expr, form="xic"))

    def __str__(self) -> str:
        if self.expr is None:
            return f"{self.tag} has no simplified form. {self.reason}"
        return f"{self.tag} = {render(self.expr)}"


# ---------------------------------------------------------------------------
# Condition → Expr conversion
# ---------------------------------------------------------------------------

_COMPARE_FORMS = {
    "CompareEq": "eq",
    "CompareNe": "ne",
    "CompareLt": "lt",
    "CompareLe": "le",
    "CompareGt": "gt",
    "CompareGe": "ge",
}

_INDIRECT_COMPARE_FORMS = {
    "IndirectCompareEq": "eq",
    "IndirectCompareNe": "ne",
    "IndirectCompareLt": "lt",
    "IndirectCompareLe": "le",
    "IndirectCompareGt": "gt",
    "IndirectCompareGe": "ge",
}


def _operand_label(value: Any) -> Any:
    """Render a comparison operand for display."""
    if isinstance(value, Tag):
        if value.readonly:
            return value.default
        return value.name
    return value


def _operand_is_tag(value: Any) -> bool:
    """Whether *value* remains a live tag reference after lowering."""
    return isinstance(value, Tag) and not value.readonly


def _may_be_nan(value: Any) -> bool:
    """Return whether one side of a comparison can be NaN, which only a Real can be."""
    if isinstance(value, (bool, int, float, str)):
        return value != value
    return may_be_float(TagExpr(value) if isinstance(value, Tag) else value)


def _condition_to_expr(condition: Any) -> Expr:
    """Convert a Condition object to an Expr."""
    from pyrung.core.condition import (
        AllCondition,
        AnyCondition,
        BitCondition,
        FallingEdgeCondition,
        IntTruthyCondition,
        NormallyClosedCondition,
        RisingEdgeCondition,
    )
    from pyrung.core.tag import ImmediateRef

    if isinstance(condition, AllCondition):
        children = tuple(_condition_to_expr(c) for c in condition.conditions)
        return And(children) if len(children) > 1 else children[0]

    if isinstance(condition, AnyCondition):
        children = tuple(_condition_to_expr(c) for c in condition.conditions)
        return Or(children) if len(children) > 1 else children[0]

    if isinstance(condition, BitCondition):
        tag = condition.tag
        if isinstance(tag, ImmediateRef):
            tag = tag.value
        return Atom(tag.name, "xic")

    if isinstance(condition, NormallyClosedCondition):
        tag = condition.tag
        if isinstance(tag, ImmediateRef):
            tag = tag.value
        return Atom(tag.name, "xio")

    if isinstance(condition, RisingEdgeCondition):
        tag = condition.tag
        if isinstance(tag, ImmediateRef):
            tag = tag.value
        return Atom(tag.name, "rise")

    if isinstance(condition, FallingEdgeCondition):
        tag = condition.tag
        if isinstance(tag, ImmediateRef):
            tag = tag.value
        return Atom(tag.name, "fall")

    if isinstance(condition, IntTruthyCondition):
        return Atom(condition.tag.name, "truthy")

    cls_name = type(condition).__name__

    if cls_name in _COMPARE_FORMS:
        return Atom(
            condition.tag.name,
            _COMPARE_FORMS[cls_name],
            _operand_label(condition.value),
            operand_is_tag=_operand_is_tag(condition.value),
            may_be_nan=_may_be_nan(condition.tag) or _may_be_nan(condition.value),
        )

    if cls_name in _INDIRECT_COMPARE_FORMS:
        return Atom(
            f"indirect({cls_name})",
            _INDIRECT_COMPARE_FORMS[cls_name],
            _operand_label(condition.value),
            operand_is_tag=_operand_is_tag(condition.value),
            indirect_ref=condition.indirect_ref,
            may_be_nan=True,
        )

    return Atom(cls_name, "xic", unsupported=condition)


def _reads_an_unnamed_value(condition: Condition, reads: Iterable[str]) -> bool:
    """Return whether *condition* reads through a pointer or draws a ``randint()``.

    The text of a form doesn't say which slot or which draw it reads.
    """
    found: list[Any] = []
    _visit_indirect_refs(condition, found.append, set(), found.append)
    return bool(found) or any(is_randint_tag(name) for name in reads)


@lru_cache(maxsize=4096)
def _sp_to_expr(node: SPNode) -> Expr:
    """Convert an SP tree to an Expr."""
    if isinstance(node, SPLeaf):
        return _condition_to_expr(node.condition)

    if isinstance(node, SPSeries):
        children = tuple(_sp_to_expr(c) for c in node.children)
        return And(children) if len(children) > 1 else children[0]

    children = tuple(_sp_to_expr(c) for c in node.children)
    return Or(children) if len(children) > 1 else children[0]


# ---------------------------------------------------------------------------
# Rung mapping (node_index → Rung object)
# ---------------------------------------------------------------------------


def _build_rung_map(program: Program) -> dict[int, Rung]:
    """Build node_index → Rung mapping, mirroring build_program_graph order."""
    mapping: dict[int, Rung] = {}
    index = 0

    def walk(rung: Rung) -> None:
        nonlocal index
        mapping[index] = rung
        index += 1
        for branch_rung in rung._branches:
            walk(branch_rung)

    for rung in program.rungs:
        walk(rung)

    for sub_name in sorted(program.subroutines):
        for rung in program.subroutines[sub_name]:
            walk(rung)

    return mapping


def _ote_resolvable(graph: ProgramGraph) -> frozenset[str]:
    """Return pivot tags where every writer rung uses OutInstruction (OTE).

    Only OTE writes have combinational semantics (tag = rung condition).
    Latch/reset, timers, counters, and copy are stateful — their tags
    cannot be reduced to a Boolean expression of the rung condition.
    """
    resolvable: set[str] = set()
    for tag_name, role in graph.tag_roles.items():
        if role != TagRole.PIVOT:
            continue
        writer_indices = graph.writers_of.get(tag_name, frozenset())
        if not writer_indices or graph.pointer_writers_of(tag_name):
            continue
        if all(tag_name in graph.rung_nodes[ni].ote_writes for ni in writer_indices):
            resolvable.add(tag_name)
    return frozenset(resolvable)


# ---------------------------------------------------------------------------
# One scan, run on expressions instead of values
# ---------------------------------------------------------------------------


#: The most contacts and compares in one form, and the most levels of ``And`` and ``Or``.
#: They bound the time as well, because a chain of XORs can double the form at each tag.
_MAX_ATOMS = 200
_MAX_LEVELS = 50
_TOO_LONG = "It is too long to show."
_TOO_MANY_CALLS = "The program calls its subroutines too many times to work it out."
#: The most rungs that repeated calls may run again, and the most calls inside each other.
_MAX_RERUNS = 2000
_MAX_CALLS = 50
#: The most pairs of terms that one check for "never on together" compares.
_MAX_PAIRS = 2000


@dataclass(frozen=True)
class _Signal:
    """What a contact, a rung or a Bool tag is at one point of the scan, as an expression."""

    expr: Expr
    pivot_count: int = 0
    depth: int = 0
    #: How many writes each tag in the expression had when a contact read it.
    reads: Mapping[str, int] = field(default_factory=dict)
    #: Why the expression is not to be trusted, or "".
    problem: str = ""


_ON = _Signal(Const(True))
_OFF = _Signal(Const(False))


def _join(kind: type[And] | type[Or], signals: Iterable[_Signal]) -> _Signal:
    """Return *signals* in series (``And``) or in parallel (``Or``)."""
    neutral, deciding = (_ON, _OFF) if kind is And else (_OFF, _ON)
    parts: list[_Signal] = []
    for signal in signals:
        if signal.expr == deciding.expr and not signal.problem:
            return deciding
        if signal.expr != neutral.expr or signal.problem:
            parts.append(signal)
    if not parts:
        return neutral
    if len(parts) == 1:
        return parts[0]
    reads: dict[str, int] = {}
    problem = next((part.problem for part in parts if part.problem), "")
    for part in parts:
        for name, writes in part.reads.items():
            if reads.setdefault(name, writes) != writes and not problem:
                problem = (
                    f"It depends on {name} at two points of the scan, and a rung can write "
                    f"{name} between them."
                )
    terms: list[Expr] = []
    for part in parts:
        terms.extend(part.expr.terms if isinstance(part.expr, kind) else (part.expr,))
    expr: Expr = kind(tuple(terms))
    if not problem and _cancel(terms):
        return deciding
    if not problem and _is_too_long(expr):
        expr = simplify(expr)
        problem = _TOO_LONG if _is_too_long(expr) else ""
    return _Signal(
        Const(True) if problem else expr,
        pivot_count=sum(part.pivot_count for part in parts),
        depth=max(part.depth for part in parts),
        reads=reads,
        problem=problem,
    )


def _is_too_long(expr: Expr) -> bool:
    atoms = 0

    def walk(node: Expr, levels: int) -> bool:
        nonlocal atoms
        if isinstance(node, (Atom, Const)):
            atoms += 1
            return atoms > _MAX_ATOMS
        return levels > _MAX_LEVELS or any(walk(term, levels + 1) for term in node.terms)

    return walk(expr, 1)


def _both(*signals: _Signal) -> _Signal:
    return _join(And, signals)


def _either(*signals: _Signal) -> _Signal:
    return _join(Or, signals)


def _not(signal: _Signal) -> _Signal:
    return replace(signal, expr=_negate(signal.expr))


def _never_both(a: _Signal, b: _Signal) -> bool:
    """Return whether *a* and *b* are provably never on together."""
    return not _both(a, b).problem and _exclude(a.expr, b.expr, [_MAX_PAIRS])


def _exclude(x: Expr, y: Expr, budget: list[int]) -> bool:
    """Return whether *x* and *y* are never on together, or False when *budget* runs out."""
    budget[0] -= 1
    if budget[0] < 0:
        return False
    if Const(False) in (x, y):
        return True
    if isinstance(x, Atom) and isinstance(y, Atom):
        return _atoms_exclude(x, y)
    for p, q in ((x, y), (y, x)):
        if isinstance(p, Or):
            return all(_exclude(term, q, budget) for term in p.terms)
    return any(
        _exclude(term, q, budget)
        for p, q in ((x, y), (y, x))
        if isinstance(p, And)
        for term in p.terms
    )


def _atoms_exclude(x: Atom, y: Atom) -> bool:
    if _negate(x) == y:
        return True
    if x.tag != y.tag or x.operand_is_tag or y.operand_is_tag:
        return False
    # Two different numbers, as in Mode == 1 and Mode == 3.
    return (
        x.form == y.form == "eq"
        and isinstance(x.operand, (int, float))
        and isinstance(y.operand, (int, float))
        and x.operand != y.operand
    )


def _without(signal: _Signal, known: _Signal) -> _Signal:
    """Return *signal* without the alternatives that can't be on while *known* is on."""
    if not isinstance(signal.expr, Or) or _both(signal, known).problem:
        return signal
    budget = [_MAX_PAIRS]
    terms = tuple(term for term in signal.expr.terms if not _exclude(term, known.expr, budget))
    if not terms:
        return _OFF
    return replace(signal, expr=terms[0] if len(terms) == 1 else Or(terms))


#: The status bit that follows the rung of each timer and counter.
_ENABLE_BITS: dict[type, str] = {
    OnDelayInstruction: "en_bit",
    OffDelayInstruction: "en_bit",
    CountUpInstruction: "cu_bit",
    CountDownInstruction: "cd_bit",
}


class _Scan:
    """Runs one scan of a program from power-up, on expressions instead of values.

    The scan visits the rungs, the branches and the subroutine calls in the order that the
    PLC solves them.  ``held`` then maps each Bool tag to the expression for its value.  A
    tag that no rung has written yet has no entry.

    A contact on a tag whose writers are all ``out()`` becomes the expression that the tag
    holds at that point.  Any other contact stays in the expression.  It stands for the
    value that the rung reads there.  An expression that would need two values of one tag
    has a ``problem``, and so does one that is too long to show.
    """

    def __init__(self, program: Program, graph: ProgramGraph, *, resolve: bool) -> None:
        self.held: dict[str, _Signal] = {}
        #: How many writes of each tag the scan has passed.
        self._writes: Counter[str] = Counter()
        self._program = program
        self._graph = graph
        self._resolvable = _ote_resolvable(graph) if resolve else frozenset()
        self._node_of = {id(rung): node for node, rung in _build_rung_map(program).items()}
        self._pointed: dict[int, set[str]] = {}
        for name in graph.tags:
            for node in graph.pointer_writers_of(name):
                self._pointed.setdefault(node, set()).add(name)
        #: On while the scan has not left the current subroutine or main early.
        self._live = _ON
        self._place = ""
        self._calls: list[str] = []
        self._reruns = 0
        self._nodes_in: dict[str, list[int]] = {}
        for index, node in enumerate(graph.rung_nodes):
            if node.subroutine is not None:
                self._nodes_in.setdefault(node.subroutine, []).append(index)
        self._written: dict[str, set[str]] = {}
        #: The ids of the rungs and coils that have run.
        self._ran: set[int] = set()
        #: How the last writes of a tag share a parent (see ``_drive``).
        self._siblings: dict[str, tuple[_Signal, _Signal, _Signal]] = {}
        self._run_rungs(None, program.rungs, _ON)

    def _run_rungs(self, subroutine: str | None, rungs: list[Rung], power: _Signal) -> None:
        caller = self._live, self._place
        self._live = power
        for index, rung in enumerate(rungs):
            self._place = rung_label(subroutine, index)
            self._run_row(rung, self._node_of[id(rung)], _ON)
        self._live, self._place = caller

    def _run_row(self, rung: Rung, node: int, parent: _Signal) -> None:
        """Run a rung, a branch or a body rung of a loop under the power of its *parent*."""
        again = id(rung) in self._ran
        self._reruns += again
        self._ran.add(id(rung))
        conditions = rung._conditions[rung._branch_condition_start :]
        own = _both(*(self._contact(condition, again) for condition in conditions))
        power = _both(parent, own)
        for item in rung._execution_items:
            if isinstance(item, Instruction):
                self._run_instruction(item, node, parent, own)
            else:
                self._run_row(item, self._node_of.get(id(item), node), power)

    def _contact(self, condition: Condition, again: bool) -> _Signal:
        if isinstance(condition, (AllCondition, AnyCondition)):
            return _join(
                And if isinstance(condition, AllCondition) else Or,
                [self._contact(c, again) for c in condition.conditions],
            )
        atom = _condition_to_expr(condition)
        assert isinstance(atom, Atom)
        reads = _extract_reads_from_condition(condition, {})
        if atom.unsupported is not None or _reads_an_unnamed_value(condition, reads):
            shown = render_condition(condition)
            problem = f"A form can't show the condition {shown} in {self._place}."
            return _Signal(atom, problem=problem)
        if again and atom.form in ("rise", "fall"):
            return _Signal(
                atom, problem=f"An edge contact in {self._place} runs twice in one scan."
            )
        name = atom.tag
        if atom.form in ("xic", "xio") and name in self._resolvable and name in self.held:
            value = self.held[name]
            # A tag that is too long to resolve makes this form too long as well.  The scan
            # that resolves nothing then gives the short form.
            if value.problem in ("", _TOO_LONG):
                value = replace(value, pivot_count=value.pivot_count + 1, depth=value.depth + 1)
                return value if atom.form == "xic" else _not(value)
        return _Signal(atom, reads={name: self._writes[name] for name in reads})

    def _run_instruction(
        self, instr: Instruction, node: int, parent: _Signal, own: _Signal
    ) -> None:
        power = _both(self._live, parent, own)
        if isinstance(instr, (OutInstruction, LatchInstruction, ResetInstruction)):
            if isinstance(instr, OutInstruction) and instr._oneshot:
                if id(instr) in self._ran:
                    own = replace(
                        own, problem=f"A one-shot in {self._place} runs twice in one scan."
                    )
                self._ran.add(id(instr))
            for tag in coil_tags(instr.target):
                self._drive(tag, instr, parent, own)
        elif isinstance(instr, CallInstruction):
            self._call(instr.subroutine_name, power)
        elif isinstance(instr, ReturnInstruction):
            self._live = _both(self._live, _without(_not(_both(parent, own)), self._live))
        else:
            enable = getattr(instr, _ENABLE_BITS.get(type(instr), ""), None)
            self._write(instr, node, power, besides=enable.tag.name if enable else "")
            if enable:
                self._drive(enable.tag, instr, parent, own)
            if isinstance(instr, ForLoopInstruction) and power != _OFF:
                self._run_loop(instr, node)

    def _call(self, name: str, power: _Signal) -> None:
        if power == _OFF:
            return
        if self._reruns > _MAX_RERUNS or len(self._calls) > _MAX_CALLS:
            # Skip every later call too, because one could run a skipped rung again.
            self._reruns = _MAX_RERUNS + 1
            for tag_name in self._written_by(name):
                self._writes[tag_name] += 1
                self._siblings.pop(tag_name, None)
                self.held[tag_name] = replace(_ON, problem=_TOO_MANY_CALLS)
            return
        if name in self._calls:
            power = replace(power, problem=f"Subroutine '{name}' calls itself.")
        if self._calls.count(name) < 2:
            self._calls.append(name)
            self._run_rungs(name, self._program.subroutines.get(name, []), power)
            self._calls.pop()

    def _written_by(self, subroutine: str) -> set[str]:
        """Return the tags that *subroutine* and the subroutines it calls can write."""
        if subroutine not in self._written:
            nodes = self._graph.rung_nodes
            reached = [subroutine]
            names: set[str] = set()
            for name in reached:
                for index in self._nodes_in.get(name, ()):
                    names |= nodes[index].all_writes | self._pointed.get(index, set())
                    reached += [each for each in nodes[index].calls if each not in reached]
            self._written[subroutine] = names
        return self._written[subroutine]

    def _run_loop(self, loop: ForLoopInstruction, node: int) -> None:
        """Run the body once.  Its writes have no expression, because each pass can differ."""
        before = self._live
        self._live = inside = replace(_ON, problem=f"A forloop() in {self._place} writes it.")
        for item in loop.body:
            if isinstance(item, Instruction):
                self._run_instruction(item, node, _ON, _ON)
            else:
                self._run_row(item, node, _ON)
        if _items_hold_return(loop.body):
            self._live = replace(inside, problem=f"A forloop() in {self._place} can return early.")
        else:
            self._live = before

    def _write(self, instr: Instruction, node: int, power: _Signal, *, besides: str) -> None:
        """Note each write of an instruction that is not a coil, except the one to *besides*."""
        names, _reads, faults = _extract_instruction_writes(instr, {})
        for target in instruction_write_targets(instr):
            if isinstance(target, (IndirectRef, IndirectExprRef, IndirectBlockRange)):
                names |= self._pointed.get(node, set())
                names |= {
                    name
                    for name in self._graph.rung_nodes[node].writes
                    if self._graph.tag_positions(name, [target.block])
                }
        # Some instructions also write while their rung is off, such as a counter.
        off = self._live == _OFF or (power == _OFF and instr.is_inert_when_disabled())
        written = _Signal(Const(True), problem=f"{dsl_call(instr)} writes it in {self._place}.")
        for name in (names | faults) - {besides}:
            self._writes[name] += 1
            self._siblings.pop(name, None)
            if not off:
                self.held[name] = written

    def _drive(self, tag: Tag, coil: Instruction, parent: _Signal, own: _Signal) -> None:
        """Write *tag* with a coil.  An enable bit of a timer or a counter works as an ``out()``."""
        name, live = tag.name, self._live
        self._writes[name] += 1
        held = self.held.get(name, _ON if tag.default else _OFF)
        siblings = self._siblings.pop(name, None)
        power = _both(live, parent, own)
        if isinstance(coil, ResetInstruction):
            # Leave out a reset that can't happen while the tag is on.
            if not _never_both(held, power):
                held = _both(held, _without(_not(power), held))
            self.held[name] = held
            return
        if isinstance(coil, LatchInstruction):
            if siblings is not None and siblings[0] is live and siblings[1] is parent:
                # Branches of one rung.  Show their parent's contacts once.
                own = _either(siblings[2], own)
                self.held[name] = _both(live, parent, own)
                self._siblings[name] = live, parent, own
                return
            self.held[name] = _either(held, power)
        elif live == _ON or held == _OFF:
            held = _OFF
            self.held[name] = power
        elif _never_both(held, live):
            self.held[name] = _either(held, power)
        else:
            skipped = _not(live)
            self.held[name] = _either(power, _both(skipped, _without(held, skipped)))
        if held == _OFF:
            self._siblings[name] = live, parent, own


_ORDERS = ("lt", "le", "gt", "ge")
_FLIPS = {"xic": "xio", "rise": "not_rise", "fall": "not_fall", "eq": "ne", "lt": "ge", "le": "gt"}
_NEGATED = _FLIPS | {negated: form for form, negated in _FLIPS.items()}


def _negate(expr: Expr) -> Expr:
    """Return the logical negation of *expr*, pushed down into the atoms."""
    if isinstance(expr, Const):
        return Const(not expr.value)

    if isinstance(expr, Atom):
        if expr.form == "truthy":
            return replace(expr, form="eq", operand=0)
        if expr.may_be_nan and expr.form in _ORDERS:
            return replace(expr, form=f"not_{expr.form}")
        if expr.form.startswith("not_"):
            return replace(expr, form=expr.form.removeprefix("not_"))
        return replace(expr, form=_NEGATED[expr.form])

    # De Morgan for compound expressions
    if isinstance(expr, And):
        return Or(tuple(_negate(t) for t in expr.terms))

    if isinstance(expr, Or):
        return And(tuple(_negate(t) for t in expr.terms))

    return expr  # pragma: no cover


# ---------------------------------------------------------------------------
# Simplification
# ---------------------------------------------------------------------------


def _expr_key(expr: Expr) -> tuple[Any, ...]:
    """Stable sort key for deduplication and canonical ordering."""
    if isinstance(expr, Const):
        return (0, expr.value)
    if isinstance(expr, Atom):
        return (
            1,
            expr.tag,
            expr.form,
            str(expr.operand),
            expr.operand_is_tag,
            expr.operand_scale,
            expr.operand_offset,
        )
    if isinstance(expr, And):
        return (2, tuple(_expr_key(t) for t in expr.terms))
    if isinstance(expr, Or):
        return (3, tuple(_expr_key(t) for t in expr.terms))
    return (9,)  # pragma: no cover


def simplify(expr: Expr) -> Expr:
    """Simplify a Boolean expression via algebraic rules.

    Runs to a fixed point: flatten, dedup, identity, annihilation,
    x with ~x, absorption, single-child unwrap.
    """
    for _ in range(20):
        reduced = _simplify_once(expr)
        if reduced == expr:
            return reduced
        expr = reduced
    return expr


def _simplify_once(expr: Expr) -> Expr:
    if isinstance(expr, (Const, Atom)):
        return expr

    if isinstance(expr, And):
        terms = _flatten_and(expr)
        terms = _dedup(terms)
        terms = _remove_identity(terms, Const(True))
        if Const(False) in terms or _cancel(terms):
            return Const(False)
        terms = _absorb(terms, Or)
        if not terms:
            return Const(True)
        if len(terms) == 1:
            return terms[0]
        return And(tuple(terms))

    if isinstance(expr, Or):
        terms = _flatten_or(expr)
        terms = _dedup(terms)
        terms = _remove_identity(terms, Const(False))
        if Const(True) in terms or _cancel(terms):
            return Const(True)
        terms = _absorb(terms, And)
        if not terms:
            return Const(False)
        if len(terms) == 1:
            return terms[0]
        return Or(tuple(terms))

    return expr  # pragma: no cover


def _flatten_and(expr: And) -> list[Expr]:
    result: list[Expr] = []
    for t in expr.terms:
        t = _simplify_once(t)
        if isinstance(t, And):
            result.extend(t.terms)
        else:
            result.append(t)
    return result


def _flatten_or(expr: Or) -> list[Expr]:
    result: list[Expr] = []
    for t in expr.terms:
        t = _simplify_once(t)
        if isinstance(t, Or):
            result.extend(t.terms)
        else:
            result.append(t)
    return result


def _dedup(terms: list[Expr]) -> list[Expr]:
    seen: set[tuple[Any, ...]] = set()
    result: list[Expr] = []
    for t in terms:
        key = _expr_key(t)
        if key not in seen:
            seen.add(key)
            result.append(t)
    return result


def _remove_identity(terms: list[Expr], identity: Const) -> list[Expr]:
    return [t for t in terms if t != identity]


def _cancel(terms: Iterable[Expr]) -> bool:
    """Return whether *terms* hold a contact or a compare together with its negation."""
    atoms = {term for term in terms if isinstance(term, Atom)}
    return any(_negate(atom) in atoms for atom in atoms)


def _absorb(
    terms: list[Expr],
    inner_type: type[Or] | type[And],
) -> list[Expr]:
    """Shorten the inner terms with the atoms beside them.

    Or(a, And(a, b)) is a, and Or(a, And(~a, b)) is Or(a, b).  The same holds with And and Or
    swapped.
    """
    atoms = [t for t in terms if isinstance(t, Atom)]
    if not atoms:
        return terms
    beside = {_expr_key(atom) for atom in atoms}
    negated = {_expr_key(_negate(atom)) for atom in atoms}

    result: list[Expr] = []
    for t in terms:
        if isinstance(t, inner_type):
            keys = [_expr_key(child) for child in t.terms]
            if not beside.isdisjoint(keys):
                continue
            if not negated.isdisjoint(keys):
                kept = [
                    child for child, key in zip(t.terms, keys, strict=True) if key not in negated
                ]
                t = _simplify_once(inner_type(tuple(kept)))
        result.append(t)
    return result


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

_OP_SYMBOLS = {
    "eq": "==",
    "ne": "!=",
    "lt": "<",
    "le": "<=",
    "gt": ">",
    "ge": ">=",
}


def render(expr: Expr) -> str:
    """Render an expression as a human-readable string."""
    return _render(expr, parent=None)


def _render(expr: Expr, parent: type | None) -> str:
    if isinstance(expr, Const):
        return "True" if expr.value else "False"

    if isinstance(expr, Atom):
        if expr.form == "xic":
            return expr.tag
        if expr.form == "xio":
            return f"~{expr.tag}"
        if expr.form in ("rise", "fall"):
            return f"{expr.form}({expr.tag})"
        if expr.form in ("not_rise", "not_fall"):
            return f"~{_NEGATED[expr.form]}({expr.tag})"
        if expr.form.startswith("not_"):
            return f"~({_render(_negate(expr), parent=None)})"
        if expr.form == "truthy":
            return f"{expr.tag} != 0"
        if expr.form in _OP_SYMBOLS:
            operand = str(expr.operand) if expr.operand_is_tag else operand_name(expr.operand)
            if expr.operand_is_tag and (expr.operand_scale != 1 or expr.operand_offset != 0):
                operand = f"({expr.operand_scale!r} * {expr.operand} + {expr.operand_offset!r})"
            return f"{expr.tag} {_OP_SYMBOLS[expr.form]} {operand}"
        return expr.tag

    if isinstance(expr, And):
        parts = [_render(t, And) for t in expr.terms]
        inner = ", ".join(parts)
        if parent is not None:
            return f"And({inner})"
        return inner

    if isinstance(expr, Or):
        parts = [_render(t, Or) for t in expr.terms]
        return f"Or({', '.join(parts)})"

    return "?"  # pragma: no cover


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def _required_tags(expr: Expr, *, form: str) -> frozenset[str]:
    """Return tags with *form* on every path that can make *expr* true."""
    if isinstance(expr, Atom):
        if expr.form == form and expr.unsupported is None:
            return frozenset({expr.tag})
        return frozenset()
    if isinstance(expr, And):
        return frozenset().union(*(_required_tags(term, form=form) for term in expr.terms))
    if isinstance(expr, Or):
        required = [_required_tags(term, form=form) for term in expr.terms]
        if not required:
            return frozenset()
        return frozenset.intersection(*required)
    return frozenset()


def simplified_forms(program: Program) -> dict[str, TerminalForm]:
    """Compute the simplified Boolean form for every terminal tag."""
    graph = build_program_graph(program)
    # Resolving a tag can put two values of another tag in one form.  Then try the form with
    # the tags unresolved.
    scans = [_Scan(program, graph, resolve=resolve) for resolve in (True, False)]

    results: dict[str, TerminalForm] = {}
    for name, role in sorted(graph.tag_roles.items()):
        if role != TagRole.TERMINAL:
            continue
        # The graph has no tag for a slot that only a pointer reaches.
        tag = graph.tags.get(name)
        unwritten = _ON if tag is not None and tag.default else _OFF
        values = [scan.held.get(name, unwritten) for scan in scans]
        value = next((value for value in values if not value.problem), values[0])
        reason = value.problem
        if tag is None:
            reason = reason or "Only a pointer reaches it."
        elif tag.type != TagType.BOOL:
            reason = f"Its type is {tag.type.name.capitalize()}, and only a Bool has a form."
        results[name] = TerminalForm(
            tag=name,
            expr=None if reason else simplify(value.expr),
            writer_count=len(graph.writers_of.get(name, ())),
            pivot_count=0 if reason else value.pivot_count,
            depth=0 if reason else value.depth,
            reason=reason,
        )
    return results
