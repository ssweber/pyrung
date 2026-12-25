"""A TXT holds one byte, and pyrung shows each byte as its Windows-1252 character.

``tests/fixtures/txt_table.json`` holds the character that a CLICK's project database
holds for each of the 256 bytes.  Every runtime must store the byte of that table for a
text constant and for a default, and show the table's character for a byte.  The fixture
also holds what a CLICK loads for each byte as a TXT initial value.
"""

from __future__ import annotations

import json
import struct
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from laddercodec import CSV_HEADER
from pyclickplc.modbus import plc_to_modbus
from pyclickplc.server import MemoryDataProvider, _answer, _ClickDeviceContext

from pyrung.circuitpy.codegen._helpers import holds_char_source, txt_byte_source, txt_char_source
from pyrung.click import ClickBlocks, ClickDataProvider, TagMap, ladder_to_pyrung_project
from pyrung.click.ladder import pyrung_to_ladder
from pyrung.click.ladder.types import LadderBundle, LadderExportError
from pyrung.click.validation import CLK_TXT_INITIAL_REFUSED, CLK_TXT_INITIAL_VALUE
from pyrung.click.validation.initial_values import _DROPS_ROW, _TXT_INITIAL_LOADS, _WONT_OPEN
from pyrung.core import (
    PLC,
    Block,
    Bool,
    Char,
    Int,
    Program,
    TagType,
    blockcopy,
    copy,
    fill,
    out,
    rung,
    search,
    to_ascii,
    to_binary,
)
from pyrung.core.instruction.send_receive import (
    ModbusAddress,
    ModbusTcpTarget,
    RegisterType,
    receive,
    send,
)
from pyrung.core.storage import TXT_CHARS, byte_to_char, char_to_byte, holds_char
from tests.circuitpy.test_codegen import _IdleBase, _run_single_scan_source
from tests.circuitpy.test_modbus_codegen import _ctx_and_source, _mbap
from tests.core import test_char_holds_text
from tests.core.test_char_holds_text import _on_every_backend
from tests.patching import patch_names

#: A soft PLC served from memory on a free local port, as a fixture.
soft_plc = test_char_holds_text.soft_plc

_TABLE = json.loads((Path(__file__).parents[1] / "fixtures" / "txt_table.json").read_text())
ROWS = _TABLE["rows"]
#: Characters that no TXT byte shows.  U+0100 is the first past Latin-1, and U+20AD sits
#: beside the euro sign.
OUTSIDE = ("Ā", "₭", "‘‘", "")


def _character(row: dict[str, Any]) -> str:
    return chr(int(row["character"][2:], 16))


def test_the_table_has_one_row_for_each_byte() -> None:
    assert [int(row["byte"], 16) for row in ROWS] == list(range(256))
    assert len(set(TXT_CHARS)) == 256


@pytest.mark.parametrize("row", ROWS, ids=lambda row: row["byte"])
def test_each_byte_shows_the_character_that_a_click_holds(row: dict[str, Any]) -> None:
    byte, char = int(row["byte"], 16), _character(row)
    assert byte_to_char(byte) == TXT_CHARS[byte] == char
    assert char_to_byte(char) == byte
    assert holds_char(char)


def test_a_character_outside_the_table_has_no_byte() -> None:
    for char in OUTSIDE[:3]:
        assert not holds_char(char)
        with pytest.raises(ValueError, match="no TXT byte shows the character"):
            char_to_byte(char)
    with pytest.raises(ValueError, match="a TXT byte is 0..255, not 256"):
        byte_to_char(256)


def test_the_generated_code_reads_the_same_table() -> None:
    """The generated CircuitPython renders the table as source, so it gets its own check."""
    to_byte = eval(f"lambda ch: {txt_byte_source('ch')}")
    to_char = eval(f"lambda b: {txt_char_source('b')}")
    holds = eval(f"lambda ch: {holds_char_source('ch')}")
    assert [to_char(b) for b in range(256)] == list(TXT_CHARS)
    assert [to_byte(ch) for ch in TXT_CHARS] == list(range(256))
    assert all(holds(ch) for ch in TXT_CHARS)
    assert [holds(ch) for ch in OUTSIDE] == [False, False, False, True]
    assert txt_byte_source("ch").isascii() and holds_char_source("ch").isascii()


# --- Every runtime ----------------------------------------------------------------------


def test_text_constants_and_defaults_hold_the_table_byte_on_every_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bytes 01h..FFh go three ways into Char tags, and to_ascii reads each byte back:

    - a default of the byte's character;
    - a copy() of a text constant;
    - a copy() of the byte with to_binary.
    """
    count = 255
    defaults = Block("D", TagType.CHAR, 1, count, default_factory=lambda addr: TXT_CHARS[addr])
    copied = Block("K", TagType.CHAR, 1, count)
    binary = Block("U", TagType.CHAR, 1, count)
    numbers = Block("B", TagType.INT, 1, count, default_factory=lambda addr: addr)
    read = {name: Block(f"{name}N", TagType.INT, 1, count) for name in ("D", "K", "U")}
    with Program(strict=False) as program:
        with rung():
            copy(TXT_CHARS[1:], copied[1])
            for i in range(1, count + 1):
                copy(numbers[i], binary[i], convert=to_binary)
        with rung():
            for name, chars in (("D", defaults), ("K", copied), ("U", binary)):
                blockcopy(chars.select(1, count), read[name].select(1, count), convert=to_ascii)
    watch = [
        *(defaults[i] for i in range(1, count + 1)),
        *(read[name][i] for name in ("D", "K", "U") for i in range(1, count + 1)),
    ]
    expected = (*TXT_CHARS[1:], *[i for _ in range(3) for i in range(1, count + 1)])
    results = _on_every_backend(program, monkeypatch, watch)
    assert results == {name: expected for name in results}


def test_a_copy_and_a_fill_store_the_windows_1252_byte(monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLICK was observed storing 80h for a text Copy of "€" and 92h for "’"."""
    txt = ClickBlocks().txt
    euro, quote = Int("Euro"), Int("Quote")
    with Program(strict=False) as program:
        with rung():
            copy("€", txt[1])
            fill("’", txt.select(2, 3))
            copy(txt[1], euro, convert=to_ascii)
            copy(txt[3], quote, convert=to_ascii)
    results = _on_every_backend(program, monkeypatch, [euro, quote, txt[1], txt[2]])
    expected = (0x80, 0x92, "€", "’")
    assert results == {name: expected for name in results}


def test_a_compare_and_a_search_find_the_table_character(monkeypatch: pytest.MonkeyPatch) -> None:
    """Byte 80h reads "€", so a compare and a search for "€" find it."""
    blocks = ClickBlocks()
    txt, ds, c = blocks.txt, blocks.ds, blocks.c
    with Program(strict=False) as program:
        with rung():
            copy(128, txt[1], convert=to_binary)
        with rung(txt[1] == "€"):
            out(c[1])
        with rung():
            search(txt.select(1, 2) == "€", result=ds[1], found=c[2])
    results = _on_every_backend(program, monkeypatch, [c[1], ds[1], c[2]])
    assert results == {name: (True, 1, True) for name in results}


_NOT_IN_TABLE = (
    "A Char tag holds one Windows-1252 character. {!r} ({}) is not a Windows-1252 "
    "character. Pass only Windows-1252 characters."
)


@pytest.mark.parametrize("text", ["\x80", "Ā"], ids=["U+0080", "U+0100"])
@pytest.mark.parametrize(
    ("form", "names"),
    [
        (lambda b, text: b.txt[1] == text, "the Char tag TXT1"),
        (lambda b, text: text != b.txt[1], "the Char tag TXT1"),
        (lambda b, text: b.txt[1] == "A" + text, "the Char tag TXT1"),
        (lambda b, text: b.txt[b.ds[1]] == text, "the Char pointer TXT[DS1]"),
        (
            lambda b, text: search(b.txt.select(1, 2) == text, result=b.ds[1], found=b.c[1]),
            "the range TXT1..TXT2 of Char tags",
        ),
    ],
    ids=["compare", "reflected", "window", "pointer", "search"],
)
def test_text_that_no_char_holds_is_refused_in_a_compare(
    form: Callable[[Any, str], Any], names: str, text: str
) -> None:
    """Such a compare would never find the text, so the program is refused when it is built."""
    blocks = ClickBlocks()
    with pytest.raises(ValueError) as refused:
        with Program(strict=False):
            with rung():
                form(blocks, text)
    assert str(refused.value).startswith(f"A compare of {names} got the text ")
    assert str(refused.value).endswith(_NOT_IN_TABLE.format(text, f"U+{ord(text):04X}"))


def test_a_choice_of_a_char_tag_must_be_text_that_a_char_holds() -> None:
    with pytest.raises(ValueError) as refused:
        Char("Mode", choices={"\x80": "Auto"})
    assert str(refused.value) == "Char() choices got the key '\\x80'. " + _NOT_IN_TABLE.format(
        "\x80", "U+0080"
    )


# --- Modbus -----------------------------------------------------------------------------


def _server(runner: PLC) -> Any:
    """Return a function that sends a request PDU to a soft PLC that serves *runner*."""
    provider = ClickDataProvider(runner, TagMap({}, include_system=False), blocks=ClickBlocks())
    context = _ClickDeviceContext(provider)
    return lambda pdu: _answer(context, pdu)


def test_a_modbus_client_reads_and_writes_the_table_bytes() -> None:
    """Registers TXT1..TXT256 hold bytes 00h..FFh, each in turn, the odd TXT in the low byte."""
    txt1 = plc_to_modbus("TXT", 1)[0]
    runner = PLC(logic=[])
    send = _server(runner)
    words = [lo | (lo + 1) << 8 for lo in range(0, 256, 2)]
    for start in range(0, len(words), 64):
        chunk = words[start : start + 64]
        pdu = struct.pack(
            f">BHHB{len(chunk)}H", 16, txt1 + start, len(chunk), 2 * len(chunk), *chunk
        )
        assert send(pdu)[0] == 16
    runner.step()
    tags = runner.current_state.tags
    assert [tags[f"TXT{b + 1}"] for b in range(256)] == list(TXT_CHARS)
    answer = send(struct.pack(">BHH", 3, txt1, 64)) + send(struct.pack(">BHH", 3, txt1 + 64, 64))
    read = [*struct.unpack(">64H", answer[2:130]), *struct.unpack(">64H", answer[132:])]
    assert read == words


def test_a_txt_that_holds_80h_shows_the_euro_sign_over_modbus() -> None:
    runner = PLC(logic=[])
    send = _server(runner)
    patch_names(runner, {"TXT1": "€", "TXT2": "’"})
    runner.step()
    answer = send(struct.pack(">BHH", 3, plc_to_modbus("TXT", 1)[0], 1))
    assert struct.unpack(">H", answer[2:])[0] == 0x9280


# --- Initial values ---------------------------------------------------------------------


_REASONS = {"the import drops the row": _DROPS_ROW, "the project does not open": _WONT_OPEN}


@pytest.mark.parametrize("row", ROWS, ids=lambda row: row["byte"])
def test_the_initial_value_table_matches_the_readings(row: dict[str, Any]) -> None:
    byte = int(row["byte"], 16)
    if row["refused"] is None:
        assert _TXT_INITIAL_LOADS[byte] == int(row["loads"], 16)
    else:
        assert _TXT_INITIAL_LOADS[byte] == _REASONS[row["refused"]]


def test_a_nickname_file_writes_each_initial_value_as_the_readings_imported_it(
    tmp_path: Path,
) -> None:
    """The readings hold only for the cell that each one imported, so pyrung must write it."""
    blocks = ClickBlocks()
    takes = [int(row["byte"], 16) for row in ROWS if row["refused"] is None]
    mapping = {Char(f"B{byte}", default=TXT_CHARS[byte]): blocks.txt[byte + 1] for byte in takes}
    path = tmp_path / "nicknames.csv"
    TagMap(mapping, include_system=False).to_nickname_file(path)
    cells = {}
    for line in path.read_bytes().split(b"\r\n")[1:-1]:
        address, rest = line.split(b",", 1)
        cell = rest.split(b'",', 1)[1].rsplit(b",", 2)[0]
        cells[int(address[3:]) - 1] = (
            "empty" if not cell else "quoted" if cell[:1] == b'"' else "bare"
        )
    assert cells == {byte: ROWS[byte]["cell"] for byte in takes}


def _txt_initial_value_findings(default: str, *, retentive: bool = False) -> tuple[Char, list[Any]]:
    tag = Char("Greeting", default=default, retentive=retentive)
    with Program() as logic:
        with rung(tag == "A"):
            out(Bool("Hello"))
    report = TagMap({tag: ClickBlocks().txt[1]}, include_system=False).validate(logic)
    found = [*report.errors, *report.warnings, *report.hints]
    codes = (CLK_TXT_INITIAL_VALUE, CLK_TXT_INITIAL_REFUSED)
    return tag, [f for f in found if f.code in codes]


_NEVER_LOADS = "A CLICK never loads the initial value of a retentive address."


def _refused_message(default: str, reason: str = _DROPS_ROW, *, retentive: bool = False) -> str:
    """A copy on the first scan would overwrite a retentive value, so it gets no copy."""
    has = f"TXT1 (Greeting) has the initial value {default!r} (U+{ord(default):04X}). {reason}"
    if retentive:
        return f"{has} Leave the default blank. {_NEVER_LOADS}"
    return f"{has} Leave the default blank, and copy {default!r} into TXT1 on the first scan."


def test_an_initial_value_that_a_click_loads_as_another_byte_gets_a_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The simulation still starts the TXT with the default."""
    tag, findings = _txt_initial_value_findings("€")
    assert [(f.code, f.severity, f.message, f.suggestion) for f in findings] == [
        (
            CLK_TXT_INITIAL_VALUE,
            "hint",
            "TXT1 (Greeting) has the initial value '€' (U+20AC). A CLICK starts TXT1 with the "
            "byte ACh instead.",
            "Leave the default blank, and store '€' with copy() in a rung on "
            "system.sys.first_scan.",
        )
    ]
    with Program(strict=False) as program:
        with rung():
            out(Bool("Run"))
        with rung(tag == "A"):
            out(Bool("Hello"))
    results = _on_every_backend(program, monkeypatch, [tag])
    assert results == {name: ("€",) for name in results}


@pytest.mark.parametrize(
    ("default", "reason"),
    [("\n", _DROPS_ROW), ("\r", _DROPS_ROW), ("\x1a", _WONT_OPEN)],
    ids=["line-feed", "carriage-return", "1Ah"],
)
def test_an_initial_value_that_a_click_cannot_take_is_an_error(default: str, reason: str) -> None:
    findings = _txt_initial_value_findings(default)[1]
    assert [(f.code, f.severity, f.message, f.suggestion) for f in findings] == [
        (CLK_TXT_INITIAL_REFUSED, "error", _refused_message(default, reason), None)
    ]


@pytest.mark.parametrize("default", ["A", "\t", "\x07", "\x1f", "\xe9", "\x81", ""], ids=repr)
def test_an_initial_value_that_a_click_loads_as_written_gets_no_finding(default: str) -> None:
    assert _txt_initial_value_findings(default)[1] == []


def test_a_retentive_initial_value_gets_no_hint_but_a_refused_one_is_an_error() -> None:
    """A CLICK never loads a retentive row's initial value, but the export still refuses one."""
    assert _txt_initial_value_findings("€", retentive=True)[1] == []
    findings = _txt_initial_value_findings("\n", retentive=True)[1]
    assert [f.code for f in findings] == [CLK_TXT_INITIAL_REFUSED]
    # A copy on the first scan would overwrite the retained value at every STOP -> RUN.
    assert findings[0].message.endswith(f" Leave the default blank. {_NEVER_LOADS}")


def test_an_imported_retentive_row_keeps_its_byte_and_gets_no_finding(tmp_path: Path) -> None:
    path = tmp_path / "nicknames.csv"
    tag = Char("Greeting", default="€", retentive=True)
    TagMap({tag: ClickBlocks().txt[1]}, include_system=False).to_nickname_file(path)
    assert b",\x80,Yes," in path.read_bytes()
    imported = TagMap.from_nickname_file(path)
    greeting = next(e.logical for e in imported.tags() if e.logical.name == "Greeting")
    assert greeting.retentive is True
    assert greeting.default == "\x00"  # a CLICK never loads the initial value
    with Program() as logic:
        with rung(greeting == "A"):
            out(Bool("Hello"))
    report = imported.validate(logic)
    found = [*report.errors, *report.warnings, *report.hints]
    assert [f for f in found if f.code in (CLK_TXT_INITIAL_VALUE, CLK_TXT_INITIAL_REFUSED)] == []
    exported = tmp_path / "exported.csv"
    imported.to_nickname_file(exported)
    assert b",\x80,Yes," in exported.read_bytes()


def test_a_nickname_file_carries_a_control_character(tmp_path: Path) -> None:
    # Not retentive, because the import gives a retentive row a blank default.
    tag = Char("Greeting", default="\x07", retentive=False)
    path = tmp_path / "nicknames.csv"
    TagMap({tag: ClickBlocks().txt[1]}, include_system=False).to_nickname_file(path)
    imported = TagMap.from_nickname_file(path)
    greeting = next(e.logical for e in imported.tags() if e.logical.name == "Greeting")
    assert greeting.default == "\x07"
    with Program() as logic:
        with rung(greeting == "A"):
            out(Bool("Hello"))
    report = imported.validate(logic)
    found = [*report.errors, *report.warnings, *report.hints]
    assert [f for f in found if f.code in (CLK_TXT_INITIAL_VALUE, CLK_TXT_INITIAL_REFUSED)] == []


@pytest.mark.parametrize("default", ["", "\x00", None], ids=repr)
def test_a_nickname_file_writes_the_blank_as_an_empty_cell(
    default: str | None, tmp_path: Path
) -> None:
    """A blank that the author wrote turns retentive off, as any default does."""
    path = tmp_path / "nicknames.csv"
    tag = Char("Greeting", default=default)
    TagMap({tag: ClickBlocks().txt[1]}, include_system=False).to_nickname_file(path)
    retentive = b"Yes" if default is None else b"No"
    assert path.read_bytes().split(b"\r\n")[1] == b'TXT1,TEXT,"Greeting",,' + retentive + b',""'


# --- send() and receive() ---------------------------------------------------------------


@pytest.mark.parametrize("remote", ["TXT1", "raw"])
def test_text_sent_to_a_soft_plc_holds_the_table_bytes(
    remote: str, soft_plc: tuple[int, MemoryDataProvider]
) -> None:
    """A send of "€’" stores 80h and 92h, and a receive reads "€’" back.

    pyclickplc's memory provider holds each TXT as its table character, as pyrung does.
    """
    port, provider = soft_plc
    peer = ModbusTcpTarget(name="soft", ip="127.0.0.1", port=port)
    start = remote if remote == "TXT1" else ModbusAddress(36864, RegisterType.HOLDING)
    sent = Block("S", TagType.CHAR, 1, 2, default_factory=lambda addr: "\u20ac\u2019"[addr - 1])
    back = Block("R", TagType.CHAR, 1, 2)
    sent_ok, back_ok = Bool("SentOk"), Bool("BackOk")
    with Program(strict=False) as program:
        with rung(~sent_ok):
            send(target=peer, remote_start=start, source=sent.select(1, 2), success=sent_ok)
        with rung(sent_ok):
            receive(target=peer, remote_start=start, dest=back.select(1, 2), success=back_ok)

    plc = PLC(program)
    deadline = time.monotonic() + 10
    while not plc.current_state.tags.get("BackOk") and time.monotonic() < deadline:
        plc.step()
        time.sleep(0.005)
    assert [provider.read(f"TXT{i}") for i in (1, 2)] == ["€", "’"]
    assert [plc.current_state.tags[f"R{i}"] for i in (1, 2)] == ["\u20ac", "\u2019"]


# --- The generated Modbus server --------------------------------------------------------


def _generated_server(program: Program, mapping: TagMap, monkeypatch: pytest.MonkeyPatch) -> dict:
    result = _ctx_and_source(program, mapping)
    return _run_single_scan_source(
        result.code, monkeypatch, _IdleBase(), runtime_source=result.runtime
    )


def test_the_generated_server_serves_the_table_bytes_of_mapped_tags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    txt = ClickBlocks().txt
    first, second = Char("First", default="\u20ac"), Char("Second", default="\u2019")
    with Program(strict=False) as program:
        pass
    ns = _generated_server(program, TagMap({first: txt[1], second: txt[2]}), monkeypatch)
    txt1 = plc_to_modbus("TXT", 1)[0]
    answer = ns["_mb_handle"](_mbap(1, struct.pack(">BHH", 3, txt1, 1)), 12)
    assert struct.unpack(">H", answer[-2:])[0] == 0x9280
    ns["_mb_handle"](_mbap(2, struct.pack(">BHH", 6, txt1, 0x9A8A)), 12)
    assert (ns["_t_First"], ns["_t_Second"]) == ("\u0160", "\u0161")


def test_the_generated_server_serves_the_table_bytes_of_a_bank(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fill() makes the code keep TXT1..TXT4 in an array, which the server reads and writes."""
    txt = ClickBlocks().txt
    with Program(strict=False) as program:
        with rung():
            fill("\u20ac", txt.select(1, 2))
    ns = _generated_server(program, TagMap({}, include_system=False), monkeypatch)
    txt1 = plc_to_modbus("TXT", 1)[0]
    answer = ns["_mb_handle"](_mbap(1, struct.pack(">BHH", 3, txt1, 1)), 12)
    assert struct.unpack(">H", answer[-2:])[0] == 0x8080
    ns["_mb_handle"](_mbap(2, struct.pack(">BHH", 6, txt1, 0x9A8A)), 12)
    answer = ns["_mb_handle"](_mbap(3, struct.pack(">BHH", 3, txt1, 1)), 12)
    assert struct.unpack(">H", answer[-2:])[0] == 0x9A8A


def test_a_nickname_file_keeps_the_initial_value_that_the_program_shows(tmp_path: Path) -> None:
    """The nickname CSV is Windows-1252, so "€" is written as byte 80h and read back as "€"."""
    # Not retentive, because the import gives a retentive row a blank default.
    tag = Char("Greeting", default="\u20ac", retentive=False)
    path = tmp_path / "nicknames.csv"
    TagMap({tag: ClickBlocks().txt[1]}, include_system=False).to_nickname_file(path)
    assert b",\x80," in path.read_bytes()
    imported = TagMap.from_nickname_file(path)
    greeting = next(e.logical for e in imported.tags() if e.logical.name == "Greeting")
    assert greeting.default == "\u20ac"
    with Program() as logic:
        with rung(greeting == "A"):
            out(Bool("Hello"))
    found = [f for f in imported.validate(logic).hints if f.code == CLK_TXT_INITIAL_VALUE]
    assert [f.message.split(". ")[0] for f in found] == [
        "TXT1 (Greeting) has the initial value '€' (U+20AC)"
    ]


def test_the_ladder_export_warns_about_the_initial_value() -> None:
    blocks = ClickBlocks()
    tag = Char("Greeting", default="\u20ac", retentive=False)
    with Program() as logic:
        with rung(tag == "A"):
            out(blocks.y[1])
    with pytest.warns(UserWarning, match=r"\[CLK_TXT_INITIAL_VALUE\] warning"):
        pyrung_to_ladder(logic, TagMap({tag: blocks.txt[1]}, include_system=False))


@pytest.mark.parametrize(
    "allow", [(), (CLK_TXT_INITIAL_VALUE,)], ids=["plain", "other-code-allowed"]
)
def test_the_ladder_export_refuses_a_line_break_initial_value(allow: tuple[str, ...]) -> None:
    blocks = ClickBlocks()
    tag = Char("Greeting", default="\n")
    with Program() as logic:
        with rung(tag == "A"):
            out(blocks.y[1])
    mapping = TagMap({tag: blocks.txt[1]}, include_system=False)
    with pytest.raises(LadderExportError) as refused:
        pyrung_to_ladder(logic, mapping, allow=allow)
    assert _refused_message("\n") in str(refused.value)
    with pytest.raises(ValueError, match="allow= names CLK_TXT_INITIAL_REFUSED"):
        pyrung_to_ladder(logic, mapping, allow=(*allow, CLK_TXT_INITIAL_REFUSED))


@pytest.mark.parametrize(
    ("default", "reason"), [("\r", _DROPS_ROW), ("\x1a", _WONT_OPEN)], ids=["0Dh", "1Ah"]
)
def test_a_nickname_file_refuses_an_initial_value_that_click_cannot_take(
    default: str, reason: str, tmp_path: Path
) -> None:
    tag = Char("Greeting", default=default)
    path = tmp_path / "nicknames.csv"
    with pytest.raises(ValueError) as refused:
        TagMap({tag: ClickBlocks().txt[1]}, include_system=False).to_nickname_file(path)
    assert str(refused.value) == (
        f"[CLK_TXT_INITIAL_REFUSED] error\n  {_refused_message(default, reason)}\n --> tag_map"
    )
    assert not path.exists()


@pytest.mark.parametrize("output", [False, True], ids=["text", "files"])
def test_an_import_refuses_a_nickname_file_with_a_line_break(tmp_path: Path, output: bool) -> None:
    """A CLICK never exports such a file.  A hand-edited one is refused before any file is written."""
    nicknames = tmp_path / "nicknames.csv"
    nicknames.write_bytes(
        b"Address,Data Type,Nickname,Initial Value,Retentive,Address Comment\r\n"
        b'TXT1,TEXT,"Greeting","\n",Yes,""\r\n'
    )
    bundle = LadderBundle(
        main_rows=(
            CSV_HEADER,
            ("R", 'TXT1=="A"', *["-"] * 30, "out(Y001)"),
        ),
        subroutine_rows=(),
    )
    out_dir = tmp_path / "out"
    with pytest.raises(ValueError) as refused:
        ladder_to_pyrung_project(
            bundle, nickname_csv=nicknames, output_dir=out_dir if output else None
        )
    # The value is in the file, so the advice is to change the file. The row is retentive,
    # and a copy on the first scan would overwrite its value.
    assert (
        "TXT1 (Greeting) has the initial value '\\n' (U+000A). "
        f"{_DROPS_ROW} Clear the Initial Value of TXT1 in nicknames.csv. {_NEVER_LOADS}"
    ) in str(refused.value)
    assert not out_dir.exists()
