"""Synthesis overlay: feedback couplings as rungs that run before the user program.

The runner scans the ``plant`` rungs at the **top of the scan, before the user
program reads its inputs** (the input-read phase).  ``plant`` synthesizes feedback
from the *previous* scan's committed commands.  The feedback is an input image that
lags the command by one scan, as a sensor lags the output that moves it.  The rungs are
ordinary :class:`~pyrung.core.rung.Rung` objects, so the reader, compile and causal
code treats them like any other rung.

Synthesis lives on the soft-exec :class:`~pyrung.core.runner.PLC` only (see
``PLC._synthesis``).  It is **never** part of the user :class:`Program`, so the Click
export and the CircuitPython code generator never see it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pyrung.core.rung import Rung

if TYPE_CHECKING:
    from pyrung.core.condition import Condition
    from pyrung.core.tag import Tag

PLANT_RUNG_NAMESPACE = "plant"


@dataclass
class Synthesis:
    """The synthetic rungs scanned before the user program.

    An empty ``Synthesis`` is equivalent to no overlay.  The runner then skips it.
    """

    plant: list[Rung] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not self.plant


def _rung_holding(condition: Condition | Tag | None, instruction: Any) -> Rung:
    """Build a one-instruction rung; unconditional when *condition* is ``None``.

    The rung carries no source location — synthesis rungs are not user code, so
    they never anchor a debugger step or a source-line report.
    """
    rung = Rung() if condition is None else Rung(condition)
    rung.add_instruction(instruction)
    return rung


_TIMER_UNITS_MS = (("Tms", 1), ("Ts", 1_000), ("Tm", 60_000), ("Th", 3_600_000), ("Td", 86_400_000))
TIMER_ACC_MAX = 32767


def plant_timer(delay_ms: int) -> tuple[int, str, int]:
    """Return ``(preset, unit, ms per unit)`` for a plant timer that waits *delay_ms*.

    A timer's accumulator stops at 32767 of its unit, so a preset past that is never
    done.  This picks the finest unit that the delay fits in and rounds the delay up to
    a whole count.  The units run from milliseconds (up to 32.767 s) through seconds,
    minutes and hours to days.
    """
    for unit, unit_ms in _TIMER_UNITS_MS:
        preset = -(-delay_ms // unit_ms)
        if preset <= TIMER_ACC_MAX:
            return preset, unit, unit_ms
    raise ValueError(
        f"A feedback delay of {delay_ms} ms is longer than a timer can count. The longest "
        "delay is 32767 days."
    )


def coil_timer(on_ms: int, off_ms: int) -> tuple[int, int, str, int]:
    """Return ``(on preset, off preset, unit, ms per unit)`` for a plant coil's two timers.

    A CLICK coil counts both its timers in one unit.  This picks the finest unit that
    both delays fit in (see :func:`plant_timer`) and rounds each delay up to a whole count.
    """
    for unit, unit_ms in _TIMER_UNITS_MS:
        on_preset, off_preset = -(-on_ms // unit_ms), -(-off_ms // unit_ms)
        if max(on_preset, off_preset) <= TIMER_ACC_MAX:
            return on_preset, off_preset, unit, unit_ms
    raise ValueError(
        f"A feedback delay of {max(on_ms, off_ms)} ms is longer than a timer can count. The "
        "longest delay is 32767 days."
    )


def plant_unit_ms(unit: str) -> int:
    """Return the milliseconds in one count of a plant timer's *unit*."""
    return dict(_TIMER_UNITS_MS)[unit]


def plant_acc_name(stem: str, fb_name: str, unit: str) -> str:
    """Return the accumulator name of a plant timer on *fb_name* that counts in *unit*.

    A count means nothing without its unit, so each unit has its own accumulator tag.
    Any state then reads the same whichever coupling runs on it, including a fork from
    before the link changed.  Milliseconds use the plain name.
    """
    return _acc_name_in(unit, stem, fb_name)


def plant_acc_registers(stem: str, fb_name: str) -> tuple[tuple[str, int], ...]:
    """Return each accumulator a plant timer on *fb_name* could count in, with its ms per unit."""
    return tuple((_acc_name_in(unit, stem, fb_name), ms) for unit, ms in _TIMER_UNITS_MS)


def _acc_name_in(unit: str, stem: str, fb_name: str) -> str:
    return f"{stem}__{fb_name}" if unit == "Tms" else f"{stem}_{unit}__{fb_name}"


def bool_feedback_rungs(
    *,
    enable: Condition,
    fb_tag: Tag,
    on_done: Tag,
    on_acc: Tag,
    off_done: Tag,
    off_acc: Tag,
    on_delay_ms: int,
    off_delay_ms: int,
) -> list[Rung]:
    """Lower a bool coupling to the CLICK debounce coil a delayed device behaves like::

        rung(enable): debounce(fb_tag, on=(on timer, on_delay), off=(off timer, off_delay))

    ``fb_tag`` turns on once the enable has been on for ``on_delay``.  It turns off once
    the enable has been off for ``off_delay``, so a dip shorter than ``off_delay`` keeps
    it on.  The off side compares a scan after the fall, as CLICK does.  So ``fb_tag``
    drops a scan later than an off-delay timer of the same preset would.  ``on_done`` and
    ``off_done`` only name the two timers.  Both presets count in the unit
    :func:`coil_timer` picks.
    """
    from pyrung.core.instruction.out_variants import DebounceInstruction

    on_preset, off_preset, unit, _ = coil_timer(on_delay_ms, off_delay_ms)
    coil = DebounceInstruction(
        fb_tag,
        on_done=on_done,
        on_acc=on_acc,
        on_preset=on_preset,
        off_done=off_done,
        off_acc=off_acc,
        off_preset=off_preset,
        unit=unit,
        enable_condition=enable,
    )
    return [_rung_holding(enable, coil)]


def analog_feedback_rungs(
    *,
    enable: Condition,
    disable: Condition,
    fb_tag: Tag,
    armed: Tag,
    dt_tag: Tag,
    up: float,
    down: float,
) -> list[Rung]:
    """Lower a linear analog coupling (``ramp_on``/``ramp_off``) to plant rungs.

    Rates are per **second**, applied against ``dt_tag`` (``sys.dt``), so the ramp
    is stable across scan periods.  The rungs are exactly what a hand-written
    plant-sim ladder would use::

        rung(enable):            math(fb + up*dt,   fb)   # advance while energized
        rung(enable):            latch(armed)             # wake on first energize
        rung(armed AND disable): math(fb + down*dt, fb)   # decay once armed, off-enable only

    ``disable`` is the caller-supplied negation of ``enable`` (the harness knows
    whether the enable is a bit or an ``== trigger`` compare, so it builds the
    exact complement).  ``down == 0`` means "hold on enable fall" — no decay, so
    the arm latch and decay rung are omitted (nothing to gate) and only the
    advance rung is built.  The ``armed`` latch is the rung-native replacement for
    the old enable-edge ``active`` monitor: a plant sits at rest until first
    energized, and unlike a monitor it recomputes deterministically under replay.
    """
    from pyrung.core.condition import AllCondition, BitCondition
    from pyrung.core.instruction.calc import CalcInstruction
    from pyrung.core.instruction.coils import LatchInstruction

    rungs = [_rung_holding(enable, CalcInstruction(fb_tag + up * dt_tag, fb_tag))]
    if down != 0.0:
        rungs.append(_rung_holding(enable, LatchInstruction(armed)))
        decay_guard = AllCondition(BitCondition(armed), disable)
        rungs.append(_rung_holding(decay_guard, CalcInstruction(fb_tag + down * dt_tag, fb_tag)))
    return rungs


def analog_approach_rung(
    *,
    enable: Condition,
    fb_tag: Tag,
    toward: Tag | float,
    rate: float,
    dt_tag: Tag,
) -> list[Rung]:
    """Lower a first-order analog coupling (``approach_to``/``approach_rate``).

    One guarded ``math()`` plant rung — ``fb += rate*(toward - fb)*dt`` while
    energized, holding on enable fall::

        rung(enable): math(fb + rate*(toward - fb)*dt, fb)

    ``toward`` is a constant setpoint or a setpoint tag.  There is no decay/arm:
    the plant holds its last value when disabled (a first-order lag has no
    ambient drift term), so a never-energized plant simply stays at rest.
    """
    from pyrung.core.instruction.calc import CalcInstruction

    expr = fb_tag + rate * (toward - fb_tag) * dt_tag
    return [_rung_holding(enable, CalcInstruction(expr, fb_tag))]


def pulse_feedback_rungs(
    *,
    enable: Condition,
    fb_tag: Tag,
    on_done: Tag,
    on_acc: Tag,
    off_done: Tag,
    off_acc: Tag,
    on_dwell_ms: int,
    off_dwell_ms: int,
) -> list[Rung]:
    """Lower a bool pulse-train coupling (``flasher_on``/``flasher_off``) to a flasher::

        rung(enable): flasher(fb_tag, on=(on timer, on_dwell), off=(off timer, off_dwell))

    While enabled, ``fb_tag`` is on for ``on_dwell`` and off for ``off_dwell``, starting
    with the on phase.  It is off while disabled.  As on a CLICK, a dwell of 0 keeps
    ``fb_tag`` off.  ``on_done`` and ``off_done`` only name the two timers.  Both
    presets count in the unit :func:`coil_timer` picks.
    """
    from pyrung.core.instruction.out_variants import FlasherInstruction

    on_preset, off_preset, unit, _ = coil_timer(on_dwell_ms, off_dwell_ms)
    coil = FlasherInstruction(
        fb_tag,
        on_done=on_done,
        on_acc=on_acc,
        on_preset=on_preset,
        off_done=off_done,
        off_acc=off_acc,
        off_preset=off_preset,
        unit=unit,
        enable_condition=enable,
    )
    return [_rung_holding(enable, coil)]


def timed_feedback_rungs(
    *,
    enable: Condition,
    fb_tag: Tag,
    timer_done: Tag,
    timer_acc: Tag,
    on_ms: int,
    maintained: bool,
) -> list[Rung]:
    """Lower a ``timed`` coupling to a CLICK timed coil::

        rung(enable): timed(fb_tag, timer, on_ms, maintained=maintained)

    Each rise of the enable turns ``fb_tag`` on for ``on_ms``.  If ``maintained`` is
    set, ``fb_tag`` then follows the enable.  As on a CLICK, the scan of the rise counts
    toward the time, so an on time of one scan or less produces no pulse.
    ``timer_done`` only names the timer.
    The preset counts in the unit :func:`plant_timer` picks.
    """
    from pyrung.core.instruction.out_variants import TimedInstruction

    preset, unit, _ = plant_timer(on_ms)
    coil = TimedInstruction(
        fb_tag,
        timer_done=timer_done,
        timer_acc=timer_acc,
        on_preset=preset,
        unit=unit,
        maintained=maintained,
        enable_condition=enable,
    )
    return [_rung_holding(enable, coil)]


def toggle_feedback_rungs(*, enable: Condition, fb_tag: Tag) -> list[Rung]:
    """Lower a ``toggle`` coupling to a CLICK toggle coil::

        rung(enable): toggle(fb_tag)

    Each rise of the enable flips ``fb_tag``.  It holds its value between rises.
    """
    from pyrung.core.instruction.out_variants import ToggleInstruction

    return [_rung_holding(enable, ToggleInstruction(fb_tag, enable))]
