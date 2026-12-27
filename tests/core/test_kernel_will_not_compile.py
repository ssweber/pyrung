"""A bug in pyrung's code generation costs speed, not answers.

The runner warns when a program's kernel does not compile. It then runs the scans in the
interpreter.
"""

from __future__ import annotations

from typing import Any

import pytest

from pyrung.circuitpy import codegen
from pyrung.core import PLC, Bool, Int, Program, Timer, copy, on_delay, out, rung

T = Timer("BrokenT")
X = Int("BrokenX")
Third = Bool("BrokenThird")


@pytest.fixture(autouse=True)
def _broken(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("a codegen bug")

    monkeypatch.setattr(codegen, "compile_kernel", broken)


def _plc() -> PLC:
    with Program(strict=False) as program:
        with rung():
            on_delay(T, 30000)
        with rung():
            copy(T.Acc // 1000, X)
        with rung(X == 3):
            out(Third)
    return PLC(program, dt=0.3)


def _stepped(scans: int) -> PLC:
    plc = _plc()
    for _ in range(scans):
        plc.step()
    return plc


def test_a_run_runs_interpreted() -> None:
    plc = _plc()
    with pytest.warns(RuntimeWarning, match=r"could not compile these scans \(RuntimeError"):
        plc.run_for(900.0)  # the first thousand scans are interpreted anyway
    assert plc._compiled_replay_kernel is False
    assert plc.state.tags == _stepped(plc.state.scan_id).state.tags


def test_a_replay_seeks_interpreted() -> None:
    plc = _stepped(600)
    with pytest.warns(RuntimeWarning, match="a codegen bug"):
        kernel = plc._compiled_replay_supported_kernel()
    assert kernel is None
    assert plc.replay_to(300).state.tags == plc.history.at(300).tags
