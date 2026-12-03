"""Tests for core system points runtime and namespaces."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from pyrung.core import (
    PLC,
    Block,
    Bool,
    Int,
    Program,
    TagType,
    TimeMode,
    copy,
    fall,
    latch,
    math,
    out,
    rise,
    rung,
    system,
    to_binary,
    to_value,
)


def _resolved(runner: PLC, tag_name: str):
    found, value = runner.debug.system_runtime.resolve(tag_name, runner.current_state)
    assert found is True
    return value


def test_system_namespace_shape_and_names():
    assert system.sys.first_scan.name == "sys.first_scan"
    assert system.sys.battery_present.name == "sys.battery_present"
    assert system.sys.scan_counter.name == "sys.scan_counter"
    assert system.fault.division_error.name == "fault.division_error"
    assert system.rtc.apply_time.name == "rtc.apply_time"
    assert system.firmware.main_ver_low.name == "firmware.main_ver_low"
    assert system.storage.sd.eject_cmd.name == "storage.sd.eject_cmd"
    assert system.storage.sd.delete_all_cmd.name == "storage.sd.delete_all_cmd"
    assert system.storage.sd.ready.name == "storage.sd.ready"
    assert system.storage.sd.write_status.name == "storage.sd.write_status"
    assert system.storage.sd.error.name == "storage.sd.error"
    assert system.storage.sd.error_code.name == "storage.sd.error_code"


def test_storage_sd_status_defaults():
    runner = PLC(logic=[])

    assert _resolved(runner, system.storage.sd.ready.name) is True
    assert _resolved(runner, system.storage.sd.write_status.name) is False
    assert _resolved(runner, system.storage.sd.error.name) is False
    assert _resolved(runner, system.storage.sd.error_code.name) == 0

    runner.step()
    assert _resolved(runner, system.storage.sd.ready.name) is True
    assert _resolved(runner, system.storage.sd.write_status.name) is False
    assert _resolved(runner, system.storage.sd.error.name) is False
    assert _resolved(runner, system.storage.sd.error_code.name) == 0


def test_battery_present_is_read_only_and_defaults_true():
    runner = PLC(logic=[])

    assert _resolved(runner, system.sys.battery_present.name) is True

    with pytest.raises(ValueError, match="read-only system point"):
        runner.patch({system.sys.battery_present.name: False})


def test_set_battery_present_updates_resolved_value():
    runner = PLC(logic=[])

    runner.battery_present = False
    assert _resolved(runner, system.sys.battery_present.name) is False

    runner.battery_present = True
    assert _resolved(runner, system.sys.battery_present.name) is True


def test_derived_points_always_on_first_scan_scan_clock_and_fixed_mode(runner_factory):
    first_scan_latched = Bool("FirstScanLatched")
    clock_value = Bool("ScanClockValue")
    fixed_mode_value = Bool("FixedModeValue")

    with Program() as program:
        with rung(system.sys.first_scan):
            out(first_scan_latched)
        with rung():
            copy(system.sys.scan_clock_toggle, clock_value)
        with rung():
            copy(system.sys.fixed_scan_mode, fixed_mode_value)

    runner = runner_factory(program)

    # SC3 is on when SD9 is even, the first scan's 0 included (measured on a CLICK).
    runner.step()
    assert runner.current_state.tags["FirstScanLatched"] is True
    assert runner.current_state.tags["ScanClockValue"] is True
    assert runner.current_state.tags["FixedModeValue"] is True

    runner.step()
    assert runner.current_state.tags["FirstScanLatched"] is False
    assert runner.current_state.tags["ScanClockValue"] is False


def test_clock_rise_fall_edge_detect_not_level():
    """rise()/fall() on a periodic system clock fire once per edge, not every
    scan the clock holds its level.

    sys.clock_1s is resolved on read and never stored, so its previous-scan
    value must still be snapshotted for edge detection; otherwise rise() sees
    a constant-False previous and collapses into the clock's level (firing on
    every True scan instead of only the 0->1 transition).
    """
    rises = Int("Rises")
    falls = Int("Falls")
    with Program() as program:
        with rung(rise(system.sys.clock_1s)):
            math(rises + 1, rises)
        with rung(fall(system.sys.clock_1s)):
            math(falls + 1, falls)

    runner = PLC(program, dt=0.010)
    runner.step()
    for _ in range(330):  # ~3.3 s; clock_1s has a 0.5 s half-period
        runner.step()

    # Three rising edges (~0.5, 1.5, 2.5 s) and three falling (~1.0, 2.0, 3.0).
    # The pre-fix level behavior would give ~150 (one per True scan).
    assert runner.current_state.tags["Rises"] == 3
    assert runner.current_state.tags["Falls"] == 3


def test_scan_counter_and_scan_min_max_stats_update():
    runner = PLC(logic=[], dt=0.1)

    runner.step()
    assert _resolved(runner, system.sys.scan_counter.name) == 1
    assert runner.current_state.tags["sys.scan_time_min_ms"] == 100
    assert runner.current_state.tags["sys.scan_time_max_ms"] == 100

    runner._set_time_mode(TimeMode.FIXED_STEP, dt=0.25)
    runner.step()
    assert _resolved(runner, system.sys.scan_counter.name) == 2
    assert runner.current_state.tags["sys.scan_time_min_ms"] == 100
    assert runner.current_state.tags["sys.scan_time_max_ms"] == 250
    assert _resolved(runner, system.sys.scan_time_current_ms.name) == 250


def test_scan_counter_is_derived_from_scan_id():
    runner = PLC(logic=[], dt=0.1)

    for _ in range(50):
        runner.step()
        assert (
            _resolved(runner, system.sys.scan_counter.name) == runner.current_state.scan_id % 32768
        )
    assert "sys.scan_counter" not in runner.current_state.tags


def test_scan_counter_wraps_at_32768():
    runner = PLC(logic=[], dt=0.001)

    for _ in range(32767):
        runner.step()
    assert _resolved(runner, system.sys.scan_counter.name) == 32767

    runner.step()
    assert _resolved(runner, system.sys.scan_counter.name) == 0

    runner.step()
    assert _resolved(runner, system.sys.scan_counter.name) == 1


def test_sys_dt_reports_scan_period_as_real_seconds():
    from pyrung.core.system_points import (
        READ_ONLY_SYSTEM_TAG_NAMES,
        SYSTEM_TAGS_BY_NAME,
        WRITABLE_SYSTEM_TAG_NAMES,
    )

    runner = PLC(logic=[], dt=0.02)

    assert SYSTEM_TAGS_BY_NAME["sys.dt"].type == TagType.REAL
    assert "sys.dt" in READ_ONLY_SYSTEM_TAG_NAMES
    assert "sys.dt" not in WRITABLE_SYSTEM_TAG_NAMES

    # Resolves to the run's scan period, before and after a step, as a float.
    assert _resolved(runner, system.sys.dt.name) == pytest.approx(0.02)
    runner.step()
    assert _resolved(runner, system.sys.dt.name) == pytest.approx(0.02)
    assert isinstance(_resolved(runner, system.sys.dt.name), float)


def test_sys_dt_reflects_fold_dt_override_during_macro_skip():
    # A time fold jumps N scans by setting a single inflated dt for the next
    # scan; ``sys.dt`` must report that inflated dt so a plant Math rung reading
    # it (``Fb += rate*dt``) advances by the full N-scan amount for free.
    runner = PLC(logic=[], dt=0.01)
    runner.step()
    assert _resolved(runner, system.sys.dt.name) == pytest.approx(0.01)

    runner._dt_override_for_next_scan = 0.01 * 50
    runner.step()
    assert _resolved(runner, system.sys.dt.name) == pytest.approx(0.5)

    # Override is one-shot: the next scan is back to the normal period.
    runner.step()
    assert _resolved(runner, system.sys.dt.name) == pytest.approx(0.01)


def test_sys_dt_is_read_only_to_user_logic():
    with Program() as program:
        with rung():
            copy(0.5, system.sys.dt)
    runner = PLC(logic=program)
    with pytest.raises(ValueError, match="read-only system point"):
        runner.step()


def test_scan_clock_toggle_derived_edge_rise(runner_factory):
    flag = Bool("Flag")

    with Program() as program:
        with rung(rise(system.sys.scan_clock_toggle)):
            latch(flag)

    runner = runner_factory(program)

    runner.step()  # scan 0: toggle=True, rises from the off edge memory starts with
    assert runner.current_state.tags["Flag"] is True
    runner.patch({"Flag": False})

    runner.step()  # scan 1: toggle=False, no rise
    assert runner.current_state.tags["Flag"] is False

    runner.step()  # scan 2: toggle=True, rise
    assert runner.current_state.tags["Flag"] is True


def test_scan_clock_toggle_derived_edge_fall(runner_factory):
    flag = Bool("Flag")

    with Program() as program:
        with rung(fall(system.sys.scan_clock_toggle)):
            latch(flag)

    runner = runner_factory(program)

    runner.step()  # scan 0: toggle=True, no fall
    assert runner.current_state.tags.get("Flag") is not True

    runner.step()  # scan 1: toggle=False, fall
    assert runner.current_state.tags["Flag"] is True
    runner.patch({"Flag": False})

    runner.step()  # scan 2: toggle=True, no fall
    assert runner.current_state.tags["Flag"] is False

    runner.step()  # scan 3: toggle=False, fall
    assert runner.current_state.tags["Flag"] is True


def test_scan_clock_toggle_derived_edge_alternates(runner_factory):
    rise_count = Int("RiseCount")
    fall_count = Int("FallCount")

    with Program() as program:
        with rung(rise(system.sys.scan_clock_toggle)):
            math(rise_count + 1, rise_count)
        with rung(fall(system.sys.scan_clock_toggle)):
            math(fall_count + 1, fall_count)

    runner = runner_factory(program)

    for _ in range(10):
        runner.step()

    # Scans 0..9: on at 0, 2, 4, 6, 8 (each a rise, scan 0's too), off at 1, 3, 5, 7, 9.
    assert runner.current_state.tags["RiseCount"] == 5
    assert runner.current_state.tags["FallCount"] == 5


def test_rtc_fields_derive_from_set_rtc_anchor():
    runner = PLC(logic=[])
    runner.set_rtc(datetime(2026, 3, 5, 6, 7, 8))

    assert _resolved(runner, system.rtc.year4.name) == 2026
    assert _resolved(runner, system.rtc.year2.name) == 26
    assert _resolved(runner, system.rtc.month.name) == 3
    assert _resolved(runner, system.rtc.day.name) == 5
    assert _resolved(runner, system.rtc.hour.name) == 6
    assert _resolved(runner, system.rtc.minute.name) == 7
    assert _resolved(runner, system.rtc.second.name) == 8


def test_rtc_fixed_step_advances_deterministically_with_simulation_time():
    runner = PLC(logic=[], dt=0.001)
    base = datetime(2026, 3, 5, 6, 7, 8)
    runner.set_rtc(base)

    runner.run(cycles=1000)

    rtc_now = runner.debug.system_runtime._rtc_now(runner.current_state)
    assert (rtc_now - base).total_seconds() == pytest.approx(1.0)


@pytest.mark.parametrize("kw", [{"dt": 0.1}, {"realtime": True}])
def test_rtc_apply_date_updates_current_date_in_all_time_modes(kw: dict):
    runner = PLC(logic=[], **kw)
    runner.set_rtc(datetime(2026, 1, 15, 10, 20, 30))

    runner.patch(
        {
            system.rtc.new_year4.name: 2030,
            system.rtc.new_month.name: 4,
            system.rtc.new_day.name: 10,
            system.rtc.apply_date.name: True,
        }
    )
    runner.step()
    runner.step()

    assert _resolved(runner, system.rtc.year4.name) == 2030
    assert _resolved(runner, system.rtc.month.name) == 4
    assert _resolved(runner, system.rtc.day.name) == 10
    assert runner.current_state.tags[system.rtc.apply_date.name] is False
    assert runner.current_state.tags[system.rtc.apply_date_error.name] is False


@pytest.mark.parametrize("kw", [{"dt": 0.1}, {"realtime": True}])
def test_rtc_apply_time_updates_current_time_in_all_time_modes(kw: dict):
    runner = PLC(logic=[], **kw)
    runner.set_rtc(datetime(2026, 1, 15, 10, 20, 30))

    runner.patch(
        {
            system.rtc.new_hour.name: 23,
            system.rtc.new_minute.name: 59,
            system.rtc.new_second.name: 58,
            system.rtc.apply_time.name: True,
        }
    )
    runner.step()
    runner.step()

    assert _resolved(runner, system.rtc.hour.name) == 23
    assert _resolved(runner, system.rtc.minute.name) == 59
    assert _resolved(runner, system.rtc.second.name) == 58
    assert runner.current_state.tags[system.rtc.apply_time.name] is False
    assert runner.current_state.tags[system.rtc.apply_time_error.name] is False


def test_rtc_invalid_date_sets_error_status_for_single_scan():
    runner = PLC(logic=[])
    runner.set_rtc(datetime(2026, 1, 15, 10, 20, 30))
    runner.patch(
        {
            system.rtc.new_year4.name: 2030,
            system.rtc.new_month.name: 13,
            system.rtc.new_day.name: 10,
            system.rtc.apply_date.name: True,
        }
    )
    runner.step()
    runner.step()
    assert runner.current_state.tags[system.rtc.apply_date_error.name] is True
    assert runner.current_state.tags[system.rtc.apply_date.name] is False

    runner.step()
    assert runner.current_state.tags[system.rtc.apply_date_error.name] is False


def test_rtc_shift_changeover_example_at_fixed_step():
    runner = PLC(logic=[], dt=0.1)
    runner.set_rtc(datetime(2026, 3, 5, 6, 59, 50))

    runner.run(cycles=100)

    assert _resolved(runner, system.rtc.hour.name) == 7
    assert _resolved(runner, system.rtc.minute.name) == 0
    assert _resolved(runner, system.rtc.second.name) == 0


def test_rtc_values_are_not_stored_in_state_memory():
    runner = PLC(logic=[], dt=0.1)
    runner.set_rtc(datetime(2026, 1, 15, 10, 20, 30))
    runner.patch(
        {
            system.rtc.new_hour.name: 8,
            system.rtc.new_minute.name: 0,
            system.rtc.new_second.name: 0,
            system.rtc.apply_time.name: True,
        }
    )
    runner.step()
    runner.step()

    assert "_sys.rtc.offset" not in runner.current_state.memory


def test_read_only_system_points_reject_logic_and_patch_writes(runner_factory):
    with Program() as program:
        with rung():
            out(system.sys.always_on)
    runner = runner_factory(program)

    with pytest.raises(ValueError, match="read-only system point"):
        runner.step()

    with pytest.raises(ValueError, match="read-only system point"):
        runner.patch({system.sys.always_on.name: False})


def test_storage_sd_read_only_status_points_reject_logic_patch_and_force(runner_factory):
    with Program() as program:
        with rung():
            out(system.storage.sd.ready)
    runner = runner_factory(program)

    with pytest.raises(ValueError, match="read-only system point"):
        runner.step()

    with pytest.raises(ValueError, match="read-only system point"):
        runner.patch({system.storage.sd.ready.name: False})

    with pytest.raises(ValueError, match="read-only system point"):
        runner.patch({system.storage.sd.write_status.name: True})

    with pytest.raises(ValueError, match="read-only system point"):
        runner.patch({system.storage.sd.error.name: True})

    with pytest.raises(ValueError, match="read-only system point"):
        runner.patch({system.storage.sd.error_code.name: 1})

    with pytest.raises(ValueError, match="read-only system point"):
        runner.force(system.storage.sd.error, True)


def test_storage_sd_commands_auto_clear_and_pulse_write_status():
    runner = PLC(logic=[])
    runner.patch(
        {
            system.storage.sd.eject_cmd.name: True,
            system.storage.sd.delete_all_cmd.name: True,
        }
    )

    runner.step()
    assert runner.current_state.tags[system.storage.sd.eject_cmd.name] is True
    assert runner.current_state.tags[system.storage.sd.delete_all_cmd.name] is True
    assert _resolved(runner, system.storage.sd.write_status.name) is False

    runner.step()
    assert runner.current_state.tags[system.storage.sd.eject_cmd.name] is False
    assert runner.current_state.tags[system.storage.sd.delete_all_cmd.name] is False
    assert _resolved(runner, system.storage.sd.write_status.name) is True

    runner.step()
    assert _resolved(runner, system.storage.sd.write_status.name) is False


def test_fault_division_error_clears_next_scan_by_the_held_oneshot_math(runner_factory):
    """A one-shot Math that does not fire still clears its flags.

    CLICK: ``flag_reads/oneshot_held``.
    """
    A = Int("A")
    B = Int("B")
    Result = Int("Result")
    Enable = Bool("Enable")

    with Program() as program:
        with rung(Enable):
            math(A / B, Result, oneshot=True)

    runner = runner_factory(program)
    runner.patch({"Enable": True, "A": 100, "B": 0})
    runner.step()
    assert runner.current_state.tags["Result"] == 0
    assert runner.current_state.tags[system.fault.division_error.name] is True

    runner.step()
    assert runner.current_state.tags[system.fault.division_error.name] is False


def test_fault_out_of_range_clears_next_scan_by_the_held_oneshot_math(runner_factory):
    A = Int("A")
    B = Int("B")
    Result = Int("Result")
    Enable = Bool("Enable")

    with Program() as program:
        with rung(Enable):
            math(A + B, Result, oneshot=True)

    runner = runner_factory(program)
    runner.patch({"Enable": True, "A": 30000, "B": 30000})
    runner.step()
    assert runner.current_state.tags["Result"] == -5536
    assert runner.current_state.tags[system.fault.out_of_range.name] is True

    runner.step()
    assert runner.current_state.tags[system.fault.out_of_range.name] is False


def test_fault_out_of_range_carries_until_a_copy_runs(runner_factory):
    """A one-shot Copy that does not fire, or one on a false rung, leaves its flags.

    CLICK: ``flag_reads/oneshot_held``, ``flag_steps``.
    """
    CH = Block("CH", TagType.CHAR, 1, 10)
    Dest = Int("Dest")
    Enable = Bool("Enable")

    with Program() as program:
        with rung(Enable):
            copy(CH[1], Dest, oneshot=True, convert=to_value)

    runner = runner_factory(program)
    runner.patch({"Enable": True, "CH1": "A"})
    runner.step()
    assert runner.current_state.tags[system.fault.out_of_range.name] is True

    runner.step()
    assert runner.current_state.tags[system.fault.out_of_range.name] is True

    runner.patch({"Enable": False})
    runner.step()
    assert runner.current_state.tags[system.fault.out_of_range.name] is True

    runner.patch({"Enable": True, "CH1": "5"})
    runner.step()
    assert runner.current_state.tags[system.fault.out_of_range.name] is False


def test_fault_address_error_carries_until_a_copy_runs(runner_factory):
    DS = Block("DS", TagType.INT, 1, 10)
    CH = Block("CH", TagType.CHAR, 1, 10)
    Pointer = Int("Pointer")
    Enable = Bool("Enable")

    with Program() as program:
        with rung(Enable):
            copy(DS[Pointer], CH[1], oneshot=True, convert=to_binary)

    runner = runner_factory(program)
    runner.patch({"Enable": True, "Pointer": 0})
    runner.step()
    assert runner.current_state.tags[system.fault.address_error.name] is True
    assert runner.current_state.tags.get(system.fault.out_of_range.name, False) is False

    runner.step()
    assert runner.current_state.tags[system.fault.address_error.name] is True

    runner.patch({"Enable": False})
    runner.step()
    runner.patch({"Enable": True, "Pointer": 1})
    runner.step()
    assert runner.current_state.tags[system.fault.address_error.name] is False


class TestSystemPointsStayOutOfBlocks:
    """Check that you cannot put a system point in a block.  Only a CLICK bank makes such slots."""

    @pytest.mark.parametrize(
        ("point", "bank_type"),
        [
            pytest.param(system.rtc.second, TagType.INT, id="rtc-second"),
            pytest.param(system.sys.clock_1s, TagType.BOOL, id="clock-1s"),
            pytest.param(system.sys.scan_counter, TagType.INT, id="scan-counter"),
        ],
    )
    def test_map_to_a_block_slot_is_refused(self, point: Any, bank_type: TagType) -> None:
        bank = Block("Cb", bank_type, 1, 8)
        with pytest.raises(ValueError, match="can't live in a block"):
            point.map_to(bank[3])
        assert bank[3].name == "Cb3"

    def test_a_tag_with_a_system_name_is_the_same_point(self) -> None:
        with pytest.raises(ValueError, match="can't live in a block"):
            Int("rtc.second").map_to(Block("Cb", TagType.INT, 1, 8)[3])

    def test_a_block_range_cannot_carry_one(self) -> None:
        """Refuse a system name when a block slot is named.

        ``Block.map_to`` takes each slot's name from the slot, so naming the slot is where a
        system name is refused.
        """
        logical = Block("Sn", TagType.INT, 1, 4)
        with pytest.raises(ValueError, match="can't live in a block"):
            logical.slot(3, name="rtc.second")
        assert logical[3].name == "Sn3"

    def test_other_names_still_map_onto_a_bank(self) -> None:
        bank = Block("Cb", TagType.INT, 1, 8)
        name = Int("Cp")
        name.map_to(bank[3])
        bank.slot(4, name="Cq")
        assert (bank[3].name, bank[4].name) == ("Cp", "Cq")
