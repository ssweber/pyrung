"""Patch/force override state for PLC."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple

from pyrung.core._messages import read_only_system_point, system_point_not_forced
from pyrung.core.instruction.conversions import copy_store_transform
from pyrung.core.storage import (
    CHAR_HOLDS,
    check_real_value,
    holds_char,
    store_char,
    store_real,
    store_value,
)
from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME
from pyrung.core.tag import Tag as TagClass
from pyrung.core.tag import TagType

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Any

    from pyrung.core.analysis.pdg import ProgramGraph
    from pyrung.core.context import ScanContext
    from pyrung.core.expression import RandIntExpr
    from pyrung.core.state import SystemState
    from pyrung.core.tag import Tag


def _value_a_type_holds(tag_type: TagType, value: Any, what: str) -> Any:
    """Return what a tag of *tag_type* stores when a patch or force writes *value*.

    The value is stored as a ``copy()`` stores it.  A tag holds its own type, so it can
    always serve it: a Modbus read packs by the tag's type, and a float into an INT
    raises there.  This function refuses a value that no store of that type can make
    sense of, rather than guessing.  It also refuses a finite REAL that no float32 holds.
    """
    if tag_type is TagType.CHAR:
        if not holds_char(value):
            raise ValueError(f"{what}: a CHAR holds {CHAR_HOLDS}, not {value!r}")
        return store_char(value)
    if not isinstance(value, bool | int | float):
        raise ValueError(f"{what}: {tag_type.name} holds a number, not {value!r}")
    if tag_type is TagType.REAL:
        # Accept +/-Inf and NaN.  A REAL can hold them (a Math overflow stores
        # +/-Inf), so a patch or force can put one back.
        check_real_value(value, what, allow_non_finite=True)
    transform = copy_store_transform(tag_type)
    return value if transform is None else store_value(value, transform)


def refuses_value(tag: Tag, value: Any) -> bool:
    """Return True if a patch of *tag* with *value* raises."""
    try:
        _value_a_type_holds(tag.type, value, "candidate")
    except ValueError:
        return True
    return False


def held_candidates(tag: Tag, values: Iterable[Any]) -> set[Any]:
    """Return what *tag* holds of the *values* that an analysis would try on it.

    A candidate comes off a rung or a ``choices=`` as written, and the tag may not
    hold that.  A number is mapped to what its store holds rather than dropped, so
    the values around a literal keep both sides of a compare: ``I > 3.5`` splits into
    3 and 4.  A finite REAL past float32 range maps to +/-Inf.  A REAL holds +/-Inf,
    and it is past that literal too, though a patch refuses the literal itself.

    A value that no store of the type can make sense of is dropped, because no scan
    can see the tag hold it.  Examples are ``"AB"`` on a CHAR and ``"x"`` on an INT.
    A number that a REAL holds as an equal float stays as it was given: a ``-1`` on a
    REAL is not rewritten to ``-1.0`` in what a plan or a witness reports.  Anywhere
    else the candidate is the stored value, so ``3.0`` on an INT is 3.
    """
    held: set[Any] = set()
    for value in values:
        if tag.type is TagType.REAL and isinstance(value, bool | int | float):
            stored = store_real(value)
            held.add(value if value == stored and not isinstance(value, bool) else stored)
        elif not refuses_value(tag, value):
            held.add(_value_a_type_holds(tag.type, value, "candidate"))
    return held


class _RungsWalked(NamedTuple):
    named: tuple[Tag, ...]
    edge_names: frozenset[str]
    block_uses: list[Any]
    # The tags the walk found in a block's cache after the rungs.  They are what has been
    # asked of the block so far, not what the rungs say.
    beyond_rungs: tuple[Tag, ...]


def _randint_sites_run(rungs: Iterable[Any]) -> tuple[tuple[RandIntExpr, ...], dict[int, int]]:
    """Return the ``randint`` sites that the *rungs* run, in site order, as the kernel does.

    It also returns the number that each site draws by (``randint_numbers``), counted in
    the order the walk meets them.

    The sites are found by name, from the tags that the kernel's own walk reaches
    (``walk_rung_operands``): a draw's tag inside a formula, or ``expr.tag`` read straight
    off a rung.  That walk takes a Math's formula as it runs, not its ``source_expression``.
    A hex Math runs a cut draw in place of the uncut one (``RandIntExpr.with_cut_bounds``).
    So the uncut site that the Math names runs only where some other rung runs it, as a
    decimal Math that keeps the constants does.
    """
    from pyrung.core.expression import is_randint_tag, randint_numbers, randint_sites
    from pyrung.core.validation.walker import walk_rung_operands

    # Keep the order in which the walk meets them, as the kernel's tags do.  A ``.cut`` and
    # a ``.ucut`` site share a site number, and they draw in that order on both.
    names: dict[str, None] = {}

    def visit(value: Any) -> None:
        if isinstance(value, TagClass) and is_randint_tag(value.name):
            names.setdefault(value.name)

    walk_rung_operands(rungs, visit)
    return randint_sites(names), randint_numbers(names)


def _addresses_reached(use: Any) -> range | tuple[int, ...]:
    from pyrung.core.memory_block import BlockRange

    if isinstance(use, BlockRange):
        return use.addresses
    return use.block._window_addresses(use.block.start, use.block.end)


def _slot_is_retentive(block: Any, addr: int) -> bool:
    tag = block._tag_cache.get(addr)
    if tag is None:
        tag = block._mapped_tags.get(addr)
    if tag is not None:
        return tag.retentive
    return block._slot_retentive(addr)


def _refusal(block: Any, addr: int) -> Exception | None:
    if block._slot_asks_factory(addr):
        try:
            block._factory_default(addr)
        except Exception as refusal:
            return refusal
    return None


def _addresses_that_declare(block: Any) -> list[int]:
    of_the_field = (
        block._pyrung_field_min is not None
        or block._pyrung_field_max is not None
        or block._pyrung_field_choices is not None
        or block._pyrung_field_physical is not None
    )
    found = []
    for addr in (
        block._window_addresses(block.start, block.end) if of_the_field else block._slot_config
    ):
        hints = block._effective_slot_hints(addr)
        if (
            hints.min is not None
            or hints.max is not None
            or hints.choices is not None
            or hints.physical is not None
        ):
            found.append(addr)
    return found


class TagsRungsReach:
    """The tags a program's rungs name, and the block slots a range or pointer reaches.

    What a tag patched by name holds comes from here, on either engine.  So does what a
    reset keeps, and whose limits and plants count.  It is read off the rungs alone.  A
    ``select()`` or a ``Block[Pointer]`` names only its block, whose slots stay lazy until
    something asks for one.  An earlier request for a slot says nothing about this program.

    Nothing here makes a slot into a tag unless the caller asked for a tag.  A slot's
    factory may count its calls or refuse an address, and a slot that is not yet a tag can
    still be configured.  The rungs are walked the first time a caller asks.  Forks share
    the result and skip the walk.
    """

    __slots__ = (
        "_logic",
        "_program",
        "_walked",
        "_named_by_name",
        "_reached",
        "_slots",
        "_slots_as_of",
        "_randint_run",
        "_randint_numbers",
    )

    def __init__(self, logic: Iterable[Any], program: Any) -> None:
        self._logic = logic
        self._program = program
        self._walked: _RungsWalked | None = None
        self._named_by_name: dict[str, Tag] | None = None
        self._reached: list[tuple[Any, set[int]]] | None = None
        self._slots: dict[str, tuple[Any, int]] = {}
        self._slots_as_of: int = -1
        self._randint_run: tuple[RandIntExpr, ...] | None = None
        self._randint_numbers: dict[int, int] = {}

    def get(self, name: str) -> Tag | None:
        slot = self._slots_by_name().get(name)
        if slot is not None:
            block, addr = slot
            return block._get_tag(addr)
        return self._named().get(name)

    def type_of(self, name: str) -> TagType | None:
        slot = self._slots_by_name().get(name)
        if slot is not None:
            block, addr = slot
            mapped = block._mapped_tags.get(addr)
            return block.type if mapped is None else mapped.type
        tag = self._named().get(name)
        return None if tag is None else tag.type

    def names(self) -> set[str]:
        return {*self._slots_by_name(), *self._named()}

    def refusal_of(self, name: str) -> Exception | None:
        """Return what a slot's factory raises for it, if *name* is a slot that it refuses."""
        slot = self._slots_by_name().get(name)
        return None if slot is None else _refusal(*slot)

    def holds(self, name: str) -> bool:
        """Return True if *name* is reached and is not a slot that its factory refuses.

        Only the factory can say.  It is asked in address order, up to this slot.  A factory
        that counts therefore gives each slot what reading the slots in order would give.
        No tag is made.
        """
        slot = self._slots_by_name().get(name)
        if slot is None:
            return name in self._named()
        block, addr = slot
        if block.default_factory is None:
            return True
        refusal = None
        for earlier in sorted(self._addresses_of(block)):
            if earlier <= addr:
                refusal = _refusal(block, earlier)
        return refusal is None

    def refused(self) -> set[str]:
        """Return the reached slots that their factories refuse.

        Every factory is asked as ``holds`` asks it.
        """
        self._slots_by_name()
        found: set[str] = set()
        for block, addresses in self._reached or ():
            if block.default_factory is not None:
                for addr in sorted(addresses):
                    if _refusal(block, addr) is not None:
                        found.add(block._effective_slot_name(addr))
        return found

    def made(self, name: str) -> Tag | None:
        """Return the tag for *name* if there already is one.  Ask no factory."""
        slot = self._slots_by_name().get(name)
        if slot is not None:
            return slot[0]._tag_cache.get(slot[1])
        return self._named().get(name)

    def _addresses_of(self, block: Any) -> set[int]:
        for reached, addresses in self._reached or ():
            if reached is block:
                return addresses
        return set()

    def declared(self) -> dict[str, Tag]:
        """Return the reached slots that declare limits, choices or a plant.

        Only these become tags here.  The rest of a block stays lazy, and a slot can be
        configured until something asks for it.
        """
        found: dict[str, Tag] = {}
        declaring_by_block: dict[int, list[int]] = {}
        for use in self.walk().block_uses:
            block = use.block
            declaring = declaring_by_block.get(id(block))
            if declaring is None:
                declaring = declaring_by_block[id(block)] = _addresses_that_declare(block)
            if declaring:
                reached = _addresses_reached(use)
                for addr in declaring:
                    if addr in reached:
                        tag = block._get_tag(addr)
                        found[tag.name] = tag
        return found

    def declared_with(self, known: Mapping[str, Tag]) -> dict[str, Tag]:
        """Return the slots that declare, plus the tags of *known* that no block cache put there."""
        beyond = {tag.name for tag in self.walk().beyond_rungs}
        return {
            **self.declared(),
            **{name: tag for name, tag in known.items() if name not in beyond},
        }

    def kept_through_a_reset(
        self,
        current: Mapping[str, Any],
        rebuilt: dict[str, Any],
        *,
        preserve_retentive: bool,
    ) -> None:
        """Add to *rebuilt* the value of each reached retentive slot that a reset keeps.

        A slot that a reset does not keep is left out.  It holds its default and stays lazy.
        """
        if not preserve_retentive:
            return
        slots = self._slots_by_name()
        named = self._named()
        for name, value in current.items():
            if name in rebuilt:
                continue
            slot = slots.get(name)
            if slot is not None:
                retentive = _slot_is_retentive(*slot)
            elif name in named:
                retentive = named[name].retentive
            else:
                continue
            if retentive:
                rebuilt[name] = value

    def walk(self) -> _RungsWalked:
        if self._walked is None:
            from pyrung.core.runner import _iter_tags_and_edge_names

            roots: list[Any] = list(self._logic)
            if self._program is not None:
                for subroutine_rungs in self._program.subroutines.values():
                    roots.extend(subroutine_rungs)
            uses: list[Any] = []
            beyond: list[Tag] = []
            named, edges = _iter_tags_and_edge_names(roots, block_uses=uses, beyond_rungs=beyond)
            self._walked = _RungsWalked(named, edges, uses, tuple(beyond))
        return self._walked

    def randint_sites(self) -> tuple[RandIntExpr, ...]:
        """Return the ``randint`` sites that the rungs run, in site order: the draws a scan makes.

        A CLICK draws once per RAND that a Math runs.  A site that only the written formula
        of a Math names (the uncut one of a cut draw) therefore draws nothing.  Its tag
        holds what was last put there, as the compiled run's does.  Each draw depends only
        on its site's number and the scan.  A site left out of the draws still has a number
        (an uncut site takes its cut's), so no other site's values move.
        """
        if self._randint_run is None:
            from pyrung.core.expression import any_randint_sites, is_randint_tag

            if not any_randint_sites() or not any(
                is_randint_tag(tag.name) for tag in self.walk().named
            ):
                # Skip the second walk when no draw is alive anywhere, or when these rungs
                # name none.  The first walk reaches every tag that the operand walk does.
                self._randint_run = ()
                return self._randint_run
            rungs: list[Any] = list(self._logic)
            if self._program is not None:
                for name in sorted(self._program.subroutines):
                    rungs.extend(self._program.subroutines[name])
            self._randint_run, self._randint_numbers = _randint_sites_run(rungs)
        return self._randint_run

    def randint_numbers(self) -> dict[int, int]:
        """Return each site's number for its draw (``randint_numbers``), from the rungs alone."""
        self.randint_sites()
        return self._randint_numbers

    def _named(self) -> dict[str, Tag]:
        if self._named_by_name is None:
            from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME

            self._named_by_name = {
                tag.name: tag for tag in self.walk().named if tag.name not in SYSTEM_TAGS_BY_NAME
            }
        return self._named_by_name

    def _slots_by_name(self) -> dict[str, tuple[Any, int]]:
        """Return (block, address) by name for each slot reached.  Ask no block for a tag."""
        if self._reached is None:
            by_block: dict[int, tuple[Any, set[int]]] = {}
            for use in self.walk().block_uses:
                entry = by_block.setdefault(id(use.block), (use.block, set()))
                entry[1].update(_addresses_reached(use))
            self._reached = list(by_block.values())
        as_of = sum(block._slot_names_changed for block, _ in self._reached)
        if as_of != self._slots_as_of:
            from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME

            slots: dict[str, tuple[Any, int]] = {}
            for block, addresses in self._reached:
                for addr in addresses:
                    name = block._effective_slot_name(addr)
                    if name not in SYSTEM_TAGS_BY_NAME:
                        slots[name] = (block, addr)
            self._slots = slots
            self._slots_as_of = as_of
        return self._slots


class TagsKnownOrReached(Mapping[str, "Tag"]):
    """``plc.tags``: the tags a runner knows, plus what its rungs reach, made as you read them.

    A slot that its block's factory refuses is not in it.  Reading a slot makes it a tag.
    So does any call that asks for the tags themselves (``copy()``, ``|``, ``values()``,
    ``items()``).  Asking for names alone (``in``, iterating, ``len()``, ``reversed()``)
    makes none, and ``repr()`` asks no factory either.
    """

    __slots__ = ("_known", "_reach")

    def __init__(self, known: Mapping[str, Tag], reach: TagsRungsReach) -> None:
        self._known = known
        self._reach = reach

    def __getitem__(self, name: str) -> Tag:
        tag = self._known.get(name)
        if tag is None:
            refusal = self._reach.refusal_of(name)
            if refusal is not None:
                raise KeyError(name) from refusal
            tag = self._reach.get(name)
        if tag is None:
            raise KeyError(name)
        return tag

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and (name in self._known or self._reach.holds(name))

    def __iter__(self) -> Iterator[str]:
        refused = self._reach.refused()
        yield from self._known
        yield from sorted(self._reach.names() - self._known.keys() - refused)

    def __len__(self) -> int:
        return len((self._reach.names() - self._reach.refused()) | self._known.keys())

    def __reversed__(self) -> Iterator[str]:
        return reversed(list(self))

    def __or__(self, other: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(other, Mapping):
            return NotImplemented
        return {**self, **other}

    def __ror__(self, other: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(other, Mapping):
            return NotImplemented
        return {**other, **self}

    def copy(self) -> dict[str, Tag]:
        return dict(self)

    def __repr__(self) -> str:
        shown = [f"{name!r}: {tag!r}" for name, tag in self._known.items()]
        for name in sorted(self._reach.names() - self._known.keys()):
            tag = self._reach.made(name)
            shown.append(f"{name!r}: {'<not read yet>' if tag is None else repr(tag)}")
        return "{" + ", ".join(shown) + "}"


class TakenPatches(NamedTuple):
    """The patches that one scan copied from the queue, and the number of each write.

    The scan's commit removes a patch from the queue only while its number is unchanged.
    A write made after the take gets a new number, so it stays queued for the next scan.
    """

    values: dict[str, bool | int | float | str]
    seqs: dict[str, int]


@dataclass(frozen=True)
class SessionOverrides:
    """A copy of a PLC's forces and pending patches, taken at one moment.

    A force or patch made on the PLC after the copy does not change it.
    """

    forces: Mapping[str, bool | int | float | str]
    patches: Mapping[str, bool | int | float | str]

    @cached_property
    def names(self) -> frozenset[str]:
        """The tags that a force or a pending patch sets."""
        return frozenset((*self.forces, *self.patches))

    @cached_property
    def inputs(self) -> Mapping[str, bool | int | float | str]:
        """The value that the next scan writes to each of those tags before its rungs run.

        A force on a tag replaces a patch on the same tag.
        """
        return MappingProxyType({**self.patches, **self.forces})

    def meet_rung_writes(self, graph: ProgramGraph) -> bool:
        """Return True if a rung may write a forced tag.  See :func:`forces_meet_rung_writes`."""
        return forces_meet_rung_writes(self.forces, graph)


def forces_meet_rung_writes(names: Iterable[str], graph: ProgramGraph) -> bool:
    """Return True if a rung of the program that *graph* maps may write a tag in *names*.

    The compiled kernel cannot stop a rung from writing a forced tag.  It runs a scan
    under a force only when this returns False.  Pass the graph of the user's own rungs.
    Plant and hold rungs run before the forces are applied, and their writes do not count.
    A write through a pointer counts for every tag in its block, whatever bounds the
    pointer declares.  A patch can put any value in the pointer, and a rung can move it
    out of its bounds and back within one scan.

    A system tag also counts.  ``force()`` refuses one, but PILOT's probe can still hold
    it.  The runtime writes system tags during the scan, and the kernel cannot drop those
    writes either.
    """
    return any(name in SYSTEM_TAGS_BY_NAME or graph.may_write_in_any_scan(name) for name in names)


class InputOverrideManager:
    """Holds one-shot patches and persistent force overrides.

    A patch stays queued until a scan that took it commits.  So a scan that raises, or a
    paused scan that a caller drops, leaves its patches for the next scan.
    """

    def __init__(
        self,
        *,
        is_read_only: Callable[[str], bool],
        is_system_point: Callable[[str], bool],
        known_type: Callable[[str], TagType | None] | None = None,
    ) -> None:
        self._is_read_only = is_read_only
        self._is_system_point = is_system_point
        self._known_type = known_type
        self._pending_patches: dict[str, bool | int | float | str] = {}
        self._patch_seqs: dict[str, int] = {}
        self._last_seq = 0
        self._forces: dict[str, bool | int | float | str] = {}

    def blank(self) -> InputOverrideManager:
        """Return a manager with the same checks and no forces or patches.

        A caller tries values on it first, so that a request that refuses one value changes
        nothing.
        """
        return InputOverrideManager(
            is_read_only=self._is_read_only,
            is_system_point=self._is_system_point,
            known_type=self._known_type,
        )

    @property
    def pending_patches(self) -> dict[str, bool | int | float | str]:
        return self._pending_patches

    @property
    def forces_mutable(self) -> dict[str, bool | int | float | str]:
        return self._forces

    def _normalize_tag_name(self, tag: str | Tag, *, method: str) -> str:
        if isinstance(tag, TagClass):
            return tag.name
        if isinstance(tag, str):
            return tag
        raise TypeError(f"{method}() takes a tag name or a Tag, got {type(tag).__name__}.")

    def _normalize_tag_updates(
        self,
        tags: Mapping[str, bool | int | float | str]
        | Mapping[Tag, bool | int | float | str]
        | Mapping[str | Tag, bool | int | float | str],
        *,
        method: str,
    ) -> dict[str, bool | int | float | str]:
        normalized: dict[str, bool | int | float | str] = {}
        for key, value in tags.items():
            name = self._normalize_tag_name(key, method=method)
            if self._is_read_only(name):
                raise ValueError(read_only_system_point(name))
            normalized[name] = self._held(key, name, value, method=method)
        return normalized

    def _held(
        self, key: str | Tag, name: str, value: bool | int | float | str, *, method: str
    ) -> bool | int | float | str:
        tag_type = key.type if isinstance(key, TagClass) else None
        if tag_type is None and self._known_type is not None:
            tag_type = self._known_type(name)
        if tag_type is None:
            # A name that no rung reads has no type here.  Only a CHAR can be written "",
            # so a "" written here is a blank CHAR, and it stores NUL.
            return store_char(value)
        return _value_a_type_holds(tag_type, value, f"{method}() of {name}")

    def patch(
        self,
        tags: Mapping[str, bool | int | float | str]
        | Mapping[Tag, bool | int | float | str]
        | Mapping[str | Tag, bool | int | float | str],
    ) -> None:
        self._queue(self._normalize_tag_updates(tags, method="patch"))

    def restore_patch(self, recorded: Mapping[str, bool | int | float | str]) -> None:
        """Queue a patch from a scan log, using the values that the log recorded for that scan.

        The patch was checked when it was made, against what the runner knew by that name
        then.  A replay may know more (a kernel knows every slot of a range).  Checking it
        again would turn a replayed scan into a different scan.
        """
        self._queue(recorded)

    def _queue(self, updates: Mapping[str, bool | int | float | str]) -> None:
        seqs = self._patch_seqs
        for name, value in updates.items():
            self._last_seq += 1
            self._pending_patches[name] = value
            seqs[name] = self._last_seq

    def clear_patches(self) -> None:
        self._pending_patches.clear()
        self._patch_seqs.clear()

    def add_force(self, tag: str | Tag, value: bool | int | float | str) -> None:
        name = self._normalize_tag_name(tag, method="force")
        # The runtime writes every system tag, so a force would fight it each scan.
        if self._is_read_only(name):
            raise ValueError(read_only_system_point(name))
        if self._is_system_point(name):
            raise ValueError(system_point_not_forced(name))
        self._forces[name] = self._held(tag, name, value, method="force")

    def remove_force(self, tag: str | Tag) -> None:
        name = self._normalize_tag_name(tag, method="unforce")
        if name not in self._forces:
            raise KeyError(f"Tag '{name}' is not forced.")
        del self._forces[name]

    def clear_forces(self) -> None:
        self._forces.clear()

    def replace_forces(self, forces: Mapping[str, bool | int | float | str]) -> None:
        """Make *forces* the whole force map, without checking the values again.

        A replay or a fork passes a map that was checked when its tags were forced.  The
        map stays the same dict, because a runner keeps a reference to it.
        """
        values = dict(forces)
        self._forces.clear()
        self._forces.update(values)

    def copy_onto(self, other: InputOverrideManager, *, patches: bool = True) -> None:
        """Add these forces to *other*, and these pending patches too if *patches* is true.

        The copied patches get their sequence numbers when *other*'s next scan takes them.
        """
        other._forces.update(self._forces)
        if patches:
            other._pending_patches.update(self._pending_patches)

    def snapshot(self) -> SessionOverrides:
        """Return a copy of the forces and pending patches as they are now."""
        return SessionOverrides(
            forces=MappingProxyType(dict(self._forces)),
            patches=MappingProxyType(dict(self._pending_patches)),
        )

    @contextmanager
    def force(
        self,
        overrides: Mapping[str, bool | int | float | str]
        | Mapping[Tag, bool | int | float | str]
        | Mapping[str | Tag, bool | int | float | str],
    ) -> Iterator[None]:
        snapshot = self._forces.copy()
        try:
            for tag, value in overrides.items():
                self.add_force(tag, value)
            yield None
        finally:
            self.replace_forces(snapshot)

    @property
    def forces(self) -> Mapping[str, bool | int | float | str]:
        return MappingProxyType(self._forces)

    def live_value(
        self,
        name: str,
        state: SystemState,
        resolve: Callable[[str, SystemState], tuple[bool, Any]],
        default: Any = None,
    ) -> Any:
        """Return the value that a read of *name* sees now, from *state* and the overrides.

        The order is a force, then a pending patch, then the tag in *state*, then a
        system value from *resolve*.  A force comes before a patch because the next scan's
        force pass stores the force over the patch.  A rung reads in the same order.
        """
        if name in self._forces:
            return self._forces[name]
        if name in self._pending_patches:
            return self._pending_patches[name]
        if name in state.tags:
            return state.tags[name]
        resolved, value = resolve(name, state)
        return value if resolved else default

    def live_overlay(self) -> dict[str, Any]:
        """Return the pending patches, then the forces, that a read between scans sees."""
        overlay = dict(self._pending_patches)
        overlay.update(self._forces)
        return overlay

    def apply_pre_scan(self, ctx: ScanContext) -> TakenPatches | None:
        """Write the queued patches into *ctx*, then the forces.

        A force replaces a patch on the same tag, and *ctx* drops every later write to a
        forced tag in this scan.  Return what the scan took, or None if the queue was empty.
        The patches stay queued.  The scan's commit passes the result to :meth:`settle`.
        """
        taken = None
        if self._pending_patches:
            values = dict(self._pending_patches)
            seqs = self._patch_seqs
            for name in values:
                if name not in seqs:
                    # A fork that copies another runner's queue writes the dict directly,
                    # so those patches have no number yet.
                    self._last_seq += 1
                    seqs[name] = self._last_seq
            taken = TakenPatches(values, {name: seqs[name] for name in values})
            ctx.set_tags(values)

        if self._forces:
            ctx._pin_forces(self._forces)
        return taken

    def settle(self, taken: TakenPatches) -> None:
        """Remove each patch that a committed scan took, unless a newer write replaced it."""
        seqs = self._patch_seqs
        for name, seq in taken.seqs.items():
            if seqs.get(name) == seq:
                del seqs[name]
                self._pending_patches.pop(name, None)

    def apply_randint_draws(
        self,
        ctx: ScanContext,
        sites: tuple[RandIntExpr, ...],
        numbers: Mapping[int, int],
        taken: TakenPatches | None,
    ) -> tuple[str, ...]:
        """Write this scan's ``randint`` draws after the scan takes its patches.

        A site whose tag was patched this scan or is forced keeps that value
        (the test override).  Draws are a pure function of the scan id.  They
        are not recorded, because replay recomputes them.  Return the drawn names.
        """
        patched = taken.values if taken is not None else {}
        draws = {
            site.tag.name: site.draw(ctx, numbers)
            for site in sites
            if site.tag.name not in patched and site.tag.name not in self._forces
        }
        if draws:
            ctx.set_tags(draws)
        return tuple(draws)
