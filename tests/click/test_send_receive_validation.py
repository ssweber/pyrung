"""CLICK validation of send() and receive(), which laddercodec's Send and Receive check.

These tests cover how a refusal prints: the call, the caret under the refused argument, and
the hint. Both calls take only keywords, so the caret marks a keyword's value, and a
refusal of the target marks the whole target.
"""

from __future__ import annotations

import pytest
from laddercodec import Code, CsvReadError

from pyrung.click import ClickBlocks, TagMap, pyrung_to_ladder
from pyrung.click.ladder import LadderExportError
from pyrung.click.validation import (
    CLK_BANK_UNRESOLVED,
    CLK_MODBUS_TARGET_NAME_ONLY,
    validate_click_program,
)
from pyrung.click.validation.families import send_receive as send_receive_family
from pyrung.core import Block, Bool, Dint, Int, TagType
from pyrung.core.instruction.send_receive import (
    ModbusAddress,
    ModbusRtuTarget,
    ModbusTcpTarget,
    RegisterType,
    receive,
    send,
)
from pyrung.core.program import Program, rung

x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()

_TARGET = ModbusTcpTarget("plc2", "192.168.1.2")
_TARGET_TEXT = "ModbusTcpTarget('plc2', '192.168.1.2')"


def _program(write) -> Program:
    prog = Program(strict=False)
    with prog:
        with rung(x[1]):
            write()
    return prog


def _errors(write, mappings=()):
    tag_map = TagMap(list(mappings), include_system=False)
    return validate_click_program(_program(write), tag_map, mode="strict").errors


def _frame(finding):
    (frame,) = finding.display.frames
    return frame.lines, frame.caret


def _marked(finding) -> str:
    (frame,) = finding.display.frames
    _line, start, width = frame.caret
    return frame.lines[0][start : start + width]


def _send(**keywords):
    keywords = {"target": _TARGET, "remote_start": "DS1", "source": ds[5], **keywords}
    return lambda: send(**keywords)


def _receive(**keywords):
    keywords = {"target": _TARGET, "remote_start": "DS1", "dest": ds[5], **keywords}
    return lambda: receive(**keywords)


def test_a_refused_source_marks_the_source():
    (finding,) = _errors(_send(source=x[5], success=c[2]))
    assert finding.code == Code.BANK_NOT_ALLOWED
    line = f"send(target={_TARGET_TEXT}, remote_start='DS1', source=X005, success=C2)"
    assert _frame(finding) == ((line,), (0, line.index("X005"), 4))
    assert finding.location == "main.rung[1].instruction[0](ModbusSendInstruction).instruction"


def test_a_refused_destination_marks_the_dest_keyword():
    (finding,) = _errors(_receive(dest=x[5], success=c[2]))
    assert finding.code == Code.BANK_NOT_ALLOWED
    line = f"receive(target={_TARGET_TEXT}, remote_start='DS1', dest=X005, success=C2)"
    assert _frame(finding) == ((line,), (0, line.index("X005"), 4))


@pytest.mark.parametrize("write", [_send, _receive], ids=["send", "receive"])
@pytest.mark.parametrize("keyword", ["success", "error"])
def test_a_refused_status_bit_marks_its_keyword(write, keyword):
    (finding,) = _errors(write(**{keyword: y[3]}))
    assert finding.code == Code.BANK_NOT_ALLOWED
    assert _marked(finding) == "Y003"
    assert finding.display.frames[0].lines[0].endswith(f"{keyword}=Y003)")


@pytest.mark.parametrize(
    "write, keyword", [(_send, "sending"), (_receive, "receiving")], ids=["send", "receive"]
)
def test_a_refused_busy_flag_marks_its_keyword(write, keyword):
    (finding,) = _errors(write(**{keyword: x[3]}))
    assert finding.code == Code.BANK_NOT_ALLOWED
    assert finding.display.frames[0].lines[0].endswith(f"{keyword}=X003)")
    assert _marked(finding) == "X003"


def test_a_refused_exception_response_marks_its_keyword():
    (finding,) = _errors(_send(exception_response=td[3]))
    assert finding.code == Code.BANK_NOT_ALLOWED
    assert _marked(finding) == "TD3"


def test_a_refused_target_marks_the_whole_target():
    bad = ModbusTcpTarget("plc2", "999.1.1.1")
    (finding,) = _errors(_send(target=bad))
    assert finding.code == Code.INVALID_MODBUS_TARGET
    assert _marked(finding) == "ModbusTcpTarget('plc2', '999.1.1.1')"


def test_a_target_shows_the_values_that_are_not_the_default():
    bad = ModbusRtuTarget("rtu", device_id=9, com_port="slot0_1")
    call = _send(target=bad, word_swap=True)
    # The call is shown in full, so the author sees the device id and the port.
    (finding,) = _errors(call)
    assert finding.code == Code.OPTION_NOT_OFFERED
    line = finding.display.frames[0].lines[0]
    assert line.startswith("send(target=ModbusRtuTarget('rtu', device_id=9, com_port='slot0_1')")
    assert _marked(finding) == "True"


def test_a_refused_remote_start_marks_the_remote_start():
    (finding,) = _errors(_send(remote_start="SD1"))
    assert finding.code == Code.NOT_WRITABLE
    assert _marked(finding) == "'SD1'"


def test_a_remote_address_is_shown_as_the_author_wrote_it():
    address = ModbusAddress("FFFEh", RegisterType.HOLDING)
    (finding,) = _errors(_send(remote_start=address, source=ds.select(1, 4)))
    assert finding.code == Code.COUNT_OUT_OF_RANGE
    line = finding.display.frames[0].lines[0]
    assert "remote_start=ModbusAddress('FFFEh', RegisterType.HOLDING)" in line
    assert _marked(finding) == "DS1..DS4"


def test_the_label_gives_the_address_and_the_hint_gives_clicks_error():
    source = Bool("Src")
    (finding,) = _errors(_send(source=source), [source.map_to(x[5])])
    label = finding.display.frames[0].caret_label
    assert "X005" in label
    assert "Src" not in label
    assert "OBJ-004" in finding.display.hint
    assert finding.message.isascii()


def test_a_word_swap_that_the_remote_start_cannot_take_marks_the_flag():
    (finding,) = _errors(_send(word_swap=True))
    assert finding.code == Code.OPTION_NOT_OFFERED
    assert finding.display.frames[0].lines[0].endswith("word_swap=True)")
    assert _marked(finding) == "True"


@pytest.mark.parametrize(
    "write",
    [
        _send(source=ds[5], sending=c[1], success=c[2], error=c[3], exception_response=ds[9]),
        _send(source=dd[5], remote_start="DD1", success=c[2]),
        _send(source=c[5], remote_start="C1", success=c[2]),
        _send(source=txt[5], remote_start="TXT1"),
        _send(source=ds.select(1, 4), remote_start="DS10"),
        _send(source=ds[5], target=ModbusRtuTarget("rtu", device_id=7)),
        _send(source=ds[5], remote_start=ModbusAddress(400001)),
        _receive(dest=ds[5], receiving=c[1], success=c[2], error=c[3], exception_response=dd[9]),
        _receive(dest=y[5], remote_start="C1"),
        _receive(dest=txt.select(1, 2), remote_start="TXT1"),
    ],
    ids=[
        "send all flags",
        "send DD",
        "send C",
        "send TXT",
        "send range",
        "send RTU",
        "send MODBUS 984",
        "receive all flags",
        "receive Y",
        "receive TXT",
    ],
)
def test_a_call_that_click_takes_passes(write):
    assert _errors(write) == ()


@pytest.mark.parametrize(
    ("write", "verb"),
    [(_send(target="plc"), "send"), (_receive(target="plc"), "receive")],
    ids=["send", "receive"],
)
def test_a_target_that_is_only_a_name_is_an_error_that_the_export_refuses(write, verb):
    # CLICK needs the address of the target, so warn mode reports the call as an error too.
    report = validate_click_program(_program(write), TagMap(), mode="warn")
    (finding,) = report.errors
    assert finding.code == CLK_MODBUS_TARGET_NAME_ONLY
    assert f"target='plc', which is only a name. A CLICK {verb}() needs" in finding.message
    with pytest.raises(LadderExportError, match=CLK_MODBUS_TARGET_NAME_ONLY):
        pyrung_to_ladder(_program(write), TagMap())
    # Without the check, the render refuses the target in its own words.
    with pytest.raises(LadderExportError) as refused:
        pyrung_to_ladder(_program(write), TagMap(), validate=False)
    (issue,) = refused.value.issues
    assert issue["message"] == (
        f"target='plc' is only a name. A CLICK {verb}() needs the address of its target. "
        "Give the address with ModbusTcpTarget or ModbusRtuTarget."
    )
    assert issue["path"].endswith(".target")


def test_a_status_bit_left_off_needs_no_address():
    source = Int("Src")
    assert _errors(_send(source=source), [source.map_to(ds[5])]) == ()
    dest = Int("Dst")
    assert _errors(_receive(dest=dest), [dest.map_to(ds[6])]) == ()


@pytest.mark.parametrize("write", [_send, _receive], ids=["send", "receive"])
def test_each_unmapped_operand_names_its_argument(write):
    local, ok, busy, exception = Int("Local"), Bool("Ok"), Bool("Busy"), Int("Exc")
    keyword = "source" if write is _send else "dest"
    flag = "sending" if write is _send else "receiving"
    findings = _errors(
        write(**{keyword: local, flag: busy, "success": ok, "exception_response": exception})
    )
    assert [f.code for f in findings] == [CLK_BANK_UNRESOLVED] * 4
    word = "source" if write is _send else "destination"
    assert [f.message.split(" at ")[0] for f in findings] == [
        f"pyrung cannot find one CLICK address for the {word}",
        f"pyrung cannot find one CLICK address for the {flag} flag",
        "pyrung cannot find one CLICK address for the success flag",
        "pyrung cannot find one CLICK address for the exception response flag",
    ]


def test_an_unmapped_device_id_is_reported():
    device_id = Int("Slave")
    target = ModbusTcpTarget("plc2", "192.168.1.2", device_id=device_id)
    (finding,) = _errors(_send(target=target))
    assert finding.code == CLK_BANK_UNRESOLVED
    assert finding.message.startswith("pyrung cannot find one CLICK address for the device id")
    assert finding.location.endswith("instruction.device_id")


def test_a_device_id_outside_ds_marks_the_target():
    device_id = Int("Slave")
    target = ModbusTcpTarget("plc2", "192.168.1.2", device_id=device_id)
    (finding,) = _errors(_send(target=target), [device_id.map_to(td[3])])
    assert finding.code == Code.INVALID_MODBUS_TARGET
    line = finding.display.frames[0].lines[0]
    assert line.startswith("send(target=ModbusTcpTarget('plc2', '192.168.1.2', device_id=Slave)")
    assert _marked(finding).startswith("ModbusTcpTarget(")


def test_a_source_of_scattered_addresses_is_refused():
    gap = Block("Gap", TagType.INT, 1, 3)
    mappings = [gap[1].map_to(ds[1]), gap[2].map_to(ds[2]), gap[3].map_to(ds[5])]
    (finding,) = _errors(_send(source=gap.select(1, 3)), mappings)
    assert finding.code == "CLK_COPY_RANGE_NOT_CONSECUTIVE"
    (finding,) = _errors(_receive(dest=gap.select(1, 3)), mappings)
    assert finding.code == "CLK_COPY_RANGE_NOT_CONSECUTIVE"


def _gapped_ranges():
    gap = Block("Gap", TagType.INT, 1, 3)
    scattered = [gap[1].map_to(ds[1]), gap[2].map_to(ds[2]), gap[3].map_to(ds[5])]
    desc = Block("Desc", TagType.INT, 1, 3)
    descending = [desc[1].map_to(ds[13]), desc[2].map_to(ds[12]), desc[3].map_to(ds[11])]
    return {
        "scattered": (gap.select(1, 3), scattered),
        "reversed": (ds.select(1, 3).reverse(), []),
        "mapped-descending": (desc.select(1, 3), descending),
    }


@pytest.mark.parametrize("kind", ["scattered", "reversed", "mapped-descending"])
@pytest.mark.parametrize("call", [_send, _receive], ids=["send", "receive"])
def test_the_export_refuses_a_gapped_range_without_the_precheck(call, kind):
    block_range, mappings = _gapped_ranges()[kind]
    keyword = "source" if call is _send else "dest"
    tag_map = TagMap(mappings, include_system=False)
    with pytest.raises(LadderExportError, match="CLK_COPY_RANGE_NOT_CONSECUTIVE"):
        pyrung_to_ladder(
            _program(call(**{keyword: block_range})),
            tag_map,
            validate=False,
        )


def test_the_export_refuses_a_send_range_that_skips_addresses_without_the_precheck():
    with pytest.raises(LadderExportError, match="CLK_COPY_RANGE_NOT_CONSECUTIVE"):
        pyrung_to_ladder(_program(_send(source=y.select(15, 21))), TagMap(), validate=False)


def test_a_range_that_is_too_long_marks_the_range():
    (finding,) = _errors(_send(source=ds.select(1, 128)))
    assert finding.code == Code.COUNT_OUT_OF_RANGE
    assert _marked(finding) == "DS1..DS128"


def test_the_export_refuses_a_call_that_click_refuses():
    with pytest.raises(LadderExportError, match=Code.BANK_NOT_ALLOWED):
        pyrung_to_ladder(_program(_send(source=x[5])), TagMap())
    with pytest.raises(LadderExportError, match=Code.BANK_NOT_ALLOWED):
        pyrung_to_ladder(_program(_receive(dest=x[5])), TagMap())


def test_allow_names_the_code_that_laddercodec_reports():
    write = _receive(dest=x[5])
    rows = pyrung_to_ladder(_program(write), TagMap(), allow=(Code.BANK_NOT_ALLOWED,)).main_rows
    assert any("dest=X005" in cell for row in rows for cell in row)


# laddercodec won't build these cells even when their code is allowed.
_REFUSED_UNDER_ALLOW = {
    "bit-source": _send(source=x[5]),
    "register-source-to-bit": _send(remote_start="C1", source=ds[5]),
    "remote-sc": _send(remote_start="SC1", source=c[1]),
}


@pytest.mark.parametrize("write", _REFUSED_UNDER_ALLOW.values(), ids=_REFUSED_UNDER_ALLOW.keys())
def test_the_export_refuses_a_send_that_laddercodec_cannot_build_under_allow(write):
    with pytest.raises(LadderExportError, match="Could not write send"):
        pyrung_to_ladder(_program(write), TagMap(), allow=(Code.BANK_NOT_ALLOWED,))


@pytest.mark.parametrize("write", _REFUSED_UNDER_ALLOW.values(), ids=_REFUSED_UNDER_ALLOW.keys())
def test_warn_mode_reports_a_send_refused_under_allow_as_an_error(write):
    report = validate_click_program(_program(write), TagMap(), mode="warn")
    assert [f.code for f in report.errors] == [Code.BANK_NOT_ALLOWED]
    assert not report.warnings
    assert not report.hints


def test_warn_mode_reports_a_refusal_that_allow_lifts_as_a_hint():
    report = validate_click_program(_program(_receive(dest=x[5])), TagMap(), mode="warn")
    assert [f.code for f in report.hints] == [Code.BANK_NOT_ALLOWED]
    assert not report.warnings


def _cell(write) -> str:
    rows = pyrung_to_ladder(_program(write), TagMap(include_system=False)).main_rows
    (cell,) = [cell for row in rows for cell in row if cell.startswith(("send(", "receive("))]
    return cell


def test_the_export_writes_an_x_remote_start_as_click_shows_it():
    cell = _cell(_receive(remote_start="X1", dest=c[1]))
    assert 'remote_start="X001"' in cell


def test_the_export_writes_an_ip_without_leading_zeros():
    target = ModbusTcpTarget("plc2", "010.000.000.005")
    cell = _cell(_send(target=target))
    assert 'ip="10.0.0.5"' in cell


def test_the_export_writes_a_range_of_one_address_as_the_address():
    cell = _cell(_send(source=ds.select(5, 5)))
    assert cell.endswith(",source=DS5)")


def _allowed_cell(write) -> str:
    """Return the cell that the export writes when every finding of *write* is allowed."""
    tag_map = TagMap(include_system=False)
    codes = [f.code for f in validate_click_program(_program(write), tag_map, mode="warn").hints]
    rows = pyrung_to_ladder(_program(write), tag_map, allow=codes).main_rows
    (cell,) = [cell for row in rows for cell in row if cell.startswith(("send(", "receive("))]
    return cell


# CLICK numbers XD and YD by the number it shows. pyclickplc's index for XD1 is 2.
@pytest.mark.parametrize(
    ("write", "text"),
    [
        (_receive(dest=xd.select(1, 3)), ",dest=XD1..XD3"),
        (_receive(dest=yd.select(1, 4)), ",dest=YD1..YD4"),
        (_receive(dest=xd.select(0, 2)), ",dest=XD0..XD2"),
        (_receive(remote_start="XD1", dest=ds[1]), 'remote_start="XD1"'),
        (_send(remote_start="YD3", source=ds[1]), 'remote_start="YD3"'),
    ],
    ids=["xd-range", "yd-range", "xd0-range", "remote-xd1", "remote-yd3"],
)
def test_the_export_writes_an_xd_or_yd_address_as_click_shows_it(write, text):
    assert text in _allowed_cell(write)


@pytest.mark.parametrize(
    ("text", "span"),
    [
        ("X001..X021", ("X001", 17)),
        ("Y001..Y116", ("Y001", 48)),
        ("XD0..XD2", ("XD0", 3)),
        ("YD1..YD4", ("YD1", 4)),
        ("DS5", ("DS5", 1)),
    ],
)
def test_a_range_counts_the_addresses_that_click_shows(text, span):
    # The export refuses an X or Y range that skips addresses, so only _span() sees one.
    assert send_receive_family._span(text) == span


def test_validate_false_writes_pyrungs_own_text_for_a_refused_send():
    rows = pyrung_to_ladder(_program(_send(source=x[5])), TagMap(), validate=False).main_rows
    assert any(
        cell.startswith("send(") and cell.endswith("source=X005)") for row in rows for cell in row
    )


def test_allow_with_the_old_bank_code_names_what_replaced_it():
    with pytest.raises(ValueError, match="no longer reports CLK_BANK_WRONG_ROLE. Pass bank-not"):
        pyrung_to_ladder(_program(_send(source=x[5])), TagMap(), allow=("CLK_BANK_WRONG_ROLE",))


def test_a_local_tag_at_the_remote_address_does_not_name_it():
    source, exception = Dint("Src"), Int("Exc")
    findings = _errors(
        _send(source=source, exception_response=exception),
        [source.map_to(dd[5]), exception.map_to(ds[1])],
    )
    remote = [
        f for f in findings if f.code == Code.BANK_NOT_ALLOWED and "remote_start" in f.message
    ]
    assert remote
    for finding in remote:
        assert "Exc (DS1)" not in finding.message
        assert "Exc" not in finding.display.frames[0].caret_label


@pytest.mark.parametrize(
    "write, keyword, hint",
    [(_send, "source", "Pick a slave address in DD or CTD"), (_receive, "dest", "takes DD, CTD")],
)
def test_a_pairing_refusal_names_the_banks_that_pair(write, keyword, hint):
    (finding,) = _errors(write(**{keyword: dd[5]}))
    assert hint in finding.display.hint
    assert "not confirmed" not in finding.display.hint


@pytest.mark.parametrize("write", [_send, _receive], ids=["send", "receive"])
@pytest.mark.parametrize("keyword", ["success", "error"])
@pytest.mark.parametrize("bank", [x, y, sc], ids=["X", "Y", "SC"])
def test_a_status_bit_outside_c_is_refused(write, keyword, bank):
    (finding,) = _errors(write(**{keyword: bank[3]}))
    assert finding.code == Code.BANK_NOT_ALLOWED
    assert finding.display.frames[0].lines[0].endswith(f"{keyword}={_marked(finding)})")


@pytest.mark.parametrize("write", [_send, _receive], ids=["send", "receive"])
@pytest.mark.parametrize("bank", [x, y, sc], ids=["X", "Y", "SC"])
def test_a_busy_flag_outside_c_is_refused(write, bank):
    keyword = "sending" if write is _send else "receiving"
    (finding,) = _errors(write(**{keyword: bank[3]}))
    assert finding.code == Code.BANK_NOT_ALLOWED


@pytest.mark.parametrize("write", [_send, _receive], ids=["send", "receive"])
@pytest.mark.parametrize("bank", [td, sd], ids=["TD", "SD"])
def test_an_exception_response_outside_ds_and_dd_is_refused(write, bank):
    (finding,) = _errors(write(exception_response=bank[3]))
    assert finding.code == Code.BANK_NOT_ALLOWED


@pytest.mark.parametrize("bank", [x, sc], ids=["X", "SC"])
def test_a_receive_destination_in_a_read_only_bank_is_refused(bank):
    (finding,) = _errors(_receive(dest=bank[5]))
    assert finding.code == Code.BANK_NOT_ALLOWED


@pytest.mark.parametrize("write", [_send, _receive], ids=["send", "receive"])
def test_a_call_that_laddercodec_cannot_build_is_a_finding(write, monkeypatch):
    def refuse(**fields):
        raise CsvReadError(f"Could not read {fields['target']!r} as written.")

    monkeypatch.setattr(send_receive_family, "Send", refuse)
    monkeypatch.setattr(send_receive_family, "Receive", refuse)
    (finding,) = _errors(write())
    assert finding.code == str(Code.INVALID_TOKEN)
    assert "CLICK cannot read" in finding.message
    assert "Could not read" in finding.message
    assert finding.message.isascii()


@pytest.mark.parametrize("start", [2, 4, 1000])
def test_a_send_of_text_from_an_even_address_is_refused(start):
    # CLICK starts a Send of TXT at an odd address (OBJ-028).
    write = _send(remote_start="TXT1", source=txt[start])
    (finding,) = _errors(write)
    assert finding.code == Code.TXT_START_NOT_ODD
    with pytest.raises(LadderExportError, match="txt-start-not-odd"):
        pyrung_to_ladder(_program(write), TagMap(include_system=False))


@pytest.mark.parametrize("start", [1, 3, 999])
def test_a_send_of_text_from_an_odd_address_passes(start):
    assert not _errors(_send(remote_start="TXT1", source=txt[start]))
