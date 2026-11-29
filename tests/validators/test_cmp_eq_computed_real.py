"""Check CMP_EQ_ON_COMPUTED_REAL for == and != against a REAL that the ladder computes."""

from __future__ import annotations

from pyrung.core import Block, Bool, Int, Program, Real, TagType, copy, math, rung
from pyrung.core.validation.report import check

CODE = "CMP_EQ_ON_COMPUTED_REAL"


def _hits(prog: Program):
    return [f for f in check(prog, select={"CMP"}) if f.code == CODE]


def _prog(build) -> Program:
    en = Bool("En", external=True)
    out = Bool("Out", external=True)
    with Program(strict=False) as prog:
        build(en, out)
    return prog


def test_calc_written_real_eq_is_flagged():
    scaled = Real("Scaled")
    raw = Real("Raw", external=True)

    def build(en, out):
        with rung(en):
            math(raw * 0.1, scaled)
        with rung(scaled == 2.5):
            copy(1, out)

    (hit,) = _hits(_prog(build))
    assert hit.severity == "advisory"
    text = hit.message
    assert text.isascii()
    assert "range" in text and "tolerance" in text


def test_ne_and_reversed_operands_flagged():
    scaled = Real("Scaled")
    raw = Real("Raw", external=True)

    def build(en, out):
        with rung(en):
            math(raw * 0.1, scaled)
        with rung(scaled != 2.5):
            copy(1, out)
        with rung(Real("Target", external=True) == scaled):
            copy(1, out)

    assert len(_hits(_prog(build))) == 2


def test_copy_of_calc_real_flagged():
    scaled = Real("Scaled")
    held = Real("Held")
    raw = Real("Raw", external=True)

    def build(en, out):
        with rung(en):
            math(raw / 3, scaled)
            copy(scaled, held)
        with rung(held == 2.5):
            copy(1, out)

    assert len(_hits(_prog(build))) == 1


def test_inline_computed_real_flagged():
    raw = Real("Raw", external=True)

    def build(en, out):
        with rung((raw * 0.1) == 2.5):
            copy(1, out)

    assert len(_hits(_prog(build))) == 1


def test_unwritten_real_exempt():
    raw = Real("Raw", external=True)
    setpoint = Real("Setpoint")

    def build(en, out):
        with rung(raw == 2.5, setpoint != 1.5):
            copy(1, out)

    assert not _hits(_prog(build))


def test_real_copied_from_constant_or_int_exempt():
    level = Real("Level")
    counts = Int("Counts", external=True)
    held = Real("Held")

    def build(en, out):
        with rung(en):
            copy(2.5, level)
            copy(counts, held)
        with rung(level == 2.5, held == 3.0):
            copy(1, out)

    assert not _hits(_prog(build))


def test_compare_with_zero_exempt():
    scaled = Real("Scaled")
    raw = Real("Raw", external=True)

    def build(en, out):
        with rung(en):
            math(raw * 0.1, scaled)
        with rung(scaled == 0):
            copy(1, out)
        with rung(scaled != 0):
            copy(0, out)

    assert not _hits(_prog(build))


def test_ordered_compares_exempt():
    scaled = Real("Scaled")
    raw = Real("Raw", external=True)

    def build(en, out):
        with rung(en):
            math(raw * 0.1, scaled)
        with rung(scaled >= 2.5, scaled < 9.0):
            copy(1, out)

    assert not _hits(_prog(build))


def test_integer_calc_into_real_exempt():
    total = Real("Total")
    a = Int("A", external=True)

    def build(en, out):
        with rung(en):
            math(a + 1, total)
        with rung(total == 5):
            copy(1, out)

    assert not _hits(_prog(build))


def _mean_prog(comparand, form=lambda mean: mean, *, slots=4, tag_type=TagType.INT):
    """Compare *form* of the mean of *slots* slots, inline and through a Real, with *comparand*."""
    average = Real("Average")
    readings = Block("Reading", tag_type, 1, slots)

    def build(en, out):
        with rung(en):
            math(form(readings.select(1, slots).mean()), average)
        with rung(average == comparand):
            copy(1, out)
        with rung(form(readings.select(1, slots).mean()) == comparand):
            copy(1, out)

    return _prog(build)


def test_mean_of_an_integer_range_against_an_integer_is_exempt():
    assert not _hits(_mean_prog(5))
    assert not _hits(_mean_prog(Int("Setpoint", external=True)))
    assert not _hits(_mean_prog(5, tag_type=TagType.WORD))
    assert not _hits(_mean_prog(1, tag_type=TagType.BOOL))


def test_mean_of_an_integer_range_against_a_value_it_can_reach_is_exempt():
    # The mean of four slots is 2.5 exactly when the slots add up to 10.
    assert not _hits(_mean_prog(2.5))


def test_mean_of_an_integer_range_against_a_value_it_cannot_reach_is_flagged():
    hits = _hits(_mean_prog(3.3333))
    assert len(hits) == 2
    for hit in hits:
        assert "mean of integers" in hit.message
        assert "may never equal 3.3333" in hit.message
        assert "computed REAL" not in hit.message
        assert hit.message.isascii()


def test_mean_of_an_integer_range_against_a_real_setpoint_is_flagged():
    hits = _hits(_mean_prog(Real("Target", external=True)))
    assert len(hits) == 2
    assert all("may never equal Target" in hit.message for hit in hits)


def test_mean_of_a_dint_range_is_flagged_against_an_integer():
    # A 32-bit float holds 20000001 as 20000000, so a CLICK never sees this mean equal it.
    hits = _hits(_mean_prog(20_000_001, slots=2, tag_type=TagType.DINT))
    assert len(hits) == 2
    assert all("mean of integers" in hit.message for hit in hits)
    assert len(_hits(_mean_prog(5, slots=2, tag_type=TagType.DINT))) == 2


def test_mean_of_a_long_range_is_flagged_against_an_integer():
    # A sum of 64000001 over 2000 slots is a mean of 32000.0005, which a 32-bit float
    # rounds to 32000.
    hits = _hits(_mean_prog(32_000, slots=2000))
    assert len(hits) == 2
    assert all("mean of integers" in hit.message for hit in hits)
    assert len(_hits(_mean_prog(65_000, slots=500, tag_type=TagType.WORD))) == 2
    assert len(_hits(_mean_prog(Int("Setpoint", external=True), slots=2000))) == 2


def test_mean_of_a_short_range_stays_exempt_against_an_integer():
    for slots in (2, 3, 4):
        assert not _hits(_mean_prog(5, slots=slots))


def test_a_mean_plus_or_minus_an_integer_is_exempt_against_an_integer():
    offset = Int("Offset", external=True)
    assert not _hits(_mean_prog(6, lambda mean: mean + 1))
    assert not _hits(_mean_prog(4, lambda mean: mean - 1))
    assert not _hits(_mean_prog(4, lambda mean: 9 - mean))
    assert not _hits(_mean_prog(-5, lambda mean: -mean))
    assert not _hits(_mean_prog(5, lambda mean: abs(mean)))
    assert not _hits(_mean_prog(6, lambda mean: mean + offset))


def test_a_mean_times_an_integer_is_exempt_when_the_mean_is_exact():
    # The mean of four slots is a multiple of 1/4, which a float holds exactly.
    assert not _hits(_mean_prog(50, lambda mean: mean * 10))
    assert not _hits(_mean_prog(50, lambda mean: 10 * mean))


def test_a_mean_times_an_integer_is_flagged_when_the_mean_rounds():
    # The mean of three slots can be 5/3, which rounds before the multiply.
    hits = _hits(_mean_prog(5, lambda mean: mean * 3, slots=3))
    assert len(hits) == 2
    assert all("computed REAL" in hit.message for hit in hits)


def test_a_mean_plus_a_fraction_is_flagged():
    hits = _hits(_mean_prog(6, lambda mean: mean + 0.5))
    assert len(hits) == 2
    assert all("computed REAL" in hit.message for hit in hits)


def test_integer_tag_eq_exempt():
    n = Int("N")
    a = Int("A", external=True)

    def build(en, out):
        with rung(en):
            math(a + 1, n)
        with rung(n == 5):
            copy(1, out)

    assert not _hits(_prog(build))


def test_copy_of_float_expression_flagged():
    scaled = Real("Scaled")
    raw = Real("Raw", external=True)

    def build(en, out):
        with rung(en):
            copy(raw * 0.1, scaled)
        with rung(scaled == 2.5):
            copy(1, out)

    assert len(_hits(_prog(build))) == 1


def test_zero_on_left_exempt():
    scaled = Real("Scaled")
    raw = Real("Raw", external=True)

    # Python reflects `0 == tag` to `tag == 0`, so build the compare both ways.
    def build_zero(en, out):
        with rung(en):
            math(raw * 0.1, scaled)
        with rung(0 == scaled):
            copy(1, out)
        with rung(0.0 != scaled):
            copy(0, out)

    assert not _hits(_prog(build_zero))


def test_block_indexed_real_does_not_crash():
    from pyrung.core import Block, TagType

    blk = Block("Blk", TagType.REAL, 1, 10)
    idx = Int("Idx")
    raw = Real("Raw", external=True)

    def build(en, out):
        with rung(en):
            copy(raw, blk[idx])
        with rung(blk[idx] == 2.5):
            copy(1, out)

    assert not _hits(_prog(build))


def test_calc_into_pointer_destination_raises_type_error():
    import pytest

    from pyrung.core import Block, TagType

    blk = Block("Blk", TagType.REAL, 1, 10)
    idx = Int("Idx")
    raw = Real("Raw", external=True)
    for dest in (blk[idx], blk[idx + 1]):
        with pytest.raises(TypeError, match=r"copy\(\) that tag to the pointer"):
            with Program(strict=False):
                with rung(Bool("En", external=True)):
                    math(raw * 0.5, dest)
