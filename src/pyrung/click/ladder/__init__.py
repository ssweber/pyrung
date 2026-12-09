"""Click ladder CSV export helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ._exporter import LadderBundle, LadderExportError, build_ladder_bundle
from .steps import CLICK_STEP_LIMIT, StepEstimate, estimate_steps

if TYPE_CHECKING:
    from collections.abc import Collection

    from pyrung.click.tag_map import TagMap
    from pyrung.core.program import Program


def pyrung_to_ladder(
    program: Program,
    tag_map: TagMap,
    *,
    index: bool = False,
    validate: bool = True,
    allow: Collection[str] = (),
) -> LadderBundle:
    """Render a Program into Click ladder CSV row matrices.

    Args:
        program: The Program to export.
        tag_map: TagMap mapping logical tags to Click hardware addresses.
        index: When True, number rung markers sequentially (R1, R2, ...)
            instead of bare ``R``.  Counter restarts per program scope.
        validate: When True (default), run pre-export checks and round-trip
            verification. The rows must analyze back to the program's outputs.
            Importing them (``ladder_to_pyrung``) must keep each output's
            condition, pins and CLICK rung. Set to False to skip
            validation for speed.
        allow: Finding codes that the precheck lets through, for an export that
            knowingly carries what the CLICK editor refuses (the conformance
            suite's paste probes). The precheck still refuses the export for other findings.
            A code that the export never writes, such as ``CLK_PTR_BLOCK_OFFSET``, raises
            ``ValueError``.

    Returns:
        A LadderBundle containing main and subroutine row matrices.
    """
    return build_ladder_bundle(tag_map, program, index=index, validate=validate, allow=allow)


__all__ = [
    "CLICK_STEP_LIMIT",
    "LadderBundle",
    "LadderExportError",
    "StepEstimate",
    "build_ladder_bundle",
    "estimate_steps",
    "pyrung_to_ladder",
]
