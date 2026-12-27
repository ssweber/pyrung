"""What a latch and a reset store."""

from __future__ import annotations

from typing import Any, assert_never

from pyrung.core.analysis.crossings import BaseCrossing, register
from pyrung.core.crossing import (
    CrossingContext,
    Literal,
)
from pyrung.core.instruction.coils import (
    LatchInstruction,
    ResetInstruction,
    reset_value_for_type,
)
from pyrung.core.instruction.operands import Coil, RangeArg, TagArg


class LatchCrossing(BaseCrossing):
    """The forward claim of a latch."""

    def forward(self, instr: Any, target_tag: str, ctx: CrossingContext) -> Any:
        return Literal(True)


class ResetCrossing(BaseCrossing):
    """The forward claim of a reset."""

    @staticmethod
    def _reset_value(instr: ResetInstruction) -> bool | int | float | str:
        target: Coil = instr.target
        match target:
            case TagArg(tag=tag):
                return reset_value_for_type(tag.type)
            case RangeArg(span=span):
                return reset_value_for_type(span.block.type)
            case _:
                assert_never(target)

    def forward(self, instr: Any, target_tag: str, ctx: CrossingContext) -> Any:
        return Literal(self._reset_value(instr))


register(LatchInstruction, LatchCrossing())
register(ResetInstruction, ResetCrossing())
