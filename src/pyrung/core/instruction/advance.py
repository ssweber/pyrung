"""Small contract for state that must be driven across scan boundaries.

An instruction may own a result that cannot be assigned directly.  A timer's
``Done`` bit, a counter accumulator, and a coupled analog reading are examples:
PILOT must keep another condition true, or make an edge, until the owned value
reaches an observable boundary.

The contract describes only the next such operation.  It does not choose a
route, rank inputs, or describe a complete path.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, TypeAlias

from pyrung.core.crossing import AffineCmp, Cmp, Constraint, Eq

if TYPE_CHECKING:
    from pyrung.core.tag import Tag

Snapshot: TypeAlias = Mapping[str, Any]


@dataclass(frozen=True)
class ConditionDemand:
    """A condition that must have *value* while an advance operation runs."""

    condition: Any
    value: bool = True


@dataclass(frozen=True)
class AdvanceStep:
    """The next cross-scan operation for an instruction-owned result."""

    until: Eq | Cmp | AffineCmp
    holds: tuple[ConditionDemand, ...] = ()
    pulse: ConditionDemand | None = None
    # Observable evidence that this exact operation owns continuing motion
    # even when its scalar channel is quantized and does not change this scan.
    progress: ConditionDemand | None = None
    # True when the owner gets to ``until`` on the scan that meets the demands. A reset is an
    # example. False when it moves there over a run of scans.
    at_once: bool = False


@dataclass(frozen=True)
class LinearProgress:
    """Optional scalar support for estimates and progress measurements.

    ``distance`` returns remaining target-relative work. ``estimate_scans``
    receives the PLC scan period explicitly because timer rates depend on it.
    Either callback returns ``None`` when the answer is not analytic.
    """

    direction: int
    distance: Callable[[Constraint, Snapshot], float | None]
    estimate_scans: Callable[[Constraint, Snapshot, float], int | None]


@dataclass(frozen=True)
class AdvanceProfile:
    """How one owner advances its result channels one boundary at a time."""

    channels: tuple[Tag, ...]
    plan: Callable[[Constraint, Snapshot], AdvanceStep | None]
    accumulator: Tag | None = None
    done: Tag | None = None
    linear: LinearProgress | None = None
    # The scalar relation whose crossing completes the owner's current
    # operation.  ``plan`` may legitimately return an Eq on the visible result
    # after this relation already holds, so consumers that reason about
    # preventing/reversing completion need the underlying relation directly.
    completion_boundary: Callable[[Snapshot], Cmp | AffineCmp | None] | None = None
    # Exact entry-time control demands selecting the branch which computes the
    # completion channel from ``completion_boundary``. ``None`` means the
    # owner has not declared enough control-flow semantics for inversion;
    # ``()`` is an explicitly unconditional comparison branch.
    completion_controls: tuple[ConditionDemand, ...] | None = None


def resolve_snapshot_value(value: Any, snapshot: Snapshot) -> Any:
    """Resolve a tag-shaped operand or return a literal unchanged."""

    name = getattr(value, "name", None)
    if name is None:
        return value
    return snapshot.get(name, getattr(value, "default", None))


def constraint_holds(constraint: Constraint, snapshot: Snapshot) -> bool | None:
    """Evaluate the scalar constraint shapes used by advance profiles.

    ``None`` means the contract cannot decide the shape.  It never guesses.
    """

    actual = snapshot.get(getattr(constraint, "tag", ""))
    if isinstance(constraint, Eq):
        return actual in constraint.values
    if isinstance(constraint, AffineCmp):
        raw_bound = snapshot.get(constraint.bound_tag)
        if raw_bound is None:
            return None
        try:
            bound = constraint.scale * raw_bound + constraint.offset
        except TypeError:
            return None
    elif isinstance(constraint, Cmp):
        bound = (
            snapshot.get(str(constraint.bound))
            if constraint.bound_is_tag
            else resolve_snapshot_value(constraint.bound, snapshot)
        )
    else:
        return None
    if actual is None or bound is None:
        return None
    try:
        return {
            "==": actual == bound,
            "!=": actual != bound,
            "<": actual < bound,
            "<=": actual <= bound,
            ">": actual > bound,
            ">=": actual >= bound,
        }[constraint.op]
    except (KeyError, TypeError):
        return None


def scalar_boundary(constraint: Constraint, snapshot: Snapshot) -> float | None:
    """Return a numeric boundary for ``Eq``/``Cmp`` when one is available."""

    value: Any
    if isinstance(constraint, Eq):
        if len(constraint.values) != 1:
            return None
        value = next(iter(constraint.values))
    elif isinstance(constraint, Cmp):
        value = (
            snapshot.get(str(constraint.bound))
            if constraint.bound_is_tag
            else resolve_snapshot_value(constraint.bound, snapshot)
        )
    elif isinstance(constraint, AffineCmp):
        raw_value = snapshot.get(constraint.bound_tag)
        if raw_value is None:
            return None
        try:
            value = constraint.scale * raw_value + constraint.offset
        except TypeError:
            return None
    else:
        return None
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def linear_progress(
    coordinate: Tag,
    *,
    direction: int,
    rate_per_scan: Callable[[float], float],
) -> LinearProgress:
    """Build scalar progress callbacks for a monotone owned coordinate."""

    sign = 1 if direction >= 0 else -1

    def distance(constraint: Constraint, snapshot: Snapshot) -> float | None:
        boundary = scalar_boundary(constraint, snapshot)
        current = snapshot.get(coordinate.name, coordinate.default)
        if boundary is None or isinstance(current, bool):
            return None
        try:
            return max(0.0, sign * (boundary - float(current)))
        except (TypeError, ValueError):
            return None

    def estimate_scans(
        constraint: Constraint,
        snapshot: Snapshot,
        dt: float,
    ) -> int | None:
        remaining = distance(constraint, snapshot)
        if remaining is None:
            return None
        try:
            rate = abs(float(rate_per_scan(dt)))
        except Exception:  # noqa: BLE001 - an unreadable rate means "measure"
            return None
        if rate == 0.0:
            return None
        return int(math.ceil(remaining / rate))

    return LinearProgress(direction=sign, distance=distance, estimate_scans=estimate_scans)


def eq(tag: Tag, value: Any) -> Eq:
    """Convenient exact constraint constructor for a tag."""

    return Eq(tag.name, frozenset((value,)))


def monotone_profile(
    *,
    channels: tuple[Tag, ...],
    accumulator: Tag,
    done: Tag | None,
    progress: ConditionDemand | None,
    preset: Tag | int,
    direction: int,
    rate_per_scan: Callable[[float], float],
    advance: ConditionDemand,
    advance_is_pulse: bool = False,
    done_at_boundary: bool = True,
    restore: ConditionDemand | None = None,
    restore_is_pulse: bool = False,
    completion_controls: tuple[ConditionDemand, ...] | None = None,
    prepare: Callable[[Snapshot], AdvanceStep | None] | None = None,
) -> AdvanceProfile:
    """Build the common timer/counter/analog next-operation contract.

    Instruction classes pass their real conditions into this helper.  The
    returned profile exposes none of those implementation details as fields;
    callers ask ``plan`` for the operation appropriate to the current target.

    An ascending owner completes at ``acc >= preset``.  A descending owner completes at
    ``acc <= preset``.  Both use the preset's own sign, as the instruction computes Done.

    *prepare* gives the operation that must come first when *advance* alone would not
    move the owner, such as enabling an off delay that was never enabled.
    """

    from pyrung.core.condition import FallingEdgeCondition, RisingEdgeCondition

    sign = 1 if direction >= 0 else -1
    # What else must stay as it is while a held *advance* moves the accumulator. A timer's
    # reset is an example. An edge reset is off on every scan but the one where it rises.
    kept_off = tuple(
        control
        for control in completion_controls or ()
        if control.condition is not advance.condition
        and not isinstance(control.condition, (RisingEdgeCondition, FallingEdgeCondition))
    )

    def _preset_value(snapshot: Snapshot) -> int | None:
        raw = resolve_snapshot_value(preset, snapshot)
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    def _done_boundary(snapshot: Snapshot) -> Cmp | None:
        preset_name = getattr(preset, "name", None)
        if preset_name is not None:
            return Cmp(accumulator.name, ">=" if sign > 0 else "<=", preset_name, bound_is_tag=True)
        target = _preset_value(snapshot)
        if target is None:
            return None
        return Cmp(accumulator.name, ">=" if sign > 0 else "<=", target)

    def _operation(
        until: Eq | Cmp | AffineCmp,
        demand: ConditionDemand,
        pulse: bool,
        *,
        progress_receipt: ConditionDemand | None = None,
    ) -> AdvanceStep:
        if pulse:
            return AdvanceStep(until=until, pulse=demand, progress=progress_receipt)
        return AdvanceStep(
            until=until,
            holds=(demand,),
            progress=progress_receipt,
        )

    def _restore(until: Eq | Cmp | AffineCmp, demand: ConditionDemand) -> AdvanceStep:
        return replace(_operation(until, demand, restore_is_pulse), at_once=True)

    def _advance(until: Eq | Cmp | AffineCmp, snapshot: Snapshot, prepared: bool) -> AdvanceStep:
        if prepared and prepare is not None and (first := prepare(snapshot)) is not None:
            return first
        step = _operation(until, advance, advance_is_pulse, progress_receipt=progress)
        return step if advance_is_pulse else replace(step, holds=(*step.holds, *kept_off))

    def plan(constraint: Constraint, snapshot: Snapshot) -> AdvanceStep | None:
        return _plan(constraint, snapshot, prepared=True)

    def _plan(constraint: Constraint, snapshot: Snapshot, *, prepared: bool) -> AdvanceStep | None:
        if not isinstance(constraint, (Eq, Cmp, AffineCmp)):
            return None
        held = constraint_holds(constraint, snapshot)
        if held is True:
            return None

        if constraint.tag == accumulator.name:
            boundary = scalar_boundary(constraint, snapshot)
            current = snapshot.get(accumulator.name, accumulator.default)
            if boundary is None:
                return None
            try:
                gap = sign * (boundary - float(current))
            except (TypeError, ValueError):
                return None
            # At the boundary itself, ``Acc < 5`` lies behind an Acc that counts up.
            if gap > 0 or (
                gap == 0 and getattr(constraint, "op", None) != ("<" if sign > 0 else ">")
            ):
                return _advance(constraint, snapshot, prepared)
            if restore is None:
                return None
            if constraint_holds(constraint, {**snapshot, accumulator.name: 0}) is True:
                return _restore(constraint, restore)
            if sign * boundary > 0:
                # Acc is past the value, so it has to start again from 0.
                return _restore(eq(accumulator, 0), restore)
            return None

        if done is None or constraint.tag != done.name or not isinstance(constraint, Eq):
            return None
        if len(constraint.values) != 1:
            return None
        desired = next(iter(constraint.values))
        if not isinstance(desired, bool):
            return None
        if desired is done_at_boundary:
            boundary = _done_boundary(snapshot)
            if boundary is None:
                return None
            # The scalar boundary and its visible Done bit can settle on
            # different scans.  Once Acc is already at the boundary, keep the
            # same operation in place until the requested Done value itself is
            # observable.
            crossed = constraint_holds(boundary, snapshot) is True
            step = _advance(constraint if crossed else boundary, snapshot, prepared)
            return replace(step, at_once=True) if crossed else step
        if restore is not None:
            return _restore(constraint, restore)
        return None

    base_linear = linear_progress(
        accumulator,
        direction=sign,
        rate_per_scan=rate_per_scan,
    )

    def _linear_boundary(
        constraint: Constraint,
        snapshot: Snapshot,
    ) -> Eq | Cmp | AffineCmp | None:
        if not isinstance(constraint, (Eq, Cmp, AffineCmp)):
            return None
        if constraint.tag == accumulator.name:
            return constraint
        # The distance is Acc's own, so a first operation that moves no Acc is left out.
        step = _plan(constraint, snapshot, prepared=False)
        if step is not None and step.until.tag == accumulator.name:
            return step.until
        if constraint_holds(constraint, snapshot) is True:
            return Cmp(
                accumulator.name,
                ">=" if sign > 0 else "<=",
                snapshot.get(accumulator.name, accumulator.default),
            )
        return None

    def distance(constraint: Constraint, snapshot: Snapshot) -> float | None:
        boundary = _linear_boundary(constraint, snapshot)
        return None if boundary is None else base_linear.distance(boundary, snapshot)

    def estimate_scans(
        constraint: Constraint,
        snapshot: Snapshot,
        dt: float,
    ) -> int | None:
        boundary = _linear_boundary(constraint, snapshot)
        return None if boundary is None else base_linear.estimate_scans(boundary, snapshot, dt)

    return AdvanceProfile(
        channels=channels,
        plan=plan,
        accumulator=accumulator,
        done=done,
        linear=LinearProgress(
            direction=sign,
            distance=distance,
            estimate_scans=estimate_scans,
        ),
        completion_boundary=_done_boundary,
        completion_controls=completion_controls,
    )


def recorded_completion_controls(instr: Any) -> tuple[ConditionDemand, ...] | None:
    """The conditions that select the branch where *instr*'s generated code computes Done.

    They come from the tests around that compare.  None when the code has no single such
    compare, or a test around it reads anything but a condition of *instr*.
    """
    from pyrung.core.relations import relations_for

    relations = relations_for(instr)
    levels = None if relations is None else relations.completion_levels
    if levels is None:
        return None
    return tuple(ConditionDemand(getattr(instr, field), value) for field, value in levels)


def recorded_prepare(instr: Any) -> Callable[[Snapshot], AdvanceStep | None] | None:
    """The first operation *instr* needs when a memory cell may stop its Acc from moving.

    The off delay times only once it has been enabled, and its memory records that.  A
    snapshot holds no memory.  While Done and Acc cannot show that the timer was enabled,
    the first operation holds the conditions that set Done until Done is on.
    """
    from pyrung.core.relations import relations_for, term_value

    relations = relations_for(instr)
    gates = () if relations is None else relations.motion_gates
    if relations is None or not gates:
        return None
    # A field with a stand-in that is not a condition holds a TagArg (relations._standin).
    tags = {
        field: getattr(instr, field).tag
        for field in relations.fields.values()
        if not field.endswith("_condition")
    }

    def prepare(snapshot: Snapshot) -> AdvanceStep | None:
        values = {field: snapshot.get(tag.name, tag.default) for field, tag in tags.items()}
        for gate in gates:
            if term_value(gate.test, values, relations) is gate.value:
                continue
            return AdvanceStep(
                until=eq(tags[gate.setter], gate.setter_value),
                holds=tuple(ConditionDemand(getattr(instr, f), v) for f, v in gate.holds),
                at_once=True,
            )
        return None

    return prepare
