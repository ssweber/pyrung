"""Automatically generated module split."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from pyrung.core import Block, BlockRange, Tag

if TYPE_CHECKING:
    from ._parsers import TagMeta


@dataclass(frozen=True)
class MappedSlot:
    """Public runtime slot metadata for a mapped logical/hardware pair."""

    hardware_address: str
    logical_name: str
    default: object
    memory_type: str
    address: int
    read_only: bool
    source: Literal["user", "system"]


@dataclass(frozen=True)
class OwnerInfo:
    """Reverse-lookup result: which structure/block owns a hardware address."""

    structure_name: str
    instance: int | None  # 1-based, or None for singleton (count=1)
    field: str | None  # field name, or None for plain block slot
    structure_type: str  # "named_array", "udt", or "block"


@dataclass(frozen=True)
class StructuredImport:
    """Structured metadata reconstructed during nickname import."""

    name: str
    kind: Literal["udt", "named_array"]
    runtime: StructureRuntime
    count: int
    stride: int | None


@dataclass(frozen=True)
class SystemRowSettings:
    """What a nickname CSV row sets at an SC or SD address that pyrung models.

    These are the settings that a bank takes at a system point. *meta* holds only the
    final, public and uom flags. *default* is None when the row holds the type's zero.
    *comment_extra* holds the parts of the comment that pyrung does not read.
    """

    comment: str
    meta: TagMeta | None
    default: object
    comment_extra: str = ""


class StructureRuntime(Protocol):
    @property
    def count(self) -> int: ...

    @property
    def field_names(self) -> tuple[str, ...]: ...

    @property
    def _blocks(self) -> dict[str, Block]: ...


@dataclass(frozen=True)
class _TagEntry:
    logical: Tag
    hardware: Tag


@dataclass(frozen=True)
class _BlockEntry:
    logical: Block
    hardware: BlockRange
    logical_addresses: tuple[int, ...]
    hardware_addresses: tuple[int, ...]
    logical_to_hardware: dict[int, int]


@dataclass(frozen=True)
class _BlockImportSpec:
    name: str
    memory_type: str
    start_idx: int
    end_idx: int
    hardware_range: BlockRange
    hardware_addresses: tuple[int, ...]
    # The attributes of the opening marker that pyrung does not read, such as bg="Red".
    marker_extra: str = ""
