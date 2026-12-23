"""Causal-chain request handling for the DAP adapter.

Owns the ``pyrungCausal`` custom request.  Accepts a single query string
and dispatches to ``runner.cause`` / ``runner.effect`` / ``runner.recovers``
/ ``runner.why``.

Query grammar:

- ``cause:Tag``           — latest recorded transition
- ``cause:Tag@N``         — transition at scan N
- ``cause:Tag:value``     — projected ("how could this reach value")
- ``effect:Tag@N``        — recorded forward walk from scan N
- ``effect:Tag:value``    — projected what-if
- ``recovers:Tag``        — bool + witness/blockers chain
- ``why:Tag``             — the rungs that lead to the tag, with live values
- ``why:Tag1,Tag2``       — multi-tag why (comma-separated)
- ``why:Tag@N``           — the same rungs as they ran in scan N
- ``how:Tag``             — forward reachability path to target
- ``how:Tag1,Tag2``       — multi-tag how (comma-separated, implicit AND)
- ``how:Tag == value``    — expression with comparison (==, !=, <, >, <=, >=)
- ``how:Tag == S.HELD``   — choice label (dotted or bare, resolved via tag choices)
- ``how:Tag1 == v1, Tag2 == v2`` — compound: comma-separated conjuncts mix
  comparisons and bare tags (implicit AND; the walker reorders goals when
  a later conjunct's walk breaks an earlier one)

Response envelope::

    {
        "query": "<echoed query>",
        "command": "cause"|"effect"|"recovers"|"why"|"how",
        "ok":   <bool — chain found / path reachable>,
        "chain": <CausalChain.to_dict() or null>,  (cause/effect/recovers)
        "chain": <LiveRungs.to_dict()>,             (why)
        "path":  <str — Path description>,          (how)
    }
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]

_COMMANDS = ("cause", "effect", "recovers", "why", "how")


@dataclass(frozen=True)
class _CausalRequestArgs:
    query: Any = None


def _parse_value(raw: str) -> Any:
    """Parse the RHS of ``:value`` into bool/int/float/str.

    Booleans win over int ("true"/"false"), then numeric, else the
    original string.  ``null``/``none`` map to Python ``None``.
    """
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


@dataclass(frozen=True)
class _ParsedQuery:
    command: str  # "cause" | "effect" | "recovers"
    tag: str
    scan: int | None
    has_value: bool
    value: Any


def one_scan(scans: Iterable[int | None]) -> int | None:
    """Return the scan that a ``why`` question names behind any of its tags, or None."""
    named = sorted({scan for scan in scans if scan is not None})
    if len(named) > 1:
        raise ValueError(
            f"why shows one scan at a time, and this question names scans {named[0]} and "
            f"{named[1]}. Ask about each scan in a question of its own."
        )
    return named[0] if named else None


def _split_scan(text: str, query: str) -> tuple[str, int | None]:
    """Split ``Tag@N`` into the tag and the scan.  The scan of a plain ``Tag`` is None."""
    tag, at, scan_s = text.partition("@")
    tag = tag.strip()
    if not at:
        return tag, None
    try:
        scan = int(scan_s.strip())
    except ValueError as e:
        raise ValueError(
            f"The scan after '@' must be a whole number, and the query has {scan_s!r}."
        ) from e
    if not tag:
        raise ValueError(f"The query {query!r} has no tag name before '@'.")
    return tag, scan


def _parse_query(query: str) -> _ParsedQuery:
    q = query.strip()
    if ":" not in q:
        raise ValueError(
            f"The query {query!r} has no ':'. Write a command, a colon and a tag, such as "
            "cause:Tag, effect:Tag, recovers:Tag, why:Tag or how:Tag."
        )
    cmd, _, rest = q.partition(":")
    cmd_lower = cmd.lower().strip()
    if cmd_lower not in _COMMANDS:
        raise ValueError(f"Unknown query command {cmd!r}. Use cause, effect, recovers, why or how.")
    rest = rest.strip()
    if not rest:
        raise ValueError(f"The query {query!r} has no tag name. Write the tag after the colon.")

    if cmd_lower == "how":
        return _ParsedQuery(cmd_lower, rest, None, has_value=False, value=None)

    if cmd_lower == "why":
        asked = [_split_scan(each, query) for each in rest.split(",")]
        tags, scan = ",".join(tag for tag, _scan in asked), one_scan(at for _tag, at in asked)
        return _ParsedQuery(cmd_lower, tags, scan, has_value=False, value=None)

    if "@" in rest:
        tag, scan = _split_scan(rest, query)
        if cmd_lower == "recovers":
            raise ValueError("recovers:Tag does not accept @scan. Remove the @ and the scan.")
        return _ParsedQuery(cmd_lower, tag, scan, has_value=False, value=None)

    if ":" in rest:
        tag, _, value_s = rest.partition(":")
        tag = tag.strip()
        if not tag:
            raise ValueError(f"The query {query!r} has no tag name before the value.")
        if cmd_lower == "recovers":
            raise ValueError(
                "recovers:Tag does not accept a value. Remove the second ':' and the value."
            )
        return _ParsedQuery(cmd_lower, tag, None, has_value=True, value=_parse_value(value_s))

    return _ParsedQuery(cmd_lower, rest, None, has_value=False, value=None)


def on_pyrung_causal(adapter: Any, args: dict[str, Any]) -> HandlerResult:
    """Dispatch a causal query to the runner and serialize the chain."""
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
        runner = adapter._require_runner_locked()

    try:
        if pq.command == "how":
            from pyrung.dap.expressions import (
                ExpressionParseError,
                to_conditions,
            )
            from pyrung.dap.expressions import (
                parse as parse_expr,
            )

            try:
                expr = parse_expr(pq.tag)
            except ExpressionParseError as exc:
                raise adapter.DAPAdapterError(f"how: {exc}") from exc
            try:
                conditions = to_conditions(expr, runner.tags)
            except KeyError as exc:
                name = exc.args[0] if exc.args else exc
                raise adapter.DAPAdapterError(f"Unknown tag '{name}' in the how target.") from exc
            path = runner.how(*conditions)
            return {
                "query": parsed_args.query,
                "command": "how",
                "ok": path.reachable,
                "path": str(path),
                "changes": dict(path.changes),
            }, []
        elif pq.command == "why":
            tags = [t.strip() for t in pq.tag.split(",") if t.strip()]
            if not tags:
                raise adapter.DAPAdapterError("why requires at least one tag")
            chain = runner.why(*tags, scan=pq.scan)
            chain_dict = chain.to_dict() if chain is not None else None
            return {
                "query": parsed_args.query,
                "command": "why",
                "ok": chain is not None,
                "chain": chain_dict,
            }, []
        elif pq.command == "cause":
            if pq.has_value:
                chain = runner.cause(pq.tag, to=pq.value)
            else:
                chain = runner.cause(pq.tag, scan=pq.scan)
        elif pq.command == "effect":
            if pq.has_value:
                chain = runner.effect(pq.tag, from_=pq.value)
            else:
                chain = runner.effect(pq.tag, scan=pq.scan)
        else:  # recovers
            ok = runner.recovers(pq.tag)
            # Attach the witness/blockers chain so the UI can render either case.
            from pyrung.core.tag import Tag as TagClass

            if isinstance(pq.tag, TagClass):
                resting = pq.tag.default
            else:
                resting = runner._resolve_resting_value(pq.tag)
            witness = runner.cause(pq.tag, to=resting)
            return {
                "query": parsed_args.query,
                "command": "recovers",
                "ok": bool(ok),
                "chain": witness.to_dict() if witness is not None else None,
            }, []
    except ValueError as e:
        raise adapter.DAPAdapterError(str(e)) from e

    chain_dict = chain.to_dict() if chain is not None else None
    ok = chain is not None and getattr(chain, "mode", None) != "unreachable"
    return {
        "query": parsed_args.query,
        "command": pq.command,
        "ok": bool(ok),
        "chain": chain_dict,
    }, []
