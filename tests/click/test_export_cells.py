"""Write each contact, coil, timer and counter cell from the laddercodec object that pyrung builds.

When laddercodec cannot build the object, only an export that skips validation writes
pyrung's own text for the cell. A checked export refuses the cell.

A checked export refuses every cell that uses a tag with no CLICK address, even when
CLK_BANK_UNRESOLVED is allowed. CLICK cannot paste such a cell. An export that skips
validation writes the tag's name, such as Valves2, because validation reads its rows.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from laddercodec import Coil, Contact

from pyrung.click import (
    ClickBlocks,
    ModbusTcpTarget,
    TagMap,
    pyrung_to_ladder,
    receive,
    send,
)
from pyrung.click.ladder import LadderExportError
from pyrung.click.ladder._exporter import _LadderExporter
from pyrung.click.ladder.types import _RenderError
from pyrung.click.validation import CLK_BANK_UNRESOLVED, validate_click_program
from pyrung.click.validation.families.counters import counter_cell
from pyrung.click.validation.families.timers import timer_cell
from pyrung.click.validation.fields import build_cell
from pyrung.core import Block, Counter, TagType, Timer
from pyrung.core.program import (
    Program,
    copy,
    count_down,
    count_up,
    event_drum,
    math,
    off_delay,
    on_delay,
    out,
    rung,
    search,
    shift,
)

x, y, c, t, ct, _sc, ds, dd, _dh, _df, _xd, _yd, _xu, _yu, td, ctd, *_ = ClickBlocks()

# The tag maps below leave these blocks out, so their tags have a name and no address.
VALVES = Block("Valves", TagType.BOOL, 1, 4)
LEVELS = Block("Levels", TagType.INT, 1, 4)


def _unmapped_contact() -> Program:
    with Program() as logic:
        with rung(VALVES[2]):
            out(y[1])
    return logic


def test_an_export_without_validation_writes_an_unmapped_contact_by_name():
    bundle = pyrung_to_ladder(_unmapped_contact(), TagMap([], include_system=False), validate=False)
    assert bundle.main_rows[1][1] == "Valves2"


def test_an_export_without_validation_writes_an_unmapped_coil_by_name():
    with Program() as logic:
        with rung(x[1]):
            out(VALVES[2])
    bundle = pyrung_to_ladder(logic, TagMap([], include_system=False), validate=False)
    assert "out(Valves2)" in bundle.main_rows[1]


def _contact() -> None:
    with rung(VALVES[2]):
        out(y[1])


def _coil() -> None:
    with rung(x[1]):
        out(VALVES[2])


def _timer() -> None:
    with rung(x[1]):
        on_delay(Timer[1], preset=LEVELS[2])


def _counter() -> None:
    with rung(x[1]):
        count_up(Counter[1], preset=LEVELS[2]).reset(x[2])


def _copy() -> None:
    with rung(x[1]):
        copy(LEVELS[2], ds[1])


def _math() -> None:
    with rung(x[1]):
        math(LEVELS[2] + 1, ds[1])


def _drum() -> None:
    with rung(x[1]):
        event_drum(
            outputs=[VALVES[2], y[1]],
            events=[x[2], x[3]],
            pattern=[[1, 0], [0, 1]],
            current_step=ds[10],
            completion_flag=c[2],
        ).reset(x[4])


def _shift() -> None:
    with rung(x[1]):
        shift(VALVES.select(1, 4)).clock(x[2]).reset(x[3])


def _search() -> None:
    with rung(x[1]):
        search(LEVELS.select(1, 4) == 1, result=ds[1], found=c[1])


def _send() -> None:
    with rung(x[1]):
        send(
            target=ModbusTcpTarget("plc1", "127.0.0.1", port=502, device_id=3),
            remote_start="DS1",
            source=LEVELS[2],
            sending=c[3],
            success=c[4],
            error=c[5],
            exception_response=ds[21],
        )


def _receive() -> None:
    with rung(x[1]):
        receive(
            target=ModbusTcpTarget("plc2", "127.0.0.1", port=502, device_id=4),
            remote_start="DS2",
            dest=LEVELS[2],
            receiving=c[6],
            success=c[7],
            error=c[8],
            exception_response=ds[23],
        )


@pytest.mark.parametrize(
    ("build", "name"),
    [
        (_contact, "Valves2"),
        (_coil, "Valves2"),
        (_timer, "Levels2"),
        (_counter, "Levels2"),
        (_copy, "Levels2"),
        (_math, "Levels2"),
        (_drum, "Valves2"),
        (_shift, "Valves1"),
        (_search, "Levels1"),
        (_send, "Levels2"),
        (_receive, "Levels2"),
    ],
    ids=lambda value: value.__name__.lstrip("_") if callable(value) else None,
)
def test_a_checked_export_refuses_an_unmapped_tag_in_every_cell(
    build: Callable[[], None], name: str
):
    # CLICK cannot paste a cell that names no address, so allow= does not let it through.
    with Program() as logic:
        build()
    with pytest.raises(LadderExportError, match=f"Tag '{name}' is not mapped"):
        pyrung_to_ladder(logic, _timer_counter_map(), allow=[CLK_BANK_UNRESOLVED])


def _pointer_copy_source() -> None:
    with rung(x[1]):
        copy(ds[LEVELS[1]], ds[200])


def _pointer_copy_dest() -> None:
    with rung(x[1]):
        copy(5, ds[LEVELS[1]])


def _pointer_compare() -> None:
    with rung(ds[LEVELS[1]] == 5):
        out(y[1])


@pytest.mark.parametrize(
    "build",
    [_pointer_copy_source, _pointer_copy_dest, _pointer_compare],
    ids=lambda build: build.__name__.lstrip("_"),
)
def test_warn_mode_reports_an_unmapped_pointer_as_a_warning(build: Callable[[], None]):
    # The export refuses the pointer even when every finding is allowed. So validation
    # must report it, and report it as a warning, not as a hint that allow= could lift.
    with Program() as logic:
        build()
    mapping = TagMap([], include_system=False)
    report = validate_click_program(logic, mapping, mode="warn")
    assert CLK_BANK_UNRESOLVED in [f.code for f in report.warnings]
    allow = {f.code for f in report.hints} | {CLK_BANK_UNRESOLVED}
    with pytest.raises(LadderExportError, match="Tag 'Levels1' is not mapped"):
        pyrung_to_ladder(logic, mapping, allow=sorted(allow))


def test_a_pointer_mapped_outside_ds_still_gets_pointer_not_ds():
    # Validation stops at the missing address. Once the pointer has one, laddercodec
    # judges its bank again.
    counts = Block("Counts", TagType.DINT, 1, 4)
    with Program() as logic:
        with rung(x[1]):
            copy(ds[counts[1]], ds[200])
    mapping = TagMap([counts.map_to(dd.select(1, 4))], include_system=False)
    report = validate_click_program(logic, mapping, mode="warn")
    assert [f.code for f in report.hints] == ["pointer-not-ds"]


# These unmapped blocks are named after CLICK banks, so a slot's name looks like an address.
BANK_DS = Block("DS", TagType.INT, 1, 9999)
BANK_C = Block("C", TagType.BOOL, 1, 5000)
BANK_XD = Block("XD", TagType.WORD, 0, 8)


def test_a_checked_export_refuses_a_bank_named_slot_past_the_bank():
    # CLICK has DS1..DS4500, so DS9000 is not an address.
    with Program() as logic:
        with rung(x[1]):
            copy(BANK_DS[9000], ds[1])
    with pytest.raises(LadderExportError, match="Tag 'DS9000' is not mapped"):
        pyrung_to_ladder(logic, TagMap([], include_system=False), allow=[CLK_BANK_UNRESOLVED])


def test_a_bank_named_slot_inside_the_bank_is_written_as_its_address():
    with Program() as logic:
        with rung(BANK_C[3]):
            copy(BANK_DS[3], ds[1])
        with rung(x[1]):
            copy(BANK_XD[1], ds[2])
    bundle = pyrung_to_ladder(logic, TagMap([], include_system=False))
    assert _boxes(bundle)[:2] == ["copy(DS3,DS1)", "copy(XD1,DS2)"]
    assert bundle.main_rows[1][1] == "C3"


def _exporter() -> _LadderExporter:
    return _LadderExporter(tag_map=TagMap([], include_system=False), program=Program())


def test_an_unbuildable_cell_is_refused_with_laddercodec_error():
    built = build_cell(lambda **allow: Contact("Valves2", kind="nc", **allow), lambda: "~Valves2")
    assert built.cell is None
    with pytest.raises(_RenderError) as caught:
        _exporter()._cell_text(built, path="condition", source=None)
    assert caught.value.issue["message"] == f"Could not write ~Valves2: {built.error}"


def test_a_refused_cell_that_laddercodec_can_build_keeps_its_object():
    built = build_cell(lambda **allow: Coil("DS1", **allow), lambda: "pyrung's text")
    assert [str(r.code) for r in built.refusals] == ["bank-not-allowed"]
    assert built.cell is not None
    assert _exporter()._cell_text(built, path="instruction", source=None) == "out(DS1)"


def _timer_counter_map() -> TagMap:
    return TagMap(
        [
            Timer._blocks["Done"].map_to(t.select(1, 1)),
            Timer._blocks["Acc"].map_to(td.select(1, 1)),
            Counter._blocks["Done"].map_to(ct.select(1, 1)),
            Counter._blocks["Acc"].map_to(ctd.select(1, 1)),
        ],
        include_system=False,
    )


def _timers_and_counters() -> tuple[Program, TagMap]:
    mapping = _timer_counter_map()
    with Program() as logic:
        with rung(x[1]):
            on_delay(Timer[1], preset=100).reset(x[2])
        with rung(x[1]):
            off_delay(Timer[1], preset=ds[1], unit="Ts")
        with rung(x[1]):
            count_up(Counter[1], preset=5).down(x[3]).reset(x[2])
        with rung(x[1]):
            count_down(Counter[1], preset=-7).reset(x[2])
    return logic, mapping


def _boxes(bundle) -> list[str]:
    return [cell for row in bundle.main_rows[1:] for cell in row[1:] if "(" in cell]


def test_timer_and_counter_cells_are_laddercodec_text():
    logic, mapping = _timers_and_counters()
    assert _boxes(pyrung_to_ladder(logic, mapping)) == [
        "on_delay(T1,TD1,preset=100,unit=Tms)",
        ".reset()",
        "off_delay(T1,TD1,preset=DS1,unit=Ts)",
        "count_up(CT1,CTD1,preset=5)",
        ".down()",
        ".reset()",
        "count_down(CT1,CTD1,preset=-7)",
        ".reset()",
        "end()",
    ]


def test_timer_and_counter_cells_build_laddercodec_objects():
    logic, _mapping = _timers_and_counters()
    on, off, up, down = (r._instructions[0] for r in logic.rungs)
    built = timer_cell(on, done="T1", accumulator="TD1", preset="100", unit="Tms")
    assert built.cell.retained is True
    built = timer_cell(off, done="T1", accumulator="TD1", preset="DS1", unit="Ts")
    assert (built.cell.kind, built.cell.retained) == ("off_delay", False)
    built = counter_cell(up, done="CT1", accumulator="CTD1", preset="5")
    assert (built.cell.kind, built.cell.down_enabled) == ("count_up", True)
    built = counter_cell(down, done="CT1", accumulator="CTD1", preset="-7")
    assert built.cell.kind == "count_down"


def test_timer_and_counter_rough_text_is_pyrung_text():
    # An export with validate=False writes this text when laddercodec builds no object.
    logic, _mapping = _timers_and_counters()
    on, off, up, down = (r._instructions[0] for r in logic.rungs)
    rough = [
        timer_cell(on, done="T1", accumulator="TD1", preset="100", unit="Tms").rough(),
        timer_cell(off, done="T1", accumulator="TD1", preset="DS1", unit="Ts").rough(),
        counter_cell(up, done="CT1", accumulator="CTD1", preset="5").rough(),
        counter_cell(down, done="CT1", accumulator="CTD1", preset="-7").rough(),
    ]
    assert rough == [
        "on_delay(T1,TD1,preset=100,unit=Tms)",
        "off_delay(T1,TD1,preset=DS1,unit=Ts)",
        "count_up(CT1,CTD1,preset=5)",
        "count_down(CT1,CTD1,preset=-7)",
    ]


def test_an_allowed_timer_preset_refusal_writes_laddercodec_text():
    # laddercodec refuses a preset above 32767. With that code allowed, the export writes
    # laddercodec's text for the Timer.
    with Program() as logic:
        with rung(x[1]):
            off_delay(Timer[1], preset=40000, unit="Th")
    mapping = _timer_counter_map()
    with pytest.raises(LadderExportError, match="constant-out-of-range"):
        pyrung_to_ladder(logic, mapping)
    bundle = pyrung_to_ladder(logic, mapping, allow=["constant-out-of-range"])
    assert _boxes(bundle)[0] == "off_delay(T1,TD1,preset=40000,unit=Th)"
