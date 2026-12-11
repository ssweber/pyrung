"""Automatically generated module split."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Literal, NamedTuple

from pyclickplc.addresses import AddressRecord, format_address_display, parse_address
from pyclickplc.banks import BANKS, DEFAULT_RETENTIVE, DataType
from pyclickplc.blocks import BlockRange as ClickBlockRange
from pyclickplc.blocks import format_block_tag, parse_block_tag

from pyrung.core import Block, InputBlock, OutputBlock, TagType
from pyrung.core.physical import PHYSICAL_KEYS, PhysicalKind, kind_of_keys
from pyrung.core.storage import BLANK_CHAR
from pyrung.core.tag import ChoiceMap

from ._errors import OldCommentFormError
from ._types import _BlockImportSpec

_DATA_TYPE_TO_TAG_TYPE: dict[DataType, TagType] = {
    DataType.BIT: TagType.BOOL,
    DataType.INT: TagType.INT,
    DataType.INT2: TagType.DINT,
    DataType.FLOAT: TagType.REAL,
    DataType.HEX: TagType.WORD,
    DataType.TXT: TagType.CHAR,
}

_HARDWARE_BLOCK_CACHE: dict[str, Block | InputBlock | OutputBlock] = {}

_IDENTIFIER_TOKEN_RE = r"[A-Za-z_][A-Za-z0-9_]*"

_EXPLICIT_NAMED_ARRAY_RE = re.compile(
    rf"^(?P<base>{_IDENTIFIER_TOKEN_RE}):named_array(?:\((?P<args>[^)]*)\))?$"
)

_EXPLICIT_UDT_RE = re.compile(
    rf"^(?P<base>{_IDENTIFIER_TOKEN_RE})\.(?P<field>{_IDENTIFIER_TOKEN_RE}):udt$"
)

_EXPLICIT_BLOCK_RE = re.compile(rf"^(?P<base>{_IDENTIFIER_TOKEN_RE}):block$")

_EXPLICIT_BLOCK_START_RE = re.compile(
    rf"^(?P<base>{_IDENTIFIER_TOKEN_RE}):block\((?P<start>start=(?:0|[1-9][0-9]*)|0|[1-9][0-9]*)\)$"
)

_TAG_META_GROUP_RE = re.compile(r"\[[^\[\]]*\]")
_CHOICE_LABEL_RE = re.compile(r"^[A-Za-z0-9_ ]+$")
_CHOICE_VALUE_RE = re.compile(r"^[^:,\|\[\]]+$")
# A ``link=`` value names the enable, which is a tag name or a Click address.  It may end
# with a ``:trigger``, which is a choices label or an integer: ``link=State:SORTING``.
# A leading ``~`` marks a bit enable that drives while it is OFF (``link=~Enable``).  Click
# forbids ``~`` in nicknames, so the prefix is never part of a name.
_LINK_VALUE_RE = re.compile(r"^(?:~[^~:,\|\[\]]+|[^~:,\|\[\]]+(?::[^:,\|\[\]]+)?)$")
_BOOL_CHOICE_PRESET: ChoiceMap = {0: "False", 1: "True"}
_CHOICE_PRESETS: dict[str, ChoiceMap] = {
    "Bool": _BOOL_CHOICE_PRESET,
    "bool": _BOOL_CHOICE_PRESET,
    "BOOL": _BOOL_CHOICE_PRESET,
}


@dataclass(frozen=True)
class TagMeta:
    readonly: bool = False
    choices: ChoiceMap | None = None
    external: bool = False
    final: bool = False
    public: bool = False
    link: str | None = None
    physical: str | None = None
    # The response keys of ``pyrung.core.physical.PHYSICAL_KEYS``, as the comment writes them.
    on_delay: str | None = None
    off_delay: str | None = None
    flasher_on: str | None = None
    flasher_off: str | None = None
    timed: str | None = None
    maintained: bool = False
    toggle: bool = False
    ramp_on: str | None = None
    ramp_off: str | None = None
    approach_to: str | None = None
    approach_rate: str | None = None
    system: str | None = None
    min: int | float | None = None
    max: int | float | None = None
    uom: str | None = None
    # The tokens of a metadata group that pyrung does not read, such as ``lock``, in the
    # order they were written. ``format_tag_meta`` writes them at the end of the group.
    unread: tuple[str, ...] = ()

    def physical_values(self) -> dict[str, str | bool]:
        """Return the response keys that this comment sets, in table order.

        A flag appears as ``True``.
        """
        values: dict[str, str | bool] = {}
        for name in PHYSICAL_KEYS:
            value = getattr(self, name)
            if value is not None and value is not False:
                values[name] = value
        return values

    @property
    def physical_kind(self) -> PhysicalKind | None:
        """Return the kind that the response keys make, or ``None`` if there are none.

        Raise ``ValueError`` if the keys are of two kinds, or if a kind lacks a key that it
        needs.
        """
        return kind_of_keys(self.physical_values())


def _tag_type_for_memory_type(memory_type: str) -> TagType:
    config = BANKS[memory_type]
    return _DATA_TYPE_TO_TAG_TYPE[config.data_type]


def _compress_addresses_to_ranges(addresses: list[int]) -> tuple[tuple[int, int], ...] | None:
    if not addresses:
        return None

    ranges: list[tuple[int, int]] = []
    lo = hi = addresses[0]
    for addr in addresses[1:]:
        if addr == hi + 1:
            hi = addr
            continue
        ranges.append((lo, hi))
        lo = hi = addr
    ranges.append((lo, hi))
    return tuple(ranges)


def _valid_ranges_for_bank(memory_type: str) -> tuple[tuple[int, int], ...] | None:
    config = BANKS[memory_type]
    if config.valid_ranges is not None:
        return config.valid_ranges
    if memory_type not in {"XD", "YD"}:
        return None

    # XD/YD expose a sparse MDB address set where XD0u/YD0u maps to address 1.
    valid_addresses: list[int] = []
    for addr in range(config.min_addr, config.max_addr + 1):
        display = format_address_display(memory_type, addr)
        try:
            parsed_bank, parsed_addr = parse_address(display)
        except ValueError:
            continue
        if parsed_bank == memory_type and parsed_addr == addr:
            valid_addresses.append(addr)
    return _compress_addresses_to_ranges(valid_addresses)


def _hardware_block_for(memory_type: str) -> Block | InputBlock | OutputBlock:
    cached = _HARDWARE_BLOCK_CACHE.get(memory_type)
    if cached is not None:
        return cached

    config = BANKS[memory_type]
    name = config.name
    tag_type = _tag_type_for_memory_type(config.name)
    start = config.min_addr
    end = config.max_addr
    valid_ranges = _valid_ranges_for_bank(memory_type)
    formatter = format_address_display

    if memory_type in {"X", "XD"}:
        block = InputBlock(
            name=name,
            type=tag_type,
            start=start,
            end=end,
            valid_ranges=valid_ranges,
            address_formatter=formatter,
        )
    elif memory_type in {"Y", "YD"}:
        block = OutputBlock(
            name=name,
            type=tag_type,
            start=start,
            end=end,
            valid_ranges=valid_ranges,
            address_formatter=formatter,
        )
    else:
        block = Block(
            name=name,
            type=tag_type,
            start=start,
            end=end,
            retentive=DEFAULT_RETENTIVE[memory_type],
            valid_ranges=valid_ranges,
            address_formatter=formatter,
        )
    _HARDWARE_BLOCK_CACHE[memory_type] = block
    return block


def _parse_default(initial_value: str, tag_type: TagType) -> object:
    """Parse a CSV initial_value string into a typed Python default.

    A download loads no initial value. A CLICK loads the initial value of a non-retentive
    address at each STOP -> RUN, so that value is its simulation default. A CLICK never loads
    the initial value of a retentive address. This function does not read the Retentive cell.
    ``_power_up_default`` does.
    """
    if initial_value == "":
        if tag_type == TagType.BOOL:
            return False
        if tag_type in (TagType.INT, TagType.DINT, TagType.WORD):
            return 0
        if tag_type == TagType.REAL:
            return 0.0
        if tag_type == TagType.CHAR:
            return ""
        return 0

    try:
        if tag_type == TagType.BOOL:
            return initial_value == "1"
        if tag_type in (TagType.INT, TagType.DINT):
            return int(initial_value)
        if tag_type == TagType.REAL:
            return float(initial_value)
        if tag_type == TagType.WORD:
            return int(initial_value, 16)
        if tag_type == TagType.CHAR:
            return initial_value[:1]
    except ValueError:
        pass

    if tag_type == TagType.REAL:
        return 0.0
    if tag_type == TagType.CHAR:
        return ""
    if tag_type == TagType.BOOL:
        return False
    return 0


def _power_up_default(row: AddressRecord, tag_type: TagType) -> object:
    """Return the value that *row*'s address has when a CLICK goes to RUN.

    A CLICK keeps a retentive row's initial value in the project but never loads it. So for a
    retentive row this function returns the type zero. The tag map's export writes the stored
    value back.
    """
    return _parse_default("" if row.retentive else row.initial_value, tag_type)


def _format_default(value: object, tag_type: TagType) -> str:
    if tag_type == TagType.BOOL:
        return "1" if bool(value) else "0"
    if tag_type in (TagType.INT, TagType.DINT):
        if isinstance(value, bool):
            return "1" if value else "0"
        if isinstance(value, int):
            return str(value)
        if isinstance(value, float):
            return str(int(value))
        if isinstance(value, str):
            try:
                return str(int(value))
            except ValueError:
                return "0"
        return "0"
    if tag_type == TagType.REAL:
        if isinstance(value, bool):
            return "1.0" if value else "0.0"
        if isinstance(value, (int, float)):
            return str(float(value))
        if isinstance(value, str):
            try:
                return str(float(value))
            except ValueError:
                return "0.0"
        return "0.0"
    if tag_type == TagType.WORD:
        if isinstance(value, bool):
            return "1" if value else "0"
        if isinstance(value, int):
            return f"{value:X}"
        if isinstance(value, float):
            return f"{int(value):X}"
        if isinstance(value, str):
            try:
                return f"{int(value, 16):X}"
            except ValueError:
                try:
                    return f"{int(value):X}"
                except ValueError:
                    return "0"
        return "0"
    if tag_type == TagType.CHAR:
        # CLICK's export writes the blank as an empty cell.  pyclickplc 0.13.0 writes "" as an
        # empty cell but quotes a NUL into the cell, so the blank goes to it as "".
        if not isinstance(value, str) or value[:1] == BLANK_CHAR:
            return ""
        return value[:1]
    return str(value)


def _parse_structured_block_name(
    name: str,
) -> tuple[
    Literal["plain", "udt", "named_array", "group"],
    str | None,
    str | None,
    int | None,
    int | None,
    str,
    int | None,
    bool | None,
]:
    if name.endswith(":group"):
        base = name[: -len(":group")]
        if base == "":
            raise ValueError(
                f"Invalid group block tag {name!r}. Expected Base:group with a non-empty base name."
            )
        return ("group", base, None, None, None, name, None, None)

    named_array_match = _EXPLICIT_NAMED_ARRAY_RE.fullmatch(name)
    if named_array_match is not None:
        count_val: int | None = None
        stride_val: int | None = None
        explicit_always_number = False
        args_str = named_array_match.group("args")
        if args_str is not None:
            tokens = [t.strip() for t in args_str.split(",") if t.strip()]
            numeric_tokens: list[int] = []
            for token in tokens:
                if token == "always_number":
                    explicit_always_number = True
                elif token.isdigit() and int(token) >= 1:
                    numeric_tokens.append(int(token))
                else:
                    raise ValueError(
                        f"Invalid named_array argument {token!r} in {name!r}. "
                        "Expected positive integers and/or 'always_number'."
                    )
            if len(numeric_tokens) == 1:
                count_val = numeric_tokens[0]
            elif len(numeric_tokens) == 2:
                count_val = numeric_tokens[0]
                stride_val = numeric_tokens[1]
            elif len(numeric_tokens) > 2:
                raise ValueError(
                    f"Too many numeric arguments in {name!r}. "
                    "Expected :named_array, :named_array(count), or :named_array(count,stride)."
                )
        return (
            "named_array",
            named_array_match.group("base"),
            None,
            count_val,
            stride_val,
            name,
            None,
            True if explicit_always_number else None,
        )

    if ":named_array" in name:
        raise ValueError(
            f"Invalid named_array block tag {name!r}. Expected Base:named_array "
            "or Base:named_array(count) or Base:named_array(count,stride)."
        )

    udt_match = _EXPLICIT_UDT_RE.fullmatch(name)
    if udt_match is not None:
        return (
            "udt",
            udt_match.group("base"),
            udt_match.group("field"),
            None,
            None,
            name,
            None,
            None,
        )

    if name.endswith(":udt") or ":udt" in name:
        raise ValueError(
            f"Invalid udt marker {name!r}. Write Base.field:udt, where Base and field are "
            "Python names."
        )

    block_match = _EXPLICIT_BLOCK_RE.fullmatch(name)
    if block_match is not None:
        return ("plain", None, None, None, None, block_match.group("base"), None, None)

    block_start_match = _EXPLICIT_BLOCK_START_RE.fullmatch(name)
    if block_start_match is not None:
        start_token = block_start_match.group("start")
        if start_token.startswith("start="):
            explicit_start = int(start_token.split("=", maxsplit=1)[1])
        else:
            explicit_start = int(start_token)
        return (
            "plain",
            None,
            None,
            None,
            None,
            block_start_match.group("base"),
            explicit_start,
            None,
        )

    if ":block" in name:
        raise ValueError(
            f"Invalid block start tag {name!r}. Expected Base:block, Base:block(n), or "
            "Base:block(start=n)."
        )

    return ("group", name, None, None, None, name, None, None)


def _build_block_spec(rows: list[AddressRecord], block_range: ClickBlockRange) -> _BlockImportSpec:
    start_row = rows[block_range.start_idx]
    end_row = rows[block_range.end_idx]
    memory_type = start_row.memory_type
    if end_row.memory_type != memory_type:
        raise ValueError(
            f"Block {block_range.name!r} spans multiple memory types: "
            f"{memory_type} and {end_row.memory_type}."
        )

    start_addr = min(start_row.address, end_row.address)
    end_addr = max(start_row.address, end_row.address)
    hardware_block = _hardware_block_for(memory_type)
    hardware_range = hardware_block.select(start_addr, end_addr)
    hardware_addresses = tuple(hardware_range.addresses)
    return _BlockImportSpec(
        name=block_range.name,
        memory_type=memory_type,
        start_idx=block_range.start_idx,
        end_idx=block_range.end_idx,
        hardware_range=hardware_range,
        hardware_addresses=hardware_addresses,
        marker_extra=_marker_extra(start_row.comment),
    )


def _default_logical_block_start(hardware_addresses: tuple[int, ...]) -> int:
    if hardware_addresses and hardware_addresses[0] == 0:
        return 0
    return 1


def _parse_tag_meta_value(token: str) -> int | float | str:
    text = token.strip()
    if text == "" or _CHOICE_VALUE_RE.fullmatch(text) is None:
        raise ValueError(f"Invalid bracket metadata choice value {token!r}.")
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def _parse_tag_meta_scalar(token: str, *, field_name: str) -> int | float | str:
    text = token.strip()
    if text == "" or _CHOICE_VALUE_RE.fullmatch(text) is None:
        raise ValueError(f"Invalid bracket metadata {field_name} value {token!r}.")
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def _parse_tag_meta_choices(raw: str) -> ChoiceMap:
    text = raw.strip()
    if text == "":
        raise ValueError("choices= in bracket metadata cannot be empty.")
    if text in _CHOICE_PRESETS:
        return dict(_CHOICE_PRESETS[text])

    choices: ChoiceMap = {}
    for pair in text.split("|"):
        label_text, sep, value_text = pair.partition(":")
        label = label_text.strip()
        if sep != ":" or label == "":
            raise ValueError(f"Invalid bracket metadata choice pair {pair!r}.")
        if _CHOICE_LABEL_RE.fullmatch(label) is None:
            raise ValueError(f"Invalid bracket metadata choice label {label!r}.")
        choices[_parse_tag_meta_value(value_text)] = label

    return choices


_BOOL_FLAG_TOKENS = frozenset({"readonly", "external", "final", "public"})
#: Flags that an older pyrung or ClickNick wrote. pyrung does not read them, but a group that
#: starts with one is metadata, and the reader does not warn about them.
_OLD_FLAG_TOKENS = frozenset({"lock"})
_PHYSICAL_FLAG_TOKENS = frozenset(name for name, key in PHYSICAL_KEYS.items() if key.is_flag)
_PHYSICAL_VALUE_TOKENS = frozenset(name for name, key in PHYSICAL_KEYS.items() if not key.is_flag)
_VALUE_TOKENS = frozenset(
    {"link", "physical", "system", "min", "max", "uom", *_PHYSICAL_VALUE_TOKENS}
)
#: Token starts only an older pyrung wrote. ``upgrade_comment`` rewrites them.
_OLD_FORM_TOKENS = ("profile=",)


def _check_physical(values: dict[str, str | bool], system: str | None) -> None:
    kind_of_keys(values)
    if system is not None and not values:
        raise ValueError(
            "system= in bracket metadata needs a physical key beside it, such as on_delay=."
        )


def _is_tag_meta(tokens: list[str]) -> bool:
    """Return True when a ``[...]`` group of *tokens* holds metadata, not the user's own text.

    The first token that is not ``toggle`` or ``maintained`` decides.  Those two words are
    common in a note (``Selector switch [maintained]``), and a flag alone is never metadata.
    """
    first = next((token for token in tokens if token not in _PHYSICAL_FLAG_TOKENS), None)
    if first is None:
        return False
    return (
        first in _BOOL_FLAG_TOKENS
        or first in _OLD_FLAG_TOKENS
        or first.startswith("choices=")
        or any(first.startswith(f"{name}=") for name in _VALUE_TOKENS)
        or first.startswith(_OLD_FORM_TOKENS)
    )


def _parse_tag_meta_group(content: str) -> TagMeta | None:
    tokens = [token.strip() for token in content.split(",") if token.strip()]
    if not _is_tag_meta(tokens):
        return None

    flags: dict[str, bool] = {}
    choices: ChoiceMap | None = None
    link: str | None = None
    physical: str | None = None
    response: dict[str, str | bool] = {}
    system: str | None = None
    min_val: int | float | None = None
    max_val: int | float | None = None
    uom: str | None = None
    unread: list[str] = []
    for token in tokens:
        if token in _BOOL_FLAG_TOKENS:
            flags[token] = True
            continue
        if token in _PHYSICAL_FLAG_TOKENS:
            response[token] = True
            continue
        if token.startswith(_OLD_FORM_TOKENS):
            raise OldCommentFormError(token)
        if token.startswith("choices="):
            if choices is not None:
                raise ValueError("Bracket metadata can give choices= only once.")
            choices = _parse_tag_meta_choices(token.split("=", maxsplit=1)[1])
            continue
        if token.startswith("link="):
            # ``Tag:trigger`` fails the scalar grammar because of its ``:``.  So check the
            # whole value against the link grammar.
            link = token.split("=", maxsplit=1)[1].strip()
            if _LINK_VALUE_RE.fullmatch(link) is None:
                raise ValueError(f"Invalid bracket metadata link value {link!r}.")
            continue
        key, sep, value = token.partition("=")
        key = key.strip()
        if sep == "=" and key in _PHYSICAL_FLAG_TOKENS:
            raise ValueError(f"Bracket metadata {key} is a bare flag. Write {key} without a value.")
        if sep == "=" and key in _PHYSICAL_VALUE_TOKENS:
            text = value.strip()
            if text == "" or _CHOICE_VALUE_RE.fullmatch(text) is None:
                raise ValueError(f"Invalid bracket metadata {key} value {value!r}.")
            PHYSICAL_KEYS[key].parse(text)
            response[key] = text
            continue
        if sep == "=" and key in _VALUE_TOKENS:
            parsed_value = _parse_tag_meta_scalar(value, field_name=key)
            if key in ("physical", "system", "uom"):
                parsed_text = str(parsed_value)
                if key == "physical":
                    physical = parsed_text
                elif key == "system":
                    system = parsed_text or None
                else:
                    uom = parsed_text
            elif key == "min":
                if not isinstance(parsed_value, (int, float)) or isinstance(parsed_value, bool):
                    raise ValueError(f"Invalid bracket metadata min value {value!r}.")
                min_val = parsed_value
            elif key == "max":
                if not isinstance(parsed_value, (int, float)) or isinstance(parsed_value, bool):
                    raise ValueError(f"Invalid bracket metadata max value {value!r}.")
                max_val = parsed_value
            continue
        unread.append(token)

    return TagMeta(
        readonly=flags.get("readonly", False),
        choices=choices,
        external=flags.get("external", False),
        final=flags.get("final", False),
        public=flags.get("public", False),
        link=link,
        physical=physical,
        system=system,
        min=min_val,
        max=max_val,
        uom=uom,
        unread=tuple(unread),
        **response,  # ty: ignore[invalid-argument-type]
    )


def parse_tag_meta(comment: str) -> tuple[TagMeta | None, str]:
    """Split a nickname comment into its bracket metadata and the rest of the text.

    For ``"Tank level [min=0, max=100, uom=gal]"`` it returns a ``TagMeta`` with those
    three fields, and ``"Tank level"``. For a comment with no metadata it returns None
    and the text. A bracket group that is not metadata stays in the text. A token of a
    metadata group that pyrung does not read goes to ``TagMeta.unread``, so
    ``"[readonly, lock]"`` returns ``TagMeta(readonly=True, unread=("lock",))``. Raise
    ``ValueError`` if the comment sets ``choices=`` twice or a value that the field
    does not accept.
    """
    if comment == "":
        return None, ""

    remaining_parts: list[str] = []
    unread: list[str] = []
    readonly = False
    choices: ChoiceMap | None = None
    external = False
    final = False
    public = False
    link: str | None = None
    physical: str | None = None
    response: dict[str, str | bool] = {}
    system: str | None = None
    min_val: int | float | None = None
    max_val: int | float | None = None
    uom: str | None = None
    cursor = 0

    for match in _TAG_META_GROUP_RE.finditer(comment):
        remaining_parts.append(comment[cursor : match.start()])
        parsed = _parse_tag_meta_group(match.group()[1:-1].strip())
        if parsed is None:
            remaining_parts.append(match.group())
        else:
            readonly = readonly or parsed.readonly
            external = external or parsed.external
            final = final or parsed.final
            public = public or parsed.public
            if parsed.link is not None:
                link = parsed.link
            if parsed.physical is not None:
                physical = parsed.physical
            response.update(parsed.physical_values())
            if parsed.system is not None:
                system = parsed.system
            if parsed.min is not None:
                min_val = parsed.min
            if parsed.max is not None:
                max_val = parsed.max
            if parsed.uom is not None:
                uom = parsed.uom
            if parsed.choices is not None:
                if choices is not None:
                    raise ValueError("Bracket metadata can give choices= only once.")
                choices = parsed.choices
            unread.extend(parsed.unread)
        cursor = match.end()

    remaining_parts.append(comment[cursor:])
    remaining_text = re.sub(r"[ \t]{2,}", " ", "".join(remaining_parts)).strip()
    _check_physical(response, system)
    if (
        not readonly
        and choices is None
        and not external
        and not final
        and not public
        and link is None
        and physical is None
        and not response
        and system is None
        and min_val is None
        and max_val is None
        and uom is None
        and not unread
    ):
        return None, remaining_text
    return TagMeta(
        readonly=readonly,
        choices=choices,
        external=external,
        final=final,
        public=public,
        link=link,
        physical=physical,
        system=system,
        min=min_val,
        max=max_val,
        uom=uom,
        unread=tuple(unread),
        **response,  # ty: ignore[invalid-argument-type]
    ), remaining_text


def format_tag_meta(meta: TagMeta | None) -> str:
    """Write *meta* as the bracket group that :func:`parse_tag_meta` reads back.

    The result looks like ``"[min=0, max=100, uom=gal]"``. The tokens of
    ``TagMeta.unread`` come last, as in ``"[readonly, lock]"``. For None, or a ``TagMeta``
    with every field unset, it returns ``""``. Raise ``ValueError`` if a value can't be
    written in a comment, or if a physical flag has no ``link=`` or ``physical=``.
    """
    if meta is None:
        return ""
    response = meta.physical_values()
    if (
        not meta.readonly
        and meta.choices is None
        and not meta.external
        and not meta.final
        and not meta.public
        and meta.link is None
        and meta.physical is None
        and not response
        and meta.system is None
        and meta.min is None
        and meta.max is None
        and meta.uom is None
        and not meta.unread
    ):
        return ""

    tokens: list[str] = []
    if meta.readonly:
        tokens.append("readonly")
    if meta.external:
        tokens.append("external")
    if meta.final:
        tokens.append("final")
    if meta.public:
        tokens.append("public")
    if meta.link is not None:
        if _LINK_VALUE_RE.fullmatch(meta.link) is None:
            raise ValueError(f"Invalid bracket metadata link value {meta.link!r}.")
        tokens.append(f"link={meta.link}")
    if meta.physical is not None:
        if _CHOICE_VALUE_RE.fullmatch(meta.physical) is None:
            raise ValueError(f"Invalid bracket metadata physical value {meta.physical!r}.")
        tokens.append(f"physical={meta.physical}")
    _check_physical(response, meta.system)
    for name, value in response.items():
        key = PHYSICAL_KEYS[name]
        if key.is_flag:
            tokens.append(name)
            continue
        text = str(value)
        if _CHOICE_VALUE_RE.fullmatch(text) is None:
            raise ValueError(f"Invalid bracket metadata {name} value {text!r}.")
        key.parse(text)
        tokens.append(f"{name}={text}")
    if meta.system is not None:
        if _CHOICE_VALUE_RE.fullmatch(meta.system) is None:
            raise ValueError(f"Invalid bracket metadata system value {meta.system!r}.")
        tokens.append(f"system={meta.system}")
    if meta.min is not None:
        tokens.append(f"min={meta.min}")
    if meta.max is not None:
        tokens.append(f"max={meta.max}")
    if meta.uom is not None:
        if _CHOICE_VALUE_RE.fullmatch(meta.uom) is None:
            raise ValueError(f"Invalid bracket metadata uom value {meta.uom!r}.")
        tokens.append(f"uom={meta.uom}")
    if meta.choices is not None:
        if meta.choices == _BOOL_CHOICE_PRESET:
            tokens.append("choices=Bool")
        else:
            pairs: list[str] = []
            for value, label in meta.choices.items():
                if _CHOICE_LABEL_RE.fullmatch(label) is None:
                    raise ValueError(f"Invalid bracket metadata choice label {label!r}.")
                value_text = str(value)
                if _CHOICE_VALUE_RE.fullmatch(value_text) is None:
                    raise ValueError(f"Invalid bracket metadata choice value {value!r}.")
                pairs.append(f"{label}:{value_text}")
            tokens.append(f"choices={'|'.join(pairs)}")
    flags = [name for name in response if PHYSICAL_KEYS[name].is_flag]
    if flags and meta.link is None and meta.physical is None:
        # A flag answers a linked command.  The reader takes a group of flags alone as text.
        raise ValueError(f"{flags[0]} in bracket metadata needs link= or physical= beside it.")
    for token in meta.unread:
        if token != token.strip() or token == "" or re.search(r"[,\[\]]", token):
            raise ValueError(f"Invalid bracket metadata token {token!r}.")
        tokens.append(token)
    return f"[{', '.join(tokens)}]"


class _CommentParts(NamedTuple):
    """An Address Comment, split into the parts that pyrung reads and the rest."""

    #: The user's own text.
    text: str
    #: The metadata that pyrung reads. Its ``unread`` is empty.
    meta: TagMeta | None
    #: The parts that pyrung does not read, for ``comment_extra``.
    extra: str
    #: The metadata tokens that pyrung does not read. ``extra`` ends with them.
    unread: tuple[str, ...]


def _find_marker(comment: str) -> tuple[int, int] | None:
    """Return the start and end of the block marker that ``parse_block_tag`` reads, or None."""
    pos = 0
    while (start := comment.find("<", pos)) != -1:
        end = comment.find(">", start)
        if end == -1:
            return None
        # The slice holds one "<...>" and nothing else. When parse_block_tag reads it with no
        # text left over, the whole slice is a marker.
        parsed = parse_block_tag(comment[start : end + 1])
        if parsed.name is not None and parsed.remaining_text == "":
            return start, end + 1
        pos = start + 1
    return None


def _marker_extra(comment: str) -> str:
    """Return the attributes of *comment*'s opening marker that pyrung does not read.

    For ``<Alarms:block bg="Red">`` it returns ``bg="Red"``, as written.
    """
    span = _find_marker(comment)
    if span is None:
        return ""
    marker = comment[span[0] : span[1]]
    parsed = parse_block_tag(marker)
    assert parsed.name is not None
    if parsed.tag_type == "close":
        return ""
    content = marker[1:-1].strip()
    if parsed.tag_type == "self-closing":
        content = content[:-1].rstrip()
    if content.startswith(parsed.name):
        return content[len(parsed.name) :].strip()
    return f'bg="{parsed.bg_color}"' if parsed.bg_color else ""


def _format_marker(
    name: str, tag_type: Literal["open", "close", "self-closing"], extra: str = ""
) -> str:
    """Return a block marker with *extra*, the attributes that pyrung does not read."""
    if not extra or tag_type == "close":
        return format_block_tag(name, tag_type)
    if tag_type == "self-closing":
        return f"<{name} {extra} />"
    return f"<{name} {extra}>"


def _extract_address_comment(comment: str, block_name: str | None = None) -> _CommentParts:
    """Split an Address Comment into the parts that pyrung reads and the rest.

    Pass *block_name* when the reader made a block or structure from the row's marker.
    The parts leave that marker out, because the export writes it again from the block.
    Any other marker goes to ``extra`` as written. A group of the metadata tokens that
    pyrung does not read follows it, such as ``[lock]``.
    """
    extra: list[str] = []
    span = _find_marker(comment)
    if span is not None:
        marker = comment[span[0] : span[1]]
        if parse_block_tag(marker).name != block_name:
            extra.append(marker)
        comment = comment[: span[0]] + comment[span[1] :]
    meta, text = parse_tag_meta(comment)
    unread: tuple[str, ...] = ()
    if meta is not None and meta.unread:
        unread = meta.unread
        extra.append(f"[{', '.join(unread)}]")
        meta = replace(meta, unread=())
        if meta == TagMeta():
            meta = None
    return _CommentParts(text.strip(), meta, " ".join(extra), unread)


#: The group of metadata tokens that pyrung does not read, at the end of ``comment_extra``.
_EXTRA_GROUP_RE = re.compile(r"\[(?P<tokens>[^\[\]]*)\]\s*$")


def _compose_address_comment(
    comment: str,
    block_tag: str = "",
    tag_meta: TagMeta | None = None,
    comment_extra: str = "",
) -> str:
    """Join a block marker, ``comment_extra``, metadata and text into one Address Comment.

    A bracket group at the end of *comment_extra* holds metadata tokens that pyrung does
    not read. They go into the one metadata group, after the tokens that pyrung reads.
    """
    extra = comment_extra.strip()
    group = _EXTRA_GROUP_RE.search(extra)
    tokens = (
        tuple(token.strip() for token in group["tokens"].split(",") if token.strip())
        if group is not None
        else ()
    )
    if group is not None and tokens:
        extra = extra[: group.start()].rstrip()
        meta = tag_meta if tag_meta is not None else TagMeta()
        tag_meta = replace(meta, unread=(*meta.unread, *tokens))
    meta_text = format_tag_meta(tag_meta)
    parts = [part for part in (block_tag, extra, meta_text, comment.strip()) if part]
    return " ".join(parts)


def _is_marker_only_boundary_row(row: AddressRecord, *, block_name: str) -> bool:
    parsed = parse_block_tag(row.comment)
    if parsed.name != block_name:
        return False
    if parsed.remaining_text.strip() != "":
        return False
    if row.nickname != "":
        return False
    if row.retentive != DEFAULT_RETENTIVE[row.memory_type]:
        return False
    logical_type = _tag_type_for_memory_type(row.memory_type)
    return _parse_default(row.initial_value, logical_type) == _parse_default("", logical_type)
