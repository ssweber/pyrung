"""Structured logical tag factories.

A subclass of `UDT` declares a mixed-type structure with one block per field.
A subclass of `NamedArray` declares a single-type structure whose instances interleave.
Calling the subclass makes the tags. `Timer` and `Counter` are built-in subclasses.
The `udt` and `named_array` decorators make the same tags from a decorated class.
"""

from __future__ import annotations

import builtins
import inspect
import sys
from collections.abc import Callable, Iterable, Mapping, Sized
from dataclasses import dataclass, replace
from enum import IntEnum
from types import FrameType
from typing import Any, ClassVar, Literal, Protocol, get_origin

from pyrung.core._naming import PyrungNameError, _infer_assignment_name
from pyrung.core.memory_block import Block, BlockRange
from pyrung.core.physical import Physical
from pyrung.core.tag import (
    Bool,
    ChoiceMap,
    Dint,
    Int,
    LiveTag,
    MappingEntry,
    Tag,
    TagType,
    _normalize_choices,
    _TagTypeBase,
)

UNSET = object()
_NUMERIC_TYPES = frozenset({TagType.INT, TagType.DINT, TagType.WORD})
_RESERVED_FIELD_NAMES = frozenset(
    {
        "clone",
        "count",
        "field_names",
        "fields",
        "map_to",
        "name",
        "instance",
        "instance_select",
        "stride",
        "type",
    }
)
_PRIMITIVE_TYPE_MAP: dict[object, TagType] = {
    bool: TagType.BOOL,
    int: TagType.INT,
    float: TagType.REAL,
    str: TagType.CHAR,
}
_TYPE_DEFAULT_RETENTIVE: dict[TagType, bool] = {
    TagType.BOOL: False,
    TagType.INT: True,
    TagType.DINT: True,
    TagType.REAL: True,
    TagType.WORD: True,
    TagType.CHAR: True,
}
_STRING_TYPE_MAP = {
    "bool": TagType.BOOL,
    "bit": TagType.BOOL,
    "int": TagType.INT,
    "dint": TagType.DINT,
    "int2": TagType.DINT,
    "real": TagType.REAL,
    "float": TagType.REAL,
    "word": TagType.WORD,
    "hex": TagType.WORD,
    "char": TagType.CHAR,
    "str": TagType.CHAR,
    "txt": TagType.CHAR,
}


@dataclass(frozen=True)
class Field:
    """Field metadata used by `udt` and `named_array` declarations.

    When ``retentive`` is ``None`` (the default), the field inherits
    its retentive policy from the resolved tag type (e.g. ``Int`` →
    ``True``, ``Bool`` → ``False``).  Pass an explicit ``bool`` only
    when you need to override the type default.
    """

    type: TagType | None = None
    default: Any = UNSET
    retentive: bool | None = None
    choices: ChoiceMap | None = None
    readonly: bool | None = None
    external: bool | None = None
    final: bool | None = None
    public: bool | None = None
    physical: Physical | None = None
    link: str | None = None
    min: int | float | None = None
    max: int | float | None = None
    uom: str | None = None

    def __new__(
        cls,
        type: TagType | None = None,
        default: Any = UNSET,
        retentive: bool | None = None,
        choices: builtins.type[IntEnum] | ChoiceMap | None = None,
        readonly: bool | None = None,
        external: bool | None = None,
        final: bool | None = None,
        public: bool | None = None,
        physical: Physical | None = None,
        link: str | None = None,
        min: int | float | None = None,
        max: int | float | None = None,
        uom: str | None = None,
    ) -> Any:
        _ = (
            type,
            default,
            retentive,
            choices,
            readonly,
            external,
            final,
            public,
            physical,
            link,
            min,
            max,
            uom,
        )
        return super().__new__(cls)


@dataclass(frozen=True)
class AutoDefault:
    """Descriptor for per-instance numeric default sequences."""

    start: int = 1
    step: int = 1


@dataclass(frozen=True)
class _FieldSpec:
    name: str
    type: TagType
    default: object
    retentive: bool
    choices: ChoiceMap | None = None
    readonly: bool = False
    external: bool = False
    final: bool = False
    public: bool = False
    physical: Physical | None = None
    link: str | None = None
    min: int | float | None = None
    max: int | float | None = None
    uom: str | None = None


def auto(*, start: int = 1, step: int = 1) -> Any:
    """Create a per-instance numeric default sequence descriptor."""
    return AutoDefault(start=start, step=step)


def resolve_default(spec: object, index: int) -> object:
    """Resolve a field default specification for a 1-based index."""
    if isinstance(spec, AutoDefault):
        return spec.start + (index - 1) * spec.step
    if spec is UNSET:
        return None
    return spec


class DoneAccUDT(Protocol):
    """Any structured type with ``Done`` (Bool) and ``Acc`` (Int/Dint) fields.

    Satisfied by ``Timer[1]``, ``Counter[1]``, ``Timer.clone("Name")``,
    ``Counter.clone("Name")``, and any ``@udt()`` with matching fields.
    """

    @property
    def Done(self) -> Tag: ...

    @property
    def Acc(self) -> Tag: ...


class InstanceView:
    """1-based indexed view into one structure instance."""

    def __init__(self, owner: _StructRuntime, index: int):
        self._owner = owner
        self._index = index
        self._tag_cache: dict[str, Tag] = {}

    def __getattr__(self, field_name: str) -> Tag:
        cached = self._tag_cache.get(field_name)
        if cached is not None:
            return cached
        block = self._owner._blocks.get(field_name)
        if block is None:
            raise AttributeError(f"{self._owner.name} has no field {field_name!r}.")
        tag = block[self._index]
        self._tag_cache[field_name] = tag
        return tag

    def __repr__(self) -> str:
        return f"InstanceView({self._owner.name}[{self._index}])"


class _SelectedTagRange(BlockRange):
    """BlockRange-like wrapper backed by an explicit ordered tag list."""

    _selected_tags: tuple[LiveTag, ...]
    _label: str
    _instance_start: int
    _instance_end: int

    def __init__(
        self,
        block: Block,
        start: int,
        end: int,
        tags: tuple[LiveTag, ...],
        *,
        reverse_order: bool = False,
        label: str,
        instance_start: int,
        instance_end: int,
    ):
        super().__init__(block=block, start=start, end=end, reverse_order=reverse_order)
        object.__setattr__(self, "_selected_tags", tags)
        object.__setattr__(self, "_label", label)
        object.__setattr__(self, "_instance_start", instance_start)
        object.__setattr__(self, "_instance_end", instance_end)

    @property
    def addresses(self) -> range:
        if not self.reverse_order:
            return range(self.start, self.end + 1)
        return range(self.end, self.start - 1, -1)

    def tags(self) -> list[Tag]:
        result: list[Tag] = list(self._selected_tags)
        if self.reverse_order:
            result.reverse()
        return result

    def reverse(self) -> _SelectedTagRange:
        return _SelectedTagRange(
            self.block,
            self.start,
            self.end,
            self._selected_tags,
            reverse_order=not self.reverse_order,
            label=self._label,
            instance_start=self._instance_start,
            instance_end=self._instance_end,
        )

    def __len__(self) -> int:
        return len(self._selected_tags)

    def __iter__(self):
        yield from self.tags()

    def __repr__(self) -> str:
        if self._instance_start == self._instance_end:
            return f"{self._label}.instance({self._instance_start})"
        return f"{self._label}.instance_select({self._instance_start}, {self._instance_end})"


class _StructRuntime:
    """Runtime object returned by `@udt`."""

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
    ):
        _validate_name(name)
        _validate_count(count)
        _validate_fields_present(field_specs)

        self.name = name
        self.count = count
        self.always_number = always_number
        self.readonly = bool(readonly)
        self.external = bool(external)
        self.final = bool(final)
        self.public = bool(public)
        self._structure_kind = kind
        self._pyrung_click_bg_color: str | None = None
        self._original_field_specs = field_specs
        self._field_specs: dict[str, _FieldSpec] = {}
        self._field_order: tuple[str, ...] = tuple(spec.name for spec in field_specs)
        self._blocks: dict[str, Block] = {}

        _validate_field_links(field_specs)

        for field_spec in field_specs:
            self._field_specs[field_spec.name] = field_spec
            block = Block(
                name=f"{name}.{field_spec.name}",
                type=field_spec.type,
                start=1,
                end=self.count,
                retentive=field_spec.retentive,
                address_formatter=(
                    _make_compact_formatter(name, field_spec.name)
                    if self.count == 1 and not self.always_number
                    else _make_formatter(name, field_spec.name)
                ),
                default_factory=_make_default_factory(field_spec.default),
            )
            block._pyrung_structure_runtime = self
            block._pyrung_structure_kind = self._structure_kind
            block._pyrung_structure_name = name
            block._pyrung_structure_field = field_spec.name
            block._pyrung_field_choices = field_spec.choices
            block._pyrung_field_readonly = field_spec.readonly
            block._pyrung_field_external = field_spec.external
            block._pyrung_field_final = field_spec.final
            block._pyrung_field_public = field_spec.public
            block._pyrung_field_physical = field_spec.physical
            block._pyrung_field_link = field_spec.link
            block._pyrung_field_min = field_spec.min
            block._pyrung_field_max = field_spec.max
            block._pyrung_field_uom = field_spec.uom
            self._blocks[field_spec.name] = block

    def clone(
        self,
        name: str,
        *,
        count: int | None = None,
        readonly: bool | None = None,
        external: bool | None = None,
        final: bool | None = None,
        public: bool | None = None,
    ) -> _StructRuntime:
        """Create a copy of this structure with a different base name."""
        return _StructRuntime(
            name=name,
            count=self.count if count is None else count,
            field_specs=self._original_field_specs,
            always_number=self.always_number,
            readonly=self.readonly if readonly is None else readonly,
            external=self.external if external is None else external,
            final=self.final if final is None else final,
            public=self.public if public is None else public,
            kind=self._structure_kind,
        )

    @property
    def fields(self) -> dict[str, Field]:
        return {
            name: Field(
                type=spec.type,
                default=spec.default,
                retentive=spec.retentive,
                choices=spec.choices,
                readonly=spec.readonly,
                external=spec.external,
                final=spec.final,
                public=spec.public,
                physical=spec.physical,
                link=spec.link,
                min=spec.min,
                max=spec.max,
                uom=spec.uom,
            )
            for name, spec in self._field_specs.items()
        }

    @property
    def field_names(self) -> tuple[str, ...]:
        return self._field_order

    def __getitem__(self, index: int) -> InstanceView:
        if not isinstance(index, int):
            raise TypeError(f"The index of {self.name} must be an int, got {type(index).__name__}.")
        if index < 1 or index > self.count:
            raise IndexError(f"{self.name} has no instance {index}. Use 1..{self.count}.")
        return InstanceView(self, index)

    def __getattr__(self, field_name: str) -> Block | LiveTag:
        block = self._blocks.get(field_name)
        if block is None:
            raise AttributeError(f"{self.name} has no field {field_name!r}.")
        if self.count == 1:
            return block[1]
        return block

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}({self.name!r}, count={self.count}, "
            f"fields={self._field_order!r})"
        )


class _DoneAccRuntime(_StructRuntime):
    """Typed structure runtime for built-in Timer/Counter instances."""

    Done: LiveTag
    Acc: LiveTag

    def clone(
        self,
        name: str,
        *,
        count: int | None = None,
        nicknames: Mapping[str, str] | None = None,
        retentive: Mapping[str, bool] | None = None,
        comments: Mapping[str, str] | None = None,
        readonly: bool | None = None,
        external: bool | None = None,
        final: bool | None = None,
        public: bool | None = None,
    ) -> _DoneAccRuntime:
        """Copy this Timer/Counter under *name*.

        ``nicknames`` renames the ``Done``/``Acc`` tags (``count=1`` only).
        ``retentive`` overrides either field's retentive policy.  For example,
        ``retentive={"Acc": True}`` makes a timer's time survive STOP -> RUN.
        ``comments`` sets either field's comment (``count=1`` only).
        """
        clone = _DoneAccRuntime(
            name=name,
            count=self.count if count is None else count,
            field_specs=_with_retentive(self._original_field_specs, retentive),
            always_number=self.always_number,
            readonly=self.readonly if readonly is None else readonly,
            external=self.external if external is None else external,
            final=self.final if final is None else final,
            public=self.public if public is None else public,
            kind=self._structure_kind,
        )
        clone._set_slot_overrides(nicknames, comments)
        return clone

    def _set_slot_overrides(
        self,
        nicknames: Mapping[str, str] | None,
        comments: Mapping[str, str] | None,
    ) -> None:
        if nicknames:
            if self.count != 1:
                raise ValueError("Timer/Counter nickname overrides require count=1.")
            unknown = set(nicknames) - {"Done", "Acc"}
            if unknown:
                fields = ", ".join(sorted(unknown))
                raise ValueError(f"You can set a nickname only on Done and Acc, not on {fields}.")
            for field_name, nickname in nicknames.items():
                if not isinstance(nickname, str) or nickname == "":
                    raise ValueError(
                        f"Timer/Counter nickname for {field_name} must be a non-empty string."
                    )
                self._blocks[field_name].slot(1, name=nickname)
        if comments:
            if self.count != 1:
                raise ValueError("Timer/Counter comment overrides require count=1.")
            unknown = set(comments) - {"Done", "Acc"}
            if unknown:
                fields = ", ".join(sorted(unknown))
                raise ValueError(f"You can set a comment only on Done and Acc, not on {fields}.")
            for field_name, comment in comments.items():
                if not isinstance(comment, str):
                    raise ValueError(f"Timer/Counter comment for {field_name} must be a string.")
                self._blocks[field_name].slot(1, comment=comment)


def _with_retentive(
    field_specs: tuple[_FieldSpec, ...], retentive: Mapping[str, bool] | None
) -> tuple[_FieldSpec, ...]:
    if not retentive:
        return field_specs
    unknown = set(retentive) - {"Done", "Acc"}
    if unknown:
        fields = ", ".join(sorted(unknown))
        raise ValueError(f"You can set retentive only on Done and Acc, not on {fields}.")
    return tuple(
        replace(spec, retentive=bool(retentive[spec.name])) if spec.name in retentive else spec
        for spec in field_specs
    )


class _NamedArrayRuntime(_StructRuntime):
    """Runtime object returned by `@named_array`."""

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
    ):
        _validate_stride(stride)
        if stride < len(field_specs):
            raise ValueError(
                f"stride must be >= declared field count ({len(field_specs)}), got {stride}."
            )

        self.type = type
        self.stride = stride
        self._instance_block = Block(name=name, type=type, start=1, end=count * stride)
        super().__init__(
            name=name,
            count=count,
            field_specs=field_specs,
            always_number=always_number,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
            kind="named_array",
        )

    def clone(
        self,
        name: str,
        *,
        count: int | None = None,
        stride: int | None = None,
        readonly: bool | None = None,
        external: bool | None = None,
        final: bool | None = None,
        public: bool | None = None,
    ) -> _NamedArrayRuntime:
        """Create a copy of this named array with a different base name."""
        return _NamedArrayRuntime(
            name=name,
            type=self.type,
            count=self.count if count is None else count,
            stride=self.stride if stride is None else stride,
            field_specs=self._original_field_specs,
            always_number=self.always_number,
            readonly=self.readonly if readonly is None else readonly,
            external=self.external if external is None else external,
            final=self.final if final is None else final,
            public=self.public if public is None else public,
        )

    def hardware_span(self, hw_start: int) -> tuple[int, int]:
        """Return (start, end) for an inclusive hardware select range."""
        return (hw_start, hw_start + self.count * self.stride - 1)

    def map_to(self, target: BlockRange) -> list[MappingEntry]:
        """Map this named-array layout to a hardware range."""
        if not isinstance(target, BlockRange):
            raise TypeError("named_array.map_to target must be a BlockRange.")

        hardware_addresses = tuple(target.addresses)
        expected = self.count * self.stride
        if len(hardware_addresses) != expected:
            raise ValueError(
                f"named_array {self.name!r} expects {expected} hardware slots, "
                f"received {len(hardware_addresses)}."
            )

        if len(self._field_order) == 1 and self.stride == 1:
            field_name = self._field_order[0]
            return [self._blocks[field_name].map_to(target)]

        entries: list[MappingEntry] = []
        for index in range(1, self.count + 1):
            base = (index - 1) * self.stride
            for offset, field_name in enumerate(self._field_order):
                logical = self._blocks[field_name][index]
                hardware = target.block[hardware_addresses[base + offset]]
                entries.append(logical.map_to(hardware))
        return entries

    def instance(self, index: int) -> BlockRange:
        """Select a single named-array instance as a contiguous BlockRange."""
        return self._instance_range(index, index)

    def instance_select(self, start: int, end: int) -> BlockRange:
        """Select a range of named-array instances as a contiguous BlockRange."""
        return self._instance_range(start, end)

    def _instance_range(self, start: int, end: int) -> BlockRange:
        if not isinstance(start, int) or not isinstance(end, int):
            raise TypeError("instance bounds must be integers.")
        if start < 1 or end < 1 or start > self.count or end > self.count:
            raise IndexError(f"instance bounds {start}..{end} out of range 1..{self.count}.")
        if start > end:
            raise ValueError(f"instance start ({start}) must be <= end ({end}) for {self.name}.")

        tags: list[LiveTag] = []
        for inst in range(start, end + 1):
            for field_name in self._field_order:
                tags.append(self._blocks[field_name][inst])

        raw_start = (start - 1) * self.stride + 1
        raw_end = end * self.stride
        return _SelectedTagRange(
            self._instance_block,
            raw_start,
            raw_end,
            tuple(tags),
            label=self.name,
            instance_start=start,
            instance_end=end,
        )

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}({self.name!r}, {self.type}, count={self.count}, "
            f"stride={self.stride}, fields={self._field_order!r})"
        )


def udt(
    *,
    count: int = 1,
    always_number: bool = False,
    readonly: bool = False,
    external: bool = False,
    final: bool = False,
    public: bool = False,
) -> Callable[[type[Any]], _StructRuntime]:
    """Decorator that builds a mixed-type structured runtime from annotations."""
    _validate_count(count)

    def _decorator(cls: type[Any]) -> _StructRuntime:
        name = cls.__name__
        _validate_name(name)
        field_specs = _parse_udt_fields(
            cls, readonly=readonly, external=external, final=final, public=public
        )
        return _StructRuntime(
            name=name,
            count=count,
            field_specs=field_specs,
            always_number=always_number,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
        )

    return _decorator


def named_array(
    base_type: object,
    *,
    count: int = 1,
    stride: int = 1,
    always_number: bool = False,
    readonly: bool = False,
    external: bool = False,
    final: bool = False,
    public: bool = False,
) -> Callable[[type[Any]], _NamedArrayRuntime]:
    """Decorator that builds a single-type, instance-interleaved structured runtime."""
    _validate_count(count)
    _validate_stride(stride)
    resolved_type = _resolve_annotation(base_type, "base_type")

    def _decorator(cls: type[Any]) -> _NamedArrayRuntime:
        name = cls.__name__
        _validate_name(name)
        field_specs = _parse_named_array_fields(
            cls,
            resolved_type,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
        )
        return _NamedArrayRuntime(
            name=name,
            type=resolved_type,
            count=count,
            stride=stride,
            field_specs=field_specs,
            always_number=always_number,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
        )

    return _decorator


# One field as its class declares it, as its name, its type and its raw class attribute.
# The raw class attribute is a value, a Field(), auto() or UNSET. The flags of the call
# fill in what a Field() leaves unset.
_Declaration = tuple[str, TagType, object]


def _parse_udt_fields(
    cls: type[Any],
    *,
    readonly: bool = False,
    external: bool = False,
    final: bool = False,
    public: bool = False,
) -> tuple[_FieldSpec, ...]:
    annotations = getattr(cls, "__annotations__", {})
    if not isinstance(annotations, dict):
        raise TypeError("UDT annotations must be a dict.")
    return _build_field_specs(
        _udt_declarations(annotations, cls.__dict__),
        source="udt",
        readonly=readonly,
        external=external,
        final=final,
        public=public,
    )


def _udt_declarations(
    annotations: Mapping[str, object], namespace: Mapping[str, object]
) -> tuple[_Declaration, ...]:
    field_annotations = {
        field_name: annotation
        for field_name, annotation in annotations.items()
        if not _is_classvar_annotation(annotation)
    }

    _validate_fields_present(field_annotations)
    _validate_field_names(field_annotations.keys())

    return tuple(
        (
            field_name,
            _resolve_annotation(annotation, field_name),
            namespace.get(field_name, UNSET),
        )
        for field_name, annotation in field_annotations.items()
    )


def _parse_named_array_fields(
    cls: type[Any],
    base_type: TagType,
    *,
    readonly: bool = False,
    external: bool = False,
    final: bool = False,
    public: bool = False,
) -> tuple[_FieldSpec, ...]:
    annotations = getattr(cls, "__annotations__", {})
    return _build_field_specs(
        _named_array_declarations(
            annotations if isinstance(annotations, dict) else {}, cls.__dict__, base_type
        ),
        source="named_array",
        readonly=readonly,
        external=external,
        final=final,
        public=public,
    )


def _named_array_declarations(
    annotations: Mapping[str, object], namespace: Mapping[str, object], base_type: TagType
) -> tuple[_Declaration, ...]:
    classvar_names = {
        field_name
        for field_name, annotation in annotations.items()
        if _is_classvar_annotation(annotation)
    }
    declared = tuple(
        (field_name, base_type, value)
        for field_name, value in namespace.items()
        if not _should_skip_named_array_attr(field_name, value, classvar_names=classvar_names)
    )
    _validate_fields_present(declared)
    _validate_field_names(field_name for field_name, _, _ in declared)
    return declared


def _build_field_specs(
    declared: tuple[_Declaration, ...],
    *,
    source: str,
    readonly: bool = False,
    external: bool = False,
    final: bool = False,
    public: bool = False,
) -> tuple[_FieldSpec, ...]:
    return tuple(
        _build_field_spec(
            field_name,
            field_type,
            raw_default,
            source=source,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
        )
        for field_name, field_type, raw_default in declared
    )


def _is_classvar_annotation(annotation: object) -> bool:
    origin = get_origin(annotation)
    if origin is ClassVar or annotation is ClassVar:
        return True

    if isinstance(annotation, str):
        normalized = annotation.replace(" ", "")
        return (
            normalized == "ClassVar"
            or normalized.startswith("ClassVar[")
            or normalized == "typing.ClassVar"
            or normalized.startswith("typing.ClassVar[")
        )

    return False


def _should_skip_named_array_attr(name: str, value: object, *, classvar_names: set[str]) -> bool:
    if name.startswith("__") and name.endswith("__"):
        return True
    if name in classvar_names:
        return True
    if isinstance(value, (classmethod, staticmethod, property)):
        return True
    return callable(value)


def _build_field_spec(
    field_name: str,
    type: TagType,
    raw_default: object,
    *,
    source: str,
    readonly: bool = False,
    external: bool = False,
    final: bool = False,
    public: bool = False,
) -> _FieldSpec:
    retentive: bool | None = None
    default_spec = raw_default
    choices: ChoiceMap | None = None
    field_readonly = bool(readonly)
    field_external = bool(external)
    field_final = bool(final)
    field_public = bool(public)

    field_physical: Physical | None = None
    field_link: str | None = None
    field_min: int | float | None = None
    field_max: int | float | None = None
    field_uom: str | None = None

    if isinstance(raw_default, Field):
        if raw_default.type is not None and raw_default.type != type:
            if source == "named_array":
                raise ValueError(
                    f"named_array field {field_name!r} declares type {raw_default.type.name}, "
                    f"but the named_array holds {type.name}. Remove the type from Field(), "
                    "or change base_type."
                )
            raise ValueError(
                f"udt field {field_name!r} is annotated as {type.name}, but its Field() "
                f"sets type {raw_default.type.name}. Make the two agree."
            )
        retentive = raw_default.retentive
        default_spec = raw_default.default
        choices = _normalize_choices(
            raw_default.choices,
            tag_type=type,
            owner=f"Field({field_name!r}) choices",
        )
        if raw_default.readonly is not None:
            field_readonly = bool(raw_default.readonly)
        if raw_default.external is not None:
            field_external = bool(raw_default.external)
        if raw_default.final is not None:
            field_final = bool(raw_default.final)
        if raw_default.public is not None:
            field_public = bool(raw_default.public)
        field_physical = raw_default.physical
        field_link = raw_default.link
        field_min = raw_default.min
        field_max = raw_default.max
        field_uom = raw_default.uom

    if retentive is None:
        retentive = _TYPE_DEFAULT_RETENTIVE[type]

    _validate_auto_default_allowed(field_name, default_spec, type)
    return _FieldSpec(
        name=field_name,
        type=type,
        default=default_spec,
        retentive=retentive,
        choices=choices,
        readonly=field_readonly,
        external=field_external,
        final=field_final,
        public=field_public,
        physical=field_physical,
        link=field_link,
        min=field_min,
        max=field_max,
        uom=field_uom,
    )


def _resolve_annotation(annotation: object, field_name: str) -> TagType:
    """Resolve an annotation/base type to TagType.

    *field_name* is ``"base_type"`` when ``named_array()`` passes its base type.
    """
    if isinstance(annotation, TagType):
        return annotation

    if isinstance(annotation, str):
        token = annotation.strip().split(".")[-1].strip().strip("'\"")
        resolved = _STRING_TYPE_MAP.get(token.lower())
        if resolved is not None:
            return resolved
        raise TypeError(_unsupported_annotation(annotation, field_name))

    if isinstance(annotation, type) and issubclass(annotation, _TagTypeBase):
        return annotation._tag_type

    primitive = _PRIMITIVE_TYPE_MAP.get(annotation)
    if primitive is not None:
        return primitive

    raise TypeError(_unsupported_annotation(annotation, field_name))


def _unsupported_annotation(annotation: object, field_name: str) -> str:
    subject = (
        f"named_array base_type {annotation!r}"
        if field_name == "base_type"
        else f"Field {field_name!r} annotation {annotation!r}"
    )
    return (
        f"{subject} is not a tag type. "
        "Use Bool, Int, Dint, Real, Word or Char, or bool, int, float or str."
    )


def _make_default_factory(default_spec: object):
    def _factory(index: int) -> object:
        return resolve_default(default_spec, index)

    return _factory


def _make_formatter(struct_name: str, field_name: str):
    def _formatter(_: str, addr: int) -> str:
        return f"{struct_name}{addr}_{field_name}"

    return _formatter


def _make_compact_formatter(struct_name: str, field_name: str):
    def _formatter(_: str, __: int) -> str:
        return f"{struct_name}_{field_name}"

    return _formatter


def _validate_name(name: str) -> None:
    if not isinstance(name, str) or name.strip() == "":
        raise ValueError("Struct name must be a non-empty string.")


def _validate_count(count: int) -> None:
    if not isinstance(count, int) or count < 1:
        raise ValueError(f"count must be an int >= 1, got {count!r}.")


def _validate_stride(stride: int) -> None:
    if not isinstance(stride, int) or stride < 1:
        raise ValueError(f"stride must be an int >= 1, got {stride!r}.")


def _validate_fields_present(fields: Sized) -> None:
    if len(fields) == 0:
        raise ValueError("At least one field is required.")


def _validate_field_names(field_names: Iterable[str]) -> None:
    for field_name in field_names:
        if field_name in _RESERVED_FIELD_NAMES:
            raise ValueError(f"Field name {field_name!r} is reserved.")


def _validate_auto_default_allowed(field_name: str, default: object, type: TagType) -> None:
    if isinstance(default, AutoDefault) and type not in _NUMERIC_TYPES:
        raise ValueError(
            f"Field {field_name!r} uses auto(), but auto() works only on INT, DINT and "
            f"WORD fields. This field is {type.name}."
        )


def _validate_field_links(field_specs: tuple[_FieldSpec, ...]) -> None:
    field_by_name = {spec.name: spec for spec in field_specs}
    for spec in field_specs:
        if spec.physical is not None and spec.physical.kind != "delay" and spec.link is None:
            raise ValueError(
                f"Field {spec.name!r}: physical {spec.physical.kind} requires link. "
                "Set link= to the command that this feedback answers."
            )
        if spec.link is None:
            continue
        from pyrung.core.harness import NC_TRIGGER, _parse_link_spec

        link_field, trigger_part = _parse_link_spec(spec.link)
        if link_field not in field_by_name:
            raise ValueError(
                f"Field {spec.name!r} links to unknown field {link_field!r}; "
                "links must refer to a field in the same structure."
            )
        en_spec = field_by_name[link_field]
        if trigger_part == NC_TRIGGER:
            if en_spec.type != TagType.BOOL:
                raise ValueError(
                    f"Field {spec.name!r}: ~ marks a normally-closed BOOL enable, but "
                    f"{link_field!r} is {en_spec.type.value}. "
                    f"Use link='{link_field}:0' to drive while it is 0."
                )
        elif trigger_part:
            if en_spec.type == TagType.BOOL:
                raise ValueError(
                    f"Field {spec.name!r}: trigger value {trigger_part!r} is not valid "
                    f"for BOOL enable field {link_field!r}. "
                    f"Use link='{link_field}' to drive while it is on, or "
                    f"link='~{link_field}' while it is off."
                )
            try:
                int(trigger_part)
            except ValueError:
                if en_spec.type == TagType.CHAR:
                    pass
                elif en_spec.choices is None:
                    raise ValueError(
                        f"Field {spec.name!r}: trigger {trigger_part!r} is not an int "
                        f"literal and enable field {link_field!r} has no choices map."
                    ) from None
                else:
                    reverse = {v: k for k, v in en_spec.choices.items()}
                    if trigger_part not in reverse:
                        raise ValueError(
                            f"Field {spec.name!r}: trigger label {trigger_part!r} not "
                            f"found in choices for {link_field!r}. "
                            f"Available: {list(en_spec.choices.values())}."
                        ) from None
        if spec.type != TagType.BOOL:
            continue
        if spec.physical is None:
            raise ValueError(
                f"Field {spec.name!r} is a linked BOOL feedback and requires a physical "
                "response, such as on_delay/off_delay."
            )


# ---------------------------------------------------------------------------
# Structure classes: a subclass declares the fields, and each call makes tags
# ---------------------------------------------------------------------------


def _struct_name(cls: type[_StructClass], name: object, frame: FrameType) -> str:
    """Return the name for a call of *cls*: *name*, or the target of the caller's assignment."""
    if cls._pyrung_declared is None:
        raise TypeError(
            f"{cls.__name__} declares no fields. Subclass it, declare the fields in the "
            "class body, and call the subclass."
        )
    if name is None:
        name = _infer_assignment_name(frame)
        if name is None:
            raise PyrungNameError(
                f"{cls.__name__}() could not read a name from an assignment. "
                f'Pass the name as the first argument, as in {cls.__name__}("Name").'
            )
    if not isinstance(name, str):
        raise TypeError(
            f"The name of a {cls.__name__} must be a string, not {type(name).__name__}."
        )
    return name


class _StructClass(_StructRuntime):
    """Base of `UDT`, `NamedArray`, `Timer` and `Counter`.

    Each subclass reads its fields from its class body once. Each call of the subclass
    makes a new set of tags. The name comes from the first argument. Without one, it
    comes from the variable that the call is assigned to.
    """

    # The fields that a subclass declares, or None on a base class.
    _pyrung_declared: ClassVar[tuple[_Declaration, ...] | None] = None
    _pyrung_source: ClassVar[str] = "udt"

    def __init_subclass__(cls, *, _base: bool = False, **kwargs: Any) -> None:
        super().__init_subclass__()
        if _base:
            return
        for base in cls.__mro__[1:]:
            if base.__dict__.get("_pyrung_declared") is not None:
                root = NamedArray if issubclass(base, NamedArray) else UDT
                raise TypeError(
                    f"You cannot subclass {base.__name__}. It already declares its fields. "
                    f"Subclass {root.__name__} and declare every field in one class."
                )
        if kwargs and not issubclass(cls, NamedArray):
            keywords = ", ".join(f"{key}=" for key in kwargs)
            raise TypeError(
                f"Only NamedArray takes {keywords}. Remove it from class {cls.__name__}, "
                "or subclass NamedArray."
            )
        declared = cls._declare(**kwargs)
        cls._pyrung_declared = declared
        # A field's default is a class attribute. Remove it so that an instance's
        # __getattr__ returns the field's tags.
        for field_name, _, _ in declared:
            if field_name in cls.__dict__:
                delattr(cls, field_name)
        # Build the fields once so that a bad declaration raises here, not at the first call.
        _validate_field_links(cls._field_specs_for())

    @classmethod
    def _declare(cls) -> tuple[_Declaration, ...]:
        return _udt_declarations(inspect.get_annotations(cls), cls.__dict__)

    @classmethod
    def _field_specs_for(
        cls,
        *,
        readonly: bool = False,
        external: bool = False,
        final: bool = False,
        public: bool = False,
    ) -> tuple[_FieldSpec, ...]:
        """Build the fields, with each flag that a field's ``Field()`` leaves unset."""
        assert cls._pyrung_declared is not None
        specs = _build_field_specs(
            cls._pyrung_declared,
            source=cls._pyrung_source,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
        )
        # A tag that is final and readonly raises only when something first reads it.
        # This check raises at the call instead.
        final_names = [spec.name for spec in specs if spec.final and spec.readonly]
        if readonly and final_names:
            names = ", ".join(final_names[:-1]) + " and " if len(final_names) > 1 else ""
            verb = "are" if len(final_names) > 1 else "is"
            raise ValueError(
                f"{cls.__name__}'s {names}{final_names[-1]} {verb} final, and a final tag "
                "cannot be readonly. Drop readonly=."
            )
        return specs

    def __class_getitem__(cls, item: object) -> Any:
        if cls._pyrung_declared is None:
            raise TypeError(
                f"{cls.__name__}[{item!r}] indexes a base class. Subclass {cls.__name__}, "
                "then call the subclass to make the tags."
            )
        raise TypeError(
            f"{cls.__name__}[{item!r}] indexes the class. A class holds no tags. "
            f'Make the tags first with T = {cls.__name__}("T"), then write T[{item!r}].'
        )


class UDT(_StructClass, _base=True):
    """Base class of a structure whose fields can differ in type.

    Annotate each field in the class body, and call the subclass to make the tags::

        class PumpType(UDT):
            Running: Bool
            Flow: Real = Field(retentive=False)

        Pump = PumpType(count=3)

    Each field is a block of *count* tags, such as ``Pump.Running[2]``.
    """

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
    ) -> None:
        cls = type(self)
        name = _struct_name(cls, name, sys._getframe(1))
        _StructRuntime.__init__(
            self,
            name=name,
            count=count,
            field_specs=cls._field_specs_for(
                readonly=readonly, external=external, final=final, public=public
            ),
            always_number=always_number,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
        )


class NamedArray(_StructClass, _NamedArrayRuntime, _base=True):
    """Base class of a structure whose fields share one type and whose instances interleave.

    Give the element type and the stride as class keywords::

        class SlotType(NamedArray, base_type=Int, stride=2):
            Cmd = 0

        Slot = SlotType(count=4)

    Each instance takes *stride* consecutive addresses, and its fields fill them from the
    front.
    """

    _pyrung_source: ClassVar[str] = "named_array"
    _pyrung_base_type: ClassVar[TagType]
    _pyrung_stride: ClassVar[int]

    @classmethod
    def _declare(cls, *, base_type: object = UNSET, stride: int = 1) -> tuple[_Declaration, ...]:
        if base_type is UNSET:
            raise TypeError(
                f"{cls.__name__} needs a base type. Write "
                f"class {cls.__name__}(NamedArray, base_type=Int)."
            )
        _validate_stride(stride)
        resolved_type = _resolve_annotation(base_type, "base_type")
        declared = _named_array_declarations(
            inspect.get_annotations(cls), cls.__dict__, resolved_type
        )
        if stride < len(declared):
            raise ValueError(
                f"stride must be >= declared field count ({len(declared)}), got {stride}."
            )
        cls._pyrung_base_type = resolved_type
        cls._pyrung_stride = stride
        return declared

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
    ) -> None:
        cls = type(self)
        name = _struct_name(cls, name, sys._getframe(1))
        _validate_count(count)
        _NamedArrayRuntime.__init__(
            self,
            name=name,
            type=cls._pyrung_base_type,
            count=count,
            stride=cls._pyrung_stride if stride is None else stride,
            field_specs=cls._field_specs_for(
                readonly=readonly, external=external, final=final, public=public
            ),
            always_number=always_number,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
        )


class _OldInstanceHooks(type):
    """Lets ``Timer`` and ``Counter`` still stand for one count=1 structure each.

    ``Timer.clone(...)``, ``Timer[1]`` and ``Timer.Done`` reach the structure that the
    class keeps in ``_pyrung_old_instance``.
    """

    @property
    def clone(cls) -> Any:
        return cls._old_instance().clone

    @property
    def fields(cls) -> Any:
        return cls._old_instance().fields

    @property
    def field_names(cls) -> Any:
        return cls._old_instance().field_names

    def _old_instance(cls) -> _DoneAccRuntime:
        instance = cls.__dict__.get("_pyrung_old_instance")
        if instance is None:
            raise AttributeError(f"{cls.__name__} is a base class.")
        return instance

    def __getattr__(cls, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return getattr(cls._old_instance(), name)

    def __getitem__(cls, index: int) -> InstanceView:
        return cls._old_instance()[index]


class _DoneAccStruct(_StructClass, _DoneAccRuntime, _base=True, metaclass=_OldInstanceHooks):
    """Base of `Timer` and `Counter`, whose call also sets nicknames, comments and retentive."""

    _pyrung_old_instance: ClassVar[_DoneAccRuntime | None] = None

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
    ) -> None:
        cls = type(self)
        name = _struct_name(cls, name, sys._getframe(1))
        field_specs = cls._field_specs_for(
            readonly=readonly, external=external, final=final, public=public
        )
        _StructRuntime.__init__(
            self,
            name=name,
            count=count,
            field_specs=_with_retentive(field_specs, retentive),
            always_number=always_number,
            readonly=readonly,
            external=external,
            final=final,
            public=public,
        )
        self._set_slot_overrides(nicknames, comments)


# Retentive follows CLICK's banks. T and TD lose their values at STOP -> RUN, and CT and
# CTD keep theirs. ``T = Timer("T", count=500)`` makes a pool the size of CLICK's.


class Timer(_DoneAccStruct):
    """The tags of a timer: ``Done``, ``Acc``, and the ``EN`` and ``TT`` bits.

    ``nicknames`` renames the ``Done`` and ``Acc`` tags, and ``comments`` sets their
    comments (``count=1`` only). ``retentive={"Acc": True}`` keeps the time across
    STOP -> RUN.
    """

    Done: Bool = Field(retentive=False)
    Acc: Int = Field(retentive=False)
    EN: Bool = Field(final=True)
    TT: Bool = Field(final=True)


class Counter(_DoneAccStruct):
    """The tags of a counter: ``Done``, ``Acc``, and the ``CU`` and ``CD`` bits.

    ``nicknames``, ``comments`` and ``retentive`` work as they do for `Timer`.
    """

    Done: Bool = Field(retentive=True)
    Acc: Dint
    CU: Bool = Field(final=True)
    CD: Bool = Field(final=True)


Timer._pyrung_old_instance = Timer("Timer")
Counter._pyrung_old_instance = Counter("Counter")
