"""Check that an ``immediate()`` operand reads and writes its plain tag on every backend.

``immediate()`` is a hint for the CLICK export. In simulation it does nothing. Wherever the
interpreter uses the value or type of the wrapped tag, the compiled kernel and the generated
CircuitPython must use the same one.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from pyrung.circuitpy import P1AM, RunStopConfig, generate_circuitpy
from pyrung.core import (
    PLC,
    Block,
    Bool,
    CompiledPLC,
    Counter,
    Dint,
    Int,
    Program,
    Real,
    Tag,
    TagType,
    Timer,
    Word,
    blockcopy,
    copy,
    count_down,
    count_up,
    event_drum,
    fill,
    math,
    on_delay,
    out,
    pack_bits,
    pack_text,
    pack_words,
    run_enabled_function,
    run_function,
    rung,
    search,
    shift,
    time_drum,
    time_event_drum,
    unpack_to_bits,
    unpack_to_words,
)
from pyrung.core.copy_converters import to_ascii, to_text, to_value
from pyrung.core.system_points import system
from pyrung.core.tag import immediate
from tests.circuitpy.test_codegen import _context_for_program, _run_single_scan_source


class _InputsHighBase:
    """A P1AM base that reads inputs 1 and 2 of slot 1 as on and discards every write."""

    def rollCall(self, modules):
        return None

    def readDiscrete(self, slot):
        return 0b11 if slot == 1 else 0

    def writeDiscrete(self, value, slot):
        return None

    def readAnalog(self, slot, ch):
        return 0

    def writeAnalog(self, value, slot, ch):
        return None

    def readTemperature(self, slot, ch):
        return 0.0


def _hardware():
    hw = P1AM()
    x = hw.slot(1, "P1-08SIM")
    y = hw.slot(2, "P1-08TRS")
    return hw, x, y


def _on_every_backend(
    program: Program, hw: P1AM, inputs: tuple[Tag, ...], watch: tuple[Tag, ...], monkeypatch
) -> dict[str, tuple]:
    """Return the values of *watch* after two scans with *inputs* on, keyed by backend."""
    results: dict[str, tuple] = {}
    for name, cls in (("interpreted", PLC), ("compiled", CompiledPLC)):
        plc = cls(program)
        for _ in range(2):
            plc.patch({tag: True for tag in inputs})
            plc.step()
        tags = plc.current_state.tags
        results[name] = tuple(tags.get(tag.name, tag.default) for tag in watch)
    result = generate_circuitpy(
        program,
        hw,
        target_scan_ms=10.0,
        runstop=RunStopConfig(debounce_ms=0, run_when_high=False),
    )
    namespace = _run_single_scan_source(
        result.code, monkeypatch, _InputsHighBase(), runtime_source=result.runtime, scans=2
    )
    ctx = _context_for_program(program, hw)
    results["circuitpy"] = tuple(eval(ctx.symbol_for_tag(tag), namespace) for tag in watch)
    return results


Case = Callable[..., tuple[P1AM, Program, tuple[Tag, ...], tuple[Tag, ...]]]


def _copy_real_into_dint(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    src = Real("Src", default=3.7)
    big = Real("Big", default=1.0e12)
    dest = Dint("Dest")
    clamped = Dint("Clamped")
    with Program(strict=False) as prog:
        with rung():
            copy(wrap(src), dest)
            copy(wrap(big), clamped)
    return hw, prog, (), (dest, clamped, system.fault.out_of_range)


def _copy_int_into_int(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    src = Int("Src", default=-12)
    dest = Int("Dest")
    with Program(strict=False) as prog:
        with rung():
            copy(wrap(src), dest)
    return hw, prog, (), (dest,)


def _copy_input_into_bool(wrap: Callable[[Any], Any] = immediate):
    hw, x, _y = _hardware()
    dest = Bool("Dest")
    with Program(strict=False) as prog:
        with rung():
            copy(wrap(x[1]), dest)
    return hw, prog, (x[1],), (dest,)


def _copy_into_output(wrap: Callable[[Any], Any] = immediate):
    hw, x, y = _hardware()
    with Program(strict=False) as prog:
        with rung():
            copy(x[1], wrap(y[1]))
    return hw, prog, (x[1],), (y[1],)


def _copy_to_text(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    src = Int("Src", default=42)
    txt = Block("Txt", TagType.CHAR, 1, 4)
    with Program(strict=False) as prog:
        with rung():
            copy(wrap(src), wrap(txt[1]), convert=to_text())
            copy(txt[2], txt[4])
    return hw, prog, (), (txt[1], txt[4])


def _copy_text_to_value(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    txt = Block("Txt", TagType.CHAR, 1, 2)
    digit = Int("Digit")
    letter = Int("Letter", default=4)
    with Program(strict=False) as prog:
        with rung():
            copy("7", txt[1])
            copy("x", txt[2])
            copy(wrap(txt[1]), digit, convert=to_value)
            copy(wrap(txt[2]), letter, convert=to_value)
    return hw, prog, (), (digit, letter, system.fault.out_of_range, system.fault.address_error)


def _blockcopy_inputs(wrap: Callable[[Any], Any] = immediate):
    hw, x, _y = _hardware()
    bits = Block("Bits", TagType.BOOL, 1, 4)
    with Program(strict=False) as prog:
        with rung():
            blockcopy(wrap(x.select(1, 3)), wrap(bits.select(1, 3)))
    return hw, prog, (x[1], x[2]), tuple(bits[i] for i in range(1, 4))


def _blockcopy_registers(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    ds = Block("DS", TagType.INT, 1, 8)
    with Program(strict=False) as prog:
        with rung():
            copy(7, ds[1])
            copy(-3, ds[2])
            blockcopy(wrap(ds.select(1, 2)), wrap(ds.select(5, 6)))
    return hw, prog, (), (ds[5], ds[6])


def _blockcopy_text_to_numbers(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    txt = Block("Txt", TagType.CHAR, 1, 3)
    ds = Block("DS", TagType.INT, 1, 6)
    with Program(strict=False) as prog:
        with rung():
            copy("4", txt[1])
            copy("A", txt[2])
            copy("9", txt[3])
            blockcopy(wrap(txt.select(1, 3)), wrap(ds.select(1, 3)), convert=to_ascii)
            blockcopy(wrap(txt.select(1, 3)), wrap(ds.select(4, 6)), convert=to_value)
    return (
        hw,
        prog,
        (),
        (*(ds[i] for i in range(1, 7)), system.fault.out_of_range, system.fault.address_error),
    )


def _fill_registers(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    src = Real("Src", default=2.5)
    ds = Block("DS", TagType.INT, 1, 4)
    with Program(strict=False) as prog:
        with rung():
            fill(wrap(src), wrap(ds.select(1, 3)))
    return hw, prog, (), tuple(ds[i] for i in range(1, 4))


def _fill_outputs(wrap: Callable[[Any], Any] = immediate):
    hw, x, y = _hardware()
    with Program(strict=False) as prog:
        with rung():
            fill(wrap(x[1]), wrap(y.select(1, 3)))
    return hw, prog, (x[1],), tuple(y[i] for i in range(1, 4))


def _fill_text(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    letter = Block("Letter", TagType.CHAR, 1, 1)
    txt = Block("Txt", TagType.CHAR, 1, 3)
    with Program(strict=False) as prog:
        with rung():
            copy("Q", letter[1])
            fill(wrap(letter[1]), wrap(txt.select(1, 3)))
    return hw, prog, (), tuple(txt[i] for i in range(1, 4))


def _pack_bits_inputs(wrap: Callable[[Any], Any] = immediate):
    hw, x, _y = _hardware()
    word = Word("Packed")
    with Program(strict=False) as prog:
        with rung():
            pack_bits(wrap(x.select(1, 8)), wrap(word))
    return hw, prog, (x[1], x[2]), (word,)


def _unpack_to_outputs(wrap: Callable[[Any], Any] = immediate):
    hw, _x, y = _hardware()
    word = Word("Source", default=0b101)
    with Program(strict=False) as prog:
        with rung():
            unpack_to_bits(wrap(word), wrap(y.select(1, 4)))
    return hw, prog, (), tuple(y[i] for i in range(1, 5))


def _pack_and_unpack_words(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    words = Block("Words", TagType.INT, 1, 4)
    packed = Dint("Packed")
    source = Dint("Source", default=0x00030004)
    with Program(strict=False) as prog:
        with rung():
            copy(1, words[1])
            copy(2, words[2])
            pack_words(wrap(words.select(1, 2)), wrap(packed))
            unpack_to_words(wrap(source), wrap(words.select(3, 4)))
    return hw, prog, (), (packed, words[3], words[4])


def _pack_text_digits(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    txt = Block("Txt", TagType.CHAR, 1, 3)
    dest = Int("Dest")
    with Program(strict=False) as prog:
        with rung():
            copy("1", txt[1])
            copy("2", txt[2])
            copy("3", txt[3])
            pack_text(wrap(txt.select(1, 3)), wrap(dest))
    return hw, prog, (), (dest,)


def _calc_of_an_immediate(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    src = Int("Src", default=9)
    dest = Dint("Dest")
    with Program(strict=False) as prog:
        with rung():
            math(wrap(src), dest)
    return hw, prog, (), (dest,)


def _search_for_an_immediate(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    ds = Block("DS", TagType.INT, 1, 4)
    wanted = Int("Wanted", default=5)
    result = Dint("Result")
    found = Bool("Found")
    with Program(strict=False) as prog:
        with rung():
            copy(5, ds[3])
            search(ds.select(1, 4) == wrap(wanted), result=result, found=found)
    return hw, prog, (), (result, found)


def _search_text_for_an_immediate(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    txt = Block("Txt", TagType.CHAR, 1, 4)
    wanted = Block("Wanted", TagType.CHAR, 1, 1)
    result = Dint("Result")
    found = Bool("Found")
    with Program(strict=False) as prog:
        with rung():
            copy("K", wanted[1])
            copy("K", txt[3])
            search(txt.select(1, 4) == wrap(wanted[1]), result=result, found=found)
    return hw, prog, (), (result, found)


def _search_at_least_an_immediate(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    ds = Block("DS", TagType.INT, 1, 4)
    floor = Int("Floor", default=6)
    result = Dint("Result")
    found = Bool("Found")
    with Program(strict=False) as prog:
        with rung():
            copy(3, ds[1])
            copy(8, ds[2])
            search(ds.select(1, 4) >= wrap(floor), result=result, found=found)
    return hw, prog, (), (result, found)


def _double(a):
    return {"o": a * 2}


def _run_function_operands(wrap: Callable[[Any], Any] = immediate):
    hw, _x, _y = _hardware()
    src = Int("Src", default=21)
    dest = Int("Dest")
    with Program(strict=False) as prog:
        with rung():
            run_function(_double, ins={"a": wrap(src)}, outs={"o": wrap(dest)})
    return hw, prog, (), (dest,)


def _plus_one_when_enabled(enabled, a):
    return {"o": a + 1 if enabled else 0}


def _run_enabled_function_operands(wrap: Callable[[Any], Any] = immediate):
    hw, x, _y = _hardware()
    src = Int("Src", default=20)
    dest = Int("Dest")
    with Program(strict=False) as prog:
        with rung(x[1]):
            run_enabled_function(
                _plus_one_when_enabled, ins={"a": wrap(src)}, outs={"o": wrap(dest)}
            )
    return hw, prog, (x[1],), (dest,)


_CASES: dict[str, Case] = {
    "copy Real into Dint": _copy_real_into_dint,
    "copy Int into Int": _copy_int_into_int,
    "copy input into Bool": _copy_input_into_bool,
    "copy into output": _copy_into_output,
    "copy to text": _copy_to_text,
    "copy text to value": _copy_text_to_value,
    "blockcopy inputs": _blockcopy_inputs,
    "blockcopy registers": _blockcopy_registers,
    "blockcopy text to numbers": _blockcopy_text_to_numbers,
    "fill registers": _fill_registers,
    "fill outputs": _fill_outputs,
    "fill text": _fill_text,
    "pack_bits inputs": _pack_bits_inputs,
    "unpack_to_bits outputs": _unpack_to_outputs,
    "pack and unpack words": _pack_and_unpack_words,
    "pack_text digits": _pack_text_digits,
    "calc of an immediate": _calc_of_an_immediate,
    "search for an immediate": _search_for_an_immediate,
    "search text for an immediate": _search_text_for_an_immediate,
    "search at least an immediate": _search_at_least_an_immediate,
    "run_function operands": _run_function_operands,
    "run_enabled_function operands": _run_enabled_function_operands,
}


@pytest.mark.parametrize("case", list(_CASES), ids=list(_CASES))
def test_immediate_operand_agrees_on_every_backend(case, monkeypatch):
    hw, prog, inputs, watch = _CASES[case]()
    results = _on_every_backend(prog, hw, inputs, watch, monkeypatch)
    assert results["compiled"] == results["interpreted"], results
    assert results["circuitpy"] == results["interpreted"], results


def _interpreted(program: Program, inputs: tuple[Tag, ...], watch: tuple[Tag, ...]) -> tuple:
    plc = PLC(program)
    for _ in range(2):
        plc.patch({tag: True for tag in inputs})
        plc.step()
    tags = plc.current_state.tags
    return tuple(tags.get(tag.name, tag.default) for tag in watch)


@pytest.mark.parametrize("case", list(_CASES), ids=list(_CASES))
def test_immediate_operand_reads_as_the_plain_one(case):
    """The interpreter gives the same answer for the wrapped program as for the plain one.

    The other backends are checked against the interpreter's answer for the wrapped program.
    """
    _hw, prog, inputs, watch = _CASES[case]()
    _hw, plain, plain_inputs, plain_watch = _CASES[case](wrap=lambda value: value)
    assert _interpreted(prog, inputs, watch) == _interpreted(plain, plain_inputs, plain_watch)


def _plus_one(a):
    return {"o": a + 1}


def _function_out_from_an_input(wrap: Callable[[Any], Any]):
    sel = Int("Sel", external=True, min=0, max=9)
    dest = Int("Dest", min=0, max=20)
    with Program(strict=False) as prog:
        with rung():
            run_function(_plus_one, ins={"a": sel}, outs={"o": wrap(dest)})
    return prog, dest


def test_a_value_written_through_an_immediate_function_out_lands():
    """An immediate() out is still a write: with ``Sel = 6``, one scan writes 7 to Dest."""
    prog, _dest = _function_out_from_an_input(immediate)
    plc = PLC(prog)
    plc.patch({"Sel": 6})
    plc.step()
    assert plc.current_state.tags["Dest"] == 7


_PIN_CASES = [
    "count_up reset",
    "count_up down",
    "count_down reset",
    "on_delay reset",
    "shift clock",
    "shift reset",
    *(
        f"{drum} {pin}"
        for drum in ("event_drum", "time_drum", "time_event_drum")
        for pin in ("reset", "jump", "jog")
    ),
]


def _pin_program(case: str, contact: Callable[[Any], Any]):
    """Return a program whose pin reads *contact* of input 1, and the tags that show its effect."""
    kind, pin = case.split()
    hw, x, _y = _hardware()
    counter, timer = Counter.clone("Cn"), Timer.clone("Tm")
    on, off = Bool("On", default=True), Bool("Off")
    bits = Block("Bits", TagType.BOOL, 1, 4)
    step, acc, done = Int("Step", default=2), Int("Acc"), Bool("Done")
    read = contact(x[1])
    with Program(strict=False) as prog:
        with rung(off if case == "count_up down" else on):
            if kind == "count_up":
                box = count_up(counter, preset=5)
                if pin == "down":
                    box.down(read).reset(off)
                else:
                    box.reset(read)
                watch = (counter.Acc,)
            elif kind == "count_down":
                count_down(counter, preset=-5).reset(read)
                watch = (counter.Acc,)
            elif kind == "on_delay":
                # The backends may time the first scan differently, so this watches the sign.
                on_delay(timer, preset=1000).reset(read)
                watch = (done,)
            elif kind == "shift":
                box = shift(bits.select(1, 4))
                if pin == "clock":
                    box.clock(read).reset(off)
                else:
                    box.clock(on).reset(read)
                watch = (bits[1],)
            else:
                common: dict[str, Any] = {
                    "outputs": [bits[1], bits[2]],
                    "pattern": [[1, 0], [0, 1], [1, 1]],
                    "current_step": step,
                    "completion_flag": done,
                }
                if kind == "event_drum":
                    drum: Any = event_drum(events=[off, off, off], **common)
                elif kind == "time_drum":
                    drum = time_drum(presets=[1000] * 3, accumulator=acc, **common)
                else:
                    drum = time_event_drum(
                        presets=[1000] * 3, events=[off, off, off], accumulator=acc, **common
                    )
                if pin == "reset":
                    drum.reset(read)
                elif pin == "jump":
                    drum.reset(off).jump(read, step=3)
                else:
                    drum.reset(off).jog(read)
                watch = (step,)
        if kind == "on_delay":
            with rung(timer.Acc > 0):
                out(done)
    return hw, prog, x[1], watch


@pytest.mark.parametrize("case", _PIN_CASES)
@pytest.mark.parametrize("negated", [False, True], ids=["no", "nc"])
def test_immediate_contact_in_a_pin_agrees_on_every_backend(case, negated, monkeypatch):
    def wrapped(tag: Any) -> Any:
        return ~immediate(tag) if negated else immediate(tag)

    def plain(tag: Any) -> Any:
        return ~tag if negated else tag

    hw, prog, source, watch = _pin_program(case, wrapped)
    results = _on_every_backend(prog, hw, (source,), watch, monkeypatch)
    assert results["compiled"] == results["interpreted"], results
    assert results["circuitpy"] == results["interpreted"], results

    _hw, plain_prog, plain_source, plain_watch = _pin_program(case, plain)
    with_input = _interpreted(plain_prog, (plain_source,), plain_watch)
    assert results["interpreted"] == with_input
    # The pin reads the input, so the values differ with the input off.
    _hw, idle_prog, _source, idle_watch = _pin_program(case, wrapped)
    assert _interpreted(idle_prog, (), idle_watch) != with_input


def test_an_int_tag_alone_is_no_pin_condition():
    level = Int("Level")
    with Program(strict=False):
        with rung():
            with pytest.raises(TypeError, match="cannot be a condition by itself"):
                count_up(Counter.clone("Cn"), preset=5).reset(level)
