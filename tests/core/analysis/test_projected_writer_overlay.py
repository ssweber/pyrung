"""``projected_writer_overlay`` and the affine inversion behind it (in ``sp_values``)."""

from __future__ import annotations

import pytest

from pyrung.core import Bool, Int, Program, copy, math, rung
from pyrung.core.analysis.pdg import build_program_graph, resolve_rung
from pyrung.core.analysis.sp_values import (
    _invert_affine,
    projected_writer_overlay,
)
from pyrung.core.crossing import Affine, StoreTransform, invert_affine_candidate


def _build_sfc() -> Program:
    CurStep = Int("CurStep")
    Trans = Int("Trans")
    valstepisodd = Int("valstepisodd")
    fb = Bool("fb", external=True)
    with Program(strict=False) as prog:
        with rung(CurStep == 1, fb):  # rung 0: Trans set ONLY from CurStep==1
            copy(1, Trans)
        with rung(Trans == 1):  # rung 1: transition increment
            math(CurStep + 1, CurStep)
            copy(0, Trans)
        with rung():  # rung 2: parity derive
            math(CurStep % 2, valstepisodd)
        with rung(valstepisodd != 1):  # rung 3: even-step neutral bump
            math(CurStep + 1, CurStep)
    return prog


def _rung(prog: Program, pdg, rung_index: int):
    for node in pdg.rung_nodes:
        if node.rung_index == rung_index and node.subroutine is None:
            return resolve_rung(prog, node)
    raise AssertionError(f"no main rung {rung_index}")


def test_projected_writer_overlay_pins_affine_source_and_derives_parity() -> None:
    prog = _build_sfc()
    pdg = build_program_graph(prog)
    transition = _rung(prog, pdg, 1)

    built = projected_writer_overlay(transition, "CurStep", 2, {}, pdg, prog, {})
    assert built is not None
    overlay, pinned = built
    # To produce CurStep==2 the affine source CurStep must have been 1, and the
    # one-hop derive recomputes parity from that pin (1 % 2 == 1).
    assert overlay["CurStep"] == 1
    assert overlay["valstepisodd"] == 1
    assert {"CurStep", "valstepisodd"} <= pinned


def test_affine_candidate_inversion_accounts_for_modular_storage() -> None:
    claim = Affine(
        source="Counter",
        offset=1,
        storage=StoreTransform("wrap", -32768, 32767),
    )

    assert _invert_affine(claim, -32768) == 32767


def test_affine_candidate_rejects_output_outside_wrapped_store_domain() -> None:
    claim = Affine(
        source="Counter",
        storage=StoreTransform("wrap", -32768, 32767),
    )

    assert _invert_affine(claim, 65536) is None


@pytest.mark.parametrize(
    "storage, source, needs",
    [
        (StoreTransform("wrap", 0, 65535), StoreTransform("clamp", -32768, 32767), -1),
        (StoreTransform("wrap", 0, 65535), StoreTransform("clamp", 0, 65535), 65535),
        (StoreTransform("wrap", 0, 65535), None, 65535),
        (StoreTransform("wrap", 0, 65535), StoreTransform("clamp", 1, 9), 65535),
    ],
    ids=["a way it can hold", "already holds it", "not known", "no way it can hold"],
)
def test_a_wrap_candidate_prefers_one_the_source_can_hold(storage, source, needs) -> None:
    claim = Affine("S", storage=storage)
    assert invert_affine_candidate(claim, 65535, source) == needs
