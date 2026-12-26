"""Recorded, projected, and snapshot causal analysis.

The public :class:`~pyrung.core.runner.PLC` methods read different evidence:

- ``cause()`` shows how the scan that changed a tag differs from the scan before it.
- Recorded ``effect()`` and ``_deep_cause()``, which only ``how()`` uses, start from
  a committed transition.  ``effect()`` walks forward through downstream reads and
  writes.  The deep walk goes backward, separates triggers from steady enablers, and
  classifies terminal :class:`RootCause` objects.
- Projected ``cause(to=...)`` and ``effect(from_=...)`` reason from the current
  snapshot and static program graph.  They return ``mode="projected"`` for a
  viable path or ``mode="unreachable"`` with blocking evidence.
- ``why()`` shows the rungs that write a tag, whole, as one scan solved them.  It
  returns :class:`LiveRungs`, not a chain, and claims nothing about earlier scans.

Recorded evidence is layered.  Committed history owns transition endpoints.
When interpreted replay is available, its ordered rung-run journal identifies
the exact dynamic writer and the reads visible to each write, including
multiple writes in one scan and parent/subroutine interleaving.  Compact firing
timelines provide the cheaper common path; the PDG narrows fallback candidates,
but replayed execution proves which candidate actually ran.  Filtering,
timeline compression, and recent-state cache residency affect cost and evidence
selection, not the committed historical result.

Implementation modules are split by responsibility: :mod:`recorded` owns the
historical walks, :mod:`projected` owns what-if reachability, :mod:`why` owns
the live rungs, :mod:`one_step` compares two scans, :mod:`crumbs` finds the scan
that set a value, :mod:`history` resolves transitions, and :mod:`models` defines
the shared result objects.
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
    RootCause,
    Transition,
)
from .one_step import RungStep, StepCause, step_cause
from .projected import projected_cause, projected_effect
from .recorded import recorded_cause, recorded_effect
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
    "RootCause",
    "RungStep",
    "StepCause",
    "Transition",
    "why_rungs",
    "step_cause",
    "projected_cause",
    "projected_effect",
    "recorded_cause",
    "recorded_effect",
]
