"""The conditions of a rung as a tree of series and parallel contacts.

The Click dialect's ``_topology.py`` has similar types.  Those hold text for the export.
These hold the ``Condition`` objects.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pyrung.core.condition import Condition


# ---------------------------------------------------------------------------
# SP Tree Types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SPLeaf:
    """A single contact (leaf condition) in the SP tree."""

    condition: Condition


@dataclass(frozen=True)
class SPSeries:
    """AND: all children must be true for the node to be true."""

    children: tuple[SPNode, ...]


@dataclass(frozen=True)
class SPParallel:
    """OR: any child being true makes the node true."""

    children: tuple[SPNode, ...]


SPNode = SPLeaf | SPSeries | SPParallel


# ---------------------------------------------------------------------------
# Condition AST → SP tree conversion
# ---------------------------------------------------------------------------


def _condition_to_sp(condition: Condition) -> SPNode:
    """Convert a single Condition object to an SP node."""
    from pyrung.core.condition import AllCondition, AnyCondition

    if isinstance(condition, AllCondition):
        children = _flatten_children(
            [_condition_to_sp(c) for c in condition.conditions],
            SPSeries,
        )
        if len(children) == 1:
            return children[0]
        return SPSeries(tuple(children))

    if isinstance(condition, AnyCondition):
        children = _flatten_children(
            [_condition_to_sp(c) for c in condition.conditions],
            SPParallel,
        )
        if len(children) == 1:
            return children[0]
        return SPParallel(tuple(children))

    return SPLeaf(condition)


def _flatten_children(
    children: list[SPNode],
    kind: type[SPSeries] | type[SPParallel],
) -> list[SPNode]:
    """Flatten nested same-type nodes (Series-in-Series → single Series)."""
    result: list[SPNode] = []
    for child in children:
        if isinstance(child, kind):
            result.extend(child.children)
        else:
            result.append(child)
    return result


def conditions_to_sp(conditions: list[Condition]) -> SPNode | None:
    """Convert a rung's condition list to an SP tree.

    Args:
        conditions: The rung's ``_conditions`` list.  Multiple entries are
            implicitly ANDed (series).

    Returns:
        The SP tree, or ``None`` for unconditional rungs (empty list).
    """
    if not conditions:
        return None

    nodes = [_condition_to_sp(c) for c in conditions]

    if len(nodes) == 1:
        return nodes[0]

    # Multiple rung-level conditions are implicit AND (series).
    children = _flatten_children(nodes, SPSeries)
    return SPSeries(tuple(children))


# ---------------------------------------------------------------------------
# SP tree evaluation
# ---------------------------------------------------------------------------


def evaluate_sp(
    node: SPNode,
    evaluate: Callable[[Condition], bool],
) -> bool:
    """Evaluate the truth value of an SP tree.

    Args:
        node: The SP tree root.
        evaluate: Callback that returns the truth value of a leaf condition.

    Returns:
        The overall truth value of the tree.
    """
    if isinstance(node, SPLeaf):
        return evaluate(node.condition)

    if isinstance(node, SPSeries):
        return all(evaluate_sp(child, evaluate) for child in node.children)

    # SPParallel
    return any(evaluate_sp(child, evaluate) for child in node.children)
