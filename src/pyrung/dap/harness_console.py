"""Harness integration for the DAP debug session.

Auto-installs the autoharness when Physical+link= annotations are detected
at launch, and keeps the session's bench links (``pyrung.dap.links``) applied
across reloads. Console verbs: ``harness status``, ``harness install``,
``harness remove``.
"""

from __future__ import annotations

from collections.abc import Collection, Hashable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pyrung.core.harness import CoilWiring, Harness
from pyrung.dap import execution_flow
from pyrung.dap.console import ConsoleResult, register
from pyrung.dap.waiting import ProgramView, WaitingLink, view_locked

if TYPE_CHECKING:
    from pyrung.dap.links import BenchDrop, BenchLink, SettledLinks


def install_harness(adapter: Any) -> Harness:
    """Install a harness on the current runner, even one with no declared couplings.

    Nothing is settled yet.  The caller settles once the bench links are in.
    """
    harness = Harness(adapter._require_runner_locked())
    harness._install()
    harness.on_patches_applied = _make_patch_listener(adapter)
    adapter._harness = harness
    return harness


@dataclass(frozen=True)
class StagedHarness:
    """A harness installed and fit on a runner, for the adapter to take or throw away."""

    #: ``None`` when the program and the bench links have no coupling.
    harness: Harness | None
    #: The bench links the fit kept.
    bench_links: dict[str, BenchLink]
    #: The banner for the debug console, or ``None`` when there is nothing to say.
    banner: str | None
    #: The links that wait for a rung, by their feedback's key.
    waiting_links: dict[str, WaitingLink]
    #: What became of each bench link and waiting link.
    settled: SettledLinks


def stage_harness(
    adapter: Any,
    view: ProgramView,
    bench_links: Mapping[str, BenchLink],
    carry: Collection[CoilWiring] = (),
    drops: list[BenchDrop] | None = None,
    *,
    waiting: Sequence[tuple[Hashable, WaitingLink]] = (),
    old_view: ProgramView | None = None,
) -> StagedHarness:
    """Install the harness for the couplings of *view*'s runner plus *bench_links*, and
    settle it.

    The bench links and the *waiting* links settle first (:func:`settle_links`), so a
    link with an end that no rung reaches waits.  Only the runner changes, so a reload
    can stage the harness on the new runner and still keep the old one if a later step
    fails.  :func:`commit_harness` hands the result to the adapter.
    """
    from pyrung.dap.links import fit_bench_links, settle_links

    runner = view.runner
    harness = Harness(runner)
    # The install finds the program's links first, so a declared link that cannot run
    # raises here.
    harness._install()
    harness.on_patches_applied = _make_patch_listener(adapter)
    settled = settle_links(view, bench_links, waiting, old_view)
    kept, notes = fit_bench_links(runner, harness, settled.bench, adapter._bench_links_on, drops)
    notes = [*settled.notes, *notes]
    # The one settle, over the couplings that run with the bench links in.
    harness._settle(carry)

    summary = harness.coupling_summary()
    n_bool = len(summary["bool_couplings"])
    n_profile = len(summary["profile_couplings"])
    total = n_bool + n_profile

    if total == 0:
        harness.uninstall()
        return StagedHarness(None, kept, "\n".join(notes) or None, settled.waiting, settled)

    kinds: dict[str, int] = {"delay": n_bool} if n_bool else {}
    for coupling in summary["profile_couplings"]:
        kinds[coupling["kind"]] = kinds.get(coupling["kind"], 0) + 1
    parts = [f"{count} {kind}" for kind, count in kinds.items()]
    banner = f"Harness: {total} feedback loop(s) ({', '.join(parts)}); `harness status` for details"
    if kept:
        banner += f"\n{len(kept)} bench change(s) to the wiring; `links` for details"
    return StagedHarness(harness, kept, "\n".join([banner, *notes]), settled.waiting, settled)


def commit_harness(adapter: Any, staged: StagedHarness) -> None:
    """Give the adapter a staged harness, the bench links it kept and the links that wait."""
    from pyrung.dap.links import links_changed

    adapter._harness = staged.harness
    adapter._bench_links = staged.bench_links
    adapter._waiting = adapter._waiting.with_links(staged.waiting_links)
    links_changed(adapter)


def try_auto_install(
    adapter: Any,
    carry: Collection[CoilWiring] = (),
    drops: list[BenchDrop] | None = None,
) -> str | None:
    """Install the harness for the program's couplings plus the bench links.

    The session's bench links and waiting links settle on the program first.  Returns a
    banner string for the debug console, or ``None`` if there are no couplings and
    nothing to report.
    """
    if adapter._runner is None:
        return None
    staged = stage_harness(
        adapter,
        view_locked(adapter),
        adapter._bench_links,
        carry,
        drops,
        waiting=list(adapter._waiting.links.items()),
    )
    commit_harness(adapter, staged)
    return staged.banner


def uninstall_harness(adapter: Any) -> None:
    """Uninstall the harness if present."""
    harness: Harness | None = adapter._harness
    if harness is not None:
        harness.uninstall()
        adapter._harness = None


def _make_patch_listener(adapter: Any) -> Any:
    """Build the callback that fires when the harness applies patches."""

    def on_patches(notifications: list[tuple[str, Any, str]]) -> None:
        if not notifications:
            return

        parts = [f"{tag}={value!r}" for tag, value, _prov in notifications]
        text = f"[harness] {', '.join(parts)}\n"
        adapter._enqueue_internal_event("output", {"category": "console", "output": text})

        capture = getattr(adapter, "_capture", None)
        if capture is not None and capture.recording:
            from pyrung.dap.capture import scans_committed
            from pyrung.dap.console import quote_name

            scans = scans_committed(adapter)
            runner = adapter._runner
            timestamp = runner.current_state.timestamp if runner else 0.0
            scan_id = (
                runner.current_state.scan_id
                if runner
                else getattr(adapter, "_current_scan_id", None)
            )
            for tag, value, provenance in notifications:
                capture.append(
                    f"patch {quote_name(tag)} {value!r}",
                    scan_id,
                    timestamp,
                    provenance=provenance,
                    scans=scans,
                )

    return on_patches


# ---------------------------------------------------------------------------
# Console verb
# ---------------------------------------------------------------------------


@register(
    "harness", usage="harness <install|remove|status>", group="capture", hint="needs physical+link="
)
def _cmd_harness(adapter: Any, expression: str) -> ConsoleResult:
    parts = expression.strip().split()
    if len(parts) < 2:
        raise adapter.DAPAdapterError("Usage: harness install | harness remove | harness status")

    sub = parts[1].lower()

    if sub == "status":
        return _harness_status(adapter)
    if sub == "install":
        return _harness_install(adapter)
    if sub == "remove":
        return _harness_remove(adapter)

    raise adapter.DAPAdapterError(
        f"Unknown harness subcommand '{sub}'. Use: install, remove, status"
    )


def _harness_status(adapter: Any) -> ConsoleResult:
    harness: Harness | None = adapter._harness
    if harness is None:
        return ConsoleResult("Harness: not installed")

    summary = harness.coupling_summary()
    lines: list[str] = [f"Harness: {'active' if summary['installed'] else 'inactive'}"]

    for bc in summary["bool_couplings"]:
        tv = bc.get("trigger_value")
        en_label = f"{bc['en']}=={tv}" if tv is not None else bc["en"]
        lines.append(
            f"  bool  {en_label} -> {bc['fb']}  "
            f"(on={bc['on_delay_ms']}ms, off={bc['off_delay_ms']}ms)"
        )
    for ac in summary["profile_couplings"]:
        tv = ac.get("trigger_value")
        en_label = f"{ac['en']}=={tv}" if tv is not None else ac["en"]
        lines.append(f"  {ac['kind']}  {en_label} -> {ac['fb']}  ({ac['keys']})")

    pending = summary["pending_patches"]
    if pending:
        lines.append(f"  {pending} pending patch(es)")

    return ConsoleResult("\n".join(lines))


def _harness_install(adapter: Any) -> ConsoleResult:
    if adapter._harness is not None:
        return ConsoleResult("Harness already installed; use `harness remove` first")

    adapter._require_runner_locked()
    # A scan paused mid-way began before the install and would commit over its seeding.
    execution_flow.invalidate_mid_scan(adapter)
    banner = try_auto_install(adapter)
    if banner is None:
        return ConsoleResult(
            "Nothing to install, because no feedback tag has a link in the program or on the bench."
        )
    return ConsoleResult(banner)


def _harness_remove(adapter: Any) -> ConsoleResult:
    if adapter._harness is None:
        return ConsoleResult("Harness not installed")
    execution_flow.invalidate_mid_scan(adapter)
    uninstall_harness(adapter)
    return ConsoleResult("Harness removed")
