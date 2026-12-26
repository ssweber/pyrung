"""Experiment only: switch parts of PILOT off, named in PYRUNG_HOW_OFF, and count who is asked."""

import atexit
import collections
import os
import sys

COUNTS = collections.Counter()


def _install() -> None:
    from pyrung.core.analysis.pilot import (  # noqa: F401
        corrections,
        guard_forcing,
        guidance,
        intrascan_research,
        investigation_replay,
        last_resort,
        recovery_continuation,
        requirement_repair,
        restart,
        skiff,
        trim,
    )

    unproved = lambda *a, **k: intrascan_research.IntrascanBoundaryRealization(  # noqa: E731
        None, None, None, None, detail="switched off"
    )
    parts = {
        "corrections": {"derive_correction_hypotheses": lambda *a, **k: ((), frozenset())},
        "excursion": {
            "investigate_excursion": lambda *a, **k: investigation_replay.ExcursionResult([])
        },
        "intrascan": {
            "research_intrascan_boundary_realization": unproved,
            "research_retained_frontier_realization": unproved,
        },
        "continuation": {"repaired_program_continuation": lambda *a, **k: None},
        "rebases": {"derive_program_guard_rebases": lambda *a, **k: ()},
        "forcing": {"break_guard_holds": lambda *a, **k: None},
        "skiff": {"probe_live_guard_frontiers": lambda *a, **k: ()},
        "survey": {
            "survey_current_inputs": lambda *a, **k: guidance.SurveyResult(reason="switched off")
        },
        "last_resort": {"try_moves": lambda *a, **k: None},
        "release": {"try_release": lambda *a, **k: (None, True)},
        "restart": {"try_restart": lambda plan, *a, **k: plan},
        "trim": {"trim_holds": lambda plan, *a, **k: plan},
    }
    off = {name for name in os.environ.get("PYRUNG_HOW_OFF", "").split(",") if name}
    if "all" in off:
        off = set(parts)
    assert off <= set(parts), off - set(parts)
    mods = [m for n, m in sys.modules.items() if n.startswith("pyrung.core.analysis.pilot") and m]
    for part, functions in parts.items():
        for name, stub in functions.items():
            real = next(m.__dict__[name] for m in mods if name in m.__dict__)

            def call(*a, _use=stub if part in off else real, _part=part, **k):
                COUNTS[_part] += 1
                return _use(*a, **k)

            for module in mods:
                if module.__dict__.get(name) is real:
                    setattr(module, name, call)
    if path := os.environ.get("PYRUNG_HOW_COUNTS"):
        atexit.register(lambda: open(path, "a").write(repr(dict(COUNTS)) + "\n"))


_install()
