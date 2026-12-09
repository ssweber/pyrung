"""Tests for Timer instructions (TON, TOF, RTON).

Timers manipulate both a done bit and an accumulator.
Only RTON (`on_delay(...).reset(...)`) is terminal in-flow.

Timer Types:
- TON (on_delay without reset): Counts while enabled, resets when disabled
- RTON (on_delay with reset): Counts while enabled, holds when disabled, manual reset
- TOF (off_delay): Done=True while enabled, counts after disable, auto-resets

Hardware-verified behaviors (Click PLC):
- Accumulator updates IMMEDIATELY when instruction executes (mid-scan visible)
- Linear accumulation: acc += dt each scan while enabled
- First scan includes current scan's dt (not 0 on first enable)
"""

import pytest

from pyrung.core import (
    UDT,
    Bool,
    Dint,
    Field,
    Int,
    Program,
    Real,
    Timer,
    copy,
    latch,
    off_delay,
    on_delay,
    out,
    rung,
)

Timer2 = Timer.clone("Timer2")


def test_timer_clone_accepts_done_and_acc_nickname_overrides():
    timer = Timer.clone(
        "OvenTimer",
        nicknames={"Done": "HeatingComplete", "Acc": "HeatingElapsedMs"},
    )

    assert timer.Done.name == "HeatingComplete"
    assert timer.Acc.name == "HeatingElapsedMs"
    assert timer.EN.name == "OvenTimer_EN"
    assert timer.TT.name == "OvenTimer_TT"


def test_timer_clone_nickname_overrides_flow_through_runtime_and_analysis(runner_factory):
    from pyrung.core.analysis.pilot.advance import build_advance_index

    enable = Bool("CustomTimerEnable")
    timer = Timer.clone(
        "CustomTimer",
        nicknames={"Done": "HeatingComplete", "Acc": "HeatingElapsedMs"},
    )

    with Program() as logic:
        with rung(enable):
            on_delay(timer, preset=10)

    advance = build_advance_index(logic)
    assert advance.resolve("HeatingComplete").profile.accumulator is timer.Acc
    assert advance.resolve("HeatingElapsedMs").profile.done is timer.Done

    runner = runner_factory(logic, dt=0.010)
    runner.patch({enable: True})
    runner.step()

    assert runner.current_state.tags["HeatingComplete"] is True
    assert runner.current_state.tags["HeatingElapsedMs"] == 10


def test_timer_clone_nickname_overrides_require_singleton():
    with pytest.raises(ValueError, match="require count=1"):
        Timer.clone("Timers", count=2, nicknames={"Done": "TimerDone"})


@pytest.mark.parametrize(
    ("nicknames", "message"),
    [
        ({"Other": "Name"}, "nickname only on Done and Acc, not on Other"),
        ({"Done": ""}, "Timer/Counter nickname for Done must be a non-empty string"),
    ],
)
def test_timer_clone_rejects_invalid_nickname_overrides(nicknames, message):
    with pytest.raises(ValueError, match=message):
        Timer.clone("InvalidTimer", nicknames=nicknames)


class TestOnDelayTON:
    """Test On-Delay Timer (TON) - on_delay without .reset()."""

    def test_ton_accumulates_time_while_enabled(self, runner_factory):
        """TON accumulates elapsed time each scan while rung is true."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=100)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False})
        runner.step()

        # Enable timer and run 5 scans (50ms)
        runner.patch({"Enable": True})
        for i in range(5):
            runner.step()
            # Each scan adds 10ms = 10 units (assuming Tms)
            expected = (i + 1) * 10
            assert runner.current_state.tags["Timer_Acc"] == expected, (
                f"After {i + 1} scans, acc should be {expected}"
            )

    def test_ton_done_bit_when_preset_reached(self, runner_factory):
        """TON done bit turns ON when accumulator >= preset."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=50)  # 50ms preset

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False})
        runner.step()

        runner.patch({"Enable": True})

        # Run 4 scans (40ms) - not done yet
        for _ in range(4):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 40
        assert runner.current_state.tags["Timer_Done"] is False

        # Run 1 more scan (50ms) - should be done
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 50
        assert runner.current_state.tags["Timer_Done"] is True

        # Continue - done stays true, acc keeps counting
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 60
        assert runner.current_state.tags["Timer_Done"] is True

    def test_ton_resets_immediately_when_disabled(self, runner_factory):
        """TON resets acc and done to 0/False immediately when rung goes false."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=100)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False})
        runner.step()

        # Enable and accumulate some time
        runner.patch({"Enable": True})
        for _ in range(3):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 30

        # Disable - should reset immediately
        runner.patch({"Enable": False})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 0
        assert runner.current_state.tags["Timer_Done"] is False

    def test_ton_restarts_fresh_when_re_enabled(self, runner_factory):
        """TON starts from 0 when re-enabled after being disabled."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=100)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False})
        runner.step()

        # Enable, accumulate, disable
        runner.patch({"Enable": True})
        for _ in range(3):
            runner.step()
        runner.patch({"Enable": False})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 0

        # Re-enable - should start fresh
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 10  # First scan's dt

    def test_ton_counts_on_from_a_td_written_mid_count(self, runner_factory):
        """Read on a CLICK: a TON of 1000 ms whose TD is written 500 about 300 ms in counts on
        from 500 at one a ms.  The ms it counted before the write are gone."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=1000)

        runner = runner_factory(logic, dt=0.001)
        runner.patch({"Enable": True})
        for _ in range(307):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 307

        runner.patch({"Timer_Acc": 500})
        for count in range(501, 1000):
            runner.step()
            assert runner.current_state.tags["Timer_Acc"] == count
        assert runner.current_state.tags["Timer_Done"] is False
        runner.step()
        tags = runner.current_state.tags
        assert (tags["Timer_Acc"], tags["Timer_Done"]) == (1000, True)


class TestOnDelayRTON:
    """Test Retentive On-Delay Timer (RTON) - on_delay with .reset()."""

    def test_rton_accumulates_time_while_enabled(self, runner_factory):
        """RTON accumulates elapsed time each scan while rung is true."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=100).reset(ResetBtn)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False, "ResetBtn": False})
        runner.step()

        runner.patch({"Enable": True})
        for i in range(5):
            runner.step()
            expected = (i + 1) * 10
            assert runner.current_state.tags["Timer_Acc"] == expected

    def test_rton_holds_value_when_disabled(self, runner_factory):
        """RTON retains accumulated time when rung goes false."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=100).reset(ResetBtn)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False, "ResetBtn": False})
        runner.step()

        # Enable and accumulate
        runner.patch({"Enable": True})
        for _ in range(3):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 30

        # Disable - acc should HOLD (not reset)
        runner.patch({"Enable": False})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 30  # Still 30!

        # Multiple scans while disabled - still holds
        for _ in range(3):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 30

    def test_rton_continues_from_held_value_when_re_enabled(self, runner_factory):
        """RTON continues accumulating from held value when re-enabled."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=100).reset(ResetBtn)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False, "ResetBtn": False})
        runner.step()

        # Enable, accumulate 30ms, disable
        runner.patch({"Enable": True})
        for _ in range(3):
            runner.step()
        runner.patch({"Enable": False})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 30

        # Re-enable - should continue from 30
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 40  # 30 + 10

        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 50  # 40 + 10

    def test_rton_only_resets_via_reset_condition(self, runner_factory):
        """RTON only resets when reset condition is true."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=50).reset(ResetBtn)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False, "ResetBtn": False})
        runner.step()

        # Accumulate past preset (done = True)
        runner.patch({"Enable": True})
        for _ in range(6):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 60
        assert runner.current_state.tags["Timer_Done"] is True

        # Disable - should hold
        runner.patch({"Enable": False})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 60
        assert runner.current_state.tags["Timer_Done"] is True  # Done also holds

        # Activate reset - should clear
        runner.patch({"ResetBtn": True})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 0
        assert runner.current_state.tags["Timer_Done"] is False

    def test_rton_reset_reads_at_box_entry(self, runner_factory):
        """reset() reads at box entry, so it sees a write on the wire above on the same scan."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")

        with Program() as logic:
            with rung(Enable):
                latch(ResetBtn)
            with rung(Enable).continued():
                on_delay(Timer[1], preset=100).reset(ResetBtn)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": True, "ResetBtn": False})

        runner.step()
        assert runner.current_state.tags["ResetBtn"] is True
        assert runner.current_state.tags["Timer_Acc"] == 0
        assert runner.current_state.tags["Timer_Done"] is False

    def test_rton_retentive_accumulator_survives_stop_to_run_transition(self, runner_factory):
        """RTON accumulator preserves value across STOP->RUN when retentive."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")
        kept = Timer.clone("Timer", retentive={"Acc": True})

        with Program() as logic:
            with rung(Enable):
                on_delay(kept, preset=100).reset(ResetBtn)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False, "ResetBtn": False})
        runner.step()

        runner.patch({"Enable": True})
        for _ in range(3):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 30

        runner.patch({"Enable": False})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 30

        runner.stop()
        runner.step()  # auto STOP->RUN transition + first scan

        assert runner.current_state.tags["Timer_Acc"] == 30

    def test_rton_non_retentive_accumulator_uses_default_after_batteryless_reboot(
        self, runner_factory
    ):
        """Batteryless reboot resets non-retentive RTON acc to tag default."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")

        class NRTimerType(UDT):
            Done: Bool  # noqa: F821
            Acc: Int = Field(retentive=False, default=10)  # noqa: F821

        NRTimer = NRTimerType(count=1)

        with Program() as logic:
            with rung(Enable):
                on_delay(NRTimer[1], preset=100).reset(ResetBtn)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False, "ResetBtn": False})
        runner.step()

        runner.patch({"Enable": True})
        for _ in range(3):
            runner.step()
        assert runner.current_state.tags["NRTimer_Acc"] == 40

        runner.battery_present = False
        runner.reboot()

        # After SRAM loss, tag value is rebuilt from its default.
        assert runner.current_state.tags["NRTimer_Acc"] == 10

        # First enabled scan continues counting from default seed.
        runner.patch({"Enable": True, "ResetBtn": False})
        runner.step()
        assert runner.current_state.tags["NRTimer_Acc"] == 20


class TestOffDelayTOF:
    """Test Off-Delay Timer (TOF) - off_delay without .reset()."""

    def test_tof_never_enabled_done_is_false(self, runner_factory):
        """TOF done bit stays False when the enable condition was never True."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                off_delay(Timer[1], preset=50)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False})
        runner.step()

        assert runner.current_state.tags["Timer_Done"] is False
        assert runner.current_state.tags["Timer_Acc"] == 0

        for _ in range(5):
            runner.step()
        assert runner.current_state.tags["Timer_Done"] is False
        assert runner.current_state.tags["Timer_Acc"] == 0

    def test_tof_done_true_while_enabled(self, runner_factory):
        """TOF done bit is True while rung is true, acc stays at 0."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                off_delay(Timer[1], preset=50)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False})
        runner.step()

        # Enable timer
        runner.patch({"Enable": True})
        runner.step()

        # Done should be True, acc should be 0
        assert runner.current_state.tags["Timer_Done"] is True
        assert runner.current_state.tags["Timer_Acc"] == 0

        # Multiple scans while enabled - done stays True, acc stays 0
        for _ in range(5):
            runner.step()
        assert runner.current_state.tags["Timer_Done"] is True
        assert runner.current_state.tags["Timer_Acc"] == 0

    def test_tof_counts_after_disable_done_stays_true(self, runner_factory):
        """TOF counts up after disable, done stays True until preset."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                off_delay(Timer[1], preset=50)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False})
        runner.step()

        # Enable then disable
        runner.patch({"Enable": True})
        runner.step()
        runner.patch({"Enable": False})

        # Count up while disabled - done stays True
        for i in range(4):
            runner.step()
            expected = (i + 1) * 10
            assert runner.current_state.tags["Timer_Acc"] == expected
            assert runner.current_state.tags["Timer_Done"] is True  # Still True

    def test_tof_done_false_when_preset_reached(self, runner_factory):
        """TOF done goes False when acc >= preset after disable."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                off_delay(Timer[1], preset=50)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False})
        runner.step()

        # Enable then disable
        runner.patch({"Enable": True})
        runner.step()
        runner.patch({"Enable": False})

        # Count to just before preset (40ms)
        for _ in range(4):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 40
        assert runner.current_state.tags["Timer_Done"] is True

        # One more scan to reach preset (50ms)
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 50
        assert runner.current_state.tags["Timer_Done"] is False  # Done goes False

    def test_tof_auto_resets_when_re_enabled(self, runner_factory):
        """TOF auto-resets (done=True, acc=0) when re-enabled."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                off_delay(Timer[1], preset=50)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False})
        runner.step()

        # Enable, disable, count partway
        runner.patch({"Enable": True})
        runner.step()
        runner.patch({"Enable": False})
        for _ in range(3):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 30
        assert runner.current_state.tags["Timer_Done"] is True

        # Re-enable - should reset
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 0
        assert runner.current_state.tags["Timer_Done"] is True


class TestOffDelayPresetReachedUnderOneUnit:
    """A TOF that was enabled once keeps timing at Done False, Acc 0.

    With preset 0, the first off scan sets Done to False. If that scan is shorter than one
    unit, Acc is still 0. That is the resting pair of a TOF that was never enabled. The timer
    keeps timing from there (memory key ``_tof_armed:<Acc>``). A timed-out TOF whose Acc is
    written to 0 also keeps timing, as on a CLICK (``tof_rewrite/done_after_td_zeroed``).
    A TOF that was never enabled still rests.
    """

    @staticmethod
    def _tof(preset=0, unit="Tms"):
        Enable = Bool("Enable")
        with Program() as logic:
            with rung(Enable):
                off_delay(Timer[1], preset=preset, unit=unit)
        return logic

    @staticmethod
    def _enable_then_drop(runner, off_scans):
        runner.patch({"Enable": True})
        runner.step()
        runner.patch({"Enable": False})
        for _ in range(off_scans):
            runner.step()

    def test_preset_zero_times_on_half_ms_scans(self, runner_factory):
        runner = runner_factory(self._tof(), dt=0.0005)
        self._enable_then_drop(runner, 1)
        tags = runner.current_state.tags
        assert (tags["Timer_Done"], tags["Timer_Acc"]) == (False, 0)
        assert runner.current_state.memory["_tof_armed:Timer_Acc"] is True
        for _ in range(9):
            runner.step()
        tags = runner.current_state.tags
        assert (tags["Timer_Done"], tags["Timer_Acc"]) == (False, 5)

    def test_preset_zero_in_seconds_times_on_ten_ms_scans(self, runner_factory):
        runner = runner_factory(self._tof(unit="Ts"), dt=0.010)
        self._enable_then_drop(runner, 250)
        tags = runner.current_state.tags
        assert (tags["Timer_Done"], tags["Timer_Acc"]) == (False, 2)

    def test_never_enabled_preset_zero_rests(self, runner_factory):
        runner = runner_factory(self._tof(), dt=0.0005)
        runner.patch({"Enable": False})
        runner.run(cycles=20)
        tags = runner.current_state.tags
        assert (tags["Timer_Done"], tags["Timer_Acc"]) == (False, 0)
        assert "_tof_armed:Timer_Acc" not in runner.current_state.memory

    def test_zeroing_a_preset_zero_tof_keeps_timing(self, runner_factory):
        """At preset 0, Done stays off after the zero write, and Acc counts from 0."""
        runner = runner_factory(self._tof(), dt=0.0005)
        self._enable_then_drop(runner, 8)
        assert runner.current_state.tags["Timer_Acc"] == 4
        runner.patch({"Timer_Acc": 0})
        runner.step()
        tags = runner.current_state.tags
        assert (tags["Timer_Done"], tags["Timer_Acc"]) == (False, 0)
        runner.run(cycles=9)
        tags = runner.current_state.tags
        assert (tags["Timer_Done"], tags["Timer_Acc"]) == (False, 5)

    def test_zeroing_a_timed_out_tof_turns_done_back_on(self, runner_factory):
        """Done is judged from Acc on every off scan once the TOF was enabled."""
        runner = runner_factory(self._tof(preset=3), dt=0.0005)
        self._enable_then_drop(runner, 8)
        assert runner.current_state.tags["Timer_Done"] is False
        runner.patch({"Timer_Acc": 0})
        runner.step()
        tags = runner.current_state.tags
        assert (tags["Timer_Done"], tags["Timer_Acc"]) == (True, 0)
        runner.run(cycles=9)
        tags = runner.current_state.tags
        assert (tags["Timer_Done"], tags["Timer_Acc"]) == (False, 5)

    def test_re_enable_keeps_the_marker(self, runner_factory):
        runner = runner_factory(self._tof(), dt=0.0005)
        self._enable_then_drop(runner, 1)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.memory["_tof_armed:Timer_Acc"] is True
        assert runner.current_state.tags["Timer_Done"] is True

    def test_stop_to_run_rests(self, runner_factory):
        runner = runner_factory(self._tof(), dt=0.0005)
        self._enable_then_drop(runner, 1)
        runner.stop()
        runner.start()
        runner.run(cycles=10)
        tags = runner.current_state.tags
        assert (tags["Timer_Done"], tags["Timer_Acc"]) == (False, 0)

    def test_fork_and_replay_keep_timing(self):
        from pyrung.core import PLC

        plc = PLC(self._tof(), dt=0.0005)
        self._enable_then_drop(plc, 1)
        stalled = plc.current_state.scan_id
        plc.run(cycles=9)
        child = plc.fork(stalled)
        child.run(cycles=9)
        assert child.current_state.tags["Timer_Acc"] == plc.current_state.tags["Timer_Acc"] == 5
        replay = plc.replay_to(plc.current_state.scan_id)
        assert replay.current_state.tags["Timer_Acc"] == 5
        assert dict(replay.current_state.memory) == dict(plc.current_state.memory)


class TestTimerIntegration:
    """Integration tests for timer instructions."""

    def test_timer_mid_scan_visible_to_later_rungs(self, runner_factory):
        """Timer accumulator updates mid-scan and is visible to later rungs.

        Hardware-verified: With 2ms fixed scan, CapturedAcc values were 2,4,6,8,10
        showing the timer updated BEFORE the capture rung executed.
        """

        Enable = Bool("Enable")
        CapturedAcc = Int("CapturedAcc")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=1000)

            with rung(Enable):
                copy(Timer[1].Acc, CapturedAcc)

        runner = runner_factory(logic, dt=0.002)
        runner.patch({"Enable": False})
        runner.step()

        runner.patch({"Enable": True})
        runner.step()

        # CapturedAcc should have the UPDATED value (2ms), not the old value (0)
        assert runner.current_state.tags["CapturedAcc"] == 2, (
            "Timer should update mid-scan, visible to later rungs"
        )

        runner.step()
        assert runner.current_state.tags["CapturedAcc"] == 4

        runner.step()
        assert runner.current_state.tags["CapturedAcc"] == 6

    def test_timer_with_multiple_time_units(self, runner_factory):
        """Timer works with different time unit scaling.

        Note: This test assumes Tms (milliseconds) as default.
        Other units (Ts, Tm, Th, Td) scale accordingly.
        """
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                # Using default Tms - accumulator in milliseconds
                on_delay(Timer[1], preset=100)

        runner = runner_factory(logic, dt=0.025)
        runner.patch({"Enable": False})
        runner.step()

        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 25

        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 50

        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 75

        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 100
        assert runner.current_state.tags["Timer_Done"] is True  # Done at preset

    def test_ton_and_tof_in_same_program(self, runner_factory):
        """TON and TOF can coexist in the same program."""

        Motor = Bool("Motor")
        MotorOutput = Bool("MotorOutput")

        with Program() as logic:
            # Start delay: Motor must be on for 50ms before output
            with rung(Motor):
                on_delay(Timer[1], preset=50)

            # Stop delay: Output stays on 50ms after motor stops
            with rung(Motor):
                off_delay(Timer2, preset=50)

            # Output logic: TON done AND TOF done
            with rung(Timer[1].Done, Timer2.Done):
                out(MotorOutput)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"StartBtn": False, "Motor": False})
        runner.step()

        # Start motor
        runner.patch({"Motor": True})

        # Wait for start delay (5 scans = 50ms)
        for _ in range(5):
            runner.step()

        assert runner.current_state.tags["Timer_Done"] is True  # TON done
        assert runner.current_state.tags["Timer2_Done"] is True  # TOF done (enabled)
        assert runner.current_state.tags["MotorOutput"] is True

        # Stop motor - TOF starts counting, output should stay on
        runner.patch({"Motor": False})
        runner.step()

        # TON resets immediately
        assert runner.current_state.tags["Timer_Done"] is False
        # TOF still true (off-delay)
        assert runner.current_state.tags["Timer2_Done"] is True
        # Output goes off because TON is false
        assert runner.current_state.tags["MotorOutput"] is False

    def test_pump_delay_scenario(self, runner_factory):
        """Real-world scenario: Pump runs 5 minutes after motor starts."""
        MotorRunning = Bool("MotorRunning")
        PumpOutput = Bool("PumpOutput")

        with Program() as logic:
            with rung(MotorRunning):
                # 5000ms = 5 seconds (scaled down from 5 minutes for test)
                on_delay(Timer[1], preset=5000)

            with rung(Timer[1].Done):
                out(PumpOutput)

        runner = runner_factory(logic, dt=1.0)
        runner.patch({"MotorRunning": False})
        runner.step()

        runner.patch({"MotorRunning": True})

        # After 4 seconds - not ready yet
        for _ in range(4):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 4000
        assert runner.current_state.tags["PumpOutput"] is False

        # After 5 seconds - ready
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 5000
        assert runner.current_state.tags["Timer_Done"] is True
        assert runner.current_state.tags["PumpOutput"] is True

        # Motor stops - timer and output reset
        runner.patch({"MotorRunning": False})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 0
        assert runner.current_state.tags["PumpOutput"] is False


class TestDynamicpresets:
    """Tests for dynamic presets (Tag references instead of literals)."""

    def test_ton_with_dynamic_preset(self, runner_factory):
        """TON supports Tag preset that can change at runtime."""
        Enable = Bool("Enable")
        preset = Int("preset")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=preset)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False, "preset": 50})
        runner.step()

        # Enable timer
        runner.patch({"Enable": True})

        # Run 4 scans (40ms) - not done yet with preset=50
        for _ in range(4):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 40
        assert runner.current_state.tags["Timer_Done"] is False

        # Run 1 more scan (50ms) - done
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 50
        assert runner.current_state.tags["Timer_Done"] is True

        # Change preset to 100 - done should go back to False
        runner.patch({"preset": 100})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 60
        assert runner.current_state.tags["Timer_Done"] is False  # Now not done

        # Continue until new preset
        for _ in range(4):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 100
        assert runner.current_state.tags["Timer_Done"] is True  # Done again

    def test_tof_preset_increase_after_timeout_re_enables_done(self, runner_factory):
        """TOF: If preset increases past acc after timeout, done goes True.

        This matches CLICK behavior per the manual warning:
        "After the Off-Delay Counter has been finished, if the preset value
        is then changed to a value which is GREATER than the Current time value,
        then the output of the timer will come on again until the new, higher
        preset value is reached."
        """
        Enable = Bool("Enable")
        preset = Int("preset")

        with Program() as logic:
            with rung(Enable):
                off_delay(Timer[1], preset=preset)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False, "preset": 50})
        runner.step()

        # Enable then disable
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Done"] is True
        runner.patch({"Enable": False})

        # Count to preset (50ms = 5 scans)
        for _ in range(5):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 50
        assert runner.current_state.tags["Timer_Done"] is False  # Timed out

        # Increase preset to 100 - done should go back to True
        runner.patch({"preset": 100})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 60  # Resumed counting
        assert runner.current_state.tags["Timer_Done"] is True  # Re-enabled!

        # Continue counting to new preset
        for _ in range(4):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 100
        assert runner.current_state.tags["Timer_Done"] is False  # Timed out again

    def test_rton_with_dynamic_preset(self, runner_factory):
        """RTON supports Tag preset."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")
        preset = Int("preset")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=preset).reset(ResetBtn)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False, "ResetBtn": False, "preset": 50})
        runner.step()

        # Accumulate, disable, hold
        runner.patch({"Enable": True})
        for _ in range(5):
            runner.step()
        assert runner.current_state.tags["Timer_Done"] is True  # Done at 50

        # Change preset to 100 while still enabled
        runner.patch({"preset": 100})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 60
        assert runner.current_state.tags["Timer_Done"] is False  # Not done anymore

        # Continue to new preset
        for _ in range(4):
            runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 100
        assert runner.current_state.tags["Timer_Done"] is True  # Done again


class TestTimerAccumulatorOverflow:
    """Tests for timer accumulator behavior approaching max int value.

    Hardware-verified: Timer accumulators continue counting past preset
    until they hit the maximum value for a 16-bit signed integer (32767),
    then clamp at that value.

    Click PLC TD registers are Single Word Integer: -32,768 to 32,767
    """

    INT16_MAX = 32767

    def test_ton_accumulates_past_preset(self, runner_factory):
        """TON accumulator continues past preset towards max int."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=100)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False})
        runner.step()

        runner.patch({"Enable": True})

        # Run past preset
        for _ in range(15):
            runner.step()

        assert runner.current_state.tags["Timer_Acc"] == 150
        assert runner.current_state.tags["Timer_Done"] is True

        # Continue - accumulator keeps going past preset
        for _ in range(10):
            runner.step()

        assert runner.current_state.tags["Timer_Acc"] == 250
        assert runner.current_state.tags["Timer_Done"] is True

    def test_ton_accumulator_clamps_at_max_int(self, runner_factory):
        """TON accumulator clamps at max int value (32767).

        Uses large dt to reach max int quickly.
        """
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=100)

        runner = runner_factory(logic, dt=10.0)  # 10000ms per scan — reach max int quickly
        runner.patch({"Enable": False})
        runner.step()

        runner.patch({"Enable": True})

        # First scan adds 10000
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 10000

        # Second scan adds another 10000
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 20000

        # Third scan adds 10000 more
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 30000

        # Fourth scan would go past 32767 - clamps at max
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 32767

        # Further scans stay clamped at max
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 32767

    def test_rton_accumulator_continues_past_preset(self, runner_factory):
        """RTON accumulator continues past preset when enabled."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=50).reset(ResetBtn)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False, "ResetBtn": False})
        runner.step()

        runner.patch({"Enable": True})

        # Run well past preset
        for _ in range(20):
            runner.step()

        assert runner.current_state.tags["Timer_Acc"] == 200
        assert runner.current_state.tags["Timer_Done"] is True

    def test_rton_accumulator_clamps_at_max_int(self, runner_factory):
        """RTON clamps at max int when re-enabled and continuing."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=100).reset(ResetBtn)

        runner = runner_factory(logic, dt=10.0)
        runner.patch({"Enable": False, "ResetBtn": False})
        runner.step()

        # Enable, accumulate, disable (holds)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 10000

        runner.patch({"Enable": False})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 10000  # Held

        # Re-enable - continues from held value
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 20000

        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 30000

        # Next scan would exceed 32767 - clamps at max
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 32767

    def test_tof_accumulator_continues_past_preset(self, runner_factory):
        """TOF accumulator continues counting past preset while disabled."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                off_delay(Timer[1], preset=50)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": False})
        runner.step()

        # Enable then disable
        runner.patch({"Enable": True})
        runner.step()
        runner.patch({"Enable": False})

        # Run past preset
        for _ in range(10):
            runner.step()

        assert runner.current_state.tags["Timer_Acc"] == 100
        assert runner.current_state.tags["Timer_Done"] is False

    def test_tof_accumulator_clamps_at_max_int(self, runner_factory):
        """TOF accumulator clamps at max int value (32767) while disabled."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                off_delay(Timer[1], preset=50)

        runner = runner_factory(logic, dt=10.0)
        runner.patch({"Enable": False})
        runner.step()

        # Enable then disable
        runner.patch({"Enable": True})
        runner.step()
        runner.patch({"Enable": False})

        # Accumulate large values
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 10000
        assert runner.current_state.tags["Timer_Done"] is False  # Past preset

        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 20000

        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 30000

        # Next scan would exceed 32767 - clamps at max
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 32767

        # Further scans stay clamped
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 32767


class TestTimerConditionTypeGuards:
    """Timer helper conditions remain BOOL-only for direct Tag inputs."""

    def test_on_delay_reset_rejects_int_tag(self):
        Enable = Bool("Enable")
        ResetValue = Int("ResetValue")

        with Program():
            with rung(Enable):
                with pytest.raises(TypeError, match="so it cannot be a condition by itself"):
                    on_delay(Timer[1], preset=100).reset(ResetValue)


class TestTimerStructuralContract:
    """Timer instructions accept any UDT with Done: Bool and Acc: Int|Dint."""

    def test_custom_udt_with_int_acc_works(self, runner_factory):
        Enable = Bool("Enable")

        class MyTimerType(UDT):
            Done: Bool  # noqa: F821
            Acc: Int  # noqa: F821

        MyTimer = MyTimerType()

        with Program() as logic:
            with rung(Enable):
                on_delay(MyTimer[1], preset=100)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["MyTimer_Acc"] == 10

    def test_custom_udt_with_dint_acc_works(self, runner_factory):
        Enable = Bool("Enable")

        class BigTimerType(UDT):
            Done: Bool  # noqa: F821
            Acc: Dint  # noqa: F821

        BigTimer = BigTimerType()

        with Program() as logic:
            with rung(Enable):
                on_delay(BigTimer[1], preset=100)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["BigTimer_Acc"] == 10

    def test_rejects_non_bool_done(self):
        Enable = Bool("Enable")

        class BadDoneType(UDT):
            Done: Int  # noqa: F821
            Acc: Int  # noqa: F821

        BadDone = BadDoneType()

        with Program():
            with rung(Enable):
                with pytest.raises(TypeError, match="'Done' to be a Bool"):
                    on_delay(BadDone[1], preset=100)

    def test_rejects_non_int_acc(self):
        Enable = Bool("Enable")

        class BadAccType(UDT):
            Done: Bool  # noqa: F821
            Acc: Real  # noqa: F821

        BadAcc = BadAccType()

        with Program():
            with rung(Enable):
                with pytest.raises(TypeError, match="'Acc' to be an Int or Dint"):
                    on_delay(BadAcc[1], preset=100)


class TestPositionalAndUnitAliases:
    """Test positional preset/unit args and human-friendly unit strings."""

    def test_on_delay_positional_preset(self, runner_factory):
        """on_delay(timer, 100) works as positional preset."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], 100)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 10

    def test_on_delay_positional_preset_and_unit(self, runner_factory):
        """on_delay(timer, 5, 's') works — 5 seconds in Ts unit."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], 5, "s")

        runner = runner_factory(logic, dt=1.0)
        runner.patch({"Enable": True})

        for _ in range(5):
            runner.step()

        assert runner.current_state.tags["Timer_Done"] is True
        assert runner.current_state.tags["Timer_Acc"] == 5

    def test_off_delay_positional_preset_and_unit(self, runner_factory):
        """off_delay(timer, 10, 'ms') works positionally."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                off_delay(Timer[1], 10, "ms")

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Done"] is True

    def test_on_delay_unit_alias_minutes(self, runner_factory):
        """on_delay with unit='min' normalizes to Tm."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=2, unit="min")

        runner = runner_factory(logic, dt=60.0)
        runner.patch({"Enable": True})

        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 1
        runner.step()
        assert runner.current_state.tags["Timer_Done"] is True

    def test_on_delay_unit_alias_hours(self, runner_factory):
        """on_delay with unit='h' normalizes to Th."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=1, unit="h")

        runner = runner_factory(logic, dt=3600.0)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Done"] is True

    def test_on_delay_unit_canonical_still_works(self, runner_factory):
        """Canonical unit strings like 'Tms' and 'Ts' still work."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], 100, "Tms")

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 10

    def test_on_delay_keyword_preset_still_works(self, runner_factory):
        """Keyword preset= still works after making it positional."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=100)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_Acc"] == 10

    def test_on_delay_positional_with_reset(self, runner_factory):
        """on_delay(timer, 100, 'ms').reset(tag) works."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], 100, "ms").reset(ResetBtn)

        runner = runner_factory(logic, dt=0.050)
        runner.patch({"Enable": True, "ResetBtn": False})
        runner.run(cycles=3)
        assert runner.current_state.tags["Timer_Acc"] == 150
        assert runner.current_state.tags["Timer_Done"] is True

    def test_unknown_unit_raises(self):
        """Unknown unit string raises ValueError."""
        Enable = Bool("Enable")

        with Program():
            with rung(Enable):
                with pytest.raises(ValueError, match="unknown time unit"):
                    on_delay(Timer[1], 100, "furlongs")

    def test_ambiguous_t_raises(self):
        """Bare 'T' raises ValueError for ambiguity."""
        Enable = Bool("Enable")

        with Program():
            with rung(Enable):
                with pytest.raises(ValueError, match="ambiguous"):
                    on_delay(Timer[1], 100, "T")


class TestTimerStatusBits:
    """Test EN (Enable) and TT (Timer Timing) status bits."""

    def test_ton_status_bits_through_cycle(self, runner_factory):
        """TON: EN/TT track enable and timing state through full cycle."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=30)

        runner = runner_factory(logic, dt=0.010)

        # Disabled: EN=False, TT=False
        runner.patch({"Enable": False})
        runner.step()
        assert runner.current_state.tags["Timer_EN"] is False
        assert runner.current_state.tags["Timer_TT"] is False

        # Enabled, timing: EN=True, TT=True
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_EN"] is True
        assert runner.current_state.tags["Timer_TT"] is True

        # Still timing (acc=20 < preset=30)
        runner.step()
        assert runner.current_state.tags["Timer_EN"] is True
        assert runner.current_state.tags["Timer_TT"] is True

        # Done (acc=30 >= preset=30): EN=True, TT=False
        runner.step()
        assert runner.current_state.tags["Timer_Done"] is True
        assert runner.current_state.tags["Timer_EN"] is True
        assert runner.current_state.tags["Timer_TT"] is False

        # Disabled after done: EN=False, TT=False (TON resets)
        runner.patch({"Enable": False})
        runner.step()
        assert runner.current_state.tags["Timer_EN"] is False
        assert runner.current_state.tags["Timer_TT"] is False

    def test_rton_status_bits_hold_path(self, runner_factory):
        """RTON: EN/TT in hold path (disabled without reset)."""
        Enable = Bool("Enable")
        ResetBtn = Bool("ResetBtn")

        with Program() as logic:
            with rung(Enable):
                on_delay(Timer[1], preset=50).reset(ResetBtn)

        runner = runner_factory(logic, dt=0.010)

        # Enable and accumulate
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_EN"] is True
        assert runner.current_state.tags["Timer_TT"] is True

        # Disable (RTON hold): EN=False, TT=False
        runner.patch({"Enable": False})
        runner.step()
        assert runner.current_state.tags["Timer_EN"] is False
        assert runner.current_state.tags["Timer_TT"] is False
        assert runner.current_state.tags["Timer_Acc"] == 10  # held

        # Reset: EN=False, TT=False
        runner.patch({"ResetBtn": True})
        runner.step()
        assert runner.current_state.tags["Timer_EN"] is False
        assert runner.current_state.tags["Timer_TT"] is False
        assert runner.current_state.tags["Timer_Acc"] == 0

    def test_tof_status_bits_through_cycle(self, runner_factory):
        """TOF: EN tracks enable, TT=True while off-delay is timing."""
        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                off_delay(Timer[1], preset=30)

        runner = runner_factory(logic, dt=0.010)

        # Enable: EN=True, TT=False (not timing while enabled)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["Timer_EN"] is True
        assert runner.current_state.tags["Timer_TT"] is False
        assert runner.current_state.tags["Timer_Done"] is True

        # Disable, off-delay starts: EN=False, TT=True (timing)
        runner.patch({"Enable": False})
        runner.step()
        assert runner.current_state.tags["Timer_EN"] is False
        assert runner.current_state.tags["Timer_TT"] is True
        assert runner.current_state.tags["Timer_Done"] is True

        # Still timing
        runner.step()
        assert runner.current_state.tags["Timer_TT"] is True

        # Off-delay expires: EN=False, TT=False
        runner.step()
        assert runner.current_state.tags["Timer_Done"] is False
        assert runner.current_state.tags["Timer_EN"] is False
        assert runner.current_state.tags["Timer_TT"] is False

    def test_custom_udt_without_status_bits(self, runner_factory):
        """Custom UDT without EN/TT works without errors."""

        class MyTimerType(UDT):
            Done: bool
            Acc: int

        MyTimer = MyTimerType()

        Enable = Bool("Enable")

        with Program() as logic:
            with rung(Enable):
                on_delay(MyTimer, preset=100)

        runner = runner_factory(logic, dt=0.010)
        runner.patch({"Enable": True})
        runner.step()
        assert runner.current_state.tags["MyTimer_Done"] is False
        assert runner.current_state.tags["MyTimer_Acc"] == 10
        assert "MyTimer_EN" not in runner.current_state.tags
        assert "MyTimer_TT" not in runner.current_state.tags


class TestRetentiveDefaults:
    """Built-in Timer/Counter fields follow CLICK's bank defaults.

    T and TD are non-retentive, and CT and CTD are retentive. ``clone(retentive=...)`` overrides
    the default.
    """

    def test_defaults_match_click_banks(self):
        from pyrung.core import Counter

        assert Timer.Done.retentive is False
        assert Timer.Acc.retentive is False
        assert Counter.Done.retentive is True
        assert Counter.Acc.retentive is True

    def test_clone_overrides_field_retentive(self):
        kept = Timer.clone("KeptTimer", retentive={"Acc": True})
        assert kept.Acc.retentive is True
        assert kept.Done.retentive is False
        pool = Timer.clone("KeptPool", count=3, retentive={"Acc": True})
        assert pool[2].Acc.retentive is True

    def test_clone_rejects_unknown_retentive_field(self):
        with pytest.raises(ValueError, match="retentive only on Done and Acc, not on EN"):
            Timer.clone("BadTimer", retentive={"EN": True})

    def test_clone_sets_field_comments(self):
        noted = Timer.clone("NotedTimer", comments={"Acc": "Elapsed cure time"})
        assert noted.Acc.comment == "Elapsed cure time"
        assert not noted.Done.comment
        with pytest.raises(ValueError, match="comment only on Done and Acc, not on EN"):
            Timer.clone("BadTimer", comments={"EN": "x"})
        with pytest.raises(ValueError, match="comment overrides require count=1"):
            Timer.clone("NotedPool", count=3, comments={"Acc": "x"})

    def test_rton_time_resets_on_stop_run_unless_retentive(self, runner_factory):
        enable = Bool("RtonEnable")
        plain, kept = Timer.clone("PlainRton"), Timer.clone("KeptRton", retentive={"Acc": True})
        with Program() as logic:
            with rung(enable):
                on_delay(plain, 1000).reset(Bool("RtonReset"))
            with rung(enable):
                on_delay(kept, 1000).reset(Bool("RtonReset2"))

        runner = runner_factory(logic, dt=0.010)
        runner.patch({enable: True})
        for _ in range(5):
            runner.step()
        runner.stop()
        runner.start()
        tags = runner.current_state.tags
        assert tags["PlainRton_Acc"] == 0
        assert tags["KeptRton_Acc"] == 50
