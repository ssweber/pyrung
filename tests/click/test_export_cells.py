"""Write each cell of a contact, coil, timer, counter, Copy family, Math, drum, shift,
search, For, Out variant, call, return, end, break, continue and raw() from its
laddercodec object.

When laddercodec cannot build the object, only an export that skips validation writes
pyrung's own text for the cell. A checked export refuses the cell.

A checked export refuses every cell that uses a tag with no CLICK address. CLICK cannot
paste such a cell. allow= cannot name CLK_BANK_UNRESOLVED, and each cell refuses the tag on
its own too. An export that skips validation writes the tag's name, such as Valves2,
because validation reads its rows.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from laddercodec import (
    BlockCopy,
    Coil,
    Contact,
    Copy,
    Drum,
    Fill,
    ForLoop,
    Math,
    OutVariant,
    Pack,
    Search,
    Shift,
    Unpack,
)

from pyrung import debounce, flasher, immediate, timed, toggle
from pyrung.click import (
    ClickBlocks,
    ModbusTcpTarget,
    TagMap,
    pyrung_to_ladder,
    raw,
    receive,
    send,
)
from pyrung.click.ladder import LadderExportError
from pyrung.click.ladder._exporter import _LadderExporter
from pyrung.click.ladder.types import _RenderError
from pyrung.click.validation import CLK_BANK_UNRESOLVED, validate_click_program
from pyrung.click.validation.families.copy import (
    block_copy_cell,
    copy_cell,
    fill_cell,
    pack_cell,
    unpack_cell,
)
from pyrung.click.validation.families.counters import counter_cell
from pyrung.click.validation.families.drums import drum_cell
from pyrung.click.validation.families.forloop import for_cell
from pyrung.click.validation.families.math import math_cell
from pyrung.click.validation.families.out_variants import out_variant_cell
from pyrung.click.validation.families.search import search_cell
from pyrung.click.validation.families.shift import shift_cell
from pyrung.click.validation.families.timers import timer_cell
from pyrung.click.validation.fields import build_cell
from pyrung.core import Block, Counter, Or, TagType, Timer, to_binary, to_text, to_value
from pyrung.core.program import (
    Program,
    blockcopy,
    break_loop,
    call,
    continue_loop,
    copy,
    count_down,
    count_up,
    end_early,
    event_drum,
    fill,
    forloop,
    math,
    off_delay,
    on_delay,
    out,
    pack_text,
    rung,
    search,
    shift,
    subroutine,
    time_drum,
    time_event_drum,
    unpack_to_bits,
)

x, y, c, t, ct, _sc, ds, dd, dh, df, _xd, _yd, _xu, _yu, td, ctd, _sd, txt = ClickBlocks()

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


def test_write_keeps_the_text_of_a_stand_in_cell(tmp_path):
    # laddercodec can't hold this text, so write() writes the rows as they are.
    bundle = pyrung_to_ladder(_unmapped_contact(), TagMap([], include_system=False), validate=False)
    bundle.write(tmp_path)
    assert "Valves2" in (tmp_path / "main.csv").read_text(encoding="utf-8")


def test_write_keeps_rows_changed_with_replace(tmp_path):
    import dataclasses

    with Program() as logic:
        with rung(x[1]):
            out(y[1])
    bundle = pyrung_to_ladder(logic, TagMap(include_system=False))
    rows = tuple(tuple("out(Y002)" if v == "out(Y001)" else v for v in r) for r in bundle.main_rows)
    dataclasses.replace(bundle, main_rows=rows).write(tmp_path)
    text = (tmp_path / "main.csv").read_text(encoding="utf-8")
    assert "out(Y002)" in text
    assert "out(Y001)" not in text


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


def _export_past_the_precheck(
    logic: Program, mapping: TagMap, monkeypatch: pytest.MonkeyPatch
) -> object:
    """Run the checked export with its precheck skipped.

    The precheck refuses CLK_BANK_UNRESOLVED whatever allow= holds. Skipping it shows that
    each cell refuses an unmapped tag on its own, in case validation misses one.
    """
    monkeypatch.setattr(_LadderExporter, "_run_precheck", lambda self, allow=(): [])
    return _LadderExporter(tag_map=mapping, program=logic).export(validate=True)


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
    build: Callable[[], None], name: str, monkeypatch: pytest.MonkeyPatch
):
    # CLICK cannot paste a cell that names no address.
    with Program() as logic:
        build()
    with pytest.raises(LadderExportError, match=f"Tag '{name}' is not mapped"):
        _export_past_the_precheck(logic, _timer_counter_map(), monkeypatch)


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
def test_warn_mode_reports_an_unmapped_pointer_as_an_error(
    build: Callable[[], None], monkeypatch: pytest.MonkeyPatch
):
    # The export refuses the pointer whatever allow= holds. So validation must report it,
    # and report it as an error, not as a hint that allow= could lift.
    with Program() as logic:
        build()
    mapping = TagMap([], include_system=False)
    report = validate_click_program(logic, mapping, mode="warn")
    assert CLK_BANK_UNRESOLVED in [f.code for f in report.errors]
    with pytest.raises(LadderExportError, match="Tag 'Levels1' is not mapped"):
        _export_past_the_precheck(logic, mapping, monkeypatch)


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


def test_a_checked_export_refuses_a_bank_named_slot_past_the_bank(
    monkeypatch: pytest.MonkeyPatch,
):
    # CLICK has DS1..DS4500, so DS9000 is not an address.
    with Program() as logic:
        with rung(x[1]):
            copy(BANK_DS[9000], ds[1])
    with pytest.raises(LadderExportError, match="Tag 'DS9000' is not mapped"):
        _export_past_the_precheck(logic, TagMap([], include_system=False), monkeypatch)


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
        _exporter()._cell(built, path="condition", source=None)
    assert caught.value.issue["message"] == f"Could not write ~Valves2: {built.error}"


def test_a_refused_cell_that_laddercodec_can_build_keeps_its_object():
    built = build_cell(lambda **allow: Coil("DS1", **allow), lambda: "pyrung's text")
    assert [str(r.code) for r in built.refusals] == ["bank-not-allowed"]
    assert built.cell is not None
    assert _exporter()._cell(built, path="instruction", source=None).to_csv() == "out(DS1)"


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


def _copy_family() -> Program:
    with Program() as logic:
        with rung(x[1]):
            copy(ds[1], txt[1], convert=to_text(termination_code="$0D"), oneshot=True)
        with rung(x[1]):
            copy(0x0F, txt[1], convert=to_binary(hex=4))
        with rung(x[1]):
            copy(3e38, df[1])
        with rung(x[1]):
            blockcopy(txt.select(1, 3), ds.select(1, 3), convert=to_value, oneshot=True)
        with rung(x[1]):
            fill(0, ds.select(1, 5), oneshot=True)
        with rung(x[1]):
            fill(5, ds.select(7, 7))
        with rung(x[1]):
            pack_text(txt.select(1, 3), ds[1], allow_whitespace=True, oneshot=True)
        with rung(x[1]):
            unpack_to_bits(ds[1], c.select(1, 16))
    return logic


# The text that the export writes for each rung of _copy_family(). A fill() of one register
# is written as a Copy. The option order is CLICK's: convert= before oneshot=.
_COPY_FAMILY_TEXT = [
    "copy(DS1,TXT1,convert=to_text(suppress_zero=1,termination_code=$0D),oneshot=1)",
    "copy(000Fh,TXT1,convert=to_binary)",
    "copy(3E+38,DF1)",
    "blockcopy(TXT1..TXT3,DS1..DS3,convert=to_value,oneshot=1)",
    "fill(0,DS1..DS5,oneshot=1)",
    "copy(5,DS7)",
    "pack_text(TXT1..TXT3,DS1,allow_whitespace=1,oneshot=1)",
    "unpack_to_bits(DS1,C1..C16)",
]


def test_copy_family_cells_are_laddercodec_text():
    boxes = _boxes(pyrung_to_ladder(_copy_family(), TagMap()))
    assert boxes == [*_COPY_FAMILY_TEXT, "end()"]


def _copy_family_cells():
    instructions = [r._instructions[0] for r in _copy_family().rungs]
    return [
        copy_cell(instructions[0], source="DS1", dest="TXT1"),
        copy_cell(instructions[1], source="000Fh", dest="TXT1"),
        copy_cell(instructions[2], source="3.0E+38", dest="DF1"),
        block_copy_cell(instructions[3], source="TXT1..TXT3", dest="DS1..DS3"),
        fill_cell(instructions[4], value="0", dest="DS1..DS5"),
        copy_cell(instructions[5], source="5", dest="DS7"),
        pack_cell(instructions[6], source="TXT1..TXT3", dest="DS1"),
        unpack_cell(instructions[7], source="DS1", dest="C1..C16"),
    ]


def test_copy_family_cells_build_laddercodec_objects():
    kinds = [type(built.cell) for built in _copy_family_cells()]
    assert kinds == [Copy, Copy, Copy, BlockCopy, Fill, Copy, Pack, Unpack]


def test_copy_family_rough_text_is_pyrung_text():
    # An export with validate=False writes this text when laddercodec builds no object.
    # It matches laddercodec's text, except that laddercodec writes a real as CLICK saves it.
    rough = [built.rough() for built in _copy_family_cells()]
    expected = [text.replace("3E+38", "3.0E+38") for text in _COPY_FAMILY_TEXT]
    assert rough == expected


def test_a_copy_family_operand_that_is_not_a_range_is_refused_with_why():
    instructions = [r._instructions[0] for r in _copy_family().rungs]
    built = block_copy_cell(instructions[3], source="[TXT1,TXT3]", dest="DS1..DS3")
    assert built.cell is None
    with pytest.raises(_RenderError) as caught:
        _exporter()._cell(built, path="instruction", source=None)
    assert caught.value.issue["message"] == (
        "Could not write blockcopy([TXT1,TXT3],DS1..DS3,convert=to_value,oneshot=1): "
        "[TXT1,TXT3] is not a range of CLICK addresses, such as DS1..DS5."
    )


def _math_family() -> Program:
    with Program() as logic:
        with rung(x[1]):
            math(ds[1] + ds[2] * 3, ds[3])
        with rung(x[1]):
            math(-dh[1] % dh[2] % dh[3], dh[4], oneshot=True)
        with rung(x[1]):
            math(df[1] * 3e38, df[2])
        with rung(x[1]):
            math(ds.select(1, 3).sum(), dd[1], oneshot=True)
    return logic


# The text that the export writes for each rung of _math_family().
_MATH_TEXT = [
    "math(DS1 + ( DS2 * 3 ),DS3,mode=decimal)",
    "math(- DH1 MOD DH2 MOD DH3,DH4,mode=hex,oneshot=1)",
    "math(DF1 * 3E+38,DF2,mode=decimal)",
    "math(SUM ( DS1 : DS3 ),DD1,mode=decimal,oneshot=1)",
]


def test_math_cells_are_laddercodec_text():
    boxes = _boxes(pyrung_to_ladder(_math_family(), TagMap()))
    assert boxes == [*_MATH_TEXT, "end()"]


def _math_cells():
    instructions = [r._instructions[0] for r in _math_family().rungs]
    formulas = [
        "DS1 + ( DS2 * 3 )",
        "- DH1 MOD DH2 MOD DH3",
        "DF1 * 3.0E+38",
        "SUM ( DS1 : DS3 )",
    ]
    dests = ["DS3", "DH4", "DF2", "DD1"]
    return [
        math_cell(instruction, formula=formula, dest=dest)
        for instruction, formula, dest in zip(instructions, formulas, dests, strict=True)
    ]


def test_math_cells_build_laddercodec_objects():
    assert [type(built.cell) for built in _math_cells()] == [Math] * 4


def test_math_rough_text_is_pyrung_text():
    # An export with validate=False writes this text when laddercodec builds no object.
    # It matches laddercodec's text, except that laddercodec writes a real as CLICK saves it.
    rough = [built.rough() for built in _math_cells()]
    assert rough == [text.replace("3E+38", "3.0E+38") for text in _MATH_TEXT]


def test_a_refused_math_formula_is_refused_with_laddercodecs_reason():
    (instruction,) = _math_family().rungs[0]._instructions
    built = math_cell(instruction, formula="DS1 + X1", dest="DS3")
    assert built.cell is None
    with pytest.raises(_RenderError) as caught:
        _exporter()._cell(built, path="instruction", source=None)
    message = str(caught.value.issue["message"])
    assert message.startswith("Could not write math(DS1 + X1,DS3,mode=decimal): ")
    assert "X001 is refused" in message


def _box_family() -> Program:
    """Return one rung each of an event drum, a time drum, a time and event drum, a shift,
    a search and a for loop."""
    with Program() as logic:
        with rung(x[1]):
            event_drum(
                outputs=[y[1], c[2]],
                events=[x[3], c[5]],
                pattern=[[1, 0], [0, 1]],
                current_step=ds[1],
                completion_flag=c[9],
            ).reset(x[4]).jump(x[5], step=ds[2]).jog(x[6])
        with rung(x[1]):
            time_drum(
                outputs=[y[1], c[2]],
                presets=[100, ds[3]],
                unit="s",
                pattern=[[1, 0], [0, 1]],
                current_step=ds[1],
                accumulator=td[1],
                completion_flag=c[9],
            ).reset(x[4])
        with rung(x[1]):
            time_event_drum(
                outputs=[y[1], c[2]],
                presets=[100, None],
                events=[None, x[3]],
                unit="h",
                pattern=[[1, 0], [1, 1]],
                current_step=ds[1],
                accumulator=td[1],
                completion_flag=c[9],
            ).reset(x[4])
        with rung(x[1]):
            shift(c.select(1, 8).reverse()).clock(x[2]).reset(x[3])
        with rung(x[1]):
            search(
                dh.select(1, 4) == 0x1A, result=ds[11], found=c[1], continuous=True, oneshot=True
            )
        with rung(x[1]):
            with forloop(ds[1], oneshot=True):
                out(y[1])
    return logic


# The text that the export writes for each box and pin of _box_family().
_BOX_TEXT = [
    "event_drum(outputs=[Y001,C2],events=[X003,C5],pattern=[[1,0],[0,1]],"
    "current_step=DS1,completion_flag=C9)",
    ".reset()",
    ".jump(DS2)",
    ".jog()",
    "time_drum(outputs=[Y001,C2],presets=[100,DS3],unit=Ts,pattern=[[1,0],[0,1]],"
    "current_step=DS1,accumulator=TD1,completion_flag=C9)",
    ".reset()",
    "time_event_drum(outputs=[Y001,C2],presets=[100,None],events=[None,X003],unit=Th,"
    "pattern=[[1,0],[1,1]],current_step=DS1,accumulator=TD1,completion_flag=C9)",
    ".reset()",
    "shift(C8..C1)",
    ".clock()",
    ".reset()",
    "search(DH1..DH4 == 1Ah,result=DS11,found=C1,continuous=1,oneshot=1)",
    "for(DS1,oneshot=1)",
    "out(Y001)",
    "next()",
]


def test_drum_shift_search_and_for_cells_are_laddercodec_text():
    boxes = _boxes(pyrung_to_ladder(_box_family(), TagMap()))
    assert boxes == [*_BOX_TEXT, "end()"]


def _box_cells():
    exporter = _LadderExporter(tag_map=TagMap(), program=Program())
    event, time, time_event, _shift, searched, loop = [
        r._instructions[0] for r in _box_family().rungs
    ]

    def render(value, attribute):
        return exporter._render_operand(value, path=attribute, source=None)

    def render_event(condition, attribute):
        return exporter._render_condition_inline(condition, path=attribute, source=None)

    return [
        *(drum_cell(drum, render, render_event) for drum in (event, time, time_event)),
        shift_cell("C8..C1"),
        search_cell(searched, table="DH1..DH4", value="1Ah", result="DS11", found="C1"),
        for_cell(loop, count="DS1"),
    ]


def test_drum_shift_search_and_for_cells_build_laddercodec_objects():
    cells = [type(built.cell) for built in _box_cells()]
    assert cells == [Drum, Drum, Drum, Shift, Search, ForLoop]


def test_drum_shift_search_and_for_rough_text_is_laddercodecs_text():
    # An export with validate=False writes the rough text when laddercodec builds no object.
    cells = _box_cells()
    assert [built.rough() for built in cells] == [built.cell.to_csv() for built in cells]


def _or_event() -> None:
    with rung(x[1]):
        event_drum(
            outputs=[y[1], c[2]],
            events=[x[3], Or(c[5], c[6])],
            pattern=[[1, 0], [0, 1]],
            current_step=ds[1],
            completion_flag=c[9],
        ).reset(x[4])


def _ds_accumulator() -> None:
    with rung(x[1]):
        time_event_drum(
            outputs=[y[1], c[2]],
            presets=[100, None],
            events=[None, x[3]],
            unit="s",
            pattern=[[1, 0], [0, 1]],
            current_step=ds[1],
            accumulator=ds[7],
            completion_flag=c[9],
        ).reset(x[4])


# laddercodec won't build these drums even when their code is allowed. Each entry holds the
# code, and a part of the text that an export without validation writes.
_DRUMS_REFUSED_UNDER_ALLOW = {
    "or-event": (_or_event, "not-an-address", "events=[X003,any(C5,C6)]"),
    "ds-accumulator": (_ds_accumulator, "bank-not-allowed", "accumulator=DS7"),
}


@pytest.mark.parametrize(
    ("build", "code", "text"),
    _DRUMS_REFUSED_UNDER_ALLOW.values(),
    ids=_DRUMS_REFUSED_UNDER_ALLOW.keys(),
)
def test_a_checked_export_refuses_a_drum_that_laddercodec_cannot_build(build, code, text):
    with Program(strict=False) as logic:
        build()
    with pytest.raises(LadderExportError, match="Could not write (time_)?event_drum"):
        pyrung_to_ladder(logic, TagMap(), allow=[code])
    rows = pyrung_to_ladder(logic, TagMap(), validate=False).main_rows
    assert any(text in cell for row in rows for cell in row)


@pytest.mark.parametrize(
    ("build", "code", "text"),
    _DRUMS_REFUSED_UNDER_ALLOW.values(),
    ids=_DRUMS_REFUSED_UNDER_ALLOW.keys(),
)
def test_warn_mode_reports_a_drum_refused_under_allow_as_an_error(build, code, text):
    with Program(strict=False) as logic:
        build()
    report = validate_click_program(logic, TagMap(), mode="warn")
    assert [f.code for f in report.errors] == [code]
    assert not report.warnings
    assert not report.hints


def test_warn_mode_reports_a_drum_event_that_allow_lifts_as_a_hint():
    with Program(strict=False) as logic:
        with rung(x[1]):
            event_drum(
                outputs=[y[1], c[2]],
                events=[x[3], ~c[5]],
                pattern=[[1, 0], [0, 1]],
                current_step=ds[1],
                completion_flag=c[9],
            ).reset(x[4])
    report = validate_click_program(logic, TagMap(), mode="warn")
    assert [f.code for f in report.hints] == ["not-an-address"]
    assert not report.warnings


Delays = Timer.clone("Delays", count=4)


def _delay_map() -> TagMap:
    return TagMap(
        [
            Delays._blocks["Done"].map_to(t.select(1, 4)),
            Delays._blocks["Acc"].map_to(td.select(1, 4)),
        ],
        include_system=False,
    )


_RAW_EMAIL = 'raw(Email,0x2737,1,6235="TEST",607c=C1,3218=9748,0000=)'


def _other_cells() -> Program:
    """Return a rung each of the Out variants, a call, an early end, a loop with a break
    and a continue, and a raw Email."""
    with Program() as logic:
        with rung(x[1]):
            toggle(y[1])
        with rung(x[1]):
            toggle(immediate(y[2]))
        with rung(x[1]):
            debounce(y[3], on=(Delays[1], 500), off=(Delays[2], ds[1]), unit="sec")
        with rung(x[1]):
            flasher(y[4], on=(Delays[3], 5), off=(Delays[4], 5))
        with rung(x[1]):
            timed(y[5], Delays[1], 3, "min", maintained=True)
        with rung(x[1]):
            call("Fill Tank")
        with rung(x[2]):
            end_early()
        with rung(x[1]):
            with forloop(3):
                with rung(c[1]):
                    break_loop()
                with rung(c[2]):
                    continue_loop()
        with rung(x[3]):
            raw("Email", _RAW_EMAIL.removeprefix("raw(Email,").removesuffix(")"))
        with subroutine("Fill Tank"):
            with rung(x[4]):
                out(y[6])
    return logic


def test_out_variant_control_call_and_raw_cells_are_laddercodec_text():
    bundle = pyrung_to_ladder(_other_cells(), _delay_map())
    assert _boxes(bundle) == [
        "toggle(Y001)",
        "toggle(immediate(Y002))",
        "debounce(Y003,on_acc=TD1,on_preset=500,off_acc=TD2,off_preset=DS1,unit=Ts)",
        "flasher(Y004,on_acc=TD3,on_preset=5,off_acc=TD4,off_preset=5,unit=Tms)",
        "timed(Y005,on_acc=TD1,on_preset=3,unit=Tm,maintained=1)",
        'call("Fill Tank")',
        "end()",
        "for(3)",
        "break()",
        "continue()",
        "next()",
        # laddercodec writes the height of the Email box, which takes 3 rows.
        'raw(Email,0x2737,1,rows=3,sub=3,6235="TEST",607c=C1,3218=9748,0000=)',
        "end()",
    ]
    ((_name, sub_rows),) = bundle.subroutine_rows
    assert [row[-1] for row in sub_rows[1:]] == ["out(Y006)", "return()"]


def test_out_variant_rough_text_is_laddercodecs_text():
    # An export with validate=False writes the rough text when laddercodec builds no object.
    exporter = _LadderExporter(tag_map=_delay_map(), program=Program())
    rungs = _other_cells().rungs[:5]
    built = [exporter._instruction_token(r._instructions[0], path="instruction") for r in rungs]
    cells = [
        out_variant_cell(instruction, operand, timers)
        for instruction, operand, timers in zip(
            [r._instructions[0] for r in rungs],
            ["Y001", "Y002", "Y003", "Y004", "Y005"],
            [
                {},
                {},
                {"on_acc": "TD1", "on_preset": "500", "off_acc": "TD2", "off_preset": "DS1"},
                {"on_acc": "TD3", "on_preset": "5", "off_acc": "TD4", "off_preset": "5"},
                {"on_acc": "TD1", "on_preset": "3"},
            ],
            strict=True,
        )
    ]
    assert [type(cell.cell) for cell in cells] == [OutVariant] * 5
    assert [cell.rough() for cell in cells] == built


# laddercodec won't build these Out variants even when coil-time-unit is allowed. CLICK's Out
# dialog offers no such unit. Each entry holds the text that an export without validation
# writes.
_UNITS_REFUSED_UNDER_ALLOW = {
    "debounce-minutes": (
        lambda: debounce(y[1], on=(Delays[1], 5), off=(Delays[2], 5), unit="min"),
        "debounce(Y001,on_acc=TD1,on_preset=5,off_acc=TD2,off_preset=5,unit=Tm)",
    ),
    "timed-hours": (
        lambda: timed(y[1], Delays[1], 5, "hour", maintained=True),
        "timed(Y001,on_acc=TD1,on_preset=5,unit=Th,maintained=1)",
    ),
}


@pytest.mark.parametrize(
    ("write", "text"), _UNITS_REFUSED_UNDER_ALLOW.values(), ids=_UNITS_REFUSED_UNDER_ALLOW.keys()
)
def test_a_checked_export_refuses_an_out_unit_that_click_lacks(write, text):
    with Program(strict=False) as logic:
        with rung(x[1]):
            write()
    with pytest.raises(LadderExportError, match=r"Could not write (debounce|timed)\("):
        pyrung_to_ladder(logic, _delay_map(), allow=["coil-time-unit"])
    assert pyrung_to_ladder(logic, _delay_map(), validate=False).main_rows[1][-1] == text


@pytest.mark.parametrize(
    ("write", "text"), _UNITS_REFUSED_UNDER_ALLOW.values(), ids=_UNITS_REFUSED_UNDER_ALLOW.keys()
)
def test_warn_mode_reports_an_out_unit_that_click_lacks_as_an_error(write, text):
    with Program(strict=False) as logic:
        with rung(x[1]):
            write()
    report = validate_click_program(logic, _delay_map(), mode="warn")
    assert [f.code for f in report.errors] == ["coil-time-unit"]
    assert not report.warnings
    assert not report.hints


def test_allow_lifts_a_toggle_on_an_input():
    with Program(strict=False) as logic:
        with rung(x[1]):
            toggle(x[2])
    report = validate_click_program(logic, TagMap(), mode="warn")
    assert [f.code for f in report.hints] == ["bank-not-allowed"]
    bundle = pyrung_to_ladder(logic, TagMap(), allow=["bank-not-allowed"])
    assert bundle.main_rows[1][-1] == "toggle(X002)"


def test_a_checked_export_refuses_a_raw_text_that_laddercodec_cannot_read():
    with Program() as logic:
        with rung(x[1]):
            raw("Email", "0x1")
    with pytest.raises(LadderExportError, match=r"Could not write raw\(Email,0x1\)"):
        pyrung_to_ladder(logic, TagMap())
    rows = pyrung_to_ladder(logic, TagMap(), validate=False).main_rows
    assert rows[1][-1] == "raw(Email,0x1)"


def test_a_checked_export_refuses_a_call_with_a_blank_name():
    with Program() as logic:
        with rung(x[1]):
            call("")
        with subroutine(""):
            with rung(x[2]):
                out(y[1])
    with pytest.raises(LadderExportError, match="Subroutine '' has a blank name"):
        pyrung_to_ladder(logic, TagMap())
    with pytest.raises(LadderExportError, match=r'Could not write call\(""\)'):
        pyrung_to_ladder(logic, TagMap(), allow=["blank-field"])
    assert pyrung_to_ladder(logic, TagMap(), validate=False).main_rows[1][-1] == 'call("")'
