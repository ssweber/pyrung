from __future__ import annotations

from collections.abc import Mapping
from enum import IntEnum
from typing import Any, Literal, Protocol

from pyrung.core.memory_block import Block, BlockRange
from pyrung.core.physical import Physical
from pyrung.core.tag import ChoiceMap, LiveTag, MappingEntry, Tag, TagType

class _FieldSpec:
    name: str
    type: TagType
    default: object
    retentive: bool
    choices: ChoiceMap | None
    readonly: bool
    external: bool
    final: bool
    public: bool
    physical: Physical | None
    link: str | None
    min: int | float | None
    max: int | float | None
    uom: str | None
    def __init__(
        self,
        name: str,
        type: TagType,
        default: object,
        retentive: bool,
        choices: ChoiceMap | None = None,
        readonly: bool = False,
        external: bool = False,
        final: bool = False,
        public: bool = False,
        physical: Physical | None = None,
        link: str | None = None,
        min: int | float | None = None,
        max: int | float | None = None,
        uom: str | None = None,
    ) -> None: ...

class _FieldInfo:
    type: TagType | None
    default: Any
    retentive: bool | None
    choices: ChoiceMap | None
    readonly: bool | None
    external: bool | None
    final: bool | None
    public: bool | None
    physical: Physical | None
    link: str | None
    min: int | float | None
    max: int | float | None
    uom: str | None

def Field(
    type: TagType | None = None,
    default: Any = ...,
    retentive: bool | None = None,
    choices: type[IntEnum] | ChoiceMap | None = None,
    readonly: bool | None = None,
    external: bool | None = None,
    final: bool | None = None,
    public: bool | None = None,
    physical: Physical | None = None,
    link: str | None = None,
    min: int | float | None = None,
    max: int | float | None = None,
    uom: str | None = None,
) -> Any: ...

class AutoDefault:
    start: int
    step: int
    def __init__(self, start: int = 1, step: int = 1) -> None: ...

def auto(*, start: int = 1, step: int = 1) -> Any: ...

class DoneAccUDT(Protocol):
    @property
    def Done(self) -> Tag: ...
    @property
    def Acc(self) -> Tag: ...

def names_shared_by_live_structures() -> frozenset[str]: ...

class InstanceView:
    def __getattr__(self, field_name: str) -> Tag: ...

class _StructRuntime:
    name: str
    count: int
    always_number: bool
    readonly: bool
    external: bool
    final: bool
    public: bool
    _structure_kind: Literal["udt", "named_array"]
    _field_specs: dict[str, _FieldSpec]
    _blocks: dict[str, Block]
    def __init__(
        self,
        name: str,
        count: int,
        field_specs: tuple[_FieldSpec, ...],
        *,
        always_number: bool = False,
        readonly: bool = False,
        external: bool = False,
        final: bool = False,
        public: bool = False,
        kind: Literal["udt", "named_array"] = "udt",
        comment_extra: str | Mapping[str, str] = "",
    ) -> None: ...
    @property
    def fields(self) -> dict[str, _FieldInfo]: ...
    @property
    def field_names(self) -> tuple[str, ...]: ...
    def __getitem__(self, index: int) -> InstanceView: ...
    def __getattr__(self, field_name: str) -> Block | LiveTag: ...

class _DoneAccRuntime(_StructRuntime):
    Done: LiveTag
    Acc: LiveTag

class _NamedArrayRuntime(_StructRuntime):
    type: TagType
    stride: int
    def __init__(
        self,
        name: str,
        type: TagType,
        *,
        count: int,
        stride: int,
        field_specs: tuple[_FieldSpec, ...],
        always_number: bool = False,
        readonly: bool = False,
        external: bool = False,
        final: bool = False,
        public: bool = False,
        comment_extra: str = "",
    ) -> None: ...
    def hardware_span(self, hw_start: int) -> tuple[int, int]: ...
    def map_to(self, target: BlockRange) -> list[MappingEntry]: ...
    def instance(self, index: int) -> BlockRange: ...
    def instance_select(self, start: int, end: int) -> BlockRange: ...

class UDT(_StructRuntime):
    def __init__(
        self,
        name: str | None = None,
        *,
        count: int = 1,
        always_number: bool = False,
        readonly: bool = False,
        external: bool = False,
        final: bool = False,
        public: bool = False,
        comment_extra: str | Mapping[str, str] = "",
    ) -> None: ...

class NamedArray(_NamedArrayRuntime):
    def __init_subclass__(cls, *, base_type: object, stride: int = 1) -> None: ...
    def __init__(
        self,
        name: str | None = None,
        *,
        count: int = 1,
        stride: int | None = None,
        always_number: bool = False,
        readonly: bool = False,
        external: bool = False,
        final: bool = False,
        public: bool = False,
        comment_extra: str = "",
    ) -> None: ...

class _DoneAccStruct(_DoneAccRuntime):
    @classmethod
    def _field_specs_for(
        cls,
        *,
        readonly: bool = False,
        external: bool = False,
        final: bool = False,
        public: bool = False,
    ) -> tuple[_FieldSpec, ...]: ...
    def __init__(
        self,
        name: str | None = None,
        *,
        count: int = 1,
        nicknames: Mapping[str, str] | None = None,
        retentive: Mapping[str, bool] | None = None,
        comments: Mapping[str, str] | None = None,
        always_number: bool = False,
        readonly: bool = False,
        external: bool = False,
        final: bool = False,
        public: bool = False,
    ) -> None: ...

class Timer(_DoneAccStruct):
    EN: LiveTag
    TT: LiveTag

class Counter(_DoneAccStruct):
    CU: LiveTag
    CD: LiveTag
