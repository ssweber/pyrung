"""The answer of ``why()``: whole rungs, with the value that each contact read."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

#: The text of an answer shows at most this many rungs.
_MOST_RUNGS = 15
#: The text of a longer list than this shows the first few and counts the others.
_MOST_ITEMS = 8
#: The text names at most this many reasons for a rung, and as many tags and rungs in each.
_MOST_REASONS = 2
#: What stands before a contact that passes power, passes none, or cannot be told.
_MARKS = {True: "", False: "*", None: "?"}


@dataclass(frozen=True)
class LiveValue:
    """A tag and the value that a rung read in it.

    ``known`` is False when the value depends on a clock that a tag dump lacks.  ``value`` is
    None for that clock.
    """

    tag_name: str
    #: The tag as a rung names it, such as ``Timer1.Acc`` for ``Timer1_Acc``.
    text: str
    value: Any
    known: bool = True


@dataclass(frozen=True)
class LiveContact:
    """A contact, with the values that it read and whether it passes power."""

    #: ``no``, ``nc``, ``rise``, ``fall`` or ``compare``.
    kind: str
    text: str
    #: The tag, or the two sides of a comparison.
    operands: tuple[str, ...]
    operator: str | None
    immediate: bool
    values: tuple[LiveValue, ...]
    #: None when a tag dump does not show it.
    on: bool | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "operands": list(self.operands),
            "operator": self.operator,
            "immediate": self.immediate,
            "tags": [each.tag_name for each in self.values],
            "values": [each.value for each in self.values],
            "known": all(each.known for each in self.values),
            "on": self.on,
        }


@dataclass(frozen=True)
class LiveGroup:
    """Contacts in series, or in parallel for ``any_of``."""

    parts: tuple[LiveContact | LiveGroup, ...]
    any_of: bool = False

    @property
    def on(self) -> bool | None:
        states = {part.on for part in self.parts}
        if self.any_of in states:
            return self.any_of
        return None if None in states else not self.any_of

    def contacts(self, passing: bool = False) -> Iterator[LiveContact]:
        """Yield each contact.  With *passing*, leave out the paths that pass no power."""
        for part in self.parts:
            if passing and part.on is False:
                continue
            if isinstance(part, LiveGroup):
                yield from part.contacts(passing)
            else:
                yield part

    def missing(self) -> int:
        """Return how many contacts have to change before the group passes power."""
        counts = [
            part.missing() if isinstance(part, LiveGroup) else int(part.on is not True)
            for part in self.parts
        ]
        return min(counts) if self.any_of else sum(counts)


@dataclass(frozen=True)
class LiveInstruction:
    """An instruction, with the values of its operands."""

    text: str
    reads: tuple[LiveValue, ...]
    #: The tags that it writes and that lead to the answer, or ``a call`` or ``a return``.
    leads_to: tuple[str, ...]
    #: The tags at which its pointers aim.
    aims: tuple[str, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class LiveRung:
    """A rung, or one branch of it, as a scan solved it."""

    subroutine: str | None
    rung_index: int
    branch_path: tuple[int, ...]
    source_file: str | None
    source_line: int | None
    #: None when a tag dump does not show it.
    powered: bool | None
    #: False when the scan did not reach the rung.  The values are then those after the scan.
    ran: bool
    #: What the rung leads to: the tags that it writes, ``a call`` or ``a return``.
    leads_to: tuple[str, ...]
    writes: tuple[str, ...]
    #: The instructions that lead there.  ``others`` counts the rest.
    instructions: tuple[LiveInstruction, ...]
    others: int
    conditions: LiveGroup
    #: The pins of a box by name, such as reset and clock.
    pins: Mapping[str, LiveGroup]
    #: Which call of the subroutine ran the rung in the scan, from 1.  It is 1 in the main program.
    run: int = field(default=1, compare=False)
    #: What tells the calls of a rung apart in ``cause()``, such as ``called by r2``.
    place: str = field(default="", compare=False)

    @property
    def label(self) -> str:
        """The rung as the text names it, such as ``r1`` or ``Mixer r2 branch 1``."""
        parts = [] if self.subroutine is None else [self.subroutine]
        parts += [f"r{self.rung_index + 1}", *(f"branch {i + 1}" for i in self.branch_path)]
        return " ".join(parts) + (f" ({self.place})" if self.place else "")

    @property
    def reads(self) -> list[LiveValue]:
        """The operands of the instructions."""
        return [each for instruction in self.instructions for each in instruction.reads]

    def contacts(self) -> list[LiveContact]:
        """Return the contacts of the rung and of its pins."""
        return [
            each for group in (self.conditions, *self.pins.values()) for each in group.contacts()
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "subroutine": self.subroutine,
            "rung_index": self.rung_index,
            "branch": list(self.branch_path),
            "source_file": self.source_file,
            "source_line": self.source_line,
            "powered": self.powered,
            "ran": self.ran,
            "run": self.run,
            "leads_to": list(self.leads_to),
            "writes": list(self.writes),
            "instructions": [each.text for each in self.instructions],
            "others": self.others,
            "contacts": [each.to_dict() for each in self.conditions.contacts()],
            "pins": {
                name: {"on": pin.on, "contacts": [each.to_dict() for each in pin.contacts()]}
                for name, pin in self.pins.items()
            },
            "reads": [
                {"tag": each.tag_name, "value": each.value, "known": each.known}
                for each in self.reads
            ],
        }


@dataclass(frozen=True)
class LiveReason:
    """One reason why a rung is in the answer of ``why()``.

    The rung can write an asked tag, or other rungs of the answer led to it.
    """

    #: ``asked`` for an asked tag.  Otherwise it says how the other rungs use this one:
    #: ``contact``, ``pin`` or ``read`` for a tag that this rung can write, ``call`` if this rung
    #: calls their subroutine, or ``return`` if its early return can skip them.
    use: str
    #: The places of the other rungs in the answer.  Empty for an asked tag.
    rungs: tuple[int, ...] = ()
    #: The tag that connects them.  None for a call and an early return.
    tag: str | None = None
    #: The subroutine of a call or an early return.  None for the main program.
    subroutine: str | None = None
    #: The pin that has the contact, such as ``reset``.
    pin: str | None = None
    #: Whether the contact of the other rungs or of their pin passes power.  None when a tag dump
    #: does not show it.
    on: bool | None = None
    #: True for a For, a break or a continue that does not write the tag, make the call or return
    #: early itself.  Another instruction in the same rung of the program does.
    loop: bool = False
    #: True when only a pointer can write the tag, and it does not aim at the tag in this scan.
    aims_elsewhere: bool = False

    @property
    def is_contact(self) -> bool:
        return self.use in ("contact", "pin")

    def to_dict(self) -> dict[str, Any]:
        return {
            "use": self.use,
            "rungs": list(self.rungs),
            "tag": self.tag,
            "subroutine": self.subroutine,
            "pin": self.pin,
            "on": self.on,
            "loop": self.loop,
            "aims_elsewhere": self.aims_elsewhere,
        }


@dataclass(kw_only=True)
class RungCrumbs:
    """The crumbs of a rung.  Each names the scan in which a tag got the value that the rung read."""

    #: The crumb of each tag that the rung read.  If the rung read a tag twice, this is the crumb
    #: of the first read.  Contacts come first.
    crumbs: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The crumbs of later reads of a tag that differ from its first one, by the id of the value.
    later: dict[int, dict[str, Any]] = field(default_factory=dict)

    def add(self, value: LiveValue, crumb: dict[str, Any]) -> None:
        if self.crumbs.setdefault(value.tag_name, crumb) != crumb:
            self.later[id(value)] = crumb

    def add_to(self, entry: dict[str, Any], rung: LiveRung) -> None:
        entry["crumbs"], later = self.crumbs, self.later
        pins = [each for pin in entry["pins"].values() for each in pin["contacts"]]
        for contact, item in zip(rung.contacts(), [*entry["contacts"], *pins], strict=True):
            if own := {v.tag_name: later[id(v)] for v in contact.values if id(v) in later}:
                item["crumbs"] = own
        for value, item in zip(rung.reads, entry["reads"], strict=True):
            if id(value) in later:
                item["crumb"] = later[id(value)]


@dataclass
class LiveRungs:
    """The answer of ``why()``.

    ``rungs`` holds each rung that writes an asked tag, then the rungs that lead to those, the
    nearest first.  The text leaves out the last rungs of a long answer, and counts them.

    ``forced`` holds the forces in effect on the tags of the answer, and ``force_pending`` those
    that no scan has applied yet.  ``changing`` holds each value that a scan from a tag dump
    changes.
    """

    scan_id: int
    asked: list[LiveValue]
    rungs: list[LiveRung]
    choice_labels: dict[str, dict[Any, str]] = field(default_factory=dict)
    forced: dict[str, Any] = field(default_factory=dict)
    force_pending: dict[str, Any] = field(default_factory=dict)
    changing: list[LiveValue] = field(default_factory=list)
    stopped: bool = False
    #: False when no scan can run here.  The rungs then show the values after the scan.
    ran: bool = True
    #: True when the question named the scan.  The heading then names it too.
    names_scan: bool = False
    #: The crumbs of each rung, in the same order.
    crumbs: Sequence[RungCrumbs] = ()
    #: Why each rung is here, in the same order.  Empty in the answer of ``cause()``.
    reasons: Sequence[Sequence[LiveReason]] = ()
    #: The crumbs of the asked tags.
    asked_crumbs: RungCrumbs = field(default_factory=RungCrumbs)
    #: The asked tags that the system computes, such as a clock.  ``cause()`` has no answer for them.
    computed: Sequence[str] = ()
    #: Returns the question about a tag at an earlier scan, for a reader who can type it.  Without
    #: a scan, the question is about the last change.
    question: Callable[[str, int | None], str] | None = None

    def tags(self) -> list[str]:
        """Return each tag of the answer once."""
        names = [each.tag_name for each in self.asked]
        for rung in self.rungs:
            read = [value for contact in rung.contacts() for value in contact.values]
            names += [*rung.writes, *(each.tag_name for each in (*read, *rung.reads))]
        return list(dict.fromkeys(names))

    def to_dict(self) -> dict[str, Any]:
        """Return the answer as data.

        Each branch has its own entry in ``rungs``.  Its ``branch`` tells it from the rung and
        from the other branches.  It is ``[]`` for the rung and ``[0]`` for the first branch.
        The ``contacts`` of a branch start with those of the rung.

        A loop has an entry for its For, for each instruction directly in its body and for each
        rung in its body.  They have the number of the rung around the loop, and each has its
        own ``source_line``.  They stay in the order of the program.

        A rung of a subroutine that ran twice can have two entries, which
        differ in ``run``.

        The ``reasons`` of a rung say why it is in the answer.  :class:`LiveReason` describes
        their keys.  The ``rungs`` of a reason are places in the ``rungs`` of the answer.  They
        hold the place of the rung itself if it reads a tag that it writes.

        Each rung has ``crumbs``, with a ``kind`` and a ``scan`` for each tag that it read.  The
        kind is ``changed`` if the tag got the value in this scan, and otherwise ``same``.  The
        scan is 0 when the tag got the value before the oldest scan of the history, and None when
        no scan can be named.  A later read with another crumb has its own.  Each entry of
        ``effects`` has the ``crumb`` of an asked tag.
        """
        effects = [
            {
                "tag": each.tag_name,
                "scan": self.scan_id,
                "from": None,
                "to": each.value,
                "crumb": self.asked_crumbs.crumbs.get(each.tag_name),
            }
            for each in self.asked
        ]
        rungs = [
            {**each.to_dict(), "label": each.label, "lines": self._lines(each)}
            for each in self.rungs
        ]
        crumbs = self.crumbs or [RungCrumbs()] * len(rungs)
        for found, entry, rung in zip(crumbs, rungs, self.rungs, strict=True):
            found.add_to(entry, rung)
        for reasons, entry in zip(self.reasons, rungs, strict=False):
            entry["reasons"] = [each.to_dict() for each in reasons]
        return {
            "mode": "why",
            "effect": effects[0],
            "effects": effects,
            # The printed lines, for a reader that draws them. Every rung is here.
            "heading": [line.strip() for line in self._heading(self.rungs)],
            "rungs": rungs,
            "forced": self.forced,
            "force_pending": self.force_pending,
            "changing": {each.tag_name: each.value for each in self.changing},
            "stopped": self.stopped,
            "ran": self.ran,
        }

    def __str__(self) -> str:
        shown = self.rungs
        if len(shown) > _MOST_RUNGS:
            shown = shown[: _MOST_RUNGS - 1]
        lines = self._heading(shown)
        for at, each in enumerate(shown):
            lines.append(self._rung(each) + (f"    [{self._reason(at)}]" if self.reasons else ""))
        if rest := self.rungs[len(shown) :]:
            lines.append(
                f"  and {len(rest)} more rungs for {_few([n for each in rest for n in each.leads_to])}:"
                f" {_few([each.label for each in rest])}"
            )
        return "\n".join([*lines, *self._trail(shown)])

    def _reason(self, at: int) -> str:
        """Return why a rung is here, in a few words.

        The asked tags come first, then a use that passes no power, then one that cannot be
        told.  A rung that writes an asked tag names no other use of that tag, and no rung names
        itself.
        """
        asked = {each.tag for each in self.reasons[at] if each.use == "asked"}
        # Each use with the place of its rung, or with None for an asked tag.
        pairs = [(each, by) for each in self.reasons[at] for by in each.rungs or (None,)]

        def rank(pair: tuple[LiveReason, int | None]) -> int:
            each, by = pair
            if by is None:
                return 0
            blocks = each.on is False if each.is_contact else not self.rungs[by].ran
            return 1 if blocks else 2 if each.is_contact and each.on is None else 3

        # The rungs that a reason names, by its verb and by what stands behind the verb.
        named: dict[tuple[str, str], list[str]] = {}
        seen = set()
        for each, by in sorted(pairs, key=rank):
            if by is not None and (by == at or each.tag in asked):
                continue
            where = [] if by is None else [self._other(by, at)]
            verb, what = "can write" if each.aims_elsewhere else "writes", each.tag or ""
            if each.tag is None:
                call = each.use == "call"
                verb, what = ("calls", each.subroutine or "") if call else ("can skip", where[0])
            if each.loop or each.tag is None or by is None:
                named.setdefault((f"in the rung that {verb}" if each.loop else verb, what), [])
            elif (what, *where) not in seen:
                # One rung can use a tag twice.  The use that comes first says the most.
                seen.add((what, *where))
                if not each.aims_elsewhere:
                    verb, what = "for", self._used(each, self.rungs[by])
                named.setdefault((verb, what), []).extend(where)
        # What the same rungs use shares one entry.
        shared: dict[tuple[str, tuple[str, ...]], list[str]] = {}
        for (verb, what), where in named.items():
            shared.setdefault((verb, tuple(dict.fromkeys(where))), []).append(what)
        parts = []
        for (verb, where), whats in shared.items():
            text = f"{verb} {_few(whats, _MOST_REASONS)}"
            joint = "in" if verb == "for" else "for"
            parts.append(f"{text} {joint} {_few(where, _MOST_REASONS)}" if where else text)
        more = len(parts) - _MOST_REASONS
        return "; ".join(parts if more <= 0 else [*parts[:_MOST_REASONS], f"and {more} more"])

    def _other(self, by: int, at: int) -> str:
        """Return the name of a rung in the reason of the rung at *at*, whose label can be the same."""
        rung, own = self.rungs[by], self.rungs[at]
        if rung.label != own.label:
            return rung.label
        return "another call" if rung.run != own.run and rung.ran and own.ran else "this rung"

    @staticmethod
    def _used(reason: LiveReason, rung: LiveRung) -> str:
        """Return the contact or the operand of a rung that a reason is about."""
        if not reason.is_contact:
            return next(each.text for each in rung.reads if each.tag_name == reason.tag)
        contacts = rung.conditions.contacts(passing=rung.powered is True)
        if reason.pin is not None:
            contacts = rung.pins[reason.pin].contacts()
        contact, name = next(
            (contact, value.text)
            for contact in contacts
            if contact.on is reason.on
            for value in contact.values
            if value.tag_name == reason.tag
        )
        # A contact on an element that a pointer picks does not name the element.
        return _MARKS[contact.on] + (
            contact.text if re.search(_place(name), contact.text) else name
        )

    def _trail(self, shown: Sequence[LiveRung]) -> list[str]:
        """Return the line that names the scans to ask ``cause()`` about.

        The asked tags come first, also one whose scan is unknown.  Then comes what gives a rung
        its power and what keeps it off, the last change first.
        """
        asked = {name: crumb["scan"] for name, crumb in self.asked_crumbs.crumbs.items()}
        first = [n for n, scan in asked.items() if scan != 0 and n not in self.computed]
        scans: dict[str, Any] = {}
        for rung, found in zip(shown, self.crumbs, strict=False):
            on = rung.powered is True
            contacts = [c for c in rung.conditions.contacts(passing=on) if on or c.on is not True]
            contacts += [each for pin in rung.pins.values() for each in pin.contacts()]
            values = [value for contact in contacts for value in contact.values]
            # The count of a timer that runs changes in every scan.
            values += [v for v in rung.reads if on and v.tag_name not in rung.writes]
            for value in values if rung.ran else ():
                name = value.tag_name
                scan = found.later.get(id(value), found.crumbs[name])["scan"] or 0
                scans[name] = max(scans.get(name, 0), scan)
        rest = [name for name in scans if scans[name] and name not in asked]
        rest.sort(key=lambda name: -scans[name])
        scans |= asked
        names = [name + self._since(name, scans[name]) for name in [*first, *rest]]
        return [f"  to trace back: {_few(names, max(len(first), _MOST_ITEMS))}"] if names else []

    def _since(self, name: str, scan: int | None) -> str:
        if self.question:
            return f" ({self.question(name, scan)})"
        return f" (cause({name}))" if scan is None else f" (since scan {scan})"

    def _heading(self, shown: Sequence[LiveRung]) -> list[str]:
        """Return the lines above the rungs, with the marks that *shown* need."""
        lines = [f"{each.tag_name} = {self._value(each)}" for each in self.asked]
        lines[0] += f" at scan {self.scan_id}" if self.names_scan else ""
        lines[0] += "  [why]" + ("  (the PLC is in STOP)" if self.stopped else "")
        if not self.ran:
            lines.append(
                "  why() cannot repeat this scan, so it reads the rungs with the values after it"
                if self.names_scan
                else "  why() cannot repeat a scan here, so it reads the rungs with the present values"
            )
        lines += self._force_lines()
        if self.changing:
            stores = [f"{each.tag_name} = {self._value(each)}" for each in self.changing]
            lines.append(f"  these values do not last: one scan from them stores {_few(stores)}")
        lines += self._marks(shown)
        return lines if shown else [*lines, "  no rung writes it"]

    def _force_lines(self) -> list[str]:
        lines, written = [], {name for rung in self.rungs for name in rung.writes}
        for name, value in self.forced.items():
            discards = ": the scan discards every rung write to it" if name in written else ""
            lines.append(f"  {name} is forced {self._label(name, value)}{discards}")
        for name, value in self.force_pending.items():
            lines.append(f"  {name} is forced {self._label(name, value)} from the next scan")
        return lines

    def _marks(self, shown: Sequence[LiveRung]) -> list[str]:
        """Return the line that explains the marks which *shown* need."""
        states = {each.on for rung in shown for each in rung.contacts()}
        # A reason can name a rung that a long answer leaves out.
        reasons = [each for found in self.reasons[: len(shown)] for each in found]
        states |= {each.on for each in reasons if each.is_contact}
        marks = ["* = passes no power"] * (False in states) + ["? = cannot tell"] * (None in states)
        return [f"  ({', '.join(marks)})"] if marks else []

    def _label(self, name: str, value: Any) -> str:
        return self.choice_labels.get(name, {}).get(value, repr(value))

    def _value(self, each: LiveValue) -> str:
        if each.known:
            return self._label(each.tag_name, each.value)
        if each.value is None:
            return "not in the dump"
        return f"{self._label(each.tag_name, each.value)}, depends on a value not in the dump"

    def _rung(self, rung: LiveRung) -> str:
        state = {True: "on ", False: "off", None: "?  "}[rung.powered]
        boxes, *parts = self._parts(rung)
        return f"  {state if rung.ran else 'not run'} {rung.label}: {boxes} -- {'; '.join(parts)}"

    def _lines(self, rung: LiveRung) -> list[str]:
        """Return the lines of a rung for a reader that draws them."""
        return self._parts(rung)

    def _parts(self, rung: LiveRung) -> list[str]:
        """Return the instructions, the contacts, each pin and the other operands as text."""
        shown = list(rung.instructions)
        if len(shown) > _MOST_ITEMS:
            # Those behind a contact that passes no power come first, and then the nearest ones.
            off = {
                value.tag_name
                for each in self.rungs
                for contact in each.contacts()
                if contact.on is False
                for value in contact.values
            }
            shown.sort(
                key=lambda each: (
                    off.isdisjoint(each.leads_to),
                    rung.leads_to.index(each.leads_to[0]),
                )
            )
            shown = shown[:_MOST_ITEMS]
        boxes = [self._with_values(each.text, each.reads) for each in shown]
        text, rest = ", ".join(box for box, _rest in boxes), [v for _box, vs in boxes for v in vs]
        others = rung.others + len(rung.instructions) - len(shown)
        parts = [
            text + (f" and {others} more" if others else ""),
            self._group(rung.conditions) or "no condition",
        ]
        parts += [f"{name}: {self._group(pin)}" for name, pin in rung.pins.items()]
        return [*parts, f"reads {_few(rest)}"] if rest else parts

    def _group(self, group: LiveGroup) -> str:
        parts, rest = list(group.parts), ""
        if len(parts) > _MOST_ITEMS + 2:
            parts, rest = self._pick(group)
        shown = [
            self._contact(each)
            if isinstance(each, LiveContact)
            else f"{'Or' if each.any_of else 'And'}({self._group(each)})"
            for each in parts
        ]
        return ", ".join([*shown, rest] if rest else shown)

    def _pick(self, group: LiveGroup) -> tuple[list[Any], str]:
        """Return the parts of a long group that the text shows, and the text for the others."""
        # The contacts that decide a long row come first.
        parts = sorted(group.parts, key=lambda part: part.on is not group.any_of)
        return parts[:_MOST_ITEMS], f"and {len(parts) - _MOST_ITEMS} more"

    def _contact(self, contact: LiveContact) -> str:
        text, rest = self._with_values(contact.text, contact.values)
        return _MARKS[contact.on] + text + (f" with {', '.join(rest)}" if rest else "")

    def _with_values(self, text: str, values: Sequence[LiveValue]) -> tuple[str, list[str]]:
        """Add each value to *text* behind its tag, and return those of tags that it lacks."""
        left = {each.text: f"{each.text}({self._value(each)})" for each in values}
        # One pass, because a choice label in a value can be the name of another tag.
        if left:
            text = re.sub(_place(*left), lambda match: left.pop(match[0], match[0]), text)
        return text, list(left.values())


def _place(*names: str) -> str:
    """Return the pattern of a whole name in the text of a contact or an instruction."""
    every = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    return rf"(?<![\w.\]])(?:{every})(?![\w.\[(])"


def _few(names: Sequence[str], most: int = _MOST_ITEMS) -> str:
    names = list(dict.fromkeys(names))
    more = len(names) - most
    return ", ".join(names if more <= 0 else [*names[:most], f"and {more} more"])
