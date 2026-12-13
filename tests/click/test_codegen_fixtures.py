"""Parameterized codegen tests driven by CSV-with-comment fixtures.

Each CSV in ``tests/fixtures/user_shapes/`` carries the expected pyrung
rung body in its first rung's comment rows.  The test runs
``ladder_to_pyrung`` on the CSV, strips boilerplate, and compares.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from pyrung.click import ladder_to_pyrung
from tests.click.helpers import (
    as_drawn_comments,
    load_fixtures,
    normalize_pyrung,
    refused,
    strip_pyrung_boilerplate,
)

_FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "user_shapes"

_SHARED_NET = "row 1, column AF: a pin of this box shares its net with another box's input (C000A)"

# The fixtures whose rung CLICK's Syntax Check refuses, with laddercodec's reason. CLICK
# refuses a bridge (C0001). It also refuses an output on a box's main input after the box,
# when a pin of the box is in use (C000A).
_REFUSED = {
    "wheatstone_bridge": "the circuit is not series-parallel (C0001)",
    "wheatstone_bridge_with_reset": "the circuit is not series-parallel (C0001)",
    "multiple_pins_shared_reset": _SHARED_NET,
    "multiple_pins_tee_feed": _SHARED_NET,
    "reset_wire_and_output": _SHARED_NET,
}


def _imported(fixture) -> bool:
    return fixture.name not in _REFUSED


@pytest.mark.parametrize(
    "fixture", list(filter(_imported, load_fixtures(_FIXTURE_DIR))), ids=lambda f: f.name
)
def test_user_fixture(fixture):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        code = ladder_to_pyrung(fixture.csv_path)
    body = strip_pyrung_boilerplate(code)
    assert body == normalize_pyrung(fixture.expected)


@pytest.mark.parametrize("name", sorted(_REFUSED))
def test_a_refused_user_fixture_imports_as_drawn(name: str):
    path = _FIXTURE_DIR / f"{name}.csv"
    assert as_drawn_comments(path) == [refused(_REFUSED[name])]
