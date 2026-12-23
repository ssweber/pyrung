# pyrung-debug VS Code Extension

## Event Architecture

### Live-Forward During Continue (Push)

During Continue, the adapter emits `pyrungScanFrame` compound events at ~30fps (33ms throttle). Each frame contains everything live views need:

- `trace` — regions, tagValues, forces, tagTypes, tagHints, tagGroups (for decorations, data view, graph)
- `changes` — net tag deltas since last frame (for history panel live-append). They end at the frame's `scanId`, a committed scan. A stop inside a scan sends them first, in a frame of the last committed scan. The stop's own frame then carries none.
- `monitors` — user monitor change notifications
- `snapshots` — logpoint-triggered snapshot confirmations
- `outputs` — logpoint output messages

The extension fans out `pyrungScanFrame` in `extension.js` `onDidSendMessage` to all consumers. Views never poll the adapter during continue.

Frames are also sent after any state change outside continue (step, force, patch, mode/speed/clock change, reload, `pyrung live` commands, Modbus writes). Those carry `changes: []` and, when paused, the same trace as the latest `pyrungTrace`, so decorations keep the step view. Every frame also has `mode`, `rtc`, `running`, `speed`, `actualSpeed`, `pendingPatches`, `waiting` and `source` (see `docs/guides/dap-vscode.md`, Simulator controls). The Data View marks a row whose tag is in `waiting.forces`, and its Unforce button removes that force.

### Request-Based When Stopped (Pull)

After a `stopped` event, views that need historical data use DAP custom requests:
- `pyrungTagChanges` — backward pagination of tag change history. Each entry is a scan that changed a tag. Scans a compiled run didn't record are stepped again on the request, within a 3 s allowance; what's left comes back as one last entry with `window: true`, spanning `prevScanId`+1..`scanId`, whose `changes` are the net across it and claim no scan
- `pyrungSeek` — move playhead to a historical scan. The answer holds that scan's `tags` and the `forces` that it held
- `pyrungForkAt` — fork a new runner from a historical scan
- `pyrungHistoryInfo` — get retained scan range

### Step Commands

Step handlers (next/stepIn/stepOut) emit `pyrungTrace` events synchronously with `step` populated (per-rung, single step context), then a state frame carrying that same trace. A breakpoint or a plain `pause` during continue stops inside a scan too, and its last frame and trace show the paused step the same way.

The console's `step` and `pause` with `"pyrungFinishScan": true` run the open scan to its end and stop between scans. Their trace is the whole committed scan, with `step` null. A breakpoint on the first rung of the next scan stops `step` on that rung. The console's `pause` always finishes the scan. See `docs/internal/debug-spec.md`, Trace event.

## Adding a New Live View

1. Create the webview provider
2. In `extension.js`, add consumption from the `pyrungScanFrame` handler (access `body.trace.tagValues`, `body.changes`, etc.)
3. The view receives data pushed to it — no round-trips during continue

## Key Files

- `extension.js` — main activation, DAP tracker with event fan-out
- `adapterFactory.js` — debug adapter descriptor (resolves Python path, launches DAP)
- `decorationController.js` — editor inline decorations from trace regions
- `inlineValuesProvider.js` — VS Code inline values during debug (filters noise identifiers)
- `historyPanel.js` — history timeline, Chain tab for causal queries (`pyrungCausal` requests)
- `dataViewProvider.js` — live tag value grid with force/patch/unforce. Each change goes to the adapter as a console line in a DAP `evaluate` request, so a `record` holds it
- `consoleCommands.js` — builds those console lines and quotes each value so that the console reads it back unchanged
- `graphPanel.js` — Cytoscape dependency graph with live value coloring

## Local Packaging Notes

- On this Windows machine, prefer the globally installed `vsce.cmd` over `npx @vscode/vsce package`. `npx` may fail on npm cache permissions even though `vsce` is already installed.
- Package with PowerShell from this folder:
  `& "$env:APPDATA\npm\vsce.cmd" package`
- If `code` is not on `PATH`, reinstall with:
  `& "$env:LOCALAPPDATA\Programs\Microsoft VS Code\bin\code.cmd" --install-extension "$PWD\pyrung-debug-<version>.vsix" --force`
