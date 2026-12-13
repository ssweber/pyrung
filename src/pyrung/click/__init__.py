"""Click PLC dialect for pyrung.

This module adds Click-hardware-specific building blocks on top of the
hardware-agnostic ``pyrung`` core:

**Pre-built blocks** (constructed from ``pyclickplc`` bank metadata):

+--------+---------------------+---------+-----------+
| Name   | Click bank          | Type    | Kind      |
+========+=====================+=========+===========+
| ``x``  | X (digital inputs)  | BOOL    | InputBlock|
+--------+---------------------+---------+-----------+
| ``y``  | Y (digital outputs) | BOOL    | OutputBlock|
+--------+---------------------+---------+-----------+
| ``c``  | C (bit memory)      | BOOL    | Block     |
+--------+---------------------+---------+-----------+
| ``ds`` | DS (INT memory)     | INT     | Block     |
+--------+---------------------+---------+-----------+
| ``dd`` | DD (DINT memory)    | DINT    | Block     |
+--------+---------------------+---------+-----------+
| ``dh`` | DH (WORD memory)    | WORD    | Block     |
+--------+---------------------+---------+-----------+
| ``df`` | DF (REAL memory)    | REAL    | Block     |
+--------+---------------------+---------+-----------+
| ``t``  | T (timer done bits) | BOOL    | Block     |
+--------+---------------------+---------+-----------+
| ``td`` | TD (timer acc)      | INT     | Block     |
+--------+---------------------+---------+-----------+
| ``ct`` | CT (counter done)   | BOOL    | Block     |
+--------+---------------------+---------+-----------+
| ``ctd``| CTD (counter acc)   | DINT    | Block     |
+--------+---------------------+---------+-----------+
| ``sc`` | SC (system control) | BOOL    | Block     |
+--------+---------------------+---------+-----------+
| ``sd`` | SD (system data)    | INT     | Block     |
+--------+---------------------+---------+-----------+
| ``txt``| TXT (text memory)   | CHAR    | Block     |
+--------+---------------------+---------+-----------+
| ``xd`` | XD (input words)    | WORD    | InputBlock|
+--------+---------------------+---------+-----------+
| ``yd`` | YD (output words)   | WORD    | OutputBlock|
+--------+---------------------+---------+-----------+

**Type aliases** (Click-familiar names for IEC constructors):

- ``Bit = Bool``
- ``Int2 = Dint``
- ``Float = Real``
- ``Hex = Word``
- ``Txt = Char``

**Mapping and validation:**

- :class:`TagMap` — maps logical Tags/Blocks to Click hardware addresses.
- :meth:`TagMap.validate` — checks a Program against Click hardware restrictions.

**Soft PLC adapter:**

- :class:`ClickDataProvider` — bridges ``SystemState`` to pyclickplc's Modbus server.

**Communication instructions:**

- :func:`send` / :func:`receive` — Modbus TCP communication between Click PLCs.

Typical usage::

    from pyrung import *
    from pyrung.click import ClickBlocks, TagMap

    x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

    Button = Bool("Button")
    Light  = Bool("Light")

    with Program() as logic:
        with rung(Button):
            out(Light)

    mapping = TagMap({Button: x[1], Light: y[1]})
"""

from typing import NamedTuple, cast

from pyclickplc.addresses import format_address_display
from pyclickplc.banks import BANKS, DEFAULT_RETENTIVE, BankConfig, DataType

from pyrung.click.system_mappings import (
    SYSTEM_CLICK_NICKNAMES_BY_BANK,
    SYSTEM_TAG_NAMES_BY_BANK,
)
from pyrung.core import (
    Block,
    Bool,
    Char,
    Dint,
    InputBlock,
    InputTag,
    OutputBlock,
    OutputTag,
    Real,
    TagType,
    Word,
)

Bit = Bool
Int2 = Dint
Float = Real
Hex = Word
Txt = Char

CLICK_TO_IEC: dict[DataType, TagType] = {
    DataType.BIT: TagType.BOOL,
    DataType.INT: TagType.INT,
    DataType.INT2: TagType.DINT,
    DataType.FLOAT: TagType.REAL,
    DataType.HEX: TagType.WORD,
    DataType.TXT: TagType.CHAR,
}


def _click_address_formatter(name: str, addr: int) -> str:
    if name in {"X", "Y"}:
        return f"{name}{addr:03d}"
    if name in {"XD", "YD"}:
        # Display-indexed API: XD0..XD8 / YD0..YD8.
        return f"{name}{addr}"
    return format_address_display(name, addr)


def _block_from_bank_config(config: BankConfig) -> Block | InputBlock | OutputBlock:
    name = config.name
    tag_type = CLICK_TO_IEC[config.data_type]
    start = config.min_addr
    end = config.max_addr
    valid_ranges = config.valid_ranges

    if name in {"XD", "YD"}:
        # Ergonomic display-indexed contract for click dialect users.
        start = 0
        end = 8
        valid_ranges = None

    if name in {"X", "XD"}:
        return InputBlock(
            name=name,
            type=tag_type,
            start=start,
            end=end,
            valid_ranges=valid_ranges,
            address_formatter=_click_address_formatter,
        )
    if name in {"Y", "YD"}:
        return OutputBlock(
            name=name,
            type=tag_type,
            start=start,
            end=end,
            valid_ranges=valid_ranges,
            address_formatter=_click_address_formatter,
        )
    block = Block(
        name=name,
        type=tag_type,
        start=start,
        end=end,
        retentive=DEFAULT_RETENTIVE[name],
        valid_ranges=valid_ranges,
        address_formatter=_click_address_formatter,
    )
    # Read on a CLICK: a Copy from a pointer past these banks leaves its destination.
    # Past DD a CLICK reads whatever memory follows (``faults/pointer_past_bank``).
    # pyrung has no memory there, so the read gives 0.
    block._past_end_keeps = name in _PAST_END_KEEPS
    block._system_names = SYSTEM_TAG_NAMES_BY_BANK.get(name, {})
    block._system_own_names = SYSTEM_CLICK_NICKNAMES_BY_BANK.get(name, {})
    return block


_PAST_END_KEEPS = frozenset({"DS", "DH", "DF", "TXT"})


class ClickBlockSet(NamedTuple):
    x: InputBlock
    y: OutputBlock
    c: Block
    t: Block
    ct: Block
    sc: Block
    ds: Block
    dd: Block
    dh: Block
    df: Block
    xd: InputBlock
    yd: OutputBlock
    xd0u: InputTag
    yd0u: OutputTag
    td: Block
    ctd: Block
    sd: Block
    txt: Block


def ClickBlocks() -> ClickBlockSet:
    """Create a fresh set of Click PLC memory blocks.

    Returns a named tuple of 18 independent block/tag instances — one per
    Click memory bank plus the XD0u/YD0u unsolicited-response tags.
    Callers unpack the result to get instance-scoped blocks with no
    shared mutable state::

        x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()
    """
    return ClickBlockSet(
        x=cast(InputBlock, _block_from_bank_config(BANKS["X"])),
        y=cast(OutputBlock, _block_from_bank_config(BANKS["Y"])),
        c=_block_from_bank_config(BANKS["C"]),
        t=_block_from_bank_config(BANKS["T"]),
        ct=_block_from_bank_config(BANKS["CT"]),
        sc=_block_from_bank_config(BANKS["SC"]),
        ds=_block_from_bank_config(BANKS["DS"]),
        dd=_block_from_bank_config(BANKS["DD"]),
        dh=_block_from_bank_config(BANKS["DH"]),
        df=_block_from_bank_config(BANKS["DF"]),
        xd=cast(InputBlock, _block_from_bank_config(BANKS["XD"])),
        yd=cast(OutputBlock, _block_from_bank_config(BANKS["YD"])),
        xd0u=InputTag("XD0u", TagType.WORD, retentive=False),
        yd0u=OutputTag("YD0u", TagType.WORD, retentive=False),
        td=_block_from_bank_config(BANKS["TD"]),
        ctd=_block_from_bank_config(BANKS["CTD"]),
        sd=_block_from_bank_config(BANKS["SD"]),
        txt=_block_from_bank_config(BANKS["TXT"]),
    )


from pyrung.click.as_drawn import AsDrawnInstruction, as_drawn, as_drawn_rungs
from pyrung.click.codegen import (
    CodegenIdentityError,
    export_project_nicknames,
    ladder_to_pyrung,
    ladder_to_pyrung_project,
)
from pyrung.click.codegen.formula import Formula, parse_click_formula
from pyrung.click.data_provider import ClickDataProvider
from pyrung.click.ladder import (
    LadderBundle,
    LadderExportError,
    pyrung_to_ladder,
)
from pyrung.click.nop import NopInstruction, nop
from pyrung.click.raw import RawInstruction, raw
from pyrung.click.tag_map import (
    MIGRATIONS,
    QUIET_FLAGS,
    OldCommentFormError,
    SkippedAddressesWarning,
    SystemNicknameRepair,
    SystemNicknameRepairRequired,
    TagMap,
    TagMeta,
    comment_needs_upgrade,
    format_tag_meta,
    old_form_tokens,
    parse_tag_meta,
    upgrade_comment,
)
from pyrung.click.undecoded import (
    UndecodedInstruction,
    undecoded,
    undecoded_notice,
    undecoded_rungs,
)
from pyrung.click.validation import (
    ClickFinding,
    ClickValidationReport,
    ValidationMode,
)
from pyrung.core.instruction.send_receive import (
    ModbusAddress,
    ModbusReceiveInstruction,
    ModbusRtuTarget,
    ModbusSendInstruction,
    ModbusTcpTarget,
    RegisterType,
    WordOrder,
    receive,
    send,
)

__all__ = [
    "Bit",
    "Int2",
    "Float",
    "Hex",
    "Txt",
    "ClickBlocks",
    "ClickBlockSet",
    "TagMap",
    "SystemNicknameRepair",
    "SystemNicknameRepairRequired",
    "QUIET_FLAGS",
    "TagMeta",
    "format_tag_meta",
    "parse_tag_meta",
    "OldCommentFormError",
    "SkippedAddressesWarning",
    "MIGRATIONS",
    "comment_needs_upgrade",
    "old_form_tokens",
    "upgrade_comment",
    "LadderBundle",
    "LadderExportError",
    "ClickDataProvider",
    "ModbusAddress",
    "ModbusReceiveInstruction",
    "ModbusRtuTarget",
    "ModbusSendInstruction",
    "ModbusTcpTarget",
    "RegisterType",
    "WordOrder",
    "send",
    "receive",
    "NopInstruction",
    "nop",
    "RawInstruction",
    "raw",
    "UndecodedInstruction",
    "undecoded",
    "undecoded_notice",
    "undecoded_rungs",
    "AsDrawnInstruction",
    "as_drawn",
    "as_drawn_rungs",
    "CodegenIdentityError",
    "export_project_nicknames",
    "ladder_to_pyrung",
    "ladder_to_pyrung_project",
    "parse_click_formula",
    "Formula",
    "pyrung_to_ladder",
    "ClickValidationReport",
    "ClickFinding",
    "ValidationMode",
]
