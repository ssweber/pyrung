"""What a timer or a counter does to its accumulator, for the comparison checks.

``validation/cmp_conditions.py`` reads an :class:`AdvanceProfile` to say which side of its
preset an accumulator starts on, and which done bit to use instead of a comparison.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pyrung.core.tag import Tag


@dataclass(frozen=True)
class AdvanceProfile:
    """How a timer or a counter moves its accumulator, and what turns its done bit on."""

    accumulator: Tag
    done: Tag
    #: 1 for an accumulator that counts up from 0, and -1 for one that counts down from 0.
    direction: int
    #: The preset that turns ``done`` on, or None for an off delay, whose preset turns it off.
    preset: Tag | int | None
