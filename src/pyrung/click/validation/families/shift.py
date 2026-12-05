"""The Shift family: shift().

laddercodec's Shift checks it.
"""

from __future__ import annotations

from typing import Any

from laddercodec import Shift

from ..fields import (
    Built,
    Family,
    Unbuildable,
    _not_a_range,
    _NotARange,
    build_cell,
    export_refuses,
    marked_refusals,
    split_range,
)
from ..resolve import _ResolutionCache

# The argument of the pyrung call that holds each field of laddercodec's Shift.
# Shift.pin_rows covers the clock and the reset, so it marks `.reset()`.
_FIELD_ARGUMENTS: dict[str, int | str] = {
    "Shift.start_bit": 0,
    "Shift.end_bit": 0,
    "Shift.pin_rows": "reset",
}


def _advice(code: str, field: str, instruction: Any, resolver: _ResolutionCache) -> str | None:
    return None


def shift_cell(bit_range: str) -> Built:
    """Build laddercodec's Shift from the range *bit_range* that the export wrote."""

    def rough() -> str:
        return f"shift({bit_range})"

    try:
        start, end = split_range(bit_range)
    except Unbuildable:
        return _not_a_range(bit_range, rough)
    return build_cell(lambda **allow: Shift(start_bit=start, end_bit=end, **allow), rough)


def _build(instruction: Any, exporter: Any) -> list[Any]:
    """Return laddercodec's refusals of the Shift that the export writes."""
    from pyrung.click.ladder.types import _RenderError

    try:
        text = exporter._render_shift_range(
            instruction.bit_range, path="instruction.bit_range", source=instruction
        )
    except _RenderError as exc:
        raise Unbuildable from exc
    built = shift_cell(text)
    if isinstance(built.error, _NotARange):
        # A range that is not one run of CLICK addresses has a finding of its own.
        raise Unbuildable
    return marked_refusals(built)


FAMILY = Family(
    name="shift",
    classes={
        "ShiftInstruction": {
            "bit_range": "range",
            "clock_condition": "clock",
            "reset_condition": "reset",
        }
    },
    build=_build,
    arguments=_FIELD_ARGUMENTS,
    advice=_advice,
    ranges={"ShiftInstruction": ("bit_range",)},
    export_ignores_allow=export_refuses,
)
