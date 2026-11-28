"""Stuck-bit validation for pyrung programs.

Detects latch/reset imbalances where a Bool tag can be latched but never
reset (stuck HIGH) or reset but never latched (stuck LOW).

Covers ``LatchInstruction``, ``ResetInstruction``, ``CopyInstruction`` and
``FillInstruction`` when the destination is a Bool tag (source-aware: literal
True/1 → latch, literal False/0 → reset, tag/expression → both).  All four are
INERT_WHEN_DISABLED=True — they only fire when their rung condition is
true — so *rung conditions matter* for reachability analysis (unlike the
INERT_WHEN_DISABLED=False conflicting-output validator).

``OutInstruction`` is covered too, because an ``out`` coil only self-clears on
the scans where it actually runs.  The question is asked of the *coil*, not of
one site: **is there a scan on which none of this coil's ``out`` instructions
execute?**  If so the coil holds its last value on that scan, the ``out``
supplies only the latch side, and something else must ``reset`` it — exactly as
if it had been written ``latch(...)``.

An ``out`` in the main program answers no by itself, unless it sits in a forloop
body: a false For rung skips its body, so that ``out`` runs only while its loop
does (a count read from a tag may run no iteration, and a oneshot loop runs only
on its rung's rising edge).  So does a set of ``out``
sites whose subroutines *cover* the state space between them — the state-machine
idiom where every state's subroutine drives the coil, so one of them writes it
every scan.  Coverage is proved via :func:`_chains_cover_domain`, and needs the
state tag to declare a closed domain (``choices=`` or ``min``/``max``); without
one, nothing rules out an unhandled state and the coil is reported.

Only *scope entry* matters here, never the rung's own condition: a rung that
runs and evaluates false has still run, and its ``out`` still drove the coil low.
What breaks the guarantee is the scan never reaching the instruction at all — a
conditional ``call``, or a ``return_early()`` or ``end_early()`` above it.

Explicitly out of scope for this module:
  - Counter/timer accumulator stuck values
  - Branch-level set-point analysis
  - BDD/SMT-based condition satisfiability upgrades

Conservative stance: when pattern matching cannot prove a contradiction,
the site is treated as reachable.  This eliminates false positives on
legitimate subroutine-gated pause patterns at the cost of potential false
negatives.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, assert_never

from pyrung.core.analysis.write_sites import (
    instruction_write_targets,
    instruction_written_tags,
)
from pyrung.core.instruction.operands import (
    ConstArg,
    ExprArg,
    PointerArg,
    TagArg,
    Value,
    operand_tags,
)
from pyrung.core.tag import tag_written_from_outside
from pyrung.core.validation._common import (
    DomainMap,
    WriteSite,
    _build_caller_map,
    _caller_conditions,
    _CallerMap,
    _chains_cover_domain,
    _collect_write_sites,
    _domain_map,
    _flatten_and_conditions,
    _inexact_entry_subroutines,
    _scope_reach_chains,
    _tag_name,
    iter_rungs,
    site_frame,
    walk_instructions,
)
from pyrung.core.validation.display import FindingDisplay, _FindingTextMixin
from pyrung.core.validation.severity import Severity

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from pyrung.core.analysis.pdg import ProgramGraph
    from pyrung.core.condition import Condition
    from pyrung.core.program import Program
    from pyrung.core.tag import Tag

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

COIL_STUCK_HIGH = "COIL_STUCK_HIGH"
COIL_STUCK_LOW = "COIL_STUCK_LOW"

_COPY_LATCH = "CopyInstruction(latch)"
_COPY_RESET = "CopyInstruction(reset)"

_OUT_LATCH = "OutInstruction(latch)"
_OUT_RESET = "OutInstruction(reset)"
# Toggle, debounce, flasher and timed coils drive their bit both ways themselves.
_VARIANT_LATCH = "OutVariant(latch)"
_VARIANT_RESET = "OutVariant(reset)"

# ---------------------------------------------------------------------------
# Latch/Reset target extractor
# ---------------------------------------------------------------------------


def _classify_copy_source_for_bool(source: Value) -> list[str]:
    """Classify a Copy source for Bool-destination stuck-bit analysis.

    Returns instruction-type labels for partitioning into latch/reset buckets.
    """
    match source:
        case ConstArg(value=True):
            return [_COPY_LATCH]
        case ConstArg(value=False):
            return [_COPY_RESET]
        case ConstArg(value=int() as number):
            return [_COPY_RESET] if number == 0 else [_COPY_LATCH]
        case ConstArg() | TagArg() | PointerArg() | ExprArg():
            return [_COPY_LATCH, _COPY_RESET]
        case _:
            assert_never(source)


def _latch_reset_write_targets(instr: Any) -> list[tuple[str, str]]:
    """Return (tag_name, instruction_type) pairs for latch/reset-like writes.

    Covers LatchInstruction, ResetInstruction, CopyInstruction and FillInstruction
    when the destination is a Bool tag (source-aware classification), and OutInstruction
    (both sides — whether the reset side is *guaranteed* is a property of the coil,
    which :func:`_self_clearing_coils` decides later).
    """
    from pyrung.core.instruction.coils import LatchInstruction, OutInstruction, ResetInstruction
    from pyrung.core.instruction.data_transfer import CopyInstruction, FillInstruction
    from pyrung.core.instruction.out_variants import (
        DebounceInstruction,
        FlasherInstruction,
        TimedInstruction,
        ToggleInstruction,
    )
    from pyrung.core.tag import TagType

    if isinstance(instr, (LatchInstruction, ResetInstruction)):
        itype = type(instr).__name__
        return [(tag.name, itype) for tag in operand_tags(instr.target)]

    if isinstance(instr, OutInstruction):
        return [
            (tag.name, itype)
            for tag in operand_tags(instr.target)
            if tag.type == TagType.BOOL
            for itype in (_OUT_LATCH, _OUT_RESET)
        ]

    if isinstance(
        instr, (ToggleInstruction, DebounceInstruction, FlasherInstruction, TimedInstruction)
    ):
        return [
            (tag.name, itype)
            for tag in operand_tags(instr.target)
            for itype in (_VARIANT_LATCH, _VARIANT_RESET)
        ]

    if isinstance(instr, (CopyInstruction, FillInstruction)):
        source = instr.source if isinstance(instr, CopyInstruction) else instr.value
        results: list[tuple[str, str]] = []
        for tag in operand_tags(instr.dest):
            if tag.type != TagType.BOOL:
                continue
            for itype in _classify_copy_source_for_bool(source):
                results.append((tag.name, itype))
        return results

    return []


def _store_sides(instr: Any) -> list[str]:
    """The sides a store by *instr* supplies to a Bool tag.

    A ``copy()`` or ``fill()`` of a literal supplies only its own side.  Any other
    store may write either value.
    """
    from pyrung.core.instruction.data_transfer import CopyInstruction, FillInstruction

    if isinstance(instr, CopyInstruction):
        return _classify_copy_source_for_bool(instr.source)
    if isinstance(instr, FillInstruction):
        return _classify_copy_source_for_bool(instr.value)
    return [_COPY_LATCH, _COPY_RESET]


def _instructions_with_loop_bodies(instructions: Iterable[Any]) -> Iterator[Any]:
    from pyrung.core.instruction.control import ForLoopInstruction

    for instr in instructions:
        yield instr
        if isinstance(instr, ForLoopInstruction):
            yield from _instructions_with_loop_bodies(instr.instructions)


def _pointer_sides(
    program: Program, graph: ProgramGraph, names: set[str]
) -> tuple[set[str], set[str]]:
    """The tags in *names* that a write through a pointer may set, and those it may clear.

    The pointer's declared bounds name the elements of a small block.  In a block too
    large to list, the graph names the elements the pointer can reach.  It names them
    by rung, so this counts each pointer write in a rung for every element that the
    rung's pointer writes can reach.
    """
    from pyrung.core.analysis.pdg import _extract_write_targets
    from pyrung.core.memory_block import IndirectBlockRange, IndirectExprRef, IndirectRef

    node_index = {id(node): index for index, node in enumerate(graph.rung_nodes)}
    set_by: set[str] = set()
    cleared_by: set[str] = set()
    for loc, rung in iter_rungs(program):
        node = graph.rung_node(
            scope=loc.scope,
            subroutine=loc.subroutine,
            rung_index=loc.rung_index,
            branch_path=loc.branch_path,
        )
        index = node_index.get(id(node)) if node is not None else None
        for instr in _instructions_with_loop_bodies(rung._instructions):
            pointers = [
                target
                for target in instruction_write_targets(instr)
                if isinstance(target, (IndirectRef, IndirectExprRef, IndirectBlockRange))
            ]
            if not pointers:
                continue
            reached: set[str] = set()
            for leaf in pointers:
                reached |= _extract_write_targets(leaf, {})[0]
            reached &= names
            if index is not None:
                reached |= {name for name in names if index in graph.unlisted_writers_of(name)}
            sides = _store_sides(instr)
            if _COPY_LATCH in sides:
                set_by |= reached
            if _COPY_RESET in sides:
                cleared_by |= reached
    return set_by, cleared_by


def _written_unclassified(program: Program, names: set[str]) -> set[str]:
    """The tags in *names* that an instruction such as ``math()`` or ``unpack_to_bits()``
    writes by name.

    Such a write may store either value, so the check skips the tag.
    """
    found: set[str] = set()
    for instr in walk_instructions(program):
        classified = {name for name, _itype in _latch_reset_write_targets(instr)}
        found.update(
            tag.name
            for tag in instruction_written_tags(instr)
            if tag.name in names and tag.name not in classified
        )
    return found


# ---------------------------------------------------------------------------
# Retentive out: a coil whose out() the scan can skip
# ---------------------------------------------------------------------------


def _return_rungs(program: Program) -> dict[str | None, tuple[int, ...]]:
    """Rung indices holding a ``return_early()``, per subroutine, and an ``end_early()``.

    The main program's ``end_early()`` rungs are under ``None``.  An early return
    skips every rung below it, so an ``out`` under one cannot be proved to execute
    — even when the subroutine itself is called every scan.
    """
    from pyrung.core.instruction.control import ReturnInstruction

    returns: dict[str | None, list[int]] = defaultdict(list)

    def _scan(rung: Any, sub_name: str | None, rung_index: int) -> None:
        if any(isinstance(instr, ReturnInstruction) for instr in rung._instructions):
            returns[sub_name].append(rung_index)
        for branch in rung._branches:
            _scan(branch, sub_name, rung_index)

    for rung_index, rung in enumerate(program.rungs):
        _scan(rung, None, rung_index)
    for sub_name, sub_rungs in program.subroutines.items():
        for rung_index, rung in enumerate(sub_rungs):
            _scan(rung, sub_name, rung_index)

    return {name: tuple(indices) for name, indices in returns.items()}


def _loop_exit_skippable(program: Program) -> frozenset[int]:
    """Ids of instructions in a forloop whose body can break or continue.

    A ``break_loop()`` or ``continue_loop()`` may skip any of them on a scan
    (and the outer loop's, for a nested one), so none is proved to execute.
    """
    from pyrung.core.instruction.control import (
        BreakInstruction,
        ContinueInstruction,
        ForLoopInstruction,
    )
    from pyrung.core.validation._common import walk_instructions

    def _flat(loop: ForLoopInstruction) -> list[Any]:
        out: list[Any] = []
        for instr in loop.instructions:
            out.append(instr)
            if isinstance(instr, ForLoopInstruction):
                out.extend(_flat(instr))
        return out

    skippable: set[int] = set()
    for instr in walk_instructions(program):
        if not isinstance(instr, ForLoopInstruction):
            continue
        body = _flat(instr)
        if any(isinstance(item, (BreakInstruction, ContinueInstruction)) for item in body):
            skippable.update(id(item) for item in body)
    return frozenset(skippable)


def _loop_run_conditions(program: Program) -> dict[int, tuple[Condition, ...] | None]:
    """Return, for each forloop body instruction (by id), the conditions its loop runs under.

    A false For rung skips its body, so an ``out()`` there runs only when the
    innermost loop around it is enabled.  A loop whose count is read from a tag
    may run no iteration at all (a count of 0).  A oneshot loop runs its body
    only on its rung's rising edge.  The bodies of these two kinds of loop map
    to ``None``.
    """
    from pyrung.core.instruction.control import ForLoopInstruction

    def _loop_only(instr: Any) -> list[tuple[str, str]]:
        return [("", "ForLoop")] if isinstance(instr, ForLoopInstruction) else []

    def _flat(loop: ForLoopInstruction) -> list[Any]:
        out: list[Any] = []
        for instr in loop.instructions:
            out.append(instr)
            if isinstance(instr, ForLoopInstruction):
                out.extend(_flat(instr))
        return out

    run: dict[int, tuple[Condition, ...] | None] = {}
    # Outer loops come first in walk order, so an inner loop's entry wins.
    for site in _collect_write_sites(program, target_extractor=_loop_only):
        loop = site.instruction
        # A constant count always runs the body, because forloop() refuses one below 1.
        count: Value = loop.count
        match count:
            case ConstArg(value=int() as constant) if not isinstance(constant, bool):
                runs = not loop._oneshot
            case ConstArg() | TagArg() | PointerArg() | ExprArg():
                runs = False
            case _:
                assert_never(count)
        for instr in _flat(loop):
            outer = run.get(id(loop), ())
            run[id(instr)] = None if outer is None or not runs else site.conditions
    return run


def _site_run_chains(
    site: WriteSite,
    reach_chains: dict[str, tuple[tuple[Condition, ...], ...]],
    return_rungs: dict[str | None, tuple[int, ...]],
    loop_conditions: dict[int, tuple[Condition, ...] | None] | None = None,
) -> tuple[tuple[Condition, ...], ...]:
    """The condition chains under which the scan executes this site's instruction.

    An OR of AND-chains — empty tuple when nothing can be proved (an uncalled
    subroutine, or a ``return_early()`` or ``end_early()`` above the site that may
    skip it), and ``((),)`` — the always-true chain — for any other site in the main
    program.  A site in a forloop body also needs its loop enabled (*loop_conditions*).
    """
    if any(index < site.rung_index for index in return_rungs.get(site.subroutine, ())):
        return ()
    if site.scope == "main":
        chains: tuple[tuple[Condition, ...], ...] = ((),)
    else:
        assert site.subroutine is not None
        chains = reach_chains.get(site.subroutine, ())
    if loop_conditions is None or id(site.instruction) not in loop_conditions:
        return chains
    loop = loop_conditions[id(site.instruction)]
    if loop is None:
        return ()
    return tuple(chain + loop for chain in chains)


def _self_clearing_coils(
    out_sites: dict[str, list[WriteSite]],
    reach_chains: dict[str, tuple[tuple[Condition, ...], ...]],
    return_rungs: dict[str | None, tuple[int, ...]],
    domains: DomainMap,
    loop_conditions: dict[int, tuple[Condition, ...] | None] | None = None,
) -> set[str]:
    """Coils whose ``out`` instructions are proved to execute on *every* scan.

    Such a coil is a pure function of the scan — it de-energizes itself and can
    never freeze.  The union of every ``out`` site's run-chains must cover the
    state space: one unconditional site does it, and so does a state machine whose
    per-state subroutines all drive the coil, provided the state tag declares a
    closed domain.
    """
    self_clearing: set[str] = set()
    for tag_name, sites in out_sites.items():
        chains: list[tuple[Condition, ...]] = []
        for site in sites:
            chains.extend(_site_run_chains(site, reach_chains, return_rungs, loop_conditions))
        if _chains_cover_domain(chains, domains):
            self_clearing.add(tag_name)
    return self_clearing


def _undeclared_domain_tags(
    sites: Iterable[WriteSite],
    reach_chains: dict[str, tuple[tuple[Condition, ...], ...]],
    return_rungs: dict[str | None, tuple[int, ...]],
    tags: dict[str, Tag],
    domains: DomainMap,
    loop_conditions: dict[int, tuple[Condition, ...] | None] | None = None,
) -> list[str]:
    """Tags whose *missing* domain declaration is the only thing blocking coverage.

    An undeclared tag in the guards is not on its own worth reporting.  Most of these
    coils have a real gap that no declaration would close — a mode the ladder simply
    never drives them in — and pointing at whichever tag happens to lack a ``choices=``
    would send the engineer off to fix the wrong thing.  So the suggestion is *tested*
    first: give every undeclared tag the domain of the values its guards actually
    compare against, and see whether coverage then follows.  If it does, the missing
    declaration is the whole story and we say so.  If it does not, the gap is a
    genuinely undriven state and we stay quiet about domains.
    """
    from pyrung.core.tag import TagType

    chains: list[tuple[Condition, ...]] = []
    for site in sites:
        chains.extend(_site_run_chains(site, reach_chains, return_rungs, loop_conditions))

    # The literal values each undeclared tag is compared against across the guards.
    mentioned: dict[str, set[int | float]] = defaultdict(set)
    for chain in chains:
        for cond in _flatten_and_conditions(chain):
            name = _tag_name(getattr(cond, "tag", None))
            tag = tags.get(name) if name is not None else None
            if tag is None or tag.type == TagType.BOOL or name in domains:
                continue
            value = getattr(cond, "value", None)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                mentioned[tag.name].add(value)

    if not mentioned:
        return []

    assumed: DomainMap = {**domains, **mentioned}
    if not _chains_cover_domain(chains, assumed):
        return []  # a declaration would not close this gap — do not send them after it
    return sorted(mentioned)


# ---------------------------------------------------------------------------
# Reachability analysis
# ---------------------------------------------------------------------------


def _conditions_provably_unreachable(conditions: tuple[Any, ...]) -> bool:
    """Check if an AND-chain of conditions is provably unsatisfiable.

    Uses per-tag domain feasibility to catch both pairwise contradictions
    and transitive unsatisfiability (e.g. ``CompareEq(T, 4) + CompareGt(T, 5)``).
    """
    from pyrung.core.validation._common import _conjunction_satisfiable

    return not _conjunction_satisfiable(conditions)


def _site_provably_unreachable(site: WriteSite, caller_map: _CallerMap) -> bool:
    """Determine whether a latch/reset site is provably unreachable.

    A site is provably unreachable if:
      (a) its own rung conditions contain a contradicting pair, OR
      (b) it lives in a subroutine AND every caller chain from the caller
          map is itself provably unreachable by rule (a).

    For main-scope sites, only (a) applies.
    """
    # Check the site's own conditions
    own_unreachable = _conditions_provably_unreachable(site.conditions)

    if site.scope == "main":
        return own_unreachable

    # Subroutine scope: even if the site's own conditions are satisfiable,
    # it's unreachable if every caller is unreachable.
    assert site.subroutine is not None
    caller_chains = _caller_conditions(site, caller_map)

    # No callers → uncalled subroutine → unreachable
    if not caller_chains:
        return True

    # If the site's own conditions are contradictory it's unreachable
    # regardless of callers.
    if own_unreachable:
        return True

    # Every caller chain must be provably unreachable for the site to be
    # unreachable.  If ANY caller is reachable, the site is reachable.
    for chain in caller_chains:
        if not _conditions_provably_unreachable(chain):
            return False
    return True


# ---------------------------------------------------------------------------
# Public types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StuckBitFinding(_FindingTextMixin):
    """A stuck-bit finding for a single tag."""

    code: str
    target_name: str
    kind: Literal["high", "low"]
    reachable_sites: tuple[WriteSite, ...]
    missing_side: str
    display: FindingDisplay
    severity: Severity = "warning"

    @property
    def message(self) -> str:
        return self.display.as_text()


def _site_signature(site: WriteSite) -> tuple[Any, ...]:
    """Location-only signature for a write site (ignores the target tag).

    Two findings whose reachable sites share this signature were produced by
    the *same instruction* — e.g. a range reset/fill that clears a whole block
    of coils — so they describe one pattern, not independent stuck bits.
    """
    return (
        site.scope,
        site.subroutine,
        site.rung_index,
        site.branch_path,
        site.instruction_index,
        site.instruction_type,
        site.source_file,
        site.source_line,
    )


@dataclass(frozen=True)
class StuckBitGroup:
    """A set of stuck-bit findings sharing kind, missing side, and write sites.

    A range-style instruction (block reset/fill) touching many tags produces
    one finding per tag.  Grouping collapses those into a single entry keyed on
    the shared reachable sites, so a 140-coil block clear reads as one pattern
    instead of 140 near-identical lines.  Member findings are preserved in
    ``findings`` so consumers can still expand to per-tag detail.
    """

    code: str
    kind: Literal["high", "low"]
    missing_side: str
    sites: tuple[WriteSite, ...]
    findings: tuple[StuckBitFinding, ...]

    @property
    def target_names(self) -> tuple[str, ...]:
        return tuple(f.target_name for f in self.findings)

    @property
    def common_prefix(self) -> str:
        """Longest shared name prefix across members ('' if none).

        A display label only — e.g. ``A_Alm`` for a bank of alarm coils.  Not
        used for grouping (that keys on the shared write site, not the name).
        """
        names = self.target_names
        if not names:
            return ""
        prefix = names[0]
        for name in names[1:]:
            while prefix and not name.startswith(prefix):
                prefix = prefix[:-1]
            if not prefix:
                return ""
        return prefix

    @property
    def display(self) -> FindingDisplay:
        """Presentation view: the lone member's own display, or a merged one."""
        if len(self.findings) == 1:
            return self.findings[0].display
        # low = reset here but latched nowhere; high = latched here but reset nowhere.
        here, nowhere, verb = (
            ("reset", "latched", "latch") if self.kind == "low" else ("latched", "reset", "reset")
        )
        names = ", ".join(self.target_names)
        return FindingDisplay(
            code=self.code,
            severity=self.findings[0].severity,
            frames=tuple(site_frame(s) for s in self.sites),
            problem=f"{len(self.findings)} coils are {here} here, {nowhere} nowhere: {names}.",
            hint=f"did you forget to {verb} them?",
        )

    @property
    def message(self) -> str:
        return self.display.as_text()


@dataclass(frozen=True)
class StuckBitReport:
    findings: tuple[StuckBitFinding, ...]

    def summary(self) -> str:
        if not self.findings:
            return "No stuck bits."
        return f"{len(self.findings)} stuck bit(s)."

    def grouped(self) -> tuple[StuckBitGroup, ...]:
        """Collapse findings sharing kind, missing side, and write-site signature.

        Findings produced by the same instruction (a block reset/fill that
        touches many tags) merge into one ``StuckBitGroup``.  A finding with a
        unique signature becomes a single-member group whose ``message`` is its
        original per-tag message.  Group order follows first appearance.
        """
        buckets: dict[tuple[Any, ...], list[StuckBitFinding]] = {}
        order: list[tuple[Any, ...]] = []
        for finding in self.findings:
            key = (
                finding.code,
                finding.missing_side,
                frozenset(_site_signature(s) for s in finding.reachable_sites),
            )
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(finding)

        groups: list[StuckBitGroup] = []
        for key in order:
            members = buckets[key]
            first = members[0]
            groups.append(
                StuckBitGroup(
                    code=first.code,
                    kind=first.kind,
                    missing_side=first.missing_side,
                    sites=first.reachable_sites,
                    findings=tuple(members),
                )
            )
        return tuple(groups)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def validate_stuck_bits(program: Program) -> StuckBitReport:
    """Validate a Program for stuck latch/reset bits.

    Detects tags that can be latched but never reset (STUCK_HIGH) or reset
    but never latched (STUCK_LOW).

    Skips ``readonly`` tags (frozen constants) and ``external`` tags (the
    missing latch or reset side is handled outside the ladder).

    Returns a StuckBitReport with one finding per stuck tag.
    """
    from pyrung.core.analysis.pdg import build_program_graph
    from pyrung.core.instruction.coils import LatchInstruction, ResetInstruction
    from pyrung.core.instruction.data_transfer import FillInstruction

    sites = _collect_write_sites(program, target_extractor=_latch_reset_write_targets)
    graph = build_program_graph(program)
    site_names = {site.target_name for site in sites}
    written_unclassified = _written_unclassified(program, site_names)
    set_by_pointer, cleared_by_pointer = _pointer_sides(program, graph, site_names)
    # readonly and external come from the tag each instruction writes. A rung can test a
    # tag no latch or reset writes, so the declared domains come from every tag the
    # program uses.
    written_tags = {
        tag.name: tag
        for instr in {id(site.instruction): site.instruction for site in sites}.values()
        for tag in instruction_written_tags(instr)
    }
    caller_map = _build_caller_map(program)
    domains = _domain_map(graph.tags)
    return_rungs = _return_rungs(program)
    # An end_early() may skip the calls below it and the calls after it in its own
    # rung.  So only the calls in the rungs above the first end_early() prove that a
    # subroutine runs.
    ends = return_rungs.get(None, ())
    reach_chains = _scope_reach_chains(program, main_stop=min(ends) if ends else None)
    # A call can enter a subroutine in a way that its conditions do not decide (a
    # forloop body-rung contact that an iteration can change, a oneshot loop, a
    # break_loop()).  Such a subroutine may or may not run on every scan, so nothing
    # can be claimed about it and its coils are not reported.
    for sub_name in _inexact_entry_subroutines(program):
        reach_chains[sub_name] = ((),)

    # Partition sites by target and instruction type
    latch_types = {LatchInstruction.__name__, _COPY_LATCH, _OUT_LATCH, _VARIANT_LATCH}
    reset_types = {ResetInstruction.__name__, _COPY_RESET, _OUT_RESET, _VARIANT_RESET}

    out_sites: dict[str, list[WriteSite]] = defaultdict(list)
    for site in sites:
        if site.instruction_type == _OUT_LATCH:
            out_sites[site.target_name].append(site)

    # Coils whose out() instructions run on every scan de-energize themselves; the
    # rest hold their last value on the scans nothing writes them, and their out()
    # is a latch with no matching reset.
    # An out() that a break_loop()/continue_loop() can skip proves nothing either.
    skippable = _loop_exit_skippable(program)
    provable_out_sites = {
        tag: [s for s in tag_sites if id(s.instruction) not in skippable]
        for tag, tag_sites in out_sites.items()
    }
    loop_conditions = _loop_run_conditions(program)
    self_clearing = _self_clearing_coils(
        provable_out_sites, reach_chains, return_rungs, domains, loop_conditions
    )

    latch_sites: dict[str, list[WriteSite]] = defaultdict(list)
    reset_sites: dict[str, list[WriteSite]] = defaultdict(list)

    for site in sites:
        if site.instruction_type in latch_types:
            latch_sites[site.target_name].append(site)
        elif site.instruction_type in reset_types:
            if site.instruction_type == _OUT_RESET and site.target_name not in self_clearing:
                continue
            reset_sites[site.target_name].append(site)

    # All tags that have at least one latch or reset
    all_tags = sorted(set(latch_sites) | set(reset_sites))

    findings: list[StuckBitFinding] = []

    for tag_name in all_tags:
        # Skip readonly tags — they're frozen constants, not stuck-bit candidates
        tag = written_tags[tag_name]
        if tag.readonly:
            continue
        # Skip a tag the outside writes (see tag_written_from_outside).  The field, the
        # HMI or the runtime handles the missing side.
        if tag_written_from_outside(tag):
            continue
        if tag_name in written_unclassified:
            continue

        latches = latch_sites.get(tag_name, [])
        resets = reset_sites.get(tag_name, [])

        # Filter to reachable sites
        reachable_latches = [s for s in latches if not _site_provably_unreachable(s, caller_map)]
        reachable_resets = [s for s in resets if not _site_provably_unreachable(s, caller_map)]

        if reachable_latches and not reachable_resets and tag_name not in cleared_by_pointer:
            held = [
                s
                for s in reachable_latches
                if s.instruction_type == _OUT_LATCH and s.target_name not in self_clearing
            ]
            hint = f"did you forget a reset({tag_name})?"
            if held:
                subs = ", ".join(sorted({s.subroutine or "Main" for s in held}))
                hint = (
                    f"an out() in {subs} holds its last value on the scans it does not "
                    f"run; reset({tag_name}) when it stops running?"
                )
                undeclared = _undeclared_domain_tags(
                    held, reach_chains, return_rungs, graph.tags, domains, loop_conditions
                )
                if undeclared:
                    names = ", ".join(undeclared)
                    hint += (
                        f" the out() rungs do cover every state; declare the domain of "
                        f"{names} (choices= or min=/max=) and this finding goes away."
                    )
            findings.append(
                StuckBitFinding(
                    code=COIL_STUCK_HIGH,
                    target_name=tag_name,
                    kind="high",
                    reachable_sites=tuple(reachable_latches),
                    missing_side="reset",
                    display=FindingDisplay(
                        code=COIL_STUCK_HIGH,
                        severity="warning",
                        frames=tuple(
                            site_frame(
                                s,
                                caret_label=(
                                    "held high when skipped" if s in held else "never reset"
                                ),
                            )
                            for s in reachable_latches
                        ),
                        hint=hint,
                    ),
                )
            )
        elif (
            reachable_resets
            and not reachable_latches
            and tag_name not in set_by_pointer
            # A fill() that clears a range of spares nothing sets is the usual clear-all.
            and not all(isinstance(s.instruction, FillInstruction) for s in reachable_resets)
        ):
            findings.append(
                StuckBitFinding(
                    code=COIL_STUCK_LOW,
                    target_name=tag_name,
                    kind="low",
                    reachable_sites=tuple(reachable_resets),
                    missing_side="latch",
                    display=FindingDisplay(
                        code=COIL_STUCK_LOW,
                        severity="warning",
                        frames=tuple(
                            site_frame(s, caret_label="never latched") for s in reachable_resets
                        ),
                        hint=f"did you forget a latch({tag_name})?",
                    ),
                )
            )

    return StuckBitReport(findings=tuple(findings))
