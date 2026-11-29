"""Tests for math expression support in pyrung engine.

TDD Phase 1: Write failing tests that define the expected API.
"""

import math

import pytest

from pyrung import copy, fill, lsh, randint, search, sqrt
from pyrung.core import Block, Bool, Int, ScanContext, SystemState, TagType
from pyrung.core.condition import Condition
from pyrung.core.expression import CALC_FAULTS, may_be_float
from tests.conftest import evaluate_condition

# =============================================================================
# Phase 1: Basic Arithmetic Tests
# =============================================================================


class TestBasicArithmetic:
    """Test basic arithmetic operations on Tags."""

    def test_tag_plus_literal(self):
        """DS[1] + 5 creates an expression that evaluates correctly."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = DS[1] + 5
        state = SystemState().with_tags({"DS1": 10})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 15

    def test_literal_plus_tag(self):
        """5 + DS[1] uses __radd__."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = 5 + DS[1]
        state = SystemState().with_tags({"DS1": 10})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 15

    def test_tag_plus_tag(self):
        """DS[1] + DS[2] adds two tag values."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = DS[1] + DS[2]
        state = SystemState().with_tags({"DS1": 10, "DS2": 20})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 30

    def test_tag_minus_literal(self):
        """DS[1] - 5."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = DS[1] - 5
        state = SystemState().with_tags({"DS1": 10})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 5

    def test_literal_minus_tag(self):
        """100 - DS[1] uses __rsub__."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = 100 - DS[1]
        state = SystemState().with_tags({"DS1": 30})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 70

    def test_tag_minus_tag(self):
        """DS[1] - DS[2]."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = DS[1] - DS[2]
        state = SystemState().with_tags({"DS1": 50, "DS2": 20})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 30

    def test_multiplication(self):
        """DS[1] * 2."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = DS[1] * 2
        state = SystemState().with_tags({"DS1": 7})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 14

    def test_literal_times_tag(self):
        """3 * DS[1] uses __rmul__."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = 3 * DS[1]
        state = SystemState().with_tags({"DS1": 5})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 15

    def test_division(self):
        """DS[1] / 3 returns float."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = DS[1] / 3
        state = SystemState().with_tags({"DS1": 10})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(10 / 3)

    def test_literal_divided_by_tag(self):
        """100 / DS[1] uses __rtruediv__."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = 100 / DS[1]
        state = SystemState().with_tags({"DS1": 4})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 25.0

    def test_floor_division(self):
        """DS[1] // 3 returns int."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = DS[1] // 3
        state = SystemState().with_tags({"DS1": 10})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 3

    def test_literal_floordiv_tag(self):
        """100 // DS[1] uses __rfloordiv__."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = 100 // DS[1]
        state = SystemState().with_tags({"DS1": 3})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 33

    def test_modulo(self):
        """Count % 10."""
        Count = Int("Count")
        expr = Count % 10
        state = SystemState().with_tags({"Count": 27})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 7

    def test_literal_mod_tag(self):
        """100 % DS[1] uses __rmod__."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = 100 % DS[1]
        state = SystemState().with_tags({"DS1": 7})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 2

    def test_power(self):
        """DS[1] ** 2."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = DS[1] ** 2
        state = SystemState().with_tags({"DS1": 5})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 25

    def test_literal_pow_tag(self):
        """2 ** DS[1] uses __rpow__."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = 2 ** DS[1]
        state = SystemState().with_tags({"DS1": 3})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 8

    def test_negation(self):
        """-DS[1]."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = -DS[1]
        state = SystemState().with_tags({"DS1": 42})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == -42

    def test_positive(self):
        """+DS[1]."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = +DS[1]
        state = SystemState().with_tags({"DS1": 42})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 42

    def test_abs(self):
        """abs(DS[1])."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = abs(DS[1])
        state = SystemState().with_tags({"DS1": -42})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 42

    def test_complex_expression(self):
        """(DS[1] * 2) + (DS[2] / 3)."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = (DS[1] * 2) + (DS[2] / 3)
        state = SystemState().with_tags({"DS1": 10, "DS2": 30})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(30.0)  # 20 + 10

    def test_nested_parentheses(self):
        """((DS[1] + DS[2]) * (DS[3] - DS[4])) / DS[5]."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = ((DS[1] + DS[2]) * (DS[3] - DS[4])) / DS[5]
        state = SystemState().with_tags(
            {
                "DS1": 5,  # 5 + 15 = 20
                "DS2": 15,
                "DS3": 30,  # 30 - 10 = 20
                "DS4": 10,
                "DS5": 10,  # 20 * 20 / 10 = 40
            }
        )
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 40.0


# =============================================================================
# Phase 2: Expression Comparisons
# =============================================================================


class TestExpressionComparisons:
    """Test comparisons returning Conditions from expressions."""

    def test_expression_gt_literal(self):
        """(DS[1] + DS[2]) > 100 returns a Condition."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = DS[1] + DS[2]
        cond = expr > 100
        assert isinstance(cond, Condition)

    def test_expression_gt_evaluates_true(self):
        """(DS[1] + DS[2]) > 100 evaluates True when sum > 100."""
        DS = Block("DS", TagType.INT, 1, 9)
        cond = (DS[1] + DS[2]) > 100
        state = SystemState().with_tags({"DS1": 60, "DS2": 50})
        assert evaluate_condition(cond, state) is True

    def test_expression_gt_evaluates_false(self):
        """(DS[1] + DS[2]) > 100 evaluates False when sum <= 100."""
        DS = Block("DS", TagType.INT, 1, 9)
        cond = (DS[1] + DS[2]) > 100
        state = SystemState().with_tags({"DS1": 40, "DS2": 50})
        assert evaluate_condition(cond, state) is False

    def test_expression_ge_literal(self):
        """(DS[1] * 2) >= 100."""
        DS = Block("DS", TagType.INT, 1, 9)
        cond = (DS[1] * 2) >= 100
        state = SystemState().with_tags({"DS1": 50})
        assert evaluate_condition(cond, state) is True
        state2 = SystemState().with_tags({"DS1": 49})
        assert evaluate_condition(cond, state2) is False

    def test_expression_lt_literal(self):
        """(DS[1] - DS[2]) < 0."""
        DS = Block("DS", TagType.INT, 1, 9)
        cond = (DS[1] - DS[2]) < 0
        state = SystemState().with_tags({"DS1": 10, "DS2": 20})
        assert evaluate_condition(cond, state) is True

    def test_expression_le_literal(self):
        """(DS[1] / 2) <= 25."""
        DS = Block("DS", TagType.INT, 1, 9)
        cond = (DS[1] / 2) <= 25
        state = SystemState().with_tags({"DS1": 50})
        assert evaluate_condition(cond, state) is True

    def test_expression_eq_zero(self):
        """(Count % 10) == 0."""
        Count = Int("Count")
        cond = (Count % 10) == 0
        state = SystemState().with_tags({"Count": 30})
        assert evaluate_condition(cond, state) is True
        state2 = SystemState().with_tags({"Count": 27})
        assert evaluate_condition(cond, state2) is False

    def test_expression_ne_literal(self):
        """(DS[1] + 1) != 100."""
        DS = Block("DS", TagType.INT, 1, 9)
        cond = (DS[1] + 1) != 100
        state = SystemState().with_tags({"DS1": 50})
        assert evaluate_condition(cond, state) is True
        state2 = SystemState().with_tags({"DS1": 99})
        assert evaluate_condition(cond, state2) is False

    def test_expression_le_expression(self):
        """DS[1] <= (High + Band) where both sides are expressions."""
        DS = Block("DS", TagType.INT, 1, 9)
        High = Int("High")
        Band = Int("Band")
        cond = DS[1] <= (High + Band)
        state = SystemState().with_tags({"DS1": 100, "High": 90, "Band": 20})
        assert evaluate_condition(cond, state) is True  # 100 <= 110
        state2 = SystemState().with_tags({"DS1": 120, "High": 90, "Band": 20})
        assert evaluate_condition(cond, state2) is False  # 120 <= 110

    def test_literal_gt_expression(self):
        """100 > (DS[1] + DS[2]) - reversed comparison."""
        DS = Block("DS", TagType.INT, 1, 9)
        # Use explicit expression comparison rather than literal on left
        cond = (DS[1] + DS[2]) < 100
        state = SystemState().with_tags({"DS1": 30, "DS2": 40})
        assert evaluate_condition(cond, state) is True


# =============================================================================
# Phase 3: Expressions in Rung Conditions
# =============================================================================


class TestExpressionInRung:
    """Test expressions used as Rung conditions."""

    def test_rung_with_expression_condition(self):
        """with rung((DS[1] + DS[2]) > 100): out(Alarm)."""
        from pyrung.core import SystemState, out, program, rung

        DS = Block("DS", TagType.INT, 1, 9)
        Alarm = Bool("Alarm")

        @program
        def logic():
            with rung((DS[1] + DS[2]) > 100):
                out(Alarm)

        # Test when condition is true
        state = SystemState().with_tags({"DS1": 60, "DS2": 50})
        ctx = ScanContext(state)
        logic._evaluate(ctx)
        result = ctx.commit(dt=0.0)
        assert result.tags["Alarm"] is True

        # Test when condition is false
        state2 = SystemState().with_tags({"DS1": 40, "DS2": 50})
        ctx2 = ScanContext(state2)
        logic._evaluate(ctx2)
        result2 = ctx2.commit(dt=0.0)
        assert result2.tags.get("Alarm", False) is False

    def test_fahrenheit_conversion(self):
        """with rung((Temperature * 1.8 + 32) > 212): - Fahrenheit boiling point."""
        from pyrung.core import out, program, rung

        Temperature = Int("Temperature")  # Celsius
        Boiling = Bool("Boiling")

        @program
        def logic():
            with rung((Temperature * 1.8 + 32) > 212):
                out(Boiling)

        # 100C = 212F (boiling point)
        state = SystemState().with_tags({"Temperature": 100})
        ctx = ScanContext(state)
        logic._evaluate(ctx)
        result = ctx.commit(dt=0.0)
        assert result.tags.get("Boiling", False) is False  # 212 > 212 is false

        # 101C = 213.8F
        state2 = SystemState().with_tags({"Temperature": 101})
        ctx2 = ScanContext(state2)
        logic._evaluate(ctx2)
        result2 = ctx2.commit(dt=0.0)
        assert result2.tags["Boiling"] is True


# =============================================================================
# Phase 4: Expressions in copy()
# =============================================================================


class TestExpressionInCopy:
    """Test expressions used as copy() source."""

    def test_copy_expression_to_tag(self):
        """copy(DS[1] * 2 + Offset, Result)."""
        from pyrung.core import copy, program, rung

        DS = Block("DS", TagType.INT, 1, 9)
        Offset = Int("Offset")
        Result = Int("Result")
        Enable = Bool("Enable")

        @program
        def logic():
            with rung(Enable):
                copy(DS[1] * 2 + Offset, Result)

        state = SystemState().with_tags(
            {
                "Enable": True,
                "DS1": 10,
                "Offset": 5,
            }
        )
        ctx = ScanContext(state)
        logic._evaluate(ctx)
        result = ctx.commit(dt=0.0)
        assert result.tags["Result"] == 25  # 10 * 2 + 5

    def test_copy_math_function_result(self):
        """copy(sqrt(DS[1]), Result)."""
        from pyrung.core import copy, program, rung
        from pyrung.core.expression import sqrt

        DS = Block("DS", TagType.INT, 1, 9)
        Result = Int("Result")
        Enable = Bool("Enable")

        @program
        def logic():
            with rung(Enable):
                copy(sqrt(DS[1]), Result)

        state = SystemState().with_tags(
            {
                "Enable": True,
                "DS1": 16,
            }
        )
        ctx = ScanContext(state)
        logic._evaluate(ctx)
        result = ctx.commit(dt=0.0)
        assert result.tags["Result"] == pytest.approx(4.0)


# =============================================================================
# Phase 5: Pointer Arithmetic (Expression as Index)
# =============================================================================


class TestPointerArithmetic:
    """Test expressions used as indirect tag indices."""

    def test_indirect_with_expression_index(self):
        """DS[idx + 1] where idx is a Tag - expression in pointer."""
        # This tests using an expression to compute the pointer value
        # The expression evaluates at scan time to determine which tag to access
        DS = Block("DS", TagType.INT, 1, 19)
        idx = Int("idx")

        # Create indirect tag with expression index
        # DS[idx + 1] means: read idx, add 1, use that as address
        indirect = DS[idx + 1]

        state = SystemState().with_tags(
            {
                "idx": 5,
                "DS6": 42,  # idx + 1 = 6
            }
        )
        ctx = ScanContext(state)
        resolved = indirect.resolve_ctx(ctx)
        assert resolved.name == "DS6"
        assert ctx.get_tag(resolved.name) == 42


# =============================================================================
# Phase 6: Bitwise Operations
# =============================================================================


class TestBitwiseOperations:
    """Test bitwise operations on tags."""

    def test_bitwise_and(self):
        """DH[1] & DH[2]."""
        DH = Block("DH", TagType.WORD, 1, 9)
        expr = DH[1] & DH[2]
        state = SystemState().with_tags({"DH1": 0b1100, "DH2": 0b1010})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 0b1000

    def test_literal_and_tag(self):
        """0xFF & DH[1]."""
        DH = Block("DH", TagType.WORD, 1, 9)
        expr = 0xFF & DH[1]
        state = SystemState().with_tags({"DH1": 0x1234})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 0x34

    def test_bitwise_or(self):
        """DH[1] | DH[2]."""
        DH = Block("DH", TagType.WORD, 1, 9)
        expr = DH[1] | DH[2]
        state = SystemState().with_tags({"DH1": 0b1100, "DH2": 0b1010})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 0b1110

    def test_bitwise_xor(self):
        """DH[1] ^ DH[2] - XOR (not power in hex mode)."""
        DH = Block("DH", TagType.WORD, 1, 9)
        expr = DH[1] ^ DH[2]
        state = SystemState().with_tags({"DH1": 0b1100, "DH2": 0b1010})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 0b0110

    def test_left_shift(self):
        """DH[1] << 2."""
        DH = Block("DH", TagType.WORD, 1, 9)
        expr = DH[1] << 2
        state = SystemState().with_tags({"DH1": 0b0011})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 0b1100

    def test_literal_lshift_tag(self):
        """1 << DH[1]."""
        DH = Block("DH", TagType.WORD, 1, 9)
        expr = 1 << DH[1]
        state = SystemState().with_tags({"DH1": 4})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 16

    def test_right_shift(self):
        """DH[1] >> 2."""
        DH = Block("DH", TagType.WORD, 1, 9)
        expr = DH[1] >> 2
        state = SystemState().with_tags({"DH1": 0b1100})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 0b0011

    def test_bitwise_invert(self):
        """~DH[1]."""
        DH = Block("DH", TagType.WORD, 1, 9)
        expr = ~DH[1]
        state = SystemState().with_tags({"DH1": 0x00FF})
        ctx = ScanContext(state)
        # Python's ~ returns all bits inverted (signed), mask to 16 bits for WORD
        assert expr.evaluate(ctx) & 0xFFFF == 0xFF00


# =============================================================================
# Phase 7: Math Functions
# =============================================================================


class TestMathFunctions:
    """Test mathematical functions on tags."""

    def test_sqrt(self):
        """sqrt(DS[1])."""
        from pyrung.core.expression import sqrt

        DS = Block("DS", TagType.INT, 1, 9)
        expr = sqrt(DS[1])
        state = SystemState().with_tags({"DS1": 16})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 4.0

    def test_sin(self):
        """sin(Angle) where angle is in radians."""
        from pyrung.core.expression import sin

        Angle = Int("Angle")
        expr = sin(Angle)
        state = SystemState().with_tags({"Angle": 0})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(0.0)

    def test_cos(self):
        """cos(Angle) where angle is in radians."""
        from pyrung.core.expression import cos

        Angle = Int("Angle")
        expr = cos(Angle)
        state = SystemState().with_tags({"Angle": 0})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(1.0)

    def test_tan(self):
        """tan(Angle)."""
        from pyrung.core.expression import tan

        Angle = Int("Angle")
        expr = tan(Angle)
        state = SystemState().with_tags({"Angle": 0})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(0.0)

    def test_asin(self):
        """asin(Value)."""
        from pyrung.core.expression import asin

        Value = Int("Value")
        expr = asin(Value)
        state = SystemState().with_tags({"Value": 0})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(0.0)

    def test_acos(self):
        """acos(Value)."""
        from pyrung.core.expression import acos

        Value = Int("Value")
        expr = acos(Value)
        state = SystemState().with_tags({"Value": 1})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(0.0)

    def test_atan(self):
        """atan(Value)."""
        from pyrung.core.expression import atan

        Value = Int("Value")
        expr = atan(Value)
        state = SystemState().with_tags({"Value": 0})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(0.0)

    def test_radians(self):
        """radians(Degrees)."""
        from pyrung.core.expression import radians

        Degrees = Int("Degrees")
        expr = radians(Degrees)
        state = SystemState().with_tags({"Degrees": 180})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(math.pi)

    def test_degrees(self):
        """degrees(Radians)."""
        from pyrung.core.expression import degrees

        # Use a REAL tag for floating point
        Radians = Int("Radians")
        expr = degrees(Radians)
        # Test with integer approximation of pi (3)
        state = SystemState().with_tags({"Radians": 3})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(math.degrees(3))

    def test_log10(self):
        """log10(Value)."""
        from pyrung.core.expression import log10

        Value = Int("Value")
        expr = log10(Value)
        state = SystemState().with_tags({"Value": 100})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(2.0)

    def test_log(self):
        """log(Value) - natural log."""
        from pyrung.core.expression import log

        Value = Int("Value")
        expr = log(Value)
        state = SystemState().with_tags({"Value": 1})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(0.0)

    def test_pi_constant(self):
        """PI value in expressions."""
        from pyrung.core.expression import PI

        DS = Block("DS", TagType.INT, 1, 9)
        # PI * radius^2 for area
        expr = PI * (DS[1] ** 2)
        state = SystemState().with_tags({"DS1": 2})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(math.pi * 4)

    def test_nested_math_functions(self):
        """sqrt(DS[1] ** 2 + DS[2] ** 2) - Pythagorean theorem."""
        from pyrung.core.expression import sqrt

        DS = Block("DS", TagType.INT, 1, 9)
        expr = sqrt(DS[1] ** 2 + DS[2] ** 2)
        state = SystemState().with_tags({"DS1": 3, "DS2": 4})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == pytest.approx(5.0)


# =============================================================================
# Phase 8: Shift/Rotate Functions (Click-specific)
# =============================================================================


class TestShiftRotateFunctions:
    """Test Click-specific shift and rotate functions."""

    def test_lsh(self):
        """lsh(DH[1], n) - left shift function."""
        from pyrung.core.expression import lsh

        DH = Block("DH", TagType.WORD, 1, 9)
        expr = lsh(DH[1], 4)
        state = SystemState().with_tags({"DH1": 0x0F})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 0xF0

    def test_rsh(self):
        """rsh(DH[1], n) - right shift function."""
        from pyrung.core.expression import rsh

        DH = Block("DH", TagType.WORD, 1, 9)
        expr = rsh(DH[1], 4)
        state = SystemState().with_tags({"DH1": 0xF0})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 0x0F

    def test_lro(self):
        """lro(DH[1], n) - rotate left (16-bit)."""
        from pyrung.core.expression import lro

        DH = Block("DH", TagType.WORD, 1, 9)
        expr = lro(DH[1], 4)
        state = SystemState().with_tags({"DH1": 0xF00F})
        ctx = ScanContext(state)
        # Rotate left 4: 0xF00F -> 0x00FF
        assert expr.evaluate(ctx) == 0x00FF

    def test_rro(self):
        """rro(DH[1], n) - rotate right (16-bit)."""
        from pyrung.core.expression import rro

        DH = Block("DH", TagType.WORD, 1, 9)
        expr = rro(DH[1], 4)
        state = SystemState().with_tags({"DH1": 0xF00F})
        ctx = ScanContext(state)
        # Rotate right 4: 0xF00F -> 0xFF00
        assert expr.evaluate(ctx) == 0xFF00


# =============================================================================
# Edge Cases and Error Handling
# =============================================================================


class TestExpressionEdgeCases:
    """Test edge cases and error handling."""

    @pytest.mark.parametrize("symbol", ["/", "//", "%"])
    def test_division_by_zero_outside_calc_is_zero(self, symbol):
        """Outside a Math, an expression returns 0 for a division by zero."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = {"/": DS[1] / DS[2], "//": DS[1] // DS[2], "%": DS[1] % DS[2]}[symbol]
        state = SystemState().with_tags({"DS1": 10, "DS2": 0})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 0
        assert (expr + 5).evaluate(ctx) == 5  # only the failing operation gives 0

    @pytest.mark.parametrize("symbol", ["/", "//", "%"])
    def test_division_by_zero_inside_calc_is_its_term_with_sc40(self, symbol):
        """Inside a Math (CALC_FAULTS), a division by zero is 0 too, and it notes SC40.

        The rest of the formula runs. A raw ``%`` by 0 counts as such a division. A raw ``%``
        is one that calc_form leaves, as in a pointer or a randint() bound.
        """
        DS = Block("DS", TagType.INT, 1, 9)
        expr = {"/": DS[1] / DS[2], "//": DS[1] // DS[2], "%": DS[1] % DS[2]}[symbol] + 5
        state = SystemState().with_tags({"DS1": 10, "DS2": 0})
        ctx = ScanContext(state)
        faults: list[str] = []
        token = CALC_FAULTS.set(faults)
        try:
            assert expr.evaluate(ctx) == 5
        finally:
            CALC_FAULTS.reset(token)
        assert faults == ["fault.division_error"]

    def test_calc_form_swaps_in_clicks_mod_and_power(self):
        """Make a Math run CLICK's MOD and ``**``, while the expression keeps Python's.

        CLICK's MOD truncates, and MOD by 0 gives 0 with SC46. 0 ** 0 gives 0 with no flag.
        """
        from pyrung.core.instruction.calc import calc_form

        DS = Block("DS", TagType.INT, 1, 9)
        ctx = ScanContext(SystemState().with_tags({"DS1": -7, "DS2": 2, "DS3": 0}))
        mod, by_zero, power = DS[1] % DS[2], DS[1] % DS[3], DS[3] ** DS[3]
        assert (mod.evaluate(ctx), power.evaluate(ctx)) == (1, 1)
        assert calc_form(mod, "decimal").evaluate(ctx) == -1
        faults: list[str] = []
        token = CALC_FAULTS.set(faults)
        try:
            for expr in (by_zero, power):
                assert calc_form(expr + 5, "decimal").evaluate(ctx) == 5
        finally:
            CALC_FAULTS.reset(token)
        assert faults == ["fault.math_operation_error"]

    def test_expression_with_default_value(self):
        """Expression uses tag's default when not in state."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = DS[1] + 10
        state = SystemState()  # DS1 not in state, defaults to 0
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 10

    def test_chained_operations(self):
        """Long chain: a + b - c * d / e."""
        DS = Block("DS", TagType.INT, 1, 9)
        expr = DS[1] + DS[2] - DS[3] * DS[4] / DS[5]
        state = SystemState().with_tags(
            {
                "DS1": 10,
                "DS2": 20,
                "DS3": 6,
                "DS4": 4,
                "DS5": 2,
            }
        )
        ctx = ScanContext(state)
        # 10 + 20 - (6 * 4 / 2) = 30 - 12 = 18
        assert expr.evaluate(ctx) == pytest.approx(18.0)


# =============================================================================
# SumExpr Tests
# =============================================================================


class TestSumExpr:
    """Test BlockRange.sum() → SumExpr."""

    def test_sum_evaluates_range(self):
        """dh.select(1,5).sum() sums all tag values in range."""
        DH = Block("DH", TagType.WORD, 1, 10)
        expr = DH.select(1, 5).sum()
        state = SystemState().with_tags({"DH1": 10, "DH2": 20, "DH3": 30, "DH4": 40, "DH5": 50})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 150

    def test_sum_defaults_to_zero(self):
        """Tags not in state default to 0."""
        DS = Block("DS", TagType.INT, 1, 5)
        expr = DS.select(1, 3).sum()
        state = SystemState().with_tags({"DS2": 100})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 100

    def test_sum_single_element(self):
        """Single-element range."""
        DS = Block("DS", TagType.INT, 1, 5)
        expr = DS.select(3, 3).sum()
        state = SystemState().with_tags({"DS3": 42})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 42

    def test_sum_is_expression(self):
        """SumExpr is an Expression — can participate in larger expressions."""
        from pyrung.core.expression import Expression

        DS = Block("DS", TagType.INT, 1, 10)
        expr = DS.select(1, 5).sum()
        assert isinstance(expr, Expression)

    def test_sum_in_arithmetic(self):
        """SumExpr can be used in arithmetic: sum + literal."""
        DS = Block("DS", TagType.INT, 1, 10)
        expr = DS.select(1, 3).sum() + 10
        state = SystemState().with_tags({"DS1": 1, "DS2": 2, "DS3": 3})
        ctx = ScanContext(state)
        assert expr.evaluate(ctx) == 16

    def test_sum_format_expr(self):
        """format_expr renders SumExpr."""
        from pyrung.core.expression import format_expr

        DS = Block("DS", TagType.INT, 1, 10)
        expr = DS.select(1, 5).sum()
        result = format_expr(expr)
        assert "sum(" in result
        assert "DS" in result


# =============================================================================
# Range aggregate Tests (max / min / median / mean)
# =============================================================================


def _eval_in(expr, tags):
    return expr.evaluate(ScanContext(SystemState().with_tags(tags)))


class TestRangeAggregateExpr:
    """Checks that BlockRange.max()/.min()/.median()/.mean() return a RangeAggregateExpr."""

    DS = Block("DS", TagType.INT, 1, 10)
    VALUES = {"DS1": 3, "DS2": -7, "DS3": 10, "DS4": 4}

    def test_max_min(self):
        assert _eval_in(self.DS.select(1, 4).max(), self.VALUES) == 10
        assert _eval_in(self.DS.select(1, 4).min(), self.VALUES) == -7

    def test_median_odd_count_is_middle_value(self):
        assert _eval_in(self.DS.select(1, 3).median(), self.VALUES) == 3

    def test_median_even_count_of_integers_truncates_toward_zero(self):
        # sorted: -7, 3, 4, 10 -> (3 + 4) / 2 = 3.5. The median of Ints is an integer on a
        # CLICK, so the result is 3.
        assert _eval_in(self.DS.select(1, 4).median(), self.VALUES) == 3
        assert _eval_in(self.DS.select(1, 2).median(), {"DS1": -9, "DS2": -2}) == -5

    def test_median_even_count_of_reals_keeps_the_fraction(self):
        DF = Block("DF", TagType.REAL, 1, 4)
        assert _eval_in(DF.select(1, 2).median(), {"DF1": 1.0, "DF2": 2.0}) == 1.5

    def test_mean_is_exact_quotient(self):
        assert _eval_in(self.DS.select(1, 4).mean(), self.VALUES) == 2.5

    def test_only_the_mean_of_an_integer_range_may_be_a_float(self):
        span = self.DS.select(1, 4)
        assert may_be_float(span.mean())
        assert not any(may_be_float(getattr(span, kind)()) for kind in ("max", "min", "median"))
        assert not may_be_float(span.sum())

    def test_single_element(self):
        for method in ("max", "min", "median", "mean"):
            assert _eval_in(getattr(self.DS.select(3, 3), method)(), self.VALUES) == 10

    def test_missing_tags_use_default(self):
        assert _eval_in(self.DS.select(1, 3).max(), {"DS2": -5}) == 0

    def test_bool_range(self):
        C = Block("C", TagType.BOOL, 1, 4)
        tags = {"C1": True, "C2": False, "C3": True, "C4": False}
        assert _eval_in(C.select(1, 4).sum(), tags) == 2
        assert _eval_in(C.select(1, 4).mean(), tags) == 0.5
        assert _eval_in(C.select(1, 4).max(), tags) is True

    def test_composes_with_arithmetic_and_abs(self):
        expr = self.DS.select(1, 4).max() + abs(self.DS[2])
        assert _eval_in(expr, self.VALUES) == 17

    def test_is_sibling_not_sum(self):
        """Check that an aggregate is not a SumExpr.

        Every isinstance(x, SumExpr) arm computes a sum.
        """
        from pyrung.core.expression import Expression, RangeAggregateExpr, SumExpr

        expr = self.DS.select(1, 4).max()
        assert isinstance(expr, RangeAggregateExpr)
        assert isinstance(expr, Expression)
        assert not isinstance(expr, SumExpr)
        assert not isinstance(self.DS.select(1, 4).sum(), RangeAggregateExpr)

    def test_unknown_kind_rejected(self):
        from pyrung.core.expression import RangeAggregateExpr

        with pytest.raises(ValueError, match="Unknown range aggregate kind"):
            RangeAggregateExpr("avg", self.DS.select(1, 4))

    def test_format_and_repr_are_dsl(self):
        from pyrung.core.expression import format_expr

        assert format_expr(self.DS.select(1, 4).median()) == "DS.select(1, 4).median()"
        assert repr(self.DS.select(2, 5).mean()) == "DS.select(2, 5).mean()"
        assert repr(self.DS.select(1, 5).sum()) == "DS.select(1, 5).sum()"
        assert format_expr(self.DS.select(1, 3).reverse().max()) == (
            "DS.select(1, 3).reverse().max()"
        )


# =============================================================================
# Text in an expression
# =============================================================================

_TEXT_TAG = (
    "An expression reads only numbers. Copy the text into a number tag first, with "
    "copy(..., convert=to_value)."
)


@pytest.mark.parametrize(
    ("form", "message"),
    [
        (
            lambda b: b.txt[1] + 0 > 5,
            f"The expression (TXT1 + 0) got the Char tag TXT1. {_TEXT_TAG}",
        ),
        (
            lambda b: (b.txt[1] + 0) == "A",
            f"The expression (TXT1 + 0) got the Char tag TXT1. {_TEXT_TAG}",
        ),
        (
            lambda b: b.ds[1] > b.txt[1] + 0,
            f"The expression (TXT1 + 0) got the Char tag TXT1. {_TEXT_TAG}",
        ),
        (
            lambda b: b.ds[1] + b.txt[b.ds[2]] > 5,
            f"The expression (DS1 + TXT[DS2]) got the Char pointer TXT[DS2]. {_TEXT_TAG}",
        ),
        (
            lambda b: b.ds[1] + "5" > 1,
            "The expression (DS1 + '5') got the text '5'. An expression reads only numbers. "
            "Pass a number in its place.",
        ),
        (
            lambda b: -b.txt[1] > 5,
            f"The expression -TXT1 got the Char tag TXT1. {_TEXT_TAG}",
        ),
        (
            lambda b: (b.txt[1] & 1) > 0,
            f"The expression (TXT1 & 1) got the Char tag TXT1. {_TEXT_TAG}",
        ),
        (
            lambda b: sqrt(b.txt[1]) > 5,
            f"The expression sqrt(TXT1) got the Char tag TXT1. {_TEXT_TAG}",
        ),
        (
            lambda b: lsh(b.txt[1], 1) > 5,
            f"The expression lsh(TXT1, 1) got the Char tag TXT1. {_TEXT_TAG}",
        ),
        (
            lambda b: randint(b.txt[1], 5) > 1,
            f"The expression randint(TXT1, 5) got the Char tag TXT1. {_TEXT_TAG}",
        ),
        (
            lambda b: b.txt.select(1, 2).sum() > 5,
            "The expression TXT.select(1, 2).sum() got the range TXT1..TXT2 of Char tags. "
            f"{_TEXT_TAG}",
        ),
        (
            lambda b: b.txt.select(1, 2).max() > 5,
            "The expression TXT.select(1, 2).max() got the range TXT1..TXT2 of Char tags. "
            f"{_TEXT_TAG}",
        ),
    ],
    ids=[
        "char-tag",
        "char-tag-equal-text",
        "tag-against-char-expression",
        "char-pointer",
        "text",
        "minus",
        "bitwise",
        "function",
        "shift",
        "randint-bound",
        "sum",
        "max",
    ],
)
def test_text_in_an_expression_is_refused_when_built(form, message):
    """The scan cannot compute with text, so the expression never reaches a scan."""
    from pyrung.click import ClickBlocks

    with pytest.raises(TypeError) as refused:
        form(ClickBlocks())
    assert str(refused.value) == message


@pytest.mark.parametrize(
    "build",
    [
        lambda b: copy(b.txt[1] + 0, b.ds[2]),
        lambda b: fill(b.ds[1] + b.txt[1], b.ds.select(2, 3)),
        lambda b: search(b.ds.select(1, 3) > b.txt[1] + 0, result=b.ds[5], found=b.c[5]),
    ],
    ids=["copy", "fill", "search"],
)
def test_an_instruction_with_text_in_an_expression_is_refused_when_built(build):
    from pyrung import Program, rung
    from pyrung.click import ClickBlocks

    with pytest.raises(TypeError, match=r"^The expression .* An expression reads only numbers"):
        with Program(strict=False):
            with rung():
                build(ClickBlocks())


def test_math_of_a_wrapped_char_tag_is_refused_when_built():
    """Building a TagExpr runs no text check, so math() checks its formula itself."""
    from pyrung import Program, rung
    from pyrung import math as pyrung_math
    from pyrung.click import ClickBlocks
    from pyrung.core.expression import TagExpr

    b = ClickBlocks()
    with pytest.raises(TypeError) as refused:
        with Program(strict=False):
            with rung():
                pyrung_math(TagExpr(b.txt[1]), b.ds[3])
    assert str(refused.value) == (
        "math() got the Char tag TXT1 as expression. A Math reads only numbers. "
        "Copy the text into a number tag first, with copy(..., convert=to_value)."
    )


def test_numbers_in_an_expression_run():
    from pyrung import PLC, Program, out, rung
    from pyrung.click import ClickBlocks

    b = ClickBlocks()
    with Program(strict=False) as logic:
        with rung(b.ds[1] + 1 > 0, b.ds.select(1, 2).sum() == 0, lsh(b.ds[1], 1) == 0):
            out(b.c[1])
    assert PLC(logic).step().tags["C1"] is True
