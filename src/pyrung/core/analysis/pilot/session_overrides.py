"""Read and set the forces and pending patches of the PLCs that PILOT works on.

This is the only PILOT module that touches a PLC's override manager.  The rest of PILOT
reads a :class:`SessionOverrides` copy, so a later force or patch on the PLC cannot change
what an earlier read saw.  ``devtools/semantic_lint.py`` flags a direct read anywhere else
in PILOT.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from pyrung.core.input_overrides import SessionOverrides

_NONE = SessionOverrides(forces=MappingProxyType({}), patches=MappingProxyType({}))


def session_overrides(plc: Any) -> SessionOverrides:
    """Return a copy of the forces and pending patches on *plc*.

    A test stand-in with no override manager has none.
    """
    manager = getattr(plc, "_input_overrides", None)
    return _NONE if manager is None else manager.snapshot()


def queue_patch(plc: Any, values: Mapping[str, Any]) -> None:
    """Patch *values* by name on *plc*.

    ``PLC.patch()`` refuses a name that no tag has.  A queued Modbus write can hold the name
    of a tag that no rung uses, and a fork has to take it.
    """
    plc._input_overrides.patch(values)


def replace_forces(plc: Any, forces: Mapping[str, Any]) -> None:
    """Make *forces* the whole force map of *plc*, a PLC or a compiled replay of one."""
    plc._input_overrides.replace_forces(forces)


def copy_overrides(source: Any, fork: Any, *, patches: bool) -> None:
    """Add the forces on *source* to *fork*, and its pending patches too if *patches* is true."""
    source._input_overrides.copy_onto(fork._input_overrides, patches=patches)


def drop_patches(plc: Any) -> None:
    """Remove every pending patch from *plc*."""
    plc._input_overrides.clear_patches()
