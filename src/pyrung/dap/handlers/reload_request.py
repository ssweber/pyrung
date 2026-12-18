"""Handle the pyrungReload custom request, a reload that applies the caller's plan.

A plain ``reload`` moves each force and bench change by its tag name.  A client
that knows the new program's tag map (ClickNick) sends a plan instead.  The plan says
where each force, bench change and declared link goes, keyed by the old tag name
(see ``pyrung.dap.reload_console.ReloadPlan``).  The console's ``reload`` takes the
same plan as one JSON argument.  The response body holds the console reload's
``result`` text and ``carried``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pyrung.dap.handlers.simulation import pause_executor
from pyrung.dap.reload_console import _reload_locked, reload_plan

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]


@dataclass(frozen=True)
class _ReloadRequestArgs:
    forces: Any = None
    links: Any = None
    declared: Any = None


def on_pyrung_reload(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    parsed = adapter._parse_request_args(_ReloadRequestArgs, args)
    plan = reload_plan(
        adapter,
        {"forces": parsed.forces, "links": parsed.links, "declared": parsed.declared},
        prefix="pyrungReload",
    )
    with adapter._state_lock:
        adapter._require_runner_locked()
    # As with the console's reload, pause a running continue first, so the last command wins.
    pause_executor(adapter)
    with adapter._state_lock:
        summary, events, carried = _reload_locked(adapter, plan)
    return {"result": summary, "carried": carried}, events
