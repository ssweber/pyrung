"""Read tag values out of a program's structure.

These helpers find what value a rung writes to a tag (`_written_value_for_tag`)
and what values of its inputs satisfy a comparison
(`_extract_inequality_prereqs`). ``cause(to=)`` and ``recovers()`` read both.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from pyrung.core.analysis.pdg import ProgramGraph, resolve_rung
from pyrung.core.analysis.simplified import And, Atom, Or
from pyrung.core.analysis.write_sites import instruction_writes_tag
from pyrung.core.crossing import (
    UNKNOWN,
    Affine,
    Literal,
    invert_affine_candidate,
)

if TYPE_CHECKING:
    from pyrung.core.condition import Condition
    from pyrung.core.storage import StoreTransform


def _values_match(a: Any, b: Any) -> bool:
    """Loose equality for tag values (``1 == True``, ``0 == False``).

    Objects whose ``==`` builds a deferred Condition (an ``IndirectRef``
    leaking out of static extraction) raise on truth-testing; they cannot
    match a concrete value, so that is a non-match, never a crash.
    """
    if a is b:
        return True
    try:
        if a == b:
            return True
    except TypeError:
        return False
    return False


def _invert_affine(wv: Any, value: Any, source: StoreTransform | None = None) -> Any | None:
    """Source value an ``Affine`` write needs to produce *value*, or ``None``.

    This is a candidate projection, not a complete preimage: a clamp rail or
    modular store can have multiple producers.  The central crossing helper
    accounts for destination storage and returns one representative that the
    interpreted fork must still verify.
    """
    if not isinstance(wv, Affine):
        return None
    candidate = invert_affine_candidate(wv, value, source)
    return None if candidate is UNKNOWN else candidate


# Comparison operators shared by the inequality-resolution helpers.
_CMP_OPS: dict[str, Any] = {
    "gt": lambda v, o: v > o,
    "ge": lambda v, o: v >= o,
    "lt": lambda v, o: v < o,
    "le": lambda v, o: v <= o,
}


def _written_value_for_tag(rung_obj: Any, tag_name: str) -> Any:
    """Forward-classify what *rung_obj* writes to *tag_name*.

    Returns ``Literal(value)``, ``Affine(source, scale, offset)``, or
    :data:`~pyrung.core.crossing.UNKNOWN`.
    """
    from pyrung.core.analysis import crossings as _crossings
    from pyrung.core.crossing import UNKNOWN, CrossingContext
    from pyrung.core.tag import metadata_edits

    edits = metadata_edits()
    stamped = getattr(rung_obj, "_written_value_cache", None)
    cache = stamped[1] if stamped is not None and stamped[0] == edits else None
    if cache is not None and tag_name in cache:
        return cache[tag_name]
    instr = _writer_for_tag(rung_obj, tag_name)
    if instr is None:
        result = UNKNOWN
    else:
        result = _crossings.forward(instr, tag_name, CrossingContext())
    if cache is None:
        cache = {}
        try:
            rung_obj._written_value_cache = (edits, cache)
        except (AttributeError, TypeError):
            return result
    cache[tag_name] = result
    return result


def _writer_for_tag(rung_obj: Any, tag_name: str) -> Any | None:
    """The first instruction with an exact static write to *tag_name*."""
    if rung_obj is None:
        return None
    cache = getattr(rung_obj, "_writer_by_tag_cache", None)
    if cache is not None and tag_name in cache:
        return cache[tag_name]
    result = None
    for instr in getattr(rung_obj, "_instructions", ()):
        if instruction_writes_tag(instr, tag_name):
            result = instr
            break
    if cache is None:
        cache = {}
        try:
            rung_obj._writer_by_tag_cache = cache
        except (AttributeError, TypeError):
            return result
    cache[tag_name] = result
    return result


class _SnapshotView:
    """Minimal ``ScanContext`` stand-in: evaluate an index ``Expression``
    against a tag snapshot with a candidate-index overlay."""

    __slots__ = ("_snapshot", "_overlay")

    def __init__(self, snapshot: dict[str, Any], overlay: dict[str, Any]):
        self._snapshot = snapshot
        self._overlay = overlay

    def get_tag(self, name: str, default: Any = None) -> Any:
        if name in self._overlay:
            return self._overlay[name]
        return self._snapshot.get(name, default)


def _expr_tag_names(expr: Any) -> set[str] | None:
    """Distinct tag names an index ``Expression`` reads.

    ``None`` for shapes the chase can't reason about (block sums, unknown
    nodes) — the conservative refusal, same direction as the pre-chase
    behavior.
    """
    from pyrung.core.expression import (
        BinaryExpr,
        LiteralExpr,
        MathFuncExpr,
        ShiftFuncExpr,
        TagExpr,
        UnaryExpr,
    )

    if isinstance(expr, TagExpr):
        return {expr.tag.name}
    if isinstance(expr, LiteralExpr):
        return set()
    if isinstance(expr, BinaryExpr):
        left = _expr_tag_names(expr.left)
        right = _expr_tag_names(expr.right)
        if left is None or right is None:
            return None
        return left | right
    if isinstance(expr, (UnaryExpr, MathFuncExpr)):
        return _expr_tag_names(expr.operand)
    if isinstance(expr, ShiftFuncExpr):
        value = _expr_tag_names(expr.value)
        count = _expr_tag_names(expr.count)
        if value is None or count is None:
            return None
        return value | count
    return None


def _satisfying_value(form: str, operand: Any, domain: tuple[Any, ...]) -> Any | None:
    """Pick the smallest domain value satisfying the comparison, or ``None``."""
    op = _CMP_OPS.get(form)
    if op is None:
        return None
    try:
        candidates = sorted(
            domain,
            key=lambda x: (
                abs(x - operand)
                if isinstance(x, (int, float)) and isinstance(operand, (int, float))
                else 0
            ),
        )
    except TypeError:
        candidates = list(domain)
    for v in candidates:
        try:
            if op(v, operand):
                return v
        except TypeError:
            continue
    return None


_FLIP_FORM = {"lt": "gt", "le": "ge", "gt": "lt", "ge": "le"}


def _chase_inequality_source(
    tag: str,
    form: str,
    threshold: Any,
    nd_domains: dict[str, tuple[Any, ...]],
    func_deps: dict[str, tuple[str, int, Any]] | None,
) -> tuple[str, Any] | None:
    """Resolve ``tag cmp threshold`` to a steerable source and value.

    Identity when *tag* has a pipeline domain with a satisfying value;
    otherwise hop through the affine functional-dep projections
    (``tag = scale*src + offset``), rewriting the comparison onto the
    source — flipping the form when scale is -1 (``pv = 100 - analog``
    turns ``pv < L`` into ``analog > 100 - L``) — until a tag with a
    domain is reached (3-hop bound, the idx-chase convention).
    """
    for _ in range(4):
        domain = nd_domains.get(tag)
        if domain is not None:
            val = _satisfying_value(form, threshold, domain)
            if val is None:
                return None
            return tag, val
        dep = func_deps.get(tag) if func_deps else None
        if dep is None or dep[0] == tag:
            return None
        src, scale, offset = dep
        try:
            if scale == 1:
                threshold = threshold - offset
            else:
                threshold = offset - threshold
                form = _FLIP_FORM[form]
        except TypeError:
            return None
        tag = src
    return None


def _extract_inequality_prereqs(
    expr: Any,
    snapshot: dict[str, Any],
    nd_domains: dict[str, tuple[Any, ...]] | None,
    pdg: ProgramGraph,
    program: Any = None,
    func_deps: dict[str, tuple[str, int, Any]] | None = None,
) -> list[tuple[str, Any]]:
    """Extract ``(tag, satisfying_value)`` pairs from inequality atoms.

    Uses pipeline domains to pick a concrete satisfying value for each
    inequality; chases domain-less compare tags through the affine
    functional-dep projections to their steerable source.
    """
    from pyrung.core.analysis.simplified import ArithAtom

    if not nd_domains:
        return []

    result: list[tuple[str, Any]] = []
    seen: set[str] = set()

    def _visit(e: Any) -> None:
        if isinstance(e, Atom) and e.form in ("gt", "ge", "lt", "le"):
            tag = e.tag
            if tag in seen:
                return
            # operand may be a literal (int/float) or a tag name (str reference)
            operand = e.operand
            operand_tag = operand if e.operand_is_tag else None
            if operand_tag is not None:
                operand = snapshot.get(operand_tag, 0)
            current = snapshot.get(tag)
            op = _CMP_OPS[e.form]
            try:
                if current is not None and op(current, operand):
                    return
            except TypeError:
                pass
            hit = _chase_inequality_source(tag, e.form, operand, nd_domains, func_deps)
            if hit is not None:
                src, val = hit
                if src not in seen:
                    seen.add(src)
                    result.append((src, val))
                return
        elif isinstance(e, ArithAtom) and e.form in ("gt", "ge", "lt", "le"):
            for operand_tag in (e.left, e.right):
                if operand_tag in seen:
                    continue
                domain = nd_domains.get(operand_tag)
                if domain is None:
                    continue
                other = e.right if operand_tag == e.left else e.left
                other_val = snapshot.get(other)
                if other_val is None:
                    val = _satisfying_value(e.form, e.operand, domain)
                    if val is not None:
                        seen.add(operand_tag)
                        result.append((operand_tag, val))
                    continue
                # Solve for the operand: (operand_tag op other_val) cmp threshold
                try:
                    if e.arith_op == "+":
                        if operand_tag == e.left:
                            needed = e.operand - other_val
                        else:
                            needed = e.operand - other_val
                    elif e.arith_op == "-":
                        if operand_tag == e.left:
                            needed = e.operand + other_val
                        else:
                            needed = other_val - e.operand
                    elif e.arith_op == "*" and other_val != 0:
                        needed = e.operand / other_val
                    else:
                        needed = e.operand
                    val = _satisfying_value(e.form, needed, domain)
                except (TypeError, ZeroDivisionError):
                    val = _satisfying_value(e.form, e.operand, domain)
                if val is not None:
                    seen.add(operand_tag)
                    result.append((operand_tag, val))
        elif isinstance(e, And):
            for term in e.terms:
                _visit(term)
        elif isinstance(e, Or):
            for term in e.terms:
                _visit(term)

    _visit(expr)
    return result


# ---------------------------------------------------------------------------
# Projected writer selection, for causal.projected.
#
# A tag is *pinned* when a consumer is committed to its value: a held one-hot
# state peer, or a self-referential affine source (``math(CurStep+1, CurStep)``
# -> ``CurStep == 1`` to produce ``CurStep == 2``) plus its one-hop-derived
# tags (``valstepisodd = CurStep % 2 = 1``).  Evaluating a writer's guard in the
# pinned prerequisite state makes writer selection fall out natively: a FALSE
# guard leaf on a pinned tag means the writer is counterfactual — it can never
# fire from here.
#
# The caller owns the soundness of the pins it passes.
# ---------------------------------------------------------------------------


def _condition_tag_name(condition: Condition) -> str | None:
    """Extract the primary tag name from a leaf condition, or None."""
    tag = getattr(condition, "tag", None)
    if tag is None:
        return None
    # Handle ImmediateRef wrapping (check class name to avoid triggering
    # Tag.value property which requires an active runner)
    from pyrung.core.tag import ImmediateRef

    if isinstance(tag, ImmediateRef):
        inner = object.__getattribute__(tag, "value")
        return getattr(inner, "name", None)
    return getattr(tag, "name", None)


class _ProjectedView:
    """``ScanContext`` stand-in for ``cond.evaluate``: reads go overlay->snapshot."""

    __slots__ = ("_snap", "_overlay")

    def __init__(self, snap: dict[str, Any], overlay: dict[str, Any]) -> None:
        self._snap = snap
        self._overlay = overlay

    def get_tag(self, name: str, default: Any = None) -> Any:
        v = self._overlay[name] if name in self._overlay else self._snap.get(name, default)
        return v if v is not None else default

    def get_memory(self, key: str, default: Any = None) -> Any:
        return default


def _derive_one_hop(
    overlay: dict[str, Any],
    snapshot: dict[str, Any],
    pdg: ProgramGraph,
    program: Any,
) -> dict[str, Any]:
    """Partial-eval one hop: recompute Math tags that depend on the overlay.

    A writer guard may read a tag (``valstepisodd``) *derived* from a tag we
    are projecting (``CurStep``).  Recompute those derived values from the
    overlay so the guard is evaluated in the prerequisite state, not the
    current snapshot.  Exact partial evaluation — always sound.
    """
    from pyrung.core.instruction.calc import CalcInstruction

    out = dict(overlay)
    view = _ProjectedView(snapshot, out)
    for rn in pdg.rung_nodes:
        ro = resolve_rung(program, rn)
        if ro is None:
            continue
        for instr in ro._instructions:
            if not isinstance(instr, CalcInstruction):
                continue
            dest = instr.dest.tag.name
            if dest in out:
                continue
            names = _expr_tag_names(instr.expression)
            if not names or not (names & overlay.keys()):
                continue
            try:
                out[dest] = instr.expression.evaluate(cast(Any, view))
            except Exception:
                continue
    return out


def projected_writer_overlay(
    ro: Any,
    tag: str,
    value: Any,
    snapshot: dict[str, Any],
    pdg: ProgramGraph,
    program: Any,
    pinned_overlay: dict[str, Any],
) -> tuple[dict[str, Any], set[str]] | None:
    """Projected overlay + pinned set for a candidate writer of ``(tag, value)``.

    Returns ``(overlay, local_pinned)``, or ``None`` when the writer cannot
    produce ``value`` at all.  For a self-referential affine write the overlay
    pins the source value and its one-hop-derived tags; otherwise it is just the
    held ``pinned_overlay``.
    """
    wv = _written_value_for_tag(ro, tag)
    overlay = dict(pinned_overlay)
    local_pinned = set(pinned_overlay)
    if isinstance(wv, Literal):
        if not _values_match(wv.value, value):
            return None
    elif isinstance(wv, Affine):
        src_val = _invert_affine(wv, value)
        if src_val is None:
            return None
        if wv.source == tag:
            overlay[tag] = src_val
            local_pinned.add(tag)
            overlay = _derive_one_hop(overlay, snapshot, pdg, program)
            local_pinned |= {k for k in overlay if k not in pinned_overlay}
    else:
        return None  # UNKNOWN write — no static projection
    return overlay, local_pinned
