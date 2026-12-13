from __future__ import annotations

import inspect
import warnings
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pyrung.core._source import (
    _capture_source,
)
from pyrung.core.copy_converters import CopyConverter
from pyrung.core.instruction import (
    BlockCopyInstruction,
    BreakInstruction,
    CalcInstruction,
    CallInstruction,
    ContinueInstruction,
    CopyInstruction,
    EnabledFunctionCallInstruction,
    EndInstruction,
    FillInstruction,
    FunctionCallInstruction,
    Instruction,
    LatchInstruction,
    OutInstruction,
    PackBitsInstruction,
    PackTextInstruction,
    PackWordsInstruction,
    ResetInstruction,
    ReturnInstruction,
    SearchInstruction,
    UnpackToBitsInstruction,
    UnpackToWordsInstruction,
)
from pyrung.core.instruction.operands import TagArg, parse_value
from pyrung.core.memory_block import BlockRange, RangeComparison
from pyrung.core.tag import ImmediateRef, Tag, TagType

from .context import Program, SubroutineFunc, _require_rung_context, _validate_subroutine_name
from .context._state import _building, _current_forloop_body

if TYPE_CHECKING:
    from pyrung.core.memory_block import IndirectExprRef, IndirectRef


def _attach_instruction(
    ctx: Any,
    instruction: Any,
    source_file: str | None,
    source_line: int | None,
) -> None:
    """Attach source metadata and append an instruction to the current rung."""
    instruction.source_file, instruction.source_line = source_file, source_line
    ctx._rung.add_instruction(instruction)


def _capture_instruction_context(
    func_name: str,
    *,
    source_depth: int,
) -> tuple[Any, str | None, int | None]:
    """Capture required rung context and source location for a DSL instruction call."""
    ctx = _require_rung_context(func_name)
    ctx._assert_no_pending_required_builder(func_name)
    source_file, source_line = _capture_source(depth=source_depth)
    return ctx, source_file, source_line


def _add_instruction(
    func_name: str,
    instruction_cls: type[Instruction],
    *args: Any,
    source_depth: int = 4,
    **kwargs: Any,
) -> Any:
    """Build an instruction, capture source metadata, and append it to the rung."""
    ctx, source_file, source_line = _capture_instruction_context(
        func_name,
        source_depth=source_depth,
    )
    instruction = instruction_cls(*args, **kwargs)
    _attach_instruction(ctx, instruction, source_file, source_line)
    return instruction


def _validate_function_call(
    fn: Any,
    ins: dict[str, Any] | None,
    outs: dict[str, Any] | None,
    *,
    func_name: str,
    has_enabled: bool = False,
) -> None:
    """Validate callback contract for run_function/run_enabled_function DSL entry points."""
    if not callable(fn):
        raise TypeError(f"{func_name}() fn must be callable, got {type(fn).__name__}")

    if inspect.iscoroutinefunction(fn) or inspect.iscoroutinefunction(type(fn).__call__):
        raise TypeError(f"{func_name}() fn must be synchronous (async def is not supported)")

    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return

    if ins is not None:
        if not isinstance(ins, dict):
            raise TypeError(f"{func_name}() ins must be a dict, got {type(ins).__name__}")
    elif has_enabled:
        ins = {}

    if ins is not None:
        bind_kwargs = {k: object() for k in ins}
        bind_args = (object(),) if has_enabled else ()
        try:
            signature.bind(*bind_args, **bind_kwargs)
        except TypeError as exc:
            raise TypeError(
                f"{func_name}() ins keys {sorted(ins.keys())} do not match the parameters of "
                f"{getattr(fn, '__name__', repr(fn))!r}. Name each key after a parameter of "
                "the function."
            ) from exc

    if outs is not None and not isinstance(outs, dict):
        raise TypeError(f"{func_name}() outs must be a dict, got {type(outs).__name__}")


def out(
    target: Tag | BlockRange | ImmediateRef, *, oneshot: bool = False
) -> Tag | BlockRange | ImmediateRef:
    """Output coil instruction (OUT).

    Sets target to True when rung is true.
    Resets to False when rung goes false.

    Example:
        with rung(Button):
            out(Light)
            out(Y.select(1, 4))
    """
    ctx, source_file, source_line = _capture_instruction_context("out", source_depth=3)
    _attach_instruction(ctx, OutInstruction(target, oneshot=oneshot), source_file, source_line)
    return target


def latch(target: Tag | BlockRange | ImmediateRef) -> Tag | BlockRange | ImmediateRef:
    """Latch/Set instruction (SET).

    Sets target to True. Unlike OUT, does NOT reset when rung goes false.
    Use reset() to turn off.

    Example:
        with rung(StartButton):
            latch(MotorRunning)
            latch(C.select(1, 8))
    """
    ctx, source_file, source_line = _capture_instruction_context("latch", source_depth=3)
    _attach_instruction(ctx, LatchInstruction(target), source_file, source_line)
    return target


def reset(target: Tag | BlockRange | ImmediateRef) -> Tag | BlockRange | ImmediateRef:
    """Reset/Unlatch instruction (RST).

    Clears targets to their type's OFF/zero value, independent of their
    initialization default.

    Example:
        with rung(StopButton):
            reset(MotorRunning)
            reset(C.select(1, 8))
    """
    ctx, source_file, source_line = _capture_instruction_context("reset", source_depth=3)
    _attach_instruction(ctx, ResetInstruction(target), source_file, source_line)
    return target


def copy(
    source: Any,
    target: Tag | IndirectRef | IndirectExprRef,
    *,
    convert: CopyConverter | None = None,
    oneshot: bool = False,
) -> Tag | IndirectRef | IndirectExprRef:
    """Copy instruction (CPY/MOV).

    Copies source value to target.  Pass ``convert=`` for text/numeric
    conversion (see :mod:`pyrung.core.copy_converters`).

    Example:
        with rung(Button):
            copy(5, StepNumber)
    """
    if isinstance(source, bool) and convert is None:
        match parse_value(target):
            case TagArg(tag=resolved) if resolved.type == TagType.BOOL:
                alt = "latch" if source else "reset"
                warnings.warn(
                    f"copy({source}, {resolved.name}) writes a bool literal to a BOOL tag; "
                    f"use {alt}({resolved.name}) instead",
                    stacklevel=2,
                )
            case _:
                pass
    _add_instruction("copy", CopyInstruction, source, target, convert=convert, oneshot=oneshot)
    return target


def run_function(
    fn: Callable[..., dict[str, Any]],
    *,
    ins: dict[str, Tag | IndirectRef | IndirectExprRef | Any] | None = None,
    outs: dict[str, Tag | IndirectRef | IndirectExprRef] | None = None,
    oneshot: bool = False,
) -> None:
    """Execute a synchronous function when rung power is true."""
    ctx, source_file, source_line = _capture_instruction_context(
        "run_function",
        source_depth=3,
    )
    _validate_function_call(fn, ins, outs, func_name="run_function")
    _attach_instruction(
        ctx,
        FunctionCallInstruction(fn, ins=ins, outs=outs, oneshot=oneshot),
        source_file,
        source_line,
    )


def run_enabled_function(
    fn: Callable[..., dict[str, Any]],
    *,
    ins: dict[str, Tag | IndirectRef | IndirectExprRef | Any] | None = None,
    outs: dict[str, Tag | IndirectRef | IndirectExprRef] | None = None,
) -> None:
    """Execute a synchronous function every scan with rung enabled state."""
    ctx, source_file, source_line = _capture_instruction_context(
        "run_enabled_function",
        source_depth=3,
    )
    _validate_function_call(fn, ins, outs, func_name="run_enabled_function", has_enabled=True)
    enable_condition = ctx._rung._get_combined_condition()
    _attach_instruction(
        ctx,
        EnabledFunctionCallInstruction(fn, ins=ins, outs=outs, enable_condition=enable_condition),
        source_file,
        source_line,
    )


def blockcopy(
    source: Any,
    dest: Any,
    *,
    convert: CopyConverter | None = None,
    oneshot: bool = False,
) -> None:
    """Block copy instruction.

    Copies values from source BlockRange to dest BlockRange.
    Both ranges must have the same length.

    Pass ``convert=to_value`` or ``convert=to_ascii`` for text→numeric
    block conversion.  Only ``value`` and ``ascii`` modes are supported.

    Example:
        with rung(CopyEnable):
            blockcopy(DS.select(1, 10), DD.select(1, 10))

    Args:
        source: Source BlockRange or IndirectBlockRange from .select().
        dest: Dest BlockRange or IndirectBlockRange from .select().
        convert: Optional converter (to_value or to_ascii only).
        oneshot: If True, execute only once per rung activation.
    """
    _add_instruction(
        "blockcopy", BlockCopyInstruction, source, dest, convert=convert, oneshot=oneshot
    )


def fill(value: Any, dest: Any, *, oneshot: bool = False, hex: bool | int = False) -> None:
    """Fill instruction.

    Writes a constant value to every element in a BlockRange.

    Example:
        with rung(ClearEnable):
            fill(0, DS.select(1, 100))
        fill(0xF, Txt.select(1, 4), hex=True)   # "F" in each, as CLICK's fill(Fh, ...)

    Args:
        value: Value to write (literal, Tag, or Expression).
        dest: Dest BlockRange or IndirectBlockRange from .select().
        oneshot: If True, execute only once per rung activation.
        hex: If True, the value is one hex digit (0 to 0xF, but not 0xE), and each
            Char gets that digit. ``hex=1`` does the same. A larger count is refused,
            because CLICK's Fill takes one digit.
    """
    _add_instruction("fill", FillInstruction, value, dest, oneshot=oneshot, hex=hex)


def pack_bits(bit_block: Any, dest: Any, *, oneshot: bool = False) -> None:
    """Pack BOOL tags from a BlockRange into a register destination."""
    _add_instruction("pack_bits", PackBitsInstruction, bit_block, dest, oneshot=oneshot)


def pack_words(word_block: Any, dest: Any, *, oneshot: bool = False) -> None:
    """Pack two 16-bit tags from a BlockRange into a 32-bit destination."""
    _add_instruction("pack_words", PackWordsInstruction, word_block, dest, oneshot=oneshot)


def pack_text(
    source_range: Any,
    dest: Any,
    *,
    allow_whitespace: bool = False,
    oneshot: bool = False,
) -> None:
    """Pack Copy text mode: parse a TXT/CHAR range into a numeric destination."""
    _add_instruction(
        "pack_text",
        PackTextInstruction,
        source_range,
        dest,
        allow_whitespace=allow_whitespace,
        oneshot=oneshot,
    )


def unpack_to_bits(source: Any, bit_block: Any, *, oneshot: bool = False) -> None:
    """Unpack a register source into BOOL tags in a BlockRange."""
    _add_instruction(
        "unpack_to_bits",
        UnpackToBitsInstruction,
        source,
        bit_block,
        oneshot=oneshot,
    )


def unpack_to_words(source: Any, word_block: Any, *, oneshot: bool = False) -> None:
    """Unpack a 32-bit register source into two 16-bit tags in a BlockRange."""
    _add_instruction(
        "unpack_to_words",
        UnpackToWordsInstruction,
        source,
        word_block,
        oneshot=oneshot,
    )


# The standard ``math`` names for which pyrung exports its own version, for use in
# an expression.
_PYRUNG_MATH_NAMES = {
    "pi": "PI",
    **{
        name: name
        for name in (
            "sqrt",
            "sin",
            "cos",
            "tan",
            "asin",
            "acos",
            "atan",
            "radians",
            "degrees",
            "log",
            "log10",
        )
    },
}


class _MathInstruction:
    """Math instruction (CLICK's Math).

    Evaluates an expression and stores the result in dest, truncated to the
    destination tag's bit width (modular wrapping).

    Key differences from copy():
    - Truncates result to destination tag's type width
    - Division by zero produces 0 (not infinity)
    - Infers decimal/hex behavior from referenced tag types

    Example:
        with rung(Enable):
            math(DS1 * DS2 + DS3, Result)
            math(MaskA & MaskB, MaskResult)

    Args:
        expression: Expression, Tag, or literal to evaluate.
        dest: Destination tag (type determines truncation width).
        oneshot: If True, execute only once per rung activation.

    Returns:
        The dest tag.

    The name hides the standard ``math`` module in a file that imports
    both.  Then ``math.<name>`` raises an error that says what to use instead.
    """

    __name__ = "math"

    def __call__(self, expression: Any, dest: Tag, *, oneshot: bool = False) -> Tag:
        _add_instruction(
            "math",
            CalcInstruction,
            expression,
            dest,
            oneshot=oneshot,
        )
        return dest

    def __repr__(self) -> str:
        return "<pyrung instruction math>"

    def __reduce__(self) -> str:
        # Pickle by name, because this is the module-level instance.
        return "math"

    if not TYPE_CHECKING:
        # This runs at runtime only.  A type checker still reports ``math.isclose`` as
        # an unknown attribute, which is the earlier hint.

        def __getattr__(self, name: str) -> Any:
            if name.startswith("_"):
                raise AttributeError(name)
            own = _PYRUNG_MATH_NAMES.get(name)
            if own is not None:
                hint = f"for {name} in an expression, use pyrung's {own}: from pyrung import {own}"
            else:
                hint = (
                    "for the standard module, import it under another name: import math as pymath"
                )
            raise AttributeError(
                f"math.{name}: math here is pyrung's math() instruction, which hides the "
                f"standard math module; {hint}"
            )


math = _MathInstruction()
"""Math instruction (CLICK's Math): ``math(expression, dest, *, oneshot=False)``.

Evaluates *expression* and stores it in *dest*, truncated to the destination's
width (modular wrapping).  Division by zero gives 0; decimal or hex mode is
inferred from the tags read.
"""


def calc(expression: Any, dest: Tag, *, oneshot: bool = False) -> Tag:
    """Deprecated.  Use ``math()``, CLICK's name for the Math instruction."""
    warnings.warn(
        "calc() is now math(), CLICK's name for the Math instruction; "
        "calc() will be removed in a later release",
        FutureWarning,
        stacklevel=2,
    )
    _add_instruction(
        "calc",
        CalcInstruction,
        expression,
        dest,
        oneshot=oneshot,
        call="calc()",
    )
    return dest


def search(
    comparison: RangeComparison,
    *,
    result: Tag,
    found: Tag,
    continuous: bool = False,
    oneshot: bool = False,
) -> Tag:
    """Search instruction.

    Scans a selected range and writes the first matching address into `result`.
    Writes `found` True on hit; on miss writes `result=-1` and `found=False`.

    The first argument is a comparison expression built from a ``.select()`` range::

        search(DS.select(1, 100) >= 100, result=FoundAddr, found=FoundFlag)
        search(Txt.select(1, 50) == "A", result=FoundAddr, found=FoundFlag)
    """
    if not isinstance(comparison, RangeComparison):
        raise TypeError(
            "search() expects a comparison expression, "
            f"e.g. DS.select(1, 10) >= 100, got {type(comparison).__name__}"
        )
    _add_instruction(
        "search",
        SearchInstruction,
        comparison,
        result=result,
        found=found,
        continuous=continuous,
        oneshot=oneshot,
    )
    return result


def call(target: str | SubroutineFunc) -> None:
    """Call a subroutine instruction.

    Executes the named subroutine when the rung is true.
    Accepts either a string name or a @subroutine-decorated function.

    Example:
        with rung(Button):
            call("init_sequence")

        with subroutine("init_sequence"):
            with rung():
                out(Light)

        # Or with decorator:
        @subroutine("init")
        def init_sequence():
            with rung():
                out(Light)

        with Program() as logic:
            with rung(Button):
                call(init_sequence)
    """
    ctx, source_file, source_line = _capture_instruction_context("call", source_depth=3)
    prog = Program._current()
    if prog is None:
        raise RuntimeError("call() must be used inside a Program context")

    if isinstance(target, SubroutineFunc):
        name = target.name
        if name not in prog.subroutines:
            target._register(prog)
    else:
        name = target
    name = _validate_subroutine_name(name)

    _attach_instruction(ctx, CallInstruction(name, prog), source_file, source_line)


def return_early() -> None:
    """Return from the current subroutine.

    Example:
        with subroutine("my_sub"):
            with rung(Abort):
                return_early()
    """
    ctx, source_file, source_line = _capture_instruction_context("return_early", source_depth=3)
    prog = Program._current()
    if prog is None:
        raise RuntimeError("return_early() must be called while a Program is open")
    if prog._current_subroutine is None:
        raise RuntimeError(
            "return_early() ends a subroutine, so call it only inside one. "
            "CLICK drops return() from the main program, which ends by itself. "
            "Use end_early() to end the main program's scan early."
        )
    _attach_instruction(ctx, ReturnInstruction(), source_file, source_line)


def end_early() -> None:
    """End this scan of the main program here. This is CLICK's conditional END.

    The rungs after it do not run on this scan. Each of them keeps its state.

    Example:
        with Program():
            with rung(Hold):
                end_early()
    """
    ctx, source_file, source_line = _capture_instruction_context("end_early", source_depth=3)
    prog = Program._current()
    if prog is None:
        raise RuntimeError("end_early() must be called while a Program is open")
    if prog._current_subroutine is not None:
        raise RuntimeError(
            "end_early() ends the main program's scan, so call it only in the main program. "
            "CLICK drops end() from a subroutine. Use return_early() to leave a subroutine early."
        )
    _attach_instruction(ctx, EndInstruction(), source_file, source_line)


def _loop_exit_context(func_name: str) -> tuple[Any, str | None, int | None]:
    ctx, source_file, source_line = _capture_instruction_context(func_name, source_depth=4)
    if getattr(ctx, "_loop", None) is None:
        if _building.forloops and _current_forloop_body() is None:
            # No CLICK reading shows what Break or Continue does on a branch, so pyrung
            # refuses them.
            raise RuntimeError(
                f"{func_name}() cannot sit in a branch(). Put it on the body rung itself, "
                f"as in: with forloop(...): with rung(...): {func_name}()"
            )
        raise RuntimeError(
            f"{func_name}() works only inside a forloop. Put it in a Rung with a contact in "
            f"the loop body, as in: with forloop(...): with rung(...): {func_name}()"
        )
    body_rung = ctx._rung
    if len(body_rung._conditions) <= body_rung._branch_condition_start:
        raise RuntimeError(f"{func_name}() needs a body rung with at least one contact")
    return ctx, source_file, source_line


def break_loop() -> None:
    """Leave the innermost forloop now; the scan continues after the loop.

    Must sit in a body rung with a contact (CLICK Break).

    Example:
        with rung(Enable):
            with forloop(10) as loop:
                with rung(Fault):
                    break_loop()
    """
    ctx, source_file, source_line = _loop_exit_context("break_loop")
    _attach_instruction(ctx, BreakInstruction(), source_file, source_line)


def continue_loop() -> None:
    """Skip the rest of this forloop iteration and start the next one.

    Must sit in a body rung with a contact (CLICK Continue).

    Example:
        with rung(Enable):
            with forloop(10) as loop:
                with rung(Src[loop.idx] == 0):
                    continue_loop()
                copy(Src[loop.idx], Dst[loop.idx])
    """
    ctx, source_file, source_line = _loop_exit_context("continue_loop")
    _attach_instruction(ctx, ContinueInstruction(), source_file, source_line)
