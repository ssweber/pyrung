"""Decide whether a rung reaches a force target, and hold the forces that wait for one.

A client can force a CLICK address that no rung of the program uses yet.  The force
holds nothing until a reload brings a rung that uses the address.  :func:`locate` is
the one place that decides whether a rung reaches a target.  :class:`WaitingTable`
holds every force that waits, keyed by address.  The session replaces the whole table
on each change, so a frame that holds a table sees one state of it.
"""

from __future__ import annotations

import weakref
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from pyclickplc.addresses import format_address_display, parse_address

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


def view_locked(adapter: Any) -> ProgramView:
    """Return the session's runner and provider."""
    return ProgramView(
        adapter._require_runner_locked(), adapter._click_provider, adapter._has_tag_map
    )


@dataclass(frozen=True)
class Located:
    """Where a force target lands: its address, its tag, and whether a rung reaches it."""

    typed: str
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
        return Located(typed, address or typed, typed, address, is_reached(runner, typed))
    try:
        bank, index = parse_address(typed)
    except ValueError:
        address = view.address_of(typed)
        if address is None:
            raise unknown(typed) from None
        return Located(typed, address, typed, address, is_reached(runner, typed))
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
    return Located(typed, display, name, display, name is not None and is_reached(runner, name))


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


class WaitingTable:
    """Every force that waits for a rung, keyed by address.

    A table never changes.  Each change returns a new table, or this one when nothing
    changes, so a state frame goes out only after a real change.
    """

    __slots__ = ("forces",)

    def __init__(self, forces: Mapping[str, WaitingForce] | None = None) -> None:
        self.forces: Mapping[str, WaitingForce] = MappingProxyType(dict(forces or {}))

    def with_force(self, entry: WaitingForce) -> WaitingTable:
        if self.forces.get(entry.key) == entry:
            return self
        return WaitingTable({**self.forces, entry.key: entry})

    def without(self, key: str) -> WaitingTable:
        if key not in self.forces:
            return self
        return WaitingTable({k: v for k, v in self.forces.items() if k != key})

    def without_forces(self) -> WaitingTable:
        return self if not self.forces else WaitingTable()

    def find(self, typed: str) -> WaitingForce | None:
        """Return the entry that *typed* names by its key, its address or its tag name."""
        entry = self.forces.get(typed)
        if entry is not None:
            return entry
        try:
            display = format_address_display(*parse_address(typed))
        except ValueError:
            display = None
        for entry in self.forces.values():
            if entry.address is not None and entry.address == display:
                return entry
            if entry.name == typed:
                return entry
        return None

    def forces_body(self) -> list[dict[str, Any]]:
        """Return each waiting force as ``{address, tag, value}``, in the order they came."""
        return [entry.body() for entry in self.forces.values()]

    def body(self) -> dict[str, list[dict[str, Any]]]:
        """Return the frame's ``waiting`` object: ``{forces, links}``."""
        return {"forces": self.forces_body(), "links": []}
