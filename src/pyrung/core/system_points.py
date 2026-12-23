"""Core system points and runtime behavior."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from operator import itemgetter
from typing import TYPE_CHECKING, Any, cast

from pyrung.core.tag import Bool, Int, Real, Tag

if TYPE_CHECKING:
    from pyrung.core.context import ScanContext
    from pyrung.core.state import SystemState
    from pyrung.core.time_mode import TimeMode


@dataclass(frozen=True)
class SysNamespace:
    always_on: Tag
    first_scan: Tag
    scan_clock_toggle: Tag
    clock_10ms: Tag
    clock_100ms: Tag
    clock_500ms: Tag
    clock_1s: Tag
    clock_1m: Tag
    clock_1h: Tag
    mode_switch_run: Tag
    mode_run: Tag
    cmd_mode_stop: Tag
    cmd_watchdog_reset: Tag
    fixed_scan_mode: Tag
    battery_present: Tag
    scan_counter: Tag
    scan_time_current_ms: Tag
    scan_time_min_ms: Tag
    scan_time_max_ms: Tag
    scan_time_fixed_setup_ms: Tag
    interrupt_scan_time_ms: Tag
    dt: Tag


@dataclass(frozen=True)
class RtcNamespace:
    year4: Tag
    year2: Tag
    month: Tag
    day: Tag
    weekday: Tag
    hour: Tag
    minute: Tag
    second: Tag
    new_year4: Tag
    new_month: Tag
    new_day: Tag
    new_hour: Tag
    new_minute: Tag
    new_second: Tag
    apply_date: Tag
    apply_date_error: Tag
    apply_time: Tag
    apply_time_error: Tag


@dataclass(frozen=True)
class FaultNamespace:
    plc_error: Tag
    division_error: Tag
    out_of_range: Tag
    address_error: Tag
    math_operation_error: Tag
    code: Tag


@dataclass(frozen=True)
class FirmwareNamespace:
    main_ver_low: Tag
    main_ver_high: Tag
    sub_ver_low: Tag
    sub_ver_high: Tag


@dataclass(frozen=True)
class StorageSdNamespace:
    eject_cmd: Tag
    delete_all_cmd: Tag
    ready: Tag
    write_status: Tag
    error: Tag
    error_code: Tag


@dataclass(frozen=True)
class StorageNamespace:
    sd: StorageSdNamespace


@dataclass(frozen=True)
class SystemNamespaces:
    sys: SysNamespace
    rtc: RtcNamespace
    fault: FaultNamespace
    firmware: FirmwareNamespace
    storage: StorageNamespace


def _iter_namespace_tags(namespace: Any) -> tuple[Tag, ...]:
    return tuple(value for value in vars(namespace).values() if isinstance(value, Tag))


system = SystemNamespaces(
    sys=SysNamespace(
        always_on=Bool("sys.always_on"),
        first_scan=Bool("sys.first_scan"),
        scan_clock_toggle=Bool("sys.scan_clock_toggle"),
        clock_10ms=Bool("sys.clock_10ms"),
        clock_100ms=Bool("sys.clock_100ms"),
        clock_500ms=Bool("sys.clock_500ms"),
        clock_1s=Bool("sys.clock_1s"),
        clock_1m=Bool("sys.clock_1m"),
        clock_1h=Bool("sys.clock_1h"),
        mode_switch_run=Bool("sys.mode_switch_run"),
        mode_run=Bool("sys.mode_run"),
        cmd_mode_stop=Bool("sys.cmd_mode_stop"),
        cmd_watchdog_reset=Bool("sys.cmd_watchdog_reset"),
        fixed_scan_mode=Bool("sys.fixed_scan_mode"),
        battery_present=Bool("sys.battery_present"),
        scan_counter=Int("sys.scan_counter", retentive=False),
        scan_time_current_ms=Int("sys.scan_time_current_ms", retentive=False),
        scan_time_min_ms=Int("sys.scan_time_min_ms", retentive=False),
        scan_time_max_ms=Int("sys.scan_time_max_ms", retentive=False),
        scan_time_fixed_setup_ms=Int("sys.scan_time_fixed_setup_ms", retentive=False),
        interrupt_scan_time_ms=Int("sys.interrupt_scan_time_ms", retentive=False),
        dt=Real("sys.dt", retentive=False),
    ),
    rtc=RtcNamespace(
        year4=Int("rtc.year4", retentive=False),
        year2=Int("rtc.year2", retentive=False),
        month=Int("rtc.month", retentive=False),
        day=Int("rtc.day", retentive=False),
        weekday=Int("rtc.weekday", retentive=False),
        hour=Int("rtc.hour", retentive=False),
        minute=Int("rtc.minute", retentive=False),
        second=Int("rtc.second", retentive=False),
        new_year4=Int("rtc.new_year4", retentive=False),
        new_month=Int("rtc.new_month", retentive=False),
        new_day=Int("rtc.new_day", retentive=False),
        new_hour=Int("rtc.new_hour", retentive=False),
        new_minute=Int("rtc.new_minute", retentive=False),
        new_second=Int("rtc.new_second", retentive=False),
        apply_date=Bool("rtc.apply_date"),
        apply_date_error=Bool("rtc.apply_date_error"),
        apply_time=Bool("rtc.apply_time"),
        apply_time_error=Bool("rtc.apply_time_error"),
    ),
    fault=FaultNamespace(
        plc_error=Bool("fault.plc_error"),
        division_error=Bool("fault.division_error"),
        out_of_range=Bool("fault.out_of_range"),
        address_error=Bool("fault.address_error"),
        math_operation_error=Bool("fault.math_operation_error"),
        code=Int("fault.code", retentive=False),
    ),
    firmware=FirmwareNamespace(
        main_ver_low=Int("firmware.main_ver_low", retentive=False),
        main_ver_high=Int("firmware.main_ver_high", retentive=False),
        sub_ver_low=Int("firmware.sub_ver_low", retentive=False),
        sub_ver_high=Int("firmware.sub_ver_high", retentive=False),
    ),
    storage=StorageNamespace(
        sd=StorageSdNamespace(
            eject_cmd=Bool("storage.sd.eject_cmd"),
            delete_all_cmd=Bool("storage.sd.delete_all_cmd"),
            ready=Bool("storage.sd.ready"),
            write_status=Bool("storage.sd.write_status"),
            error=Bool("storage.sd.error"),
            error_code=Int("storage.sd.error_code", retentive=False),
        )
    ),
)

_ALL_SYSTEM_TAGS = (
    *_iter_namespace_tags(system.sys),
    *_iter_namespace_tags(system.rtc),
    *_iter_namespace_tags(system.fault),
    *_iter_namespace_tags(system.firmware),
    *_iter_namespace_tags(system.storage.sd),
)
SYSTEM_TAGS_BY_NAME = {tag.name: tag for tag in _ALL_SYSTEM_TAGS}

WRITABLE_SYSTEM_TAG_NAMES = frozenset(
    {
        system.rtc.new_year4.name,
        system.rtc.new_month.name,
        system.rtc.new_day.name,
        system.rtc.new_hour.name,
        system.rtc.new_minute.name,
        system.rtc.new_second.name,
        system.rtc.apply_date.name,
        system.rtc.apply_time.name,
        system.sys.cmd_mode_stop.name,
        system.sys.cmd_watchdog_reset.name,
        system.storage.sd.eject_cmd.name,
        system.storage.sd.delete_all_cmd.name,
    }
)
READ_ONLY_SYSTEM_TAG_NAMES = frozenset(
    name for name in SYSTEM_TAGS_BY_NAME if name not in WRITABLE_SYSTEM_TAG_NAMES
)

_DERIVED_TAG_NAMES = frozenset(
    {
        system.sys.always_on.name,
        system.sys.first_scan.name,
        system.sys.scan_counter.name,
        system.sys.scan_clock_toggle.name,
        system.sys.clock_10ms.name,
        system.sys.clock_100ms.name,
        system.sys.clock_500ms.name,
        system.sys.clock_1s.name,
        system.sys.clock_1m.name,
        system.sys.clock_1h.name,
        system.sys.mode_switch_run.name,
        system.sys.mode_run.name,
        system.sys.fixed_scan_mode.name,
        system.sys.battery_present.name,
        system.sys.scan_time_current_ms.name,
        system.sys.scan_time_fixed_setup_ms.name,
        system.sys.interrupt_scan_time_ms.name,
        system.sys.dt.name,
        system.rtc.year4.name,
        system.rtc.year2.name,
        system.rtc.month.name,
        system.rtc.day.name,
        system.rtc.weekday.name,
        system.rtc.hour.name,
        system.rtc.minute.name,
        system.rtc.second.name,
        system.firmware.main_ver_low.name,
        system.firmware.main_ver_high.name,
        system.firmware.sub_ver_low.name,
        system.firmware.sub_ver_high.name,
        system.storage.sd.ready.name,
        system.storage.sd.write_status.name,
        system.storage.sd.error.name,
        system.storage.sd.error_code.name,
    }
)

# SC3 is on when SD9 is even, so on the first scan (SD9 = 0) too, as a CLICK
# reads it; edge memory starts off at RUN, so it rises on the first scan.
_DERIVED_EDGE_TAGS: dict[str, Callable[[int], tuple[bool, bool]]] = {
    system.sys.scan_clock_toggle.name: lambda scan_id: (
        scan_id % 2 == 0,
        scan_id % 2 == 1,
    ),
}

_CLOCK_HALF_PERIODS = {
    system.sys.clock_10ms.name: 0.005,
    system.sys.clock_100ms.name: 0.050,
    system.sys.clock_500ms.name: 0.250,
    system.sys.clock_1s.name: 0.500,
    system.sys.clock_1m.name: 30.0,
    system.sys.clock_1h.name: 1800.0,
}

# A clock toggles when ``floor(timestamp / half_period)`` increments.  The
# timestamp is *meant* to advance on the dt grid, but it accumulates rounding
# error scan by scan.  It can then sit just below a grid-aligned ``k * half_period``
# boundary (e.g. 16.74999999999982 vs 16.75 at a counter Done that lands on a clock
# edge).  Adding a tiny epsilon to ``t / half_period`` before flooring gives the right
# phase when the timestamp sits exactly on a boundary, or a rounding step below it.
# The epsilon is far above realistic accumulation drift and far below the smallest
# per-scan ratio step (``dt / half_period``).  So it never moves a genuine mid-interval
# grid point across a boundary.
_CLOCK_SNAP_EPS = 1e-7


def clock_phase(timestamp: float, half_period: float) -> int:
    """Return the half-periods elapsed at *timestamp*, tolerating float drift."""
    return math.floor(timestamp / half_period + _CLOCK_SNAP_EPS)


def clock_high(timestamp: float, half_period: float) -> bool:
    """True when a system clock of *half_period* reads high at *timestamp*."""
    return clock_phase(timestamp, half_period) % 2 == 1


_MODE_RUN_KEY = "_sys.mode.run"
_BATTERY_PRESENT_KEY = "_sys.battery_present"
_SD_READY_KEY = "_sys.storage.sd.ready"
_SD_WRITE_STATUS_KEY = "_sys.storage.sd.write_status"
_SD_ERROR_KEY = "_sys.storage.sd.error"
_SD_ERROR_CODE_KEY = "_sys.storage.sd.error_code"

_SD_ERROR_NONE = 0
_SD_ERROR_MOUNT_FAILURE = 1
_SD_ERROR_LOAD_FAILURE = 2
_SD_ERROR_SAVE_FAILURE = 3

# The fault flags carry from scan to scan, as on a CLICK, and only an instruction
# clears one.  The scan start adds a missing flag as False and never clears one.
_FAULT_FLAG_NAMES = (
    system.fault.division_error.name,
    system.fault.math_operation_error.name,
    system.fault.out_of_range.name,
    system.fault.address_error.name,
)
# What SystemPointRuntime.on_scan_start() reads and clears, for the check that
# it would do nothing.  Keep these with the hook.
_SCAN_START_TAG_NAMES = (
    system.rtc.apply_date_error.name,
    system.rtc.apply_time_error.name,
    system.rtc.apply_date.name,
    system.rtc.apply_time.name,
    system.sys.cmd_mode_stop.name,
    system.sys.cmd_watchdog_reset.name,
)
_SCAN_START_TAGS = itemgetter(*_SCAN_START_TAG_NAMES)
# Read with a default and never bound by the hook: absent is off.
_SD_EJECT_NAME = system.storage.sd.eject_cmd.name
_SD_DELETE_ALL_NAME = system.storage.sd.delete_all_cmd.name
_SCAN_START_MEMORY_KEYS = (
    _MODE_RUN_KEY,
    _SD_WRITE_STATUS_KEY,
    _BATTERY_PRESENT_KEY,
    _SD_READY_KEY,
    _SD_ERROR_KEY,
    _SD_ERROR_CODE_KEY,
)
_SCAN_START_MEMORY = itemgetter(*_SCAN_START_MEMORY_KEYS)
_SCAN_TIME_MIN_NAME = system.sys.scan_time_min_ms.name
_SCAN_TIME_MAX_NAME = system.sys.scan_time_max_ms.name

# What the scan hooks bind on a state's first scan, whatever the rungs do.
HOOK_BOUND_TAG_NAMES = frozenset(
    {
        *_FAULT_FLAG_NAMES,
        *_SCAN_START_TAG_NAMES,
        _SCAN_TIME_MIN_NAME,
        _SCAN_TIME_MAX_NAME,
    }
)
# Everything the scan hooks' quiet checks read, for whoever has to keep them quiet.
HOOK_TAG_NAMES = HOOK_BOUND_TAG_NAMES | {_SD_EJECT_NAME, _SD_DELETE_ALL_NAME}
HOOK_MEMORY_KEYS = frozenset({*_SCAN_START_MEMORY_KEYS, "_dt"})

# Derived points that move with the scan id.
SCAN_DERIVED_TAG_NAMES = frozenset(
    {
        system.sys.first_scan.name,
        system.sys.scan_counter.name,
        system.sys.scan_clock_toggle.name,
    }
)

MODE_TAG_NAMES = frozenset({system.sys.mode_run.name, system.sys.mode_switch_run.name})

# The wall-clock fields, all whole seconds or coarser.
RTC_FIELD_TAG_NAMES = frozenset(
    {
        system.rtc.year4.name,
        system.rtc.year2.name,
        system.rtc.month.name,
        system.rtc.day.name,
        system.rtc.weekday.name,
        system.rtc.hour.name,
        system.rtc.minute.name,
        system.rtc.second.name,
    }
)

# The points that no scan can work out from a tag dump.  A dump made by pyrung lacks them.
NOT_IN_A_DUMP = (
    SCAN_DERIVED_TAG_NAMES
    | RTC_FIELD_TAG_NAMES
    | _CLOCK_HALF_PERIODS.keys()
    | {system.sys.scan_time_current_ms.name}
) - {system.sys.first_scan.name}

_DATE_AND_TIME = (
    system.rtc.year4.name,
    system.rtc.month.name,
    system.rtc.day.name,
    system.rtc.hour.name,
    system.rtc.minute.name,
    system.rtc.second.name,
)


def clock_in_tags(tags: Mapping[str, Any]) -> datetime | None:
    """Return the date and time that a dump's *tags* hold.

    Return None if a field is missing or the date is impossible.
    """
    try:
        return datetime(*(tags[name] for name in _DATE_AND_TIME))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def without_derived_points(
    state: SystemState, names: frozenset[str] = _DERIVED_TAG_NAMES
) -> SystemState:
    """Return *state* without the tags in *names*, or *state* itself if it has none of them.

    A read finds a stored tag before it asks :meth:`SystemPointRuntime.resolve`.  So a clock
    that a dump stored would never change.
    """
    stored = [name for name in names if name in state.tags]
    if not stored:
        return state
    tags = state.tags.evolver()
    for name in stored:
        del tags[name]
    return state.set(tags=tags.persistent())


def _span(low: int, high: int) -> tuple[int, ...]:
    return tuple(range(low, high + 1))


_BOTH = (False, True)

# Every value the runtime can give each system tag it writes, for the static facts.
# A system tag missing here holds its default until the ladder writes it.  None means
# too many values to list, so the facts make no claim about a copy of the tag.
RUNTIME_VALUES: dict[str, tuple[Any, ...] | None] = {
    system.sys.always_on.name: (True,),
    **{
        tag.name: _BOTH
        for tag in (
            system.sys.first_scan,
            system.sys.scan_clock_toggle,
            system.sys.clock_10ms,
            system.sys.clock_100ms,
            system.sys.clock_500ms,
            system.sys.clock_1s,
            system.sys.clock_1m,
            system.sys.clock_1h,
            system.sys.mode_switch_run,
            system.sys.mode_run,
            system.sys.fixed_scan_mode,
            system.sys.battery_present,
            system.rtc.apply_date_error,
            system.rtc.apply_time_error,
            system.storage.sd.ready,
            system.storage.sd.write_status,
            system.storage.sd.error,
        )
    },
    **{name: _BOTH for name in _FAULT_FLAG_NAMES},
    **{
        tag.name: None
        for tag in (
            system.sys.scan_counter,
            system.sys.scan_time_current_ms,
            system.sys.scan_time_min_ms,
            system.sys.scan_time_max_ms,
            system.sys.scan_time_fixed_setup_ms,
            system.sys.dt,
            # Any year a datetime holds, 1..9999.
            system.rtc.year4,
        )
    },
    system.rtc.year2.name: _span(0, 99),
    system.rtc.month.name: _span(1, 12),
    system.rtc.day.name: _span(1, 31),
    system.rtc.weekday.name: _span(1, 7),
    system.rtc.hour.name: _span(0, 23),
    system.rtc.minute.name: _span(0, 59),
    system.rtc.second.name: _span(0, 59),
    system.storage.sd.error_code.name: _span(_SD_ERROR_NONE, _SD_ERROR_SAVE_FAILURE),
}


def _click_weekday(value: datetime) -> int:
    # Click returns Sunday=1 ... Saturday=7.
    return ((value.weekday() + 1) % 7) + 1


def _raw_get_tag(ctx_or_state: ScanContext | SystemState, name: str, default: Any) -> Any:
    getter = getattr(ctx_or_state, "_get_tag_internal", None)
    if callable(getter):
        return getter(name, default)
    state = cast("SystemState", ctx_or_state)
    return state.tags.get(name, default)


def _raw_has_tag(ctx_or_state: ScanContext | SystemState, name: str) -> bool:
    checker = getattr(ctx_or_state, "_has_tag_internal", None)
    if callable(checker):
        return checker(name)
    state = cast("SystemState", ctx_or_state)
    return name in state.tags


def _raw_get_memory(ctx_or_state: ScanContext | SystemState, key: str, default: Any) -> Any:
    getter = getattr(ctx_or_state, "_get_memory_internal", None)
    if callable(getter):
        return getter(key, default)
    state = cast("SystemState", ctx_or_state)
    return state.memory.get(key, default)


def _raw_has_memory(ctx_or_state: ScanContext | SystemState, key: str) -> bool:
    checker = getattr(ctx_or_state, "_has_memory_internal", None)
    if callable(checker):
        return checker(key)
    state = cast("SystemState", ctx_or_state)
    return key in state.memory


_UNSET = object()


def _set_tags_if_changed(ctx: ScanContext, updates: dict[str, Any]) -> None:
    """Apply only the tag writes whose value differs from the current state.

    Skipping no-op writes keeps the tag-evolver clean so ``commit()`` can
    return a PMap structurally shared with the prior scan.  An unbound
    tag counts as "different" so the first write still materializes the
    binding — callers that reach into ``state.tags`` directly depend on
    system-point tags being present once seen.
    """
    changed: dict[str, Any] = {}
    for name, value in updates.items():
        current = _raw_get_tag(ctx, name, _UNSET)
        if current is _UNSET or current != value:
            changed[name] = value
    if changed:
        ctx._set_tags_internal(changed)


def _set_memory_if_changed(ctx: ScanContext, key: str, value: Any) -> None:
    current = _raw_get_memory(ctx, key, _UNSET)
    if current is _UNSET or current != value:
        ctx.set_memory(key, value)


class SystemPointRuntime:
    """Runtime resolver and lifecycle hooks for core system points."""

    def __init__(
        self,
        *,
        time_mode_getter: Callable[[], TimeMode],
        fixed_step_dt_getter: Callable[[], float],
        rtc_now_getter: Callable[[float], datetime],
        rtc_setter: Callable[[datetime, float], None],
    ) -> None:
        self._time_mode_getter = time_mode_getter
        self._fixed_step_dt_getter = fixed_step_dt_getter
        self._rtc_now_getter = rtc_now_getter
        self._rtc_setter = rtc_setter

    @property
    def read_only_tags(self) -> frozenset[str]:
        return READ_ONLY_SYSTEM_TAG_NAMES

    def is_read_only(self, name: str) -> bool:
        return name in READ_ONLY_SYSTEM_TAG_NAMES

    def is_system_point(self, name: str) -> bool:
        return name in SYSTEM_TAGS_BY_NAME

    def resolve(self, name: str, ctx_or_state: ScanContext | SystemState) -> tuple[bool, Any]:
        if name not in SYSTEM_TAGS_BY_NAME:
            return False, None

        if name not in _DERIVED_TAG_NAMES:
            tag = SYSTEM_TAGS_BY_NAME[name]
            return True, _raw_get_tag(ctx_or_state, tag.name, tag.default)

        if name == system.sys.always_on.name:
            return True, True
        if name == system.sys.first_scan.name:
            return True, ctx_or_state.scan_id == 0
        if name == system.sys.scan_counter.name:
            return True, ctx_or_state.scan_id % 32768
        if name == system.sys.scan_clock_toggle.name:
            return True, (ctx_or_state.scan_id % 2) == 0

        half_period = _CLOCK_HALF_PERIODS.get(name)
        if half_period is not None:
            return True, clock_high(ctx_or_state.timestamp, half_period)

        if name == system.sys.mode_switch_run.name or name == system.sys.mode_run.name:
            return True, bool(_raw_get_memory(ctx_or_state, _MODE_RUN_KEY, True))
        if name == system.sys.fixed_scan_mode.name:
            from pyrung.core.time_mode import TimeMode

            return True, self._time_mode_getter() == TimeMode.FIXED_STEP
        if name == system.sys.battery_present.name:
            return True, bool(_raw_get_memory(ctx_or_state, _BATTERY_PRESENT_KEY, True))
        if name == system.sys.scan_time_current_ms.name:
            return True, self._scan_time_current_ms(ctx_or_state)
        if name == system.sys.dt.name:
            return True, float(_raw_get_memory(ctx_or_state, "_dt", self._fixed_step_dt_getter()))
        if name == system.sys.scan_time_fixed_setup_ms.name:
            from pyrung.core.time_mode import TimeMode

            if self._time_mode_getter() == TimeMode.FIXED_STEP:
                return True, int(round(self._fixed_step_dt_getter() * 1000))
            return True, 0
        if name == system.sys.interrupt_scan_time_ms.name:
            return True, 0

        if name == system.storage.sd.ready.name:
            return True, bool(_raw_get_memory(ctx_or_state, _SD_READY_KEY, True))
        if name == system.storage.sd.write_status.name:
            return True, bool(_raw_get_memory(ctx_or_state, _SD_WRITE_STATUS_KEY, False))
        if name == system.storage.sd.error.name:
            return True, bool(_raw_get_memory(ctx_or_state, _SD_ERROR_KEY, False))
        if name == system.storage.sd.error_code.name:
            return True, int(_raw_get_memory(ctx_or_state, _SD_ERROR_CODE_KEY, _SD_ERROR_NONE))

        rtc_now = self._rtc_now(ctx_or_state)
        if name == system.rtc.year4.name:
            return True, rtc_now.year
        if name == system.rtc.year2.name:
            return True, rtc_now.year % 100
        if name == system.rtc.month.name:
            return True, rtc_now.month
        if name == system.rtc.day.name:
            return True, rtc_now.day
        if name == system.rtc.weekday.name:
            return True, _click_weekday(rtc_now)
        if name == system.rtc.hour.name:
            return True, rtc_now.hour
        if name == system.rtc.minute.name:
            return True, rtc_now.minute
        if name == system.rtc.second.name:
            return True, rtc_now.second

        return True, 0

    def scan_start_is_quiet(self, tags: Mapping[str, Any], memory: Mapping[str, Any]) -> bool:
        """Return whether :meth:`on_scan_start` would change nothing on a kernel's state.

        That holds when every status and command tag it clears is bound and False, every
        fault flag is bound, and no memory default is missing.  A compiled scan asks this
        first.  The check costs a few C calls, and the hook itself about twenty Python ones.
        """
        try:
            values = _SCAN_START_TAGS(tags)
            status = _SCAN_START_MEMORY(memory)
        except KeyError:
            return False
        return (
            values.count(False) == len(values)
            and all(name in tags for name in _FAULT_FLAG_NAMES)
            and not tags.get(_SD_EJECT_NAME, False)
            and not tags.get(_SD_DELETE_ALL_NAME, False)
            and status[0] is True  # mode run
            and status[1] is False  # SD write status
        )

    def scan_end_is_quiet(self, tags: Mapping[str, Any], dt: float) -> bool:
        """Return whether :meth:`on_scan_end` would change nothing for a scan of *dt*."""
        low = tags.get(_SCAN_TIME_MIN_NAME)
        high = tags.get(_SCAN_TIME_MAX_NAME)
        if type(low) is not int or type(high) is not int:
            return False
        return low <= int(round(dt * 1000)) <= high

    def on_scan_start(self, ctx: ScanContext) -> None:
        self._ensure_memory_defaults(ctx)
        self._clear_transient_status(ctx)
        self._process_rtc_apply(ctx)
        self._process_storage_sd_commands(ctx)
        self._process_mode_commands(ctx)

    def on_scan_end(self, ctx: ScanContext) -> None:
        current_ms = self._scan_time_current_ms(ctx)

        min_name = system.sys.scan_time_min_ms.name
        max_name = system.sys.scan_time_max_ms.name
        min_value = (
            current_ms
            if not _raw_has_tag(ctx, min_name)
            else min(int(_raw_get_tag(ctx, min_name, current_ms)), current_ms)
        )
        max_value = (
            current_ms
            if not _raw_has_tag(ctx, max_name)
            else max(int(_raw_get_tag(ctx, max_name, current_ms)), current_ms)
        )
        _set_tags_if_changed(
            ctx,
            {
                min_name: min_value,
                max_name: max_value,
            },
        )

    def _ensure_memory_defaults(self, ctx: ScanContext) -> None:
        if not _raw_has_memory(ctx, _MODE_RUN_KEY):
            ctx.set_memory(_MODE_RUN_KEY, True)
        if not _raw_has_memory(ctx, _BATTERY_PRESENT_KEY):
            ctx.set_memory(_BATTERY_PRESENT_KEY, True)
        if not _raw_has_memory(ctx, _SD_READY_KEY):
            ctx.set_memory(_SD_READY_KEY, True)
        if not _raw_has_memory(ctx, _SD_WRITE_STATUS_KEY):
            ctx.set_memory(_SD_WRITE_STATUS_KEY, False)
        if not _raw_has_memory(ctx, _SD_ERROR_KEY):
            ctx.set_memory(_SD_ERROR_KEY, False)
        if not _raw_has_memory(ctx, _SD_ERROR_CODE_KEY):
            ctx.set_memory(_SD_ERROR_CODE_KEY, _SD_ERROR_NONE)

    def _clear_transient_status(self, ctx: ScanContext) -> None:
        # A CLICK carries a fault flag raised by the last Math of a scan into the next
        # (``flag_carry``).  So this binds the flags and does not clear them.
        unbound = {name: False for name in _FAULT_FLAG_NAMES if not _raw_has_tag(ctx, name)}
        if unbound:
            ctx._set_tags_internal(unbound)
        updates = {
            system.rtc.apply_date_error.name: False,
            system.rtc.apply_time_error.name: False,
        }
        _set_tags_if_changed(ctx, updates)
        _set_memory_if_changed(ctx, _SD_WRITE_STATUS_KEY, False)

    def _process_rtc_apply(self, ctx: ScanContext) -> None:
        if bool(_raw_get_tag(ctx, system.rtc.apply_date.name, False)):
            self._apply_rtc_date(ctx)
        if bool(_raw_get_tag(ctx, system.rtc.apply_time.name, False)):
            self._apply_rtc_time(ctx)

        _set_tags_if_changed(
            ctx,
            {
                system.rtc.apply_date.name: False,
                system.rtc.apply_time.name: False,
            },
        )

    def _process_storage_sd_commands(self, ctx: ScanContext) -> None:
        command_names = (
            system.storage.sd.eject_cmd.name,
            system.storage.sd.delete_all_cmd.name,
        )
        has_command = any(bool(_raw_get_tag(ctx, name, False)) for name in command_names)
        if not has_command:
            return

        # Core runtime acknowledges SD commands without vendor-specific side effects.
        ctx.set_memory(_SD_WRITE_STATUS_KEY, True)
        ctx.set_memory(_SD_ERROR_KEY, False)
        ctx.set_memory(_SD_ERROR_CODE_KEY, _SD_ERROR_NONE)
        ctx._set_tags_internal({name: False for name in command_names})

    def _apply_rtc_date(self, ctx: ScanContext) -> None:
        rtc_now = self._rtc_now(ctx)
        try:
            target = datetime(
                int(_raw_get_tag(ctx, system.rtc.new_year4.name, 0)),
                int(_raw_get_tag(ctx, system.rtc.new_month.name, 1)),
                int(_raw_get_tag(ctx, system.rtc.new_day.name, 1)),
                rtc_now.hour,
                rtc_now.minute,
                rtc_now.second,
                rtc_now.microsecond,
            )
        except ValueError:
            ctx._set_tag_internal(system.rtc.apply_date_error.name, True)
            return

        self._rtc_setter(target, ctx.timestamp)

    def _apply_rtc_time(self, ctx: ScanContext) -> None:
        rtc_now = self._rtc_now(ctx)
        try:
            target = datetime(
                rtc_now.year,
                rtc_now.month,
                rtc_now.day,
                int(_raw_get_tag(ctx, system.rtc.new_hour.name, 0)),
                int(_raw_get_tag(ctx, system.rtc.new_minute.name, 0)),
                int(_raw_get_tag(ctx, system.rtc.new_second.name, 0)),
                rtc_now.microsecond,
            )
        except ValueError:
            ctx._set_tag_internal(system.rtc.apply_time_error.name, True)
            return

        self._rtc_setter(target, ctx.timestamp)

    def _process_mode_commands(self, ctx: ScanContext) -> None:
        mode_run = bool(_raw_get_memory(ctx, _MODE_RUN_KEY, True))
        if bool(_raw_get_tag(ctx, system.sys.cmd_mode_stop.name, False)):
            mode_run = False

        _set_memory_if_changed(ctx, _MODE_RUN_KEY, mode_run)
        _set_tags_if_changed(
            ctx,
            {
                system.sys.cmd_mode_stop.name: False,
                system.sys.cmd_watchdog_reset.name: False,
            },
        )

    def _scan_time_current_ms(self, ctx_or_state: ScanContext | SystemState) -> int:
        dt = float(_raw_get_memory(ctx_or_state, "_dt", self._fixed_step_dt_getter()))
        return int(round(dt * 1000))

    def _rtc_now(self, ctx_or_state: ScanContext | SystemState) -> datetime:
        return self._rtc_now_getter(ctx_or_state.timestamp)
