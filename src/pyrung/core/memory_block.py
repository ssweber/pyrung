"""Block-based memory regions and indirect addressing.

Block provides factory methods for creating Tags from typed memory regions.
IndirectRef enables pointer/indirect addressing resolved at runtime.
BlockRange represents contiguous ranges for block operations.
"""

from __future__ import annotations

import weakref
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Final, Literal, NamedTuple, Never, cast, overload

from pyrung.core.physical import Physical
from pyrung.core.storage import char_default
from pyrung.core.tag import (
    TYPE_ZEROS,
    ChoiceMap,
    LiveInputTag,
    LiveOutputTag,
    LiveTag,
    Tag,
    TagType,
    _normalize_choices,
    note_metadata_edit,
    refuse_system_point_in_block,
)

if TYPE_CHECKING:
    from pyrung.core.condition import (
        Condition,
        IndirectCompareGe,
        IndirectCompareGt,
        IndirectCompareLe,
        IndirectCompareLt,
    )
    from pyrung.core.context import ConditionView, ScanContext
    from pyrung.core.expression import Expression, RangeAggregateExpr, SumExpr
    from pyrung.core.state import SystemState
    from pyrung.core.tag import MappingEntry


UNSET: Final = object()


@dataclass
class SlotConfig:
    """Per-slot override entry; fields left as ``UNSET`` inherit block defaults."""

    name: Any = UNSET
    retentive: Any = UNSET
    default: Any = UNSET
    comment: Any = UNSET
    comment_extra: Any = UNSET
    choices: Any = UNSET
    readonly: Any = UNSET
    external: Any = UNSET
    final: Any = UNSET
    public: Any = UNSET
    physical: Any = UNSET
    link: Any = UNSET
    min: Any = UNSET
    max: Any = UNSET
    uom: Any = UNSET


class _SlotHints(NamedTuple):
    choices: ChoiceMap | None
    readonly: bool
    external: bool
    final: bool
    public: bool
    physical: Physical | None = None
    link: str | None = None
    min: int | float | None = None
    max: int | float | None = None
    uom: str | None = None


class SlotView:
    """Live view into a single block slot.

    Returned by ``block.slot(addr)``.  Properties reflect the *current*
    effective policy (inherited defaults + overrides).  Call ``.reset()``
    to clear all overrides and restore inherited defaults.
    """

    __slots__ = ("_block", "_addr")

    def __init__(self, block: Block, addr: int) -> None:
        self._block = block
        self._addr = addr

    @property
    def name(self) -> str:
        return self._block._effective_slot_name(self._addr)

    @property
    def retentive(self) -> bool:
        return self._block._effective_slot_policy(self._addr)[0]

    @property
    def default(self) -> Any:
        """The default as it was written, which the CLICK export writes.

        A retentive slot starts at the type's zero instead, as ``Tag.default`` says.
        """
        return self._block._slot_initial_value(self._addr)

    @property
    def comment(self) -> str:
        return self._block._effective_slot_comment(self._addr)

    @property
    def comment_extra(self) -> str:
        return self._block._effective_slot_comment_extra(self._addr)

    @property
    def choices(self) -> ChoiceMap | None:
        return self._block._effective_slot_hints(self._addr).choices

    @property
    def readonly(self) -> bool:
        return self._block._effective_slot_hints(self._addr).readonly

    @property
    def external(self) -> bool:
        return self._block._effective_slot_hints(self._addr).external

    @property
    def final(self) -> bool:
        return self._block._effective_slot_hints(self._addr).final

    @property
    def public(self) -> bool:
        return self._block._effective_slot_hints(self._addr).public

    @property
    def physical(self) -> Physical | None:
        return self._block._effective_slot_hints(self._addr).physical

    @property
    def link(self) -> str | None:
        return self._block._effective_slot_hints(self._addr).link

    @property
    def min(self) -> int | float | None:
        return self._block._effective_slot_hints(self._addr).min

    @property
    def max(self) -> int | float | None:
        return self._block._effective_slot_hints(self._addr).max

    @property
    def uom(self) -> str | None:
        return self._block._effective_slot_hints(self._addr).uom

    def _overridden(self, field_name: str) -> bool:
        entry = self._block._slot_config.get(self._addr)
        return entry is not None and getattr(entry, field_name) is not UNSET

    @property
    def name_overridden(self) -> bool:
        return self._overridden("name")

    @property
    def retentive_overridden(self) -> bool:
        return self._overridden("retentive")

    @property
    def default_overridden(self) -> bool:
        return self._overridden("default")

    @property
    def comment_overridden(self) -> bool:
        return self._overridden("comment")

    @property
    def comment_extra_overridden(self) -> bool:
        return self._overridden("comment_extra")

    @property
    def choices_overridden(self) -> bool:
        return self._overridden("choices")

    @property
    def readonly_overridden(self) -> bool:
        return self._overridden("readonly")

    @property
    def external_overridden(self) -> bool:
        return self._overridden("external")

    @property
    def final_overridden(self) -> bool:
        return self._overridden("final")

    @property
    def public_overridden(self) -> bool:
        return self._overridden("public")

    @property
    def physical_overridden(self) -> bool:
        return self._overridden("physical")

    @property
    def link_overridden(self) -> bool:
        return self._overridden("link")

    @property
    def min_overridden(self) -> bool:
        return self._overridden("min")

    @property
    def max_overridden(self) -> bool:
        return self._overridden("max")

    @property
    def uom_overridden(self) -> bool:
        return self._overridden("uom")

    def reset(self) -> None:
        """Clear all overrides, restoring inherited defaults."""
        self._block._assert_not_materialized(self._addr, action="reset slot")
        self._block._drop_slot_config(self._addr)
        self._block._slot_names_changed += 1
        note_metadata_edit()

    def __repr__(self) -> str:
        return (
            f"SlotView({self._block.name}[{self._addr}], "
            f"name={self.name!r}, retentive={self.retentive})"
        )


class RangeSlotView:
    """Live view into a range of block slots.

    Returned by ``block.slot(start, end)``.  Call ``.reset()`` to clear
    all per-slot overrides for every address in the range.
    """

    __slots__ = ("_block", "_start", "_end")

    def __init__(self, block: Block, start: int, end: int) -> None:
        self._block = block
        self._start = start
        self._end = end

    def reset(self) -> None:
        """Clear all overrides for every address in this range."""
        addresses = self._block._window_addresses(self._start, self._end)
        for addr in addresses:
            self._block._assert_not_materialized(addr, action="reset slot")
        for addr in addresses:
            self._block._drop_slot_config(addr)
        self._block._slot_names_changed += 1
        note_metadata_edit()

    def __repr__(self) -> str:
        return f"RangeSlotView({self._block.name}[{self._start}:{self._end}])"


class PastBankError(IndexError):
    """Raised for a pointer past the end of its block.

    This is not an address error, and instructions set no flag for it.  A read returns the
    type's zero and a write is dropped.
    """


def _store_block(tag: Tag) -> tuple[Block, int] | None:
    """Return the block and address that a store of several elements from *tag* counts in.

    The function tries three sources in order.  First the block that made the tag
    (``_pyrung_home_block``), which a bank does not move when it reads the tag as a mapped
    slot.  Then the bank slot that the tag was mapped onto (``_pyrung_hw_slot``, from
    ``Tag.map_to`` or a TagMap).  Last the block that the tag is stamped with.  So it does
    not matter how the bank was read before.  Return ``None`` for a tag in no block.  Also
    return ``None`` for a field of a UDT or named array, because the block of such a field
    is the field's own and not the memory that the structure lies in.
    """
    block = getattr(tag, "_pyrung_home_block", None)
    addr = getattr(tag, "_pyrung_home_addr", None)
    if block is None:
        hw_slot = getattr(tag, "_pyrung_hw_slot", None)
        # The bank is held weakly.  Once it is gone, nothing maps the tag there.
        if hw_slot is not None and hw_slot[0]() is not None:
            block, addr = hw_slot[0](), hw_slot[1]
        else:
            block = getattr(tag, "_pyrung_block", None)
            addr = getattr(tag, "_pyrung_block_addr", None)
    if not isinstance(block, Block) or not isinstance(addr, int):
        return None
    if block._pyrung_structure_kind is not None:
        return None
    return block, addr


def block_positions(tag: Tag | None) -> tuple[tuple[Block, int], ...]:
    """Return each block element that *tag* is, as ``(block, address)``.

    A write through a pointer into any of them stores into *tag*.  They are the block
    that made the tag and the bank slot that it was mapped onto (``_pyrung_hw_slot``), as
    ``_store_block`` reads them.  Both are set when the tag is made or mapped.  So the
    answer is the same before and after a run reads the bank.  A tag with neither gets
    the block that it is stamped with.
    """
    found: list[tuple[Block, int]] = []
    home = getattr(tag, "_pyrung_home_block", None)
    home_addr = getattr(tag, "_pyrung_home_addr", None)
    if isinstance(home, Block) and isinstance(home_addr, int):
        found.append((home, home_addr))
    hw_slot = getattr(tag, "_pyrung_hw_slot", None)
    # The bank is held weakly.  Once it is gone, nothing maps the tag there.
    bank = hw_slot[0]() if hw_slot is not None else None
    if isinstance(bank, Block) and isinstance(hw_slot[1], int):
        found.append((bank, hw_slot[1]))
    if not found:
        block = getattr(tag, "_pyrung_block", None)
        addr = getattr(tag, "_pyrung_block_addr", None)
        if isinstance(block, Block) and isinstance(addr, int):
            found.append((block, addr))
    return tuple(found)


def block_room(tag: Tag) -> int | None:
    """Return how many elements *tag*'s block holds from *tag* to its end, *tag* included.

    Return ``None`` for a tag that ``_store_block`` finds in no block.
    """
    found = _store_block(tag)
    if found is None:
        return None
    block, addr = found
    return max(0, block.end - addr + 1)


def elements_that_fit(tag: Tag, count: int) -> int:
    """Return how many of *count* consecutive elements from *tag* on are in its block.

    A store of several elements (a text, its digits) writes the ones that fit and
    drops the rest with no flag, as it drops any write past the end of the block.
    Every engine counts the elements with this function (``block_room``).
    """
    room = block_room(tag)
    return count if room is None else min(count, room)


def _element_at(block: Block, addr: int) -> Tag:
    # Return the tag mapped onto the address as it is, the way ``block[addr]`` does.
    # ``_get_tag`` would stamp it with this block (``_annotate_tag``).  For an address
    # that nothing is mapped onto, return this block's own tag, made and cached as
    # ``block[addr]`` makes it.
    mapped = block._mapped_tags.get(addr)
    return mapped if mapped is not None else block._get_tag(addr)


def _element_name(block: Block, addr: int) -> str:
    mapped = block._mapped_tags.get(addr)
    return mapped.name if mapped is not None else block._effective_slot_name(addr)


def elements_after(tag: Tag, count: int) -> list[Tag] | None:
    """Return the block elements after *tag*, up to *count* elements from *tag* on in all.

    Each element is the tag that holds its address.  That is the slot's own tag, or a tag
    mapped onto the slot (``map_to``).  Return ``None`` for a tag that ``block_room`` does
    not count in.
    """
    found = _store_block(tag)
    if found is None:
        return None
    block, addr = found
    return [_element_at(block, addr + offset) for offset in range(1, count)]


def element_names_after(tag: Tag, count: int) -> list[str] | None:
    """Return the names of ``elements_after(tag, count)`` without making the tags."""
    found = _store_block(tag)
    if found is None:
        return None
    block, addr = found
    return [_element_name(block, addr + offset) for offset in range(1, count)]


@dataclass(eq=False)
class Block:
    """Factory for creating Tags from a typed memory region.

    `Block` defines a named, 1-indexed memory region where every address shares
    the same `TagType`. Indexing a `Block` returns a cached `LiveTag`. The block
    holds no runtime values — all values live in `SystemState.tags`.

    Address bounds are **inclusive** on both ends: `Block("DS", INT, 1, 100)`
    defines addresses 1–100 (100 tags). Indexing outside this range raises
    `IndexError`. Slice syntax (`block[1:10]`) is rejected — use
    `.select(start, end)` instead.

    For sparse blocks (e.g. Click X/Y banks with non-contiguous valid addresses),
    pass `valid_ranges` to restrict which addresses within `[start, end]` are
    legal.

    Args:
        name: Block prefix used to generate tag names (e.g. ``"DS"`` →
            ``"DS1"``, ``"DS2"`` …).
        type: `TagType` shared by all tags in this block.
        start: Inclusive lower bound address (must be ≥ 0).
        end: Inclusive upper bound address (must be ≥ start).
        retentive: Whether tags in this block survive power cycles.
            Default ``False``. A slot that ``slot(default=...)`` gives a default is not
            retentive, unless that slot also sets ``retentive=True``.
        default_factory: Optional callable ``(addr) → value`` that gives each slot its
            default. With ``retentive=True`` every slot starts at the type's zero.
        valid_ranges: Optional tuple of ``(lo, hi)`` inclusive segments
            that constrain which addresses within ``[start, end]`` are
            accessible. Addresses outside all segments raise `IndexError`.
        address_formatter: Optional callable ``(block_name, addr) → str``
            that overrides default tag name generation. Used by dialects
            for canonical display names like ``"X001"``.
        comment_extra: The attributes of the block's CLICK marker that pyrung does not
            read, such as ``bg="Red"``. The nickname CSV export writes them inside the
            block's opening marker, as in ``<Alarms:block bg="Red">``.

    Example:
        ```python
        DS = Block("DS", TagType.INT, 1, 100)
        DS[1]          # → LiveTag("DS1", TagType.INT)
        DS[101]        # → IndexError

        # Range for block operations:
        DS.select(1, 10)   # → BlockRange, tags DS1..DS10

        # Indirect (pointer) addressing:
        idx = Int("Idx")
        DS[idx]        # → IndirectRef, resolved at scan time
        DS[idx + 1]    # → IndirectExprRef
        ```
    """

    name: str
    type: TagType
    start: int
    end: int
    retentive: bool = False
    valid_ranges: tuple[tuple[int, int], ...] | None = None
    address_formatter: Callable[[str, int], str] | None = None
    default_factory: Callable[[int], Any] | None = None
    comment_extra: str = field(default="", kw_only=True, repr=False)
    _tag_cache: dict[int, LiveTag] = field(default_factory=dict, repr=False)
    _slot_config: dict[int, SlotConfig] = field(default_factory=dict, repr=False)
    _mapped_tags: dict[int, Tag] = field(default_factory=dict, repr=False)
    # logical addr -> (hardware block, hardware addr), set by map_to when this
    # block is mapped onto a hardware bank range. The bank owns the register;
    # this block is a named window into it.
    _hw_alias: dict[int, tuple[Block, int]] = field(default_factory=dict, repr=False)
    # Counts every time a slot's name may have changed.  Whatever indexes slots by name
    # reads it.
    _slot_names_changed: int = field(default=0, init=False, repr=False, compare=False)
    _factory_given: dict[int, Any] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    _factory_asked_through: int = field(default=-1, init=False, repr=False, compare=False)
    # The addresses the user's code wrote as ``block[n]``.  ``_tag_cache`` also holds every
    # slot a scan or an analysis asked for, so a runner reads only these from it.  pyrung's
    # own code asks with ``_get_tag`` or ``_tag_at`` and leaves this alone.
    _indexed: set[int] = field(default_factory=set, init=False, repr=False, compare=False)
    _pyrung_structure_runtime: Any | None = field(default=None, init=False, repr=False)
    _pyrung_structure_kind: Literal["udt", "named_array"] | None = field(
        default=None, init=False, repr=False
    )
    _pyrung_structure_name: str | None = field(default=None, init=False, repr=False)
    _pyrung_structure_field: str | None = field(default=None, init=False, repr=False)
    _pyrung_field_choices: ChoiceMap | None = field(default=None, init=False, repr=False)
    _pyrung_field_readonly: bool = field(default=False, init=False, repr=False)
    _pyrung_field_external: bool = field(default=False, init=False, repr=False)
    _pyrung_field_final: bool = field(default=False, init=False, repr=False)
    _pyrung_field_public: bool = field(default=False, init=False, repr=False)
    _pyrung_field_physical: Physical | None = field(default=None, init=False, repr=False)
    _pyrung_field_link: str | None = field(default=None, init=False, repr=False)
    _pyrung_field_min: int | float | None = field(default=None, init=False, repr=False)
    _pyrung_field_max: int | float | None = field(default=None, init=False, repr=False)
    _pyrung_field_uom: str | None = field(default=None, init=False, repr=False)
    # A Copy whose source pointer is past the end writes nothing (CLICK's DS, DH, DF
    # and TXT).  Otherwise the read is the type's zero.  The dialect's banks set this.
    _past_end_keeps: bool = field(default=False, init=False, repr=False, compare=False)
    # The addresses that are system points, with their tag names.  A CLICK bank sets this.
    _system_names: Mapping[int, str] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    # The PLC's own nickname for each system point.  ``slot(name=)`` accepts it there and
    # changes nothing, so code generated from a nickname CSV can name the slot.
    _system_own_names: Mapping[int, str] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    # The set is weak, so that listing a Block here does not keep it alive after its
    # program is gone.
    _all_instances: ClassVar[weakref.WeakSet[Block]] = weakref.WeakSet()

    def __post_init__(self):
        Block._all_instances.add(self)
        if not isinstance(self.comment_extra, str):
            raise TypeError(
                f"comment_extra must be a string, got {type(self.comment_extra).__name__}."
            )
        if self.start < 0:
            raise ValueError(f"start must be >= 0, got {self.start}")
        if self.end < self.start:
            raise ValueError(f"end ({self.end}) must be >= start ({self.start})")
        if self.valid_ranges is None:
            return
        for lo, hi in self.valid_ranges:
            if lo > hi:
                raise ValueError(f"valid range segment must have lo <= hi, got ({lo}, {hi})")
            if lo < self.start or hi > self.end:
                raise ValueError(
                    f"valid range segment ({lo}, {hi}) must be within {self.start}-{self.end}"
                )

    @overload
    def __getitem__(self, key: int) -> LiveTag: ...

    @overload
    def __getitem__(self, key: slice) -> Never: ...

    @overload
    def __getitem__(self, key: Tag) -> IndirectRef: ...

    @overload
    def __getitem__(self, key: Expression) -> IndirectExprRef: ...

    @overload
    def __getitem__(self, key: object) -> LiveTag | IndirectRef | IndirectExprRef: ...

    def __getitem__(self, key: int | slice | Tag | Any) -> LiveTag | IndirectRef | IndirectExprRef:
        """Access tags by address, pointer tag, or expression.

        Args:
            key: Address (int), pointer tag (Tag), or expression for computed address.

        Returns:
            - int: Single Tag (cached)
            - Tag: IndirectRef for pointer addressing
            - Expression: IndirectExprRef for computed address (e.g., DS[idx + 1])
            - slice: raises TypeError

        Raises:
            IndexError: If int address is out of range.
            TypeError: If key is a slice or invalid type.
        """
        from pyrung.core.expression import Expression

        if isinstance(key, int):
            self._validate_address(key)
            self._indexed.add(key)
            return self._get_tag(key)
        elif isinstance(key, slice):
            raise TypeError("Use .select(start, end) instead of slice syntax")
        elif isinstance(key, Expression):
            return IndirectExprRef(self, key)
        elif isinstance(key, Tag):
            return IndirectRef(self, key)
        else:
            raise TypeError(
                f"Invalid key type: {type(key).__name__}. Expected int, Tag, or Expression."
            )

    def _tag_at(self, addr: int) -> LiveTag:
        """Return ``block[addr]`` for pyrung's own code.

        A runner that is built later does not learn of a slot that is asked for here.
        """
        self._validate_address(addr)
        return self._get_tag(addr)

    def _get_tag(self, addr: int) -> LiveTag:
        """Get or create a Tag for the given address."""
        if addr not in self._tag_cache:
            mapped = self._mapped_tags.get(addr)
            if mapped is not None:
                self._tag_cache[addr] = self._annotate_tag(cast(LiveTag, mapped), addr)
            else:
                hints = self._effective_slot_hints(addr)
                tag = self._new_tag_for_slot(
                    addr,
                    retentive=self._slot_retentive(addr),
                    default=self._slot_written_default(addr),
                    comment=self._effective_slot_comment(addr),
                    comment_extra=self._effective_slot_comment_extra(addr),
                    choices=hints.choices,
                    readonly=hints.readonly,
                    external=hints.external,
                    final=hints.final,
                    public=hints.public,
                    physical=hints.physical,
                    link=hints.link,
                    min=hints.min,
                    max=hints.max,
                    uom=hints.uom,
                )
                # The block that made the tag; ``_pyrung_block`` moves to a bank
                # that reads it as a mapped slot, this does not.
                object.__setattr__(tag, "_pyrung_home_block", self)
                object.__setattr__(tag, "_pyrung_home_addr", addr)
                self._tag_cache[addr] = tag
        # _tag_cache is typed dict[int, LiveTag]; both assignment sites store a
        # LiveTag, so no runtime cast is needed here (this runs on every access).
        return self._tag_cache[addr]

    def _new_tag_for_slot(
        self,
        addr: int,
        *,
        retentive: bool,
        default: Any,
        comment: str,
        choices: ChoiceMap | None,
        readonly: bool,
        external: bool,
        final: bool,
        public: bool,
        physical: Physical | None = None,
        link: str | None = None,
        min: int | float | None = None,
        max: int | float | None = None,
        uom: str | None = None,
        comment_extra: str = "",
    ) -> LiveTag:
        tag = LiveTag(
            name=self._effective_slot_name(addr),
            type=self.type,
            retentive=retentive,
            default=default,
            comment=comment,
            comment_extra=comment_extra,
            choices=choices,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
            physical=physical,
            link=link,
            min=min,
            max=max,
            uom=uom,
        )
        return self._annotate_tag(tag, addr)

    def _annotate_tag(self, tag: LiveTag, addr: int) -> LiveTag:
        object.__setattr__(tag, "_pyrung_block", self)
        object.__setattr__(tag, "_pyrung_block_addr", addr)
        runtime = self._pyrung_structure_runtime
        if runtime is None:
            return tag

        object.__setattr__(tag, "_pyrung_structure_runtime", runtime)
        object.__setattr__(tag, "_pyrung_structure_kind", self._pyrung_structure_kind)
        object.__setattr__(tag, "_pyrung_structure_name", self._pyrung_structure_name)
        object.__setattr__(tag, "_pyrung_structure_field", self._pyrung_structure_field)
        object.__setattr__(tag, "_pyrung_structure_index", addr)
        return tag

    def _type_default(self) -> Any:
        return TYPE_ZEROS.get(self.type, 0)

    def _slot_field(self, addr: int, field_name: str, inherited: Any) -> Any:
        """Effective value for one slot field: override if set, else inherited."""
        entry = self._slot_config.get(addr)
        if entry is None:
            return inherited
        value = getattr(entry, field_name)
        return inherited if value is UNSET else value

    def _slot_retentive(self, addr: int) -> bool:
        """Return whether a slot keeps its value through STOP to RUN.

        The slot's own ``retentive=`` decides. Without one, a default written on the slot
        turns retentive off. Otherwise the slot has the setting of the tag mapped onto it,
        or of the block. This never asks the block's ``default_factory``.
        """
        retentive = self._slot_field(addr, "retentive", UNSET)
        if retentive is not UNSET:
            return retentive
        if not self._is_system_point(addr):
            default = self._slot_field(addr, "default", UNSET)
            if default is not UNSET and default is not None:
                return False
        mapped = self._mapped_tags.get(addr)
        return self.retentive if mapped is None else mapped.retentive

    def _slot_written_default(self, addr: int) -> Any:
        """Return the default that the author wrote for a slot, or None without one.

        The slot, the tag mapped onto it or the block's ``default_factory`` can give it.
        `_slot_takes_factory_default` says which slots the factory gives one.
        """
        if self._is_system_point(addr):
            # The tag here is a system tag, and it starts at the type's zero. Static facts
            # read that value, so a default on the slot must not reach them. That default is
            # only the PLC's initial value, which `_slot_initial_value` returns for the export.
            return None
        default = self._slot_field(addr, "default", UNSET)
        if default is UNSET:
            mapped = self._mapped_tags.get(addr)
            if mapped is not None:
                return mapped.initial_value if mapped.has_explicit_default else None
            if not self._slot_takes_factory_default(addr):
                return None
            default = self._factory_default(addr)
        if self.type is TagType.CHAR and default is not None:
            # A factory's default and a default from slot() meet the same rule as a tag's.
            default = char_default(default, f"Slot {self.name}[{addr}]")
        return default

    def _slot_takes_factory_default(self, addr: int) -> bool:
        """Return whether the block's ``default_factory`` gives a slot its default.

        A structure's field uses the factory for the default of each instance. A slot that
        sets ``retentive=True`` in a block that is not retentive takes no default from the
        block. A CLICK would never load it, and the author did not write it for that slot.
        """
        if self.default_factory is None:
            return False
        return self.retentive or not self._slot_field(addr, "retentive", False)

    def _effective_slot_policy(self, addr: int) -> tuple[bool, Any]:
        """Return the retentive flag and the power-on value that the runtime gives a slot.

        A retentive slot powers on at the type's zero, as ``Tag.default`` says.
        """
        retentive = self._slot_retentive(addr)
        written = self._slot_written_default(addr)
        return retentive, self._type_default() if retentive or written is None else written

    def _slot_initial_value(self, addr: int) -> Any:
        """Return the slot's initial value as the PLC's project file holds it.

        It differs from the runtime's power-on value at a retentive slot and at a system
        point, if the slot has a default. There it is that default. It is None for a
        structure's field that has no default.
        """
        if self._is_system_point(addr):
            return self._slot_field(addr, "default", self._type_default())
        written = self._slot_written_default(addr)
        if written is None and not self._slot_takes_factory_default(addr):
            return self._type_default()
        return written

    def _factory_default(self, addr: int) -> Any:
        """Return what the factory gives a slot.  The factory is asked once for each slot.

        Before it answers a slot, the factory answers each lower slot, in address order.
        A slot's own default or mapping only decides whether its answer is used.  So a
        factory that counts gives slot n its nth answer, whatever was asked first and
        whatever the other slots override.  A lower slot the factory raises for is skipped.
        """
        if addr not in self._factory_given:
            factory = self.default_factory
            assert factory is not None
            lower = max(self.start, self._factory_asked_through + 1)
            for earlier in self._window_addresses(lower, addr - 1):
                if earlier not in self._factory_given:
                    try:
                        self._factory_given[earlier] = factory(earlier)
                    except Exception:
                        pass
            self._factory_asked_through = max(self._factory_asked_through, addr)
            self._factory_given[addr] = factory(addr)
        return self._factory_given[addr]

    def _slot_asks_factory(self, addr: int) -> bool:
        """Return whether making this slot into a tag would ask the factory for its default."""
        return (
            self._slot_takes_factory_default(addr)
            and addr not in self._tag_cache
            and addr not in self._mapped_tags
            and self._slot_field(addr, "default", UNSET) is UNSET
        )

    def _effective_slot_comment(self, addr: int) -> str:
        comment = self._slot_field(addr, "comment", UNSET)
        if comment is not UNSET:
            return comment
        mapped = self._mapped_tags.get(addr)
        if mapped is not None and mapped.comment:
            return mapped.comment
        return ""

    def _effective_slot_comment_extra(self, addr: int) -> str:
        comment_extra = self._slot_field(addr, "comment_extra", UNSET)
        if comment_extra is not UNSET:
            return comment_extra
        mapped = self._mapped_tags.get(addr)
        if mapped is not None:
            return mapped.comment_extra
        return ""

    def _effective_slot_hints(self, addr: int) -> _SlotHints:
        mapped = self._mapped_tags.get(addr)
        if mapped is not None:
            m_choices = mapped.choices
            m_min = mapped.min
            m_max = mapped.max
            m_uom = mapped.uom
        else:
            m_choices = self._pyrung_field_choices
            m_min = self._pyrung_field_min
            m_max = self._pyrung_field_max
            m_uom = self._pyrung_field_uom
        return _SlotHints(
            self._slot_field(addr, "choices", m_choices),
            self._slot_field(addr, "readonly", self._pyrung_field_readonly),
            self._slot_field(addr, "external", self._pyrung_field_external),
            self._slot_field(addr, "final", self._pyrung_field_final),
            self._slot_field(addr, "public", self._pyrung_field_public),
            self._slot_field(addr, "physical", self._pyrung_field_physical),
            self._slot_field(addr, "link", self._pyrung_field_link),
            self._slot_field(addr, "min", m_min),
            self._slot_field(addr, "max", m_max),
            self._slot_field(addr, "uom", m_uom),
        )

    def _assert_not_materialized(self, addr: int, *, action: str) -> None:
        # Only a slot that the user's code indexed or mapped refuses a reset.  A tag that a
        # scan or an analysis made takes the reset in place (``_drop_slot_config``).  So
        # whether a reset works never depends on what ran.
        if addr in self._tag_cache and (addr in self._indexed or addr in self._mapped_tags):
            raise ValueError(
                f"Cannot {action} {self.name}[{addr}], because your code has already indexed "
                f"or mapped it. Reset the slot before your code uses {self.name}[{addr}]."
            )

    def _drop_slot_config(self, addr: int) -> None:
        """Clear a slot's overrides, and give a tag already made for it what it inherits.

        Setting a field changes such a tag in place (``_apply_slot_override``).  This method
        does the same.  So the tag holds what a tag made after the reset would hold.
        """
        entry = self._slot_config.pop(addr, None)
        tag = self._tag_cache.get(addr)
        if entry is None or tag is None or addr in self._mapped_tags:
            return
        inherited = {
            **self._effective_slot_hints(addr)._asdict(),
            "name": self._effective_slot_name(addr),
            "comment": self._effective_slot_comment(addr),
            "comment_extra": self._effective_slot_comment_extra(addr),
        }
        for field_name, value in inherited.items():
            if getattr(entry, field_name) is not UNSET:
                object.__setattr__(tag, field_name, value)
        if entry.default is not UNSET or entry.retentive is not UNSET:
            tag._set_start(self._slot_written_default(addr), self._slot_retentive(addr))

    def _apply_slot_override(
        self,
        addr: int,
        field_name: str,
        new_value: Any,
    ) -> None:
        if field_name == "name":
            refuse_system_point_in_block(new_value, self.name, addr)
            self._slot_names_changed += 1
        if field_name == "default" and self.type is TagType.CHAR and new_value is not None:
            # Refuse the default here, not when a later block[addr] makes the tag.
            char_default(new_value, f"Slot {self.name}[{addr}]")
        entry = self._slot_config.get(addr)
        if entry is None:
            entry = SlotConfig()
            self._slot_config[addr] = entry
        existing = getattr(entry, field_name)
        if existing is not UNSET:
            if existing == new_value:
                return
            raise ValueError(
                f"Slot {self.name}[{addr}] {field_name} conflict: "
                f"already set to {existing!r}, cannot change to {new_value!r}."
            )
        setattr(entry, field_name, new_value)
        note_metadata_edit()
        if field_name == "default" and self._is_system_point(addr):
            return  # the tag keeps the type's zero, as _effective_slot_policy explains
        tag = self._tag_cache.get(addr)
        if tag is None:
            return
        if field_name in ("default", "retentive"):
            tag._set_start(self._slot_written_default(addr), self._slot_retentive(addr))
        else:
            object.__setattr__(tag, field_name, new_value)

    def _configured_addresses(self) -> set[int]:
        """Addresses with at least one slot override or mapped tag."""
        return set(self._slot_config) | set(self._mapped_tags)

    def reset(self) -> None:
        """Clear all slot overrides, cached tags, and mapped-tag registrations."""
        if self._slot_config or self._mapped_tags or self._hw_alias:
            note_metadata_edit()
        self._tag_cache.clear()
        self._slot_config.clear()
        self._mapped_tags.clear()
        self._hw_alias.clear()
        self._factory_given.clear()
        self._factory_asked_through = -1
        self._indexed.clear()
        self._slot_names_changed += 1

    @overload
    def slot(self, addr: int) -> SlotView: ...

    @overload
    def slot(
        self,
        addr: int,
        *,
        name: str = ...,
        retentive: bool = ...,
        default: Any = ...,
        comment: str = ...,
        comment_extra: str = ...,
        choices: ChoiceMap | None = ...,
        readonly: bool = ...,
        external: bool = ...,
        final: bool = ...,
        public: bool = ...,
        physical: Physical | None = ...,
        link: str | None = ...,
        min: int | float | None = ...,
        max: int | float | None = ...,
        uom: str | None = ...,
    ) -> SlotView: ...

    @overload
    def slot(self, addr: int, end: int) -> RangeSlotView: ...

    @overload
    def slot(
        self,
        addr: int,
        end: int,
        *,
        retentive: bool = ...,
        default: Any = ...,
    ) -> RangeSlotView: ...

    def slot(
        self,
        addr: int,
        end: int | None = None,
        *,
        name: object = UNSET,
        retentive: bool | None = None,
        default: object = UNSET,
        comment: object = UNSET,
        comment_extra: object = UNSET,
        choices: object = UNSET,
        readonly: object = UNSET,
        external: object = UNSET,
        final: object = UNSET,
        public: object = UNSET,
        physical: object = UNSET,
        link: object = UNSET,
        min: object = UNSET,
        max: object = UNSET,
        uom: object = UNSET,
    ) -> SlotView | RangeSlotView:
        """Inspect, configure, or reset one or more block slots.

        Single slot::

            ds.slot(10)                                # inspect
            ds.slot(10, name="Speed", retentive=True)  # configure
            ds.slot(10).reset()                        # clear overrides

        Range::

            ds.slot(20, 30, retentive=True)            # configure range
            ds.slot(20, 30).reset()                    # clear range

        Args:
            addr: Slot address (always required).
            end: If given, defines an inclusive range ``[addr, end]``.
            name: Custom tag name (single-slot only). A system point takes only the PLC's
                own nickname for it, which changes nothing.
            retentive: Retentive policy override.
            default: Default value override. It makes the slot non-retentive, unless you
                also set ``retentive=True``. At a system point it is only the PLC's
                initial value for the address. The runtime still sets the system tag.
            comment: Comment override (empty string clears).
            comment_extra: The parts of the slot's CLICK Address Comment that pyrung does
                not read, such as another tool's marker. pyrung never reads this text. The
                nickname CSV export writes it back into the comment.

        Returns:
            `SlotView` for a single slot, `RangeSlotView` for a range.
        """
        if end is not None:
            return self._slot_range(addr, end, retentive=retentive, default=default)

        self._validate_address(addr)
        if (
            addr in self._system_own_names
            and name == self._system_own_names[addr]
            and addr not in self._mapped_tags
        ):
            name = UNSET

        has_config = (
            name is not UNSET
            or retentive is not None
            or default is not UNSET
            or comment is not UNSET
            or comment_extra is not UNSET
            or choices is not UNSET
            or readonly is not UNSET
            or external is not UNSET
            or final is not UNSET
            or public is not UNSET
            or physical is not UNSET
            or link is not UNSET
            or min is not UNSET
            or max is not UNSET
            or uom is not UNSET
        )
        if has_config:
            self._refuse_system_slot_settings(
                (addr,),
                name=name,
                retentive=UNSET if retentive is None else retentive,
                choices=choices,
                readonly=readonly,
                external=external,
                physical=physical,
                link=link,
                min=min,
                max=max,
            )
            if name is not UNSET:
                if not isinstance(name, str):
                    raise TypeError(f"name must be a string, got {type(name).__name__}.")
                self._apply_slot_override(addr, "name", name)
            if retentive is not None:
                self._apply_slot_override(addr, "retentive", bool(retentive))
            if default is not UNSET:
                self._apply_slot_override(addr, "default", default)
            if comment is not UNSET:
                if not isinstance(comment, str):
                    raise TypeError(f"comment must be a string, got {type(comment).__name__}.")
                self._apply_slot_override(addr, "comment", comment)
            if comment_extra is not UNSET:
                if not isinstance(comment_extra, str):
                    raise TypeError(
                        f"comment_extra must be a string, got {type(comment_extra).__name__}."
                    )
                self._apply_slot_override(addr, "comment_extra", comment_extra)
            if choices is not UNSET:
                normalized = _normalize_choices(
                    choices,
                    tag_type=self.type,
                    owner=f"{self.name}.slot({addr}) choices",
                )
                self._apply_slot_override(addr, "choices", normalized)
            if readonly is not UNSET:
                self._apply_slot_override(addr, "readonly", bool(readonly))
            if external is not UNSET:
                self._apply_slot_override(addr, "external", bool(external))
            if final is not UNSET:
                self._apply_slot_override(addr, "final", bool(final))
            if public is not UNSET:
                self._apply_slot_override(addr, "public", bool(public))
            if physical is not UNSET:
                self._apply_slot_override(addr, "physical", cast(Physical | None, physical))
            if link is not UNSET:
                if link is not None and not isinstance(link, str):
                    raise TypeError(f"link must be a string or None, got {type(link).__name__}.")
                self._apply_slot_override(addr, "link", link)
            if min is not UNSET:
                if min is not None and not isinstance(min, (int, float)):
                    raise TypeError(f"min must be numeric or None, got {type(min).__name__}.")
                self._apply_slot_override(addr, "min", min)
            if max is not UNSET:
                if max is not None and not isinstance(max, (int, float)):
                    raise TypeError(f"max must be numeric or None, got {type(max).__name__}.")
                self._apply_slot_override(addr, "max", max)
            if uom is not UNSET:
                if uom is not None and not isinstance(uom, str):
                    raise TypeError(f"uom must be a string or None, got {type(uom).__name__}.")
                self._apply_slot_override(addr, "uom", uom)

        return SlotView(self, addr)

    def _is_system_point(self, addr: int) -> bool:
        return addr in self._system_names and addr not in self._mapped_tags

    def _refuse_system_slot_settings(self, addresses: Iterable[int], **settings: object) -> None:
        """Raise if a setting is given for a system point.  The runtime would ignore it."""
        given = [field_name for field_name, value in settings.items() if value is not UNSET]
        if not given or not self._system_names:
            return
        for addr in addresses:
            system_name = self._system_names.get(addr)
            if system_name is not None and addr not in self._mapped_tags:
                raise ValueError(
                    f"You cannot set {', '.join(given)} on {self.name}[{addr}]. "
                    f"The slot is the system tag 'system.{system_name}'. "
                    f"Use that tag without the setting."
                )

    def _slot_range(
        self,
        start: int,
        end: int,
        *,
        retentive: bool | None = None,
        default: object = UNSET,
    ) -> RangeSlotView:
        if start > end:
            raise ValueError(
                f"slot range start ({start}) must be <= end ({end}) for {self.name} block"
            )
        self._validate_window_bound(start, "Start")
        self._validate_window_bound(end, "End")

        has_config = retentive is not None or default is not UNSET
        if has_config:
            addresses = self._window_addresses(start, end)
            self._refuse_system_slot_settings(
                addresses, retentive=UNSET if retentive is None else retentive
            )
            for addr in addresses:
                if retentive is not None:
                    self._apply_slot_override(addr, "retentive", bool(retentive))
                if default is not UNSET:
                    self._apply_slot_override(addr, "default", default)

        return RangeSlotView(self, start, end)

    def _effective_slot_name(self, addr: int) -> str:
        name = self._slot_field(addr, "name", UNSET)
        if name is not UNSET:
            return name
        mapped = self._mapped_tags.get(addr)
        if mapped is not None:
            return mapped.name
        return self._system_names.get(addr) or self._format_tag_name(addr)

    def _format_tag_name(self, addr: int) -> str:
        if self.address_formatter is None:
            return f"{self.name}{addr}"
        return self.address_formatter(self.name, addr)

    def _is_sparse_address_valid(self, addr: int) -> bool:
        if self.valid_ranges is None:
            return True
        return any(lo <= addr <= hi for lo, hi in self.valid_ranges)

    def _validate_address(self, addr: int) -> None:
        if addr < self.start:
            raise IndexError(
                f"Address {addr} out of range for {self.name} block "
                f"(valid: {self.start}-{self.end})"
            )
        if addr > self.end:
            raise PastBankError(
                f"Address {addr} out of range for {self.name} block "
                f"(valid: {self.start}-{self.end})"
            )
        if not self._is_sparse_address_valid(addr):
            raise IndexError(
                f"{self.name} has no address {addr}. "
                f"Its addresses run from {self.start} to {self.end}, with gaps."
            )

    def _element_or_none(self, addr: int) -> Tag | None:
        """Return the element at *addr*, or ``None`` if *addr* is outside the block.

        A rung condition reads an element outside the block as the type's
        zero (see ``IndirectRef.read_ctx``).
        """
        if addr < self.start or addr > self.end or not self._is_sparse_address_valid(addr):
            return None
        return self._get_tag(addr)

    def _validate_window_bound(self, addr: int, label: str) -> None:
        if addr < self.start or addr > self.end:
            raise IndexError(
                f"{label} address {addr} out of range for {self.name} block "
                f"(valid: {self.start}-{self.end})"
            )

    def _window_addresses(self, start: int, end: int) -> range | tuple[int, ...]:
        if self.valid_ranges is None:
            return range(start, end + 1)

        addresses: set[int] = set()
        for lo, hi in self.valid_ranges:
            if hi < start or lo > end:
                continue
            seg_start = max(start, lo)
            seg_end = min(end, hi)
            addresses.update(range(seg_start, seg_end + 1))
        return tuple(sorted(addresses))

    @overload
    def select(self, start: int, end: int) -> BlockRange: ...

    @overload
    def select(
        self, start: Tag | Expression, end: int | Tag | Expression
    ) -> IndirectBlockRange: ...

    @overload
    def select(self, start: int, end: Tag | Expression) -> IndirectBlockRange: ...

    def select(
        self, start: int | Tag | Any, end: int | Tag | Any
    ) -> BlockRange | IndirectBlockRange:
        """Select an inclusive range of addresses for block operations.

        Both `start` and `end` are **inclusive**: ``DS.select(1, 10)`` yields
        10 tags (1, 2, … 10).  This mirrors the block constructor convention and
        avoids the off-by-one confusion of Python's half-open slices.

        For sparse blocks (`valid_ranges` set), returns only the valid addresses
        within the window — gaps are silently skipped.

        Args:
            start: Start address. ``int`` for a static range; `Tag` or
                `Expression` for a dynamically-resolved range.
            end: End address. ``int`` for a static range; `Tag` or
                `Expression` for a dynamically-resolved range.

        Returns:
            `BlockRange` when both arguments are ``int`` (resolved at
            definition time). `IndirectBlockRange` when either argument is a
            `Tag` or `Expression` (resolved each scan at execution time).

        Raises:
            ValueError: If ``start > end``.
            IndexError: If either bound is outside the block's ``[start, end]``.

        Example:
            ```python
            # Static range
            DS.select(1, 100)              # BlockRange, DS1..DS100

            # Sparse window (Click X bank)
            x.select(1, 21)               # valid tags only: X001..X016, X021

            # Dynamic range (resolved each scan)
            DS.select(start_tag, end_tag)  # IndirectBlockRange

            # Use with bulk instructions:
            fill(0, DS.select(1, 10))
            blockcopy(DS.select(1, 10), DD.select(1, 10))
            search(">=", 100, DS.select(1, 100), result=Found, found=FoundFlag)
            ```
        """

        if isinstance(start, int) and isinstance(end, int):
            if start > end:
                raise ValueError(
                    f"select start ({start}) must be <= end ({end}) for {self.name} block"
                )
            self._validate_window_bound(start, "Start")
            self._validate_window_bound(end, "End")
            return BlockRange(self, start, end)
        else:
            return IndirectBlockRange(self, start, end)

    def map_to(self, target: BlockRange) -> MappingEntry:
        """Create a logical-to-hardware mapping entry.

        Each logical slot is registered as the canonical occupant of its
        hardware address, so ``bank[addr]`` — including an indirect
        ``bank[expr]`` read — returns the logical tag and sees its default.
        This is the block-range counterpart of `Tag.map_to`; without it a
        block-mapped register exists as two disconnected tags and the
        indirect reader sees a blank 0 instead of the configured value.
        """
        from pyrung.core.tag import MappingEntry

        logical_addresses = tuple(self.select(self.start, self.end).addresses)
        hardware_addresses = tuple(target.addresses)
        if len(logical_addresses) <= len(hardware_addresses):
            hw_block = target.block
            for logical_addr, hw_addr in zip(logical_addresses, hardware_addresses, strict=False):
                existing = hw_block._mapped_tags.get(hw_addr)
                slot_tag = self[logical_addr]
                if existing is not None and existing.name != slot_tag.name:
                    # An overlapping claim — leave the incumbent in place and let
                    # TagMap report it as a hardware address conflict.
                    continue
                hw_block._mapped_tags[hw_addr] = slot_tag
                hw_block._slot_names_changed += 1
                note_metadata_edit()
                hw_block._tag_cache.pop(hw_addr, None)
                self._hw_alias[logical_addr] = (hw_block, hw_addr)
                # The slot, for a text compare's window (`text_window_condition`)
                # and a store of several elements (`_store_block`); weak, so the
                # mapping alone does not keep the bank alive.
                object.__setattr__(slot_tag, "_pyrung_hw_slot", (weakref.ref(hw_block), hw_addr))

        return MappingEntry(source=self, target=target)

    def __repr__(self) -> str:
        return f"Block({self.name!r}, {self.type}, {self.start}, {self.end})"


@dataclass(eq=False)
class InputBlock(Block):
    """Factory for creating `InputTag` instances from a physical input memory region.

    `InputBlock` is identical to `Block` except:

    - Indexing returns `LiveInputTag` (not `LiveTag`), so elements have `.immediate`.
    - Always non-retentive — physical inputs do not survive power cycles.

    Use `InputBlock` when the tags represent real hardware inputs (sensors,
    switches, etc.). In simulation, values are supplied via `runner.patch()` or
    `runner.force()` during the *Read Inputs* scan phase.

    Example:
        ```python
        X = InputBlock("X", TagType.BOOL, 1, 16)
        X[1]           # → LiveInputTag("X1", BOOL)
        X[1].immediate # → ImmediateRef: immediate I/O on a CLICK
        X.select(1, 8) # → BlockRange for bulk operations
        ```
    """

    def __init__(
        self,
        name: str,
        type: TagType,
        start: int,
        end: int,
        valid_ranges: tuple[tuple[int, int], ...] | None = None,
        address_formatter: Callable[[str, int], str] | None = None,
        default_factory: Callable[[int], Any] | None = None,
    ):
        super().__init__(
            name=name,
            type=type,
            start=start,
            end=end,
            retentive=False,
            valid_ranges=valid_ranges,
            address_formatter=address_formatter,
            default_factory=default_factory,
        )

    @overload
    def __getitem__(self, key: int) -> LiveInputTag: ...

    @overload
    def __getitem__(self, key: slice) -> Never: ...

    @overload
    def __getitem__(self, key: Tag) -> IndirectRef: ...

    @overload
    def __getitem__(self, key: Expression) -> IndirectExprRef: ...

    @overload
    def __getitem__(self, key: object) -> LiveInputTag | IndirectRef | IndirectExprRef: ...

    def __getitem__(
        self, key: int | slice | Tag | Any
    ) -> LiveInputTag | IndirectRef | IndirectExprRef:
        return cast(LiveInputTag | IndirectRef | IndirectExprRef, super().__getitem__(key))

    def _new_tag_for_slot(
        self,
        addr: int,
        *,
        retentive: bool,
        default: Any,
        comment: str,
        choices: ChoiceMap | None,
        readonly: bool,
        external: bool,
        final: bool,
        public: bool,
        physical: Physical | None = None,
        link: str | None = None,
        min: int | float | None = None,
        max: int | float | None = None,
        uom: str | None = None,
        comment_extra: str = "",
    ) -> LiveInputTag:
        tag = LiveInputTag(
            name=self._effective_slot_name(addr),
            type=self.type,
            retentive=retentive,
            default=default,
            comment=comment,
            comment_extra=comment_extra,
            choices=choices,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
            physical=physical,
            link=link,
            min=min,
            max=max,
            uom=uom,
        )
        return cast(LiveInputTag, self._annotate_tag(tag, addr))

    def _get_tag(self, addr: int) -> LiveInputTag:
        return cast(LiveInputTag, super()._get_tag(addr))


@dataclass(eq=False)
class OutputBlock(Block):
    """Factory for creating `OutputTag` instances from a physical output memory region.

    `OutputBlock` is identical to `Block` except:

    - Indexing returns `LiveOutputTag` (not `LiveTag`), so elements have `.immediate`.
    - Always non-retentive — physical outputs do not survive power cycles.

    Writes to `OutputTag` elements are immediately visible to subsequent rungs
    within the same scan (standard PLC behavior). The actual hardware write
    happens at the *Write Outputs* scan phase (phase 6).

    Example:
        ```python
        Y = OutputBlock("Y", TagType.BOOL, 1, 16)
        Y[1]           # → LiveOutputTag("Y1", BOOL)
        Y[1].immediate # → ImmediateRef: immediate I/O on a CLICK
        Y.select(1, 8) # → BlockRange for bulk operations
        ```
    """

    def __init__(
        self,
        name: str,
        type: TagType,
        start: int,
        end: int,
        valid_ranges: tuple[tuple[int, int], ...] | None = None,
        address_formatter: Callable[[str, int], str] | None = None,
        default_factory: Callable[[int], Any] | None = None,
    ):
        super().__init__(
            name=name,
            type=type,
            start=start,
            end=end,
            retentive=False,
            valid_ranges=valid_ranges,
            address_formatter=address_formatter,
            default_factory=default_factory,
        )

    @overload
    def __getitem__(self, key: int) -> LiveOutputTag: ...

    @overload
    def __getitem__(self, key: slice) -> Never: ...

    @overload
    def __getitem__(self, key: Tag) -> IndirectRef: ...

    @overload
    def __getitem__(self, key: Expression) -> IndirectExprRef: ...

    @overload
    def __getitem__(self, key: object) -> LiveOutputTag | IndirectRef | IndirectExprRef: ...

    def __getitem__(
        self, key: int | slice | Tag | Any
    ) -> LiveOutputTag | IndirectRef | IndirectExprRef:
        return cast(LiveOutputTag | IndirectRef | IndirectExprRef, super().__getitem__(key))

    def _new_tag_for_slot(
        self,
        addr: int,
        *,
        retentive: bool,
        default: Any,
        comment: str,
        choices: ChoiceMap | None,
        readonly: bool,
        external: bool,
        final: bool,
        public: bool,
        physical: Physical | None = None,
        link: str | None = None,
        min: int | float | None = None,
        max: int | float | None = None,
        uom: str | None = None,
        comment_extra: str = "",
    ) -> LiveOutputTag:
        tag = LiveOutputTag(
            name=self._effective_slot_name(addr),
            type=self.type,
            retentive=retentive,
            default=default,
            comment=comment,
            comment_extra=comment_extra,
            choices=choices,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
            physical=physical,
            link=link,
            min=min,
            max=max,
            uom=uom,
        )
        return cast(LiveOutputTag, self._annotate_tag(tag, addr))

    def _get_tag(self, addr: int) -> LiveOutputTag:
        return cast(LiveOutputTag, super()._get_tag(addr))


@dataclass(frozen=True)
class BlockRange:
    """Contiguous range of addresses for block operations.

    Attributes:
        block: Source Block.
        start: Starting address (inclusive).
        end: Ending address (inclusive).
    """

    block: Block
    start: int
    end: int
    reverse_order: bool = False

    @property
    def addresses(self) -> range | tuple[int, ...]:
        """Return addresses in this block window, filtered by block rules."""
        addresses = self.block._window_addresses(self.start, self.end)
        if not self.reverse_order:
            return addresses
        if isinstance(addresses, range):
            return range(addresses.stop - 1, addresses.start - 1, -1)
        return tuple(reversed(addresses))

    def tags(self) -> list[Tag]:
        """Return list of Tag objects for all addresses in this block."""
        return [self.block._get_tag(addr) for addr in self.addresses]

    def reverse(self) -> BlockRange:
        """Return this same window with address iteration reversed."""
        return BlockRange(self.block, self.start, self.end, not self.reverse_order)

    def sum(self) -> SumExpr:
        """Return a SumExpr that evaluates to the sum of all tag values in this range."""
        from pyrung.core.expression import SumExpr

        return SumExpr(self)

    def max(self) -> RangeAggregateExpr:
        """Return an expression for the largest tag value in this range (CLICK ``MAX``)."""
        from pyrung.core.expression import RangeAggregateExpr

        return RangeAggregateExpr("max", self)

    def min(self) -> RangeAggregateExpr:
        """Return an expression for the smallest tag value in this range (CLICK ``MIN``)."""
        from pyrung.core.expression import RangeAggregateExpr

        return RangeAggregateExpr("min", self)

    def median(self) -> RangeAggregateExpr:
        """Return an expression for the median tag value in this range (CLICK ``MDN``).

        An even count gives the mean of the two middle values; for an integer
        range that mean is truncated toward zero, as on a CLICK.
        """
        from pyrung.core.expression import RangeAggregateExpr

        return RangeAggregateExpr("median", self)

    def mean(self) -> RangeAggregateExpr:
        """Return an expression for the mean of the tag values in this range (CLICK ``AVG``)."""
        from pyrung.core.expression import RangeAggregateExpr

        return RangeAggregateExpr("mean", self)

    def __len__(self) -> int:
        return len(self.addresses)

    def __iter__(self) -> Iterator[Tag]:
        """Iterate over Tags in this block."""
        for addr in self.addresses:
            yield self.block._get_tag(addr)

    def __eq__(self, other: object) -> RangeComparison:  # ty: ignore[invalid-method-override]
        """Create equality comparison for search."""
        return RangeComparison(self, "==", other)

    def __ne__(self, other: object) -> RangeComparison:  # ty: ignore[invalid-method-override]
        """Create inequality comparison for search."""
        return RangeComparison(self, "!=", other)

    def __lt__(self, other: Any) -> RangeComparison:
        """Create less-than comparison for search."""
        return RangeComparison(self, "<", other)

    def __le__(self, other: Any) -> RangeComparison:
        """Create less-than-or-equal comparison for search."""
        return RangeComparison(self, "<=", other)

    def __gt__(self, other: Any) -> RangeComparison:
        """Create greater-than comparison for search."""
        return RangeComparison(self, ">", other)

    def __ge__(self, other: Any) -> RangeComparison:
        """Create greater-than-or-equal comparison for search."""
        return RangeComparison(self, ">=", other)

    def __hash__(self) -> int:
        return hash((id(self.block), self.start, self.end, self.reverse_order))

    def __repr__(self) -> str:
        return f"BlockRange({self.block.name}[{self.start}:{self.end}])"


@dataclass(frozen=True)
class IndirectBlockRange:
    """Memory block with runtime-resolved bounds.

    Wraps a Block with start/end that may be Tags or Expressions,
    resolved at scan time.

    Attributes:
        block: Source Block.
        start_expr: Start address (int, Tag, or Expression).
        end_expr: End address (int, Tag, or Expression).
    """

    block: Block
    start_expr: int | Tag | Any
    end_expr: int | Tag | Any
    reverse_order: bool = False

    def __post_init__(self) -> None:
        _check_range_bound(self.block, self.start_expr, "start")
        _check_range_bound(self.block, self.end_expr, "end")

    def resolve_ctx(self, ctx: ScanContext | ConditionView) -> BlockRange:
        """Resolve expressions to concrete BlockRange using ScanContext.

        Raises:
            IndexError: If a bound is outside the block, or the start is past the end.
                An instruction sets the address-error flag for either and writes nothing.
        """
        start = self._resolve_one(self.start_expr, ctx)
        end = self._resolve_one(self.end_expr, ctx)
        if start > end:
            raise IndexError(
                f"Window {start}..{end} of the {self.block.name} block starts past its end"
            )
        resolved = self.block.select(start, end)
        if not isinstance(resolved, BlockRange):
            raise TypeError("Resolved indirect block range did not produce BlockRange")
        return resolved.reverse() if self.reverse_order else resolved

    def reverse(self) -> IndirectBlockRange:
        """Return this same dynamic window with address iteration reversed."""
        return IndirectBlockRange(
            block=self.block,
            start_expr=self.start_expr,
            end_expr=self.end_expr,
            reverse_order=not self.reverse_order,
        )

    def __eq__(self, other: object) -> RangeComparison:  # ty: ignore[invalid-method-override]
        """Create equality comparison for search."""
        return RangeComparison(self, "==", other)

    def __ne__(self, other: object) -> RangeComparison:  # ty: ignore[invalid-method-override]
        """Create inequality comparison for search."""
        return RangeComparison(self, "!=", other)

    def __lt__(self, other: Any) -> RangeComparison:
        """Create less-than comparison for search."""
        return RangeComparison(self, "<", other)

    def __le__(self, other: Any) -> RangeComparison:
        """Create less-than-or-equal comparison for search."""
        return RangeComparison(self, "<=", other)

    def __gt__(self, other: Any) -> RangeComparison:
        """Create greater-than comparison for search."""
        return RangeComparison(self, ">", other)

    def __ge__(self, other: Any) -> RangeComparison:
        """Create greater-than-or-equal comparison for search."""
        return RangeComparison(self, ">=", other)

    def __hash__(self) -> int:
        return hash((id(self.block), self.reverse_order))

    @staticmethod
    def _resolve_one(expr: int | Tag | Any, ctx: ScanContext | ConditionView) -> int:
        from pyrung.core.expression import Expression

        if isinstance(expr, int):
            return expr
        if isinstance(expr, Expression):
            return int(expr.evaluate(ctx))
        if isinstance(expr, Tag):
            return int(ctx.get_tag(expr.name, expr.default))
        raise TypeError(f"Cannot resolve {type(expr).__name__} to address")


@dataclass(frozen=True)
class RangeComparison:
    """Comparison expression over a block range, used by ``search()``.

    Created by applying a comparison operator to a ``.select()`` result::

        DS.select(1, 100) >= 100   # RangeComparison(range, ">=", 100)
        Txt.select(1, 50) == "A"   # RangeComparison(range, "==", "A")
    """

    search_range: BlockRange | IndirectBlockRange
    operator: str
    value: Any

    def __post_init__(self) -> None:
        from pyrung.core.condition import refuse_char_text

        refuse_char_text(self.search_range, self.value, orders=self.operator not in ("==", "!="))


#: Tag types a pointer may have: a pointer holds an address, an integer.
POINTER_TAG_TYPES = frozenset({TagType.INT, TagType.DINT})


def _check_pointer_tag(block: Block, pointer: Any) -> None:
    """Refuse a pointer tag that is not an Int or Dint (``DS[R]`` with R a Real)."""
    tag_type = getattr(pointer, "type", None)
    if tag_type is None or tag_type in POINTER_TAG_TYPES:
        return
    raise TypeError(
        f"Pointer {getattr(pointer, 'name', pointer)!r} into block {block.name!r} is "
        f"{tag_type.name}; a pointer must be an Int or Dint tag."
    )


def _check_pointer_expression(block: Block, expr: Any, what: str = "Index expression") -> None:
    """Refuse an index expression that is not integer-valued (``DS[R + 1]``, ``DS[I / 2]``)."""
    from pyrung.core.expression import format_expr, is_integer_index

    if is_integer_index(expr):
        return
    raise TypeError(
        f"{what} {format_expr(expr)!r} into block {block.name!r} is not integer-valued; "
        "an index expression may use only Int or Dint tags, integer constants and "
        "integer operators ('//', not '/'; no '**' or math function)."
    )


def _check_range_bound(block: Block, bound: Any, which: str) -> None:
    """Refuse a ``select()`` bound that is not an int, an Int/Dint tag or an index expression."""
    from pyrung.core.expression import Expression

    if isinstance(bound, int):
        return
    if isinstance(bound, Expression):
        _check_pointer_expression(block, bound, f"select() {which} bound")
        return
    if isinstance(bound, Tag):
        if bound.type in POINTER_TAG_TYPES:
            return
        raise TypeError(
            f"select() {which} bound {bound.name!r} into block {block.name!r} is "
            f"{bound.type.name}; a bound must be an int or an Int or Dint tag."
        )
    raise TypeError(
        f"select() {which} bound into block {block.name!r} is a {type(bound).__name__}; "
        "a bound must be an int, an Int or Dint tag or an integer index expression."
    )


class _PointerOperators:
    """Refuses each operator on a pointer except a comparison."""


def _pointer_operator(name: str) -> Callable[..., Any]:
    def method(self: _PointerOperators, *operands: Any) -> Any:
        from pyrung.core.expression import Expression

        # Expression wraps each operand, and wrapping the pointer raises the refusal.
        return getattr(Expression, name)(self, *operands)

    return method


# A loop adds these methods so that a type checker still reports ``DS[Ptr] + 1``.
for _name in (
    "add sub mul truediv floordiv mod pow and or xor lshift rshift "
    "radd rsub rmul rtruediv rfloordiv rmod rpow rand ror rxor rlshift rrshift "
    "neg pos abs invert"
).split():
    setattr(_PointerOperators, f"__{_name}__", _pointer_operator(f"__{_name}__"))
del _name


@dataclass(frozen=True)
class IndirectRef(_PointerOperators):
    """Tag with runtime-resolved address via pointer.

    IndirectRef wraps a Block and pointer Tag. The actual
    address is resolved from the pointer's value at scan time.

    Attributes:
        block: Block to index into.
        pointer: Tag whose value determines the address.
    """

    block: Block
    pointer: Tag

    def __post_init__(self) -> None:
        _check_pointer_tag(self.block, self.pointer)

    def resolve(self, state: SystemState) -> Tag:
        """Resolve pointer value to concrete Tag.

        Args:
            state: Current system state to read pointer value from.

        Returns:
            Concrete Tag at the resolved address.

        Raises:
            IndexError: If resolved address is out of range.
        """
        ptr_value = state.tags.get(self.pointer.name, self.pointer.default)
        self.block._validate_address(ptr_value)
        return self.block._get_tag(ptr_value)

    def resolve_ctx(self, ctx: ScanContext | ConditionView) -> Tag:
        """Resolve pointer value to concrete Tag using ScanContext.

        Args:
            ctx: ScanContext to read pointer value from.

        Returns:
            Concrete Tag at the resolved address.

        Raises:
            IndexError: If resolved address is out of range (``PastBankError``
                past the end of the block).
        """
        ptr_value = ctx.get_tag(self.pointer.name, self.pointer.default)
        self.block._validate_address(ptr_value)
        return self.block._get_tag(ptr_value)

    def address_ctx(self, ctx: ScanContext | ConditionView) -> int:
        """Return the address that the pointer holds this scan."""
        return int(ctx.get_tag(self.pointer.name, self.pointer.default))

    def read_ctx(self, ctx: ScanContext | ConditionView) -> Any:
        """Return the element's value as a rung condition reads it.

        An address outside the block reads as the type's zero (``0``,
        ``0.0``, ``False``) with no fault flag.  A condition never stops the
        scan.  Instructions resolve through ``resolve_ctx`` instead.  Below the
        block they set the address-error flag.  Past the block they read the type's
        zero and drop a write, with no flag (``PastBankError``).
        """
        tag = self.block._element_or_none(self.address_ctx(ctx))
        if tag is None:
            return self.block._type_default()
        return ctx.get_tag(tag.name, tag.default)

    def __eq__(self, other: object) -> Condition:  # ty: ignore[invalid-method-override]
        """Create equality comparison condition."""
        from pyrung.core.condition import IndirectCompareEq

        return IndirectCompareEq(self, other)

    def __ne__(self, other: object) -> Condition:  # ty: ignore[invalid-method-override]
        """Create inequality comparison condition."""
        from pyrung.core.condition import IndirectCompareNe

        return IndirectCompareNe(self, other)

    def __lt__(self, other: Any) -> IndirectCompareLt:
        """Create less-than comparison condition."""
        from pyrung.core.condition import IndirectCompareLt

        return IndirectCompareLt(self, other)

    def __le__(self, other: Any) -> IndirectCompareLe:
        """Create less-than-or-equal comparison condition."""
        from pyrung.core.condition import IndirectCompareLe

        return IndirectCompareLe(self, other)

    def __gt__(self, other: Any) -> IndirectCompareGt:
        """Create greater-than comparison condition."""
        from pyrung.core.condition import IndirectCompareGt

        return IndirectCompareGt(self, other)

    def __ge__(self, other: Any) -> IndirectCompareGe:
        """Create greater-than-or-equal comparison condition."""
        from pyrung.core.condition import IndirectCompareGe

        return IndirectCompareGe(self, other)

    def __hash__(self) -> int:
        return hash((id(self.block), self.pointer.name))

    def __repr__(self) -> str:
        return f"IndirectRef({self.block.name}[{self.pointer.name}])"


@dataclass(frozen=True)
class IndirectExprRef(_PointerOperators):
    """Tag with runtime-resolved address via expression.

    IndirectExprRef wraps a Block and an Expression. The actual
    address is computed from the expression at scan time.

    This enables pointer arithmetic like DS[idx + 1] where idx is a Tag.

    Attributes:
        block: Block to index into.
        expr: Expression whose value determines the address.
    """

    block: Block
    expr: Any  # Expression type - use Any to avoid circular import

    def __post_init__(self) -> None:
        _check_pointer_expression(self.block, self.expr)

    def resolve_ctx(self, ctx: ScanContext | ConditionView) -> Tag:
        """Resolve expression value to concrete Tag using ScanContext.

        Args:
            ctx: ScanContext to evaluate expression against.

        Returns:
            Concrete Tag at the computed address.

        Raises:
            IndexError: If resolved address is out of range (``PastBankError``
                past the end of the block).
        """
        value = self.expr.evaluate(ctx)
        if value != value or value in (float("inf"), float("-inf")):
            # In a Math an integer step past 2 ** 53 is a double, so the address
            # can be +/-Inf or NaN (``lsh(P1, 2000)``): no element, an address
            # outside the block, as one below it (the address error, nothing
            # written).
            raise IndexError(f"Address {value} out of range for {self.block.name} block")
        addr = int(value)
        self.block._validate_address(addr)
        return self.block._get_tag(addr)

    def address_ctx(self, ctx: ScanContext | ConditionView) -> int:
        """Return the address that the expression gives this scan."""
        return int(self.expr.evaluate(ctx))

    def read_ctx(self, ctx: ScanContext | ConditionView) -> Any:
        """Return the element's value as a rung condition reads it.

        This works as ``IndirectRef.read_ctx`` does.
        """
        tag = self.block._element_or_none(self.address_ctx(ctx))
        if tag is None:
            return self.block._type_default()
        return ctx.get_tag(tag.name, tag.default)

    # These comparisons build the same conditions as ``IndirectRef``'s.  Without
    # them, ``DS[idx + 1] == 5`` fell back to the dataclass ``__eq__`` and
    # produced a plain ``bool``.

    def __eq__(self, other: object) -> Condition:  # ty: ignore[invalid-method-override]
        """Create equality comparison condition."""
        from pyrung.core.condition import IndirectCompareEq

        return IndirectCompareEq(self, other)

    def __ne__(self, other: object) -> Condition:  # ty: ignore[invalid-method-override]
        """Create inequality comparison condition."""
        from pyrung.core.condition import IndirectCompareNe

        return IndirectCompareNe(self, other)

    def __lt__(self, other: Any) -> IndirectCompareLt:
        """Create less-than comparison condition."""
        from pyrung.core.condition import IndirectCompareLt

        return IndirectCompareLt(self, other)

    def __le__(self, other: Any) -> IndirectCompareLe:
        """Create less-than-or-equal comparison condition."""
        from pyrung.core.condition import IndirectCompareLe

        return IndirectCompareLe(self, other)

    def __gt__(self, other: Any) -> IndirectCompareGt:
        """Create greater-than comparison condition."""
        from pyrung.core.condition import IndirectCompareGt

        return IndirectCompareGt(self, other)

    def __ge__(self, other: Any) -> IndirectCompareGe:
        """Create greater-than-or-equal comparison condition."""
        from pyrung.core.condition import IndirectCompareGe

        return IndirectCompareGe(self, other)

    def __repr__(self) -> str:
        return f"IndirectExprRef({self.block.name}[{self.expr}])"


# ---------------------------------------------------------------------------
# Typed block convenience constructors
# ---------------------------------------------------------------------------


class _TypedBlockBase(Block):
    """Base for typed block convenience constructors.

    Mirrors the scalar tag pattern: type is baked into the class,
    name is inferred from the assignment target when omitted.
    """

    _block_type: TagType
    _default_retentive: bool

    def __init__(
        self,
        start: int,
        end: int,
        *,
        name: str | None = None,
        retentive: bool | None = None,
        valid_ranges: tuple[tuple[int, int], ...] | None = None,
        address_formatter: Callable[[str, int], str] | None = None,
        default_factory: Callable[[int], Any] | None = None,
        comment_extra: str = "",
    ):
        import sys

        from pyrung.core._naming import _resolve_name

        name = _resolve_name(type(self).__name__, name, sys._getframe(1))
        if retentive is None:
            retentive = self._default_retentive and default_factory is None
        super().__init__(
            name=name,
            type=self._block_type,
            start=start,
            end=end,
            retentive=retentive,
            valid_ranges=valid_ranges,
            address_formatter=address_formatter,
            default_factory=default_factory,
            comment_extra=comment_extra,
        )


class BoolBlock(_TypedBlockBase):
    _block_type = TagType.BOOL
    _default_retentive = False


class IntBlock(_TypedBlockBase):
    _block_type = TagType.INT
    _default_retentive = True


class DintBlock(_TypedBlockBase):
    _block_type = TagType.DINT
    _default_retentive = True


class RealBlock(_TypedBlockBase):
    _block_type = TagType.REAL
    _default_retentive = True


class WordBlock(_TypedBlockBase):
    _block_type = TagType.WORD
    _default_retentive = True


class CharBlock(_TypedBlockBase):
    _block_type = TagType.CHAR
    _default_retentive = True
