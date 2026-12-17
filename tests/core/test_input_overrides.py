"""Direct unit tests for InputOverrideManager."""

from __future__ import annotations

import pytest

from pyrung.core import Bool
from pyrung.core.context import ScanContext
from pyrung.core.input_overrides import InputOverrideManager
from pyrung.core.state import SystemState


class _CtxProbe:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self._tags: dict[str, object] = {}

    def set_tags(self, updates: dict[str, object]) -> None:
        self.calls.append(dict(updates))
        self._tags.update(updates)

    def get_tag(self, name: str, default: object = None) -> object:
        return self._tags.get(name, default)

    def _pin_forces(self, forces: dict[str, object]) -> None:
        self.set_tags(dict(forces))


def _manager(*, read_only: set[str] | None = None) -> InputOverrideManager:
    locked = read_only or set()
    return InputOverrideManager(
        is_read_only=lambda name: name in locked, is_system_point=lambda name: name in locked
    )


def test_patch_normalizes_tag_keys_and_rejects_read_only() -> None:
    manager = _manager(read_only={"Locked"})
    button = Bool("Button")

    manager.patch({button: True})
    assert manager.pending_patches == {"Button": True}

    with pytest.raises(ValueError, match="read-only system point"):
        manager.patch({"Locked": False})


def test_patch_rejects_non_string_non_tag_key() -> None:
    manager = _manager()

    with pytest.raises(TypeError, match="patch\\(\\) takes a tag name or a Tag"):
        manager.patch({1: True})

    with pytest.raises(TypeError, match="force\\(\\) takes a tag name or a Tag"):
        manager.add_force(1, True)  # type: ignore[arg-type]


def test_force_lifecycle_add_remove_clear_and_read_only_guard() -> None:
    manager = _manager(read_only={"Locked"})
    flag = Bool("Flag")

    manager.add_force(flag, True)
    assert manager.forces_mutable == {"Flag": True}

    with pytest.raises(ValueError, match="read-only system point"):
        manager.add_force("Locked", True)

    manager.remove_force("Flag")
    assert manager.forces_mutable == {}

    with pytest.raises(KeyError, match="'Missing' is not forced"):
        manager.remove_force("Missing")

    manager.add_force("A", True)
    manager.add_force("B", False)
    manager.clear_forces()
    assert manager.forces_mutable == {}


def test_force_context_manager_restores_snapshot() -> None:
    manager = _manager()
    manager.add_force("Outer", True)

    with manager.force({"Outer": False, "Inner": True}):
        assert dict(manager.forces) == {"Outer": False, "Inner": True}

    assert dict(manager.forces) == {"Outer": True}


def test_force_context_manager_is_exception_safe() -> None:
    manager = _manager()
    manager.add_force("Baseline", True)

    with pytest.raises(RuntimeError, match="boom"):
        with manager.force({"Temp": True}):
            raise RuntimeError("boom")

    assert dict(manager.forces) == {"Baseline": True}


def test_forces_property_is_read_only_view() -> None:
    manager = _manager()
    manager.add_force("A", True)

    active = manager.forces
    assert dict(active) == {"A": True}

    with pytest.raises(TypeError):
        active["A"] = False  # ty: ignore[invalid-assignment]


def test_live_value_prefers_force_over_pending_patch() -> None:
    manager = _manager()
    manager.add_force("A", True)
    manager.patch({"A": False, "B": 3})
    state = SystemState().with_tags({"A": False, "B": 1, "C": 2})

    def no_system(_name: str, _state: SystemState) -> tuple[bool, None]:
        return False, None

    assert manager.live_value("A", state, no_system) is True
    assert manager.live_value("B", state, no_system) == 3
    assert manager.live_value("C", state, no_system) == 2
    assert manager.live_value("Missing", state, no_system, "default") == "default"


def test_apply_pre_scan_applies_patch_then_force_and_keeps_patches_until_settled() -> None:
    manager = _manager()
    ctx = _CtxProbe()
    manager.patch({"A": 1})
    manager.add_force("B", True)

    taken = manager.apply_pre_scan(ctx)

    assert ctx.calls == [{"A": 1}, {"B": True}]
    assert manager.pending_patches == {"A": 1}
    assert taken is not None
    manager.settle(taken)
    assert manager.pending_patches == {}
    assert dict(manager.forces) == {"B": True}


def test_settle_keeps_a_patch_written_after_the_take() -> None:
    manager = _manager()
    manager.patch({"A": 1, "B": 2})

    taken = manager.apply_pre_scan(_CtxProbe())
    manager.patch({"A": 1})
    assert taken is not None
    manager.settle(taken)

    assert manager.pending_patches == {"A": 1}


def test_live_overlay_lays_a_force_over_a_pending_patch() -> None:
    manager = _manager()
    manager.patch({"A": 1, "B": 2})
    manager.add_force("B", 3)

    assert manager.live_overlay() == {"A": 1, "B": 3}


def test_a_scan_drops_every_write_to_a_forced_tag_after_the_force() -> None:
    manager = _manager()
    manager.patch({"A": 1, "B": False})
    manager.add_force("B", True)
    ctx = ScanContext(SystemState())

    manager.apply_pre_scan(ctx)
    ctx.set_tag("B", False)
    ctx.set_tags({"A": 2, "B": False})
    ctx._set_tag_internal("B", False)
    ctx._set_tags_internal({"B": False})

    assert ctx.get_tag("A") == 2
    assert ctx.get_tag("B") is True
    assert ctx._forces_applied == {"B": True}


def test_snapshot_is_a_copy_that_later_overrides_do_not_change() -> None:
    manager = _manager()
    manager.patch({"A": 1, "B": 2})
    manager.add_force("B", 3)
    manager.add_force("C", True)

    snapshot = manager.snapshot()
    manager.add_force("D", False)
    manager.clear_patches()

    assert dict(snapshot.forces) == {"B": 3, "C": True}
    assert dict(snapshot.patches) == {"A": 1, "B": 2}
    assert snapshot.names == {"A", "B", "C"}
    assert list(snapshot.inputs.items()) == [("A", 1), ("B", 3), ("C", True)]
    with pytest.raises(TypeError):
        snapshot.forces["E"] = True  # ty: ignore[invalid-assignment]


def test_replace_forces_keeps_the_dict_and_accepts_its_own_view() -> None:
    manager = _manager()
    held = manager.forces_mutable
    manager.add_force("A", True)

    manager.replace_forces({"B": False, "C": 7})
    assert manager.forces_mutable is held
    assert list(held.items()) == [("B", False), ("C", 7)]

    manager.replace_forces(manager.forces)
    assert list(held.items()) == [("B", False), ("C", 7)]


def test_copy_onto_adds_forces_and_patches_only_when_asked() -> None:
    source = _manager()
    source.patch({"A": 1})
    source.add_force("B", True)
    without, with_patches = _manager(), _manager()

    source.copy_onto(without, patches=False)
    source.copy_onto(with_patches)

    assert dict(without.forces) == {"B": True}
    assert without.pending_patches == {}
    assert dict(with_patches.forces) == {"B": True}
    assert with_patches.pending_patches == {"A": 1}
    ctx = _CtxProbe()
    taken = with_patches.apply_pre_scan(ctx)
    assert ctx.calls == [{"A": 1}, {"B": True}]
    assert taken is not None
    with_patches.settle(taken)
    assert with_patches.pending_patches == {}
