from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Literal


@dataclass(frozen=True)
class Transition:
    """A tag value change at a specific scan."""

    tag_name: str
    scan_id: int
    from_value: Any
    to_value: Any
    # Replayed rung-write identity within ``scan_id`` when compact capture is
    # unambiguous. ``None`` denotes boundary/projected evidence or a recorder
    # shape that cannot identify one retained rung write. Kept optional for
    # projected and legacy callers.
    occurrence_ordinal: int | None = None
    # In a why step, "rise" or "fall" for an edge contact, or "no rise" or "no fall" when
    # the contact is off.
    edge: str | None = None
    # False in a why answer from a tag dump, for a value that is not certain.  A clock, a scan
    # counter or a date is not in the dump, and to_value is None.  A tag that a rung may have
    # written because of one has its value in the dump.
    known: bool = True

    def to_dict(self) -> dict[str, Any]:
        result = {
            "tag": self.tag_name,
            "scan": self.scan_id,
            "from": self.from_value,
            "to": self.to_value,
        }
        if self.occurrence_ordinal is not None:
            result["occurrence"] = self.occurrence_ordinal
        if self.edge is not None:
            result["edge"] = self.edge
        if not self.known:
            result["known"] = False
        return result


@dataclass(frozen=True)
class EnablingCondition:
    """A contact that held the path open but didn't transition."""

    tag_name: str
    value: Any
    held_since_scan: int | None  # None if never changed in retained history

    def to_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag_name,
            "value": self.value,
            "held_since_scan": self.held_since_scan,
        }


RootKind = Literal["external", "never_written", "system", "unattributed"]


@dataclass(frozen=True)
class RootCause:
    """A terminal of the deep backward walk — the lever end of a chain.

    Produced when the walk (including held-enabler recursion) reaches a
    tag the program cannot explain further:

    - ``external`` — declared ``external=True`` (physical/operator input).
    - ``never_written`` — no rung writes it (initial value / patch only).
    - ``system`` — a ``sys.*`` runtime tag (clock, first-scan); a true
      support but not a field lever, so renderers demote it.
    - ``unattributed`` — transitioned with no attributable writer
      (e.g. a live patch on a program-written tag).

    ``held_since_scan`` is the scan of the root's last transition, or
    ``None`` when it never moved in retained history (held since cold —
    an *absence* cause).  ``via`` is the hop provenance from the effect
    back to this root.
    """

    tag_name: str
    value: Any
    kind: RootKind
    scan_id: int | None
    held_since_scan: int | None
    via: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag_name,
            "value": self.value,
            "kind": self.kind,
            "scan": self.scan_id,
            "held_since_scan": self.held_since_scan,
            "via": list(self.via),
        }

    def __str__(self) -> str:
        held = (
            "held since cold"
            if self.held_since_scan is None
            else f"last moved at scan {self.held_since_scan}"
        )
        return f"{self.tag_name} = {self.value!r}  [{self.kind}, {held}]"


class BlockerReason(Enum):
    """Why a projected path is unreachable."""

    NO_OBSERVED_TRANSITION = "NO_OBSERVED_TRANSITION"
    BLOCKED_UPSTREAM = "BLOCKED_UPSTREAM"
    STRUCTURAL_CONTRADICTION = "STRUCTURAL_CONTRADICTION"


@dataclass(frozen=True)
class BlockingMove:
    """A scalar move that could help satisfy a richer blocking relation."""

    tag: str
    value: Any
    source: str = "relation"

    def to_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag,
            "value": self.value,
            "source": self.source,
        }


@dataclass(frozen=True)
class BlockingRelation:
    """A false numeric relation that blocks a projected path."""

    lhs_tag: str
    lhs_value: Any
    operator: str
    rhs_repr: str
    rhs_value: Any
    candidate_moves: tuple[BlockingMove, ...] = ()
    tags: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "lhs_tag": self.lhs_tag,
            "lhs_value": self.lhs_value,
            "operator": self.operator,
            "rhs_repr": self.rhs_repr,
            "rhs_value": self.rhs_value,
            "candidate_moves": [m.to_dict() for m in self.candidate_moves],
            "tags": list(self.tags),
        }


@dataclass(frozen=True)
class BlockingCondition:
    """A contact that would need to transition but can't be reached.

    Populated when ``CausalChain.mode == 'unreachable'``.
    """

    rung_index: int
    blocked_tag: str
    needed_value: Any
    reason: BlockerReason
    sub_blockers: tuple[BlockingCondition, ...] = ()
    relation: BlockingRelation | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "rung_index": self.rung_index,
            "blocked_tag": self.blocked_tag,
            "needed_value": self.needed_value,
            "reason": self.reason.value,
        }
        if self.sub_blockers:
            d["sub_blockers"] = [b.to_dict() for b in self.sub_blockers]
        if self.relation is not None:
            d["relation"] = self.relation.to_dict()
        return d


@dataclass(frozen=True)
class ValueRead:
    """A tag that a rung read to work out the value it stored, in why mode.

    ``value`` is the value that the rung read.  For a timer or a counter that ran in a
    recorded scan, it is the count that the scan stored.  From a tag dump, it is the count in
    the dump.  ``value`` is ``None`` for the tag that the rung wrote.  *known* is False
    for a value that is not certain, as in :class:`Transition`.
    """

    tag_name: str
    value: Any
    known: bool = True

    def to_dict(self) -> dict[str, Any]:
        found = {"tag": self.tag_name, "value": self.value}
        return found if self.known else {**found, "known": False}


@dataclass(frozen=True)
class Setter:
    """A rung that can store a value in a tag, in why mode.  It may not have done so.

    ``needs`` holds its conditions as you write them in ``rung()``.  ``source`` is the tag
    that must hold the value, for a plain copy.
    """

    tag_name: str
    value: Any
    rung_index: int
    subroutine: str | None
    instruction: str
    needs: str
    source: str | None = None

    def is_off(self) -> bool:
        """Return whether this is an ``out()`` that stores False, so its rung must be off."""
        return self.instruction.startswith("out(") and not self.value

    def to_dict(self) -> dict[str, Any]:
        found = asdict(self)
        return {"tag": found.pop("tag_name"), **found}


EndKind = Literal[
    "power_on",
    "kept",
    "changing",
    "own_count",
    "loop",
    "earlier_counts",
    "outside",
    "not_in_dump",
    "before_history",
    "limit",
    "long_run",
    "no_scan",
]


@dataclass(frozen=True)
class TrailEnd:
    """Where a path of a why answer stops without an input.

    - ``power_on``: the tag has held its default since power-on.
    - ``kept``: no rung stores the tag now, and it keeps its value.
    - ``changing``: the next scan stores another value, which is ``value``.
    - ``own_count``: the tag is the count of a timer, a counter or a drum, and the tags do
      not show where it started.
    - ``loop``: rungs that read each other hold the tag, and nothing shows what started them.
    - ``earlier_counts``: earlier runs of the same rung counted too.
    - ``outside``: a patch or a force set a tag that rungs also write.
    - ``not_in_dump``: the tag is a clock, a scan counter or a date, or a rung that depends on
      one can be storing it.
    - ``before_history``: the tag has held the value since before the recorded scans.
    - ``limit``: the walk went no further back, to keep the answer quick.
    - ``long_run``: the run has too many scans to step again.
    - ``no_scan``: no scan can run here, as in STOP or when a function of the program raises.
    """

    tag_name: str
    value: Any
    kind: EndKind

    def to_dict(self) -> dict[str, Any]:
        return {"tag": self.tag_name, "value": self.value, "kind": self.kind}


StepKind = Literal[
    "attributed",
    "trigger_cleared",
    "latch_blocked",
    "reset_blocked",
    "waiting",
    "overwritten",
    "reset_active",
    "reset_inconsistent",
    "transient",
    "held",
]


@dataclass(frozen=True)
class ChainStep:
    """One causal link: a rung fired and wrote a tag.

    ``transition`` is the tag change produced by this rung.
    ``triggers`` are inputs that transitioned (what flipped the rung).
    ``enablers`` are inputs that held steady (required but didn't change).
    ``fidelity`` is ``"full"`` for recorded or state-backed projected
    attribution and ``"structural"`` for snapshot-only structural steps.
    ``"timeline"`` is retained for serialized compatibility with older
    timeline-only chains; current recorded walks reconstruct historical state
    instead of changing fidelity on a cache miss.
    ``kind`` is set for why mode to indicate step semantics:
    ``"attributed"`` (this rung stored the value), ``"trigger_cleared"``
    (the rung stored the value earlier and is off now), ``"reset_blocked"``
    (reset not firing),
    ``"latch_blocked"`` (the rung is off, and would change the value),
    ``"waiting"`` (the rung is on, and has not changed the value yet),
    ``"overwritten"`` (a later rung replaced what this rung stored),
    ``"reset_inconsistent"`` (reset should fire but latch still held),
    ``"transient"`` (the next scan makes the rung store another value).
    Recorded mode adds ``"held"``: a why-held step for a tag that never
    transitioned — the rung shown is why the tag *holds* its value, and
    ``enablers`` are its stable supports (the absence hop).
    ``uncertain`` is True in why mode for a rung whose write the scan discards,
    because a force holds the tag.  It is also True for a rung that is off, when its
    write through a pointer may aim at another tag.
    ``reads`` are the tags that the rung read to work out the value, in why mode.  They
    are the source of a copy, the operands of a calculation, or a timer's preset and
    accumulator.  Recorded mode puts them among ``triggers`` and ``enablers``.
    ``unconditional`` is True in why mode for a rung with no condition of its own.
    ``branch_path`` is the position of the writing branch in its rung, in why mode.
    """

    transition: Transition
    rung_index: int
    triggers: tuple[Transition, ...]
    enablers: tuple[EnablingCondition, ...]
    fidelity: Literal["full", "timeline", "structural"] = "full"
    kind: StepKind | None = None
    instruction: str | None = None
    subroutine: str | None = None
    caller_rung_index: int | None = None
    # Fidelity of the crossing-derived predecessor conclusion attached to this
    # causal step. ``None`` means the step came from ordinary SP-tree/timeline
    # attribution rather than a ReverseResult adapter.
    crossing_exact: bool | None = None
    uncertain: bool = False
    reads: tuple[ValueRead, ...] = ()
    unconditional: bool = False
    branch_path: tuple[int, ...] = ()

    def with_caller(
        self,
        caller_rung_index: int,
        enablers: tuple[EnablingCondition, ...] | None = None,
    ) -> ChainStep:
        """Return a copy carrying the call-site caller-gate lever.

        For a subroutine writer, the caller rung's gate enables the whole
        subtree; ``enablers`` (when given) folds the caller-gate contacts
        in alongside the writer's own enablers so ``cause()``/walk can
        reverse the caller to disable the subtree.
        """
        from dataclasses import replace

        if enablers is None:
            return replace(self, caller_rung_index=caller_rung_index)
        return replace(self, caller_rung_index=caller_rung_index, enablers=enablers)

    @property
    def proximate_causes(self) -> tuple[Transition, ...]:
        return self.triggers

    @property
    def enabling_conditions(self) -> tuple[EnablingCondition, ...]:
        return self.enablers

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "transition": self.transition.to_dict(),
            "rung_index": self.rung_index,
            "triggers": [t.to_dict() for t in self.triggers],
            "enablers": [e.to_dict() for e in self.enablers],
        }
        if self.fidelity != "full":
            d["fidelity"] = self.fidelity
        if self.kind is not None:
            d["kind"] = self.kind
        if self.instruction is not None:
            d["instruction"] = self.instruction
        if self.subroutine is not None:
            d["subroutine"] = self.subroutine
        if self.caller_rung_index is not None:
            d["caller_rung_index"] = self.caller_rung_index
        if self.crossing_exact is not None:
            d["crossing_exact"] = self.crossing_exact
        if self.uncertain:
            d["uncertain"] = True
        if self.reads:
            d["reads"] = [r.to_dict() for r in self.reads]
        if self.unconditional:
            d["unconditional"] = True
        if self.branch_path:
            d["branch"] = list(self.branch_path)
        return d


@dataclass
class CausalChain:
    """Result of causal chain analysis.

    ``effect`` is the transition being explained (or projected/shown unreachable).
    ``mode`` is ``'recorded'``, ``'projected'``, or ``'unreachable'``.
    ``steps`` are ordered from effect backward toward root causes.
    ``conjunctive_roots`` are root inputs that fired together (AND — joint causation).
    ``ambiguous_roots`` are root inputs we can't disambiguate (OR — genuine uncertainty).
    ``roots`` are the classified terminals of the deep walk (recorded mode) —
    every lever the chain bottoms out at, including held/never-moved causes
    the transition lists cannot represent.
    ``blockers`` are populated when ``mode == 'unreachable'`` — the contacts
    that would need to transition but can't be reached.
    ``confidence`` is 1.0 without ``ambiguous_roots``, and ``1 / len(ambiguous_roots)`` with
    them.  In why mode it is 1.0 when ``complete``, and at most 0.5 otherwise.
    ``forced`` (why mode) holds the forces on tags in the chain that the snapshot
    shows in effect; ``force_pending`` holds those no scan has applied yet.

    In why mode, ``conjunctive_roots`` are the inputs that the paths end at.
    ``unexplained`` holds the tags whose start the walk did not find, and
    ``ambiguous_roots`` the inputs that could have set them.  An input can be in both lists,
    when another value of it can have set the tag.  ``starters_known`` is False when the
    program does not name them all.  ``setters`` are the rungs that can store the value of an
    unexplained tag.  ``ends`` says where a path stops.  ``complete`` is True when every path
    ends at an input, a constant or a power-on value.
    ``outline`` holds the places in ``steps`` that lead from the tag to its inputs.  A long
    answer prints only those.
    """

    effect: Transition
    mode: Literal["recorded", "projected", "unreachable", "why"]
    steps: list[ChainStep] = field(default_factory=list)
    conjunctive_roots: list[Transition] = field(default_factory=list)
    ambiguous_roots: list[Transition] = field(default_factory=list)
    roots: list[RootCause] = field(default_factory=list)
    blockers: list[BlockingCondition] = field(default_factory=list)
    effects: list[Transition] = field(default_factory=list)
    choice_labels: dict[str, dict[Any, str]] = field(default_factory=dict)
    forced: dict[str, Any] = field(default_factory=dict)
    force_pending: dict[str, Any] = field(default_factory=dict)
    unexplained: list[Transition] = field(default_factory=list)
    setters: list[Setter] = field(default_factory=list)
    starters_known: bool = True
    ends: list[TrailEnd] = field(default_factory=list)
    outline: list[int] = field(default_factory=list)
    complete: bool = True

    @property
    def confidence(self) -> float:
        """Return 1.0 for an answer that is certain, and less for one that is not.

        The number of ``ambiguous_roots`` decides how much less.  A why answer is certain when
        it is ``complete``.
        """
        count = len(self.ambiguous_roots)
        if self.mode == "why":
            return 1.0 if self.complete else 1.0 / max(count, 2)
        return 1.0 / max(count, 1)

    @property
    def duration_scans(self) -> int:
        if not self.steps:
            return 0
        scan_ids = [s.transition.scan_id for s in self.steps]
        all_scans = scan_ids + [self.effect.scan_id]
        return max(all_scans) - min(all_scans)

    def tags(self) -> list[str]:
        """All unique tag names appearing in the chain."""
        seen: set[str] = set()
        result: list[str] = []

        def _add(name: str) -> None:
            if name not in seen:
                seen.add(name)
                result.append(name)

        _add(self.effect.tag_name)
        for step in self.steps:
            _add(step.transition.tag_name)
            for pc in step.triggers:
                _add(pc.tag_name)
            for ec in step.enablers:
                _add(ec.tag_name)
            for read in step.reads:
                _add(read.tag_name)
        for t in self.conjunctive_roots:
            _add(t.tag_name)
        for t in self.ambiguous_roots:
            _add(t.tag_name)
        for r in self.roots:
            _add(r.tag_name)
        return result

    def rungs(self) -> list[int]:
        """Unique rung indices in chain order."""
        seen: set[int] = set()
        result: list[int] = []
        for step in self.steps:
            if step.rung_index not in seen:
                seen.add(step.rung_index)
                result.append(step.rung_index)
        return result

    def to_dict(self) -> dict[str, Any]:
        """Rich serialization for UI / LLM consumption."""
        d: dict[str, Any] = {
            "effect": self.effect.to_dict(),
            "mode": self.mode,
            "steps": [s.to_dict() for s in self.steps],
            "conjunctive_roots": [t.to_dict() for t in self.conjunctive_roots],
            "ambiguous_roots": [t.to_dict() for t in self.ambiguous_roots],
            "confidence": self.confidence,
            "duration_scans": self.duration_scans,
        }
        if self.roots:
            d["roots"] = [r.to_dict() for r in self.roots]
        if self.blockers:
            d["blockers"] = [b.to_dict() for b in self.blockers]
        if self.effects:
            d["effects"] = [t.to_dict() for t in self.effects]
        if self.forced:
            d["forced"] = dict(self.forced)
        if self.force_pending:
            d["force_pending"] = dict(self.force_pending)
        if self.mode == "why":
            d["complete"] = self.complete
            d["unexplained"] = [t.to_dict() for t in self.unexplained]
            d["can_be_set_by"] = [each.to_dict() for each in self.setters]
            d["starters_known"] = self.starters_known
            d["ends"] = [end.to_dict() for end in self.ends]
        return d

    def to_config(self) -> dict[str, Any]:
        """Round-trippable compact serialization for DAP / presets."""
        steps: list[dict[str, Any]] = []
        for s in self.steps:
            entry: dict[str, Any] = {
                "tag": s.transition.tag_name,
                "scan": s.transition.scan_id,
                "rung": s.rung_index,
            }
            if s.fidelity != "full":
                entry["fidelity"] = s.fidelity
            steps.append(entry)
        return {
            "effect": self.effect.tag_name,
            "scan": self.effect.scan_id,
            "mode": self.mode,
            "steps": steps,
            "confidence": self.confidence,
        }

    def __str__(self) -> str:
        """Human-readable chain report."""
        if self.mode == "why":
            return self._str_why()

        e = self.effect
        lines: list[str] = []

        if self.mode == "unreachable":
            lines.append(f"{e.tag_name} -> {e.to_value!r}  [unreachable]")
            for b in self.blockers:
                lines.append(
                    f"  Rung {b.rung_index + 1} would clear, but {b.blocked_tag} is unreachable"
                )
                if b.relation is not None:
                    rel = b.relation
                    lines.append(
                        f"    relation: {rel.lhs_tag} {rel.operator} {rel.rhs_repr} "
                        f"({rel.lhs_value!r} vs {rel.rhs_value!r})"
                    )
                lines.append(f"    reason: {b.reason.value}")
            return "\n".join(lines)

        mode_label = self.mode
        if self.mode == "projected":
            lines.append(f"{e.tag_name} -> {e.to_value!r}  [{mode_label}]")
            for extra in self.effects:
                lines.append(f"{extra.tag_name} -> {extra.to_value!r}")
        else:
            lines.append(
                f"{e.tag_name} {e.from_value!r}->{e.to_value!r} at scan {e.scan_id}  [{mode_label}]"
            )

        for step in self.steps:
            t = step.transition
            if step.kind in ("held", "reset_blocked") and self.mode == "recorded":
                verb = "holds" if step.kind == "held" else "not countered while"
                lines.append(
                    f"  Rung {_recorded_rung_label(step)}: {t.tag_name} {verb} {t.to_value!r}"
                )
                for ec in step.enablers:
                    lines.append(f"    support:  {ec.tag_name} = {ec.value!r}")
                continue
            fidelity_note = ""
            if step.fidelity == "timeline":
                fidelity_note = "  (partial; re-run with scan_id for full fidelity)"
            elif step.fidelity == "structural":
                fidelity_note = "  (structural)"
            lines.append(
                f"  Rung {_recorded_rung_label(step)}: {t.tag_name} -> {t.to_value!r}{fidelity_note}"
            )
            for pc in step.triggers:
                if step.fidelity == "structural":
                    lines.append(f"    trigger:  {pc.tag_name} = {pc.to_value!r}")
                else:
                    lines.append(f"    trigger:  {pc.tag_name} {pc.from_value!r}->{pc.to_value!r}")
            if step.fidelity == "full":
                for ec in step.enablers:
                    lines.append(f"    enabler:  {ec.tag_name} = {ec.value!r}")

        if self.roots:
            lines.append("  roots:")
            for r in self.ranked_roots():
                lines.append(f"    {r}")

        return "\n".join(lines)

    _ROOT_KIND_RANK = {"external": 0, "never_written": 1, "unattributed": 2, "system": 3}

    def ranked_roots(self) -> list[RootCause]:
        """Roots ordered for presentation: field levers first, system tags last.

        Within a kind, causes held since cold (absences) outrank ones that
        moved — the never-moved input is the story an engineer needs first.
        """
        return sorted(
            self.roots,
            key=lambda r: (
                self._ROOT_KIND_RANK.get(r.kind, 9),
                r.held_since_scan is not None,
                r.tag_name,
            ),
        )

    def _str_why(self) -> str:
        """Print the inputs first, then where the trail stops, then the rungs."""
        e = self.effect
        cl = self.choice_labels or None
        lines = [
            f"{each.tag_name} = {_fmt_value(each.tag_name, each.to_value, cl)}"
            for each in self.effects or [e]
        ]
        lines[0] += "  [why]"
        for name, value in self.forced.items():
            if any(step.transition.tag_name == name for step in self.steps):
                lines.append(
                    f"  {name} is forced {_fmt_value(name, value, cl)}: the scan discards"
                    " every rung write to it"
                )
        for name, value in self.force_pending.items():
            lines.append(f"  {name} is forced {_fmt_value(name, value, cl)} from the next scan")

        def mark(tag_name: str) -> str:
            return " forced" if tag_name in self.forced else ""

        changing = [
            f"{end.tag_name} = {_fmt_value(end.tag_name, end.value, cl)}"
            for end in self.ends
            if end.kind == "changing"
        ]
        if changing:
            lines.append(f"  the next scan stores {', '.join(_first_few(changing))}")

        roots: dict[str, None] = {}
        outside = {end.tag_name for end in self.ends if end.kind == "outside"}
        for r in self.conjunctive_roots:
            when = mark(r.tag_name) if r.scan_id == e.scan_id else f" at scan {r.scan_id}"
            if r.tag_name in outside:
                when = f" set by a patch or a force at scan {r.scan_id}"
            roots[_fmt_contact(r.tag_name, r.to_value, cl) + when] = None
        named = {r.tag_name for r in self.conjunctive_roots}
        shown = set(named)
        for step in self.steps:
            if step.kind == "reset_blocked":
                for t in step.triggers:
                    if t.tag_name not in named and t.known:
                        text = _fmt_contact(t.tag_name, t.to_value, cl) + mark(t.tag_name)
                        roots[f"{text} blocks reset"] = None
                        shown.add(t.tag_name)
        if roots:
            lines.append(f"  roots: {', '.join(_first_few(list(roots)))}")
        unexplained = {t.tag_name for t in self.unexplained}
        short = (
            self.starters_known
            and not any(
                end.kind == "not_in_dump" and end.tag_name in unexplained for end in self.ends
            )
            and any(not r.tag_name.startswith(("sys.", "rtc.")) for r in self.ambiguous_roots)
            and len(self.ambiguous_roots) <= _MAX_STARTERS
        )
        if short:
            # The reader sees another value of such an input among the roots.
            names = [
                f"{r.tag_name} (as it was then)" if r.tag_name in shown else r.tag_name
                for r in self.ambiguous_roots
            ]
            lines.append(f"  could have {self._start_verb()}: {', '.join(names)}")
        lines += self._end_lines(bool(roots or self.ambiguous_roots))
        if self.unexplained and not short:
            lines += self._setter_lines()

        steps = self.steps
        if len(steps) > _LONG_REPORT:
            steps = [self.steps[at] for at in self.outline] or steps[:_LONG_REPORT]
        if steps and all(step.kind == "latch_blocked" for step in steps):
            rungs = _why_rung_labels(steps)
            lines.append(f"  no writer is firing now ({len(steps)} blocked): {rungs}")
            return "\n".join(lines)
        has_subs = any(s.subroutine is not None for s in steps)
        current_sub: str | None = ""  # sentinel: not None, not a real name
        for step in steps:
            if step.subroutine != current_sub:
                current_sub = step.subroutine
                if current_sub is not None:
                    lines.append(f"  --- {current_sub} ---")
                elif has_subs:
                    lines.append("  --- main ---")
            t = step.transition
            blocked = step.kind in _HOLDS_NOTHING
            because = _fmt_because(step, cl)
            when = "" if t.scan_id == e.scan_id else f" at scan {t.scan_id}"
            lines.append(
                f"{' *' if blocked else '  '}r{step.rung_index + 1}:"
                f" {step.instruction or 'write'}({t.tag_name}){when}"
                + (f", {_NOTES[step.kind]}" if step.kind in _NOTES else "")
                + (f" -- {because}" if because else "")
            )
        if len(steps) < len(self.steps):
            lines.append(f"  and {len(self.steps) - len(steps)} more rungs")
        return "\n".join(lines)

    def _start_verb(self) -> str:
        """Return what the other inputs could have done, as in "turned it on"."""
        if len(self.unexplained) > 2:
            return "started it"
        if len(self.unexplained) == 2:
            return "set " + " or ".join(t.tag_name for t in self.unexplained)
        name, value = self.unexplained[0].tag_name, self.unexplained[0].to_value
        name = "it" if name == self.effect.tag_name and not self.effects else name
        return (
            f"turned {name} {'on' if value else 'off'}"
            if isinstance(value, bool)
            else f"set {name}"
        )

    def _setter_lines(self) -> list[str]:
        """Name the rungs that can store the tags whose start the walk did not find."""
        cl = self.choice_labels or None
        can_set = {each.tag_name for each in self.setters}
        nobody = [t.tag_name for t in self.unexplained if t.tag_name not in can_set]
        # The steps already say why a rung is off, and which rungs always run.
        steps = {(s.transition.tag_name, s.subroutine, s.rung_index) for s in self.steps}
        setters = [
            each
            for each in self.setters
            if (each.needs and not each.is_off())
            or (each.tag_name, each.subroutine, each.rung_index) not in steps
        ]
        # Too many inputs to name, and the steps show only the ones that are off now.
        setters = setters or [each for each in self.setters if each.needs]
        targets = list(dict.fromkeys(each.tag_name for each in setters))
        lines: list[str] = []
        if targets:
            lines.append(f"  can be set by{self._which(targets)}:")
        for each in setters[:_MAX_STARTERS]:
            needs = [each.needs] if each.needs else []
            if each.source is not None:
                needs.append(f"{each.source} == {_fmt_value(each.tag_name, each.value, cl)}")
            where = "" if each.subroutine is None else f"{each.subroutine} "
            text = f"    {where}r{each.rung_index + 1}: {each.instruction}"
            verb = "off unless" if each.is_off() else "needs"
            lines.append(text + (f" -- {verb} {', '.join(needs)}" if needs else ""))
        if len(setters) > _MAX_STARTERS:
            lines.append(f"    and {len(setters) - _MAX_STARTERS} more rungs")
        if nobody:
            lines.append(f"  no rung stores this value{self._which(nobody)}")
        return lines

    def _which(self, names: list[str]) -> str:
        """Return the names in brackets, or nothing when they are only the asked tag."""
        if names == [self.effect.tag_name] and not self.effects:
            return ""
        return f" ({', '.join(_first_few(names))})"

    def _end_lines(self, has_inputs: bool) -> list[str]:
        """Return a line for each way in which the trail stops, when the reader needs it.

        A kept tag whose blocked rungs are in the steps needs none.  The report names a tag
        that the next scan changes above the inputs.
        """
        cl = self.choice_labels or None
        shown = {
            step.transition.tag_name
            for step in self.steps
            if step.transition.scan_id == self.effect.scan_id and step.kind != "reset_blocked"
        }
        names: dict[str, list[str]] = {}
        for end in self.ends:
            if end.kind not in ("kept", "power_on") or end.tag_name not in shown:
                label = _fmt_contact(end.tag_name, end.value, cl)
                names.setdefault(end.kind, []).append(
                    label if end.kind in ("before_history", "power_on") else end.tag_name
                )
        alone = names.get("kept") == [self.effect.tag_name] and not self.effects
        texts = {
            "kept": "no rung is storing it now, so it keeps its value"
            if alone
            else "no rung is storing this now, so it keeps its value: {}",
            "before_history": "unchanged since before the recorded scans: {}",
            "limit": "not followed further back: {}",
            "earlier_counts": "earlier counts are not shown: {}",
            "no_scan": "why() cannot step a scan here, so it shows no rungs",
        }
        lines = [
            "  " + text.format(", ".join(_first_few(names[kind])))
            for kind, text in texts.items()
            if kind in names
        ]
        if any(end.kind == "long_run" for end in self.ends):
            lines.append(f"  this run is long: cause({self.effect.tag_name}) looks back further")
        if not has_inputs and "power_on" in names:
            lines.append(f"  unchanged since power-on: {', '.join(_first_few(names['power_on']))}")
        elif not (has_inputs or lines or self.complete or "not_in_dump" in names):
            lines.append("  no input holds it: these rungs read back their own values")
        return lines


def _recorded_rung_label(step: ChainStep) -> str:
    """Render stable writer identity without exposing bracket offsets."""
    if step.subroutine in ("plant", "PILOT"):
        return f"{step.subroutine}:{step.rung_index}"
    if step.subroutine is not None:
        return f"{step.subroutine}:{step.rung_index + 1}"
    return str(step.rung_index + 1)


def _why_rung_labels(steps: list[ChainStep]) -> str:
    """Return the rungs of *steps*, as in ``r1, r4, Mixer r2, r3``."""
    by_subroutine: dict[str | None, dict[int, None]] = {None: {}}
    for step in steps:
        by_subroutine.setdefault(step.subroutine, {})[step.rung_index] = None
    return ", ".join(
        ("" if name is None else f"{name} ") + ", ".join(f"r{index + 1}" for index in sorted(rungs))
        for name, rungs in by_subroutine.items()
        if rungs
    )


def _fmt_value(
    tag_name: str,
    value: Any,
    choice_labels: dict[str, dict[Any, str]] | None = None,
) -> str:
    if choice_labels:
        tag_choices = choice_labels.get(tag_name)
        if tag_choices and value in tag_choices:
            return tag_choices[value]
    return repr(value)


def _fmt_contact(
    tag_name: str,
    value: Any,
    choice_labels: dict[str, dict[Any, str]] | None = None,
) -> str:
    if value is True:
        return tag_name
    if choice_labels:
        tag_choices = choice_labels.get(tag_name)
        if tag_choices and value in tag_choices:
            return f"{tag_name}({tag_choices[value]})"
    return f"{tag_name}({value!r})"


def _fmt_read(
    read: Transition | ValueRead,
    value: Any,
    choice_labels: dict[str, dict[Any, str]] | None,
    edge: str | None = None,
) -> str:
    """Return a tag that a why step read, with a note when a clock makes its value uncertain."""
    name = read.tag_name
    if edge is not None:
        label = f"{edge}({name})"
    else:
        label = name if value is None else _fmt_contact(name, value, choice_labels)
    if read.known:
        return label
    return f"{label} ({'not in the dump' if value is None else 'may have been different'})"


def _fmt_contacts(
    step: ChainStep,
    choice_labels: dict[str, dict[Any, str]] | None = None,
) -> str:
    parts: list[str] = []
    for t in step.triggers:
        blocked = step.kind in ("reset_blocked", "latch_blocked")
        edge = t.edge.removeprefix("no ") if t.edge is not None and blocked else t.edge
        label = _fmt_read(t, t.to_value, choice_labels, edge)
        parts.append(f"blocked {label}" if blocked else label)
    return ", ".join(dict.fromkeys(parts))


#: The rungs of these steps did not store the value.  A why report marks them with an asterisk.
_HOLDS_NOTHING = (
    "latch_blocked",
    "reset_blocked",
    "reset_inconsistent",
    "waiting",
    "overwritten",
)

#: What a why report says after a step of these kinds.
_NOTES = {"trigger_cleared": "off now", "waiting": "waiting", "overwritten": "overwritten"}

#: A why report prints at most this many names in one list.
_MAX_NAMES = 8

#: A why report names at most this many inputs that could have started something.  With more,
#: it names as many of the rungs that can store the value.
_MAX_STARTERS = 4

#: A why report with more steps than this prints only the ones that lead to an input.
_LONG_REPORT = 12


def _first_few(names: list[str]) -> list[str]:
    more = len(names) - _MAX_NAMES
    return names if more <= 0 else [*names[:_MAX_NAMES], f"and {more} more"]


def _fmt_because(
    step: ChainStep,
    choice_labels: dict[str, dict[Any, str]] | None = None,
) -> str:
    """Return the contacts of a why step, then the tags that its rung read for the value."""
    parts = [contacts] if (contacts := _fmt_contacts(step, choice_labels)) else []
    reads = [
        f"{read.tag_name} before the write"
        if read.tag_name == step.transition.tag_name
        else _fmt_read(read, read.value, choice_labels)
        for read in step.reads
    ]
    reads = [text for text in reads if text not in parts[0].split(", ")] if parts else reads
    if reads:
        parts.append("reads " + ", ".join(_first_few(reads)))
    if step.unconditional and not parts:
        parts.append("no condition")
    return ", ".join(parts)
