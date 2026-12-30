# Conformance Suite

Plain-English cases for PLC semantics. Same case, same ladder, same check -- run in-process, over Modbus against pyrung's soft PLC, or over Modbus against a real CLICK.

A conformance suite in the Modbus sense: the harness observes the implementation **only through registers**. The ladder computes its own answer and writes it into its slot; the harness writes `Cmd`, waits, and reads the slot back. Everything else -- the reset between runs, the handshake that says the reset is done, the documentation -- lives in the ladder too, so any target that runs the ladder and serves its DS registers over Modbus runs the suite unchanged: pyrung's soft PLC, a real CLICK, or the program's generated P1AM-200 code (run on this machine today; on the board later).

The whole suite is **one CLICK program**: a main program that calls one subroutine per group (`Conf_Rungs`, later `Conf_Math`, `Conf_Drum`, ...). Load the full project once; after that, editing a group means pasting its changed rungs (through the ClickNick workspace, see "Running against the real PLC" in `RUNNING.md`) and rerunning that group.

| Run | Where | How | Pacing |
|---|---|---|---|
| In-process | `make test` (unmarked) | `run(group)` on a fixed-step `PLC` | exact scan counts |
| Modbus, local sim | `make test-conformance` (marker `conformance`) | `run_modbus(suite.build())` | wall clock |
| Modbus, real CLICK | `make test-conformance PLC=host[:port]` (or `--conformance-plc`, or env `PYRUNG_CONFORMANCE_PLC`) | `run_modbus(suite.build(), "host:port")` | wall clock |
| Modbus, P1AM-200 code | `make test-conformance TARGET=circuitpy` (or `--conformance-target`, or env `PYRUNG_CONFORMANCE_TARGET`) | `run_modbus(suite.build(), sim=CircuitPySim)` | wall clock |
| Guarded loop | `make test` (unmarked), `test_loop_corpus*.py` | every case's program by `run_for()`/`run_until()` against a stepped twin, `expect` judged (`PYRUNG_LOOP_CORPUS_DEEP=1` for every drill) | exact scan counts |

Add `GROUP=name[,name...]` (or `--conformance-group`, or env `PYRUNG_CONFORMANCE_GROUP`) to run some groups only. `CASES=` runs a project of picked cases instead ("Picked cases in main" in `RUNNING.md`). The Modbus runs share every line of client code; only the endpoint differs. `-rP` prints the report: one line per case (`PASS`/`XFAIL`/`FAIL`/`SKIP`/`STALE`, `[confirmed]`/`[unconfirmed]`, the pending step and the probe question; a `FAIL` or `XFAIL` line is followed by what the case read) and totals.

## Other files

- `HARNESS.md`: read it before you change the runner, the wire protocol, the soft PLC or the P1AM-200 target.
- `RUNNING.md`: read it before you add a group, add a case to a part with memory of its own (`manifest_apart.toml`, `OWNED_APART`), export the suite, run `make conformance-workspace`, or run the suite on a real CLICK.
- `CHECKLIST.md`: search it before you add a case, to see which cases already cover a rule.

## Before you run anything against a real CLICK

`RUNNING.md` has the details.

- **Part `modbus_raw` writes outside its own memory.** It writes X and C coils and sets the PLC's date. Never run it on a CLICK whose memory matters. When that part is loaded, a plain `make test-conformance PLC=...` runs it.
- `PYRUNG_CONFORMANCE_OUTPUTS=1` lets `modbus_raw` turn on Y outputs. `PYRUNG_CONFORMANCE_STOP=1` lets it stop the PLC.
- **Run `boot_read` with `GROUP=boot_read`.** Without it, the run also runs `rtc_set`, which moves the PLC's clock.
- **`for_signed` (part `follow2_for`) stops the PLC on a 200 ms watchdog.** Raise the watchdog first, and set it back after the run.
- **`past_write` (part `copy`) and `past_clean` (part `follow_values`) write past the DD bank, at DD1531, in a plain run.** `past_clean` overwrites whatever is there. On a CLICK whose memory matters, delete their call rungs from main first.
- `make conformance-workspace WORKSPACE=dir` replaces `src/plc/` in that folder.

## Where things live

A case module lives in the folder of its instruction chapter, following `docs/instructions/`; a group and its slots stay where the manifest puts them, so moving a module moves nothing on a PLC. Shared kit and whole-suite checks (`suite.py`, `memory.py`, `scans.py`, `probe_kit.py`, `drum_rig.py`, `loop_corpus.py`, `test_build.py`, `test_modbus.py`, `test_workspace.py`, `test_tee_twins.py`, `test_loop_corpus*.py`) stay at the top. A new group goes in its chapter's folder, and in the part of that chapter with room.

| Folder | Holds | Part |
|---|---|---|
| `conditions/` | compares across types, TXT = and not-equal | `coils`, `text_flasher` |
| `coils/` | Out and its family, Set, Reset, edges | `coils`, `text_flasher` |
| `timers_counters/` | TON, TOF, RTON, up and down counters, time units | `coils`, `units`, `fixed_scan` |
| `copy/` | Copy, Block copy, Fill, Pack, text conversion | `copy` |
| `math/` | Math, numeric handling, range aggregates, RAND and non-finite stores | `math` |
| `drum_shift_search/` | the three drums, Shift, Search | `drum1`, `drum2`, `drum3` |
| `program_control/` | For, Call, Return, End | `control`, `end_early` |
| `rungs/` | how a rung is solved, paste probes | `control` |
| `system/` | SC and SD points, fault flags, what a boot keeps | `system`, `boot` |

There is no folder for `docs/instructions/communication.md`: no case covers Send or Receive yet (`CHECKLIST.md`).

## What a test is

1. A sentence that says what should be true.
2. A pyrung ladder that proves it by writing the answer into a known slot.
3. A check that reads the slot and compares to what we expected.
4. A reset that puts everything the case touches back the way a fresh PLC has it (see "Reset").

The ladder writes its own answer because Modbus only reads addresses — we can't peek at variables from Python.

```python
group = Group("rungs", [
    case("Memory writes are visible to the next instruction on the same scan",
         ladder=prove_memory_is_immediate, expect={"Result1": 42}),
])

def test_rungs():
    assert_all_passed(run(group))
```

- **Group**: a named set of cases, one per case module (`group = Group(...)`). The name is snake_case; the subroutine is `Conf_<Name>` (`rung_order` -> `Conf_RungOrder`) and slot nicknames start with `<Name>`. CLICK nicknames are at most 24 characters and `<Name><slot>_ErrorCode` must fit, so keep `<Name>` to 12 characters (build fails otherwise). `suite.py` lists every group in `ALL_GROUPS`; a new case module adds its `group` there.
- **Case id**: the stable key of the case's slot in the manifest. It defaults to the ladder function's name without a leading `_` or `prove_` (`prove_source_order` -> `source_order`); pass `id=` to pin it. Renaming the ladder function renames the id, and the build then asks for a manifest entry -- pin `id=` if you rename. To change a case, rewrite it in place (same id, same slot) while its id still names the question it asks; the group goes stale until it is pushed again, as for any edit. When the id no longer fits, or the case asks nothing (no model reads it differently), retire it: drop the case and leave its manifest line, commented `# retired: why`, so the slot is never reused; a replacement takes a new id at the next index.
- **Confirmed**: nobody flips a flag. A run against a real CLICK (`make test-conformance PLC=...`) writes every case that passed to `confirmed.toml` (`group/id`, the hash of the case's own exported rows -- its `Case` comment through its last rung, not the subroutine's closing `return()` rung, so appending a case leaves its hash alone -- the date) and drops every case that failed (`record_confirmations()`). The report marks a case `[confirmed]` while its recorded hash matches the case as it is now, so rewriting a case (sentence, expectation, ladder, slot) leaves it unconfirmed until it passes on a CLICK again, and counts the unconfirmed ones. Commit `confirmed.toml` with the run. An in-process-only case confirmed some other way is entered by hand with `hash = ""`. A case with a field from `probe_kit.between` holds every candidate in its range, so passing answers nothing: it is never confirmed and stays counted as unconfirmed, and a run against a CLICK appends what it read to `readings.toml` instead (`record_readings`), one entry per run, for the reading to be turned into an exact expectation. Commit that too. A plain range asserts something (a value that moves between runs) and confirms as any case does.
- **The expectation is CLICK's.** A case expects what a real CLICK reads, not what pyrung does today. Where pyrung differs, the case says so with `pending=` (next section); where nobody knows yet, it is a probe (`probe=`) expecting the answer pyrung would adopt.
- **Comment**: generated, never written by hand. Each case's first rung carries `Case <group>/<id>`, the sentence, and `Expect: Result1 = 5, Result2 in 1..6` (`case_comment()` in `src/pyrung/conformance/_ladder.py`), so the ladder in CLICK documents itself and Python stays the single source. The comment is part of the exported ladder, so editing a sentence or an expectation changes the group hash: the group reports stale until its rungs are pushed again, and Review Changes shows the comment as a diff.

## Pending and probes

**`pending="S2"`** marks a case whose expectation (CLICK's) pyrung does not meet yet. The tag names the fix step that will close the gap (`PENDING_STEPS` in `src/pyrung/conformance/_case.py`).

- `S2`: counters count edges.
- `S3`: per-contact edge memory.
- `DRUM`: drum ordering.
- `INF`: REAL overflow stores +/-Inf.
- `TEXT`: text, pack, NUL and search-cursor fixes.
- `SYS`: the fault-flag model. The flags carry from scan to scan. Every Math the scan reaches clears SC40, SC43, SC44 and SC46 as it starts. A Copy-family instruction clears SC43 and SC44 when it runs.
- `MATH`: Math results CLICK stores differently (RAND with equal bounds, past an Int or from a Real, non-finite function results).
- `SC43`: which stores raise SC43 (a clamping Copy, a Math that wraps, a Copy of +/-Inf into an integer, but not a Copy of NaN).
- `F32`: REAL stores and compares at float32 (`real_bits/underflow`, `real_bits/float32_equality`), and writes a Real's float32 digits into a TXT (`real_text/six_digits_first`, `real_text/six_digits_past`).
- `PASTBANK`: a Copy through a pointer past a bank writes to memory (pyrung has none and drops the write). `past_clean` reads SC43 and SC44 off after the write, as pyrung does (the flag side is `SYS`).

No case carries `DRUM`, `MATH`, `SC43` or `SYS` now, and the `faults` `TEXT` case is met.

- On pyrung's own targets (in-process `run()`, the local sim, `TARGET=circuitpy`) a pending case is a **strict xfail**: it passes, reported `XFAIL` with what pyrung read, only if no run meets its expectation and its reset is clean (a leak still fails it). Once pyrung starts meeting the expectation, the case fails with "remove pending=": the fixer of that step deletes the marker in the same commit, so `grep 'pending="S2"'` lists exactly what a step must flip.
- Against a real CLICK (`PLC=`) the expectation is judged as for any case. `run_modbus(pending=None)` decides by endpoint: an endpoint means a CLICK; pass `local=True` for a local target served on an endpoint of its own (`test_suite_repeats_without_restarting`).
- `pending` is not part of the exported ladder or the case comment, so removing it changes no group hash.
- To mark a difference on one target only, give the case `pending_on={"circuitpy": "why"}` (or `"pyrung"`). It is a strict xfail on that target and is judged as usual on every other one.

**`probe="..."`** marks a case that asks an open hardware question, in a few words for the report. Its expectation is the answer pyrung would adopt (and, where pyrung reads something else, the case is also `pending`). Its module docstring lists every candidate answer and what each reads, so a probe that fails on a CLICK is an answer, not a bug: change the expectation to what the CLICK read and say which answer it was; the next CLICK run confirms it.

## Tee-drawn twins

A CLICK pin can run from the rail with its contacts, or tee off the box's input wire after contacts it shares with the enable (CLICK refuses a box whose pins start from different places, error C000A "All inputs of the box instruction must originate from the same branch": all pins from the rail, or all teed off one node, never a mix; hardware-confirmed on the counter twin). pyrung's exporter always writes the first. A case with `tee=TeeSpec(box, pins, after)` is the tee-drawn twin of a rail-drawn case: it runs the same pyrung rungs on every target (its pins hold the shared contacts too, as `And(shared..., own)`), and the CLICK export (`ConformanceProgram.export()`, so the part export and the workspace) redraws the named pins, which must be the first pin rows under the box row, as tees after the first `after` contacts of the box row; the pins named must be every pin of the box (`draw_tees` raises naming C000A when one stays on the rail), so a pin's own condition must start with the shared contacts (the counter twin's reset adds a never-true contact for that). `export(drawn=False)` writes the rail drawing. The group and case hashes are taken from the drawn rows. `test_tee_twins.py` pins what the redraw touches and that the importer reads the drawing back as the rail drawing, so what the twin runs in-process is what the drawing imports to. A twin with no contact in front of its own (`TeeSpec(..., after=0, bare=True)`, `cont_box/box_tee_without_trunk`) keeps the rail drawing. CLICK's syntax check redraws a tee off a bare wire (`R,-,T` over `,,-`) as pins from the rail. In ClickNick, Review Changes lists a twin's rungs as changed against the rail source, since pyrung source cannot draw a tee.

## Typed formulas

pyrung's exporter brackets every operation of a `math()`, so a CLICK that runs the export never chooses an order. A case that asks about CLICK's order passes `formulas=`, one CLICK formula for each `math()` of the case, in rung order. The CLICK export (`ConformanceProgram.export()`, and the group hash) writes each formula in place of the bracketed one. Every other target runs the case's pyrung rungs as before. The build refuses a typed formula whose parse differs from the parse of the formula that the export writes for the case's `math()`. So the PLC runs the same operations as the in-process case (`test_typed_formulas.py`). Group `math_order` (`test_math_order.py`) uses it.

## One-shot pattern

Every test ladder gates on `slot.Cmd != 0, slot.Fired == 0` and sets `copy(1, slot.Fired)` in its last rung. This ensures instructions fire exactly once:

- Scans with `Cmd = 0`: the case's reset rung runs (see "Reset"), nothing fires.
- Scan 1 (after Cmd patched to 1): `Cmd != 0` and `Fired == 0`, logic fires, `Fired` set to 1.
- Scan 2+: `Fired != 0`, logic skipped.

For multi-rung tests, put `copy(1, slot.Fired)` in the last rung. Earlier rungs still see `Fired == 0` on the firing scan because rung N+1 sees rung N's writes.

The runner verifies `Fired` went up — a test that never fires is a failure even if values match defaults.

## Multi-scan tests

For tests that observe behavior over time (timers, counters), use `oneshot=True` on setup instructions and regular `copy` on observation instructions. `Fired` stays a boolean.

```python
def prove_ton_resets(slot):
    with rung(slot.Cmd != 0):
        copy(1, slot.Scratch, oneshot=True)   # setup fires once
        on_delay(timer, preset=100)
        copy(timer.Acc, slot.Result1)         # always updates
        copy(timer.Done, slot.Result2)        # always updates
        copy(1, slot.Fired, oneshot=True)
```

Setup copies fire on the first scan the rung is true, then stop. Observation copies keep overwriting Results every scan — the last read wins by the time the harness checks. Over Modbus the harness reads twice, so a Result that is still moving (`timer.Acc` above) needs a `range` expectation; see Expectations.

## Scan-paced tests

A case about how a bit moves from scan to scan (coils, edges, one-shots) counts its own scans, with the helpers in `tests/conformance/scans.py`. `count_scans(slot)` makes `Scratch` the number of the scan in progress; the rungs under test key on it (`slot.Scratch >= 3, slot.Scratch <= 5`); `trace(slot, bit)` records how many scans a bit was on and its first and last scan, `edges(rise(bit), slot, count, at)` how often an edge contact passed power and when; `done(slot)` raises `Fired` once the window is recorded, not on the first scan. Nothing moves after the harness sees `Fired`, so every expectation is an exact int, in-process and on the wire, however late the scans come. `test_coils.py` is the example.

An edge contact goes first on its rung (`edges()` puts it there), on the rail, so the case does not also ask whether an edge contact behind an open contact tracks its bit. That is a question of its own.

## Timer-paced tests

A timer case must not depend on one scan length. The same case runs on a CLICK with scans of about 1 ms, in-process with scans of 10 ms, and on the soft PLC with scans of 10 to 40 ms. Each part does assume a longest scan, 50 ms for most parts (see "Scan-time limit" in `HARNESS.md`).

- A case that must catch a certain time advances its steps on the timer's own `Acc` and `Done` (`Acc >= X`, `Acc < Y`). It does not use a scan count or a window of an ms clock.
- Keep each preset well above 40 ms. One scan of the soft PLC can be that long.
- Use a ms timer (TON) for the deadline of a wait, not a sum of SD10.
- Part `fixed_scan` is the exception, because its cases ask about the scan itself.

A case that waits for a timer to reach a threshold would wait forever under a model that never gets there. `scans.deadline(slot, timer, limit_ms)` gives the wait a deadline. Its first rung runs *timer*, a TON the case owns, while `Cmd` is on. Once the TON is done, its second rung writes `TIMED_OUT` (200) plus the step in `Scratch` to `Fired`, and the same value to `Scratch`. The harness then fails the case with the note `timed out at step N`. A case that already times itself on a TON of its own calls `scans.time_out(slot, clock >= limit)` instead (`for_more/timers_at_limits`). Set the limit to about 3 times what the case takes, and well under the harness's 10 s wait for `Fired`. With `steps=False` it leaves `Scratch` alone, for a case whose `Scratch` counts scans. A deadline changes no Result a right model reads. A case that waits on a clock, or on a TD inside its preset, needs none.

## Checking a case checks something

Before a case lands, change each of its expected values by one and check that the case fails, and remove its `init` (if it has one) and check that the leak check complains. A case that still passes asserts nothing. For a `pending` case, do it against what pyrung reads: pin the expectation to pyrung's reading (it must pass), then move each value by one (each must fail); and check that CLICK's expectation differs from pyrung's reading. A case whose answer could differ on a CLICK should be able to tell the two apart: say in the module docstring which case shows which model, and what the other model would read.

One Out to a bit. A second Out rung writes the bit off whenever its own rung is false, however exclusive the two rungs look (`Scratch == 5`, `Scratch == 8`), so the first never shows, and pyrung and a CLICK agree on it, so no reading fails. A bit on over several scans takes one rung (`Or(...)`). `test_build.py` refuses two Outs, drums or other always-writing instructions on one bit, except in `DOUBLE_WRITERS_ON_PURPOSE`; CLICK's own warning is C1001.

## Reset

`Cmd = 0` resets the case; `Cmd != 0` runs it. Every case's first rung is emitted by the framework (`emit_case()`), is true every scan while `Cmd == 0`, and does three things in order:

1. `fill(0, <the whole slot>)` -- one instruction, `fill(0, DS111..DS119)` for `rungs` slot 1. This also zeroes `Cmd` (already 0) and `Ready`.
2. The case's `init(slot)`, if it has one: instructions that put the case's own state back.
3. `copy(1, slot.Ready)`. A case with `ready=` raises `Ready` in a second rung instead, `rung(slot.Cmd == 0, *ready(slot))`, so `Ready` is 1 at the end of a scan only once those conditions hold.

After the zero write, the harness waits for SD9 to move on two scans. Only then does it trust `Ready = 1` with `Cmd = 0` and `Fired = 0`. A read just after a write can return a scan from before it.

Reset with the instructions' own semantics, not by poking registers an instruction owns:

- **Timers** (TON, Out coils): the case's rungs are gated on `Cmd != 0`, so the rung goes false and the instruction resets itself. A debounce coil turns off only once its off side times out: `ready=lambda slot: ~c[1811]`. A timed coil's TD and a debounce's on-side TD are kept after the rung falls, so `keep` them; the next edge starts each from 0.
- **Counters, RTON, drums, shift registers**: tie the reset input to the reset, `count_up(ct, 100).reset(slot.Cmd == 0)`, `time_event_drum(...).reset(slot.Cmd == 0)`.
- **Latched or toggled bits, and bits driven from inside a loop**: `reset(c[1801])` in `init`.
- **Staged registers** (a case's raw DS/DD/DF/DH): `fill(0, ds.select(4401, 4402))` or `copy(0, df[1])` in `init`.
- **A flasher's TDs** only freeze with its rung false, so `keep` them. The restart clears both, so a reading does not depend on where the last run stopped (`flasher_td/frozen_off_td_at_lowered_preset`). A case must also zero a dark flasher's TDs in its `init`, since a flasher with a preset of 0 or below leaves them where they stand (`flash_zero`, 2026-11-12).
- **Edge history and one-shots** need nothing: they rearm on the scans the rung is false. Not inside a loop whose For rung is false: CLICK skips that body, so nothing in it rearms (`loop/body_oneshot_holds_while_for_false`).

**A reset must not depend on an open probe.** If what CLICK does is the question a case asks, the reset cannot rely on pyrung's answer. F2 (a false For rung skips its body) is why the `loop` edge, timer, counter and one-shot cases keep their For rung true and gate a body rung instead, so their resets are scanned.

**`keep=`** names tags the reset leaves alone on purpose. Two kinds:

- An accumulator that keeps running while the case is idle, so it never matches a fresh PLC. A debounce coil's off-side TD, in a case that ends with the coil on, counts while the input is off and reads its preset or more after the reset: `keep=[t[311], td[311]]`.
- A retentive value the experiment carries across the reset. The case must still pass on every repeat. Cases that need a power cycle or STOP->RUN in between ("retentive survives STOP->RUN") also need a harness that can switch modes; that does not exist yet.

Two checks keep resets honest:

- **Leak check (in-process).** `run()` runs every case twice on one PLC. After the second reset it compares the whole state -- tags and instruction memory (timer fractions, edge history, one-shot memory) -- with the state after the first reset on a fresh PLC. Anything that differs, other than system tags, pyrung's internal `_` tags and `keep` tags, fails the case that owns it: `state left after the reset: CTD201 = 5 (fresh 0)`. A case that passes its first run and fails its second also says `run 1 of 2: actual ...`.
- **Disjoint memory (build time).** `run()` and `build_program()` refuse cases where one writes a tag another reads or writes (`g/a and h/b share DS4000`), across groups too. Shared memory is shared state: a case's result would depend on its neighbours.

The leak check reads pyrung's state, so it only runs in-process. On the wire, `test_suite_repeats_without_restarting` is the check: against whatever endpoint the run targets, it runs the whole suite twice on one PLC without restarting it, then each group alone in the order A -> B -> ... -> B -> A.

## Program and register layout

`HARNESS.md` shows the main program, the program header and the blocks.

Each slot is an instance of `SlotType`, a `NamedArray` with 9 Int fields:

| Field     | Offset | `rungs` slot 1 | Purpose                  |
|-----------|--------|--------|--------------------------|
| Cmd       | +0     | DS111  | Trigger (harness writes) |
| Scratch   | +1     | DS112  | Temporary storage        |
| Result1-4 | +2..+5 | DS113-116 | Outputs to check      |
| Fired     | +6     | DS117  | One-shot gate            |
| ErrorCode | +7     | DS118  | Error reporting          |
| Ready     | +8     | DS119  | Reset done (reset rung writes) |

Cases cannot share memory, and the build checks it (see "Reset"). Anything a case touches outside its slot is raw CLICK memory its group owns (see "Raw memory"). `build_program(groups, manifest)` returns the program, its TagMap, the layout hash, and one `GroupBuild` per group (subroutine, block, slots, group hash). The build exports each group's subroutine through the validating CLICK exporter, so a case the exporter rejects fails at build time -- mark it in-process-only. Without a manifest, `build_program` packs the groups in order from DS11 (`Manifest.packed`): fine for harness tests and the local sim, never for a real CLICK, because adding a case moves registers.

CLICK does not support nested subroutine calls (confirmed in the CLICK editor), so a case cannot `call()` a subroutine of its own: its rungs already run inside `Conf_<Group>`. A group whose subroutine main calls more than once a scan (`Group(..., calls=2)`, the `call_twice` group) is how a case asks what a subroutine called twice does; every rung of such a group runs twice a scan, so its cases count calls, not scans. A group built with `in_main=True` (`loop_call`, part `control`) is the subroutine home: its case rungs run in main, so a case can `call()` a helper subroutine it defines itself (`with subroutine("Conf_<Group>_<Name>")` in the case ladder), even from a `forloop()` body. It has no `Conf_<Group>` subroutine: its group hash covers main's case rungs and the helpers, so a changed case is re-pasted into main (Review Changes) plus its helper subroutines.

Unconditional rungs (an output wired straight to the rail, as in main's `copy`/`call` rungs and each group's hash rung) are valid in CLICK (confirmed).

## Raw memory

A slot is DS and comes from the manifest. Everything else a case touches -- C bits, timers, counters, staged DS/DD/DF/DH (a contiguous source range for `AVG`, a search table), TXT -- is a raw CLICK address, and nothing allocates it: a case picks addresses inside its group's ranges in `OWNED` (`tests/conformance/memory.py`). Import the banks (`c`, `t`, `td`, `ct`, `ctd`, `ds`, `dd`, `df`, `dh`, `txt`) and the `ClickTimer(n)` / `ClickCounter(n)` handles (`T<n>`/`TD<n>`, `CT<n>`/`CTD<n>` as `.Done`/`.Acc`) from there too.

A timer number claims both `T<n>` and `TD<n>`; a counter number both `CT<n>` and `CTD<n>`. Raw DS lives in the staging area DS3901..DS4500 (`STAGING_DS`); a manifest block may sit in it only on registers no group owns (the drum and store probe groups' blocks do, in the gaps between the staged ranges the cases use). `flag_probe` and `past_write` (a group name is at most 12 characters) sit at DS2901..DS2980, the blocks of four retired `stop_*` groups, since the staging area has no run of 70 registers left. A pointer write needs its pointer to carry `choices` that bound it (`ds.slot(4226, choices=...)`), or the build's disjointness check takes it for a write to the whole bank. System points (SC/SD) are not raw memory. Read them as `system.*` tags (`system.fault.out_of_range` is SC43, `system.sys.mode_run` SC11), which the runtime drives and the exporter maps to the CLICK address. `memory.py` does not export `sc`/`sd`, because no group owns a system address. `OWNED` is the only record of who owns what. A new group takes its ranges there before its first case, and a group that outgrows a bank's range takes a second one (a tuple of ranges, as `drum` and `text` do). Within a group, each case takes its own run of 10 (the `out` cases use C1801.., C1811.., C1821..), so a case can grow without moving its neighbours.

`test_build.py` checks it: every tag a case touches (its `footprint`, outside its slot) lies in its group's ranges (`coils/x: T5 is outside the group's memory (C1501..C1600; ...)`), the ranges are disjoint and inside CLICK's banks, and no manifest block reaches the staging area. A case that strays fails in its own module's run, not when another group lands.

## Manifest

`tests/conformance/manifest.toml` is the checked-in layout. It gives each group a fixed DS block and each case a fixed slot, keyed by case id:

```toml
[groups.rungs]
base = 101 # Conf_Rungs: DS101..DS300
slots = 19

[groups.rungs.cases]
memory_is_immediate = 1
source_order = 2
global_mutation = 3
```

A block is `10 * (slots + 1)` registers starting at `base` (header, then the slots). Blocks may not overlap, start in the program header, or run past DS4500, and the checked-in ones end below the staging area at DS3901, except the drum and store probe groups' (`drum_idle`, `drum_rule`, `store_probe`, `drum_jump`), which sit in the staging area's unused gaps. `drum_settle` sits on `math`'s unused slots, DS391..DS500, and `drum_close` on `rungs`', DS221..DS300: no hash holds a block's size. A group header with no cases reserves its block (`timers`, `counters`, `coils`, `numeric`, `text`, `block`, `shift`, `search`, `system` are reserved at DS1101..DS2900); the build ignores it until the suite has that group. Nothing ever moves: a new case takes the next index in its group, a removed case leaves its line (or its gap) behind, a new group takes the next free block. So editing one group never changes another group's hash or any other case's registers.

Entries are added by hand, guided by the build. When a wire case or group has no entry, `build_program` (and so `make test-conformance`) fails with `ManifestError` and prints the exact lines to paste, with the next free index (`b = 4`) or the next free block (`[groups.math]`, `base = 301`, `slots = 19`, and every case). A group that outgrows its slots says so: raise `slots` if the next block allows, or split the group. In-process-only cases need no entry.

## Expectations

`expect` maps a slot field to an int or a `range` (`range(90, 111)` reads as `90..110` in failures). Exact ints are for values that do not depend on how long the harness waited. Over the wire, anything wall-clock dependent (timer `Acc`, scan counts) either stops moving before the harness reads -- observe `Done`, or capture the value once with `oneshot=True` when a condition is met -- or uses a bracket wide enough for scan jitter that both reads fall in. Keep timer presets well above the scan period (hundreds of ms, not tens) and set `scans` so the settle time covers the preset.

A case that cannot run over Modbus passes `in_process_only="reason"`. The Modbus run leaves it out of the program and reports it as skipped with that reason.

`expect_system` maps a CLICK system bit (`"SC46"`) to an expected 0/1 (or a `range`) that the harness reads itself, after the case has run, in-process from the system runtime and over the wire with a Modbus read of the bit. It is for what the ladder cannot record: a PLC in STOP runs no ladder, so whether `SC11` (`_PLC_Mode`) is off has to be read from outside. The case comment lists these with the slot expectations (`Expect: Result1 = 0, SC46 = 1, SC11 = 0`).
