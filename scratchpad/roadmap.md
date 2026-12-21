# pyrung roadmap archive

[GitHub issues](https://github.com/ssweber/pyrung/issues) track current work. Read the issue and
check the current code before picking up an old report. Keep decisions, examples and shelved
cases here for reference. The priorities, status reports and instructions below describe the
earlier workflow. Follow `AGENTS.md` and `.claude/bob/profile.md` for new work.

References to the plan use the [December snapshot](https://github.com/ssweber/ssweber.github.io/tree/6bc9539708bc930dd5705e2df980a7413eefeb7f/plan).

## Reading the old entries

Each item says what it needs:
- **[nothing]** is a refactor or a fix a session can do alone.
- **[CLICK]** needs the CLICK programming software.
- **[PLC]** needs a run on a real CLICK.
- **[Sam]** needs Sam's judgment.

Work that needs nothing is never queued behind work that needs Sam.

Specs that later work needs are kept beside this file:
- `session-recording/design.md` is the recording design.
- `specs/history-api.md` is the history API proposal.
- `specs/per-plc-definitions.md` sizes the per-PLC definitions table.
- `specs/jit-catalogue.md` lists the jit ideas already measured, so none is tried twice.
- `specs/conformance-tidy.md` is the recommendation for tidying the conformance suite.
- `specs/reconnect-findings.md` holds the notes from a reconnect fallback for how() that was tried and dropped.

## Standing rulings

- **Shelve the CLICK edge cases** (Sam, 2026-11-28). pyrung fixes now only wrong output or a crash in a form that people
  write. Every other CLICK edge case goes into "Shelved", near the end of this file, as one line that says how to
  reproduce it. A shelved item gets no fix, no PLC round and no question to Sam. If a session is unsure, it shelves
  the item. Docs that explain settled behaviour are not edge cases. Sam reviews the shelf once the rest of this
  roadmap is covered.
- **Run a PLC case only if its result could change a package** (Sam, 2026-11-28).
- **laddercodec refuses what CLICK's editor refuses** (Sam, 2026-11-28, through the laddercodec session). A rule that
  rests on what a PLC does stays in pyrung. So pyrung keeps refusing a character outside its TXT table at build, and
  laddercodec keeps accepting what CLICK's editor accepts. The two need not agree.
- **A difference that only a sign-of-zero test sees is not fixed** (Sam, 2026-11-27). Nor is a difference of a couple
  of ulps in a CLICK's power function. Each is a known difference. The item that moves them to the conformance page is
  under "Small fixes".
- **A pointer is refused as an operand in an expression, and `math()` of a pointer alone stays** (Sam, 2026-12-03).
  A CLICK Math takes no pointer (Sam, 2026-12-03). That is Sam's statement, not a PLC reading. So the import needs no
  warning for a Math with a pointer. The finding `POINTER_OUTSIDE_COPY` stays as it is.
- **A form that CLICK accepts but runs in a surprising way is accepted, run as CLICK runs it, and warned about**
  (Sam, 2026-12-04). pyrung does not refuse it. This covers code written in pyrung and imported code. Two examples:
  - a Fill of a Real into TXT, which writes past its range
  - a `sum()` across the X banks
- **The source holds every subroutine, called or not** (Sam, 2026-12-10, through clicky). `Program(subroutines=pkg)`
  takes each `@subroutine` in the package, and the generated `main.py` passes `plc.subroutines` (the whole folder, not
  a list). `CALL_NEVER_CALLED` warns by default. Branch `fix/uncalled-subroutines`.

## After 0.24.0

0.24.0 went out on 2026-12-09 and requires laddercodec 0.11.0 (#201). 0.24.1 went out on 2026-12-10 with #202,
the structure names in generated code.

Sam set this order on 2026-12-07 (the plan's "Order by repo" holds the same row). Steps 1 to 3 are done:
1. Require laddercodec 0.10.0 and release (#197, 0.23.0).
2. Structures are classes you call, such as `Timer("T")` and `PumpType(count=3)`, with no `clone()`. Shipped in
   0.24.0, and every design question Sam settled on 2026-12-09 is built.
3. The gaps in warn mode (bob/warn-gaps, 4a4abf1, in 0.24.0). The CLICK paste ran on 2026-12-09 (section 2).

Still to do:
4. Console commands for every change (section 4), together with links. The links research with clicky runs during
   steps 1 to 3.
5. The three fixes left in the recording core (section 3).
6. `how()`, with the static-facts debt done just before it.
7. float32 Reals, the per-PLC definitions table, the history API and `calc()` into a pointer (section 5).

**Paused (Sam, 2026-12-09).** v0.24.0 went out on 2026-12-09 with laddercodec 0.11.0. Start nothing new until Sam
gives the go. Sam wants the bandwidth to supervise step 4's console commands, which are more than refactoring.

Outside this order:
- **Review the laddercodec export with Sam.** Sam asked to stop after the whole export milestone and assess it
  together (Sam, 2026-12-05). The open choices are under "laddercodec and pyclickplc". [Sam]
- **The `calc` name.** `grep -w calc src` finds 52 lines in 25 files. Most of them are identifiers, such as
  `calc.py`, `CalcInstruction`, `_pow_calc` and `_calc_flags`, so the change is a code rename, not a comment pass.
  Only a few prose comments are stale, for example crossings/calc.py:225. [nothing]
  - `calc()` is still public as a deprecated alias that gives a FutureWarning (core/program/instructions.py:450).
    Delete it in the rename, with a changelog line (Sam, 2026-12-10).
  - Rename `CalcInstruction` to `MathInstruction` too, along with the other `calc` identifiers, if the rename
    leaves the repo cleaner (Sam, 2026-12-10).
- The CLICK re-run in section 2 goes through ClickNick's queue.

Then `how()`, after the recording core (section 3). The items are in "how(): after the recording core". The extra
brackets in an exported `math()` stay low priority, outside this order.

## 0. Gate fixes, and the range bound

Every later step pays the gate, so it comes first. All [nothing]. Per-test times from the last gate trim (#52) are in
`pyrung-wt/buildbot/logs/gate-trim/`.

- **Add two notes to .claude/bob/profile.md,** in a process branch.
  - A standing question for every reviewer (Sam, 2026-11-28, "paying down debt, don't create more"). Does each fix
    round add a special case, a new code or a new name where a table or an existing rule would do?
  - `uv run --with <local path>` reuses a cached build of that package. So every run against a sibling checkout
    needs `--refresh-package <name>`.

## 1. The deletions release

All [nothing]. The static facts below are what is left of this step.

### 1b. The static facts

tests/facts checks the facts against real runs, over the idiom corpus and the conformance programs.

- **Facts the runs refute.** The check in tests/facts holds each one as a strict xfail, `test_known_failure_is_fixed[...]` in the file named.
  - Two kinds of `Real` keep an input domain with no NaN or Inf in it, so how() never sets one there. No run refutes it, because the runs never write one. A `Real` the program writes gets no domain when it may hold NaN or Inf (`prove/non_finite.py`).
    - an input `Real` the outside writes and no rung writes
    - a `receive()` payload
  - A value that reaches a compared tag through a copy or a `math()` keeps split points the comparison does not split. A count copied to a display tag that a rung compares with an HMI count keeps its domain, which ends at the preset. `test_facts_idioms.py`, `[shown_count_compared_with_an_hmi_count-stateful domain-Boxes_Acc]`. An HMI `Real` copied into the table entry a Real input is compared with keeps whole numbers only, `[real_reading_compared_with_a_table_entry-input domain-HmiTemp]`. A drop of the compared tag would have to reach back along the copy to the tags it reads.
  - A tag copied into a tag compared with an HMI tag keeps a short domain. With `copy(Raw, F)` on every scan and `F == C`, Raw keeps the split points of its own comparisons, and a run refutes it at 37. No strict xfail pins this one. Widening reaches only the writers of a tag that keeps a domain, and F has none. This goes to the bindings transport.
  - The facts see no comparison inside a counter's or timer's `.reset()`, or inside a `search()`. So `.reset(Lvl == 30)` gives `Lvl` no split point at 30, and `search()` gives none at its value. The reviewer's probes refute both.
  - Two `Char` tags a rung compares with each other share no values, since `_close_tag_comparisons` in classify.py shares only numbers. So `A == B` may have no pair of domain values that answers True. No run refutes it yet.
  - A functional dependency is claimed before the rung first writes the tag. `test_facts_idioms.py`, `[funcdep_follows_its_source-functional dep-PosOffset]`.
  - A functional dependency ignores a rung that writes the tag before its source moves. `test_facts_idioms.py`, `[funcdep_written_before_its_source_moves-functional dep-Lag]`.
  - A `to_text()` copy of an expression into a tag in no block declares only that tag. The runtime counts on by name (`Msg1`, `Msg2`, ...), and an expression's text has no bound, so the analyses miss the rest.
  - Slice elision takes a write that an instruction can skip for a write on every scan. `ProgramGraph.unconditional_write_before_read` counts each write an unconditional rung declares. These instructions can skip theirs. `test_facts_idioms.py`, `[text_copy_skipped_on_a_bad_digit-scan-local-KeyLevel]`.
    - `send()` and `receive()` on a scan with no reply, for the status tags and the payload. The runs set those tags as a peer would, so the check cannot refute this case.
    - a `copy()` through a pointer out of range, past the end of its source, or from text that is not a number
    - a `pack_text()` of text that does not parse
    - a pack or unpack through a bad pointer
    - a `search()` through a range or value pointer out of range
  - A copy of an input takes only the values the ladder writes or the input's split points, not values the outside sets. `test_facts_idioms.py`, `[hmi_value_copied_after_ladder_default-stateful domain-WorkingSetpoint]` and `[compared_input_copied_and_compared-stateful domain-HeldLevel]`. The fixpoint adds an input's split points after it computes the copy, so the fix is not a one-liner.
- **A pointer's input domain leaves out the addresses past its block.** An `external` pointer with no declared
  bounds and a default of 5 gets (1..100) for a block of 100 elements. A run sets it to 0, and the copy through it sets
  `fault.address_error`. No value of the domain does that. Found while fixing the writes through a pointer that list
  no targets (over-cap-writes). [nothing]
- **A pointer's declared bounds stand for what the ladder writes into it.** `_indirect_ref_tags` (pdg.py) lists only
  the addresses a pointer's `choices=` or `min=`/`max=` allow. A CLICK stores a ladder write past a declared bound, and
  pyrung only reports it. So a `math()` that sets a pointer with `max=10` to 50 writes element 50, and no writer list
  names it. The narrowing of writes that list no targets trusts no bound the ladder can pass, except here. A write
  through such a pointer reaches only the listed elements there too (`_declared_reach` in pdg.py). Without that, the
  tumbler's `AlmHistorian__*_idx` writes reach all of DS, and the tumbler loses 1100 levers. [nothing]
- **Unchecked leads from over-cap-writes.** [nothing]
  - `causal/projected.py` (`cause(tag, to=)` and `effect(tag, to=)`) still reads `writers_of` alone. So it calls an
    element that only a write through a pointer reaches unreachable, and it takes such an element in a contact for an
    input.
  - `writable_slots` (crossings/indirect_dest.py:143-180) takes an `external` root's default as its only value. It also leaves
    out a literal-only root's default. Its region can miss addresses the pointer reaches. Today it only removes levers.
  - `_ValueSets._indexed_values` (value_sets.py:297) takes an element's default when the element is missing from the tag table, even
    when a write through a pointer reaches it. The pointer-range lint uses it.
  - A `forloop()` index makes `cause()` slow. With `copy(Src, Big[idx + 1])` and `copy(Big[idx + 1], Dst[idx +
    3001])` over 2000 elements, `cause("Dst4500")` takes 35 s and 2004 steps (2.2 s with `deep=False`). The step for
    the index takes every element the loop reads as a held enabler. An index occurrence's footprint should not make
    every element read an enabler. A probe on 2026-12-10 took 0.99 s and 2 steps after 2 scans, so the setup
    behind the 35 s figure is needed before anyone fixes this.
  - why() with no scan history loses a write through a pointer that a patch or a force once aimed at the tag,
    after the pointer moved on. It reads where the pointer aims in the state, and otherwise only where the
    program's own values can aim it. `PLC.why()` reads the scan history and sees the write.
  - why() repeats a tag in `conjunctive_roots` when two pointer writers that the scan history confirms both reach
    it. Two listed writers already did this.
  - why() shows no step for a writer in an unconditional `Rung()`. `_walk_backward` skips a rung with no condition
    tree (`if sp_tree is None: continue`, causal/why.py:735), so its write and the tags it reads drop out of the chain.
  - No test pins the absence fallback of PILOT on a never-written element of a block of more than 1000 elements.
    The guard cuts (`_precise_causes`) also offer the lever in every how() program tried. A unit test like
    `test_pilot_absence_root.py`, where only the absence fallback offers the lever, would pin it.
  - The VS Code extension does not show uncertain steps. `renderStep` (historyPanel.js) ignores `step.uncertain`, so
    a `why()` step marked `?` looks certain there.
- **A slot with a mapped tag and a name override has two names.** `_effective_slot_name` (memory_block.py:1042)
  gives the override. The runtime stores under the mapped tag's name (`_get_tag`). So a caller that looks a
  store up by `_effective_slot_name` may miss the mapped tag. These callers do that.
  - classify.py:764 and :968
  - pilot/evidence.py:454 and pilot/tide_tables.py:615
  - crossings/indirect_dest.py:194
  - input_overrides.py:265 and :407
  - pdg.py:478, value_sets.py:200, validation/_common.py:444 and click/tag_map/_nickname_io.py:1000
  The fix is in memory_block.py. Either one name wins everywhere, or the second assignment is refused. [nothing]
- **prove's `_is_sequential_unconditional_same_scope` misses a return or an END** (passes.py:326). It misses one in
  the writer's rung after the write, and one in the reader's rung before the read. 0.24.0 still has it.
  [nothing]
- **Declared `min`/`max`/`choices` on a tag the ladder writes.** Decide what they mean there. Sam deferred the decision. [Sam]
- **Instruction relations recorded by the codegen** (the bindings). One codegen writes both the compiled kernel and
  the CircuitPython code. Each of its helpers records what its piece of code reads, writes and compares. prove/ and
  pilot/ then read those records in place of their hand-kept lists for each instruction. The design is
  `pyrung-wt/buildbot/jobs/bindings/EMIT-DESIGN.md`.
  - Timers and counters record already (`core/relations/`, a138b65). That closed the CTU/CTD `completion_controls`
    gap and the TOF armed-memory gap. `relations_for` returns None for every other instruction.
  - The other instructions wait for Sam's nod on the size. The design estimated about 1,600 to 2,100 lines of
    package and codegen code for all of them, plus tests. [Sam]
- **Two write questions left by bob/validator-writes.** [nothing]
  - COIL_CONFLICTING_OUTPUT keeps its own list, `_common._instruction_write_targets` (:87), through duplicate_out.py:154. `write_sites` also reports
    `receive()`'s destination and `run_enabled_function()`'s outputs on a scan with the rung off, because both write
    then. If COIL_CONFLICTING_OUTPUT switched to `write_sites`, this error-level check would report those writes too. Run each one first to confirm what it writes with the rung off.
  - No validator reports a write through a pointer that may reach a flagged slot. That covers the choices,
    readonly, final, stuck-bit and comparison checks. `static_write_target_tags` (write_sites.py:301) returns nothing
    for a pointer target. A probe on 2026-12-10 confirmed it: `copy(9, modes[ptr])` with a choices slot gives no
    finding. Decide what severity a write that only might land gets. The other validators moved to write_sites in
    e5b5a8b.
  - Two hand-kept write lists are left: `_common._instruction_write_targets` (:87) and
    `_instruction_write_targets` in prove/elision/slice.py:363.

#### One owner per question

The design review of prove/ and pilot/ (`pyrung-wt/buildbot/jobs/design-review/REPORT.md`) found questions that
several modules each answer their own way. A fix then lands at one caller and misses the others. Each refactor below
gives one question one owner. All [nothing].

1. **What an instruction writes.** The validators read write_sites now (e5b5a8b). Left: COIL_CONFLICTING_OUTPUT,
   slice.py:363 and the pointer-severity decision (above).
2. **What a condition reads.** Each atom of a resolved condition carries its read set and its source condition.
   Four read sets then take the union of the atoms' reads. They are `_referenced_tags` (prove/expr.py:212),
   read_trace.py:24-110, `_condition_tag_names` (query.py:323) and `_expr_tag_names` (used at static_expressions.py:285).
   `prove/expr._eval_atom` (:36) keeps literal compares and evaluates the rest through the source condition, so 5
   leaf evaluators become one. `PLC._evaluate_condition_value` (runner.py:5598) gets simpler, and `ArithAtom`
   (simplified.py:110) goes.
3. **What values a declaration allows.** `value_domains.declared_value_domain` (:16) is the owner. It has
   `max_values=` already. It gains `with_default=`, and gives None for a Real. It replaces
   `classify._declared_domain` (:853, 11 callers), `validation/_common._tag_domain_values` (:872),
   `pilot/skiff._declared_domain` (:489) and `_ValueSets.declared` (value_sets.py:408). They disagree today on empty
   choices and on caps. classify's copy has no Real check, so its callers may give a Real whole numbers.
4. **Whether a write runs on every scan.** `pdg.unconditional_write_before_read` (:597) splits into
   `scan_local(tag)` and `power_on_value_unread(tag)`. `_extract_rung_node` (:1324) leaves oneshot writes out of
   `sure_writes`. `runs_every_scan(node)` reads `_always_run_subroutines` (:1911). The patches at slice.py:594 and
   :828 and why.py:163-169 go. This refactor lands last, after the codegen records each instruction's reads of its own state.
5. **Whether a tag is an input.** `ProgramGraph.source_of(tag)` is the owner. It answers CONSTANT, OUTSIDE, LADDER
   or LADDER_UNLISTED. `classify_tags` (pdg.py:1712) derives `TagRole.INPUT` from it. The readers are
   trace.py:1370 and :2178, program_facts.py:230, awaited_actions.py:406 and dataview.py:252. Today an input is any
   tag that is read and not in `writers_of`. So `.inputs()` lists an internal `Mode` with default 2 that nothing
   writes. No order set.
6. **What values a pointer takes.** One builder makes a pointer's value set. pointer_range.py:44-66 reads no rung
   guards, so it may report a false CLK_PTR_PAST_BANK. No order set.
7. **Where the program walkers live.** They move to `core/program/walk.py`. That breaks the import cycle between
   `analysis/` and `validation/` (about 44 and 39 import lines on 2026-12-10). No order set.
8. **What an id in pilot is.** NewType ids replace `tuple[Any, ...]`. pilot had 220 such fields, 131 of them ids.
   A 2026-12-10 grep could not reproduce the count, so recount before starting. No order set.
9. **Whether two values match, and which rung writes a tag.** `sp_values` becomes public, because 58 modules
   import `_values_match`. `_writer_for_tag` (sp_values.py:210) returns the first writer in a rung, but the scan
   keeps the last. It also caches on `Rung` with setattr. No order set.
10. **What each stage of a search does.** `_search_events` (pilot.py:608-1803) does all of them in 1,196 lines,
    nested 8 deep. Split it into its stages. No order set.

## 2. CLICK-match fixes

The 2026-11-10 readings shipped in 0.16.0. The conformance page lists two known differences: 64-bit Reals (step 5)
and a copy past the end of the DD bank (`pending="PASTBANK"`, no fix planned).

- **Re-run the cases that changed since a CLICK confirmed them.** [PLC] The run goes through clicknick's PLC queue
  (Sam, 2026-11-17). Only items that need wiring, input override, a power cycle or a person stay for Sam.
  bob/main-runner exports conformance groups as main-only projects for the queue. `uv run python
  devtools/conf_status.py` lists the cases. On 2026-12-10 they were still in these parts:
  - copy, math, control and system
  - follow_flags, follow_values, follow_timing and follow_extra
  - follow4_reads, follow5_reads, follow5_order and follow7_reads
  - modbus_raw
  Notes on them:
  - Most are `to_text()` cases. Their export now writes only the flag that the source has, which changed their hashes.
  - `word_store/word_literals` lost its 70000 halves, because the export refuses them now.
  - `txt_bytes/hex_constant` (part follow7_reads) has never run on a CLICK. The part needs a new paste first.
- **Type the 15 RAND rungs into CLICK by hand.** clicky's runner pasted all 14 changed subroutines on 2026-12-09,
  and CLICK refused none (`clicknick-wt/buildbot/jobs/conf-paste-1209/RESULTS.md`, KEEP). The RAND rungs never
  reached CLICK, because laddercodec will not encode them and pyrung writes them on purpose (`_PASTED_RAND_CODES`,
  conformance/_build.py:63). CLICK's dialog refuses each one, and Sam said no to an opt-in on 2026-12-05. They are
  Faults 31-46 and 181, Numeric 68, StoreProbe 35, 38, 49 and 52, and PasteRisk 15, 18 and 21. [CLICK]

## 3. The recording core

Plan item 1.2. The design is `session-recording/design.md`. Sam's rulings of 2026-11-15 are in the plan.
All [nothing].

These are left:
- **The rename function.** It lives here, because it parses expressions. ClickNick supplies the old-to-new map at the
  build that first carries the new names. A name that still exists is left alone, so a swap rewrites nothing. A name
  that is gone becomes whatever now names its old address. Recordings hold names: the nickname, or the display
  address where there is none.
- Declining ClickNick's setup prompt means no recording.
- **A reload drops the scan-1 stop event.** `src/pyrung/dap/reload_console.py:774-775` calls `reloaded.stop()` before
  `_set_time_mode`, which starts a new scan log, so history never records that stop. Found by bob/record-save's review. [nothing]

## 4. Console commands for every change

Plan item 1.3. Every action that changes state is a console command, so a recording holds everything a user did.
The old structured requests for those actions are deleted, not wrapped. Reads stay as requests. pyrung, ClickNick and
the VS Code extension release together. [nothing, with a joint release]

- **Requests that become console commands.**
  - From the VS Code extension (dataViewProvider.js:120-144): pyrungForce, pyrungUnforce and pyrungPatch. The
    `pyrungPatch` request takes a dict of tags, and the console's `patch` takes one tag.
  - From ClickNick (dap_service.py:643-772): SetMode, SetSpeed, Force, Patch, Unforce, ClearForces, Link,
    RestoreLink, SetLinks, Reload and StepScan. ListLinks is a read.
- **Stay as requests (reads).** Query, Graph, FindLabel, ListMonitors, Seek, ForkAt, TagChanges, Causal, ModbusInfo
  and ListForces. Monitors change the debugger's view, not the PLC, so AddMonitor and RemoveMonitor stay too.
- **Who decides links.** The plan change in ssweber.github.io #101 (relayed by the planner, 2026-11-25) puts links
  into this step. A link says that a feedback tag follows an output tag (`link X002 Y001` makes X002 follow Y001), as
  a program or the console's `link` command declares. Before anyone builds them, the pyrung session and the ClickNick
  session research the design together, and Sam approves it. The starting position is the conservative design in
  the plan's "Links in pyrung" (Sam, 2026-11-28). An address that no rung reaches does not exist for the console.
  pyrung holds a link or a force on such an address and reports it as waiting. pyrung applies it at the first reload
  where a rung reaches the address. A patch on such an address is refused, because there is nothing to hold.
- Console verbs can already return structured data (`ConsoleResult.body`, as `reload` does).
- Every write must go through the patch queue (Sam, 2026-11-29). Then a recording captures each write at one point,
  and a replay reproduces the scans.
- **Console assert compares against the committed state** (dap/capture.py:290), so it misses a pending write. `devtools/semantic_lint.py`
  misses it, because the assert passes the state to a helper function.
- **A reload does not carry pending patches into the new runner.** A patch that was recorded before a reload must
  replay the same way. Decide it here.
- Today panel force and patch never reach `capture_hook`, so recordings miss them. That is the gap this step closes.
- **An address that no rung uses.** In a generated project, `force X002 true` and `patch X003 true` work on an
  address that no rung uses, but `link` refuses it. Sam ruled for ClickNick 0.26.0 that such an address does not
  exist in the program yet (2026-11-20). The conservative design in "Who decides links" settles how the console
  becomes consistent. The links build makes the change.
- **Link an address that no rung uses.** It opens again if users ask to change an input before they write a rung.
  The branch `bob/link-unused` (3c314d4) was deleted on 2026-12-02 (Sam). A backup is in
  `../pyrung-wt/buildbot/archive/branches-lc-diff-link-unused-2026-12-02.bundle`. The branch shows the cost.
  - The runner alone cannot do it. On a program with no rungs, `_tag_known_or_reached("X001")` is None and
    `_slots_by_name()` is empty. The adapter's `ClickDataProvider` holds the mapping and blocks, so ClickNick needs no
    change.
  - It adds `MappedSlot.tag`, and `tag_at()` and `tag_named()` on the provider. The kernel does not change.
  - The largest cost is a reload. The new runner does not know a tag that was added this way, so each one must be
    added again by name, and nothing tests that.
  - A command that fails after the lookup still leaves the tag in the variables pane.
  - A slot that a range reaches, such as X005 in `pack_bits(X003..X010, DS1)`, takes a patch and a force. But the
    frames that pyrung sends list only the tags that a rung names. So a client cannot tell such a slot from an
    address that the program does not touch. Found by the ClickNick session (2026-11-20).
- **A link refusal carries a reason a client can read.** ClickNick decides that a link waits by matching the
  text `unknown tag` or `no rung uses` in pyrung's refusal (clicknick simulation_session.py:413-419). Give the refusal a stable reason code, so that no client matches on message
  text.
- **Input cards (Sam, 2026-12-04).** Sam's idea: "a simple way to say now x1 is attached to an input card, it'll
  go to Low/High when not forced. Then patch will work correctly." Today a patched input stays on, because nothing
  writes an input back. Sam put this with this step.
  - What a card does:
    - A patch or `.value =` on an attached input lasts one scan, then the card's level returns.
    - A force holds the input. After the force ends, the card's level returns.
    - A sensor that stays on changes the card's level.
  - How it would be built. Each card is one plant rung, `copy(level_tag, X1)`, at the head of
    `plc._synthesis.plant`.
  - A prototype in scratch matched plain stepping on long runs, history replay and the compiled kernel. No jit file
    changes. The scripts are in `C:/Users/Sam/AppData/Local/Temp/tmp.9J7WzRso1f/`.
  - What must change:
    - The harness replaces the whole plant (harness.py:422, 1131), so it must keep the cards.
    - `fork()` must carry the cards.
    - `how()`'s working fork takes the cards off and steers card levels.
  - Proposed names, not approved: `attach`, `detach`, `set_level` and `attached`. Alternatives are `wire` or `card`.
  - Open for Sam:
    - Is X attached by default? The investigation says no. 8 tests set an X once and expect it to stay, and TagMap
      names are not covered.
    - Does a new level show in the same scan or the next one?
    - What does how() print?
    - What happens when a `link=` and a card share an input?
  - Because it fits this step, a card would also be a console command.
  - Docs are wrong today. guides/testing.md:118-123 and learn/testing.md:138-143 say a patch lasts one scan.
- **`unforce` on a tag with no force says "Internal adapter error".** Reproduced on 2026-12-10. `remove_force`
  raises `KeyError` (input_overrides.py:586-587). `_cmd_unforce` (console.py:191-199) does not catch it, so
  adapter.py:328 reports an internal error.
- **`step 3` names one scan past the runner's.** From a fresh adapter it says "now at scan 4" while
  `current_state.scan_id` is 3 (console.py:338-341, reproduced 2026-12-10). Sam is unsure whether that is the
  1-indexed display rule or a bug. Next step: check what the other console verbs, the DAP frames and ClickNick
  show as the scan number, and make them agree. [Sam]

## 5. Larger features

- **float32 Real stores.** Match CLICK: denormals kept, and 0.1 + 0.2 == 0.3. The cases `real_bits/underflow` and
  `real_bits/float32_equality` carry `pending="F32"`, and the `real_text` 123456.7 case waits on it too (check test_word_floor.py, which also mentions F32). Sam called it
  "worthwhile, but it has sorta big blast radius". [nothing]
  - CLICK readings show that a CLICK computes a decimal Math in doubles and narrows the value only when it stores
    it. A DF gets the double rounded to a float. A DS or DD keeps the double's low bits. pyrung's Math computes in
    doubles too. So float32 is a change to the Real store alone (Sam, 2026-11-27, "some of it would have been
    premature"). Round the double to float32 there, and keep denormals. Math itself needs no 32-bit arithmetic.
  - Check that 0.1 + 0.2 == 0.3 follows from the rounding at the store.
- **The per-PLC definitions table.** Each PLC owns its slot and Tag definitions, so a later `slot()` edit or TagMap
  can't reach a PLC already built. The sizing is `specs/per-plc-definitions.md`. [nothing]
  - The "middle" attempt (bob/freeze-middle, dropped) kept missing an edit path. `Block.reset()` clears history a
    built PLC reads, and a TagMap `external` stamp on a pointer-only slot gets past the analysis refusal.
  - Still open: `slot(n).reset()` on a slot a scan made a tag of works in place, so a running PLC picks up the new
    name and loses a retentive value.
- **The history API.** It provides `changes()`, `values()`, `state_at()` and `states()`. Sam wants it. The spec is
  `specs/history-api.md`, items 4.2-4.6. Each records reader gives exactly what a replay gives, and it falls back to a
  replay across an edit made between scans. [nothing]
- **calc() into a pointer destination,** across the interpreter, kernel, codegen and the pilot readers. The CLICK
  export refuses it unless the hand check allows it. [nothing]

## how(): after the recording core

`how()` stays and grows. The last resort stays small. A goal reached only through it is a missed connection in the
planner, which is fixed in the planner. The last resort is not widened into a search.

1. **Classify every stop first.** Sam names two kinds. Either pilot cannot trace back, or it does not know how to
   continue forward. Record the kind and the place for every stop. [nothing]
   - Today `Plan.reason` is prose, and `_text` parses it back (graph.py:605-617). `Stuck(reason_code, frontier)`
     exists inside pilot (navigation_contracts.py:803) but only reaches an event (`_stuck_event`, pilot.py:459).
   - pilot.py yields a stop reason at about 25 sites (the old count of 8 exits is stale). api.py builds a `Plan` at
     :232, :466 and :573.
   - Add a stop kind and a place to `Plan`, and thread them through `_DriveOutcome` (pilot.py:146) and
     `_plan_from_outcome` (api.py:214). The estimate is 150-250 lines plus tests.
2. **The idiom corpus** (plan item 5). Each result is one of: reached directly, reached through the last resort, or
   stopped. A `how()` test goes through `how()` on a corpus program, not through pilot's internals. [nothing]
3. **Sort the list below by stop kind** before fixing anything in it.
4. **A plan becomes a recording** run by the one replayer. That replaces the planned verdict kernel.
5. **Soften the docs** that say "Cannot reach" means proved until the writer list has one source and the facts check
   exists: analysis-diagnosis.md:158 and 173-176, and graph.py:423. [nothing]
6. **Per-call work.** The facts and the proof kernel are cached per program already.
   - `prepare_drive`'s six computations (drive_setup.py:174-221) run on every call and can be cached per program.
   - The replay kernel is compiled per search on purpose. A shared cache saved about 2 s of compiling and nothing
     on the trio (`specs/jit-catalogue.md`).
   - The three pilot `lru_cache`s (advance.py:67, static_expressions.py:33 and trace.py:316) ignore
     `_invalidate_graph_cache` (_program.py:105). [nothing]
7. **Speculative narrowing for steering.** Sam asked for it on 2026-11-16. `how()` may guess a tighter range for a tag than the facts allow, and use the guess to order its candidates and routes. The guess reads declared `min`/`max`/`choices`, even on a tag the ladder also writes. Each guess is checked by running the plan. A failed run drops the guess and falls back to the sound facts. A guess never feeds `static_proofs`, a stop reason or any other claim. So a "can't reach" or a "never changes" rests only on the sound facts. [nothing]

The list to sort. Each entry names the mechanism behind the gap. Group them by cause before fixing any, and
look for the one change that closes a group, as the codegen records closed the hand-kept timer and counter lists.
- The last resort can't see inputs through plant links.
- Wider input domains cost the last resort and the skiff. Tags a rung compares with each other share their values, so some domains grew (tumbler `Ref_Cmd_Stop` from 6 values to 19).
  - The last resort tries the first 8 values of an input's domain in sorted order (last_resort.py:73). It no longer tries 7, 8 and 9 for `Ref_Cmd_Stop`.
  - The skiff probes a word only when its domain has at most 8 values (skiff.py:559).
  - A tag compared with a pointer element, with arithmetic or with an input that has no bounds now gets no domain. Neither of them tries a value for it.
- A stateful tag compared with another tag now holds that tag's values too, so `_satisfying_value` (sp_values.py:384) can pick a value its writers never store. A lever aimed at that value may find no writer for it. No case shows it yet.
- A comparison with a pointer element stops, as in `Rung(Lvl == Tb[P], Lvl > 5)`. how() has no lever that sets Lvl to the value `Tb[P]` reads. `test_pilot_answers_not_errors.py`, `test_a_tag_compared_with_a_pointer_element` is a strict xfail.
- A comparison with arithmetic stops, as in `A.Acc == B.Acc + 2` and `A.Acc - B.Acc == 2`. So does `A.Acc > B.Acc` on two counters. The trace has no lever for them.
- The planner's guesses read `writers_of` alone, so they miss a write through a pointer that lists no targets. These are tide_tables.py:526 and :655, static_expressions.py:289 and :310, trace_constraints.py:245, options.py:151 and :156, and guidance.py:78. A run checks each plan, so none of them makes a false claim. [nothing]
- An off-delay that was never switched on still stops `how()`. The off-delay's profile now plans "switch it on
  until Done, then off" (bob/bindings-timers). The trace does not follow a timer's enable through the
  accumulator, so PILOT never starts the plan. An on-delay there is reached only through the last resort. [nothing]
- Chains past the trace depth of 15 reach only through the last resort.
- An En misread. It reads the scan end where it should read at the rung.
- Fold the frontier projection into `read_program_step`.
- Drop the holds a replay shows unneeded.
- A reconnect fallback. The dropped bob/how-gaps tried one; the notes are `specs/reconnect-findings.md`.
- The drum profile reads a tag preset live, where the drum latches it at step entry.
- Static proofs N1 (a block write onto a plain tag named like the slot) and N3 (an AttributeError at
  build).
- A plain watchdog and a latched valve say STOPPED.
- Goals on system tags say STOPPED, for example `how(sys.always_on)`, `how(sys.scan_counter > 5)`, and
  `rtc.new_second == 0` before any write. `target_reached` reads a missing tag as False, while stepping reads its
  value. The fix puts system tags in pilot's snapshots.
- An avoid operand that only a patch or force gave isn't registered the way goal operands are.
- `Val[Ptr] > 5` stops. `copy(cmd[ptr], mid)` stops. A plan's text prints `IndirectRef(Sp[Ptr])`.
- Seeding speed. how() on a fresh PLC went from 28 s to 35 s on tumbler. Seed only the reached slots some rung reads,
  plus the goal's tags. `_seed_reached_slots` (drive_setup.py:224-229) already seeds only the slots the rungs reach,
  so re-time before building.
- A restart plan doesn't say it dropped a by-name operand. With Lim set only by `patch({"Lim": 5})`, a goal
  `Count > Lim` needs a restart. The plan is right, because Lim reads 0 after the restart, but its text doesn't say
  so. On the reached state, `how(Count > Lim)` raises "no rung uses that tag".
- Pilot's change checks count a new NaN object as a change. Pens, quiescence, departures and recording transitions
  must change together, in coast.py, recording.py, causal.py, corrections.py, regression_requirements.py and
  drive_setup.py. The old line numbers no longer point at the comparisons, so find the sites again first.
- A plan on a counter runs one scan long. `how(Count > 3)` ends at Count 5, where stepping meets the goal at 4
  (trim.py and the pulse path).
- An `==` goal on a counter reaches only through the last resort. The first pulse moves Count 0 -> 2 against a
  requested 3, so the drive reads a regression and gives up on Go. A latch gated by a comparison on a count does the
  same.
- A rung gated by `Count > 3` with `how(Lit)` reaches only through the last resort.
  `math(Count + K + 1, Count)` with a tag K stops. `math(Count + 1, Count, oneshot=True)` stops.
- A `!=` gate on a register its own writer produces gets no lever, so it reaches only through the last resort.
- A counter behind a `Mode != 0` gate stops (stepping sets Arm, then Bump). A `!=` goal through a gated copy stops,
  and the last resort seems not to take `!=` goals.
- `how(Y, avoid=Alarm)` stops on a For-called subroutine where one scan reaches Y without Alarm.
- A how() `wall_clock_s` overrun on a For over an open external Dint count.
- In STOP, `pilot_events`' `started` data has placeholder `steerable_count`, `route` and `pipeline_roles`.
- **No how_compare program reaches a timer's or counter's completion branch.** `_completion_branch_error`
  (requirement_derivation.py:211) has 0 calls across the set, so a change to `completion_controls` shows in unit
  tests only. The counter-held-in-reset row reaches through the last resort and never asks it (bob/bindings-timers r3).
- **how() does not give the same answer each time** on how_compare's "system/copy of the scan counter reaches 50".
  Three runs in one process, alone on the machine with a 20 s wall, gave REACHED, declined, REACHED on main, and
  declined, REACHED, REACHED on the branch under review. Each miss stopped after 5 to 8 s. The released 0.20.0 has
  it. The row differs in every compare until this is fixed. It was found on 2026-11-27. The probe is
  `pyrung-wt/buildbot/jobs/roadmap-shelf/probe_scan.py`.
- how() gets no plan for a copy of `sqrt()` of an input. how_compare's enums group has the case. Stepping reaches
  the goal when Level is 49. The released 0.20.0 has it. A parse-readers review saw it find the plan about 2 runs
  in 3, so it is also a flaky how_compare row, like the scan-counter row above.
- Three rules came from `ImmediateRef` having no `.name` or `.block`. Decide whether each stays (parse-readers
  REVIEW-d1.md:139).
  - A copy into an `immediate()` tag is not a progress write or a stable-value write.
  - A blockcopy from an `immediate()` range gives no domain.
  - PILOT skips an `immediate()` copy source or destination when it looks for reference constants and table
    operands.
- PILOT's check of whether a `call()` runs ignores a `return_early()` above the call in the calling subroutine. The
  `end_early()` work fixed this for the main program only.
- `pilot/tide_tables.py` (~187, ~567) evaluates a Math expression without `CALC_FAULTS` (only value_sets.py:338
  sets it). The old sp_values.py:640 reference is now a docstring, so check whether a second site remains. A step past 2^53 is exact there. At worst PILOT misses a plan.
- how() under a bench link. A declared link mid-count gave REACHED with total 0. The tip has Fb False, and stepping
  takes 17 scans. A probe suggested two causes, not checked: `install_harness` gives the fork a fresh Harness, and
  `_seed_bool_state` treats an enabled coupling as settled. Changing a link's delay raised `TheoryInvariantError`
  "an executed boundary must be owned by an EpochRef" (working_theory.py:124). Neither is checked on main.
- Avoid goals that how() reaches only through the last resort. They are a For loop with a count above 1 that rewrites
  Alarm, an Or of two doors, and two latch rungs. Each needs a new repro, because the old probes are gone.

## Tests

Sam agreed to these on 2026-11-15. The gate fixes are step 0 above.

- **One authority for instruction behaviour.** Conformance cases already run on the compiled kernel through
  `tests/conformance/test_loop_corpus*.py`, but never through `CompiledPLC` (`--runner-backend=both`). Run them
  through the engine pair, then delete the core files that restate them. The candidates (6,858 lines) are test_timers,
  test_drums, test_counters, test_out_variants, test_real_range, test_edge_detection, test_click_copy_stores and
  test_shift. Check each fact against a case before deleting it. [nothing]
- **Rules for new tests, from now on.**
  - A fix adds a row to an existing table or case group, not a new file.
  - What an instruction does is a conformance case. Engine agreement comes from the harness, never by hand.
  - A `how()` test goes through `how()` on a corpus program.
- **Case tables and shared builders** only in files that change anyway.
- **Two copy-family tests are loose.** test_copy_family_validation.py:604 pins the converter caret's place but not
  its label text. No test covers a `send()` of a TXT range from an even start, such as `source=txt.select(2, 3)`.
  test_send_receive_validation.py:493-501 covers single TXT starts only.
- **Five fuzz patterns raise `IndexError`** in tests/fuzz/patterns.py. They do so for a tag set with a timer or a
  counter but no internal Bool and no writable number. A reviewer called them directly, and no one knows whether the
  fuzzer can reach that tag set. The likely cause is `_default_output`, which takes element 0 of an empty list
  (2026-12-03). [nothing]
- **Conformance cases for the clock registers.** No case covers a block copy of SD21..SD26, a Copy from `SD[DS1]` or
  a sum or pack over SC bits. Once they exist, `_SC40Window` in test_flag_probe.py may go (2026-12-03). [PLC]
- **tests/click/test_undecoded.py imports `CSV_HEADER` from `laddercodec.csv.contract`.** laddercodec exports it
  publicly, so import it from `laddercodec`. [nothing]
- **Pilot's internal tests** retire gradually as the idiom corpus grows (1,121 tests never call `how()`).
- **Tidy the conformance suite, don't rebuild it** (Sam, 2026-11-10). The checklist in `tests/conformance/AGENTS.md`
  becomes data the report reads, each case names its subject, and a few new cases cover untested rules. The
  recommendation is `specs/conformance-tidy.md`. [nothing]

## laddercodec and pyclickplc

Plan item 2. The order follows laddercodec's and pyclickplc's releases.

- **laddercodec as a dependency.** pyrung requires laddercodec 0.11.0, and the step count comes from
  `laddercodec.steps()` (#201). The rest follows the plan's order (Sam, 2026-11-16).
  - The export goes through laddercodec (plan step 5, #185-#196, done 2026-12-06). laddercodec writes each cell's
    text, and its `lay_out()` lays out each rung. Every export runs `check()`, and `write_bundle()` writes a normal
    export. A small plain writer stays for the conformance stand-ins and for rows that a probe edits after the export.
  - Whether the import reads through laddercodec (plan step 6) is a decision for later (Sam, 2026-12-07). Sam's
    concern is that the import must take what a CLICK drew, even a rung that was never syntax-checked. laddercodec's
    reader is strict.
  Where pyrung and laddercodec disagree, the case is logged and the fix goes into laddercodec (Sam,
  2026-11-17). This replaces "the refusal wins". The pyrung sections of
  laddercodec's `csv-format.md` move here.
- **The allow= policy** (Sam, 2026-12-05). Sam agreed with five kinds of finding as the direction. Each later step
  comes to Sam before it changes behaviour. [Sam]
  - The five kinds:
    - The dialog refuses the form. The export always refuses it.
    - CLICK's Syntax Check flags it. The export refuses it, and `allow=` writes it.
    - It runs in a surprising way. The export writes it and warns, and `allow=` silences the warning.
    - It has no CLICK address. The export always refuses it.
    - A pyrung rule refuses it. The export refuses it, and `allow=` writes it.
  - The rule is that a real export writes only cells that laddercodec builds with no `allow=`.
  - Done so far:
    - Step 2, an unmapped tag refused in every cell (#189).
    - bob/warn-gaps (4a4abf1, in 0.24.0). Every finding the export refuses even with `allow=` is an error in both
      modes, and an `allow=` that names one raises `ValueError` (`check_allowed_codes`, findings.py:564-583).
      `_REFUSED_WHEN_ALLOWED` is gone, and `_NEVER_EXPORTED` (findings.py) holds the first and fourth kinds.
  - The later steps:
    - 3. Make the rough export of `validate=False` a private hook that only validation uses. Check its callers first
      (devtools/build_release_assets.py:68 and ClickNick's mock_project.py:265).
    - 4. One table of the five kinds in findings.py. It replaces `warn_only` (validator.py:80) and the
      per-family `export_ignores_allow` hooks (fields.py:119 and about a dozen family sites), with no change in
      behaviour.
    - 5. Retire or reroute the Math paste probes (`PASTE_PROBE_FINDINGS`, conformance/_build.py:55, written by
      `_write_refused_cells`).
    - 6. Turn the rule on. About 17 tests flip.
    - 7. Mark the `check()` codes of the second kind.
  - A lowercase name such as `ds3` or `x1` exports as typed. No CLICK has read it.
  - A program whose last rung is a bare `end_early()` fails the export's round-trip check ("output object count
    mismatch: expected 2, got 1"). Reproduced on 2026-12-10. The message is built at validator.py:281.
- **Points for the review with Sam** (under "After 0.24.0"). [Sam]
  - A contact writes `X001.immediate` and a coil or toggle writes `immediate(Y001)`. Sam's reason was "one is
    accessing, the other is applying", and he did not claim it is the best spelling (Sam, 2026-12-05).
- **Add a `.python-version` file that holds 3.14.** pyclickplc added one. A fresh venv otherwise picks
  CPython 3.15, where the docs build fails because pyyaml has no wheel. Then the `UV_PYTHON` lines in
  .claude/bob/profile.md can go. [nothing]

## Small fixes

All [nothing] unless marked.

- **A call with no name keeps its source in memory for good.** `executing` keeps one parsed copy of the file for
  each path and text it has seen, and never drops one. A rebuild of an unchanged file reuses its copy. Each
  edited version, or each new temporary file, adds one. A user's own unnamed `Timer()` or `PumpType()` therefore
  grows memory only while the file is being edited. Low priority. Free it after the name has been read, or read
  the name without `executing` (clicky, 2026-12-10).
  pyrung's own parse cache (`core/_source.py`, `lru_cache(maxsize=256)`) still adds about 0.5 MB per build of a
  1,084-line program from a fresh temporary file, up to 256 entries. Sam ruled to keep 256 (2026-12-10). Sam also
  chose that ClickNick runs the generated program from a string again now that 0.24.1 is out (#202 passes the
  names), so this cache stores nothing for it. No per-path or deleted-file eviction for now (2026-12-10).
- **Two For/Next findings point at a different rung from CLICK** (laddy, 2026-12-09).
  - `CLK_FORLOOP_NESTING_DEPTH` is reported at the outermost For of a nest, where CLICK reports C010D at the 4th For.
  - `CLK_FORLOOP_RETURN_INSIDE` is reported at the loop's For, where CLICK reports C0115 at the Return or End
    inside the loop.

  laddercodec's `check()` matches CLICK in both. Fix it by reading `check()`'s location, or by dropping pyrung's
  copy of the rule (`click/validation/portability.py:696-745`).
- **Tumbler's `PLCDateTime` exports 6 steps more than CLICK's own CSV** (128 against 122, laddercodec `steps()`).
  One rung is probably laid out differently. Found by bob/lc011 (2026-12-09).
- **No public step count.** #201 removed `estimate_steps`. Validation uses the internal `program_steps()`
  (click/ladder/_exporter.py:127). A user counts with `laddercodec.steps(laddercodec.read_bundle(dir))` after
  `bundle.write(dir)`. Add a wrapper only if someone asks.
- **The step-count test covers a mapped program only** (tests/click/test_steps.py:274, from bob/lc011's review).
  Add an unmapped one, which draws stand-in cells.

- **`TagMap.validate()` raises RuntimeError on two NOP branches after a coil.** `with rung(x1, x2): out(y1)`, then
  `with branch(): nop()` and `with branch(x3): nop()`. The export's normalizer raises "nop() ends its rung, so a
  branch(...) cannot follow it" (core/rung.py:143, called from click/ladder/_exporter.py:490), and validate catches
  only `LadderExportError`. Found by bob/validate-layout (2026-12-09), and reproduced on main 2026-12-10. The fix is a finding, or a `LadderExportError` from the normalizer.
- **A link comment on a slot with no nickname is lost.** The nickname reader parses the comment's tags (`[link=...]`,
  `[external]`, `physical` and the rest) only on a row with a nickname (`_row_comment`, click/tag_map/_nickname_io.py:822). A row
  with no nickname keeps the comment as plain text (:802-810). So a user who moves Prox from X002 to X005 in CLICK, and
  leaves `[link=Motor, on_delay=12s]` on X002, loses the link. The reload then drops it as "unlinked" with no notice.
  The orchestrator ruled on 2026-12-09 that the link belongs to the address. The reader should parse the tags of a
  row with no nickname and pass them to `slot()`, which already accepts `link=` and the other fields. ClickNick then
  makes its linked_feedbacks agree, and clicky holds an xfail check for the case.

- **A system command written by patch or over Modbus applies one scan late.** Patch `rtc.new_year4=2040` and
  `rtc.apply_date=True`. `year4` is still 2026 after scan 1 and 2040 after scan 2. `_prepare_scan` runs
  `on_scan_start` (runner.py:5221) before `apply_pre_scan` (:5250). Reproduced on 2026-12-10.
- **An import loses some comments and nicknames.** It loses the comments of named addresses and of named structure
  rows, and the nicknames of `:udt` rows.
- **A timer in a `:block` or `:udt` cannot be imported** when `on_delay` uses it. The import raises `ValueError`,
  because two tags have the name.
- **An import never shows `mapping.structure_warnings`.** So a group that imports as separate tags does so silently.
- **An import can write mixed defaults as `auto(start=5, step=-5)`.** The values are right, but hard to read.
- **A Copy with its own `termination_code` imports to code that fails.** A hand-made CSV cell
  `copy(15,TXT1,termination_code=$0D)` imports as `copy(15, TXT1, termination_code="\r")`. `copy()` takes no such
  keyword, so the build raises `TypeError`. `copy(Fh,TXT1,termination_code=$0D)` does the same. Checked on main
  2026-12-07. Only a hand-made CSV has this form.
- **A program that reads the clock as SD21 can't export.** It reads SD21 in a contact and block-copies SD21..SD26.
  The import turns it into `system.rtc.month` plus `sd.select(21, 26)`, and the export refuses that with
  `CLK_ADDRESS_IDENTITY_CONFLICT`. `allow=` exports it. A ClickNick user reported it on 2026-12-03, and it reproduces
  with a made-up program on 130f1e4. Sam has not asked for a fix. [Sam]
- **Import warnings point at api.py, not at the caller's line.** The `stacklevel` differs from warning to warning in
  click/codegen/analyzer.py. `skip_file_prefixes` would fix it, but it needs Python 3.12.
- **The DAP launch notice lists `undecoded()` rungs but not `raw()` ones** (dap/handlers/lifecycle_launch.py).
- **A bare `convert=to_text` raises `AttributeError` at validate and export** ("'function' object has no attribute
  'mode'"). It builds and steps. `to_binary` works without brackets. laddercodec never writes the bare form, so this matters least.
- **`to_text(hex=<count>)` has no upper limit.** `to_text(hex=40)` exports a constant of 40 digits, and laddercodec
  accepts it. A CLICK reading of the Copy field's limit would set one. [CLICK]
- **`patch()` and `force()` accept a name that no tag has,** and change nothing. An example is "SD21", which is now
  `rtc.month`. clicky asked that they raise (2026-12-03). First check what relies on it. That may be names that a
  program makes later, the soft PLC or DAP. It was offered to Sam as its own change. [Sam]
  - A force or patch by the CLICK nickname of a system point, such as `_RTC_New_Month`, said "Unknown tag". On a
    bare `PLC` it now passes silently, like any unknown name. Check the DAP and TagMap paths. Low priority.
- **Review the build refusals of forms that CLICK accepts** against Sam's ruling on surprising forms (under "Standing
  rulings").
- **Text-past-bank messages say that CLICK's Copy refuses text past TXT1000 (OBJ-003).** For a hex constant no one
  has typed it in CLICK to confirm it.
- **Validation reports a bad immediate edge or compare twice** on a rung with a branch under it. `out()` has done the
  same for longer. The export is refused either way. Also, the type hints of the pin methods do not list
  `immediate()`.
- **`run()` and `step()` disagree on a rung that turns on SC50** (`system.sys.cmd_mode_stop`). With `math(ds[1] + 1,
  ds[1])`, SC50 on at DS1 == 50 and a copy of SC11, 200 `step()` calls end at scan 149 and `run(200)` ends at scan
  200. That breaks "equal stepping or decline". Reproduced on main 2026-12-10, without the SC11 copy.
- **Two bank sets in one program.** `CompiledPLC` fills the pointer array of one set only, DS included.
- **The jit declines every pointer into SC or SD.** It could skip the decline when a pointer's choices reach no
  system slot.
- **A DAP test failed once in CI** (3.11, #171, 2026-12-03).
  `test_data_breakpoint_hit_condition_triggers_on_every_nth_change` failed at its second continue. Two causes are
  possible, and neither is proved:
  - `handle_request()` sends queued events before its response, so a fast stop lands in the messages that the test
    throws away.
  - `on_continue()` (dap/execution_flow.py:87-99) starts no worker while the last one is still ending, so a continue
    sent right after a stop is lost. This one would also affect VS Code users.
- **An export can take a hand-written block for the bank that has its name.** With `TagMap({L[1]: ds[101]})`, where
  `L` is `Block("T", ...)`, a false T1 row or a second `CLK_NICKNAME_TOO_LONG` finding can appear. A 2026-12-10
  probe with `Block("T", INT, 1, 10)` showed no false T1 row, so the repro needs the exact case. Skip a slot whose
  tag is mapped to another address, by the TagMap or by `_hw_alias`.
- **The conformance page lists only two known differences.** Move these to it, and off this list (the orchestrator,
  2026-11-28).
  - A decimal Math whose formula is only a DF stores the DF's -0.0 as +0.0 on a CLICK. pyrung keeps
    -0.0, as v0.18.1 did. `+ DF110` stored -0.0 on a CLICK. If a conformance case or a test ever pins this
    form, it expects pyrung's -0.0 and cites Sam's ruling.
  - The P1AM-200's floats have about 22 bits of precision (circuitpy.md:269), so the generated code.py computes a decimal Math's integer steps as exact ints.
    A zero that it stores in a Real can then be +0.0 where a CLICK stores -0.0. The desktop runners compute in
    doubles and match. docs/dialects/circuitpy.md already says so.
  - `3 ^ 41` into a DD stores 8192 less on a CLICK than the low bits of the nearest double. CLICK readings showed
    the rest of a CLICK's power model, which pyrung follows.
  - The decimal export writes `-DF1 * 2` as `( 0 - DF1 ) * 2`. With DF1 = 0.0 the first stores -0.0 and the second
    +0.0, so a re-import computes another zero (hex-minus-export HANDOFF, probed 2026-12-10). The sign-of-zero
    ruling covers it.
- **The formula parser's node classes.** `pyrung.click` exports `parse_click_formula` and `Formula` but not the node
  classes, such as `BinaryOp`. Export them if ClickNick needs to check a node's class.
  - ClickNick's Review Changes compares each Math formula as `pyrung.click.parse_click_formula(text, hex_mode=)`
    parses it (ClickNick #205). Keep its name, its None for an unconfirmed pair and its `ValueError` the same into
    the next release, or tell the clicknick session.
- **The jit declines a scan that calls a helper with a default argument.** Three CircuitPython helpers take
  `flags=None`: `_abs_int`, `_permissive_math` and `_permissive_op` (circuitpy/codegen/_helpers.py). The
  tracer in core/scan_trace.py declines any function with defaults, so such a scan runs on the compiled kernel
  instead.
- **The jit declines a Math power with a variable exponent.** Let `math.log` into scan_trace's `_PURE_MATH`, so that
  the scan traces. The released 0.20.0 declines it.
- **On the live socket, a new frame request merges into one already queued.** `_request_state_frame` (dap) keeps the
  earlier place in the queue. If a Modbus write queued a frame and a live `step` then pauses the worker, the step's
  frame goes out at the earlier place, and the worker's frame comes after it. [nothing]
- **A force on an unused address is lost at a reload.** Each ClickNick Write reloads, and the new runner does not know
  the tag, so the force goes. This is read in the code, not run. The links design holds such a force until a rung
  reaches the address, so the links build fixes it. [nothing, with links]
- **A force on an unused Bool address is not type-checked.** A force on a name no rung uses stores 5 as given
  (probed 2026-12-10), because the tag has no type until a rung gives it one. Under the links design the force is
  held until a rung gives the tag a type. Check the type then. [nothing, with links]
- **More checks show the caret under the first match only.** #103 marks the refused argument in each copy-family
  finding. Every other check marks its token with `caret_of` (`core/validation/render.py`), which finds the first
  place the token appears in the call. That can be the wrong argument. The callers are in `choices_violation.py`,
  `cmp_conditions.py`, `physical_realism.py`, `math_conditions.py`, `rung_conditions.py`, `wait_escape.py` and
  `pointer_default.py`, some through `site_frame` in `_common.py`. The family branches that moved checks to
  laddercodec fixed none of these callers. Their fix is unplanned.
- **The kernel declines an `IntFlag` constant.** Stepping stores its number (`Fl.A | Fl.B` gives 3), so the kernel
  could compile it as it compiles an `IntEnum`. The decline is safe and only costs speed, so this is unplanned.
- **Extra brackets in an exported `math()`.** The export brackets every operation inside a `math()` formula, whatever its
  precedence (click/ladder/translator.py, the `BinaryExpr` branch of `_render_expression`, lines 798-824). CLICK's `SD20 * 10000 + SD21 * 100 + SD22`
  comes back as `( ( SD20 * 10000 ) + ( SD21 * 100 ) ) + SD22`. So a paste writes the extra brackets into CLICK, and a long
  sum passes CLICK's formula length limit (OBJ-1008) sooner. ClickNick's Review Changes no longer shows such a rung
  as changed, because it compares formulas by their parse (ClickNick #205).
  Bracket an operand only when its precedence is lower than its parent's, or equal on the right of `-`, `/`, `MOD` or
  `^`, and keep the `( -5 )` sign rule. Check that rule against how CLICK reads a formula back first. [CLICK]
- **Dead compare tables in `click/capabilities.py`.** Only a test reads `COMPARE_COMPATIBILITY`,
  `COMPARE_CONSTANT_COMPATIBILITY`, `compare_compatible()` and `compare_constant_compatible()`. The bank sets they
  use (`_HEX_`, `_NUMERIC_` and `_TEXT_COMPARE_BANKS`, capabilities.py:26-28) go with them.
- **The CLICK profile layer serves only the Done-bit check.** Merge `HardwareProfile` and its helpers into
  `_evaluate_done_bits` (click/validation/hardware.py). `TagMap.validate()` takes `profile=`, so its signature changes.
- **devtools/ckp_check.py reads nicknames.csv as UTF-8** (:138-139) with `errors="replace"`, and the file is now cp1252.
- **`_send_receive_cell` picks "send" or "receive" by the class name** (click/ladder/instructions.py:686). A renamed
  class would make it say "receive". Use `isinstance`.
- **`ladder_to_pyrung()` raises `ValueError` on every XD and YD operand,** such as `copy(DS1,YD5)`, which the export
  writes. `_OPERAND_PREFIXES` (click/codegen/constants.py) has no XD or YD.
- **The graph panel's slice ignores the call-site rule.** Sam's coordinating session ruled on 2026-11-18, under Sam's
  rule that the views should not surprise a user, that the panel should match the console.
  - The panel computes its slice in JS (`computeSliceLocal`, graphPanel.js) over the graph of the active file. So it
    does not stop at a call rung's condition as the console does, and it can't see a call rung in another file.
  - The fix is for `performSlice` to ask the adapter for `pyrungSlice` through the extension host. That restores the
    `sliceResult` relay.
  - `on_pyrung_slice`'s edge filter (dap/handlers/graph_slice.py:249-264) needs a second fix. It drops the edge from a call
    condition to its call rung, because the call rung writes nothing. The condition would show as a node with no
    edge. Keep that edge, and add the rung to `slice_rungs`, when the rung has `calls`.
- **The debugger shows a part of a rung that the scan never reached as "ran" or "false".** After a fired
  `end_early()` inside a rung, the debugger draws the trunk after it as enabled, and a branch after it keeps its old
  state. `return_early()`, `break_loop()` and `continue_loop()` do the same. The fix needs a "not reached" region
  state that the extension draws. The end-early debugger review found it (item 2 of
  `pyrung-wt/buildbot/jobs/end-early/REVIEW-DAP.md`).
- **`cause()` and `effect()` never name a return or END guard as an enabler.** A coil that falls because an
  `end_early()` went off shows no cause in the END guard. `return_early()` has the same gap. The code is in
  causal/recorded.py and why.py (item 4 of the same review).
- **Breakpoint conditions share no rule with the Watch.** `compile_condition_for_breakpoint` resolves no choice labels
  or `Pump.State` aliases, and a condition on an unknown tag never fires. Its users are breakpoint conditions,
  logpoint conditions and data-breakpoint conditions (monitor_data_breakpoints.py:171). They should share the Watch's
  rule, with labels looked up at evaluation time because breakpoints outlive a reload. `to_conditions` (how() and
  causal) resolves labels but raises KeyError on a `Pump.State` alias.
- **A For body rung with branches imports to code that fails.** The import writes `branch()` inside `forloop()`, and the DSL refuses it ("branch() is not permitted inside forloop()"). A NOP leg beside a coil hits it, and so do two coils on branches.
- **A PDG cached before a later TagMap may go stale.** `_cached_graph` (core/program/context/_program.py:87-103)
  now drops a graph when `metadata_edits()` changes, and a probe got a new graph after a `TagMap`. Check that the
  new graph's `writers_of` names the mapped writers, then delete this line.
- **CircuitPython codegen hides a tag mapped straight onto `yd` from Modbus** (`TagMap({OutWord: yd[1]})`, as
  docs/dialects/click.md:240 shows). Fold the slot into the Y bit image, or refuse the mapping.
- **Loop coverage.** The guarded loop declines a Copy to text through a DS pointer, and a read through `dd[ZERO]`.
- **reload NB3.** A leg-only edit fires at most once on the reload scan. Put legs into the `_match_sites` identity.
- **A stuck-bit false positive** on a For over a constant-fed count.
- **Leftovers from the timing work.** `pilot_events(And(...))`. Block `_tag_cache`. "X False via OTE". A raising
  opaque avoid escaping lockstep. `_set_time_mode` mid-run replay. Realtime
  dt as a Fraction. DAP Memory shows `_frac` in ns.
- **The loop corpus's bookkeeping.** Its ~70k checked scans can prop up `fold_check.vacuous()`.
  `production_constants` (tests/conformance/loop_corpus.py:55) is re-run under `--fold-check`. `PARTS_THAT_DECLINE` records only the
  first reason. `ledger stop not judged` is missing from `_SKIPS_LISTED_BY_TEST`.
- **DAP reload.** A Block in a module outside the program folder survives a reload, so re-running
  `slot(addr, default=new)` raises the conflict error.
- **`cause(tag, to=nan)` says unreachable** on a NaN the program reaches. For `math(Source * 1.0, Mid)`, the crossings
  reverse turns `Eq(Mid, {nan})` into an empty set (core/analysis/crossings/, which pilot shares). Reproduced
  2026-12-10.
- **`repr(plc.tags)` depends on which slots were asked for,** so `<not read yet>` shows for different slots on two
  PLCs. Display only.
- **effect() raises TypeError after a slot rename between scans.** `effect("Src", scan=2)` gives "'>' not supported
  between 'NoneType' and 'int'".
- **`history.at(root)` may replay inside a parent epoch** when the records reader checks a fork root that isn't
  cached. Rare.
- **CompiledPLC did not finish a `send()` or `receive()` to the soft PLC within 20 s** in one
  probe (2026-11-28). Check whether it ever finishes.
- **send_receive wrappers rebind `backends.ClickClient` on every call** (send_receive/_core.py). A test that patches
  `_core.ClickClient` leaks the fake into `backends`.
- **Comments left from the records work** in coast_run.py and rung_firings.py. The old line numbers now point at
  plain code, so find the comments again by grep, or drop this line.
- **The P1AM runtime module never imports `random`.** render_runtime.py:36-39 writes `pyrung_rt.py` without it, and
  `_rand_draw` (codegen `_helpers.py:413-423`) calls `random.randint`. code.py imports from `pyrung_rt` when the
  program has a Modbus server or client (generate.py:151). So `randint()` with a tag bound raises `NameError`
  on the board. Confirmed by generating the code on 2026-12-10, not run on a board.
- **The P1AM code does not save a retentive Block slot that only a pointer reaches.** A pointer adds the block's array
  but no tags, and retentive tags come only from `referenced_tags` (circuitpy/codegen/context.py:419-424). `load_memory()` and `save_memory()` loop over
  `ctx.retentive_tags` only (render.py:694-704, :772, :807). To reproduce, write a `Block(retentive=True)` only
  through `copy(5, b[P])` or `fill(5, b.select(a, z))`, then read code.py's `save_memory()`. Reproduced 2026-12-10.
- **A contact on the Done bit of a debounce, flasher or timed Out-coil timer is always off,** because those coils
  never write Done. No CLICK finding warns about it (probed 2026-12-10 on a debounce).
- **A program that stops itself.** After the stop, `run(n)`, `run_for` and `run_until` keep scanning. Repeated
  `step()` restarts the PLC. "Auto-restart from STOP" in docs/guides/runner.md covers only a stop made before the
  call. Reproduced 2026-12-10. `run(10)` and `run_for` keep scanning, and repeated `step()` alternates stop and run.
- **`simplified()` orders every subroutine rung after all of main** (simplified.py:495-497). A subroutine called
  from rung 1 that writes Y should resolve before rung 2 reads Y. No run has shown a wrong answer yet.

Found by the 2026-12-10 sweep of the job notes:
- **An `IntEnum` default breaks the P1AM code.** `Int("E1", default=E.A)` used in a `copy()` makes
  `generate_circuitpy()` raise "Generated source is invalid: invalid syntax". The codegen writes
  `repr(tag.default)`. Probed on main (conformance-round2 LEDGER NB-A).
- **`map_to` takes a tag whose type differs from its block's.** `Bool("B").map_to(Block("D", TagType.INT, 1,
  10)[2])` raises nothing. Probed on main (parse-sweep LEDGER:10, parse-packing REVIEW:29).
- **A range in `immediate()` passes the function gate where a plain range does not.** runner.py:733-738 returns
  True for `RangeArg(immediate=True)`, and its comment says nobody has decided which answer is right. Readers that
  may skip `immediate()` the same way: `_ranges.fixed_tags`, `pack._plain_tag` and search.py:66 (parse-sweep
  LEDGER:64, cleanup-b REVIEW N2). Sam (2026-12-10): ask a CLICK which forms it accepts (clicky). The answer likely
  becomes a laddercodec rule, and pyrung then follows it. [CLICK]
- **pyrung keeps its own copies of pyclickplc facts.** `_BIT_BANKS` is repeated in families/coils.py:35, copy.py:112
  and math.py:62. `HEX_CONSTANT_BANKS` is built by hand (capabilities.py:56). The bank-name lists, timer and counter
  pairs, value limits and `_hardware_tag`'s SC/SD types are copies too. pyclickplc 0.13.0 exports them
  (pyclickplc-dedup LEDGER).
- **Two refusals the DSL may no longer reach.** translator.py:652-662 refuses a quote among other characters in a
  Fill, and click/ladder/instructions.py:~303 refuses a Fill of several characters. Check whether they are dead,
  then delete them (char-invariant REVIEW R2-N1, R2-N3).
- **A fork or how() taken before the first scan may lose `set_rtc()`.** It would also make how_compare's rtc row
  read the wall clock (parse-lock REVIEW:229). A probe could not show it, because RTC values are computed on read.
  Reproduce it first.
- **A send/receive finding prints the stored index.** The call line shows `remote_start='XD2'` for XD1 while the
  caret says XD1. `_addresses_for_count` (send_receive/helpers.py:32) counts XD and YD by raw index. Its effect on a
  simulated transfer is unchecked (lc-sendrecv review).
- **`walk_program` reports a drum's `outputs` and `events` as `Unknown(tuple)`**, so it reaches none of their tags
  (parse-readers REVIEW-b). Unverified on main, because the walker moved.

## CompiledPLC writes read-only system registers

- `CompiledPLC` lets a rung write a read-only system register, such as `copy(1, sd[21])`. `PLC` refuses it on every path, including a long `run_for`.
- Sam ruled on 2026-12-04 to leave it and note it. No user builds a `CompiledPLC`, and PLC's long-run path already declines such programs.
- A strict xfail in `tests/click/test_system_slots.py::test_a_write_to_a_read_only_register_is_refused[compiled]` marks the gap.
- Fixing it means a check at every kind of write in the kernel codegen, plus a rollback of the scan's partial writes.

## Jit: fault flags as hook keys

The fault flags are hook keys (`_HOOK_KEYS` at scan_trace.py:1848, `_HOOK_CELLS` at coast_run.py:992), so a trace in
which a flag moves is declined. The scan-start hook never touches them once present. They could leave both lists
while `scan_start_is_quiet` still requires them present, which also drops its per-scan `all()`. It needs the fold
stage. [nothing]

## Shelved

Sam's ruling of 2026-11-28 puts these CLICK edge cases and rare forms on hold (see "Standing rulings"). None gets a fix, a PLC round
or a question to Sam until he reviews this list. Each line gives the case and how to reproduce it.

- **System tags that pyrung never writes.** A CLICK changes `fault.plc_error` (SC19) and `fault.code` (SD1), and its firmware version (SD5-SD8) is not 0. pyrung leaves all of them at 0, so the facts hold them at 0. Read them on any pyrung PLC. A change would also add them to `RUNTIME_VALUES`.
- **No watchdog stop** (Sam, 2026-11-17). pyrung runs a For loop of any length, and a CLICK's watchdog stops a scan that runs too long. A CLICK finding could estimate a For loop's work (iterations x body) and warn past a threshold. `with forloop(30000):` around `math(ds[1] + 1, ds[1])` runs all 30000 passes in one scan.
- **`SUM ( Y015 : Y021 )` across the Y gap.** pyrung exports `y.select(15, 21).sum()` that way, because the aggregate check lets bit banks pass. No CLICK has read what it sums.
- **Part modbus_raw: the Y gaps in slots 2 to 8 and `fc15_y_gap`.** No CLICK has run them (readings.toml:1979 has
  an entry for `fc15_y_gap`, so check this claim first). They write outputs, so they need `PYRUNG_CONFORMANCE_OUTPUTS=1` and Sam's go.
- **`flag_boxes/ton_ctu_by_pointer` (part follow_flags) can't tell whether a TON or a CTU clears SC44.** A new case would keep SC44 raised on every scan, with a pointer copy that faults on each scan, and put a TON or a CTU box alone after it.
- **A TD write.** A CLICK was read dropping the whole ms that a timer had counted before the write. Two more things are unread. One is whether a CLICK keeps the fraction of a ms. The other is what a ladder `copy()` into `Timer[4].Acc` does on the scan that the on phase ends, in `flasher(Beacon, on=(Timer[3], 500), off=(Timer[4], 500))`.
- **A Copy of the positive quiet NaN 7FC00000 from a DF into a DD.** A CLICK was read storing -2147483648 for the NaN FFFFFFFF only. pyrung stores -2147483648 for every NaN.
- **CLICK v4 send and receive forms.** Their questions go into laddercodec's Send and Receive grids. No CLICK has been read at request time when the DS register of a `device_id` holds an ID out of range, as in a `send()` to `ModbusRtuTarget(..., device_id=DriveId)` with DriveId holding 300. pyrung passes the value on as it is.
- **An undecoded marker inside a For loop.** `ladder_to_pyrung()` refuses laddercodec's undecoded marker between `for()` and `next()`. pyrung drops every rung after a marker when it builds the program. Inside a For loop that is wrong, because the stop would apply only on the scans that run the loop. To reproduce, put laddercodec's `marker_rung()` (laddercodec.undecoded) between a `for()` rung and its `next()` in a main.csv, as tests/click/test_undecoded.py builds its CSVs, and import it. Support needs an "end the scan" stop in every place that handles a subroutine return. Build it only if a user's project hits it.
- **What a program loses after an undecoded marker.** The rungs after the marker are in the generated source but not in `Program`. So a breakpoint on one does not bind, and `check()`, coverage and the DataView don't see them. Import a project with a marker and set a breakpoint below it.
- **A Fill of a Windows-1252 character into TXT.** `fill("€", txt.select(1, 2))` builds, runs and stores 80h in each TXT. The export writes it as `fill("€",TXT1..TXT2)`, and `fill("é", ...)` the same way (checked on main 2026-12-07). The CLICK round that would read what a CLICK stores for the Fill of `€` is shelved, so pyrung keeps assuming 80h.
- **A TXT Copy of a character that cp1252 lacks.** pyrung refuses `copy("Ā", TXT1)` at build, and laddercodec's kept_text accepts any character from U+0001 to U+FFFF. The two need not agree (standing ruling).
- **`copy("é", TXT1)` exports quoted,** as `copy("é",TXT1)`. No CLICK has read what it stores. Export the copy with `pyrung_to_ladder()` and read its row.
- **A bare TXT initial value with an edge space.** CLICK trims spaces, tabs, VT and FF at both ends of a bare value, and keeps a quoted value as written (`clicknick-wt/buildbot/jobs/csv-import/RESULTS.md:102-106`). `TagMap.from_nickname_file()` loads a bare ` a` as `" "`, where CLICK loads `a`. pyclickplc's `read_csv` does not say whether a cell was quoted.
- **A quoted NUL as a TXT initial value.** `_parsers.py` writes a TXT initial value that starts with NUL as an empty cell, and that rule stays (the pyclickplc session, 2026-11-28). No one has read whether a CLICK import keeps a quoted NUL. Import a nickname CSV with a quoted NUL initial value into CLICK, then read the TXT.
- **A hex minus sign before `*`.** `- 5h * DH1`, `- DH1 * DH2` and `- ( DH1 ) * DH2` warn on import. The model in `formula_values.py` reads hex values from -FEFF0100h to FDA93880h only. A CLICK was read computing whole products of FFFFh values, and computing `- DH1 * DH2 MOD 7h` as -1. Wider bounds would move the pairs into `SAME_VALUE_ON_PLAIN_OPERANDS`.
- **`READ_FORMULAS` matches a whole tree, addresses included** (the clicknick session, 2026-11-28). `parse_click_formula("- DH431 * DH432", hex_mode=True)` parses, and `- DH1 * DH2` returns None. If the value model in `formula_values.py` finds that both groupings agree over its grid of values, the pair joins `SAME_VALUE_ON_PLAIN_OPERANDS` by shape and `READ_FORMULAS` goes.
- **A decimal plus before a function, a pointer, PI or another sign.** `+ SQRT ( DF1 ) * DF2`, `+ PI * DF2` and `+ DS[DS1] * DS2` warn on import, because no reading puts a plus there. A CLICK case would run `+ SQRT ( DF110 )` and `+ PI * DF110` into a DF, with -0.0 staged in DF110.
- **Math pairs read in one mode only.** The pair lists in `click/codegen/formula.py` have no mode, and pyrung assumes that one parser sets the order in both modes. Two pairs, MOD MOD and `/` MOD, were read in both modes, and each ran left to right in both. Most other pairs were read in one mode only. For example `7 MOD 4 + 1` was read in decimal only, so pyrung assumes the same order for `7h MOD 4h + 1h`.
- **A four-operand hex chain warns on import,** even where its groupings agree. `DH1 OR DH2 AND DH3 OR DH4` warns, because no CLICK has read OR OR, though either grouping gives the same value. No value is wrong.
- **A Math step past 2\*\*53 rounds to a double.** The rounded value can land just past an exact corner, as in `13 ** (A + 15)`. No false domain has been found.
- **`send()` drops the Send function code on import.** A one-register run sends FC06, and a 2-Char TXT send exports as FC16 with count 2. The bytes on the wire are the same, and a user has no way to ask pyrung for FC06.
- **`X0001` is read as X001.** pyclickplc's address parser accepts leading zeros. `force X0001 true` forces X001 and echoes `Forced X0001=True`.
- **A padded TCP address.** `ModbusTcpTarget` keeps `010.002.003.004` as typed in the CSV, the import, the runtime and the CircuitPython host. A CLICK and laddercodec 0.5.0 read it as `10.2.3.4` (not rechecked on 0.11.0). On Windows `getaddrinfo` fails on it, and `inet_aton` reads `010` as octal 8.
- **Forms that build and write nothing.** `forloop("0")`, `forloop(randint(df[1], 5))`, `shift(x.select(17, 20)).clock(...).reset(...)` and `fill(5, x.select(17, 20))` build and run on 0.20.0 (`forloop("0")` still does on 0.24.0). bob/build-refusals found that they write nothing. Sam's fault-only ruling (2026-11-19) refuses such a form at build. Before a refusal, run each form over several input values and check that none writes. The full cases are in the r4 section of `pyrung-wt/buildbot/jobs/build-refusals/REVIEW.md`.
- **Forms that build and raise in the scan.** `rung(DS1 + None > 5)`, `DS1 + [1]`, `DS1 + (DS2 > 1)`, `DS1 + 0 > None`, `math(ds[1] + [ds[2], ds[3]], c[5])`, `math(sqrt(ds.select(1, 3)), df[5])` and `run_function(f, ins={"a": ds[1] + None})` raise `TypeError` on `PLC` (`CompiledPLC` raises `UnsupportedValue`). A run on 0.20.0 confirmed the None, list, `sqrt()` and `run_function()` forms. Merging `refuse_text_operand` (condition.py:167) with `_bad_part` (operands.py:1209) into one check when each expression node is built would refuse them all. `test_pilot_avoid_raises` relies on the None form.
- **`forloop(TXT1)` raises `ValueError` in the scan** on every runner and every version.
- **A pointer range that changes length in the scan.** `pack_bits(c.select(1, ds[100]), ds[5])` with DS100 = 40 raises `ValueError` in the scan on `PLC` and `CompiledPLC`. So do `unpack_to_bits()` with a range that is too long and `blockcopy(ds.select(1, ds[100]), dd.select(1, 3))` with DS100 = 5. pyrung's CLICK check allows a pointer only in `copy()`.
- **Integer growth in a rung expression.** `rung(DS[1] << DD[1] > 5)` with DD1 = 2^31-1 builds a 2^31-bit int on every scan (0.05 s, 357 MB peak). A product of two such values runs for minutes, and `lsh()` takes the same path. `CompiledPLC` raises `OverflowError` on a huge Dint product outside a Math, where `PLC` gives 0.0 (circuitpy/codegen/compile/_primitives.py, ~243-285). The fix would bound every int operation in a rung expression to the double range, not one operator at a time.
- **A decimal Math of an Int into a Word.** `math(ds[1] + 1, dh[3])` builds and runs, and pyrung's CLICK check refuses it (bank-not-allowed). A decision would follow the Real-into-Word ruling.
- **A Real Math into YD0u.** pyrung's CLICK check accepts `math(df[1], yd0u)`, and the build refusal of a Real Math into a Word rejects it.
- **A pointer range adds no type to a `math()` mode.** `infer_calc_mode` (core/instruction/calc.py) finds the hex type of `dh.select(1, 2)` in `math(dh.select(1, 2), c[5])`, and finds no type in `dh.select(DS100, DS101)`. The mode stays decimal either way. So only the CLICK family findings in click/validation/families/math.py could tell the two apart.
- **A text constant of several characters that holds a control character.** `copy("A\nB", TXT1)` has no CLICK spelling, because a CLICK reads a `$hh` code only as the whole source. The export writes the raw byte. Under the one-table ruling the fix is a portability finding that suggests one Copy per character.
- **`send()` of Int tags to a remote TXT builds,** then sets the error bit on every scan, because pyclickplc refuses the value.
- **An aggregate outside `math()` gets one finding only.** A `.sum()` in a `copy()` source or a compare is reported as `CLK_EXPR_ONLY_IN_MATH`, and the range check does not run on it. The export still refuses a scattered range there.
- **Validation passes two forms that the export refuses.** They are a `send()` or `receive()` with `target="plc"`, and `fill(5, txt.select(1, 1))`.
- **No validation finding for a character that cp1252 lacks** in a comment or a unit, as in `Int("A1", comment="温")` mapped to DS1. Writing the nickname CSV raises, and its message names the address. The ladder export passes. A nickname such as `温度` gets a `TagMap.warnings` entry only.
- **The blockcopy-of-one hint gives two fixes that disagree.** For `blockcopy(ds.select(1, 1), ds.select(5, 5))` it prints laddercodec's advice ("Write an end above DS1") and then pyrung's ("Use copy() for one register").
- **CLICK import of a Break, Continue or For/Next that CLICK refuses** (C000B, C000C, C010F, C0110, C010D). Edit an exported CSV to hold a Break with no contact, or one outside a loop. `ladder_to_pyrung()` imports it, and the generated code raises "break_loop() works only inside a forloop" with no CLICK code.
- **A fraction constant exported into DH or YD.** CLICK accepts `copy(1.5, DH1)`. No conformance case records what it stores, though docs/dialects/click.md says that a CLICK drops the fraction.
- **A compare contact does not spell a Real of 1e7 and up as a Copy does.** Copy and Math now write 123456789.0 as `1.234568E+08`, as CLICK saves it. A compare contact still writes `DF4>123456800.0` (checked on main 2026-12-07). No CLICK has read how it saves a Real in a compare. laddercodec keeps a compare's Real as typed.
- **A whole Real constant in a Math is spelled differently from CLICK.** CLICK saves `1E5` in a Math as the integer `W100000`, and laddercodec writes `F100000.0` on purpose. laddercodec acknowledged the gap and keeps it (2026-12-05).
- **Text stores.** A text into a logical block mapped mid-bank stops at the block end with CLK_TEXT_PAST_BLOCK, where a CLICK counts on into the bank. `Msg = Block("Msg", TagType.CHAR, 1, 3)` mapped onto `txt.select(10, 12)`, with `copy("ABCDE", Msg[1])`, shows it. Two more cases are open, with no example on file. They are a text store in a structure field past the structure, and an import round trip of a compare across a UDT boundary or onto padding.
- **The weak `_pyrung_hw_slot`** frees with the bank when the TagMap and ClickBlocks are dropped, and a store then faults. To reproduce, drop the TagMap and the ClickBlocks while a PLC runs, collect garbage, then step a scan that stores to the mapped tag.
- **CircuitPython codegen corners.** A Char whose name holds a newline gives "unterminated string literal". The codegen never writes `_rand.N`, so a rung that reads a `randint()`'s `.tag` sees only its default. Its validation has no immediate checks, so a contact on an InputBlock element, or a coil on an OutputBlock element, gets no finding. Two `ClickBlocks()` calls give one bank two arrays, so after `copy(22, ds2[ptr])`, `copy(ds[ptr], Seen)` gives 22 in the core and 0 in code.py.
- **A `randint()` whose expression is garbage-collected** while a rung reads its `.tag` is drawn by neither engine. To reproduce, read `randint(1, 5).tag` in a rung, keep no reference to the `randint()`, collect garbage, and step.
- **`ClickDataProvider._resolve_xy_slot` raises for the XD and YD registers between the documented ones** (data_provider.py:258). The P1AM code maps them onto XD1 and YD1. Check against the 2026-11-10 modbus_raw readings first.

- **The analyses negate an ordered compare on a Real as its opposite.** Not `X > 5` becomes `X <= 5`, which is wrong when X is NaN. The sites are `simplified._negate` (simplified.py:995), core/crossing.py:275, validation/sat.py:65, validation/_common.py:1304 and pilot/corrections.py:1532 and :1640. The DSL refuses `~(X > 5)`, so the repro needs a negation the analyses build, such as a compare under `Or()` in a NC branch. Patch a Real to NaN and compare `simplified_forms()` with stepping.
- **`simplified_forms()` resolves a read from the writer's last write** (`written_before`, simplified.py:457). Take a rung that writes T, reads T and writes T again. `simplified_forms()` resolves the read from an earlier rung, and stepping gives the rung's own first write.
- **A one-bit range of `sc` reads 0 in pyrung.** On a CLICK `sc.select(1, 1).sum()` reads the live SC1, as the Math advice text says (click/validation/families/math.py:150-157). A program that writes the form gets no finding.
- **The avoid text quotes a tag operand.** `_render_avoid_expr` prints `{expr.operand!r}` (runner.py:895), so a stop prints `Count > 'Unk'`.
- **A Block name clash** (not checked on main). Two Blocks with one name, or `"A"[10]` beside `"A1"[0]`, give one slot two values, 4 on `PLC` and 0 on `CompiledPLC` and in code.py. The P1AM code does not serve over Modbus a raw bank register that only a pointer reaches (render_modbus.py ~96).
- **The guarded loop's read check uses `==`** (coast_run.py, not checked on main). A read that moves from 1 to True, or from 0.0 to -0.0, counts as unchanged.
- **Import and refusal corners of boxes.** None is checked on main.
  - The box-with-pins refusal suggests `.continued()` inside a forloop body.
  - A box on a lone branch comes back as `rung(A, B)`.
  - `Rung(x1)` with `branch(x2): out` twice comes back as `rung(x1, x2)` with two outs.
  - A C000A CSV imports and then fails at build.
  - The order-dependence finding says "in the same rung" for a continued wire.
- **A hand-drawn wire through B that splits at C imports as `.continued()`.** The row is `R,-,-,T:C2`. The analyzer read only row 0, columns A and B (the old `_has_wire_trunk`, which is no longer in src).
- **`Blk[P] > "A"` gets no `CLK_TEXT_ORDER_COMPARE`.** The check misses an ordering compare of a pointer-indexed Char.
- **Drum questions no CLICK has answered.** Does a retentive drum's completion flag survive STOP -> RUN? What does a jump to a bad step do on the scan the rung returns? Is the event edge spent on that scan?
- **Timer and flag questions no CLICK has answered.**
  - A debounce's off TD is frozen and its on preset is lowered. Does the TD count on from the frozen value or from 0?
  - What does a flasher's off TD hold on the last scan of an on phase?
  - What does the clamp flag read after a Fill into DS? No case reads it.
  - What does SD10 read for scans under 1 ms?
- **More forms that raise in the scan.** None is checked on main.
  - `fill(T[N], U.select(1, 2))` with N below the bank raises `IndexError` on `PLC`.
  - `forloop(T[N] / Z)` gives `NameError` at generation.
  - `forloop(Tag + Tbl[P])` builds and then fails.
  - A dynamic `search()` over a BOOL window raises `TypeError` on `PLC` only.
  - `shift(B.select(S, E))` out of its block raises `IndexError` on all six engines.
  - `copy(flag, w, convert=to_binary())` writes 0 and leaves SC43 set.
- **Inf and NaN in a few forms** (not checked on main). A bitwise operator in a condition raises on Inf or NaN. `randint()` with a Real bound of Inf or NaN crashes the input drain.
- **Store corners no CLICK has read.** `randint(65000, 66000)` wraps each bound into the Int range on its own, so it draws -536..464. `copy(inf, ch, convert=to_binary())` leaves the text and sets SC43 on every backend.
- **`rung_firings()` at the oldest kept scan returns `{}`** once one of that scan's columns is Unknown. The replay anchors at the floor. The repro below did not reproduce on 2026-12-10, so it may need a Real or Unknown column. To reproduce, build a PLC with `history=300` that runs `math((Phase + 1) % 4, Phase)`, step it 5001 times, then call `rung_firings(4600)` (runner.py:2166-2200).
- **A fork made mid-request keeps `busy=True`,** so it never gets the answer while its rung stays off. The DAP seek fork shows it.
- **A `run_function` body that sets `battery_present` ends True on `PLC` and False on `CompiledPLC`.** A projected `cause()` still lets a body step its own PLC, because projected.py:354 and :387 build a ScanContext with no runner.
- **Adding an edge to a leg changes when the leg samples its other contacts.** In a bare body, `.reset(Y)` reads Y at rung entry. `.reset(Or(Y, rise(Z)))` reads Y live.
- **Pointer-only slots.**
  - On `PLC`, STOP -> RUN loses a retentive slot that only a pointer reaches. The generated code keeps it.
  - In the P1AM code, a tag `map_to(ds[30])` with no pointer into DS reads 8302 over Modbus, unless `ds[30]` was indexed first.
- **Two `end_early()` facts no CLICK has read.** Does a CLICK accept END between For and Next? pyrung refuses it.
  What is END's step cost? (end-early HANDOFF section 6)

## Ideas, not scheduled

- **One condition representation.** There are two: `simplified.py` (1,323 lines) and the Constraint family with
  crossings/ (2,409). `GuardRequirement` wraps a Constraint with evidence, and the console parser is a front end that
  stays. Merging them is about 70 src files, 300 sites and 1.5-3k changed lines, plus 56 test files.
- **The plant pane release** (ClickNick). Printed temporary logic as CLICK coils (the old hold-text A3, prototype
  first). Suggesting `link=` and `physical=` (C): how() tries each bool kind against the outputs, a replay confirms
  it, and how() suggests the annotation without adding it. It suggests only when the logic is faster than a person
  can act. Printing a plant as its coil (B7) needs real T addresses, picked by the pane's snippet export. Still to
  name: a non-Bool rule's bit kind (`__set1__` proposed). See memory `project_clicknick_plant_pane`.
- **Faster project builds.** Sam asked on 2026-12-09 that building a program get faster, never slower, because it
  sets how quickly ClickNick opens a program and starts the simulator. Landed so far:
  - bob/build-speed (94d1c8d). `PLC()` walks the tags about 3x faster (8ff4373, 0.47 s to 0.16 s on the conformance
    program), and a quadratic scan in `unconditional_write_before_read` is gone (a9ed97d).
  - #200 (f930230). `validate()` lays out rungs with `lay_out()` and no longer writes CSV rows. The step limit and
    NOP-with-no-coil findings read those rungs. validate on the conformance program went from 16.6 s to about 8 s
    of CPU time.
  - #201 (1a0df8d). laddercodec owns the step count (`steps()`) and the 8,000-step check. pyrung's `CLK_STEP_LIMIT`
    finding reads `steps()` through `program_steps()`.

  Still open:
  - A real export still lays out each rung, then has `csv_rows(rungs)` lay it out again and read it back
    (click/ladder/layout.py:168-173). laddercodec 0.11.0 accepts Circuits in `csv_rows`, which lays each out once.
    Switch the export to pass Circuits. Check whether 0.11.0 holds laddercodec #225-#227 (read-back only when a
    cell does not read back on its own) and the build-time `FieldError` that `click/validation/fields.py` would
    take as a refusal.
  - Compare laddercodec's NOP rule (`no-coil`, `contact-feeds-only-nop`, both C0003) with the old
    `_evaluate_nop_no_coil`. A case only pyrung's rule caught goes to laddy, then to clicky.
  - A test of NOP locations on edge, immediate and Or-fed NOPs, deferred from #200's review.
  - Check that `CLK_STEP_LIMIT` still warns at 95% of the limit (validation/__init__.py:373-380). laddercodec's
    check has no such warning.
  - A `PLC()` cache across builds took a project's test run from 60.9 s to 45.4 s as a throwaway. That is an upper
    limit, and a real cache must keep each PLC isolated.
  - `check()` looks back over all earlier rungs (`return_early_guard_exprs`, return_guards.py:90 and :114). That
    takes 6.4 s for 2000 rungs in one main, and about 2.4 s on the conformance program.
  - `_capture_source` line lookups (core/_source.py:38) take up to 0.3 s.
  - ClickNick may import the CSVs twice. It calls `ladder_to_pyrung` from several services, and nobody has traced
    one open.
  - ClickNick calls no `TagMap.validate()` (grep on 2026-12-10), so the 8 s matters only to pyrung users.
  - Re-measure on a quiet machine with `devtools/build_timing.py --wall`.
- **qev**, labqoat's small local decision model. Exploration only.
- **Task programs** (CLICK's interrupts as named blocks with a `.when()` trigger) and **ASCII send/receive**. Both
  were designed in April 2026 and never built. The notes are in git history (`scratchpad/interrupt-plan.md` and
  `scratchpad/send_receive_ascii.md`, removed 2026-11-15). [Sam]
- **A C-backed persistent map** in place of pyrsistent. It was parked in June 2026: about 0.6-0.7 ms off a 2.0 ms
  interpreted scan for a large refactor. A trial with `immutables` was 3x worse in its pure-Python fallback.
- The how() compare could count last-resort steps. [Sam]
