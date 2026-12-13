"""Rung analysis: the circuit of each CSV rung -> the rungs that the emitter writes.

laddercodec's ``circuits()`` reads the wiring of a rung as CLICK's Syntax Check does.  It
returns one ``Circuit`` for each CLICK rung: the CSV rung, then each rung that the Syntax
Check splits off because its outputs meet the others only at the rail.  The first becomes
a pyrung rung, and each later one a ``.continued()`` rung.

Example rung grid (two parallel contacts A/B, then C in series):

    R, A, T, C, AF
     , B,  ,  ,

``circuits()`` reads it as ``Branch((Parallel((A, B)), C), (Box(AF),))``.  The importer
turns it into the condition ``Series(Parallel(A, B), C)``.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import replace

from laddercodec import (
    Box,
    Branch,
    CompareContact,
    Contact,
)
from laddercodec import Parallel as LcParallel
from laddercodec import Series as LcSeries

from pyrung.click._topology import Leaf, Parallel, Series, SPNode, make_compound
from pyrung.click.as_drawn import Refusal, as_drawn_token, read_circuits, rung_rows
from pyrung.click.codegen._syntax import _cell_text
from pyrung.click.codegen.constants import _PIN_RE
from pyrung.click.codegen.models import (
    RungRole,
    _AnalyzedRung,
    _InstructionInfo,
    _PinInfo,
    _RawRung,
    _SourceOutput,
)
from pyrung.click.codegen.shaping import NOP
from pyrung.click.codegen.utils import _parse_af_args
from pyrung.core._messages import internal_error

_RAW_FIELD = re.compile(r",(6076|2223|1221)=([^,]*)")


def _warn_raw(token: str, scope: str, rung_index: int) -> None:
    """Warn when an imported rung holds a ``raw(...)`` instruction.

    laddercodec keeps an instruction as ``raw(...)`` when pyrung has no form for it, and a
    ``raw(...)`` does nothing when pyrung runs. The token names the instruction's class,
    such as Copy or Email. A Fill with a termination code gets its own wording, because
    pyrung runs a Fill with no code.
    """
    if not token.startswith("raw("):
        return
    class_name = re.split(r"[,)]", token[len("raw(") :], maxsplit=1)[0].strip()
    place = f"{scope}, rung {rung_index + 1}"
    # The decoded-fields form of a Copy shows its fields. The hex form shows none of them.
    fields = dict(_RAW_FIELD.findall(token)) if class_name == "Copy" else {}
    if fields.get("2223") == "2":
        dest = fields.get("6076", "?")
        if fields.get("1221") == "-1":
            message = f"pyrung cannot run the Fill into {dest} with a termination code in {place}."
        else:
            message = f"pyrung cannot run the Fill into {dest} in {place}."
    else:
        message = f"pyrung cannot run the {class_name or 'instruction'} in {place}."
    warnings.warn(f"{message} The simulation skips it.", stacklevel=3)


# ---------------------------------------------------------------------------
# One CSV rung
# ---------------------------------------------------------------------------


def _as_drawn_rung(raw: _RawRung, refusal: Refusal, *, role: RungRole, stop: str) -> _AnalyzedRung:
    """Return the rung that keeps *raw*, which CLICK's Syntax Check refuses, as ``as_drawn()``.

    A CLICK saves such a rung and refuses only the write to the PLC, so the import keeps
    it as drawn. The rung may sit in a For loop. A For or Next rung can't be a
    marker, because the loop needs both.
    """
    if role not in (RungRole.NORMAL, RungRole.FORLOOP_BODY):
        raise ValueError(
            f"CLICK refuses this rung: {refusal.text}. pyrung cannot keep a For or Next "
            f"rung as as_drawn(). {refusal.advice} Then read the program again."
        )
    token = as_drawn_token(rung_rows(raw.rung), stop)
    return _AnalyzedRung(
        comment=f"CLICK refuses this rung: {refusal.text}. Redraw it in CLICK.",
        condition_tree=None,
        instructions=[_InstructionInfo(token, None, [], wire=0)],
        role=role,
        source_outputs=(_SourceOutput(token, None, ()),),
    )


class _CircuitReader:
    """Turns the circuits of one CSV rung into pyrung's condition trees and pins.

    Each contact becomes a ``Leaf`` with its text and its cell in the rung, so that two
    cells with one text stay two contacts.
    """

    def __init__(self, raw: _RawRung) -> None:
        self._raw = raw

    def tree(self, term: object) -> SPNode:
        if isinstance(term, (Contact, CompareContact)):
            label, row, col = self._raw.contacts[id(term)]
            return Leaf(label, row, col)
        if isinstance(term, LcSeries):
            return make_compound([self.tree(child) for child in term.terms], Series)
        if isinstance(term, LcParallel):
            return make_compound([self.tree(child) for child in term.legs], Parallel)
        raise TypeError(f"laddercodec returned {term!r} as a term of a circuit")

    def outputs(self, branch: Branch, path: list[SPNode]) -> list[tuple[list[SPNode], Box]]:
        """Return each box under *branch* with the series terms from the rail to it."""
        here = path + [self.tree(term) for term in branch.conditions]
        found: list[tuple[list[SPNode], Box]] = []
        for item in branch.outputs:
            if isinstance(item, Box):
                found.append((here, item))
            else:
                found.extend(self.outputs(item, here))
        return found

    def af_token(self, box: Box) -> str:
        """Return laddercodec's text of the box's instruction, as the importer reads it."""
        instruction = box.instruction
        if isinstance(instruction, str):
            return instruction
        return _cell_text(instruction.to_csv(), contact=False, typed_quotes=self._raw.typed_quotes)

    def pins(self, box: Box, af_token: str) -> list[_PinInfo]:
        """Return the pins that the box uses, each with the circuit that feeds it.

        ``read_circuits()`` refuses a rung where no wire reaches a pin that the box uses,
        so every such pin has a circuit here.
        """
        pin_names = getattr(box.instruction, "pin_names", None)
        pin_labels = getattr(box.instruction, "pin_labels", None)
        if pin_names is None or pin_labels is None:
            return []
        names: tuple[str, ...] = pin_names()
        labels: tuple[str | None, ...] = pin_labels()
        terms = dict(box.pins)
        pins: list[_PinInfo] = []
        for name, label in zip(names, labels, strict=True):
            if label is None:
                continue
            match = _PIN_RE.match(label)
            if match is None:
                raise TypeError(f"laddercodec returned {label!r} as the label of a pin")
            if name not in terms:
                raise ValueError(internal_error(f"no wire joins the left rail to {label}"))
            tree = self.tree(terms[name])
            pins.append(
                _PinInfo(
                    name=match.group(1),
                    arg=match.group(2),
                    conditions=[str(leaf.label) for leaf in _leaves(tree)],
                    condition_tree=tree,
                )
            )
        return pins


def _leaves(tree: SPNode) -> list[Leaf]:
    if isinstance(tree, Leaf):
        return [tree]
    return [leaf for child in tree.children for leaf in _leaves(child)]


def _series(terms: list[SPNode]) -> SPNode | None:
    return make_compound(terms, Series) if terms else None


def _analyze_single_rung(
    rung: _RawRung, *, role: RungRole = RungRole.NORMAL, stop: str = "end"
) -> list[_AnalyzedRung]:
    """Return the pyrung rungs of one CSV rung: the rung, then a ``.continued()`` rung for
    each rung that CLICK's Syntax Check splits off.

    The shared contacts of a circuit's outputs become the rung's condition, and the rest of
    each output's contacts its branch. A For loop's rungs and a rung of NOPs stay one pyrung
    rung, with no condition of their own. A rung that CLICK's Syntax Check refuses becomes
    one ``as_drawn()`` rung with *stop*, which is ``"return"`` in a subroutine.
    """
    comment = _comment(rung.rung.comment)
    found = read_circuits(rung.rung)
    if isinstance(found, Refusal):
        return [_as_drawn_rung(rung, found, role=role, stop=stop)]
    reader = _CircuitReader(rung)
    pieces: list[_AnalyzedRung] = []
    source: list[_SourceOutput] = []
    for number, circuit in enumerate(found):
        root = [reader.tree(term) for term in circuit.branch.conditions]
        instructions: list[_InstructionInfo] = []
        for path, box in reader.outputs(circuit.branch, []):
            af_token = reader.af_token(box)
            pins = reader.pins(box, af_token)
            instructions.append(
                _InstructionInfo(af_token, _series(path[len(root) :]), pins, wire=number)
            )
            source.append(
                _SourceOutput(af_token, _series(path), tuple(replace(p) for p in pins), number)
            )
        pieces.append(
            _AnalyzedRung(
                comment=comment if number == 0 else None,
                condition_tree=_series(root),
                instructions=instructions,
                role=role,
                is_continued=number > 0,
            )
        )
    if not pieces:
        # A rung with no box that a rail or a contact reaches, such as a blank one.
        return [
            _AnalyzedRung(
                comment=comment,
                condition_tree=None,
                instructions=[_InstructionInfo(NOP, None, [])],
                role=role,
                source_outputs=(_SourceOutput(NOP, None, ()),),
            )
        ]
    merge = role is not RungRole.NORMAL or all(
        instr.af_token == NOP for piece in pieces for instr in piece.instructions
    )
    if merge and len(pieces) > 1:
        # pyrung has no .continued() in a For loop. CLICK's split of a rung of NOPs is not
        # known, so its NOPs stay in one rung, each behind its own contacts.
        instructions = [
            replace(instr, branch_tree=out.tree, wire=0)
            for instr, out in zip(
                (instr for piece in pieces for instr in piece.instructions), source, strict=True
            )
        ]
        pieces = [
            _AnalyzedRung(
                comment=comment,
                condition_tree=None,
                instructions=instructions,
                role=role,
            )
        ]
        source = [replace(out, wire=0) for out in source]
    pieces[0].source_outputs = tuple(source)
    return pieces


def _comment(text: str | None) -> str | None:
    """Return the rung comment without the blank lines at its end, or None if it is blank."""
    lines = text.split("\n") if text else []
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines) if lines else None


def _analyze_rungs(
    raw_rungs: list[_RawRung],
    *,
    source_name: str | None = None,
    file_name: str | None = None,
    subroutine: bool,
    warn_raw: bool = True,
) -> list[_AnalyzedRung]:
    """Analyze topology of each rung.

    When *source_name* is provided, analysis and rendering errors identify that source and
    the 1-indexed raw rung number. *file_name* names the CSV file in those errors, as the
    errors of the read name it. *subroutine* is True for
    a subroutine's rungs, where a marker must say ``stop=return``. With *warn_raw* False,
    a ``raw(...)`` gets no warning. The export's own check passes False.
    """
    analyzed: list[_AnalyzedRung] = []

    def where(rung_index: int) -> str:
        """Return the start of an error about raw rung *rung_index*, counted from 0."""
        source = " ".join(part for part in (source_name, file_name and f"({file_name})") if part)
        return f"{source}, rung {rung_index + 1}: " if source else f"Rung {rung_index + 1}: "

    # The first marker of the scope, as a raw rung index. An unpaired next() after it may
    # have lost its for() to the marker. marker_at is that marker's place in *analyzed*, and
    # lone_nexts holds the raw rung indexes of those next() rungs.
    first_marker: int | None = None
    marker_at = 0
    lone_nexts: list[int] = []
    # The first marker inside a For loop, as a raw rung index. That marker may have held a
    # for() or a next(), and then pyrung would nest the rungs after it at the wrong depth.
    loop_marker: int | None = None

    def refuse_loop_marker(marker: int, why: str) -> ValueError:
        """Return the error for the marker at raw rung *marker*, whose loop does not pair up."""
        return ValueError(
            f"{where(marker)}laddercodec could not decode this rung inside a For loop, "
            f"and the rung may have held a for() or a next(). {why} So pyrung cannot tell "
            "which rungs the loop holds. Rewrite the rung in CLICK, then read the program "
            "again."
        )

    # A warning names the scope as "main" or as 'subroutine "name"'.
    if not subroutine:
        scope = "main"
    elif source_name:
        scope = source_name[0].lower() + source_name[1:]
    else:
        scope = "a subroutine"

    def analyze_all(rung_index: int, *, role: RungRole = RungRole.NORMAL) -> list[_AnalyzedRung]:
        try:
            pieces = _analyze_single_rung(
                raw_rungs[rung_index], role=role, stop="return" if subroutine else "end"
            )
        except ValueError as exc:
            if source_name is None:
                raise
            raise ValueError(f"{where(rung_index)}{exc}") from None
        if source_name is not None:
            for piece in pieces:
                piece.source = where(rung_index).removesuffix(": ")
        return pieces

    def analyze_one(rung_index: int, *, role: RungRole) -> _AnalyzedRung:
        # A rung in a For loop is always one pyrung rung.
        (rung,) = analyze_all(rung_index, role=role)
        return rung

    # CLICK's paste drops return() from the main program and end() from a subroutine, with no
    # message. Refuse them here so the dropped rung is not a silent loss.
    for index, raw in enumerate(raw_rungs):
        for token in raw.afs:
            if warn_raw:
                _warn_raw(token, scope, index)
            if subroutine and token == "end()":
                raise ValueError(
                    f"{where(index)}end() is in a subroutine. CLICK drops it there. "
                    "Use return() in a subroutine."
                )
            if not subroutine and token.startswith("return("):
                raise ValueError(
                    f"{where(index)}return() is in the main program. CLICK drops it there. "
                    "Use end() in the main program."
                )

    # Strip the trailing unconditional end() rung. CLICK needs it, and pyrung_to_ladder
    # appends it. A conditional end() is the program's own end_early(), so it stays.
    if raw_rungs:
        last = raw_rungs[-1]
        if (
            last.afs == ["end()"]
            and len(last.rung.conditions) == 1
            and all(cell == "-" for cell in last.rung.conditions[0])
        ):
            raw_rungs = raw_rungs[:-1]

    def note_marker(rung_index: int, token: str) -> None:
        """Check the stop of the undecoded marker in *token*, and keep it if it is the first."""
        nonlocal first_marker, marker_at
        # Two markers can stand for a for() and its next(). The rungs between them would then
        # nest one level off, and no count of for() and next() rungs would show it.
        if loop_marker is not None:
            raise refuse_loop_marker(
                loop_marker,
                f"CLICK rung {rung_index + 1} is another rung that laddercodec could not decode.",
            )
        if first_marker is None:
            first_marker = rung_index
            marker_at = len(analyzed)
        # laddercodec's decode() always makes stop=end, so a subroutine's CSV can hold
        # a marker that pyrung's undecoded() would refuse in a subroutine.
        stop = _undecoded_stop(token)
        if subroutine and stop not in (None, "return"):
            raise ValueError(
                f"{where(rung_index)}the undecoded marker says stop={stop}, and a subroutine "
                'can only return. Make the marker with stop="return", then read the '
                'program again. decode_program() and write_csv(..., stop="return") do this. '
                "write_csv() keeps the stop of a marker that it is given."
            )
        if not subroutine and stop not in (None, "end"):
            raise ValueError(
                f"{where(rung_index)}the undecoded marker says stop={stop}, and the main "
                'program can only end. Make the marker with stop="end", then read the '
                "program again. decode_program() and write_csv() do this. "
                "write_csv() keeps the stop of a marker that it is given."
            )

    # First pass: detect for/next grouping
    i = 0
    while i < len(raw_rungs):
        rung = raw_rungs[i]
        af0 = rung.afs[0] if rung.afs else ""

        if af0.startswith("for("):
            # for/next block; nested blocks count their own for()/next() pair
            analyzed.append(analyze_one(i, role=RungRole.FORLOOP_START))
            i += 1
            depth = 1
            while i < len(raw_rungs):
                body_rung = raw_rungs[i]
                body_af = body_rung.afs[0] if body_rung.afs else ""
                if body_af == "next()":
                    analyzed.append(analyze_one(i, role=RungRole.FORLOOP_NEXT))
                    i += 1
                    depth -= 1
                    if depth == 0:
                        break
                    continue
                if body_af.startswith("for("):
                    analyzed.append(analyze_one(i, role=RungRole.FORLOOP_START))
                    depth += 1
                else:
                    if body_af.startswith("undecoded("):
                        note_marker(i, body_af)
                        if loop_marker is None:
                            loop_marker = i
                    analyzed.append(analyze_one(i, role=RungRole.FORLOOP_BODY))
                i += 1
            # A marker with to_the_end stands for the rest of the file, so the next() is among
            # the rungs that laddercodec did not read.
            if (
                depth
                and loop_marker is not None
                and not (loop_marker == len(raw_rungs) - 1 and _undecoded_to_the_end(raw_rungs[-1]))
            ):
                raise refuse_loop_marker(
                    loop_marker, "The rungs end inside a For loop that has no next()."
                )
        elif af0 == "next()":
            if loop_marker is not None:
                raise refuse_loop_marker(
                    loop_marker, f"CLICK rung {i + 1} is a next() with no for() above it."
                )
            if first_marker is None:
                raise ValueError(
                    f"{where(i)}this next() has no for() above it. Either the program has no "
                    "for() rung, or laddercodec could not read the rung that held it. Add the "
                    "for() rung in CLICK, or remove the next(), then read the program again."
                )
            # A marker outside a loop may have replaced the for(). Program leaves out every
            # rung after that marker, so a NOP that builds is enough for the next().
            lone_nexts.append(i)
            comment = (
                f"CLICK rung {i + 1} is a next() with no for() above it. Remove this empty rung "
                "when you write the loop in place of undecoded()."
            )
            own_comment = analyze_one(i, role=RungRole.FORLOOP_NEXT).comment
            if own_comment:
                comment += "\n" + own_comment
            analyzed.append(
                _AnalyzedRung(
                    comment=comment,
                    condition_tree=None,
                    instructions=[_InstructionInfo(NOP, None, [])],
                )
            )
            i += 1
        else:
            if af0.startswith("undecoded("):
                note_marker(i, af0)
            analyzed.extend(analyze_all(i))
            i += 1

    if lone_nexts:
        # Add lone_next= to the marker's AF token, so the emitter writes it into undecoded().
        # emitted_logic_mismatch() compares this token with the one in source_outputs, so
        # change both.
        numbers = ",".join(str(index) for index in lone_nexts)

        def with_lone_next(token: str) -> str:
            return f"{token[:-1]},lone_next=[{numbers}])"

        marker_rung = analyzed[marker_at]
        marker_rung.instructions[0].af_token = with_lone_next(marker_rung.instructions[0].af_token)
        if marker_rung.source_outputs:
            marker_rung.source_outputs = tuple(
                replace(out, af_token=with_lone_next(out.af_token))
                for out in marker_rung.source_outputs
            )
    return analyzed


def _undecoded_to_the_end(raw: _RawRung) -> bool:
    """Return True if *raw* is an undecoded marker with ``to_the_end``."""
    token = raw.afs[0] if raw.afs else ""
    if not token.startswith("undecoded("):
        return False
    _, kwargs = _parse_af_args(token[len("undecoded(") : -1])
    return dict(kwargs).get("to_the_end") not in (None, "0")


def _undecoded_stop(token: str) -> str | None:
    """Return the ``stop=`` value of laddercodec's ``undecoded(...)`` AF token, or None."""
    _, kwargs = _parse_af_args(token[len("undecoded(") : -1])
    return dict(kwargs).get("stop")
