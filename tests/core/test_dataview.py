"""Tests for the DataView chainable query API."""

from __future__ import annotations

import importlib
import sys

import pytest

from pyrung.core import (
    UDT,
    Bool,
    Field,
    InputBlock,
    Int,
    NamedArray,
    OutputBlock,
    Physical,
    Program,
    Real,
    TagType,
    auto,
    branch,
    build_program_graph,
    call,
    copy,
    forloop,
    latch,
    math,
    out,
    return_early,
    rung,
    subroutine,
    system,
    toggle,
)
from pyrung.core.analysis import TagRole
from pyrung.core.analysis.dataview import DataView, TagDetail, TagNameMatcher

# ------------------------------------------------------------------
# TagNameMatcher unit tests
# ------------------------------------------------------------------


class TestWordSplitting:
    def test_camel_case(self) -> None:
        assert TagNameMatcher._split_words("ConveyorMotor") == ["Conveyor", "Motor"]

    def test_underscore_separator(self) -> None:
        assert TagNameMatcher._split_words("Start_Button") == ["Start", "Button"]

    def test_single_char_words_dropped(self) -> None:
        # "A" is only 1 char, dropped by len > 1 filter
        assert TagNameMatcher._split_words("Bin_A_Sensor") == ["Bin", "Sensor"]

    def test_all_lowercase(self) -> None:
        assert TagNameMatcher._split_words("parsevalue") == ["parsevalue"]

    def test_mixed(self) -> None:
        assert TagNameMatcher._split_words("parseDataValue") == ["parse", "Data", "Value"]


class TestAbbreviations:
    def test_consonants_conveyor(self) -> None:
        assert TagNameMatcher._consonants_abbr("conveyor") == "cnvyr"

    def test_consonants_command(self) -> None:
        assert TagNameMatcher._consonants_abbr("command") == "cmnd"

    def test_consonants_control(self) -> None:
        assert TagNameMatcher._consonants_abbr("control") == "cntrl"

    def test_reduced_conveyor(self) -> None:
        # n dropped (first consonant after vowel 'o', next 'v' is consonant)
        assert TagNameMatcher._reduced_consonants_abbr("conveyor") == "cvyr"

    def test_reduced_control(self) -> None:
        assert TagNameMatcher._reduced_consonants_abbr("control") == "ctrl"

    def test_reduced_command(self) -> None:
        assert TagNameMatcher._reduced_consonants_abbr("command") == "cmd"

    def test_special_case_same_letter(self) -> None:
        assert TagNameMatcher._special_case("YYYY") == "YYYY"

    def test_special_case_short(self) -> None:
        assert TagNameMatcher._special_case("AB") == "ab"

    def test_special_case_all_consonants(self) -> None:
        assert TagNameMatcher._special_case("XML") == "xml"

    def test_special_case_normal_returns_none(self) -> None:
        assert TagNameMatcher._special_case("Alarm") is None

    def test_abbreviations_pipeline(self) -> None:
        abbrs = TagNameMatcher._abbreviations("conveyor")
        assert "cnvyr" in abbrs
        assert "cvyr" in abbrs


# ------------------------------------------------------------------
# Fixtures
# ------------------------------------------------------------------


@pytest.fixture
def conveyor_graph(monkeypatch):
    module_name = "examples.click_conveyor"
    monkeypatch.setenv("PYRUNG_DAP_ACTIVE", "1")
    sys.modules.pop(module_name, None)
    module = importlib.import_module(module_name)
    return build_program_graph(module.logic)


@pytest.fixture
def dv(conveyor_graph):
    return DataView.from_graph(conveyor_graph)


# ------------------------------------------------------------------
# Role filter tests
# ------------------------------------------------------------------


class TestRoleFilters:
    def test_inputs_contains_buttons(self, dv) -> None:
        inputs = dv.inputs()
        assert "StartBtn" in inputs
        assert "StopCircuitOK" in inputs
        assert "EntrySensor" in inputs

    def test_inputs_excludes_non_inputs(self, dv) -> None:
        inputs = dv.inputs()
        assert "Running" not in inputs
        assert "ConveyorMotor" not in inputs

    def test_pivots_includes_running(self, dv) -> None:
        pivots = dv.pivots()
        assert "Running" in pivots

    def test_pivots_includes_state(self, dv) -> None:
        pivots = dv.pivots()
        assert "State" in pivots

    def test_terminals_includes_outputs(self, dv) -> None:
        terminals = dv.terminals()
        assert "ConveyorMotor" in terminals
        assert "StatusLight" in terminals

    def test_mutually_exclusive_roles(self, dv) -> None:
        assert len(dv.pivots().terminals()) == 0


# ------------------------------------------------------------------
# Physicality filter tests
# ------------------------------------------------------------------


class TestPhysicalityFilters:
    def test_physical_io_with_blocks(self) -> None:
        x = InputBlock("X", TagType.BOOL, 1, 2)
        y = OutputBlock("Y", TagType.BOOL, 1, 1)
        relay = Bool("Relay")

        with Program() as prog:
            with rung(x[1]):
                latch(relay)
            with rung(relay):
                out(y[1])

        dv = DataView.from_graph(build_program_graph(prog))
        assert "X1" in dv.physical_inputs()
        assert "Y1" in dv.physical_outputs()
        assert "X1" not in dv.internal()
        assert "Y1" not in dv.internal()
        assert "Relay" in dv.internal()

    def test_standalone_tags_not_physical(self, dv) -> None:
        # click_conveyor uses standalone Bool tags, not InputBlock/OutputBlock
        assert len(dv.physical_inputs()) == 0
        assert len(dv.physical_outputs()) == 0
        assert len(dv.internal()) == len(dv)


# ------------------------------------------------------------------
# Name matching tests
# ------------------------------------------------------------------


class TestContains:
    def test_contains_btn_abbreviation(self, dv) -> None:
        result = dv.contains("btn")
        assert "StartBtn" in result
        assert "DiverterBtn" in result
        assert "StopCircuitOK" not in result

    def test_contains_stop_circuit(self, dv) -> None:
        result = dv.contains("stop")
        assert "StopCircuitOK" in result

    def test_contains_motor(self, dv) -> None:
        result = dv.contains("motor")
        assert "ConveyorMotor" in result

    def test_contains_sensor(self, dv) -> None:
        result = dv.contains("sensor")
        assert "EntrySensor" in result
        assert "BinASensor" in result
        assert "BinBSensor" in result

    def test_case_insensitive(self, dv) -> None:
        upper = set(dv.contains("SENSOR"))
        lower = set(dv.contains("sensor"))
        assert upper == lower

    def test_contains_with_role_chain(self, dv) -> None:
        result = dv.inputs().contains("btn")
        assert "StartBtn" in result
        assert "StopCircuitOK" not in result
        assert "ConveyorMotor" not in result

    def test_empty_needle_returns_all(self, dv) -> None:
        assert len(dv.contains("")) == len(dv)

    def test_single_char_needle_filters(self) -> None:
        x = InputBlock("X", TagType.BOOL, 1, 1)
        y = OutputBlock("Y", TagType.BOOL, 1, 1)
        relay = Bool("Relay")

        with Program() as prog:
            with rung(x[1]):
                latch(relay)
            with rung(relay):
                out(y[1])

        dv = DataView.from_graph(build_program_graph(prog))
        assert set(dv.contains("x")) == {"X1"}
        assert set(dv.contains("r")) == {"Relay"}
        assert set(dv.contains("x")) != set(dv)


# ------------------------------------------------------------------
# Slicing tests
# ------------------------------------------------------------------


class TestSlicing:
    def test_upstream_of_conveyor_motor(self, conveyor_graph) -> None:
        upstream = conveyor_graph.upstream_slice("ConveyorMotor")
        assert "Running" in upstream
        assert "EstopOK" in upstream
        assert "StartBtn" in upstream
        assert "ConveyorMotor" not in upstream  # self excluded

    def test_downstream_of_start_btn(self, conveyor_graph) -> None:
        downstream = conveyor_graph.downstream_slice("StartBtn")
        assert "Running" in downstream
        assert "ConveyorMotor" in downstream
        assert "StatusLight" in downstream

    def test_downstream_can_follow_subroutine_calls(self) -> None:
        cmd = Bool("Cmd", external=True)
        state = Int("State")
        output = Bool("Output")

        @subroutine("Init")
        def init():
            with rung():
                copy(1, state)

        with Program() as prog:
            with rung(cmd):
                call(init)
            with rung(state == 1):
                out(output)

        graph = build_program_graph(prog)
        assert graph.downstream_slice("Cmd") == frozenset()
        call_aware = graph.downstream_slice("Cmd", follow_calls=True)
        assert "State" in call_aware
        assert "Output" in call_aware

    def test_upstream_view_intersects(self, dv) -> None:
        result = dv.inputs().upstream("ConveyorMotor")
        assert "StartBtn" in result
        assert "Running" not in result  # PIVOT, filtered by .inputs()

    def test_nonexistent_tag_gives_empty(self, conveyor_graph) -> None:
        assert conveyor_graph.upstream_slice("NoSuchTag") == frozenset()
        assert conveyor_graph.downstream_slice("NoSuchTag") == frozenset()


class TestUpstreamStopsAtCallSites:
    """``upstream()`` of a coil in a subroutine includes the call rungs' conditions.

    The call condition is the subroutine's enable, so the cone stops at it.
    """

    def test_one_call_site(self) -> None:
        permit = Bool("Permit", external=True)
        enable = Bool("Enable")
        start = Bool("Start", external=True)
        motor = Bool("Motor")

        @subroutine("Drive")
        def drive():
            with rung(start):
                out(motor)

        with Program() as prog:
            with rung(permit):
                out(enable)
            with rung(enable):
                call(drive)

        graph = build_program_graph(prog)
        assert set(prog.dataview().upstream("Motor")) == {"Start", "Enable"}
        assert graph.upstream_slice("Motor") == {"Start", "Enable", "Permit"}
        assert graph.upstream_slice("Motor", follow_calls=False) == {"Start"}

    def test_two_call_sites(self) -> None:
        gate_a = Bool("GateA")
        gate_b = Bool("GateB")
        source_a = Bool("SourceA", external=True)
        source_b = Bool("SourceB", external=True)
        motor = Bool("Motor")

        @subroutine("Drive")
        def drive():
            with rung():
                out(motor)

        with Program() as prog:
            with rung(source_a):
                out(gate_a)
            with rung(source_b):
                out(gate_b)
            with rung(gate_a):
                call(drive)
            with rung(gate_b):
                call(drive)

        assert set(prog.dataview().upstream("Motor")) == {"GateA", "GateB"}

    def test_nested_call_chain(self) -> None:
        outer_gate = Bool("OuterGate")
        inner_gate = Bool("InnerGate")
        outer_source = Bool("OuterSource", external=True)
        inner_source = Bool("InnerSource", external=True)
        start = Bool("Start", external=True)
        motor = Bool("Motor")

        @subroutine("Inner")
        def inner():
            with rung(start):
                out(motor)

        @subroutine("Outer")
        def outer():
            with rung(inner_source):
                out(inner_gate)
            with rung(inner_gate):
                call(inner)

        with Program() as prog:
            with rung(outer_source):
                out(outer_gate)
            with rung(outer_gate):
                call(outer)

        assert set(prog.dataview().upstream("Motor")) == {"Start", "InnerGate", "OuterGate"}

    def test_call_condition_read_inside_the_subroutine_expands(self) -> None:
        permit = Bool("Permit", external=True)
        enable = Bool("Enable")
        start = Bool("Start", external=True)
        motor = Bool("Motor")

        @subroutine("Drive")
        def drive():
            with rung(enable, start):
                out(motor)

        with Program() as prog:
            with rung(permit):
                out(enable)
            with rung(enable):
                call(drive)

        assert set(prog.dataview().upstream("Motor")) == {"Start", "Enable", "Permit"}


class TestDownstreamReversesUpstream:
    """``downstream()`` crosses a call only on its first step, from a call condition."""

    @pytest.fixture
    def prog(self) -> Program:
        permit = Bool("Permit", external=True)
        gate_a = Bool("GateA")
        gate_b = Bool("GateB", external=True)
        outer_gate = Bool("OuterGate")
        inner_gate = Bool("InnerGate")
        inner_source = Bool("InnerSource", external=True)
        start = Bool("Start", external=True)
        motor = Bool("Motor")
        lamp = Bool("Lamp")
        horn = Bool("Horn")
        count = Int("Count")
        stop = Bool("Stop", external=True)
        n1 = Int("N1", external=True)
        n2 = Int("N2")
        num = Int("Num", external=True)
        den = Int("Den", external=True)
        quot = Int("Quot")
        alarm = Bool("Alarm")
        beacon = Bool("Beacon")
        siren = Bool("Siren")
        pump_enable = Bool("PumpEnable", external=True)
        pump_gate = Bool("PumpGate", external=True)
        loop_enable = Bool("LoopEnable", external=True)
        pump_run = Bool("PumpRun")

        @subroutine("Inner")
        def inner():
            with rung(stop):
                return_early()
            with rung(start):
                out(motor)
            with rung(motor):
                copy(1, count)
            with rung():
                copy(n1, n2)

        @subroutine("Pump")
        def pump():
            with rung():
                out(pump_run)

        @subroutine("Outer")
        def outer():
            with rung(inner_source):
                out(inner_gate)
            with rung(inner_gate):
                call(inner)
            with rung(gate_a):
                out(horn)
            with rung():
                math(num / den, quot)

        with Program() as prog:
            with rung(permit):
                out(gate_a)
                out(outer_gate)
            with rung(gate_a):
                call(inner)
            with rung(gate_b):
                call(inner)
            with rung(outer_gate):
                call(outer)
            with rung(motor):
                out(lamp)
            with rung(system.fault.division_error):
                out(alarm)
            # The toggle reads Beacon as an exclusive read, so Beacon feeds Siren.
            with rung(lamp):
                toggle(beacon)
                out(siren)
            with rung(pump_enable):
                with branch(pump_gate):
                    call(pump)
            with rung(loop_enable):
                with forloop(2):
                    call(pump)
        return prog

    def test_a_call_condition_reaches_the_subroutine_writes(self, prog: Program) -> None:
        dv = prog.dataview()

        assert set(dv.downstream("GateB")) == {"Motor", "Count", "N2", "Lamp", "Beacon", "Siren"}
        assert set(dv.downstream("OuterGate")) == {
            "InnerGate",
            "Horn",
            "Quot",
            "fault.division_error",
            "Alarm",
            "Motor",
            "Count",
            "N2",
            "Lamp",
            "Beacon",
            "Siren",
        }

    def test_calls_under_a_branch_or_a_forloop_count_as_call_sites(self, prog: Program) -> None:
        dv = prog.dataview()

        assert set(dv.upstream("PumpRun")) == {"PumpEnable", "PumpGate", "LoopEnable"}
        assert set(dv.downstream("PumpGate")) == {"PumpRun"}

    def test_slices_follow_data_exclusive_and_fault_flag_reads(self, prog: Program) -> None:
        dv = prog.dataview()

        assert "N1" in dv.upstream("N2")
        assert "Beacon" in dv.upstream("Siren")
        assert set(dv.downstream("Den")) == {"Quot", "fault.division_error", "Alarm"}

    def test_a_tag_reached_on_the_way_opens_no_subroutine(self, prog: Program) -> None:
        # Permit writes GateA and OuterGate, which both call subroutines.
        assert set(prog.dataview().downstream("Permit")) == {"GateA", "OuterGate", "Horn"}

    def test_upstream_and_downstream_are_reverses(self, prog: Program) -> None:
        dv = prog.dataview()
        tags = sorted(dv)

        assert "Stop" in dv.upstream("Motor")
        for x in tags:
            for y in tags:
                assert (x in dv.upstream(y)) == (y in dv.downstream(x)), (x, y)

    def test_upstream_and_downstream_are_reverses_in_packml_bench(self) -> None:
        from examples.packml_bench import logic

        dv = logic.dataview()
        tags = sorted(dv)
        upstream = {y: dv.upstream(y) for y in tags}
        downstream = {x: dv.downstream(x) for x in tags}

        for x in tags:
            for y in tags:
                assert (x in upstream[y]) == (y in downstream[x]), (x, y)


# ------------------------------------------------------------------
# Chaining + iteration tests
# ------------------------------------------------------------------


class TestIteration:
    def test_iter_sorted(self, dv) -> None:
        tag_list = list(dv)
        assert tag_list == sorted(tag_list)

    def test_len_positive(self, dv) -> None:
        assert len(dv) > 0

    def test_contains_membership(self, dv) -> None:
        assert "StartBtn" in dv
        assert "NoSuchTag" not in dv

    def test_bool(self, dv) -> None:
        assert dv
        assert not dv.contains("zzz_impossible_needle_xyz")

    def test_roles_returns_correct_values(self, dv) -> None:
        roles = dv.inputs().roles()
        assert all(r == TagRole.INPUT for r in roles.values())

    def test_tags_property(self, dv) -> None:
        assert isinstance(dv.tags, frozenset)


# ------------------------------------------------------------------
# Graph edges tests
# ------------------------------------------------------------------


class TestGraphEdges:
    def test_returns_list_of_dicts(self, conveyor_graph) -> None:
        edges = conveyor_graph.graph_edges()
        assert isinstance(edges, list)
        assert all(isinstance(e, dict) for e in edges)

    def test_edge_keys(self, conveyor_graph) -> None:
        edges = conveyor_graph.graph_edges()
        for edge in edges:
            assert set(edge.keys()) == {"source", "target", "type"}

    def test_edge_types_valid(self, conveyor_graph) -> None:
        edges = conveyor_graph.graph_edges()
        valid_types = {"condition", "data", "write"}
        for edge in edges:
            assert edge["type"] in valid_types

    def test_condition_edges_point_tag_to_rung(self, conveyor_graph) -> None:
        edges = conveyor_graph.graph_edges()
        condition_edges = [e for e in edges if e["type"] == "condition"]
        assert len(condition_edges) > 0
        for edge in condition_edges:
            assert not edge["source"].startswith("rung:")
            assert edge["target"].startswith("rung:")

    def test_write_edges_point_rung_to_tag(self, conveyor_graph) -> None:
        edges = conveyor_graph.graph_edges()
        write_edges = [e for e in edges if e["type"] == "write"]
        assert len(write_edges) > 0
        for edge in write_edges:
            assert edge["source"].startswith("rung:")
            assert not edge["target"].startswith("rung:")

    def test_start_btn_has_condition_edge(self, conveyor_graph) -> None:
        edges = conveyor_graph.graph_edges()
        start_btn_edges = [e for e in edges if e["source"] == "StartBtn"]
        assert len(start_btn_edges) > 0
        assert all(e["type"] == "condition" for e in start_btn_edges)

    def test_conveyor_motor_has_write_edge(self, conveyor_graph) -> None:
        edges = conveyor_graph.graph_edges()
        motor_writes = [e for e in edges if e["target"] == "ConveyorMotor" and e["type"] == "write"]
        assert len(motor_writes) > 0

    def test_edges_consistent_with_rung_nodes(self, conveyor_graph) -> None:
        """Every edge endpoint references an existing tag or rung index."""
        edges = conveyor_graph.graph_edges()
        all_tags = set(conveyor_graph.tags.keys())
        max_rung_idx = len(conveyor_graph.rung_nodes) - 1

        for edge in edges:
            for endpoint in (edge["source"], edge["target"]):
                if endpoint.startswith("rung:"):
                    idx = int(endpoint.split(":")[1])
                    assert 0 <= idx <= max_rung_idx, f"Invalid rung index {idx}"
                else:
                    assert endpoint in all_tags, f"Unknown tag {endpoint}"


# ------------------------------------------------------------------
# Serialization tests
# ------------------------------------------------------------------


class TestSerialization:
    def test_to_json_dict_structure(self, conveyor_graph) -> None:
        d = conveyor_graph.to_json_dict()
        assert isinstance(d["rungNodes"], list)
        assert isinstance(d["tagRoles"], dict)
        assert isinstance(d["tags"], list)
        assert isinstance(d["readersOf"], dict)
        assert isinstance(d["writersOf"], dict)
        assert isinstance(d["graphEdges"], list)

    def test_to_json_dict_role_values(self, conveyor_graph) -> None:
        d = conveyor_graph.to_json_dict()
        assert d["tagRoles"]["Running"] == "pivot"
        assert d["tagRoles"]["StartBtn"] == "input"

    def test_to_json_dict_sorted_lists(self, conveyor_graph) -> None:
        d = conveyor_graph.to_json_dict()
        for name, indices in d["readersOf"].items():
            assert indices == sorted(indices), f"readersOf[{name}] not sorted"

    def test_to_json_dict_no_frozensets(self, conveyor_graph) -> None:
        """Verify all collections are JSON-safe (list/dict/str/int/None)."""
        import json

        d = conveyor_graph.to_json_dict()
        # If this raises, something is not JSON-serializable
        json.dumps(d)


# ------------------------------------------------------------------
# Program.dataview() tests
# ------------------------------------------------------------------


class TestProgramDataview:
    def test_returns_dataview(self, monkeypatch) -> None:
        module_name = "examples.click_conveyor"
        monkeypatch.setenv("PYRUNG_DAP_ACTIVE", "1")
        sys.modules.pop(module_name, None)
        module = importlib.import_module(module_name)

        dv = module.logic.dataview()
        assert isinstance(dv, DataView)
        assert "StartBtn" in dv

    def test_caches_graph(self, monkeypatch) -> None:
        module_name = "examples.click_conveyor"
        monkeypatch.setenv("PYRUNG_DAP_ACTIVE", "1")
        sys.modules.pop(module_name, None)
        module = importlib.import_module(module_name)

        dv1 = module.logic.dataview()
        dv2 = module.logic.dataview()
        assert dv1._graph is dv2._graph

    def test_rebuilds_after_program_mutation(self) -> None:
        a = Bool("A")
        b = Bool("B")
        c = Bool("C")

        with Program(strict=False) as prog:
            with rung(a):
                out(b)

            before = prog.dataview()

            with rung(b):
                out(c)

            after = prog.dataview()

        assert "C" not in before
        assert "C" in after
        assert before._graph is not after._graph


# ------------------------------------------------------------------
# Integration smoke test
# ------------------------------------------------------------------


def test_conveyor_smoke(dv) -> None:
    """Smoke test: dataview on click_conveyor produces sensible results."""
    assert len(dv) > 10
    assert len(dv.inputs()) > 0
    assert len(dv.pivots()) > 0
    assert len(dv.terminals()) > 0
    # Every tag has a role
    assert len(dv.roles()) == len(dv)


# ------------------------------------------------------------------
# Details tests
# ------------------------------------------------------------------


class TestDetails:
    def test_details_returns_tag_detail_instances(self, dv) -> None:
        details = dv.details()
        assert len(details) == len(dv)
        for name, d in details.items():
            assert isinstance(d, TagDetail)
            assert d.name == name

    def test_details_role_matches_roles(self, dv) -> None:
        details = dv.details()
        roles = dv.roles()
        for name, d in details.items():
            assert d.role == roles[name].value

    def test_details_narrowed_view(self, dv) -> None:
        inputs_details = dv.inputs().details()
        for d in inputs_details.values():
            assert d.role == "input"

    def test_details_with_metadata(self) -> None:
        sensor = Real(
            "Temp",
            min=0,
            max=150,
            uom="degC",
            external=True,
            physical=Physical("TempFb", ramp_on=0.5, ramp_off=-0.1),
            link="Enable",
        )
        enable = Bool("Enable")

        with Program() as prog:
            with rung(enable):
                out(sensor)

        dv = DataView.from_graph(build_program_graph(prog))
        details = dv.details()
        d = details["Temp"]
        assert d.type == "real"
        assert d.min == 0
        assert d.max == 150
        assert d.uom == "degC"
        assert d.external is True
        assert d.physical == "TempFb"
        assert d.link == "Enable"

    def test_details_bool_defaults_clean(self, dv) -> None:
        details = dv.details()
        d = details["StartBtn"]
        assert d.type == "bool"
        assert d.retentive is False
        assert d.min is None
        assert d.max is None
        assert d.uom is None
        assert d.physical is None
        assert d.structure_kind is None


class TestDetailsStructures:
    def test_udt_tags_have_structure_info(self) -> None:
        class MotorType(UDT):
            Running: Bool
            Speed: Int

        Motor = MotorType()

        enable = Bool("Enable")

        with Program() as prog:
            with rung(enable):
                out(Motor.Running)
                out(Motor.Speed)

        dv = DataView.from_graph(build_program_graph(prog))
        details = dv.details()
        d = details["Motor_Running"]
        assert d.structure_kind == "udt"
        assert d.structure_name == "Motor"
        assert d.structure_field == "Running"

    def test_named_array_tags_have_structure_info(self) -> None:
        class ZonesType(NamedArray, base_type=Int, stride=2):
            enabled = auto()
            value = 0

        Zones = ZonesType(count=2)

        trigger = Bool("Trigger")

        with Program() as prog:
            with rung(trigger):
                out(Zones[1].enabled)

        dv = DataView.from_graph(build_program_graph(prog))
        details = dv.details()
        d = details["Zones1_enabled"]
        assert d.structure_kind == "named_array"
        assert d.structure_name == "Zones"
        assert d.structure_field == "enabled"


# ------------------------------------------------------------------
# Structures listing tests
# ------------------------------------------------------------------


class TestStructures:
    def test_no_structures_returns_empty(self, dv) -> None:
        structs = dv.structures()
        # click_conveyor uses standalone tags, not structures
        # (it does use Timer which is a udt, so check accordingly)
        for s in structs:
            assert s.kind in ("udt", "named_array")

    def test_udt_listed(self) -> None:
        class PumpType(UDT):
            Running: Bool
            Speed: Int = Field(min=0, max=100, uom="rpm")  # type: ignore[assignment]

        Pump = PumpType()

        enable = Bool("Enable")

        with Program() as prog:
            with rung(enable):
                out(Pump.Running)
                out(Pump.Speed)

        dv = DataView.from_graph(build_program_graph(prog))
        structs = dv.structures()
        pump_info = next((s for s in structs if s.name == "Pump"), None)
        assert pump_info is not None
        assert pump_info.kind == "udt"
        assert pump_info.count == 1
        assert len(pump_info.fields) == 2
        running_f = pump_info.fields[0]
        assert running_f.name == "Running"
        assert running_f.type == "bool"
        speed_f = pump_info.fields[1]
        assert speed_f.name == "Speed"
        assert speed_f.type == "int"
        assert speed_f.min == 0
        assert speed_f.max == 100
        assert speed_f.uom == "rpm"

    def test_named_array_listed(self) -> None:
        class SlotsType(NamedArray, base_type=Int, stride=2):
            active = auto()
            value = 0

        Slots = SlotsType(count=3)

        trigger = Bool("Trigger")

        with Program() as prog:
            with rung(trigger):
                out(Slots[1].active)
                out(Slots[2].active)

        dv = DataView.from_graph(build_program_graph(prog))
        structs = dv.structures()
        slots_info = next((s for s in structs if s.name == "Slots"), None)
        assert slots_info is not None
        assert slots_info.kind == "named_array"
        assert slots_info.count == 3
        assert slots_info.stride is not None
        assert len(slots_info.fields) == 2

    def test_structures_sorted_by_kind_then_name(self) -> None:
        class BbbType(NamedArray, base_type=Int, stride=1):
            x = auto()

        Bbb = BbbType(count=2)

        class AaaType(UDT):
            x: Bool

        Aaa = AaaType()

        trigger = Bool("Trigger")

        with Program() as prog:
            with rung(trigger):
                out(Aaa.x)
                out(Bbb[1].x)

        dv = DataView.from_graph(build_program_graph(prog))
        structs = dv.structures()
        kinds = [(s.kind, s.name) for s in structs]
        assert kinds == sorted(kinds)
