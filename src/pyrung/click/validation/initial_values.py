"""Click validation for TXT initial values that a CLICK does not load as written."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from pyclickplc.addresses import AddressRecord, format_address_display

from pyrung.click.tag_map._nickname_io import nickname_records
from pyrung.core.storage import BLANK_CHAR, TXT_CHARS, char_to_byte, code_point

from .findings import (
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


def _click_loaded_initial_value(char: str) -> str | None:
    """Return the character that a CLICK starts a TXT with when its initial value is *char*.

    Return None for a line feed or a carriage return, because CLICK's nickname import
    refuses the whole row.  A CLICK loads the low byte of the character's code point, not
    the Windows-1252 byte that a Copy stores.  It loads a byte below 20h other than tab as a
    blank.  A CLICK C2-03CPU was observed doing this for each byte from 01h to FFh but the
    two line breaks, with the values set through CLICK's nickname import.  No one has tested
    "\\x00".
    """
    if char in _LINE_BREAKS:
        return None
    code = ord(char)
    if code < 0x20 and char != "\t":
        return BLANK_CHAR
    return TXT_CHARS[code & 0xFF]


#: The initial values that CLICK's nickname import refuses with their whole row.
_LINE_BREAKS = ("\n", "\r")


def _starts(address: str, loaded: str) -> str:
    if loaded == BLANK_CHAR:
        return f"A CLICK starts {address} blank."
    return f"A CLICK starts {address} with the byte {char_to_byte(loaded):02X}h."


def _txt_initial_value_finding(
    record: AddressRecord, mode: ValidationMode, location: str
) -> ClickFinding | None:
    """Return the finding for *record*'s TXT initial value, or None if a CLICK loads it."""
    value = record.initial_value
    if record.memory_type != "TXT" or len(value) != 1:
        return None
    loaded = _click_loaded_initial_value(value)
    if loaded == value:
        return None
    address = format_address_display(record.memory_type, record.address)
    named = f"{address} ({record.nickname})" if record.nickname else address
    suggestion = (
        f"Leave the default blank, and store {value!r} with copy() in a rung on "
        "system.sys.first_scan."
    )
    if loaded is None:
        return ClickFinding(
            code=CLK_TXT_INITIAL_VALUE,
            severity="error",
            message=(
                f"{named} has the initial value {value!r} ({code_point(value)}). CLICK's "
                f"nickname import refuses the whole row for {address}, with its nickname and "
                f"comment. Leave the default blank, and copy {value!r} into {address} on the "
                "first scan."
            ),
            location=location,
        )
    return ClickFinding(
        code=CLK_TXT_INITIAL_VALUE,
        severity=_route_severity(CLK_TXT_INITIAL_VALUE, mode),
        message=(
            f"{named} has the initial value {value!r} ({code_point(value)}). A CLICK loads "
            f"it as another character. {_starts(address, loaded)}"
        ),
        location=location,
        suggestion=suggestion,
    )


def _is_refused_txt_initial_value(finding: ClickFinding) -> bool:
    """Return True for a finding that no nickname file can carry, which the export refuses."""
    return finding.code == CLK_TXT_INITIAL_VALUE and "refuses the whole row" in finding.message


def _refuse_txt_line_breaks(records: Iterable[AddressRecord], location: str) -> None:
    """Raise ``ValueError`` with the finding for each TXT initial value of a line break.

    pyclickplc refuses to write such a nickname file.  This gives pyrung's words first.
    """
    refused = [
        str(finding)
        for record in records
        if record.memory_type == "TXT"
        and record.initial_value in _LINE_BREAKS
        and (finding := _txt_initial_value_finding(record, "strict", location)) is not None
    ]
    if refused:
        raise ValueError("\n".join(refused))


def _evaluate_txt_initial_values(
    program: Program,
    facts: ProgramFacts,
    tag_map: TagMap,
    mode: ValidationMode,
) -> list[ClickFinding]:
    """Return a finding for each TXT initial value that a CLICK does not load as written."""
    records = nickname_records(tag_map, blocks=_program_banks(program))
    first_locations = _first_tag_locations(facts)
    findings = (
        _txt_initial_value_finding(record, mode, first_locations.get(record.nickname, "tag_map"))
        for _, record in sorted(records.items())
    )
    return [finding for finding in findings if finding is not None]


__all__ = [
    "_click_loaded_initial_value",
    "_evaluate_txt_initial_values",
    "_is_refused_txt_initial_value",
    "_refuse_txt_line_breaks",
]
