"""The value that each instruction class writes, as a claim about one destination tag.

Each submodule registers its instruction classes when it is imported.  The imports are at
the bottom, because a submodule needs ``register`` from this module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pyrung.core.crossing import (
    UNKNOWN,
    Affine,
    Literal,
)

if TYPE_CHECKING:
    from pyrung.core.crossing import CrossingContext


class BaseCrossing:
    """What one instruction class writes."""

    def forward(self, instr: Any, target_tag: str, ctx: CrossingContext) -> Any:
        """Forward-classify the value written to one concrete destination."""
        return UNKNOWN


_REGISTRY: dict[type, BaseCrossing] = {}


def register(cls: type, crossing: BaseCrossing) -> None:
    """Register *crossing* as the handler for instruction class *cls*."""
    _REGISTRY[cls] = crossing


def crossing_for(instr: Any) -> BaseCrossing | None:
    """The crossing for *instr* — exact class first, then an MRO walk."""
    cls = type(instr)
    crossing = _REGISTRY.get(cls)
    if crossing is not None:
        return crossing
    for base in cls.__mro__[1:]:
        crossing = _REGISTRY.get(base)
        if crossing is not None:
            return crossing
    return None


def forward(instr: Any, target_tag: str, ctx: CrossingContext) -> Any:
    """Forward-evaluate *instr* for one concrete destination tag.

    Destination identity is part of the crossing contract because sequential
    fan-out and heterogeneous co-write instructions can produce different
    values at different write sites. Unregistered instructions remain
    ``UNKNOWN``.
    """
    crossing = crossing_for(instr)
    if crossing is None:
        return UNKNOWN
    return crossing.forward(instr, target_tag, ctx)


def registered_classes() -> frozenset[type]:
    """The instruction classes with a registered crossing (the coverage test)."""
    return frozenset(_REGISTRY)


__all__ = [
    "Affine",
    "BaseCrossing",
    "Literal",
    "crossing_for",
    "forward",
    "register",
    "registered_classes",
]

# Submodule imports populate the registry at import time.  Keep them last so the
# API above is bound when each submodule does ``from . import register``.
from pyrung.core.analysis.crossings import boolean as _boolean  # noqa: E402, F401
from pyrung.core.analysis.crossings import calc as _calc  # noqa: E402, F401
from pyrung.core.analysis.crossings import copy as _copy  # noqa: E402, F401
