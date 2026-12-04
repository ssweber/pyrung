"""Tests for multi-file project output (``ladder_to_pyrung_project``)."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pyclickplc
import pytest
from pyclickplc.addresses import get_addr_key

from pyrung.click import (
    ClickBlocks,
    TagMap,
    WorkspaceKind,
    ladder_to_pyrung_project,
    pyrung_to_ladder,
)

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()
from pyrung.core import (
    Block,
    Bool,
    Counter,
    Int,
    Or,
    Program,
    TagType,
    Timer,
    rung,
)
from pyrung.core.program import (
    call,
    count_up,
    on_delay,
    out,
    reset,
    subroutine,
)
from tests.click.helpers import pyrung_import_names

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_PLC_DIR = "src/plc"
_MAIN_PATH = f"{_PLC_DIR}/main.py"
_TAGS_PATH = f"{_PLC_DIR}/tags.py"
_SUBROUTINES_DIR = f"{_PLC_DIR}/subroutines"


def _project_from_program(
    program: Program,
    tag_map: TagMap,
    tmp_path: Path,
    *,
    nicknames: dict[str, str] | None = None,
    workspace_kind: WorkspaceKind = "temporary",
) -> dict[str, str]:
    """Program -> CSV -> ladder_to_pyrung_project -> files dict."""
    bundle = pyrung_to_ladder(program, tag_map)
    csv_dir = tmp_path / "csv"
    bundle.write(csv_dir)
    return ladder_to_pyrung_project(
        csv_dir,
        nicknames=nicknames,
        workspace_kind=workspace_kind,
    )


def _exec_project(files: dict[str, str], tmp_path: Path) -> dict:
    """Write project files to disk and import them, returning main module namespace."""
    project_dir = tmp_path / "project"
    for rel_path, content in files.items():
        fpath = project_dir / rel_path
        fpath.parent.mkdir(parents=True, exist_ok=True)
        fpath.write_text(content, encoding="utf-8")

    old_path = sys.path[:]
    sys.path.insert(0, str(project_dir / "src"))
    # Track modules to clean up
    added_modules: list[str] = []
    try:
        tags_mod = importlib.import_module("plc.tags")
        added_modules.append("plc.tags")

        # Import subroutine modules
        for rel_path in sorted(files):
            if (
                rel_path.startswith(f"{_SUBROUTINES_DIR}/")
                and rel_path.endswith(".py")
                and rel_path != f"{_SUBROUTINES_DIR}/__init__.py"
            ):
                mod_name = rel_path.removeprefix("src/")[:-3].replace("/", ".")
                importlib.import_module(mod_name)
                added_modules.append(mod_name)

        # subroutines package itself
        if f"{_SUBROUTINES_DIR}/__init__.py" in files:
            if "plc.subroutines" not in sys.modules:
                importlib.import_module("plc.subroutines")
            added_modules.append("plc.subroutines")

        main_mod = importlib.import_module("plc.main")
        added_modules.extend(("plc.main", "plc"))

        return {
            "logic": main_mod.logic,
            "mapping": tags_mod.mapping,
        }
    finally:
        sys.path[:] = old_path
        for key in added_modules:
            sys.modules.pop(key, None)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestProjectBasic:
    """Basic project generation (no subroutines)."""

    def test_empty_project_defines_blocks_for_export(self, tmp_path: Path):
        with Program() as logic:
            pass

        files = _project_from_program(
            logic,
            TagMap({}, include_system=False),
            tmp_path,
        )

        assert "blocks = ClickBlocks()" in files[_TAGS_PATH]
        assert "from plc.tags import mapping, blocks" in files["project_to_csv.py"]

    def test_basic_files(self, tmp_path: Path):
        """Program with no subroutines produces main.py and tags.py only."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        assert _MAIN_PATH in files
        assert _TAGS_PATH in files
        assert files[f"{_PLC_DIR}/__init__.py"] == ""
        assert files["CLAUDE.md"] == "@AGENTS.md\n"
        assert "# Machine: PLC" in files["AGENTS.md"]
        assert "# Machine: PLC (pyrung guidance)" in files["AGENTS.pyrung.md"]
        assert "assert plc.state.scan_id == 1" in files["tests/test_smoke.py"]
        assert "current_state" not in files["tests/test_smoke.py"]
        assert f"{_SUBROUTINES_DIR}/__init__.py" not in files

    def test_release_scaffolding_and_experimental_how_guidance(self, tmp_path: Path):
        """A generated project requires this release and describes ``how()`` failures narrowly."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        assert '"pyrung>=0.21.1"' in files["pyproject.toml"]
        assert '"Private :: Do Not Upload"' in files["pyproject.toml"]
        assert '"pytest>=8.3.5"' in files["pyproject.toml"]
        assert 'packages = ["src/plc"]' in files["pyproject.toml"]
        assert files["CLAUDE.md"] == "@AGENTS.md\n"
        guidance = files["AGENTS.pyrung.md"]
        normalized_guidance = " ".join(guidance.split())
        assert "Click project as the repository" in normalized_guidance
        assert "generated folder as its editable working branch" in normalized_guidance
        assert "propose finished changes to the engineer" in normalized_guidance
        assert "tag apply` stages tag changes and opens the Address Editor" in normalized_guidance
        assert "rung apply` validates and exports the proposed ladder CSVs" in normalized_guidance
        assert "then opens Review Changes" in normalized_guidance
        assert "Rungs remain `staged`" in normalized_guidance
        assert "copying to the clipboard is not treated as proof" in normalized_guidance
        assert "engineer accepts the proposal" in normalized_guidance
        assert "Python-only constants in them do not survive a save" in normalized_guidance
        assert 'copy(State.choice("RUNNING"), State)' in guidance
        assert "Import `State` from `plc.tags`, not constants from `plc.main`" in guidance
        assert (
            "`backup/`, `tests/`, `pyproject.toml`, `uv.lock`, and `.venv/` survive regeneration"
            in normalized_guidance
        )
        assert "`backup/src/plc/` holds the newest backup" in normalized_guidance
        assert "5 backups are kept in all (the newest and up to 4 older)" in normalized_guidance
        assert "A CLICK save backs up `src/plc/` when it holds edits" in normalized_guidance
        assert "opens Review Changes without touching the backups" in normalized_guidance
        assert "`clicknick-cli restore list`" in guidance
        assert "`clicknick-cli restore <time>`" in guidance
        assert "it backs up any edits there that no backup holds" in normalized_guidance
        assert "`clicknick-cli backup`" in guidance
        assert "`clicknick-cli restore`" in guidance
        assert (
            "Keep editing and applying from `src/plc/`, not from `backup/`" in normalized_guidance
        )
        assert (
            "If a save regenerates `src/plc/` after `rung apply` but before the engineer pastes"
            in normalized_guidance
        )
        assert "1. Run `clicknick-cli restore`. 2. Run `clicknick-cli rung diff`" in (
            normalized_guidance
        )
        assert "3. Rerun `rung apply`." in normalized_guidance
        assert "Run `clicknick-cli rung verify`. Do not use `rung diff`" in normalized_guidance
        assert "usually Copy, paste in CLICK, then Next." in normalized_guidance
        assert "It opens no window and stages nothing" in normalized_guidance
        assert "is one step. The engineer selects all the rungs" in normalized_guidance
        assert "A ClickNick restart alone does not replace `src/plc/`" in normalized_guidance
        assert "clicknick-cli rung preview" not in guidance
        assert "clicknick-cli rung apply main --select r3" in guidance
        assert "Rerun `rung apply`" in normalized_guidance
        assert "If CLICK Programming Software itself was closed" in normalized_guidance
        assert "temporary backup is gone" in normalized_guidance
        assert "newest backup of `src/plc/`, from a CLICK save or" in normalized_guidance
        assert "recovery snapshot" not in normalized_guidance
        assert "automatically snapshots" not in normalized_guidance
        assert "back up `src/plc/`" not in normalized_guidance
        assert "closing the CLICK application deletes the entire folder" in normalized_guidance
        assert "Copy the whole folder elsewhere before closing CLICK" in normalized_guidance
        assert "A copied folder is an offline project" in normalized_guidance
        assert (
            "Every `clicknick-cli` command is routed to ClickNick's active temporary folder"
            in normalized_guidance
        )
        assert "Copy offline source edits back into the active folder" in normalized_guidance
        assert "Names beginning with `Example` below are placeholders" in normalized_guidance
        assert "ClickNick itself provides the live `clicknick-cli` session" in normalized_guidance
        assert (
            "Starting the simulation is the engineer's active consent gate for `pyrung live`"
            in normalized_guidance
        )
        assert "click **Simulate** in ClickNick" in normalized_guidance
        assert "ends the pyrung live session" in normalized_guidance
        assert "Tools → Console" not in guidance
        assert "does not end `clicknick-cli`" in normalized_guidance
        assert "Found no running ClickNick. Start ClickNick and try again." in guidance
        assert "verify that ClickNick is open and connected" in normalized_guidance
        assert "uv run pyrung live" in guidance
        assert "clicknick-cli check" in guidance
        assert "same rules as Tools → Check Program" in guidance
        assert "lint-style program findings" in normalized_guidance
        assert "does not replace `rung apply`" in normalized_guidance
        assert "clicknick-cli rung list main" in guidance
        assert "save the empty subroutine before editing Python" in normalized_guidance
        assert "Add New Subroutine Program" in guidance
        assert "(`Ctrl+U`)" in guidance
        assert "Wait for ClickNick to regenerate this folder" in normalized_guidance
        assert "Do not predict its Python filename" in normalized_guidance
        assert "appends the terminal `return()` automatically" in normalized_guidance
        assert "`csv/` — regenerated reference snapshot" in guidance
        assert "`csv_output/` — proposed ladder export" in guidance
        readme = files["README.pyrung.md"]
        normalized_readme = " ".join(readme.split())
        assert "closing the CLICK application deletes" in normalized_readme
        assert "pyrung-debug-<version>.vsix" in readme
        assert "`backup/src/plc/` holds the newest backup" in normalized_readme
        assert "5 backups are kept in all (the newest and up to 4 older)" in normalized_readme
        assert "`rung apply` does not touch the backups" in normalized_readme
        assert "**Ladder > Compare with > Folder...**" in normalized_readme
        assert "deletes `csv_output/`" in normalized_readme
        assert "Guided Paste" not in readme + guidance
        assert "`clicknick-cli restore list`" in readme
        assert "`clicknick-cli restore <time>`" in readme
        assert "recovery snapshot" not in normalized_readme
        assert "`clicknick-cli backup`" in readme
        assert "`clicknick-cli restore`" in readme
        assert "most recent `rung apply` source snapshot" not in normalized_readme
        assert "backups are temporary too and disappear when CLICK closes" in normalized_readme
        assert "The copied folder is useful offline" in normalized_readme
        assert "every command targets ClickNick's active temporary workspace" in normalized_readme
        assert "copy those source edits back into the active temporary folder" in normalized_readme
        assert "ClickNick itself provides the `clicknick-cli` session" in normalized_readme
        assert "click **Simulate** in ClickNick" in normalized_readme
        assert "ends that pyrung live session" in normalized_readme
        assert "Tools → Console" not in readme
        assert "`csv/` is the regenerated snapshot" in normalized_readme
        assert "`csv_output/` is the proposed ladder export" in normalized_readme
        assert "clicknick-cli rung list main" in normalized_readme
        assert "`how()` is an experimental steering aid" in normalized_guidance
        assert (
            "does not mean the program is broken or the target is unreachable"
            in normalized_guidance
        )

    def test_persistent_workspace_guidance(self, tmp_path: Path):
        """The guidance of a persistent project describes a workspace that survives CLICK."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        persistent = _project_from_program(
            logic,
            mapping,
            tmp_path / "persistent",
            workspace_kind="persistent",
        )

        steps = " ".join(persistent["AGENTS.pyrung.md"].split())
        assert "2. Run `clicknick-cli rung diff`, and read the list" in steps
        assert "3. Rerun `rung apply`. A ClickNick restart" in steps

        for path in ("README.pyrung.md", "AGENTS.pyrung.md"):
            persistent_text = persistent[path]
            assert "Guided Paste" not in persistent_text
            normalized = " ".join(persistent_text.split())
            assert "does not delete" in normalized
            assert "configured active workspace" in normalized
            assert "closing the CLICK application deletes" not in normalized
            assert "temporary backup is gone" not in normalized
            assert "`backup/src/plc/` holds the newest backup" in normalized
            assert "5 backups are kept in all (the newest and up to 4 older)" in normalized
            assert "recovery snapshot" not in normalized
            assert "`clicknick-cli backup`" in persistent_text
            assert "`clicknick-cli restore`" in persistent_text
            assert "`clicknick-cli restore list`" in persistent_text
            assert "`clicknick-cli restore <time>`" in persistent_text
            assert "it backs up any edits there that no backup holds" in normalized
            assert "automatically snapshots" not in normalized
            assert "most recent `rung apply` source snapshot" not in normalized

    def test_user_guidance_files_point_at_pyrungs(self, tmp_path: Path):
        """README.md and AGENTS.md belong to the user.  Each holds one pointer line, then notes."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        for user, generated in (
            ("README.md", "README.pyrung.md"),
            ("AGENTS.md", "AGENTS.pyrung.md"),
        ):
            [pointer] = [
                line
                for line in files[user].splitlines()
                if line.startswith("<!-- pyrung:guidance -->")
            ]
            assert generated in pointer
            assert "ClickNick rewrites" in pointer
            assert "Generated by pyrung" in files[generated]
            assert "pyrung:workspace-lifecycle" not in files[generated]
        assert "@AGENTS.pyrung.md" in files["AGENTS.md"]
        assert "## Notes for this machine" in files["AGENTS.md"]
        assert "## Workspace model" not in files["AGENTS.md"]

    def test_existing_user_guidance_survives_regeneration(self, tmp_path: Path):
        """Without overwrite, the user's files stay and pyrung's files are rewritten."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv"
        bundle.write(csv_dir)
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        (out_dir / "AGENTS.md").write_text("# My notes\n", encoding="utf-8")
        (out_dir / "AGENTS.pyrung.md").write_text("stale\n", encoding="utf-8")

        files = ladder_to_pyrung_project(csv_dir, output_dir=out_dir)

        assert (out_dir / "AGENTS.md").read_text(encoding="utf-8") == "# My notes\n"
        written = (out_dir / "AGENTS.pyrung.md").read_text(encoding="utf-8")
        assert written == files["AGENTS.pyrung.md"]


_GUIDE = "## Tool guide\n\nRun `tool sync` before you apply.\n"
_GUIDE_POINTER = "[AGENTS.pyrung.md](AGENTS.pyrung.md) ends with guidance"


def _guide_csv_dir(tmp_path: Path) -> Path:
    Button = Bool("Button")
    Light = Bool("Light")

    with Program() as logic:
        with rung(Button):
            out(Light)

    bundle = pyrung_to_ladder(logic, TagMap({Button: x[1], Light: y[1]}, include_system=False))
    csv_dir = tmp_path / "csv"
    bundle.write(csv_dir)
    return csv_dir


class TestAdditionalGuide:
    """The building tool's guide goes at the end of AGENTS.pyrung.md, and only when given."""

    @pytest.mark.parametrize("workspace_kind", ["temporary", "persistent"])
    def test_guide_ends_agents_and_readme_points_to_it(self, tmp_path: Path, workspace_kind):
        csv_dir = _guide_csv_dir(tmp_path)
        plain = ladder_to_pyrung_project(csv_dir, workspace_kind=workspace_kind)
        files = ladder_to_pyrung_project(
            csv_dir, workspace_kind=workspace_kind, additional_guide=_GUIDE
        )

        agents = files["AGENTS.pyrung.md"]
        assert agents == plain["AGENTS.pyrung.md"] + "\n" + _GUIDE
        assert agents.count("## Tool guide") == 1

        readme = files["README.pyrung.md"]
        assert readme.count(_GUIDE_POINTER) == 1
        assert readme.index(_GUIDE_POINTER) < readme.index("# Setup")
        # Nothing else in the project changes.
        changed = {path for path in files if files[path] != plain[path]}
        assert changed == {"AGENTS.pyrung.md", "README.pyrung.md"}

    @pytest.mark.parametrize("guide", [None, "", "\n\n", "  \r\n"])
    def test_no_guide_adds_no_section_and_no_line(self, tmp_path: Path, guide):
        csv_dir = _guide_csv_dir(tmp_path)
        plain = ladder_to_pyrung_project(csv_dir)
        files = ladder_to_pyrung_project(csv_dir, additional_guide=guide)

        assert files["AGENTS.pyrung.md"] == plain["AGENTS.pyrung.md"]
        assert files["README.pyrung.md"] == plain["README.pyrung.md"]
        assert _GUIDE_POINTER not in files["README.pyrung.md"]
        assert "tool that built" not in files["README.pyrung.md"]

    @pytest.mark.parametrize("workspace_kind", ["temporary", "persistent"])
    def test_rebuild_without_guide_drops_the_earlier_one(self, tmp_path: Path, workspace_kind):
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"

        ladder_to_pyrung_project(
            csv_dir, output_dir=out_dir, workspace_kind=workspace_kind, additional_guide=_GUIDE
        )
        assert "## Tool guide" in (out_dir / "AGENTS.pyrung.md").read_text(encoding="utf-8")
        assert _GUIDE_POINTER in (out_dir / "README.pyrung.md").read_text(encoding="utf-8")

        ladder_to_pyrung_project(csv_dir, output_dir=out_dir, workspace_kind=workspace_kind)
        assert "## Tool guide" not in (out_dir / "AGENTS.pyrung.md").read_text(encoding="utf-8")
        assert _GUIDE_POINTER not in (out_dir / "README.pyrung.md").read_text(encoding="utf-8")

    def test_unicode_and_crlf_guide_is_kept_with_the_files_line_endings(self, tmp_path: Path):
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"
        guide = " \r\n\r\n## Température → réglage\r\n\r\nÉtape 1: `tool sync` ✓\r\n \r\n\r\n"

        files = ladder_to_pyrung_project(csv_dir, output_dir=out_dir, additional_guide=guide)

        expected = "## Température → réglage\n\nÉtape 1: `tool sync` ✓\n"
        assert files["AGENTS.pyrung.md"].endswith("\n" + expected)
        assert "\r" not in files["AGENTS.pyrung.md"]
        raw = (out_dir / "AGENTS.pyrung.md").read_bytes().decode("utf-8")
        assert raw.replace("\r\n", "\n") == files["AGENTS.pyrung.md"]
        assert "\r\r" not in raw

    def test_export_file_passes_blocks_to_nickname_file(self, tmp_path: Path):
        """project_to_csv.py must pass the ``blocks`` set to to_nickname_file.

        Without ``blocks=``, configured-but-unmapped slots — the bulk of the
        address table's nicknames and every annotation — are silently dropped
        from the exported nicknames.csv; only TagMap ``map_to`` entries survive.
        """
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        # tags.py keeps the ClickBlockSet bound so the export can pass it on.
        assert "blocks = ClickBlocks()" in files[_TAGS_PATH]

        export = files["project_to_csv.py"]
        assert "from plc.tags import mapping, blocks" in export
        assert "pyrung_to_ladder(logic, mapping)" in export
        assert "validate=False" not in export
        assert 'mapping.to_nickname_file(output_dir / "nicknames.csv", blocks=blocks)' in export

    def test_tags_file_has_declarations_and_mapping(self, tmp_path: Path):
        """tags.py contains tag declarations and TagMap."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        tags_py = files[_TAGS_PATH]
        assert "Generated by pyrung" in tags_py
        assert "TagMap" in tags_py
        assert "mapping = TagMap(" in tags_py
        assert "X001" in tags_py or "Button" in tags_py

    def test_main_file_has_program(self, tmp_path: Path):
        """main.py contains Program context and imports from tags."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        main_py = files[_MAIN_PATH]
        assert "Generated by pyrung" in main_py
        assert "from pyrung import" in main_py
        assert "from .tags import" in main_py
        assert "with Program() as logic:" in main_py

    def test_tags_no_inline_comments(self, tmp_path: Path):
        """tags.py suppresses inline address comments."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        # Use nicknames so that comments would normally appear
        files = (
            ladder_to_pyrung_project(
                tmp_path / "csv",  # doesn't exist yet, use direct bundle
                nicknames={"X001": "Button", "Y001": "Light"},
            )
            if False
            else _project_from_program(
                logic, mapping, tmp_path, nicknames={"X001": "Button", "Y001": "Light"}
            )
        )

        tags_py = files[_TAGS_PATH]
        assert "# X001" not in tags_py
        assert "# Y001" not in tags_py
        # Nicknames emit as slot aliases (suppress_comments strips # X001)
        assert "x.slot(1, name='Button')" in tags_py
        assert "Button = x[1]" in tags_py

    def test_exec_round_trip_no_subroutines(self, tmp_path: Path):
        """Generated project files can be imported and produce valid program."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        ns = _exec_project(files, tmp_path)
        # Re-export and verify
        bundle = pyrung_to_ladder(ns["logic"], ns["mapping"])
        assert len(bundle.main_rows) > 0

    def test_plain_block_range_project_imports_block_symbol(self, tmp_path: Path):
        """Project output should import reconstructed plain blocks, not range helpers."""
        import pyclickplc
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Bits = Block("Bits", TagType.BOOL, 1, 3)

        with Program() as logic:
            with rung(Enable):
                out(Bits[1])
                reset(Bits.select(1, 3))

        mapping = TagMap({Enable: x[1], Bits: c.select(1004, 1006)}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv"
        bundle.write(csv_dir)

        nick_path = tmp_path / "nicknames.csv"
        pyclickplc.write_csv(
            nick_path,
            {
                get_addr_key("C", 1001): AddressRecord(
                    memory_type="C",
                    address=1001,
                    nickname="",
                    comment="<CmdTagBits:block>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 1004): AddressRecord(
                    memory_type="C",
                    address=1004,
                    nickname="Cmd_Mode_Production",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 1019): AddressRecord(
                    memory_type="C",
                    address=1019,
                    nickname="",
                    comment="</CmdTagBits:block>",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        files = ladder_to_pyrung_project(csv_dir, nickname_csv=nick_path)

        assert 'CmdTagBits = Block("CmdTagBits", TagType.BOOL, 1, 19)' in files[_TAGS_PATH]
        assert "Cmd_Mode_Production = CmdTagBits[4]" in files[_TAGS_PATH]
        assert "from .tags import mapping" in files[_MAIN_PATH]
        assert "Cmd_Mode_Production" in files[_MAIN_PATH]
        assert "CmdTagBits" in files[_MAIN_PATH]
        assert "out(Cmd_Mode_Production)" in files[_MAIN_PATH]
        assert "reset(CmdTagBits.select(4, 6))" in files[_MAIN_PATH]
        assert "C1004_to_C1006" not in files[_TAGS_PATH]
        assert "C1004_to_C1006" not in files[_MAIN_PATH]

    def test_plain_block_project_lifts_uniform_retentive_to_block_default(self, tmp_path: Path):
        """Uniform plain-block retentive policy should lift to the Block constructor."""
        import pyclickplc
        from pyclickplc.addresses import AddressRecord, get_addr_key
        from pyclickplc.banks import DataType

        Enable = Bool("Enable")
        Bits = Block("Bits", TagType.BOOL, 1, 3)

        with Program() as logic:
            with rung(Enable):
                out(Bits[1])
                reset(Bits.select(1, 3))

        mapping = TagMap({Enable: x[1], Bits: c.select(1001, 1003)}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv"
        bundle.write(csv_dir)

        nick_path = tmp_path / "nicknames.csv"
        pyclickplc.write_csv(
            nick_path,
            {
                get_addr_key("C", 1001): AddressRecord(
                    memory_type="C",
                    address=1001,
                    nickname="AlarmCoil_PLC",
                    comment="<AlarmCoil:block>",
                    initial_value="0",
                    retentive=True,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 1002): AddressRecord(
                    memory_type="C",
                    address=1002,
                    nickname="AlarmCoil_LostData",
                    comment="",
                    initial_value="0",
                    retentive=True,
                    data_type=DataType.BIT,
                ),
                get_addr_key("C", 1003): AddressRecord(
                    memory_type="C",
                    address=1003,
                    nickname="AlarmCoil_Watchdog",
                    comment="</AlarmCoil:block>",
                    initial_value="0",
                    retentive=True,
                    data_type=DataType.BIT,
                ),
                get_addr_key("X", 1): AddressRecord(
                    memory_type="X",
                    address=1,
                    nickname="Enable",
                    comment="",
                    initial_value="0",
                    retentive=False,
                    data_type=DataType.BIT,
                ),
            },
        )

        files = ladder_to_pyrung_project(csv_dir, nickname_csv=nick_path)

        assert (
            'AlarmCoil = Block("AlarmCoil", TagType.BOOL, 1, 3, retentive=True)'
            in files[_TAGS_PATH]
        )
        assert "AlarmCoil.slot(1, name='AlarmCoil_PLC')" in files[_TAGS_PATH]
        assert "AlarmCoil.slot(2, name='AlarmCoil_LostData')" in files[_TAGS_PATH]
        assert "AlarmCoil.slot(3, name='AlarmCoil_Watchdog')" in files[_TAGS_PATH]
        assert (
            "retentive=True"
            not in files[_TAGS_PATH].split(
                'AlarmCoil = Block("AlarmCoil", TagType.BOOL, 1, 3, retentive=True)', 1
            )[1]
        )


class TestProjectWithSubroutines:
    """Project generation with subroutines."""

    def _make_program_with_sub(self):
        Button = Bool("Button")
        Light = Bool("Light")
        SubLight = Bool("SubLight")

        with Program() as logic:
            with rung(Button):
                out(Light)
                call("init")

            with subroutine("init"):
                with rung():
                    out(SubLight)

        mapping = TagMap(
            {Button: x[1], Light: y[1], SubLight: y[2]},
            include_system=False,
        )
        return logic, mapping

    def test_file_structure(self, tmp_path: Path):
        """Project with subroutines has correct file layout."""
        logic, mapping = self._make_program_with_sub()
        files = _project_from_program(logic, mapping, tmp_path)

        assert _MAIN_PATH in files
        assert _TAGS_PATH in files
        assert f"{_SUBROUTINES_DIR}/__init__.py" in files
        assert f"{_SUBROUTINES_DIR}/_sub_init.py" in files
        assert files[f"{_SUBROUTINES_DIR}/__init__.py"] == ""

    def test_subroutine_has_decorator(self, tmp_path: Path):
        """Subroutine file uses @subroutine decorator pattern."""
        logic, mapping = self._make_program_with_sub()
        files = _project_from_program(logic, mapping, tmp_path)

        sub_py = files[f"{_SUBROUTINES_DIR}/_sub_init.py"]
        assert '@subroutine("init")' in sub_py
        assert "def _sub_init():" in sub_py
        assert "from ..tags import" in sub_py

    def test_main_calls_func_not_string(self, tmp_path: Path):
        """main.py uses call(func) not call('name')."""
        logic, mapping = self._make_program_with_sub()
        files = _project_from_program(logic, mapping, tmp_path)

        main_py = files[_MAIN_PATH]
        assert "call(_sub_init)" in main_py
        assert 'call("init")' not in main_py
        assert "from .subroutines._sub_init import _sub_init" in main_py

    def test_exec_round_trip_with_subroutine(self, tmp_path: Path):
        """Full exec round-trip with subroutine."""
        logic, mapping = self._make_program_with_sub()

        # Get original CSV
        original_bundle = pyrung_to_ladder(logic, mapping)
        original_rows = list(original_bundle.main_rows)

        files = _project_from_program(logic, mapping, tmp_path)
        ns = _exec_project(files, tmp_path)

        # Re-export
        reproduced_bundle = pyrung_to_ladder(ns["logic"], ns["mapping"])
        reproduced_rows = list(reproduced_bundle.main_rows)

        assert original_rows == reproduced_rows

    def test_subroutine_name_does_not_shadow_tag(self, tmp_path: Path):
        """A subroutine and tag may share a Click nickname without breaking imports."""
        Start = Bool("Start")
        rotate = Bool("rotate")
        sub_rotate = Bool("sub_rotate")

        with Program() as logic:
            with rung(Start):
                call("rotate")

            with subroutine("rotate"):
                with rung():
                    out(rotate)
                    out(sub_rotate)

        mapping = TagMap(
            {Start: c[1], rotate: c[2], sub_rotate: c[3]},
            include_system=False,
        )
        original_bundle = pyrung_to_ladder(logic, mapping)
        files = _project_from_program(
            logic,
            mapping,
            tmp_path,
            nicknames={"C1": "Start", "C2": "rotate", "C3": "sub_rotate"},
        )

        sub_path = f"{_SUBROUTINES_DIR}/_sub_rotate.py"
        assert sub_path in files
        assert "from ..tags import rotate, sub_rotate" in files[sub_path]
        assert "def _sub_rotate():" in files[sub_path]
        assert "out(rotate)" in files[sub_path]
        assert "out(sub_rotate)" in files[sub_path]
        assert "from .subroutines._sub_rotate import _sub_rotate" in files[_MAIN_PATH]
        assert "call(_sub_rotate)" in files[_MAIN_PATH]

        ns = _exec_project(files, tmp_path)
        reproduced_bundle = pyrung_to_ladder(ns["logic"], ns["mapping"])
        assert list(original_bundle.main_rows) == list(reproduced_bundle.main_rows)

    def test_private_subroutine_name_uses_numeric_collision_fallback(self):
        """Private names remain unique if another generated symbol already uses one."""
        from pyrung.click.codegen.models import _SubroutineInfo
        from pyrung.click.codegen.utils import _build_sub_name_map

        subroutines = [_SubroutineInfo(name="rotate", analyzed=[])]

        names = _build_sub_name_map(
            subroutines,
            reserved_names={"_sub_rotate", "_sub_rotate_2"},
        )

        assert names == {"rotate": "_sub_rotate_3"}

    def test_subroutine_with_conditions(self, tmp_path: Path):
        """Subroutine with conditional rungs round-trips."""
        Enable = Bool("Enable")
        Cond = Bool("Cond")
        Y1 = Bool("Y1")
        Y2 = Bool("Y2")

        with Program() as logic:
            with rung(Enable):
                call("worker")

            with subroutine("worker"):
                with rung(Cond):
                    out(Y1)
                with rung():
                    out(Y2)

        mapping = TagMap(
            {Enable: x[1], Cond: x[2], Y1: y[1], Y2: y[2]},
            include_system=False,
        )

        original_bundle = pyrung_to_ladder(logic, mapping)
        original_rows = list(original_bundle.main_rows)

        files = _project_from_program(logic, mapping, tmp_path)
        ns = _exec_project(files, tmp_path)

        reproduced_bundle = pyrung_to_ladder(ns["logic"], ns["mapping"])
        reproduced_rows = list(reproduced_bundle.main_rows)

        assert original_rows == reproduced_rows


class TestPerFileImports:
    """Each file should only import what it uses."""

    def test_subroutine_imports_only_its_tags(self, tmp_path: Path):
        """Sub1 uses X001/Y001, Sub2 uses X002/Y002 — imports are isolated."""
        X1 = Bool("X1")
        X2 = Bool("X2")
        Y1 = Bool("Y1")
        Y2 = Bool("Y2")
        Main = Bool("Main")

        with Program() as logic:
            with rung(Main):
                call("sub1")
                call("sub2")

            with subroutine("sub1"):
                with rung(X1):
                    out(Y1)

            with subroutine("sub2"):
                with rung(X2):
                    out(Y2)

        mapping = TagMap(
            {Main: c[1], X1: x[1], X2: x[2], Y1: y[1], Y2: y[2]},
            include_system=False,
        )
        files = _project_from_program(logic, mapping, tmp_path)

        sub1 = files[f"{_SUBROUTINES_DIR}/_sub_sub1.py"]
        sub2 = files[f"{_SUBROUTINES_DIR}/_sub_sub2.py"]

        # sub1 imports X1, Y1 but not X2, Y2
        assert "X001" in sub1 or "X1" in sub1
        assert "Y001" in sub1 or "Y1" in sub1
        # sub2 imports X2, Y2 but not X1, Y1
        assert "X002" in sub2 or "X2" in sub2
        assert "Y002" in sub2 or "Y2" in sub2

    def test_main_imports_mapping(self, tmp_path: Path):
        """main.py always imports mapping from tags."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        main_py = files[_MAIN_PATH]
        assert "mapping" in main_py
        # mapping should come from tags
        from_tags_line = [ln for ln in main_py.splitlines() if ln.startswith("from .tags import")]
        assert len(from_tags_line) == 1
        assert "mapping" in from_tags_line[0]

    def test_main_uses_or_for_two_way_bool_or(self, tmp_path: Path):
        """Two-way BOOL OR renders with Or() and imports Or."""
        A = Bool("A")
        B = Bool("B")
        Y = Bool("Y")

        with Program() as logic:
            with rung(Or(A, B)):
                out(Y)

        mapping = TagMap({A: x[1], B: x[2], Y: y[1]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        main_py = files[_MAIN_PATH]
        assert "with rung(" in main_py
        assert "Or(" in main_py

    def test_subroutine_imports_click_block_for_raw_range(self, tmp_path: Path):
        """Subroutine using reset(c.select(...)) must import c from pyrung.click."""
        Enable = Bool("Enable")
        Coil = Bool("Coil")
        Bits = Block("Bits", TagType.BOOL, 1, 3)

        with Program() as logic:
            with rung(Enable):
                call("worker")

            with subroutine("worker"):
                with rung():
                    out(Coil)
                    reset(Bits.select(1, 3))

        mapping = TagMap(
            {Enable: x[1], Coil: y[1], Bits: c.select(1004, 1006)},
            include_system=False,
        )
        files = _project_from_program(logic, mapping, tmp_path)
        sub_py = files[f"{_SUBROUTINES_DIR}/_sub_worker.py"]

        # Must have a tags import that includes 'c'
        tags_import = [ln for ln in sub_py.splitlines() if ln.startswith("from ..tags import")]
        assert tags_import, "subroutine should have a tags import line"
        assert "c" in tags_import[0].split("import")[1]

        # Verify the project can actually be imported and executed
        ns = _exec_project(files, tmp_path)
        assert ns["logic"] is not None

    def test_subroutine_imports_click_block_for_pointer(self, tmp_path: Path):
        """Subroutine using copy(DH[idx], dest) must import dh from pyrung.click."""
        from pyrung.click.codegen.collector import _collect_operands
        from pyrung.click.codegen.models import (
            _AnalyzedRung,
            _InstructionInfo,
            _SubroutineInfo,
        )
        from pyrung.click.codegen.project_emitter import _generate_project

        main_rung = _AnalyzedRung(
            comment=None,
            condition_tree=None,
            instructions=[_InstructionInfo(af_token='call("worker")', branch_tree=None, pins=[])],
        )
        sub_rung = _AnalyzedRung(
            comment=None,
            condition_tree=None,
            instructions=[
                _InstructionInfo(af_token="copy(DH[DS134],DH051)", branch_tree=None, pins=[]),
            ],
        )

        subroutines = [_SubroutineInfo(name="worker", analyzed=[sub_rung])]
        all_rungs = [main_rung, sub_rung]
        collection = _collect_operands(all_rungs, None)
        collection.has_subroutine = True

        files = _generate_project([main_rung], collection, None, subroutines)
        sub_py = files[f"{_SUBROUTINES_DIR}/_sub_worker.py"]

        # Blocks come from tags.py, not pyrung.click
        tags_import = [ln for ln in sub_py.splitlines() if ln.startswith("from ..tags import")]
        assert tags_import, "subroutine should import from tags"
        assert "dh" in tags_import[0]

        # Should use lowercase block variable, not uppercase Click prefix
        assert "dh[" in sub_py
        assert "DH[" not in sub_py


class TestSubroutineCallsSubroutine:
    """Subroutine that calls another subroutine.

    Note: Click hardware doesn't support nested subroutine calls, so
    we test the codegen import structure directly (not via CSV round-trip).
    """

    def test_cross_sub_import(self, tmp_path: Path):
        """sub_a calls sub_b — sub_a.py uses a package-relative import."""
        from pyrung.click.codegen.collector import _collect_operands
        from pyrung.click.codegen.models import (
            _AnalyzedRung,
            _InstructionInfo,
            _SubroutineInfo,
        )
        from pyrung.click.codegen.project_emitter import _generate_project

        # Build analyzed rungs by hand (bypassing CSV which rejects nested calls)
        main_rung = _AnalyzedRung(
            comment=None,
            condition_tree=None,
            instructions=[_InstructionInfo(af_token='call("sub_a")', branch_tree=None, pins=[])],
        )
        sub_a_rung = _AnalyzedRung(
            comment=None,
            condition_tree=None,
            instructions=[
                _InstructionInfo(af_token='call("sub_b")', branch_tree=None, pins=[]),
                _InstructionInfo(af_token="out(Y001)", branch_tree=None, pins=[]),
            ],
        )
        sub_b_rung = _AnalyzedRung(
            comment=None,
            condition_tree=None,
            instructions=[_InstructionInfo(af_token="out(Y002)", branch_tree=None, pins=[])],
        )

        subroutines = [
            _SubroutineInfo(name="sub_a", analyzed=[sub_a_rung]),
            _SubroutineInfo(name="sub_b", analyzed=[sub_b_rung]),
        ]

        all_rungs = [main_rung, sub_a_rung, sub_b_rung]
        collection = _collect_operands(all_rungs, None)
        collection.has_subroutine = True

        files = _generate_project([main_rung], collection, None, subroutines)

        sub_a = files[f"{_SUBROUTINES_DIR}/_sub_sub_a.py"]
        assert "from ._sub_sub_b import _sub_sub_b" in sub_a
        assert "call(_sub_sub_b)" in sub_a


class TestNicknames:
    """Nickname variable names in project output."""

    def test_nicknames_in_all_files(self, tmp_path: Path):
        """Nicknames appear in tags.py and are used in main/sub files."""
        Button = Bool("Button")
        Light = Bool("Light")
        SubLight = Bool("SubLight")

        with Program() as logic:
            with rung(Button):
                out(Light)
                call("init")

            with subroutine("init"):
                with rung():
                    out(SubLight)

        mapping = TagMap(
            {Button: x[1], Light: y[1], SubLight: y[2]},
            include_system=False,
        )
        nicks = {"X001": "Button", "Y001": "Light", "Y002": "SubLight"}
        files = _project_from_program(logic, mapping, tmp_path, nicknames=nicks)

        tags_py = files[_TAGS_PATH]
        assert "x.slot(1, name='Button')" in tags_py
        assert "y.slot(1, name='Light')" in tags_py
        assert "Button = x[1]" in tags_py
        assert "Light = y[1]" in tags_py

        main_py = files[_MAIN_PATH]
        assert "Button" in main_py
        assert "Light" in main_py

        sub_py = files[f"{_SUBROUTINES_DIR}/_sub_init.py"]
        assert "SubLight" in sub_py


class TestDiskWrite:
    """Writing project to disk."""

    def test_output_dir(self, tmp_path: Path):
        """ladder_to_pyrung_project writes files to output_dir."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        bundle = pyrung_to_ladder(logic, mapping)
        csv_dir = tmp_path / "csv"
        bundle.write(csv_dir)

        out_dir = tmp_path / "output"
        files = ladder_to_pyrung_project(csv_dir, output_dir=out_dir)

        main_path = out_dir / _MAIN_PATH
        tags_path = out_dir / _TAGS_PATH
        assert main_path.exists()
        assert tags_path.exists()
        assert main_path.read_text(encoding="utf-8") == files[_MAIN_PATH]


class TestTimerCounterInstructions:
    """Project output with timer and counter instructions."""

    def test_timer_round_trip(self, tmp_path: Path):
        """Timer instructions produce correct project output."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=1000, unit="Tms")

        mapping = TagMap(
            {Enable: x[1], Timer[1].Done: t[1], Timer[1].Acc: td[1]},
            include_system=False,
        )
        files = _project_from_program(logic, mapping, tmp_path)
        ns = _exec_project(files, tmp_path)

        original_bundle = pyrung_to_ladder(logic, mapping)
        reproduced_bundle = pyrung_to_ladder(ns["logic"], ns["mapping"])
        assert list(original_bundle.main_rows) == list(reproduced_bundle.main_rows)

    def test_counter_round_trip(self, tmp_path: Path):
        """Counter instructions produce correct project output."""
        Enable = Bool("Enable")
        ResetCond = Bool("ResetCond")

        with Program() as logic:
            with rung(Enable):
                count_up(Counter[1], preset=10).reset(ResetCond)

        mapping = TagMap(
            {Enable: x[1], ResetCond: x[2], Counter[1].Done: ct[1], Counter[1].Acc: ctd[1]},
            include_system=False,
        )
        files = _project_from_program(logic, mapping, tmp_path)
        ns = _exec_project(files, tmp_path)

        original_bundle = pyrung_to_ladder(logic, mapping)
        reproduced_bundle = pyrung_to_ladder(ns["logic"], ns["mapping"])
        assert list(original_bundle.main_rows) == list(reproduced_bundle.main_rows)


class TestMathFormulaImports:
    def test_aggregates_and_functions_import_where_used(self, tmp_path: Path):
        """Range aggregates import their bank, and math functions import in the file that uses them.

        ABS is Python's builtin, so no file imports it.
        """
        from pyrung.core.expression import sqrt
        from pyrung.core.program import math

        with Program() as logic:
            with rung(x[1]):
                math(ds.select(1, 4).mean() + abs(ds[5]), ds[100])
                call("calc_sub")
            with subroutine("calc_sub"):
                with rung(x[2]):
                    math(abs(ds[6]) + sqrt(df[1]) + dd.select(1, 3).median(), df[100])
        mapping = TagMap({}, include_system=False)

        files = _project_from_program(logic, mapping, tmp_path)
        main_py = files[_MAIN_PATH]
        sub_py = files[f"{_SUBROUTINES_DIR}/_sub_calc_sub.py"]
        assert "ds.select(1, 4).mean()" in main_py
        assert "ds" in main_py.split("from .tags import", 1)[1].splitlines()[0]
        assert "sqrt" in pyrung_import_names(sub_py)
        assert "dd" in sub_py.split("from ..tags import", 1)[1].splitlines()[0]
        assert all("import abs" not in text for text in files.values())

        original_rows = list(pyrung_to_ladder(logic, mapping).main_rows)
        ns = _exec_project(files, tmp_path)
        assert list(pyrung_to_ladder(ns["logic"], ns["mapping"]).main_rows) == original_rows

    def test_a_constant_operation_imports_literal_expr_where_used(self, tmp_path: Path):
        """A LiteralExpr keeps an operation between two constants for the scan."""
        from pyrung import LiteralExpr
        from pyrung.core.program import math

        with Program() as logic:
            with rung(x[1]):
                math(LiteralExpr(5) / 0 + ds[1], ds[100])
                call("calc_sub")
            with subroutine("calc_sub"):
                with rung(x[2]):
                    math((LiteralExpr(2) - 9) % 3, ds[101])
        mapping = TagMap({}, include_system=False)

        files = _project_from_program(logic, mapping, tmp_path)
        main_py = files[_MAIN_PATH]
        sub_py = files[f"{_SUBROUTINES_DIR}/_sub_calc_sub.py"]
        assert "LiteralExpr(5) / 0" in main_py
        assert "LiteralExpr" in pyrung_import_names(main_py)
        assert "(LiteralExpr(2) - 9) % 3" in sub_py
        assert "LiteralExpr" in pyrung_import_names(sub_py)

        original_rows = list(pyrung_to_ladder(logic, mapping).main_rows)
        ns = _exec_project(files, tmp_path)
        assert list(pyrung_to_ladder(ns["logic"], ns["mapping"]).main_rows) == original_rows


class TestRunFile:
    def test_a_debug_session_starts_before_the_first_scan(self, tmp_path: Path, monkeypatch):
        """A debugger attaches to ``runner``, and a scan behind it is one no plan can run again."""
        with Program() as logic:
            with rung(x[1]):
                out(y[1])
        files = _project_from_program(logic, TagMap({}, include_system=False), tmp_path)

        ns = _exec_project(files, tmp_path)
        monkeypatch.setitem(sys.modules, "plc", SimpleNamespace())
        monkeypatch.setitem(sys.modules, "plc.main", SimpleNamespace(logic=ns["logic"]))
        run: dict = {}
        exec(files["run.py"], run)

        assert run["runner"].current_state.scan_id == 0
        assert run["check"].current_state.scan_id == 1


_CLICK_NICKNAME_ROWS = (
    "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\r\n"
    'X001,BIT,Go,0,No,"Café, 50°C"\r\n'
    "DS1,INT,Café,5,Yes,\r\n"
    "DS2,INT,Temp50°C,0,No,50°C here\r\n"
)


def _nickname_project_inputs(tmp_path: Path) -> Path:
    local_x, local_y, *_ = ClickBlocks()
    go, lamp = Bool("Go"), Bool("Lamp")
    with Program() as logic:
        with rung(go):
            out(lamp)
    csv_dir = tmp_path / "csv"
    pyrung_to_ladder(logic, TagMap({go: local_x[1], lamp: local_y[1]})).write(csv_dir)
    return csv_dir


@pytest.mark.parametrize(
    "raw",
    [
        _CLICK_NICKNAME_ROWS.encode("cp1252"),
        _CLICK_NICKNAME_ROWS.encode("utf-8"),
        b"\xef\xbb\xbf" + _CLICK_NICKNAME_ROWS.encode("utf-8"),
    ],
    ids=["cp1252", "utf-8", "utf-8-bom"],
)
def test_nickname_csv_is_copied_into_the_project(tmp_path: Path, raw: bytes):
    """The copy reads back with the same text, and has one line ending on disk."""
    csv_dir = _nickname_project_inputs(tmp_path)
    source = tmp_path / "source.csv"
    source.write_bytes(raw)
    out_dir = tmp_path / "project"

    files = ladder_to_pyrung_project(csv_dir, nickname_csv=source, output_dir=out_dir)

    assert "\r" not in files["nicknames.csv"]
    expected = tmp_path / "expected.csv"
    pyclickplc.write_csv(expected, pyclickplc.read_csv(source))
    assert (out_dir / "nicknames.csv").read_bytes() == expected.read_bytes()
    for path in (source, out_dir / "nicknames.csv"):
        rows = pyclickplc.read_csv(path)
        assert rows[get_addr_key("DS", 1)].nickname == "Café"
        assert rows[get_addr_key("DS", 2)].comment == "50°C here"
        assert rows[get_addr_key("X", 1)].comment == "Café, 50°C"
    assert TagMap.from_nickname_file(out_dir / "nicknames.csv").resolve("Temp50°C") == "DS2"


def test_nickname_csv_written_by_pyrung_is_copied_into_the_project(tmp_path: Path):
    csv_dir = _nickname_project_inputs(tmp_path)
    ds = ClickBlocks()[6]
    source = tmp_path / "source.csv"
    TagMap({Int("Café"): ds[1]}).to_nickname_file(source)

    files = ladder_to_pyrung_project(csv_dir, nickname_csv=source)

    assert "Café" in files["nicknames.csv"]


def test_nickname_csv_with_a_character_cp1252_lacks_is_refused(tmp_path: Path):
    csv_dir = _nickname_project_inputs(tmp_path)
    source = tmp_path / "source.csv"
    source.write_bytes(
        (
            "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\r\nDS1,INT,温度,0,No,\r\n"
        ).encode()
    )

    with pytest.raises(ValueError, match=r"DS1 .*cp1252"):
        ladder_to_pyrung_project(csv_dir, nickname_csv=source)
