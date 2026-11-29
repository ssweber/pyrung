# pyrung roadmap (2026-11-15)

This is pyrung's list of work still to do, in the order Sam agreed on 2026-11-15. Work that crosses repos is written
once in the cross-repo plan (`ssweber.github.io/plan/README.md`, "the plan" below). This file links to it and does not
repeat it. When an item lands, delete its line.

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

## After 0.20.0

These branches come next. The orchestrator planned them on 2026-11-28. [nothing]
- **Refuse a pointer inside an expression or a `math()` at build** (Sam, 2026-11-28). It goes in with the
  fixes below. The case is "A pointer inside an expression" under "Small fixes". [nothing]
- **ClickDataProvider loses the odd TXT of each pair** when a ClickClient writes several TXTs before the PLC that
  the provider serves runs a scan. "ABCDEFGH" reads back as `\x00 B \x00 D \x00 F \x00 H`. It was found on
  2026-11-28, and the released 0.20.0 has it. The likely cause is that the provider's reads miss writes still pending in the same scan.
  ClickNick can likely hit it (the clicknick session, 2026-11-28). Its Data View editor writes all its rows in one
  call (`ModbusService.write(rows)`, clicknick views/dataview_editor/window.py:363). pyclickplc's `_build_spans`
  probably groups adjacent TXTs into one span.
- **The cleanup branch.** It holds these items.
  - **Readers that skip a tag in `immediate()`.** About ten readers in prove, pilot, the analyses and codegen treat
    an `immediate()` tag as unknown. They do it only because ImmediateRef had no `.name`. The orchestrator ruled on
    2026-11-28 that each one should read the inner tag, because an immediate read is still a read of that tag. Sam did not
    object. The list is in `pyrung-wt/buildbot/jobs/parse-sweep/LEDGER.md`, in the B6d2 entry and the entry after
    the B7 brief.
  - **PLC and CompiledPLC disagree on a slot that `map_to()` put inside a range,** before anything writes the slot.
    When a PLC is built, it puts the slot into its state with the tag's default. CompiledPLC leaves the slot out until
    something writes it. `fill(5, Ds.select(1, 4))` with `Int("Stray").map_to(Ds[2])` shows it under
    `--runner-backend=both`.
  - **A PLC that `replay_to()` returns ignores `set_rtc()`.** It keeps `_replay_mode` True (runner.py ~4642).
  - **The presets of `debounce()`, `flasher()` and `timed()` never get the "preset stays 0" finding.** Timers and
    counters do get it.
  - **`may_be_float()` (expression.py:1390) returns False for `mean()` of an int range,** but `aggregate_values()` divides with
    `/` (expression.py ~1370). `may_be_float()` has 23 callers.
  - **Comments still say `calc`.** Many docstrings and comments still say `calc` where the code now says `math`.
    The comment rewrite (#85) kept the old word, because the rename changes a fact. Rename them in one pass.

Then comes the order that the plan and Sam set on 2026-11-20.
1. Export through laddercodec (plan step 5), under "laddercodec and pyclickplc".
2. The CLICK re-run in section 2.
3. Console commands for every change, in section 4.
4. float32 Real stores, the per-PLC definitions table, the history API and `calc()` into a pointer destination, in
   section 5.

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
  - A tag copied into a tag compared with an HMI tag keeps a short domain. With `copy(Raw, F)` on every scan and `F == C`, Raw keeps the split points of its own comparisons, and a run refutes it at 37. Widening reaches only the writers of a tag that keeps a domain, and F has none. This goes to the bindings transport.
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
  - `writable_slots` (crossings/indirect_dest.py) takes an `external` root's default as its only value. It also leaves
    out a literal-only root's default. Its region can miss addresses the pointer reaches. Today it only removes levers.
  - `_ValueSets._indexed_values` takes an element's default when the element is missing from the tag table, even
    when a write through a pointer reaches it. The pointer-range lint uses it.
  - A `forloop()` index makes `cause()` slow. With `copy(Src, Big[idx + 1])` and `copy(Big[idx + 1], Dst[idx +
    3001])` over 2000 elements, `cause("Dst4500")` takes 35 s and 2004 steps (2.2 s with `deep=False`). The step for
    the index takes every element the loop reads as a held enabler. An index occurrence's footprint should not make
    every element read an enabler.
  - why() with no scan history loses a write through a pointer that a patch or a force once aimed at the tag,
    after the pointer moved on. It reads where the pointer aims in the state, and otherwise only where the
    program's own values can aim it. `PLC.why()` reads the scan history and sees the write.
  - why() repeats a tag in `conjunctive_roots` when two pointer writers that the scan history confirms both reach
    it. Two listed writers already did this.
  - why() shows no step for a writer in an unconditional `Rung()`. `_walk_backward` skips a rung with no condition
    tree (`if sp_tree is None: continue`), so its write and the tags it reads drop out of the chain.
  - No test pins the absence fallback of PILOT on a never-written element of a block of more than 1000 elements.
    The guard cuts (`_precise_causes`) also offer the lever in every how() program tried. A unit test like
    `test_pilot_absence_root.py`, where only the absence fallback offers the lever, would pin it.
  - The VS Code extension does not show uncertain steps. `renderStep` (historyPanel.js) ignores `step.uncertain`, so
    a `why()` step marked `?` looks certain there.
- **A slot with a mapped tag and a name override has two names.** `_effective_slot_name` (memory_block.py)
  gives the override. The runtime stores under the mapped tag's name (`_get_tag`). So a caller that looks a
  store up by `_effective_slot_name` may miss the mapped tag. These callers do that.
  - classify.py:745 and :953
  - pilot/evidence.py:454 and pilot/tide_tables.py:607
  - causal/recorded.py:1327 and crossings/indirect_dest.py:192
  - input_overrides.py:251 and :393
  The fix is in memory_block.py. Either one name wins everywhere, or the second assignment is refused. [nothing]
- **prove's `_is_sequential_unconditional_same_scope` misses a return or an END** (passes.py:326). It misses one in
  the writer's rung after the write, and one in the reader's rung before the read. The released 0.20.0 has it.
  [nothing]
- **Declared `min`/`max`/`choices` on a tag the ladder writes.** Decide what they mean there. Sam deferred the decision. [Sam]
- **Instruction relations recorded by the codegen** (the bindings). One codegen writes both the compiled kernel and
  the CircuitPython code. Each of its helpers records what its piece of code reads, writes and compares. prove/ and
  pilot/ then read those records in place of their hand-kept lists for each instruction. The design is
  `pyrung-wt/buildbot/jobs/bindings/EMIT-DESIGN.md`.
  - Step 2 onward waits for Sam's nod on the size. The design estimates about 1,600 to 2,100 lines of package and
    codegen code, plus tests. [Sam]
  - Two gaps the records close (`bindings/CONSUMERS.md` 1.2 and 1.3, migration step 2).
    - CTU and CTD declare no `completion_controls` (counters.py:152 and :266), so pilot's `_completion_branch_error`
      (requirement_derivation.py:211) refuses them. The records would give "reset False", and for CTU the down input.
    - The TOF profile ignores the armed memory (timers.py:301). The kernel times a TOF only while it is armed or done
      or has a nonzero Acc. So PILOT may wait on a TOF that was never armed, with Done False and Acc 0, and it never moves.
- **Two write questions left by bob/validator-writes.** [nothing]
  - COIL_CONFLICTING_OUTPUT keeps its own list, `_common._instruction_write_targets`. `write_sites` also reports
    `receive()`'s destination and `run_enabled_function()`'s outputs on a scan with the rung off, because both write
    then. If COIL_CONFLICTING_OUTPUT switched to `write_sites`, this error-level check would report those writes too. Run each one first to confirm what it writes with the rung off.
  - The choices, readonly and final checks skip a write through a pointer that may reach a flagged slot. Decide
    what severity a write that only might land gets.
- **Other validators read tag flags from `_build_tag_map`, which lists only contacts, `.target` and `.source`.**
  readonly-writes moved the readonly and final checks to the tags write_sites reports. A follow-up branch does the
  same for the rest. [nothing]
  - Confirmed: choices_violation.py:101 and :160. `fill(9, Modes.select(1, 2))` gives no TAG_CHOICES_VIOLATION.
  - Unprobed: stuck_bits.py:591 and :644, physical_realism.py:427 and simplified.py:1249.
  - None of them reports a write through a pointer to a flagged slot, readonly and final included.
    `static_write_target_tags` returns nothing for a pointer target.
  - Other hand-kept write lists: `_common._instruction_write_targets`, `_common._resolve_tag_names` and
    `_resolve_tag_objects`, `_written_names` in cmp_conditions.py:459-467, and `_instruction_write_targets` in
    prove/elision/slice.py:362.

#### One owner per question

The design review of prove/ and pilot/ (`pyrung-wt/buildbot/jobs/design-review/REPORT.md`) found questions that
several modules each answer their own way. A fix then lands at one caller and misses the others. Each refactor below
gives one question one owner. All [nothing].

1. **What an instruction writes.** The readonly and final checks read write_sites (readonly-writes). The other validators follow (above).
2. **What a condition reads.** Each atom of a resolved condition carries its read set and its source condition.
   Four read sets then take the union of the atoms' reads. They are `_referenced_tags`, read_trace.py:24-102,
   query.py:332 and static_expressions.py:56. `prove/expr._eval_atom` keeps literal compares and evaluates the rest
   through the source condition, so 5 leaf evaluators become one. runner.py:850-933 gets simpler, and `ArithAtom`
   goes.
3. **What values a declaration allows.** `value_domains.declared_value_domain` (:16) is the owner. It gains
   `with_default=` and `max_values=`, and gives None for a Real. It replaces `classify._declared_domain` (:834, 12
   callers), `validation/_common._tag_domain_values` (:925), `pilot/skiff._declared_domain` (:489) and
   `_ValueSets.declared` (value_sets.py:393). They disagree today on empty choices and on caps. classify's copy has no Real check.
   Its callers at classify.py:3187, :3348, :3352, :3497 and :3510 may give a Real whole numbers.
4. **Whether a write runs on every scan.** `pdg.unconditional_write_before_read` (:562) splits into
   `scan_local(tag)` and `power_on_value_unread(tag)`. `_extract_rung_node` (:1351) leaves oneshot writes out of
   `sure_writes`. `runs_every_scan(node)` reads `_always_run_subroutines` (:1937). The patches at slice.py:594 and
   :826 and why.py:134-139 go. This refactor lands last, after the codegen records each instruction's reads of its own state.
5. **Whether a tag is an input.** `ProgramGraph.source_of(tag)` is the owner. It answers CONSTANT, OUTSIDE, LADDER
   or LADDER_UNLISTED. `classify_tags` (pdg.py:1766) derives `TagRole.INPUT` from it. The readers are
   trace.py:1346 and :2154, program_facts.py:231, awaited_actions.py:405 and dataview.py:252. Today an input is any
   tag that is read and not in `writers_of`. So `.inputs()` lists an internal `Mode` with default 2 that nothing
   writes. No order set.
6. **What values a pointer takes.** One builder makes a pointer's value set. pointer_range.py:50 reads no rung
   guards, so it may report a false CLK_PTR_PAST_BANK. No order set.
7. **Where the program walkers live.** They move to `core/program/walk.py`. That breaks the import cycle between
   `analysis/` and `validation/` (49 and 29 import lines). No order set.
8. **What an id in pilot is.** NewType ids replace `tuple[Any, ...]`. pilot has 220 such fields, and 131 of them
   are ids. No order set.
9. **Whether two values match, and which rung writes a tag.** `sp_values` becomes public, because 58 modules
   import `_values_match`. `_writer_for_tag` (sp_values.py:209) returns the first writer in a rung, but the scan
   keeps the last. It also caches on `Rung` with setattr. No order set.
10. **What each stage of a search does.** `_search_events` (pilot.py:580-1775) does all of them in 1,196 lines,
    nested 8 deep. Split it into its stages. No order set.

## 2. CLICK-match fixes

The 2026-11-10 readings shipped in 0.16.0. The conformance page lists two known differences: 64-bit Reals (step 5)
and a copy past the end of the DD bank (`pending="PASTBANK"`, no fix planned).

- **Re-run the cases that changed since a CLICK confirmed them.** [PLC] The run goes through clicknick's PLC queue
  (Sam, 2026-11-17). Only items that need wiring, input override, a power cycle or a person stay for Sam.
  bob/main-runner exports conformance groups as main-only projects for the queue. `uv run python
  devtools/conf_status.py` lists the cases. On 2026-11-28 they were in parts copy, math, system, follow_values and
  follow_extra.
  - Most are `to_text()` cases. Their export now writes only the flag that the source has, which changed their hashes.
  - `word_store/word_literals` lost its 70000 halves, because the export refuses them now.

## 3. The recording core

Plan item 1.2. The design is `session-recording/design.md`. Sam's rulings of 2026-11-15 are in the plan.
All [nothing].

These are left:
- **The rename function.** It lives here, because it parses expressions. ClickNick supplies the old-to-new map at the
  build that first carries the new names. A name that still exists is left alone, so a swap rewrites nothing. A name
  that is gone becomes whatever now names its old address. Recordings hold names: the nickname, or the display
  address where there is none.
- Declining ClickNick's setup prompt means no recording.
- **A reload drops the scan-1 stop event.** `src/pyrung/dap/reload_console.py:773-774` calls `reloaded.stop()` before
  `_set_time_mode`, which starts a new scan log, so history never records that stop. Found by bob/record-save's review. [nothing]

## 4. Console commands for every change

Plan item 1.3. Every action that changes state is a console command, so a recording holds everything a user did.
The old structured requests for those actions are deleted, not wrapped. Reads stay as requests. pyrung, ClickNick and
the VS Code extension release together. [nothing, with a joint release]

- **Requests that become console commands.**
  - From the VS Code extension: pyrungForce, pyrungUnforce and pyrungPatch. The panel sends a dict of tags, and
    `patch` takes one tag today.
  - From ClickNick (dap_service.py:611-758): SetMode, SetSpeed, Force, Patch, Unforce, ClearForces, the five Link
    requests, Reload and StepScan.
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
- Today panel force and patch never reach `capture_hook`, so recordings miss them. That is the gap this step closes.
- **An address that no rung uses.** In a generated project, `force X002 true` and `patch X003 true` work on an
  address that no rung uses, but `link` refuses it. Sam ruled for ClickNick 0.26.0 that such an address does not
  exist in the program yet (2026-11-20). The conservative design in "Who decides links" settles how the console
  becomes consistent. The links build makes the change.
- **Link an address that no rung uses.** It opens again if users ask to change an input before they write a rung.
  The parked branch `bob/link-unused` (3c314d4, notes in `../pyrung-wt/buildbot/jobs/link-unused/HANDOFF.md`) shows
  the cost.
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
  text `unknown tag` or `no rung uses` in pyrung's refusal. Give the refusal a stable reason code, so that no client matches on message
  text.
- **`unforce` on a tag with no force says "Internal adapter error".** `remove_force` raises `KeyError`
  (input_overrides.py:557-558). `_cmd_unforce` (console.py:195) does not catch it, so adapter.py:328 reports an
  internal error. The same review saw `step 3` report "now at scan 4004" at tip 4003 (console.py ~335-339). That one
  is not checked on main.

## 5. Larger features

- **float32 Real stores.** Match CLICK: denormals kept, and 0.1 + 0.2 == 0.3. The cases `real_bits/underflow` and
  `real_bits/float32_equality` carry `pending="F32"`, and the `real_text` 123456.7 case waits on it too. Sam called it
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
   - Today `Plan.reason` is prose, and `__str__` parses it back (graph.py:578-586). `Stuck(reason_code, frontier)`
     exists inside pilot (navigation_contracts.py:789) but only reaches an event.
   - There are 8 stop exits in pilot.py (561, 1029, 1282, 1338, 1499, 1527, 1548, 1752) and about 3 in api.py.
   - Add a stop kind and a place to `Plan`, and thread them through `_DriveOutcome` and `_plan_from_outcome`. The
     estimate is 150-250 lines plus tests.
2. **The idiom corpus** (plan item 5). Each result is one of: reached directly, reached through the last resort, or
   stopped. A `how()` test goes through `how()` on a corpus program, not through pilot's internals. [nothing]
3. **Sort the list below by stop kind** before fixing anything in it.
4. **A plan becomes a recording** run by the one replayer. That replaces the planned verdict kernel.
5. **Soften the docs** that say "Cannot reach" means proved until the writer list has one source and the facts check
   exists: analysis-diagnosis.md:159 and 174, and graph.py:419-421. [nothing]
6. **Per-call work.** The facts and the proof kernel are cached per program already.
   - `prepare_drive`'s six computations (drive_setup.py:174-221) run on every call and can be cached per program.
   - The replay kernel is compiled per search on purpose (pilot.py:519). A shared cache saved about 2 s of compiling
     and nothing on the trio (`specs/jit-catalogue.md`).
   - The three pilot `lru_cache`s ignore `_invalidate_graph_cache`. [nothing]
7. **Speculative narrowing for steering.** Sam asked for it on 2026-11-16. `how()` may guess a tighter range for a tag than the facts allow, and use the guess to order its candidates and routes. The guess reads declared `min`/`max`/`choices`, even on a tag the ladder also writes. Each guess is checked by running the plan. A failed run drops the guess and falls back to the sound facts. A guess never feeds `static_proofs`, a stop reason or any other claim. So a "can't reach" or a "never changes" rests only on the sound facts. [nothing]

The list to sort. Each entry names the mechanism behind the gap. Group them by cause before fixing any, and
look for the one change that closes a group, as the codegen records closed the hand-kept timer and counter lists.
- The last resort can't see inputs through plant links.
- Wider input domains cost the last resort and the skiff. Tags a rung compares with each other share their values, so some domains grew (tumbler `Ref_Cmd_Stop` from 6 values to 19).
  - The last resort tries the first 8 values of an input's domain in sorted order (last_resort.py:72). It no longer tries 7, 8 and 9 for `Ref_Cmd_Stop`.
  - The skiff probes a word only when its domain has at most 8 values (skiff.py:564).
  - A tag compared with a pointer element, with arithmetic or with an input that has no bounds now gets no domain. Neither of them tries a value for it.
- A stateful tag compared with another tag now holds that tag's values too, so `_satisfying_value` (sp_values.py:392) can pick a value its writers never store. A lever aimed at that value may find no writer for it. No case shows it yet.
- A comparison with a pointer element stops, as in `Rung(Lvl == Tb[P], Lvl > 5)`. how() has no lever that sets Lvl to the value `Tb[P]` reads. `test_pilot_answers_not_errors.py`, `test_a_tag_compared_with_a_pointer_element` is a strict xfail.
- A comparison with arithmetic stops, as in `A.Acc == B.Acc + 2` and `A.Acc - B.Acc == 2`. So does `A.Acc > B.Acc` on two counters. The trace has no lever for them.
- The planner's guesses read `writers_of` alone, so they miss a write through a pointer that lists no targets. These are tide_tables.py:518 and :645, static_expressions.py:302, trace_constraints.py:235, options.py:150 and :155, and guidance.py:75. A run checks each plan, so none of them makes a false claim. [nothing]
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
  plus the goal's tags.
- A restart plan doesn't say it dropped a by-name operand. With Lim set only by `patch({"Lim": 5})`, a goal
  `Count > Lim` needs a restart. The plan is right, because Lim reads 0 after the restart, but its text doesn't say
  so. On the reached state, `how(Count > Lim)` raises "no rung uses that tag".
- Pilot's change checks count a new NaN object as a change. Pens, quiescence, departures and recording transitions
  must change together: coast.py near 266, 343, 481 and 674, recording.py near 147, causal.py:56,
  corrections.py:1286, regression_requirements.py:281 and 387, and drive_setup.py:280.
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
  the goal when Level is 49. The released 0.20.0 has it.
- PILOT's check of whether a `call()` runs ignores a `return_early()` above the call in the calling subroutine. The
  `end_early()` work fixed this for the main program only.
- `pilot/tide_tables.py` (~188, ~568) and `analysis/sp_values.py:640` evaluate a Math expression without
  `CALC_FAULTS`, so a step past 2^53 is exact there. At worst PILOT misses a plan.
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
  through the engine pair, then delete the core files that restate them. The candidates (6,555 lines) are test_timers,
  test_drums, test_counters, test_out_variants, test_real_range, test_edge_detection, test_click_copy_stores and
  test_shift. Check each fact against a case before deleting it. [nothing]
- **Rules for new tests, from now on.**
  - A fix adds a row to an existing table or case group, not a new file.
  - What an instruction does is a conformance case. Engine agreement comes from the harness, never by hand.
  - A `how()` test goes through `how()` on a corpus program.
- **Case tables and shared builders** only in files that change anyway.
- **Two copy-family tests are loose.** test_copy_family_validation.py does not pin the converter caret's text. No test
  covers a `send()` of a TXT range from an even start, such as `source=txt.select(2, 3)`.
- **Pilot's internal tests** retire gradually as the idiom corpus grows (1,121 tests never call `how()`).
- **Tidy the conformance suite, don't rebuild it** (Sam, 2026-11-10). The checklist in `tests/conformance/AGENTS.md`
  becomes data the report reads, each case names its subject, and a few new cases cover untested rules. The
  recommendation is `specs/conformance-tidy.md`. [nothing]

## laddercodec and pyclickplc

Plan item 2. The order follows laddercodec's and pyclickplc's releases.

- **laddercodec as a dependency.** Validation runs on laddercodec 0.5.1. The rest follows the plan's order (Sam,
  2026-11-16). [nothing]
  - Export through laddercodec (plan step 5), first in Sam's order under "After 0.20.0". laddercodec 0.5.0 has `csv_rows()`, a
    public `CSV_HEADER`, and `write_bundle()` and `read_bundle()` for `main.csv` plus `subroutines/<name>.csv`. When
    pyrung moves to `write_bundle()`, delete the `_2` suffix code in click/ladder/types.py. It never fires, because
    `Program.subroutines` is a dict keyed by name.
  - Import reads laddercodec's objects (plan step 6).
  Where pyrung and laddercodec disagree, the case is logged and the fix goes into laddercodec (Sam,
  2026-11-17). This replaces "the refusal wins". The pyrung sections of
  laddercodec's `csv-format.md` move here.
- **The comment length rule moves to laddercodec.** [nothing]
  - laddercodec 0.6.0's `check()` reports `comment-too-long` for a rung comment over 1400 encoded bytes. The finding
    names the rung and says how many bytes to cut. A character outside ASCII takes 4 to 16 of those bytes.
  - Require laddercodec 0.6.0 (pyrung requires 0.5.1). Then delete pyrung's own 1400-character check in `comment()`
    (`_MAX_COMMENT_LENGTH` in src/pyrung/core/program/context/_rung.py), so that only laddercodec holds the rule.
  - laddercodec `main` #193 (ad7cd3f4, not released) accepts a Fill into TXT of one cp1252 table character other than
    NUL. Require the release that carries it, so that `fill("€", ...)` exports. Then update "A Fill of a
    Windows-1252 character into TXT" under "Shelved".
- **Add a `.python-version` file that holds 3.14.** pyclickplc added one. A fresh venv otherwise picks
  CPython 3.15, where the docs build fails because pyyaml has no wheel. Then the `UV_PYTHON` lines in
  .claude/bob/profile.md can go. [nothing]
- **The next release's CHANGELOG notes the new nickname warning.** pyrung 0.20.0 takes pyclickplc 0.13.0. So a
  nickname with a character that cp1252 lacks, such as `温度`, now gets a `TagMap.warnings` entry ("Nickname '温度'
  is invalid: Not in cp1252: '温'."). 0.20.0's CHANGELOG does not say so. [nothing]

## Small fixes

All [nothing] unless marked.

- **The conformance page lists only two known differences.** Move these to it, and off this list (the orchestrator,
  2026-11-28).
  - A decimal Math whose formula is only a DF stores the DF's -0.0 as +0.0 on a CLICK. pyrung keeps
    -0.0, as v0.18.1 did. `+ DF110` stored -0.0 on a CLICK. If a conformance case or a test ever pins this
    form, it expects pyrung's -0.0 and cites Sam's ruling.
  - The P1AM-200's floats are 30-bit, so the generated code.py computes a decimal Math's integer steps as exact ints.
    A zero that it stores in a Real can then be +0.0 where a CLICK stores -0.0. The desktop runners compute in
    doubles and match. docs/dialects/circuitpy.md already says so.
  - `3 ^ 41` into a DD stores 8192 less on a CLICK than the low bits of the nearest double. CLICK readings showed
    the rest of a CLICK's power model, which pyrung follows.
- **A pointer inside an expression.** `rung(DS1 + ds[ds[100]] > 5)` builds and raises `TypeError` in the scan on
  `PLC`, and `CompiledPLC` raises `UnsupportedValue`. `_wrap` stores the pointer as a LiteralExpr and evaluates it to
  the ref object. With the pointer first (`ds[ds[2]] + 1`), or after a minus sign, Python raises `TypeError` at
  build. A pointer anywhere in a `math()` formula fails at build too, as in `math(ds[1] + ds[ds[100]], ds[5])` and
  `math(ds[ds[100]] * 2, ds[5])`. So a CLICK Math such as `- DS[DS1] * 2` imports as code that fails to load. A
  pointer in a Math is an ordinary CLICK form, so the choice covers `math()` too. Either support a pointer in an
  expression or refuse it at build with a message that says why. The text-expr builder called the pointer form
  realistic (2026-11-28). Sam chose the refusal at build (2026-11-28), for an expression and a `math()` alike. The
  message should tell the author to copy the pointer's element into a tag first. [nothing]
- **The formula parser's node classes.** `pyrung.click` exports `parse_click_formula` and `Formula` but not the node
  classes, such as `BinaryOp`. Export them if ClickNick needs to check a node's class.
  - ClickNick's Review Changes compares each Math formula as `pyrung.click.parse_click_formula(text, hex_mode=)`
    parses it (ClickNick #205). Keep its name, its None for an unconfirmed pair and its `ValueError` the same into
    the next release, or tell the clicknick session.
- **The jit declines a scan that calls a helper with a default argument.** Four CircuitPython helpers take
  `flags=None`: `_abs_int`, `_permissive_math`, `_pow_calc` and `_permissive_op` (circuitpy/codegen/_helpers.py). The
  tracer in core/scan_trace.py declines any function with defaults, so such a scan runs on the compiled kernel
  instead.
- **The jit declines a Math power with a variable exponent.** Let `math.log` into scan_trace's `_PURE_MATH`, so that
  the scan traces. The released 0.20.0 declines it.
- **A scan that raises during a free run leaves the client showing "running".** The continue worker's thread dies
  with no last frame and no `stopped` event, so ClickNick's Simulator keeps showing RUN. Base 0.18.0 does the same.
  The fix is for the worker's `finally` to queue a frame with `running` false, a `stopped` event and the exception.
  The bob/stop-frame review found it (2026-11-21). [nothing]
- **On the live socket, a new frame request merges into one already queued.** `_request_state_frame` (dap) keeps the
  earlier place in the queue. If a Modbus write queued a frame and a live `step` then pauses the worker, the step's
  frame goes out at the earlier place, and the worker's frame comes after it. [nothing]
- **A launch can borrow another project's TagMap.** `_find_project_tags_module` (dap/handlers/lifecycle_launch.py)
  falls back to any top-level `tags` module in `sys.modules`. A program with no TagMap then takes the TagMap of a
  project that ran before it in the same process. CI showed it, because a test left `tags` behind. Use the fallback
  only when `tags` is importable from the program's own directory. The same function finds the TagMap for a
  snapshot load (`_apply_snapshot`, lifecycle_launch.py:176), so the fix changes that too.
- **A force on an unused address is lost at a reload.** Each ClickNick Write reloads, and the new runner does not know
  the tag, so the force goes. This is read in the code, not run. The links design holds such a force until a rung
  reaches the address, so the links build fixes it. [nothing, with links]
- **A force on an unused Bool address is not type-checked.** `force X002 5` likely stores 5 as given, because the tag
  has no type until a rung gives it one. This is read in the code, not run. Under the links design the force is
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
  precedence (click/ladder/translator.py, the `BinaryExpr` branch of `_render_expression`, lines 718-731). CLICK's `SD20 * 10000 + SD21 * 100 + SD22`
  comes back as `( ( SD20 * 10000 ) + ( SD21 * 100 ) ) + SD22`. So a paste writes the extra brackets into CLICK, and a long
  sum passes CLICK's formula length limit (OBJ-1008) sooner. ClickNick's Review Changes no longer shows such a rung
  as changed, because it compares formulas by their parse (ClickNick #205).
  Bracket an operand only when its precedence is lower than its parent's, or equal on the right of `-`, `/`, `MOD` or
  `^`, and keep the `( -5 )` sign rule. Check that rule against how CLICK reads a formula back first. [CLICK]
- **Dead compare tables in `click/capabilities.py`.** Only a test reads `COMPARE_COMPATIBILITY`,
  `COMPARE_CONSTANT_COMPATIBILITY`, `compare_compatible()` and `compare_constant_compatible()`.
- **The CLICK profile layer serves only the Done-bit check.** Merge `HardwareProfile` and its helpers into
  `_evaluate_done_bits` (click/validation/hardware.py). `TagMap.validate()` takes `profile=`, so its signature changes.
- **devtools/ckp_check.py reads nicknames.csv as UTF-8** with `errors="replace"`, and the file is now cp1252.
- **`_render_modbus_target` picks "send" or "receive" by the class name** (click/ladder/instructions.py). A renamed
  class would make it say "receive". Use `isinstance`.
- **`ladder_to_pyrung()` raises `ValueError` on every XD and YD operand,** such as `copy(DS1,YD5)`, which the export
  writes. `_OPERAND_PREFIXES` (click/codegen/constants.py) has no XD or YD.
- **A rung over CLICK's 32 rows can export.** pyrung's Click export counts one row for each CSV row. In CLICK many
  boxes are taller than one row. On 2026-11-18 the export of `plc_stores` wrote a rung of 17 CSV rows, a Fill and
  16 Copies. laddercodec counted 34 rows, and its `encode()` refused the rung. The bob/hw-split branch split that
  rung in the case.
  - `_LadderExporter._assert_rung_height` in `src/pyrung/click/ladder/_exporter.py` refuses a rung of more than 32
    CSV rows. 17 Copies into DS pass that check and make a rung of 34 rows.
  - laddercodec stores each box's height in its instruction's `cell_params()["visual_rows"]`:
    - 2 rows for every Copy-family box (copy, block copy, fill, pack and unpack), whatever the destination. Search
      and a timed coil are also 2 rows.
    - 3 rows for Send, Receive, Email, Home, Position and Velocity, and for a debounce or flasher coil.
    - One row for each pin, plus 1, for a Timer, Counter, Shift or Drum. A Timer with no reset pin is 2 rows, and
      pyrung writes it as 1 CSV row.
  - The height check should take each box's height from that list, or ask laddercodec for it.
  - `estimate_steps` in `src/pyrung/click/ladder/steps.py` estimates program steps and counts no rows.
  - laddercodec's main refuses a rung of more than 32 rows in `read_csv`, `write_csv`, `read_bundle`, `csv_rows`
    and `write_bundle`, and its `check()` reports `layout-too-tall` (laddercodec 12a42d9, #120). pyrung's export
    does not go through laddercodec yet. Until it does, `_assert_rung_height` is pyrung's only guard.
- **The graph panel's slice ignores the call-site rule.** Sam's coordinating session ruled on 2026-11-18, under Sam's
  rule that the views should not surprise a user, that the panel should match the console.
  - The panel computes its slice in JS (`computeSliceLocal`, graphPanel.js) over the graph of the active file. So it
    does not stop at a call rung's condition as the console does, and it can't see a call rung in another file.
  - The fix is for `performSlice` to ask the adapter for `pyrungSlice` through the extension host. That restores the
    `sliceResult` relay.
  - `on_pyrung_slice`'s edge filter (graph_slice.py:247-254) needs a second fix. It drops the edge from a call
    condition to its call rung, because the call rung writes nothing. The condition would show as a node with no
    edge. Keep that edge, and add the rung to `slice_rungs`, when the rung has `calls`.
- **`CompiledPLC` leaves out a block slot that no rung uses.** When the program text writes `DS[1]` and no rung
  reads or writes it, `PLC`'s state holds `DS1: 0` and `CompiledPLC`'s state has no `DS1`. The two engines must
  hold the same tags, so `CompiledPLC` should carry the slot. The fuzz suite found it
  (`tests/fuzz/reproducers/parity_20261117_indexed_unused_slot.py`, strict xfail
  `test_unused_indexed_slot_parity`).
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
  logpoint conditions and data-breakpoint conditions (monitor_data_breakpoints.py:169). They should share the Watch's
  rule, with labels looked up at evaluation time because breakpoints outlive a reload. `to_conditions` (how() and
  causal) resolves labels but raises KeyError on a `Pump.State` alias.
- **A For body rung with branches imports to code that fails.** The import writes `branch()` inside `forloop()`, and the DSL refuses it ("branch() is not permitted inside forloop()"). A NOP leg beside a coil hits it, and so do two coils on branches.
- **A PDG cached before a later TagMap goes stale** (`program._cached_graph`, pdg.py ~1819). `writers_of` keeps only
  the mapped tag while every engine writes on.
- **CircuitPython codegen hides a tag mapped straight onto `yd` from Modbus** (`TagMap({OutWord: yd[1]})`, as
  docs/dialects/click.md:240 shows). Fold the slot into the Y bit image, or refuse the mapping.
- **Loop coverage.** The guarded loop declines a Copy to text through a DS pointer, and a read through `dd[ZERO]`.
- **reload NB3.** A leg-only edit fires at most once on the reload scan. Put legs into the `_match_sites` identity.
- **A stuck-bit false positive** on a For over a constant-fed count.
- **Leftovers from the timing work.** `pilot_events(And(...))`. Block `_tag_cache`. "X False via OTE". A raising
  opaque avoid escaping lockstep. `run_for(1.0)` at dt 0.1 takes 11 scans. `_set_time_mode` mid-run replay. Realtime
  dt as a Fraction. DAP Memory shows `_frac` in ns.
- **The loop corpus's bookkeeping.** Its ~70k checked scans can prop up `fold_check.vacuous()`.
  `production_constants` is re-run under `--fold-check` (fold_check.py:1459). `PARTS_THAT_DECLINE` records only the
  first reason. `ledger stop not judged` is missing from `_SKIPS_LISTED_BY_TEST`.
- **DAP reload.** A Block in a module outside the program folder survives a reload, so re-running
  `slot(addr, default=new)` raises the conflict error.
- **`cause(tag, to=nan)` says unreachable** on a NaN the program reaches. For `math(Source * 1.0, Mid)`, the crossings
  reverse turns `Eq(Mid, {nan})` into an empty set (core/analysis/crossings/, which pilot shares).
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
- **Comments left from the records work** in coast_run.py (689-690, 798-801, 856-857) and rung_firings.py (492-494).
- **The P1AM runtime module never imports `random`.** render_runtime.py:30-35 writes `pyrung_rt.py` without it, and
  `_rand_draw` (codegen `_helpers.py:386-396`) calls `random.randint`. code.py imports from `pyrung_rt` when the
  program has a Modbus server or client (generate.py:151). So `randint()` with a tag bound should raise `NameError`
  on the board. Read on main, not yet run.
- **The P1AM code does not save a retentive Block slot that only a pointer reaches.** A pointer adds the block's array
  but no tags (circuitpy/codegen/context.py:359-361). `load_memory()` and `save_memory()` loop over
  `ctx.retentive_tags` only (render.py:694-704, :772, :807). To reproduce, write a `Block(retentive=True)` only
  through `copy(5, b[P])` or `fill(5, b.select(a, z))`, then read code.py's `save_memory()`. Read on main.
- **A contact on the Done bit of a debounce, flasher or timed Out-coil timer is always off,** because those coils
  never write Done. No CLICK finding warns about it.
- **A program that stops itself.** After the stop, `run(n)`, `run_for` and `run_until` keep scanning. Repeated
  `step()` restarts the PLC. "Auto-restart from STOP" in docs/guides/runner.md covers only a stop made before the
  call. Not checked on main.
- **`simplified()` orders every subroutine rung after all of main** (simplified.py:495-497). A subroutine called
  from rung 1 that writes Y should resolve before rung 2 reads Y. No run has shown a wrong answer yet.

## Jit: fault flags as hook keys

The fault flags are hook keys (`_HOOK_KEYS` at scan_trace.py:1819, `_HOOK_CELLS` at coast_run.py:953), so a trace in
which a flag moves is declined. The scan-start hook never touches them once present. They could leave both lists
while `scan_start_is_quiet` still requires them present, which also drops its per-scan `all()`. It needs the fold
stage. [nothing]

## Shelved

Sam's ruling of 2026-11-28 puts these CLICK edge cases and rare forms on hold (see "Standing rulings"). None gets a fix, a PLC round
or a question to Sam until he reviews this list. Each line gives the case and how to reproduce it.

- **System tags that pyrung never writes.** A CLICK changes `fault.plc_error` (SC19) and `fault.code` (SD1), and its firmware version (SD5-SD8) is not 0. pyrung leaves all of them at 0, so the facts hold them at 0. Read them on any pyrung PLC. A change would also add them to `RUNTIME_VALUES`.
- **No watchdog stop** (Sam, 2026-11-17). pyrung runs a For loop of any length, and a CLICK's watchdog stops a scan that runs too long. A CLICK finding could estimate a For loop's work (iterations x body) and warn past a threshold. `with forloop(30000):` around `math(ds[1] + 1, ds[1])` runs all 30000 passes in one scan.
- **`SUM ( Y015 : Y021 )` across the Y gap.** pyrung exports `y.select(15, 21).sum()` that way, because the aggregate check lets bit banks pass. No CLICK has read what it sums.
- **Part modbus_raw: the Y gaps in slots 2 to 8 and `fc15_y_gap`.** No CLICK has run them. They write outputs, so they need `PYRUNG_CONFORMANCE_OUTPUTS=1` and Sam's go.
- **`flag_boxes/ton_ctu_by_pointer` (part follow_flags) can't tell whether a TON or a CTU clears SC44.** A new case would keep SC44 raised on every scan, with a pointer copy that faults on each scan, and put a TON or a CTU box alone after it.
- **A TD write.** A CLICK was read dropping the whole ms that a timer had counted before the write. Two more things are unread. One is whether a CLICK keeps the fraction of a ms. The other is what a ladder `copy()` into `Timer[4].Acc` does on the scan that the on phase ends, in `flasher(Beacon, on=(Timer[3], 500), off=(Timer[4], 500))`.
- **A Copy of the positive quiet NaN 7FC00000 from a DF into a DD.** A CLICK was read storing -2147483648 for the NaN FFFFFFFF only. pyrung stores -2147483648 for every NaN.
- **CLICK v4 send and receive forms.** Their questions go into laddercodec's Send and Receive grids. No CLICK has been read at request time when the DS register of a `device_id` holds an ID out of range, as in a `send()` to `ModbusRtuTarget(..., device_id=DriveId)` with DriveId holding 300. pyrung passes the value on as it is.
- **An undecoded marker inside a For loop.** `ladder_to_pyrung()` refuses laddercodec's undecoded marker between `for()` and `next()`. pyrung drops every rung after a marker when it builds the program. Inside a For loop that is wrong, because the stop would apply only on the scans that run the loop. To reproduce, put laddercodec's `marker_rung()` (laddercodec.undecoded) between a `for()` rung and its `next()` in a main.csv, as tests/click/test_undecoded.py builds its CSVs, and import it. Support needs an "end the scan" stop in every place that handles a subroutine return. Build it only if a user's project hits it.
- **What a program loses after an undecoded marker.** The rungs after the marker are in the generated source but not in `Program`. So a breakpoint on one does not bind, and `check()`, coverage and the DataView don't see them. Import a project with a marker and set a breakpoint below it.
- **A Fill of a Windows-1252 character into TXT.** `fill("€", txt.select(1, 2))` builds, runs and stores 80h in each TXT. The export refuses it. `fill("é", ...)` is refused the same way, with laddercodec's hint to write its `$hh` code, which no pyrung form takes. laddercodec will accept these Fills, because CLICK's editor saves them, and then the export writes them. The CLICK round that would read what a CLICK stores for the Fill of `€` is shelved, so pyrung keeps assuming 80h.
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
- **A padded TCP address.** `ModbusTcpTarget` keeps `010.002.003.004` as typed in the CSV, the import, the runtime and the CircuitPython host. A CLICK and laddercodec 0.5.0 read it as `10.2.3.4`. On Windows `getaddrinfo` fails on it, and `inet_aton` reads `010` as octal 8.
- **Forms that build and write nothing.** `forloop("0")`, `forloop(randint(df[1], 5))`, `shift(x.select(17, 20)).clock(...).reset(...)` and `fill(5, x.select(17, 20))` build and run on 0.20.0. bob/build-refusals found that they write nothing. Sam's fault-only ruling (2026-11-19) refuses such a form at build. Before a refusal, run each form over several input values and check that none writes. The full cases are in the r4 section of `pyrung-wt/buildbot/jobs/build-refusals/REVIEW.md`.
- **Forms that build and raise in the scan.** `rung(DS1 + None > 5)`, `DS1 + [1]`, `DS1 + (DS2 > 1)`, `DS1 + 0 > None`, `math(ds[1] + [ds[2], ds[3]], c[5])`, `math(sqrt(ds.select(1, 3)), df[5])` and `run_function(f, ins={"a": ds[1] + None})` raise `TypeError` on `PLC`. A run on 0.20.0 confirmed the None, list, `sqrt()` and `run_function()` forms. Merging `refuse_text_operand` with `_bad_part` (operands.py:1206) into one check when each expression node is built would refuse them all. `test_pilot_avoid_raises` relies on the None form.
- **`forloop(TXT1)` raises `ValueError` in the scan** on every runner and every version.
- **A pointer range that changes length in the scan.** `pack_bits(c.select(1, ds[100]), ds[5])` with DS100 = 40 raises `ValueError` in the scan on `PLC` and `CompiledPLC`. So do `unpack_to_bits()` with a range that is too long and `blockcopy(ds.select(1, ds[100]), dd.select(1, 3))` with DS100 = 5. pyrung's CLICK check allows a pointer only in `copy()`.
- **Integer growth in a rung expression.** `rung(DS[1] << DD[1] > 5)` with DD1 = 2^31-1 builds a 2^31-bit int on every scan (0.05 s, 357 MB peak). A product of two such values runs for minutes, and `lsh()` takes the same path. `CompiledPLC` raises `OverflowError` on a huge Dint product outside a Math, where `PLC` gives 0.0 (`_primitives.py:564`). The fix would bound every int operation in a rung expression to the double range, not one operator at a time.
- **A decimal Math of an Int into a Word.** `math(ds[1] + 1, dh[3])` builds and runs, and pyrung's CLICK check refuses it (bank-not-allowed). A decision would follow the Real-into-Word ruling.
- **A Real Math into YD0u.** pyrung's CLICK check accepts `math(df[1], yd0u)`, and the build refusal of a Real Math into a Word rejects it.
- **A pointer range adds no type to a `math()` mode.** `infer_calc_mode` (core/instruction/calc.py) finds the hex type of `dh.select(1, 2)` in `math(dh.select(1, 2), c[5])`, and finds no type in `dh.select(DS100, DS101)`. The mode stays decimal either way. So only the CLICK family findings in click/validation/families/math.py could tell the two apart.
- **A text constant of several characters that holds a control character.** `copy("A\nB", TXT1)` has no CLICK spelling, because a CLICK reads a `$hh` code only as the whole source. The export writes the raw byte. Under the one-table ruling the fix is a portability finding that suggests one Copy per character.
- **`send()` of Int tags to a remote TXT builds,** then sets the error bit on every scan, because pyclickplc refuses the value.
- **An aggregate outside `math()` gets one finding only.** A `.sum()` in a `copy()` source or a compare is reported as `CLK_EXPR_ONLY_IN_MATH`, and the range check does not run on it. The export still refuses a scattered range there.
- **Validation passes two forms that the export refuses.** They are a `send()` or `receive()` with `target="plc"`, and `fill(5, txt.select(1, 1))`.
- **No validation finding for a character that cp1252 lacks** in a comment or a unit, as in `Int("A1", comment="温")` mapped to DS1. Writing the nickname CSV raises, and its message names the address. The ladder export passes. A nickname such as `温度` gets a `TagMap.warnings` entry only.
- **The blockcopy-of-one hint gives two fixes that disagree.** For `blockcopy(ds.select(1, 1), ds.select(5, 5))` it prints laddercodec's advice ("Write an end above DS1") and then pyrung's ("Use copy() for one register").
- **Two subroutine names that differ only in case.** With "Pump" and "pump" in one program, the export writes `subroutines/Pump.csv` and then `subroutines/pump.csv`, and on Windows the second file overwrites the first. laddercodec's `write_bundle()` and CLICK 4.00 (GUI-036) refuse the pair.
- **CLICK import of a Break, Continue or For/Next that CLICK refuses** (C000B, C000C, C010F, C0110, C010D). Edit an exported CSV to hold a Break with no contact, or one outside a loop. `ladder_to_pyrung()` imports it, and the generated code raises "break_loop() works only inside a forloop" with no CLICK code.
- **A fraction constant exported into DH or YD.** CLICK accepts `copy(1.5, DH1)`. No conformance case records what it stores, though docs/dialects/click.md says that a CLICK drops the fraction.
- **A Real of 1e7 and up is not spelled as CLICK saves it.** CLICK saves 123456789.0 as `1.234568E+08` (`%.7G`), and `click_real_literal` writes `123456800.0`. A change moves the hashes of the conformance cases that hold such constants, in copy/test_copy_more.py, copy/test_real_text.py, copy/test_real_bits.py, copy/test_word_floor.py, math/test_agg_more.py, math/test_math_more.py and math/test_math_terms.py.
- **Text stores.** A text into a logical block mapped mid-bank stops at the block end with CLK_TEXT_PAST_BLOCK, where a CLICK counts on into the bank. `Msg = Block("Msg", TagType.CHAR, 1, 3)` mapped onto `txt.select(10, 12)`, with `copy("ABCDE", Msg[1])`, shows it. Two more cases are open, with no example on file. They are a text store in a structure field past the structure, and an import round trip of a compare across a UDT boundary or onto padding.
- **The weak `_pyrung_hw_slot`** frees with the bank when the TagMap and ClickBlocks are dropped, and a store then faults. To reproduce, drop the TagMap and the ClickBlocks while a PLC runs, collect garbage, then step a scan that stores to the mapped tag.
- **CircuitPython codegen corners.** A Char whose name holds a newline gives "unterminated string literal". The codegen never writes `_rand.N`, so a rung that reads a `randint()`'s `.tag` sees only its default. Its validation has no immediate checks, so a contact on an InputBlock element, or a coil on an OutputBlock element, gets no finding. Two `ClickBlocks()` calls give one bank two arrays, so after `copy(22, ds2[ptr])`, `copy(ds[ptr], Seen)` gives 22 in the core and 0 in code.py.
- **A `randint()` whose expression is garbage-collected** while a rung reads its `.tag` is drawn by neither engine. To reproduce, read `randint(1, 5).tag` in a rung, keep no reference to the `randint()`, collect garbage, and step.
- **`ClickDataProvider._resolve_xy_slot` raises for the XD and YD registers between the documented ones** (data_provider.py:269). The P1AM code maps them onto XD1 and YD1. Check against the 2026-11-10 modbus_raw readings first.

- **The analyses negate an ordered compare on a Real as its opposite.** `~(X > 5)` becomes `X <= 5`, which is wrong when X is NaN. The sites are `simplified._negate` (simplified.py:995), crossing.py:264, validation/sat.py:58, validation/_common.py:1371 and pilot/corrections.py:1532. Patch a Real to NaN under `rung(~(X > 5))` and compare `simplified()` with stepping.
- **`simplified()` resolves a read from the writer's last write** (`written_before`, simplified.py:451-459). Take a rung that writes T, reads T and writes T again. `simplified()` resolves the read from an earlier rung, and stepping gives the rung's own first write.
- **A one-bit range of `sc` reads 0 in pyrung.** On a CLICK `sc.select(1, 1).sum()` reads the live SC1, as the Math advice text says (click/validation/families/math.py:155-160). A program that writes the form gets no finding.
- **The avoid text quotes a tag operand.** `_render_avoid_expr` prints `{expr.operand!r}` (runner.py:859), so a stop prints `Count > 'Unk'`.
- **A Block name clash** (not checked on main). Two Blocks with one name, or `"A"[10]` beside `"A1"[0]`, give one slot two values, 4 on `PLC` and 0 on `CompiledPLC` and in code.py. The P1AM code does not serve over Modbus a raw bank register that only a pointer reaches (render_modbus.py ~96).
- **The guarded loop's read check uses `==`** (coast_run.py, not checked on main). A read that moves from 1 to True, or from 0.0 to -0.0, counts as unchanged.
- **Import and refusal corners of boxes.** None is checked on main.
  - The box-with-pins refusal suggests `.continued()` inside a forloop body.
  - A box on a lone branch comes back as `rung(A, B)`.
  - `Rung(x1)` with `branch(x2): out` twice comes back as `rung(x1, x2)` with two outs.
  - A C000A CSV imports and then fails at build.
  - The order-dependence finding says "in the same rung" for a continued wire.
- **A hand-drawn wire through B that splits at C imports as `.continued()`.** The row is `R,-,-,T:C2`. The analyzer's `_has_wire_trunk` reads only row 0, columns A and B.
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
- **`rung_firings()` at the oldest kept scan returns `{}`** once one of that scan's columns is Unknown. The replay anchors at the floor. To reproduce, build a PLC with `history=300` that runs `math((Phase + 1) % 4, Phase)`, step it 5001 times, then call `rung_firings(4600)` (runner.py:2177-2195).
- **A fork made mid-request keeps `busy=True`,** so it never gets the answer while its rung stays off. The DAP seek fork shows it.
- **A `run_function` body that sets `battery_present` ends True on `PLC` and False on `CompiledPLC`.** A projected `cause()` still lets a body step its own PLC, because projected.py:347 and :376 build a ScanContext with no runner.
- **Adding an edge to a leg changes when the leg samples its other contacts.** In a bare body, `.reset(Y)` reads Y at rung entry. `.reset(Or(Y, rise(Z)))` reads Y live.
- **Pointer-only slots.**
  - On `PLC`, STOP -> RUN loses a retentive slot that only a pointer reaches. The generated code keeps it.
  - In the P1AM code, a tag `map_to(ds[30])` with no pointer into DS reads 8302 over Modbus, unless `ds[30]` was indexed first.

## Ideas, not scheduled

- **One condition representation.** There are two: `simplified.py` (1,323 lines) and the Constraint family with
  crossings/ (2,409). `GuardRequirement` wraps a Constraint with evidence, and the console parser is a front end that
  stays. Merging them is about 70 src files, 300 sites and 1.5-3k changed lines, plus 56 test files.
- **The plant pane release** (ClickNick). Printed temporary logic as CLICK coils (the old hold-text A3, prototype
  first). Suggesting `link=` and `physical=` (C): how() tries each bool kind against the outputs, a replay confirms
  it, and how() suggests the annotation without adding it. It suggests only when the logic is faster than a person
  can act. Printing a plant as its coil (B7) needs real T addresses, picked by the pane's snippet export. Still to
  name: a non-Bool rule's bit kind (`__set1__` proposed). See memory `project_clicknick_plant_pane`.
- **qev**, labqoat's small local decision model. Exploration only.
- **Task programs** (CLICK's interrupts as named blocks with a `.when()` trigger) and **ASCII send/receive**. Both
  were designed in April 2026 and never built. The notes are in git history (`scratchpad/interrupt-plan.md` and
  `scratchpad/send_receive_ascii.md`, removed 2026-11-15). [Sam]
- **A C-backed persistent map** in place of pyrsistent. It was parked in June 2026: about 0.6-0.7 ms off a 2.0 ms
  interpreted scan for a large refactor. A trial with `immutables` was 3x worse in its pure-Python fallback.
- The how() compare could count last-resort steps. [Sam]
