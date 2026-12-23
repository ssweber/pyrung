from __future__ import annotations

from collections.abc import Mapping, Sequence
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
    # True in a why step for a readonly tag, which a contact compares with another tag.
    constant: bool = False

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
        if self.constant:
            result["constant"] = True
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

    rung_index: int
    subroutine: str | None
    instruction: str
    needs: str
    source: str | None = None


@dataclass(frozen=True)
class Held:
    """A value that no rung stores now, or that only rungs that hold each other store.

    ``inputs`` maps each input that can have set it to the rungs that read the input.
    ``inputs_known`` is False when the program does not name them all, as with a pointer.
    ``setters`` are the rungs that can store the value.
    """

    tag_name: str
    value: Any
    inputs: dict[str, tuple[str, ...]]
    inputs_known: bool
    setters: tuple[Setter, ...]

    def is_short(self) -> bool:
        """Return whether the report names the inputs.  Otherwise it names the rungs."""
        readers = {rung for rungs in self.inputs.values() for rung in rungs}
        most = _MAX_NAMES if len(readers) == 1 else _MAX_STARTERS
        return self.inputs_known and 0 < len(self.inputs) <= most

    def rungs(self) -> set[str]:
        """Return the rungs that the report names for this value."""
        if self.is_short():
            return {rung for rungs in self.inputs.values() for rung in rungs}
        return {rung_label(each.rung_index, each.subroutine) for each in self.setters}

    def to_dict(self) -> dict[str, Any]:
        found = asdict(self)
        return {"tag": found.pop("tag_name"), **found}


@dataclass(frozen=True)
class Folded:
    """Rungs that write a tag and are off, which a why answer only counts.

    ``waits`` rungs need another value of the tag itself.  ``same`` rungs would store the
    value that the tag has.
    """

    tag_name: str
    kind: Literal["waits", "same"]
    rungs: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"tag": self.tag_name, "kind": self.kind, "rungs": list(self.rungs)}


@dataclass(frozen=True)
class TrailEnd:
    """Where a path of a why answer stops without an input.

    - ``kept``: no rung stores the tag now, and it keeps its value.
    - ``default``: the same, for a tag that is at its default.
    - ``loop``: rungs that read each other hold the tag.
    - ``earlier_scan``: a rung read a value that an earlier scan stored.
    - ``earlier_counts``: earlier scans counted or added up a part of the value.
    - ``changing``: one scan that starts from the dump stores ``value`` instead.
    - ``not_in_dump``: the tag is a clock, a scan counter or a date, or a rung that depends on
      one can be storing it.
    - ``no_scan``: no scan can run here, as when a function of the program raises.
    """

    tag_name: str
    value: Any
    kind: Literal[
        "kept",
        "default",
        "loop",
        "earlier_scan",
        "earlier_counts",
        "changing",
        "not_in_dump",
        "no_scan",
    ]

    def to_dict(self) -> dict[str, Any]:
        return {"tag": self.tag_name, "value": self.value, "kind": self.kind}


StepKind = Literal[
    "attributed",
    "latch_blocked",
    "reset_blocked",
    "reset_active",
    "waiting",
    "overwritten",
    "maybe",
    "transient",
    "elsewhere",
    "off_elsewhere",
    "not_reached",
    "present",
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
    ``"attributed"`` (this rung stored the value), ``"reset_active"`` (the same, by a
    reset), ``"latch_blocked"`` and ``"reset_blocked"`` (the rung is off, and would change
    the value), ``"waiting"`` (the rung is on, and has not changed the value yet),
    ``"overwritten"`` (a later rung replaced what this rung stored), ``"maybe"`` (a dump
    does not show whether the rung is on), ``"transient"`` (the trial scan of a dump stored
    another value than the dump holds), ``"elsewhere"`` and ``"off_elsewhere"`` (the rung is on
    or off, and its pointer aims at another tag), ``"not_reached"`` (the scan ended or returned
    before the rung), ``"present"`` (no scan can run, so the step shows the contacts as the
    present tags have them).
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

    In why mode, ``conjunctive_roots`` are the inputs that the paths end at, and ``resets``
    the inputs that only keep a reset off.  ``held`` has each value that no rung stores now,
    or that a loop of rungs holds, with the inputs and rungs that can have set it.
    ``ambiguous_roots`` are the inputs of ``held``.  An input can be in both lists, when
    another value of it can have set the tag.  ``folded`` counts the rungs that are off and do
    not matter now.  ``ends`` says where a path stops.  ``complete`` is True when every path
    ends at an input or a constant.  ``stopped`` is True when the PLC is in STOP.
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
    resets: list[Transition] = field(default_factory=list)
    held: list[Held] = field(default_factory=list)
    folded: list[Folded] = field(default_factory=list)
    ends: list[TrailEnd] = field(default_factory=list)
    complete: bool = True
    stopped: bool = False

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
            d["resets"] = [t.to_dict() for t in self.resets]
            d["held"] = [each.to_dict() for each in self.held]
            d["folded"] = [each.to_dict() for each in self.folded]
            d["stopped"] = self.stopped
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
        lines, held, steps = self._head_lines(), self.held, self.steps[:_LONG_REPORT]
        first = len(lines)
        lines += [self._could_line(each) for each in held if each.is_short()]
        lines += [line for line, _names in self._end_lines(self.ends)]
        lines += [line for each in held if not each.is_short() for line in self._setter_lines(each)]
        has_subs = any(step.subroutine is not None for step in steps)
        current_sub: str | None = ""  # sentinel: not None, not a real name
        for step in steps:
            if step.subroutine != current_sub:
                current_sub = step.subroutine
                if has_subs:
                    lines.append(f"  --- {current_sub or 'main'} ---")
            lines.append(self._step_line(step, f"r{step.rung_index + 1}"))
        shown = {_label(step) for step in steps}
        rest = [each for each in dict.fromkeys(map(_label, self.steps)) if each not in shown]
        if rest:
            lines.append(f"  and {_rungs(len(rest))}: {_first_few(rest)}")
        lines += [_folded_line(each) for each in self.folded]
        if len(lines) > _LONG_ANSWER:
            lines[first:] = self._most_important_lines(_LONG_ANSWER - first)
        return "\n".join(lines)

    def _head_lines(self) -> list[str]:
        """Return the value of each asked tag, the forces and the inputs."""
        cl = self.choice_labels or None
        lines = [
            f"{each.tag_name} = {_fmt_value(each.tag_name, each.to_value, cl)}"
            for each in self.effects or [self.effect]
        ]
        lines[0] += "  [why]" + ("  (the PLC is in STOP)" if self.stopped else "")
        if self._has_no_scan():
            lines.append(
                "  why() cannot run a scan here, so it reads the rungs with the present values"
            )
        for name, value in self.forced.items():
            if any(step.transition.tag_name == name for step in self.steps):
                lines.append(
                    f"  {name} is forced {_fmt_value(name, value, cl)}: the scan discards"
                    " every rung write to it"
                )
        for name, value in self.force_pending.items():
            lines.append(f"  {name} is forced {_fmt_value(name, value, cl)} from the next scan")
        if changing := [end for end in self.ends if end.kind == "changing"]:
            stores = [f"{x.tag_name} = {_fmt_value(x.tag_name, x.value, cl)}" for x in changing]
            lines.append(
                f"  these values do not last: one scan from them stores {_first_few(stores)}"
            )
        roots = {
            _fmt_contact(r.tag_name, r.to_value, cl)
            + (" forced" if r.tag_name in self.forced else "")
            + note: None
            for found, note in ((self.conjunctive_roots, ""), (self.resets, " blocks reset"))
            for r in found
        }
        if roots:
            lines.append(f"  roots: {_first_few(list(roots))}")
        return lines

    def _most_important_lines(self, room: int) -> list[str]:
        """Return the lines of a long answer that fit in *room*, with a count of the others.

        What the answer says about an asked tag comes first.
        """
        asked = {each.tag_name for each in self.effects or [self.effect]}
        # Lines that belong together, the tags that they are about and the rungs that they name.
        blocks: list[tuple[list[str], Sequence[str], Sequence[str]]] = []
        for first in (True, False):
            held = [each for each in self.held if (each.tag_name in asked) == first]
            blocks += [([self._could_line(h)], [h.tag_name], ()) for h in held if h.is_short()]
            ends = [end for end in self.ends if (end.tag_name in asked) == first]
            blocks += [([line], names, ()) for line, names in self._end_lines(ends)]
            setters = [
                (self._setter_lines(h), [h.tag_name], [_label(each) for each in h.setters])
                for h in held
                if not h.is_short()
            ]
            steps = [
                ([self._step_line(step, _label(step))], [step.transition.tag_name], [_label(step)])
                for step in self.steps
                if (step.transition.tag_name in asked) == first
            ]
            blocks += [*setters, *steps] if first else [*steps, *setters]
            folded = [each for each in self.folded if (each.tag_name in asked) == first]
            blocks += [([_folded_line(f)], [f.tag_name], f.rungs) for f in folded]
        lines: list[str] = []
        cut = []
        shown: set[tuple[str, str]] = set()
        for block in blocks:
            if len(lines) + len(block[0]) < room:
                lines += block[0]
                shown.update((block[1][0], rung) for rung in block[2])
            else:
                cut.append(block)
        tags = list(dict.fromkeys(name for _, names, _ in cut for name in names))
        count = len({r for _, names, rungs in cut for r in rungs if (names[0], r) not in shown})
        rest = f"  and {_rungs(count) if count else 'more'} about {_first_few(tags)}"
        return [*lines, rest] if cut else lines

    def _has_no_scan(self) -> bool:
        return any(end.kind == "no_scan" for end in self.ends)

    def _could_line(self, held: Held) -> str:
        return f"  could have {self._verb(held)}: {_with_rungs(held.inputs)}"

    def _end_lines(self, ends: Sequence[TrailEnd]) -> list[tuple[str, list[str]]]:
        """Return a line for each way in which *ends* stop, with the tags that it names."""
        lines = []
        for kind, (alone, others) in _END_LINES.items():
            found = [end for end in ends if end.kind == kind]
            tags = [end.tag_name for end in found]
            names = [_fmt_contact(x.tag_name, x.value, self.choice_labels) for x in found]
            is_asked = tags == [self.effect.tag_name] and not self.effects
            if is_asked and found[0].value == self.effect.to_value:
                lines.append((f"  {alone}", tags))
            elif found:
                lines.append((f"  {others}: {_first_few(names)}", tags))
        return lines

    def _step_line(self, step: ChainStep, label: str) -> str:
        name = step.transition.tag_name
        note = _NOTES.get(step.kind or "", "")
        if step.uncertain and name not in self.forced:
            note += ", may store elsewhere"
        missing = "not known" if self._has_no_scan() else "not in the dump"
        because = _fmt_because(step, self.choice_labels, missing)
        return (
            f"{' *' if step.kind in _HOLDS_NOTHING else '  '}{label}:"
            f" {step.instruction or 'write'}({name}){note}" + (f" -- {because}" if because else "")
        )

    def _verb(self, held: Held) -> str:
        """Return what the inputs could have done, as in "turned it on"."""
        name, value = held.tag_name, held.value
        name = "it" if name == self.effect.tag_name and not self.effects else name
        if isinstance(value, bool):
            return f"turned {name} {'on' if value else 'off'}"
        if TrailEnd(held.tag_name, value, "earlier_scan") in self.ends:
            name = f"{name} to {_fmt_value(held.tag_name, value, self.choice_labels)}"
        return f"set {name}"

    def _setter_lines(self, held: Held) -> list[str]:
        """Name the rungs that can store a value, and what each of them needs."""
        alone = held.tag_name == self.effect.tag_name and not self.effects
        label = _fmt_contact(held.tag_name, held.value, self.choice_labels)
        which = "" if alone else f"{held.tag_name} "
        if TrailEnd(held.tag_name, held.value, "earlier_scan") in self.ends:
            alone, which = False, f"{label} "
        if not held.setters:
            return [f"  no rung stores {'this value' if alone else label}"]
        loop = TrailEnd(held.tag_name, held.value, "loop") in self.ends
        if loop and held.inputs_known and not held.inputs:
            which = "it" if alone else held.tag_name
            return [f"  no input holds {which}: these rungs read back their own values"]
        lines = [f"  {which}can be set by:"]
        for each in held.setters[:_MAX_STARTERS]:
            needs = [each.needs] if each.needs else []
            if each.source is not None:
                value = _fmt_value(held.tag_name, held.value, self.choice_labels)
                needs.append(f"{each.source} == {value}")
            # An out() stores False when its rung is off.
            is_off = each.instruction.startswith("out(") and not held.value
            verb = "off unless" if is_off else "needs"
            lines.append(
                f"    {rung_label(each.rung_index, each.subroutine)}: {each.instruction}"
                + (f" -- {verb} {', '.join(needs)}" if needs else "")
            )
        if len(held.setters) > _MAX_STARTERS:
            lines.append(f"    and {_rungs(len(held.setters) - _MAX_STARTERS)}")
        return lines


def _label(rung: ChainStep | Setter) -> str:
    return rung_label(rung.rung_index, rung.subroutine)


def _folded_line(folded: Folded) -> str:
    does = "would store the same value in"
    if folded.kind == "waits":
        does = f"wait{'s' if len(folded.rungs) == 1 else ''} for another value of"
    rungs = _first_few(folded.rungs)
    return f"  {_rungs(len(folded.rungs))} {does} {folded.tag_name}: {rungs}"


def rung_label(rung_index: int, subroutine: str | None) -> str:
    """Return a rung as a why report names it, as in ``r1`` or ``Mixer r2``."""
    return f"r{rung_index + 1}" if subroutine is None else f"{subroutine} r{rung_index + 1}"


def _rungs(count: int) -> str:
    return f"{count} more rung{'' if count == 1 else 's'}"


def _with_rungs(inputs: Mapping[str, tuple[str, ...]]) -> str:
    """Return inputs with the rungs that read them, as in ``Stop, OL (r1), Go2 (r3)``."""
    by_rungs: dict[tuple[str, ...], list[str]] = {}
    for name, rungs in inputs.items():
        by_rungs.setdefault(rungs, []).append(name)
    return ", ".join(f"{', '.join(names)} ({', '.join(r)})" for r, names in by_rungs.items())


def _recorded_rung_label(step: ChainStep) -> str:
    """Render stable writer identity without exposing bracket offsets."""
    if step.subroutine in ("plant", "PILOT"):
        return f"{step.subroutine}:{step.rung_index}"
    if step.subroutine is not None:
        return f"{step.subroutine}:{step.rung_index + 1}"
    return str(step.rung_index + 1)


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
    missing: str = "not in the dump",
) -> str:
    """Return a tag that a why step read, with a note when a clock makes its value uncertain."""
    name = read.tag_name
    if edge is not None:
        label = f"{edge}({name})"
    else:
        label = name if value is None else _fmt_contact(name, value, choice_labels)
    if read.known:
        return label
    return f"{label} ({missing if value is None else 'may have been different'})"


#: The rungs of these steps did not store the value.  A why report marks them with an asterisk.
_HOLDS_NOTHING = ("latch_blocked", "reset_blocked", "overwritten", "off_elsewhere", "not_reached")

#: What a why report says after a step of these kinds.
_NOTES = {
    "waiting": ", waiting",
    "overwritten": ", overwritten",
    "maybe": ", may be on",
    "elsewhere": ", stores elsewhere",
    "off_elsewhere": ", would store elsewhere",
    "not_reached": ", not reached",
}

#: What a why report says where the trail stops, for the asked tag alone and for others.
_END_LINES = {
    "kept": (
        "no rung is storing it now, so it keeps its value",
        "no rung is storing this now, so it keeps its value",
    ),
    "default": (
        "no rung is storing it now, and it is at its default",
        "no rung is storing this now, and it is at its default",
    ),
    "earlier_scan": ("a rung read what an earlier scan stored",) * 2,
    "earlier_counts": ("earlier counts are not shown",) * 2,
}

#: A why report prints at most this many names in one list.
_MAX_NAMES = 8

#: A why report names at most this many inputs that can have set a value, unless one rung
#: reads them all.  With more, it names as many of the rungs that can store the value.
_MAX_STARTERS = 4

#: A why report prints at most this many steps, and gives the rung numbers of the others.
_LONG_REPORT = 12

#: A why report with more lines than this keeps the lines about the asked tags, and as many
#: others as fit.
_LONG_ANSWER = 15


def _first_few(names: Sequence[str]) -> str:
    more = len(names) - _MAX_NAMES
    return ", ".join(names if more <= 0 else [*names[:_MAX_NAMES], f"and {more} more"])


def _fmt_because(
    step: ChainStep,
    choice_labels: dict[str, dict[Any, str]] | None = None,
    missing: str = "not in the dump",
) -> str:
    """Return the contacts of a why step, then the tags that its rung read for the value."""
    contacts: dict[str, None] = {}
    for t in step.triggers:
        blocked = step.kind in ("reset_blocked", "latch_blocked", "off_elsewhere")
        edge = t.edge.removeprefix("no ") if t.edge is not None and blocked else t.edge
        label = _fmt_read(t, t.to_value, choice_labels, edge, missing)
        contacts[f"blocked {label}" if blocked and not t.constant else label] = None
    reads = [
        f"{read.tag_name} before the write"
        if read.tag_name == step.transition.tag_name
        else _fmt_read(read, read.value, choice_labels)
        for read in step.reads
    ]
    reads = [text for text in reads if text not in contacts]
    parts = [*contacts, *([f"reads {_first_few(reads)}"] if reads else [])]
    if step.kind == "not_reached":
        return ""
    return ", ".join(parts) or ("no condition" if step.unconditional else "")
