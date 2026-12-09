"""Lay out each CLICK rung with laddercodec's ``lay_out()``.

The export describes a rung as a laddercodec ``Circuit``: which contacts are in series,
which are in parallel, and which boxes they feed. ``lay_out()`` returns the rungs that
CLICK's syntax check draws for that circuit, and ``csv_rows()`` writes their rows. So a
pasted rung survives the syntax check unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NoReturn

from laddercodec import (
    Box,
    Branch,
    Circuit,
    Code,
    Coil,
    Contact,
    Counter,
    Drum,
    LaddercodecError,
    LayoutError,
    Parallel,
    Series,
    Shift,
    Timer,
    csv_rows,
    lay_out,
    replace,
)
from laddercodec import Instruction as LcInstruction
from laddercodec import Rung as LcRung

from pyrung.core._messages import internal_error
from pyrung.core.condition import AllCondition, AnyCondition, Condition, text_window_of
from pyrung.core.rung import Rung

from .types import _RoughCell

_TOO_WIDE = (
    "This rung is wider than CLICK allows. CLICK has 31 contact columns, A to AE. "
    "Split the rung into smaller rungs."
)

_NOP_SPLIT = (
    "CLICK can't split this rung, because a branch that holds a NOP meets the other outputs "
    "only at the rail. Move each NOP into a rung of its own, such as `with rung(X1): nop()`, "
    "or remove it."
)


# ---- What the export lays out ----
@dataclass
class _Item:
    """A box: its cell, and the pins that feed it.

    The cell is a laddercodec instruction, ``"NOP"`` or a ``_RoughCell``. Each pin is
    ``(name, condition, text)``, such as ``("reset", X2, ".reset()")``. The text is
    pyrung's, and the export writes it only for a box that laddercodec could not build.
    """

    cell: Any
    path: str
    source: Any = None
    pins: list[tuple[str, Condition, str]] = field(default_factory=list)


@dataclass
class _Branch:
    """Conditions in series, then the boxes and branches that hang off their end."""

    conditions: list[Condition]
    items: list[_Item | _Branch]
    path: str
    source: Any


# ---- The same, with every contact turned into its cell ----
@dataclass(frozen=True)
class _Leaf:
    """A contact: laddercodec's ``Contact`` or ``CompareContact``, or a ``_RoughCell``.

    The path and the condition name the contact in an error.
    """

    cell: Any
    path: str = ""
    source: Any = None


@dataclass(frozen=True)
class _Group:
    """Terms in parallel, or in series. An empty series is a wire."""

    parallel: bool
    terms: tuple[_Leaf | _Group, ...]


_Term = _Leaf | _Group


@dataclass(frozen=True)
class _Box:
    cell: Any
    source: Any
    # (laddercodec's pin name such as ".reset", the term that feeds it, pyrung's pin text)
    pins: tuple[tuple[str, _Term, str], ...]


@dataclass(frozen=True)
class _Fork:
    terms: tuple[_Term, ...]
    items: tuple[_Box | _Fork, ...]


class _LayoutMixin:
    """Lay out rungs, branches, pins and loop rows with laddercodec."""

    # The comment of the source rung that is being drawn, until its first CLICK rung takes it.
    _pending_comment: str | None = None
    # Each CLICK rung drawn so far in this program, with the path and source that an error names.
    _lc_rungs: list[tuple[LcRung, str, Any]]
    # Whether any rung holds a stand-in cell. Only the rows hold the text of such a cell.
    _drew_stand_ins: bool = False
    # Validation sets this, because csv_rows() lays out and reads back every rung a second
    # time. The rows then come from _cell_rows(), which keeps some rows with no contact and
    # no box that csv_rows() leaves out.
    _cells_only: bool = False

    if TYPE_CHECKING:

        def _raise_issue(self, *, path: str, message: str, source: Any) -> NoReturn: ...
        def _next_marker(self) -> str: ...
        def _instruction_cell(self, instruction: Any, *, path: str) -> Any: ...
        def _pin_specs(
            self, instruction: Any, *, path: str
        ) -> list[tuple[str, Condition, str]]: ...
        def _condition_leaf_cell(self, condition: Condition, *, path: str) -> Any: ...

    def _box_item(self, instruction: Any, *, path: str) -> _Item:
        """Return the box of *instruction*, with its pins."""
        cell = self._instruction_cell(instruction, path=path)
        return _Item(cell, path, instruction, self._pin_specs(instruction, path=path))

    def _render_network(
        self,
        conditions: list[Condition],
        items: list[_Item | _Branch],
        *,
        path: str,
        source: Any,
    ) -> list[tuple[str, ...]]:
        """Return the rows ``(marker, A..AE, AF)`` for *conditions* feeding *items*.

        CLICK splits a circuit into one rung for each output that hangs straight from the
        rail, so the rows can hold several rungs.
        """
        root = _Branch(list(conditions), items, path, source)
        fork = self._resolve_pins(root, self._resolve(root))
        stand_ins = _StandIns(fork) if _has_rough(fork) else None
        if stand_ins is not None:
            self._drew_stand_ins = True
        # Each contact of the circuit, by id, so that a too-wide error can name its source.
        leaves: dict[int, _Leaf] = {}
        try:
            circuit = Circuit(_lc_branch(fork, stand_ins, leaves))
            rungs = lay_out(circuit)
            if self._pending_comment:
                # The comment goes on the first CLICK rung of the source rung.
                rungs[0] = replace(rungs[0], comment=self._pending_comment)
                self._pending_comment = None
            rows = _cell_rows(rungs) if self._cells_only else csv_rows(rungs)
        except LayoutError as exc:
            # A too-wide error names the contact that does not fit. The rung that the export
            # builds for a branch has no source line, so fall back to a part of the circuit
            # that has one.
            leaf = leaves.get(id(exc.term)) if exc.term is not None else None
            where, src = (leaf.path, leaf.source) if leaf is not None else (path, source)
            if getattr(src, "source_line", None) is None:
                found = _first_with_line(root)
                src = src if found is None else found
            self._raise_issue(path=where, message=_layout_message(exc), source=src)
        except LaddercodecError as exc:
            self._raise_issue(path=path, message=internal_error(str(exc)), source=source)
        if getattr(source, "source_line", None) is None:
            found = _first_with_line(root)
            source = source if found is None else found
        self._lc_rungs.extend((rung, path, source) for rung in rungs)
        rendered: list[tuple[str, ...]] = []
        for row in rows:
            marker = self._next_marker() if row[0] == "R" else row[0]
            cells = row[1:]
            if stand_ins is not None and marker != "#":
                cells = stand_ins.restore(cells)
            rendered.append((marker, *cells))
        return rendered

    def _render_rung_items(self, rung: Rung, *, path: str) -> list[tuple[str, ...]]:
        """Return the CLICK rungs for a rung's conditions and items, with their pin rows."""
        tree = self._branch_tree(rung, path=path, conditions=list(rung._conditions))
        if not tree.items:
            return []
        rows: list[tuple[str, ...]] = []
        for piece in _click_rungs(tree):
            rows.extend(
                self._render_network(
                    piece.conditions, piece.items, path=piece.path, source=piece.source
                )
            )
        return rows

    def _branch_tree(self, rung: Rung, *, path: str, conditions: list[Condition]) -> _Branch:
        """Convert *rung* to a :class:`_Branch`. A branch that holds no output draws no rows."""
        instruction_index_by_id = {id(item): idx for idx, item in enumerate(rung._instructions)}
        branch_index_by_id = {id(item): idx for idx, item in enumerate(rung._branches)}
        items: list[_Item | _Branch] = []
        for item in rung._execution_items:
            if isinstance(item, Rung):
                branch_idx = branch_index_by_id.get(id(item))
                if branch_idx is None:
                    self._raise_issue(
                        path=f"{path}.branch",
                        message="Internal error: branch item missing from branch index map.",
                        source=item,
                    )
                branch_path = f"{path}.branch[{branch_idx}]"
                if any(
                    type(instruction).__name__ == "ForLoopInstruction"
                    for instruction in item._instructions
                ):
                    self._raise_issue(
                        path=f"{branch_path}.instruction",
                        message=(
                            "A forloop() cannot go inside a branch() in CLICK. Move the "
                            "forloop() to a rung of its own."
                        ),
                        source=item,
                    )
                branch = self._branch_tree(
                    item,
                    path=branch_path,
                    conditions=list(item._conditions[item._branch_condition_start :]),
                )
                if branch.items:
                    items.append(branch)
                continue
            instruction_idx = instruction_index_by_id.get(id(item))
            if instruction_idx is None:
                self._raise_issue(
                    path=f"{path}.instruction",
                    message="Internal error: instruction item missing from instruction index map.",
                    source=item,
                )
            instruction_path = f"{path}.instruction[{instruction_idx}]({type(item).__name__})"
            items.append(self._box_item(item, path=instruction_path))
        return _Branch(conditions, items, path, rung)

    # ---- Contacts to cells ----
    def _resolve(self, branch: _Branch) -> _Fork:
        """Turn each contact of *branch* into its cell, in the order that the rows read them.

        The boxes get no pins here. :meth:`_resolve_pins` adds them afterwards, so the
        export reports a bad pin contact only after the contacts of the rung itself.
        """
        terms = self._terms(branch.conditions, path=f"{branch.path}.condition")
        items: list[_Box | _Fork] = []
        for item in branch.items:
            if isinstance(item, _Branch):
                items.append(self._resolve(item))
            else:
                items.append(_Box(item.cell, item.source, ()))
        return _Fork(tuple(terms), tuple(items))

    def _terms(self, conditions: list[Condition], *, path: str) -> list[_Term]:
        """Return *conditions* in series, with each And opened up into its own terms."""
        return [self._term(term, path=path) for term in _series_terms(conditions)]

    def _term(self, condition: Condition, *, path: str) -> _Term:
        if isinstance(condition, AnyCondition):
            if not condition.conditions:
                self._raise_issue(path=path, message="Or() cannot be empty.", source=condition)
            legs = [self._leg(alternative, path=path) for alternative in condition.conditions]
            return legs[0] if len(legs) == 1 else _Group(True, tuple(legs))
        return _Leaf(self._condition_leaf_cell(condition, path=path), path, condition)

    def _leg(self, condition: Condition, *, path: str) -> _Term:
        """Return one alternative of an Or. An alternative with no contact is a wire."""
        terms = self._terms([condition], path=path)
        return terms[0] if len(terms) == 1 else _Group(False, tuple(terms))

    def _resolve_pins(self, branch: _Branch, fork: _Fork) -> _Fork:
        """Return *fork*, the resolved *branch*, with the pins of each box as cells."""
        items: list[_Box | _Fork] = []
        for item, done in zip(branch.items, fork.items, strict=True):
            if isinstance(item, _Branch):
                assert isinstance(done, _Fork)
                items.append(self._resolve_pins(item, done))
                continue
            pins = []
            for name, condition, text in item.pins:
                pin = self._leg(condition, path=f"{item.path}.pin[{name}].condition")
                pins.append((f".{name}", pin, text))
            items.append(_Box(item.cell, item.source, tuple(pins)))
        return _Fork(fork.terms, tuple(items))


def _click_rungs(tree: _Branch) -> list[_Branch]:
    """Split *tree* into the rungs that CLICK draws it as.

    CLICK's syntax check makes each item that hangs straight from the rail a rung of its own.
    The export lays out each rung alone, so the 32-row limit and an error's source line apply
    to that rung.
    """
    if _series_terms(tree.conditions) or len(tree.items) < 2:
        return [tree]
    pieces: list[_Branch] = []
    for item in tree.items:
        if isinstance(item, _Item):
            pieces.append(_Branch([], [item], tree.path, tree.source))
        else:
            pieces.extend(_click_rungs(item))
    return pieces


def _cell_text(token: Any) -> str:
    return token if isinstance(token, str) else token.to_csv()


def _cell_rows(rungs: list[LcRung]) -> list[list[str]]:
    """Return the rows that ``csv_rows(rungs)`` writes, and some rows that it leaves out.

    *rungs* come from ``lay_out()``, so ``csv_rows()`` writes each of them as one CLICK rung
    and writes each cell as its ``to_csv()``. This function writes the rows in the same way,
    without the second layout and the read-back check that ``csv_rows()`` runs on each rung.

    - A box with pins has its token on its main input's row and a label on each pin row
      that it uses.
    - A down counter's up input is on the row above its main input. Both functions drop
      that row when it is blank, unless the row above the counter has a blank AF cell.
      Then both keep it.
    - ``csv_rows()`` leaves out each row below a tall box's main input that holds only blank
      cells and ``|`` wires. This function keeps those rows. Such a row holds no contact and
      no box, and it is never a rung's first row.
    """
    rows: list[list[str]] = []
    for rung in rungs:
        if rung.comment is not None:
            rows.extend(["#", line] for line in rung.comment.split("\n"))
        tokens = rung.instructions
        af = [_cell_text(token) for token in tokens]
        dropped: set[int] = set()
        for start, token in enumerate(tokens):
            if not _pin_labels(token):
                continue
            box: Any = token
            # The writer puts the token on the main input's row, which holds a NOP in the
            # rung, and leaves the rest of the box's rows blank apart from its pin labels.
            lead = box.lead_rows
            for offset in range(box.pin_rows[-1] + 1):
                af[start + offset] = ""
            af[start + lead] = box.to_csv()
            for pin_row, label in zip(box.pin_rows[lead:], box.pin_labels(), strict=True):
                if label is not None:
                    af[start + pin_row] = label
            if start == 0 or tokens[start - 1] != "":
                for offset in range(lead):
                    if any(cell != "" for cell in rung.conditions[start + offset]):
                        break
                    dropped.add(start + offset)
        written = 0
        for index, (conditions, cell) in enumerate(zip(rung.conditions, af, strict=True)):
            if index in dropped:
                continue
            marker = "R" if written == 0 else ""
            rows.append([marker, *(_cell_text(token) for token in conditions), cell])
            written += 1
    return rows


def _first_with_line(branch: _Branch) -> Any:
    """Return the first condition or instruction under *branch* that has a source line."""
    for condition in branch.conditions:
        if getattr(condition, "source_line", None) is not None:
            return condition
    for item in branch.items:
        found = _first_with_line(item) if isinstance(item, _Branch) else item.source
        if getattr(found, "source_line", None) is not None:
            return found
    return None


def _series_terms(terms: list[Condition]) -> list[Condition]:
    """Return *terms* with each And opened up into its own terms."""
    flat: list[Condition] = []
    for term in terms:
        # A TXT compare against a longer literal is an Or underneath, but it is one compare as
        # written.
        term = text_window_of(term)
        if isinstance(term, AllCondition):
            flat.extend(_series_terms(list(term.conditions)))
        else:
            flat.append(term)
    return flat


def _layout_message(exc: LayoutError) -> str:
    """Return the export's message for a circuit that ``lay_out()`` refused."""
    if exc.code == Code.LAYOUT_TOO_WIDE:
        return _TOO_WIDE
    if exc.code == Code.LAYOUT_TOO_TALL:
        return f"This rung draws {exc.rows} rows, and CLICK allows 32. Split it into smaller rungs."
    if exc.code == Code.LAYOUT_NOP_SPLIT:
        return _NOP_SPLIT
    if exc.code == Code.LAYOUT_CANNOT_DRAW:
        # Every rung that pyrung builds is series-parallel, so laddercodec can draw it.
        return internal_error(str(exc))
    return str(exc)


# ---- laddercodec objects ----
def _lc_term(term: _Term, stand_ins: _StandIns | None, leaves: dict[int, _Leaf]) -> Any:
    """Return laddercodec's term for *term*, and add each of its contacts to *leaves*."""
    if isinstance(term, _Group):
        terms = tuple(_lc_term(part, stand_ins, leaves) for part in term.terms)
        return Parallel(terms) if term.parallel else Series(terms)
    if isinstance(term.cell, _RoughCell):
        assert stand_ins is not None
        contact = stand_ins.contact(term.cell.text)
    else:
        contact = term.cell
    leaves.setdefault(id(contact), term)
    return contact


def _lc_branch(fork: _Fork, stand_ins: _StandIns | None, leaves: dict[int, _Leaf]) -> Branch:
    outputs: list[Box | Branch] = []
    for item in fork.items:
        if isinstance(item, _Fork):
            outputs.append(_lc_branch(item, stand_ins, leaves))
            continue
        pins = {name: _lc_term(term, stand_ins, leaves) for name, term, _text in item.pins}
        cell = item.cell
        if isinstance(cell, _RoughCell):
            assert stand_ins is not None
            cell = stand_ins.box(cell.text, item.source, item.pins)
        outputs.append(Box(cell, pins))
    terms = tuple(_lc_term(term, stand_ins, leaves) for term in fork.terms)
    return Branch(terms, tuple(outputs))


def _has_rough(fork: _Fork) -> bool:
    return any(isinstance(cell, _RoughCell) for cell, _output in _cells(fork))


def _cells(fork: _Fork) -> list[tuple[Any, bool]]:
    """Return each cell under *fork*, with True for a box and False for a contact."""
    found: list[tuple[Any, bool]] = []

    def walk_term(term: _Term) -> None:
        if isinstance(term, _Group):
            for part in term.terms:
                walk_term(part)
        else:
            found.append((term.cell, False))

    def walk(node: _Fork) -> None:
        for term in node.terms:
            walk_term(term)
        for item in node.items:
            if isinstance(item, _Fork):
                walk(item)
                continue
            found.append((item.cell, True))
            for _name, term, _text in item.pins:
                walk_term(term)

    walk(fork)
    return found


def _pin_labels(box: Any) -> tuple[str | None, ...]:
    """Return the text of each pin row of a laddercodec box, with None for an unused pin."""
    labels = getattr(box, "pin_labels", None)
    return tuple(labels()) if labels is not None else ()


class _StandIns:
    """laddercodec objects that stand in for the cells that laddercodec could not build.

    ``lay_out()`` takes only laddercodec objects. Each stand-in writes text that no other
    cell of the rung writes. After the layout, :meth:`restore` swaps that text for
    pyrung's. A stand-in box spans the rows and pins of its instruction where pyrung
    knows them. Otherwise it spans one row.
    """

    def __init__(self, fork: _Fork) -> None:
        self._taken_contacts: set[str] = set()
        self._taken_outputs: set[str] = set()
        for cell, output in _cells(fork):
            if isinstance(cell, _RoughCell) or isinstance(cell, str):
                continue
            if not output:
                self._taken_contacts.add(cell.to_csv())
                continue
            self._taken_outputs.add(cell.to_csv())
            self._taken_outputs.update(label for label in _pin_labels(cell) if label)
        self._number = 0
        self._contacts: dict[str, str] = {}
        self._outputs: dict[str, str] = {}

    def contact(self, text: str) -> Contact:
        while True:
            self._number += 1
            address = f"C{self._number}"
            if address not in self._taken_contacts:
                break
        self._contacts[address] = text
        return Contact(address)

    def box(self, text: str, source: Any, pins: tuple[tuple[str, _Term, str], ...]) -> Any:
        names = {name for name, _term, _text in pins}
        while True:
            self._number += 3
            stand_in = _stand_in_box(type(source).__name__, self._number, names)
            # A drum's jump pin writes its step, so its text differs from pyrung's. Only that
            # text and the box's own text hold the number, so only they can be made unique.
            # A fixed label such as ".reset()" is pyrung's text already.
            swapped = {
                label: pin_text
                for label in _pin_labels(stand_in)
                for name, _term, pin_text in pins
                if label and label.startswith(f"{name}(") and label != pin_text
            }
            if not self._taken_outputs.intersection([stand_in.to_csv(), *swapped]):
                break
        self._outputs[stand_in.to_csv()] = text
        self._outputs.update(swapped)
        return stand_in

    def restore(self, cells: list[str]) -> list[str]:
        """Return the cells of one row ``(A..AE, AF)`` with pyrung's text for each stand-in."""
        restored = []
        for cell in cells[:-1]:
            # "T:" marks a contact with a vertical wire on its left edge.
            prefix = "T:" if cell.startswith("T:") else ""
            original = self._contacts.get(cell.removeprefix(prefix))
            restored.append(cell if original is None else prefix + original)
        af = cells[-1]
        restored.append(self._outputs.get(af, af))
        return restored


def _stand_in_box(kind: str, number: int, pins: set[str]) -> LcInstruction:
    """Return a laddercodec box with the pins that *pins* names, at addresses from *number*."""
    if kind in ("OnDelayInstruction", "OffDelayInstruction"):
        timer = "on_delay" if kind == "OnDelayInstruction" else "off_delay"
        return Timer(timer, f"T{number}", f"TD{number}", "1", "Tms", retained=".reset" in pins)
    if kind in ("CountUpInstruction", "CountDownInstruction"):
        counter = "count_up" if kind == "CountUpInstruction" else "count_down"
        return Counter(counter, f"CT{number}", f"CTD{number}", "1", down_enabled=".down" in pins)
    if kind == "ShiftInstruction":
        return Shift(f"C{number}", f"C{number + 1}")
    if kind in ("EventDrumInstruction", "TimeDrumInstruction", "TimeEventDrumInstruction"):
        return Drum(
            "event_drum",
            outputs=(f"C{number}",),
            events=(f"C{number + 1}",),
            pattern=((1,),),
            current_step=f"DS{number}",
            completion_flag=f"C{number + 2}",
            jump_enabled=".jump" in pins,
            # laddercodec reads back no jump step when the jump pin is off.
            jump_step=f"DS{number + 1}" if ".jump" in pins else "",
            jog_enabled=".jog" in pins,
        )
    return Coil(f"C{number}")


# ---- Column A guard ----
def _is_vertical_token(cell: str) -> bool:
    return cell in {"T", "|"} or cell.startswith("T:")


def assert_no_column_a_vertical(rows: list[tuple[str, ...]] | tuple[tuple[str, ...], ...]) -> None:
    """Raise ``ValueError`` if any ladder row has a vertical token in column A.

    Column A is CLICK's left power rail; CLICK rejects ``T``, ``|`` and ``T:``
    there ("Vertical-down tokens are not allowed in Column A").  Rows are
    ``(marker, A, B, ..., AF)``; ``#`` comment rows are skipped.
    """
    for index, row in enumerate(rows):
        if len(row) < 2 or row[0].startswith("#"):
            continue
        if _is_vertical_token(row[1]):
            raise ValueError(
                f"Vertical token {row[1]!r} in column A (row {index}); column A is the "
                "left power rail and cannot carry a T, | or T: marker."
            )


__all__ = [
    "_Item",
    "_LayoutMixin",
    "assert_no_column_a_vertical",
]
