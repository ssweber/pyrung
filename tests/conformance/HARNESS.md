# Conformance harness

How the suite is laid out in a PLC, and how the harness runs it. `AGENTS.md` has the rules for writing a case.

## Program header and blocks

```
main:           copy(<layout hash>, DS1)         every scan
                copy(SD10, DS2) if SD10 > DS2    every scan
                call("Conf_Rungs")               every scan, one rung per group
                                                 (Group(calls=2): two rungs, twice a scan)
                ...
Conf_Rungs:     copy(<group hash>, DS101)        every scan, first rung
                per case: # Case rungs/<id>      generated comment
                          reset rung             while Cmd == 0: fill slot, init, Ready
                          <case rungs, gated by its slot's Cmd/Fired>
                return()
```

| Registers | Holds |
|---|---|
| `DS1` | Layout hash (1..32767): the group table (subroutine names and bases) and `LAYOUT_VERSION`. Changes only when a group is added, removed, renamed, or moved. |
| `DS2` | The longest scan time (SD10, ms) since the harness last wrote 0 there. |
| `DS3`..`DS9` | Spare program header. |
| `DS10` | Part `modbus_raw`'s pointer, which no other group writes. |
| `DS<base>` | Group hash (1..32767): SHA-256 of the CLICK export of the group's case rungs, folded into a register. Changes whenever that subroutine's exported ladder would. |
| `DS<base+1>`..`DS<base+9>` | Spare group header. |
| `DS<base+10N>`..`DS<base+10N+8>` | Slot N of the group; the last register of each 10 is spare. Each spare is mapped as a tag named after its address (`DS120`), which exports with no nickname, so a target that serves only mapped registers (the P1AM code) serves the whole slot while the CLICK project stays as it was. |

## Math errors do not stop the PLC

A CLICK does not stop on a Math error and writes 0, sets `SC46` and stays in RUN. `SC46` stays on until the next Math the scan reaches clears it, in that scan or a later one (`flag_reads/math_after_sqrt`, `flag_carry/math_flags_carry`). pyrung does the same, so `math_error` (`test_math_error.py`, the seven domain errors, one every other scan) is an ordinary group in `suite.ALL_GROUPS` (part `math`), above the probes, so that no other group's rung reads `SC46` on a scan it raised it. The harness still copes with a PLC in STOP (a case that writes `SC50`, the STOP command): in-process, `run()` stops stepping a PLC that is in STOP (`step()` would put it back in RUN) and calls `PLC.start()` before the next reset; the `SimServer` does not scan a PLC in STOP and keeps serving Modbus. The seven retired `stop_*` groups keep their manifest blocks (DS2901..DS3040), never reused.

## 8-step protocol

In-process (`run(group)`; a plain case list also works), twice on one fixed-step `PLC`:

1. Patch every slot to zero. A group's cases run inside its `Conf_<Group>` subroutine, called unconditionally, as on the wire.
2. -- (no case stages inputs; the reset rung initializes it).
3. Put a PLC that a case left in STOP back in RUN (`PLC.start()`), then scan until every slot reads `Ready = 1`, up to 10 s of scans. A case that never does is judged a failure and not fired. After the first reset, snapshot the state; after the second, compare with it (the leak check).
4. Patch `Cmd = 1` on every ready slot.
5. Run `max(case.scans)` scans, or fewer if a case put the PLC in STOP (a PLC in STOP does not scan; the next reset puts it back in RUN).
6. Read every slot from `current_state`.
7. Compare to `expect`. Verify `Fired` went up. Both runs must pass and the reset must leave no state behind (a `pending` case: no run may meet `expect`; see "Pending and probes" in `AGENTS.md`). A case that wrote a timed-out code to `Fired` fails (see "Timer-paced tests" in `AGENTS.md`).
8. Report.

Over Modbus (`run_modbus(build, endpoint, groups=None)`), every step is a register read or write, and only the selected groups' registers are touched:

0. Read `DS1` until it is nonzero (timeout -> `ConformanceError`, "program is not running"). Read `SC11`; if the PLC is in STOP, raise `ConformanceError` ("put the PLC in RUN"). If `DS1` is not this build's layout hash, raise `BuildMismatchError` ("Export the project again and load it") before writing anything. Then read each selected group's hash register. A group whose hash does not match is **stale**: its cases come back with `stale=True` and the note `Conf_Math is stale. Copy this build's Conf_Math to CLICK and write it to the PLC. DS301 reads ..., and this build writes ....`, its registers are not written, and the other groups carry on.
1. Write 0 to `DS2`. Zero the used slots of every live group (one block write per group, chunked at 100 registers). `Cmd` is the first register of each slot, so it is never left at 1 after its `Fired` is cleared.
2. -- (no case stages inputs; each case's reset rung initializes it while `Cmd = 0`).
3. Read SD9, then wait until it has moved on two scans. Then poll until every slot reads `Cmd = 0`, `Fired = 0` and `Ready = 1`, or until the timeout. A slot that never does is judged a failure with the note `reset did not complete within 10 s, SD9 moved 2 scans: {'Cmd': .., 'Fired': .., 'Ready': ..}` and is not fired; the other cases carry on. A dropped zeroing write shows up here too (`Cmd` still 1). The raw-Modbus probes (`test_modbus_raw.py`) wait the same way after their reset writes.
4. Write `Cmd = 1` to every ready slot, one single-register write per slot. A block write would rewrite a slot's other registers after its case might already have fired (the sim applies each register as a patch on the next scan, so one request can span scans).
5. Poll every 20 ms until every `Fired != 0`, or until the timeout (default 10 s; longer if a case's `fires_within` says so). A case that never fires is judged a failure, not raised. Then sleep the settle time, `max(case.scans)` scans of 10 ms, leaving out a case with `fires_within`, which has nothing left to settle.
6. Read every slot (and every system bit a case's `expect_system` names), wait `max(100 ms, settle)`, read them again. Read `DS2`.
7. On a real PLC a longest scan past the build's limit voids the run (`ScanTimeError`) before any case is judged. A case passes only if it fired and **both** reads meet `expect`. If one read passes and the other does not, the result's `note` says "unstable" with both reads. On a local target a `pending` case passes as `XFAIL` only if neither read meets `expect`.
8. Report. `assert_all_passed` lists stale groups (`STALE: ...`, once per group) and failures; in-process-only skips do not fail. `format_report` gives the per-case lines.

## Pacing over the wire

Over Modbus nothing counts scans, so waits are wall clock: "Fired, then settle, then two reads". `case.scans` becomes settle time at the nominal 10 ms scan. The double read is the stability check: a value still moving when the harness reads fails loudly instead of passing by luck.

The local sim (`SimServer`) is `ClickDataProvider` behind `pyclickplc.server.ClickServer` on a free localhost port, serving a `PLC(realtime=True)` that free-runs on its own thread at one scan per 10 ms of wall clock (late scans are not burst to catch up). Timers therefore see wall-clock time, as on a CLICK, with one exception: a scan advances them by at most `MAX_SCAN_DT_S` (40 ms; `SimServer(max_scan_dt=None)` lifts it). With the whole suite loaded the sim scans every 30-40 ms, and on a busy machine the scan thread stalls 70-190 ms now and then; let through, a stall becomes a scan no CLICK has (they take milliseconds), steps over a case's 80-100 ms windows, and fails cases that are right (the O4 flasher did, about one run in five). Capped, PLC time lags wall time by what the stall took beyond 40 ms, which the harness never sees: it waits on `Fired`, not on the clock. The P1AM-200 target has no cap: its generated code times itself. Modbus reads and writes take the same lock as the scan, and each write becomes a `patch()` applied at the start of the next scan. A scan exception stops the sim and fails the run.

The default 10 s timeout is far above what the sim needs (a debounce coil's 1 s off side is the longest reset, and no case runs past 1 s); it is sized for a real CLICK on a busy network.

## Scan-time limit

Each part's cases assume that no scan takes longer than the part's limit, `suite.scan_limit_ms(part)`. The limit is 50 ms unless `suite.PART_SCAN_LIMITS_MS` names the part. `boot` takes 3000 ms for the loops of `for_wide`. `fixed_scan` takes 150 ms, its 100 ms fixed scan and a margin. `follow2_for` takes 2000 ms, since `for_signed` made a scan of 1287 ms on a CLICK. `make conformance-export` prints the limit beside the layout hash.

Main keeps the longest SD10 (scan time) in `DS2`. The harness writes 0 to `DS2` before it zeroes the slots and reads it after its last read. On a real PLC a scan longer than the limit voids the run. `run_modbus` then raises `ScanTimeError` and judges no Result:

```
Run void: part coils assumes scans of at most 50 ms, but the longest scan while its cases
ran took 61 ms. No Result was judged. Find what made the scan long. A For loop that runs
more times than its case expects is one cause. If the part needs longer scans, raise its
limit in tests/conformance/suite.py.
```

On pyrung's own targets a slow host makes long scans, so the run is not void. The run prints a line such as `longest scan 61 ms passed the 50 ms limit of part coils` and adds it to the note of every failed case. `run_modbus` treats a run with no endpoint as local. Pass `local=True` for a local target on an endpoint of its own. In-process, `run(cases, scan_limit_ms=...)` does the same with `DT`.

SD12 (the CLICK's longest scan) would need no rung, but it does not fit. It counts the scans before the run too, and the harness cannot clear it. The P1AM-200 code does not keep it either. The soft PLC's SD10 is the capped scan time (at most 40 ms). The P1AM-200 code reports the time its scan really took.

`test_raw_requests` (part `modbus_raw`) runs its own session. It neither clears nor reads `DS2`, since none of its readings depends on how long a scan takes.

## The P1AM-200 target

`CircuitPySim` (`src/pyrung/conformance/_circuitpy.py`) stands where `SimServer` does, but serves the program's generated P1AM-200 code instead of pyrung's engine: `generate(build)` runs `generate_circuitpy()` on the suite with a Modbus server, and `src/pyrung/circuitpy/host.py` runs the resulting `code.py` unchanged in a child Python (`python -I host.py DIR --port N`), with stand-ins for the board: `board`, `digitalio`, `busio`, `P1AM` (every module reads 0), no SD card (retentive memory starts fresh), the RUN/STOP switch in RUN, and the WIZnet socket pool played by ordinary TCP sockets. The generated scan loop, wall-clock timers and Modbus server all run as they would on the board; the harness talks to it exactly as to a CLICK. A child that dies (an exception in a scan) fails the run with its output.

The generated server serves only what the TagMap maps and what rungs use, so every register the harness reads or zeroes must be mapped; that is why slot spares are. Each `run_modbus()` without an endpoint starts a fresh child, as the sim starts a fresh PLC.

What this target cannot see is what only the board does: REAL math in single precision, the CircuitPython language subset, scan timing and memory. The whole suite also makes a 2 MB `code.py`, far too big for the board, so loading it on a real P1AM will take one build per group.
