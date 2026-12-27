"""A read or write of ``immediate(X)`` counts as a read or write of X in every analysis.

Each test runs one reader on a program with a plain operand and on the same program
with the operand in ``immediate()``, and checks that the reader gives the same answer.
"""

from __future__ import annotations

from typing import Any

import pytest

from pyrung import (
    Bool,
    Int,
    Program,
    blockcopy,
    copy,
    fill,
    immediate,
    latch,
    out,
    rung,
)
from pyrung.click import ClickBlocks
from pyrung.core.analysis.crossings.copy import CopyCrossing
from pyrung.core.analysis.pdg import build_program_graph
from pyrung.core.analysis.produced_domains import produced_value_domains
from pyrung.core.analysis.steerable import _is_bulk_fill_reset, _literal_write
from pyrung.core.crossing import CrossingContext, Literal
from pyrung.core.instruction.coils import OutInstruction
from pyrung.core.instruction.data_transfer import CopyInstruction
from pyrung.core.site_memory import _first_tag_name
from pyrung.core.validation._common import _build_ote_alias_map

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

En = Bool("En")


def _both(operand: Any) -> tuple[Any, Any]:
    """Return *operand* plain and in ``immediate()``."""
    return operand, immediate(operand)


def _program(build: Any) -> Program:
    with Program(strict=False) as logic:
        build()
    return logic


# --- validation ---------------------------------------------------------------


def test_the_alias_map_reads_an_immediate_out_coil() -> None:
    chains = []
    for target in _both(y[1]):

        def build(target: Any = target) -> None:
            with rung(En):
                out(target)

        (chain,) = _build_ote_alias_map(_program(build))["Y001"]
        chains.append([condition.tag.name for condition in chain])
    assert chains == [["En"], ["En"]]


# --- steerable ---------------------------------------------------------------


def test_literal_write_reads_an_immediate_target_and_source() -> None:
    ref, dest = Int("Ref", default=5, readonly=True), Int("Dest")
    answers = []
    for coil, source in zip(_both(y[1]), _both(ref), strict=True):

        def build(coil: Any = coil, source: Any = source) -> None:
            with rung(En):
                latch(coil)
            with rung(En):
                copy(source, dest)

        logic = _program(build)
        answers.append(
            (_literal_write(logic.rungs[0], "Y001"), _literal_write(logic.rungs[1], "Dest"))
        )
    assert answers == [(True, 5), (True, 5)]


def test_bulk_fill_reset_reads_an_immediate_range() -> None:
    answers = []
    for band in _both(ds.select(1, 3)):

        def build(band: Any = band) -> None:
            with rung(En):
                fill(0, band)

        answers.append(_is_bulk_fill_reset(_program(build).rungs[0], "DS2"))
    assert answers == [True, True]


# --- crossings ---------------------------------------------------------------


def test_copy_crossing_stores_into_an_immediate_destination() -> None:
    dest = Int("Dest")
    results = [
        CopyCrossing().forward(CopyInstruction(70000, target), "Dest", CrossingContext())
        for target in _both(dest)
    ]
    assert results == [Literal(32767), Literal(32767)]


# --- produced domains --------------------------------------------------------


def test_produced_domains_read_an_immediate_blockcopy_source() -> None:
    domains = []
    for span in _both(ds.select(1, 2)):

        def build(span: Any = span) -> None:
            with rung(En):
                copy(1, ds[1])
                copy(2, ds[2])
            with rung(En):
                blockcopy(span, ds.select(3, 4))

        logic = _program(build)
        produced = produced_value_domains(logic, build_program_graph(logic))
        domains.append((produced.get("DS3"), produced.get("DS4")))
    assert domains[0] == domains[1]
    assert domains[1][0] is not None


# --- site memory -------------------------------------------------------------


@pytest.mark.parametrize("target", _both(y[1]), ids=["plain", "immediate"])
def test_first_tag_name_reads_an_immediate_target(target: Any) -> None:
    assert _first_tag_name(OutInstruction(target)) == "Y001"
