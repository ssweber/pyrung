"""Answer the ``cause`` and ``why`` questions of a DAP client.

Owns the ``pyrungCausal`` custom request.  Accepts a single query string
and dispatches to ``runner.cause`` / ``runner.why``.

Query grammar:

- ``cause:Tag``           — what differed in the last scan that changed the tag
- ``cause:Tag@N``         — what differed in scan N
- ``why:Tag``             — the rungs that lead to the tag, with live values
- ``why:Tag1,Tag2``       — multi-tag why (comma-separated)
- ``why:Tag@N``           — the same rungs as they ran in scan N.  A name that holds ``@`` or
  ``:`` needs quotes, as in ``why:"Mot@or"@5``

Response envelope::

    {
        "query": "<echoed query>",
        "command": "cause"|"why",
        "ok":   <bool — whether there is an answer>,
        "chain": <StepCause.to_dict() or null>,    (cause)
        "chain": <LiveRungs.to_dict()>,            (why)
        "reason": <str — why cause has no answer>,
    }
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pyrung.dap.waiting import asked_name, known_name, view_locked

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]

_COMMANDS = ("cause", "why")


@dataclass(frozen=True)
class _CausalRequestArgs:
    query: Any = None


@dataclass(frozen=True)
class _ParsedQuery:
    command: str  # "cause" | "why"
    tag: str
    scan: int | None


def _parse_query(query: str) -> _ParsedQuery:
    q = query.strip()
    if ":" not in q:
        raise ValueError(
            f"The query {query!r} has no ':'. Write a command, a colon and a tag, such as "
            "cause:Tag or why:Tag."
        )
    cmd, _, rest = q.partition(":")
    cmd_lower = cmd.lower().strip()
    if cmd_lower not in _COMMANDS:
        raise ValueError(f"Unknown query command {cmd!r}. Use cause or why.")
    rest = rest.strip()
    if not rest:
        raise ValueError(f"The query {query!r} has no tag name. Write the tag after the colon.")

    if cmd_lower == "why":
        return _ParsedQuery(cmd_lower, rest, None)

    if "@" in rest:
        tag, _, scan_s = rest.partition("@")
        tag = tag.strip()
        try:
            scan = int(scan_s.strip())
        except ValueError as e:
            raise ValueError(
                f"The scan after '@' must be a whole number, and the query has {scan_s!r}."
            ) from e
        if not tag:
            raise ValueError(f"The query {query!r} has no tag name before '@'.")
        return _ParsedQuery(cmd_lower, tag, scan)

    if ":" in rest:
        raise ValueError("cause:Tag does not accept a value. Remove the second ':' and the value.")

    return _ParsedQuery(cmd_lower, rest, None)


def on_pyrung_causal(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    """Dispatch a causal query to the runner and serialize the answer."""
    parsed_args = adapter._parse_request_args(_CausalRequestArgs, args)

    if not isinstance(parsed_args.query, str):
        raise adapter.DAPAdapterError("The query must be text such as cause:Tag.")
    if not parsed_args.query.strip():
        raise adapter.DAPAdapterError(
            "The query is empty. Write a command and a tag, such as cause:Tag."
        )

    try:
        pq = _parse_query(parsed_args.query)
    except ValueError as e:
        raise adapter.DAPAdapterError(str(e)) from e

    with adapter._state_lock:
        view = view_locked(adapter)
    runner = view.runner

    # A CLICK address asks about the tag at it, as in the Console.
    tag = known_name(view, pq.tag) or pq.tag
    try:
        if pq.command == "why":
            from pyrung.dap.console import why_question

            tags, scan = why_question([t.strip() for t in pq.tag.split(",") if t.strip()])
            if not tags:
                raise adapter.DAPAdapterError("why requires at least one tag")
            answer = runner.why(*(asked_name(view, tag) for tag in tags), scan=scan)
        else:
            answer = runner.cause(tag, scan=pq.scan)
    except ValueError as e:
        raise adapter.DAPAdapterError(str(e)) from e

    body = {
        "query": parsed_args.query,
        "command": pq.command,
        "ok": answer is not None,
        "chain": answer.to_dict() if answer is not None else None,
    }
    if answer is None:
        from pyrung.dap.console import why_no_change

        body["reason"] = why_no_change(runner, tag, pq.scan)
    return body, []
