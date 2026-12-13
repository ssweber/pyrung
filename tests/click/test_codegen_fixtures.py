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
    circuit_refusal,
    load_fixtures,
    normalize_pyrung,
    strip_pyrung_boilerplate,
)

_FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "user_shapes"

# The fixtures whose rung laddercodec's circuits() refuses, with the start of the refusal.
# A CLICK's Syntax Check refuses a bridge (C0001). It also refuses an output on a box's main
# input after the box, when a pin of the box is in use (C000A).
_REFUSED = {
    "wheatstone_bridge": "the rung's circuit is not series-parallel",
    "wheatstone_bridge_with_reset": "row 2: a pin input shares contacts with a main input",
    "multiple_pins_shared_reset": "row 2: a pin input shares contacts with a main input",
    "multiple_pins_tee_feed": "row 2: a pin input shares contacts with a main input",
    "reset_wire_and_output": "row 1: a pin input shares contacts with a main input",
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
def test_the_import_refuses_a_user_fixture(name: str):
    path = _FIXTURE_DIR / f"{name}.csv"
    with pytest.raises(
        ValueError,
        match=rf"^Main program \({name}\.csv\), rung 1: " + circuit_refusal(_REFUSED[name]),
    ):
        ladder_to_pyrung(path)
