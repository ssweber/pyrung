"""The whole conformance suite: every group, on the checked-in manifest.

Export the CLICK project (ladder CSVs and nicknames, for ClickNick's Review Changes) with::

    make conformance-export OUT=path/to/dir

The whole suite is more than CLICK's 8000 steps, so CLICK loads it as nine projects.
Each project is one part, named for what it covers (``PARTS``)::

    make conformance-export PART=coils OUT=path/to/coils
    make conformance-export PART=copy OUT=path/to/copy
    make conformance-export PART=math OUT=path/to/math
    make conformance-export PART=drum1 OUT=path/to/drum1  (and drum2, drum3)
    make conformance-export PART=control OUT=path/to/control
    make conformance-export PART=system OUT=path/to/system
    make conformance-export PART=boot OUT=path/to/boot

Each part's main program writes its own layout hash to ``DS1``. A run against a real PLC
reads that hash to pick the part's groups (``build_for``).

The parts ``units``, ``fixed_scan``, ``text_flasher``, ``follow_flags``, ``follow_values``,
``follow_timing``, ``follow_extra``, the ``follow2_*`` parts and ``modbus_raw`` have memory of
their own (``APART_PARTS``), apart from the whole suite.
You run ``fixed_scan`` with CLICK's fixed scan on, and its export says how.

Picked cases load as one project with every case rung in main (``build_main``), for
ClickNick's PLC queue.  Each keeps its slot and its hash::

    make conformance-export CASES=word_store,drum/events_are_edges OUT=path/to/dir

Regenerate the ClickNick workspace's ``src/plc/`` (for Review Changes) with::

    make conformance-workspace
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from pyrung.conformance import (
    BuildMismatchError,
    ConformanceProgram,
    Endpoint,
    Group,
    build_program,
    load_manifest,
    read_program_hash,
)
from tests.conformance import test_modbus_raw
from tests.conformance.coils import (
    test_coil_phase,
    test_coil_range,
    test_coil_timing,
    test_coils,
    test_deb_off,
    test_deb_zero,
    test_flasher_off,
    test_flasher_td,
    test_out,
    test_out_more,
    test_td_write,
)
from tests.conformance.conditions import (
    test_compare,
    test_text_compare,
)
from tests.conformance.copy import (
    test_block,
    test_copy_more,
    test_fill_binary,
    test_pack_point,
    test_past_bank_write,
    test_past_clean,
    test_plc_stores,
    test_real_bits,
    test_real_text,
    test_text,
    test_txt_bytes,
    test_txt_end,
    test_word_floor,
    test_word_store,
)
from tests.conformance.drum_shift_search import (
    test_bad_jump,
    test_drum,
    test_drum_close,
    test_drum_ds,
    test_drum_idle,
    test_drum_jump,
    test_drum_pins,
    test_drum_preset,
    test_drum_rule,
    test_drum_settle,
    test_drum_trace,
    test_search,
    test_search_more,
    test_shift,
)
from tests.conformance.math import (
    test_agg_more,
    test_hex_div_down,
    test_hex_divmod,
    test_math,
    test_math_error,
    test_math_flags,
    test_math_more,
    test_math_order,
    test_math_range,
    test_math_terms,
    test_numeric,
    test_pow_doubles,
    test_real_sum,
    test_store_probe,
    test_term_zero,
)
from tests.conformance.program_control import (
    test_call_more,
    test_call_twice,
    test_end_early,
    test_for_count,
    test_for_dd_minus,
    test_for_more,
    test_for_signed,
    test_loop,
    test_loop_call,
    test_ret_branch,
)
from tests.conformance.rungs import (
    test_cont_box,
    test_paste_risk,
    test_row_solve,
    test_rung_semantics,
    test_solve_order,
)
from tests.conformance.system import (
    test_boot_read,
    test_faults,
    test_flag_carry,
    test_flag_more,
    test_flag_probe,
    test_flag_steps,
    test_system,
)
from tests.conformance.timers_counters import (
    test_counters,
    test_fixed_scan,
    test_reset_pins,
    test_td_count_on,
    test_timers,
    test_tof_rewrite,
    test_unit_minute,
    test_unit_pairs,
)

MANIFEST_PATH = Path(__file__).with_name("manifest.toml")
#: The layout of the parts with memory of their own (``APART_PARTS``).
APART_MANIFEST_PATH = Path(__file__).with_name("manifest_apart.toml")
#: Cases that passed on a real CLICK, as they are now (``record_confirmations``).
CONFIRMED_PATH = Path(__file__).with_name("confirmed.toml")
#: What the probes with no answer yet read on a real CLICK (``probe_kit.record_readings``).
READINGS_PATH = Path(__file__).with_name("readings.toml")
#: The ClickNick workspace linked to the conformance CLICK project.
WORKSPACE_PATH = Path(__file__).with_name("workspace")

#: Every group in the suite. A new case module adds its ``group`` here.
ALL_GROUPS = [
    # First, so its fault-flag cases read SC40/SC43/SC44 before any other group can raise
    # them on the same scan.
    test_system.group,
    # Right after system. Its probes read SC40/SC43/SC44/SC46 after their own instructions,
    # so only system's cases can raise those flags first on a scan.
    test_faults.group,
    test_rung_semantics.group,
    test_math.group,
    test_drum.group,
    test_drum_trace.group,
    test_drum_rule.group,
    test_drum_jump.group,
    test_drum_settle.group,
    test_drum_close.group,
    test_out.group,
    test_loop.group,
    test_coils.group,
    test_text.group,
    test_block.group,
    test_shift.group,
    test_solve_order.group,
    test_search.group,
    test_counters.group,
    test_numeric.group,
    test_timers.group,
    test_call_twice.group,
    test_ret_branch.group,
    test_loop_call.group,
    test_row_solve.group,
    test_cont_box.group,
    test_for_count.group,
    test_paste_risk.group,
    # CLICK may refuse a drum in a For body at paste, so this group runs after the groups that
    # CLICK has run.
    test_drum_idle.group,
    # Last, so that no other group's rung reads SC46 on a scan where a Math error raised it.
    test_math_error.group,
    # The grey-area probes (probe_kit.py). Each probe reads a flag right after its own op, or
    # waits for a scan that it starts off (SC46). Nothing they raise reaches a group above.
    test_word_store.group,
    test_real_bits.group,
    test_real_sum.group,
    test_drum_pins.group,
    test_drum_pins.branch_group,
    test_drum_pins.limits_group,
    test_math_more.group,
    test_math_more.hex_group,
    test_agg_more.group,
    test_copy_more.group,
    test_copy_more.block_group,
    test_out_more.group,
    test_for_more.group,
    test_call_more.group,
    test_boot_read.boot_group,
    test_boot_read.rtc_group,
    test_boot_read.wide_group,
    test_coil_range.group,
    test_compare.group,
    test_boot_read.flag_group,
    # After every group. Its probes raise SC43 and SC46 on purpose, and a flag stays up to the
    # end of the scan. Any group after it that reads a flag would see them. For example,
    # text/to_binary read SC43 on a scan where a store probe raised it.
    test_store_probe.group,
    # After the store probes too. These probes raise flags on purpose and leave them up to the
    # end of the scan, so no group that reads a flag may run after them.
    test_flag_probe.group,
    # The last group. It writes past the DD bank on a CLICK, so you may leave it out.
    test_past_bank_write.group,
]

#: Group names per CLICK project, by instruction chapter (``docs/instructions/``). The split
#: keeps each part under ``PART_STEP_BUDGET``. Every group is in exactly one part.
#: The registers come from the manifest either way. A group's subroutine is therefore the
#: same in its part as in the whole project, and moving a group between parts changes no
#: case's hash. Groups run in ``ALL_GROUPS`` order, so main calls them in that order.
#: A group that CLICK may refuse at paste comes last in its part. Its subroutine and call
#: rung are then the last to delete.
PARTS: dict[str, tuple[str, ...]] = {
    # Contacts, coils, timers and counters. ``compare`` is last because the editor may refuse
    # its 2-char literal.
    "coils": (
        "out",
        "coils",
        "counters",
        "timers",
        "out_more",
        "coil_range",
        "compare",
    ),
    # ``past_write`` is last. It writes past the DD bank on a CLICK, so you can leave out its
    # subroutine and call rung. Nothing depends on it.
    "copy": (
        "text",
        "block",
        "word_store",
        "real_bits",
        "copy_more",
        "block_more",
        "past_write",
    ),
    # ``store_probe`` is last. It raises fault flags, and no group after it may read them.
    "math": (
        "math",
        "numeric",
        "math_error",
        "real_sum",
        "math_more",
        "hex_math",
        "agg_more",
        "store_probe",
    ),
    # The drums are too many for one project. CLICK may refuse ``drum_limits`` at paste.
    "drum1": ("drum", "drum_trace", "drum_rule", "drum_jump", "drum_limits"),
    "drum2": ("drum_settle", "drum_close", "drum_idle", "drum_pins"),
    "drum3": ("shift", "search", "drum_branch"),
    # How a rung is solved, and program control. ``loop_call`` runs its rungs in main, after
    # every call rung.
    "control": (
        "rungs",
        "loop",
        "solve_order",
        "call_twice",
        "ret_branch",
        "loop_call",
        "row_solve",
        "cont_box",
        "for_count",
        "paste_risk",
        "for_more",
        "call_more",
    ),
    # ``system`` runs first (see test_system.py). The groups that read a fault flag follow it.
    "system": ("system", "faults", "flag_probe"),
    # Not by chapter. A person boots the PLC between its runs, ``rtc_set`` moves the clock and
    # ``for_wide`` may make a scan of over a second. So this part holds no wall-clock case.
    "boot": ("boot_read", "rtc_set", "for_wide", "flag_scan"),
}


@dataclass(frozen=True)
class ApartPart:
    """A CLICK project on memory of its own, outside the whole suite's layout.

    Its groups' registers and raw memory come from ``manifest_apart.toml`` and
    ``memory.OWNED_APART``. They may repeat the suite's, so it never runs in one project
    with the suite's groups. It changes no other part's hash, however much it grows.
    If *fixed_scan_ms* is set, a person runs it with CLICK's fixed scan on, at that time.
    """

    groups: tuple[str, ...]
    fixed_scan_ms: int | None = None


#: Every group on memory of its own, in the order main calls them.
APART_GROUPS = [
    test_unit_pairs.group,
    # ``GROUP=unit_pairs`` leaves this group out, because it waits a minute.
    test_unit_minute.group,
    test_fixed_scan.group,
    test_text_compare.group,
    test_flasher_td.group,
    # The groups that read a flag run first in their part.
    test_flag_more.flag_boxes,
    test_flag_more.flag_halves,
    test_math_terms.group,
    test_search_more.group,
    test_real_text.group,
    # Writes past the DD bank, so you can delete it. It is last but one in its part.
    test_past_clean.group,
    test_for_dd_minus.group,
    test_bad_jump.group,
    test_drum_preset.group,
    test_deb_zero.group,
    test_coil_timing.group,
    test_td_write.group,
    test_word_floor.group,
    test_flasher_off.group,
    test_txt_end.group,
    # The follow2_* parts.
    test_flag_steps.flag_steps,
    test_flag_steps.flag_reads,
    # Alone in its part. Its op is the scan's last Math, and its reads are the next scan's
    # first rungs.
    test_flag_carry.group,
    test_term_zero.group,
    test_pack_point.group,
    test_drum_ds.drum_ds,
    test_drum_ds.jump_return,
    test_coil_phase.deb_fall,
    test_coil_phase.flash_zero,
    test_tof_rewrite.group,
    # Stops the PLC on a 200 ms watchdog. Run it alone, with the watchdog at 10000 ms.
    test_for_signed.group,
    # A reset held on while its rung is on.
    test_reset_pins.group,
    # A debounce's off TD while its coil is off.
    test_deb_off.group,
    # Stores and a TD write that a CLICK was read making in programs of their own.
    test_plc_stores.group,
    test_td_count_on.group,
    # Stores that a CLICK was read making in programs of their own.
    test_fill_binary.group,
    # A Math step past the largest double or below the smallest normal one, a minus sign before
    # Inf, NaN or 0, and the sign of the 0 of a division by zero and of a sum.
    test_math_range.group,
    # The order in which a CLICK reads a Math formula typed without brackets.
    test_math_order.group,
    # Hex Math stores that a CLICK was read making in a program of its own.
    test_hex_divmod.group,
    # A hex division of a value below 0, read on a CLICK in a program of its own.
    test_hex_div_down.group,
    # Which fault flags a Math sets, read on a CLICK in a program of its own.
    test_math_flags.group,
    # What a decimal Math's power stores into a DS, a DD and a DF, read on a CLICK.
    test_pow_doubles.group,
    # A conditional END in main, over a TOF, a timer in seconds and a down counter. Its rungs
    # run in main, and an END there skips every rung below it.
    test_end_early.group,
    # The byte that a text Copy stores for a Windows-1252 character, read on a CLICK.
    test_txt_bytes.group,
    # Raw Modbus requests (test_modbus_raw.py drives it).
    test_modbus_raw.group,
]

APART_PARTS: dict[str, ApartPart] = {
    # Timers in different units with one delay, and Done on one scan. The test is the relation
    # between them, which holds or fails whatever time a scan takes.
    "units": ApartPart(("unit_pairs", "unit_minute")),
    # The scan that CLICK counts, for curiosity. Only fixed scan mode makes that a number.
    "fixed_scan": ApartPart(("fixed_scan",), fixed_scan_ms=100),
    # What = and not-equal do with a TXT, above all a blank. It is a project of its own
    # because no block of the suite has a slot left, and a blank needs a TXT that no project
    # has written. It also asks what a flasher's frozen off TD does when a lowered preset ends
    # its on phase.
    "text_flasher": ApartPart(("text_compare", "flasher_td")),
    # The follow-up cases are in several parts, because CLICK's editor freezes on a paste of
    # much over 150 rungs. This part asks what SC43 and SC44 follow.
    "follow_flags": ApartPart(("flag_boxes", "flag_halves")),
    # This part asks about values.
    "follow_values": ApartPart(
        ("math_terms", "search_more", "real_text", "past_clean", "for_dd_minus")
    ),
    # This part asks about timing. It covers a drum's jump to a bad step, when a drum reads a
    # step's preset, a debounce's off side and a flasher's on phase of 0. It also holds a Word
    # store below -32768, because there was room.
    "follow_timing": ApartPart(
        ("bad_jump", "drum_preset", "deb_zero", "coil_timing", "word_floor")
    ),
    # A fourth part for what the others left. It covers a flasher's off phase of 0 or below,
    # a TD written into a running debounce and flasher, and a Real's text running past TXT1000.
    "follow_extra": ApartPart(("flasher_off", "td_write", "txt_end")),
    # Which steps leave a fault flag on. A coil reads each flag right after its step.
    "follow2_flags": ApartPart(("flag_steps",)),
    # A flag after a box that did not run, a quiet math error's 0 in a larger formula, and a
    # decimal point packed into a DD.
    "follow2_values": ApartPart(("flag_reads", "term_zero", "pack_point")),
    # SC40 and SC46 across a scan boundary. It is alone, so nothing runs between the op and
    # the reads.
    "follow2_carry": ApartPart(("flag_carry",)),
    # A DS drum preset held from the reset, and a bad jump on the drum rung's return.
    "follow2_drums": ApartPart(("drum_ds", "jump_return")),
    # A debounce's off count at its fall, flashers on presets of 0, and a TOF's TD written to 0.
    "follow2_coils": ApartPart(("deb_fall", "flash_zero", "tof_rewrite")),
    # For counts whose runs stop the PLC on a 200 ms watchdog. It is alone in its part.
    "follow2_for": ApartPart(("for_signed",)),
    # A down counter's reset and an RTON's reset held on while the rung is on, and a debounce's
    # off TD while its coil is off.
    "follow3_reset": ApartPart(("reset_pins", "deb_off")),
    # Stores of a fraction, NaN, Inf and text past the Real range, and a TON's TD written
    # mid-count.  A CLICK was read making each in a program of its own.
    "follow4_reads": ApartPart(("plc_stores", "td_count_on")),
    # A Fill of a number into TXT registers, and Copy Binary into a DD or a DF.  A CLICK was
    # read making each in a program of its own.  It also asks what a Math formula does with a
    # step past the largest double or below the smallest normal one, with a minus sign before
    # Inf, NaN or 0, and with the sign of a 0, because follow5_order has no rung left. This
    # part has one rung left.
    "follow5_reads": ApartPart(("fill_binary", "math_range")),
    # Math formulas typed without brackets, read in CLICK's order.
    "follow5_order": ApartPart(("math_order",)),
    # What a hex Math's division and MOD store, which fault flags a Math sets, and what a
    # decimal Math's power stores.  A CLICK was read making each in a program of its own.
    "follow6_reads": ApartPart(("hex_divmod", "hex_div_down", "math_flags", "pow_doubles")),
    # A conditional END in main over a TOF, a timer in seconds and a down counter. It is alone
    # in its part, because its END skips every rung below it in main.
    "end_early": ApartPart(("end_early",)),
    # The bytes that a text Copy stores for each of these constants.
    # - the euro sign and a right single quotation mark
    # - an ASCII code such as $0A, alone
    # - the text "A$0AB", whose $0A is plain characters inside the quotes
    # A CLICK was read making each in a program of its own.
    "follow7_reads": ApartPart(("txt_bytes",)),
    # Values staged for raw Modbus reads, and the echo of raw writes. test_raw_requests uses
    # them.
    "modbus_raw": ApartPart(("modbus_raw",)),
}

#: The longest scan (ms) a part's cases assume, unless ``PART_SCAN_LIMITS_MS`` names the part.
#: Main keeps the longest SD10 in DS2. On a real PLC, a longest scan past the limit voids the
#: run.
SCAN_LIMIT_MS = 50
PART_SCAN_LIMITS_MS: dict[str, int] = {
    # ``for_wide`` runs two For loops of 65536 and 65537 runs on one scan, about 2.2 s.
    "boot": 3000,
    # CLICK's fixed scan of 100 ms, plus a margin.
    "fixed_scan": 150,
    # ``for_signed`` takes 1287 ms on a CLICK. That is its longest scan, shown in SD12.
    "follow2_for": 2000,
}

#: The CLICK steps that a part may take, as laddercodec's ``steps()`` counts them. This is
#: CLICK's 8000 steps, less a margin for the error in the count and for the items that CLICK
#: has not measured.
PART_STEP_BUDGET = 7500

#: Rungs that a ``follow_*`` or ``follow2_*`` part may export (``R,`` rows of the CSVs).
#: CLICK's editor freezes on a larger paste. ``test_build.py`` holds each part to this limit.
FOLLOW_RUNG_LIMIT = 150


_PAST_BANK = (
    "it writes past the DD bank. A run cut off can leave DD1531 holding 5, and a later "
    "faults/pointer_past_bank_lands then fails"
)

#: Groups whose cases cannot be picked to run in main (``build_main``), and why.  A group
#: that main calls more than once a scan, and a case that runs in-process only, are refused
#: without an entry here.
MAIN_REFUSED: dict[str, str] = {
    "ret_branch": "its Return must end a subroutine, and main has none to end",
    "boot_read": "a person boots the PLC between its runs",
    "rtc_set": "it moves the PLC's clock, and a run cut off leaves it moved for a person to set",
    "flag_scan": (
        "it reads fault flags across a scan, so its reading depends on the rungs of part "
        "boot around it (flag_carry asks the same alone)"
    ),
    "fixed_scan": "a person turns on CLICK's fixed scan before it runs",
    "for_signed": "it stops the PLC on its watchdog unless a person sets that to 10000 ms",
    "modbus_raw": "test_raw_requests drives it, and it writes outside its own memory",
    "past_write": _PAST_BANK,
    "past_clean": _PAST_BANK,
}

#: Groups whose cases can be picked only with no case of another group, and why.
MAIN_ALONE: dict[str, str] = {
    "for_wide": "its scans of over a second are past the 50 ms every other case assumes",
}


def groups(part: str | None = None) -> list[Group]:
    """Return every group of *part* (``None`` is the whole suite), in ``ALL_GROUPS`` order."""
    if part is None:
        return list(ALL_GROUPS)
    if part in APART_PARTS:
        return [g for g in APART_GROUPS if g.name in APART_PARTS[part].groups]
    if part not in PARTS:
        known = ", ".join([*PARTS, *APART_PARTS])
        raise ValueError(f"Unknown part {part!r}; choose one of {known}")
    return [g for g in ALL_GROUPS if g.name in PARTS[part]]


def scan_limit_ms(part: str | None = None) -> int:
    """Return the longest scan, in ms, that the cases of *part* assume.

    The whole suite (``None``) runs only on a local target. Its limit is the largest of its
    parts' limits.
    """
    if part is None:
        return max(scan_limit_ms(p) for p in PARTS)
    return PART_SCAN_LIMITS_MS.get(part, SCAN_LIMIT_MS)


def build(part: str | None = None) -> ConformanceProgram:
    """Return the program for *part* (``None`` is the whole suite) on its manifest."""
    manifest = APART_MANIFEST_PATH if part in APART_PARTS else MANIFEST_PATH
    return build_program(
        groups(part), load_manifest(manifest), part=part, scan_limit_ms=scan_limit_ms(part)
    )


def build_apart() -> ConformanceProgram:
    """Return every group on memory of its own, as one program, for a local target."""
    limit = max(scan_limit_ms(p) for p in APART_PARTS)
    return build_program(APART_GROUPS, load_manifest(APART_MANIFEST_PATH), scan_limit_ms=limit)


def build_for(endpoint: Endpoint | None, names: list[str] | None = None) -> ConformanceProgram:
    """Return the build that is loaded at *endpoint*.

    That build is the part, or the whole suite, whose layout hash is in the ``DS1`` of the
    endpoint. A local target (``None``) runs the whole suite. If *names* asks only for groups
    on memory of their own, a local target runs those groups instead. It runs them in their
    own part if one part holds them all. Otherwise it runs every group on memory of its own,
    as one program.

    Raises:
        BuildMismatchError: ``DS1`` holds no layout hash of a build of the suite, or *names*
            are not all in the part that matches.
        ValueError: *names* includes a group that no part has.
    """
    if endpoint is None:
        apart = {g.name for g in APART_GROUPS}
        if not names or not apart.issuperset(names):
            return build()
        for part, held in APART_PARTS.items():
            if set(held.groups).issuperset(names):
                return build(part)
        return build_apart()
    found = read_program_hash(endpoint)
    if names:
        # Only the parts that hold every asked group are built, so a mismatch fails at once.
        holders = _holding(names)
        candidates = {part: build(part) for part in holders}
        for candidate in candidates.values():
            if candidate.program_hash == found:
                return candidate
        asked = f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else names[0]
        are = "are" if len(names) > 1 else "is"
        if None in candidates:
            whole = candidates[None].program_hash
            raise BuildMismatchError(
                f"{endpoint} runs a program with layout hash {found}, but {asked} {are} in "
                f"the whole suite (layout hash {whole}). Load the whole suite "
                "(make conformance-export)."
            )
        layouts = " or ".join(
            f"part {p} (layout hash {c.program_hash})" for p, c in candidates.items()
        )
        where = " or ".join(f"part {p}" for p in candidates)
        raise BuildMismatchError(
            f"{endpoint} runs a program with layout hash {found}, but {asked} {are} in {layouts}. "
            f"Load {where} (make conformance-export PART={'|'.join(map(str, candidates))}). "
            f"{_PICK_HINT}"
        )
    known: list[str] = []
    for part in [*PARTS, *APART_PARTS, None]:
        candidate = build(part)
        if candidate.program_hash == found:
            return candidate
        known.append(f"{part or 'whole'} {candidate.program_hash}")
    raise BuildMismatchError(
        f"{endpoint} runs a program with layout hash {found}, but the suite has layout hash "
        f"{', '.join(known)}. "
        f"Export the part again (make conformance-export "
        f"PART={'|'.join([*PARTS, *APART_PARTS])}) and load it. {_PICK_HINT}"
    )


def parse_picks(text: str) -> list[str]:
    """The entries of a pick: ``group`` or ``group/id``, split at commas.

    An entry ``@path`` reads more entries from that file, one or more a line, with ``#``
    starting a comment.

    Raises:
        ValueError: A pick file cannot be read.
    """
    entries: list[str] = []
    for raw in text.split(","):
        entry = raw.strip()
        if entry.startswith("@"):
            path = Path(entry[1:])
            try:
                text_of_file = path.read_text(encoding="utf-8")
            except OSError as exc:
                raise ValueError(f"Cannot read the pick file {path}: {exc.strerror}") from None
            for line in text_of_file.splitlines():
                line = line.split("#", 1)[0].strip()
                if line:
                    entries.extend(parse_picks(line))
        elif entry:
            entries.append(entry)
    return entries


def main_refusal(group: Group, case_id: str | None = None) -> str | None:
    """Why *group*, or its case *case_id*, cannot be picked to run in main, or ``None`` when it can."""
    if group.name in MAIN_REFUSED:
        return MAIN_REFUSED[group.name]
    if group.calls != 1:
        return (
            f"main calls {group.subroutine} {group.calls} times a scan, and its cases count calls"
        )
    if all(c.in_process_only is not None for c in group.cases):
        return "it runs in-process only"
    if case_id is not None:
        c = next(c for c in group.cases if c.id == case_id)
        if c.in_process_only is not None:
            return f"it runs in-process only: {c.in_process_only}"
    return None


def main_refusals() -> dict[str, str]:
    """Every case that cannot be picked to run in main, as ``group/id``, and why."""
    return {
        f"{g.name}/{c.id}": reason
        for g in (*ALL_GROUPS, *APART_GROUPS)
        for c in g.cases
        if (reason := main_refusal(g, c.id)) is not None
    }


def pick(entries: list[str]) -> tuple[list[Group], dict[str, frozenset[str]]]:
    """The groups of a pick, in the order main runs them, and the ids picked in each.

    An entry is ``group/id`` for one case or ``group`` for every case of the group (its
    in-process-only cases are reported skipped, as in a part).  A group picked whole has no
    entry in the ids.  Groups run in ``ALL_GROUPS`` (or ``APART_GROUPS``) order and cases in
    group order, whatever the order of *entries*.

    Raises:
        ValueError: An entry names no group or case, a case cannot run in main
            (``main_refusal``), groups of the whole suite are mixed with groups on memory of
            their own, groups of two parts apart are mixed, or a group that must run alone
            (``MAIN_ALONE``) has company.
    """
    known = {g.name: g for g in (*ALL_GROUPS, *APART_GROUPS)}
    # Group name -> picked case ids, or None for every case.
    chosen: dict[str, set[str] | None] = {}
    unknown: list[str] = []
    for entry in entries:
        name, _, case_id = entry.partition("/")
        group = known.get(name)
        if group is None or (case_id and all(c.id != case_id for c in group.cases)):
            unknown.append(entry)
        elif not case_id:
            chosen[name] = None
        elif name not in chosen:
            chosen[name] = {case_id}
        elif (ids := chosen[name]) is not None:
            ids.add(case_id)
    if unknown:
        raise ValueError(f"No conformance group or case {', '.join(unknown)}")
    if not chosen:
        raise ValueError("Pick at least one case, as group/id or as a group for all its cases.")

    refused: list[str] = []
    for name, ids in chosen.items():
        for case_id in sorted(ids) if ids is not None else [None]:
            reason = main_refusal(known[name], case_id)
            if reason is not None:
                label = f"{name}/{case_id}" if case_id else name
                refused.append(f"{label}: {reason}")
    if refused:
        raise ValueError("These cannot run in main:\n  " + "\n  ".join(refused))

    apart_names = {g.name for g in APART_GROUPS}
    apart = sorted(name for name in chosen if name in apart_names)
    if apart and len(apart) != len(chosen):
        own = "are on memory of their own" if len(apart) > 1 else "is on memory of its own"
        raise ValueError(
            f"{', '.join(apart)} {own}, "
            "apart from the whole suite. Pick them in a project of their own."
        )
    parts = sorted({p for p, held in APART_PARTS.items() if set(apart) & set(held.groups)})
    if len(parts) > 1:
        raise ValueError(
            f"Cases of parts {', '.join(parts)} are picked together. Each part on memory of "
            "its own was read on a CLICK alone, and a case may need its part's company. "
            "Pick from one of them at a time."
        )
    for name, reason in MAIN_ALONE.items():
        if name in chosen and len(chosen) > 1:
            raise ValueError(f"Pick {name} alone, since {reason}.")

    order = APART_GROUPS if apart else ALL_GROUPS
    picked = [g for g in order if g.name in chosen]
    return picked, {name: frozenset(ids) for name, ids in chosen.items() if ids is not None}


def build_main(entries: list[str]) -> ConformanceProgram:
    """The picked cases (``pick``) as one project whose case rungs all run in main.

    Each case keeps its manifest slot, so its registers, and the hash a CLICK confirms,
    are those of its part.

    Raises:
        ValueError: The pick is refused (``pick``), or it takes more than
            ``PART_STEP_BUDGET`` CLICK steps.
    """
    from pyrung.click.ladder._exporter import program_steps

    picked, only = pick(entries)
    names = {g.name for g in picked}
    apart = bool(names & {g.name for g in APART_GROUPS})
    owners = {**PARTS, **{p: a.groups for p, a in APART_PARTS.items()}}
    limit = max(scan_limit_ms(p) for p, held in owners.items() if names & set(held))
    program = build_program(
        picked,
        load_manifest(APART_MANIFEST_PATH if apart else MANIFEST_PATH),
        scan_limit_ms=limit,
        main=True,
        only=only,
    )
    steps = program_steps(program.tag_map, program.program)
    if steps.total > PART_STEP_BUDGET:
        raise ValueError(
            f"The pick takes about {steps.total} CLICK steps, over the {PART_STEP_BUDGET} a "
            "project may take. Pick fewer cases."
        )
    return program


#: What a run that finds a project of picked cases needs.
_PICK_HINT = "A project of picked cases runs with the same pick in CASES=, not GROUP=."


def _holding(names: list[str]) -> list[str | None]:
    """Return the parts that hold every group in *names*, or ``None`` (the whole suite) if none."""
    wanted = set(names)
    every = {g.name for g in (*ALL_GROUPS, *APART_GROUPS)}
    if unknown := sorted(wanted - every):
        raise ValueError(f"Unknown conformance group(s) {', '.join(unknown)}")
    found: list[str | None] = [p for p, held in PARTS.items() if wanted <= set(held)]
    found += [p for p, apart in APART_PARTS.items() if wanted <= set(apart.groups)]
    return found or [None]


def fixed_scan_note(part: str | None) -> str | None:
    """Return what a person sets in CLICK before running *part*, or ``None`` if nothing."""
    ms = APART_PARTS[part].fixed_scan_ms if part in APART_PARTS else None
    if ms is None:
        return None
    return (
        f"Part {part} runs in fixed scan mode: in the CLICK software turn fixed scan on "
        f"(SC202) and set the scan time (SD13) to {ms} ms, write the project to the PLC, and "
        f"run `make test-conformance PLC=...`. "
        'See tests/conformance/RUNNING.md, "Fixed scan part".'
    )


def _print_layout(program: ConformanceProgram) -> None:
    for g in program.groups:
        print(
            f"  {g.subroutine}: hash {g.group_hash} in DS{g.hash_register}, "
            f"{len(g.cases)} case(s), slots DS{g.register(1)}..DS{g.layout.last_register}"
        )


def _export_main(program: ConformanceProgram, out_dir: str, spec: str) -> int:
    from pyrung.click.ladder import pyrung_to_ladder
    from pyrung.click.ladder._exporter import program_steps

    out = program.export(out_dir)
    bundle = pyrung_to_ladder(program.program, program.tag_map, validate=False)
    steps = program_steps(program.tag_map, program.program).total
    rungs = sum(row[0] == "R" for row in bundle.main_rows)
    print(
        f"Wrote {out} (cases in main, layout {program.program_hash} in DS1, scans of at most "
        f"{program.scan_limit_ms} ms, about {steps} steps, {rungs} rungs in main)"
    )
    for g in program.groups:
        ids = ", ".join(c.id for _, c in g.cases)
        print(f"  {g.name}: hash {g.group_hash} in DS{g.hash_register}, {ids}")
    for name, c in program.skipped:
        print(f"  {name}/{c.id}: in-process only, left out")
    print(f"Run it with the same pick: make test-conformance PLC=... CASES={spec}")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tests.conformance.suite",
        description="Export the conformance program as CLICK ladder CSVs, or as pyrung "
        "source into a ClickNick workspace.",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("out_dir", nargs="?", help="write main.csv, subroutines/, nicknames.csv")
    target.add_argument(
        "--workspace",
        nargs="?",
        const=str(WORKSPACE_PATH),
        metavar="DIR",
        help=f"replace DIR/src/plc (default {WORKSPACE_PATH})",
    )
    chosen = parser.add_mutually_exclusive_group()
    chosen.add_argument(
        "--part",
        choices=sorted([*PARTS, *APART_PARTS]),
        help="only that part's groups, as its own CLICK project (default: the whole suite)",
    )
    chosen.add_argument(
        "--cases",
        metavar="PICK",
        help="only these cases, every rung in main: group/id or group, comma-separated, "
        "@file for a file of them",
    )
    args = parser.parse_args(argv)
    if args.cases is not None:
        if args.workspace is not None:
            parser.error("--cases writes a project of its own. Give an out_dir, not --workspace.")
        try:
            program = build_main(parse_picks(args.cases))
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 2
        return _export_main(program, args.out_dir, args.cases)
    program = build(args.part)
    label = f"part {args.part}, layout" if args.part else "layout"
    note = fixed_scan_note(args.part)
    limit = f"scans of at most {program.scan_limit_ms} ms"

    if args.workspace is None:
        out = program.export(args.out_dir)
        print(f"Wrote {out} ({label} {program.program_hash} in DS1, {limit})")
        _print_layout(program)
        if note is not None:
            print(note)
        return 0

    workspace = Path(args.workspace)
    source = program.export_workspace(workspace)
    print(f"Wrote {source} ({label} {program.program_hash} in DS1, {limit})")
    _print_layout(program)
    if not (workspace / "csv").is_dir():
        print(
            f"Note: {workspace / 'csv'} is missing, so ClickNick has no CLICK snapshot to "
            "diff against yet. Link this folder as the workspace in ClickNick first "
            "(see its README.md)."
        )
    print(
        "Next, in ClickNick: Review Changes -> Copy to Click -> paste in CLICK -> save -> "
        "write to the PLC. New nicknames: clicknick-cli tag apply."
    )
    if note is not None:
        print(note)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
