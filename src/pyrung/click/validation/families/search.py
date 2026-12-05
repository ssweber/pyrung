"""The Search family: search().

laddercodec's Search checks it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from laddercodec import Search

from ..fields import (
    Built,
    Family,
    Unbuildable,
    _not_a_range,
    _NotARange,
    build_cell,
    export_refuses,
    marked_refusals,
    render_arg,
    render_operand,
    split_range,
)
from ..resolve import _ResolutionCache

# The argument of the pyrung call that holds each field of laddercodec's Search. The
# comparison, such as ``DS1..DS10 >= 100``, holds the table, the operator and the value.
_FIELD_ARGUMENTS: dict[str, int | str] = {
    "Search.table_start": 0,
    "Search.table_end": 0,
    "Search.value": 0,
    "Search.op": 0,
    "Search.result": "result",
    "Search.found": "found",
    "Search.continuous": "continuous",
    "Search.oneshot": "oneshot",
}

# pyrung's advice for a refusal of a field, where the advice names pyrung's own calls or
# arguments.
_ADVICE: dict[tuple[str, str], str] = {
    ("bank-not-allowed", "Search.table_start"): (
        "Copy the values into a range in one of those banks and search that."
    ),
    ("bank-not-allowed", "Search.result"): (
        "Map the result to a DS address, and copy it on from there if needed."
    ),
    ("bank-not-allowed", "Search.found"): (
        "Map found to a C bit, and copy it on from there if needed."
    ),
}


def _advice(code: str, field: str, instruction: Any, resolver: _ResolutionCache) -> str | None:
    return _ADVICE.get((code, field))


def search_cell(instruction: Any, *, table: str, value: str, result: str, found: str) -> Built:
    """Build laddercodec's Search for *instruction* from the operands that the export wrote."""
    continuous = bool(instruction.continuous)
    oneshot = bool(instruction.oneshot)

    def rough() -> str:
        comparison = f"{table} {instruction.condition} {value}"
        options = ",continuous=1" * continuous + ",oneshot=1" * oneshot
        return f"search({comparison},result={result},found={found}{options})"

    try:
        start, end = split_range(table)
    except Unbuildable:
        return _not_a_range(table, rough)
    return build_cell(
        lambda **allow: Search(
            table_start=start,
            table_end=end,
            value=value,
            result=result,
            found=found,
            op=instruction.condition,
            continuous=continuous,
            oneshot=oneshot,
            **allow,
        ),
        rough,
    )


def render_value(exporter: Any, table: str, render: Callable[[], str]) -> str:
    """Return the search value that *render* writes, in hex when *table* is in a hex bank."""
    with exporter._hex_constants("exact" if exporter._is_hex_bank_operand(table) else None):
        return render()


def _build(instruction: Any, exporter: Any) -> list[Any]:
    """Return laddercodec's refusals of the Search that the export writes."""
    table = render_arg(exporter, instruction.search_range, "search_range", instruction)
    built = search_cell(
        instruction,
        table=table,
        value=render_value(
            exporter, table, lambda: render_arg(exporter, instruction.value, "value", instruction)
        ),
        result=render_operand(exporter, instruction.result.tag, "result", instruction),
        found=render_operand(exporter, instruction.found.tag, "found", instruction),
    )
    if isinstance(built.error, _NotARange):
        # A table that is not one run of CLICK addresses has a finding of its own.
        raise Unbuildable
    return marked_refusals(built)


FAMILY = Family(
    name="search",
    classes={
        "SearchInstruction": {
            "search_range": "comparison",
            "value": "comparison",
            "result": "result",
            "found": "found flag",
        }
    },
    build=_build,
    arguments=_FIELD_ARGUMENTS,
    advice=_advice,
    ranges={"SearchInstruction": ("search_range",)},
    replaced_codes={
        "CLK_SEARCH_RANGE_BANK": "bank-not-allowed",
        "CLK_SEARCH_RESULT_NOT_DS": "bank-not-allowed",
    },
    export_ignores_allow=export_refuses,
)
