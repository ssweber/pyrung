"""Instruction token formatting for Click ladder export."""

from __future__ import annotations

import re
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any, Literal, NoReturn, assert_never

from pyrung.click.capabilities import single_register_fill_dest
from pyrung.click.validation.findings import (
    CLK_COPY_RANGE_NOT_CONSECUTIVE,
    RangeFault,
    RangeProblem,
    _display_address,
    range_not_consecutive_advice,
    range_not_consecutive_text,
)
from pyrung.click.validation.hardware import constant_text_past_txt
from pyrung.core.condition import Condition
from pyrung.core.copy_converters import CopyConverter
from pyrung.core.instruction.conversions import copy_source_kind
from pyrung.core.instruction.data_transfer import _plain_text_converter
from pyrung.core.instruction.operands import (
    Coil,
    ConstArg,
    ExprArg,
    PointerArg,
    PointerRangeArg,
    Preset,
    RangeArg,
    Span,
    TagArg,
    Value,
    operand_object,
)
from pyrung.core.instruction.send_receive import is_modbus_status_tag
from pyrung.core.memory_block import BlockRange
from pyrung.core.tag import TagType
from pyrung.core.validation.render import operand_name

from ._loop_items import is_own_rung, loop_item_rung
from .translator import _compact_contiguous_range, _quote


def _exported_converter(instruction: Any) -> CopyConverter | None:
    """Return the converter that the export writes with a Copy.

    CLICK saves a conversion with every Copy between TXT and a number register or
    constant, so the export writes the converter that pyrung runs. A Copy of a TXT into
    a DF exports plain, because CLICK's dialog offers no conversion there.
    """
    authored = getattr(instruction, "authored_convert", instruction.convert)
    if authored is not None:
        return authored
    converter = instruction.convert
    if converter is not None and converter.mode == "value":
        if copy_source_kind(instruction.dest) is TagType.REAL:
            return None
    return converter


def _hex_text_constant(instruction: Any) -> str | None:
    """Return the CLICK hex constant of an instruction with ``hex=``, such as ``Fh``.

    The instruction is a Copy with ``to_text(hex=...)`` or ``to_binary(hex=...)``, or a
    ``fill(..., hex=...)``. Return ``None`` for any other instruction.
    """
    converter = getattr(instruction, "convert", None)
    source = getattr(instruction, "source", None) or getattr(instruction, "value", None)
    if converter is None or not converter.hex or not isinstance(source, ConstArg):
        return None
    return hex_text_spelling(source.value, converter.hex, binary=converter.mode == "binary")


def hex_text_spelling(value: int, hex: bool | int = True, *, binary: bool = False) -> str:
    """Return the hex constant that the export writes for *value* in a Copy or Fill into TXT.

    *hex* is the instruction's ``hex=``. A count gives exactly that many digits, so an
    imported ``000Fh`` exports as ``000Fh``. With True, the export writes the fewest digits,
    with one exception. A Copy as text writes 0xE and 0x1E with a leading zero, because
    CLICK's Copy can read ``Eh`` and ``1Eh`` as reals. A Copy Binary (*binary* True) writes
    them as ``Eh`` and ``1Eh``, which laddercodec accepts there.
    """
    if not isinstance(hex, bool):
        return f"{value:0{hex}X}h"
    if not binary and value in (0xE, 0x1E):
        return f"0{value:X}h"
    return f"{value:X}h"


# ---- Instruction token mixin ----


class _InstructionMixin:
    """Render instruction objects into Click-compatible output tokens."""

    if TYPE_CHECKING:

        def _raise_issue(self, *, path: str, message: str, source: Any) -> NoReturn: ...
        def _next_marker(self) -> str: ...
        def _render_operand(
            self,
            value: Any,
            *,
            path: str,
            source: Any,
            allow_immediate: bool = False,
        ) -> str: ...
        def _render_arg(self, arg: Value | Span, *, path: str, source: Any) -> str: ...
        def _render_formula(
            self, arg: Value | Span, *, hex_mode: bool, path: str, source: Any
        ) -> str: ...
        def _render_block_range(
            self, block_range: BlockRange, *, path: str, source: Any
        ) -> str: ...
        def _render_immediate_coil(self, target: Coil, *, path: str, source: Any) -> str: ...
        def _render_network(
            self,
            conditions: list[Condition],
            items: list[Any],
            *,
            path: str,
            source: Any,
            first_marker: str,
        ) -> list[tuple[str, ...]]: ...
        def _render_sequence(self, values: Any, *, path: str, source: Any) -> str: ...
        def _render_shift_range(self, bit_range: Span, *, path: str, source: Any) -> str: ...
        def _hex_constants(
            self, mode: Literal["word", "copy", "math", "exact"] | None
        ) -> AbstractContextManager[None]: ...
        @staticmethod
        def _is_hex_bank_operand(rendered: str) -> bool: ...
        def _render_condition_sequence(
            self,
            values: tuple[Any, ...],
            *,
            path: str,
            source: Any,
        ) -> str: ...
        def _render_pattern(self, pattern: tuple[tuple[bool, ...], ...]) -> str: ...
        def _render_converter(
            self, converter: CopyConverter, instruction: Any, source_text: str, *, path: str
        ) -> str: ...
        def _render_source_rung(self, rung: Any, *, path: str) -> list[tuple[str, ...]]: ...

    def _render_forloop_instruction(
        self,
        *,
        instruction: Any,
        conditions: list[Condition],
        path: str,
    ) -> list[tuple[str, ...]]:
        if type(instruction).__name__ != "ForLoopInstruction":
            self._raise_issue(
                path=path,
                message="Internal error: expected ForLoopInstruction.",
                source=instruction,
            )

        for_kw: dict[str, str] = {}
        if getattr(instruction, "oneshot", False):
            for_kw["oneshot"] = "1"
        # forloop() lowers to: for(...) + child instructions + next().
        for_token = self._fn(
            "for",
            self._render_arg(instruction.count, path=f"{path}.count", source=instruction),
            **for_kw,
        )
        rows = self._render_network(
            conditions, [for_token], path=path, source=instruction, first_marker=self._next_marker()
        )

        for child_index, child_instruction in enumerate(instruction.body):
            child_path = f"{path}.body[{child_index}]({type(child_instruction).__name__})"
            if is_own_rung(child_instruction):
                # A conditioned body rung, or a nested loop: a rung of its own.
                rows.extend(
                    self._render_source_rung(loop_item_rung(child_instruction), path=child_path)
                )
                continue
            child_rows = self._render_network(
                [],
                [self._instruction_token(child_instruction, path=child_path)],
                path=child_path,
                source=child_instruction,
                first_marker=self._next_marker(),
            )
            child_rows.extend(self._pin_rows(child_instruction, path=child_path))
            rows.extend(child_rows)

        rows.extend(
            self._render_network(
                [],
                [self._fn("next")],
                path=f"{path}.next",
                source=instruction,
                first_marker=self._next_marker(),
            )
        )
        return rows

    def _pin_rows(self, instruction: Any, *, path: str) -> list[tuple[str, ...]]:
        pin_specs = self._pin_specs(instruction, path=path)
        rows: list[tuple[str, ...]] = []
        for pin_name, condition, pin_token in pin_specs:
            # A pin is a wire of its own, drawn from the rail below the box's rows.
            rows.extend(
                self._render_network(
                    [condition],
                    [pin_token],
                    path=f"{path}.pin[{pin_name}]",
                    source=instruction,
                    first_marker="",
                )
            )
        return rows

    def _pin_specs(self, instruction: Any, *, path: str) -> list[tuple[str, Condition, str]]:
        specs: list[tuple[str, Condition, str]] = []
        instruction_type = type(instruction).__name__

        if instruction_type == "OnDelayInstruction":
            reset_condition = getattr(instruction, "reset_condition", None)
            if reset_condition is not None:
                specs.append(("reset", reset_condition, ".reset()"))
            return specs

        if instruction_type == "CountUpInstruction":
            down_condition = getattr(instruction, "down_condition", None)
            if down_condition is not None:
                specs.append(("down", down_condition, ".down()"))
            reset_condition = getattr(instruction, "reset_condition", None)
            if reset_condition is not None:
                specs.append(("reset", reset_condition, ".reset()"))
            return specs

        if instruction_type == "CountDownInstruction":
            reset_condition = getattr(instruction, "reset_condition", None)
            if reset_condition is not None:
                specs.append(("reset", reset_condition, ".reset()"))
            return specs

        if instruction_type == "ShiftInstruction":
            clock_condition = getattr(instruction, "clock_condition", None)
            if clock_condition is not None:
                specs.append(("clock", clock_condition, ".clock()"))
            reset_condition = getattr(instruction, "reset_condition", None)
            if reset_condition is not None:
                specs.append(("reset", reset_condition, ".reset()"))
            return specs

        if instruction_type in {
            "EventDrumInstruction",
            "TimeDrumInstruction",
            "TimeEventDrumInstruction",
        }:
            reset_condition = getattr(instruction, "reset_condition", None)
            if reset_condition is not None:
                specs.append(("reset", reset_condition, ".reset()"))
            jump_condition = instruction.jump_condition
            jump_step = instruction.jump_step
            if jump_condition is not None and jump_step is not None:
                jump_value = self._render_preset(
                    jump_step, path=f"{path}.jump_step", source=instruction
                )
                specs.append(("jump", jump_condition, f".jump({jump_value})"))
            jog_condition = getattr(instruction, "jog_condition", None)
            if jog_condition is not None:
                specs.append(("jog", jog_condition, ".jog()"))
            return specs

        return specs

    def _out_variant_token(self, instruction: Any, instruction_type: str, *, path: str) -> str:
        """Render a debounce, flasher or timed coil, with each phase as its Timer's TD and preset.

        CLICK's coil names only the TD of the phase. The T of the same number comes with
        it.
        """
        if instruction_type == "TimedInstruction":
            phases = [("on", instruction.timer_acc.tag, instruction.on_preset)]
        else:
            phases = [
                ("on", instruction.on_acc.tag, instruction.on_preset),
                ("off", instruction.off_acc.tag, instruction.off_preset),
            ]
        kwargs: dict[str, str] = {}
        for side, acc, preset in phases:
            kwargs[f"{side}_acc"] = self._render_operand(
                acc, path=f"{path}.{side}_acc", source=instruction
            )
            kwargs[f"{side}_preset"] = self._render_preset(
                preset, path=f"{path}.{side}_preset", source=instruction
            )
        kwargs["unit"] = self._render_operand(
            instruction.unit, path=f"{path}.unit", source=instruction
        )
        if instruction_type == "TimedInstruction" and instruction.maintained:
            kwargs["maintained"] = "1"
        verb = {
            "DebounceInstruction": "debounce",
            "FlasherInstruction": "flasher",
            "TimedInstruction": "timed",
        }[instruction_type]
        return self._fn(
            verb,
            self._render_operand(instruction.target.tag, path=f"{path}.target", source=instruction),
            **kwargs,
        )

    def _render_preset(self, preset: Preset, *, path: str, source: Any) -> str:
        """Return a preset or a jump's step: a tag's address or the constant."""
        match preset:
            case TagArg(tag=tag):
                return self._render_operand(tag, path=path, source=source)
            case ConstArg(value=value):
                return self._render_operand(value, path=path, source=source)
            case _:
                assert_never(preset)

    def _render_presets(self, presets: tuple[Preset | None, ...], *, path: str, source: Any) -> str:
        """Return a drum's presets as a list, with ``None`` for a step that has none."""
        rendered = [
            "None"
            if preset is None
            else self._render_preset(preset, path=f"{path}[{index}]", source=source)
            for index, preset in enumerate(presets)
        ]
        return f"[{','.join(rendered)}]"

    def _single_register_fill_token(
        self, instruction: Any, tag: Any, *, path: str, oneshot_kw: dict[str, str]
    ) -> str:
        """Render a Fill of one register as the Copy that CLICK accepts in its place.

        The Copy must store what the Fill stores. The export refuses a text value of
        several characters, because it would fill several TXT. It also refuses a value
        that would need a Copy between text and a number, because that Copy converts.
        """
        value: Value = instruction.value
        text = value.value if isinstance(value, ConstArg) else None
        if isinstance(text, str) and len(text) > 1 and tag.type == TagType.CHAR:
            self._raise_issue(
                path=f"{path}.value",
                message=(
                    f"constant-out-of-range: fill({text!r}, ...) writes one register, "
                    "which CLICK takes as a Copy. A Copy of several characters fills "
                    "several TXT. Fill one character, or use copy() into the TXT you mean."
                ),
                source=instruction,
            )
        if getattr(instruction, "hex", False):
            digit = f"{operand_object(value):X}"
            self._raise_issue(
                path=f"{path}.value",
                message=(
                    "fill(..., hex=True) of one register exports as a CLICK Copy, and a Copy "
                    f'of {digit}h into TXT needs a converter. Write copy("{digit}", ...) instead.'
                ),
                source=instruction,
            )
        if _plain_text_converter(operand_object(value), tag) is not None:
            self._raise_issue(
                path=f"{path}.value",
                message=(
                    "fill() of one register exports as a CLICK Copy. A Copy between text "
                    "and a number converts the value. Use copy() with convert= to choose "
                    "the conversion."
                ),
                source=instruction,
            )
        dest = self._render_operand(tag, path=f"{path}.dest", source=instruction)
        with self._hex_constants("copy" if self._is_hex_bank_operand(dest) else None):
            source = self._render_arg(value, path=f"{path}.value", source=instruction)
        return self._fn("copy", source, dest, **oneshot_kw)

    def _range_text(
        self, value: Value | Span, *, path: str, instruction: Any
    ) -> tuple[str, RangeProblem | None]:
        """Return a Copy family range as the export writes it, and its problem, if any.

        The render writes a range that is not consecutive ascending addresses as a list,
        such as ``[DS1,DS5]``. CLICK has no list form.
        """
        text = self._render_arg(value, path=path, source=instruction)
        match value:
            case RangeArg(span=span):
                return text, self._range_problem(text, span, instruction)
            case TagArg() | PointerArg() | PointerRangeArg() | ConstArg() | ExprArg():
                return text, None
            case _:
                assert_never(value)

    def _block_range_text(
        self, span: BlockRange, *, path: str, instruction: Any
    ) -> tuple[str, RangeProblem | None]:
        """Return the range *span* as the export writes it, and its problem, if any."""
        text = self._render_block_range(span, path=path, source=instruction)
        return text, self._range_problem(text, span, instruction)

    def _range_problem(
        self, text: str, block_range: BlockRange, instruction: Any
    ) -> RangeProblem | None:
        """Return the problem of a range that the export wrote as *text*, or None."""
        if not text.startswith("["):
            return None
        addresses = [address for address in text[1:-1].split(",") if address]
        if (
            type(instruction).__name__ == "ShiftInstruction"
            and len(addresses) > 1
            and _compact_contiguous_range(addresses[::-1]) is not None
        ):
            # A shift runs down a descending run of addresses, so only a scattered range is a fault.
            return None
        fault: RangeFault
        if not addresses:
            fault = "empty"
        elif (
            getattr(block_range, "reverse_order", False)
            and len(addresses) > 1
            and _compact_contiguous_range(addresses[::-1]) is not None
        ):
            # Only a range that the author reversed gets the advice to remove .reverse().
            # A block mapped onto descending addresses gets the advice to map it again.
            fault = "descending"
        else:
            fault = "scattered"
        own = [_display_address(tag.name) for tag in block_range.tags()] == addresses
        return (operand_name(block_range), fault, addresses, own)

    def _render_run(self, value: Value | Span, *, path: str, instruction: Any) -> str:
        """Render a Copy family range, and refuse one that CLICK cannot hold as a range.

        The export refuses it even when CLK_COPY_RANGE_NOT_CONSECUTIVE is allowed, so it
        never writes a list.
        """
        text, problem = self._range_text(value, path=path, instruction=instruction)
        self._refuse_range(problem, path=path, instruction=instruction)
        return text

    def _render_block_run(self, span: BlockRange, *, path: str, instruction: Any) -> str:
        """Render the range *span*, and refuse it as :meth:`_render_run` does."""
        text, problem = self._block_range_text(span, path=path, instruction=instruction)
        self._refuse_range(problem, path=path, instruction=instruction)
        return text

    def _refuse_range(self, problem: RangeProblem | None, *, path: str, instruction: Any) -> None:
        """Refuse a range that has a *problem*, because CLICK has no list form."""
        if problem is not None:
            self._raise_issue(
                path=path,
                message=(
                    f"{CLK_COPY_RANGE_NOT_CONSECUTIVE}: "
                    f"{range_not_consecutive_text([problem])} "
                    f"{range_not_consecutive_advice([problem])}"
                ),
                source=instruction,
            )

    def _render_coil_target(self, instruction: Any, *, path: str) -> str:
        """Render a coil's target, and refuse a range that CLICK cannot hold as one.

        The export refuses a range that is not one ascending run in one bank even when
        CLK_COPY_RANGE_NOT_CONSECUTIVE is allowed, so it never writes a list. CLICK's Out,
        Set and Reset take no list.
        """
        target: Coil = instruction.target
        match target:
            case TagArg(immediate=True) | RangeArg(immediate=True):
                return self._render_immediate_coil(target, path=path, source=instruction)
            case TagArg():
                return self._render_arg(target, path=path, source=instruction)
            case RangeArg(span=span):
                text = self._render_arg(target, path=path, source=instruction)
                if text.startswith("["):
                    self._render_block_run(span, path=path, instruction=instruction)
                return text
            case _:
                assert_never(target)

    def _refuse_constant_text_past_txt(self, instruction: Any, dest: str, *, path: str) -> None:
        # CLICK's Copy refuses a constant past TXT1000 (OBJ-003). So the export refuses it,
        # even when text-past-bank is allowed.
        match = re.fullmatch(r"TXT(\d+)", dest)
        if match is None:
            return
        count = constant_text_past_txt(instruction, int(match.group(1)))
        if count is not None:
            converter = instruction.convert
            if converter is not None and converter.mode == "binary":
                what = f"is a Copy Binary that CLICK counts as {count} TXT"
            else:
                what = f"has a {count}-character constant"
            self._raise_issue(
                path=path,
                message=(
                    f"text-past-bank: copy() into {dest} {what}, which runs past TXT1000. "
                    "CLICK's Copy refuses it (OBJ-003), so this cannot be written in CLICK."
                ),
                source=instruction,
            )

    def _instruction_token(self, instruction: Any, *, path: str) -> str:
        # Dispatch by runtime type name to avoid importing all instruction classes.
        instruction_type = type(instruction).__name__
        oneshot = getattr(instruction, "oneshot", False)
        oneshot_kw: dict[str, str] = {"oneshot": "1"} if oneshot else {}

        if instruction_type == "OutInstruction":
            return self._fn(
                "out",
                self._render_coil_target(instruction, path=f"{path}.target"),
                **oneshot_kw,
            )
        if instruction_type == "ToggleInstruction":
            return self._fn(
                "toggle",
                self._render_coil_target(instruction, path=f"{path}.target"),
            )
        if instruction_type in {"DebounceInstruction", "FlasherInstruction", "TimedInstruction"}:
            return self._out_variant_token(instruction, instruction_type, path=path)
        if instruction_type == "LatchInstruction":
            return self._fn(
                "latch",
                self._render_coil_target(instruction, path=f"{path}.target"),
            )
        if instruction_type == "ResetInstruction":
            return self._fn(
                "reset",
                self._render_coil_target(instruction, path=f"{path}.target"),
            )
        if instruction_type == "CopyInstruction":
            convert_kw = {}
            converter = _exported_converter(instruction)
            # The export writes what the author passed, so an immediate() operand that
            # CLICK refuses in a Copy is refused in the words that every instruction uses.
            dest = self._render_arg(instruction.dest, path=f"{path}.dest", source=instruction)
            self._refuse_constant_text_past_txt(instruction, dest, path=f"{path}.dest")
            hex_text = _hex_text_constant(instruction)
            if hex_text is not None:
                copy_source = hex_text
            else:
                with self._hex_constants("copy" if self._is_hex_bank_operand(dest) else None):
                    copy_source = self._render_arg(
                        instruction.source, path=f"{path}.source", source=instruction
                    )
            if converter is not None:
                convert_kw["convert"] = self._render_converter(
                    converter, instruction, copy_source, path=f"{path}.convert"
                )
            return self._fn("copy", copy_source, dest, **convert_kw, **oneshot_kw)
        if instruction_type == "BlockCopyInstruction":
            convert_kw = {}
            block_source = self._render_run(
                instruction.source, path=f"{path}.source", instruction=instruction
            )
            if instruction.convert is not None:
                convert_kw["convert"] = self._render_converter(
                    instruction.convert, instruction, block_source, path=f"{path}.convert"
                )
            return self._fn(
                "blockcopy",
                block_source,
                self._render_run(instruction.dest, path=f"{path}.dest", instruction=instruction),
                **convert_kw,
                **oneshot_kw,
            )
        if instruction_type == "FillInstruction":
            single = single_register_fill_dest(instruction.dest)
            if single is not None:
                return self._single_register_fill_token(
                    instruction, single, path=path, oneshot_kw=oneshot_kw
                )
            dest = self._render_run(instruction.dest, path=f"{path}.dest", instruction=instruction)
            hex_fill = _hex_text_constant(instruction)
            if hex_fill is not None:
                return self._fn("fill", hex_fill, dest, **oneshot_kw)
            with self._hex_constants("word" if self._is_hex_bank_operand(dest) else None):
                fill_value = self._render_arg(
                    instruction.value, path=f"{path}.value", source=instruction
                )
            return self._fn("fill", fill_value, dest, **oneshot_kw)
        if instruction_type == "CalcInstruction":
            mode = instruction.mode
            # Hex-mode Math reads every constant as hex (shift counts too).
            with self._hex_constants("math" if str(mode) == "hex" else None):
                formula = self._render_formula(
                    instruction.source_expression,
                    hex_mode=str(mode) == "hex",
                    path=f"{path}.expression",
                    source=instruction,
                )
            return self._fn(
                "math",
                formula,
                self._render_operand(instruction.dest.tag, path=f"{path}.dest", source=instruction),
                mode=str(mode),
                **oneshot_kw,
            )
        if instruction_type == "SearchInstruction":
            kw: dict[str, str] = {}
            if instruction.continuous:
                kw["continuous"] = "1"
            kw.update(oneshot_kw)
            range_str = self._render_run(
                instruction.search_range,
                path=f"{path}.search_range",
                instruction=instruction,
            )
            with self._hex_constants("exact" if self._is_hex_bank_operand(range_str) else None):
                value_str = self._render_arg(
                    instruction.value, path=f"{path}.value", source=instruction
                )
            comparison = f"{range_str} {instruction.condition} {value_str}"
            return self._fn(
                "search",
                comparison,
                result=self._render_operand(
                    instruction.result.tag, path=f"{path}.result", source=instruction
                ),
                found=self._render_operand(
                    instruction.found.tag, path=f"{path}.found", source=instruction
                ),
                **kw,
            )
        if instruction_type == "PackBitsInstruction":
            return self._fn(
                "pack_bits",
                self._render_run(
                    instruction.bit_block,
                    path=f"{path}.bit_block",
                    instruction=instruction,
                ),
                self._render_arg(instruction.dest, path=f"{path}.dest", source=instruction),
                **oneshot_kw,
            )
        if instruction_type == "PackWordsInstruction":
            return self._fn(
                "pack_words",
                self._render_run(
                    instruction.word_block,
                    path=f"{path}.word_block",
                    instruction=instruction,
                ),
                self._render_arg(instruction.dest, path=f"{path}.dest", source=instruction),
                **oneshot_kw,
            )
        if instruction_type == "PackTextInstruction":
            pt_kw: dict[str, str] = {}
            if instruction.allow_whitespace:
                pt_kw["allow_whitespace"] = "1"
            pt_kw.update(oneshot_kw)
            return self._fn(
                "pack_text",
                self._render_run(
                    instruction.source_range,
                    path=f"{path}.source_range",
                    instruction=instruction,
                ),
                self._render_arg(instruction.dest, path=f"{path}.dest", source=instruction),
                **pt_kw,
            )
        if instruction_type == "UnpackToBitsInstruction":
            return self._fn(
                "unpack_to_bits",
                self._render_arg(instruction.source, path=f"{path}.source", source=instruction),
                self._render_run(
                    instruction.bit_block,
                    path=f"{path}.bit_block",
                    instruction=instruction,
                ),
                **oneshot_kw,
            )
        if instruction_type == "UnpackToWordsInstruction":
            return self._fn(
                "unpack_to_words",
                self._render_arg(instruction.source, path=f"{path}.source", source=instruction),
                self._render_run(
                    instruction.word_block,
                    path=f"{path}.word_block",
                    instruction=instruction,
                ),
                **oneshot_kw,
            )
        if instruction_type == "OnDelayInstruction":
            return self._fn(
                "on_delay",
                self._render_operand(
                    instruction.done_bit.tag,
                    path=f"{path}.done_bit",
                    source=instruction,
                ),
                self._render_operand(
                    instruction.accumulator.tag,
                    path=f"{path}.accumulator",
                    source=instruction,
                ),
                preset=self._render_preset(
                    instruction.preset, path=f"{path}.preset", source=instruction
                ),
                unit=self._render_operand(
                    instruction.unit, path=f"{path}.unit", source=instruction
                ),
            )
        if instruction_type == "OffDelayInstruction":
            return self._fn(
                "off_delay",
                self._render_operand(
                    instruction.done_bit.tag,
                    path=f"{path}.done_bit",
                    source=instruction,
                ),
                self._render_operand(
                    instruction.accumulator.tag,
                    path=f"{path}.accumulator",
                    source=instruction,
                ),
                preset=self._render_preset(
                    instruction.preset, path=f"{path}.preset", source=instruction
                ),
                unit=self._render_operand(
                    instruction.unit, path=f"{path}.unit", source=instruction
                ),
            )
        if instruction_type == "CountUpInstruction":
            return self._fn(
                "count_up",
                self._render_operand(
                    instruction.done_bit.tag,
                    path=f"{path}.done_bit",
                    source=instruction,
                ),
                self._render_operand(
                    instruction.accumulator.tag,
                    path=f"{path}.accumulator",
                    source=instruction,
                ),
                preset=self._render_preset(
                    instruction.preset, path=f"{path}.preset", source=instruction
                ),
            )
        if instruction_type == "CountDownInstruction":
            return self._fn(
                "count_down",
                self._render_operand(
                    instruction.done_bit.tag,
                    path=f"{path}.done_bit",
                    source=instruction,
                ),
                self._render_operand(
                    instruction.accumulator.tag,
                    path=f"{path}.accumulator",
                    source=instruction,
                ),
                preset=self._render_preset(
                    instruction.preset, path=f"{path}.preset", source=instruction
                ),
            )
        if instruction_type == "ShiftInstruction":
            return self._fn(
                "shift",
                self._render_shift_range(
                    instruction.bit_range,
                    path=f"{path}.bit_range",
                    source=instruction,
                ),
            )
        if instruction_type == "EventDrumInstruction":
            return self._fn(
                "event_drum",
                outputs=self._render_sequence(
                    instruction.output_tags,
                    path=f"{path}.outputs",
                    source=instruction,
                ),
                events=self._render_condition_sequence(
                    instruction.events,
                    path=f"{path}.events",
                    source=instruction,
                ),
                pattern=self._render_pattern(instruction.pattern),
                current_step=self._render_operand(
                    instruction.current_step.tag,
                    path=f"{path}.current_step",
                    source=instruction,
                ),
                completion_flag=self._render_operand(
                    instruction.completion_flag.tag,
                    path=f"{path}.completion_flag",
                    source=instruction,
                ),
            )
        if instruction_type == "TimeDrumInstruction":
            return self._fn(
                "time_drum",
                outputs=self._render_sequence(
                    instruction.output_tags,
                    path=f"{path}.outputs",
                    source=instruction,
                ),
                presets=self._render_presets(
                    instruction.presets,
                    path=f"{path}.presets",
                    source=instruction,
                ),
                unit=self._render_operand(
                    instruction.unit, path=f"{path}.unit", source=instruction
                ),
                pattern=self._render_pattern(instruction.pattern),
                current_step=self._render_operand(
                    instruction.current_step.tag,
                    path=f"{path}.current_step",
                    source=instruction,
                ),
                accumulator=self._render_operand(
                    instruction.accumulator.tag,
                    path=f"{path}.accumulator",
                    source=instruction,
                ),
                completion_flag=self._render_operand(
                    instruction.completion_flag.tag,
                    path=f"{path}.completion_flag",
                    source=instruction,
                ),
            )
        if instruction_type == "TimeEventDrumInstruction":
            # A step's blank preset or event renders as None.
            return self._fn(
                "time_event_drum",
                outputs=self._render_sequence(
                    instruction.output_tags,
                    path=f"{path}.outputs",
                    source=instruction,
                ),
                presets=self._render_presets(
                    instruction.presets,
                    path=f"{path}.presets",
                    source=instruction,
                ),
                events=self._render_condition_sequence(
                    instruction.events,
                    path=f"{path}.events",
                    source=instruction,
                ),
                unit=self._render_operand(
                    instruction.unit, path=f"{path}.unit", source=instruction
                ),
                pattern=self._render_pattern(instruction.pattern),
                current_step=self._render_operand(
                    instruction.current_step.tag,
                    path=f"{path}.current_step",
                    source=instruction,
                ),
                accumulator=self._render_operand(
                    instruction.accumulator.tag,
                    path=f"{path}.accumulator",
                    source=instruction,
                ),
                completion_flag=self._render_operand(
                    instruction.completion_flag.tag,
                    path=f"{path}.completion_flag",
                    source=instruction,
                ),
            )
        if instruction_type == "ModbusSendInstruction":
            remote_start_expr = _render_remote_start(instruction)
            target_expr = self._render_modbus_target(instruction, path)
            kwargs: dict[str, str] = dict(
                target=target_expr,
                remote_start=remote_start_expr,
                source=self._render_run(
                    instruction.source, path=f"{path}.source", instruction=instruction
                ),
            )
            kwargs.update(self._render_status_bits(instruction, "sending", path))
            if instruction.word_swap:
                kwargs["word_swap"] = "1"
            return self._fn("send", **kwargs)
        if instruction_type == "ModbusReceiveInstruction":
            remote_start_expr = _render_remote_start(instruction)
            target_expr = self._render_modbus_target(instruction, path)
            kwargs = dict(
                target=target_expr,
                remote_start=remote_start_expr,
                dest=self._render_run(
                    instruction.dest, path=f"{path}.dest", instruction=instruction
                ),
            )
            kwargs.update(self._render_status_bits(instruction, "receiving", path))
            if instruction.word_swap:
                kwargs["word_swap"] = "1"
            return self._fn("receive", **kwargs)
        if instruction_type == "CallInstruction":
            return self._fn("call", _quote(str(instruction.subroutine_name)))
        if instruction_type == "ReturnInstruction":
            return self._fn("return")
        if instruction_type == "EndInstruction":
            return self._fn("end")
        if instruction_type == "BreakInstruction":
            return self._fn("break")
        if instruction_type == "ContinueInstruction":
            return self._fn("continue")

        if instruction_type == "NopInstruction":
            return "NOP"

        if instruction_type == "RawInstruction":
            return f"raw({instruction.class_name},{instruction.fields})"

        if instruction_type == "UndecodedInstruction":
            # laddercodec's encode() refuses the marker too, so no export writes it.
            from pyrung.click.undecoded import FIX_TEXT

            self._raise_issue(
                path=path,
                message=f"{instruction.reason()} {FIX_TEXT}",
                source=instruction,
            )

        self._raise_issue(
            path=path,
            message=f"Unsupported instruction type: {instruction_type}.",
            source=instruction,
        )

    def _render_status_bits(self, instruction: Any, busy_name: str, path: str) -> dict[str, str]:
        """Return the status keyword arguments of a Send or Receive.

        If the caller did not pass a status bit, pyrung gave it a hidden tag.  The export
        leaves that bit out.
        """
        rendered: dict[str, str] = {}
        for name in (busy_name, "success", "error", "exception_response"):
            tag = getattr(instruction, name).tag
            if not is_modbus_status_tag(tag.name):
                rendered[name] = self._render_operand(
                    tag, path=f"{path}.{name}", source=instruction
                )
        return rendered

    def _render_modbus_target(self, instruction: Any, path: str) -> str:
        """Return the target constructor, with a DS device ID written as its address."""
        from pyrung.core.instruction.send_receive import ModbusRtuTarget, ModbusTcpTarget

        match instruction.device_id:
            case TagArg(tag=tag):
                device_id_text = self._render_operand(
                    tag, path=f"{path}.device_id", source=instruction
                )
            case ConstArg(value=value):
                device_id_text = str(value)
        raw_target = instruction.raw_target
        if isinstance(raw_target, ModbusRtuTarget):
            parts = [
                f"name={_quote(raw_target.name)}",
                f"com_port={_quote(raw_target.com_port)}",
                f"device_id={device_id_text}",
            ]
            return f"ModbusRtuTarget({','.join(parts)})"
        if instruction.host is None:
            verb = "send" if type(instruction).__name__ == "ModbusSendInstruction" else "receive"
            self._raise_issue(
                path=f"{path}.target",
                message=(
                    f"target={instruction.target_name!r} is only a name. A CLICK {verb}() "
                    "needs the address of its target. Give the address with ModbusTcpTarget "
                    "or ModbusRtuTarget."
                ),
                source=instruction,
            )
        parts = [
            f"name={_quote(instruction.target_name)}",
            f"ip={_quote(instruction.host)}",
            f"port={instruction.port}",
            f"device_id={device_id_text}",
        ]
        # Ethernet is CLICK's default port, so only WLAN is written.
        if isinstance(raw_target, ModbusTcpTarget) and raw_target.com_port != "ethernet":
            parts.append(f"com_port={_quote(raw_target.com_port)}")
        return f"ModbusTcpTarget({','.join(parts)})"

    def _fn(self, name: str, *args: str, **kwargs: str) -> str:
        parts = list(args)
        parts.extend(f"{k}={v}" for k, v in kwargs.items())
        if not parts:
            return f"{name}()"
        return f"{name}({','.join(parts)})"


# ---- External target / remote-start helpers ----


_984_BASES = {
    "holding": 400001,
    "input": 300001,
    "discrete_input": 100001,
    "coil": 1,
}


def _render_remote_start(instruction: object) -> str:
    """Render remote_start as a Click address string or ``ModbusAddress(...)``.

    A hex-written address stays hex. Any other address is MODBUS 984, written as CLICK
    writes it (a coil is ``17``, not ``000017``).
    """
    remote_address = getattr(instruction, "remote_address", None)
    if remote_address is not None:
        register_type = remote_address.register_type.value
        if remote_address.notation == "hex":
            return (
                f"ModbusAddress(address={remote_address.address:X}h,register_type={register_type})"
            )
        addr_984 = _984_BASES[register_type] + remote_address.address
        return f"ModbusAddress(address={addr_984})"

    bank = getattr(instruction, "bank", "")
    start = getattr(instruction, "start", 0)
    return _quote(f"{bank}{start}")


__all__ = ["_InstructionMixin"]
