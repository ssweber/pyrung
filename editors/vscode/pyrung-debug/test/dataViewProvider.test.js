const test = require("node:test");
const assert = require("node:assert/strict");

const { PyrungDataViewProvider } = require("../dataViewProvider");

function createFakeWebviewView() {
  let receiveHandler = null;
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
    onDidDispose() {
      return { dispose() {} };
    },
    async emit(message) {
      await receiveHandler(message);
    },
  };
}

// A session that answers each request with *reply*, or fails it with *fail*'s message.
function createFakeSession({ reply = {}, fail = null } = {}) {
  const session = {
    calls: [],
    reply,
    async customRequest(command, args) {
      session.calls.push({ command, args });
      if (fail) throw new Error(fail);
      return session.reply;
    },
  };
  return session;
}

function openDataView(session) {
  const provider = new PyrungDataViewProvider();
  const view = createFakeWebviewView();
  provider.resolveWebviewView(view);
  provider.setSession(session);
  return view;
}

function errors(view) {
  return view.postedMessages.filter((m) => m.type === "error").map((m) => m.text);
}

test("each Data View action goes to the console through evaluate", async () => {
  const session = createFakeSession({ reply: { unreached: [] } });
  const view = openDataView(session);

  await view.emit({ type: "force", tag: "Button", value: true });
  await view.emit({ type: "unforce", tag: "Button" });
  await view.emit({ type: "patchSingle", tag: "Sep", value: "a b" });
  await view.emit({ type: "writeAll", patches: { Button: false, Level: 5 } });

  assert.deepEqual(session.calls, [
    { command: "evaluate", args: { expression: "force Button true", context: "repl" } },
    { command: "evaluate", args: { expression: "unforce Button", context: "repl" } },
    { command: "evaluate", args: { expression: 'patch Sep "a b"', context: "repl" } },
    { command: "evaluate", args: { expression: "patch Button false Level 5", context: "repl" } },
  ]);
  assert.deepEqual(errors(view), []);
});

test("a refusal shows the adapter's message, as the requests did", async () => {
  const message =
    "cannot force: Tag 'rtc.apply_date' is a system tag. You cannot force it. Patch it instead.";
  const view = openDataView(createFakeSession({ fail: message }));

  await view.emit({ type: "force", tag: "rtc.apply_date", value: true });

  assert.deepEqual(errors(view), [`Force failed: Error: ${message}`]);
});

test("write all names the tags that the program does not have", async () => {
  const session = createFakeSession({ reply: { unreached: ["Nope"], unknown: ["Nope"] } });
  const view = openDataView(session);

  await view.emit({ type: "writeAll", patches: { Button: true, Nope: 1 } });

  assert.equal(session.calls[0].args.expression, "patch Button true Nope 1");
  assert.deepEqual(errors(view), ["Skipped unknown tag: Nope"]);
});

test("a change that works clears the message line, and one that skips a tag does not", async () => {
  const session = createFakeSession({ reply: { unreached: [] } });
  const view = openDataView(session);
  const shown = () =>
    view.postedMessages.filter((m) => m.type === "error" || m.type === "clearError");

  await view.emit({ type: "patchSingle", tag: "Level", value: Infinity });
  assert.deepEqual(session.calls, []);
  assert.match(shown().at(-1).text, /^Patch failed: Error: The value must be a finite number/);

  for (const message of [
    { type: "force", tag: "Button", value: true },
    { type: "unforce", tag: "Button" },
    { type: "patchSingle", tag: "Level", value: 5 },
    { type: "writeAll", patches: { Level: 6 } },
  ]) {
    view.postedMessages.length = 0;
    await view.emit(message);
    assert.deepEqual(shown(), [{ type: "clearError" }]);
  }

  view.postedMessages.length = 0;
  session.reply = { unreached: ["Nope"], unknown: ["Nope"] };
  await view.emit({ type: "writeAll", patches: { Level: 6, Nope: 1 } });
  assert.deepEqual(shown(), [{ type: "error", text: "Skipped unknown tag: Nope" }]);
});

test("the webview clears its message line on a clearError message", () => {
  const html = new PyrungDataViewProvider()._html();
  assert.match(
    html,
    /msg\.type === "clearError"\) \{\s*errorEl\.textContent = "";\s*clearTimeout\(errorTimer\);/
  );
});

test("a value the console cannot read is refused and nothing is sent", async () => {
  const session = createFakeSession();
  const view = openDataView(session);

  await view.emit({ type: "patchSingle", tag: "Sep", value: `it's "a"` });

  assert.deepEqual(session.calls, []);
  assert.equal(errors(view).length, 1);
  assert.match(errors(view)[0], /^Patch failed: Error: The value for Sep holds a space/);
});

test("the system hint reaches the webview for a watched system tag", () => {
  const provider = new PyrungDataViewProvider();
  const view = createFakeWebviewView();
  provider.resolveWebviewView(view);
  provider.addTag("rtc.apply_date");

  provider.updateTrace(
    { "rtc.apply_date": "False" },
    {},
    {},
    {},
    { "rtc.apply_date": { system: true }, "sys.always_on": { system: true } }
  );

  const update = view.postedMessages.filter((m) => m.type === "update").at(-1);
  assert.deepEqual(update.tagHints, { "rtc.apply_date": { system: true } });
});

test("the webview hides the Force button of a system tag", () => {
  const html = new PyrungDataViewProvider()._html();
  assert.match(html, /function applySystemHint\(entry\)/);
  assert.match(html, /entry\.forceBtn\.style\.display = isSystem \? "none" : ""/);
  assert.match(html, /applyReadonlyHint\(entry\);\s*applySystemHint\(entry\);/);
});

test("write all names the tags that no rung uses apart from the unknown ones", async () => {
  const session = createFakeSession({ reply: { unreached: ["Nope", "Spare"], unknown: ["Nope"] } });
  const view = openDataView(session);

  await view.emit({ type: "writeAll", patches: { Button: true, Nope: 1, Spare: true } });

  assert.deepEqual(errors(view), [
    "Skipped unknown tag: Nope\nSkipped Spare because no rung uses it.",
  ]);
});

test("a force that waits for a rung shows the console's reply", async () => {
  const result =
    "No rung uses Spare (C2), so the force waits. It applies at the first reload where a rung uses C2.";
  const view = openDataView(createFakeSession({ reply: { result, waiting: true } }));

  await view.emit({ type: "force", tag: "Spare", value: true });

  assert.deepEqual(errors(view), [result]);
});

test("a frame's waiting forces reach the webview and stay until the next frame", () => {
  const provider = new PyrungDataViewProvider();
  const view = createFakeWebviewView();
  provider.resolveWebviewView(view);
  provider.addTag("Spare");
  provider.addTag("Start");
  const updates = () => view.postedMessages.filter((m) => m.type === "update");

  provider.updateTrace({ Spare: false, Start: false }, {}, {}, {}, {}, [
    { address: "C2", tag: "Spare", value: true },
    { address: "TD5", tag: null, value: 7 },
  ]);
  assert.deepEqual(updates().at(-1).waiting, { Spare: true });

  // A trace event carries no waiting list, so the last one stays.
  provider.updateTrace({ Spare: false, Start: false }, {}, {}, {}, {});
  assert.deepEqual(updates().at(-1).waiting, { Spare: true });

  provider.updateTrace({ Spare: false, Start: false }, {}, {}, {}, {}, []);
  assert.deepEqual(updates().at(-1).waiting, {});
});

test("the webview shows a waiting force as forced, so Unforce removes it", () => {
  const html = new PyrungDataViewProvider()._html();
  assert.match(html, /const waits = Boolean\(msg\.waiting\) && tag in msg\.waiting;/);
  assert.match(html, /updateForceState\(entry, tag in msg\.forces \|\| waits, waits\);/);
  assert.match(html, /entry\.row\.classList\.toggle\("waiting", isWaiting\);/);
});
