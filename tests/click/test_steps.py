"""The CLICK program steps of pyrung's export, as laddercodec's ``steps()`` counts them.

Each probe rung has the step count that CLICK Programming Software reported for it
(2026-10-29).
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from laddercodec import STEP_LIMIT, read_bundle, steps

from pyrung.click import ClickBlocks, TagMap, nop, pyrung_to_ladder
from pyrung.click.ladder._exporter import lay_out_program, program_steps
from pyrung.click.validation import CLK_STEP_LIMIT, validate_click_program
from pyrung.core import (
    Counter,
    Or,
    Program,
    Timer,
    branch,
    call,
    comment,
    copy,
    count_down,
    count_up,
    end_early,
    event_drum,
    fill,
    forloop,
    math,
    on_delay,
    out,
    return_early,
    rise,
    rung,
    shift,
    subroutine,
)

b = ClickBlocks()
x, y, c, ds, df = b.x, b.y, b.c, b.ds, b.df

MAIN_BASE = 3  # Main with only END.


def _steps(body: Callable[[], None]) -> int:
    with Program(strict=False) as program:
        body()
    return program_steps(TagMap([]), program).total


def _contact_out():
    with rung(x[1]):
        out(y[1])


def _rail_out():
    with rung():
        out(y[1])


def _four_series():
    with rung(x[1], x[2], x[3], x[4]):
        out(y[1])


def _three_parallel():
    with rung(Or(x[1], x[2], x[3])):
        out(y[1])


def _two_coils():
    with rung(x[1]):
        out(c[1])
        out(c[2])


def _four_coils():
    with rung(x[1]):
        out(c[1])
        out(c[2])
        out(c[3])
        out(c[4])


def _branch_with_contact():
    with rung(x[1]):
        out(c[1])
        with branch(x[2]):
            out(c[2])


def _long_comment():
    comment("Step probe, long comment. " * 16)
    with rung(x[1]):
        out(c[1])


def _compare():
    with rung(df[1] > 1.5):
        out(c[1])


def _copy():
    with rung(x[1]):
        copy(5, ds[1], oneshot=True)


def _two_copies():
    with rung(x[1]):
        copy(5, ds[1])
        copy(6, ds[2])


def _fill():
    with rung(x[1]):
        fill(0, ds.select(1, 10))


def _long_formula():
    # A Math costs more for each digit of an address, so the probe's addresses stay.
    with rung(x[1]):
        math((ds[33] * ds[34] + ds[35]) / ds[36], ds[37])


def _rise_real_formula():
    with rung(rise(x[1])):
        math(df[1] * 1.8 + 32.0, df[5])


def _for_next():
    with rung(x[1]):
        with forloop(3):
            copy(1, ds[1])


@pytest.mark.parametrize(
    ("body", "measured"),
    [
        (_contact_out, 2),
        (_rail_out, 2),
        (_four_series, 5),
        (_three_parallel, 4),
        (_two_coils, 6),
        (_four_coils, 10),
        (_branch_with_contact, 6),
        (_long_comment, 2),
        (_compare, 4),
        (_copy, 5),
        (_two_copies, 12),
        (_fill, 5),
        (_long_formula, 10),
        (_rise_real_formula, 7),
        (_for_next, 10),
    ],
    ids=lambda v: getattr(v, "__name__", str(v)).lstrip("_"),
)
def test_rung_costs_match_click(body: Callable[[], None], measured: int):
    assert _steps(body) == MAIN_BASE + measured


def test_subroutine_costs_its_base_and_rungs():
    @subroutine("Sub")
    def sub():
        with rung(x[1]):
            out(c[1])
        with rung(x[2]):
            return_early()

    def body():
        with rung(x[1]):
            call(sub)

    with Program(strict=False) as program:
        body()
    count = program_steps(TagMap([]), program)
    # Main: END 3 + call rung 2.  Sub: base 4 (with its closing RET) + 2 + 2.
    assert count.programs == {"Main Program": 5, "Sub": 8}
    assert count.unmeasured == ()


def test_a_conditional_end_costs_one_step():
    # A CLICK read 46 steps for a project with two conditional ENDs, which is 1 for each END.
    def body():
        with rung(x[1]):
            end_early()

    with Program(strict=False) as program:
        body()
    count = program_steps(TagMap([]), program)
    assert count.programs == {"Main Program": MAIN_BASE + 2}
    assert count.unmeasured == ()


def _rungs_of_copies(n: int) -> Program:
    with Program(strict=False) as program:
        for i in range(n):
            with rung(x[1]):
                copy(i, ds[1 + i % 4000])
    return program


def test_step_limit_finding():
    small = validate_click_program(_rungs_of_copies(10), TagMap([]))
    assert not any(f.code == CLK_STEP_LIMIT for f in (*small.warnings, *small.hints))

    # 5 steps a rung: 1550 rungs is 7753 (near), 1700 is 8503 (over).
    near = validate_click_program(_rungs_of_copies(1550), TagMap([]))
    assert [f.code for f in near.hints if f.code == CLK_STEP_LIMIT] == [CLK_STEP_LIMIT]

    over = validate_click_program(_rungs_of_copies(1700), TagMap([]))
    (finding,) = [f for f in over.warnings if f.code == CLK_STEP_LIMIT]
    assert f"{STEP_LIMIT}" in finding.message
    assert "8503" in finding.message


def test_export_over_the_step_limit_warns_and_still_writes(tmp_path):
    with pytest.warns(
        UserWarning,
        match=r"\[CLK_STEP_LIMIT\] warning\n  The program needs about 8503 steps, and that exceeds",
    ):
        bundle = pyrung_to_ladder(_rungs_of_copies(1700), TagMap([]))
    bundle.write(tmp_path)
    assert steps(read_bundle(tmp_path)).total == 8503


def test_the_step_limit_warns_even_when_allowed():
    with pytest.warns(UserWarning, match="CLK_STEP_LIMIT"):
        pyrung_to_ladder(_rungs_of_copies(1700), TagMap([]), allow=[CLK_STEP_LIMIT])


Tmr = Timer("Tmr")
Ctr = Counter("Ctr")
Down = Counter("Down")


def _boxes_with_pins() -> Program:
    @subroutine("Sub")
    def sub():
        with rung(x[1]):
            count_down(Down, preset=3).reset(x[2])
        with rung(x[1]):
            nop()

    with Program(strict=False) as program:
        comment("Boxes with pins, a NOP and a call.")
        with rung(Or(x[1], x[2])):
            count_down(Down, preset=9).reset(x[3])
        with rung(x[1]):
            on_delay(Tmr, preset=100).reset(x[4])
        with rung(x[1]):
            count_up(Ctr, preset=5).down(x[5]).reset(x[6])
        with rung(x[1]):
            shift(c.select(1, 8)).clock(x[7]).reset(x[8])
        with rung(x[1]):
            event_drum(
                outputs=[y[1], y[2]],
                events=[x[9], x[10]],
                pattern=[[1, 0], [0, 1]],
                current_step=ds[10],
                completion_flag=c[20],
            ).reset(x[11]).jump(x[12], step=ds[10]).jog(x[13])
        with rung(x[1]):
            out(c[1])
            with branch(x[2]):
                nop()
        with rung(x[1]):
            call(sub)
    return program


def test_validation_counts_the_steps_of_the_written_export(tmp_path):
    # Validation lays the program out without writing CSV rows. Its count must equal the
    # count of the files that the export writes.
    program = _boxes_with_pins()
    tag_map = TagMap(
        {
            Tmr.Done: b.t[1],
            Tmr.Acc: b.td[1],
            Ctr.Done: b.ct[1],
            Ctr.Acc: b.ctd[1],
            Down.Done: b.ct[2],
            Down.Acc: b.ctd[2],
        },
        include_system=False,
    )
    pyrung_to_ladder(program, tag_map, validate=False).write(tmp_path)

    assert program_steps(tag_map, program) == steps(read_bundle(tmp_path))
    assert [name for name, _rungs in lay_out_program(tag_map, program)] == ["Main Program", "Sub"]
