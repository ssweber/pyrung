"""Specification tests for comparison sources and zero timer, counter and drum presets."""

from __future__ import annotations

from pyrung.core import (
    Block,
    Bool,
    Counter,
    Dint,
    Int,
    Physical,
    Program,
    Tag,
    TagType,
    Timer,
    copy,
    count_up,
    debounce,
    flasher,
    on_delay,
    rung,
    time_drum,
    time_event_drum,
    timed,
)
from pyrung.core.system_points import system
from pyrung.core.validation import (
    CMP_OPERAND_NO_WRITER,
    CMP_PRESET_STAYS_ZERO,
    check,
)


def _codes(program: Program, *codes: str):
    return [finding for finding in check(program, select=set(codes)) if finding.code in codes]


def _comparison_program(limit: Tag) -> Program:
    value = Int("Value", default=1, readonly=True)
    result = Bool("Result", external=True)
    with Program(strict=False) as program:
        with rung(value >= limit):
            copy(1, result)
    return program


class TestOperandNoWriter:
    def test_unwritten_operand_is_reported(self) -> None:
        limit = Int("Limit")
        findings = _codes(_comparison_program(limit), CMP_OPERAND_NO_WRITER)

        assert len(findings) == 1
        assert findings[0].severity == "advisory"
        assert findings[0].target_name == "Limit"
        assert "Limit" in findings[0].message
        assert "no ladder writer" in findings[0].message
        assert "mark it external" in findings[0].message

    def test_nonzero_default_is_clean(self) -> None:
        limit = Int("Limit", default=5)
        assert not _codes(_comparison_program(limit), CMP_OPERAND_NO_WRITER)

    def test_explicit_zero_default_is_clean(self) -> None:
        zero_constant = Int("Idle", default=0)
        assert not _codes(_comparison_program(zero_constant), CMP_OPERAND_NO_WRITER)

    def test_plain_memory_slot_without_writer_is_reported(self) -> None:
        data = Block("DS", TagType.INT, 1, 1)
        assert _codes(_comparison_program(data[1]), CMP_OPERAND_NO_WRITER)

    def test_explicit_zero_memory_slot_is_clean(self) -> None:
        data = Block("DS", TagType.INT, 1, 1)
        data.slot(1, default=0)
        assert not _codes(_comparison_program(data[1]), CMP_OPERAND_NO_WRITER)

    def test_first_scan_write_means_the_tag_has_a_writer(self) -> None:
        limit = Int("Limit")
        value = Int("Value", default=1, readonly=True)
        result = Bool("Result", external=True)
        with Program(strict=False) as program:
            with rung(system.sys.first_scan):
                copy(5, limit)
            with rung(value >= limit):
                copy(1, result)

        assert not _codes(program, CMP_OPERAND_NO_WRITER)

    def test_external_and_readonly_tags_are_declared_sources(self) -> None:
        external = Int("ExternalLimit", external=True)
        constant = Int("ZeroConstant", readonly=True)

        assert not _codes(_comparison_program(external), CMP_OPERAND_NO_WRITER)
        assert not _codes(_comparison_program(constant), CMP_OPERAND_NO_WRITER)

    def test_linked_feedback_is_a_declared_source(self) -> None:
        # A linked feedback answers its command in the field, and a harness drives it in a test.
        linked = Int("LinkedLevel", link="Result")
        assert not _codes(_comparison_program(linked), CMP_OPERAND_NO_WRITER)

    def test_system_tags_the_runtime_writes_are_declared_sources(self) -> None:
        # The runtime moves these, and the ladder can't write them.
        result = Bool("Result", external=True)
        with Program(strict=False) as program:
            with rung(system.rtc.hour >= 8):
                copy(1, result)
            with rung(system.rtc.minute < system.rtc.second):
                copy(1, result)
            with rung(system.sys.scan_counter == 5):
                copy(1, result)

        assert not _codes(program, CMP_OPERAND_NO_WRITER)

    def test_unlinked_physical_operand_is_reported(self) -> None:
        # A physical= without link= is only metadata, so nothing outside writes the tag.
        level = Int("SensedLevel", physical=Physical("SensedLevel", on_delay="100ms"))
        assert _codes(_comparison_program(level), CMP_OPERAND_NO_WRITER)

    def test_literal_zero_is_intentional(self) -> None:
        value = Int("Value", default=1, readonly=True)
        result = Bool("Result", external=True)
        with Program(strict=False) as program:
            with rung(value >= 0):
                copy(1, result)

        assert not _codes(program, CMP_OPERAND_NO_WRITER)

    def test_boolish_numeric_equality_is_clean(self) -> None:
        flag = Int("NumericFlag")
        result = Bool("BoolishResult", external=True)
        with Program(strict=False) as program:
            with rung(flag == 1):
                copy(1, result)
            with rung(flag != 0):
                copy(1, result)

        assert not _codes(program, CMP_OPERAND_NO_WRITER)

    def test_non_boolish_numeric_equality_is_still_reported(self) -> None:
        state = Int("State")
        result = Bool("StateResult", external=True)
        with Program(strict=False) as program:
            with rung(state == 7):
                copy(1, result)

        findings = _codes(program, CMP_OPERAND_NO_WRITER)
        assert [finding.target_name for finding in findings] == ["State"]


class TestPresetStaysZero:
    def test_timer_and_counter_tag_presets_are_reported(self) -> None:
        timer_preset = Int("TimerPreset")
        counter_preset = Dint("CounterPreset")
        timer = Timer.clone("Delay")
        counter = Counter.clone("Parts")
        enable = Bool("Enable", external=True)
        reset = Bool("Reset", external=True)
        with Program(strict=False) as program:
            with rung(enable):
                on_delay(timer, timer_preset)
            with rung(enable):
                count_up(counter, counter_preset).reset(reset)

        findings = _codes(program, CMP_PRESET_STAYS_ZERO)
        assert {finding.target_name for finding in findings} == {
            "TimerPreset",
            "CounterPreset",
        }
        assert all(finding.severity == "warning" for finding in findings)
        assert all("preset stays 0" in finding.message for finding in findings)
        assert "on_delay(Delay, preset=TimerPreset)" in findings[0].message

    def test_literal_zero_preset_is_intentional(self) -> None:
        timer = Timer.clone("Elapsed")
        enable = Bool("Enable", external=True)
        with Program(strict=False) as program:
            with rung(enable):
                on_delay(timer, 0)

        assert not _codes(program, CMP_PRESET_STAYS_ZERO)

    def test_written_and_external_presets_are_clean(self) -> None:
        written = Int("WrittenPreset")
        external = Int("ExternalPreset", external=True)
        written_timer = Timer.clone("WrittenDelay")
        external_timer = Timer.clone("ExternalDelay")
        enable = Bool("Enable", external=True)
        with Program(strict=False) as program:
            with rung(system.sys.first_scan):
                copy(50, written)
            with rung(enable):
                on_delay(written_timer, written)
            with rung(enable):
                on_delay(external_timer, external)

        assert not _codes(program, CMP_PRESET_STAYS_ZERO)

    def test_linked_preset_is_clean(self) -> None:
        enable = Bool("Enable", external=True)
        with Program(strict=False) as program:
            with rung(enable):
                on_delay(Timer.clone("LinkedDelay"), Int("LinkedPreset", link="Enable"))

        assert not _codes(program, CMP_PRESET_STAYS_ZERO)

    def test_system_tag_preset_is_clean(self) -> None:
        enable = Bool("Enable", external=True)
        with Program(strict=False) as program:
            with rung(enable):
                on_delay(Timer.clone("ClockDelay"), system.rtc.second)

        assert not _codes(program, CMP_PRESET_STAYS_ZERO)

    def test_matching_accumulator_comparison_is_not_reported_twice(self) -> None:
        preset = Int("Preset")
        timer = Timer.clone("Delay")
        enable = Bool("Enable", external=True)
        result = Bool("Result", external=True)
        with Program(strict=False) as program:
            with rung(enable):
                on_delay(timer, preset)
            with rung(timer.Acc >= preset):
                copy(1, result)

        findings = _codes(
            program,
            CMP_OPERAND_NO_WRITER,
            CMP_PRESET_STAYS_ZERO,
        )
        assert [finding.code for finding in findings] == [CMP_PRESET_STAYS_ZERO]


class TestDrumPresetStaysZero:
    """A drum step whose tag preset stays 0 ends on its first timing scan."""

    @staticmethod
    def _drums(first: Tag, second: Tag) -> Program:
        enable = Bool("Enable", external=True)
        reset = Bool("Reset", external=True)
        args = {
            "outputs": [Bool("A"), Bool("B")],
            "pattern": [[1, 0], [0, 1]],
            "unit": "ms",
        }
        with Program(strict=False) as program:
            with rung(system.sys.first_scan):
                copy(500, Int("Written"))
            with rung(enable):
                time_drum(
                    presets=[first, 100],
                    current_step=Int("Step1"),
                    accumulator=Int("Acc1"),
                    completion_flag=Bool("Done1"),
                    **args,
                ).reset(reset)
            with rung(enable):
                time_event_drum(
                    presets=[None, second],
                    events=[Bool("Go", external=True), None],
                    current_step=Int("Step2"),
                    accumulator=Int("Acc2"),
                    completion_flag=Bool("Done2"),
                    **args,
                ).reset(reset)
        return program

    def test_unwritten_step_presets_are_reported(self) -> None:
        findings = _codes(self._drums(Int("StepTime"), Int("OtherTime")), CMP_PRESET_STAYS_ZERO)
        assert sorted(finding.target_name for finding in findings) == ["OtherTime", "StepTime"]
        assert all(finding.severity == "warning" for finding in findings)
        assert all("the step ends at once" in finding.message for finding in findings)
        assert all(finding.message.isascii() for finding in findings)

    def test_written_and_external_step_presets_are_clean(self) -> None:
        program = self._drums(Int("Written"), Int("FromHmi", external=True))
        assert not _codes(program, CMP_PRESET_STAYS_ZERO)


class TestCoilPresetStaysZero:
    """A debounce, flasher or timed coil whose preset tag stays 0 gets the finding."""

    @staticmethod
    def _coils(on: Tag, off: Tag, pulse: Tag) -> Program:
        enable = Bool("Enable", external=True)
        with Program(strict=False) as program:
            with rung(system.sys.first_scan):
                copy(500, Int("Written"))
            with rung(enable):
                debounce(
                    Bool("Steady"), on=(Timer.clone("DebOn"), on), off=(Timer.clone("DebOff"), 5)
                )
            with rung(enable):
                flasher(
                    Bool("Beacon"),
                    on=(Timer.clone("FlashOn"), 5),
                    off=(Timer.clone("FlashOff"), off),
                )
            with rung(enable):
                timed(Bool("Horn"), Timer.clone("Pulse"), pulse)
        return program

    def test_unwritten_coil_presets_are_reported(self) -> None:
        program = self._coils(Int("OnTime"), Int("OffTime"), Int("PulseTime"))
        findings = _codes(program, CMP_PRESET_STAYS_ZERO)
        assert sorted(finding.target_name for finding in findings) == [
            "OffTime",
            "OnTime",
            "PulseTime",
        ]
        assert all(finding.severity == "warning" for finding in findings)
        lines = {finding.target_name: finding.message for finding in findings}
        assert "debounce(Steady, on=(DebOn, OnTime), off=(DebOff, 5))" in lines["OnTime"]
        assert "flasher(Beacon, on=(FlashOn, 5), off=(FlashOff, OffTime))" in lines["OffTime"]
        assert "timed(Horn, Pulse, PulseTime)" in lines["PulseTime"]
        for finding in findings:
            assert "^ preset stays 0" in finding.message
            assert f"set {finding.target_name} to the intended time" in finding.message
            assert finding.message.isascii()

    def test_written_and_external_coil_presets_are_clean(self) -> None:
        program = self._coils(Int("Written"), Int("FromHmi", external=True), Int("Written"))
        assert not _codes(program, CMP_PRESET_STAYS_ZERO)

    def test_one_preset_on_both_sides_is_reported_once(self) -> None:
        shared = Int("Shared")
        enable = Bool("Enable", external=True)
        with Program(strict=False) as program:
            with rung(enable):
                debounce(
                    Bool("Steady"),
                    on=(Timer.clone("DebOn"), shared),
                    off=(Timer.clone("DebOff"), shared),
                )
        findings = _codes(program, CMP_PRESET_STAYS_ZERO)
        assert [finding.target_name for finding in findings] == ["Shared"]

    def test_off_accumulator_comparison_is_not_reported_twice(self) -> None:
        preset = Int("OffTime")
        off = Timer.clone("DebOff")
        enable = Bool("Enable", external=True)
        with Program(strict=False) as program:
            with rung(enable):
                debounce(Bool("Steady"), on=(Timer.clone("DebOn"), 5), off=(off, preset))
            with rung(off.Acc >= preset):
                copy(1, Bool("Result", external=True))
        findings = _codes(program, CMP_OPERAND_NO_WRITER, CMP_PRESET_STAYS_ZERO)
        assert [finding.code for finding in findings] == [CMP_PRESET_STAYS_ZERO]
