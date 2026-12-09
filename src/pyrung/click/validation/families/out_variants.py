"""The Out variant family: toggle(), debounce(), flasher() and timed().

laddercodec's OutVariant checks them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from laddercodec import OutVariant, OutVariantKind, OutVariantUnit

from pyrung.core.instruction.operands import ConstArg, Preset, TagArg, operand_object
from pyrung.core.validation.render import OUT_COIL_SIDES, Call, out_coil_call

from ..fields import (
    Built,
    Family,
    Operand,
    build_cell,
    declared_operands,
    export_refuses,
    marked_refusals,
    render_operand,
    render_preset,
)
from ..resolve import _ResolutionCache
from .coils import immediate_call, immediate_target_refused

_KINDS: dict[str, OutVariantKind] = {
    "ToggleInstruction": "toggle",
    "DebounceInstruction": "debounce",
    "FlasherInstruction": "flasher",
    "TimedInstruction": "timed",
}

# CLICK v4's Out dialog offers fewer time units than its timers do.
_UNIT_CHOICES = {
    "debounce": "ms/sec",
    "flasher": "ms/sec",
    "timed": "ms/sec/min",
}

# The argument of the pyrung call that holds each field of laddercodec's OutVariant. The
# call names the accumulator and the preset of each side ``on_acc``, ``on_preset``,
# ``off_acc`` and ``off_preset``. A timed coil writes its timer and its preset as
# positional arguments with the names of its on side.
_FIELD_ARGUMENTS: dict[str, int | str] = {
    "OutVariant.operand": 0,
    "OutVariant.immediate": 0,
    "OutVariant.on_acc": "on_acc",
    "OutVariant.on_preset": "on_preset",
    "OutVariant.off_acc": "off_acc",
    "OutVariant.off_preset": "off_preset",
    "OutVariant.unit": "unit",
    "OutVariant.maintained": "maintained",
}


# The attribute that holds the preset that each laddercodec field names.
_PRESET_FIELDS = {"OutVariant.on_preset": "on_preset", "OutVariant.off_preset": "off_preset"}


def _advice(code: str, field: str, instruction: Any, resolver: _ResolutionCache) -> str | None:
    if code == "coil-time-unit":
        choices = _UNIT_CHOICES[_KINDS[type(instruction).__name__]]
        return f"Use unit= one of {choices} and scale the preset."
    if code == "constant-out-of-range" and field in _PRESET_FIELDS:
        preset: Preset = getattr(instruction, _PRESET_FIELDS[field])
        match preset:
            case ConstArg(value=value) if value <= 0:
                return "Pass a DS tag as the preset. A register preset takes any value."
    return None


def _operands(instruction: Any) -> list[Operand]:
    """Return each argument of the call that holds the target, a timer or a preset."""
    name = type(instruction).__name__
    if name not in OUT_COIL_SIDES:
        return list(declared_operands(instruction, {"target": "target"}))
    found = [Operand(0, "target", (("target", instruction.target.tag),))]
    for side, acc, preset in OUT_COIL_SIDES[name]:
        found.append(
            Operand(f"{side}_acc", f"{side} timer", ((acc, getattr(instruction, acc).tag),))
        )
        found.append(
            Operand(
                f"{side}_preset",
                f"{side} preset",
                ((preset, operand_object(getattr(instruction, preset))),),
            )
        )
    return found


def _call(instruction: Any) -> Call:
    """Return the call of the variant as its author wrote it."""
    if type(instruction).__name__ not in OUT_COIL_SIDES:
        return immediate_call(instruction)
    return out_coil_call(instruction)


def out_variant_cell(instruction: Any, operand: str, timers: Mapping[str, str]) -> Built:
    """Build laddercodec's OutVariant for *instruction* from the operands that the export wrote.

    *operand* is the target without ``immediate()``. *timers* maps ``on_acc``,
    ``on_preset``, ``off_acc`` and ``off_preset`` to their text. A toggle has no timers.
    """
    kind = _KINDS[type(instruction).__name__]
    immediate = bool(instruction.target.immediate)
    maintained = bool(getattr(instruction, "maintained", False))
    unit = instruction.unit.name if timers else ""

    def rough() -> str:
        if not timers:
            return f"toggle(immediate({operand}))" if immediate else f"toggle({operand})"
        options = [f"{name}={text}" for name, text in timers.items()]
        options.append(f"unit={unit}")
        if maintained:
            options.append("maintained=1")
        return f"{kind}({operand},{','.join(options)})"

    # laddercodec refuses a unit that CLICK's Out dialog doesn't offer, such as Th, even
    # when its code is allowed.
    out_unit = cast(OutVariantUnit, unit)
    return build_cell(
        lambda **allow: OutVariant(
            kind,
            operand,
            unit=out_unit,
            immediate=immediate,
            maintained=maintained,
            **timers,
            **allow,
        ),
        rough,
    )


def _build(instruction: Any, exporter: Any) -> list[Any]:
    """Return laddercodec's refusals of the Out variant that the export writes."""
    # The export refuses an immediate target outside Y itself. laddercodec gets the
    # address and the flag, and refuses it in its own words.
    target: TagArg = instruction.target
    operand = render_operand(exporter, target.tag, "target", instruction)
    timers: dict[str, str] = {}
    for side, acc, preset in OUT_COIL_SIDES.get(type(instruction).__name__, ()):
        timers[f"{side}_acc"] = render_operand(
            exporter, getattr(instruction, acc).tag, acc, instruction
        )
        timers[f"{side}_preset"] = render_preset(
            exporter, getattr(instruction, preset), preset, instruction
        )
    return marked_refusals(out_variant_cell(instruction, operand, timers))


def _export_ignores_allow(refusal: Any, instruction: Any) -> bool:
    """Return True if the export refuses *refusal* even when its code is allowed."""
    return export_refuses(refusal, instruction) or immediate_target_refused(refusal, instruction)


_ON_OFF_WORDS = {
    "target": "target",
    "on_acc": "on timer",
    "on_preset": "on preset",
    "off_acc": "off timer",
    "off_preset": "off preset",
}

FAMILY = Family(
    name="out_variants",
    classes={
        "ToggleInstruction": {"target": "target"},
        "DebounceInstruction": _ON_OFF_WORDS,
        "FlasherInstruction": _ON_OFF_WORDS,
        "TimedInstruction": {
            "target": "target",
            "timer_acc": "on timer",
            "on_preset": "on preset",
        },
    },
    build=_build,
    arguments=_FIELD_ARGUMENTS,
    advice=_advice,
    timer_pairs={
        "DebounceInstruction": (("on_done", "on_acc"), ("off_done", "off_acc")),
        "FlasherInstruction": (("on_done", "on_acc"), ("off_done", "off_acc")),
        "TimedInstruction": (("timer_done", "timer_acc"),),
    },
    replaced_codes={"CLK_OUT_UNIT_UNSUPPORTED": "coil-time-unit"},
    operands=_operands,
    call_text=_call,
    export_ignores_allow=_export_ignores_allow,
)
