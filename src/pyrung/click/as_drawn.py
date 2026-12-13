"""The as_drawn marker, which holds a CLICK rung that CLICK's Syntax Check refuses.

CLICK saves a project with a rung that fails its Syntax Check. It refuses only the write to
the PLC. ``ladder_to_pyrung()`` reads such a rung as ``as_drawn(rows, stop="end")`` in a
rung of its own. *rows* holds the rung as laddercodec writes it in a ladder CSV, with the
blank cells at the end of each row left out. The rung's ``comment()`` says why CLICK
refuses the rung.

The scan stops at the marker, as it does at ``undecoded()``. The export to CLICK writes the
rows back as they are, and the CircuitPython code refuses them.
"""

from __future__ import annotations

import csv
import io
import os
import tempfile
import warnings
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from laddercodec import (
    CSV_HEADER,
    Box,
    Branch,
    Circuit,
    Code,
    LaddercodecError,
    LayoutError,
    RefusedFieldWarning,
    check,
    circuits,
    csv_rows,
    read_csv,
)

from pyrung.core._source import _capture_source
from pyrung.core.instruction import Instruction
from pyrung.core.program.context import Program, _require_rung_context
from pyrung.core.program.context import _state as _building_state

if TYPE_CHECKING:
    from laddercodec import Rung as LcRung

    from pyrung.core.context import ScanContext
    from pyrung.core.rung import Rung

AsDrawnStop = Literal["end", "return"]

#: The CLICK finding codes about how a rung's lines connect.
WIRING_CODES = frozenset(
    {
        Code.NOT_SERIES_PARALLEL,
        Code.SHORTED_CONTACT,
        Code.NO_RAIL,
        Code.FEEDS_NO_BOX,
        Code.NO_COIL,
        Code.UNPOWERED_BOX,
        Code.UNWIRED_INPUT,
        Code.OUTPUT_ABOVE_BOX_INPUTS,
        Code.SHARED_INPUT_NET,
        Code.INPUTS_FROM_DIFFERENT_BRANCHES,
        Code.INPUT_WITHOUT_CONTACT,
        Code.INPUT_SHARES_ENABLE,
        Code.INPUTS_SHARE_CONTACTS,
    }
)

_MISSING_WIRE = "draw the missing wire"
_OWN_PIN_CONTACTS = (
    "give each pin row contacts of its own, and move any other output to a rung of its own"
)

#: What to change in CLICK, by laddercodec's code for the refusal.
_ADVICE: dict[str, str] = {
    Code.NOT_SERIES_PARALLEL: "redraw the rung as contacts in series and in parallel",
    Code.SHORTED_CONTACT: "remove the wire that runs around the contact",
    Code.NO_RAIL: _MISSING_WIRE,
    Code.FEEDS_NO_BOX: _MISSING_WIRE,
    Code.NO_COIL: _MISSING_WIRE,
    Code.UNPOWERED_BOX: _MISSING_WIRE,
    Code.UNWIRED_INPUT: _MISSING_WIRE,
    Code.OUTPUT_ABOVE_BOX_INPUTS: _OWN_PIN_CONTACTS,
    Code.SHARED_INPUT_NET: _OWN_PIN_CONTACTS,
    Code.INPUTS_FROM_DIFFERENT_BRANCHES: _OWN_PIN_CONTACTS,
    Code.INPUT_SHARES_ENABLE: _OWN_PIN_CONTACTS,
    Code.INPUTS_SHARE_CONTACTS: _OWN_PIN_CONTACTS,
    Code.INPUT_WITHOUT_CONTACT: "put a contact on the pin's row",
}


@dataclass(frozen=True)
class Refusal:
    """Why CLICK's Syntax Check refuses a rung, in laddercodec's words.

    ``click_id`` is CLICK's error, such as ``C0001``, when laddercodec gives one. ``code``
    is laddercodec's code for the refusal, or None for a pin that no wire reaches.
    """

    message: str
    click_id: str | None
    code: str | None

    @property
    def text(self) -> str:
        """The message with CLICK's error after it in brackets, such as ``... (C0001)``."""
        message = self.message.rstrip().rstrip(".")
        return f"{message} ({self.click_id})" if self.click_id else message

    @property
    def advice(self) -> str:
        """What to change in CLICK, as a sentence that starts with "In CLICK"."""
        change = _ADVICE.get(str(self.code), "redraw the rung until its Syntax Check passes")
        return f"In CLICK, {change}."


def _boxes(found: Iterable[Circuit]) -> Iterator[Box]:
    """Yield every box of *found*."""

    def boxes(branch: Branch) -> Iterator[Box]:
        for item in branch.outputs:
            if isinstance(item, Box):
                yield item
            else:
                yield from boxes(item)

    for circuit in found:
        yield from boxes(circuit.branch)


def _unwired_pin(found: Iterable[Circuit]) -> bool:
    """Return True if a box in *found* uses a pin that no wire from the left rail reaches."""
    for box in _boxes(found):
        names = getattr(box.instruction, "pin_names", None)
        labels = getattr(box.instruction, "pin_labels", None)
        if names is None or labels is None:
            continue
        wired = dict(box.pins)
        for name, label in zip(names(), labels(), strict=True):
            if label is not None and name not in wired:
                return True
    return False


def read_circuits(rung: LcRung) -> list[Circuit] | Refusal:
    """Return laddercodec's circuits of *rung*, or a :class:`Refusal` if CLICK refuses it.

    CLICK refuses a rung whose circuit ``circuits()`` can't read, a rung where a box uses a
    pin that no wire reaches, and a rung with a wiring finding of ``check()`` that a CLICK
    was seen to refuse. The refusal quotes the first finding of laddercodec's
    ``check()`` that has a CLICK error. Without one, it quotes the ``LayoutError``, with the
    cell of a ``check()`` finding of the same code. The finding counts rows from 1, as
    CLICK does. Some ``LayoutError`` messages count them from 0.
    """
    error: LayoutError | None = None
    found: list[Circuit] | None = None
    try:
        found = circuits(rung)
    except LayoutError as exc:
        error = exc
    unwired = found is not None and _unwired_pin(found)
    # CLICK refuses some rungs that circuits() reads: a box's pin rows drawn as CLICK forbids,
    # such as under a coil on the box's input wire (C000A). Only a box with pin rows can be
    # drawn so, and check() is slow, so a rung without one skips it.
    if found is not None and not unwired and not any(box.pins for box in _boxes(found)):
        return found
    findings = check([rung])
    for finding in findings:
        if finding.captured and finding.click_id and finding.code in WIRING_CODES:
            message = finding.message.removesuffix(f" (CLICK: {finding.click_id})")
            return Refusal(message, finding.click_id, str(finding.code))
    if found is not None and not unwired:
        return found
    if error is None:
        return Refusal("a pin of a box has no wire from the left rail", None, None)
    code = None if error.code is None else str(error.code)
    for finding in findings:
        same = finding.code == error.code and finding.code in WIRING_CODES
        if same and finding.row is not None:
            # The finding ends with why CLICK's response is unknown, in brackets. Strip only
            # a trailing bracket, so an inner " (" never cuts the reason short.
            message = finding.message
            if message.endswith(")") and " (" in message:
                message = message.rsplit(" (", 1)[0]
            return Refusal(message, error.click_id, code)
    return Refusal(str(error), error.click_id, code)


def rung_rows(rung: LcRung) -> tuple[tuple[str, ...], ...]:
    """Return the rows that laddercodec's ``csv_rows()`` writes for *rung*.

    A data row holds 33 cells: the marker, columns A to AE, and AF. A comment row holds
    ``#`` and one line of the rung's comment.
    """
    return tuple(tuple(row) for row in csv_rows([rung]))


def rows_text(rows: Iterable[Sequence[str]]) -> str:
    """Return *rows* as CSV lines, without the blank cells at the end of each data row.

    A data row keeps at least two cells, so that a blank row still reads as a row.
    """
    lines: list[str] = []
    for row in rows:
        cells = list(row)
        if cells and cells[0] != "#":
            while len(cells) > 2 and cells[-1] == "":
                cells.pop()
        buffer = io.StringIO()
        csv.writer(buffer, lineterminator="\n").writerow(cells)
        lines.append(buffer.getvalue().removesuffix("\n"))
    return "\n".join(lines)


def _parse_rows(text: str) -> tuple[tuple[str, ...], ...]:
    """Return the rows of *text*, each data row padded to the 33 cells of a CSV row.

    Each line may start with spaces, which are not part of the row. A blank line is skipped.
    """
    rows: list[tuple[str, ...]] = []
    width = len(CSV_HEADER)
    for line in text.splitlines():
        stripped = line.lstrip()
        if not stripped.strip():
            continue
        cells = next(csv.reader([stripped]))
        if cells[0] != "#" and len(cells) < width:
            cells += [""] * (width - len(cells))
        rows.append(tuple(cells))
    return tuple(rows)


def as_drawn_token(rows: Iterable[Sequence[str]], stop: str) -> str:
    """Return the text that stands for an as_drawn rung in the importer's checks.

    The importer and the export's check compare this text, so two markers match only when
    their rows and stop match.
    """
    return f"as_drawn({stop},{rows_text(rows)!r})"


def _read_rung(rows: tuple[tuple[str, ...], ...]) -> LcRung:
    """Return the one rung that laddercodec reads from *rows*.

    Raises:
        ValueError: If laddercodec cannot read the rows, or if they hold no rung or more
            than one.
    """
    with tempfile.TemporaryDirectory() as name:
        path = Path(name) / "main.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle, lineterminator="\n").writerows([CSV_HEADER, *rows])
        try:
            with warnings.catch_warnings():
                # The importer reads with unchecked=True too, so the rows read the same.
                warnings.simplefilter("ignore", RefusedFieldWarning)
                rungs = read_csv(path, as_written=True, unchecked=True)
        except LaddercodecError as exc:
            text = str(exc).replace(f"{path.parent}{os.sep}", "")
            raise ValueError(f"laddercodec cannot read the rows of as_drawn(): {text}") from None
    if len(rungs) != 1:
        raise ValueError(
            f"as_drawn() holds the rows of one CLICK rung, which start with one R row. "
            f"Its rows hold {len(rungs)} rungs."
        )
    return rungs[0]


class AsDrawnInstruction(Instruction):
    """A marker that stops its scope, in place of a rung that CLICK's Syntax Check refuses.

    ``rows`` holds the rung's CSV rows as laddercodec writes them, each data row with all
    33 cells. ``stop`` is ``"end"`` in the main program and ``"return"`` in a subroutine.
    The marker writes nothing. It is the last rung of its scope, so a no-op ``execute`` is
    enough to stop the scope.
    """

    INERT_WHEN_DISABLED = True
    ENDS_SCOPE = True
    _reads = ()
    _writes = ()
    _conditions = ()
    _structural_fields = ("rows", "stop")

    def __init__(self, rows: tuple[tuple[str, ...], ...], stop: AsDrawnStop) -> None:
        self.rows = rows
        self.stop: AsDrawnStop = stop
        self.click_rung = _read_rung(rows)
        found = read_circuits(self.click_rung)
        if not isinstance(found, Refusal):
            raise ValueError(
                "CLICK's Syntax Check accepts the rung in as_drawn(), so pyrung can run it. "
                "Import the program again, or write the rung as pyrung code."
            )
        self.refusal = found

    @property
    def token(self) -> str:
        """The text that stands for this marker in the export's check (``as_drawn_token``)."""
        return as_drawn_token(self.rows, self.stop)

    def execute(self, ctx: ScanContext, enabled: bool) -> None:
        """Do nothing. No rung follows the marker in its scope."""

    def is_terminal(self) -> bool:
        """The marker must be the only instruction in its rung."""
        return True

    def reason(self, at: str | None = None) -> str:
        """Return why the marker is there, as one sentence.

        The sentence names *at*, the marker's place in pyrung, when it is given.
        """
        where = f" at {at}" if at else ""
        return f"CLICK's Syntax Check refuses the rung{where}: {self.refusal.text}."

    def effect(self) -> str:
        """Return what the marker does to the scan, as a sentence."""
        if self.stop == "end":
            return "Each scan ends at this rung, so no rung after it in main runs."
        return "The subroutine returns at this rung, so no rung after it runs."


#: What to do about a marker, after the advice of its refusal.
FIX_TEXT = (
    "Then import the project again. Until then, the export to CLICK writes the rung as it is."
)


def as_drawn(rows: str, *, stop: AsDrawnStop) -> None:
    """Stop the scope here, in place of a CLICK rung that CLICK's Syntax Check refuses.

    ``ladder_to_pyrung()`` writes this call for such a rung. *rows* holds the rung's rows
    of a ladder CSV, one row on each line. The first cell of the rung's first row is R.
    Spaces at the start of a line and blank lines are ignored, and each data row may leave
    out the blank cells at its end. Pass ``stop="end"`` in the main program and
    ``stop="return"`` in a subroutine.

    The call must be the only thing in a rung with no conditions, outside a For loop. The
    rungs after it in the same scope never run. The export to CLICK writes the rows as
    they are, comment rows included, and leaves out the rung's ``comment()``.

    Raises:
        ValueError: If laddercodec cannot read *rows* as one rung, or if CLICK's Syntax
            Check accepts the rung.
        RuntimeError: If the call is not alone in a rung of its own with no conditions,
            or if *stop* does not match the scope.
    """
    ctx = _require_rung_context("as_drawn")
    ctx._assert_no_pending_required_builder("as_drawn")
    program = Program._current()
    if program is None:
        raise RuntimeError("as_drawn() must be used inside a Program.")
    logic = ctx._rung
    # A rung() context sets _loop, to None outside a For loop. The context of a branch()
    # or a forloop() capture has no _loop at all.
    alone = (
        getattr(ctx, "_loop", True) is None
        and not _building_state._building.forloops
        and not logic._use_prior_snapshot
        and not logic._conditions
        and not logic._instructions
        and not logic._branches
    )
    if not alone:
        raise RuntimeError(
            "as_drawn() must be the only thing in a rung with no conditions, outside a "
            'For loop. Write it as: with rung(): as_drawn("""...""", stop="end")'
        )
    expected = "end" if program._current_subroutine is None else "return"
    if stop != expected:
        where = "the main program" if expected == "end" else "a subroutine"
        raise RuntimeError(
            f"as_drawn(stop={stop!r}) cannot be in {where}. Pass stop={expected!r} there."
        )
    if not isinstance(rows, str):
        raise ValueError(f"as_drawn() needs its rows as one string. It got {rows!r}.")
    source_file, source_line = _capture_source(depth=2)
    instruction = AsDrawnInstruction(_parse_rows(rows), stop)
    instruction.source_file, instruction.source_line = source_file, source_line
    logic.add_instruction(instruction)


def as_drawn_rungs(program: Program) -> Iterator[tuple[str | None, int, AsDrawnInstruction]]:
    """Yield ``(subroutine, rung_index, marker)`` for each as_drawn marker in *program*.

    *subroutine* is None for the main program. *rung_index* counts from 0.
    """
    scopes: list[tuple[str | None, list[Rung]]] = [(None, program.rungs)]
    scopes.extend((name, program.subroutines[name]) for name in sorted(program.subroutines))
    for subroutine, rungs in scopes:
        for index, rung in enumerate(rungs):
            for instruction in rung._instructions:
                if isinstance(instruction, AsDrawnInstruction):
                    yield subroutine, index, instruction
