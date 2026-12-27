"""A TagMap marks the tags on the inputs as written from outside."""

from __future__ import annotations

from pyrung.click import ClickBlocks, TagMap
from pyrung.core import Bool


def test_tagmap_stamps_external_on_input_mapped_tags():
    blocks = ClickBlocks()
    x, y = blocks.x, blocks.y
    button = Bool("Button")
    motor = Bool("Motor")
    assert not button.external
    assert not motor.external

    TagMap({button: x[1], motor: y[1]}, include_system=False)

    assert button.external
    assert not motor.external
