from __future__ import annotations

import ast
import importlib
import importlib.machinery
import importlib.util
import linecache
import os
import sys
import tempfile
import types
import uuid
import warnings
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyclickplc
from pyclickplc.addresses import AddressRecord

from pyrung.click.codegen.analyzer import _analyze_rungs
from pyrung.click.codegen.collector import _collect_operands
from pyrung.click.codegen.emitter import _generate_code
from pyrung.click.codegen.parser import (
    _find_call_names,
    _parse_csv,
    _parse_rows,
    _parse_subroutines,
)
from pyrung.click.codegen.shaping import emitted_logic_mismatch
from pyrung.click.tag_map._merge import _blank_row, _same_value
from pyrung.click.validation.initial_values import _refuse_txt_initial_values

if TYPE_CHECKING:
    from pyrung.click.codegen.models import _AnalyzedRung, _OperandCollection, _SubroutineInfo
    from pyrung.click.ladder.types import LadderBundle
    from pyrung.click.tag_map import TagMap

#: The project file that holds the generated project's own export, written at import.
_FIRST_EXPORT_FILE = "nicknames.pyrung.csv"


class CodegenIdentityError(Exception):
    """Generated code would not rebuild the settings in the nickname CSV.

    The ``validate=True`` check raises this error when the export of the generated code gives
    an address a different Retentive setting or initial value than its CSV row has.
    """


def _export_rows(mapping: TagMap, blocks: Iterable[Any]) -> dict[int, AddressRecord]:
    """Return the rows that ``mapping.to_nickname_file(path, blocks=blocks)`` writes."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / _FIRST_EXPORT_FILE
        mapping.to_nickname_file(path, blocks=blocks)
        return pyclickplc.read_csv(path)


def _is_program_block(statement: ast.stmt) -> bool:
    """Return True for a ``with Program(...)`` statement."""
    return isinstance(statement, ast.With) and any(
        isinstance(item.context_expr, ast.Call)
        and isinstance(item.context_expr.func, ast.Name)
        and item.context_expr.func.id == "Program"
        for item in statement.items
    )


def _export_of_code(code: str) -> dict[int, AddressRecord]:
    """Run the generated code up to its ``with Program`` block and return the rows of its export.

    The rows depend only on the tags and the tag map. A program that does not build still
    exports its rows. One example is a subroutine that calls a subroutine missing from the
    project.
    """
    from pyrung.click import ClickBlockSet

    module = ast.parse(code)
    end = next(
        (i for i, statement in enumerate(module.body) if _is_program_block(statement)),
        len(module.body),
    )
    module.body = module.body[:end]
    # The DSL reads the source of some calls, so linecache must hold the code.
    filename = f"<pyrung generated code {uuid.uuid4().hex}>"
    linecache.cache[filename] = (len(code), None, code.splitlines(keepends=True), filename)
    namespace: dict[str, Any] = {"__name__": "_pyrung_generated"}
    try:
        exec(compile(module, filename, "exec"), namespace)  # noqa: S102
    finally:
        linecache.cache.pop(filename, None)
    blocks = ClickBlockSet(*(namespace[name] for name in ClickBlockSet._fields))
    return _export_rows(namespace["mapping"], blocks)


class _SourceOnlyLoader(importlib.machinery.SourceFileLoader):
    """Compile a module from its source file every time, and write no bytecode.

    A ``.pyc`` checks only the source's size and its modification time in whole seconds.
    An edit to ``tags.py`` that keeps its size within that second would export the old tags.
    """

    def get_code(self, fullname: str) -> Any:
        path = self.get_filename(fullname)
        return self.source_to_code(self.get_data(path), path)


def _load_package_module(package: str, package_dir: Path, name: str) -> Any:
    """Run ``<package_dir>/<name>.py`` as the module ``<package>.<name>`` and return it."""
    fullname = f"{package}.{name}"
    path = str(package_dir / f"{name}.py")
    loader = _SourceOnlyLoader(fullname, path)
    spec = importlib.util.spec_from_file_location(fullname, path, loader=loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[fullname] = module
    loader.exec_module(module)
    return module


def _export_of_package(package_dir: Path) -> dict[int, AddressRecord]:
    """Import the tags of a generated package and return the rows of its export.

    Return the rows that the generated ``project_to_csv.py`` writes with no base. The rows
    come from ``tags.py`` and ``system_tags.py`` alone, so the logic files are not imported.
    The rows depend only on the tags and the tag map. A program that does not build still
    exports its rows. One example is a subroutine that calls a subroutine missing from the
    project.

    The package gets a name of its own, so a ``plc`` package that the process has imported
    stays as it is. Its ``__init__.py`` does not run, because a user may import ``main.py``
    there. ``sys.path`` stays as it is.
    """
    if not (package_dir / "tags.py").is_file():
        raise ValueError(
            f"{package_dir} holds no tags.py. Pass the folder of the generated package "
            "that holds tags.py, such as src/plc."
        )
    package_dir = package_dir.resolve()
    package = f"_pyrung_generated_{uuid.uuid4().hex}"
    parent = types.ModuleType(package)
    parent.__path__ = [str(package_dir)]
    parent.__package__ = package
    cached = set(linecache.cache)
    sys.modules[package] = parent
    try:
        tags = _load_package_module(package, package_dir, "tags")
        # main.py imports system_tags.py, which sets the SC and SD rows.
        if (package_dir / "system_tags.py").is_file():
            _load_package_module(package, package_dir, "system_tags")
        missing = [name for name in ("mapping", "blocks") if not hasattr(tags, name)]
        if missing:
            raise ValueError(
                f"{package_dir / 'tags.py'} defines no {' or '.join(missing)}. "
                "The export reads both from tags.py."
            )
        return _export_rows(tags.mapping, tags.blocks)
    finally:
        for name in [n for n in sys.modules if n == package or n.startswith(f"{package}.")]:
            del sys.modules[name]
        # The DSL reads the source of some calls, which puts each file in linecache.
        folder = f"{package_dir}{os.sep}"
        for name in [n for n in linecache.cache if n not in cached and n.startswith(folder)]:
            del linecache.cache[name]


def _export_of_project(files: Mapping[str, str]) -> dict[int, AddressRecord]:
    """Write the generated package to a temporary folder and return the rows of its export.

    *files* is what ``ladder_to_pyrung_project`` returns.
    """
    from pyrung.click.codegen.project_emitter import _PLC_PACKAGE_DIR

    prefix = f"{_PLC_PACKAGE_DIR}/"
    with tempfile.TemporaryDirectory() as folder:
        package_dir = Path(folder, "plc")
        for rel_path, content in files.items():
            if rel_path.startswith(prefix):
                target = package_dir / rel_path.removeprefix(prefix)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
        return _export_of_package(package_dir)


def export_project_nicknames(package_dir: str | Path, path: str | Path) -> int:
    """Write the nickname CSV of a generated package to *path* and return its row count.

    *package_dir* is the folder that holds ``tags.py``, such as ``src/plc``.
    ``ladder_to_pyrung_project()`` writes ``nicknames.pyrung.csv`` with the same code, so the
    two files match byte for byte when the tags have not changed. The function runs
    ``tags.py`` and ``system_tags.py`` only. A package whose program does not build still
    exports.

    Only ``tags.py`` and ``system_tags.py`` are compiled from source on each call, so an
    edit to them always shows. A module that ``tags.py`` imports loads the usual way.

    Raises:
        ValueError: If *package_dir* holds no ``tags.py``, or ``tags.py`` defines no
            ``mapping`` or no ``blocks``.
    """
    return _write_export(path, _export_of_package(Path(package_dir)))


def _write_export(path: str | Path, rows: Mapping[int, AddressRecord]) -> int:
    """Write *rows* as a CLICK nickname CSV and return the row count."""
    return pyclickplc.write_csv(path, rows)


def _verify_codegen_identity(
    imported: Mapping[int, AddressRecord],
    exported: Mapping[int, AddressRecord],
) -> None:
    """Raise when the generated code's export changes a row's Retentive setting or value.

    *imported* holds the rows of the nickname CSV. *exported* holds the rows that the
    generated code exports with no base. A row that one side does not hold counts as a row
    with nothing set. A CLICK never loads the initial value of a retentive address, so the
    generated code starts that address at zero. The export with a base writes the stored
    value back from the imported file.

    CLICK sets the Retentive cell of SC, SD, XD and YD, so the check ignores that cell on
    both sides there and always compares the value, as the import keeps it.
    """
    mismatches: list[str] = []
    for key in sorted(imported.keys() | exported.keys()):
        blank = _blank_row(imported.get(key) or exported[key])
        want, got = imported.get(key, blank), exported.get(key, blank)
        name = want.nickname or got.nickname
        row = f"{want.display_address}{f' ({name})' if name else ''}"
        # CLICK fixes the Retentive setting of some addresses, and the import ignores that
        # cell. For those rows only the initial value counts.
        if want.can_edit_retentive and want.retentive != got.retentive:
            mismatches.append(
                f"{row} Retentive: the nickname CSV needs {_yes_no(want.retentive)}, "
                f"but the generated code exports {_yes_no(got.retentive)}."
            )
        value = "" if want.can_edit_retentive and want.retentive else want.initial_value
        if not _same_value(want.memory_type, value, got.initial_value):
            mismatches.append(
                f"{row} Initial Value: the nickname CSV needs {_cell(value)}, "
                f"but the generated code exports {_cell(got.initial_value)}."
            )

    if mismatches:
        raise CodegenIdentityError(
            "The generated code would not rebuild these settings of the nickname CSV. This is "
            "a bug in pyrung. Please report it with your nickname CSV.\n  "
            + "\n  ".join(mismatches)
        )


def _yes_no(flag: bool) -> str:
    return "Yes" if flag else "No"


def _cell(value: str) -> str:
    return repr(value) if value else "no value"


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
            check runs the tag part of the generated code and exports its nickname rows.  It confirms
            that each address has the Retentive setting and initial value of its row
            in the nickname CSV (it raises :class:`CodegenIdentityError`).  A rung-analysis check confirms that no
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

    code = _generate_code(
        analyzed, collection, nick_map, subroutines=subroutines, structured_map=structured_map
    )

    if validate and nickname_csv is not None:
        _verify_codegen_identity(pyclickplc.read_csv(nickname_csv), _export_of_code(code))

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
            The project gets a copy of it as ``nicknames.csv``.  pyrung also runs
            the generated ``tags.py`` and ``system_tags.py`` once and saves their
            export as ``nicknames.pyrung.csv``.  The generated ``project_to_csv.py`` reads
            both files, so its export writes ``nicknames.csv`` back with only
            your edits changed.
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
            dropped contacts only warn.  If ``tags.py`` or ``system_tags.py`` raises
            when pyrung runs it to write ``nicknames.pyrung.csv``, the error goes up when
            *validate* is True.  When *False*, pyrung warns and writes the other
            files.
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
    first_export = None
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
            # project_to_csv.py compares the user's code with this export of the code as
            # generated, so that the export writes nicknames.csv back with only their edits.
            # Saving it now means that a later pyrung cannot change it.
            try:
                first_export = _export_of_project(files)
            except Exception as exc:
                if validate:
                    raise
                # Without validation, the user still gets the code, to find the fault in it.
                warnings.warn(
                    f"pyrung wrote no {_FIRST_EXPORT_FILE}, because the generated code "
                    f"raised {type(exc).__name__}: {exc}. This is a bug in pyrung. Please "
                    "report it with your nickname CSV. Without that file, project_to_csv.py "
                    "stops before it writes anything. To export from your code alone, "
                    "rename or delete nicknames.csv.",
                    stacklevel=2,
                )
            else:
                if validate:
                    _verify_codegen_identity(nickname_records, first_export)
                files[_FIRST_EXPORT_FILE] = pyclickplc.format_csv(first_export).replace(
                    "\r\n", "\n"
                )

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
            elif rel_path == _FIRST_EXPORT_FILE and first_export is not None:
                _write_export(fpath, first_export)
            else:
                fpath.write_text(content, encoding="utf-8")

    return files
