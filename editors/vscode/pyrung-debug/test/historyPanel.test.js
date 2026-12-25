const test = require("node:test");
const assert = require("node:assert/strict");
const { setTimeout: delay } = require("node:timers/promises");

const { PyrungHistoryPanelProvider } = require("../historyPanel");

function createFakeWebviewView() {
  let receiveHandler = null;
  let disposeHandler = null;
  const postedMessages = [];

  return {
    postedMessages,
    webview: {
      options: null,
      html: "",
      onDidReceiveMessage(handler) {
        receiveHandler = handler;
        return { dispose() {} };
      },
      postMessage(message) {
        postedMessages.push(message);
        return Promise.resolve(true);
      },
    },
    onDidDispose(handler) {
      disposeHandler = handler;
      return { dispose() {} };
    },
    async emit(message) {
      if (receiveHandler) {
        await receiveHandler(message);
      }
    },
    dispose() {
      if (disposeHandler) {
        disposeHandler();
      }
    },
  };
}

function createFakeSession({ id = "session-1", onCustomRequest } = {}) {
  const calls = [];
  return {
    id,
    calls,
    async customRequest(command, args) {
      calls.push({ command, args });
      if (onCustomRequest) {
        return onCustomRequest(command, args);
      }
      return { entries: [] };
    },
  };
}

function latestState(view) {
  const states = view.postedMessages.filter((message) => message.type === "state");
  assert.ok(states.length > 0, "expected at least one state message");
  return states.at(-1);
}

test("adding a watched tag while running updates UI state but defers history fetches", async () => {
  let executionState = "running";
  const session = createFakeSession({
    onCustomRequest(command) {
      assert.equal(command, "pyrungTagChanges");
      return {
        entries: [
          {
            scanId: 8,
            prevScanId: 7,
            timestamp: 1.25,
            changes: { Mode: ["0", "1"] },
          },
        ],
      };
    },
  });
  const provider = new PyrungHistoryPanelProvider({
    getExecutionState: () => executionState,
  });
  const view = createFakeWebviewView();

  provider.resolveWebviewView(view);
  provider.setSession(session);
  await view.emit({ type: "ready" });
  view.postedMessages.length = 0;

  provider.addTag("Mode");

  assert.equal(session.calls.length, 0);
  assert.deepEqual(latestState(view).watchedTags, ["Mode"]);

  executionState = "stopped";
  await provider.refresh();

  assert.equal(session.calls.length, 1);
  assert.equal(session.calls[0].command, "pyrungTagChanges");
  assert.deepEqual(session.calls[0].args.tags, ["Mode"]);
  assert.deepEqual(latestState(view).entries, [
    {
      scanId: 8,
      prevScanId: 7,
      timestamp: 1.25,
      changes: { Mode: ["0", "1"] },
    },
  ]);
});

test("adding a watched tag while stopped fetches retained history immediately", async () => {
  const session = createFakeSession({
    onCustomRequest(command) {
      assert.equal(command, "pyrungTagChanges");
      return {
        entries: [
          {
            scanId: 5,
            prevScanId: 4,
            timestamp: 0.5,
            changes: { Running: ["False", "True"] },
          },
        ],
      };
    },
  });
  const provider = new PyrungHistoryPanelProvider({
    getExecutionState: () => "stopped",
  });
  const view = createFakeWebviewView();

  provider.resolveWebviewView(view);
  provider.setSession(session);
  await view.emit({ type: "ready" });
  view.postedMessages.length = 0;

  provider.addTag("Running");
  await delay(0);

  assert.equal(session.calls.length, 1);
  assert.equal(session.calls[0].command, "pyrungTagChanges");
  assert.deepEqual(session.calls[0].args.tags, ["Running"]);
  assert.deepEqual(latestState(view).entries, [
    {
      scanId: 5,
      prevScanId: 4,
      timestamp: 0.5,
      changes: { Running: ["False", "True"] },
    },
  ]);
});

test("hint updates only publish metadata for watched history tags", async () => {
  const provider = new PyrungHistoryPanelProvider({
    getExecutionState: () => "stopped",
  });
  const view = createFakeWebviewView();

  provider.resolveWebviewView(view);
  await view.emit({ type: "ready" });
  provider.addTag("Mode");
  provider.addTag("Running");
  view.postedMessages.length = 0;

  provider.updateHints({
    Mode: { choices: { 0: "Idle", 1: "Run" } },
    Other: { readonly: true },
  });
  await delay(0);

  assert.deepEqual(latestState(view).tagHints, {
    Mode: { choices: { 0: "Idle", 1: "Run" } },
  });
});

test("live running updates append only watched-tag changes and post immediately", async () => {
  const provider = new PyrungHistoryPanelProvider({
    getExecutionState: () => "running",
  });
  const view = createFakeWebviewView();

  provider.resolveWebviewView(view);
  await view.emit({ type: "ready" });
  provider.addTag("Mode");
  view.postedMessages.length = 0;

  provider.appendLiveChanges(
    [
      { tag: "Ignored", previous: "10", current: "11" },
      { tag: "Mode", previous: "0", current: "1" },
    ],
    12
  );

  assert.deepEqual(latestState(view).entries, [
    {
      scanId: 12,
      prevScanId: 11,
      timestamp: null,
      changes: {
        Mode: ["0", "1"],
      },
    },
  ]);
});

function windowEntry() {
  return {
    window: true,
    scanId: 2400,
    prevScanId: 0,
    timestamp: 24,
    changes: { Lamp: ["False", "True"] },
  };
}

async function stoppedPanelWith(onCustomRequest) {
  const session = createFakeSession({ onCustomRequest });
  const provider = new PyrungHistoryPanelProvider({
    getExecutionState: () => "stopped",
  });
  const view = createFakeWebviewView();
  provider.resolveWebviewView(view);
  provider.setSession(session);
  await view.emit({ type: "ready" });
  provider.addTag("Lamp");
  await delay(0);
  return { session, provider, view };
}

test("a window offers more, and loading it reads its own scans in its place", async () => {
  const pages = [
    {
      entries: [
        { scanId: 3005, prevScanId: 3004, timestamp: 30.05, changes: { Lamp: ["False", "True"] } },
        windowEntry(),
      ],
    },
    {
      entries: [
        { scanId: 100, prevScanId: 99, timestamp: 1, changes: { Lamp: ["True", "False"] } },
      ],
    },
  ];
  const { session, view } = await stoppedPanelWith(() => pages.shift());

  assert.equal(latestState(view).hasMore, true);
  assert.deepEqual(
    latestState(view).entries.map((entry) => Boolean(entry.window)),
    [false, true]
  );

  await view.emit({ type: "loadOlder" });

  // beforeScan is exclusive, and the window's last scan is one of those not read.
  assert.equal(session.calls.at(-1).args.beforeScan, 2401);
  assert.deepEqual(
    latestState(view).entries.map((entry) => entry.scanId),
    [3005, 100]
  );
  assert.equal(latestState(view).hasMore, false);
});

test("loading after an entry still asks for what is older than it", async () => {
  const entry = { scanId: 50, prevScanId: 49, timestamp: 0.5, changes: { Lamp: ["0", "1"] } };
  const { session, provider, view } = await stoppedPanelWith(() => ({ entries: [entry] }));
  provider._hasMore = true;

  await view.emit({ type: "loadOlder" });

  assert.equal(session.calls.at(-1).args.beforeScan, 50);
});

// A panel whose requests wait until the test answers them, in the order they were asked.
async function panelAnsweredByHand(firstPage) {
  const waiting = [];
  const opened = await stoppedPanelWith(
    () => new Promise((resolve) => waiting.push(resolve))
  );
  waiting.shift()({ entries: firstPage });
  await delay(0);
  return { ...opened, waiting };
}

function page(...scanIds) {
  return scanIds.map((scanId) => ({
    scanId,
    prevScanId: scanId - 1,
    timestamp: scanId / 100,
    changes: { Lamp: ["False", "True"] },
  }));
}

test("a second click during a Load older asks nothing and adds nothing twice", async () => {
  const { session, provider, view, waiting } = await panelAnsweredByHand([windowEntry()]);
  const asked = session.calls.length;

  const first = view.emit({ type: "loadOlder" });
  await delay(0);
  assert.equal(latestState(view).fetching, true);
  const second = view.emit({ type: "loadOlder" });
  await delay(0);
  assert.equal(session.calls.length, asked + 1);
  assert.equal(waiting.length, 1);

  waiting.shift()({ entries: page(100) });
  await Promise.all([first, second]);

  assert.equal(latestState(view).fetching, false);
  assert.deepEqual(
    provider._entries.map((entry) => entry.scanId),
    [100]
  );
});

test("a click during a refresh leaves the fresh window standing", async () => {
  const { session, provider, view, waiting } = await panelAnsweredByHand(page(3005));
  const asked = session.calls.length;

  const refresh = provider.refresh();
  await delay(0);
  assert.equal(latestState(view).fetching, true);
  const click = view.emit({ type: "loadOlder" });
  await delay(0);
  assert.equal(session.calls.length, asked + 1);

  waiting.shift()({ entries: [...page(3005), windowEntry()] });
  await Promise.all([refresh, click]);

  assert.deepEqual(
    provider._entries.map((entry) => Boolean(entry.window)),
    [false, true]
  );
  assert.equal(latestState(view).fetching, false);
  assert.equal(latestState(view).hasMore, true);
});

test("a refresh during a Load older answers, and the older page is dropped", async () => {
  const { provider, view, waiting } = await panelAnsweredByHand(page(3005));

  const older = view.emit({ type: "loadOlder" });
  await delay(0);
  const refresh = provider.refresh();
  await delay(0);
  assert.equal(waiting.length, 2);
  const [answerOlder, answerRefresh] = waiting.splice(0);

  answerOlder({ entries: page(100) });
  await older;
  assert.equal(latestState(view).fetching, true, "the refresh is still out");
  assert.deepEqual(
    provider._entries.map((entry) => entry.scanId),
    [3005]
  );

  answerRefresh({ entries: page(3010, 3005) });
  await refresh;
  assert.equal(latestState(view).fetching, false);
  assert.deepEqual(
    provider._entries.map((entry) => entry.scanId),
    [3010, 3005]
  );
});

test("a fetch that fails lets the button go again", async () => {
  const entry = page(50)[0];
  let fail = false;
  const { provider, view, session } = await stoppedPanelWith(() => {
    if (fail) {
      throw new Error("session ended");
    }
    return { entries: [entry] };
  });
  fail = true;
  await view.emit({ type: "loadOlder" });
  assert.equal(latestState(view).fetching, false);
  fail = false;
  const asked = session.calls.length;
  await view.emit({ type: "loadOlder" });
  assert.equal(session.calls.length, asked + 1);
  assert.equal(provider._fetching, false);
});

test("the Load older button is drawn disabled while a fetch is out", async () => {
  const { provider } = await stoppedPanelWith(() => ({ entries: [] }));
  const source = provider._html();
  const begin = source.indexOf('id="load-older-btn"');
  assert.notEqual(begin, -1);
  assert.match(source.slice(begin, begin + 80), /state\.fetching \? " disabled" : ""/);
});

test("a window with no net change for the watched tags stays, as scans not read", async () => {
  const { provider, view } = await stoppedPanelWith(() => ({ entries: [windowEntry()] }));
  provider._watchedTags.delete("Lamp");
  provider._watchedTags.add("Other");

  provider._syncEntriesToWatchedTags();
  provider._postState();

  const [entry] = latestState(view).entries;
  assert.equal(entry.window, true);
  assert.deepEqual(entry.changes, {});
});

test("a window renders as a range, explains nothing and forks at its two ends", async () => {
  const { provider } = await stoppedPanelWith(() => ({ entries: [] }));
  const source = provider._html();
  const begin = source.indexOf("function renderWindow(entry)");
  const end = source.indexOf("function renderEntries()");
  assert.ok(begin > 0 && end > begin);
  const render = new Function(
    "esc",
    "formatChange",
    "state",
    source.slice(begin, end) + "\nreturn renderWindow;"
  )(String, (_tag, values) => values.join(" -> "), { activeScanId: null });

  const html = render(windowEntry());

  assert.match(html, /#1\.\.#2400/);
  assert.match(html, /Lamp/);
  assert.match(html, /window-note/);
  assert.doesNotMatch(html, /data-explain/);
  assert.deepEqual(
    [...html.matchAll(/data-fork-scan="(\d+)"/g)].map((match) => match[1]),
    ["0", "2400"]
  );
});

// Return the function *wanted* from the part of the webview's script that starts at *name* and
// ends before *next*. *names* are the globals that it uses.
async function webviewFunction(name, next, names, wanted = name) {
  const { provider } = await stoppedPanelWith(() => ({ entries: [] }));
  const source = provider._html();
  const begin = source.indexOf("function " + name + "(");
  const end = source.indexOf("function " + next + "(");
  assert.ok(begin > 0 && end > begin);
  return new Function(...Object.keys(names), source.slice(begin, end) + "\nreturn " + wanted + ";")(
    ...Object.values(names)
  );
}

function escapeHtml(value) {
  return String(value).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

test("a why or cause answer draws every rung with its power, contacts and pins", async () => {
  const render = await webviewFunction("renderRungs", "renderChainResult", { esc: escapeHtml });

  const html = render({
    heading: ["Lamp = False  [why]", "(* = passes no power)"],
    rungs: [
      { label: "r2", powered: false, ran: true, lines: ["out(Lamp)", "*Ct.Done(False)"] },
      {
        label: "r1",
        powered: true,
        ran: true,
        lines: ["count_up(Ct, preset=3)", "PE(True)", "reset: *Stop(False)", "reads Ct.Acc(2)"],
      },
      { label: "Fill r1", powered: null, ran: true, lines: ["latch(Lamp)", "?rise(PE(True))"] },
      { label: "Fill r2", powered: true, ran: false, lines: ["latch(Lamp)", "<b>X</b>(5) > 3"] },
    ],
  });

  assert.match(html, /<div>Lamp = False {2}\[why\]<\/div>/);
  assert.deepEqual(
    [...html.matchAll(/mode-badge[^>]*>([^<]*)<.*?rung-tag">([^<]*)</g)].map((m) => [m[1], m[2]]),
    [
      ["off", "r2"],
      ["on", "r1"],
      ["?", "Fill r1"],
      ["not run", "Fill r2"],
    ]
  );
  assert.match(html, /<div>PE\(True\)<\/div><div>reset: \*Stop\(False\)<\/div>/);
  assert.match(html, /<div>&lt;b&gt;X&lt;\/b&gt;\(5\) &gt; 3<\/div>/);
  assert.doesNotMatch(html, /<b>/);
});

test("the Chain tab shows why cause has no answer", async () => {
  const chainContent = {};
  const reason = "Lamp did not change in scan 3.";
  const render = await webviewFunction("renderChainResult", "renderMode", {
    esc: escapeHtml,
    chainContent,
    document: { getElementById: () => null },
    state: { chainResult: { command: "cause", ok: false, chain: null, reason } },
  });
  render();
  assert.match(chainContent.innerHTML, /Lamp did not change in scan 3\./);
});

test("an effect step lists its triggers and enablers under the Console's rung number", async () => {
  const render = await webviewFunction("rungLabel", "renderRootGroup", {
    esc: escapeHtml,
    formatTransition: (t) => t.tag + " " + t.from + "->" + t.to,
    formatValue: (_tag, value) => String(value),
    forkButtons: () => "",
  }, "renderStep");

  // tests/dap/test_chain_tab_data.py checks that effect() still gives this step.
  const step = require("./causeStep.json");
  const html = render(step);

  assert.match(html, />Rung Drive:1</);
  assert.match(html, /Triggers<.*data-seek-scan="3"[^>]*>Start false->true</);
  assert.match(html, /Enablers \(1\)<.*data-seek-scan="1".*Guard:<\/span> = true.*since #1</);
  assert.match(render({ ...step, subroutine: undefined }), />Rung 1</);
  assert.match(render({ ...step, subroutine: "plant" }), />Rung plant:0</);
});

test("a blocker has the Console's rung number", async () => {
  const render = await webviewFunction("rungLabel", "renderChainBody", {
    esc: escapeHtml,
    formatValue: (_tag, value) => String(value),
  }, "renderBlocker");

  const blocker = {
    rung_index: 1,
    blocked_tag: "Ack",
    needed_value: true,
    reason: "NO_OBSERVED_TRANSITION",
  };

  assert.match(render(blocker), />Rung 2<.*Ack<\/span> = true/);
  assert.match(render({ ...blocker, subroutine: "clear" }), />Rung clear:2</);
  assert.doesNotMatch(render({ rung_index: -1, blocked_tag: "Ack", needed_value: true }), /Rung/);
});

test("a step that needs its rung to lose power says where the power comes from", async () => {
  const render = await webviewFunction("renderStep", "renderRootGroup", {
    esc: escapeHtml,
    forkButtons: () => "",
    formatTransition: () => "",
    renderEnabler: (enabler) => enabler.tag,
    renderTrigger: () => "",
    rungLabel: (index) => index + 1,
  });
  const step = { rung_index: 0, transition: {}, triggers: [], enablers: [{ tag: "Start" }] };

  assert.match(render({ ...step, kind: "loses_power" }), /Power from \(1\).*Start/);
  assert.match(render(step), /Enablers \(1\).*Start/);
});

test("a step that needs a call names the subroutine", async () => {
  const render = await webviewFunction("renderStep", "renderRootGroup", {
    esc: escapeHtml,
    forkButtons: () => "",
    formatTransition: () => "M true->false",
    renderEnabler: () => "",
    renderTrigger: (trigger) => trigger.tag,
    rungLabel: (index) => index + 1,
  });
  const step = { rung_index: 1, transition: {}, triggers: [{ tag: "Run" }], enablers: [] };

  const html = render({ ...step, kind: "calls", calls: "clear" });
  assert.match(html, /Rung 2<.*has to call clear<.*Triggers.*Run/);
  assert.doesNotMatch(html, /M true->false/);
  assert.match(render(step), /M true->false/);
});

test("the Chain tab asks why with the scan and without the value", async () => {
  const field = (value) => ({ value });
  const chainScan = field("5");
  const query = await webviewFunction("buildCausalQuery", "renderComposer", {
    chainCmd: field("why"),
    chainTag: field(" Lamp "),
    chainScan,
    chainValue: field("true"),
  });

  assert.equal(query(), "why:Lamp@5");
  chainScan.value = "";
  assert.equal(query(), "why:Lamp");
});

test("the Chain tab hides the value for why and keeps the scan", async () => {
  const hidden = {};
  const row = (name) => ({ classList: { toggle: (_class, on) => (hidden[name] = on) } });
  const chainCmd = { value: "why" };
  const render = await webviewFunction("renderComposer", "formatValue", {
    chainCmd,
    chainArgsRow: row("row"),
    chainValue: row("value"),
    chainPreview: {},
    chainRun: {},
    buildCausalQuery: () => "",
  });

  render();
  assert.deepEqual(hidden, { row: false, value: true });
  chainCmd.value = "cause";
  render();
  assert.deepEqual(hidden, { row: false, value: false });
});
