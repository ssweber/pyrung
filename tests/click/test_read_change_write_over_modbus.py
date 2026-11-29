"""A Modbus client reads a value, changes it and writes it back before a scan runs.

ClickClient does this for one TXT of a pair, and the server does it for one register of a DD
or DF. The read must return the writes that no scan has stored yet, as a CLICK does. That
includes the writes that a scan paused in the debugger has already taken.
"""

from __future__ import annotations

import asyncio

import pytest
from pyclickplc import ClickClient
from pyclickplc.banks import DataType
from pyclickplc.modbus import MODBUS_MAPPINGS, pack_value
from pyclickplc.server import ClickServer, _ClickDeviceContext

from pyrung.click import ClickBlocks, ClickDataProvider, TagMap
from pyrung.core import PLC, Block, Program, Tag, TagType, out, rung

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()


def _serve(count: int) -> tuple[PLC, ClickDataProvider]:
    letters = Block("Letter", TagType.CHAR, 1, count)
    mapping = TagMap({letters: txt.select(1, count)})
    runner = PLC(logic=[])
    return runner, ClickDataProvider(runner, mapping)


def _over_modbus(provider: ClickDataProvider, action):
    async def run():
        server = ClickServer(provider, host="127.0.0.1", port=0)
        await server.start()
        try:
            async with ClickClient("127.0.0.1", server.bound_port) as client:
                return await action(client)
        finally:
            await server.stop()

    return asyncio.run(run())


def _chars(runner: PLC, count: int) -> str:
    return "".join(runner.current_state.tags.get(f"Letter{i}", "\x00") for i in range(1, count + 1))


@pytest.mark.parametrize(
    ("start", "text"),
    [(1, "ABCDEFGH"), (2, "BCDEFGH"), (2, "BCDEFG"), (1, "ABC"), (1, "A"), (2, "B")],
)
def test_written_txts_are_all_stored(start: int, text: str):
    runner, provider = _serve(8)

    async def action(client: ClickClient) -> None:
        await client.txt.write(start, list(text))

    _over_modbus(provider, action)
    runner.step()

    stored = _chars(runner, 8)
    expected = "\x00" * (start - 1) + text
    assert stored == expected.ljust(8, "\x00")


def _serve_tag(tag_type: TagType, slots) -> tuple[PLC, ClickDataProvider]:
    block = Block("Value", tag_type, 1, 1)
    runner = PLC(logic=[])
    return runner, ClickDataProvider(runner, TagMap({block: slots}))


def test_one_register_of_a_dint_keeps_the_other_register_written_before_a_scan():
    runner, provider = _serve_tag(TagType.DINT, dd.select(1, 1))

    async def action(client: ClickClient) -> None:
        await client._write_registers(16384, [0x5678])
        await client._write_registers(16385, [0x1234])

    _over_modbus(provider, action)
    runner.step()

    assert runner.current_state.tags["Value1"] == 0x12345678


def test_one_register_of_a_real_keeps_the_other_register_written_before_a_scan():
    runner, provider = _serve_tag(TagType.REAL, df.select(1, 1))
    low, high = pack_value(1.5, DataType.FLOAT)

    async def action(client: ClickClient) -> None:
        await client._write_registers(28673, [high])
        await client._write_registers(28672, [low])

    _over_modbus(provider, action)
    runner.step()

    assert runner.current_state.tags["Value1"] == 1.5


def test_two_read_change_write_updates_of_a_word_before_a_scan_both_stick():
    runner, provider = _serve_tag(TagType.WORD, dh.select(1, 1))

    async def action(client: ClickClient) -> None:
        for bit in (0x1, 0x2):
            current = int(await client.dh[1])
            await client.dh.write(1, current | bit)

    _over_modbus(provider, action)
    runner.step()

    assert runner.current_state.tags["Value1"] == 0x3


def test_two_toggles_of_a_coil_before_a_scan_end_where_they_started():
    runner, provider = _serve_tag(TagType.BOOL, c.select(1, 1))

    async def action(client: ClickClient) -> None:
        for _ in range(2):
            await client.c.write(1, not await client.c[1])

    _over_modbus(provider, action)
    runner.step()

    assert runner.current_state.tags["Value1"] is False


def _paused_scan_over_two_txts():
    letters = Block("Letter", TagType.CHAR, 1, 2)
    lamp = Tag("Lamp", TagType.BOOL)
    with Program() as logic:
        with rung():
            out(lamp)
    runner = PLC(logic=logic)
    provider = ClickDataProvider(runner, TagMap({letters: txt.select(1, 2)}))
    context = _ClickDeviceContext(provider)
    base = MODBUS_MAPPINGS["TXT"].base
    context.setValues(16, base, [ord("A")])
    steps = runner.debug.scan_steps_debug()
    next(steps)
    return runner, provider, context, base, steps


def test_a_read_while_a_scan_is_paused_returns_the_write_that_scan_took():
    runner, provider, _context, _base, steps = _paused_scan_over_two_txts()

    assert provider.read("TXT1") == "A"
    steps.close()


def test_a_read_change_write_while_a_scan_is_paused_keeps_the_first_write():
    runner, _provider, context, base, _steps = _paused_scan_over_two_txts()

    register = context.getValues(3, base, 1)[0]
    context.setValues(16, base, [(register & 0x00FF) | (ord("B") << 8)])
    runner.debug.abandon_scan()
    runner.step()

    assert _chars(runner, 2) == "AB"


def test_tag_value_while_a_scan_is_paused_returns_the_write_that_scan_took():
    runner, _provider, _context, _base, steps = _paused_scan_over_two_txts()
    letter = Tag("Letter1", TagType.CHAR)

    with runner:
        assert letter.value == "A"
    steps.close()
