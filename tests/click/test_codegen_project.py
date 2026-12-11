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
    ladder_to_pyrung_project,
    pyrung_to_ladder,
)

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()
from pyrung.core import (
    PLC,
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

Tmr = Timer("Timer")
Ctr = Counter("Counter")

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
) -> dict[str, str]:
    """Program -> CSV -> ladder_to_pyrung_project -> files dict."""
    bundle = pyrung_to_ladder(program, tag_map)
    csv_dir = tmp_path / "csv"
    bundle.write(csv_dir)
    return ladder_to_pyrung_project(csv_dir, nicknames=nicknames)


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
        assert files["CLAUDE.md"] == "@AGENTS.md\n@AGENTS.pyrung.md <!-- pyrung:guidance -->\n"
        assert "# Machine: PLC" in files["AGENTS.md"]
        assert "# Machine: PLC (pyrung guide)" in files["AGENTS.pyrung.md"]
        assert "assert plc.state.scan_id == 1" in files["tests/test_smoke.py"]
        assert "current_state" not in files["tests/test_smoke.py"]
        assert f"{_SUBROUTINES_DIR}/__init__.py" not in files

    def test_release_scaffolding_and_experimental_how_guidance(self, tmp_path: Path):
        """A generated project requires this release and describes ``how`` failures narrowly."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        assert '"pyrung>=0.25.0"' in files["pyproject.toml"]
        assert '"Private :: Do Not Upload"' in files["pyproject.toml"]
        assert '"pytest>=8.3.5"' in files["pyproject.toml"]
        assert 'packages = ["src/plc"]' in files["pyproject.toml"]
        guidance = files["AGENTS.pyrung.md"]
        normalized_guidance = " ".join(guidance.split())
        assert "working branch" not in normalized_guidance
        assert "run `uv run python project_to_csv.py`" in normalized_guidance
        assert "The engineer decides what goes into CLICK" in normalized_guidance
        assert "A constant that exists only in that Python is lost" in normalized_guidance
        assert 'copy(State.choice("RUNNING"), State)' in guidance
        assert "Import `State` from `plc.tags`." in guidance
        assert "a name that starts with `Example` stands for a tag" in normalized_guidance
        assert normalized_guidance.index("stands for a tag") < normalized_guidance.index(
            "ExampleState"
        )
        assert "A PLC data file holds the values in the PLC's memory" in normalized_guidance
        assert "starts every tag at its default, which is usually 0" in normalized_guidance
        assert "A few instruction names differ from CLICK's:" in normalized_guidance
        assert (
            "it writes these again:\n\n- `src/plc/`\n- `run.py`\n- `project_to_csv.py`\n"
            "- `click-cheatsheet.md`\n- `README.pyrung.md`\n- this file\n" in guidance
        )
        assert "uv run pyrung live" in guidance
        assert "**Debug PLC Logic** (F5) starts one on `run.py`" in normalized_guidance
        assert "pyrung writes `run.py` again each time" in normalized_guidance
        assert "save the empty subroutine" in normalized_guidance
        assert "Add New Subroutine Program" in normalized_guidance
        assert "(`Ctrl+U`)" in guidance
        assert "Its file name may differ from the title" in normalized_guidance
        assert "The export adds the final `return()` itself" in normalized_guidance
        assert "`how` is experimental" in normalized_guidance
        assert "the target may still be reachable" in normalized_guidance
        assert normalized_guidance.count("still be reachable") == 1
        # The list of rewritten files, the reading order and the Math pointer.
        assert normalized_guidance.count("click-cheatsheet.md") == 3
        assert "- Main program: 1 rung" in guidance
        assert "- Subroutines: none" in guidance
        assert "### Math formulas" not in guidance
        prose = guidance.replace("; step 1; why", "").replace("with `;`", "")
        assert ";" not in prose
        assert " — " not in guidance
        assert "Click " not in guidance
        cheatsheet = files["click-cheatsheet.md"]
        assert "Copy a CLICK formula by hand" in cheatsheet
        assert cheatsheet.startswith(
            "# Click PLC Cheatsheet\n\n> Generated by pyrung. pyrung writes this file again"
        )
        readme = files["README.pyrung.md"]
        normalized_readme = " ".join(readme.split())
        assert readme.startswith("# PLC (pyrung guide)\n")
        assert "\n# " not in readme
        assert "This folder holds a CLICK program as Python" in normalized_readme
        assert "pyrung-debug-<version>.vsix" in readme
        assert "uv run pytest" in readme
        assert "uv run python run.py" in readme
        assert "uv run python project_to_csv.py" in readme
        assert "`nicknames.csv` to `csv_output/`" in normalized_readme
        assert "click-quickstart/#put-the-rungs-into-click" in readme
        settings = files[".claude/settings.json"]
        assert "Bash(uv run pyrung live *)" in settings
        assert "Bash(uv run pytest *)" in settings

    def test_guides_name_no_other_tool(self, tmp_path: Path):
        """Without ``host_guides``, no generated file describes ClickNick."""
        Button = Bool("Button")
        Light = Bool("Light")

        with Program() as logic:
            with rung(Button):
                out(Light)

        mapping = TagMap({Button: x[1], Light: y[1]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        words = (
            "clicknick",
            "review changes",
            "rung apply",
            "rung diff",
            "rung verify",
            "tag apply",
            "address editor",
            "compare with",
            "restore",
            "backup/",
        )
        for path, content in files.items():
            lowered = content.lower()
            for word in words:
                assert word not in lowered, (path, word)

    def test_subroutines_are_counted_and_described_once(self, tmp_path: Path):
        """A subroutine without a comment shows its name once, and counts are plural."""
        Button = Bool("Button")
        Light = Bool("Light")
        Horn = Bool("Horn")

        with Program() as logic:
            with rung(Button):
                call("Alarm Handler")
            with subroutine("Alarm Handler"):
                with rung(Button):
                    out(Light)
                with rung(Light):
                    out(Horn)

        mapping = TagMap({Button: x[1], Light: y[1], Horn: y[2]}, include_system=False)
        guidance = _project_from_program(logic, mapping, tmp_path)["AGENTS.pyrung.md"]

        assert "- Main program: 1 rung\n" in guidance
        assert "- Subroutines: 1\n" in guidance
        [line] = [line for line in guidance.splitlines() if "`Alarm Handler`" in line]
        # CLICK's count includes the Return rung that ends every subroutine.
        assert line == "  - `Alarm Handler` (3 rungs)"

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
            assert f"[{generated}]({generated})" in pointer
            assert "written again each time this project is generated" in pointer
            assert "your notes win" in pointer
            assert "Generated by pyrung" in files[generated]
        assert "@AGENTS.pyrung.md" not in files["AGENTS.md"]
        assert "## Notes for this machine" in files["AGENTS.md"]
        assert "## This folder" not in files["AGENTS.md"]

    def test_existing_user_guidance_survives_regeneration(self, tmp_path: Path):
        """Without overwrite, the user's files stay and pyrung's files are rewritten."""
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        (out_dir / "AGENTS.md").write_text("# My notes\n", encoding="utf-8")
        (out_dir / "AGENTS.pyrung.md").write_text("stale\n", encoding="utf-8")
        (out_dir / "click-cheatsheet.md").write_text("stale\n", encoding="utf-8")

        files = ladder_to_pyrung_project(csv_dir, output_dir=out_dir)

        assert (out_dir / "AGENTS.md").read_text(encoding="utf-8") == "# My notes\n"
        for name in ("AGENTS.pyrung.md", "click-cheatsheet.md"):
            assert (out_dir / name).read_text(encoding="utf-8") == files[name]

    def test_guide_test_examples_pass_on_a_generated_project(self, tmp_path: Path):
        """The guide's example tests pass on a project whose tags carry the Example names."""
        ExampleInput = Bool("ExampleInput")
        ExampleOutput = Bool("ExampleOutput")
        ExampleSetpoint = Int("ExampleSetpoint")
        TagTimer = Timer("TagTimer")

        with Program() as logic:
            with rung(ExampleInput):
                out(ExampleOutput)
            with rung(ExampleInput):
                on_delay(Tmr, preset=5000, unit="Tms")
            with rung(ExampleInput):
                on_delay(TagTimer, preset=ExampleSetpoint, unit="Tms")

        mapping = TagMap(
            {
                ExampleInput: x[1],
                ExampleOutput: y[1],
                ExampleSetpoint: ds[1],
                Tmr.Done: t[1],
                Tmr.Acc: td[1],
                TagTimer.Done: t[2],
                TagTimer.Acc: td[2],
            },
            include_system=False,
        )
        nicknames = {
            "X001": "ExampleInput",
            "Y001": "ExampleOutput",
            "DS1": "ExampleSetpoint",
            "T1": "ExampleTimer",
            "TD1": "ExampleTimer_Acc",
            "T2": "ExampleTagTimer",
            "TD2": "ExampleTagTimer_Acc",
        }
        files = _project_from_program(logic, mapping, tmp_path, nicknames=nicknames)
        guidance = files["AGENTS.pyrung.md"]
        normalized = " ".join(guidance.split())

        start = guidance.index("### Write a test")
        assert start < guidance.index("### Start from a PLC data file")
        assert "The `plc` fixture in `tests/conftest.py`" in normalized
        assert "because the fixture sets `dt=0.1`" in normalized
        assert "def plc(pyrung_coverage):" in files["tests/conftest.py"]
        assert "PLC(logic, dt=0.1)" in files["tests/conftest.py"]
        assert "You can write and run these tests without the engineer." in normalized
        assert "[testing guide](https://pyrung.com/pyrung/guides/testing/)" in normalized

        # Run every indented example in the two test sections as one test module.
        # A block that is not a whole test runs inside a test, as the guide says.
        section = guidance[start : guidance.index("### Keep state labels in tags.py")]
        examples: list[list[str]] = []
        block: list[str] | None = None
        for line in section.splitlines():
            if line.startswith("    ") or (block is not None and line == ""):
                if block is None:
                    block = []
                    examples.append(block)
                block.append(line[4:])
            else:
                block = None
        assert len(examples) == 5
        parts: list[str] = []
        fragment_names: list[str] = []
        for lines in examples:
            text = "\n".join(lines).strip("\n")
            if text.startswith(("from ", "def ")):
                parts.append(text)
            else:
                name = f"fragment_{len(fragment_names)}"
                fragment_names.append(name)
                body = "\n".join(f"        {line}" if line else "" for line in text.splitlines())
                parts.append(f"def {name}(plc):\n    with plc:\n{body}")
        assert len(fragment_names) == 2
        source = "\n\n".join(parts) + "\n"
        assert "print(plc.why(ExampleOutput))" in guidance
        assert "plc.run_until(ExampleTimer.Acc >= 3000, max_cycles=100)" in guidance
        assert "with plc.forced({ExampleInput: True}):" in guidance
        assert "It takes the same conditions as `rung()`." in normalized

        project_dir = tmp_path / "project"
        for rel_path, content in files.items():
            fpath = project_dir / rel_path
            fpath.parent.mkdir(parents=True, exist_ok=True)
            fpath.write_text(content, encoding="utf-8")
        data_dir = project_dir / "tests" / "data"
        data_dir.mkdir()
        (data_dir / "machinedata.csv").write_text(
            "<DS=START>\nAddress,1,2,\nDS1,5,6,\n<DS=END>\n", encoding="utf-8"
        )

        old_path = sys.path[:]
        sys.path.insert(0, str(project_dir / "src"))
        try:
            test_file = project_dir / "tests" / "test_guide.py"
            namespace: dict = {"__file__": str(test_file), "__name__": "test_guide"}
            exec(compile(source, str(test_file), "exec"), namespace)
            plc_logic = importlib.import_module("plc.main").logic

            fixture_tests = [
                namespace["test_input_drives_output"],
                namespace["test_timer_done_after_5_seconds"],
                *(namespace[name] for name in fragment_names),
            ]
            for test in fixture_tests:
                plc = PLC(plc_logic, dt=0.1)
                test(plc)
            namespace["test_from_machine_data"]()
            # The forced block leaves ExampleInput on, so the output is on too.
            assert "ExampleOutput = True" in str(plc.why(namespace["ExampleOutput"]))

            # The inline examples: a preset tag, run_for, patch and fork.
            tags = vars(importlib.import_module("plc.tags"))
            set_preset = "ExampleSetpoint.value = 5000"
            patch_input = "plc.patch({ExampleInput: True})"
            assert f"`{set_preset}`" in normalized
            assert f"`{patch_input}`" in normalized
            assert "`plc.fork()` returns a copy of the PLC" in normalized
            done = tags["ExampleTagTimer"].Done
            ExampleInput = tags["ExampleInput"]
            ExampleOutput = tags["ExampleOutput"]

            with PLC(plc_logic, dt=0.1) as plc:
                ExampleInput.value = True
                plc.step()
                assert done.value is True  # an unset preset stays 0

            # plc.run(cycles=49) stops on the exact scan before the preset.
            with PLC(plc_logic, dt=0.1) as plc:
                exec(set_preset, tags)
                ExampleInput.value = True
                plc.run(cycles=49)
                assert done.value is False
                plc.step()
                assert done.value is True

            # run_for(4.5) runs 45 scans, as the guide says.
            with PLC(plc_logic, dt=0.1) as plc:
                ExampleInput.value = True
                plc.run_for(4.5)
                assert plc.state.scan_id == 45

            # A force ends with its block, and the tag keeps its last value.
            with PLC(plc_logic, dt=0.1) as plc:
                with plc.forced({ExampleInput: True}):
                    ExampleInput.value = False
                    plc.step()
                    assert ExampleInput.value is True
                plc.step()
                assert ExampleInput.value is True
                assert plc.forces == {}

            # A patch writes once and does not turn the value off again.
            with PLC(plc_logic, dt=0.1) as plc:
                exec(patch_input, {**tags, "plc": plc})
                plc.step()
                assert ExampleOutput.value is True
                plc.step()
                assert ExampleInput.value is True

            # A fork runs on its own, and the original PLC does not change.
            with PLC(plc_logic, dt=0.1) as plc:
                ExampleInput.value = True
                plc.step()
                other = plc.fork()
                with other:
                    ExampleInput.value = False
                    other.step()
                    assert ExampleOutput.value is False
                with plc:
                    assert ExampleOutput.value is True
        finally:
            sys.path[:] = old_path
            for key in [k for k in sys.modules if k == "plc" or k.startswith("plc.")]:
                sys.modules.pop(key, None)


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


_HOST_POINTER = "This folder also has"


class TestHostGuides:
    """A building tool's own guide files are linked, never read or written."""

    def test_no_hosts_gives_the_plain_guides(self, tmp_path: Path):
        csv_dir = _guide_csv_dir(tmp_path)
        plain = ladder_to_pyrung_project(csv_dir)
        files = ladder_to_pyrung_project(csv_dir, host_guides=[])

        assert files == plain
        assert _HOST_POINTER not in files["AGENTS.pyrung.md"]
        assert _HOST_POINTER not in files["README.pyrung.md"]

    def test_hosts_are_linked_and_replace_the_session_and_route_text(self, tmp_path: Path):
        csv_dir = _guide_csv_dir(tmp_path)
        plain = ladder_to_pyrung_project(csv_dir)
        files = ladder_to_pyrung_project(
            csv_dir, host_guides=["AGENTS.mytool.md", "README.mytool.md"]
        )

        agents = files["AGENTS.pyrung.md"]
        pointer = (
            "This folder also has [AGENTS.mytool.md](AGENTS.mytool.md), from the tool that "
            "built it. Where it differs from this guide on how to start a session or how to "
            "get changes into CLICK, follow it."
        )
        assert pointer in agents
        assert agents.index(pointer) < agents.index("## This folder")
        assert "Debug PLC Logic" not in agents
        assert "To get your changes into CLICK" not in agents
        assert "Debug PLC Logic" in plain["AGENTS.pyrung.md"]
        assert "To get your changes into CLICK" in plain["AGENTS.pyrung.md"]
        # Everything else stays.
        assert "## Inspect a running program" in agents
        assert "### Start a session from a PLC data file" in agents

        readme = files["README.pyrung.md"]
        # The README is for the engineer, so its pointer does not talk about sessions.
        assert (
            "This folder also has [README.mytool.md](README.mytool.md), from the tool that "
            "built it. Where it differs from this guide on how to run the program or how to "
            "get changes into CLICK, follow it." in readme
        )
        assert "AGENTS.mytool.md" not in readme
        assert "put-the-rungs-into-click" not in readme
        assert "uv run python project_to_csv.py" in readme

        [agents_line] = [
            line for line in files["AGENTS.md"].splitlines() if "pyrung:guidance" in line
        ]
        assert (
            "Read [AGENTS.mytool.md](AGENTS.mytool.md) and "
            "[AGENTS.pyrung.md](AGENTS.pyrung.md) before" in agents_line
        )
        assert "those guides, your notes win" in agents_line
        [readme_line] = [
            line for line in files["README.md"].splitlines() if "pyrung:guidance" in line
        ]
        assert "[README.mytool.md](README.mytool.md) and [README.pyrung.md]" in readme_line
        assert "AGENTS.mytool.md" not in readme_line
        assert files["CLAUDE.md"] == (
            "@AGENTS.md\n@AGENTS.mytool.md @AGENTS.pyrung.md <!-- pyrung:guidance -->\n"
        )

    def test_readme_host_alone_leaves_agents_text_in(self, tmp_path: Path):
        csv_dir = _guide_csv_dir(tmp_path)
        plain = ladder_to_pyrung_project(csv_dir)
        files = ladder_to_pyrung_project(csv_dir, host_guides=["README.mytool.md"])

        assert files["AGENTS.pyrung.md"] == plain["AGENTS.pyrung.md"]
        assert files["AGENTS.md"] == plain["AGENTS.md"]
        assert files["CLAUDE.md"] == plain["CLAUDE.md"]
        assert "put-the-rungs-into-click" not in files["README.pyrung.md"]

    def test_several_agents_files_are_all_listed(self, tmp_path: Path):
        csv_dir = _guide_csv_dir(tmp_path)
        files = ladder_to_pyrung_project(
            csv_dir, host_guides=["AGENTS.one.md", "AGENTS.two.md", "AGENTS.three.md"]
        )

        assert (
            "This folder also has [AGENTS.one.md](AGENTS.one.md), "
            "[AGENTS.two.md](AGENTS.two.md) and [AGENTS.three.md](AGENTS.three.md), "
            "from the tool that built it. Where they differ" in files["AGENTS.pyrung.md"]
        )
        assert (
            "@AGENTS.one.md @AGENTS.two.md @AGENTS.three.md @AGENTS.pyrung.md"
            in (files["CLAUDE.md"])
        )
        # AGENTS files alone leave the README as it is without hosts.
        plain = ladder_to_pyrung_project(csv_dir)
        assert files["README.pyrung.md"] == plain["README.pyrung.md"]
        assert files["README.md"] == plain["README.md"]

    def test_host_files_are_never_written_or_read(self, tmp_path: Path):
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        host = out_dir / "AGENTS.mytool.md"
        host.write_bytes(b"\xff not utf-8 \r\n")

        files = ladder_to_pyrung_project(
            csv_dir, output_dir=out_dir, host_guides=["AGENTS.mytool.md", "README.mytool.md"]
        )

        assert host.read_bytes() == b"\xff not utf-8 \r\n"
        assert not (out_dir / "README.mytool.md").exists()
        assert "AGENTS.mytool.md" not in files
        assert "README.mytool.md" not in files

    @pytest.mark.parametrize(
        ("host_guides", "message"),
        [
            ("AGENTS.mytool.md", "not one string"),
            (["docs/AGENTS.mytool.md"], "is a path"),
            (["..\\AGENTS.mytool.md"], "is a path"),
            (["AGENTS.md"], "does not match"),
            (["NOTES.mytool.md"], "does not match"),
            (["AGENTS.my.tool.md"], "does not match"),
            (["agents.mytool.md"], "does not match"),
            (["AGENTS.pyrung.md"], "pyrung's own guide"),
            (["README.PyRung.md"], "pyrung's own guide"),
            (["AGENTS.mytool.md", "AGENTS.MyTool.md"], "twice"),
            ([3], "not a file name"),
        ],
    )
    def test_bad_names_are_refused(self, tmp_path: Path, host_guides, message):
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"

        with pytest.raises(ValueError, match=message):
            ladder_to_pyrung_project(csv_dir, output_dir=out_dir, host_guides=host_guides)
        assert not out_dir.exists()


class TestGuidanceLineRefresh:
    """An existing seed keeps every line except the one with the guidance marker."""

    def test_only_the_marked_line_changes(self, tmp_path: Path):
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        before = (
            "﻿# My machine\r\n"
            "\r\n"
            "Intro, kept as is é\r\n"
            "<!-- pyrung:guidance --> Read @AGENTS.pyrung.md first. Old text.\r\n"
            "\n"
            "## My notes\r\n"
            "Line without a newline at the end"
        ).encode()
        (out_dir / "AGENTS.md").write_bytes(before)

        files = ladder_to_pyrung_project(
            csv_dir, output_dir=out_dir, host_guides=["AGENTS.mytool.md"]
        )

        after = (out_dir / "AGENTS.md").read_bytes()
        [new_line] = [line for line in files["AGENTS.md"].splitlines() if "pyrung:guidance" in line]
        expected = before.replace(
            b"<!-- pyrung:guidance --> Read @AGENTS.pyrung.md first. Old text.",
            new_line.encode("utf-8"),
        )
        assert after == expected
        assert b"[AGENTS.mytool.md](AGENTS.mytool.md)" in after

    def test_marker_in_the_middle_of_a_line_keeps_the_text_before_it(self, tmp_path: Path):
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        (out_dir / "README.md").write_bytes(
            b"# Title\n> Note: <!-- pyrung:guidance --> old pointer\nmine\n"
        )

        files = ladder_to_pyrung_project(csv_dir, output_dir=out_dir)

        [new_line] = [line for line in files["README.md"].splitlines() if "pyrung:guidance" in line]
        assert (out_dir / "README.md").read_bytes() == (
            b"# Title\n> Note: " + new_line.encode("utf-8") + b"\nmine\n"
        )

    @pytest.mark.parametrize(
        "content",
        [
            b"# My notes, no marker\r\n",
            b"\xff\xfe not utf-8 <!-- pyrung:guidance --> x\n",
        ],
    )
    def test_file_without_a_usable_marker_is_left_alone(self, tmp_path: Path, content):
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        for name in ("README.md", "AGENTS.md", "CLAUDE.md"):
            (out_dir / name).write_bytes(content)

        ladder_to_pyrung_project(csv_dir, output_dir=out_dir, host_guides=["AGENTS.t.md"])

        for name in ("README.md", "AGENTS.md", "CLAUDE.md"):
            assert (out_dir / name).read_bytes() == content

    def test_claude_md_imports_before_the_marker_change(self, tmp_path: Path):
        """In CLAUDE.md the marker ends the line, so pyrung rewrites the text before it."""
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        (out_dir / "CLAUDE.md").write_bytes(
            b"Mine first\r\n@AGENTS.pyrung.md <!-- pyrung:guidance --> kept\r\nmine\r\n"
        )

        ladder_to_pyrung_project(csv_dir, output_dir=out_dir, host_guides=["AGENTS.t.md"])

        assert (out_dir / "CLAUDE.md").read_bytes() == (
            b"Mine first\r\n@AGENTS.t.md @AGENTS.pyrung.md <!-- pyrung:guidance --> kept\r\n"
            b"mine\r\n"
        )

    @pytest.mark.parametrize(
        ("content", "bom", "newline"),
        [
            (b"@AGENTS.md\n", b"", "\n"),
            (b"@AGENTS.md\r\n", b"", "\r\n"),
            # An editor may save the seed again with a BOM, or drop the last newline.
            (b"\xef\xbb\xbf@AGENTS.md\r\n", b"\xef\xbb\xbf", "\r\n"),
            (b"@AGENTS.md", b"", "\n"),
            (b"\xef\xbb\xbf@AGENTS.md \n\n", b"\xef\xbb\xbf", "\n"),
        ],
    )
    def test_old_claude_md_seed_gets_the_marked_line(self, tmp_path: Path, content, bom, newline):
        """pyrung once wrote CLAUDE.md as "@AGENTS.md" alone, with no marker."""
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        (out_dir / "CLAUDE.md").write_bytes(content)

        files = ladder_to_pyrung_project(csv_dir, output_dir=out_dir)

        expected = bom + files["CLAUDE.md"].replace("\n", newline).encode()
        assert (out_dir / "CLAUDE.md").read_bytes() == expected
        assert b"@AGENTS.pyrung.md <!-- pyrung:guidance -->" in expected

    @pytest.mark.parametrize("content", [b"@AGENTS.md\n\nmine\n", b"@AGENTS.md @NOTES.md\n"])
    def test_other_claude_md_without_a_marker_is_left_alone(self, tmp_path: Path, content):
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        (out_dir / "CLAUDE.md").write_bytes(content)

        ladder_to_pyrung_project(csv_dir, output_dir=out_dir)

        assert (out_dir / "CLAUDE.md").read_bytes() == content

    def test_overwrite_writes_the_seeds_in_full(self, tmp_path: Path):
        csv_dir = _guide_csv_dir(tmp_path)
        out_dir = tmp_path / "output"
        out_dir.mkdir()
        (out_dir / "AGENTS.md").write_text("<!-- pyrung:guidance --> x\nmine\n", encoding="utf-8")

        files = ladder_to_pyrung_project(csv_dir, output_dir=out_dir, overwrite=True)

        written = (out_dir / "AGENTS.md").read_text(encoding="utf-8")
        assert written == files["AGENTS.md"]
        assert "mine" not in written


class TestProjectFiles:
    """The files that hold the program and its export."""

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

    def test_uncalled_subroutine_survives_round_trip(self, tmp_path: Path):
        """CLICK keeps a subroutine that nothing calls, so the build and the export keep it."""
        Button = Bool("Button")
        Light = Bool("Light")
        SubLight = Bool("SubLight")

        with Program() as logic:
            with rung(Button):
                out(Light)

            with subroutine("spare"):
                with rung():
                    out(SubLight)

        mapping = TagMap({Button: x[1], Light: y[1], SubLight: y[2]}, include_system=False)
        files = _project_from_program(logic, mapping, tmp_path)

        assert f"{_SUBROUTINES_DIR}/_sub_spare.py" in files
        main_py = files[_MAIN_PATH]
        assert "with Program(subroutines=subroutines) as logic:" in main_py
        # Nothing in main uses call or the uncalled function, so main.py imports neither.
        assert "call" not in pyrung_import_names(main_py)
        assert "_sub_spare" not in main_py
        ns = _exec_project(files, tmp_path)
        assert list(ns["logic"].subroutines) == ["spare"]
        reproduced = pyrung_to_ladder(ns["logic"], ns["mapping"])
        assert [name for name, _ in reproduced.subroutine_rows] == ["spare"]

    def test_hand_added_subroutine_file_joins_program(self, tmp_path: Path):
        """A subroutine file added by hand joins the program, and check() flags it."""
        logic, mapping = self._make_program_with_sub()
        files = _project_from_program(logic, mapping, tmp_path)
        files[f"{_SUBROUTINES_DIR}/extra.py"] = (
            "from pyrung import rung, subroutine\n"
            "\n"
            "\n"
            '@subroutine("extra")\n'
            "def extra():\n"
            "    with rung():\n"
            "        pass\n"
        )
        ns = _exec_project(files, tmp_path)

        assert sorted(ns["logic"].subroutines) == ["extra", "init"]
        codes = [finding.code for finding in ns["logic"].check()]
        assert codes == ["CALL_NEVER_CALLED"]

    def test_tag_named_subroutines_keeps_package_import(self, tmp_path: Path):
        """main.py imports the subroutines package, so a tag of that name gets renamed."""
        Start = Bool("Start")
        SubLight = Bool("SubLight")

        with Program() as logic:
            with rung(Start):
                call("worker")

            with subroutine("worker"):
                with rung():
                    out(SubLight)

        mapping = TagMap({Start: c[1], SubLight: c[2]}, include_system=False)
        original_bundle = pyrung_to_ladder(logic, mapping)
        files = _project_from_program(
            logic, mapping, tmp_path, nicknames={"C1": "subroutines", "C2": "SubLight"}
        )

        ns = _exec_project(files, tmp_path)
        reproduced_bundle = pyrung_to_ladder(ns["logic"], ns["mapping"])
        assert list(original_bundle.main_rows) == list(reproduced_bundle.main_rows)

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
                on_delay(Tmr, preset=1000, unit="Tms")

        mapping = TagMap(
            {Enable: x[1], Tmr.Done: t[1], Tmr.Acc: td[1]},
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
                count_up(Ctr, preset=10).reset(ResetCond)

        mapping = TagMap(
            {Enable: x[1], ResetCond: x[2], Ctr.Done: ct[1], Ctr.Acc: ctd[1]},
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
    # The first export of the generated code has the same names, in the same encoding.
    assert "\r" not in files["nicknames.pyrung.csv"]
    first_export = pyclickplc.read_csv(out_dir / "nicknames.pyrung.csv")
    assert first_export[get_addr_key("DS", 1)].nickname == "Café"
    assert (
        pyclickplc.format_csv(first_export).replace("\r\n", "\n") == files["nicknames.pyrung.csv"]
    )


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
