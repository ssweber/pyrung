"""Shared test helpers for the Click ladder export / codegen test audit.

These live next to the test files, not in production code.
"""

from __future__ import annotations

import linecache
import re
import textwrap
from itertools import count
from pathlib import Path
from typing import Any, NamedTuple, Protocol

from pyrung.click import (
    ClickBlocks,
    ModbusAddress,
    ModbusRtuTarget,
    ModbusTcpTarget,
    RegisterType,
    TagMap,
)

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()
from pyrung.click.codegen.constants import _OPERAND_RE
from pyrung.click.codegen.utils import _parse_operand_prefix, _strip_quoted_strings
from pyrung.core import (
    And,
    Block,
    Bool,
    Char,
    Counter,
    Dint,
    Int,
    Or,
    Program,
    Real,
    TagType,
    Timer,
    Word,
    fall,
    immediate,
    randint,
    rise,
    rung,
    to_text,
)
from pyrung.core.program import (
    blockcopy,
    branch,
    break_loop,
    call,
    comment,
    continue_loop,
    copy,
    count_down,
    count_up,
    debounce,
    end_early,
    event_drum,
    fill,
    flasher,
    forloop,
    latch,
    math,
    off_delay,
    on_delay,
    out,
    pack_bits,
    pack_text,
    pack_words,
    reset,
    return_early,
    search,
    shift,
    subroutine,
    time_drum,
    time_event_drum,
    timed,
    toggle,
    unpack_to_bits,
    unpack_to_words,
)

# ---------------------------------------------------------------------------
# Type name → Tag constructor
# ---------------------------------------------------------------------------

_TAG_TYPES: dict[str, type] = {
    "Bool": Bool,
    "Int": Int,
    "Dint": Dint,
    "Word": Word,
    "Real": Real,
    "Char": Char,
}

_TYPE_NAME_TO_TAG_TYPE: dict[str, TagType] = {
    "Bool": TagType.BOOL,
    "Int": TagType.INT,
    "Dint": TagType.DINT,
    "Word": TagType.WORD,
    "Real": TagType.REAL,
    "Char": TagType.CHAR,
}

_RAW_RANGE_RE = re.compile(r"\b([A-Z]+)(\d+)\.\.([A-Z]+)(\d+)\b")
_EXEC_SOURCE_COUNTER = count()


class _AddressableBlock(Protocol):
    def __getitem__(self, key: int) -> Any: ...

    def select(self, start: int, end: int) -> Any: ...


# block_var string → imported Click block object
_CLICK_BLOCKS: dict[str, _AddressableBlock] = {
    "x": x,
    "y": y,
    "c": c,
    "ds": ds,
    "dd": dd,
    "dh": dh,
    "df": df,
    "t": t,
    "td": td,
    "ct": ct,
    "ctd": ctd,
    "sc": sc,
    "sd": sd,
    "txt": txt,
}

# Everything a test snippet might reference — pre-loaded into the exec namespace
# A pool for tests that need more than one timer. The Out coil variants own one or two each.
# It maps to T1..T10 and TD1..TD10 only when a source uses it.
Timers = Timer("Timers", count=10)
# The one timer and counter that snippets reach as Tmr and Ctr.
Tmr = Timer("Timer")
Ctr = Counter("Counter")

_EXEC_NAMESPACE: dict[str, object] = {
    # Core types
    "Program": Program,
    "rung": rung,
    "Bool": Bool,
    "Int": Int,
    "Dint": Dint,
    "Word": Word,
    "Real": Real,
    "Char": Char,
    "Block": Block,
    "TagType": TagType,
    "Timer": Timer,
    "Timers": Timers,
    "Tmr": Tmr,
    "Counter": Counter,
    "Ctr": Ctr,
    # Condition combinators
    "Or": Or,
    "And": And,
    "rise": rise,
    "fall": fall,
    "immediate": immediate,
    # Instructions
    "out": out,
    "latch": latch,
    "reset": reset,
    "copy": copy,
    "math": math,
    "randint": randint,
    "to_text": to_text,
    "on_delay": on_delay,
    "off_delay": off_delay,
    "count_up": count_up,
    "count_down": count_down,
    "branch": branch,
    "forloop": forloop,
    "shift": shift,
    "search": search,
    "fill": fill,
    "blockcopy": blockcopy,
    "pack_bits": pack_bits,
    "pack_words": pack_words,
    "pack_text": pack_text,
    "unpack_to_bits": unpack_to_bits,
    "unpack_to_words": unpack_to_words,
    "event_drum": event_drum,
    "time_drum": time_drum,
    "time_event_drum": time_event_drum,
    "toggle": toggle,
    "debounce": debounce,
    "flasher": flasher,
    "timed": timed,
    "call": call,
    "subroutine": subroutine,
    "return_early": return_early,
    "end_early": end_early,
    "break_loop": break_loop,
    "continue_loop": continue_loop,
    "comment": comment,
    # Click-specific
    "send": __import__("pyrung.click", fromlist=["send"]).send,
    "receive": __import__("pyrung.click", fromlist=["receive"]).receive,
    "nop": __import__("pyrung.click", fromlist=["nop"]).nop,
    "ModbusTcpTarget": ModbusTcpTarget,
    "ModbusRtuTarget": ModbusRtuTarget,
    "ModbusAddress": ModbusAddress,
    "RegisterType": RegisterType,
    # Click blocks (for indirect refs like ds[Pointer])
    **_CLICK_BLOCKS,
}


class _RangeSpec(NamedTuple):
    name: str
    prefix: str
    type_name: str
    block_var: str
    start: int
    end: int


# ---------------------------------------------------------------------------
# 1. build_program
# ---------------------------------------------------------------------------


def _ensure_program_wrapper(source: str) -> str:
    """Wrap a bare test body in ``with Program() as p:`` if needed."""
    cleaned = textwrap.dedent(source).strip()
    if "with Program" in cleaned:
        return cleaned

    lines = cleaned.splitlines()
    prelude: list[str] = []
    body_start = 0
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("import ") or stripped.startswith("from "):
            prelude.append(line)
            body_start = i + 1
            continue
        break

    body = "\n".join(lines[body_start:])
    wrapped = "with Program() as p:\n" + textwrap.indent(body or "pass", "    ")
    if not prelude:
        return wrapped
    return "\n".join([*prelude, wrapped])


def _range_var_name(prefix: str, start: int, end: int) -> str:
    return f"_{prefix}_{start}_{end}"


def _replace_ranges_in_chunk(chunk: str, specs: dict[str, _RangeSpec]) -> str:
    def repl(match: re.Match[str]) -> str:
        prefix, start_str, end_prefix, end_str = match.groups()
        if prefix != end_prefix:
            raise ValueError(f"Raw range must stay within one operand family: {match.group()}")

        start = int(start_str)
        end = int(end_str)
        if start > end:
            raise ValueError(f"Raw range start must be <= end: {match.group()}")

        parsed = _parse_operand_prefix(f"{prefix}{start}")
        if parsed is None:
            raise ValueError(f"Unsupported raw range prefix: {match.group()}")

        _, type_name, block_var, _ = parsed
        name = _range_var_name(prefix, start, end)
        specs.setdefault(name, _RangeSpec(name, prefix, type_name, block_var, start, end))
        return f"{name}.select({start}, {end})"

    return _RAW_RANGE_RE.sub(repl, chunk)


def _rewrite_raw_ranges(source: str) -> tuple[str, dict[str, _RangeSpec]]:
    """Rewrite raw Click ranges like ``DS1..DS3`` to synthetic Block selects.

    Rewrites only outside quoted strings so literals like ``"DS1"`` stay untouched.
    Returns the rewritten source plus the synthetic block declarations/mappings needed.
    """

    specs: dict[str, _RangeSpec] = {}
    parts: list[str] = []
    start = 0
    i = 0

    while i < len(source):
        triple = None
        if source.startswith("'''", i):
            triple = "'''"
        elif source.startswith('"""', i):
            triple = '"""'

        if triple is not None:
            parts.append(_replace_ranges_in_chunk(source[start:i], specs))
            end = source.find(triple, i + 3)
            if end == -1:
                parts.append(source[i:])
                return "".join(parts), specs
            end += 3
            parts.append(source[i:end])
            i = end
            start = i
            continue

        if source[i] in {"'", '"'}:
            quote = source[i]
            parts.append(_replace_ranges_in_chunk(source[start:i], specs))
            end = i + 1
            while end < len(source):
                if source[end] == "\\":
                    end += 2
                    continue
                if source[end] == quote:
                    end += 1
                    break
                end += 1
            parts.append(source[i:end])
            i = end
            start = i
            continue

        i += 1

    parts.append(_replace_ranges_in_chunk(source[start:], specs))
    return "".join(parts), specs


def build_program(source: str) -> tuple[Program, TagMap]:
    """Build a Program + TagMap from a pyrung snippet using raw Click addresses.

    Scans *source* for Click address patterns (C1, DS1, T1, …), auto-declares
    each as the type its prefix implies, rewrites raw ranges like ``DS1..DS3``
    to synthetic ``Block.select(...)`` expressions, creates a TagMap mapping each
    tag/block to its native Click address, execs the source, and returns
    ``(logic, mapping)``. Bare rung bodies are auto-wrapped in ``with Program() as p:``.
    """
    cleaned = _ensure_program_wrapper(source)
    cleaned, range_specs = _rewrite_raw_ranges(cleaned)

    # Find all address tokens (avoiding string literals)
    stripped = _strip_quoted_strings(cleaned)
    stripped = _RAW_RANGE_RE.sub("", stripped)
    seen: dict[str, tuple[str, str, int]] = {}  # operand → (type_name, block_var, index)
    for match in _OPERAND_RE.finditer(stripped):
        operand = match.group()
        if operand in seen:
            continue
        parsed = _parse_operand_prefix(operand)
        if parsed is not None:
            _, type_name, block_var, index = parsed
            seen[operand] = (type_name, block_var, index)

    # Build tag declarations
    decl_lines = []
    for operand, (type_name, _, _) in sorted(seen.items()):
        decl_lines.append(f'{operand} = {type_name}("{operand}")')
    for spec in sorted(range_specs.values(), key=lambda spec: (spec.prefix, spec.start, spec.end)):
        tag_type = _TYPE_NAME_TO_TAG_TYPE[spec.type_name].name
        decl_lines.append(
            f'{spec.name} = Block("{spec.prefix}{spec.start}_to_{spec.prefix}{spec.end}", '
            f"TagType.{tag_type}, {spec.start}, {spec.end})"
        )

    # Exec in a fresh namespace with all imports pre-loaded
    ns = dict(_EXEC_NAMESPACE)
    exec("\n".join(decl_lines), ns)  # noqa: S102
    exec_with_source(cleaned, ns, filename="tests_click_build_program.py")

    # Extract the program
    logic = ns.get("p") or ns.get("logic")
    if not isinstance(logic, Program):
        raise ValueError(
            "Source must either contain `with Program() as p:` / `as logic:` "
            "or provide a bare body that can be auto-wrapped."
        )

    # Build the TagMap — skip flat T/TD/CT/CTD operands (handled by block mapping below)
    _TC_BLOCK_VARS = {"t", "td", "ct", "ctd"}
    mapping_entries: list[Any] = []
    for operand, (_, block_var, index) in seen.items():
        if block_var in _TC_BLOCK_VARS:
            continue
        tag_obj = ns[operand]
        block_obj = _CLICK_BLOCKS[block_var]
        mapping_entries.append(tag_obj.map_to(block_obj[index]))
    for spec in range_specs.values():
        block_obj = _CLICK_BLOCKS[spec.block_var]
        mapping_entries.append(ns[spec.name].map_to(block_obj.select(spec.start, spec.end)))

    # Map built-in Timer/Counter blocks to Click hardware banks.
    if "Timers[" in source:
        mapping_entries.append(Timers._blocks["Done"].map_to(t.select(1, 10)))
        mapping_entries.append(Timers._blocks["Acc"].map_to(td.select(1, 10)))
    else:
        mapping_entries.append(Tmr._blocks["Done"].map_to(t.select(1, 1)))
        mapping_entries.append(Tmr._blocks["Acc"].map_to(td.select(1, 1)))
    mapping_entries.append(Ctr._blocks["Done"].map_to(ct.select(1, 1)))
    mapping_entries.append(Ctr._blocks["Acc"].map_to(ctd.select(1, 1)))

    return logic, TagMap(mapping_entries, include_system=False)


def exec_with_source(
    source: str,
    ns: dict[str, object] | None = None,
    *,
    filename: str | None = None,
) -> dict[str, object]:
    """Exec source with linecache primed so strict DSL checks can inspect it."""
    namespace = {} if ns is None else ns
    exec_filename = filename or f"<tests-click-source-{next(_EXEC_SOURCE_COUNTER)}>"
    linecache.cache[exec_filename] = (
        len(source),
        None,
        source.splitlines(keepends=True),
        exec_filename,
    )
    try:
        exec(compile(source, exec_filename, "exec"), namespace)  # noqa: S102
    finally:
        linecache.cache.pop(exec_filename, None)
    return namespace


def rows_logic(rows, *, subroutine: bool = False) -> list[tuple]:
    """Return per-output (AF, full condition, pins) entries of ladder rows, NOPs included.

    This compares logic, not shape. Continued rows and branches that read the same
    contacts give the same entries.
    """
    from pyrung.click._topology import Series, make_compound
    from pyrung.click.codegen.analyzer import _analyze_rungs
    from pyrung.click.codegen.parser import _parse_rows
    from pyrung.click.codegen.shaping import _tree_key

    outputs = []
    for analyzed in _analyze_rungs(_parse_rows(rows), subroutine=subroutine):
        for instr in analyzed.instructions:
            parts = [p for p in (analyzed.condition_tree, instr.branch_tree) if p is not None]
            tree = make_compound(parts, Series) if parts else None
            outputs.append(
                (
                    instr.af_token,
                    _tree_key(tree, cells=False),
                    tuple(
                        (p.name, p.arg, _tree_key(p.condition_tree, cells=False))
                        for p in instr.pins
                    ),
                )
            )
    return outputs


def bundle_logic(bundle) -> dict[str, list[tuple]]:
    """Return :func:`rows_logic` for the main scope and every subroutine."""
    scopes = {"main": rows_logic(bundle.main_rows)}
    for name, rows in bundle.subroutine_rows:
        scopes[name] = rows_logic(rows, subroutine=True)
    return scopes


def round_trip_logic(program: Program, tag_map: TagMap) -> tuple[str, dict, dict]:
    """Export, import, exec and re-export; return (code, logic before, logic after)."""
    from pyrung.click import ladder_to_pyrung, pyrung_to_ladder

    original = pyrung_to_ladder(program, tag_map)
    code = ladder_to_pyrung(original)
    ns: dict[str, object] = {}
    exec_with_source(code, ns)
    reproduced = pyrung_to_ladder(ns["logic"], ns["mapping"])
    return code, bundle_logic(original), bundle_logic(reproduced)


def _join_scope(rows, rungs) -> tuple[tuple[str, ...], ...]:
    rows = [tuple(row) for row in rows]
    starts = [index for index, row in enumerate(rows) if row and row[0].startswith("R")]
    # The closing end() or return() rung is the exporter's, not the program's.
    if len(starts) == len(rungs) + 1:
        starts = starts[:-1]
    if len(starts) != len(rungs):
        raise AssertionError(f"{len(starts)} CLICK rungs for {len(rungs)} program rungs")
    for start, program_rung in zip(starts, rungs, strict=True):
        if program_rung._use_prior_snapshot:
            rows[start] = ("", *rows[start][1:])
    return tuple(rows)


def join_continued(bundle, program: Program):
    """Return *bundle* with each continued rung drawn as one more wire of the CLICK rung above it.

    A CLICK program saved before a syntax check can hold such a rung. The importer reads its
    wires back as ``.continued()`` rungs. Each program rung must export as one CLICK rung.
    """
    import dataclasses

    subroutines = tuple(
        (name, _join_scope(rows, program.subroutines[name]))
        for name, rows in bundle.subroutine_rows
    )
    return dataclasses.replace(
        bundle,
        main_rows=_join_scope(bundle.main_rows, program.rungs),
        subroutine_rows=subroutines,
    )


def rung_drawing(rungs, *, as_exported: bool = False) -> list[tuple]:
    """Return each rung as written, as a tuple of (continued, contact count, items).

    With *as_exported*, the rungs are listed as the export draws them.  Each continued rung is a
    rung of its own, and so is each item of a rung or branch that has no contact, at any depth
    (``layout._click_rungs``).
    """

    def items(rung) -> tuple:
        return tuple(
            ("branch", len(item._conditions) - item._branch_condition_start, items(item))
            if isinstance(item, type(rung))
            else type(item).__name__
            for item in rung._execution_items
        )

    def split(contacts: int, parts: tuple) -> list[tuple]:
        if contacts or len(parts) < 2:
            return [(False, contacts, parts)]
        pieces = []
        for part in parts:
            if isinstance(part, tuple):
                pieces.extend(split(part[1], part[2]))
            else:
                pieces.append((False, 0, (part,)))
        return pieces

    drawing = []
    for program_rung in rungs:
        if as_exported:
            drawing.extend(split(len(program_rung._conditions), items(program_rung)))
        else:
            drawing.append(
                (
                    program_rung._use_prior_snapshot,
                    len(program_rung._conditions),
                    items(program_rung),
                )
            )
    return drawing


# ---------------------------------------------------------------------------
# 2. normalize_csv
# ---------------------------------------------------------------------------


def normalize_csv(rows: tuple[tuple[str, ...], ...]) -> list[tuple[str, ...]]:
    """Strip header, end() rung, and trailing empty cells from exported CSV rows.

    Accepts ``bundle.main_rows`` and returns a trimmed list suitable for
    direct equality comparison in tests.
    """
    result = []
    for row in rows:
        # Skip header row
        if row and row[0] == "marker":
            continue
        # Skip end() rung
        if row and row[-1] == "end()":
            continue
        # Strip trailing empty cells
        cells = list(row)
        while cells and cells[-1] == "":
            cells.pop()
        result.append(tuple(cells))
    return result


# ---------------------------------------------------------------------------
# 3. normalize_pyrung
# ---------------------------------------------------------------------------


def normalize_pyrung(code: str) -> str:
    """Normalize pyrung source for comparison.

    Strips trailing whitespace per line and leading/trailing blank lines.
    Indentation differences remain visible.
    """
    lines = [line.rstrip() for line in code.splitlines()]
    # Strip leading blank lines
    while lines and not lines[0]:
        lines.pop(0)
    # Strip trailing blank lines
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 4. strip_pyrung_boilerplate
# ---------------------------------------------------------------------------


def strip_pyrung_boilerplate(code: str) -> str:
    """Extract the rung body from generated pyrung code.

    Strips everything outside the ``with Program`` block (imports, docstrings,
    tag declarations, TagMap), then strips the ``with Program`` line itself and
    dedents one level.  Also removes any leading ``comment()`` calls (which
    appear when the CSV has rung comments).

    Returns only the rung-level statements (``with rung(...)``, etc.),
    normalized.

    Raises ``ValueError`` if no ``with Program`` block is found.
    """
    lines = code.splitlines()

    # Find the "with Program" line
    prog_start = None
    for i, line in enumerate(lines):
        if line.lstrip().startswith("with Program"):
            prog_start = i
            break

    if prog_start is None:
        raise ValueError(f"Expected 'with Program' in generated code, got:\n{code[:200]}")

    # Collect the body inside the with-block (indented deeper than `with Program`).
    base_indent = len(lines[prog_start]) - len(lines[prog_start].lstrip())
    body_lines: list[str] = []
    for line in lines[prog_start + 1 :]:
        stripped = line.strip()
        if not stripped:
            body_lines.append("")
            continue
        indent = len(line) - len(line.lstrip())
        if indent <= base_indent:
            break
        # Dedent one level (remove one indentation step)
        body_lines.append(line[base_indent + 4 :])

    # Strip leading comment() calls generated from CSV rung comments.
    result_lines: list[str] = []
    in_comment = False
    for line in body_lines:
        stripped = line.strip()
        if in_comment:
            if stripped.endswith('""")') or stripped.endswith("''')"):
                in_comment = False
            continue
        if stripped.startswith("comment("):
            if stripped.endswith(")"):
                # Single-line comment() — skip
                continue
            # Multi-line comment("""...""") — skip until closing
            in_comment = True
            continue
        result_lines.append(line)

    return normalize_pyrung("\n".join(result_lines))


def pyrung_import_names(code: str) -> set[str]:
    """Return the names that *code* imports with ``from pyrung import ...``."""
    names: set[str] = set()
    for line in code.splitlines():
        if line.startswith("from pyrung import "):
            names.update(name.strip() for name in line.split(" import ", 1)[1].split(","))
    return names


# ---------------------------------------------------------------------------
# 5. load_fixtures
# ---------------------------------------------------------------------------


class Fixture(NamedTuple):
    """A CSV-with-comment test fixture."""

    name: str  # file stem, used as pytest test ID
    csv_path: Path  # path to the CSV file
    expected: str  # expected pyrung source from the rung comment


def load_fixtures(directory: Path | str) -> list[Fixture]:
    """Load CSV-with-comment fixtures from a directory.

    Each CSV file should have the expected pyrung source written into the
    first rung's comment.  Returns a sorted list of ``Fixture`` tuples
    suitable for ``@pytest.mark.parametrize``.
    """
    from pyrung.click.codegen.parser import _parse_csv

    directory = Path(directory)
    if not directory.is_dir():
        return []

    fixtures = []
    for csv_path in sorted(directory.glob("*.csv")):
        raw_rungs = _parse_csv(csv_path)
        if not raw_rungs:
            continue
        comment_text = raw_rungs[0].rung.comment or ""
        if not comment_text.strip():
            continue
        fixtures.append(
            Fixture(
                name=csv_path.stem,
                csv_path=csv_path,
                expected=comment_text,
            )
        )

    return fixtures


def refused(text: str) -> str:
    """Return the comment that the import puts on an as_drawn() rung, for laddercodec's *text*."""
    return f"CLICK refuses this rung: {text}. Redraw it in CLICK."


def as_drawn_comments(source: Any, **kwargs: Any) -> list[str]:
    """Import *source*, run its code and return the comment of each as_drawn() rung.

    The comments come in the order of ``as_drawn_rungs()``, main first.
    """
    from pyrung.click import ladder_to_pyrung
    from pyrung.click.as_drawn import as_drawn_rungs

    code = ladder_to_pyrung(source, **kwargs)
    namespace: dict[str, Any] = {}
    exec(compile(code, "<generated>", "exec"), namespace)
    logic = namespace["logic"]
    scopes = {None: logic.rungs, **logic.subroutines}
    return [scopes[scope][index].comment for scope, index, _ in as_drawn_rungs(logic)]
