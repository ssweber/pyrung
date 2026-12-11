"""Automatically generated module split."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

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

    Click applies the initial value at project download only.  Non-retentive
    registers are then reset to this value on every power-up, so it is the
    correct simulation default.  Retentive registers keep their last value
    across power cycles; codegen suppresses their initial_value and uses the
    type zero instead (handled in collector/emitter, not here).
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
#: Flags that an older pyrung or ClickNick wrote and pyrung does not read. One of them
#: first in a group still makes the group metadata, so the flags after it are read.
_UNREAD_FLAG_TOKENS = frozenset({"lock"})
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
        or first in _UNREAD_FLAG_TOKENS
        or first.startswith("choices=")
        or any(first.startswith(f"{name}=") for name in _VALUE_TOKENS)
        or first.startswith(_OLD_FORM_TOKENS)
    )


def _parse_tag_meta_group(content: str) -> tuple[TagMeta, list[str]] | None:
    """Read one metadata group, or return None if the group is the user's text.

    Return the metadata and the tokens that pyrung does not read, such as ``lock``. The
    caller keeps those tokens in the comment text, because no argument holds them.
    """
    tokens = [token.strip() for token in content.split(",") if token.strip()]
    if not _is_tag_meta(tokens):
        return None

    unread: list[str] = []
    flags: dict[str, bool] = {}
    choices: ChoiceMap | None = None
    link: str | None = None
    physical: str | None = None
    response: dict[str, str | bool] = {}
    system: str | None = None
    min_val: int | float | None = None
    max_val: int | float | None = None
    uom: str | None = None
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

    meta = TagMeta(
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
        **response,  # ty: ignore[invalid-argument-type]
    )
    return meta, unread


def parse_tag_meta(comment: str) -> tuple[TagMeta | None, str]:
    """Split a nickname comment into its bracket metadata and the rest of the text.

    For ``"Tank level [min=0, max=100, uom=gal]"`` it returns a ``TagMeta`` with those
    three fields, and ``"Tank level"``. For a comment with no metadata it returns None
    and the text. A bracket group that is not metadata stays in the text. A token that
    pyrung does not read also stays in the text. For ``"[public, lock]"`` the text is
    ``"[lock]"``. Raise ``ValueError`` if the comment sets ``choices=`` twice or a value
    that the field does not accept.
    """
    if comment == "":
        return None, ""

    remaining_parts: list[str] = []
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
        group = _parse_tag_meta_group(match.group()[1:-1].strip())
        if group is None:
            remaining_parts.append(match.group())
        else:
            parsed, unread = group
            if unread:
                # No argument holds these tokens, so they stay in the text. A group that
                # holds nothing else stays as it was written.
                kept = f"[{', '.join(unread)}]" if parsed != TagMeta() else match.group()
                remaining_parts.append(kept)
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
        **response,  # ty: ignore[invalid-argument-type]
    ), remaining_text


def _unknown_meta_tokens(comment: str) -> list[str]:
    """Return the tokens in *comment*'s metadata groups that pyrung does not know.

    Such a token is most likely a misspelt flag, as ``finall`` in ``[readonly, finall]``.
    ``lock`` is left out, because older versions of pyrung and ClickNick wrote it.
    """
    unknown: list[str] = []
    for match in _TAG_META_GROUP_RE.finditer(comment):
        group = _parse_tag_meta_group(match.group()[1:-1].strip())
        if group is not None:
            unknown.extend(token for token in group[1] if token not in _UNREAD_FLAG_TOKENS)
    return unknown


def format_tag_meta(meta: TagMeta | None) -> str:
    """Write *meta* as the bracket group that :func:`parse_tag_meta` reads back.

    The result looks like ``"[min=0, max=100, uom=gal]"``. For None, or a ``TagMeta``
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
    return f"[{', '.join(tokens)}]"


#: A marker's colour at the start of a comment's text, as the reader leaves it there.
_LEADING_COLOUR_RE = re.compile(r"""bg="(?P<colour>[^"']+)"(?:\s+|$)""")
#: A bracket group at the start of a comment's text.
_LEADING_GROUP_RE = re.compile(r"\[(?P<content>[^\[\]]*)\]\s*")


def _without_block_marker(comment: str, block_name: str) -> str:
    """Return *comment* without the marker of the block named *block_name*.

    The export writes that marker again from the block. No argument sets the marker's
    ``bg=`` colour, so the colour stays at the start of the text. Any other marker stays
    where it was.
    """
    parsed = parse_block_tag(comment)
    if parsed.name != block_name:
        return comment
    text = parsed.remaining_text.strip()
    if parsed.bg_color is None:
        return text
    return f'bg="{parsed.bg_color}" {text}'.rstrip()


def _extract_address_comment(
    comment: str, block_name: str | None = None
) -> tuple[str, TagMeta | None]:
    """Split an Address Comment into the tag's comment text and its metadata.

    Pass *block_name* when the reader built a block or structure from the row's marker,
    and the text leaves that marker out. The text holds every other part that the reader
    does not turn into an argument.
    """
    if block_name is not None:
        comment = _without_block_marker(comment, block_name)
    meta, remaining_text = parse_tag_meta(comment)
    return remaining_text.strip(), meta


def _compose_address_comment(
    comment: str,
    block_tag: str = "",
    tag_meta: TagMeta | None = None,
) -> str:
    """Join a block marker, metadata and comment text into one Address Comment.

    The reader can leave a marker's colour, or a group of flags that pyrung does not read
    such as ``[lock]``, at the start of the text. This function puts the colour back
    inside an opening marker and the flags back into the metadata group.
    """
    text = comment.strip()
    marker = parse_block_tag(block_tag)
    colour = _LEADING_COLOUR_RE.match(text)
    if (
        colour is not None
        and marker.name is not None
        and marker.tag_type in ("open", "self-closing")
        and marker.bg_color is None
    ):
        block_tag = format_block_tag(marker.name, marker.tag_type, bg_color=colour["colour"])
        text = text[colour.end() :]
    meta_text = format_tag_meta(tag_meta)
    flags = _LEADING_GROUP_RE.match(text)
    if meta_text and flags is not None:
        tokens = [token.strip() for token in flags["content"].split(",")]
        if all(token in _UNREAD_FLAG_TOKENS for token in tokens):
            meta_text = f"{meta_text[:-1]}, {', '.join(tokens)}]"
            text = text[flags.end() :]
    parts = [part for part in (block_tag, meta_text, text) if part]
    return " ".join(parts)


def _is_marker_only_boundary_row(row: AddressRecord, *, block_name: str) -> bool:
    parsed = parse_block_tag(row.comment)
    if parsed.name != block_name:
        return False
    # A colour stays in the slot's comment, so a row that has one is not marker-only.
    if parsed.remaining_text.strip() != "" or parsed.bg_color is not None:
        return False
    if row.nickname != "":
        return False
    if row.retentive != DEFAULT_RETENTIVE[row.memory_type]:
        return False
    logical_type = _tag_type_for_memory_type(row.memory_type)
    return _parse_default(row.initial_value, logical_type) == _parse_default("", logical_type)
