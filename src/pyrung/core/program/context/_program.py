"""Automatically generated module split."""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any

from pyrung.core.instruction import SubroutineReturnSignal
from pyrung.core.rung import Rung as RungLogic

from ..validation import _check_with_body_from_frame
from . import _state

if TYPE_CHECKING:
    from pyrung.core.analysis.dataview import DataView
    from pyrung.core.analysis.pdg import ProgramGraph
    from pyrung.core.analysis.simplified import TerminalForm
    from pyrung.core.context import ScanContext
    from pyrung.core.site_memory import SiteTable
    from pyrung.core.validation.report import ValidationReport


def _validate_subroutine_name(name: str) -> str:
    if '"' in name:
        raise ValueError(f"Subroutine name {name!r} must not contain a double quote.")
    return name


class Program:
    """Container for PLC logic (rungs and subroutines).

    Used as a context manager to capture rungs:
        with Program() as logic:
            with rung(Button):
                out(Light)

    Also works with PLC:
        runner = PLC(logic)

    ``subroutines=`` takes a package, a module, one ``@subroutine`` function or a
    list of them. The program then holds every one of them, called or not, as
    CLICK does. Pass a package to take each ``@subroutine`` defined in its modules:
        from . import subroutines

        with Program(subroutines=subroutines) as logic:
            ...
    """

    # A runner's soft program (``PLC._soft_exec_program``) stores the user's program here.
    # Its plant and hold rungs run ahead of that program.
    _bare_program: Program | None = None

    def __init__(self, *, strict: bool = True, subroutines: Any = None) -> None:
        self._strict = strict
        # CLICK keeps a subroutine that nothing calls, so the program must hold one too, or
        # the export drops it. call() alone adds a decorated subroutine only when it is called.
        self._included_subroutines = subroutines
        self.rungs: list[RungLogic] = []
        self.subroutines: dict[str, list[RungLogic]] = {}
        self._current_subroutine: str | None = None  # Track if we're in a subroutine
        self._pending_comment: str | None = None
        self._graph: ProgramGraph | None = None
        self._graph_edits = 0
        # how()'s static facts, cached with the graph that they were built from.
        self._cached_prover_context: Any = None
        self._site_table: SiteTable | None = None
        # The scopes that a rung has ended (``Instruction.ENDS_SCOPE``): None for main, or a
        # subroutine's name.
        self._ended_scopes: set[str | None] = set()
        # The rungs that follow such a rung, by scope. No scan or analysis reads them. The
        # CLICK export writes them after an as_drawn() rung, because CLICK holds them.
        self._unreached_rungs: dict[str | None, list[RungLogic]] = {}

    def __enter__(self) -> Program:
        if self._strict:
            frame = inspect.currentframe()
            try:
                caller = frame.f_back if frame is not None else None
                if caller is not None:
                    _check_with_body_from_frame(caller, opt_out_hint="Program(strict=False)")
            finally:
                del frame
        _state._building.programs.append(self)
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        try:
            if exc_type is None and self._included_subroutines is not None:
                from ._control_flow import _collect_subroutines

                for sub in _collect_subroutines(self._included_subroutines):
                    if sub.name not in self.subroutines:
                        sub._register(self)
        finally:
            # The program that this one was built inside becomes the current program again,
            # even when a subroutine fails to load.
            programs = _state._building.programs
            if programs and programs[-1] is self:
                programs.pop()
        if exc_type is None:
            self._assign_state_keys()
            self._validate_call_targets()
            from pyrung.core.validation.owned_bit_coil import check_owned_bit_coils
            from pyrung.core.validation.structure_names import check_structure_names

            check_owned_bit_coils(self)
            check_structure_names(self)

    @property
    def _cached_graph(self) -> ProgramGraph | None:
        """Return the built graph, or None once a tag's settings changed since it was built.

        The graph reads the settings of tags, so an edit to one makes the graph stale.
        """
        from pyrung.core.tag import metadata_edits

        if self._graph is not None and self._graph_edits != metadata_edits():
            self._graph = None
        return self._graph

    @_cached_graph.setter
    def _cached_graph(self, graph: ProgramGraph | None) -> None:
        from pyrung.core.tag import metadata_edits

        self._graph = graph
        self._graph_edits = metadata_edits()

    def _invalidate_graph_cache(self) -> None:
        self._cached_graph = None
        self._cached_prover_context = None

    def _assign_state_keys(self) -> None:
        """Bind a key to every memory-keeping site (see :mod:`pyrung.core.site_memory`)."""
        from pyrung.core.site_memory import bind_sites

        self._site_table = bind_sites(self.rungs, self.subroutines, program_owned=True, owner=self)
        self._invalidate_graph_cache()

    def _add_rung(self, rung: RungLogic) -> None:
        """Add a rung to the program or current subroutine.

        If an earlier rung of the same scope ends that scope (``Instruction.ENDS_SCOPE``),
        the rung is left out, because no scan reaches it. ``_unreached_rungs`` keeps it.
        """
        scope = self._current_subroutine
        if scope in self._ended_scopes:
            self._unreached_rungs.setdefault(scope, []).append(rung)
            return
        target = (
            self.subroutines[self._current_subroutine]
            if self._current_subroutine is not None
            else self.rungs
        )
        if rung._use_prior_snapshot and not target:
            scope = (
                f"subroutine '{self._current_subroutine}'"
                if self._current_subroutine is not None
                else "program"
            )
            raise RuntimeError(
                f"rung.continued() cannot be the first rung in a {scope}. "
                "It continues the rung above it, in the same execution scope."
            )
        target.append(rung)
        if any(instruction.ENDS_SCOPE for instruction in rung._instructions):
            self._ended_scopes.add(scope)
        self._invalidate_graph_cache()

    def _start_subroutine(self, name: str) -> None:
        """Start defining a subroutine."""
        _validate_subroutine_name(name)
        self._current_subroutine = name
        self.subroutines[name] = []
        self._ended_scopes.discard(name)
        self._unreached_rungs.pop(name, None)
        self._invalidate_graph_cache()

    def _end_subroutine(self) -> None:
        """End subroutine definition."""
        self._current_subroutine = None

    def _iter_call_instructions(self):
        """Yield all CallInstruction instances in main rungs and subroutines."""
        from pyrung.core.instruction.control import CallInstruction, ForLoopInstruction

        def _from_instructions(instructions: list[Any]):
            for instruction in instructions:
                if isinstance(instruction, CallInstruction):
                    yield instruction
                if isinstance(instruction, ForLoopInstruction) and hasattr(
                    instruction, "instructions"
                ):
                    yield from _from_instructions(instruction.instructions)

        def _from_rung(rung: RungLogic):
            yield from _from_instructions(rung._instructions)
            for branch in rung._branches:
                yield from _from_rung(branch)

        for rung in self.rungs:
            yield from _from_rung(rung)
        for subroutine_rungs in self.subroutines.values():
            for rung in subroutine_rungs:
                yield from _from_rung(rung)

    def _validate_call_targets(self) -> None:
        """Raise if any call() targets refer to undefined subroutines."""
        for instruction in self._iter_call_instructions():
            if instruction.subroutine_name in self.subroutines:
                continue

            location = ""
            source_file = getattr(instruction, "source_file", None)
            source_line = getattr(instruction, "source_line", None)
            if source_file and source_line:
                location = f" at {source_file}:{source_line}"
            elif source_line:
                location = f" at line {source_line}"

            raise KeyError(
                f"call(){location} names subroutine '{instruction.subroutine_name}', but the "
                "program defines no subroutine of that name. Define it with subroutine(), "
                "or fix the name."
            )

    def _call_subroutine_ctx(self, name: str, ctx: ScanContext) -> None:
        """Execute a subroutine by name within a ScanContext."""
        if name not in self.subroutines:
            raise KeyError(f"Subroutine '{name}' not defined")
        saved_scope_token = ctx._condition_scope_token
        ctx._condition_scope_token = object()
        try:
            for rung in self.subroutines[name]:
                rung.evaluate(ctx)
        except SubroutineReturnSignal:
            pass
        finally:
            ctx._condition_scope_token = saved_scope_token

    @classmethod
    def _current(cls) -> Program | None:
        """Get the current program context (if any)."""
        programs = _state._building.programs
        return programs[-1] if programs else None

    def check(
        self,
        *,
        select: set[str] | None = None,
        ignore: set[str] | None = None,
        extend_select: set[str] | None = None,
        dt: float = 0.010,
    ) -> ValidationReport:
        """Run core ladder checks and return their findings.

        ``select`` and ``ignore`` accept complete rule codes or categories.
        ``dt`` configures the physical-realism checks.
        """
        from pyrung.core.validation.report import check as _check_core

        return _check_core(self, select=select, ignore=ignore, extend_select=extend_select, dt=dt)

    def dataview(self) -> DataView:
        """Return a chainable query over this program's tag dependency graph.

        The graph is built lazily on first call and cached.
        """
        graph = self._cached_graph
        if graph is None:
            from pyrung.core.analysis import build_program_graph

            graph = self._cached_graph = build_program_graph(self)
        from pyrung.core.analysis.dataview import DataView

        return DataView.from_graph(graph)

    def simplified(self) -> dict[str, TerminalForm]:
        """Compute the simplified Boolean form for every terminal tag."""
        from pyrung.core.analysis.simplified import simplified_forms

        return simplified_forms(self)

    def _evaluate(self, ctx: ScanContext) -> None:
        """Evaluate the main rungs in order (not subroutines) within a ScanContext."""
        from pyrung.core.executor import evaluate_main_rung

        for rung in self.rungs:
            if evaluate_main_rung(rung, ctx):
                break
