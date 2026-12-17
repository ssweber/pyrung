"""Force/patch custom-request handling for DAP.

Owns pyrungForce, pyrungUnforce, pyrungClearForces, pyrungPatch,
and pyrungListForces custom requests.  These provide structured
entry points parallel to the Debug Console text commands.  The requests and the
console verbs call the same ``*_locked`` functions, so they accept and refuse the
same inputs.  Targets are tag names or Click addresses ("X001", "DS10") resolved
through the session TagMap.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pyrung.dap import execution_flow

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]


@dataclass(frozen=True)
class _ForceRequestArgs:
    tag: Any = None
    value: Any = None


@dataclass(frozen=True)
class _TagOnlyRequestArgs:
    tag: Any = None


@dataclass(frozen=True)
class _PatchRequestArgs:
    tag: Any = None
    value: Any = None


def _require_tag(parsed: Any, *, prefix: str, error: type[Exception]) -> str:
    tag = parsed.tag
    if not isinstance(tag, str) or not tag.strip():
        raise error(f"{prefix}.tag is required")
    return tag.strip()


def _require_value(parsed: Any, *, prefix: str, error: type[Exception]) -> bool | int | float | str:
    value = parsed.value
    if not isinstance(value, (bool, int, float, str)):
        raise error(f"{prefix}.value must be a bool, number, or string")
    return value


def force_locked(adapter: Any, target: str, value: bool | int | float | str) -> str:
    """Force *target* to *value*, and return the tag name that *target* resolved to.

    The ``pyrungForce`` request and the console's ``force`` both call this, so they refuse
    the same inputs with the same messages.
    """
    runner = adapter._require_runner_locked()
    name = adapter._resolve_target_locked(target)
    before = dict(runner.forces)
    try:
        runner.force(name, value)
    except KeyError as exc:
        raise adapter.DAPAdapterError(f"Unknown tag '{name}'.") from exc
    except ValueError as exc:
        raise adapter.DAPAdapterError(f"cannot force: {exc}") from exc
    except TypeError as exc:
        raise adapter.DAPAdapterError(str(exc)) from exc
    except Exception as exc:
        raise adapter.DAPAdapterError(
            f"force operation failed: {type(exc).__name__}: {exc}"
        ) from exc
    execution_flow.invalidate_mid_scan_if_forces_changed(adapter, before)
    return name


def unforce_locked(adapter: Any, target: str) -> tuple[str, bool]:
    """Remove the force on *target*, and return its tag name and whether it had a force.

    A tag with no force is not an error.  The ``pyrungUnforce`` request and the console's
    ``unforce`` both call this.
    """
    runner = adapter._require_runner_locked()
    name = adapter._resolve_target_locked(target)
    before = dict(runner.forces)
    try:
        runner.unforce(name)
    except KeyError:
        return name, False
    except ValueError as exc:
        raise adapter.DAPAdapterError(f"cannot unforce: {exc}") from exc
    except Exception as exc:
        raise adapter.DAPAdapterError(
            f"unforce operation failed: {type(exc).__name__}: {exc}"
        ) from exc
    execution_flow.invalidate_mid_scan_if_forces_changed(adapter, before)
    return name, True


def clear_forces_locked(adapter: Any) -> None:
    runner = adapter._require_runner_locked()
    before = dict(runner.forces)
    try:
        runner.clear_forces()
    except Exception as exc:
        raise adapter.DAPAdapterError(
            f"force operation failed: {type(exc).__name__}: {exc}"
        ) from exc
    execution_flow.invalidate_mid_scan_if_forces_changed(adapter, before)


def resolve_patch_targets_locked(
    adapter: Any, values: Mapping[str, bool | int | float | str]
) -> tuple[dict[str, str], dict[str, Exception]]:
    """Resolve each target of a patch to its tag name.

    Return the tag name of each target that resolved, and the refusal of each target that
    names no tag.  Such a target must not block the rest of the patch, so that one unknown
    tag never stops a client's patch of several tags.  Any other refusal, such as an XD
    address, raises.  Two targets that name one tag, such as ``X001`` and its tag's name,
    raise too, because the patch could hold only one of their values.
    """
    names: dict[str, str] = {}
    unknown: dict[str, Exception] = {}
    target_of: dict[str, str] = {}
    for target in values:
        try:
            name = adapter._resolve_target_locked(target)
        except adapter.DAPAdapterError as exc:
            if getattr(exc, "unknown_target", None) is None:
                raise
            unknown[target] = exc
            continue
        if name in target_of:
            raise adapter.DAPAdapterError(
                f"{target_of[name]} and {target} both name the tag {name}. Patch it once."
            )
        target_of[name] = target
        names[target] = name
    return names, unknown


@dataclass(frozen=True)
class PatchOutcome:
    """What one patch queued, by target, and the targets that it skipped."""

    #: The value that each patched tag holds, keyed by the target as given.
    held: dict[str, bool | int | float | str]
    #: The tag name that each patched target resolved to.
    names: dict[str, str]
    #: The targets that name no tag, in the order given.
    unreached: list[str]


def patch_locked(adapter: Any, values: Mapping[str, bool | int | float | str]) -> PatchOutcome:
    """Queue *values* as one patch, so the next scan applies them together.

    A target that names no tag is skipped and listed in ``unreached``.  If no target names
    a tag, the patch is refused, so a patch of one unknown tag is still an error.  Any
    other refusal, such as a value the tag cannot hold or a read-only tag, refuses the
    whole patch, and nothing is queued.  The ``pyrungPatch`` request and the console's
    ``patch`` both call this.
    """
    runner = adapter._require_runner_locked()
    names, unknown = resolve_patch_targets_locked(adapter, values)
    if not names:
        if len(unknown) == 1:
            raise next(iter(unknown.values()))
        raise adapter.DAPAdapterError(f"Unknown tags: {', '.join(unknown)}. Nothing was patched.")
    updates = {names[target]: values[target] for target in names}
    try:
        runner.patch(updates)
    except KeyError as exc:
        name = exc.args[0] if exc.args else exc
        raise adapter.DAPAdapterError(f"Unknown tag '{name}'.") from exc
    except ValueError as exc:
        raise adapter.DAPAdapterError(f"cannot patch: {exc}") from exc
    except TypeError as exc:
        raise adapter.DAPAdapterError(str(exc)) from exc
    except Exception as exc:
        raise adapter.DAPAdapterError(
            f"patch operation failed: {type(exc).__name__}: {exc}"
        ) from exc
    execution_flow.invalidate_mid_scan(adapter)
    pending = runner.pending_patches
    return PatchOutcome(
        held={target: pending[name] for target, name in names.items()},
        names=names,
        unreached=list(unknown),
    )


def patch_body_locked(adapter: Any, outcome: PatchOutcome) -> dict[str, Any]:
    """Return the response body of a patch, the same for the request and the console."""
    runner = adapter._require_runner_locked()
    return {
        "patched": json_safe_forces({outcome.names[t]: v for t, v in outcome.held.items()}),
        "unreached": list(outcome.unreached),
        "pendingPatches": json_safe_forces(runner.pending_patches),
    }


def on_pyrung_force(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    parsed = adapter._parse_request_args(_ForceRequestArgs, args)
    tag_name = _require_tag(parsed, prefix="pyrungForce", error=adapter.DAPAdapterError)
    value = _require_value(parsed, prefix="pyrungForce", error=adapter.DAPAdapterError)

    with adapter._state_lock:
        name = force_locked(adapter, tag_name, value)
        capture_force_locked(adapter, name, value)
    return {}, []


def capture_force_locked(adapter: Any, name: str, value: bool | int | float | str) -> None:
    """Record a force that a request made, as the console command that makes it."""
    from pyrung.dap.capture import capture_command
    from pyrung.dap.console import format_literal

    capture_command(adapter, f"force {name} {format_literal(value)}")


def capture_patch_locked(
    adapter: Any, outcome: PatchOutcome, values: Mapping[str, bool | int | float | str]
) -> None:
    """Record a patch of *values* that a request made, as the console command that makes it.

    The command names only the tags that the patch reached.
    """
    from pyrung.dap.capture import capture_command
    from pyrung.dap.console import format_literal

    words = [f"{name} {format_literal(values[target])}" for target, name in outcome.names.items()]
    capture_command(adapter, "patch " + " ".join(words))


def on_pyrung_unforce(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    from pyrung.dap.capture import capture_command

    parsed = adapter._parse_request_args(_TagOnlyRequestArgs, args)
    tag_name = _require_tag(parsed, prefix="pyrungUnforce", error=adapter.DAPAdapterError)

    with adapter._state_lock:
        name, _removed = unforce_locked(adapter, tag_name)
        capture_command(adapter, f"unforce {name}")
    return {}, []


def on_pyrung_clear_forces(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    from pyrung.dap.capture import capture_command

    with adapter._state_lock:
        clear_forces_locked(adapter)
        capture_command(adapter, "clear_forces")
    return {}, []


def on_pyrung_patch(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    # Batch form: {patches: {tag: value, ...}}
    if isinstance(args, dict) and "patches" in args:
        return _on_pyrung_patch_batch(adapter, args)

    # Single-tag form: {tag, value}
    parsed = adapter._parse_request_args(_PatchRequestArgs, args)
    tag_name = _require_tag(parsed, prefix="pyrungPatch", error=adapter.DAPAdapterError)
    value = _require_value(parsed, prefix="pyrungPatch", error=adapter.DAPAdapterError)

    with adapter._state_lock:
        outcome = patch_locked(adapter, {tag_name: value})
        capture_patch_locked(adapter, outcome, {tag_name: value})
        body = patch_body_locked(adapter, outcome)
    return body, []


def _on_pyrung_patch_batch(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    patches = args["patches"]
    if not isinstance(patches, dict):
        raise adapter.DAPAdapterError("pyrungPatch.patches must be an object")
    if not patches:
        raise adapter.DAPAdapterError("pyrungPatch.patches must not be empty")
    for tag_name, value in patches.items():
        if not isinstance(tag_name, str) or not tag_name.strip():
            raise adapter.DAPAdapterError("pyrungPatch.patches keys must be non-empty strings")
        if not isinstance(value, (bool, int, float, str)):
            raise adapter.DAPAdapterError(
                f"pyrungPatch.patches[{tag_name!r}] must be a bool, number, or string"
            )
    cleaned = {k.strip(): v for k, v in patches.items()}

    with adapter._state_lock:
        outcome = patch_locked(adapter, cleaned)
        capture_patch_locked(adapter, outcome, cleaned)
        body = patch_body_locked(adapter, outcome)
    return body, []


def on_pyrung_list_forces(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    with adapter._state_lock:
        runner = adapter._require_runner_locked()
        forces = json_safe_forces(runner.forces)
    return {"forces": forces}, []


def json_safe_forces(forces: Any) -> dict[str, bool | int | float | str]:
    """Convert forces mapping to JSON-serializable dict of primitives."""
    result: dict[str, bool | int | float | str] = {}
    for key, value in forces.items():
        if isinstance(value, bool):
            result[str(key)] = bool(value)
        elif isinstance(value, int):
            result[str(key)] = int(value)
        elif isinstance(value, float):
            result[str(key)] = float(value)
        else:
            result[str(key)] = str(value)
    return result
