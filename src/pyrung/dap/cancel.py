"""Cooperative cancellation for long-running console commands.

A console command that can run for a long time polls a :class:`CancelToken`.
``how`` polls it from its progress callback and raises :class:`ConsoleCancelled`.
The ``run`` loops poll it after each scan and end early, keeping the scans they ran.

A ``stop`` sets the token from outside the adapter's ``_state_lock``, because the command
that it ends holds that lock.  ``pyrung live`` answers ``stop`` on its own connection
thread.  The adapter answers a ``stop`` sent by ``evaluate`` as its reader thread reads
the request, ahead of any request still waiting in the queue.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

#: Console verbs that end the running console command.  They never wait for the state lock.
STOP_VERBS = frozenset({"stop", "cancel"})


def is_stop_line(text: str) -> bool:
    """Return True if the console line *text* is a ``stop`` or a ``cancel``."""
    words = text.split()
    return bool(words) and words[0].lower() in STOP_VERBS


def is_stop_request(request: Any) -> bool:
    """Return True if the DAP *request* is an ``evaluate`` of a console ``stop``.

    A Watch expression is never a stop, because the Watch reads a tag that may be named
    ``stop``.
    """
    if not isinstance(request, dict) or request.get("command") != "evaluate":
        return False
    arguments = request.get("arguments")
    if not isinstance(arguments, dict) or arguments.get("context") == "watch":
        return False
    expression = arguments.get("expression")
    return isinstance(expression, str) and is_stop_line(expression)


class ConsoleCancelled(Exception):
    """Raised inside a console handler when a stop has been requested."""


class CancelToken:
    """A stop flag shared by the console channels, and the command that a stop ends.

    The thread that runs a console command marks it with :meth:`running`.  A thread that
    serves a ``stop`` calls :meth:`stop`.  ``threading.Event`` supplies the memory barrier
    for the flag that the command polls.
    """

    def __init__(self) -> None:
        self._event = threading.Event()
        # Guards the flag and the command together, so a stop that arrives as a command
        # ends cannot outlive it and end a later command.
        self._lock = threading.Lock()
        self._command: str | None = None

    @property
    def requested(self) -> bool:
        """True once :meth:`request` has been called and not yet reset."""
        return self._event.is_set()

    def request(self) -> None:
        """Ask the in-flight command to stop at its next poll point."""
        self._event.set()

    def reset(self) -> None:
        """Clear the flag."""
        self._event.clear()

    def check(self, what: str = "command") -> None:
        """Raise :class:`ConsoleCancelled` if a stop has been requested."""
        if self._event.is_set():
            raise ConsoleCancelled(f"{what} cancelled")

    @contextmanager
    def running(self, command: str) -> Iterator[None]:
        """Mark *command* as the console command that a ``stop`` ends, while it runs.

        The caller holds the state lock, so only one command runs at a time.  A stop left
        from before the command starts, or sent as it ends, never reaches another command.
        """
        with self._lock:
            self._event.clear()
            self._command = command
        try:
            yield
        finally:
            with self._lock:
                self._command = None
                self._event.clear()

    def stop(self) -> str:
        """Ask the running console command to end, and return the console's answer."""
        with self._lock:
            if self._command is None:
                return "Nothing running."
            self._event.set()
            return f"Stop requested ({self._command})."
