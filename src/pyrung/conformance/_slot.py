"""Define the slot template and the fixed CLICK register layout for conformance cases.

DS1..DS10 are the program header. Each group owns a block of DS registers starting at
its ``base``. The first 10 registers are the group header. Slot N of the group then
lives at ``base + 10*N`` .. ``base + 10*N + 8``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from pyrung.core import Int, NamedArray

if TYPE_CHECKING:
    from pyrung.core.structure import _NamedArrayRuntime

SLOT_FIELDS = (
    "Cmd",
    "Scratch",
    "Result1",
    "Result2",
    "Result3",
    "Result4",
    "Fired",
    "ErrorCode",
    "Ready",
)

#: The DS register that holds the program (layout) hash. The main program writes it every
#: scan.
PROGRAM_HASH_REGISTER = 1
#: The DS register where the main program keeps the longest SD10 (scan time, ms) that it
#: has read since the harness last wrote 0 there. The harness voids a run whose longest
#: scan is past the program's limit.
LONGEST_SCAN_REGISTER = 2
#: DS1..DS10 are the program header; group blocks start after it.
HEADER_END = 10
#: The registers per slot: 9 fields plus 1 spare. It is also the size of a group header.
SLOT_STRIDE = 10
#: Highest DS register on a CLICK.
DS_LAST = 4500


class _SlotTemplateType(NamedArray, base_type=Int, stride=SLOT_STRIDE):
    Cmd = 0
    Scratch = 0
    Result1 = 0
    Result2 = 0
    Result3 = 0
    Result4 = 0
    Fired = 0
    ErrorCode = 0
    Ready = 0


_SlotTemplate = _SlotTemplateType(count=1)


_TEMPLATE: _NamedArrayRuntime = cast(Any, _SlotTemplate)


def make_slot(count: int, name: str = "Slot") -> _NamedArrayRuntime:
    return _TEMPLATE.clone(name, count=count)


def block_size(slots: int) -> int:
    """Return the number of DS registers that a group with *slots* slot capacity occupies.

    The count includes the header.
    """
    return (slots + 1) * SLOT_STRIDE


def slot_register(base: int, index: int, field: str = "Cmd") -> int:
    """Return the DS register of *field* in slot *index* (1-based) of the group at *base*."""
    return base + index * SLOT_STRIDE + SLOT_FIELDS.index(field)
