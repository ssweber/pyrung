"""Shared structural semantics for crossing reverse results."""

from __future__ import annotations

from pyrung.core.analysis.reverse_semantics import (
    ReverseShape,
    normalize_reverse_result,
)
from pyrung.core.crossing import REVERSE_FALLTHROUGH, Eq, ReverseResult


def test_normalizer_distinguishes_fallthrough_contradiction_and_trivial() -> None:
    assert normalize_reverse_result(REVERSE_FALLTHROUGH).shape is ReverseShape.FALLTHROUGH
    assert normalize_reverse_result(ReverseResult()).shape is ReverseShape.CONTRADICTION
    assert (
        normalize_reverse_result(
            ReverseResult(branches=((Eq("Impossible", frozenset()),),), exact=True)
        ).shape
        is ReverseShape.CONTRADICTION
    )
    trivial = normalize_reverse_result(
        ReverseResult(
            branches=((Eq("Source", frozenset({1})),), ()),
            exact=True,
        )
    )
    assert trivial.shape is ReverseShape.TRIVIAL
    assert trivial.branches == ((),)


def test_normalizer_prunes_dead_branches_without_flattening_dnf() -> None:
    left = (Eq("LeftA", frozenset({1})), Eq("LeftB", frozenset({2})))
    right = (Eq("Right", frozenset({3})),)
    result = normalize_reverse_result(
        ReverseResult(
            branches=(
                (Eq("Dead", frozenset()),),
                left,
                right,
            ),
            exact=True,
        )
    )

    assert result.shape is ReverseShape.CONSTRAINED
    assert result.branches == (left, right)
