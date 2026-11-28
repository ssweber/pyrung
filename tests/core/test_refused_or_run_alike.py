"""Forms that built and then raised in a scan, or raised at build with no words.

Each form here is refused when the program is built, with words that say what to write
instead.  Or it builds, and it runs the same in the interpreted runtime, the compiled
kernel and the generated CircuitPython code, with no exception out of a scan.
"""

from __future__ import annotations

from typing import Any

import pytest

from pyrung import (
    PLC,
    Program,
    forloop,
    immediate,
    out,
    receive,
    rung,
    send,
)
from pyrung.circuitpy import P1AM, generate_circuitpy
from pyrung.click import ClickBlocks
from pyrung.core import CompiledPLC, Tag
from tests.circuitpy.test_codegen import _context_for_program, _run_single_scan_source

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

_ENGINES = ["interpreted", "compiled", "circuitpy"]


class _StubBase:
    def rollCall(self, modules):
        return None

    def readDiscrete(self, slot):
        return 0

    def writeDiscrete(self, value, slot):
        return None

    def readAnalog(self, slot, ch):
        return 0

    def writeAnalog(self, value, slot, ch):
        return None

    def readTemperature(self, slot, ch):
        return 0.0


def _scans(prog: Program, engine: str, tags: tuple[Tag, ...], monkeypatch, scans: int = 1):
    """Return the values of *tags* after *scans* scans of *prog* on *engine*."""
    if engine in ("interpreted", "compiled"):
        runner = (PLC if engine == "interpreted" else CompiledPLC)(prog, dt=0.010)
        for _ in range(scans):
            runner.step()
        state = runner.current_state.tags
        return tuple(state.get(tag.name, tag.default) for tag in tags)
    hw = P1AM()
    hw.slot(1, "P1-08SIM")
    result = generate_circuitpy(prog, hw, target_scan_ms=10.0, runstop=None)
    namespace = _run_single_scan_source(result.code, monkeypatch, _StubBase(), scans=scans)
    ctx = _context_for_program(prog, hw)
    return tuple(namespace[ctx.symbol_for_tag(tag)] for tag in tags)


def _refusal(build: Any) -> str:
    """Return the type and words of the error that refuses the program that *build* writes."""
    with pytest.raises((TypeError, ValueError)) as caught:
        with Program(strict=False):
            with rung(c[1]):
                build()
    message = str(caught.value)
    assert message.isascii()
    return f"{type(caught.value).__name__}: {message}"


# Form 1: CLICK's For has no immediate count.


def _immediate_count() -> None:
    with forloop(immediate(yd[1])):
        out(c[7])


def test_an_immediate_forloop_count_is_refused() -> None:
    assert _refusal(_immediate_count) == (
        "TypeError: forloop() got the Word tag YD1 in immediate() as count. Pass a whole "
        "number, a tag, a pointer to one or an expression, without immediate()."
    )


# Form 2: a status bit or code of send() or receive() is one tag, with no immediate().


@pytest.mark.parametrize(
    ("build", "message"),
    [
        (
            lambda: send(target="p", remote_start="DS1", source=ds[1], sending=immediate(y[1])),
            "TypeError: send() got the Bool tag Y001 in immediate() as sending. Pass one tag, "
            "without immediate().",
        ),
        (
            lambda: send(target="p", remote_start="DS1", source=ds[1], success=immediate(y[1])),
            "TypeError: send() got the Bool tag Y001 in immediate() as success. Pass one tag, "
            "without immediate().",
        ),
        (
            lambda: receive(target="p", remote_start="DS1", dest=ds[1], error=immediate(y[2])),
            "TypeError: receive() got the Bool tag Y002 in immediate() as error. Pass one tag, "
            "without immediate().",
        ),
        (
            lambda: receive(
                target="p", remote_start="DS1", dest=ds[1], exception_response=immediate(yd[1])
            ),
            "TypeError: receive() got the Word tag YD1 in immediate() as exception_response. "
            "Pass one tag, without immediate().",
        ),
        (
            lambda: receive(target="p", remote_start="DS1", dest=ds[1], receiving=c[ds[3]]),
            "TypeError: receive() got the Bool pointer C[DS3] as receiving. Pass one tag.",
        ),
        (
            lambda: send(target="p", remote_start="DS1", source=ds[1], sending=5),
            "TypeError: send() got the constant 5 as sending. Pass one tag.",
        ),
    ],
    ids=["send-sending", "send-success", "receive-error", "receive-code", "pointer", "constant"],
)
def test_a_send_or_receive_status_that_is_not_one_tag_is_refused(build, message) -> None:
    assert _refusal(build) == message
