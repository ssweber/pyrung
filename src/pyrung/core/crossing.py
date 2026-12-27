"""Crossings — the reverse contract (low module).

A *crossing* answers one question in one language: given a constraint on a tag a
writer produces, what constraint follows on its inputs?  This module holds only
the data carried across that boundary — the :class:`Constraint` algebra a target
and a result are expressed in, the DNF :class:`ReverseResult` a crossing returns,
and the immutable :class:`CrossingContext` a consumer fills with what it knows.
The per-instruction reverse *logic* lives one layer up, in
``core/analysis/crossings/`` (the registry), keyed by instruction class — it
cannot live here (instructions sit below analysis; an evidence-bearing handler
would be an import cycle).

Soundness: a reverse may **over**-approximate the allowed
input domain (a superset is safe) but never **under**-approximate.  A crossing
that cannot invert returns :data:`REVERSE_FALLTHROUGH` — "add no constraint,
defer to the caller" — which is the sound direction.  A crossing that *can*
invert but only to a superset says so with ``exact=False`` (the caller verifies);
it must never narrow to a singleton it cannot guarantee (the clamp-rail trap).

This module runtime-imports nothing from ``analysis/``; it depends only on the
neutral core storage primitive and the standard library, so it can sit below
every consumer.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pyrung.core.storage import IDENTITY_STORE, StoreTransform, store_value

#: Means that no forward value is known.  ``cause(to=)`` then executes the rung to see
#: what the rung writes.
UNKNOWN: Any = object()


@dataclass(frozen=True)
class Literal:
    """Writer unconditionally produces this fixed value."""

    value: Any


@dataclass(frozen=True)
class Affine:
    """Writer produces and stores ``source * scale + offset`` this scan.

    Self-referential when *source* equals the destination tag
    (the increment/decrement pattern). ``storage`` describes the concrete
    destination conversion after the raw affine expression.
    """

    source: str
    scale: int | float = 1
    offset: int | float = 0
    storage: StoreTransform = IDENTITY_STORE


@dataclass(frozen=True)
class Aggregate:
    """A writer that produces and stores an aggregate over a block range.

    ``operation`` is ``"sum"`` or one of the range-aggregate kinds
    (``"max"``, ``"min"``, ``"median"``, ``"mean"``).  Only ``"sum"`` is
    additive; consumers that decompose a sum element-wise must gate on it.
    """

    tags: tuple[str, ...]
    operation: str = "sum"
    storage: StoreTransform = IDENTITY_STORE


def _apply_store(value: Any, storage: StoreTransform) -> Any:
    """Apply a forward claim's concrete destination-store transform.

    Returns :data:`UNKNOWN` when the descriptor or conversion is not
    representable.  The numeric behavior mirrors the interpreter's copy/Math
    stores, including non-finite-to-zero handling and integer coercion before
    clamp/wrap.
    """

    try:
        return store_value(value, storage)
    except (OverflowError, TypeError, ValueError):
        return UNKNOWN


def evaluate_forward(
    claim: Literal | Affine | Aggregate,
    values: Mapping[str, Any],
) -> Any:
    """Evaluate a forward claim against concrete source values.

    This is the single place consumers should combine a relationship with its
    destination storage.  A missing source, unsupported aggregate, or failed
    conversion returns :data:`UNKNOWN`.
    """

    if isinstance(claim, Literal):
        return claim.value
    if isinstance(claim, Affine):
        if claim.source not in values:
            return UNKNOWN
        try:
            # A named copy is represented by the affine identity even for
            # non-numeric types. Preserve the raw source before applying CHAR /
            # BOOL destination storage instead of attempting string arithmetic.
            raw = (
                values[claim.source]
                if claim.scale == 1 and claim.offset == 0
                else values[claim.source] * claim.scale + claim.offset
            )
        except (OverflowError, TypeError, ValueError):
            return UNKNOWN
        return _apply_store(raw, claim.storage)
    if isinstance(claim, Aggregate):
        # Deferred: the expression layer is a peer, kept out of this module's imports.
        from pyrung.core.expression import RANGE_AGGREGATE_KINDS, aggregate_values, sum_values

        if any(tag not in values for tag in claim.tags):
            return UNKNOWN
        try:
            if claim.operation == "sum":
                raw = sum_values(values[tag] for tag in claim.tags)
            elif claim.operation in RANGE_AGGREGATE_KINDS:
                raw = aggregate_values(claim.operation, [values[tag] for tag in claim.tags])
            else:
                return UNKNOWN
        except (OverflowError, TypeError, ValueError, ZeroDivisionError):
            return UNKNOWN
        return _apply_store(raw, claim.storage)
    return UNKNOWN


# --- the constraint algebra ---------------------------------------------------
#
# Every crossing speaks in these.  A target handed to ``reverse`` is one of
# them; a result is a DNF of them.  Each is a frozen, hashable value — no
# behaviour, just the shape of a constraint — so consumers dispatch on type.


@dataclass(frozen=True)
class Constraint:
    """Base for the constraint algebra.  Never instantiated directly."""


@dataclass(frozen=True)
class Eq(Constraint):
    """``tag`` holds one of ``values``.

    The empty set is the **unsatisfiable** encoding: ``Eq(dest, frozenset())``
    means "no value works" (a structural blocker) — every crossing agrees on it.
    """

    tag: str
    values: frozenset[Any]


@dataclass(frozen=True)
class Cmp(Constraint):
    """``tag <op> bound`` — an inequality/equality against a literal or a tag.

    ``bound_is_tag`` distinguishes ``acc >= 100`` (literal preset) from
    ``acc >= Preset`` (a preset tag whose own value must be chased).  This is the
    shape a counter/timer done-bit, a numeric search, and a clamp rail invert to.
    """

    tag: str
    op: str  # one of == != < <= > >=
    bound: Any
    bound_is_tag: bool = False


@dataclass(frozen=True)
class AffineCmp(Constraint):
    """``tag <op> scale * bound_tag + offset``.

    This is distinct from :class:`Cmp` so consumers that only understand plain
    scalar bounds cannot silently erase the transform. Counter completion uses
    it for dynamic presets at the same-scan frontier.
    """

    tag: str
    op: str
    bound_tag: str
    scale: int | float = 1
    offset: int | float = 0


# --- the context bundle -------------------------------------------------------


@dataclass(frozen=True)
class CrossingContext:
    """Concrete values and tag declarations available to a crossing."""

    snapshot: Mapping[str, Any] = field(default_factory=dict)
    tags_by_name: Mapping[str, Any] = field(default_factory=dict)
