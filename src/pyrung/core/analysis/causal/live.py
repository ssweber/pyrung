"""The answer of ``why()``: the rungs that write a tag, with the values that they read."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any


@dataclass(frozen=True)
class LiveValue:
    """A tag that a rung read, with the value at that point of the scan.

    ``known`` is False when a clock that the dump lacks can change the value.  ``value`` is
    None for the clock itself.
    """

    tag_name: str
    #: The tag as the rung writes it, such as ``Timer1.Acc`` for ``Timer1_Acc``.
    text: str
    value: Any
    known: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {"tag": self.tag_name, "value": self.value, "known": self.known}


@dataclass(frozen=True)
class LiveContact:
    """A contact.  ``on`` says whether it passes power, or is None when a dump cannot say."""

    kind: str
    text: str
    operands: tuple[str, ...]
    values: tuple[LiveValue, ...]
    on: bool | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "text": self.text,
            "operands": list(self.operands),
            "tags": [each.tag_name for each in self.values],
            "values": [each.value for each in self.values],
            "known": all(each.known for each in self.values),
            "on": self.on,
        }


@dataclass(frozen=True)
class LiveGroup:
    """Contacts in series (``and``) or in parallel (``or``)."""

    kind: str
    parts: tuple[LiveContact | LiveGroup, ...]

    @property
    def on(self) -> bool | None:
        states = {part.on for part in self.parts}
        ends = self.kind == "or"
        return ends if ends in states else None if None in states else not ends

    def contacts(self, passing: bool = False) -> Iterator[LiveContact]:
        """Yield the contacts, or with *passing* only those that may pass power on."""
        for part in self.parts:
            if passing and part.on is False:
                continue
            if isinstance(part, LiveGroup):
                yield from part.contacts(passing)
            else:
                yield part

    def missing(self) -> int:
        """Return how many contacts have to change to pass power."""
        counts = [
            part.missing() if isinstance(part, LiveGroup) else int(part.on is not True)
            for part in self.parts
        ]
        return min(counts) if self.kind == "or" else sum(counts)


@dataclass(frozen=True)
class LiveRung:
    """One rung or branch as a scan solved it."""

    subroutine: str | None
    rung_index: int
    branch_path: tuple[int, ...]
    source_file: str | None
    source_line: int | None
    #: Whether the rung had power.  None when the dump cannot say.
    powered: bool | None
    #: False when the scan did not reach the rung.  The values are then those after the scan.
    ran: bool
    #: The tag that led to this rung, or the subroutine that it calls.
    leads_to: str
    writes: tuple[str, ...]
    instructions: tuple[str, ...]
    #: How many other instructions the rung has.
    others: int
    conditions: LiveGroup
    #: The pins of a box, such as reset and clock.
    pins: Mapping[str, LiveGroup]
    #: The tags that the instructions read for the value.
    reads: tuple[LiveValue, ...]

    @property
    def label(self) -> str:
        name = f"r{self.rung_index + 1}" + "".join(f" branch {i + 1}" for i in self.branch_path)
        return name if self.subroutine is None else f"{self.subroutine} {name}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "subroutine": self.subroutine,
            "rung_index": self.rung_index,
            "branch": list(self.branch_path),
            "source_file": self.source_file,
            "source_line": self.source_line,
            "powered": self.powered,
            "ran": self.ran,
            "leads_to": self.leads_to,
            "writes": list(self.writes),
            "instructions": list(self.instructions),
            "contacts": [each.to_dict() for each in self.conditions.contacts()],
            "pins": {k: [c.to_dict() for c in v.contacts()] for k, v in self.pins.items()},
            "reads": [each.to_dict() for each in self.reads],
        }


@dataclass
class WhyAnswer:
    asked: list[LiveValue]
    rungs: list[LiveRung]
    choices: dict[str, dict[Any, str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        head = [f"{each.tag_name} = {self._value(each)}" for each in self.asked]
        head[0] += "  [why]   (* passes no power)"
        lines = [self._line(rung) for rung in self.rungs]
        if len(lines) > LONGEST:
            rest = self.rungs[LONGEST - 1 :]
            lines[LONGEST - 1 :] = [
                f"  and {len(rest)} more rungs for {few([each.leads_to for each in rest], 8)}"
                f": {few([each.label for each in rest], 8)}"
            ]
        return "\n".join([*head, *(f"  {note}" for note in self.notes), *lines])

    def _value(self, each: LiveValue) -> str:
        if each.value is None and not each.known:
            return "not in the dump"
        shown = self.choices.get(each.tag_name, {}).get(each.value, repr(each.value))
        return shown if each.known else f"{shown}, may differ"

    def _line(self, rung: LiveRung) -> str:
        state = {True: "on ", False: "off", None: "?  "}[rung.powered]
        if not rung.ran:
            state = "not run,"
        others = f" +{rung.others} more" if rung.others else ""
        text = few(rung.instructions, 3)
        parts = [self._group(rung.conditions, top=True) or "always"]
        parts += [f"{name}: {self._group(pin, top=True)}" for name, pin in rung.pins.items()]
        text, rest = self._with_values(text, rung.reads)
        parts += [f"reads {few(rest, 8)}"] if rest else []
        return f"  {state} {rung.label}: {text}{others} -- {'; '.join(parts)}"

    def _group(self, group: LiveGroup, top: bool = False) -> str:
        parts = list(group.parts)
        if len(parts) > MOST:
            # The contacts that differ from the others come first.
            parts.sort(key=lambda part: part.on is not (group.kind == "or"))
        shown = [
            self._group(each) if isinstance(each, LiveGroup) else self._contact(each)
            for each in parts[:MOST]
        ]
        if parts[MOST:]:
            star = {True: "", False: "*", None: "?"}
            marks = {star[each.on] for each in parts[MOST:]}
            shown.append(f"{marks.pop() if len(marks) == 1 else ''}{len(parts) - MOST} more")
        text = ", ".join(shown)
        return text if top else f"{group.kind.capitalize()}({text})"

    def _contact(self, contact: LiveContact) -> str:
        text, rest = self._with_values(contact.text, contact.values)
        mark = {True: "", False: "*", None: "?"}[contact.on]
        return f"{mark}{text}" + (f" with {', '.join(rest)}" if rest else "")

    def _with_values(self, text: str, values: Sequence[LiveValue]) -> tuple[str, list[str]]:
        """Return *text* with each value behind its tag, and the values of tags not in it."""
        rest = []
        for each in values:
            found = f"{each.text}({self._value(each)})"
            text, count = re.subn(
                rf"(?<![\w.\]]){re.escape(each.text)}(?![\w.\[(])", lambda _: found, text, count=1
            )
            if not count:
                rest.append(found)
        return text, rest


LONGEST = 15
MOST = 8


def few(names: Sequence[str], most: int) -> str:
    names = list(dict.fromkeys(names))
    more = len(names) - most
    return ", ".join(names if more <= 0 else [*names[:most], f"and {more} more"])


__all__ = ["LiveContact", "LiveGroup", "LiveRung", "LiveValue", "WhyAnswer", "replace"]
