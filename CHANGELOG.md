# Changelog

<!-- Style guide: follow the Writing section of the root AGENTS.md. Write for a user
     deciding whether to upgrade.
     A version has these headings, in this order. Leave out an empty one.
     - "Breaking changes": the user may have to change code, tests or project files.
       Say what changed, then what to do.
     - "Added": something the user could not do before.
     - "Changed": something the user will see that asks nothing of them.
     - "Fixed": something that was wrong and is now right.
     One entry covers one thing. When a later change touches the same thing, rewrite the
     entry. If a heading has more than about eight entries, merge or cut some.
     Say "as a CLICK does" where that is the change. Link the docs instead of listing edge
     cases. Leave out fixes to anything no release shipped.
     Write the summary under the version heading when you make the release. -->

## Unreleased

## v0.29.0 (2026-12-28)

This release removes `how()`, `effect()`, `recovers()`, `cause(to=...)` and `stranded_bits()`. They tried to work out what a program would do. On ordinary programs, `how()` too often gave up or was wrong. To find out what a program does, step the PLC in a test. `why()` and `cause()` stay, and `why()` now says why it shows each rung. `simplified()`, which shows the contacts that turn an output on, now shows a form only when it is right.

Read Breaking changes before you upgrade. Upgrade the VS Code extension together with pyrung. If you use ClickNick, wait for a version that uses 0.29.0.

### Breaking changes

- `how()` is removed. So are the Console command `how Motor` and `AvoidCheckError`.
  Use [`why()`](https://pyrung.com/pyrung/guides/analysis-diagnosis/#why-whats-blocking-this) to see what blocks a tag. Then force or patch a tag, step, and call `why()` again.
- `effect()` is removed. So is the command `effect Motor`, in the Console and in the Chain tab.
  To see what a change does, step the PLC in a test and look. In the Console, type `patch Start true`, then `step`, then `get Motor`.
- `cause(tag, to=...)` and `recovers(tag)` are removed, and `assume=` with them. So are the commands `cause Motor:false` and `recovers Motor`, in the Console and in the Chain tab. `cause(tag)` still shows what changed a tag.
  To check that a tag can get a value, write a test that sets the inputs, steps the PLC and reads the tag.
- `plc.query.stranded_bits()` is removed. The coverage report has no `stranded_chains` any more. The coverage plugin ignores the `[stranded_chains]` table of a whitelist.
  Delete that table. To check that a latched bit can clear, write a test that turns it on, presses its reset and reads the bit. To find a bit that no rung resets, run `logic.check(extend_select={"COIL_STUCK_HIGH"})`. See the [rule reference](https://pyrung.com/pyrung/guides/ladder-lints/#rule-reference).
- A recording that holds a removed command now stops at that line. So does the test that pytest makes from the recording. A recording also stops at a `why` or `monitor` line with a misspelled name.
  Delete the lines that start with `how`, `effect` or `recovers`, and lines such as `cause Motor:false`. Correct the names. The guide in a project that pyrung generated still shows these commands. To update it, import the project again. The import also writes `src/plc/` again, so save a copy of that folder first if you edited it.
- `simplified()` gives another answer for some tags, because some forms in 0.28.0 were wrong. A form can also be missing. `form.expr` is then `None`, and `form.permissives` raises a `ValueError`.
  If a test compares a form or its permissives, check the new answer against your rungs and correct the test. Check `form.expr is not None` before you use a form. `form.reason` says why there is no form.
- The text of `why()` and of the messages of `plc.query.wait_edges_without_escape()` changed.
  If a test compares that text, correct the test.
- Some public names are removed, because nothing in pyrung uses them any more. The ones that you may have used are `fork(inherit_log=)`, `P1AM.get_slot()`, `ForLoopInstruction(instructions=)`, `CausalChain`, `compare_compatible()`, `pending_migrations()` and `SystemState.next_scan()`.
  Remove them from your code. A fork now always has the history of its parent, up to the scan that you fork from. On a P1AM, keep the block that `slot()` returns, because `get_slot()` returned the same block. Pass the body of a `ForLoopInstruction` as `body=`.

### Added

- `why()` now says why each rung is in the answer, so you can go from a contact to the rung that writes its tag and back. A line ends with `[writes Motor]` or `[for Ready in r3]`. A `*`, as in `[for *Ready in r3]`, marks a contact that passes no power in rung 3. In `to_dict()`, each rung has its `reasons`. See [Diagnosis](https://pyrung.com/pyrung/guides/analysis-diagnosis/#why-whats-blocking-this).

### Changed

- The messages of `plc.query.wait_edges_without_escape()` now name the tag that holds the step, as in `main step 3 (Step) waits on DoorClosed with no escape`.

### Fixed

- `simplified()` no longer shows a wrong form. It now reads a subroutine's rungs at the point of the call, and it no longer leaves out a reset, an early return or an earlier latch. A number has no form, and neither does a bit that a timer, a counter or `copy()` writes. The text then says why. See [When there is no form](https://pyrung.com/pyrung/guides/analysis-structure/#when-there-is-no-form).
- The debugger now finds more names. `get`, `run until`, `assert`, watches and breakpoint conditions find a block address such as `Rq2` before a scan has stored it. If the program has a `TagMap`, they also find a CLICK address such as `DS2`, and a mapped tag that no rung uses. `why`, `cause`, `monitor` and `simplified` now find a CLICK address too.
- `why`, `monitor`, data breakpoints and breakpoint conditions in the debugger now refuse a name that is in no rung, no structure and no `TagMap` (they accepted a typing mistake).
- A condition on a breakpoint, a logpoint or a data breakpoint now finds a choice label, such as `State == HELD` (it was never true).
- `send()` and `receive()` to a CLICK address now wait as long as `timeout_ms` says for each try (they always waited 1000 ms).

## v0.28.0 (2026-12-26)

This release makes it easier to find out why a tag is on or off. `why()` shows the whole rungs that write the tag, with live values, and `cause()` shows what changed in the scan that switched it. Both name the scans to look at next. A PLC that starts from a CLICK data dump now gets the zeros in the dump, and its clocks run.

Read Breaking changes before you upgrade. A tag with a default is no longer retentive, and a misspelled tag name in `patch()` or `force()` is now an error. Upgrade the VS Code extension together with pyrung. If you use ClickNick, upgrade it to 0.32.0.

### Breaking changes

- `run_function()` and `run_enabled_function()` are gone. A rung can no longer call a Python function. The finding codes `CPY_FUNCTION_CALL_VERIFY` and `CLK_FUNCTION_CALL_NOT_PORTABLE` are gone too.
  Use `math()` for a calculation. In a test, change tags between scans with `patch()`, or simulate the plant with the [physical harness](https://pyrung.com/pyrung/guides/physical-harness/).
- A run now ends at the scan in which a rung puts the PLC in STOP. That covers `run()`, `run_for()`, `run_until()`, the Console's `run` and `step`, and Continue in VS Code. 0.27.1 kept going. See [A rung that stops the PLC](https://pyrung.com/pyrung/guides/runner/#a-rung-that-stops-the-plc).
  If a test now ends early, check `plc.mode`. Another call restarts the PLC. Record a session again if its replay now fails.
- A tag, block slot or structure field with a default is no longer retentive, even with a default of 0. It goes back to its default at each STOP to RUN, and the CLICK export writes Retentive No. A CLICK never loads the initial value of a retentive address.
  - To keep the last value of such a tag, remove its default. Write `Int()`, or `X = Field()` for a named-array field `X = 0`.
  - If pyrung generated your code from a CLICK project, import the project again.
  - On a P1AM, a tag whose default you removed starts at 0 once if it still had its old default. Check it before you run the machine.
- A tag with both a default and `retentive=True` now starts at 0, as on a CLICK. 0.27.1 started it at the default. The CLICK check reports it as `CLK_RETENTIVE_INITIAL_VALUE`, which is an error in strict mode.
  Remove `retentive=True` if the tag must start at its default. For such a tag, `tag.default` is now 0 too, and `tag.initial_value` holds the default that you wrote.
- `why()` now returns a `LiveRungs`, and `cause()` returns a `StepCause`. 0.27.1 returned a `CausalChain` for both. `cause(to=...)` and `effect()` still return a `CausalChain`.
  - Read `rungs` in place of `steps`. The answers no longer have triggers, roots or a confidence.
  - Remove `deep=` and `since=` from calls to `cause()`. Each answer covers one scan.
  - The JSON of both answers changed in the same way. A DAP client can draw `heading` and the `lines` of each rung.
- A patch that you make in STOP now applies in the first scan in RUN. 0.27.1 dropped it at the restart. The Console's `replay` drops a patch that still waits, and its reply names the tag.
  If a test expects the patch to be gone, remove the patch. If a replay needs the patch, make it while you record.
- `patch()`, `force()` and `forced()` now raise a `KeyError` for a name that no tag has. 0.27.1 accepted a typo, so a test could pass without setting its input.
  Correct the name. To patch a tag that no rung uses, pass the tag itself, as in `plc.patch({Spare: 5})`. To patch a CLICK data dump, use `TagMap.patch_snapshot()`.
- Most Console commands now refuse a word that they do not use. In 0.27.1, `clear_forces Start` cleared every force, and `cause Motor to=false` answered another question.
  Type `unforce Start` and `cause Motor:false`. If a replay stops at such a line, correct the recording. The guide in a project that pyrung generated still shows the old form, so import the project again to update it.
- Every Console command now accepts a comment after a `#` that stands alone, as in `force Button true  # hold it on`.
  To write a `#` as a value, put it in quotes, as in `patch Sep "#"`. Do the same in your recordings.
- The CLICK check for a pointer that can run past its bank now also counts the pointer's power-on value when the copy that sets the pointer can skip its write. 0.27.1 missed that case.
  Give such a pointer a default inside the bank.
- `cause(tag, to=...)` and `recovers(tag)` now see that an `out()` turns off when its rung loses power. 0.27.1 called such a tag unreachable, and `recovers()` returned False. In the answer, a value that a tag still has to get is now a trigger, not an enabler.
  Correct a test that checks these answers.

### Added

- `why()` now shows the whole rungs that write a tag, as you would see them on the CLICK screen, and the rungs that lead to them. Each contact has its value, and a `*` marks one that passes no power. It also follows a copied or calculated value back to its source. See [Diagnosis](https://pyrung.com/pyrung/guides/analysis-diagnosis/#why-whats-blocking-this).
- `why(tag, scan=12)` shows the rungs as they ran in an earlier scan. In the Console, type `why Motor@12`. See [An earlier scan](https://pyrung.com/pyrung/guides/analysis-diagnosis/#an-earlier-scan).
- `cause()` now shows what differed between the scan that changed a tag and the scan before it, with the old and the new values. See [What changed?](https://pyrung.com/pyrung/guides/analysis-causal/#what-changed).
- In Python and the Console, `why()` and `cause()` now name the scans to look at next, so you can go back step by step to where a value came from. See [How the value came about](https://pyrung.com/pyrung/guides/analysis-diagnosis/#how-the-value-came-about).
- The Chain tab in VS Code can now run `why`, for the last scan or an earlier one.
- The Console's new `rtc` shows or sets the PLC's date and time, so you can test a shift change or midnight without waiting for it. Type `rtc 17:59:50`. See [The PLC's clock](https://pyrung.com/pyrung/guides/console/#the-plcs-clock).
- `pyrung.live` now exports `split_commands()`, which splits a typed line into its Console commands.
- `TagMap.patch_snapshot()` patches a CLICK data dump into a PLC that is already running. See [Loading PLC state](https://pyrung.com/pyrung/dialects/click/#loading-plc-state).
- For DAP client authors, `why` and `cause` now also return their answer as data in the `evaluate` response, and each `pyrungScanFrame` has the PLC's time in `rtc`.

### Changed

- An export that starts from the CLICK project you imported now lists each row whose Retentive setting it changes.

### Fixed

- A `reload` in the debugger now keeps the patches that wait for the next scan. 0.27.1 dropped them and did not say so. See [Reload](https://pyrung.com/pyrung/guides/console/#reload).
- A PLC that starts from a CLICK data dump now runs its clocks and date from its first scan. In 0.27.1, a light that blinks on `sys.clock_1s` stopped.
- A 0 in a CLICK data dump now loads into a tag that has another default. 0.27.1 started the tag at its default.
- `pyrung live` no longer splits a line at a `;` inside quotes, as in `pyrung live "patch Sep ';'; step"`.
- `cause(tag, to=...)` now also names a rung that has to `call()` the subroutine, and an `end_early()` that has to lose power. An input now counts as reachable.
- P1AM code that you generate again now loads the saved values of the tags that are still retentive. 0.27.1 loaded none of them when the set of retentive tags had changed.
- `replay` no longer stops at a recorded Modbus write to a tag whose name holds `: `. It also finds a file whose name holds two spaces in a row, as in `replay "a  b.rec" --harness off`.
- The tag values in VS Code no longer jump back to an earlier scan for a moment when you force or patch a tag while Continue runs.
- The Chain tab now lists the triggers and enablers of each step of an `effect` answer.
- `how()` no longer answers `Reached` for a goal that the program reaches only after it stops itself.

## v0.27.1 (2026-12-18)

A bug fix for recordings. Upgrade if you record sessions to replay as tests.

### Fixes

- A replay now starts where its recording started (0.27.0 replayed from power-on values with no forces). `record` writes the mode, the tag values, the forces and the bench links as the recording's first lines, and no longer warns about forces. A switch that you held on before `record` now stays on in the replay. `record save` names the state that the replay can't restore, such as edge detection. See [Where a replay starts](https://pyrung.com/pyrung/guides/console/#where-a-replay-starts).

## v0.27.0 (2026-12-18)

This release makes a recording replay your session exactly. Every change you make to the PLC, in VS Code, ClickNick or `pyrung live`, is now a console command, and `record` writes each one at the scan in which it happened. `force()` now does what a CLICK override does. Every rung reads the forced value, and every write to the tag is discarded. Upgrade ClickNick and the VS Code extension together with pyrung, because the debugger no longer accepts the old requests that changed the PLC. If you force tags in tests or write a DAP client, read Behaviour changes first.

### What's new

- `record` now records every change you make in VS Code, ClickNick or the console, and `replay` makes each one again at the same scan. That covers a write, a Force, a mode change, a speed change and each write from a Modbus client. A recording also holds the scans that ran between two commands as a `run N` line, how long each scan took when the PLC runs at a realtime scan time, and the PLC's clock at its start. The replay then runs the same scans, and its timers and `rtc.*` tags read the same (0.26.0's replay could run fewer scans).
- The console's new `scan_times` sets how long each of the next scans takes, as in `scan_times 0.5 0.25`. A recording writes a `scan_times` line for each scan that took a time other than the PLC's scan time.
- A `stop` typed in the VS Code Console, the ClickNick Console or `pyrung live` now ends a long `run`, `step`, `how` or `replay`, whichever of the three started it (0.26.0 ended only a `run` or `how` that `pyrung live` sent, and only from `pyrung live`).
- Every console command that names a tag now accepts the name in quotes, as in `force "Start PB" true`. A recording writes a tag name that holds a space in quotes, so its replay runs the same commands.
- The console's `patch` now takes several tags, as in `patch Button true Speed 5`, and the next scan applies them together. It skips a tag that the program doesn't have and applies the rest.
- The Variables view's Forces scope lists each force that waits for a rung, as in `C2 (waits for a rung)`. The Data View shows the tag's row in italics.
- The VS Code Data View's Write Values now patches the tags the program has and names the ones it skipped (0.26.0 refused the whole write). The Data View shows no Force button on a system tag.
- `branch()` now works in a `with rung()` inside a `forloop()`, as in any CLICK rung (0.26.0 raised `RuntimeError`). `ladder_to_pyrung()` and `ladder_to_pyrung_project()` now also open a project with a For loop that holds a rung that CLICK's Syntax Check refuses or that laddercodec cannot decode (0.26.0 refused the project). The scan stops at that rung, as it does outside a loop.
- For DAP client authors, the console's `force`, `unforce`, `clear_forces`, `patch`, `mode`, `speed`, `link`, `unlink`, `restore`, `links`, `monitor` and `unmonitor` return their outcome as fields of the `evaluate` response. A refused force, patch, mode change or link returns a `code` and its `targets`. `mode run` and `mode stop` take forces and patches as one JSON argument, and `reload` takes a reload plan.
- For DAP client authors, each `pyrungScanFrame` lists the forces that wait for a rung in `waiting`. `pyrungScanFrame`, `pyrungListLinks` and the console's `link` and `unlink` say which bench links wait for a rung, and the end that each one waits on. `pyrungSeek` also returns `forces`, the forces that the scan held. `pause` takes `"pyrungFinishScan": true` and finishes the scan before it stops, as a CLICK does.

### Behaviour changes

- The debugger no longer accepts the DAP requests that change the PLC: `pyrungForce`, `pyrungUnforce`, `pyrungClearForces`, `pyrungPatch`, `pyrungSetMode`, `pyrungSetSpeed`, `pyrungLink`, `pyrungUnlink`, `pyrungRestoreLink`, `pyrungSetLinks`, `pyrungReload` and `pyrungStepScan`. Each of them now fails as an unsupported command.
  Send the console command as the `expression` of an `evaluate` request instead, such as `force Start true`, `mode run {"forces": {"X001": true}}` or `step`. The `evaluate` response returns the request's fields beside `result`. In place of `pyrungSetLinks`, send `links bench on` or `links bench off`, and one `links enable` or `links disable` line for each tag. Each line is a separate change. A `step` stops at a breakpoint on the first rung of the next scan (`pyrungStepScan` ignored breakpoints).
- `force()` now does what a CLICK override does. Every rung reads the forced value for the whole scan, and every write to the tag is discarded (0.26.0 let a rung change a forced tag, and the rungs below it read the change).
  If a test or a recording needs a rung to change a tag, patch the tag instead of forcing it.
- `force()` and `forced()` now refuse every system tag with `ValueError` (0.26.0 accepted the writable ones, such as `system.rtc.apply_date`). A recording that forces one stops at that line.
  Patch the tag instead, in code and in the recording.
- In the debugger, a force on a tag or address that no rung uses now waits for the first reload that brings a rung that uses it (0.26.0 forced it at once). A force whose tag a reload removes waits at the tag's old address (0.26.0 dropped it).
  Read `waiting` in the response, or the Forces scope, to see which forces wait. Run `unforce` on the address if you don't want a force back.
- In the debugger, a bench `link` or `unlink` on a tag or address that no rung uses now waits for the first reload that brings a rung that uses it (0.26.0 refused it). A bench link whose tag a reload removes waits at the tag's old address (0.26.0 dropped it). If the new program gives that address another tag, the link runs on that tag.
  Run `links` to see which bench links wait, and `restore` on the address to remove one.
- A patch in the debugger now skips each tag that the program doesn't have or that no rung uses, and applies the rest. It refuses a patch that would skip every tag it names. 0.26.0's `pyrungPatch` refused the whole request for a tag the program didn't have, and patched a tag that no rung uses.
  Read `unreached` in the response to learn which tags the patch skipped. To set a tag that no rung uses, add a rung that uses it, or write the tag from a Modbus client.
- While you record, the VS Code history panel now refuses to fork, and the console's `replay` refuses to run (0.26.0 did both, and the recording no longer matched the session).
  Run `record stop` before you fork or replay.
- The console's `step` and `run` now stop when the scan finishes, with no scan open (0.26.0 paused at the first rung of the next scan). The console's "now at scan N" names the finished scan, one lower than in 0.26.0.
  A DAP client reads the finished scan from the trace that follows the stop.

### Fixes

- The console's `assert` now reads the value that `get` shows. That includes system tags, and a force or a patch made since the last scan.
- The console's `unforce` on a tag with no force now does nothing (0.26.0 gave an internal error). So does `unmonitor` on a tag with no monitor (0.26.0 gave an error).
- In VS Code, the call stack now moves to the first rung when a force or a patch restarts a paused scan (0.26.0 kept it on the rung of the dropped scan).
- When VS Code pauses on a rung, the Data View, the graph and the values beside the code now show what the scan has written so far (0.26.0 showed the last finished scan).
- In STOP, or while paused between scans, the Data View and the values beside the code now show a Force's value at once (0.26.0 showed the old value until the next scan). A CLICK shows an override the same way.
- The console's `pause` now finishes the scan before it stops, as its reply says (0.26.0 stopped at the next rung).
- The history of a forked PLC now replays its scans without the forces that only its parent held (0.26.0 could replay them with those forces).

## v0.26.0 (2026-12-13)

This release brings pyrung closer to a CLICK. A tag from a retentive row of a nickname CSV now starts at zero, as it does on a CLICK. The scan now stops at a rung that CLICK's Syntax Check refuses. A nickname CSV that you import and export again keeps every part of each row, and only your edits change. Upgrade if you import CLICK projects or edit nickname CSVs. The import refuses more than 0.25.0 did, so read Behaviour changes first.

### What's new

- The `project_to_csv.py` of a project made by `ladder_to_pyrung_project()` writes the imported `nicknames.csv` back with only your edits changed. `TagMap.to_nickname_file()` does the same in your own script with `base=` and `base_export=`. To get this in a project made by 0.25.0, import the CLICK project again. See [Export a project that you imported](https://pyrung.com/pyrung/dialects/click/#export-a-project-that-you-imported).
- Tags, `slot()`, `Block`, `UDT` and `NamedArray` accept `comment_extra=`. It holds the parts of a CLICK Address Comment that pyrung does not read, and the nickname CSV export writes them back.
- `sc.slot()` and `sd.slot()` at an address that a `system` tag reads now accept CLICK's own nickname for the address, and CLICK's initial value as `default=`.
- `pyrung.click.export_project_nicknames()` writes the nickname CSV of a project made by `ladder_to_pyrung_project()` from its tags alone. A program that does not build still exports.
- `pyrung.click.QUIET_FLAGS` lists the flags that the import does not warn about, such as `lock`.

### Behaviour changes

- `TagMap.from_nickname_file()` and `parse_tag_meta()` now accept a flag that pyrung does not know, such as `readonyl` (0.25.0 raised `ValueError`). `TagMap.from_nickname_file()` warns about the flag, and the export writes it back.
  Check the spelling of each flag that the warning names.
- `parse_tag_meta()` now puts each flag that pyrung does not read, such as `lock`, in `TagMeta.unread` (0.25.0 dropped `lock`). `[lock]` alone gives a `TagMeta` (0.25.0 gave None). Two `TagMeta` are equal only when their `unread` flags match.
  To compare only the flags that pyrung reads, compare `dataclasses.replace(meta, unread=())`.
- A tag from a retentive row of a nickname CSV now starts at its type's zero in simulation, in `how()` and in generated CircuitPython code (it started at the row's Initial Value). A CLICK does the same. `TagMap.to_nickname_file()` still writes the Initial Value.
  If a test needs the old start value, `patch()` it in at the start, or untick Retentive on the row in CLICK.
- `ladder_to_pyrung_project()` now writes a retentive named-array or UDT field as `Field()` (it wrote `= 0`). Validation reports such a field when a comparison or a timer preset reads it and no rung writes it.
  Write the field in a rung, or give it a start value with `Field(retentive=False, default=...)`.
- `ladder_to_pyrung()` and `ladder_to_pyrung_project()` now import a rung that CLICK's Syntax Check refuses as `as_drawn()` with the rung's CSV rows (0.25.0 refused some such rungs and built the rest as logic that runs, often not the logic that the rung draws, with a warning only for a bridge and a contact with a wire around it). The scan stops at that rung, and the rungs after it in its main program or subroutine never run. The export to CLICK writes the rows back unchanged. See [A rung that CLICK's Syntax Check refuses](https://pyrung.com/pyrung/dialects/click-codegen/#a-rung-that-clicks-syntax-check-refuses).
  Redraw the rung in CLICK until its Syntax Check passes, then import the project again.
- The import now refuses each of these (0.25.0 read them):
  - a CSV without laddercodec's header, or with a row of fewer than 33 cells
  - a cell that laddercodec refuses, such as `on_delay(T1)` with no accumulator or `.jump(2)`
  - a keyword that the instruction doesn't take, such as `count=` on a `send()`
  - a keyword given twice (0.25.0 kept the second value)
  - an argument on a pin row, such as `.reset(1)`
  - an option that CLICK doesn't offer, such as `oneshot=1` on a `latch()`, a `.reset()` row under an `off_delay()`, or `presets=` on an `event_drum()`
  - a subroutine name that CLICK refuses, such as a name over 24 characters

  Fix the cell or the name in CLICK and export the CSV again, or write the CSV again with `pyrung_to_ladder()`. A CSV that you write yourself must match what CLICK exports, such as `on_delay(T1,TD1,preset=250,unit=Tms)` or `.jump(DS2)`.
- The import now refuses a rung inside a For loop when the rung fails CLICK's Syntax Check (0.25.0 imported some of them).
  Redraw the rung in CLICK until its Syntax Check passes, then import the project again.

### Fixes

- The conveyor example and the tutorial now stop the belt when neither Auto nor Manual is on (the belt kept running).
- Importing a nickname CSV and exporting it again now keeps every part of each Address Comment, such as another tool's `<Cmd.Params bg="Green">` marker and the `lock` flag (it dropped some). A project made by `ladder_to_pyrung_project()` now exports the comments and flags of its named addresses and the colour of each block marker (it dropped them).
- `TagMap.to_nickname_file()` and a project made by `ladder_to_pyrung_project()` now export SC and SD rows with their nicknames, comments, initial values and flags (they dropped them). The generated `system_tags.py` declares the rows that have CLICK's nicknames, such as `_Watchdog Timer Error`.
- The ladder export no longer refuses a name over 24 characters that pyrung made, such as `Pump10_Speed_Setpoint_rpm`. The nickname CSV export leaves such a name out, and the import makes it again.
- Validation no longer reports `CLK_TXT_INITIAL_VALUE` for a retentive TXT.
- Exporting a one-instance UDT now writes its `<Name.field:udt />` marker, so importing the file gives the UDT back.
- A CSV cell `copy(DS1,TXT1,convert=to_text())` now imports with the leading zeros kept, as a CLICK runs it (it imported as `to_text()`, which leaves them out).
- The import now reads CLICK's input and output words (`XD0` to `XD8`, `YD0` to `YD8`, `XD0u`, `YD0u`), such as `copy(DS1,YD5)` (it refused them, so the whole project failed to open).
- `==` on a tag of an `InputBlock` or `OutputBlock`, such as `xd[1] == 0x1234`, now gives a condition (it gave `False`, so `rung()` raised `TypeError`).

## v0.25.0 (2026-12-10)

Upgrade if your project has a subroutine that main never calls. The export now keeps it, as a CLICK does, and `check()` warns about it. Regenerate a project made before this release, or change one line of its `main.py`.

### What's new

- `Program(subroutines=package)` keeps every `@subroutine` in the package, called or not, as a CLICK does. The project that `ladder_to_pyrung_project()` writes passes its `subroutines` package, so the export keeps a subroutine that main never calls.
- `check()` now warns about a subroutine that main never calls (`CALL_NEVER_CALLED` is on by default).

### Behaviour changes

- The export of a project generated before this release still leaves out a subroutine that main never calls.
  Generate the project again, or change `with Program() as logic:` in `main.py` to `with Program(subroutines=subroutines) as logic:` after `from . import subroutines`.

### Fixes

- `ladder_to_pyrung()` and `ladder_to_pyrung_project()` now read the subroutine CSVs when main calls none of them (they left them out).

## v0.24.1 (2026-12-10)

Upgrade if you run the code that `ladder_to_pyrung()` writes, especially many times in one process.

### What's new

- The code that `ladder_to_pyrung()` writes now runs from a string as well as from a file. Each structure, timer and counter call passes its name, as in `Pump = PumpType("Pump")`.

### Performance

- Code from `ladder_to_pyrung()` runs faster and uses less memory. A 5,056-line program builds in 0.31 s (it took 1.31 s).

## v0.24.0 (2026-12-09)

Upgrade if your program uses `Timer[1]`, `Counter[1]`, `clone()`, `@udt` or `@named_array`, or if you validate programs for CLICK. A structure is now a class that you call, and `udt`, `named_array` and `clone()` are gone. `TagMap.validate()` now fails on every program the export would refuse, in both modes. The step count comes from laddercodec. Read Behaviour changes first, because most programs that use structures need a small edit. pyrung now needs laddercodec 0.11.0 or later.

### What's new

- A structure is now a class that you call. Write `class PumpType(UDT): ...` and then `Pump = PumpType(count=3)`, or `Fill = Timer()`. The structure takes its name from the variable that you assign the call to.

### Behaviour changes

- `TagMap.validate()` now fails on a program that the export would refuse, in both modes. Each such finding is in `report.errors` (0.23.0 put it in `report.hints` or `report.warnings` in warn mode). These include:
  - a pointer into a block mapped at an offset, and a pointer range such as `c.select(ds[1], ds[2])`
  - a range that is not consecutive addresses in one bank
  - a constant that a hex register or the end of TXT cannot hold
  - `//` in `math()`, and a formula that CLICK's Math dialog refuses
  - `immediate()` on a coil outside Y
  - a tag with no CLICK address
  - a drum event built with `And()` or `Or()`, and a subroutine name that CLICK refuses

  If a test looks for one of these in `report.hints` or `report.warnings`, look in `report.errors`.

  Validation also fails on three faults that 0.23.0 passed with no finding:
  - a text constant with a NUL among other characters, such as `"a\x00b"`
  - a `send()` or `receive()` whose target is only a name
  - a `forloop()` that shares its rung with another instruction or a `branch()`, or that sits inside a `branch()`
- `allow=` now raises `ValueError` when it names `CLK_COPY_RANGE_NOT_CONSECUTIVE`, `CLK_BANK_UNRESOLVED`, `CLK_MATH_FLOOR_DIV` or any other code the export never writes (0.23.0 accepted the code, and the export then failed). The message names the code.
  Fix the finding, and remove the code from `allow=`.
- `@udt` and `@named_array` are gone.
  Subclass `UDT` or `NamedArray` and call the subclass. The name comes from the variable you assign the call to, so `@udt class Pump` becomes `class PumpType(UDT)` and `Pump = PumpType()`. `count=` goes on the call. A named array's type and stride go on the class line, as in `class SlotType(NamedArray, base_type=Int, stride=2)`. If you do not assign the call to a variable, pass the name, as in `PumpType("Pump")`.
- `Timer.clone()` and `Counter.clone()` are gone.
  Call the class with the same arguments: `Timer.clone("T", count=500)` becomes `Timer("T", count=500)`.
- `Timer[1]` and `Counter[1]` now raise `TypeError` (0.23.0 returned the tags of one shared timer named `Timer`).
  Make the timer first with `T = Timer("T")`, then write `T[1]`.
- `Program()` now raises when two different structures in it have the same name (0.23.0 built it, and both structures wrote the same tags).
  Give each structure its own name.
- A flag passed to the call (`readonly`, `external`, `final`, `public`) now reaches each field that its `Field()` leaves unset (0.23.0's `clone()` marked no field). `Counter("Batch", public=True)` marks every field of `Batch` public, and the nickname CSV adds `[public]` to their rows.
  To mark only some fields, put the flag in those fields' `Field()`.
- `Timer(readonly=True)` and `Counter(readonly=True)` now raise (0.23.0's `clone()` accepted the flag and marked no field).
  Drop `readonly=`.
- Code that `ladder_to_pyrung()` generates uses the class forms, and it now runs only from a file. An `exec()` of the generated string raises `PyrungNameError`.
  Write the code to a `.py` file and run or import that file.
- `estimate_steps()`, `StepEstimate` and `CLICK_STEP_LIMIT` are gone from `pyrung.click` and `pyrung.click.ladder`.
  To count the steps of an exported program, write it with `bundle.write(folder)` and call `laddercodec.steps(laddercodec.read_bundle(folder))`. The limit is `laddercodec.STEP_LIMIT`.
- The step count in `CLK_STEP_LIMIT` now comes from laddercodec, which counts a Math by the length of its addresses as CLICK does. A program near the limit can gain or lose the finding.
  If a test matches the count in the finding's text, update the number.

### Fixes

- `stop` in `pyrung live` now ends a running `run` and keeps the scans already run (0.23.0 ran every scan first).

### Performance

- `TagMap.validate()`, `pyrung_to_ladder()` and `PLC()` take less time on a large program. On a program of about 3,800 rungs, `TagMap.validate()` takes about half the time that 0.23.0 took.

## v0.23.0 (2026-12-08)

Upgrade if you export programs to CLICK. The export now refuses more cells that CLICK can't paste, even when you allow their finding. It also writes constants, contacts and addresses as CLICK saves them. `run_for()` no longer runs an extra scan. Read Behaviour changes first, because a test that counts scans, or that looks for a finding in `report.hints`, may fail. pyrung now needs laddercodec 0.10.0 or later.

### Behaviour changes

- `run_for(5)` at `dt=0.1` now runs 50 scans (0.22.0 ran 51).
  If a test counted on the extra scan, add one more scan.
- `dt=0` or a negative `dt` now raises `ValueError` (0.22.0 accepted it, and `run_for` never returned).
  Pass the scan time in seconds, such as `dt=0.010`.
- An export now refuses any cell that uses a tag in an unmapped Block, even when `CLK_BANK_UNRESOLVED` is allowed (0.22.0 wrote the tag's name).
  Map the Block to CLICK addresses in the TagMap.
- An export now refuses a `math()` formula that CLICK's Math dialog refuses, even when you allow its finding (0.22.0 wrote the formula).
  Rewrite the formula as the finding's hint says.
- An export now refuses a `send()` whose `source` or `remote_start` CLICK's Send dialog refuses, such as bits sent to a register, even when you allow `bank-not-allowed` (0.22.0 wrote the cell).
  Move the operand to a bank that the finding's hint lists.
- An export now refuses a drum event built with `And()` or `Or()`, even when you allow `not-an-address` (0.22.0 wrote the cell).
  Copy the condition into a C bit and use that bit as the event.
- An export now refuses a `time_event_drum()`, or a `time_drum()` with a tag preset, whose accumulator is not a TD address. It refuses the drum even when you allow `bank-not-allowed` (0.22.0 wrote the cell).
  Map the accumulator to a TD address.
- An export now refuses a `debounce()`, `flasher()` or `timed()` whose unit CLICK's Out dialog lacks, such as hours, even when you allow `coil-time-unit` (0.22.0 wrote the cell).
  Use the unit that the finding's hint names, and scale the preset.
- An export now refuses a `raw()` box whose text it can't read, such as `raw("Email", "0x1")` (0.22.0 wrote the text).
  Import the box from CLICK again, or export with `validate=False`.
- Validation in warn mode now reports these findings as warnings (0.22.0 reported hints):
  - `CLK_BANK_UNRESOLVED`
  - a `math()` formula that CLICK's Math dialog refuses
  - a `send()` operand that CLICK's Send dialog refuses
  - every finding on the drums above
  - `coil-time-unit`, and every other finding on the same coil

  If a test looks for one in `report.hints`, look in `report.warnings`.
- The export now counts each box at the height CLICK draws it, such as 2 rows for Copy or Search and 3 for Send, Receive or a debounce coil. It refuses a rung over 32 rows (0.22.0 counted CSV rows).
  Split the rung into smaller rungs.
- A long rung comment no longer stops a program from building (0.22.0 raised `ValueError` past 1400 characters). The CLICK export refuses a comment over the 1400 bytes that CLICK stores.
  Shorten the comment until the export accepts it.
- The export now refuses a subroutine name that CLICK refuses or that can't be a file name (0.22.0 wrote it). Validation in warn mode reports it as a warning. The program still builds and runs. The export refuses these names:
  - a name over 24 characters
  - a name that holds any of `\ / : * ? " < > |`
  - a name that holds a control character, such as a tab
  - a name that starts or ends with a space
  - a blank name
  - a Windows device name, such as `CON`
  - two names that differ only in the case of A-Z
  - two names that Windows would save as one file, such as `é1` and `É1`

  Rename the subroutine.
- `to_text(hex=True)` now exports 0xE as `Eh` and 0x1E as `1Eh` (0.22.0 wrote `0Eh` and `01Eh`). The import now reads `0Eh` as `hex=2`.
  If you want the leading zero, write `hex=2` or `hex=3`.

### Fixes

- A `forloop()` whose rungs add up to more than 32 rows now exports (0.22.0 refused it). CLICK limits each rung of the loop to 32 rows. The limit does not apply to the whole loop.
- `rewind(0.5)` at `dt=0.1` now goes back 5 scans (0.22.0 could go back 6).
- `rewind()` and `history.at_or_before_timestamp()` now find the right scan for a PLC whose `initial_state` clock did not start at 0.
- The export now writes an immediate contact as `X001.immediate`, as a CLICK does (0.22.0 wrote `immediate(X001)`). The import reads both.
- A `copy()` to or from `xd0u` or `yd0u` now exports with an empty TagMap (0.22.0 refused it).
- The export now writes a real constant in a Copy, a Fill or a Math formula as a CLICK saves it, such as `3E+38` or `1.234568E+07` (0.22.0 wrote `3.0E+38` and `12345680.0`).
- The export now writes a Math constant such as `1/3` as `3.333333E-01`, so CLICK keeps all 7 digits (0.22.0 refused it).
- The export now writes a Send or Receive remote start such as `X1` as `X001` (0.22.0 wrote `X1`). A CLICK runs both the same.
- The export now writes a Modbus TCP IP without leading zeros, such as `10.0.0.5`, as CLICK's IP box saves it (0.22.0 wrote `010.000.000.005`).
- A Send or Receive remote start of `XD1` or `YD1` now exports as written (0.22.0 wrote `XD2`, another register). `XD8` and `YD8` now export (0.22.0 raised `ValueError`).
- In the exported CSV, a box now starts below every row of a 2- or 3-row box above it, as CLICK draws it. Pasting the CSV gives the same rung as before.

## v0.22.0 (2026-12-04)

Upgrade if you import CLICK programs that copy or fill hex constants into TXT, or if you read CLICK system addresses through `sc` and `sd`. `sd[21]` and `system.rtc.month` are now one value. Read Behaviour changes first, because `sc` and `sd` slots have new names and the generated project guides no longer mention ClickNick. pyrung now needs laddercodec 0.7.1 or later.

### What's new

- `copy(0xF, Txt[1], convert=to_text(hex=True))` writes an integer constant in hex, as a CLICK Copy of `Fh` does. `hex=4` exports `000Fh`, and an import keeps a constant's leading zeros.
- `fill(0xF, Txt.select(1, 4), hex=True)` puts "F" in each TXT, as a CLICK Fill of `Fh` does. An imported Fill of `Fh` now runs too (0.21.1 raised `ValueError`).
- `copy(0x1E, Txt[1], convert=to_binary(hex=True))` exports its constant in hex, as `1Eh`.
- `copy(DS[1], Txt[1], convert=to_binary(termination_code="$0D"))` writes the byte, then the code into the next TXT, as a CLICK Copy Binary does.
- `fill(1.5, Txt.select(1, 4))` now builds, imports and runs as a CLICK does. It also writes the TXTs after the range (here TXT5..TXT12). Validation warns about them.
- The import now warns about each CLICK instruction that pyrung cannot run, such as an Email. The warning names the program and the rung.
- `ladder_to_pyrung_project(host_guides=[...])` links a tool's own guide files from pyrung's guides.
- The generated `AGENTS.pyrung.md` now shows how to write a test for the program.

### Behaviour changes

- pyrung now requires laddercodec 0.7.1 or later (it required 0.5.1).
  If you pin laddercodec, pin 0.7.1 or later.
- Importing a CLICK Copy of `Fh` into `TXT` now stores "F" (0.21.1 stored "15"). The same goes for any hex constant from `0h` to `FFFFh`.
  Import the program again.
- A CLICK Fill with a termination code now imports as `raw(...)`, with a warning (0.21.1 imported a Fill and lost the code). `raw(...)` does nothing when pyrung runs.
  Replace it with a Fill that has no code.
- An `sc` or `sd` slot that has a system tag is now that tag. `sd[21].name` is `"rtc.month"` (it was `"SD21"`). `sd.slot()` and `sc.slot()` now raise `ValueError` if you set most settings on such a slot, such as `name`, `default`, `retentive` or `min`.
  Read `system.rtc.month` instead of `"SD21"`. A patch or a force by the name `"SD21"` no longer changes `sd[21]`.
- A write to a system address now reaches its system tag. `out(sc[50])` turns on `system.sys.cmd_mode_stop` (it turned on a tag named `SC50`). In `PLC`, a write to a read-only one such as `copy(1, sd[21])` raises `ValueError`.
  Remove the write.
- `ladder_to_pyrung_project()` no longer takes `workspace_kind`, and its guides no longer mention ClickNick.
  Drop the argument and any import of `WorkspaceKind`. If a tool builds your project, list the tool's own guides in `host_guides`.
- When you generate a project again, pyrung now rewrites `click-cheatsheet.md`. It also rewrites the line that holds `<!-- pyrung:guidance -->` in `README.md`, `AGENTS.md` and `CLAUDE.md`.
  Keep your own text off that line and out of the cheatsheet.

### Fixes

- An `sc` or `sd` slot and its system tag are now one value, such as `sd[21]` and `system.rtc.month`. In 0.21.1, `blockcopy(sd.select(21, 26), ...)` and `sd[Ptr]` read 0.
- A pointer such as `DS[Ptr]` inside an expression now raises `TypeError` when you build the program, with a message that says what to do. In 0.21.1, `DS[1] + DS[Ptr]` built, then failed in the scan.
- You can now import a CLICK program that reads the clock both by address and as a range, and export it. 0.21.1 refused the export with `CLK_ADDRESS_IDENTITY_CONFLICT`.
- `system.sys.scan_time_min_ms` now reads the shortest scan time in `CompiledPLC` (it read 0).
- You can now export `fill("é", ...)` into TXT (0.21.1 refused it).
- An imported CLICK Copy Binary of a constant into TXT, such as `16` or `1Eh`, now runs and exports unchanged (0.21.1 imported it as `raw(...)`, which did nothing when pyrung ran).
- You can now import a CLICK Copy Binary with a termination code (0.21.1 raised `ValueError`).
- You can now import a CLICK program that has an immediate contact written as `X001.immediate` (0.21.1 raised `ValueError`).
- A pin such as `.reset()` now accepts `immediate(X1)` (0.21.1 raised `TypeError`).
- You can now export an immediate contact on the rung or a pin of any instruction, such as a timer or counter (0.21.1 refused some with `CLK_IMMEDIATE_CONTEXT_NOT_ALLOWED`).

## v0.21.1 (2026-12-03)

Upgrade if you import CLICK programs, or export a nickname CSV. An import now keeps each address's Retentive setting. A nickname CSV export now keeps every `T`, `TD`, `CT` and `CTD` address that you configured. Read Behaviour changes first if you use `:named_array` groups.

### Behaviour changes

- A `:named_array` group with a gap before a named field now imports as separate tags, and `TagMap.from_nickname_file(..., mode="strict")` raises `ValueError` (0.21.0 put the field on the wrong address).
  Move the gap to the end of each instance to keep the array.

### Fixes

- Importing a CLICK program now keeps each address's Retentive setting, and its initial value if it is not retentive (0.21.0 could lose either). System memory is not included.
- Importing also keeps the comments of `:udt` and `:named_array` addresses that have no nickname (0.21.0 lost them).
- `to_nickname_file(blocks=...)` now writes every `T`, `TD`, `CT` and `CTD` address that you configured (0.21.0 left out an address that the tag map did not hold). CLICK validation now checks these addresses too.
- `to_nickname_file()` no longer writes extra rows for your own mapped block that has the name of a CLICK bank, such as `C` (0.21.0 wrote them, with duplicate nicknames).
- The code from a `:named_array` import now runs when no other tag has its type (0.21.0 could write code that stopped with a `NameError`).

## v0.21.0 (2026-11-29)

Upgrade if you write to pyrung's soft PLC from ClickNick or another Modbus client, debug in VS Code, or use `how()` with `immediate()`. A client now reads back its own write before the next scan, as a CLICK does. Read Behaviour changes first, because `debug.abandon_scan()` is gone and a forced tag now reads as its force.

### What's new

- `PLC.live_value(tag)` and `CompiledPLC.live_value(tag)` read a tag as a Modbus client sees it now, with no `with` block.
- pyrung now warns when a `debounce()`, `flasher()` or `timed()` preset stays 0, as it does for timers and counters (`CMP_PRESET_STAYS_ZERO`). The finding prints the call and marks the preset.
- pyrung now warns when `==` or `!=` compares the `mean()` of an integer range with a value that the mean cannot equal exactly, such as 3.3333 against the mean of three slots (`CMP_EQ_ON_COMPUTED_REAL`). It warns against any value when the range is a `Dint` range or so long that its sum may not be exact.

### Behaviour changes

- `plc.debug.abandon_scan()` is removed. A paused scan that you drop now leaves its patches pending for the next scan.
  To drop a paused scan, close its generator, such as `steps.close()`.
- A read of a forced tag, such as `Tag.value`, now returns the force when a write is also pending (0.20.0 returned the write). The next scan stores the force.
  Unforce the tag first if a test reads back its write.

### Fixes

- A Modbus client of the soft PLC now reads back its write before the next scan, as a CLICK does (0.20.0 returned the value from the last scan).
- A ClickNick Data View write of several TXTs now stores each one. A write to one register of a DD, DF or CTD now keeps the other register.
- The debugger's Tags pane and watches, and the console's `get`, now show a write that waits for the next scan.
- A scan that raises now leaves its pending writes for the next scan (0.20.0 lost them).
- A scan that raises while the simulator runs freely, in a VS Code continue or in ClickNick's Simulator in RUN, now stops the run. ClickNick switches to STOP (it kept showing RUN).
- A debug launch now uses only its own project's TagMap (0.20.0 could take the TagMap of a project that ran earlier in the same process).
- `how()` and the other analyses now read a tag in `immediate()` as they read the plain tag (0.20.0's `how()` stopped on goals such as a value that `pack_bits()` packs from inputs in `immediate()`).
- The CircuitPython check now reports a tag in `immediate()` that is not P1AM I/O, in a contact or in an instruction such as `out()` (0.20.0 skipped it).
- `CompiledPLC` now starts with the same tags as `PLC`, such as a slot that `map_to()` names inside a `fill()` range.
- `set_rtc()`, monitors and breakpoints now work on the PLC that `replay_to()` returns (0.20.0 ignored all three on it).

## v0.20.0 (2026-11-28)

Upgrade if you use ClickNick, import CLICK projects, store characters such as `€` in TXT tags, or need CLICK's conditional END, which is now `end_early()`. When you build the program, pyrung now raises an error for more programs that a CLICK cannot run, such as text in a `math()` or in a rung expression. Read Behaviour changes first. pyrung 0.20.0 needs pyclickplc 0.13.0 or later, and upgrading pyrung upgrades it.

### What's new

- `end_early()` ends the main program's scan when its rung is true, as a CLICK's conditional END does. `ladder_to_pyrung()` imports a conditional END as `end_early()`, and the CLICK export writes it back. The generated CircuitPython code runs it too.
- A TXT now holds the 27 Windows-1252 characters of the bytes 80h..9Fh, such as `€`, as a CLICK does (0.19.0 refused them). `copy("€", ...)` stores the byte 80h, and Modbus, `send()`, `receive()` and the generated CircuitPython code use that byte too.
- CLICK validation reports `CLK_TXT_INITIAL_VALUE` when a CLICK would start a TXT with a different character from its initial value, such as `€`. The ladder export warns about it.

### Behaviour changes

- `forloop()` now raises `TypeError` at build when its count is in `immediate()` (it read a `Dint` count as 16 bits). CLICK's For has no immediate count.
  Pass the count tag without `immediate()`.
- `send()` and `receive()` now raise `TypeError` at build when a status is not one tag, such as `sending=immediate(Y[1])` (they raised `AttributeError`).
  Pass one tag, without `immediate()`.
- `math()` now raises `TypeError` at build when its formula is a TXT tag or text, such as `math("5", DS1)` (0.19.0 read a digit as its number). CLICK's Math reads only numbers.
  Copy the text into a number tag first, with `copy(..., convert=to_value)`.
- `math()` into a `Word` now raises `TypeError` at build when its formula reads or computes a `Real`, such as a `Real` tag, `1.5`, `sqrt()` or `**` (it built).
  Copy the `Word` tags into `Int` or `Dint` tags, write the Math into an `Int`, `Dint` or `Real` tag, then `copy()` the result into the `Word`.
- `math()` of a range alone into a `Bool` now raises `TypeError` at build (`PLC` stored True, and `CompiledPLC` raised at the scan).
  Pass one value, such as the range's `.sum()`.
- `search()` now raises at build for a value or a range that it cannot search, such as empty text, `None` or a range of `Bool` tags (it raised at the scan in some runners). Over TXT tags, it also raises for an operator other than `==` or `!=`, and for an expression as the value (it searched for the text that the expression built).
  Search TXT tags with `==` or `!=` for text or a TXT tag. `"\x00"` finds a blank character. Search `Int`, `Dint`, `Real` or `Word` tags for one tag, constant or expression.
- A TXT now reads 27 of the bytes 80h..9Fh as their Windows-1252 characters, such as `€` for 80h (0.19.0 read `"\x80"`). pyrung raises `ValueError` for text that no TXT holds, such as `"\x80"` or `"Ā"`, in a patch, a default, a `copy()`, a comparison, a `search()`, a TXT tag's `choices` or a link trigger.
  Write the Windows-1252 character, or copy the byte into the TXT with `convert=to_binary`.
- The ladder export, `to_nickname_file()` and `ladder_to_pyrung_project()` now refuse a TXT initial value of a line feed, a carriage return or 1Ah with `CLK_TXT_INITIAL_REFUSED` (they wrote it). CLICK cannot take these.
  Leave the default blank, and `copy()` the character on the first scan.
- An order compare (`<`, `<=`, `>` or `>=`) of a TXT, or of text with a tag or an expression, now raises `ValueError` when the program is built (0.19.0 built it).
  Copy each character into an Int tag with `convert=to_ascii`, and compare the Int tags.
- An expression with a TXT or text in it, such as `rung(TXT1 + 0 > 5)` or `copy(DS1 & TXT1, DS2)`, now raises `TypeError` when the program is built. 0.19.0 raised at the scan for some of these, and it stored a number made from the text for others.
  Copy the text into a number tag first, with `copy(..., convert=to_value)`, or write the number without quotes.
- `==` or `!=` of an expression with a TXT or text, such as `rung(DS1 + 0 == "x")`, now raises `ValueError` when the program is built (0.19.0 built it, and the text never equalled the expression).
  Copy the text into a number tag first, with `copy(..., convert=to_value)`, or write the number without quotes.

### Fixes

- `program.check()` now reports a stuck coil when a `return_early()` inside a `forloop()` can skip its `out()` (it reported nothing).
- `shift()`, `search()`, `blockcopy()`, `fill()` and the pack and unpack instructions now set `system.fault.address_error` and write nothing when a pointer puts a range's start past its end (they raised `ValueError` at the scan). `shift()` does the same for a pointer range outside its block.
- `shift()` over a pointer range in a gap of a sparse block, such as X, now shifts nothing (it raised `ValueError`).
- A `**` of two tags outside a `math()`, such as `rung(DS[1] ** DD[1] > 5)`, no longer hangs the scan on a large exponent. A power of two integers past the double range is Inf there, as in a `math()`.
- The CLICK export now writes a hex Math such as `- 5h MOD DH1` or `- 5h + DH1 + 1h` with its leading minus sign, as CLICK shows it (it wrote `( 0h - 5h ) MOD DH1`). A CLICK computes the same value from both.
- `ladder_to_pyrung()` again imports a project whose TXT initial value is one of the 27 Windows-1252 characters (0.19.0 raised).
- `to_nickname_file()` now writes a blank TXT initial value as an empty cell, as CLICK does (0.19.0 wrote a NUL byte).
- The ladder export writes a text constant of one control character other than tab, such as a line feed, as its ASCII code `$0A` (0.19.0 wrote the raw character).

## v0.19.0 (2026-11-28)

Upgrade if you use TXT tags or `math()`, or if you import CLICK projects. A TXT tag now holds only text. When you build the program, pyrung refuses each write that would store a number or a bit in a TXT tag. `ladder_to_pyrung()` now groups a Math formula in CLICK's order. `math()` now matches a CLICK on hex division, powers, fault flags and the sign of a zero that it stores in a Real. Read Behaviour changes and Fixes first.

### What's new

- `LiteralExpr` is importable from `pyrung`. Wrap a constant in it, and `math()` runs the operation on it at scan time.
- `parse_click_formula()` from `pyrung.click` reads a CLICK Math formula into a `Formula` tree, grouped the way a CLICK computes it.
- The `AGENTS.pyrung.md` file in a generated project now explains CLICK's order of operations in a Math formula and when to write `LiteralExpr`.

### Behaviour changes

- `ladder_to_pyrung()` now raises `ValueError` for a `return()` in the main program and an `end()` in a subroutine (it imported both). The code for a main `return()` then failed to build.
  Use `end()` in the main program and `return()` in a subroutine.
- `copy()` now raises `ValueError` when you build a program with a converter that cannot store into its target, such as `to_value` into a TXT (it built).
  Leave `convert` out, or copy into a tag type that the converter writes.
- `copy()` now raises `ValueError` at build when CLICK's Copy dialog offers no such option for its converter and source, such as `to_value` from an `Int`, `to_text()` from a TXT, or `to_binary` from 55 into a `Dint` (it built, and most of these wrote nothing).
  Leave `convert` out, or use a converter that matches the source and target.
- `fill()` of a number register or an expression into TXT tags now raises `ValueError` when you build it, as CLICK's editor does (it stored the number).
  Copy the value into one TXT with `copy()`, or fill a constant.
- `fill()` of a Real constant, such as 1.5, into TXT tags now raises `ValueError` when you build it (it stored the number). CLICK accepts it.
  Copy the constant into one TXT with `copy()`.
- A Bool tag copied or filled into TXT tags now raises `ValueError` when you build it, as CLICK's editor does (it stored the Bool). So does `copy(True, ...)` into a TXT. `fill(True, ...)` and `fill(False, ...)` still build, and they now store "1" and "0" (they stored the Bool).
  Copy the text "1" in a rung that has the Bool as its condition, and "0" in a rung that has its inverse.
- pyrung now raises when you build a program with one of these forms (it stored a number or a bit in the TXT tag). A CLICK program cannot hold any of them.
  - `blockcopy()` into TXT from a range that is not TXT, or with `convert=`
  - `copy()` of an expression into a TXT
  - `math()`, `out()` or `latch()` into a TXT
  - `receive()` into TXT from a CLICK address that is not TXT, or from a coil or discrete input

  Store the number in a number tag, then `copy()` that tag into the TXT. The copy writes the number's text.
- `send()` of TXT tags to a raw coil now raises when you build it, as CLICK's editor does (it sent True for each character).
  Send to a holding register.
- `receive()` of an odd number of TXT tags from a raw holding or input register now raises `ValueError` when you build it, as CLICK's dialog does (it stored each register's number in one TXT). So does `send()` of an odd number of TXT tags to a raw holding register.
  Receive or send an even number of TXT tags. Each register holds two characters.
- A TXT holds one character with a code of 0..255. pyrung now raises when you build one of these forms.
  - `fill()` of a value with more than one character, such as 12 or "AB", as CLICK's editor does (`fill(12, ...)` stored 12 in each TXT, and `fill("AB", ...)` raised at the scan)
  - a text constant with a character past code 255, such as "€" (`copy()` stored it or set the out-of-range flag, and `fill()` raised at the scan)

  Fill one character, or `copy()` the value to write one character into each TXT.
- A `Char` tag or a TXT block slot now raises when its default is not "" or one character with a code of 0..255 (it kept the value). `slot()` raises when you call it.
  Give a text default, such as `"5"`.
- `run_function()` and `run_enabled_function()` now raise `TypeError` at the scan when the function returns a value that is not text for a TXT (it stored the value). They raise `ValueError` for text that a TXT cannot hold.
  Return one character, or "" for a blank.

### Fixes

- `math()` on `Word` tags only (CLICK's hex mode) now rounds each quotient down, as a CLICK does. `math(DH[1] / DH[2] * DH[2], DH[3])` with DH1 = 7 and DH2 = 2 now stores 6 (it stored 7). `math((0 - DH[1]) / 3, DH[2])` with DH1 = 1 now stores FFFFh and sets `system.fault.out_of_range` (it stored 0).
- `receive()` from a raw holding or input register into TXT tags now reads two characters from each register, low byte first (it stored each register's number in one TXT). `send()` of TXT tags to a raw holding register now writes two characters to each register, low byte first (it raised `ValueError`).
- `math()` now sets `system.fault.math_operation_error` (SC46) on a MOD by zero, as a CLICK does (it set no flag). The MOD still gives 0, and the rest of the formula runs.
- `math()` on `Word` tags only now treats the result of an AND, OR or XOR as 16 unsigned bits, as a CLICK does. `math(-DH[1] | 0, DH[2])` with DH1 = 2 stores FFFEh and sets no flag (it set SC43).
- `check()` no longer reports a comparison as always false when a `math()` stores the compared value with one of these:
  - an AND, OR or XOR
  - a power of a negative number
  - a `//` whose divisor can be 0
  - an operation whose result passes 2 ** 53

  `check()` also no longer raises `OverflowError` on a `math()` with a very large left shift or power, such as `1 << N` with N = 2000.
- `fill()` of an integer constant into TXT tags now stores its digit, as a CLICK does (it stored the number). `check()` and `how()` no longer fail on it.
- `copy(..., convert=to_binary)` from a `Real` into a `Dint`, or back, now moves the 32 bits unchanged, as a CLICK does (it wrote nothing and set the out-of-range flag). From a constant, it stores what a plain `copy()` stores.
- `ladder_to_pyrung()` now groups a Math formula as a CLICK does. `6h OR 3h AND 8h` stores 0 (it stored 6).
  - The import warns on a Math formula whose value can depend on an order that no one has checked on a CLICK, such as `- DF1 * DF2` or `- DH1 * DH2` in hex mode. Add brackets in CLICK to set the order.
- `ladder_to_pyrung()` now imports a minus sign before a constant in a hex Math as a CLICK runs it. `- 5h MOD DH1` with DH1 = 3h stores FFFEh (it stored 2h). `- 2h` sets SC43 (it set no flag).
- `math()` into a `Real` now stores -0.0 as a CLICK does, in `PLC` and `CompiledPLC`. `-DS[1]` with DS1 = 0 stores -0.0 (it stored 0.0). The generated CircuitPython code still stores 0.0.
- `math()` no longer hangs on a power past the double range, such as `5 ** DD[1]` with DD1 = 2147483647, in any runner or in the generated CircuitPython code. It stores Inf into a `Real` and 0 into an `Int` or a `Dint`, as a CLICK does. It also stores 0 into a `Word`. Each store sets `system.fault.out_of_range`.
- `CompiledPLC` and the generated CircuitPython code now store what `PLC` stores for a bit operation on a large `Real` in `math()`. `math((DF[1] ^ 5) & 1, DS[1])` with DF1 = 1e38 stores 0 (`CompiledPLC` and the generated code stored 1).
- `ladder_to_pyrung()` now imports `5 / 0` in a Math formula as code that loads. `math()` then stores 0 and sets the division-error flag (the imported file raised `ZeroDivisionError` when it loaded).
- A `forloop()` whose count is `immediate()` of a `Real` that holds Inf or NaN now runs no iteration and sets `system.fault.out_of_range` on `CompiledPLC` and in the generated CircuitPython code, as on `PLC` (both raised an error).
- A validation finding on a `math()` whose formula is a single tag or constant now shows it, as in `math(DS1, DS5)` (it showed `math(LiveTag, DS5)`).
- `how()` now finds a plan that sets an `IntEnum` command register when the ladder only clears it with `copy(Cmd.NONE, Request)` (it found none).
- `fork()`, `how()` and `replay_to()` now run on the clock that you set with `set_rtc()` after the last scan (they ran on the clock from before the call). If you call `stop()` or clear `battery_present` before the first scan, a `fork()` now has the same setting (it was in RUN with the battery present).

## v0.18.1 (2026-11-25)

Upgrade if you import CLICK projects or use the debugger. `ladder_to_pyrung()` no longer fails on a rung that laddercodec cannot decode. A client that reads the refusal text of the console's `link` command must read the new text. Read Behaviour changes first.

### What's new

- `ladder_to_pyrung()` now imports a rung that laddercodec could not decode (it raised `ValueError`). The rung becomes `undecoded()`, which ends the scan there and says why.
  - When laddercodec stops reading a save, one `undecoded()` stands for that rung and every rung after it. If that rung held a `for()`, its `next()` imports too.
  - The debugger console names each marker when you launch or reload, and `mapping.validate()` reports it as `undecoded-rung`.
  - The export to CLICK and the CircuitPython code refuse an `undecoded()`.
- A generated project's `AGENTS.pyrung.md` now tells an agent to start tests from a PLC data file in `tests/data/`, so setpoints are not left at 0.

### Behaviour changes

- Linking an address that no rung uses now says so. The refusal reads `cannot link Y001: no rung uses Y001, so the program has no tag for it` (it read `cannot link Y001: unknown tag: Y001`).
  If a client matches the old text, match the new text too.

### Fixes

- A project opened through a junction, a symlink or a subst drive now finds its TagMap, and a reload runs the new program (it kept running the old one).
- The debugger now reports STOP after you stop a running program (its last state event said `run`). After a step sent while the program runs, the last state event is the step's.

## v0.18.0 (2026-11-20)

pyrung now checks each CLICK instruction the way CLICK's editor does. It uses the laddercodec package for this, which is installed for you.

- Export your program again before you paste it into CLICK. 0.17.0 wrote some forms that a CLICK runs differently, and Fixes lists them.
- Some forms are now refused when you build the program or export it. Behaviour changes says what to write for each.
- `copy()` of a number into a TXT now stores its digits, as a CLICK does.
- 30 `CLK_` codes are gone. If you pass them to `allow=`, the table in Behaviour changes gives the new codes.
- `run_for()`, `run_until()`, `history.at()`, `fork_from()` and the code.py now agree with `step()` for the forms that Fixes lists.
- The nickname CSV is now cp1252, as CLICK reads it. A character that cp1252 lacks stops the export, and the error names the address.

### What's new

- Most CLICK findings now print your line with a caret under the refused value, such as `with rung(X001, TXT1 > TXT2):`. A finding's text names a mapped address by its tag, such as `Count (DS1)`. Each refused value gets a finding of its own.
- The CLICK export now accepts `fill()` into two or more YD registers, as a CLICK does (it was refused).

### Behaviour changes

#### Results that change

- `copy()` of a number constant into a TXT now stores the number's digits, as a CLICK does. `copy(-5, txt[1])` writes "-" into TXT1 and "5" into TXT2 (it stored the number -5 in TXT1).
  If a test expects the number in the TXT, expect the digits.

#### Refused when you build the program

- These forms are now refused when you build the program. The message says what to write. In 0.17.0 each one built and then raised on the first scan, or only set an error flag.
  - A list in place of a `.select()` range, such as `blockcopy([ds[1], ds[2]], ds.select(10, 11))`. Pass a range from `.select()`.
  - A constant as the destination, such as `copy(5, 7)`. Pass a tag.
  - `None` as a source, such as `copy(None, ds[1])`. Pass a tag, a pointer or a constant.
  - A `blockcopy()` between ranges of different lengths, such as `blockcopy(ds.select(1, 3), ds.select(10, 13))`. Write ranges of the same length. `y.select(1, 20)` holds 16 tags, because Y017..Y020 do not exist.
  - A `copy()` into a range or of a range, such as `copy(5, ds.select(1, 3))`. Use `fill()` or `blockcopy()`.
  - A `fill()` into one register, such as `fill(0, ds[1])`. Use `copy()`.
  - A `copy()` or `fill()` of text that holds no number into a number register, such as `copy("AB", ds[1])`. Copy a number without quotes, or copy the text into a TXT.
  - A `pack_bits()` or `unpack_to_bits()` of more bits than the register holds, such as `pack_bits(c.select(1, 33), dd[1])`. An Int or a Word holds 16 bits, and a Dint or a Real holds 32.
  - A `pack_words()` or `unpack_to_words()` range of more or fewer than 2 words, such as `pack_words(ds.select(1, 3), dd[1])`. Pass 2 words.
  - A `shift()` over tags that are not Bool, such as `shift(ds.select(1, 3))`. Shift a range of Bool tags.
  - Any other operand of the wrong kind in `copy()`, `blockcopy()`, `fill()`, `math()`, `forloop()`, `run_function()`, `run_enabled_function()`, `shift()` or a pack or unpack call. Write the form that the message names.
- `fill()` of a TXT into number registers is now refused when you build the program (it raised on a blank TXT and could not be exported).
  Copy the TXT into a number register with `convert=to_value`, then fill from that register.
- A constant `forloop()` count with a decimal point, such as `forloop(5.0)`, is now refused when you build the program (`forloop(3.5)` ran 3 times). CLICK's editor refuses it too.
  Write `forloop(5)`, or pass a tag.
- `generate_circuitpy()` now raises `NotImplementedError` for a value that a code.py cannot hold, such as `Timer[1]`, a whole block, a `.select()` range, `float("inf")` or `b"7"` (the code.py raised `NameError` or `TypeError` on the board).
  Pass a tag, a pointer, a finite number or text in its place.

#### CLICK findings and codes

- A CLICK finding now prints the way `pyrung check` prints a finding: its code and severity, the problem, its location after `-->` and the fix after `= hint:`. Most of the export's errors and warnings print each finding this way (they printed `CODE: message` on one line, and a warning added the suggestion). `str()` of a `ClickFinding` returns the same text (it returned `ClickFinding(code=..., ...)`).
  If a test or a warnings filter matches the text of a finding, an export error or a warning, update the pattern. A filter that started `CLK_STEP_LIMIT` must now start `\[CLK_STEP_LIMIT\]`.
- CLICK validation now reports laddercodec's code for most of what CLICK refuses, such as `bank-not-allowed`. The table below gives the code that replaces each old one. `pyrung.click.validation` no longer exports 30 `CLK_` constants, and an import of one raises `ImportError`.
  Pass the new code to `allow=`. `pyrung_to_ladder()` now raises `ValueError` when `allow=` names a code that no check reports. The message names the codes that replace a removed one. `allow=` still accepts `CLK_PTR_CONTEXT_ONLY_COPY`, `CLK_PTR_POINTER_MUST_BE_DS` and `CLK_TIMER_PAIR_MISMATCH`, but they no longer let the findings in the table through.
- Warn mode now reports `CLK_COPY_WIDE_CONSTANT`, `CLK_MATH_RANGE_NOT_CONTIGUOUS` and `CLK_MATH_RANGE_MIXED_BANKS` as warnings (they were hints). The export refuses these faults even when you allow the code.
  If a test counts the hints of a warn-mode report, count its warnings as well.

| Instruction | Old code | New code |
|---|---|---|
| `copy()`, `blockcopy()`, `fill()`, pack and unpack | `CLK_COPY_BANK_INCOMPATIBLE` | `copy-bank-incompatible` or `bank-not-allowed` |
| | `CLK_COPY_CONSTANT_INTO_BIT` | `constant-into-bit` or `bank-not-allowed` |
| | `CLK_COPY_CONVERTER_INCOMPATIBLE` | `copy-converter-bank`, `copy-txt-needs-convert` or `option-not-offered` |
| | `CLK_PACK_TEXT_BANK_INCOMPATIBLE` | `pack-kind-mismatch` or `copy-bank-incompatible` |
| | `CLK_BANK_NOT_WRITABLE` | `not-writable` or `bank-not-allowed` |
| | `CLK_BANK_UNRESOLVED`, for a pointer into SD as the destination | `pointer-bank-not-allowed` |
| | `CLK_PTR_POINTER_MUST_BE_DS` | `pointer-not-ds` |
| | `CLK_PTR_CONTEXT_ONLY_COPY` | `pointer-outside-copy` |
| | `CLK_TEXT_PAST_BANK`, for a text constant that runs past TXT1000 | `text-past-bank` |
| `forloop()` | `CLK_FORLOOP_COUNT_BANK` | `for-count-bank` |
| | `CLK_PTR_CONTEXT_ONLY_COPY`, for a pointer count | `pointer-outside-copy` |
| `search()` | `CLK_SEARCH_RANGE_BANK`, `CLK_SEARCH_RESULT_NOT_DS` or `CLK_BANK_NOT_WRITABLE`, for a range, a result or a `found` flag in a bank that CLICK refuses | `bank-not-allowed` |
| | `CLK_PTR_CONTEXT_ONLY_COPY`, for a pointer value | `pointer-outside-copy` |
| `send()` and `receive()` | `CLK_BANK_WRONG_ROLE`, for a status bit, an exception response or a destination in a bank that CLICK refuses | `bank-not-allowed` |
| | `CLK_BANK_WRONG_ROLE`, for a device id tag outside DS | `invalid-modbus-target` |
| `shift()` | `CLK_BANK_NOT_WRITABLE`, for a range outside C | `bank-not-allowed` |
| `event_drum()`, `time_drum()` and `time_event_drum()` | `CLK_BANK_WRONG_ROLE` or `CLK_BANK_NOT_WRITABLE`, for an output, completion flag, current step, accumulator, jump step or register preset in a bank that CLICK refuses | `bank-not-allowed` |
| | `CLK_BANK_WRONG_ROLE`, for an event that compares a register, such as `DS5 > 3` | `not-an-address` |
| | `CLK_DRUM_JUMP_STEP_TAG_REQUIRED`, for a constant jump step such as `.jump(Found, step=2)` | `not-an-address` |
| | `CLK_TIMER_PRESET_TOO_LOW`, for a constant preset below 0 in `time_drum()` and `time_event_drum()` | `constant-out-of-range` |
| `on_delay()`, `off_delay()`, `count_up()` and `count_down()` | `CLK_BANK_WRONG_ROLE`, for a Done bit, an Acc or a preset in a bank that CLICK refuses | `bank-not-allowed` |
| | `CLK_TIMER_PAIR_MISMATCH`, for a Done bit and an Acc with different numbers, such as T5 with TD7 | `timer-pair-mismatch` |
| | `CLK_TIMER_PRESET_OVERFLOW`, for an `on_delay()` or `off_delay()` preset above 32767 | `constant-out-of-range` |
| `out()`, `latch()` and `reset()` | `CLK_BANK_WRONG_ROLE` | `bank-not-allowed` |
| | `CLK_BANK_NOT_WRITABLE` | `not-writable` |
| | `CLK_IMMEDIATE_COIL_TARGET_MUST_BE_Y` | `immediate-coil-not-y` |
| | `CLK_IMMEDIATE_RANGE_MUST_BE_CONTIGUOUS`, for an `immediate()` coil range | `CLK_COPY_RANGE_NOT_CONSECUTIVE` |
| `toggle()`, `debounce()`, `flasher()` and `timed()` | `CLK_BANK_WRONG_ROLE`, for a target, a timer or a Done bit in a wrong bank | `bank-not-allowed` |
| | `CLK_BANK_NOT_WRITABLE`, for a target that CLICK cannot write | `not-writable` |
| | `CLK_IMMEDIATE_COIL_TARGET_MUST_BE_Y`, for an `immediate()` target outside Y | `immediate-coil-not-y` |
| | `CLK_OUT_UNIT_UNSUPPORTED`, for a unit that the coil does not take | `coil-time-unit` |
| | `CLK_TIMER_PRESET_TOO_LOW` or `CLK_TIMER_PRESET_OVERFLOW`, for a constant preset that CLICK's Out dialog refuses | `constant-out-of-range` |
| Contacts and comparisons | `CLK_IMMEDIATE_CONTACT_MUST_BE_X` | `immediate-contact-not-x` |
| | `CLK_TEXT_ORDER_COMPARE` | `text-order-compare` |
| | `CLK_COMPARE_HEX_MIX` | `compare-mixed-types` |
| | `CLK_PTR_CONTEXT_ONLY_COPY`, for a pointer in a comparison | `pointer-outside-copy` |
| `math()` and `randint()` | `CLK_MATH_BIT_OPERAND` or `CLK_MATH_BIT_RANGE_AGGREGATE`, for a bit outside `.sum()` | `math-operand-bank` |
| | `CLK_MATH_MODE_MIXED`, for a `Word` tag in a formula with other tags | `math-operand-bank` |
| | `CLK_MATH_MODE_MIXED`, for a DH or YD destination of a formula without `Word` tags | `bank-not-allowed` |
| | `CLK_MATH_DEST_BANK` | `bank-not-allowed` |
| | `CLK_BANK_NOT_WRITABLE`, for a destination in a read-only SD | `not-writable` |
| | `CLK_MATH_FUNC_MODE_MISMATCH` | `math-function-mode` |
| | `CLK_MATH_NESTING_DEPTH` | `math-nesting-depth` |
| | `CLK_MATH_MEDIAN_RANGE_TOO_LARGE` | `median-range-too-large` |
| | `CLK_MATH_SUM_BANK_NOT_AVAILABLE` | `sum-bank-unavailable` |
| | `CLK_MATH_ARG_NOT_PLAIN` | `math-arg-expression` |
| | `CLK_MATH_WIDE_CONSTANT` | `math-constant-out-of-range`, or `math-constant-kind` for a fraction in a hex Math |
| | `CLK_RAND_BOUND_TYPE` | `random-bound-type` |
| | `CLK_RAND_EQUAL_BOUNDS` | `random-equal-bounds` |

Validation still reports `CLK_TIMER_PAIR_MISMATCH` for `debounce()`, `flasher()` and `timed()`. It still reports `CLK_BANK_UNRESOLVED` for a tag that has no CLICK address. It still reports pyrung's own pointer codes in these cases:

- `CLK_PTR_CONTEXT_ONLY_COPY` for a pointer outside `copy()` whose index tag has no CLICK address.
- `CLK_PTR_DS_UNVERIFIED` for a pointer in `copy()` whose index tag has no CLICK address.
- `CLK_PTR_POINTER_MUST_BE_DS` for a pointer whose index tag is not a DS, in a `copy()` that has a tag with no CLICK address.

#### Forms that CLICK's editor rejects

CLICK validation and the export now refuse these forms. 0.17.0 exported them, and CLICK's editor rejects them. After each form is what to write.

- **Ranges.** CLICK validation and the export refuse a range that is not consecutive ascending addresses in one bank. The rule covers `blockcopy()`, `fill()`, the pack and unpack calls, `shift()`, `search()`, `send()`, `receive()` and coil ranges. `y.select(1, 21)` is refused, because Y017..Y020 do not exist. A range with `.reverse()` is refused too. 0.17.0 exported either one as a list, such as `[Y015,Y016,Y021]`, which CLICK cannot load. The export refuses such a range even with `allow=["CLK_COPY_RANGE_NOT_CONSECUTIVE"]`.
  Map the tags to consecutive addresses, or write one call for each run of consecutive addresses. Drop `.reverse()`.
- **`copy()`, `blockcopy()`, `fill()`, pack and unpack:**
  - A `blockcopy()` of one register, such as `blockcopy(ds.select(1, 1), ds.select(5, 5))`. Use `copy()`.
  - A `pack_bits()` or `unpack_to_bits()` of one bit, such as `pack_bits(c.select(1, 1), ds[1])`. Use a range of two or more bits.
  - A `pack_text()` of one TXT, such as `pack_text(txt.select(1, 1), ds[1])`. Use `copy(txt[1], ds[1], convert=to_value)`.
  - A `blockcopy()` of TXT into DF, such as `blockcopy(txt.select(1, 3), df.select(1, 3))`. Copy each TXT into its DF with `copy()`.
  - A `fill()` into TXT of more than one character, such as `fill("AB", txt.select(2, 3))` or `fill(123, txt.select(1, 3))`. CLICK refuses the value, or saves a number in place of the text. Fill one character.
  - A `fill()` into TXT of a character outside printable ASCII, such as `fill('é', txt.select(1, 2))`. Fill a character from space to `~`.
  - A `copy()` of text into TXT with `convert=to_text()` or `convert=to_binary`, such as `copy("AB", txt[1], convert=to_text())`. Drop the converter.
  - A `copy()` of `True` or `False` into TXT, such as `copy(True, txt[1])`. Copy the text or the number that you want the TXT to hold.
  - A pointer into a bank that CLICK's pointer does not reach, such as `copy(x[ds[1]], c[5])`, `copy(c[1], y[ds[1]])` or `copy(t[ds[1]], c[5])`. Validation reports `pointer-bank-not-allowed`. Point into a bank that CLICK's pointer reaches, such as C or DS.
  - `pack_bits()` of X, Y, T, CT or SC into DS, DD or DF, and `unpack_to_bits()` of DS, DD or DF into Y. Pack into a DH, or unpack from one.
  - A `pack_words()` of DH into a DF, such as `pack_words(dh.select(1, 2), df[1])`. Pack into a DD.
  - A constant outside its register's range, such as `copy(99999999999, dd[1])`. Use a constant that fits.
  - A text constant copied into a number register, such as `copy("12", ds[1])`. pyrung stores 12, but CLICK's editor refuses the form. Write the number without quotes: `copy(12, ds[1])`.
- **`search()`:**
  - A `found` flag in Y, such as `found=y[2]`. Map it to a C bit.
  - A value that does not suit the range, such as `ds.select(1, 10) == dh[30]`. The [`search()` docs](https://pyrung.com/pyrung/instructions/drum-shift-search/) list the values that each range takes.
  - `>`, `>=`, `<` or `<=` on a TXT range. Use `==` or `!=`.
  - A range of one address, such as `ds.select(5, 5)`. Search two or more addresses.
  - A constant outside its range, such as `2147483648` or text of more than 128 characters. Use a constant that fits.
- **`send()` and `receive()`:**
  - A `send()` source or `receive()` destination in a bank that does not pair with the remote start, such as `source=x[5]` with `remote_start="DS1"`. Use a remote start in the matching bank, such as `"C1"`.
  - A remote start in SD, such as `send(remote_start="SD1", ...)`. Send to another bank.
  - A `send()` of TXT that starts at an even address, such as `source=txt[2]`. Start at an odd TXT address, such as `txt[1]`.
  - A `send()` or `receive()` of an odd number of TXT characters, three or more, such as `txt.select(1, 3)`. Pass an even number, such as `txt.select(1, 4)`. A `receive()` of one TXT is refused too, but a `send()` of one TXT still exports.
  - More registers than one request holds, such as `source=ds.select(1, 128)`. Split the transfer.
  - `word_swap=True` for a form that has no word swap, such as one DS register. Drop `word_swap`.
  - The same bit as two status flags, such as `sending=c[1], success=c[1]`. Give each flag a bit of its own.
  - A `receive()` into SD, such as `dest=sd[1]`. Receive into a DS.
  - An IP address that is not four numbers from 0 to 255, such as `"999.1.1.1"`. Write a valid address.
- **`shift()`:**
  - A range in Y, such as `y.select(1, 8)`. Shift over C bits.
  - A range of one address, such as `c.select(2, 2)`. Use two or more bits.
- **Drums:**
  - A constant preset above 32767, such as `presets=[40000]`. Use a preset from 0 to 32767.
  - A register preset in a bank other than DS, such as `presets=[dd[7]]`. Copy it into a DS first.
  - An event that is not a single bit, such as `~C5`, `rise(C5)` or `Or(C5, C6)`. Copy the condition into a C bit, and use that bit as the event.
  - An output that is also the completion flag, such as `outputs=[y[1], c[9]], completion_flag=c[9]`. Use a different bit for the flag.
- **Timers and counters:**
  - A negative constant preset on `on_delay()` or `off_delay()`, such as `preset=-1`. Use a preset of 0 or more.
  - A constant preset on `count_up()` or `count_down()` that does not fit 32 bits, such as `preset=2**40`. Use a preset from -2147483648 to 2147483647.
- **Coils:**
  - A coil range of one address, such as `out(c.select(1, 1))`. Write `out(c[1])`.
- **Contacts and comparisons:**
  - A comparison of a bit, such as `c[1] == True`, `c[1] == 1` or `c[1] == c[2]`. Use a contact, such as `c[1]` or `~c[1]`.
  - An edge contact on a register, such as `rise(ds[1])`. Use a bit.
  - A text constant of more than 128 characters in a comparison. Use a shorter text.
  - A text compare with `>`, `>=`, `<` or `<=` in an instruction's condition, such as `.reset(txt[1] > txt[2])`. Use `==` or `!=`.
  - A comparison of text with a number, such as `txt[1] == 5`, `ds[1] == 'A'` or `txt[1] == ds[1]`. Validation reports `compare-mixed-types`. Compare text with text. To compare a character's code, copy the character into an Int with `convert=to_ascii` and compare that.
- **`math()`:**
  - A TXT tag in the formula, such as `math(txt[5], ds[1])` or `math(txt.select(1, 8).max(), ds[1])`. Copy the text into a number register first.
  - One tag as both bounds of `randint()`, such as `randint(ds[1], ds[1])`. Use two different bounds.
  - A formula longer than CLICK's Math stores (`math-formula-too-long`). Split it into `math()` steps that store each part in a tag.
  - A text constant in the formula, such as `math('A' + ds[1], ds[2])`. Write the number, such as 65 for `'A'`.
  - A hex constant with a digit before an E, such as `0x1E` (`1Eh`). CLICK reads `1Eh` as 1 followed by `Eh`. Validation reports `math-invalid-token`. Copy the value into a DH and use that DH in the formula.
  - A `.sum()`, `.max()`, `.min()`, `.median()` or `.mean()` whose tags are not consecutive addresses in one bank, or that uses `.reverse()`. The export refuses it even with `allow=`. Map the tags to consecutive addresses in one bank. Drop `.reverse()`.

#### Other CLICK changes

- CLICK validation now reports `CLK_BANK_UNRESOLVED` for a contact, a comparison or a `math()` tag that has no CLICK address. 0.17.0's validation passed them. Its export refused the contact and the comparison. It wrote the `math()` tag by its name, such as `Bk2 + 1`, and CLICK cannot load that.
  Map the tag to a CLICK address.
- The CLICK export now writes the conversion that pyrung runs for each `copy()` and `blockcopy()` between TXT and a number. `copy(txt[1], ds[1])` exports as `copy(TXT1,DS1,convert=to_value)` (it exported a plain Copy, and CLICK's editor never saves a plain Copy between TXT and a number).
  Export the program again before you paste it into CLICK.
- The CLICK export now refuses `fill()` of a number into one TXT, such as `fill(5, txt.select(1, 1))`. "Wrong answers in 0.17.0" under Fixes says why.
  Write `copy(5, txt[1])`.
- The CLICK export now refuses a `fill()` text that holds a quote among other characters, such as `fill('a"b', txt.select(1, 4))` (it wrote `"a""b"`).
  Write the text without the quote.
- The CLICK export now refuses a `send()` or `receive()` whose target is only a name, such as `target="plc"`. CLICK needs the address of the other device (0.17.0 exported `target="plc"`, which CLICK cannot load).
  Pass a `ModbusTcpTarget` or a `ModbusRtuTarget` as the target.
- `to_nickname_file()` now writes the nickname CSV in cp1252, the encoding that CLICK reads (it wrote UTF-8). CLICK now imports a nickname such as `Température` as typed. `ladder_to_pyrung_project(output_dir=...)` writes its `nicknames.csv` in cp1252 too. A nickname, comment or initial value with a character that cp1252 lacks, such as `温度` or an emoji, now makes `to_nickname_file()` and `ladder_to_pyrung_project(nickname_csv=...)` raise `ValueError`. The message names the address, such as `DS1`.
  Rename the tag, or change its comment or initial value, to characters that CLICK can show.

### Fixes

#### Wrong answers in 0.17.0

- `run_for()`, `run_until()`, `history.at()`, `fork_from()` and the generated code.py now give the result that `step()` gives for these forms:
  - `copy()` with `convert=to_text()` or `convert=to_binary` into a register that is not a TXT sets the out-of-range flag and writes nothing. They wrote one digit into each register from the target on, with no flag.
  - A pack, an unpack or a `blockcopy()` with a pointer outside its bank sets the address-error flag only when `step()` sets it. `run_for()` could set the flag when `step()` did not, and the code.py could raise `ValueError`.
- A constant that you `copy()` or `fill()` into a DH or YD now stores its value on a CLICK. `copy(14, dh[1])` exports as `copy(14,DH1)`. 0.17.0 exported `copy(Eh,DH1)`, which a CLICK reads as a Real and stores as 0. Any constant whose hex form holds an E was affected, such as 30 (`1Eh`).
  Export the program again.
- The CLICK export no longer writes a `.sum()`, `.max()`, `.min()`, `.median()` or `.mean()` over tags that skip addresses as one CLICK range. For tags at X001 and X003, 0.17.0 wrote `SUM ( X001 : X003 )`, and CLICK also read X002. The export now refuses such a range (see `math()` under Behaviour changes).
- The CLICK export now refuses `fill()` of a number into one TXT, such as `fill(5, txt.select(1, 1))`. 0.17.0 exported `copy(5,TXT1)`, and a CLICK stores the digit "5" for that, not the number 5.
  Write `copy(5, txt[1])`.
- The CLICK export now writes a quote in the text of a `copy()`, a `search()` or a comparison as you typed it. 0.17.0 exported `copy('a"b', txt[1])` as `copy("a""b",TXT1)`, and a CLICK stores `a""b` for that. `txt[1] == 'a"b'` now exports as `TXT1=="a"b"`. A text of one quote, such as `copy('"', txt[1])`, exports as the ASCII code `$22` (it exported `""""`).
  Export the program again.
- `copy()` of a number constant into a TXT now stores the digits, as a CLICK does. See "Results that change" under Behaviour changes.

#### Calls that raised and now work

- `history.at()` and `fork_from()` now return an older scan of a program with one of these forms (they raised `TypeError` or `NameError`):
  - Text or a TXT in `math()` into a DF, such as `math(txt[1] + txt[2], df[1])`.
  - A value that is not a tag, a pointer, a finite number or text, such as `copy(Timer[1], txt[1])` or `copy(float("inf"), ds[1])`.
- A plain `blockcopy()` of TXT into numbers now reads each TXT as a digit, as a CLICK does (it raised `ValueError` on a letter or a blank TXT).
- `blockcopy(ds.select(1, 3), ds[10])` now writes DS10..DS12 (it raised `TypeError`). It is refused when you build it if the copy runs past the end of the block.
- `copy("AB", txt.select(5, 6))` now writes from TXT5, as the export does (it raised `AttributeError`).
- `out()`, `latch()` and `reset()` over an SC range that CLICK's coils take, such as `sc.select(50, 60)`, now export (the export refused them).
- `generate_circuitpy()` now writes an `IntEnum` member as its number. `copy(Mode.RUN, ds[1])` writes 1 (it raised `RuntimeError`).
- `TagMap.from_nickname_file()`, `ladder_to_pyrung(nickname_csv=...)` and `ladder_to_pyrung_project(nickname_csv=...)` now read a cp1252 nickname CSV, such as one that CLICK exports with `é` or `°` in it, or one that `to_nickname_file()` writes. With pyclickplc 0.10.0 or older, all three raised `ValueError` ("is not UTF-8 text"). With pyclickplc 0.11.0, `ladder_to_pyrung_project()` raised `UnicodeDecodeError`.
- `ladder_to_pyrung()` now reads the text of a `copy()`, a `search()` and a comparison as typed. `copy("a""b",TXT1)` imports as `'a""b'` (it imported `'a"b'`), and `copy("a"b",TXT1)` imports as `'a"b'` (it raised `ValueError`).

## v0.17.0 (2026-11-18)

You can now record a debug session and replay it as a pytest test. Ladder export accepts more of the forms that CLICK's editor accepts, and `send()` and `receive()` reach CLICK v4's ports. Read Behaviour changes before you upgrade. A program that uses `Rung` needs an edit. Other imports from `pyrung.core` still work. Move them to `pyrung`, because `pyrung.core` is internal and can change in any release. The property checks and lock files are gone.

### What's new

#### Record a session and replay it as a test

- The console's `record save [file]` writes the recording to a file, `<action>.rec` next to the program by default.
- A recording names its program, scan time and harness setting. `replay` uses the recorded scan time and harness.
- With `pyrung.pytest_plugin`, each `.rec` file that pytest collects is a test. It replays the recording and fails at the first failed line.
- The console's `assert Tag == value` checks one tag. A replay stops at the first failed check.
- The console's `run until <condition> within <N | duration>` runs scans until the condition holds. It fails if the limit comes first.

#### Send and receive

- `send()` and `receive()` reach CLICK v4's ports and Slave ID forms:
  - `ModbusTcpTarget(com_port="wlan")` talks over the WLAN port.
  - `ModbusRtuTarget(com_port="cpu3")` talks over CPU port 3.
  - `device_id` takes a DS tag, which the instruction reads as each request starts.

#### Ladder export accepts more of what CLICK's editor accepts

- A rung with contacts and no instruction, written as a NOP.
- `out()`, `latch()` and `reset()` on the SC bits CLICK's coils take, such as SC162 and SC303. A range such as `sc.select(50, 60)` passes as typed.
- `math()` into an SD that CLICK lets a program write, such as SD29, SD61 and SD147.
- A hex `math()` into YD.
- A `copy()` into YD of an integer or a number register, or of TXT with `to_value` or `to_ascii`.
- `blockcopy()` from DS, DD, DH, DF or SD into an SD that CLICK lets a program write, such as SD31..SD32.
- `blockcopy()` from TXT into TXT.
- `SUM` over XD or YD in a hex `math()`, such as `xd.select(1, 4).sum()`.
- A negative constant down to -32768 in a hex `math()`, written as its 16 bits (-1 is FFFFh).
- `randint()` with DH bounds in a hex `math()`.
- A `copy()` of a constant with a fraction into DH or YD, such as `copy(1.5, DH1)`.

#### Ladder import

- CLICK import reads a NOP beside a coil. A NOP behind a contact of its own comes back as `nop()` in a `branch()`.

#### Public imports

- `pyrung.validation` exports `ValidationReport`, which `Program.check()` returns. It also exports the rule list and the functions that read and write `[tool.pyrung.check]`.
- `ValidationReport.grouped()` returns the findings by rule code. It lists the stuck bits from one block `reset()` as one entry.
- `pyrung.live` exports `send_command()`, `list_sessions()` and `command_grammar()`, so Python code can drive a running debug session.
- `pyrung` exports the math functions (`sqrt`, `log`, `lsh`, `randint` and the rest), `PI`, `SystemState`, `DataView`, `AvoidCheckError`, `UnrecordedScansError` and the names of the physical kinds.
- `pyrung.click` exports the comment-format names (`TagMeta`, `parse_tag_meta`, `upgrade_comment` and the rest), `ClickValidationReport` and `ClickFinding`.

### Behaviour changes

- `pyrung` and `pyrung.core` no longer export `Rung`. After `from pyrung import *`, a `with Rung(...):` raises `NameError: name 'Rung' is not defined`. `from pyrung import Rung` and `from pyrung.core import Rung` raise `ImportError`.
  Write `with rung(...):` instead. `rung` accepts the same conditions.
- `pyrung.core` and `pyrung.dap` are internal. Docs, examples and generated code import from `pyrung` (they imported the math functions, `system` and `SystemState` from `pyrung.core`, and `send_command` from `pyrung.dap.live`).
  Import from `pyrung`, `pyrung.click`, `pyrung.circuitpy`, `pyrung.validation` or `pyrung.live`. The internal paths can change in any release.
- These validation entry points are gone: `Program.validate()`, `Program.register_dialect()`, `Program.registered_dialects()`, `validate()` in `pyrung.core.validation`, `validate_click_program` in `pyrung.click` and `validate_circuitpy_program` in `pyrung.circuitpy`.
  Call `logic.check()` for the ladder checks, `mapping.validate(logic)` for CLICK and `hw.validate(logic)` for CircuitPython.
- pyrung no longer checks properties over every reachable state. `always()`, `never()`, `reachable_states()`, `diff_states()`, `Proven`, `Counterexample`, lock files, `pyrung lock` and the console's `prove` command are gone.
  Test each property in pytest with `force()` and `run_for()`, and use `how()` to find a path to a state. Delete `pyrung lock --check` from CI and your `pyrung.lock` files.
- Tags, blocks, `.slot()`, `Field()`, `@udt`, `@named_array` and `TagMeta` no longer take `lock=`. A nickname file that still holds `[lock]` loads. pyrung drops the flag when it writes the file.
  Delete `lock=True` from your tag declarations, or regenerate a `tags.py` that pyrung generated.
- The console no longer has the `log`, `note`, `candidates`, `accept`, `deny`, `suppress` and `spec` commands. The tests that `spec` wrote call `expr_requires()` and `reset_dominance()`. Both are gone too.
  Read past scans in the VS Code History panel or with `cause` and `effect`. Write tests in pytest, and check a property that `spec` checked with `force()` and `run_for()`.
- `record stop` prints every command recorded (it printed a shortened transcript).
  Cut the lines you don't want from the transcript before you replay it.
- The console's `replay` reads a relative path from the program's folder (it read it from the debugger's working folder).
  Give an absolute path to replay a file from somewhere else.
- `program.dataview().upstream()` of a tag written in a subroutine includes the conditions of the rungs that call the subroutine, and stops there. `downstream()` of a tag in a call rung's condition includes the tags that the subroutine, or a subroutine it calls, writes. Both used to stop at the call.
  Update any test that expects the old slice.
- `load_check_config()` raises `ValueError` if `[tool.pyrung.check]` names a rule that pyrung does not know. The message names the file and the rule (it loaded the name, and `pyrung check` raised later).
  Fix or remove the rule name.
- Error messages, warnings and CLICK findings say what went wrong and what to do. So do the messages from `how()`, the debug console and `pyrung live`. They name the call you wrote, such as `count_up()` (they named pyrung's classes, such as `CountUpInstruction`). They spell the rung call `rung(...)` (some spelled it `Rung(...)`).
  Update any test that matches the old text.
- Rung numbers count from 1. A ladder export issue's `path` and a CLICK finding's `location` start at `main.rung[1]` (they started at `main.rung[0]`). `how()` numbers its route and producer text the way `cause()` does, and writes a subroutine rung as `MySub:3`, its place in the subroutine.
  Add 1 to a rung index that you compare with a path.
- pyrung requires pyclickplc 0.9.1 (it required 0.5.1), and pymodbus 3.12 or later, below 4. pyclickplc 0.9.0 answers an FC05 or FC06 write by echoing the request, and it writes T and CT bits.
  If your own code calls pyclickplc, read pyclickplc's 0.9.0 and 0.9.1 changelogs.
- The soft PLC's Modbus server stores a coil write to X, T or CT, or to a coil between X or Y slots, as a CLICK does (it answered exception 2). A rung that reads the T or CT bit sees the write.
  If a client of yours relied on that refusal, check the address before it writes.
- The generated P1AM server stores a coil write to X, or to a coil between X or Y slots (it answered exception 2). It stores a write to a T or CT bit that a rung uses or the TagMap maps.
  If a client of yours relied on that refusal, check the address before it writes.
- A NaN that a client writes to a `Real` keeps its own bits, as a CLICK keeps them. Modbus reads, `send()` and `unpack_to_words()` give those bits (they gave 0xFFFF:0xFFFF for any NaN). A NaN that a `math()` computes still reads 0xFFFF:0xFFFF. The P1AM still sends every NaN as 0xFFFF:0xFFFF, because its floats can't hold a NaN's bits.
  Test for NaN with `math.isnan()` on the decoded float, not by comparing the words with 0xFFFF:0xFFFF.
- `ModbusRtuTarget` refuses a `device_id` above 247, the last Modbus RTU device address (it took up to 255).
  Use 0..247.
- `receive()` from an RTU device refuses `device_id=0`, the broadcast address no device answers (it took 0).
  Use 1..247.
- A `copy()` of an `Int`, `Dint` or `Word` into a `Char` with no `convert` writes its digits, as `to_text()` does and as a CLICK does (it stored the number). Ladder export writes it as a `to_text()` copy.
  Pass `convert=to_binary` to store the number as one character.
- A `copy()`, `fill()` or `blockcopy()` of a NaN `Real` into a `Dint` stores -2147483648, as a CLICK does (it stored 0).
  Update any test that expects 0.
- A `pack_text()` of text such as "1E39" or "-1E39" into a `Real` stores +Inf or -Inf with no fault flag, as a CLICK does (it left the `Real` as it was and turned on `system.fault.out_of_range`).
  To catch such text, check the `Real` for +Inf or -Inf after the pack.
- CLICK export refuses `to_text(exponential=True)` from an integer source (it exported it). Importing a ladder CSV refuses it too.
  Drop `exponential=True`. An integer source takes `suppress_zero` only.
- CLICK validation refuses a `randint()` bound in TD, CTD or SD, as CLICK's editor does (it accepted an `Int` or `Dint` tag mapped there).
  Copy the bound into a DS or DD tag first.
- CLICK export refuses a hex `math()` constant past 16 bits even with `allow=` (it wrote the low 16 bits, so 70000 became 1170h).
  Write the 16-bit value you mean instead.
- CLICK export refuses a constant outside -32768..65535 in a `copy()` or `fill()` into DH, XD or YD (it wrote the low 16 bits, so 70000 became 1170h).
  Write the 16-bit value you mean instead.
- CLICK export refuses a `copy()` into TXT whose constant runs past TXT1000 as written, such as `copy("AB", txt[1000])` (it warned and wrote the copy).
  `allow=` does not lift it. Start the copy low enough to fit the constant.
- Four system points have the names CLICK writes: SC19 is `_PLC Error`, SD19 is `_RTC_Year(4 digits)`, SD20 is `_RTC_Year(2 digits)` and SD23 is `_RTC_Day_of_The_Week` (they were `_PLC_Error`, `_RTC_Year (4 digits)`, `_RTC_Year (2 digits)` and `_RTC_Day_of_the_Week`).
  Look a point up by its new name, or by its tag such as `system.fault.plc_error`. A nickname file row with the old name loads and is ignored.
- `mapping.validate(logic)` reports `CLK_NOP_NO_COIL` for a rung whose contacts feed only a NOP (it passed the rung). CLICK's Syntax Check reports error C0003 for such a rung.
  Give the rung an output, or remove its contacts.
- `TagMap.from_nickname_file()` raises `ValueError` naming the file and line for a row whose Address or Data Type CLICK wouldn't write, or that has more cells than the header (it skipped the row or used the bank's type).
  Fix the row, or leave its Data Type blank.
- `TagMap.from_nickname_file()` keeps a space at the start of a TXT initial value. A TXT holds one character, so `  a ` loads as `" "` (it loaded `"a"`). A CLICK trims a bare value and keeps a quoted one.
  Remove the leading spaces from a bare value.

### Fixes

#### Debugger and console

- The console's `replay` runs the whole transcript (it stopped after the first `step`, `run` or `reload`). A replay that stops on a failed line reports an error (it reported success). `pyrung live` exits 1, and a `;` chain stops there.
- When a scan raises partway through the console's `step` or `run`, the debugger stops at the last scan that ran (the editor kept showing the scan before the command).
- The debugger shows a TXT character outside printable ASCII as CLICK's Data View does, such as `$C8` (it showed the character).
- A Watch expression such as `State == HELD` reads the choice label as its value (it compared the label text and was always false).
- The VS Code debugger shows live tag values inside a `with rung(...)` block (it showed them only inside `with Rung(...)`).
- The console's `link` command refuses a feedback tag that a `math()` or any other instruction writes (it accepted the link).

#### CLICK files and Modbus

- `TagMap.load_snapshot()` and the debugger read a CLICK data file as CLICK writes it:
  - A text register that holds a space loads as `" "`. 0.16.0 loaded `"$20"`.
  - A float register that CLICK shows as `Err-Format` loads as NaN. 0.16.0 raised `ValueError`.
  - A text register that holds a comma loads as `","`. 0.16.0 read the comma as an empty address and moved the rest of the row one address on.
  - If a row with a comma also has an empty address, pyrung cannot tell what some text registers hold. It skips them, loads the rest of the file and names the skipped addresses. `load_snapshot()` warns with `SkippedAddressesWarning`. The warning's `addresses` attribute lists them. A DAP client gets them in `skippedAddresses` in the launch response.
- A nickname file's Retentive column accepts `True` and `1` as well as `Yes`.
- `TagMap.to_nickname_file()` writes a text default of one space so that CLICK keeps it (CLICK imported it as empty).
- CLICK export of a `to_text()` copy writes only the option its source has, as a CLICK does (it wrote both).
- The soft PLC's Modbus server and the generated P1AM server read 0 from the register after XD8 and the one after YD8, as a CLICK does (they answered exception 2).
- A conformance run starts each case only after the case's reset has run (it could start the case before its reset, and the case read stale values).

#### Long runs and generated code

- `run_for()` and `run_until()` raise when an instruction such as `math()` stores into a read-only system point, as stepping does (they stored the value and went on).
- In `run_for()` and `run_until()`, a `pack_text()` of a character above FFh, such as U+0661, turns on `system.fault.out_of_range` and writes nothing, as stepping does (it read the character as a digit).
- Generated CircuitPython code runs a `pack_text()` into a `Word` (it stopped with an error).

#### program.check()

- `program.check()` sees writes by every instruction, writes through a pointer and writes in a `forloop()` body. In 0.16.0 its choices, stuck-bit, link and comparison checks missed some of them. Its `readonly=True` and `final=True` checks saw only `out()`, `latch()`, `reset()`, `toggle()`, `copy()` and the coil of `debounce()`, `flasher()` and `timed()`.
- `program.check()` no longer calls a comparison always false in these cases:
  - The `math()` that writes the tag wraps past the end of its type.
  - A copy clamps the value it stores.
  - A `Real` input has whole-number `min`/`max`.
- `program.check()` no longer reports a missing writer or a preset that stays 0 on a field feedback (a tag with `link=`), or on a system tag that the PLC sets, such as `rtc.hour`. On a field feedback it no longer reports an always-false comparison or a latch that is never reset.
- `program.check()` no longer runs out of memory on a `math()` whose result can span millions of values, such as `math(Flag * 100_000_000, DD1)`.
- `program.check()`, `how()` and `program.dataview()` see every TXT that a `to_text()` copy can write (they saw only the first). `program.check()` no longer reports a dead write for such a copy when a later copy overwrites its first TXT.
- `how()` and `program.check()` no longer assume that a copy or fill through a pointer writes every element the pointer can reach. They no longer treat an element of a block of more than 1000 elements as never written when a write through a pointer with no declared bounds can store into it.

#### how(), why() and cause()

- `how()` gives a correct plan for more programs:
  - It no longer assumes that a `Real` holds a number, or that an up counter with a down input stays between 0 and its preset. It no longer assumes that a timer's or counter's Acc starts at 0 when a copy or a `math()` writes it.
  - It reads a drum step's preset and an off-delay's preset as values that carry over from the last scan when a rung below the instruction sets them.
  - It reads a continuous `search()`'s result as a value that carries over from the last scan, because the search resumes after it.
  - It no longer misses the states where two compared tags are equal, such as the Accs of two timers. It no longer misses the values of a tag that a rung compares with a pointer element, with arithmetic or with an input that has no bounds.
  - It no longer raises `TypeError` on a rung such as `Fed.Acc == Cut.Acc + 2` or `Lvl == Tb[P]`. A target such as `how(Lvl == Sp + 2)` raises a `ValueError` that asks for a literal. `how(avoid=Lvl == Tb[P])` no longer treats every state as avoided.
- `why()` follows a timer's Acc or a continuous `search()`'s result back to a later rung that writes it (it stopped at the tag).
- `why()`, `cause()` and `effect()` follow a write through a pointer with no declared bounds into a block of more than 1000 elements. `why()` reads the scan history, or steps the next scan on a copy of the PLC, to see where the write stores. It marks the rung `?` when neither can say.
- `cause()` no longer names a write through a pointer as the writer of a tag in another block. It no longer calls an element never written when a write through a pointer can store into it.

## v0.16.0 (2026-11-14)

pyrung is the engine under ClickNick's CLICK Simulator. A suite of test cases checks it against a real CLICK, case by case, and the CLICK's answer is the expected one. The [CLICK Conformance](https://pyrung.com/pyrung/guides/conformance/) page gives the case counts by area and the two known differences. It also says what the suite doesn't reach and how to run it.

The results come from one CPU (a C2-03CPU with CLICK V4.00), and yours may differ. Test on the real machine, with proper safeguards, before anything interacts with people. pyrung is not affiliated with or endorsed by AutomationDirect.

### What's new

#### Simulate a CLICK

- The debugger can act as a CLICK PLC. A `modbus` launch argument serves the session over Modbus TCP, with X inputs read-only as on a CLICK.
- The debugger has RUN and STOP modes and a paced Continue (`startMode`, `speed`, and the `mode` and `speed` console verbs).
- Force, unforce and patch take CLICK addresses such as `X001` or `DS10`.
- The `link`, `unlink`, `restore` and `links` console verbs add, replace or cut feedback links for one debug session without editing the program. These links survive `reload`.
- `PLC.start()` enters RUN without running a scan, and `PLC.mode` reads `"run"` or `"stop"`.
- `PLC(keep_forces_on_run=True)` keeps forces across STOP->RUN.
- For DAP client authors, `reload` keeps the RUN/STOP mode and lists each moved or dropped force and link in a `carried` field. The new `pyrungReload` request takes a plan that moves each force and link to a new tag name.

#### Check pyrung against a CLICK

- `pyrung.conformance` runs one set of test cases in each of these places:
  - in-process on a `PLC`
  - over Modbus against pyrung's soft PLC
  - on a real CLICK
  - against generated P1AM-200 code
- `build_program()` writes the suite as a CLICK program with one subroutine per group.

#### CLICK v4 instructions

Each of these runs in `PLC`, `CompiledPLC` and generated CircuitPython. Each exports to CLICK and imports back.

- `toggle()`, `debounce()`, `flasher()` and `timed()` are CLICK v4's Out coil types.
- `time_event_drum()` is CLICK's Time & Event drum. A step ends when its time is up and its event is on.
- `forloop()` bodies take rungs with contacts, `break_loop()`, `continue_loop()` and nested loops up to three deep.
- `randint(lo, hi)` is CLICK's `RAND`. A replayed scan draws the same value it drew the first time.
- `rng.max()`, `rng.min()`, `rng.median()` and `rng.mean()` work inside `math()` and export as `MAX`, `MIN`, `MDN` and `AVG`.
- A `time_drum` preset may be a register.

#### CLICK export and checks

- `pyrung.click.estimate_steps()` estimates a program's CLICK steps to within about 1%. Validation warns with `CLK_STEP_LIMIT` as a program nears CLICK's 8000.
- `CLK_PTR_PAST_BANK` warns when a pointer can reach past the end of its bank.
- `pyrung_to_ladder(validate=True)` and `ladder_to_pyrung(validate=True)` compare the generated code with the CLICK rows, row by row.
- These opt-in checks run only when you name them with `extend_select` or `--extend-select`:
  - `CMP_EQ_ON_COMPUTED_REAL` (new) flags `==` and `!=` on a `Real` that `math()` computes.
  - `CMP_PRESET_STAYS_ZERO` now also flags a drum step whose preset is a tag with no default that no rung writes.
  - `PHYS_LINK_UNKNOWN` (new) flags a `link=` that names an enable the program never uses.

#### Harness feedback

- `Physical(name, timed="200ms")` and `Physical(name, toggle=True)` are new feedback kinds. Each runs as the CLICK coil of the same name.
- `link="~Tag"` drives feedback while a Bool enable is off.
- In a CLICK nickname comment, `link=` also takes an address (`link=Y001`) or a value (`link=State:SORTING`).
- `Harness` gains `set_overrides()`, `declared()`, `overrides`, `pending()` and `pending_ms()`.
- `pyrung.click.tag_map` finds comments in an old form and rewrites them (`OldCommentFormError`, `comment_needs_upgrade()`, `upgrade_comment()`). ClickNick's "Upgrade Project" uses these.
- `pyrung.core` exports the table of `Physical` kinds and the keys each takes (`PHYSICAL_KINDS`, `PHYSICAL_KEYS`).

#### Long runs and history

- `run_for()` and `run_until()` run every scan (they skipped scans). After the first 1,000 scans they run compiled, so an hour of a plain timer takes about half a second.
- History answers questions about a compiled run's scans as if they had been stepped. `cause()`, `effect()`, `rung_firings()`, coverage and the VS Code History panel all see them.
- A question that would step again through more than 250,000 scans raises `UnrecordedScansError`.
- Without `history=`, a stepped run stops recording rung firings at about 140 MB and steps a later scan again when asked about it. With `history=`, the runner keeps every write in the window.

#### how() and why()

- `how()` plans for a program with `send()` or `receive()` without talking to the device (it sent real requests). It sets a received value or a status bit the way it sets an input.
- `how()` adds temporary logic only where the plan needs it, and prints that logic as rows of pyrung source.
- When `how()` would stop, it tries releasing a force, a STOP->RUN, or one more wait or input change. A plan that needs one says so in a step of its own.
- `how()` plans with the session's forces and pending patches in place (it planned without them).
- `how(max_scans=)` counts most scans of a long wait as a hundredth each, so a long timer fits a small budget.
- `how()` stops after 300 s by default (`wall_clock_s=`) or when its search holds about 1 GB.
- `why()` marks a forced tag and says when the force takes effect.
- `check_lock()` raises `LockIntractable`, a `RuntimeError`, when the verifier can't finish.
- `reachable_states()` returns a `ReachableStates`, whose `truncated` says whether `depth_budget` cut the search short. `pyrung lock` warns when it did.

#### Other

- The debugger's Memory pane names the contact or instruction each value belongs to.
- `Timer.clone()` and `Counter.clone()` take `comments=`. CLICK import keeps each timer's and counter's retentive setting and comment.
- `plc.debug.abandon_scan()` puts back the patches a partly stepped scan had taken.
- `ClickDataProvider` takes a runner getter, bank `blocks` and an `on_stop` hook.

### Behaviour changes

Most of these bring pyrung in line with what a CLICK does. Each says what changed, then what to do.

- `calc()` is now `math()`, CLICK's name for the instruction. Finding codes that said `CALC` now say `MATH`, such as `CLK_MATH_*` and `CLK_EXPR_ONLY_IN_MATH`.
  Rename your calls. `calc()` still works with a `FutureWarning`. `from pyrung import *` now hides Python's `math`, so import that as `import math as pymath`.
- `run_for()` and `run_until()` take `jit=` in place of `fold=`.
  Rename the argument. `fold=` raises `TypeError`.
- `how()` no longer skips scans while it waits, so a plan has no "Jump ahead" line. On a `CoastReceipt`, `stretches` and `stretched_scans` replace `macro_folds` and `skipped_scans`. `PlanStep.accelerators` is gone.
  Update code that reads those fields.
- Counters count rising edges, as a CLICK does (they counted every scan the input was on). A down counter is done at `Acc <= preset` (it was `Acc <= -preset`).
  A `rise()` on a counter's rung is no longer needed. To count scans, use `math(N + 1, N)`. To count down 5, give the down counter a preset of -5.
- Each instruction reads only the contacts on its own path from the rail, as a CLICK does. A branch or a box pin now sees a tag written earlier in the same rung (it saw the value from rung entry). A box with pins (a counter, a retentive timer's `.reset()`, a shift register or a drum) must be alone on its rung, because CLICK won't compile it otherwise. `simplified()` follows the new order, so the last `out()` of a tag in a rung decides it. Write an OR as `Or(A, B)`.
  Run `pyrung check`, which flags the changed rungs as `RUNG_ORDER_DEPENDENT`. Building a rung with anything else beside a box raises `RuntimeError`, so move the rest to rungs of their own.
- `math()` follows CLICK's Math, as the [Math page](https://pyrung.com/pyrung/instructions/math/) describes. A math error zeroes only the operation that failed, so `X / 0 + 5` stores 5 with `fault.division_error` (it stored 0).
  - `%` takes the sign of the dividend, so `-7 % 2` is -1 (it was 1).
  - `%` by 0 and `0 ** 0` give 0 with no flag (they set `fault.division_error`, and `0 ** 0` was 1).
  - In hex mode, each whole-number constant keeps its low 16 bits, so 70000 is 4464.
  - A whole-number constant outside the `Dint` range keeps its low 32 bits.
  - Each intermediate result is a 64-bit float, so a whole number past 2**53 loses its last digits.

  Check formulas that relied on the old results.
- A timer, counter or Out-coil preset must be an int or an `Int`, `Dint` or `Word` tag. A block pointer must be an `Int` or `Dint` tag. Anything else raises `TypeError` when the program is built.
  Copy a `Real` preset into an `Int`, and a `Real` or `Word` pointer into an `Int` or `Dint`. Use `//` for division in an index.
- A coil that writes a timer's or counter's Done bit raises `OwnedBitCoilError` when the program closes.
  Clear the bit with the instruction's `.reset()` pin.
- `Physical` takes one flat keyword per value, and every argument after the name is keyword-only. `Pulse`, `Ramp` and `Approach` are gone.
  Write `flasher_on=` and `flasher_off=` for a `Pulse`, `ramp_on=` and `ramp_off=` for a `Ramp`, and `approach_to=` and `approach_rate=` for an `Approach`. Run "Upgrade Project" in ClickNick, or `pyrung.click.tag_map.upgrade_comment()`, to rewrite old comments.
- CLICK ladder export refuses what CLICK's editor refuses, so some programs that exported before now raise `LadderExportError`. Most refusals name a `CLK_` code.
  Fix the rung, or pass that code to `pyrung_to_ladder(allow=...)`.
- The verifier treats timers as black boxes, so a `Proven` holds for any scan time and preset. It answers `Intractable` when a property depends on which timer finishes first (`kind="timing"`), or when it can't try every value of an input.
  Regenerate lock files with `pyrung lock`. Give such an input `choices=` or a `min=`/`max=` of at most 1000 values, and test timing with `run_for()`.
- These now do what a CLICK does, so a test that counted on the old result may fail:
  - fault flags, which report the most recent instruction (they stayed on to the end of the scan)
  - a pointer or index outside its block, which no longer stops the scan with `IndexError`
  - a math error in an expression outside `math()`, which gives 0 with no flag
  - `rise()` and `fall()`, which compare with the bit from the last scan that evaluated each contact
  - the built-in `Timer`, whose `Acc` resets on STOP->RUN (keep it with `Timer.clone(..., retentive={"Acc": True})`)
  - the built-in `Counter`, whose `Done` survives STOP->RUN
  - drums
  - `forloop()`, whose body is skipped when its rung is false. A `with Rung(...)` inside it is a rung of the body, so move it out of the loop if it should run once a scan
  - Copy, Block copy and Fill into another type
  - text copies, text compares and `search()`
  - `reboot()` with the battery in, which keeps only the retentive tags
  - a `Real`, which holds CLICK's float32 range. A literal or default outside it, or Inf or NaN, raises `ValueError`. So does a patch or force of a finite value outside it
  - `scan_clock_toggle` (SC3), which is on from the first scan
  - harness feedback, which runs as the CLICK coil it behaves like, so an edge can move by a scan or more
  - CLICK import, which brings each wire of a CLICK rung back as a rung of its own

  Rerun your tests.
- Removed or renamed:
  - `pyrung.twin` is now `pyrung.conformance`
  - `SystemState` is no longer a pyrsistent `PRecord` or `PMap`. Its fields, `set()`, `update()`, `Mapping` reads, equality and pickles work as before. Replace calls to the other pyrsistent map methods
  - `SystemState.memory` holds `_edge:` keys in place of `_prev:` keys. A saved state still loads
  - `generate_circuitpy()` and `write_circuitpy()` lose `mapped_tag_scope`
  - `refresh_workspace_lifecycle_guidance()` is gone. Generated CLICK projects keep pyrung's guidance in `AGENTS.pyrung.md` and `README.pyrung.md`
  - CLICK import names a timer or counter address with no nickname by its address (it made up `T1_Done`)

  Change the imports and names, and drop the removed argument and function.

### Fixes

#### CLICK export and import

- CLICK export writes hex constants as `Ah` and `FFh` (it wrote them in decimal, which CLICK reads as hex, so `DH1 + 10` added 16 on the PLC).
- An exported CSV matches a copy-back from CLICK v4 for `Real` constants, math formulas and ranges.
- Ladder export draws each rung the way CLICK's syntax check redraws it, so the check leaves a pasted rung as it is.
- A rung with no contact exports one CLICK rung for each output (CLICK refused the shared rung).
- Ladder export writes a one-register `fill()` as a Copy, and ends a subroutine whose last rung is a conditional `return_early()` with the `return()` CLICK requires (CLICK refused both).
- Ladder export writes a blank text constant as `$00`, CLICK's code for NUL.
- Ladder export refuses these, which CLICK rejects or would run differently:
  - a pointer into a block mapped at a different bank address (`CLK_PTR_BLOCK_OFFSET`)
  - an empty rung with conditions
  - a rung whose drawing would move a contact's read past an output that writes the contact's tag
- CLICK import reads programs it refused, or turned into code that failed to run:
  - Copy's `to_text` options as CLICK writes them
  - `raw(...)` instructions such as Email
  - For/Next blocks and the contacts inside them
  - OR branches between an instruction's pin rows, and a drum's jump pin
  - hex, Real and text constants such as `FFC0h`
  - Send and Receive addresses in MODBUS hex, and a Send or Receive with a status bit left off
- CLICK import refuses a pin row out of CLICK's order, and a NOP row beside another row.

#### Instructions

- Timers and time drums count time exactly in every unit (a `60s` timer at `dt=0.1` ended a scan late).
- `off_delay()` with a preset of 0, or with its accumulator written to 0, times as a CLICK does.
- `math()` with `sqrt` of a negative, `log` of 0 or less, or `asin` outside -1..1 gives 0 and sets `fault.math_operation_error` (it raised out of the scan).
- A `Real` holding NaN reads 0xFFFF:0xFFFF over Modbus, as on a CLICK. A NaN that stays NaN no longer counts as a change on every scan.
- A TXT blanked by `fill("")` or `reset()` holds NUL, as an unwritten TXT does.
- `rise()` and `fall()` on the clock bits count one edge per toggle in realtime mode.
- A `select()` with tag bounds outside its block sets `fault.address_error` and writes nothing. A `select()` across a gap in a sparse block skips the gap everywhere.
- Comparing two `Char` tags builds a condition (it raised `TypeError`).
- Comparing a block element indexed by an expression with a tag is true when the values are equal (`PLC` found them unequal).
- A tag holds a value of its own type. `patch()` and `force()` store what `copy()` would, so `patch({"Run": 1})` on a `Bool` holds `True`.
- A block slot reached only through `select()` or a pointer keeps its default, its retentive value and its settings, as any other slot does.
- A PLC answers the same whichever block slots another PLC or analysis read first.
- A harness delay longer than 32.767 s now elapses (the feedback never flipped).
- A Real range `.sum()` adds left to right everywhere, so its result no longer differs in the last bit between stepping, compiled runs and generated code.

#### Soft PLC and generated CircuitPython

- pyrung needs pyclickplc 0.5.1, so the soft PLC answers raw Modbus requests as a CLICK does. A read past the end of a bank answers exception 02 (it returned 0).
- Generated CircuitPython drives the fault flags, scan counter, clocks and real-time clock as `PLC` does. A rung that writes SC50 stops the code.
- The generated Modbus server answers as a CLICK does. It refuses a write to a read-only system register (it accepted the write).
- Generated CircuitPython timers use `time.monotonic_ns()`, so they no longer drift after hours of uptime.
- A program with `math()` that is split into `code.py` and `pyrung_rt.py` now imports.
- A text literal copied into a TXT fills consecutive registers in generated CircuitPython (it stopped the scan).
- A `send()` or `receive()` longer than the Modbus limits goes as several requests (it set the error flag).

#### Verifier

- `always()`, `never()`, `reachable_states()` and `pyrung lock` no longer report `Proven` for states their search skipped. When the search can't cover an input, the answer is `Intractable` and names the input.
- `never()` and `how()` try only values a tag can hold, so a literal the tag can't hold no longer raises.
- `never()` no longer proves that a `Char` order comparison can't be met, and `how()` no longer gives up on one. `C > "A"` is met at `"B"`.
- `pyrung lock --check` on a program the verifier can't finish names the `Intractable` and exits 1 (it ended in a traceback).

#### how()

- `how()` reaches more goals, such as `how(Count > 3)` on a counting `math()` and `how(Count != 0)`.
- Some goals that made `how()` raise a Python error now give a `Stopped` plan with a reason.
- `how(And(A, B))` is the same as `how(A, B)`, and `how(~Running)` is the same as `how(Running == False)`.
- `how(avoid=...)` raises `AvoidCheckError` when the avoid check raises (it treated the check as clear and could plan through the avoided state).
- `how()` ends where the program stops itself (it planned straight through the stop). On a PLC in STOP it says `Stopped` unless the goal already holds.
- `how()` reads the settings of a block slot that rungs reach only through a pointer, so it never sets a `readonly=True` slot.
- `how()` drives a timer or counter inside a `forloop()`.

#### History and replay

- `history.at()`, `replay_to()`, `cause()` and `effect()` no longer send Modbus requests (a replayed `send()` could write to the device again).
- A `fork()` of a PLC with a live `send()` or `receive()` sends its own requests (it could collect its parent's answer).
- A `fork()` keeps the run mode and battery of the scan it forks (it always started in RUN with the battery in).
- `replay_to()` returns the state that `history.at()` and `fork()` give for the same scan.
- `history.at()` and a seek replay a scan under the harness and clock it ran under, and across a STOP->RUN restart.
- `cold_rungs()`, `hot_rungs()`, `rung_firings()` and `cause()` on a fork see the scans the fork took from its parent.
- `cause()` explains a writer that feeds on its own output once (it showed thousands of lines or raised `RecursionError`).

#### Programs

- Compiled runs and generated CircuitPython run a `run_function()` as stepping does. `generate_circuitpy()` refuses a function it can't copy exactly.
- A `run_function()` that could keep state between calls runs interpreted, and the verifier answers `Intractable` for it.
- A `run_function()` that scans, stops or reboots its own PLC raises `RuntimeError`.
- Rungs after a nested `with Program()` join the outer program.
- Two threads can build programs at the same time.
- `call()` of a decorated subroutine inside another subroutine keeps the caller's later rungs in the caller.
- `immediate(...)` operands work in compiled runs and generated CircuitPython (they failed with `SyntaxError`).
- Analysis sees inside `forloop()` bodies, including a `return_early()` in a loop.
- `math()` into a pointer destination raises a `TypeError` that says what to do (it raised `AttributeError`).
- A kernel that fails to compile warns and runs interpreted (it raised out of `run_for()`).
- Generated CLICK workspace guidance follows ClickNick's Simulator and its backups.
- Generated CLICK projects import what a `SUM` range or a math function needs in the file that uses it (they failed with `NameError`).

#### Debugger

- After `reload`, breakpoints match each rung to its lines in the edited file.
- Hot reload moves one-shot, shift and drum memory to the matching instruction, so inserting a rung no longer gives one rung's memory to another.
- A `reload`, `step` or `run` sent while Continue runs pauses it first (it failed).
- A `reload` removes a force on a tag the new program no longer has (the force stayed active).
- The debugger sends a `Real` holding Inf or NaN as `inf`, `-inf` or `nan` (DAP clients refused `Infinity`).
- The debugger no longer lists the tags pyrung adds itself.

### Performance

- `run_for()`, `run_until()` and `how()` run compiled on a program with `nop()`, `raw()`, or a `send()` or `receive()` to a named target (every scan ran interpreted).
- `how()` starts faster. A second `how()` on an unchanged program skips several seconds of setup.
- `effect()`, and `history.at()` reading one scan after another, run much faster on older scans.

## v0.15.2 (2026-10-11)

### Fixes

- Launching the debugger with `snapshotPath` now seeds PLC state for generated `src/plc` projects, including plain nicknamed addresses, instead of failing with "no TagMap found in project"; a CSV that is not a PLC data dump is rejected with a clear error.
- `TagMap.load_snapshot()` and `tags_from_plc_data()` accept `blocks` to seed Click bank slots that have no TagMap entry.

## v0.15.1 (2026-09-10)

### Fixes

- CLICK CSV imports reject unsupported executable expressions and preserve imported names and text as data in generated Python.

## v0.15.0 (2026-09-09)

### Breaking Changes

- Static checks now default to fourteen core rules, including always-true OR conditions, always-false comparisons, timer/counter equality hazards, and overwritten writes; use `select={"ALL"}` or `pyrung check --select ALL` to opt into the full registry.

### Features

- CLICK code generation accepts `analog_inputs` from hardware channel parameters and preserves external-input metadata for raw addresses, nicknames, blocks, and structures.
- `how()` can resolve stalled guidance with a bounded one-scan survey of single and paired input changes, confirming useful effects before steering from a fresh read.
- `[tool.pyrung.check]` supports `select`, `extend-select`, and `ignore` with rule prefixes and `ALL`, and reports expose `checked_rules` so integrations distinguish unselected checks from passed checks.
- Pointer checks account for ordered assignments and guards at each scalar indirect access, including branch and continued-rung condition snapshots, with optional `PTR_UNGUARDED_ACCESS` advice when valid bounds cannot be established.

### Fixes

- PILOT retains spent search work across discarded attempts and rollback, and scopes empirical action failures to their concrete source so abstractly similar states can still be tried.
- Comparison checks recognize Modbus receive payloads as external values even when the ladder also resets them, preserving uncertainty through sampled copies and calculations.
- Comparisons of writable numeric flags with `0` or `1` no longer produce constant-comparison findings from an unwritten zero default alone, and no-writer hints share a concise repair message.
- Multi-target `how()` steers toward all goals together, preserving relational bounds and allowing temporary detours instead of driving targets in a fixed order.
- Defensive range comparisons are no longer called redundant solely because of declared or inferred tag bounds, and no-writer advice appears once per operand per rung.

## v0.14.0 (2026-09-04)

### Breaking Changes

- `CMP_OPERAND_STAYS_ZERO` is now `CMP_OPERAND_NO_WRITER`, an advisory that reports the known modeling gap without claiming an HMI-, device-, test-, or retained value remains zero.

### Fixes

- `TAG_FINAL_MULTIPLE_WRITERS` is now an error, matching the explicit `final=True` single-writer contract.
- Ladder lint diagnostics now use declared `min`/`max`, valid pointer addresses, possible coil states, and feedback timing directly, and give clearer repairs for physical commands, recursive calls, waiting steps, readonly writes, tag choices, and redundant rung conditions.
- `CMP_ALWAYS_FALSE` is now a warning instead of an error. `CMP_ALWAYS_FALSE` / `CMP_ALWAYS_TRUE` findings now name the operand's closed values (`DelayedLaser is only 0..90`) and say where that domain comes from: declared `min`/`max` or `choices`, a read-only or never-written default, or the rungs that write it.
- `CMP_EQ_ON_MONOTONE` is now a warning instead of an error, calls out Timer/Counter behavior directly, and no longer suggests `>=` for `!=` comparisons.
- The DAP debugger guide now mirrors all registered console commands, documents current replay and autoharness behavior, and uses the renamed `autoreload` commands; `pyrung live -h` also includes invariant-review and spec commands.

## v0.13.0 (2026-09-02)

### Breaking Changes

- Generated CLICK project subroutine modules and functions now use private `_sub_<name>` identifiers to prevent collisions with tag nicknames; the `@subroutine` decorator and CLICK-visible name are unchanged.

### Fixes

- CLICK nickname imports now surface documented vendor system-name corrections as a structured repair error instead of failing later with a generic duplicate-name exception.
- `how()` documentation describes the result as a verified input-change sequence rather than a minimum-length path, and the Diagnosis guide states what `Reached`, `Stopped`, and the experimental label do and do not promise.

## v0.12.0 (2026-09-01)

### Breaking Changes

- **`pyrung check` now runs ladder lints.** Replace behavioral lock comparisons with `pyrung lock <module> --check`; use `pyrung check <module>` for static ladder findings, `pyrung live check` for the loaded program, and `Program.check()` in Python. `Program.validate()` without a dialect remains a compatibility alias, while dialect validation is unchanged.

### Features

- Simplified terminal forms expose inferred positive permissives for tag-first assertions, and `pyrung live simplified` displays them alongside each expression.
- Generated Click workspaces guide agents through the complete ClickNick proposal workflow, distinguish temporary from persistent storage, and let integrations refresh marked lifecycle guidance without replacing user-authored documentation.
- Timer and Counter clones accept independent `Done` and `Acc` nickname overrides, and Click reverse codegen preserves existing timer/counter nicknames while supplying address-based names for unnamed pairs.
- Choice-backed tags provide `tag.choice(label)` for explicit readable values, and Click reverse codegen reconstructs recognized comparison and `copy()` literals with that form.
- Click ladder bundles include `rung_sources.json`, which maps exported rungs back to their contributing Python source spans for downstream previews.
- The new Ladder Lints guide grounds static checks in ladder-logic practice and documents all 28 core rules, diagnostic output, rule selection, and command-line usage.
- Ladder checks now emit complete compiler-style diagnostics for constant comparisons, unsafe pointer domains, unreachable or recursive subroutines, definite zero divisors, redundant condition terms, overwritten writes, and literal comparisons better expressed as named read-only references or mapped Bool status tags.

### Fixes

- `pyrung live check` uses the loaded runner's configured scan period for timing-sensitive physical checks instead of assuming 10 ms.
- Generated Click projects preserve empty-project and edited-rung round trips, validate exports for address-identity conflicts, resolve digit-ending slot names to their actual hardware addresses, and use the preferred `PLC.state` property in smoke tests.
- Click validation recognizes named DS pointer slots without redundant `TagMap` entries and treats numeric `==`/`!= 0`/`1` conditions as Boolean conventions instead of reporting their operands as stuck at zero.
- `Program.check()` consistently ranks operand-order suggestions as advisories and labels the common uninitialized indirect-address problem as `Pointer Can Be 0`.
- PILOT plans and live progress describe exploratory input changes as set or try operations instead of incorrectly calling them pulses.

### Performance

- Core ladder checks share static-analysis facts, while Click validation reuses frozen tag-map slots and operand resolutions, checks each unique memory-bank pair once, and collects address identities without building a dependency graph.

## v0.11.0 (2026-08-24)

### Breaking Changes

- **PILOT's `via=` route selector was removed.** Use `avoid=` to exclude the reported deterministic route and select another current-world alternative; `RouteTaken.label` no longer includes a `via ` prefix, `RoutePivot.via_hint` is now `RoutePivot.avoid_hint`, and `RouteAlt.via_hint` was removed.
- **`avoid=` sequences are now a union of exclusions.** `avoid=(A, B)` excludes `A` and `B` independently; use `avoid=And(A, B)` to prohibit only the combined condition.
- **`@profile` and string physical-profile names were removed.** Replace `Physical(profile="generic_thermal")` with `Ramp(up=…, down=…)`, `Approach(toward=…, rate=…)`, or `Pulse(on_dwell=…, off_dwell=…)`.
- **Click singleton blocks were removed.** Create fresh, instance-scoped blocks with `x, y, c, t, ct, sc, ds, dd, dh, df, xd, yd, xd0u, yd0u, td, ctd, sd, txt = ClickBlocks()`.
- **Coverage APIs now return rung labels.** `query.cold_rungs()`/`hot_rungs()` and `CoverageReport.cold_rungs`/`hot_rungs` return strings such as `"3"` and `"MySub:3"`; existing integer whitelist entries are coerced.
- **Validation rule codes now use category prefixes.** Update `validate(select=…)`, `validate(ignore=…)`, and `finding.code` comparisons according to the table below; `select` and `ignore` also accept a category such as `"COIL"`.

  | old | new |
  |---|---|
  | `CORE_READONLY_WRITE` | `TAG_READONLY_WRITE` |
  | `CORE_CHOICES_VIOLATION` | `TAG_CHOICES_VIOLATION` |
  | `CORE_RANGE_VIOLATION` | `TAG_RANGE_VIOLATION` |
  | `CORE_FINAL_MULTIPLE_WRITERS` | `TAG_FINAL_MULTIPLE_WRITERS` |
  | `CORE_CONFLICTING_OUTPUT` | `COIL_CONFLICTING_OUTPUT` |
  | `CORE_STUCK_HIGH` | `COIL_STUCK_HIGH` |
  | `CORE_STUCK_LOW` | `COIL_STUCK_LOW` |
  | `CORE_POINTER_DEFAULT_BEFORE_BLOCK_START` | `PTR_DEFAULT_BEFORE_BLOCK_START` |
  | `CORE_MISSING_PROFILE` | `PHYS_MISSING_PROFILE` |
  | `CORE_ANTITOGGLE` | `PHYS_ANTITOGGLE` |

- **`run_until()` and `run_for()` now fold by default.** Pass `fold=False` for scan-by-scan execution.
- **`reset()` now writes the target type's OFF value.** Targets reset to `False`, numeric `0`, or empty text instead of their configured initialization default.
- **Conditions can no longer be used as Python booleans.** `Condition.__bool__` raises `TypeError`, exposing mistakes such as `assert value == SomeTag` that previously passed vacuously.

### Features

- **Experimental `how()` steering is more capable and observable.** The bounded, fork-backed controller adapts through feedback and multi-step machines, supports multi-target and `avoid=` requests, streams progress, and can be cancelled without changing the live session; a stopped search means only that it found no path within its current evidence and limits.
- **Recorded causal analysis is instruction-accurate.** `cause(deep=True)` follows the exact fired writer and its recursively established enablers across repeated writes and subroutine calls, while `cause(deep=False)` retains the shallow trigger-only view.
- **Validation findings have severities.** `ValidationReport` adds `errors()`, `warnings()`, `infos()`, `advisories()`, and `has_errors()`; use `assert not report.errors()` for the recommended CI gate.
- **New logic validators catch unsafe state-machine and comparison patterns.** `STEP_NO_ESCAPE`, `RUNG_CONTRADICTION`, `RUNG_TAUTOLOGY`, and the `CMP_*` family detect steps without autonomous escape, contradictory or tautological rungs, skipped monotone equality targets, inverted reset comparisons, unset operands or presets, and unreachable step values.
- **DAP command grammar is available as structured data.** `pyrung.dap.grammar.command_grammar()` describes completable tags, expressions, choices, flags, separators, and clause keywords for editor and REPL integrations.
- **Declarative physical models replace callable profiles.** `Ramp`, `Approach`, and `Pulse` use the new read-only `sys.dt` tag, fold with elapsed time, and survive forks with installed harness and dwell state; `Harness.unlink()` frees selected feedback for fault injection.
- **Timer and counter status bits are available in simulation.** `Tmr.EN`, `Tmr.TT`, `Ctr.CU`, and `Ctr.CD` are populated automatically and flagged as non-portable by Click validation.
- **Click codegen models hardware slots directly.** Generated projects use slot aliases, reconstruct declared blocks and structures even when referenced only indirectly, preserve per-instance defaults and unnamed configured rows, and verify that generated defaults reproduce the source project.
- `effect(from_=, to_value=)` supports explicit destination values for numeric what-if analysis, `why()` and `simplified()` understand subroutine call guards, `when(condition).do(callback)` adds a per-scan reactive hook, and `fork(history_budget=math.inf)` retains a fork's complete replay history.

### Fixes

- CircuitPython Modbus TCP servers now reclaim WIZnet client slots after peers disconnect, and release builds embed a stable `pyrung_rt.py` source name in deterministic `.mpy` bytecode.
- `cause()`, `why()`, `upstream_slice`, and `ProgramGraph` now resolve copy/calc writers, subroutine gates, timer/counter state, indirect writes, fault flags, range/status writers, affine counters, and one-hot pipelines without false-unreachable or over-broad results.
- Click project codegen now emits safe rung-comment literals and all required `Field`/`auto` imports, avoids duplicate structure declarations, preserves retentive and unnamed slot configuration, and reports topology errors with the program section and 1-based rung number.
- Block and structure mappings now share storage with their hardware bank, so indirect reads see configured values instead of zero; programs that indirectly address both aliases are rejected because they cannot share one compiled array.
- Bool feedback waits for sustained commands through real TON/TOF dwell behavior instead of fabricating feedback from short pulses, and `COIL_STUCK_HIGH` recognizes conditionally skipped `out()` instructions while exempting provably exhaustive state-machine writers.
- `always()`, `never()`, `prove()`, and `reachable_states()` preserve coupled inputs and states controlled by `return_early()` or hidden timer/counter events instead of returning incomplete or false proofs.
- `simplified()` preserves reset-dominated outputs, indirect comparisons resolve their operands, indirect-only block slots honor `default_factory`, coverage includes subroutine rungs, and strict mode rejects `comment()` inside a rung body.

### Performance

- Interpreted scans are about 20% faster, full causal-history scans improve by about 2.2x, compiled state-materializing scans improve by about 3x, and cached graph/replay facts substantially reduce causal, verifier, and block-heavy analysis time.

## v0.10.0 (2026-06-03)

### Features

- `plc.why(*tags)` — backward reachability from a frozen snapshot, no scan history required. Load a tag dump from a faulted machine, call `why(Alarm)`, and get the causal path through the program: which instructions wrote each tag, which contacts matter, and which external inputs are at the root. Handles both "why is this ON?" and "why isn't this running?", with latch/reset path analysis and multi-tag merging. Available from the DAP console (`why Tag1 Tag2`) and `pyrung live`.
- `plc.how(condition)` finds the minimum input-change sequence to reach a target state from the current snapshot, with `avoid=` and waypoint decomposition for multi-step targets. Heuristic domain seeding resolves programs with unbounded tag-to-tag comparisons (cross-correlated Reals, calc/copy chains). Path output shows semantic constraints (`Pressure > Setpoint`, `Temp=51 (> 50.0)`) with only changed inputs per step. DAP console syntax: `how State == RUNNING avoid State == FAULTED`.

- `ladder_to_pyrung_project()` now emits a complete agent workspace: `AGENTS.md` with program-specific metadata plus a `CLAUDE.md` compatibility import, `click-cheatsheet.md` (bundled as package data), `.claude/settings.json` (tool permissions), four `.claude/skills/` workflow definitions (diagnose, fix, review, failure), and a `tests/` scaffold with a smoke test and coverage plugin. New `machine_name` parameter sets the AGENTS.md header.
- `ladder_to_pyrung_project` preserves user-edited scaffolding files (pyproject.toml, README.md, .vscode/) on rebuild — only logic files are regenerated. Pass `overwrite=True` to force-write everything.
- `pyrung_to_ladder(..., index=True)` numbers rung markers sequentially (R1, R2, ...) instead of bare `R`; counter restarts per program scope. `ladder_to_pyrung` / `ladder_to_pyrung_project` now accept CSVs with numbered Rn markers.
- `ladder_to_pyrung_project(..., index=True)` annotates each emitted `with rung():` line with an inline `# R1`, `# R2`, ... comment showing the 1-indexed rung position; counter restarts per file. Continued rungs are not annotated.

- DAP console / `pyrung live`: new `get <tag> [tag2 ...]` command prints current tag values without the overhead of `why`.
- DAP `launch` accepts an optional `snapshotPath` argument — a path to a Click CSV data dump. When provided, the PLC is seeded with the snapshot values as its initial state, so the simulation starts from real plant data instead of defaults.
- `StuckBitReport.grouped()` collapses stuck-bit findings that share a write site into one `StuckBitGroup` — a range reset/fill that clears a whole block of coils now reads as a single entry (with `.common_prefix` and per-tag `.findings`) instead of one near-identical finding per tag.


### Breaking changes

- DAP `reload` now re-imports all `.py` files from the program directory instead of relying on Python's module cache. Previously, editing a subroutine file (e.g. `io.py`) and running `reload` would silently keep the old logic. The `watch`/`unwatch` console commands are renamed to `autoreload`/`autoreload off` to avoid confusion with DAP watch expressions. **Migration:** replace `watch` with `autoreload` and `unwatch` with `autoreload off` in any scripts or muscle memory.
- DAP `launch` accepts a new `autoReload` boolean argument. When `true`, the adapter monitors all `.py` files in the program directory and automatically reloads on changes (equivalent to typing `autoreload` in the console). The generated `launch.json` now includes `"autoReload": true` by default.
- `Char` tag default is now `"\x00"` (null character) instead of `""` (empty string), matching Click TXT register hardware default ($00). Empty strings in assignments and comparisons are normalized to `"\x00"` — existing code like `State == ""` continues to work.
- `prove()` is renamed to `always()` and a new `never()` complement is added. `always(logic, condition)` proves the condition holds in every reachable state; `never(logic, A, B)` proves `A and B` is never simultaneously true. **Migration:** replace `from pyrung.core.analysis import prove` with `from pyrung.core.analysis import always` (and/or `never`), then rename call sites. The `prove` module path (`pyrung.core.analysis.prove`) is unchanged. The DAP console command is now `prove always <expr>` / `prove never <expr>`.

### Changes

- Rung references in all user-facing output are now **1-indexed** to match Click/PLC convention and the 1-indexed `Block` pattern — the first rung is `Rung 1`. This covers `cause()`/`effect()`/`why()` chain output, validation findings (`rung N`), debugger stack-frame labels, and the values returned by `plc.query.cold_rungs()` / `hot_rungs()` and emitted in the coverage report JSON. **Migration:** if you maintain a coverage whitelist (`[cold_rungs] allow = [...]`), add 1 to each rung number — a previously whitelisted index `22` becomes `23`. Internal/structural data (`ChainStep.rung_index`, `CausalChain.rungs()`, DAP `rungId`/`rungIndex` trace fields, `to_dict()`/`to_config()`) remains 0-based.
- `ChainStep.proximate_causes` and `ChainStep.enabling_conditions` are renamed to `.triggers` and `.enablers` — the old names remain as read-only properties. Serialization (`to_dict()`) now emits `"triggers"` / `"enablers"` keys.
- `PLC.state` is now the preferred property for accessing the current state snapshot; `current_state` remains as an alias.
- `always()` / `never()` / `reachable_states()` now report all infeasible tags at once instead of stopping at the first pipeline pass that finds a blocker — unbounded-domain tags from classification and unclassified tags discovered during elision appear together in a single `Intractable`, with a state-space estimate from the surviving dimensions.

### Performance

- `always()` / `never()` / `reachable_states()` now factor independent free inputs into separate groups, evaluating each group independently and composing via delta merge instead of enumerating the full cross-product. Programs with 3+ independent input groups see ~3x speedup.
- `split_at=["AutoMode"]` on `always()` / `never()` / `reachable_states()` (also `__lock__["split_at"]`) promotes a stateful coupling tag to nondeterministic, enabling factoring across zones that would otherwise be inseparable. `Intractable` hints now suggest candidates automatically.
- `_grid_to_graph` (ladder codec) is ~4x faster — per-cell function calls replaced with flat arrays and precomputed connectivity bitflags.
- `pyrung_to_ladder(..., validate=False)` skips pre-export checks and round-trip verification for a ~8x speedup (22 ms → 3 ms on a realistic program). Default remains `validate=True`.
- Tag construction with an explicit name (`Bool("Pump")`) no longer runs AST inference, eliminating ~2 ms per tag of `executing` library overhead. Programs with hundreds of named tags see noticeably faster load times.
- `SystemState` scan commits no longer write `_prev:*` entries for non-edge tags, reducing per-scan overhead.

### Fixes

- `always()`/`never()`/`reachable_states()` now validate that kernel-produced values respect user-declared `min=`/`max=`/`choices=` bounds before BFS exploration. Programs where `calc()` or other instructions write values outside declared constraints raise `ValueError` immediately instead of silently using wrong domains.
- Unwritten tags are now auto-promoted to nondeterministic inputs — `external=True` is no longer required for tags the program never writes to. `external=True` remains meaningful for tags that are both written by the program and changed externally.
- Under-specified nondeterministic tags (no `min`/`max`/`choices`, no comparison-derived domain) now surface as `Intractable` instead of silently defaulting to `(0,)`. Add `readonly=True` for genuinely constant tags or declare bounds for HMI/operator inputs.
- `Char` tags now participate fully in domain inference — string-literal copies (`copy("g", State)`) and string comparisons (`State == "g"`) are recognized as domain values. Previously Char state machines were classified as `Intractable`.
- `how()` replay verification no longer fails on paths that require `rise()`/`fall()` transitions through edge-demoted tags — BFS traces now carry the prev values needed for edge detection during replay.
- Hidden-event jumps (timer/counter fast-forward) no longer produce unreplayable traces when the jump fires on an input step that transitioned into an already-visited state — jumps now fire only as a self-loop on the current plateau. Affects `how()`, `always()`, `never()`.
- Slice elision no longer incorrectly elides conditionally-written tags that have no readers — a latch or conditional copy whose entry value persists on the no-write path is now correctly kept as cross-scan state.
- `prove()` no longer returns a false `Proven` (missed violation) when a free input gates a `receive()` whose destination is itself a nondeterministic tag — free-input factoring now keeps the gating input and the written destination in the same group instead of evaluating them independently and dropping the states where the receive does not fire and the injected value survives.
- Pointer-default validator now suppresses findings when a `copy()` or `calc()` unconditionally writes the pointer before any dereference, including writes behind `return_early()` guards where both the write and all reads share the same guard.
- Stuck-bit validator now recognizes `copy()` to a Bool tag as a latch or reset — `copy(True, C)` counts as a latch, `copy(False, C)` as a reset, and `copy(tag, C)` as both, eliminating false stuck-high/stuck-low findings.
- Conflicting-output and stuck-bit validators now detect mutual exclusivity when subroutine callers compare a tag against another tag (e.g. `DS404 == ModeTag` vs `DS404 != ModeTag`) — previously only literal-value comparisons were recognized.
- Choices validator now correctly inspects `fill()` instructions — previously used stale attribute names, causing choice violations on fill targets to go unreported.
- `prove()` domain inference for Real tags with fractional `min`/`max` bounds no longer silently truncates to integers — fractional bounds now seed the partition path, producing a correct finite domain instead of an empty or integer-only one.
- Scoped kernel snapshots no longer drop Char tags written by text fan-out (`copy_convert` with `to_text`, or string-literal copies) — dynamically-created sequential keys are now captured and cleaned up on restore.
- `always()`/`never()` no longer returns a false `Proven` for oneshot `calc()`/`copy()` accumulators — threshold absorption incorrectly classified oneshot writes as constant-stride progress sources, but oneshot instructions only fire on rising edges, not every scan.
- Comparing a `choices`-typed tag against a label string (e.g. `StateCurrent == "IDLE"`) now resolves the label to its underlying key — previously the comparison used the literal string, producing a type mismatch in domain inference.

## v0.9.2 (2026-05-21)

### Changes

- The VS Code debugger extension now resolves the Python interpreter from the `ms-python.python` extension instead of defaulting to bare `python`, and shows a clear error if pyrung is not installed in the selected environment.
- Python 3.11 is supported again — the minimum version is now `>=3.11`.
- `ladder_to_pyrung` and `ladder_to_pyrung_project` now emit `default=` on tag declarations when the nickname CSV carries a non-zero `initial_value`, and inject standalone nickname tags that aren't directly referenced in any rung so they still appear in `tags.py` with their TagMap entry.

### Fixes

- `prove()` no longer returns false results (false `Proven` or false `Counterexample`) in programs with self-resetting counters, counter accumulator comparisons, absorbed condition-gating tags, or `return_early()`/pulse/reset patterns — the traced elision pass has been replaced by a sound-by-construction slice analysis.
- `reachable_states()` no longer misses states when an input drives both a timer enable condition and a downstream comparison through a copy/calc chain.
- `prove()` / `reachable_states()` no longer report Intractable for tags written by indirect-ref copies (e.g. `copy(block[pointer], target)`) — the domain classifier now resolves the pointer's finite domain to bound the target.

### Internal

- `prove()` soundness is now cross-checked by a subset-differential fuzzer that runs every optimization subset — not just all-on — against the unoptimized baseline, catching interaction bugs between optimizations that an all-optimizations-on check misses.
- Traced influence-graph elision replaced by slice elision (sound-by-construction write-before-read enumeration), eliminating a class of soundness bugs while recovering aggressiveness through two new projection passes (functional-dependency and init-constant).

## v0.9.1 (2026-05-19)

### Fixes

- `prove()` / `reachable_states()` could miss violations or reachable states in programs using copy/calc chains, edge-triggered conditions with transient outputs, subroutine-scoped writes, or `latch()` targets.
- Multiple timers expiring on the same scan now correctly reach all combined output states in `reachable_states()`.
- `reachable_states()` now retains locked tags that `prove()` elides, ensuring lock checking explores all reachable values.

## v0.9.0 (2026-05-18)

### New features

- Tag-name inference — `Bool()`, `Int()`, `Real()`, `Dint()`, `Word()`, `Char()` infer their name from the assignment target, so `Foo = Bool()` is equivalent to `Foo = Bool("Foo")`. Typed block constructors (`IntBlock`, `BoolBlock`, `DintBlock`, `RealBlock`, `WordBlock`, `CharBlock`) provide the same inference for memory blocks. Existing explicit names are unaffected.
- DINT truthy conditions — `Rung(dint_tag)` now works the same as `Rung(int_tag)` (nonzero = true); Click validation catches both with `CLK_INT_TRUTHINESS_EXPLICIT_COMPARE_REQUIRED`.
- `rung` lowercase alias — `rung` is now the preferred spelling; `Rung` still works.
- `__lock__` `joint` / `exclusive` input group keys — `joint_inputs=` replaces `input_groups=`; new `exclusive_inputs=` prunes mutually exclusive input combinations from the state space.
- `prove(paced=True)` — forces a stutter scan after any input change, suppressing violations that require back-to-back input flips with no settling time. An automatic aggressive second pass attaches `aggressive_counterexample` to `Proven` results.
- `prove(journal=True)` — per-tag `Journal` showing classification, domain inference, elision, and absorption decisions with proof detail for diagnosability.

### Breaking changes

- Verifier `depth_budget` rename — `max_depth` / `--max-depth` renamed to `depth_budget` / `--depth-budget` on `prove()`, `reachable_states()`, `check_lock()`, and CLI commands.

### Performance

- Scan hot-path micro-optimizations — condition `evaluate()` methods resolve deferred imports, `isinstance` checks, `_contact_tag` resolution, and f-string allocation once at construction instead of every call. Branchless rungs skip branch-enable-map allocation.
- `prove()` significantly faster — optimizations across both state exploration (edge-source demotion, cached walks, identity short-circuits, reduced `isinstance` overhead) and the compiled kernel (per-type store helpers, codegen improvements).

### Fixes

- `prove()` / `reachable_states()` — substantially reworked soundness, backward propagation, and counterexample fidelity, backed by agreement oracles, known-answer tests, and fuzz coverage.
- `reachable_states()` now settles chained hidden events (e.g. counter Done firing a second counter via a transient boolean), fixing missed reachable states.
- `pyrung live` shows usage hint when invoked with no command.
- `prove()` now models time drum instructions as timer-like progress sources, enabling correct reachability proofs for drum-driven outputs and step advancement.
- Off-delay timer (`TOF`) initial Done state is now False when the enable has never been True, matching Click PLC hardware.
- Oneshot `out()` writes False after firing instead of retaining the entry value, matching Click spec.
- `blockcopy()` and `fill()` with indirect ranges set `fault.address_error` instead of crashing on out-of-range pointers.
- `calc()` treats expression overflow as an out-of-range math fault instead of crashing.
- `forloop()` rejects non-positive literal counts; tag-based counts resolving to zero or negative execute one iteration.
- Compiled kernel parity — copy converters (`to_text`/`to_value`/`to_ascii`) expand into sequential tag writes, address-fault classification preserved for indirect sources, and block tag materialization matches interpreted behavior.
- Interpreted runner parity — subroutine-only tags seeded at scan 0, `forloop(..., oneshot=True)` latch stored in scan memory, and instruction memory keys use stable sequential IDs instead of `id()` values.

### Internal

- `prove()` elision replaced with trace-based approach — instruments actual program execution to build a dependency graph, then backward-cone analysis from observers determines elidable tags, replacing the previous static analysis.
- Interpreted runner and prover share the same execution walker (`execute_program`).
- Fuzz reproducers are structurally minimized via delta-debugging before being written.
- Prove agreement oracle — `pytest --prove-agreement` re-runs every `Proven` result with optimizations disabled; opt out with `@no_agreement`.
- Known-answer reachability oracles — `pytest -m known_answer` for hand-enumerated `reachable_states()` ground-truth tests.
- Fuzz test duration configurable via `FUZZ_MAX_EXAMPLES` and `FUZZ_SCANS` environment variables.

## v0.8.0 (2026-05-04)

Major overhaul of `prove()` and `reachable_states()`. Single-flip BFS, pre-BFS elision via abstract interpretation, accumulator absorption (threshold vectors and comparison-only), and a blockless compiled kernel mode (~8× faster steps) together make `pyrung lock` practical on industrial-scale programs that previously hit `Intractable`.

### Breaking changes

- Python 3.12 minimum — bumped from 3.11.
- Lock file default projection is now `lock=True` tags — programs using `TagMap` get physical outputs automatically; others need explicit `lock=True` or `__lock__ = {"include": [...]}`.
- Lock file omits False values — each state now reads as "what's ON"; `check_lock` handles both formats transparently.

### New features

- `lock` tag flag and `TagMap` auto-stamping — new `lock` flag includes tags in the default `pyrung lock` projection; `TagMap` auto-stamps `lock=True` on output-mapped tags and `external=True` on input-mapped tags, and `InputBlock` tags are automatically treated as nondeterministic.
- `band` tag attribute — predicate-based value grouping (`band={"ZERO": 0, "POSITIVE": "> 0"}`) collapses numeric lock file values into categorical labels.
- `__lock__` `joint` key — declares multi-flip input groups for BFS exploration of inputs that must change in the same scan.
- Lock file improvements — progress reporting with queue trend arrows, choice labels instead of raw integers, and `--profile` flag for cProfile output.
- `Intractable.hints` — dimension diagnostics listing the largest state-space contributors when `prove()` or `reachable_states()` returns `Intractable`.
- Pointer-default core validator — `CORE_POINTER_DEFAULT_BEFORE_BLOCK_START` catches the common 1-based block + `default=0` mismatch before runtime.
- Click `[choices=Bool]` shorthand — nickname CSV comments accept `[choices=Bool]` for int-backed boolean dropdowns.
- `UnpackToBitsInstruction.dest` / `UnpackToWordsInstruction.dest` — property aliases matching the `dest` convention used by all other packing instructions.
- New examples — `fill_station.py` (Physical annotations, Harness, `prove()` fault coverage) and `packml_bench.py` (industrial-scale profiling benchmark).

### Fixes

- `call("missing")` now fails at build time instead of compiling cleanly and crashing at scan time.
- Mixed-type values in lock file state sorting no longer raise `TypeError` when choice labels mix with raw integers.

## v0.7.0 (2026-04-26)

### Breaking changes

- Lock file default projection is now terminals — existing lock files generated with the old public-first projection will need regeneration with `pyrung lock`.

### New features

- `__lock__` module-level projection override — `__lock__ = {"include": [...], "exclude": [...]}` customizes which tags the lock file tracks beyond the terminal default.
- Public `Coupling` API on `Harness` — `harness.couplings()` yields `Coupling` dataclasses for iterating all discovered enable→feedback pairings.
- `plc.tags` read-only tag mapping — `MappingProxyType[str, Tag]` of all known tags by name for introspection and test assertions.
- `prove()` settle-pending semantics — `prove()` now settles pending timer/counter Done bits before evaluating, eliminating false negatives for properties guarded by timing.
- `SumExpr` CircuitPython codegen — `BlockRange.sum()` expressions now compile to CircuitPython code.
- Fault coverage example — new `examples/fault_coverage.py` demonstrating `prove()`, `cause()`/`recovers()`, and the coverage plugin.
- `TraceStep` dataclass for counterexample traces — enables accurate replay of timer/counter fast-forward edges.

### Fixes

- `prove()` domain coverage — boundary partitions now emit lit-1/lit/lit+1, property expressions feed into domain analysis, and memory-backed state is included in the visited-state key.

### Internal

- `_AnalogCoupling` renamed to `_ProfileCoupling` for consistency with the `Physical` API terminology.

## v0.6.0

### Breaking changes

- `PLC(history_limit=...)` replaced by `history` / `cache` / `history_budget` — three knobs replace the single snapshot-count parameter: `history` (retention window, e.g. `"1h"`), `cache` (instant-lookup window), and `history_budget` (byte ceiling, default 100 MB).

### New features

#### Declare — tag metadata and physical annotations

- Tag flags: `readonly`, `external`, `final`, `public` — three semantic flags enforced by static validators plus one presentation flag for Data View visibility, with mutual exclusivity enforced at construction.
- `choices` tag metadata — tags carry a `choices` mapping (value→label) through DAP traces, Click CSV round-trip, and VS Code debugger dropdowns.
- `Physical` annotations and autoharness — `physical=`, `link=`, `min=`, `max=`, `uom=` on tags declare device feedback behavior (bool timing or profile functions); `Harness` reads these and auto-synthesizes feedback patches, replacing hand-written test toggles.
- Click nickname CSV physical metadata — tag flags and physical metadata (`min`/`max`/`uom`) survive the nickname CSV export/import cycle.

#### Analyze — static validators, causal chains, and test coverage

- `Program.validate()` with `select`/`ignore` filtering — unified validation entry point with dialect, mode, and finding-code filtering.
- Static validators — stuck-bit detection (`CORE_STUCK_HIGH`/`CORE_STUCK_LOW`), readonly write, choices violation, final multiple-writers, and physical realism checks (`CORE_RANGE_VIOLATION`, `CORE_MISSING_PROFILE`, `CORE_ANTITOGGLE`).
- Runtime bounds checking — tags with `min`/`max` or `choices` are checked per-scan; violations populate `plc.bounds_violations` without clamping values.
- Static program graph analysis — `build_program_graph()` produces rung summaries, `TagRole` classification, and SSA-style def-use chains.
- `plc.dataview` — chainable query API with role/physicality filters, abbreviation-aware name matching, and dependency slicing (`.upstream()`, `.downstream()`).
- `program.simplified()` — resolves each terminal's condition chain back to inputs, eliminating intermediate pivots while preserving series/parallel topology.
- `plc.cause()` / `plc.effect()` — causal chain analysis attributing proximate causes vs enabling conditions, with projected mode for reachability queries and what-if analysis.
- Mixed-fidelity causal chains — recent steps use full SP-tree attribution; older steps fall back to timeline-based approximation when state is out of cache.
- `assume={}` on `cause` / `effect` / `recovers` — scenario-pinning parameter that overrides tag values for projected walks without mutating state.
- `plc.recovers(tag)` — convenience predicate: `True` if the tag has a reachable clear path from the current state.
- `plc.query` namespace — `cold_rungs()`, `hot_rungs()`, `stranded_bits()` surveys with `report()` for mergeable `CoverageReport` objects.
- Pytest coverage plugin — `pyrung_coverage` fixture collects per-test reports, merges at session end, with CI gating via TOML whitelist (`--pyrung-whitelist`).
- Digital twin test harness (`pyrung.twin`) — plain-English `case("sentence", ladder=fn, expect={...})` test slots with `assert_all_passed(results)`.
- Exhaustive state-space verification (`prove()`) — BFS over reachable states using the compiled kernel; returns `Proven`, `Counterexample` (replayable trace), or `Intractable`.
- Lock file workflow (`pyrung.lock`) — `write_lock()` / `check_lock()` serialize reachable states to JSON; behavioral changes show up as diffs in PRs.
- Unified `pyrung` CLI — `pyrung lock`, `pyrung check`, `pyrung dap`, and `pyrung live` commands.

#### Commission — VS Code debugger and live tooling

- Hot-reload (`reload`, `watch`, `unwatch`) — re-execute the program file preserving PLC state; `watch` auto-reloads on save.
- VS Code Data View — panel for watching, forcing, and patching tags with live inline values, flag badges, and public-only filtering.
- VS Code Graph View — interactive Cytoscape.js tag dependency graph with role coloring, upstream/downstream slicing, and live value badges.
- VS Code Chain tab — interactive causal queries (`cause`/`effect`/`recovers`) in the History panel.
- Debug console command system — typed command dispatcher with verbs for stepping, forcing, analysis, monitoring, and annotation.
- `pyrung live` CLI — attach to a running debug session from another terminal with semicolon-chained commands and session discovery.
- Session capture pipeline — `record`/`replay` captures replayable transcripts; a condenser shrinks to causal-minimum reproducers and an invariant miner proposes candidates that generate pytest verification files.

#### Infrastructure and DX

- Byte-budgeted recent-state cache — `history.at()` serves cached scans directly; older scans reconstruct via replay from the nearest checkpoint.
- Timeline-routed transition finding — `cause()`/`effect()` consult per-rung firing timelines before touching state, eliminating per-contact `history.at()` reads.
- Modern Click timer/counter codegen syntax — `ladder_to_pyrung()` emits positional presets and friendly unit strings.
- Type stubs for IDE inference — `tag.pyi` gives IDEs accurate type information for tag imports and `Block` fields.

### Performance

- Sparse scan log + compiled replay kernel — history records only nondeterminism (idle scans contribute zero bytes) and reconstructs older states via a compiled kernel operating on plain dicts instead of immutable `SystemState` objects.
- Reduced per-scan memory overhead — system points are derived at read time instead of written into the PMap each scan.

### Bug fixes

- Modbus `send`/`receive` latching semantics — status flags now latch on completion and persist across disabled scans, matching Click PLC docs; `conflicting_outputs` validator now covers send/receive status tags.
- Snapshot-stable instruction helper conditions — `.reset(...)`, `.down(...)`, `.clock()` and drum inputs now evaluate against the rung's frozen `ConditionView` instead of live mid-rung writes.
- Click subroutine export filenames — `LadderBundle.write()` preserves original filenames instead of slugifying them.
- VS Code webview script regressions — fixed template-literal escaping bugs; `make lint` now syntax-checks embedded webview scripts.
- Derived edge detection on system clock tags — `rise()`/`fall()` on derived tags now uses a derived-edge registry instead of the broken `_prev:*` fallback.
- `scan_counter` wraps at 32768 to match the Click SD9 spec.
- Send/receive I/O replay — scan log now records I/O events for correct state reconstruction during history replay.
- Sparse block-element commit semantics — only elements actually written during a scan are committed to state.

### Migration

- Replace `PLC(logic, history_limit=N)` with `PLC(logic, history="1h")`, `PLC(logic, cache="5m")`, or `PLC(logic, history_budget=bytes)` — or drop the argument entirely to accept defaults.

## v0.5.2 — Friendlier timer/counter API

### New features

- Positional `preset` and `unit` — `on_delay`, `off_delay`, `count_up`, and `count_down` now accept positional arguments: `on_delay(MyTimer, 3000)`, `on_delay(MyTimer, 5, "sec")`. Keyword form still works.
- Human-friendly time units — `unit=` accepts `"ms"`, `"sec"`, `"min"`, `"hour"`, `"day"` (and plurals, abbreviations). Default is `"ms"`. Tag-name suffixes `Tms`/`Ts`/`Tm`/`Th`/`Td` still accepted — `FillTimeTm` stays short, and `Tm` sidesteps the minute-vs-minimum ambiguity of `Min`.
- `DoneAccUDT` protocol — Timer/counter functions now type as `timer: DoneAccUDT` instead of `InstanceView | _StructRuntime`. IDE hover shows the contract, not the implementation.
- `normalize_unit()` exported — Converts any unit alias to canonical form. Available from `pyrung.core`.
- `TimeUnitStr` Literal type — All valid unit strings in one type for IDE autocomplete.

### Migration

- No breaking changes. Existing `preset=` keyword and `unit="Tms"` code works unchanged.

## v0.5.0 — Timer/Counter cleanup

v0.4.0 introduced `Timer` and `Counter` as built-in UDTs with `.named()` for creating instances. That was one special case too many — `.named()` is gone, replaced by `.clone()` which matches how the rest of the tag system works.

### Breaking changes

- `Timer.named()` / `Counter.named()` replaced by `.clone()` — `Timer` and `Counter` are now `count=1` singletons. Use `Timer.clone("Name")` / `Counter.clone("Name")` for named instances. TagMap auto-resolve for timer/counter operands removed — all mappings are now explicit via `.map_to()`.

### New features

- Section comments in TagMap codegen — `TagMap` constructor output now emits `# --- Structures ---`, `# --- Timers & Counters ---`, `# --- Blocks ---`, and `# --- Tags ---` section headers when there are 2+ non-empty groups.

### Migration

- Replace `Timer.named(n, "Name")` with `Timer.clone("Name")`. Same for `Counter`.
- Add explicit `.map_to()` calls for any timer/counter tags that relied on TagMap auto-resolve.

## v0.4.0 — Cleaner surface, honest abstractions

### Breaking changes

- `all_of`/`any_of` renamed to `And`/`Or` — PascalCase combinators replace the old function names. `&` and `|` operators removed for conditions (kept for math/bitwise). Comma inside `Rung(...)` stays as implicit AND.
- Built-in `Timer` and `Counter` UDTs — `Timer` and `Counter` are now built-in structured types with `.Done` (Bool) and `.Acc` (Int/Dint) fields, exported from `pyrung`. Use `Timer.clone("Name")` for named instances. User-defined UDTs with the same shape still work.
- Single-argument timer/counter instructions — `on_delay(timer, preset=...)` replaces `on_delay(done, acc, preset=...)`. Same for `off_delay`, `count_up`, `count_down`. The two-tag form is removed entirely.
- `PLCRunner` renamed to `PLC` — `.active()` removed; `PLC` is now a context manager directly (`with PLC(logic) as plc:`). `dt=` (default `0.010`) and `realtime=True` kwargs replace `set_time_mode()`. `dt=` and `realtime=True` are mutually exclusive. `TimeMode` removed from public exports.
- `set_battery_present()` replaced by property — use `plc.battery_present = False`.
- `plc.debug.*` namespace — 11 debugger-internal methods moved off `PLC` into `plc.debug`: `scan_steps`, `scan_steps_debug`, `rung_trace` (was `inspect`), `last_event` (was `inspect_event`), `prepare_scan`, `commit_scan`, etc. `system_runtime` accessible via `plc.debug.system_runtime`.
- Force API renamed — `add_force()` → `force()`, `remove_force()` → `unforce()`, `with plc.force(...)` → `with plc.forced(...)`. DAP debug console commands updated to match (`remove_force` alias removed).
- `_fn` variants dropped — `run_until_fn` merged into `run_until`, `when_fn` merged into `when`. Both now accept Tag/Condition expressions or callable predicates directly.
- `Program` internals privatized — `add_rung`, `start_subroutine`, `end_subroutine`, `evaluate`, `current` → private. Legacy `call_subroutine` removed.
- `TagMap` internals privatized — `offset_for`, `block_entry_by_name`, `owner_of` → private.
- Time units as strings — `Tms`, `Ts`, `Tm`, `Th`, `Td` removed from public imports. Use `unit="Tms"` string form. `TimeUnit` enum stays internal.
- Validation entry points consolidated — `validate_click_program` and `validate_circuitpy_program` removed from public exports. Use `logic.validate(dialect=...)` or `mapping.validate(logic)` / `P1AM.validate(logic)`.
- `Tag.__rand__` precedence guard — `int & tag` and `BoolTag & tag` now raise `TypeError` with guidance to reorder operands, preventing the Python operator precedence trap where `2 & tag` silently evaluates wrong.

### New features

- Conflicting output target validation — detects multiple `INERT_WHEN_DISABLED=False` instructions writing the same tag from non-mutually-exclusive paths, with condition-complement detection on caller conditions.
- Click timer preset overflow validation — `CLK_TIMER_PRESET_OVERFLOW` warns when a preset exceeds the INT range for its time base.
- `P1AM.validate()` convenience method — mirrors `TagMap.validate()` for CircuitPython programs.

### Bug fixes

- Click bypassed imported contacts — codegen now warns on contacts that were bypassed during import.

### Docs

- System namespace section added to concepts (`system.sys.*`, `system.fault.*`, `system.rtc.*`).
- Operator precedence trap callout added to conditions reference.
- Structured timer (`@udt`) note added to timers/counters reference.
- Click timer preset INT cap table added to Click dialect docs.
- Counter/timer accumulator switched to positional form in reference.
- Fault flags named explicitly in math reference.
- `ScanContext` section rewritten without internal type name.
- System points cross-referenced from runner guide.

### Migration

- Replace `all_of(...)` with `And(...)`, `any_of(...)` with `Or(...)`. Remove `&` / `|` between conditions — use `And()` / `Or()` or commas.
- Replace `on_delay(done, acc, preset=...)` with `on_delay(timer, preset=...)` using a `Timer` instance. Same for `off_delay`, `count_up`, `count_down` with `Counter` instances.
- Replace standalone `Bool`/`Int`/`Dint` timer and counter tags with `Timer.clone("Name")` / `Counter.clone("Name")`. Access `.Done` and `.Acc` fields on the instance.
- Replace `PLCRunner` with `PLC` everywhere. Replace `runner = PLCRunner(logic); ctx = runner.active()` with `with PLC(logic) as plc:`.
- Replace `runner.set_time_mode(TimeMode.REALTIME)` with `PLC(logic, realtime=True)`.
- Replace `plc.set_battery_present(False)` with `plc.battery_present = False`.
- Replace `plc.inspect(rung_id)` with `plc.debug.rung_trace(rung_id)`.
- Replace `plc.add_force(...)` with `plc.force(...)`, `plc.remove_force(...)` with `plc.unforce(...)`, `with plc.force(...)` with `with plc.forced(...)`.
- Replace `plc.run_until_fn(fn)` with `plc.run_until(fn)`, `plc.when_fn(fn)` with `plc.when(fn)`.
- Replace `on_delay(..., unit=Tms)` with `on_delay(..., unit="Tms")`. Same for `Ts`, `Tm`, `Th`, `Td`.
- Replace `validate_click_program(logic)` with `logic.validate(dialect="click")` or `mapping.validate(logic)`.
- Replace `validate_circuitpy_program(logic, hw)` with `logic.validate(dialect="circuitpy")` or `hw.validate(logic)`.

## v0.3.1

### Bug fixes

- Tag defaults now seeded into initial state — tags are populated with their declared defaults at construction time, fixing a disagreement between `Tag.value` and rung condition evaluation for tags with non-False defaults.

### Docs

- Expanded and polished "Know Python? Learn Ladder Logic" tutorial — added ASCII diagrams, adversarial exercises, cross-lesson callbacks, NC naming conventions, and aligned all lesson examples with the Click conveyor reference.
- `pyrung.zen` — `import pyrung.zen` prints guiding principles for ladder logic in Python (à la `import this`).

### Examples

- Conveyor examples (`click_conveyor.py`, `circuitpy_conveyor.py`) updated to follow tutorial naming conventions and best practices.

## v0.3.0

### Breaking changes

- `system.storage.sd.save_cmd` removed — use `board.save_memory_cmd` (`from pyrung.circuitpy import board`).
- `generate_circuitpy(...)` now supports optional `runstop=RunStopConfig(...)` and board-only (zero-slot) codegen.
- `calc(...)` no longer accepts `mode=` — mode is inferred from referenced tag families.
- `send()`/`receive()` now use `ModbusTcpTarget` dataclass instead of inline `host`/`port`/`device_id` kwargs.
- Codegen API cleanup — `TagMap.to_ladder()` removed; use `pyrung_to_ladder(program, tag_map)`. `csv_to_pyrung()` renamed to `ladder_to_pyrung()`.
- Copy modifiers replaced by copy converters — `copy(as_value(source), target)` is now `copy(source, target, convert=to_value)`; all `as_*` functions, `CopyModifier`, and `pad=` removed.
- Search uses comparison expressions — `search(DS.select(1, 100) >= 100, ...)` replaces the old `condition=`/`value=`/`search_range=` form.
- Block slot API replaced — `rename_slot()` etc. removed; use `block.slot(addr)` which returns a `SlotView` with `.name`, `.retentive`, `.default`, `.comment` properties.

### Moved

- `send_receive` module moved from `pyrung.click` to `pyrung.core.instruction`; re-exported from `pyrung.click` unchanged.

### New features

- History time-travel slider — scrub across retained scan snapshots in the VS Code debug sidebar with live tag value updates.
- Raw Modbus TCP and RTU support — `send()`/`receive()` accept `ModbusAddress` for raw register access to any Modbus device, with new `ModbusRtuTarget`, `RegisterType`, and `WordOrder` types.
- `BlockRange.sum()` — `DS.select(1, 10).sum()` returns a `SumExpr` for use in `calc()`.
- Click ladder CSV export — `pyrung_to_ladder(program, tag_map)` generates deterministic CSV files importable into Click programming software.
- Click ladder semantic-loss guard — round-trip now fails loudly on mismatched objects or lossy conditions instead of silently dropping them.
- In-memory round-trip — `ladder_to_pyrung(bundle)` accepts a `LadderBundle` directly for program → ladder → Python source without disk I/O.
- Multi-file project codegen — `ladder_to_pyrung_project(source)` generates `tags.py`, `main.py`, and `subroutines/*.py` from Click ladder CSV, with nickname-based name substitution.
- `immediate()` wrapper — immediate I/O reads in contacts and coil targets, with Click validation for direct-only contacts and `Y` bank coils.
- `TagMap.tags_from_plc_data()` — converts a PLC data dump into logical tag values for initializing a runner.
- Click nickname CSV round-trip improvements — marker-only boundary rows and block-slot address comments now round-trip correctly.
- Empty rung preservation — empty and comment-only rungs survive Click ladder CSV round-trip via `NOP` emission.
- Bare text safeguard in codegen — raises `ValueError` on unrecognised bare AF tokens instead of emitting undefined names.
- Rung comments — `comment("...")` attaches comments to rungs, exported as `#,<text>` rows in Click CSV.
- Nested branches — `branch()` inside `branch()` is now supported, all depths evaluate against the rung-entry snapshot.
- `Rung.continued()` — reuses the prior rung's condition snapshot for multiple independent wires on the same visual rung.
- CircuitPython Modbus TCP codegen — `generate_circuitpy()` accepts `modbus_server=` and/or `modbus_client=` for P1AM-200 Modbus TCP via P1AM-ETH.
- `write_circuitpy()` — convenience function that generates and writes CircuitPython output files in one step.
- Split CircuitPython codegen output — produces `code.py` (program) and `pyrung_rt.py` (shared runtime); pre-compiled `.mpy` available from GitHub releases.
- Crash-safe retentive persistence — CircuitPython retentive tags auto-save to SD card every 30 seconds with atomic rename.
- `named_array` instance API — `instance(i)` and `instance_select(start, end)` for accessing single or ranged instances.
- New examples — `circuitpy_traffic_light_modbus.py` (intersection controller with Modbus) and `circuitpy_retentive_runstop.py` (retentive tags with RUN/STOP).
- Starter project release assets — ready-to-import Click ladder CSV and CircuitPython bundles with pre-compiled `.mpy`.
- "Know Python? Learn Ladder Logic" tutorial — multi-lesson series with a conveyor sorting station example.

### Bug fixes

- OR topology corrections — four fixes for ladder CSV export that could silently corrupt OR branch wiring.
- T junction propagation — bridge topology now propagates correctly through T junctions in codegen.
- Named array stride — corrected stride handling for `count=1` named arrays in the Click collector.
- Analyzer graph reduction — fixed edge cases in the Click rung analyzer.

### Performance

- Faster round-trip program construction in codegen.

### Internal

- Expression class hierarchy replaced with data-driven `BinaryExpr`/`UnaryExpr`/`ExprCompare`.
- Module splits: `tag_map`, `context`, `send_receive`, and `codegen` each split into packages.

### Migration

- Replace `out(system.storage.sd.save_cmd)` with `out(board.save_memory_cmd)`.
- Replace `calc(..., mode="hex"|"decimal")` — mode is now inferred. Split mixed WORD/non-WORD math into separate `calc()` steps.
- Replace `send(host=..., port=..., device_id=...)` with `send(target=ModbusTcpTarget("name", "host"))`. Same for `receive()`.
- Replace `copy(as_value(source), target)` with `copy(source, target, convert=to_value)`. Same for `as_ascii`→`to_ascii`, `as_text`→`to_text`, `as_binary`→`to_binary`. Remove `pad=` — use string literals instead.
- Replace `search(condition=..., value=..., search_range=...)` with `search(range >= value, ...)`.
- Replace `block.configure_slot(addr, ...)` with `block.slot(addr).name = ...` etc.

## v0.1.0

Initial public release.

### Core engine

- Pure-function scan cycle with immutable `SystemState` snapshots (via `pyrsistent`)
- DSL: `with Rung()` context managers for readable ladder logic
- Instructions: `out`, `latch`/`reset`, `copy`, `calc`, `on_delay`/`off_delay`, `count_up`/`count_down`, `shift`, `search`, `fill`, `blockcopy`, `event_drum`/`time_drum`, `pack_bits`/`unpack_to_bits`, `pack_words`/`unpack_to_words`, `pack_text`
- Tag types: `Bool`, `Int`, `Dint`, `Real`, `Word`, `Char`
- Structured tags: `@udt()` for mixed-type structs, `@named_array()` for single-type interleaved arrays
- Blocks: `Block`, `InputBlock`, `OutputBlock` with configurable indexing
- Control flow: `branch`, `subroutine`/`call`, `forloop`, `return_early`
- Conditions: `rise()`, `fall()`, `all_of()`, `any_of()`, comparison operators
- Time modes: `FIXED_STEP` (deterministic, default) and `REALTIME` (wall-clock)
- Runner: `step()`, `run()`, `run_for()`, `run_until()`, `scan_steps()`
- Forces: `add_force()`, `remove_force()`, `with runner.force()` scoped context manager
- Patch: one-shot inputs via `patch()` or `.value` writes
- History: `runner.history.at()`, `.range()`, `.latest()`, configurable `history_limit`
- Time travel: `runner.seek()`, `runner.rewind()`, `runner.playhead`
- Fork: `runner.fork()` / `runner.fork_from()` for independent runners from snapshots
- Breakpoints: `runner.when(condition).pause()` / `.snapshot()`
- Monitors: `runner.monitor(tag, callback)` on committed value changes
- Inspection: `runner.inspect(rung_id)` for `RungTrace`, `runner.diff(scan_a, scan_b)`

### Click PLC dialect

- Pre-built memory blocks: `x`, `y`, `c`, `ds`, `dd`, `dh`, `df`, `t`, `td`, `ct`, `ctd`, `sc`, `sd`, `txt`, `xd`, `yd`
- `TagMap` for mapping semantic tags to Click hardware addresses
- Nickname CSV import/export for Click programming software
- Validation against Click memory bank constraints
- `ClickDataProvider` for running programs as a soft PLC over Modbus
- Type aliases: `Bit`, `Int2`, `Float`, `Hex`, `Txt`

### CircuitPython dialect

- P1AM-200 hardware model with module catalog
- Slot configuration and I/O validation
- CircuitPython scan loop code generation from pyrung programs

### VS Code debugger (DAP)

- Step through scans, set breakpoints on rungs
- Force tags from the debug console
- Diff states between scans
- Time-travel through scan history
- Logpoints and trace decorations
