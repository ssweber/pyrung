"""CLICK v4 Out coil variants: toggle, debounce, flasher and timed.

Each variant is its own class, and none subclasses ``OutInstruction``.  The
analyses that dispatch on ``OutInstruction`` read it as "the coil equals its
rung", which no variant is.  The variants keep their state in tags: the target
bit and the accumulators of the Timers they own (CLICK's TD).  Some state is
memory keys that the variant writes every scan.  Those are the rung's previous
state (toggle, debounce, timed) and a flasher's phase.  Timed phases also carry
the usual ``_frac:<Acc>`` remainder, in nanoseconds.

None of them writes a Timer's ``Done`` bit (CLICK's T), ``EN`` or ``TT``.  A
CLICK Out coil claims the whole timer number and never turns T<n> on
(hardware round 1, probe O6).  So a contact on that Timer's ``Done`` is always
off.  The ``*_done`` fields only name the claimed timer, for the Click mapping
checks.

Each variant parses its operands in ``__init__`` (:mod:`pyrung.core.instruction.operands`).
It holds its target and each timer's Done and Acc as a ``TagArg``, and each preset as a
``Preset``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pyrung.core.constraint import Eq
from pyrung.core.tag import ImmediateRef, Tag
from pyrung.core.time_mode import _parse_time_unit

from .advance import AdvanceProfile, AdvanceStep, ConditionDemand, constraint_holds
from .base import Instruction
from .operands import CoilBitOperand, Preset, TagArg
from .utils import elapsed_units, parse_preset, resolve_preset_ctx, to_condition

if TYPE_CHECKING:
    from fractions import Fraction

    from pyrung.core.constraint import Constraint
    from pyrung.core.context import ScanContext
    from pyrung.core.instruction.advance import Snapshot
    from pyrung.core.time_mode import TimeUnit

_ACC_MAX = 32767

# CLICK's Debounce, Flasher and Timed coils have no Immediate option.  Toggle has one.
_TOGGLE_TARGET = CoilBitOperand()
_PLAIN_TARGET = CoilBitOperand(immediate=False)

# A flasher's phase (memory ``_flash_phase``).  A ``_NEXT`` phase starts on the next scan.  That
# scan clears the phase's accumulator before it ticks.
_FLASH_IDLE, _FLASH_ON, _FLASH_OFF, _FLASH_ON_NEXT, _FLASH_OFF_NEXT = 0, 1, 2, 3, 4


def _tick(ctx: ScanContext, acc: Tag, unit: TimeUnit) -> tuple[int, int | Fraction]:
    """Advance *acc* by this scan's dt.  Return the new value and remainder."""
    frac = ctx.get_memory(f"_frac:{acc.name}", 0)
    int_units, rem = elapsed_units(frac, ctx.get_memory("_dt", 0.0), unit)
    return min(ctx.get_tag(acc.name, 0) + int_units, _ACC_MAX), rem


def _target_plan(
    target: Tag, step: Callable[[Eq, bool], AdvanceStep]
) -> Callable[[Constraint, Snapshot], AdvanceStep | None]:
    """A plan that answers only ``target == <bool>`` through *step*."""

    def plan(constraint: Constraint, snapshot: Snapshot) -> AdvanceStep | None:
        if not isinstance(constraint, Eq) or constraint.tag != target.name:
            return None
        if len(constraint.values) != 1:
            return None
        desired = next(iter(constraint.values))
        if not isinstance(desired, bool) or constraint_holds(constraint, snapshot) is True:
            return None
        return step(constraint, desired)

    return plan


class ToggleInstruction(Instruction):
    """Toggle coil: inverts the target on each OFF->ON transition of the rung.

    The target keeps its value while the rung is false.  The rung's previous
    state is memory, so a rung that is already true on the first scan toggles.
    """

    INERT_WHEN_DISABLED = False
    _reads = ()
    _writes = ("target",)
    _held_writes = _writes  # only a rising edge writes
    _conditions = ("enable_condition",)
    _structural_fields = ()
    _exclusive_fields = ("target",)
    _call_operands = (("target", "target"),)
    _call_keywords = ()

    def __init__(self, target: Tag | ImmediateRef, enable_condition: Any = None):
        self.target: TagArg = _TOGGLE_TARGET.parse("toggle()", "target", target)
        self.enable_condition = to_condition(enable_condition)

    def execute(self, ctx: ScanContext, enabled: bool) -> None:
        key = self.memory_key("_toggle")
        if enabled and not ctx.get_memory(key, False):
            name = self.target.tag.name
            ctx.set_tag(name, not ctx.get_tag(name, False))
        ctx.set_memory(key, bool(enabled))

    def advance_profile(self) -> AdvanceProfile | None:
        if self.enable_condition is None:
            return None
        target = self.target.tag
        rung = self.enable_condition

        def step(constraint: Eq, desired: bool) -> AdvanceStep:
            return AdvanceStep(until=constraint, pulse=ConditionDemand(rung))

        return AdvanceProfile(channels=(target,), plan=_target_plan(target, step))


class DebounceInstruction(Instruction):
    """Debounce coil: the target follows the rung once it has held steady.

    The coil has two accumulators, one for each side (hardware readings of 2026-11-06).
    The on side counts while the rung is true.  It counts from 0 at a rise and holds at
    a fall.  The off side is 0 on every true scan.  It counts while the rung is false
    and the target is on.  With the target off, the off TD holds its value, including a
    value that the ladder wrote (``deb_off/off_td_with_coil_off``, 2026-11-12).

    The target turns on on a true scan whose on accumulator, after its tick, reaches its
    preset.  It turns off on a false scan whose off accumulator reached its preset before
    this scan's tick.  Between the two it holds.  So the off side lags a scan.  On the
    scan of the fall it ticks and compares nothing.  It drops the target a scan after a
    TOF of its preset would (``coil_timing/deb_off_against_tof``).  So a 0/0 debounce
    filters a one-scan dropout (``deb_zero/off_side_lag``).

    The lag is in the compare, not the count.  An off side that only started ticking on
    the scan after the fall would read its TD a scan short, under the 100 ms that
    ``coil_timing/off_td_held`` read (101).  Reading the off TD on the scan of the fall
    itself would tell the two apart.  It reads a scan's time here, and 0 under a count
    that starts late.  The rung's previous state is memory.  Neither Timer's ``Done`` is
    written.
    """

    INERT_WHEN_DISABLED = False
    _reads = ("on_preset", "off_preset")
    _writes = ("target", "on_acc", "off_acc")
    _held_writes = ("target",)  # the target holds until a side times out
    _conditions = ("enable_condition",)
    # The claimed Timers' Done bits: named, never written.
    _structural_fields = ("unit", "on_done", "off_done")
    _exclusive_fields = ("target", "on_acc", "off_acc")

    def __init__(
        self,
        target: Tag,
        *,
        on_done: Tag,
        on_acc: Tag,
        on_preset: Tag | int,
        off_done: Tag,
        off_acc: Tag,
        off_preset: Tag | int,
        unit: str = "Tms",
        enable_condition: Any = None,
    ):
        parsed = _PLAIN_TARGET.parse("debounce()", "target", target)
        on: Preset = parse_preset(on_preset, label="debounce() on preset")
        off: Preset = parse_preset(off_preset, label="debounce() off preset")
        self.target: TagArg = parsed
        self.on_done = TagArg(on_done)
        self.on_acc = TagArg(on_acc)
        self.on_preset = on
        self.off_done = TagArg(off_done)
        self.off_acc = TagArg(off_acc)
        self.off_preset = off
        self.unit = _parse_time_unit(unit)
        self.enable_condition = to_condition(enable_condition)

    def execute(self, ctx: ScanContext, enabled: bool) -> None:
        rung_key = self.memory_key("_debounce_rung")
        was_enabled = bool(ctx.get_memory(rung_key, False))
        ctx.set_memory(rung_key, bool(enabled))
        on_frac = f"_frac:{self.on_acc.tag.name}"
        off_frac = f"_frac:{self.off_acc.tag.name}"
        if enabled:
            if not was_enabled:
                # A rise starts the on side from 0.
                ctx.set_tags({self.on_acc.tag.name: 0})
                ctx.set_memory(on_frac, 0)
            acc_value, frac = _tick(ctx, self.on_acc.tag, self.unit)
            ctx.set_memory(on_frac, frac)
            ctx.set_memory(off_frac, 0)
            tags: dict[str, Any] = {self.on_acc.tag.name: acc_value, self.off_acc.tag.name: 0}
            if acc_value >= resolve_preset_ctx(self.on_preset, ctx):
                tags[self.target.tag.name] = True
            ctx.set_tags(tags)
            return
        ctx.set_memory(on_frac, ctx.get_memory(on_frac, 0))
        if not ctx.get_tag(self.target.tag.name, False):
            # With the coil off, the off TD holds its value, including one the ladder wrote.
            ctx.set_memory(off_frac, ctx.get_memory(off_frac, 0))
            return
        # The off side compares what it had reached before this scan, and not on the fall.
        timed_out = not was_enabled and ctx.get_tag(self.off_acc.tag.name, 0) >= resolve_preset_ctx(
            self.off_preset, ctx
        )
        acc_value, frac = _tick(ctx, self.off_acc.tag, self.unit)
        ctx.set_memory(off_frac, frac)
        tags = {self.off_acc.tag.name: acc_value}
        if timed_out:
            tags[self.target.tag.name] = False
        ctx.set_tags(tags)

    def advance_profile(self) -> AdvanceProfile | None:
        if self.enable_condition is None:
            return None
        rung = self.enable_condition

        def step(constraint: Eq, desired: bool) -> AdvanceStep:
            return AdvanceStep(until=constraint, holds=(ConditionDemand(rung, desired),))

        return AdvanceProfile(channels=(self.target.tag,), plan=_target_plan(self.target.tag, step))


class FlasherInstruction(Instruction):
    """Flasher coil: alternates on and off phases while the rung is true.

    The phase is hidden state in a memory cell (hardware readings of 2026-11-06).  Its
    values are 0 idle, 1 on, 2 off, 3 on from the next scan, and 4 off from the next scan.
    A false rung sets the phase idle, turns the target off and freezes both accumulators.
    A true rung on an idle phase starts an on phase, with both accumulators from 0.  The
    off TD does not run on from where it froze (hardware round of 2026-11-05).

    Each scan ticks the running phase's accumulator, and the target shows that phase.
    When the running phase's accumulator reaches its preset, the other phase runs from
    the next scan.  The new phase clears its accumulator on that scan, before it ticks.
    So every phase shows for at least one scan, and a 1 ms first on phase lights the
    rung's first scan (``flash_zero/short_first_phase``).

    The accumulator of the phase that is not running holds.  That includes the scan that
    ends the running phase.  ``out_more/preset_mid_phase`` reads it in the middle of the
    next on phase only, so no CLICK has read that last scan.  A TD that the ladder writes
    past the running phase's preset ends that phase on its next tick (``td_write`` read
    it for both phases).  A TD written to the phase that is not running stands until that
    phase starts again and clears it.  The model implies this, but no CLICK has read it.

    An on or off preset of 0 or below sets the phase idle, turns the target
    off and freezes both accumulators, as a false rung does
    (``flash_zero/lowered_to_zero``).  A flasher whose rung comes true on such
    a preset shows no first on phase (``flash_zero/off_zero_first_phase``).
    Neither Timer's ``Done`` is written.
    """

    INERT_WHEN_DISABLED = False
    _reads = ("on_preset", "off_preset")
    _writes = ("target", "on_acc", "off_acc")
    _held_writes = ("on_acc", "off_acc")  # the phase that is not running holds its accumulator
    _conditions = ("enable_condition",)
    # The claimed Timers' Done bits: named, never written.
    _structural_fields = ("unit", "on_done", "off_done")
    _exclusive_fields = ("on_acc", "off_acc")

    def __init__(
        self,
        target: Tag,
        *,
        on_done: Tag,
        on_acc: Tag,
        on_preset: Tag | int,
        off_done: Tag,
        off_acc: Tag,
        off_preset: Tag | int,
        unit: str = "Tms",
        enable_condition: Any = None,
    ):
        parsed = _PLAIN_TARGET.parse("flasher()", "target", target)
        on: Preset = parse_preset(on_preset, label="flasher() on preset")
        off: Preset = parse_preset(off_preset, label="flasher() off preset")
        self.target: TagArg = parsed
        self.on_done = TagArg(on_done)
        self.on_acc = TagArg(on_acc)
        self.on_preset = on
        self.off_done = TagArg(off_done)
        self.off_acc = TagArg(off_acc)
        self.off_preset = off
        self.unit = _parse_time_unit(unit)
        self.enable_condition = to_condition(enable_condition)

    def execute(self, ctx: ScanContext, enabled: bool) -> None:
        on_frac = f"_frac:{self.on_acc.tag.name}"
        off_frac = f"_frac:{self.off_acc.tag.name}"
        phase_key = self.memory_key("_flash_phase")
        if not enabled:
            # Both accumulators (and their remainders) freeze where they are.
            ctx.set_memory(phase_key, _FLASH_IDLE)
            ctx.set_tags({self.target.tag.name: False})
            return
        on_preset = resolve_preset_ctx(self.on_preset, ctx)
        off_preset = resolve_preset_ctx(self.off_preset, ctx)
        if on_preset <= 0 or off_preset <= 0:
            # A preset of 0 or below holds the flasher idle and dark and freezes both accumulators.
            ctx.set_memory(phase_key, _FLASH_IDLE)
            ctx.set_tags({self.target.tag.name: False})
            return
        phase = ctx.get_memory(phase_key, _FLASH_IDLE)
        if phase == _FLASH_IDLE:
            # Coming back always starts an on phase, both accumulators from 0.
            phase = _FLASH_ON
            ctx.set_tags({self.on_acc.tag.name: 0, self.off_acc.tag.name: 0})
            ctx.set_memory(on_frac, 0)
            ctx.set_memory(off_frac, 0)
        elif phase in (_FLASH_ON_NEXT, _FLASH_OFF_NEXT):
            # The phase that starts now runs from 0, and the other's accumulator holds.
            phase = _FLASH_ON if phase == _FLASH_ON_NEXT else _FLASH_OFF
            starting = self.on_acc.tag if phase == _FLASH_ON else self.off_acc.tag
            ctx.set_tags({starting.name: 0})
            ctx.set_memory(f"_frac:{starting.name}", 0)
        # The coil shows the phase that runs this scan, even one that ends on it.
        tags: dict[str, Any] = {self.target.tag.name: phase == _FLASH_ON}
        if phase == _FLASH_ON:
            acc, preset, other = self.on_acc.tag, on_preset, self.off_acc.tag
        else:
            acc, preset, other = self.off_acc.tag, off_preset, self.on_acc.tag
        acc_value, frac = _tick(ctx, acc, self.unit)
        tags[acc.name] = acc_value
        if acc_value >= preset:
            # The other phase runs from the next scan.  Its accumulator holds until then.
            phase = _FLASH_OFF_NEXT if phase == _FLASH_ON else _FLASH_ON_NEXT
            ctx.set_memory(on_frac, 0)
            ctx.set_memory(off_frac, 0)
        else:
            ctx.set_memory(f"_frac:{acc.name}", frac)
            other_frac = f"_frac:{other.name}"
            ctx.set_memory(other_frac, ctx.get_memory(other_frac, 0))
        ctx.set_memory(phase_key, phase)
        ctx.set_tags(tags)

    def advance_profile(self) -> AdvanceProfile | None:
        # No profile: the target's writer trace (hold the rung true, then let
        # the phases run) reaches either value, and a profile's retained hold
        # would read as an action to try instead of a wait.
        return None


class TimedInstruction(Instruction):
    """Timed coil: a rung edge turns the target on for a set time.

    Not maintained, the target is on for exactly the preset and then off, even
    if the rung is still true.  Another pulse needs the rung to go false and
    true again.  Maintained, the target is on for at least the preset and then
    follows the rung.  An edge during the on time does not restart it, and the
    on time runs out whatever the rung does.  The on time runs while the
    target is on and the accumulator is short of the preset.  A rising edge
    outside the on time starts one from 0.  Otherwise the accumulator holds, even
    when the rung is false (hardware round of 2026-11-05).  The rung's previous
    state is memory.  The edge's scan counts toward the time, as on_delay's
    first scan does.  So a preset of a scan or less, 0 or below included, gives
    no pulse.  The Timer's ``Done`` is not written.
    """

    INERT_WHEN_DISABLED = False
    _reads = ("on_preset",)
    _writes = ("target", "timer_acc")
    _held_writes = ("timer_acc",)  # it holds outside the on time
    _conditions = ("enable_condition",)
    # The claimed Timer's Done bit: named, never written.
    _structural_fields = ("unit", "maintained", "timer_done")
    _exclusive_fields = ("target", "timer_acc")

    def __init__(
        self,
        target: Tag,
        *,
        timer_done: Tag,
        timer_acc: Tag,
        on_preset: Tag | int,
        unit: str = "Tms",
        maintained: bool = False,
        enable_condition: Any = None,
    ):
        parsed = _PLAIN_TARGET.parse("timed()", "target", target)
        preset: Preset = parse_preset(on_preset, label="timed() on preset")
        self.target: TagArg = parsed
        self.timer_done = TagArg(timer_done)
        self.timer_acc = TagArg(timer_acc)
        self.on_preset = preset
        self.unit = _parse_time_unit(unit)
        self.maintained = maintained
        self.enable_condition = to_condition(enable_condition)

    def execute(self, ctx: ScanContext, enabled: bool) -> None:
        frac_key = f"_frac:{self.timer_acc.tag.name}"
        rung_key = self.memory_key("_timed_rung")
        rose = bool(enabled) and not ctx.get_memory(rung_key, False)
        ctx.set_memory(rung_key, bool(enabled))
        preset = resolve_preset_ctx(self.on_preset, ctx)
        timing = bool(ctx.get_tag(self.target.tag.name, False)) and (
            ctx.get_tag(self.timer_acc.tag.name, 0) < preset
        )
        if rose and not timing:
            # A new on time, from 0.
            timing = True
            ctx.set_tags({self.timer_acc.tag.name: 0})
            ctx.set_memory(frac_key, 0)
        if timing:
            acc_value, frac = _tick(ctx, self.timer_acc.tag, self.unit)
            ctx.set_memory(frac_key, frac)
            ctx.set_tags(
                {
                    self.target.tag.name: acc_value < preset or (self.maintained and bool(enabled)),
                    self.timer_acc.tag.name: acc_value,
                }
            )
            return
        # Timed out, or never started: the accumulator holds.
        ctx.set_memory(frac_key, ctx.get_memory(frac_key, 0))
        ctx.set_tag(self.target.tag.name, self.maintained and bool(enabled))

    def advance_profile(self) -> AdvanceProfile | None:
        if self.enable_condition is None:
            return None
        rung = self.enable_condition
        maintained = self.maintained

        def step(constraint: Eq, desired: bool) -> AdvanceStep:
            if desired:
                return AdvanceStep(until=constraint, pulse=ConditionDemand(rung))
            if maintained:
                return AdvanceStep(until=constraint, holds=(ConditionDemand(rung, False),))
            # It drops by itself once the on time is up.
            return AdvanceStep(until=constraint)

        return AdvanceProfile(channels=(self.target.tag,), plan=_target_plan(self.target.tag, step))
