"""Click validation for TXT initial values that a CLICK does not load as written."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pyclickplc.addresses import format_address_display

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

    Return None when CLICK's nickname import refuses *char*.  A CLICK loads the low byte of
    the character's code point, not the Windows-1252 byte that a Copy stores.  It loads a
    control character other than tab as a blank.  A CLICK C2-03CPU on firmware 4.00 was
    observed doing this for each of the 256 bytes.
    """
    if char in ("\n", "\r"):
        return None
    code = ord(char)
    if code < 0x20 and char != "\t":
        return BLANK_CHAR
    return TXT_CHARS[code & 0xFF]


def _starts(address: str, loaded: str) -> str:
    if loaded == BLANK_CHAR:
        return f"A CLICK starts {address} blank."
    return f"A CLICK starts {address} with the byte {char_to_byte(loaded):02X}h."


def _evaluate_txt_initial_values(
    program: Program,
    facts: ProgramFacts,
    tag_map: TagMap,
    mode: ValidationMode,
) -> list[ClickFinding]:
    """Return a finding for each TXT initial value that a CLICK does not load as written."""
    records = nickname_records(tag_map, blocks=_program_banks(program))
    first_locations = _first_tag_locations(facts)
    findings: list[ClickFinding] = []
    for _, record in sorted(records.items()):
        value = record.initial_value
        if record.memory_type != "TXT" or len(value) != 1:
            continue
        loaded = _click_loaded_initial_value(value)
        if loaded == value:
            continue
        address = format_address_display(record.memory_type, record.address)
        named = f"{address} ({record.nickname})" if record.nickname else address
        if loaded is None:
            loads = (
                f"CLICK's nickname import refuses the row for {address}, so CLICK gets no "
                "nickname, comment or initial value for it."
            )
        else:
            loads = f"A CLICK loads it as another character. {_starts(address, loaded)}"
        findings.append(
            ClickFinding(
                code=CLK_TXT_INITIAL_VALUE,
                severity=_route_severity(CLK_TXT_INITIAL_VALUE, mode),
                message=(
                    f"{named} has the initial value {value!r} ({code_point(value)}). {loads}"
                ),
                location=first_locations.get(record.nickname, "tag_map"),
                suggestion=(
                    f"Leave the default blank, and store {value!r} with copy() in a rung on "
                    "system.sys.first_scan."
                ),
            )
        )
    return findings


__all__ = ["_click_loaded_initial_value", "_evaluate_txt_initial_values"]
