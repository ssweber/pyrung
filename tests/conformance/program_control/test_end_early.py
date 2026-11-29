"""A conditional END in the main program: the ``end_early`` group (part ``end_early``).

``end_early()`` ends the scan when its rung is true, and every rung below it keeps its state.
A CLICK was read doing this for an Out, a TON and a TONR in ms and an up counter. These cases
ask the same of an off-delay timer, a timer in seconds and a down counter. A CLICK ran all
three on 2026-11-28 and each passed. CLICK refuses an END in a subroutine, so the group runs
its case rungs in main (``Group(in_main=True)``). An END skips the cases below it as well. Each case counts its own
scans and steps on its own timer, so a case below another's END reads the same.

The two timer cases hold their END on for a time that a TON above the END measures. That TON
and the rung that clears the END run on every scan. Each step's rungs come below the timer
in reverse order, so each new step starts on the next scan.

- ``tof_held`` (T331 the hold, T332 a TOF of 500 ms, C751 the END): the TOF is enabled for one
  scan and then times. Once its TD reads 100 or more, the END is on for 1000 ms. Result1 is the
  TD then. Result2 is how far the TD moved by the first scan after the END. Result3 is 1 if
  Done is still on then. A TOF that kept its TD reads Result2 = one scan's time and Result3 = 1.
  A TOF that timed on through the END reads Result2 = 900 or more and Result3 = 0. The bounds
  on Result1 and Result2 are wide. A slow scan then still passes a TOF that kept its TD.
- ``seconds_held`` (T341 the hold, T342 a TON of 3 s, C761 the END): once the TON reads 1 s, the
  END is on for 1500 ms. Result1 is the TD then, and Result2 the TD on the first scan after the
  END. A TON that kept its TD reads 1 and 1. A TON that timed on, or one that reads a clock
  from its start, reads Result2 = 2.
- ``down_counter`` (CT21): the END is on for scans 3 to 6, and the count input is on for scans
  1, 4, 6 and 7. Result1 is the Acc at the end. A counter that compares its input with what it
  saw on scan 2 counts scans 1 and 7 (-2). A counter that counted the pulses under the END
  reads -3. One that tracked its input under the END without counting reads -1.

The CLICK kept the TOF's TD and Done, and kept the TON's TD at 1 s. The down counter counted
the input pulses of scans 1 and 7, and none under the END, so its Acc is -2. T333 and T343
time the timer cases out (``scans.deadline``). The group owns what ``memory.OWNED_APART``
lists under it.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from pyrung.conformance import Group, assert_all_passed, case, run
from pyrung.conformance import _runner as runner_module
from pyrung.core import (
    Or,
    copy,
    count_down,
    end_early,
    latch,
    math,
    off_delay,
    on_delay,
    reset,
    rung,
)
from tests.conformance.memory import ClickCounter, ClickTimer, c
from tests.conformance.scans import count_scans, deadline, done, scans_for

TOF_PRESET = 500
#: The TOF's TD that turns its END on.
TOF_START = 100
TOF_HOLD = 1000
SECONDS_HOLD = 1500


def _step(slot: Any, n: int) -> tuple[Any, Any]:
    return (slot.Cmd != 0, slot.Scratch == n)


def _end_for(slot: Any, hold: ClickTimer, ending: Any, hold_ms: int) -> None:
    """End the scan while *ending* is on, and clear it once *hold* has timed *hold_ms*."""
    with rung(slot.Cmd != 0, ending):
        on_delay(hold, hold_ms)
    with rung(slot.Cmd != 0, hold.Done):
        reset(ending)
    with rung(slot.Cmd != 0, ending):
        end_early()


def prove_tof_held(slot: Any) -> None:
    hold, tof, limit = ClickTimer(331), ClickTimer(332), ClickTimer(333)
    ending = c[751]
    _end_for(slot, hold, ending, TOF_HOLD)
    with rung(*_step(slot, 0)):
        off_delay(tof, TOF_PRESET)
    with rung(*_step(slot, 3), ~tof.Done):
        copy(1, slot.Fired)
    with rung(*_step(slot, 2)):
        math(tof.Acc - slot.Result1, slot.Result2)
    with rung(*_step(slot, 2), tof.Done):
        copy(1, slot.Result3)
    with rung(*_step(slot, 2)):
        copy(3, slot.Scratch)
    with rung(*_step(slot, 1), tof.Acc >= TOF_START):
        latch(ending)
        copy(tof.Acc, slot.Result1)
        copy(2, slot.Scratch)
    with rung(*_step(slot, 0), tof.Done):
        copy(1, slot.Scratch)
    deadline(slot, limit, 4000)


def prove_seconds_held(slot: Any) -> None:
    hold, ton, limit = ClickTimer(341), ClickTimer(342), ClickTimer(343)
    ending = c[761]
    _end_for(slot, hold, ending, SECONDS_HOLD)
    with rung(slot.Cmd != 0):
        on_delay(ton, 3, unit="Ts")
    with rung(*_step(slot, 2), ton.Acc >= 2):
        copy(1, slot.Fired)
    with rung(*_step(slot, 1)):
        copy(ton.Acc, slot.Result2)
        copy(2, slot.Scratch)
    with rung(*_step(slot, 0), ton.Acc >= 1):
        latch(ending)
        copy(ton.Acc, slot.Result1)
        copy(1, slot.Scratch)
    deadline(slot, limit, 7000)


def prove_down_counter(slot: Any) -> None:
    counter = ClickCounter(21)
    count_scans(slot)
    with rung(slot.Cmd != 0, slot.Scratch >= 3, slot.Scratch <= 6):
        end_early()
    pulses = Or(slot.Scratch == 1, slot.Scratch == 4, slot.Scratch == 6, slot.Scratch == 7)
    with rung(slot.Cmd != 0, pulses):
        count_down(counter, -100).reset(slot.Cmd == 0)
    with rung(slot.Cmd != 0):
        copy(counter.Acc, slot.Result1)
    done(slot)


def _clear_end(bit: Any):
    def init(slot: Any) -> None:
        reset(bit)

    return init


group = Group(
    "end_early",
    [
        case(
            "An END turned on while a TOF of 500 ms times, with its TD at 100 or more, and held "
            "for 1000 ms: the TD then (Result1), how far it moved by the first scan after the "
            "END (Result2 below 900), and whether Done is still on then (Result3 = 1)",
            ladder=prove_tof_held,
            expect={"Result1": range(TOF_START, 400), "Result2": range(0, 900), "Result3": 1},
            init=_clear_end(c[751]),
            keep=(ClickTimer(332).Done, ClickTimer(332).Acc),
            scans=200,
            fires_within=5.0,
            probe="a TOF under a conditional END keeps its TD and its Done",
        ),
        case(
            "An END turned on once a TON of 3 s reads 1 s, and held for 1500 ms: the TD then "
            "(Result1 = 1) and on the first scan after the END (Result2 = 1)",
            ladder=prove_seconds_held,
            expect={"Result1": 1, "Result2": 1},
            init=_clear_end(c[761]),
            scans=450,
            fires_within=9.0,
            probe="a timer in seconds under a conditional END keeps its TD",
        ),
        case(
            "A down counter with an END on scans 3 to 6 and its input on for scans 1, 4, 6 and "
            "7: it counts scans 1 and 7 only (Result1 = -2)",
            ladder=prove_down_counter,
            expect={"Result1": -2},
            scans=scans_for(),
            probe="a down counter under a conditional END compares with its last run",
        ),
    ],
    in_main=True,
)


def test_end_early():
    assert_all_passed(run(group))


@pytest.mark.parametrize("dt", [0.004, 0.040])
def test_end_early_at_other_scan_times(monkeypatch, dt):
    """Run the cases at the scan times of a CLICK and of the soft PLC."""
    monkeypatch.setattr(runner_module, "DT", dt)
    scaled = [replace(c, scans=max(c.scans, int(c.scans * 0.010 / dt))) for c in group.cases]
    assert_all_passed(run(Group("end_early", scaled, in_main=True)))
