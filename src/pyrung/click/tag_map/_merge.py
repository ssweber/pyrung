"""Three-way merge of nickname CSV rows, so an export keeps what the imported file wrote.

The export rebuilds every row from the program. The program does not hold everything that a
CLICK file can hold, such as hex spelled ``037F``, comment spacing and rows that no tag names.
The merge compares the current export with the export of the program as it was first
generated. Where the two mean the same, the user changed nothing, so the merge writes the
imported file's text.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import replace
from typing import NamedTuple

from pyclickplc.addresses import AddressRecord
from pyclickplc.banks import BANKS, DEFAULT_RETENTIVE
from pyclickplc.blocks import parse_block_tag

from ._parsers import (
    _parse_default,
    _parse_tag_meta_group,
    _tag_type_for_memory_type,
    parse_tag_meta,
)

#: A block marker or a bracket group, the two parts of a comment that are not free text.
_SEGMENT_RE = re.compile(r"<[^<>]*>|\[[^\[\]]*\]")


class _Segment(NamedTuple):
    """One piece of an Address Comment, in the order that the comment holds it."""

    kind: str  # "marker", "meta" or "text"
    text: str
    #: The tokens of a metadata group, as written. Empty for the other kinds.
    tokens: tuple[str, ...] = ()


class _Parts(NamedTuple):
    """What an Address Comment means, part by part, for comparing two exports."""

    markers: tuple[str, ...]
    #: Each metadata token by its key, the part before ``=``.
    meta: dict[str, str]
    text: str


def _meta_tokens(group: str) -> tuple[str, ...] | None:
    """Return the tokens of the bracket group *group*, or None if it is the user's text."""
    content = group[1:-1].strip()
    try:
        if _parse_tag_meta_group(content) is None:
            return None
    except ValueError:
        return None
    return tuple(token.strip() for token in content.split(",") if token.strip())


def _segments(comment: str) -> list[_Segment]:
    """Split *comment* into markers, metadata groups and text, keeping every character."""
    found: list[_Segment] = []
    cursor = 0
    for match in _SEGMENT_RE.finditer(comment):
        piece = match.group()
        if piece.startswith("<"):
            parsed = parse_block_tag(piece)
            if parsed.name is None or parsed.remaining_text != "":
                continue
            segment = _Segment("marker", piece)
        else:
            tokens = _meta_tokens(piece)
            if tokens is None:
                continue
            segment = _Segment("meta", piece, tokens)
        if match.start() > cursor:
            found.append(_Segment("text", comment[cursor : match.start()]))
        found.append(segment)
        cursor = match.end()
    if cursor < len(comment):
        found.append(_Segment("text", comment[cursor:]))
    return found


def _token_key(token: str) -> str:
    return token.split("=", 1)[0].strip()


def _squeeze(text: str) -> str:
    return " ".join(text.split())


def _parts(comment: str) -> _Parts:
    segments = _segments(comment)
    meta: dict[str, str] = {}
    for segment in segments:
        for token in segment.tokens:
            meta.setdefault(_token_key(token), token)
    return _Parts(
        markers=tuple(_squeeze(s.text) for s in segments if s.kind == "marker"),
        meta=meta,
        text=_squeeze(" ".join(s.text for s in segments if s.kind == "text")),
    )


def _merge_comment(base: str, base_export: str, current: str) -> str:
    """Return the comment of *base* with each part that *current* changed from *base_export*.

    The parts are the block markers as one group, each metadata token and the free text. For
    a part that the user did not change, the result holds the text that *base* wrote, spacing
    included.
    If ``parse_tag_meta`` refuses the merged comment, the function returns *current*.
    """
    if current == base_export:
        return base
    if base == base_export:
        return current
    old, new = _parts(base_export), _parts(current)
    markers_changed = old.markers != new.markers
    text_changed = old.text != new.text
    # Each key that the current export changed, with its new token or None if it went.
    changed_meta = {
        key: new.meta.get(key)
        for key in old.meta.keys() | new.meta.keys()
        if old.meta.get(key) != new.meta.get(key)
    }
    if not (markers_changed or text_changed or changed_meta):
        return base

    segments = _segments(base)
    in_base = {_token_key(t) for s in segments for t in s.tokens}
    added = [new.meta[k] for k in new.meta if k in changed_meta and k not in in_base]
    last_meta = max((i for i, s in enumerate(segments) if s.kind == "meta"), default=None)

    pieces: list[str] = []
    after_markers = 0
    markers_placed = text_placed = False
    for index, segment in enumerate(segments):
        if segment.kind == "marker":
            if not markers_changed:
                pieces.append(segment.text)
            elif not markers_placed:
                pieces.extend(new.markers)
                markers_placed = True
            after_markers = len(pieces)
        elif segment.kind == "meta":
            tokens: list[str] = []
            for token in segment.tokens:
                key = _token_key(token)
                if key not in changed_meta:
                    tokens.append(token)
                    continue
                replacement = changed_meta.pop(key)
                if replacement is not None:
                    tokens.append(replacement)
            if index == last_meta:
                tokens.extend(added)
            if tokens == list(segment.tokens):
                pieces.append(segment.text)
            elif tokens:
                pieces.append(f"[{', '.join(tokens)}]")
        elif text_changed:
            if segment.text.strip() and not text_placed:
                pieces.append(new.text)
                text_placed = True
        elif segment.text.strip():
            pieces.append(segment.text.strip())

    if markers_changed and not markers_placed:
        pieces[0:0] = new.markers
        after_markers = len(new.markers)
    if last_meta is None and added:
        # The base has no metadata group. The new one goes after the markers.
        pieces.insert(after_markers, f"[{', '.join(added)}]")
    if text_changed and not text_placed and new.text:
        pieces.append(new.text)

    merged = " ".join(piece for piece in pieces if piece)
    try:
        parse_tag_meta(merged)
    except ValueError:
        return current
    return merged


def _blank_row(record: AddressRecord) -> AddressRecord:
    """Return the row of *record*'s address with nothing set."""
    return AddressRecord(
        memory_type=record.memory_type,
        address=record.address,
        retentive=DEFAULT_RETENTIVE.get(record.memory_type, False),
        data_type=BANKS[record.memory_type].data_type,
    )


def _same_value(memory_type: str, a: str, b: str) -> bool:
    """Return True if the initial values *a* and *b* mean the same for *memory_type*."""
    if a == b:
        return True
    tag_type = _tag_type_for_memory_type(memory_type)
    return _parse_default(a, tag_type) == _parse_default(b, tag_type)


def _is_blank(record: AddressRecord) -> bool:
    return (
        record.nickname == ""
        and record.comment == ""
        and record.retentive == DEFAULT_RETENTIVE.get(record.memory_type, False)
        and _same_value(record.memory_type, record.initial_value, "")
    )


def _merge_nickname(base: str, old: str, new: str, made_up: bool) -> str:
    """Return the merged nickname of one row.

    Pass *made_up* as True when no tag in the program names the slot. The export then
    writes the block's name and the slot number, such as ``Alarms3``. That name changes
    when the block is renamed, but the user never wrote it. A made-up name is never
    written to the result. The result is blank only when the base export wrote the base's
    own name and the program no longer names the slot.
    """
    if new == old:
        return base
    if not made_up:
        return new
    return "" if old == base else base


def _merge_row(
    base: AddressRecord,
    old: AddressRecord,
    new: AddressRecord,
    made_up: bool = False,
    written: bool = False,
) -> AddressRecord:
    """Return *base* with each cell that *new* changed from *old*.

    Pass *written* as True when *new*'s initial value is a default that the user wrote on a
    retentive tag. *old* holds zero there and not *base*'s value, so the merge then compares
    *new* with *base*.
    """
    if new.retentive != old.retentive:
        retentive, initial_value = new.retentive, new.initial_value
    elif written:
        retentive = base.retentive
        same = _same_value(new.memory_type, base.initial_value, new.initial_value)
        initial_value = base.initial_value if same else new.initial_value
    else:
        retentive = base.retentive
        same = _same_value(new.memory_type, old.initial_value, new.initial_value)
        initial_value = base.initial_value if same else new.initial_value
    return replace(
        base,
        nickname=_merge_nickname(base.nickname, old.nickname, new.nickname, made_up),
        comment=_merge_comment(base.comment, old.comment, new.comment),
        initial_value=initial_value,
        retentive=retentive,
    )


def merge_nickname_records(
    base: Mapping[int, AddressRecord],
    base_export: Mapping[int, AddressRecord],
    current: Mapping[int, AddressRecord],
    *,
    made_up: Collection[int] = (),
    written: Collection[int] = (),
) -> dict[int, AddressRecord]:
    """Return the nickname rows that keep *base* wherever *current* did not change it.

    *base* holds the rows of the nickname file that you imported, as written. *base_export*
    holds the export of the program that the import generated, before any edit. *current*
    holds the export of the program as it is now. All three are keyed by address, as
    ``pyclickplc.read_csv`` returns them.

    For each address and each cell, the result holds *base*'s text if *current* means the
    same as *base_export*, and *current*'s text if it does not. An initial value means the
    same when it is the same number, so ``37F`` matches ``037F``. If *current* changes the
    Retentive cell, the result also takes its Initial Value. The Address Comment merges part
    by part: the block markers as one group, each bracket token and the free text. A row that
    one side does not hold counts as a row with nothing set. The result leaves out a row with
    nothing set, unless *base* holds that row as written.

    *made_up* holds the keys of the *current* rows whose nickname the export made from a
    block's name, because no tag names that slot. Such a name is never written. If
    *base_export* wrote *base*'s nickname there, the program no longer names the slot, and
    the result has no nickname.

    *written* holds the keys of the *current* rows of retentive tags that the user gave a
    default. The result holds that default, even when it is zero as in *base_export*.
    """
    merged: dict[int, AddressRecord] = {}
    for key in base.keys() | base_export.keys() | current.keys():
        sample = base.get(key) or base_export.get(key) or current[key]
        blank = _blank_row(sample)
        row_base = base.get(key, blank)
        row = _merge_row(
            row_base,
            base_export.get(key, blank),
            current.get(key, blank),
            made_up=key in made_up,
            written=key in written,
        )
        if row == row_base and key in base:
            merged[key] = base[key]
        elif not _is_blank(row):
            merged[key] = row
    return merged


__all__ = ["merge_nickname_records"]
