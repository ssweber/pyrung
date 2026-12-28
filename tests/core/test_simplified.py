"""Tests for simplified Boolean form per terminal."""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable

import pytest

from pyrung import (
    Counter,
    call,
    count_down,
    forloop,
    randint,
    return_early,
    shift,
    subroutine,
    system,
)
from pyrung import math as ladder_math
from pyrung.core import (
    PLC,
    Block,
    Bool,
    Char,
    Int,
    Program,
    Real,
    TagType,
    Timer,
    branch,
    copy,
    latch,
    on_delay,
    out,
    reset,
    rise,
    rung,
)
from pyrung.core import And as AllOf
from pyrung.core import Or as AnyOf
from pyrung.core.analysis.simplified import (
    And,
    Atom,
    Const,
    TerminalForm,
    render,
    simplified_forms,
    simplify,
)
from pyrung.core.analysis.simplified import (
    Or as ExprOr,
)

# ---------------------------------------------------------------------------
# Basic resolution
# ---------------------------------------------------------------------------


def test_single_rung_single_input() -> None:
    A = Bool("A")
    B = Bool("B")
    with Program() as prog:
        with rung(A):
            out(B)

    forms = simplified_forms(prog)
    assert "B" in forms
    assert render(forms["B"].expr) == "A"


def test_two_rung_chain_resolves_pivot() -> None:
    A = Bool("A")
    P = Bool("P")
    T = Bool("T")
    with Program() as prog:
        with rung(A):
            out(P)
        with rung(P):
            out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "A"
    assert forms["T"].pivot_count == 1


def test_deep_chain() -> None:
    A = Bool("A")
    P1 = Bool("P1")
    P2 = Bool("P2")
    P3 = Bool("P3")
    T = Bool("T")
    with Program() as prog:
        with rung(A):
            out(P1)
        with rung(P1):
            out(P2)
        with rung(P2):
            out(P3)
        with rung(P3):
            out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "A"
    assert forms["T"].pivot_count == 3
    assert forms["T"].depth == 3


def test_and_chain() -> None:
    A = Bool("A")
    B = Bool("B")
    T = Bool("T")
    with Program() as prog:
        with rung(A, B):
            out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "A, B"


def test_or_topology_via_an_or_contact() -> None:
    A = Bool("A")
    B = Bool("B")
    T = Bool("T")
    with Program() as prog:
        with rung(AnyOf(A, B)):
            out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "Or(A, B)"


def test_last_out_in_a_rung_wins() -> None:
    """An ``out`` writes its power whether on or off.  Of two ``out(T)`` in one rung, the last
    decides T, as stepping the program does."""
    A = Bool("A")
    B = Bool("B")
    T = Bool("T")
    with Program(strict=False) as prog:
        with rung():
            with branch(A):
                out(T)
            with branch(B):
                out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "B"
    for a, b in itertools.product([False, True], repeat=2):
        plc = PLC(prog)
        plc.patch({"A": a, "B": b})
        plc.step()
        assert plc.current_state.tags["T"] is b


def test_branches_preserve_factored_form() -> None:
    """Sibling branches that both drive T factor as And(parent, Or(local₁, local₂)).

    The first branch has an ``out`` and the second has a ``latch``.
    """
    P = Bool("P")
    X = Bool("X")
    Y = Bool("Y")
    T = Bool("T")
    with Program(strict=False) as prog:
        with rung(P):
            with branch(X):
                out(T)
            with branch(Y):
                latch(T)

    forms = simplified_forms(prog)
    result = render(forms["T"].expr)
    assert result == "P, Or(X, Y)"


def test_pivot_resolution_preserves_branch_topology() -> None:
    """A resolved pivot keeps its rung's trunk.  Of its two ``out``s in that rung, the last
    decides it."""
    A = Bool("A")
    B = Bool("B")
    P = Bool("P")
    X = Bool("X")
    Y = Bool("Y")
    T = Bool("T")
    with Program(strict=False) as prog:
        with rung(A, B):
            with branch(X):
                out(P)
            with branch(Y):
                out(P)
        with rung(P):
            out(T)

    forms = simplified_forms(prog)
    result = render(forms["T"].expr)
    assert result == "A, B, Y"


def test_pivot_written_below_a_branch_is_not_seen_by_it() -> None:
    """A branch reads its contacts when the solve reaches it.  A write of the pivot by an
    instruction below that branch has not happened yet."""
    A = Bool("A")
    B = Bool("B")
    P = Bool("P")
    T = Bool("T")
    with Program(strict=False) as prog:
        with rung(A):
            out(P)
        with rung(B):
            with branch(P):
                out(T)
            out(P)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "B, A"


def test_trunk_contact_keeps_its_first_solved_value() -> None:
    """A branch's inherited trunk contact keeps the value it was solved with when the scan
    entered the rung, even after an earlier branch rewrote it.  Only the branch's own
    contacts see that write."""
    A = Bool("A")
    C = Bool("C")
    D = Bool("D")
    Q = Bool("Q")
    T = Bool("T")
    with Program(strict=False) as prog:
        with rung(A):
            out(Q)
        with rung(Q):
            with branch(C):
                out(Q)
            with branch(D):
                out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "A, D"
    for a, c, d in itertools.product([False, True], repeat=3):
        plc = PLC(prog)
        plc.patch({"A": a, "C": c, "D": d})
        plc.step()
        assert plc.current_state.tags["T"] is (a and d)


def test_branches_of_different_parents_do_not_factor() -> None:
    """Writers at the same depth under different parent branches inherit different contacts.
    So they OR whole paths instead of sharing one parent."""
    G = Bool("G")
    X = Bool("X")
    Y = Bool("Y")
    Q = Bool("Q")
    R = Bool("R")
    U = Bool("U")
    with Program() as prog:
        with rung(G):
            with branch(X):
                with branch(Q):
                    latch(U)
            with branch(Y):
                with branch(R):
                    latch(U)

    forms = simplified_forms(prog)
    assert render(forms["U"].expr) == "Or(And(G, X, Q), And(G, Y, R))"


def test_and_or_combined() -> None:
    """A rung condition and an Or contact together give the topology A, Or(B, C)."""
    A = Bool("A")
    B = Bool("B")
    C = Bool("C")
    P = Bool("P")
    T = Bool("T")
    with Program() as prog:
        with rung(AnyOf(B, C)):
            out(P)
        with rung(A, P):
            out(T)

    forms = simplified_forms(prog)
    result = render(forms["T"].expr)
    assert result == "A, Or(B, C)"


def test_unconditional_rung() -> None:
    T = Bool("T")
    with Program() as prog:
        with rung():
            out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "True"


def test_negation_normally_closed() -> None:
    A = Bool("A")
    T = Bool("T")
    with Program() as prog:
        with rung(~A):
            out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "~A"


def test_negation_resolves_through_pivot() -> None:
    """~P where P = A should resolve to ~A."""
    A = Bool("A")
    P = Bool("P")
    T = Bool("T")
    with Program() as prog:
        with rung(A):
            out(P)
        with rung(~P):
            out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "~A"


def test_comparison_condition() -> None:
    Count = Int("Count")
    T = Bool("T")
    with Program() as prog:
        with rung(Count > 0):
            out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "Count > 0"


# ---------------------------------------------------------------------------
# Edge conditions (not resolvable as pivots)
# ---------------------------------------------------------------------------


def test_rising_edge() -> None:
    from pyrung.core import rise

    A = Bool("A")
    T = Bool("T")
    with Program() as prog:
        with rung(rise(A)):
            out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "rise(A)"


# ---------------------------------------------------------------------------
# Cycle detection (seal-in)
# ---------------------------------------------------------------------------


def test_seal_in_does_not_infinite_loop() -> None:
    Start = Bool("Start")
    SealIn = Bool("SealIn")
    Running = Bool("Running")
    T = Bool("T")
    with Program() as prog:
        with rung(AnyOf(Start, SealIn)):
            out(Running)
        with rung(Running):
            out(SealIn)
        with rung(Running):
            out(T)

    forms = simplified_forms(prog)
    assert "T" in forms
    result = render(forms["T"].expr)
    assert "Start" in result or "SealIn" in result


# ---------------------------------------------------------------------------
# Simplification rules
# ---------------------------------------------------------------------------


def test_simplify_flatten() -> None:
    a = Atom("A", "xic")
    b = Atom("B", "xic")
    c = Atom("C", "xic")
    expr = And((And((a, b)), c))
    result = simplify(expr)
    assert result == And((a, b, c))


def test_simplify_dedup() -> None:
    a = Atom("A", "xic")
    expr = And((a, a))
    result = simplify(expr)
    assert result == a


def test_simplify_identity_and() -> None:
    a = Atom("A", "xic")
    expr = And((Const(True), a))
    result = simplify(expr)
    assert result == a


def test_simplify_identity_or() -> None:
    a = Atom("A", "xic")
    expr = ExprOr((Const(False), a))
    result = simplify(expr)
    assert result == a


def test_simplify_annihilation_and() -> None:
    a = Atom("A", "xic")
    expr = And((Const(False), a))
    assert simplify(expr) == Const(False)


def test_simplify_annihilation_or() -> None:
    a = Atom("A", "xic")
    expr = ExprOr((Const(True), a))
    assert simplify(expr) == Const(True)


def test_simplify_absorption() -> None:
    a = Atom("A", "xic")
    b = Atom("B", "xic")
    # Or(A, And(A, B)) → A
    expr = ExprOr((a, And((a, b))))
    result = simplify(expr)
    assert result == a


# ---------------------------------------------------------------------------
# Multiple writers (last rung wins)
# ---------------------------------------------------------------------------


def test_latch_reset_pivot_not_resolved() -> None:
    """Pivots written by latch/reset are stateful — left as atoms."""
    Start = Bool("Start")
    Stop = Bool("Stop")
    Running = Bool("Running")
    T = Bool("T")
    with Program() as prog:
        with rung(Start):
            latch(Running)
        with rung(Stop):
            reset(Running)
        with rung(Running):
            out(T)

    forms = simplified_forms(prog)
    result = render(forms["T"].expr)
    assert result == "Running"
    assert forms["T"].pivot_count == 0


def test_last_writer_wins() -> None:
    A = Bool("A")
    B = Bool("B")
    T = Bool("T")
    with Program() as prog:
        with rung(A):
            out(T)
        with rung(B):
            out(T)

    forms = simplified_forms(prog)
    assert render(forms["T"].expr) == "B"


def test_an_unconditional_reset_below_a_coil_turns_it_off() -> None:
    A = Bool("A")
    Y = Bool("Y")
    with Program(strict=False) as prog:
        with rung(A):
            out(Y)
        with rung():
            reset(Y)

    assert str(simplified_forms(prog)["Y"]) == "Y = False"
    plc = PLC(prog)
    plc.patch({"A": True})
    plc.step()
    assert plc.current_state.tags["Y"] is False


def test_a_reset_is_in_the_form_of_a_latched_tag() -> None:
    Start = Bool("Start")
    Stop = Bool("Stop")
    Y = Bool("Y")
    with Program(strict=False) as prog:
        with rung(Start):
            latch(Y)
        with rung(Stop):
            reset(Y)

    assert str(simplified_forms(prog)["Y"]) == "Y = Start, ~Stop"


def test_reset_only_terminal_is_false() -> None:
    """A tag that is only ever reset is never driven True → False."""
    Stop = Bool("Stop")
    Y = Bool("Y")
    with Program() as prog:
        with rung(Stop):
            reset(Y)

    forms = simplified_forms(prog)
    assert render(forms["Y"].expr) == "False"


# ---------------------------------------------------------------------------
# Subroutine call guards (cross-scope writers)
# ---------------------------------------------------------------------------


def test_subroutine_writer_carries_call_guard() -> None:
    """A writer in a conditionally-called subroutine ANDs in its call guard."""
    Mode = Int("Mode")
    Src = Bool("Src")
    Y = Bool("Y")

    @subroutine("sg_set_out")
    def sg_set_out() -> None:
        with rung(Src):
            out(Y)

    with Program() as prog:
        with rung(Mode == 1):
            call(sg_set_out)

    forms = simplified_forms(prog)
    assert render(forms["Y"].expr) == "Mode == 1, Src"


def test_unconditional_call_adds_no_guard() -> None:
    """An unconditionally-called subroutine contributes no extra guard."""
    Src = Bool("Src")
    Y = Bool("Y")

    @subroutine("sg_uncond")
    def sg_uncond() -> None:
        with rung(Src):
            out(Y)

    with Program() as prog:
        with rung():
            call(sg_uncond)

    forms = simplified_forms(prog)
    assert render(forms["Y"].expr) == "Src"


def test_mutually_exclusive_subroutine_writers_or_not_dropped() -> None:
    """Out in two mode-gated subs + reset in a disable sub: OR the mode-guarded
    drivers (no last-write-wins drop), reset excluded.  This is the physical-
    output pattern that previously collapsed to ``True``."""
    Mode = Int("Mode")
    Src = Bool("Src")
    Y = Bool("Y")

    @subroutine("sg_prod")
    def sg_prod() -> None:
        with rung(Src):
            out(Y)

    @subroutine("sg_manual")
    def sg_manual() -> None:
        with rung(Src):
            out(Y)

    @subroutine("sg_disable")
    def sg_disable() -> None:
        with rung():
            reset(Y)

    with Program() as prog:
        with rung(Mode == 1):
            call(sg_prod)
        with rung(Mode == 3):
            call(sg_manual)
        with rung(Mode == 0):
            call(sg_disable)

    forms = simplified_forms(prog)
    result = render(forms["Y"].expr)
    assert "Mode == 1" in result  # Production scope kept
    assert "Mode == 3" in result  # Manual scope kept (not last-write-wins dropped)
    assert "Src" in result
    assert "Mode == 0" not in result  # it is off already in the scans that reset it


def _two_writers(call_first: bool = False) -> Program:
    Manual, Mode, Auto = Bool("Manual"), Bool("Mode"), Bool("Auto")
    Y, Z = Bool("Y"), Bool("Z")
    with Program(strict=False) as prog:
        if call_first:
            with rung(Mode):
                call("auto")
        with rung(Manual):
            out(Y)
        if not call_first:
            with rung(Mode):
                call("auto")
        with rung(Y):
            out(Z)
        with subroutine("auto"):
            with rung(Auto):
                out(Y)
    return prog


def test_a_subroutine_writes_where_the_call_is() -> None:
    prog = _two_writers()
    form = simplified_forms(prog)["Z"]
    assert str(form) == "Z = Or(And(Mode, Auto), And(~Mode, Manual))"
    for manual, mode, auto in itertools.product([False, True], repeat=3):
        plc = PLC(prog)
        plc.patch({"Manual": manual, "Mode": mode, "Auto": auto})
        plc.step()
        assert plc.current_state.tags["Z"] is (auto if mode else manual)

    # The coil in main is below this call, so it decides.
    assert str(simplified_forms(_two_writers(call_first=True))["Z"]) == "Z = Manual"


def test_an_early_return_skips_the_coils_below_it() -> None:
    Mode, Fault, A, Y = Bool("Mode"), Bool("Fault"), Bool("A"), Bool("Y")
    with Program(strict=False) as prog:
        with rung(Mode):
            call("work")
        with subroutine("work"):
            with rung(Fault):
                return_early()
            with rung(A):
                out(Y)

    assert str(simplified_forms(prog)["Y"]) == "Y = Mode, ~Fault, A"


# ---------------------------------------------------------------------------
# A tag that some rung writes stays in the form
# ---------------------------------------------------------------------------


def test_a_contact_above_the_coil_reads_the_last_scan() -> None:
    A, P, T = Bool("A"), Bool("P"), Bool("T")
    with Program() as prog:
        with rung(P):
            out(T)
        with rung(A):
            out(P)

    # In the first scan with A on, T stays off.
    assert str(simplified_forms(prog)["T"]) == "T = P"


def test_a_form_never_uses_two_values_of_one_tag() -> None:
    """The form keeps First and Second, because Step can change between their rungs."""
    Step, Next = Int("Step"), Bool("Next")
    First, Second, Valve = Bool("First"), Bool("Second"), Bool("Valve")
    with Program() as prog:
        with rung(Step == 1):
            out(First)
        with rung(Step == 1, Next):
            copy(2, Step)
        with rung(Step == 2):
            out(Second)
        with rung(AnyOf(First, Second)):
            out(Valve)

    assert str(simplified_forms(prog)["Valve"]) == "Valve = Or(First, Second)"


# ---------------------------------------------------------------------------
# No form
# ---------------------------------------------------------------------------


def _reason(body: Callable[[Bool, Bool], None], tag: str = "T") -> str:
    """Return what the form of *tag* says, for a program with *body* over ``A`` and ``T``."""
    with Program(strict=False) as prog:
        body(Bool("A"), Bool("T"))
    form = simplified_forms(prog)[tag]
    assert form.expr is None
    with pytest.raises(ValueError, match="has no simplified form"):
        _ = form.permissives
    return str(form)


def test_no_form_for_a_number() -> None:
    def body(A: Bool, T: Bool) -> None:
        with rung(A):
            copy(5, Int("Speed"))

    text = "Speed has no simplified form. Its type is Int, and only a Bool has a form."
    assert _reason(body, "Speed") == text


def test_no_form_for_a_bit_that_no_coil_writes() -> None:
    def body(A: Bool, T: Bool) -> None:
        with rung(A):
            copy(A, T)

    assert _reason(body) == "T has no simplified form. copy() writes it in main rung 1."


def test_no_form_for_a_bit_written_in_a_loop() -> None:
    def body(A: Bool, T: Bool) -> None:
        with rung():
            with forloop(3):
                with rung(A):
                    out(T)

    assert _reason(body) == "T has no simplified form. A forloop() in main rung 1 writes it."


def test_no_form_with_a_pointer_in_a_condition() -> None:
    DS, Ptr = Block("DS", TagType.INT, 1, 5), Int("Ptr")

    def body(A: Bool, T: Bool) -> None:
        with rung(A, DS[Ptr] == 5):
            out(T)

    text = "T has no simplified form. A form can't show the condition DS[Ptr] == 5 in main rung 1."
    assert _reason(body) == text


def test_no_form_when_the_rungs_read_two_values_of_one_tag() -> None:
    Step = Int("Step")

    def body(A: Bool, T: Bool) -> None:
        with rung(Step == 1):
            latch(T)
            copy(2, Step)
        with rung(Step == 2):
            reset(T)

    assert _reason(body) == (
        "T has no simplified form. It depends on Step at two points of the scan, and a rung "
        "can write Step between them."
    )


def test_no_form_with_a_pointer_on_the_right_of_a_compare() -> None:
    DS, Ptr, X, Seen = Block("DS", TagType.INT, 1, 2000), Int("Ptr"), Int("X"), Bool("Seen")

    def body(A: Bool, T: Bool) -> None:
        with rung(X == DS[Ptr]):
            out(Seen)
        with rung():
            copy(7, DS[2])
        with rung(Seen, X != DS[Ptr]):
            out(T)

    text = "T has no simplified form. A form can't show the condition X != DS[Ptr] in main rung 3."
    assert _reason(body) == text


def test_no_form_for_a_bit_that_a_pointer_can_reach() -> None:
    """No rung writes Ptr, but a patch can aim it at C5."""
    C, Ptr = Block("C", TagType.BOOL, 1, 2000), Int("Ptr")

    def body(A: Bool, T: Bool) -> None:
        with rung(A):
            out(C[5])
        with rung():
            copy(1, C[Ptr])

    assert _reason(body, "C5") == "C5 has no simplified form. copy() writes it in main rung 2."


@pytest.mark.parametrize("through_a_coil", [False, True])
def test_no_form_for_what_a_box_writes_while_its_rung_is_off(through_a_coil: bool) -> None:
    A, B, Never = Bool("A"), Bool("B"), Bool("Never")
    Bits, Down = Block("Bits", TagType.BOOL, 1, 4), Counter("Down")
    with Program(strict=False) as prog:
        with rung(A):
            latch(Bits[1])
        with rung(A, ~A):
            out(Never)
        for box in ("counter", "shift"):
            with rung(*([Never] if through_a_coil else [A, ~A])):
                if box == "counter":
                    count_down(Down, 5).reset(Bool("C"))
                else:
                    shift(Bits.select(1, 4)).clock(Bool("C")).reset(B)

    forms = simplified_forms(prog)
    done, first = Down.Done.name, Bits[1].name
    assert str(forms[done]) == (
        f"{done} has no simplified form. count_down() writes it in main rung 3."
    )
    assert str(forms[first]) == f"{first} has no simplified form. shift() writes it in main rung 4."
    plc = PLC(prog)
    plc.patch({"A": True, "B": True})
    plc.step()
    assert plc.current_state.tags[done] is True
    assert plc.current_state.tags[first] is False


def test_a_box_in_a_subroutine_that_never_runs_writes_nothing() -> None:
    A, Down = Bool("A"), Counter("Down")
    with Program(strict=False) as prog:
        with rung(A, ~A):
            call("never")
        with subroutine("never", strict=False):
            with rung(A):
                count_down(Down, 5).reset(Bool("C"))

    done = Down.Done.name
    assert str(simplified_forms(prog)[done]) == f"{done} = False"


def test_no_form_with_a_randint() -> None:
    """Each randint() draws its own number, so two of them can't share a name in a form."""

    def body(A: Bool, T: Bool) -> None:
        with rung(Int("N") == randint(1, 6)):
            out(T)

    assert _reason(body).startswith(
        "T has no simplified form. A form can't show the condition N =="
    )


def test_a_pointer_write_leaves_the_other_forms() -> None:
    DS, Ptr = Block("DS", TagType.INT, 1, 3000), Int("Ptr")

    def body(A: Bool, T: Bool) -> None:
        with rung(A):
            out(T)
        with rung(A):
            copy(1, DS[Ptr + 1])

    assert _reason(body, "DS1") == "DS1 has no simplified form. copy() writes it in main rung 2."
    with Program(strict=False) as prog:
        body(Bool("A"), Bool("T"))
    assert str(simplified_forms(prog)["T"]) == "T = A"


def _chain(count: int) -> None:
    """Each coil reads the one above, so the form of the last one grows with *count*."""
    for i in range(1, count):
        with rung(AnyOf(Bool(f"P{i - 1}"), Bool(f"M{i}")), Bool(f"I{i}")):
            out(Bool(f"P{i}"))
    with rung(Bool(f"P{count - 1}")):
        out(Bool("End"))


def _latches(count: int) -> None:
    for i in range(count):
        with rung(Bool(f"Fault{i}")):
            latch(Bool("Alarm"))


def _calls(count: int) -> None:
    for i in range(count):
        with rung(Bool(f"Call{i}")):
            call(f"station{i}")
        with subroutine(f"station{i}", strict=False):
            with rung(Bool(f"I{i}")):
                out(Bool("Motor"))


def _nested_calls(count: int) -> None:
    """Each subroutine calls the next one twice, so the scan runs the last one 2**count times."""
    for i in range(count):
        with subroutine(f"level{i}", strict=False):
            for side in "ab":
                with rung(Bool(f"Go{i}{side}")):
                    call(f"level{i + 1}")
    with subroutine(f"level{count}", strict=False):
        with rung(Bool("In")):
            latch(Bool("Deep"))
    with rung(Bool("Go")):
        call("level0")


def test_a_skipped_call_counts_the_fault_flags_it_can_set() -> None:
    fault = system.fault.division_error
    with Program(strict=False) as prog:
        _nested_calls(11)
        with subroutine("work"):
            with rung():
                ladder_math(10 / Int("Zero"), Int("Res"))
        with rung(~fault):
            latch(Bool("T"))
        with rung():
            call("work")
        with rung(~fault):
            reset(Bool("T"))

    assert prog.simplified()["T"].expr is None


@pytest.mark.parametrize(
    ("body", "count", "tag", "text"),
    [
        (_chain, 600, "End", "End = P599"),
        (_latches, 500, "Alarm", "Alarm has no simplified form. It is too long to show."),
        (_calls, 260, "Motor", "Motor has no simplified form. It is too long to show."),
        (
            _nested_calls,
            11,
            "Deep",
            "Deep has no simplified form. "
            "The program calls its subroutines too many times to work it out.",
        ),
    ],
)
def test_a_long_form_is_not_shown_and_leaves_the_others(
    body: Callable[[int], None], count: int, tag: str, text: str
) -> None:
    with Program(strict=False) as prog:
        with rung(Bool("B")):
            out(Bool("Above"))
        body(count)
        with rung(Bool("A")):
            out(Bool("T"))

    forms = simplified_forms(prog)
    assert str(forms[tag]) == text
    assert str(forms["Above"]) == "Above = B"
    assert str(forms["T"]) == "T = A"


def test_a_coil_below_the_other_writers_still_gives_a_form() -> None:
    A, B, T = Bool("A"), Bool("B"), Bool("T")
    with Program(strict=False) as prog:
        with rung():
            copy(A, T)
        with rung(B):
            out(T)

    assert str(simplified_forms(prog)["T"]) == "T = B"


def test_an_enable_bit_follows_the_rung_of_its_timer() -> None:
    A, Wait = Bool("A"), Timer("Wait")
    with Program() as prog:
        with rung(A):
            on_delay(Wait, 100)

    forms = simplified_forms(prog)
    assert str(forms["Wait_EN"]) == "Wait_EN = A"
    assert forms["Wait_Done"].reason == "on_delay() writes it in main rung 1."


def test_the_negation_of_an_edge_and_of_a_number() -> None:
    A, N, P, Q = Bool("A"), Int("N"), Bool("P"), Bool("Q")
    X, Y = Bool("X"), Bool("Y")
    with Program() as prog:
        with rung(rise(A)):
            out(P)
        with rung(N):
            out(Q)
        with rung(~P):
            out(X)
        with rung(~Q):
            out(Y)

    forms = simplified_forms(prog)
    assert str(forms["X"]) == "X = ~rise(A)"
    assert str(forms["Y"]) == "Y = N == 0"


def test_the_negation_of_an_order_compare() -> None:
    """NaN is not under 5.0 and not at or over 5.0, so a Real keeps the compare."""
    Level, Count = Real("Level"), Int("Count")
    P, Q, X, Y, Z = Bool("P"), Bool("Q"), Bool("X"), Bool("Y"), Bool("Z")
    with Program() as prog:
        with rung(Level < 5.0):
            out(P)
        with rung(Count < 5):
            out(Q)
        with rung(~P):
            out(X)
        with rung(~Q):
            out(Y)
        with rung(P):
            latch(Z)
        with rung(Level < 5.0):
            reset(Z)

    forms = simplified_forms(prog)
    assert str(forms["X"]) == "X = ~(Level < 5.0)"
    assert str(forms["Y"]) == "Y = Count >= 5"
    assert str(forms["Z"]) == "Z = False"
    plc = PLC(prog)
    plc.patch({"Level": math.nan})
    plc.step()
    assert plc.current_state.tags["X"] is True


def test_a_form_leaves_out_what_adds_nothing() -> None:
    A, B = Bool("A"), Bool("B")
    with Program(strict=False) as prog:
        with rung(A, ~A):
            out(Bool("Never"))
        with rung(AnyOf(A, AllOf(~A, B))):
            out(Bool("Either"))

    forms = simplified_forms(prog)
    assert str(forms["Never"]) == "Never = False"
    assert str(forms["Either"]) == "Either = Or(A, B)"


def test_a_form_shows_an_operand_as_the_program_writes_it() -> None:
    with Program() as prog:
        with rung(Int("X") == Int("N") + 1, Char("Key") == "A"):
            out(Bool("T"))

    assert str(simplified_forms(prog)["T"]) == "T = X == (N + 1), Key == 'A'"


# ---------------------------------------------------------------------------
# Integration
# ---------------------------------------------------------------------------


def test_terminal_form_str() -> None:
    A = Bool("A")
    T = Bool("T")
    with Program() as prog:
        with rung(A):
            out(T)

    forms = simplified_forms(prog)
    assert str(forms["T"]) == "T = A"


def test_program_simplified_method() -> None:
    A = Bool("A")
    T = Bool("T")
    with Program() as prog:
        with rung(A):
            out(T)

    forms = prog.simplified()
    assert isinstance(forms["T"], TerminalForm)
    assert render(forms["T"].expr) == "A"


def test_realistic_motor_circuit() -> None:
    """Multi-rung motor circuit: interlock chain + maintenance override."""
    EStop = Bool("EStop")
    RunPermit = Bool("RunPermit")
    StartBtn = Bool("StartBtn")
    Fault = Bool("Fault")
    MaintOverride = Bool("MaintOverride")
    SafetyOK = Bool("SafetyOK")
    Permitted = Bool("Permitted")
    Running = Bool("Running")
    SealIn = Bool("SealIn")
    MotorOut = Bool("MotorOut")

    with Program() as prog:
        with rung(~EStop):
            out(SafetyOK)
        with rung(RunPermit, SafetyOK):
            out(Permitted)
        with rung(Permitted, AnyOf(StartBtn, SealIn)):
            out(Running)
        with rung(Running):
            out(SealIn)
        # Both paths go into one coil through an Or contact.  Two out(MotorOut) would be
        # two coils, and the last one would decide.
        with rung(AnyOf(AllOf(Running, ~Fault), MaintOverride)):
            out(MotorOut)

    forms = simplified_forms(prog)
    result = render(forms["MotorOut"].expr)
    # Both paths should appear
    assert "MaintOverride" in result
    assert "~Fault" in result
    assert "~EStop" in result
    assert "RunPermit" in result


# ---------------------------------------------------------------------------
# TerminalForm.permissives
# ---------------------------------------------------------------------------


class TestTerminalFormPermissives:
    def test_tag_membership_uses_inferred_positive_requirements(self) -> None:
        SafetyOK = Bool("SafetyOK")
        Start = Bool("Start")
        Motor = Bool("Motor")
        with Program(strict=False) as logic:
            with rung(SafetyOK, Start):
                out(Motor)

        assert SafetyOK in logic.simplified()["Motor"].permissives
        assert "Start" in logic.simplified()["Motor"].permissives

    def test_or_keeps_only_requirements_shared_by_every_path(self) -> None:
        SafetyOK = Bool("SafetyOK")
        Start = Bool("Start")
        Jog = Bool("Jog")
        Motor = Bool("Motor")
        with Program(strict=False) as logic:
            with rung(SafetyOK, AnyOf(Start, Jog)):
                out(Motor)

        permissives = logic.simplified()["Motor"].permissives
        assert SafetyOK in permissives
        assert Start not in permissives
        assert Jog not in permissives
        assert repr(permissives) == "{'SafetyOK'}"

    def test_bypass_path_removes_permissive(self) -> None:
        SafetyOK = Bool("SafetyOK")
        Start = Bool("Start")
        MaintenanceOverride = Bool("MaintenanceOverride")
        Motor = Bool("Motor")
        with Program(strict=False) as logic:
            with rung():
                with branch(SafetyOK, Start):
                    out(Motor)
                with branch(MaintenanceOverride):
                    out(Motor)

        assert SafetyOK not in logic.simplified()["Motor"].permissives

    def test_resolves_combinational_permissive_pivot(self) -> None:
        SafetyOK = Bool("SafetyOK")
        GuardClosed = Bool("GuardClosed")
        Ready = Bool("Ready")
        Start = Bool("Start")
        Motor = Bool("Motor")
        with Program(strict=False) as logic:
            with rung(SafetyOK, GuardClosed):
                out(Ready)
            with rung(Ready, Start):
                out(Motor)

        permissives = logic.simplified()["Motor"].permissives
        assert tuple(permissives) == ("GuardClosed", "SafetyOK", "Start")
        assert Ready not in permissives

    def test_negative_contact_is_not_a_positive_permissive(self) -> None:
        SafetyOK = Bool("SafetyOK")
        Fault = Bool("Fault")
        Motor = Bool("Motor")
        with Program(strict=False) as logic:
            with rung(SafetyOK, ~Fault):
                out(Motor)

        permissives = logic.simplified()["Motor"].permissives
        assert SafetyOK in permissives
        assert Fault not in permissives
