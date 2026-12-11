"""Lesson 8: Branches and OR Logic — docs/learn/branches.md"""

# --- The ladder logic way ---

from pyrung import PLC, Bool, Int, Or, Program, rung, branch, comment, latch, out, reset

Auto = Bool()
Manual = Bool()
StopCircuitOK = Bool()  # NC stop circuit: True when healthy
StartBtn = Bool()
EstopOK = Bool()  # NC safety relay permission
Running = Bool()
Light = Bool()
DiverterBtn = Bool()
DiverterCmd = Bool()
ConveyorMotor = Bool()
StatusLight = Bool()
Mode = Int()

with Program() as logic:
    # Motor runs in either mode when started
    with rung(Or(Auto, Manual)):
        out(Light)  # Status light: either mode is active

    # Or works with comparisons and any number of conditions
    with rung(Or(Mode == 1, Mode == 3, Mode == 5)):
        latch(Running)

# --- Motor rung with branches ---

with Program() as logic:
    comment("Start/stop - NC stop resets when pressed or wire broken")
    with rung(StartBtn, Or(Auto, Manual)):
        latch(Running)
    with rung(~StopCircuitOK):
        reset(Running)
    with rung(~EstopOK):
        reset(Running)
    with rung(~Auto, ~Manual):
        reset(Running)

    comment("Motor output - EstopOK gates all outputs")
    with rung(EstopOK):
        with branch(Running):
            out(ConveyorMotor)
        with branch(Running):
            out(StatusLight)

# --- Try it ---

with PLC(logic) as plc:
    StopCircuitOK.value = True  # Stop circuit is healthy
    EstopOK.value = True

    Auto.value = True
    StartBtn.value = True
    plc.step()
    assert Running.value is True
    assert ConveyorMotor.value is True
    assert StatusLight.value is True

    StartBtn.value = False
    plc.step()
    assert Running.value is True  # Still running (latched)

    # E-stop kills everything (NC opens)
    EstopOK.value = False
    plc.step()
    assert ConveyorMotor.value is False
    assert StatusLight.value is False
    assert Running.value is False
