"""Test the values that a program can store in a tag, which ``check()`` reads."""

from __future__ import annotations

from typing import Any

import pytest

from pyrung.core import (
    PLC,
    Bool,
    Dint,
    Int,
    Program,
    Real,
    TagType,
    Word,
    copy,
    math,
    out,
    rung,
)
from pyrung.core.analysis.pdg import build_program_graph
from pyrung.core.analysis.produced_domains import _declared_domain, produced_value_domains
from pyrung.core.expression import LiteralExpr


def test_literal_domain_counts_a_write_past_the_block_cap():
    """Count ``copy(Val, DS[WPtr])`` as a write that can land on DS7.

    DS7's writes are then not all literals.
    """
    from pyrung.core import Block, TagType

    go, put = Bool("Go", external=True), Bool("Put", external=True)
    sel = Int("Sel", external=True, choices={0: "a", 1: "b"})
    val = Int("Val", external=True, choices={0: "zero", 9: "nine"})
    wptr = Int("WPtr")
    ds = Block("DS", TagType.INT, 1, 4500)

    with Program(strict=False) as logic:
        with rung(go):
            copy(1, ds[7])
        with rung():
            math(sel + 6, wptr)
        with rung(put):
            copy(val, ds[wptr])

    graph = build_program_graph(logic)
    assert "DS7" not in produced_value_domains(logic, graph)


# ===================================================================
# The values a Math formula can store
# ===================================================================


def _picked(go_a: Bool, go_b: Bool, tag: Int | Word, a: int, b: int, c: int) -> None:
    """Write *a* into *tag* when *go_a* is on, *b* when only *go_b* is on, and *c* otherwise."""
    with rung(go_a):
        copy(a, tag)
    with rung(~go_a, go_b):
        copy(b, tag)
    with rung(~go_a, ~go_b):
        copy(c, tag)


def _decimal_xor() -> Program:
    go_a, go_b = Bool("GoA", external=True), Bool("GoB", external=True)
    a, d3 = Int("A"), Int("D3")
    with Program(strict=False) as logic:
        _picked(go_a, go_b, a, 2, 4, 5)
        with rung():
            math(a ^ 1, d3)
        with rung(d3 == 5):
            out(Bool("Seen"))
    return logic


def _hex_or_of_a_difference() -> Program:
    go_a, go_b = Bool("GoA", external=True), Bool("GoB", external=True)
    d1, d2, d3 = Word("D1"), Word("D2"), Word("D3")
    with Program(strict=False) as logic:
        with rung(go_a):
            copy(65000, d1)
        with rung(~go_a):
            copy(0, d1)
        with rung(go_b):
            copy(2, d2)
        with rung(~go_b):
            copy(0, d2)
        with rung():
            math((d1 - d2) | 0, d3)
        with rung(d3 == 64998):
            out(Bool("Seen"))
    return logic


def _decimal_and_of_a_negative() -> Program:
    go_a, go_b = Bool("GoA", external=True), Bool("GoB", external=True)
    a, d3 = Int("A"), Int("D3")
    with Program(strict=False) as logic:
        _picked(go_a, go_b, a, -3, 1, 2)
        with rung():
            math(a & 6, d3)
    return logic


def _shift_of_a_negative() -> Program:
    go_a, go_b = Bool("GoA", external=True), Bool("GoB", external=True)
    a, n, d3 = Int("A"), Int("N"), Int("D3")
    with Program(strict=False) as logic:
        _picked(go_a, go_b, a, -7, 7, 0)
        _picked(go_b, go_a, n, 2, 0, 1)
        with rung():
            math((a << n) + (a >> n), d3)
    return logic


def _wide_shift() -> Program:
    go_a, go_b = Bool("GoA", external=True), Bool("GoB", external=True)
    n, d3 = Int("N"), Int("D3")
    with Program(strict=False) as logic:
        _picked(go_a, go_b, n, 2000, 3, 0)
        with rung():
            math(1 << n, d3)
    return logic


def _wide_power() -> Program:
    go_a, go_b = Bool("GoA", external=True), Bool("GoB", external=True)
    n, d3 = Int("N"), Int("D3")
    with Program(strict=False) as logic:
        _picked(go_a, go_b, n, 2000, 3, 0)
        with rung():
            math(2**n, d3)
    return logic


def _power_of_a_negative() -> Program:
    go_a, go_b = Bool("GoA", external=True), Bool("GoB", external=True)
    a, d3 = Int("A"), Int("D3")
    with Program(strict=False) as logic:
        _picked(go_a, go_b, a, -2, 1, 2)
        with rung():
            math(a**2, d3)
    return logic


def _odd_power_of_a_negative() -> Program:
    go_a, go_b = Bool("GoA", external=True), Bool("GoB", external=True)
    a, d3 = Int("A"), Int("D3")
    with Program(strict=False) as logic:
        _picked(go_a, go_b, a, -2, 1, 2)
        with rung():
            math(a**3, d3)
    return logic


def _power_past_2_53() -> Program:
    go_a, go_b = Bool("GoA", external=True), Bool("GoB", external=True)
    n, d3 = Int("N"), Dint("D3")
    with Program(strict=False) as logic:
        _picked(go_a, go_b, n, 1, 2, 3)
        with rung():
            math(LiteralExpr(10) ** LiteralExpr(23), d3)
    return logic


def _floor_division_by_a_span_through_zero() -> Program:
    go_a, go_b = Bool("GoA", external=True), Bool("GoB", external=True)
    d, d3 = Int("D"), Int("D3")
    with Program(strict=False) as logic:
        _picked(go_a, go_b, d, -10, 1, 10)
        with rung():
            math(10 // d, d3)
    return logic


_STORED_VALUE_PROGRAMS = {
    "decimal_xor": _decimal_xor,
    "hex_or_of_a_difference": _hex_or_of_a_difference,
    "decimal_and_of_a_negative": _decimal_and_of_a_negative,
    "shift_of_a_negative": _shift_of_a_negative,
    "wide_shift": _wide_shift,
    "wide_power": _wide_power,
    "power_of_a_negative": _power_of_a_negative,
    "odd_power_of_a_negative": _odd_power_of_a_negative,
    "power_past_2_53": _power_past_2_53,
    "floor_division_by_a_span_through_zero": _floor_division_by_a_span_through_zero,
}


@pytest.mark.parametrize("build", _STORED_VALUE_PROGRAMS.values(), ids=_STORED_VALUE_PROGRAMS)
def test_each_math_domain_holds_every_value_a_scan_stores(build):
    """Step each pair of inputs and check that the domain of D3 holds what the scan stored."""

    logic = build()
    graph = build_program_graph(logic)
    domains = produced_value_domains(logic, graph)
    for go_a in (False, True):
        for go_b in (False, True):
            plc = PLC(logic)
            plc.patch({"GoA": go_a, "GoB": go_b})
            plc.step()
            stored = plc.current_state.tags["D3"]
            if "D3" in domains:
                assert stored in domains["D3"], (go_a, go_b, stored, domains["D3"])


def test_a_power_past_2_53_has_the_low_bits_of_the_nearest_double():
    """List -167772160 for ``10 ^ 23`` into a Dint, and check that a scan stores it.

    The nearest double to 10 ** 23 has those low 32 bits.
    """

    logic = _power_past_2_53()
    domains = produced_value_domains(logic, build_program_graph(logic))
    assert -167772160 in domains["D3"]
    plc = PLC(logic)
    plc.step()
    assert plc.current_state.tags["D3"] == -167772160


def _one_value(tag_type: type, name: str, value: int) -> Any:
    return tag_type(name, choices={value: "a"}, default=value, external=True)


def _mean_of_ints(tag_type: TagType = TagType.DINT, value: int = 10) -> Any:
    from pyrung.core import Block

    block = Block("B", tag_type, 1, 2)
    for addr in (1, 2):
        block.slot(addr, default=value, choices={value: "a"}, external=True)
    return block.select(1, 2).mean()


_SINGLE_VALUE_POWERS = {
    "dint_10_to_23": (lambda: _one_value(Dint, "A", 10) ** 23, Dint),
    "real_10_to_23": (lambda: _one_value(Real, "R", 10) ** 23, Dint),
    "mean_of_10s_to_23": (lambda: _mean_of_ints() ** 23, Dint),
    "int_minus_1779_to_5": (lambda: _one_value(Int, "A", -1779) ** 5, Dint),
    "int_minus_1972_to_6_into_int": (lambda: _one_value(Int, "A", -1972) ** 6, Int),
}


@pytest.mark.parametrize("make, dest_type", _SINGLE_VALUE_POWERS.values(), ids=_SINGLE_VALUE_POWERS)
def test_a_power_of_single_values_holds_what_a_scan_stores(make, dest_type):
    """List what a scan stores for a power past 2 ** 53 of one base and one exponent.

    A scan rounds the exact power when both operands are ints.  It calls ``pow()`` when
    either is a float, as a Real or a ``mean()`` is, even when the value is 10.  On Windows
    ``pow()`` can be one double away from the exact power.  So the domain lists one or
    two values.
    """

    with Program(strict=False) as logic:
        power = make()
        with rung():
            math(power, dest_type("D3"))
    graph = build_program_graph(logic)
    plc = PLC(logic)
    plc.step()
    stored = plc.current_state.tags["D3"]
    produced = produced_value_domains(logic, graph)
    # A mean() has no domain, and no domain leaves nothing out.
    assert stored in produced.get("D3", (stored,))
    # The tag also holds its default, 0, until the first scan.
    assert len(set(produced.get("D3", ())) - {0}) <= 2


_BIG = 2**20 + 1

#: Formulas with an int step past 2 ** 53, and the value a scan stores for each.  The
#: value is None where the scan calls ``pow()``, whose last bit depends on the platform.
_STEPS_PAST_2_53 = {
    "dint_product_of_three": (
        lambda: (
            _one_value(Dint, "A", _BIG) * _one_value(Dint, "B", _BIG) * _one_value(Dint, "C", _BIG)
        ),
        Dint,
        3145728,
    ),
    "dint_product_with_a_constant": (
        lambda: (
            LiteralExpr(2**31 - 1) * _one_value(Dint, "A", 2**31 - 1) * _one_value(Dint, "B", 3)
        ),
        Dint,
        0,
    ),
}


@pytest.mark.parametrize(
    "make, dest_type, expected", _STEPS_PAST_2_53.values(), ids=_STEPS_PAST_2_53
)
def test_a_step_past_2_53_holds_the_rounded_value_a_scan_stores(make, dest_type, expected):
    """Check that the domain of D3 lists what a scan stores for a step past 2 ** 53.

    A Math rounds each int step past 2 ** 53 to the nearest double.  The exact step
    has other low bits, so a domain built from it leaves out the stored value.  A
    ``mean()`` returns a float, so a hex Math calls ``pow()`` on it.  On Windows
    ``pow()`` can be one double away from the rounded exact power.
    """
    from pyrung.core.compiled_plc import CompiledPLC

    with Program(strict=False) as logic:
        formula = make()
        with rung():
            math(formula, dest_type("D3"))
    graph = build_program_graph(logic)
    stored = set()
    for runner in (PLC(logic), CompiledPLC(logic)):
        runner.step()
        stored.add(runner.current_state.tags["D3"])
    assert len(stored) == 1
    if expected is not None:
        assert stored == {expected}
    produced = produced_value_domains(logic, graph)
    if expected is None:
        # The validators list no domain for a mean(), and no domain leaves nothing out.
        assert stored <= set(produced.get("D3", stored))
    else:
        assert stored <= set(produced["D3"])


def test_check_keeps_a_comparison_with_a_value_an_xor_stores():
    """``math(A ^ 1, D3)`` with A = 4 stores 5, so ``D3 == 5`` is not always false.

    The corners of A in 2..5 give 3 and 4, and 5 lies past them.
    """
    logic = _decimal_xor()
    assert not logic.check(select={"CMP_ALWAYS_FALSE"})
    plc = PLC(logic)
    plc.patch({"GoA": False, "GoB": True})
    plc.step()
    assert plc.current_state.tags["D3"] == 5


def test_check_keeps_a_comparison_with_a_value_a_hex_or_stores():
    """A hex OR keeps 16 bits, so ``(65000 - 2) | 0`` stores 64998.

    The difference also reaches -2, whose 16 bits are 65534.  A bound taken from the
    corners was 65000..65534, and that left out 64998.
    """
    logic = _hex_or_of_a_difference()
    assert not logic.check(select={"CMP_ALWAYS_FALSE"})
    plc = PLC(logic)
    plc.patch({"GoA": True, "GoB": True})
    plc.step()
    assert plc.current_state.tags["D3"] == 64998


def test_a_hex_or_of_values_that_fit_keeps_a_small_domain():
    """List 0..3 for a hex ``A | B`` with A and B in 0..3.

    The hex Math cuts the OR to 16 bits, and that cut keeps every value that fits.
    """

    go_a, go_b = Bool("GoA", external=True), Bool("GoB", external=True)
    a, b, d3 = Word("A"), Word("B"), Word("D3")
    with Program(strict=False) as logic:
        _picked(go_a, go_b, a, 1, 3, 0)
        _picked(go_b, go_a, b, 2, 0, 1)
        with rung():
            math(a | b, d3)

    domains = produced_value_domains(logic, build_program_graph(logic))
    assert domains["D3"] == (0, 1, 2, 3)


def test_a_whole_power_of_a_negative_keeps_a_domain():
    """List -8..8 for ``A ** 3`` and 0..4 for ``A ** 2``, with A in -2..2."""

    for build, values in (
        (_odd_power_of_a_negative, range(-8, 9)),
        (_power_of_a_negative, range(5)),
    ):
        logic = build()
        domains = produced_value_domains(logic, build_program_graph(logic))
        assert domains["D3"] == tuple(values)


def test_to_ascii_target_domain_covers_every_byte():
    """A TXT is a whole byte.  copy(chr(200), DS, to_ascii) writes 200, so the
    inferred domain of the target must reach 255 and not stop at 127."""
    from pyrung.core import Block, Int, TagType
    from pyrung.core.analysis.produced_domains import _domain_from_copy_convert
    from pyrung.core.copy_converters import to_ascii
    from pyrung.core.instruction import CopyInstruction

    CH = Block("CH", TagType.CHAR, 1, 2)
    domain = _domain_from_copy_convert(CopyInstruction(CH[1], Int("Code"), convert=to_ascii))
    assert domain == tuple(range(256))


def test_a_declared_domain_on_a_real_keeps_the_form_of_its_choices() -> None:
    temp = Real("FormTemp", choices={-1: "open", 5: "fine"})
    assert repr(_declared_domain(temp)) == "(-1, 5)"
