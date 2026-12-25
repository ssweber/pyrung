"""Patch tags that the program may not have."""

from __future__ import annotations

from typing import Any


def patch_names(plc: Any, values: dict[str, Any]) -> None:
    """Patch *values* by name, as a Modbus write does.

    ``PLC.patch()`` refuses a name that the program does not have. A test that runs one set
    of inputs on several programs, or that has no program, patches through this.
    """
    engines = (plc,) if hasattr(plc, "_input_overrides") else (plc._interpreted, plc._compiled)
    for engine in engines:
        engine._input_overrides.patch(values)
