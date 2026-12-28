"""Every debugger command that reads a tag knows the names that ``force`` knows."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from pyrung.dap.adapter import DAPAdapter
from tests.dap.test_adapter import _drain_messages, _wait_for_stop_reason
from tests.dap.test_console import _send_request, _single_response

#: ``fill()`` reaches Rq1 to Rq3 as a range, and ``copy()`` reaches Tbl1 to Tbl5 with a pointer.
#: No scan has stored one of them, and no rung reaches Rq5.
PROGRAM = """\
from pyrung import PLC, Block, Bool, Int, Program, TagType, copy, fill, rung
from pyrung.click import ClickBlocks, TagMap

Go = Bool("Go")
Rq = Block("Rq", TagType.INT, 1, 5)
Tbl = Block("Tbl", TagType.INT, 1, 5, default_factory=lambda index: index * 3)
Ptr = Int("Ptr", default=1)
Dest = Int("Dest")

with Program() as logic:
    with rung(Go):
        fill(7, Rq.select(1, 3))
    with rung(Go):
        copy(Tbl[Ptr], Dest)

runner = PLC(logic, dt=0.010)
"""

MAPPED = (
    PROGRAM
    + """
blocks = ClickBlocks()
mapping = TagMap({Go: blocks.x[1], Rq: blocks.ds.select(1, 5)})
"""
)


class _Session:
    def __init__(self, tmp_path: Path, source: str) -> None:
        self.out = io.BytesIO()
        self.adapter = DAPAdapter(in_stream=io.BytesIO(), out_stream=self.out)
        self.script = tmp_path / "logic.py"
        self.script.write_text(source, encoding="utf-8")
        assert self.request("launch", program=str(self.script))["success"]
        self.request("configurationDone")

    def request(self, command: str, **arguments: Any) -> dict[str, Any]:
        return _single_response(
            _send_request(self.adapter, self.out, seq=1, command=command, arguments=arguments)
        )

    def ask(self, line: str, context: str = "repl") -> str:
        response = self.request("evaluate", expression=line, context=context)
        return response["body"]["result"] if response["success"] else response["message"]


@pytest.fixture
def session(tmp_path: Path) -> _Session:
    return _Session(tmp_path, PROGRAM)


@pytest.fixture
def mapped(tmp_path: Path) -> _Session:
    return _Session(tmp_path, MAPPED)


def test_a_slot_has_its_default_before_the_first_scan(session: _Session) -> None:
    assert session.ask("get Rq2 Tbl3") == "Rq2 = 0\nTbl3 = 9"
    assert session.ask("assert Tbl3 == 9") == "assert ok: Tbl3 = 9"
    assert session.ask("Tbl3", "watch") == "9"
    assert session.ask("Tbl[3] == 9, ~Rq2", "watch") == "True"
    assert session.ask("simplified Tbl3") == (
        "'Tbl3' is not a terminal tag. Only terminals have simplified forms."
    )


def test_run_until_waits_for_a_slot_that_no_scan_has_stored(session: _Session) -> None:
    session.ask("force Go true")
    assert session.ask("run until Rq2 == 7 within 5") == (
        "Ran 1 scan(s) (0.010s elapsed), now at scan 1, Rq2 == 7 is true"
    )


def test_a_breakpoint_condition_reads_a_slot_that_no_scan_has_stored(session: _Session) -> None:
    line = 1 + PROGRAM.splitlines().index("    with rung(Go):")

    def scans_run(condition: str) -> str:
        breakpoints = [{"line": line, "condition": condition}]
        answer = session.request(
            "setBreakpoints", source={"path": str(session.script)}, breakpoints=breakpoints
        )
        assert answer["body"]["breakpoints"][0]["verified"]
        return session.ask("run 3").split(",")[0]

    assert scans_run("Tbl3 == 8") == "Ran 3 scan(s)"
    assert scans_run("Tbl3 == 9") == "Ran 1 scan(s)"


@pytest.mark.parametrize("name", ["Rq5", "Nope", "DS2"])
def test_a_name_that_the_program_does_not_have_is_refused(session: _Session, name: str) -> None:
    assert session.ask(f"get {name}") == f"Unknown tag '{name}'."
    assert session.ask(f"simplified {name}") == f"Unknown tag '{name}'."
    unknown = f"Unknown tag or memory reference: {name}"
    assert session.ask(f"assert {name} == 0") == unknown
    assert session.ask(f"run until {name} == 0 within 5") == unknown
    assert session.ask(f"{name} == 0", "watch") == unknown
    assert session.ask(f"why Dest {name}") == f"Unknown tag '{name}'."
    assert session.ask(f"monitor {name}") == f"Unknown tag '{name}'."
    assert session.ask(f"unmonitor {name}") == f"No monitor on {name}"
    for command, arguments in (
        ("pyrungCausal", {"query": f"why:{name}"}),
        ("pyrungAddMonitor", {"tag": name}),
    ):
        answer = session.request(command, **arguments)
        assert (answer["success"], answer["message"]) == (False, f"Unknown tag '{name}'.")
    assert session.request("pyrungListMonitors")["body"]["monitors"] == []


def test_the_commands_take_a_click_address(mapped: _Session) -> None:
    mapped.ask("force X001 true")
    assert mapped.ask("get X001 DS2") == "X001 = True\nDS2 = 0"
    assert mapped.ask("run until DS2 == 7 within 5").endswith("DS2 == 7 is true")
    assert mapped.ask("assert DS2 == 7") == "assert ok: DS2 = 7"
    assert mapped.ask("DS2 > 6, X001", "watch") == "True"
    assert mapped.ask("why DS2") == mapped.ask("why Rq2")
    assert mapped.ask("cause DS2") == mapped.ask("cause Rq2")
    for command in ("why", "cause"):
        by_address, by_name = (
            mapped.request("pyrungCausal", query=f"{command}:{name}")["body"]
            for name in ("DS2", "Rq2")
        )
        assert by_address["ok"] and by_address["chain"] == by_name["chain"]
    assert mapped.ask("simplified DS2") == mapped.ask("simplified Rq2")
    assert mapped.ask("monitor DS2") == "Monitor added: Rq2 (id=1)"
    assert mapped.ask("unmonitor DS2") == "Monitor removed: Rq2"
    assert mapped.ask("get DS99") == "DS99 = 0"
    assert mapped.ask("get DS9999") == "Unknown tag 'DS9999'."


#: No rung uses Spare, Rq2 to Rq5, Pump_Speed or a nickname below the TagMap.
UNUSED = """\
from pyrung import PLC, UDT, Block, Bool, Int, Program, TagType, copy, out, rung
from pyrung.click import ClickBlocks, TagMap

class PumpType(UDT):
    Run: Bool
    Speed: Int

Pump = PumpType(name="Pump")
Go = Bool("Go")
Spare = Int("Spare", default=4, choices={4: "IDLE", 9: "HELD"})
Rq = Block("Rq", TagType.INT, 1, 5, default_factory=lambda index: index * 3)
Rq.slot(4, choices={12: "IDLE", 9: "HELD"})

with Program() as logic:
    with rung(Go):
        out(Pump.Run)
        copy(1, Rq[1])

runner = PLC(logic, dt=0.010)
blocks = ClickBlocks()
mapping = TagMap({Go: blocks.x[1], Spare: blocks.ds[7], Rq: blocks.ds.select(21, 25)})
blocks.ds.slot(90, name="SlotDS", choices={0: "IDLE", 9: "HELD"})
blocks.td.slot(2, name="HoldTimer_Acc", choices={0: "IDLE", 9: "HELD"})
blocks.ctd.slot(2, name="Batch_Acc")
blocks.sc.slot(100, name="Port_Ready")
blocks.sd.slot(1000, name="My_Word")
"""

#: The debugger finds the bank blocks only in a variable with the name ``blocks``.
NO_BLOCKS = UNUSED.replace("blocks", "banks")

#: What to type, the name that it stands for, and the value that it has without a scan.
MAPPED_NAMES = [
    ("Spare", "Spare", "4"),
    ("DS7", "Spare", "4"),
    ("ds7", "Spare", "4"),
    ("Rq5", "Rq5", "15"),
    ("DS25", "Rq5", "15"),
]
BANK_NAMES = [
    ("DS50", "DS50", "0"),
    ("C9", "C9", "False"),
    ("SlotDS", "SlotDS", "0"),
    ("DS90", "SlotDS", "0"),
    ("HoldTimer_Acc", "HoldTimer_Acc", "0"),
    ("Batch_Acc", "Batch_Acc", "0"),
    ("Port_Ready", "Port_Ready", "False"),
    ("My_Word", "My_Word", "0"),
]
#: The program does not say what these hold.
NO_VALUE = [("TD2", "TD2", None), ("td2", "TD2", None), ("Pump_Speed", "Pump_Speed", None)]


@pytest.mark.parametrize(
    ("source", "typed", "name", "value"),
    [
        *((UNUSED, *each) for each in (*MAPPED_NAMES, *BANK_NAMES, *NO_VALUE)),
        *((NO_BLOCKS, *each) for each in (*MAPPED_NAMES, ("DS50", "DS50", None), *NO_VALUE)),
    ],
)
def test_every_command_knows_a_name_that_no_rung_uses(
    tmp_path: Path, source: str, typed: str, name: str, value: str | None
) -> None:
    session = _Session(tmp_path, source)
    answer = session.ask(f"why {typed}")
    assert answer.startswith(f"{name} = ") and "no rung writes it" in answer
    assert session.request("pyrungCausal", query=f"why:{typed}")["success"]
    assert "no tag named" not in session.ask(f"cause {typed}")
    assert session.ask(f"monitor {typed}") == f"Monitor added: {name} (id=1)"
    assert session.ask(f"unmonitor {typed}") == f"Monitor removed: {name}"
    assert session.request("pyrungAddMonitor", tag=typed)["body"]["tag"] == name
    if value is not None:
        assert session.ask(f"get {typed}") == f"{typed} = {value}"
        assert session.ask(typed, "watch") == value
        assert session.ask(f"assert {typed} == {value}").startswith("assert ok")

    # A condition reads the same value, or 0.
    line = 1 + source.splitlines().index("    with rung(Go):")
    where = {"path": str(session.script)}
    for condition, ran in (
        (f"{typed} != {value or 0}", "Ran 3"),
        (f"{typed} == {value or 0}", "Ran 1"),
    ):
        breakpoints = [{"line": line, "condition": condition}]
        answer = session.request("setBreakpoints", source=where, breakpoints=breakpoints)
        assert answer["body"]["breakpoints"][0]["verified"]
        assert session.ask("run 3").startswith(f"{ran} scan(s)")
    breakpoints = [{"dataId": f"tag:{name}", "condition": condition}]
    answer = session.request("setDataBreakpoints", breakpoints=breakpoints)
    assert answer["body"]["breakpoints"][0]["verified"]


def test_why_and_monitor_take_a_system_point(tmp_path: Path) -> None:
    session = _Session(tmp_path, UNUSED)
    assert "[why]" in session.ask("why sys.first_scan")
    assert session.ask("monitor sys.first_scan") == "Monitor added: sys.first_scan (id=1)"


@pytest.mark.parametrize(
    ("condition", "address"),
    [
        ("Spare == 9", "DS7"),
        ("Spare == HELD", "DS7"),
        ("DS7 == HELD", "DS7"),
        ("DS50 == 9", "DS50"),
    ],
)
def test_a_breakpoint_waits_for_a_value_that_a_modbus_client_writes(
    tmp_path: Path, condition: str, address: str
) -> None:
    session = _Session(tmp_path, UNUSED)
    line = 1 + UNUSED.splitlines().index("    with rung(Go):")
    source = {"path": str(session.script)}
    breakpoints = [{"line": line, "condition": condition}]
    session.request("setBreakpoints", source=source, breakpoints=breakpoints)
    assert session.ask("run 2").startswith("Ran 2 scan(s)")
    session.adapter._click_provider.write(address, 9)
    assert session.ask("run 3").endswith("(breakpoint)")


@pytest.mark.parametrize(
    "typed", ["Spare", "DS7", "Rq4", "Rq[4]", "DS24", "SlotDS", "DS90", "HoldTimer_Acc"]
)
def test_the_watch_reads_a_label_of_a_tag_that_no_rung_uses(tmp_path: Path, typed: str) -> None:
    session = _Session(tmp_path, UNUSED)
    assert session.ask(f"{typed} == IDLE", "watch") == "True"
    assert session.ask(f"{typed} == HELD", "watch") == "False"
    assert session.ask(f"{typed} == HELDD", "watch").startswith(
        f"HELDD is not a choice of {typed}. Its choices are IDLE, HELD"
    )


def test_a_field_does_not_read_a_tag_with_the_name_of_the_field(tmp_path: Path) -> None:
    source = UNUSED.replace('Int("Spare",', 'Int("Speed",')
    session = _Session(tmp_path, source)
    assert session.ask("Speed", "watch") == "4"
    assert session.ask("Pump.Speed", "watch") == "Unknown tag or memory reference: Pump.Speed"


def test_a_data_breakpoint_on_an_unknown_tag_is_refused(tmp_path: Path) -> None:
    session = _Session(tmp_path, UNUSED)
    answer = session.request("setDataBreakpoints", breakpoints=[{"dataId": "tag:Nope"}])
    assert answer["body"]["breakpoints"] == [{"verified": False, "message": "Unknown tag 'Nope'."}]


LABELS = """\
from pyrung import PLC, Int, Program, copy, rung

State = Int("State", choices={0: "IDLE", 5: "HELD"})

with Program() as logic:
    with rung():
        copy(5, State)

runner = PLC(logic, dt=0.010)
"""


class TestConditionsKnowTheLabels:
    def _break(self, session: _Session, condition: str, **more: Any) -> dict[str, Any]:
        line = 1 + LABELS.splitlines().index("    with rung():")
        return session.request(
            "setBreakpoints",
            source={"path": str(session.script)},
            breakpoints=[{"line": line, "condition": condition, **more}],
        )["body"]["breakpoints"][0]

    def test_a_breakpoint(self, tmp_path: Path) -> None:
        session = _Session(tmp_path, LABELS)
        assert self._break(session, "State == IDLE")["verified"]
        assert session.ask("run 3").startswith("Ran 3 scan(s)")
        assert self._break(session, "State == HELD")["verified"]
        assert session.ask("run 3").startswith("Ran 1 scan(s)")

    def test_a_logpoint(self, tmp_path: Path) -> None:
        session = _Session(tmp_path, LABELS)
        session.ask("step")  # State is IDLE until the first scan has run.

        def lines_logged(condition: str) -> int:
            assert self._break(session, condition, logMessage="here")["verified"]
            assert session.ask("run 3").startswith("Ran 3 scan(s)")
            _drain_messages(session.out)
            session.adapter._drain_internal_events()
            return sum(
                message.get("event") == "output" and message["body"]["output"] == "here\n"
                for message in _drain_messages(session.out)
            )

        assert lines_logged("State == IDLE") == 0
        assert lines_logged("State == HELD") == 3

    def test_a_data_breakpoint(self, tmp_path: Path) -> None:
        session = _Session(tmp_path, LABELS)
        session.ask("monitor State")

        def set_condition(condition: str) -> dict[str, Any]:
            breakpoints = [{"dataId": "tag:State", "condition": condition}]
            answer = session.request("setDataBreakpoints", breakpoints=breakpoints)
            return answer["body"]["breakpoints"][0]

        assert set_condition("Nope != 0") == {
            "verified": False,
            "message": "Unknown tag or memory reference: Nope",
        }
        assert set_condition("State == HELD")["verified"]
        session.request("continue")
        assert _wait_for_stop_reason(session.adapter, session.out, reason="data breakpoint")

    @pytest.mark.parametrize(
        ("condition", "message"),
        [
            ("Nope != 0", "Unknown tag or memory reference: Nope"),
            ("State == HELDD", "HELDD is not a choice of State. Its choices are IDLE, HELD."),
        ],
    )
    def test_a_typing_mistake_is_refused(
        self, tmp_path: Path, condition: str, message: str
    ) -> None:
        session = _Session(tmp_path, LABELS)
        for more in ({}, {"logMessage": "here"}):
            answer = self._break(session, condition, **more)
            assert (answer["verified"], answer["message"]) == (False, message)
        assert session.ask("State == 0", "watch") == "True"
