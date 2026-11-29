"""A launch finds only the TagMap of its own project, never one an earlier project left loaded."""

from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.adapter import DAPAdapter
from pyrung.dap.handlers.lifecycle_launch import _find_project_tags_module
from tests.dap.test_reload_console import _send_request, _single_response

TAGS = (
    "from pyrung.click import ClickBlocks, TagMap\n"
    "from pyrung.core import Bool\n"
    "x, y, c, *_ = ClickBlocks()\n"
    "Sensor = Bool('Sensor')\n"
    "mapping = TagMap({Sensor: c[1]})\n"
)
PLAIN = (
    "from pyrung.core import PLC, Bool, Program, out, rung\n"
    "Sensor = Bool('Sensor')\n"
    "with Program(strict=False) as prog:\n"
    "    with rung(Sensor):\n"
    "        out(Sensor)\n"
    "runner = PLC(prog)\n"
)


def _load_first_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Import a ``tags`` module from project ``a`` and leave it in ``sys.modules``."""
    first = tmp_path / "a"
    first.mkdir()
    (first / "tags.py").write_text(TAGS)
    monkeypatch.delitem(sys.modules, "tags", raising=False)
    monkeypatch.syspath_prepend(str(first))
    __import__("tags")
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(first)])
    assert sys.modules["tags"].mapping is not None
    return first


def _second_project(tmp_path: Path) -> Path:
    second = tmp_path / "b"
    second.mkdir()
    (second / "run.py").write_text(PLAIN)
    return second


def test_launch_does_not_borrow_another_projects_tag_map(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _load_first_project(tmp_path, monkeypatch)
    second = _second_project(tmp_path)
    out = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out)
    response = _single_response(
        _send_request(
            adapter, out, seq=1, command="launch", arguments={"program": str(second / "run.py")}
        )
    )
    assert response["success"] is True, response.get("message")
    assert adapter._tag_map is None
    assert adapter._has_tag_map is False


def test_snapshot_load_does_not_borrow_another_projects_tag_map(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _load_first_project(tmp_path, monkeypatch)
    second = _second_project(tmp_path)
    csv_path = second / "snapshot.csv"
    csv_path.write_text("")
    monkeypatch.setattr("pyclickplc.read_plc_data", lambda path, **kw: {"C1": True})
    out = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out)
    response = _single_response(
        _send_request(
            adapter,
            out,
            seq=1,
            command="launch",
            arguments={"program": str(second / "run.py"), "snapshotPath": str(csv_path)},
        )
    )
    assert response["success"] is False
    assert "found no module" in response["message"]


def test_find_uses_a_tags_module_in_the_projects_own_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    first = _load_first_project(tmp_path, monkeypatch)
    found: Any = _find_project_tags_module(first)
    assert found is sys.modules["tags"]
    assert _find_project_tags_module(_second_project(tmp_path)) is None


def _root_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, package: bool) -> Path:
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    if package:
        (root / "tags").mkdir()
        (root / "tags" / "__init__.py").write_text(TAGS)
    else:
        (root / "tags.py").write_text(TAGS)
    (root / "sub" / "run.py").write_text(
        PLAIN.replace("Sensor = Bool('Sensor')", "from tags import Sensor")
    )
    monkeypatch.delitem(sys.modules, "tags", raising=False)
    monkeypatch.syspath_prepend(str(root))
    return root


@pytest.mark.parametrize("package", [False, True])
@pytest.mark.parametrize("cwd_is_root", [True, False])
def test_launch_finds_a_tags_module_the_program_imports_from_a_parent_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, package: bool, cwd_is_root: bool
):
    root = _root_project(tmp_path, monkeypatch, package=package)
    monkeypatch.chdir(root if cwd_is_root else tmp_path)
    out = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out)
    try:
        response = _single_response(
            _send_request(
                adapter,
                out,
                seq=1,
                command="launch",
                arguments={"program": str(root / "sub" / "run.py")},
            )
        )
    finally:
        sys.modules.pop("tags", None)
    assert response["success"] is True, response.get("message")
    assert adapter._tag_map is not None


def test_snapshot_load_finds_a_tags_module_in_a_parent_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    root = _root_project(tmp_path, monkeypatch, package=False)
    csv_path = root / "sub" / "snapshot.csv"
    csv_path.write_text("")
    monkeypatch.setattr("pyclickplc.read_plc_data", lambda path, **kw: {"C1": True})
    out = io.BytesIO()
    adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=out)
    try:
        response = _single_response(
            _send_request(
                adapter,
                out,
                seq=1,
                command="launch",
                arguments={"program": str(root / "sub" / "run.py"), "snapshotPath": str(csv_path)},
            )
        )
    finally:
        sys.modules.pop("tags", None)
    assert response["success"] is True, response.get("message")
    assert adapter._runner._state.tags["Sensor"] is True
