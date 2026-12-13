"""Export forloop body items as CLICK rungs.

Between For and Next, CLICK holds a run of rungs.  A bare body instruction is a
wire-only rung.  A body ``Rung`` (with its local contacts only) and a nested forloop
(a For rung of its own) export through the ordinary rung path.
"""

from __future__ import annotations

from typing import Any, TypeGuard

from pyrung.core.instruction import ForLoopInstruction
from pyrung.core.rung import Rung


def is_own_rung(item: Any) -> TypeGuard[Rung | ForLoopInstruction]:
    """Return True when a loop body item exports as a rung of its own."""
    return isinstance(item, (Rung, ForLoopInstruction))


def loop_item_rung(item: Rung | ForLoopInstruction) -> Rung:
    """Return a standalone rung for one body item, with only its own contacts."""
    if isinstance(item, ForLoopInstruction):
        shadow = Rung(source_file=item.source_file, source_line=item.source_line)
        shadow.add_instruction(item)
        return shadow
    shadow = _shadow_row(item, item._branch_condition_start)
    shadow.comment = item.comment
    return shadow


def _shadow_row(item: Rung, inherited: int) -> Rung:
    """Return a copy of *item* and its branches without the first *inherited* contacts.

    Those are the loop rung's contacts, which a body rung and its branches hold first.
    """
    shadow = Rung(
        *item._conditions[inherited:],
        source_file=item.source_file,
        source_line=item.source_line,
        end_line=item.end_line,
    )
    shadow._branch_condition_start = item._branch_condition_start - inherited
    for child in item._execution_items:
        if isinstance(child, Rung):
            shadow.add_branch(_shadow_row(child, inherited))
        else:
            shadow.add_instruction(child)
    return shadow
