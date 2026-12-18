"""Answer the pyrungListLinks request.

The console's ``link``, ``unlink``, ``restore`` and ``links`` verbs change the bench
links (see ``pyrung.dap.links``).
"""

from __future__ import annotations

from typing import Any

from pyrung.dap import links

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]


def on_pyrung_list_links(adapter: Any, _args: dict[str, Any]) -> HandlerResult:
    with adapter._state_lock:
        adapter._require_runner_locked()
        body = links.links_body_locked(adapter)
    return body, []
