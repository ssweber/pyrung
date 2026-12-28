"""Decide whether a rung reaches a target, and hold the forces and links that wait for one.

A client can force a CLICK address that no rung of the program uses yet, or link one on
the bench.  The force or link does nothing until a reload brings a rung that uses the
address.  :func:`locate` is the one place that decides whether a rung reaches a target.
:class:`WaitingTable` holds every force and link that waits.  The session replaces the
whole table on each change, so a frame that holds a table sees one state of it.
"""

from __future__ import annotations

import weakref
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from pyclickplc.addresses import format_address_display, parse_address

from pyrung.core.harness import NC_TRIGGER
from pyrung.dap.errors import DAPAdapterError

#: The banks whose words mirror the X and Y bits.  A force goes to the bits.
_WORD_IMAGE_BANKS = frozenset({"XD", "YD"})
#: The banks of the CPU's own points.  pyrung serves only the ones that it models.
_SYSTEM_BANKS = frozenset({"SC", "SD"})

Value = bool | int | float | str


@dataclass(frozen=True)
class ProgramView:
    """A runner and the provider that serves its CLICK addresses.

    A reload passes the runner and provider that it built.  The adapter does not hold
    them until the reload commits.
    """

    runner: Any
    provider: Any
    #: Whether the program has a TagMap.  Without one, an address names nothing.
    mapped: bool
    #: The program's TagMap, or None.  It gives the tags that no rung uses.
    tag_map: Any = None

    def tag_named(self, name: str | None) -> Any:
        """Return the tag called *name*, from the program or else its TagMap, or None.

        A link checks the type of an end that no rung uses yet with this.
        """
        if name is None:
            return None
        tag = self.runner._tag_known_or_reached(name)
        if tag is not None or self.tag_map is None:
            return tag
        for entry in self.tag_map.tags():
            if entry.logical.name == name:
                return entry.logical
        return None

    def address_of(self, name: str | None) -> str | None:
        """Return the CLICK address that serves *name*, or None."""
        if name is None or not self.mapped or self.provider is None:
            return None
        return self.provider.address_of(name)

    def name_at(self, address: str) -> str | None:
        """Return the tag name that the program serves at *address*, or None."""
        if not self.mapped or self.provider is None:
            return None
        try:
            return self.provider.tag_name(address)
        except (KeyError, TypeError, ValueError):
            # A bank slot whose factory refuses the address names no tag.
            return None

    def declared_tag(self, name: str) -> Any:
        """Return the tag or slot *name* that the program uses or gives an address, or None."""
        tag = self.runner._tag_known_or_reached(name)
        if tag is not None or not self.mapped or self.provider is None:
            return tag
        return self.provider.declared_tag(name)


def view_locked(adapter: Any) -> ProgramView:
    """Return the session's runner and provider."""
    return ProgramView(
        adapter._require_runner_locked(),
        adapter._click_provider,
        adapter._has_tag_map,
        adapter._tag_map,
    )


@dataclass(frozen=True)
class Located:
    """Where a force target lands: its address, its tag, and whether a rung reaches it."""

    #: The address, or the tag name when the program gives the tag no address.
    key: str
    #: The tag name, or None for an address that names no tag.
    name: str | None
    address: str | None
    reached: bool


# A program's declared links do not change, so each runner's link ends are found once.
_link_ends: weakref.WeakKeyDictionary[Any, frozenset[str]] = weakref.WeakKeyDictionary()


def _declared_link_ends(runner: Any) -> frozenset[str]:
    """Return the enable and feedback of each link that *runner*'s program declares.

    The harness drives a declared feedback even if no rung reads it, so a force on it
    acts at once.  Finding the links registers their tags on *runner*, as installing
    the harness does.  A link that the harness cannot run raises ``ValueError``.
    """
    ends = _link_ends.get(runner)
    if ends is None:
        from pyrung.core.harness import Harness

        scratch = Harness(runner)
        scratch._discover_couplings()
        ends = frozenset(name for c in scratch.declared() for name in (c.en_name, c.fb_name))
        _link_ends[runner] = ends
    return ends


def is_reached(runner: Any, name: str) -> bool:
    """Return True if a force on *name* acts on *runner*.

    A system point counts, and so does an end of a link that the program declares.  A
    rung reaches a tag by naming it, or a slot through a range or a pointer.  A slot
    that its block's factory refuses is not reached.  A program with a link that the
    harness cannot run refuses the force with the code ``bad link``.
    """
    if runner._system_runtime.is_system_point(name):
        return True
    if runner._tags_rungs_reach.holds(name):
        return True
    try:
        return name in _declared_link_ends(runner)
    except ValueError as exc:
        raise DAPAdapterError(
            f"The program declares a link that pyrung cannot run. {exc}",
            code="bad link",
            targets=[name],
        ) from exc


def waits(runner: Any, name: str | None) -> bool:
    """Return True if a force on *name* goes to the waiting table and not to *runner*.

    The debugger's ``force``, a mode change's forces, ``unforce`` and a reload all decide
    through this.  A force waits only when no rung reaches its tag and *runner* holds no
    force on the tag.  So a name is never forced on the PLC and waiting at once.
    """
    if name is None:
        return True
    return name not in runner.forces and not is_reached(runner, name)


def knows(view: ProgramView, name: str) -> bool:
    """Return True if the program that *view* shows has a tag or an address named *name*."""
    return _names_a_tag(view.runner, name) or view.address_of(name) is not None


def _names_a_tag(runner: Any, name: str) -> bool:
    return (
        runner._system_runtime.is_system_point(name)
        or runner._tags_rungs_reach.holds(name)
        or name in runner._known_tags_by_name
    )


def known_name(view: ProgramView, typed: str) -> str | None:
    """Return the tag that *typed*, a tag name or a CLICK address, names, or None.

    Every command that reads a tag or asks about one looks it up here.  The lookup knows the
    tags that rungs use, and a slot that a rung reaches through a range or a pointer.  It
    also knows every tag, slot and nickname that the program gives an address.
    """
    at_address = view.name_at(typed)
    for name in (typed, at_address):
        if name is not None and _names_a_tag(view.runner, name):
            return name
    if at_address is not None and view.tag_named(typed) is None:
        return at_address
    return typed if view.declared_tag(typed) is not None else None


def default_of(view: ProgramView, name: str) -> Any:
    """Return what *name*, from :func:`known_name`, holds until a scan or a client stores it."""
    tag = view.declared_tag(name)
    return None if tag is None else tag.default


def name_in_program(view: ProgramView, typed: str) -> str | None:
    """Return the tag or address that *typed* names, or None for a typo.

    This adds two kinds of name to :func:`known_name`.  The program shows that they exist,
    but not what they hold: a field of a structure, and any CLICK address if the program has
    a TagMap.
    """
    name = known_name(view, typed)
    if name is not None:
        return name
    if view.mapped and (address := display_address(typed)) is not None:
        return address
    try:
        view.runner._refuse_unknown_names((typed,))
    except KeyError:
        return None
    return typed


def asked_name(view: ProgramView, typed: str) -> str:
    """Return the tag that a question or a monitor on *typed* is about, or refuse a typo.

    "No rung writes it" is a true answer about a tag that no rung uses.
    """
    name = name_in_program(view, typed)
    if name is None:
        raise unknown(typed)
    return name


def live_value(view: ProgramView, typed: str, missing: Any) -> Any:
    """Return the value that the next scan reads for *typed*, or *missing* for an unknown name."""
    value = view.runner.live_value(typed, missing)
    if value is missing and (name := known_name(view, typed)) is not None:
        value = view.runner.live_value(name, default_of(view, name))
    return value


def unknown(typed: str, message: str | None = None) -> DAPAdapterError:
    """Return the refusal of a target that names no tag and no address."""
    return DAPAdapterError(message or f"Unknown tag '{typed}'.", code="unknown", targets=[typed])


def locate(view: ProgramView, typed: str) -> Located:
    """Return where *typed*, a tag name or a CLICK address, lands in the program.

    A tag name wins over an address, because codegen names an operand with no nickname
    ``X003``.  A nickname that the TagMap or a bank slot gives an address lands on that
    address.  A CLICK address that names no tag lands on the address.  The function
    refuses an XD or YD word, a typo, and any address in a program with no TagMap.
    """
    runner = view.runner
    if _names_a_tag(runner, typed):
        address = view.address_of(typed)
        return Located(address or typed, typed, address, is_reached(runner, typed))
    try:
        bank, index = parse_address(typed)
    except ValueError:
        address = view.address_of(typed)
        if address is None:
            raise unknown(typed) from None
        return Located(address, typed, address, is_reached(runner, typed))
    display = format_address_display(bank, index)
    if bank in _WORD_IMAGE_BANKS:
        raise DAPAdapterError(
            f"{display} packs {bank[0]} bits into one word. "
            f"Force or patch the {bank[0]} bit addresses instead.",
            code="word image",
            targets=[typed],
        )
    if not view.mapped:
        raise unknown(
            typed,
            f"Unknown tag '{typed}' (address {display} is not mapped to a tag; "
            "the project has no TagMap)",
        )
    name = view.name_at(display)
    if name is None and bank in _SYSTEM_BANKS:
        # No reload can bring a rung to a system point that pyrung does not model.
        raise unknown(typed, f"Unknown tag '{typed}' (address {display} is not mapped to a tag)")
    return Located(display, name, display, name is not None and is_reached(runner, name))


def held_value(view: ProgramView, located: Located, value: Value) -> Value:
    """Return what a waiting force on *located* holds of *value*.

    The value is checked against the tag's type, or the address's bank when the address
    names no tag.  A value that no store of that type takes raises ``ValueError``.
    """
    from pyrung.core.input_overrides import _value_a_type_holds
    from pyrung.core.storage import store_char

    tag_type = None
    runner = view.runner
    if located.name is not None:
        tag = runner._known_tags_by_name.get(located.name)
        tag_type = tag.type if tag is not None else runner._tags_rungs_reach.type_of(located.name)
    if tag_type is None and located.address is not None:
        from pyclickplc.banks import BANKS

        from pyrung.click import CLICK_TO_IEC

        bank, _index = parse_address(located.address)
        tag_type = CLICK_TO_IEC.get(BANKS[bank].data_type)
    if tag_type is None:
        return store_char(value)
    return _value_a_type_holds(tag_type, value, f"force() of {located.key}")


@dataclass(frozen=True)
class WaitingForce:
    """A force on an address that no rung reaches yet."""

    #: The address, or the tag name when the program gives the tag no address.
    key: str
    #: The tag that the program names at the address, or None.
    name: str | None
    address: str | None
    value: Value

    def body(self) -> dict[str, Any]:
        """Return the force as a client reads it: ``{address, tag, value}``."""
        from pyrung.dap.handlers.force_patch import json_safe_forces

        return {
            "address": self.address,
            "tag": self.name,
            "value": json_safe_forces({self.key: self.value})[self.key],
        }


#: The values of :attr:`WaitingLink.end`, by which ends no rung reaches.
_ENDS = {(True, False): "feedback", (False, True): "enable", (True, True): "both"}


def unreached_end(feedback: Located, enable: Located | None) -> str | None:
    """Return the end of a link that no rung reaches: feedback, enable or both.

    Return None when a rung reaches every end.  A cut has no enable.
    """
    return _ENDS.get((not feedback.reached, enable is not None and not enable.reached))


@dataclass(frozen=True)
class WaitingLink:
    """A bench link or cut with an end that no rung reaches yet.

    The ends are kept as typed targets, so each reload locates them again in its own
    program.  A target is a CLICK address, or a tag name when the tag has no address.
    """

    #: The feedback's address, or its tag name when it has no address.
    key: str
    #: The tag that the program names at the feedback, or None.
    name: str | None
    address: str | None
    #: The enable as a ``link=`` value (``Tag``, ``Tag:trigger`` or ``~Tag``), or None
    #: for a cut.
    enable: str | None
    #: The link's ``key=value`` words, with a bare flag as True.
    keys: tuple[tuple[str, str | bool], ...]
    #: The end that no rung reaches: ``feedback``, ``enable`` or ``both``.
    end: str
    enabled: bool = True

    @property
    def cut(self) -> bool:
        return self.enable is None

    @property
    def feedback(self) -> str:
        """Return the feedback as a client names it: its tag, or its address."""
        return self.name or self.key

    def command(self) -> str:
        """Return the console command that makes this entry again."""
        from pyrung.dap.console import quote_name

        if self.enable is None:
            return f"unlink {quote_name(self.key)}"
        prefix, en, trigger = split_enable(self.enable)
        words = [f"{key}={value}" if value is not True else key for key, value in self.keys]
        return " ".join(
            ["link", quote_name(self.key), f"{prefix}{quote_name(en)}{trigger}", *words]
        )

    def body(self) -> dict[str, Any]:
        """Return the link as a frame lists it: ``{feedback, address, end}``."""
        return {"feedback": self.feedback, "address": self.address, "end": self.end}


def split_enable(enable: str) -> tuple[str, str, str]:
    """Split a ``link=`` value into its ``~``, its tag and its ``:trigger``."""
    if enable.startswith(NC_TRIGGER):
        return NC_TRIGGER, enable[len(NC_TRIGGER) :], ""
    name, colon, trigger = enable.partition(":")
    return "", name, f"{colon}{trigger}"


def display_address(typed: str) -> str | None:
    """Return *typed* as CLICK writes the address (``X001``), or None if it is no address."""
    try:
        return format_address_display(*parse_address(typed))
    except ValueError:
        return None


class WaitingTable:
    """Every force and bench link that waits for a rung.

    Forces are keyed by address, and links by their feedback's address.  A table never
    changes.  Each change returns a new table, or this one when nothing changes, so a
    state frame goes out only after a real change.
    """

    __slots__ = ("forces", "links")

    def __init__(
        self,
        forces: Mapping[str, WaitingForce] | None = None,
        links: Mapping[str, WaitingLink] | None = None,
    ) -> None:
        self.forces: Mapping[str, WaitingForce] = MappingProxyType(dict(forces or {}))
        self.links: Mapping[str, WaitingLink] = MappingProxyType(dict(links or {}))

    def with_force(self, entry: WaitingForce) -> WaitingTable:
        if self.forces.get(entry.key) == entry:
            return self
        return WaitingTable({**self.forces, entry.key: entry}, self.links)

    def without(self, key: str) -> WaitingTable:
        if key not in self.forces:
            return self
        return WaitingTable({k: v for k, v in self.forces.items() if k != key}, self.links)

    def without_forces(self) -> WaitingTable:
        return self if not self.forces else WaitingTable(None, self.links)

    def with_link(self, entry: WaitingLink) -> WaitingTable:
        if self.links.get(entry.key) == entry:
            return self
        return WaitingTable(self.forces, {**self.links, entry.key: entry})

    def without_link(self, key: str) -> WaitingTable:
        if key not in self.links:
            return self
        return WaitingTable(self.forces, {k: v for k, v in self.links.items() if k != key})

    def with_links(self, links: Mapping[str, WaitingLink]) -> WaitingTable:
        """Return this table with *links* in place of its links."""
        if dict(self.links) == dict(links):
            return self
        return WaitingTable(self.forces, links)

    def find(self, typed: str) -> WaitingForce | None:
        """Return the force that *typed* names by its key, its address or its tag name."""
        return _find(self.forces, typed)

    def find_link(self, typed: str) -> WaitingLink | None:
        """Return the link that *typed* names by its feedback's key, address or tag name."""
        return _find(self.links, typed)

    def forces_body(self) -> list[dict[str, Any]]:
        """Return each waiting force as ``{address, tag, value}``, in the order they came."""
        return [entry.body() for entry in self.forces.values()]

    def links_body(self) -> list[dict[str, Any]]:
        """Return each waiting link as ``{feedback, address, end}``, in the order they came."""
        return [entry.body() for entry in self.links.values()]

    def body(self) -> dict[str, list[dict[str, Any]]]:
        """Return the frame's ``waiting`` object: ``{forces, links}``."""
        return {"forces": self.forces_body(), "links": self.links_body()}


def _find(entries: Mapping[str, Any], typed: str) -> Any | None:
    """Return the entry of *entries* that *typed* names by its key, address or tag name."""
    entry = entries.get(typed)
    if entry is not None:
        return entry
    display = display_address(typed)
    for entry in entries.values():
        if entry.address is not None and entry.address == display:
            return entry
        if entry.name == typed:
            return entry
    return None
