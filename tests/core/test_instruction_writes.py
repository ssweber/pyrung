"""What each instruction writes in one scan, with the interpreter and the compiled kernel.

A case holds one instruction, the values before the scan and the values after it.
"""

from __future__ import annotations

from enum import IntEnum
from typing import Any

import pytest

from pyrung import (
    Block,
    Bool,
    Char,
    Dint,
    Int,
    OutputBlock,
    Program,
    Real,
    TagType,
    immediate,
)
from pyrung.core.instruction.advanced import SearchInstruction, ShiftInstruction
from pyrung.core.instruction.calc import CalcInstruction
from pyrung.core.instruction.coils import LatchInstruction, OutInstruction, ResetInstruction
from pyrung.core.instruction.counters import CountDownInstruction, CountUpInstruction
from pyrung.core.instruction.data_transfer import (
    BlockCopyInstruction,
    CopyInstruction,
    FillInstruction,
)
from pyrung.core.instruction.drums import EventDrumInstruction
from pyrung.core.instruction.packing import (
    PackBitsInstruction,
    PackTextInstruction,
    PackWordsInstruction,
    UnpackToBitsInstruction,
    UnpackToWordsInstruction,
)
from pyrung.core.instruction.timers import OffDelayInstruction, OnDelayInstruction
from pyrung.core.rung import Rung
from pyrung.core.state import SystemState


class _Mode(IntEnum):
    RUN = 3


def _after(
    runner_factory: Any,
    instruction: Any,
    before: dict[str, Any],
    *,
    conditions: tuple[Any, ...] = (),
    memory: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one scan of a rung that holds *instruction*, and return the tags after it."""
    rung = Rung(*conditions)
    rung.add_instruction(instruction)
    with Program(strict=False) as program:
        program._add_rung(rung)
    keyed = {instruction.memory_key(prefix): value for prefix, value in (memory or {}).items()}
    plc = runner_factory(program, initial_state=SystemState().with_memory(keyed))
    plc.patch(before)
    plc.step()
    return dict(plc.current_state.tags)


def _span(name: str, kind: TagType, size: int) -> Any:
    return Block(name, kind, 1, size).select(1, size)


OUT = Int("Out")
IN = Int("In")
WIDE = Dint("Wide")

CASES = {
    "reset of an immediate range": (
        ResetInstruction(immediate(OutputBlock("Motor", TagType.BOOL, 1, 3).select(2, 3))),
        {"Motor2": True, "Motor3": True},
        {"Motor2": False, "Motor3": False},
    ),
    "copy of a constant stops at the limit": (CopyInstruction(40_000, OUT), {}, {"Out": 32_767}),
    "copy of an IntEnum member": (CopyInstruction(_Mode.RUN, OUT), {}, {"Out": 3}),
    "copy of an expression stops at the limit": (
        CopyInstruction(IN + 100, OUT),
        {"In": 32_767},
        {"Out": 32_767},
    ),
    "copy of a Real drops the fraction": (
        CopyInstruction(Real("Level"), OUT),
        {"Level": 7.75},
        {"Out": 7},
    ),
    "copy of a Char": (CopyInstruction(Char("A"), Char("B")), {"A": "Q"}, {"B": "Q"}),
    "copy of a Bool": (CopyInstruction(Bool("A"), Bool("B")), {"A": True}, {"B": True}),
    "fill": (
        FillInstruction(WIDE, _span("Row", TagType.INT, 3)),
        {"Wide": 40_000},
        {"Row1": 32_767, "Row2": 32_767, "Row3": 32_767},
    ),
    "fill with an IntEnum member": (
        FillInstruction(_Mode.RUN, _span("Row", TagType.INT, 2)),
        {},
        {"Row1": 3, "Row2": 3},
    ),
    "blockcopy": (
        BlockCopyInstruction(_span("From", TagType.DINT, 3), _span("To", TagType.INT, 3)),
        {"From1": 1, "From2": 40_000, "From3": 3},
        {"To1": 1, "To2": 32_767, "To3": 3},
    ),
    "pack_bits": (
        PackBitsInstruction(_span("Bit", TagType.BOOL, 3), OUT),
        {"Bit1": True, "Bit3": True},
        {"Out": 5},
    ),
    "pack_words": (
        PackWordsInstruction(_span("Word", TagType.INT, 2), WIDE),
        {"Word1": 0x1234, "Word2": -1},
        {"Wide": -60_876},
    ),
    "pack_text": (
        PackTextInstruction(_span("Text", TagType.CHAR, 2), OUT),
        {"Text1": "4", "Text2": "2"},
        {"Out": 42},
    ),
    "unpack_to_bits": (
        UnpackToBitsInstruction(IN, _span("Bit", TagType.BOOL, 8)),
        {"In": 0x25},
        {f"Bit{i}": i in (1, 3, 6) for i in range(1, 9)},
    ),
    "unpack_to_words": (
        UnpackToWordsInstruction(WIDE, _span("Word", TagType.WORD, 2)),
        {"Wide": 0x56781234},
        {"Word1": 0x1234, "Word2": 0x5678},
    ),
    "math wraps a product": (CalcInstruction(IN * 2, OUT), {"In": -32_768, "Out": 1}, {"Out": 0}),
    "math wraps a sum of a range": (
        CalcInstruction(_span("Row", TagType.INT, 3).sum(), OUT),
        {"Row1": 20_000, "Row2": 20_000, "Row3": 20_000},
        {"Out": -5_536},
    ),
    "math adds two tags into a Real": (
        CalcInstruction(Dint("Left") + Dint("Right"), Real("Total")),
        {"Left": 6, "Right": 6},
        {"Total": 12.0},
    ),
    "search for a number": (
        SearchInstruction(
            _span("Row", TagType.INT, 3) >= 10, result=Int("Address"), found=Bool("Found")
        ),
        {"Row1": 2, "Row2": 11, "Row3": 3},
        {"Found": True, "Address": 2},
    ),
    "search for a text": (
        SearchInstruction(
            _span("Text", TagType.CHAR, 6) == "BC", result=Int("Address"), found=Bool("Found")
        ),
        {f"Text{i}": char for i, char in enumerate("ABCDEF", 1)},
        {"Found": True, "Address": 2},
    ),
    "count_up reaches its preset": (
        CountUpInstruction(Bool("Done"), Dint("Acc"), 10, Bool("En"), Bool("Clear")),
        {"En": True, "Acc": 9},
        {"Acc": 10, "Done": True},
    ),
    "count_up reaches a preset in a tag": (
        CountUpInstruction(Bool("Done"), Dint("Acc"), Dint("Preset"), Bool("En"), Bool("Clear")),
        {"En": True, "Acc": 9, "Preset": 10},
        {"Acc": 10, "Done": True},
    ),
    "count_down reaches its preset": (
        CountDownInstruction(Bool("Done"), Dint("Acc"), 5, Bool("En"), Bool("Clear")),
        {"En": True, "Acc": -4},
        {"Acc": -5, "Done": True},
    ),
    "on_delay finishes in one scan": (
        OnDelayInstruction(Bool("Done"), Int("Acc"), 10, Bool("En"), unit="ms"),
        {"En": True},
        {"Acc": 10, "Done": True},
    ),
    "off_delay is done while its input is on": (
        OffDelayInstruction(Bool("Done"), Int("Acc"), 10, Bool("En"), unit="ms"),
        {"En": True},
        {"Acc": 0, "Done": True},
    ),
    # The data bit is the power of the rung, and this rung has power.
    "shift moves each bit on a clock edge": (
        ShiftInstruction(_span("Bit", TagType.BOOL, 3), Bool("Data"), Bool("Clock"), Bool("Clear")),
        {"Bit2": True, "Clock": True},
        {"Bit1": True, "Bit2": False, "Bit3": True},
    ),
}


@pytest.mark.parametrize(("instruction", "before", "after"), CASES.values(), ids=CASES.keys())
def test_an_instruction_writes(
    runner_factory: Any, instruction: Any, before: dict[str, Any], after: dict[str, Any]
) -> None:
    tags = _after(runner_factory, instruction, before)
    assert {name: tags[name] for name in after} == after


@pytest.mark.parametrize(
    "value", [-40_000, -32_769, -32_768, -32_767, -1, 0, 1, 32_766, 32_767, 32_768, 40_000]
)
def test_copy_into_an_int_stops_at_the_limits(runner_factory: Any, value: int) -> None:
    tags = _after(runner_factory, CopyInstruction(WIDE, OUT), {"Wide": value, "Out": 17})
    assert tags["Out"] == max(-32_768, min(32_767, value))


@pytest.mark.parametrize("value", [-32_768, -32_767, -1, 0, 1, 32_766, 32_767])
def test_math_into_an_int_wraps(runner_factory: Any, value: int) -> None:
    tags = _after(runner_factory, CalcInstruction(IN + 1, OUT), {"In": value, "Out": 17})
    assert tags["Out"] == (-32_768 if value == 32_767 else value + 1)


@pytest.mark.parametrize(
    ("kind", "stored"),
    [
        (OutInstruction, (False, True)),
        (LatchInstruction, (None, True)),
        (ResetInstruction, (None, False)),
    ],
    ids=["out", "latch", "reset"],
)
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("prior", [False, True])
def test_a_coil_with_and_without_power(
    runner_factory: Any, kind: Any, stored: tuple[bool | None, bool], enabled: bool, prior: bool
) -> None:
    tags = _after(
        runner_factory,
        kind(Bool("State")),
        {"Enable": enabled, "State": prior},
        conditions=(Bool("Enable"),),
    )
    written = stored[enabled]
    assert tags["State"] is (prior if written is None else written)


def test_a_drum_drives_the_outputs_of_the_step_it_enters(runner_factory: Any) -> None:
    drum = EventDrumInstruction(
        [Bool("Lamp")],
        [Bool("EventOne"), Bool("EventTwo")],
        [[False], [True]],
        Int("Step"),
        Bool("Complete"),
        Bool("Automatic"),
        Bool("Clear"),
    )
    tags = _after(
        runner_factory,
        drum,
        {"EventOne": True, "Step": 1, "Automatic": True},
        memory={"_drum_last_step": 1, "_drum_event_prev": False, "_drum_rung_prev": True},
    )
    assert tags["Step"] == 2
    assert tags["Lamp"] is True
