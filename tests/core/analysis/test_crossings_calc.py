"""What ``math()`` stores, as a claim about its destination."""

from __future__ import annotations

from pyrung import Dint, Int
from pyrung.core.analysis.crossings.calc import CalcCrossing
from pyrung.core.crossing import (
    UNKNOWN,
    Affine,
    Aggregate,
    CrossingContext,
    StoreTransform,
)
from pyrung.core.instruction.calc import CalcInstruction
from pyrung.core.memory_block import Block
from pyrung.core.tag import TagType

_CALC = CalcCrossing()


def _ctx(*tags) -> CrossingContext:
    return CrossingContext(tags_by_name={t.name: t for t in tags})


# --- forward() — general affine classification --------------------------------


def test_forward_tag_plus_literal() -> None:
    src, dest = Int("Src"), Dint("Dest")
    assert _CALC.forward(CalcInstruction(src + 10, dest), dest.name, _ctx(src, dest)) == Affine(
        source="Src", scale=1, offset=10, storage=StoreTransform("wrap", -(2**31), 2**31 - 1)
    )


def test_forward_literal_plus_tag() -> None:
    src, dest = Int("Src"), Dint("Dest")
    assert _CALC.forward(CalcInstruction(10 + src, dest), dest.name, _ctx(src, dest)) == Affine(
        source="Src", scale=1, offset=10, storage=StoreTransform("wrap", -(2**31), 2**31 - 1)
    )


def test_forward_tag_minus_literal() -> None:
    src, dest = Int("Src"), Dint("Dest")
    assert _CALC.forward(CalcInstruction(src - 5, dest), dest.name, _ctx(src, dest)) == Affine(
        source="Src", scale=1, offset=-5, storage=StoreTransform("wrap", -(2**31), 2**31 - 1)
    )


def test_forward_literal_minus_tag() -> None:
    src, dest = Int("Src"), Dint("Dest")
    assert _CALC.forward(CalcInstruction(100 - src, dest), dest.name, _ctx(src, dest)) == Affine(
        source="Src", scale=-1, offset=100, storage=StoreTransform("wrap", -(2**31), 2**31 - 1)
    )


def test_forward_tag_mul_literal() -> None:
    src, dest = Int("Src"), Dint("Dest")
    assert _CALC.forward(CalcInstruction(src * 3, dest), dest.name, _ctx(src, dest)) == Affine(
        source="Src", scale=3, offset=0, storage=StoreTransform("wrap", -(2**31), 2**31 - 1)
    )


def test_forward_literal_mul_tag() -> None:
    src, dest = Int("Src"), Dint("Dest")
    assert _CALC.forward(CalcInstruction(3 * src, dest), dest.name, _ctx(src, dest)) == Affine(
        source="Src", scale=3, offset=0, storage=StoreTransform("wrap", -(2**31), 2**31 - 1)
    )


def test_forward_unary_plus() -> None:
    src, dest = Int("Src"), Int("Dest")
    assert _CALC.forward(CalcInstruction(+src, dest), dest.name, _ctx(src, dest)) == Affine(
        source="Src", scale=1, offset=0, storage=StoreTransform("wrap", -(2**15), 2**15 - 1)
    )


def test_forward_unary_negate() -> None:
    src, dest = Int("Src"), Dint("Dest")
    assert _CALC.forward(CalcInstruction(-src, dest), dest.name, _ctx(src, dest)) == Affine(
        source="Src", scale=-1, offset=0, storage=StoreTransform("wrap", -(2**31), 2**31 - 1)
    )


def test_forward_multi_tag_returns_unknown() -> None:
    a, b, dest = Int("A"), Int("B"), Int("Dest")
    assert _CALC.forward(CalcInstruction(a + b, dest), dest.name, CrossingContext()) is UNKNOWN


def test_forward_self_referential_still_works() -> None:
    acc = Int("Acc")
    result = _CALC.forward(CalcInstruction(acc + 1, acc), acc.name, _ctx(acc))
    assert isinstance(result, Affine)
    assert result.storage == StoreTransform("wrap", -(2**15), 2**15 - 1)


def test_forward_sum_returns_aggregate() -> None:
    blk = Block("DS", TagType.INT, 1, 5)
    dest = Dint("Total")
    result = _CALC.forward(
        CalcInstruction(blk.select(1, 3).sum(), dest),
        dest.name,
        CrossingContext(),
    )
    assert isinstance(result, Aggregate)
    assert result.operation == "sum"
    assert result.tags == ("DS1", "DS2", "DS3")
    assert result.storage == StoreTransform("wrap", -(2**31), 2**31 - 1)


# --- range aggregates (max / min / median / mean) -----------------------------


def test_forward_range_aggregate_carries_its_kind() -> None:
    """A non-sum aggregate never forwards as a sum."""
    blk = Block("DS", TagType.INT, 1, 5)
    dest = Int("Out")
    for kind in ("max", "min", "median", "mean"):
        instr = CalcInstruction(getattr(blk.select(1, 3), kind)(), dest)
        claim = _CALC.forward(instr, dest.name, _ctx(dest))
        assert isinstance(claim, Aggregate)
        assert claim.operation == kind
        assert claim.tags == ("DS1", "DS2", "DS3")


def test_evaluate_forward_range_aggregate_matches_runtime() -> None:
    from pyrung.core.crossing import evaluate_forward

    blk = Block("DS", TagType.INT, 1, 5)
    dest = Int("Out")
    values = {"DS1": 3, "DS2": -7, "DS3": 10, "DS4": 4}
    expected = {"max": 10, "min": -7, "median": 3, "mean": 2}
    for kind, want in expected.items():
        claim = _CALC.forward(
            CalcInstruction(getattr(blk.select(1, 4), kind)(), dest), dest.name, _ctx(dest)
        )
        assert evaluate_forward(claim, values) == want
    missing = _CALC.forward(CalcInstruction(blk.select(1, 5).max(), dest), dest.name, _ctx(dest))
    assert evaluate_forward(missing, values) is UNKNOWN
