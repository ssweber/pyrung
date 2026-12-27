"""Sparse-by-field capture of scan nondeterminism for replay.

The replay architecture reconstructs any historical ``SystemState`` by
forking from a checkpoint and re-running scans forward.  Re-running is
deterministic given ``(state, dt, patches, forces, rtc_base)``; only
those channels need to be recorded.

``ScanLog`` stores them as sparse side-structures keyed by ``scan_id``:

- ``patches_by_scan`` — scans where a ``plc.patch()`` was drained.
- ``force_changes_by_scan`` — scans where the force map changed from
  its prior state.  Checkpoints additionally write a full snapshot
  here (replay correctness invariant, enforced at the checkpoint
  write site — not here).
- ``rtc_base_changes`` — scans where ``_set_rtc_internal`` was called.
- ``dts`` — dense per-scan ``dt`` values, populated only in REALTIME
  mode (in FIXED_STEP mode the PLC's constant ``_dt`` is authoritative
  and replay reads it from config).
- ``lifecycle_events`` — ``stop``/``reboot``/``battery_present``
  operations that happen between scans.

Idle scans contribute **zero bytes**: if nothing happened on scan N,
no key lands in any sparse dict and (in FIXED_STEP) no array slot is
added.  This is the whole point of the sparse-by-field layout.
"""

from __future__ import annotations

import array
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from pyrung.core.time_mode import TimeMode


LifecycleKind = Literal["stop", "reboot", "battery_present"]


@dataclass(frozen=True)
class IoSubmitRecord:
    """Recorded tag writes for an I/O submit (send/receive start)."""

    tag_writes: tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class IoResultRecord:
    """Recorded result of an I/O drain (send/receive completion)."""

    ok: bool
    exception_code: int
    values: tuple[Any, ...]
    tag_writes: tuple[tuple[str, Any], ...]


@dataclass(frozen=True)
class LifecycleEvent:
    """A lifecycle operation between scans.

    ``at_scan_id`` is the would-be-next scan_id at the time of the
    event — i.e., ``state.scan_id + 1`` when the event fired.  If that
    scan never executes, the event is vestigial for replay purposes
    (but kept as a timeline record).

    ``value`` is used only by ``battery_present`` (True/False).  For
    other kinds it is ``None``.
    """

    at_scan_id: int
    kind: LifecycleKind
    value: bool | None = None


@dataclass(frozen=True)
class ScanLogSnapshot:
    """Atomic frozen view of a ``ScanLog`` for a replay consumer.

    Returned by ``ScanLog.snapshot()``.  The ``dts`` ``array.array`` is
    a deep copy — the live log may append to or trim its underlying
    array while the snapshot is in use, and a bare reference would
    produce stale or crashing reads.  The sparse dicts are shallow
    copies; their inner values are immutable (patches were drained,
    forces are rebuilt per mutation, RTC tuples are frozen).
    """

    base_scan: int
    patches_by_scan: Mapping[int, Mapping[str, Any]]
    force_changes_by_scan: Mapping[int, Mapping[str, Any]]
    rtc_base_changes: Mapping[int, tuple[datetime, float]]
    dts: array.array | None
    lifecycle_events: tuple[LifecycleEvent, ...]
    io_submits_by_scan: Mapping[int, Mapping[str, IoSubmitRecord]]
    io_drains_by_scan: Mapping[int, Mapping[str, IoResultRecord]]
    rtc_origin: tuple[datetime, float] | None = None

    def rtc_base_at(self, scan_id: int) -> tuple[datetime, float] | None:
        """Return the RTC base in effect at ``scan_id``, as :meth:`ScanLog.rtc_base_at` does."""
        return _rtc_base_at(self.rtc_base_changes, self.rtc_origin, scan_id)

    def forces_at(self, scan_id: int) -> Mapping[str, Any]:
        """Return the forces that scan ``scan_id`` held, as :meth:`ScanLog.forces_at` does."""
        return _forces_at(self.force_changes_by_scan, scan_id)


def _forces_at(changes: Mapping[int, Mapping[str, Any]], scan_id: int) -> Mapping[str, Any]:
    latest = max((scan for scan in changes if scan <= scan_id), default=None)
    return {} if latest is None else changes[latest]


def _rtc_base_at(
    changes: Mapping[int, tuple[datetime, float]],
    origin: tuple[datetime, float] | None,
    scan_id: int,
) -> tuple[datetime, float] | None:
    latest = max((scan for scan in changes if scan <= scan_id), default=None)
    return origin if latest is None else changes[latest]


class ScanLog:
    """Live, append-only record of scan nondeterminism."""

    def __init__(self, *, time_mode: TimeMode, base_scan: int = 0) -> None:
        from pyrung.core.time_mode import TimeMode as _TimeMode

        self._base_scan = base_scan
        self._patches_by_scan: dict[int, dict[str, Any]] = {}
        self._force_changes_by_scan: dict[int, dict[str, Any]] = {}
        self._rtc_base_changes: dict[int, tuple[datetime, float]] = {}
        # The base in effect before the first change in the dict above.  It is None while
        # nothing has changed. The runner's current base is then the answer for every scan.
        self._rtc_origin: tuple[datetime, float] | None = None
        self._dts: array.array[float] | None = (
            array.array("d") if time_mode == _TimeMode.REALTIME else None
        )
        self._lifecycle_events: list[LifecycleEvent] = []
        self._io_submits_by_scan: dict[int, dict[str, IoSubmitRecord]] = {}
        self._io_drains_by_scan: dict[int, dict[str, IoResultRecord]] = {}

    @property
    def base_scan(self) -> int:
        return self._base_scan

    @property
    def records_dt(self) -> bool:
        return self._dts is not None

    def record_patches(self, scan_id: int, patches: Mapping[str, Any]) -> None:
        """Record patches applied on ``scan_id``.  No-op if empty."""
        if patches:
            self._patches_by_scan[scan_id] = dict(patches)

    def record_force_changes(self, scan_id: int, forces: Mapping[str, Any]) -> None:
        """Record the full force map as it stood for ``scan_id``.

        Called only when the force map has changed since the prior
        record, or at checkpoint scans (where the replay invariant
        requires an unconditional write — enforced by the caller).
        """
        self._force_changes_by_scan[scan_id] = dict(forces)

    def forces_at(self, scan_id: int) -> Mapping[str, Any]:
        """Return the forces that scan ``scan_id`` held.

        The answer is the latest record at or before the scan.  A scan before the first
        record held no force.
        """
        return _forces_at(self._force_changes_by_scan, scan_id)

    def forced_names_between(self, first: int | None, last: int | None) -> set[str]:
        """Return the tags forced in the records from scan *first* through scan *last*.

        None for *first* means the oldest record.  None for *last* means the newest.
        """
        return {
            name
            for at, forces in self._force_changes_by_scan.items()
            if (first is None or at >= first) and (last is None or at <= last)
            for name in forces
        }

    def record_rtc_base_change(
        self,
        scan_id: int,
        base: datetime,
        base_sim_time: float,
        *,
        previous: tuple[datetime, float],
    ) -> None:
        """Record an RTC base update that takes effect at ``scan_id``.

        *previous* is the base that the update replaces.  Scans before the first change
        still ran on it, and a replay anchored there has to know it.
        """
        if self._rtc_origin is None and not self._rtc_base_changes:
            self._rtc_origin = (previous[0], float(previous[1]))
        self._rtc_base_changes[scan_id] = (base, float(base_sim_time))

    def rtc_base_at(self, scan_id: int) -> tuple[datetime, float] | None:
        """Return the ``(base, base sim time)`` in effect at ``scan_id``.

        Return None when no change has been recorded.  The runner's current base then
        applies.
        """
        return _rtc_base_at(self._rtc_base_changes, self._rtc_origin, scan_id)

    def record_dt(self, scan_id: int, dt: float) -> None:
        """Record ``dt`` for ``scan_id`` in REALTIME mode.  No-op in FIXED_STEP."""
        if self._dts is None:
            return
        index = scan_id - self._base_scan
        if index < 0:
            return
        while len(self._dts) <= index:
            self._dts.append(0.0)
        self._dts[index] = float(dt)

    def record_lifecycle(self, event: LifecycleEvent) -> None:
        self._lifecycle_events.append(event)

    def record_io_submit(self, scan_id: int, key: str, record: IoSubmitRecord) -> None:
        self._io_submits_by_scan.setdefault(scan_id, {})[key] = record

    def record_io_drain(self, scan_id: int, key: str, record: IoResultRecord) -> None:
        self._io_drains_by_scan.setdefault(scan_id, {})[key] = record

    def clone(self, up_to: int | None = None) -> ScanLog:
        """Return an independent copy, optionally keeping only scans ``<= up_to``.

        Used by ``PLC.fork`` so a fork *inherits* its parent's recorded history
        instead of starting a fresh log — the child continues one continuous
        recording (the parent's patches/forces up to the fork point, then its
        own), so a chain of forks accumulates the whole drive rather than only
        the last segment.
        """
        keep = (lambda s: True) if up_to is None else (lambda s: s <= up_to)
        copy = ScanLog.__new__(ScanLog)
        copy._base_scan = self._base_scan
        copy._patches_by_scan = {s: dict(v) for s, v in self._patches_by_scan.items() if keep(s)}
        copy._force_changes_by_scan = {
            s: dict(v) for s, v in self._force_changes_by_scan.items() if keep(s)
        }
        copy._rtc_base_changes = {s: v for s, v in self._rtc_base_changes.items() if keep(s)}
        copy._rtc_origin = self._rtc_origin
        if self._dts is None:
            copy._dts = None
        elif up_to is None:
            copy._dts = array.array("d", self._dts)
        else:
            end = max(0, up_to - self._base_scan + 1)
            copy._dts = array.array("d", self._dts[:end])
        copy._lifecycle_events = [e for e in self._lifecycle_events if keep(e.at_scan_id)]
        copy._io_submits_by_scan = {
            s: dict(v) for s, v in self._io_submits_by_scan.items() if keep(s)
        }
        copy._io_drains_by_scan = {
            s: dict(v) for s, v in self._io_drains_by_scan.items() if keep(s)
        }
        return copy

    def snapshot(self) -> ScanLogSnapshot:
        """Return a frozen view of the log, safe to outlive further writes."""
        return ScanLogSnapshot(
            base_scan=self._base_scan,
            patches_by_scan={k: dict(v) for k, v in self._patches_by_scan.items()},
            force_changes_by_scan={k: dict(v) for k, v in self._force_changes_by_scan.items()},
            rtc_base_changes=dict(self._rtc_base_changes),
            dts=array.array("d", self._dts) if self._dts is not None else None,
            lifecycle_events=tuple(self._lifecycle_events),
            io_submits_by_scan=dict(self._io_submits_by_scan),
            io_drains_by_scan=dict(self._io_drains_by_scan),
            rtc_origin=self._rtc_origin,
        )

    def trim_before(self, scan_id: int) -> None:
        """Advance the replay horizon: drop all log entries for scans < scan_id.

        After this call, replay_to(k) for k < scan_id is unsupported —
        the inputs needed to reconstruct those scans are gone.  The
        caller is responsible for trimming checkpoints in lockstep so
        that at least one anchor at or after scan_id survives.

        No-op if scan_id <= base_scan (nothing to drop).
        """
        if scan_id <= self._base_scan:
            return
        # The clock at the horizon stays in effect after the change that set it is dropped.
        self._rtc_origin = self.rtc_base_at(scan_id - 1)
        for d in (
            self._patches_by_scan,
            self._force_changes_by_scan,
            self._rtc_base_changes,
            self._io_submits_by_scan,
            self._io_drains_by_scan,
        ):
            for k in [k for k in d if k < scan_id]:
                del d[k]
        if self._dts is not None:
            drop = scan_id - self._base_scan
            if drop > 0:
                del self._dts[:drop]
            self._base_scan = scan_id
        else:
            self._base_scan = scan_id
        self._lifecycle_events = [e for e in self._lifecycle_events if e.at_scan_id >= scan_id]

    def bytes_estimate(self) -> int:
        """Rough memory estimate for tests and benchmarking.

        Undercount vs. real Python overhead, but stable under the
        sparse-by-field property — idle scans return ~0 bytes.
        """
        size = 0
        for patches in self._patches_by_scan.values():
            size += 80 + 40 * len(patches)
        for forces in self._force_changes_by_scan.values():
            size += 80 + 40 * len(forces)
        size += 48 * len(self._rtc_base_changes)
        if self._dts is not None:
            size += 8 * len(self._dts)
        size += 48 * len(self._lifecycle_events)
        for submits in self._io_submits_by_scan.values():
            size += 80 + 80 * len(submits)
        for drains in self._io_drains_by_scan.values():
            size += 80 + 120 * len(drains)
        return size
