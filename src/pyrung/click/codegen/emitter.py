from __future__ import annotations

import ast
import re
from typing import TYPE_CHECKING

from pyrung.click._topology import Leaf, Parallel, Series, SPNode

# Type name → default retentive (mirrors _TYPE_DEFAULT_RETENTIVE in core).
_TYPE_NAME_DEFAULT_RETENTIVE: dict[str, bool] = {
    "Bool": False,
    "Int": True,
    "Dint": True,
    "Real": True,
    "Word": True,
    "Char": True,
}

from pyrung.click.codegen._syntax import (
    _csv_string_value,
    _string_literal,
)
from pyrung.click.codegen.constants import (
    _CONDITION_WRAPPERS,
    _DROP_KWARGS,
    _FUNC_RE,
    _INSTRUCTION_NAMES,
    _OPERAND_PREFIXES,
    _PIN_NAMES,
    _RANGE_RE,
    _UPPER_WORDS,
    _split_compare,
)
from pyrung.click.codegen.models import (
    RungRole,
    _AnalyzedRung,
    _InstructionInfo,
    _OperandCollection,
    _PhysicalSpec,
    _PinInfo,
    _PlainBlockDecl,
    _rung_errors,
    _StructureDecl,
    _SubroutineInfo,
    _SystemSlotDecl,
    _TagDecl,
    _TagMetadata,
)
from pyrung.click.codegen.shaping import _BlockItem, _BranchBlock, rung_blocks
from pyrung.click.codegen.utils import (
    _CLICK_FUNC_RE,
    _CLICK_FUNC_TO_PYTHON,
    _CLICK_HEX_RE,
    _CLICK_PI_RE,
    _EXPR_FUNC_IMPORT_NAMES,
    _hex_digit_fill,
    _hex_text_copy,
    _parse_af_args,
    _parse_operand_prefix,
    _real_zero_fill,
    _render_math_formula,
    _sub_operand,
    _sub_operand_kwarg,
    _text_code_value,
    _token_needs_literal_expr,
    _with_hex_text_convert,
)
from pyrung.core._messages import internal_error
from pyrung.core.structure import AutoDefault

if TYPE_CHECKING:
    from pyrung.click.tag_map import TagMap


# ---------------------------------------------------------------------------
# Phase 4: Generate Code
# ---------------------------------------------------------------------------


def _is_trailing_return(rung: _AnalyzedRung) -> bool:
    """True if rung is an unconditional return_early() — implicit in pyrung subroutines."""
    return (
        rung.condition_tree is None
        and len(rung.instructions) == 1
        and rung.instructions[0].af_token.startswith("return(")
        and rung.instructions[0].branch_tree is None
        and not rung.instructions[0].pins
    )


def _prescan_expr_funcs(
    rungs: list[_AnalyzedRung],
    collection: _OperandCollection,
    subroutines: list[_SubroutineInfo] | None,
) -> None:
    """Scan AF tokens for Click expression function names before emitting."""

    def _scan_token(token: str) -> None:
        if token.startswith("as_drawn("):
            # The rows of as_drawn() are text, and no expression in them runs.
            return
        # Check for Click-uppercase function names (SQRT, LSH, etc.)
        for m in _CLICK_FUNC_RE.finditer(token):
            py_name = _CLICK_FUNC_TO_PYTHON[m.group(1)]
            if py_name in _EXPR_FUNC_IMPORT_NAMES:
                collection.used_expr_funcs.add(py_name)
        if _CLICK_PI_RE.search(token):
            collection.used_expr_funcs.add("PI")
        if _token_needs_literal_expr(token):
            collection.used_expr_funcs.add("LiteralExpr")

    for rung in rungs:
        for instr in rung.instructions:
            if instr.af_token:
                _scan_token(instr.af_token)
    if subroutines:
        for sub in subroutines:
            for rung in sub.analyzed:
                for instr in rung.instructions:
                    if instr.af_token:
                        _scan_token(instr.af_token)


def _has_metadata(meta: _TagMetadata | None) -> bool:
    return bool(
        meta is not None
        and (
            meta.choices is not None
            or meta.readonly
            or meta.external
            or meta.final
            or meta.public
            or meta.physical is not None
            or meta.link is not None
            or meta.min is not None
            or meta.max is not None
            or meta.uom is not None
        )
    )


def _format_physical_expr(spec: _PhysicalSpec, collection: _OperandCollection) -> str:
    decl = collection.physical_decls[spec]
    return decl.var_name


def _append_metadata_kwargs(
    kwargs: list[str],
    meta: _TagMetadata,
    collection: _OperandCollection,
) -> None:
    if meta.choices is not None:
        kwargs.append(f"choices={_format_literal(meta.choices)}")
    if meta.readonly:
        kwargs.append("readonly=True")
    if meta.external:
        kwargs.append("external=True")
    if meta.final:
        kwargs.append("final=True")
    if meta.public:
        kwargs.append("public=True")
    if meta.physical is not None:
        kwargs.append(f"physical={_format_physical_expr(meta.physical, collection)}")
    if meta.link is not None:
        kwargs.append(f"link={meta.link!r}")
    if meta.min is not None:
        kwargs.append(f"min={_format_literal(meta.min)}")
    if meta.max is not None:
        kwargs.append(f"max={_format_literal(meta.max)}")
    if meta.uom is not None:
        kwargs.append(f"uom={meta.uom!r}")


def _type_default_value(type_name: str) -> object:
    if type_name == "Bool":
        return False
    if type_name in {"Int", "Dint", "Word"}:
        return 0
    if type_name == "Real":
        return 0.0
    if type_name == "Char":
        return ""
    return 0


def _structure_needs_field_import(collection: _OperandCollection) -> bool:
    for decl in collection.structures:
        # A field needs the Field() wrapper when it is retentive, or when its retentive
        # policy differs from its type default (e.g. a non-retentive Int).
        for field_name, type_name, _default in decl.fields:
            type_default_ret = _TYPE_NAME_DEFAULT_RETENTIVE.get(type_name, True)
            retentive = decl.field_retentive.get(field_name, False)
            if retentive or retentive != type_default_ret:
                return True
        if any(_has_metadata(meta) for meta in decl.field_metadata.values()):
            return True
        if any(_has_metadata(meta) for meta in decl.field_slot_metadata.values()):
            return True
    return False


def _structure_uses_auto(collection: _OperandCollection) -> bool:
    """True when any structure field declares an ``auto()`` default sequence."""
    return any(
        isinstance(default, AutoDefault)
        for decl in collection.structures
        for _, _, default in decl.fields
    )


def _emit_physical_declarations(lines: list[str], collection: _OperandCollection) -> None:
    """Emit hoisted Physical(...) declarations."""
    for decl in sorted(collection.physical_decls.values(), key=lambda item: item.var_name):
        args = [repr(decl.spec.name)]
        args += [f"{key}={value!r}" for key, value in decl.spec.keywords]
        if decl.spec.system is not None:
            args.append(f"system={decl.spec.system!r}")
        lines.append(f"{decl.var_name} = Physical({', '.join(args)})")


def _generate_code(
    rungs: list[_AnalyzedRung],
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    *,
    subroutines: list[_SubroutineInfo] | None = None,
    structured_map: TagMap | None = None,
) -> str:
    """Generate the complete Python source file."""
    # Pre-scan AF tokens for expression function names so imports are complete.
    _prescan_expr_funcs(rungs, collection, subroutines)

    lines: list[str] = []

    # Module docstring
    lines.append('"""Auto-generated pyrung program from laddercodec CSV."""')
    lines.append("")

    # Imports
    _emit_imports(lines, collection)
    lines.append("")

    if collection.physical_decls:
        lines.append("# --- Physical ---")
        _emit_physical_declarations(lines, collection)
        lines.append("")

    # Tag declarations (skip semantic-owned)
    if _has_flat_tags(collection) or collection.system_slots:
        lines.append("# --- Tags ---")
        _emit_slot_aliases(lines, collection)
        lines.extend(_system_slot_call(slot, collection) for slot in collection.system_slots)
        lines.append("")

    if collection.timer_counter_clones:
        lines.append("# --- Clones ---")
        _emit_tc_clone_declarations(lines, collection)
        lines.append("")

    if collection.plain_blocks:
        lines.append("# --- Blocks ---")
        _emit_plain_block_declarations(lines, collection)
        lines.append("")

    # Structure declarations
    if collection.structures:
        lines.append("# --- Structures ---")
        _emit_structure_declarations(lines, collection)
        lines.append("")

    # Slot name overrides for nicknamed addresses inside ranges
    _emit_slot_overrides(lines, collection)

    # Write the tag map before the program.  A text compare built below then reads the
    # hardware slot that its tag is mapped to.
    lines.append("# --- Tag Map ---")
    _emit_tag_map(lines, collection)
    lines.append("")

    # Program body
    lines.append("# --- Program ---")
    _emit_program(
        lines,
        rungs,
        collection,
        nicknames,
        subroutines=subroutines,
        structured_map=structured_map,
    )
    lines.append("")

    return "\n".join(lines) + "\n"


def _emit_imports(lines: list[str], collection: _OperandCollection) -> None:
    """Emit import statements."""
    # Core imports
    core_imports: list[str] = ["Program", "rung"]
    if collection.physical_decls:
        core_imports.append("Physical")

    # Block/TagType for reconstructed plain named blocks
    if collection.plain_blocks:
        core_imports.append("Block")
        core_imports.append("TagType")

    # Structure imports
    has_named_array = any(s.structure_type == "named_array" for s in collection.structures)
    has_udt = any(s.structure_type == "udt" for s in collection.structures)
    has_retentive_field = _structure_needs_field_import(collection)
    if has_named_array:
        core_imports.append("NamedArray")
    if has_udt:
        core_imports.append("UDT")
    if has_retentive_field:
        core_imports.append("Field")
    if _structure_uses_auto(collection):
        core_imports.append("auto")

    # Built-in Timer/Counter UDTs
    if collection.used_instructions & {"on_delay", "off_delay", "debounce", "flasher", "timed"}:
        core_imports.append("Timer")
    if collection.used_instructions & {"count_up", "count_down"}:
        core_imports.append("Counter")

    # Tag types (needed for structure field types, not for flat tags which are slot aliases)
    if collection.structures or collection.plain_blocks:
        for tt in sorted(collection.used_types):
            if tt not in core_imports:
                core_imports.append(tt)

    # Condition helpers
    if collection.has_Or:
        core_imports.append("Or")
    if collection.has_And:
        core_imports.append("And")
    for cw in sorted(collection.used_conditions):
        core_imports.append(cw)

    # Instructions
    instruction_map = {
        "out": "out",
        "latch": "latch",
        "reset": "reset",
        "copy": "copy",
        "blockcopy": "blockcopy",
        "fill": "fill",
        "math": "math",
        "on_delay": "on_delay",
        "off_delay": "off_delay",
        "count_up": "count_up",
        "count_down": "count_down",
        "shift": "shift",
        "search": "search",
        "pack_bits": "pack_bits",
        "pack_words": "pack_words",
        "pack_text": "pack_text",
        "unpack_to_bits": "unpack_to_bits",
        "unpack_to_words": "unpack_to_words",
        "event_drum": "event_drum",
        "time_drum": "time_drum",
        "time_event_drum": "time_event_drum",
        "toggle": "toggle",
        "debounce": "debounce",
        "flasher": "flasher",
        "timed": "timed",
        "call": "call",
        "return": "return_early",
        "end": "end_early",
        "break": "break_loop",
        "continue": "continue_loop",
    }
    for instr_name in sorted(collection.used_instructions):
        import_name = instruction_map.get(instr_name)
        if import_name and import_name not in core_imports:
            core_imports.append(import_name)

    if collection.has_branch:
        core_imports.append("branch")
    if collection.has_comment:
        core_imports.append("comment")
    if collection.has_forloop:
        core_imports.append("forloop")
    if collection.has_subroutine:
        core_imports.append("subroutine")

    # Copy converters
    for cc in sorted(collection.used_copy_converters):
        core_imports.append(cc)

    # Expression functions (sqrt, lsh, ...) and system points
    core_imports.extend(sorted(collection.used_expr_funcs))
    if collection.has_system_operands:
        core_imports.append("system")

    lines.append(f"from pyrung import {', '.join(core_imports)}")

    # Click imports
    click_imports: list[str] = ["ClickBlocks", "TagMap"]
    if collection.has_modbus_target:
        click_imports.append("ModbusTcpTarget")
    if collection.has_modbus_rtu_target:
        click_imports.append("ModbusRtuTarget")
    if collection.has_modbus_address:
        click_imports.append("ModbusAddress")
    if collection.has_register_type:
        click_imports.append("RegisterType")
    if collection.has_subroutine:
        pass
    if collection.has_nop:
        click_imports.append("nop")
    if "send" in collection.used_instructions:
        click_imports.append("send")
    if "receive" in collection.used_instructions:
        click_imports.append("receive")
    if "raw" in collection.used_instructions:
        click_imports.append("raw")
    if "undecoded" in collection.used_instructions:
        click_imports.append("undecoded")
    if "as_drawn" in collection.used_instructions:
        click_imports.append("as_drawn")

    lines.append(f"from pyrung.click import {', '.join(click_imports)}")

    if collection.used_blocks:
        lines.append(
            "x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()"
        )


def _flat_tags(collection: _OperandCollection) -> list[_TagDecl]:
    """Return the standalone tags in bank and address order."""
    block_order = {bv: i for i, (_, _, bv) in enumerate(_OPERAND_PREFIXES)}
    return [
        decl
        for decl in sorted(
            collection.tags.values(),
            key=lambda t: (block_order.get(t.block_var, 99), t.block_index),
        )
        if decl.operand not in collection.semantic_operands
        and decl.operand not in collection.timer_counter_operands
    ]


def _has_flat_tags(collection: _OperandCollection, *, click_system: bool = True) -> bool:
    """True when at least one standalone tag declaration will be emitted.

    ``click_system=False`` leaves out the tags with CLICK's own SC or SD name.
    """
    has_unmapped_slots = bool(
        collection.unmapped_defaults
        or collection.unmapped_retentive
        or collection.unmapped_comments
    )
    return has_unmapped_slots or any(
        click_system or not decl.has_click_system_name for decl in _flat_tags(collection)
    )


def _emit_click_system_aliases(lines: list[str], collection: _OperandCollection) -> None:
    """Emit the SC and SD slots in bank and address order.

    A tag with CLICK's own name gets ``sc.slot(n, name=...)`` and ``Name = sc[n]``. An
    address that a system tag holds gets ``sc.slot(n, ...)`` with its row's settings and no
    name, because the rungs read it through ``system``.
    """
    entries: list[tuple[tuple[bool, int], list[str]]] = []
    for decl in _flat_tags(collection):
        if decl.has_click_system_name:
            kwargs = _slot_kwargs(decl, collection)
            entries.append(
                (
                    (decl.block_var == "sd", decl.block_index),
                    [
                        f"{decl.block_var}.slot({decl.block_index}, {', '.join(kwargs)})",
                        f"{decl.var_name} = {decl.block_var}[{decl.block_index}]",
                    ],
                )
            )
    for slot in collection.system_slots:
        entries.append(
            ((slot.block_var == "sd", slot.block_index), [_system_slot_call(slot, collection)])
        )
    for _, entry_lines in sorted(entries):
        lines.extend(entry_lines)


def _system_slot_call(slot: _SystemSlotDecl, collection: _OperandCollection) -> str:
    """Return the ``slot()`` call that sets a row's settings at an address ``system`` holds."""
    kwargs: list[str] = []
    if slot.comment:
        kwargs.append(f"comment={slot.comment!r}")
    _append_metadata_kwargs(kwargs, slot.metadata, collection)
    if slot.default is not None:
        kwargs.append(f"default={_format_literal(slot.default)}")
    if slot.comment_extra:
        kwargs.append(f"comment_extra={slot.comment_extra!r}")
    return f"{slot.block_var}.slot({slot.block_index}, {', '.join(kwargs)})"


def _refused_by_a_system_slot(meta: _TagMetadata) -> bool:
    """True if *meta* holds a setting that a bank refuses at a system point."""
    return (
        meta.choices is not None
        or meta.readonly
        or meta.external
        or meta.physical is not None
        or meta.link is not None
        or meta.min is not None
        or meta.max is not None
    )


def _slot_kwargs(decl: _TagDecl, collection: _OperandCollection) -> list[str]:
    """Return the keyword arguments of the ``slot()`` call that declares *decl*."""
    kwargs: list[str] = []
    has_default = decl.default is not None and decl.default != _type_default_value(decl.tag_type)
    if decl.has_click_system_name:
        # Write only what a bank accepts at a system point, so that the call still runs
        # once pyrung models the address. The rest stays in the comment as written.
        kwargs.append(f"name={decl.tag_name!r}")
        if _refused_by_a_system_slot(decl.metadata):
            if decl.row_comment:
                kwargs.append(f"comment={decl.row_comment!r}")
        else:
            if decl.address_comment:
                kwargs.append(f"comment={decl.address_comment!r}")
            if decl.comment_extra:
                kwargs.append(f"comment_extra={decl.comment_extra!r}")
            _append_metadata_kwargs(kwargs, decl.metadata, collection)
        if has_default:
            kwargs.append(f"default={_format_literal(decl.default)}")
        return kwargs
    # The export writes the nickname of a tag named after its own address only when the
    # tag has metadata, so that the row reads back as a tag.
    if decl.var_name != decl.operand or _has_metadata(decl.metadata):
        kwargs.append(f"name={decl.tag_name!r}")
    if decl.retentive is not None:
        kwargs.append(f"retentive={decl.retentive}")
    if has_default:
        kwargs.append(f"default={_format_literal(decl.default)}")
    if decl.address_comment:
        kwargs.append(f"comment={decl.address_comment!r}")
    if decl.comment_extra:
        kwargs.append(f"comment_extra={decl.comment_extra!r}")
    _append_metadata_kwargs(kwargs, decl.metadata, collection)
    return kwargs


def _emit_slot_aliases(
    lines: list[str],
    collection: _OperandCollection,
    *,
    suppress_comments: bool = False,
    click_system: bool = True,
) -> None:
    """Emit block slot aliases for the un-annotated codegen path.

    Pass 1: ``block.slot(addr, name=..., default=...)`` for nicknamed or
    metadata-bearing tags.
    Pass 2: ``VarName = block[addr]`` alias assignments.

    ``click_system=False`` leaves out the tags with CLICK's own SC or SD name.
    """
    block_order = {bv: i for i, (_, _, bv) in enumerate(_OPERAND_PREFIXES)}
    unmapped_slots = (
        collection.unmapped_defaults.keys()
        | collection.unmapped_retentive.keys()
        | collection.unmapped_comments.keys()
    )
    for block_var, index in sorted(
        unmapped_slots,
        key=lambda item: (block_order.get(item[0], 99), item[1]),
    ):
        kwargs: list[str] = []
        if (block_var, index) in collection.unmapped_retentive:
            kwargs.append(f"retentive={collection.unmapped_retentive[(block_var, index)]}")
        if (block_var, index) in collection.unmapped_defaults:
            kwargs.append(
                f"default={_format_literal(collection.unmapped_defaults[(block_var, index)])}"
            )
        if (block_var, index) in collection.unmapped_comments:
            kwargs.append(f"comment={collection.unmapped_comments[(block_var, index)]!r}")
        lines.append(f"{block_var}.slot({index}, {', '.join(kwargs)})")

    sorted_tags = [
        decl for decl in _flat_tags(collection) if click_system or not decl.has_click_system_name
    ]

    # Pass 1: slot() calls
    for decl in sorted_tags:
        kwargs = _slot_kwargs(decl, collection)
        if kwargs:
            lines.append(f"{decl.block_var}.slot({decl.block_index}, {', '.join(kwargs)})")

    # Pass 2: alias assignments
    for decl in sorted_tags:
        has_nickname = decl.var_name != decl.operand
        if decl.operand in _UPPER_WORDS:
            line = f"{decl.var_name} = {decl.block_var}"
        else:
            line = f"{decl.var_name} = {decl.block_var}[{decl.block_index}]"
        if has_nickname and not suppress_comments:
            line += f"  # {decl.operand}"
        lines.append(line)


def _emit_tc_clone_declarations(lines: list[str], collection: _OperandCollection) -> None:
    """Emit ``DetTimer = Timer("DetTimer", ...)`` and the Counter equivalent."""
    for decl in collection.timer_counter_clones:
        nickname_items = ", ".join(
            f"{field_name!r}: {nickname!r}" for field_name, nickname in decl.nicknames.items()
        )
        nicknames_arg = f"nicknames={{{nickname_items}}}" if nickname_items else ""
        retentive_items = ", ".join(
            f"{field_name!r}: {value!r}" for field_name, value in decl.retentive.items()
        )
        retentive_arg = f"retentive={{{retentive_items}}}" if retentive_items else ""
        comment_items = ", ".join(
            f"{field_name!r}: {comment!r}" for field_name, comment in decl.comments.items()
        )
        comments_arg = f"comments={{{comment_items}}}" if comment_items else ""
        args = ", ".join(
            arg
            for arg in (_string_literal(decl.var_name), nicknames_arg, retentive_arg, comments_arg)
            if arg
        )
        lines.append(f"{decl.var_name} = {decl.kind}({args})")


def _emit_plain_block_declarations(lines: list[str], collection: _OperandCollection) -> None:
    """Emit reconstructed plain named block declarations and used aliases."""
    sorted_blocks = sorted(collection.plain_blocks, key=lambda decl: decl.var_name)
    for i, decl in enumerate(sorted_blocks):
        if i:
            lines.append("")
        _emit_plain_block_decl(lines, decl, collection)


def _emit_plain_block_decl(
    lines: list[str],
    decl: _PlainBlockDecl,
    collection: _OperandCollection,
) -> None:
    """Emit one first-class plain named block."""
    block_args = [
        _string_literal(decl.name),
        f"TagType.{decl.tag_type}",
        str(decl.start),
        str(decl.end),
    ]
    block_retentive = bool(decl.slots) and all(slot.retentive for slot in decl.slots.values())
    if block_retentive:
        block_args.append("retentive=True")
    if decl.comment_extra:
        block_args.append(f"comment_extra={decl.comment_extra!r}")
    lines.append(f"{decl.var_name} = Block({', '.join(block_args)})")
    for slot in sorted(decl.slots.values(), key=lambda slot: slot.index):
        kwargs: list[str] = []
        if slot.name_overridden:
            kwargs.append(f"name={slot.tag_name!r}")
        if slot.retentive != block_retentive:
            kwargs.append(f"retentive={slot.retentive}")
        if slot.default_overridden and not slot.retentive:
            kwargs.append(f"default={_format_literal(slot.default)}")
        if slot.comment_overridden:
            kwargs.append(f"comment={slot.comment!r}")
        if slot.comment_extra_overridden:
            kwargs.append(f"comment_extra={slot.comment_extra!r}")
        slot_meta = _TagMetadata(
            choices=slot.choices if slot.choices_overridden else None,
            readonly=slot.readonly if slot.readonly_overridden else False,
            external=slot.external if slot.external_overridden else False,
            final=slot.final if slot.final_overridden else False,
            public=slot.public if slot.public_overridden else False,
            physical=slot.physical if slot.physical_overridden else None,
            link=slot.link if slot.link_overridden else None,
            min=slot.min if slot.min_overridden else None,
            max=slot.max if slot.max_overridden else None,
            uom=slot.uom if slot.uom_overridden else None,
        )
        _append_metadata_kwargs(kwargs, slot_meta, collection)
        if kwargs:
            lines.append(f"{decl.var_name}.slot({slot.index}, {', '.join(kwargs)})")

    for slot in sorted(decl.slots.values(), key=lambda slot: slot.index):
        if slot.alias_var_name is not None:
            lines.append(f"{slot.alias_var_name} = {decl.var_name}[{slot.index}]")


def _emit_structure_declarations(lines: list[str], collection: _OperandCollection) -> None:
    """Emit each structure as a NamedArray or UDT subclass and the call that makes it."""
    for decl in collection.structures:
        if decl.structure_type == "named_array":
            _emit_named_array_decl(lines, decl, collection)
        elif decl.structure_type == "udt":
            _emit_udt_decl(lines, decl, collection)


def _emit_structure_call(lines: list[str], decl: _StructureDecl) -> None:
    """Emit ``Pump = PumpType("Pump", ...)``.

    Passing the name skips reading it from the source line, so the code also runs from a string.
    """
    parts: list[str] = [_string_literal(decl.name)]
    if decl.count > 1:
        parts.append(f"count={decl.count}")
    if decl.always_number and decl.count == 1:
        parts.append("always_number=True")
    marker_extra = [decl.field_marker_extra.get(field_name, "") for field_name, _, _ in decl.fields]
    if len(set(marker_extra)) == 1:
        if marker_extra[0]:
            parts.append(f"comment_extra={marker_extra[0]!r}")
    else:
        # A udt has one marker per field, and the fields' markers differ.
        items = ", ".join(
            f"{field_name!r}: {extra!r}" for field_name, extra in decl.field_marker_extra.items()
        )
        parts.append(f"comment_extra={{{items}}}")
    lines.append(f"{decl.name} = {decl.class_name}({', '.join(parts)})")


def _emit_named_array_decl(
    lines: list[str],
    decl: _StructureDecl,
    collection: _OperandCollection,
) -> None:
    """Emit a NamedArray subclass and the call that makes the structure."""
    bases = f"NamedArray, base_type={decl.base_type or 'Int'}"
    if decl.stride is not None and decl.stride > 1:
        bases += f", stride={decl.stride}"
    lines.append(f"class {decl.class_name}({bases}):")
    type_default_ret = _TYPE_NAME_DEFAULT_RETENTIVE.get(decl.base_type or "Int", True)
    for field_name, _type_name, default in decl.fields:
        retentive = decl.field_retentive.get(field_name, False)
        metadata = decl.field_metadata.get(field_name, _TagMetadata())
        # A retentive field is written as Field(), never as a plain value. A plain value
        # reads as an initial value, and a CLICK never loads one at a retentive address.
        if retentive or retentive != type_default_ret or _has_metadata(metadata):
            kwargs: list[str] = []
            if retentive != type_default_ret:
                kwargs.append(f"retentive={retentive}")
            if default != _type_default_value(decl.base_type or "Int"):
                kwargs.append(f"default={_format_default(default)}")
            _append_metadata_kwargs(kwargs, metadata, collection)
            lines.append(f"    {field_name} = Field({', '.join(kwargs)})")
        else:
            default_repr = _format_default(default)
            lines.append(f"    {field_name} = {default_repr}")
    _emit_structure_call(lines, decl)
    _emit_structure_slot_metadata(lines, decl, collection)
    _emit_structure_slot_settings(lines, decl)


def _emit_udt_decl(
    lines: list[str],
    decl: _StructureDecl,
    collection: _OperandCollection,
) -> None:
    """Emit a UDT subclass and the call that makes the structure."""
    lines.append(f"class {decl.class_name}(UDT):")
    for field_name, type_name, default in decl.fields:
        retentive = decl.field_retentive.get(field_name, False)
        type_default_ret = _TYPE_NAME_DEFAULT_RETENTIVE.get(type_name, True)
        metadata = decl.field_metadata.get(field_name, _TagMetadata())
        # A retentive field is written as Field(), never as a plain value. A plain value
        # reads as an initial value, and a CLICK never loads one at a retentive address.
        if retentive or retentive != type_default_ret or _has_metadata(metadata):
            kwargs: list[str] = []
            if retentive != type_default_ret:
                kwargs.append(f"retentive={retentive}")
            if default != _type_default_value(type_name):
                kwargs.append(f"default={_format_default(default)}")
            _append_metadata_kwargs(kwargs, metadata, collection)
            lines.append(f"    {field_name}: {type_name} = Field({', '.join(kwargs)})")
        else:
            default_repr = _format_default(default)
            lines.append(f"    {field_name}: {type_name} = {default_repr}")
    _emit_structure_call(lines, decl)
    _emit_structure_slot_metadata(lines, decl, collection)
    _emit_structure_slot_settings(lines, decl)


def _emit_structure_slot_metadata(
    lines: list[str],
    decl: _StructureDecl,
    collection: _OperandCollection,
) -> None:
    for (field_name, index), metadata in sorted(decl.field_slot_metadata.items()):
        kwargs: list[str] = []
        _append_metadata_kwargs(kwargs, metadata, collection)
        if kwargs:
            lines.append(f"{decl.name}.{field_name}.slot({index}, {', '.join(kwargs)})")


def _emit_structure_slot_settings(lines: list[str], decl: _StructureDecl) -> None:
    """Emit each slot's settings that the field declaration does not give it."""
    keys = (
        decl.field_slot_retentive.keys()
        | decl.field_slot_default.keys()
        | decl.field_slot_comment.keys()
        | decl.field_slot_comment_extra.keys()
        | decl.field_slot_name.keys()
    )
    for field_name, index in sorted(keys):
        key = (field_name, index)
        kwargs: list[str] = []
        if key in decl.field_slot_name:
            kwargs.append(f"name={decl.field_slot_name[key]!r}")
        if key in decl.field_slot_retentive:
            kwargs.append(f"retentive={decl.field_slot_retentive[key]}")
        if key in decl.field_slot_default:
            kwargs.append(f"default={_format_literal(decl.field_slot_default[key])}")
        if key in decl.field_slot_comment:
            kwargs.append(f"comment={decl.field_slot_comment[key]!r}")
        if key in decl.field_slot_comment_extra:
            kwargs.append(f"comment_extra={decl.field_slot_comment_extra[key]!r}")
        lines.append(f"{decl.name}.{field_name}.slot({index}, {', '.join(kwargs)})")


def _format_default(default: object) -> str:
    """Format a field default, rendering ``AutoDefault`` as an ``auto(...)`` call."""
    if isinstance(default, AutoDefault):
        args: list[str] = []
        if default.start != 1:
            args.append(f"start={default.start}")
        if default.step != 1:
            args.append(f"step={default.step}")
        return f"auto({', '.join(args)})"
    return _format_literal(default)


def _format_literal(default: object) -> str:
    """Format a Python literal for generated code."""
    if isinstance(default, bool):
        return "True" if default else "False"
    if isinstance(default, float):
        return repr(default)
    if isinstance(default, int):
        return str(default)
    if isinstance(default, str):
        return repr(default)
    return repr(default)


def _emit_program(
    lines: list[str],
    rungs: list[_AnalyzedRung],
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    *,
    subroutines: list[_SubroutineInfo] | None = None,
    structured_map: TagMap | None = None,
    call_func_map: dict[str, str] | None = None,
) -> None:
    """Emit the program body."""
    lines.append("with Program() as logic:")

    if not rungs and not subroutines:
        lines.append("    pass")
        return

    _emit_rung_sequence(
        lines,
        rungs,
        collection,
        nicknames,
        indent=1,
        structured_map=structured_map,
        call_func_map=call_func_map,
    )

    # Emit subroutine blocks
    if subroutines:
        for sub in subroutines:
            sub_rungs = sub.analyzed
            if sub_rungs and _is_trailing_return(sub_rungs[-1]):
                sub_rungs = sub_rungs[:-1]
            lines.append("")
            lines.append(f"    with subroutine({_string_literal(sub.name)}):")
            if sub_rungs:
                _emit_rung_sequence(
                    lines,
                    sub_rungs,
                    collection,
                    nicknames,
                    indent=2,
                    structured_map=structured_map,
                    call_func_map=call_func_map,
                )
            else:
                lines.append("        pass")


def _emit_rung_sequence(
    lines: list[str],
    rungs: list[_AnalyzedRung],
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    indent: int,
    structured_map: TagMap | None = None,
    call_func_map: dict[str, str] | None = None,
    index: bool = False,
) -> None:
    """Emit a sequence of rungs (main program or subroutine body)."""
    if not rungs:
        pad = "    " * indent
        lines.append(f"{pad}pass")
        return

    rung_number = 0
    i = 0
    first = True
    while i < len(rungs):
        rung = rungs[i]

        if rung.role is RungRole.FORLOOP_START:
            if not first:
                lines.append("")
            first = False
            rung_number += 1
            end = _emit_forloop(
                lines,
                rungs,
                i,
                collection,
                nicknames,
                indent=indent,
                structured_map=structured_map,
                call_func_map=call_func_map,
                rung_number=rung_number if index else None,
            )
            # The body rungs and next() rungs count, nested loops included.
            rung_number += end - i - 1
            i = end
            continue

        if rung.role is RungRole.FORLOOP_NEXT:
            # Should have been consumed by forloop handler
            i += 1
            continue

        if not first and not rung.is_continued:
            lines.append("")
        first = False
        if not rung.is_continued:
            rung_number += 1
        _emit_rung(
            lines,
            rung,
            collection,
            nicknames,
            indent=indent,
            structured_map=structured_map,
            call_func_map=call_func_map,
            rung_number=rung_number if index and not rung.is_continued else None,
        )
        i += 1


def _emit_forloop(
    lines: list[str],
    rungs: list[_AnalyzedRung],
    start_idx: int,
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    indent: int,
    structured_map: TagMap | None = None,
    call_func_map: dict[str, str] | None = None,
    rung_number: int | None = None,
    bare: bool = False,
) -> int:
    """Emit a for/next block and return the index after its next() rung.

    A wire-only body rung becomes a bare instruction.  Any other body rung becomes a
    ``with rung(...)`` inside the loop.  A nested for() becomes a nested loop.
    """
    pad = "    " * indent
    for_rung = rungs[start_idx]

    with _rung_errors(for_rung):
        # Build the rung conditions
        conditions_str = _build_conditions_str(for_rung, collection, nicknames, structured_map)

        # Parse for() token to get count and kwargs
        af = for_rung.instructions[0].af_token if for_rung.instructions else ""
        match = _FUNC_RE.match(af)
        kw_parts = []
        count_arg = "1"
        if match:
            args, kwargs = _parse_af_args(match.group(3) or "")
            if args:
                count_arg = _sub_operand(args[0], collection, nicknames, structured_map)
            for k, v in kwargs:
                rendered_v = _sub_operand_kwarg(k, v, collection, nicknames, structured_map)
                kw_parts.append(f"{k}={rendered_v}")

    # Emit the rung with the forloop.  A bare nested loop has no rung of its own, so
    # the caller passes one indent less and this skips the header.
    if not bare:
        _emit_rung_header(lines, for_rung, conditions_str, indent, rung_number=rung_number)

    forloop_args = count_arg
    if kw_parts:
        forloop_args += ", " + ", ".join(kw_parts)
    lines.append(f"{pad}    with forloop({forloop_args}):")

    body_pad = "    " * (indent + 2)
    body_count = 0
    j = start_idx + 1
    while j < len(rungs) and rungs[j].role is not RungRole.FORLOOP_NEXT:
        body_rung = rungs[j]
        body_count += 1
        if body_rung.role is RungRole.FORLOOP_START:
            # A For rung with no contacts or comment nests as a bare loop.
            bare = body_rung.condition_tree is None and not body_rung.comment
            j = _emit_forloop(
                lines,
                rungs,
                j,
                collection,
                nicknames,
                indent=indent + 1 if bare else indent + 2,
                structured_map=structured_map,
                call_func_map=call_func_map,
                bare=bare,
            )
            continue
        body_condition, body_items = rung_blocks(body_rung)
        if (
            body_condition is None
            and not body_rung.comment
            and body_items
            and not any(isinstance(item, _BranchBlock) for item in body_items)
        ):
            with _rung_errors(body_rung):
                _emit_blocks(
                    lines,
                    body_items,
                    collection,
                    nicknames,
                    indent + 2,
                    structured_map,
                    call_func_map,
                )
        else:
            _emit_rung(
                lines,
                body_rung,
                collection,
                nicknames,
                indent=indent + 2,
                structured_map=structured_map,
                call_func_map=call_func_map,
            )
        j += 1

    if body_count == 0:
        lines.append(f"{body_pad}pass")
    return j + 1


def _emit_rung_header(
    lines: list[str],
    rung: _AnalyzedRung,
    conditions_str: str,
    indent: int,
    rung_number: int | None = None,
) -> None:
    """Emit comment() call (if any) followed by 'with rung(...):' line."""
    pad = "    " * indent
    if rung.comment:
        _emit_comment(lines, rung.comment, indent)
    continued = ".continued()" if rung.is_continued else ""
    suffix = f"  # R{rung_number}" if rung_number is not None else ""
    if conditions_str:
        lines.append(f"{pad}with rung({conditions_str}){continued}:{suffix}")
    else:
        lines.append(f"{pad}with rung(){continued}:{suffix}")


def _emit_rung(
    lines: list[str],
    rung: _AnalyzedRung,
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    indent: int,
    structured_map: TagMap | None = None,
    call_func_map: dict[str, str] | None = None,
    rung_number: int | None = None,
) -> None:
    """Emit a single rung from the blocks :func:`rung_blocks` shapes it into."""
    with _rung_errors(rung):
        _emit_rung_body(
            lines, rung, collection, nicknames, indent, structured_map, call_func_map, rung_number
        )


def _emit_rung_body(
    lines: list[str],
    rung: _AnalyzedRung,
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    indent: int,
    structured_map: TagMap | None,
    call_func_map: dict[str, str] | None,
    rung_number: int | None,
) -> None:
    pad = "    " * indent
    condition, items = rung_blocks(rung)
    conditions_str = _render_condition_tree(condition, collection, nicknames, structured_map)

    if not items:
        # Empty or NOP-only rung — preserve with pass (comment-only rungs survive).
        if not rung.instructions and not rung.comment:
            return  # truly empty, no comment — skip
        _emit_rung_header(lines, rung, conditions_str, indent, rung_number=rung_number)
        lines.append(f"{pad}    pass")
        return

    _emit_rung_header(lines, rung, conditions_str, indent, rung_number=rung_number)
    _emit_blocks(lines, items, collection, nicknames, indent + 1, structured_map, call_func_map)


def _emit_blocks(
    lines: list[str],
    items: list[_BlockItem],
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    indent: int,
    structured_map: TagMap | None = None,
    call_func_map: dict[str, str] | None = None,
) -> None:
    """Render instructions and nested ``with branch(...)`` blocks."""
    pad = "    " * indent
    for item in items:
        if isinstance(item, _BranchBlock):
            branch_cond = _render_sp_node(item.tree, collection, nicknames, structured_map)
            lines.append(f"{pad}with branch({branch_cond}):")
            _emit_blocks(
                lines, item.items, collection, nicknames, indent + 1, structured_map, call_func_map
            )
            continue
        _emit_instruction(lines, item, collection, nicknames, indent, structured_map, call_func_map)


def _render_sp_node(
    node: SPNode,
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    structured_map: TagMap | None = None,
) -> str:
    """Render an SP tree node to Python condition syntax."""
    if isinstance(node, Leaf):
        return _render_condition(node.label, collection, nicknames, structured_map)

    if isinstance(node, Series):
        return ", ".join(
            _render_sp_node(child, collection, nicknames, structured_map) for child in node.children
        )

    if isinstance(node, Parallel):
        parts: list[str] = []
        for child in node.children:
            rendered = _render_sp_node(child, collection, nicknames, structured_map)
            if isinstance(child, Series) and len(child.children) > 1:
                parts.append(f"And({rendered})")
            else:
                parts.append(rendered)
        if len(parts) == 1:
            return parts[0]
        return f"Or({', '.join(parts)})"

    raise ValueError(f"Unsupported topology node for codegen: {type(node).__name__}")


def _build_conditions_str(
    rung: _AnalyzedRung,
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    structured_map: TagMap | None = None,
) -> str:
    """Build the condition string for a rung() constructor."""
    return _render_condition_tree(rung.condition_tree, collection, nicknames, structured_map)


def _render_condition_tree(
    tree: SPNode | None,
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    structured_map: TagMap | None = None,
) -> str:
    """Render a rung condition tree.  Return ``""`` when the rung is unconditional."""
    if tree is None:
        return ""
    return _render_sp_node(tree, collection, nicknames, structured_map)


_NO_CHOICE_LITERAL = object()


def _parse_choice_literal(text: str) -> object:
    """Return a Python scalar for a CLICK literal, or a private sentinel."""
    hex_match = _CLICK_HEX_RE.fullmatch(text.strip())
    if hex_match is not None:
        return int(hex_match.group(1), 16)
    code_char = _text_code_value(text)
    if code_char is not None:
        return code_char
    if text.strip().startswith('"'):
        return _csv_string_value(text.strip())
    try:
        value = ast.literal_eval(text.strip())
    except (SyntaxError, ValueError):
        return _NO_CHOICE_LITERAL
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return _NO_CHOICE_LITERAL
    return value


def _render_choice_literal(
    literal: str,
    tag_operand: str,
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    structured_map: TagMap | None,
) -> str | None:
    """Render a stored scalar as ``Tag.choice(label)`` when metadata permits."""
    choices = collection.choice_maps.get(tag_operand.strip())
    if choices is None:
        return None
    value = _parse_choice_literal(literal)
    if value is _NO_CHOICE_LITERAL:
        return None
    tag = _sub_operand(tag_operand.strip(), collection, nicknames, structured_map)
    for choice_value, label in choices.items():
        if choice_value == value:
            return f"{tag}.choice({label!r})"
    return None


def _render_condition(
    token: str,
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    structured_map: TagMap | None = None,
) -> str:
    """Render a condition token to Python expression."""
    # Negation
    if token.startswith("~"):
        inner = _sub_operand(token[1:], collection, nicknames, structured_map)
        return f"~{inner}"

    # Function wrapper: rise(X001), fall(X001), immediate(X001)
    match = _FUNC_RE.match(token)
    if match:
        func_name = match.group(2)
        args_str = match.group(3) or ""
        if func_name in _CONDITION_WRAPPERS:
            inner = _sub_operand(args_str, collection, nicknames, structured_map)
            return f"{func_name}({inner})"

    # Comparison: DS1==5, DS1!=DS2
    cmp_parts = _split_compare(token)
    if cmp_parts:
        left_token, op, right_token = cmp_parts
        left = _sub_operand(left_token, collection, nicknames, structured_map)
        right = _render_choice_literal(
            right_token, left_token, collection, nicknames, structured_map
        )
        if right is None:
            left_choice = _render_choice_literal(
                left_token, right_token, collection, nicknames, structured_map
            )
            if left_choice is not None:
                left = left_choice
            right = _sub_operand(right_token, collection, nicknames, structured_map)
        return f"{left} {op} {right}"

    # Plain operand
    return _sub_operand(token, collection, nicknames, structured_map)


def _emit_instruction(
    lines: list[str],
    instr: _InstructionInfo,
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    indent: int,
    structured_map: TagMap | None = None,
    call_func_map: dict[str, str] | None = None,
) -> None:
    """Emit a single instruction call."""
    pad = "    " * indent
    af = instr.af_token

    if not af:
        return

    if af == "NOP":
        lines.append(f"{pad}nop()")
        return

    if af.startswith("as_drawn("):
        lines.extend(_render_as_drawn(af, pad))
        return

    rendered = _render_af_token(af, collection, nicknames, structured_map, call_func_map)

    # Handle pin chaining
    pin_strs: list[str] = []
    for pin in instr.pins:
        pin_rendered = _render_pin(pin, collection, nicknames, structured_map)
        pin_strs.append(pin_rendered)

    line = f"{pad}{rendered}{''.join(pin_strs)}"

    # Append inline comment for partial-structure ranges
    if collection.range_comments:
        comments: list[str] = []
        all_tokens = af + " ".join(pin.arg for pin in instr.pins if pin.arg)
        for rm in _RANGE_RE.finditer(all_tokens):
            range_key = rm.group(0)
            comment = collection.range_comments.get(range_key)
            if comment is not None and comment not in comments:
                comments.append(comment)
        if comments:
            line += "  " + "  ".join(comments)

    lines.append(line)


_SEARCH_OP_RE = re.compile(r"^(.+?)\s+(==|!=|<=|>=|<|>)\s+(.+)$")


def _render_search_token(
    args: list[str],
    kwargs: list[tuple[str, str]],
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    structured_map: TagMap | None = None,
) -> str:
    """Render search CSV token as ``search(range <op> value, ...)``."""
    # First positional arg is the comparison expression: "RANGE OP VALUE"
    raw = args[0] if args else ""
    m = _SEARCH_OP_RE.match(raw)
    if m:
        range_expr = _sub_operand(m.group(1), collection, nicknames, structured_map)
        op = m.group(2)
        value_expr = _sub_operand(m.group(3), collection, nicknames, structured_map)
        comparison = f"{range_expr} {op} {value_expr}"
    else:
        comparison = _sub_operand(raw, collection, nicknames, structured_map)
    rest: list[str] = []
    for key, value in kwargs:
        if key in _DROP_KWARGS:
            continue
        rendered_v = _sub_operand_kwarg(key, value, collection, nicknames, structured_map)
        rest.append(f"{key}={rendered_v}")
    return f"search({', '.join([comparison, *rest])})"


def _merge_timer_counter_args(
    done_bit_operand: str,
    collection: _OperandCollection,
) -> str | None:
    """Merge done_bit + accumulator operands into a Timer or Counter reference.

    Returns the clone var_name, or None if the operand can't be parsed.
    """
    for decl in collection.timer_counter_clones:
        if decl.done_operand == done_bit_operand:
            return decl.var_name
    return None


_FRIENDLY_TIMER_UNITS: dict[str, str] = {
    "Ts": "sec",
    "Tm": "min",
    "Th": "hour",
    "Td": "day",
}


def _render_timer_counter_call(
    py_func: str,
    args: list[str],
    kwargs: list[tuple[str, str]],
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    structured_map: TagMap | None,
) -> str | None:
    """Render timer/counter calls using pyrung's modern positional syntax."""
    if len(args) < 2:
        return None

    udt_ref = _merge_timer_counter_args(args[0], collection)
    if udt_ref is None:
        return None

    rendered_parts: list[str] = [udt_ref]
    remaining_kwargs: list[str] = []
    preset_arg: str | None = None
    unit_arg: str | None = None

    for key, value in kwargs:
        if key in _DROP_KWARGS:
            continue
        if key == "preset":
            preset_arg = _sub_operand_kwarg(key, value, collection, nicknames, structured_map)
            continue
        if key == "unit":
            if value != "Tms":
                friendly = _FRIENDLY_TIMER_UNITS.get(value, value)
                unit_arg = f'"{friendly}"'
            continue
        rendered_v = _sub_operand_kwarg(key, value, collection, nicknames, structured_map)
        remaining_kwargs.append(f"{key}={rendered_v}")

    if preset_arg is not None:
        rendered_parts.append(preset_arg)
    if unit_arg is not None:
        rendered_parts.append(unit_arg)
    rendered_parts.extend(remaining_kwargs)
    return f"{py_func}({', '.join(rendered_parts)})"


def _render_out_variant_call(
    py_func: str,
    args: list[str],
    kwargs: list[tuple[str, str]],
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    structured_map: TagMap | None,
) -> str | None:
    """Render debounce/flasher/timed with each phase as ``(Timer, preset)``."""
    from pyrung.click.codegen.utils import _out_variant_timer_pairs

    if len(args) != 1:
        return None
    values = dict(kwargs)
    phases: dict[str, tuple[str, str]] = {}
    for side, done_operand, _acc in _out_variant_timer_pairs(kwargs):
        udt_ref = _merge_timer_counter_args(done_operand, collection)
        preset = values.get(f"{side}_preset")
        if udt_ref is None or preset is None:
            return None
        phases[side] = (
            udt_ref,
            _sub_operand_kwarg(f"{side}_preset", preset, collection, nicknames, structured_map),
        )
    target = _sub_operand(args[0], collection, nicknames, structured_map)
    unit = values.get("unit", "Tms")
    unit_arg = None if unit == "Tms" else f'"{_FRIENDLY_TIMER_UNITS.get(unit, unit)}"'

    if py_func == "timed":
        if set(phases) != {"on"}:
            return None
        timer, preset = phases["on"]
        parts = [target, timer, preset]
        if unit_arg is not None:
            parts.append(unit_arg)
        if values.get("maintained") in {"1", "True"}:
            parts.append("maintained=True")
        return f"timed({', '.join(parts)})"

    if not phases:
        return None
    parts = [target]
    parts.extend(f"{side}=({timer}, {preset})" for side, (timer, preset) in phases.items())
    if unit_arg is not None:
        parts.append(f"unit={unit_arg}")
    return f"{py_func}({', '.join(parts)})"


def _unknown_af(token: str) -> str:
    """Return the message for AF column text that is no instruction or operand pyrung knows."""
    return (
        f"The AF column holds {token!r}, which is not an instruction or an operand that "
        "pyrung knows. If it is a CLICK instruction that pyrung does not support yet, "
        "please report it."
    )


def _render_undecoded(token: str, args_str: str) -> str:
    """Render laddercodec's ``undecoded("<error>",rung=N,...,stop=end)`` as a pyrung call.

    laddercodec checks the fields, so the importer refuses a token that laddercodec refuses.
    """
    from laddercodec import Undecoded

    args, kwargs = _parse_af_args(args_str)
    fields = dict(kwargs)
    known = {"rung", "row", "column", "stop", "lone_next", "to_the_end"}
    if len(args) != 1 or not args[0].startswith('"') or set(fields) - known:
        raise ValueError(
            f"The AF column holds {token!r}. laddercodec writes an undecoded marker as "
            'undecoded("<error>",rung=N,row=R,column=C,stop=end), with row and column optional.'
        )

    def whole(key: str) -> int | None:
        text = fields.get(key)
        if text is None:
            return None
        if not (text.isascii() and text.isdigit()):
            raise ValueError(f"The AF column holds {token!r}. Its {key}= must be a whole number.")
        return int(text)

    rung = whole("rung")
    stop = fields.get("stop")
    if rung is None or stop is None:
        raise ValueError(f"The AF column holds {token!r}. It needs rung= and stop=.")
    lone_next = fields.get("lone_next")
    if lone_next is not None and not re.fullmatch(r"\[\d+(,\d+)*\]", lone_next):
        raise ValueError(
            f"The AF column holds {token!r}. Its lone_next= must be a list of whole numbers."
        )
    to_the_end = fields.get("to_the_end")
    if to_the_end is not None and to_the_end != "1":
        raise ValueError(
            f"The AF column holds {token!r}. laddercodec writes to_the_end=1 or leaves it out."
        )
    marker = Undecoded(_csv_string_value(args[0]), rung, whole("row"), whole("column"), stop)  # ty: ignore[invalid-argument-type]
    parts = [_string_literal(marker.error), f"rung={marker.rung}"]
    if marker.row is not None:
        parts.append(f"row={marker.row}")
    if marker.column is not None:
        parts.append(f"column={marker.column}")
    parts.append(f"stop={_string_literal(marker.stop)}")
    if lone_next is not None:
        parts.append(f"lone_next={lone_next.replace(',', ', ')}")
    if to_the_end is not None:
        parts.append("to_the_end=True")
    return f"undecoded({', '.join(parts)})"


def _render_as_drawn(token: str, pad: str) -> list[str]:
    """Return the lines of the ``as_drawn()`` call that *token* stands for.

    *token* is the text that ``as_drawn_token()`` makes. Each row goes on its own line at
    the call's indent. A row that a triple-quoted string can't hold puts the rows in one
    plain string instead.
    """
    stop, _, literal = token[len("as_drawn(") : -1].partition(",")
    text = ast.literal_eval(literal)
    call_end = f", stop={_string_literal(stop)})"
    printable = all(char.isprintable() for line in text.split("\n") for char in line)
    delimiter = next(
        (quotes for quotes in ('"""', "'''") if quotes not in text),
        None,
    )
    if delimiter is None or not printable:
        return [f"{pad}as_drawn({text!r}{call_end}"]
    prefix = "r" if "\\" in text else ""
    lines = [f"{pad}as_drawn({prefix}{delimiter}"]
    lines.extend(f"{pad}{line}" for line in text.split("\n"))
    lines.append(f"{pad}{delimiter}{call_end}")
    return lines


def _render_af_token(
    token: str,
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    structured_map: TagMap | None = None,
    call_func_map: dict[str, str] | None = None,
) -> str:
    """Render an AF token to a pyrung DSL call."""
    match = _FUNC_RE.match(token)
    if not match:
        # Safeguard: reject unknown bare text that isn't a recognised operand.
        # Known operands are substituted normally; anything else is an error
        # that would produce invalid Python (bare undefined names).
        try:
            sub = _sub_operand(token, collection, nicknames, structured_map)
        except ValueError as exc:
            raise ValueError(_unknown_af(token)) from exc
        if sub == token and token not in collection.tags:
            raise ValueError(_unknown_af(token))
        return sub

    func_name = match.group(2)
    args_str = match.group(3) or ""

    if func_name not in _INSTRUCTION_NAMES:
        raise ValueError(_unknown_af(func_name))

    # Map CSV token names → Python DSL names
    _CSV_TO_DSL = {
        "return": "return_early",
        "end": "end_early",
        "break": "break_loop",
        "continue": "continue_loop",
    }
    py_func = _CSV_TO_DSL.get(func_name, func_name)

    # In project mode, call("name") → call(func_name) using bare identifier
    if func_name == "call" and call_func_map is not None and args_str:
        # Strip surrounding quotes from the subroutine name
        sub_name = _csv_string_value(args_str.strip())
        func_id = call_func_map.get(sub_name)
        if func_id is not None:
            return f"call({func_id})"

    # raw(ClassName,fields...) → raw("ClassName", 'fields...')
    # Single-quote fields because values may contain double quotes (e.g. "TEST").
    if func_name == "raw":
        parts = args_str.split(",", 1)
        class_name = parts[0].strip()
        fields = parts[1].strip() if len(parts) > 1 else ""
        return f"raw({_string_literal(class_name)}, {fields!r})"

    if func_name == "undecoded":
        return _render_undecoded(token, args_str)

    if not args_str:
        return f"{py_func}()"

    args, kwargs = _parse_af_args(_with_hex_text_convert(func_name, args_str))

    hex_text = (
        _hex_text_copy(args[0], args[1], dict(kwargs).get("convert"))
        if func_name == "copy" and len(args) >= 2
        else None
    )

    # search("cond",value=V,search_range=R,...) → search(R <op> V, ...)
    if func_name == "search":
        return _render_search_token(args, kwargs, collection, nicknames, structured_map)

    # Timer/counter instructions: merge done_bit + accumulator into the timer or counter name
    if func_name in {"on_delay", "off_delay", "count_up", "count_down"} and len(args) >= 2:
        rendered_timer_counter = _render_timer_counter_call(
            py_func,
            args,
            kwargs,
            collection,
            nicknames,
            structured_map,
        )
        if rendered_timer_counter is not None:
            return rendered_timer_counter

    if func_name in {"debounce", "flasher", "timed"}:
        rendered_out_variant = _render_out_variant_call(
            py_func, args, kwargs, collection, nicknames, structured_map
        )
        if rendered_out_variant is not None:
            return rendered_out_variant

    rendered_parts = []
    first_arg = None
    if func_name == "copy" and len(args) >= 2 and not any(k == "convert" for k, _ in kwargs):
        first_arg = _render_choice_literal(args[0], args[1], collection, nicknames, structured_map)
    if func_name == "math" and args:
        first_arg = _render_math_formula(
            args[0],
            hex_mode=("mode", "hex") in kwargs,
            collection=collection,
            nicknames=nicknames,
            structured_map=structured_map,
        )
    if func_name == "fill" and len(args) >= 2 and _real_zero_fill(args[0], args[1]):
        first_arg = "0.0"
    for index, arg in enumerate(args):
        if index == 0 and first_arg is not None:
            rendered_parts.append(first_arg)
        else:
            rendered_parts.append(_sub_operand(arg, collection, nicknames, structured_map))
    hex_fill = _hex_digit_fill(args[0], args[1]) if func_name == "fill" and len(args) >= 2 else None
    if hex_fill is not None:
        rendered_parts.append(f"hex={hex_fill}")
    for key, value in kwargs:
        if key in _DROP_KWARGS:
            continue
        rendered_v = _sub_operand_kwarg(
            key, value, collection, nicknames, structured_map, hex_text=hex_text
        )
        rendered_parts.append(f"{key}={rendered_v}")

    return f"{py_func}({', '.join(rendered_parts)})"


def _render_pin(
    pin: _PinInfo,
    collection: _OperandCollection,
    nicknames: dict[str, str] | None,
    structured_map: TagMap | None = None,
) -> str:
    """Render a pin as a chained method call."""
    if pin.name not in _PIN_NAMES:
        raise ValueError(f"Unrecognised instruction pin: {pin.name!r}")
    cond: str | None = None
    if pin.condition_tree is not None:
        cond = _render_sp_node(pin.condition_tree, collection, nicknames, structured_map)
    elif pin.conditions:
        if len(pin.conditions) != 1:
            raise ValueError(
                internal_error(
                    f"Pin .{pin.name}() cannot be rendered losslessly without a full "
                    f"condition tree. It has {len(pin.conditions)} flat condition tokens"
                )
            )
        cond = _render_condition(pin.conditions[0], collection, nicknames, structured_map)
    args = [cond] if cond else []
    if pin.arg:
        # Only .jump() takes an argument: its keyword-only step.
        args.append(f"step={_sub_operand(pin.arg, collection, nicknames, structured_map)}")
    return f".{pin.name}({', '.join(args)})"


def _comment_triple_delimiter(comment: str) -> str | None:
    """Choose a safe readable delimiter, or defer to repr literals."""
    if "\\" in comment or any(not char.isprintable() and char != "\n" for char in comment):
        return None

    delimiters = sorted(('"""', "'''"), key=lambda delimiter: comment.count(delimiter[0]))
    for delimiter in delimiters:
        quote = delimiter[0]
        if delimiter not in comment and not comment.endswith(quote):
            return delimiter
    return None


def _emit_comment(lines: list[str], comment: str, indent: int) -> None:
    """Emit a comment() call above the rung."""
    pad = "    " * indent
    delimiter = _comment_triple_delimiter(comment) if "\n" in comment else None
    if delimiter is not None:
        parts = comment.split("\n")
        content_pad = "    " * (indent + 1)
        lines.append(f"{pad}comment({delimiter}\\")
        for part in parts[:-1]:
            lines.append(f"{content_pad}{part}" if part else "")
        lines.append(f"{content_pad}{parts[-1]}{delimiter})")
    elif "\n" in comment or "\r" in comment:
        # repr() is the failsafe for ambiguous delimiters, backslashes, and
        # control characters; adjacent literals preserve readable line breaks.
        content_pad = "    " * (indent + 1)
        lines.append(f"{pad}comment(")
        for part in comment.splitlines(keepends=True):
            lines.append(f"{content_pad}{part!r}")
        lines.append(f"{pad})")
    else:
        lines.append(f"{pad}comment({comment!r})")


def _emit_tag_map(lines: list[str], collection: _OperandCollection) -> None:
    """Emit the TagMap constructor."""
    has_structures = bool(collection.structures)
    has_clones = bool(collection.timer_counter_clones)
    has_blocks = bool(collection.plain_blocks)
    use_list_form = has_structures or has_clones

    has_flat = False

    # Count non-empty sections to decide whether to add headers
    section_count = sum([has_structures, has_clones, has_blocks, has_flat])
    use_headers = section_count >= 2

    if section_count == 0:
        lines.append("mapping = TagMap({})")
        return

    if use_list_form:
        lines.append("mapping = TagMap([")
    else:
        lines.append("mapping = TagMap({")

    if use_list_form:
        # Structure-level map_to entries
        if has_structures and use_headers:
            lines.append("    # --- Structures ---")
        for sdecl in collection.structures:
            if sdecl.structure_type == "named_array":
                # Named arrays use a single contiguous range
                lines.append(
                    f"    *{sdecl.name}.map_to("
                    f"{sdecl.hw_block_var}.select({sdecl.hw_start}, {sdecl.hw_end})),"
                )
            else:
                # UDTs may span multiple memory types → per-field map_to
                for fn, _, _ in sdecl.fields:
                    fhw = sdecl.field_hw.get(fn)
                    if fhw is None:
                        continue
                    if fhw.start == fhw.end:
                        lines.append(f"    {sdecl.name}.{fn}.map_to({fhw.block_var}[{fhw.start}]),")
                    else:
                        lines.append(
                            f"    {sdecl.name}.{fn}.map_to("
                            f"{fhw.block_var}.select({fhw.start}, {fhw.end})),"
                        )
        # Timer/counter clone map_to entries
        if has_clones and use_headers:
            lines.append("    # --- Timers & Counters ---")
        for decl in collection.timer_counter_clones:
            if decl.kind == "Timer":
                lines.append(f"    {decl.var_name}.Done.map_to(t[{decl.index}]),")
                lines.append(f"    {decl.var_name}.Acc.map_to(td[{decl.index}]),")
            else:
                lines.append(f"    {decl.var_name}.Done.map_to(ct[{decl.index}]),")
                lines.append(f"    {decl.var_name}.Acc.map_to(ctd[{decl.index}]),")
        # Plain block map_to entries
        if has_blocks and use_headers:
            lines.append("    # --- Blocks ---")
        for bdecl in sorted(collection.plain_blocks, key=lambda decl: decl.var_name):
            lines.append(
                f"    {bdecl.var_name}.map_to({bdecl.hw_block_var}.select({bdecl.hw_start}, {bdecl.hw_end})),"  # noqa: E501
            )
        lines.append("])")
    else:
        if has_blocks and use_headers:
            lines.append("    # --- Blocks ---")
        for bdecl in sorted(collection.plain_blocks, key=lambda decl: decl.var_name):
            lines.append(
                f"    {bdecl.var_name}: {bdecl.hw_block_var}.select({bdecl.hw_start}, {bdecl.hw_end}),"
            )

        lines.append("})")

    # Indexing the bank first makes slot() change the mapped tag itself.
    keys = collection.mapped_slot_settings.keys() | collection.mapped_slot_metadata.keys()
    for block_var, index in sorted(keys):
        settings = collection.mapped_slot_settings.get((block_var, index), {})
        kwargs = [f"{key}={_format_literal(value)}" for key, value in settings.items()]
        metadata = collection.mapped_slot_metadata.get((block_var, index))
        if metadata is not None:
            _append_metadata_kwargs(kwargs, metadata, collection)
        lines.append(f"_ = {block_var}[{index}]  # so that slot() changes the mapped tag")
        lines.append(f"{block_var}.slot({index}, {', '.join(kwargs)})")


def _emit_slot_overrides(lines: list[str], collection: _OperandCollection) -> None:
    """Emit slot name overrides for nicknamed addresses inside ranges."""
    if not collection.range_aliases:
        return
    out: list[str] = []
    for hw_addr, nickname in sorted(collection.range_aliases.items()):
        if hw_addr in collection.tags:
            continue
        parsed = _parse_operand_prefix(hw_addr)
        if parsed:
            _, _, block_var, index = parsed
            out.append(f"{block_var}.slot({index}, name={_string_literal(nickname)})")
    if out:
        lines.extend(out)
        lines.append("")
