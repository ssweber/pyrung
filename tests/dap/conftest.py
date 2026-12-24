from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def session_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Write each test's live-session port files to its own folder, not the real temp folder."""
    import pyrung.dap.live as live_mod

    directory = tmp_path / "sessions"
    monkeypatch.setattr(live_mod, "_SESSION_DIR", directory)
    return directory


@pytest.fixture(autouse=True)
def stop_continue_workers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Pause every Continue that a test leaves running.

    A test that fails before its pause leaves one. That run has no end. It would slow the later
    tests of the process and fill its memory.
    """
    from pyrung.dap.adapter import DAPAdapter
    from pyrung.dap.execution_flow import request_pause

    adapters: list[DAPAdapter] = []
    init = DAPAdapter.__init__

    def recorded(adapter: DAPAdapter, *args: Any, **kwargs: Any) -> None:
        init(adapter, *args, **kwargs)
        adapters.append(adapter)

    monkeypatch.setattr(DAPAdapter, "__init__", recorded)
    yield
    threads = []
    for adapter in adapters:
        thread = adapter._continue_thread
        if thread is not None and thread.is_alive():
            request_pause(adapter, finish_scan=False)
            threads.append(thread)
    for thread in threads:
        thread.join(timeout=5.0)
    assert not any(t.is_alive() for t in threads), "a Continue did not stop after a pause"
