"""Compare the scan in which a tag changed with the scan before it: ``cause()`` mode.

The walk starts at the rungs that write the tag and reads each one in both scans.  From a rung that
differs it goes on to the tags that the rung read with another value.  It never says which
difference is the cause.

Each value has a crumb.  It names the scan in which the tag got the value, so that the reader can
ask about that scan next.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from pyrung.core.state import value_changed
from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME

from ._scan_record import instruction_of
from .live_rungs import _MOST_ITEMS, LiveContact, LiveGroup, LiveRung, LiveRungs, LiveValue, _few
from .why import _distance, _Goal, _own_state, _Row, _Walk

if TYPE_CHECKING:
    from pyrung.core.analysis.pdg import ProgramGraph
    from pyrung.core.executor import RungRun
    from pyrung.core.program import Program

    from ._rung_writes import RungWrite
    from ._scan_record import ScanRecord
    from .models import Transition

#: The rungs that the physical harness and how() add to a scan.  They are not in the program.
_ADDED_RUNGS = ("plant", "PILOT")


@dataclass
class RungStep:
    """What differs in one rung of a :class:`StepCause`."""

    before: LiveRung
    #: The crumb of each tag that the rung read, from its contacts where it read the tag twice.
    crumbs: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The crumbs of later reads of a tag that differ from its first one, by the id of the value.
    later: dict[int, dict[str, Any]] = field(default_factory=dict)
    #: The tags with a crumb in the text.  A contact that stayed off has one if it keeps the rung off.
    told: set[str] = field(default_factory=set)
    #: Which of its tags the rung stored in only one of the scans, with the same power in both.
    stored: str = ""


@dataclass
class StepCause(LiveRungs):
    """The answer of ``cause()``: how the scan that changed a tag differs from the one before.

    ``rungs`` holds each rung that differs.  A rung that this scan did not run has the values that
    it read in the scan before.  ``steps`` compares each rung with the scan before, in the same
    order.  It is empty when nothing can be compared.
    """

    steps: list[RungStep] = field(default_factory=list)
    #: The value of the tag before the change.
    from_value: Any = None
    #: True when the history goes back to the first scan.
    whole_history: bool = True
    #: Why the two scans cannot be compared, or None.
    not_compared: str | None = None
    #: Each tag that got a value from outside the program, with the value before and after.
    outside: dict[str, tuple[Any, Any]] = field(default_factory=dict)
    #: The forces that were in effect in the scan before and are not in this one.
    force_ended: dict[str, Any] = field(default_factory=dict)
    #: True when the answer holds a rung in a loop.
    looped: bool = False
    #: False when no rung of the program stored the new value.
    stored: bool = True
    #: The scan of the crumb of each tag that drives a tag that the physical harness stored.
    harness: dict[str, dict[str, int | None]] = field(default_factory=dict)
    #: Returns the question about a tag at an earlier scan, for a reader who can type it.
    question: Callable[[str, int], str] | None = None
    #: The value that each new value replaced, by the id of the new one.
    _old: dict[int, LiveValue] = field(default_factory=dict)
    #: The ids of the values of the contacts that passed no power and read the same in both scans.
    _stayed_off: set[int] = field(default_factory=set)

    def to_dict(self) -> dict[str, Any]:
        """Return the answer as data, with the keys of a ``why()`` answer and some more.

        Each rung has ``before``, the same rung in the scan before.  If that scan did not run the
        rung, ``ran`` is False there, and the values are those that the scan ended with.

        Each rung also has ``crumbs``, with a ``kind`` and a ``scan`` for each tag that it read.
        The kind is ``changed`` for a change in this scan, and ``late`` for one in the scan before
        that came after the rung had read the tag.  Otherwise it is ``same``.  The scan is 0 when
        the tag got the value before the oldest scan of the history, and None when no scan can be
        named.  A later read with another crumb has its own.
        """
        data = super().to_dict()
        data["mode"] = "cause"
        data["effect"]["from"] = self.from_value
        for at, (rung, entry) in enumerate(zip(self.rungs, data["rungs"], strict=True)):
            step = self.steps[at] if self.steps else None
            entry["place"] = rung.place
            entry["before"] = step and step.before.to_dict()
            entry["crumbs"] = step.crumbs if step else {}
            later = step.later if step else {}
            pins = [each for pin in entry["pins"].values() for each in pin["contacts"]]
            for contact, item in zip(rung.contacts(), [*entry["contacts"], *pins], strict=True):
                if own := {v.tag_name: later[id(v)] for v in contact.values if id(v) in later}:
                    item["crumbs"] = own
            for value, item in zip(rung.reads, entry["reads"], strict=True):
                if id(value) in later:
                    item["crumb"] = later[id(value)]
        return data | {
            "not_compared": self.not_compared,
            "outside": {name: list(values) for name, values in self.outside.items()},
            "force_ended": self.force_ended,
            "harness": self.harness,
        }

    def _heading(self, shown: Sequence[LiveRung]) -> list[str]:
        name, value = self.asked[0].tag_name, self.asked[0].value
        changed = f"{name} {self._label(name, self.from_value)}->{self._label(name, value)}"
        lines = [f"{changed} at scan {self.scan_id}  [cause]"]
        lines += [f"  {self.not_compared}"] if self.not_compared else []
        lines += ["  a rung in a loop shows its last pass"] if self.looped else []
        lines += self._force_lines()
        for each, forced in self.force_ended.items():
            lines.append(f"  {each} was forced {self._label(each, forced)} in the scan before")
        for each, by in self.harness.items():
            drivers = [driver + self._since(driver, scan, "same") for driver, scan in by.items()]
            lines.append(f"  the physical harness stored {each}, driven by {', '.join(drivers)}")
        if not self.stored and name not in {**self.forced, **self.harness}:
            lines.append("  no rung stored this value, so it came from outside the program")
        if changes := [
            f"{each} {self._label(each, old)}->{self._label(each, new)}"
            for each, (old, new) in self.outside.items()
        ]:
            lines.append(f"  from outside the program: {_few(changes)}")
        return lines + self._marks(shown)

    def _rung(self, rung: LiveRung) -> str:
        was, *notes = self._notes(rung)
        text = super()._rung(rung) + (f"    [{was}]" if was else "")
        return "\n        ".join([text, *notes])

    def _lines(self, rung: LiveRung) -> list[str]:
        return [*self._parts(rung), *filter(None, self._notes(rung))]

    def _value(self, each: LiveValue) -> str:
        text, old = super()._value(each), self._old.get(id(each))
        if old is None:
            return text
        if old.tag_name != each.tag_name:
            return f"{text}, before {old.text}({super()._value(old)})"
        return f"{super()._value(old)}->{text}"

    def _pick(self, group: LiveGroup) -> tuple[list[Any], str]:
        """Return the parts of a long ``Or`` that differ or pass power, and count the others."""
        if not group.any_of:
            return super()._pick(group)

        def stayed_off(part: Any) -> bool:
            contacts = [part] if isinstance(part, LiveContact) else part.contacts()
            values = [id(value) for contact in contacts for value in contact.values]
            return part.on is False and self._stayed_off.issuperset(values)

        shown = [part for part in group.parts if not stayed_off(part)]
        count = len(group.parts) - len(shown)
        rest = f"and {count} more that stayed off" if shown else f"{count} contacts that stayed off"
        return shown, rest if count else ""

    def _keep_off(self, group: LiveGroup) -> Iterator[LiveContact]:
        """Yield the contacts that keep a group off, except where the text shows some and counts them."""
        many = group.any_of and len(group.parts) > _MOST_ITEMS + 2
        for part in many and self._pick(group)[0] or group.parts:
            if part.on is False:
                yield from self._keep_off(part) if isinstance(part, LiveGroup) else (part,)

    def _notes(self, rung: LiveRung) -> list[str]:
        """Return how the power of a rung differs, or an empty text, and then the crumbs."""
        at = next(at for at, each in enumerate(self.rungs) if each is rung)
        if not self.steps:
            return [""]
        step, last = self.steps[at], self.scan_id - 1
        was = "was on" if step.before.powered else "was off"
        if not rung.ran:
            return [f"{was}, with these values"]
        if not step.before.ran:
            was = "was not run"
        elif step.before.powered == rung.powered:
            was = step.stored
        found: dict[str, list[str]] = {}
        for name, crumb in sorted(step.crumbs.items(), key=lambda each: -(each[1]["scan"] or 0)):
            if name in step.told and crumb["kind"] != "changed":
                when = "by a rung" if crumb["scan"] is None else f"in scan {last},"
                late = f"changed {when} after this rung read it"
                head = late if crumb["kind"] == "late" else f"same in scan {last}"
                found.setdefault(head, []).append(name + self._since(name, **crumb))
        return [was, *(f"{head}: {_few(names)}" for head, names in sorted(found.items()))]

    def _since(self, name: str, scan: int | None, kind: str) -> str:
        if scan is None:
            return ""
        if scan == 0:
            return " (since the start)" if self.whole_history else " (since before the history)"
        if self.question is not None:
            return f" ({self.question(name, scan)})"
        return f" (since scan {scan})" if kind == "same" else ""


@dataclass(eq=False)
class _Pair:
    """A rung in both scans, in the same call of its subroutine."""

    #: The rung as the walk of each scan knows it.
    rows: tuple[_Row, _Row]
    #: The passes of each scan that ran it.  The answer shows the last one.
    runs: tuple[list[RungRun], list[RungRun]]
    #: The rung that called the subroutine, if there are several calls.
    place: str
    #: The instructions that lead to the answer, by place.
    places: set[int] = field(default_factory=set)
    #: The rung as each scan read it.
    entries: tuple[LiveRung, LiveRung] = field(init=False)


class _Compare:
    """The walk over the rungs of a scan (0) and of the scan before it (1)."""

    def __init__(
        self,
        program: Program,
        pdg: ProgramGraph,
        scans: Sequence[ScanRecord],
        history: Any,
        timelines: Any,
        start_of: Callable[[str], Any],
        answer: StepCause,
    ) -> None:
        self._pdg, self._scans, self._answer = pdg, scans, answer
        self._history, self._timelines, self._start_of = history, timelines, start_of
        self._walks = [_Walk(program, pdg, scan) for scan in scans]
        self._calls = [_calls(scan.journal) for scan in scans]
        self._pairs: dict[Any, _Pair] = {}

    def run(self, tag: str) -> list[_Pair]:
        """Return the rungs that differ, those that write the tag first."""
        shown: dict[_Pair, None] = {}
        todo: deque[tuple[_Goal, _Pair | None]] = deque([(("tag", tag, 0), None)])
        seen = set()
        while todo:
            goal, reader = todo.popleft()
            if (goal, reader) in seen:
                continue
            seen.add((goal, reader))
            group = []
            for index in sorted({i for walk in self._walks for i in walk._leading_to(*goal)}):
                for pair in self._rung_pairs(index, goal):
                    if self._precedes(pair, goal, reader) and self._shows(pair, goal, not reader):
                        group.append(pair)
            for pair in sorted(group, key=lambda each: _distance(each.entries[0])):
                shown.setdefault(pair)
                todo += [(back, pair) for back in self._leads_back(pair)]
        return list(shown)

    def _rung_pairs(self, index: int, goal: _Goal) -> Iterator[_Pair]:
        """Yield the rows of a rung with an instruction that leads to a goal, for each call."""
        kind = goal[0]
        label = goal[1] if kind == "tag" else "a call" if kind == "call" else "a return"
        for walk in self._walks:
            walk._choose(index, *goal[:2])
        for rows in zip(*(walk._rows[index] for walk in self._walks), strict=True):
            chosen = {
                at: list(dict.fromkeys(rows[0].chosen.get(at, []) + rows[1].chosen.get(at, [])))
                for at in sorted({*rows[0].chosen, *rows[1].chosen})
            }
            leads_to = list(dict.fromkeys(rows[0].leads_to + rows[1].leads_to))
            for row in rows:
                row.chosen, row.leads_to = dict(chosen), list(leads_to)
            if places := {at for at, goals in chosen.items() if label in goals}:
                found = [self._runs(at, row) for at, row in enumerate(rows)]
                calls = dict.fromkeys([*found[0], *found[1]])
                for call in calls:
                    runs = found[0].get(call, []), found[1].get(call, [])
                    place = f"called by {call[-1]}" if len(calls) > 1 else ""
                    pair = self._pairs.setdefault((id(rows[0]), call), _Pair(rows, runs, place))
                    pair.places |= places
                    self._draw(pair)
                    yield pair

    def _runs(self, at: int, row: _Row) -> dict[Any, list[RungRun]]:
        """Return the runs of a rung in a scan, by the call of its subroutine."""
        walk, found = self._walks[at], {}
        for run in walk._runs_of(row.rung):
            if row.alone is None or id(row.alone) in walk._ran_in(run):
                found.setdefault(self._calls[at][id(run)], []).append(run)
        return found

    def _writes(self, at: int, pair: _Pair, goal: _Goal | None = None) -> list[RungWrite]:
        """Return what a rung stored in a scan, in the tag of a goal or in all."""
        return [
            write
            for run in pair.runs[at]
            for write in self._scans[at].journal.writes_for_run(run)
            if (goal is None or goal[:2] == ("tag", write.transition.tag_name))
            and any(instruction_of(write) is each for each in pair.rows[at].instructions)
        ]

    def _end(self, at: int, pair: _Pair, by: Sequence[Any]) -> int:
        """Return the moment of the last read of the instructions *by*, or else of the contacts.

        A branch whose shared contacts pass no power reads none of its own.
        """
        journal, run = self._scans[at].journal, pair.runs[at][-1] if pair.runs[at] else None
        reads = [] if run is None else journal.reads_for_run(run)
        moments = [r.ordinal for r in reads if any(instruction_of(r) is each for each in by)]
        while run is not None and not moments:
            reads = journal.reads_for_run(run)
            moments = [read.ordinal for read in reads if read.instruction is None]
            run = journal.parent_run(run) if run.kind in ("branch", "loop_body") else None
        return max(moments, default=-1)

    def _draw(self, pair: _Pair) -> None:
        """Read the rung in both scans."""
        entries = []
        for walk, row, runs in zip(self._walks, pair.rows, pair.runs, strict=True):
            entry = walk._entry(row, sorted(pair.places), runs[-1] if runs else None)
            call = walk._call_of[id(runs[-1])] if runs else 1
            entries.append(replace(entry, run=call, ran=bool(runs), place=pair.place))
        pair.entries = entries[0], entries[1]

    def _precedes(self, pair: _Pair, goal: _Goal, reader: _Pair | None) -> bool:
        """Return whether a scan ran the rung before the reader, so that the reader saw its work."""
        for at, scan in enumerate(self._scans if reader else ()):
            if reader and pair.runs[at] and reader.runs[at]:
                order = scan.journal._run_order_by_identity
                if order[id(pair.runs[at][0])] <= order[id(reader.runs[at][-1])]:
                    return True
                # A branch writes before the next instruction of the rung that holds it reads.
                end = self._end(at, reader, reader.rows[at].instructions)
                if any(write.ordinal < end for write in self._writes(at, pair, goal)):
                    return True
        return reader is None

    def _shows(self, pair: _Pair, goal: _Goal, asked: bool) -> bool:
        """Return whether a rung did something in one of the scans and differs between them."""
        (now, old), stored = pair.entries, [self._writes(at, pair, goal) for at in (0, 1)]
        changes = [write.transition for writes in stored for write in writes]
        if not any(run.enabled for runs in pair.runs for run in runs) and not any(
            value_changed(change.from_value, change.to_value) for change in changes
        ):
            return False
        return (
            # The rung that stored the new value shows, also when nothing in it differs.
            asked
            and any(self._scans[0].last_writes.get(goal[1]) is each for each in stored[0])
            or bool(stored[0]) != bool(stored[1])
            or (now.ran, now.powered) != (old.ran, old.powered)
            or [each.on for each in now.contacts()] != [each.on for each in old.contacts()]
            or bool(_moved(pair) | self._read_in_loop(pair))
        )

    def _read_in_loop(self, pair: _Pair) -> set[str]:
        """Return the tags that the passes of a loop read with other values than before."""
        read: list[set[Any]] = [set(), set()]
        for at, scan in enumerate(self._scans if pair.rows[0].loop else ()):
            for run in pair.runs[at]:
                reads = [each.occurrence for each in scan.journal.reads_for_run(run)]
                read[at].update((each.name, repr(each.value)) for each in reads)
        return {name for name, _value in read[0] ^ read[1]}

    def _leads_back(self, pair: _Pair) -> list[_Goal]:
        """Return what to look for next: the values that differ, and what skipped the rung."""
        moved, (now, old) = _moved(pair) | self._read_in_loop(pair), pair.entries
        both = zip(self._walks, pair.entries, strict=True)
        goals = dict.fromkeys(goal for walk, each in both for goal in walk._leads_back(each))
        return [g for g in goals if (g[1] in moved if g[0] == "tag" else now.ran != old.ran)]

    # -- One shown rung ------------------------------------------------------------------

    def step(self, pair: _Pair) -> RungStep:
        """Compare a shown rung with the scan before, and note what came from outside."""
        now, old = pair.entries
        step = RungStep(old)
        if now.ran and old.ran and now.powered == old.powered:
            stored = [{w.transition.tag_name for w in self._writes(at, pair)} for at in (0, 1)]
            for where, at in ("this scan", 0), ("the scan before", 1):
                if only := [n for n in now.leads_to if n in stored[at] - stored[1 - at]]:
                    names = _few([self._walks[0]._name(name) for name in only])
                    step.stored = f"stored {names} only in {where}"
        values = [(*each, self._crumb(pair, *each[:3])) for each in _values(pair)]
        for value, _was, _by, matters, _crumb in values:
            if not matters and id(value) not in self._answer._old:
                self._answer._stayed_off.add(id(value))
        off = {id(v) for each in self._answer._keep_off(now.conditions) for v in each.values}
        for value, was, _by, matters, crumb in values:
            name = value.tag_name
            if step.crumbs.setdefault(name, crumb) != crumb:
                step.later[id(value)] = crumb
            constant = getattr(self._pdg.tags.get(name), "readonly", False)
            matters = (matters and not constant or id(value) in off) and not self._derived(name)
            # The rung may have read another tag before, because a pointer moved.
            unsure = name != was.tag_name and crumb["scan"] in (None, self._answer.scan_id - 1)
            known = crumb["scan"] is not None or name in self._scans[1].journal._writes_by_tag
            if known if crumb["kind"] == "late" else matters and not unsure:
                step.told.add(name)
        return step

    def note_harness(self, name: str, value: Any) -> None:
        """Note the tags that drive a value, if the physical harness stored it in this scan."""
        write, answer = self._scans[0].last_writes.get(name), self._answer
        if write is None or value_changed(write.transition.to_value, value):
            return
        if write.rung_id.subroutine == "plant":
            reads = self._scans[0].journal.reads_for_run(write.run)
            read = {r.occurrence.name: r.occurrence.value for r in reads if not r.instruction}
            # The harness keeps its own state in tags whose names start with two underscores.
            drivers = {n: v for n, v in read.items() if not n.startswith("__")}
            answer.harness[name] = {n: self._since(n, drivers[n], answer.scan_id) for n in drivers}

    def _derived(self, name: str) -> bool:
        """Return whether the system computes a tag, such as a clock, instead of storing it."""
        return name in SYSTEM_TAGS_BY_NAME and name not in self._scans[0].journal.entry_tags

    def _crumb(
        self, pair: _Pair, value: LiveValue, was: LiveValue, by: Sequence[Any]
    ) -> dict[str, Any]:
        """Return where to look next for a value that a rung read, and note it if it differs."""
        name, at = value.tag_name, 0 if pair.entries[0].ran else 1
        scan, number = self._scans[at], self._answer.scan_id - at
        entry, history = scan.journal.entry_tags, self._history
        # why() shows the state of a timer as the timer left it.
        own = any(name in _own_state(instr) for instr in by)
        end = math.inf if own else self._end(at, pair, by)
        writes = [
            write.transition
            for write in scan.journal._writes_by_tag.get(name, ())
            if write.ordinal < end and write.rung_id.subroutine not in _ADDED_RUNGS
        ]
        derived = self._derived(name)
        before = value.value if derived else entry[name] if name in entry else self._start_of(name)
        other_tag = name != was.tag_name
        moved = other_tag or value_changed(was.value, value.value)
        if moved:
            self._answer._old[id(value)] = was
        came_in = moved and derived or value_changed(before, value.value)
        if moved and came_in and not writes:
            left = before if other_tag else was.value
            self._answer.outside.setdefault(name, (left, value.value))

        here = derived or came_in or any(value_changed(w.to_value, value.value) for w in writes)
        if here and (moved or at) or moved and not other_tag:
            number -= not here
            change = history._committed_transition_at(name, number)
            if change is None or value_changed(change.to_value, value.value):
                number = None
            kind = "same" if not moved else "changed" if here else "late"
            return {"scan": number, "kind": kind}
        return {"scan": None if here else self._since(name, value.value, number), "kind": "same"}

    def _since(self, name: str, value: Any, scan: int) -> int | None:
        """Return the scan since which a tag has had a value, without reading the scans between.

        Return 0 for a scan that is not in the history, and None if a rung stored another value since.
        """
        history, oldest = self._history, self._history.oldest_scan_id
        change = history._last_committed_transition_before(name, scan)
        since = change.scan_id if change is not None and change.scan_id > oldest else 0
        if change is not None and change.from_value is None:
            # The first write of a slot is no change if it stores the value that the slot had.
            since = since if value_changed(self._start_of(name), value) else 0
        first = max(since, oldest) + 1
        return since if self._timelines.only_wrote(name, value, first, scan - 1) else None


def _calls(journal: Any) -> dict[int, Any]:
    """Return which call of its subroutine each run belongs to, by the id of the run.

    The key is the same in both scans: the rungs that led to the call, the number of the call
    among those that the same rungs made, and the text of the rung that called.
    """
    keys: dict[int, Any] = {}
    numbers: dict[Any, dict[Any, int]] = {}
    for run in journal.runs:
        parents, parent = [], journal.parent_run(run)
        while parent is not None:
            parents.append(parent)
            parent = journal.parent_run(parent)
        path, at = tuple(id(each.rung) for each in parents), run.rung_id
        calls = numbers.setdefault(path, {})
        number = calls.setdefault(journal._call_invocation_by_run.get(id(run)), len(calls))
        callers = [p.rung_id for p in parents if p.rung_id.subroutine != at.subroutine]
        texts = [f"{by.subroutine or ''} r{by.rung_index + 1}".strip() for by in callers[:1]]
        keys[id(run)] = path, number, *texts
    return keys


def _values(pair: _Pair) -> Iterator[tuple[LiveValue, LiveValue, Sequence[Any], bool]]:
    """Yield each value that a rung read with the one in the scan before.

    Then come the instructions that can have read it, none for a contact of the rung, and False
    for a contact that passed no power in both scans.  A rung that this scan did not run has only
    the values of the scan before.
    """
    now, old = pair.entries
    now = now if now.ran else old
    instructions = [pair.rows[0].instructions[at] for at in sorted(pair.places)]
    own = len([*now.conditions.contacts()])
    groups: list[Any] = []
    for at, (contact, was) in enumerate(zip(now.contacts(), old.contacts(), strict=True)):
        passed = contact.on is not False or was.on is not False
        groups.append((contact.values, was.values, () if at < own else instructions, passed))
    boxes = zip(now.instructions, old.instructions, instructions, strict=True)
    groups += [(box.reads, was.reads, (instr,), True) for box, was, instr in boxes]
    for values, before, by, matters in groups:
        named = {each.tag_name: each for each in before}
        for at, value in enumerate(values):
            # A pointer can aim at another tag than before.
            other = before[at] if at < len(before) else value
            yield value, named.get(value.tag_name, other), by, matters


def _moved(pair: _Pair) -> set[str]:
    """Return the tags that a rung read with another value than in the scan before."""
    return {
        name
        for value, was, _by, _matters in _values(pair)
        if was.tag_name != value.tag_name or value_changed(was.value, value.value)
        for name in (value.tag_name, was.tag_name)
    }


def step_cause(
    program: Program,
    pdg: ProgramGraph,
    change: Transition,
    scans: Sequence[ScanRecord | None],
    forces: Sequence[Mapping[str, Any]],
    *,
    history: Any,
    timelines: Any,
    start_of: Callable[[str], Any],
    first_scan: bool,
) -> StepCause | None:
    """Return how the scan of a change differs from the scan before.

    *scans* and *forces* start with those of that scan.  The record of the scan before may be
    missing.  *start_of* returns the value that a tag starts with.  Return None if the scan wrote
    the tag for the first time and stored that value.
    """
    name, now, old = change.tag_name, scans[0], scans[1]
    assert now is not None
    # The history has no value for a tag until something writes it.
    before = start_of(name) if change.from_value is None else change.from_value
    if not value_changed(before, change.to_value):
        return None
    asked, write = [LiveValue(name, name, change.to_value)], now.last_writes.get(name)
    answer = StepCause(change.scan_id, asked, [], from_value=before)
    answer.ran, answer.whole_history = now.ran, history.oldest_scan_id == 0
    answer.stored = not now.ran or bool(write and write.rung_id.subroutine not in _ADDED_RUNGS)
    if first_scan:
        answer.not_compared = "it is the first scan, so there is no scan before to compare with"
    elif old is None:
        answer.not_compared = "the history no longer holds the scan before to compare with"
    elif not (now.ran and old.ran):
        answer.not_compared = (
            "cause() cannot repeat these scans, so it cannot compare them"
            " (it never can for a PLC made from a list of rungs)"
        )
    if answer.not_compared:
        walk = _Walk(program, pdg, now)
        walk.run([name])
        answer.rungs = [each for each in walk.rungs if each.powered and each.ran]
    else:
        assert old is not None
        compare = _Compare(program, pdg, (now, old), history, timelines, start_of, answer)
        for pair in compare.run(name):
            entry, was = pair.entries
            answer.rungs.append(entry if entry.ran else replace(was, ran=False, powered=False))
            answer.steps.append(compare.step(pair))
            answer.looped |= bool(pair.rows[0].loop)
        for tag, (_old, new) in {name: (before, change.to_value), **answer.outside}.items():
            compare.note_harness(tag, new)
    for tag in dict.fromkeys([*answer.tags(), *answer.outside]):
        if tag in forces[0]:
            answer.forced[tag] = forces[0][tag]
        elif tag in forces[1]:
            answer.force_ended[tag] = forces[1][tag]
        if choices := getattr(pdg.tags.get(tag), "choices", None):
            answer.choice_labels[tag] = dict(choices.items())
    return answer
