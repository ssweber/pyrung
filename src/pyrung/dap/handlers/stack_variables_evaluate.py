"""Stack/evaluate ownership for DAP command handling.

Owns stack frame/scopes/variables/evaluate payload construction.
Must preserve evaluate command semantics and error message text.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pyrung.core.state import SystemState
from pyrung.core.tag import TagType
from pyrung.dap.expressions import (
    And,
    Compare,
    Expr,
    ExpressionParseError,
    Literal,
    Not,
    Or,
    resolve_choice_label,
)
from pyrung.dap.expressions import compile as compile_condition
from pyrung.dap.expressions import parse as parse_condition
from pyrung.dap.internal_tags import visible_tags
from pyrung.dap.waiting import default_of, known_name, name_in_program, view_locked

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]

_SIMPLE_ATTR_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)$")
_INDEXED_TAG_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\[(\d+)\]$")
_INSTANCE_FIELD_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\[(\d+)\]\.([A-Za-z_][A-Za-z0-9_]*)$")
_FIELD_INDEX_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\[(\d+)\]$")


@dataclass(frozen=True)
class _VariablesRequestArgs:
    variablesReference: Any = 0


@dataclass(frozen=True)
class _EvaluateRequestArgs:
    expression: Any = None
    context: Any = None


def on_stack_trace(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    with adapter._state_lock:
        runner = adapter._require_runner_locked()
        rungs = adapter._top_level_rungs(runner)
        current_step = adapter._current_step
        current_index = adapter._current_rung_index
        program_path = adapter._program_path

    start_frame = int(args.get("startFrame", 0))
    levels = int(args.get("levels", 0))

    if current_step is not None:
        frames = adapter._formatter.build_current_stack_frames(
            current_step=current_step,
            rungs=rungs,
            subroutine_source_map=adapter._breakpoints.subroutine_sources(),
            canonical_path=adapter._canonical_path,
        )
    elif rungs:
        order = list(range(len(rungs)))
        if current_index is not None and 0 <= current_index < len(rungs):
            order = [current_index, *[i for i in order if i != current_index]]

        frames = [
            adapter._formatter.stack_frame_from_rung(
                frame_id=idx,
                name=f"Rung {idx + 1}",
                rung=rungs[idx],
            )
            for idx in order
        ]
    else:
        frame: dict[str, Any] = {"id": 0, "name": "Scan", "line": 1, "column": 1}
        if program_path is not None:
            frame["source"] = {"name": Path(program_path).name, "path": program_path}
        frames = [frame]

    if levels > 0:
        visible = frames[start_frame : start_frame + levels]
    else:
        visible = frames[start_frame:]

    return {"stackFrames": visible, "totalFrames": len(frames)}, []


def on_scopes(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    scopes = [
        {"name": "Tags", "variablesReference": adapter.TAGS_SCOPE_REF, "expensive": False},
        {"name": "Forces", "variablesReference": adapter.FORCES_SCOPE_REF, "expensive": False},
        {"name": "Memory", "variablesReference": adapter.MEMORY_SCOPE_REF, "expensive": False},
    ]
    with adapter._state_lock:
        has_monitors = bool(adapter._monitor_handles)
        monitor_count = len(adapter._monitor_handles)
    if has_monitors:
        scopes.append(
            {
                "name": "PLC Monitors",
                "variablesReference": adapter._monitor_scope_ref,
                "expensive": False,
                "namedVariables": monitor_count,
            }
        )
    return {"scopes": scopes}, []


def on_variables(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    parsed = adapter._parse_request_args(_VariablesRequestArgs, args)
    ref = int(parsed.variablesReference)
    with adapter._state_lock:
        runner = adapter._require_runner_locked()
        state = effective_evaluate_state_locked(adapter)
        forces = adapter._shown_forces_locked()
        waiting = adapter._waiting.forces

    if ref == adapter.TAGS_SCOPE_REF:
        values = dict(state.tags)
        return {"variables": adapter._as_dap_variables(visible_tags(values))}, []

    if ref == adapter.FORCES_SCOPE_REF:
        variables = adapter._as_dap_variables(forces)
        waits = {f"{key} (waits for a rung)": entry.value for key, entry in waiting.items()}
        return {"variables": variables + adapter._as_dap_variables(waits)}, []

    if ref == adapter.MEMORY_SCOPE_REF:
        values = dict(state.memory)
        variables = adapter._as_dap_variables(values)
        _label_site_memory(variables, getattr(runner, "_site_table", None))
        variables.sort(key=lambda item: _natural_key(item["name"]))
        return {"variables": variables}, []

    if ref == adapter._monitor_scope_ref:
        variables = adapter._monitor_variables()
        return {"variables": variables}, []

    raise adapter.DAPAdapterError(f"Unknown variablesReference: {ref}")


def _natural_key(name: str) -> list[Any]:
    """Return a sort key that puts ``_edge:e2`` before ``_edge:e10``."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name)]


def _label_site_memory(variables: list[dict[str, Any]], table: Any) -> None:
    """Suffix each site-memory value (``_edge:e3``, ``_oneshot:i7``) with the
    site it belongs to, such as ``rise(Start) line 12``."""
    from pyrung.core.site_memory import SiteTable

    if not isinstance(table, SiteTable):
        return
    for item in variables:
        _prefix, sep, key = item["name"].partition(":")
        if not sep:
            continue
        try:
            site = table.site(key)
        except KeyError:
            continue
        if not any(name == item["name"] for name, _default in site.memory):
            continue
        label = f"{site.kind}({site.tag})" if site.tag is not None else site.kind
        if site.source_line is not None:
            label += f" line {site.source_line}"
        item["value"] = f"{item['value']} ({label})"


def on_evaluate(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    parsed = adapter._parse_request_args(_EvaluateRequestArgs, args)
    expression = parsed.expression
    if not isinstance(expression, str) or not expression.strip():
        raise adapter.DAPAdapterError("evaluate.expression is required")
    context = parsed.context
    evaluate_context = context if isinstance(context, str) else "repl"

    if evaluate_context != "watch":
        # The last command wins.  Step, run, reload and a mode change pause a running
        # continue first.
        from pyrung.dap.console import strip_comment
        from pyrung.dap.handlers.simulation import pause_before_console_command

        expression = strip_comment(expression)
        pause_before_console_command(adapter, expression)

    with adapter._state_lock:
        adapter._require_runner_locked()
        if evaluate_context == "watch":
            result = adapter._evaluate_watch_expression_locked(expression)
            return {"result": adapter._format_value(result), "variablesReference": 0}, []
        else:
            from pyrung.dap.console import dispatch

            # A stop from the console or from ``pyrung live`` ends the command.
            with adapter._cancel.running(expression):
                console_result = dispatch(adapter, expression)
            body = {"result": console_result.text, "variablesReference": 0}
            body.update(console_result.body)
            return body, console_result.events


def evaluate_watch_expression_locked(adapter: Any, expression: str) -> Any:
    state = adapter._effective_evaluate_state_locked()
    parsed = parse_known_condition(adapter, state, expression)

    if isinstance(parsed, Compare) and parsed.op is None and parsed.right is None:
        return adapter._state_value_for_reference(state, parsed.tag.name)

    return condition_predicate(adapter, parsed)(state)


def parse_known_condition(
    adapter: Any, state: SystemState, expression: str, *, for_later: bool = False
) -> Expr:
    """Parse a condition, and refuse it when it names a tag that the program doesn't have.

    With *for_later*, a name is also fine when the program does not say what it holds.  A
    breakpoint can wait for a client to store a value, and the condition reads 0 until then.
    """
    try:
        parsed = parse_condition(expression)
    except ExpressionParseError as exc:
        raise adapter.DAPAdapterError(str(exc)) from exc

    for name in sorted(adapter._expression_references(parsed)):
        if adapter._state_has_reference(state, name):
            continue
        view = view_locked(adapter)
        aliases = _reference_alias_candidates(adapter, state, name) if for_later else []
        if not for_later or all(name_in_program(view, n) is None for n in (name, *aliases)):
            raise adapter.DAPAdapterError(f"Unknown tag or memory reference: {name}")
    return parsed


def condition_predicate(adapter: Any, parsed: Expr) -> Callable[[SystemState], bool]:
    """Compile a condition the way the Watch, ``assert`` and ``run until`` all read it.

    ``Pump.State`` reads the tag ``Pump_State``.  A choice label such as ``HELD`` stands for
    its value.  A word that is not a label raises on any tag except a Char.
    """
    references = adapter._expression_references(parsed)
    runner = adapter._require_runner_locked()
    resolved = _with_choice_values(adapter, parsed, runner.current_state)
    predicate = compile_condition(resolved)
    return lambda state: predicate(state_with_reference_values(adapter, state, references))


def _with_choice_values(adapter: Any, expr: Expr, state: SystemState) -> Expr:
    if isinstance(expr, Compare) and expr.right is not None and isinstance(expr.right.value, str):
        typed = expr.right.value
        name = _resolve_reference_name(adapter, state, expr.tag.name) or expr.tag.name
        tag = view_locked(adapter).declared_tag(name)
        value = resolve_choice_label({name: tag}, name, typed)
        if value is not None:
            return Compare(tag=expr.tag, op=expr.op, right=Literal(value=value))
        if getattr(tag, "choices", None) and tag.type is not TagType.CHAR:
            # Only a Char holds text, so on any other tag the word must be one of its labels.
            labels = ", ".join(str(label) for label in tag.choices.values())
            raise adapter.DAPAdapterError(
                f"{typed} is not a choice of {expr.tag.name}. Its choices are {labels}."
            )
        return expr
    if isinstance(expr, And):
        return And(children=[_with_choice_values(adapter, child, state) for child in expr.children])
    if isinstance(expr, Or):
        return Or(children=[_with_choice_values(adapter, child, state) for child in expr.children])
    return expr


def effective_evaluate_state_locked(adapter: Any) -> SystemState:
    """Return the state that the Tags pane and the watches show.

    Between scans its tags are what ``runner.live_value()`` reads.  Inside a paused scan
    they are the scan's draft, which is what the scan's next rung reads.
    """
    runner = adapter._require_runner_locked()
    current_ctx = adapter._current_ctx
    state = runner.current_state if current_ctx is None else current_ctx.original_state
    overlay = runner._live_overlay(current_ctx)
    if overlay:
        state = state.with_tags(overlay)
    if current_ctx is None:
        return state

    pending_memory = getattr(current_ctx, "_memory_pending", {})
    if isinstance(pending_memory, dict) and pending_memory:
        state = state.with_memory(dict(pending_memory))

    return state


def expression_references(adapter: Any, expr: Expr) -> set[str]:
    if isinstance(expr, Compare):
        return {expr.tag.name}
    if isinstance(expr, Not):
        return {expr.child.name}
    if isinstance(expr, And):
        refs: set[str] = set()
        for child in expr.children:
            refs.update(adapter._expression_references(child))
        return refs
    if isinstance(expr, Or):
        refs: set[str] = set()
        for child in expr.children:
            refs.update(adapter._expression_references(child))
        return refs
    return set()


def state_has_reference(adapter: Any, state: SystemState, name: str) -> bool:
    return _resolve_reference_name(adapter, state, name) is not None


def state_value_for_reference(adapter: Any, state: SystemState, name: str) -> Any:
    resolved = _resolve_reference_name(adapter, state, name)
    if resolved is None:
        return None
    if resolved in state.tags:
        return state.tags.get(resolved)
    if resolved in state.memory:
        return state.memory.get(resolved)
    # The PLC works out a system point, and a slot holds its default until a scan stores it.
    runner = adapter._require_runner_locked()
    is_system, value = runner._system_runtime.resolve(resolved, state)
    return value if is_system else default_of(view_locked(adapter), resolved)


def state_with_reference_values(
    adapter: Any,
    state: SystemState,
    references: set[str],
) -> SystemState:
    """Return *state* with a value under each name in *references*.

    A condition then finds an alias, a CLICK address and a slot that no scan has stored.  A
    name whose value nothing gives reads 0.
    """
    values = {}
    for reference in references:
        if reference not in state.tags and reference not in state.memory:
            value = state_value_for_reference(adapter, state, reference)
            values[reference] = 0 if value is None else value
    return state.with_tags(values) if values else state


def _resolve_reference_name(adapter: Any, state: SystemState, name: str) -> str | None:
    reference = name.strip()
    if not reference:
        return None

    view = view_locked(adapter)
    for candidate in (reference, *_reference_alias_candidates(adapter, state, reference)):
        if candidate in state.tags or candidate in state.memory:
            return candidate
        if (known := known_name(view, candidate)) is not None:
            return known
        if candidate != reference and name_in_program(view, candidate) is not None:
            # The program has this alias, so the next one would be another tag.
            return None
    return None


def _reference_alias_candidates(adapter: Any, state: SystemState, reference: str) -> list[str]:
    del adapter

    candidates: list[str] = []

    simple_attr = _SIMPLE_ATTR_RE.match(reference)
    if simple_attr is not None:
        root_name = simple_attr.group(1)
        leaf_name = simple_attr.group(2)
        if root_name and root_name[0].isupper():
            _append_candidate(candidates, f"{root_name}_{leaf_name}")
            _append_candidate(candidates, leaf_name)

    indexed_tag = _INDEXED_TAG_RE.match(reference)
    if indexed_tag is not None:
        _append_candidate(candidates, f"{indexed_tag.group(1)}{indexed_tag.group(2)}")

    instance_field = _INSTANCE_FIELD_RE.match(reference)
    if instance_field is not None:
        _append_struct_candidates(
            candidates,
            state,
            base=instance_field.group(1),
            index=instance_field.group(2),
            field=instance_field.group(3),
        )

    field_index = _FIELD_INDEX_RE.match(reference)
    if field_index is not None:
        _append_struct_candidates(
            candidates,
            state,
            base=field_index.group(1),
            index=field_index.group(3),
            field=field_index.group(2),
        )

    return candidates


def _append_struct_candidates(
    candidates: list[str],
    state: SystemState,
    *,
    base: str,
    index: str,
    field: str,
) -> None:
    _append_candidate(candidates, f"{base}{index}_{field}")

    suffix = f"{index}_{field}"
    suffix_matches = [tag_name for tag_name in state.tags if tag_name.endswith(suffix)]
    if len(suffix_matches) == 1:
        _append_candidate(candidates, suffix_matches[0])


def _append_candidate(candidates: list[str], value: str) -> None:
    if value and value not in candidates:
        candidates.append(value)
