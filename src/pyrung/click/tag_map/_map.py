"""Automatically generated module split."""

from __future__ import annotations

import re
import warnings
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from pyclickplc.addresses import (
    AddressRecord,
    format_address_display,
    get_addr_key,
    parse_address,
)
from pyclickplc.validation import validate_nickname

from pyrung.click.system_mappings import SYSTEM_CLICK_SLOTS
from pyrung.core import Block, BlockRange, Tag
from pyrung.core.storage import BLANK_CHAR, store_char
from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME
from pyrung.core.tag import MappingEntry, note_metadata_edit

from ._errors import SkippedAddressesWarning, skipped_addresses_text
from ._nickname_io import (
    _PLAIN_DATA_BANKS,
    tag_map_from_nickname_file,
    write_tag_map_to_nickname_file,
)
from ._parsers import (
    _tag_type_for_memory_type,
)
from ._types import (
    MappedSlot,
    OwnerInfo,
    StructuredImport,
    SystemRowSettings,
    _BlockEntry,
    _TagEntry,
)

if TYPE_CHECKING:
    from pyrung.click.profile import HardwareProfile
    from pyrung.click.validation import ClickValidationReport, ValidationMode
    from pyrung.core import PLC
    from pyrung.core.program import Program
    from pyrung.core.state import SystemState

_RESERVED_SYSTEM_HARDWARE_KEYS: frozenset[int] = frozenset(
    get_addr_key(*parse_address(slot.hardware.name)) for slot in SYSTEM_CLICK_SLOTS
)

_BLOCK_SLOT_OWNER_RE = re.compile(r"^block slot (?P<block_name>.+)\[(?P<addr>[0-9]+)\]$")


def unmapped_tag_text(name: str) -> str:
    """Return the message for a tag that has no CLICK address."""
    return f"Tag {name!r} is not mapped to a CLICK address. Map it in your TagMap."


def _is_blank(value: Any) -> bool:
    return not value or value == BLANK_CHAR


def _read_dump(path: str | Path) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Return the values of a CLICK data dump and the TXT addresses that cannot be read."""
    from pyclickplc import PlcDataReadError, read_plc_data

    try:
        return read_plc_data(path), ()
    except PlcDataReadError as exc:
        return exc.values, exc.addresses
    except ValueError as exc:
        raise ValueError(f"Cannot load snapshot: {exc}") from exc


def _warn_of_skipped(path: str | Path, skipped: tuple[str, ...], *, left_at: str) -> None:
    if skipped:
        text = skipped_addresses_text(skipped, Path(path).name, left_at=left_at)
        # The warning points at the caller of the public method that calls this.
        warnings.warn(SkippedAddressesWarning(text, skipped), stacklevel=3)


class TagMap:
    """Maps logical Tags and Blocks to Click hardware addresses.

    `TagMap` is the pivot of the Click dialect.  It links semantic tags (which
    have no hardware knowledge) to concrete Click addresses, and drives
    nickname file round-trips and validation.

    **Constructing from a dict** — map individual tags and entire blocks:

    .. code-block:: python

        from pyrung.click import ClickBlocks, TagMap

        x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

        mapping = TagMap({
            StartButton:  x[1],              # Tag → Tag (BOOL → X001)
            Motor:        y[1],              # Tag → Tag (BOOL → Y001)
            Alarms:       c.select(1, 100),  # Block → BlockRange
            Speed:        ds[1],             # Tag → Tag (INT → DS1)
        })

    **From a Click nickname CSV file:**

    .. code-block:: python

        mapping = TagMap.from_nickname_file("project.csv")

    **Exporting back to CSV:**

    .. code-block:: python

        mapping.to_nickname_file("project.csv")

    **Validating a program:**

    .. code-block:: python

        report = mapping.validate(logic, mode="warn")
        print(report.summary())

    **Resolving a logical tag to its hardware address:**

    .. code-block:: python

        mapping.resolve(Speed)              # "DS1"
        mapping.resolve(Alarms, index=5)   # "C5"

    Type compatibility is validated at construction time — mapping a BOOL tag
    to a DS address (INT) raises ``ValueError``.  Hardware address conflicts
    (two logical tags mapped to the same Click address) also raise
    ``ValueError``.

    Args:
        mappings: ``dict[Tag | Block, Tag | BlockRange]``,
            ``Iterable[MappingEntry]``, or ``None`` for an empty map.
        include_system: Whether to include built-in system tag mappings
            (SC/SD points). Default ``True``.
    """

    def __init__(
        self,
        mappings: dict[Tag | Block, Tag | BlockRange] | Iterable[MappingEntry] | None = None,
        *,
        include_system: bool = True,
    ):
        normalized = self._normalize_mappings(mappings)
        self._include_system = include_system
        self._mapped_slots_cache: tuple[MappedSlot, ...] | None = None

        self._tag_entries: list[_TagEntry] = []
        self._block_entries: list[_BlockEntry] = []
        self._entries: list[_TagEntry | _BlockEntry] = []
        self._system_tag_entries: list[_TagEntry] = []
        self._tag_forward: dict[str, _TagEntry] = {}
        self._system_tag_forward: dict[str, _TagEntry] = {}
        self._system_alias_forward: dict[str, _TagEntry] = {}
        self._system_read_only: dict[str, bool] = {}
        self._block_lookup: dict[int, _BlockEntry] = {}
        self._block_by_name: dict[str, _BlockEntry] = {}
        self._user_logical_name_owners: dict[str, str] = {}
        self._block_slot_forward_by_id: dict[int, Tag] = {}
        self._block_slot_forward_by_name: dict[str, Tag] = {}
        self._warnings: tuple[str, ...] = ()
        self._structures: tuple[StructuredImport, ...] = ()
        self._structure_by_name: dict[str, StructuredImport] = {}
        self._structure_warnings: tuple[str, ...] = ()
        self._named_array_spans: dict[str, tuple[str, int, int]] = {}
        self._source_rows: dict[tuple[str, int], AddressRecord] = {}
        # The nickname file that from_nickname_file read, or None.
        self._source_path: str | None = None
        self._source_unmapped_defaults: dict[tuple[str, int], object] = {}
        self._source_unmapped_retentive: dict[tuple[str, int], bool] = {}
        self._source_unmapped_comments: dict[tuple[str, int], str] = {}
        # The settings of each row at an SC or SD address that a system tag holds.
        self._source_system_rows: dict[tuple[str, int], SystemRowSettings] = {}

        used_hardware: dict[int, str] = {}
        used_hardware_logical: dict[int, str] = {}

        for mapping in normalized:
            source = mapping.source
            target = mapping.target

            if isinstance(source, Tag) and isinstance(target, Tag):
                self._reject_reserved_system_name(source.name)
                self._validate_tag_mapping(source, target)
                self._register_user_logical_name(
                    source.name, owner=f"standalone logical tag {source.name!r}"
                )

                memory_type, address = self._parse_hardware_tag(target)
                self._claim_hardware_address(
                    get_addr_key(memory_type, address),
                    owner=f"tag {source.name!r}",
                    logical_name=source.name,
                    used_hardware=used_hardware,
                    used_hardware_logical=used_hardware_logical,
                )

                entry = _TagEntry(logical=source, hardware=target)
                self._tag_entries.append(entry)
                self._entries.append(entry)
                self._tag_forward[source.name] = entry
                continue

            if isinstance(source, Block) and isinstance(target, BlockRange):
                block_id = id(source)
                if block_id in self._block_lookup:
                    raise ValueError(f"Logical block {source.name!r} is already mapped.")

                block_entry = self._build_block_entry(source, target)
                if len(block_entry.logical_addresses) > len(block_entry.hardware_addresses):
                    raise ValueError(
                        f"Block {source.name!r} has {len(block_entry.logical_addresses)} "
                        "slots, but the CLICK range it maps to has "
                        f"{len(block_entry.hardware_addresses)}. Map it to a range with at least "
                        f"{len(block_entry.logical_addresses)} addresses."
                    )

                self._validate_block_mapping(block_entry)

                for logical_addr, hardware_addr in block_entry.logical_to_hardware.items():
                    logical_slot = source._tag_at(logical_addr)
                    self._reject_reserved_system_name(logical_slot.name)
                    self._register_user_logical_name(
                        logical_slot.name,
                        owner=f"block slot {source.name}[{logical_addr}]",
                    )
                    memory_type, _ = self._parse_hardware_tag(
                        block_entry.hardware.block._tag_at(hardware_addr)
                    )
                    self._claim_hardware_address(
                        get_addr_key(memory_type, hardware_addr),
                        owner=f"block {source.name!r}",
                        logical_name=logical_slot.name,
                        used_hardware=used_hardware,
                        used_hardware_logical=used_hardware_logical,
                    )

                self._block_entries.append(block_entry)
                self._entries.append(block_entry)
                self._block_lookup[block_id] = block_entry
                self._block_by_name[source.name] = block_entry
                for logical_addr, hardware_addr in block_entry.logical_to_hardware.items():
                    logical_slot = source._tag_at(logical_addr)
                    hardware_slot = block_entry.hardware.block._tag_at(hardware_addr)
                    self._block_slot_forward_by_id[id(logical_slot)] = hardware_slot
                    self._block_slot_forward_by_name[logical_slot.name] = hardware_slot
                continue

            raise ValueError(
                f"Cannot map {type(source).__name__} to {type(target).__name__}. "
                "Map a tag to a tag, or a block to a block range."
            )

        if self._include_system:
            for slot in SYSTEM_CLICK_SLOTS:
                memory_type, address = self._parse_hardware_tag(slot.hardware)
                self._claim_hardware_address(
                    get_addr_key(memory_type, address),
                    owner=f"system tag {slot.logical.name!r}",
                    logical_name=slot.logical.name,
                    used_hardware=used_hardware,
                    used_hardware_logical=used_hardware_logical,
                    compatible_logical_names={slot.logical.name, slot.click_nickname},
                )
                entry = _TagEntry(logical=slot.logical, hardware=slot.hardware)
                self._system_tag_entries.append(entry)
                self._system_tag_forward[slot.logical.name] = entry
                self._system_alias_forward[slot.click_nickname] = entry
                self._system_read_only[slot.logical.name] = slot.read_only

        self._stamp_input_externals()
        note_metadata_edit()
        self._populate_programmatic_structures()
        self._freeze_entries()
        self._refresh_nickname_validation()

    @classmethod
    def from_nickname_file(
        cls,
        path: str | Path,
        *,
        mode: Literal["warn", "strict"] = "warn",
    ) -> TagMap:
        """Build a `TagMap` from a Click nickname CSV file."""
        return tag_map_from_nickname_file(
            cls,
            path,
            mode=mode,
            reserved_system_hardware_keys=_RESERVED_SYSTEM_HARDWARE_KEYS,
        )

    def to_nickname_file(
        self,
        path: str | Path,
        *,
        blocks: Iterable[Any] | None = None,
        base: str | Path | None = None,
        base_export: str | Path | None = None,
    ) -> int:
        """Write this mapping to a Click nickname CSV file and return the number of rows.

        *base* is the path of the nickname file that you imported. *base_export* is the path
        of the file that this program wrote right after the import, before any edit. Pass
        both, and each cell of the export holds *base*'s text unless your code changed that
        cell since then. An export with no edits writes the same rows as *base*.
        """
        return write_tag_map_to_nickname_file(
            self, path, blocks=blocks, base=base, base_export=base_export
        )

    def resolve(self, source: Tag | Block | str, index: int | None = None) -> str:
        """Resolve a logical source to a hardware address string."""
        if isinstance(source, str):
            if index is not None:
                raise TypeError(
                    "resolve() takes no index for a single tag. Pass an index only with a Block."
                )
            entry = self._tag_forward.get(source)
            if entry is None:
                entry = self._system_tag_forward.get(source)
            if entry is None:
                entry = self._system_alias_forward.get(source)
            if entry is None:
                raise KeyError(unmapped_tag_text(source))
            return self._hardware_address_name(entry.hardware)

        if isinstance(source, Tag):
            if index is not None:
                raise TypeError(
                    "resolve() takes no index for a single tag. Pass an index only with a Block."
                )
            entry = self._tag_forward.get(source.name)
            if entry is None:
                entry = self._system_tag_forward.get(source.name)
            if entry is None:
                hardware = self._block_slot_forward_by_id.get(id(source))
                if hardware is not None:
                    return self._hardware_address_name(hardware)
                hardware = self._block_slot_forward_by_name.get(source.name)
                if hardware is not None:
                    return self._hardware_address_name(hardware)
                raise KeyError(unmapped_tag_text(source.name))
            return self._hardware_address_name(entry.hardware)

        if isinstance(source, Block):
            if index is None:
                raise TypeError("Block resolution requires an index.")
            if not isinstance(index, int):
                raise TypeError("Block index must be int.")

            entry = self._block_lookup.get(id(source))
            if entry is None:
                raise KeyError(f"No mapping for block {source.name!r}.")
            hardware_addr = entry.logical_to_hardware.get(index)
            if hardware_addr is None:
                raise IndexError(f"Logical index {index} out of range for block {source.name!r}.")
            return self._hardware_address_name(entry.hardware.block._tag_at(hardware_addr))

        raise TypeError("resolve source must be Tag, Block, or str.")

    def _offset_for(self, block: Block) -> int:
        """Return affine offset for a mapped block."""
        entry = self._block_lookup.get(id(block))
        if entry is None:
            raise KeyError(f"No mapping for block {block.name!r}.")
        if not entry.logical_addresses:
            raise ValueError(f"Block {block.name!r} has no mapped slots.")

        offsets = {
            hardware_addr - logical_addr
            for logical_addr, hardware_addr in zip(
                entry.logical_addresses, entry.hardware_addresses, strict=True
            )
        }
        if len(offsets) != 1:
            raise ValueError(f"Block {block.name!r} does not have an affine mapping.")
        return next(iter(offsets))

    def tags(self) -> tuple[_TagEntry, ...]:
        return self._tag_entries_tuple

    def blocks(self) -> tuple[_BlockEntry, ...]:
        return self._block_entries_tuple

    def _block_entry_by_name(self, name: str) -> _BlockEntry | None:
        """Look up a block entry by logical block name."""
        return self._block_by_name.get(name)

    def validate(
        self,
        program: Program,
        mode: ValidationMode = "warn",
        profile: HardwareProfile | None = None,
    ) -> ClickValidationReport:
        """Validate a Program against Click portability rules.

        Args:
            program: The Program to validate.
            mode: "warn" (most findings as hints) or "strict" (findings as errors).
                A finding that the export refuses even with ``allow=`` is an error in
                both modes.
            profile: Optional hardware capability profile override.

        Returns:
            ClickValidationReport with categorized findings.
        """
        from pyrung.click.validation import validate_click_program

        return validate_click_program(program, self, mode=mode, profile=profile)

    def mapped_slots(self) -> tuple[MappedSlot, ...]:
        """Return all mapped slots for runtime hardware-facing consumers."""
        if self._mapped_slots_cache is not None:
            return self._mapped_slots_cache

        slots: list[MappedSlot] = []

        for entry in self._entries_tuple:
            if isinstance(entry, _TagEntry):
                slots.append(
                    self._mapped_slot(entry.logical, entry.hardware, read_only=False, source="user")
                )
                continue

            for logical_addr, hardware_addr in zip(
                entry.logical_addresses, entry.hardware_addresses, strict=True
            ):
                logical_slot = entry.logical._tag_at(logical_addr)
                hardware_slot = entry.hardware.block._tag_at(hardware_addr)
                slots.append(
                    self._mapped_slot(logical_slot, hardware_slot, read_only=False, source="user")
                )

        for entry in self._system_tag_entries_tuple:
            read_only = self._system_read_only[entry.logical.name]
            slots.append(
                self._mapped_slot(
                    entry.logical, entry.hardware, read_only=read_only, source="system"
                )
            )

        self._mapped_slots_cache = tuple(slots)
        return self._mapped_slots_cache

    def tags_from_plc_data(
        self,
        data: Mapping[str, bool | int | float | str],
        *,
        blocks: Iterable[Any] | None = None,
    ) -> dict[str, bool | int | float | str]:
        """Return logical tag values from a PLC data dump.

        Accepts a dict keyed by Click display addresses (e.g. from
        ``pyclickplc.read_plc_data``) and returns a dict keyed by the
        logical tag names in this mapping.  Unmapped addresses are
        silently skipped unless *blocks* covers them.

        To load a file, call :meth:`load_snapshot` for a starting state, or
        :meth:`patch_snapshot` for a running PLC.

        Args:
            data: ``{hardware_address: value}`` dict — keys are normalised
                Click display addresses such as ``"X001"`` or ``"DS3"``.
            blocks: Click bank blocks whose slots the program uses directly,
                without a TagMap entry (``x.slot(1, name="Button")`` or a
                bare ``ds[5]``).  Accepts a ``ClickBlockSet`` or any iterable
                of blocks; non-Block items are silently skipped.  When
                omitted, only addresses mapped by this TagMap are returned.

        Returns:
            ``{logical_name: value}`` dict containing only the addresses
            that appear in both *data* and this TagMap (or *blocks*).  An empty
            TXT is returned as NUL, the value that a blank Char holds.
        """
        return {name: value for _, name, _, value in self._values_in(data, blocks)}

    def _values_in(
        self,
        data: Mapping[str, bool | int | float | str],
        blocks: Iterable[Any] | None,
    ) -> Iterator[tuple[str, str, Any, bool | int | float | str]]:
        """Yield ``(address, tag name, tag default, value)`` for each address of a known tag.

        An empty TXT is "" in a dump and NUL in a tag, so its value is the NUL.
        """
        mapped = {
            slot.hardware_address: slot
            for slot in self.mapped_slots()
            if slot.memory_type not in ("XD", "YD")
        }
        banks = {
            blk.name: blk
            for blk in blocks or ()
            if isinstance(blk, Block) and blk.name in _PLAIN_DATA_BANKS
        }
        for addr, dumped in data.items():
            value = store_char(dumped)
            slot = mapped.get(addr)
            if slot is not None:
                yield addr, slot.logical_name, slot.default, value
                continue
            if not banks:
                continue
            try:
                memory_type, index = parse_address(addr)
                tag = banks[memory_type]._tag_at(index)
            except (ValueError, KeyError, IndexError):
                continue
            yield addr, tag.name, tag.default, value

    def load_snapshot(
        self,
        path: str | Path,
        *,
        skip_default: bool = True,
        blocks: Iterable[Any] | None = None,
    ) -> SystemState:
        """Load a Click CSV data dump and return a :class:`SystemState`.

        Convenience wrapper around :meth:`tags_from_plc_data` for the
        common "load dump → diagnose" workflow::

            state = mapping.load_snapshot("data.csv")
            plc = PLC(logic, initial_state=state)
            plc.why(ConveyorMotor)

        Args:
            path: Path to a CSV file exported via Click Programming
                Software's *PLC → Read Data from PLC → All → Save*.
            skip_default: If ``True`` (default), omit zero, false and empty
                values that the tag would start with anyway.  The hour, minute
                and second of the PLC's clock are loaded even when they are 0.
            blocks: Click bank blocks to seed for slots used without a
                TagMap entry; see :meth:`tags_from_plc_data`.  Generated
                projects export this as ``blocks`` beside ``mapping``.

        Returns:
            A :class:`SystemState` seeded with the mapped tag values.

        Warns:
            SkippedAddressesWarning: If some TXT addresses can be read more than
                one way. CLICK writes a TXT comma without quotes, so a TXT row that
                holds a comma and an empty address can be read more than one way.
                ``load_snapshot`` leaves those addresses out of the state and loads
                the rest of the file. The warning's ``addresses`` attribute lists the
                skipped addresses. To refuse such a file, turn the warning into an
                error with :mod:`warnings`.

        Raises:
            ValueError: If the file is not a readable PLC data dump. The message
                keeps the reader's detail, such as the row that is malformed.
        """
        state, skipped = self._load_snapshot(path, skip_default=skip_default, blocks=blocks)
        _warn_of_skipped(path, skipped, left_at="power-on")
        return state

    def patch_snapshot(
        self,
        plc: PLC,
        path: str | Path,
        *,
        blocks: Iterable[Any] | None = None,
    ) -> None:
        """Patch a Click CSV data dump into a running PLC.

        The next scan applies the values.  Zero, false and empty values are patched
        too, because the tags may hold other values by now.  System points are left
        out, so the PLC keeps its own clock, date and flags.

        .. code-block:: python

            mapping.patch_snapshot(plc, "data.csv")
            plc.step()

        Args:
            plc: The PLC to patch.
            path: Path to the CSV file; see :meth:`load_snapshot`.
            blocks: Click bank blocks to patch for slots used without a
                TagMap entry; see :meth:`tags_from_plc_data`.

        Warns:
            SkippedAddressesWarning: As in :meth:`load_snapshot`.

        Raises:
            ValueError: If the file is not a readable PLC data dump, or a tag cannot
                hold its value.  Nothing is patched.
        """
        data, skipped = _read_dump(path)
        tags = self.tags_from_plc_data(data, blocks=blocks)
        # The dump can hold tags that no rung uses, and PLC.patch() refuses their names.
        plc._input_overrides.patch(
            {name: value for name, value in tags.items() if name not in SYSTEM_TAGS_BY_NAME}
        )
        _warn_of_skipped(path, skipped, left_at="present")

    def _load_snapshot(
        self,
        path: str | Path,
        *,
        skip_default: bool = True,
        blocks: Iterable[Any] | None = None,
    ) -> tuple[SystemState, tuple[str, ...]]:
        """Return the state that :meth:`load_snapshot` loads and the TXT addresses it skipped."""
        from pyrung.core.state import SystemState

        data, skipped = _read_dump(path)
        # SD24 to SD26 are the hour, minute and second. At 14:00:00 two of them are 0, and
        # the PLC's clock needs all three.
        clock = ("SD24", "SD25", "SD26")
        tags = {
            name: value
            for addr, name, default, value in self._values_in(data, blocks)
            if not (skip_default and _is_blank(value) and _is_blank(default)) or addr in clock
        }
        return SystemState().with_tags(tags), skipped

    @property
    def entries(self) -> tuple[_TagEntry | _BlockEntry, ...]:
        return self._entries_tuple

    @property
    def warnings(self) -> tuple[str, ...]:
        return self._warnings

    @property
    def structures(self) -> tuple[StructuredImport, ...]:
        return self._structures

    def structure_by_name(self, name: str) -> StructuredImport | None:
        return self._structure_by_name.get(name)

    @property
    def structure_warnings(self) -> tuple[str, ...]:
        return self._structure_warnings

    def _owner_of(self, display_address: str) -> OwnerInfo | None:
        """Return the structure/block that owns a hardware display address.

        Args:
            display_address: Click display address string (e.g. ``"DS103"``).

        Returns:
            An :class:`OwnerInfo` describing the owning structure, or ``None``
            if the address is not mapped.
        """
        if not hasattr(self, "_reverse_index"):
            self._build_reverse_index()
        return self._reverse_index.get(display_address)

    def _build_reverse_index(self) -> None:
        """Build the reverse index mapping display addresses to OwnerInfo."""
        index: dict[str, OwnerInfo] = {}

        # 1. Index plain block entries
        structure_block_names: set[str] = set()
        for structure in self._structures:
            runtime = structure.runtime
            for field_name in runtime.field_names:
                structure_block_names.add(runtime._blocks[field_name].name)

        for block_entry in self._block_entries_tuple:
            if block_entry.logical.name in structure_block_names:
                continue
            for logical_addr, hardware_addr in zip(
                block_entry.logical_addresses,
                block_entry.hardware_addresses,
                strict=True,
            ):
                hw_tag = block_entry.hardware.block._tag_at(hardware_addr)
                memory_type, address = self._parse_hardware_tag(hw_tag)
                display = format_address_display(memory_type, address)
                index[display] = OwnerInfo(
                    structure_name=block_entry.logical.name,
                    instance=logical_addr,
                    field=None,
                    structure_type="block",
                )

        # 2. Index structures (overwrites block entries for same addresses)
        for structure in self._structures:
            runtime = structure.runtime
            for field_name in runtime.field_names:
                block = runtime._blocks[field_name]
                for i in range(1, structure.count + 1):
                    logical_slot = block._tag_at(i)
                    # Try block slot forward (Block→BlockRange entries)
                    hw_tag = self._block_slot_forward_by_name.get(logical_slot.name)
                    if hw_tag is None:
                        hw_tag = self._block_slot_forward_by_id.get(id(logical_slot))
                    # Try tag forward (Tag→Tag entries, e.g. from named_array.map_to)
                    if hw_tag is None:
                        tag_entry = self._tag_forward.get(logical_slot.name)
                        if tag_entry is not None:
                            hw_tag = tag_entry.hardware
                    if hw_tag is None:
                        continue
                    memory_type, address = self._parse_hardware_tag(hw_tag)
                    display = format_address_display(memory_type, address)
                    index[display] = OwnerInfo(
                        structure_name=structure.name,
                        instance=i if structure.count > 1 else None,
                        field=field_name,
                        structure_type=structure.kind,
                    )

        self._reverse_index = index

    def __contains__(self, item: Tag | Block | str) -> bool:
        if isinstance(item, str):
            return (
                item in self._tag_forward
                or item in self._system_tag_forward
                or item in self._system_alias_forward
            )
        if isinstance(item, Tag):
            return (
                item.name in self._tag_forward
                or item.name in self._system_tag_forward
                or id(item) in self._block_slot_forward_by_id
                or item.name in self._block_slot_forward_by_name
            )
        if isinstance(item, Block):
            return id(item) in self._block_lookup
        return False

    def __len__(self) -> int:
        return len(self._entries_tuple)

    def __repr__(self) -> str:
        return (
            f"TagMap(tags={len(self._tag_entries_tuple)}, blocks={len(self._block_entries_tuple)})"
        )

    @staticmethod
    def _normalize_mappings(
        mappings: dict[Tag | Block, Tag | BlockRange] | Iterable[MappingEntry] | None,
    ) -> list[MappingEntry]:
        if mappings is None:
            return []
        if isinstance(mappings, dict):
            mapping_dict = cast(dict[Tag | Block, Tag | BlockRange], mappings)
            entries: list[MappingEntry] = []
            for source, target in mapping_dict.items():
                # Route through map_to so dict-form construction also stamps
                # slot identity onto the hardware bank.
                if isinstance(source, Block):
                    entries.append(source.map_to(cast("BlockRange", target)))
                else:
                    entries.append(source.map_to(cast("Tag", target)))
            return entries

        normalized: list[MappingEntry] = []
        for item in mappings:
            if not isinstance(item, MappingEntry):
                raise TypeError("Iterable mappings must contain MappingEntry values.")
            normalized.append(item)
        return normalized

    def _build_block_entry(self, logical: Block, hardware: BlockRange) -> _BlockEntry:
        logical_addresses = tuple(logical.select(logical.start, logical.end).addresses)
        hardware_addresses = tuple(hardware.addresses)

        if len(logical_addresses) > len(hardware_addresses):
            return _BlockEntry(
                logical=logical,
                hardware=hardware,
                logical_addresses=logical_addresses,
                hardware_addresses=hardware_addresses,
                logical_to_hardware={},
            )

        aligned_hardware = hardware_addresses[: len(logical_addresses)]
        logical_to_hardware = dict(zip(logical_addresses, aligned_hardware, strict=True))
        return _BlockEntry(
            logical=logical,
            hardware=hardware,
            logical_addresses=logical_addresses,
            hardware_addresses=aligned_hardware,
            logical_to_hardware=logical_to_hardware,
        )

    @staticmethod
    def _hardware_address_name(tag: Tag) -> str:
        block = getattr(tag, "_pyrung_block", None)
        if block is not None:
            addr: int = getattr(tag, "_pyrung_block_addr")  # noqa: B009
            return block._format_tag_name(addr)
        return tag.name

    @staticmethod
    def _parse_hardware_tag(tag: Tag) -> tuple[str, int]:
        block = getattr(tag, "_pyrung_block", None)
        if block is not None:
            addr: int = getattr(tag, "_pyrung_block_addr")  # noqa: B009
            hw_name = block._format_tag_name(addr)
            return parse_address(hw_name)
        try:
            memory_type, address = parse_address(tag.name)
        except ValueError as exc:
            raise ValueError(
                f"Hardware tag name {tag.name!r} is not a valid Click address."
            ) from exc
        return memory_type, address

    @classmethod
    def _validate_tag_mapping(cls, logical: Tag, hardware: Tag) -> None:
        memory_type, _ = cls._parse_hardware_tag(hardware)
        expected_type = _tag_type_for_memory_type(memory_type)
        if logical.type != expected_type:
            raise ValueError(
                f"Tag {logical.name!r} is {logical.type.name}, and {memory_type} holds "
                f"{expected_type.name}. Map it to an address that holds {logical.type.name}."
            )

    @classmethod
    def _validate_block_mapping(cls, entry: _BlockEntry) -> None:
        if not entry.hardware_addresses:
            raise ValueError(
                f"The CLICK range for block {entry.logical.name!r} has no valid addresses."
            )
        sample_tag = entry.hardware.block._tag_at(entry.hardware_addresses[0])
        memory_type, _ = cls._parse_hardware_tag(sample_tag)
        expected_type = _tag_type_for_memory_type(memory_type)
        if entry.logical.type != expected_type:
            raise ValueError(
                f"Block {entry.logical.name!r} is {entry.logical.type.name}, and {memory_type} "
                f"holds {expected_type.name}. Map it to a range that holds "
                f"{entry.logical.type.name}."
            )

    @staticmethod
    def _claim_hardware_address(
        addr_key: int,
        *,
        owner: str,
        logical_name: str,
        used_hardware: dict[int, str],
        used_hardware_logical: dict[int, str],
        compatible_logical_names: set[str] | None = None,
    ) -> None:
        existing = used_hardware.get(addr_key)
        if existing is not None:
            if compatible_logical_names is not None:
                existing_logical = used_hardware_logical[addr_key]
                if existing_logical in compatible_logical_names:
                    return
            raise ValueError(f"{existing} and {owner} map to the same CLICK address.")
        used_hardware[addr_key] = owner
        used_hardware_logical[addr_key] = logical_name

    @staticmethod
    def _structure_provenance(logical: Tag | Block) -> tuple[str, str, Any] | None:
        runtime = getattr(logical, "_pyrung_structure_runtime", None)
        kind = getattr(logical, "_pyrung_structure_kind", None)
        name = getattr(logical, "_pyrung_structure_name", None)
        if runtime is None or kind not in {"udt", "named_array"} or not isinstance(name, str):
            return None
        return cast(str, kind), name, runtime

    def _stamp_input_externals(self) -> None:
        """Mark logical tags mapped to input banks as external."""
        from pyrung.core.memory_block import InputBlock
        from pyrung.core.tag import InputTag

        for entry in self._tag_entries:
            if (
                isinstance(entry.hardware, InputTag)
                and not entry.logical.external
                and not entry.logical.readonly
            ):
                object.__setattr__(entry.logical, "external", True)
        for entry in self._block_entries:
            if isinstance(entry.hardware.block, InputBlock):
                for addr in entry.logical_addresses:
                    tag = entry.logical._tag_at(addr)
                    if not tag.external and not tag.readonly:
                        object.__setattr__(tag, "external", True)

    def _populate_programmatic_structures(self) -> None:
        structures: dict[str, StructuredImport] = {}
        named_array_spans: dict[str, tuple[str, int, int]] = {}

        def register_structure(logical: Tag | Block) -> tuple[str, str, Any] | None:
            provenance = self._structure_provenance(logical)
            if provenance is None:
                return None

            kind, name, runtime = provenance
            existing = structures.get(name)
            stride = cast(int | None, getattr(runtime, "stride", None))
            if existing is None:
                structures[name] = StructuredImport(
                    name=name,
                    kind=cast(Literal["udt", "named_array"], kind),
                    runtime=runtime,
                    count=cast(int, runtime.count),
                    stride=stride,
                )
                return provenance

            if existing.kind != kind or existing.runtime is not runtime:
                raise ValueError(
                    f"Two structures have the name {name!r}. Give each structure its own name."
                )
            return provenance

        def record_named_array_span(logical: Tag | Block, memory_type: str, address: int) -> None:
            provenance = register_structure(logical)
            if provenance is None:
                return

            kind, name, runtime = provenance
            if kind != "named_array":
                return

            field_name = cast(str, logical._pyrung_structure_field)
            field_offset = cast(tuple[str, ...], runtime.field_names).index(field_name)
            stride = cast(int, runtime.stride)
            instance = (
                logical.start
                if isinstance(logical, Block)
                else cast(int, logical._pyrung_structure_index)
            )
            span_start = address - ((instance - 1) * stride + field_offset)
            span_end = span_start + cast(int, runtime.count) * stride - 1
            existing = named_array_spans.get(name)
            if existing is None:
                named_array_spans[name] = (memory_type, span_start, span_end)
                return
            existing_memory_type, start, end = existing
            if existing_memory_type != memory_type:
                raise ValueError(
                    f"Named array {name!r} spans multiple memory types: "
                    f"{existing_memory_type} and {memory_type}."
                )
            named_array_spans[name] = (
                memory_type,
                min(start, span_start),
                max(end, span_end),
            )

        for entry in self._block_entries:
            provenance = register_structure(entry.logical)
            if provenance is None:
                continue
            kind, _, _ = provenance
            if kind != "named_array":
                continue
            if not entry.hardware_addresses:
                continue
            sample_tag = entry.hardware.block._tag_at(entry.hardware_addresses[0])
            memory_type, address = self._parse_hardware_tag(sample_tag)
            record_named_array_span(entry.logical, memory_type, address)

        for entry in self._tag_entries:
            provenance = register_structure(entry.logical)
            if provenance is None:
                continue
            kind, _, _ = provenance
            if kind != "named_array":
                continue
            memory_type, address = self._parse_hardware_tag(entry.hardware)
            record_named_array_span(entry.logical, memory_type, address)

        self._structures = tuple(structures.values())
        self._structure_by_name = dict(structures)
        self._named_array_spans = named_array_spans

    def _freeze_entries(self) -> None:
        self._tag_entries_tuple = tuple(self._tag_entries)
        self._block_entries_tuple = tuple(self._block_entries)
        self._entries_tuple = tuple(self._entries)
        self._system_tag_entries_tuple = tuple(self._system_tag_entries)
        del self._tag_entries
        del self._block_entries
        del self._entries
        del self._system_tag_entries

    def _mapped_slot(
        self,
        logical_slot: Tag,
        hardware_slot: Tag,
        *,
        read_only: bool,
        source: Literal["user", "system"],
    ) -> MappedSlot:
        memory_type, address = self._parse_hardware_tag(hardware_slot)
        return MappedSlot(
            hardware_address=format_address_display(memory_type, address),
            logical_name=logical_slot.name,
            default=logical_slot.default,
            memory_type=memory_type,
            address=address,
            read_only=read_only,
            source=source,
        )

    def _reject_reserved_system_name(self, name: str) -> None:
        if name in SYSTEM_TAGS_BY_NAME:
            raise ValueError(f"Logical tag name {name!r} is reserved for system points.")

    def _duplicate_user_logical_name_hint(
        self, name: str, *, owner: str, existing_owner: str
    ) -> str:
        for candidate_owner in (owner, existing_owner):
            match = _BLOCK_SLOT_OWNER_RE.fullmatch(candidate_owner)
            if match is None:
                continue
            block_name = match.group("block_name")
            addr = int(match.group("addr"))
            if not block_name.endswith(tuple("0123456789")):
                continue
            if name != f"{block_name}{addr}":
                continue
            return (
                " Auto-generated block slot names concatenate the block tag and slot number, "
                f"so {block_name}[{addr}] becomes {name!r}. If a block tag ends in digits, "
                "that can collide with another block's later slot numbers. Consider renaming "
                "the block tag so it does not end in a number, or rename the slot explicitly."
            )
        return ""

    def _register_user_logical_name(self, name: str, *, owner: str) -> None:
        existing_owner = self._user_logical_name_owners.get(name)
        if existing_owner is not None:
            hint = self._duplicate_user_logical_name_hint(
                name, owner=owner, existing_owner=existing_owner
            )
            raise ValueError(
                f"Two tags have the name {name!r}. {owner} and {existing_owner} both use it.{hint}"
            )
        self._user_logical_name_owners[name] = owner

    def _iter_export_slots(self) -> Iterable[Tag]:
        for entry in self._tag_entries_tuple:
            yield entry.logical
        for entry in self._block_entries_tuple:
            for logical_addr in entry.logical_addresses:
                yield entry.logical._tag_at(logical_addr)

    def _refresh_nickname_validation(self) -> None:
        warnings: list[str] = []
        seen: dict[str, Tag] = {}

        for slot in self._iter_export_slots():
            nickname = slot.name
            if nickname != "":
                existing = seen.get(nickname)
                if existing is not None and existing is not slot:
                    raise ValueError(
                        f"Two different tags have the name {nickname!r}. CLICK needs each "
                        "nickname to be unique. Rename one of them."
                    )
                seen[nickname] = slot

            is_valid, error = validate_nickname(nickname)
            if not is_valid:
                warnings.append(f"Nickname {nickname!r} is invalid: {error}.")

        self._warnings = tuple(warnings)
