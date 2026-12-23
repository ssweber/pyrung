"""how() walks back with the private deep walk, because the public cause() explains one scan."""

from __future__ import annotations

import ast
from pathlib import Path

import pyrung.core.analysis.pilot as pilot


def test_no_pilot_module_calls_the_public_cause() -> None:
    calls, deep = [], 0
    for path in Path(pilot.__file__).parent.glob("**/*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                deep += node.func.attr in ("_deep_cause", "deep_cause")
                if node.func.attr == "cause":
                    calls.append(f"{path.name}:{node.lineno}")
    assert not calls
    assert deep
