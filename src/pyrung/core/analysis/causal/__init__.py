"""What changed a tag, what could change it, and the rungs that lead to it.

The public :class:`~pyrung.core.runner.PLC` methods read different evidence:

- ``cause()`` shows how the scan that changed a tag differs from the scan before it.
- ``cause(to=...)`` reasons from the current snapshot and the static program graph.  It
  returns ``mode="projected"`` for a path that works, or ``mode="unreachable"`` with
  what blocks it.
- ``why()`` shows the rungs that write a tag, whole, as one scan solved them.  It
  returns :class:`LiveRungs`, not a chain, and claims nothing about earlier scans.

Each module has one job:

- :mod:`projected` answers ``cause(to=...)``.
- :mod:`why` finds the live rungs.
- :mod:`one_step` compares two scans.
- :mod:`crumbs` finds the scan that set a value.
- :mod:`history` finds the change of a tag.
- :mod:`models` holds the result objects.
"""

from .live_rungs import (
    LiveContact,
    LiveGroup,
    LiveInstruction,
    LiveReason,
    LiveRung,
    LiveRungs,
    LiveValue,
)
from .models import (
    BlockerReason,
    BlockingCondition,
    BlockingMove,
    BlockingRelation,
    CausalChain,
    ChainStep,
    EnablingCondition,
    Transition,
)
from .one_step import RungStep, StepCause, step_cause
from .projected import projected_cause
from .why import why_rungs

__all__ = [
    "BlockerReason",
    "BlockingCondition",
    "BlockingMove",
    "BlockingRelation",
    "CausalChain",
    "ChainStep",
    "EnablingCondition",
    "LiveContact",
    "LiveGroup",
    "LiveInstruction",
    "LiveReason",
    "LiveRung",
    "LiveRungs",
    "LiveValue",
    "RungStep",
    "StepCause",
    "Transition",
    "why_rungs",
    "step_cause",
    "projected_cause",
]
