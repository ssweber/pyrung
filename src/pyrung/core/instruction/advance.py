"""What a timer or a counter does to its accumulator, for the comparison checks.

``validation/cmp_conditions.py`` reads an :class:`AdvanceProfile` to say which side of its
preset an accumulator starts on, and which done bit to use instead of a comparison.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeAlias

from pyrung.core.constraint import Cmp, Constraint, Eq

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

    until: Eq | Cmp
    holds: tuple[ConditionDemand, ...] = ()
    pulse: ConditionDemand | None = None
    # Observable evidence that this exact operation owns continuing motion
    # even when its scalar channel is quantized and does not change this scan.
    progress: ConditionDemand | None = None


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
    """How a timer or a counter moves its accumulator, and what turns its done bit on."""

    accumulator: Tag
    done: Tag
    #: 1 for an accumulator that counts up from 0, and -1 for one that counts down from 0.
    direction: int
    #: The preset that turns ``done`` on, or None for an off delay, whose preset turns it off.
    preset: Tag | int | None
