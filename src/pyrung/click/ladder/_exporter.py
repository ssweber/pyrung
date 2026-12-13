"""Click ladder CSV export helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NoReturn

from laddercodec import CSV_HEADER, Code, End, Finding, Project, Return, StepCount, check, steps
from laddercodec import Program as LcProgram
from laddercodec import Rung as LcRung

from pyrung.click._topology import (
    Leaf,
    Series,
    SPNode,
    as_series_children,
    factor_outputs,
    make_compound,
)
from pyrung.click.as_drawn import WIRING_CODES, AsDrawnInstruction
from pyrung.click.validation.findings import (
    CLK_FORLOOP_INNER_ONESHOT,
    CLK_FORLOOP_NESTING_DEPTH,
    CLK_FORLOOP_RETURN_INSIDE,
    CLK_NESTED_CALL,
    check_allowed_codes,
)
from pyrung.click.validation.portability import _subroutine_name_problems
from pyrung.core.condition import AllCondition, AnyCondition, Condition, text_window_of
from pyrung.core.rung import Rung, dsl_call
from pyrung.core.validation._common import rung_path

from ._solve_order import MovedRead, ReadOrder
from .instructions import _InstructionMixin
from .layout import _Item, _LayoutMixin, assert_no_column_a_vertical
from .translator import _TranslatorMixin
from .types import (
    ExportSummary,
    LadderBundle,
    LadderExportError,
    LadderRungSource,
    LadderSourceSpan,
    _RenderError,
)
from .validator import _RoundTripValidationMixin, _ValidationMixin

if TYPE_CHECKING:
    from collections.abc import Collection

    from pyrung.click.tag_map import TagMap
    from pyrung.core.program import Program


# The name that laddercodec's check() gives the main program in a finding.
_MAIN_PROGRAM = "Main Program"

# The check() codes that each pyrung code also reports. Allowing the pyrung code lets
# those findings through, so an allowed pyrung finding still exports.
_CHECK_CODES = {
    CLK_FORLOOP_NESTING_DEPTH: (Code.FOR_NESTING_DEPTH,),
    CLK_FORLOOP_INNER_ONESHOT: (Code.ONESHOT_INSIDE_LOOP,),
    CLK_FORLOOP_RETURN_INSIDE: (Code.RETURN_INSIDE_LOOP,),
    CLK_NESTED_CALL: (Code.NESTED_CALL,),
}

# A finding about one cell starts with the cell, such as "row 3, column AF: " or
# "row 3, column D in CLICK's numbering: ". The issue's
# path already says where the finding is, so the export drops it.
_CELL_PREFIX = re.compile(r"^row \d+, column [A-Z]+(?: in CLICK's numbering)?: ")


def _finding_message(finding: Finding) -> str:
    """Return the text of a ``check()`` finding as a sentence, without the cell it names."""
    message = _CELL_PREFIX.sub("", finding.message, count=1)
    return message[:1].upper() + message[1:]


@dataclass(frozen=True)
class _ConditionLeafKey:
    """SP-tree leaf label that preserves the original condition for rebuilding."""

    condition: Condition = field(compare=False)
    signature: str


# ---- Public entrypoint ----
def build_ladder_bundle(
    tag_map: TagMap,
    program: Program,
    *,
    index: bool = False,
    validate: bool = True,
    allow: Collection[str] = (),
) -> LadderBundle:
    """Render a `Program` into deterministic Click ladder CSV row matrices."""
    check_allowed_codes(allow)
    return _LadderExporter(tag_map=tag_map, program=program, index=index).export(
        validate=validate, allow=allow
    )


def lay_out_program(tag_map: TagMap, program: Program) -> list[tuple[str, list[LcRung]]]:
    """Lay out *program* as ``build_ladder_bundle(..., validate=False)`` does, for validation.

    Return each program's name with its CLICK rungs, main first. Raise ``LadderExportError``
    for each rung that the export refuses, apart from a rung that only ``csv_rows()`` would
    refuse.
    """
    exporter = _LadderExporter(tag_map=tag_map, program=program)
    exporter._cells_only = True
    exporter.export(validate=False)
    return exporter._programs


def click_project(programs: list[tuple[str, list[LcRung]]]) -> Project:
    """Return *programs*, main first, as one laddercodec ``Project``."""
    (main_name, main_rungs), *subroutines = programs
    return Project(
        main=LcProgram(main_name, 1, main_rungs),
        subroutines=[
            LcProgram(name, index, rungs)
            for index, (name, rungs) in enumerate(subroutines, start=2)
        ],
    )


def program_steps(tag_map: TagMap, program: Program) -> StepCount:
    """Return laddercodec's count of the CLICK program steps that *program* exports to."""
    return steps(click_project(lay_out_program(tag_map, program)))


# ---- Orchestrator ----
class _LadderExporter(
    _RoundTripValidationMixin,
    _ValidationMixin,
    _LayoutMixin,
    _InstructionMixin,
    _TranslatorMixin,
):
    """Facade that orchestrates validation, layout, and token rendering."""

    # DSL name → CSV token name (only entries where names differ)
    _RENAME_TABLE: tuple[tuple[str, str, str], ...] = (
        # (instruction_class_name, dsl_name, csv_name)
        ("ReturnInstruction", "return_early", "return"),
        ("EndInstruction", "end_early", "end"),
        ("ForLoopInstruction", "forloop", "for"),
        ("BreakInstruction", "break_loop", "break"),
        ("ContinueInstruction", "continue_loop", "continue"),
    )

    def __init__(self, *, tag_map: TagMap, program: Program, index: bool = False) -> None:
        self._tag_map = tag_map
        self._program = program
        self._index = index
        self._marker_counter = 0
        self._forloop_count = 0
        self._added_return_count = 0
        self._lc_rungs = []
        # Each program's name and its CLICK rungs, main first, once export() has run.
        self._programs: list[tuple[str, list[LcRung]]] = []

    def _next_marker(self) -> str:
        if self._index:
            self._marker_counter += 1
            return f"R{self._marker_counter}"
        return "R"

    def _reset_marker_counter(self) -> None:
        self._marker_counter = 0

    def export(self, *, validate: bool = True, allow: Collection[str] = ()) -> LadderBundle:
        self._rough = not validate
        try:
            pending = self._run_precheck(allow) if validate else []

            # Main scope always ends with an explicit end() rung.
            main_rungs = self._scope_rungs(None)
            rendered_main_rows, main_sources = self._render_scope(
                main_rungs, scope="main", subroutine_name=None
            )
            if validate:
                self._validate_scope_roundtrip(
                    source_rungs=main_rungs,
                    rendered_rows=rendered_main_rows,
                    scope="main",
                    subroutine_name=None,
                )

            main_rows: list[tuple[str, ...]] = [CSV_HEADER]
            main_rows.extend(rendered_main_rows)
            main_rows.extend(self._end_rung())
            main_sources.append(LadderRungSource(rung=len(main_sources) + 1))
            programs = [(self._main_name(), self._take_lc_rungs())]

            # Each subroutine matrix gets a deterministic return() tail.
            subroutine_rows: list[tuple[str, tuple[tuple[str, ...], ...]]] = []
            subroutine_sources: list[tuple[str, tuple[LadderRungSource, ...]]] = []
            for subroutine_name in sorted(self._program.subroutines):
                sub_rungs = self._scope_rungs(subroutine_name)
                rendered_sub_rows, sources = self._render_scope(
                    sub_rungs,
                    scope="subroutine",
                    subroutine_name=subroutine_name,
                )
                if validate:
                    self._validate_scope_roundtrip(
                        source_rungs=sub_rungs,
                        rendered_rows=rendered_sub_rows,
                        scope="subroutine",
                        subroutine_name=subroutine_name,
                    )

                rows: list[tuple[str, ...]] = [CSV_HEADER]
                rows.extend(rendered_sub_rows)
                rows = self._ensure_subroutine_return_tail(rows, subroutine_name=subroutine_name)
                while len(sources) < self._count_rendered_rungs(rows[1:]):
                    sources.append(LadderRungSource(rung=len(sources) + 1))
                subroutine_rows.append((subroutine_name, tuple(rows)))
                subroutine_sources.append((subroutine_name, tuple(sources)))
                programs.append((subroutine_name, self._take_lc_rungs()))

            self._programs = [(name, [rung for rung, _, _ in drawn]) for name, drawn in programs]
            project = click_project(self._programs)
            if validate:
                self._check_subroutine_names()
                self._check_project(project, programs, allow)
            summary = self._build_summary()
            self._give_precheck_warnings(pending)
            written = (tuple(main_rows), tuple(subroutine_rows))
            return LadderBundle(
                main_rows=written[0],
                subroutine_rows=written[1],
                export_summary=summary,
                main_sources=tuple(main_sources),
                subroutine_sources=tuple(subroutine_sources),
                # A stand-in cell holds pyrung's text, which only the rows hold.
                _rungs=None if self._drew_stand_ins else (project, *written),
                _index=self._index,
            )
        except _RenderError as exc:
            raise LadderExportError([exc.issue]) from None

    def _scope_rungs(self, subroutine_name: str | None) -> list[Rung]:
        """Return the rungs that the export writes for a subroutine, or for main when None.

        No scan reaches the rungs after an ``as_drawn()`` rung, and the program keeps them
        apart from its other rungs. The CLICK project still holds them. The export writes
        them after the marker.
        """
        program = self._program
        rungs = program.rungs if subroutine_name is None else program.subroutines[subroutine_name]
        unreached = program._unreached_rungs.get(subroutine_name, [])
        if unreached and any(isinstance(i, AsDrawnInstruction) for i in rungs[-1]._instructions):
            return [*rungs, *unreached]
        return rungs

    def _take_lc_rungs(self) -> list[tuple[LcRung, str, Any]]:
        """Return the CLICK rungs drawn since the last call, and start a new list."""
        rungs, self._lc_rungs = self._lc_rungs, []
        return rungs

    def _main_name(self) -> str:
        """Return the name that main gets in a ``check()`` finding.

        A finding names its program, so main needs a name that no subroutine has. A
        subroutine may be called ``Main Program``. Main is then ``main program``, which no
        other subroutine can be called, because the export refuses two names that differ
        only in case.
        """
        if _MAIN_PROGRAM in self._program.subroutines:
            return _MAIN_PROGRAM.lower()
        return _MAIN_PROGRAM

    def _check_subroutine_names(self) -> None:
        """Refuse a subroutine name that CLICK refuses, even when *allow* holds its code.

        The export could not write the subroutine's file. Validation reports the same names.
        """
        for _code, name, message in _subroutine_name_problems(self._program.subroutines):
            self._raise_issue(path=f"subroutine[{name}]", message=message, source=None)

    def _check_project(
        self,
        project: Project,
        programs: list[tuple[str, list[tuple[LcRung, str, Any]]]],
        allow: Collection[str],
    ) -> None:
        """Refuse the export for each finding of laddercodec's ``check()`` not in *allow*.

        ``check()`` reads the whole program. It finds a comment that CLICK can't store and a
        For loop that CLICK refuses, among others. Three findings are left out, because
        validation warns about each and the export still writes:

        - a contact that feeds only a NOP (CLK_NOP_NO_COIL), which CLICK keeps;
        - a project over CLICK's step limit (CLK_STEP_LIMIT), which can be split into parts;
        - a wiring finding on the rung of an ``as_drawn()`` (CLK_AS_DRAWN), which CLICK
          saves.
        """
        allowed = {str(code) for code in allow}
        allowed.update(str(lc) for code in allow for lc in _CHECK_CODES.get(code, ()))
        # _main_name() gives main a name that no subroutine has, so each name finds one place.
        place_of = {name: place for place, (name, _drawn) in enumerate(programs)}
        for finding in check(project):
            if finding.code in (Code.CONTACT_FEEDS_ONLY_NOP, Code.TOO_MANY_STEPS):
                continue
            place = place_of[finding.program or programs[0][0]]
            # laddercodec's encode() refuses a comment that is too long, so allow= can't
            # lift it.
            if finding.code != Code.COMMENT_TOO_LONG and str(finding.code) in allowed:
                continue
            drawn = programs[place][1]
            if finding.rung < len(drawn):
                _rung, path, source = drawn[finding.rung]
                if isinstance(source, AsDrawnInstruction) and finding.code in WIRING_CODES:
                    # CLICK saves a rung whose wiring fails its Syntax Check, and validation
                    # warns about it. Any other finding, such as a comment too long, still
                    # stops the export.
                    continue
            else:
                _rung, path, source = drawn[-1]
            self._raise_issue(path=path, message=_finding_message(finding), source=source)

    def _render_scope(
        self,
        rungs: list[Rung],
        *,
        scope: str,
        subroutine_name: str | None,
    ) -> tuple[list[tuple[str, ...]], list[LadderRungSource]]:
        self._reset_marker_counter()
        rows: list[tuple[str, ...]] = []
        sources: list[LadderRungSource] = []
        for rung_index, rung in enumerate(rungs):
            base_path = rung_path(subroutine_name if scope == "subroutine" else None, rung_index)
            rendered = self._render_source_rung(rung, path=base_path)
            try:
                assert_no_column_a_vertical(rendered)
            except ValueError as exc:
                self._raise_issue(path=base_path, message=str(exc), source=rung)
            rows.extend(rendered)
            source = LadderSourceSpan(
                source_file=rung.source_file,
                source_line=rung.source_line,
                end_line=rung.end_line,
            )
            marker_count = self._count_rendered_rungs(rendered)
            if marker_count:
                for _ in range(marker_count):
                    sources.append(LadderRungSource(rung=len(sources) + 1, sources=(source,)))
            elif sources:
                # A rung of empty branches draws nothing, so its lines join the CLICK rung above.
                prior = sources[-1]
                sources[-1] = LadderRungSource(
                    rung=prior.rung,
                    sources=(*prior.sources, source),
                )
        return rows, sources

    @staticmethod
    def _count_rendered_rungs(rows: list[tuple[str, ...]]) -> int:
        return sum(bool(row and row[0].startswith("R")) for row in rows)

    def _normalize_branching_rung(self, rung: Rung, *, path: str | None = None) -> Rung:
        """Normalize a branching rung into an ordered shared-prefix tree.

        A contact is factored into a shared node only where that does not read
        it across a write of the rung (see :mod:`._solve_order`).  With *path*
        (export), the method refuses the rung when its drawing would read a contact
        at another point of the solve.
        """
        outputs = self._collect_instruction_trees(rung)
        if not outputs:
            return rung  # branches that hold no output draw no rows
        order = ReadOrder(self._program, rung, [instr for _tree, instr in outputs])
        normalized = self._build_normalized_rung_from_trees(
            outputs, order=order, members=[(k, 0) for k in range(len(outputs))]
        )
        normalized._use_prior_snapshot = rung._use_prior_snapshot
        normalized.comment = rung.comment
        normalized.source_file = rung.source_file
        normalized.source_line = rung.source_line
        normalized.end_line = rung.end_line
        if path is not None:
            moved = order.check(normalized)
            if moved is not None:
                self._refuse_moved_read(moved, outputs, path=path, source=rung)
        return normalized

    def _series_tree(self, *nodes: SPNode | None) -> SPNode | None:
        children = [node for node in nodes if node is not None]
        if not children:
            return None
        return make_compound(children, Series)

    def _local_condition_tree(self, rung: Rung) -> SPNode | None:
        local_conditions = rung._conditions[rung._branch_condition_start :]
        if not local_conditions:
            return None
        leaves = [
            Leaf(
                _ConditionLeafKey(
                    condition=condition,
                    signature=self._condition_signature(condition),
                )
            )
            for condition in local_conditions
        ]
        return make_compound(leaves, Series)

    def _collect_instruction_trees(
        self,
        rung: Rung,
        *,
        prefix_tree: SPNode | None = None,
    ) -> list[tuple[SPNode | None, Any]]:
        current_tree = self._series_tree(prefix_tree, self._local_condition_tree(rung))

        outputs: list[tuple[SPNode | None, Any]] = []
        for item in rung._execution_items:
            if isinstance(item, Rung):
                outputs.extend(self._collect_instruction_trees(item, prefix_tree=current_tree))
            else:
                outputs.append((current_tree, item))
        return outputs

    @staticmethod
    def _leaf_condition(node: SPNode) -> Condition:
        if not isinstance(node, Leaf) or not isinstance(node.label, _ConditionLeafKey):
            raise TypeError(f"Expected condition leaf, got {node!r}")
        return node.label.condition

    @staticmethod
    def _shared_count(
        trees: list[SPNode | None],
        members: list[tuple[int, int]] | None,
        order: ReadOrder | None,
    ) -> int:
        """Return how many leading contacts *trees* share and may read as one node.

        The node is read at the first member's position.  So a contact that another
        member reads later in the source stays out of the node when a write in
        between reaches it.
        """
        shared = len(factor_outputs(trees).shared)
        if order is None or members is None or not shared:
            return shared
        at = members[0][0]
        for index in range(shared):
            for output, offset in members:
                if order.crossing(output, offset + index, at) is not None:
                    return index
        return shared

    def _build_normalized_rung_from_trees(
        self,
        outputs: list[tuple[SPNode | None, Any]],
        *,
        order: ReadOrder | None = None,
        members: list[tuple[int, int]] | None = None,
    ) -> Rung:
        """Build one rung for *outputs* (each with its whole path), with prefixes factored.

        *members* holds each output's ``(position in the source rung, contacts
        of its path already placed above)``.  *order* uses it to keep a contact
        from being read across a write.
        """
        trees = [tree for tree, _instruction in outputs]
        result = factor_outputs(trees)
        count = self._shared_count(trees, members, order)
        if not count and len(outputs) == 1:
            # A lone output reads its path where it stands; ReadOrder.check
            # refuses the rung if that crosses a write.
            count = len(result.shared)
        shared = result.shared[:count]
        normalized = Rung(*[self._leaf_condition(node) for node in shared])

        remaining_outputs = [
            (
                self._series_tree(*as_series_children(tree)[count:]),
                instruction,
            )
            for tree, instruction in outputs
        ]
        remaining_members = (
            None if members is None else [(output, offset + count) for output, offset in members]
        )

        index = 0
        while index < len(remaining_outputs):
            tree, instruction = remaining_outputs[index]
            if tree is None:
                normalized.add_instruction(instruction)
                index += 1
                continue

            stop = index + 1
            while stop < len(remaining_outputs):
                candidate_tree, _candidate_instruction = remaining_outputs[stop]
                if candidate_tree is None:
                    break
                group_members = (
                    None if remaining_members is None else remaining_members[index : stop + 1]
                )
                if not self._shared_count(
                    [candidate for candidate, _item in remaining_outputs[index : stop + 1]],
                    group_members,
                    order,
                ):
                    break
                stop += 1

            normalized.add_branch(
                self._build_normalized_rung_from_trees(
                    remaining_outputs[index:stop],
                    order=order,
                    members=None if remaining_members is None else remaining_members[index:stop],
                )
            )
            index = stop

        return normalized

    def _condition_signature(self, condition: Condition) -> str:
        condition = text_window_of(condition)
        if isinstance(condition, AllCondition):
            parts = ",".join(self._condition_signature(child) for child in condition.conditions)
            return f"AND({parts})"
        if isinstance(condition, AnyCondition):
            parts = ",".join(self._condition_signature(child) for child in condition.conditions)
            return f"OR({parts})"
        return self._condition_leaf_token(condition, path="normalize.condition")

    def _export_rung(self, rung: Rung, *, path: str) -> Rung:
        """Return *rung* as its CLICK rung, with a branching rung's leading contacts factored.

        A contact is factored into a shared node only where that does not read
        it across a write of the rung.  The method refuses the rung when its drawing
        would read a contact at another point of the solve (see
        :mod:`._solve_order`).  A box with pins is alone on its rung, because the
        program build refuses anything beside it.  So nothing here splits.
        """
        if not rung._branches:
            return rung
        if any(type(instr).__name__ == "ForLoopInstruction" for instr in rung._instructions):
            return rung
        return self._normalize_branching_rung(rung, path=path)

    def _refuse_moved_read(
        self,
        moved: MovedRead,
        outputs: list[tuple[SPNode | None, Any]],
        *,
        path: str,
        source: Rung,
    ) -> NoReturn:
        contact = self._condition_signature(moved.contact)
        writer = dsl_call(outputs[moved.writer][1])
        tag = moved.tag
        try:
            address = self._tag_map.resolve(tag)
        except (KeyError, TypeError, ValueError):
            address = tag
        if address != tag:
            tag = f"{tag} ({address})"
        message = (
            f"The export would move contact {contact} past {writer}, which writes {tag} on "
            f"this rung. The contact would then read a different value of {tag}. To export "
            f"the rung, move {writer} to a rung of its own, or give the rows their own "
            "contacts."
        )
        self._raise_issue(path=path, message=message, source=source)

    def _render_source_rung(self, rung: Rung, *, path: str) -> list[tuple[str, ...]]:
        """Render a program rung as its CLICK rung (:meth:`_export_rung`)."""
        return self._render_rung(self._export_rung(rung, path=path), path=path)

    def _render_rung(self, rung: Rung, *, path: str) -> list[tuple[str, ...]]:
        """Render one CLICK rung, already factored (:meth:`_export_rung`)."""
        # The first CLICK rung that this rung draws takes the comment. An empty comment
        # writes no comment row.
        self._pending_comment = rung.comment or None
        try:
            return self._render_rung_rows(rung, path=path)
        finally:
            # A rung of empty branches draws nothing, and its comment is dropped with it.
            self._pending_comment = None

    def _render_rung_rows(self, rung: Rung, *, path: str) -> list[tuple[str, ...]]:
        for instruction in rung._instructions:
            if isinstance(instruction, AsDrawnInstruction):
                return self._render_as_drawn(instruction, path=f"{path}.instruction[0]")

        if not rung._instructions and not rung._branches:
            # Empty rung (comment-only or bare pass) → emit NOP in AF column.
            return self._render_network(
                rung._conditions, [_Item("NOP", path)], path=path, source=rung
            )

        if any(
            type(instruction).__name__ == "ForLoopInstruction" for instruction in rung._instructions
        ):
            if len(rung._instructions) != 1 or rung._branches:
                self._raise_issue(
                    path=f"{path}.instruction",
                    message=(
                        "A rung with forloop() cannot hold another instruction or a branch(). "
                        "Move the other instructions to a rung of their own."
                    ),
                    source=rung,
                )
            self._forloop_count += 1
            return self._render_forloop_instruction(
                instruction=rung._instructions[0],
                conditions=rung._conditions,
                path=f"{path}.instruction[0](ForLoopInstruction)",
            )

        return self._render_rung_items(rung, path=path)

    def _render_as_drawn(
        self, instruction: AsDrawnInstruction, *, path: str
    ) -> list[tuple[str, ...]]:
        """Return the rows of *instruction* as CLICK saved them, comment rows included.

        The rung's ``comment()`` says why CLICK refuses the rung, so it is not written.
        """
        self._pending_comment = None
        self._lc_rungs.append((instruction.click_rung, path, instruction))
        return [
            (self._next_marker(), *row[1:]) if row[0].startswith("R") else row
            for row in instruction.rows
        ]

    def _ensure_subroutine_return_tail(
        self,
        rows: list[tuple[str, ...]],
        *,
        subroutine_name: str,
    ) -> list[tuple[str, ...]]:
        # CLICK needs the last rung to be an unconditional RET; a conditional
        # return() ending the subroutine still gets a tail.
        last = rows[-1]
        return_cell = Return().to_csv()
        if len(rows) > 1 and last[0].startswith("R") and last[-1] == return_cell:
            if all(cell == "-" for cell in last[1:-1]):
                return rows

        self._added_return_count += 1
        path = f"subroutine[{subroutine_name}].return"
        rows.extend(self._render_network([], [_Item(Return(), path)], path=path, source=None))
        return rows

    def _end_rung(self) -> list[tuple[str, ...]]:
        """Emit an unconditional ``end()`` rung for the main program tail."""
        return self._render_network([], [_Item(End(), "main.end")], path="main.end", source=None)

    def _build_summary(self) -> ExportSummary:
        used_types = self._collect_instruction_types(self._program)
        renames: list[tuple[str, str]] = []
        for class_name, dsl_name, csv_name in self._RENAME_TABLE:
            if class_name in used_types:
                renames.append((dsl_name, csv_name))
        return ExportSummary(
            renames=tuple(renames),
            added_next=self._forloop_count,
            added_return=self._added_return_count,
            added_end=True,
        )

    @staticmethod
    def _collect_instruction_types(program: Program) -> set[str]:
        """Collect all instruction class names used across the program."""
        types: set[str] = set()
        all_rungs = list(program.rungs)
        for sub_rungs in program.subroutines.values():
            all_rungs.extend(sub_rungs)

        def _add(instructions: Any) -> None:
            for instr in instructions:
                types.add(type(instr).__name__)
                # ForLoopInstruction has nested instructions, nested loops included
                _add(getattr(instr, "instructions", ()))

        for rung in all_rungs:
            _add(rung._instructions)
            for branch_block in rung._branches:
                _add(branch_block._instructions)
        return types

    def _raise_issue(self, *, path: str, message: str, source: Any) -> NoReturn:
        source_file = getattr(source, "source_file", None) if source is not None else None
        source_line = getattr(source, "source_line", None) if source is not None else None
        raise _RenderError(
            {
                "path": path,
                "message": message,
                "source_file": source_file,
                "source_line": source_line,
            }
        )


__all__ = ["LadderBundle", "LadderExportError", "build_ladder_bundle"]
