"""Tests for the shared static value-extraction helpers in ``analysis.sp_values``."""

from __future__ import annotations

from enum import IntEnum

from pyrung import Block, Bool, Int, Program, TagType, copy, fill, math, rung, sqrt
from pyrung.core.analysis.sp_values import (
    _written_value_for_tag,
)
from pyrung.core.crossing import UNKNOWN, Affine, Literal


class TestWrittenValueIndirect:
    def test_indirect_copy_source_is_not_a_literal(self):
        """``copy(block[ptr], Dest)`` must return None, not
        ``("literal", IndirectRef)`` — an IndirectRef's comparison
        operators build deferred Conditions that raise on truth-testing,
        so handing one out as a literal crashes any consumer that
        compares it (the live-template shape:
        ``copy(ds[sm__jump_target_ds_idx], sm__where2jump)``)."""
        from pyrung.core.memory_block import Block
        from pyrung.core.tag import TagType

        blk = Block("DS", TagType.INT, 1, 10)
        Ptr = Int("Ptr", default=1)
        Gate = Bool("Gate", external=True)
        Dest = Int("Dest")
        with Program() as prog:
            with rung(Gate):
                copy(blk[Ptr], Dest)
        rung0 = prog.rungs[0]

        assert _written_value_for_tag(rung0, "Dest") is UNKNOWN

    def test_scalar_copy_source_still_literal(self):
        Gate = Bool("Gate", external=True)
        Dest = Int("Dest")
        with Program() as prog:
            with rung(Gate):
                copy(7, Dest)
        rung0 = prog.rungs[0]

        wv = _written_value_for_tag(rung0, "Dest")
        assert isinstance(wv, Literal)
        assert wv.value == 7


class TestWrittenValueArithmetic:
    def test_calc_increment_detected(self):
        """math(Step + 1, Step) returns ('increment', 1)."""
        Step = Int("Step")
        Enable = Bool("Enable", external=True)
        with Program() as prog:
            with rung(Enable, Step == 0):
                math(Step + 1, Step)
        rung0 = prog.rungs[0]

        wv = _written_value_for_tag(rung0, "Step")
        assert isinstance(wv, Affine)
        assert wv.source == "Step"
        assert wv.offset == 1

    def test_calc_decrement_detected(self):
        """math(Step - 1, Step) returns Affine with negative offset."""
        Step = Int("Step")
        Enable = Bool("Enable", external=True)
        with Program() as prog:
            with rung(Enable, Step == 5):
                math(Step - 1, Step)
        rung0 = prog.rungs[0]

        wv = _written_value_for_tag(rung0, "Step")
        assert isinstance(wv, Affine)
        assert wv.source == "Step"
        assert wv.offset == -1


class _Mode(IntEnum):
    STOP = 0
    RUN = 3


class TestWrittenValueOfANamedConstant:
    """An IntEnum member and sqrt() have a .name, but neither one is a tag."""

    def test_copy_and_fill_of_an_intenum_member_store_its_value(self):
        state, slots = Int("State"), Block("Slots", TagType.INT, 1, 2)
        with Program(strict=False) as prog:
            with rung(Bool("Go", external=True)):
                copy(_Mode.RUN, state)
            with rung(Bool("Load", external=True)):
                fill(_Mode.RUN, slots.select(1, 2))

        assert _written_value_for_tag(prog.rungs[0], "State") == Literal(3)
        for name in ("Slots1", "Slots2"):
            assert _written_value_for_tag(prog.rungs[1], name) == Literal(3)

    def test_copy_of_sqrt_is_no_literal(self):
        level, root = Int("Level", external=True), Int("Root")
        with Program(strict=False) as prog:
            with rung(Bool("Go", external=True)):
                copy(sqrt(level), root)

        assert _written_value_for_tag(prog.rungs[0], "Root") is UNKNOWN
