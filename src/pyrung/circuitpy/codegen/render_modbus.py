"""CircuitPython Modbus rendering helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pyclickplc.addresses import format_address_display, parse_address
from pyclickplc.banks import BANKS, DataType
from pyclickplc.modbus import MODBUS_MAPPINGS, plc_to_modbus

from pyrung.circuitpy.codegen._constants import _STORE_TYPE_HELPERS
from pyrung.circuitpy.codegen._helpers import txt_byte_source, txt_char_source
from pyrung.circuitpy.codegen.context import CodegenContext
from pyrung.core.instruction.send_receive.helpers import TXT_BYTE_SHIFTS
from pyrung.core.system_points import system

#: The server reads XD and YD from the X and Y bits, not from tags mapped to them.
_WORD_BANKS = {"DS", "DD", "DH", "DF", "TD", "CTD", "TXT", "SD"}
_COIL_BANKS = {"X", "Y", "C", "T", "CT", "SC"}
#: Banks that a rung can use raw (``ds[3901]``).  The server serves them as the rung uses them.
#: System points and the XD/YD word images have their own paths.
_RAW_BANKS = frozenset(MODBUS_MAPPINGS) - {"SC", "SD", "XD", "YD"}
_XD0 = MODBUS_MAPPINGS["XD"].base
_YD0 = MODBUS_MAPPINGS["YD"].base
#: XD and YD each hold 17 registers.  XD0 and XD0u come first, then XD1..XD8, each followed
#: by a spare word.
_XY_WORDS = BANKS["XD"].max_addr - BANKS["XD"].min_addr + 1
_X0 = MODBUS_MAPPINGS["X"].base
_Y0 = MODBUS_MAPPINGS["Y"].base
#: X and Y each take 32 coils for the CPU and for each of slots 1..8.  Units 17..32 of a slot
#: are gap coils that no address names.
_XY_COILS = plc_to_modbus("X", 801)[0] + 32 - _X0
#: Banks of two-register cells (Dint, Real).  A write to half a cell reads the other half.
_WIDE_BANKS = tuple(sorted(bank for bank, mapping in MODBUS_MAPPINGS.items() if mapping.width == 2))


def _modbus_spans(is_coil: bool) -> tuple[tuple[int, int], ...]:
    """Return the Modbus addresses of CLICK's coil or register banks, as merged ranges.

    Where nothing is stored, the server reads 0, as a CLICK does for memory that nothing
    wrote.  X and Y run to unit 32 of slot 8, because a CLICK reads OFF in units 17..32 of
    every slot.  The ranges leave out XD and YD, because the generated code serves them first.
    """
    spans: list[tuple[int, int]] = []
    for bank, mapping in MODBUS_MAPPINGS.items():
        if mapping.is_coil != is_coil or bank in ("XD", "YD"):
            continue
        cfg = BANKS[bank]
        if bank in ("X", "Y"):
            last = plc_to_modbus(bank, 801)[0] + 31
        else:
            end, width = plc_to_modbus(bank, cfg.max_addr)
            last = end + width - 1
        spans.append((mapping.base, last))
    merged: list[tuple[int, int]] = []
    for lo, hi in sorted(spans):
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return tuple(merged)


def _cell_runs(ctx: CodegenContext, is_coil: bool) -> list[tuple[str, str, int, int, int]]:
    """Return ``(bank, array, first, last, index)`` for each run of raw CLICK cells in the code.

    A pointer or a block instruction (``ds[Ptr]``, ``fill(0, c.select(1, 100))``) makes the
    code keep a bank's cells in an array, and the server serves each of them as a CLICK does.
    Modbus addresses *first..last* hold the cells from *index* on.  A TXT register holds two
    cells.
    """
    runs: list[tuple[str, str, int, int, int]] = []
    for binding in ctx.emitted_bindings():
        bank = binding.block.name
        if (
            bank not in _RAW_BANKS
            or MODBUS_MAPPINGS[bank].is_coil != is_coil
            or binding.block_id in ctx.compact_block_map
        ):
            continue
        symbol = ctx.block_symbols[binding.block_id]
        step = 2 if bank == "TXT" else 1
        cfg = BANKS[bank]
        ranges = cfg.valid_ranges or ((cfg.min_addr, cfg.max_addr),)
        for addr in binding.valid_addresses or range(binding.start, binding.end + 1):
            # A block can start below the bank (``DS0``), and that cell has no register.
            if not any(lo <= addr <= hi for lo, hi in ranges):
                continue
            if bank == "TXT" and (addr % 2 == 0 or addr + 1 > binding.end):
                continue
            first, width = plc_to_modbus(bank, addr)
            index = ctx.block_index(binding.block_id, addr)
            if runs and runs[-1][:2] == (bank, symbol):
                _, _, lo, hi, base = runs[-1]
                if first == hi + 1 and index == base + (hi + 1 - lo) * step // width:
                    runs[-1] = (bank, symbol, lo, first + width - 1, base)
                    continue
            runs.append((bank, symbol, first, first + width - 1, index))
    return runs


def _raw_register_lines() -> list[str]:
    """Return the helpers that pack and unpack the registers of a raw-address job.

    The runtime library and a code.py that holds its own helpers emit the same lines.
    """
    return [
        "def _mb_client_raw_pack_register_values(values, tag_types, word_order):",
        "    if tag_types and all(_tt == 'CHAR' for _tt in tag_types):",
        "        return [",
        "            sum(",
        f"                {txt_byte_source('_c')} << _s",
        f"                for _c, _s in zip(values[_i:_i + 2], {TXT_BYTE_SHIFTS!r})",
        "            )",
        "            for _i in range(0, len(values), 2)",
        "        ]",
        "    _regs = []",
        "    for _vi in range(len(values)):",
        "        _tt = tag_types[_vi]",
        "        _v = values[_vi]",
        "        if _tt == 'DINT':",
        "            _bo = '>HH' if word_order == 'high_low' else '<HH'",
        "            _bi = '>i' if word_order == 'high_low' else '<i'",
        "            _regs.extend(struct.unpack(_bo, struct.pack(_bi, int(_v))))",
        "        elif _tt == 'REAL':",
        "            _bo = '>HH' if word_order == 'high_low' else '<HH'",
        "            _bf = '>f' if word_order == 'high_low' else '<f'",
        "            _regs.extend((0xFFFF, 0xFFFF) if _v != _v else struct.unpack(_bo, struct.pack(_bf, float(_v))))",
        "        elif _tt == 'INT':",
        "            _regs.append(struct.unpack('<H', struct.pack('<h', int(_v)))[0])",
        "        else:",
        "            _regs.append(int(_v) & 0xFFFF)",
        "    return _regs",
        "",
        "def _mb_client_raw_unpack_register_values(regs, tag_types, word_order):",
        "    if tag_types and all(_tt == 'CHAR' for _tt in tag_types):",
        "        return [",
        f"            {txt_char_source('_b')}",
        "            for _i in range(len(tag_types))",
        f"            for _b in ((int(regs[_i // 2]) >> {TXT_BYTE_SHIFTS!r}[_i % 2]) & 0xFF,)",
        "        ]",
        "    _values = []",
        "    _ri = 0",
        "    for _tt in tag_types:",
        "        if _tt == 'DINT':",
        "            _bo = '>HH' if word_order == 'high_low' else '<HH'",
        "            _bi = '>i' if word_order == 'high_low' else '<i'",
        "            _values.append(struct.unpack(_bi, struct.pack(_bo, int(regs[_ri]) & 0xFFFF, int(regs[_ri + 1]) & 0xFFFF))[0])",
        "            _ri += 2",
        "        elif _tt == 'REAL':",
        "            _bo = '>HH' if word_order == 'high_low' else '<HH'",
        "            _bf = '>f' if word_order == 'high_low' else '<f'",
        "            _values.append(struct.unpack(_bf, struct.pack(_bo, int(regs[_ri]) & 0xFFFF, int(regs[_ri + 1]) & 0xFFFF))[0])",
        "            _ri += 2",
        "        elif _tt == 'INT':",
        "            _values.append(struct.unpack('<h', struct.pack('<H', int(regs[_ri]) & 0xFFFF))[0])",
        "            _ri += 1",
        "        else:",
        "            _values.append(int(regs[_ri]) & 0xFFFF)",
        "            _ri += 1",
        "    return _values",
        "",
    ]


def _df_words(value: str) -> str:
    """Return Python source for the two Modbus words of the float in *value*, low word first.

    Every NaN goes out as 0xFFFF:0xFFFF.  CircuitPython's floats are 30 bits, so a float
    on the P1AM can't hold a NaN's bits. (A CLICK keeps the bits of a NaN that a client writes.)
    """
    return (
        f"((0xFFFF, 0xFFFF) if {value} != {value} "
        f"else struct.unpack('<HH', struct.pack('<f', float({value}))))"
    )


_BANK_DESCRIPTIONS: dict[str, str] = {
    "X": "digital inputs",
    "Y": "digital outputs",
    "C": "bit memory",
    "T": "timer done bits",
    "CT": "counter done bits",
    "SC": "system control bits",
    "DS": "int memory",
    "DD": "double-int memory",
    "DH": "hex/word memory",
    "DF": "float memory",
    "TXT": "text memory",
    "TD": "timer accumulators",
    "CTD": "counter accumulators",
    "XD": "input words",
    "YD": "output words",
    "SD": "system data",
}


@dataclass(frozen=True)
class _ModbusBackedSlot:
    bank: str
    index: int
    logical_name: str
    symbol: str
    data_type: DataType
    source: str
    default: object


def _ip_tuple_literal(value: str) -> str:
    parts = [part.strip() for part in value.split(".")]
    if len(parts) != 4:
        raise ValueError(f"Invalid IPv4 address {value!r}")
    octets: list[int] = []
    for part in parts:
        try:
            octet = int(part, 10)
        except ValueError as exc:
            raise ValueError(f"Invalid IPv4 address {value!r}") from exc
        if octet < 0 or octet > 255:
            raise ValueError(f"Invalid IPv4 address {value!r}")
        octets.append(octet)
    return repr(tuple(octets))


def _modbus_backed_slots(ctx: CodegenContext) -> tuple[_ModbusBackedSlot, ...]:
    """Return every TagMap register, then every raw CLICK register a rung uses (``ds[3901]``)."""
    if ctx.tag_map is None:
        return ()
    slots: list[_ModbusBackedSlot] = []
    served: set[tuple[str, int]] = set()
    for slot in ctx.tag_map.mapped_slots():
        tag = ctx.referenced_tags.get(slot.logical_name)
        if tag is None:
            continue
        symbol = ctx.symbol_for_tag(tag)
        served.add((slot.memory_type, slot.address))
        slots.append(
            _ModbusBackedSlot(
                bank=slot.memory_type,
                index=slot.address,
                logical_name=slot.logical_name,
                symbol=symbol,
                data_type=BANKS[slot.memory_type].data_type,
                source=slot.source,
                default=tag.default,
            )
        )
    for name, tag in ctx.referenced_tags.items():
        claim = ctx.tag_block_addresses.get(name)
        if claim is not None:
            block, addr = ctx.block_bindings[claim[0]].block, claim[1]
        else:
            # No array holds this tag. A raw register that a rung uses as a scalar
            # (``ds[3901]``) takes this branch, and only its own tag knows the register.
            block = getattr(tag, "_pyrung_block", None)
            addr = getattr(tag, "_pyrung_block_addr", 0)
        if block is None or block.name not in _RAW_BANKS:
            continue
        bank, index = parse_address(block._format_tag_name(addr))
        if (bank, index) in served:
            continue
        served.add((bank, index))
        slots.append(
            _ModbusBackedSlot(
                bank=bank,
                index=index,
                logical_name=name,
                symbol=ctx.symbol_for_tag(tag),
                data_type=BANKS[bank].data_type,
                source="user",
                default=tag.default,
            )
        )
    return tuple(sorted(slots, key=lambda item: (item.bank, item.index, item.logical_name)))


def _backing_global_for_slot(ctx: CodegenContext, slot: _ModbusBackedSlot) -> str:
    block_info = ctx.tag_block_addresses.get(slot.logical_name)
    if block_info is None:
        return slot.symbol
    block_id, _ = block_info
    return ctx.block_symbols[block_id]


def _render_ethernet_setup(ctx: CodegenContext) -> list[str]:
    if ctx.modbus_server is None and ctx.modbus_client is None:
        return []
    server = ctx.modbus_server
    lines = [
        "_mb_cs = digitalio.DigitalInOut(board.D5)",
        "_mb_spi = busio.SPI(board.SCK, MOSI=board.MOSI, MISO=board.MISO)",
        "_mb_eth = WIZNET5K(_mb_spi, _mb_cs)",
    ]
    if server is not None:
        lines.extend(
            [
                f"_mb_eth.ifconfig = ({_ip_tuple_literal(server.ip)}, {_ip_tuple_literal(server.subnet)}, {_ip_tuple_literal(server.gateway)}, {_ip_tuple_literal(server.dns)})",
            ]
        )
    lines.extend(
        [
            "_mb_pool = _mb_socketpool.SocketPool(_mb_eth)",
            "",
        ]
    )
    return lines


def _writable(slot: _ModbusBackedSlot) -> bool:
    """Return whether a Modbus write may store into *slot*.

    CLICK's Data View marks the rest of SC and SD Read Only, and the server refuses a write
    to them with exception 02.
    """
    writable = MODBUS_MAPPINGS[slot.bank].writable
    return writable is None or slot.index in writable


def _txt_pair(
    slot: _ModbusBackedSlot, reg_slots: list[_ModbusBackedSlot]
) -> tuple[int, _ModbusBackedSlot | None, _ModbusBackedSlot | None] | None:
    """Return the odd TXT of *slot*'s register and the slots of its two bytes.

    Return ``None`` for an even slot whose odd slot is served too, because the entry for
    that odd slot handles both bytes.
    """
    pair_index = (slot.index - 1) // 2 * 2 + 1

    def find(index: int) -> _ModbusBackedSlot | None:
        return next((s for s in reg_slots if s.bank == slot.bank and s.index == index), None)

    low = find(pair_index)
    if slot.index != pair_index and low is not None:
        return None
    return pair_index, low, find(pair_index + 1)


def _word_expr(data_type: DataType, symbol: str, pos: str) -> str | None:
    """Return the Modbus word at *pos* of the cell in *symbol*, or ``None`` for TXT and bits."""
    if data_type == DataType.INT:
        return f"struct.unpack('<H', struct.pack('<h', int({symbol})))[0]"
    if data_type == DataType.HEX:
        return f"(int({symbol}) & 0xFFFF)"
    if data_type == DataType.INT2:
        return f"struct.unpack('<HH', struct.pack('<i', int({symbol})))[{pos}]"
    if data_type == DataType.FLOAT:
        return f"{_df_words(symbol)}[{pos}]"
    return None


def _store_expr(data_type: DataType, symbol: str, pos: str) -> str | None:
    """Return the new value of the cell in *symbol* after ``_word`` is written at *pos*."""
    if data_type == DataType.INT:
        return "struct.unpack('<h', struct.pack('<H', _word))[0]"
    if data_type == DataType.HEX:
        return "(_word & 0xFFFF)"
    if data_type == DataType.INT2:
        old = f"struct.unpack('<HH', struct.pack('<i', int({symbol})))"
        return (
            f"struct.unpack('<i', struct.pack('<HH', _word if {pos} == 0 else {old}[0], "
            f"_word if {pos} == 1 else {old}[1]))[0]"
        )
    if data_type == DataType.FLOAT:
        old = _df_words(symbol)
        return (
            f"struct.unpack('<f', struct.pack('<HH', _word if {pos} == 0 else {old}[0], "
            f"_word if {pos} == 1 else {old}[1]))[0]"
        )
    return None


def _txt_word(low: str | None, high: str | None) -> str:
    low_expr = f"{txt_byte_source(low)} if {low} else 0" if low else "0"
    high_expr = f"{txt_byte_source(high)} if {high} else 0" if high else "0"
    return f"(({low_expr}) & 0xFF) | ((({high_expr}) & 0xFF) << 8)"


def _coil_read_chain(ctx: CodegenContext, coil_slots: list[_ModbusBackedSlot]) -> list[str]:
    lines = ["def _mb_read_coil_plc(bank, index):"]
    for slot in coil_slots:
        value = slot.symbol
        if slot.source == "system" and slot.logical_name == system.sys.mode_run.name:
            if ctx.runstop is not None:
                value = "_mode_run"
        lines.extend(
            [
                f'    if bank == "{slot.bank}" and index == {slot.index}:',
                f"        return bool({value})",
            ]
        )
    lines.extend(["    return False", ""])
    return lines


def _coil_write_chain(ctx: CodegenContext, coil_slots: list[_ModbusBackedSlot]) -> list[str]:
    writable = [slot for slot in coil_slots if _writable(slot)]
    lines = ["def _mb_write_coil_plc(bank, index, val):"]
    owners = sorted({_backing_global_for_slot(ctx, slot) for slot in writable})
    if owners:
        lines.append(f"    global {', '.join(owners)}")
    lines.append("    _value = bool(val)")
    for slot in writable:
        lines.extend(
            [
                f'    if bank == "{slot.bank}" and index == {slot.index}:',
                f"        {slot.symbol} = _value",
                "        return",
            ]
        )
    lines.append("")
    return lines


def _reg_read_chain(reg_slots: list[_ModbusBackedSlot]) -> list[str]:
    lines = ["def _mb_read_reg_plc(bank, index, reg_pos):"]
    for slot in reg_slots:
        index = slot.index
        value = _word_expr(slot.data_type, slot.symbol, "int(reg_pos)")
        if slot.data_type == DataType.TXT:
            pair = _txt_pair(slot, reg_slots)
            if pair is None:
                continue
            index, low, high = pair
            value = _txt_word(low.symbol if low else None, high.symbol if high else None)
        if value is None:
            continue
        lines.extend(
            [
                f'    if bank == "{slot.bank}" and index == {index}:',
                f"        return {value}",
            ]
        )
    lines.extend(["    return 0", ""])
    return lines


def _reg_write_chain(ctx: CodegenContext, reg_slots: list[_ModbusBackedSlot]) -> list[str]:
    writable = [slot for slot in reg_slots if _writable(slot)]
    lines = ["def _mb_write_reg_plc(bank, index, reg_pos, value):"]
    owners = sorted({_backing_global_for_slot(ctx, slot) for slot in writable})
    if owners:
        lines.append(f"    global {', '.join(owners)}")
    lines.append("    _word = int(value) & 0xFFFF")
    for slot in writable:
        if slot.data_type == DataType.TXT:
            pair = _txt_pair(slot, reg_slots)
            if pair is None:
                continue
            pair_index, low, high = pair
            lines.append(f'    if bank == "{slot.bank}" and index == {pair_index}:')
            if low is not None:
                lines.append("        _b = _word & 0xFF")
                lines.append(f"        {low.symbol} = {txt_char_source('_b')}")
            if high is not None:
                lines.append("        _b = (_word >> 8) & 0xFF")
                lines.append(f"        {high.symbol} = {txt_char_source('_b')}")
            lines.append("        return")
            continue
        store = _store_expr(slot.data_type, slot.symbol, "int(reg_pos)")
        if store is None:
            continue
        lines.extend(
            [
                f'    if bank == "{slot.bank}" and index == {slot.index}:',
                f"        {slot.symbol} = {store}",
                "        return",
            ]
        )
    lines.append("")
    return lines


def _cell_lines(ctx: CodegenContext) -> list[str]:
    """Return the functions that find and convert the raw CLICK cells kept in arrays."""
    lines = ["def _mb_coil_cell(addr):"]
    for bank, symbol, lo, hi, index in _cell_runs(ctx, True):
        lines.append(f"    if {lo} <= addr <= {hi}:")
        lines.append(f'        return "{bank}", {symbol}, addr - {lo - index}')
    lines.extend(["    return None", "", "def _mb_reg_cell(addr):"])
    reg_runs = _cell_runs(ctx, False)
    for bank, symbol, lo, hi, index in reg_runs:
        if bank == "TXT":
            cell, pos = f"(addr - {lo}) * 2 + {index}", "0"
        elif MODBUS_MAPPINGS[bank].width == 2:
            cell, pos = f"(addr - {lo}) // 2 + {index}", f"(addr - {lo}) % 2"
        else:
            cell, pos = f"addr - {lo - index}", "0"
        lines.append(f"    if {lo} <= addr <= {hi}:")
        lines.append(f'        return "{bank}", {symbol}, {cell}, {pos}')
    lines.extend(["    return None", "", "def _mb_cell_word(bank, cells, i, pos):"])
    by_type: dict[DataType, set[str]] = {}
    for run in reg_runs:
        by_type.setdefault(BANKS[run[0]].data_type, set()).add(run[0])
    kinds = [(data_type, tuple(sorted(banks))) for data_type, banks in by_type.items()]
    for data_type, banks in kinds:
        value = _word_expr(data_type, "cells[i]", "pos")
        lines.append(f"    if bank in {banks!r}:")
        lines.append(f"        return {value or _txt_word('cells[i]', 'cells[i + 1]')}")
    lines.extend(["    return 0", "", "def _mb_cell_store(bank, cells, i, pos, _word):"])
    for data_type, banks in kinds:
        store = _store_expr(data_type, "cells[i]", "pos")
        lines.append(f"    if bank in {banks!r}:")
        if store is None:
            lines.append("        _b = _word & 0xFF")
            lines.append(f"        cells[i] = {txt_char_source('_b')}")
            lines.append("        _b = (_word >> 8) & 0xFF")
            lines.append(f"        cells[i + 1] = {txt_char_source('_b')}")
        else:
            lines.append(f"        cells[i] = {store}")
    lines.extend(["    return None", ""])
    return lines


def _render_modbus_accessors(ctx: CodegenContext) -> list[str]:
    """Return the server's address map and accessors, or nothing for a program with no server."""
    if ctx.modbus_server is None:
        return []
    backed = _modbus_backed_slots(ctx)
    coil_slots = [slot for slot in backed if slot.bank in _COIL_BANKS]
    reg_slots = [slot for slot in backed if slot.bank in _WORD_BANKS]
    # Sparse reverse-lookup dicts from only the backed slots.
    coil_map: dict[int, tuple[str, int]] = {}
    for slot in coil_slots:
        addr, _ = plc_to_modbus(slot.bank, slot.index)
        coil_map[addr] = (slot.bank, slot.index)
    reg_map: dict[int, tuple[str, int, int]] = {}
    for slot in reg_slots:
        if slot.data_type == DataType.TXT:
            pair_index = (slot.index - 1) // 2 * 2 + 1
            reg_map[plc_to_modbus("TXT", pair_index)[0]] = ("TXT", pair_index, 0)
        else:
            addr, width = plc_to_modbus(slot.bank, slot.index)
            for i in range(width):
                reg_map[addr + i] = (slot.bank, slot.index, i)
    xd_end, yd_end = _XD0 + _XY_WORDS, _YD0 + _XY_WORDS
    return [
        f"_MB_COIL_MAP = {coil_map!r}",
        f"_MB_REG_MAP = {reg_map!r}",
        f"_MB_COIL_SPANS = {_modbus_spans(True)!r}",
        f"_MB_REG_SPANS = {_modbus_spans(False)!r}",
        f"_MB_SC_WRITABLE = {tuple(sorted(MODBUS_MAPPINGS['SC'].writable or ()))!r}",
        f"_MB_SD_WRITABLE = {tuple(sorted(MODBUS_MAPPINGS['SD'].writable or ()))!r}",
        f"_MB_WIDE = {_WIDE_BANKS!r}",
        # The spare YD registers store what a client wrote.
        f"_mb_yd = [0] * {_XY_WORDS}",
        # An X or Y coil that no tag holds stores what a client wrote.  The gap coils between
        # slots do too.  A CLICK keeps a write to an X that no module drives.
        f"_mb_xy_bits = bytearray({(2 * _XY_COILS + 7) // 8})",
        "",
        "def _mb_xy_bit(addr):",
        f"    if {_X0} <= addr < {_X0 + _XY_COILS}:",
        f"        return addr - {_X0}",
        f"    if {_Y0} <= addr < {_Y0 + _XY_COILS}:",
        f"        return addr - {_Y0 - _XY_COILS}",
        "    return None",
        "",
        "def _mb_in(addr, spans):",
        "    for _lo, _hi in spans:",
        "        if addr < _lo:",
        "            return False",
        "        if addr <= _hi:",
        "            return True",
        "    return False",
        "",
        *_coil_read_chain(ctx, coil_slots),
        *_coil_write_chain(ctx, coil_slots),
        *_reg_read_chain(reg_slots),
        *_reg_write_chain(ctx, reg_slots),
        "def _mb_xy_start(base, word):",
        # XD0 holds X001..X016 and XD0u X021..X036.  Register 2n is XDn and holds slot n.
        # The odd register after each XDn is a spare word.
        "    if word > 1 and word % 2:",
        "        return None",
        "    return base + word * 16",
        "",
        *_cell_lines(ctx),
        # Each address is a tag's slot (in the maps), a cell of a raw array, or nothing.
        "def _mb_coil_get(addr):",
        "    _mapped = _MB_COIL_MAP.get(addr)",
        "    if _mapped is not None:",
        "        return _mb_read_coil_plc(_mapped[0], _mapped[1])",
        "    _cell = _mb_coil_cell(addr)",
        "    if _cell is not None:",
        "        return bool(_cell[1][_cell[2]])",
        "    _bit = _mb_xy_bit(addr)",
        "    if _bit is None:",
        "        return None",
        "    return bool((_mb_xy_bits[_bit >> 3] >> (_bit & 7)) & 1)",
        "",
        "def _mb_coil_set(addr, val):",
        "    _mapped = _MB_COIL_MAP.get(addr)",
        "    if _mapped is not None:",
        "        _mb_write_coil_plc(_mapped[0], _mapped[1], val)",
        "        return",
        "    _cell = _mb_coil_cell(addr)",
        "    if _cell is not None:",
        "        _cell[1][_cell[2]] = bool(val)",
        "        return",
        "    _bit = _mb_xy_bit(addr)",
        "    if _bit is None:",
        "        return",
        "    if val:",
        "        _mb_xy_bits[_bit >> 3] |= 1 << (_bit & 7)",
        "    else:",
        "        _mb_xy_bits[_bit >> 3] &= ~(1 << (_bit & 7)) & 0xFF",
        "",
        "def _mb_reg_get(addr):",
        "    _mapped = _MB_REG_MAP.get(addr)",
        "    if _mapped is not None:",
        "        return _mb_read_reg_plc(_mapped[0], _mapped[1], _mapped[2])",
        "    _cell = _mb_reg_cell(addr)",
        "    return None if _cell is None else _mb_cell_word(_cell[0], _cell[1], _cell[2], _cell[3])",
        "",
        "def _mb_xy_word(base, word, held):",
        "    _start = _mb_xy_start(base, word)",
        "    if _start is None:",
        "        return held",
        "    _word = 0",
        "    for _bit in range(16):",
        "        if _mb_coil_get(_start + _bit):",
        "            _word |= 1 << _bit",
        "    return _word",
        "",
        "def _mb_read_coil(addr):",
        "    _value = _mb_coil_get(addr)",
        "    if _value is None:",
        # A CLICK reads 0 where nothing is stored, and refuses an address outside its banks.
        "        return False if _mb_in(addr, _MB_COIL_SPANS) else None",
        "    return _value",
        "",
        "def _mb_coil_ok(addr):",
        # The server refuses a coil write to an SC bit that CLICK marks Read Only, and to a
        # coil that the P1AM has nowhere to store.  A CLICK refuses only the SC bits.
        "    _mapped = _MB_COIL_MAP.get(addr) or _mb_coil_cell(addr)",
        "    if _mapped is None:",
        "        return _mb_xy_bit(addr) is not None",
        '    return _mapped[0] != "SC" or _mapped[1] in _MB_SC_WRITABLE',
        "",
        "def _mb_write_coils(start, values):",
        # A CLICK refuses the whole request if it refuses one coil, so each is checked first.
        "    for _offset in range(len(values)):",
        "        if not _mb_coil_ok(start + _offset):",
        "            return False",
        "    for _offset in range(len(values)):",
        "        _mb_coil_set(start + _offset, values[_offset])",
        "    return True",
        "",
        "def _mb_read_reg(addr):",
        f"    if {_XD0} <= addr < {xd_end}:",
        f"        return _mb_xy_word(0, addr - {_XD0}, 0)",
        f"    if {_YD0} <= addr < {yd_end}:",
        f"        return _mb_xy_word({_Y0}, addr - {_YD0}, _mb_yd[addr - {_YD0}])",
        # A CLICK reads 0 from the register after XD8 and the one after YD8.
        f"    if addr == {xd_end} or addr == {yd_end}:",
        "        return 0",
        # A cell can hold what no register can (a Dint on a DS slot). The server refuses
        # that read, and the program keeps running.
        "    try:",
        "        _word = _mb_reg_get(addr)",
        "    except Exception:",
        "        return None",
        "    if _word is None:",
        "        return 0 if _mb_in(addr, _MB_REG_SPANS) else None",
        "    return _word",
        "",
        "def _mb_reg_ok(addr):",
        f"    if {_YD0} <= addr < {yd_end}:",
        "        return True",
        "    _mapped = _MB_REG_MAP.get(addr) or _mb_reg_cell(addr)",
        "    if _mapped is None:",
        "        return False",
        '    if _mapped[0] == "SD" and _mapped[1] not in _MB_SD_WRITABLE:',
        "        return False",
        # A write to half of a Dint or Real must keep the other half.  A cell that holds what
        # no register can (a Dint past 32 bits) has no other half to keep.  Reading the cell
        # first detects this, so a multi-write refuses it before storing anything.
        "    if _mapped[0] in _MB_WIDE:",
        "        try:",
        "            _mb_reg_get(addr)",
        "        except Exception:",
        "            return False",
        "    return True",
        "",
        "def _mb_write_regs(start, values):",
        "    for _offset in range(len(values)):",
        "        if not _mb_reg_ok(start + _offset):",
        "            return False",
        "    for _offset in range(len(values)):",
        "        _addr = start + _offset",
        "        _word = int(values[_offset]) & 0xFFFF",
        f"        if {_YD0} <= _addr < {yd_end}:",
        f"            _start = _mb_xy_start({_Y0}, _addr - {_YD0})",
        "            if _start is None:",
        f"                _mb_yd[_addr - {_YD0}] = _word",
        "            for _bit in range(16 if _start is not None else 0):",
        "                _mb_coil_set(_start + _bit, (_word >> _bit) & 1)",
        "            continue",
        "        _mapped = _MB_REG_MAP.get(_addr)",
        # _mb_reg_ok already read each cell that a store reads, so no store raises here.
        # The try only keeps an unexpected error from stopping the scan.
        "        try:",
        "            if _mapped is not None:",
        "                _mb_write_reg_plc(_mapped[0], _mapped[1], _mapped[2], _word)",
        "            else:",
        "                _cell = _mb_reg_cell(_addr)",
        "                _mb_cell_store(_cell[0], _cell[1], _cell[2], _cell[3], _word)",
        "        except Exception:",
        "            return False",
        "    return True",
        "",
    ]


def _modbus_protocol_lines() -> list[str]:
    """Return the source of ``_mb_err`` and ``_mb_handle``, the same in code.py and the runtime."""
    return [
        "def _mb_err(tid, uid, fc, code):",
        "    return struct.pack('>HHHBB', int(tid) & 0xFFFF, 0, 3, int(uid) & 0xFF, (int(fc) & 0x7F) | 0x80) + bytes([int(code) & 0xFF])",
        "",
        "def _mb_handle(data, n):",
        "    if n < 8:",
        "        return None",
        "    try:",
        "        tid, pid, length, uid = struct.unpack('>HHHB', bytes(data[:7]))",
        "    except Exception:",
        "        return None",
        "    if pid != 0:",
        "        return None",
        "    if length < 2 or (length + 6) > int(n):",
        "        return None",
        "    fc = int(data[7])",
        "    pdu_end = 6 + length",
        "    if fc in (1, 2):",
        "        if pdu_end < 12:",
        "            return _mb_err(tid, uid, fc, 3)",
        "        start, count = struct.unpack('>HH', bytes(data[8:12]))",
        "        if count < 1 or count > 2000:",
        "            return _mb_err(tid, uid, fc, 3)",
        "        bits = []",
        "        for _offset in range(count):",
        "            _bit = _mb_read_coil(start + _offset)",
        "            if _bit is None:",
        "                return _mb_err(tid, uid, fc, 2)",
        "            bits.append(bool(_bit))",
        "        byte_count = (count + 7) // 8",
        "        payload = bytearray(byte_count)",
        "        for _offset, _bit in enumerate(bits):",
        "            if _bit:",
        "                payload[_offset // 8] |= 1 << (_offset % 8)",
        "        return struct.pack('>HHHBBB', tid, 0, len(payload) + 3, uid, fc, len(payload)) + bytes(payload)",
        "    if fc in (3, 4):",
        "        if pdu_end < 12:",
        "            return _mb_err(tid, uid, fc, 3)",
        "        start, count = struct.unpack('>HH', bytes(data[8:12]))",
        "        if count < 1 or count > 125:",
        "            return _mb_err(tid, uid, fc, 3)",
        "        regs = []",
        "        for _offset in range(count):",
        "            _reg = _mb_read_reg(start + _offset)",
        "            if _reg is None:",
        "                return _mb_err(tid, uid, fc, 2)",
        "            regs.append(int(_reg) & 0xFFFF)",
        "        payload = bytearray()",
        "        for _reg in regs:",
        "            payload.extend(struct.pack('>H', _reg))",
        "        return struct.pack('>HHHBBB', tid, 0, len(payload) + 3, uid, fc, len(payload)) + bytes(payload)",
        "    if fc == 5:",
        "        if pdu_end < 12:",
        "            return _mb_err(tid, uid, fc, 3)",
        "        addr, raw = struct.unpack('>HH', bytes(data[8:12]))",
        "        if raw not in (0x0000, 0xFF00):",
        "            return _mb_err(tid, uid, fc, 3)",
        "        if not _mb_write_coils(addr, [raw == 0xFF00]):",
        "            return _mb_err(tid, uid, fc, 2)",
        "        return bytes(data[:12])",
        "    if fc == 6:",
        "        if pdu_end < 12:",
        "            return _mb_err(tid, uid, fc, 3)",
        "        addr, raw = struct.unpack('>HH', bytes(data[8:12]))",
        "        if not _mb_write_regs(addr, [raw]):",
        "            return _mb_err(tid, uid, fc, 2)",
        "        return bytes(data[:12])",
        "    if fc == 15:",
        "        if pdu_end < 13:",
        "            return _mb_err(tid, uid, fc, 3)",
        "        start, count, byte_count = struct.unpack('>HHB', bytes(data[8:13]))",
        "        if count < 1 or count > 1968 or byte_count != ((count + 7) // 8):",
        "            return _mb_err(tid, uid, fc, 3)",
        "        if pdu_end < 13 + byte_count:",
        "            return _mb_err(tid, uid, fc, 3)",
        "        payload = data[13:13 + byte_count]",
        "        bits = [bool((payload[_offset // 8] >> (_offset % 8)) & 0x1) for _offset in range(count)]",
        "        if not _mb_write_coils(start, bits):",
        "            return _mb_err(tid, uid, fc, 2)",
        "        return struct.pack('>HHHBBHH', tid, 0, 6, uid, fc, start, count)",
        "    if fc == 16:",
        "        if pdu_end < 13:",
        "            return _mb_err(tid, uid, fc, 3)",
        "        start, count, byte_count = struct.unpack('>HHB', bytes(data[8:13]))",
        "        if count < 1 or count > 123 or byte_count != (count * 2):",
        "            return _mb_err(tid, uid, fc, 3)",
        "        if pdu_end < 13 + byte_count:",
        "            return _mb_err(tid, uid, fc, 3)",
        "        regs = struct.unpack('>' + 'H' * count, bytes(data[13:13 + byte_count]))",
        "        if not _mb_write_regs(start, regs):",
        "            return _mb_err(tid, uid, fc, 2)",
        "        return struct.pack('>HHHBBHH', tid, 0, 6, uid, fc, start, count)",
        "    return _mb_err(tid, uid, fc, 1)",
        "",
    ]


def _render_modbus_protocol(ctx: CodegenContext) -> list[str]:
    if ctx.modbus_server is None:
        return []
    return _modbus_protocol_lines()


def _render_modbus_server_init(ctx: CodegenContext) -> list[str]:
    """Render only the socket-creation lines for code.py (runtime handles the service fn)."""
    if ctx.modbus_server is None:
        return []
    server = ctx.modbus_server
    return [
        "_mb_server = _mb_pool.socket()",
        f"_mb_server.bind(('', {server.port}))",
        f"_mb_server.listen({server.max_clients})",
        "_mb_server.settimeout(0)",
        f"_mb_clients = [None] * {server.max_clients}",
        "_mb_buf = bytearray(260)",
        "",
    ]


def _render_modbus_server(ctx: CodegenContext) -> list[str]:
    if ctx.modbus_server is None:
        return []
    server = ctx.modbus_server
    return [
        "_mb_server = _mb_pool.socket()",
        f"_mb_server.bind(('', {server.port}))",
        f"_mb_server.listen({server.max_clients})",
        "_mb_server.settimeout(0)",
        f"_mb_clients = [None] * {server.max_clients}",
        "_mb_buf = bytearray(260)",
        "",
        "def service_modbus_server():",
        "    try:",
        "        _client, _addr = _mb_server.accept()",
        "    except (OSError, RuntimeError):",
        "        _client = None",
        "    if _client is not None:",
        "        _client.settimeout(0)",
        "        for _idx in range(len(_mb_clients)):",
        "            if _mb_clients[_idx] is None:",
        "                _mb_clients[_idx] = _client",
        "                _client = None",
        "                break",
        "        if _client is not None:",
        "            _client.close()",
        "    for _idx in range(len(_mb_clients)):",
        "        _sock = _mb_clients[_idx]",
        "        if _sock is None:",
        "            continue",
        "        try:",
        "            _n = _sock.recv_into(_mb_buf)",
        "        except (OSError, RuntimeError):",
        "            _sock.close()",
        "            _mb_clients[_idx] = None",
        "            continue",
        "        if _n == 0:",
        "            try:",
        "                _connected = getattr(_sock, '_connected', True)",
        "            except (OSError, RuntimeError):",
        "                _connected = False",
        "            if not _connected:",
        "                try:",
        "                    _sock.close()",
        "                except (OSError, RuntimeError):",
        "                    pass",
        "                _mb_clients[_idx] = None",
        "            continue",
        "        _resp = _mb_handle(_mb_buf, int(_n))",
        "        if _resp is None:",
        "            continue",
        "        try:",
        "            _sock.send(_resp)",
        "        except (OSError, RuntimeError):",
        "            _sock.close()",
        "            _mb_clients[_idx] = None",
        "",
    ]


def _modbus_client_target_lookup(ctx: CodegenContext) -> dict[str, Any]:
    if ctx.modbus_client is None:
        return {}
    return {target.name: target for target in ctx.modbus_client.targets}


def _render_client_status_helper(spec: Any) -> list[str]:
    globals_needed = sorted(
        {
            spec.busy.owner,
            spec.success.owner,
            spec.error.owner,
            spec.exception_response.owner,
        }
    )
    lines = [f"def {spec.var_name}_set_status(busy, success, error, exception_response):"]
    if globals_needed:
        lines.append(f"    global {', '.join(globals_needed)}")
    lines.extend(
        [
            f"    {spec.busy.symbol} = bool(busy)",
            f"    {spec.success.symbol} = bool(success)",
            f"    {spec.error.symbol} = bool(error)",
            f"    {spec.exception_response.symbol} = int(exception_response)",
            "",
        ]
    )
    return lines


def _render_client_values_helper(spec: Any) -> list[str]:
    globals_needed = sorted({item.owner for item in spec.items})
    lines = [f"def {spec.var_name}_values():"]
    if globals_needed:
        lines.append(f"    global {', '.join(globals_needed)}")
    if spec.items:
        lines.append(f"    return [{', '.join(item.symbol for item in spec.items)}]")
    else:
        lines.append("    return []")
    lines.append("")
    return lines


_FC_NAMES: dict[int, str] = {
    1: "read coils",
    2: "read discrete inputs",
    3: "read holding registers",
    4: "read input registers",
    5: "write single coil",
    6: "write single register",
    15: "write multiple coils",
    16: "write multiple registers",
}


def _render_client_request_helper(spec: Any, target: Any) -> list[str]:
    if spec.bank is not None:
        plc_addr = format_address_display(spec.bank, spec.plc_start)
    else:
        kind = "coil" if spec.is_coil else "register"
        plc_addr = f"{kind} 0x{spec.modbus_start:04X}"
    fc_desc = _FC_NAMES.get(spec.function_code, f"FC {spec.function_code}")
    if spec.kind == "send":
        if spec.function_code == 5:
            pdu_lines = [
                f"    _values = {spec.var_name}_values()",
                "    _raw = 0xFF00 if bool(_values[0]) else 0x0000",
                f"    _pdu = struct.pack('>BHH', {spec.function_code}, {spec.modbus_start}, _raw)",
            ]
        elif spec.function_code == 15:
            pdu_lines = [
                f"    _values = [bool(_value) for _value in {spec.var_name}_values()]",
                "    _byte_count = (len(_values) + 7) // 8",
                "    _payload = bytearray(_byte_count)",
                "    for _offset, _value in enumerate(_values):",
                "        if _value:",
                "            _payload[_offset // 8] |= 1 << (_offset % 8)",
                f"    _pdu = struct.pack('>BHHB', {spec.function_code}, {spec.modbus_start}, {spec.modbus_quantity}, _byte_count) + bytes(_payload)",
            ]
        elif spec.bank is not None:
            pdu_lines = [
                f"    _regs = _mb_client_pack_register_values('{spec.bank}', {spec.var_name}_values())",
            ]
            if spec.function_code == 6:
                pdu_lines.append(
                    f"    _pdu = struct.pack('>BHH', {spec.function_code}, {spec.modbus_start}, int(_regs[0]) & 0xFFFF)"
                )
            else:
                pdu_lines.append(
                    f"    _pdu = struct.pack('>BHHB', {spec.function_code}, {spec.modbus_start}, {spec.modbus_quantity}, len(_regs) * 2)"
                )
                pdu_lines.append("    for _reg in _regs:")
                pdu_lines.append("        _pdu += struct.pack('>H', int(_reg) & 0xFFFF)")
        else:
            tag_types_lit = repr([item.tag_type for item in spec.items])
            pdu_lines = [
                f"    _regs = _mb_client_raw_pack_register_values({spec.var_name}_values(), {tag_types_lit}, '{spec.word_order}')",
            ]
            if spec.function_code == 6:
                pdu_lines.append(
                    f"    _pdu = struct.pack('>BHH', {spec.function_code}, {spec.modbus_start}, int(_regs[0]) & 0xFFFF)"
                )
            else:
                pdu_lines.append(
                    f"    _pdu = struct.pack('>BHHB', {spec.function_code}, {spec.modbus_start}, {spec.modbus_quantity}, len(_regs) * 2)"
                )
                pdu_lines.append("    for _reg in _regs:")
                pdu_lines.append("        _pdu += struct.pack('>H', int(_reg) & 0xFFFF)")
    else:
        pdu_lines = [
            f"    _pdu = struct.pack('>BHH', {spec.function_code}, {spec.modbus_start}, {spec.modbus_quantity})"
        ]

    count_desc = f"{spec.item_count} {'coil' if spec.function_code in (1, 2, 5, 15) else 'register'}{'s' if spec.item_count != 1 else ''}"
    return [
        f"def {spec.var_name}_build_request(tid):  # {fc_desc}: {plc_addr} ({count_desc}) on {spec.target_name}",
        *pdu_lines,
        f"    return struct.pack('>HHHB', int(tid) & 0xFFFF, 0, len(_pdu) + 1, {target.device_id}) + _pdu",
        "",
    ]


def _render_client_apply_helper(spec: Any, target: Any) -> list[str]:
    globals_needed = sorted({item.owner for item in spec.items})
    lines = [f"def {spec.var_name}_apply_response(data, n):"]
    if globals_needed:
        lines.append(f"    global {', '.join(globals_needed)}")
    lines.extend(
        [
            "    if int(n) < 8:",
            "        return (False, 0)",
            "    try:",
            "        _tid, _pid, _length, _uid = struct.unpack('>HHHB', bytes(data[:7]))",
            "    except Exception:",
            "        return (False, 0)",
            f"    if _pid != 0 or _uid != {target.device_id}:",
            "        return (False, 0)",
            f"    if _tid != int({spec.var_name}['tid']):",
            "        return (False, 0)",
            "    _frame_len = 6 + int(_length)",
            "    if _frame_len > int(n) or _frame_len < 8:",
            "        return (False, 0)",
            "    _fc = int(data[7])",
            "    if _fc & 0x80:",
            "        if _frame_len < 9:",
            "            return (False, 0)",
            "        return (False, int(data[8]))",
            f"    if _fc != {spec.function_code}:",
            "        return (False, 0)",
        ]
    )
    if spec.kind == "send":
        lines.extend(
            [
                "    return (True, 0)",
                "",
            ]
        )
        return lines

    if spec.is_coil:
        lines.extend(
            [
                "    if _frame_len < 9:",
                "        return (False, 0)",
                "    _byte_count = int(data[8])",
                "    if _frame_len < 9 + _byte_count:",
                "        return (False, 0)",
                "    _values = []",
                f"    for _offset in range({spec.item_count}):",
                "        _byte = int(data[9 + (_offset // 8)])",
                "        _values.append(bool((_byte >> (_offset % 8)) & 0x1))",
            ]
        )
    elif spec.bank is not None:
        lines.extend(
            [
                "    if _frame_len < 9:",
                "        return (False, 0)",
                "    _byte_count = int(data[8])",
                f"    if _byte_count != ({spec.modbus_quantity} * 2):",
                "        return (False, 0)",
                "    if _frame_len < 9 + _byte_count:",
                "        return (False, 0)",
                "    _regs = []",
                "    for _offset in range(_byte_count // 2):",
                "        _base = 9 + (_offset * 2)",
                "        _regs.append(struct.unpack('>H', bytes(data[_base:_base + 2]))[0])",
                f"    _values = _mb_client_unpack_register_values('{spec.bank}', _regs, {spec.item_count}, {spec.plc_start})",
                f"    if len(_values) < {spec.item_count}:",
                "        return (False, 0)",
            ]
        )
    else:
        tag_types_lit = repr([item.tag_type for item in spec.items])
        lines.extend(
            [
                "    if _frame_len < 9:",
                "        return (False, 0)",
                "    _byte_count = int(data[8])",
                f"    if _byte_count != ({spec.modbus_quantity} * 2):",
                "        return (False, 0)",
                "    if _frame_len < 9 + _byte_count:",
                "        return (False, 0)",
                "    _regs = []",
                "    for _offset in range(_byte_count // 2):",
                "        _base = 9 + (_offset * 2)",
                "        _regs.append(struct.unpack('>H', bytes(data[_base:_base + 2]))[0])",
                f"    _values = _mb_client_raw_unpack_register_values(_regs, {tag_types_lit}, '{spec.word_order}')",
                f"    if len(_values) < {spec.item_count}:",
                "        return (False, 0)",
            ]
        )

    for index, item in enumerate(spec.items):
        helper = _STORE_TYPE_HELPERS.get(item.tag_type)
        if helper is not None:
            lines.append(f"    {item.symbol} = {helper}(_values[{index}])")
        else:
            lines.append(
                f"    {item.symbol} = _store_copy_value_to_type(_values[{index}], '{item.tag_type}')"
            )
    lines.extend(
        [
            "    return (True, 0)",
            "",
        ]
    )
    return lines


def _render_modbus_client(ctx: CodegenContext) -> list[str]:
    if ctx.modbus_client is None:
        return []
    specs = list(ctx.modbus_client_specs)
    if not specs:
        return [
            "_mb_client_jobs = []",
            "",
            "def service_modbus_client():",
            "    pass",
            "",
        ]

    targets = _modbus_client_target_lookup(ctx)
    lines = [
        "_MB_CLIENT_IDLE = 0",
        "_MB_CLIENT_CONNECTING = 1",
        "_MB_CLIENT_SENDING = 2",
        "_MB_CLIENT_WAITING = 3",
        "_MB_CLIENT_DONE = 4",
        "_MB_CLIENT_ERROR = 5",
        "",
        "def _mb_client_close(job):",
        "    _sock = job.get('socket')",
        "    if _sock is not None:",
        "        try:",
        "            _sock.close()",
        "        except Exception:",
        "            pass",
        "    job['socket'] = None",
        "",
        "def _mb_client_reset_runtime(job):",
        "    _mb_client_close(job)",
        "    job['request'] = b''",
        "    job['sent_offset'] = 0",
        "    job['rx_len'] = 0",
        "    job['state'] = _MB_CLIENT_IDLE",
        "",
        "def _mb_client_frame_length(data, n):",
        "    if int(n) < 7:",
        "        return None",
        "    try:",
        "        _length = struct.unpack('>H', bytes(data[4:6]))[0]",
        "    except Exception:",
        "        return None",
        "    return 6 + int(_length)",
        "",
        "def _mb_client_pack_register_values(bank, values):",
        "    if bank in ('DS', 'TD', 'SD'):",
        "        return [struct.unpack('<H', struct.pack('<h', int(_value)))[0] for _value in values]",
        "    if bank in ('DD', 'CTD'):",
        "        _regs = []",
        "        for _value in values:",
        "            _regs.extend(struct.unpack('<HH', struct.pack('<i', int(_value))))",
        "        return _regs",
        "    if bank == 'DF':",
        "        _regs = []",
        "        for _value in values:",
        f"            _regs.extend({_df_words('_value')})",
        "        return _regs",
        "    if bank in ('DH', 'XD', 'YD'):",
        "        return [int(_value) & 0xFFFF for _value in values]",
        "    if bank == 'TXT':",
        "        _regs = []",
        "        _index = 0",
        "        while _index < len(values):",
        "            _lo_raw = values[_index]",
        "            _hi_raw = values[_index + 1] if (_index + 1) < len(values) else ''",
        f"            _lo = {txt_byte_source('_lo_raw[0]')} if isinstance(_lo_raw, str) and _lo_raw else 0",
        f"            _hi = {txt_byte_source('_hi_raw[0]')} if isinstance(_hi_raw, str) and _hi_raw else 0",
        "            _regs.append((_lo & 0xFF) | ((_hi & 0xFF) << 8))",
        "            _index += 2",
        "        return _regs",
        "    return [int(_value) & 0xFFFF for _value in values]",
        "",
        "def _mb_client_unpack_register_values(bank, regs, logical_count, plc_start=1):",
        "    if bank in ('DS', 'TD', 'SD'):",
        "        return [struct.unpack('<h', struct.pack('<H', int(_reg) & 0xFFFF))[0] for _reg in regs[:logical_count]]",
        "    if bank in ('DD', 'CTD'):",
        "        _values = []",
        "        for _index in range(0, len(regs), 2):",
        "            if (_index + 1) >= len(regs):",
        "                break",
        "            _values.append(struct.unpack('<i', struct.pack('<HH', int(regs[_index]) & 0xFFFF, int(regs[_index + 1]) & 0xFFFF))[0])",
        "        return _values[:logical_count]",
        "    if bank == 'DF':",
        "        _values = []",
        "        for _index in range(0, len(regs), 2):",
        "            if (_index + 1) >= len(regs):",
        "                break",
        "            _values.append(struct.unpack('<f', struct.pack('<HH', int(regs[_index]) & 0xFFFF, int(regs[_index + 1]) & 0xFFFF))[0])",
        "        return _values[:logical_count]",
        "    if bank in ('DH', 'XD', 'YD'):",
        "        return [(int(_reg) & 0xFFFF) for _reg in regs[:logical_count]]",
        "    if bank == 'TXT':",
        "        _values = []",
        "        for _reg in regs:",
        "            _lo = int(_reg) & 0xFF",
        "            _hi = (int(_reg) >> 8) & 0xFF",
        f"            _values.append({txt_char_source('_lo')})",
        f"            _values.append({txt_char_source('_hi')})",
        "        _offset = 0 if (int(plc_start) % 2) == 1 else 1",
        "        return _values[_offset:_offset + int(logical_count)]",
        "    return [(int(_reg) & 0xFFFF) for _reg in regs[:logical_count]]",
        "",
    ]

    if any(s.bank is None for s in specs):
        lines.extend(_raw_register_lines())

    for spec in specs:
        target = targets[spec.target_name]
        lines.extend(_render_client_status_helper(spec))
        lines.extend(_render_client_values_helper(spec))
        lines.extend(_render_client_request_helper(spec, target))
        lines.extend(_render_client_apply_helper(spec, target))
        lines.extend(
            [
                f"{spec.var_name} = {{",
                f"    'name': '{spec.var_name}',",
                "    'enabled': False,",
                "    'state': _MB_CLIENT_IDLE,",
                "    'socket': None,",
                "    'request': b'',",
                "    'sent_offset': 0,",
                "    'rx_buf': bytearray(260),",
                "    'rx_len': 0,",
                "    'deadline': 0.0,",
                "    'tid': 0,",
                f"    'host': '{target.ip}',",
                f"    'port': {target.port},",
                f"    'timeout_s': {target.timeout_ms / 1000.0!r},",
                f"    'build': {spec.var_name}_build_request,",
                f"    'apply': {spec.var_name}_apply_response,",
                f"    'set_status': {spec.var_name}_set_status,",
                "}",
                "",
            ]
        )

    lines.append(f"_mb_client_jobs = [{', '.join(spec.var_name for spec in specs)}]")
    lines.extend(
        [
            "",
            "def service_modbus_client():",
            "    _now = time.monotonic_ns() // 1000000",
            "    for _job in _mb_client_jobs:",
            "        if _job['state'] in (_MB_CLIENT_DONE, _MB_CLIENT_ERROR):",
            "            _mb_client_reset_runtime(_job)",
            "        if _job['state'] == _MB_CLIENT_IDLE:",
            "            if not bool(_job['enabled']):",
            "                continue",
            "            _job['tid'] = (int(_job['tid']) + 1) & 0xFFFF",
            "            if _job['tid'] == 0:",
            "                _job['tid'] = 1",
            "            _job['request'] = _job['build'](_job['tid'])",
            "            _job['sent_offset'] = 0",
            "            _job['rx_len'] = 0",
            "            _job['deadline'] = _now + round(float(_job['timeout_s']) * 1000)",
            "            _job['set_status'](True, False, False, 0)",
            "            _job['state'] = _MB_CLIENT_CONNECTING",
            "            continue",
            "        if _job['state'] == _MB_CLIENT_CONNECTING:",
            "            if _job['socket'] is None:",
            "                try:",
            "                    _job['socket'] = _mb_pool.socket()",
            "                    _job['socket'].settimeout(0)",
            "                except (OSError, RuntimeError):",
            "                    _job['set_status'](False, False, True, 0)",
            "                    _job['state'] = _MB_CLIENT_ERROR",
            "                    continue",
            "            try:",
            "                _job['socket'].connect((_job['host'], int(_job['port'])))",
            "            except (OSError, RuntimeError):",
            "                if _now >= _job['deadline']:",
            "                    _job['set_status'](False, False, True, 0)",
            "                    _job['state'] = _MB_CLIENT_ERROR",
            "                    _mb_client_close(_job)",
            "                else:",
            "                    _job['state'] = _MB_CLIENT_CONNECTING",
            "                continue",
            "            _job['state'] = _MB_CLIENT_SENDING",
            "            continue",
            "        if _job['state'] == _MB_CLIENT_SENDING:",
            "            try:",
            "                _sent = int(_job['socket'].send(_job['request'][int(_job['sent_offset']):]))",
            "            except (OSError, RuntimeError):",
            "                _job['set_status'](False, False, True, 0)",
            "                _job['state'] = _MB_CLIENT_ERROR",
            "                _mb_client_close(_job)",
            "                continue",
            "            if _sent < 0:",
            "                _sent = 0",
            "            _job['sent_offset'] = int(_job['sent_offset']) + _sent",
            "            if int(_job['sent_offset']) >= len(_job['request']):",
            "                _job['state'] = _MB_CLIENT_WAITING",
            "            elif _now >= _job['deadline']:",
            "                _job['set_status'](False, False, True, 0)",
            "                _job['state'] = _MB_CLIENT_ERROR",
            "                _mb_client_close(_job)",
            "            continue",
            "        if _job['state'] != _MB_CLIENT_WAITING:",
            "            continue",
            "        try:",
            "            _view = memoryview(_job['rx_buf'])[int(_job['rx_len']):]",
            "            _n = int(_job['socket'].recv_into(_view))",
            "        except (OSError, RuntimeError):",
            "            _n = 0",
            "        if _n > 0:",
            "            _job['rx_len'] = int(_job['rx_len']) + _n",
            "            _frame_len = _mb_client_frame_length(_job['rx_buf'], _job['rx_len'])",
            "            if _frame_len is not None and int(_job['rx_len']) >= int(_frame_len):",
            "                _ok, _exception = _job['apply'](_job['rx_buf'], int(_frame_len))",
            "                if _ok:",
            "                    _job['set_status'](False, True, False, 0)",
            "                    _job['state'] = _MB_CLIENT_DONE",
            "                else:",
            "                    _job['set_status'](False, False, True, int(_exception))",
            "                    _job['state'] = _MB_CLIENT_ERROR",
            "                _mb_client_close(_job)",
            "                continue",
            "        if _now >= _job['deadline']:",
            "            _job['set_status'](False, False, True, 0)",
            "            _job['state'] = _MB_CLIENT_ERROR",
            "            _mb_client_close(_job)",
            "",
        ]
    )
    return lines


def _render_modbus_client_codepy(ctx: CodegenContext) -> list[str]:
    """Render per-job helpers, job dicts, and job list for code.py (runtime has the state machine)."""
    if ctx.modbus_client is None:
        return []
    specs = list(ctx.modbus_client_specs)
    if not specs:
        return [
            "_mb_client_jobs = []",
            "",
        ]

    targets = _modbus_client_target_lookup(ctx)
    lines: list[str] = []

    for spec in specs:
        target = targets[spec.target_name]
        lines.extend(_render_client_status_helper(spec))
        lines.extend(_render_client_values_helper(spec))
        lines.extend(_render_client_request_helper(spec, target))
        lines.extend(_render_client_apply_helper(spec, target))
        lines.extend(
            [
                f"{spec.var_name} = {{",
                f"    'name': '{spec.var_name}',",
                "    'enabled': False,",
                "    'state': _MB_CLIENT_IDLE,",
                "    'socket': None,",
                "    'request': b'',",
                "    'sent_offset': 0,",
                "    'rx_buf': bytearray(260),",
                "    'rx_len': 0,",
                "    'deadline': 0.0,",
                "    'tid': 0,",
                f"    'host': '{target.ip}',",
                f"    'port': {target.port},",
                f"    'timeout_s': {target.timeout_ms / 1000.0!r},",
                f"    'build': {spec.var_name}_build_request,",
                f"    'apply': {spec.var_name}_apply_response,",
                f"    'set_status': {spec.var_name}_set_status,",
                "}",
                "",
            ]
        )

    lines.append(f"_mb_client_jobs = [{', '.join(spec.var_name for spec in specs)}]")
    lines.append("")
    return lines
