"""The For family: forloop().

laddercodec's ForLoop checks it.
"""

from __future__ import annotations

from typing import Any

from laddercodec import ForLoop

from ..fields import Built, Family, build_cell, export_refuses, marked_refusals, render_arg
from ..resolve import _ResolutionCache

# The argument of the pyrung call that holds each field of laddercodec's ForLoop.
_FIELD_ARGUMENTS: dict[str, int | str] = {
    "ForLoop.count": 0,
    "ForLoop.oneshot": "oneshot",
}

# pyrung's advice for a code, where the advice names pyrung's own calls or arguments.
_ADVICE: dict[str, str] = {
    "for-count-bank": "Copy the count into a DS or DD tag and loop on that.",
}


def _advice(code: str, field: str, instruction: Any, resolver: _ResolutionCache) -> str | None:
    return _ADVICE.get(code)


def for_cell(instruction: Any, *, count: str) -> Built:
    """Build laddercodec's ForLoop for *instruction* from the count that the export wrote."""
    oneshot = bool(instruction.oneshot)

    def rough() -> str:
        return f"for({count},oneshot=1)" if oneshot else f"for({count})"

    return build_cell(lambda **allow: ForLoop(count=count, oneshot=oneshot, **allow), rough)


def _build(instruction: Any, exporter: Any) -> list[Any]:
    """Return laddercodec's refusals of the For that the export writes."""
    count = render_arg(exporter, instruction.count, "count", instruction)
    return marked_refusals(for_cell(instruction, count=count))


FAMILY = Family(
    name="forloop",
    classes={"ForLoopInstruction": {"count": "count"}},
    build=_build,
    arguments=_FIELD_ARGUMENTS,
    advice=_advice,
    replaced_codes={"CLK_FORLOOP_COUNT_BANK": "for-count-bank"},
    export_ignores_allow=export_refuses,
)
