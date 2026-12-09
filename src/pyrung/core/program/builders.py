from __future__ import annotations

import inspect
import os
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from pyrung.core._source import (
    _capture_source,
)
from pyrung.core.condition import (
    Condition,
)
from pyrung.core.instruction import (
    CountDownInstruction,
    CountUpInstruction,
    DebounceInstruction,
    DebugInstructionSubStep,
    EventDrumInstruction,
    FlasherInstruction,
    OffDelayInstruction,
    OnDelayInstruction,
    ShiftInstruction,
    TimedInstruction,
    TimeDrumInstruction,
    TimeEventDrumInstruction,
    ToggleInstruction,
)
from pyrung.core.instruction.advanced import _BIT_RANGE
from pyrung.core.instruction.out_variants import _PLAIN_TARGET, _TOGGLE_TARGET
from pyrung.core.instruction.utils import parse_preset
from pyrung.core.memory_block import BlockRange
from pyrung.core.structure import DoneAccUDT
from pyrung.core.tag import ImmediateRef, Tag, TagType
from pyrung.core.time_mode import normalize_unit

from .context import _require_rung_context

if TYPE_CHECKING:
    from pyrung.core.memory_block import IndirectBlockRange
    from pyrung.core.time_mode import TimeUnitStr


_ACC_TYPES = frozenset({TagType.INT, TagType.DINT})


def _extract_done_acc(instance: DoneAccUDT, func_name: str) -> tuple[Tag, Tag]:
    """Extract ``Done`` and ``Acc`` tags from a Timer/Counter instance.

    Any structured type with a ``Done`` (Bool) field and an ``Acc``
    (Int or Dint) field satisfies the structural contract.
    """
    try:
        done_bit = instance.Done
    except AttributeError:
        raise TypeError(
            f"{func_name}() requires a Timer/Counter instance with a 'Done' field, "
            f"got {instance!r}."
        ) from None
    try:
        accumulator = instance.Acc
    except AttributeError:
        raise TypeError(
            f"{func_name}() requires a Timer/Counter instance with an 'Acc' field, "
            f"got {instance!r}."
        ) from None
    if not isinstance(done_bit, Tag) or done_bit.type is not TagType.BOOL:
        raise TypeError(f"{func_name}() requires 'Done' to be a Bool tag, got {done_bit!r}.")
    if not isinstance(accumulator, Tag) or accumulator.type not in _ACC_TYPES:
        raise TypeError(
            f"{func_name}() requires 'Acc' to be an Int or Dint tag, got {accumulator!r}."
        )
    return done_bit, accumulator


def _extract_status_tags(instance: DoneAccUDT, *names: str) -> tuple[Tag | None, ...]:
    """Optionally extract status bit tags from a Timer/Counter instance.

    Returns None for any field not present (e.g. custom UDTs without EN/TT).
    """
    result: list[Tag | None] = []
    for name in names:
        tag = getattr(instance, name, None)
        if isinstance(tag, Tag) and tag.type is TagType.BOOL:
            result.append(tag)
        else:
            result.append(None)
    return tuple(result)


def _capture_rung_condition_and_source(
    func_name: str,
    *,
    source_depth: int = 3,
) -> tuple[Any, str | None, int | None]:
    """Capture current rung combined condition and source location."""
    ctx = _require_rung_context(func_name)
    ctx._assert_no_pending_required_builder(func_name)
    source_file, source_line = _capture_source(depth=source_depth)
    return ctx._rung._get_combined_condition(), source_file, source_line


def _capture_chained_method_source() -> tuple[str | None, int | None]:
    """Capture source location for a chained builder method call site.

    Walks stack frames until it finds the first frame outside this module,
    so debugger steps always anchor to user code, never builder internals.
    """
    frame = inspect.currentframe()
    if frame is None:
        return None, None

    module_file = os.path.normcase(os.path.abspath(__file__))
    try:
        current = frame.f_back
        while current is not None:
            filename = current.f_code.co_filename
            normalized = os.path.normcase(os.path.abspath(filename))
            if normalized != module_file:
                return filename, current.f_lineno
            current = current.f_back
    finally:
        del frame
    return None, None


def _coalesce_condition_args(method_name: str, conditions: tuple[Any, ...]) -> Any:
    """Return a single condition object from variadic builder arguments."""
    if not conditions:
        raise TypeError(f"{method_name}() requires at least one condition")
    if len(conditions) == 1:
        return conditions[0]
    return conditions


class _BuilderBase:
    """Shared rung/source bookkeeping for terminal instruction builders."""

    def __init__(
        self,
        *,
        func_name: str,
        source_file: str | None = None,
        source_line: int | None = None,
    ) -> None:
        self._rung = _require_rung_context(func_name)
        self._source_file = source_file
        self._source_line = source_line

    def _append_instruction(self, instruction: Any) -> None:
        """Attach source metadata and append the built instruction."""
        instruction.source_file, instruction.source_line = self._source_file, self._source_line
        self._rung._rung.add_instruction(instruction)

    def _register_required_builder(self, descriptor: str) -> None:
        self._rung._set_pending_required_builder(self, descriptor)

    def _assert_required_builder_owner(self, method_name: str) -> None:
        self._rung._assert_pending_required_builder_owner(self, method_name)

    def _resolve_required_builder(self) -> None:
        self._rung._clear_pending_required_builder(self)


class _AutoFinalizeBuilderBase(_BuilderBase):
    """Base for builders that can finalize once via explicit call or __del__."""

    def __init__(self, *, func_name: str, source_file: str | None, source_line: int | None) -> None:
        super().__init__(func_name=func_name, source_file=source_file, source_line=source_line)
        self._added = False

    def _append_once(self, instruction_factory: Callable[[], Any]) -> None:
        if self._added:
            return
        self._added = True
        self._append_instruction(instruction_factory())


class ShiftBuilder(_BuilderBase):
    """Builder for shift instruction with required .clock().reset() chaining."""

    def __init__(
        self,
        bit_range: BlockRange | IndirectBlockRange,
        data_condition: Any,
        source_file: str | None = None,
        source_line: int | None = None,
    ):
        super().__init__(func_name="shift", source_file=source_file, source_line=source_line)
        self._register_required_builder("shift(...).clock(...).reset(...)")
        self._bit_range = bit_range
        self._data_condition = data_condition
        self._clock_condition: Any = None
        self._clock_source_file: str | None = None
        self._clock_source_line: int | None = None
        self._reset_source_file: str | None = None
        self._reset_source_line: int | None = None

    def clock(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> ShiftBuilder:
        """Set the shift clock trigger condition."""
        self._assert_required_builder_owner("clock")
        self._clock_source_file, self._clock_source_line = _capture_chained_method_source()
        self._clock_condition = _coalesce_condition_args("clock", conditions)
        return self

    def reset(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> BlockRange | IndirectBlockRange:
        """Finalize the shift instruction with required reset condition."""
        self._assert_required_builder_owner("reset")
        self._reset_source_file, self._reset_source_line = _capture_chained_method_source()
        if self._clock_condition is None:
            raise RuntimeError("shift().clock(...) must be called before shift().reset(...)")

        try:
            instr = ShiftInstruction(
                bit_range=self._bit_range,
                data_condition=self._data_condition,
                clock_condition=self._clock_condition,
                reset_condition=_coalesce_condition_args("reset", conditions),
            )
            instr.debug_substeps = (
                DebugInstructionSubStep(
                    instruction_kind="Data",
                    source_file=self._source_file,
                    source_line=self._source_line,
                    eval_mode="enabled",
                    expression="Data",
                ),
                DebugInstructionSubStep(
                    instruction_kind="Clock",
                    source_file=self._clock_source_file or self._source_file,
                    source_line=self._clock_source_line or self._source_line,
                    eval_mode="condition",
                    condition=instr.clock_condition,
                ),
                DebugInstructionSubStep(
                    instruction_kind="Reset",
                    source_file=self._reset_source_file or self._source_file,
                    source_line=self._reset_source_line or self._source_line,
                    eval_mode="condition",
                    condition=instr.reset_condition,
                ),
            )
            self._append_instruction(instr)
        except Exception:
            self._resolve_required_builder()
            raise
        self._resolve_required_builder()
        return self._bit_range


def shift(bit_range: BlockRange | IndirectBlockRange) -> ShiftBuilder:
    """Shift register instruction builder.

    Data input comes from current rung power. Use .clock(...) then .reset(...)
    to finalize and add the instruction.

    Example:
        with rung(DataBit):
            shift(C.select(2, 7)).clock(ClockBit).reset(ResetBit)
    """
    # Refuse a wrong range here, before .clock() and .reset() build the instruction.
    _BIT_RANGE.parse("shift()", "bit_range", bit_range)
    data_condition, source_file, source_line = _capture_rung_condition_and_source("shift")
    return ShiftBuilder(bit_range, data_condition, source_file, source_line)


class _DrumBuilderBase(_BuilderBase):
    """Base builder for drum instructions with required reset and optional jump/jog."""

    def __init__(
        self,
        *,
        func_name: str,
        descriptor: str,
        source_file: str | None,
        source_line: int | None,
    ) -> None:
        super().__init__(func_name=func_name, source_file=source_file, source_line=source_line)
        self._register_required_builder(descriptor)
        self._instruction: (
            EventDrumInstruction | TimeDrumInstruction | TimeEventDrumInstruction | None
        ) = None
        self._reset_source_file: str | None = None
        self._reset_source_line: int | None = None
        self._jump_source_file: str | None = None
        self._jump_source_line: int | None = None
        self._jog_source_file: str | None = None
        self._jog_source_line: int | None = None

    def _assert_finalized(self, method_name: str) -> None:
        if self._instruction is None:
            raise RuntimeError(f"{method_name}() requires calling reset(...) first.")

    def _build_debug_substeps(self) -> tuple[DebugInstructionSubStep, ...]:
        self._assert_finalized("_build_debug_substeps")
        assert self._instruction is not None

        substeps: list[DebugInstructionSubStep] = [
            DebugInstructionSubStep(
                instruction_kind="Auto",
                source_file=self._source_file,
                source_line=self._source_line,
                eval_mode="enabled",
                expression="Auto",
            ),
            DebugInstructionSubStep(
                instruction_kind="Reset",
                source_file=self._reset_source_file or self._source_file,
                source_line=self._reset_source_line or self._source_line,
                eval_mode="condition",
                condition=self._instruction.reset_condition,
            ),
        ]
        if self._instruction.jump_condition is not None:
            substeps.append(
                DebugInstructionSubStep(
                    instruction_kind="Jump",
                    source_file=self._jump_source_file or self._source_file,
                    source_line=self._jump_source_line or self._source_line,
                    eval_mode="condition",
                    condition=self._instruction.jump_condition,
                )
            )
        if self._instruction.jog_condition is not None:
            substeps.append(
                DebugInstructionSubStep(
                    instruction_kind="Jog",
                    source_file=self._jog_source_file or self._source_file,
                    source_line=self._jog_source_line or self._source_line,
                    eval_mode="condition",
                    condition=self._instruction.jog_condition,
                )
            )
        return tuple(substeps)

    def _refresh_debug_substeps(self) -> None:
        self._assert_finalized("_refresh_debug_substeps")
        assert self._instruction is not None
        self._instruction.debug_substeps = self._build_debug_substeps()


class EventDrumBuilder(_DrumBuilderBase):
    def __init__(
        self,
        outputs: Sequence[Tag],
        events: Sequence[Condition | Tag],
        pattern: Sequence[Sequence[bool | int]],
        current_step: Tag,
        completion_flag: Tag,
        auto_condition: Any,
        source_file: str | None = None,
        source_line: int | None = None,
    ) -> None:
        super().__init__(
            func_name="event_drum",
            descriptor="event_drum(...).reset(...)",
            source_file=source_file,
            source_line=source_line,
        )
        self._outputs = outputs
        self._events = events
        self._pattern = pattern
        self._current_step = current_step
        self._completion_flag = completion_flag
        self._auto_condition = auto_condition

    def reset(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> EventDrumBuilder:
        self._assert_required_builder_owner("reset")
        self._reset_source_file, self._reset_source_line = _capture_chained_method_source()
        try:
            instr = EventDrumInstruction(
                outputs=self._outputs,
                events=self._events,
                pattern=self._pattern,
                current_step=self._current_step,
                completion_flag=self._completion_flag,
                auto_condition=self._auto_condition,
                reset_condition=_coalesce_condition_args("reset", conditions),
            )
            self._instruction = instr
            self._refresh_debug_substeps()
            self._append_instruction(instr)
        except Exception:
            self._resolve_required_builder()
            raise
        self._resolve_required_builder()
        return self

    def jump(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
        step: Tag | int,
    ) -> EventDrumBuilder:
        self._jump_source_file, self._jump_source_line = _capture_chained_method_source()
        self._assert_finalized("jump")
        assert self._instruction is not None
        self._instruction.set_jump(_coalesce_condition_args("jump", conditions), step)
        self._refresh_debug_substeps()
        return self

    def jog(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> EventDrumBuilder:
        self._jog_source_file, self._jog_source_line = _capture_chained_method_source()
        self._assert_finalized("jog")
        assert self._instruction is not None
        self._instruction.set_jog(_coalesce_condition_args("jog", conditions))
        self._refresh_debug_substeps()
        return self


class TimeDrumBuilder(_DrumBuilderBase):
    def __init__(
        self,
        outputs: Sequence[Tag],
        presets: Sequence[Tag | int],
        unit: str,
        pattern: Sequence[Sequence[bool | int]],
        current_step: Tag,
        accumulator: Tag,
        completion_flag: Tag,
        auto_condition: Any,
        source_file: str | None = None,
        source_line: int | None = None,
    ) -> None:
        super().__init__(
            func_name="time_drum",
            descriptor="time_drum(...).reset(...)",
            source_file=source_file,
            source_line=source_line,
        )
        self._outputs = outputs
        self._presets = presets
        self._unit = unit
        self._pattern = pattern
        self._current_step = current_step
        self._accumulator = accumulator
        self._completion_flag = completion_flag
        self._auto_condition = auto_condition

    def reset(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> TimeDrumBuilder:
        self._assert_required_builder_owner("reset")
        self._reset_source_file, self._reset_source_line = _capture_chained_method_source()
        try:
            instr = TimeDrumInstruction(
                outputs=self._outputs,
                presets=self._presets,
                unit=self._unit,
                pattern=self._pattern,
                current_step=self._current_step,
                accumulator=self._accumulator,
                completion_flag=self._completion_flag,
                auto_condition=self._auto_condition,
                reset_condition=_coalesce_condition_args("reset", conditions),
            )
            self._instruction = instr
            self._refresh_debug_substeps()
            self._append_instruction(instr)
        except Exception:
            self._resolve_required_builder()
            raise
        self._resolve_required_builder()
        return self

    def jump(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
        step: Tag | int,
    ) -> TimeDrumBuilder:
        self._jump_source_file, self._jump_source_line = _capture_chained_method_source()
        self._assert_finalized("jump")
        assert self._instruction is not None
        self._instruction.set_jump(_coalesce_condition_args("jump", conditions), step)
        self._refresh_debug_substeps()
        return self

    def jog(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> TimeDrumBuilder:
        self._jog_source_file, self._jog_source_line = _capture_chained_method_source()
        self._assert_finalized("jog")
        assert self._instruction is not None
        self._instruction.set_jog(_coalesce_condition_args("jog", conditions))
        self._refresh_debug_substeps()
        return self


class TimeEventDrumBuilder(_DrumBuilderBase):
    def __init__(
        self,
        outputs: Sequence[Tag],
        presets: Sequence[Tag | int | None],
        events: Sequence[Condition | Tag | None],
        unit: str,
        pattern: Sequence[Sequence[bool | int]],
        current_step: Tag,
        accumulator: Tag,
        completion_flag: Tag,
        auto_condition: Any,
        source_file: str | None = None,
        source_line: int | None = None,
    ) -> None:
        super().__init__(
            func_name="time_event_drum",
            descriptor="time_event_drum(...).reset(...)",
            source_file=source_file,
            source_line=source_line,
        )
        self._outputs = outputs
        self._presets = presets
        self._events = events
        self._unit = unit
        self._pattern = pattern
        self._current_step = current_step
        self._accumulator = accumulator
        self._completion_flag = completion_flag
        self._auto_condition = auto_condition

    def reset(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> TimeEventDrumBuilder:
        self._assert_required_builder_owner("reset")
        self._reset_source_file, self._reset_source_line = _capture_chained_method_source()
        try:
            instr = TimeEventDrumInstruction(
                outputs=self._outputs,
                presets=self._presets,
                events=self._events,
                unit=self._unit,
                pattern=self._pattern,
                current_step=self._current_step,
                accumulator=self._accumulator,
                completion_flag=self._completion_flag,
                auto_condition=self._auto_condition,
                reset_condition=_coalesce_condition_args("reset", conditions),
            )
            self._instruction = instr
            self._refresh_debug_substeps()
            self._append_instruction(instr)
        except Exception:
            self._resolve_required_builder()
            raise
        self._resolve_required_builder()
        return self

    def jump(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
        step: Tag | int,
    ) -> TimeEventDrumBuilder:
        self._jump_source_file, self._jump_source_line = _capture_chained_method_source()
        self._assert_finalized("jump")
        assert self._instruction is not None
        self._instruction.set_jump(_coalesce_condition_args("jump", conditions), step)
        self._refresh_debug_substeps()
        return self

    def jog(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> TimeEventDrumBuilder:
        self._jog_source_file, self._jog_source_line = _capture_chained_method_source()
        self._assert_finalized("jog")
        assert self._instruction is not None
        self._instruction.set_jog(_coalesce_condition_args("jog", conditions))
        self._refresh_debug_substeps()
        return self


def event_drum(
    *,
    outputs: Sequence[Tag],
    events: Sequence[Condition | Tag],
    pattern: Sequence[Sequence[bool | int]],
    current_step: Tag,
    completion_flag: Tag,
) -> EventDrumBuilder:
    auto_condition, source_file, source_line = _capture_rung_condition_and_source("event_drum")
    return EventDrumBuilder(
        outputs,
        events,
        pattern,
        current_step,
        completion_flag,
        auto_condition,
        source_file=source_file,
        source_line=source_line,
    )


def time_drum(
    *,
    outputs: Sequence[Tag],
    presets: Sequence[Tag | int],
    unit: TimeUnitStr = "ms",
    pattern: Sequence[Sequence[bool | int]],
    current_step: Tag,
    accumulator: Tag,
    completion_flag: Tag,
) -> TimeDrumBuilder:
    canonical_unit = normalize_unit(unit)
    auto_condition, source_file, source_line = _capture_rung_condition_and_source("time_drum")
    return TimeDrumBuilder(
        outputs,
        presets,
        canonical_unit,
        pattern,
        current_step,
        accumulator,
        completion_flag,
        auto_condition,
        source_file=source_file,
        source_line=source_line,
    )


def time_event_drum(
    *,
    outputs: Sequence[Tag],
    presets: Sequence[Tag | int | None],
    events: Sequence[Condition | Tag | None],
    unit: TimeUnitStr = "ms",
    pattern: Sequence[Sequence[bool | int]],
    current_step: Tag,
    accumulator: Tag,
    completion_flag: Tag,
) -> TimeEventDrumBuilder:
    """CLICK's Time & Event drum: each step ends when its time is up and its event is on.

    A step's preset or event may be ``None`` (event-only or time-only step), not both.
    Events are **levels**, unlike ``event_drum``'s rising edges: an event already on
    when the time comes up ends the step on that scan.  The accumulator keeps
    counting while a timed step waits for its event.
    """
    canonical_unit = normalize_unit(unit)
    auto_condition, source_file, source_line = _capture_rung_condition_and_source("time_event_drum")
    return TimeEventDrumBuilder(
        outputs,
        presets,
        events,
        canonical_unit,
        pattern,
        current_step,
        accumulator,
        completion_flag,
        auto_condition,
        source_file=source_file,
        source_line=source_line,
    )


class CountUpBuilder(_BuilderBase):
    """Builder for count_up instruction with chaining API.

    Supports optional .down() and required .reset() chaining:
        count_up(Parts, preset=100).reset(reset_tag)
        count_up(Parts, preset=50).down(down_cond).reset(reset_tag)
    """

    def __init__(
        self,
        done_bit: Tag,
        accumulator: Tag,
        preset: Tag | int,
        up_condition: Any,
        source_file: str | None = None,
        source_line: int | None = None,
        cu_bit: Tag | None = None,
        cd_bit: Tag | None = None,
    ):
        super().__init__(func_name="count_up", source_file=source_file, source_line=source_line)
        self._register_required_builder("count_up(...).reset(...)")
        self._done_bit = done_bit
        self._accumulator = accumulator
        self._preset = preset
        self._up_condition = up_condition  # From rung conditions
        self._down_condition: Any = None
        self._reset_condition: Any = None
        self._cu_bit = cu_bit
        self._cd_bit = cd_bit
        self._down_source_file: str | None = None
        self._down_source_line: int | None = None
        self._reset_source_file: str | None = None
        self._reset_source_line: int | None = None

    def down(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> CountUpBuilder:
        """Add down trigger (optional).

        Creates a bidirectional counter that increments on rung true
        and decrements on down condition true.

        Args:
            *conditions: Condition(s) for decrementing the counter.

        Returns:
            Self for chaining.
        """
        self._assert_required_builder_owner("down")
        self._down_source_file, self._down_source_line = _capture_chained_method_source()
        self._down_condition = _coalesce_condition_args("down", conditions)
        return self

    def reset(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> Tag:
        """Add reset condition (required).

        When reset condition is true, clears both done bit and accumulator.

        Args:
            *conditions: Condition(s) for resetting the counter.

        Returns:
            The done bit tag.
        """
        self._assert_required_builder_owner("reset")
        self._reset_source_file, self._reset_source_line = _capture_chained_method_source()
        self._reset_condition = _coalesce_condition_args("reset", conditions)
        try:
            # Now build and add the instruction
            instr = CountUpInstruction(
                self._done_bit,
                self._accumulator,
                self._preset,
                self._up_condition,
                self._reset_condition,
                self._down_condition,
                cu_bit=self._cu_bit,
                cd_bit=self._cd_bit,
            )
            substeps: list[DebugInstructionSubStep] = [
                DebugInstructionSubStep(
                    instruction_kind="Count Up",
                    source_file=self._source_file,
                    source_line=self._source_line,
                    eval_mode="enabled",
                    expression="Count Up",
                )
            ]
            if instr.down_condition is not None:
                substeps.append(
                    DebugInstructionSubStep(
                        instruction_kind="Count Down",
                        source_file=self._down_source_file or self._source_file,
                        source_line=self._down_source_line or self._source_line,
                        eval_mode="condition",
                        condition=instr.down_condition,
                    )
                )
            substeps.append(
                DebugInstructionSubStep(
                    instruction_kind="Reset",
                    source_file=self._reset_source_file or self._source_file,
                    source_line=self._reset_source_line or self._source_line,
                    eval_mode="condition",
                    condition=instr.reset_condition,
                )
            )
            instr.debug_substeps = tuple(substeps)
            self._append_instruction(instr)
        except Exception:
            self._resolve_required_builder()
            raise
        self._resolve_required_builder()
        return self._done_bit


class CountDownBuilder(_BuilderBase):
    """Builder for count_down instruction with chaining API.

    Supports required .reset() chaining:
        count_down(Stock, preset=-25).reset(reset_tag)
    """

    def __init__(
        self,
        done_bit: Tag,
        accumulator: Tag,
        preset: Tag | int,
        down_condition: Any,
        source_file: str | None = None,
        source_line: int | None = None,
        cu_bit: Tag | None = None,
        cd_bit: Tag | None = None,
    ):
        super().__init__(func_name="count_down", source_file=source_file, source_line=source_line)
        self._register_required_builder("count_down(...).reset(...)")
        self._done_bit = done_bit
        self._accumulator = accumulator
        self._preset = preset
        self._down_condition = down_condition  # From rung conditions
        self._reset_condition: Any = None
        self._cu_bit = cu_bit
        self._cd_bit = cd_bit
        self._reset_source_file: str | None = None
        self._reset_source_line: int | None = None

    def reset(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> Tag:
        """Add reset condition (required).

        When reset condition is true, sets the accumulator to 0 and clears
        the done bit.

        Args:
            *conditions: Condition(s) for resetting the counter.

        Returns:
            The done bit tag.
        """
        self._assert_required_builder_owner("reset")
        self._reset_source_file, self._reset_source_line = _capture_chained_method_source()
        self._reset_condition = _coalesce_condition_args("reset", conditions)
        try:
            # Now build and add the instruction
            instr = CountDownInstruction(
                self._done_bit,
                self._accumulator,
                self._preset,
                self._down_condition,
                self._reset_condition,
                cu_bit=self._cu_bit,
                cd_bit=self._cd_bit,
            )
            instr.debug_substeps = (
                DebugInstructionSubStep(
                    instruction_kind="Count Down",
                    source_file=self._source_file,
                    source_line=self._source_line,
                    eval_mode="enabled",
                    expression="Count Down",
                ),
                DebugInstructionSubStep(
                    instruction_kind="Reset",
                    source_file=self._reset_source_file or self._source_file,
                    source_line=self._reset_source_line or self._source_line,
                    eval_mode="condition",
                    condition=instr.reset_condition,
                ),
            )
            self._append_instruction(instr)
        except Exception:
            self._resolve_required_builder()
            raise
        self._resolve_required_builder()
        return self._done_bit


def count_up(
    counter: DoneAccUDT,
    preset: Tag | int,
) -> CountUpBuilder:
    """Count Up instruction (CTU).

    Creates a counter that counts the rising edges of the rung condition (as
    a CLICK does): one count each time it goes True, however long it stays
    True.  Done is True while acc >= preset.

    Example:
        Parts = Counter("Parts")
        with rung(PartSensor):
            count_up(Parts, preset=100).reset(ResetBtn)

    A box with pins: it ends its rung. Requires .reset() chaining.

    Args:
        counter: Counter instance (must have ``done`` and ``acc`` fields).
        preset: Target value (Tag or int).

    Returns:
        Builder for chaining .down() and .reset().
    """
    done_bit, accumulator = _extract_done_acc(counter, "count_up")
    # The instruction parses the preset again when it is built.  This parse refuses a
    # wrong preset at the count_up() call.
    parse_preset(preset, label="count_up() preset")
    cu_bit, cd_bit = _extract_status_tags(counter, "CU", "CD")
    up_condition, source_file, source_line = _capture_rung_condition_and_source("count_up")
    return CountUpBuilder(
        done_bit,
        accumulator,
        preset,
        up_condition,
        source_file=source_file,
        source_line=source_line,
        cu_bit=cu_bit,
        cd_bit=cd_bit,
    )


def count_down(
    counter: DoneAccUDT,
    preset: Tag | int,
) -> CountDownBuilder:
    """Count Down instruction (CTD).

    Creates a counter that counts down on the rising edges of the rung
    condition (as a CLICK does), from 0.  Done is True while acc <= preset, so
    a positive preset is done from the start; stage acc above the preset with
    ``copy()`` to count down to it.

    Example:
        Stock = Counter("Stock")
        with rung(Dispense):
            count_down(Stock, preset=-25).reset(Reload)

    A box with pins: it ends its rung. Requires .reset() chaining.

    Args:
        counter: Counter instance (must have ``done`` and ``acc`` fields).
        preset: Target value (Tag or int).

    Returns:
        Builder for chaining .reset().
    """
    done_bit, accumulator = _extract_done_acc(counter, "count_down")
    # The instruction parses the preset again when it is built.  This parse refuses a
    # wrong preset at the count_down() call.
    parse_preset(preset, label="count_down() preset")
    cu_bit, cd_bit = _extract_status_tags(counter, "CU", "CD")
    down_condition, source_file, source_line = _capture_rung_condition_and_source("count_down")
    return CountDownBuilder(
        done_bit,
        accumulator,
        preset,
        down_condition,
        source_file=source_file,
        source_line=source_line,
        cu_bit=cu_bit,
        cd_bit=cd_bit,
    )


class OnDelayBuilder(_AutoFinalizeBuilderBase):
    """Builder for on_delay instruction with optional .reset() chaining (Click-style).

    Without .reset(): TON behavior (auto-reset on rung false, shares its rung)
    With .reset(): RTON behavior (manual reset required, ends its rung)
    """

    def __init__(
        self,
        done_bit: Tag,
        accumulator: Tag,
        preset: Tag | int,
        enable_condition: Any,
        unit: str,
        source_file: str | None = None,
        source_line: int | None = None,
        en_bit: Tag | None = None,
        tt_bit: Tag | None = None,
    ):
        super().__init__(func_name="on_delay", source_file=source_file, source_line=source_line)
        self._done_bit = done_bit
        self._accumulator = accumulator
        self._preset = preset
        self._enable_condition = enable_condition
        self._unit = unit
        self._en_bit = en_bit
        self._tt_bit = tt_bit
        self._reset_condition: Any = None
        self._reset_source_file: str | None = None
        self._reset_source_line: int | None = None

    def reset(
        self,
        *conditions: Condition | Tag | tuple[Condition | Tag, ...] | list[Condition | Tag],
    ) -> Tag:
        """Add reset condition (makes timer retentive - RTON).

        When reset condition is true, clears both done bit and accumulator.

        Args:
            *conditions: Condition(s) for resetting the timer.

        Returns:
            The done bit tag.
        """
        self._reset_source_file, self._reset_source_line = _capture_chained_method_source()
        self._reset_condition = _coalesce_condition_args("reset", conditions)
        self._finalize()
        return self._done_bit

    def _finalize(self) -> None:
        """Build and add the instruction to the rung."""

        def _build_instruction() -> OnDelayInstruction:
            instr = OnDelayInstruction(
                self._done_bit,
                self._accumulator,
                self._preset,
                self._enable_condition,
                self._reset_condition,
                self._unit,
                en_bit=self._en_bit,
                tt_bit=self._tt_bit,
            )
            if instr.reset_condition is not None:
                instr.debug_substeps = (
                    DebugInstructionSubStep(
                        instruction_kind="Enable",
                        source_file=self._source_file,
                        source_line=self._source_line,
                        eval_mode="enabled",
                        expression="Enable",
                    ),
                    DebugInstructionSubStep(
                        instruction_kind="Reset",
                        source_file=self._reset_source_file or self._source_file,
                        source_line=self._reset_source_line or self._source_line,
                        eval_mode="condition",
                        condition=instr.reset_condition,
                    ),
                )
            return instr

        self._append_once(_build_instruction)

    def __del__(self) -> None:
        """Finalize on garbage collection if not explicitly called."""
        # This handles the case where .reset() is not called (TON behavior)
        self._finalize()


class OffDelayBuilder(_AutoFinalizeBuilderBase):
    """Builder for off_delay instruction (TOF behavior, Click-style).

    Auto-resets when re-enabled.
    """

    def __init__(
        self,
        done_bit: Tag,
        accumulator: Tag,
        preset: Tag | int,
        enable_condition: Any,
        unit: str,
        source_file: str | None = None,
        source_line: int | None = None,
        en_bit: Tag | None = None,
        tt_bit: Tag | None = None,
    ):
        super().__init__(func_name="off_delay", source_file=source_file, source_line=source_line)
        self._done_bit = done_bit
        self._accumulator = accumulator
        self._preset = preset
        self._enable_condition = enable_condition
        self._unit = unit
        self._en_bit = en_bit
        self._tt_bit = tt_bit

    def _finalize(self) -> None:
        """Build and add the instruction to the rung."""
        self._append_once(
            lambda: OffDelayInstruction(
                self._done_bit,
                self._accumulator,
                self._preset,
                self._enable_condition,
                self._unit,
                en_bit=self._en_bit,
                tt_bit=self._tt_bit,
            )
        )

    def __del__(self) -> None:
        """Finalize on garbage collection if not explicitly called."""
        self._finalize()


def on_delay(
    timer: DoneAccUDT,
    preset: Tag | int,
    unit: TimeUnitStr = "ms",
) -> OnDelayBuilder:
    """On-Delay Timer instruction (TON/RTON).

    Accumulates time while rung is true.

    Example:
        Warmup = Timer("Warmup")
        with rung(MotorRunning):
            on_delay(Warmup, preset=5000)                 # TON keyword
            on_delay(Warmup, 5000)                        # TON positional
            on_delay(Warmup, 5, "s")                      # TON 5 seconds
            on_delay(Warmup, preset=5000).reset(ResetBtn) # RTON

    Without .reset(), this is TON and remains composable in-rung.
    With .reset(), this is RTON, a box with pins, and it ends its rung.

    Args:
        timer: Timer instance (must have ``done`` and ``acc`` fields).
        preset: Target value in time units (Tag or int).
        unit: Time unit for accumulator (default: ``"ms"``).
            Accepts ``"ms"``, ``"sec"``, ``"min"``, ``"hour"``, ``"day"``
            and their variants (see :func:`normalize_unit`).

    Returns:
        Builder for optional .reset() chaining.
    """
    canonical_unit = normalize_unit(unit)
    done_bit, accumulator = _extract_done_acc(timer, "on_delay")
    # The instruction parses the preset again when it is built.  This parse refuses a
    # wrong preset at the on_delay() call.
    parse_preset(preset, label="on_delay() preset")
    en_bit, tt_bit = _extract_status_tags(timer, "EN", "TT")
    enable_condition, source_file, source_line = _capture_rung_condition_and_source("on_delay")
    return OnDelayBuilder(
        done_bit,
        accumulator,
        preset,
        enable_condition,
        canonical_unit,
        source_file=source_file,
        source_line=source_line,
        en_bit=en_bit,
        tt_bit=tt_bit,
    )


def off_delay(
    timer: DoneAccUDT,
    preset: Tag | int,
    unit: TimeUnitStr = "ms",
) -> OffDelayBuilder:
    """Off-Delay Timer instruction (TOF).

    Done bit is True while enabled. After disable, counts until preset,
    then done bit goes False. Auto-resets when re-enabled.

    Example:
        Coast = Timer("Coast")
        with rung(MotorCommand):
            off_delay(Coast, preset=10000)
            off_delay(Coast, 10, "s")       # 10 seconds

    Off-delay timers are composable in-rung (no pins, so they share their rung).

    Args:
        timer: Timer instance (must have ``done`` and ``acc`` fields).
        preset: Delay time in time units (Tag or int).
        unit: Time unit for accumulator (default: ``"ms"``).
            Accepts ``"ms"``, ``"sec"``, ``"min"``, ``"hour"``, ``"day"``
            and their variants (see :func:`normalize_unit`).

    Returns:
        Builder for the off_delay instruction.
    """
    canonical_unit = normalize_unit(unit)
    done_bit, accumulator = _extract_done_acc(timer, "off_delay")
    # The instruction parses the preset again when it is built.  This parse refuses a
    # wrong preset at the off_delay() call.
    parse_preset(preset, label="off_delay() preset")
    en_bit, tt_bit = _extract_status_tags(timer, "EN", "TT")
    enable_condition, source_file, source_line = _capture_rung_condition_and_source("off_delay")
    return OffDelayBuilder(
        done_bit,
        accumulator,
        preset,
        enable_condition,
        canonical_unit,
        source_file=source_file,
        source_line=source_line,
        en_bit=en_bit,
        tt_bit=tt_bit,
    )


# Each out-variant builder refuses a bad target before it reads the timers or the rung, so
# a call with two errors names the target.  ``__init__`` parses the target again, for an
# instruction built by hand.


def _out_phase(
    phase: Any, func_name: str, side: str, *, preset_label: str | None = None
) -> tuple[Tag, Tag, Tag | int] | None:
    """Unpack an ``(timer, preset)`` phase into its Done, Acc and preset.

    *preset_label* names the preset in an error when the caller's argument is not
    called ``{side}=``.
    """
    if phase is None:
        return None
    if not isinstance(phase, tuple) or len(phase) != 2:
        raise TypeError(f"{func_name}() {side}= takes (timer, preset), got {phase!r}.")
    timer, preset = phase
    done_bit, accumulator = _extract_done_acc(timer, func_name)
    parse_preset(preset, label=preset_label or f"{func_name}() {side} preset")
    return done_bit, accumulator, preset


def _distinct_phases(
    on: tuple[Tag, Tag, Tag | int] | None,
    off: tuple[Tag, Tag, Tag | int] | None,
    func_name: str,
) -> None:
    if on is not None and off is not None and on[1].name == off[1].name:
        raise ValueError(f"{func_name}() on= and off= need two different timers.")


def toggle(target: Tag | ImmediateRef) -> Tag | ImmediateRef:
    """Toggle coil (CLICK Out with Toggle).

    Inverts the target on each OFF->ON transition of the rung and keeps its
    value while the rung is false.

    Example:
        with rung(PushButton):
            toggle(Light)
            toggle(Y[1].immediate)
    """
    _TOGGLE_TARGET.parse("toggle()", "target", target)
    enable_condition, source_file, source_line = _capture_rung_condition_and_source("toggle")
    instruction = ToggleInstruction(target, enable_condition)
    instruction.source_file, instruction.source_line = source_file, source_line
    _require_rung_context("toggle")._rung.add_instruction(instruction)
    return target


def debounce(
    target: Tag,
    *,
    on: tuple[DoneAccUDT, Tag | int],
    off: tuple[DoneAccUDT, Tag | int],
    unit: TimeUnitStr = "ms",
) -> Tag:
    """Debounce coil (CLICK Out, Debounce).

    The target follows the rung once the rung has held steady: it turns on
    after the rung has been true for the ``on`` time and off after it has been
    false for the ``off`` time.  CLICK requires both sides.

    Example:
        FullOn = Timer("FullOn")
        FullOff = Timer("FullOff")
        with rung(LevelSwitch):
            debounce(TankFull, on=(FullOn, 500), off=(FullOff, 200))

    Args:
        target: Bool tag driven by the coil.
        on: ``(timer, preset)`` for the on side.
        off: ``(timer, preset)`` for the off side.
        unit: Time unit for both presets (default ``"ms"``).
    """
    _PLAIN_TARGET.parse("debounce()", "target", target)
    on_phase = _out_phase(on, "debounce", "on")
    off_phase = _out_phase(off, "debounce", "off")
    if on_phase is None or off_phase is None:
        raise ValueError("debounce() needs both on=(timer, preset) and off=(timer, preset).")
    _distinct_phases(on_phase, off_phase, "debounce")
    canonical_unit = normalize_unit(unit)
    enable_condition, source_file, source_line = _capture_rung_condition_and_source("debounce")
    instruction = DebounceInstruction(
        target,
        on_done=on_phase[0],
        on_acc=on_phase[1],
        on_preset=on_phase[2],
        off_done=off_phase[0],
        off_acc=off_phase[1],
        off_preset=off_phase[2],
        unit=canonical_unit,
        enable_condition=enable_condition,
    )
    instruction.source_file, instruction.source_line = source_file, source_line
    _require_rung_context("debounce")._rung.add_instruction(instruction)
    return target


def flasher(
    target: Tag,
    *,
    on: tuple[DoneAccUDT, Tag | int],
    off: tuple[DoneAccUDT, Tag | int],
    unit: TimeUnitStr = "ms",
) -> Tag:
    """Flasher coil (CLICK Out, Flasher).

    While the rung is true the target alternates: on for the ``on`` time, then
    off for the ``off`` time, starting with the on phase.  The rung going false
    turns it off at once.

    Example:
        BeaconOn = Timer("BeaconOn")
        BeaconOff = Timer("BeaconOff")
        with rung(Alarm):
            flasher(Beacon, on=(BeaconOn, 500), off=(BeaconOff, 500))

    Args:
        target: Bool tag driven by the coil.
        on: ``(timer, preset)`` for the on phase.
        off: ``(timer, preset)`` for the off phase.
        unit: Time unit for both presets (default ``"ms"``).
    """
    _PLAIN_TARGET.parse("flasher()", "target", target)
    on_phase = _out_phase(on, "flasher", "on")
    off_phase = _out_phase(off, "flasher", "off")
    if on_phase is None or off_phase is None:
        raise ValueError("flasher() needs both on=(timer, preset) and off=(timer, preset).")
    _distinct_phases(on_phase, off_phase, "flasher")
    canonical_unit = normalize_unit(unit)
    enable_condition, source_file, source_line = _capture_rung_condition_and_source("flasher")
    instruction = FlasherInstruction(
        target,
        on_done=on_phase[0],
        on_acc=on_phase[1],
        on_preset=on_phase[2],
        off_done=off_phase[0],
        off_acc=off_phase[1],
        off_preset=off_phase[2],
        unit=canonical_unit,
        enable_condition=enable_condition,
    )
    instruction.source_file, instruction.source_line = source_file, source_line
    _require_rung_context("flasher")._rung.add_instruction(instruction)
    return target


def timed(
    target: Tag,
    timer: DoneAccUDT,
    preset: Tag | int,
    unit: TimeUnitStr = "ms",
    *,
    maintained: bool = False,
) -> Tag:
    """Timed coil (CLICK Out, Timed).

    A rung edge turns the target on for ``preset``.  Not maintained, it then
    goes off even if the rung is still true, and the next pulse needs the rung
    to go false and true again.  Maintained, it stays on for at least
    ``preset`` and then follows the rung.

    Example:
        HornTimer = Timer("HornTimer")
        LampTimer = Timer("LampTimer")
        with rung(CallButton):
            timed(Horn, HornTimer, 1000)
            timed(Lamp, LampTimer, 3, "sec", maintained=True)

    Args:
        target: Bool tag driven by the coil.
        timer: Timer instance that times the on time.
        preset: On time in ``unit`` (Tag or int).
        unit: Time unit (default ``"ms"``).
        maintained: Keep the target on while the rung stays true after the on time.
    """
    _PLAIN_TARGET.parse("timed()", "target", target)
    phase = _out_phase((timer, preset), "timed", "on", preset_label="timed() preset")
    assert phase is not None
    canonical_unit = normalize_unit(unit)
    enable_condition, source_file, source_line = _capture_rung_condition_and_source("timed")
    instruction = TimedInstruction(
        target,
        timer_done=phase[0],
        timer_acc=phase[1],
        on_preset=phase[2],
        unit=canonical_unit,
        maintained=bool(maintained),
        enable_condition=enable_condition,
    )
    instruction.source_file, instruction.source_line = source_file, source_line
    _require_rung_context("timed")._rung.add_instruction(instruction)
    return target
