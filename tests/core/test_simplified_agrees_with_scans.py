"""simplified() against real scans, on small random programs.

Each program holds coils, latches, resets, branches, subroutine calls and early returns.  It
also holds number compares, a Real that can be NaN, and pointers.  For every combination of the
Bool inputs, a scan from power-up has to leave each tag as its form says.
"""

from __future__ import annotations

import itertools
import math
import operator
import random
from collections.abc import Sequence
from typing import Any

import pytest

from pyrung import (
    PLC,
    Block,
    Bool,
    Int,
    Or,
    Program,
    Real,
    TagType,
    branch,
    call,
    copy,
    latch,
    out,
    reset,
    return_early,
    rung,
    subroutine,
)
from pyrung.core.analysis.simplified import And, Atom, Const, Expr
from tests.patching import patch_names

INPUTS = [Bool(name, external=True) for name in ("A", "B", "C")]
#: No rung writes these.  Each scan gets one of the values.  The pointer is not external, so the
#: program graph takes it for a pointer that stays 0.
NUMBERS = {
    Int("N", external=True): (0, 1, 2),
    Int("Ptr"): (1, 2, 3),
    Real("Level", external=True): (1.0, 5.0, math.nan),
}
N, PTR, LEVEL = NUMBERS
STEP = Int("Step")
#: Two blocks past the size where the program graph lists what a pointer writes.
BIT, TABLE = Block("Bit", TagType.BOOL, 1, 2000), Block("Table", TagType.INT, 1, 3000)
#: The rungs write all of these bits and never read the last three.
READ = [Bool("P"), Bool("Q"), Bool("R"), BIT[1], BIT[2]]
UNREAD = [Bool("X"), Bool("Y"), Bool("Z", default=True)]
BITS = READ + UNREAD
WRITTEN = {tag.name: tag for tag in [*BITS, BIT[3], BIT[4], STEP, TABLE[1], TABLE[2], TABLE[3]]}
SUBROUTINES = ("first", "second")
ORDER = {
    "eq": operator.eq,
    "ne": operator.ne,
    "lt": operator.lt,
    "le": operator.le,
    "gt": operator.gt,
    "ge": operator.ge,
}


def _compare(pick: random.Random) -> Any:
    kind = pick.random()
    if kind < 0.4:
        return pick.choice([LEVEL < 5.0, LEVEL >= 5.0, N < LEVEL, LEVEL > 2.0, LEVEL <= N])
    if kind < 0.8:
        return pick.choice([N < 2, N == 1, STEP == 1, STEP != 1, STEP == N, STEP, TABLE[2] >= N])
    return pick.choice([N == TABLE[PTR], N != TABLE[PTR], TABLE[PTR] == 1, STEP < TABLE[PTR + 1]])


def _contact(pick: random.Random) -> Any:
    if pick.random() < 0.15:
        return _compare(pick)
    tag = pick.choice(INPUTS * 2 + READ)
    contact = ~tag if pick.random() < 0.3 else tag
    return Or(contact, pick.choice(INPUTS + READ)) if pick.random() < 0.2 else contact


def _write(pick: random.Random) -> None:
    kind = pick.random()
    if kind < 0.9:
        pick.choice([out, out, out, latch, reset])(pick.choice(BITS))
    elif kind < 0.94:
        copy(pick.choice([0, 1, 2]), pick.choice([STEP, TABLE[2]]))
    elif kind < 0.97:
        copy(1, pick.choice([TABLE[PTR], TABLE[PTR + 1]]))
    else:
        copy(pick.choice(INPUTS), pick.choice([BIT[PTR], BIT[PTR + 1]]))


def _rung(pick: random.Random, calls: Sequence[str]) -> None:
    with rung(*(_contact(pick) for _ in range(pick.randint(0, 2)))):
        for _ in range(pick.randint(1, 3)):
            kind = pick.random()
            if kind < 0.3:
                with branch(_contact(pick)):
                    _write(pick)
                    if pick.random() < 0.2:
                        with branch(_contact(pick)):
                            _write(pick)
            elif kind < 0.5 and calls:
                call(pick.choice(calls))
            else:
                _write(pick)


def _program(seed: int) -> Program:
    pick = random.Random(seed)
    with Program(strict=False) as program:
        for index, name in enumerate(SUBROUTINES):
            with subroutine(name, strict=False):
                _rung(pick, SUBROUTINES[:index])
                if pick.random() < 0.3:
                    with rung(_contact(pick)):
                        _write(pick)
                        return_early()
                _rung(pick, SUBROUTINES[:index])
        for _ in range(pick.randint(3, 6)):
            _rung(pick, SUBROUTINES)
    return program


def _scan(program: Program, inputs: dict[str, Any]) -> tuple[dict[str, set[Any]], dict[str, Any]]:
    """Run one scan from power-up.

    Return each value that each tag has on the way, and the value that the scan leaves.
    """
    plc = PLC(program, dt=0.010)
    patch_names(plc, inputs)
    seen = {name: {value} for name, value in inputs.items()}
    seen |= {name: {tag.default} for name, tag in WRITTEN.items()}
    for step in plc.debug.scan_steps_debug():
        for name, tag in WRITTEN.items():
            seen[name].add(step.ctx.get_tag(name, tag.default))
    return seen, {name: plc.state.tags.get(name, tag.default) for name, tag in WRITTEN.items()}


def _tags(expr: Expr) -> set[str]:
    if isinstance(expr, Const):
        return set()
    if isinstance(expr, Atom):
        return {expr.tag, expr.operand} if expr.operand_is_tag else {expr.tag}
    return set().union(*map(_tags, expr.terms))


def _is_on(expr: Expr, values: dict[str, Any]) -> bool:
    if isinstance(expr, Const):
        return expr.value
    if isinstance(expr, Atom):
        value = values[expr.tag]
        if expr.form in ("xic", "xio", "truthy"):
            return bool(value) is (expr.form != "xio")
        other = values[expr.operand] if expr.operand_is_tag else expr.operand
        holds = ORDER[expr.form.removeprefix("not_")](value, other)
        return holds is not expr.form.startswith("not_")
    return (all if isinstance(expr, And) else any)(_is_on(term, values) for term in expr.terms)


@pytest.mark.parametrize("first_seed", range(0, 160, 40))
def test_each_form_agrees_with_every_scan(first_seed: int) -> None:
    shown = 0
    for seed in range(first_seed, first_seed + 40):
        program = _program(seed)
        forms = program.simplified()
        pick = random.Random(seed)
        for bits in itertools.product([False, True], repeat=len(INPUTS)):
            inputs: dict[str, Any] = {tag.name: on for tag, on in zip(INPUTS, bits, strict=True)}
            inputs |= {tag.name: pick.choice(values) for tag, values in NUMBERS.items()}
            seen, left = _scan(program, inputs)
            for name, form in forms.items():
                if form.expr is None:
                    assert form.reason
                    continue
                shown += 1
                names = sorted(_tags(form.expr))
                # A tag that a rung writes stands for the value that the reading rung sees.
                # Mostly the tag has only one value in the scan.
                answers = {
                    _is_on(form.expr, dict(zip(names, each, strict=True)))
                    for each in itertools.product(*(seen[each] for each in names))
                }
                assert left[name] in answers, f"seed {seed}, inputs {inputs}: {form}"
    assert shown > 400
