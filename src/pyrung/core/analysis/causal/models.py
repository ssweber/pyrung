from __future__ import annotations

from dataclasses import dataclass, field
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

    def to_dict(self) -> dict[str, Any]:
        result = {
            "tag": self.tag_name,
            "scan": self.scan_id,
            "from": self.from_value,
            "to": self.to_value,
        }
        if self.occurrence_ordinal is not None:
            result["occurrence"] = self.occurrence_ordinal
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
    """A tag that a rung read to store its value, in why mode.

    ``value`` is the value that the rung read.  With no scan history it is the tag's present
    value, and ``uncertain`` is True when the tag may have changed since the write.
    ``value`` is ``None`` for the tag that the rung wrote, and for a system tag that no
    recorded scan shows.
    """

    tag_name: str
    value: Any
    uncertain: bool = False

    def to_dict(self) -> dict[str, Any]:
        result = {"tag": self.tag_name, "value": self.value}
        if self.uncertain:
            result["uncertain"] = True
        return result


StepKind = Literal[
    "attributed",
    "trigger_cleared",
    "latch_blocked",
    "reset_blocked",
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
    (the rung is off now and stored the value earlier, or may have when the
    step is ``uncertain``), ``"reset_blocked"`` (reset not firing),
    ``"latch_blocked"`` (the rung is off, and would change the value),
    ``"reset_inconsistent"`` (reset should fire but latch still held),
    ``"transient"`` (rung would write different value than snapshot).
    Recorded mode adds ``"held"``: a why-held step for a tag that never
    transitioned — the rung shown is why the tag *holds* its value, and
    ``enablers`` are its stable supports (the absence hop).
    ``uncertain`` is True in why mode when nothing proves that the rung stored the
    value.  That happens without scan history, and for a tag that a force holds.
    The why report marks the step with ``?``.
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
    ``confidence`` is 1.0 when unambiguous; ``1 / len(ambiguous_roots)`` otherwise.
    ``forced`` (why mode) holds the forces on tags in the chain that the snapshot
    shows in effect; ``force_pending`` holds those no scan has applied yet.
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

    @property
    def confidence(self) -> float:
        """Return ``1 / len(ambiguous_roots)``, or 1.0 when there are no ambiguous roots.

        In why mode ``ambiguous_roots`` holds the roots that nothing proves.  They have two
        kinds:

        - The triggers of a rung that can have set the tag and is off now.  A trigger shared
          by two such rungs counts twice.
        - The other roots that the walk reached only through an uncertain step or source.
          Each tag counts once, and a tag that a certain path also reached does not count.

        A why answer with an uncertain step or source never has a confidence above 0.5.
        """
        count = len(self.ambiguous_roots)
        if count > 1:
            return 1.0 / count
        unsure = count == 1 or any(
            step.uncertain or any(read.uncertain for read in step.reads) for step in self.steps
        )
        return 0.5 if self.mode == "why" and unsure else 1.0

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
        """Why-mode rendering: roots first, then compact path."""
        e = self.effect
        cl = self.choice_labels or None
        lines: list[str] = []

        lines.append(f"{e.tag_name} = {_fmt_value(e.tag_name, e.to_value, cl)}  [why]")
        if self.effects:
            for extra in self.effects[1:]:
                lines.append(f"{extra.tag_name} = {_fmt_value(extra.tag_name, extra.to_value, cl)}")

        seen_roots: set[str] = set()
        root_parts: list[str] = []
        contacts = {t.tag_name for step in self.steps for t in step.triggers}
        sources = {r.tag_name for step in self.steps for r in step.reads} - contacts
        source_parts: list[tuple[str, Any]] = []

        def add_root(tag_name: str, value: Any, part: str) -> None:
            seen_roots.add(tag_name)
            if tag_name in sources:
                source_parts.append((part, value))
            else:
                root_parts.append(part)

        def forced_mark(tag_name: str) -> str:
            return " forced" if tag_name in self.forced else ""

        for r in self.conjunctive_roots:
            # A tag that has changed since a rung read it can be a root with each value.
            mark = forced_mark(r.tag_name) if r.scan_id == e.scan_id else f" at scan {r.scan_id}"
            add_root(r.tag_name, r.to_value, _fmt_contact(r.tag_name, r.to_value, cl) + mark)
        for r in self.ambiguous_roots:
            if r.tag_name not in seen_roots:
                add_root(
                    r.tag_name,
                    r.to_value,
                    _fmt_contact(r.tag_name, r.to_value, cl) + "?" + forced_mark(r.tag_name),
                )
        for step in self.steps:
            if step.kind == "reset_blocked":
                for t in step.triggers:
                    if t.tag_name not in seen_roots:
                        seen_roots.add(t.tag_name)
                        root_parts.append(
                            _fmt_contact(t.tag_name, t.to_value, cl)
                            + forced_mark(t.tag_name)
                            + " blocks reset"
                        )

        for name, value in self.forced.items():
            if name not in seen_roots or any(s.transition.tag_name == name for s in self.steps):
                lines.append(
                    f"  {name} is forced {_fmt_value(name, value, cl)}: the scan discards"
                    " every rung write to it"
                )
        for name, value in self.force_pending.items():
            lines.append(f"  {name} is forced {_fmt_value(name, value, cl)} from the next scan")

        root_parts += _shorten(source_parts)
        if root_parts:
            lines.append(f"  roots: {', '.join(root_parts)}")

        abnormal = {
            "trigger_cleared",
            "latch_blocked",
            "reset_blocked",
            "reset_inconsistent",
            "transient",
        }

        def is_abnormal(step: ChainStep) -> bool:
            # A step on a forced tag is not abnormal.  Its rung is not blocked, and the
            # force discards the rung's write.
            if step.kind not in abnormal or step.transition.tag_name in self.forced:
                return False
            if step.kind == "trigger_cleared" and not step.uncertain:
                # The history shows that this rung stored the value.
                return False
            return step.kind != "transient" or not any(
                t.tag_name in self.forced for t in step.triggers
            )

        all_blocked = self.steps and all(is_abnormal(s) for s in self.steps)
        if all_blocked and not any(s.reads for s in self.steps):
            rungs = _why_rung_labels(self.steps)
            lines.append(f"  no writer is firing now ({len(self.steps)} blocked): {rungs}")
            return "\n".join(lines)

        has_abnormal = any(is_abnormal(s) for s in self.steps)
        if has_abnormal:
            lines.append("  (* = blocked, would need different value)")

        off_rungs = _off_rungs(self.steps)
        on_one_line = {id(step) for group in off_rungs.values() for step in group}
        has_subs = any(s.subroutine is not None for s in self.steps)
        current_sub: str | None = ""  # sentinel: not None, not a real name
        for step in self.steps:
            if id(step) in on_one_line:
                continue
            if step.subroutine != current_sub:
                current_sub = step.subroutine
                if current_sub is not None:
                    lines.append(f"  --- {current_sub} ---")
                elif has_subs:
                    lines.append("  --- main ---")
            t = step.transition
            instr = step.instruction or "write"
            prefix = " *" if is_abnormal(step) else "  "
            because = _fmt_because(step, cl)
            suffix = f" -- {because}" if because else ""
            maybe = "?" if step.uncertain else ""
            when = "" if t.scan_id == e.scan_id else f" at scan {t.scan_id}"
            if step.kind == "trigger_cleared" and not step.uncertain:
                when += ", off now"
            lines.append(
                f"{prefix}r{step.rung_index + 1}: {instr}({t.tag_name}){maybe}{when}{suffix}"
            )

        if off_rungs:
            lines.append("  rungs that are off now and also write a tag above:")
        for tag_name, group in off_rungs.items():
            lines.append(f" *{tag_name}: {_why_rung_labels(group)}")

        return "\n".join(lines)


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


def _fmt_contacts(
    step: ChainStep,
    choice_labels: dict[str, dict[Any, str]] | None = None,
) -> str:
    parts: list[str] = []
    kind = step.kind
    for t in step.triggers:
        label = _fmt_contact(t.tag_name, t.to_value, choice_labels)
        if kind == "trigger_cleared" and step.uncertain:
            label = f"held {label}"
        elif kind in ("reset_blocked", "latch_blocked"):
            label = f"blocked {label}"
        parts.append(label)
    return ", ".join(dict.fromkeys(parts))


#: A why report prints at most this many sources in one list.
_MAX_SOURCES = 8

#: A why report with more steps than this gives the rungs that are off one line per tag.
_LONG_REPORT = 20


def _off_rungs(steps: list[ChainStep]) -> dict[str, list[ChainStep]]:
    """Return the steps that a long why report shows on one line, by the tag that they write.

    These rungs are off now and store a constant or a bit.  A rung that is known to have
    stored the value keeps its own line.
    """
    if len(steps) <= _LONG_REPORT:
        return {}
    off: dict[str, list[ChainStep]] = {}
    for step in steps:
        known = step.kind == "trigger_cleared" and not step.uncertain
        if step.kind in ("trigger_cleared", "latch_blocked") and not (known or step.reads):
            off.setdefault(step.transition.tag_name, []).append(step)
    return {tag_name: group for tag_name, group in off.items() if len(group) > 1}


def _shorten(parts: list[tuple[str, Any]]) -> list[str]:
    """Return the text of each source, or of the first few when there are many.

    *parts* pairs each text with the source's value.  A long list shows the sources that are
    not zero, as ``cause()`` does, and counts the rest.
    """
    if len(parts) <= _MAX_SOURCES:
        return [text for text, _value in parts]
    nonzero = [text for text, value in parts if value]
    if not nonzero:
        shown = [text for text, _value in parts[:_MAX_SOURCES]]
        return [*shown, f"and {len(parts) - len(shown)} more"]
    shown = nonzero[:_MAX_SOURCES]
    rest = len(parts) - len(shown)
    return [*shown, f"and {rest} more" if len(nonzero) > len(shown) else f"and {rest} that are 0"]


def _fmt_because(
    step: ChainStep,
    choice_labels: dict[str, dict[Any, str]] | None = None,
) -> str:
    """Return the contacts of a why step, then the tags that its rung read for the value."""
    parts = [contacts] if (contacts := _fmt_contacts(step, choice_labels)) else []
    reads: list[tuple[str, Any]] = []
    for read in step.reads:
        if read.tag_name == step.transition.tag_name:
            text = f"{read.tag_name} before the write"
        elif read.value is None:
            text = f"{read.tag_name}(unknown)"
        else:
            text = _fmt_contact(read.tag_name, read.value, choice_labels)
        reads.append((text + ("?" if read.uncertain else ""), read.value))
    if reads:
        parts.append("reads " + ", ".join(_shorten(reads)))
    if step.unconditional and not parts:
        parts.append("no condition")
    return ", ".join(parts)


# ---------------------------------------------------------------------------
# SP tree leaf collection (for projected walks)
# ---------------------------------------------------------------------------
