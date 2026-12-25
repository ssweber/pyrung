"""cause() against the two scans that it compares, on the generated programs of the why() tests.

The checks read the printed text.  They get the truth from the journal of each scan, from the
states in the history and from the same scan run again with other inputs.  They use no code that
builds the answer.

Set ``PYRUNG_CAUSE_SEEDS=300`` to check that many programs of each kind.  It takes minutes.  With it
set, an input that the answer leaves out fails the test only in the programs of ``KNOWN_MISSES``.
"""

from __future__ import annotations

import os
import random
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest

from pyrung import PLC
from pyrung.core.executor import (
    InstructionRun,
    LoopIterationRun,
    ReadOccurrence,
    RungRun,
    WriteOccurrence,
)
from pyrung.core.instruction.control import CallInstruction
from pyrung.core.state import value_changed
from pyrung.core.validation.render import operand_name
from tests.patching import patch_names

from .test_why_agrees_with_the_scans import (
    BITS,
    INPUTS,
    NUMBERS,
    SWITCHES,
    Rung,
    _asked,
    _drawn,
    _program,
    _rung_at,
    _timed_program,
    written,
)

VALUE = r"-?\d+|True|False|None"
#: ``Tag(5)``, ``Tag(3->5)`` or ``Tag(5, before Other(3))``.
SHOWN = re.compile(rf"([\w.]+)\(({VALUE})(?:->({VALUE}))?(?:, before ([\w.]+)\(({VALUE})\))?\)")
#: The tags whose value why() and cause() show as it is after the scan.
AFTER_THE_SCAN = ("T_", "Ct_")


@dataclass(frozen=True)
class Fault:
    """Something wrong with an answer."""

    kind: str
    scan: int
    tag: str
    detail: str


class Scan:
    """What one scan did, from its journal."""

    def __init__(self, plc: PLC, number: int) -> None:
        self.number = number
        self._tags = plc._ensure_pdg().tags
        self.entry = plc.history.at(number - 1).tags
        self.exit = plc.history.at(number).tags
        owner = plc._causal_lineage.owner_at(number)
        assert owner is not None
        capture = owner.replay_capture_at(number)
        assert capture is not None
        #: Each write in the order of the scan, with its place in that order.
        self.writes: list[tuple[int, str, Any, bool]] = []
        self.resolved: dict[str, Any] = {}
        self.spans: dict[int, tuple[int, int]] = {}
        #: How the scan ran each rung and instruction, by its id: the rung that called its
        #: subroutine, its rungs and its own run.
        self.solves: dict[int, list[tuple[str, list[Any], Any]]] = {}
        #: Which instruction of which call stored each tag.
        self.stored: set[tuple[int, str, str]] = set()
        #: Whether a loop did the last write of each tag.
        self.in_a_loop: dict[str, bool] = {}
        self._at = 0
        self._walk(capture.body, False)
        self._note(capture.body, False, "", [], None)

    def _note(self, body: Any, loop: bool, caller: str, rungs: list[Any], instr: Any) -> None:
        for item in body:
            if isinstance(item, WriteOccurrence) and item.domain == "tag":
                self.in_a_loop[item.name] = loop
                self.stored.add((id(instr), caller, item.name))
            elif isinstance(item, LoopIterationRun):
                self._note(item.body, True, caller, rungs, instr)
            elif isinstance(item, RungRun):
                mine = [*rungs, item]
                self._keep(item.rung, caller, mine, item)
                self._note(item.body, loop, caller, mine, instr)
            elif isinstance(item, InstructionRun):
                self._keep(item.instruction, caller, rungs, item)
                if isinstance(item.instruction, CallInstruction):
                    place = rungs[-1].rung_id
                    name = f"{place.subroutine} " if place.subroutine else ""
                    self._note(item.body, False, f"{name}r{place.rung_index + 1}", [], None)
                else:
                    self._note(item.body, loop, caller, rungs, item.instruction)

    def _keep(self, what: Any, caller: str, rungs: list[Any], run: Any) -> None:
        self.solves.setdefault(id(what), []).append((caller, rungs, run))

    def _walk(self, body: Any, in_a_rung: bool) -> None:
        for item in body:
            if isinstance(item, (ReadOccurrence, WriteOccurrence)):
                self._at += 1
                if item.domain != "tag":
                    continue
                if isinstance(item, WriteOccurrence):
                    self.writes.append((self._at, item.name, item.after, in_a_rung))
                elif item.source in ("resolved", "default"):
                    self.resolved[item.name] = item.value
            else:
                assert isinstance(item, (RungRun, InstructionRun, LoopIterationRun))
                start = self._at
                self._walk(item.body, in_a_rung or isinstance(item, RungRun))
                self.spans[id(item)] = start, self._at

    def value(self, name: str, at: int) -> Any:
        """Return the value of a tag right after the first *at* events of the scan."""
        for place, other, value, _in_a_rung in reversed(self.writes):
            if other == name and place <= at:
                return value
        # The history has no value for a tag until something writes it.
        default = getattr(self._tags.get(name), "default", None if "." in name else 0)
        return self.entry.get(name, self.resolved.get(name, default))

    def held(self, name: str, first: int, last: int) -> list[Any]:
        """Return each value that a tag had between two events."""
        inside = [v for at, other, v, _ in self.writes if other == name and first < at <= last]
        return [self.value(name, first), *inside]


#: A scan, with how it ran the rung or None.
_Read = tuple[Scan, Any]


def same(left: Any, right: Any) -> bool:
    return not value_changed(left, right)


def text_of(value: Any) -> str:
    return repr(value)


class Case:
    """A program, the inputs and forces of each scan, and the PLC that ran them."""

    def __init__(self, seed: int, loops: bool, scans: int = 9) -> None:
        pick = random.Random(seed)
        self.seed, self.loops = seed, loops
        self.program = (
            _timed_program(pick)
            if loops
            else _program(pick, ends_early=seed % 2 == 1, several=seed % 3 == 0)
        )
        # The inputs of each scan, and the forces that it holds.
        self.log: list[tuple[dict[str, Any], dict[str, Any]]] = []
        values: dict[str, Any] = {tag.name: 0 for tag in INPUTS}
        values |= {tag.name: False for tag in SWITCHES} | {"Ptr": 1}
        forces: dict[str, Any] = {}
        for _ in range(scans):
            # Most scans change one or two inputs, as an operator does.  Some change them all.
            count = pick.choice([0, 1, 1, 1, 2, 2, len(values)])
            for name in pick.sample(sorted(values), count):
                old = values[name]
                values[name] = (
                    not old
                    if isinstance(old, bool)
                    else pick.randint(1, 3)
                    if name == "Ptr"
                    else pick.choice([0, 3, 5])
                )
            if seed % 4 == 0 and pick.random() < 0.3:
                forces = (
                    {} if forces else {pick.choice([*BITS, *NUMBERS]).name: pick.choice([0, 5])}
                )
                forces = {
                    n: bool(v) if n in {b.name for b in BITS} else v for n, v in forces.items()
                }
            self.log.append((dict(values), dict(forces)))
        self.run()

    def run(self) -> None:
        self.plc = PLC(self.program, dt=0.01)
        self.plc.set_rtc(datetime(2026, 1, 1, 12))
        for inputs, forces in self.log:
            _set(self.plc, inputs, forces)
            self.plc.step()
            if self.plc.mode == "stop":
                break
        self.scans: dict[int, Scan] = {}

    def scan(self, number: int) -> Scan:
        if number not in self.scans:
            self.scans[number] = Scan(self.plc, number)
        return self.scans[number]

    def asked(self) -> list[str]:
        return _asked(self.plc) if self.loops else written(self.plc)

    def changes(self) -> Iterator[tuple[str, int]]:
        """Yield each tag that a rung can write with each scan that changed it."""
        history = self.plc.history
        for number in range(1, self.plc.state.scan_id + 1):
            before, after = history.at(number - 1).tags, history.at(number).tags
            for name in self.asked():
                default = getattr(self.plc._ensure_pdg().tags.get(name), "default", 0)
                if not same(before.get(name, default), after.get(name, default)):
                    yield name, number


def _set(plc: PLC, inputs: dict[str, Any], forces: dict[str, Any]) -> None:
    held = dict(plc.forces)
    for name in held.keys() - forces.keys():
        plc.unforce(name)
    for name, value in forces.items():
        if name not in held or held[name] != value:
            # Not every program has every tag, and PLC.force() refuses an unknown name.
            plc._input_overrides.add_force(name, value)
    patch_names(plc, inputs)


class _Anything(list[str]):
    """The values of a clock that no rung read, which nothing in the journal can deny."""

    def __contains__(self, _value: object) -> bool:
        return True


class Check:
    """The checks of one answer."""

    _any_value = _Anything()

    def __init__(self, case: Case, tag: str, number: int) -> None:
        self.case, self.tag, self.number = case, tag, number
        self.answer = case.plc.cause(tag, scan=number)
        self.faults: list[Fault] = []
        names = case.plc._ensure_pdg().tags
        self.names = {operand_name(each): name for name, each in names.items()}
        self.crumbs = 0

    def fault(self, kind: str, detail: str) -> None:
        self.faults.append(Fault(kind, self.number, self.tag, detail))

    def run(self) -> list[Fault]:
        answer = self.answer
        if answer is None:
            self.fault("no answer", "the tag changed")
            return self.faults
        self.lines = [answer._rung(rung) for rung in answer.rungs]
        self.text = str(answer)
        if len(self.lines) <= 15 and not all(line in self.text for line in self.lines):
            self.fault("text", "a rung is not in the text")
        self._heading()
        if self.number > 1:
            for rung, step, line in zip(answer.rungs, answer.steps, self.lines, strict=True):
                self._rung(rung, step.before, line)
            self._misses()
            shown = "\n".join([*self.text.splitlines()[1:], *self.lines])
            if not re.search(r"->|\[(was|stored)|forced|after this rung|no rung stored", shown):
                self.fault("nothing differs", "the answer shows no difference between the scans")
            looped = self.case.scan(self.number).in_a_loop.get(self.tag)
            if looped and "  a rung in a loop shows its last pass" not in self.text:
                self.fault("another pass of the loop", "the answer does not say so")
        return self.faults

    # -- The lines above the rungs ----------------------------------------------------------

    def _heading(self) -> None:
        now = self.case.scan(self.number)
        default = getattr(self.case.plc._ensure_pdg().tags.get(self.tag), "default", 0)
        old, new = now.entry.get(self.tag, default), now.exit[self.tag]
        first, *rest = [line for line in self.text.splitlines() if not line.startswith("        ")]
        if first != f"{self.tag} {old!r}->{new!r} at scan {self.number}  [cause]":
            self.fault("heading", first)
        forces = [log[1] for log in self.case.log]
        held, before = forces[self.number - 1], forces[self.number - 2] if self.number > 1 else {}
        for line in rest:
            if found := re.match(r"  ([\w.]+) is forced (\S+?)(?::|$)", line):
                if text_of(held.get(found[1])) != found[2]:
                    self.fault("force", line)
            elif found := re.match(r"  ([\w.]+) was forced (\S+) in the scan before", line):
                if found[1] in held or text_of(before.get(found[1])) != found[2]:
                    self.fault("force", line)
            elif line.startswith("  no rung stored this value"):
                stored = [
                    v for _at, name, v, in_a_rung in now.writes if in_a_rung and name == self.tag
                ]
                if stored and same(stored[-1], new):
                    self.fault("no rung stored it", line)
            elif line.startswith("  from outside the program: "):
                for change in line.partition(": ")[2].split(", "):
                    self._outside(change)

    def _outside(self, change: str) -> None:
        found = re.fullmatch(rf"([\w.]+) ({VALUE})->({VALUE})", change)
        if found is None:
            if not change.startswith("and "):
                self.fault("outside", f"cannot read {change}")
            return
        now, before = self.case.scan(self.number), self.case.scan(self.number - 1)
        name, old, new = found.groups()
        if name.startswith(("sys.", "rtc.")) and name not in now.entry:
            for scan, value in (now, new), (before, old):
                if name in scan.resolved and text_of(scan.resolved[name]) != value:
                    self.fault(
                        "outside", f"{change}: scan {scan.number} read {scan.resolved[name]}"
                    )
            return
        first_rung = min((at for at, _n, _v, in_a_rung in now.writes if in_a_rung), default=10**9)
        start = now.value(name, first_rung - 1)
        if text_of(start) != new:
            self.fault("outside", f"{change}: the scan started with {start}")
        elif name in now.entry and same(now.entry[name], start):
            self.fault("outside", f"{change}: the scan before left {start}")
        if old not in map(text_of, before.held(name, 0, 10**9)):
            self.fault("outside", f"{change}: the scan before never had {old}")

    # -- One rung -------------------------------------------------------------------------

    def _runs(self, scan: Scan, shown: Any) -> list[tuple[list[Any], Any, set[str]] | None]:
        """Return the rungs that the scan solved for an entry, outermost first, its own run and
        what it stored.

        Two instructions of a loop can be on one line of the source, so there can be several.
        """
        rung = _rung_at(self.case.plc, (shown.subroutine, shown.rung_index, shown.branch_path))
        inside = [each for each in rung._instructions if not isinstance(each, Rung)]
        found: list[tuple[list[Any], Any, set[str]] | None] = []
        for holder, alone, instructions in _drawn(rung, inside):
            if (alone or holder).source_line == shown.source_line:
                solves = scan.solves.get(id(alone or holder), [])
                caller = shown.place.removeprefix("called by ")
                if caller:
                    solves = [each for each in solves if each[0] == caller]
                stored = {
                    name
                    for each in instructions
                    for instr, by, name in scan.stored
                    if instr == id(each) and caller in ("", by)
                }
                # The answer shows the last pass of a loop.
                found.append((*solves[-1][1:], stored) if solves else None)
        return found

    def _rung(self, rung: Any, before: Any, line: str) -> None:
        now, old = self.case.scan(self.number), self.case.scan(self.number - 1)
        others, count, found = self.faults, self.crumbs, []
        for runs in zip(self._runs(now, rung), self._runs(old, before), strict=True):
            self.faults, self.crumbs = [], count
            shown = [
                run if each.ran else None for each, run in zip((rung, before), runs, strict=True)
            ]
            self._check_rung(line, now, old, *shown)
            if shown != [*runs]:
                self.fault("not run, but it ran", line)
            found.append((len(self.faults), len(found), self.faults, self.crumbs))
        _count, _at, best, self.crumbs = min(found)
        self.faults = others + best
        if rung.ran and not rung.powered:
            self._goes_on(rung.conditions, line)

    def _goes_on(self, group: Any, line: str) -> None:
        """Check that each contact that keeps a rung off tells the reader where to look next."""
        first, *notes = line.split("\n        ")
        for part in group.parts:
            if part.on is not False:
                continue
            if not hasattr(part, "values"):
                self._goes_on(part, line)
                continue
            for value in part.values:
                changed = rf"(?<![\w.]){re.escape(value.text)}\((\S+->|\S+, before )"
                crumb = rf": (.*, )?{re.escape(value.tag_name)}( \(|,|$)|, and \d+ more$"
                if not (
                    re.search(changed, first)
                    or any(re.search(crumb, note) for note in notes)
                    # The text of a long Or counts the contacts that stayed off.
                    or re.search(r"and \d+ more that stayed off", first)
                    # No rung or input sets a clock, so there is no scan to go on to.
                    or value.tag_name.startswith(("sys.", "rtc."))
                ):
                    self.fault("missing crumb", f"{value.tag_name}: {line}")

    def _check_rung(self, line: str, now: Scan, old: Scan, ran_now: Any, ran_old: Any) -> None:
        first, *notes = line.split("\n        ")
        state = re.match(r"  (on |off|not run) ", first)
        assert state is not None, first
        was = re.search(r"    \[([^\]]*)\]$", first)
        said = was[1] if was else None
        if (state[1] == "not run") != (ran_now is None):
            self.fault("power", f"{state[1]}: {first}")
            return
        if ran_now is not None and (state[1] == "on ") != ran_now[0][-1].enabled:
            self.fault("power", first)
        if ran_old is None:
            if said != "was not run":
                self.fault("old power", f"the scan before did not run it: {first}")
        else:
            on = "was on" if ran_old[0][-1].enabled else "was off"
            differs = ran_now is None or ran_now[0][-1].enabled != ran_old[0][-1].enabled
            if differs and not (said or "").startswith(on):
                self.fault("old power", f"{on}: {first}")
            if not differs and said is not None:
                self._stored(said, ran_now[2], ran_old[2])
        body = first[: was.start()] if was else first
        conditions, *others = body.partition(" -- ")[2].split("; ")
        boxes = body.partition(" -- ")[0].partition(": ")[2]
        for text, strict in [(conditions, True), *((each, False) for each in [boxes, *others])]:
            for found in SHOWN.finditer(text):
                if found[1] in self.names:
                    self._value(found, strict, (now, ran_now), (old, ran_old), first)
        for note in notes:
            self._note(note, ran_now, ran_old)

    def _stored(self, said: str, now: set[str], old: set[str]) -> None:
        found = re.fullmatch(r"stored (.+) only in (this scan|the scan before)", said)
        only = now - old if found and found[2] == "this scan" else old - now
        if found is None or not {*found[1].split(", ")} <= only:
            self.fault("stored only in one scan", said)

    def _could_read(self, scan: Scan, runs: list[Any] | None, name: str, strict: bool) -> list[str]:
        """Return the values that a rung can have read.  A contact reads as its rung starts."""
        if name.startswith(("sys.", "rtc.")) and name not in scan.entry:
            # The journal has a clock only if some rung read it.
            known = name in scan.resolved
            return [text_of(scan.resolved[name])] if known else self._any_value
        if runs is None:
            return [text_of(scan.value(name, 10**9))]
        found = [text_of(scan.value(name, scan.spans[id(run)][0])) for run in runs[0]]
        if strict:
            return found
        found += [text_of(v) for v in scan.held(name, *scan.spans[id(runs[1])])]
        return found + [text_of(scan.value(name, 10**9))] * name.startswith(AFTER_THE_SCAN)

    def _value(self, found: Any, strict: bool, now: _Read, old: _Read, line: str) -> None:
        text, first, second, other, was = found.groups()
        name = self.names[text]
        if now[1] is None:
            if second or other or first not in self._could_read(*old, name, strict):
                self.fault("value", f"{found[0]} was not read in the scan before: {line}")
            return
        new = second or first
        if new not in self._could_read(*now, name, strict):
            self.fault("value", f"{found[0]} was not read: {line}")
        before, value = (self.names.get(other), was) if other else (name, first)
        if before is not None and value not in self._could_read(*old, before, strict):
            kind = "old value" if second or other else "change not shown"
            self.fault(kind, f"{found[0]} differs from the scan before: {line}")

    # -- Crumbs ---------------------------------------------------------------------------

    def _note(self, note: str, ran_now: Any, ran_old: Any) -> None:
        head, _, items = note.partition(": ")
        if head == "changed by a rung after this rung read it":
            for name in items.split(", "):
                self._put_back(name, ran_now, ran_old, note)
            return
        late = head.startswith("changed in scan")
        if not re.fullmatch(
            rf"same in scan {self.number - 1}"
            rf"|changed in scan {self.number - 1}, after this rung read it",
            head,
        ):
            self.fault("crumb", f"cannot read {note}")
            return
        for item in items.split(", "):
            if item.startswith("and "):
                continue
            name, _, since = item.partition(" (")
            text = f"since scan {self.number - 1}" if late else since.removesuffix(")")
            self._crumb(name, text, late, ran_now, ran_old, note)

    def _put_back(self, name: str, ran_now: Any, ran_old: Any, note: str) -> None:
        """Check a value that a rung stored in the scan before without a change of that scan."""
        now, old = self.case.scan(self.number), self.case.scan(self.number - 1)
        start = old.spans[id(ran_old[1])][0]
        stored = [v for at, n, v, in_a_rung in old.writes if in_a_rung and n == name and at > start]
        left = now.value(name, 0)
        if (
            not stored
            or not same(stored[-1], left)
            or text_of(left) not in self._could_read(now, ran_now, name, False)
        ):
            self.fault("late crumb", note)
        if self.case.plc.cause(name, scan=self.number - 1) is not None:
            self.fault("late crumb without its scan", note)

    def _crumb(
        self, name: str, since: str, late: bool, ran_now: Any, ran_old: Any, note: str
    ) -> None:
        number = self.number
        now, old = self.case.scan(number), self.case.scan(number - 1)
        read_now = self._could_read(now, ran_now, name, False)
        read_old = self._could_read(old, ran_old, name, False)
        left = now.value(name, 0)
        if late:
            if text_of(left) not in read_now or same(old.value(name, 0), left):
                self.fault("late crumb", note)
        elif not {*read_now} & {*read_old}:
            self.fault("crumb: not the same", note)
        if not since:
            return
        self.crumbs += 1
        if since == "since the start":
            true, steady = self._since(name, left)
            if true != 0:
                self.fault("crumb: since the start", f"{name} changed in scan {true}")
        else:
            scan = int(since.removeprefix("since scan "))
            true, steady = self._since(name, left)
            if true != scan:
                self.fault("crumb: wrong scan", f"{name} changed in scan {true}, not {scan}")
            back = self.case.plc.cause(name, scan=scan)
            after = self.case.plc.history.at(scan).tags[name]
            if back is None or f"->{after!r} at scan {scan}  [cause]" not in str(back):
                self.fault("crumb: no answer", f"cause({name}, scan={scan})")
        if not late and text_of(left) not in read_now:
            self.fault("crumb: another value", f"{name}: read {read_now}, held {left}")
        if not steady:
            self.fault("crumb: other values in between", f"{name} {since}")

    def _since(self, name: str, value: Any) -> tuple[int, bool]:
        """Return the scan that set the tag to its value, and whether it had no other value since."""
        since = 0
        for number in range(self.number - 1, 0, -1):
            if not same(self.case.scan(number).value(name, 0), value):
                since = number
                break
        between = range(since + 1, self.number)
        held = [v for n in between for v in self.case.scan(n).held(name, 0, 10**9)]
        return since, all(same(v, value) for v in held)

    # -- What the answer leaves out -------------------------------------------------------

    def _misses(self) -> None:
        """Run the scan again with fewer changes, and look for each input that matters."""
        (was, held), (inputs, forces) = self.case.log[self.number - 2 : self.number]
        inputs_changed = [name for name in inputs if inputs[name] != was[name]]
        forces_changed = [n for n in {**held, **forces} if held.get(n) != forces.get(n)]
        keys = [("input", n) for n in inputs_changed] + [("force", n) for n in forces_changed]

        def result(changed: list[tuple[str, str]]) -> Any:
            plc = self.case.plc.fork(self.number - 1)
            pinned = {
                n: v
                for n, v in {**held, **forces}.items()
                if n in (forces if ("force", n) in changed or n not in forces_changed else held)
            }
            _set(plc, {n: inputs[n] if ("input", n) in changed else was[n] for n in was}, pinned)
            plc.step()
            return plc.state.tags.get(self.tag, 0)

        after = self.case.scan(self.number).exit[self.tag]
        if not same(result(keys), after):
            self.fault("harness", "the scan run again ends in another value")
            return
        every = "\n".join([self.text, *self.lines])
        nothing = result([]) if keys else None
        for key in keys:
            kind, name = key
            needed = not same(result([each for each in keys if each != key]), after)
            alone = not same(result([key]), nothing)
            if not needed and not alone:
                continue
            if kind == "force":
                shown = re.search(rf"^  {name} (is|was) forced", every, re.M) is not None
                named = shown
            else:
                shown = re.search(rf"\b{name}(\(\S+?->| \S+->)", every) is not None
                named = re.search(rf"\b{name}\b", every) is not None
            how = "needed" if needed else "enough alone, not needed"
            if not named:
                self.fault(f"miss: {kind} {how}, not named", name)
            elif not shown:
                self.fault(f"miss: {kind} {how}, named but not as changed", name)


def check(case: Case) -> tuple[int, list[Fault], int]:
    """Return the number of answers, what is wrong with them, and the number of crumbs."""
    faults: list[Fault] = []
    answers = crumbs = 0
    for tag, number in case.changes():
        each = Check(case, tag, number)
        faults += each.run()
        answers, crumbs = answers + 1, crumbs + each.crumbs
    return answers, faults, crumbs


#: The inputs that matter and that the answer does not name, by the kind and the seed of the program.
#: cause() shows what changed.  It does not show what a change prevented.
KNOWN_MISSES = {
    # The change kept a rung without power that would have stored another value.
    ("plain", 19): {(4, "Tmp", "Go"), (4, "Tmp", "Stop")},
    ("plain", 20): {(2, "Tmp", "Go")},
    ("plain", 24): {(3, "X", "D"), (6, "Motor", "D")},
    ("loops", 4): {(3, "Tmp", "Stop")},
    ("loops", 10): {(8, "Inner", "Go")},
    ("loops", 11): {(7, "Ready", "Stop")},
    # A rung stored the same value as before, but would have stored another one.
    ("plain", 42): {(2, "X", "A")},
}
SEEDS = int(os.environ.get("PYRUNG_CAUSE_SEEDS", "0"))
PLAIN = range(SEEDS) if SEEDS else [*range(21), 24, 42]
LOOPS = range(SEEDS) if SEEDS else [0, 1, 2, 3, 4, 5, 10, 11]
CASES = [*(("plain", seed) for seed in PLAIN), *(("loops", seed) for seed in LOOPS)]


@pytest.mark.parametrize("kind, seed", CASES)
def test_cause_agrees_with_both_scans(kind: str, seed: int) -> None:
    _answers, faults, _crumbs = check(Case(seed, kind == "loops"))
    wrong = [fault for fault in faults if not fault.kind.startswith("miss: input")]
    assert not wrong
    if (kind, seed) in KNOWN_MISSES or not SEEDS:
        missed = {(each.scan, each.tag, each.detail) for each in faults}
        assert missed == KNOWN_MISSES.get((kind, seed), set())
