"""Hot-reload console commands for the DAP adapter.

Provides ``reload`` and ``autoreload [off]`` commands that re-execute the
program while preserving PLC state (tags, memory, forces, waiting patches, time mode).  The
watcher covers every Python file under the program directory.
"""

from __future__ import annotations

import importlib
import os
import runpy
import sys
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pyrsistent import pmap

from pyrung.core import PLC
from pyrung.core._source import clear_source_index
from pyrung.core.harness import (
    CoilWiring,
    Coupling,
    Harness,
    coil_feedback,
    link_problem,
    rename_coil_state,
    rename_coil_wiring,
)
from pyrung.core.site_memory import (
    PLANT_FEEDBACK_SITE,
    instruction_memory,
    remap_site_memory_report,
    seed_new_edge_memory,
)
from pyrung.core.state import SystemState
from pyrung.dap.breakpoints import BreakpointManager
from pyrung.dap.console import ConsoleResult, json_argument, refuse_words, register
from pyrung.dap.handlers.lifecycle_launch import (
    ClickBinding,
    commit_click_project,
    module_in_folder,
    stage_click_project,
    undecoded_text,
)
from pyrung.dap.harness_console import StagedHarness, commit_harness, stage_harness
from pyrung.dap.links import BenchDrop, BenchLink, active_overrides, bench_active, in_program
from pyrung.dap.waiting import (
    ProgramView,
    WaitingForce,
    WaitingLink,
    WaitingTable,
    is_reached,
    knows,
    split_enable,
    waits,
)

HandlerResult = tuple[dict[str, Any], list[tuple[str, dict[str, Any] | None]]]


def _addresses(tag_map: Any) -> dict[str, str] | None:
    """Return each mapped tag's CLICK address, or ``None`` when the program has no tag map."""
    if tag_map is None:
        return None
    return {slot.logical_name: slot.hardware_address for slot in tag_map.mapped_slots()}


@dataclass(frozen=True)
class ReloadPlan:
    """Where a reload puts each force, bench change and declared link, by old tag name.

    ``forces`` maps a forced tag to the tag it moves to, or to ``None`` to release
    it.  ``links`` maps a bench change's feedback to ``{"en": enable, "fb": feedback}``,
    to ``{"cut": True, "fb": feedback}`` for a cut, or to ``None`` to remove it.
    ``declared`` maps the feedback of a link that the old program declares to the
    feedback of the link that the new program declares in its place.  The coil then
    keeps its state.  A force or bench change that the plan leaves out follows its
    tag name.
    """

    forces: Mapping[str, Any] = field(default_factory=dict)
    links: Mapping[str, Any] = field(default_factory=dict)
    declared: Mapping[str, Any] = field(default_factory=dict)


@dataclass(eq=False)
class _Carry:
    """One force, bench change or declared link in a reload, with what became of it."""

    #: The old name of the forced tag, or of the link's feedback.
    tag: str
    kind: str
    planned: bool
    #: The name it goes to in the new program.  ``None`` when released or dropped.
    to: str | None = None
    value: Any = None
    entry: BenchLink | None = None
    new_entry: BenchLink | None = None
    #: The link a declared link's coil runs as in the new program.
    coupling: Coupling | None = None
    released: bool = False
    #: Why it was dropped, ``None`` while it is kept.
    reason: str | None = None
    #: The tag the reason is about.
    about: str | None = None
    detail: str | None = None
    #: The waiting force that this force was before the reload, if it waited.
    before: WaitingForce | None = None
    #: The waiting force that this force is after the reload, if it waits.
    after: WaitingForce | None = None
    #: The waiting link that this bench change was before the reload, if it waited.
    link_before: WaitingLink | None = None
    #: The waiting link that this bench change is after the reload, if it waits.  Before
    #: the settle, a link that waited holds here the link to settle.
    link_after: WaitingLink | None = None

    @property
    def dropped(self) -> bool:
        return self.reason is not None

    def drop(self, reason: str, about: str | None = None, detail: str | None = None) -> None:
        self.reason, self.about, self.detail = reason, about, detail


_LABELS = {
    "force": "force",
    "link": "bench change",
    "cut": "bench change",
    "declared": "declared link",
}


def _place(targets: dict[_Carry, tuple[str, Any]]) -> None:
    """Give each force or link in *targets* its new name.

    If two forces or bench changes end on one tag, they would fight over it, and
    neither is the right one to keep.  So drop each one whose tag another also
    takes, planned or not.  A force dropped this way is released.
    """
    by_name: dict[str, list[_Carry]] = {}
    for carry, (name, _new_entry) in targets.items():
        by_name.setdefault(name, []).append(carry)
    for carry, (name, new_entry) in targets.items():
        others = [other for other in by_name[name] if other is not carry]
        if others:
            names = " and ".join(f"the {_LABELS[other.kind]} on {other.tag}" for other in others)
            verb = "goes" if len(others) == 1 else "go"
            carry.drop("conflict", name, f"{names} also {verb} to {name}")
            carry.released = carry.kind == "force"
            continue
        carry.to, carry.new_entry = name, new_entry


def _plan_forces(
    old_forces: Mapping[str, Any], plan: Mapping[str, Any], waiting: WaitingTable
) -> tuple[list[_Carry], set[str]]:
    """Return a carry for each force and each plan entry, and the keys of the waiting
    forces that the plan names.

    A plan entry can name a waiting force by its tag, its address or its key.  That force
    then goes where the plan says, as a force on the PLC does.
    """
    carries: list[_Carry] = []
    targets: dict[_Carry, tuple[str, Any]] = {}
    planned_waiting: set[str] = set()

    def place(carry: _Carry, tag: str) -> None:
        raw = plan.get(tag, tag)
        if raw is None:
            carry.released = True
        elif isinstance(raw, str) and raw.strip():
            targets[carry] = (raw.strip(), None)
        else:
            carry.drop("bad plan", tag, "its plan is not a tag name or null")

    for tag, value in old_forces.items():
        carry = _Carry(tag, "force", planned=tag in plan, value=value)
        carries.append(carry)
        place(carry, tag)
    for tag in plan:
        if tag in old_forces:
            continue
        entry = waiting.find(tag)
        if entry is None or entry.key in planned_waiting:
            carry = _Carry(tag, "force", planned=True)
            carry.drop("not forced", tag, f"{tag} is not forced")
        else:
            planned_waiting.add(entry.key)
            carry = _Carry(tag, "force", planned=True, value=entry.value, before=entry)
            place(carry, tag)
        carries.append(carry)
    _place(targets)
    return carries, planned_waiting


def _wait_again(entry: WaitingForce, view: ProgramView) -> WaitingForce:
    """Return *entry* as it waits in the program that *view* shows.

    A force keyed by an address takes the tag that the program names there.  A force
    keyed by a tag name takes the tag's address, if the program gives it one.
    """
    if entry.address is not None:
        return replace(entry, name=view.name_at(entry.address))
    address = view.address_of(entry.key)
    return WaitingForce(address or entry.key, entry.key, address, entry.value)


def _settle(runner: PLC, carries: list[_Carry]) -> WaitingTable:
    """Apply each waiting force whose tag a rung of *runner* now reaches.

    Return the table of the forces that still wait.  If a force that the reload carried
    and a waiting force end on one tag, the carried force keeps the tag and the waiting
    force is dropped.  Two waiting forces that end on one tag are both dropped.
    """
    by_name: dict[str, list[_Carry]] = {}
    by_key: dict[str, list[_Carry]] = {}
    for carry in carries:
        after = carry.after
        if after is None or carry.dropped:
            continue
        name = after.name
        if name is not None and not waits(runner, name):
            by_name.setdefault(name, []).append(carry)
        else:
            by_key.setdefault(after.key, []).append(carry)
    for name, group in by_name.items():
        if name in runner.forces:
            for carry in group:
                carry.drop("conflict", name, f"the force on {name} keeps {name}")
            continue
        for carry in _one_wins(group, name):
            try:
                runner.force(name, carry.value)
            except Exception:
                carry.drop("not forceable", name)
                continue
            carry.to, carry.after = name, None
    kept: dict[str, WaitingForce] = {}
    for key, group in by_key.items():
        for carry in _one_wins(group, key):
            assert carry.after is not None
            kept[key] = carry.after
    return WaitingTable(kept)


def _patch_target(name: str, old_view: ProgramView, new_view: ProgramView) -> str | None:
    """Return the tag of the new program that a patch on *name* goes to, or None.

    A patch goes where a force goes.  It follows its tag name.  If no rung uses that name,
    it goes to the tag that a rung uses at the same address.  A Modbus client can patch a
    tag that no rung uses, so such a patch stays, or follows its address to a new name.
    """
    if is_reached(new_view.runner, name):
        return name
    address = new_view.address_of(name) or old_view.address_of(name)
    moved = new_view.name_at(address) if address is not None else None
    if moved is not None and is_reached(new_view.runner, moved):
        return moved
    return name if knows(new_view, name) else moved


def _carry_patches(old_view: ProgramView, new_view: ProgramView) -> list[str]:
    """Queue the old runner's waiting patches on the new runner.

    Return a sentence for each patch that moved to another tag or address, and for each
    that was dropped.  These patches are not in ``carried``, because a client reads an
    entry there as a force or a link.
    """
    patches = dict(old_view.runner.pending_patches)
    targets = {name: _patch_target(name, old_view, new_view) for name in patches}

    def other_type(name: str, target: str) -> Any:
        """Return the new tag if its type differs from the old one, or None."""
        old_tag, new_tag = old_view.tag_named(name), new_view.tag_named(target)
        differs = old_tag is not None and new_tag is not None and old_tag.type != new_tag.type
        return new_tag if differs else None

    lines: list[str] = []
    for name, value in patches.items():
        target = targets[name]
        if target is None:
            lines.append(
                f"Dropped the patch on {name} because no rung of the new program uses {name}."
            )
            continue
        if (new_tag := other_type(name, target)) is not None:
            lines.append(
                f"Dropped the patch on {name} because {target} is {_type_name(new_tag)} "
                "in the new program."
            )
            continue
        stays = targets.get(target) == target and other_type(target, target) is None
        if target != name and stays:
            lines.append(f"Dropped the patch on {name} because {target} has a patch of its own.")
            continue
        try:
            # A Modbus write stays queued for a tag that no rung uses. PLC.patch() refuses its name.
            new_view.runner._input_overrides.patch({target: value})
        except (ValueError, TypeError) as exc:
            lines.append(f"Dropped the patch on {name} because the new program refuses it ({exc}).")
            continue
        old, new = old_view.address_of(name), new_view.address_of(target)
        if target != name:
            lines.append(f"Moved the patch on {name} to {target}" + (f" at {new}." if new else "."))
        elif old is None and new is not None:
            lines.append(f"The patch on {name} is now at {new}.")
        elif old != new:
            lines.append(f"The patch on {name} moved from {old} to {new or 'no address'}.")
    return lines


def _one_wins(group: list[_Carry], where: str) -> list[_Carry]:
    """Return the force of *group* that keeps *where*, and drop the rest.

    A force that came through the reload wins over one that waited before it.  Two of
    the same kind lose together, as :func:`_place` drops them.
    """
    if len(group) == 1:
        return group
    carried = [carry for carry in group if carry.before is None]
    winners = carried if len(carried) == 1 else []
    for carry in group:
        if carry not in winners:
            others = " and ".join(
                f"the force on {other.tag}" for other in group if other is not carry
            )
            carry.drop("conflict", where, f"{others} also goes to {where}")
    return winners


_PLAN_LINK_KEYS = frozenset({"en", "fb", "cut"})


def _planned_ends(fb: str, cut: bool, raw: Any) -> tuple[str, str | None] | str:
    """Return the feedback and enable that *raw* plans for the bench change on *fb*.

    A cut has no enable.  Return why the plan is wrong instead, if it is.
    """
    if not isinstance(raw, Mapping):
        return "its plan is not an object or null"
    unknown = sorted(str(key) for key in raw if key not in _PLAN_LINK_KEYS)
    if unknown:
        return f"its plan has unknown key(s) {', '.join(unknown)}"
    target, en, plan_cut = raw.get("fb"), raw.get("en"), raw.get("cut", False)
    if not isinstance(target, str) or not target.strip():
        return "its plan names no feedback (fb)"
    if not isinstance(plan_cut, bool):
        return "its plan's cut is not true or false"
    target = target.strip()
    if plan_cut:
        if en is not None:
            return "its plan sets both en and cut"
        if not cut:
            return f"its plan is a cut, but {fb} is a bench link"
        return target, None
    if not isinstance(en, str) or not en.strip():
        return "its plan names no enable (en) and is not a cut"
    if cut:
        return f'its plan names an enable, but {fb} is a bench cut (plan it as "cut": true)'
    return target, en.strip()


def _planned_bench(fb: str, entry: BenchLink, raw: Any) -> tuple[str, BenchLink] | str:
    """Return the new feedback and bench entry that *raw* plans for *fb*, or why it is wrong."""
    coupling = entry.coupling
    ends = _planned_ends(fb, coupling is None, raw)
    if isinstance(ends, str):
        return ends
    target, en = ends
    if coupling is None or en is None:
        return target, BenchLink(None, enabled=entry.enabled)
    physical = coupling.physical
    # A link made without physical= is named after its feedback, so it keeps that.
    if physical.name == fb:
        physical = replace(physical, name=target)
    moved = Coupling(en, target, physical, coupling.trigger_value)
    return target, BenchLink(moved, enabled=entry.enabled)


def _planned_waiting(name: str, entry: WaitingLink, raw: Any) -> WaitingLink | str:
    """Return the waiting link that *raw* plans for *entry*, or why the plan is wrong.

    The ends are located again when the link settles, so only the typed ends change.
    """
    ends = _planned_ends(name, entry.cut, raw)
    if isinstance(ends, str):
        return ends
    target, en = ends
    enable = entry.enable
    if en is not None and enable is not None:
        prefix, _old, trigger = split_enable(enable)
        enable = f"{prefix}{en}{trigger}"
    return replace(entry, key=target, name=None, address=None, enable=enable)


def _plan_links(
    old_bench: Mapping[str, BenchLink], plan: Mapping[str, Any], waiting: WaitingTable
) -> tuple[list[_Carry], dict[_Carry, tuple[str, Any]]]:
    """Return one entry for each bench change, waiting link and plan item, and the feedback
    each bench change goes to.

    A plan entry can name a waiting link by its feedback's tag, address or key.  The
    waiting link then gets the ends that the plan gives it.  Each waiting link's entry
    holds the link to settle in ``after``.
    """
    carries: list[_Carry] = []
    targets: dict[_Carry, tuple[str, Any]] = {}
    for fb, entry in old_bench.items():
        kind = "cut" if entry.coupling is None else "link"
        carry = _Carry(fb, kind, planned=fb in plan, entry=entry)
        carries.append(carry)
        if fb not in plan:
            targets[carry] = (fb, entry)
            continue
        if plan[fb] is None:
            carry.released = True
            continue
        planned = _planned_bench(fb, entry, plan[fb])
        if isinstance(planned, str):
            carry.drop("bad plan", fb, planned)
        else:
            targets[carry] = planned
    planned_waiting: dict[str, str] = {}
    for fb in plan:
        if fb in old_bench:
            continue
        entry = waiting.find_link(fb)
        if entry is None or entry.key in planned_waiting:
            carry = _Carry(fb, "link", planned=True)
            carry.drop("no bench change", fb, f"{fb} has no bench change")
            carries.append(carry)
        else:
            planned_waiting[entry.key] = fb
    for key, entry in waiting.links.items():
        kind = "cut" if entry.cut else "link"
        name = planned_waiting.get(key)
        carry = _Carry(name or entry.feedback, kind, planned=name is not None, link_before=entry)
        carries.append(carry)
        if name is None:
            carry.link_after = entry
            continue
        if plan[name] is None:
            carry.released = True
            continue
        planned = _planned_waiting(name, entry, plan[name])
        if isinstance(planned, str):
            carry.drop("bad plan", carry.tag, planned)
        else:
            carry.link_after = planned
    return carries, targets


def _plan_declared(
    old_harness: Harness | None,
    old_active: Mapping[str, Coupling | None],
    plan: Mapping[str, Any],
) -> tuple[list[_Carry], dict[_Carry, tuple[str, Any]]]:
    """Return one entry for each item of the plan's ``declared``, and the feedback it goes to.

    Only a declared link that no bench change replaced ran a coil.  So only that link
    has a state to move.
    """
    old_declared = {c.fb_name for c in old_harness.declared()} if old_harness else set()
    carries: list[_Carry] = []
    targets: dict[_Carry, tuple[str, Any]] = {}
    for fb, raw in plan.items():
        carry = _Carry(fb, "declared", planned=True)
        carries.append(carry)
        if not isinstance(raw, str) or not raw.strip():
            carry.drop("bad plan", fb, "its plan is not a tag name")
        elif fb not in old_declared:
            carry.drop("not declared", fb, f"the old program declares no link on {fb}")
        elif fb in old_active:
            carry.drop("not declared", fb, f"a bench change replaced the program's link on {fb}")
        else:
            targets[carry] = (raw.strip(), None)
    return carries, targets


def _taken(carry: _Carry, bench_on: bool) -> str | None:
    """Return the feedback whose program link a kept bench change replaces after the reload.

    Return ``None`` when the change was dropped or released, or when it is disabled or
    bench wiring is off.
    """
    if carry.dropped or carry.to is None or carry.new_entry is None:
        return None
    return carry.to if bench_active(carry.new_entry, bench_on) else None


def _bench_wins(
    bench: list[_Carry], declared_targets: dict[_Carry, tuple[str, Any]], bench_on: bool
) -> dict[_Carry, tuple[str, Any]]:
    """Return the declared entries whose feedback no bench change takes.

    A bench change that the harness runs replaces the program's link on its feedback,
    before the reload and after it.  So a declared entry onto that feedback is dropped,
    and the bench change stays.
    """
    benched = {_taken(carry, bench_on) for carry in bench} - {None}
    kept: dict[_Carry, tuple[str, Any]] = {}
    for carry, (name, new_entry) in declared_targets.items():
        if name in benched:
            carry.drop(
                "not declared", name, f"a bench change replaces the program's link on {name}"
            )
        else:
            kept[carry] = (name, new_entry)
    return kept


def _unknown_end(carry: _Carry, view: ProgramView) -> str | None:
    """Return an end that the plan gives *carry* and that *view*'s program lacks, or None.

    Only an end that the plan changes is checked.  An end that keeps its name follows
    the name, and waits if the program lacks it.
    """
    if not carry.planned:
        return None
    if carry.link_before is not None:
        before, after = carry.link_before, carry.link_after
        if after is None:
            return None
        ends = [(before.key, after.key)]
        if before.enable is not None and after.enable is not None:
            ends.append((split_enable(before.enable)[1], split_enable(after.enable)[1]))
    else:
        entry, moved = carry.entry, carry.new_entry
        if entry is None or moved is None or carry.to is None:
            return None
        ends = [(carry.tag, carry.to)]
        if entry.coupling is not None and moved.coupling is not None:
            ends.append((entry.coupling.en_name, moved.coupling.en_name))
    for old, new in ends:
        if new != old and not knows(view, new):
            return new
    return None


def _take_link_fates(
    staged: StagedHarness, placed: Mapping[str, _Carry], waited: list[_Carry]
) -> dict[str, _Carry]:
    """Record on each bench change what the settle did with it.

    Return the bench changes that run after the settle, by feedback, so the harness
    fit's drops can find theirs.
    """
    settled = staged.settled
    running: dict[str, _Carry] = {}
    fates = [(carry, settled.bench_fates[fb]) for fb, carry in placed.items()]
    fates += [(carry, settled.waiting_fates[carry]) for carry in waited]
    for carry, fate in fates:
        carry.link_after = fate.waits
        if fate.runs_on is not None:
            carry.to = fate.runs_on
            carry.new_entry = settled.bench[fate.runs_on]
            running[fate.runs_on] = carry
        elif fate.reason is not None:
            carry.drop(fate.reason, carry.tag, fate.detail)
    return running


def _declared_couplings(runner: PLC) -> dict[str, Coupling]:
    """Return the links that *runner*'s program declares, by feedback.

    A reload needs them before it builds the new runner, because a moved coil's
    state goes into the state that runner starts from.  Finding them registers the
    linked tags on *runner*.  That does no harm, because the reload builds its own
    runner from *runner*'s program.
    """
    scratch = Harness(runner)
    scratch._discover_couplings()
    return {c.fb_name: c for c in scratch.declared()}


def _coil_moves(
    *,
    bench: list[_Carry],
    declared: list[_Carry],
    old_harness: Harness | None,
    old_active: Mapping[str, Coupling | None],
    bench_on: bool,
    new_runner: PLC,
    new_known: Mapping[str, Any],
) -> dict[str, Coupling]:
    """Return the coupling that each moved coil runs as in the new program, by old feedback.

    A planned bench link that the old harness ran and the new program accepts runs
    the same coil under its new names.  The coil keeps its memory and its count.
    The coil of a declared link does the same when the plan moves it to a link that
    the new program declares with the same kind and trigger.  A coil never moves onto
    a feedback whose own coil stays there, because that coil's state would be lost.
    Such an entry is dropped as ``in use``.
    """
    moves: dict[str, tuple[_Carry, Coupling]] = {}
    for carry in bench:
        coupling = carry.new_entry.coupling if carry.new_entry is not None else None
        if not carry.planned or carry.dropped or coupling is None:
            continue
        if old_active.get(carry.tag) is not None and link_problem(new_runner, coupling) is None:
            moves[carry.tag] = (carry, coupling)
    old_declared = {c.fb_name: c for c in old_harness.declared()} if old_harness else {}
    # The new program also decides whether a bench link may move onto a declared feedback.
    onto_declared = any(c.fb_name in old_declared for _carry, c in moves.values())
    new_declared: dict[str, Coupling] = {}
    if onto_declared or any(carry.to is not None for carry in declared):
        new_declared = _declared_couplings(new_runner)
    for carry in declared:
        target = carry.to
        if target is None:
            continue
        coupling = new_declared.get(target)
        if coupling is None:
            if target in new_known:
                carry.drop("unlinked", target, f"the new program does not link {target}")
            else:
                carry.drop("gone", target, f"{target} is not in the new program")
            continue
        old = old_declared[carry.tag]
        # A different kind of coil keeps different timers, and a different trigger fires
        # on different values.  The old coil's state does not fit, so the new coil settles.
        new_kind, old_kind = coupling.physical.kind, old.physical.kind
        if new_kind != old_kind:
            carry.drop(
                "changed kind",
                target,
                f"{target} is {_article(new_kind)} {new_kind} link in the new program, "
                f"not {_article(old_kind)} {old_kind} link",
            )
        elif old.trigger_value != coupling.trigger_value:
            carry.drop(
                "changed kind", target, f"the new program's link on {target} has another trigger"
            )
        else:
            carry.coupling = coupling
            moves[carry.tag] = (carry, coupling)

    running = {c.fb_name for c in old_harness.couplings()} if old_harness else set()
    by_tag = {carry.tag: carry for carry in bench}

    def stays(fb: str, mover: _Carry, leaving: set[str]) -> bool:
        """Return whether the coil that the old harness ran on *fb* still runs there afterward."""
        if fb not in running or fb in leaving:
            return False
        own = by_tag.get(fb)
        if fb in old_active:
            # The old coil on fb was its bench link.
            return own is not None and _taken(own, bench_on) == fb
        taken = any(carry is not mover and _taken(carry, bench_on) == fb for carry in bench)
        return fb in old_declared and fb in new_declared and not taken

    while True:
        leaving = {fb for fb, (_carry, c) in moves.items() if c.fb_name != fb}
        blocked = [
            fb
            for fb, (carry, c) in moves.items()
            if c.fb_name != fb and stays(c.fb_name, carry, leaving)
        ]
        if not blocked:
            break
        # A dropped move leaves its coil on its own feedback.  A move onto that
        # feedback may now be blocked.
        for fb in blocked:
            carry, coupling = moves.pop(fb)
            target = coupling.fb_name
            carry.drop("in use", target, f"{target} keeps its own link after the reload")
    return {fb: coupling for fb, (_carry, coupling) in moves.items()}


def _article(word: str) -> str:
    return "an" if word[0].upper() in "AEIOU" else "a"


def _type_name(tag: Any) -> str:
    """Return the tag's type with its article, such as ``"an Int"``."""
    name = tag.type.value.capitalize()
    return f"{_article(name)} {name}"


def _why(carry: _Carry) -> str:
    """Return why *carry* was dropped, worded to follow "Dropped the force on A because"."""
    about = carry.about or carry.tag
    if carry.reason in ("gone", "unknown"):
        return f"{about} is not in the new program"
    if carry.reason == "not forceable":
        return f"the new program cannot force {about}"
    if carry.reason == "unlinked":
        return f"the new program does not link {about}"
    if carry.reason == "in program":
        return in_program(about)
    return carry.detail or str(carry.reason)


def _addr(table: dict[str, str] | None, name: str | None) -> str | None:
    return None if table is None or name is None else table.get(name)


def _force_fields(
    carry: _Carry, old_addr: dict[str, str] | None, new_addr: dict[str, str] | None
) -> dict[str, Any]:
    """Return a force's tag and addresses before and after the reload, and whether it waits.

    A waiting force has no tag when no tag names its address.  ``to`` is the tag that a
    force holds after the reload.  For a force that still waits, it is the tag that the
    force's address has, or the address.
    """
    before = carry.before
    if before is not None:
        tag, old = before.name, before.address
    else:
        tag, old = carry.tag, _addr(old_addr, carry.tag)
    after = None if carry.dropped else carry.after
    if carry.dropped or carry.released:
        to, new = None, None
    elif after is not None:
        to, new = after.name or after.key, after.address
    else:
        to = carry.to
        new = _addr(new_addr, to)
    return {
        "tag": tag,
        "old": old,
        "new": new,
        "to": to,
        "waited": before is not None,
        "waiting": after is not None,
    }


def _link_fields(
    carry: _Carry, old_addr: dict[str, str] | None, new_addr: dict[str, str] | None
) -> dict[str, Any]:
    """Return a bench change's feedback addresses before and after the reload, and whether
    it waits.

    ``to`` is the feedback that the change runs on after the reload.  For a change that
    waits, it is the tag that the feedback's address has, or the address.  ``end`` names
    the end that no rung reaches.
    """
    before = carry.link_before
    after = None if carry.dropped else carry.link_after
    old = before.address if before is not None else _addr(old_addr, carry.tag)
    if carry.dropped or carry.released:
        to, new = None, None
    elif after is not None:
        to, new = after.feedback, after.address
    else:
        to = carry.to
        new = _addr(new_addr, to)
    fields: dict[str, Any] = {
        "old": old,
        "new": new,
        "to": to,
        "dropped": carry.dropped,
        "waited": before is not None,
        "waiting": after is not None,
    }
    if after is not None:
        fields["end"] = after.end
    return fields


def _link_entry(carry: _Carry, tag: str, old_addr: dict[str, str] | None) -> dict[str, Any]:
    """Return a plain reload's report entry for a bench change, about *tag*."""
    before = carry.link_before
    entry = carry.entry
    if before is not None and tag == carry.tag:
        old = before.address
    else:
        old = _addr(old_addr, tag)
    return {
        "tag": tag,
        "kind": carry.kind,
        "feedback": carry.tag,
        "old": old,
        "enabled": entry.enabled if entry is not None else before.enabled if before else None,
    }


def _renamed_ends(
    carry: _Carry, old_addr: dict[str, str] | None, new_addr: dict[str, str] | None
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return the report entries and sentences for a bench link whose ends a reload renamed.

    A tag that the new program names at an end's old address takes that end, as it takes
    a force.  The function returns nothing for a bench change that it did not rename.
    """
    entry, moved, to = carry.entry, carry.new_entry, carry.to
    if carry.dropped or entry is None or moved is None or to is None:
        return [], []
    ends = [(carry.tag, to)]
    if entry.coupling is not None and moved.coupling is not None:
        ends.append((entry.coupling.en_name, moved.coupling.en_name))
    what = _WHAT[carry.kind]
    entries: list[dict[str, Any]] = []
    lines: list[str] = []
    for index, (old, new) in enumerate(ends):
        if old == new:
            continue
        address = _addr(new_addr, new)
        entries.append(
            {
                "tag": old,
                "kind": carry.kind,
                "feedback": carry.tag,
                "old": _addr(old_addr, old),
                "new": address,
                "dropped": False,
                "enabled": entry.enabled,
                "to": to,
                "waited": False,
                "waiting": False,
            }
        )
        if index == 0:
            at = f" at {address}" if address else ""
            lines.append(f"Moved the {what} on {old} to {new}{at}.")
        else:
            lines.append(f"The {what} on {to} reads {new} (it read {old}).")
    return entries, lines


def _link_waiting_line(carry: _Carry) -> str | None:
    """Return the plan report's sentence for a bench change that waited or waits.

    Return None for another, or for one that was dropped or removed.
    """
    if carry.dropped or carry.released:
        return None
    what = _WHAT[carry.kind]
    before, after = carry.link_before, carry.link_after
    if before is not None:
        if after is not None:
            return f"The {what} on {after.feedback} still waits for a rung."
        return f"The waiting {what} on {before.feedback} now runs on {carry.to}."
    if after is not None:
        return f"No rung uses an end of the {what} on {carry.tag} now, so it waits."
    return None


def _waiting_line(carry: _Carry, to: str | None) -> str | None:
    """Return the report's sentence for a force that waited or waits, or None for another."""
    before, after = carry.before, None if carry.dropped else carry.after
    if before is not None:
        if carry.dropped:
            return f"Dropped the waiting force on {before.key} because {_why(carry)}."
        if carry.released:
            return f"Released the waiting force on {before.key}."
        if after is not None:
            return f"The force on {before.key} still waits for a rung."
        return f"The waiting force on {before.key} now holds {to}."
    if after is not None:
        return f"No rung uses {carry.tag} now, so its force waits at {after.key}."
    return None


def _carry_report(
    *,
    forces: list[_Carry],
    bench: list[_Carry],
    kept_bench: Mapping[str, BenchLink],
    old_addr: dict[str, str] | None,
    new_addr: dict[str, str] | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """List each force and bench change a plain reload moved to another address or dropped.

    Forces and bench changes follow the tag name.  Return one entry per change
    for clients, and a sentence for each force drop and each move.  The harness
    fit already writes its own note for a bench change that was dropped.
    """
    entries: list[dict[str, Any]] = []
    lines: list[str] = []

    def bench_entry(fb: str, entry: BenchLink, tag: str, **fields: Any) -> dict[str, Any]:
        kind = "cut" if entry.coupling is None else "link"
        return {
            "tag": tag,
            "kind": kind,
            "feedback": fb,
            "old": _addr(old_addr, tag),
            "new": _addr(new_addr, tag),
            "dropped": False,
            "enabled": entry.enabled,
            "to": fb,
            "waited": False,
            "waiting": False,
            **fields,
        }

    for carry in forces:
        fields = _force_fields(carry, old_addr, new_addr)
        tag, old, new, to = fields["tag"], fields["old"], fields["new"], fields["to"]
        waits = fields["waited"] or fields["waiting"]
        if not carry.dropped and not waits and old == new and to == tag:
            continue
        entry: dict[str, Any] = {
            "tag": tag,
            "kind": "force",
            "old": old,
            "new": new,
            "dropped": carry.dropped,
            "value": carry.value,
            "to": to,
            "waited": fields["waited"],
            "waiting": fields["waiting"],
        }
        if carry.dropped:
            entry["reason"] = carry.reason
        line = _waiting_line(carry, to)
        if line is not None:
            lines.append(line)
        elif carry.dropped:
            lines.append(f"Dropped the force on {tag} because {_why(carry)}.")
        elif to != tag:
            lines.append(f"Moved the force on {tag} to {to}" + (f" at {new}." if new else "."))
        elif old is None:
            lines.append(f"The force on {tag} is now at {new}.")
        elif new is None:
            lines.append(f"The force on {tag} moved from {old} to no address.")
        else:
            lines.append(f"The force on {tag} moved from {old} to {new}.")
        entries.append(entry)

    applied: set[str] = set()
    for carry in bench:
        fields = _link_fields(carry, old_addr, new_addr)
        before = carry.link_before
        if before is not None and fields["to"] is not None and not fields["waiting"]:
            # A link that waited and now runs is listed here, not as a move.
            applied.add(fields["to"])
        if carry.dropped and (carry.entry is not None or before is not None):
            # The tag is the one the drop is about, the enable when the enable left.
            tag = carry.about or carry.tag
            entries.append({**fields, **_link_entry(carry, tag, old_addr), "reason": carry.reason})
        elif fields["waited"] or fields["waiting"]:
            entries.append({**fields, **_link_entry(carry, carry.tag, old_addr)})
        else:
            renamed, renamed_lines = _renamed_ends(carry, old_addr, new_addr)
            if renamed:
                applied.add(fields["to"])
                entries.extend(renamed)
                lines.extend(renamed_lines)

    for fb, kept in kept_bench.items():
        if fb in applied:
            continue
        label = "bench cut" if kept.coupling is None else "bench link"
        tags = [fb] if kept.coupling is None else [fb, kept.coupling.en_name]
        for tag in tags:
            item = bench_entry(fb, kept, tag)
            if item["old"] == item["new"]:
                continue
            entries.append(item)
            old, new = item["old"], item["new"]
            if old is None:
                moved = f"is now at {new}"
            elif new is None:
                moved = f"moved from {old} to no address"
            else:
                moved = f"moved from {old} to {new}"
            if tag == fb:
                lines.append(f"The {label} on {fb} {moved}.")
            else:
                lines.append(f"The {label} on {fb} reads {tag}, which {moved}.")
    return entries, lines


_WHAT = {"force": "force", "link": "bench link", "cut": "bench cut", "declared": "declared link"}


def _plan_report(
    *,
    carries: list[_Carry],
    old_addr: dict[str, str] | None,
    new_addr: dict[str, str] | None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """List every force and bench change of a planned reload, and every plan entry.

    Unlike a plain reload's report, this lists an entry that kept its name and
    address too.  So the caller sees each change that its plan left out.
    """
    entries: list[dict[str, Any]] = []
    lines: list[str] = []
    for carry in carries:
        to = None if carry.dropped or carry.released else carry.to
        entry: dict[str, Any] = {
            "tag": carry.tag,
            "kind": carry.kind,
            "to": to,
            "old": _addr(old_addr, carry.tag),
            "new": _addr(new_addr, to),
            "planned": carry.planned,
            "released": carry.released,
            "dropped": carry.dropped,
        }
        what = _WHAT[carry.kind]
        if carry.kind == "force":
            fields = _force_fields(carry, old_addr, new_addr)
            entry.update(fields, value=carry.value)
        elif carry.kind == "declared":
            entry["feedback"] = carry.tag
            entry["enable"] = (
                carry.coupling.en_name if to is not None and carry.coupling is not None else None
            )
        else:
            fields = _link_fields(carry, old_addr, new_addr)
            after = None if carry.dropped else carry.link_after
            kept = carry.new_entry if to is not None and after is None else None
            entry.update(fields, feedback=carry.tag)
            if after is not None and after.enable is not None:
                entry["enable"] = split_enable(after.enable)[1]
            else:
                entry["enable"] = (
                    kept.coupling.en_name
                    if kept is not None and kept.coupling is not None
                    else None
                )
            before = carry.entry or carry.link_before
            entry["enabled"] = before.enabled if before is not None else None
        if carry.dropped:
            entry["reason"] = carry.reason
            entry["detail"] = _why(carry)
        entries.append(entry)

        tag = carry.tag
        if carry.kind == "force":
            line = _waiting_line(carry, entry["to"])
        elif carry.kind == "declared":
            line = None
        else:
            line = _link_waiting_line(carry)
        if line is not None:
            lines.append(line)
        elif carry.reason == "not forced":
            lines.append(f"The plan names a force on {tag}, but {tag} is not forced.")
        elif carry.reason == "no bench change":
            lines.append(f"The plan names a bench change on {tag}, but {tag} has none.")
        elif carry.dropped:
            lines.append(f"Dropped the {what} on {tag} because {_why(carry)}.")
        elif carry.released:
            verb = "Released" if carry.kind == "force" else "Removed"
            lines.append(f"{verb} the {what} on {tag}.")
        elif not carry.planned and to == tag:
            lines.append(f"The {what} on {tag} is not in the plan, so it stays on {tag}.")
        else:
            if to != tag:
                lines.append(f"Moved the {what} on {tag} to {to}.")
            old_link = carry.entry.coupling if carry.entry is not None else None
            new_link = carry.new_entry.coupling if carry.new_entry is not None else None
            if old_link is not None and new_link is not None:
                if old_link.en_name != new_link.en_name:
                    lines.append(
                        f"The bench link on {to} reads {new_link.en_name} "
                        f"(it read {old_link.en_name})."
                    )
    return entries, lines


@dataclass(frozen=True)
class _StagedReload:
    """A reload built on objects the adapter does not hold yet."""

    runner: PLC
    breakpoints: BreakpointManager
    binding: ClickBinding
    harness: StagedHarness
    summary: str
    carried: list[dict[str, Any]]
    waiting: WaitingTable


def _reload_locked(
    adapter: Any, plan: ReloadPlan | None = None
) -> tuple[str, list[tuple[str, dict[str, Any] | None]], list[dict[str, Any]]]:
    """Re-execute the program file and swap the runner, preserving state.

    Must be called with ``adapter._state_lock`` held.  Returns
    ``(summary_text, events, carried)``.  The caller wraps the first two in a
    ``ConsoleResult`` or emits them via ``_enqueue_internal_event``, and
    ``carried`` lists the forces and bench changes that moved or were dropped.
    With a *plan*, ``carried`` lists every force and bench change and every plan
    entry.

    The reload is built first.  The adapter then takes it in one step that cannot
    fail.  A reload that fails leaves the program, mode, forces, waiting patches,
    harness, bench links, tag map and breakpoints as they were.
    """
    if adapter._thread_running_locked():
        raise adapter.DAPAdapterError(
            "Cannot reload while the debugger is running scans. Pause first."
        )
    if adapter._capture.recording:
        raise adapter.DAPAdapterError("Cannot reload while recording. Run 'record stop' first.")
    try:
        staged = _stage_reload(adapter, plan if plan is not None else ReloadPlan(), plan is None)
    except adapter.DAPAdapterError:
        raise
    except Exception as exc:
        # The new program is wrong (a bad link= trigger, say), so the old one stays.
        raise adapter.DAPAdapterError(f"Reload failed: {exc}") from exc
    _commit_reload(adapter, staged)
    events: list[tuple[str, dict[str, Any] | None]] = [("stopped", adapter._stopped_body("entry"))]
    return staged.summary, events, staged.carried


def _stage_reload(adapter: Any, plan: ReloadPlan, plain: bool) -> _StagedReload:
    """Build the new runner, harness, bench links, forces, tag map and report.

    Reads the adapter and changes nothing on it.  A *plain* reload reports only
    what moved address or was dropped.
    """
    old_runner: PLC = adapter._require_runner_locked()
    old_state: SystemState = old_runner.current_state
    old_forces = dict(old_runner.forces)
    old_time_mode = old_runner._time_mode
    old_dt = old_runner._dt
    old_known_tags = dict(old_runner._known_tags_by_name)
    old_rtc = old_runner._system_runtime._rtc_now(old_state)
    old_addr = _addresses(adapter._tag_map)
    old_view = ProgramView(
        old_runner, adapter._click_provider, adapter._has_tag_map, adapter._tag_map
    )
    old_harness: Harness | None = adapter._harness
    old_active = active_overrides(adapter)
    force_carries, planned_waiting = _plan_forces(old_forces, plan.forces, adapter._waiting)
    bench_carries, bench_targets = _plan_links(adapter._bench_links, plan.links, adapter._waiting)
    declared_carries, declared_targets = _plan_declared(old_harness, old_active, plan.declared)
    _place(bench_targets)
    _place(_bench_wins(bench_carries, declared_targets, adapter._bench_links_on))

    program_path = adapter._program_path
    if not program_path:
        raise adapter.DAPAdapterError("No program loaded; cannot reload")
    path = Path(program_path)
    if not path.is_file():
        raise adapter.DAPAdapterError(f"Program file not found: {path}")

    in_program_dir = module_in_folder(path.parent)
    stale = [name for name, mod in list(sys.modules.items()) if in_program_dir(mod)]
    for name in stale:
        del sys.modules[name]
    importlib.invalidate_caches()
    clear_source_index()

    previous_dap_flag = os.environ.get("PYRUNG_DAP_ACTIVE")
    os.environ["PYRUNG_DAP_ACTIVE"] = "1"
    try:
        namespace = runpy.run_path(str(path), run_name="__main__")
    except Exception as exc:
        raise adapter.DAPAdapterError(f"Reload failed: {exc}") from exc
    finally:
        if previous_dap_flag is None:
            os.environ.pop("PYRUNG_DAP_ACTIVE", None)
        else:
            os.environ["PYRUNG_DAP_ACTIVE"] = previous_dap_flag

    try:
        new_runner = adapter._discover_runner(namespace)
    except adapter.DAPAdapterError as exc:
        raise adapter.DAPAdapterError(
            f"Reload failed. The old program stays loaded. {exc}"
        ) from exc

    new_known_tags = dict(new_runner._known_tags_by_name)
    warnings: list[str] = []
    tags_to_drop: set[str] = set()
    for name, old_tag in old_known_tags.items():
        new_tag = new_known_tags.get(name)
        if new_tag is None:
            continue
        if old_tag.type != new_tag.type:
            warnings.append(
                f"  {name} changed type from {old_tag.type.name} to {new_tag.type.name}. "
                "It starts at its default value."
            )
            tags_to_drop.add(name)

    moved_coils = _coil_moves(
        bench=bench_carries,
        declared=declared_carries,
        old_harness=old_harness,
        old_active=old_active,
        bench_on=adapter._bench_links_on,
        new_runner=new_runner,
        new_known=new_known_tags,
    )
    renames = {fb: c.fb_name for fb, c in moved_coils.items() if c.fb_name != fb}
    # A feedback value moves only into a tag of the same type.  A plain reload drops a
    # value whose tag changed type, too.
    retyped = {
        fb
        for fb, new_fb in renames.items()
        if (old := old_known_tags.get(fb)) is None
        or (new := new_known_tags.get(new_fb)) is None
        or old.type != new.type
    }

    # Forces and waiting patches move separately.
    # committed state: the new program starts from the committed tags.
    patched_tags = {k: v for k, v in old_state.tags.items() if k not in tags_to_drop}
    # Site memory (one-shots, drum and shift edges, edge contacts) is keyed by
    # site, and site keys are ordinal.  Carry each site's memory to the site of
    # the new program with the same fingerprint, and drop what no longer matches.
    remap = remap_site_memory_report(
        old_state.memory, old_runner._site_table, new_runner._site_table
    )
    patched_memory = remap.memory
    if remap.dropped:
        warnings.append(
            f"  Reset {len(remap.dropped)} instruction memory value(s), because their "
            "instruction changed or is gone in the new program: " + ", ".join(sorted(remap.dropped))
        )
    if renames:
        patched_tags, patched_memory = rename_coil_state(
            patched_tags, patched_memory, renames, retyped
        )
    # An edge contact with no match in the old program (new, or edited) starts
    # from its tag's current value, so a held bit does not rise on the first
    # scan after reload.  A matched contact keeps its memory, written or not.
    patched_memory, seeded_edges = seed_new_edge_memory(
        patched_memory, old_runner._site_table, new_runner._site_table, patched_tags
    )
    if seeded_edges:
        warnings.append(
            f"  {len(seeded_edges)} new or edited edge contact(s) start from "
            "their tag's current value: "
            + ", ".join(
                f"{site.kind}({site.tag})"
                + (f" line {site.source_line}" if site.source_line is not None else "")
                + f" = {'on' if patched_memory[site.memory[0][0]] else 'off'}"
                for site in seeded_edges
            )
        )
    patched_state = SystemState(
        scan_id=old_state.scan_id,
        timestamp=old_state.timestamp,
        tags=pmap(patched_tags),
        memory=pmap(patched_memory),
    )

    new_logic = new_runner._program if new_runner._program is not None else list(new_runner._logic)
    reloaded = PLC(
        logic=new_logic,
        initial_state=patched_state,
        history=new_runner._history_retention_scans,
        cache=new_runner._cache_retention_scans,
        history_budget=new_runner._recent_state_cache_budget,
        checkpoint_interval=new_runner._checkpoint_interval,
        record_all_tags=new_runner._record_all_tags,
        keep_forces_on_run=(
            new_runner.keep_forces_on_run
            if adapter._keep_forces_on_run is None
            else adapter._keep_forces_on_run
        ),
    )
    if old_runner.mode == "stop":
        reloaded.stop()
    reloaded._set_time_mode(old_time_mode, dt=old_dt)
    reloaded._set_rtc_internal(old_rtc, reloaded.current_state.timestamp)

    binding = stage_click_project(adapter, namespace, path.parent)
    new_view = ProgramView(
        reloaded, binding.click_provider, binding.tag_map is not None, binding.tag_map
    )

    # A force goes to the tag its plan names, or follows its tag name.  A force whose tag
    # no rung of the new program uses waits at the tag's address.
    for carry in force_carries:
        target = carry.to
        if target is None:
            continue
        old_tag, new_tag = old_known_tags.get(carry.tag), new_known_tags.get(target)
        if old_tag is not None and new_tag is not None and old_tag.type != new_tag.type:
            carry.drop(
                "type changed", target, f"{target} is {_type_name(new_tag)} in the new program"
            )
        elif reloaded._system_runtime.is_system_point(target):
            carry.drop("not forceable", target)
        elif target != carry.tag and not knows(new_view, target):
            # A plan that names a tag the new program lacks is refused, as a typo is.
            carry.drop("unknown", target)
        elif waits(reloaded, target):
            old_address = (
                carry.before.address if carry.before is not None else old_view.address_of(carry.tag)
            )
            address = new_view.address_of(target) or old_address
            name = target if address is None else new_view.name_at(address)
            carry.after = WaitingForce(address or target, name, address, carry.value)
        else:
            try:
                reloaded.force(target, carry.value)
            except Exception:
                carry.drop("not forceable", target)
    waited = [
        _Carry(
            entry.name or entry.key,
            "force",
            planned=False,
            value=entry.value,
            before=entry,
            after=_wait_again(entry, new_view),
        )
        for entry in adapter._waiting.forces.values()
        if entry.key not in planned_waiting
    ]
    waiting = _settle(reloaded, [*force_carries, *waited])
    breakpoints = BreakpointManager()
    breakpoints.rebuild_index(reloaded)

    # Each coil the old harness ran carries on from the memory the reload kept.  A coil
    # new to the program, or one of a harness removed before the reload, settles.  A
    # coil the plan moved carries on under its new feedback and enable only, so a coil
    # the new program runs on the old feedback settles.
    carry_coils: set[CoilWiring] = set()
    for wiring in old_harness._coil_wiring() if old_harness is not None else ():
        moved = moved_coils.get(coil_feedback(wiring))
        if moved is None:
            carry_coils.add(wiring)
        else:
            carry_coils.add(rename_coil_wiring(wiring, moved.fb_name, moved.en_name))
    for carry in bench_carries:
        # A plan that names a tag the new program lacks is refused, as a typo is.
        missing = None if carry.dropped else _unknown_end(carry, new_view)
        if missing is not None:
            carry.drop("unknown", missing)
    placed = {
        carry.to: carry
        for carry in bench_carries
        if carry.to is not None and carry.new_entry is not None and not carry.dropped
    }
    waited_links = [
        (carry, carry.link_after)
        for carry in bench_carries
        if carry.link_before is not None and carry.link_after is not None and not carry.dropped
    ]
    bench_drops: list[BenchDrop] = []
    staged = stage_harness(
        adapter,
        new_view,
        {fb: carry.new_entry for fb, carry in placed.items() if carry.new_entry is not None},
        carry_coils,
        bench_drops,
        waiting=waited_links,
        old_view=old_view,
    )
    running = _take_link_fates(staged, placed, [carry for carry, _entry in waited_links])
    for fb, entry, reason, tag in bench_drops:
        problem = link_problem(reloaded, entry.coupling) if entry.coupling is not None else None
        running[fb].drop(reason, tag, problem)
    stale = _drop_coil_memory_no_coupling_owns(reloaded)
    if stale:
        warnings.append(
            f"  Reset {len(stale)} harness memory value(s), because no link in the new program "
            "uses them: " + ", ".join(stale)
        )

    # The harness settles its coils on the committed values.  So the patches come after it,
    # and the first scan applies them.
    patch_lines = _carry_patches(old_view, new_view)

    # The report reads only what was staged, so it describes exactly what _commit_reload
    # gives the adapter.
    new_addr = _addresses(binding.tag_map)
    if plain:
        carried, carry_lines = _carry_report(
            forces=[*force_carries, *waited],
            bench=bench_carries,
            kept_bench=staged.bench_links,
            old_addr=old_addr,
            new_addr=new_addr,
        )
    else:
        carried, carry_lines = _plan_report(
            carries=[*force_carries, *waited, *bench_carries, *declared_carries],
            old_addr=old_addr,
            new_addr=new_addr,
        )
    warnings.extend(f"  {line}" for line in [*carry_lines, *patch_lines])

    scan_id = reloaded.current_state.scan_id
    n_tags = len(reloaded._known_tags_by_name)
    parts = [f"Reloaded at scan {scan_id} ({n_tags} tag(s))"]
    if warnings:
        parts.append("Warnings:")
        parts.extend(warnings)
    undecoded = undecoded_text(reloaded)
    if undecoded:
        parts.append(undecoded)
    if staged.banner:
        parts.append(staged.banner)

    summary = "\n".join(parts)
    return _StagedReload(reloaded, breakpoints, binding, staged, summary, carried, waiting)


def _commit_reload(adapter: Any, staged: _StagedReload) -> None:
    """Give the adapter a staged reload.  Nothing here raises, so it takes all of it."""
    adapter._clear_debug_registrations_locked()
    adapter._runner = staged.runner
    adapter._waiting = staged.waiting
    adapter._scan_gen = None
    adapter._current_scan_id = None
    adapter._current_step = None
    adapter._current_rung_index = None
    adapter._current_rung = None
    adapter._current_ctx = None
    adapter._breakpoints = staged.breakpoints
    adapter._pending_predicate_pause = False
    adapter._pending_stop = None
    commit_click_project(adapter, staged.binding)
    adapter._bounds_accumulator.clear()
    commit_harness(adapter, staged.harness)


def _drop_coil_memory_no_coupling_owns(runner: PLC) -> list[str]:
    """Drop each harness coil memory that no coil of the new harness keeps.

    A reload keeps a coil's memory for the coil of the same kind on the same
    feedback.  If the feedback was renamed or the kind changed, the memory would wait
    in the state.  A later reload back to it would then read a stale value and skip
    the settle at install.
    """
    owned: set[str] = set()
    synthesis = runner._synthesis
    for rung in synthesis.plant if synthesis is not None else ():
        for instr in rung._instructions:
            key = instr._state_key
            if key is not None and key.startswith(PLANT_FEEDBACK_SITE):
                owned.update(f"{prefix}:{key}" for prefix, _default in instruction_memory(instr))
    stale = sorted(
        name
        for name in runner.current_state.memory
        if f":{PLANT_FEEDBACK_SITE}" in name and name not in owned
    )
    if stale:
        runner._edit_tip_tags({}, drop_memory=stale)
    return stale


_PLAN_KEYS = ("forces", "links", "declared")

_RELOAD_USAGE = 'Usage: reload [{"forces": {...}, "links": {...}, "declared": {...}}]'


def _plan_table(adapter: Any, raw: Any, field: str) -> dict[str, Any]:
    """Return the plan's *field*, keyed by tag name.  A bad entry is reported, not refused."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise adapter.DAPAdapterError(f"{field} must be an object")
    for key in raw:
        if not isinstance(key, str) or not key.strip():
            raise adapter.DAPAdapterError(f"{field} keys must be tag names")
    return {key.strip(): value for key, value in raw.items()}


def reload_plan(adapter: Any, raw: Mapping[str, Any]) -> ReloadPlan:
    """Return the plan in *raw*, the JSON argument of a ``reload`` line.

    The errors name each field as ``reload.forces``, ``reload.links`` or
    ``reload.declared``.
    """
    tables = {key: _plan_table(adapter, raw.get(key), f"reload.{key}") for key in _PLAN_KEYS}
    return ReloadPlan(**tables)


def parse_reload_line(adapter: Any, expression: str) -> ReloadPlan | None:
    """Return the plan of a ``reload`` line, or None for ``reload`` alone.

    The check needs no lock, so the console runs it before it pauses a running worker.
    """
    parts = expression.strip().split(None, 1)
    if len(parts) == 1:
        return None
    raw = json_argument(adapter, parts[1], _PLAN_KEYS, _RELOAD_USAGE)
    return reload_plan(adapter, raw)


@register("reload", usage="reload [<json>]", group="execution")
def _cmd_reload(adapter: Any, expression: str) -> ConsoleResult:
    plan = parse_reload_line(adapter, expression)
    summary, events, carried = _reload_locked(adapter, plan)
    return ConsoleResult(summary, events=events, body={"carried": carried})


def _collect_py_mtimes(directory: Path) -> dict[str, float]:
    mtimes: dict[str, float] = {}
    for root, _dirs, files in os.walk(directory):
        for f in files:
            if f.endswith(".py"):
                full = os.path.join(root, f)
                try:
                    mtimes[full] = os.stat(full).st_mtime
                except OSError:
                    pass
    return mtimes


def _autoreload_loop(adapter: Any, program_dir: Path, stop_event: threading.Event) -> None:
    last_mtimes = _collect_py_mtimes(program_dir)
    while not stop_event.wait(timeout=1.0):
        current_mtimes = _collect_py_mtimes(program_dir)
        if current_mtimes == last_mtimes:
            continue
        stop_event.wait(timeout=0.3)
        current_mtimes = _collect_py_mtimes(program_dir)
        last_mtimes = current_mtimes

        with adapter._state_lock:
            if adapter._thread_running_locked():
                adapter._enqueue_internal_event(
                    "output",
                    {
                        "category": "console",
                        "output": (
                            "[autoreload] Did not reload, because the debugger is running "
                            "scans. Pause, then run reload.\n"
                        ),
                    },
                )
                continue
            try:
                summary, events, carried = _reload_locked(adapter)
            except Exception as exc:
                adapter._enqueue_internal_event(
                    "output",
                    {
                        "category": "console",
                        "output": f"[autoreload] Reload failed: {exc}\n",
                    },
                )
                continue

        adapter._enqueue_internal_event(
            "output",
            {
                "category": "console",
                "output": f"[autoreload] {summary}\n",
                "data": {"carried": carried},
            },
        )
        for event_name, event_body in events:
            adapter._enqueue_internal_event(event_name, event_body)
        adapter._request_state_frame({"origin": "autoreload", "command": "reload"})


def start_autoreload(adapter: Any) -> str | None:
    if getattr(adapter, "_autoreload_thread", None) is not None:
        return None
    program_path = adapter._program_path
    if not program_path:
        return None

    program_dir = Path(program_path).parent
    stop_event = threading.Event()
    thread = threading.Thread(
        target=_autoreload_loop,
        args=(adapter, program_dir, stop_event),
        daemon=True,
        name="pyrung-dap-autoreload",
    )
    adapter._autoreload_stop_event = stop_event
    adapter._autoreload_thread = thread
    thread.start()
    return f"Auto-reload enabled for {program_dir.name}/"


def stop_autoreload(adapter: Any) -> None:
    stop_event: threading.Event | None = getattr(adapter, "_autoreload_stop_event", None)
    thread: threading.Thread | None = getattr(adapter, "_autoreload_thread", None)
    if thread is None or stop_event is None:
        return
    stop_event.set()
    thread.join(timeout=2.0)
    adapter._autoreload_thread = None
    adapter._autoreload_stop_event = None


@register("autoreload", usage="autoreload [off]", group="execution")
def _cmd_autoreload(adapter: Any, expression: str) -> ConsoleResult:
    parts = expression.split()
    switch = parts[1].lower() if len(parts) >= 2 else "on"
    refuse_words(adapter, "autoreload", parts[2 if switch in ("on", "off") else 1 :])
    if switch == "off":
        stop_autoreload(adapter)
        return ConsoleResult("Auto-reload disabled")
    msg = start_autoreload(adapter)
    if msg is None:
        return ConsoleResult("Already auto-reloading")
    return ConsoleResult(msg)
