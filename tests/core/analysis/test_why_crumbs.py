"""The crumbs of why(): for each value that a rung read, the scan to ask cause() about next.

The first tests name each crumb of a small program.  The last one checks every crumb of generated
programs against the journal of each scan and against cause().  Set ``PYRUNG_CRUMB_SEEDS=300`` to
check that many programs of each kind.
"""

from __future__ import annotations

import os
from collections import Counter as Counts
from collections.abc import Iterator
from typing import Any

import pytest

from pyrung import (
    PLC,
    Bool,
    Harness,
    Int,
    Or,
    Physical,
    Program,
    Timer,
    call,
    copy,
    latch,
    on_delay,
    out,
    reset,
    rung,
    subroutine,
    system,
)
from pyrung.core.analysis.causal import LiveRung, LiveRungs
from pyrung.core.state import SystemState
from pyrung.dap.console import _cause_question

from .test_cause_agrees_with_the_scans import AFTER_THE_SCAN, Case, Check, same

GO, STOP = Bool("Go", external=True), Bool("Stop", external=True)
MOTOR, LAMP, PULSE, X = Bool("Motor"), Bool("Lamp"), Bool("Pulse"), Int("X")

Crumb = dict[str, Any]


def _same(scan: int | None) -> Crumb:
    return {"scan": scan, "kind": "same"}


def _changed(scan: int | None) -> Crumb:
    return {"scan": scan, "kind": "changed"}


def _crumbs(plc: PLC, *tags: Any, scan: int | None = None) -> list[dict[str, Crumb]]:
    return [each["crumbs"] for each in plc.why(*tags, scan=scan).to_dict()["rungs"]]


def _run(program: Program, *scans: dict[str, Any]) -> PLC:
    plc = PLC(program, dt=0.01)
    for each in scans:
        plc.patch(each)
        plc.step()
    return plc


def _lamp_program() -> Program:
    with Program(strict=False) as program:
        with rung(GO):
            out(LAMP)
    return program


def _seal_in() -> Program:
    with Program(strict=False) as program:
        with rung(Or(GO, MOTOR), ~STOP):
            out(MOTOR)
        with rung(MOTOR):
            out(LAMP)
    return program


def test_a_crumb_names_the_scan_that_set_the_value() -> None:
    plc = _run(_lamp_program(), {}, {"Go": True}, {})
    assert _crumbs(plc, LAMP) == [{"Go": _same(2)}]
    assert str(plc.cause(GO, scan=2)).startswith("Go False->True at scan 2")
    # An earlier scan has the crumbs of its time.
    assert _crumbs(plc, LAMP, scan=2) == [{"Go": _changed(2)}]
    assert _crumbs(plc, LAMP, scan=1) == [{"Go": _same(0)}]


def test_the_data_has_the_crumb_of_each_asked_tag() -> None:
    """No rung writes Go, so no rung of the answer has its crumb."""
    plc = _run(_lamp_program(), {}, {"Go": True}, {})
    answer = plc.why(GO, LAMP).to_dict()
    assert [each["crumb"] for each in answer["effects"]] == [_same(2), _same(2)]
    assert answer["effect"]["crumb"] == _same(2)
    change = plc.cause(GO, scan=2)
    assert change is not None
    assert change.to_dict()["effect"]["crumb"] == _changed(2)


def test_an_asked_tag_that_no_rung_reads_keeps_its_crumb() -> None:
    """The first copy of each scan stores 9.  The history holds only the 50 at its end."""
    speed = Int("Speed")
    with Program(strict=False) as program:
        with rung(GO):
            copy(9, speed)
            copy(50, speed)
    plc = _run(program, {}, {"Go": True}, {}, {}, {"Go": False}, {})
    crumbs = [plc.why(speed, scan=scan).to_dict()["effect"]["crumb"] for scan in range(1, 7)]
    assert crumbs == [_same(0), _changed(2), *[_same(2)] * 4]
    assert _trail(plc.why(speed)) == "Speed (since scan 2), Go (since scan 5)"
    assert str(plc.cause(speed)).startswith("Speed 0->50 at scan 2")


def test_a_crumb_belongs_to_the_value_that_the_rung_read() -> None:
    """Motor turns on in scan 2, after its own contact and before the contact of the lamp."""
    plc = _run(_seal_in(), {}, {"Go": True})
    lamp, motor = _crumbs(plc, LAMP)
    assert lamp == {"Motor": _changed(2)}
    assert motor == {"Go": _changed(2), "Motor": _same(0), "Stop": _same(0)}


def test_a_value_that_does_not_outlast_its_scan_has_no_scan() -> None:
    with Program(strict=False) as program:
        with rung(GO):
            out(PULSE)
        with rung(PULSE):
            latch(LAMP)
        with rung():
            reset(PULSE)
    plc = _run(program, {}, {"Go": True})
    assert _crumbs(plc, LAMP)[0] == {"Pulse": _changed(None)}
    assert plc.cause(PULSE, scan=2) is None


def test_a_clock_has_no_scan() -> None:
    with Program(strict=False) as program:
        with rung(system.sys.clock_1s, GO):
            out(LAMP)
    plc = _run(program, {"Go": True}, {})
    assert _crumbs(plc, LAMP) == [{"sys.clock_1s": _same(None), "Go": _same(1)}]


def test_a_rung_that_reads_a_tag_twice_has_two_crumbs() -> None:
    shown = Int("Shown")
    with Program(strict=False) as program:
        with rung(X == 0, GO):
            copy(3, X)
            copy(X, shown)
    plc = _run(program, {}, {"Go": True})
    (entry,) = plc.why(shown).to_dict()["rungs"]
    assert entry["crumbs"]["X"] == _same(0)
    assert entry["reads"] == [{"tag": "X", "value": 3, "known": True, "crumb": _changed(2)}]


def test_an_instruction_does_not_read_at_the_moment_of_the_contacts() -> None:
    """Both read 1, but the rung stored 7 in between."""
    shown = Int("Shown")
    with Program(strict=False) as program:
        with rung(X == 1):
            copy(7, X)
            copy(1, X)
            copy(X, shown)
    plc = _run(program, {"X": 1}, {})
    (entry,) = plc.why(shown).to_dict()["rungs"]
    assert entry["contacts"][0]["values"] == [entry["reads"][0]["value"]] == [1]
    assert entry["reads"][0]["crumb"] == _changed(None)
    assert entry["crumbs"]["X"]["kind"] == "same"


def test_a_rung_that_the_scan_did_not_run_has_the_crumbs_of_the_present_values() -> None:
    with Program(strict=False) as program:
        with subroutine("Fill"):
            with rung(X == 5):
                out(LAMP)
        with rung(STOP):
            call("Fill")
        with rung(GO):
            copy(5, X)
    plc = _run(program, {}, {"Go": True})
    fill = next(each for each in plc.why(LAMP).to_dict()["rungs"] if not each["ran"])
    assert (fill["contacts"][0]["values"], fill["crumbs"]) == ([5], {"X": _changed(2)})
    plc.step()
    assert {"X": _same(2)} in _crumbs(plc, LAMP)


def test_the_count_of_a_timer_has_the_crumb_of_the_count_that_shows() -> None:
    wait = Timer("Wait")
    with Program(strict=False) as program:
        with rung(GO):
            on_delay(wait, 20, "ms")
    plc = _run(program, {}, {"Go": True}, {}, {}, {})
    assert _crumbs(plc, wait.Done, scan=3)[0]["Wait_Acc"] == _changed(3)
    plc.patch({"Go": False})
    plc.step()
    plc.step()
    (entry,) = plc.why(wait.Done).to_dict()["rungs"]
    assert entry["reads"][-1]["value"] == 0
    assert entry["crumbs"]["Wait_Acc"] == _same(6)


def test_a_stopped_plc_a_fork_and_a_list_of_rungs_have_crumbs() -> None:
    program = _lamp_program()
    plc = _run(program, {}, {"Go": True}, {})
    fork = plc.fork()
    assert _crumbs(fork, LAMP) == [{"Go": _same(2)}]
    fork.step()
    assert _crumbs(fork, LAMP) == [{"Go": _same(2)}]
    assert _crumbs(plc.fork(2), LAMP) == [{"Go": _changed(2)}]
    plc.stop()
    assert _crumbs(plc, LAMP) == [{"Go": _same(2)}]
    # This one cannot repeat a scan, so the answer shows the values after it.
    rungs = PLC(list(program.rungs), dt=0.01)
    rungs.step()
    rungs.patch({"Go": True})
    rungs.step()
    assert not rungs.why(LAMP).ran
    assert _crumbs(rungs, LAMP) == [{"Go": _changed(2)}]
    assert rungs.cause(GO, scan=2) is not None


def test_a_crumb_older_than_the_history_is_0() -> None:
    plc = PLC(_lamp_program(), dt=0.01, history=3, checkpoint_interval=2)
    plc.step()
    plc.patch({"Go": True})
    plc.step()
    assert _crumbs(plc, LAMP) == [{"Go": _changed(2)}]
    plc.run(10)
    assert plc.history.oldest_scan_id > 2
    assert _crumbs(plc, LAMP) == [{"Go": _same(0)}]


def test_a_tag_dump_and_a_new_plc_have_values_from_before_the_history() -> None:
    program = _seal_in()
    dump = PLC(program, initial_state=SystemState().with_tags({"Motor": True, "Lamp": True}))
    assert _crumbs(dump, LAMP)[0] == {"Motor": _same(0)}
    # One scan from this dump turns the motor off.  The PLC has not run that scan.
    unsettled = PLC(program, initial_state=SystemState().with_tags({"Motor": True, "Stop": True}))
    assert _crumbs(unsettled, LAMP)[0] == {"Motor": _changed(None)}
    for crumbs in _crumbs(PLC(program), LAMP):
        assert set(map(str, crumbs.values())) == {str(_same(0))}


def test_a_tag_dump_shows_the_count_of_a_timer_as_the_dump_has_it() -> None:
    wait = Timer("Wait")
    with Program(strict=False) as program:
        with rung(GO):
            on_delay(wait, 1000)
    # One scan from this dump moves the count on.
    tags = {"Go": True, "Wait_Acc": 30, "Wait_Done": False}
    dump = PLC(program, dt=0.01, initial_state=SystemState().with_tags(tags))
    (entry,) = dump.why(wait.Done).to_dict()["rungs"]
    assert (entry["reads"][-1]["value"], entry["crumbs"]["Wait_Acc"]) == (30, _same(0))


def test_a_scan_without_a_record_leaves_the_crumb_open_until_cause_reads_it() -> None:
    """A long run_for() leaves scans without a record.  cause() steps them again."""
    plc = _run(_lamp_program(), {}, {"Go": True})
    plc.run_for(20.0)
    assert plc._unrecorded_scans
    assert _crumbs(plc, LAMP) == [{"Go": _same(None)}]
    plc.patch({"Go": False})
    plc.step()
    plc.step()
    # No such scan lies between this change and the last scan.
    last = plc.current_state.scan_id
    assert _crumbs(plc, LAMP) == [{"Go": _same(last - 1)}]
    assert plc.cause(LAMP, scan=2) is not None
    plc.cause(LAMP)
    assert _crumbs(plc, LAMP, scan=last - 2) == [{"Go": _same(2)}]


def test_a_feedback_of_the_physical_harness_has_a_crumb() -> None:
    valve = Bool("Valve")
    opened = Bool(
        "Opened", external=True, physical=Physical("Opened", on_delay="20ms"), link="Valve"
    )
    with Program(strict=False) as program:
        with rung(GO):
            out(valve)
        with rung(opened):
            out(LAMP)
    plc = PLC(program, dt=0.01)
    Harness(plc).install()
    plc.patch({"Go": True})
    while not plc.current_state.tags.get("Lamp"):
        plc.step()
    scan = plc.current_state.scan_id
    assert _crumbs(plc, LAMP)[0] == {"Opened": _changed(scan)}
    plc.step()
    assert _crumbs(plc, LAMP)[0] == {"Opened": _same(scan)}
    assert plc.cause(opened, scan=scan) is not None


# -- The text ------------------------------------------------------------------------------


def _trail(answer: LiveRungs) -> str:
    """Return the last line of the text, if it names scans."""
    head, _, scans = str(answer).splitlines()[-1].partition("to trace back: ")
    return scans if not head.strip() else ""


def test_the_last_line_names_the_scans_to_ask_cause_about() -> None:
    plc = _run(_seal_in(), {}, {"Go": True}, {"Go": False}, {})
    # Go does not hold the motor on, so the line leaves out that it turned off in scan 3.
    assert str(plc.why(LAMP)).splitlines() == [
        "Lamp = True  [why]",
        "  (* = passes no power)",
        "  on  r2: out(Lamp) -- Motor(True)    [writes Lamp]",
        "  on  r1: out(Motor) -- Or(*Go(False), Motor(True)), ~Stop(False)    [for Motor in r2]",
        "  to trace back: Lamp (since scan 2), Motor (since scan 2)",
    ]
    assert _trail(plc.why(LAMP, scan=1)) == ""
    # A rung that is off names what keeps it off.
    plc.patch({"Stop": True})
    plc.step()
    plc.patch({"Stop": False})
    plc.step()
    assert _trail(plc.why(LAMP)) == ("Lamp (since scan 5), Motor (since scan 5), Go (since scan 3)")


def test_the_line_names_an_input_that_no_rung_writes() -> None:
    plc = _run(_lamp_program(), {}, {"Go": True}, {})
    assert str(plc.why(GO)).splitlines() == [
        "Go = True  [why]",
        "  no rung writes it",
        "  to trace back: Go (since scan 2)",
    ]


def test_the_line_leaves_out_the_count_of_a_timer_that_runs() -> None:
    wait = Timer("Wait")
    with Program(strict=False) as program:
        with rung(GO):
            on_delay(wait, 1000)
    plc = _run(program, {}, {"Go": True}, {}, {})
    assert "Wait.Acc(30)" in str(plc.why(wait.Done))
    assert _trail(plc.why(wait.Done)) == "Go (since scan 2)"


def test_the_line_starts_with_the_asked_tags() -> None:
    """Each input changed after the fault did, so none of them can have set it."""
    trip, fault, inputs = Bool("Trip"), Bool("Fault"), [Bool(f"In{at}") for at in range(1, 10)]
    with Program(strict=False) as program:
        with rung(trip):
            latch(fault)
        with rung(*inputs):
            reset(fault)
    pulses = [{each.name: on} for each in inputs for on in (True, False)]
    plc = _run(program, {}, {"Trip": True}, {"Trip": False}, *pulses)
    names = _trail(plc.why(fault)).split(", ")
    assert names[:3] == ["Fault (since scan 2)", "In9 (since scan 21)", "In8 (since scan 19)"]
    assert (len(names), names[-1]) == (9, "and 3 more")
    # They keep the order of the question, and none of them is only counted.
    names = _trail(plc.why(trip, fault, *inputs)).split(", ")
    assert names[:3] == ["Trip (since scan 3)", "Fault (since scan 2)", "In1 (since scan 5)"]
    assert (len(names), names[-1]) == (11, "In9 (since scan 21)")


def test_a_latch_comes_before_the_button_that_was_released() -> None:
    with Program(strict=False) as program:
        with rung(GO):
            latch(MOTOR)
        with rung(MOTOR):
            out(LAMP)
    plc = _run(program, {}, {"Go": True}, {"Go": False}, {})
    line = "Lamp (since scan 2), Go (since scan 3), Motor (since scan 2)"
    assert _trail(plc.why(LAMP)) == line


def test_the_line_names_an_asked_tag_whose_scan_is_unknown() -> None:
    """The timer stops the motor in a scan without a record."""
    wait = Timer("Wait")
    with Program(strict=False) as program:
        with rung(GO):
            on_delay(wait, 12000)
        with rung(~wait.Done, ~STOP, GO):
            out(MOTOR)
    plc = _run(program, {}, {"Go": True})
    plc.run_for(30)
    plc.patch({"Stop": True})
    plc.step()
    answer, last = plc.why(MOTOR), plc.current_state.scan_id
    assert answer.to_dict()["effect"]["crumb"] == _same(None)
    assert _trail(answer) == f"Motor (cause(Motor)), Stop (since scan {last})"
    answer.question = _cause_question
    assert _trail(answer) == f"Motor (cause Motor), Stop (cause Stop@{last})"
    change = plc.cause(MOTOR)
    assert change is not None
    assert (change.asked[0].value, change.scan_id < last - 1000) == (False, True)
    assert _trail(plc.why(MOTOR)).startswith(f"Motor (since scan {change.scan_id}), Stop")


def test_the_line_leaves_out_a_clock() -> None:
    """cause() has no answer for a clock."""
    plc = _run(_lamp_program(), {}, {"Go": True})
    assert _trail(plc.why(system.sys.clock_1s, LAMP)) == "Lamp (since scan 2), Go (since scan 2)"
    assert plc.cause(system.sys.clock_1s) is None


def test_the_line_names_at_most_eight_tags_and_the_last_changes_first() -> None:
    faults = [Bool(f"Fault{at}", external=True) for at in range(1, 11)]
    with Program(strict=False) as program:
        with rung(*faults):
            out(LAMP)
    plc = _run(program, {}, *({fault.name: True} for fault in faults), {"Fault4": False})
    assert _trail(plc.why(LAMP)) == "Lamp (since scan 12), Fault4 (since scan 12)"
    plc.patch({"Fault4": True})
    plc.step()
    assert _trail(plc.why(LAMP)) == (
        "Lamp (since scan 13), Fault4 (since scan 13), Fault10 (since scan 11),"
        " Fault9 (since scan 10), Fault8 (since scan 9), Fault7 (since scan 8),"
        " Fault6 (since scan 7), Fault5 (since scan 6), and 3 more"
    )


def test_a_tag_dump_has_no_scan_to_name() -> None:
    tags = {"Motor": True, "Lamp": True}
    dump = PLC(_seal_in(), initial_state=SystemState().with_tags(tags))
    assert _trail(dump.why(LAMP)) == ""


# -- Every crumb of generated programs -----------------------------------------------------


class _Crumbs(Check):
    """The checks of the crumbs in one why() answer about all tags of a program."""

    def __init__(self, case: Case, number: int) -> None:
        self.case, self.tag, self.number = case, "all", number
        self.why: LiveRungs = case.plc.why(*case.asked(), scan=number)
        self.faults, self.counts = [], Counts()

    def check(self) -> None:
        for rung_, entry in zip(self.why.rungs, self.why.to_dict()["rungs"], strict=True):
            for kind, name, value, crumb in _each(rung_, entry):
                self._one(rung_, kind, name, value, crumb)
        for asked in self.why.to_dict()["effects"]:
            self._asked(asked["tag"], asked["to"], asked["crumb"])

    def _asked(self, name: str, value: Any, crumb: Crumb) -> None:
        """Check the crumb of an asked tag, which shows its value after the scan.

        It is the last scan that ended with another value than it began with.  Every scan of
        these programs has a record, so None is wrong.
        """
        scan, end = crumb["scan"], 10**9
        scans = [self.case.scan(number) for number in range(1, self.number + 1)]
        if name in scans[-1].exit and not same(scans[-1].exit[name], value):
            self.fault("another value of an asked tag", f"{name}={value!r}")
        changes = [s.number for s in scans if not same(s.value(name, 0), s.value(name, end))]
        since = max(changes, default=0)
        kind = "changed" if since == self.number else "same"
        self.counts[f"asked {crumb['kind']}, {'a scan' if scan else scan}"] += 1
        if crumb != {"scan": since, "kind": kind}:
            self.fault("wrong crumb of an asked tag", f"{name}={value!r}: {crumb}, not {since}")
        if scan and f"->{value!r} at scan {scan}  [cause]" not in self.case.cause_of(name, scan):
            self.fault("no answer", f"{name} at scan {scan}")

    def _one(self, rung_: LiveRung, kind: str, name: str, value: Any, crumb: Crumb) -> None:
        scan, where = crumb["scan"], f"{rung_.label} {name}={value!r} {crumb}"
        now = self.case.scan(self.number)
        shown = "None" if scan is None else "0" if scan == 0 else "a scan"
        self.counts[f"{crumb['kind']}, {shown}"] += 1
        since, steady = self._since(name, value)
        # Each history of the tag from the start of the scan to a moment at which the rung can
        # have read it.
        read = [now.held(name, 0, at) for at in self._moments(rung_, kind, name)]
        came_in = [values for values in read if all(same(each, value) for each in values)]
        if scan is None:
            known = name in now.entry and not name.startswith("_forloop")
            if known and steady and came_in == read and self._is_an_input(name):
                self.fault("no scan, but it has one", where)
            return
        if crumb["kind"] != ("changed" if scan == self.number else "same"):
            self.fault("kind", where)
        if scan == self.number:
            if same(now.entry.get(name, 0), value) or not same(now.exit[name], value):
                self.fault("not changed in this scan", where)
            if not any(same(values[-1], value) or kind == "read" for values in read):
                self.fault("another value", where)
        elif since != scan or not steady or not came_in:
            self.fault("wrong scan", f"{where}, but it is {since}, {steady}, {read}")
        if scan and f"->{value!r} at scan {scan}  [cause]" not in self.case.cause_of(name, scan):
            self.fault("no answer", where)

    def _is_an_input(self, name: str) -> bool:
        return name in self.case.log[0][0]

    def _moments(self, rung_: LiveRung, kind: str, name: str) -> list[int]:
        """Return the moments at which a rung can have read a tag."""
        scan, last = self.case.scan(self.number), 10**9
        if not rung_.ran or name.startswith(AFTER_THE_SCAN):
            return [last]
        found = []
        callers = {each[0] for solves in scan.solves.values() for each in solves}
        for caller in callers:
            for runs in self._runs(scan, _Shown(rung_, caller)):
                if runs is not None:
                    # A contact reads as its rung or its branch starts.
                    found += [scan.spans[id(run)][0] for run in runs[0]]
                    first, end = scan.spans[id(runs[1])]
                    found += range(first, end + 1) if kind == "read" else ()
        return found


class _Shown:
    """A rung of an answer, in the call that one rung made."""

    def __init__(self, rung_: LiveRung, caller: str) -> None:
        self._rung, self.place = rung_, f"called by {caller}" if caller else ""

    def __getattr__(self, name: str) -> Any:
        return getattr(self._rung, name)


class _Case(Case):
    """A generated program that keeps the first line of each cause() answer."""

    def run(self) -> None:
        super().run()
        self._causes: dict[tuple[str, int], str] = {}

    def cause_of(self, name: str, scan: int) -> str:
        if (name, scan) not in self._causes:
            self._causes[name, scan] = str(self.plc.cause(name, scan=scan)).split("\n")[0]
        return self._causes[name, scan]


def _each(rung_: LiveRung, entry: dict[str, Any]) -> Iterator[tuple[str, str, Any, Crumb]]:
    """Yield where a rung read each value, the tag, the value and its crumb in the data."""
    own = entry["contacts"]
    pins = [each for pin in entry["pins"].values() for each in pin["contacts"]]
    assert len(own) + len(pins) == len(rung_.contacts())
    for kind, contacts in ("contact", own), ("read", pins):
        for contact in contacts:
            for name, value in zip(contact["tags"], contact["values"], strict=True):
                crumb = contact.get("crumbs", {}).get(name, entry["crumbs"][name])
                yield kind, name, value, crumb
    for read in entry["reads"]:
        yield "read", read["tag"], read["value"], read.get("crumb", entry["crumbs"][read["tag"]])


def check_crumbs(seed: int, loops: bool) -> tuple[list[Any], Counts[str]]:
    """Return what is wrong with the crumbs of a program, and the number of crumbs of each kind."""
    case, faults, counts = _Case(seed, loops), [], Counts[str]()
    for number in range(1, case.plc.current_state.scan_id + 1):
        each = _Crumbs(case, number)
        each.check()
        faults += each.faults
        counts += each.counts
    return faults, counts


SEEDS = int(os.environ.get("PYRUNG_CRUMB_SEEDS", "0"))
CASES = [("plain", seed) for seed in range(SEEDS or 10)]
CASES += [("loops", seed) for seed in range(SEEDS or 4)]


@pytest.mark.parametrize("kind, seed", CASES)
def test_each_crumb_agrees_with_the_scans(kind: str, seed: int) -> None:
    faults, counts = check_crumbs(seed, kind == "loops")
    assert not faults
    assert counts["same, a scan"] and counts["changed, a scan"]
    if not SEEDS:  # In some of the other programs, no asked tag changes in a later scan.
        assert counts["asked same, a scan"] and counts["asked changed, a scan"]
