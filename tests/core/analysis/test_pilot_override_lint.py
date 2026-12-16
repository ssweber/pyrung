"""The semantic lint flags a direct read of a PLC's forces or patches in PILOT.

PILOT reads them through ``pilot/session_overrides.py``.  The rest of PILOT reads a copy.
"""

from __future__ import annotations

from pathlib import Path

import pytest

SAMPLES = {
    "manager": ("x = plc._input_overrides.snapshot()\n", "._input_overrides"),
    "forces": ("x = plc._forces\n", "._forces"),
    "patches": ("x = plc._pending_patches\n", "._pending_patches"),
    "mutable forces": ("x = manager.forces_mutable\n", ".forces_mutable"),
    "public patches": ("x = plc.pending_patches\n", ".pending_patches"),
    "getattr": ("x = getattr(plc, '_input_overrides', None)\n", "._input_overrides"),
    "write": ("plc._forces.update(record)\n", "._forces"),
}

ALLOWED = {
    "snapshot": "x = session_overrides(plc).forces\n",
    "replace": "replace_forces(fork, record)\n",
    "avoid name": "x = _avoid_forces(ctx, [pair])\n",
    "route forces": "x = _route_judgment.route_forces(nodes, snapshot, pred)\n",
    "log record": "x = snap.force_changes_by_scan[scan]\n",
}


@pytest.fixture
def lint(monkeypatch: pytest.MonkeyPatch):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(root / "devtools"))
    import semantic_lint

    return semantic_lint


@pytest.mark.parametrize("name", SAMPLES)
def test_the_lint_flags_a_direct_read(lint, tmp_path: Path, name: str):
    source, text = SAMPLES[name]
    path = tmp_path / "sample.py"
    path.write_text(source, encoding="utf-8")

    assert [found[2] for found in lint.find_override_reads([path])] == [text]


@pytest.mark.parametrize("name", ALLOWED)
def test_the_lint_allows_a_read_through_the_copy(lint, tmp_path: Path, name: str):
    path = tmp_path / "sample.py"
    path.write_text(ALLOWED[name], encoding="utf-8")

    assert lint.find_override_reads([path]) == []


def test_pilot_reads_forces_and_patches_only_in_one_module(lint):
    paths = sorted(lint.PILOT_DIR.rglob("*.py"))

    found = lint.find_override_reads(paths)

    assert found
    assert {path for path, _line, _text in found} == {lint.PILOT_OVERRIDES_MODULE}
