"""Soft PLC adapter between pyrung runtime state and pyclickplc DataProvider."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, cast

from pyclickplc.addresses import format_address_display, parse_address
from pyclickplc.banks import BANKS
from pyclickplc.server import DataProvider, MemoryDataProvider, PlcValue
from pyclickplc.validation import assert_runtime_value

from pyrung.click.tag_map import TagMap
from pyrung.click.tag_map._nickname_io import _PLAIN_DATA_BANKS
from pyrung.core._messages import read_only_system_point
from pyrung.core.memory_block import Block
from pyrung.core.runner import PLC
from pyrung.core.system_points import system
from pyrung.core.tag import Tag


@dataclass(frozen=True)
class _MappedRuntimeSlot:
    logical_name: str
    default: object
    read_only: bool
    source: str


_xy_slot_ranges = BANKS["X"].valid_ranges
if _xy_slot_ranges is None:
    raise RuntimeError("X bank must define sparse valid ranges for XD/YD mirroring.")
if BANKS["Y"].valid_ranges != _xy_slot_ranges:
    raise RuntimeError("X and Y sparse ranges must match for XD/YD mirroring.")
_XY_SLOT_RANGES: tuple[tuple[int, int], ...] = _xy_slot_ranges
for _lo, _hi in _XY_SLOT_RANGES:
    if _hi - _lo + 1 != 16:
        raise RuntimeError("Each X/Y sparse slot must be 16 bits wide.")

_WORD_SIZE = 16
_MIRRORED_WORD_BANKS: dict[str, str] = {"XD": "X", "YD": "Y"}
#: The banks that *blocks* serve.  A client may write a T or CT bit, and a rung that reads
#: the bit sees the write.
_BLOCK_BANKS = _PLAIN_DATA_BANKS | {"T", "CT"}


class ClickDataProvider:
    """Bridges ``PLC`` state to the ``pyclickplc`` ``DataProvider`` protocol.

    Implements the ``DataProvider`` interface so pyrung can act as a soft PLC
    accessible over Modbus TCP via ``pyclickplc.server.ClickServer``.

    - **Reads** return the mapped tag's value as ``runner.live_value()`` reads it.
      That is the tag's force, if it has one, then a value that a client wrote since
      the last scan, then the committed value. A CLICK also reads back a Modbus write
      at once.
    - **Writes** queue a ``runner.patch()`` so the new value takes effect at
      the start of the next scan.
    - Addresses without a TagMap entry are served from *blocks* when given
      (the Click bank blocks a generated project keeps beside ``mapping``),
      then fall through to an optional `fallback` provider.

    **XD / YD word-image mirroring:**

    - ``XD*`` reads are computed from the current X bit image (16 bits per slot).
    - ``YD*`` reads are computed from the current Y bit image.
    - ``YD*`` writes fan out to the corresponding Y bit tags via ``runner.patch()``.
    - ``XD*`` writes are rejected (read-only).

    Args:
        runner: The active ``PLC`` whose state is served, or a zero-argument
            callable returning it.  Pass a callable when the runner can be
            replaced while the provider is in use (a debug session reload).
        tag_map: Mapping from logical tag names to Click hardware addresses.
        fallback: Optional provider for unmapped addresses.
            Defaults to an in-memory provider.
        blocks: Click bank blocks whose slots the program uses directly,
            without a TagMap entry (``x.slot(1, name="Start")`` or a bare
            ``ds[5]``).  Accepts a ``ClickBlockSet`` or any iterable of
            blocks.  The provider uses the blocks of X, Y, C, T, CT, DS, DD,
            DH, DF and TXT.
        on_stop: Called instead of ``runner.stop()`` when a write to the STOP
            command bit (SC50) reaches the provider.  pyclickplc's Modbus
            server refuses that write (exception code 2), so a Modbus client
            never gets here.

    Example:
        .. code-block:: python

            from pyrung.click import ClickDataProvider
            from pyclickplc.server import ClickServer

            provider = ClickDataProvider(runner, tag_map=mapping)
            server = ClickServer(provider, port=502)
    """

    def __init__(
        self,
        runner: PLC | Callable[[], PLC],
        tag_map: TagMap,
        fallback: DataProvider | None = None,
        *,
        blocks: Iterable[Any] | None = None,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        if isinstance(runner, PLC):
            fixed_runner = runner
            self._get_runner: Callable[[], PLC] = lambda: fixed_runner
        else:
            self._get_runner = runner
        self._fallback = fallback if fallback is not None else MemoryDataProvider()
        self._mapped_slots = self._build_reverse_index(tag_map)
        self._tag_map = tag_map
        self._declared: dict[str, Tag] | None = None
        self._addresses_by_name: dict[str, str] = {}
        for address, slot in self._mapped_slots.items():
            self._addresses_by_name.setdefault(slot.logical_name, address)
        self._named_banks = [blk for blk in blocks or () if isinstance(blk, Block)]
        self._banks: dict[str, Block] = {
            blk.name: blk for blk in self._named_banks if blk.name in _BLOCK_BANKS
        }
        self._bank_slots: dict[str, _MappedRuntimeSlot | None] = {}
        self._on_stop = on_stop

    @property
    def _runner(self) -> PLC:
        return self._get_runner()

    def tag_name(self, address: str) -> str | None:
        """Return the logical tag name served at a Click *address*, or ``None``.

        ``None`` means the address is not mapped (neither by the TagMap nor by
        *blocks*) or is a mirrored word image (XD/YD).

        Raises:
            ValueError: If *address* is not a valid Click address.
        """
        normalized, bank, _index = self._normalize(address)
        if bank in _MIRRORED_WORD_BANKS:
            return None
        mapped = self._lookup_slot(normalized)
        return mapped.logical_name if mapped is not None else None

    def address_of(self, name: str) -> str | None:
        """Return the Click address that serves the tag *name*, or ``None``.

        The TagMap answers first, then the bank slots that *blocks* name.  No block is
        asked for a tag.
        """
        address = self._addresses_by_name.get(name)
        if address is not None:
            return address
        address = self._slot_named(name, self._banks.values())
        if address is not None:
            return address
        try:
            normalized, bank_name, index = self._normalize(name)
        except ValueError:
            return None
        bank = self._banks.get(bank_name)
        if bank is not None and bank._effective_slot_name(index) == name:
            return normalized
        return None

    def declared_tag(self, name: str) -> Tag | None:
        """Return the tag, slot or nickname that the TagMap or *blocks* names *name*, or None.

        No rung has to use it.  This also finds a nickname in a bank that the provider does
        not serve, such as TD.
        """
        if self._declared is None:
            self._declared = {entry.logical.name: entry.logical for entry in self._tag_map.tags()}
            for entry in self._tag_map.blocks():
                slots = map(entry.logical._tag_at, entry.logical_addresses)
                self._declared.update((slot.name, slot) for slot in slots)
        tag = self._declared.get(name)
        if tag is not None:
            return tag
        address = self.address_of(name) or self._slot_named(name, self._named_banks)
        if address is None:
            return None
        bank_name, index = parse_address(address)
        return next(
            (bank._tag_at(index) for bank in self._named_banks if bank.name == bank_name), None
        )

    @staticmethod
    def _slot_named(name: str, banks: Iterable[Block]) -> str | None:
        for bank in banks:
            for index in (*bank._slot_config, *bank._mapped_tags):
                if bank._effective_slot_name(index) == name:
                    return format_address_display(bank.name, index)
        return None

    @staticmethod
    def _normalize(address: str) -> tuple[str, str, int]:
        bank, index = parse_address(address)
        normalized = format_address_display(bank, index)
        return normalized, bank, index

    @staticmethod
    def _build_reverse_index(tag_map: TagMap) -> dict[str, _MappedRuntimeSlot]:
        reverse: dict[str, _MappedRuntimeSlot] = {}
        for slot in tag_map.mapped_slots():
            # XD/YD are mirrored views over X/Y at runtime.
            if slot.memory_type in ("XD", "YD"):
                continue
            reverse[slot.hardware_address] = _MappedRuntimeSlot(
                logical_name=slot.logical_name,
                default=slot.default,
                read_only=slot.read_only,
                source=slot.source,
            )
        return reverse

    def read(self, address: str) -> PlcValue:
        normalized, bank, index = self._normalize(address)
        if bank in _MIRRORED_WORD_BANKS:
            return self._read_mirrored_word(bank, index)
        return self._read_mapped_or_fallback(normalized)

    def write(self, address: str, value: PlcValue) -> None:
        normalized, bank, index = self._normalize(address)
        if bank == "XD":
            assert_runtime_value(BANKS[bank].data_type, value, bank=bank, index=index)
            raise ValueError(f"{normalized} is read-only. You cannot write an XD address.")
        if bank == "YD":
            assert_runtime_value(BANKS[bank].data_type, value, bank=bank, index=index)
            self._write_mirrored_word(bank, index, cast(int, value))
            return
        self._write_mapped_or_fallback(normalized, value)

    def _lookup_slot(self, normalized: str) -> _MappedRuntimeSlot | None:
        mapped = self._mapped_slots.get(normalized)
        if mapped is not None or not self._banks:
            return mapped
        if normalized in self._bank_slots:
            return self._bank_slots[normalized]
        bank_name, index = parse_address(normalized)
        bank = self._banks.get(bank_name)
        slot: _MappedRuntimeSlot | None = None
        if bank is not None:
            try:
                tag = bank._tag_at(index)
            except IndexError:
                tag = None
            if tag is not None:
                slot = _MappedRuntimeSlot(
                    logical_name=tag.name,
                    default=tag.default,
                    read_only=False,
                    source="user",
                )
        self._bank_slots[normalized] = slot
        return slot

    def _read_mapped_or_fallback(self, normalized: str) -> PlcValue:
        mapped = self._lookup_slot(normalized)
        if mapped is None:
            return self._fallback.read(normalized)
        return self._runner.live_value(mapped.logical_name, mapped.default)

    def _write_mapped_or_fallback(self, normalized: str, value: PlcValue) -> None:
        bank, index = parse_address(normalized)
        mapped = self._lookup_slot(normalized)
        if mapped is None:
            self._fallback.write(normalized, value)
            return

        assert_runtime_value(BANKS[bank].data_type, value, bank=bank, index=index)
        if mapped.source == "system" and mapped.read_only:
            raise ValueError(read_only_system_point(mapped.logical_name))
        if mapped.logical_name == system.sys.cmd_mode_stop.name:
            if bool(value):
                if self._on_stop is not None:
                    self._on_stop()
                else:
                    self._runner.stop()
            return
        # A client can write a tag that no rung uses, and PLC.patch() refuses its name.
        self._runner._input_overrides.patch({mapped.logical_name: value})

    def _read_mirrored_word(self, word_bank: str, word_index: int) -> int:
        bit_bank, slot_index = self._resolve_xy_slot(word_bank, word_index)
        bit_addresses = self._slot_addresses(bit_bank, slot_index)
        bits = tuple(bool(self._read_mapped_or_fallback(addr)) for addr in bit_addresses)
        return self._pack_word(bits)

    def _write_mirrored_word(self, word_bank: str, word_index: int, value: int) -> None:
        bit_bank, slot_index = self._resolve_xy_slot(word_bank, word_index)
        bit_addresses = self._slot_addresses(bit_bank, slot_index)
        bits = self._unpack_word(value)
        for bit_address, bit_value in zip(bit_addresses, bits, strict=True):
            self._write_mapped_or_fallback(bit_address, bit_value)

    @staticmethod
    def _pack_word(bits: tuple[bool, ...]) -> int:
        word = 0
        for bit_index, bit_value in enumerate(bits):
            if bit_value:
                word |= 1 << bit_index
        return word

    @staticmethod
    def _unpack_word(value: int) -> tuple[bool, ...]:
        return tuple(bool((value >> bit_index) & 0x1) for bit_index in range(_WORD_SIZE))

    @staticmethod
    def _slot_addresses(bit_bank: str, slot_index: int) -> tuple[str, ...]:
        lo, hi = _XY_SLOT_RANGES[slot_index]
        return tuple(format_address_display(bit_bank, addr) for addr in range(lo, hi + 1))

    @staticmethod
    def _resolve_xy_slot(word_bank: str, word_index: int) -> tuple[str, int]:
        bit_bank = _MIRRORED_WORD_BANKS[word_bank]
        if word_index == 0:
            return bit_bank, 0
        if word_index == 1:
            return bit_bank, 1
        if word_index % 2 == 0 and word_index >= 2:
            slot_index = word_index // 2 + 1
            if slot_index < len(_XY_SLOT_RANGES):
                return bit_bank, slot_index
        raise ValueError(f"{word_bank}{word_index} does not map to a valid X/Y 16-bit slot.")
