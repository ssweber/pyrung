"""The program graph keeps two answers that ``unconditional_write_before_read`` asks for every tag.

The test checks the kept answers against the scans they replace, on the tumbler program.
"""

from __future__ import annotations

import importlib

from pyrung.core.analysis.pdg import _always_run_subroutines, build_program_graph


def test_kept_answers_match_a_scan_of_the_nodes() -> None:
    logic = importlib.import_module("tests.fixtures.tumbler").logic
    graph = build_program_graph(logic)
    asked = [name for name in graph.def_use_chains if graph.def_use_chains[name]]
    assert asked

    answers = {name: graph.unconditional_write_before_read(name) for name in asked}

    kept = graph._implicit_writes_cache
    assert kept is not None
    for name in asked:
        scanned = any(name in node.implicit_writes for node in graph.rung_nodes)
        assert (name in kept) == scanned
    assert graph._always_run_cache == _always_run_subroutines(graph)
    assert any(answers.values())
    assert not all(answers.values())
