"""Tests for Click portability validation (Stage 2)."""

from __future__ import annotations

import dataclasses

import pytest
from laddercodec import Code

from pyrung.click import ClickBlocks, TagMap

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()
from pyrung.click.validation import (
    CLK_COPY_RANGE_NOT_CONSECUTIVE,
    CLK_EXPR_ONLY_IN_MATH,
    CLK_FUNCTION_CALL_NOT_PORTABLE,
    CLK_IMMEDIATE_CONTEXT_NOT_ALLOWED,
    CLK_IMMEDIATE_EDGE_CONTACT_NOT_ALLOWED,
    CLK_INDIRECT_BLOCK_RANGE_NOT_ALLOWED,
    CLK_INT_TRUTHINESS_EXPLICIT_COMPARE_REQUIRED,
    CLK_MATH_FLOOR_DIV,
    CLK_MATH_RANGE_MIXED_BANKS,
    CLK_MATH_RANGE_NOT_CONTIGUOUS,
    CLK_PTR_CONTEXT_ONLY_COPY,
    CLK_PTR_DS_UNVERIFIED,
    CLK_PTR_EXPR_NOT_ALLOWED,
    CLK_PTR_POINTER_MUST_BE_DS,
    CLK_TILDE_BOOL_CONTACT_ONLY,
    ClickFinding,
    ClickValidationReport,
    validate_click_program,
)
from pyrung.core import (
    Block,
    Bool,
    Int,
    Or,
    Tag,
    TagType,
    Timer,
    branch,
    forloop,
    immediate,
    randint,
    to_value,
)
from pyrung.core.expression import lro, lsh, rro, rsh
from pyrung.core.program import (
    Program,
    copy,
    math,
    on_delay,
    out,
    reset,
    rise,
    run_enabled_function,
    run_function,
    rung,
)
from pyrung.core.validation.display import FindingDisplay, Frame

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _build_program(fn):
    """Build a Program from a function using strict=False for test flexibility."""
    prog = Program(strict=False)
    with prog:
        fn()
    return prog


def _finding_codes(report: ClickValidationReport) -> list[str]:
    """Collect all finding codes across all severity buckets."""
    codes = []
    for f in report.errors:
        codes.append(f.code)
    for f in report.warnings:
        codes.append(f.code)
    for f in report.hints:
        codes.append(f.code)
    return codes


# ---------------------------------------------------------------------------
# Test 1: Allowed case â€” copy(DD[Pointer], Dest) with DS pointer
# ---------------------------------------------------------------------------


class TestAllowedCopyWithDSPointer:
    def test_no_findings(self):
        Pointer = Tag("Pointer", TagType.INT)
        Dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                copy(dd[Pointer], Dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [Pointer.map_to(ds[100]), Dest.map_to(dd[1])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        # The IndirectRef in copy source is allowed, and pointer is DS
        relevant = [
            c
            for c in _finding_codes(report)
            if c
            in {
                CLK_PTR_CONTEXT_ONLY_COPY,
                CLK_PTR_POINTER_MUST_BE_DS,
                Code.POINTER_NOT_DS,
                Code.POINTER_OUTSIDE_COPY,
                CLK_PTR_EXPR_NOT_ALLOWED,
                CLK_EXPR_ONLY_IN_MATH,
                CLK_INDIRECT_BLOCK_RANGE_NOT_ALLOWED,
                CLK_PTR_DS_UNVERIFIED,
            }
        ]
        assert relevant == []

    def test_named_ds_block_slot_needs_no_explicit_tag_map_entry(self):
        blocks = ClickBlocks()
        blocks.ds.slot(121, name="Pointer")

        def logic():
            with rung():
                copy(blocks.dd[blocks.ds[121]], blocks.dd[1])

        prog = _build_program(logic)
        report = validate_click_program(prog, TagMap(include_system=False), mode="strict")
        codes = _finding_codes(report)

        assert CLK_PTR_DS_UNVERIFIED not in codes
        assert CLK_PTR_POINTER_MUST_BE_DS not in codes
        assert Code.POINTER_NOT_DS not in codes


# ---------------------------------------------------------------------------
# Test 2: Non-DS pointer
# ---------------------------------------------------------------------------


class TestNonDSPointer:
    def test_warn_mode_gives_hint(self):
        Pointer = Tag("Pointer", TagType.DINT)
        Dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                copy(dd[Pointer], Dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [Pointer.map_to(dd[50]), Dest.map_to(dd[1])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == Code.POINTER_NOT_DS for f in report.hints)
        assert not report.errors

    def test_named_dd_block_slot_is_rejected_without_tag_map_entry(self):
        blocks = ClickBlocks()
        blocks.dd.slot(50, name="Pointer")

        def logic():
            with rung():
                copy(blocks.dd[blocks.dd[50]], blocks.dd[1])

        prog = _build_program(logic)
        report = validate_click_program(prog, TagMap(include_system=False), mode="strict")
        codes = _finding_codes(report)

        assert Code.POINTER_NOT_DS in codes
        assert CLK_PTR_DS_UNVERIFIED not in codes

    def test_strict_mode_gives_error(self):
        Pointer = Tag("Pointer", TagType.DINT)
        Dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                copy(dd[Pointer], Dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [Pointer.map_to(dd[50]), Dest.map_to(dd[1])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == Code.POINTER_NOT_DS for f in report.errors)
        assert not report.hints


# ---------------------------------------------------------------------------
# Test 3: Pointer in condition
# ---------------------------------------------------------------------------


class TestPointerInCondition:
    def test_pointer_in_condition_violation(self):
        Pointer = Tag("Pointer", TagType.INT)

        def logic():
            with rung(dd[Pointer] > 5):
                out(Bool("Light"))

        prog = _build_program(logic)
        tag_map = TagMap(
            [Pointer.map_to(ds[100])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == "pointer-outside-copy" for f in report.hints)


# ---------------------------------------------------------------------------
# Test 4: Pointer expression index (IndirectExprRef)
# ---------------------------------------------------------------------------


class TestPointerExpressionIndex:
    def test_expr_ref_violation(self):
        idx = Tag("idx", TagType.INT)
        Dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                copy(dd[idx + 1], Dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [idx.map_to(ds[100]), Dest.map_to(dd[1])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == CLK_PTR_EXPR_NOT_ALLOWED for f in report.hints)


# ---------------------------------------------------------------------------
# Test 5: Inline expression in condition
# ---------------------------------------------------------------------------


class TestExpressionInCondition:
    def test_expr_in_condition_violation(self):
        A = Tag("A", TagType.INT)
        B = Tag("B", TagType.INT)

        def logic():
            with rung((A + B) > 10):
                out(Bool("Light"))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == CLK_EXPR_ONLY_IN_MATH for f in report.hints)


class TestIntTruthinessInCondition:
    def test_warn_mode_gives_hint(self):
        Step = Tag("Step", TagType.INT)
        Light = Bool("Light")

        def logic():
            with rung(Step):
                out(Light)

        prog = _build_program(logic)
        # An unmapped tag would be an error of its own.
        tag_map = TagMap([Step.map_to(ds[1]), Light.map_to(c[1])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == CLK_INT_TRUTHINESS_EXPLICIT_COMPARE_REQUIRED for f in report.hints)
        assert not report.errors

    def test_strict_mode_gives_error(self):
        Step = Tag("Step", TagType.INT)

        def logic():
            with rung(Step):
                out(Bool("Light"))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == CLK_INT_TRUTHINESS_EXPLICIT_COMPARE_REQUIRED for f in report.errors)
        assert not report.hints

    def test_dint_truthiness_gives_hint(self):
        Count = Tag("Count", TagType.DINT)
        Light = Bool("Light")

        def logic():
            with rung(Count):
                out(Light)

        prog = _build_program(logic)
        tag_map = TagMap([Count.map_to(dd[1]), Light.map_to(c[1])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == CLK_INT_TRUTHINESS_EXPLICIT_COMPARE_REQUIRED for f in report.hints)
        assert not report.errors

    def test_explicit_compare_has_no_truthiness_finding(self):
        Step = Tag("Step", TagType.INT)

        def logic():
            with rung(Step != 0):
                out(Bool("Light"))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(
            f.code == CLK_INT_TRUTHINESS_EXPLICIT_COMPARE_REQUIRED
            for f in (*report.errors, *report.warnings, *report.hints)
        )

    def test_grouped_any_of_emits_truthiness_finding(self):
        Step = Tag("Step", TagType.INT)
        Start = Bool("Start")

        def logic():
            from pyrung.core import Or

            with rung(Or(Step, Start)):
                out(Bool("Light"))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == CLK_INT_TRUTHINESS_EXPLICIT_COMPARE_REQUIRED for f in report.hints)


# ---------------------------------------------------------------------------
# Test 6: Inline expression in copy
# ---------------------------------------------------------------------------


class TestExpressionInCopy:
    def test_expr_in_copy_violation(self):
        A = Tag("A", TagType.INT)
        Dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                copy(A * 2, Dest)

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == CLK_EXPR_ONLY_IN_MATH for f in report.hints)


# ---------------------------------------------------------------------------
# Test 7: Expression in math() â€” no violation
# ---------------------------------------------------------------------------


class TestExpressionInMath:
    def test_no_expr_violation(self):
        A = Tag("A", TagType.INT)
        Dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(A * 2, Dest)

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        expr_findings = [
            f
            for f in (*report.errors, *report.warnings, *report.hints)
            if f.code == CLK_EXPR_ONLY_IN_MATH
        ]
        assert expr_findings == []


class TestCalcModeMixedValidation:
    def test_warn_mode_gives_error_for_mixed_family_calc(self):
        a = Tag("A", TagType.INT)
        h = Tag("H", TagType.WORD)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(a + h, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), h.map_to(dh[1]), dest.map_to(ds[2])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == Code.MATH_OPERAND_BANK for f in report.errors)

    def test_strict_mode_gives_error_for_mixed_family_calc(self):
        a = Tag("A", TagType.INT)
        h = Tag("H", TagType.WORD)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(a + h, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), h.map_to(dh[1]), dest.map_to(ds[2])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == Code.MATH_OPERAND_BANK for f in report.errors)

    def test_decimal_family_calc_has_no_mixed_mode_finding(self):
        a = Tag("A", TagType.INT)
        b = Tag("B", TagType.DINT)
        dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                math(a + b, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), b.map_to(dd[1]), dest.map_to(dd[2])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(
            f.code == Code.MATH_OPERAND_BANK
            for f in (*report.errors, *report.warnings, *report.hints)
        )

    def test_hex_family_calc_has_no_mixed_mode_finding(self):
        h1 = Tag("H1", TagType.WORD)
        h2 = Tag("H2", TagType.WORD)
        dest = Tag("Dest", TagType.WORD)

        def logic():
            with rung():
                math(h1 | h2, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [h1.map_to(dh[1]), h2.map_to(dh[2]), dest.map_to(dh[3])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(
            f.code == Code.MATH_OPERAND_BANK
            for f in (*report.errors, *report.warnings, *report.hints)
        )


class TestFloorDivisionPortability:
    def test_warn_mode_gives_error_for_floor_div_in_calc(self):
        a = Tag("A", TagType.INT)
        b = Tag("B", TagType.INT)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(a // b, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), b.map_to(ds[2]), dest.map_to(ds[3])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == CLK_MATH_FLOOR_DIV for f in report.errors)

    def test_strict_mode_gives_error_for_floor_div_in_calc(self):
        a = Tag("A", TagType.INT)
        b = Tag("B", TagType.INT)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(a // b, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), b.map_to(ds[2]), dest.map_to(ds[3])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == CLK_MATH_FLOOR_DIV for f in report.errors)

    def test_regular_division_has_no_floor_div_finding(self):
        a = Tag("A", TagType.INT)
        b = Tag("B", TagType.INT)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(a / b, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), b.map_to(ds[2]), dest.map_to(ds[3])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(
            f.code == CLK_MATH_FLOOR_DIV for f in (*report.errors, *report.warnings, *report.hints)
        )


class TestCalcFuncModeMismatch:
    def test_lsh_in_decimal_mode_gives_finding(self):
        """LSH is hex-only; using it with INT tags (decimal) is a mismatch."""
        a = Tag("A", TagType.INT)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(a << 3, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), dest.map_to(ds[2])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == Code.MATH_FUNCTION_MODE for f in report.errors)

    def test_sqrt_in_hex_mode_is_refused_at_build(self):
        """SQRT is decimal-only, so pyrung refuses it into a WORD tag when it builds."""
        from pyrung.core.expression import sqrt

        h = Tag("H", TagType.WORD)
        dest = Tag("Dest", TagType.WORD)

        def logic():
            with rung():
                math(sqrt(h), dest)

        with pytest.raises(TypeError, match="A Math into a Word computes only whole numbers"):
            _build_program(logic)

    def test_and_in_hex_mode_no_finding(self):
        """AND in hex mode is valid."""
        h1 = Tag("H1", TagType.WORD)
        h2 = Tag("H2", TagType.WORD)
        dest = Tag("Dest", TagType.WORD)

        def logic():
            with rung():
                math(h1 & h2, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [h1.map_to(dh[1]), h2.map_to(dh[2]), dest.map_to(dh[3])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(
            f.code == Code.MATH_FUNCTION_MODE
            for f in (*report.errors, *report.warnings, *report.hints)
        )

    def test_power_in_decimal_mode_no_finding(self):
        """Power (^) in decimal mode is valid."""
        a = Tag("A", TagType.INT)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(a**2, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), dest.map_to(ds[2])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(
            f.code == Code.MATH_FUNCTION_MODE
            for f in (*report.errors, *report.warnings, *report.hints)
        )

    def test_strict_mode_gives_error(self):
        """Strict mode escalates mismatch to error."""
        a = Tag("A", TagType.INT)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(a << 3, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), dest.map_to(ds[2])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == Code.MATH_FUNCTION_MODE for f in report.errors)


class TestCalcNestingDepth:
    def _deeply_nested_expr(self, tag, levels):
        """Build a left-nested binary expression tree with *levels* paren levels.

        Each additional binary-inside-binary adds one paren level in the Click
        formula:  (((...) + tag) + tag) + tag
        """
        expr = tag + tag  # depth 0 binary — no parens yet
        for _ in range(levels):
            # wrapping a binary child inside another binary adds one ( )
            expr = expr + tag
        return expr

    def test_depth_8_is_accepted(self):
        a = Tag("A", TagType.INT)
        dest = Tag("Dest", TagType.INT)

        # _deeply_nested_expr(tag, N) builds N levels of parens.  N = 0 is tag + tag, with no
        # parens, and N = 1 is (tag + tag) + tag.  So levels=8 is exactly 8 levels.
        expr_8 = self._deeply_nested_expr(a, 8)

        def logic():
            with rung():
                math(expr_8, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), dest.map_to(ds[2])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(
            f.code == Code.MATH_NESTING_DEPTH
            for f in (*report.errors, *report.warnings, *report.hints)
        )

    def test_depth_9_gives_finding(self):
        a = Tag("A", TagType.INT)
        dest = Tag("Dest", TagType.INT)

        expr = self._deeply_nested_expr(a, 9)

        def logic():
            with rung():
                math(expr, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), dest.map_to(ds[2])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == Code.MATH_NESTING_DEPTH for f in report.errors)

    def test_strict_mode_gives_error(self):
        a = Tag("A", TagType.INT)
        dest = Tag("Dest", TagType.INT)

        expr = self._deeply_nested_expr(a, 9)

        def logic():
            with rung():
                math(expr, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), dest.map_to(ds[2])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == Code.MATH_NESTING_DEPTH for f in report.errors)

    def test_function_calls_count_as_paren_level(self):
        """SQRT(…) adds one paren level; deeply nested args can exceed the limit."""
        from pyrung.core.expression import sqrt

        a = Tag("A", TagType.REAL)
        dest = Tag("Dest", TagType.REAL)

        # 8 levels of binary nesting + sqrt wrapping = 9 total
        inner = self._deeply_nested_expr(a, 8)
        expr = sqrt(inner)

        def logic():
            with rung():
                math(expr, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(df[1]), dest.map_to(df[2])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == Code.MATH_NESTING_DEPTH for f in report.errors)

    def test_flat_expression_no_finding(self):
        """Simple a + b has depth 0 — well within limits."""
        a = Tag("A", TagType.INT)
        b = Tag("B", TagType.INT)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(a + b, dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [a.map_to(ds[1]), b.map_to(ds[2]), dest.map_to(ds[3])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(
            f.code == Code.MATH_NESTING_DEPTH
            for f in (*report.errors, *report.warnings, *report.hints)
        )


def _all_findings(report: ClickValidationReport):
    return (*report.errors, *report.warnings, *report.hints)


class TestAbsMode:
    def test_abs_in_hex_mode_gives_finding(self):
        """ABS is decimal-only in CLICK; abs() is a UnaryExpr, not a MathFuncExpr."""
        h = Tag("H", TagType.WORD)
        dest = Tag("Dest", TagType.WORD)

        def logic():
            with rung():
                math(abs(h), dest)

        prog = _build_program(logic)
        tag_map = TagMap([h.map_to(dh[1]), dest.map_to(dh[2])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == Code.MATH_FUNCTION_MODE and "ABS" in f.message for f in report.errors)

    def test_abs_in_decimal_mode_no_finding(self):
        a = Tag("A", TagType.INT)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(abs(a), dest)

        prog = _build_program(logic)
        tag_map = TagMap([a.map_to(ds[1]), dest.map_to(ds[2])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(f.code == Code.MATH_FUNCTION_MODE for f in _all_findings(report))


class TestRangeAggregateModes:
    def test_aggregates_allowed_in_hex_mode(self):
        """MAX/MIN/MDN/AVG are on CLICK's hex formula pad too."""
        H = Block("H", TagType.WORD, 1, 4)
        dest = Tag("Dest", TagType.WORD)

        def logic():
            with rung():
                math(H.select(1, 4).max() + H.select(1, 4).median(), dest)

        prog = _build_program(logic)
        tag_map = TagMap([H.map_to(dh.select(1, 4)), dest.map_to(dh[10])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(f.code.startswith("CLK_MATH") for f in _all_findings(report))

    def test_aggregate_counts_as_paren_level(self):
        """An aggregate's FUNC ( a : b ) adds one paren level, like SQRT(x)."""
        V = Block("V", TagType.INT, 1, 4)
        dest = Tag("Dest", TagType.INT)

        expr = V.select(1, 4).max()
        for _ in range(8):
            expr = (expr + 1) * 2

        def logic():
            with rung():
                math(expr, dest)

        prog = _build_program(logic)
        tag_map = TagMap([V.map_to(ds.select(1, 4)), dest.map_to(ds[10])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == Code.MATH_NESTING_DEPTH for f in report.errors)


class TestRangeAggregateRules:
    def test_contiguous_range_no_finding(self):
        V = Block("V", TagType.INT, 1, 4)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(V.select(1, 4).mean(), dest)

        prog = _build_program(logic)
        tag_map = TagMap([V.map_to(ds.select(11, 14)), dest.map_to(ds[1])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="strict")
        assert report.errors == ()

    def test_gap_in_mapping_gives_finding(self):
        """OBJ-1014: the exported FUNC ( first : last ) would read unmapped registers."""
        V = Block("V", TagType.INT, 1, 3)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(V.select(1, 3).max(), dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            {V[1]: ds[1], V[2]: ds[2], V[3]: ds[5], dest: ds[10]}, include_system=False
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == "CLK_MATH_RANGE_NOT_CONTIGUOUS" for f in report.errors)

    def test_reversed_range_gives_finding(self):
        """OBJ-1014: a range must be ordered Low:High."""
        V = Block("V", TagType.INT, 1, 4)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(V.select(1, 4).reverse().sum(), dest)

        prog = _build_program(logic)
        tag_map = TagMap([V.map_to(ds.select(1, 4)), dest.map_to(ds[10])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == "CLK_MATH_RANGE_NOT_CONTIGUOUS" for f in report.errors)

    def test_mixed_banks_gives_finding(self):
        """OBJ-1015: both ends of the range must be in the same address block."""
        V = Block("V", TagType.INT, 1, 2)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(V.select(1, 2).min(), dest)

        prog = _build_program(logic)
        tag_map = TagMap({V[1]: ds[1], V[2]: sd[1], dest: ds[10]}, include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        codes = [f.code for f in report.errors]
        assert "CLK_MATH_RANGE_MIXED_BANKS" in codes
        assert "CLK_MATH_RANGE_NOT_CONTIGUOUS" not in codes

    @staticmethod
    def _scattered_program(kind: str, mapping):
        """Return a one-rung math() of *kind* over W1..W4, and its tag map."""
        # map_to records each mapping on the bank's own tags, so each case maps a fresh
        # ClickBlocks().
        fresh = ClickBlocks()
        bank = {"ds": fresh.ds, "sd": fresh.sd, "x": fresh.x}
        W = Block("W", TagType.BOOL if kind == "bits" else TagType.INT, 1, 4)
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                if kind == "reverse":
                    math(W.select(1, 4).reverse().sum(), dest)
                else:
                    math(getattr(W.select(1, 4), "sum" if kind == "bits" else kind)(), dest)

        tags = {W[index + 1]: bank[name][address] for index, (name, address) in enumerate(mapping)}
        tag_map = TagMap({**tags, dest: bank["ds"][100]}, include_system=False)
        return _build_program(logic), tag_map

    @pytest.mark.parametrize("kind", ["sum", "max", "min", "median", "mean"])
    def test_scattered_mapping_is_refused_by_the_export_without_the_precheck(self, kind):
        """The export wrote SUM ( DS1 : DS9 ), and CLICK read DS2 and the other registers
        between them too."""
        from pyrung.click import pyrung_to_ladder
        from pyrung.click.ladder import LadderExportError

        prog, tag_map = self._scattered_program(kind, [("ds", 1), ("ds", 3), ("ds", 7), ("ds", 9)])
        report = validate_click_program(prog, tag_map, mode="strict")
        [finding] = [f for f in report.errors if f.code == CLK_MATH_RANGE_NOT_CONTIGUOUS]
        assert finding.message.startswith(f"pyrung cannot export W1..W4.{kind}() at ")
        assert "W1..W4 maps onto [DS1,DS3,DS7,DS9]." in finding.message
        assert finding.suggestion == "Map the tags to consecutive addresses in one bank."
        with pytest.raises(LadderExportError, match=CLK_MATH_RANGE_NOT_CONTIGUOUS):
            pyrung_to_ladder(prog, tag_map, validate=False)

    @pytest.mark.parametrize(
        ("kind", "mapping", "code", "fact", "advice"),
        [
            pytest.param(
                "reverse",
                [("ds", 1), ("ds", 2), ("ds", 3), ("ds", 4)],
                CLK_MATH_RANGE_NOT_CONTIGUOUS,
                "W1..W4.reverse() runs from DS4 down to DS1.",
                "Remove .reverse(). The result does not depend on the order.",
                id="reversed",
            ),
            pytest.param(
                "max",
                [("ds", 4), ("ds", 3), ("ds", 2), ("ds", 1)],
                CLK_MATH_RANGE_NOT_CONTIGUOUS,
                "W1..W4 maps onto [DS4,DS3,DS2,DS1].",
                "Map the tags to consecutive addresses in one bank.",
                id="mapped-descending",
            ),
            pytest.param(
                "sum",
                [("ds", 1), ("ds", 2), ("sd", 3), ("sd", 4)],
                CLK_MATH_RANGE_MIXED_BANKS,
                "W1..W4 maps onto [DS1,DS2,SD3,SD4].",
                "Map the tags to consecutive addresses in one bank.",
                id="mixed-banks",
            ),
            pytest.param(
                "bits",
                [("x", 1), ("x", 3), ("x", 5), ("x", 7)],
                CLK_MATH_RANGE_NOT_CONTIGUOUS,
                "W1..W4 maps onto [X001,X003,X005,X007].",
                "Map the tags to consecutive addresses in one bank.",
                id="x-gap-in-a-slot",
            ),
            pytest.param(
                "bits",
                [("x", 15), ("x", 16), ("x", 101), ("x", 102)],
                CLK_MATH_RANGE_NOT_CONTIGUOUS,
                "W1..W4 maps onto [X015,X016,X101,X102].",
                "Map the tags to consecutive addresses in one bank.",
                id="x016-to-x101-skips-x021",
            ),
        ],
    )
    def test_export_refuses_each_range_that_click_reads_otherwise(
        self, kind, mapping, code, fact, advice
    ):
        from pyrung.click import pyrung_to_ladder
        from pyrung.click.ladder import LadderExportError

        prog, tag_map = self._scattered_program(kind, mapping)
        report = validate_click_program(prog, tag_map, mode="strict")
        [finding] = [f for f in report.errors if f.code == code]
        assert fact in finding.message
        assert finding.suggestion == advice
        with pytest.raises(LadderExportError, match=code):
            pyrung_to_ladder(prog, tag_map, validate=False)

    def test_an_x_range_across_a_slot_gap_still_exports(self):
        """X017..X020 do not exist, so the export assumes that SUM ( X001 : X021 ) reads 17 tags.

        No one has run this range on a CLICK.
        """
        from pyrung.click import pyrung_to_ladder

        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(x.select(1, 21).sum(), dest)

        prog = _build_program(logic)
        tag_map = TagMap([dest.map_to(ds[1000])], include_system=False)
        report = validate_click_program(prog, tag_map, mode="strict")
        assert not [f for f in report.errors if f.code.startswith("CLK_MATH_RANGE")]
        cells = pyrung_to_ladder(prog, tag_map).main_rows[1]
        assert any("SUM ( X001 : X021 )" in cell for cell in cells)

    def test_empty_range_is_refused(self):
        """x.select(17, 20) holds no address. The export raised IndexError on it."""
        from pyrung.click import pyrung_to_ladder
        from pyrung.click.ladder import LadderExportError

        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(x.select(17, 20).sum(), dest)

        prog = _build_program(logic)
        tag_map = TagMap([dest.map_to(ds[1000])], include_system=False)
        report = validate_click_program(prog, tag_map, mode="strict")
        [finding] = [f for f in report.errors if f.code == CLK_MATH_RANGE_NOT_CONTIGUOUS]
        assert "X17..X20 holds no CLICK address." in finding.message
        with pytest.raises(LadderExportError, match=CLK_MATH_RANGE_NOT_CONTIGUOUS):
            pyrung_to_ladder(prog, tag_map, validate=False)

    def test_median_range_over_1024_bytes_gives_finding(self):
        """OBJ-1013: MDN accepts at most 1024 bytes (512 DS, 256 DD/DF)."""
        dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                math(dd.select(1, 257).median(), dest)

        prog = _build_program(logic)
        tag_map = TagMap([dest.map_to(dd[1000])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == Code.MEDIAN_RANGE_TOO_LARGE for f in report.errors)

    def test_median_range_at_1024_bytes_no_finding(self):
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(ds.select(1, 512).median(), dest)
                math(ds.select(1, 600).mean(), dest)

        prog = _build_program(logic)
        tag_map = TagMap([dest.map_to(ds[1000])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(f.code == Code.MEDIAN_RANGE_TOO_LARGE for f in _all_findings(report))

    def test_bool_range_sum_no_finding(self):
        """SUM over bits is legal.  CLICK spells it plain SUM."""
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(c.select(1, 8).sum(), dest)

        prog = _build_program(logic)
        tag_map = TagMap([dest.map_to(ds[1])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="strict")
        assert report.errors == ()

    def test_bool_range_max_gives_finding(self):
        """Only SUM accepts a bit range in CLICK."""
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(c.select(1, 8).max(), dest)

        prog = _build_program(logic)
        tag_map = TagMap([dest.map_to(ds[1])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == Code.MATH_OPERAND_BANK for f in report.errors)

    @staticmethod
    def _sum_findings(block, dest_type, dest_address):
        dest = Tag("Dest", dest_type)

        def logic():
            with rung():
                math(block.select(1, 4).sum(), dest)

        prog = _build_program(logic)
        tag_map = TagMap([dest.map_to(dest_address)], include_system=False)
        report = validate_click_program(prog, tag_map, mode="warn")
        return [f for f in _all_findings(report) if f.code == Code.SUM_BANK_UNAVAILABLE]

    @pytest.mark.parametrize("block", [x, y, c, t, sc, ds, dd, df, td, ctd, sd])
    def test_sum_decimal_banks_no_finding(self, block):
        assert self._sum_findings(block, TagType.INT, ds[1000]) == []

    @pytest.mark.parametrize("block", [dh, xd, yd])
    def test_sum_hex_banks_no_finding(self, block):
        assert self._sum_findings(block, TagType.WORD, dh[100]) == []

    def test_sum_of_txt_is_refused_at_build(self):
        with pytest.raises(TypeError, match="An expression reads only numbers"):
            self._sum_findings(txt, TagType.INT, ds[1000])

    @pytest.mark.parametrize("block", [ct])
    def test_sum_unavailable_banks_give_finding(self, block):
        findings = self._sum_findings(block, TagType.INT, ds[1000])
        assert len(findings) == 1
        assert "is refused for" in findings[0].message
        assert "OBJ-1002" in findings[0].message

    def test_sum_of_a_hex_range_into_a_decimal_dest_is_one_sum_finding(self):
        """A decimal Math refuses a SUM over DH, and the DH is not reported again."""
        dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(dh.select(1, 4).sum(), dest)

        prog = _build_program(logic)
        tag_map = TagMap([dest.map_to(ds[1000])], include_system=False)
        report = validate_click_program(prog, tag_map, mode="warn")
        codes = [f.code for f in _all_findings(report)]
        assert codes == [Code.SUM_BANK_UNAVAILABLE]


class TestTildeExpressionPortability:
    def test_warn_mode_gives_hint(self):
        A = Tag("A", TagType.INT)
        Dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(~A, Dest)

        prog = _build_program(logic)
        tag_map = TagMap([Dest.map_to(ds[1])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == CLK_TILDE_BOOL_CONTACT_ONLY for f in report.hints)

    def test_strict_mode_gives_error(self):
        A = Tag("A", TagType.INT)
        Dest = Tag("Dest", TagType.INT)

        def logic():
            with rung():
                math(~A, Dest)

        prog = _build_program(logic)
        tag_map = TagMap([Dest.map_to(ds[1])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == CLK_TILDE_BOOL_CONTACT_ONLY for f in report.errors)

    def test_bool_contact_inversion_does_not_emit_tilde_expression_finding(self):
        Start = Bool("Start")

        def logic():
            with rung(~Start):
                pass

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert not any(
            f.code == CLK_TILDE_BOOL_CONTACT_ONLY
            for f in (*report.errors, *report.warnings, *report.hints)
        )


# ---------------------------------------------------------------------------
# Test 8: Unresolved pointer bank
# ---------------------------------------------------------------------------


class TestUnresolvedPointerBank:
    def test_warn_gives_hint(self):
        Pointer = Tag("UnknownPtr", TagType.INT)
        Dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                copy(dd[Pointer], Dest)

        prog = _build_program(logic)
        # Pointer not in tag_map at all
        tag_map = TagMap(
            [Dest.map_to(dd[1])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == CLK_PTR_DS_UNVERIFIED for f in report.hints)

    def test_strict_gives_error(self):
        Pointer = Tag("UnknownPtr", TagType.INT)
        Dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                copy(dd[Pointer], Dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [Dest.map_to(dd[1])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == CLK_PTR_DS_UNVERIFIED for f in report.errors)


# ---------------------------------------------------------------------------
# Test 9: IndirectBlockRange in block copy
# ---------------------------------------------------------------------------


class TestIndirectBlockRange:
    def test_indirect_block_range_violation(self):
        Start = Tag("Start", TagType.INT)
        End = Tag("End", TagType.INT)

        def logic():
            with rung():
                from pyrung.core.program import blockcopy

                blockcopy(dd.select(Start, End), dd.select(100, 110))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == CLK_INDIRECT_BLOCK_RANGE_NOT_ALLOWED for f in report.errors)


# ---------------------------------------------------------------------------
# Test 10: ExprCompare in condition (R4 end-to-end)
# ---------------------------------------------------------------------------


class TestExprCompareInCondition:
    def test_both_sides_emit_expr_violation(self):
        A = Tag("A", TagType.INT)
        B = Tag("B", TagType.INT)

        def logic():
            with rung((A + B) > 100):
                out(Bool("Light"))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        expr_findings = [f for f in report.hints if f.code == CLK_EXPR_ONLY_IN_MATH]
        # Both condition.left (BinaryExpr) and condition.right (LiteralExpr) are expressions
        assert len(expr_findings) >= 2


# ---------------------------------------------------------------------------
# Test 11: Location formatting deterministic
# ---------------------------------------------------------------------------


class TestLocationFormatting:
    def test_main_rung_instruction_location(self):
        Pointer = Tag("Pointer", TagType.INT)
        Dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                out(Bool("Filler"))
                copy(dd[Pointer], Dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [Dest.map_to(dd[1])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        ptr_findings = [f for f in report.hints if f.code == CLK_PTR_DS_UNVERIFIED]
        assert len(ptr_findings) > 0
        loc = ptr_findings[0].location
        # Should contain deterministic location format
        assert loc.startswith("main.rung[1].")
        assert "instruction[1](CopyInstruction)" in loc
        assert "instruction.source" in loc

    def test_location_format_consistency(self):
        """Same program always produces same location strings."""
        A = Tag("A", TagType.INT)
        B = Tag("B", TagType.INT)

        def logic():
            with rung((A + B) > 10):
                out(Bool("Light"))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        r1 = validate_click_program(prog, tag_map, mode="warn")
        r2 = validate_click_program(prog, tag_map, mode="warn")

        locs1 = [f.location for f in r1.hints]
        locs2 = [f.location for f in r2.hints]
        assert locs1 == locs2


# ---------------------------------------------------------------------------
# Test 12: TagMap.validate() delegation
# ---------------------------------------------------------------------------


class TestTagMapValidate:
    def test_delegates_to_validate_click_program(self):
        A = Tag("A", TagType.INT)
        B = Tag("B", TagType.INT)

        def logic():
            with rung((A + B) > 10):
                out(Bool("Light"))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report_direct = validate_click_program(prog, tag_map, mode="warn")
        report_method = tag_map.validate(prog, mode="warn")

        assert _finding_codes(report_direct) == _finding_codes(report_method)

    def test_strict_mode_via_tagmap(self):
        A = Tag("A", TagType.INT)

        def logic():
            with rung():
                copy(A * 2, Tag("Dest", TagType.INT))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = tag_map.validate(prog, mode="strict")
        assert any(f.code == CLK_EXPR_ONLY_IN_MATH for f in report.errors)


# ---------------------------------------------------------------------------
# Test: Summary format
# ---------------------------------------------------------------------------


class TestReportSummary:
    def test_no_findings_summary(self):
        report = ClickValidationReport()
        assert report.summary() == "No findings."

    def test_mixed_summary(self):
        A = Tag("A", TagType.INT)
        B = Tag("B", TagType.INT)

        def logic():
            with rung((A + B) > 10):
                out(Bool("Light"))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        # Should have hints (no errors/warnings)
        assert "hint(s)" in report.summary()

        report_strict = validate_click_program(prog, tag_map, mode="strict")
        assert "error(s)" in report_strict.summary()


class TestFindingDisplay:
    def test_a_finding_without_a_display_gets_one_frame_at_its_location(self):
        finding = ClickFinding(
            code=CLK_MATH_FLOOR_DIV,
            severity="hint",
            message="Floor division at main.rung[1].",
            location="main.rung[1]",
            suggestion="Use math(a / b, int_dest).",
        )
        display = finding.display
        assert display.code == CLK_MATH_FLOOR_DIV
        assert display.severity == "hint"
        assert [frame.location for frame in display.frames] == ["main.rung[1]"]
        assert display.frames[0].lines == ()
        assert display.problem == "Floor division at main.rung[1]."
        assert display.hint == "Use math(a / b, int_dest)."
        assert str(finding) == str(display)

    def test_a_finding_without_a_suggestion_has_no_hint(self):
        finding = ClickFinding(
            code=CLK_MATH_FLOOR_DIV, severity="error", message="m", location="main"
        )
        assert finding.suggestion is None
        assert finding.display.hint == ""

    def test_a_passed_display_is_kept(self):
        display = FindingDisplay(
            code=CLK_MATH_FLOOR_DIV,
            severity="hint",
            frames=(Frame(location="main.rung[1]", lines=("math(A // B, C)",)),),
            problem="CLICK has no floor division.",
        )
        finding = ClickFinding(
            code=CLK_MATH_FLOOR_DIV,
            severity="hint",
            message="m",
            location="main.rung[1]",
            display=display,
        )
        assert finding.display is display
        assert finding.message == "m"

    @pytest.mark.parametrize(
        ("code", "severity"),
        [(Code.MATH_NESTING_DEPTH, "hint"), (CLK_MATH_FLOOR_DIV, "error")],
    )
    def test_a_passed_display_for_another_code_or_severity_is_refused(self, code, severity):
        display = FindingDisplay(code=CLK_MATH_FLOOR_DIV, severity="hint")
        with pytest.raises(ValueError, match="same code and severity"):
            ClickFinding(
                code=code, severity=severity, message="m", location="main", display=display
            )

    def test_replace_with_another_severity_is_refused(self):
        finding = ClickFinding(
            code=CLK_MATH_FLOOR_DIV, severity="hint", message="m", location="main"
        )
        with pytest.raises(ValueError, match="same code and severity"):
            dataclasses.replace(finding, severity="error")

    def test_validation_findings_carry_their_text_in_the_display(self):
        A = Tag("A", TagType.INT)

        def logic():
            with rung((A + 1) > 10):
                out(Bool("Light"))

        report = validate_click_program(_build_program(logic), TagMap(include_system=False))
        assert report.hints
        for finding in report.hints:
            assert finding.display.code == finding.code
            assert finding.display.severity == finding.severity
            assert [frame.location for frame in finding.display.frames] == [finding.location]
            assert finding.display.problem == finding.message
            assert finding.display.hint == (finding.suggestion or "")


class TestFunctionCallPortability:
    def test_run_function_warn_mode_finding(self):
        Src = Tag("Src", TagType.INT)
        Dest = Tag("Dest", TagType.INT)

        def fn(src):
            return {"dest": src}

        def logic():
            with rung():
                run_function(fn, ins={"src": Src}, outs={"dest": Dest})

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        assert any(f.code == CLK_FUNCTION_CALL_NOT_PORTABLE for f in report.hints)

    def test_run_enabled_function_strict_mode_error(self):
        Src = Tag("Src", TagType.INT)
        Dest = Tag("Dest", TagType.INT)

        def fn(enabled, src):
            _ = enabled
            return {"dest": src}

        def logic():
            with rung():
                run_enabled_function(fn, ins={"src": Src}, outs={"dest": Dest})

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == CLK_FUNCTION_CALL_NOT_PORTABLE for f in report.errors)


# ---------------------------------------------------------------------------
# Context-aware suggestion content tests
# ---------------------------------------------------------------------------


class TestSuggestionContent:
    """Checks that a suggestion names the block, expression or pointer that it is about."""

    def test_ptr_context_only_copy_mentions_block_and_pointer(self):
        Pointer = Tag("Pointer", TagType.INT)

        def logic():
            with rung(dd[Pointer] > 5):
                out(Bool("Light"))

        prog = _build_program(logic)
        tag_map = TagMap(
            [Pointer.map_to(ds[100])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        r1_findings = [f for f in report.hints if f.code == "pointer-outside-copy"]
        assert r1_findings
        suggestion = r1_findings[0].suggestion
        assert suggestion is not None
        assert "DD" in suggestion
        assert "Pointer" in suggestion

    def test_ptr_pointer_must_be_ds_mentions_pointer_name_and_type(self):
        Pointer = Tag("Pointer", TagType.DINT)
        Dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                copy(dd[Pointer], Dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [Pointer.map_to(dd[50]), Dest.map_to(dd[1])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        r2_findings = [f for f in report.hints if f.code == Code.POINTER_NOT_DS]
        assert r2_findings
        suggestion = r2_findings[0].suggestion
        assert suggestion is not None
        assert "Pointer" in suggestion
        assert "DD" in suggestion

    def test_ptr_ds_unverified_mentions_pointer_name(self):
        Pointer = Tag("UnknownPtr", TagType.INT)
        Dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                copy(dd[Pointer], Dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [Dest.map_to(dd[1])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        r2b_findings = [f for f in report.hints if f.code == CLK_PTR_DS_UNVERIFIED]
        assert r2b_findings
        suggestion = r2b_findings[0].suggestion
        assert suggestion is not None
        assert "UnknownPtr" in suggestion

    def test_ptr_expr_not_allowed_mentions_block_and_expr_dsl(self):
        idx = Tag("idx", TagType.INT)
        Dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                copy(dd[idx + 1], Dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [idx.map_to(ds[100]), Dest.map_to(dd[1])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="warn")
        r3_findings = [f for f in report.hints if f.code == CLK_PTR_EXPR_NOT_ALLOWED]
        assert r3_findings
        suggestion = r3_findings[0].suggestion
        assert suggestion is not None
        assert "DD" in suggestion
        assert "idx" in suggestion
        assert "copy(dd[Ptr], dest)" in suggestion

    def test_expr_only_in_math_mentions_expression_dsl(self):
        A = Tag("A", TagType.INT)
        B = Tag("B", TagType.INT)

        def logic():
            with rung((A + B) > 10):
                out(Bool("Light"))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        r4_findings = [f for f in report.hints if f.code == CLK_EXPR_ONLY_IN_MATH]
        assert r4_findings
        # At least one finding should mention the expression content
        suggestions = [f.suggestion for f in r4_findings if f.suggestion is not None]
        assert any("A" in s or "B" in s or "+" in s for s in suggestions)

    def test_indirect_block_range_mentions_block_name(self):
        Start = Tag("Start", TagType.INT)
        End = Tag("End", TagType.INT)

        def logic():
            with rung():
                from pyrung.core.program import blockcopy

                blockcopy(dd.select(Start, End), dd.select(100, 110))

        prog = _build_program(logic)
        tag_map = TagMap(include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        r5_findings = [f for f in report.errors if f.code == CLK_INDIRECT_BLOCK_RANGE_NOT_ALLOWED]
        assert r5_findings
        suggestion = r5_findings[0].suggestion
        assert suggestion is not None
        assert "DD" in suggestion


class TestWrappedCopySources:
    def test_wrapped_indirect_ref_stays_in_copy_context(self):
        Pointer = Tag("Pointer", TagType.INT)
        Dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                copy(txt[Pointer], Dest, convert=to_value)

        prog = _build_program(logic)
        tag_map = TagMap([Pointer.map_to(ds[100]), Dest.map_to(dd[1])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="warn")
        codes = _finding_codes(report)
        assert CLK_PTR_CONTEXT_ONLY_COPY not in codes


class TestImmediateValidation:
    def test_out_immediate_tag_has_no_immediate_findings(self):
        Start = Bool("Start")
        Coil = Bool("Coil")

        def logic():
            with rung(Start):
                out(immediate(Coil))

        prog = _build_program(logic)
        tag_map = TagMap([Start.map_to(x[1]), Coil.map_to(y[1])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="strict")
        codes = _finding_codes(report)
        assert CLK_IMMEDIATE_CONTEXT_NOT_ALLOWED not in codes
        assert Code.IMMEDIATE_COIL_NOT_Y not in codes

    def test_out_immediate_contiguous_range_has_no_immediate_findings(self):
        Start = Bool("Start")
        Coils = Block("Coils", TagType.BOOL, 1, 4)

        def logic():
            with rung(Start):
                out(immediate(Coils.select(1, 4)))

        prog = _build_program(logic)
        tag_map = TagMap(
            [Start.map_to(x[1]), Coils.map_to(y.select(1, 4))],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="strict")
        codes = _finding_codes(report)
        assert CLK_COPY_RANGE_NOT_CONSECUTIVE not in codes
        assert Code.IMMEDIATE_COIL_NOT_Y not in codes

    def test_immediate_non_contiguous_range_is_error(self):
        Start = Bool("Start")
        Coils = Block("Coils", TagType.BOOL, 1, 4)

        def logic():
            with rung(Start):
                out(immediate(Coils.select(1, 4)))

        prog = _build_program(logic)
        tag_map = TagMap(
            [
                Start.map_to(x[1]),
                Coils[1].map_to(y[1]),
                Coils[2].map_to(y[3]),
                Coils[3].map_to(y[4]),
                Coils[4].map_to(y[6]),
            ],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == CLK_COPY_RANGE_NOT_CONSECUTIVE for f in report.errors)

        from pyrung.click import pyrung_to_ladder
        from pyrung.click.ladder import LadderExportError

        with pytest.raises(LadderExportError, match="CLK_COPY_RANGE_NOT_CONSECUTIVE"):
            pyrung_to_ladder(prog, tag_map)

    def test_immediate_in_copy_is_error(self):
        Start = Bool("Start")
        Source = Bool("Source")
        Dest = Bool("Dest")

        def logic():
            with rung(Start):
                copy(immediate(Source), Dest)

        prog = _build_program(logic)
        tag_map = TagMap(
            [Start.map_to(x[1]), Source.map_to(x[2]), Dest.map_to(c[1])],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == CLK_IMMEDIATE_CONTEXT_NOT_ALLOWED for f in report.errors)

    def test_immediate_edge_contact_is_error(self):
        Start = Bool("Start")
        Coil = Bool("Coil")

        def logic():
            with rung(rise(immediate(Start))):
                out(Coil)

        prog = _build_program(logic)
        tag_map = TagMap([Start.map_to(x[1]), Coil.map_to(y[1])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == CLK_IMMEDIATE_EDGE_CONTACT_NOT_ALLOWED for f in report.errors)

    def test_immediate_coil_target_outside_y_is_error(self):
        Start = Bool("Start")
        Coil = Bool("Coil")

        def logic():
            with rung(Start):
                reset(immediate(Coil))

        prog = _build_program(logic)
        tag_map = TagMap([Start.map_to(x[1]), Coil.map_to(c[2])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="strict")
        assert any(f.code == Code.IMMEDIATE_COIL_NOT_Y for f in report.errors)

    @pytest.mark.parametrize("bank", ["c", "y"])
    @pytest.mark.parametrize("contact", ["no", "nc"])
    def test_immediate_contact_outside_x_is_error(self, bank, contact):
        """CLICK's Immediate checkbox on a contact is for X bit addresses only."""
        Sensor = Bool("Sensor")
        Coil = Bool("Coil")

        def logic():
            with rung(immediate(Sensor) if contact == "no" else ~immediate(Sensor)):
                out(Coil)

        prog = _build_program(logic)
        slot = {"c": c[1], "y": y[1]}[bank]
        tag_map = TagMap([Sensor.map_to(slot), Coil.map_to(y[2])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="strict")
        found = [f for f in report.errors if f.code == "immediate-contact-not-x"]
        assert len(found) == 1
        assert "an immediate contact takes X only" in found[0].message

    def test_immediate_contact_in_a_branch_and_a_group_outside_x_is_error(self):
        Start = Bool("Start")
        Sensor = Bool("Sensor")
        Other = Bool("Other")
        Coil = Bool("Coil")
        Lamp = Bool("Lamp")

        def logic():
            with rung(Start):
                out(Coil)
                with branch(Or(Other, immediate(Sensor))):
                    out(Lamp)

        prog = _build_program(logic)
        tag_map = TagMap(
            [
                Start.map_to(x[1]),
                Sensor.map_to(c[1]),
                Other.map_to(x[2]),
                Coil.map_to(y[1]),
                Lamp.map_to(y[2]),
            ],
            include_system=False,
        )

        report = validate_click_program(prog, tag_map, mode="strict")
        found = [f for f in report.errors if f.code == "immediate-contact-not-x"]
        assert [f.location for f in found] == ["main.rung[1].branch[0].condition[1].conditions[1]"]

    def test_immediate_contact_in_a_nested_loop_body_is_reported_once(self):
        Start = Bool("Start")
        Sensor = Bool("Sensor")
        Coil = Bool("Coil")

        def logic():
            with rung(Start):
                with forloop(2):
                    with rung():
                        with forloop(2):
                            with rung(immediate(Sensor)):
                                out(Coil)

        prog = _build_program(logic)
        tag_map = TagMap(
            [Start.map_to(x[1]), Sensor.map_to(c[1]), Coil.map_to(y[1])], include_system=False
        )

        report = validate_click_program(prog, tag_map, mode="strict")
        found = [f for f in report.errors if f.code == "immediate-contact-not-x"]
        assert len(found) == 1

    def test_immediate_contact_on_x_has_no_contact_finding(self):
        Sensor = Bool("Sensor")
        Coil = Bool("Coil")

        def logic():
            with rung(immediate(Sensor), ~immediate(Sensor)):
                out(Coil)

        prog = _build_program(logic)
        tag_map = TagMap([Sensor.map_to(x[1]), Coil.map_to(y[1])], include_system=False)

        report = validate_click_program(prog, tag_map, mode="strict")
        assert "immediate-contact-not-x" not in _finding_codes(report)

    def test_an_immediate_range_is_not_a_contact(self):
        """The DSL refuses an immediate range as a contact, so no bank check is needed."""
        Sensors = Block("Sensors", TagType.BOOL, 1, 2)

        def logic():
            with rung(immediate(Sensors.select(1, 2))):
                out(Bool("Coil"))

        with pytest.raises(TypeError, match="Immediate contact requires a Tag"):
            _build_program(logic)


# ---------------------------------------------------------------------------
# Timer preset overflow
# ---------------------------------------------------------------------------


class TestTimerPresetOverflow:
    def test_preset_within_range_no_finding(self):
        def logic():
            with rung():
                on_delay(Timer[1], preset=32767, unit="Tms")

        prog = _build_program(logic)
        tag_map = TagMap(
            [Timer[1].Done.map_to(t[1]), Timer[1].Acc.map_to(td[1])],
            include_system=False,
        )
        report = validate_click_program(prog, tag_map, mode="warn")
        assert _finding_codes(report) == []

    def test_preset_exceeds_int_range(self):
        def logic():
            with rung():
                on_delay(Timer[1], preset=60000, unit="Tms")

        prog = _build_program(logic)
        tag_map = TagMap(
            [Timer[1].Done.map_to(t[1]), Timer[1].Acc.map_to(td[1])],
            include_system=False,
        )
        report = validate_click_program(prog, tag_map, mode="warn")
        # laddercodec's Timer refuses a preset above 32767.
        assert Code.CONSTANT_OUT_OF_RANGE in _finding_codes(report)

    def test_preset_tag_skipped(self):
        """Dynamic preset via Tag should not trigger overflow check."""
        Preset = Int("Preset")

        def logic():
            with rung():
                on_delay(Timer[1], preset=Preset, unit="Tms")

        prog = _build_program(logic)
        tag_map = TagMap(
            [Timer[1].Done.map_to(t[1]), Timer[1].Acc.map_to(td[1]), Preset.map_to(ds[2])],
            include_system=False,
        )
        report = validate_click_program(prog, tag_map, mode="warn")
        assert _finding_codes(report) == []


class TestForLoopCountAndRandBounds:
    """Covers the For counts and RAND bounds that CLICK's editor refuses."""

    @staticmethod
    def _for_count(count, mappings, mode="warn"):
        def logic():
            with rung():
                with forloop(count):
                    out(y[1])

        return validate_click_program(
            _build_program(logic), TagMap(mappings, include_system=False), mode=mode
        )

    def test_real_count_is_refused(self):
        n = Tag("N", TagType.REAL)
        report = self._for_count(n, [n.map_to(df[1])], mode="strict")
        found = [f for f in report.errors if f.code == Code.FOR_COUNT_BANK]
        assert len(found) == 1
        assert "DF" in found[0].message
        assert found[0].message.isascii()
        assert (found[0].suggestion or "").isascii()

    def test_real_count_is_a_hint_in_warn_mode(self):
        n = Tag("N", TagType.REAL)
        report = self._for_count(n, [n.map_to(df[1])])
        assert [f.code for f in report.hints] == [Code.FOR_COUNT_BANK]

    def test_allowed_count_banks_pass(self):
        cases = [
            (TagType.INT, ds[1]),
            (TagType.DINT, dd[1]),
            (TagType.INT, td[1]),
            (TagType.DINT, ctd[1]),
            (TagType.INT, sd[1]),
        ]
        for tag_type, address in cases:
            n = Tag("N", tag_type)
            report = self._for_count(n, [n.map_to(address)])
            assert Code.FOR_COUNT_BANK not in _finding_codes(report), address

    def test_constant_count_passes(self):
        report = self._for_count(5, [])
        assert Code.FOR_COUNT_BANK not in _finding_codes(report)

    def test_other_bank_count_is_refused(self):
        n = Tag("N", TagType.WORD)
        report = self._for_count(n, [n.map_to(dh[1])])
        assert Code.FOR_COUNT_BANK in _finding_codes(report)

    @staticmethod
    def _rand(lo, hi, mappings):
        dest = Tag("Dest", TagType.DINT)

        def logic():
            with rung():
                math(randint(lo, hi), dest)

        return validate_click_program(
            _build_program(logic),
            TagMap([dest.map_to(dd[100]), *mappings], include_system=False),
            mode="strict",
        )

    def test_real_bound_is_refused(self):
        lo = Tag("Lo", TagType.REAL)
        report = self._rand(lo, 9, [lo.map_to(df[1])])
        found = [f for f in report.errors if f.code == Code.RANDOM_BOUND_TYPE]
        assert found
        assert found[0].message.isascii()

    def test_real_high_bound_is_refused(self):
        hi = Tag("Hi", TagType.REAL)
        report = self._rand(1, hi, [hi.map_to(df[1])])
        assert Code.RANDOM_BOUND_TYPE in _finding_codes(report)

    @pytest.mark.parametrize("lo, hi", [(1.5, 3.5), (1, 3.0)])
    def test_float_constant_bound_is_refused(self, lo, hi):
        report = self._rand(lo, hi, [])
        assert Code.RANDOM_BOUND_TYPE in _finding_codes(report)

    @pytest.mark.parametrize(
        "kind, block",
        [(TagType.BOOL, c), (TagType.WORD, dh)],
        ids=["bit", "word"],
    )
    def test_other_tag_types_are_refused(self, kind, block):
        lo = Tag("Lo", kind)
        report = self._rand(lo, 9, [lo.map_to(block[1])])
        assert Code.RANDOM_BOUND_TYPE in _finding_codes(report)

    def test_a_text_bound_is_refused_at_build(self):
        lo = Tag("Lo", TagType.CHAR)
        with pytest.raises(TypeError, match="An expression reads only numbers"):
            self._rand(lo, 9, [lo.map_to(txt[1])])

    def test_bool_constant_bound_is_written_as_one(self):
        # math_decimal.answers.json: CLICK accepts RAND(1,10). The export writes True as 1,
        # and pyrung draws from 1 too.
        assert Code.RANDOM_BOUND_TYPE not in _finding_codes(self._rand(True, 9, []))

    @pytest.mark.parametrize("block", [td, ctd, sd], ids=["TD", "CTD", "SD"])
    def test_a_decimal_bound_outside_ds_and_dd_is_refused(self, block):
        # math_decimal.answers.json: RAND(TD1,10), RAND(CTD1,10) and RAND(SD1,10) are
        # refused (OBJ-1002).  Only DS and DD are accepted.
        kind = TagType.DINT if block is ctd else TagType.INT
        lo = Tag("Lo", kind)
        report = self._rand(lo, 9, [lo.map_to(block[1])])
        assert Code.RANDOM_BOUND_TYPE in _finding_codes(report)

    def test_equal_constant_bounds_are_refused(self):
        report = self._rand(7, 7, [])
        assert [f.code for f in report.errors] == [Code.RANDOM_EQUAL_BOUNDS]

    def test_one_tag_as_both_bounds_is_refused(self):
        # math_decimal.answers.json: CLICK refuses RAND(DS1,DS1) (OBJ-1001).
        lo = Tag("Lo", TagType.INT)
        report = self._rand(lo, lo, [lo.map_to(ds[1])])
        assert [f.code for f in report.errors] == [Code.RANDOM_EQUAL_BOUNDS]

    def test_integer_bounds_pass(self):
        lo = Tag("Lo", TagType.INT)
        wide = Tag("Wide", TagType.DINT)
        for args, mappings in (
            ((7, 9), []),
            ((70000, 70002), []),
            ((6, 1), []),
            ((lo, 9), [lo.map_to(ds[1])]),
            ((wide, 9), [wide.map_to(dd[1])]),
        ):
            codes = _finding_codes(self._rand(*args, mappings))
            assert Code.RANDOM_BOUND_TYPE not in codes
            assert Code.RANDOM_EQUAL_BOUNDS not in codes


class TestCalcPlainArguments:
    """In CLICK's editor, an argument of RAND, LSH, RSH, LRO or RRO must be a tag or a constant.

    The editor refused ``RAND ( DD615 / 2 , 10 )``.
    """

    @staticmethod
    def _codes(build):
        n = Tag("N", TagType.DINT)
        w = Tag("W", TagType.WORD)
        dest = Tag("Dest", TagType.DINT)
        hdest = Tag("HDest", TagType.WORD)
        expr, target = build(n, w)
        out_tag = dest if target == "dd" else hdest

        def logic():
            with rung():
                math(expr, out_tag)

        report = validate_click_program(
            _build_program(logic),
            TagMap(
                [n.map_to(dd[1]), w.map_to(dh[1]), dest.map_to(dd[100]), hdest.map_to(dh[100])],
                include_system=False,
            ),
            mode="strict",
        )
        return report, [f for f in report.errors if f.code == Code.MATH_ARG_EXPRESSION]

    @pytest.mark.parametrize(
        "build",
        [
            lambda n, w: (randint(n / 2, 10), "dd"),
            lambda n, w: (randint(1, n + 1), "dd"),
            lambda n, w: (randint(-n, 10), "dd"),
            lambda n, w: (lsh(w + 1, 2), "dh"),
            lambda n, w: (rsh(w, w & 3), "dh"),
            lambda n, w: (lro(w | 1, 1), "dh"),
            lambda n, w: (rro(w, w ^ 1), "dh"),
            lambda n, w: ((w & 0xFF) << 2, "dh"),
            lambda n, w: (w >> (w & 3), "dh"),
        ],
        ids=["rand-div", "rand-add", "rand-neg", "lsh", "rsh", "lro", "rro", "shl-op", "shr-op"],
    )
    def test_expression_argument_is_refused(self, build):
        _, found = self._codes(build)
        assert len(found) == 1
        assert found[0].message.isascii()

    @pytest.mark.parametrize(
        "build",
        [
            lambda n, w: (randint(n, 10), "dd"),
            lambda n, w: (randint(1, 20) + n / 2, "dd"),
            lambda n, w: (lsh(w, 2), "dh"),
            lambda n, w: (rro(w, w), "dh"),
            lambda n, w: ((w << 2) & 0xFF, "dh"),
        ],
        ids=["rand-tag", "rand-in-expr", "lsh-tag", "rro-tags", "shl-in-expr"],
    )
    def test_plain_arguments_pass(self, build):
        _, found = self._codes(build)
        assert found == []

    def test_a_formula_with_two_such_sites_is_refused_once(self):
        # laddercodec stops at the first RAND whose argument is a formula.
        _, found = self._codes(lambda n, w: (randint(n / 2, 10) + randint(1, n * 2), "dd"))
        assert len(found) == 1


class TestCalcWideConstant:
    """CLICK's editor refuses a decimal Math constant past a DD's range (2026-11-11).

    It also refuses a hex Math constant past FFFFh (laddercodec math_hex.answers.json, 2026-11-16).
    """

    @staticmethod
    def _found(build, dest_type=TagType.DINT):
        n = Tag("N", TagType.DINT)
        w = Tag("W", TagType.WORD)
        dest = Tag("Dest", dest_type)
        block = {TagType.DINT: dd, TagType.INT: ds, TagType.REAL: df, TagType.WORD: dh}[dest_type]

        def logic():
            with rung():
                math(build(n, w), dest)

        report = validate_click_program(
            _build_program(logic),
            TagMap(
                [n.map_to(dd[1]), w.map_to(dh[1]), dest.map_to(block[100])],
                include_system=False,
            ),
            mode="strict",
        )
        return [f for f in report.errors if f.code == Code.MATH_CONSTANT_OUT_OF_RANGE]

    @pytest.mark.parametrize(
        "build, dest_type",
        [
            (lambda n, w: n * 3000000000, TagType.DINT),
            (lambda n, w: n / 2147483648, TagType.REAL),
            (lambda n, w: n - -2147483649, TagType.INT),
            (lambda n, w: randint(1, 3000000000), TagType.INT),
        ],
        ids=["dd", "df", "ds", "rand"],
    )
    def test_a_decimal_constant_past_a_dint_is_reported(self, build, dest_type):
        found = self._found(build, dest_type)
        assert len(found) == 1
        assert found[0].message.isascii()
        assert "is outside -2147483648..2147483647" in found[0].message
        assert "OBJ-1009" in found[0].message

    @pytest.mark.parametrize(
        "build, dest_type",
        [
            (lambda n, w: w + 70000, TagType.WORD),
            (lambda n, w: randint(1, 70000), TagType.WORD),
            (lambda n, w: w + -32769, TagType.WORD),
        ],
        ids=["hex", "rand-into-word", "hex-negative"],
    )
    def test_a_hex_constant_past_16_bits_is_reported(self, build, dest_type):
        found = self._found(build, dest_type)
        assert len(found) == 1
        assert found[0].message.isascii()
        assert "is outside 0h..FFFFh" in found[0].message
        assert "0..65535" in found[0].suggestion

    def test_a_hex_constant_with_a_fraction_is_refused_at_build(self):
        w, dest = Tag("W", TagType.WORD), Tag("Dest", TagType.WORD)

        def logic():
            with rung():
                math(w + 1.5, dest)

        with pytest.raises(TypeError, match="A Math into a Word computes only whole numbers"):
            _build_program(logic)

    @pytest.mark.parametrize(
        "build, dest_type",
        [
            (lambda n, w: n * 40000, TagType.DINT),
            (lambda n, w: n / 65536, TagType.REAL),
            (lambda n, w: n - 32769, TagType.INT),
            (lambda n, w: 70000, TagType.DINT),
            (lambda n, w: n * 2147483647 + -2147483648, TagType.DINT),
            (lambda n, w: n * 1.0e10, TagType.REAL),
            (lambda n, w: w + 0xFFFF, TagType.WORD),
            (lambda n, w: w + -1, TagType.WORD),
            (lambda n, w: w + -32768, TagType.WORD),
            (lambda n, w: randint(70000, 70002), TagType.INT),
            (lambda n, w: randint(70000, 70002), TagType.DINT),
            (lambda n, w: randint(70000, 70002) * 2, TagType.REAL),
        ],
        ids=[
            "dd",
            "df",
            "ds",
            "bare",
            "dint-edges",
            "float",
            "hex-edge",
            "hex-minus-one",
            "hex-negative-edge",
            "rand-into-int",
            "rand-into-dint",
            "rand-into-real",
        ],
    )
    def test_a_constant_math_keeps_passes(self, build, dest_type):
        assert self._found(build, dest_type) == []

    def test_a_formula_with_wide_constants_is_refused_once(self):
        # laddercodec names the first constant that CLICK refuses.
        (found,) = self._found(lambda n, w: n * 3000000000 + 3000000000 - 4000000000)
        assert "3000000000 is outside" in found.message
        assert "-2147483648..2147483647" in found.suggestion

    def test_a_hex_math_names_each_constant_it_cannot_write(self):
        # The export has no spelling for either constant, so each is checked as CLICK reads
        # it typed.
        found = self._found(lambda n, w: w + -40000 + 70000, TagType.WORD)
        assert [f.display.frames[0].caret_label for f in found] == [
            "FFFF63C0h is outside 0h..FFFFh",
            "11170h is outside 0h..FFFFh",
        ]
        assert all("0..65535" in f.suggestion for f in found)

    def test_a_rand_site_number_is_not_a_constant(self):
        from pyrung.core.expression import LiteralExpr, RandIntExpr

        draw = RandIntExpr(LiteralExpr(1), LiteralExpr(6), site=40000)
        assert self._found(lambda n, w: draw + n) == []


def _real_rand_bound() -> tuple[Program, TagMap]:
    lo = Tag("Lo", TagType.REAL)
    dest = Tag("Dest", TagType.DINT)

    def logic():
        with rung():
            math(randint(lo, 9), dest)

    tag_map = TagMap([lo.map_to(df[1]), dest.map_to(dd[100])], include_system=False)
    return _build_program(logic), tag_map


def test_export_refuses_a_real_rand_bound_even_when_allowed():
    from pyrung.click import pyrung_to_ladder
    from pyrung.click.ladder import LadderExportError

    prog, tag_map = _real_rand_bound()
    with pytest.raises(LadderExportError, match=Code.RANDOM_BOUND_TYPE):
        pyrung_to_ladder(prog, tag_map)
    # laddercodec won't build the formula, so the export has no cell to write.
    with pytest.raises(LadderExportError, match="Could not write math"):
        pyrung_to_ladder(prog, tag_map, allow=(Code.RANDOM_BOUND_TYPE,))


def test_the_conformance_build_writes_a_refused_rand_in_pyrungs_text():
    from pyrung.click import pyrung_to_ladder
    from pyrung.click.ladder import LadderExportError
    from pyrung.click.ladder.translator import _write_refused_cells

    prog, tag_map = _real_rand_bound()
    with _write_refused_cells((Code.RANDOM_BOUND_TYPE,)):
        rows = pyrung_to_ladder(prog, tag_map, allow=(Code.RANDOM_BOUND_TYPE,)).main_rows
        # The precheck still refuses the code unless the caller allows it.
        with pytest.raises(LadderExportError, match=Code.RANDOM_BOUND_TYPE):
            pyrung_to_ladder(prog, tag_map)
    cells = [cell for row in rows for cell in row if cell.startswith("math(")]
    assert cells == ["math(RAND ( DF1 , 9 ),DD100,mode=decimal)"]
    # Outside the block, the same export refuses the cell again.
    with pytest.raises(LadderExportError, match="Could not write math"):
        pyrung_to_ladder(prog, tag_map, allow=(Code.RANDOM_BOUND_TYPE,))


class TestPointerBlockOffset:
    def _setup(self, mode="warn"):
        from pyrung.core import Block

        blk = Block("Blk", TagType.INT, 1, 10)
        idx = Tag("idx", TagType.INT)
        dest = Tag("dest", TagType.INT)

        def logic():
            with rung():
                copy(blk[idx], dest)

        tag_map = TagMap(
            [idx.map_to(ds[1]), dest.map_to(ds[2]), blk.map_to(ds.select(100, 109))],
            include_system=False,
        )
        return validate_click_program(_build_program(logic), tag_map, mode=mode)

    def test_offset_block_pointer_is_flagged_with_bank_advice(self):
        from pyrung.click.validation import CLK_PTR_BLOCK_OFFSET

        report = self._setup(mode="strict")
        found = [f for f in report.errors if f.code == CLK_PTR_BLOCK_OFFSET]
        assert found
        assert found[0].suggestion is not None
        assert "math(idx + 99, Ptr); copy(ds[Ptr], dest)" in found[0].suggestion

    def test_offset_block_pointer_is_an_error_in_warn_mode(self):
        from pyrung.click.validation import CLK_PTR_BLOCK_OFFSET

        report = self._setup()
        assert [f.code for f in report.errors if f.code == CLK_PTR_BLOCK_OFFSET]

    def test_prebuilt_bank_pointer_is_not_flagged(self):
        from pyrung.click.validation import CLK_PTR_BLOCK_OFFSET

        idx = Tag("idx", TagType.INT)
        dest = Tag("dest", TagType.INT)

        def logic():
            with rung():
                copy(ds[idx], dest)

        tag_map = TagMap([idx.map_to(ds[1]), dest.map_to(ds[2])], include_system=False)
        report = validate_click_program(_build_program(logic), tag_map, mode="strict")
        assert CLK_PTR_BLOCK_OFFSET not in _finding_codes(report)

    def test_translator_refuses_offset_pointer(self):
        from pyrung.click import pyrung_to_ladder
        from pyrung.click.ladder import LadderExportError
        from pyrung.core import Block

        blk = Block("Blk", TagType.INT, 1, 10)
        idx = Tag("idx", TagType.INT)
        dest = Tag("dest", TagType.INT)
        with Program(strict=False) as logic:
            with rung():
                copy(blk[idx], dest)
        tag_map = TagMap(
            [idx.map_to(ds[1]), dest.map_to(ds[2]), blk.map_to(ds.select(100, 109))],
            include_system=False,
        )
        with pytest.raises(LadderExportError, match="CLK_PTR_BLOCK_OFFSET"):
            pyrung_to_ladder(logic, tag_map)


class TestPointerBlockOffsetCases:
    def _mapped(self, start=100):
        from pyrung.core import Block

        blk = Block("Blk", TagType.INT, 1, 10)
        idx = Tag("idx", TagType.INT)
        other = Tag("other", TagType.INT)
        tag_map = TagMap(
            [idx.map_to(ds[1]), other.map_to(ds[2]), blk.map_to(ds.select(start, start + 9))],
            include_system=False,
        )
        return blk, idx, other, tag_map

    def _suggestion(self, prog, tag_map):
        from pyrung.click.validation import CLK_PTR_BLOCK_OFFSET

        report = validate_click_program(prog, tag_map, mode="strict")
        found = [f for f in report.errors if f.code == CLK_PTR_BLOCK_OFFSET]
        assert found
        return found[0].suggestion

    def test_negative_offset(self):
        from pyrung.core import Block

        _blk, idx, other, _map = self._mapped()
        blk = Block("Blk", TagType.INT, 25, 34)
        tag_map = TagMap(
            [idx.map_to(ds[1]), other.map_to(ds[2]), blk.map_to(ds.select(21, 30))],
            include_system=False,
        )

        def logic():
            with rung():
                copy(blk[idx], other)

        assert "math(idx - 4, Ptr); copy(ds[Ptr], dest)" in self._suggestion(
            _build_program(logic), tag_map
        )

    def test_destination_pointer_advice_writes(self):
        blk, idx, other, tag_map = self._mapped()

        def logic():
            with rung():
                copy(other, blk[idx])

        assert "copy(src, ds[Ptr])" in self._suggestion(_build_program(logic), tag_map)

    def test_allow_refuses_the_code_and_the_translator_refuses_the_pointer(self):
        from pyrung.click import LadderExportError, pyrung_to_ladder
        from pyrung.click.validation import CLK_PTR_BLOCK_OFFSET

        blk, idx, other, tag_map = self._mapped()
        with Program(strict=False) as logic:
            with rung():
                copy(other, blk[idx])
        with pytest.raises(ValueError, match="allow= names CLK_PTR_BLOCK_OFFSET"):
            pyrung_to_ladder(logic, tag_map, allow=[CLK_PTR_BLOCK_OFFSET])
        # The translator refuses the pointer even when the export skips validation.
        with pytest.raises(LadderExportError, match="CLK_PTR_BLOCK_OFFSET") as exc:
            pyrung_to_ladder(logic, tag_map, validate=False)
        text = str(exc.value)
        assert "math(idx + 99, Ptr)" in text
        assert "copy(src, ds[Ptr])" in text

    def test_following_the_suggestion_exports_a_bare_pointer(self):
        from pyrung.click import pyrung_to_ladder
        from pyrung.click.validation import CLK_PTR_BLOCK_OFFSET

        blk, idx, other, tag_map = self._mapped()
        ptr = Tag("Ptr", TagType.INT)
        tag_map = TagMap(
            [
                idx.map_to(ds[1]),
                other.map_to(ds[2]),
                ptr.map_to(ds[3]),
                blk.map_to(ds.select(100, 109)),
            ],
            include_system=False,
        )
        with Program(strict=False) as logic:
            with rung():
                math(idx + 99, ptr)
                copy(ds[ptr], other)
        report = validate_click_program(logic, tag_map, mode="strict")
        assert CLK_PTR_BLOCK_OFFSET not in _finding_codes(report)
        tokens = [row[-1] for row in pyrung_to_ladder(logic, tag_map).main_rows[1:]]
        assert "copy(DS[DS3],DS2)" in tokens
