from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

import pyclickplc
from pyclickplc.addresses import format_address_display, parse_address
from pyclickplc.banks import DEFAULT_RETENTIVE

from pyrung.click.codegen.analyzer import _analyze_rungs
from pyrung.click.codegen.collector import _builtin_retentive, _collect_operands
from pyrung.click.codegen.emitter import _generate_code
from pyrung.click.codegen.parser import (
    _find_call_names,
    _parse_csv,
    _parse_rows,
    _parse_subroutines,
)
from pyrung.click.codegen.shaping import emitted_logic_mismatch
from pyrung.click.tag_map._parsers import (
    _hardware_block_for,
    _parse_default,
    _tag_type_for_memory_type,
)
from pyrung.click.validation.initial_values import _refuse_txt_initial_values
from pyrung.core.storage import char_default
from pyrung.core.structure import resolve_default
from pyrung.core.tag import TagType

if TYPE_CHECKING:
    from pyrung.click.codegen.models import _AnalyzedRung, _OperandCollection, _SubroutineInfo
    from pyrung.click.ladder.types import LadderBundle
    from pyrung.click.tag_map import TagMap


class CodegenIdentityError(Exception):
    """Generated code would not rebuild the settings in the nickname CSV.

    The ``validate=True`` check raises this error when the generated declarations would give
    an address a different Retentive setting or initial value than its CSV row has.
    """


def _declared_settings(
    collection: _OperandCollection,
) -> dict[tuple[str, int], tuple[str, bool, object]]:
    """Return the name, Retentive setting and default that the declarations give each address.

    The keys are ``(memory_type, address)``. An address that no declaration sets is left out.
    """
    declared: dict[tuple[str, int], tuple[str, bool, object]] = {}

    def declare(
        memory_type: str,
        address: int,
        retentive: bool | None,
        default: object,
        name: str | None = None,
    ) -> None:
        if memory_type not in DEFAULT_RETENTIVE:
            return  # xd0u and yd0u
        if retentive is None:
            retentive = DEFAULT_RETENTIVE[memory_type]
        name = name or format_address_display(memory_type, address)
        declared[(memory_type, address)] = (name, retentive, default)

    for operand, tag in collection.tags.items():
        if operand in collection.semantic_operands or operand in collection.timer_counter_operands:
            continue
        declare(tag.block_var.upper(), tag.block_index, tag.retentive, tag.default)
    unmapped = collection.unmapped_retentive.keys() | collection.unmapped_defaults.keys()
    for bank, address in unmapped:
        declare(
            bank.upper(),
            address,
            collection.unmapped_retentive.get((bank, address)),
            collection.unmapped_defaults.get((bank, address)),
        )
    for clone in collection.timer_counter_clones:
        for field_name, operand in (("Done", clone.done_operand), ("Acc", clone.acc_operand)):
            memory_type, address = parse_address(operand)
            settings = collection.mapped_slot_settings.get((memory_type.lower(), address), {})
            retentive = _builtin_retentive(clone.kind, field_name)
            declare(
                memory_type,
                address,
                clone.retentive.get(field_name, retentive),
                settings.get("default"),
            )
    for block in collection.plain_blocks:
        memory_type = block.hw_block_var.upper()
        hardware = _hardware_block_for(memory_type).select(block.hw_start, block.hw_end)
        slots = [slot for _, slot in sorted(block.slots.items())]
        for address, slot in zip(hardware.addresses, slots, strict=True):
            declare(
                memory_type,
                address,
                slot.retentive,
                slot.default if slot.default_overridden and not slot.retentive else None,
                f"{block.name}[{slot.index}]",
            )
    for structure in collection.structures:
        for field_name, _, base_default in structure.fields:
            hw = structure.field_hw.get(field_name)
            if hw is None:
                continue
            memory_type = hw.block_var.upper()
            if structure.structure_type == "named_array":
                stride = structure.stride or 1
                addresses = [hw.start + i * stride for i in range(structure.count)]
            else:
                hardware = _hardware_block_for(memory_type).select(hw.start, hw.end)
                addresses = list(hardware.addresses)
            for index, address in enumerate(addresses, start=1):
                key = (field_name, index)
                retentive = structure.field_slot_retentive.get(
                    key, structure.field_retentive[field_name]
                )
                declare(
                    memory_type,
                    address,
                    retentive,
                    structure.field_slot_default.get(key, resolve_default(base_default, index)),
                    f"{structure.name}.{field_name}[{index}]",
                )
    return declared


def _verify_codegen_identity(
    collection: _OperandCollection,
    structured_map: TagMap | None,
) -> None:
    """Raise when a declaration would change a CSV row's Retentive setting or initial value.

    The check reads the declarations and does not run the generated code. It expects a
    retentive address to have the type default, because pyrung does not import the initial
    value of a retentive address.
    """
    if structured_map is None:
        return

    declared = _declared_settings(collection)
    mismatches: list[str] = []
    for key, row in structured_map._source_rows.items():
        if not row.can_edit_retentive:
            continue
        tag_type = _tag_type_for_memory_type(row.memory_type)
        blank = _parse_default("", tag_type)
        unset = (row.display_address, DEFAULT_RETENTIVE[row.memory_type], None)
        name, retentive, default = declared.get(key, unset)
        default = blank if default is None else default
        source = blank if row.retentive else _parse_default(row.initial_value, tag_type)
        if tag_type is TagType.CHAR:
            default, source = char_default(default, name), char_default(source, name)
        if (retentive, default) != (row.retentive, source):
            mismatches.append(
                f"{name}: {row.display_address} in the nickname CSV needs "
                f"retentive={row.retentive}, default={source!r}, but the generated code has "
                f"retentive={retentive}, default={default!r}"
            )

    if mismatches:
        raise CodegenIdentityError(
            "The generated code would not rebuild these settings. This is a bug in pyrung. "
            "Please report it with your nickname CSV.\n  " + "\n  ".join(mismatches)
        )


def _verify_emitted_logic(
    analyzed: list[_AnalyzedRung],
    subroutines: list[_SubroutineInfo],
) -> None:
    """Fail when the generated code would change the logic the rows wire.

    Compare every output's AF token, full condition (each contact by its cell), pins,
    CLICK rung and wire in the source rows against the ``with rung`` / ``with branch``
    blocks that the emitter renders, row for row (see
    :func:`~pyrung.click.codegen.shaping.emitted_logic_mismatch`).
    """
    scopes = [("Main program", analyzed)]
    scopes.extend((f'Subroutine "{sub.name}"', sub.analyzed) for sub in subroutines)
    for scope_name, rungs in scopes:
        mismatch = emitted_logic_mismatch(rungs)
        if mismatch is not None:
            raise ValueError(
                f"{scope_name}: the generated code would change the rung logic. {mismatch}. "
                "This is a bug in pyrung. Please report it with the source CSV."
            )


def _prepare_codegen(
    source: str | Path | LadderBundle,
    *,
    nickname_csv: str | Path | None = None,
    nicknames: dict[str, str] | None = None,
    analog_inputs: Iterable[str] = (),
    validate: bool = False,
) -> tuple[
    list[_AnalyzedRung],
    _OperandCollection,
    dict[str, str] | None,
    list[_SubroutineInfo],
    TagMap | None,
]:
    """Shared pipeline: parse, analyze, collect operands.

    Returns (main_rungs, collection, nick_map, subroutines, structured_map).

    When *validate* is True, rung analysis raises ``ValueError`` for any source
    contact that reaches no output (a dropped condition — see
    ``analyzer._analyze_single_rung``); otherwise such drops only warn.
    """
    if nickname_csv is not None and nicknames is not None:
        raise ValueError("Provide nickname_csv or nicknames, not both.")

    nick_map: dict[str, str] | None = None
    structured_map: TagMap | None = None
    if nickname_csv is not None:
        from pyrung.click.tag_map import TagMap as _TagMap

        structured_map = _TagMap.from_nickname_file(Path(nickname_csv))
        nick_map = {
            slot.hardware_address: slot.logical_name
            for slot in structured_map.mapped_slots()
            if slot.source == "user"
        }
    elif nicknames is not None:
        nick_map = nicknames

    from pyrung.click.ladder.types import LadderBundle as _LadderBundle

    if isinstance(source, _LadderBundle):
        raw_rungs = _parse_rows(source.main_rows)
        main_file = None
        call_names = _find_call_names(raw_rungs)
        subroutines = _parse_subroutines_from_bundle(source, call_names, validate=validate)
    elif isinstance(source, (str, Path)):
        csv_path = Path(source)
        if csv_path.is_dir():
            main_path = csv_path / "main.csv"
            if not main_path.exists():
                raise ValueError(f"main.csv not found in {csv_path}")
            dir_path = csv_path
        else:
            main_path = csv_path
            dir_path = csv_path.parent

        raw_rungs = _parse_csv(main_path)
        main_file = main_path.name
        call_names = _find_call_names(raw_rungs)
        # CLICK keeps a subroutine that nothing calls, so read the folder even without a call.
        subroutines = (
            _parse_subroutines(dir_path, call_names, validate=validate)
            if call_names or (dir_path / "subroutines").is_dir()
            else []
        )
    else:
        raise TypeError(
            f"source must be a path (str/Path) or LadderBundle, got {type(source).__name__}"
        )

    analyzed = _analyze_rungs(
        raw_rungs,
        validate=validate,
        source_name="Main program",
        file_name=main_file,
        subroutine=False,
    )

    all_analyzed = list(analyzed)
    for sub in subroutines:
        all_analyzed.extend(sub.analyzed)
    collection = _collect_operands(
        all_analyzed, nick_map, structured_map=structured_map, analog_inputs=analog_inputs
    )

    if subroutines:
        collection.has_subroutine = True

    return analyzed, collection, nick_map, subroutines, structured_map


def ladder_to_pyrung(
    source: str | Path | LadderBundle,
    *,
    nickname_csv: str | Path | None = None,
    nicknames: dict[str, str] | None = None,
    analog_inputs: Iterable[str] = (),
    output_path: str | Path | None = None,
    validate: bool = True,
) -> str:
    """Convert Click ladder data to pyrung Python source code.

    The result runs from a string or a file. Each structure, timer and counter call
    passes its own name.

    Args:
        source: A file path (to main.csv or a directory containing main.csv
            and optional ``subroutines/*.csv`` files), or a
            :class:`LadderBundle` for in-memory round-trip without disk I/O.
        nickname_csv: Optional path to a Click nickname CSV file (Address.csv).
            Read via ``pyclickplc.read_csv()``, extracts ``{display_address: nickname}``
            pairs for variable name substitution.
        nicknames: Optional pre-parsed ``{operand: nickname}`` dict. Alternative
            to ``nickname_csv``; useful when the caller already has the map.
        analog_inputs: Analog input DF addresses supplied by project channel
            parameters; their generated tags are marked external.
        output_path: Optional path to write the generated Python file.
            If ``None``, the code is returned as a string only.
        validate: When *True* (default), run three codegen self-checks.  A settings
            check confirms that the declarations give each address the Retentive
            setting and initial value of its nickname CSV row (it raises
            :class:`CodegenIdentityError`).  A rung-analysis check confirms that no
            source contact is silently dropped for lack of wiring into an output.  A
            logic check confirms that every output in the generated code keeps the
            condition (each contact from its own cell), pins, CLICK rung and wire that
            the source rows give it.  The last two raise ``ValueError``.  When *False*,
            a dropped contact only warns and the logic check is skipped.

    Returns:
        The generated Python source code as a string.

    Raises:
        ValueError: If both ``nickname_csv`` and ``nicknames`` are provided,
            if required subroutine CSV files are missing, if the CSV format is
            invalid, or if ``validate`` is *True* and a rung drops a source
            contact (one that reaches no output, or one the generated code
            would leave out).
        TypeError: If ``source`` is not a supported type.
        CodegenIdentityError: If ``validate`` is *True* and the generated code would
            not give an address the settings of its nickname CSV row.
    """
    analyzed, collection, nick_map, subroutines, structured_map = _prepare_codegen(
        source,
        nickname_csv=nickname_csv,
        nicknames=nicknames,
        analog_inputs=analog_inputs,
        validate=validate,
    )

    if validate:
        _verify_emitted_logic(analyzed, subroutines)
        _verify_codegen_identity(collection, structured_map)

    code = _generate_code(
        analyzed, collection, nick_map, subroutines=subroutines, structured_map=structured_map
    )

    if output_path is not None:
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(code, encoding="utf-8")

    return code


def _parse_subroutines_from_bundle(
    bundle: LadderBundle,
    call_names: dict[str, str],
    *,
    validate: bool = False,
) -> list:
    """Parse subroutine rows from a LadderBundle (in-memory, no disk I/O)."""
    from pyrung.click.codegen.models import _SubroutineInfo
    from pyrung.click.codegen.utils import _slugify

    subs = []
    for subroutine_name, rows in bundle.subroutine_rows:
        slug = _slugify(subroutine_name)
        name = call_names.get(slug, subroutine_name)
        raw = _parse_rows(rows)
        analyzed = _analyze_rungs(
            raw,
            validate=validate,
            source_name=f'Subroutine "{name}"',
            subroutine=True,
        )
        subs.append(_SubroutineInfo(name=name, analyzed=analyzed))
    return subs


def ladder_to_pyrung_project(
    source: str | Path | LadderBundle,
    *,
    nickname_csv: str | Path | None = None,
    nicknames: dict[str, str] | None = None,
    analog_inputs: Iterable[str] = (),
    output_dir: str | Path | None = None,
    index: bool = False,
    overwrite: bool = False,
    machine_name: str = "PLC",
    validate: bool = True,
    host_guides: Sequence[str] = (),
) -> dict[str, str]:
    """Convert Click ladder data to a multi-file pyrung project.

    Generates an installable ``src/plc`` project with separate ``tags.py``,
    ``main.py``, and ``subroutines/*.py`` files suitable for simulation,
    testing, or editing.

    Args:
        source: A file path (to main.csv or a directory containing main.csv
            and optional ``subroutines/*.csv`` files), or a
            :class:`LadderBundle` for in-memory round-trip without disk I/O.
        nickname_csv: Optional path to a Click nickname CSV file (Address.csv).
        nicknames: Optional pre-parsed ``{operand: nickname}`` dict.
        analog_inputs: Analog input DF addresses supplied by project channel
            parameters; their generated tags are marked external.
        output_dir: Optional directory to write the project files into.
            If ``None``, files are returned as strings only.
        overwrite: When *False* (default), scaffolding files (pyproject.toml,
            README.md, .vscode/) are skipped if they already exist on disk.
            In an existing ``README.md``, ``AGENTS.md`` or ``CLAUDE.md``,
            pyrung rewrites only the line that holds
            ``<!-- pyrung:guidance -->``.  A file without that marker stays
            as it is, except a ``CLAUDE.md`` that holds only
            ``@AGENTS.md``.  pyrung wrote that file before the marker
            existed, so pyrung adds the marked line to it.  Logic files
            under src/plc/ and ``click-cheatsheet.md`` are always written.
        machine_name: Human-readable machine name for AGENTS.md
            header (e.g. from the .ckp filename).
        validate: When *True* (default), run codegen self-checks (see
            :func:`ladder_to_pyrung`): a check of each address's settings
            (raises :class:`CodegenIdentityError`), a dropped-contact check and
            a generated-logic check (both raise ``ValueError``).  When *False*,
            dropped contacts only warn.
        host_guides: File names of the guides that the tool building the
            project writes itself, such as ``["AGENTS.mytool.md",
            "README.mytool.md"]``.  Each name is a bare file name in
            *output_dir* of the form ``AGENTS.<name>.md`` or
            ``README.<name>.md``.  pyrung links each ``AGENTS`` file from
            ``AGENTS.md``, ``AGENTS.pyrung.md`` and ``CLAUDE.md``, and each
            ``README`` file from ``README.md`` and ``README.pyrung.md``.  With
            an ``AGENTS`` file, ``AGENTS.pyrung.md`` leaves out how to start
            a session and how to get changes into CLICK.  With a ``README``
            file, ``README.pyrung.md`` leaves out its link on how to get
            changes into CLICK.  The tool's guides say that.  pyrung never
            reads, writes or deletes these files, so they need not exist
            yet.  Raises ``ValueError`` for a path, a name of another form,
            a ``pyrung`` name, or a name listed twice.

    Returns:
        A dict mapping relative file paths to their content, e.g.
        ``{"src/plc/main.py": "...", "src/plc/tags.py": "..."}``.
    """
    from pyrung.click.codegen.project_emitter import (
        _SCAFFOLDING_FILES,
        _check_host_guides,
        _generate_project,
        _refresh_seed,
    )

    hosts = _check_host_guides(host_guides)

    analyzed, collection, nick_map, subroutines, structured_map = _prepare_codegen(
        source,
        nickname_csv=nickname_csv,
        nicknames=nicknames,
        analog_inputs=analog_inputs,
        validate=validate,
    )

    if validate:
        _verify_emitted_logic(analyzed, subroutines)
        _verify_codegen_identity(collection, structured_map)

    files = _generate_project(
        analyzed,
        collection,
        nick_map,
        subroutines,
        structured_map=structured_map,
        index=index,
        machine_name=machine_name,
        host_guides=hosts,
    )

    # Include nickname CSV in output for round-trip support
    nickname_records = None
    if nickname_csv is not None:
        nick_path = Path(nickname_csv)
        if nick_path.exists():
            # The returned text has LF lines. The file on disk is what write_csv writes.
            nickname_records = pyclickplc.read_csv(nick_path)
            # pyclickplc refuses to write a TXT initial value that CLICK cannot take.  pyrung's
            # finding says what to do instead, before any file is written.
            _refuse_txt_initial_values(
                nickname_records.values(),
                str(nick_path),
                dict.fromkeys(nickname_records, nick_path.name),
            )
            files["nicknames.csv"] = pyclickplc.format_csv(nickname_records).replace("\r\n", "\n")

    if output_dir is not None:
        out_dir = Path(output_dir)
        for rel_path, content in files.items():
            fpath = out_dir / rel_path
            if not overwrite and rel_path in _SCAFFOLDING_FILES and fpath.exists():
                # The user owns the rest of the file. Only the marked line follows the
                # guides that this build links.
                refreshed = _refresh_seed(rel_path, fpath.read_bytes(), content)
                if refreshed is not None:
                    fpath.write_bytes(refreshed)
                continue
            fpath.parent.mkdir(parents=True, exist_ok=True)
            if rel_path == "nicknames.csv" and nickname_records is not None:
                pyclickplc.write_csv(fpath, nickname_records)
            else:
                fpath.write_text(content, encoding="utf-8")

    return files
