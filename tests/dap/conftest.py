from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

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
    """Pause every Continue that a test leaves running, as a failed test does.

    Such a run has no end. It would slow the later tests of the process and fill its memory.
    """
    from pyrung.dap.adapter import DAPAdapter
    from pyrung.dap.execution_flow import request_pause

    started: list[DAPAdapter] = []
    worker = DAPAdapter._continue_worker

    def recorded(adapter: DAPAdapter) -> None:
        started.append(adapter)
        worker(adapter)

    monkeypatch.setattr(DAPAdapter, "_continue_worker", recorded)
    yield
    for adapter in started:
        thread = adapter._continue_thread
        if thread is not None and thread.is_alive():
            request_pause(adapter, finish_scan=False)
            thread.join(timeout=5.0)
