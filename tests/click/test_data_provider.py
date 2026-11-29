"""Tests for ClickDataProvider soft PLC adapter."""

from __future__ import annotations

import struct

import pytest
from pyclickplc.server import MemoryDataProvider, _answer, _ClickDeviceContext

from pyrung.click import ClickBlocks, ClickDataProvider, TagMap

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()
from pyrung.core import (
    PLC,
    Block,
    Program,
    SystemState,
    Tag,
    TagType,
    copy,
    math,
    out,
    rung,
    unpack_to_words,
)


def _write_slot_word(provider: ClickDataProvider, bank: str, start: int, word: int) -> None:
    for bit_index in range(16):
        provider.write(f"{bank}{start + bit_index:03d}", bool((word >> bit_index) & 0x1))


def _assert_slot_bits(
    provider: ClickDataProvider,
    bank: str,
    start: int,
    word: int,
) -> None:
    for bit_index in range(16):
        expected = bool((word >> bit_index) & 0x1)
        assert provider.read(f"{bank}{start + bit_index:03d}") is expected


def test_read_mapped_standalone_tag_returns_runner_state_value():
    valve = Tag("Valve", TagType.BOOL)
    mapping = TagMap({valve: c[1]})
    runner = PLC(logic=[], initial_state=SystemState().with_tags({"Valve": True}))
    provider = ClickDataProvider(runner, mapping)

    assert provider.read("C1") is True


def test_read_mapped_block_slot_falls_back_to_logical_default_when_absent():
    alarms = Block("Alarm", TagType.BOOL, 1, 2)
    mapping = TagMap({alarms: c.select(101, 102)})
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, mapping)

    assert provider.read("C101") is False


def test_read_mapped_block_slot_uses_first_class_slot_default_when_absent():
    alarms = Block("AlarmCfg", TagType.BOOL, 1, 2)
    alarms.slot(1, default=True)
    mapping = TagMap({alarms: c.select(111, 112)})
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, mapping)

    assert provider.read("C111") is True


def test_write_mapped_tag_is_deferred_until_next_scan():
    valve = Tag("Valve", TagType.BOOL)
    mapping = TagMap({valve: c[1]})
    runner = PLC(logic=[], initial_state=SystemState().with_tags({"Valve": False}))
    provider = ClickDataProvider(runner, mapping)

    provider.write("C1", True)
    assert runner.current_state.tags["Valve"] is False

    runner.step()
    assert runner.current_state.tags["Valve"] is True


def test_pending_mapped_writes_last_value_wins_on_commit():
    valve = Tag("Valve", TagType.BOOL)
    mapping = TagMap({valve: c[1]})
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, mapping)

    provider.write("C1", False)
    provider.write("c1", True)
    runner.step()

    assert runner.current_state.tags["Valve"] is True


def test_block_slot_mapping_reads_and_writes_use_correct_logical_slot_name():
    alarms = Block("Alarm", TagType.BOOL, 1, 2)
    mapping = TagMap({alarms: c.select(101, 102)})
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, mapping)

    provider.write("C102", True)
    runner.step()

    assert runner.current_state.tags["Alarm2"] is True
    assert provider.read("C102") is True


def test_unmapped_addresses_delegate_to_fallback_provider():
    valve = Tag("Valve", TagType.BOOL)
    fallback = MemoryDataProvider()
    provider = ClickDataProvider(PLC(logic=[]), TagMap({valve: c[1]}), fallback=fallback)

    provider.write("DS1", 42)

    assert provider.read("DS1") == 42
    assert fallback.read("DS1") == 42


def test_xd0_reflects_x001_to_x016_bit_image():
    provider = ClickDataProvider(PLC(logic=[]), TagMap())
    _write_slot_word(provider, "X", 1, 0xA55A)
    assert provider.read("XD0") == 0xA55A


def test_xd0u_reflects_x021_to_x036_bit_image():
    provider = ClickDataProvider(PLC(logic=[]), TagMap())
    _write_slot_word(provider, "X", 21, 0x0F0F)
    assert provider.read("XD0u") == 0x0F0F


def test_xd1_reflects_x101_to_x116_bit_image():
    provider = ClickDataProvider(PLC(logic=[]), TagMap())
    _write_slot_word(provider, "X", 101, 0xC33C)
    assert provider.read("XD1") == 0xC33C


def test_yd0_reflects_y001_to_y016_bit_image():
    provider = ClickDataProvider(PLC(logic=[]), TagMap())
    _write_slot_word(provider, "Y", 1, 0x55AA)
    assert provider.read("YD0") == 0x55AA


def test_write_yd0_updates_y001_to_y016_on_next_scan():
    outputs = Block("Out", TagType.BOOL, 1, 16)
    mapping = TagMap({outputs: y.select(1, 16)})
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, mapping)

    provider.write("YD0", 0xA55A)
    assert provider.read("YD0") == 0xA55A

    runner.step()
    _assert_slot_bits(provider, "Y", 1, 0xA55A)
    assert provider.read("YD0") == 0xA55A


def test_write_yd0u_updates_y021_to_y036_on_next_scan():
    outputs = Block("UpperOut", TagType.BOOL, 1, 16)
    mapping = TagMap({outputs: y.select(21, 36)})
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, mapping)

    provider.write("YD0u", 0x5AA5)
    assert provider.read("YD0u") == 0x5AA5

    runner.step()
    _assert_slot_bits(provider, "Y", 21, 0x5AA5)
    assert provider.read("YD0u") == 0x5AA5


def test_write_xd0_raises_value_error():
    provider = ClickDataProvider(PLC(logic=[]), TagMap())
    with pytest.raises(ValueError):
        provider.write("XD0", 0x1234)


def test_yd_write_can_be_overwritten_by_rung_outputs_in_same_scan():
    drive = Tag("Drive", TagType.BOOL)
    mapping = TagMap({drive: y[1]})

    with Program() as logic:
        with rung():
            out(drive)

    runner = PLC(logic=logic, initial_state=SystemState().with_tags({"Drive": False}))
    provider = ClickDataProvider(runner, mapping)
    provider.write("YD0", 0)

    runner.step()
    assert provider.read("Y001") is True
    assert provider.read("YD0") == 0x0001


def test_yd_read_normalizes_case_and_format():
    provider = ClickDataProvider(PLC(logic=[]), TagMap())
    provider.write("y1", True)
    provider.write("Y021", True)
    provider.write("Y036", True)

    assert provider.read("yd0") == 0x0001
    assert provider.read("YD0") == 0x0001
    assert provider.read("yd0u") == 0x8001


def test_non_xy_writes_read_back_at_once_and_reach_the_tags_on_the_next_scan():
    valve = Tag("Valve", TagType.BOOL)
    letter = Tag("Letter", TagType.CHAR)
    mapping = TagMap({valve: c[1], letter: txt[1]})
    fallback = MemoryDataProvider()
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, mapping, fallback=fallback)

    provider.write("C1", True)
    provider.write("DS1", 42)
    provider.write("TXT1", "A")

    assert provider.read("C1") is True
    assert provider.read("DS1") == 42
    assert provider.read("TXT1") == "A"
    assert "Letter" not in runner.current_state.tags

    runner.step()
    assert provider.read("C1") is True
    assert provider.read("DS1") == 42
    assert provider.read("TXT1") == "A"


def test_mapped_txt_write_reads_back_before_the_next_scan():
    letter = Tag("Letter", TagType.CHAR)
    mapping = TagMap({letter: txt[1]})
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, mapping)

    provider.write("TXT1", "A")
    assert provider.read("TXT1") == "A"
    assert "Letter" not in runner.current_state.tags

    runner.step()
    assert provider.read("TXT1") == "A"
    assert runner.current_state.tags["Letter"] == "A"


def test_address_normalization_supports_case_and_zero_padding():
    valve = Tag("Valve", TagType.BOOL)
    input_1 = Tag("Input1", TagType.BOOL)
    mapping = TagMap({valve: c[1], input_1: x[1]})
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, mapping)

    provider.write("c1", True)
    provider.write("x1", True)
    runner.step()

    assert provider.read("C1") is True
    assert provider.read("X001") is True


def test_mapped_read_uses_slot_or_tag_default_when_absent():
    counts = Block("Count", TagType.INT, 1, 1)
    counts.slot(1, default=9)
    total = Tag("Total", TagType.INT, default=4)
    mapping = TagMap({counts: ds.select(1, 1), total: ds[2]})
    provider = ClickDataProvider(PLC(logic=[]), mapping)

    assert provider.read("DS1") == 9
    assert provider.read("DS2") == 4


def test_mapped_runtime_validation_matches_fallback_behavior():
    count = Tag("Count", TagType.INT)
    mapping = TagMap({count: ds[1]})
    provider = ClickDataProvider(PLC(logic=[]), mapping)

    baseline = MemoryDataProvider()
    with pytest.raises(ValueError) as expected_error:
        baseline.write("DS1", True)

    with pytest.raises(ValueError) as mapped_error:
        provider.write("DS1", True)

    assert str(mapped_error.value) == str(expected_error.value)


def test_runner_getter_follows_the_current_runner():
    valve = Tag("Valve", TagType.BOOL)
    current = {"runner": PLC(logic=[], initial_state=SystemState().with_tags({"Valve": True}))}
    provider = ClickDataProvider(lambda: current["runner"], TagMap({valve: c[1]}))
    assert provider.read("C1") is True

    current["runner"] = PLC(logic=[])
    provider.write("C1", True)
    assert dict(current["runner"].pending_patches) == {"Valve": True}


def test_blocks_serve_bank_slots_without_tag_map_entries():
    bx, by, bc, bt, bct, bsc, bds, *_rest = blocks = ClickBlocks()
    bx.slot(3, name="Start_PB")
    runner = PLC(logic=[], initial_state=SystemState().with_tags({"Start_PB": True, "DS7": 12}))
    provider = ClickDataProvider(runner, TagMap(), blocks=blocks)

    assert provider.read("X003") is True
    assert provider.read("DS7") == 12
    assert provider.tag_name("x3") == "Start_PB"
    assert provider.tag_name("DS7") == "DS7"
    assert provider.tag_name("T1") == "T1"
    assert provider.tag_name("TD1") is None  # an accumulator needs a TagMap entry
    assert provider.tag_name("XD0") is None  # word image, not a tag

    provider.write("X003", False)
    assert dict(runner.pending_patches) == {"Start_PB": False}


def test_stop_command_calls_on_stop_hook_instead_of_runner_stop():
    runner = PLC(logic=[])
    calls: list[str] = []
    provider = ClickDataProvider(runner, TagMap(), on_stop=lambda: calls.append("stop"))

    provider.write("SC50", True)

    assert calls == ["stop"]
    assert runner.mode == "run"


def test_a_real_holding_inf_reads_as_inf_and_a_nan_write_is_accepted():
    import math

    level = Tag("Level", TagType.REAL)
    mapping = TagMap({level: df[1]})
    runner = PLC(logic=[])
    provider = ClickDataProvider(runner, mapping)
    runner.patch({"Level": math.inf})
    runner.step()

    assert provider.read("DF1") == math.inf
    provider.write("DF1", math.nan)
    runner.step()
    assert math.isnan(provider.read("DF1"))


# -- Behind pyclickplc's Modbus server, as a CLICK answered ---------------------------------
# A CLICK C2-03CPU with firmware 4.00 was observed to answer each request below this way.

DF1 = 28672


def _server(provider: ClickDataProvider):
    """Return a function that sends a request PDU to pyclickplc's server and returns its answer."""
    context = _ClickDeviceContext(provider)
    return lambda pdu: _answer(context, pdu)


def _registers(answer: bytes) -> list[int]:
    return list(struct.unpack(f">{answer[1] // 2}H", answer[2:]))


def _words(value: float) -> list[int]:
    return list(struct.unpack("<HH", struct.pack("<f", value)))


@pytest.mark.parametrize("bits", [0x7FC00000, 0xFFC00000, 0x7F800001])
def test_a_real_holding_any_nan_serves_its_own_bits(bits):
    level = Tag("Level", TagType.REAL)
    runner = PLC(logic=[])
    send = _server(ClickDataProvider(runner, TagMap({level: df[1]})))
    nan = struct.unpack("<f", struct.pack("<I", bits))[0]
    runner.patch({"Level": nan})
    runner.step()

    assert _registers(send(struct.pack(">BHH", 3, DF1, 2))) == _words(nan)


def test_a_nan_that_a_math_computes_reads_all_ones():
    # A CLICK reads 0xFFFF:0xFFFF from a DF that Inf - Inf filled (modbus_raw/staged_nan).
    inf = Tag("Inf", TagType.REAL)
    level = Tag("Level", TagType.REAL)
    with Program() as logic:
        with rung():
            math(inf - inf, level)
            copy(inf - inf, df[3])
    runner = PLC(logic=logic)
    send = _server(ClickDataProvider(runner, TagMap({level: df[1], inf: df[2]}), blocks=(df,)))
    request = struct.pack(">BHHB2H", 16, DF1 + 2, 2, 4, 0x0000, 0x7F80)
    assert send(request) == request[:5]
    runner.step()

    assert (
        _registers(send(struct.pack(">BHH", 3, DF1, 6)))
        == [0xFFFF, 0xFFFF, 0, 0x7F80] + [0xFFFF] * 2
    )


def test_an_unpack_copy_of_a_nan_that_a_client_wrote_keeps_its_bits():
    # A CLICK unpacks the NaN 0x0000:0x7FC0 to those words (modbus_raw/df_quiet_nan).
    level = Tag("Level", TagType.REAL)
    with Program() as logic:
        with rung():
            unpack_to_words(level, dh.select(1, 2))
            copy(level, df[2])
    runner = PLC(logic=logic)
    send = _server(ClickDataProvider(runner, TagMap({level: df[1]}), blocks=(dh, df)))
    request = struct.pack(">BHHB2H", 16, DF1, 2, 4, 0x0000, 0x7FC0)
    assert send(request) == request[:5]
    runner.step()

    assert _registers(send(struct.pack(">BHH", 3, 24576, 2))) == [0x0000, 0x7FC0]
    assert _registers(send(struct.pack(">BHH", 3, DF1, 4))) == [0x0000, 0x7FC0] * 2


def test_a_df_word_written_alone_keeps_the_other_word():
    level = Tag("Level", TagType.REAL)
    runner = PLC(logic=[])
    send = _server(ClickDataProvider(runner, TagMap({level: df[1]})))
    read = struct.pack(">BHH", 3, DF1, 2)
    # The high word of a NaN, then 2.5 one word at a time, low word first.
    for offset, word, after in (
        (1, 0x7FC0, [0x0000, 0x7FC0]),
        (0, 0x0000, [0x0000, 0x7FC0]),
        (1, 0x4020, [0x0000, 0x4020]),
    ):
        request = struct.pack(">BHH", 6, DF1 + offset, word)
        assert send(request) == request
        runner.step()
        assert _registers(send(read)) == after
    assert runner.current_state.tags["Level"] == 2.5


def test_a_write_to_an_x_t_or_ct_bit_is_stored_and_a_rung_reads_it():
    with Program() as logic:
        with rung(t[1]):
            out(c[1])
        with rung(ct[1]):
            out(c[2])
    runner = PLC(logic=logic)
    provider = ClickDataProvider(runner, TagMap(), blocks=(x, c, t, ct))
    send = _server(provider)
    coils = {"X1": 0, "T1": 45056, "CT1": 49152}
    for coil in coils.values():
        request = struct.pack(">BHH", 5, coil, 0xFF00)
        assert send(request) == request
    runner.step()

    # A CLICK read X001 as 0, because its input scan rewrites it.  pyrung has no input scan.
    for coil in coils.values():
        assert send(struct.pack(">BHH", 2, coil, 1)) == bytes([2, 1, 1])
    assert (provider.read("C1"), provider.read("C2")) == (True, True)


def test_gap_coils_store_and_the_registers_past_xd8_and_yd8_read_0():
    runner = PLC(logic=[])
    send = _server(ClickDataProvider(runner, TagMap(), blocks=(x, y)))
    # Y115 and Y116, the 16 gap coils after them, then Y201 and Y202.
    request = struct.pack(">BHHB3B", 15, 8238, 20, 3, 0xFF, 0xFF, 0x0F)
    assert send(request) == request[:5]
    # Unit 17 of slot 1, after X116.
    request = struct.pack(">BHH", 5, 48, 0xFF00)
    assert send(request) == request
    runner.step()

    assert send(struct.pack(">BHH", 1, 8238, 20)) == bytes([1, 3, 0xFF, 0xFF, 0x0F])
    assert send(struct.pack(">BHH", 2, 48, 1)) == bytes([2, 1, 1])
    assert _registers(send(struct.pack(">BHH", 4, 57344, 18))) == [0] * 18
    assert _registers(send(struct.pack(">BHH", 3, 57856 + 17, 1))) == [0]
