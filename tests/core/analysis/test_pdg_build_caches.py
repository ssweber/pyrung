"""The program graph keeps two answers that ``unconditional_write_before_read`` asks for every tag.

The test checks the kept answers against the scans they replace, on the tumbler program.
"""

from __future__ import annotations

import importlib

from pyrung import Block, Bool, TagType
from pyrung.core.analysis.pdg import ProgramGraph, _always_run_subroutines, build_program_graph
from pyrung.core.tag import metadata_edits


def test_from_program_builds_the_graph_of_the_program() -> None:
    logic = importlib.import_module("tests.fixtures.tumbler").logic
    graph = ProgramGraph.from_program(logic)
    assert graph.writers_of
    assert graph == build_program_graph(logic)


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


def test_each_later_change_to_a_tags_settings_is_counted() -> None:
    """The count tells a program that its kept graph is out of date."""
    from pyrung.click import TagMap

    bank = Block("PCtxBank", TagType.INT, 1, 4)
    hardware = Block("PCtxHardware", TagType.INT, 1, 3)
    named = Block("PCtxNamed", TagType.INT, 1, 2)
    bank.slot(4, choices={0: "a"})
    changes = [
        lambda: bank.slot(1, max=10),
        lambda: bank.slot(2, 3, retentive=True),
        lambda: bank.slot(4).reset(),
        lambda: bank.reset(),
        lambda: Bool("PCtxMapped").map_to(hardware[3]),
        lambda: named.map_to(hardware.select(1, 2)),
        lambda: TagMap([]),
    ]
    for change in changes:
        before = metadata_edits()
        change()
        assert metadata_edits() > before
