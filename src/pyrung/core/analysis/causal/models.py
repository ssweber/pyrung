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

    def to_dict(self) -> dict[str, Any]:
        return {
            "tag": self.tag_name,
            "scan": self.scan_id,
            "from": self.from_value,
            "to": self.to_value,
        }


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


class BlockerReason(Enum):
    """Why a projected path is unreachable."""

    NO_OBSERVED_TRANSITION = "NO_OBSERVED_TRANSITION"
    BLOCKED_UPSTREAM = "BLOCKED_UPSTREAM"
    STRUCTURAL_CONTRADICTION = "STRUCTURAL_CONTRADICTION"
    OVERWRITTEN = "OVERWRITTEN"
    ENDS_EARLY = "ENDS_EARLY"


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
    subroutine: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "rung_index": self.rung_index,
            "blocked_tag": self.blocked_tag,
            "needed_value": self.needed_value,
            "reason": self.reason.value,
        }
        if self.subroutine is not None:
            d["subroutine"] = self.subroutine
        if self.sub_blockers:
            d["sub_blockers"] = [b.to_dict() for b in self.sub_blockers]
        if self.relation is not None:
            d["relation"] = self.relation.to_dict()
        return d


@dataclass(frozen=True)
class ChainStep:
    """One step of a path: a rung that has to write a tag.

    ``transition`` is the tag change that the rung makes.
    ``triggers`` are the inputs that have to change.
    ``enablers`` are the inputs that have to stay as they are.
    ``fidelity`` is ``"full"`` for a step tried on the current state, and ``"structural"``
    for a step read only from the program.
    ``kind`` is ``"loses_power"`` when the rung has to lose power, and ``enablers`` are then
    the contacts that give it power now.  It is ``"calls"`` when the rung has to call the
    subroutine ``calls``.
    """

    transition: Transition
    rung_index: int
    triggers: tuple[Transition, ...]
    enablers: tuple[EnablingCondition, ...]
    fidelity: Literal["full", "structural"] = "full"
    kind: Literal["loses_power", "calls"] | None = None
    subroutine: str | None = None
    calls: str | None = None
    # Whether the step back through an instruction is exact. None means that the step did not
    # go back through an instruction.
    crossing_exact: bool | None = None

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
        if self.subroutine is not None:
            d["subroutine"] = self.subroutine
        if self.calls is not None:
            d["calls"] = self.calls
        if self.crossing_exact is not None:
            d["crossing_exact"] = self.crossing_exact
        return d


@dataclass
class CausalChain:
    """A path that drives a tag to a value, or what blocks it.

    ``effect`` is the change that was asked for.
    ``mode`` is ``'projected'`` for a path that works, and ``'unreachable'`` otherwise.
    ``steps`` go from the effect back to the inputs.
    ``conjunctive_roots`` are the inputs that all have to change.
    ``ambiguous_roots`` stays empty, because a path names every change it needs.
    ``blockers`` are filled when ``mode == 'unreachable'``.  They are the contacts that would
    have to change but cannot.
    ``confidence`` is 1.0 when ``ambiguous_roots`` is empty, and 1 / its length otherwise.
    """

    effect: Transition
    mode: Literal["projected", "unreachable"]
    steps: list[ChainStep] = field(default_factory=list)
    conjunctive_roots: list[Transition] = field(default_factory=list)
    ambiguous_roots: list[Transition] = field(default_factory=list)
    blockers: list[BlockingCondition] = field(default_factory=list)

    @property
    def confidence(self) -> float:
        """Return ``1 / len(ambiguous_roots)``, or 1.0 when there are no ambiguous roots."""
        if not self.ambiguous_roots:
            return 1.0
        return 1.0 / len(self.ambiguous_roots)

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
        for t in self.conjunctive_roots:
            _add(t.tag_name)
        for t in self.ambiguous_roots:
            _add(t.tag_name)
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
        if self.blockers:
            d["blockers"] = [b.to_dict() for b in self.blockers]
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
        e = self.effect
        lines: list[str] = []

        if self.mode == "unreachable":
            lines.append(f"{e.tag_name} -> {e.to_value!r}  [unreachable]")
            for b in self.blockers:
                if b.rung_index < 0:
                    lines.append("  Found no path to this value from the current state")
                    continue
                label = _rung_label(b)
                if b.reason is BlockerReason.OVERWRITTEN:
                    lines.append(f"  Rung {label} would then store another value")
                    continue
                if b.reason is BlockerReason.ENDS_EARLY:
                    lines.append(f"  Rung {label} would then skip the rung that stores the value")
                    continue
                lines.append(f"  Rung {label} would clear, but {b.blocked_tag} is unreachable")
                if b.relation is not None:
                    rel = b.relation
                    lines.append(
                        f"    relation: {rel.lhs_tag} {rel.operator} {rel.rhs_repr} "
                        f"({rel.lhs_value!r} vs {rel.rhs_value!r})"
                    )
                lines.append(f"    reason: {b.reason.value}")
            return "\n".join(lines)

        lines.append(f"{e.tag_name} -> {e.to_value!r}  [{self.mode}]")
        for step in self.steps:
            t = step.transition
            if step.kind == "loses_power":
                label = _rung_label(step)
                lines.append(f"  Rung {label} loses power: {t.tag_name} -> {t.to_value!r}")
                for ec in step.enablers:
                    lines.append(f"    power from:  {ec.tag_name} = {ec.value!r}")
                continue
            fidelity_note = "  (structural)" if step.fidelity == "structural" else ""
            what = f": {t.tag_name} -> {t.to_value!r}"
            if step.kind == "calls":
                what = f" has to call {step.calls}"
            lines.append(f"  Rung {_rung_label(step)}{what}{fidelity_note}")
            for pc in step.triggers:
                if step.fidelity == "structural":
                    lines.append(f"    trigger:  {pc.tag_name} = {pc.to_value!r}")
                else:
                    lines.append(f"    trigger:  {pc.tag_name} {pc.from_value!r}->{pc.to_value!r}")
            if step.fidelity == "full":
                for ec in step.enablers:
                    lines.append(f"    enabler:  {ec.tag_name} = {ec.value!r}")

        return "\n".join(lines)


def _rung_label(step: ChainStep | BlockingCondition) -> str:
    """Render stable writer identity without exposing bracket offsets."""
    if step.subroutine == "plant":
        return f"{step.subroutine}:{step.rung_index}"
    if step.subroutine is not None:
        return f"{step.subroutine}:{step.rung_index + 1}"
    return str(step.rung_index + 1)
