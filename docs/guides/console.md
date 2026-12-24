# Console

The Console takes typed commands to run the PLC, force tags, ask why something happened, and record what you did. You can type at it in three places.

- The Simulator console in ClickNick.
- The Console in the [VS Code debugger](dap-vscode.md).
- `pyrung live` in a terminal, covered [below](#pyrung-live).

Type `help` to print the list below. All three take these commands, with these differences:

- ClickNick and `pyrung live` chain commands with `;` and stop at the first error. VS Code sends the whole line as one command.
- ClickNick doesn't support `autoreload` or `replay` yet.
- In ClickNick, send `reload` on its own. ClickNick writes the program to the Simulator (a RUN Time Edit in RUN) and carries forces and links to the new program.
- ClickNick refuses commands while it writes a program.

## Command reference

<!-- dap-console-help:start -->
```text
execution:
  autoreload [off]
  continue
  mode [run|stop] [<json>]                              (PLC RUN/STOP mode)
  pause
  reload [<json>]
  rtc [YYYY-MM-DD] [HH:MM[:SS]]                         (the PLC's date and time)
  run <N | duration> | run until <expression> within <N | duration>
  speed [N|max]                                         (1 = real time; 0 or max = unpaced)
  step [N]
  stop                                                  (ends a running run, step, how or replay)

data:
  bounds [clear]                                        (runtime constraint log)
  clear_forces
  force <tag> <value>
  get <tag> [tag2 ...]
  link <feedback> <[~]enable[:trigger]> key=value ...   (bench wiring)
  links [bench on|off | enable <tag> | disable <tag>]
  monitor <tag>
  patch <tag> <value> [<tag> <value> ...]
  restore <tag>                                         (drop a bench change)
  unforce <tag>
  unlink <tag>                                          (cut on the bench)
  unmonitor <tag>

analysis:
  check [RULE_OR_CATEGORY ...]

  dataview <text | i: | p: | t: | upstream:tag>
  downstream <tag>
  upstream <tag>
  structures

  cause <tag>[@scan|:value]
  effect <tag>[@scan|:value]
  recovers <tag>
  why <tag> [tag2 ...][@scan]
  how <expression>[, <expression>...] [avoid <expression>[, <expression>...]]  (runs planner)

  simplified [tag]

capture:
  assert <tag> == <value>
  harness <install|remove|status>                       needs physical+link=
  record <action> | record stop | record save [file]
  replay <filepath> [--harness current|recorded|off]
  scan_times <seconds> [<seconds> ...]                  (how long the next scans take)

other:
  help
```
<!-- dap-console-help:end -->

You can end any line with a comment, as in `step 5  # warm up`. Put quotes around a `#` that is a value, as in `patch Sep "#"`.

## Values, forces, patches, and bounds

```text
get Button Counter        # read one or more current values
force Button true          # persistent override, held across scans
unforce Button             # remove a force
clear_forces               # remove all forces
patch Button true          # one-shot input, consumed after one scan
patch Button true Speed 5  # both tags change in the same scan
patch Sep " " Button true  # put quotes around a value that is or holds a space
force "Start PB" true      # put quotes around a tag name that holds a space
bounds                     # review runtime min/max/choices violations
bounds clear               # clear the accumulated violation log
```

Every command that names a tag accepts the name in double or single quotes. That includes `assert`, `how`, `run until` and breakpoint conditions. Put `@scan`, `:value` and `~` outside the quotes, as in `cause "Start PB"@5` and `link "Motor Aux" ~"Start PB"`. A recording writes a tag name that holds a space in quotes.

`patch` skips a tag that the program doesn't have, and a tag that no rung uses. It applies the rest, and its reply names each tag it skipped. If it would skip every tag in the line, it is an error. Any other error refuses the whole line, and nothing changes. A value that a tag cannot hold is one such error. Two names for one tag, such as `X001` and the tag mapped to it, are another.

`unforce` on a tag that has no force does nothing, and it is not an error. Neither is `unmonitor` on a tag with no monitor.

### Forces that wait for a rung

```text
force C2 true
No rung uses Spare (C2), so the force waits. It applies at the first reload where a rung uses C2.
```

You can force an address or a tag that no rung uses yet. The force waits, and the PLC holds nothing there. When a `reload` brings in a rung that uses the address, the force applies. A slot that a rung reads through a range counts as used. For example, `pack_bits(x.select(3, 10), ds[1])` uses X005.

The Variables view lists a waiting force in its Forces scope as `C2 (waits for a rung)`. `unforce` and `clear_forces` remove waiting forces too. A Modbus write to the address of a waiting force changes the value, because the PLC holds no force there.

A name that is neither a tag nor a CLICK address is still an error, and nothing waits.

Going from STOP to RUN clears the forces, and it drops the waiting forces too. With `keepForcesOnRun` set, the waiting forces keep waiting. Starting a debug session also drops them.

## Stepping and running

```text
step                       # advance one scan
step 5                     # advance 5 scans
run 100                    # run 100 scans
run 500ms                  # run for 500ms of sim time
run 2 s                    # run for 2 seconds (split unit ok)
continue                   # run continuously (background)
pause                      # stop a running continue at the end of its scan
```

`step`, `run` and `pause` finish the scan in progress before they stop. A CLICK does the same. `step` and `run` process breakpoints and logpoints during execution. If a breakpoint fires, the command stops early and reports it. Duration parsing accepts `ms`, `s`, `m`, `min`, `h`, and `d`, including compact compound durations such as `1h30min`.

```text
run until Done within 500          # stop on the first scan that ends with Done on
run until Count >= 10 within 2 s   # a Watch expression, given at most 2 s
run until State == HELD within 50  # a choice label stands for its value
```

`run until` runs whole scans until its condition holds. It runs no scan if the condition already holds. Write the condition as you would in a Watch. Past the limit, `run until` fails with an error that names the condition and how many scans it ran. A replay stops at that line.

The `within` limit is required. Give it room, because the scan count to a step in a sequence can change when the program does.

`mode` and `speed` set the PLC mode and the pacing. Each prints the current setting when given no argument. `mode run` and `mode stop` pause a running `continue` first.

```text
mode stop                  # put the PLC in STOP
mode run                   # back to RUN
speed 2                    # run Continue at twice real time
speed max                  # unpaced (same as speed 0)
```

`mode run` and `mode stop` also take forces and patches as one JSON object. The mode changes first, and then the forces and patches apply, before any scan runs. A patch in the line replaces one that already waits for the same tag:

```text
mode run {"forces": {"X001": true}, "patches": {"DS1": 5}}
```

`forces` and `patches` are both optional. Inside them, each key is a tag name or a CLICK address. The console refuses the whole line in these cases, and the mode, the forces and the patches stay as they were:

- A force names a tag that the program doesn't have.
- A force or a patch names a read-only tag.
- A value doesn't fit its tag.
- Every patch names a tag that the program doesn't have or that no rung uses.

A force on a tag that no rung uses [waits](#forces-that-wait-for-a-rung). A patch on a tag that the program doesn't have, or that no rung uses, is skipped and named in the reply. The other patches still apply. A line whose JSON doesn't parse shows the usage and changes nothing. A running `continue` keeps running.

### The PLC's clock

```text
rtc                        # show the PLC's date and time
rtc 17:59:50               # set the time and keep the date (17:59 means 17:59:00)
rtc 2026-12-31             # set the date and keep the time
rtc 2026-12-31 23:59:50    # set both
```

Use `rtc` to test a shift change or midnight without waiting for it. Each form answers with the full date and time, such as `Clock: 2026-12-31 23:59:50`. It works in RUN, in STOP and while `continue` runs.

The next scan reads the new time in the `rtc.*` tags. The clock moves only when scans run, so it stands still in STOP. It keeps its time when the PLC goes back to RUN.

A date or time that doesn't exist, such as `2026-02-30`, is an error, and the clock stays as it was.

### A rung that stops the PLC

```text
> run 200
Ran 51 scan(s), now at scan 51 (PLC in STOP)
```

A rung puts the PLC in STOP by turning on SC50 (`system.sys.cmd_mode_stop`). `step`, `run`, `continue` and the VS Code step buttons end at the scan in which the PLC enters STOP. A `run until` fails if its condition is still false at that scan.

The next command that runs scans restarts the PLC, as `mode run` does. The restart resets the non-retentive tags. It also clears the forces, unless `keepForcesOnRun` is set. To set a force for the first scan, type `mode run` first. A `patch` that you type in STOP waits for the first scan, and that scan applies it.

## Why, cause, effect, and how

These four answer "what happened" and "how do I make it happen". The [Cause & Effect](analysis-causal.md) and [Diagnosis](analysis-diagnosis.md) guides cover the same questions from Python.

```text
cause Light                # what differed in the scan that last changed Light?
cause Light@5              # what differed in scan 5, which changed Light?
cause Light:true           # how could Light reach true? (projected)
effect Button              # what did Button's last change cause?
effect Button:false        # what would happen if Button changed from false to true?
recovers Light             # can Light return to its resting value?
why Light Button           # show the rungs that write these tags, with live values
why Light Button@5         # show them as they ran in scan 5
how Running                # find a verified input-change sequence
how State == HELD avoid State == FAULTED
how Burner avoid ProdMode, MaintFault
```

`cause` compares the scan that changed the tag with the scan before. Below a rung, it prints the line to type next for a value that did not change, as in `same in scan 4: Motor (cause Motor@2)`. If the tag did not change, the reply says so. See [What changed?](analysis-causal.md#recorded-cause-what-changed).

`cause` and `effect` read the scan history. `@scan` picks a scan and `:value` asks about a projected change instead of a past one. `why` shows the values that the rungs read in one scan, so it also works on a fresh session. Without `@scan`, `why` shows the last scan. One `@scan` counts for all the tags of the question. If a tag of the answer changed, the last line of `why` names what to type next, such as `cause Motor@2`. The tags that you asked about come first.

`how` takes one or more comma-separated targets that must all hold at the end of the path. The optional `avoid` clause lists conditions the path must never pass through. Each is avoided on its own. The planner prints progress as it works.

To end a long `how`, `run`, `step` or `replay`, type `stop` or `cancel` in the Console, or run `pyrung live stop` from another terminal. The stop ends the command whichever place sent it. A `replay` ends after the line that the stop reached. If nothing runs, `stop` answers `Nothing running.`

## Program inspection

```text
check                      # run every static ladder check
check COIL TAG             # select rules or categories
structures                 # list UDTs and named arrays
```

## DataView queries

```text
dataview Motor             # tags containing "Motor"
dataview i:                # all input tags
dataview p:Motor           # pivots containing "Motor"
dataview upstream:Light    # upstream dependencies of Light
dataview downstream:Button # downstream effects of Button
upstream Light             # shorthand for dataview upstream:Light
downstream Button          # shorthand for dataview downstream:Button
```

The query language supports role prefixes (`i:` inputs, `p:` pivots, `t:` terminals, `x:` isolated) and slice prefixes (`upstream:`, `downstream:`). Multiple tokens are applied left to right.

## Simplified form

```text
simplified                 # show all terminals' simplified Boolean forms
simplified MotorOut        # show one terminal, resolved to inputs
```

## Monitors

```text
monitor Button             # watch Button for value changes
unmonitor Button           # stop watching
```

## Session capture

Record console commands into a file that `replay` and [pytest](testing.md#recordings-as-tests) can run.

```text
record start_machine       # begin recording action "start_machine"
patch Start true
run until Running within 2 s
assert Running == true
record save                # stop, and write start_machine.rec next to the program
```

`record save` writes `<action>.rec` in the program's folder. Give it a file name to write somewhere else, as in `record save tests/start.rec`. In `record save` and `replay`, a relative path starts at the program's folder. `record stop` ends the recording and prints it without saving it. A `record save` after that saves it.

`record save` replaces a file that is already there, and says so. If the file is in git, git still has the old version.

A recording is a text file with one command per line, under a header of `#` lines:

```text
# action: start_machine
# program: logic.py
# program sha256: 5f2c0e...
# pyrung: 0.17.0
# scan time: 0.01 s
# harness: on
# rtc: 2026-12-17T09:30:00.250000
# keep forces on run: off
mode run
clear_forces
start: patch Speed 50 "Fill Level" 12.5
force Stop false
patch Start true
run until Running within 2 s
assert Running == true
```

The `program` line names the program file, relative to the recording's folder. Replay reads the `scan time`, `harness`, `rtc` and `keep forces on run` lines. The other lines are there for a person reading the file.

The `rtc` line holds the PLC's clock when the recording started. Replay sets the clock to it before the first command, so `rtc.*` tags read the same values scan for scan. A recording without an `rtc` line leaves the clock alone.

The `keep forces on run` line says whether the PLC kept its forces when it entered RUN. Replay sets the PLC the same way.

A replay runs the same scans that the session ran, scan for scan. The recording writes these lines for you:

```text
run 40                     # the scans that ran between two commands
modbus: patch Level 21     # a write from a Modbus client
force Stop true            # a Force from VS Code or ClickNick
scan_times 0.0102 0.0097   # how long the next scans take
```

- Scans can run between two commands without a command of yours. You might press Continue or Step in VS Code, or the PLC might run in RUN mode. The recording writes those scans as a `run N` line.
- A `run N` line ends at the scan in which a rung puts the PLC in STOP. The recording writes the scans after the restart as another `run N` line. It writes no `mode stop` line, because the same rung stops the PLC in the replay.
- You can pause inside the first scan after such a restart and type a command there. The recording then writes `mode run` before your command, so that the replay restarts the PLC first. If you stop the recording there without typing a command, it ends in `mode run`.
- A `step` or `run` that you type stays as you typed it, unless its replay could run a different number of scans. Then the recording writes a `run N` in its place. These cases do that:
    - A breakpoint or `stop` ended the command early.
    - The harness changed an input during the command.
    - A Modbus write waited for one of the command's scans.
    - The command was a `run` for a time, and the PLC takes its scan time from the clock.
- A write from a Modbus client becomes a `modbus: patch` line at the scan that read it. While Continue runs, the scan in progress has already read its inputs. So the write waits for the next scan, and the line goes there.
- A Modbus write to a forced tag changes nothing, and it changes nothing in the replay either.
- VS Code and ClickNick make a Force, a write, a mode change or a speed change by sending a console command. The recording writes that command as they sent it.
- A `mode stop` line, with or without JSON, goes where the PLC entered STOP. A STOP asked for while Continue runs waits until the scans pause. A Modbus write to SC50 asks for STOP too.
- A PLC with a realtime scan time takes each scan's time from the clock. The recording writes `scan_times` lines before the scans, with the seconds that each scan took. The replay gives each scan the same time, so timers and timestamps match scan for scan.
- A scan at a fixed scan time can take another time too. Type `scan_times 0.5 0.25` and the next two scans take 0.5 s and 0.25 s. The recording writes `scan_times` lines for those scans as well.

You can't run `replay` while you record, or fork from the history panel. Run `record stop` first.

```text
replay start_machine.rec                      # the harness as it was recorded
replay start_machine.rec --harness current    # the current program's harness
replay start_machine.rec --harness recorded   # the harness inputs the file holds
replay start_machine.rec --harness off        # no harness
```

Replay runs each command in order. It stops at a breakpoint, or at the first command that fails, and reports that line. Without `--harness`, a recording made with the harness off replays with no harness. Any other recording replays with the current program's harness. `current` skips the harness inputs in the file. `recorded` removes the program's harness and applies the inputs from the file.

Replaying a recording made with the harness off removes the session's harness. The harness stays off after the replay. Add `--harness current` to keep it.

A PLC that hasn't run a scan yet takes the recording's scan time. A PLC that has already scanned keeps its own scan time, and replay prints a note.

### Where a replay starts

`record` writes the session's state as the recording's first lines. They set the mode, the forces and the bench links, and one `start: patch` line holds every tag that differs from its power-on value. Replay writes those values into memory before the first scan.

Some state can't be restored, such as edge detection and timer remainders. `record save` names it in the last line of its answer.

A `replay` in the Console runs on the session you have. It first drops the patches that wait there, and its reply names their tags. A tag that isn't in the `start: patch` line keeps its value. Replay right after a launch when you need the recording's exact start.

Some files have no `keep forces on run` line, such as a recording from 0.27.0 or earlier. For those, `replay` drops the waiting patches only if the PLC is in STOP. In RUN, the first scan of the replay applies them.

### Checks

```text
assert Light == true       # fails unless Light is on
assert Temp == 72.5        # a Real within one part in a million passes
assert State == HELD       # a choice label stands for its value
```

`assert` compares one tag with one value. A failed `assert` is an error that reports the value it found. A replay stops at that line. A tag the program doesn't have is an error too. So is a word that isn't one of the tag's choice labels.

`assert` reads the value that `get` shows. That is the last committed scan, with the queued patches and the forces over it. It counts a system tag such as `sys.scan_counter` too. After a `next` into the middle of a scan, `assert` doesn't see what that scan's rungs have written so far. A replay runs a recorded `assert` between scans, where no paused scan exists.

## Autoharness

If your program uses [Physical annotations](physical-harness.md) with `physical=` and `link=` declarations, the adapter installs the autoharness automatically at launch. A banner appears in the Console:

```text
Harness: 3 feedback loop(s) (2 delay, 1 ramp); `harness status` for details
```

A force still wins over the harness. Force a feedback tag to hold it whatever the harness computes.

```text
harness status             # show couplings, pending patches, active state
harness remove             # disable the harness for this session
harness install            # re-install after removal
```

## Bench links

Bench links change the feedback wiring for this session without editing the program. You can add a link, replace one the program declares, or cut one to simulate a failed sensor or a stuck contactor. They take the same keys as a link in a nickname comment. Tags may be names or CLICK addresses:

```text
link X002 Y001 on_delay=2s off_delay=500ms     # Y001 drives X002 after 2 s, drops 500 ms after
link DF5 Y003 ramp_on=0.8 ramp_off=-0.05       # analog feedback
link Sorted State:2 on_delay=1s                # value trigger
unlink X002        # cut the program's link (X002 is a free input), or remove a bench link
restore X002       # drop the bench change (back to what the program declares)
links              # list program and bench links
links bench off    # set every bench change aside (`links bench on` brings them back)
links disable X002 # set one aside (`links enable X002` brings it back)
```

A link added while its enable is already on starts its on-delay from zero, so the feedback follows only after the on-delay.

A link or cut on a tag that no rung uses yet waits for a rung:

```text
> link C2 Y001 on_delay=0ms
No rung uses Spare (C2), so the bench link on Spare waits for a rung. It applies at the first reload where rungs use both of its ends.
> links
Bench wiring: on
  bench    Y001 -> Spare  on_delay=0ms (waits for a rung: feedback)
```

The first reload whose program has rungs that use both ends applies the link. `unlink` and `restore` remove a waiting link. A name that is neither a tag nor a CLICK address is refused, and nothing waits. A link that could never run is refused at once, even on a tag that no rung uses yet. One example is `ramp_on` on a `Bool` feedback.

Bench links live in the debug session, not the runner, so `reload` keeps them. A recording captures the link verbs, and replay runs them only with `--harness current`.

## pyrung live

Attach to a running debug session from another terminal or process.

When the DAP adapter launches, it starts a TCP server on localhost and writes the port to a session file. The session name defaults to the program filename stem (`logic.py` → `logic`). In VS Code, you can set it in the launch configuration instead:

```json
{
  "type": "pyrung",
  "request": "launch",
  "program": "${file}",
  "session": "my_session"
}
```

### CLI usage

```text
pyrung live                                # list active sessions
pyrung live step 5                         # works when only one session is active
pyrung live -s my_session step 5           # explicit session when multiple are running
pyrung live "force Button true; step 5; cause Light"  # chain commands with ;
pyrung live -h                             # show all available commands
```

Commands chained with `;` run in order over one connection and halt on the first error. The exit code is 0 on success and 1 on error.

Your shell removes the quotes around each argument. For a tag name that holds a space, or a value that is a `#`, pass the whole line as one argument, with single quotes inside it:

```text
pyrung live "force 'Start PB' true"
```

This form works in bash, PowerShell and `cmd.exe`.

### Python library

```python
from pyrung.live import send_command, list_sessions

sessions = list_sessions()          # ["logic", "pump_test"]
ok, text = send_command("logic", "step 5")
print(text)                         # "Stepped 5 scan(s), now at scan 10"
```

### Pair commissioning

One person drives VS Code (breakpoints, Data View, Graph View). Another person runs `pyrung live` from a terminal. Both work on the same PLC state. The live client can do everything the Console can, including forces, patches, causal queries and recording. Stepping from either side advances the same scan counter.

## Reload

`reload` re-executes the program file and keeps PLC state. Tags, memory, timer accumulators, counter values and forces all carry over. History clears. This is the same experience as downloading a new program to a running PLC.

```text
reload                         # from the Console
pyrung live reload             # from another terminal
```

Scan ID and timestamp continue from where they were. Debug registrations (breakpoints, monitors) are cleared since rung indices may have shifted.

A reload keeps the PLC mode, so a reload in STOP stays in STOP. A reload sent while `continue` runs pauses it first.

Forces and bench links follow the tag name. A reload names each force and bench link whose tag moved to another CLICK address, and each one it dropped:

```text
The force on A moved from C1 to C5.
Dropped the force on B because the new program cannot force B.
```

A force whose tag no rung uses after the reload waits at the tag's old address. Without a TagMap, it waits under the tag's name. A reload also applies each waiting force that a rung now uses:

```text
No rung uses Start now, so its force waits at X001.
The waiting force on C2 now holds Spare.
The force on C5 still waits for a rung.
```

If a waiting force would hold a tag that another force already holds, the reload drops the waiting force.

A bench link waits the same way when the new program has no rung that uses its feedback or its enable. A later reload that brings the rung back applies it:

```text
> reload
Reloaded at scan 0 (3 tag(s))
No rung uses Spare (C2), so the bench link on Spare waits for a rung.
> reload
Reloaded at scan 0 (5 tag(s))
Harness: 1 feedback loop(s) (1 delay); `harness status` for details
1 bench change(s) to the wiring; `links` for details
The waiting bench change on C2 now runs on Spare.
```

A waiting link applies to the tag at its address. If a reload gives that address a new name, the link runs on the new tag.

A patch that waits for the next scan stays queued through a reload, in RUN and in STOP. The first scan after the reload applies it. If the tag has a new name at the same address, the patch goes to the new name. The reload drops a patch whose tag is gone or has another type, or that the new program refuses. It names each patch that it moved or dropped:

```text
Moved the patch on Recipe to Batch at DS1.
Dropped the patch on Start because no rung of the new program uses Start.
```

A client that knows where each tag went, such as ClickNick, can send a plan as one JSON argument. The plan says where each force and bench link goes:

```text
reload {"forces": {"Fill": "FillValve"}}
```

This plan moves the force on `Fill` to `FillValve`. A force or bench link that the plan leaves out follows its tag name. A line whose JSON doesn't parse shows the usage and reloads nothing.

`autoreload` does the same on every file save. See [Auto-reload](dap-vscode.md#auto-reload-on-file-save) for how it watches.

### Tag type changes

If a tag changes type between reloads (e.g. `Bool('X')` becomes `Int('X')`), the old value is dropped and the tag gets its new default, with a warning.

New tags added to the program get their defaults. Removed tags become harmless orphans in state.

### Reload errors

If the program file has a syntax error or the runner can't be discovered, the reload aborts and the old runner stays active. Fix the file and reload again.
