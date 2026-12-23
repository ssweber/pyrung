"""ScanContext - Batched write context for a single scan cycle.

Optimizes performance by batching all tag/memory updates within a scan,
reducing object allocation from O(instructions) to O(1) per scan while
preserving read-after-write visibility.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from math import copysign
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from pyrsistent import PMap, pmap

from pyrung.core._messages import read_only_system_point

if TYPE_CHECKING:
    from pyrung.core.input_overrides import TakenPatches
    from pyrung.core.runner import PLC
    from pyrung.core.scan_log import IoResultRecord, IoSubmitRecord
    from pyrung.core.state import SystemState

TagResolver = Callable[[str, Any], tuple[bool, Any]]
OccurrenceDomain = Literal["tag", "memory"]
ReadOccurrenceOrigin = Literal["entry", "resolved", "default", "pending"]
OccurrenceSourceToken = object
ReadOccurrenceSink = Callable[
    [OccurrenceDomain, str, Any, ReadOccurrenceOrigin, OccurrenceSourceToken | None],
    None,
]
WriteOccurrenceSink = Callable[
    [OccurrenceDomain, str, Any, Any],
    OccurrenceSourceToken,
]

# Read-path sentinel.  A hot lookup caches the ``state.tags`` and ``state.memory`` pmaps
# once.  It then probes them a single time with try/except, instead of ``in`` plus ``[]``.
_MISSING = object()


def refused_inside_its_own_scan() -> RuntimeError:
    """Return the error that a PLC raises for a call that only fits between scans.

    A function that the PLC's own scan is calling made the call.
    """
    return RuntimeError(
        "A run_function or run_enabled_function called step(), run(), run_for(), run_until(), "
        "start(), stop() or reboot(), or set battery_present, on the PLC that is running it. "
        "A PLC cannot do that in the middle of its own scan. "
        "Set a tag through outs= and act on it from outside the scan. To scan from inside the "
        "function, use another PLC or a CompiledPLC. You can make one with fork()."
    )


def same_stored_value(old: Any, new: Any) -> bool:
    """Return whether storing *new* over *old* leaves the same value, type and sign of zero.

    ``==`` is not enough.  If a state kept the old object when ``False`` was written over
    ``0``, or ``-0.0`` over ``0.0``, the stored value would depend on when it was last
    published.  A compiled range publishes sparsely.  What a tag holds is what was last
    written to it.
    """
    if old is new:
        return True
    if type(old) is not type(new) or old != new:
        return False
    return type(new) is not float or new != 0.0 or copysign(1.0, old) == copysign(1.0, new)


def _commit_changed(base: PMap, pending: Mapping[str, Any], read: Mapping[str, Any]) -> PMap:
    """Publish only final values that differ from the immutable scan base.

    *read* is what the scan read *base* through.  It is the base itself, or a plain dict of it.
    """
    evolver = None
    for key, value in pending.items():
        if same_stored_value(read.get(key, _MISSING), value):
            continue
        if evolver is None:
            evolver = base.evolver()
        evolver[key] = value
    return base if evolver is None else evolver.persistent()


class RungId(NamedTuple):
    """Identity of an executed rung for node-granular firing capture.

    ``subroutine`` is ``None`` for a top-level (main) rung and the
    subroutine name for a rung executed inside a ``call()``.  ``rung_index``
    is 0-based within that scope.  Used as the key of the node-level firing
    timeline and to build user-facing labels like ``"MySub:3"``.
    """

    subroutine: str | None
    rung_index: int


class ConditionView:
    """Read-only view of tag/memory state for one row's condition evaluation.

    A row is a rung's trunk, a branch, a continued rung or a For-body rung.  A row reads
    its contacts when the solve reaches it, so the contacts see the writes of the rows
    above it.  A row reads its contacts before its outputs write.

    A *live* view (``live=True``) reads the context's pending writes directly.  The
    interpreter's natural path takes one view for each row and drops it once the row is
    evaluated.  Its edge contacts still compare against the memory as it was before the
    row.  ``_hold_memory`` does this: the row's scan stores each edge site's new bit, and
    the view keeps the old one.

    A *frozen* view copies the pending writes when it is taken.  A box reads its enable
    and pins through a view taken at box entry, so no pin sees the box's own writes.
    Observers hold frozen views to re-evaluate a row after the scan.
    """

    __slots__ = (
        "_state",
        "_tags",
        "_memory",
        "_tags_snapshot",
        "_memory_snapshot",
        "_resolver",
        "_scope_token",
        "_read_sink",
        "_tag_source_snapshot",
        "_memory_source_snapshot",
        "_edge_prior",
        "_live",
    )

    def __init__(self, ctx: ScanContext, *, live: bool = False) -> None:
        self._state: SystemState = ctx._state
        self._tags: Mapping[str, Any] = ctx._state_tags_read
        self._memory: PMap = ctx._state_memory
        self._resolver = ctx._resolver
        self._scope_token = ctx._condition_scope_token
        self._read_sink = ctx._read_sink
        # The edge memory as it was before this view's row was scanned, by key.  Each
        # entry also holds the origin and definition of the read.  Only live views use it.
        self._edge_prior: dict[str, tuple[Any, ReadOccurrenceOrigin, Any]] | None = None
        self._live = live
        if live:
            self._tags_snapshot: dict[str, Any] = ctx._tags_pending
            self._memory_snapshot: dict[str, Any] = ctx._memory_pending
            self._tag_source_snapshot = ctx._tag_write_sources
            self._memory_source_snapshot = ctx._memory_write_sources
            return
        self._tags_snapshot = ctx._tags_pending.copy()
        self._memory_snapshot = ctx._memory_pending.copy()
        self._tag_source_snapshot = (
            ctx._tag_write_sources.copy() if ctx._tag_write_sources is not None else None
        )
        self._memory_source_snapshot = (
            ctx._memory_write_sources.copy() if ctx._memory_write_sources is not None else None
        )

    @property
    def live(self) -> bool:
        """Return whether this view reads the context's pending writes as they happen."""
        return self._live

    def _hold_memory(self, key: str) -> None:
        """Keep *key*'s memory as this view sees it now, before its row stores a new value.

        This applies to the edge sites of a live view.  A frozen view already holds it.
        """
        if not self._live:
            return
        held = self._edge_prior
        if held is None:
            held = self._edge_prior = {}
        elif key in held:
            return
        snap = self._memory_snapshot
        value = snap.get(key, _MISSING)
        if value is not _MISSING:
            sources = self._memory_source_snapshot
            held[key] = (value, "pending", sources.get(key) if sources is not None else None)
            return
        try:
            held[key] = (self._memory[key], "entry", None)
        except KeyError:
            held[key] = (_MISSING, "default", None)

    def get_tag(self, name: str, default: Any = None) -> Any:
        snap = self._tags_snapshot
        value = snap.get(name, _MISSING)
        source = None
        if value is not _MISSING:
            origin: ReadOccurrenceOrigin = "pending"
            if self._tag_source_snapshot is not None:
                source = self._tag_source_snapshot.get(name)
        else:
            try:
                value = self._tags[name]
                origin = "entry"
            except KeyError:
                if self._resolver is not None:
                    resolved, value = self._resolver(name, self)
                    if not resolved:
                        value = default
                        origin = "default"
                    else:
                        origin = "resolved"
                else:
                    value = default
                    origin = "default"
        sink = self._read_sink
        if sink is not None:
            sink("tag", name, value, origin, source)
        return value

    def get_memory(self, key: str, default: Any = None) -> Any:
        held = self._edge_prior
        if held is not None and key in held:
            value, origin, source = held[key]
            if value is _MISSING:
                value = default
            sink = self._read_sink
            if sink is not None:
                sink("memory", key, value, origin, source)
            return value
        snap = self._memory_snapshot
        value = snap.get(key, _MISSING)
        source = None
        if value is not _MISSING:
            origin: ReadOccurrenceOrigin = "pending"
            if self._memory_source_snapshot is not None:
                source = self._memory_source_snapshot.get(key)
        else:
            try:
                value = self._memory[key]
                origin = "entry"
            except KeyError:
                value = default
                origin = "default"
        sink = self._read_sink
        if sink is not None:
            sink("memory", key, value, origin, source)
        return value

    def _get_tag_internal(self, name: str, default: Any = None) -> Any:
        snap = self._tags_snapshot
        value = snap.get(name, _MISSING)
        if value is not _MISSING:
            return value
        try:
            return self._tags[name]
        except KeyError:
            return default

    def _has_tag_internal(self, name: str) -> bool:
        return name in self._tags_snapshot or name in self._tags

    def _get_memory_internal(self, key: str, default: Any = None) -> Any:
        held = self._edge_prior
        if held is not None and key in held:
            value = held[key][0]
            return default if value is _MISSING else value
        snap = self._memory_snapshot
        value = snap.get(key, _MISSING)
        if value is not _MISSING:
            return value
        try:
            return self._memory[key]
        except KeyError:
            return default

    def _has_memory_internal(self, key: str) -> bool:
        held = self._edge_prior
        if held is not None and key in held:
            return held[key][0] is not _MISSING
        return key in self._memory_snapshot or key in self._memory

    @property
    def scan_id(self) -> int:
        return self._state.scan_id

    @property
    def timestamp(self) -> float:
        return self._state.timestamp

    @property
    def original_state(self) -> SystemState:
        return self._state

    @property
    def scope_token(self) -> object:
        return self._scope_token


class ScanContext:
    """Batched write context for a single scan cycle.

    Collects all tag and memory writes during a scan cycle, then commits
    them all at once to produce a new SystemState. Provides read-after-write
    visibility so subsequent instructions in the same scan see updated values.

    Attributes:
        _state: The original SystemState (immutable, not modified).
        _tags_pending: Fast lookup dict for pending tag writes.
        _memory_pending: Fast lookup dict for pending memory writes.
    """

    __slots__ = (
        "_state",
        "_state_tags",
        "_state_tags_read",
        "_state_memory",
        "_tags_pending",
        "_memory_pending",
        "_capture_stack",
        "_current_node_id",
        "_read_sink",
        "_write_sink",
        "_tag_write_sources",
        "_memory_write_sources",
        "_resolver",
        "_read_only_tags",
        "_pinned",
        "_guarded",
        "_forces_applied",
        "_condition_snapshot",
        "_condition_scope_token",
        "_rung_firings",
        "_rung_firing_varied",
        "_node_firings",
        "_node_firing_varied",
        "_runner",
        "function_calls",
        "_known_result",
        "_io_submit_staging",
        "_io_drain_staging",
        "_replay_io_submits",
        "_replay_io_drains",
        "_is_replay_io",
        "_taken_patches",
    )

    def __init__(
        self,
        state: SystemState,
        *,
        resolver: TagResolver | None = None,
        read_only_tags: frozenset[str] = frozenset(),
        runner: PLC | None = None,
        replay_io: tuple[Mapping[str, IoSubmitRecord], Mapping[str, IoResultRecord]] | None = None,
        state_tags_read: Mapping[str, Any] | None = None,
    ) -> None:
        """Create a new ScanContext from a SystemState.

        Args:
            state: The current system state to build upon.
            resolver: Optional fallback for unresolved tag reads.
            read_only_tags: System points that must not be written.
            runner: The PLC this scan belongs to, if any.  It says which
                tag names at least one rung reads: when that is non-None,
                :meth:`capturing_rung` drops writes to tags outside the
                set — the firing log is consumed by the simulator's own
                analysis APIs, which by definition don't ask about unread
                tags.  ``None`` bypasses the filter (escape hatch).  It
                also refuses to scan, stop, reboot or set its battery
                during :meth:`call_user_function`.
            replay_io: When replaying, a pair of (submits, drains)
                for this scan.  ``None`` during live execution.
        """
        self._state = state
        self._state_tags: PMap = state.tags
        self._state_tags_read: Mapping[str, Any] = (
            self._state_tags if state_tags_read is None else state_tags_read
        )
        self._state_memory: PMap = state.memory
        self._tags_pending: dict[str, Any] = {}
        self._memory_pending: dict[str, Any] = {}
        # Each journal entry is ``[last_attempted_value, varied]``.  The
        # entry-state value is intentionally absent: varied means two writes
        # in this scope attempted unequal after-values.
        self._capture_stack: list[dict[str, list[Any]]] = []
        # Identity of the subroutine rung whose ``capturing_node`` scope is
        # currently open, or ``None`` at main scope.  Read by observers
        # (ConditionViewCapture) so they key subroutine rungs by the same
        # ``RungId`` as the node firing timeline — one source of truth.
        self._current_node_id: RungId | None = None
        # Optional exact read sink. During one selected interpreted replay it
        # receives the observed value, origin, and pending-definition token;
        # compatibility read-footprint projections are derived from that same
        # event stream. ``None`` on normal scans, so the hot path pays only a
        # nullable callback check.
        self._read_sink: ReadOccurrenceSink | None = None
        # Optional immediate write sink paired with ``_read_sink`` during one
        # selected interpreted replay. Normal scans pay only this nullable
        # callback check; no ordered journal is allocated unless an observer
        # installs the sink.
        self._write_sink: WriteOccurrenceSink | None = None
        # Definition tokens for pending values during an observed replay.
        # The write sink creates each token; ConditionView freezes these maps
        # beside its pending values so a later read names the definition it
        # actually observed, even if execution subsequently rewrites the tag.
        self._tag_write_sources: dict[str, OccurrenceSourceToken] | None = None
        self._memory_write_sources: dict[str, OccurrenceSourceToken] | None = None
        self._resolver = resolver
        self._read_only_tags = read_only_tags
        # The forced tags.  Every write to one of them is dropped for the rest of the scan,
        # as a CLICK override drops it.  ``_guarded`` joins them to the read-only tags so a
        # write checks one set.
        self._pinned: frozenset[str] = frozenset()
        self._guarded: frozenset[str] = read_only_tags
        # The force map that :meth:`_pin_forces` applied, or None if the scan had no force.
        self._forces_applied: dict[str, Any] | None = None
        self._condition_snapshot: ConditionView | None = None
        self._condition_scope_token = object()
        self._rung_firings: dict[int, dict[str, Any]] = {}
        self._rung_firing_varied: dict[int, frozenset[str]] = {}
        self._node_firings: dict[RungId, dict[str, Any]] = {}
        self._node_firing_varied: dict[RungId, frozenset[str]] = {}
        self._runner = runner
        #: Each function instruction that this scan ran, with what its function returned.
        self.function_calls: list[tuple[Any, Any]] = []
        self._known_result = getattr(runner, "_known_result", None)
        self._io_submit_staging: dict[str, IoSubmitRecord] = {}
        self._io_drain_staging: dict[str, IoResultRecord] = {}
        self._is_replay_io: bool = replay_io is not None
        self._replay_io_submits: Mapping[str, IoSubmitRecord] = (
            replay_io[0] if replay_io is not None else {}
        )
        self._replay_io_drains: Mapping[str, IoResultRecord] = (
            replay_io[1] if replay_io is not None else {}
        )
        # The patches this scan applied.  Its commit records them, and removes each one that
        # no newer write has replaced.
        self._taken_patches: TakenPatches | None = None

    # =========================================================================
    # Read operations (with pending visibility)
    # =========================================================================

    def get_tag(self, name: str, default: Any = None) -> Any:
        """Get a tag value, checking pending writes first.

        Provides read-after-write visibility within the same scan cycle.

        Args:
            name: The tag name to retrieve.
            default: Value to return if tag not found.

        Returns:
            The tag value from pending writes, original state, or default.
        """
        pending = self._tags_pending
        value = pending.get(name, _MISSING)
        source = None
        if value is not _MISSING:
            origin: ReadOccurrenceOrigin = "pending"
            if self._tag_write_sources is not None:
                source = self._tag_write_sources.get(name)
        else:
            try:
                value = self._state_tags_read[name]
                origin = "entry"
            except KeyError:
                if self._resolver is not None:
                    resolved, value = self._resolver(name, self)
                    if not resolved:
                        value = default
                        origin = "default"
                    else:
                        origin = "resolved"
                else:
                    value = default
                    origin = "default"
        sink = self._read_sink
        if sink is not None:
            sink("tag", name, value, origin, source)
        return value

    def get_memory(self, key: str, default: Any = None) -> Any:
        """Get a memory value, checking pending writes first.

        Provides read-after-write visibility within the same scan cycle.

        Args:
            key: The memory key to retrieve.
            default: Value to return if key not found.

        Returns:
            The memory value from pending writes, original state, or default.
        """
        pending = self._memory_pending
        value = pending.get(key, _MISSING)
        source = None
        if value is not _MISSING:
            origin: ReadOccurrenceOrigin = "pending"
            if self._memory_write_sources is not None:
                source = self._memory_write_sources.get(key)
        else:
            try:
                value = self._state_memory[key]
                origin = "entry"
            except KeyError:
                value = default
                origin = "default"
        sink = self._read_sink
        if sink is not None:
            sink("memory", key, value, origin, source)
        return value

    # =========================================================================
    # Write operations (batched)
    # =========================================================================

    def _journal_capture(self, name: str, value: Any) -> None:
        """Record one attempted value in every open firing scope."""
        stack = self._capture_stack
        if not stack:
            return
        for journal in stack:
            summary = journal.get(name)
            if summary is None:
                journal[name] = [value, False]
            else:
                if summary[0] != value:
                    summary[1] = True
                summary[0] = value

    def call_user_function(self, instruction: Any, /, *args: Any, **kwargs: Any) -> Any:
        """Call the function of a ``run_function`` instruction, and note what it returned.

        In a scan that ``why()`` steps, the result can be known already.  The function is not
        called then, because it may do something else the second time.

        While the body runs, this scan's PLC refuses what only fits between scans.
        The refusal lasts only for the call.  A paused ``scan_steps`` generator sits between
        prepare and commit with no user code running, and stepping beside it is legal.  The
        PLC keeps a count of running calls, because a body can resume a paused scan of its
        PLC, and that scan can call another body.
        """
        if self._known_result is not None:
            known = self._known_result(instruction)
            if known is not None:
                return known[0]
        runner = self._runner
        if runner is None:
            return instruction._fn(*args, **kwargs)
        runner._user_calls_running += 1
        try:
            result = instruction._fn(*args, **kwargs)
        finally:
            runner._user_calls_running -= 1
        # The function can keep its dict and change it later.
        kept = dict(result) if isinstance(result, dict) else result
        self.function_calls.append((instruction, kept))
        return result

    def set_tag(self, name: str, value: Any) -> None:
        """Set a tag value (batched, committed at end of scan).

        Args:
            name: The tag name to set.
            value: The value to set.
        """
        if name in self._guarded:
            if name in self._read_only_tags:
                raise ValueError(read_only_system_point(name))
            return
        sink = self._write_sink
        if sink is not None:
            source = sink("tag", name, self._get_tag_internal(name), value)
            if self._tag_write_sources is not None:
                self._tag_write_sources[name] = source
        self._journal_capture(name, value)
        self._tags_pending[name] = value

    def set_tags(self, updates: dict[str, Any]) -> None:
        """Set multiple tag values (batched, committed at end of scan).

        Args:
            updates: Dict of tag names to values.
        """
        guarded = self._guarded
        for name in updates:
            if name in guarded:
                for each in updates:
                    if each in self._read_only_tags:
                        raise ValueError(read_only_system_point(each))
                updates = self._without_pinned(updates)
                break
        sink = self._write_sink
        if sink is not None:
            for name, value in updates.items():
                source = sink("tag", name, self._get_tag_internal(name), value)
                if self._tag_write_sources is not None:
                    self._tag_write_sources[name] = source
        if self._capture_stack:
            for name in updates:
                self._journal_capture(name, updates[name])
        self._tags_pending.update(updates)

    def _set_tag_internal(self, name: str, value: Any) -> None:
        """Set a tag while bypassing read-only guards (runtime-only use)."""
        if name in self._pinned:
            return
        sink = self._write_sink
        if sink is not None:
            source = sink("tag", name, self._get_tag_internal(name), value)
            if self._tag_write_sources is not None:
                self._tag_write_sources[name] = source
        self._journal_capture(name, value)
        self._tags_pending[name] = value

    def _set_tags_internal(self, updates: dict[str, Any]) -> None:
        """Set multiple tags while bypassing read-only guards (runtime-only use)."""
        if self._pinned:
            updates = self._without_pinned(updates)
        sink = self._write_sink
        if sink is not None:
            for name, value in updates.items():
                source = sink("tag", name, self._get_tag_internal(name), value)
                if self._tag_write_sources is not None:
                    self._tag_write_sources[name] = source
        if self._capture_stack:
            for name in updates:
                self._journal_capture(name, updates[name])
        self._tags_pending.update(updates)

    def _without_pinned(self, updates: dict[str, Any]) -> dict[str, Any]:
        pinned = self._pinned
        return {name: value for name, value in updates.items() if name not in pinned}

    def _pin_forces(self, forces: Mapping[str, Any]) -> None:
        """Write each force that differs from the tag's value, then drop later writes to it.

        A CLICK override holds its bit for the whole scan.  Every rung reads the forced
        value, and a rung's write to the tag is discarded.  The plant, the holds and the
        patches write before this call, so a force replaces them.  Skipping a force that
        already matches keeps the committed tags shared with the last state.
        """
        diff = {name: value for name, value in forces.items() if self.get_tag(name) != value}
        if diff:
            self.set_tags(diff)
        pinned = frozenset(forces)
        self._pinned = pinned
        self._guarded = self._read_only_tags | pinned
        self._forces_applied = dict(forces)

    def set_memory(self, key: str, value: Any) -> None:
        """Set a memory value (batched, committed at end of scan).

        Args:
            key: The memory key to set.
            value: The value to set.
        """
        sink = self._write_sink
        if sink is not None:
            source = sink("memory", key, self._get_memory_internal(key), value)
            if self._memory_write_sources is not None:
                self._memory_write_sources[key] = source
        self._memory_pending[key] = value

    def set_memory_bulk(self, updates: dict[str, Any]) -> None:
        """Set multiple memory values (batched, committed at end of scan).

        Args:
            updates: Dict of memory keys to values.
        """
        sink = self._write_sink
        if sink is not None:
            for key, value in updates.items():
                source = sink("memory", key, self._get_memory_internal(key), value)
                if self._memory_write_sources is not None:
                    self._memory_write_sources[key] = source
        self._memory_pending.update(updates)

    def _get_tag_internal(self, name: str, default: Any = None) -> Any:
        """Read tag value without resolver fallback."""
        pending = self._tags_pending
        value = pending.get(name, _MISSING)
        if value is not _MISSING:
            return value
        try:
            return self._state_tags_read[name]
        except KeyError:
            return default

    def _has_tag_internal(self, name: str) -> bool:
        """Check for a pending or persisted tag without resolver fallback."""
        return name in self._tags_pending or name in self._state_tags_read

    def _get_memory_internal(self, key: str, default: Any = None) -> Any:
        """Read memory value without side effects."""
        pending = self._memory_pending
        value = pending.get(key, _MISSING)
        if value is not _MISSING:
            return value
        try:
            return self._state_memory[key]
        except KeyError:
            return default

    def _has_memory_internal(self, key: str) -> bool:
        """Check for a pending or persisted memory key."""
        return key in self._memory_pending or key in self._state_memory

    # =========================================================================
    # Passthrough properties
    # =========================================================================

    @property
    def scan_id(self) -> int:
        """Current scan ID from the original state."""
        return self._state.scan_id

    @property
    def timestamp(self) -> float:
        """Current timestamp from the original state."""
        return self._state.timestamp

    @property
    def original_state(self) -> SystemState:
        """Access to the original (unmodified) state.

        Useful for operations that need to read original values,
        such as the value a tag held when the scan began.
        """
        return self._state

    def _new_condition_view(self, *, live: bool = False) -> ConditionView:
        """Create a row's condition view (see :class:`ConditionView`).

        The view is frozen unless *live* is set.  Analysis contexts override this method.
        """
        return ConditionView(self, live=live)

    # =========================================================================
    # Rung-scoped firing capture
    # =========================================================================

    def _begin_capture(self) -> dict[str, list[Any]]:
        """Open a write journal for the interpreter's allocation-sensitive path."""
        journal: dict[str, list[Any]] = {}
        self._capture_stack.append(journal)
        return journal

    def _finish_rung_capture(self, rung_index: int, journal: dict[str, list[Any]]) -> None:
        """Close a hot-path main-rung journal and retain its writes."""
        self._capture_stack.pop()
        capture = self._finalize_capture(journal)
        if capture is not None:
            writes, varied = capture
            self._rung_firings[rung_index] = writes
            if varied:
                self._rung_firing_varied[rung_index] = frozenset(varied)

    def _finish_observed_capture(self, journal: dict[str, list[Any]]) -> dict[str, Any]:
        """Close an observer journal and retain every attempted tag write.

        Ordinary firing capture stores the final attempted value per scope. An
        observed scan additionally preserves every rung occurrence, its entry
        view, and its read footprint. The journal keys are the exact write
        footprint, so reading their final pending values retains the attempted
        values for that occurrence.
        """
        popped = self._capture_stack.pop()
        if popped is not journal:
            raise RuntimeError("observer capture scopes closed out of order")
        pending = self._tags_pending
        return {name: pending[name] for name in journal}

    def _begin_node_capture(self, rung_id: RungId) -> tuple[dict[str, list[Any]], RungId | None]:
        """Open a hot-path subroutine journal and publish its node identity."""
        journal = self._begin_capture()
        previous_node_id = self._current_node_id
        self._current_node_id = rung_id
        return journal, previous_node_id

    def _finish_node_capture(
        self,
        rung_id: RungId,
        journal: dict[str, list[Any]],
        previous_node_id: RungId | None,
        *,
        retain_all_writes: bool = False,
    ) -> None:
        """Close a hot-path subroutine journal and merge repeated calls."""
        self._current_node_id = previous_node_id
        self._capture_stack.pop()
        capture = self._finalize_capture(journal, retain_all_writes=retain_all_writes)
        if capture is None:
            return
        writes, varied = capture
        previous = self._node_firings.get(rung_id)
        if previous is not None:
            previous_varied = set(self._node_firing_varied.get(rung_id, ()))
            previous_varied.update(varied)
            previous_varied.update(
                name
                for name, value in writes.items()
                if name in previous and previous[name] != value
            )
            merged = dict(previous)
            merged.update(writes)
            self._node_firings[rung_id] = merged
            if previous_varied:
                self._node_firing_varied[rung_id] = frozenset(previous_varied)
        else:
            self._node_firings[rung_id] = writes
            if varied:
                self._node_firing_varied[rung_id] = frozenset(varied)

    @contextmanager
    def capturing_rung(self, rung_index: int) -> Iterator[None]:
        """Attribute all tag writes made inside this block to ``rung_index``.

        Produces the input data for :attr:`rung_firings` from a write
        journal: setters record each name's pre-write pending value
        while a scope is open, so the exit diff costs O(writes in this
        rung) instead of one full ``_tags_pending`` copy per rung.
        Wrap each top-level rung evaluation in this context manager; both
        the non-debug and debug scan paths rely on it to populate the
        firing log used by causal-chain analysis.

        Scopes nest via a stack: :meth:`capturing_node` opens inner scopes
        for subroutine rungs while this outer scope stays open, so a write
        is attributed to every open scope (the outer top-level rung still
        sees the whole subtree — the main-rung firing is unchanged — while
        the inner scope records the subroutine rung's own slice).  Writes
        made outside any scope (e.g. pre-force, system runtime) are
        intentionally unattributed.
        """
        journal = self._begin_capture()
        try:
            yield
        finally:
            self._finish_rung_capture(rung_index, journal)

    @contextmanager
    def capturing_node(self, rung_id: RungId, *, retain_all_writes: bool = False) -> Iterator[None]:
        """Attribute writes made inside this block to ``rung_id`` (a subroutine rung).

        Opens an inner scope stacked under the enclosing
        :meth:`capturing_rung`, recording the subroutine rung's own write
        slice for the node-level firing timeline (``cold_rungs`` /
        ``hot_rungs`` for subroutine rungs).  Multiple calls of the same
        subroutine in one scan reuse the same ``rung_id`` key — writes
        are merged (dict union) so all calls' tags are visible to
        ``cause()`` and ``cold_rungs``.  If per-call-site attribution is
        needed in the future, add a ``call_site`` field to ``RungId``
        keyed by the main rung that triggered the ``call()``.

        While the scope is open, :attr:`_current_node_id` names this rung so
        observers can key it by the same ``RungId`` (nested calls save and
        restore the enclosing id).
        """
        journal, previous_node_id = self._begin_node_capture(rung_id)
        try:
            yield
        finally:
            self._finish_node_capture(
                rung_id,
                journal,
                previous_node_id,
                retain_all_writes=retain_all_writes,
            )

    def _finalize_capture(
        self, journal: dict[str, list[Any]], *, retain_all_writes: bool = False
    ) -> tuple[dict[str, Any], set[str]] | None:
        """Close a capture scope into its attempted firing writes.

        Returns the (PDG-filtered) final ``{tag: attempted_value}`` for the
        scope, or ``None`` only when the scope attempted no write at all.
        Recording attempts consistently matters when a later writer reasserts
        the already-pending value: it still owns an execution occurrence, and
        the range encoder can compact that stable value while causal lookup
        skips known-nonmatching attempts without replaying them.
        """
        if not journal:
            return None
        attempted_writes = {name: summary[0] for name, summary in journal.items()}
        varied = {name for name, summary in journal.items() if summary[1]}
        if retain_all_writes:
            return attempted_writes, varied
        consumed = self._runner._consumed_tags_for_capture() if self._runner is not None else None
        if consumed is None:
            return attempted_writes, varied
        retained = {name: val for name, val in attempted_writes.items() if name in consumed}
        return retained, varied & retained.keys()

    @property
    def rung_firings(self) -> PMap:
        """Per-rung tag writes captured via :meth:`capturing_rung`.

        ``PMap[int, PMap[str, Any]]`` — rung index to ``{tag: value_written}``.
        Empty if no rung scopes were opened during the scan.
        """
        return pmap({i: pmap(w) for i, w in self._rung_firings.items()})

    @property
    def node_firings(self) -> PMap:
        """Per-subroutine-rung write slices captured via :meth:`capturing_node`.

        ``PMap[RungId, PMap[str, Any]]`` — keyed by
        ``RungId(subroutine, rung_index)``.  Feeds the node-level firing
        timeline that makes ``cold_rungs`` / ``hot_rungs`` see subroutine
        rungs.  Empty when no subroutine ran during the scan.
        """
        return pmap({k: pmap(w) for k, w in self._node_firings.items()})

    # =========================================================================
    # I/O replay recording and lookup
    # =========================================================================

    @property
    def is_replay_io(self) -> bool:
        return self._is_replay_io

    @property
    def modbus_io(self) -> Literal["replay", "live"] | None:
        """Return what a send() or receive() does on this scan.  This decides it for every runner.

        Only a real forward scan talks to the device.  A replay, a cause() rebuild, how()
        or a context with no runner would send requests that the session never made.
        """
        if self._is_replay_io:
            return "replay"
        runner = self._runner
        if runner is None or runner._replay_mode or runner._reconstructs_history:
            return None
        return None if runner._modbus_stubbed else "live"

    @property
    def modbus_requests(self) -> dict[int, Any]:
        """Return the runner's requests in flight, by instruction ``id()``.  A fork has its own."""
        assert self._runner is not None
        return self._runner._modbus_requests

    def record_io_submit(self, key: str, record: IoSubmitRecord) -> None:
        self._io_submit_staging[key] = record

    def record_io_drain(self, key: str, record: IoResultRecord) -> None:
        self._io_drain_staging[key] = record

    def has_replay_io_submit(self, key: str) -> bool:
        return key in self._replay_io_submits

    def get_replay_io_drain(self, key: str) -> IoResultRecord | None:
        return self._replay_io_drains.get(key)

    # =========================================================================
    # Commit
    # =========================================================================

    def commit(self, dt: float) -> SystemState:
        """Commit all pending changes and advance to next scan.

        Creates a new SystemState with all batched tag and memory updates,
        then advances scan_id and timestamp.

        Args:
            dt: Time delta in seconds to add to timestamp.

        Returns:
            New SystemState with all changes applied.
        """

        # Within-scan reads use the pending dicts, so publishing can wait until
        # the final value of each key is known.  Avoid touching the PMap for
        # writes that finish equal to the immutable scan base; otherwise apply
        # all genuinely changed values through one deferred evolver.
        new_tags = _commit_changed(self._state_tags, self._tags_pending, self._state_tags_read)
        new_memory = _commit_changed(self._state_memory, self._memory_pending, self._state_memory)

        # Create new state with updated tags/memory and advance scan
        return self._state.committed(new_tags, new_memory, dt)
