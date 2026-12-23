"""Tests for the static facts that how() steers with."""

from __future__ import annotations

from pyrung.core import (
    Bool,
    Int,
    Program,
    math,
    out,
    rung,
)
from pyrung.core.analysis.prove import Intractable
from pyrung.core.analysis.prove.classify import _classify_dimensions


class TestAnnotatedOutput:
    """A tag that takes a value nothing bounds has the domain that its author declared."""

    def test_choices_bound_the_output(self):
        trigger = Bool("Trigger", external=True)
        source = Int("Source", external=True)
        result_tag = Int("Result", choices={0: "off", 1: "on"})

        with Program(strict=False) as logic:
            with rung(trigger):
                math(source * 1, result_tag)
            with rung(result_tag == 1):
                out(Bool("Output"))

        result = _classify_dimensions(logic)
        assert not isinstance(result, Intractable)
        assert result[0]["Result"] == (0, 1)

    def test_min_and_max_bound_the_output(self):
        trigger = Bool("Trigger", external=True)
        source = Int("Source", external=True)
        level = Int("Level", min=0, max=3)

        with Program(strict=False) as logic:
            with rung(trigger):
                math(source * 1, level)
            with rung(level == 2):
                out(Bool("High"))

        result = _classify_dimensions(logic)
        assert not isinstance(result, Intractable)
        assert result[0]["Level"] == (0, 1, 2, 3)


def test_to_ascii_target_domain_covers_every_byte():
    """A TXT is a whole byte.  copy(chr(200), DS, to_ascii) writes 200, so the
    inferred domain of the target must reach 255 and not stop at 127."""
    from pyrung.core import Block, Int, TagType
    from pyrung.core.analysis.prove.classify import _domain_from_copy_convert
    from pyrung.core.copy_converters import to_ascii
    from pyrung.core.instruction import CopyInstruction

    CH = Block("CH", TagType.CHAR, 1, 2)
    domain = _domain_from_copy_convert(CopyInstruction(CH[1], Int("Code"), convert=to_ascii))
    assert domain == tuple(range(256))
