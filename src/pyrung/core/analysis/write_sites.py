"""Shared discovery of instruction write destinations.

Instruction classes declare ordinary destinations through ``_writes`` and
runtime status destinations through ``_status_fields``.  Analysis consumers
must read both declarations the same way:

- a sequence contributes its elements;
- a parsed operand contributes the tag, range or pointer inside it, without
  its ``immediate()``;
- a dynamic destination stays unresolved, for its own consumer to resolve.

Two shapes are derived.  A ``FillInstruction`` of a real into TXTs always writes its
text past the end of its range.  A ``CopyInstruction`` can write text over several
elements.  A literal source fixes how many it writes.  A ``to_text()`` copy of a
tag writes as many characters as its value has, so the list holds every element
that the longest text of the source's type reaches.

This module also says which destinations an instruction may leave alone on a scan
where its rung is on (:func:`write_targets_by_certainty`).  Every analysis that asks
whether a write always happens reads that answer.
"""

from __future__ import annotations

import math
import sys
import weakref
from collections.abc import Iterator
from typing import Any, assert_never

from pyrung.core.instruction.conversions import (
    _DINT_MAX,
    _DINT_MIN,
    _INT_MAX,
    _INT_MIN,
    _render_text_from_numeric,
)
from pyrung.core.instruction.data_transfer import (
    BlockCopyInstruction,
    CopyInstruction,
    FillInstruction,
)
from pyrung.core.instruction.operands import (
    ConstArg,
    ExprArg,
    PointerArg,
    TagArg,
    Value,
    operand_object,
)
from pyrung.core.instruction.packing import PackTextInstruction
from pyrung.core.instruction.resolvers import (
    _sequential_tags,
    _termination_char,
    reads_indexed_element,
)
from pyrung.core.memory_block import (
    BlockRange,
    IndirectBlockRange,
    IndirectExprRef,
    IndirectRef,
    block_room,
)
from pyrung.core.storage import REAL_MAX
from pyrung.core.tag import ImmediateRef, Tag, TagType


def _iter_target_leaves(value: Any) -> Iterator[Any]:
    """Yield declared destination leaves without resolving dynamic addresses."""
    value = operand_object(value)
    if value is None:
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_target_leaves(item)
        return
    yield value


#: The values of each type whose text is the longest or the shortest that ``to_text()``
#: writes.  An integer's text grows with its magnitude and a minus sign.  A Real's fixed
#: text grows with its magnitude, and its exponential text with the digits of its
#: exponent.  pyrung keeps a Real at 64-bit precision, so the smallest one has a 3-digit
#: exponent.
_TEXT_EXTREMES: dict[TagType, tuple[Any, ...]] = {
    TagType.BOOL: (False, True),
    TagType.INT: (_INT_MIN, 0, _INT_MAX),
    TagType.DINT: (_DINT_MIN, 0, _DINT_MAX),
    TagType.WORD: (0, 0xFFFF),
    TagType.REAL: (
        *(
            sign * value
            for sign in (1.0, -1.0)
            for value in (REAL_MAX, sys.float_info.min * sys.float_info.epsilon, 0.0, math.inf)
        ),
        math.nan,
    ),
    TagType.CHAR: ("0", "9"),
}


def _source_text_type(source: Value) -> tuple[TagType, bool] | None:
    """Return the type a ``to_text()`` copy formats *source* as, and whether it reads the type.

    The copy formats a tag or a pointer by its type.  It formats an ``immediate()``
    tag by its value alone, as it does a literal.  Return ``None`` for an expression,
    whose text has no bound.
    """
    match source:
        case TagArg(tag=tag, immediate=immediate):
            return tag.type, not immediate
        case PointerArg(ref=ref):
            return ref.block.type, True
        case ExprArg() | ConstArg():
            return None
        case _:
            assert_never(source)


def _to_text_length(instr: CopyInstruction) -> int | None:
    """Return the most characters that a ``to_text()`` copy writes, with its termination code.

    The count comes from the formatter the copy runs, at the values of
    :data:`_TEXT_EXTREMES` for a tag.  A tag's ``min``/``max`` does not narrow it,
    because a CLICK does not honour them.  Return ``None`` for an expression source,
    whose text has no bound.
    """
    converter = instr.convert
    assert converter is not None and converter.mode == "text"
    tail = len(_termination_char(converter.termination_code))

    def length(value: Any, source_tag: Tag | None) -> int:
        try:
            text = _render_text_from_numeric(
                value,
                source_tag=source_tag,
                suppress_zero=converter.suppress_zero,
                pad=None,
                exponential=converter.exponential,
                as_word=bool(converter.hex),
            )
        except (TypeError, ValueError, OverflowError):
            return 0  # the copy raises its fault and writes nothing
        return len(text) + tail

    source = instr.source
    if isinstance(source, ConstArg) and isinstance(source.value, (bool, int, float, str)):
        return length(source.value, None)
    typed = _source_text_type(source)
    if typed is None:
        return None
    source_type, by_type = typed
    source_tag = Tag("_text_source", source_type) if by_type else None
    return max(length(value, source_tag) for value in _TEXT_EXTREMES[source_type])


def _fanout_count(instr: CopyInstruction, dest_type: TagType) -> tuple[int | None, bool]:
    """Return how many elements *instr* writes from its destination on, and whether always.

    The count is ``None`` when it runs to the end of the block.
    """
    source = instr.source
    constant = source.value if isinstance(source, ConstArg) else None
    converter = instr.convert
    if converter is None:
        if isinstance(constant, str) and len(constant) > 1 and dest_type is TagType.CHAR:
            return len(constant), True
        return 1, True
    if converter.mode in {"value", "ascii"}:
        return (len(constant), True) if isinstance(constant, str) else (1, True)
    if converter.mode == "text" and dest_type is TagType.CHAR:
        literal = isinstance(constant, (bool, int, float, str))
        return _to_text_length(instr), literal
    if converter.mode == "binary" and dest_type is TagType.CHAR:
        # A termination code goes into the TXT after the byte.
        return (1 if converter.termination_code is None else 2), True
    return 1, True


def _static_fanout(dest: Tag, count: int | None) -> tuple[Tag, ...]:
    """Return the elements after *dest* that *count* characters from it reach in its block."""
    if count is None:
        count = block_room(dest)
        if count is None:
            # A tag in no block has no end to stop the text at.
            return ()
    if count <= 1:
        return ()
    try:
        return tuple(_sequential_tags(dest, count)[1:])
    except ValueError:
        return ()


def _pointer_fanout(dest: IndirectRef | IndirectExprRef, count: int | None) -> tuple[Any, ...]:
    """Return the elements after a pointer destination, as the addresses ``pointer + k``.

    Each consumer bounds ``block[pointer + k]`` from the pointer, as it bounds the
    destination itself.  Text of no bound covers the rest of the block.
    """
    expr = dest.pointer if isinstance(dest, IndirectRef) else dest.expr
    if count is None:
        return (IndirectBlockRange(dest.block, expr + 1, dest.block.end),)
    return tuple(IndirectExprRef(dest.block, expr + k) for k in range(1, count))


_Fanout = tuple[tuple[Any, ...], tuple[Any, ...]]
#: Per instruction, what its fan-out reads from the instruction alone: the count, and the
#: targets past a pointer destination.  A tag destination's targets are not kept.  They
#: depend on the bank the tag is mapped onto, which a later ``map_to`` moves, and holding
#: them would keep a bank alive that the mapping holds only weakly.
_FANOUT_CACHE: weakref.WeakKeyDictionary[Any, tuple[Any, ...]] = weakref.WeakKeyDictionary()


def _cached(instr: CopyInstruction) -> tuple[Any, ...] | None:
    cached = _FANOUT_CACHE.get(instr)
    if (
        cached is not None
        and cached[0] is instr.dest
        and cached[1] is instr.source
        and cached[2] is instr.convert
    ):
        return cached
    return None


def _copy_fanout(instr: Any) -> _Fanout:
    """Return the destinations past the first of a copy that writes several elements.

    The result holds the ones it always writes, then the ones it may leave alone.  A
    pointer destination's targets are the same objects on every call, so a consumer
    that keys them by ``id`` finds them again.

    A Fill of a real into TXTs always writes the TXTs after its range that its text
    reaches.
    """
    if isinstance(instr, FillInstruction):
        real_writes = instr.real_writes()
        if real_writes is None:
            return (), ()
        in_range = len(instr.dest.span.tags())
        return tuple(tag for tag, _char in real_writes[in_range:]), ()
    if not isinstance(instr, CopyInstruction):
        return (), ()
    match instr.dest:
        case TagArg(tag=dest):
            cached = _cached(instr)
            if cached is None:
                cached = (instr.dest, instr.source, instr.convert, _fanout_count(instr, dest.type))
                _FANOUT_CACHE[instr] = cached
            count, always = cached[3]
            extra = _static_fanout(dest, count)
            return (extra, ()) if always else ((), extra)
        case PointerArg(ref=dest):
            cached = _cached(instr)
            if cached is None:
                # A copy through a pointer may write any element that the pointer reaches.
                # Each of those elements gets a possible write.
                count, _always = _fanout_count(instr, dest.block.type)
                partial = _pointer_fanout(dest, count) if count is None or count > 1 else ()
                cached = (instr.dest, instr.source, instr.convert, partial)
                _FANOUT_CACHE[instr] = cached
            return (), cached[3]
        case _:
            assert_never(instr.dest)


def _declared_targets(instr: Any, *, status: bool = True) -> Iterator[tuple[str, Any]]:
    """Yield each declared destination of *instr*, after the name of the field that holds it."""
    cls = type(instr)
    status_fields = getattr(cls, "_status_fields", ()) if status else ()
    for field_name in dict.fromkeys((*getattr(cls, "_writes", ()), *status_fields)):
        for target in _iter_target_leaves(getattr(instr, field_name, None)):
            yield field_name, target


def instruction_write_targets(instr: Any, *, status: bool = True) -> tuple[Any, ...]:
    """Return every declared or statically derived write destination.

    Static ranges remain ranges so PDG extraction can retain range grouping.
    Indirect references and indirect ranges remain unresolved so PDG extraction
    can preserve address reads and conservative region attribution.  With
    *status* false, the instruction's own status fields (a timer's EN and TT)
    are left out.
    """
    declared = (target for _field, target in _declared_targets(instr, status=status))
    definite, partial = _copy_fanout(instr)
    return (*declared, *definite, *partial)


_POINTED = (IndirectRef, IndirectExprRef, IndirectBlockRange)


def reads_through_pointer(instr: Any) -> bool:
    """Return whether *instr* reads an element or a range that a pointer picks."""
    return any(
        isinstance(target, IndirectBlockRange) or reads_indexed_element(target)
        for field_name in getattr(type(instr), "_reads", ())
        for target in _iter_target_leaves(getattr(instr, field_name, None))
    )


def _text_decides_every_write(instr: Any) -> bool:
    """Return whether *instr* writes nothing at all for some text that it reads or makes.

    ``to_value`` and ``pack_text()`` write nothing for text that is not a number.  A Block
    Copy skips only the elements whose character is not a digit, but its range is one target
    here.  Text of several characters into a Char tag that has no next tag writes nothing
    either.
    """
    if isinstance(instr, PackTextInstruction):
        return True
    if isinstance(instr, BlockCopyInstruction):
        return instr.convert is not None and instr.convert.mode == "value"
    if not isinstance(instr, CopyInstruction):
        return False
    if instr.convert is not None and instr.convert.mode == "value":
        return True
    if not isinstance(instr.dest, TagArg):
        return False
    dest = instr.dest.tag
    count, _always = _fanout_count(instr, dest.type)
    if count == 1:
        return False
    try:
        _sequential_tags(dest, 2)
    except ValueError:
        return True
    return count == 0


def write_targets_by_certainty(
    instr: Any, *, reads_in_block: bool = False
) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    """Return the write targets of *instr* that it always writes, then those it may leave alone.

    "Always" means on every scan that runs *instr* with its rung on.  This function does not
    look at one-shots, so the caller checks for them.  *instr* may leave a target alone for
    one of these reasons:

    - A pointer picks the target, so *instr* writes one element of several, or none.
    - *instr* reads through a pointer.  With the pointer outside its block, *instr* can
      set the address-error flag and write nothing.  A copy from past the end of some
      blocks also writes nothing.
    - The text decides (:func:`instruction_text_decided_targets`).
    - The class lists the target's field in ``_held_writes``.

    Pass *reads_in_block* when the program keeps every pointer that *instr* reads through
    inside its block.  Those reads then skip no write.
    """
    faults = getattr(instr, "_fault_writes", ())
    skips_all = _text_decides_every_write(instr) or (
        not reads_in_block and "fault.address_error" in faults and reads_through_pointer(instr)
    )
    held = getattr(instr, "_held_writes", ())
    sure: list[Any] = []
    may: list[Any] = []
    for field_name, target in _declared_targets(instr):
        skipped = skips_all or field_name in held or isinstance(target, _POINTED)
        (may if skipped else sure).append(target)
    definite, partial = _copy_fanout(instr)
    (may if skips_all else sure).extend(definite)
    may.extend(partial)
    return tuple(sure), tuple(may)


def instruction_text_tail_targets(instr: Any) -> tuple[Any, ...]:
    """Return the targets past the first that a ``to_text()`` copy writes only for longer text."""
    return _copy_fanout(instr)[1]


def instruction_fault_writes(instr: Any) -> tuple[str, ...]:
    """Return the system fault flags that *instr* can set, from its ``_fault_writes`` declaration.

    This is separate from :func:`instruction_write_targets`.  Fault flags are
    read-only system tags that the program cannot address, so write-target
    consumers (read-only and ownership lints) must not see them.
    """
    return tuple(getattr(instr, "_fault_writes", ()))


def static_write_target_tags(target: Any) -> tuple[Tag, ...]:
    """Return the tags that one statically resolved target names, in address order.

    Dynamic destinations deliberately return no tags.  They need a runtime
    address or a PDG-specific conservative region, and neither is an exact
    instruction occurrence for a named-tag writer lookup.
    """
    target = operand_object(target)
    if isinstance(target, ImmediateRef):
        target = target.value
    if isinstance(target, Tag):
        return (target,)
    if not isinstance(target, BlockRange):
        return ()
    return tuple(target.tags())


def static_write_target_names(target: Any) -> frozenset[str]:
    """Return the concrete names that one safe, statically resolved target represents."""
    return frozenset(tag.name for tag in static_write_target_tags(target))


def instruction_written_tags(instr: Any, *, status: bool = True) -> tuple[Tag, ...]:
    """Return each tag that *instr* may write at a static address, once, in declaration order."""
    tags: dict[str, Tag] = {}
    for target in instruction_write_targets(instr, status=status):
        for tag in static_write_target_tags(target):
            tags.setdefault(tag.name, tag)
    return tuple(tags.values())


def instruction_writes_tag(instr: Any, tag_name: str) -> bool:
    """Whether *instr* has an exact static write destination named *tag_name*."""
    return any(
        tag_name in static_write_target_names(target) for target in instruction_write_targets(instr)
    )


def writer_for_tag(rung_obj: Any, tag_name: str) -> Any | None:
    """The first instruction with an exact static write to *tag_name*."""
    if rung_obj is None:
        return None
    cache = getattr(rung_obj, "_writer_by_tag_cache", None)
    if cache is not None and tag_name in cache:
        return cache[tag_name]
    result = None
    for instr in getattr(rung_obj, "_instructions", ()):
        if instruction_writes_tag(instr, tag_name):
            result = instr
            break
    if cache is None:
        cache = {}
        try:
            rung_obj._writer_by_tag_cache = cache
        except (AttributeError, TypeError):
            return result
    cache[tag_name] = result
    return result


__all__ = [
    "instruction_fault_writes",
    "instruction_text_tail_targets",
    "instruction_write_targets",
    "instruction_writes_tag",
    "instruction_written_tags",
    "reads_through_pointer",
    "static_write_target_names",
    "static_write_target_tags",
    "write_targets_by_certainty",
    "writer_for_tag",
]
