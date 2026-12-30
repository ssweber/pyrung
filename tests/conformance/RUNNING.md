# Running the conformance suite

How to export the suite, run it on a real CLICK, and use the parts with memory of their own. `AGENTS.md` has the rules for writing a case.

## Running against the real PLC

The harness does not push ladder. ClickNick's Review Changes puts it into CLICK, both the whole program on the first load and the changed rungs on every update after. **Ladder > Compare with > Folder...** opens Review Changes on any folder of ladder CSVs. `tests/conformance/workspace/` is the ClickNick workspace for the conformance project: its committed `.clicknick.toml` links it to the CLICK PLC named `PYRUNG_CONFORMANCE`, and everything ClickNick generates or seeds in it is gitignored (see its `README.md`). pytest, ruff and ty skip the folder (`pyproject.toml`), since ClickNick seeds a smoke test and a `pyproject.toml` there.

First load:

1. `make conformance-export PART=coils` (`OUT=dir`, default `build/conformance-coils`) writes one part as its own project: `main.csv`, `subroutines/Conf_<Group>.csv` per group, and `nicknames.csv`, and prints the layout hash and each group's hash and block. The whole suite (no `PART=`) is more than CLICK's 8000 steps, so a CLICK loads it as nine projects (`suite.PARTS`), by chapter, in `ALL_GROUPS` order within each:

   - `coils` (`out`, `coils`, `counters`, `timers`, `out_more`, `coil_range`, and `compare` last, since the editor may refuse its 2-char literal)
   - `copy` (`text`, `block`, `word_store`, `real_bits`, `copy_more`, `block_more`, and `past_write` last: it writes past the DD bank on a CLICK, so nothing depends on it and its subroutine and call rung can be left out)
   - `math` (`math`, `numeric`, `math_error`, `real_sum`, `math_more`, `hex_math`, `agg_more`, and `store_probe` last, since the editor may refuse a RAND bound form)
   - `drum1` (`drum`, `drum_trace`, `drum_rule`, `drum_jump`, and `drum_limits` last, since it may be refused)
   - `drum2` (`drum_settle`, `drum_close`, `drum_idle`, `drum_pins`)
   - `drum3` (`shift`, `search`, `drum_branch`)
   - `control` (`rungs`, `loop`, `solve_order`, `call_twice`, `ret_branch`, `loop_call`, `row_solve`, `cont_box`, `paste_risk`, `for_more`, `call_more`; `for_count` is in the part but off the wire)
   - `system` (`system`, `faults`, `flag_probe`)
   - `boot` (`boot_read`, `rtc_set`, `for_wide`, `flag_scan`), not by chapter: it needs a person and holds no wall-clock case, because `for_wide` may make a scan of over a second. It holds those scans until the others have fired, and stays above `flag_scan`, which needs no Math below its op.

   A group a CLICK may refuse at paste comes last in its part, so main calls it last and its subroutine and call rung can be deleted from the end. `loop_call` runs its rungs in main, which follow every call rung. `test_build.py` keeps each part's step count, from laddercodec's `steps()`, under `suite.PART_STEP_BUDGET` (7500); a part that outgrows it moves a group to another part. The registers are the manifest's either way, so a group's subroutine is the same in its part as in the whole project and moving a group between parts changes no hash. Only main differs, writing its own part's layout hash to `DS1`.
2. Open a new CLICK project. In ClickNick, open `dir` with **Ladder > Compare with > Folder...**. Stage the nicknames, then click **Sync and Close** in the Address Editor. Review Changes goes through each subroutine and then main. For a subroutine that CLICK doesn't have yet, click **New Subroutine**, then **Copy**, and paste in CLICK.
3. In ClickNick's Workspace controls, find an existing workspace and pick `tests/conformance/workspace/`. ClickNick asks a project without a PLC name for one: enter `PYRUNG_CONFORMANCE`. It refuses the folder if the project already has another name; rename the PLC in CLICK.
4. Save in CLICK (ClickNick fills `src/plc/` and `csv/`), write to the PLC, put it in RUN.
5. `make test-conformance PLC=192.168.0.10` (port defaults to 502). The run reads `DS1` and takes the groups of whichever part is loaded (`suite.build_for`); `GROUP=` may name only groups of that part. When the `system` group runs, the run first waits (at most one lap of SD9, 5.5 minutes at 10 ms, and says how long) for the scan counter SD9 to pass 32767, so `system/scan_counter_wraps_to_zero` can tell its answers apart (`wait_for_scan_counter_wrap()`).

`boot_read` (part `boot`) needs a person. A run writes its sentinels and reads what the last boot's first scan found, so each step below is a boot followed by `make test-conformance PLC=... GROUP=boot_read`. Pass `GROUP=boot_read`: without it, every step also runs `rtc_set`'s clock moves and `for_wide`'s long scans. Its fields are ranges; the run prints `read boot_read/... {...}` whatever it finds and appends it to `readings.toml` (set `PYRUNG_CONFORMANCE_STEP` to label the entry with the step). In order: write part `boot` to the PLC as a new project and put it in RUN, then run (the baseline, 0s); STOP->RUN (CLICK's switch or software) and run; power-cycle with the battery in and run; take the battery out, power-cycle and run. Note each reading with the step before it; `test_boot_read.py` says what each candidate reads.

`rtc_set` (part `boot`, in a run with no `GROUP=`) sets the PLC's clock to the year 2030 and back, then an hour ahead and back, tries a month 13 and an hour 25, and last sets the date and time it saved on its first scan, all within a few scans. `ErrorCode = 1` reads them back. A run cut off in those scans can leave the clock moved: check it afterwards.

A change to the header protocol (`LAYOUT_VERSION`, now 4 for the longest scan in `DS2`) changes the layout hash in `DS1`. Every run then bails with `BuildMismatchError` until each part is exported and loaded again.

Then, per edit:

1. Edit a group's cases (add a manifest line if `make test-conformance` asks for one).
2. `make conformance-workspace` (or `WORKSPACE=dir` for another folder, `PART=coils` and so on for a part's project) rewrites the workspace's `src/plc/` from the suite: `pyrung_to_ladder` to temporary CSVs, then `ladder_to_pyrung_project` with ClickNick's arguments (`index=True`, the suite's nicknames), swapped in whole. It never touches `csv/`, which is CLICK's accepted snapshot and ClickNick's diff baseline.
3. ClickNick **Review Changes** shows only the changed rungs: the group's case rungs and its hash rung (R1 of `Conf_<Group>`). **Copy to Click**, paste in CLICK, save, write to the PLC.
4. `make test-conformance PLC=... GROUP=<group>`.

`test_workspace.py` pins what step 3 depends on: the suite exported, regenerated as workspace source, and exported again gives byte-identical CSVs, so an unchanged rung never shows as a diff. New slot nicknames land in the regenerated `src/plc/tags.py`; `clicknick-cli tag apply` stages them in ClickNick's Address Editor (**Changed**, then **Sync**). They only make the ladder readable, so they can wait.

If you forget step 3, that group reports `Conf_<Group> is stale` and its cases do not run; every other group still runs. Adding, removing, or moving a group changes the main program and the layout hash in `DS1`, so Review Changes shows main's rungs too. Review Changes shows a new group's subroutine too, before main. Click **New Subroutine**, then **Copy**, and paste in CLICK. Save in CLICK last. The harness self-checks in `test_modbus.py` always use their own local sim. When a real-PLC answer differs from pyrung's, that is a finding: either pyrung's semantics change, or the difference becomes a documented CLICK deviation. A case that passes on the real CLICK is recorded in `confirmed.toml`.

## Parts with memory of their own

The whole suite's memory is full: DS, T and CT have no run left for a new group. `suite.APART_PARTS` holds the parts that do not join it: `units`, `fixed_scan`, `text_flasher`, the first follow-up parts `follow_flags`, `follow_values`, `follow_timing` and `follow_extra`, the second follow-up parts `follow2_flags`, `follow2_values`, `follow2_carry`, `follow2_drums`, `follow2_coils` and `follow2_for` (run with the watchdog at 10000 ms), the third `follow3_reset` (`reset_pins`, which holds a down counter's and an RTON's reset on while the rung is on, and `deb_off`, a debounce's off TD while its coil is off), the fourth `follow4_reads` (`plc_stores` and `td_count_on`, stores and a TD write that a CLICK was read making in programs of their own), the fifth parts `follow5_reads` (`fill_binary`, more stores that a CLICK was read making in programs of their own, and `math_range`, a Math step past the largest double or below the smallest normal one, a minus sign before Inf, NaN or 0, and the sign of the 0 of a division by zero and of a sum) and `follow5_order` (`math_order`, Math formulas typed without brackets), the sixth `follow6_reads` (`hex_divmod`, what a hex Math's division and MOD store, `hex_div_down`, what a hex division of a value below 0 stores, `math_flags`, which fault flags a Math sets, and `pow_doubles`, what a decimal Math's power stores in a DS, a DD and a DF), the seventh `follow7_reads` (`txt_bytes`, the byte that a text Copy stores for a Windows-1252 character), `end_early` (a conditional END in main over a TOF, a timer in seconds and a down counter), and `modbus_raw`, with their own `manifest_apart.toml` and their own table of raw memory, `memory.OWNED_APART`. Part `end_early` runs as a program of its own because its END skips every rung below it. Their registers and timers may repeat the suite's, since they run in no project with its groups, and so they change no other part's hash and no layout hash however they grow. `test_build.py` holds them to the same rules as the rest: every tag inside its group's ranges, no two groups on one address, each part under the step budget. In-process they run from their own module (`test_unit_pairs.py`); on a local target `test_the_groups_apart_on_a_local_target` runs each part as a program of its own, once (`follow2_carry` needs its Math to be the scan's last, as on the CLICK), or `GROUP=unit_pairs` runs one on its own, in its part's program; `build_for` knows their layout hash in `DS1` on a CLICK.

A case whose answer is a wait passes `fires_within=` (seconds): `Fired` comes last, the harness waits that long for it, and its `scans` (still what it takes in-process) adds no settle time. Part `units`: `unit_pairs` and `unit_minute`, the relation (timers in different units with one delay on one rung are Done on one scan). Leave the minute's wait out with `GROUP=unit_pairs`. Part `text_flasher`: `text_compare`, what = and not-equal make of a TXT, a blank above all; its addresses are on nothing in `OWNED`, so a TXT it never writes is one no project of the suite wrote. The exporter spells the blank `$00`, CLICK's ASCII-code constant for NUL (a quoted `""` writes no TXT: `cleared` read the "Q" back). `blank_literal` comes last: its `TXT=$00` contact is the form here least read (the editor took `$00` typed in a Copy source and in a Compare). If the editor refuses it, delete that case's rows: it fails, and the other cases still run. A refused `copy($00,TXT)` would be new: delete each with any `copy("Q",...)` above it, and the reset's Fill still blanks that TXT. The exporter spells any other lone control character the same way, such as `$0A`. A CLICK was seen accepting `$0A`, `$1F`, `$7F` and `$81` as a Copy source (b31). Also part `text_flasher`: `flasher_td`, what a flasher's frozen off TD does when a lowered preset ends its on phase.

The follow-up parts each hold under 150 rungs (CLICK's editor freezes on a larger paste; `suite.FOLLOW_RUNG_LIMIT`, held by `test_build.py`). Each module's docstring says what its cases ask. In part `follow_values`, `past_clean` writes past the DD bank at DD1531 and clears it last (delete its call rung to leave it out). In part `follow_timing`, the paste takes the constant drum preset 0 of `drum_preset/literal_zero`, and whether the editor's dialog takes a typed 0 is unknown. Part `follow2_for` (`for_signed`) makes two scans of over a second, which stop the PLC on a 200 ms watchdog. Set the watchdog to 10000 ms in Setup and write the project, run `GROUP=for_signed` alone, then set the watchdog back. Part `follow2_carry` (`flag_carry`) is alone in its project so that nothing runs between its op and its reads: load and run it on its own.

### Fixed scan part

Part `fixed_scan` is for curiosity: pyrung's count is exact by rule (`ceil(delay / dt)`, `tests/core/test_timer_exact.py`), and a differing CLICK reading is recorded, not chased. With CLICK's fixed scan on (SC202, `system.sys.fixed_scan_mode`, with the time SD13, `system.sys.scan_time_fixed_setup_ms`) a scan is a known time, so a case can count scans and report a number, which over the wire nothing else gives. An `ApartPart` with `fixed_scan_ms=` is run that way, and `make conformance-export` prints the setting a person must make (`suite.fixed_scan_note`). A person sets it; the program cannot.

To run part `fixed_scan` on a CLICK:

1. `make conformance-export PART=fixed_scan`, and paste it as a project of its own (first load, under "Running against the real PLC").
2. In the CLICK software, open the scan time setup: fixed scan on, 100 ms. Write the project to the PLC and put it in RUN.
3. `make test-conformance PLC=192.168.0.10`, and read the `read fixed_scan/...` lines; they go in `readings.toml`, never in `confirmed.toml`. `scan_setup` says what the PLC reports of its scan (`Result1` SC202, `Result2` SD13, `Result3` SD10, `Result4` SD12). Each other case holds two counts in `Result1` and `Result2`, as its module docstring says, and the setting they were counted under, latched on the scan it fired: `Result3` SD13, `Result4` SD12, `ErrorCode` SC202. SC202 off, or SD12 above SD13, says the count was not at the setting.

To add a case: a slot in `fixed_scan` in `manifest_apart.toml` and raw memory in `OWNED_APART`. `count_scans` and `latch_count` (`test_fixed_scan.py`) count from the scan the rung goes true and latch the count at a bit, and `fire_with_the_scan_setting` latches the setting with the pair: a slot holds two counts, so more take more cases. Every expectation comes from `between` (`probe_kit.py`), a range holding any count, so a pass confirms nothing and the case passes where a scan is not fixed (the soft PLC, `TARGET=circuitpy`, a CLICK without the setting). Pin what pyrung reads at the in-process `DT` in a test of its own, not in `expect`: in process `SC202` is on and `SD13` is 10. The soft PLC reports SC202 off and SD13 0 and paces itself, so it says nothing here.

### Raw Modbus part

Part `modbus_raw` asks what a CLICK answers to Modbus requests that pyclickplc never sends or refuses to send. Examples are a NaN into a DF, a read past a bank and FC03 of 126 registers. Its ladder stages DF, DD and TXT values and echoes into DH and DS what each write left. `test_raw_requests` (`test_modbus_raw.py`, marker `conformance`) sends the requests with `pymodbus`. It reads each value raw and through pyclickplc's `ClickClient`. Each probe records what came back, or the exception code, or `timeout`. The entry `modbus_raw/disagree` lists each read where pyclickplc's value is not the raw bits read with CLICK's documented word and byte order. It can't catch a word-order or byte-order error, since both sides would share it. The `staged_*` entries answer that. The module docstring lists the probes. Nothing is asserted against an answer. A run fails only on a crash, a hang, or an echo that never comes. A probe restores what it wrote even if it fails, and the readings are recorded even if the run dies.

To run it on a CLICK:

1. `make conformance-export PART=modbus_raw`, and paste it as a project of its own (first load, under "Running against the real PLC"). Put the PLC in RUN. **The run writes outside the part's memory.** Do not run it on a CLICK whose memory matters. These are the writes:
   - DD1531 (past the DD bank) through a pointer, and Modbus 19444, which may be the same memory. The run ends by writing 0 to DD1531, whatever it held before. A run that dies partway may leave 1234 there, until the next run or `past_clean` writes 0.
   - SD29, SD31 and SD32 get today's date. Then SC53 goes on and sets the PLC's date from them. SD29 also gets the next year. Each is written back.
   - C1..C1969, written with the values they read just before.
   - YD register 3, only with `PYRUNG_CONFORMANCE_OUTPUTS=1`. It may turn Y116 on until it is written back.
   - X001, X101..X132, T1, CT1 and the coils after X116 and Y116 get ON, and then what they read before.
   - Y115, Y116, Y201 and Y202 get ON and are written back, only with `PYRUNG_CONFORMANCE_OUTPUTS=1`.
2. `make test-conformance PLC=192.168.0.10 GROUP=modbus_raw`. Each probe goes into `readings.toml` as `modbus_raw/<probe>`, never into `confirmed.toml`.
3. SC51 (watchdog reset) and SC50 (STOP) are sent last, and only with `PYRUNG_CONFORMANCE_STOP=1` set. SC50 puts the PLC in STOP. The run then reminds you to put the PLC back in RUN.

A run on the soft PLC or `TARGET=circuitpy` rewrites `build/modbus_raw-readings/<target>.toml` (`pyrung.toml` or `circuitpy.toml`). Compare them with the CLICK's entries in `readings.toml`.

## Picked cases in main

```
make conformance-export CASES=word_store,drum/events_are_edges OUT=dir
make test-conformance PLC=192.168.0.10 CASES=word_store,drum/events_are_edges
```

`CASES=` (or `--conformance-cases`, or env `PYRUNG_CONFORMANCE_CASES`) picks cases and writes them as one CLICK project with every case rung in main. An entry is `group/id` for one case or `group` for all of its cases. An entry `@file` reads more entries from a file, with `#` starting a comment. Give it to pytest as `--conformance-cases=@file`. Pytest reads a spaced `--conformance-cases @file` as a file of its own arguments. ClickNick's PLC queue runs these projects. It writes a whole project to its CLICK and asks its questions over Modbus, so it needs no person to paste.

- Each case keeps its manifest slot, so its registers are the ones its part uses.
- A case's hash is its rows as its part exports them, so a pass writes the `confirmed.toml` entry a part run writes. `test_pick.py` checks this for every case that can be picked.
- Main runs the groups in `ALL_GROUPS` order (`APART_GROUPS` for groups on memory of their own), and each group's cases in group order. The order of the entries does not matter. An in-main group (`loop_call`, `drum_idle`) runs in that order too. Its part runs it after every other group.
- Main starts as a part's does, with the layout hash in `DS1` and the longest scan in `DS2`. Each group's hash rung comes next, above the group's cases.
- The layout hash names every picked case. Run with the same `CASES=` the export took. A run with another pick, or with `GROUP=`, stops with `BuildMismatchError`.
- A group's hash register holds a hash of its picked cases' own hashes. The group's whole rows would hold cases the project leaves out. A case that changed since the export still marks its group stale.
- The export refuses a pick over `PART_STEP_BUDGET` and gives the step count. It prints the steps, the rungs in main, and each group's hash and cases.
- A helper subroutine a case calls (`loop_call`, `drum_idle`) stays a subroutine.

The export refuses these and says why (`suite.main_refusal`):

- `call_twice` and `call_more`, which main calls twice a scan. Their cases count calls.
- `ret_branch`. Its Return must end a subroutine.
- `boot_read`, since a person boots the PLC between runs, and `rtc_set`, which moves the PLC's clock.
- `flag_scan`. It reads flags across a scan, so what it reads depends on the rungs of part `boot`. `flag_carry` asks the same question alone.
- `fixed_scan` and `for_signed`. A person sets fixed scan or the watchdog first.
- `modbus_raw`, which `test_raw_requests` drives.
- `past_write` and `past_clean`. They write past the DD bank. A run cut off can leave DD1531 holding 5, and a later `faults/pointer_past_bank_lands` then fails. They still run in their parts.
- An in-process-only case named by its id. A group picked whole reports such a case skipped.
- `for_wide` beside any other case. Its scans of over a second are past the 50 ms the others assume.
- Groups of the whole suite beside groups on memory of their own, or groups of two different parts on memory of their own. Each such part was read on a CLICK alone.
