"""Bench links: session feedback wiring layered over the program's declared links.

A program declares feedback with ``physical=`` + ``link=``; the harness runs
those couplings.  Bench links change that wiring for this debug session only,
without editing the program: add a link, replace a declared one, or cut it to
simulate a failed sensor.  The adapter owns the overlay, so every client (VS
Code, ``pyrung live``, ClickNick) sees and edits the same wiring, and it
survives ``reload``.

Each entry is keyed by feedback tag and holds a ``Coupling`` to run, or
``None`` to cut the declared link.  Entries can be disabled one at a time, and
``links bench off`` sets every entry aside without forgetting it.

A link or cut with an end that no rung reaches waits in the session's
:class:`~pyrung.dap.waiting.WaitingTable` instead.  Each launch and reload
settles the waiting links against its program in :func:`settle_links`.

Console verbs: ``link``, ``unlink``, ``restore``, ``links``.
"""

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from pyrung.core.harness import (
    NC_TRIGGER,
    Coupling,
    _parse_link_spec,
    _resolve_trigger_value,
    feedback_problem,
    format_link_spec,
    link_problem,
)
from pyrung.core.physical import PHYSICAL_KEYS, Physical, parse_duration
from pyrung.core.tag import TagType
from pyrung.dap import execution_flow
from pyrung.dap.console import (
    ConsoleResult,
    name_words,
    quote_name,
    quoted_name,
    register,
    unquote_name,
)
from pyrung.dap.errors import DAPAdapterError
from pyrung.dap.grammar import Slot
from pyrung.dap.waiting import (
    Located,
    ProgramView,
    WaitingLink,
    display_address,
    is_reached,
    locate,
    split_enable,
    unreached_end,
    view_locked,
)

#: Keys a link takes after its two tags, as in a Click nickname comment.
LINK_KEYS = (*PHYSICAL_KEYS, "physical", "system")


@dataclass(frozen=True)
class BenchLink:
    """One bench change on a feedback tag: a coupling to run, or ``None`` to cut."""

    coupling: Coupling | None
    enabled: bool = True


BenchDrop = tuple[str, BenchLink, str, str]
"""The feedback, entry, reason and tag of a bench change dropped at a harness install.

The reason is "unlinked" (a cut whose feedback the program does not link), "in program"
or "invalid".  The tag is the feedback.
"""


# ---------------------------------------------------------------------------
# Building and describing links
# ---------------------------------------------------------------------------


class LinkRefused(DAPAdapterError):
    """Raised when a link cannot run.

    The code is ``read only`` for a read-only feedback, ``bad value`` for a trigger that
    the enable cannot hold, and ``invalid`` for anything else.
    """

    def __init__(
        self, problem: str, typed: str, label: str | None = None, *, code: str = "invalid"
    ) -> None:
        message = problem if label is None else f"cannot link {label}: {problem}"
        super().__init__(message, code=code, targets=[typed])
        #: Why the link cannot run, without the feedback's name in front.
        self.problem = problem


def _feedback_refused(fb_tag: Any, problem: str, typed: str, label: str) -> LinkRefused:
    """Return the refusal of a link whose feedback *fb_tag* has *problem*."""
    code = "read only" if fb_tag is not None and fb_tag.readonly else "invalid"
    return LinkRefused(problem, typed, label, code=code)


def _physical(label: str, keys: Mapping[str, str | bool]) -> Physical:
    """Return the response that *keys* describe.  The physical name defaults to *label*."""
    name = keys.get("physical")
    system = keys.get("system")
    return Physical.from_text(
        name if isinstance(name, str) and name else label,
        {key: value for key, value in keys.items() if key in PHYSICAL_KEYS},
        system=system if isinstance(system, str) else None,
    )


def _link_value(target: str, trigger_raw: str | None) -> str:
    """Return the ``link=`` value that reads *target* with the trigger as typed."""
    if trigger_raw is None:
        return target
    if trigger_raw == "~":
        return f"~{target}"
    return f"{target}:{trigger_raw}"


def _locate_stored(view: ProgramView, typed: str) -> Located:
    """Return where *typed*, an end that a link stored, lands in the program.

    A name that the program does not have is not a typo here.  The link was accepted
    in another program, so the end just waits.
    """
    try:
        return locate(view, typed)
    except DAPAdapterError as exc:
        if exc.code != "unknown":
            raise
    address = display_address(typed)
    return Located(typed, address or typed, None if address else typed, address, False)


def build_link(
    view: ProgramView,
    feedback: str,
    enable: str,
    keys: Mapping[str, str | bool],
    *,
    enabled: bool = True,
    stored: bool = False,
) -> Coupling | WaitingLink:
    """Resolve and check one link: *enable* (``Tag``, ``Tag:trigger`` or ``~Tag``) drives
    *feedback*.

    Return the coupling when a rung reaches both ends.  Otherwise return the link as it
    waits.  Both ends may be tag names or CLICK addresses.  *keys* are ``LINK_KEYS``
    values as written in a comment (``on_delay="2s"``), with a bare flag such as
    ``toggle`` given as ``True``.  The physical name defaults to the feedback's own
    name.  A name that is neither a tag nor an address is refused with the code
    ``unknown``, unless the link is *stored* from another program.  A link that cannot
    run raises :class:`LinkRefused`.
    """
    unknown = sorted(set(keys) - set(LINK_KEYS))
    if unknown:
        raise LinkRefused(
            f"unknown link key(s): {', '.join(unknown)} (use {', '.join(LINK_KEYS)})", feedback
        )
    where = _locate_stored if stored else locate
    fb = where(view, feedback)
    label = fb.name or fb.key
    try:
        en_text, trigger_raw = _parse_link_spec(enable)
    except ValueError as exc:
        raise LinkRefused(str(exc), feedback, label) from exc
    en = where(view, en_text)
    runner = view.runner
    try:
        physical = _physical(label, keys)
    except ValueError as exc:
        raise LinkRefused(str(exc), feedback, label) from exc
    trigger = None
    # A tag that no rung uses yet is checked too, so a link that could never run is
    # refused at once and does not wait.
    en_tag = view.tag_named(en.name)
    if trigger_raw and en_tag is not None:
        try:
            trigger = _resolve_trigger_value(trigger_raw, en_tag)
        except ValueError as exc:
            raise LinkRefused(str(exc), feedback, label, code="bad value") from exc
    end = unreached_end(fb, en)
    if end is not None:
        fb_tag = view.tag_named(fb.name)
        if fb_tag is None and fb.reached and fb.name is not None:
            # A system point is reached but has no tag, so it can never be a feedback.
            raise LinkRefused(f"unknown tag: {fb.name}", feedback, label)
        if fb_tag is not None:
            problem = feedback_problem(runner, fb_tag, physical)
            if problem is not None:
                raise _feedback_refused(fb_tag, problem, feedback, label)
        if en.reached and isinstance(trigger, int) and trigger_raw != NC_TRIGGER:
            # A choice label is stored as its value while a rung uses the enable.
            trigger_raw = str(trigger)
        value = _link_value(en.key, trigger_raw)
        return WaitingLink(fb.key, fb.name, fb.address, value, tuple(keys.items()), end, enabled)
    fb_name, en_name = fb.name, en.name
    assert fb_name is not None and en_name is not None
    coupling = Coupling(en_name, fb_name, physical, trigger)
    problem = link_problem(runner, coupling)
    if problem is not None:
        raise _feedback_refused(view.tag_named(fb_name), problem, feedback, fb_name)
    return coupling


def build_cut(view: ProgramView, feedback: str, *, enabled: bool = True) -> str | WaitingLink:
    """Return the tag that a cut on *feedback* cuts, or the cut as it waits.

    The feedback is a stored end, so a name that the program does not have waits.
    """
    fb = _locate_stored(view, feedback)
    if fb.reached and fb.name is not None:
        return fb.name
    return WaitingLink(fb.key, fb.name, fb.address, None, (), "feedback", enabled)


def _stored_keys(coupling: Coupling) -> tuple[tuple[str, str | bool], ...]:
    """Return the ``key=value`` words of *coupling* as :class:`WaitingLink` keeps them."""
    physical = coupling.physical
    keys: dict[str, str | bool] = dict(physical.comment_text())
    if physical.name != coupling.fb_name:
        keys["physical"] = physical.name
    if physical.system is not None:
        keys["system"] = physical.system
    return tuple(keys.items())


def same_wiring(a: Coupling, b: Coupling) -> bool:
    """Return True when two couplings drive the same feedback the same way.

    The names of the physical device do not count.
    """
    pa, pb = a.physical, b.physical
    return (
        a.en_name == b.en_name
        and a.fb_name == b.fb_name
        and a.trigger_value == b.trigger_value
        and _response(pa) == _response(pb)
    )


def _response(physical: Physical) -> tuple[Any, ...]:
    """Return the kind and its values, with each time in ms.

    So ``1s`` matches ``1000ms``.  A missing time becomes 0, so it matches a time of 0.
    """
    values: list[Any] = [physical.kind]
    for key in physical.kind_spec.keys:
        value = getattr(physical, key.name)
        if key.value_type == "duration":
            value = parse_duration(value) if value is not None else 0
        values.append(value)
    return tuple(values)


def _is_bit(adapter: Any, tag_name: str) -> bool:
    tag = adapter._require_runner_locked()._tag_known_or_reached(tag_name)
    return tag is not None and tag.type == TagType.BOOL


def enable_text(adapter: Any, coupling: Coupling) -> str:
    """Return the enable as a ``link=`` value: ``Tag``, ``Tag:trigger`` or ``~Tag``."""
    return format_link_spec(
        coupling.en_name, coupling.trigger_value, bit=_is_bit(adapter, coupling.en_name)
    )


def physical_tokens(coupling: Coupling) -> list[str]:
    """Return the ``LINK_KEYS`` tokens that describe *coupling*'s response."""
    physical = coupling.physical
    tokens = physical.tokens()
    if physical.name != coupling.fb_name:
        tokens.append(f"physical={physical.name}")
    if physical.system is not None:
        tokens.append(f"system={physical.system}")
    return tokens


def link_command(adapter: Any, coupling: Coupling) -> str:
    """Return the console command that creates *coupling* as a bench link."""
    enable = format_link_spec(
        quote_name(coupling.en_name),
        coupling.trigger_value,
        bit=_is_bit(adapter, coupling.en_name),
    )
    return " ".join(["link", quote_name(coupling.fb_name), enable, *physical_tokens(coupling)])


# ---------------------------------------------------------------------------
# Overlay state
# ---------------------------------------------------------------------------


def active_overrides(adapter: Any) -> dict[str, Coupling | None]:
    """Return the bench entries the harness should run now."""
    return _active(adapter._bench_links, adapter._bench_links_on)


def bench_active(entry: BenchLink, bench_on: bool) -> bool:
    """Return whether the harness runs *entry*.

    A disabled entry is set aside, and so is every entry while bench wiring is off.
    """
    return bench_on and entry.enabled


def _active(bench_links: Mapping[str, BenchLink], bench_on: bool) -> dict[str, Coupling | None]:
    return {
        fb: entry.coupling for fb, entry in bench_links.items() if bench_active(entry, bench_on)
    }


def _declared(adapter: Any) -> dict[str, Coupling]:
    harness = adapter._harness
    if harness is None:
        return {}
    return {c.fb_name: c for c in harness.declared()}


def links_changed(adapter: Any) -> None:
    """Tell clients the wiring changed, and restart a scan stepped part way."""
    adapter._links_revision += 1
    execution_flow.invalidate_mid_scan(adapter)


def sync_harness_locked(adapter: Any) -> None:
    """Run the declared links plus the active bench links, installing the harness if needed."""
    overrides = active_overrides(adapter)
    harness = adapter._harness
    if harness is None and any(c is not None for c in overrides.values()):
        from pyrung.dap.harness_console import install_harness

        harness = install_harness(adapter)
        harness.set_overrides(overrides)
        # The program's own couplings settle as at any install.  A link the user adds
        # with `link` takes effect as it is, so no bench link settles here.
        harness._settle(skip=overrides)
    elif harness is not None:
        harness.set_overrides(overrides)
    links_changed(adapter)


def fit_bench_links(
    runner: Any,
    harness: Any,
    bench_links: Mapping[str, BenchLink],
    bench_on: bool,
    drops: list[BenchDrop] | None = None,
) -> tuple[dict[str, BenchLink], list[str]]:
    """Fit *bench_links* to a harness freshly installed on *runner* (launch, reload, replay).

    A rung of *runner*'s program reaches every end of *bench_links*
    (:func:`settle_links` makes sure of it).  The function drops three kinds of bench
    link.  One is a link that the program now declares the same way, because it reached
    the project.  Another is a cut on a feedback that the program does not link.  The
    last is a link that does not fit the program, such as one whose feedback is now an
    ``Int``.  It returns the bench links kept and a note per dropped entry.  It also
    appends each drop to *drops* (see :data:`BenchDrop`).
    The adapter is not touched, so a reload can stage the fit and still back out.
    """
    declared = {c.fb_name: c for c in harness.declared()}
    notes: list[str] = []
    kept: dict[str, BenchLink] = {}
    dropped = drops if drops is not None else []
    for fb, entry in bench_links.items():
        coupling = entry.coupling
        if coupling is None:
            if fb in declared:
                kept[fb] = entry
            else:
                notes.append(f"Dropped the bench cut on {fb}: the program does not link it.")
                dropped.append((fb, entry, "unlinked", fb))
            continue
        project = declared.get(fb)
        if project is not None and same_wiring(coupling, project):
            notes.append(f"Dropped the bench link on {fb}: {in_program(fb)}.")
            dropped.append((fb, entry, "in program", fb))
            continue
        problem = link_problem(runner, coupling)
        if problem is not None:
            notes.append(f"Dropped the bench link on {fb}: {problem}.")
            dropped.append((fb, entry, "invalid", fb))
            continue
        kept[fb] = entry
    harness.set_overrides(_active(kept, bench_on))
    return kept, notes


@dataclass(frozen=True)
class LinkFate:
    """What a launch or reload did with one bench link or waiting link."""

    #: The feedback that the link runs on, before the harness fit drops any.
    runs_on: str | None = None
    #: The link as it waits.
    waits: WaitingLink | None = None
    #: Why it was dropped, or None.
    reason: str | None = None
    detail: str | None = None


@dataclass(frozen=True)
class SettledLinks:
    """The bench links and waiting links of a launch or reload, settled on its program."""

    #: The bench links whose ends a rung reaches, by feedback, for the harness fit.
    bench: dict[str, BenchLink]
    #: The links that wait, by their feedback's key.
    waiting: dict[str, WaitingLink]
    #: What became of each bench link, by its feedback.
    bench_fates: dict[str, LinkFate]
    #: What became of each waiting link, by the id that the caller gave it.
    waiting_fates: dict[Hashable, LinkFate]
    notes: list[str] = field(default_factory=list)


def _target(view: ProgramView, old_view: ProgramView | None, name: str) -> str:
    """Return the end that a bench link on *name* waits on: its address, else its name.

    The address is the one that *view*'s program gives *name*, or else the one that the
    program before it gave.
    """
    address = view.address_of(name)
    if address is None and old_view is not None:
        address = old_view.address_of(name)
    return address or name


def _feedback_at(view: ProgramView, name: str) -> str:
    """Return the address of the tag *name* in *view*'s program, or *name* without one."""
    return view.address_of(name) or name


def _rebuild(view: ProgramView, entry: WaitingLink) -> Coupling | str | WaitingLink:
    """Return *entry* in *view*'s program: a coupling, the tag that a cut cuts, or the entry
    as it still waits.
    """
    if entry.enable is None:
        return build_cut(view, entry.key, enabled=entry.enabled)
    return build_link(
        view, entry.key, entry.enable, dict(entry.keys), enabled=entry.enabled, stored=True
    )


def settle_links(
    view: ProgramView,
    bench: Mapping[str, BenchLink],
    waiting: Sequence[tuple[Hashable, WaitingLink]],
    old_view: ProgramView | None = None,
) -> SettledLinks:
    """Settle the bench links and the waiting links on the program that *view* shows.

    A launch and a reload both call this, and nothing else decides when a link waits or
    applies.  The rest keep waiting.

    One feedback ends up with at most one entry, applied or waiting.  The links that
    rebuild are grouped by the feedback that they land on or wait at.  If a bench link
    that still runs holds that feedback, every link in the group is dropped as a
    ``conflict``.  Otherwise a bench link that ran before the settle keeps it, and the
    links that waited before are dropped.  When no single link ran before, all of them
    are dropped.  A waiting cut that applies to a feedback that the program does not
    link is dropped by the harness fit as ``unlinked``.
    """
    runner = view.runner
    kept: dict[str, BenchLink] = {}
    bench_fates: dict[str, LinkFate] = {}
    pending: list[_Pending] = []
    for fb, entry in bench.items():
        coupling = entry.coupling
        ends = [fb] if coupling is None else [fb, coupling.en_name]
        if all(is_reached(runner, name) for name in ends):
            kept[fb] = entry
            bench_fates[fb] = LinkFate(runs_on=fb)
        else:
            pending.append(_Pending(_bench_waits(view, old_view, fb, entry), bench_fb=fb))
    pending.extend(_Pending(entry, item=item) for item, entry in waiting)

    fates: dict[_Pending, LinkFate] = {}
    # Each group holds the links that end on one feedback, keyed by its address.  A link
    # that applies names its feedback.  A link that still waits names None.
    groups: dict[str, list[tuple[_Pending, str | None, BenchLink | WaitingLink]]] = {}
    for one in pending:
        try:
            built = _rebuild(view, one.entry)
        except DAPAdapterError as exc:
            detail = exc.problem if isinstance(exc, LinkRefused) else str(exc)
            fates[one] = LinkFate(reason="invalid", detail=detail)
            continue
        enabled = one.entry.enabled
        if isinstance(built, WaitingLink):
            where = built.address or built.key
            groups.setdefault(where, []).append((one, None, built))
        else:
            fb = built if isinstance(built, str) else built.fb_name
            coupling = None if isinstance(built, str) else built
            groups.setdefault(_feedback_at(view, fb), []).append(
                (one, fb, BenchLink(coupling, enabled))
            )

    holders = {_feedback_at(view, fb): fb for fb in kept}
    table: dict[str, WaitingLink] = {}
    for where, group in groups.items():
        holder = holders.get(where)
        if holder is not None:
            for one, _fb, _item in group:
                fates[one] = _conflict(f"the bench link on {holder} already runs on {where}")
            continue
        for one, fb, item in _one_keeps(group, where, fates):
            if isinstance(item, WaitingLink):
                table[item.key] = item
                fates[one] = LinkFate(waits=item)
            else:
                assert fb is not None
                kept[fb] = item
                fates[one] = LinkFate(runs_on=fb)

    waiting_fates: dict[Hashable, LinkFate] = {}
    for one, fate in fates.items():
        if one.bench_fb is not None:
            bench_fates[one.bench_fb] = fate
        else:
            waiting_fates[one.item] = fate
    notes: list[str] = []
    for fb, fate in bench_fates.items():
        if fate.waits is not None:
            notes.append(f"No rung uses {_unreached_text(fate.waits)}, so {_what(fb, fate.waits)}")
        elif fate.reason is not None:
            notes.append(f"Dropped the bench change on {fb}: {fate.detail}.")
    for item, entry in waiting:
        fate = waiting_fates[item]
        if fate.runs_on is not None:
            where = entry.address or entry.key
            notes.append(f"The waiting bench change on {where} now runs on {fate.runs_on}.")
        elif fate.waits is not None:
            notes.append(f"The bench change on {fate.waits.feedback} still waits for a rung.")
        elif fate.reason is not None:
            notes.append(f"Dropped the waiting bench change on {entry.feedback}: {fate.detail}.")
    return SettledLinks(kept, table, bench_fates, waiting_fates, notes)


def _bench_waits(
    view: ProgramView, old_view: ProgramView | None, fb: str, entry: BenchLink
) -> WaitingLink:
    """Return the bench link *entry* on *fb* as a waiting link with each end at its address."""
    coupling = entry.coupling
    fb_target = _target(view, old_view, fb)
    if coupling is None:
        return WaitingLink(fb_target, None, None, None, (), "feedback", entry.enabled)
    en_name = coupling.en_name
    en_target = _target(view, old_view, en_name)
    bit = any(
        getattr(v.runner._tag_known_or_reached(en_name), "type", None) == TagType.BOOL
        for v in (view, old_view)
        if v is not None
    )
    value = format_link_spec(en_target, coupling.trigger_value, bit=bit)
    # The ends and the end that waits are found again when the link is rebuilt.
    return WaitingLink(fb_target, None, None, value, _stored_keys(coupling), "both", entry.enabled)


@dataclass(eq=False)
class _Pending:
    """One link that :func:`settle_links` locates again."""

    entry: WaitingLink
    #: The caller's id of a link that waited before the settle.
    item: Hashable = None
    #: The feedback of a bench link that starts to wait in the settle.
    bench_fb: str | None = None


def _conflict(detail: str) -> LinkFate:
    return LinkFate(reason="conflict", detail=detail)


def _one_keeps(
    group: list[tuple[_Pending, Any, Any]], where: str, fates: dict[_Pending, LinkFate]
) -> list[tuple[_Pending, Any, Any]]:
    """Return the link of *group* that keeps the feedback *where*, and drop the rest as a
    conflict.

    A bench link that ran before the settle keeps it over a link that waited before.  If
    no single link ran before, all of them are dropped.
    """
    if len(group) == 1:
        return group
    carried = [one for one in group if one[0].bench_fb is not None]
    winners = carried if len(carried) == 1 else []
    for one in group:
        if one not in winners:
            fates[one[0]] = _conflict(f"another bench change also goes to {where}")
    return winners


def _unreached_text(entry: WaitingLink) -> str:
    """Return the ends of *entry* that no rung reaches, as a sentence names them."""
    feedback = entry.feedback
    # A slot that no tag names has its address as its name, so "C7 (C7)" is left out.
    if entry.name is not None and entry.address not in (None, entry.name):
        feedback = f"{entry.name} ({entry.address})"
    if entry.enable is None or entry.end == "feedback":
        return feedback
    enable = split_enable(entry.enable)[1]
    if entry.end == "enable":
        return enable
    return f"{feedback} or {enable}"


def _what(fb: str, entry: WaitingLink) -> str:
    """Return the end of a sentence that says the bench change on *fb* waits."""
    kind = "cut" if entry.cut else "link"
    return f"the bench {kind} on {fb} waits for a rung."


def in_program(tag: str) -> str:
    """The reason a bench link on *tag* is dropped once the program declares the same link."""
    return f"the program already links {tag} the same way"


@dataclass(frozen=True)
class LinkOutcome:
    """The console line for one change to the bench wiring, and the link that waits, if any."""

    text: str
    waiting: WaitingLink | None = None

    def body(self, command: str | None = None) -> dict[str, Any]:
        """Return the response body: ``{text, command?, waiting, code?, end?, address?}``.

        A link that waits for a rung has the code ``unreached``.
        """
        body: dict[str, Any] = {"text": self.text}
        if command is not None:
            body["command"] = command
        body["waiting"] = self.waiting is not None
        if self.waiting is not None:
            body.update(code="unreached", end=self.waiting.end, address=self.waiting.address)
        return body


def link_locked(
    adapter: Any, feedback: str, enable: str, keys: Mapping[str, str | bool]
) -> tuple[LinkOutcome, str]:
    """Add or replace the bench link on *feedback*, or hold it until a rung reaches its ends.

    Return the outcome and the console command that makes the same link.
    """
    built = build_link(view_locked(adapter), feedback, enable, keys)
    if isinstance(built, WaitingLink):
        return wait_link_locked(adapter, built), built.command()
    return LinkOutcome(set_link_locked(adapter, built)), link_command(adapter, built)


def wait_link_locked(adapter: Any, entry: WaitingLink) -> LinkOutcome:
    """Hold *entry* until a rung reaches its ends.  It replaces any bench change on its
    feedback.
    """
    replaced = entry.name is not None and adapter._bench_links.pop(entry.name, None) is not None
    adapter._waiting = adapter._waiting.with_link(entry)
    if replaced:
        sync_harness_locked(adapter)
    else:
        links_changed(adapter)
    ends = entry.key if entry.cut else "both of its ends"
    text = (
        f"No rung uses {_unreached_text(entry)}, so {_what(entry.feedback, entry)} "
        f"It applies at the first reload where rungs use {ends}."
    )
    return LinkOutcome(text, entry)


def _drop_waiting_on(adapter: Any, name: str) -> bool:
    """Remove the waiting link on the feedback *name*.  Return whether there was one."""
    entry = adapter._waiting.find_link(name)
    if entry is None:
        return False
    adapter._waiting = adapter._waiting.without_link(entry.key)
    return True


def set_link_locked(adapter: Any, coupling: Coupling) -> str:
    """Add or replace the bench link on the coupling's feedback."""
    fb = coupling.fb_name
    _drop_waiting_on(adapter, fb)
    project = _declared(adapter).get(fb)
    if project is not None and same_wiring(coupling, project):
        if adapter._bench_links.pop(fb, None) is not None:
            text = f"Dropped the bench link on {fb}: {in_program(fb)}."
        else:
            text = f"No bench link to add: {in_program(fb)}."
    else:
        adapter._bench_links[fb] = BenchLink(coupling)
        text = f"Linked {enable_text(adapter, coupling)} -> {fb} on the bench"
    sync_harness_locked(adapter)
    return text


def _locate_feedback(adapter: Any, feedback: str) -> tuple[Located | None, WaitingLink | None]:
    """Return where *feedback* lands, and the waiting link on it.

    A waiting link may name an address that the program cannot locate, such as one in a
    program with no TagMap.  Then the first item is None.
    """
    entry = adapter._waiting.find_link(feedback)
    try:
        return locate(view_locked(adapter), feedback), entry
    except DAPAdapterError:
        if entry is None:
            raise
        return None, entry


def unlink_locked(adapter: Any, feedback: str) -> LinkOutcome:
    """Cut the program's link on *feedback*, or remove its bench-only link.

    A cut on a feedback that no rung reaches waits for one.  A waiting link on
    *feedback* is removed.
    """
    located, entry = _locate_feedback(adapter, feedback)
    if located is None or not located.reached:
        assert located is not None or entry is not None
        if entry is not None and entry.cut:
            return LinkOutcome(
                f"The bench cut on {entry.feedback} already waits for a rung.", entry
            )
        if entry is not None:
            adapter._waiting = adapter._waiting.without_link(entry.key)
            links_changed(adapter)
            return LinkOutcome(f"Removed the waiting bench link on {entry.feedback}")
        assert located is not None
        cut = WaitingLink(located.key, located.name, located.address, None, (), "feedback")
        return wait_link_locked(adapter, cut)
    fb = located.name
    assert fb is not None
    had_waiting = _drop_waiting_on(adapter, fb)
    if fb in _declared(adapter):
        adapter._bench_links[fb] = BenchLink(None)
        text = f"Cut the link on {fb} on the bench; it is a free input now"
    elif fb in adapter._bench_links:
        del adapter._bench_links[fb]
        text = f"Removed the bench link on {fb}"
    elif had_waiting:
        links_changed(adapter)
        return LinkOutcome(f"Removed the waiting bench link on {fb}")
    else:
        raise DAPAdapterError(f"{fb} has no link")
    sync_harness_locked(adapter)
    return LinkOutcome(text)


def restore_locked(adapter: Any, feedback: str) -> str:
    """Drop the bench change on *feedback*, back to what the program declares.

    A waiting link or cut on *feedback* is removed.
    """
    entry = adapter._waiting.find_link(feedback)
    if entry is not None:
        adapter._waiting = adapter._waiting.without_link(entry.key)
        links_changed(adapter)
        return f"Removed the waiting bench {'cut' if entry.cut else 'link'} on {entry.feedback}"
    fb = adapter._resolve_target_locked(feedback)
    if fb not in adapter._bench_links:
        raise DAPAdapterError(f"{fb} has no bench change")
    del adapter._bench_links[fb]
    sync_harness_locked(adapter)
    if fb in _declared(adapter):
        return f"Restored the program's link on {fb}"
    return f"Removed the bench link on {fb}"


def set_bench_locked(adapter: Any, on: bool) -> str:
    adapter._bench_links_on = bool(on)
    sync_harness_locked(adapter)
    return f"Bench wiring {'on' if on else 'off'}"


def set_enabled_locked(adapter: Any, feedback: str, enabled: bool) -> str:
    """Enable or disable the bench change on *feedback*, applied or waiting."""
    verb = "Enabled" if enabled else "Disabled"
    waiting = adapter._waiting.find_link(feedback)
    if waiting is not None:
        adapter._waiting = adapter._waiting.with_link(replace(waiting, enabled=bool(enabled)))
        links_changed(adapter)
        return f"{verb} the waiting bench change on {waiting.feedback}"
    fb = adapter._resolve_target_locked(feedback)
    entry = adapter._bench_links.get(fb)
    if entry is None:
        raise DAPAdapterError(f"{fb} has no bench change")
    adapter._bench_links[fb] = BenchLink(entry.coupling, enabled=bool(enabled))
    sync_harness_locked(adapter)
    return f"{verb} the bench change on {fb}"


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def _coupling_fields(coupling: Coupling) -> dict[str, Any]:
    return {
        "feedback": coupling.fb_name,
        "enable": coupling.en_name,
        "trigger": coupling.trigger_value,
        **_physical_fields(coupling.physical),
    }


def _physical_fields(physical: Physical) -> dict[str, Any]:
    return {
        "kind": physical.kind,
        **{key.dap_field: False if key.is_flag else None for key in PHYSICAL_KEYS.values()},
        **{PHYSICAL_KEYS[key].dap_field: text for key, text in physical.comment_text().items()},
        "keys": " ".join(physical.tokens()),
        "physical": physical.name,
        "system": physical.system,
    }


def link_rows_locked(adapter: Any) -> list[dict[str, Any]]:
    """Return every program link and bench change, with whether it runs right now.

    Program rows have ``source="project"``.  Their ``active`` flag is false while a bench
    change replaces or cuts them.  Bench rows have ``source="bench"``, their
    ``enabled`` flag, and ``cut=True`` for a cut (no enable or response).  Every row has
    the feedback's CLICK ``address`` and ``end``.  A bench row that waits for a rung has
    ``waiting=True`` and the ``end`` that no rung reaches.  Every other row has
    ``end=None``.
    """
    harness = adapter._harness
    overrides = active_overrides(adapter) if harness is not None else {}
    view = view_locked(adapter) if adapter._runner is not None else None

    def running(fb: str) -> bool:
        return harness is not None and harness.pending(fb)

    def place(fb: str) -> dict[str, Any]:
        address = view.address_of(fb) if view is not None else None
        return {"waiting": False, "end": None, "address": address}

    rows: list[dict[str, Any]] = []
    for coupling in harness.declared() if harness is not None else ():
        active = coupling.fb_name not in overrides
        rows.append(
            {
                **_coupling_fields(coupling),
                "source": "project",
                "active": active,
                "pending": active and running(coupling.fb_name),
                **place(coupling.fb_name),
            }
        )
    for fb, entry in adapter._bench_links.items():
        active = harness is not None and fb in overrides
        if entry.coupling is None:
            rows.append(
                {
                    "feedback": fb,
                    "source": "bench",
                    "cut": True,
                    "enabled": entry.enabled,
                    "active": active,
                    "pending": False,
                    **place(fb),
                }
            )
            continue
        rows.append(
            {
                **_coupling_fields(entry.coupling),
                "source": "bench",
                "cut": False,
                "enabled": entry.enabled,
                "active": active,
                "pending": active and running(fb),
                **place(fb),
            }
        )
    rows.extend(_waiting_row(entry) for entry in adapter._waiting.links.values())
    return rows


def links_body_locked(adapter: Any) -> dict[str, Any]:
    """Return the bench wiring switch, the links revision and every link row.

    The ``pyrungListLinks`` request and every form of the ``links`` verb return this body.
    """
    return {
        "bench": adapter._bench_links_on,
        "revision": adapter._links_revision,
        "links": link_rows_locked(adapter),
    }


def _waiting_row(entry: WaitingLink) -> dict[str, Any]:
    """Return the listing row of a link that waits for a rung."""
    row: dict[str, Any] = {"feedback": entry.feedback, "source": "bench", "cut": entry.cut}
    if not entry.cut:
        assert entry.enable is not None
        enable, trigger_raw = _parse_link_spec(entry.enable)
        row.update(
            enable=enable,
            trigger=_trigger_as_typed(trigger_raw),
            # The keys were checked when the link was made, so they build again.
            **_physical_fields(_physical(entry.feedback, dict(entry.keys))),
        )
    row.update(
        enabled=entry.enabled,
        active=False,
        pending=False,
        waiting=True,
        end=entry.end,
        address=entry.address,
    )
    return row


def _trigger_as_typed(trigger_raw: str | None) -> int | str | None:
    """Return a trigger that waits as a listing row shows it: ``~`` is 0, digits a number.

    A choice label stays text only while the enable waits, because no tag gives its
    value yet.  :func:`build_link` stores the value of a label on an enable that a rung
    reaches.
    """
    if trigger_raw is None:
        return None
    if trigger_raw == "~":
        return 0
    try:
        return int(trigger_raw)
    except ValueError:
        return trigger_raw


def format_links_locked(adapter: Any) -> str:
    rows = link_rows_locked(adapter)
    lines = [f"Bench wiring: {'on' if adapter._bench_links_on else 'off'}"]
    if not rows:
        lines.append("  no links")
    bench = {
        row["feedback"]: row for row in rows if row["source"] == "bench" and not row["waiting"]
    }
    for row in rows:
        fb = row["feedback"]
        if row.get("cut"):
            text = f"  bench    {fb} cut"
        elif row["waiting"]:
            text = f"  bench    {adapter._waiting.find_link(fb).enable} -> {fb}  {row['keys']}"
        else:
            enable = format_link_spec(
                row["enable"], row["trigger"], bit=_is_bit(adapter, row["enable"])
            )
            text = f"  {row['source']:<8} {enable} -> {fb}  {row['keys']}"
        if row["waiting"]:
            text += f" (waits for a rung: {row['end']})"
        if row["source"] == "project" and not row["active"]:
            change = bench.get(fb)
            text += (
                " (cut on the bench)"
                if change and change.get("cut")
                else " (replaced on the bench)"
            )
        elif row["source"] == "bench" and not row["enabled"]:
            text += " (disabled)"
        if row["pending"]:
            text += " [pending]"
        lines.append(text)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Console verbs
# ---------------------------------------------------------------------------

_LINK_USAGE = "link <feedback> <[~]enable[:trigger]> key=value ..."


def parse_link_keys(adapter: Any, tokens: list[str]) -> dict[str, str | bool]:
    """Read ``key=value`` tokens, and a bare flag such as ``toggle`` as ``True``."""
    keys: dict[str, str | bool] = {}
    for token in tokens:
        key, sep, value = token.partition("=")
        if not sep and key in PHYSICAL_KEYS and PHYSICAL_KEYS[key].is_flag:
            keys[key] = True
            continue
        if sep != "=" or not key or not value:
            raise adapter.DAPAdapterError(f"expected key=value, got {token!r}")
        keys[key] = value
    return keys


@register(
    "link",
    usage=_LINK_USAGE,
    group="data",
    hint="(bench wiring)",
    slots=(
        Slot(kind="tag", label="feedback"),
        Slot(kind="tag", label="enable"),
        Slot(kind="text", label="key=value ...", required=False),
    ),
)
def _cmd_link(adapter: Any, expression: str) -> ConsoleResult:
    parts = name_words(expression)
    if len(parts) < 4:
        raise adapter.DAPAdapterError(f"Usage: {_LINK_USAGE}")
    outcome, command = link_locked(
        adapter,
        unquote_name(parts[1]),
        _enable_spec(parts[2]),
        parse_link_keys(adapter, parts[3:]),
    )
    return ConsoleResult(outcome.text, body=outcome.body(command))


def _enable_spec(word: str) -> str:
    """Return the enable *word* without the quotes around its tag name.

    ``~"Start PB"`` becomes ``~Start PB``, and ``"Start PB":1`` becomes ``Start PB:1``.
    """
    parts = quoted_name(word)
    if parts is None or parts[2][:1] not in ("", ":"):
        return word
    prefix, name, trigger = parts
    return f"{prefix}{name}{trigger}"


@register("unlink", usage="unlink <tag>", group="data", hint="(cut on the bench)")
def _cmd_unlink(adapter: Any, expression: str) -> ConsoleResult:
    parts = name_words(expression)
    if len(parts) != 2:
        raise adapter.DAPAdapterError("Usage: unlink <tag>")
    outcome = unlink_locked(adapter, unquote_name(parts[1]))
    return ConsoleResult(outcome.text, body=outcome.body())


@register("restore", usage="restore <tag>", group="data", hint="(drop a bench change)")
def _cmd_restore(adapter: Any, expression: str) -> ConsoleResult:
    parts = name_words(expression)
    if len(parts) != 2:
        raise adapter.DAPAdapterError("Usage: restore <tag>")
    text = restore_locked(adapter, unquote_name(parts[1]))
    return ConsoleResult(text, body={"text": text})


_LINKS_USAGE = "links [bench on|off | enable <tag> | disable <tag>]"


@register(
    "links",
    usage=_LINKS_USAGE,
    group="data",
    slots=(
        Slot(
            kind="choices",
            label="action",
            required=False,
            choices=("bench", "enable", "disable"),
        ),
        Slot(kind="text", label="on|off or tag", required=False),
    ),
)
def _cmd_links(adapter: Any, expression: str) -> ConsoleResult:
    parts = name_words(expression)
    if len(parts) == 1:
        adapter._require_runner_locked()
        text = format_links_locked(adapter)
    elif len(parts) == 3 and parts[1] == "bench" and parts[2] in ("on", "off"):
        text = set_bench_locked(adapter, parts[2] == "on")
    elif len(parts) == 3 and parts[1] in ("enable", "disable"):
        enabled = parts[1] == "enable"
        text = set_enabled_locked(adapter, unquote_name(parts[2]), enabled)
    else:
        raise adapter.DAPAdapterError(f"Usage: {_LINKS_USAGE}")
    return ConsoleResult(text, body=links_body_locked(adapter))
