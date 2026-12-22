"""Test the analyses that ask what a rung always writes, against conditional writes.

Some instructions run and leave a destination alone. These are examples:

- A copy through a pointer writes one of the elements that the pointer can reach.
- A copy from below a block writes nothing.
- A ``to_text()`` copy of a tag writes as many characters as its value has.
- A ``to_value`` copy of a letter writes nothing.

The program graph records these writes once. It stores them in ``RungNode.may_writes``, and it
records a read of the old value before each one in the def-use chains. Each analysis below must
read that record. Otherwise it treats a tag that the copy left alone as a tag that the copy
wrote this scan.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

from pyrung import (
    PLC,
    Block,
    Bool,
    Char,
    Counter,
    Dint,
    Int,
    Program,
    TagType,
    Timer,
    blockcopy,
    break_loop,
    call,
    copy,
    count_down,
    count_up,
    debounce,
    event_drum,
    fill,
    flasher,
    forloop,
    latch,
    math,
    off_delay,
    on_delay,
    out,
    pack_bits,
    pack_text,
    pack_words,
    reset,
    run_enabled_function,
    run_function,
    rung,
    search,
    shift,
    subroutine,
    time_drum,
    time_event_drum,
    timed,
    to_ascii,
    to_binary,
    to_text,
    to_value,
    toggle,
    unpack_to_bits,
    unpack_to_words,
)
from pyrung.click import ClickBlocks, TagMap
from pyrung.core.analysis.pdg import build_program_graph
from pyrung.core.analysis.prove.passes import (
    _pass_build_graph,
    _pass_classify_dimensions,
    _pass_detect_functional_dependencies,
    _pass_elide_scan_local_state,
    _PassContext,
)
from pyrung.core.context import ScanContext
from pyrung.core.instruction import Instruction
from pyrung.core.instruction.send_receive import receive, send
from pyrung.core.validation._common import walk_instructions


def _through_funcdep(program: Program) -> _PassContext:
    ctx = _PassContext(program=program, dt=0.01)
    _pass_build_graph(ctx)
    _pass_classify_dimensions(ctx)
    _pass_elide_scan_local_state(ctx)
    _pass_detect_functional_dependencies(ctx)
    return ctx


def _two_way_pointer(name: str, first: int = 1) -> Int:
    return Int(name, choices={first: "first", first + 1: "second"})


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------


def test_the_graph_records_which_writes_a_rung_may_not_make() -> None:
    regs = Block("RecReg", TagType.INT, 1, 4)
    msg = Block("RecMsg", TagType.CHAR, 1, 10)
    with Program(strict=False) as logic:
        with rung():
            copy(5, regs[_two_way_pointer("RecPtr")])
        with rung():
            copy(5, regs[Int("RecOne", choices={3: "only"})])
        with rung():
            copy(Int("RecSource"), msg[1], convert=to_text())
        with rung():
            copy(-12, msg[8], convert=to_text())
    pointer, one_way, text, literal = build_program_graph(logic).rung_nodes[:4]

    assert pointer.may_writes == {"RecReg1", "RecReg2"}
    assert pointer.sure_writes == frozenset()
    # The pointer's only choice is 3, but it holds 0 at power-on. Then the copy writes nothing.
    assert one_way.may_writes == {"RecReg3"}
    assert one_way.sure_writes == frozenset()
    assert text.sure_writes == {"RecMsg1"}
    assert text.may_writes == {f"RecMsg{a}" for a in range(2, 7)}
    # A literal's text is the same every scan.
    assert literal.may_writes == frozenset()
    assert literal.sure_writes == {"RecMsg8", "RecMsg9", "RecMsg10"}


def test_a_write_the_rung_also_makes_for_sure_is_sure() -> None:
    regs = Block("BothReg", TagType.INT, 1, 4)
    with Program(strict=False) as logic:
        with rung():
            copy(5, regs[_two_way_pointer("BothPtr")])
            copy(6, regs[1])
    (node,) = build_program_graph(logic).rung_nodes
    assert node.may_writes == {"BothReg2"}
    assert node.sure_writes == {"BothReg1"}


# ---------------------------------------------------------------------------
# The record against what each instruction writes when it runs
# ---------------------------------------------------------------------------

_REG = Block("SkipReg", TagType.INT, 1, 6)
_WIDE = Block("SkipWide", TagType.DINT, 1, 4)
_TEXT = Block("SkipText", TagType.CHAR, 1, 20)
_BIT = Block("SkipBit", TagType.BOOL, 1, 32)
_PTR = Int("SkipPtr", external=True, default=1)
_SRC = Int("SkipSource")
_DEST = Int("SkipDest")
_ON = Bool("SkipOn")
_FOUND = Bool("SkipFound")
_CHAR = Char("SkipChar", default="7")
_LONE = Char("SkipLone")
_CODE = Int("SkipCode")
_TON = Timer("SkipTimer")
_TOFF = Timer("SkipOffTimer")
_COUNT = Counter("SkipCounter")
_COIL = Bool("SkipCoil")
_NEVER = Bool("SkipNever")
_STATUS = {"success": _FOUND, "error": _ON, "exception_response": _CODE}

_GOOD = {"SkipPtr": 1}
_BELOW = {"SkipPtr": 0}
_PAST = {"SkipPtr": 7}
_DRUM = {"current_step": _DEST, "completion_flag": _FOUND, "pattern": [[1, 0], [0, 1]]}
_OUTPUTS = [_BIT[1], _BIT[2]]
_NOTHING: tuple[dict[str, Any], ...] = ({}, {})


def _loop(count: Any) -> None:
    with forloop(count):
        latch(_COIL)


def _loop_with_a_break(count: Any) -> None:
    with forloop(count):
        with rung(_NEVER):
            break_loop()


#: Each row is an instruction alone on a rung with no contacts, the patches for its scans, and
#: the tags that it leaves alone on at least one of those scans. ``...`` means every tag that it
#: writes.
_RUNS: dict[str, tuple[Callable[[], object], tuple[dict[str, Any], ...], Any]] = {
    # These write every tag on every scan.
    "out": (lambda: out(_COIL), _NOTHING, set()),
    "latch": (lambda: latch(_COIL), _NOTHING, set()),
    "reset": (lambda: reset(_COIL), _NOTHING, set()),
    "copy": (lambda: copy(_SRC, _DEST), ({}, {"SkipSource": 9}), set()),
    "copy a text": (lambda: copy("AB", _TEXT[1]), _NOTHING, set()),
    "copy to_ascii": (
        lambda: copy(_CHAR, _DEST, convert=to_ascii),
        ({}, {"SkipChar": "x"}, {"SkipChar": ""}),
        set(),
    ),
    "copy to_binary": (lambda: copy(_SRC, _TEXT[1], convert=to_binary), _NOTHING, set()),
    "blockcopy": (lambda: blockcopy(_REG.select(1, 2), _WIDE.select(1, 2)), _NOTHING, set()),
    "blockcopy to_ascii": (
        lambda: blockcopy(_TEXT.select(1, 2), _REG.select(1, 2), convert=to_ascii),
        ({}, {"SkipText1": "x"}),
        set(),
    ),
    "fill": (lambda: fill(_SRC, _REG.select(1, 3)), _NOTHING, set()),
    "math": (lambda: math(_SRC / _CODE, _DEST), ({}, {"SkipSource": 5}), set()),
    "pack_bits": (lambda: pack_bits(_BIT.select(1, 16), _DEST), _NOTHING, set()),
    "pack_words": (lambda: pack_words(_REG.select(1, 2), _WIDE[1]), _NOTHING, set()),
    "unpack_to_bits": (lambda: unpack_to_bits(_SRC, _BIT.select(1, 16)), _NOTHING, set()),
    "unpack_to_words": (lambda: unpack_to_words(_WIDE[1], _REG.select(1, 2)), _NOTHING, set()),
    "search": (
        lambda: search(_REG.select(1, 3) == 5, result=_DEST, found=_FOUND),
        ({}, {"SkipReg2": 5}),
        set(),
    ),
    "search on from the last result": (
        lambda: search(_REG.select(1, 3) == 0, result=_DEST, found=_FOUND, continuous=True),
        ({},) * 5,
        set(),
    ),
    "on_delay": (lambda: on_delay(_TON, 20), ({},) * 4, set()),
    "off_delay": (lambda: off_delay(_TON, 20), _NOTHING, set()),
    "count_up": (lambda: count_up(_COUNT, 2).reset(_NEVER), _NOTHING, set()),
    "count_down": (lambda: count_down(_COUNT, -2).reset(_NEVER), _NOTHING, set()),
    "run_function": (
        lambda: run_function(lambda x: {"y": x}, ins={"x": _SRC}, outs={"y": _DEST}),
        _NOTHING,
        set(),
    ),
    "run_enabled_function": (
        lambda: run_enabled_function(
            lambda enabled, x: {"y": x}, ins={"x": _SRC}, outs={"y": _DEST}
        ),
        _NOTHING,
        set(),
    ),
    "forloop": (lambda: _loop(2), _NOTHING, set()),
    # A pointer decides these. Each block's elements start at 1.
    "copy into a pointer": (
        lambda: copy(5, _REG[_PTR]),
        (_GOOD, {"SkipPtr": 2}, _BELOW, _PAST),
        ...,
    ),
    "copy from a pointer": (lambda: copy(_REG[_PTR], _DEST), (_GOOD, _PAST, _BELOW), ...),
    "copy from past the end of a TXT": (
        lambda: copy(ClickBlocks().txt[_PTR], _TEXT[1]),
        (_GOOD, {"SkipPtr": 1001}),
        ...,
    ),
    "blockcopy from a pointer": (
        lambda: blockcopy(_REG.select(_PTR, _PTR + 1), _WIDE.select(1, 2)),
        (_GOOD, _BELOW),
        ...,
    ),
    "blockcopy into a pointer": (
        lambda: blockcopy(_WIDE.select(1, 2), _REG.select(_PTR, _PTR + 1)),
        (_GOOD, {"SkipPtr": 3}),
        ...,
    ),
    "fill from a pointer": (lambda: fill(_REG[_PTR], _WIDE.select(1, 2)), (_GOOD, _BELOW), ...),
    "math from a pointer": (lambda: math(_REG[_PTR], _DEST), (_GOOD, _BELOW), ...),
    "pack_bits from a pointer": (
        lambda: pack_bits(_BIT.select(_PTR, _PTR + 3), _DEST),
        (_GOOD, _BELOW),
        ...,
    ),
    "pack_words from a pointer": (
        lambda: pack_words(_REG.select(_PTR, _PTR + 1), _WIDE[1]),
        (_GOOD, _BELOW),
        ...,
    ),
    "unpack_to_bits from a pointer": (
        lambda: unpack_to_bits(_REG[_PTR], _BIT.select(1, 4)),
        (_GOOD, _BELOW),
        ...,
    ),
    "unpack_to_words from a pointer": (
        lambda: unpack_to_words(_WIDE[_PTR], _REG.select(1, 2)),
        (_GOOD, _BELOW),
        ...,
    ),
    "search a range with a pointer": (
        lambda: search(_REG.select(_PTR, 6) == 5, result=_DEST, found=_FOUND),
        (_GOOD, _BELOW),
        ...,
    ),
    "search for a value from a pointer": (
        lambda: search(_REG.select(1, 3) == _WIDE[_PTR], result=_DEST, found=_FOUND),
        (_GOOD, _BELOW),
        ...,
    ),
    # The text decides these.
    "copy to_value": (
        lambda: copy(_CHAR, _DEST, convert=to_value),
        ({}, {"SkipChar": "x"}),
        ...,
    ),
    "copy a TXT into a number": (lambda: copy(_CHAR, _DEST), ({}, {"SkipChar": "x"}), ...),
    "copy to_text": (
        lambda: copy(_SRC, _TEXT[1], convert=to_text()),
        ({}, {"SkipSource": -12345}),
        {f"SkipText{a}" for a in range(2, 7)},
    ),
    "copy to_text into a TXT with no next one": (
        lambda: copy(_SRC, _LONE, convert=to_text()),
        ({}, {"SkipSource": 12}),
        ...,
    ),
    "copy a text into a TXT with no next one": (lambda: copy("AB", _LONE), _NOTHING, ...),
    "blockcopy to_value": (
        lambda: blockcopy(_TEXT.select(1, 2), _REG.select(1, 2), convert=to_value),
        ({"SkipText1": "1", "SkipText2": "x"}, {"SkipText1": "x", "SkipText2": "1"}),
        ...,
    ),
    "pack_text": (
        lambda: pack_text(_TEXT.select(1, 2), _DEST),
        ({"SkipText1": "1", "SkipText2": "2"}, {"SkipText1": "x"}),
        ...,
    ),
    # The count, the instruction's own memory or a reply decides these.
    # This loop writes its index only.  A caller checks a loop's body for itself.
    "forloop with a count of 0": (
        lambda: _loop_with_a_break(_SRC),
        ({"SkipSource": 2}, {"SkipSource": 0}),
        ...,
    ),
    "toggle": (lambda: toggle(_COIL), _NOTHING, ...),
    "debounce": (
        lambda: debounce(_COIL, on=(_TON, 25), off=(_TOFF, 25)),
        ({},) * 4,
        {"SkipCoil"},
    ),
    "flasher": (
        lambda: flasher(_COIL, on=(_TON, 20), off=(_TOFF, 20)),
        ({},) * 5,
        {"SkipTimer_Acc", "SkipOffTimer_Acc"},
    ),
    "timed": (lambda: timed(_COIL, _TON, 20), ({},) * 5, {"SkipTimer_Acc"}),
    "shift": (
        lambda: shift(_BIT.select(1, 3)).clock(_ON).reset(_NEVER),
        ({"SkipOn": True}, {}),
        ...,
    ),
    "event_drum": (
        lambda: event_drum(outputs=_OUTPUTS, events=[_ON, _ON], **_DRUM).reset(_NEVER),
        ({}, {}, {}),
        ...,
    ),
    "time_drum": (
        lambda: time_drum(outputs=_OUTPUTS, presets=[30, 30], accumulator=_CODE, **_DRUM).reset(
            _NEVER
        ),
        ({}, {}, {}),
        ...,
    ),
    "time_event_drum": (
        lambda: time_event_drum(
            outputs=_OUTPUTS, presets=[30, 30], events=[_ON, None], accumulator=_CODE, **_DRUM
        ).reset(_NEVER),
        ({}, {}, {}),
        ...,
    ),
    "send with no reply": (
        lambda: send(target="peer", remote_start="DS1", source=_SRC, sending=_COIL, **_STATUS),
        _NOTHING,
        ...,
    ),
    "receive with no reply": (
        lambda: receive(target="peer", remote_start="DS1", dest=_DEST, receiving=_COIL, **_STATUS),
        _NOTHING,
        ...,
    ),
}


def _program_of(build: Callable[[], object]) -> Program:
    with Program(strict=False) as logic:
        with rung():
            build()
    return logic


@pytest.fixture
def written(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Return a set that collects the name of each tag that a scan writes."""
    names: set[str] = set()
    set_tag, set_tags = ScanContext.set_tag, ScanContext.set_tags

    def record_one(self: ScanContext, name: str, value: Any) -> None:
        names.add(name)
        set_tag(self, name, value)

    def record_all(self: ScanContext, updates: Any) -> None:
        names.update(updates)
        set_tags(self, updates)

    monkeypatch.setattr(ScanContext, "set_tag", record_one)
    monkeypatch.setattr(ScanContext, "set_tags", record_all)
    return names


@pytest.mark.parametrize("name", _RUNS)
def test_the_record_agrees_with_what_the_scans_write(name: str, written: set[str]) -> None:
    build, patches, skipped = _RUNS[name]
    logic = _program_of(build)
    (node,) = build_program_graph(logic).rung_nodes
    plc = PLC(logic, dt=0.010)
    left_alone: set[str] = set()
    for patch in patches:
        plc.patch(patch)
        written.clear()
        plc.step()
        written.difference_update(patch)  # the scan stores a patch the same way
        assert written <= node.writes
        left_alone |= node.writes - written
    assert node.may_writes == (node.writes if skipped is ... else skipped)
    assert left_alone == node.may_writes


def test_every_instruction_that_writes_a_tag_has_a_row() -> None:
    def subclasses(cls: type) -> Iterator[type]:
        for sub in cls.__subclasses__():
            yield sub
            yield from subclasses(sub)

    writers = {
        cls
        for cls in subclasses(Instruction)
        if cls.__module__.startswith("pyrung.") and cls._writes
    }
    run = {
        type(instr)
        for build, _patches, _skipped in _RUNS.values()
        for instr in walk_instructions(_program_of(build))
    }
    assert writers <= run


# ---------------------------------------------------------------------------
# A read of a table through a pointer that stays inside the table
# ---------------------------------------------------------------------------


def _step_through_a_table(state: Int, offset: int) -> Program:
    table = Block("JumpTable", TagType.INT, 1, 20)
    index, target = Int("JumpIndex"), Int("JumpTarget")
    with Program(strict=False) as logic:
        with rung(Bool("JumpGo", external=True)):
            copy(3, state)
        with rung():
            math(state + offset, index)
            copy(table[index], target)
        with rung(target != 0):
            copy(1, Int("JumpSeen"))
    return logic


def test_a_table_read_that_stays_in_the_table_is_a_sure_write() -> None:
    """Check a jump table read whose pointer the program keeps at 10 or 13."""
    graph = build_program_graph(_step_through_a_table(Int("JumpState"), 10))
    assert "JumpTarget" in graph.rung_nodes[1].sure_writes
    assert graph.unconditional_write_before_read("JumpTarget")


@pytest.mark.parametrize(
    ("bounds", "sure"),
    [
        pytest.param({"choices": {1500: "a", 1600: "b"}}, True, id="outside the table"),
        pytest.param({"choices": {1500: "a", 21: "b"}}, False, id="on the state"),
        pytest.param({}, False, id="anywhere"),
    ],
)
def test_a_pointer_write_elsewhere_in_the_bank_leaves_a_table_read_sure(
    bounds: dict[str, Any], sure: bool
) -> None:
    """Check a jump table that shares its bank with a log written through a pointer."""
    bank = Block("JumpBank", TagType.INT, 1, 4500)
    state, index, target = bank[21], Int("JumpIndex"), Int("JumpTarget")
    log_at, reading = Int("JumpLogAt", default=1500, **bounds), Int("JumpReading", external=True)
    with Program(strict=False) as logic:
        with rung(Bool("JumpGo", external=True)):
            copy(3, state)
            copy(Int("JumpLogNext", external=True), log_at)
        with rung():
            math(state + 1, index)
            copy(bank[index], target)
        with rung():
            copy(reading, bank[log_at])
        with rung(target != 0):
            copy(1, Int("JumpSeen"))
    assert ("JumpTarget" in build_program_graph(logic).rung_nodes[1].sure_writes) is sure


@pytest.mark.parametrize(
    ("state", "offset"),
    [
        pytest.param(Int("JumpState"), 0, id="0 is below the table"),
        pytest.param(Int("JumpState"), 18, id="21 is past the table"),
        pytest.param(Int("JumpState", external=True), 10, id="the outside writes the state"),
    ],
)
def test_a_table_read_that_can_leave_the_table_is_not_a_sure_write(state: Int, offset: int) -> None:
    graph = build_program_graph(_step_through_a_table(state, offset))
    assert "JumpTarget" in graph.rung_nodes[1].may_writes
    assert not graph.unconditional_write_before_read("JumpTarget")


# ---------------------------------------------------------------------------
# The def-use chains: unconditional_write_before_read
# ---------------------------------------------------------------------------


def test_a_pointer_write_is_not_a_write_before_read() -> None:
    """Check that ``copy(5, ds[Ptr])`` with Ptr 1 or 2 is not a write before a read.

    It leaves DS1 alone half the time.
    """
    regs = Block("WbrReg", TagType.INT, 1, 4)
    with Program(strict=False) as logic:
        with rung():
            copy(5, regs[_two_way_pointer("WbrPtr")])
        with rung(regs[1] == 5):
            copy(1, Int("WbrSeen"))
    graph = build_program_graph(logic)
    assert not graph.unconditional_write_before_read("WbrReg1")
    # The write may leave DS1 at the value it had when the scan began, so the write reads DS1.
    assert graph.def_use_chains["WbrReg1"][0].read_by == {0}


def test_a_text_through_a_pointer_is_not_a_write_before_read() -> None:
    txt = ClickBlocks().txt
    pointer = Int("TextWbrPtr", choices={990: "near the end", 995: "nearer"})
    with Program(strict=False) as logic:
        with rung():
            copy(Int("TextWbrSource"), txt[pointer], convert=to_text())
        with rung(txt[990] == "1"):
            copy(1, Int("TextWbrSeen"))
    assert not build_program_graph(logic).unconditional_write_before_read("TXT990")


def test_a_pointer_write_reaches_the_power_on_value_of_a_pointer_left_alone() -> None:
    """Check a pointer that keeps its power-on 1500 while the copy that sets it writes nothing."""
    big = Block("AimBig", TagType.INT, 1, 2000)
    aim = Block("Aim", TagType.INT, 1, 1, default_factory=lambda _addr: 1500)
    pick = Int("AimPick", external=True, choices={1: "one"})
    with Program(strict=False) as logic:
        with rung():
            copy(5, aim[pick])
        with rung():
            copy(7, big[aim[1]])
    assert build_program_graph(logic).unlisted_writes[big] == ((1, frozenset({5, 1500})),)

    plc = PLC(logic, dt=0.010)
    plc.step()
    assert plc.current_state.tags["AimBig1500"] == 7


_FIVE = Block("Five", TagType.INT, 1, 5, default_factory=lambda addr: addr * 10)
_BIG = Block("FiveBig", TagType.INT, 1, 2000, default_factory=lambda _addr: 2)
_TAKEN = Int("FiveTaken")


def _read_five(pointer: Any) -> Callable[[], None]:
    return lambda: copy(_FIVE[pointer], _TAKEN)


def _loops(*counts: Any, inside: Callable[[Any], object] = lambda _loop: None) -> None:
    """Read the table in the first loop of *counts*, and add the other loops after it."""
    for number, count in enumerate(counts):
        with forloop(count) as loop:
            if number == 0:
                inside(loop)
                copy(_FIVE[loop.idx + 1], _TAKEN)
            else:
                copy(loop.idx, Int("FiveOther"))


def _read_five_then(after: Callable[[Any], object], *, nested: bool = False) -> None:
    """Read the table in a loop and then run *after*, both in an inner loop if *nested*."""
    with forloop(5) as loop:
        if nested:
            with forloop(2):
                copy(_FIVE[loop.idx + 1], _TAKEN)
                after(loop)
        else:
            copy(_FIVE[loop.idx + 1], _TAKEN)
            after(loop)


def _in(**facts: Any) -> Int:
    return Int("FiveIn", external=True, **facts)


def _a_loop_in_a_subroutine() -> None:
    with subroutine("FiveSub"):
        with rung():
            with forloop(9) as loop:
                copy(loop.idx, Int("FiveOther"))


#: Each row is the write of ``_TAKEN`` and whether it always happens.
_TABLE_READS: dict[str, tuple[Callable[[], object], bool]] = {
    "an input with a range": (_read_five(_in(min=1, max=5, default=1)), True),
    "an input with choices": (_read_five(_in(choices={2: "a", 4: "b"}, default=2)), True),
    "an input plus an offset": (_read_five(_in(min=0, max=3) + 1), True),
    "an input that powers on below the table": (_read_five(_in(min=1, max=5)), False),
    "an input with a range past the table": (_read_five(_in(min=1, max=6, default=1)), False),
    "an input with no range": (_read_five(_in(default=1)), False),
    "a tag that nothing writes": (_read_five(Int("FiveStill", default=3)), True),
    "a tag that nothing writes, below the table": (_read_five(Int("FiveStill")), False),
    "the index of a loop": (lambda: _loops(5), True),
    "the index of a loop above a longer one": (lambda: _loops(5, 100), True),
    "the index of a loop above one with a tag count": (lambda: _loops(5, _SRC), True),
    "the index of a loop past the table": (lambda: _loops(6), False),
    "the index of a loop that writes its index": (
        lambda: _loops(5, inside=lambda loop: copy(50, loop.idx)),
        False,
    ),
    "the index of a loop that calls another loop": (
        lambda: _loops(5, inside=lambda _loop: call("FiveSub")),
        False,
    ),
    "the index of a loop that calls another loop below the read": (
        lambda: _read_five_then(lambda _loop: call("FiveSub")),
        True,
    ),
    "the index of a loop around a loop that writes the index below the read": (
        lambda: _read_five_then(lambda loop: copy(50, loop.idx), nested=True),
        False,
    ),
}


@pytest.mark.parametrize("name", _TABLE_READS)
def test_what_a_pointer_can_hold_decides_whether_a_table_read_is_sure(name: str) -> None:
    build, sure = _TABLE_READS[name]
    with Program(strict=False) as logic:
        with rung():
            build()
        with rung(_TAKEN > 5):
            copy(1, Int("FiveSeen"))
        _a_loop_in_a_subroutine()
    graph = build_program_graph(logic)
    assert ("FiveTaken" in graph.rung_nodes[0].sure_writes) is sure


def test_a_pointer_write_can_reach_a_loop_index_that_is_mapped_to_its_bank() -> None:
    dd = ClickBlocks().dd
    at = Dint("FiveAim", external=True)
    with Program(strict=False) as logic:
        with rung():
            with forloop(5) as loop:
                copy(-5, dd[at])
                copy(_FIVE[loop.idx + 1], _TAKEN)
        with rung(_TAKEN > 5):
            copy(1, Int("FiveSeen"))
    TagMap({loop.idx: dd[1]}, include_system=False)
    assert "FiveTaken" in build_program_graph(logic).rung_nodes[0].may_writes

    plc = PLC(logic, dt=0.010)
    plc.patch({"FiveAim": 1, "FiveTaken": 99})
    plc.step()
    assert plc.current_state.tags["FiveTaken"] == 99


def test_an_input_that_the_ladder_also_writes_can_leave_the_table() -> None:
    pointer = _in(min=1, max=5, default=1)
    with Program(strict=False) as logic:
        with rung():
            copy(_SRC, pointer)
            copy(_FIVE[pointer], _TAKEN)
    assert "FiveTaken" in build_program_graph(logic).rung_nodes[0].may_writes


def test_a_pointer_from_an_element_that_only_a_pointer_writes_can_leave_the_table() -> None:
    """Check a pointer that is copied from Big7, where a write through a pointer stored 0."""
    pick, index = Int("FivePick"), Int("FiveIndex", default=1)
    with Program(strict=False) as logic:
        with rung(Bool("FiveWrite", external=True)):
            copy(0, _BIG[Int("FiveAt", external=True)])
        with rung():
            copy(7, pick)
            copy(_BIG[pick], index)
            copy(_FIVE[index], _TAKEN)
    assert "FiveTaken" in build_program_graph(logic).rung_nodes[1].may_writes

    plc = PLC(logic, dt=0.010)
    plc.patch({"FiveAt": 7, "FiveWrite": True, "FiveTaken": 99})
    plc.step()
    assert plc.current_state.tags["FiveIndex"] == 0
    assert plc.current_state.tags["FiveTaken"] == 99


def test_a_copy_of_a_number_is_a_write_before_read() -> None:
    """Check that a copy that always writes is a write before a read, and a text copy is not."""
    number, digit = Int("SureNumber"), Int("SureDigit")
    with Program(strict=False) as logic:
        with rung():
            copy(Int("SureSource", external=True), number)
            copy(Char("SureChar", external=True), digit, convert=to_value)
        with rung(number > 5, digit > 5):
            copy(1, Int("SureSeen"))
    graph = build_program_graph(logic)
    assert graph.unconditional_write_before_read("SureNumber")
    assert not graph.unconditional_write_before_read("SureDigit")


# ---------------------------------------------------------------------------
# Slice elision: a subroutine's writes before its reads
# ---------------------------------------------------------------------------


def _subroutine_reads_a_kept_element(write: Callable[[], object], kept: Any, mark: Any) -> Program:
    """Build a program where a rung above the call writes *kept*.

    The subroutine's first rung may overwrite it. X then follows whether *kept* still holds
    the value.
    """
    with Program() as logic:
        with rung(Bool("SliceCmd", external=True)):
            copy(mark, kept)
        with rung():
            call("Slice")
        with subroutine("Slice"):
            with rung():
                write()
            with rung(kept != mark):
                copy(7, Int("SliceX"))
            with rung():
                copy(Int("SliceX"), Int("SliceShown"))
    return logic


def test_slice_keeps_a_tag_decided_by_a_character_a_short_text_leaves() -> None:
    txt = ClickBlocks().txt
    source = Int("SliceSource", external=True, choices={1: "one", 2: "two"})
    logic = _subroutine_reads_a_kept_element(
        lambda: copy(source, txt[1], convert=to_text()), txt[5], "4"
    )
    ctx = _through_funcdep(logic)
    assert "SliceX" not in (ctx._elided_tags or {})
    assert "SliceX" in (ctx.stateful_dims or {})


def test_slice_keeps_a_tag_decided_by_an_element_a_pointer_leaves() -> None:
    regs = Block("SliceReg", TagType.INT, 1, 10)
    pointer = Int("SlicePtr", choices={5: "five", 6: "six"})
    logic = _subroutine_reads_a_kept_element(lambda: copy(9, regs[pointer]), regs[5], 4)
    ctx = _through_funcdep(logic)
    assert "SliceX" not in (ctx._elided_tags or {})
    assert "SliceX" in (ctx.stateful_dims or {})


@pytest.mark.parametrize(("power_on", "elided"), [(1, True), (0, False)])
def test_slice_drops_a_table_read_unless_its_pointer_powers_on_below(
    power_on: int, elided: bool
) -> None:
    """Check a table read whose value a latch reads beside six inputs.

    The six inputs give the full check more combinations than it tries, so only a write that
    is known to happen drops the tag.
    """
    recipe = Int("SliceRecipe", external=True, min=1, max=5, default=power_on)
    mode = Int("SliceMode", external=True, min=0, max=20)
    inputs = [Bool(f"SliceIn{n}", external=True) for n in range(5)]
    speed, lamp = Int("SliceSpeed"), Bool("SliceLamp")
    records = Block("SliceRec", TagType.INT, 1, 200, default_factory=lambda addr: addr)
    with Program(strict=False) as logic:
        with rung():
            copy(records[recipe], speed)
        with rung(speed > 5, mode == 3, *inputs):
            latch(lamp)
        with rung(speed == 7, Bool("SliceMan", external=True)):
            reset(lamp)
    assert ("SliceSpeed" in (_through_funcdep(logic)._elided_tags or {})) is elided


def _read_through_a_step(formula: Callable[[Any], Any]) -> Callable[[Any, Any], None]:
    def write(pick: Any, level: Any) -> None:
        math(formula(pick), Int("PowerIndex"))
        copy(_FIVE[Int("PowerIndex")], level)

    return write


def _write_in_a_loop(pick: Any, level: Any) -> None:
    with forloop(pick):
        copy(3, level)


@pytest.mark.parametrize("in_subroutine", [False, True])
@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda pick, level: copy(_FIVE[pick], level), id="pointer"),
        pytest.param(_read_through_a_step(lambda pick: pick), id="copy of a pointer"),
        pytest.param(_read_through_a_step(lambda pick: pick * 2 - 1), id="formula"),
        pytest.param(_write_in_a_loop, id="loop count"),
    ],
)
def test_slice_tries_the_power_on_value_of_an_input(
    write: Callable[[Any, Any], None], in_subroutine: bool
) -> None:
    """Check an input that powers on at 0, which is not in its choices.

    At 0 the first rung writes no level, so the level is what the last scan left.
    """
    pick = Int("PowerPick", external=True, choices={1: "a", 2: "b"})
    level = Int("PowerLevel")

    def body() -> None:
        with rung():
            write(pick, level)
        with rung(level == 9):
            latch(Bool("PowerSeen"))
        with rung(Bool("PowerOver", external=True)):
            copy(9, level)

    with Program(strict=False) as logic:
        if in_subroutine:
            with rung():
                call("Power")
            with subroutine("Power"):
                body()
        else:
            body()
    assert "PowerLevel" not in (_through_funcdep(logic)._elided_tags or {})


@pytest.mark.parametrize("in_subroutine", [False, True])
def test_slice_keeps_a_tag_that_a_letter_leaves_alone(in_subroutine: bool) -> None:
    """Check a TXT that holds a digit at power-on, so the check's own scan writes the number."""
    char = Char("LetterChar", external=True, choices={"7": "seven", "x": "bad"}, default="7")
    level = Int("LetterLevel")

    def body() -> None:
        with rung():
            copy(char, level, convert=to_value)
        with rung(level > 5):
            latch(Bool("LetterHigh"))

    with Program(strict=False) as logic:
        if in_subroutine:
            with rung():
                call("Letter")
            with subroutine("Letter"):
                body()
        else:
            body()
    ctx = _through_funcdep(logic)
    assert "LetterLevel" not in (ctx._elided_tags or {})
    assert "LetterLevel" in (ctx.stateful_dims or {})


# ---------------------------------------------------------------------------
# Functional dependencies: Y recomputed from X on every scan
# ---------------------------------------------------------------------------


def test_a_copy_through_a_pointer_is_no_functional_dependency() -> None:
    """Check that DS1 follows the source only while the pointer points at it."""
    regs = Block("DepReg", TagType.INT, 1, 4)
    source = Int("DepSource")
    with Program() as logic:
        with rung(regs[1] == 2):
            copy(1, Int("DepSeen"))
        with rung(Bool("DepLoad", external=True)):
            copy(Int("DepInput", external=True, min=0, max=3), source)
        with rung():
            copy(source, regs[_two_way_pointer("DepPtr")])
    ctx = _through_funcdep(logic)
    assert (ctx._elided_tags or {}).get("DepReg1") != "functional_dep"
    assert "DepReg1" in (ctx.stateful_dims or {})


# ---------------------------------------------------------------------------
# Dead writes
# ---------------------------------------------------------------------------


def test_a_text_whose_first_character_is_overwritten_is_not_a_dead_write() -> None:
    """Check that a to_text() copy is not a dead write after its first character is overwritten.

    Its other characters outlast the second copy into TXT1, and a later rung reads one of them.
    """
    txt = ClickBlocks().txt
    with Program(strict=False) as logic:
        with rung():
            copy(Int("DeadSource"), txt[1], convert=to_text())
        with rung():
            copy("A", txt[1])
        with rung(txt[1] == "A", txt[3] == "B"):
            copy(1, Int("DeadSeen"))
    codes = [finding.code for finding in logic.check().findings]
    assert "TAG_DEAD_WRITE" not in codes
