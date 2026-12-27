"""Every instruction class of pyrung, for the tests that must cover each of them."""

from __future__ import annotations

import functools
import importlib
import pkgutil

import pyrung
from pyrung.core.instruction.base import Instruction

# Modules that the import walk skips. ``pyrung.zen`` prints on import, and ``__main__``
# modules run an entry point. Neither may define an instruction.
_IMPORT_WALK_SKIP = frozenset({"pyrung.zen"})


def _walk_skipped(name: str) -> bool:
    return name in _IMPORT_WALK_SKIP or name.rsplit(".", 1)[-1] == "__main__"


@functools.cache
def _import_all_pyrung_modules() -> None:
    """Import every module under ``pyrung`` so subclass discovery is complete."""
    for info in pkgutil.walk_packages(pyrung.__path__, prefix="pyrung."):
        if not _walk_skipped(info.name):
            importlib.import_module(info.name)


def concrete_instruction_classes() -> frozenset[type]:
    """Return each class that a program can hold, without the classes that a test defines."""
    _import_all_pyrung_modules()
    seen: set[type] = set()
    stack: list[type] = [Instruction]
    while stack:
        cls = stack.pop()
        for sub in cls.__subclasses__():
            if sub not in seen:
                seen.add(sub)
                stack.append(sub)
    return frozenset(
        c
        for c in seen
        if not getattr(c, "__abstractmethods__", None)
        and c.__module__.startswith("pyrung.")  # ignore test-defined subclasses
    )
