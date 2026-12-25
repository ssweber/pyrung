"""Tests for PLC history retention and queries.

``History`` is a stateless facade over the PLC's byte-bounded
recent-state cache and ``replay_to``.  Every scan from ``0`` to the
current tip is addressable; recent scans are served from the cache,
older scans are reconstructed via ``replay_to`` from the nearest
checkpoint.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from pyrung.core import PLC, Bool, Int, Program, TimeMode, copy, out, rung
from pyrung.core.analysis.causal._rung_writes import build_scan_rung_write_projection
from pyrung.core.state import SystemState
from tests.patching import patch_names


def _scan_ids(runner: PLC, n: int = 100) -> list[int]:
    return [state.scan_id for state in runner.history.latest(n)]


def test_history_includes_initial_state_on_creation() -> None:
    runner = PLC(logic=[])

    snapshots = runner.history.latest(10)
    assert len(snapshots) == 1
    assert snapshots[0].scan_id == 0
    assert snapshots[0] is runner.current_state


def test_history_appends_one_snapshot_per_step() -> None:
    runner = PLC(logic=[])

    runner.step()
    runner.step()

    assert _scan_ids(runner) == [0, 1, 2]
    assert runner.history.at(2) is runner.current_state


def test_history_at_returns_state_and_raises_for_unknown_scan() -> None:
    runner = PLC(logic=[])
    runner.run(cycles=3)

    assert runner.history.at(1).scan_id == 1

    with pytest.raises(KeyError):
        runner.history.at(99)


def test_history_range_is_start_inclusive_end_exclusive() -> None:
    runner = PLC(logic=[])
    runner.run(cycles=5)

    subset = runner.history.range(1, 4)
    assert [state.scan_id for state in subset] == [1, 2, 3]
    assert runner.history.range(3, 3) == []
    assert runner.history.range(9, 12) == []


def test_history_latest_returns_chronological_window_with_bounds() -> None:
    runner = PLC(logic=[])
    runner.run(cycles=4)

    assert [state.scan_id for state in runner.history.latest(2)] == [3, 4]
    assert [state.scan_id for state in runner.history.latest(50)] == [0, 1, 2, 3, 4]
    assert runner.history.latest(0) == []
    assert runner.history.latest(-3) == []


def test_previous_transition_queries_value_and_scan_boundary() -> None:
    Enable = Bool("HistoryTransitionEnable", external=True)
    Light = Bool("HistoryTransitionLight")

    with Program() as program:
        with rung(Enable):
            out(Light)

    runner = PLC(program)
    runner.patch({Enable.name: True})
    runner.step()
    runner.patch({Enable.name: False})
    runner.step()
    runner.patch({Enable.name: True})
    runner.step()

    latest = runner.history.previous_transition(Light)
    previous_false = runner.history.previous_transition(Light.name, to=False)
    bounded_true = runner.history.previous_transition(Light, to=True, at_or_before=2)

    assert latest is not None
    assert (latest.scan_id, latest.from_value, latest.to_value) == (3, False, True)
    assert previous_false is not None
    assert (previous_false.scan_id, previous_false.from_value, previous_false.to_value) == (
        2,
        True,
        False,
    )
    assert bounded_true is not None
    assert (bounded_true.scan_id, bounded_true.to_value) == (1, True)
    assert runner.history.previous_transition(Light, to=None) is None


def test_previous_transition_validates_compressed_candidate_against_committed_boundary() -> None:
    """Multiple same-scan writers must not make a timeline payload authoritative."""
    Seed = Bool("HistoryBoundarySeed", external=True)
    MainWrite = Bool("HistoryBoundaryMainWrite", external=True)
    ErrorWrite = Bool("HistoryBoundaryErrorWrite", external=True)
    ProcessStep = Int("HistoryBoundaryProcessStep")
    Observed = Bool("HistoryBoundaryObserved")

    with Program() as program:
        with rung(Seed):
            copy(99, ProcessStep)
        with rung(MainWrite):
            copy(10, ProcessStep)
        with rung(ErrorWrite):
            copy(98, ProcessStep)
        with rung(ProcessStep == 98):
            out(Observed)

    runner = PLC(program)
    runner.patch({Seed.name: True})
    runner.step()
    runner.patch(
        {
            Seed.name: False,
            MainWrite.name: True,
            ErrorWrite.name: True,
        }
    )
    runner.step()

    assert runner.history.at(1).tags[ProcessStep.name] == 99
    assert runner.history.at(2).tags[ProcessStep.name] == 98

    writers = runner._ensure_pdg().timeline_writers_of(ProcessStep.name)
    candidates = runner._causal_rung_firing_timelines.tag_transition_candidate_scans_before(
        writers,
        ProcessStep.name,
        3,
    )
    assert candidates[0] == 2

    boundary = runner.history.previous_transition(ProcessStep)
    assert boundary is not None
    assert boundary.scan_id == 2
    assert boundary.occurrence_ordinal is None
    assert (boundary.from_value, boundary.to_value) == (99, 98)
    assert runner.history.previous_transition(ProcessStep, to=98) == boundary
    # The first writer's 99 -> 10 occurrence is real execution evidence, but
    # it was overwritten before commit and is not an observed History boundary.
    assert runner.history.previous_transition(ProcessStep, to=10) is None

    # The walk that how() uses preserves the committed boundary while attributing it to the
    # final writer. Exact immediate values live only in the ephemeral replay
    # projection built after the compressed query has selected scan 2.
    exact = runner._deep_cause(ProcessStep, scan=boundary.scan_id)
    assert exact is not None
    assert (
        exact.effect.scan_id,
        exact.effect.from_value,
        exact.effect.to_value,
    ) == (2, 99, 98)
    assert exact.effect.occurrence_ordinal is not None
    assert exact.steps[0].rung_index == 2

    runs = runner._replay_rung_runs_at(boundary.scan_id)
    projection = build_scan_rung_write_projection(
        runner.history,
        boundary.scan_id,
        runs,
    )
    assert projection is not None
    occurrence = projection.write_at_ordinal(exact.effect.occurrence_ordinal)
    assert occurrence is not None
    assert (
        occurrence.transition.from_value,
        occurrence.transition.to_value,
        occurrence.rung_id.rung_index,
    ) == (10, 98, 2)


def test_previous_transition_uses_recorded_external_input_changes() -> None:
    Input = Bool("HistoryTransitionInput", external=True)
    runner = PLC(logic=[])
    runner.patch({Input: True})
    runner.step()

    transition = runner.history.previous_transition(Input, to=True)

    assert transition is not None
    assert (transition.tag_name, transition.scan_id, transition.to_value) == (
        Input.name,
        1,
        True,
    )


def test_unbounded_history_retains_all_scans() -> None:
    runner = PLC(logic=[])
    runner.run(cycles=6)

    assert _scan_ids(runner) == [0, 1, 2, 3, 4, 5, 6]


def test_history_budget_validation_rejects_below_1mb() -> None:
    with pytest.raises(ValueError, match="history_budget must be >= 1 MB"):
        PLC(logic=[], history_budget=0)

    with pytest.raises(ValueError, match="history_budget must be >= 1 MB"):
        PLC(logic=[], history_budget=500_000)


def test_playhead_starts_at_tip_and_tracks_new_scans() -> None:
    runner = PLC(logic=[])

    assert runner.playhead == 0
    runner.step()
    assert runner.playhead == 1
    runner.step()
    assert runner.playhead == 2


def test_seek_repositions_playhead_without_advancing_tip() -> None:
    runner = PLC(logic=[])
    runner.run(cycles=3)

    state = runner.seek(1)
    assert state.scan_id == 1
    assert runner.playhead == 1
    assert runner.current_state.scan_id == 3


def test_seek_raises_for_unknown_scan() -> None:
    runner = PLC(logic=[])

    with pytest.raises(KeyError):
        runner.seek(99)


def test_rewind_selects_latest_scan_not_after_target_time() -> None:
    runner = PLC(logic=[], dt=0.5)
    runner.run(cycles=5)  # scan 5 @ 2.5s

    runner.seek(5)
    state = runner.rewind(0.9)  # target: 1.6s -> scan 3 @ 1.5s

    assert state.scan_id == 3
    assert runner.playhead == 3


def test_rewind_clamps_to_oldest_addressable_scan_for_early_target_time() -> None:
    runner = PLC(logic=[], dt=1.0)
    runner.run(cycles=5)

    runner.seek(5)
    state = runner.rewind(100.0)

    # Facade addresses scan 0 onward, so a far-back rewind lands at 0.
    assert state.scan_id == 0
    assert runner.playhead == 0


def test_rewind_rejects_negative_seconds() -> None:
    runner = PLC(logic=[])

    with pytest.raises(ValueError, match="seconds must be >= 0"):
        runner.rewind(-0.1)


def test_step_appends_at_tip_even_when_playhead_is_in_the_past() -> None:
    runner = PLC(logic=[])
    runner.run(cycles=3)
    runner.seek(1)

    runner.step()

    assert runner.current_state.scan_id == 4
    assert runner.playhead == 1
    assert _scan_ids(runner) == [0, 1, 2, 3, 4]


def test_playhead_stays_put_when_window_rotates_past_it() -> None:
    """Playhead is no longer pinned to a retained-state window — every
    scan ``>= 0`` is addressable, so the playhead survives window
    rotation untouched."""
    runner = PLC(logic=[])

    runner.run(cycles=4)
    runner.seek(2)

    runner.step()

    assert runner.playhead == 2
    assert runner.history.at(2).scan_id == 2


def test_diff_sorts_keys_and_represents_absent_tags_as_none() -> None:
    initial = SystemState().with_tags({"B": 0, "A": 0})
    runner = PLC(logic=[], initial_state=initial)

    patch_names(runner, {"A": 1, "B": 2, "C": 3})
    runner.step()

    forward = runner.diff(0, 1)
    assert list(forward) == sorted(forward)
    assert forward["A"] == (0, 1)
    assert forward["B"] == (0, 2)
    assert forward["C"] == (None, 3)

    reverse = runner.diff(1, 0)
    assert list(reverse) == sorted(reverse)
    assert reverse["C"] == (3, None)


def test_diff_returns_empty_for_same_scan() -> None:
    runner = PLC(logic=[])
    runner.step()
    runner.step()

    assert runner.diff(2, 2) == {}


def test_diff_is_empty_for_idle_scans() -> None:
    runner = PLC(logic=[])
    runner.step()
    runner.step()

    assert runner.diff(1, 2) == {}


def test_diff_raises_for_unknown_scan() -> None:
    runner = PLC(logic=[])

    with pytest.raises(KeyError):
        runner.diff(0, 99)


def test_fork_defaults_to_current_tip_even_if_playhead_is_in_the_past() -> None:
    runner = PLC(logic=[])
    runner.run(cycles=3)
    runner.seek(1)

    fork = runner.fork()

    assert fork.current_state.scan_id == 3
    assert fork.current_state.timestamp == pytest.approx(runner.current_state.timestamp)
    assert _scan_ids(fork) == [0, 1, 2, 3]
    assert fork.playhead == 3


def test_fork_with_scan_id_starts_from_exact_snapshot_and_preserves_time_config() -> None:
    initial = SystemState().with_tags({"A": 1}).with_memory({"m": 7})
    runner = PLC(logic=[], initial_state=initial, dt=0.25)
    runner.patch({"A": 2})
    runner.step()

    snapshot = runner.history.at(1)
    fork = runner.fork(scan_id=1)

    assert fork.current_state == snapshot
    assert fork.current_state.scan_id == 1
    assert fork.current_state.timestamp == pytest.approx(0.25)
    assert dict(fork.current_state.tags) == dict(snapshot.tags)
    assert dict(fork.current_state.memory) == dict(snapshot.memory)
    assert [state.scan_id for state in fork.history.latest(10)] == [0, 1]
    assert fork.time_mode == TimeMode.FIXED_STEP

    fork.step()
    assert fork.current_state.scan_id == 2
    assert fork.current_state.timestamp == pytest.approx(0.5)


def test_fork_starts_with_same_rtc_as_parent_at_fork_point() -> None:
    runner = PLC(logic=[], dt=0.25)
    runner.set_rtc(datetime(2026, 3, 5, 6, 59, 50))
    runner.run(cycles=6)

    expected_parent_rtc = runner.debug.system_runtime._rtc_now(runner.current_state)
    fork = runner.fork()

    assert fork.debug.system_runtime._rtc_now(fork.current_state) == expected_parent_rtc


def test_fork_starts_clean_and_parent_fork_evolve_independently() -> None:
    runner = PLC(logic=[])
    patch_names(runner, {"X": 1})
    runner.step()
    runner.force("X", 5)
    patch_names(runner, {"Y": 2})  # pending only in parent runtime state

    fork = runner.fork()
    assert dict(fork.forces) == {}
    assert fork._pending_patches == {}

    runner.clear_forces()
    patch_names(runner, {"X": 2})
    runner.step()

    patch_names(fork, {"X": 99})
    fork.step()

    assert runner.current_state.tags["X"] == 2
    assert fork.current_state.tags["X"] == 99
    assert _scan_ids(runner) == [0, 1, 2]
    assert _scan_ids(fork) == [0, 1, 2]


def test_fork_raises_for_unknown_scan() -> None:
    runner = PLC(logic=[])

    with pytest.raises(KeyError):
        runner.fork(scan_id=999)


def test_fork_reuses_parent_tag_index_without_program_rewalk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``fork()`` hands the parent's tag index to the child instead of
    re-walking the program AST.

    The index is derived only from the immutable program shared by every
    fork, and the AST walk dominates fork cost on large programs (~95 ms
    on a 6,000-tag PackML project) — PILOT uses many forks for verified actions
    and isolated probes, so a re-walk per fork turns drive wall-clock from
    seconds into hours.
    """
    from pyrung import Bool, Program, out, rung
    from pyrung.core import runner as runner_mod

    A = Bool("A", external=True)
    B = Bool("B")

    with Program() as prog:
        with rung(A):
            out(B)

    runner = PLC(prog)
    runner.step()

    walks: list[int] = []
    orig = runner_mod._iter_tags_and_edge_names

    def counting(roots):
        walks.append(1)
        return orig(roots)

    monkeypatch.setattr(runner_mod, "_iter_tags_and_edge_names", counting)

    fork = runner.fork()

    assert walks == []
    assert fork._known_tags_by_name == runner._known_tags_by_name
    assert fork._edge_tag_names == runner._edge_tag_names

    # The handoff is a copy: registrations on either side stay private.
    C = Bool("C")
    fork._register_known_tag(C)
    assert "C" in fork._known_tags_by_name
    assert "C" not in runner._known_tags_by_name


def test_fork_from_starts_from_exact_snapshot_and_preserves_time_config() -> None:
    initial = SystemState().with_tags({"A": 1}).with_memory({"m": 7})
    runner = PLC(logic=[], initial_state=initial, dt=0.25)
    runner.patch({"A": 2})
    runner.step()

    snapshot = runner.history.at(1)
    fork = runner.fork_from(1)

    assert fork.current_state == snapshot
    assert fork.current_state.scan_id == 1
    assert fork.current_state.timestamp == pytest.approx(0.25)
    assert dict(fork.current_state.tags) == dict(snapshot.tags)
    assert dict(fork.current_state.memory) == dict(snapshot.memory)
    assert [state.scan_id for state in fork.history.latest(10)] == [0, 1]
    assert fork.time_mode == TimeMode.FIXED_STEP

    fork.step()
    assert fork.current_state.scan_id == 2
    assert fork.current_state.timestamp == pytest.approx(0.5)


def test_fork_from_starts_with_same_rtc_as_parent_at_selected_scan() -> None:
    runner = PLC(logic=[], dt=0.25)
    runner.set_rtc(datetime(2026, 3, 5, 6, 59, 50))
    runner.run(cycles=6)

    snapshot = runner.history.at(3)
    expected_parent_rtc = runner.debug.system_runtime._rtc_now(snapshot)
    fork = runner.fork_from(3)

    assert fork.debug.system_runtime._rtc_now(fork.current_state) == expected_parent_rtc


def test_fork_from_inherits_history_budget() -> None:
    """``history_budget`` is propagated across fork."""
    budget = 2 * 1024 * 1024  # 2 MB
    runner = PLC(logic=[], history_budget=budget)
    runner.run(cycles=5)

    fork = runner.fork_from(4)
    assert fork._recent_state_cache_budget == budget
    assert _scan_ids(fork) == [0, 1, 2, 3, 4]

    fork.step()
    fork.step()
    fork.step()

    # The inherited prefix and subsequent branch scans stay addressable.
    assert _scan_ids(fork) == list(range(8))
    assert fork.history.at(4).scan_id == 4


def test_fork_from_starts_clean_and_parent_fork_evolve_independently() -> None:
    runner = PLC(logic=[])
    patch_names(runner, {"X": 1})
    runner.step()
    runner.force("X", 5)
    patch_names(runner, {"Y": 2})  # pending only in parent runtime state

    fork = runner.fork_from(1)
    assert dict(fork.forces) == {}
    assert fork._pending_patches == {}

    runner.clear_forces()
    patch_names(runner, {"X": 2})
    runner.step()

    patch_names(fork, {"X": 99})
    fork.step()

    assert runner.current_state.tags["X"] == 2
    assert fork.current_state.tags["X"] == 99
    assert _scan_ids(runner) == [0, 1, 2]
    assert _scan_ids(fork) == [0, 1, 2]


def test_fork_from_raises_for_unknown_scan() -> None:
    runner = PLC(logic=[])

    with pytest.raises(KeyError):
        runner.fork_from(999)


def test_history_find_apis_return_empty_results_for_unknown_label() -> None:
    runner = PLC(logic=[])

    assert runner.history.find("missing") is None
    assert runner.history.find_all("missing") == []
    assert runner.history.find_labeled("missing") is None
    assert runner.history.find_all_labeled("missing") == []


def test_history_label_scan_supports_find_find_all_and_dedup_per_scan() -> None:
    runner = PLC(logic=[], dt=0.1)
    runner.step()
    runner.step()

    history = runner.history
    history._label_scan("fault", 1)
    history._label_scan("fault", 1)
    history._label_scan("fault", 2)

    assert history.find("fault").scan_id == 2
    assert [state.scan_id for state in history.find_all("fault")] == [1, 2]


def test_history_labeled_snapshot_includes_metadata_when_provided() -> None:
    runner = PLC(logic=[], dt=0.1)
    runner.step()

    history = runner.history
    history._label_scan(
        "fault",
        1,
        metadata={"rtc_iso": "2026-02-24T12:34:56", "rtc_offset_seconds": 30.0},
    )

    labeled = history.find_labeled("fault")
    assert labeled is not None
    assert labeled.label == "fault"
    assert labeled.scan_id == 1
    assert labeled.timestamp == pytest.approx(0.1)
    assert labeled.rtc_iso == "2026-02-24T12:34:56"
    assert labeled.rtc_offset_seconds == pytest.approx(30.0)


def test_history_label_scan_raises_for_unknown_scan() -> None:
    runner = PLC(logic=[])

    with pytest.raises(KeyError):
        runner.history._label_scan("fault", 99)


def test_history_labels_survive_window_rotation() -> None:
    """Labels are decoupled from state storage — labeling an early
    scan stays valid after the recent-state window has rotated past it."""
    runner = PLC(logic=[], dt=0.1)
    runner.step()
    runner.history._label_scan(
        "boot",
        0,
        metadata={"rtc_iso": "2026-02-24T12:00:00", "rtc_offset_seconds": 0.0},
    )

    # Spin past the 20-scan window so scan 0 is replay-only.
    for _ in range(40):
        runner.step()

    found = runner.history.find("boot")
    assert found is not None and found.scan_id == 0
    assert [s.scan_id for s in runner.history.find_all("boot")] == [0]
    labeled = runner.history.find_labeled("boot")
    assert labeled is not None and labeled.scan_id == 0
    assert labeled.rtc_iso == "2026-02-24T12:00:00"


# ------------------------------------------------------------------
# Time-based retention API
# ------------------------------------------------------------------


def test_history_retention_trims_old_scans() -> None:
    """history= sets a rolling trim window; old scans become unreachable."""
    # "100ms" at dt=0.01 → 10 scans retention, checkpoint_interval=5
    plc = PLC(logic=[], dt=0.01, history="100ms", checkpoint_interval=5)
    for _ in range(50):
        plc.step()

    assert plc.history.oldest_scan_id > 0
    assert plc.history.newest_scan_id == 50
    assert not plc.history.contains(0)

    with pytest.raises((KeyError, ValueError)):
        plc.history.at(0)


def test_cache_retention_evicts_by_time() -> None:
    """cache= limits the instant-lookup window; older scans require replay."""
    # 500ms at dt=0.01 → 50 scans (above the 20-entry floor)
    plc = PLC(logic=[], dt=0.01, cache="500ms", checkpoint_interval=5)
    for _ in range(100):
        plc.step()

    assert plc._state_in_cache(100)
    assert plc._state_in_cache(55)
    assert not plc._state_in_cache(40)
    # Still addressable via replay (no history= set)
    assert plc.history.at(40).scan_id == 40


def test_history_floor_at_2x_checkpoint_interval() -> None:
    """history=0 clamps to checkpoint_interval * 2."""
    plc = PLC(logic=[], dt=0.01, history=0, checkpoint_interval=10)
    assert plc._history_retention_scans == 20


def test_cache_clamped_to_history() -> None:
    """cache is silently clamped down when it exceeds history."""
    plc = PLC(logic=[], dt=0.01, history="50ms", cache="500ms", checkpoint_interval=5)
    assert plc._cache_retention_scans is not None
    assert plc._history_retention_scans is not None
    assert plc._cache_retention_scans <= plc._history_retention_scans


def test_fork_inherits_retention_params() -> None:
    plc = PLC(logic=[], dt=0.01, history="1s", cache="200ms")
    plc.run(cycles=5)
    fork = plc.fork_from(4)

    assert fork._history_retention_scans == plc._history_retention_scans
    assert fork._cache_retention_scans == plc._cache_retention_scans
    assert fork._recent_state_cache_budget == plc._recent_state_cache_budget


def test_parse_retention_with_duration_string() -> None:
    """Duration strings are converted to scan counts via dt."""
    plc = PLC(logic=[], dt=0.01, history="1h")
    assert plc._history_retention_scans == 360_000


def test_parse_retention_with_int() -> None:
    """Integer values pass through as scan counts (with floor)."""
    plc = PLC(logic=[], dt=0.01, history=500, checkpoint_interval=10)
    assert plc._history_retention_scans == 500


def test_trim_advances_oldest_scan_id() -> None:
    """_trim_history_before advances history.oldest_scan_id."""
    plc = PLC(logic=[], dt=0.01, checkpoint_interval=5, history=1000)
    for _ in range(20):
        plc.step()

    assert plc.history.oldest_scan_id == 0
    plc._trim_history_before(10)
    assert plc.history.oldest_scan_id == 10
    assert not plc.history.contains(9)
    assert plc.history.contains(10)


def test_fork_inf_budget_never_evicts() -> None:
    """``history_budget=math.inf`` disables eviction on the fork."""
    import math

    A = Bool("A")
    B = Bool("B")
    with Program() as prog:
        with rung(A):
            out(B)

    plc = PLC(prog, dt=0.01)
    plc.patch({"A": True})
    plc.step()

    fork = plc.fork(history_budget=math.inf)
    assert fork._recent_state_cache_budget == math.inf
    assert fork._cache_retention_scans is None

    fork.patch({"A": False})
    fork.step()
    fork.patch({"A": True})
    fork.step()

    chain = fork._deep_cause("B")
    assert chain is not None
    for step in chain.steps:
        assert step.fidelity == "full"

    assert fork._state_in_cache(fork._initial_scan_id)
    assert all(
        fork._state_in_cache(sid) for sid in range(fork._initial_scan_id, fork.state.scan_id + 1)
    )


def test_fork_inf_budget_inherited_by_subfork() -> None:
    """Sub-forks inherit ``math.inf`` budget from their parent."""
    import math

    plc = PLC(logic=[], dt=0.01)
    plc.run(cycles=3)

    fork = plc.fork(history_budget=math.inf)
    fork.step()

    child = fork.fork()
    assert child._recent_state_cache_budget == math.inf
    assert child._cache_retention_scans is None


def test_history_stitches_fork_ancestry_on_the_retained_branch() -> None:
    plc = PLC(logic=[], dt=0.01)
    plc.run(cycles=2)
    child = plc.fork()
    child.run(cycles=2)

    assert [state.scan_id for state in child.history.latest(10)] == [0, 1, 2, 3, 4]
    assert [state.scan_id for state in child._causal_history_range(0, 5)] == [0, 1, 2, 3, 4]


def test_history_scan_ids_reflects_trim() -> None:
    """scan_ids() range narrows after auto-trim."""
    plc = PLC(logic=[], dt=0.01, history="200ms", checkpoint_interval=5)
    for _ in range(50):
        plc.step()

    ids = plc.history.scan_ids()
    assert ids[0] == plc.history.oldest_scan_id
    assert ids[-1] == 50
    assert 0 not in ids
