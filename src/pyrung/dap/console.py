"""Console command dispatcher for the DAP REPL.

Each verb is registered in a module-level registry. The dispatcher
looks up the verb and delegates. All handlers run under the adapter's
``_state_lock`` — they must NOT call handler entry points that also
acquire it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import MAXYEAR, datetime
from itertools import pairwise
from typing import Any

from pyrung.core import AvoidCheckError
from pyrung.core.analysis.graph import NO_NEXT_STEP
from pyrung.core.state import value_changed
from pyrung.core.system_points import SYSTEM_TAGS_BY_NAME, WRITABLE_SYSTEM_TAG_NAMES
from pyrung.core.time_mode import run_for_deadline
from pyrung.dap.execution_flow import in_stop, restart_from_stop_locked, scans_ended_body

# grammar.py reads this registry, but only from inside command_grammar() — so
# importing it here at module level does not cycle.
from pyrung.dap.grammar import Slot

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]


@dataclass(frozen=True)
class ConsoleResult:
    """Return value from a console command."""

    text: str
    events: list[tuple[str, dict[str, Any] | None]] = field(default_factory=list)
    #: Extra fields for the evaluate response body, for clients that read data.
    body: dict[str, Any] = field(default_factory=dict)
    #: True when a breakpoint ended the command early.  ``replay`` stops when it is True.
    #: Every step sends a "stopped" event, so the event alone cannot show a breakpoint.
    hit_breakpoint: bool = False


@dataclass(frozen=True)
class CommandEntry:
    """One registered console command."""

    handler: Callable[..., ConsoleResult]
    usage: str = ""
    group: str = ""
    hint: str = ""
    #: Declared argument grammar. ``None`` means "derive it from ``usage``" —
    #: right for most commands. Declare it when the prose is ambiguous, and read
    #: the result through :func:`pyrung.dap.grammar.command_grammar`.
    slots: tuple[Slot, ...] | None = None


_REGISTRY: dict[str, CommandEntry] = {}


def register(
    verb: str,
    *,
    usage: str = "",
    group: str = "",
    hint: str = "",
    slots: tuple[Slot, ...] | None = None,
) -> Callable[..., Any]:
    def decorator(fn: Callable[..., ConsoleResult]) -> Callable[..., ConsoleResult]:
        _REGISTRY[verb] = CommandEntry(fn, usage, group, hint, slots)
        return fn

    return decorator


_GROUP_ORDER = ["execution", "data", "analysis", "capture", ""]

_GROUP_LAYOUT: dict[str, list[str | None]] = {
    "analysis": [
        "check",
        None,
        "dataview",
        "downstream",
        "upstream",
        "structures",
        None,
        "cause",
        "effect",
        "recovers",
        "why",
        "how",
        None,
        "simplified",
    ],
}


def _format_grouped_help() -> str:
    verb_groups: dict[str, list[str]] = {g: [] for g in _GROUP_ORDER}
    for verb, entry in sorted(_REGISTRY.items()):
        verb_groups.setdefault(entry.group, []).append(verb)
    usage_by_verb = {v: (e.usage or v) for v, e in _REGISTRY.items()}
    hint_by_verb = {v: e.hint for v, e in _REGISTRY.items() if e.hint}
    lines: list[str] = []
    for group in _GROUP_ORDER:
        verbs = verb_groups.get(group)
        if not verbs:
            continue
        if lines:
            lines.append("")
        lines.append(f"{group}:" if group else "other:")
        layout = _GROUP_LAYOUT.get(group)
        if layout:
            for item in layout:
                if item is None:
                    lines.append("")
                else:
                    lines.append(_format_verb_line(usage_by_verb[item], hint_by_verb.get(item)))
        else:
            for verb in verbs:
                lines.append(_format_verb_line(usage_by_verb[verb], hint_by_verb.get(verb)))
    return "\n".join(lines)


def _format_verb_line(usage: str, hint: str | None) -> str:
    base = f"  {usage}"
    if not hint:
        return base
    pad = max(2, 56 - len(base))
    return f"{base}{' ' * pad}{hint}"


# A quote opens after a space or a punctuation mark, so the one in "don't" is an ordinary
# character.  So is a quote with no partner, and one whose partner touches a letter, a digit
# or another quote.
_LINE_PARTS = re.compile(
    r"""
      (?P<comment> (?<!\S) \# (?!\S) .* )
    | ;
    | (?<![\w"']) (["']) (?: (?!\2). )* \2 (?![\w"'])
    """,
    re.VERBOSE,
)


def strip_comment(line: str) -> str:
    """Return the console *line* without the comment at its end.

    A ``#`` starts a comment when it has a space or an end of the line on both sides and is
    not inside quotes.  Call this where a line comes in, before anything reads the line.  The
    commands and the recording then never see a comment.
    """
    return _LINE_PARTS.sub(lambda match: match[0] if match["comment"] is None else "", line).strip()


def split_commands(line: str) -> list[str]:
    """Split a typed line such as ``step 5; get Motor  # look`` into its commands.

    The list has no comment and no empty command.  A ``;`` inside quotes does not split the
    line.
    """
    line = strip_comment(line)
    ends = [match.start() for match in _LINE_PARTS.finditer(line) if match[0] == ";"]
    commands = (line[a + 1 : b].strip() for a, b in pairwise([-1, *ends, len(line)]))
    return [command for command in commands if command]


def dispatch(adapter: Any, expression: str, *, provenance: str = "console") -> ConsoleResult:
    """Run the console line *expression*.  The caller calls :func:`strip_comment` first."""
    from pyrung.dap.capture import capture_hook, capture_mark  # capture imports this module

    parts = expression.strip().split()
    if not parts:
        raise adapter.DAPAdapterError("Empty command")
    verb = parts[0].lower()
    entry = _REGISTRY.get(verb)
    if entry is None:
        known = ", ".join(sorted(_REGISTRY))
        raise adapter.DAPAdapterError(
            f"Unknown command '{verb}'. Available: {known}. "
            "To watch a condition such as Motor == 1, add it to the Watch panel."
        )
    mark = capture_mark(adapter)
    result = entry.handler(adapter, expression)
    capture_hook(adapter, verb, expression, provenance=provenance, mark=mark, result=result)
    return result


def format_literal(value: bool | int | float | str) -> str:
    """Return *value* as console text that a command reads back as the same value.

    Text gets quotes, so a ``"5"`` or a ``"true"`` stays text.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    quote = "'" if '"' in value else '"'
    return f"{quote}{value}{quote}"


# ---------------------------------------------------------------------------
# Existing verbs (migrated from stack_variables_evaluate)
# ---------------------------------------------------------------------------


@register("get", usage="get <tag> [tag2 ...]", group="data")
def _cmd_get(adapter: Any, expression: str) -> ConsoleResult:
    names = tag_arguments(expression)
    if not names:
        raise adapter.DAPAdapterError("Usage: get <tag> [tag2 ...]")
    runner = adapter._require_runner_locked()
    missing = object()
    lines: list[str] = []
    for name in names:
        value = runner.live_value(name, missing)
        if value is missing:
            raise adapter.DAPAdapterError(f"Unknown tag '{name}'.")
        lines.append(f"{name} = {value!r}")
    return ConsoleResult("\n".join(lines))


@register("force", usage="force <tag> <value>", group="data")
def _cmd_force(adapter: Any, expression: str) -> ConsoleResult:
    from pyrung.dap.handlers.force_patch import force_body_locked, force_locked, force_text

    parts = expression.strip().split(None, 1)
    words = name_words(parts[1]) if len(parts) > 1 else []
    # The value is the rest of the line, so it may hold spaces without quotes.
    rest = parts[1][len(words[0]) :].strip() if words else ""
    if not rest:
        raise adapter.DAPAdapterError("Usage: force <tag> <value>. Put quotes around a #.")
    tag = unquote_name(words[0])
    value = adapter._parse_literal(rest)
    outcome = force_locked(adapter, tag, value)
    return ConsoleResult(force_text(tag, outcome), body=force_body_locked(adapter, outcome))


@register("unforce", usage="unforce <tag>", group="data")
def _cmd_unforce(adapter: Any, expression: str) -> ConsoleResult:
    from pyrung.dap.handlers.force_patch import unforce_body_locked, unforce_locked

    names = tag_arguments(expression)
    if len(names) != 1:
        raise adapter.DAPAdapterError("Usage: unforce <tag>")
    tag = names[0]
    outcome = unforce_locked(adapter, tag)
    if not outcome.removed:
        text = f"{tag} was not forced"
    elif outcome.waiting:
        text = f"Removed the waiting force on {tag}"
    else:
        text = f"Removed force {tag}"
    return ConsoleResult(text, body=unforce_body_locked(adapter, outcome))


@register("clear_forces", usage="clear_forces", group="data")
def _cmd_clear_forces(adapter: Any, expression: str) -> ConsoleResult:
    from pyrung.dap.handlers.force_patch import clear_forces_body_locked, clear_forces_locked

    words = name_words(expression)[1:]
    hint = f"It clears every force. To clear one, type unforce {words[0]}." if words else ""
    refuse_words(adapter, "clear_forces", words, hint)
    clear_forces_locked(adapter)
    return ConsoleResult("Cleared all forces", body=clear_forces_body_locked(adapter))


# ---------------------------------------------------------------------------
# New state-mutation verbs
# ---------------------------------------------------------------------------

_PATCH_USAGE = (
    "Usage: patch <tag> <value> [<tag> <value> ...]. "
    "Put quotes around a tag name or a value that holds a space, and around a #."
)


def _split_words(text: str) -> list[str]:
    """Split *text* at spaces, keeping a quoted value with spaces as one word.

    A word keeps its quotes, so ``_parse_literal`` still reads ``"5"`` as text.  A quote
    with no closing quote before a space or the end is an ordinary character, so a
    ``patch Ch '`` still patches one quote character.
    """
    words: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i].isspace():
            i += 1
            continue
        if text[i] in "'\"":
            close = text.find(text[i], i + 1)
            if close != -1 and (close + 1 == n or text[close + 1].isspace()):
                words.append(text[i : close + 1])
                i = close + 1
                continue
        end = i
        while end < n and not text[end].isspace():
            end += 1
        words.append(text[i:end])
        i = end
    return words


_QUOTES = "'\""


def quoted_name(word: str) -> tuple[str, str, str] | None:
    """Split *word* into a ``~``, the tag name between its quotes, and the text after them.

    Return None when *word* has no name in quotes.  ``~"Start PB":1`` splits into ``~``,
    ``Start PB`` and ``:1``.
    """
    prefix = "~" if word.startswith("~") else ""
    body = word[len(prefix) :]
    if not body or body[0] not in _QUOTES:
        return None
    close = body.find(body[0], 1)
    if close == -1:
        return None
    return prefix, body[1:close], body[close + 1 :]


def name_words(text: str) -> list[str]:
    """Split *text* at spaces, keeping a tag name in quotes as part of one word.

    A quote at the start of a word, or after a ``~``, runs to the matching quote, and the
    word goes on to the next space.  So ``cause "Start PB"@5`` holds two words.  A quote
    with no matching quote is an ordinary character, as it is in ``patch``.
    """
    words: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i].isspace():
            i += 1
            continue
        end = i + 1 if text[i] == "~" else i
        if end < n and text[end] in _QUOTES:
            close = text.find(text[end], end + 1)
            if close != -1:
                end = close + 1
        while end < n and not text[end].isspace():
            end += 1
        words.append(text[i:end])
        i = end
    return words


def unquote_name(word: str) -> str:
    """Return the tag name that the console *word* names, without its quotes."""
    parts = quoted_name(word)
    if parts is None or parts[0] or parts[2]:
        return word
    return parts[1]


def quote_name(name: str) -> str:
    """Return *name* as a console word that :func:`unquote_name` reads back as *name*.

    A name that holds a space, or starts with a quote, gets quotes.  Any other name is
    written as it is, so recordings of such names do not change.  No word can name a tag
    that holds a space and both kinds of quote.
    """
    if not name or (name[0] not in _QUOTES and not any(ch.isspace() for ch in name)):
        return name
    quote = "'" if '"' in name else '"'
    return f"{quote}{name}{quote}"


def tag_arguments(expression: str) -> list[str]:
    """Return the tag names that follow the verb of *expression*."""
    return [unquote_name(word) for word in name_words(expression)[1:]]


def _one_word(adapter: Any, expression: str) -> str:
    """Return the only word after the verb of *expression*, or refuse the line.

    An ignored word can ask for something else, as in ``cause Motor to=false``.
    """
    verb, *words = name_words(expression)
    if len(words) == 1:
        return words[0]
    verb = verb.lower()
    usage = _REGISTRY[verb].usage
    if not words:
        raise adapter.DAPAdapterError(f"Usage: {usage}")
    hint = "Put a name that holds a space in quotes."
    if ":value" in usage:
        forms = f"{verb} Motor@5 or {verb} Motor:false"
        hint = f"Write a scan or a value right after the tag, as in {forms}. {hint}"
    raise adapter.DAPAdapterError(f"{verb} takes one tag. {hint} Usage: {usage}")


def refuse_words(adapter: Any, verb: str, words: list[str], hint: str = "") -> None:
    """Refuse a line of *verb* that holds *words*, which the command does not use."""
    if words:
        parts = (
            f"{verb} does not use '{' '.join(words)}'.",
            hint,
            f"Usage: {_REGISTRY[verb].usage}",
        )
        raise adapter.DAPAdapterError(" ".join(part for part in parts if part))


@register(
    "patch",
    usage="patch <tag> <value> [<tag> <value> ...]",
    group="data",
    # The grammar has no slot for a repeating pair, so it describes the first pair only.
    slots=(Slot(kind="tag", label="tag"), Slot(kind="value", label="value")),
)
def _cmd_patch(adapter: Any, expression: str) -> ConsoleResult:
    from pyrung.dap.handlers.force_patch import patch_body_locked, patch_locked

    words = _split_words(expression)[1:]
    if not words or len(words) % 2:
        raise adapter.DAPAdapterError(_PATCH_USAGE)
    values: dict[str, bool | int | float | str] = {}
    for word, raw_value in zip(words[::2], words[1::2], strict=True):
        tag = unquote_name(word)
        if tag in values:
            raise adapter.DAPAdapterError(f"patch names {tag} twice.")
        values[tag] = adapter._parse_literal(raw_value)
    outcome = patch_locked(adapter, values)
    text = "Patched " + ", ".join(f"{tag}={held!r}" for tag, held in outcome.held.items())
    body = patch_body_locked(adapter, outcome)
    return ConsoleResult(text + _skipped_text(body), body=body)


@register("continue", usage="continue", group="execution")
def _cmd_continue(adapter: Any, _expression: str) -> ConsoleResult:
    from pyrung.dap.execution_flow import start_worker_locked

    adapter._require_runner_locked()
    if not start_worker_locked(adapter):
        raise adapter.DAPAdapterError("Already running")
    return ConsoleResult("Continuing")


@register("pause", usage="pause", group="execution")
def _cmd_pause(adapter: Any, _expression: str) -> ConsoleResult:
    from pyrung.dap.execution_flow import request_pause

    if not adapter._thread_running_locked():
        raise adapter.DAPAdapterError("Not running")
    request_pause(adapter, finish_scan=True)
    return ConsoleResult("Pausing after current scan")


_MODE_USAGE = 'Usage: mode [run|stop] [{"forces": {<tag>: <value>}, "patches": {<tag>: <value>}}]'


def json_argument(adapter: Any, text: str, keys: tuple[str, ...], usage: str) -> dict[str, Any]:
    """Return the JSON object in *text*.

    Refuse with *usage* anything that is not a JSON object, or an object with a key
    outside *keys*.  A misspelt key would otherwise be ignored, and the command would
    change less than the user asked for.
    """
    try:
        value = json.loads(text)
    except ValueError:
        raise adapter.DAPAdapterError(usage) from None
    if not isinstance(value, dict) or not set(value) <= set(keys):
        raise adapter.DAPAdapterError(usage)
    return value


def _skipped_text(body: dict[str, Any]) -> str:
    """Return the lines that name the patch targets that *body* skipped, typos first.

    ``skippedTagsText`` in the VS Code extension writes the same lines, so keep the two
    alike.
    """
    unknown: list[str] = body["unknown"]
    no_rung = [target for target in body["unreached"] if target not in unknown]
    text = ""
    if unknown:
        plural = "s" if len(unknown) > 1 else ""
        text += f"\nSkipped unknown tag{plural}: {', '.join(unknown)}"
    if no_rung:
        them = "them" if len(no_rung) > 1 else "it"
        text += f"\nSkipped {', '.join(no_rung)} because no rung uses {them}."
    return text


def parse_mode_line(adapter: Any, expression: str) -> tuple[str | None, Any, Any]:
    """Return the mode, forces and patches of a ``mode`` line.

    The mode is None for ``mode`` alone, which only reads the mode.  The check needs no
    lock, so the console runs it before it pauses a running worker.
    """
    from pyrung.dap.handlers.simulation import parse_mode_overrides

    parts = expression.strip().split(None, 2)
    if len(parts) == 1:
        return None, None, None
    mode = parts[1].lower()
    if mode not in ("run", "stop"):
        raise adapter.DAPAdapterError(_MODE_USAGE)
    if len(parts) == 2:
        return mode, None, None
    raw = json_argument(adapter, parts[2], ("forces", "patches"), _MODE_USAGE)
    forces, patches = parse_mode_overrides(adapter, raw.get("forces"), raw.get("patches"))
    return mode, forces, patches


@register("mode", usage="mode [run|stop] [<json>]", group="execution", hint="(PLC RUN/STOP mode)")
def _cmd_mode(adapter: Any, expression: str) -> ConsoleResult:
    from pyrung.dap.handlers.simulation import change_mode_locked, mode_body_locked

    mode, forces, patches = parse_mode_line(adapter, expression)
    runner = adapter._require_runner_locked()
    if mode is None:
        return ConsoleResult(f"Mode: {runner.mode.upper()}", body=mode_body_locked(adapter))
    body = change_mode_locked(adapter, mode, forces, patches, typed=expression)
    skipped = _skipped_text(body)
    # The console pauses the worker before this verb runs, but a replayed recording
    # dispatches without pausing, so the worker may still be running here.
    if mode == "stop" and adapter._pending_stop:
        return ConsoleResult("Pausing, then entering STOP" + skipped, body=body)
    return ConsoleResult(f"Mode: {runner.mode.upper()}" + skipped, body=body)


@register(
    "speed",
    usage="speed [N|max]",
    group="execution",
    hint="(1 = real time; 0 or max = unpaced)",
    slots=(Slot(kind="text", label="N|max", required=False),),
)
def _cmd_speed(adapter: Any, expression: str) -> ConsoleResult:
    from pyrung.dap.handlers.simulation import parse_speed

    parts = expression.strip().split()
    if len(parts) > 2:
        raise adapter.DAPAdapterError("Usage: speed [N|max]")
    if len(parts) == 2:
        if parts[1].lower() == "max":
            raw: Any = 0.0
        else:
            try:
                raw = float(parts[1])
            except ValueError:
                raw = parts[1]
        adapter._speed = parse_speed(adapter, raw, prefix="speed")
    speed = adapter._speed
    if speed <= 0:
        return ConsoleResult("Speed: unpaced", body={"speed": speed})
    return ConsoleResult(f"Speed: {speed:g}x real time", body={"speed": speed})


_RTC_USAGE = "rtc [YYYY-MM-DD] [HH:MM[:SS]]"

#: What ``rtc`` accepts, as ``strptime`` formats.
_RTC_FORMS = ("%H:%M:%S", "%H:%M", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")


def _parse_rtc(adapter: Any, text: str, now: datetime) -> datetime:
    """Return the date and time in *text*, taking the part that it leaves out from *now*."""
    for form in _RTC_FORMS:
        try:
            given = datetime.strptime(text, form)
        except ValueError:
            continue
        if given.year == MAXYEAR:
            # The clock would run past the last date that Python can hold.
            raise adapter.DAPAdapterError(f"rtc cannot set the year {MAXYEAR}")
        return datetime.combine(
            given.date() if "%Y" in form else now.date(),
            given.time() if "%H" in form else now.time(),
        )
    raise adapter.DAPAdapterError(
        f"'{text}' is not a valid date or time. Usage: {_RTC_USAGE}, such as "
        "rtc 2026-12-31, rtc 17:59 or rtc 2026-12-31 23:59:50"
    )


@register(
    "rtc",
    usage=_RTC_USAGE,
    group="execution",
    hint="(the PLC's date and time)",
    # Declare the slots, because the derived grammar would offer YYYY-MM-DD as a literal word.
    slots=(
        Slot(kind="text", label="YYYY-MM-DD", required=False),
        Slot(kind="text", label="HH:MM[:SS]", required=False),
    ),
)
def _cmd_rtc(adapter: Any, expression: str) -> ConsoleResult:
    from pyrung.dap.handlers.simulation import clock_body_locked, clock_locked, set_clock_locked

    text = " ".join(expression.split()[1:])
    if text:
        set_clock_locked(adapter, _parse_rtc(adapter, text, clock_locked(adapter)))
    body = clock_body_locked(adapter)
    return ConsoleResult(f"Clock: {body['rtc'].replace('T', ' ')}", body=body)


@register("stop", usage="stop", group="execution", hint="(ends a running run, step, how or replay)")
def _cmd_stop(adapter: Any, _expression: str) -> ConsoleResult:
    # The adapter and ``pyrung live`` answer a stop before it reaches dispatch, because
    # the command that it ends holds the state lock.  A line that reaches dispatch, such
    # as a replayed one, runs under that lock, so no other console command is running.
    return ConsoleResult("Nothing running.")


@register("step", usage="step [N]", group="execution")
def _cmd_step(adapter: Any, expression: str) -> ConsoleResult:
    parts = expression.split()
    n = 1
    if len(parts) > 1:
        try:
            n = int(parts[1])
        except ValueError as exc:
            raise adapter.DAPAdapterError(
                f"step count must be an integer, got '{parts[1]}'"
            ) from exc
    if n < 1:
        raise adapter.DAPAdapterError("step count must be >= 1")
    refuse_words(adapter, "step", _after_count(parts[2:]))

    adapter._assert_can_step_locked()
    with stop_if_scans_ran(adapter):
        ran = _run_scans(adapter, lambda scans: scans < n)
    return _scans_result(
        adapter, ran, f"Stepped {ran.scans} scan(s), now at scan {_now_at_scan(adapter)}"
    )


@register(
    "run",
    usage="run <N | duration> | run until <expression> within <N | duration>",
    group="execution",
    # Declare the slots, because the derived grammar would keep only the first form.
    slots=(
        Slot(kind="text", label="N | duration", required=False),
        Slot(kind="expression", label="expression", required=False, keyword="until"),
        Slot(kind="text", label="N | duration", required=False, keyword="within"),
    ),
)
def _cmd_run(adapter: Any, expression: str) -> ConsoleResult:
    parts = expression.strip().split()
    if len(parts) < 2:
        raise adapter.DAPAdapterError(
            "Usage: run <scans> or run <duration> (e.g. run 10, run 500ms), "
            "or run until <expression> within <scans or duration>"
        )
    with stop_if_scans_ran(adapter):
        if parts[1].lower() == "until":
            return _run_until(adapter, expression.strip().split(None, 2)[2:])
        cycles, seconds = _run_limit(adapter, parts[1:])
        adapter._assert_can_step_locked()
        runner = adapter._require_runner_locked()
        if cycles is not None:
            return _run_cycles(adapter, runner, cycles)
        return _run_duration(adapter, runner, seconds)


def _run_limit(adapter: Any, tokens: list[str]) -> tuple[int | None, float]:
    """Parse ``10``, ``10 scans``, ``500ms`` or ``2 s`` as a scan count or a number of seconds."""
    spec = _run_spec(tokens)
    rest = tokens[1 if tokens[:1] == [spec] else 2 :]
    hint = "Write a time as one word, such as 10s or 1min30s."
    try:
        cycles = int(spec)
    except ValueError:
        pass
    else:
        refuse_words(adapter, "run", _after_count(rest), hint)
        return cycles, 0.0

    from pyrung.core.physical import parse_duration

    try:
        ms = parse_duration(spec)
    except ValueError as exc:
        raise adapter.DAPAdapterError(
            f"Cannot read '{spec}' as a scan count or a duration. Write a number such as 10, or a time such as 500ms."
        ) from exc
    refuse_words(adapter, "run", rest, hint)
    return None, ms / 1000.0


def _after_count(words: list[str]) -> list[str]:
    """Return the words after a scan count, without the word ``scans`` that may follow it."""
    return words[1:] if words and words[0].lower() in ("scan", "scans") else words


_WITHIN_RE = re.compile(r"\s+within\s+", re.IGNORECASE)


def _run_until(adapter: Any, rest: list[str]) -> ConsoleResult:
    from pyrung.dap.handlers.stack_variables_evaluate import (
        condition_predicate,
        parse_known_condition,
    )

    text = rest[0].strip() if rest else ""
    splits = list(_WITHIN_RE.finditer(text))
    if not splits or not text[: splits[-1].start()].strip():
        raise adapter.DAPAdapterError(
            "Usage: run until <expression> within <scans or duration> "
            "(e.g. run until Done within 500, run until Done within 2 s)"
        )
    condition = text[: splits[-1].start()].strip()
    cycles, seconds = _run_limit(adapter, text[splits[-1].end() :].split())
    if cycles is not None and cycles < 1:
        raise adapter.DAPAdapterError("The scan count must be 1 or more.")
    if cycles is None and seconds <= 0:
        raise adapter.DAPAdapterError("duration must be positive")

    runner = adapter._require_runner_locked()
    holds = condition_predicate(
        adapter, parse_known_condition(adapter, runner.current_state, condition)
    )
    adapter._assert_can_step_locked()
    held = holds(runner.current_state)
    if not held:
        restart_from_stop_locked(adapter)  # The restart sets the clock back to 0.
    start_time = runner.current_state.timestamp
    deadline = None if cycles is not None else run_for_deadline(start_time, seconds, runner.dt)

    scans = 0
    hit_bp = False
    stopped = False
    while not (held or hit_bp or stopped):
        out_of_scans = cycles is not None and scans >= cycles
        out_of_time = deadline is not None and runner.current_state.timestamp >= deadline
        # A breakpoint or a ``stop`` also ends a replay, but the PLC's own STOP does not.  A
        # wait that the STOP cut short has to fail, or a replay would pass it.
        plc_stopped = scans > 0 and in_stop(adapter)
        if out_of_scans or out_of_time or plc_stopped:
            elapsed = runner.current_state.timestamp - start_time
            when = " when the PLC entered STOP," if plc_stopped else ""
            raise adapter.DAPAdapterError(
                f"run until: {condition} still false{when} after {scans} scan(s) ({elapsed:.3f}s)"
            )
        hit_bp = _scan_hits_breakpoint(adapter)
        scans += 1
        held = holds(runner.current_state)
        stopped = not held and not in_stop(adapter) and _stop_requested(adapter)

    elapsed = runner.current_state.timestamp - start_time
    outcome = f", {condition} is true" if held and not hit_bp else ""
    return _scans_result(
        adapter,
        _Ran(scans, hit_bp, stopped),
        f"Ran {scans} scan(s) ({elapsed:.3f}s elapsed), "
        f"now at scan {_now_at_scan(adapter)}{outcome}",
    )


def queue_stop_for_error(adapter: Any, error: Any) -> None:
    """Queue a "stopped" event for the scans that a failing command ran.

    This sets a mark on *error*, so a surrounding ``replay`` does not queue a second event.
    """
    if getattr(error, "stop_queued", False):
        return
    adapter._enqueue_internal_event("stopped", scans_ended_body(adapter, "step"))
    error.stop_queued = True


def scan_mark(adapter: Any) -> tuple[Any, int | None, int]:
    """Return a mark of the last finished scan.

    A caller later passes the mark to ``scans_ran_since`` to tell whether any scan has run
    since the mark was taken.  The mark includes the runner, because a ``reload`` replaces
    the runner and may restart the scan id.  It includes the session's count of scans,
    because a PLC that restarts from STOP can end at the scan id that it started from.
    """
    runner = adapter._runner
    scan_id = None if runner is None else runner.current_state.scan_id
    return runner, scan_id, adapter._session.scans_committed


def scans_ran_since(adapter: Any, mark: tuple[Any, int | None, int]) -> bool:
    runner, scan_id, scans = scan_mark(adapter)
    return runner is not mark[0] or (scan_id, scans) != mark[1:]


@contextmanager
def stop_if_scans_ran(adapter: Any) -> Iterator[None]:
    """Queue a stop when a command fails after it ran scans.

    An error answer carries no events.  Without the stop, the client's view stays on the
    old scan.
    """
    mark = scan_mark(adapter)
    try:
        yield
    except Exception as exc:
        if scans_ran_since(adapter, mark):
            queue_stop_for_error(adapter, exc)
        raise


def _stop_requested(adapter: Any) -> bool:
    # A run keeps the scans it already ran, so a stop ends it like a breakpoint does,
    # not with an error.  A stop sets the flag from outside the state lock.
    cancel = getattr(adapter, "_cancel", None)
    return cancel is not None and cancel.requested


def _run_cycles(adapter: Any, runner: Any, cycles: int) -> ConsoleResult:
    if cycles < 1:
        raise adapter.DAPAdapterError("The scan count must be 1 or more.")
    ran = _run_scans(adapter, lambda scans: scans < cycles)
    return _scans_result(
        adapter, ran, f"Ran {ran.scans} scan(s), now at scan {_now_at_scan(adapter)}"
    )


@dataclass(frozen=True)
class _Ran:
    """The scans that a command ran, and what ended it early."""

    scans: int
    hit_breakpoint: bool
    #: True when the user typed ``stop``.
    stopped: bool


def _run_scans(adapter: Any, wants_more: Callable[[int], bool]) -> _Ran:
    """Run scans while *wants_more* returns True for the number of scans run so far.

    A breakpoint, a ``stop`` or a scan in which the PLC enters STOP ends the run early.
    """
    scans = 0
    while wants_more(scans):
        hit_bp = _scan_hits_breakpoint(adapter)
        scans += 1
        stopped = _stop_requested(adapter)
        if hit_bp or stopped or in_stop(adapter):
            return _Ran(scans, hit_bp, stopped)
    return _Ran(scans, False, False)


def _scans_result(adapter: Any, ran: _Ran, text: str) -> ConsoleResult:
    """Return the reply of a command that ran scans, ending with what stopped it early."""
    if in_stop(adapter):
        text += " (PLC in STOP)"
    elif ran.hit_breakpoint:
        text += " (breakpoint)"
    elif ran.stopped:
        text += " (stopped)"
    return ConsoleResult(
        text,
        events=[("stopped", scans_ended_body(adapter, "step"))],
        hit_breakpoint=ran.hit_breakpoint,
    )


def _run_spec(tokens: list[str]) -> str:
    if not tokens:
        return ""
    if len(tokens) >= 2 and _looks_like_split_duration(tokens[0], tokens[1]):
        return f"{tokens[0]}{tokens[1]}"
    return tokens[0]


def _looks_like_split_duration(value: str, unit: str) -> bool:
    try:
        float(value)
    except ValueError:
        return False
    return unit.lower() in {"ms", "s", "m", "min", "h", "d"}


def _run_duration(adapter: Any, runner: Any, seconds: float) -> ConsoleResult:
    if seconds <= 0:
        raise adapter.DAPAdapterError("duration must be positive")
    restart_from_stop_locked(adapter)  # The restart sets the clock back to 0.
    start_time = runner.current_state.timestamp
    target_time = run_for_deadline(start_time, seconds, runner.dt)
    ran = _run_scans(adapter, lambda _scans: runner.current_state.timestamp < target_time)
    elapsed = runner.current_state.timestamp - start_time
    return _scans_result(adapter, ran, f"Ran {ran.scans} scan(s) ({elapsed:.3f}s elapsed)")


def _scan_hits_breakpoint(adapter: Any) -> bool:
    """Run one whole scan, or the rest of the paused one, and return True on a breakpoint.

    The scan commits, and no scan is open after it unless a breakpoint on the first rung
    of the next scan hits.  After a scan in which the PLC enters STOP, no breakpoint is
    checked, because a hit would open the next scan and restart the PLC.
    """
    from pyrung.dap.execution_flow import step_scan_locked, stop_at_next_scan_breakpoint_locked

    step_scan_locked(adapter)
    return not in_stop(adapter) and stop_at_next_scan_breakpoint_locked(adapter)


def _now_at_scan(adapter: Any) -> int:
    """Return the scan that the debugger is stopped in, or the last committed one."""
    if adapter._current_scan_id is not None:
        return adapter._current_scan_id
    return adapter._require_runner_locked().current_state.scan_id


# ---------------------------------------------------------------------------
# Query verbs
# ---------------------------------------------------------------------------


@register("cause", usage="cause <tag>[@scan|:value]", group="analysis")
def _cmd_cause(adapter: Any, expression: str) -> ConsoleResult:
    tag, scan, has_value, value = _parse_tag_spec(_one_word(adapter, expression))
    runner = adapter._require_runner_locked()
    try:
        if has_value:
            chain = runner.cause(tag, to=value)
        else:
            chain = runner.cause(tag, scan=scan)
    except ValueError as exc:  # e.g. too many unrecorded scans to settle
        raise adapter.DAPAdapterError(str(exc)) from exc
    if chain is None:
        reason = why_no_change(runner, tag, scan)
        return ConsoleResult(reason, body={"cause": None, "reason": reason})
    if has_value:
        return ConsoleResult(str(chain))
    chain.question = _cause_question
    return ConsoleResult(str(chain), body={"cause": chain.to_dict()})


def why_no_change(runner: Any, tag: str, scan: int | None) -> str:
    """Say why ``cause()`` has no answer about *tag*."""
    system = tag in SYSTEM_TAGS_BY_NAME
    if not system and runner._tag_known_or_reached(tag) is None:
        return f"The program has no tag named {tag}."
    # committed state: the history records a tag only if a scan stored it.
    stored = tag in WRITABLE_SYSTEM_TAG_NAMES or tag in runner.current_state.tags
    if system and not stored:
        # The PLC works out a clock or a date when a rung reads it. The history lacks both.
        return f"{tag} is set by the PLC, not by a rung."
    if scan is None:
        return f"{tag} did not change in the scans that the history holds."
    oldest, newest = runner.history.oldest_scan_id, runner.history.newest_scan_id
    if oldest < scan <= newest:
        return f"{tag} did not change in scan {scan}."
    if oldest == newest:
        return f"The history holds no scan to compare with scan {scan}."
    return f"cause can answer for the scans {oldest + 1} to {newest}, not for scan {scan}."


def _cause_question(name: str, scan: int | None) -> str:
    """Return the console line that asks why a tag got its value in *scan*, or last changed."""
    word = quote_name(name)
    if word == name and ("@" in name or ":" in name):
        word = f'"{name}"'
    return f"cause {word}" if scan is None else f"cause {word}@{scan}"


@register("effect", usage="effect <tag>[@scan|:value]", group="analysis")
def _cmd_effect(adapter: Any, expression: str) -> ConsoleResult:
    tag, scan, has_value, value = _parse_tag_spec(_one_word(adapter, expression))
    runner = adapter._require_runner_locked()
    try:
        if has_value:
            chain = runner.effect(tag, from_=value)
        else:
            chain = runner.effect(tag, scan=scan)
    except ValueError as exc:  # e.g. too many unrecorded scans to settle
        raise adapter.DAPAdapterError(str(exc)) from exc
    if chain is None:
        return ConsoleResult(f"No effect chain found for {tag}")
    return ConsoleResult(str(chain))


@register("recovers", usage="recovers <tag>", group="analysis")
def _cmd_recovers(adapter: Any, expression: str) -> ConsoleResult:
    name = unquote_name(_one_word(adapter, expression))
    runner = adapter._require_runner_locked()
    ok = runner.recovers(name)
    resting = runner._resolve_resting_value(name)
    witness = runner.cause(name, to=resting)
    text = f"recovers: {ok}"
    if witness is not None:
        text += f"\n{witness}"
    return ConsoleResult(text)


def why_question(words: list[str]) -> tuple[list[str], int | None]:
    """Return the tags of a ``why`` question and the scan that any of its words names.

    Each word is ``Tag`` or ``Tag@12``.  A name that holds ``@`` or ``:`` needs quotes.
    """
    tags: list[str] = []
    scans: set[int] = set()
    for word in words:
        tag, scan, has_value, _value = _parse_tag_spec(word)
        if has_value or (":" in tag and quoted_name(word) is None):
            raise ValueError(
                "why takes no value. Write the tag alone or with a scan, as in why Motor@12. "
                "Put a name that holds a ':' in quotes."
            )
        if not tag:
            raise ValueError("Write the tag right before the '@', as in why Motor@12.")
        tags.append(tag)
        if scan is not None:
            scans.add(scan)
    if len(scans) > 1:
        first, second, *_rest = sorted(scans)
        raise ValueError(
            f"why shows one scan at a time, and this question names scans {first} and "
            f"{second}. Ask about each scan in a question of its own."
        )
    return tags, next(iter(scans), None)


@register("why", usage="why <tag> [tag2 ...][@scan]", group="analysis")
def _cmd_why(adapter: Any, expression: str) -> ConsoleResult:
    try:
        tags, scan = why_question(name_words(expression)[1:])
        if not tags:
            raise adapter.DAPAdapterError("Usage: why <tag> [tag2 ...][@scan]")
        answer = adapter._require_runner_locked().why(*tags, scan=scan)
    except ValueError as exc:
        raise adapter.DAPAdapterError(str(exc)) from exc
    answer.question = _cause_question
    return ConsoleResult(str(answer), body={"why": answer.to_dict()})


def _pilot_value(value: Any) -> str:
    if value is True:
        return "True"
    if value is False:
        return "False"
    return repr(value) if isinstance(value, str) and " " in value else str(value)


def _pilot_assignments(actions: Any) -> str:
    ordered = sorted(actions, key=lambda pair: pair[0])
    return ", ".join(f"{tag}={_pilot_value(value)}" for tag, value in ordered)


class _PilotProgressFormatter:
    """Render Pilot events as a compact transcript, including live fragments.

    A trial or investigation is deliberately an unfinished sentence while the
    work is running.  The later event supplies ``done``, ``valid``, or the
    confirmed correction on that same console line.
    """

    def __init__(self) -> None:
        self._target: tuple[str, Any] | None = None
        self._trial_open = False
        self._retry_open = False
        self._wait_open = False
        self._wait_channel: str | None = None
        self._resuming_open = False
        self._movement_open = False
        self._departure_open = False
        self._investigation_open = False
        self._after_correction = False
        self._last_holds: tuple[tuple[str, Any], ...] = ()
        self._position: tuple[tuple[str, Any], ...] = ()

    def _position_text(self, position: Any = ()) -> str:
        values = tuple(position) or self._position
        if position:
            self._position = tuple(position)
        if not values:
            return ""
        tag, value = values[0]
        return f"{tag}={_pilot_value(value)}"

    def _render_theory_conditions(self, conditions: Any) -> str:
        from pyrung.core.analysis.pilot.requirements import (
            GuardLogic,
            GuardRequirementAtom,
            GuardRequirementExpr,
        )
        from pyrung.core.crossing import AffineCmp, Cmp, Eq

        def render(condition: Any) -> str:
            if isinstance(condition, GuardRequirementAtom):
                return render(condition.condition)
            if isinstance(condition, GuardRequirementExpr):
                conjunction = " and " if condition.logic is GuardLogic.ALL else " or "
                terms = tuple(filter(None, (render(term) for term in condition.terms)))
                return conjunction.join(terms)
            if isinstance(condition, Cmp):
                bound = condition.bound if condition.bound_is_tag else _pilot_value(condition.bound)
                return f"{condition.tag} {condition.op} {bound}"
            if isinstance(condition, AffineCmp):
                rhs = condition.bound_tag
                if condition.scale != 1 or condition.offset != 0:
                    rhs = f"{condition.scale} * {rhs} + {condition.offset}"
                return f"{condition.tag} {condition.op} {rhs}"
            if isinstance(condition, Eq):
                values = tuple(sorted(condition.values, key=repr))
                if len(values) == 1:
                    return f"{condition.tag} == {_pilot_value(values[0])}"
                joined = ", ".join(_pilot_value(value) for value in values)
                return f"{condition.tag} in {{{joined}}}"
            if isinstance(condition, tuple) and len(condition) == 3:
                tag, operator, value = condition
                return f"{tag} {operator} {_pilot_value(value)}"
            return ""

        rendered = []
        for condition in conditions:
            text = render(condition)
            if text:
                rendered.append(text)
        # Requirements are ordered oldest-to-newest.  A refinement commonly
        # retains the weaker earlier bound; naming the newest condition gives
        # the technician the reason for *this* setting instead of a ledger dump.
        return rendered[-1] if rendered else ""

    def _confirmed_corrections(self, data: dict[str, Any]) -> list[str]:
        investigation = data.get("investigation", {})
        confirmed = investigation.get("confirmed_detail", ())
        if not confirmed:
            requirement = investigation.get("requirement")
            exact_rungs = (
                requirement.get("corrective_pilot_rungs", ())
                if isinstance(requirement, dict)
                else getattr(requirement, "corrective_pilot_rungs", ())
            )
            if exact_rungs:
                confirmed = ({"holds": exact_rungs},)
        steady: list[str] = []
        logic: list[Any] = []
        for hypothesis in confirmed:
            for proposal in hypothesis.get("holds", ()):
                if hasattr(proposal, "dest"):
                    logic.append(proposal)
                else:
                    assignment = f"{proposal[0]}={_pilot_value(proposal[1])}"
                    if assignment not in steady:
                        steady.append(assignment)
        corrections = self._render_rungs(logic)
        if steady:
            corrections.insert(0, f"keep {', '.join(steady)}")
        for tag, value in data.get("released_holds", ()):
            corrections.append(f"release {tag}={_pilot_value(value)}")
        return corrections

    def _render_rungs(self, rungs: Any) -> list[str]:
        """Return the temporary logic as the plan text builds it, with one line per rung."""
        from pyrung.core.analysis.graph import rules_logic
        from pyrung.core.analysis.pilot.world_key import _rung_identity

        unique = list({_rung_identity(rung): rung for rung in rungs}.values())
        compact: list[str] = []
        for line in rules_logic(tuple(unique)):
            if line.startswith("comment("):
                # There is no room for a rung's comment on its one line.  The plan text prints it.
                continue
            if line.startswith("  ") and compact and compact[-1].startswith("with rung("):
                compact[-1] = (
                    f"{compact[-1]} {line.strip()}"
                    if compact[-1].endswith(":")
                    else f"{compact[-1]}; {line.strip()}"
                )
            else:
                compact.append(line.strip())
        return compact

    def format(self, event: Any) -> str | None:
        kind = event.kind
        data = event.data

        if kind == "started":
            self._target = data["target"]
            tag, value = self._target
            return f"Finding a way to reach {tag}={_pilot_value(value)}...\n"

        if kind == "candidates_built":
            pilot_rungs = data.get("prerequisite_pilot_rungs", ())
            holds = tuple(sorted((rung.dest, rung.value) for rung in pilot_rungs))
            if not holds or holds == self._last_holds or self._after_correction:
                return None
            self._last_holds = holds
            reasons = []
            lever_notes = data.get("lever_notes", {})
            if lever_notes:
                from pyrung.core.analysis.graph import _lever_requirement

                reasons = [
                    _lever_requirement(lever_notes[tag])
                    for tag, _value in holds
                    if tag in lever_notes
                ]
            why = f" to satisfy {'; '.join(dict.fromkeys(reasons))}" if reasons else ""
            return f"  Set {_pilot_assignments(holds)}{why}.\n"

        if kind in {"candidate_try", "crossing_try"}:
            # Exact same-scan operations use the crossing lifecycle, but they
            # are still one atomic trial from the operator's point of view.
            actions = data.get("applied", data.get("actions", ()))
            if not actions:
                return None
            prefix = ""
            if self._departure_open:
                self._departure_open = False
                prefix = " valid.\n"
            self._trial_open = not self._after_correction
            self._retry_open = self._after_correction
            self._after_correction = False
            if self._retry_open:
                return prefix + "\nRetrying..."
            # Prerequisite rungs are already reported as sustained temporary
            # logic. Do not repeat their witness values as trial assignments.
            pulsed = tuple(action for action in actions if action not in self._last_holds)
            return prefix + f"\nTrying {_pilot_assignments(pulsed or actions)}..."

        if kind in {
            "candidate_rejected",
            "crossing_rejected",
            "batch_rejected",
            "widening_rejected",
        }:
            if self._trial_open:
                self._trial_open = False
                return " no useful change.\n"
            if self._retry_open:
                self._retry_open = False
                return " no useful change.\n"
            return None

        if kind in {
            "candidate_accepted",
            "crossing_accepted",
            "batch_accepted",
            "widening_accepted",
        }:
            if self._trial_open:
                self._trial_open = False
                return " done.\n"
            # A retry stays open until its resulting motion is known.
            return None

        if kind == "requirement_locally_repaired":
            requirement = data.get("requirement")
            if getattr(requirement, "provenance", None) != "program-guard-rebase":
                return None
            # ``Resuming`` is reserved for continuing with correction rungs
            # installed by investigation. A causal rebase instead restored an
            # earlier executable world, applied one ordinary Bearing there,
            # and is about to read the corrected landing from scratch.
            self._after_correction = False
            self._last_holds = ()
            source_scan = getattr(requirement, "source_scan", None)
            source = f"scan {source_scan}" if source_scan is not None else "an earlier scan"
            assignments = tuple(data.get("assignments", ()))
            applied = f" and applied {_pilot_assignments(assignments)}" if assignments else ""
            return f"  Went back to {source}{applied}. Looking for the next step from there.\n"

        if kind == "bearing_coast":
            if self._retry_open:
                return None
            self._resuming_open = self._after_correction
            prefix = "\n  Resuming..." if self._resuming_open else "  Waiting"
            self._after_correction = False
            if self._wait_open:
                prefix = "\n" + prefix.lstrip("\n")
            self._wait_open = True
            channel = data.get("channel_tag")
            self._wait_channel = channel
            if self._resuming_open:
                return prefix
            return f"{prefix} for {channel}..." if channel else f"{prefix}..."

        if kind == "bearing_coast_rejected":
            if self._wait_open:
                self._wait_open = False
                self._wait_channel = None
                self._resuming_open = False
                return " not ready yet.\n"
            return None

        if kind == "bearing_coast_accepted":
            scan_before = data.get("scan_before")
            scan_after = data.get("scan_after", event.scan)
            span = scan_after - scan_before if scan_before is not None else None
            stretched = data.get("coast_stretched_scans")
            kernel = data.get("coast_kernel_scans")
            channel = data.get("bearing_coast_channel_tag")
            before = data.get("bearing_coast_before_value")
            after = data.get("bearing_coast_actual_value")
            elapsed = f" after {span} scan{'s' if span != 1 else ''}" if span is not None else ""
            if isinstance(stretched, int) and stretched > 0 and isinstance(kernel, int):
                elapsed += f" ({stretched:,} run on the fast path, {kernel:,} run one at a time)"
            prefix = " " if self._wait_open or self._retry_open else "  "
            wait_channel = self._wait_channel
            resuming = self._resuming_open
            self._wait_open = False
            self._wait_channel = None
            self._resuming_open = False
            self._retry_open = False
            snapshot = data.get("snapshot", {})
            if self._target is not None and snapshot.get(self._target[0]) == self._target[1]:
                tag, value = self._target
                outcome = f"{tag}={_pilot_value(value)}{elapsed}"
            elif channel is not None and value_changed(before, after):
                tag = "" if channel == wait_channel and not resuming else f"{channel} "
                if isinstance(before, bool) and isinstance(after, bool):
                    outcome = f"{tag}-> {_pilot_value(after)}{elapsed}"
                else:
                    outcome = f"{tag}{_pilot_value(before)} -> {_pilot_value(after)}{elapsed}"
            else:
                outcome = f"advanced{elapsed}"
            if data.get("ejected"):
                self._movement_open = True
                return prefix + outcome
            return prefix + outcome + ".\n"

        if kind == "letrun_ejection":
            if self._movement_open:
                self._movement_open = False
                return "."
            tag = data.get("channel_tag")
            before = data.get("from_value")
            after = data.get("to_value")
            prefix = " " if self._retry_open else "  "
            self._retry_open = False
            self._movement_open = True
            if tag is None:
                return prefix + "The program moved away from the expected path"
            return f"{prefix}{tag} jumped {_pilot_value(before)} -> {_pilot_value(after)}"

        if kind == "departure_check_started":
            self._movement_open = False
            self._departure_open = True
            return " Checking..."

        if kind in {"pending_departure_started", "departure_investigated"}:
            if self._departure_open:
                self._departure_open = False
                return " valid.\n"
            return None

        if kind == "investigation_started":
            prefix = " unexpected.\n" if self._departure_open else "\n"
            self._departure_open = False
            self._investigation_open = True
            return prefix + "  Can how() prevent this move?"

        if kind == "trend_regression":
            position = self._position_text(data.get("position", ()))
            corrections = self._confirmed_corrections(data)
            revoked = self._render_rungs(data.get("revoked_pilot_rungs", ()))
            transitions = data.get("channel_transitions", ())
            was_investigating = self._investigation_open
            self._investigation_open = False
            self._after_correction = True
            if was_investigating:
                if revoked:
                    lines = [" Yes.", f"  Remove temporary logic: {'; '.join(revoked)}."]
                    if corrections:
                        lines.append(f"  Replace with: {'; '.join(corrections)}.")
                    return "\n".join(lines) + "\n"
                if corrections:
                    return f" Yes -- {'; '.join(corrections)}.\n"
                where = f" -- returned to {position} to investigate" if position else ""
                return f" Not yet{where}.\n"
            moved = ", ".join(
                f"{tag} {_pilot_value(before)} -> {_pilot_value(after)}"
                for tag, before, after in transitions
            )
            after_move = f" after {moved}" if moved else ""
            if corrections:
                correction = "; ".join(corrections)
                correction = correction[:1].upper() + correction[1:]
                return f"\n  Returning to the last good state{after_move}. {correction}.\n"
            return f"\n  Returning to the last good state{after_move}; no correction was found.\n"

        if kind == "theory_correction_composed":
            configuration = tuple(data.get("configuration", ()))
            # Exact PilotRungs were already explained where the regression was
            # observed.  Scan-entry configuration is the intrascan result that
            # otherwise disappears from the technician's live narrative.
            if not configuration:
                return None
            position = self._position_text(data.get("position", ()))
            conditions = self._render_theory_conditions(
                data.get("requirement_conditions", data.get("conditions", ()))
            )
            superseded = bool(data.get("superseded_configuration_identities", ()))
            verb = "refine the setting to" if superseded else "set"
            setting = _pilot_assignments(configuration)
            where = f" at {position}" if position else ""
            need = f" ({conditions})" if conditions else ""
            self._after_correction = True
            return f"  Working theory{where}: {verb} {setting} before retrying{need}.\n"

        if kind == "guidance_requested":
            proposals = []
            for candidate in data.get("candidates", ()):
                actions = tuple(candidate.get("actions", ()))
                if actions:
                    proposals.append(_pilot_assignments(actions))
            if not proposals:
                return None
            listed = "".join(f"\n    {proposal}" for proposal in proposals)
            return (
                "\nhow() has no evidence that these input changes help, so it does not try "
                f"them:{listed}\n  To try one, set it yourself and run how again.\n"
            )

        if kind == "stuck":
            reason = str(data.get("reason") or f"{NO_NEXT_STEP}.")
            reason = reason.removeprefix("pilot: ").removeprefix("stuck: ")
            prefix = (
                "\n"
                if any(
                    (
                        self._trial_open,
                        self._retry_open,
                        self._wait_open,
                        self._departure_open,
                        self._investigation_open,
                    )
                )
                else ""
            )
            waiting = ""
            if "; still waiting on " in reason:
                reason, rest = reason.split("; still waiting on ", 1)
                waiting = f"\nWaiting for: {rest}"
            reason = reason if reason.endswith((".", "!", "?")) else reason + "."
            return f"{prefix}\nStopping: {reason}{waiting}\n"

        if kind == "finished":
            return "\n"

        return None


def _format_pilot_progress(event: Any) -> str | None:
    """Format one standalone event; command streams should reuse a formatter."""
    return _PilotProgressFormatter().format(event)


@register(
    "how",
    usage=("how <expression>[, <expression>...] [avoid <expression>[, <expression>...]]"),
    group="analysis",
    hint="(runs planner)",
    # Declared, not derived: the usage prose can't say that `avoid` is a
    # *keyword-introduced* clause, nor that targets and avoids are comma-separated
    # conjuncts within a single slot. Completers need both facts.
    slots=(
        Slot(kind="expression", label="target", repeat=True, separator=","),
        Slot(
            kind="expression",
            label="avoid",
            required=False,
            repeat=True,
            separator=",",
            keyword="avoid",
        ),
    ),
)
def _cmd_how(adapter: Any, expression: str) -> ConsoleResult:
    parts = expression.strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        raise adapter.DAPAdapterError(
            "Usage: how <expression>[, <expression>...] "
            "[avoid <expression>[, <expression>...]]  "
            "(e.g. how Running, how State == HELD avoid State == FAULTED, "
            "how Burner avoid ProdMode, MaintFault).  "
            "Every target must hold at the end of the path.  "
            "The path avoids every condition listed after avoid."
        )
    expr_str = parts[1].strip()
    runner = adapter._require_runner_locked()
    from pyrung.dap.expressions import (
        ExpressionParseError,
        to_conditions,
    )
    from pyrung.dap.expressions import (
        parse as parse_expr,
    )

    # Split the target from the trailing `avoid` clause.
    tokens = re.split(r"\b(avoid)\b", expr_str)
    expr_str = tokens[0].strip()
    clauses: dict[str, str] = {}
    for i in range(1, len(tokens), 2):
        keyword = tokens[i]
        value = tokens[i + 1].strip() if i + 1 < len(tokens) else ""
        if not value:
            raise adapter.DAPAdapterError(f"how: missing expression after '{keyword}'")
        clauses[keyword] = value
    if not expr_str:
        raise adapter.DAPAdapterError("how: missing target expression")

    def _resolve(label: str, text: str) -> Any:
        try:
            parsed = parse_expr(text)
        except ExpressionParseError as exc:
            raise adapter.DAPAdapterError(f"how {label}: {exc}") from exc
        try:
            conds = to_conditions(parsed, runner.tags)
        except KeyError as exc:
            name = exc.args[0] if exc.args else exc
            where = "how target" if label == "target" else "avoid condition"
            raise adapter.DAPAdapterError(f"Unknown tag '{name}' in the {where}.") from exc
        return conds

    conditions = _resolve("target", expr_str)

    def _single(label: str) -> Any:
        if label not in clauses:
            return None
        conds = _resolve(label, clauses[label])
        return conds if len(conds) != 1 else conds[0]

    progress = _PilotProgressFormatter()
    cancel = getattr(adapter, "_cancel", None)

    def _on_pilot_event(event: Any) -> None:
        # Poll for `stop` before formatting: the planner drives this callback
        # once per round, so this is the cancellation point for `how`.
        if cancel is not None:
            cancel.check("how")
        fragment = progress.format(event)
        if fragment is not None:
            adapter._send_event("output", {"category": "console", "output": fragment})

    try:
        path = runner.how(*conditions, avoid=_single("avoid"), on_event=_on_pilot_event)
    except AvoidCheckError as exc:
        raise adapter.DAPAdapterError(f"how avoid: {exc}") from exc
    return ConsoleResult(str(path))


def _resolve_tags(runner: Any, names: list[str], *, verb: str) -> list[Any]:
    tags = []
    for name in names:
        tag = runner._tag_known_or_reached(name)
        if tag is None:
            raise ValueError(f"{verb}: unknown tag '{name}'")
        tags.append(tag)
    return tags


def _parse_tag_spec(spec: str) -> tuple[str, int | None, bool, Any]:
    """Parse ``Tag``, ``Tag@5``, or ``Tag:value`` into (tag, scan, has_value, value).

    The tag may be in quotes, as in ``"Start PB"@5``.
    """
    quoted = quoted_name(spec)
    if quoted is not None and not quoted[0] and quoted[2][:1] in ("", "@", ":"):
        tag, rest = quoted[1], quoted[2]
    else:
        cut = spec.find("@") if "@" in spec else spec.find(":")
        tag, rest = (spec, "") if cut == -1 else (spec[:cut], spec[cut:])
        tag = tag.strip()
    if rest.startswith("@"):
        scan_s = rest[1:]
        try:
            scan = int(scan_s.strip())
        except ValueError as exc:
            raise ValueError(
                f"scan after '@' must be an integer, got '{scan_s}'. "
                "Put a name that holds an '@' in quotes."
            ) from exc
        return (tag, scan, False, None)
    if rest.startswith(":"):
        return (tag, None, True, _parse_value(rest[1:]))
    return (tag, None, False, None)


def _parse_value(raw: str) -> Any:
    s = raw.strip()
    low = s.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("none", "null"):
        return None
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    return s


# ---------------------------------------------------------------------------
# Static checks and DataView verbs
# ---------------------------------------------------------------------------


@register("check", usage="check [RULE_OR_CATEGORY ...]", group="analysis")
def _cmd_check(adapter: Any, expression: str) -> ConsoleResult:
    selectors = set(expression.strip().split()[1:]) or None
    runner = adapter._require_runner_locked()
    try:
        report = runner.program.check(select=selectors, dt=runner.dt)
    except ValueError as exc:
        raise adapter.DAPAdapterError(f"check: {exc}") from exc

    if not report:
        return ConsoleResult("No findings.")

    diagnostics = "\n\n".join(str(finding) for finding in report)
    return ConsoleResult(f"{diagnostics}\n\n{report.summary()}")


@register("dataview", usage="dataview <text | i: | p: | t: | upstream:tag>", group="analysis")
def _cmd_dataview(adapter: Any, expression: str) -> ConsoleResult:
    rest = expression.strip().split(None, 1)
    if len(rest) < 2:
        raise adapter.DAPAdapterError(
            "Usage: dataview <query> (e.g. dataview Motor, dataview i:, dataview upstream:Running)"
        )
    query = rest[1]
    runner = adapter._require_runner_locked()
    view = runner.program.dataview()

    from pyrung.dap.handlers.graph_slice import _parse_query

    result = _parse_query(query, view)
    return _format_dataview(result)


@register("upstream", usage="upstream <tag>", group="analysis")
def _cmd_upstream(adapter: Any, expression: str) -> ConsoleResult:
    tag_name = unquote_name(_one_word(adapter, expression))
    runner = adapter._require_runner_locked()
    view = runner.program.dataview().upstream(tag_name)
    return _format_dataview(view)


@register("downstream", usage="downstream <tag>", group="analysis")
def _cmd_downstream(adapter: Any, expression: str) -> ConsoleResult:
    tag_name = unquote_name(_one_word(adapter, expression))
    runner = adapter._require_runner_locked()
    view = runner.program.dataview().downstream(tag_name)
    return _format_dataview(view)


def _tag_annotations(detail: Any) -> str:
    parts: list[str] = []
    if detail.type != "bool":
        parts.append(detail.type.capitalize())
    flags = []
    if detail.retentive:
        flags.append("retentive")
    if detail.readonly:
        flags.append("readonly")
    if detail.external:
        flags.append("external")
    if detail.final:
        flags.append("final")
    if detail.public:
        flags.append("public")
    if flags:
        parts.append(", ".join(flags))
    range_parts = []
    if detail.min is not None:
        range_parts.append(f"min:{detail.min}")
    if detail.max is not None:
        range_parts.append(f"max:{detail.max}")
    if detail.uom:
        range_parts.append(f"uom:{detail.uom}")
    if range_parts:
        parts.append(" ".join(range_parts))
    if detail.physical:
        parts.append(f"physical:{detail.physical}")
    if detail.link:
        parts.append(f"link:{detail.link}")
    if detail.choices:
        parts.append(f"choices:{detail.choices}")
    if detail.structure_kind and detail.structure_name:
        struct = f"{detail.structure_kind}:{detail.structure_name}"
        if detail.structure_field:
            struct += f".{detail.structure_field}"
        parts.append(struct)
    return "  ".join(parts)


def _format_dataview(view: Any) -> ConsoleResult:
    details = view.details()
    if not details:
        return ConsoleResult("No matching tags")
    sorted_names = sorted(details)
    max_name = max(len(n) for n in sorted_names)
    lines = []
    for name in sorted_names:
        d = details[name]
        pad = " " * (max_name - len(name))
        ann = _tag_annotations(d)
        suffix = f"  {ann}" if ann else ""
        lines.append(f"  {name}{pad}  ({d.role}){suffix}")
    return ConsoleResult(f"{len(details)} tag(s):\n" + "\n".join(lines))


def _field_annotations(f: Any) -> str:
    parts: list[str] = []
    flags = []
    if f.readonly:
        flags.append("readonly")
    if f.external:
        flags.append("external")
    if f.final:
        flags.append("final")
    if f.public:
        flags.append("public")
    if flags:
        parts.append(", ".join(flags))
    range_parts = []
    if f.min is not None:
        range_parts.append(f"min:{f.min}")
    if f.max is not None:
        range_parts.append(f"max:{f.max}")
    if f.uom:
        range_parts.append(f"uom:{f.uom}")
    if range_parts:
        parts.append(" ".join(range_parts))
    if f.physical:
        parts.append(f"physical:{f.physical}")
    if f.link:
        parts.append(f"link:{f.link}")
    if f.choices:
        parts.append(f"choices:{f.choices}")
    return "  ".join(parts)


@register("structures", usage="structures", group="analysis")
def _cmd_structures(adapter: Any, expression: str) -> ConsoleResult:
    runner = adapter._require_runner_locked()
    view = runner.program.dataview()
    structs = view.structures()
    if not structs:
        return ConsoleResult("No structures found")

    sections: list[str] = []
    udts = [s for s in structs if s.kind == "udt"]
    named_arrays = [s for s in structs if s.kind == "named_array"]

    if udts:
        lines = ["UDTs:"]
        for s in udts:
            lines.append(f"  {s.name} (count={s.count})")
            if s.fields:
                max_fname = max(len(f.name) for f in s.fields)
                for f in s.fields:
                    pad = " " * (max_fname - len(f.name))
                    ann = _field_annotations(f)
                    suffix = f"  {ann}" if ann else ""
                    lines.append(f"    {f.name}{pad}  {f.type.capitalize()}{suffix}")
        sections.append("\n".join(lines))

    if named_arrays:
        lines = ["Named Arrays:"]
        for s in named_arrays:
            header = f"  {s.name} (count={s.count}"
            if s.stride is not None:
                header += f", stride={s.stride}"
            if s.base_type is not None:
                header += f", type={s.base_type.capitalize()}"
            header += ")"
            lines.append(header)
            if s.fields:
                max_fname = max(len(f.name) for f in s.fields)
                for f in s.fields:
                    pad = " " * (max_fname - len(f.name))
                    ann = _field_annotations(f)
                    suffix = f"  {ann}" if ann else ""
                    lines.append(f"    {f.name}{pad}  {f.type.capitalize()}{suffix}")
        sections.append("\n".join(lines))

    return ConsoleResult("\n\n".join(sections))


# ---------------------------------------------------------------------------
# Simplified form
# ---------------------------------------------------------------------------


def _format_simplified_form(form: Any) -> str:
    permissives = ", ".join(form.permissives) or "none"
    return f"{form}\n  permissives: {permissives}"


@register("simplified", usage="simplified [tag]", group="analysis")
def _cmd_simplified(adapter: Any, expression: str) -> ConsoleResult:
    names = tag_arguments(expression)
    runner = adapter._require_runner_locked()
    forms = runner.program.simplified()

    if names:
        tag_name = unquote_name(_one_word(adapter, expression))
        form = forms.get(tag_name)
        if form is None:
            if tag_name not in {n for n in runner.program.dataview().tags}:
                raise adapter.DAPAdapterError(f"Unknown tag '{tag_name}'.")
            raise adapter.DAPAdapterError(
                f"'{tag_name}' is not a terminal tag. Only terminals have simplified forms."
            )
        stats = f"  ({form.writer_count} writer(s), {form.pivot_count} pivot(s) resolved, depth {form.depth})"
        return ConsoleResult(f"{_format_simplified_form(form)}\n{stats}")

    if not forms:
        return ConsoleResult("No terminal tags found")
    lines = [_format_simplified_form(form) for form in forms.values()]
    return ConsoleResult(f"{len(forms)} terminal(s):\n" + "\n".join(lines))


# ---------------------------------------------------------------------------
# Monitor verbs
# ---------------------------------------------------------------------------


@register("monitor", usage="monitor <tag>", group="data")
def _cmd_monitor(adapter: Any, expression: str) -> ConsoleResult:
    tag_name = unquote_name(_one_word(adapter, expression))
    runner = adapter._require_runner_locked()
    monitor_id_ref: dict[str, int] = {"id": 0}
    handle = runner.monitor(
        tag_name,
        adapter._build_monitor_callback(tag_name=tag_name, monitor_id_ref=monitor_id_ref),
    )
    monitor_id_ref["id"] = handle.id
    adapter._monitor_handles[handle.id] = handle
    from pyrung.dap.handlers.monitor_data_breakpoints import MonitorMeta

    adapter._monitor_meta[handle.id] = MonitorMeta(id=handle.id, tag=tag_name, enabled=True)
    # committed state: a monitor reports the value that each scan commits
    current = runner.current_state.tags.get(tag_name)
    adapter._monitor_values[handle.id] = adapter._format_value(current)
    return ConsoleResult(
        f"Monitor added: {tag_name} (id={handle.id})",
        body={"id": handle.id, "tag": tag_name, "enabled": True},
    )


@register("unmonitor", usage="unmonitor <tag>", group="data")
def _cmd_unmonitor(adapter: Any, expression: str) -> ConsoleResult:
    tag_name = unquote_name(_one_word(adapter, expression))
    target_id = None
    for mid, meta in adapter._monitor_meta.items():
        if meta.tag == tag_name:
            target_id = mid
            break
    if target_id is None:
        # pyrungRemoveMonitor accepts an id with no monitor, so this accepts a tag with none.
        return ConsoleResult(f"No monitor on {tag_name}", body={"id": None, "removed": False})
    handle = adapter._monitor_handles.pop(target_id, None)
    if handle is not None:
        handle.remove()
    adapter._monitor_meta.pop(target_id, None)
    adapter._monitor_values.pop(target_id, None)
    return ConsoleResult(f"Monitor removed: {tag_name}", body={"id": target_id, "removed": True})


# ---------------------------------------------------------------------------
# Help
# ---------------------------------------------------------------------------


@register("help", usage="help")
def _cmd_help(adapter: Any, _expression: str) -> ConsoleResult:
    return ConsoleResult(_format_grouped_help())
