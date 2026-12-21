"""Generic, policy-free program walker for operand/condition fact extraction.

Walks a Program object graph in deterministic order and emits normalized
OperandFact records describing every instruction argument and rung condition.

This module is dialect-agnostic: it makes no policy decisions about
allowed/disallowed usage and produces no severity levels.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal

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
)
from pyrung.core.copy_converters import CopyConverter
from pyrung.core.expression import (
    ExprCompare,
    Expression,
)
from pyrung.core.instruction.operands import (
    operand_object,
    operand_parts,
)
from pyrung.core.memory_block import (
    BlockRange,
    IndirectBlockRange,
    IndirectExprRef,
    IndirectRef,
)
from pyrung.core.tag import ImmediateRef, Tag

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from pyrung.core.program import Program
    from pyrung.core.rung import Rung

# ---------------------------------------------------------------------------
# Public types
# ---------------------------------------------------------------------------

ValueKind = Literal[
    "immediate_ref",
    "tag",
    "indirect_ref",
    "indirect_expr_ref",
    "expression",
    "block_range",
    "indirect_block_range",
    "condition",
    "copy_converter",
    "literal",
    "unknown",
]

FactScope = Literal["main", "subroutine"]


@dataclass(frozen=True)
class ProgramLocation:
    scope: FactScope
    subroutine: str | None
    rung_index: int
    branch_path: tuple[int, ...]
    instruction_index: int | None
    instruction_type: str | None
    arg_path: str


@dataclass(frozen=True)
class OperandFact:
    location: ProgramLocation
    value_kind: ValueKind
    value_type: str
    summary: str
    metadata: dict[str, str | int | bool]


@dataclass(frozen=True)
class ProgramFacts:
    operands: tuple[OperandFact, ...]


# ---------------------------------------------------------------------------
# Instruction field extraction
# ---------------------------------------------------------------------------

_ROLE_FIELD_ATTRS = ("_reads", "_writes", "_conditions", "_structural_fields")


def _instruction_fields(instr: Any) -> tuple[str, ...] | None:
    """Return declared walker fields for a known instruction class.

    Concrete pyrung instructions declare field roles on the class itself.
    Unknown/custom instructions return ``None`` so callers can fall back or
    emit an explicit unknown fact.
    """
    cls = type(instr)
    if not any(attr in cls.__dict__ for attr in _ROLE_FIELD_ATTRS):
        return None

    walker_fields = getattr(cls, "walker_fields", None)
    if callable(walker_fields):
        return walker_fields()

    fields = (
        getattr(cls, "_reads", ())
        + getattr(cls, "_writes", ())
        + getattr(cls, "_conditions", ())
        + getattr(cls, "_structural_fields", ())
        + getattr(cls, "_status_fields", ())
    )
    return tuple(dict.fromkeys(fields))


# ---------------------------------------------------------------------------
# Value classification
# ---------------------------------------------------------------------------


def _classify_immediate(wrapped: Any) -> tuple[ValueKind, str, str, dict[str, str | int | bool]]:
    """Classify *wrapped*, an operand in ``immediate()``, as one ``ImmediateRef`` fact."""
    metadata: dict[str, str | int | bool] = {
        "wrapped_type": type(wrapped).__name__,
        "wrapped_value_kind": (
            "tag"
            if isinstance(wrapped, Tag)
            else "block_range"
            if isinstance(wrapped, BlockRange)
            else "unknown"
        ),
    }
    if isinstance(wrapped, Tag):
        metadata["tag_name"] = wrapped.name
        metadata["tag_type"] = wrapped.type.name
        summary = f"ImmediateRef(Tag({wrapped.name}:{wrapped.type.name}))"
    elif isinstance(wrapped, BlockRange):
        summary = f"ImmediateRef(BlockRange({wrapped.block.name}[{wrapped.start}:{wrapped.end}]))"
        metadata["block_name"] = wrapped.block.name
        metadata["start"] = wrapped.start
        metadata["end"] = wrapped.end
    else:
        summary = f"ImmediateRef({type(wrapped).__name__})"
    return "immediate_ref", ImmediateRef.__name__, summary, metadata


def _classify_value(
    obj: Any,
) -> tuple[ValueKind, str, str, dict[str, str | int | bool]]:
    """Classify a value by exact type checks in priority order.

    Returns (value_kind, value_type, summary, metadata).  The caller classifies an
    operand in ``immediate()`` with :func:`_classify_immediate`.
    """
    from pyrung.core.expression import format_expr

    # 1. IndirectExprRef (before IndirectRef — both are dataclasses, no subclass)
    if isinstance(obj, IndirectExprRef):
        return (
            "indirect_expr_ref",
            type(obj).__name__,
            f"IndirectExprRef({obj.block.name}[{type(obj.expr).__name__}])",
            {
                "block_name": obj.block.name,
                "expr_type": type(obj.expr).__name__,
                "expr_dsl": format_expr(obj.expr),
            },
        )

    # 2. IndirectRef
    if isinstance(obj, IndirectRef):
        metadata: dict[str, str | int | bool] = {
            "block_name": obj.block.name,
            "pointer_name": obj.pointer.name,
            "block_start": obj.block.start,
            "block_end": obj.block.end,
            "pointer_default": obj.pointer.default,
        }
        pointer_block = getattr(obj.pointer, "_pyrung_block", None)
        pointer_block_name = getattr(pointer_block, "name", None)
        if isinstance(pointer_block_name, str):
            metadata["pointer_block_name"] = pointer_block_name
        return (
            "indirect_ref",
            type(obj).__name__,
            f"IndirectRef({obj.block.name}[{obj.pointer.name}])",
            metadata,
        )

    # 3. Expression
    if isinstance(obj, Expression):
        return (
            "expression",
            type(obj).__name__,
            f"Expression({type(obj).__name__})",
            {"expr_type": type(obj).__name__, "expr_dsl": format_expr(obj)},
        )

    # 4. IndirectBlockRange (before BlockRange)
    if isinstance(obj, IndirectBlockRange):
        return (
            "indirect_block_range",
            type(obj).__name__,
            f"IndirectBlockRange({obj.block.name})",
            {"block_name": obj.block.name},
        )

    # 5. BlockRange
    if isinstance(obj, BlockRange):
        return (
            "block_range",
            type(obj).__name__,
            f"BlockRange({obj.block.name}[{obj.start}:{obj.end}])",
            {"block_name": obj.block.name, "start": obj.start, "end": obj.end},
        )

    # 6. Condition (and recurse — handled by caller)
    if isinstance(obj, Condition):
        return (
            "condition",
            type(obj).__name__,
            f"Condition({type(obj).__name__})",
            {"condition_type": type(obj).__name__},
        )

    # 7. CopyConverter
    if isinstance(obj, CopyConverter):
        metadata: dict[str, str | int | bool] = {"mode": obj.mode}
        if obj.mode == "text":
            metadata["suppress_zero"] = bool(obj.suppress_zero)
            metadata["exponential"] = bool(obj.exponential)
            metadata["hex"] = obj.hex
            metadata["has_termination_code"] = obj.termination_code is not None
        elif obj.mode == "binary":
            metadata["has_termination_code"] = obj.termination_code is not None
        return (
            "copy_converter",
            type(obj).__name__,
            f"CopyConverter({obj.mode})",
            metadata,
        )

    # 8. Tag
    if isinstance(obj, Tag):
        return (
            "tag",
            type(obj).__name__,
            f"Tag({obj.name}:{obj.type.name})",
            {"tag_name": obj.name, "tag_type": obj.type.name},
        )

    # 9. Literal scalars (bool before int since bool is subclass of int)
    if isinstance(obj, bool):
        return ("literal", "bool", repr(obj), {})
    if obj is None:
        return ("literal", "NoneType", "None", {})
    if isinstance(obj, (int, float, str)):
        return ("literal", type(obj).__name__, repr(obj), {})

    # 10. Enum values
    if isinstance(obj, Enum):
        return (
            "literal",
            type(obj).__name__,
            f"{type(obj).__name__}.{obj.name}",
            {"enum_value": obj.name},
        )

    # 11. Unknown
    return (
        "unknown",
        type(obj).__name__,
        f"Unknown({type(obj).__name__})",
        {},
    )


# ---------------------------------------------------------------------------
# Condition child extraction
# ---------------------------------------------------------------------------


def _condition_children(cond: Condition) -> list[tuple[str, Any]]:
    """Return (child_name, child_value) pairs for a known Condition subclass.

    Unknown subclasses fall back to iterating public attributes in sorted order.
    """
    if isinstance(cond, (AllCondition, AnyCondition)):
        return [(f"conditions[{i}]", child) for i, child in enumerate(cond.conditions)]

    if isinstance(cond, (CompareEq, CompareNe, CompareLt, CompareLe, CompareGt, CompareGe)):
        return [("tag", cond.tag), ("value", cond.value)]

    if isinstance(
        cond,
        (
            IndirectCompareEq,
            IndirectCompareNe,
            IndirectCompareLt,
            IndirectCompareLe,
            IndirectCompareGt,
            IndirectCompareGe,
        ),
    ):
        return [("indirect_ref", cond.indirect_ref), ("value", cond.value)]

    if isinstance(cond, ExprCompare):
        return [("left", cond.left), ("right", cond.right)]

    if isinstance(
        cond,
        (
            BitCondition,
            IntTruthyCondition,
            NormallyClosedCondition,
            RisingEdgeCondition,
            FallingEdgeCondition,
        ),
    ):
        return [("tag", cond.tag)]

    # Unknown condition: iterate public attributes in sorted key order
    children: list[tuple[str, Any]] = []
    for key in sorted(vars(cond)):
        if key.startswith("_"):
            continue
        val = getattr(cond, key)
        if isinstance(val, (list, tuple)):
            for i, item in enumerate(val):
                children.append((f"{key}[{i}]", item))
        else:
            children.append((key, val))
    return children


def body_row_paths(body_rung: Rung, prefix: str) -> Iterator[tuple[str, Rung, list[Condition]]]:
    """Yield the path, the row and its own contacts for a For body rung and each branch in it.

    The body rung's path is *prefix*.  A branch adds ``.branch[N]`` to the path of the row
    that it hangs from.  The validation walker and CLICK validation name a body contact by
    these paths, so both must build them here.
    """
    yield prefix, body_rung, body_rung._conditions[body_rung._branch_condition_start :]
    for index, branch in enumerate(body_rung._branches):
        yield from body_row_paths(branch, f"{prefix}.branch[{index}]")


# ---------------------------------------------------------------------------
# Operand walk
# ---------------------------------------------------------------------------


def walk_rung_operands(
    rungs: Iterable[Rung],
    visit: Callable[[Any], None],
    *,
    on_instruction: Callable[[Any], None] | None = None,
) -> None:
    """Call *visit* on each operand the *rungs* run, in a fixed order, once each.

    The compiled kernel takes its tags from this walk.  It covers rung conditions, each
    instruction's declared fields (an instruction that declares none gives its public
    attributes), branches, an instruction's nested ``instructions`` and the conditions of
    a for-loop's body rungs and their branches.  An operand is a ``Tag``, a pointer
    (``IndirectRef``, ``IndirectExprRef``), or a range (``BlockRange``,
    ``IndirectBlockRange``).  The walk visits a pointer's or an indirect range's own
    operands after it, and leaves a static range to *visit*.  A Math's
    ``source_expression`` is no declared field.  What it names runs only where something
    else runs it.

    *on_instruction*, when given, is called on each instruction the walk enters, a
    branch's and a nested one included, before its operands.
    """
    from pyrung.core.instruction.control import ForLoopInstruction, iter_body_rows
    from pyrung.core.rung import Rung as LogicRung

    seen_values: set[int] = set()

    def walk_rung(rung: Rung) -> None:
        for cond in rung._conditions:
            walk_value(cond)
        for item in rung._execution_items:
            if isinstance(item, LogicRung):
                walk_rung(item)
            else:
                walk_instruction(item)

    def walk_instruction(instr: Any) -> None:
        if on_instruction is not None:
            on_instruction(instr)
        fields = _instruction_fields(instr)
        if fields is None:
            for key in sorted(vars(instr)):
                if key.startswith("_"):
                    continue
                walk_value(getattr(instr, key))
        else:
            for key in fields:
                walk_value(getattr(instr, key))
        if hasattr(instr, "oneshot"):
            walk_value(instr.oneshot)
        if hasattr(instr, "_ins"):
            ins = instr._ins
            if isinstance(ins, dict):
                for key in sorted(ins, key=repr):
                    walk_value(ins[key])
        if hasattr(instr, "_outs"):
            outs = instr._outs
            if isinstance(outs, dict):
                for key in sorted(outs, key=repr):
                    walk_value(outs[key])
        child_instructions = getattr(instr, "instructions", None)
        if isinstance(child_instructions, list):
            for child in child_instructions:
                walk_instruction(child)
        # The contacts of forloop body rungs and their branches live on the rows,
        # not on any instruction in the flat ``instructions`` view.
        if isinstance(instr, ForLoopInstruction):
            for row in iter_body_rows(instr):
                for cond in row._conditions:
                    walk_value(cond)

    def walk_value(value: Any) -> None:
        value = operand_object(value)
        value_id = id(value)
        if value_id in seen_values:
            return
        seen_values.add(value_id)

        if isinstance(value, ImmediateRef):
            walk_value(value.value)
            return

        if isinstance(value, Tag | BlockRange):
            visit(value)
            return

        if isinstance(value, IndirectRef):
            visit(value)
            walk_value(value.pointer)
            return

        if isinstance(value, IndirectExprRef):
            visit(value)
            walk_value(value.expr)
            return

        if isinstance(value, IndirectBlockRange):
            visit(value)
            walk_value(value.start_expr)
            walk_value(value.end_expr)
            return

        if isinstance(value, CopyConverter):
            return

        if isinstance(value, Condition):
            for _, child in _condition_children(value):
                walk_value(child)
            return

        if isinstance(value, Expression):
            for key in sorted(vars(value)):
                if key.startswith("_"):
                    continue
                walk_value(getattr(value, key))
            return

        if isinstance(value, dict):
            for key in sorted(value, key=repr):
                walk_value(value[key])
            return

        if isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                walk_value(item)

    for rung in rungs:
        walk_rung(rung)


# ---------------------------------------------------------------------------
# Walker implementation
# ---------------------------------------------------------------------------


class _Walker:
    """Internal walker state — one instance per walk_program() call."""

    __slots__ = ("_body_rung_counts", "_facts", "_seen")

    def __init__(self) -> None:
        self._facts: list[OperandFact] = []
        self._seen: set[tuple[int, str]] = set()
        self._body_rung_counts: dict[tuple[FactScope, str | None, int, tuple[int, ...]], int] = {}

    # -- public entry point ------------------------------------------------

    def walk(self, program: Program) -> ProgramFacts:
        # 1. Main rungs in list order
        for rung_index, rung in enumerate(program.rungs):
            self._walk_rung(rung, "main", None, rung_index, ())

        # 2. Subroutines in sorted name order
        for sub_name in sorted(program.subroutines):
            for rung_index, rung in enumerate(program.subroutines[sub_name]):
                self._walk_rung(rung, "subroutine", sub_name, rung_index, ())

        return ProgramFacts(operands=tuple(self._facts))

    # -- rung traversal ----------------------------------------------------

    def _walk_rung(
        self,
        rung: Rung,
        scope: FactScope,
        subroutine: str | None,
        rung_index: int,
        branch_path: tuple[int, ...],
    ) -> None:
        # Conditions first
        conditions = rung._conditions
        for cond_idx, cond in enumerate(conditions):
            cond_path = "condition" if len(conditions) == 1 else f"condition[{cond_idx}]"
            self._walk_value(
                cond, scope, subroutine, rung_index, branch_path, None, None, cond_path
            )

        # Instructions in order
        for instr_idx, instr in enumerate(rung._instructions):
            self._walk_instruction(instr, scope, subroutine, rung_index, branch_path, instr_idx)

        # Branches in list order (recursive)
        for branch_idx, branch_rung in enumerate(rung._branches):
            self._walk_rung(
                branch_rung,
                scope,
                subroutine,
                rung_index,
                branch_path + (branch_idx,),
            )

    # -- instruction traversal ---------------------------------------------

    def _walk_instruction(
        self,
        instr: Any,
        scope: FactScope,
        subroutine: str | None,
        rung_index: int,
        branch_path: tuple[int, ...],
        instr_idx: int,
    ) -> None:
        class_name = type(instr).__name__

        if class_name in {"FunctionCallInstruction", "EnabledFunctionCallInstruction"}:
            self._walk_function_call_instruction(
                instr,
                scope,
                subroutine,
                rung_index,
                branch_path,
                instr_idx,
                class_name,
            )
            return

        fields = _instruction_fields(instr)

        if fields is None:
            # Unknown instruction — emit one unknown fact
            loc = ProgramLocation(
                scope=scope,
                subroutine=subroutine,
                rung_index=rung_index,
                branch_path=branch_path,
                instruction_index=instr_idx,
                instruction_type=class_name,
                arg_path="instruction",
            )
            self._facts.append(
                OperandFact(
                    location=loc,
                    value_kind="unknown",
                    value_type=class_name,
                    summary=f"Unknown({class_name})",
                    metadata={"class_name": class_name},
                )
            )
            return

        for field_name in fields:
            value = getattr(instr, field_name)
            self._walk_value(
                value,
                scope,
                subroutine,
                rung_index,
                branch_path,
                instr_idx,
                class_name,
                f"instruction.{field_name}",
            )

        # Capture oneshot flag for OneShotMixin instructions
        if hasattr(instr, "oneshot"):
            self._walk_value(
                instr.oneshot,
                scope,
                subroutine,
                rung_index,
                branch_path,
                instr_idx,
                class_name,
                "instruction.oneshot",
            )

        # ForLoopInstruction captures nested child instructions.
        if class_name == "ForLoopInstruction":
            # Body-rung and body-branch contacts (each rung's own) are
            # contacts of the rung holding the loop, numbered apart from its own.
            site = (scope, subroutine, rung_index, branch_path)
            for body_rung in instr.body_rungs:
                body_idx = self._body_rung_counts.get(site, 0)
                self._body_rung_counts[site] = body_idx + 1
                for path, _row, local in body_row_paths(body_rung, f"body_rung[{body_idx}]"):
                    for cond_idx, cond in enumerate(local):
                        self._walk_value(
                            cond,
                            scope,
                            subroutine,
                            rung_index,
                            branch_path,
                            None,
                            None,
                            f"{path}.condition[{cond_idx}]",
                        )
            for child_instr in instr.instructions:
                self._walk_instruction(
                    child_instr,
                    scope,
                    subroutine,
                    rung_index,
                    branch_path,
                    instr_idx,
                )

    def _walk_function_call_instruction(
        self,
        instr: Any,
        scope: FactScope,
        subroutine: str | None,
        rung_index: int,
        branch_path: tuple[int, ...],
        instr_idx: int,
        class_name: str,
    ) -> None:
        # Function object and optional enable condition are captured via field map.
        fields = _instruction_fields(instr)
        if fields is None:
            raise RuntimeError(f"Missing declared fields for {class_name}")

        for field_name in fields:
            if field_name in {"_ins", "_outs"}:
                continue
            self._walk_value(
                getattr(instr, field_name),
                scope,
                subroutine,
                rung_index,
                branch_path,
                instr_idx,
                class_name,
                f"instruction.{field_name}",
            )

        # Dict entries are captured as explicit keyed paths for deterministic analysis.
        ins = getattr(instr, "_ins", {})
        if isinstance(ins, dict):
            for key in sorted(ins):
                self._walk_value(
                    ins[key],
                    scope,
                    subroutine,
                    rung_index,
                    branch_path,
                    instr_idx,
                    class_name,
                    f"instruction.ins[{key!r}]",
                )

        outs = getattr(instr, "_outs", {})
        if isinstance(outs, dict):
            for key in sorted(outs):
                self._walk_value(
                    outs[key],
                    scope,
                    subroutine,
                    rung_index,
                    branch_path,
                    instr_idx,
                    class_name,
                    f"instruction.outs[{key!r}]",
                )

        if hasattr(instr, "oneshot"):
            self._walk_value(
                instr.oneshot,
                scope,
                subroutine,
                rung_index,
                branch_path,
                instr_idx,
                class_name,
                "instruction.oneshot",
            )

    # -- value classification + recursive descent --------------------------

    def _walk_value(
        self,
        obj: Any,
        scope: FactScope,
        subroutine: str | None,
        rung_index: int,
        branch_path: tuple[int, ...],
        instr_idx: int | None,
        instr_type: str | None,
        arg_path: str,
    ) -> None:
        inner, immediate = operand_parts(obj)
        if immediate:
            # The guard keys on the ImmediateRef that the author passed.
            key = obj.wrapper
        elif isinstance(inner, ImmediateRef):
            # A raw immediate(): a contact, or the formula of math() with a lone operand.
            key, inner, immediate = inner, inner.value, True
        else:
            # The guard keys on the object and its argument path, across the whole
            # program.  So when two copies write one tag, the walk records one fact for
            # that tag.
            key = inner
        seen_key = (id(key), arg_path)
        if seen_key in self._seen:
            return
        self._seen.add(seen_key)

        if immediate:
            kind, value_type, summary, metadata = _classify_immediate(inner)
        else:
            kind, value_type, summary, metadata = _classify_value(inner)

        loc = ProgramLocation(
            scope=scope,
            subroutine=subroutine,
            rung_index=rung_index,
            branch_path=branch_path,
            instruction_index=instr_idx,
            instruction_type=instr_type,
            arg_path=arg_path,
        )
        self._facts.append(
            OperandFact(
                location=loc,
                value_kind=kind,
                value_type=value_type,
                summary=summary,
                metadata=metadata,
            )
        )

        # Recurse into condition children
        if kind == "condition" and isinstance(inner, Condition):
            for child_name, child_val in _condition_children(inner):
                self._walk_value(
                    child_val,
                    scope,
                    subroutine,
                    rung_index,
                    branch_path,
                    instr_idx,
                    instr_type,
                    f"{arg_path}.{child_name}",
                )

        if immediate:
            self._walk_value(
                inner,
                scope,
                subroutine,
                rung_index,
                branch_path,
                instr_idx,
                instr_type,
                f"{arg_path}.value",
            )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def walk_program(program: Program) -> ProgramFacts:
    """Walk a Program and extract all operand/condition facts.

    Returns a ProgramFacts containing deterministic, ordered OperandFact tuples
    covering every instruction argument and rung condition in the program.

    This function is policy-free: it classifies values but makes no decisions
    about allowed/disallowed usage.
    """
    return _Walker().walk(program)
