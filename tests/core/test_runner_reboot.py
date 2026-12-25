"""Runner reboot and battery-aware retention behavior.

With a battery, a reboot keeps what STOP -> RUN keeps, which is the retentive tags.
Without a battery, a reboot keeps nothing.
"""

from __future__ import annotations

from datetime import datetime

from pyrung.core import PLC, Block, Bool, Int, Program, TagType, copy, rung, system
from tests.patching import patch_names


def _resolved(runner: PLC, tag_name: str):
    found, value = runner.debug.system_runtime.resolve(tag_name, runner.current_state)
    assert found is True
    return value


def test_reboot_with_battery_keeps_retentive_tags_and_resets_the_rest():
    # A CLICK power cycle with the battery reads what STOP -> RUN does
    # (conformance boot_read/what_survives, 2026-11-05): 764, the retentive blocks.
    retentive_tag = Int("RebootRet")
    non_retentive_tag = Bool("RebootNonRet", retentive=False)

    runner = PLC(logic=[])
    runner.patch({retentive_tag: 11, non_retentive_tag: True})
    patch_names(runner, {"UnknownAdHoc": 99})
    runner.step()

    runner.patch({retentive_tag: 123})
    runner.force(non_retentive_tag, True)
    runner._state = runner._state.with_memory({"user.custom.memory": 42})

    rebooted = runner.reboot()

    assert rebooted is runner.current_state
    assert _resolved(runner, system.sys.mode_run.name) is True
    assert runner.current_state.scan_id == 0
    assert runner.current_state.timestamp == 0.0
    assert runner.current_state.tags[retentive_tag.name] == 11
    assert runner.current_state.tags[non_retentive_tag.name] is False
    assert "UnknownAdHoc" not in runner.current_state.tags
    assert "user.custom.memory" not in runner.current_state.memory
    assert runner._pending_patches == {}
    assert runner._forces == {}
    assert runner.history.oldest_scan_id == 0
    assert runner.history.newest_scan_id == 0
    assert runner.playhead == 0


def test_reboot_without_battery_resets_all_known_tags_to_defaults():
    retentive_tag = Int("RebootNoBatteryRet")
    non_retentive_tag = Bool("RebootNoBatteryNonRet", retentive=False)

    runner = PLC(logic=[])
    runner.patch({retentive_tag: 77, non_retentive_tag: True})
    runner.step()

    runner.battery_present = False
    runner.reboot()

    assert _resolved(runner, system.sys.mode_run.name) is True
    assert runner.current_state.scan_id == 0
    assert runner.current_state.tags[retentive_tag.name] == 0
    assert runner.current_state.tags[non_retentive_tag.name] is False


def test_reboot_keeps_runner_in_run_mode_and_first_scan_is_true_on_next_scan():
    first_scan_latched = Bool("RebootFirstScanLatched")
    with Program() as program:
        with rung():
            copy(system.sys.first_scan, first_scan_latched)

    runner = PLC(logic=program)
    runner.step()
    runner.reboot()

    assert _resolved(runner, system.sys.mode_run.name) is True

    runner.step()
    assert runner.current_state.tags[first_scan_latched.name] is True


def test_battery_default_is_present():
    runner = PLC(logic=[])
    assert _resolved(runner, system.sys.battery_present.name) is True


def test_reboot_without_battery_starts_each_slot_again():
    """A CLICK never loads the initial value of a retentive address, so slot 2 starts at 0."""
    regs = Block("RebootSlot", TagType.INT, 1, 2, retentive=False)
    regs.slot(1, retentive=False, default=10)
    regs.slot(2, retentive=True, default=20)

    runner = PLC(logic=[])
    runner.patch({regs[1]: 101, regs[2]: 202})
    runner.step()

    runner.battery_present = False
    runner.reboot()

    assert runner.current_state.tags["RebootSlot1"] == 10
    assert runner.current_state.tags["RebootSlot2"] == 0


def test_reboot_with_battery_keeps_retentive_slots_and_resets_the_rest():
    regs = Block("RebootBattSlot", TagType.INT, 1, 2, retentive=False)
    regs.slot(1, retentive=False, default=10)
    regs.slot(2, retentive=True, default=20)

    runner = PLC(logic=[])
    runner.patch({regs[1]: 101, regs[2]: 202})
    runner.step()

    runner.reboot()

    assert runner.current_state.tags["RebootBattSlot1"] == 10
    assert runner.current_state.tags["RebootBattSlot2"] == 202


def test_reboot_with_battery_preserves_rtc_continuity():
    runner = PLC(logic=[])
    runner.set_rtc(datetime(2026, 3, 5, 6, 59, 50))
    runner.step()
    rtc_before_reboot = runner.debug.system_runtime._rtc_now(runner.current_state)

    runner.reboot()
    rtc_after_reboot = runner.debug.system_runtime._rtc_now(runner.current_state)

    assert rtc_after_reboot == rtc_before_reboot


def test_reboot_without_battery_resets_rtc_to_reboot_wall_time(monkeypatch):
    class _FrozenDateTime(datetime):
        fixed_now = datetime(2026, 1, 15, 10, 20, 30)

        @classmethod
        def now(cls, tz=None):  # noqa: ARG003
            return cls.fixed_now

    monkeypatch.setattr("pyrung.core.runner.datetime", _FrozenDateTime)

    runner = PLC(logic=[])
    runner.set_rtc(datetime(2035, 4, 10, 1, 2, 3))
    runner.step()

    runner.battery_present = False
    _FrozenDateTime.fixed_now = datetime(2028, 7, 8, 9, 10, 11)
    runner.reboot()

    rtc_after_reboot = runner.debug.system_runtime._rtc_now(runner.current_state)
    assert rtc_after_reboot == datetime(2028, 7, 8, 9, 10, 11)
