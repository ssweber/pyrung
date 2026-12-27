"""Read one cell of a rung firing record, for the tests."""

from __future__ import annotations

from typing import Any

from pyrung.core.rung_firings import (
    _MISSING_WRITE,
    RungFiringTimelines,
    _find_range,
    _value_at,
)


def value_at(records: RungFiringTimelines, rung: Any, tag: str, scan_id: int) -> Any:
    """Return the value that the rung wrote last, or a private sentinel for unknown or missing."""
    range_ = _find_range(records._value_timelines.get((rung, tag), ()), scan_id)
    return _MISSING_WRITE if range_ is None else _value_at(range_, scan_id)


def varied_on(records: RungFiringTimelines, rung: Any, tag: str, scan_id: int) -> bool:
    """Return whether the rung wrote more than one value to the tag on the scan."""
    return _find_range(records._varied_ranges.get((rung, tag), ()), scan_id) is not None
