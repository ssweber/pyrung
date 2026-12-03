"""Check that an ``sc`` or ``sd`` slot and the system tag at its address are one value."""

from __future__ import annotations

import csv
from datetime import datetime
from types import SimpleNamespace

import pytest

from pyrung.circuitpy import P1AM, generate_circuitpy
from pyrung.circuitpy.codegen import compile_kernel
from pyrung.click import (
    ClickBlocks,
    ClickDataProvider,
    LadderExportError,
    TagMap,
    ladder_to_pyrung,
    pyrung_to_ladder,
)
from pyrung.click.system_mappings import SYSTEM_CLICK_SLOTS
from pyrung.core import (
    PLC,
    Bool,
    Int,
    Program,
    blockcopy,
    copy,
    fill,
    math,
    out,
    pack_bits,
    rung,
    search,
    system,
)
from pyrung.core.compiled_plc import CompiledPLC
from tests.circuitpy.test_codegen import _context_for_program, _run_single_scan_source
from tests.circuitpy.test_system_points import _StubBase

NOW = datetime(2026, 12, 3, 11, 30, 15)
CLOCK = [12, 3, 5, 11, 30, 15]


@pytest.fixture
def b():
    return ClickBlocks()


@pytest.fixture(params=[PLC, CompiledPLC])
def engine(request):
    return request.param


def _start(engine, body, **values):
    with Program(strict=False) as logic:
        body()
    plc = engine(logic, dt=0.01)
    plc.set_rtc(NOW)
    if values:
        plc.patch(values)
    return plc


def _tags(plc, *names):
    return [plc.current_state.tags.get(name) for name in names]


def _ds(plc, first, count):
    return _tags(plc, *(f"DS{n}" for n in range(first, first + count)))


def test_each_mapped_slot_is_its_system_tag(b):
    for slot in SYSTEM_CLICK_SLOTS:
        bank = b.sc if slot.hardware.name.startswith("SC") else b.sd
        tag = bank[int(slot.hardware.name[2:])]
        assert (tag.name, tag.type, tag.default, tag.retentive) == (
            slot.logical.name,
            slot.logical.type,
            slot.logical.default,
            slot.logical.retentive,
        )
        assert TagMap().resolve(tag) == slot.hardware.name
    assert b.sd[2].name == "SD2"


def test_the_shared_system_tag_is_not_changed_by_a_bank(b):
    assert b.sd[21] is not ClickBlocks().sd[21]
    assert getattr(system.rtc.month, "_pyrung_block", None) is None


def _write_csv(path, rows):
    header = ["marker", *(chr(65 + i) if i < 26 else f"A{chr(39 + i)}" for i in range(31)), "AF"]
    lines = [header]
    lines += [["R", contact, *["-"] * 30, af] for contact, af in rows]
    with open(path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(lines)


def test_an_import_of_a_clock_range_exports_and_imports_again(tmp_path):
    path = tmp_path / "main.csv"
    _write_csv(
        path,
        [
            ("SD21==3", "out(C1)"),
            ("X001", "blockcopy(SD21..SD26,DS500..DS505,oneshot=1)"),
            ("SC7", "copy(SD[DS1],DS2)"),
        ],
    )
    code = ladder_to_pyrung(path)
    ns = {}
    exec(code, ns)
    bundle = pyrung_to_ladder(ns["logic"], ns["mapping"])
    again = tmp_path / "again"
    again.mkdir()
    bundle.write(again)
    assert ladder_to_pyrung(again / "main.csv") == code


def test_a_block_copy_reads_the_clock(b, engine):
    def body():
        with rung():
            blockcopy(b.sd.select(21, 26), b.ds.select(500, 505))

    plc = _start(engine, body)
    plc.step()
    assert _ds(plc, 500, 6) == CLOCK


def test_a_pointer_reads_the_clock(b, engine):
    def body():
        with rung():
            copy(b.sd[b.ds[1]], b.ds[2])
        with rung(b.sd[b.ds[1]] == 3):
            out(b.c[1])

    plc = _start(engine, body, DS1=21)
    plc.step()
    plc.patch({"DS1": 22})
    assert _ds(plc, 2, 1) == [12]
    plc.step()
    assert _ds(plc, 2, 1) == [3]
    assert _tags(plc, "C1") == [True]
    # Derived points are never stored.
    assert "rtc.day" not in plc.current_state.tags


def test_a_pointer_range_reads_the_clock(b, engine):
    def body():
        with rung():
            blockcopy(b.sd.select(b.ds[1], b.ds[2]), b.ds.select(500, 505))

    plc = _start(engine, body, DS1=21, DS2=26)
    plc.step()
    assert _ds(plc, 500, 6) == CLOCK


def test_sum_search_and_pack_read_system_values(b, engine):
    def body():
        with rung():
            math(b.sd.select(21, 26).sum(), b.ds[10])
            search(b.sd.select(21, 26) == 11, result=b.ds[11], found=b.c[1])
            pack_bits(b.sc.select(1, 16), b.dh[1])
            fill(b.sd[26], b.ds.select(20, 21))

    plc = _start(engine, body)
    plc.step()
    assert _ds(plc, 10, 2) == [sum(CLOCK), 24]
    # On the first scan SC1, SC2, SC3, SC10 and SC11 are on.
    assert _tags(plc, "DH1") == [0x0607]
    assert _ds(plc, 20, 2) == [15, 15]


def test_a_pointer_reads_a_system_bit(b, engine):
    def body():
        with rung():
            copy(b.sc[b.ds[1]], b.c[1])

    plc = _start(engine, body, DS1=2)
    plc.step()
    assert _tags(plc, "C1") == [True]
    plc.step()
    assert _tags(plc, "C1") == [False]


def test_a_pointer_reads_a_fault_flag_raised_in_the_same_scan(b, engine):
    def body():
        with rung():
            math(1 / b.ds[10], b.ds[11])
        with rung():
            copy(b.sc[b.ds[1]], b.c[1])
        with rung(system.fault.division_error):
            out(b.c[2])

    plc = _start(engine, body, DS1=40)
    plc.step()
    assert _tags(plc, "C1", "C2", "fault.division_error") == [True, True, True]
    plc.patch({"DS10": 1})
    plc.step()
    assert _tags(plc, "C1", "C2", "fault.division_error") == [False, False, False]


def test_a_range_write_sets_the_clock(b, engine):
    def body():
        with rung(b.x[1]):
            blockcopy(b.ds.select(1, 2), b.sd.select(31, 32))
            copy(2030, b.sd[29])
            out(b.sc[53])
        with rung():
            copy(b.sd[b.ds[9]], b.ds[10])

    plc = _start(engine, body, DS1=4, DS2=10, DS9=21, X001=True)
    plc.step()
    plc.patch({"X001": False})
    plc.step()
    plc.step()
    assert _ds(plc, 10, 1) == [4]
    assert _tags(plc, "rtc.new_year4", "rtc.new_month", "rtc.new_day") == [2030, 4, 10]


def test_both_engines_read_the_same_values(b):
    def body():
        with rung():
            blockcopy(b.sd.select(9, 10), b.ds.select(100, 101))
            copy(b.sd[b.ds[1]], b.ds[2])
        with rung():
            copy(b.sc[b.ds[3]], b.c[1])

    plcs = [_start(engine, body, DS1=26, DS3=5) for engine in (PLC, CompiledPLC)]
    for _ in range(150):
        for plc in plcs:
            plc.step()
        stepped, compiled = (_tags(plc, "DS100", "DS101", "DS2", "C1") for plc in plcs)
        assert stepped == compiled


def test_a_long_run_equals_stepping(b):
    def body():
        with rung():
            copy(b.sd[b.ds[1]], b.ds[2])
            blockcopy(b.sd.select(24, 26), b.ds.select(10, 12))
        with rung():
            copy(b.sc[b.ds[3]], b.c[1])

    stepped, ran = (_start(PLC, body, DS1=26, DS3=7) for _ in range(2))
    for _ in range(3000):
        stepped.step()
    ran.run(3000)
    assert _ds(ran, 2, 1) == [44]
    assert dict(ran.current_state.tags) == dict(stepped.current_state.tags)


@pytest.mark.parametrize("source", ["pointer", "range"])
def test_how_runs_a_program_that_reads_system_bits(b, source):
    def body():
        with rung():
            if source == "pointer":
                copy(b.sc[b.ds[1]], b.c[1])
            else:
                blockcopy(b.sc.select(40, 46), b.c.select(40, 46))
        with rung(b.x[1]):
            math(1 / b.ds[10], b.ds[11])
            out(b.c[2])
        with rung():
            blockcopy(b.sd.select(21, 26), b.ds.select(20, 25))

    plc = _start(PLC, body, DS1=1)
    plc.step()
    # how() answers without its facts when this kernel does not compile.
    compile_kernel(plc.program, blockless=True, proof_metadata=True)
    assert plc.how(b.c[2]).reachable


@pytest.mark.parametrize("run", ["step", "run"])
@pytest.mark.parametrize("write", ["tag", "range", "pointer"])
def test_a_write_to_a_read_only_register_is_refused(b, write, run):
    target = {
        "tag": lambda: copy(b.ds[1], b.sd[21]),
        "range": lambda: fill(5, b.sd.select(21, 22)),
        "pointer": lambda: copy(b.ds[1], b.sd[b.ds[2]]),
    }[write]

    def body():
        with rung(b.x[1]):
            target()

    plc = _start(PLC, body, DS2=21)
    plc.run(50)
    plc.patch({"X001": True})
    with pytest.raises(ValueError, match="read-only system point"):
        if run == "step":
            plc.step()
        else:
            plc.run(50)


def test_the_export_refuses_a_write_to_a_read_only_range(b):
    with Program(strict=False) as logic:
        with rung(b.x[1]):
            blockcopy(b.ds.select(1, 2), b.sd.select(21, 22))
    with pytest.raises(LadderExportError, match="SD21"):
        pyrung_to_ladder(logic, TagMap())


def test_two_values_at_one_address_are_still_a_conflict(b):
    with Program(strict=False) as logic:
        with rung(system.rtc.month == 3):
            copy(Int("SD21"), b.ds[1])
    with pytest.raises(LadderExportError, match="CLK_ADDRESS_IDENTITY_CONFLICT"):
        pyrung_to_ladder(logic, TagMap())


def test_a_slot_that_you_mapped_is_still_a_conflict_with_the_system_tag(b):
    first = Bool("_1st_SCAN")
    mapping = TagMap({first: b.sc[2]})
    with Program(strict=False) as logic:
        with rung(first, system.sys.first_scan):
            out(b.c[1])
    with pytest.raises(LadderExportError, match="CLK_ADDRESS_IDENTITY_CONFLICT"):
        pyrung_to_ladder(logic, mapping)


def test_the_soft_plc_serves_what_a_range_wrote(b):
    def body():
        with rung():
            blockcopy(b.ds.select(1, 2), b.sd.select(31, 32))
            blockcopy(b.sd.select(21, 22), b.ds.select(5, 6))

    plc = _start(PLC, body, DS1=4, DS2=10)
    provider = ClickDataProvider(plc, TagMap(), blocks=b)
    plc.step()
    assert [provider.read(a) for a in ("SD31", "SD32", "SD21", "DS5")] == [4, 10, 12, 12]
    provider.write("SD29", 2031)
    plc.step()
    assert b.sd[29].name in plc.current_state.tags
    assert _tags(plc, b.sd[29].name) == [2031]
    with pytest.raises(ValueError, match="read-only system point"):
        provider.write("SD21", 1)


def test_the_generated_p1am_code_reads_system_values(b, monkeypatch):
    with Program(strict=False) as logic:
        with rung():
            copy(9, b.ds[1])
            copy(b.sd[b.ds[1]], b.ds[2])
            blockcopy(b.sc.select(1, 2), b.c.select(1, 2))
            math(b.sd.select(9, 9).sum() + 100, b.ds[3])
    hw = P1AM()
    hw.slot(1, "P1-08SIM")
    result = generate_circuitpy(logic, hw, target_scan_ms=1.0, runstop=None)
    namespace = _run_single_scan_source(
        result.code, monkeypatch, _StubBase(), runtime_source=result.runtime, scans=3
    )
    ctx = _context_for_program(logic, hw)

    def read(tag):
        return eval(ctx.symbol_for_tag(tag), {}, SimpleNamespace(**namespace).__dict__)

    assert [read(tag) for tag in (b.ds[2], b.ds[3], b.c[1], b.c[2])] == [2, 102, True, False]
