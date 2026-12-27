"""Stepping classification must follow an indirect copy over a CONSTANT table.

``stepping_tags`` copy-couples "stepping" (a tag actively cycling through values)
from a source tag to its copy destination.  A real Click PackML program writes its
state register through a jump-table *indirect* copy,
``copy(JumpTable[StateRequested], State)``, whose source is an ``IndirectRef``, not a
named tag.

The coupling is sound only when the table is *constant* (never written).  Then
``dest = table[index]`` is a pure function of the index, so ``dest`` steps iff
the index steps.  A writable table breaks that, which one test here checks.
"""

from __future__ import annotations

from pyrung import (
    Block,
    Bool,
    Int,
    Program,
    TagType,
    copy,
    math,
    rung,
)
from pyrung.core.analysis.pdg import build_program_graph
from pyrung.core.analysis.stepping_tags import stepping_tags

# Minimal three-state machine.  IDLE=0 so a nonzero StateRequested means
# "transition pending" (the apply rung's gate).
IDLE, RUN, DONE = 0, 1, 2
START_CMD = 2
MASK_BASE = 10  # constant-mask table offset

STATE_CHOICES = {0: "Idle", 1: "Run", 2: "Done"}


def _indirect_state_program(*, table_write: str | None) -> tuple[Program, dict[str, object]]:
    """State register ridden through a jump-table indirect copy.

    Two constant tables, both read by indirect copies:

    * a **jump table** ``JT[StateRequested]`` (identity) whose indirect copy is
      the state register's ONLY writer — the shape that used to drop ``State``
      from the stepping set; and
    * a constant **enable table** ``MT[MASK_BASE + StateRequested]`` (all 1,
      always enabled).

    ``table_write`` poisons the jump table's constant-ness:

    * ``None`` — nothing written, table constant.
    * ``"inside"`` — a slot INSIDE the index's reachable region (``JT[1]``,
      StateRequested reaches 1) is written → coupling must punt.
    * ``"outside"`` — a slot OUTSIDE the reachable region (``JT[5]``,
      StateRequested only reaches 0..2) is written → the region is still
      constant, so coupling must still fire.
    """
    C_Start = Bool("Ind_C_Start", external=True)
    Scribble = Bool("Ind_Scribble", external=True)

    Cmd = Int("Ind_Cmd")
    CmdReq = Int("Ind_CmdReq")
    State = Int("Ind_State", default=IDLE, choices=STATE_CHOICES)
    StateRequested = Int("Ind_StateRequested")
    MaskIdx = Int("Ind_MaskIdx")
    EnblYes = Int("Ind_EnblYes")

    # Constant identity jump table JT[i] = i.  Range extends past the reachable
    # index region (0..2) so an out-of-region write (JT[5]) is expressible.
    JT = Block("Ind_JT", TagType.INT, 0, 5)
    for i in range(6):
        JT.slot(i, default=i)
    # Constant enable table — every slot 1 (always enabled).
    MT = Block("Ind_MT", TagType.INT, MASK_BASE, MASK_BASE + 3)
    for i in range(4):
        MT.slot(MASK_BASE + i, default=1)

    with Program(strict=False) as logic:
        # operator command producer
        with rung(C_Start):
            copy(START_CMD, Cmd)
            copy(1, CmdReq)

        # command -> state request (gated by the current state)
        with rung(CmdReq == 1, Cmd == START_CMD, State == IDLE):
            copy(RUN, StateRequested)
        # auto self-advance (gives StateRequested a second literal -> stepping)
        with rung(State == RUN):
            copy(DONE, StateRequested)

        # constant-table enable (indirect copy #2)
        with rung():
            math(StateRequested + MASK_BASE, MaskIdx)
        with rung():
            copy(MT[MaskIdx], EnblYes)

        if table_write == "inside":
            # Write a slot the index actually reaches → dest is not a pure
            # function of the index over its region, so coupling must punt.
            with rung(Scribble):
                copy(99, JT[1])
        elif table_write == "outside":
            # Write a slot the index never reaches → its region stays constant,
            # so coupling must still fire (this is the real ds-bank shape: a
            # shared bank where unrelated slots are written).
            with rung(Scribble):
                copy(99, JT[5])

        # --- the indirect jump-table hop: State's ONLY writer ---
        # StateRequested is the pointer directly (identity table), so
        # State <- JT[StateRequested] == StateRequested.
        with rung(StateRequested != 0, EnblYes == 1):
            copy(JT[StateRequested], State)
            copy(0, StateRequested)
            copy(0, Cmd)
            copy(0, CmdReq)

    tags: dict[str, object] = {
        "C_Start": C_Start,
        "State": State,
        "StateRequested": StateRequested,
        "Idle": IDLE,
        "Run": RUN,
        "Done": DONE,
    }
    return logic, tags


def test_stepping_couples_through_constant_indirect_table() -> None:
    """A state register written only by an indirect copy over a constant jump table
    steps when its index steps."""
    logic, tags = _indirect_state_program(table_write=None)
    stepping = stepping_tags(logic, build_program_graph(logic))
    assert tags["StateRequested"].name in stepping, sorted(stepping)
    assert tags["State"].name in stepping, sorted(stepping)


def test_stepping_punts_when_indirect_region_is_writable() -> None:
    """Negative: when a slot INSIDE the index's reachable region is written, the
    coupling is unsound (dest is no longer a pure function of the index over its
    region), so stepping does NOT couple through the indirect copy."""
    logic, tags = _indirect_state_program(table_write="inside")
    pdg = build_program_graph(logic)
    state_name = tags["State"].name
    req_name = tags["StateRequested"].name

    stepping = stepping_tags(logic, pdg)
    # The index register still steps on its own (literal writes)...
    assert req_name in stepping, sorted(stepping)
    # ...but the destination does NOT inherit it through a writable region.
    assert state_name not in stepping, sorted(stepping)


def test_stepping_couples_when_only_out_of_region_slot_is_written() -> None:
    """A write to a slot the index NEVER reaches must not defeat the coupling —
    real jump tables share a ``ds`` bank with unrelated written slots, so the
    never-written test is bounded by the index's reachable region, not the whole
    block.  Without this bound the fix would never fire on real machines."""
    logic, tags = _indirect_state_program(table_write="outside")
    pdg = build_program_graph(logic)
    state_name = tags["State"].name

    stepping = stepping_tags(logic, pdg)
    assert state_name in stepping, sorted(stepping)
