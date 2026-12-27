"""check() on a Real that may hold NaN."""

from __future__ import annotations

from pyrung.core import Bool, Program, Real, copy, math, out, rung


def test_check_makes_no_claim_on_a_nan_compared_with_itself() -> None:
    """A NaN is not equal to itself, so check() must not call ``x == x`` always true."""
    go = Bool("Go", external=True)
    big, result, nan = Real("Big"), Real("Result"), Real("MaybeNan")
    with Program(strict=False) as prog:
        with rung(go):
            copy(3.0e38, big)
        with rung(Bool("Scale", external=True)):
            math(big * 10, result)
            math(result - result, nan)
        with rung(nan == nan):
            out(Bool("IsANumber"))
        with rung(nan != nan):
            out(Bool("IsNan"))
    assert not prog.check(select={"CMP_ALWAYS_FALSE", "CMP_ALWAYS_TRUE"})
