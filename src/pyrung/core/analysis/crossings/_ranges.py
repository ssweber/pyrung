"""The element tags of a range."""

from __future__ import annotations

from pyrung.core.memory_block import BlockRange
from pyrung.core.tag import Tag


def range_tags(block_range: BlockRange) -> list[Tag] | None:
    """Return the element tags of a range with fixed ends, or ``None`` if they cannot be listed.

    It needs no ``ScanContext``.
    """
    try:
        return list(block_range.tags())
    except (TypeError, IndexError):
        return None
