"""Every value that the runtime gives a system tag, and which tags the runtime writes."""

from __future__ import annotations

from datetime import datetime

from pyrung.core import (
    PLC,
    Int,
    Program,
    math,
    rung,
    system,
)
from pyrung.core.system_points import (
    _DERIVED_TAG_NAMES,
    HOOK_BOUND_TAG_NAMES,
    READ_ONLY_SYSTEM_TAG_NAMES,
    RUNTIME_VALUES,
    SYSTEM_TAGS_BY_NAME,
)
from pyrung.core.tag import tag_written_from_outside

S = system.sys
F = system.fault
R = system.rtc


def _divisor(name: str, *, zero: bool = True) -> Int:
    choices = {1: "one", 0: "zero"} if zero else {1: "one", 2: "two"}
    return Int(name, external=True, choices=choices, default=1)


class TestRuntimeValues:
    """``RUNTIME_VALUES`` covers every value the runtime gives a system tag."""

    def test_lists_every_tag_the_runtime_moves(self):
        moved = (_DERIVED_TAG_NAMES | HOOK_BOUND_TAG_NAMES) & READ_ONLY_SYSTEM_TAG_NAMES
        # These four read 0 always, which is their default.
        constant = {name for name in moved if name.startswith("firmware.")}
        constant.add(S.interrupt_scan_time_ms.name)
        assert moved - constant <= RUNTIME_VALUES.keys()
        assert RUNTIME_VALUES.keys() <= READ_ONLY_SYSTEM_TAG_NAMES

    def test_holds_what_the_runtime_writes(self):
        quotient = Int("Quotient")
        divisor = _divisor("Divisor")
        with Program(strict=False) as logic:
            with rung():
                math(100 / divisor, quotient)
        starts = (
            datetime(2026, 12, 31, 23, 59, 59),
            datetime(2024, 2, 29, 0, 0, 0),
            datetime(1999, 7, 4, 12, 30, 1),
        )
        for start in starts:
            plc = PLC(logic, dt=0.010)
            plc.set_rtc(start)
            for scan in range(150):
                plc.patch({divisor.name: scan % 2})
                plc.step()
                for name in SYSTEM_TAGS_BY_NAME:
                    found, value = plc.debug.system_runtime.resolve(name, plc.current_state)
                    assert found
                    values = RUNTIME_VALUES.get(name, (SYSTEM_TAGS_BY_NAME[name].default,))
                    if values is not None:
                        assert value in values, (start, scan, name, value)


class TestNotAConstant:
    """A tag with no ladder writer is a constant only when nothing outside the ladder writes it."""

    def test_runtime_tags_are_written_from_outside(self):
        assert tag_written_from_outside(R.hour)
        assert tag_written_from_outside(S.scan_counter)
        assert tag_written_from_outside(S.always_on)
        # The runtime gives these only their default.
        assert not tag_written_from_outside(system.firmware.main_ver_low)
        assert not tag_written_from_outside(R.new_hour)
        assert not tag_written_from_outside(Int("Plain"))
