"""An imported retentive row starts at the zero of its type, as a CLICK does.

A CLICK keeps the Initial Value of a retentive row in the project but never loads it. So
simulation, the static value facts and generated code start such a tag at zero. The tag map's
export still writes the stored value.
"""

from __future__ import annotations

from pathlib import Path

import pyclickplc
import pytest
from pyclickplc.addresses import get_addr_key

from pyrung.circuitpy import P1AM, generate_circuitpy
from pyrung.click import TagMap
from pyrung.core import PLC, Int, Program, copy, rung
from pyrung.core.analysis.pdg import build_program_graph
from pyrung.core.analysis.prove.classify import _collect_structural_domains
from pyrung.core.analysis.prove.passes import _collect_all_exprs
from pyrung.core.compiled_plc import CompiledPLC
from tests.circuitpy.test_codegen import _context_for_program, _run_single_scan_source
from tests.circuitpy.test_system_points import _StubBase
from tests.click.test_codegen_retentive import _import

HEADER = "Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\n"
ROWS = (
    "DS1,INT,Count,7,Yes,\n"
    "DS2,INT,Setpoint,5,No,\n"
    "DS10,INT,Rec1,4,Yes,<Rec:block>\n"
    "DS11,INT,Rec2,9,Yes,</Rec:block>\n"
)


@pytest.fixture
def mapping(tmp_path: Path) -> TagMap:
    path = tmp_path / "nicknames.csv"
    path.write_text(HEADER + ROWS, encoding="utf-8")
    return TagMap.from_nickname_file(path)


def _program(mapping: TagMap) -> Program:
    """Copy Count, Rec2 and Setpoint into the tags A, B and C."""
    tags = {entry.logical.name: entry.logical for entry in mapping.tags()}
    rec = mapping.blocks()[0].logical
    with Program(strict=False) as logic:
        with rung():
            copy(tags["Count"], Int("A"))
            copy(rec[2], Int("B"))
            copy(tags["Setpoint"], Int("C"))
    return logic


def test_the_import_gives_a_retentive_row_the_type_zero(mapping: TagMap) -> None:
    defaults = {entry.logical.name: entry.logical.default for entry in mapping.tags()}
    rec = mapping.blocks()[0].logical
    assert defaults == {"Count": 0, "Setpoint": 5}
    assert (rec[1].default, rec[2].default) == (0, 0)


@pytest.mark.parametrize("engine", [PLC, CompiledPLC])
def test_simulation_starts_a_retentive_tag_at_zero(mapping: TagMap, engine) -> None:
    plc = engine(_program(mapping), dt=0.01)
    plc.step()
    assert [plc.current_state.tags.get(name) for name in "ABC"] == [0, 0, 5]


def test_static_facts_read_a_retentive_tag_as_zero(mapping: TagMap) -> None:
    logic = _program(mapping)
    graph = build_program_graph(logic)
    domains = _collect_structural_domains(logic, graph, _collect_all_exprs(logic, graph))
    assert (domains["A"], domains["B"], domains["C"]) == ((0,), (0,), (5,))


def test_circuitpy_code_starts_a_retentive_tag_at_zero(mapping: TagMap, monkeypatch) -> None:
    logic = _program(mapping)
    hw = P1AM()
    hw.slot(1, "P1-08SIM")
    result = generate_circuitpy(logic, hw, target_scan_ms=1.0, runstop=None)
    namespace = _run_single_scan_source(
        result.code, monkeypatch, _StubBase(), runtime_source=result.runtime, scans=1
    )
    context = _context_for_program(logic, hw)
    values = [eval(context.symbol_for_tag(Int(name)), {}, namespace) for name in "ABC"]
    assert values == [0, 0, 5]


@pytest.mark.parametrize("export", ["single", "project"])
def test_generated_click_code_gives_a_retentive_row_the_type_zero(
    tmp_path: Path, export: str
) -> None:
    rows = [("DS1", "Count", True, "", "7"), ("DS2", "Setpoint", False, "", "5")]
    code, namespace, _ = _import(tmp_path, export, rows)
    assert "default=7" not in code
    assert (namespace["ds"][1].default, namespace["ds"][2].default) == (0, 5)


def test_the_tag_map_export_writes_the_stored_value(mapping: TagMap, tmp_path: Path) -> None:
    exported = tmp_path / "exported.csv"
    mapping.to_nickname_file(exported)
    rows = pyclickplc.read_csv(exported)
    values = {
        address: rows[get_addr_key("DS", address)].initial_value for address in (1, 2, 10, 11)
    }
    assert values == {1: "7", 2: "5", 10: "4", 11: "9"}


def test_the_export_writes_a_value_that_the_user_changed(mapping: TagMap, tmp_path: Path) -> None:
    """A tag that is no longer retentive exports its own default, not the stored value."""
    rec = mapping.blocks()[0].logical
    rec.slot(1, retentive=False, default=3)
    exported = tmp_path / "exported.csv"
    mapping.to_nickname_file(exported)
    row = pyclickplc.read_csv(exported)[get_addr_key("DS", 10)]
    assert (row.retentive, row.initial_value) == (False, "3")
