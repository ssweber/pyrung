"""Lifecycle/launch ownership for DAP command handling.

Owns initialization, launch discovery, and shutdown state reset paths.
Must not change protocol payload shapes or launch/shutdown side effects.
"""

from __future__ import annotations

import os
import runpy
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pyrung.core import PLC, Program

if TYPE_CHECKING:
    from types import ModuleType

    from pyrung.click.tag_map import TagMap

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]


def on_initialize(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    adapter._client_supports_invalidated = (
        isinstance(_args, dict) and _args.get("supportsInvalidatedEvent") is True
    )
    capabilities = {
        "supportsConfigurationDoneRequest": True,
        "supportsEvaluateForHovers": False,
        "supportsStepBack": False,
        "supportsStepOut": True,
        "supportsTerminateRequest": True,
        "supportsConditionalBreakpoints": True,
        "supportsHitConditionalBreakpoints": True,
        "supportsLogPoints": True,
        "supportsDataBreakpoints": True,
    }
    return capabilities, [("initialized", {})]


def on_configuration_done(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    adapter._configuration_done = True
    # The first state frame: mode, forces, and values before any scan runs.
    adapter._request_state_frame({"origin": "dap", "command": "configurationDone"})
    return {}, []


def on_disconnect(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    return adapter._shutdown()


def on_terminate(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    return adapter._shutdown()


def on_threads(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    return {"threads": [{"id": adapter.THREAD_ID, "name": "PLC Scan"}]}, []


def module_in_folder(folder: Path | str) -> Callable[[Any], bool]:
    """Return a test for "this module's file is inside *folder*", with links resolved.

    A folder reached through a junction, a symlink or a subst drive has a different name
    from the real path in a module's ``__file__``, so both sides go through ``realpath``.
    The test skips a module with no usable ``__file__``.
    """
    root = os.path.normcase(os.path.realpath(str(folder))) + os.sep
    real_dirs: dict[str, str] = {}

    def inside(mod: Any) -> bool:
        mod_file = getattr(mod, "__file__", None)
        if not isinstance(mod_file, str):
            return False
        try:
            directory, base = os.path.split(os.path.abspath(mod_file))
            real = real_dirs.get(directory)
            if real is None:
                real = real_dirs[directory] = os.path.realpath(directory)
            return os.path.normcase(os.path.join(real, base)).startswith(root)
        except (OSError, ValueError):
            return False

    return inside


def _find_project_tags_module(project_dir: Path) -> ModuleType | None:
    """Return the launched project's module exporting a ``mapping`` TagMap, if any.

    Generated projects keep it in ``plc.tags`` while hand-written ones often use
    a top-level ``tags`` module, so search by location rather than module name.
    A top-level ``tags`` module from outside *project_dir* counts only when the
    program's own ``import tags`` would load that same file, because an earlier project
    in the same process may have left another one behind.
    """
    import sys

    from pyrung.click.tag_map import TagMap

    in_project = module_in_folder(project_dir)
    fallback: ModuleType | None = None
    for name, mod in list(sys.modules.items()):
        if not isinstance(getattr(mod, "mapping", None), TagMap):
            continue
        if not in_project(mod):
            continue
        # Other project modules re-import ``mapping``; prefer where it is defined.
        if name.rpartition(".")[2] == "tags":
            return mod
        if fallback is None:
            fallback = mod
    if fallback is not None:
        return fallback

    # A ``tags`` module the program reaches through sys.path (the cwd, a parent folder).
    tags_mod = sys.modules.get("tags")
    if not isinstance(getattr(tags_mod, "mapping", None), TagMap):
        return None
    from importlib.machinery import PathFinder

    spec = PathFinder.find_spec("tags", [str(project_dir), *sys.path])
    loaded = getattr(tags_mod, "__file__", None)
    if spec is None or spec.origin is None or not isinstance(loaded, str):
        return None
    if os.path.normcase(os.path.realpath(spec.origin)) != os.path.normcase(
        os.path.realpath(loaded)
    ):
        return None
    return tags_mod


def discover_click_project(
    namespace: dict[str, Any], project_dir: Path
) -> tuple[TagMap | None, Iterable[Any] | None]:
    """Return the launched program's ``(TagMap, blocks)``; either may be ``None``.

    A ``mapping`` TagMap in the program's own namespace wins (single-file programs).
    Otherwise this function reads the project's tags module.  Generated CLICK projects
    define ``mapping`` and ``blocks`` (the ``ClickBlocks()`` set) in ``plc/tags.py``.
    """
    from pyrung.click.tag_map import TagMap

    source: Any = None
    if isinstance(namespace.get("mapping"), TagMap):
        source = namespace
    else:
        tags_mod = _find_project_tags_module(project_dir)
        if tags_mod is not None:
            source = vars(tags_mod)
    if source is None:
        return None, None
    blocks = source.get("blocks")
    return source["mapping"], blocks if isinstance(blocks, Iterable) else None


@dataclass(frozen=True)
class ClickBinding:
    """A program's TagMap and the Modbus provider that serves it, not yet on the adapter."""

    tag_map: TagMap | None
    modbus_fallback: Any
    click_provider: Any


def stage_click_project(adapter: Any, namespace: dict[str, Any], project_dir: Path) -> ClickBinding:
    """Find the program's TagMap and build its Modbus provider, leaving the adapter as it is.

    The provider reads the adapter's runner when a client asks.  It serves the new program
    once :func:`commit_click_project` puts the binding in place.
    """
    from pyclickplc.server import MemoryDataProvider

    from pyrung.click.data_provider import ClickDataProvider
    from pyrung.click.tag_map import TagMap
    from pyrung.dap.handlers.simulation import request_stop_locked

    mapping, blocks = discover_click_project(namespace, project_dir)
    # Unmapped Modbus values survive reloads.
    fallback = adapter._modbus_fallback
    if fallback is None:
        fallback = MemoryDataProvider()
    provider = ClickDataProvider(
        lambda: adapter._require_runner_locked(),
        mapping if mapping is not None else TagMap(),
        fallback=fallback,
        blocks=blocks,
        on_stop=lambda: request_stop_locked(adapter),
    )
    return ClickBinding(mapping, fallback, provider)


def commit_click_project(adapter: Any, binding: ClickBinding) -> None:
    adapter._has_tag_map = binding.tag_map is not None
    adapter._tag_map = binding.tag_map
    adapter._modbus_fallback = binding.modbus_fallback
    adapter._click_provider = binding.click_provider


def bind_click_project_locked(adapter: Any, namespace: dict[str, Any], project_dir: Path) -> None:
    """Point address resolution and the Modbus provider at the program's TagMap."""
    commit_click_project(adapter, stage_click_project(adapter, namespace, project_dir))


@dataclass(frozen=True)
class _Snapshot:
    """The runner seeded from a PLC data file, and the TXT addresses the load skipped."""

    runner: PLC
    file_name: str
    skipped: tuple[str, ...]


def _apply_snapshot(runner: PLC, snapshot_path: str, project_dir: Path) -> _Snapshot:
    """Reconstruct *runner* with initial state loaded from a Click CSV snapshot."""
    tags_mod = _find_project_tags_module(project_dir)
    if tags_mod is None:
        raise ValueError(
            "Cannot load snapshot. pyrung found no module in the program's folder that "
            "defines a TagMap named mapping. Put the TagMap in a module, such as tags.py, "
            "that the program imports."
        )
    mapping: TagMap = tags_mod.mapping
    # Generated projects name plain addresses on the Click banks themselves
    # rather than in the TagMap, so seed those slots too.
    blocks = getattr(tags_mod, "blocks", None)
    if not isinstance(blocks, Iterable):
        blocks = None

    resolved = Path(snapshot_path).expanduser()
    if not resolved.is_absolute():
        resolved = project_dir / resolved

    # A real dump lists every address, so an empty parse means some other CSV
    # (a nickname export, say) that would otherwise seed nothing without a word.
    from pyclickplc import PlcDataReadError, read_plc_data

    try:
        plc_data = read_plc_data(resolved)
    except PlcDataReadError:
        # The reader found TXT rows, so the file is a dump.
        plc_data = None
    except ValueError as exc:
        raise ValueError(f"Cannot load snapshot: {exc}") from exc
    if plc_data is not None and not plc_data:
        raise ValueError(
            f"Cannot load snapshot: no PLC data found in {resolved.name}. "
            "Expected a CSV saved from PLC > Read Data from PLC in CLICK."
        )

    # The private loader returns the skipped addresses instead of warning, so the launch
    # can report them to the client.
    state, skipped = mapping._load_snapshot(resolved, blocks=blocks)
    logic = runner._program if runner._program is not None else list(runner._logic)
    return _Snapshot(PLC(logic, initial_state=state), resolved.name, skipped)


def load_program(
    adapter: Any,
    program_path: Path,
    *,
    snapshot_path: str | None = None,
    speed: float = 0.0,
    keep_forces_on_run: bool | None = None,
    start_mode: str | None = None,
) -> _Snapshot | None:
    """Run the program file and make its PLC the session's runner.

    A launch and a headless replay both load a program here, so a recording replays
    on the PLC a launch would build. Return the runner seeded from *snapshot_path* and
    the TXT addresses that the load skipped, or None without *snapshot_path*.
    """
    if not program_path.is_file():
        raise adapter.DAPAdapterError(
            f"The program file {program_path} does not exist. "
            "Check program in your launch configuration."
        )

    previous_dap_flag = os.environ.get("PYRUNG_DAP_ACTIVE")
    os.environ["PYRUNG_DAP_ACTIVE"] = "1"
    try:
        namespace = runpy.run_path(str(program_path), run_name="__main__")
    finally:
        if previous_dap_flag is None:
            os.environ.pop("PYRUNG_DAP_ACTIVE", None)
        else:
            os.environ["PYRUNG_DAP_ACTIVE"] = previous_dap_flag
    runner = adapter._discover_runner(namespace)

    snapshot = None
    if snapshot_path:
        snapshot = _apply_snapshot(runner, snapshot_path, program_path.parent)
        runner = snapshot.runner

    with adapter._state_lock:
        if adapter._thread_running_locked():
            raise adapter.DAPAdapterError(
                "Cannot launch while the debugger is running scans. Pause first."
            )
        adapter._clear_debug_registrations_locked()
        adapter._runner = runner
        # A launch starts a session, so the last session's waiting forces go.
        adapter._waiting = adapter._waiting.without_forces()
        adapter._scan_gen = None
        adapter._current_scan_id = None
        adapter._current_step = None
        adapter._current_rung_index = None
        adapter._current_rung = None
        adapter._current_ctx = None
        adapter._configuration_done = False
        adapter._program_path = str(program_path)
        adapter._breakpoints.clear()
        adapter._pending_predicate_pause = False
        adapter._rebuild_breakpoint_index_locked()
        adapter._speed = speed
        adapter._pending_stop = None
        adapter._keep_forces_on_run = keep_forces_on_run
        if keep_forces_on_run is not None:
            runner.keep_forces_on_run = keep_forces_on_run
        bind_click_project_locked(adapter, namespace, program_path.parent)
        if start_mode == "stop":
            runner.stop()
        elif start_mode == "run":
            runner.start()
    return snapshot


def undecoded_text(runner: PLC) -> str:
    """Return a line for each undecoded() rung of *runner*'s program, or ``""``.

    laddercodec puts an undecoded marker in place of a CLICK rung that it cannot decode. The
    scan stops at the marker, so the launch and each reload say where it is and why.
    """
    program = runner._program
    if program is None:
        return ""
    from pyrung.click.undecoded import undecoded_notice

    return undecoded_notice(program)


def on_launch(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    parsed = adapter._parse_request_args(_LaunchRequestArgs, args)
    from pyrung.dap.handlers.simulation import parse_speed
    from pyrung.dap.modbus import parse_modbus_config, start_modbus

    modbus_config = parse_modbus_config(adapter, parsed.modbus)
    speed = (
        parse_speed(adapter, parsed.speed, prefix="launch.speed")
        if parsed.speed is not None
        else 0.0
    )
    if parsed.startMode not in (None, "run", "stop"):
        raise adapter.DAPAdapterError('launch.startMode must be "run" or "stop"')
    if parsed.keepForcesOnRun is not None and not isinstance(parsed.keepForcesOnRun, bool):
        raise adapter.DAPAdapterError("launch.keepForcesOnRun must be a boolean")
    program_arg = parsed.program
    if not isinstance(program_arg, str) or not program_arg.strip():
        raise adapter.DAPAdapterError("launch.program must be a Python file path")

    program_path = Path(program_arg).expanduser().resolve()
    snapshot = load_program(
        adapter,
        program_path,
        snapshot_path=parsed.snapshotPath,
        speed=speed,
        keep_forces_on_run=parsed.keepForcesOnRun,
        start_mode=parsed.startMode,
    )

    session_name = parsed.session or program_path.stem
    adapter._session.session_name = session_name
    _start_live_server(adapter, session_name)
    _try_auto_install_harness(adapter)
    if modbus_config is not None:
        if not adapter._has_tag_map:
            adapter._enqueue_internal_event(
                "output",
                {
                    "category": "console",
                    "output": "Modbus: no TagMap found in the project; "
                    "only system addresses and plain memory are served\n",
                },
            )
        start_modbus(adapter, modbus_config)

    if parsed.autoReload:
        from pyrung.dap.reload_console import start_autoreload

        banner = start_autoreload(adapter)
        if banner:
            adapter._enqueue_internal_event(
                "output", {"category": "console", "output": f"{banner}\n"}
            )

    # Queue this last, so that a launch that fails later never says the file loaded.
    body: dict[str, Any] = {}
    if snapshot is not None and snapshot.skipped:
        from pyrung.click.tag_map._errors import skipped_addresses_text

        text = skipped_addresses_text(snapshot.skipped, snapshot.file_name)
        adapter._enqueue_internal_event("output", {"category": "console", "output": f"{text}\n"})
        body["skippedAddresses"] = list(snapshot.skipped)
    undecoded = undecoded_text(adapter._runner)
    if undecoded:
        adapter._enqueue_internal_event(
            "output", {"category": "console", "output": f"{undecoded}\n"}
        )
    return body, [("stopped", adapter._stopped_body("entry"))]


def discover_runner(adapter: Any, namespace: dict[str, Any]) -> PLC:
    named_runner = namespace.get("runner")
    if isinstance(named_runner, PLC):
        return named_runner

    runners = adapter._unique_instances(namespace.values(), PLC)
    if len(runners) == 1:
        return runners[0]

    programs = adapter._unique_instances(namespace.values(), Program)
    if len(programs) == 1:
        return PLC(programs[0])

    if not runners and not programs:
        raise adapter.DAPAdapterError(
            "The program defines no PLC and no Program. Define one, or assign the PLC you "
            "want to debug to a variable named runner."
        )
    raise adapter.DAPAdapterError(
        "pyrung cannot tell which PLC to debug. "
        f"Found {len(runners)} PLC(s), {len(programs)} Program(s). "
        "Define exactly one PLC or one Program, or assign the PLC you want to debug "
        "to a variable named runner."
    )


def shutdown(adapter: Any) -> HandlerResult:
    from pyrung.dap.reload_console import stop_autoreload

    # Ask a long console command (``how``, ``prove``) to give up the state
    # lock that the cleanup below needs.
    adapter._cancel.request()

    stop_autoreload(adapter)

    from pyrung.dap.modbus import stop_modbus

    stop_modbus(adapter)
    _stop_live_server(adapter)
    _uninstall_harness(adapter)
    with adapter._state_lock:
        adapter._clear_debug_registrations_locked()
        adapter._runner = None
        adapter._scan_gen = None
        adapter._current_scan_id = None
        adapter._current_step = None
        adapter._current_rung_index = None
        adapter._current_rung = None
        adapter._current_ctx = None
        adapter._configuration_done = False
        adapter._click_provider = None
        adapter._pending_stop = None
    adapter._stop_event.set()
    adapter._pause_event.set()
    return {}, [("terminated", {})]


def _start_live_server(adapter: Any, session_name: str) -> None:
    if adapter._live_server is not None:
        adapter._live_server.stop()
    from pyrung.dap.live import LiveServer

    server = LiveServer(adapter, session_name)
    try:
        server.start()
    except OSError:
        adapter._live_server = None
        return
    adapter._live_server = server


def _stop_live_server(adapter: Any) -> None:
    if adapter._live_server is not None:
        adapter._live_server.stop()
        adapter._live_server = None


def _try_auto_install_harness(adapter: Any) -> None:
    from pyrung.dap.harness_console import try_auto_install

    banner = try_auto_install(adapter)
    if banner is not None:
        adapter._enqueue_internal_event("output", {"category": "console", "output": f"{banner}\n"})


def _uninstall_harness(adapter: Any) -> None:
    from pyrung.dap.harness_console import uninstall_harness

    uninstall_harness(adapter)


@dataclass(frozen=True)
class _LaunchRequestArgs:
    program: Any = None
    session: Any = None
    snapshotPath: Any = None
    autoReload: Any = False
    modbus: Any = None
    speed: Any = None
    startMode: Any = None
    keepForcesOnRun: Any = None
