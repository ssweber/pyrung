"""Conditions on one tag, such as "``Acc`` is at least 100".

An instruction with its own progress, such as a timer or a drum, names the condition that ends
its current move (``instruction/advance.py``).

This module imports nothing from pyrung, so an instruction can import it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Constraint:
    """The base of the conditions below."""


@dataclass(frozen=True)
class Eq(Constraint):
    """``tag`` holds one of ``values``."""

    tag: str
    values: frozenset[Any]


@dataclass(frozen=True)
class Cmp(Constraint):
    """``tag <op> bound`` — an inequality/equality against a literal or a tag.

    ``bound_is_tag`` distinguishes ``acc >= 100`` (literal preset) from
    ``acc >= Preset`` (a preset in a tag).
    """

    tag: str
    op: str  # one of == != < <= > >=
    bound: Any
    bound_is_tag: bool = False
