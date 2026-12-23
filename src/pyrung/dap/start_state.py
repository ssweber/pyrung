"""What a session holds when a recording starts, kept so that a replay starts from it too.

A recording holds the console commands that ran after ``record``.  A replay loads the
program afresh, so :func:`capture_start_locked` writes the rest of the session as the
recording's first lines.  Those lines set the mode, the tag values, the queued patches, the
forces and the bench links again.  It also returns one line that names what a replay cannot
restore.

The tag values go in a ``start: patch`` line.  A replay puts them straight into the state
that the next scan starts from (:func:`apply_start_values_locked`).  A launch does the same
with a PLC data file.  A STOP -> RUN later in the recording then resets the same tags that
it reset in the session.  A plain ``patch`` line stays a patch that the next scan applies.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from pyrung.dap.console import ConsoleResult, format_literal, quote_name
from pyrung.dap.internal_tags import is_internal_tag_name

Value = bool | int | float | str

#: The start of the line that holds the tag values when the recording started.
START_PREFIX = "start: "

#: Memory that the program's instructions keep without a tag, by the prefix of its key.
_MEMORY_KINDS = (
    ("edge detection", frozenset({"_edge", "_oneshot", "_prev"})),
    ("counter inputs", frozenset({"_cu", "_cd"})),
    ("timer remainders", frozenset({"_frac"})),
)

#: How many tag names the notice lists before it counts the rest.
_NAMES_SHOWN = 3


@dataclass(frozen=True)
class StartState:
    """The session when a recording started.

    ``lines`` are the lines that make the mode, the tag values, the forces and the links
    again.  ``notice`` names what a replay cannot restore, or is None.
    """

    lines: tuple[str, ...]
    notice: str | None


@dataclass(frozen=True)
class _Values:
    """Tag values by console word, and the tags left out of them.

    ``unreached`` holds the queued patches to a tag that no rung uses.  ``patch`` skips
    those tags.  ``refused`` holds the tags whose value the tag cannot take.
    """

    words: dict[str, Value]
    unreached: list[str]
    refused: list[str]


def capture_start_locked(adapter: Any) -> StartState:
    """Return the lines that make the session again, and what they cannot restore."""
    runner = adapter._require_runner_locked()
    committed = _committed_locked(adapter, runner)
    queued = _queued_locked(adapter, runner)
    return StartState(
        tuple(_start_lines_locked(adapter, runner, committed, queued)),
        _notice_locked(adapter, runner, committed, queued),
    )


# ---------------------------------------------------------------------------
# The first lines
# ---------------------------------------------------------------------------


def _start_lines_locked(
    adapter: Any, runner: Any, committed: _Values, queued: _Values
) -> list[str]:
    """Return the lines that set the mode, the tag values, the forces and the links.

    The mode and ``clear_forces`` come first in every recording, so that a console replay
    drops the forces of the session that replays it.  A replay drops that session's
    waiting forces, queued patches and links itself.  The tag values follow the mode, because a
    STOP -> RUN resets them.  Each force follows the values, so the replay holds the
    forced value on a tag that both set.
    """
    from pyrung.dap.links import link_command

    lines = [f"mode {runner.mode}", "clear_forces"]
    if committed.words:
        lines.append(START_PREFIX + _patch_line(committed.words))
    if queued.words:
        lines.append(_patch_line(queued.words))
    for name, value in runner.forces.items():
        lines.append(f"force {_word_locked(adapter, name)} {format_literal(value)}")
    for entry in adapter._waiting.forces.values():
        lines.append(f"force {quote_name(entry.key)} {format_literal(entry.value)}")
    for feedback, bench in adapter._bench_links.items():
        if bench.coupling is None:
            lines.append(f"unlink {quote_name(feedback)}")
        else:
            lines.append(link_command(adapter, bench.coupling))
        if not bench.enabled:
            lines.append(f"links disable {quote_name(feedback)}")
    for waiting in adapter._waiting.links.values():
        lines.append(waiting.command())
        if not waiting.enabled:
            lines.append(f"links disable {quote_name(waiting.key)}")
    if not adapter._bench_links_on:
        lines.append("links bench off")
    return lines


def _patch_line(words: Mapping[str, Value]) -> str:
    return "patch " + " ".join(f"{word} {format_literal(value)}" for word, value in words.items())


def _word_locked(adapter: Any, name: str) -> str:
    """Return the console word that names the tag *name*: its name, or else its address."""
    from pyrung.dap.capture import _console_target_locked

    return quote_name(_console_target_locked(adapter, name) or name)


# ---------------------------------------------------------------------------
# Tag values
# ---------------------------------------------------------------------------


def _committed_locked(adapter: Any, runner: Any) -> _Values:
    """Return each tag that holds a value other than its power-on value.

    A system point that only the runtime writes is left out, because the next scan
    writes it.
    """
    from pyrung.core.state import value_changed

    known = runner._known_tags_by_name
    system = runner._system_runtime
    # The forces and the queued patches get lines of their own.
    # committed state: the start line holds the values that the last scan committed.
    tags = runner.current_state.tags
    # The program's order, so that each save of the same session writes the same line.
    order = [name for name in known if name in tags]
    order += sorted(name for name in tags if name not in known)
    values: dict[str, Value] = {}
    for name in order:
        if is_internal_tag_name(name) or system.is_read_only(name):
            continue
        tag = known.get(name)
        value = tags[name]
        if value_changed(tag.default, value) if tag is not None else bool(value):
            values[name] = value
    return _checked_locked(adapter, values, reach=False)


def _queued_locked(adapter: Any, runner: Any) -> _Values:
    """Return the patches that wait for the next scan."""
    return _checked_locked(adapter, dict(runner.pending_patches), reach=True)


def _checked_locked(adapter: Any, values: Mapping[str, Value], *, reach: bool) -> _Values:
    """Return *values* by console word, without the values that a replay would refuse.

    With *reach*, a tag that no rung uses is left out too, because ``patch`` skips it.
    Each tag is checked alone, so that a refusal leaves out its own tag and no other.
    """
    from pyrung.dap.handlers.force_patch import resolve_patch_targets_locked
    from pyrung.dap.handlers.simulation import check_overrides_locked

    words: dict[str, Value] = {}
    unreached: list[str] = []
    refused: list[str] = []
    for name, value in values.items():
        word = _word_locked(adapter, name)
        try:
            if reach and word not in resolve_patch_targets_locked(adapter, {word: value}).names:
                unreached.append(name)
                continue
            check_overrides_locked(adapter, patches={name: value})
        except adapter.DAPAdapterError:
            refused.append(name)
            continue
        words[word] = value
    return _Values(words, unreached, refused)


def apply_start_values_locked(adapter: Any, command: str) -> ConsoleResult:
    """Put the values of a ``start: patch`` line into the state the next scan starts from.

    The values are checked as a ``patch`` checks them.  A tag that no rung uses takes
    its value too, because no scan has to apply it.
    """
    from pyrung.dap import execution_flow
    from pyrung.dap.console import _split_words, unquote_name

    words = _split_words(command)
    if not words or words[0].lower() != "patch" or len(words) % 2 == 0:
        raise adapter.DAPAdapterError(
            "Write the start values as 'start: patch <tag> <value> [<tag> <value> ...]'."
        )
    values = {
        adapter._resolve_target_locked(unquote_name(target)): adapter._parse_literal(raw)
        for target, raw in zip(words[1::2], words[2::2], strict=True)
    }
    runner = adapter._require_runner_locked()
    trial = runner._input_overrides.blank()
    try:
        trial.patch(values)
    except (KeyError, ValueError, TypeError) as exc:
        raise adapter.DAPAdapterError(f"cannot set the start values: {exc}") from exc
    # A scan in progress read the values from before this line, so drop it first.
    # The tip may change only between scans.
    execution_flow.invalidate_mid_scan(adapter)
    runner._edit_tip_tags(dict(trial.pending_patches))
    return ConsoleResult(f"Set the start values of {', '.join(values)}")


# ---------------------------------------------------------------------------
# The notice
# ---------------------------------------------------------------------------


def _notice_locked(adapter: Any, runner: Any, committed: _Values, queued: _Values) -> str | None:
    """Return the line that names what a replay cannot restore, or None."""
    lost = _memory_kinds(runner.current_state.memory)
    if _link_delays_locked(adapter):
        lost.append("link delays")
    lost += _scan_points(runner)
    refused = [*committed.refused, *queued.refused]
    if refused:
        lost.append(f"the values that a patch cannot set ({_names(refused)})")
    if queued.unreached:
        lost.append(f"the queued patches to tags that no rung uses ({_names(queued.unreached)})")
    if not lost:
        return None
    return f"The replay cannot restore {_or_list(lost)}."


def _memory_kinds(memory: Mapping[str, Any]) -> list[str]:
    """Return the kinds of instruction memory that hold something other than a fresh start."""
    found: set[str] = set()
    for key, value in memory.items():
        if not value or key == "_dt" or key.startswith("_sys."):
            continue
        prefix, sep, owner = key.partition(":")
        if sep and is_internal_tag_name(owner):
            continue  # a harness timer, which link delays covers
        kind = next((label for label, prefixes in _MEMORY_KINDS if prefix in prefixes), None)
        found.add(kind or "other instruction memory")
    order = [label for label, _prefixes in _MEMORY_KINDS] + ["other instruction memory"]
    return [label for label in order if label in found]


def _link_delays_locked(adapter: Any) -> bool:
    """Return whether a link is part way through a delay.

    A replay installs the harness afresh, so a delay in progress starts again from zero.
    """
    if adapter._harness is None:
        return False
    from pyrung.dap.links import link_rows_locked

    return any(row.get("pending") for row in link_rows_locked(adapter))


def _scan_points(runner: Any) -> list[str]:
    """Return the system points that the rungs read and that count from the first scan.

    A replay starts at scan 0 and time 0.
    """
    from pyrung.core.system_points import SCAN_DERIVED_TAG_NAMES, system

    state = runner.current_state
    if state.scan_id == 0 and state.timestamp == 0:
        return []
    clocks = (
        system.sys.clock_10ms,
        system.sys.clock_100ms,
        system.sys.clock_500ms,
        system.sys.clock_1s,
        system.sys.clock_1m,
        system.sys.clock_1h,
    )
    names = [*sorted(SCAN_DERIVED_TAG_NAMES), *(tag.name for tag in clocks)]
    return [name for name in names if runner._tags_rungs_reach.holds(name)]


def _names(names: Iterable[str]) -> str:
    """Return the first few of *names* and how many more there are."""
    listed = list(names)
    shown = ", ".join(listed[:_NAMES_SHOWN])
    rest = len(listed) - _NAMES_SHOWN
    return f"{shown} and {rest} more" if rest > 0 else shown


def _or_list(items: list[str]) -> str:
    if len(items) == 1:
        return items[0]
    return f"{', '.join(items[:-1])} or {items[-1]}"
