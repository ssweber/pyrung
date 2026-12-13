from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from laddercodec import Rung

# ---------------------------------------------------------------------------
# Phase 1: Parse CSV → Raw Rungs
# ---------------------------------------------------------------------------


@dataclass
class _RawRung:
    """One rung of a ladder CSV, as ``read_csv(..., as_written=True)`` reads it.

    The text of each contact and instruction is laddercodec's ``to_csv()``, in the spelling
    that the importer reads.
    """

    rung: Rung
    # The text of each row's instruction, or laddercodec's string for a row with none.
    afs: list[str]
    # The text, row and column in the rung of each contact, by the id() of its contact
    # object. Two cells with one text stay two contacts.
    contacts: dict[int, tuple[str, int, int]]
    # Whether each quote inside a text is written twice (see _syntax._typed_text_cell).
    typed_quotes: bool = True


@dataclass
class _SubroutineInfo:
    """A subroutine parsed from a subroutine CSV file."""

    name: str  # original subroutine name (from call() match or slug)
    analyzed: list[_AnalyzedRung]


# ---------------------------------------------------------------------------
# Phase 2: Analyze Topology → Logical Structure
# ---------------------------------------------------------------------------


@dataclass
class _PinInfo:
    """A pin row (e.g. .reset(), .down(), .clock(), .jump(N))."""

    name: str  # "reset", "down", "clock", "jump", "jog"
    arg: str  # "" or the argument inside parens
    conditions: list[str]  # condition tokens on this row
    condition_tree: SPNode | None = None  # SP tree (overrides flat conditions)


from pyrung.click._topology import SPNode


class RungRole(Enum):
    """Role of a rung within a for/next block."""

    NORMAL = auto()
    FORLOOP_START = auto()
    FORLOOP_BODY = auto()
    FORLOOP_NEXT = auto()


@dataclass
class _InstructionInfo:
    """One instruction (AF token) with optional branch tree and pins."""

    af_token: str
    branch_tree: SPNode | None  # branch-local conditions (SP tree)
    pins: list[_PinInfo]
    # The wire of the raw CSV rung that this entry sits on, counting from 0 for the first.
    # A wire is rows joined by verticals.  It is None where unknown.
    wire: int | None = field(default=None, compare=False)


@dataclass(frozen=True)
class _SourceOutput:
    """One output as the source rows wired it, before grouping or splitting."""

    af_token: str
    tree: SPNode | None  # full condition from the power rail to this output
    pins: tuple[_PinInfo, ...]
    wire: int = 0  # the wire of the raw CSV rung it sits on, from 0 for the first


@dataclass
class _AnalyzedRung:
    """Fully analyzed rung topology."""

    comment: str | None
    condition_tree: SPNode | None  # shared conditions (SP tree)
    instructions: list[_InstructionInfo]
    role: RungRole = RungRole.NORMAL
    is_continued: bool = False
    # The source wiring of each output of the raw CSV rung that this rung starts.  It is None
    # on pieces split off a raw rung, which share the first piece's entry.
    source_outputs: tuple[_SourceOutput, ...] | None = None
    # The program and the CSV rung, such as "Main program, rung 3", that an error names.
    source: str | None = None


@contextmanager
def _rung_errors(rung: _AnalyzedRung) -> Iterator[None]:
    """Put the program and the CSV rung of *rung* before a ``ValueError`` raised inside.

    Rendering raises errors at many places that know only a cell, so the prefix is added
    once, here.
    """
    try:
        yield
    except ValueError as exc:
        if rung.source is None or str(exc).startswith(f"{rung.source}:"):
            raise
        raise ValueError(f"{rung.source}: {exc}") from None


# ---------------------------------------------------------------------------
# Phase 3: Collect Operands → Tag Declarations
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _PhysicalSpec:
    """A serializable Physical(...) declaration used by codegen."""

    name: str
    # ``Physical.keywords()`` as pairs, so the spec stays hashable.
    keywords: tuple[tuple[str, object], ...] = ()
    system: str | None = None


@dataclass
class _PhysicalDecl:
    """A hoisted Physical(...) declaration."""

    var_name: str
    spec: _PhysicalSpec


@dataclass
class _TagMetadata:
    """Physical/range metadata to emit on tags, fields, and slots."""

    choices: dict[int | float | str, str] | None = None
    readonly: bool = False
    external: bool = False
    final: bool = False
    public: bool = False
    physical: _PhysicalSpec | None = None
    link: str | None = None
    min: int | float | None = None
    max: int | float | None = None
    uom: str | None = None


@dataclass
class _TagDecl:
    """A tag declaration to emit."""

    var_name: str  # Python variable name (nickname or raw operand)
    tag_type: str  # "Bool", "Int", "Dint", "Real", "Word", "Char"
    tag_name: str  # tag name string passed to constructor
    operand: str  # original operand (e.g. "X001")
    block_var: str  # block variable for TagMap (e.g. "x")
    block_index: int  # address index (e.g. 1 for X001)
    comment: str  # inline comment (e.g. "# X001" when using nicknames)
    metadata: _TagMetadata = field(default_factory=_TagMetadata)
    # The comment of the address's nickname CSV row, without its metadata.
    address_comment: str = ""
    # The whole comment of that row, metadata included.
    row_comment: str = ""
    # The parts of that row's comment that pyrung does not read.
    comment_extra: str = ""
    default: object = None
    # The address's Retentive setting. None means that it is the default of the bank.
    retentive: bool | None = None

    @property
    def has_click_system_name(self) -> bool:
        """True if the tag has CLICK's own name for an SC or SD address.

        CLICK refuses a user nickname that starts with ``_``, so such a name at SC or SD is
        CLICK's. The generated code declares such a tag in ``system_tags.py``, with only the
        settings that a bank accepts at an address that ``system`` holds.
        """
        return self.block_var in ("sc", "sd") and self.tag_name.startswith("_")


@dataclass
class _SystemSlotDecl:
    """The settings of an SC or SD address that a system tag holds.

    ``system_tags.py`` sets them with ``slot()``, so the export writes the address's row.
    """

    block_var: str  # "sc" or "sd"
    block_index: int
    comment: str
    metadata: _TagMetadata
    # None when the row holds the type's zero.
    default: object = None
    comment_extra: str = ""


@dataclass
class _TimerCounterCloneDecl:
    """A Timer() / Counter() declaration for codegen."""

    var_name: str  # safe Python identifier (e.g. "OvenTimer" or "T1")
    kind: str  # "Timer" or "Counter"
    index: int  # 1-based block index
    done_operand: str  # original done-bit operand (e.g. "T1")
    acc_operand: str  # original accumulator operand (e.g. "TD1")
    nicknames: dict[str, str] = field(default_factory=dict)
    # Fields whose address is set to a retentive policy other than the built-in's.
    retentive: dict[str, bool] = field(default_factory=dict)
    # Comments carried by the Done/Acc addresses.
    comments: dict[str, str] = field(default_factory=dict)


@dataclass
class _RangeDecl:
    """Parsed range metadata from the source ladder."""

    var_name: str  # Python variable name for the Block
    block_var: str  # hardware block (e.g. "ds")
    tag_type: str  # IEC tag type name (e.g. "INT")
    prefix: str  # operand prefix (e.g. "DS")
    start: int
    end: int


@dataclass
class _FieldHw:
    """Hardware location for one field of a structure."""

    block_var: str  # "ds", "c", etc.
    start: int
    end: int


@dataclass
class _BlockSlotDecl:
    """One logical slot in a reconstructed plain named block."""

    index: int
    tag_name: str
    name_overridden: bool
    retentive: bool
    default: object
    default_overridden: bool
    comment: str
    comment_overridden: bool
    comment_extra: str = ""
    comment_extra_overridden: bool = False
    choices: dict[int | float | str, str] | None = None
    choices_overridden: bool = False
    readonly: bool = False
    readonly_overridden: bool = False
    external: bool = False
    external_overridden: bool = False
    final: bool = False
    final_overridden: bool = False
    public: bool = False
    public_overridden: bool = False
    physical: _PhysicalSpec | None = None
    physical_overridden: bool = False
    link: str | None = None
    link_overridden: bool = False
    min: int | float | None = None
    min_overridden: bool = False
    max: int | float | None = None
    max_overridden: bool = False
    uom: str | None = None
    uom_overridden: bool = False
    alias_var_name: str | None = None


@dataclass
class _PlainBlockDecl:
    """A first-class plain named block reconstructed from nickname metadata."""

    name: str  # logical block name
    var_name: str  # safe Python identifier used in generated code
    tag_type: str  # TagType enum member, e.g. "BOOL"
    start: int  # logical block start index
    end: int  # logical block end index
    hw_block_var: str  # hardware block var, e.g. "c"
    hw_start: int  # first mapped hardware address
    hw_end: int  # last mapped hardware address
    slots: dict[int, _BlockSlotDecl] = field(default_factory=dict)
    # The attributes of the block's marker that pyrung does not read, such as bg="Red".
    comment_extra: str = ""


@dataclass
class _StructureDecl:
    """A structured type declaration (named_array or udt)."""

    name: str
    class_name: str  # the UDT or NamedArray subclass, such as "PumpType"
    structure_type: str  # "named_array" or "udt"
    base_type: str | None  # e.g. "Int" for named_array; None for udt
    count: int
    stride: int | None
    fields: list[
        tuple[str, str, object]
    ]  # (field_name, type_name, default); default may be AutoDefault
    hw_block_var: str  # "ds", "c", etc. (primary, for named_array)
    hw_start: int | None  # first hw address (for named_array)
    hw_end: int | None  # last hw address (for named_array)
    field_retentive: dict[str, bool] = field(default_factory=dict)  # instance 1's setting
    # The instances whose setting differs from instance 1's.
    field_slot_retentive: dict[tuple[str, int], bool] = field(default_factory=dict)
    field_metadata: dict[str, _TagMetadata] = field(default_factory=dict)
    field_slot_metadata: dict[tuple[str, int], _TagMetadata] = field(default_factory=dict)
    # Per-slot default overrides (deviants only) — reconstructs values that the
    # field-level default / auto() sequence does not cover.
    field_slot_default: dict[tuple[str, int], object] = field(default_factory=dict)
    # The comment of each slot that has one.
    field_slot_comment: dict[tuple[str, int], str] = field(default_factory=dict)
    # The comment_extra of each slot that has one.
    field_slot_comment_extra: dict[tuple[str, int], str] = field(default_factory=dict)
    # The attributes of each field's marker that pyrung does not read, such as bg="Red".
    field_marker_extra: dict[str, str] = field(default_factory=dict)
    # The nickname of each slot whose nickname is not the structure's own name for it.
    field_slot_name: dict[tuple[str, int], str] = field(default_factory=dict)
    field_hw: dict[str, _FieldHw] = field(default_factory=dict)  # per-field hw (for udt)
    always_number: bool = False


@dataclass
class _SemanticRender:
    """How an imported operand/range should render and what symbol it imports."""

    expr: str
    import_kind: str  # "tag", "block", "structure", or "comment"
    import_name: str
    comment: str | None = None


@dataclass
class _OperandCollection:
    """All operands found in the program."""

    tags: dict[str, _TagDecl] = field(default_factory=dict)  # keyed by operand
    choice_maps: dict[str, dict[int | float | str, str]] = field(default_factory=dict)
    ranges: dict[str, _RangeDecl] = field(default_factory=dict)  # keyed by range string
    used_types: set[str] = field(default_factory=set)  # tag types used
    used_blocks: set[str] = field(default_factory=set)  # block vars used
    used_instructions: set[str] = field(default_factory=set)  # instruction names
    used_conditions: set[str] = field(default_factory=set)  # rise, fall, immediate
    used_copy_converters: set[str] = field(default_factory=set)  # to_value, to_text, etc.
    used_expr_funcs: set[str] = field(default_factory=set)  # sqrt, lsh, etc.
    has_Or: bool = False
    has_And: bool = False
    has_branch: bool = False
    has_nop: bool = False
    has_comment: bool = False
    has_subroutine: bool = False
    has_forloop: bool = False
    has_modbus_target: bool = False
    has_modbus_rtu_target: bool = False
    has_modbus_address: bool = False
    has_register_type: bool = False
    has_system_operands: bool = False
    unmapped_defaults: dict[tuple[str, int], object] = field(default_factory=dict)
    unmapped_retentive: dict[tuple[str, int], bool] = field(default_factory=dict)
    unmapped_comments: dict[tuple[str, int], str] = field(default_factory=dict)
    # Settings that a one-instance structure or a timer cannot declare. The generated code
    # sets them through the bank, after the tag map.
    mapped_slot_settings: dict[tuple[str, int], dict[str, object]] = field(default_factory=dict)
    # The metadata of the Done or Acc bit of a Timer or Counter. The generated code sets it
    # with `bank.slot()` after the tag map, like `mapped_slot_settings`.
    mapped_slot_metadata: dict[tuple[str, int], _TagMetadata] = field(default_factory=dict)
    system_slots: list[_SystemSlotDecl] = field(default_factory=list)
    range_aliases: dict[str, str] = field(default_factory=dict)
    plain_blocks: list[_PlainBlockDecl] = field(default_factory=list)
    structures: list[_StructureDecl] = field(default_factory=list)
    semantic_operands: dict[str, _SemanticRender] = field(default_factory=dict)
    semantic_ranges: dict[str, _SemanticRender] = field(default_factory=dict)
    range_comments: dict[str, str] = field(default_factory=dict)
    timer_counter_operands: set[str] = field(default_factory=set)
    timer_counter_clones: list[_TimerCounterCloneDecl] = field(default_factory=list)
    physical_decls: dict[_PhysicalSpec, _PhysicalDecl] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Per-file reference tracking (for multi-file project output)
# ---------------------------------------------------------------------------


@dataclass
class _FileRefs:
    """Symbols referenced by a single generated file (main.py or a subroutine)."""

    tag_var_names: set[str] = field(default_factory=set)
    # The tags with CLICK's own name for an SC or SD address. They live in system_tags.py.
    system_tag_var_names: set[str] = field(default_factory=set)
    block_var_names: set[str] = field(default_factory=set)
    range_var_names: set[str] = field(default_factory=set)
    structure_names: set[str] = field(default_factory=set)
    used_instructions: set[str] = field(default_factory=set)
    used_conditions: set[str] = field(default_factory=set)
    used_copy_converters: set[str] = field(default_factory=set)
    used_expr_funcs: set[str] = field(default_factory=set)
    used_click_blocks: set[str] = field(default_factory=set)
    has_Or: bool = False
    has_And: bool = False
    has_branch: bool = False
    has_nop: bool = False
    has_comment: bool = False
    has_forloop: bool = False
    has_modbus_target: bool = False
    has_modbus_rtu_target: bool = False
    has_modbus_address: bool = False
    has_register_type: bool = False
    has_system_import: bool = False
    tc_clone_var_names: set[str] = field(default_factory=set)
    subroutine_func_names: set[str] = field(default_factory=set)
