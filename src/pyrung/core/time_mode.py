"""Time modes for PLC simulation."""

from __future__ import annotations

import math
from enum import Enum
from fractions import Fraction
from functools import lru_cache
from typing import Literal


class TimeMode(Enum):
    """Simulation time modes.

    FIXED_STEP: Each scan advances by a fixed dt, regardless of wall clock.
                Use for unit tests and deterministic simulations.

    REALTIME: Simulation clock tracks actual elapsed time.
              Use for integration tests and hardware-in-loop.
    """

    FIXED_STEP = "fixed_step"
    REALTIME = "realtime"


class TimeUnit(Enum):
    """Timer time units.

    The accumulator stores integer values in the specified unit.  Elapsed time
    counts in whole nanoseconds, with ``ns`` nanoseconds to a unit (see :func:`dt_to_ns`).
    So the scan a timer is done on does not depend on the unit it counts in.
    """

    Tms = "milliseconds"  # 1 unit = 1 ms, multiply dt by 1000
    Ts = "seconds"  # 1 unit = 1 second
    Tm = "minutes"  # 1 unit = 1 minute, divide dt by 60
    Th = "hours"  # 1 unit = 1 hour, divide dt by 3600
    Td = "days"  # 1 unit = 1 day, divide dt by 86400

    ns: int  # nanoseconds to one unit

    def dt_to_units(self, dt_seconds: float) -> float:
        """Convert dt in seconds to timer units, as an estimate of a timer's rate.

        Timers themselves count through :func:`dt_to_ns`, because this float loses
        time when summed.
        """
        match self:
            case TimeUnit.Tms:
                return dt_seconds * 1000
            case TimeUnit.Ts:
                return dt_seconds
            case TimeUnit.Tm:
                return dt_seconds / 60
            case TimeUnit.Th:
                return dt_seconds / 3600
            case TimeUnit.Td:
                return dt_seconds / 86400


TimeUnit.Tms.ns = 1_000_000
TimeUnit.Ts.ns = 1_000_000_000
TimeUnit.Tm.ns = 60_000_000_000
TimeUnit.Th.ns = 3_600_000_000_000
TimeUnit.Td.ns = 86_400_000_000_000


# The least slack that clock_slack() allows, as a fraction of dt.
RUN_FOR_TOLERANCE = 1e-6

# The most that one float addition can be off, as a fraction of its result, doubled
# for safety.
_ADD_ERROR = 2.0**-52


def checked_scan_time(dt: float) -> float:
    """Return *dt* as a float, or raise ``ValueError`` unless it is finite and more than 0.

    A run that waits for time divides by dt.  A dt of 0 never moves the clock.  An
    infinite dt makes a scan raise ``OverflowError``.
    """
    dt = float(dt)
    if not math.isfinite(dt) or dt <= 0:
        raise ValueError(
            f"dt must be more than 0 seconds (got {dt}). "
            "Pass the scan time in seconds, such as dt=0.010."
        )
    return dt


def clock_slack(seconds: float, largest_clock: float, dt: float) -> float:
    """Return how far a float clock can drift while it counts off *seconds* in steps of *dt*.

    The clock adds dt as a float on each scan.  Each addition can be off by a tiny
    fraction of the clock's value.  So the error grows with the number of scans and with
    the size of the clock.  *largest_clock* is the largest value the clock reads on the
    way.  The slack never goes past dt / 4, so a part scan still counts as a scan.
    """
    dt = abs(dt)
    scans = abs(seconds) / dt
    drift = scans * abs(largest_clock) * _ADD_ERROR
    return min(dt * RUN_FOR_TOLERANCE + drift, dt / 4)


def run_for_deadline(start: float, seconds: float, dt: float) -> float:
    """Return the clock reading at which a run of *seconds* from *start* may stop.

    Every run that waits for time keeps scanning while the clock reads less than this.
    So it runs whole scans until at least *seconds* have passed, and ``run_for(0.25)`` at
    dt=0.1 runs 3 scans.  The deadline sits early by :func:`clock_slack`.  Without that,
    ``run_for(5)`` at dt=0.1 would run 51 scans, because 50 additions of 0.1 come to
    4.999999999999998.  The slack grows with the length of the run, because the float
    error grows with every addition.
    """
    end = start + seconds
    return end - clock_slack(seconds, max(abs(start), abs(end)), dt)


# How far a dt may move to become whole nanoseconds.  A clock read as a float carries
# noise of a fraction of a nanosecond.  At a scan of a millisecond that is well under
# this.  A dt of 2**-20 s is 953.67 ns.  Rounding it to 954 ns would move it by 3 parts
# in 10000, and that would lose time.
_WHOLE_NS_WITHIN = 1e-6


@lru_cache(maxsize=64)
def dt_to_ns(dt_seconds: float) -> int | Fraction:
    """Return the time a scan of *dt_seconds* takes, in nanoseconds, with nothing lost in a sum.

    A dt written as a decimal becomes that many whole nanoseconds, with the float's own
    rounding gone: 0.1 is 100_000_000.  A dt that is too fine for that and is a plain
    ratio (1/3, 1/1024) stays that ratio exactly, as a ``Fraction``.  A measured dt,
    whose last digits are float noise, becomes the nearest whole nanosecond where that
    barely moves it.  Any other dt is the float's own value, exactly, as a ``Fraction``.
    """
    exact = Fraction(dt_seconds).limit_denominator(1_000_000)
    if float(exact) == dt_seconds:
        ns = exact * 1_000_000_000
        return ns.numerator if ns.denominator == 1 else ns
    scaled = dt_seconds * 1e9
    nearest = round(scaled)
    if abs(scaled - nearest) <= scaled * _WHOLE_NS_WITHIN:
        return nearest
    return Fraction(dt_seconds) * 1_000_000_000


# fmt: off
TimeUnitStr = Literal[
    # canonical
    "Tms", "Ts", "Tm", "Th", "Td",
    # short
    "ms", "s", "min", "m", "h", "d",
    # long
    "milliseconds", "millisecond", "msec",
    "seconds", "second", "sec",
    "minutes", "minute",
    "hours", "hour", "hr",
    "days", "day",
]
# fmt: on

_VALID_UNITS: dict[str, TimeUnit] = {m.name: m for m in TimeUnit}

UNIT_MAP: dict[str, str] = {
    "days": "Td",
    "day": "Td",
    "d": "Td",
    "hours": "Th",
    "hour": "Th",
    "hr": "Th",
    "h": "Th",
    "minutes": "Tm",
    "minute": "Tm",
    "min": "Tm",
    "m": "Tm",
    "seconds": "Ts",
    "second": "Ts",
    "sec": "Ts",
    "s": "Ts",
    "milliseconds": "Tms",
    "millisecond": "Tms",
    "msec": "Tms",
    "ms": "Tms",
}


def normalize_unit(unit: str) -> str:
    """Normalize a time unit string to its canonical form.

    ``"ms"``, ``"sec"``, ``"min"``, ``"hour"``, ``"day"`` (and plurals,
    abbreviations, T-prefixed forms) → ``"Tms"``/``"Ts"``/``"Tm"``/``"Th"``/``"Td"``.
    """
    key = unit.lower().strip()
    if key == "t":
        raise ValueError("ambiguous time unit 'T'; use one of: ms, s, min, h, d")
    # Strip leading 't' so "tms" → "ms", "ts" → "s", etc.
    stripped = key.lstrip("t")
    if stripped in UNIT_MAP:
        return UNIT_MAP[stripped]
    if key in UNIT_MAP:
        return UNIT_MAP[key]
    raise ValueError(f"unknown time unit '{unit}'; use one of: ms, s, min, h, d")


def _parse_time_unit(value: str) -> TimeUnit:
    """Convert a string unit name to a TimeUnit enum member."""
    return _VALID_UNITS[normalize_unit(value)]
