"""A pointer is refused as an operand, and works as a whole formula, source or side."""

from __future__ import annotations

import operator
from typing import Any

import pytest

from pyrung.circuitpy.codegen import compile_kernel
from pyrung.core import (
    PLC,
    Block,
    Bool,
    CompiledPLC,
    Dint,
    Int,
    Program,
    TagType,
    acos,
    asin,
    atan,
    copy,
    cos,
    degrees,
    log,
    log10,
    lro,
    lsh,
    math,
    out,
    radians,
    randint,
    rro,
    rsh,
    rung,
    sin,
    sqrt,
    tan,
)
from pyrung.core.expression import LiteralExpr
from tests.core.kernel_step import step_compiled_kernel

_MESSAGE = (
    r"^An expression got the {kind} pointer {name} as an operand\. pyrung cannot compute with "
    r"a pointer\. copy\(\) the pointer's element into a tag first, and use that tag in the "
    r"expression\.$"
)

Tbl = Block("Tbl", TagType.INT, 1, 50)
Bits = Block("Bits", TagType.BOOL, 1, 50)
Txt = Block("Txt", TagType.CHAR, 1, 50)
P = Int("P")
A = Int("A")
Flag = Bool("Flag")

_POINTERS = {
    "tag": (lambda: Tbl[P], r"Tbl\[P\]"),
    "expression": (lambda: Tbl[P + 2], r"Tbl\[\(?P \+ 2\)?\]"),
}
_BINARY = [
    operator.add,
    operator.sub,
    operator.mul,
    operator.truediv,
    operator.floordiv,
    operator.mod,
    operator.pow,
    operator.and_,
    operator.or_,
    operator.xor,
    operator.lshift,
    operator.rshift,
]
_OTHERS = {"tag": A, "expression": A + 1, "constant": 2, "bool": Flag}
_UNARY = [operator.neg, operator.pos, abs, operator.invert]
_FUNCS = [sqrt, sin, cos, tan, asin, acos, atan, radians, degrees, log, log10]
_PAIRS = [lsh, rsh, lro, rro, randint]


@pytest.fixture(params=_POINTERS)
def pointer(request) -> tuple[Any, str]:
    build, name = _POINTERS[request.param]
    return build(), _MESSAGE.format(kind="Int", name=name)


@pytest.mark.parametrize("op", _BINARY)
@pytest.mark.parametrize("other", list(_OTHERS.values()), ids=list(_OTHERS))
def test_a_pointer_on_either_side_of_an_operator_is_refused(pointer, op, other) -> None:
    ref, message = pointer
    with pytest.raises(TypeError, match=message):
        op(ref, other)
    with pytest.raises(TypeError, match=message):
        op(other, ref)


@pytest.mark.parametrize("op", _BINARY)
def test_two_pointers_are_refused(pointer, op) -> None:
    ref, message = pointer
    with pytest.raises(TypeError, match=message):
        op(ref, ref)


@pytest.mark.parametrize("op", _UNARY + _FUNCS + [LiteralExpr])
def test_a_pointer_after_a_sign_or_in_a_function_is_refused(pointer, op) -> None:
    ref, message = pointer
    with pytest.raises(TypeError, match=message):
        op(ref)


@pytest.mark.parametrize("func", _PAIRS)
def test_a_pointer_as_either_argument_is_refused(pointer, func) -> None:
    ref, message = pointer
    with pytest.raises(TypeError, match=message):
        func(ref, 2)
    with pytest.raises(TypeError, match=message):
        func(A, ref)


@pytest.mark.parametrize(
    "build",
    [
        lambda ref: math((A + 1) * (2 - sqrt(ref)), A),
        lambda ref: copy(A + ref, A),
        lambda ref: rung(A + ref > 5),
        lambda ref: rung(5 < ref - A),
        lambda ref: Tbl[A + ref],
    ],
    ids=["nested", "copy", "condition", "condition-right", "index"],
)
def test_a_nested_pointer_is_refused_at_build(pointer, build) -> None:
    ref, message = pointer
    with Program(strict=False), pytest.raises(TypeError, match=message):
        build(ref)


def test_a_bool_pointer_is_refused_too() -> None:
    with pytest.raises(TypeError, match=_MESSAGE.format(kind="Bool", name=r"Bits\[P\]")):
        ~Bits[P]  # ty: ignore[unsupported-operator]


def test_a_char_pointer_keeps_the_advice_for_text() -> None:
    for build in (lambda: A + Txt[P], lambda: Txt[P] + A, lambda: operator.neg(Txt[P])):
        with pytest.raises(TypeError, match="convert=to_value"):
            build()


@pytest.mark.parametrize("engine", ["interpreted", "compiled", "legacy", "blockless"])
def test_the_forms_that_take_a_whole_pointer_still_work(engine) -> None:
    results = {name: Dint(name) for name in ("MTag", "MExpr", "CTag", "CExpr", "Wrote")}
    coils = {name: Bool(name) for name in ("Right", "Left", "Both", "Ptr", "Not")}
    with Program(strict=False) as prog:
        with rung():
            copy(3, P)
            copy(4, A)
            copy(7, Tbl[3])
            copy(9, Tbl[5])
            math(Tbl[P], results["MTag"])
            math(Tbl[P + 2], results["MExpr"])
            copy(Tbl[P], results["CTag"])
            copy(Tbl[P + 2], results["CExpr"])
            copy(A + 7, Tbl[P + 10])
            copy(Tbl[13], results["Wrote"])
        for condition, coil in (
            (Tbl[P] > 5, coils["Right"]),
            (A + 1 > Tbl[P], coils["Left"]),
            (Tbl[P + 2] == A + 5, coils["Both"]),
            (Tbl[P] < Tbl[P + 2], coils["Ptr"]),
            (Tbl[P] != 7, coils["Not"]),
        ):
            with rung(condition):
                out(coil)
    if engine in ("interpreted", "compiled"):
        runner = (PLC if engine == "interpreted" else CompiledPLC)(prog, dt=0.010)
        runner.step()
        tags = dict(runner.current_state.tags)
    else:
        compiled = compile_kernel(prog, blockless=engine == "blockless")
        kernel = compiled.create_kernel()
        step_compiled_kernel(compiled, kernel, dt=0.010)
        tags = dict(kernel.tags)
    assert [tags[name] for name in results] == [7, 9, 7, 9, 11]
    assert [bool(tags[name]) for name in coils] == [True, False, True, True, False]
