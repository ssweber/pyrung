"""Expression and operand translation helpers for Click ladder export."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal, NoReturn, TypeGuard, assert_never

from laddercodec import Code
from pyclickplc.addresses import parse_address
from pyclickplc.banks import BANKS

from pyrung.click.capabilities import HEX_CONSTANT_BANKS
from pyrung.click.codegen._syntax import _text_pair_splits
from pyrung.click.codegen.formula import (
    BinaryOp,
    Call,
    Formula,
    Negate,
    Number,
    Plus,
    parse_with_unconfirmed_pairs,
)
from pyrung.click.tag_map._map import unmapped_tag_text
from pyrung.click.validation.findings import (
    CLK_COPY_WIDE_CONSTANT,
    CLK_IMMEDIATE_CONTEXT_NOT_ALLOWED,
    CLK_IMMEDIATE_EDGE_CONTACT_NOT_ALLOWED,
    CLK_INDIRECT_BLOCK_RANGE_NOT_ALLOWED,
    CLK_PTR_EXPR_NOT_ALLOWED,
    _bank_pointer_advice,
    _build_suggestion,
    immediate_coil_not_y_text,
    immediate_edge_text,
    immediate_misplaced_text,
    pointer_block_range_text,
    pointer_expression_text,
    pointer_offset_text,
    range_aggregate_advice,
    range_aggregate_problem,
    range_not_consecutive_text,
)
from pyrung.core.condition import (
    AllCondition,
    AnyCondition,
    BitCondition,
    CompareEq,
    CompareGe,
    CompareGt,
    CompareLe,
    CompareLt,
    CompareNe,
    Condition,
    FallingEdgeCondition,
    IndirectCompareEq,
    IndirectCompareGe,
    IndirectCompareGt,
    IndirectCompareLe,
    IndirectCompareLt,
    IndirectCompareNe,
    IntTruthyCondition,
    NormallyClosedCondition,
    RisingEdgeCondition,
    text_window_of,
)
from pyrung.core.copy_converters import CopyConverter
from pyrung.core.expression import (
    BinaryExpr,
    ExprCompare,
    Expression,
    LiteralExpr,
    MathFuncExpr,
    RandIntExpr,
    RangeAggregateExpr,
    ShiftFuncExpr,
    SumExpr,
    TagExpr,
    UnaryExpr,
)
from pyrung.core.instruction.operands import (
    Coil,
    ConstArg,
    ExprArg,
    PointerArg,
    PointerRangeArg,
    RangeArg,
    Span,
    TagArg,
    Value,
)
from pyrung.core.memory_block import BlockRange, IndirectBlockRange, IndirectExprRef, IndirectRef
from pyrung.core.storage import (
    BLANK_CHAR,
    char_to_byte,
    float32,
    holds_char,
    real_constant_digits,
)
from pyrung.core.tag import ImmediateRef, Tag, TagType
from pyrung.core.time_mode import TimeUnit
from pyrung.core.validation.render import operand_name

if TYPE_CHECKING:
    from pyrung.click.tag_map import TagMap
    from pyrung.click.validation.fields import Built

# Pre-built Click bank names that can be used directly as hardware prefixes
# in indirect addressing without an explicit TagMap block entry.
_CLICK_BANK_NAMES: frozenset[str] = frozenset(BANKS)

#: CLICK's ASCII-code constant for the TXT blank (NUL).  ``""`` writes no TXT.
BLANK_TEXT_CONSTANT = "$00"

#: CLICK's ASCII-code constant for a quote.  A quote on its own exports as this constant.
QUOTE_TEXT_CONSTANT = "$22"

# ---- Expression/condition operator maps ----
# Maps Python operator symbol → Click formula-pad symbol for binary expressions
_BINARY_OP_CLICK: dict[str, str] = {
    "+": " + ",
    "-": " - ",
    "*": " * ",
    "/": " / ",
    "//": "//",
    "%": " MOD ",
    "**": " ^ ",
    "&": " AND ",
    "|": " OR ",
    "^": " XOR ",
}

# Python math-function name → Click formula-pad name
_MATH_FUNC_CLICK_NAME: dict[str, str] = {
    "sqrt": "SQRT",
    "sin": "SIN",
    "cos": "COS",
    "tan": "TAN",
    "asin": "ASIN",
    "acos": "ACOS",
    "atan": "ATAN",
    "radians": "RAD",
    "degrees": "DEG",
    "log10": "LOG",
    "log": "LN",
}

#: Range aggregates: pyrung method name -> CLICK formula function.
_RANGE_AGGREGATE_CLICK_NAME: dict[str, str] = {
    "sum": "SUM",
    "max": "MAX",
    "min": "MIN",
    "median": "MDN",
    "mean": "AVG",
}


def _formula_call(name: str, *args: str) -> str:
    """Return CLICK's formula spelling ``NAME ( a , b )``.

    There are spaces around each paren and separator.  CLICK splits a formula's
    internal form on these spaces (``ABS( x )`` is a Math instruction error in
    CLICK v4).  A copy-back decodes to this spelling.
    """
    return f"{name} ( {' , '.join(args)} )"


#: The export writes pyrung's own text for a cell when every refusal of it has one of these
#: codes. Only the conformance build sets them, through :func:`_write_refused_cells`.
_REFUSED_CELLS_WRITTEN: ContextVar[frozenset[str]] = ContextVar(
    "_REFUSED_CELLS_WRITTEN", default=frozenset()
)


@contextmanager
def _write_refused_cells(codes: Iterable[str]) -> Iterator[None]:
    """Inside the block, write pyrung's own text for a cell when every refusal of it is in *codes*.

    The conformance suite pastes some refused Math formulas into a CLICK to record what
    the CLICK does with them. A user's export refuses these cells even under ``allow=``.
    """
    token = _REFUSED_CELLS_WRITTEN.set(frozenset(codes))
    try:
        yield
    finally:
        _REFUSED_CELLS_WRITTEN.reset(token)


_COMPARE_OPS: dict[type[Condition], str] = {
    CompareEq: "==",
    CompareNe: "!=",
    CompareLt: "<",
    CompareLe: "<=",
    CompareGt: ">",
    CompareGe: ">=",
    IndirectCompareEq: "==",
    IndirectCompareNe: "!=",
    IndirectCompareLt: "<",
    IndirectCompareLe: "<=",
    IndirectCompareGt: ">",
    IndirectCompareGe: ">=",
}


# ---- Translation mixin ----
class _TranslatorMixin:
    """Render contacts, operands, expressions, and condition fragments."""

    def _with_advice(self, message: str, code: str) -> str:
        """Return *message* followed by the advice that portability gives for *code*."""
        advice = _build_suggestion(code, None, self._tag_map)
        return f"{message} {advice}" if advice else message

    _tag_map: TagMap
    # How integer constants are spelled right now (see _hex_constants).
    # - None: decimal.
    # - "word": hex, for a Fill into a Word, with -32768..-1 written as its 16 bits.  Any other value outside 0..FFFFh is an export error, since no CLICK hex
    #   constant holds it.
    # - "copy": as "word", for a Copy into a Word.  A constant with a fraction is written
    #   as a REAL constant.  CLICK's Copy accepts it, and copy(1.5,DH1) stores 1.
    # - "math": as "word", for a hex Math.  CLICK's formula check refuses a constant such as
    #   1Eh, so that is an export error.
    # - "exact": hex.  A value outside 0..FFFFh is an export error.
    # A Copy or Fill writes a decimal integer for a value whose hex spelling holds an E.
    # CLICK is recorded reading Eh as the REAL 0.0 and 1Eh as 1.0.  No other spelling with
    # an E is on record, so every one is written in decimal.
    _hex_constant_mode: Literal["word", "copy", "math", "exact"] | None = None
    # True while an export runs without validation (see _cell_text).
    _rough: bool = False
    # True while the export renders a Math formula (see _math_formula_constants).
    _in_math_formula: bool = False

    @contextmanager
    def _math_formula_constants(self) -> Iterator[None]:
        """Spell the real constants rendered inside the block as a CLICK Math keeps them.

        See :func:`math_real_literal`.
        """
        previous = self._in_math_formula
        self._in_math_formula = True
        try:
            yield
        finally:
            self._in_math_formula = previous

    @contextmanager
    def _hex_constants(
        self, mode: Literal["word", "copy", "math", "exact"] | None
    ) -> Iterator[None]:
        """Spell the integer constants rendered inside the block in CLICK hex.

        CLICK appends ``h`` to digits typed into a hex Math, so ``255`` becomes
        ``255h``, which is 0x255.  A compare refuses a bare decimal (OBJ-007).  A
        Copy or Fill reads a bare number as a decimal integer and keeps ``h`` for
        hex.  pyrung literals stay decimal, so pyrung ``255`` exports as ``FFh``.
        A Copy or Fill constant whose hex holds an E is written in decimal.
        """
        previous = self._hex_constant_mode
        self._hex_constant_mode = mode
        try:
            yield
        finally:
            self._hex_constant_mode = previous

    @staticmethod
    def _is_hex_bank_operand(rendered: str) -> bool:
        """Return True when a rendered operand is in a hex bank.

        ``DH1``, ``DH1..DH4`` and ``DH[DS1]`` are such operands.
        """
        match = re.match(r"[A-Za-z]+", rendered)
        return match is not None and match.group(0).upper() in HEX_CONSTANT_BANKS

    def _render_number(self, value: int | float, *, path: str, source: Any) -> str:
        """Spell an int or float constant the way CLICK writes it."""
        mode = self._hex_constant_mode
        # A compare constant has no validation code, so only the other modes name one.
        wide_code = (
            ""
            if mode == "exact"
            else f"{Code.MATH_CONSTANT_OUT_OF_RANGE if mode == 'math' else CLK_COPY_WIDE_CONSTANT}: "
        )
        fraction_code = f"{Code.MATH_CONSTANT_KIND}: " if mode == "math" else wide_code
        if mode == "copy" and isinstance(value, float) and not value.is_integer():
            # A CLICK was read storing 1.5 as 1 and -1.5 as FFFFh in a Word.  No one has
            # read a CLICK store a fraction outside 16 bits, so the export refuses one.
            if not -0x8000 <= value <= 0xFFFF:
                self._raise_issue(
                    path=path,
                    message=(
                        f"{wide_code}Constant {value!r} does not fit in 16 "
                        "bits. Copy a value from "
                        "-32768 to 65535 into a Word."
                    ),
                    source=source,
                )
            mode = None
        if mode is not None:
            if isinstance(value, float):
                if not value.is_integer():
                    self._raise_issue(
                        path=path,
                        message=(
                            f"{fraction_code}Constant {value!r} is not an integer; CLICK hex constants "
                            "are whole 16-bit values (0h..FFFFh)."
                        ),
                        source=source,
                    )
                value = int(value)
            if mode == "exact" and not 0 <= value <= 0xFFFF:
                self._raise_issue(
                    path=path,
                    message=(
                        f"Constant {value} is outside 0..65535; CLICK hex constants "
                        "are 0h..FFFFh, so this compare cannot be written in CLICK."
                    ),
                    source=source,
                )
            if mode in ("word", "copy", "math") and not -0x8000 <= value <= 0xFFFF:
                self._raise_issue(
                    path=path,
                    message=(
                        f"{wide_code}Constant {value} does not fit in 16 bits. A CLICK hex constant is "
                        "0h..FFFFh, so this cannot be written in CLICK."
                    ),
                    source=source,
                )
            # Write it unpadded, as CLICK's Math normalizes it (000Ah -> Ah).  Copy and
            # Compare keep either spelling.
            text = f"{value & 0xFFFF:X}h"
            if mode == "math" and _math_reads_hex_as_real(text):
                self._raise_issue(
                    path=path,
                    message=(
                        f"{Code.MATH_INVALID_TOKEN}: Constant {value} is written {text} in a hex "
                        "Math, and CLICK reads the digits before the E as a real number. Copy "
                        "the value into a DH, and use that DH in the formula."
                    ),
                    source=source,
                )
            if mode in ("word", "copy") and _COPY_HEX_AS_REAL.match(text):
                # CLICK stores Eh as the REAL 0.0 and 1Eh as 1.0.  A bare decimal integer
                # is read as a decimal, so it holds the same value.
                return str(value & 0xFFFF)
            return text
        if isinstance(value, float):
            text = math_real_literal(value) if self._in_math_formula else click_real_literal(value)
            if text is None:
                self._raise_issue(
                    path=path,
                    message=(
                        f"REAL constant {value!r} is not representable in CLICK "
                        "(finite values within +/-3.4028235E+38 only)."
                    ),
                    source=source,
                )
            return text
        return str(value)

    if TYPE_CHECKING:

        def _fn(self, name: str, *args: str, **kwargs: str) -> str: ...
        def _raise_issue(self, *, path: str, message: str, source: Any) -> NoReturn: ...
        def _render_block_run(self, span: BlockRange, *, path: str, instruction: Any) -> str: ...

    def _cell_text(self, built: Built, *, path: str, source: Any) -> str:
        """Return the CSV text of the cell that laddercodec built.

        If laddercodec built no object, only an export that skips the checks writes
        pyrung's own text, because validation reads its rows. A checked export refuses the
        cell even under allow=, so it never writes a cell that CLICK cannot paste. The
        conformance build is the one exception (see :func:`_write_refused_cells`).
        """
        if built.cell is not None:
            return built.cell.to_csv()
        if self._rough:
            return built.rough()
        written = _REFUSED_CELLS_WRITTEN.get()
        if built.refusals and {str(r.code) for r in built.refusals} <= written:
            return built.rough()
        message = f"Could not write {built.rough()}: {built.error}"
        self._raise_issue(path=path, message=message, source=source)

    def _condition_leaf_token(self, condition: Condition, *, path: str) -> str:
        from pyrung.click.validation.families.contacts import contact_cell

        built = contact_cell(condition, self, path=path)
        return self._cell_text(built, path=path, source=condition)

    def _condition_leaf_fields(self, condition: Condition, *, path: str) -> dict[str, Any]:
        """Return the fields of laddercodec's Contact or CompareContact for *condition*.

        A compare's fields hold ``op``. Raise ``_RenderError`` for a leaf that the export refuses.
        """
        if isinstance(condition, (BitCondition, NormallyClosedCondition)):
            kind = "no" if isinstance(condition, BitCondition) else "nc"
            value = condition.tag
            if not isinstance(value, ImmediateRef):
                operand = self._render_operand(value, path=f"{path}.tag", source=condition)
                return {"operand": operand, "kind": kind}
            tag = self._require_tag(
                value.value,
                path=f"{path}.tag",
                source=condition,
                message="Immediate contact requires a Tag operand.",
            )
            operand = self._resolve_tag(tag, path=f"{path}.tag.value", source=condition)
            return {"operand": operand, "kind": kind, "immediate": True}
        if isinstance(condition, (RisingEdgeCondition, FallingEdgeCondition)):
            tag = self._require_non_immediate_tag(
                condition.tag,
                path=f"{path}.tag",
                source=condition,
                message=self._with_advice(
                    immediate_edge_text(), CLK_IMMEDIATE_EDGE_CONTACT_NOT_ALLOWED
                ),
            )
            kind = "rise" if isinstance(condition, RisingEdgeCondition) else "fall"
            operand = self._resolve_tag(tag, path=f"{path}.tag", source=condition)
            return {"operand": operand, "kind": kind}
        if isinstance(condition, IntTruthyCondition):
            left = self._resolve_tag(condition.tag, path=f"{path}.tag", source=condition)
            zero = "0h" if self._is_hex_bank_operand(left) else "0"
            return {"op": "!=", "left": left, "right": zero}

        if isinstance(condition, ExprCompare):
            left = self._render_expression(condition.left, path=f"{path}.left", source=condition)
            with self._hex_constants("exact" if self._is_hex_bank_operand(left) else None):
                right = self._render_expression(
                    condition.right,
                    path=f"{path}.right",
                    source=condition,
                )
            if text_pair_reads_two_ways(f"{left}{condition.symbol}{right}"):
                # The export refuses it even when the finding is allowed, so the CSV always
                # reads back.
                self._raise_issue(
                    path=path,
                    message=(
                        f"invalid-text-constant: {left}{condition.symbol}{right} compares two "
                        f"texts, and the CSV reads it as two different compares. {TEXT_PAIR_ADVICE}"
                    ),
                    source=condition,
                )
            return {"op": condition.symbol, "left": left, "right": right}

        compare_op = _COMPARE_OPS.get(type(condition))
        if compare_op is not None:
            if isinstance(
                condition,
                (
                    CompareEq,
                    CompareNe,
                    CompareLt,
                    CompareLe,
                    CompareGt,
                    CompareGe,
                ),
            ):
                left = self._resolve_tag(condition.tag, path=f"{path}.left", source=condition)
                with self._hex_constants("exact" if self._is_hex_bank_operand(left) else None):
                    right = self._render_condition_value(
                        condition.value,
                        path=f"{path}.right",
                        source=condition,
                    )
                return {"op": compare_op, "left": left, "right": right}

            if isinstance(
                condition,
                (
                    IndirectCompareEq,
                    IndirectCompareNe,
                    IndirectCompareLt,
                    IndirectCompareLe,
                    IndirectCompareGt,
                    IndirectCompareGe,
                ),
            ):
                # ``_render_operand`` renders ``block[pointer]`` and rejects
                # ``block[expr]``, which CLICK cannot address.
                left = self._render_operand(
                    condition.indirect_ref,
                    path=f"{path}.left",
                    source=condition,
                )
                with self._hex_constants("exact" if self._is_hex_bank_operand(left) else None):
                    right = self._render_condition_value(
                        condition.value,
                        path=f"{path}.right",
                        source=condition,
                    )
                return {"op": compare_op, "left": left, "right": right}

        self._raise_issue(
            path=path,
            message=f"Unsupported condition type: {type(condition).__name__}.",
            source=condition,
        )

    def _render_condition_value(self, value: Any, *, path: str, source: Any) -> str:
        if isinstance(value, Condition):
            self._raise_issue(
                path=path,
                message=(
                    "One side of this comparison is a condition. Compare against a tag or a "
                    "constant."
                ),
                source=source,
            )
        return self._render_operand(value, path=path, source=source)

    def _render_operand(
        self,
        value: Any,
        *,
        path: str,
        source: Any,
    ) -> str:
        if isinstance(value, ImmediateRef):
            self._raise_issue(
                path=path,
                message=self._with_advice(
                    immediate_misplaced_text(), CLK_IMMEDIATE_CONTEXT_NOT_ALLOWED
                ),
                source=source,
            )
        if isinstance(value, Tag):
            return self._resolve_tag(value, path=path, source=source)
        if isinstance(value, BlockRange):
            return self._render_block_range(value, path=path, source=source)
        if isinstance(value, IndirectRef):
            return self._render_indirect_ref(value, path=path, source=source)
        if isinstance(value, IndirectExprRef):
            self._raise_issue(
                path=path,
                message=self._with_advice(pointer_expression_text(), CLK_PTR_EXPR_NOT_ALLOWED),
                source=source,
            )
        if isinstance(value, IndirectBlockRange):
            self._raise_issue(
                path=path,
                message=self._with_advice(
                    pointer_block_range_text(), CLK_INDIRECT_BLOCK_RANGE_NOT_ALLOWED
                ),
                source=source,
            )
        if isinstance(value, Expression):
            return self._render_expression(value, path=path, source=source)
        return self._render_constant(value, path=path, source=source)

    def _render_arg(self, arg: Value | Span, *, path: str, source: Any) -> str:
        """Return an instruction's operand as the export writes it, and refuse ``immediate()``.

        Only a coil's target takes ``immediate()``, and :meth:`_render_immediate_coil` renders it.
        """
        match arg:
            case TagArg(immediate=True) | RangeArg(immediate=True):
                self._raise_issue(
                    path=path,
                    message=self._with_advice(
                        immediate_misplaced_text(), CLK_IMMEDIATE_CONTEXT_NOT_ALLOWED
                    ),
                    source=source,
                )
            case TagArg(tag=tag):
                return self._resolve_tag(tag, path=path, source=source)
            case RangeArg(span=span):
                return self._render_block_range(span, path=path, source=source)
            case PointerArg(ref=IndirectRef() as ref):
                return self._render_indirect_ref(ref, path=path, source=source)
            case PointerArg():
                self._raise_issue(
                    path=path,
                    message=self._with_advice(pointer_expression_text(), CLK_PTR_EXPR_NOT_ALLOWED),
                    source=source,
                )
            case PointerRangeArg():
                self._raise_issue(
                    path=path,
                    message=self._with_advice(
                        pointer_block_range_text(), CLK_INDIRECT_BLOCK_RANGE_NOT_ALLOWED
                    ),
                    source=source,
                )
            case ExprArg(expr=expr):
                return self._render_expression(expr, path=path, source=source)
            case ConstArg(value=value):
                return self._render_constant(value, path=path, source=source)
            case _:
                assert_never(arg)

    def _render_constant(self, value: Any, *, path: str, source: Any) -> str:
        """Return a constant, a time unit or a list of operands as the export writes it."""
        if isinstance(value, CopyConverter):
            self._raise_issue(
                path=path,
                message=(
                    "A converter such as to_text() is an operand here. Pass it as the "
                    "convert= argument of copy()."
                ),
                source=source,
            )
        if isinstance(value, TimeUnit):
            return value.name
        if isinstance(value, str):
            return self._render_text(value, path=path, source=source)
        if isinstance(value, bool):
            return _bool_bit(value)
        if value is None:
            return "none"
        if isinstance(value, (int, float)):
            return self._render_number(value, path=path, source=source)
        if isinstance(value, tuple | list):
            return self._render_sequence(value, path=path, source=source)
        self._raise_issue(
            path=path,
            message=f"Unsupported operand type: {type(value).__name__}.",
            source=source,
        )

    @staticmethod
    def _quote_as_typed(source: Any) -> bool:
        """Return True if the instruction or condition *source* keeps a quote in text as typed."""
        return type(source).__name__ in ("CopyInstruction", "SearchInstruction") or (
            type(source) in _COMPARE_OPS or isinstance(source, ExprCompare)
        )

    def _render_text(self, value: str, *, path: str, source: Any) -> str:
        """Return a text constant as CLICK spells it.  The blank character is ``$00``.

        A TXT blank is NUL.  A quoted CLICK text constant writes one TXT per
        character, so ``""`` writes nothing (and compares equal to anything).
        ``$00``, CLICK's ASCII-code constant, is the one-character NUL.  A raw
        NUL inside quotes would end the constant early.  pyrung's ``""`` is the
        blank too (a CHAR stores it as NUL), so it exports the same way.

        CLICK's editor accepts a quote in the text of a Copy, a Search and a comparison, and
        keeps it as typed with no escape. So a text with a quote exports between plain outer
        quotes. Only a Copy has been seen saved as typed on a CLICK. The editor accepts a quote
        in a Search and a comparison, but no one has checked what it saves. The export refuses
        a quote among other characters in a Fill. A quote on its own exports as ``$22``.
        """
        if value in ("", BLANK_CHAR):
            return BLANK_TEXT_CONSTANT
        if value == '"':
            return QUOTE_TEXT_CONSTANT
        if '"' in value and not self._quote_as_typed(source):
            self._raise_issue(
                path=path,
                message=(
                    f"Text constant {value!r} holds a quote among other characters, "
                    "which the CLICK export can't write. Write the text without the "
                    f"quote. A quote on its own exports as {QUOTE_TEXT_CONSTANT}."
                ),
                source=source,
            )
        if BLANK_CHAR in value:
            self._raise_issue(
                path=path,
                message=(
                    f"Text constant {value!r} holds a NUL, which ends a CLICK text "
                    "constant. Write the blank character on its own (it exports "
                    f"as {BLANK_TEXT_CONSTANT})."
                ),
                source=source,
            )
        return text_constant_token(value)

    def _render_immediate_coil(self, target: Coil, *, path: str, source: Any) -> str:
        """Return the address or range inside a coil's ``immediate()``, and refuse one not in Y."""
        match target:
            case TagArg(tag=tag):
                address = self._resolve_tag(tag, path=f"{path}.value", source=source)
                parsed = _parse_display_address(address)
                if parsed is None or parsed[0] != "Y":
                    self._raise_issue(
                        path=path,
                        message=immediate_coil_not_y_text(address),
                        source=source,
                    )
                return address
            case RangeArg(span=span):
                addresses = [
                    self._resolve_tag(tag, path=f"{path}.value[{idx}]", source=source)
                    for idx, tag in enumerate(span.tags())
                ]
                if not addresses:
                    self._raise_issue(
                        path=path,
                        message="Immediate coil range cannot be empty.",
                        source=source,
                    )
                for address in addresses:
                    parsed = _parse_display_address(address)
                    if parsed is None or parsed[0] != "Y":
                        self._raise_issue(
                            path=path,
                            message=immediate_coil_not_y_text(address),
                            source=source,
                        )
                # CLICK has no list form, so a range with a gap is refused even under allow=.
                return self._render_block_run(span, path=path, instruction=source)
            case _:
                assert_never(target)

    def _render_zero_minus(self, negation: UnaryExpr, *, path: str, source: Any) -> str:
        """Return ``-DS2`` inside a formula as ``( 0 - DS2 )``.

        CLICK accepts a leading ``- DS1``.  It refuses a minus on an operand anywhere
        later, even when typed (``DS1 * ( - DS2 )``).  ``DS1 * ( 0 - DS2 )`` passes.
        """
        operand = negation.operand
        inner = self._render_expression(operand, path=f"{path}.operand", source=source)
        if isinstance(operand, BinaryExpr):
            inner = f"( {inner} )"
        zero = self._render_number(0, path=path, source=source)
        return f"( {zero} - {inner} )"

    def _render_formula(self, arg: Value | Span, *, hex_mode: bool, path: str, source: Any) -> str:
        """Return a Math formula, with a leading minus sign in hex mode kept as CLICK shows it.

        The export brackets every operation, so a CLICK never chooses an order. CLICK refuses
        a minus sign after an operator or a bracket, so the export writes a negated operand as
        ``( 0h - x )``. In hex mode, when the first operand of the formula is negated, the
        export also writes the formula with that minus sign and with no brackets around the
        chain of left operands, such as ``- DH1 MOD DH2 MOD DH3``. It keeps that text when
        every pair of operators in it has an order that a CLICK reading has confirmed, and
        CLICK's order reads it back as the bracketed formula. Otherwise it writes
        ``( 0h - x )``.
        """
        plain = self._render_arg(arg, path=path, source=source)
        if not (hex_mode and isinstance(arg, ExprArg) and _leading_negation(arg.expr)):
            return plain
        candidate = self._render_expression(arg.expr, path=path, source=source, leading=True)
        try:
            tree, unconfirmed = parse_with_unconfirmed_pairs(candidate, hex_mode=hex_mode)
            want, _ = parse_with_unconfirmed_pairs(plain, hex_mode=hex_mode)
        except ValueError:
            return plain
        if not unconfirmed and _as_zero_minus(tree) == _as_zero_minus(want):
            return candidate
        return plain

    def _render_expression(
        self, expression: Expression, *, path: str, source: Any, leading: bool = False
    ) -> str:
        if isinstance(expression, TagExpr):
            return self._resolve_tag(expression.tag, path=path, source=source)
        if isinstance(expression, LiteralExpr):
            if isinstance(expression.value, bool):
                if self._hex_constant_mode == "math":
                    # A hex Math refuses a bare digit, so True is written as 1h.
                    return self._render_number(int(expression.value), path=path, source=source)
                return _bool_bit(expression.value)
            if isinstance(expression.value, (int, float)):
                return self._render_number(expression.value, path=path, source=source)
            if isinstance(expression.value, str):
                return self._render_text(expression.value, path=path, source=source)
            return repr(expression.value)
        if isinstance(expression, RandIntExpr):
            lo = self._render_expression(expression.lo, path=f"{path}.lo", source=source)
            hi = self._render_expression(expression.hi, path=f"{path}.hi", source=source)
            return _formula_call("RAND", lo, hi)
        if isinstance(expression, ShiftFuncExpr):
            click_name = expression.name.upper()
            val = self._render_expression(expression.value, path=f"{path}.value", source=source)
            cnt = self._render_expression(expression.count, path=f"{path}.count", source=source)
            return _formula_call(click_name, val, cnt)
        if isinstance(expression, MathFuncExpr):
            click_name = _MATH_FUNC_CLICK_NAME.get(expression.name, expression.name.upper())
            return _formula_call(
                click_name,
                self._render_expression(expression.operand, path=f"{path}.operand", source=source),
            )
        if isinstance(expression, UnaryExpr):
            inner = self._render_expression(
                expression.operand, path=f"{path}.operand", source=source
            )
            if expression.symbol == "abs":
                return _formula_call("ABS", inner)
            if isinstance(expression.operand, BinaryExpr):
                return f"{expression.symbol} ( {inner} )"
            if expression.symbol in ("-", "+"):
                # CLICK's editor redisplays -DS1 as - DS1, and +DH401 as + DH401 (round b22).
                return f"{expression.symbol} {inner}"
            return f"{expression.symbol}{inner}"
        if isinstance(expression, BinaryExpr):
            # << and >> map to Click shift functions
            if expression.symbol in ("<<", ">>"):
                click_name = "LSH" if expression.symbol == "<<" else "RSH"
                val = self._render_expression(expression.left, path=f"{path}.left", source=source)
                cnt = self._render_expression(expression.right, path=f"{path}.right", source=source)
                return _formula_call(click_name, val, cnt)
            symbol = _BINARY_OP_CLICK[expression.symbol]
            # With *leading*, the chain of left operands is written without brackets, so that
            # its first operand keeps its minus sign.
            chain = leading and _is_operation(expression.left)
            left = self._render_expression(
                expression.left, path=f"{path}.left", source=source, leading=chain
            )
            right = self._render_expression(expression.right, path=f"{path}.right", source=source)
            if _is_negation(expression.left) and not leading:
                left = self._render_zero_minus(expression.left, path=f"{path}.left", source=source)
            elif isinstance(expression.left, BinaryExpr) and not chain:
                left = f"( {left} )"
            if _is_negation(expression.right):
                right = self._render_zero_minus(
                    expression.right, path=f"{path}.right", source=source
                )
            elif isinstance(expression.right, BinaryExpr) or right.startswith("-"):
                # CLICK refuses a sign straight after an operator (DS1 + -5),
                # but takes it in parentheses (DS1 + ( -5 )).
                right = f"( {right} )"
            return f"{left}{symbol}{right}"
        if isinstance(expression, SumExpr):
            return self._render_range_aggregate("sum", expression.block_range, path, source)
        if isinstance(expression, RangeAggregateExpr):
            return self._render_range_aggregate(
                expression.kind, expression.block_range, path, source
            )
        self._raise_issue(
            path=path,
            message=f"Unsupported expression type: {type(expression).__name__}.",
            source=source,
        )

    def _render_range_aggregate(self, kind: str, br: Any, path: str, source: Any) -> str:
        """Return ``SUM ( DS1 : DS10 )`` or its MAX, MIN, MDN or AVG form.  Bit banks pass as-is.

        CLICK reads every address from the first to the last.  The export refuses a range
        that is not one ascending run in one bank, even when its code is allowed.
        Otherwise CLICK would read registers that the program does not name.
        """
        tags = br.tags()
        addresses = [
            self._resolve_tag(tag, path=f"{path}.block_range[{index}]", source=source)
            for index, tag in enumerate(tags)
        ]
        judged = range_aggregate_problem(
            operand_name(br),
            [tag.name for tag in tags],
            addresses,
            reversed_order=bool(getattr(br, "reverse_order", False)),
        )
        if judged is not None:
            code, problem = judged
            self._raise_issue(
                path=path,
                message=(
                    f"{code}: {range_not_consecutive_text([problem])} "
                    f"{range_aggregate_advice(problem)}"
                ),
                source=source,
            )
        return _formula_call(_RANGE_AGGREGATE_CLICK_NAME[kind], f"{addresses[0]} : {addresses[-1]}")

    def _render_condition_sequence(self, values: tuple[Any, ...], *, path: str, source: Any) -> str:
        rendered: list[str] = []
        for index, value in enumerate(values):
            if value is None:
                rendered.append("None")
                continue
            rendered.append(
                self._render_condition_inline(value, path=f"{path}[{index}]", source=source)
            )
        return f"[{','.join(rendered)}]"

    def _render_condition_inline(self, value: Any, *, path: str, source: Any) -> str:
        if isinstance(value, Condition):
            value = text_window_of(value)
        if isinstance(value, AllCondition):
            return self._fn(
                "all",
                *(
                    self._render_condition_inline(c, path=path, source=source)
                    for c in value.conditions
                ),
            )
        if isinstance(value, AnyCondition):
            return self._fn(
                "any",
                *(
                    self._render_condition_inline(c, path=path, source=source)
                    for c in value.conditions
                ),
            )
        if isinstance(value, Condition):
            from pyrung.click.validation.families.contacts import pyrung_text

            return pyrung_text(self._condition_leaf_fields(value, path=path))
        self._raise_issue(
            path=path,
            message=f"Expected condition, got {type(value).__name__}.",
            source=source,
        )

    def _render_pattern(self, pattern: tuple[tuple[bool, ...], ...]) -> str:
        rows: list[str] = []
        for row in pattern:
            rows.append(f"[{','.join(_bool_bit(cell) for cell in row)}]")
        return f"[{','.join(rows)}]"

    def _render_sequence(self, values: Any, *, path: str, source: Any) -> str:
        rendered: list[str] = []
        for index, value in enumerate(values):
            if value is None:
                rendered.append("None")
                continue
            rendered.append(self._render_operand(value, path=f"{path}[{index}]", source=source))
        return f"[{','.join(rendered)}]"

    def _render_shift_range(self, bit_range: Span, *, path: str, source: Any) -> str:
        """Return a shift range.  A reversed one is ``C1018..C1011`` (end below start).

        CLICK stores the shift register's start and end as separate fields and
        shifts from start toward end.  An ending address lower than the
        starting one therefore shifts downward.  pyrung spells that ``.reverse()``.
        """
        match bit_range:
            case RangeArg(span=span, immediate=False):
                addresses = [
                    self._resolve_tag(tag, path=f"{path}[{index}]", source=source)
                    for index, tag in enumerate(span.tags())
                ]
                descending = _compact_contiguous_range(addresses[::-1])
                if len(addresses) > 1 and descending is not None:
                    return f"{addresses[0]}..{addresses[-1]}"
                # CLICK has no list form, so a scattered range is refused even under allow=.
                return self._render_block_run(span, path=path, instruction=source)
            case RangeArg() | PointerRangeArg():
                return self._render_arg(bit_range, path=path, source=source)
            case _:
                assert_never(bit_range)

    def _render_block_range(self, block_range: BlockRange, *, path: str, source: Any) -> str:
        tags = block_range.tags()
        addresses = [
            self._resolve_tag(tag, path=f"{path}[{index}]", source=source)
            for index, tag in enumerate(tags)
        ]
        if not addresses:
            return "[]"
        compact = _compact_contiguous_range(addresses)
        if compact is not None:
            return compact
        return f"[{','.join(addresses)}]"

    def _render_indirect_ref(self, indirect: IndirectRef, *, path: str, source: Any) -> str:
        entry = self._tag_map._block_entry_by_name(indirect.block.name)

        if entry is not None:
            try:
                offset = self._tag_map._offset_for(entry.logical)
            except Exception:
                self._raise_issue(
                    path=path,
                    message=(
                        f"A pointer cannot address block {indirect.block.name!r} in CLICK, "
                        "because its slots do not map to consecutive CLICK addresses. Map the "
                        "block to one unbroken CLICK range."
                    ),
                    source=source,
                )

            sample_logical = entry.logical_addresses[0]
            hardware_addr = self._tag_map.resolve(entry.logical, sample_logical)
            parsed_hardware = _parse_display_address(hardware_addr)
            if not isinstance(parsed_hardware, tuple):
                self._raise_issue(
                    path=path,
                    message=f"Unable to parse hardware bank from {hardware_addr!r}.",
                    source=source,
                )
            bank, _ = parsed_hardware
        else:
            # Unmapped block — accept pre-built Click banks (DS, DD, DH, …)
            # directly.  Their block name IS the hardware bank prefix and
            # the addressing is identity (offset 0).
            if indirect.block.name not in _CLICK_BANK_NAMES:
                self._raise_issue(
                    path=path,
                    message=(
                        f"Block {indirect.block.name!r} has no CLICK address. Map it in your "
                        "TagMap."
                    ),
                    source=source,
                )
            bank = indirect.block.name
            offset = 0

        pointer = self._resolve_tag(indirect.pointer, path=f"{path}.pointer", source=source)
        if offset != 0:
            advice = _bank_pointer_advice(
                indirect.block.name,
                indirect.pointer.name,
                self._tag_map,
                dest=path.endswith((".dest", ".target")),
            )
            self._raise_issue(
                path=path,
                message=(
                    "CLK_PTR_BLOCK_OFFSET: "
                    f"{pointer_offset_text(indirect.block.name, indirect.pointer.name, offset)} "
                    f"{advice}"
                ),
                source=source,
            )
        return f"{bank}[{pointer}]"

    def _require_compact_range(
        self,
        compact: str | None,
        *,
        path: str,
        source: Any,
        message: str,
    ) -> str:
        if not isinstance(compact, str):
            self._raise_issue(path=path, message=message, source=source)
        return compact

    def _require_tag(self, value: Any, *, path: str, source: Any, message: str) -> Tag:
        if not isinstance(value, Tag):
            self._raise_issue(path=path, message=message, source=source)
        return value

    def _require_non_immediate_tag(
        self,
        value: Tag | ImmediateRef,
        *,
        path: str,
        source: Any,
        message: str,
    ) -> Tag:
        if isinstance(value, ImmediateRef):
            self._raise_issue(path=path, message=message, source=source)
        return self._require_tag(value, path=path, source=source, message=message)

    def _resolve_tag(self, tag: Tag, *, path: str, source: Any) -> str:
        """Return the CLICK address of *tag*.

        CLICK cannot paste a cell that names a tag with no address, so a checked export
        refuses such a tag even under allow=. A name such as DS9000 looks like an address,
        but it is past the end of its bank, so a checked export refuses it too. Validation
        reads the rows of an export that skips the checks. That export writes the name of
        a block's slot, such as Valves2.
        """
        try:
            return self._tag_map.resolve(tag)
        except Exception:
            name = tag.name
            block = getattr(tag, "_pyrung_block", None)
            if block is not None:
                addr: int = tag._pyrung_block_addr  # ty: ignore[unresolved-attribute]
                name = block._format_tag_name(addr)
            if self._rough and (block is not None or _parse_display_address(name) is not None):
                return name
            if _is_click_address(name):
                return name
            self._raise_issue(path=path, message=unmapped_tag_text(name), source=source)


# ---- String/render utilities ----
def _is_negation(expression: Expression) -> TypeGuard[UnaryExpr]:
    """Return True for a unary minus on an operand (``-DS1``, ``-(DS1 + 1)``).

    A negative literal is not one.
    """
    return isinstance(expression, UnaryExpr) and expression.symbol == "-"


def _is_operation(expression: Expression) -> TypeGuard[BinaryExpr]:
    """Return True for a binary operation that the export writes with an operator symbol.

    ``<<`` and ``>>`` are not one, because the export writes them as ``LSH`` and ``RSH``.
    """
    return isinstance(expression, BinaryExpr) and expression.symbol not in ("<<", ">>")


def _leading_negation(expression: Expression) -> bool:
    """Return True when the first operand of an operation, at any depth, is negated."""
    if not _is_operation(expression):
        return False
    while _is_operation(expression):
        expression = expression.left
    return _is_negation(expression)


def _as_zero_minus(node: Formula) -> Formula:
    """Return the tree *node* with each minus sign written as ``0 - x``.

    In hex mode, the export writes a negated operand both ways, and both forms compute the
    same value.
    """
    if isinstance(node, Negate):
        return BinaryOp("-", Number(0), _as_zero_minus(node.operand))
    if isinstance(node, BinaryOp):
        return replace(node, left=_as_zero_minus(node.left), right=_as_zero_minus(node.right))
    if isinstance(node, Plus):
        return replace(node, operand=_as_zero_minus(node.operand))
    if isinstance(node, Call):
        return replace(node, args=tuple(_as_zero_minus(arg) for arg in node.args))
    return node


# A hex spelling with an E.  CLICK's Copy reads Eh and 1Eh as REALs.
_COPY_HEX_AS_REAL = re.compile(r".*E")


def _math_reads_hex_as_real(text: str) -> bool:
    """Return True when CLICK's hex Math splits *text* (``1Eh``) at a real number.

    The tokenizer reads the longest real number at the start of a word.  Digits then
    ``E`` and more digits are one real (``1E3h`` keeps its ``h`` and stays hex).  Digits
    then ``E`` and a letter are a real ``1`` and the word ``Eh``, which CLICK refuses.
    ``Eh`` has no digit before the ``E`` and stays hex.
    """
    if re.match(r"[0-9]+E", text) is None:
        return False
    match = re.match(r"[0-9]+(E[0-9]+)?", text)
    assert match is not None
    return text[match.end() :] != "h"


def click_real_literal(value: float) -> str | None:
    """Return CLICK's spelling of a REAL constant, or None when CLICK cannot hold it.

    CLICK stores REALs as float32 but keeps at most 7 significant digits of a
    constant.  A pasted ``3.40282347E+38`` comes back ``3.402823e+38``.  So the
    digits are the shortest that read back to the same float32, capped at 7.
    The cap also keeps the REAL maximum in range.  Its shortest spelling,
    ``3.4028235E+38``, is past float32's largest value as written, and CLICK
    v4's syntax check rejects it.  A value that needs 8 or 9 digits (``1 / 3``)
    is written as the 7-digit constant that CLICK will hold.

    Magnitudes that Python writes positionally stay positional (``3.14``,
    ``100.0``).  The rest use CLICK's exponent form with a decimal point and an
    uppercase ``E`` (``3.402823E+38``, ``1.0E-10``).

    From 1e7 up, CLICK saves the E form (12345678.0 saves as 1.234568E+07).
    This function does not write that yet.  The roadmap holds that change.
    """
    if not math.isfinite(value):
        return None
    f32 = float32(value)
    if f32 is None:
        return None
    if f32 == 0:
        return "0.0"
    digits = real_constant_digits(f32)
    mantissa, exponent_text = digits.split("e")
    exponent = int(exponent_text)
    if -4 <= exponent < 16:
        return repr(float(digits))
    if "." not in mantissa:
        mantissa += ".0"
    return f"{mantissa}E{'+' if exponent >= 0 else '-'}{abs(exponent):02d}"


#: CLICK's Math keeps 6 digits after the decimal point of a constant typed without an E.
#: CLICK 4.00 saved 0.3333333 as 0.333333 and 0.00012345 as 0.000123.
_MATH_FRACTION_DIGITS = 6


def math_real_literal(value: float) -> str | None:
    """Return the spelling of a REAL constant in a Math formula, or None when CLICK cannot hold it.

    It is the spelling of :func:`click_real_literal`, except for a constant with more than
    6 digits after the decimal point. CLICK's Math cuts that constant to 6 digits, but it
    keeps every digit of the same constant typed in E form. So the export writes 1 / 3 as
    ``3.333333E-01``, not ``0.3333333``.

    A whole number never has more than 6 digits after the point, so it keeps its spelling.
    The check is a guard. CLICK would read 1E5 as the integer 100000, not a real.
    """
    text = click_real_literal(value)
    if text is None or "E" in text or float(value).is_integer():
        return text
    _whole, _point, fraction = text.partition(".")
    if len(fraction) <= _MATH_FRACTION_DIGITS:
        return text
    single = float32(value)
    assert single is not None  # click_real_literal returned a spelling
    mantissa, exponent_text = real_constant_digits(single).split("e")
    if "." not in mantissa:
        mantissa += ".0"
    exponent = int(exponent_text)
    return f"{mantissa}E{'+' if exponent >= 0 else '-'}{abs(exponent):02d}"


#: What to do about a compare of two texts that the CSV reads two ways.
TEXT_PAIR_ADVICE = "Compare a TXT register with the text instead."


def text_pair_reads_two_ways(token: str) -> bool:
    """Return True if the compare cell *token* reads as two compares of two quoted texts."""
    return len(_text_pair_splits(token)) > 1


def text_constant_token(value: str) -> str:
    """Return the text constant *value* as the export writes it into a Copy, Search or compare."""
    if value in ("", BLANK_CHAR):
        return BLANK_TEXT_CONSTANT
    if value == '"':
        return QUOTE_TEXT_CONSTANT
    if value != "\t" and holds_char(value) and unicodedata.category(value) == "Cc":
        # A control character has nothing to show between quotes, so it exports as its
        # ASCII-code constant, as CLICK writes $00.  The importer reads $hh back as the byte.
        # A tab stays between quotes, because a CLICK was seen accepting that Copy.
        return f"${char_to_byte(value):02X}"
    return f'"{value}"'


def _quote(value: str) -> str:
    escaped = value.replace('"', '""')
    return f'"{escaped}"'


def _operand_type(operand: Value | Span) -> TagType | None:
    """Return the tag type of the source of a Copy or a Block copy.

    A pointer has its block's type.  A float constant counts as a Real.
    """
    match operand:
        case TagArg(tag=tag):
            return tag.type
        case PointerArg(ref=ref):
            return ref.block.type
        case RangeArg(span=span):
            return span.block.type
        case PointerRangeArg(span=pointed):
            return pointed.block.type
        case ConstArg(value=float()):
            return TagType.REAL
        case ConstArg() | ExprArg():
            return None
        case _:
            assert_never(operand)


def _bool_bit(value: bool) -> str:
    return "1" if bool(value) else "0"


def _compact_contiguous_range(addresses: list[str]) -> str | None:
    parsed = [_parse_display_address(value) for value in addresses]
    if any(item is None for item in parsed):
        return None

    assert all(item is not None for item in parsed)
    banks = {item[0] for item in parsed if item is not None}
    if len(banks) != 1:
        return None

    nums = [item[1] for item in parsed if item is not None]
    if any(nums[idx] + 1 != nums[idx + 1] for idx in range(len(nums) - 1)):
        return None

    return f"{addresses[0]}..{addresses[-1]}"


def _is_click_address(value: str) -> bool:
    """Return True if *value* is an address that a CLICK has, such as DS1 or X001."""
    try:
        parse_address(value)
    except ValueError:
        return False
    return True


def _parse_display_address(value: str) -> tuple[str, int] | None:
    match = re.fullmatch(r"([A-Za-z]+)(\d+)", value)
    if match is None:
        return None
    bank = match.group(1)
    if bank.upper() not in _CLICK_BANK_NAMES:
        return None
    return bank, int(match.group(2))


__all__ = [
    "_BINARY_OP_CLICK",
    "_COMPARE_OPS",
    "_TranslatorMixin",
    "_bool_bit",
    "_compact_contiguous_range",
    "_parse_display_address",
    "_quote",
]
