// Build the Debug Console lines that the Data View sends through the DAP `evaluate` request.
// Each change then goes through the console, so a `record` running in the session keeps it.

const QUOTES = ['"', "'"];

// The console's `patch` splits its line at spaces. A word that starts with a quote ends at
// the first matching quote that a space or the line end follows. Any other quote is an
// ordinary character. The adapter then reads a word in matching quotes as text.
function quoteText(text) {
  for (const quote of QUOTES) {
    if (!text.includes(quote)) return quote + text + quote;
  }
  // With no space, the console reads the whole word, so any quote inside is kept.
  if (!/\s/.test(text)) return '"' + text + '"';
  return null;
}

// Return the console word for *value*, or null when `patch` cannot read it back unchanged.
// Text always goes in quotes. Without them, "5" typed into a Char would reach the adapter
// as the number 5, and "true" as a bool.
function valueWord(value) {
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    // A Real field turns "1e400" into Infinity, which no PLC tag can hold.
    if (!Number.isFinite(value)) throw new Error(`The value must be a finite number, not ${value}.`);
    return String(value);
  }
  if (typeof value === "string") return quoteText(value);
  throw new Error("The value must be a bool, a number or text.");
}

// Return the console word for the tag *tag*. A name that holds a space, or starts with a
// quote, goes in quotes, as quote_name in pyrung/dap/console.py writes it.
function tagWord(tag) {
  if (typeof tag !== "string" || tag === "") {
    throw new Error(`The console cannot name the tag '${tag}'.`);
  }
  if (!/\s/.test(tag) && !QUOTES.includes(tag[0])) return tag;
  const quote = tag.includes('"') ? "'" : '"';
  if (tag.includes(quote)) {
    throw new Error(
      `The console cannot name the tag '${tag}'. ` +
        "The name needs quotes and holds both kinds of quote, so no quotes can hold it."
    );
  }
  return quote + tag + quote;
}

function forceCommand(tag, value) {
  // `force` reads the rest of its line as the value, so double quotes hold any text.
  const word = typeof value === "string" ? '"' + value + '"' : valueWord(value);
  return `force ${tagWord(tag)} ${word}`;
}

function unforceCommand(tag) {
  return `unforce ${tagWord(tag)}`;
}

// Return one `patch` line for every tag in *patches*, so the next scan applies them together.
function patchCommand(patches) {
  const words = ["patch"];
  for (const [tag, value] of Object.entries(patches)) {
    const word = valueWord(value);
    if (word === null) {
      throw new Error(
        `The value for ${tag} holds a space and both kinds of quote, ` +
          "so the console cannot read it. Remove one kind of quote."
      );
    }
    words.push(tagWord(tag), word);
  }
  return words.join(" ");
}

// Return the lines that tell the user which tags a patch skipped, or null if it skipped none.
// The console's own patch reply writes the same lines (_skipped_text in pyrung/dap/console.py).
function skippedTagsText(body) {
  const unreached = body && Array.isArray(body.unreached) ? body.unreached : [];
  const unknown = body && Array.isArray(body.unknown) ? body.unknown : [];
  const noRung = unreached.filter((tag) => !unknown.includes(tag));
  const lines = [];
  if (unknown.length > 0) {
    const plural = unknown.length > 1 ? "s" : "";
    lines.push(`Skipped unknown tag${plural}: ${unknown.join(", ")}`);
  }
  if (noRung.length > 0) {
    const them = noRung.length > 1 ? "them" : "it";
    lines.push(`Skipped ${noRung.join(", ")} because no rung uses ${them}.`);
  }
  return lines.length > 0 ? lines.join("\n") : null;
}

module.exports = {
  forceCommand,
  patchCommand,
  quoteText,
  skippedTagsText,
  unforceCommand,
  valueWord,
};
