"""why() and cause() follow a write through a pointer that lists no targets.

A write through a pointer with no declared bounds, into a block of more than 1000
elements, names none of its targets in ``writers_of``.  A recording shows which
element the write stored into, and ``why()`` shows where it stores in the scan that it reads.
"""

from __future__ import annotations

from typing import Any

from pyrung import PLC, Block, Bool, Int, Program, copy, out, rung
from pyrung.core.analysis.causal import LiveRungs
from pyrung.core.state import SystemState
from pyrung.core.tag import TagType
from tests.patching import patch_names

WRITE = Bool("Write", external=True)
SET = Bool("Set", external=True)
AT = Int("At", external=True)
OFF = Int("Off", external=True)
SOURCE = Int("Source", external=True)
HIGH = Bool("High")


def _program(*, listed: bool = False, dest: Any = None) -> tuple[Program, Block]:
    big = Block("Big", TagType.INT, 1, 2000)
    with Program(strict=False) as prog:
        if listed:
            with rung(SET):
                copy(3, big[5])
        with rung(WRITE):
            copy(SOURCE, big[AT] if dest is None else dest(big))
        with rung(big[5] > 50):
            out(HIGH)
    return prog, big


def _write_once(prog: Program, **pointer: int) -> PLC:
    plc = PLC(prog, dt=0.01)
    plc.step()
    patch_names(plc, {"At": 5, "Source": 100, "Write": True, **pointer})
    plc.step()
    patch_names(plc, {"Write": False})
    plc.step()
    assert plc.current_state.tags["Big5"] == 100
    return plc


def _cause_writers(plc: PLC, tag_name: str) -> list[str]:
    """Return the rungs that cause() says stored the tag's last value."""
    lines = str(plc.cause(tag_name)).splitlines()
    return [each.split()[1] for each in lines if f" to {tag_name} -- " in each]


def _lines(answer: LiveRungs) -> list[str]:
    """Return the lines about the rungs, without the header and the notes on marks and scans."""
    every = str(answer).splitlines()[1:]
    return [each for each in every if not each.startswith(("  (* =", "  to trace back: "))]


def _snapshot_why(plc: PLC, tag: Bool | str, **moved: int) -> LiveRungs:
    """Run why() on a PLC that starts from the tags of *plc*, with no recording to read.

    *moved* sets tags in it, as when a pointer has since moved on.
    """
    tags = {**plc.current_state.tags, **moved}
    dump = PLC(plc._program, initial_state=SystemState().with_tags(tags))
    for name, value in plc.forces.items():
        dump.force(name, value)
    return dump.why(tag)


# ---------------------------------------------------------------------------
# why()
# ---------------------------------------------------------------------------


def test_why_shows_where_a_pointer_stored() -> None:
    prog, _big = _program()
    plc = _write_once(prog)
    for answer in (plc.why(HIGH), _snapshot_why(plc, HIGH)):
        assert _lines(answer) == [
            "  on  r2: out(High) -- Big5(100) > 50    [writes High]",
            "  off r1: copy(Source(100), Big[At(5)]) to Big5 -- *Write(False)    [for Big5 > 50 in r2]",
        ]

    # The program may aim the write at Big5, but it stores in Big6 now.
    plc.patch({"At": 6, "Write": True})
    plc.step()
    for answer in (plc.why(HIGH), _snapshot_why(plc, HIGH)):
        assert "copy(Source(100), Big[At(6)]) to Big6 -- Write(True)" in str(answer)


def test_why_shows_a_write_that_only_a_force_aims_at_the_tag() -> None:
    # The program stores only 1500 in Ptr, so the graph does not list r2 as a writer of Big5.
    big, ptr = Block("Big", TagType.INT, 1, 2000), Int("Ptr")
    with Program(strict=False) as prog:
        with rung():
            copy(1500, ptr)
        with rung(WRITE):
            copy(SOURCE, big[ptr])
        with rung(big[5] > 50):
            out(HIGH)
    plc = PLC(prog, dt=0.01)
    plc.patch({"Source": 100, "Write": True})
    plc.step()
    assert _lines(plc.why(HIGH)) == ["  off r3: out(High) -- *Big5(0) > 50    [writes High]"]

    plc.force("Ptr", 5)
    plc.step()
    for answer in (plc.why(HIGH), _snapshot_why(plc, HIGH)):
        assert _lines(answer) == [
            "  Ptr is forced 5: the scan discards every rung write to it",
            "  on  r3: out(High) -- Big5(100) > 50    [writes High]",
            "  on  r2: copy(Source(100), Big[Ptr(5)]) to Big5 -- Write(True)    [for Big5 > 50 in r3]",
            "  on  r1: copy(1500, Ptr) -- no condition    [for Ptr in r2]",
        ]


def test_why_leaves_the_plc_as_it_was() -> None:
    def build() -> PLC:
        plc = _write_once(_program()[0])
        plc.force("Source", 7)
        plc.patch({"Write": True})
        return plc

    plc, untouched = build(), build()
    state = plc.current_state
    scans = list(plc.history.scan_ids())
    firings = plc.debug.rung_firings()
    known = dict(plc._known_tags_by_name)

    # The answer leaves out the pending force and patch, which no scan has applied.
    first = str(plc.why(HIGH))
    assert "copy(Source(100), Big[At(5)]) to Big5 -- *Write(False)" in first
    assert str(plc.why(HIGH)) == first
    assert plc.current_state is state
    assert list(plc.history.scan_ids()) == scans
    assert [plc.history.at(i) for i in scans] == [untouched.history.at(i) for i in scans]
    assert plc.debug.rung_firings() == firings
    assert plc._known_tags_by_name == known
    assert dict(plc.forces) == {"Source": 7}
    assert dict(plc.pending_patches) == {"Write": True}

    # The next scan runs as if why() had never been asked.
    plc.step()
    untouched.step()
    assert plc.current_state == untouched.current_state
    assert plc.debug.rung_firings() == untouched.debug.rung_firings()


# ---------------------------------------------------------------------------
# cause()
# ---------------------------------------------------------------------------


def test_cause_names_a_pointer_write_through_an_index_sum() -> None:
    prog, _big = _program(listed=True, dest=lambda big: big[AT + OFF])
    plc = _write_once(prog, Off=0)

    assert _cause_writers(plc, "Big5") == ["r2:"]


def test_cause_says_a_patch_came_from_outside() -> None:
    prog, _big = _program()
    plc = _write_once(prog)
    plc.patch({"Big5": 7})
    plc.step()

    assert "no rung stored this value, so it came from outside" in str(plc.cause("Big5"))


def test_cause_does_not_credit_a_pointer_write_to_a_tag_of_another_block() -> None:
    # Other5 has address 5, inside Big's range, but no write into Big reaches it.
    big = Block("Big", TagType.INT, 1, 2000)
    other = Block("Other", TagType.INT, 1, 10)
    with Program(strict=False) as prog:
        with rung(WRITE):
            copy(SOURCE, big[AT])
        with rung(other[5] > 50):
            out(HIGH)
    plc = PLC(prog, dt=0.01)
    plc.step()
    plc.patch({"At": 1500, "Source": 100, "Write": True, "Other5": 99})
    plc.step()

    assert "no rung stored this value, so it came from outside" in str(plc.cause("Other5"))


def test_cause_finds_a_pointer_write_into_a_tag_mapped_onto_two_banks() -> None:
    # The tag's own address is the one the last bank to read it gave it.  The write
    # into the first bank still reaches it.
    first = Block("First", TagType.INT, 1, 2000)
    second = Block("Second", TagType.INT, 3001, 5000)
    twice = Int("Twice")
    twice.map_to(first[100])
    twice.map_to(second[3500])
    at_second = Int("AtSecond", external=True)
    with Program(strict=False) as prog:
        with rung(SET):
            copy(3, twice)
        with rung(WRITE):
            copy(SOURCE, first[AT])
        with rung():
            copy(second[at_second], Int("Shown"))
    plc = PLC(prog, dt=0.01)
    plc.step()
    plc.patch({"At": 100, "AtSecond": 3500, "Source": 100, "Write": True})
    plc.step()
    assert plc.current_state.tags["Twice"] == 100

    assert "copy(Source(0->100), First[At(0->100)]) to Twice" in str(plc.cause("Twice"))


def test_a_patched_pointer_reaches_past_what_the_program_stores_in_it() -> None:
    # The program never writes Ptr, so the static facts hold it at 0, outside the block.
    # A patch stores 5 there all the same.
    from pyrung.core.analysis.pdg import build_program_graph

    ptr = Int("Ptr")
    prog, _big = _program(listed=True, dest=lambda big: big[ptr])
    assert not build_program_graph(prog).unlisted_writers_of("Big5")
    plc = _write_once(prog, Ptr=5)

    assert _cause_writers(plc, "Big5") == ["r2:"]


# ---------------------------------------------------------------------------
# A pointer the program aims outside the element
# ---------------------------------------------------------------------------

GO = Bool("Go", external=True)
HIT = Bool("Hit")


def _aimed_away() -> Program:
    big = Block("Big", TagType.INT, 1, 2000)
    ptr = Int("Ptr")
    with Program(strict=False) as prog:
        with rung():
            copy(1500, ptr)
        with rung(GO):
            copy(SOURCE, big[ptr])
        with rung(big[5] > 50):
            out(HIT)
    return prog


def _aimed_away_run() -> PLC:
    plc = PLC(_aimed_away(), dt=0.01)
    plc.step()
    plc.patch({"Go": True, "Source": 100, "Big5": 60})
    plc.step()
    assert plc.current_state.tags["Big1500"] == 100
    return plc


def test_cause_credits_no_rung_that_aims_elsewhere() -> None:
    plc = _aimed_away_run()

    assert "no rung stored this value, so it came from outside" in str(plc.cause("Big5"))


# ---------------------------------------------------------------------------
# cause() credits a write through a pointer only where the run wrote the tag
# ---------------------------------------------------------------------------


def test_cause_does_not_credit_a_pointer_write_whose_rung_did_not_run() -> None:
    prog, _big = _program()
    plc = PLC(prog, dt=0.01)
    plc.step()
    # The rung stays off.  The patch stores into Big5 and moves the copy's source.
    plc.patch({"At": 5, "Source": 100, "Big5": 100})
    plc.step()

    assert "no rung stored this value, so it came from outside" in str(plc.cause("Big5"))


def test_cause_does_not_credit_a_pointer_write_that_stored_elsewhere() -> None:
    prog, _big = _program()
    plc = PLC(prog, dt=0.01)
    plc.step()
    plc.patch({"At": 7, "Source": 100, "Write": True, "Big5": 100})
    plc.step()
    assert plc.current_state.tags["Big7"] == 100

    assert "no rung stored this value, so it came from outside" in str(plc.cause("Big5"))
