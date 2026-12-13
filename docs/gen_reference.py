"""Generate curated API reference pages for the pyrung documentation build."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path

PUBLIC_MODULES = (
    "pyrung",
    "pyrung.click",
    "pyrung.circuitpy",
    "pyrung.validation",
    "pyrung.live",
)
DOCS_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class ReferencePage:
    slug: str
    title: str
    tier: str
    summary: str
    symbols: tuple[str, ...]


CLICK_BLOCK_SYMBOLS: tuple[str, ...] = (
    "pyrung.click.Bit",
    "pyrung.click.Int2",
    "pyrung.click.Float",
    "pyrung.click.Hex",
    "pyrung.click.Txt",
    "pyrung.click.ClickBlocks",
    "pyrung.click.ClickBlockSet",
)

CLICK_HELPER_SYMBOLS: tuple[str, ...] = (
    "pyrung.click.TagMap",
    "pyrung.click.SystemNicknameRepair",
    "pyrung.click.SystemNicknameRepairRequired",
    "pyrung.click.TagMeta",
    "pyrung.click.format_tag_meta",
    "pyrung.click.parse_tag_meta",
    "pyrung.click.OldCommentFormError",
    "pyrung.click.SkippedAddressesWarning",
    "pyrung.click.MIGRATIONS",
    "pyrung.click.QUIET_FLAGS",
    "pyrung.click.comment_needs_upgrade",
    "pyrung.click.old_form_tokens",
    "pyrung.click.upgrade_comment",
    "pyrung.click.LadderBundle",
    "pyrung.click.LadderExportError",
    "pyrung.click.CodegenIdentityError",
    "pyrung.click.ClickDataProvider",
    "pyrung.click.ModbusAddress",
    "pyrung.click.ModbusReceiveInstruction",
    "pyrung.click.ModbusRtuTarget",
    "pyrung.click.ModbusSendInstruction",
    "pyrung.click.ModbusTcpTarget",
    "pyrung.click.RegisterType",
    "pyrung.click.WordOrder",
    "pyrung.click.ladder_to_pyrung",
    "pyrung.click.ladder_to_pyrung_project",
    "pyrung.click.export_project_nicknames",
    "pyrung.click.parse_click_formula",
    "pyrung.click.Formula",
    "pyrung.click.pyrung_to_ladder",
    "pyrung.click.send",
    "pyrung.click.receive",
    "pyrung.click.NopInstruction",
    "pyrung.click.nop",
    "pyrung.click.RawInstruction",
    "pyrung.click.raw",
    "pyrung.click.UndecodedInstruction",
    "pyrung.click.undecoded",
    "pyrung.click.undecoded_rungs",
    "pyrung.click.undecoded_notice",
    "pyrung.click.AsDrawnInstruction",
    "pyrung.click.as_drawn",
    "pyrung.click.as_drawn_rungs",
    "pyrung.click.ClickValidationReport",
    "pyrung.click.ClickFinding",
    "pyrung.click.ValidationMode",
)


PAGES: tuple[ReferencePage, ...] = (
    ReferencePage(
        slug="runtime",
        title="Runtime API",
        tier="Stable Core",
        summary="Runner lifecycle, system points, timebase helpers, and feedback harness support.",
        symbols=(
            "pyrung.PLC",
            "pyrung.SystemState",
            "pyrung.AvoidCheckError",
            "pyrung.UnrecordedScansError",
            "pyrung.DataView",
            "pyrung.Physical",
            "pyrung.PHYSICAL_KEYS",
            "pyrung.PHYSICAL_KINDS",
            "pyrung.FeedbackType",
            "pyrung.PhysicalKey",
            "pyrung.PhysicalKind",
            "pyrung.kind_of_keys",
            "pyrung.physical_kind",
            "pyrung.Harness",
            "pyrung.Coupling",
            "pyrung.system",
        ),
    ),
    ReferencePage(
        slug="data-model",
        title="Data Model API",
        tier="Stable Core",
        summary="Structured tags, IEC data types, and memory block primitives.",
        symbols=(
            "pyrung.Field",
            "pyrung.auto",
            "pyrung.UDT",
            "pyrung.NamedArray",
            "pyrung.Timer",
            "pyrung.Counter",
            "pyrung.TagType",
            "pyrung.Bool",
            "pyrung.Int",
            "pyrung.Dint",
            "pyrung.Real",
            "pyrung.Char",
            "pyrung.Word",
            "pyrung.Block",
            "pyrung.InputBlock",
            "pyrung.OutputBlock",
            "pyrung.BoolBlock",
            "pyrung.IntBlock",
            "pyrung.DintBlock",
            "pyrung.RealBlock",
            "pyrung.WordBlock",
            "pyrung.CharBlock",
            "pyrung.RangeComparison",
            "pyrung.RangeSlotView",
            "pyrung.SlotView",
        ),
    ),
    ReferencePage(
        slug="program-structure",
        title="Program Structure API",
        tier="Stable Core",
        summary="Program/rung builders and control-flow composition primitives.",
        symbols=(
            "pyrung.Program",
            "pyrung.rung",
            "pyrung.program",
            "pyrung.PyrungNameError",
            "pyrung.PyrungNameWarning",
            "pyrung.branch",
            "pyrung.comment",
            "pyrung.forloop",
            "pyrung.break_loop",
            "pyrung.continue_loop",
            "pyrung.subroutine",
        ),
    ),
    ReferencePage(
        slug="instruction-set",
        title="Instruction Set API",
        tier="Stable Core",
        summary="Instruction blocks, conditions, and copy/casting modifiers.",
        symbols=(
            "pyrung.out",
            "pyrung.latch",
            "pyrung.reset",
            "pyrung.copy",
            "pyrung.run_function",
            "pyrung.run_enabled_function",
            "pyrung.blockcopy",
            "pyrung.fill",
            "pyrung.pack_bits",
            "pyrung.pack_text",
            "pyrung.pack_words",
            "pyrung.unpack_to_bits",
            "pyrung.unpack_to_words",
            "pyrung.math",
            "pyrung.calc",
            "pyrung.call",
            "pyrung.return_early",
            "pyrung.end_early",
            "pyrung.count_up",
            "pyrung.count_down",
            "pyrung.event_drum",
            "pyrung.search",
            "pyrung.shift",
            "pyrung.on_delay",
            "pyrung.off_delay",
            "pyrung.time_drum",
            "pyrung.time_event_drum",
            "pyrung.toggle",
            "pyrung.debounce",
            "pyrung.flasher",
            "pyrung.timed",
            "pyrung.send",
            "pyrung.receive",
            "pyrung.ModbusAddress",
            "pyrung.ModbusRtuTarget",
            "pyrung.ModbusTcpTarget",
            "pyrung.RegisterType",
            "pyrung.WordOrder",
            "pyrung.rise",
            "pyrung.fall",
            "pyrung.And",
            "pyrung.Or",
            "pyrung.immediate",
            "pyrung.to_value",
            "pyrung.to_ascii",
            "pyrung.to_text",
            "pyrung.to_binary",
            "pyrung.LiteralExpr",
            "pyrung.PI",
            "pyrung.sqrt",
            "pyrung.sin",
            "pyrung.cos",
            "pyrung.tan",
            "pyrung.asin",
            "pyrung.acos",
            "pyrung.atan",
            "pyrung.radians",
            "pyrung.degrees",
            "pyrung.log",
            "pyrung.log10",
            "pyrung.lsh",
            "pyrung.rsh",
            "pyrung.lro",
            "pyrung.rro",
            "pyrung.randint",
        ),
    ),
    ReferencePage(
        slug="validation",
        title="Validation API",
        tier="Stable Core",
        summary="Reports from Program.check(), rule metadata, and the project check settings.",
        symbols=(
            "pyrung.validation.ValidationReport",
            "pyrung.validation.Finding",
            "pyrung.validation.FindingDisplay",
            "pyrung.validation.RuleSpec",
            "pyrung.validation.ordered_rules",
            "pyrung.validation.default_on_rules",
            "pyrung.validation.CheckConfig",
            "pyrung.validation.load_check_config",
            "pyrung.validation.save_check_config",
            "pyrung.validation.find_check_config",
        ),
    ),
    ReferencePage(
        slug="live",
        title="Live Session API",
        tier="Stable Core",
        summary="Commands sent to a running debug session, as the pyrung live CLI sends them.",
        symbols=(
            "pyrung.live.send_command",
            "pyrung.live.list_sessions",
            "pyrung.live.command_grammar",
        ),
    ),
    ReferencePage(
        slug="click-dialect",
        title="Click Dialect API",
        tier="Dialect Surface",
        summary="Click prebuilt blocks, aliases, and validation/communication helpers.",
        # Symbols listed for manifest validation; _write_curated_page renders
        # this page via grouped mkdocstrings members instead of per-symbol directives.
        symbols=CLICK_BLOCK_SYMBOLS + CLICK_HELPER_SYMBOLS,
    ),
    ReferencePage(
        slug="circuitpy-dialect",
        title="CircuitPython Dialect API",
        tier="Dialect Surface",
        summary="P1AM hardware model, module catalog, validation, and code generation.",
        symbols=(
            "pyrung.circuitpy.CircuitPyFinding",
            "pyrung.circuitpy.CircuitPyValidationReport",
            "pyrung.circuitpy.ChannelGroup",
            "pyrung.circuitpy.MAX_SLOTS",
            "pyrung.circuitpy.MODULE_CATALOG",
            "pyrung.circuitpy.ModbusClientConfig",
            "pyrung.circuitpy.ModbusServerConfig",
            "pyrung.circuitpy.ModbusTcpTarget",
            "pyrung.circuitpy.ModuleDirection",
            "pyrung.circuitpy.ModuleSpec",
            "pyrung.circuitpy.P1AM",
            "pyrung.circuitpy.RunStopConfig",
            "pyrung.circuitpy.ValidationMode",
            "pyrung.circuitpy.board",
            "pyrung.circuitpy.CircuitPyOutput",
            "pyrung.circuitpy.generate_circuitpy",
            "pyrung.circuitpy.write_circuitpy",
        ),
    ),
)


def _validate_manifest() -> None:
    exported = {module: set(import_module(module).__all__) for module in PUBLIC_MODULES}
    assigned: dict[str, list[str]] = defaultdict(list)
    unknown_modules: set[str] = set()

    for page in PAGES:
        for symbol in page.symbols:
            module_name, sep, export_name = symbol.rpartition(".")
            if not sep:
                raise RuntimeError(f"Invalid symbol reference '{symbol}'.")
            if module_name not in exported:
                unknown_modules.add(module_name)
                continue
            assigned[module_name].append(export_name)

    problems: list[str] = []
    if unknown_modules:
        modules = ", ".join(sorted(unknown_modules))
        problems.append(f"Symbols reference unmanaged modules: {modules}")

    for module_name, exported_names in exported.items():
        counts = Counter(assigned[module_name])
        duplicates = sorted(name for name, count in counts.items() if count > 1)
        assigned_names = set(counts)
        missing = sorted(exported_names - assigned_names)
        extra = sorted(assigned_names - exported_names)

        if duplicates:
            problems.append(f"{module_name}: duplicate symbols: {', '.join(duplicates)}")
        if missing:
            problems.append(f"{module_name}: missing exports: {', '.join(missing)}")
        if extra:
            problems.append(f"{module_name}: unknown symbols: {', '.join(extra)}")

    if problems:
        message = "API reference manifest does not match module __all__. " + " ".join(problems)
        raise RuntimeError(message)


def _write_text(output_dir: Path, relative_path: Path, text: str) -> None:
    destination = output_dir / relative_path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text.rstrip() + "\n", encoding="utf-8")


def _write_curated_page(page: ReferencePage, output_dir: Path) -> None:
    doc_rel_path = Path("reference/api") / f"{page.slug}.md"
    lines = [
        f"# {page.title}",
        "",
        f"**Tier:** {page.tier}",
        "",
        page.summary,
        "",
    ]
    if page.slug == "click-dialect":
        lines.extend(["## Mapping and Runtime Helpers", ""])
        lines.append("::: pyrung.click")
        lines.extend(
            [
                "    options:",
                "      show_root_heading: false",
                "      show_docstring_description: false",
                "      heading_level: 4",
                "      show_object_full_path: false",
                "      members:",
            ]
        )
        for symbol in CLICK_HELPER_SYMBOLS:
            lines.append(f"        - {symbol.rsplit('.', 1)[1]}")
        lines.append("")

        lines.extend(["## Prebuilt Blocks and Aliases", ""])
        lines.append("::: pyrung.click")
        lines.extend(
            [
                "    options:",
                "      show_root_heading: false",
                "      show_docstring_description: false",
                "      heading_level: 5",
                "      show_object_full_path: false",
                "      members:",
            ]
        )
        for symbol in CLICK_BLOCK_SYMBOLS:
            lines.append(f"        - {symbol.rsplit('.', 1)[1]}")
        lines.append("")
    else:
        for symbol in page.symbols:
            lines.append(f"::: {symbol}")
            lines.append("")

    _write_text(output_dir, doc_rel_path, "\n".join(lines))


def _write_index(output_dir: Path) -> None:
    stable = [page for page in PAGES if page.tier == "Stable Core"]
    dialect = [page for page in PAGES if page.tier == "Dialect Surface"]

    lines = [
        "# API Reference",
        "",
        "This section is generated from explicit, versioned API manifests.",
        "",
        "## Stable Core Pages",
        "",
    ]
    for page in stable:
        lines.append(f"- [{page.title}](api/{page.slug}.md)")

    lines.extend(["", "## Dialect Pages", ""])
    for page in dialect:
        lines.append(f"- [{page.title}](api/{page.slug}.md)")

    _write_text(output_dir, Path("reference/index.md"), "\n".join(lines))


def generate(output_dir: Path = DOCS_DIR) -> tuple[Path, ...]:
    """Generate the curated reference Markdown and return the written paths."""
    _validate_manifest()
    paths: list[Path] = []
    for reference_page in PAGES:
        _write_curated_page(reference_page, output_dir)
        paths.append(output_dir / "reference" / "api" / f"{reference_page.slug}.md")
    _write_index(output_dir)
    paths.append(output_dir / "reference" / "index.md")
    return tuple(paths)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DOCS_DIR,
        help="Documentation source directory to receive generated files",
    )
    args = parser.parse_args()
    paths = generate(args.output_dir.resolve())
    print(f"Generated {len(paths)} API reference page(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
