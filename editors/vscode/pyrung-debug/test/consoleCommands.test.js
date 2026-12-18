const test = require("node:test");
const assert = require("node:assert/strict");

const {
  forceCommand,
  patchCommand,
  skippedTagsText,
  unforceCommand,
  valueWord,
} = require("../consoleCommands");

// tests/dap/test_data_view_console.py sends these same lines to the adapter and checks the
// value that each one sets. Keep the two lists the same.
test("each value becomes the console word that reads back as that value", () => {
  assert.equal(valueWord(true), "true");
  assert.equal(valueWord(false), "false");
  assert.equal(valueWord(5), "5");
  assert.equal(valueWord(-2.5), "-2.5");
  assert.equal(valueWord(1e21), "1e+21");
  // Text keeps its quotes, so "5" stays text and "true" stays text.
  assert.equal(valueWord("5"), '"5"');
  assert.equal(valueWord("true"), '"true"');
  assert.equal(valueWord(" "), '" "');
  assert.equal(valueWord("a b"), '"a b"');
  assert.equal(valueWord('"'), `'"'`);
  assert.equal(valueWord('say "hi" now'), `'say "hi" now'`);
  assert.equal(valueWord("'"), `"'"`);
  assert.equal(valueWord(`it's"`), `"it's""`);
});

test("text with a space and both kinds of quote has no word that patch reads back", () => {
  assert.equal(valueWord(`it's "a"`), null);
  assert.throws(
    () => patchCommand({ Sep: `it's "a"` }),
    /The value for Sep holds a space and both kinds of quote/
  );
});

test("force reads the rest of its line, so double quotes hold any text", () => {
  assert.equal(forceCommand("Sep", `it's "a"`), `force Sep "it's "a""`);
  assert.equal(forceCommand("Button", true), "force Button true");
  assert.equal(forceCommand("Level", 9), "force Level 9");
  assert.equal(forceCommand("Sep", "5"), 'force Sep "5"');
});

test("unforce names the tag", () => {
  assert.equal(unforceCommand("Button"), "unforce Button");
});

test("one patch line holds every tag, so the next scan applies them together", () => {
  assert.equal(
    patchCommand({ Button: true, Level: 5, Sep: "a b" }),
    'patch Button true Level 5 Sep "a b"'
  );
});

test("a tag name that holds a space or starts with a quote goes in quotes", () => {
  assert.equal(forceCommand("Pump 1", true), 'force "Pump 1" true');
  assert.equal(unforceCommand("Pump 1"), 'unforce "Pump 1"');
  assert.equal(patchCommand({ "Pump 1": 5 }), 'patch "Pump 1" 5');
  assert.equal(unforceCommand('"Quoted'), `unforce '"Quoted'`);
  assert.equal(unforceCommand("'Quoted"), `unforce "'Quoted"`);
  assert.equal(unforceCommand(`Bob's PB`), `unforce "Bob's PB"`);
});

test("a tag name the console cannot type is refused before anything is sent", () => {
  for (const tag of ["", `Bob's "PB"`]) {
    assert.throws(() => forceCommand(tag, true), /The console cannot name the tag/);
    assert.throws(() => unforceCommand(tag), /The console cannot name the tag/);
    assert.throws(() => patchCommand({ [tag]: true }), /The console cannot name the tag/);
  }
});

test("a value of another type is refused", () => {
  assert.throws(() => valueWord(null), /The value must be a bool, a number or text/);
  assert.throws(() => valueWord(undefined), /The value must be a bool, a number or text/);
});

test("a number that is not finite is refused, as the request refused it", () => {
  for (const value of [Infinity, -Infinity, Number("1e400"), NaN]) {
    assert.throws(() => valueWord(value), /The value must be a finite number/);
    assert.throws(() => forceCommand("Level", value), /The value must be a finite number/);
    assert.throws(() => patchCommand({ Level: value }), /The value must be a finite number/);
  }
});

test("the skipped tags read as the console reports them", () => {
  assert.equal(skippedTagsText({ unreached: [] }), null);
  assert.equal(skippedTagsText({}), null);
  assert.equal(skippedTagsText(undefined), null);
  assert.equal(
    skippedTagsText({ unreached: ["Nope"], unknown: ["Nope"] }),
    "Skipped unknown tag: Nope"
  );
  assert.equal(
    skippedTagsText({ unreached: ["Nope", "Gone"], unknown: ["Nope", "Gone"] }),
    "Skipped unknown tags: Nope, Gone"
  );
  assert.equal(
    skippedTagsText({ unreached: ["Spare"], unknown: [] }),
    "Skipped Spare because no rung uses it."
  );
  assert.equal(
    skippedTagsText({ unreached: ["C2", "Nope", "Spare"], unknown: ["Nope"] }),
    "Skipped unknown tag: Nope\nSkipped C2, Spare because no rung uses them."
  );
});
