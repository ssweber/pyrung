"""Reject a program that uses two different structures with the same name.

Each structure names its tags after itself, so two structures named ``Pump`` both make
``Pump_Running``. The program would then read and write one tag for both. Making the two
structures is allowed. This check runs when a ``Program`` scope closes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pyrung.core.program import Program
    from pyrung.core.tag import Tag

DUPLICATE_STRUCTURE_NAME = "DUPLICATE_STRUCTURE_NAME"


class DuplicateStructureNameError(ValueError):
    """Raised when a program uses two different structures that have the same name."""


def check_structure_names(program: Program) -> None:
    """Raise DuplicateStructureNameError if two structures in *program* share a name."""
    from pyrung.core.runner import _iter_tags_and_edge_names
    from pyrung.core.structure import names_shared_by_live_structures

    # The structures that a program uses stay alive with it. So when no two live
    # structures share a name, the program holds no two, and the walk below is skipped.
    shared = names_shared_by_live_structures()
    if not shared:
        return
    every_tag: list[Tag] = []
    block_uses: list[Any] = []
    _iter_tags_and_edge_names([program], block_uses=block_uses, every_tag=every_tag)
    blocks = [getattr(use, "block", None) for use in block_uses]
    by_name: dict[str, Any] = {}
    for holder in (*every_tag, *blocks):
        runtime = getattr(holder, "_pyrung_structure_runtime", None)
        if runtime is None or runtime.name not in shared:
            continue
        first = by_name.setdefault(runtime.name, runtime)
        if first is not runtime:
            raise DuplicateStructureNameError(
                f"{DUPLICATE_STRUCTURE_NAME}: this program uses two different structures "
                f"named {runtime.name!r}. Their tags would share names. Give each "
                "structure its own name."
            )
