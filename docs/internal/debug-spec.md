# Core Debug - Specification

> **Status:** Draft specification (milestone 11 scope)
> **Depends on:** `docs/getting-started/concepts.md`, `docs/instructions/`

---

## Implementation Plan

The debug API is built incrementally, with each phase motivated by a real consumer.

### Phase 1 — Force

Foundation for all debugging. Enables manual override of tag values during scan execution.

### Phase 2 — Source Location Capture + VS Code DAP Integration

During the DSL build phase (`rung`, `rise()`, `out()`, operators, builder-style APIs), capture source metadata at the user callsite. A shared helper walks stack frames so metadata resolves to user DSL lines, not framework internals.

Captured metadata:

- `source_file: str | None`
- `source_line: int | None`
- `end_line: int | None` (for block contexts such as `rung`, `branch`, `forloop`; best-effort via AST `end_lineno`)

Build a VS Code extension using the Debug Adapter Protocol (DAP):

- `step()` maps to DAP step
- `scan_steps()` provides rung-boundary stepping for adapter internals
- Tag table maps to DAP variables panel
- Force commands map to debug console
- Inline decorations show live rung power state (green/grey) and evaluated condition/instruction values as annotations on the original source

This gives users a live, annotated view of their DSL code during scan execution, with no separate GUI required.

### Phase 3 — Debug APIs (driven by editor needs)

Build the rest of the debug API incrementally as each feature has a visible payoff in the editor:

- **History / time travel** → timeline slider, step backward
- **Breakpoints / snapshot labels** → gutter breakpoints, labeled snapshots
- **Monitors** → watch panel integration
- **rung inspection** → detailed per-rung trace with condition/instruction evaluation results
- **Diff** → scan-to-scan change view
- **Fork** → branch-and-explore from historical state

Each engine feature is designed with the editor as its primary consumer, ensuring the API maps cleanly to how the extension needs to present it.

---

## Scope

Debugging and inspection APIs on top of `PLC`:

- force (Click "override")
- source location capture for DSL elements
- VS Code extension via Debug Adapter Protocol
- breakpoints and snapshot labels
- monitors
- history and playhead navigation
- rung inspection
- diff and fork

---

## Terminology

- API term is **force**.
- In Click UI/docs this corresponds to **override (OVR)**.

---

## Public API

```python
# force
runner.add_force(tag, value)
runner.remove_force(tag)
runner.clear_forces()
with runner.force({tag_or_name: value, ...}):
    ...

# breakpoints
runner.when(condition).pause()
runner.when(condition).snapshot("label")
runner.when_fn(predicate).pause()
runner.when_fn(predicate).snapshot("label")

# monitors
runner.monitor(tag, callback)

# history
runner.history.at(scan_id)
runner.history.range(start_scan_id, end_scan_id)
runner.history.latest(n)
runner.history.previous_transition(tag, to=value, at_or_before=scan_id)
runner.history.find(label)
runner.history.find_all(label)

# time travel
runner.seek(scan_id)
runner.rewind(seconds)
runner.playhead

# inspection / diff / fork
runner.debug.rung_trace(rung_id)
runner.debug.last_event()
runner.diff(scan_a, scan_b)
runner.fork_from(scan_id)
```

`tag` accepts `str` or `Tag`.

---

## Source Location Capture

During the DSL build phase, each `rung`, condition, and instruction captures its source file and line number. This enables mapping from internal engine objects back to user code for editor integration.

```python
from pyrung.core._source import _capture_source, _capture_with_end_line

class rung:
    def __init__(self, *conditions):
        self.source_file, self.source_line = _capture_source(depth=2)

    def __exit__(self, *_):
        self.end_line = _capture_with_end_line(
            self.source_file,
            self.source_line,
            context_name="rung",
        )
```

Conditions (`rise()`, `fall()`, `Or()`, `And()`, tag/expression comparisons) and instruction emitters (`out()`, `latch()`, `copy()`, `search()`, `call()`, etc.) capture source at construction time.

Builder flows also preserve original callsite metadata:

- `shift(...).clock(...).reset(...)`
- `count_up(...).reset(...)` / `count_down(...).reset(...)`
- `on_delay(...).reset(...)` / `off_delay(...)`
- `forloop(...)` capture block + emitted `ForLoopInstruction`
- `branch(...)` capture nested rung metadata

After a scan, trace data maps back to source:

```python
{
    "rung_0": {
        "line": 5, "end_line": 6, "powered": True,
        "conditions": [
            {"line": 5, "expr": "rise('start_button')", "value": True}
        ],
        "instructions": [
            {"line": 6, "expr": "out('motor_running')", "value": True}
        ]
    }
}
```

### Dynamic rung generation

If rungs are built in a loop, multiple rung objects may share source lines. The mapping is best-effort in this case; explicit DSL declarations maintain a clean one-to-one mapping.

---

## VS Code Extension

The extension uses the Debug Adapter Protocol (DAP) to expose PLC debugging in VS Code.

### DAP mapping

| PLC concept | VS Code / DAP feature |
|---|---|
| `step()` | Step button |
| `scan_steps()` | rung-boundary stepping internals |
| `run()` / `run_until()` | Continue |
| Tag table | Variables panel |
| `add_force()` / `remove_force()` | Debug console commands |
| `when().pause()` | Breakpoints (gutter) |
| Scan history | Call stack / timeline |
| `rung_trace()` + `last_event()` | Inline decorations (unified core source) |

Minimum source contract expected by adapter:

- Use `source_file + source_line` as required mapping keys.
- Treat `end_line` as optional enhancement for range decorations.
- Handle `None` source metadata defensively (generated/dynamic code paths).
- Keep path normalization in the adapter (filesystem case/sep differences).
- Breakpoints set on instruction lines map to containing top-level rung boundaries in v1.

### Inline decorations

After each scan, the extension reads trace data and applies decorations to the source file:

- **Green highlight**: powered rungs
- **Grey highlight**: unpowered rungs
- **Inline annotations**: evaluated condition and instruction values as faded text
- **Red inline text**: the condition that caused an unpowered rung

Each instruction solves the path from the rail to it, and the trace follows that:

- A branch's contacts are evaluated when the step reaches the branch, against the writes of the instructions above it. Until then its region reads `disabled_local` with its conditions skipped (under an unpowered parent, `disabled_parent`, final from the rung's first step).
- Every branch under a powered parent gets a `branch` step, powered or not, so its final region is in some event. Branch steps are not stop points for `next`/`stepIn`.
- A box's pins are traced as the box read them, at box entry.
- The whole-program trace is built from the last committed scan (Continue and scan frames). For each region of a rung's first event, it takes the region from the last event that carries it. Each branch therefore shows its solved state.
- A rung that an `end_early()` skipped has no event in that scan. It gets no highlight and no condition text.
- The trace matches regions by their place in the rung's tree. Each step carries its own place as `branch_path`. The trace does not match by source span, because branches built by one helper share a span.
- The trace includes nested branches, including those under an unpowered branch. It skips steps of a called subroutine or a loop body.
- `pyrungTrace` sends the debugger's current event (`runner.debug.last_event()`) as it stands.

### Architecture

The extension consists of:

- A **Debug Adapter** (Python or TypeScript) that wraps PLC over stdin/stdout or socket
- A **decoration provider** that maps rung trace data to source line highlights
- A small **protocol** between the adapter and the runner for trace and state queries

DAP is an open protocol, so the debug adapter also works with Neovim, Emacs, and JetBrains with minimal changes.

Incremental note (Phase 3, 2026-02-21):

- The adapter emits `pyrungTrace` with:
  - `traceSource` (`"live"` or `"inspect"`)
  - `scanId`
  - `rungId`
- Trace emission uses a unified core model through `runner.debug.last_event()`:
  - `"live"` when the returned event is from in-flight debug scan context
  - `"inspect"` when the returned event is from committed retained debug scan context
- Coverage remains intentionally debug-path-only (`scan_steps_debug()` and DAP stepping paths).

### Trace event

The adapter emits `pyrungTrace` after each stop with the current step and region evaluation details used by decorations.

The debugger stops either inside a scan or between scans.

- **Inside a scan.** `next`, `stepIn`, `stepOut`, a breakpoint, a data breakpoint and a plain `pause` stop at a rung. The trace after the stop shows the paused step, and so does every frame until the debugger runs again. The trace's `scanId` is the id of the paused scan. Its `tagValues` are the scan's draft. The paused rung reads the draft. The draft holds the forces and patches that the scan took and what the rungs above wrote. The Tags pane and the watches show the same draft.
- **Between scans.** The console's `step` and `run`, and `pause` with `"pyrungFinishScan": true` run the open scan to its end. A CLICK also finishes its scan before it stops. The console's `pause` always finishes the scan. An exception drops the open scan. After each of these stops, the trace and the frames show the whole last committed scan, and `scanId` is that scan's id. Their `tagValues` show each force with its forced value, including a force made since that scan committed. A CLICK in STOP also shows a written override at once. Their `tagValues` leave out a patch that no scan has taken yet. A client shows those patches from `pendingPatches`.

`pause` with `"pyrungFinishScan": true` stops at once when no scan is open. A breakpoint that the scan reaches before its end still stops the debugger at that rung. A console `step` or `run` checks the breakpoints on the first rung of the next scan after each scan. On a hit, the debugger pauses inside that scan, at that rung.

A rung can put the PLC in STOP. `next`, `stepIn`, `stepOut`, Continue and the console's `step` and `run` then stop between scans, after the scan in which the PLC enters STOP. The debugger opens no scan after it, because opening a scan restarts the PLC. It also checks no breakpoint on the first rung of the next scan. The `stopped` event has `description: "PLC in STOP"`. After Continue its `reason` is `pause`, or `data breakpoint` if a data breakpoint hit in the same scan. The worker's last frame has `mode: "stop"` and `running: false`. The next step or Continue restarts the PLC.

The console's `get` and `assert` read the last committed scan, with the queued patches and the forces over it. A replay runs a recorded `assert` between scans, where no paused scan exists.

The Forces scope and a step trace's `forces` show the forces that the paused scan holds. A `PLC.force()` call made while the scan is paused shows from the next scan.

`pyrungSeek` answers with the scan's `tags` and the `forces` that the scan held.

A trace's `tagHints` maps a tag name to its hints. Every system tag has `system: true`, because a force on a system tag raises. The Data View shows no Force button for it.

### Call stack after a dropped scan

While a scan is paused, each of these drops it:

- a force, an unforce or `clear_forces` that changes the forces
- a patch
- a mode change
- an `rtc` line that sets the clock
- a change to the links or the harness
- a Modbus write

The client's call stack still shows the rung of the dropped scan. So the adapter sends an `invalidated` event with `areas: ["stacks"]`, and VS Code fetches the stack again. The top frame is then the first rung, where the next step starts.

The adapter sends `invalidated` only to a client whose `initialize` request set `supportsInvalidatedEvent`. It sends none when a `stopped` event goes out or is queued after the drop, because a client fetches the stack after every stop. A failing `replay` queues such a stop.

The thread that dropped the scan sends the event when its command ends. So a Modbus write sends none for a request that the main thread is still handling.

### Simulator controls from a client

A client such as ClickNick drives the [simulator controls](../guides/dap-vscode.md#simulator-controls) with console lines. It sends each line as the `expression` of an `evaluate` request. [Console response bodies](#console-response-bodies) lists the fields that each line returns. These requests only read:

| Request | Arguments | Response body |
|---|---|---|
| `pyrungModbusInfo` | none | `{running, host, port, clients, error}` |
| `pyrungListLinks` | none | `{bench, revision, links: [{feedback, enable, trigger, kind, onDelay, offDelay, flasherOn, flasherOff, timed, maintained, toggle, rampOn, rampOff, approachTo, approachRate, keys, physical, system, source, active, pending, waiting, end, address, cut?, enabled?}]}` |

`mode` pauses Continue first. `mode run` from STOP performs the STOP -> RUN transition without executing a scan. The transition resets non-retentive tags and clears forces unless `keepForcesOnRun` is set. Patches queued in STOP stay queued, and the first scan applies them. `mode` then applies the forces and patches in its JSON, so the first scan sees them. A force on a target that no rung uses [waits](#waiting-forces). `mode` skips a patch target that names no tag or that no rung uses, and lists it in `unreached`. If it would skip every patch target, it refuses the line with the code `unknown` or `unreached`. `mode` checks every target and value before the mode changes. So an unknown force target, or a value that a tag cannot hold, refuses the line and changes nothing. Execution stays paused until the client continues or steps. `mode stop` enters STOP mode. The next step or Continue performs STOP -> RUN again.

Each `pyrungListLinks` row describes one [bench link](../guides/console.md#bench-links). Each key of a row is one camelCase field, such as `flasherOn` for `flasher_on`. `pyrungListLinks` returns each value as the text a comment would hold (`"0.8"`, `"500ms"`). It returns `maintained` and `toggle` as booleans. `source` is `"project"` for a link the program declares and `"bench"` for a session change. `active` says whether the link runs now.

A link or cut with an end that no rung uses [waits](#waiting-links). The body of its `link` or `unlink` line has `waiting: true` and `code: "unreached"`. `end` names the end that no rung uses: `feedback`, `enable` or `both`. `address` is the feedback's CLICK address, or `null` when it has none.

Every `pyrungListLinks` row has `address`, the feedback's CLICK address or `null`, and `end`. `end` is `null` unless the row waits. `pyrungListLinks` lists a waiting link as a bench row with `waiting: true` and `active: false`. The two kinds of row name the enable in different ways:

- A row that runs, or could run, gives the enable's tag name.
- A waiting row gives the enable's CLICK address, or its tag name when it has none.

A client that keys links by address converts the tag name itself. A row's `trigger` is the value that the enable must hold, such as `1` for the label `Run`. `~` gives `0`. A waiting row keeps a choice label as text only while its enable waits, because no tag gives the label a value yet.

Each `pyrungScanFrame` carries `linksRevision`. It changes whenever the wiring changes, so a client needs to fetch `pyrungListLinks` again only then. Each frame also carries `linksPending`. For every feedback whose on-delay or off-delay is counting, it gives the simulated milliseconds left before that bool feedback flips.

### State frames

`pyrungScanFrame` is sent while Continue runs. It is also sent after any state change, whether the change came from a DAP request, a `pyrung live` command, a Modbus write, or auto-reload. A state change is a step, run, force, patch, mode change, speed change, clock change or reload.

Each frame carries `trace` (whose `forces` always holds the full force map), `changes`, `monitors`, `snapshots` and `outputs`. It also carries these fields:

| Field | Meaning |
|---|---|
| `mode` | `"run"` or `"stop"` |
| `rtc` | The PLC's date and time in whole seconds, such as `"2026-12-31T23:59:50"`. A client that shows the clock in STOP reads this field. |
| `running` | Continue is executing |
| `speed` | Requested pacing, `0` = unpaced |
| `actualSpeed` | Measured simulation time / wall time while running, else `null` |
| `pendingPatches` | Patches not yet in the committed state (queued, or taken by a scan still being stepped) |
| `waiting` | `{forces: [{address, tag, value}], links: [{feedback, address, end}]}`. `forces` lists the [waiting forces](#waiting-forces), which are never in `trace.forces`. `links` lists the [waiting links](#waiting-links) and cuts. Every frame carries both lists, even when they are empty. |
| `source` | Who caused the frame: `{origin, command}`, origin one of `dap`, `live`, `worker`, `modbus`, `autoreload` |

After a request, the last `pyrungScanFrame` describes the state that the request left.

Frames arrive in the order of the states that they show. Draw each frame as it arrives, and never drop one because its `scanId` is lower than the one before. For example, `scanId` goes back in these cases:

- The scan count restarts at STOP -> RUN.
- `pyrungForkAt` goes back to an earlier scan.
- The PLC is paused inside a scan, and the frame shows that open scan. After a command that drops the open scan, such as a force, a patch, `mode stop` or `reload`, or after `continue`, the next frame can show the last committed scan. That scan is one earlier.

After a `pause` with `"pyrungFinishScan": true`, `running` stays true until the open scan ends. Until then each frame shows the last committed scan.

Frames sent outside Continue carry an empty `changes` list and, when paused, the same trace as the latest `pyrungTrace`.

### Console response bodies

These console verbs put fields next to `result` in the `evaluate` response, so a client can read the outcome without parsing the text.

| Verb | Fields |
|---|---|
| `force` | `{tag, address, value, waiting, code?, forces, waitingForces}` |
| `unforce` | `{tag, address, removed, waiting, forces, waitingForces}`. `removed` is `false` when the tag had no force. |
| `clear_forces` | `{forces, waitingForces}` |
| `patch` | `{patched, unreached, unknown, pendingPatches}` |
| `mode` | `{mode, forces, waitingForces, pendingPatches, unreached, unknown}` |
| `link` | `{text, command, waiting, code?, end?, address?}` |
| `unlink` | `{text, waiting, code?, end?, address?}` |
| `restore` | `{text}` |
| `links` | `{bench, revision, links}`, the body that `pyrungListLinks` returns. `links bench` and `links enable` or `disable` return it after their change. |
| `reload` | `{carried}` |
| `speed` | `{speed}` |
| `rtc` | `{rtc}`, the date and time after the line, as in a [state frame](#state-frames) |
| `why` | `{why}`, the answer of [`plc.why()`](../guides/analysis-diagnosis.md) as [data](#why-and-cause-answers-as-data). An infinite or NaN value is the string `"inf"`, `"-inf"` or `"nan"`. |
| `cause` | `{cause, reason?}`, the answer of [`plc.cause()`](../guides/analysis-causal.md) as [data](#why-and-cause-answers-as-data). `cause` is `null` when the tag did not change, and `reason` says why. `cause Tag:value` returns only text. |
| `monitor` | `{id, tag, enabled}`. `pyrungAddMonitor` returns the same fields. |
| `unmonitor` | `{id, removed}`. `removed` is `false`, and `id` is `null`, when the tag had no monitor. `pyrungRemoveMonitor` returns the same fields. |

`mode run` and `mode stop` take forces and patches as one JSON object: `mode run {"forces": {"X001": true}, "patches": {"DS1": 5}}`. `reload` takes a [plan](#planned-reload) as one JSON object: `reload {"forces": {...}, "links": {...}, "declared": {...}}`. Each key is optional. The console refuses a line whose argument is not a JSON object, or whose object has another key, with the verb's usage. That line changes nothing. An error about a field's shape names the field as `mode.forces` or `reload.links`.

`tag` is the tag name that the target resolved to, so `force X001 true` gives the mapped tag's name. `tag` is `null` for an address that no tag names. `address` is the target's CLICK address, or `null` when it has none. `waiting` is `true` when the force [waits for a rung](#waiting-forces). A waiting force also has `code: "unreached"`. `waitingForces` lists every waiting force as `{address, tag, value}`. `patched` holds each patched tag with the value it holds. `unreached` lists the targets, as given, that name no tag or that no rung uses. `unknown` lists the ones among them that name no tag and no CLICK address.

A patch skips each target in `unreached` and applies the rest. It is refused, and nothing is queued, in each of these cases:

- every target is in `unreached`
- two targets name the same tag, such as `X001` and the tag mapped to it
- a value is one that its tag cannot hold, or a tag is read-only

`unmonitor` takes a tag where `pyrungRemoveMonitor` takes an id.

### Why and cause answers as data

`why` and `cause` answers share most of their keys, and `mode` tells them apart. Their text comes from `heading` and the `lines` of each entry in `rungs`.

`crumbs` names the scan to ask `cause` about next, for each tag that the rung read. Each entry in `effects` has the `crumb` of a tag that the user asked about.

| `kind` | What happened |
|---|---|
| `changed` | The tag changed in the scan that the answer shows. |
| `late` | Only in a `cause` answer. The tag changed in the scan before, after the rung had read it there. |
| `same` | The tag did not change for the rung. `scan` is the scan that set its value. |

`scan` is a number, `0` or `null`:

- `0` means that the tag got its value before the oldest scan in the history. That is so for every value of a tag dump.
- `null` means that no scan can be named. The tag can be a clock, or the count of a timer or a counter that no rung names as an input. A rung can have replaced the value before the scan ended. After a long run, scans without a record can lie in between, and one `cause` without a scan records them.

If a rung stores a value in a tag and then reads it again, that second read has a crumb of its own. It is in the `crumbs` of the contact or in the `crumb` of the entry in `reads`.

Each entry in the `rungs` of a `why` answer has `reasons`, a list that is never empty. The `lines` do not hold them. A reason has these keys:

- `use` says why the rung is in the answer:
    - `asked`: the rung can write a tag that the user asked about.
    - `contact`, `pin` or `read`: the rung can write a tag that other rungs read. They have the tag in a contact, in a contact of a pin or in an operand of an instruction.
    - `call`: the rung calls the subroutine that holds the other rungs.
    - `return`: the rung has an early return that can skip the other rungs.
- `rungs` lists the places of the other rungs in the `rungs` of the answer, from 0. It is `[]` for `asked`. It can hold the place of the rung itself, as in `math(X + 1, X)`.
- `tag` is the tag that connects them. It is `null` for `call` and `return`.
- `subroutine` is the subroutine of a `call` or a `return`. It is `null` for the main program.
- `pin` is the name of the pin, such as `reset`.
- `on` says whether the contact passes power. It is `null` when a tag dump does not show it, and for every use other than `contact` and `pin`.
- `loop` is `true` for a For, a break or a continue that is here only because of its loop. Another instruction in that loop writes the tag, makes the call or returns early.
- `aims_elsewhere` is `true` when only a pointer can write the tag, and it does not aim at the tag in this scan. An example is `copy(A, Fifo[Head])` with `Head` at 7, for the tag `Fifo2`.

Each entry in the `rungs` of a `cause` answer has these keys too:

- `before` holds the same rung in the scan before. `ran` is `false` in the one that did not run it. If nothing can be compared, `before` is `null` and `crumbs` is empty.
- `place` tells two calls of one subroutine apart, as in `called by r2`.

The `cause` answer itself has these keys too:

- `not_compared` says why nothing can be compared.
- `outside` lists each value that came from outside the program, with the value before it.
- `force_ended` lists the forces that ended between the two scans.
- `harness` lists each tag that the physical harness stored, with the scan to ask about for each tag that drives it.

### Failed responses

A refused force, unforce, patch, mode change or link sends a failed response with `body: {code, targets}`. A client can act on `code` without reading the message. `targets` lists the targets, as given, that the refusal is about.

| Code | Meaning |
|---|---|
| `unknown` | A target is neither a tag nor a CLICK address. For a patch, every target is one. |
| `unreached` | No rung uses any target of the patch. `targets` lists every skipped target, unknown ones included. |
| `duplicate` | Two targets of the patch name one tag. `targets` lists the two. |
| `word image` | The target is an XD or YD address. Force or patch the X or Y bits instead. |
| `bad value` | A value is one that its tag cannot hold. For a link, the enable cannot hold the trigger. |
| `read only` | The tag is read-only, or the force is on a system point. For a link, the feedback is read-only. |
| `invalid` | The link cannot run, such as a feedback that a rung writes. `targets` holds the feedback. |
| `bad link` | The program declares a link that pyrung cannot run, such as a trigger that its enable tag cannot hold. |

A refusal that is not about a target, such as a `force` line with no value, has no body.

### Reload report

The `evaluate` response for the console `reload` carries a `carried` list next to `result`. Autoreload puts the same list in the `data` of its console output event. The list is empty when nothing moved, waited or dropped. Each entry is one force, bench link or bench cut that moved to another CLICK address or was dropped. Each force or bench change that waited before the reload, or waits after it, has an entry too:

| Field | Meaning |
|---|---|
| `tag` | The tag that moved or was dropped. For a link whose enable moved or left the program, this is the enable. For a waiting force, it is the tag that named the address before the reload, or `null`. |
| `kind` | `force`, `link` or `cut` |
| `feedback` | The link's or cut's feedback tag. Absent for a force. |
| `old`, `new` | CLICK addresses as the TagMap writes them (`X001`, `DS1`). `null` when the tag had none, and `new` is `null` when dropped. |
| `dropped` | `true` when the force or bench change no longer applies |
| `reason` | Only when dropped. One of the reasons below. |
| `value` | A force's value. Absent otherwise. |
| `to` | The tag that a force holds, or the feedback that a bench change runs on, after the reload. For one that still waits, it is the tag that names its address, or the address. |
| `waited`, `waiting` | Whether the force or bench change waited before the reload, and whether it waits after it |
| `end` | For a bench change that waits after the reload, the end that no rung uses: `feedback`, `enable` or `both` |
| `enabled` | A link's or cut's enabled flag. Absent for a force. |

A force or link follows the tag name. A force or bench change whose tag no rung uses after the reload waits at the tag's old address. Without a TagMap, it waits under the tag's name. It applies when a rung of the new program uses that address. If the new program gives the address another name, the force or bench change applies to that tag.

A patch that waits for the next scan follows the tag name too. If no rung uses that tag, the patch goes to the tag that a rung uses at the same address. If no rung uses that address either, the patch stays on its own tag, or on the tag that now has the address. If the new program has neither, the reload drops the patch. `carried` has no entry for a patch. The text in `result` names each patch that moved or was dropped. A [plan](#planned-reload) does not move patches.

Each `reason` means:

| Reason | Meaning |
|---|---|
| `gone` | Only from a `reload` with a plan, for a `declared` entry. The new program has no tag of that name, and `detail` names it. A force or bench change never drops for this reason. It waits instead. |
| `unknown` | Only from a `reload` with a plan. The plan moves a force or bench change to a name that is neither a tag nor a CLICK address in the new program. |
| `type changed` | The tag the force goes to has another type in the new program than the forced tag had. |
| `not forceable` | The new program refuses the force. |
| `unlinked` | The feedback is in the new program, but the program does not link it. This drops a cut, or a `declared` entry. |
| `in program` | The new program declares the bench link the same way, so the program's link runs. A coil the plan moved there keeps its state. |
| `invalid` | The bench link does not fit the new program, such as a feedback that is now an `Int`. |
| `bad plan` | Only from a `reload` with a plan. The plan entry is malformed (`detail` says how). |
| `conflict` | Two or more forces would end on the same new tag, or two or more bench changes would end on the same new feedback. Two `declared` entries onto one feedback are a conflict too. None of the forces or `declared` entries is applied. [Waiting links](#waiting-links) and [Planned reload](#planned-reload) say which bench change stays. A waiting force that would hold a tag that another force holds after the reload is dropped, and the other force stays. |
| `in use` | Only from a `reload` with a plan. A coil already runs on the new feedback, and it still runs there after the reload. Moving this coil there would overwrite the other coil's state, so the entry is dropped. |
| `changed kind` | Only from a `reload` with a plan. A `declared` entry's new link has another kind (`timed` and `delay`, say) or another trigger than the old one. The new coil starts fresh. |
| `not declared` | Only from a `reload` with a plan. A `declared` entry names a feedback the old program does not link, or one whose link a bench change replaced. A bench change that runs on the new feedback drops the entry too, and the bench change stays. A disabled bench change, or any with bench wiring off, does not. |
| `not forced` | Only from a `reload` with a plan. The plan names a force that the PLC does not hold and that does not wait for a rung. |
| `no bench change` | Only from a `reload` with a plan. The plan names a bench change that does not exist. |

### Planned reload

A `reload` line with a JSON plan reloads the program and moves each force and bench change where the plan says. A client that has the new program's TagMap (ClickNick) knows where each tag went, so it sends the plan. Each key of the plan is optional. Each entry is keyed by the old tag name:

```json
{
  "forces": {"Start": "StartPB", "Jog": null},
  "links": {
    "MotorFb": {"en": "MotorCmd", "fb": "Motor_Fb"},
    "DoorFb": {"cut": true, "fb": "Door_Fb"},
    "PumpFb": null
  },
  "declared": {"FanFb": "Fan_Fb"}
}
```

- A force moves to the tag its plan names with the same value. `null` releases it.
- A plan can name a waiting force by its tag or its address. The force moves as a force on the PLC does. If its new tag is one that no rung uses, it waits again.
- A bench link moves to the feedback `fb` and reads the enable `en`, with the same delays and trigger. `null` removes it.
- A bench cut is planned as `{"cut": true, "fb": ...}`. The cut is dropped when the new program does not link `fb`.
- A plan entry without `en` and without `"cut": true` is a `bad plan`. It is never taken as a cut.
- A plan can name a waiting link or cut by its feedback's tag or address. It moves as a bench change does. If no rung uses an end after the reload, it waits again.
- A bench change whose ends a rung no longer uses waits, as a force does. It is never dropped for this.
- A force or bench change the plan leaves out follows its tag name, as the console `reload` does.
- A `declared` entry is for a link the program declares itself. The old program links the old feedback, and the new program links the new one. The coil's state moves to the new feedback, and the entry is reported as kind `declared`. An entry is dropped when either side has no declared link. It is also dropped when the new link has another kind or trigger.
- When two forces or two bench changes would end on the same new tag, planned or following their names, neither is applied. Each is reported as a `conflict`.
- A force whose new tag no rung uses waits. A waiting force applies when a rung uses its tag. If another force already holds that tag, the waiting force is dropped as a `conflict`.
- A bench change that runs on a feedback drops a `declared` entry onto it as `not declared`. The bench change stays. A disabled bench change, or any with bench wiring off, lets the entry move.
- A coil never moves onto a feedback whose own coil stays there. Such an entry is dropped as `in use`.

A moved link that ran before the reload keeps its state, so a timed coil part way through its time carries on. The state is the coil's memory, its timer counts and its feedback's value. A feedback value moves only into a tag of the same type. Otherwise the new feedback starts from its default.

The plan is applied when the new program replaces the old one. A reload that fails changes nothing, so the old program, mode, forces, harness, bench changes and breakpoints stay. The console refuses the line if `forces`, `links` or `declared` is not an object. It also refuses the line if the plan has a key that is not a tag name. Any other problem with an entry is reported in `carried`, and the rest of the plan is still applied. A `reload` line pauses a running Continue first.

The response body is `{result, carried}`, as for a `reload` without a plan. Here `carried` lists every force and bench change of the session, moved or not. It also lists each `declared` entry, and each plan entry that matched nothing. Each entry has these fields:

| Field | Meaning |
|---|---|
| `tag` | The old name of the forced tag, or of the link's feedback |
| `kind` | `force`, `link`, `cut` or `declared` |
| `to` | The tag it now sits on. `null` when released or dropped. For a force or bench change that waits, it is the tag that names its address, or the address. |
| `old`, `new` | CLICK addresses of `tag` in the old program and of `to` in the new one, or `null` |
| `planned` | `true` when the plan named it |
| `released` | `true` when the plan takes the force off, with a `null` or a `conflict`. For a bench change, `true` when the plan removes it with a `null`. |
| `dropped` | `true` when it could not be carried, and `reason` says why. A dropped force is not in the new program, and neither is a released one. |
| `reason`, `detail` | Only when dropped. `detail` is a sentence such as `"Motor_Fb is not in the new program"`. |
| `value` | A force's value |
| `waited`, `waiting` | Whether a force or bench change waited before the reload, and whether it waits after it. Absent for a declared link. |
| `end` | For a bench change that waits after the reload, the end that no rung uses |
| `feedback` | A link's, cut's or declared link's old feedback (the same as `tag`) |
| `enable` | The enable a kept link or declared link now reads. `null` for a cut, and for a link that was dropped or removed. |
| `enabled` | A bench link's or cut's enabled flag. Absent for a declared link. |

---

## Force Semantics

### Supported targets

- Any tag except a system point may be forced (`bool`, `int`, `float`, `str`).
- A force on a system point raises `ValueError`. The writable ones take a patch.

### Waiting forces

The debugger holds a force on a target that no rung uses in a table of its own. The PLC holds nothing for it. These targets count as used:

- a tag that a rung names
- a slot that a rung reads or writes through a range, such as X005 in `pack_bits(x.select(3, 10), ds[1])`
- a system point
- either end of a link that the program declares

A slot that its block's `default_factory` refuses is not used. A name that is neither a tag nor a CLICK address is refused with the code `unknown`, and nothing waits.

The table is keyed by CLICK address. A target with no address, in a program without a TagMap, is keyed by its tag name. Each reload applies the waiting forces whose tags a rung of the new program uses. The rest keep waiting.

These change the table:

- `force` adds a waiting force. `unforce` and `clear_forces` remove waiting forces.
- STOP -> RUN drops every waiting force, unless `keepForcesOnRun` is set. A reboot drops them too.
- A launch drops them. A fork from the history panel keeps them.
- A Modbus write to the address of a waiting force goes through, because the PLC holds no force there.

The recording writes the `force` line that made a waiting force, as the client sent it. Like a force on the PLC, a waiting force that exists when `record` starts is not in the recording, and `record` warns about it. A force that the program's Python sets before launch stays on the PLC, whether a rung uses its tag or not.

### Waiting links

A bench link or cut with an end that no rung uses waits in the same table as waiting forces. An end counts as used by the rules that the [waiting forces](#waiting-forces) follow. The harness runs nothing for a waiting link. A name that is neither a tag nor a CLICK address is refused with the code `unknown`, and nothing waits. A link that could never run is refused, even while an end waits. pyrung checks each end that the program or its TagMap names, whether a rung uses it or not. These are refused:

- a feedback that a rung writes
- a feedback whose type does not suit the response, such as `ramp_on` on a `Bool`
- a trigger that the enable cannot hold, such as `~` on an `Int`

When two or more links would end on one feedback after a reload, at most one is kept. A bench link that still runs keeps its feedback. Otherwise a bench link that ran before the reload is kept, whether it applies or waits. Each other link is dropped as a `conflict`. If no single link ran before the reload, all of them are dropped.

The table is keyed by the feedback's CLICK address. A feedback with no address, in a program without a TagMap, is keyed by its tag name. The table keeps each end as the CLICK address, so a rename does not lose it. A reload or launch applies each waiting link whose ends a rung of the new program uses. The rest keep waiting. A waiting cut whose feedback the new program does not link is dropped as `unlinked`.

A bench link whose end a reload's new program no longer uses waits again, at its old addresses. It is never dropped for this.

These change the table:

- `link` adds a waiting link, and `unlink` on a feedback that no rung uses adds a waiting cut. A new `link` on the same feedback replaces the waiting entry.
- `unlink` and `restore` remove a waiting link. `restore` removes a waiting cut.
- `links enable` and `links disable` switch a waiting link. It applies in that state.
- STOP -> RUN keeps the waiting links, and so does a fork from the history panel. A replay starts with none.

The recording writes the `link` or `unlink` line that made a waiting link or cut, as the client sent it.

### Persistence

- Forces persist across scans until removed.
- Multiple forces may be active.
- `with runner.force({...})` is temporary and restores the exact previous force map on exit (nested-safe).

### Scan cycle integration

A force holds its tag for the whole scan. A CLICK override does the same. The scan writes each
forced value once, after the plant, the holds and the patches, and before the first rung.
From then on the scan discards every write to a forced tag. That includes rung writes,
instruction writes and the runtime's writes.

Mapped to core engine phases:

```
0. SCAN START
1. READ INPUTS
2. APPLY PATCH
3. APPLY FORCES (written, then held for the rest of the scan)
4. EXECUTE LOGIC
5. WRITE OUTPUTS
6. ADVANCE CLOCK
7. SNAPSHOT/HISTORY
```

The history records, for each scan, the forces that scan held.

A `PLC.force()` call made while a scan is paused takes effect from the next scan. The
debugger's `force`, `unforce` and `clear_forces` console verbs drop the paused scan
instead. The next step then starts the scan again with the new forces. A command that
leaves the forces as they were keeps the paused scan.

### In-cycle behavior

- Every read of a forced tag in the scan returns the forced value: contacts, comparisons, pointers and instruction inputs, above and below any rung that writes the tag.
- After `unforce()`, the tag keeps the forced value until something writes it.

### Force and patch

- `patch` remains one-shot and is consumed as usual.
- If a tag is both patched and forced in the same scan, the force overwrites the patched value.

### Force and edge detection

- Each `rise()` / `fall()` contact has its own memory (`_edge:e{N}` in `SystemState.memory`). The memory is the bit as that contact last saw it. It updates on every scan that solves the contact's row, powered or not. It is off at RUN and at STOP->RUN.
- A contact on a forced tag reads the forced value, so its memory stores the forced value.
- In the first scan after a release, a rung that writes the tag changes it. A contact below that rung sees the change in that scan. A contact above it sees the change in the next scan.
- Breakpoint and `run_until()` edges are no contact of the program: each keeps private memory, judged on the committed scan snapshot (see below).

---

## Breakpoints and Snapshot Labels

- Predicate type: `Callable[[SystemState], bool]`.
- Predicate is evaluated on each committed scan snapshot.
- `pause()` halts `run()`, `run_for()`, or `run_until()` after committing the triggering scan.
- `snapshot(label)` tags the triggering scan and does not halt.
- Each registration returns a handle with `remove()`, `enable()`, `disable()`, and `id`.
- A `rise()` / `fall()` in a `when()` condition compares against the bit as that registration last judged it, armed from the current state when registered and again on `enable()`.
- Multiple breakpoints can be active simultaneously.

Label lookup:

- `history.find(label)` returns the most recent labeled snapshot or `None`.
- `history.find_all(label)` returns all matches oldest-to-newest.

---

## Monitors

```python
runner.monitor(tag, callback)
# callback(current_value, previous_value)
```

- Fires after each committed scan when value changed vs previous committed scan.
- Multiple monitors per tag are allowed.
- Returns a handle with `remove()`, `enable()`, `disable()`, and `id`.
- Callback exceptions propagate to caller.

---

## rung Inspection

```python
runner.debug.rung_trace(rung_id) -> RungTrace
runner.debug.last_event() -> tuple[int, int, RungTraceEvent] | None
```

- Only the most recently committed debug scan's traces are retained.
  Historical-scan trace lookup is not supported — retention per history
  scan would dominate memory on long debug sessions.
- `rung_id` is rung order index (0-based) in the compiled program.
- Inspection is read-only.

Current `RungTrace` v1 shape:

- `scan_id`
- `rung_id`
- `events: tuple[RungTraceEvent, ...]`

`RungTraceEvent` includes:

- `kind` (`"rung" | "branch" | "subroutine" | "instruction"`)
- `source_file`, `source_line`, `end_line`
- `subroutine_name`, `depth`, `call_stack`
- `enabled_state`, `instruction_kind`
- `trace` (`TraceEvent | None`)

Missing scan/rung trace raises `KeyError`.

`last_event()` behavior:

- Returns `(scan_id, rung_id, event)` for the latest debug event.
- Prefers in-flight debug-path scan events when available.
- Falls back to the last committed debug-path event, iff that event
  still corresponds to the current retained trace slot.
- Returns `None` when no debug trace context exists.

Planned future expansion:

- attempted writes, including the writes that a force discards

The `RungTrace` schema will continue to evolve during Phase 3 based on editor rendering needs.

Incremental note (Phase 3, 2026-02-21):

- `rung_trace()` only records data for scans executed through
  `scan_steps_debug()` (including DAP stepping paths).
- `last_event()` follows the same debug-path-only scope.
- Any commit via `step()`/`run()`/`run_for()`/`run_until()` wipes the trace slot —
  after a non-debug commit, `rung_trace()` raises `KeyError(rung_id)` until the
  next debug scan commits.

---

## History and Playhead

History stores immutable `SystemState` snapshots (including initial state).

### Access

- `at(scan_id)` returns one snapshot (`KeyError` if absent/evicted).
- `range(start, end)` returns snapshots where `start <= scan_id < end`.
- `latest(n)` returns oldest-to-newest among the last `n`.

### Capacity

- `history` — time-based retention window for the scan log, checkpoints, and firing timelines (e.g. `"1h"`, `"30m"`). `None` (default) keeps everything.
- `cache` — instant-lookup window for full `SystemState` snapshots (e.g. `"5m"`). `None` (default) uses byte-budget-only eviction.
- `history_budget` — byte ceiling for the recent-state cache (default 100 MB, minimum 1 MB).
- Recent scans served from the byte-bounded state cache; older scans
  reconstructed on demand via `replay_to` from the nearest checkpoint.
- Every scan within the `history` window is addressable; scans beyond the window are trimmed.
- Labels survive state-cache eviction (overlay, not tied to state storage).

### Time travel

- `playhead` is the current inspection `scan_id`.
- `seek(scan_id)` moves playhead to retained scan.
- `rewind(seconds)` moves backward from playhead timestamp to nearest retained scan with `timestamp <= target`.
- Execution is independent of playhead: `step()` always appends at history tip.

---

## Diff

```python
runner.diff(scan_a, scan_b) -> dict[str, tuple[Any, Any]]
```

- Compares tag values only (`tags`, not `memory`).
- Includes keys with changed values.
- Missing keys are treated as `None`.
- Deterministic key order (sorted by tag name).
- Missing scans raise `KeyError`.

---

## Fork

```python
alt_runner = runner.fork_from(scan_id)
```

Creates an independent runner with:

- same program logic
- same time-mode configuration
- initial state from the selected snapshot
- clean debug runtime state (no forces, breakpoints, monitors, labels, or pending patches)
- history containing only the fork snapshot initially

---

## Out of Scope (Milestone 11)

- on-disk history/session serialization
- remote debugger protocol
- GUI-specific rendering schema beyond `rung_trace()` trace data and VS Code decorations
