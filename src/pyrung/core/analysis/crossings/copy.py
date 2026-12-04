"""Copy / fill / block-copy crossings.

:class:`CopyCrossing` inverts the *data-flow half* of a single-value copy or
fill: ``copy(src, dest)`` makes ``dest == value`` hold iff ``src`` produced
``value``.  Copy is value-preserving, so the inverse is exact — **except at a
clamp rail**: INT/DINT destinations saturate (``_store_copy_value_to_tag_type``),
so when the target sits at the destination's type boundary and the source can
overflow it, every over-range source collapses there.  That case inverts to a
:class:`Cmp` range (``src >= max`` / ``src <= min``) — still exact, but not a
singleton.  Returning ``Eq(src, {rail})`` there would *under*-approximate (drop
the over-range preimages) — unsound.

It also inverts the two **bijective** conversions:

- ``to_ascii`` (Char->Int, ``char_to_byte``) — exact for bytes 0..255 (a TXT is a whole byte).
- ``to_binary`` (Int->Char, ``byte_to_char(src & 0xFF)``) — exact only when the source
  range fits one byte (else ``& 0xFF`` aliasing -> fallthrough).

Affine expression sources are inverted according to the destination store:
INT/DINT rail targets produce source-side :class:`Cmp` ranges with the
inequality flipped for a negative scale, and discrete integer interiors have a
singleton preimage. REAL destinations, continuous-to-integer interiors,
non-divisible integer interiors, and zero-scale expressions fall through when
their complete preimage cannot be represented.

Lossy / variable-width forms (``to_value``, ``to_text``) and indirect sources
fall through. :class:`BlockCopyCrossing` is element-wise and resolves aligned
static slots; converting and indirect ranges fall through.

Literal and readonly-constant forward/reverse claims are normalized through the
concrete destination store, so they describe the clamped value actually written.
"""

from __future__ import annotations

import math
from typing import Any, TypeGuard, assert_never

from pyrung.core.analysis.crossings import BaseCrossing, register
from pyrung.core.analysis.crossings._ranges import (
    clamps_on_store,
    fixed_tags,
    range_subset,
    range_tags,
    stored_value_possible,
    type_bounds,
)
from pyrung.core.crossing import (
    REVERSE_FALLTHROUGH,
    UNKNOWN,
    Affine,
    Cmp,
    Constraint,
    CrossingContext,
    Eq,
    Literal,
    ReverseResult,
    satisfied,
    single,
    unsatisfiable,
)
from pyrung.core.expression import BinaryExpr, LiteralExpr, TagExpr, UnaryExpr
from pyrung.core.instruction.conversions import (
    LITERAL,
    _store_copy_value_to_tag_type,
    copy_source_kind,
    copy_store_transform,
)
from pyrung.core.instruction.data_transfer import (
    BlockCopyInstruction,
    CopyInstruction,
    FillInstruction,
)
from pyrung.core.instruction.operands import (
    ConstArg,
    ExprArg,
    PointerArg,
    PointerRangeArg,
    RangeArg,
    TagArg,
    Value,
)
from pyrung.core.instruction.resolvers import _termination_char
from pyrung.core.storage import byte_to_char, char_to_byte, holds_char
from pyrung.core.tag import Tag, TagType

_ASCII_MAX = 255  # a TXT is one whole byte (CLICK), so to_ascii/to_binary span 0..255
_INEQ_OPS = frozenset({"<", "<=", ">", ">="})  # ordering ops a copy passes through
_NO_STORED_VALUE = object()


def _source(instr: CopyInstruction | FillInstruction) -> Value:
    """Return the value that a copy or a fill stores."""
    return instr.source if isinstance(instr, CopyInstruction) else instr.value


def _named_source(src: Value) -> Tag | None:
    """Return the tag that *src* reads, or ``None`` for any other source.

    A pointer, a constant and an expression return ``None``.  A tag in ``immediate()``
    returns the tag.
    """
    match src:
        case TagArg(tag=tag):
            return tag
        case PointerArg() | ConstArg() | ExprArg():
            return None
        case _:
            assert_never(src)


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _affine_of(src: Any) -> tuple[Any, int | float, int | float] | None:
    """``(source_tag, scale, offset)`` when *src* is an affine map over one tag.

    The copy-source analogue of ``math()``'s affine forward: recognises ``+tag`` /
    ``-tag`` and ``tag ± k`` / ``k ± tag`` / ``tag * k`` / ``k * tag`` with a
    numeric literal *k* and a single source tag.  A non-affine, multi-tag, or
    non-numeric expression (or a plain tag / literal) yields ``None``.
    """
    if isinstance(src, UnaryExpr):
        if isinstance(src.operand, TagExpr):
            if src.symbol == "+":
                return src.operand.tag, 1, 0
            if src.symbol == "-":
                return src.operand.tag, -1, 0
        return None
    if not isinstance(src, BinaryExpr) or src.symbol not in ("+", "-", "*"):
        return None
    left, right = src.left, src.right
    left_tag = left.tag if isinstance(left, TagExpr) else None
    right_tag = right.tag if isinstance(right, TagExpr) else None
    left_lit = left.value if isinstance(left, LiteralExpr) else None
    right_lit = right.value if isinstance(right, LiteralExpr) else None

    if left_tag is not None and _is_number(right_lit):  # tag <op> k
        if src.symbol == "+":
            return left_tag, 1, right_lit
        if src.symbol == "-":
            return left_tag, 1, -right_lit
        return left_tag, right_lit, 0  # tag * k
    if right_tag is not None and _is_number(left_lit):  # k <op> tag
        if src.symbol == "+":
            return right_tag, 1, left_lit
        if src.symbol == "-":
            return right_tag, -1, left_lit  # k - tag == -tag + k
        return right_tag, left_lit, 0  # k * tag
    return None  # both tags / both literals / nested -> not single-tag affine


def _dest_type(instr: Any, dest_name: str, ctx: CrossingContext) -> TagType | None:
    """The destination element's type — from the instruction, else the context.

    A tag dest has its own type, in ``immediate()`` or not.  A pointer or a fill range
    has the type of its block.  Any other dest takes the type from the context's tag
    table.
    """
    match getattr(instr, "dest", None):
        case TagArg(tag=tag):
            return tag.type
        case PointerArg(ref=ref):
            return ref.block.type
        case RangeArg(span=span) | PointerRangeArg(span=span):
            return span.block.type
    tag = ctx.tags_by_name.get(dest_name)
    t = getattr(tag, "type", None)
    return t if isinstance(t, TagType) else None


def _dest_tag(instr: Any, dest_name: str, ctx: CrossingContext) -> Any | None:
    """Resolve the concrete destination element named by *dest_name*."""
    match getattr(instr, "dest", None):
        case TagArg(tag=tag) if tag.name == dest_name:
            return tag
        case RangeArg(span=span):
            for tag in range_tags(span) or ():
                if tag.name == dest_name:
                    return tag
    return ctx.tags_by_name.get(dest_name)


def _stored_literal(
    instr: Any, dest_name: str, value: Any, ctx: CrossingContext, source: Any = LITERAL
) -> Any:
    """Apply the instruction's concrete destination-storage semantics to *value*.

    *source* is the store's ``copy_source_kind``.  It is a constant, or the type of a
    readonly tag.  A Fill of a real into TXTs stores one character of its text in each
    TXT, so the result is that character.
    """
    real_writes = instr.real_writes() if isinstance(instr, FillInstruction) else None
    if real_writes is not None:
        chars = {tag.name: char for tag, char in real_writes}
        return chars.get(dest_name, _NO_STORED_VALUE)
    dest = _dest_tag(instr, dest_name, ctx)
    if dest is None:
        return _NO_STORED_VALUE
    # Multi-character CHAR writes are fan-out/fault paths, not a scalar literal.
    if getattr(dest, "type", None) is TagType.CHAR and isinstance(value, str) and len(value) > 1:
        return _NO_STORED_VALUE
    try:
        return _store_copy_value_to_tag_type(value, dest, source)
    except (TypeError, ValueError, OverflowError):
        return _NO_STORED_VALUE


def _single_value(target: Constraint) -> tuple[str, Any] | None:
    """``(tag, value)`` when *target* is a single-valued ``Eq``; else ``None``."""
    if isinstance(target, Eq) and len(target.values) == 1:
        return target.tag, next(iter(target.values))
    return None


def _value_preserving(
    src_name: str, src_type: TagType | None, dest_type: TagType | None, value: Any
) -> ReverseResult:
    """Invert a value-preserving store (copy/fill/block slot), honouring clamp rails.

    Copy/fill/block-copy write ``dest == clamp/truncate(src)``. For a discrete
    source, away from a rail the inverse is the exact singleton
    ``src == value``; at an INT/DINT rail every over-range source collapses
    there, so the inverse is the exact *range* ``src >= max`` / ``src <= min``
    (a :class:`Cmp`). A continuous source at an interior integer has an interval
    preimage and therefore falls through.
    """
    if dest_type is not None and not stored_value_possible(dest_type, value):
        return unsatisfiable(src_name)

    # A Word into an Int keeps its bits: one Word for each Int.
    if src_type is TagType.WORD and dest_type is TagType.INT:
        return single(Eq(src_name, frozenset({int(value) & 0xFFFF})), exact=True)

    # Source can never overflow the destination -> the copy never clamps.
    if range_subset(src_type, dest_type):
        return single(Eq(src_name, frozenset({value})), exact=True)

    if clamps_on_store(dest_type):
        bounds = type_bounds(dest_type)
        assert bounds is not None  # clamps_on_store implies INT/DINT bounds
        lo, hi = bounds
        if value == hi:  # upper rail: any src >= hi clamps here
            return single(Cmp(src_name, ">=", hi), exact=True)
        if value == lo:  # lower rail: any src <= lo clamps here
            return single(Cmp(src_name, "<=", lo), exact=True)
        if src_type in (TagType.INT, TagType.DINT, TagType.WORD, TagType.BOOL):
            return single(Eq(src_name, frozenset({value})), exact=True)  # discrete interior
        # ``int(REAL)`` truncates an interval of source values to one interior
        # integer, which cannot be represented by a singleton Eq.
        return REVERSE_FALLTHROUGH

    # Same-type non-clamping copy (e.g. CHAR->CHAR) is exact; otherwise we cannot
    # rule out a lossy store -> defer (the sound direction).
    if src_type is not None and src_type == dest_type:
        return single(Eq(src_name, frozenset({value})), exact=True)
    return REVERSE_FALLTHROUGH


class CopyCrossing(BaseCrossing):
    """Reverse for single-value copy / fill writers (and bijective conversions)."""

    def forward(self, instr: Any, target_tag: str, ctx: CrossingContext) -> Any:
        if isinstance(instr, FillInstruction) and instr.real_text is not None:
            stored = _stored_literal(instr, target_tag, instr.real_text, ctx)
            return Literal(stored) if stored is not _NO_STORED_VALUE else UNKNOWN
        if getattr(instr, "convert", None) is not None:
            return UNKNOWN
        src = _source(instr)
        storage = copy_store_transform(_dest_type(instr, target_tag, ctx), copy_source_kind(src))
        if storage is None:
            return UNKNOWN
        named = _named_source(src)
        if named is not None:
            if named.readonly:
                stored = _stored_literal(instr, target_tag, named.default, ctx, named.type)
                return Literal(stored) if stored is not _NO_STORED_VALUE else UNKNOWN
            return Affine(source=named.name, scale=1, offset=0, storage=storage)
        match src:
            case ConstArg(value=bool() | int() | float() | str() as constant):
                stored = _stored_literal(instr, target_tag, constant, ctx)
                return Literal(stored) if stored is not _NO_STORED_VALUE else UNKNOWN
            case ExprArg(expr=expr):
                affine = _affine_of(expr)  # copy(scale*S + off, D) -> the affine relation
                if affine is not None:
                    src_tag, scale, offset = affine
                    if not getattr(src_tag, "readonly", False):
                        return Affine(
                            source=src_tag.name,
                            scale=scale,
                            offset=offset,
                            storage=storage,
                        )
        return UNKNOWN

    def reverse(
        self, instr: Any, rung: Any, target: Constraint, ctx: CrossingContext
    ) -> ReverseResult:
        if isinstance(target, Cmp):
            return self._reverse_cmp(instr, target, ctx)
        single_target = _single_value(target)
        if single_target is None:
            return REVERSE_FALLTHROUGH  # multi-valued / non-Eq target -> defer
        dest_name, value = single_target
        if isinstance(instr, FillInstruction) and instr.real_text is not None:
            # A Fill of a real writes one fixed character into each TXT.
            stored = _stored_literal(instr, dest_name, instr.real_text, ctx)
            if stored is _NO_STORED_VALUE:
                return REVERSE_FALLTHROUGH
            return satisfied() if stored == value else unsatisfiable(dest_name)

        conv = getattr(instr, "convert", None)
        if conv is not None:
            return self._reverse_convert(instr, conv, dest_name, value, ctx)

        src = _source(instr)
        named = _named_source(src)
        if named is not None:
            if named.readonly:  # constant ref: dest is fixed
                stored = _stored_literal(instr, dest_name, named.default, ctx, named.type)
                if stored is _NO_STORED_VALUE:
                    return REVERSE_FALLTHROUGH
                return satisfied() if stored == value else unsatisfiable(dest_name)
            return self._reverse_named(named, dest_name, value, instr, ctx)
        match src:
            case ExprArg(expr=expr):
                affine = self._reverse_affine_expr(expr, dest_name, value, instr, ctx)
                if affine is not None:  # copy(scale*S + off, D): invert through the clamp
                    return affine
            case ConstArg(value=bool() | int() | float() | str() as constant):
                # A literal copy forces the dest to the constant.
                stored = _stored_literal(instr, dest_name, constant, ctx)
                if stored is _NO_STORED_VALUE:
                    return REVERSE_FALLTHROUGH
                return satisfied() if stored == value else unsatisfiable(dest_name)
        return REVERSE_FALLTHROUGH  # indirect source -> idx-chase stays in the walker

    def _reverse_affine_expr(
        self, src: Any, dest_name: str, value: Any, instr: Any, ctx: CrossingContext
    ) -> ReverseResult | None:
        """Invert an affine expression-source copy ``copy(scale*S + off, D)``.

        The copy-source twin of Math's affine reverse, but through copy's
        destination store semantics. A discrete INT/DINT interior has the exact
        integer preimage ``S == (value - off) / scale``. At a clamp rail, all
        expression values beyond the rail collapse there, so the inverse is a
        source-side :class:`Cmp` range.

        Floating aliases, continuous-to-integer interiors, non-divisible
        integer interiors, zero scale, non-numeric targets, and unsupported
        destination types defer.
        """
        affine = _affine_of(src)
        if affine is None:
            return None  # non-affine / multi-tag / non-numeric literal -> defer
        src_tag, scale, offset = affine
        if getattr(src_tag, "readonly", False):
            return None  # constant source: not a steerable single-tag affine
        dest_type = _dest_type(instr, dest_name, ctx)
        if (
            not _is_number(value)
            or scale == 0
            or not math.isfinite(value)
            or not math.isfinite(scale)
            or not math.isfinite(offset)
        ):
            return None

        if dest_type is TagType.REAL:
            # Floating storage can alias multiple raw/source values through
            # rounding. A singleton belongs to the proposal path, not the sound
            # reverse preimage contract.
            return None

        if not clamps_on_store(dest_type):
            return None
        if not stored_value_possible(dest_type, value):
            return unsatisfiable(dest_name)
        if not _is_int(value):
            return None
        bounds = type_bounds(dest_type)
        assert bounds is not None  # clamps_on_store implies INT/DINT bounds
        lo, hi = bounds
        if value == hi:
            op = ">=" if scale > 0 else "<="
            return single(Cmp(src_tag.name, op, (hi - offset) / scale), exact=True)
        if value == lo:
            op = "<=" if scale > 0 else ">="
            return single(Cmp(src_tag.name, op, (lo - offset) / scale), exact=True)

        # Interior clamp values have a singleton preimage only over integer
        # arithmetic.  Preserve fallthrough for fractional/non-divisible cases.
        if getattr(src_tag, "type", None) not in (TagType.INT, TagType.DINT, TagType.WORD) or not (
            _is_int(scale) and _is_int(offset)
        ):
            return None
        num = value - offset
        if num % scale != 0:
            return None
        return single(Eq(src_tag.name, frozenset({num // scale})), exact=True)

    def _reverse_named(
        self, named: Any, dest_name: str, value: Any, instr: Any, ctx: CrossingContext
    ) -> ReverseResult:
        """Invert a value-preserving copy, honouring the destination clamp rails."""
        return _value_preserving(
            named.name, getattr(named, "type", None), _dest_type(instr, dest_name, ctx), value
        )

    def _reverse_cmp(self, instr: Any, target: Cmp, ctx: CrossingContext) -> ReverseResult:
        """Reverse an inequality through a value-preserving copy: ``dest op b`` ⟺
        ``src op b``.  Deferred for converting / literal / readonly / indirect
        sources and for narrowing stores. Passing an inequality through a clamp
        can omit concrete rail producers, so only provably non-narrowing copies
        retain this candidate reverse."""
        if target.op not in _INEQ_OPS or getattr(instr, "convert", None) is not None:
            return REVERSE_FALLTHROUGH
        named = _named_source(_source(instr))
        if named is None or named.readonly:
            return REVERSE_FALLTHROUGH  # literal / constant / indirect source -> defer
        if not range_subset(
            getattr(named, "type", None),
            _dest_type(instr, target.tag, ctx),
        ):
            # Passing an inequality through a narrowing clamp can omit actual
            # producers at a rail. Until interval preimages are represented,
            # fallthrough is the only sound result.
            return REVERSE_FALLTHROUGH
        return single(
            Cmp(named.name, target.op, target.bound, bound_is_tag=target.bound_is_tag),
            exact=False,
        )

    def _reverse_convert(
        self, instr: Any, conv: Any, dest_name: str, value: Any, ctx: CrossingContext
    ) -> ReverseResult:
        code_target = _termination_code_target(instr, conv, dest_name)
        if code_target is not None:
            # The TXT after the start holds only the termination code, whatever the source.
            return satisfied() if value == code_target else unsatisfiable(dest_name)
        # A fill has no source, so it falls through like a literal.
        named = _named_source(instr.source) if isinstance(instr, CopyInstruction) else None
        if named is None:  # literal / indirect convert source
            return REVERSE_FALLTHROUGH
        if conv.mode == "ascii":  # Char -> Int: dest == char_to_byte(src_char)
            if isinstance(value, int) and not isinstance(value, bool):
                if 0 <= value <= _ASCII_MAX:
                    return single(Eq(named.name, frozenset({byte_to_char(value)})), exact=True)
                return unsatisfiable(dest_name)  # int outside producible 0..255
            return REVERSE_FALLTHROUGH  # non-int target -> unsure, defer
        if conv.mode == "binary":  # Int -> Char: dest == byte_to_char(src & 0xFF)
            if not (isinstance(value, str) and len(value) == 1):
                return REVERSE_FALLTHROUGH  # not a single CHAR target -> unsure, defer
            if not holds_char(value):  # no byte shows it -> never produced
                return unsatisfiable(dest_name)
            code = char_to_byte(value)
            if _source_fits_one_byte(named, ctx):
                return single(Eq(named.name, frozenset({code})), exact=True)
            return REVERSE_FALLTHROUGH  # & 0xFF aliasing -> superset
        return REVERSE_FALLTHROUGH  # "value" / "text" -> variable-width


def _termination_code_target(instr: Any, conv: Any, dest_name: str) -> str | None:
    """Return the code's character if *dest_name* is the TXT that holds a Copy Binary's code.

    Return None for every other write. A pointer target gives no start TXT to compare with,
    so it returns None too.
    """
    if conv.mode != "binary" or conv.termination_code is None:
        return None
    dest = getattr(instr, "dest", None)
    if not isinstance(dest, TagArg) or dest.tag.name == dest_name:
        return None
    return _termination_char(conv.termination_code)


def _source_fits_one_byte(src: Any, ctx: CrossingContext) -> bool:
    """Whether *src*'s declared range fits 0..255, so ``v & 0xFF == v``."""
    name = getattr(src, "name", None)
    if name is None:
        return False
    tag = ctx.tags_by_name.get(name)
    if tag is None:
        return False
    lo, hi = getattr(tag, "min", None), getattr(tag, "max", None)
    return lo is not None and hi is not None and lo >= 0 and hi <= 0xFF


class BlockCopyCrossing(BaseCrossing):
    """Block copy — element-wise ``dst[i] == clamp(src[i])``.

    A target on one destination slot inverts to the value-preserving constraint
    on the *aligned* source slot (exact, with the same clamp-rail handling as a
    scalar copy).  Converting block copies (``value``/``ascii``) and indirect
    ranges fall through.
    """

    def reverse(
        self, instr: Any, rung: Any, target: Constraint, ctx: CrossingContext
    ) -> ReverseResult:
        single_target = _single_value(target)
        if single_target is None or getattr(instr, "convert", None) is not None:
            return REVERSE_FALLTHROUGH  # multi-valued / non-Eq / converting -> defer
        dest_name, value = single_target

        dst_tags = fixed_tags(instr.dest)
        src_tags = fixed_tags(instr.source)
        if dst_tags is None or src_tags is None or len(dst_tags) != len(src_tags):
            return REVERSE_FALLTHROUGH
        for i, dst in enumerate(dst_tags):
            if getattr(dst, "name", None) == dest_name:
                src = src_tags[i]
                return _value_preserving(
                    src.name,
                    getattr(src, "type", None),
                    getattr(dst, "type", None),
                    value,
                )
        return REVERSE_FALLTHROUGH  # target slot not in this copy's dest range


register(CopyInstruction, CopyCrossing())
register(FillInstruction, CopyCrossing())
register(BlockCopyInstruction, BlockCopyCrossing())
