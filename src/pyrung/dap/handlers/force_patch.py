"""Force/patch custom-request handling for DAP.

Owns pyrungForce, pyrungUnforce, pyrungClearForces, pyrungPatch,
and pyrungListForces custom requests.  These provide structured
entry points parallel to the Debug Console text commands.  The requests and the
console verbs call the same ``*_locked`` functions, so they accept and refuse the
same inputs.  Targets are tag names or Click addresses ("X001", "DS10") resolved
through the session TagMap.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from pyrung.dap import execution_flow, waiting
from pyrung.dap.waiting import (
    Located,
    WaitingForce,
    held_value,
    locate,
    view_locked,
    waits,
)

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


def refusal_code(runner: Any, verb: str, names: Iterable[str]) -> str:
    """Return the code of a refused value: ``"read only"`` or ``"bad value"``.

    A force on any system point is ``read only``, because the runtime writes the point
    every scan.  A patch is ``read only`` only on a read-only point.
    """
    system = runner._system_runtime
    for name in names:
        if system.is_read_only(name) or (verb == "force" and system.is_system_point(name)):
            return "read only"
    return "bad value"


@dataclass(frozen=True)
class ForceOutcome:
    """Where one force landed, the value it holds, and whether it waits for a rung."""

    located: Located
    value: bool | int | float | str
    waiting: bool


def force_locked(adapter: Any, target: str, value: bool | int | float | str) -> ForceOutcome:
    """Force *target* to *value*, or hold the force until a rung reaches *target*.

    The ``pyrungForce`` request and the console's ``force`` both call this, so they refuse
    the same inputs with the same messages.  A target that no rung reaches goes to the
    session's table of waiting forces, and the runner holds nothing for it.  A target that
    the runner already forces stays on the runner.
    """
    runner = adapter._require_runner_locked()
    view = view_locked(adapter)
    located = locate(view, target)
    if waits(runner, located.name):
        try:
            held = held_value(view, located, value)
        except ValueError as exc:
            raise adapter.DAPAdapterError(
                f"cannot force: {exc}", code="bad value", targets=[target]
            ) from exc
        entry = WaitingForce(located.key, located.name, located.address, held)
        adapter._waiting = adapter._waiting.with_force(entry)
        return ForceOutcome(located, held, waiting=True)
    name = located.name
    assert name is not None
    before = dict(runner.forces)
    try:
        runner.force(name, value)
    except KeyError as exc:
        raise waiting.unknown(target, f"Unknown tag '{name}'.") from exc
    except (ValueError, TypeError) as exc:
        text = f"cannot force: {exc}" if isinstance(exc, ValueError) else str(exc)
        code = refusal_code(runner, "force", [name])
        raise adapter.DAPAdapterError(text, code=code, targets=[target]) from exc
    except Exception as exc:
        raise adapter.DAPAdapterError(
            f"force operation failed: {type(exc).__name__}: {exc}"
        ) from exc
    execution_flow.invalidate_mid_scan_if_forces_changed(adapter, before)
    return ForceOutcome(located, runner.forces[name], waiting=False)


def force_body_locked(adapter: Any, outcome: ForceOutcome) -> dict[str, Any]:
    """Return the response body of a force, the same for the request and the console.

    ``tag`` is None for an address that names no tag.  A force that waits for a rung has
    ``waiting`` true and the code ``unreached``.
    """
    runner = adapter._require_runner_locked()
    located = outcome.located
    body: dict[str, Any] = {
        "tag": located.name,
        "address": located.address,
        "value": json_safe_forces({located.key: outcome.value})[located.key],
        "waiting": outcome.waiting,
        "forces": json_safe_forces(runner.forces),
        "waitingForces": adapter._waiting.forces_body(),
    }
    if outcome.waiting:
        body["code"] = "unreached"
    return body


def force_text(typed: str, outcome: ForceOutcome) -> str:
    """Return the console's line for a force."""
    if not outcome.waiting:
        return f"Forced {typed}={outcome.value!r}"
    located = outcome.located
    where = located.key
    if located.name is not None and located.address is not None:
        where = f"{located.name} ({located.address})"
    return (
        f"No rung uses {where}, so the force waits. "
        f"It applies at the first reload where a rung uses {located.key}."
    )


@dataclass(frozen=True)
class UnforceOutcome:
    """What one unforce removed."""

    name: str | None
    address: str | None
    #: Whether *target* had a force, held or waiting.
    removed: bool
    #: Whether the force that it removed was waiting for a rung.
    waiting: bool

    @property
    def target(self) -> str | None:
        """Return the target that a recording names: the address of a waiting force."""
        if self.waiting:
            return self.address or self.name
        return self.name or self.address


def unforce_locked(adapter: Any, target: str) -> UnforceOutcome:
    """Remove the force on *target*, held or waiting, and say what it removed.

    A tag with no force is not an error.  A waiting force can name a tag that a reload
    removed, so a target that names no tag still finds the waiting force that it names.
    The ``pyrungUnforce`` request and the console's ``unforce`` both call this.
    """
    runner = adapter._require_runner_locked()
    entry = adapter._waiting.find(target)
    if entry is not None and waits(runner, entry.name):
        adapter._waiting = adapter._waiting.without(entry.key)
        return UnforceOutcome(entry.name, entry.address, removed=True, waiting=True)
    try:
        located = locate(view_locked(adapter), target)
    except adapter.DAPAdapterError as exc:
        if exc.code != "unknown" or target not in runner.forces:
            raise
        # The program's Python can force a name that no rung or tag declares.
        located = Located(target, target, target, None, reached=False)
    name = located.name
    if name is None or name not in runner.forces:
        return UnforceOutcome(name, located.address, removed=False, waiting=False)
    before = dict(runner.forces)
    try:
        runner.unforce(name)
    except ValueError as exc:
        raise adapter.DAPAdapterError(f"cannot unforce: {exc}") from exc
    except Exception as exc:
        raise adapter.DAPAdapterError(
            f"unforce operation failed: {type(exc).__name__}: {exc}"
        ) from exc
    execution_flow.invalidate_mid_scan_if_forces_changed(adapter, before)
    return UnforceOutcome(name, located.address, removed=True, waiting=False)


def unforce_body_locked(adapter: Any, outcome: UnforceOutcome) -> dict[str, Any]:
    """Return the response body of an unforce, the same for the request and the console."""
    return {
        "tag": outcome.name,
        "address": outcome.address,
        "removed": outcome.removed,
        "waiting": outcome.waiting,
        "forces": json_safe_forces(adapter._require_runner_locked().forces),
        "waitingForces": adapter._waiting.forces_body(),
    }


def clear_forces_locked(adapter: Any) -> None:
    """Remove every force, held or waiting."""
    runner = adapter._require_runner_locked()
    before = dict(runner.forces)
    try:
        runner.clear_forces()
    except Exception as exc:
        raise adapter.DAPAdapterError(
            f"force operation failed: {type(exc).__name__}: {exc}"
        ) from exc
    adapter._waiting = adapter._waiting.without_forces()
    execution_flow.invalidate_mid_scan_if_forces_changed(adapter, before)


def clear_forces_body_locked(adapter: Any) -> dict[str, Any]:
    """Return the response body of ``clear_forces``, the same for the request and the console."""
    return {
        "forces": json_safe_forces(adapter._require_runner_locked().forces),
        "waitingForces": adapter._waiting.forces_body(),
    }


@dataclass(frozen=True)
class PatchTargets:
    """The tag name of each patch target that a rung reaches, and the targets it skips."""

    #: The tag name of each reached target, keyed by the target as given.
    names: dict[str, str]
    #: The targets that no rung reaches, in the order given.  The typos are among them.
    unreached: list[str]
    #: The targets that name no tag and no address.
    unknown: list[str]


def resolve_patch_targets_locked(
    adapter: Any, values: Mapping[str, bool | int | float | str]
) -> PatchTargets:
    """Find the tag of each patch target that a rung reaches.

    A target that no rung reaches, or that names nothing, must not block the rest of the
    patch.  So one such target never stops a client's patch of several tags.  Any other
    refusal, such as an XD address, raises.  Two targets that name one tag, such as
    ``X001`` and its tag's name, raise too, because the patch could hold only one of
    their values.
    """
    view = view_locked(adapter)
    names: dict[str, str] = {}
    unreached: list[str] = []
    unknown: list[str] = []
    target_of: dict[str, str] = {}
    for target in values:
        try:
            located = locate(view, target)
        except adapter.DAPAdapterError as exc:
            if exc.code != "unknown":
                raise
            unreached.append(target)
            unknown.append(target)
            continue
        if not located.reached or located.name is None:
            unreached.append(target)
            continue
        name = located.name
        if name in target_of:
            raise adapter.DAPAdapterError(
                f"{target_of[name]} and {target} both name the tag {name}. Patch it once.",
                code="duplicate",
                targets=[target_of[name], target],
            )
        target_of[name] = target
        names[target] = name
    return PatchTargets(names, unreached, unknown)


def refuse_unreached(adapter: Any, targets: PatchTargets) -> Exception:
    """Return the refusal of a patch whose targets no rung reaches.

    The code is ``unknown`` when every target is a typo, and ``unreached`` otherwise.
    """
    unknown = targets.unknown
    no_rung = [target for target in targets.unreached if target not in unknown]
    if not no_rung:
        if len(unknown) == 1:
            return waiting.unknown(unknown[0])
        return adapter.DAPAdapterError(
            f"Unknown tags: {', '.join(unknown)}. Nothing was patched.",
            code="unknown",
            targets=unknown,
        )
    parts = [f"No rung uses {', '.join(no_rung)}."]
    if unknown:
        parts.append(f"Unknown tag{'s' if len(unknown) > 1 else ''}: {', '.join(unknown)}.")
    parts.append("Nothing was patched.")
    return adapter.DAPAdapterError(" ".join(parts), code="unreached", targets=targets.unreached)


@dataclass(frozen=True)
class PatchOutcome:
    """What one patch queued, by target, and the targets that it skipped."""

    #: The value that each patched tag holds, keyed by the target as given.
    held: dict[str, bool | int | float | str]
    #: The tag name that each patched target resolved to.
    names: dict[str, str]
    #: The targets that no rung reaches, in the order given.
    unreached: list[str]
    #: The targets among them that name no tag and no address.
    unknown: list[str]


def patch_locked(adapter: Any, values: Mapping[str, bool | int | float | str]) -> PatchOutcome:
    """Queue *values* as one patch, so the next scan applies them together.

    A target that no rung reaches, typos included, is skipped and listed in ``unreached``.
    If no rung reaches any target, the patch is refused.  Any other refusal, such as a
    value the tag cannot hold or a read-only tag, refuses the whole patch, and nothing is
    queued.  The ``pyrungPatch`` request and the console's ``patch`` both call this.
    """
    runner = adapter._require_runner_locked()
    targets = resolve_patch_targets_locked(adapter, values)
    names = targets.names
    if not names:
        raise refuse_unreached(adapter, targets)
    updates = {names[target]: values[target] for target in names}
    try:
        runner.patch(updates)
    except KeyError as exc:
        name = exc.args[0] if exc.args else exc
        raise waiting.unknown(str(name)) from exc
    except (ValueError, TypeError) as exc:
        text = f"cannot patch: {exc}" if isinstance(exc, ValueError) else str(exc)
        code = refusal_code(runner, "patch", updates)
        raise adapter.DAPAdapterError(text, code=code, targets=list(names)) from exc
    except Exception as exc:
        raise adapter.DAPAdapterError(
            f"patch operation failed: {type(exc).__name__}: {exc}"
        ) from exc
    execution_flow.invalidate_mid_scan(adapter)
    pending = runner.pending_patches
    return PatchOutcome(
        held={target: pending[name] for target, name in names.items()},
        names=names,
        unreached=list(targets.unreached),
        unknown=list(targets.unknown),
    )


def patch_body_locked(adapter: Any, outcome: PatchOutcome) -> dict[str, Any]:
    """Return the response body of a patch, the same for the request and the console."""
    runner = adapter._require_runner_locked()
    return {
        "patched": json_safe_forces({outcome.names[t]: v for t, v in outcome.held.items()}),
        "unreached": list(outcome.unreached),
        "unknown": list(outcome.unknown),
        "pendingPatches": json_safe_forces(runner.pending_patches),
    }


def on_pyrung_force(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    parsed = adapter._parse_request_args(_ForceRequestArgs, args)
    tag_name = _require_tag(parsed, prefix="pyrungForce", error=adapter.DAPAdapterError)
    value = _require_value(parsed, prefix="pyrungForce", error=adapter.DAPAdapterError)

    with adapter._state_lock:
        outcome = force_locked(adapter, tag_name, value)
        capture_force_locked(adapter, outcome, value)
        body = force_body_locked(adapter, outcome)
    return body, []


def capture_force_locked(
    adapter: Any, outcome: ForceOutcome, value: bool | int | float | str
) -> None:
    """Record a force that a request made, as the console command that makes it."""
    from pyrung.dap.capture import capture_command
    from pyrung.dap.console import format_literal, quote_name

    located = outcome.located
    # A waiting force is recorded by its address, so that its replay waits on the same one.
    target = located.key if outcome.waiting else located.name
    assert target is not None
    capture_command(adapter, f"force {quote_name(target)} {format_literal(value)}")


def capture_patch_locked(
    adapter: Any, outcome: PatchOutcome, values: Mapping[str, bool | int | float | str]
) -> None:
    """Record a patch of *values* that a request made, as the console command that makes it.

    The command names only the tags that the patch reached.
    """
    from pyrung.dap.capture import capture_command
    from pyrung.dap.console import format_literal, quote_name

    words = [
        f"{quote_name(name)} {format_literal(values[target])}"
        for target, name in outcome.names.items()
    ]
    capture_command(adapter, "patch " + " ".join(words))


def on_pyrung_unforce(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    from pyrung.dap.capture import capture_command
    from pyrung.dap.console import quote_name

    parsed = adapter._parse_request_args(_TagOnlyRequestArgs, args)
    tag_name = _require_tag(parsed, prefix="pyrungUnforce", error=adapter.DAPAdapterError)

    with adapter._state_lock:
        outcome = unforce_locked(adapter, tag_name)
        capture_command(adapter, f"unforce {quote_name(outcome.target or tag_name)}")
        body = unforce_body_locked(adapter, outcome)
    return body, []


def on_pyrung_clear_forces(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    from pyrung.dap.capture import capture_command

    with adapter._state_lock:
        clear_forces_locked(adapter)
        capture_command(adapter, "clear_forces")
        body = clear_forces_body_locked(adapter)
    return body, []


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
        waiting_forces = adapter._waiting.forces_body()
    return {"forces": forces, "waiting": waiting_forces}, []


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
