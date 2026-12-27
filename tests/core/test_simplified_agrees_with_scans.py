"""simplified() against real scans, on small random programs.

Each program holds coils, latches, resets, branches, subroutine calls and early returns.  For
every combination of the inputs, a scan from power-up has to leave each tag as its form says.
"""

from __future__ import annotations

import itertools
import random
from collections.abc import Sequence
from typing import Any

import pytest

from pyrung import (
    PLC,
    Bool,
    Or,
    Program,
    branch,
    call,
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
#: The rungs write all of these bits and read only the first three.
READ, UNREAD = [Bool("P"), Bool("Q"), Bool("R")], [Bool("X"), Bool("Y"), Bool("Z", default=True)]
BITS = {tag.name: tag for tag in READ + UNREAD}
SUBROUTINES = ("first", "second")


def _contact(pick: random.Random) -> Any:
    tag = pick.choice(INPUTS + INPUTS + READ)
    contact = ~tag if pick.random() < 0.3 else tag
    return Or(contact, pick.choice(INPUTS + READ)) if pick.random() < 0.2 else contact


def _coil(pick: random.Random) -> None:
    pick.choice([out, out, out, latch, reset])(pick.choice(list(BITS.values())))


def _rung(pick: random.Random, calls: Sequence[str]) -> None:
    with rung(*(_contact(pick) for _ in range(pick.randint(0, 2)))):
        for _ in range(pick.randint(1, 3)):
            kind = pick.random()
            if kind < 0.3:
                with branch(_contact(pick)):
                    _coil(pick)
                    if pick.random() < 0.2:
                        with branch(_contact(pick)):
                            _coil(pick)
            elif kind < 0.5 and calls:
                call(pick.choice(calls))
            else:
                _coil(pick)


def _program(seed: int) -> Program:
    pick = random.Random(seed)
    with Program(strict=False) as program:
        for index, name in enumerate(SUBROUTINES):
            with subroutine(name, strict=False):
                _rung(pick, SUBROUTINES[:index])
                if pick.random() < 0.3:
                    with rung(_contact(pick)):
                        _coil(pick)
                        return_early()
                _rung(pick, SUBROUTINES[:index])
        for _ in range(pick.randint(3, 6)):
            _rung(pick, SUBROUTINES)
    return program


def _scan(
    program: Program, inputs: dict[str, bool]
) -> tuple[dict[str, set[bool]], dict[str, bool]]:
    """Run one scan from power-up.

    Return each value that each tag has on the way, and the value that the scan leaves.
    """
    plc = PLC(program, dt=0.010)
    patch_names(plc, inputs)
    seen = {name: {value} for name, value in inputs.items()}
    seen |= {name: {tag.default} for name, tag in BITS.items()}
    for step in plc.debug.scan_steps_debug():
        for name, tag in BITS.items():
            seen[name].add(step.ctx.get_tag(name, tag.default))
    return seen, {name: plc.state.tags.get(name, tag.default) for name, tag in BITS.items()}


def _tags(expr: Expr) -> set[str]:
    if isinstance(expr, Const):
        return set()
    return {expr.tag} if isinstance(expr, Atom) else set().union(*map(_tags, expr.terms))


def _is_on(expr: Expr, values: dict[str, bool]) -> bool:
    if isinstance(expr, Const):
        return expr.value
    if isinstance(expr, Atom):
        assert expr.form in ("xic", "xio")
        return values[expr.tag] is (expr.form == "xic")
    return (all if isinstance(expr, And) else any)(_is_on(term, values) for term in expr.terms)


@pytest.mark.parametrize("first_seed", range(0, 120, 40))
def test_each_form_agrees_with_every_scan(first_seed: int) -> None:
    shown = 0
    for seed in range(first_seed, first_seed + 40):
        program = _program(seed)
        forms = program.simplified()
        for inputs in itertools.product([False, True], repeat=len(INPUTS)):
            seen, left = _scan(
                program, {tag.name: on for tag, on in zip(INPUTS, inputs, strict=True)}
            )
            for name, form in forms.items():
                if form.expr is None:
                    assert "at two points of the scan" in form.reason
                    continue
                shown += 1
                names = sorted(_tags(form.expr))
                # A bit that a rung writes stands for the value that the reading rung sees.
                # Mostly the bit has only one value in the scan.
                answers = {
                    _is_on(form.expr, dict(zip(names, each, strict=True)))
                    for each in itertools.product(*(seen[each] for each in names))
                }
                assert left[name] in answers, f"seed {seed}, inputs {inputs}: {form}"
    assert shown > 500
