"""The semantic lint flags a read of committed state in click/ and dap/.\n\nA Modbus read, the console's ``get``, the Tags pane and the watches read a tag as\n``live_value()`` does.  So the lint flags each read of the committed tags or of the override\nqueues there, unless a comment says why the site means the committed scan.\n"""

from __future__ import annotations

from pathlib import Path

import pytest

SAMPLES = {
    "attribute": ("x = runner.current_state.tags['A']\n", ".current_state.tags"),
    "private state": ("x = runner._state.tags\n", "._state.tags"),
    "state alias": ("x = runner.state.tags\n", ".state.tags"),
    "getattr": ("x = getattr(runner, 'current_state').tags\n", ".current_state.tags"),
    "queue": ("x = runner._pending_patches\n", "._pending_patches"),
    "forces": ("x = runner._forces\n", "._forces"),
    "local name": (
        "def f(runner):\n    state = runner.current_state\n    return state.tags['A']\n",
        "state.tags",
    ),
    "annotated local": (
        "def f(runner):\n    state: S = runner.current_state\n    return state.tags\n",
        "state.tags",
    ),
    "outer name read in an inner function": (
        "def f(runner):\n    state = runner.current_state\n"
        "    def g():\n        return state.tags\n    return g\n",
        "state.tags",
    ),
    "outer name read in a comprehension": (
        "def f(runner, names):\n    state = runner.current_state\n"
        "    return [state.tags[n] for n in names]\n",
        "state.tags",
    ),
    "mark in a string": (
        "x = runner.current_state.tags  ; s = '# committed state: no'\n",
        ".current_state.tags",
    ),
    "mark two lines above": ("# committed state: a reason\n\nx = runner._forces\n", "._forces"),
    "mark with no reason": ("x = runner._forces  # committed state:\n", "._forces"),
}

ALLOWED = {
    "mark on the line": "x = runner.current_state.tags  # committed state: a reason\n",
    "mark on the line above": "# committed state: a reason\nx = runner.current_state.tags\n",
    "other attribute": "x = runner.current_state.scan_id\n",
    "live read": "x = runner.live_value('A')\n",
    "inner function's name": (
        "def f(runner, snapshot):\n"
        "    def g():\n        state = runner.current_state\n        return state.scan_id\n"
        "    state = snapshot\n    return state.tags\n"
    ),
    "name bound again": (
        "def f(runner, other):\n    state = runner.current_state\n"
        "    state = other\n    return state.tags\n"
    ),
    "comprehension target": (
        "def f(runner, others):\n    state = runner.current_state\n"
        "    return [state.tags for state in others]\n"
    ),
    "class body name in a method": (
        "class C:\n    state = R.current_state\n\n    def m(self):\n        return state.tags\n"
    ),
    "parameter, which the rule cannot see": "def f(state):\n    return state.tags\n",
}


@pytest.fixture
def lint(monkeypatch: pytest.MonkeyPatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "devtools"))
    import semantic_lint

    return semantic_lint


@pytest.mark.parametrize("name", SAMPLES)
def test_the_lint_flags_a_committed_read(lint, tmp_path: Path, name: str):
    source, text = SAMPLES[name]
    path = tmp_path / "sample.py"
    path.write_text(source, encoding="utf-8")

    assert [found[2] for found in lint.find_committed_reads([path])] == [text]


@pytest.mark.parametrize("name", ALLOWED)
def test_the_lint_allows_a_marked_or_live_read(lint, tmp_path: Path, name: str):
    path = tmp_path / "sample.py"
    path.write_text(ALLOWED[name], encoding="utf-8")

    assert lint.find_committed_reads([path]) == []


def test_click_and_dap_have_no_unmarked_committed_read(lint):
    paths = sorted(path for root in lint.COMMITTED_READ_DIRS for path in root.rglob("*.py"))

    assert lint.find_committed_reads(paths) == []
