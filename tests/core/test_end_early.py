"""end_early() ends the main program's scan, as a CLICK's conditional END does.

The expected values come from a CLICK reading of a conditional END. On it, a skipped rung
kept its state, the first scan stopped at the END, and no SC flag changed.
"""

from __future__ import annotations

import pytest

from pyrung.core import (
    PLC,
    Bool,
    CompiledPLC,
    Counter,
    Int,
    Program,
    Timer,
    branch,
    call,
    count_down,
    count_up,
    end_early,
    forloop,
    math,
    on_delay,
    out,
    return_early,
    rung,
    subroutine,
    system,
)

Stop = Bool("Stop")
Before = Int("Before")
After = Int("After")
Lamp = Bool("Lamp")
Coil = Bool("Coil")
En = Bool("En")
Pulse = Bool("Pulse")
Clear = Bool("Clear")
Tmr = Timer.clone("Tmr")
Cnt = Counter.clone("Cnt")

RUNNERS = [PLC, CompiledPLC]


@pytest.fixture(params=RUNNERS, ids=["PLC", "CompiledPLC"])
def runner(request):
    return request.param


def _gated(*body_rungs) -> Program:
    """Return a program that counts each scan before and after an end_early() on Stop."""
    with Program(strict=False) as logic:
        with rung():
            math(Before + 1, Before)
        with rung(Stop):
            end_early()
        with rung():
            math(After + 1, After)
        for fill in body_rungs:
            fill()
    return logic


def _step(plc, **patch) -> dict:
    if patch:
        plc.patch(patch)
    plc.step()
    return plc.current_state.tags


def test_a_true_end_stops_the_scan_and_a_false_one_does_not(runner):
    plc = runner(_gated(), dt=0.01)
    assert (_step(plc)["Before"], _step(plc)["After"]) == (1, 2)
    tags = _step(plc, Stop=True)
    assert (tags["Before"], tags["After"]) == (3, 2)
    tags = _step(plc)
    assert (tags["Before"], tags["After"]) == (4, 2)
    tags = _step(plc, Stop=False)
    assert (tags["Before"], tags["After"]) == (5, 3)


def test_the_first_scan_stops_at_the_end(runner):
    first = system.sys.first_scan
    with Program(strict=False) as logic:
        with rung(first):
            math(Before + 1, Before)
        with rung(Stop):
            end_early()
        with rung(first):
            math(After + 1, After)
    plc = runner(logic, dt=0.01)
    tags = _step(plc, Stop=True)
    assert (tags["Before"], tags["After"]) == (1, 0)
    tags = _step(plc, Stop=False)
    assert (tags["Before"], tags["After"]) == (1, 0)


@pytest.mark.parametrize("held", [True, False], ids=["on", "off"])
def test_a_skipped_out_keeps_its_last_value(runner, held):
    def body():
        with rung(Lamp):
            out(Coil)

    plc = runner(_gated(body), dt=0.01)
    assert _step(plc, Lamp=held)["Coil"] is held
    assert _step(plc, Stop=True, Lamp=not held)["Coil"] is held
    assert _step(plc)["Coil"] is held
    assert _step(plc, Stop=False)["Coil"] is (not held)


@pytest.mark.parametrize("retentive", [False, True], ids=["TMR", "TMRA"])
def test_a_skipped_timer_keeps_its_acc_and_times_on_from_it(runner, retentive):
    def body():
        with rung(En):
            if retentive:
                on_delay(Tmr, preset=100).reset(Clear)
            else:
                on_delay(Tmr, preset=100)

    plc = runner(_gated(body), dt=0.01)
    for _ in range(3):
        tags = _step(plc, En=True)
    assert tags[Tmr.Acc.name] == 30
    for _ in range(20):
        tags = _step(plc, Stop=True)
    assert (tags[Tmr.Acc.name], tags[Tmr.Done.name]) == (30, False)
    tags = _step(plc, Stop=False)
    assert tags[Tmr.Acc.name] == 40


def test_a_skipped_timer_keeps_its_done_bit(runner):
    def body():
        with rung(En):
            on_delay(Tmr, preset=20)

    plc = runner(_gated(body), dt=0.01)
    for _ in range(3):
        tags = _step(plc, En=True)
    assert tags[Tmr.Done.name] is True
    tags = _step(plc, Stop=True, En=False)
    assert tags[Tmr.Done.name] is True
    tags = _step(plc)
    assert (tags[Tmr.Acc.name], tags[Tmr.Done.name]) == (30, True)
    tags = _step(plc, Stop=False)
    assert (tags[Tmr.Acc.name], tags[Tmr.Done.name]) == (0, False)


@pytest.mark.parametrize("down", [False, True], ids=["CTU", "CTD"])
@pytest.mark.parametrize(
    ("during", "at_end", "counted"),
    [
        ([True, False, True, False], False, 0),
        ([True, False, True], True, 1),
        ([], True, 1),
    ],
    ids=["pulses", "pulses-then-on", "off-then-on"],
)
def test_a_skipped_counter_counts_only_against_its_last_run(runner, down, during, at_end, counted):
    def body():
        with rung(Pulse):
            if down:
                count_down(Cnt, preset=-100).reset(Clear)
            else:
                count_up(Cnt, preset=100).reset(Clear)

    plc = runner(_gated(body), dt=0.01)
    _step(plc, Pulse=False)
    _step(plc, Stop=True)
    for level in during:
        assert _step(plc, Pulse=level)[Cnt.Acc.name] == 0
    tags = _step(plc, Stop=False, Pulse=at_end)
    assert tags[Cnt.Acc.name] == (-counted if down else counted)


def test_a_counter_whose_input_stays_on_through_the_skip_does_not_count(runner):
    def body():
        with rung(Pulse):
            count_up(Cnt, preset=100).reset(Clear)

    plc = runner(_gated(body), dt=0.01)
    assert _step(plc, Pulse=True)[Cnt.Acc.name] == 1
    _step(plc, Stop=True)
    _step(plc, Pulse=False)
    tags = _step(plc, Stop=False, Pulse=True)
    assert tags[Cnt.Acc.name] == 1


def test_an_end_sets_no_system_flag(runner):
    """Compare each system tag with a run of the same program that has no rung after the end."""

    def body():
        with rung():
            math(After / 0, After)

    def system_tags(tags) -> dict:
        return {k: v for k, v in tags.items() if k.startswith(("sys.", "fault.", "rtc."))}

    with Program(strict=False) as alone:
        with rung():
            math(Before + 1, Before)
        with rung(Stop):
            end_early()
    ended = runner(_gated(body), dt=0.01)
    plain = runner(alone, dt=0.01)
    for plc in (ended, plain):
        plc.patch({"Stop": True})
        for _ in range(3):
            plc.step()
    assert system_tags(ended.current_state.tags) == system_tags(plain.current_state.tags)
    assert ended.current_state.tags["fault.division_error"] is False


def test_an_end_in_a_branch_ends_the_scan(runner):
    with Program(strict=False) as logic:
        with rung():
            math(Before + 1, Before)
            with branch(Stop):
                end_early()
        with rung():
            math(After + 1, After)
    plc = runner(logic, dt=0.01)
    tags = _step(plc, Stop=True)
    assert (tags["Before"], tags["After"]) == (1, 0)
    tags = _step(plc, Stop=False)
    assert (tags["Before"], tags["After"]) == (2, 1)


def test_an_end_in_a_forloop_ends_the_scan(runner):
    with Program(strict=False) as logic:
        with rung():
            with forloop(3):
                math(Before + 1, Before)
                with rung(Stop):
                    end_early()
        with rung():
            math(After + 1, After)
    plc = runner(logic, dt=0.01)
    tags = _step(plc, Stop=True)
    assert (tags["Before"], tags["After"]) == (1, 0)
    tags = _step(plc, Stop=False)
    assert (tags["Before"], tags["After"]) == (4, 1)


def test_an_end_skips_a_call_below_it(runner):
    with Program(strict=False) as logic:
        with subroutine("work"):
            with rung():
                math(After + 1, After)
        with rung(Stop):
            end_early()
        with rung():
            call("work")
            math(Before + 1, Before)
    plc = runner(logic, dt=0.01)
    tags = _step(plc, Stop=True)
    assert (tags["Before"], tags["After"]) == (0, 0)
    tags = _step(plc, Stop=False)
    assert (tags["Before"], tags["After"]) == (1, 1)


def test_a_return_early_in_a_called_subroutine_does_not_end_the_scan(runner):
    with Program(strict=False) as logic:
        with subroutine("work"):
            with rung():
                return_early()
        with rung():
            call("work")
        with rung():
            math(After + 1, After)
    plc = runner(logic, dt=0.01)
    assert _step(plc)["After"] == 1


def test_end_early_is_refused_in_a_subroutine():
    with pytest.raises(RuntimeError, match=r"only in the main program.*Use return_early\(\)"):
        with Program(strict=False):
            with subroutine("work"):
                with rung(Stop):
                    end_early()


def test_end_early_needs_a_rung():
    with pytest.raises(RuntimeError, match=r"end_early\(\) must be called inside a rung"):
        end_early()


def test_scan_steps_stop_at_the_end():
    plc = PLC(_gated(), dt=0.01)
    plc.patch({"Stop": True})
    assert [index for index, _rung, _ctx in plc.debug.scan_steps()] == [0, 1]
    assert (plc.current_state.tags["Before"], plc.current_state.tags["After"]) == (1, 0)


def test_scan_steps_debug_stop_at_the_end():
    plc = PLC(_gated(), dt=0.01)
    plc.patch({"Stop": True})
    steps = [step for step in plc.debug.scan_steps_debug() if step.kind == "rung"]
    assert [step.rung_index for step in steps] == [0, 1]
    assert (plc.current_state.tags["Before"], plc.current_state.tags["After"]) == (1, 0)


def test_the_graph_reads_the_end_guard_for_each_rung_below_it():
    from pyrung.core.analysis.pdg import build_program_graph

    graph = build_program_graph(_gated())
    guards = {node.rung_index: node.guard_reads for node in graph.rung_nodes}
    assert guards == {0: frozenset(), 1: frozenset(), 2: frozenset({"Stop"})}


def test_an_out_below_an_end_is_reported_stuck():
    from pyrung.core.validation.stuck_bits import validate_stuck_bits

    def body():
        with rung(Lamp):
            out(Coil)

    findings = validate_stuck_bits(_gated(body)).findings
    assert [(f.code, f.target_name) for f in findings] == [("COIL_STUCK_HIGH", "Coil")]


@pytest.mark.parametrize("form", ["body_rung", "bare"])
def test_an_out_below_an_end_in_a_loop_is_reported_stuck(form):
    from pyrung.core.validation.stuck_bits import validate_stuck_bits

    with Program(strict=False) as logic:
        if form == "body_rung":
            with rung():
                with forloop(1):
                    with rung(Stop):
                        end_early()
        else:
            with rung(Stop):
                with forloop(1):
                    end_early()
        with rung(Lamp):
            out(Coil)
    findings = validate_stuck_bits(logic).findings
    assert [(f.code, f.target_name) for f in findings] == [("COIL_STUCK_HIGH", "Coil")]


def test_a_subroutine_called_below_an_end_in_a_loop_is_not_entered_every_scan():
    from pyrung.core.validation.stuck_bits import validate_stuck_bits

    with Program(strict=False) as logic:
        with subroutine("work"):
            with rung(Lamp):
                out(Coil)
        with rung():
            with forloop(1):
                with rung(Stop):
                    end_early()
        with rung():
            call("work")
    findings = validate_stuck_bits(logic).findings
    assert [(f.code, f.target_name) for f in findings] == [("COIL_STUCK_HIGH", "Coil")]
