"""Strict prevalidation helpers for Click ladder export."""

from __future__ import annotations

import warnings
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, NoReturn

from laddercodec import CSV_HEADER, Next

from pyrung.click._topology import Leaf, Parallel, Series, SPNode, make_compound, trees_equal
from pyrung.click.as_drawn import AsDrawnInstruction
from pyrung.click.codegen.analyzer import _analyze_rungs
from pyrung.click.codegen.constants import _PIN_RE
from pyrung.click.codegen.models import _AnalyzedRung, _PinInfo
from pyrung.click.codegen.parser import _raw_rungs, _read_rows
from pyrung.click.codegen.shaping import emitted_logic_mismatch
from pyrung.click.validation.findings import (
    _NEVER_EXPORTED,
    CLK_AS_DRAWN,
    CLK_FILL_REAL_PAST_RANGE,
    CLK_NESTED_CALL,
    CLK_NOP_NO_COIL,
    CLK_PTR_PAST_BANK,
    CLK_RETENTIVE_INITIAL_VALUE,
    CLK_STEP_LIMIT,
    CLK_TEXT_PAST_BANK,
    CLK_TEXT_PAST_BLOCK,
    CLK_TXT_INITIAL_VALUE,
)
from pyrung.core.condition import AllCondition, AnyCondition, Condition, text_window_of
from pyrung.core.instruction import ForLoopInstruction
from pyrung.core.rung import Rung
from pyrung.core.validation._common import rung_path

from ._loop_items import is_own_rung, loop_item_rung
from .types import Issue, LadderExportError

if TYPE_CHECKING:
    from collections.abc import Collection

    from pyrung.click.tag_map import TagMap
    from pyrung.core.program import Program


@dataclass(frozen=True)
class _ScopeOutput:
    af_token: str
    condition_tree: SPNode | None
    pins: tuple[_PinInfo, ...]


# ---- Strict prevalidation mixin ----
class _ValidationMixin:
    """Run strict checks before lowering ladder logic into Click CSV rows."""

    _tag_map: TagMap
    _program: Program

    if TYPE_CHECKING:

        def _raise_issue(self, *, path: str, message: str, source: Any) -> NoReturn: ...

    def _run_precheck(self, allow: Collection[str] = ()) -> list[str]:
        """Refuse the export on any finding not allowed.

        Return the warnings to give once the export succeeds.  This way a store that the
        render then refuses gets no warning before its error.
        """
        report = self._tag_map.validate(self._program, mode="strict")
        # We intentionally fail on warnings and hints to keep export deterministic.
        findings = [*report.errors, *report.warnings, *report.hints]
        # The step count is the whole project's, and an estimate.  Rows over the limit
        # still render faithfully, so it warns instead of refusing.  These warn too:
        # - A text past its block, which a CLICK writes on into the bank.
        # - A text past its bank, unless it is a constant into TXT, which the render refuses.
        #   CLICK's Copy accepts a register source, which saves no end address.
        # - A pointer that can run past its bank, because CLICK takes the write.
        # - A rung whose contacts feed only a NOP, because CLICK keeps it.
        # - A TXT initial value that a CLICK loads as a different character.  The nickname
        #   file keeps the character that the program shows.
        # - A default on a retentive tag, which a CLICK keeps and never loads.
        # - A Fill of a real into TXTs, which a CLICK accepts and writes past its range.
        # - An as_drawn() rung, which CLICK saved although its Syntax Check refuses it.
        warn_only = (
            CLK_AS_DRAWN,
            CLK_FILL_REAL_PAST_RANGE,
            CLK_STEP_LIMIT,
            CLK_TEXT_PAST_BANK,
            CLK_TEXT_PAST_BLOCK,
            CLK_PTR_PAST_BANK,
            CLK_NOP_NO_COIL,
            CLK_RETENTIVE_INITIAL_VALUE,
            CLK_TXT_INITIAL_VALUE,
        )
        # The step limit warns whatever *allow* holds.  The strict report ranks every
        # finding as an error.  The export only warns for these, so their text says warning.
        pending = [
            str(replace(finding.display, severity="warning"))
            for finding in findings
            if finding.code in warn_only
            and (finding.code == CLK_STEP_LIMIT or finding.code not in allow)
        ]
        # A nested call is refused below, with its source location. The export refuses a
        # finding in _NEVER_EXPORTED even when *allow* names it.
        findings = [
            f
            for f in findings
            if f.code in _NEVER_EXPORTED or f.code not in (*warn_only, CLK_NESTED_CALL, *allow)
        ]
        if findings:
            issues: list[Issue] = []
            for finding in findings:
                issues.append(
                    {
                        "path": finding.location,
                        "message": str(finding),
                        "source_file": None,
                        "source_line": None,
                    }
                )
            raise LadderExportError(issues)

        # Click ladder v1 does not support nested call instructions.
        for subroutine_name in sorted(self._program.subroutines):
            for rung_index, rung in enumerate(self._program.subroutines[subroutine_name]):
                self._assert_no_nested_subroutine_calls(
                    rung,
                    path=rung_path(subroutine_name, rung_index),
                )
        return pending

    @staticmethod
    def _give_precheck_warnings(pending: list[str]) -> None:
        for message in pending:
            # Five frames up is the user's pyrung_to_ladder() call.
            warnings.warn(message, stacklevel=5)

    def _assert_no_nested_subroutine_calls(self, rung: Rung, *, path: str) -> None:
        for instruction_index, instruction in enumerate(rung._instructions):
            instruction_path = (
                f"{path}.instruction[{instruction_index}]({type(instruction).__name__})"
            )
            self._assert_no_nested_subroutine_calls_in_instruction(
                instruction,
                path=instruction_path,
            )

        for branch_index, branch in enumerate(rung._branches):
            self._assert_no_nested_subroutine_calls(
                branch,
                path=f"{path}.branch[{branch_index}]",
            )

    def _assert_no_nested_subroutine_calls_in_instruction(
        self,
        instruction: Any,
        *,
        path: str,
    ) -> None:
        if type(instruction).__name__ == "CallInstruction":
            self._raise_issue(
                path=path,
                message=(
                    "This call() is inside a subroutine. CLICK does not support nested "
                    "subroutine calls. Call both subroutines from the main program."
                ),
                source=instruction,
            )

        if type(instruction).__name__ != "ForLoopInstruction":
            return

        for child_index, child_instruction in enumerate(getattr(instruction, "instructions", ())):
            child_path = f"{path}.instruction[{child_index}]({type(child_instruction).__name__})"
            self._assert_no_nested_subroutine_calls_in_instruction(
                child_instruction,
                path=child_path,
            )


def _rung_comments(rung: Rung) -> list[str | None]:
    """Return a rung's comment, then its forloop body rungs' (nested loops included).

    The comment of an ``as_drawn()`` rung says why CLICK refuses it. The export writes the
    comment rows of ``as_drawn()`` in its place, and the AF check compares those rows. So
    such a rung gives None.
    """

    def comment(item: Rung) -> str | None:
        if any(isinstance(i, AsDrawnInstruction) for i in item._instructions):
            return None
        return item.comment

    comments: list[str | None] = [comment(rung)]

    def _loop(loop: ForLoopInstruction) -> None:
        for item in loop.body:
            if isinstance(item, Rung):
                comments.append(comment(item))
                for instruction in item._instructions:
                    if isinstance(instruction, ForLoopInstruction):
                        _loop(instruction)
            elif isinstance(item, ForLoopInstruction):
                _loop(item)

    for instruction in rung._instructions:
        if isinstance(instruction, ForLoopInstruction):
            _loop(instruction)
    return comments


class _RoundTripValidationMixin:
    """Round-trip emitted ladder rows back through the analyzer and compare semantics."""

    if TYPE_CHECKING:
        _program: Program
        _tag_map: TagMap

        def _raise_issue(self, *, path: str, message: str, source: Any) -> NoReturn: ...
        def _for_token(self, instruction: Any, *, path: str) -> str: ...
        def _render_operand(self, value: Any, *, path: str, source: Any) -> str: ...
        def _pin_specs(
            self, instruction: Any, *, path: str
        ) -> list[tuple[str, Condition, str]]: ...
        def _instruction_token(self, instruction: Any, *, path: str) -> str: ...
        def _condition_leaf_token(self, condition: Condition, *, path: str) -> str: ...
        def _normalize_branching_rung(self, rung: Rung, *, path: str | None = None) -> Rung: ...
        def _series_tree(self, *nodes: SPNode | None) -> SPNode | None: ...

    def _validate_scope_roundtrip(
        self,
        *,
        source_rungs: list[Rung],
        rendered_rows: list[tuple[str, ...]],
        scope: str,
        subroutine_name: str | None,
    ) -> None:
        """Fail loudly when emitted CSV rows lose rung semantics."""
        rows = [CSV_HEADER, *rendered_rows]
        in_subroutine = subroutine_name is not None
        source_name = f'Subroutine "{subroutine_name}"' if in_subroutine else "Main program"
        # The export checks its own rows, so a raw() there is no news to the author.
        read = _read_rows(rows, program=source_name)
        written = _raw_rungs(read, typed_quotes=False)
        actual_rungs = _analyze_rungs(
            written,
            source_name=source_name,
            subroutine=in_subroutine,
            warn_raw=False,
        )
        # The importer rewrites a text that holds a quote before it analyzes the rows, so
        # the check analyzes the rewritten rows.
        imported = _raw_rungs(read)
        imported_rungs = (
            actual_rungs
            if all(
                (a.afs, list(a.contacts.values())) == (b.afs, list(b.contacts.values()))
                for a, b in zip(imported, written, strict=True)
            )
            else _analyze_rungs(
                imported, source_name=source_name, subroutine=in_subroutine, warn_raw=False
            )
        )
        scope_path = f"subroutine[{subroutine_name}]" if scope == "subroutine" else "main"

        # The rows must also come back as the same logic through codegen.
        # ladder_to_pyrung renders the blocks that this check walks.
        mismatch = emitted_logic_mismatch(imported_rungs)
        if mismatch is not None:
            self._raise_issue(
                path=scope_path,
                message=(
                    "CSV round-trip validation failed: importing these rows would change "
                    f"the rung logic: {mismatch}"
                ),
                source=source_rungs[0] if source_rungs else None,
            )
        expected_comments = [
            comment for rung in source_rungs for comment in _rung_comments(rung) if comment
        ]
        actual_comments = [
            rung.comment
            for rung in actual_rungs
            if rung.comment is not None
            and not any(i.af_token.startswith("as_drawn(") for i in rung.instructions)
        ]

        if actual_comments != expected_comments:
            self._raise_issue(
                path=scope_path,
                message=(
                    "CSV round-trip validation failed: "
                    f"comment sequence mismatch: expected {expected_comments!r}, got {actual_comments!r}"
                ),
                source=source_rungs[0] if source_rungs else None,
            )

        expected = self._expected_scope_outputs(
            source_rungs,
            scope=scope,
            subroutine_name=subroutine_name,
        )
        actual = self._flatten_analyzed_outputs(actual_rungs)

        if len(actual) != len(expected):
            source = (
                source_rungs[min(len(source_rungs) - 1, len(expected) - 1)]
                if source_rungs
                else None
            )
            self._raise_issue(
                path=scope_path,
                message=(
                    "CSV round-trip validation failed: output object count mismatch: "
                    f"expected {len(expected)}, got {len(actual)}"
                ),
                source=source,
            )

        for output_index, (expected_output, actual_output) in enumerate(
            zip(expected, actual, strict=True)
        ):
            output_path = (
                f"subroutine[{subroutine_name}].output[{output_index}]"
                if scope == "subroutine"
                else f"main.output[{output_index}]"
            )
            source = (
                source_rungs[min(output_index, len(source_rungs) - 1)] if source_rungs else None
            )
            self._compare_scope_output(
                expected=expected_output,
                actual=actual_output,
                path=output_path,
                source=source,
            )

    def _expected_scope_outputs(
        self,
        rungs: list[Rung],
        *,
        scope: str,
        subroutine_name: str | None,
    ) -> list[_ScopeOutput]:
        outputs: list[_ScopeOutput] = []
        for rung_index, rung in enumerate(rungs):
            base_path = rung_path(subroutine_name if scope == "subroutine" else None, rung_index)
            outputs.extend(self._expected_outputs_for_rung(rung, path=base_path))
        return outputs

    def _expected_outputs_for_rung(self, rung: Rung, *, path: str) -> list[_ScopeOutput]:
        for instruction in rung._instructions:
            if isinstance(instruction, AsDrawnInstruction):
                return [_ScopeOutput(af_token=instruction.token, condition_tree=None, pins=())]
        if any(
            type(instruction).__name__ == "ForLoopInstruction" for instruction in rung._instructions
        ):
            instruction = rung._instructions[0]
            if not isinstance(instruction, ForLoopInstruction):
                self._raise_issue(
                    path=f"{path}.instruction[0]",
                    message="Internal error: expected ForLoopInstruction.",
                    source=instruction,
                )
            for_token = self._for_token(
                instruction, path=f"{path}.instruction[0](ForLoopInstruction)"
            )
            outputs = [
                _ScopeOutput(
                    af_token=for_token,
                    condition_tree=self._conditions_to_tree(
                        list(rung._conditions),
                        path=f"{path}.condition",
                    ),
                    pins=(),
                )
            ]
            for child_index, child_instruction in enumerate(instruction.body):
                child_path = f"{path}.instruction[0](ForLoopInstruction).body[{child_index}]({type(child_instruction).__name__})"
                if is_own_rung(child_instruction):
                    outputs.extend(
                        self._expected_outputs_for_rung(
                            loop_item_rung(child_instruction), path=child_path
                        )
                    )
                    continue
                outputs.append(
                    _ScopeOutput(
                        af_token=self._instruction_token(child_instruction, path=child_path),
                        condition_tree=None,
                        pins=tuple(self._expected_pin_infos(child_instruction, path=child_path)),
                    )
                )
            outputs.append(_ScopeOutput(af_token=Next().to_csv(), condition_tree=None, pins=()))
            return outputs

        normalized = self._normalize_branching_rung(rung) if rung._branches else rung
        if not normalized._instructions and not normalized._branches:
            return [
                _ScopeOutput(
                    af_token="NOP",
                    condition_tree=self._conditions_to_tree(
                        list(normalized._conditions),
                        path=f"{path}.condition",
                    ),
                    pins=(),
                )
            ]

        outputs: list[_ScopeOutput] = []
        for tree, instruction, instruction_path in self._collect_expected_output_trees(
            normalized,
            path=path,
        ):
            outputs.append(
                _ScopeOutput(
                    af_token=self._instruction_token(instruction, path=instruction_path),
                    condition_tree=tree,
                    pins=tuple(self._expected_pin_infos(instruction, path=instruction_path)),
                )
            )
        return outputs

    def _flatten_analyzed_outputs(self, rungs: list[_AnalyzedRung]) -> list[_ScopeOutput]:
        outputs: list[_ScopeOutput] = []
        for rung in rungs:
            for instruction in rung.instructions:
                outputs.append(
                    _ScopeOutput(
                        af_token=instruction.af_token,
                        condition_tree=self._series_tree(
                            rung.condition_tree, instruction.branch_tree
                        ),
                        pins=tuple(instruction.pins),
                    )
                )
        return outputs

    def _compare_scope_output(
        self,
        *,
        expected: _ScopeOutput,
        actual: _ScopeOutput,
        path: str,
        source: Any,
    ) -> None:
        if expected.af_token != actual.af_token:
            self._raise_issue(
                path=path,
                message=(
                    "CSV round-trip validation failed: "
                    f"AF mismatch: expected {expected.af_token!r}, got {actual.af_token!r}"
                ),
                source=source,
            )

        if not trees_equal(expected.condition_tree, actual.condition_tree):
            self._raise_issue(
                path=f"{path}.condition",
                message=(
                    "CSV round-trip validation failed: "
                    f"condition tree mismatch: expected {self._tree_debug(expected.condition_tree)}, "
                    f"got {self._tree_debug(actual.condition_tree)}"
                ),
                source=source,
            )

        if len(expected.pins) != len(actual.pins):
            self._raise_issue(
                path=f"{path}.pin",
                message=(
                    "CSV round-trip validation failed: "
                    f"pin count mismatch: expected {len(expected.pins)}, got {len(actual.pins)}"
                ),
                source=source,
            )

        for pin_index, (expected_pin, actual_pin) in enumerate(
            zip(expected.pins, actual.pins, strict=True)
        ):
            self._compare_pin_info(
                expected=expected_pin,
                actual=actual_pin,
                path=f"{path}.pin[{pin_index}]",
                source=source,
            )

    def _collect_expected_output_trees(
        self,
        rung: Rung,
        *,
        path: str,
        prefix_tree: SPNode | None = None,
    ) -> list[tuple[SPNode | None, Any, str]]:
        local_conditions = list(rung._conditions[rung._branch_condition_start :])
        local_tree = self._conditions_to_tree(local_conditions, path=f"{path}.condition")
        current_tree = self._series_tree(prefix_tree, local_tree)

        outputs: list[tuple[SPNode | None, Any, str]] = []
        instruction_index_by_id = {id(item): idx for idx, item in enumerate(rung._instructions)}
        branch_index_by_id = {id(item): idx for idx, item in enumerate(rung._branches)}

        for item in rung._execution_items:
            if isinstance(item, Rung):
                branch_idx = branch_index_by_id[id(item)]
                outputs.extend(
                    self._collect_expected_output_trees(
                        item,
                        path=f"{path}.branch[{branch_idx}]",
                        prefix_tree=current_tree,
                    )
                )
                continue

            instruction_idx = instruction_index_by_id[id(item)]
            outputs.append(
                (
                    current_tree,
                    item,
                    f"{path}.instruction[{instruction_idx}]({type(item).__name__})",
                )
            )

        return outputs

    def _conditions_to_tree(
        self,
        conditions: list[Condition],
        *,
        path: str,
    ) -> SPNode | None:
        nodes = [
            self._condition_to_tree(condition, path=f"{path}[{index}]")
            for index, condition in enumerate(conditions)
        ]
        if not nodes:
            return None
        return make_compound(nodes, Series)

    def _condition_to_tree(self, condition: Condition, *, path: str) -> SPNode:
        condition = text_window_of(condition)
        if isinstance(condition, AllCondition):
            children = [
                self._condition_to_tree(child, path=f"{path}.all[{index}]")
                for index, child in enumerate(condition.conditions)
            ]
            return make_compound(children, Series)
        if isinstance(condition, AnyCondition):
            children = [
                self._condition_to_tree(child, path=f"{path}.any[{index}]")
                for index, child in enumerate(condition.conditions)
            ]
            return make_compound(children, Parallel)
        from pyrung.click.codegen._syntax import _immediate_wrapper

        # The importer reads X001.immediate as immediate(X001), so the check compares that form.
        return Leaf(_immediate_wrapper(self._condition_leaf_token(condition, path=path)))

    def _expected_pin_infos(self, instruction: Any, *, path: str) -> list[_PinInfo]:
        pins: list[_PinInfo] = []
        for pin_index, (pin_name, condition, pin_token) in enumerate(
            self._pin_specs(instruction, path=path)
        ):
            match = _PIN_RE.match(pin_token)
            if match is None:
                self._raise_issue(
                    path=f"{path}.pin[{pin_index}]",
                    message=f"Internal error: invalid pin token {pin_token!r}.",
                    source=instruction,
                )
            pins.append(
                _PinInfo(
                    name=pin_name,
                    arg=match.group(2),
                    conditions=[],
                    condition_tree=self._condition_to_tree(
                        condition,
                        path=f"{path}.pin[{pin_name}]",
                    ),
                )
            )
        return pins

    def _compare_pin_info(
        self,
        *,
        expected: _PinInfo,
        actual: _PinInfo,
        path: str,
        source: Any,
    ) -> None:
        if expected.name != actual.name or expected.arg != actual.arg:
            self._raise_issue(
                path=path,
                message=(
                    "CSV round-trip validation failed: "
                    f"pin mismatch: expected .{expected.name}({expected.arg}), "
                    f"got .{actual.name}({actual.arg})"
                ),
                source=source,
            )

        if not trees_equal(expected.condition_tree, actual.condition_tree):
            self._raise_issue(
                path=path,
                message=(
                    "CSV round-trip validation failed: "
                    f"pin condition mismatch: expected {self._tree_debug(expected.condition_tree)}, "
                    f"got {self._tree_debug(actual.condition_tree)}"
                ),
                source=source,
            )

    @staticmethod
    def _tree_debug(tree: SPNode | None) -> str:
        if tree is None:
            return "None"
        if isinstance(tree, Leaf):
            return repr(tree.label)
        kind = "AND" if isinstance(tree, Series) else "OR"
        inner = ", ".join(_RoundTripValidationMixin._tree_debug(child) for child in tree.children)
        return f"{kind}({inner})"


__all__ = ["_RoundTripValidationMixin", "_ValidationMixin"]
