"""Automatically generated module split."""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Callable
from types import ModuleType
from typing import Any

from pyrung.core._source import _capture_source, _capture_with_call_arg_lines
from pyrung.core.condition import ConditionTerm
from pyrung.core.instruction import ForLoopInstruction
from pyrung.core.instruction.control import _COUNT
from pyrung.core.rung import Rung as RungLogic
from pyrung.core.tag import Tag, TagType

from ..validation import _check_function_body_strict
from . import _state
from ._program import Program, _validate_subroutine_name
from ._rung import Rung, _set_scope_end_line
from ._state import (
    _current_forloop_body,
    _current_rung,
    _new_capture_context,
    _pop_rung_context,
    _push_rung_context,
    _require_rung_context,
)


class Subroutine:
    """Context manager for defining a subroutine.

    Subroutines are named blocks of rungs that are only executed when called.

    Example:
        with subroutine("my_sub"):
            with rung():
                out(Light)
    """

    def __init__(self, name: str, *, strict: bool = True) -> None:
        self._name = _validate_subroutine_name(name)
        self._strict = strict

    def __enter__(self) -> Subroutine:
        prog = Program._current()
        if prog is None:
            raise RuntimeError("subroutine() must be used inside a Program context")
        prog._start_subroutine(self._name)
        return self

    def __call__(self, fn: Callable[[], None]) -> SubroutineFunc:
        """Use subroutine() as a decorator.

        Example:
            @subroutine("init")
            def init_sequence():
                with rung():
                    out(Light)
        """
        if self._strict:
            _check_function_body_strict(
                fn,
                opt_out_hint=f'@subroutine("{self._name}", strict=False)',
                source_label=f'@subroutine("{self._name}") {getattr(fn, "__qualname__", repr(fn))}',
            )
        return SubroutineFunc(self._name, fn)

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        prog = Program._current()
        if prog is not None:
            prog._end_subroutine()


class SubroutineFunc:
    """A decorated function that represents a subroutine.

    Created by using @subroutine("name") as a decorator. When passed to call(),
    auto-registers with the current Program on first use.

    Example:
        @subroutine("init")
        def init_sequence():
            with rung():
                out(Light)

        with Program() as logic:
            with rung(Button):
                call(init_sequence)
    """

    def __init__(self, name: str, fn: Callable[[], None]) -> None:
        self._name = name
        self._fn = fn

    @property
    def name(self) -> str:
        """The subroutine name."""
        return self._name

    def _register(self, prog: Program) -> None:
        """Register this subroutine's rungs with a Program."""
        # call() may register a subroutine from inside a rung, a forloop body
        # or another subroutine; its rungs must not join any of them.
        saved_subroutine = prog._current_subroutine
        saved_loops = _state._building.forloops[:]
        _state._building.forloops.clear()
        prog._start_subroutine(self._name)
        try:
            self._fn()
        finally:
            prog._end_subroutine()
            prog._current_subroutine = saved_subroutine
            _state._building.forloops[:] = saved_loops


def _collect_subroutines(source: Any) -> list[SubroutineFunc]:
    """Return the ``@subroutine`` functions of *source*, sorted by name.

    *source* is a package (searched with its subpackages), a module, one function or an
    iterable of functions. Each module is imported. A module gives only the
    functions defined in it, so a subroutine imported from elsewhere is not taken twice.
    """
    found: dict[str, SubroutineFunc] = {}

    def _where(sub: SubroutineFunc) -> str:
        return f"{sub._fn.__module__}.{getattr(sub._fn, '__qualname__', sub.name)}"

    def take(sub: SubroutineFunc) -> None:
        other = found.get(sub.name)
        if other is not None and other is not sub:
            raise ValueError(
                f"Two @subroutine functions share the name '{sub.name}' "
                f"({_where(other)} and {_where(sub)}). Rename one."
            )
        found[sub.name] = sub

    def from_module(module: ModuleType) -> None:
        for value in vars(module).values():
            if isinstance(value, SubroutineFunc) and value._fn.__module__ == module.__name__:
                take(value)

    if isinstance(source, SubroutineFunc):
        take(source)
    elif isinstance(source, ModuleType):
        from_module(source)
        prefix = f"{source.__name__}."
        for info in pkgutil.walk_packages(getattr(source, "__path__", ()), prefix):
            from_module(importlib.import_module(info.name))
    else:
        for item in source:
            if isinstance(item, SubroutineFunc):
                take(item)
            else:
                raise TypeError(
                    "Program(subroutines=...) takes a package, a module, one @subroutine "
                    f"function or a list of them, not {type(item).__name__}."
                )
    return [found[name] for name in sorted(found)]


def subroutine(name: str, *, strict: bool = True) -> Subroutine:
    """Define a named subroutine.

    Subroutines are only executed when called via call().
    They are NOT executed during normal program scan.

    Example:
        with Program() as logic:
            with rung(Button):
                call("my_sub")

            with subroutine("my_sub"):
                with rung():
                    out(Light)
    """
    return Subroutine(name, strict=strict)


class ForLoop:
    """Context manager for a repeated block of body rungs within a rung."""

    def __init__(
        self,
        count: Tag | int,
        oneshot: bool = False,
        source_file: str | None = None,
        source_line: int | None = None,
    ) -> None:
        self.count = count
        self.oneshot = oneshot
        # Nested loops each need their own index; the outermost keeps the
        # historical name.
        depth = len(_state._building.forloops) + 1
        idx_name = "_forloop_idx" if depth == 1 else f"_forloop_idx{depth}"
        self.idx = Tag(idx_name, TagType.DINT)
        self._parent_ctx: Rung | None = None
        self._capture_rung: RungLogic | None = None
        self._capture_ctx: Rung | None = None
        # Body rungs, each with the count of bare instructions before it.
        self._body_rungs: list[tuple[int, RungLogic]] = []
        self._source_file = source_file
        self._source_line = source_line

    def __enter__(self) -> ForLoop:
        if len(_state._building.forloops) >= _state._MAX_FORLOOP_DEPTH:
            raise RuntimeError(f"forloop nesting is limited to {_state._MAX_FORLOOP_DEPTH} levels")

        self._parent_ctx = _require_rung_context("forloop")
        self._parent_ctx._assert_no_pending_required_builder("forloop")

        # Capture body instructions to a temporary rung (like Branch capture).
        # It carries the loop rung's conditions so instructions that capture
        # their rung's enable condition (timers, counters) see the full chain.
        parent_conditions = self._parent_ctx._rung._conditions
        self._capture_rung = RungLogic(
            *parent_conditions,
            source_file=self._source_file,
            source_line=self._source_line,
        )
        self._capture_rung._branch_condition_start = len(parent_conditions)
        # Its bare instructions are each a body rung of their own (a box too).
        self._capture_rung._loop_capture = True
        self._capture_ctx = _new_capture_context(self._capture_rung)
        _push_rung_context(self._capture_ctx)
        _state._building.forloops.append(self)

        return self

    def _add_body_rung(self, rung: RungLogic) -> None:
        """Attach a ``with rung(...)`` written directly in this loop's body."""
        assert self._capture_rung is not None
        self._body_rungs.append((len(self._capture_rung._instructions), rung))

    def _ordered_body(self) -> list[Any]:
        assert self._capture_rung is not None
        bare = self._capture_rung._instructions
        body: list[Any] = []
        position = 0
        for count, rung in self._body_rungs:
            body.extend(bare[position:count])
            position = count
            body.append(rung)
        body.extend(bare[position:])
        return body

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        _pop_rung_context()
        _state._building.forloops.pop()

        if exc_type is None and self._capture_ctx is not None:
            self._capture_ctx._assert_required_builders_resolved("forloop")

        if self._parent_ctx is None or self._capture_rung is None:
            return

        _set_scope_end_line(
            self._capture_rung,
            source_file=self._source_file,
            source_line=self._source_line,
            context_name="forloop",
        )

        body = self._ordered_body()
        if _contains_randint(body, set()):
            # Every iteration would read the scan's one draw; CLICK draws per execution.
            raise ValueError("randint() is not supported inside a forloop body")
        instruction = ForLoopInstruction(
            count=self.count,
            idx_tag=self.idx,
            oneshot=self.oneshot,
            body=body,
        )
        instruction.source_file, instruction.source_line = self._source_file, self._source_line
        self._parent_ctx._rung.add_instruction(instruction)


def _contains_randint(value: Any, seen: set[int], seen_calls: set[str] | None = None) -> bool:
    """Return True if a ``randint`` expression is reachable from *value*'s fields."""
    from pyrung.core.expression import RandIntExpr
    from pyrung.core.instruction.control import CallInstruction

    if seen_calls is None:
        seen_calls = set()
    if isinstance(value, RandIntExpr):
        return True
    if isinstance(value, CallInstruction):
        # Its fields reach the whole Program.  Scan only the subroutines that it calls,
        # and follow the calls in them in turn.
        program = value._program
        name = value.subroutine_name
        if name in seen_calls or program is None:
            return False
        seen_calls.add(name)
        rungs = getattr(program, "subroutines", {}).get(name, ())
        return any(_contains_randint(r, seen, seen_calls) for r in rungs)
    if value is None or isinstance(value, (str, bytes, int, float, bool, Tag)):
        return False
    if id(value) in seen:
        return False
    seen.add(id(value))
    if isinstance(value, dict):
        return any(_contains_randint(v, seen, seen_calls) for v in value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_contains_randint(v, seen, seen_calls) for v in value)
    if hasattr(value, "__dict__"):
        return any(_contains_randint(v, seen, seen_calls) for v in vars(value).values())
    return False


def forloop(count: Tag | int, oneshot: bool = False) -> ForLoop:
    """Create a repeated block context.

    A bare instruction in the body is an always-true body rung.  A body rung
    with contacts is written as ``with rung(...)`` inside the loop.  Its
    contacts are evaluated on every iteration.  Loops nest up to three deep,
    each with its own ``loop.idx``.

    As on CLICK, a false loop rung skips the body.  Its coils hold and its
    one-shots do not re-arm.  A tag count is read once.  An Int is read as
    unsigned 16-bit, so -1 runs 65535 iterations.  A Dint is read whole and
    signed, so 65536 runs 65536 iterations, and 0 or below runs none.  A
    constant is read whole, so ``forloop(70000)`` runs 70000.

    Example:
        with rung(Enable):
            with forloop(10) as loop:
                copy(Source[loop.idx + 1], Dest[loop.idx + 1])
                with rung(Fault):
                    break_loop()
    """
    # Refuse a wrong count here, before the loop's body is built.
    _COUNT.parse("forloop()", "count", count)
    source_file, source_line = _capture_source(depth=2)
    return ForLoop(count, oneshot=oneshot, source_file=source_file, source_line=source_line)


class Branch:
    """Context manager for a parallel branch within a rung.

    A branch executes when both the parent rung conditions AND
    the branch's own conditions are true.

    Example:
        with rung(Step == 0):
            out(Light1)
            with branch(AutoMode):  # Only executes if Step==0 AND AutoMode
                out(Light2)
                copy(1, Step, oneshot=True)
    """

    def __init__(
        self,
        *conditions: ConditionTerm,
        source_file: str | None = None,
        source_line: int | None = None,
    ) -> None:
        """Create a branch with additional conditions.

        Args:
            conditions: Conditions that must be true (in addition to parent rung)
                        for this branch's instructions to execute.
        """
        self._conditions = list(conditions)
        self._branch_rung: RungLogic | None = None
        self._parent_ctx: Rung | None = None
        self._branch_ctx: Rung | None = None
        self._source_file = source_file
        self._source_line = source_line

    def __enter__(self) -> Branch:
        if _current_forloop_body() is not None:
            # The loop body is a run of rungs, so a branch needs a body rung to hang from.
            raise RuntimeError(
                "branch() inside forloop() must sit in a body rung. Write it as "
                "with forloop(...): with rung(...): with branch(...): ..."
            )

        # Get parent rung context
        self._parent_ctx = _current_rung()
        if self._parent_ctx is None:
            raise RuntimeError("branch() must be called inside a rung() context")
        self._parent_ctx._assert_no_pending_required_builder("branch")

        # Create a nested rung for the branch that includes BOTH parent and branch conditions
        # This ensures terminal instructions (counters, timers) see the full condition chain
        parent_conditions = self._parent_ctx._rung._conditions
        condition_arg_lines = _capture_with_call_arg_lines(
            self._source_file,
            self._source_line,
            context_name="branch",
        )
        combined_conditions = parent_conditions + self._conditions
        self._branch_rung = RungLogic(
            *combined_conditions,
            source_file=self._source_file,
            source_line=self._source_line,
        )
        self._branch_rung._branch_condition_start = len(parent_conditions)

        local_conditions = self._branch_rung._conditions[
            self._branch_rung._branch_condition_start :
        ]
        for idx, condition in enumerate(local_conditions):
            if condition.source_line is None:
                if idx < len(condition_arg_lines):
                    condition.source_line = condition_arg_lines[idx]
                else:
                    condition.source_line = self._source_line

        for condition in self._branch_rung._conditions:
            if condition.source_file is None:
                condition.source_file = self._source_file
            if condition.source_line is None:
                condition.source_line = self._source_line

        # Push a new "fake" rung context so instructions go to the branch
        self._branch_ctx = _new_capture_context(self._branch_rung)
        _push_rung_context(self._branch_ctx)

        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        # Pop our branch context
        _pop_rung_context()

        if exc_type is None and self._branch_ctx is not None:
            self._branch_ctx._assert_required_builders_resolved("branch")

        # Add the branch as a nested rung to the parent
        if self._parent_ctx is not None and self._branch_rung is not None:
            _set_scope_end_line(
                self._branch_rung,
                source_file=self._source_file,
                source_line=self._source_line,
                context_name="branch",
            )
            self._parent_ctx._rung.add_branch(self._branch_rung)


def branch(*conditions: ConditionTerm) -> Branch:
    """Create a parallel branch within a rung.

    A branch executes when both the parent rung conditions AND
    the branch's own conditions are true.

    Example:
        with rung(Step == 0):
            out(Light1)
            with branch(AutoMode):  # Only executes if Step==0 AND AutoMode
                out(Light2)
                copy(1, Step, oneshot=True)

    Args:
        conditions: Conditions that must be true (in addition to parent rung)
                    for this branch's instructions to execute.

    Returns:
        Branch context manager.
    """
    source_file, source_line = _capture_source(depth=2)
    return Branch(*conditions, source_file=source_file, source_line=source_line)
