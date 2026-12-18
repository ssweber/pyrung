"""The error that the debug adapter raises when it refuses a request."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


class DAPAdapterError(Exception):
    """Raised when a request or a console command is refused.

    A refusal with a *code* sends ``body: {code, targets}`` with the failed response.  A
    client can then act on the code without reading the message.
    """

    def __init__(
        self, message: str = "", *, code: str | None = None, targets: Sequence[str] = ()
    ) -> None:
        super().__init__(message)
        self.code = code
        self.targets = list(targets)

    def body(self) -> dict[str, Any] | None:
        """Return the failed response's body, or None for a refusal with no code."""
        if self.code is None:
            return None
        return {"code": self.code, "targets": list(self.targets)}
