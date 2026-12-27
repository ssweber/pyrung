"""``RungNode.data_reads`` names each tag that a writer reads, with ranges expanded."""

from __future__ import annotations

from pyrung import Bool, Int, Program, copy, math, out
from pyrung.core.analysis.pdg import build_program_graph
from pyrung.core.memory_block import Block
from pyrung.core.program import rung
from pyrung.core.tag import TagType


def _sum_program() -> Program:
    """``Total = DS1 + DS2 + DS3`` (opaque Math-sum), ``Flag`` when nonzero."""
    blk = Block("DS", TagType.INT, 1, 5)
    total = Int("Total")
    flag = Bool("Flag")
    with Program() as prog:
        with rung(total != 0):
            out(flag)
        with rung():
            math(blk.select(1, 3).sum(), total)
    return prog


def _writer_node(prog: Program):
    pdg = build_program_graph(prog)
    return next(n for n in pdg.rung_nodes if "Total" in n.writes)


def test_footprint_is_block_expanded() -> None:
    node = _writer_node(_sum_program())
    assert node.data_reads == frozenset({"DS1", "DS2", "DS3"})


def _indirect_copy_program() -> Program:
    """``Dest = DS[Ptr]`` — ``Ptr`` is unbounded, so the PDG cannot enumerate the
    resolved source address."""
    blk = Block("DS", TagType.INT, 1, 100)
    ptr = Int("Ptr", external=True)  # no choices / min / max -> unbounded
    dest = Int("Dest")
    flag = Bool("Flag")
    with Program() as prog:
        with rung(dest != 0):
            out(flag)
        with rung():
            copy(blk[ptr], dest)
    return prog


def test_unbounded_indirect_footprint_drops_resolved_address() -> None:
    """Premise guard: the static footprint of the indirect copy is just the
    pointer — the resolved address is *not* statically enumerable."""
    prog = _indirect_copy_program()
    node = next(n for n in build_program_graph(prog).rung_nodes if "Dest" in n.writes)
    assert node.data_reads == frozenset({"Ptr"})  # DS<n> absent — unbounded
