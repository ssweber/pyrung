"""Operand resolution and location helpers for Click validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pyclickplc.addresses import parse_address

from pyrung.core.copy_converters import CopyConverter
from pyrung.core.memory_block import BlockRange, IndirectBlockRange, IndirectExprRef, IndirectRef
from pyrung.core.tag import ImmediateRef, Tag
from pyrung.core.validation._common import rung_path
from pyrung.core.validation.walker import ProgramLocation

from .findings import CLK_BANK_UNRESOLVED, ClickFinding, ValidationMode, _route_severity

if TYPE_CHECKING:
    from pyrung.click.tag_map import TagMap

_KNOWN_BANKS: frozenset[str] = frozenset(
    {
        "X",
        "Y",
        "C",
        "T",
        "CT",
        "SC",
        "DS",
        "DD",
        "DH",
        "DF",
        "XD",
        "YD",
        "TD",
        "CTD",
        "SD",
        "TXT",
    }
)


@dataclass(frozen=True)
class _ResolvedSlot:
    memory_type: str
    address: int | None


@dataclass(frozen=True)
class _OperandResolution:
    slots: tuple[_ResolvedSlot, ...] = ()
    unresolved: bool = False


@dataclass
class _ResolutionCache:
    """Invocation-local cache for one Click validation pass."""

    tag_map: TagMap
    _direct_tags: dict[int, _ResolvedSlot | None] = field(default_factory=dict)
    _operands: dict[int, _OperandResolution] = field(default_factory=dict)
    _pointer_memory_types: dict[str, str | None] = field(default_factory=dict)
    _block_memory_types: dict[str, str | None] = field(default_factory=dict)

    def resolve_pointer_memory_type(self, pointer_name: str) -> str | None:
        if pointer_name not in self._pointer_memory_types:
            self._pointer_memory_types[pointer_name] = _resolve_pointer_memory_type(
                pointer_name, self.tag_map
            )
        return self._pointer_memory_types[pointer_name]

    def resolve_direct_tag(self, tag: Tag) -> _ResolvedSlot | None:
        key = id(tag)
        if key not in self._direct_tags:
            self._direct_tags[key] = _resolve_direct_tag(tag, self.tag_map)
        return self._direct_tags[key]

    def resolve_block_memory_type(self, block_name: str) -> str | None:
        if block_name not in self._block_memory_types:
            self._block_memory_types[block_name] = _resolve_block_memory_type(
                block_name, self.tag_map
            )
        return self._block_memory_types[block_name]

    def resolve_operand_slots(self, value: Any) -> _OperandResolution:
        key = id(value)
        cached = self._operands.get(key)
        if cached is not None:
            return cached

        if isinstance(value, ImmediateRef):
            resolution = self.resolve_operand_slots(value.value)
        elif isinstance(value, CopyConverter):
            resolution = _OperandResolution()
        elif isinstance(value, Tag):
            resolved = self.resolve_direct_tag(value)
            resolution = (
                _OperandResolution(unresolved=True)
                if resolved is None
                else _OperandResolution(slots=(resolved,))
            )
        elif isinstance(value, BlockRange):
            slots: list[_ResolvedSlot] = []
            unresolved = False
            for tag in value.tags():
                resolved = self.resolve_direct_tag(tag)
                if resolved is None:
                    unresolved = True
                    continue
                slots.append(resolved)
            resolution = (
                _OperandResolution(unresolved=True)
                if unresolved
                else _OperandResolution(slots=_unique_slots(slots))
            )
        elif isinstance(value, IndirectBlockRange | IndirectRef | IndirectExprRef):
            memory_type = self.resolve_block_memory_type(value.block.name)
            # The export writes each pointer tag by its address. A pointer with no address
            # makes the cell as unwritable as a block with none.
            no_pointer_address = any(
                self.resolve_direct_tag(pointer) is None for pointer in _pointer_tags(value)
            )
            resolution = (
                _OperandResolution(unresolved=True)
                if memory_type is None or no_pointer_address
                else _OperandResolution(
                    slots=(_ResolvedSlot(memory_type=memory_type, address=None),)
                )
            )
        else:
            resolution = _OperandResolution()

        self._operands[key] = resolution
        return resolution


def _pointer_tags(value: IndirectBlockRange | IndirectRef | IndirectExprRef) -> list[Tag]:
    """Return the tags that pick the address of *value*, such as ``Ptr`` in ``DS[Ptr]``."""
    if isinstance(value, IndirectRef):
        return [value.pointer]
    if isinstance(value, IndirectBlockRange):
        return [bound for bound in (value.start_expr, value.end_expr) if isinstance(bound, Tag)]
    return []


def _format_location(loc: ProgramLocation) -> str:
    """Convert a ProgramLocation into a deterministic human-readable string."""
    prefix = rung_path(loc.subroutine if loc.scope == "subroutine" else None, loc.rung_index)

    for branch_idx in loc.branch_path:
        prefix += f".branch[{branch_idx}]"

    if loc.instruction_index is not None:
        prefix += f".instruction[{loc.instruction_index}]({loc.instruction_type})"

    return f"{prefix}.{loc.arg_path}"


def _instruction_location(base: ProgramLocation, arg_path: str) -> ProgramLocation:
    return ProgramLocation(
        scope=base.scope,
        subroutine=base.subroutine,
        rung_index=base.rung_index,
        branch_path=base.branch_path,
        instruction_index=base.instruction_index,
        instruction_type=base.instruction_type,
        arg_path=arg_path,
    )


def _resolve_pointer_memory_type(pointer_name: str, tag_map: TagMap) -> str | None:
    """Resolve a pointer tag name to its memory_type via mapped_slots()."""
    found_types: set[str] = set()
    for slot in tag_map.mapped_slots():
        if slot.logical_name == pointer_name:
            found_types.add(slot.memory_type)

    if len(found_types) == 1:
        return next(iter(found_types))
    return None


def _resolve_direct_tag(tag: Tag, tag_map: TagMap) -> _ResolvedSlot | None:
    try:
        mapped_address = tag_map.resolve(tag)
        memory_type, address = parse_address(mapped_address)
        return _ResolvedSlot(memory_type=memory_type, address=address)
    except (KeyError, TypeError, ValueError):
        pass

    block = getattr(tag, "_pyrung_block", None)
    if block is not None:
        address = getattr(tag, "_pyrung_block_addr", None)
        if isinstance(address, int):
            try:
                memory_type, parsed_address = parse_address(block._format_tag_name(address))
                return _ResolvedSlot(memory_type=memory_type, address=parsed_address)
            except (AttributeError, ValueError):
                pass

    try:
        memory_type, address = parse_address(tag.name)
    except ValueError:
        return None
    return _ResolvedSlot(memory_type=memory_type, address=address)


def _resolve_block_memory_type(block_name: str, tag_map: TagMap) -> str | None:
    entry = tag_map._block_entry_by_name(block_name)
    if entry is not None and entry.hardware_addresses:
        # Ask the bank to format the address rather than reading the occupant
        # tag's name — a mapped slot is occupied by the *logical* tag, whose
        # name is the nickname, not a Click address.
        hardware_block = entry.hardware.block
        try:
            memory_type, _ = parse_address(
                hardware_block._format_tag_name(entry.hardware_addresses[0])
            )
            return memory_type
        except ValueError:
            return None

    if block_name in _KNOWN_BANKS:
        return block_name

    return None


def _unique_slots(slots: list[_ResolvedSlot]) -> tuple[_ResolvedSlot, ...]:
    seen: set[tuple[str, int | None]] = set()
    ordered: list[_ResolvedSlot] = []
    for slot in slots:
        key = (slot.memory_type, slot.address)
        if key in seen:
            continue
        seen.add(key)
        ordered.append(slot)
    return tuple(ordered)


def _bank_label(slot: _ResolvedSlot) -> str:
    if slot.address is None:
        return slot.memory_type
    return f"{slot.memory_type}{slot.address}"


def _wrong_role_text(slot: _ResolvedSlot, what: str, location_text: str, choices: str) -> str:
    """Return the message for an operand in a bank that CLICK refuses for its role.

    *what* names the operand in plain words, such as ``"timer done bit"``.
    """
    return (
        f"{_bank_label(slot)} at {location_text} cannot be the {what}. CLICK takes {choices} there."
    )


def _unresolved_finding(location: ProgramLocation, mode: ValidationMode, what: str) -> ClickFinding:
    """Return the finding for an operand that maps to no single CLICK address.

    *what* names the operand in plain words, such as ``"source"`` or ``"drum output"``.
    """
    location_text = _format_location(location)
    return ClickFinding(
        code=CLK_BANK_UNRESOLVED,
        severity=_route_severity(CLK_BANK_UNRESOLVED, mode),
        message=(
            f"pyrung cannot find one CLICK address for the {what} at {location_text}. "
            "Map it to one CLICK address in your TagMap."
        ),
        location=location_text,
    )
