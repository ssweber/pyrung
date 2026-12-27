from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pyrung.core.analysis.sp_tree import SPNode

# Re-exported from its neutral home in sp_values (kept here for existing callers).
from pyrung.core.analysis.sp_values import _condition_tag_name as _condition_tag_name

if TYPE_CHECKING:
    pass


def _collect_sp_leaves(node: SPNode) -> list[Any]:
    """Collect all ``SPLeaf`` conditions from an SP tree, regardless of evaluation."""
    from pyrung.core.analysis.sp_tree import SPLeaf, SPParallel, SPSeries

    if isinstance(node, SPLeaf):
        return [node]
    result: list[SPLeaf] = []
    if isinstance(node, (SPSeries, SPParallel)):
        for child in node.children:
            result.extend(_collect_sp_leaves(child))
    return result


# ---------------------------------------------------------------------------
# Helpers for evaluating conditions against historical state
# ---------------------------------------------------------------------------


class _HistoricalView:
    """Duck-typed evaluator for conditions against a historical SystemState.

    Conditions call ``ctx.get_tag()`` and ``ctx.get_memory()``.  This provides
    those methods backed by a frozen SystemState snapshot.
    """

    __slots__ = ("_state",)

    def __init__(self, state: Any) -> None:
        self._state = state

    def get_tag(self, name: str, default: Any = None) -> Any:
        val = self._state.tags.get(name)
        return val if val is not None else default

    def get_memory(self, key: str, default: Any = None) -> Any:
        val = self._state.memory.get(key)
        return val if val is not None else default
