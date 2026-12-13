"""branch() in a forloop body rung: build, run on every backend, analysis and how()."""

from __future__ import annotations

import pytest

from pyrung.core import (
    PLC,
    Bool,
    CompiledPLC,
    Counter,
    Int,
    Program,
    Timer,
    branch,
    break_loop,
    continue_loop,
    count_up,
    forloop,
    latch,
    math,
    on_delay,
    out,
    rise,
    rung,
)
from pyrung.core.analysis.pdg import build_program_graph
from pyrung.core.instruction import ForLoopInstruction
from pyrung.core.instruction.control import iter_body_rows
from pyrung.core.validation import RUNG_ORDER_DEPENDENT, validate_order_dependence
from pyrung.core.validation._common import _collect_write_sites
from pyrung.core.validation.walker import walk_rung_operands
from tests.circuitpy.test_codegen import _on_every_backend
from tests.core.test_forloop_body import _assert_paths_agree

A = Int("A")
B = Int("B")
C = Int("C")
D = Int("D")
E = Int("E")
Y1 = Bool("Y1")
Y2 = Bool("Y2")
Y3 = Bool("Y3")


def _branched_body(enable: Bool, gate: Bool) -> Program:
    """Return a loop of three whose body rung holds branches that read the loop's writes.

    Each branch reads what the rows above it wrote on the same iteration.
    """
    with Program(strict=False) as logic:
        with rung(enable):
            with forloop(3):
                math(A + 1, A)
                with rung(gate):
                    out(Y1)
                    with branch(A >= 2):
                        math(B + 1, B)
                        with branch(B == 1):
                            math(C + 10, C)
                    with branch(~Y1):
                        math(D + 1, D)
                    with branch(A == 2):
                        out(Y2)
                    with branch(rise(Y1)):
                        math(E + 1, E)
    return logic


# After one scan: A counts 3 iterations.  B counts iterations 2 and 3.  The nested branch
# fires on iteration 2, when B has just become 1.  ~Y1 never holds, since out(Y1) runs
# first.  Y2 is on only on iteration 2, so the last iteration leaves it off.  rise(Y1)
# fires on the first iteration only.
_ONE_SCAN = {"A": 3, "B": 2, "C": 10, "D": 0, "Y1": True, "Y2": False, "E": 1}
_TWO_SCANS = {"A": 6, "B": 5, "C": 10, "D": 0, "Y1": True, "Y2": False, "E": 1}


def test_branch_in_a_body_rung_builds():
    enable, gate = Bool("Enable"), Bool("Gate")
    loop = _branched_body(enable, gate).rungs[0]._instructions[0]
    assert isinstance(loop, ForLoopInstruction)
    (body_rung,) = loop.body_rungs
    assert len(body_rung._branches) == 4
    # The flat view lists every body instruction in solve order, branches included.
    assert [type(i).__name__ for i in loop.instructions] == [
        "CalcInstruction",
        "OutInstruction",
        "CalcInstruction",
        "CalcInstruction",
        "CalcInstruction",
        "OutInstruction",
        "CalcInstruction",
    ]
    # The rows are the body rung, then each branch, the nested one after its parent.
    rows = list(iter_body_rows(loop))
    assert rows[0] is body_rung
    assert len(rows) == 6


def test_body_branches_agree_on_every_interpreted_path():
    enable, gate = Bool("Enable"), Bool("Gate")
    # rung.evaluate starts from an empty state, so D, which nothing writes, needs a value.
    patch = {"Enable": True, "Gate": True, "D": 0}
    _assert_paths_agree(_branched_body(enable, gate), patch, **_ONE_SCAN)


@pytest.mark.parametrize("backend", [PLC, CompiledPLC], ids=["interpreted", "compiled"])
def test_body_branches_run_each_iteration(backend):
    enable, gate = Bool("Enable"), Bool("Gate")
    plc = backend(_branched_body(enable, gate))
    plc.patch({"Enable": True, "Gate": True})
    plc.step()
    assert {name: plc.current_state.tags[name] for name in _ONE_SCAN} == _ONE_SCAN
    plc.step()
    assert {name: plc.current_state.tags[name] for name in _TWO_SCANS} == _TWO_SCANS
    plc.patch({"Gate": False})
    plc.step()
    # A false body rung skips its branches, and out() on a branch writes off.
    assert plc.current_state.tags["B"] == 5
    assert plc.current_state.tags["Y1"] is False
    assert plc.current_state.tags["Y2"] is False


def test_body_branches_agree_on_the_generated_circuitpython(monkeypatch):
    enable, gate = Bool("Enable", default=True), Bool("Gate", default=True)
    watch = (A, B, C, D, Y1, Y2, E)
    results = _on_every_backend(_branched_body(enable, gate), monkeypatch, watch, scans=2)
    expected = tuple(_TWO_SCANS[tag.name] for tag in watch)
    assert results == {name: expected for name in results}


def _timer_on_a_body_branch() -> Program:
    enable, gate, sel = Bool("Enable"), Bool("Gate"), Bool("Sel")
    timer = Timer("BranchT")
    with Program(strict=False) as logic:
        with rung(enable):
            with forloop(2):
                math(A + 1, A)
                with rung(gate):
                    out(Y1)
                    with branch(sel):
                        on_delay(timer, 500)
                    with branch(timer.Done):
                        latch(Y3)
    return logic


@pytest.mark.parametrize("backend", [PLC, CompiledPLC], ids=["interpreted", "compiled"])
def test_a_run_matches_stepping_with_a_timer_on_a_body_branch(backend):
    patch = {"Enable": True, "Gate": True, "Sel": True}
    run = backend(_timer_on_a_body_branch(), dt=0.010)
    stepped = PLC(_timer_on_a_body_branch(), dt=0.010)
    for plc in (run, stepped):
        plc.patch(patch)
    run.run_for(1.0)
    for _ in range(100):
        stepped.step()
    assert run.current_state.scan_id == stepped.current_state.scan_id
    assert dict(run.current_state.tags) == dict(stepped.current_state.tags)
    assert stepped.current_state.tags["Y3"] is True


def test_a_branch_must_hang_from_a_body_rung():
    with pytest.raises(RuntimeError, match=r"must sit in a body rung"):
        with Program(strict=False):
            with rung():
                with forloop(2):
                    with branch(Y1):
                        out(Y2)


@pytest.mark.parametrize("exit_loop", [break_loop, continue_loop])
def test_break_and_continue_stay_off_a_body_branch(exit_loop):
    with pytest.raises(RuntimeError, match=r"cannot sit in a branch\(\)"):
        with Program(strict=False):
            with rung():
                with forloop(2):
                    with rung(Y1):
                        with branch(Y2):
                            exit_loop()


# --- Analysis -----------------------------------------------------------------------------


def test_program_graph_reads_body_branch_contacts():
    enable, gate = Bool("Enable"), Bool("Gate")
    graph = build_program_graph(_branched_body(enable, gate))
    node = graph.rung_nodes[0]
    assert {"Enable", "Gate", "A", "B", "Y1"} <= node.condition_reads
    assert {"B", "C", "D", "E", "Y2"} <= node.writes
    assert 0 in graph.readers_of["Y1"]


def test_write_sites_carry_the_branch_contacts():
    enable, gate = Bool("Enable"), Bool("Gate")
    (site,) = [
        s for s in _collect_write_sites(_branched_body(enable, gate)) if s.target_name == "Y2"
    ]
    names = " ".join(repr(c) for c in site.conditions)
    for name in ("Enable", "Gate", "A"):
        assert name in names


def test_operand_walk_lists_body_branch_contacts():
    sel = Bool("Sel")
    with Program(strict=False) as logic:
        with rung():
            with forloop(2):
                with rung(Y1):
                    with branch(sel):
                        out(Y2)
    names: set[str] = set()
    walk_rung_operands(logic.rungs, lambda op: names.add(getattr(op, "name", "")))
    assert {"Y1", "Sel", "Y2"} <= names


def test_a_body_branch_below_its_writer_is_order_dependent():
    go = Bool("Go")
    with Program() as logic:
        with rung():
            with forloop(1):
                with rung(go):
                    latch(Y1)
                    with branch(Y1):
                        out(Y2)
    (finding,) = validate_order_dependence(logic).findings
    assert finding.code == RUNG_ORDER_DEPENDENT
    assert finding.reader == "branch"
    assert finding.tags == ("Y1",)
    assert "with branch(Y1):" in finding.message
    assert finding.message.isascii()


def test_a_body_branch_above_its_writer_is_not_order_dependent():
    go = Bool("Go")
    with Program() as logic:
        with rung():
            with forloop(1):
                with rung(go):
                    with branch(Y1):
                        out(Y2)
                    with branch(go):
                        latch(Y1)
    assert validate_order_dependence(logic).findings == ()


def test_how_counts_a_counter_on_a_body_branch():
    # The counter counts on the loop rung, the body rung and the branch together.
    enable, gate, sel, rst = Bool("Enable"), Bool("Gate"), Bool("Sel"), Bool("Rst")
    ctr = Counter("BranchCtr")
    with Program(strict=False) as logic:
        with rung(enable):
            with forloop(3):
                with rung(gate):
                    with branch(sel):
                        count_up(ctr, 30).reset(rst)
    plan = PLC(logic).how(ctr.Done)
    assert plan.status.name == "REACHED"
