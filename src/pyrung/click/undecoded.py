"""The undecoded marker, which stands in for a CLICK rung that laddercodec could not decode.

laddercodec puts a marker rung in place of a rung that it cannot decode or write as CSV.
``ladder_to_pyrung()`` reads that rung as::

    from pyrung.click import undecoded

    comment(
        "UNDECODED: CLICK rung 5, row 1: no CSV token holds this unknown instruction (40 bytes)"
    )
    with rung():
        undecoded(
            "no CSV token holds this unknown instruction (40 bytes)",
            rung=4, row=0, column=31, stop="end",
        )

The marker stops its scope each time the scan reaches it. In the main program the scan
ends there (``stop="end"``), and a subroutine returns there (``stop="return"``). Outside a
For loop, the program leaves out the rungs that follow the marker in the same scope,
because they never run. CLICK cannot take the marker, so the export to CLICK and the
CircuitPython code refuse it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from laddercodec import Undecoded, UndecodedStop

from pyrung.core._source import _capture_source
from pyrung.core.instruction import ForLoopInstruction, ReturnInstruction
from pyrung.core.program.context import Program, _require_rung_context
from pyrung.core.validation._common import rung_label

if TYPE_CHECKING:
    from pyrung.core.program.context import RungContext
    from pyrung.core.rung import Rung


def marker_rung_alone(ctx: RungContext) -> bool:
    """Return True if *ctx* is a ``rung()`` that is empty and has no conditions of its own.

    A ``rung()`` context has ``_loop``, which is None outside a For loop. The context of a
    ``branch()`` or of a ``forloop()`` capture has none. A rung in a For loop holds the
    loop rung's conditions first, so only the conditions after them count.
    """
    logic = ctx._rung
    return (
        hasattr(ctx, "_loop")
        and not logic._use_prior_snapshot
        and not logic._conditions[logic._branch_condition_start :]
        and not logic._instructions
        and not logic._branches
    )


def scope_stop_effect(stop: str, *, in_loop: bool) -> str:
    """Return what a marker with *stop* does to the scan, in one or two sentences.

    *in_loop* is True for a marker in a For loop.
    """
    if not in_loop:
        if stop == "end":
            return "Each scan ends at this rung, so no rung after it in main runs."
        return "The subroutine returns at this rung, so no rung after it runs."
    if stop == "end":
        return (
            "A scan ends at this rung when its For loop reaches it. The loop stops, and no "
            "rung after it in main runs on that scan."
        )
    return (
        "The subroutine returns at this rung when its For loop reaches it. The loop stops, "
        "and no rung after it runs on that call."
    )


class UndecodedInstruction(ReturnInstruction):
    """A marker that stops its scope, in place of a rung that laddercodec could not decode.

    ``marker`` is laddercodec's :class:`~laddercodec.Undecoded`. It says where decoding failed
    and why. ``lone_next`` lists the rung numbers, counted from 0, of the ``next()`` rungs after
    the marker that have no ``for()`` above them. ``to_the_end`` is True when laddercodec
    stopped reading at that rung, so the marker stands for it and every rung after it.
    ``in_loop`` is True for a marker in a For loop. The marker writes nothing. It leaves
    its scope as ``end_early()`` and ``return_early()`` do, so a marker in a For loop also
    stops the loop and the rungs after it.
    """

    INERT_WHEN_DISABLED = True
    ENDS_SCOPE = True
    _reads = ()
    _writes = ()
    _conditions = ()
    _structural_fields = (
        "error",
        "rung",
        "row",
        "column",
        "stop",
        "lone_next",
        "to_the_end",
        "in_loop",
    )

    def __init__(
        self,
        marker: Undecoded,
        lone_next: Sequence[int] = (),
        to_the_end: bool = False,
        *,
        in_loop: bool = False,
    ) -> None:
        self.marker = marker
        self.lone_next = tuple(lone_next)
        self.to_the_end = to_the_end
        self.in_loop = in_loop

    @property
    def error(self) -> str:
        """Why laddercodec could not decode the rung, on one line."""
        return self.marker.error

    @property
    def rung(self) -> int:
        """The index of the CLICK rung that the marker stands for, from 0."""
        return self.marker.rung

    @property
    def row(self) -> int | None:
        """The row of that rung where decoding failed, from 0, or None."""
        return self.marker.row

    @property
    def column(self) -> int | None:
        """The column where decoding failed, from 0 (31 is AF), or None."""
        return self.marker.column

    @property
    def stop(self) -> UndecodedStop:
        """``"end"`` in the main program, ``"return"`` in a subroutine."""
        return self.marker.stop

    def is_terminal(self) -> bool:
        """The marker must be the only instruction in its rung."""
        return True

    def reason(self, at: str | None = None) -> str:
        """Return why the marker is there, in two sentences.

        The first names the rung as CLICK numbers it, from 1. The second names *at*, the
        marker's place in pyrung, when it is given. The two numbers can differ, because the
        importer splits a CLICK rung that holds several wires into several pyrung rungs.
        With ``to_the_end``, the first sentence says laddercodec stopped reading at that rung
        and the second says the marker stands for every rung after it. When ``lone_next`` is
        set, two more sentences name the ``next()`` rungs and say that a rung that laddercodec
        could not decode may have held their ``for()``.
        """
        error = self.error.rstrip()
        if not error.endswith((".", "!", "?")):
            error += "."
        scope = "the main program" if self.stop == "end" else "its subroutine"
        where = f" at {at} in pyrung" if at else ""
        if self.to_the_end:
            text = (
                f"laddercodec stopped reading at CLICK rung {self.rung + 1} of {scope}: {error} "
                f"undecoded() stands in{where} for that rung and every rung after it."
            )
        else:
            text = (
                f"laddercodec could not decode CLICK rung {self.rung + 1} of {scope}: {error} "
                f"undecoded() stands in for that rung{where}."
            )
        if self.lone_next:
            numbers = [str(index + 1) for index in self.lone_next]
            listed = (
                numbers[0] if len(numbers) == 1 else f"{', '.join(numbers[:-1])} and {numbers[-1]}"
            )
            if len(numbers) == 1:
                text += (
                    f" CLICK rung {listed} has a next() with no for() above it."
                    f" CLICK rung {self.rung + 1} may have held that for()."
                )
            else:
                text += (
                    f" CLICK rungs {listed} each have a next() with no for() above it."
                    f" Each for() may have been in CLICK rung {self.rung + 1} or in a later rung"
                    " that laddercodec could not decode."
                )
        return text

    def effect(self) -> str:
        """Return what the marker does to the scan, in one or two sentences."""
        return scope_stop_effect(self.stop, in_loop=self.in_loop)


#: What to do about a marker. CLICK cannot take one, because it has no binary form.
FIX_TEXT = "CLICK cannot take undecoded(). Write the rung's logic in its place, or remove the rung."


def undecoded(
    error: str,
    *,
    rung: int,
    row: int | None = None,
    column: int | None = None,
    stop: UndecodedStop,
    lone_next: Sequence[int] = (),
    to_the_end: bool = False,
) -> None:
    """Stop the scope here, in place of a CLICK rung that laddercodec could not decode.

    ``ladder_to_pyrung()`` writes this call for laddercodec's marker rung. Each argument is
    a field of :class:`laddercodec.Undecoded`. *error* says why decoding failed. *rung*,
    *row* and *column* say where, each counted from 0. Pass ``stop="end"`` in the main
    program and ``stop="return"`` in a subroutine. *lone_next* lists the CLICK rungs, from 0,
    of ``next()`` rungs after the marker that have no ``for()`` above them. The importer sets
    it, and the notice names those rungs. Pass ``to_the_end=True`` when laddercodec stopped
    reading at that rung, so the marker stands for it and every rung after it.

    The call must be the only thing in a rung with no conditions of its own. The rung may
    sit in a For loop. When a scan reaches the marker, the main program ends the scan there
    and a subroutine returns. No later rung or iteration of the loop runs. Outside a For
    loop, the rungs after the marker in the same scope are left out of the program, because
    no scan reaches them.

    Raises:
        ValueError: If laddercodec refuses a field, such as a blank *error*, or if
            *to_the_end* is not a bool.
        RuntimeError: If the call is not alone in a rung of its own with no conditions,
            or if *stop* does not match the scope.
    """
    ctx = _require_rung_context("undecoded")
    ctx._assert_no_pending_required_builder("undecoded")
    program = Program._current()
    if program is None:
        raise RuntimeError("undecoded() must be used inside a Program.")
    logic = ctx._rung
    if not marker_rung_alone(ctx):
        raise RuntimeError(
            "undecoded() must be the only thing in a rung with no conditions. "
            "Write it as: with rung(): undecoded(...)"
        )
    marker = Undecoded(error, rung, row, column, stop)
    expected = "end" if program._current_subroutine is None else "return"
    if marker.stop != expected:
        where = "the main program" if expected == "end" else "a subroutine"
        raise RuntimeError(
            f"undecoded(stop={marker.stop!r}) cannot be in {where}. Pass stop={expected!r} there."
        )
    numbers = _rung_numbers(lone_next)
    if numbers is None:
        raise ValueError(
            "undecoded() needs lone_next as a list of rung numbers counted from 0, such as "
            f"lone_next=[3] for a next() at CLICK rung 4. It got {lone_next!r}."
        )
    if not isinstance(to_the_end, bool):
        raise ValueError(f"undecoded() needs to_the_end as True or False. It got {to_the_end!r}.")
    source_file, source_line = _capture_source(depth=2)
    instruction = UndecodedInstruction(marker, numbers, to_the_end, in_loop=ctx._loop is not None)
    instruction.source_file, instruction.source_line = source_file, source_line
    logic.add_instruction(instruction)


def _rung_numbers(value: Any) -> tuple[int, ...] | None:
    """Return *value* as a tuple of non-negative ints, or None if it is not one."""
    if isinstance(value, (str, bytes, Mapping)):
        return None
    try:
        numbers = tuple(value)
    except TypeError:
        return None
    if all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in numbers):
        return numbers
    return None


def scope_markers(program: Program) -> Iterator[tuple[str | None, int, Any]]:
    """Yield ``(subroutine, rung_index, marker)`` for each marker in *program*, in order.

    A marker is an ``undecoded()`` or an ``as_drawn()``. Main comes first, then each
    subroutine by name. *subroutine* is None for the main program. *rung_index* counts from
    0. A marker in a For loop comes with the index of the rung that holds the loop.
    """

    def markers(instructions: Sequence[Any]) -> Iterator[Any]:
        for instruction in instructions:
            if isinstance(instruction, ForLoopInstruction):
                yield from markers(instruction.instructions)
            elif instruction.ENDS_SCOPE:
                yield instruction

    scopes: list[tuple[str | None, list[Rung]]] = [(None, program.rungs)]
    scopes.extend((name, program.subroutines[name]) for name in sorted(program.subroutines))
    for subroutine, rungs in scopes:
        for index, rung in enumerate(rungs):
            for marker in markers(rung._instructions):
                yield subroutine, index, marker


def undecoded_rungs(program: Program) -> Iterator[tuple[str | None, int, UndecodedInstruction]]:
    """Yield ``(subroutine, rung_index, marker)`` for each ``undecoded()`` in *program*.

    *subroutine* is None for the main program. *rung_index* counts from 0. A marker in a
    For loop comes with the index of the rung that holds the loop.
    """
    for subroutine, index, marker in scope_markers(program):
        if isinstance(marker, UndecodedInstruction):
            yield subroutine, index, marker


def undecoded_notice(program: Program) -> str:
    """Return one line for each marker in *program*, or ``""`` if it has none.

    The markers are ``undecoded()`` and ``as_drawn()``. Each line names the rung, says why
    the marker is there and says what it does to the scan.
    """
    return "\n".join(
        f"{marker.reason(rung_label(subroutine, index))} {marker.effect()}"
        for subroutine, index, marker in scope_markers(program)
    )
