"""The Timer family: on_delay() and off_delay().

laddercodec's Timer checks them.
"""

from __future__ import annotations

from typing import Any, cast

from laddercodec import Timer, TimeUnit

from ..fields import Built, Family, build_cell, render_operand, render_preset
from ..resolve import _ResolutionCache

# The argument of the pyrung call that holds each field of laddercodec's Timer. The timer's
# UDT holds the Done bit and the Acc. A `.reset()` makes the timer retentive and
# adds its pin.
_FIELD_ARGUMENTS: dict[str, int | str] = {
    "Timer.done": 0,
    "Timer.accumulator": 0,
    "Timer.preset": "preset",
    "Timer.unit": "unit",
    "Timer.retained": "reset",
    "Timer.pin_rows": "reset",
}

# pyrung's advice for a refusal of a field, where the advice names pyrung's own arguments.
_ADVICE: dict[tuple[str, str], str] = {
    ("constant-out-of-range", "Timer.preset"): (
        "Use a larger time unit to keep the preset within 32767."
    ),
    ("timer-pair-mismatch", "Timer.accumulator"): (
        "Map Done and Acc to the same number, e.g. T5 with TD5."
    ),
}


def _advice(code: str, field: str, instruction: Any, resolver: _ResolutionCache) -> str | None:
    return _ADVICE.get((code, field))


def timer_cell(instruction: Any, *, done: str, accumulator: str, preset: str, unit: str) -> Built:
    """Build laddercodec's Timer for *instruction* from the operands that the export wrote."""
    kind = "on_delay" if type(instruction).__name__ == "OnDelayInstruction" else "off_delay"
    retained = instruction.reset_condition is not None if kind == "on_delay" else False

    def rough() -> str:
        return f"{kind}({done},{accumulator},preset={preset},unit={unit})"

    return build_cell(
        lambda **allow: Timer(
            kind=kind,
            done=done,
            accumulator=accumulator,
            preset=preset,
            unit=cast(TimeUnit, unit),
            retained=retained,
            **allow,
        ),
        rough,
    )


def _build(instruction: Any, exporter: Any) -> list[Any]:
    """Return laddercodec's refusals of the Timer that the export writes."""
    return timer_cell(
        instruction,
        done=render_operand(exporter, instruction.done_bit.tag, "done_bit", instruction),
        accumulator=render_operand(
            exporter, instruction.accumulator.tag, "accumulator", instruction
        ),
        preset=render_preset(exporter, instruction.preset, "preset", instruction),
        unit=render_operand(exporter, instruction.unit, "unit", instruction),
    ).checked_refusals()


_OFF_DELAY_WORDS = {"done_bit": "timer", "accumulator": "timer", "preset": "preset"}
_ON_DELAY_WORDS = {**_OFF_DELAY_WORDS, "reset_condition": "reset condition"}

FAMILY = Family(
    name="timers",
    classes={"OnDelayInstruction": _ON_DELAY_WORDS, "OffDelayInstruction": _OFF_DELAY_WORDS},
    build=_build,
    arguments=_FIELD_ARGUMENTS,
    advice=_advice,
    replaced_codes={"CLK_TIMER_PRESET_OVERFLOW": "constant-out-of-range"},
)
