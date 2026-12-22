"""Click validation for initial values that a CLICK does not load as written."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING

from pyclickplc.addresses import AddressRecord, format_address_display

from pyrung.click.tag_map._merge import _same_value
from pyrung.click.tag_map._nickname_io import export_rows, values_from_file
from pyrung.core.storage import TXT_CHARS, char_to_byte, code_point, holds_char

from .findings import (
    CLK_RETENTIVE_INITIAL_VALUE,
    CLK_TXT_INITIAL_REFUSED,
    CLK_TXT_INITIAL_VALUE,
    ClickFinding,
    ValidationMode,
    _route_severity,
)
from .identity import _first_tag_locations
from .nicknames import _program_banks

if TYPE_CHECKING:
    from pyrung.click.tag_map import TagMap
    from pyrung.core.program import Program
    from pyrung.core.validation.walker import ProgramFacts

_DROPS_ROW = "CLICK's nickname import drops the whole row, with its nickname and comment."
_WONT_OPEN = "CLICK's nickname import keeps it, but then CLICK cannot open the project."

#: What a CLICK does with each byte as a TXT initial value in pyrung's nickname file.  Each
#: entry is the byte that the PLC loads, or why CLICK cannot take the byte.  The PLC loads
#: the low byte of the character's code point, not the byte that a Copy stores.
#: ``tests/fixtures/txt_table.json`` holds the CLICK readings, and a test holds this table
#: to them.
_TXT_INITIAL_LOADS: tuple[int | str, ...] = tuple(
    {0x0A: _DROPS_ROW, 0x0D: _DROPS_ROW, 0x1A: _WONT_OPEN}.get(byte, ord(char) & 0xFF)
    for byte, char in enumerate(TXT_CHARS)
)


def _txt_initial_value_finding(
    record: AddressRecord, mode: ValidationMode, location: str, in_file: str | None = None
) -> ClickFinding | None:
    """Return the finding for *record*'s TXT initial value, or None if a CLICK loads it.

    Pass *in_file* when the value comes from a nickname file, not from a tag's default. The
    advice then says to change the file, because no default in the program sets it.
    """
    value = record.initial_value
    if record.memory_type != "TXT" or len(value) != 1 or not holds_char(value):
        return None
    loads = _TXT_INITIAL_LOADS[char_to_byte(value)]
    if loads == char_to_byte(value):
        return None
    address = format_address_display(record.memory_type, record.address)
    named = f"{address} ({record.nickname})" if record.nickname else address
    has = f"{named} has the initial value {value!r} ({code_point(value)})."
    clear = (
        f"Clear the Initial Value of {address} in {in_file}"
        if in_file is not None
        else "Leave the default blank"
    )
    # A copy on the first scan would overwrite a retentive value at every STOP -> RUN.
    retentive = record.retentive
    kept = ". A CLICK never loads the initial value of a retentive address."
    if isinstance(loads, str):
        then = kept if retentive else f", and copy {value!r} into {address} on the first scan."
        return ClickFinding(
            code=CLK_TXT_INITIAL_REFUSED,
            severity=_route_severity(CLK_TXT_INITIAL_REFUSED, mode),
            message=f"{has} {loads} {clear}{then}",
            location=location,
        )
    then = (
        kept
        if retentive
        else f", and store {value!r} with copy() in a rung on system.sys.first_scan."
    )
    return ClickFinding(
        code=CLK_TXT_INITIAL_VALUE,
        severity=_route_severity(CLK_TXT_INITIAL_VALUE, mode),
        message=f"{has} A CLICK starts {address} with the byte {loads:02X}h instead.",
        location=location,
        suggestion=f"{clear}{then}",
    )


def _refuse_txt_initial_values(
    records: Iterable[AddressRecord],
    location: str,
    in_file: Mapping[int, str] | None = None,
) -> None:
    """Raise ``ValueError`` with the finding for each TXT initial value that CLICK cannot take.

    pyclickplc refuses to write such a nickname file.  This gives pyrung's words first.
    *in_file* maps the address key of each record whose value comes from a nickname file to
    that file's name.
    """
    in_file = in_file or {}
    findings = (
        _txt_initial_value_finding(record, "strict", location, in_file.get(record.addr_key))
        for record in records
    )
    refused = [
        str(finding)
        for finding in findings
        if finding is not None and finding.code == CLK_TXT_INITIAL_REFUSED
    ]
    if refused:
        raise ValueError("\n".join(refused))


def _retentive_initial_value_finding(
    record: AddressRecord, mode: ValidationMode, location: str
) -> ClickFinding | None:
    """Return the finding for a default written on *record*'s retentive tag, or None for zero."""
    if _same_value(record.memory_type, record.initial_value, ""):
        return None
    address = format_address_display(record.memory_type, record.address)
    named = f"{address} ({record.nickname})" if record.nickname else address
    return ClickFinding(
        code=CLK_RETENTIVE_INITIAL_VALUE,
        severity=_route_severity(CLK_RETENTIVE_INITIAL_VALUE, mode),
        message=(
            f"{named} is retentive and has the initial value {record.initial_value}. "
            "A CLICK never loads the initial value of a retentive address."
        ),
        location=location,
        suggestion=(
            "Remove retentive=True to load the value at each STOP to RUN, or remove the default."
        ),
    )


def _evaluate_initial_values(
    program: Program,
    facts: ProgramFacts,
    tag_map: TagMap,
    mode: ValidationMode,
) -> list[ClickFinding]:
    """Return a finding for each initial value that a CLICK does not load as written.

    A CLICK never loads the initial value of a retentive row. The row gets
    CLK_RETENTIVE_INITIAL_VALUE if the author wrote the value as a default. A value that only
    the imported nickname file holds gets no finding.

    A retentive row gets no CLK_TXT_INITIAL_VALUE. It still gets CLK_TXT_INITIAL_REFUSED,
    because the export refuses to write that value.
    """
    records, _, unloaded = export_rows(tag_map, blocks=_program_banks(program))
    in_file = values_from_file(tag_map, records)
    first_locations = _first_tag_locations(facts)
    found: list[ClickFinding] = []
    for key, record in sorted(records.items()):
        location = first_locations.get(record.nickname, "tag_map")
        if key in unloaded:
            never_loaded = _retentive_initial_value_finding(record, mode, location)
            if never_loaded is not None:
                found.append(never_loaded)
        finding = _txt_initial_value_finding(record, mode, location, in_file.get(key))
        if finding is None:
            continue
        if record.retentive and finding.code == CLK_TXT_INITIAL_VALUE:
            continue
        found.append(finding)
    return found


__all__ = [
    "_TXT_INITIAL_LOADS",
    "_evaluate_initial_values",
    "_refuse_txt_initial_values",
]
