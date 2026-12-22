"""Automatically generated nickname CSV helper extraction."""

from __future__ import annotations

import re
import types
import warnings
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast

import pyclickplc
from pyclickplc.addresses import (
    AddressRecord,
    format_address_display,
    get_addr_key,
    parse_address,
)
from pyclickplc.banks import BANKS, DEFAULT_RETENTIVE, MEMORY_TYPE_BASES
from pyclickplc.blocks import compute_all_block_ranges, format_block_tag, parse_block_tag
from pyclickplc.system import AUTOMATIONDIRECT_SYSTEM_NICKNAMES
from pyclickplc.validation import NICKNAME_MAX_LENGTH, validate_nickname

from pyrung.click.system_mappings import SYSTEM_CLICK_NICKNAMES_BY_BANK
from pyrung.core import Block, Counter, Physical, Tag, Timer
from pyrung.core.tag import MappingEntry, _normalize_choices

from ._errors import OldCommentFormError, SystemNicknameRepair, SystemNicknameRepairRequired
from ._merge import merge_nickname_records
from ._parsers import (
    _HARDWARE_BLOCK_CACHE,
    QUIET_FLAGS,
    TagMeta,
    _build_block_spec,
    _CommentParts,
    _compose_address_comment,
    _default_logical_block_start,
    _extract_address_comment,
    _format_default,
    _format_marker,
    _hardware_block_for,
    _is_marker_only_boundary_row,
    _parse_default,
    _parse_structured_block_name,
    _simulation_default,
    _tag_type_for_memory_type,
)
from ._types import StructuredImport, SystemRowSettings, _BlockEntry, _BlockImportSpec

if TYPE_CHECKING:
    from ._map import TagMap

#: Banks of plain data, which snapshot loading and the data provider read.  XD and YD are
#: left out because their addresses are display-indexed.  A caller that also needs timer or
#: counter banks adds them.
_PLAIN_DATA_BANKS = frozenset({"X", "Y", "C", "DS", "DD", "DH", "DF", "TXT"})

#: Banks whose configured slots the nickname CSV export writes.  A T, TD, CT or CTD
#: address that the tag map does not hold has its settings only on its bank.  Generated
#: code sets an SC or SD row with `sc.slot(n, ...)` on the bank, not in the tag map.
_EXPORTED_BANKS = _PLAIN_DATA_BANKS | {"T", "TD", "CT", "CTD", "SC", "SD"}


def _tag_meta_from_hints(
    *,
    choices: object,
    readonly: object,
    external: object = False,
    final: object = False,
    public: object = False,
    physical: object = None,
    link: object = None,
    min: object = None,
    max: object = None,
    uom: object = None,
    owner_name: str | None = None,
) -> TagMeta | None:
    r = bool(readonly)
    e = bool(external)
    f = bool(final)
    p = bool(public)
    physical_obj = cast(Physical | None, physical)
    link_text = cast(str | None, link)
    physical_name: str | None = None
    response: dict[str, str | bool] = {}
    system: str | None = None
    if physical_obj is not None:
        if owner_name is None or physical_obj.name != owner_name:
            physical_name = physical_obj.name
        response = physical_obj.comment_text()
        system = physical_obj.system
    if (
        choices is None
        and not r
        and not e
        and not f
        and not p
        and physical_obj is None
        and link_text is None
        and min is None
        and max is None
        and uom is None
    ):
        return None
    return TagMeta(
        readonly=r,
        choices=cast(dict[int | float | str, str] | None, choices),
        external=e,
        final=f,
        public=p,
        physical=physical_name,
        link=link_text,
        system=system,
        min=cast(int | float | None, min),
        max=cast(int | float | None, max),
        uom=cast(str | None, uom),
        **response,  # ty: ignore[invalid-argument-type]
    )


def _tag_meta_has_physical_details(meta: TagMeta | None) -> bool:
    return meta is not None and bool(meta.physical_values())


def _row_label(row: AddressRecord) -> str:
    return f"{row.nickname or '(no nickname)'} at {format_address_display(row.memory_type, row.address)}"


def _refuse_names_that_differ_in_case(rows: Iterable[AddressRecord], path: str | Path) -> None:
    """Raise ValueError when nicknames differ only in case, or a row repeats an SC or SD nickname.

    CLICK compares nicknames ignoring case, so ``Pump`` and ``pump`` are one name to it.
    CLICK fills in the SC and SD nicknames itself and may repeat one, so an SC or SD row is
    never refused. Another row that repeats an SC or SD nickname is refused.
    """
    seen: dict[str, AddressRecord] = {}
    for row in rows:
        if not row.nickname:
            continue
        first = seen.setdefault(row.nickname.lower(), row)
        if first is row or row.memory_type in {"SC", "SD"}:
            continue
        # Two ordinary rows with the same name get pyrung's own duplicate error further on.
        # That check never sees the system rows, so a repeat of one is refused here.
        if first.nickname == row.nickname and first.memory_type not in {"SC", "SD"}:
            continue
        raise ValueError(
            f"{Path(path).name}: nickname {_row_label(row)} repeats {_row_label(first)}. "
            "CLICK compares nicknames ignoring letter case."
        )


@contextmanager
def _naming(row: AddressRecord) -> Iterator[None]:
    """Prefix a ``ValueError`` with *row*'s nickname and address, so a project load says where."""
    try:
        yield
    except ValueError as exc:
        prefix = f"{_row_label(row)}: "
        if str(exc).startswith(prefix):
            raise
        if isinstance(exc, OldCommentFormError):
            raise OldCommentFormError(exc.token, _row_label(row)) from exc
        raise ValueError(f"{prefix}{exc}") from exc


def _row_comment(row: AddressRecord, block_name: str | None = None) -> _CommentParts:
    """Split *row*'s comment as `_extract_address_comment` does, naming the row on an error."""
    with _naming(row):
        return _extract_address_comment(row.comment, block_name)


def _system_row_settings(row: AddressRecord) -> SystemRowSettings | None:
    """Return what *row* sets at an address that pyrung models as a system tag, or None.

    A bank takes a comment, comment_extra, the final, public and uom flags and an initial
    value at a system point. A row with another flag that pyrung reads, or with a pyrung
    block marker, keeps its whole comment as text. The export then writes the comment as
    the row held it.
    """
    comment, meta, comment_extra, _ = _row_comment(row)
    if _has_pyrung_marker(row.comment) or (
        meta is not None and meta != TagMeta(final=meta.final, public=meta.public, uom=meta.uom)
    ):
        comment, meta, comment_extra = row.comment.strip(), None, ""
    default = None
    if not row.is_default_initial_value:
        default = _parse_default(row.initial_value, _tag_type_for_memory_type(row.memory_type))
    if comment == "" and comment_extra == "" and meta is None and default is None:
        return None
    return SystemRowSettings(comment, meta, default, comment_extra)


def _has_pyrung_marker(comment: str) -> bool:
    """Return True if the marker that *comment* holds is a pyrung block or structure marker."""
    name = parse_block_tag(comment).name
    if name is None:
        return False
    try:
        return _parse_structured_block_name(name)[0] != "group"
    except ValueError:  # a pyrung marker written wrong
        return True


def _system_row_record(
    memory_type: str,
    address: int,
    *,
    comment: str,
    meta: TagMeta | None,
    default: object,
    comment_extra: str = "",
) -> AddressRecord:
    """Return the row of an SC or SD address that pyrung models, with CLICK's own nickname.

    CLICK decides the address's Retentive setting, so the row gets the bank's.
    """
    tag_type = _tag_type_for_memory_type(memory_type)
    return AddressRecord(
        memory_type=memory_type,
        address=address,
        nickname=SYSTEM_CLICK_NICKNAMES_BY_BANK[memory_type][address],
        comment=_compose_address_comment(comment, tag_meta=meta, comment_extra=comment_extra),
        initial_value=_format_default(
            _parse_default("", tag_type) if default is None else default, tag_type
        ),
        retentive=DEFAULT_RETENTIVE[memory_type],
        data_type=BANKS[memory_type].data_type,
    )


def _physical_from_meta_details(meta: TagMeta, *, name: str) -> Physical:
    return Physical.from_text(name, meta.physical_values(), system=meta.system)


def tag_map_from_nickname_file(
    cls,
    path: str | Path,
    *,
    mode: Literal["warn", "strict"] = "warn",
    reserved_system_hardware_keys: frozenset[int],
) -> TagMap:
    """Build a `TagMap` from a Click nickname CSV file.

    Reads the CSV produced by Click Programming Software and reconstructs
    logical-to-hardware mappings:

    - **Explicit semantic markers** (`:block`, `:udt`, `:named_array`) →
      semantic blocks and structures mapped to hardware ranges.
    - **Bare/group markers** (for example ``<Name>`` or ``<Base.field>``) →
      editor grouping only; inner nicknames import as standalone tags.
    - **Standalone nicknames** → individual ``Tag`` objects.
    - ``_D`` suffix pairs (timer/counter accumulators) are linked
      automatically.
    - Initial values and retentive flags are preserved.

    Args:
        path: Path to the Click nickname CSV file.
        mode: What happens to a ``:udt`` group that cannot be one udt, or a
            ``:named_array`` group with a gap before a named field. ``"warn"`` (default)
            imports the udt as plain blocks and the named array as separate tags, and
            records ``structure_warnings``. ``"strict"`` raises ``ValueError``.

    Returns:
        A `TagMap` ready for use with `validate()` and `to_nickname_file()`.

    Raises:
        FileNotFoundError: If the path does not exist.
        ValueError: If the CSV contains conflicting block boundaries or
            mismatched memory types, or if ``mode`` is invalid.
    """
    if mode not in {"warn", "strict"}:
        raise ValueError(f"Invalid mode {mode!r}; expected 'warn' or 'strict'.")

    # Each parse must start with fresh hardware blocks so map_to stamps
    # don't leak between calls (e.g. clicknick rebuilds in the same process).
    _HARDWARE_BLOCK_CACHE.clear()

    records = pyclickplc.read_csv(path)
    # pyclickplc keeps the file as written. CLICK strips the spaces around a nickname.
    # CLICK sets the Retentive cell of SC, SD, XD and YD, so the import reads a Yes that
    # someone typed there as the bank's setting. The export writes the cell back from the
    # file when it gets the file as its base.
    rows = sorted(
        (
            replace(
                row,
                nickname=row.nickname.strip(),
                retentive=row.retentive
                if row.can_edit_retentive
                else DEFAULT_RETENTIVE.get(row.memory_type, False),
            )
            for row in records.values()
        ),
        key=lambda row: (MEMORY_TYPE_BASES[row.memory_type], row.address),
    )
    _refuse_names_that_differ_in_case(rows, path)
    system_repairs = tuple(
        SystemNicknameRepair(
            memory_type=row.memory_type,
            address=row.address,
            current=row.nickname,
            replacement=replacement,
        )
        for row in rows
        if (
            replacement := pyclickplc.canonicalize_system_nickname(
                row.memory_type, row.address, row.nickname
            )
        )
        != row.nickname
    )
    if system_repairs:
        raise SystemNicknameRepairRequired(system_repairs)
    ranges = compute_all_block_ranges(cast(list, rows))

    mappings: list[MappingEntry] = []
    structures: list[StructuredImport] = []
    structure_warnings: list[str] = []
    named_array_spans: dict[str, tuple[str, int, int]] = {}
    seen_names: dict[str, tuple[str, int]] = {}
    covered_rows: set[int] = set()
    gap_rows: set[int] = set()
    unmapped_defaults: dict[tuple[str, int], object] = {}
    unmapped_retentive: dict[tuple[str, int], bool] = {}
    unmapped_comments: dict[tuple[str, int], str] = {}
    system_rows: dict[tuple[str, int], SystemRowSettings] = {}
    seen_semantic_block_names: set[str] = set()
    udt_groups: dict[str, list[tuple[_BlockImportSpec, str]]] = defaultdict(list)
    physical_defs: dict[str, Physical] = {}
    # A misspelt flag would go to comment_extra unseen, so the import warns about it.
    unknown_flags: list[str] = []

    for row in rows:
        row_parts = _row_comment(row)
        unknown_flags.extend(
            f"{token!r} ({_row_label(row)})"
            for token in row_parts.unread
            if token not in QUIET_FLAGS
        )
        tag_meta = row_parts.meta
        if tag_meta is None or tag_meta.physical is None:
            continue
        if not _tag_meta_has_physical_details(tag_meta):
            continue
        with _naming(row):
            physical = _physical_from_meta_details(tag_meta, name=tag_meta.physical)
        existing = physical_defs.get(tag_meta.physical)
        if existing is not None and existing != physical:
            display = format_address_display(row.memory_type, row.address)
            raise ValueError(
                f"physical={tag_meta.physical!r} at {display} conflicts with an earlier row "
                f"that gives physical={tag_meta.physical!r} other details. Give both rows the "
                "same details, or use another name."
            )
        physical_defs[tag_meta.physical] = physical
    if len(unknown_flags) == 1:
        warnings.warn(
            f"pyrung does not know the flag {unknown_flags[0]} in {Path(path).name}. "
            "The export writes it back as it was. Check its spelling.",
            stacklevel=3,
        )
    elif unknown_flags:
        warnings.warn(
            f"pyrung does not know the flags {', '.join(unknown_flags)} in {Path(path).name}. "
            "The export writes each one back as it was. Check their spelling.",
            stacklevel=3,
        )

    from pyrung.core import UDT, Field, NamedArray

    def physical_for_meta(tag_meta: TagMeta | None, *, owner_name: str) -> Physical | None:
        if tag_meta is None:
            return None
        if _tag_meta_has_physical_details(tag_meta):
            if tag_meta.physical is not None:
                return physical_defs[tag_meta.physical]
            return _physical_from_meta_details(tag_meta, name=owner_name)
        if tag_meta.physical is None:
            return None
        physical = physical_defs.get(tag_meta.physical)
        if physical is None:
            raise ValueError(
                f"Physical reference {tag_meta.physical!r} has no definition in this nickname CSV."
            )
        return physical

    nickname_at = {
        format_address_display(row.memory_type, row.address): row.nickname
        for row in rows
        if row.nickname
    }
    nicknames = frozenset(nickname_at.values())

    def link_for_meta(tag_meta: TagMeta | None) -> str | None:
        """Return the meta's ``link=``, with a Click-address enable named by its nickname.

        ``link=Y001`` reads as the nickname at Y001.  A nickname wins, so one that
        looks like an address is kept.  An address with no nickname keeps its
        display form, which is the name codegen gives that slot.
        """
        if tag_meta is None or tag_meta.link is None:
            return None
        nc = "~" if tag_meta.link.startswith("~") else ""
        enable, sep, trigger = tag_meta.link.removeprefix(nc).partition(":")
        if enable in nicknames:
            return tag_meta.link
        try:
            display = format_address_display(*parse_address(enable))
        except ValueError:
            return tag_meta.link
        return f"{nc}{nickname_at.get(display, display)}{sep}{trigger}"

    def physical_owner_name(logical_block: Block, slot_name: str) -> str:
        struct_name = getattr(logical_block, "_pyrung_structure_name", None)
        field_name = getattr(logical_block, "_pyrung_structure_field", None)
        if isinstance(struct_name, str) and isinstance(field_name, str):
            return f"{struct_name}.{field_name}"
        return slot_name

    def register_logical_name(name: str, *, memory_type: str, address: int) -> None:
        existing = seen_names.get(name)
        if existing is None:
            seen_names[name] = (memory_type, address)
            return
        if existing == (memory_type, address):
            return

        existing_display = format_address_display(existing[0], existing[1])
        display = format_address_display(memory_type, address)
        raise ValueError(
            f"Nickname {name!r} at {display} is already used at {existing_display}. Give each "
            "address its own nickname."
        )

    def require_representable_block_nickname(*, memory_type: str, address: int, name: str) -> None:
        display = format_address_display(memory_type, address)
        if name == "":
            return
        is_valid, error = validate_nickname(name)
        if not is_valid:
            raise ValueError(f"The nickname {name!r} at {display} is not valid in CLICK. {error}.")
        existing = seen_names.get(name)
        if existing is not None and existing != (memory_type, address):
            existing_display = format_address_display(existing[0], existing[1])
            raise ValueError(
                f"Nickname {name!r} at {display} is already used at {existing_display}. Give "
                "each address its own nickname."
            )
        seen_names[name] = (memory_type, address)

    def apply_row_settings(
        block: Block, addr: int, row: AddressRecord, block_name: str | None = None
    ) -> None:
        """Copy *row*'s retentive setting, initial value, comment and metadata to one slot.

        *block_name* names the marker that *block* was made from. Any other marker goes to
        the slot's ``comment_extra``.
        """
        sv = block.slot(addr)
        comment, tag_meta, comment_extra, _ = _row_comment(row, block_name)
        meta = tag_meta if tag_meta is not None else TagMeta()
        with _naming(row):
            physical = physical_for_meta(tag_meta, owner_name=physical_owner_name(block, sv.name))
        settings: dict[str, Any] = {
            "retentive": row.retentive,
            "comment": comment,
            "comment_extra": comment_extra,
            "choices": meta.choices,
            "readonly": meta.readonly,
            "external": meta.external,
            "final": meta.final,
            "public": meta.public,
            "physical": physical,
            "link": link_for_meta(tag_meta),
            "min": meta.min,
            "max": meta.max,
            "uom": meta.uom,
        }
        if not row.retentive:
            settings["default"] = _parse_default(row.initial_value, block.type)
        changed = {key: value for key, value in settings.items() if value != getattr(sv, key)}
        if changed:
            with _naming(row):
                block.slot(addr, **changed)

    def apply_block_rows(
        logical_block: Block, spec: _BlockImportSpec, *, plain: bool = False
    ) -> None:
        logical_block.comment_extra = spec.marker_extra
        logical_addresses = tuple(
            logical_block.select(logical_block.start, logical_block.end).addresses
        )
        hardware_to_logical = dict(zip(spec.hardware_addresses, logical_addresses, strict=True))

        for row_idx in range(spec.start_idx, spec.end_idx + 1):
            row = rows[row_idx]
            if row.memory_type != spec.memory_type:
                continue
            logical_addr = hardware_to_logical.get(row.address)
            if logical_addr is None:
                continue
            sv = logical_block.slot(logical_addr)
            if _is_marker_only_boundary_row(row, block_name=spec.name):
                continue

            if row.nickname != "":
                require_representable_block_nickname(
                    memory_type=row.memory_type,
                    address=row.address,
                    name=row.nickname,
                )
                # Name a plain block's slot even when the nickname is the name that the
                # block would make up, such as Pump1. Generated code then writes name=, and
                # the export treats the name as the user's. A structure's field names come
                # from the structure, so renaming the structure must rename them.
                if (plain and not sv.name_overridden) or row.nickname != sv.name:
                    logical_block.slot(logical_addr, name=row.nickname)

            apply_row_settings(logical_block, logical_addr, row, spec.name)

    def inferred_block_start(spec: _BlockImportSpec, explicit_start: int | None) -> int:
        if explicit_start is not None:
            return explicit_start
        return _default_logical_block_start(spec.hardware_addresses)

    def import_plain_block(
        spec: _BlockImportSpec,
        *,
        logical_name: str | None = None,
        explicit_start: int | None = None,
    ) -> None:
        if not spec.hardware_addresses:
            return

        block_start = inferred_block_start(spec, explicit_start)
        logical_block = Block(
            name=spec.name if logical_name is None else logical_name,
            type=_tag_type_for_memory_type(spec.memory_type),
            start=block_start,
            end=block_start + len(spec.hardware_addresses) - 1,
            retentive=DEFAULT_RETENTIVE[spec.memory_type],
        )
        apply_block_rows(logical_block, spec, plain=True)
        mappings.append(logical_block.map_to(spec.hardware_range))

    seen_base_names: dict[str, str] = {}  # base_name → kind label

    def _check_base_name(name: str, kind_label: str) -> None:
        existing = seen_base_names.get(name)
        if existing is not None:
            raise ValueError(f"Name {name!r} used as both {existing} and {kind_label}.")
        seen_base_names[name] = kind_label

    def append_structure(structure: StructuredImport) -> None:
        if any(existing.name == structure.name for existing in structures):
            raise ValueError(
                f"Two structures in the nickname file have the name {structure.name!r}. Rename "
                "one of them."
            )
        structures.append(structure)

    for block_range in ranges:
        spec = _build_block_spec(rows, block_range)
        (
            kind,
            base_name,
            field_name,
            count,
            stride,
            logical_block_name,
            explicit_start,
            explicit_always_number,
        ) = _parse_structured_block_name(spec.name)

        if kind != "group":
            if block_range.name in seen_semantic_block_names:
                raise ValueError(f"Duplicate block definition name {block_range.name!r}.")
            seen_semantic_block_names.add(block_range.name)
            covered_rows.update(range(block_range.start_idx, block_range.end_idx + 1))

        if kind == "plain":
            _check_base_name(logical_block_name, "block")
            import_plain_block(
                spec,
                logical_name=logical_block_name,
                explicit_start=explicit_start,
            )
            continue

        if kind == "group":
            continue

        if kind == "named_array":
            assert base_name is not None
            _check_base_name(base_name, "named_array")

            total_rows = len(spec.hardware_addresses)
            if count is None:
                count = 1
            if stride is None:
                if total_rows % count != 0:
                    raise ValueError(
                        f"Named array {base_name!r} has {total_rows} rows "
                        f"which is not divisible by count={count}."
                    )
                stride = total_rows // count

            expected_span = count * stride
            if total_rows != expected_span:
                raise ValueError(
                    f"Named array {base_name!r} expects span {expected_span}, got {total_rows}."
                )

            address_to_position = {
                address: position
                for position, address in enumerate(spec.hardware_addresses, start=0)
            }
            numbered_pattern = re.compile(
                rf"^{re.escape(base_name)}(?P<instance>[1-9][0-9]*)_(?P<field>[A-Za-z_][A-Za-z0-9_]*)$"
            )
            compact_pattern = (
                re.compile(rf"^{re.escape(base_name)}_(?P<field>[A-Za-z_][A-Za-z0-9_]*)$")
                if count == 1
                else None
            )

            # Determine which naming convention to use.
            if count > 1 or explicit_always_number is True:
                use_always_number = True
            elif explicit_always_number is False:
                use_always_number = False
            else:
                # count==1, no explicit flag — detect from CSV field names.
                has_numbered = False
                has_compact = False
                for row_idx in range(spec.start_idx, spec.end_idx + 1):
                    row = rows[row_idx]
                    if row.memory_type != spec.memory_type or row.nickname == "":
                        continue
                    if address_to_position.get(row.address) is None:
                        continue
                    if _is_marker_only_boundary_row(row, block_name=spec.name):
                        continue
                    if numbered_pattern.fullmatch(row.nickname):
                        has_numbered = True
                    elif compact_pattern is not None and compact_pattern.fullmatch(row.nickname):
                        has_compact = True
                use_always_number = has_numbered and not has_compact

            nickname_pattern = (
                numbered_pattern if use_always_number or count > 1 else compact_pattern
            )
            assert nickname_pattern is not None

            is_compact = not use_always_number and count == 1
            field_offsets: dict[str, int] = {}
            field_rows: dict[tuple[str, int], AddressRecord] = {}
            blank_rows: dict[int, int] = {}  # position -> row index
            for row_idx in range(spec.start_idx, spec.end_idx + 1):
                row = rows[row_idx]
                if row.memory_type != spec.memory_type:
                    continue
                position = address_to_position.get(row.address)
                if position is None:
                    continue
                if row.nickname == "":
                    blank_rows[position] = row_idx
                    continue

                match = nickname_pattern.fullmatch(row.nickname)
                display = format_address_display(row.memory_type, row.address)
                if match is None:
                    if is_compact:
                        expected_fmt = f"{base_name}_{{field}}"
                    else:
                        expected_fmt = f"{base_name}{{instance}}_{{field}}"
                    raise ValueError(
                        f"Named array {base_name!r} row at {display} has invalid nickname "
                        f"{row.nickname!r}; expected {expected_fmt}."
                    )

                if is_compact:
                    instance = 1
                else:
                    instance = int(match.group("instance"))
                field = match.group("field")
                if instance < 1 or instance > count:
                    raise ValueError(
                        f"Named array {base_name!r} row at {display} has instance {instance}; "
                        f"expected range 1..{count}."
                    )

                expected_instance = position // stride + 1
                if instance != expected_instance:
                    raise ValueError(
                        f"Named array {base_name!r} row at {display} maps to instance "
                        f"{expected_instance}, but nickname encodes {instance}."
                    )

                offset = position % stride
                existing_offset = field_offsets.get(field)
                if existing_offset is None:
                    field_offsets[field] = offset
                elif existing_offset != offset:
                    raise ValueError(
                        f"Named array {base_name!r} field {field!r} appears at offset "
                        f"{offset} and {existing_offset}."
                    )

                key = (field, instance)
                if key in field_rows:
                    raise ValueError(
                        f"Named array {base_name!r} has duplicate row for field {field!r} "
                        f"instance {instance} at {display}."
                    )
                field_rows[key] = row
                register_logical_name(
                    row.nickname, memory_type=row.memory_type, address=row.address
                )

            if not field_offsets:
                raise ValueError(
                    f"Named array {base_name!r} did not infer any fields from nicknames."
                )

            if count > 1:
                # Instance 1 defines the template — all fields must appear there.
                instance1_fields = {f for (f, inst) in field_rows if inst == 1}
                if not instance1_fields:
                    raise ValueError(
                        f"Named array {base_name!r} instance 1 has no named fields; "
                        "instance 1 must define the field template."
                    )
                for f, inst in field_rows:
                    if inst > 1 and f not in instance1_fields:
                        raise ValueError(
                            f"Named array {base_name!r} instance {inst} introduces field "
                            f"{f!r} not present in instance 1."
                        )

            ordered_fields_with_offsets = sorted(field_offsets.items(), key=lambda item: item[1])
            for field, offset in ordered_fields_with_offsets:
                for instance in range(1, count + 1):
                    key = (field, instance)
                    row = field_rows.get(key)
                    expected_address = spec.hardware_addresses[(instance - 1) * stride + offset]
                    if row is None:
                        continue
                    if row.address != expected_address:
                        display = format_address_display(row.memory_type, row.address)
                        expected_display = format_address_display(
                            spec.memory_type, expected_address
                        )
                        raise ValueError(
                            f"Named array {base_name!r} field {field!r} instance {instance} "
                            f"maps to {display}, expected {expected_display}."
                        )

            if [offset for _, offset in ordered_fields_with_offsets] != list(
                range(len(ordered_fields_with_offsets))
            ):
                # named_array puts its fields on the first addresses of each instance. So it
                # would put a field that follows a gap on the wrong address.
                if mode == "strict":
                    raise ValueError(
                        f"Named array {base_name!r} has a gap before a named field. Move the "
                        "gap to the end of each instance."
                    )
                structure_warnings.append(
                    f"pyrung imported the named array {base_name!r} as separate tags, because "
                    "it has a gap before a named field."
                )
                # The rows keep the named array's markers, because the export writes none.
                covered_rows.difference_update(range(spec.start_idx, spec.end_idx + 1))
                continue

            runtime_namespace: dict[str, object] = {"__module__": __name__}
            for field, _ in ordered_fields_with_offsets:
                runtime_namespace[field] = Field(retentive=DEFAULT_RETENTIVE[spec.memory_type])
            runtime_type = types.new_class(
                f"{base_name}Type",
                (NamedArray,),
                {"base_type": _tag_type_for_memory_type(spec.memory_type), "stride": stride},
                lambda ns, body=runtime_namespace: ns.update(body),
            )
            inferred_always_number = use_always_number and count == 1
            runtime = runtime_type(
                base_name,
                count=count,
                always_number=inferred_always_number,
                comment_extra=spec.marker_extra,
            )
            runtime_blocks = runtime._blocks

            for field, offset in ordered_fields_with_offsets:
                block = runtime_blocks[field]
                for instance in range(1, count + 1):
                    row = field_rows.get((field, instance))
                    if row is None:
                        blank_idx = blank_rows.pop((instance - 1) * stride + offset, None)
                        if blank_idx is not None and not _is_marker_only_boundary_row(
                            rows[blank_idx], block_name=spec.name
                        ):
                            apply_row_settings(block, instance, rows[blank_idx], spec.name)
                        continue
                    sv = block.slot(instance)
                    if row.nickname != sv.name:
                        block.slot(instance, name=row.nickname)

                    apply_row_settings(block, instance, row, spec.name)

            # What is left is on gap addresses, which the bank holds and no field does.
            gap_rows.update(blank_rows.values())
            covered_rows.difference_update(blank_rows.values())

            mappings.extend(runtime.map_to(spec.hardware_range))
            append_structure(
                StructuredImport(
                    name=base_name,
                    kind="named_array",
                    runtime=runtime,
                    count=count,
                    stride=stride,
                )
            )
            named_array_spans[base_name] = (
                spec.memory_type,
                spec.hardware_addresses[0],
                spec.hardware_addresses[-1],
            )
            continue

        assert kind == "udt"
        assert base_name is not None
        assert field_name is not None
        if base_name not in udt_groups:
            _check_base_name(base_name, "udt")
        udt_groups[base_name].append((spec, field_name))

    for base_name, grouped_specs in udt_groups.items():
        fallback_reason: str | None = None

        field_names = [field_name for _, field_name in grouped_specs]
        if len(set(field_names)) != len(field_names):
            fallback_reason = "two fields have the same name"

        logical_counts = {len(spec.hardware_addresses) for spec, _ in grouped_specs}
        if fallback_reason is None and len(logical_counts) != 1:
            fallback_reason = "its fields cover different numbers of addresses"

        if fallback_reason is None and 0 in logical_counts:
            fallback_reason = "a field has no addresses"

        if fallback_reason is None:
            try:
                runtime_annotations: dict[str, object] = {}
                runtime_fields: dict[str, object] = {}
                for spec, field_name in grouped_specs:
                    runtime_annotations[field_name] = _tag_type_for_memory_type(spec.memory_type)
                    runtime_fields[field_name] = Field(
                        retentive=DEFAULT_RETENTIVE[spec.memory_type]
                    )

                runtime_type = cast(
                    type[UDT],
                    type(
                        f"{base_name}Type",
                        (UDT,),
                        {
                            "__annotations__": runtime_annotations,
                            "__module__": __name__,
                            **runtime_fields,
                        },
                    ),
                )
                count = next(iter(logical_counts))
                runtime = runtime_type(base_name, count=count)
                runtime_blocks = runtime._blocks

                for spec, field_name in grouped_specs:
                    logical_block = runtime_blocks[field_name]
                    apply_block_rows(logical_block, spec)
                    mappings.append(logical_block.map_to(spec.hardware_range))

                append_structure(
                    StructuredImport(
                        name=base_name,
                        kind="udt",
                        runtime=runtime,
                        count=count,
                        stride=None,
                    )
                )
                continue
            except Exception as exc:  # pragma: no cover - defensive fallback
                fallback_reason = str(exc)

        assert fallback_reason is not None
        if mode == "strict":
            raise ValueError(
                f"Cannot import the :udt fields of {base_name!r} as one udt, because "
                f"{fallback_reason}."
            )

        structure_warnings.append(
            f"pyrung imported the :udt fields of {base_name!r} as separate blocks, because "
            f"{fallback_reason}."
        )
        for spec, field_name in grouped_specs:
            import_plain_block(spec, logical_name=f"{base_name}.{field_name}")

    for idx, row in enumerate(rows):
        if idx in covered_rows:
            continue
        if get_addr_key(row.memory_type, row.address) in reserved_system_hardware_keys:
            settings = _system_row_settings(row)
            if settings is not None:
                system_rows[(row.memory_type, row.address)] = settings
            continue
        if row.nickname == "":
            if not row.has_content:
                continue
            key = (row.memory_type, row.address)
            comment = row.comment
            if idx in gap_rows:  # the block marker is not part of the comment
                comment = parse_block_tag(comment).remaining_text.strip()
            if comment != "":
                unmapped_comments[key] = comment
            if not row.is_default_retentive:
                unmapped_retentive[key] = row.retentive
            if not row.retentive and not row.is_default_initial_value:
                logical_type = _tag_type_for_memory_type(row.memory_type)
                unmapped_defaults[key] = _parse_default(row.initial_value, logical_type)
            continue

        register_logical_name(row.nickname, memory_type=row.memory_type, address=row.address)

        memory_type = row.memory_type
        logical_type = _tag_type_for_memory_type(memory_type)
        comment, tag_meta, comment_extra, _ = _row_comment(row)
        with _naming(row):
            logical = Tag(
                name=row.nickname,
                type=logical_type,
                retentive=row.retentive,
                default=_simulation_default(row, logical_type),
                comment=comment,
                comment_extra=comment_extra,
                choices=_normalize_choices(
                    tag_meta.choices if tag_meta is not None else None,
                    tag_type=logical_type,
                    owner=f"{row.nickname!r} choices",
                ),
                readonly=tag_meta.readonly if tag_meta is not None else False,
                external=tag_meta.external if tag_meta is not None else False,
                final=tag_meta.final if tag_meta is not None else False,
                public=tag_meta.public if tag_meta is not None else False,
                physical=physical_for_meta(tag_meta, owner_name=row.nickname),
                link=link_for_meta(tag_meta),
                min=tag_meta.min if tag_meta is not None else None,
                max=tag_meta.max if tag_meta is not None else None,
                uom=tag_meta.uom if tag_meta is not None else None,
            )
        hardware = _hardware_block_for(memory_type)[row.address]
        mappings.append(logical.map_to(hardware))

    mapping = cls(mappings)
    mapping._structures = tuple(structures)
    mapping._structure_by_name = {structure.name: structure for structure in structures}
    mapping._structure_warnings = tuple(structure_warnings)
    mapping._named_array_spans = named_array_spans
    mapping._source_rows = {(row.memory_type, row.address): row for row in rows}
    mapping._source_path = str(path)
    mapping._source_unmapped_defaults = unmapped_defaults
    mapping._source_unmapped_retentive = unmapped_retentive
    mapping._source_unmapped_comments = unmapped_comments
    mapping._source_system_rows = system_rows
    return mapping


def write_tag_map_to_nickname_file(
    self,
    path: str | Path,
    *,
    blocks: Iterable[Any] | None = None,
    base: str | Path | None = None,
    base_export: str | Path | None = None,
) -> int:
    """Write mapped addresses to a Click nickname CSV file.

    Emits one row per mapped hardware address.  Block entries produce
    rows with explicit semantic markers (``:block``, ``:udt``,
    ``:named_array(...)``) or raw grouping tags for non-semantic
    comments. Unmapped addresses are omitted.

    With *base* and *base_export*, the export keeps the imported file. Each cell holds the
    text that *base* wrote, unless the program changed it since *base_export* was written.
    ``merge_nickname_records`` describes the rule. The export then prints one line for each
    row of *base* whose Retentive setting it changed.

    Args:
        path: Destination CSV path. Parent directories must exist.
        blocks: Extra blocks to scan for configured-but-unmapped slots.
            Accepts a ``ClickBlockSet`` or any iterable of blocks;
            non-Block items (e.g. standalone tags) are silently skipped.
            A block that this TagMap maps is skipped, because its rows are written
            already.
        base: The path of the nickname CSV file that you imported.
        base_export: The path of the nickname CSV file that the program wrote right after
            the import, before any edit.

    Returns:
        Number of rows written.

    Raises:
        ValueError: A TXT initial value is one that CLICK cannot take, such as a line
            feed.  pyclickplc refuses to write it.  Also raised if you pass only one of
            *base* and *base_export*.
    """
    from pyrung.click.validation.initial_values import _refuse_txt_initial_values

    if (base is None) != (base_export is None):
        raise ValueError("Pass both base= and base_export=, or neither.")
    records, made_up, unloaded = export_rows(self, blocks=blocks)
    _refuse_txt_initial_values(records.values(), "tag_map", values_from_file(self, records))
    if base is None or base_export is None:
        return pyclickplc.write_csv(path, records)

    imported = pyclickplc.read_csv(base)
    merged = merge_nickname_records(
        imported,
        pyclickplc.read_csv(base_export),
        records,
        made_up=made_up,
        written=unloaded,
    )
    # The check above passed every current row. A refused value here comes from the base file.
    _refuse_txt_initial_values(merged.values(), "tag_map", dict.fromkeys(merged, Path(base).name))
    count = pyclickplc.write_csv(path, merged)
    for line in _retentive_changes(imported, merged, Path(base).name):
        print(line)
    return count


def _retentive_changes(
    imported: dict[int, AddressRecord], exported: dict[int, AddressRecord], base_name: str
) -> list[str]:
    """Return a line for each row of *imported* whose Retentive setting *exported* changes."""
    lines: list[str] = []
    for key, old in sorted(imported.items()):
        if not old.can_edit_retentive:
            continue
        new = exported.get(key)
        retentive = DEFAULT_RETENTIVE[old.memory_type] if new is None else new.retentive
        if retentive == old.retentive:
            continue
        nickname = old.nickname if new is None else new.nickname
        named = f"{old.display_address} ({nickname})" if nickname else old.display_address
        lines.append(
            f"{named}: Retentive is {_yes_no(old.retentive)} in {base_name} and "
            f"{_yes_no(retentive)} in this export."
        )
    return lines


def _yes_no(flag: bool) -> str:
    return "Yes" if flag else "No"


def nickname_records(
    self,
    *,
    blocks: Iterable[Any] | None = None,
) -> dict[int, AddressRecord]:
    """Build the nickname CSV rows ``write_tag_map_to_nickname_file`` writes, keyed by address."""
    return export_rows(self, blocks=blocks).records


def values_from_file(self, records: dict[int, AddressRecord]) -> dict[int, str]:
    """Return the name of the imported nickname file for each row that holds its value.

    A row holds the file's value when its initial value is the one that the file wrote for
    that address. Only the rows of the tags and blocks that this map holds count, because
    ``from_nickname_file`` made them from the file. A bank slot passed in ``blocks=`` never
    counts. Advice about a value from the file says to change the file, because no default
    in the program sets it.
    """
    if self._source_path is None:
        return {}
    held: set[int] = set()
    for entry in self._tag_entries_tuple:
        held.add(get_addr_key(*self._parse_hardware_tag(entry.hardware)))
    for entry in self._block_entries_tuple:
        if not entry.hardware_addresses:
            continue
        hardware = entry.hardware.block
        memory_type, _ = self._parse_hardware_tag(hardware._tag_at(entry.hardware_addresses[0]))
        held.update(get_addr_key(memory_type, address) for address in entry.hardware_addresses)
    name = Path(self._source_path).name
    found: dict[int, str] = {}
    for key, record in records.items():
        source = self._source_rows.get((record.memory_type, record.address))
        if (
            key in held
            and source is not None
            and not source.is_default_initial_value
            and source.initial_value == record.initial_value
        ):
            found[key] = name
    return found


def _made_name_too_long(tag: Tag, *, structure: bool) -> bool:
    """Return True if the export leaves out *tag*'s name, which pyrung made for its slot.

    CLICK refuses a nickname over 24 characters. A block names an unnamed slot after the
    block, and a structure names each instance after the structure and the field. The import
    makes these names again, so the export can leave one out. A structure's first instance
    keeps its name, because the import reads the field's name from it. Validation reports
    that name if it is too long.
    """
    if len(tag.name) <= NICKNAME_MAX_LENGTH:
        return False
    # The block that made the tag. Mapping the tag onto a bank does not change it.
    block = getattr(tag, "_pyrung_home_block", None)
    address = getattr(tag, "_pyrung_home_addr", None)
    if not isinstance(block, Block) or address is None:
        return False
    if block.slot(address).name_overridden or tag.name != block._format_tag_name(address):
        return False
    return not structure or address != block.start


def _wrote_default(tag: Tag) -> bool:
    """Return whether the author wrote a default for the row of *tag*.

    Code that pyrung 0.27.1 and earlier generated has ``slot(2, retentive=True, default=0)``
    for a retentive row of a structure's field, if the field has another default. The
    imported row can hold another value, so that zero does not count.
    """
    if not tag.has_explicit_default:
        return False
    runtime = getattr(tag, "_pyrung_structure_runtime", None)
    if runtime is None:
        return True
    field_block = runtime._blocks[cast(str, tag._pyrung_structure_field)]
    address = cast(int, tag._pyrung_structure_index)
    own = field_block._slot_field(address, "default", None)
    if field_block.retentive or own is None or tag.initial_value != field_block._type_default():
        return True
    # A blank Char is '' in that slot and a NUL in that field, so compare them as written.
    return field_block._factory_default(address) in (None, own)


class ExportRows(NamedTuple):
    """The rows of ``nickname_records``, the made-up nicknames, and the defaults that a CLICK
    never loads.
    """

    records: dict[int, AddressRecord]
    #: The rows whose nickname the block makes for a slot that no tag names, such as
    #: ``Alarms3``. The merge must not write that name, because renaming the block changes it.
    made_up: set[int]
    #: The retentive rows whose initial value the author wrote as a default. A CLICK never
    #: loads it. A value that only the imported file holds does not count.
    unloaded: set[int]


def export_rows(self, *, blocks: Iterable[Any] | None = None) -> ExportRows:
    """Return the rows of ``nickname_records``, with the made-up nicknames and the defaults
    that a CLICK never loads.
    """
    records: dict[int, AddressRecord] = {}
    made_up: set[int] = set()
    unloaded: set[int] = set()

    def block_tag_name_for_entry(entry: _BlockEntry) -> str | None:
        provenance = self._structure_provenance(entry.logical)
        if provenance is not None:
            kind, name, _ = provenance
            if kind == "named_array":
                return None
            if kind == "udt":
                field = cast(str, entry.logical._pyrung_structure_field)
                return f"{name}.{field}:udt"

        default_start = _default_logical_block_start(entry.hardware_addresses)
        if entry.logical.start == default_start:
            return f"{entry.logical.name}:block"
        return f"{entry.logical.name}:block({entry.logical.start})"

    for entry in self._tag_entries_tuple:
        memory_type, address = self._parse_hardware_tag(entry.hardware)
        # A field of a one-instance udt maps as one tag. Its marker keeps it a udt on import.
        # A Timer or Counter is a udt too, but its rows have no marker.
        block_tag = ""
        owner_name = entry.logical.name
        provenance = self._structure_provenance(entry.logical)
        if (
            provenance is not None
            and provenance[0] == "udt"
            and provenance[2].count == 1
            and not isinstance(provenance[2], (Timer, Counter))
        ):
            field_name = cast(str, entry.logical._pyrung_structure_field)
            owner_name = f"{provenance[1]}.{field_name}"
            block_tag = _format_marker(
                f"{owner_name}:udt",
                "self-closing",
                provenance[2]._blocks[field_name].comment_extra,
            )
        tag_meta = _tag_meta_from_hints(
            choices=getattr(entry.logical, "choices", None),
            readonly=getattr(entry.logical, "readonly", False),
            external=getattr(entry.logical, "external", False),
            final=getattr(entry.logical, "final", False),
            public=getattr(entry.logical, "public", False),
            physical=getattr(entry.logical, "physical", None),
            link=getattr(entry.logical, "link", None),
            min=getattr(entry.logical, "min", None),
            max=getattr(entry.logical, "max", None),
            uom=getattr(entry.logical, "uom", None),
            owner_name=owner_name,
        )
        comment = _compose_address_comment(
            entry.logical.comment, block_tag, tag_meta, entry.logical.comment_extra
        )
        # A tag named after its own address (``T101`` at T101) and carrying no
        # metadata gets no nickname.  Its comment, default and retentive flag still
        # round-trip as the row's.  A tag with metadata keeps its name, because a row
        # without a nickname is read back as no tag.
        nickname = entry.logical.name
        if tag_meta is None and nickname == self._hardware_address_name(entry.hardware):
            nickname = ""
        if provenance is not None and _made_name_too_long(entry.logical, structure=True):
            nickname = ""
        # The import gives each standalone tag its default, so that is not the author's.
        from_file = provenance is None and (memory_type, address) in self._source_rows
        if entry.logical.retentive and not from_file and _wrote_default(entry.logical):
            unloaded.add(get_addr_key(memory_type, address))
        records[get_addr_key(memory_type, address)] = AddressRecord(
            memory_type=memory_type,
            address=address,
            nickname=nickname,
            comment=comment,
            initial_value=_format_default(entry.logical.initial_value, entry.logical.type),
            retentive=entry.logical.retentive,
            data_type=BANKS[memory_type].data_type,
        )

    for entry in self._block_entries_tuple:
        if not entry.hardware_addresses:
            continue
        block_tag_name = block_tag_name_for_entry(entry)
        marker_extra = entry.logical.comment_extra
        provenance = self._structure_provenance(entry.logical)
        structure_owner_name: str | None = None
        if provenance is not None:
            kind, name, _ = provenance
            if kind in {"udt", "named_array"}:
                field_name = cast(str, entry.logical._pyrung_structure_field)
                structure_owner_name = f"{name}.{field_name}"
        memory_type, _ = self._parse_hardware_tag(
            entry.hardware.block._tag_at(entry.hardware_addresses[0])
        )
        block_len = len(entry.hardware_addresses)

        for i, (logical_addr, hardware_addr) in enumerate(
            zip(entry.logical_addresses, entry.hardware_addresses, strict=True)
        ):
            slot = entry.logical._tag_at(logical_addr)
            block_tag = ""
            if block_tag_name is not None:
                if block_len == 1:
                    block_tag = _format_marker(block_tag_name, "self-closing", marker_extra)
                elif i == 0:
                    block_tag = _format_marker(block_tag_name, "open", marker_extra)
                elif i == block_len - 1:
                    block_tag = format_block_tag(block_tag_name, "close")

            tag_meta = _tag_meta_from_hints(
                choices=slot.choices,
                readonly=slot.readonly,
                external=slot.external,
                final=slot.final,
                public=slot.public,
                physical=slot.physical,
                link=slot.link,
                min=slot.min,
                max=slot.max,
                uom=slot.uom,
                owner_name=structure_owner_name or slot.name,
            )

            hw_block = entry.hardware.block
            hw_effective = hw_block._effective_slot_name(hardware_addr)
            hw_default = hw_block._format_tag_name(hardware_addr)
            effective_nickname = hw_effective if hw_effective != hw_default else slot.name
            if (
                provenance is None
                and effective_nickname == entry.logical._format_tag_name(logical_addr)
                and not entry.logical.slot(logical_addr).name_overridden
            ):
                made_up.add(get_addr_key(memory_type, hardware_addr))
            if effective_nickname == slot.name and _made_name_too_long(
                slot, structure=provenance is not None
            ):
                effective_nickname = ""

            if slot.retentive and _wrote_default(slot):
                unloaded.add(get_addr_key(memory_type, hardware_addr))
            records[get_addr_key(memory_type, hardware_addr)] = AddressRecord(
                memory_type=memory_type,
                address=hardware_addr,
                nickname=effective_nickname,
                comment=_compose_address_comment(
                    slot.comment, block_tag, tag_meta, slot.comment_extra
                ),
                initial_value=_format_default(slot.initial_value, slot.type),
                retentive=slot.retentive,
                data_type=BANKS[memory_type].data_type,
            )

    for (memory_type, address), settings in self._source_system_rows.items():
        records[get_addr_key(memory_type, address)] = _system_row_record(
            memory_type,
            address,
            comment=settings.comment,
            meta=settings.meta,
            default=settings.default,
            comment_extra=settings.comment_extra,
        )

    # Bank-resident scalars carry identity on the public Click bank slots
    # (installed by generated ``bank.slot(...)`` config or ``map_to`` stamping)
    # and may have no TagMap entry — emit rows for configured slots not already
    # covered.
    # A mapped block has its rows above.  It can have the name of a bank that it is not
    # in, such as a T block for temperatures in DS.
    seen_block_ids = {id(entry.logical) for entry in self._block_entries_tuple}
    all_blocks: list[Block] = []
    if blocks is not None:
        for blk in blocks:
            if not isinstance(blk, Block):
                continue
            bid = id(blk)
            if bid not in seen_block_ids:
                seen_block_ids.add(bid)
                all_blocks.append(blk)
    for bank in all_blocks:
        if bank.name not in _EXPORTED_BANKS:
            continue
        config = BANKS[bank.name]
        valid_ranges = config.valid_ranges or ((config.min_addr, config.max_addr),)
        for address in sorted(bank._configured_addresses()):
            if not any(low <= address <= high for low, high in valid_ranges):
                continue
            addr_key = get_addr_key(bank.name, address)
            if addr_key in records:
                continue
            slot = bank.slot(address)
            tag_meta = _tag_meta_from_hints(
                choices=slot.choices,
                readonly=slot.readonly,
                external=slot.external,
                final=slot.final,
                public=slot.public,
                physical=slot.physical,
                link=slot.link,
                min=slot.min,
                max=slot.max,
                uom=slot.uom,
                owner_name=slot.name,
            )
            # A system point's row always has CLICK's own nickname.
            if bank._is_system_point(address):
                records[addr_key] = _system_row_record(
                    bank.name,
                    address,
                    comment=slot.comment,
                    meta=tag_meta,
                    default=slot.default,
                    comment_extra=slot.comment_extra,
                )
                continue
            nickname = slot.name if slot.name_overridden else ""
            if nickname == "":
                # CLICK names most SC and SD addresses, and its rows always carry that name.
                guidance = AUTOMATIONDIRECT_SYSTEM_NICKNAMES.get((bank.name, address))
                nickname = guidance.nickname if guidance is not None else ""
            if slot.retentive and bank._slot_written_default(address) is not None:
                unloaded.add(addr_key)
            records[addr_key] = AddressRecord(
                memory_type=bank.name,
                address=address,
                nickname=nickname,
                comment=_compose_address_comment(
                    slot.comment, tag_meta=tag_meta, comment_extra=slot.comment_extra
                ),
                initial_value=_format_default(slot.default, bank.type),
                retentive=slot.retentive,
                data_type=BANKS[bank.name].data_type,
            )

    def write_boundary_comment(memory_type: str, address: int, block_tag: str) -> None:
        addr_key = get_addr_key(memory_type, address)
        existing = records.get(addr_key)
        if existing is None:
            records[addr_key] = AddressRecord(
                memory_type=memory_type,
                address=address,
                nickname="",
                comment=block_tag,
                initial_value="",
                retentive=DEFAULT_RETENTIVE[memory_type],
                data_type=BANKS[memory_type].data_type,
            )
            return
        existing_parts = _row_comment(existing)
        records[addr_key] = replace(
            existing,
            comment=_compose_address_comment(
                existing_parts.text, block_tag, existing_parts.meta, existing_parts.extra
            ),
        )

    for structure in self._structures:
        if structure.kind != "named_array":
            continue
        span = self._named_array_spans.get(structure.name)
        if span is None:
            continue

        memory_type, start_address, end_address = span
        stride = cast(int, structure.stride)
        always_number_suffix = (
            ",always_number"
            if getattr(structure.runtime, "always_number", False) and structure.count == 1
            else ""
        )
        # A named array's marker attributes are on each field's block. Any one will do.
        marker_extra = next(iter(structure.runtime._blocks.values())).comment_extra
        block_name = (
            f"{structure.name}:named_array({structure.count},{stride}{always_number_suffix})"
        )
        if structure.count * stride == 1:
            write_boundary_comment(
                memory_type,
                start_address,
                _format_marker(block_name, "self-closing", marker_extra),
            )
            continue

        write_boundary_comment(
            memory_type,
            start_address,
            _format_marker(block_name, "open", marker_extra),
        )
        write_boundary_comment(memory_type, end_address, format_block_tag(block_name, "close"))

    _restore_retentive_initial_values(records, self._source_rows, unloaded)
    return ExportRows(records, made_up, unloaded)


def _restore_retentive_initial_values(
    records: dict[int, AddressRecord],
    source_rows: dict[tuple[str, int], AddressRecord],
    unloaded: set[int],
) -> None:
    """Write each imported retentive row's stored initial value back into *records*.

    The import gives a retentive row the type zero, because a CLICK never loads its initial
    value. The project still stores that value, so the export writes it back. A row keeps its
    exported value if the tag is no longer retentive or the author wrote it a default, zero
    included. *unloaded* holds the keys of the rows with such a default.
    """
    for record_key, record in records.items():
        source = source_rows.get((record.memory_type, record.address))
        if source is None or not (source.retentive and record.retentive):
            continue
        if source.is_default_initial_value or record_key in unloaded:
            continue
        records[record_key] = replace(record, initial_value=source.initial_value)


__all__ = ["nickname_records", "tag_map_from_nickname_file", "write_tag_map_to_nickname_file"]
