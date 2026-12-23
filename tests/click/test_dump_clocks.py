"""A PLC that starts from a CLICK data dump runs its clocks, scan counter and date.

Most tests compare it with a PLC that starts from the same tags without the system points.
The PC clock is frozen, so two PLCs without a date in their dump read the same one.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pyclickplc
import pytest

from pyrung import PLC, Bool, Int, Program, copy, out, rise, rung, system
from pyrung.click import ClickBlocks, TagMap
from pyrung.core.compiled_plc import CompiledPLC
from pyrung.core.state import SystemState
from pyrung.core.system_points import _DERIVED_TAG_NAMES

PC_CLOCK = datetime(2026, 11, 28, 2, 0, 0)

Beacon = Bool("Beacon")
Rose = Bool("Rose")
First = Bool("First")
Even = Bool("Even")
Count = Int("Count")
Clock = {field: Int(f"Copied_{field}") for field in ("year4", "weekday", "hour", "minute")}
Second = Int("Copied_second")
Kept = Int("Kept")

BLOCKS = ClickBlocks()
MAPPING = TagMap({Beacon: BLOCKS.y[1], Kept: BLOCKS.ds[1]})

with Program(strict=False) as LOGIC:
    with rung(system.sys.clock_1s):
        out(Beacon)
    with rung(rise(system.sys.clock_100ms)):
        out(Rose)
    with rung(system.sys.first_scan):
        out(First)
    with rung(system.sys.scan_clock_toggle):
        out(Even)
    with rung():
        copy(system.sys.scan_counter, Count)
        for field, tag in Clock.items():
            copy(getattr(system.rtc, field), tag)
        copy(system.rtc.second, Second)

# 2026-06-15 is a Monday, and CLICK numbers it 2.  SD23 holds a wrong weekday.
DATE = {"SD19": 2026, "SD20": 26, "SD21": 6, "SD22": 15, "SD23": 7}
TIME = {"SD24": 23, "SD25": 59, "SD26": 58}
DATE_AND_TIME = datetime(2026, 6, 15, 23, 59, 58)
POINTS = {"SC1": False, "SC2": False, "SC3": False, "SC4": True, "SC5": True, "SC6": True}
DUMP = {"DS1": 7, **POINTS, "SC8": True, "SC9": True, "SC11": False, "SD9": 500}


@pytest.fixture(autouse=True)
def pc_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ARG003
            return PC_CLOCK

    monkeypatch.setattr("pyrung.core.runner.datetime", _Frozen)
    monkeypatch.setattr("pyrung.core.compiled_plc.datetime", _Frozen)


def _from(data: dict[str, Any], **kwargs: Any) -> PLC:
    state = SystemState().with_tags(MAPPING.tags_from_plc_data(data))
    return PLC(LOGIC, dt=0.01, initial_state=state, **kwargs)


def _without_points() -> PLC:
    return _from({"DS1": 7})


def _stored_points(state: SystemState) -> set[str]:
    return _DERIVED_TAG_NAMES & set(state.tags)


def _clock_fields(plc: PLC) -> tuple[int, ...]:
    tags = plc.state.tags
    return (*(tags[tag.name] for tag in Clock.values()), tags["Copied_second"])


@pytest.mark.parametrize("clock", [True, False], ids=["on", "off"])
def test_a_beacon_blinks_after_a_dump(clock: bool) -> None:
    plc, plain = _from({**DUMP, "SC7": clock}), _without_points()
    seen = []
    for _ in range(300):
        plc.step()
        assert plc.state == plain.step()
        seen.append(plc.state.tags["Beacon"])
    assert sum(a != b for a, b in zip(seen, seen[1:], strict=False)) == 5


@pytest.mark.parametrize("clock", [True, False], ids=["on", "off"])
@pytest.mark.parametrize("skip_default", [True, False])
def test_a_dump_file_runs_its_clock_and_its_date(
    tmp_path: Path, clock: bool, skip_default: bool
) -> None:
    path = tmp_path / "data.csv"
    # The hour and the second are 0, and skip_default leaves out other zeros.
    pyclickplc.write_plc_data(
        path, {**DUMP, **DATE, "SC7": clock, "SD24": 0, "SD25": 59, "SD26": 0}
    )
    state = MAPPING.load_snapshot(path, skip_default=skip_default)
    assert state.tags.get("sys.clock_1s", False) is clock
    plc = PLC(LOGIC, dt=0.01, initial_state=state)
    plain = _without_points()
    seen = []
    for _ in range(150):
        plc.step()
        plain.step()
        seen.append(plc.state.tags["Beacon"])
        assert seen[-1] == plain.state.tags["Beacon"]
    assert set(seen) == {True, False}
    assert _clock_fields(plc) == (2026, 2, 0, 59, 1)


def test_the_first_scan_reads_each_point_as_without_a_dump() -> None:
    plc = _from({**DUMP, "SC7": True})
    plc.step()
    tags = plc.state.tags
    assert (tags["First"], tags["Count"], tags["Even"]) == (True, 0, True)
    assert plc.mode == "run"
    plc.step()
    assert (plc.state.tags["First"], plc.state.tags["Count"]) == (False, 1)
    assert _stored_points(plc.state) == set()
    assert plc.state.tags["Kept"] == 7


def test_the_date_of_a_dump_runs_on() -> None:
    plc = _from({**DUMP, **DATE, **TIME})
    plc.step()
    assert _clock_fields(plc) == (2026, 2, 23, 59, 58)
    plc.run_for(3)
    # Tuesday, just after midnight.
    assert _clock_fields(plc) == (2026, 3, 0, 0, 1)


@pytest.mark.parametrize("gone", ["SD19", "SD21", "SD22", "SD24", "SD25", "SD26"])
def test_a_date_with_a_missing_field_is_left_out(gone: str) -> None:
    data = {**DUMP, **DATE, **TIME}
    del data[gone]
    plc = _from(data)
    plc.step()
    assert _clock_fields(plc) == (2026, 7, 2, 0, 0)


def test_an_impossible_date_is_left_out() -> None:
    plc = _from({**DUMP, **DATE, **TIME, "SD21": 2, "SD22": 30})
    plc.step()
    assert _clock_fields(plc) == (2026, 7, 2, 0, 0)


def test_set_rtc_replaces_the_date_of_a_dump() -> None:
    plc = _from({**DUMP, **DATE, **TIME})
    plc.set_rtc(datetime(2025, 1, 1, 13, 30, 20))
    assert "rtc.hour(13)" in str(plc.why(Clock["hour"]))
    plc.step()
    assert _clock_fields(plc) == (2025, 4, 13, 30, 20)
    assert plc.replay_to(1).state == plc.state


def test_a_change_before_the_first_scan_shows_at_once() -> None:
    names = [
        point.name
        for point in (system.sys.mode_run, system.sys.mode_switch_run, system.sys.battery_present)
    ]
    plc = PLC(LOGIC, dt=0.01, initial_state=SystemState().with_tags(dict.fromkeys(names, True)))
    plc.stop()
    plc.battery_present = False
    assert [plc.live_value(name) for name in names] == [False, False, False]


@pytest.mark.parametrize("how", ["run_for", "run", "run_until"])
def test_a_compiled_run_equals_stepping(how: str) -> None:
    data = {**DUMP, **DATE, **TIME, "SC7": True}
    stepped, ran = _from(data), _from(data)
    for _ in range(400):
        stepped.step()
    if how == "run_for":
        ran.run_for(4)
    elif how == "run":
        ran.run(400)
    else:
        ran.run_until(Count >= 399)
    assert ran.state == stepped.state
    assert ran.history.at(250) == stepped.history.at(250)
    assert ran.state.tags["Count"] == 399
    assert _clock_fields(ran) == (2026, 3, 0, 0, 1)


def test_history_and_replays_agree_with_the_run() -> None:
    plc = _from({**DUMP, **DATE, **TIME, "SC7": True}, checkpoint_interval=20)
    start = plc.state
    states = [start, *(plc.step() or plc.state for _ in range(60))]
    assert start.tags["sys.clock_1s"] is True
    assert plc.history.at(0) == start
    assert [plc.history.at(n) for n in range(61)] == states
    assert plc._replay_range(0, 60) == states
    assert plc._replay_range_interpreted(0, 60) == states
    for scan in (1, 2, 19, 55):
        assert plc.replay_to(scan).state == states[scan]
        assert plc._replay_to_interpreted(scan).state == states[scan]
    assert plc.seek(0) == start
    assert not any(_stored_points(state) for state in states[1:])


@pytest.mark.parametrize("scan", [0, 1, 30])
def test_a_fork_runs_as_the_original(scan: int) -> None:
    plc = _from({**DUMP, **DATE, **TIME, "SC7": True})
    early = plc.fork()
    for _ in range(60):
        plc.step()
        early.step()
    assert early.state == plc.state
    fork = plc.fork(scan)
    assert fork.state == plc.history.at(scan)
    for _ in range(60 - scan):
        fork.step()
    assert fork.state == plc.state
    assert fork.state.tags["Count"] == 59


def test_why_reads_the_dump_until_the_first_scan() -> None:
    plc = _from({**DUMP, **DATE, **TIME, "SC7": True})
    for _ in range(2):
        assert "sys.clock_1s(True)" in str(plc.why(Beacon))
        assert "sys.scan_counter(500)" in str(plc.why(Count))
        assert "rtc.hour(23)" in str(plc.why(Clock["hour"]))
        assert plc.state.tags["sys.clock_1s"] is True
        assert plc.live_value(system.sys.clock_1s) is True
    plc.step()
    assert plc.live_value(system.sys.clock_1s) is False
    assert "sys.clock_1s(False)" in str(plc.why(Beacon))
    assert "sys.scan_counter(0)" in str(plc.why(Count))


def _still_shows_the_dump(plc: PLC, start: SystemState) -> None:
    assert plc.state == start
    assert plc.history.at(0) == start
    assert start.tags["sys.clock_1s"] is True
    assert "sys.clock_1s(True)" in str(plc.why(Beacon))


@pytest.mark.parametrize("steps", ["scan_steps", "scan_steps_debug"])
@pytest.mark.parametrize("closed", [False, True], ids=["finished", "closed"])
def test_a_paused_first_scan_leaves_the_dump(steps: str, closed: bool) -> None:
    data = {**DUMP, **DATE, **TIME, "SC7": True}
    plc, stepped = _from(data), _from(data)
    start = plc.state
    scan = getattr(plc.debug, steps)()
    step = next(scan)
    ctx = step.ctx if steps == "scan_steps_debug" else step[2]
    assert ctx.get_tag("sys.clock_1s") is False
    _still_shows_the_dump(plc, start)
    if closed:
        scan.close()
        _still_shows_the_dump(plc, start)
        plc.step()
    else:
        for _ in scan:
            _still_shows_the_dump(plc, start)
    assert plc.state == stepped.step()


def test_a_first_scan_that_raises_leaves_the_dump() -> None:
    with Program(strict=False) as logic:
        with rung(system.sys.clock_1s):
            out(Beacon)
        with rung(Kept > 3):
            out(Rose)
    # A text in an Int makes the comparison raise.
    tags = {**MAPPING.tags_from_plc_data({**DUMP, "SC7": True}), "Kept": "text"}
    plc = PLC(logic, dt=0.01, initial_state=SystemState().with_tags(tags))
    start = plc.state
    for _ in range(2):
        with pytest.raises(TypeError):
            plc.step()
        _still_shows_the_dump(plc, start)
    plc.patch({Kept: 7})
    plc.step()
    assert (plc.state.tags["Beacon"], plc.state.tags["Rose"]) == (False, True)
    assert _stored_points(plc.state) == set()


def test_the_records_hold_no_change_of_a_dumped_clock() -> None:
    seen: list[Any] = []
    plc, plain = _from({**DUMP, "SC7": True}), _without_points()
    plc.monitor(system.sys.clock_1s, lambda *values: seen.append(values))
    for _ in range(60):
        plc.step()
        plain.step()
    assert seen == []
    assert str(plc.cause(Beacon)) == str(plain.cause(Beacon))
    assert str(plc.cause(system.sys.clock_1s)) == str(plain.cause(system.sys.clock_1s))


@pytest.mark.parametrize("scans", [0, 5])
@pytest.mark.parametrize("restart", ["reboot", "stop"])
def test_a_restart_keeps_the_date_and_no_dumped_point(scans: int, restart: str) -> None:
    data = {**DUMP, **DATE, **TIME, "SC7": True}
    plc, plain = _from(data), _without_points()
    plain.set_rtc(DATE_AND_TIME)
    for runner in (plc, plain):
        runner.run(scans)
        getattr(runner, restart)()
        for _ in range(60):
            runner.step()
    assert plc.state == plain.state
    assert _clock_fields(plc)[:4] == (2026, 2, 23, 59)


def test_a_compiled_plc_starts_from_a_dump_too() -> None:
    data = MAPPING.tags_from_plc_data({**DUMP, **DATE, **TIME, "SC7": True})
    compiled = CompiledPLC(LOGIC, SystemState().with_tags(data), dt=0.01)
    plc = _from({**DUMP, **DATE, **TIME, "SC7": True})
    for _ in range(60):
        plc.step()
        compiled.step()
        assert compiled.current_state.tags == plc.state.tags
