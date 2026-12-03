"""Tier 1 wiring pattern templates for structured program generation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from pyrung.core import Bool, Int, TagType

from .strategies import BranchSpec, CondSpec, InstrSpec, RungSpec, SubroutineSpec

if TYPE_CHECKING:
    from pyrung.core import Tag

    from .pool import TagPool


@dataclass
class PatternResult:
    rungs: list[RungSpec] = field(default_factory=list)
    subroutines: list[SubroutineSpec] = field(default_factory=list)


def _math_holds(source: Tag, dest: Tag) -> bool:
    """Return whether a math() of *source* into *dest* builds.

    pyrung refuses a Real in a Math into a Word.
    """
    return not (source.type is TagType.REAL and dest.type is TagType.WORD)


def timer_acc_downstream_compare(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #1: on_delay(T, preset) + rung(T.Acc >= K)."""
    if not pool.timers:
        return None
    timer = pool.timers[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(kind="on_delay", args={"timer": timer, "preset": 50, "reset": None})
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=timer.Acc, op=">=", operand=10)],
            instructions=[_default_output(pool)],
        ),
    ]


def copy_chain_into_compare(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #2: copy(T.Acc, numeric) + rung(numeric >= K)."""
    if not pool.timers or not pool.writable_numeric():
        return None
    timer = pool.timers[0]
    dest = pool.writable_numeric()[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(kind="on_delay", args={"timer": timer, "preset": 100, "reset": None}),
                InstrSpec(kind="copy", args={"source": timer.Acc, "dest": dest}),
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=dest, op=">=", operand=25)],
            instructions=[_default_output(pool)],
        ),
    ]


def conditional_write_edge_read(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #3: rung(A): out(B) + rung(rise(B)) — cross-scan edge dependency."""
    if len(pool.all_bool()) < 1 or not pool.writable_bool():
        return None
    cond_tag = pool.all_bool()[0]
    target = pool.writable_bool()[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=cond_tag)],
            instructions=[InstrSpec(kind="out", args={"target": target})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="rise", tag=target)],
            instructions=[_default_output(pool)],
        ),
    ]


def dynamic_preset(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #4: copy(src, preset_tag) + on_delay(T, preset_tag)."""
    if not pool.timers or not pool.writable_preset_tags():
        return None
    timer = pool.timers[0]
    preset_tag = pool.writable_preset_tags()[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[InstrSpec(kind="copy", args={"source": 50, "dest": preset_tag})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="on_delay", args={"timer": timer, "preset": preset_tag, "reset": None}
                )
            ],
        ),
    ]


def timer_acc_zero_copy(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #5: copy(0, T.Acc) alongside one timer owner."""
    if not pool.timers:
        return None
    timer = pool.timers[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[InstrSpec(kind="copy", args={"source": 0, "dest": timer.Acc})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(kind="on_delay", args={"timer": timer, "preset": 100, "reset": None})
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=timer.Acc, op=">=", operand=10)],
            instructions=[_default_output(pool)],
        ),
    ]


def counter_acc_calc_boost(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #6: math(C.Acc + K, C.Acc) alongside one counter owner."""
    if not pool.counters or not pool.writable_bool():
        return None
    counter = pool.counters[0]
    reset_tag = pool.writable_bool()[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="calc",
                    args={"source": counter.Acc, "op": "add", "literal": 5, "dest": counter.Acc},
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="count_up",
                    args={"counter": counter, "preset": 10, "reset": reset_tag, "down": None},
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=counter.Acc, op=">=", operand=5)],
            instructions=[_default_output(pool)],
        ),
    ]


def exclusive_inputs_across_scans(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #7: two external Bools with rise() in separate rungs."""
    if len(pool.bool_inputs) < 2 or not pool.writable_bool():
        return None
    in0, in1 = pool.bool_inputs[0], pool.bool_inputs[1]
    outputs = pool.writable_bool()
    out0 = outputs[0]
    out1 = outputs[min(1, len(outputs) - 1)]
    return [
        RungSpec(
            conditions=[CondSpec(kind="rise", tag=in0)],
            instructions=[InstrSpec(kind="out", args={"target": out0})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="rise", tag=in1)],
            instructions=[InstrSpec(kind="out", args={"target": out1})],
        ),
    ]


def count_down_constant_preset(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #8: count_down(C, -5).reset(R) + rung(C.Acc <= -3).

    The compare crosses on the third count, before Done (``Acc <= -5``) is reached."""
    if not pool.counters or not pool.writable_bool():
        return None
    counter = pool.counters[0]
    reset_tag = pool.writable_bool()[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="count_down",
                    args={"counter": counter, "preset": -5, "reset": reset_tag},
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=counter.Acc, op="<=", operand=-3)],
            instructions=[_default_output(pool)],
        ),
    ]


def bidirectional_counter(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #9: count_up(C, 10).down(D).reset(R)."""
    if not pool.counters or len(pool.writable_bool()) < 2:
        return None
    counter = pool.counters[0]
    bools = pool.writable_bool()
    down_tag = bools[0]
    reset_tag = bools[1]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="count_up",
                    args={"counter": counter, "preset": 10, "reset": reset_tag, "down": down_tag},
                )
            ],
        ),
    ]


def self_referencing_accumulator(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #10: math(N + 1, N) using a numeric tag."""
    if not pool.writable_numeric():
        return None
    tag = pool.writable_numeric()[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(kind="calc", args={"source": tag, "op": "add", "literal": 1, "dest": tag})
            ],
        ),
    ]


def truthy_accumulator_contact(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #11: on_delay(T, 100) + rung(T.Acc)."""
    if not pool.timers:
        return None
    timer = pool.timers[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(kind="on_delay", args={"timer": timer, "preset": 100, "reset": None})
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="truthy", tag=timer.Acc)],
            instructions=[_default_output(pool)],
        ),
    ]


def init_guarded_single_writer(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #11a: ~InitDone gates exhaustive single-writer init block."""
    writable_bools = pool.writable_bool()
    writable_nums = pool.writable_numeric()
    if not writable_bools or not writable_nums:
        return None
    init_done = writable_bools[0]
    extra_bools = writable_bools[1:]
    init_nums = writable_nums[: min(2, len(writable_nums))]
    init_instrs: list[InstrSpec] = []
    for tag in init_nums:
        init_instrs.append(InstrSpec(kind="copy", args={"source": 0, "dest": tag}))
    for tag in extra_bools:
        init_instrs.append(InstrSpec(kind="reset", args={"target": tag}))
    init_instrs.append(InstrSpec(kind="latch", args={"target": init_done}))
    read_target = init_nums[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="negated", tag=init_done)],
            instructions=init_instrs,
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=read_target, op="==", operand=0)],
            instructions=[_default_output(pool)],
        ),
    ]


def timer_chain_advancement(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #11c: T2 enabled by T1.Done with State copy in between."""
    if len(pool.timers) < 2 or not pool.writable_numeric():
        return None
    t1, t2 = pool.timers[0], pool.timers[1]
    state = pool.writable_numeric()[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(kind="on_delay", args={"timer": t1, "preset": 50, "reset": None})
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=t1.Done)],
            instructions=[InstrSpec(kind="copy", args={"source": 2, "dest": state})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=state, op="==", operand=2)],
            instructions=[
                InstrSpec(kind="on_delay", args={"timer": t2, "preset": 50, "reset": None})
            ],
        ),
    ]


def multi_hop_copy_chain(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #15b: 3-hop copy A -> B -> C -> D + downstream compare."""
    writable_nums = pool.writable_numeric()
    if len(writable_nums) < 4:
        return None
    a, b, c, d = writable_nums[0], writable_nums[1], writable_nums[2], writable_nums[3]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[InstrSpec(kind="copy", args={"source": a, "dest": b})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[InstrSpec(kind="copy", args={"source": b, "dest": c})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[InstrSpec(kind="copy", args={"source": c, "dest": d})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=d, op=">=", operand=5)],
            instructions=[_default_output(pool)],
        ),
    ]


def range_sum_into_compare(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #29: math(block.select(start, end).sum(), Total) + rung(Total != 0)."""
    if pool.int_block is None or not pool.writable_numeric() or not pool.writable_bool():
        return None
    blk = pool.int_block
    total = pool.writable_numeric()[0]
    start = blk.start
    end = min(blk.start + 1, blk.end)
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="range_sum_calc",
                    args={"block": blk, "start": start, "end": end, "dest": total},
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=total, op="!=", operand=0)],
            instructions=[_default_output(pool)],
        ),
    ]


def range_aggregate_into_compare(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #29b: math(block.select(start, end).max(), Out) + rung(Out > 0).

    These are the non-additive siblings of range_sum_into_compare. Every member stays
    a read of the Math, with no element-wise sum decomposition.
    """
    if pool.int_block is None or not pool.writable_numeric() or not pool.writable_bool():
        return None
    blk = pool.int_block
    out = pool.writable_numeric()[0]
    start = blk.start
    end = min(blk.start + 2, blk.end)
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="range_agg_calc",
                    args={"block": blk, "start": start, "end": end, "dest": out, "agg": "max"},
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=out, op=">", operand=0)],
            instructions=[_default_output(pool)],
        ),
    ]


def band_collapse_pattern(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #30: range-sum drives a one-off band-tagged Int + downstream compare."""
    if pool.int_block is None or not pool.writable_bool():
        return None
    blk = pool.int_block
    band_total = Int("BandTotal", band={"ZERO": 0, "POSITIVE": ">0"})
    start = blk.start
    end = min(blk.start + 1, blk.end)
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="range_sum_calc",
                    args={"block": blk, "start": start, "end": end, "dest": band_total},
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=band_total, op="!=", operand=0)],
            instructions=[_default_output(pool)],
        ),
    ]


def indirect_oob_source(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #31: copy(int_block[ptr], dest) where ptr can be OOB on source side."""
    if pool.int_block is None or not pool.int_tags or not pool.writable_numeric():
        return None
    blk = pool.int_block
    ptr = pool.int_tags[0]
    dest_candidates = [t for t in pool.writable_numeric() if t is not ptr]
    if not dest_candidates:
        return None
    dest = dest_candidates[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="indirect_copy",
                    args={
                        "block": blk,
                        "ptr": ptr,
                        "offset": 0,
                        "dest": dest,
                        "is_source": True,
                    },
                )
            ],
        ),
    ]


def identity_calc(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #32: math(X + 0, Y) + rung(Y == K) — identity Math keeps X observed."""
    writable_nums = pool.writable_numeric()
    all_nums = pool.all_numeric()
    if not writable_nums or not all_nums:
        return None
    y = writable_nums[0]
    x_candidates = [t for t in all_nums if t is not y and _math_holds(t, y)]
    if not x_candidates:
        return None
    x = x_candidates[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="calc",
                    args={"source": x, "op": "add", "literal": 0, "dest": y},
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=y, op="==", operand=0)],
            instructions=[_default_output(pool)],
        ),
    ]


def char_state_machine(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #11b: Char tag drives state machine via copy("g", State) + rung(State == "g")."""
    if not pool.char_tags or not pool.timers or not pool.writable_bool():
        return None
    state = pool.char_tags[0]
    timer = pool.timers[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=state, op="==", operand="g")],
            instructions=[
                InstrSpec(
                    kind="on_delay",
                    args={"timer": timer, "preset": 50, "reset": None, "unit": "ms"},
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=timer.Done)],
            instructions=[
                InstrSpec(kind="copy", args={"source": "y", "dest": state, "oneshot": False})
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=state, op="==", operand="y")],
            instructions=[_default_output(pool)],
        ),
    ]


def branch_under_rung(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #15c: branch(cond) inside Rung — tests nested condition scoping."""
    if len(pool.writable_bool()) < 2 or len(pool.all_conditions()) < 2:
        return None
    conds = pool.all_conditions()
    bools = pool.writable_bool()
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=conds[0])],
            instructions=[_default_output(pool)],
            branches=[
                BranchSpec(
                    conditions=[CondSpec(kind="bit", tag=conds[min(1, len(conds) - 1)])],
                    instructions=[InstrSpec(kind="out", args={"target": bools[1]})],
                ),
            ],
        ),
    ]


def drum_jog_event_edges(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #28: event_drum with jog/event edge-bearing inputs."""
    if len(pool.writable_bool()) < 3 or not pool.int_tags:
        return None
    bools = pool.writable_bool()
    y1, y2 = bools[0], bools[1]
    rst = bools[2]
    jog = pool.all_conditions()[0]
    e1 = pool.all_conditions()[min(1, len(pool.all_conditions()) - 1)]
    e2 = pool.all_conditions()[min(2, len(pool.all_conditions()) - 1)]
    step = Int("PatDrumStep")
    done = Bool("PatDrumDone")
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="event_drum",
                    args={
                        "outputs": [y1, y2],
                        "events": [e1, e2],
                        "pattern": [[True, False], [False, True]],
                        "step": step,
                        "done": done,
                        "reset": rst,
                        "jog": jog,
                        "jump": None,
                        "jump_step": None,
                    },
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=done)],
            instructions=[_default_output(pool)],
        ),
    ]


def ote_inside_conditional_subroutine(
    pool: TagPool,
) -> list[RungSpec] | PatternResult | None:
    """Pattern #6: OTE inside conditional subroutine — WBR elision bug vector."""
    if not pool.writable_bool() or len(pool.all_conditions()) < 1:
        return None
    cond = pool.all_conditions()[0]
    target = pool.writable_bool()[0]
    sub_name = "pat_sub_ote"
    sub = SubroutineSpec(
        name=sub_name,
        rungs=[
            RungSpec(
                conditions=[CondSpec(kind="bit", tag=cond)],
                instructions=[InstrSpec(kind="out", args={"target": target})],
            ),
        ],
    )
    call_rung = RungSpec(
        conditions=[CondSpec(kind="bit", tag=cond)],
        instructions=[InstrSpec(kind="call", args={"name": sub_name})],
    )
    read_rung = RungSpec(
        conditions=[CondSpec(kind="bit", tag=target)],
        instructions=[_default_output(pool)],
    )
    return PatternResult(rungs=[call_rung, read_rung], subroutines=[sub])


def conditional_write_through_intermediate(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #33: rise(In) latches B, B gates conditional copy into R, R feeds Math into W.

    Creates the observer-elision topology: R is WBR (abstract-elidable), but a
    property like ``R < K`` observes R.  If the concrete elider doesn't thread
    property expressions into the observation set, it may cascade-elide B
    because the frontier through R is invisible.
    """
    writable_nums = pool.writable_numeric()
    if not pool.bool_inputs or not pool.writable_bool() or len(writable_nums) < 2:
        return None
    inp = pool.bool_inputs[0]
    B = pool.writable_bool()[0]
    R = writable_nums[0]
    W = writable_nums[1]
    if not _math_holds(R, W):
        return None
    return [
        RungSpec(
            conditions=[CondSpec(kind="rise", tag=inp)],
            instructions=[InstrSpec(kind="out", args={"target": B})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=B)],
            instructions=[InstrSpec(kind="copy", args={"source": 10, "dest": R})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="negated", tag=B)],
            instructions=[InstrSpec(kind="copy", args={"source": 0, "dest": R})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="calc",
                    args={"source": R, "op": "add", "literal": 0, "dest": W},
                )
            ],
        ),
    ]


def receive_dest_downstream_compare(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #5: receive(..., dest=Dest) + rung(Dest == K) — ND dest flows through compare."""
    if not pool.writable_bool() or not pool.int_tags:
        return None
    dest = Int("RxDest", choices={0: "OFF", 1: "ON", 2: "FAULT"})
    receiving = Bool("RxBusy")
    success = Bool("RxOK")
    error = Bool("RxErr")
    ex_code = Int("RxCode")
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="receive",
                    args={
                        "target": "device1",
                        "remote_start": "DS1",
                        "dest": dest,
                        "receiving": receiving,
                        "success": success,
                        "error": error,
                        "exception_response": ex_code,
                    },
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=dest, op="==", operand=2)],
            instructions=[_default_output(pool)],
        ),
    ]


def self_resetting_counter(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #17: count_up(C, N).reset(C.Done) — oscillating self-reset."""
    if not pool.counters:
        return None
    counter = pool.counters[-1]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="count_up",
                    args={
                        "counter": counter,
                        "preset": 5,
                        "reset": counter.Done,
                        "down": None,
                    },
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=counter.Done)],
            instructions=[_default_output(pool)],
        ),
    ]


def self_resetting_timer(pool: TagPool) -> list[RungSpec] | None:
    """Pattern #17 (timer variant): on_delay(T, P).reset(T.Done) — auto-restart."""
    if not pool.timers:
        return None
    timer = pool.timers[-1]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=pool.all_conditions()[0])],
            instructions=[
                InstrSpec(
                    kind="on_delay",
                    args={"timer": timer, "preset": 50, "reset": timer.Done, "unit": "ms"},
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=timer.Done)],
            instructions=[_default_output(pool)],
        ),
    ]


def copy_calc_chain_into_compare(pool: TagPool) -> list[RungSpec] | None:
    """Adjacency: copy(lit, A) -> copy(A, B) -> math(B + k, C) + rung(C >= k).

    A mixed copy+Math chain (>=2 hops) whose tail is read by a comparison.
    """
    writable_nums = pool.writable_numeric()
    if len(writable_nums) < 3:
        return None
    a, b, c = writable_nums[0], writable_nums[1], writable_nums[2]
    if not _math_holds(b, c):
        return None
    cond = pool.all_conditions()[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=cond)],
            instructions=[InstrSpec(kind="copy", args={"source": 10, "dest": a})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=cond)],
            instructions=[InstrSpec(kind="copy", args={"source": a, "dest": b})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=cond)],
            instructions=[
                InstrSpec(kind="calc", args={"source": b, "op": "add", "literal": 5, "dest": c})
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="compare", tag=c, op=">=", operand=5)],
            instructions=[_default_output(pool)],
        ),
    ]


def chain_tail_preset(pool: TagPool) -> list[RungSpec] | None:
    """Adjacency: copy(lit, A) -> math(A + k, B), then on_delay(T, preset=B).

    The tail of a copy/Math chain is consumed as a timer preset.
    """
    writable_nums = pool.writable_numeric()
    presets = pool.writable_preset_tags()
    if not pool.timers or len(writable_nums) < 2 or not presets:
        return None
    timer = pool.timers[0]
    b = presets[0]
    a = next((t for t in writable_nums if t is not b and _math_holds(t, b)), None)
    if a is None:
        return None
    cond = pool.all_conditions()[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=cond)],
            instructions=[InstrSpec(kind="copy", args={"source": 20, "dest": a})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=cond)],
            instructions=[
                InstrSpec(kind="calc", args={"source": a, "op": "add", "literal": 10, "dest": b})
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=cond)],
            instructions=[
                InstrSpec(kind="on_delay", args={"timer": timer, "preset": b, "reset": None})
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=timer.Done)],
            instructions=[_default_output(pool)],
        ),
    ]


def colocated_crossing_accumulators(pool: TagPool) -> list[RungSpec] | None:
    """Adjacency: a timer and a counter, same gate, that can both reach Done together."""
    if not pool.timers or not pool.counters or not pool.writable_bool():
        return None
    timer = pool.timers[0]
    counter = pool.counters[0]
    reset_tag = pool.writable_bool()[0]
    gate = pool.all_conditions()[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=gate)],
            instructions=[
                InstrSpec(kind="on_delay", args={"timer": timer, "preset": 10, "reset": None})
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=gate)],
            instructions=[
                InstrSpec(
                    kind="count_up",
                    args={"counter": counter, "preset": 10, "reset": reset_tag, "down": None},
                )
            ],
        ),
        RungSpec(
            conditions=[
                CondSpec(
                    kind="composite_and",
                    operand=(
                        CondSpec(kind="bit", tag=timer.Done),
                        CondSpec(kind="bit", tag=counter.Done),
                    ),
                )
            ],
            instructions=[_default_output(pool)],
        ),
    ]


def latch_reset_near_accumulator(pool: TagPool) -> list[RungSpec] | None:
    """Adjacency: latch(B) on the rung above count_up(C).reset(B) — latch target is the reset.

    A box with pins ends its rung, so the latch sits on a rung of its own above it.
    """
    if not pool.counters or len(pool.writable_bool()) < 2:
        return None
    counter = pool.counters[-1]
    target = pool.writable_bool()[0]
    cond = pool.all_conditions()[0]
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=cond)],
            instructions=[InstrSpec(kind="latch", args={"target": target})],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=cond)],
            instructions=[
                InstrSpec(
                    kind="count_up",
                    args={"counter": counter, "preset": 5, "reset": target, "down": None},
                ),
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=counter.Done)],
            instructions=[_default_output(pool)],
        ),
    ]


def subroutine_shadowed_write(pool: TagPool) -> list[RungSpec] | PatternResult | None:
    """Adjacency: tag written main-line under A and inside a subroutine under And(A, B)."""
    if not pool.writable_numeric() or len(pool.all_conditions()) < 2:
        return None
    n = pool.writable_numeric()[0]
    conds = pool.all_conditions()
    a, b = conds[0], conds[1]
    sub_name = "pat_sub_shadow"
    sub = SubroutineSpec(
        name=sub_name,
        rungs=[
            RungSpec(
                conditions=[
                    CondSpec(
                        kind="composite_and",
                        operand=(
                            CondSpec(kind="bit", tag=a),
                            CondSpec(kind="bit", tag=b),
                        ),
                    )
                ],
                instructions=[InstrSpec(kind="copy", args={"source": 2, "dest": n})],
            ),
        ],
    )
    main_rung = RungSpec(
        conditions=[CondSpec(kind="bit", tag=a)],
        instructions=[InstrSpec(kind="copy", args={"source": 1, "dest": n})],
    )
    call_rung = RungSpec(
        conditions=[CondSpec(kind="bit", tag=a)],
        instructions=[InstrSpec(kind="call", args={"name": sub_name})],
    )
    read_rung = RungSpec(
        conditions=[CondSpec(kind="compare", tag=n, op="==", operand=2)],
        instructions=[_default_output(pool)],
    )
    return PatternResult(rungs=[main_rung, call_rung, read_rung], subroutines=[sub])


def drum_near_self_resetting_timer(pool: TagPool) -> list[RungSpec] | None:
    """Adjacency: a self-resetting timer next to an event_drum."""
    if len(pool.writable_bool()) < 3 or not pool.timers or len(pool.all_conditions()) < 2:
        return None
    timer = pool.timers[-1]
    bools = pool.writable_bool()
    y1, y2, rst = bools[0], bools[1], bools[2]
    conds = pool.all_conditions()
    step = Int("PatSRDrumStep")
    done = Bool("PatSRDrumDone")
    return [
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=conds[0])],
            instructions=[
                InstrSpec(
                    kind="on_delay",
                    args={"timer": timer, "preset": 50, "reset": timer.Done, "unit": "ms"},
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=conds[0])],
            instructions=[
                InstrSpec(
                    kind="event_drum",
                    args={
                        "outputs": [y1, y2],
                        "events": [conds[0], conds[1]],
                        "pattern": [[True, False], [False, True]],
                        "step": step,
                        "done": done,
                        "reset": rst,
                        "jog": None,
                        "jump": None,
                        "jump_step": None,
                    },
                )
            ],
        ),
        RungSpec(
            conditions=[CondSpec(kind="bit", tag=done)],
            instructions=[_default_output(pool)],
        ),
    ]


def _default_output(pool: TagPool) -> InstrSpec:
    if pool.writable_bool():
        return InstrSpec(kind="out", args={"target": pool.writable_bool()[0]})
    return InstrSpec(kind="copy", args={"source": 1, "dest": pool.writable_numeric()[0]})


TIER1_PATTERNS = [
    timer_acc_downstream_compare,
    copy_chain_into_compare,
    conditional_write_edge_read,
    dynamic_preset,
    timer_acc_zero_copy,
    counter_acc_calc_boost,
    exclusive_inputs_across_scans,
    count_down_constant_preset,
    bidirectional_counter,
    self_referencing_accumulator,
    truthy_accumulator_contact,
    init_guarded_single_writer,
    timer_chain_advancement,
    multi_hop_copy_chain,
    range_sum_into_compare,
    range_aggregate_into_compare,
    band_collapse_pattern,
    indirect_oob_source,
    identity_calc,
    char_state_machine,
    branch_under_rung,
    conditional_write_through_intermediate,
    ote_inside_conditional_subroutine,
    drum_jog_event_edges,
    receive_dest_downstream_compare,
    self_resetting_counter,
    self_resetting_timer,
    copy_calc_chain_into_compare,
    chain_tail_preset,
    colocated_crossing_accumulators,
    latch_reset_near_accumulator,
    subroutine_shadowed_write,
    drum_near_self_resetting_timer,
]

# Patterns that deliberately place two program features adjacent to each other.
# Bugs tend to live in those corners. program_specs()
# weights selection toward these (see _ADJACENCY_PATTERN_WEIGHT in strategies.py).
ADJACENCY_PATTERNS = [
    copy_chain_into_compare,
    counter_acc_calc_boost,
    timer_chain_advancement,
    multi_hop_copy_chain,
    self_referencing_accumulator,
    self_resetting_counter,
    self_resetting_timer,
    ote_inside_conditional_subroutine,
    conditional_write_through_intermediate,
    copy_calc_chain_into_compare,
    chain_tail_preset,
    colocated_crossing_accumulators,
    latch_reset_near_accumulator,
    subroutine_shadowed_write,
    drum_near_self_resetting_timer,
]
